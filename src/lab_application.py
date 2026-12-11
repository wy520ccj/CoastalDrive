"""车辆动力学专家试验台：独立运行 120 Hz C++20 离线试验、遥测对比、智驾研发与 UE5 座驾联动。"""

import ctypes
import json
import os
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from time import perf_counter

from direct.gui import DirectGuiGlobals as DGG
from direct.gui.DirectGui import (
    DirectButton,
    DirectEntry,
    DirectFrame,
    OnscreenText,
)
from direct.showbase.DirectObject import DirectObject
from direct.showbase.ShowBase import ShowBase
from panda3d.core import GraphicsWindow, TextNode, TransparencyAttrib, loadPrcFileData

from career_garage import saved_vehicle, select_vehicle
from chassis_registry import (
    format_lab_mode_tag,
    is_external_chassis_mode,
    list_chassis_specs,
    refresh_chassis_registry,
)
from driving_systems.catalog import StrategyCatalog
from driving_systems.profile import VehicleDrivingSystemProfile
from lab_experiment import ENGINEERING_PRESETS, MANEUVERS, LabExperiment, LabOptions
from lab_fast_backend import fast_backend_available
from lab_inputs import MANEUVER_HINTS, LabInputError, active_fields, read_number
from lab_maneuvers import CIRCLE_BRAKING_MANEUVERS, PATH_MANEUVERS
from lab_metrics import BRAKING_MANEUVERS, NEW_BRAKING_MANEUVERS
from lab_records import LabRecord, changed_conditions, export_record, load_record, recalculate
from lab_scene import LabScene
from paths import user_data
from rendering import ScenePipeline
from suspension_bench import fit_bench
from suspension_bench import validate_metadata as validate_suspension_metadata
from tire_calibration import validate_fit_metadata
from ui import theme
from ui.lab_feedback import error_text, log_error
from ui.lab_widgets import (
    BORDER,
    LAB_ACCENT_A,
    LAB_BG,
    LAB_CARD,
    LAB_DISABLED_TEXT,
    LAB_FIELD,
    LAB_FIELD_DISABLED,
    LAB_FIELD_FOCUS,
    LAB_SURFACE,
    LAB_TEXT,
    MUTED,
    LabOptionMenu,
    button_textures,
)
from vehicle_designs import DESIGN_VEHICLES, vehicle_design
from vehicle_parameters import config_from_document, load_vehicle_config, save_vehicle_config
from vehicle_schemes import scheme_library_path
from vehicle_state import VehicleCommand
from vehicle_workspace import WorkspaceVehicle, workspace_vehicle_path

INK = LAB_TEXT
ACCENT = LAB_ACCENT_A
PANEL = LAB_CARD
BUTTON = LAB_SURFACE
DISABLED_FIELD = LAB_FIELD_DISABLED
DISABLED_INK = LAB_DISABLED_TEXT
ROAD_CLASSES = ("A", "B", "C", "D")
FEEDBACK_SOURCES = ("truth", "sensor_ekf", "observer")
TIRE_MODELS = (None, "pacejka52", "isotropic_circle")
CONTROLLER_VERSIONS = ("v4.0", "v3.0")
PLAY_SPEEDS = ("0.25×", "0.5×", "1×", "2×")


def _set_win32_ime_enabled(win, enabled: bool) -> None:
    """在 Windows 真实图形窗口上挂起/恢复 IME 上下文，避免中文输入法与远程桌面拦截数值框 WM_CHAR。"""
    if os.name != "nt" or not isinstance(win, GraphicsWindow) or not hasattr(win, "getWindowHandle"):
        return
    handle = win.getWindowHandle()
    if handle is None:
        return
    hwnd = handle.getIntHandle()
    if not hwnd:
        return
    try:
        # IACE_DEFAULT (0x0010) 恢复系统默认 IME，0 彻底脱离 IME 保证纯 ASCII 数字/小数点直达 PGEntry。
        ctypes.windll.imm32.ImmAssociateContextEx(
            ctypes.c_void_p(hwnd), ctypes.c_void_p(0), 0x0010 if enabled else 0,
        )
    except (AttributeError, OSError):
        pass


def control_mode_label(options):
    """根据试验选项字典返回简洁的电子稳定控制短标；缺省键时返回 None。"""
    return format_lab_mode_tag(options)


class _LabShowBase(ShowBase):
    """独立试验台窗口宿主。"""


class VehicleLab(DirectObject):
    def __init__(self, *, offscreen=False, output=None, render_size=(1280, 720),
                 workspace_vehicle=None, scheme_root=None, workspace_path=None):
        self.offscreen = bool(offscreen)
        # 独立试验台采用单线程同步渲染，避免 Windows WGL /Draw 管线与动态 UI/FBO 并发引起视窗闪烁。
        loadPrcFileData("vehicle-lab", "\n".join(("window-title CoastalDrive · Vehicle Dynamics Lab",
        f"win-size {render_size[0]} {render_size[1]}", "sync-video 1",
        "window-type offscreen" if offscreen else "window-type onscreen", "audio-library-name null")))
        self.engine = _LabShowBase()
        self.engine.finalizeExit = self.engine.taskMgr.stop
        self.engine.disableMouse()
        self.engine.setBackgroundColor(*LAB_BG)
        self.pipeline = ScenePipeline(enable_shadows=True, max_lights=1, msaa_samples=4, shadow_bias=.0007)
        self.engine.camLens.setNearFar(.4, 1200)
        self.font = theme.load_font("fonts/SourceHanSansSC-Bold.otf")
        # 同步按 64 ppu 等比缩放图集与几何留边，保持与 160 ppu 标题一致的视觉基线，避免小字下沉。
        self.font.setPixelsPerUnit(64)
        self.font.setTextureMargin(6)
        self.font.setPolyMargin(2)
        self.heading_font = theme.load_font()
        self.display_font = theme.load_font(theme.DISPLAY_FONT_FILE)
        self.root = DirectFrame(parent=self.engine.aspect2d, frameColor=(0, 0, 0, 0), relief=None,
                                frameSize=(-1.78, 1.78, -1, 1), state=DGG.DISABLED)
        self.output = Path(output) if output else user_data()/"experiments"
        self.scheme_root = Path(scheme_root) if scheme_root is not None else scheme_library_path()
        self.workspace_vehicle = workspace_vehicle
        self.workspace_path = None if workspace_path is None else Path(workspace_path)
        self.run_state = None
        self.engineered_config = None
        self.engineered_vehicle_id = None
        self.parameter_metadata = None
        self._config_source_label = "工程模型"
        self.record = None
        self.baseline = None
        self.playing = False
        self.playhead = 0.
        self.play_speed = 1.
        self.view_index = 0
        self.last_plot = 0.
        self.last_report = None
        self._closed = False
        self._seeking = False
        self._last_viewport_size = None
        self._presented_run_state = None
        self.pointer_pressed = False
        self.entries = {}
        self.field_labels = {}
        self.field_targets = {}
        self._option_menus = []
        self.hovered_parameter = None
        self.focused_parameter = "speed"
        self.scene = LabScene(self.engine)
        self.build_ui()
        self.refresh_configuration_note()
        self.scene.set_vehicle(vehicle_design("reference-rwd"))
        if workspace_vehicle is not None:
            self._apply_workspace_vehicle(workspace_vehicle, initial=True)
        self.engine.camera.setPos(102, -10, 5)
        self.engine.camera.lookAt(95, 0, .45)
        if workspace_vehicle is not None and workspace_vehicle.report_path is not None:
            folder = Path(workspace_vehicle.report_path).parent
            if (folder / "experiment.json").is_file():
                self.import_record(folder)
                self.last_report = Path(workspace_vehicle.report_path)
        self.activate()

    def _uses_fast_cpp(self):
        return getattr(self, "solver_backend", "auto") != "reference" and fast_backend_available()

    def _selected_chassis_spec(self):
        idx = self.esc_menu.selectedIndex
        if idx >= 2 and idx - 2 < len(self._chassis_menu_specs):
            return self._chassis_menu_specs[idx - 2]
        return None

    def refresh_chassis_menu(self, *, keep_mode=None):
        """重新扫描内置与插件 L3 底盘控制器并刷新主面板下拉选项。"""
        current_spec = self._selected_chassis_spec()
        prev_idx = self.esc_menu.selectedIndex
        target_mode = keep_mode if keep_mode is not None else (current_spec.id if current_spec is not None else None)
        refresh_chassis_registry()
        self._chassis_menu_specs = tuple(spec for spec in list_chassis_specs() if spec.external_takeover)
        items = ["ESC 关闭", "ESC 开启", *(spec.menu_label for spec in self._chassis_menu_specs)]
        new_idx = prev_idx if prev_idx < 2 else 0
        if target_mode is not None:
            for offset, spec in enumerate(self._chassis_menu_specs):
                if spec.id == target_mode:
                    new_idx = 2 + offset
                    break
        self.esc_menu.replace_items(items, index=new_idx)
        self._sync_stability_controls()

    def _esc_index_for_mode(self, mode, esc_enabled):
        if mode and mode not in ("native", "stock_esc"):
            for offset, spec in enumerate(self._chassis_menu_specs):
                if spec.id == mode:
                    return 2 + offset
            self.refresh_chassis_menu(keep_mode=mode)
            for offset, spec in enumerate(self._chassis_menu_specs):
                if spec.id == mode:
                    return 2 + offset
        return int(bool(esc_enabled))

    def _apply_workspace_vehicle(self, vehicle, *, initial=False):
        design = vehicle_design(vehicle.design_id)
        config = vehicle.config
        profile = vehicle.controller_profile or {}
        mode = profile.get("mode", "stock_esc")
        self.refresh_chassis_menu(keep_mode=mode if is_external_chassis_mode(mode) else None)
        external = is_external_chassis_mode(mode)
        version = profile.get("version", "v4.0")
        feedback = profile.get("feedback", "truth")
        if initial:
            self.set_options(LabOptions(
                vehicle_id=design.id,
                friction=config.road_friction,
                duration=30.,
                abs_enabled=False if external else config.braking.abs_enabled,
                esc_enabled=False if external else config.stability.esc_enabled,
                controller_mode=mode if external else "native",
                controller_version=version if version in CONTROLLER_VERSIONS else "v4.0",
                feedback_source=feedback if feedback in FEEDBACK_SOURCES else "truth",
            ))
        else:
            self.vehicle_menu.set(next(i for i, item in enumerate(DESIGN_VEHICLES) if item.id == design.id), fCommand=0)
            self.entries["cg"].enterText("")
            self.entries["tire_load"].enterText("")
            self.abs_menu.set(0 if (not external and config.braking.abs_enabled) else 1)
            self.esc_menu.set(self._esc_index_for_mode(mode, config.stability.esc_enabled))
            if version in CONTROLLER_VERSIONS:
                self.controller_version_menu.set(CONTROLLER_VERSIONS.index(version), fCommand=0)
            if feedback in FEEDBACK_SOURCES:
                self.feedback_menu.set(FEEDBACK_SOURCES.index(feedback), fCommand=0)
        self.engineered_config = config
        self.engineered_vehicle_id = design.id
        self.parameter_metadata = vehicle.parameter_metadata
        self._config_source_label = "游戏座驾"
        self.refresh_configuration_note()
        if self.record is None and self.run_state is None:
            self.scene.set_vehicle(design, config)
            self.scene.frame_vehicle()
            self.model_note.setText(f"{design.name} · 游戏座驾")
        elif not initial:
            self.model_note.setText("显示旧试验 · 新座驾将在下次开始生效")
        self.notice.setText(
            "已同步游戏当前座驾与底盘设置。"
            if initial else
            "已同步游戏当前座驾，点击「开始试验」生效。"
        )

    def activate(self):
        self.root.show()
        self.accept("escape", self.escape)
        self.accept("space", self.hotkey, [self.toggle_pause])
        self.accept("period", self.hotkey, [self.single_step])
        self.accept("tab", self.cycle_entry, [1])
        self.accept("shift-tab", self.cycle_entry, [-1])
        self.accept("f1", self.show_parameter_help)
        self.accept("wheel_up", self.scroll_parameter_help, [-1])
        self.accept("wheel_down", self.scroll_parameter_help, [1])
        self.accept("mouse1-up", self.set_pointer, [False])
        self.engine.taskMgr.add(self.update, "lab-update")
        self.resize()

    def text(self, value, x, z, scale=.034, color=INK, parent=None, font=None, align=TextNode.ALeft):
        scale = max(.028, scale)
        return OnscreenText(parent=parent or self.root, text=value, font=font or self.font, fg=color,
            pos=(x, z), scale=scale, align=align, mayChange=True)

    def button(self, label, x, z, width, action, parent=None, accent=False, dark=False):
        variant = "lab_primary" if accent else "dark" if dark else False
        fg = (1, 1, 1, 1) if (accent or dark) else LAB_TEXT
        aspect = max(1, min(16, round(width / .08)))
        text_z = -.008 if label in ("‹", "›") else -.011
        button = DirectButton(parent=parent or self.root, text=label, text_font=self.font,
            text_scale=.036, text_fg=fg, text_pos=(0, text_z),
            frameColor=(1, 1, 1, 1), frameTexture=button_textures(variant, aspect),
            frameSize=(-width/2, width/2, -.040, .040), borderWidth=(0, 0),
            relief=DGG.FLAT, pos=(x, 0, z), command=action, pressEffect=False)
        button.setTransparency(TransparencyAttrib.MAlpha)
        return button

    def field(self, key, label, value, z, *, x=-1.61, width=.30, parent=None):
        self.field_labels[key] = self.text(label, x, z-.010, .032, MUTED, parent=parent)
        target = DirectFrame(parent=parent or self.root, frameColor=(0, 0, 0, 0), relief=None,
                             frameSize=(0, .32, -.032, .032), pos=(x, 0, z), state=DGG.NORMAL)
        self.field_targets[key] = target
        self.bind_parameter(target, key)
        target.bind(DGG.B1PRESS, self.click_label, [key])
        scale = .034
        pad_x = .28
        span = width / scale
        # 显式对称外框包裹数字视觉中心（+0.29*scale），避免 PGEntry 默认行高使框体上凸、数字贴底。
        entry = DirectEntry(parent=parent or self.root, initialText=str(value), text_font=self.font,
            text_fg=LAB_TEXT, scale=scale, width=max(2.0, span - 2 * pad_x), numLines=1, focus=0,
            frameSize=(-pad_x, span - pad_x, -.52, 1.12),
            frameColor=LAB_FIELD, pos=(x + .34 + pad_x * scale, 0, z - .010), relief=DGG.FLAT)
        self.entries[key] = entry
        self.bind_parameter(entry, key, focus=True)
        return entry

    def bind_parameter(self, widget, key, *, focus=False):
        widget.bind(DGG.ENTER, self.enter_parameter, [key])
        widget.bind(DGG.EXIT, self.leave_parameter, [key])
        if focus:
            widget["focusInCommand"] = self.focus_parameter
            widget["focusInExtraArgs"] = [key, widget]
            widget["focusOutCommand"] = self.blur_parameter
            widget["focusOutExtraArgs"] = [widget, widget["frameColor"]]
            widget.bind(DGG.B1PRESS, self.click_parameter, [key, widget])

    def click_label(self, key, event=None):
        del event
        entry = self.entries.get(key)
        if entry is None or entry.isHidden() or entry["state"] == DGG.DISABLED:
            return
        self.blur_entries()
        entry.guiItem.setFocus(True)
        self.focus_parameter(key, entry)

    def click_parameter(self, key, entry, event=None):
        del event
        if entry["state"] == DGG.DISABLED:
            entry["focus"] = 0
            return
        if not entry.guiItem.getFocus():
            entry.guiItem.setFocus(True)
        # 已有焦点时再点击不会触发focusIn，仍需重启数值编辑的窗口状态。
        self.focus_parameter(key, entry)

    def enter_parameter(self, key, event=None):
        self.hovered_parameter = key

    def leave_parameter(self, key, event=None):
        if self.hovered_parameter == key:
            self.hovered_parameter = None

    def focus_parameter(self, key, entry):
        if entry["state"] == DGG.DISABLED:
            entry["focus"] = 0
            return
        self.focused_parameter = key
        # 数值框不需要中文组词；IME开启时窗口会过滤普通字符消息。
        if isinstance(self.engine.win, GraphicsWindow):
            self.engine.win.closeIme()
            _set_win32_ime_enabled(self.engine.win, False)
        entry["frameColor"] = LAB_FIELD_FOCUS

    def _any_numeric_entry_focused(self) -> bool:
        if not hasattr(self, "entries") or not hasattr(self, "manual_entries"):
            return False
        return any(
            entry.guiItem.getFocus() and not entry.isHidden()
            for entry in (*self.entries.values(), *self.manual_entries.values())
        )

    def blur_parameter(self, entry, color):
        entry["frameColor"] = DISABLED_FIELD if entry["state"] == DGG.DISABLED else color
        if not self._any_numeric_entry_focused():
            _set_win32_ime_enabled(self.engine.win, True)

    def blur_entries(self):
        for entry in (*self.entries.values(), *self.manual_entries.values()):
            entry["focus"] = 0
        _set_win32_ime_enabled(self.engine.win, True)

    def cycle_entry(self, direction):
        if any(not panel.isHidden() for panel in (self.details_panel, self.record_menu,
                                                  self.parameter_help.root, self.engineering_panel.root,
                                                  self.design_loop.root, self.driving_studio.root,
                                                  self.schemes.root)):
            return
        entries = [entry for entry in (*self.entries.values(), *self.manual_entries.values())
                   if not entry.isHidden() and entry.guiItem.getActive()]
        if not entries:
            return
        focused = next((i for i, entry in enumerate(entries) if entry.guiItem.getFocus()), None)
        index = (focused+direction)%len(entries) if focused is not None else (0 if direction > 0 else -1)
        self.blur_entries()
        entries[index]["focus"] = 1

    def show_parameter_help(self):
        if any(not panel.isHidden() for panel in (self.schemes.root, self.driving_studio.root)):
            return
        key = self.hovered_parameter or self.focused_parameter
        self.blur_entries()
        self.close_option_menus()
        try:
            self.parameter_help.show(key)
        except OSError as error:
            self.show_error("参数说明资源未能打开", error)

    def scroll_parameter_help(self, direction):
        if not self.parameter_help.root.isHidden():
            bar = self.parameter_help.content_scroll.verticalScroll
            bar["value"] = min(1., max(0., bar["value"]+direction*.12))

    def close_option_menus(self):
        closed = False
        alive = []
        for menu in self._option_menus:
            if menu.isEmpty():
                continue
            alive.append(menu)
            if menu.is_popup_open():
                menu.hidePopupMenu()
                closed = True
        self._option_menus = alive
        return closed

    def _prepare_popup(self):
        self.blur_entries()
        self.close_option_menus()

    def option(self, labels, x, z, width, command=None, parent=None, parameter=None):
        menu = LabOptionMenu(parent=parent or self.root, items=labels, text_font=self.font,
            item_text_font=self.font, item_text_scale=.033, item_text_fg=LAB_TEXT,
            item_text_pos=(.024, -.010), item_frameSize=(0, width, -.035, .035),
            item_frameColor=LAB_SURFACE, item_relief=DGG.FLAT, item_borderWidth=(0, 0),
            item_pad=(0, 0), item_pressEffect=False,
            popupMenu_relief=DGG.FLAT, popupMenu_frameColor=BORDER,
            popupMenu_borderWidth=(0, 0), popupMenu_sortOrder=120,
            text_scale=.033, text_fg=LAB_TEXT, text_align=TextNode.ALeft, text_pos=(.024, -.010),
            frameSize=(0, width, -.035, .035), frameColor=LAB_FIELD, relief=DGG.FLAT,
            pos=(x, 0, z), command=command, highlightColor=LAB_FIELD_FOCUS,
            popupMarker_pos=(width-.032, 0, 0), popupMarker_scale=.026,
            popupMarker_frameSize=(-.42, .42, -.50, .50),
            popupMarker_relief=DGG.FLAT, popupMarker_frameColor=(0, 0, 0, 0),
            popupMarker_text="▼", popupMarker_text_font=self.font,
            popupMarker_text_fg=MUTED, popupMarker_text_scale=.62,
            popupMarker_text_align=TextNode.ACenter, popupMarker_text_pos=(0, -.165),
            popupMarkerBorder=(0, 0), before_popup=self._prepare_popup)
        self._option_menus.append(menu)
        if parameter is not None:
            self.bind_parameter(menu, parameter)
        return menu

    def build_ui(self):
        from ui.lab_workbench import build_workbench

        build_workbench(self)

    def read_options(self):
        config = self.engineered_config or DESIGN_VEHICLES[self.vehicle_menu.selectedIndex].config
        mode = tuple(MANEUVERS)[self.maneuver_menu.selectedIndex]
        defaults = self.default_options(mode)
        available = active_fields(mode, finite_drivetrain=config.finite_drivetrain)

        def read(key, default, **kwargs):
            return self.read_field(key, **kwargs) if key in available else default

        esc_idx = self.esc_menu.selectedIndex
        spec = self._selected_chassis_spec()
        external = spec is not None
        ctrl_mode = spec.id if external else "native"
        active_versions = spec.versions if (external and spec.versions) else CONTROLLER_VERSIONS
        ver_idx = min(self.controller_version_menu.selectedIndex, len(active_versions) - 1)
        duration = (
            self.read_field("duration", optional=True) or 60.0
            if mode in BRAKING_MANEUVERS
            else self.read_field("duration")
        )
        options = LabOptions(vehicle_id=defaults.vehicle_id, maneuver=mode,
            speed_kph=self.read_field("speed"), friction=self.read_field("mu"), duration=duration,
            steering_deg=read("steer", defaults.steering_deg,
                              bounds=(-config.steering_degrees, config.steering_degrees)),
            onset=read("onset", defaults.onset), radius_m=read("radius", defaults.radius_m),
            right_friction=read("right_mu", defaults.right_friction),
            bump_height_m=read("bump_height", defaults.bump_height_m),
            bump_length_m=read("bump_length", defaults.bump_length_m),
            bump_distance_m=read("bump_distance", defaults.bump_distance_m),
            cg_height=self.read_field("cg", optional=True),
            tire_reference_load=self.read_field("tire_load", optional=True),
            abs_enabled=self.abs_menu.selectedIndex == 0 and not external,
            esc_enabled=esc_idx == 1,
            controller_mode=ctrl_mode,
            controller_version=active_versions[ver_idx],
            brake_demand=read("brake_demand", defaults.brake_demand),
            sweep_end_kph=read("sweep_end", defaults.sweep_end_kph),
            sine_freq_hz=read("sine_freq", defaults.sine_freq_hz),
            chirp_end_hz=read("chirp_end", defaults.chirp_end_hz),
            dwell_s=read("dwell", defaults.dwell_s),
            road_class=ROAD_CLASSES[self.road_class_menu.selectedIndex],
            feedback_source=FEEDBACK_SOURCES[self.feedback_menu.selectedIndex],
            tire_model=TIRE_MODELS[self.tire_model_menu.selectedIndex])
        if "onset" in available and options.onset >= options.duration:
            raise LabInputError("onset", "输入起始须小于试验时长，否则试验结束前不会施加输入。")
        return options

    def refresh_parameter_availability(self):
        mode = tuple(MANEUVERS)[self.maneuver_menu.selectedIndex]
        config = self.engineered_config or DESIGN_VEHICLES[self.vehicle_menu.selectedIndex].config
        available = active_fields(mode, finite_drivetrain=config.finite_drivetrain)
        for key, entry in (*self.entries.items(), *(("manual."+key, entry)
                            for key, entry in self.manual_entries.items())):
            enabled = key in available
            if not enabled:
                entry["focus"] = 0
            entry["state"] = DGG.NORMAL if enabled else DGG.DISABLED
            entry["frameColor"] = (LAB_FIELD_FOCUS if entry.guiItem.getFocus()
                                    else LAB_FIELD) if enabled else DISABLED_FIELD
            fg = LAB_TEXT if enabled else DISABLED_INK
            entry["text_fg"] = fg
            entry.guiItem.getTextNode().setTextColor(*fg)
            for state in range(entry["numStates"]):
                entry.guiItem.setTextDef(state, entry.onscreenText.textNode)
            entry.setTransparency(TransparencyAttrib.MAlpha)
            entry.setAlphaScale(1.0 if enabled else 0.45)
            self.field_labels[key].setFg(MUTED if enabled else DISABLED_INK)
        # 互斥参数共用同一槽位：(.30, .06) 为 bump_height / sine_freq / brake_demand；
        # (-.98, -.06) 为 bump_length / chirp_end / dwell。
        right_slot_active = ("sine_freq" if "sine_freq" in available else
                             "brake_demand" if "brake_demand" in available else "bump_height")
        for key in ("bump_height", "sine_freq", "brake_demand"):
            visible = key == right_slot_active
            for node in (self.entries[key], self.field_labels[key], self.field_targets[key]):
                node.show() if visible else node.hide()
        left_slot_active = ("chirp_end" if "chirp_end" in available else
                            "dwell" if "dwell" in available else "bump_length")
        for key in ("bump_length", "chirp_end", "dwell"):
            visible = key == left_slot_active
            for node in (self.entries[key], self.field_labels[key], self.field_targets[key]):
                node.show() if visible else node.hide()
        dist_visible = mode not in ("sine_with_dwell", "chirp_steer")
        for node in (self.entries["bump_distance"], self.field_labels["bump_distance"],
                     self.field_targets["bump_distance"]):
            node.show() if dist_visible else node.hide()
        road_active = mode == "iso_rough_road"
        road_state = DGG.NORMAL if road_active else DGG.DISABLED
        self.road_class_menu["state"] = road_state
        self.road_class_menu["popupMarker_state"] = road_state
        self.road_class_menu["text_fg"] = INK if road_active else DISABLED_INK
        self._sync_stability_controls()
        maintains_speed = ((mode in PATH_MANEUVERS and mode not in CIRCLE_BRAKING_MANEUVERS
                            and mode != "quasi_steady_circle") or mode in ("iso_rough_road", "chirp_steer"))
        self.field_labels["speed"].setText("目标车速 km/h" if maintains_speed else "初速 km/h")
        self.field_labels["duration"].setText("停稳上限 s" if mode in BRAKING_MANEUVERS else "时长 s")
        self.field_labels["right_mu"].setText("突变后附着 μ" if mode == "mu_jump_cornering_braking"
                                             else "右侧附着 μ")
        braking_note = ("制动工况默认跑到车速归零自动结束，停稳上限仅作防超时保护（留空默认 60 s）。"
                        if mode in BRAKING_MANEUVERS else "灰色项不参与本工况；质心/轮胎基准留空采用模型值。")
        self.parameter_hint.setText(MANEUVER_HINTS[mode] + "\n" + braking_note)
        ready = mode not in ("ride_bump", "ride_braking") or config.unsprung_enabled or self._uses_fast_cpp()
        self.start_button["state"] = DGG.NORMAL if ready else DGG.DISABLED
        self.start_button["text"] = "开始试验" if ready else "需导入独立轮心模型"
        self.manual_button.show() if mode == "manual" else self.manual_button.hide()
        if mode != "manual":
            self.manual_panel.hide()

    def _sync_stability_controls(self):
        spec = self._selected_chassis_spec()
        external = spec is not None
        abs_state = DGG.DISABLED if external else DGG.NORMAL
        self.abs_menu["state"] = abs_state
        self.abs_menu["popupMarker_state"] = abs_state
        self.abs_menu["text"] = spec.lab_abs_label if external else self.abs_menu.get()
        self.abs_menu["text_fg"] = DISABLED_INK if external else INK
        has_versions = bool(external and len(spec.versions) > 1)
        ver_state = DGG.NORMAL if has_versions else DGG.DISABLED
        self.controller_version_menu["state"] = ver_state
        self.controller_version_menu["popupMarker_state"] = ver_state
        self.controller_version_menu["text_fg"] = INK if has_versions else DISABLED_INK
        if not external:
            adv_label = "高级参数 ›"
        elif spec.id == "coord_abs_dyc":
            adv_label = "高级/DYC ›"
        else:
            adv_label = f"高级/{spec.lab_tag[:6]} ›"
        self.advanced_button["text"] = adv_label

    def select_stability_control(self, _selection):
        self._sync_stability_controls()

    def read_field(self, key, **options):
        return read_number(self.entries[key].get(), key, **options)

    def show_error(self, message, error=None):
        """外部输入错误就地定位；旧试验数据保留，物理失败记录另由运行状态管理。"""
        if error is not None:
            log_error(message, error)
            message += "："+error_text(error)
        if isinstance(error, LabInputError):
            self.blur_entries()
            if error.key.startswith("manual."):
                self.advanced_panel.hide()
                self.manual_panel.show()
                entry = self.manual_entries[error.key.split(".")[1]]
            else:
                self.manual_panel.hide()
                if error.key not in ("speed", "mu"):
                    self.advanced_panel.show()
                entry = self.entries[error.key]
            entry["focus"] = 1
        self.notice.error(message)

    def choose_vehicle(self, label):
        design = DESIGN_VEHICLES[self.vehicle_menu.selectedIndex]
        imported = self.engineered_config is not None
        if imported and design.id == self.engineered_vehicle_id:
            self.refresh_configuration_note()
            return
        self.engineered_config = None
        self.engineered_vehicle_id = None
        self.parameter_metadata = None
        self._config_source_label = "工程模型"
        self.refresh_configuration_note()
        if self.record is None and self.run_state is None:
            self.scene.set_vehicle(design, design.config)
            self.scene.frame_vehicle()
            self.model_note.setText(f"{design.name} · 车型默认")
        self.notice.setText("车型已切换，原导入工程配置已解除。" if imported else f"已选择 {design.name}。")

    def refresh_configuration_note(self):
        config = self.engineered_config or DESIGN_VEHICLES[self.vehicle_menu.selectedIndex].config
        source = self._config_source_label if self.engineered_config is not None else "车型默认"
        if config.unsprung_enabled or self._uses_fast_cpp():
            note = f"{source} · 独立轮心"
        else:
            note = f"{source} · 无独立轮心"
        self.configuration_note.setText(note)
        self.refresh_parameter_availability()

    def sync_ue5_vehicle(self):
        """从磁盘热同步 UE5 海岸车库当前座驾（含硬件调校与 L3 底盘控制）。"""
        self.record_menu.hide()
        try:
            loaded = WorkspaceVehicle.load(self.workspace_path)
        except (OSError, ValueError, KeyError, TypeError) as error:
            self.show_error("读取游戏座驾失败，原配置保留", error)
            return
        vehicle = loaded if loaded is not None else self.workspace_vehicle
        if vehicle is None:
            self.show_error("尚未找到游戏座驾，请先在车库选车或在此保存。")
            return
        self.workspace_vehicle = vehicle
        if self.run_state is not None:
            self.run_state.paused = True
        self.playing = False
        self.sync_transport_buttons()
        self.blur_entries()
        self.notice.dismiss()
        self._apply_workspace_vehicle(vehicle, initial=False)

    def import_engineering(self, path):
        try:
            document = json.loads(Path(path).read_text(encoding="utf-8"))
            design = DESIGN_VEHICLES[self.vehicle_menu.selectedIndex]
            config = config_from_document(document, design.config)
            metadata = document.get("metadata", {})
            if not isinstance(metadata, dict):
                raise TypeError("工程文件metadata须为对象，不能是数组或空值")
            validate_fit_metadata(metadata)
            validate_suspension_metadata(metadata)
        except (OSError, ValueError, KeyError, TypeError) as error:
            self.show_error("工程配置载入失败，原配置未更改", error)
            return
        self.notice.dismiss()
        self.engineered_config, self.parameter_metadata = config, metadata
        self.engineered_vehicle_id = design.id
        self._config_source_label = "工程模型"
        self.refresh_configuration_note()
        self.entries["mu"].enterText(str(config.road_friction))
        self.entries["cg"].enterText("")
        self.entries["tire_load"].enterText("")
        basis = metadata.get("basis", "已导入自定义车辆工程配置")
        if self.run_state is None and self.record is None:
            self.model_note.setText(f"{design.name} · 导入工程模型")
        else:
            basis += "；新配置将于下次试验生效。"
        self.notice.setText(basis)
        self.record_menu.hide()

    def _pick_file(self, title, filetypes):
        import tkinter as tk
        from tkinter import filedialog

        was_playing = self.playing
        self.playing = False
        dialog = tk.Tk()
        dialog.withdraw()
        try:
            dialog.attributes("-topmost", True)
            dialog.lift()
            path = filedialog.askopenfilename(parent=dialog, title=title, filetypes=filetypes)
        finally:
            dialog.destroy()
        if not path:
            self.playing = was_playing
        return path

    def open_engineering(self):
        path = self._pick_file("导入完整车辆工程模型", [("车辆工程JSON", "*.json")])
        if path:
            self.import_engineering(path)

    def import_suspension_bench(self, path):
        """对当前选定硬件换算部件数据；不触碰已运行记录或物理世界。"""
        try:
            raw = Path(path).read_bytes()
            base = self.engineered_config or DESIGN_VEHICLES[self.vehicle_menu.selectedIndex].config
            config, report = fit_bench(json.loads(raw), base)
            folder = self.output/("suspension-bench-"+datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ"))
            folder.mkdir(parents=True, exist_ok=False)
            (folder/"input.json").write_bytes(raw)
            save_vehicle_config(folder/"base-vehicle.json", base, metadata=self.parameter_metadata)
            (folder/"fit-report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2,
                                                          allow_nan=False), encoding="utf-8")
            if not report["passed"]:
                self.show_error("部件数据不符合当前线性本构，未应用；验证误差见台架报告。")
                return
            metadata = dict(self.parameter_metadata or {})
            metadata["suspension_calibration"] = report
            metadata["basis"] = ("已载入悬架合成基准数据；其余整车参数沿用当前模型" if report["input"]["source_kind"] == "synthetic"
                                 else "已载入悬架台架拟合数据；其余整车参数沿用当前模型")
            save_vehicle_config(folder/"candidate-vehicle.json", config, metadata=metadata)
            self.import_engineering(folder/"candidate-vehicle.json")
            self.advanced_panel.hide()
        except (OSError, ValueError, KeyError, TypeError, ArithmeticError) as error:
            self.show_error("悬架台架载入失败，原配置未更改", error)

    def open_suspension_bench(self):
        path = self._pick_file("导入悬架部件台架数据", [("悬架台架JSON", "*.json")])
        if path:
            self.import_suspension_bench(path)

    def set_options(self, options):
        self.vehicle_menu.set(next(i for i, design in enumerate(DESIGN_VEHICLES) if design.id == options.vehicle_id))
        self.blur_entries()
        self.maneuver_menu.set(tuple(MANEUVERS).index(options.maneuver), fCommand=0)
        self.select_maneuver_plot(options.maneuver)
        for key, value in (("speed", options.speed_kph), ("mu", options.friction),
                           ("duration", options.duration), ("steer", options.steering_deg),
                           ("onset", options.onset), ("radius", options.radius_m), ("right_mu", options.right_friction),
                           ("bump_height", options.bump_height_m), ("bump_length", options.bump_length_m),
                           ("bump_distance", options.bump_distance_m), ("sweep_end", options.sweep_end_kph),
                           ("sine_freq", options.sine_freq_hz), ("chirp_end", options.chirp_end_hz),
                           ("dwell", options.dwell_s), ("brake_demand", options.brake_demand)):
            self.entries[key].enterText(str(value))
        self.abs_menu.set(0 if options.abs_enabled else 1)
        self.esc_menu.set(self._esc_index_for_mode(options.controller_mode, options.esc_enabled))
        ver = options.controller_version if options.controller_version in CONTROLLER_VERSIONS else "v4.0"
        self.controller_version_menu.set(CONTROLLER_VERSIONS.index(ver), fCommand=0)
        self.road_class_menu.set(ROAD_CLASSES.index(options.road_class), fCommand=0)
        fb = options.feedback_source if options.feedback_source in FEEDBACK_SOURCES else "truth"
        self.feedback_menu.set(FEEDBACK_SOURCES.index(fb), fCommand=0)
        tm = options.tire_model if options.tire_model in TIRE_MODELS else None
        self.tire_model_menu.set(TIRE_MODELS.index(tm), fCommand=0)
        self.entries["cg"].enterText("" if options.cg_height is None else str(options.cg_height))
        self.entries["tire_load"].enterText("" if options.tire_reference_load is None else str(options.tire_reference_load))
        self.refresh_parameter_availability()

    def start_experiment(self, *, backend=None):
        resolved_backend = getattr(self, "solver_backend", "auto") if backend is None else backend
        uses_fast_cpp = resolved_backend != "reference" and fast_backend_available()
        try:
            options = self.read_options()
            config = self.engineered_config or vehicle_design(options.vehicle_id).config
            if options.maneuver in ("ride_bump", "ride_braking") and not config.unsprung_enabled and not uses_fast_cpp:
                self.show_error("新试验未开始：当前车型缺少独立轮心模型，请从「记录 → 导入车辆模型」载入。")
                return
            manual_command = self.read_manual_command(config) if options.maneuver == "manual" else None
        except ValueError as error:
            self.show_error("新试验未开始，已有结果仍属上次试验", error)
            return
        self.notice.dismiss()
        if self.run_state is not None:
            self.run_state.close()
            self.run_state = None
        self.record = None
        self.playing = False
        self.pointer_pressed = False
        self._presented_run_state = None
        self.sync_transport_buttons()
        self.blur_entries()
        self.advanced_panel.hide()
        self.manual_panel.hide()
        self.details_panel.hide()
        self.record_menu.hide()
        self.clear_current_result()
        try:
            self.run_state = LabExperiment(options, config=self.engineered_config,
                                           parameter_metadata=self.parameter_metadata,
                                           backend=resolved_backend)
        except (ArithmeticError, ValueError, RuntimeError, OSError) as error:
            self.status.setText("初始化失败")
            self.show_error("试验初始化失败", error)
            return
        self.run_state.paused = self.run_state.done
        self.scene.set_vehicle(self.run_state.design, self.run_state.config)
        self.scene.set_trial(options, self.run_state.snapshots[0].player)
        basis = "原厂参数" if options.vehicle_id.startswith("gr86") else "设计模型"
        if self.engineered_config is not None:
            basis = "自定义模型"
        backend_label = "高速求解" if self.run_state.backend == "fast_cpp" else "参照求解"
        self.model_note.setText(f"{self.run_state.design.name} · {basis} · {backend_label}")
        self.notice.setText("仿真计算中，暂停后可拖动时间轴逐帧查看。")
        self.manual_panel.show() if options.maneuver == "manual" else self.manual_panel.hide()
        self.manual_button.show() if options.maneuver == "manual" else self.manual_button.hide()
        if options.maneuver == "manual":
            self.run_state.manual_command = manual_command
        self.refresh_plots()
        self.show_sample(0)

    def apply_preset(self, selection):
        self.blur_entries()
        mode = tuple(MANEUVERS)[tuple(MANEUVERS.values()).index(selection)]
        options = self.default_options(mode)
        for key, value in (("speed", options.speed_kph), ("duration", options.duration),
                           ("onset", options.onset)):
            self.entries[key].enterText(str(value))
        if mode in (*NEW_BRAKING_MANEUVERS, "quasi_steady_circle", "iso_rough_road", "sine_steer", *ENGINEERING_PRESETS):
            available = active_fields(mode)
            for key, value in (("mu", options.friction), ("radius", options.radius_m),
                               ("right_mu", options.right_friction), ("steer", options.steering_deg),
                               ("sweep_end", options.sweep_end_kph), ("sine_freq", options.sine_freq_hz),
                               ("chirp_end", options.chirp_end_hz), ("dwell", options.dwell_s),
                               ("brake_demand", options.brake_demand)):
                if key in available:
                    self.entries[key].enterText(str(value))
        if mode == "iso_rough_road":
            self.road_class_menu.set(ROAD_CLASSES.index(options.road_class), fCommand=0)
        self.select_maneuver_plot(mode)
        self.refresh_parameter_availability()

    def default_options(self, mode):
        design = DESIGN_VEHICLES[self.vehicle_menu.selectedIndex]
        config = self.engineered_config or design.config
        options = LabOptions(vehicle_id=design.id, maneuver=mode, friction=config.road_friction)
        if mode in ENGINEERING_PRESETS:
            return replace(options, **ENGINEERING_PRESETS[mode])
        if mode in ("braking", "split_braking"):
            return replace(options, duration=30.)
        if mode in ("constant_radius", "double_lane_change"):
            return replace(options, speed_kph=60.)
        if mode == "quasi_steady_circle":
            return replace(options, speed_kph=18., sweep_end_kph=60., radius_m=40., duration=24.)
        if mode == "iso_rough_road":
            return replace(options, speed_kph=70., duration=6., road_class="C")
        if mode == "ride_bump":
            return replace(options, speed_kph=18., duration=3.)
        if mode == "ride_braking":
            return replace(options, speed_kph=30., duration=10., onset=.6)
        if mode == "cornering_braking":
            return replace(options, speed_kph=85., friction=.85, radius_m=80., onset=2., duration=30.)
        if mode == "steady_cornering_braking":
            return replace(options, speed_kph=75., friction=.85, radius_m=80., duration=30.)
        if mode == "mu_jump_cornering_braking":
            return replace(options, speed_kph=80., friction=.85, right_friction=.35,
                           radius_m=80., onset=2., duration=30.)
        if mode == "step_steer_braking":
            return replace(options, speed_kph=90., friction=.70, duration=30., steering_deg=3.5)
        return options

    def reset_parameters(self):
        mode = tuple(MANEUVERS)[self.maneuver_menu.selectedIndex]
        self.set_options(self.default_options(mode))
        for key, value in (("throttle", "0"), ("brake", "0"), ("gear", "1"), ("clutch", "100")):
            self.manual_entries[key].enterText(value)
        self.notice.dismiss()
        self.notice.setText("已重置当前工况参数，重新开始试验生效。")

    def select_maneuver_plot(self, mode):
        if mode == "quasi_steady_circle":
            self.set_plot_group("转向响应")
        elif mode == "full_throttle_accel":
            self.set_plot_group("动力传动")
        elif mode == "coastdown":
            self.set_plot_group("制动响应")
        elif mode in ("sine_with_dwell", "chirp_steer"):
            self.set_plot_group("横摆 / 侧向响应")
        elif mode == "fishhook":
            self.set_plot_group("车身侧偏 / 侧倾")
        elif mode in ("ride_bump", "iso_rough_road"):
            self.set_plot_group("车身 / 轮心振动")
        elif mode in (*PATH_MANEUVERS, "iso_3888_2"):
            self.set_plot_group("路径跟踪")
        elif mode in BRAKING_MANEUVERS:
            self.set_plot_group("制动响应")
        else:
            self.set_plot_group("转向响应")

    def sync_transport_buttons(self):
        if hasattr(self, "pause_button"):
            paused_run = self.run_state is not None and not self.run_state.done and self.run_state.paused
            self.pause_button["text"] = "继续" if paused_run else "暂停"
        if hasattr(self, "playback_button"):
            self.playback_button["text"] = "停放" if self.playing else "回放"

    def toggle_pause(self):
        if self.playing:
            self.playing = False
            self.sync_transport_buttons()
            return
        if self.run_state is not None and not self.run_state.done:
            self.run_state.paused = not self.run_state.paused
            self.playing = False
            if not self.run_state.paused:
                self.record = None
            self.sync_transport_buttons()
            return
        active = self.record if self.record is not None else self.run_state
        if active is not None:
            self.toggle_playback()

    def single_step(self):
        if self.run_state is None or self.run_state.done:
            active = self.record if self.record is not None else self.run_state
            if active is not None:
                self.playing = False
                self.show_sample(self.view_index+1)
                self.playhead = active.samples[self.view_index]["time"]
                self.sync_transport_buttons()
            else:
                self.show_error("尚无试验数据，请先开始试验。")
            return
        self.run_state.paused = True
        self.playing = False
        self.record = None
        try:
            self.run_state.step()
        except (ArithmeticError, ValueError, RuntimeError) as error:
            self.show_error("物理求解失败，已保留完成部分", error)
        self.refresh_plots()
        self.show_sample(len(self.run_state.samples)-1)
        self.sync_transport_buttons()

    def apply_manual(self):
        if tuple(MANEUVERS)[self.maneuver_menu.selectedIndex] != "manual":
            self.show_error("当前工况不使用手动执行器，请先选择“执行器输入”。")
            return
        design = DESIGN_VEHICLES[self.vehicle_menu.selectedIndex]
        run = self.run_state
        live = (run is not None and not run.done and run.options.maneuver == "manual"
                and run.options.vehicle_id == design.id)
        config = run.config if live else self.engineered_config or design.config
        try:
            command = self.read_manual_command(config)
            if live:
                run.manual_command = command
                self.record = None
            self.notice.dismiss()
            self.notice.setText("执行器请求已更新；仪表分别显示请求与实际响应" if live
                                else "初始执行器输入已确认，开始新试验后生效；已有结果保留。")
            self.blur_entries()
            self.manual_panel.hide()
        except ValueError as error:
            self.show_error("执行器输入未应用，原请求保持", error)

    def read_manual_command(self, config):
        values = {key: read_number(entry.get(), "manual."+key,
                    **({"bounds": (-1, len(config.gear_ratios))} if key == "gear" else {}))
                  for key, entry in self.manual_entries.items()
                  if config.finite_drivetrain or key not in ("gear", "clutch")}
        steering = self.read_field("steer", bounds=(-config.steering_degrees, config.steering_degrees))
        return VehicleCommand(steering=steering, throttle=values["throttle"]/100,
                              brake=values["brake"]/100,
                              direction=0 if config.finite_drivetrain else 1,
                              gear=int(values["gear"]) if config.finite_drivetrain else None,
                              clutch=values["clutch"]/100 if config.finite_drivetrain else None)

    def hide_manual(self):
        self.blur_entries()
        if self.hovered_parameter is not None and self.hovered_parameter.startswith("manual."):
            self.hovered_parameter = None
        self.manual_panel.hide()

    def show_manual(self):
        if tuple(MANEUVERS)[self.maneuver_menu.selectedIndex] == "manual":
            self.blur_entries()
            self.close_option_menus()
            self.advanced_panel.hide()
            self.details_panel.hide()
            self.record_menu.hide()
            self.manual_panel.show()

    def toggle_advanced(self):
        self.blur_entries()
        self.close_option_menus()
        self.manual_panel.hide()
        self.details_panel.hide()
        self.record_menu.hide()
        if self.advanced_panel.isHidden():
            self.advanced_panel.show()
        else:
            self.hovered_parameter = None
            self.advanced_panel.hide()

    def toggle_details(self):
        self.blur_entries()
        self.close_option_menus()
        self.advanced_panel.hide()
        self.manual_panel.hide()
        self.record_menu.hide()
        self.details_panel.show() if self.details_panel.isHidden() else self.details_panel.hide()

    def show_engineering(self):
        self.blur_entries()
        self.close_option_menus()
        self.advanced_panel.hide()
        self.manual_panel.hide()
        self.details_panel.hide()
        self.record_menu.hide()
        self.engineering_panel.show()

    def toggle_record_menu(self):
        self.blur_entries()
        self.close_option_menus()
        self.advanced_panel.hide()
        self.manual_panel.hide()
        self.details_panel.hide()
        self.record_menu.show() if self.record_menu.isHidden() else self.record_menu.hide()

    def hotkey(self, action):
        # DirectEntry的focus选项不随鼠标聚焦同步，必须读取PGEntry实际状态。
        if any(not panel.isHidden() for panel in (self.advanced_panel, self.manual_panel,
                self.details_panel, self.record_menu, self.parameter_help.root, self.engineering_panel.root,
                self.design_loop.root, self.driving_studio.root, self.schemes.root,
                self.notice.root)):
            return
        if not any(entry.guiItem.getFocus() and not entry.isHidden()
                   for entry in (*self.entries.values(), *self.manual_entries.values())):
            action()

    def escape(self):
        self.pointer_pressed = False
        if self.close_option_menus():
            return
        if not self.notice.root.isHidden():
            self.notice.dismiss()
            return
        self.blur_entries()
        if not self.schemes.root.isHidden():
            self.schemes.escape()
            return
        if not self.driving_studio.root.isHidden():
            self.driving_studio.escape()
            return
        if not self.design_loop.root.isHidden():
            self.design_loop.hide()
            return
        if not self.parameter_help.root.isHidden():
            self.parameter_help.hide()
            return
        if not self.engineering_panel.root.isHidden():
            self.engineering_panel.hide()
            return
        for panel in (self.manual_panel, self.details_panel, self.advanced_panel, self.record_menu):
            if not panel.isHidden():
                self.hovered_parameter = None
                panel.hide()
                return
        self.exit_lab()

    @staticmethod
    def published_strategies(published_dir: Path | None = None) -> list[dict]:
        """读取 Game 当前部署的 Lab 策略及兼容状态。"""
        catalog = StrategyCatalog(published_dir=published_dir)
        return [entry.to_dict() for entry in catalog.strategies.values() if entry.source == "published"]

    def save_test_drive_vehicle(self, vehicle, controller_profile, report, *, scheme_id=None):
        """按车型保留游戏装配，底盘更新为本次试验的配置。"""
        default_path = workspace_vehicle_path()
        path = default_path if self.workspace_path is None else self.workspace_path
        garage_dir = default_path.parent.parent / "career-garage"
        previous = WorkspaceVehicle.load(path) if path.is_file() else self.workspace_vehicle
        if previous is not None:
            profile = saved_vehicle(previous, vehicle.design_id, garage_dir).driving_profile
        else:
            saved = WorkspaceVehicle.load(garage_dir / f"{vehicle.design_id}.json")
            profile = vehicle.driving_profile if saved is None else saved.driving_profile
        chassis = VehicleDrivingSystemProfile.from_legacy(vehicle.config, controller_profile).chassis
        target_scheme = vehicle.scheme_id if scheme_id is None else scheme_id
        updated = replace(vehicle, report_path=str(report), scheme_id=target_scheme).with_driving_system(
            replace(profile, preset_name="lab_custom" if chassis != profile.chassis else profile.preset_name,
                    chassis=chassis)
        )
        if previous is not None and previous.design_id != vehicle.design_id:
            return select_vehicle(previous, updated, garage_dir, path)
        updated.save(path)
        return updated

    def active_record(self):
        if self.record is not None:
            return self.record
        return LabRecord.from_run(self.run_state) if self.run_state is not None else None

    def pin_baseline(self):
        record = self.active_record()
        if record is None:
            self.show_error("尚无试验结果，请先开始试验。")
            return
        if self.run_state is not None and not self.run_state.paused:
            self.show_error("请先暂停或完成试验，再设为对照 A。")
            return
        self.notice.dismiss()
        self.baseline = record
        opts = record.metadata["summary"]["options"]
        tag = control_mode_label(opts)
        prefix = f"{tag} · " if tag else ""
        self.notice.setText(f"已设为对照 A（{prefix}μ={opts['friction']:.2f}）")
        self.refresh_plots()
        self.present_summary(record.metadata["summary"])

    def clear_baseline(self):
        self.baseline = None
        self.notice.dismiss()
        self.notice.setText("已清除对照 A。")
        self.refresh_plots()
        active = self.record if self.record is not None else self.run_state
        if active is not None:
            summary = active.metadata["summary"] if self.record is not None else active.summary()
            self.present_summary(summary)
        else:
            self.baseline_label.setText("对照 A")
            self.baseline_value.setText("—")
            self.result.setText("固定 A 后比较")

    def refresh_plots(self):
        # 运行中直接读取数组，避免10Hz重复生成完整配置/源码摘要。
        active = self.record if self.record is not None else self.run_state
        for plot in self.plots:
            plot.update((self.baseline, active))
        if active is not None:
            duration = active.samples[-1]["time"]
            self.timeline["range"] = (0, max(duration, 1/120))
            self.timeline["pageSize"] = max(duration / 20, 1/120)
            snapshots = active.snapshots
            base_snaps = None if self.baseline is None else self.baseline.snapshots
            self.scene.trajectory(snapshots, base_snaps)

    def clear_current_result(self):
        """新试验尚无有效B；A基线仍保留供后续比较。"""
        self.view_index = 0
        self.playhead = 0.
        self.metric_label.setText("试验结果")
        self.metric.setText("—")
        self.candidate_label.setText("本次 B")
        self.candidate_value.setText("—")
        self.timing.setText("仿真 — · 计算 —")
        self.result.setText("等待有效 B" if self.baseline is not None else "固定 A 后比较")
        self.telemetry.setText("等待试验数据")
        self.wheel_telemetry.setText("")
        self.model_note.setText("等待新试验初始化")
        self._seeking = True
        self.timeline["range"] = (0, 1)
        self.timeline["value"] = 0
        self._seeking = False
        self.cursor_label.setText("t = —")
        self.refresh_plots()
        for plot in self.plots:
            plot.seek(0.)
        self.scene.clear_trial()

    def set_plot_group(self, selection):
        self.plot_menu.set(self.plot_menu["items"].index(selection), fCommand=0)
        names = ("制动响应", "转向响应", "横摆 / 侧向响应", "动力传动",
                 "四轮法向载荷", "四轮滑移率", "四轮制动压力", "轮胎力 / 轮速", "路径跟踪", "执行器响应",
                 "轮胎侧偏角", "附着利用率", "车身侧偏 / 侧倾", "左右载荷转移", "轮胎回正力矩",
                 "质心运动", "车身 / 轮心振动", "悬架行程 / 速度", "轮胎径向压缩",
                 "K&C 外倾 / 转角", "状态估计对比")
        groups = ((("speed",), ("ax",)), (("yaw",), ("steering_request", "steering")),
                  (("yaw",), ("ay",)),
                  (("rpm",), ("gear", "engine_throttle")),
                  (("sample_load_fl", "sample_load_fr"), ("sample_load_rl", "sample_load_rr")),
                  (("kappa_fl", "kappa_fr"), ("kappa_rl", "kappa_rr")),
                  (("pressure_fl", "pressure_fr"), ("pressure_rl", "pressure_rr")),
                  (("fx_fl", "fy_fl"), ("omega_fl", "omega_rl")), (("path_error",), ("speed",)),
                  (("throttle_request", "engine_throttle"), ("brake_request", "pressure_fl")),
                  (("alpha_fl", "alpha_fr"), ("alpha_rl", "alpha_rr")),
                  (("utilization_fl", "utilization_fr"), ("utilization_rl", "utilization_rr")),
                  (("beta",), ("roll",)), (("ltr_front",), ("ltr_rear",)),
                  (("mz_fl", "mz_fr"), ("mz_rl", "mz_rr")),
                  (("cg_ax", "cg_ay"), ("cg_beta",)),
                  (("sprung_az",), ("hub_az_fl", "hub_az_rl")),
                  (("travel_fl", "travel_rl"), ("travel_rate_fl", "travel_rate_rl")),
                  (("radial_fl", "force_radial_fl"), ("radial_rl", "force_radial_rl")),
                  (("camber_fl", "camber_fr"), ("kc_steer_fl", "kc_steer_rl")),
                  (("speed", "est_speed"), ("beta", "est_beta")))
        for plot, keys in zip(self.plots, groups[names.index(selection)]):
            plot.keys = keys
        self.refresh_plots()
        for plot in self.plots:
            plot.seek(self.view_index/120)

    def show_sample(self, index):
        active = self.record if self.record is not None else self.run_state
        if active is None:
            return
        self.view_index = max(0, min(index, len(active.samples)-1))
        row = active.samples[self.view_index]
        snapshot = active.snapshots[self.view_index]
        self.scene.apply(snapshot)
        slips = ["—" if row[f"kappa_{wheel}"] is None else f"{row[f'kappa_{wheel}']:+.3f}"
                 for wheel in ("fl", "fr", "rl", "rr")]
        loads = [f"{row[f'load_{wheel}']:.0f}" for wheel in ("fl", "fr", "rl", "rr")]
        abs_state = "/".join("●" if row[f"abs_{wheel}"] else "○" for wheel in ("fl", "fr", "rl", "rr"))
        clutch = "—" if row["clutch"] is None else f"{row['clutch']:.0%}"
        clutch_request = "自动" if row["clutch_request"] is None else f"{row['clutch_request']:.0%}"
        gear_request = "自动" if row["gear_request"] is None else str(row["gear_request"])
        engine_throttle = "—" if row["engine_throttle"] is None else f"{row['engine_throttle']:.0%}"
        self.telemetry.setText(f"t  {row['time']:.3f} s   #{row['tick']}\n"
            f"车速     {row['speed']:7.2f} km/h\n"
            f"纵向     {row['ax']:+7.3f} m/s²\n"
            f"横向     {row['ay']:+7.3f} m/s²\n"
            f"横摆     {row['yaw']:+7.3f} rad/s\n"
            f"转角 请求 / 实际\n{row['steering_request']:+.2f}° / {row['steering']:+.2f}°\n"
            f"油门请求 {row['throttle_request']:.0%} / 响应 {engine_throttle}\n"
            f"制动请求 {row['brake_request']:.0%}\n"
            f"挡位 {gear_request} / {row['gear']}\n离合 {clutch_request} / {clutch}\n"
            f"转速 {row['rpm']:.0f} rpm")
        self.wheel_telemetry.setText(f"四轮接触信号\nABS  {abs_state}\n\n"
            f"滑移 FL/FR  {slips[0]} / {slips[1]}\n"
            f"       RL/RR  {slips[2]} / {slips[3]}\n"
            f"\n"
            f"施力轮荷 FL/FR  {loads[0]} / {loads[1]} N\n"
            f"       RL/RR  {loads[2]} / {loads[3]} N\n\n"
            f"压力 FL/FR  {row['pressure_fl']:.0%} / {row['pressure_fr']:.0%}\n"
            f"       RL/RR  {row['pressure_rl']:.0%} / {row['pressure_rr']:.0%}")
        for plot in self.plots:
            plot.seek(row["time"])
        self._seeking = True
        self.timeline["value"] = row["time"]
        self._seeking = False
        self.cursor_label.setText(f"t = {row['time']:.3f} s")

    def seek(self):
        # PGSlider的程序写值也会延迟发ADJUST；只有实际拖动才是分析输入。
        if self._seeking or not self.pointer_pressed:
            return
        if self.run_state is None and self.record is None:
            self._seeking = True
            self.timeline["value"] = 0
            self._seeking = False
            return
        self.playing = False
        if self.run_state is not None and not self.run_state.paused:
            self.run_state.paused = True
        self.playhead = self.timeline.getValue()
        self.show_sample(round(self.playhead*120))
        if hasattr(self, "sync_transport_buttons"):
            self.sync_transport_buttons()

    def set_pointer(self, pressed, event=None, *, track=False):
        # DirectGUI会屏蔽全局mouse1；按下从滑块自身进入，释放前消费最后位置。
        if pressed and track and self.engine.mouseWatcherNode.hasMouse():
            active = self.record if self.record is not None else self.run_state
            if active is not None:
                mouse = self.engine.mouseWatcherNode.getMouse()
                left_x = self.timeline.getRelativePoint(self.engine.render2d, (mouse.x, 0, mouse.y)).x
                low_x, high_x = self.timeline["frameSize"][0], self.timeline["frameSize"][1]
                if high_x > low_x:
                    ratio = max(0., min(1., (left_x - low_x) / (high_x - low_x)))
                    lo, hi = self.timeline["range"]
                    self.pointer_pressed = True
                    self.timeline.guiItem.setValue(lo + ratio * (hi - lo))
                    self.seek()
                    return
        if not pressed:
            self.seek()
        self.pointer_pressed = pressed

    def toggle_playback(self):
        active = self.record if self.record is not None else self.run_state
        if active is None:
            self.show_error("尚无可回放数据，请先运行或载入试验。")
            return
        if self.run_state is not None:
            self.run_state.paused = True
        self.playing = not self.playing
        self.pointer_pressed = False
        self.playhead = active.samples[self.view_index]["time"]
        if self.playing and self.playhead >= active.samples[-1]["time"]:
            self.playhead = 0.
            self.show_sample(0)
        self.sync_transport_buttons()

    def set_play_speed(self, selection):
        self.play_speed = {"1×": 1., "0.25×": .25, "0.5×": .5, "2×": 2.}[selection]
        if hasattr(self, "play_speed_button"):
            self.play_speed_button["text"] = selection

    def cycle_play_speed(self):
        current = next((label for label, factor in (("0.25×", .25), ("0.5×", .5), ("1×", 1.), ("2×", 2.))
                        if abs(self.play_speed - factor) < 1e-6), "1×")
        next_label = PLAY_SPEEDS[(PLAY_SPEEDS.index(current) + 1) % len(PLAY_SPEEDS)]
        self.set_play_speed(next_label)

    def cycle_camera(self):
        self.scene.camera_mode = (self.scene.camera_mode+1)%3
        if self.run_state is None and self.record is None:
            self.scene.frame_vehicle()
        else:
            self.show_sample(self.view_index)

    def export(self):
        record = self.active_record()
        if record is None:
            self.show_error("尚无可导出数据，请先运行试验。")
            return
        try:
            folder = self.output/datetime.now(UTC).astimezone().strftime("%Y%m%d-%H%M%S-%f")
            self.last_report = export_record(record, folder, self.baseline)
            self.notice.dismiss()
            self.notice.setText("已导出 CSV 和报告，可从“记录”菜单打开")
        except (OSError, ValueError) as error:
            self.show_error("导出失败，请重试；未覆盖以前的导出", error)

    def open_report(self):
        self.record_menu.hide()
        if self.last_report is not None:
            try:
                os.startfile(self.last_report)
            except OSError as error:
                self.show_error("报告未能打开", error)
        else:
            self.show_error("尚无已导出报告，请先导出CSV和报告。")

    def open_record(self):
        self.record_menu.hide()
        path = self._pick_file("选择实验记录", [("实验记录", "experiment.json")])
        if path:
            self.import_record(Path(path).parent)

    def latest_live_telemetry_folder(self):
        from ue5_telemetry import live_telemetry_root

        root = live_telemetry_root()
        if not root.is_dir():
            return None
        candidates = [
            child for child in root.iterdir()
            if child.is_dir() and (child / "experiment.json").is_file()
        ]
        if not candidates:
            return None
        return max(candidates, key=lambda p: p.stat().st_mtime)

    def open_live_telemetry(self):
        self.record_menu.hide()
        latest = self.latest_live_telemetry_folder()
        if latest is None:
            self.show_error("尚无实驾记录，请在驾驶中按 F9 录制。")
            return
        self.import_record(latest)

    def open_telemetry_as_driving_dataset(self):
        self.record_menu.hide()
        self.driving_studio.show(tab="datasets", telemetry_folder=self.latest_live_telemetry_folder())

    def import_record(self, folder):
        try:
            record = load_record(folder)
            options = LabOptions(**record.metadata["summary"]["options"])
            design = vehicle_design(options.vehicle_id)
            config = load_vehicle_config(Path(folder)/"vehicle.json", design.config)
        except (OSError, ValueError, KeyError, TypeError) as error:
            self.show_error("记录载入失败，当前试验仍保留", error)
            return False
        if self.run_state is not None:
            self.run_state.close()
            self.run_state = None
        self.record = record
        self.playing = False
        self.pointer_pressed = False
        self._presented_run_state = None
        self.sync_transport_buttons()
        self.blur_entries()
        self.advanced_panel.hide()
        self.details_panel.hide()
        self.notice.dismiss()
        self.manual_panel.hide()
        self.set_options(options)
        baseline_path = Path(folder)/"baseline-A"
        baseline_error = None
        if baseline_path.is_dir():
            try:
                self.baseline = load_record(baseline_path)
            except (OSError, ValueError, KeyError, TypeError) as error:
                baseline_error = error
        self.engineered_config = config
        self.engineered_vehicle_id = design.id
        self.parameter_metadata = record.metadata.get("parameter_metadata")
        self._config_source_label = "已保存模型"
        self.refresh_configuration_note()
        self.scene.set_vehicle(design, config)
        self.scene.set_trial(options, record.snapshots[0].player)
        is_live = record.metadata.get("mode") == "ue5_live_drive"
        if is_live:
            ctx = record.metadata.get("drive_context") or {}
            map_tag = ctx.get("map_id", "UE5")
            src_tag = ctx.get("control_source", "human")
            self.model_note.setText(f"{record.metadata['vehicle_name']} · [UE5实驾] {map_tag} ({src_tag})")
            self.status.setText("实驾复盘")
        else:
            self.model_note.setText(f"{record.metadata['vehicle_name']} · 已保存试验模型")
            self.status.setText("记录分析")
        if baseline_path.is_dir() and baseline_error is None and self.baseline is not None:
            a_tag = control_mode_label(self.baseline.metadata["summary"]["options"]) or "对照"
            b_tag = control_mode_label(record.metadata["summary"]["options"]) or "当前"
            self.notice.setText(f"已载入保存的试验与对照 A（A {a_tag} / B {b_tag}）。")
        elif is_live:
            self.notice.setText("已载入游戏实驾记录，可在图表与视窗中回看分析。")
        else:
            self.notice.setText("已载入保存的试验记录。")
        self.present_summary(record.metadata["summary"])
        self.refresh_plots()
        self.show_sample(0)
        if baseline_error is not None:
            self.show_error("A 基线载入失败，B 记录已载入", baseline_error)
        return True

    def recalculate_record(self):
        self.record_menu.hide()
        record = self.active_record()
        if record is None:
            self.show_error("尚无可复算记录，请先运行或载入试验。")
            return
        if self.run_state is not None and not self.run_state.paused:
            self.show_error("先暂停或完成实验再复算。")
            return
        self.playing = False
        self.record = record
        if self.run_state is not None:
            self.run_state.close()
            self.run_state = None
        try:
            actual = recalculate(record)
        except (ArithmeticError, ValueError, RuntimeError, OSError) as error:
            self.show_error("复算失败，原记录仍可查看和导出", error)
            return
        self.notice.dismiss()
        self.baseline, self.record = record, actual
        exact = record.samples == actual.samples
        self.notice.setText("逐拍真实信号完全一致" if exact else "复算存在信号差异，A/B已保留")
        self.status.setText("复算分析")
        self.present_summary(actual.metadata["summary"])
        self.refresh_plots()
        self.show_sample(0)

    def resize(self):
        from ui.lab_workbench import VIEWPORT

        aspect = self.engine.getAspectRatio()
        win = self.engine.win
        self._last_viewport_size = (win.getXSize(), win.getYSize()) if win is not None else aspect
        scale = min(1., aspect/(16/9))
        self.root.setScale(scale)
        view = self.engine.cam.node().getDisplayRegion(0)
        left, right, bottom, top = VIEWPORT
        view.setDimensions(.5+left*scale/(2*aspect), .5+right*scale/(2*aspect),
                           .5+bottom*scale/2, .5+top*scale/2)
        self.engine.camLens.setAspectRatio((right-left)/(top-bottom))
        self.scene.frame_vehicle()

    def present_summary(self, summary):
        distance = summary.get("stopping_distance_m")
        value = distance if distance is not None else summary["distance_m"]
        self.metric_label.setText("停车距离" if distance is not None else "行驶距离")
        self.metric.setText(f"{value:.2f} m")
        b_tag = control_mode_label(summary["options"])
        b_label = f"B · {b_tag}" if b_tag else "本次 B"
        a_label = "对照 A"
        self.candidate_label.setText(b_label)
        self.candidate_value.setText(f"{value:.2f} m")
        self.baseline_label.setText(a_label)
        self.baseline_value.setText("—")
        self.result.setText("固定 A 后比较")
        self.result.setFg(MUTED)
        if self.baseline is not None:
            old_summary = self.baseline.metadata["summary"]
            old = old_summary.get("stopping_distance_m")
            old_value = old if old is not None else old_summary["distance_m"]
            a_tag = control_mode_label(old_summary["options"])
            a_label = f"A · {a_tag}" if a_tag else "对照 A"
            self.baseline_label.setText(a_label)
            self.baseline_value.setText(f"{old_value:.2f} m")
            comparable = (old_summary["options"]["maneuver"] == summary["options"]["maneuver"]
                          and (old is None) == (distance is None))
            if comparable:
                delta = value-old_value
                self.result.setText(f"Δ (B − A)   {delta:+.2f} m")
                self.result.setFg(LAB_ACCENT_A if distance is not None and delta < 0 else INK)
            else:
                self.result.setText("工况或距离定义不同，仅并列展示")
        longest = max(len(a_label), len(b_label))
        slot_scale = .023 if longest > 13 else .025 if longest > 10 else .027
        self.baseline_label.setScale(slot_scale)
        self.candidate_label.setScale(slot_scale)
        self.timing.setText(f"仿真 {summary['simulation_seconds']:.2f} s · 计算 {summary['compute_seconds']:.2f} s")

    def update(self, task):
        win = self.engine.win
        viewport_size = (win.getXSize(), win.getYSize()) if win is not None else self.engine.getAspectRatio()
        if self._last_viewport_size != viewport_size:
            self.resize()
        self.design_loop.update()
        self.driving_studio.update()
        run = self.run_state
        if run is not None:
            if not run.paused and not run.done:
                try:
                    run.advance()
                except (ArithmeticError, ValueError, RuntimeError) as error:
                    self.show_error("物理求解失败，已停止并保留记录", error)
                self.show_sample(len(run.samples)-1)
            run_token = (id(run), len(run.samples), run.paused, run.done, run.reason, self.baseline is not None)
            if run_token != self._presented_run_state or (run.done and self.record is None):
                labels = {"stopped": "制动完成", "time_limit": "时长完成", "collision": "碰撞终止",
                          "reset": "复位终止", "failed": "求解失败", "corridor_finished": "已驶出走廊",
                          "infeasible_precheck": "预检不可行", "steady_state_not_reached": "未达稳态"}
                summary = run.summary()
                status_text = labels.get(run.reason, run.reason or "试验完成") if run.done else "已暂停" if run.paused else "离线计算中"
                if run.reason in ("corridor_finished", "time_limit") and run.options.maneuver == "iso_3888_2":
                    rep = summary["iso_3888_2_report"]
                    if not rep["completed_corridor"]:
                        status_text = "走廊未完成" + (f" · 碰桩 {rep['hit_count']} 个" if rep["hit_count"] else "")
                    else:
                        status_text = "走廊通过 (0 桩)" if rep["passed"] else f"走廊碰桩 {rep['hit_count']} 个"
                elif run.reason == "time_limit" and run.options.maneuver == "fishhook":
                    rep = summary["fishhook_report"]
                    status_text = "鱼钩试验未完成"
                    if rep["two_wheel_lift"]:
                        status_text = "鱼钩双轮离地"
                    elif rep["completed"]:
                        status_text = "鱼钩无离地"
                self.status.setText(status_text)
                self.present_summary(summary)
                self._presented_run_state = run_token
            if run.done and self.record is None:
                self.record = LabRecord.from_run(run)
                if self.baseline is not None:
                    changes = changed_conditions(self.baseline, self.record)
                    self.notice.setText(f"B 已完成；与 A 的条件差异 {len(changes)} 项，可导出核对")
                self.refresh_plots()
                self.sync_transport_buttons()
        if perf_counter()-self.last_plot >= .1:
            if run is not None and not run.paused and not run.done:
                self.refresh_plots()
            self.last_plot = perf_counter()
        if self.playing:
            active = self.record if self.record is not None else run
            if active is None or not active.samples:
                self.playing = False
                self.sync_transport_buttons()
            else:
                dt = min(self.engine.clock.getDt(), .1)
                self.playhead += dt*self.play_speed
                self.show_sample(round(self.playhead*120))
                if self.playhead >= active.samples[-1]["time"]:
                    self.playing = False
                    self.sync_transport_buttons()
        return task.cont

    def exit_lab(self):
        self.userExit()

    def run(self):
        self.engine.run()

    def userExit(self):
        self.engine.taskMgr.stop()

    def close(self):
        self.close_game()

    def close_game(self):
        if self._closed:
            return
        self.engine.taskMgr.remove("lab-update")
        self.engine.taskMgr.remove("simplepbr update")
        self.ignoreAll()
        self.design_loop.close()
        self.driving_studio.close()
        self.schemes.hide()
        if self.run_state is not None:
            self.run_state.close()
        self.scene.close()
        self.root.destroy()
        self.engine.destroy()
        self._closed = True
