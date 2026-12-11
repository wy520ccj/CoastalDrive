"""已完成的参考试验：对比积分步长，保存工程车与底盘控制并启动 UE5 独立版试驾。"""

import os
import subprocess
from datetime import UTC, datetime

from direct.gui import DirectGuiGlobals as DGG
from direct.gui.DirectGui import DirectFrame
from panda3d.core import TextNode, TransparencyAttrib

from chassis_registry import format_chassis_label, get_chassis_spec
from lab_game_comparison import (
    GameComparison,
    comparison_report,
    export_comparison,
    reference_vehicle,
)
from lab_records import LabRecord, export_record
from paths import resource_root
from ui.lab_feedback import error_text, log_error
from ui.lab_widgets import (
    BORDER,
    LAB_ACCENT_A,
    LAB_ACCENT_B,
    LAB_CARD,
    LAB_ERROR,
    LAB_SURFACE,
    LAB_TEXT,
    LAB_TRACK,
    MUTED,
    rounded_panel,
)


def controller_profile_from_record(record):
    """从试验记录的 options 中提取 UE5 车库 L3 底盘控制器配置。"""
    opts = record.metadata.get("summary", {}).get("options", {})
    mode = opts.get("controller_mode", "native")
    spec = get_chassis_spec(mode, include_incompatible=True)
    if spec is None or not spec.external_takeover:
        return {"mode": "stock_esc"}
    fb = str(opts.get("feedback_source", spec.default_feedback or "truth"))
    if spec.versions:
        ver = str(opts.get("controller_version", spec.default_version))
        return {"mode": spec.id, "version": ver, "feedback": fb}
    return {"mode": spec.id, "feedback": fb}


def controller_profile_summary(profile):
    if not profile or profile.get("mode") == "stock_esc":
        return "原厂 ABS / ESC"
    return format_chassis_label(
        profile.get("mode", "stock_esc"),
        profile.get("version", ""),
        profile.get("feedback", "truth"),
        for_lab=True,
    )


def ue5_standalone_running() -> bool:
    if os.name != "nt":
        return False
    try:
        out = subprocess.check_output(
            ["tasklist", "/FI", "IMAGENAME eq CoastalCareerUE-Win64-Shipping.exe"],
            text=True,
            stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return "CoastalCareerUE-Win64-Shipping.exe" in out


def launch_ue5_standalone():
    """启动 UE5 独立版（兼容 Windows / WindowsNoEditor，已在运行时不重复多开）。"""
    if ue5_standalone_running():
        return "already_running"
    root = resource_root()
    for subdir in ("Windows", "WindowsNoEditor"):
        exe = root / "ue5" / "Packaged" / subdir / "CoastalCareerUE.exe"
        if exe.is_file():
            subprocess.Popen([str(exe), "-ResX=1600", "-ResY=900", "-windowed"], cwd=str(exe.parent))
            return exe
    launcher = root / "launchers" / "game-ue5-standalone.cmd"
    if launcher.is_file():
        subprocess.Popen(["cmd", "/c", str(launcher)], cwd=str(root))
        return launcher
    return None


class DesignLoopPanel:
    def __init__(self, app):
        self.app = app
        self.comparison = None
        self.completed_records = None
        self.record = None
        self.report_path = None
        self.root = DirectFrame(parent=app.root, frameColor=(.06, .08, .11, .45),
                                frameSize=(-1.78, 1.78, -1, 1), sortOrder=85, state=DGG.NORMAL)
        self.root.setTransparency(TransparencyAttrib.MAlpha)
        # 动态指标更新时保留固定操作的字形，避免仍显示的按钮文字被回收。
        glyphs = TextNode('game-link-button-glyphs')
        glyphs.setFont(app.font)
        glyphs.setText('关闭返回工作台运行游戏对照保存车辆并试驾打开报告重试导出')
        self.button_geometry = glyphs.generate()
        rounded_panel(self.root, 'link-edge', (-1.704, 1.704, -.864, .794), BORDER, .026)
        rounded_panel(self.root, 'link-card', (-1.70, 1.70, -.86, .79), LAB_CARD, .024)
        DirectFrame(parent=self.root, frameColor=LAB_ACCENT_B, frameSize=(-1.57, -1.56, .622, .688))
        app.text("保存与试驾", -1.52, .637, .056, parent=self.root, font=app.heading_font)
        self.close_button = app.button("关闭", 1.48, .655, .28, self.hide, parent=self.root)
        self.info = app.text("", -1.52, .49, .036, MUTED, parent=self.root)
        for x, title, note in ((-1.56, '步长对照', '对比高精度参考与\n游戏实时步长的差异'),
                               (.04, '保存并试驾', '保存车辆参数与底盘控制\n同步至游戏车库并试驾')):
            rounded_panel(self.root, 'link-action', (x, x+1.52, -.06, .32), LAB_SURFACE)
            app.text(title, x+.08, .23, .044, parent=self.root, font=app.heading_font)
            app.text(note, x+.08, .14, .035, MUTED, parent=self.root)
        self.compare_button = app.button("运行对照", -.80, .005, 1.10, self.start_comparison, parent=self.root)
        self.drive_button = app.button("保存并试驾", .80, .005, 1.24, self.drive, parent=self.root, accent=True)
        self.values, self.metric_titles = [], []
        for x, color in ((-1.56, LAB_ACCENT_A), (-.50, LAB_ACCENT_B), (.56, LAB_TEXT)):
            rounded_panel(self.root, 'link-metric', (x, x+1., -.31, -.10), LAB_SURFACE)
            self.metric_titles.append(app.text('', x+.06, -.17, .035, color, parent=self.root))
            self.values.append(app.text('—', x+.06, -.27, .060, color, parent=self.root, font=app.heading_font))
        self.caption = app.text('', -1.52, -.38, .035, MUTED, parent=self.root)
        self.progress = app.text('', -1.52, -.49, .035, LAB_ACCENT_A, parent=self.root)
        self.progress.textNode.setWordwrap(86)
        DirectFrame(parent=self.root, frameColor=LAB_TRACK, frameSize=(-1.52, 1.52, -.60, -.58))
        self.progress_bar = DirectFrame(parent=self.root, frameColor=LAB_ACCENT_A,
            frameSize=(0., 0., -.60, -.58), pos=(-1.52, 0, 0))
        app.text('基于当前试验记录操作；修改参数后需重新试验。', -1.52, -.66, .035,
                 MUTED, parent=self.root)
        self.report_button = app.button("打开报告", -.98, -.75, .90, self.open_report, parent=self.root)
        self.retry_button = app.button('重试导出', .08, -.75, .90, self.export_completed, parent=self.root)
        self.back_button = app.button('返回工作台', 1.15, -.75, .90, self.hide, parent=self.root)
        self.report_button["state"] = DGG.DISABLED
        self.retry_button['state'] = DGG.DISABLED
        self.present_metrics()
        self.root.hide()

    def show(self):
        app = self.app
        app.blur_entries()
        app.close_option_menus()
        app.driving_studio.hide()
        app.schemes.hide()
        for panel in (app.advanced_panel, app.manual_panel, app.details_panel, app.record_menu,
                      app.parameter_help.root, app.engineering_panel.root):
            panel.hide()
        if self.comparison is None:
            record = app.active_record()
            try:
                if record is None:
                    raise ValueError("请先完成一次参考试验，再打开保存与试驾。")
                vehicle = reference_vehicle(record)
                published = app.published_strategies()
            except (OSError, ValueError, KeyError, TypeError) as error:
                app.show_error("暂无可应用车辆", error)
                return
            if app.run_state is not None:
                app.run_state.paused = True
            if record is not self.record:
                self.completed_records = None
                self.report_path = None
                self.progress['fg'] = LAB_ACCENT_A
                self.progress.setText('可运行步长对照，或直接保存并启动试驾。')
            self.record = record
            summary = self.record.metadata["summary"]
            compatible = sum(entry["compatible"] for entry in published)
            ctrl_desc = controller_profile_summary(self.controller_profile_from_record(record))
            self.info.setText(f"{self.record.metadata['vehicle_name']} · 已完成 {summary['simulation_seconds']:.2f} s · "
                              f"底盘 {ctrl_desc}\n"
                              f"质量 {vehicle.config.mass:g} kg · 质心高度 {vehicle.config.center_of_mass_height:g} m · "
                              f"轮胎参考载荷 {vehicle.config.tire_reference_load:g} N\n"
                              f"已发布智驾策略 {compatible}/{len(published)} 可用")
            self.present_metrics()
            self.refresh_buttons()
        self.root.show()

    def hide(self):
        if self.comparison is not None:
            self.close()
            self.progress.setText("本次对照已停止，参考试验保留；可以重新运行。")
        self.root.hide()

    def folder(self, suffix):
        return self.app.output/(datetime.now(UTC).strftime("%Y%m%d-%H%M%S-%f")+suffix)

    def start_comparison(self):
        if self.comparison is not None:
            return
        if self.app.run_state is not None:
            self.app.record = self.record
            self.app.run_state.close()
            self.app.run_state = None
        try:
            self.comparison = GameComparison(self.record)
        except (OSError, ArithmeticError, ValueError, RuntimeError, KeyError, TypeError) as error:
            self.app.show_error("游戏对照未开始", error)
            return
        self.compare_button["state"] = DGG.DISABLED
        self.drive_button["state"] = DGG.DISABLED
        self.report_button["state"] = DGG.DISABLED
        self.retry_button['state'] = DGG.DISABLED
        self.completed_records, self.report_path = None, None
        self.present_metrics()
        self.progress['fg'] = LAB_ACCENT_A
        self.progress.setText("正在运行对照计算…")

    def update(self):
        comparison = self.comparison
        if comparison is None:
            return
        try:
            comparison.advance()
            self.progress.setText(f"游戏对照 {comparison.run.elapsed:.2f} s / "
                                  f"参考 {self.record.samples[-1]['time']:.2f} s")
            duration = max(self.record.samples[-1]['time'], 1e-6)
            self.progress_bar['frameSize'] = (0., 3.04*min(.98, comparison.run.elapsed/duration), -.60, -.58)
            if not comparison.done:
                return
            self.completed_records = self.record, LabRecord.from_run(comparison.run)
        except (OSError, ArithmeticError, ValueError, RuntimeError) as error:
            self.progress.setText('对照计算失败，参考记录保留；可重新运行。')
            self.app.show_error("游戏对照失败，参考记录仍保留", error)
        comparison.close()
        self.comparison = None
        self.refresh_buttons()
        self.present_metrics()
        if self.completed_records is not None:
            self.export_completed()

    def export_completed(self):
        if self.completed_records is None:
            return
        try:
            path = export_comparison(*self.completed_records, self.folder('-game-comparison'))
        except (OSError, ValueError, RuntimeError) as error:
            message = '导出失败，完成数据已保留；点“重试导出”。'
            self.progress['fg'] = LAB_ERROR
            self.progress.setText(message+'\n'+error_text(error))
            self.app.notice.setText(message)
            log_error('对照未导出，完成记录保留', error)
            self.refresh_buttons()
            return
        self.app.last_report = self.report_path = path
        self.app.notice.dismiss()
        self.app.notice.setText('对照报告已导出，可点击「打开报告」查看。')
        self.progress['fg'] = LAB_ACCENT_A
        self.progress.setText('对照报告已保存，可点击「打开报告」查看。')
        self.refresh_buttons()

    def refresh_buttons(self):
        running = self.comparison is not None
        self.compare_button['state'] = self.drive_button['state'] = DGG.DISABLED if running else DGG.NORMAL
        self.report_button['state'] = DGG.NORMAL if self.report_path is not None else DGG.DISABLED
        self.retry_button['state'] = (DGG.NORMAL if not running and self.completed_records is not None
                                      and self.report_path is None else DGG.DISABLED)

    def present_metrics(self):
        if self.completed_records is None:
            for title, value, label in zip(self.metric_titles, self.values, ('参考记录', '游戏记录', '游戏 − 参考'), strict=True):
                title.setText(label)
                value.setText('—')
            self.caption.setText('运行完成后显示步长对照指标。')
            self.progress_bar['frameSize'] = (0., 0., -.60, -.58)
            return
        report = comparison_report(*self.completed_records)
        metric = report['metrics'][0] if report['metrics'][0]['delta'] is not None else report['metrics'][1]
        for title, value, label, key in zip(self.metric_titles, self.values,
                ('参考 · '+metric['label'], '游戏 · '+metric['label'], '游戏 − 参考'),
                ('reference', 'game', 'delta'), strict=True):
            title.setText(label)
            value.setText('—' if metric[key] is None else f"{metric[key]:+.3f} m" if key == 'delta' else f"{metric[key]:.3f} m")
        self.caption.setText(f"公共命令 {report['common_seconds']:.3f} s · 参考 {report['reference_ticks']} 步 / "
                             f"游戏 {report['game_ticks']} 步")
        self.progress_bar['frameSize'] = (0., 3.04, -.60, -.58)

    def open_report(self):
        self.app.last_report = self.report_path
        self.app.open_report()

    controller_profile_from_record = staticmethod(controller_profile_from_record)
    launch_ue5_standalone = staticmethod(launch_ue5_standalone)

    def drive(self):
        try:
            vehicle = reference_vehicle(self.record)
            report = export_record(self.record, self.folder("-applied-vehicle"), baseline=self.app.baseline)
            profile = self.controller_profile_from_record(self.record)
            vehicle = self.app.save_test_drive_vehicle(vehicle, profile, report)
        except (OSError, ValueError, KeyError, TypeError) as error:
            self.app.show_error("车辆未应用，当前试验保留", error)
            return
        self.app.workspace_vehicle = vehicle
        if self.app.offscreen:
            self.progress['fg'] = LAB_ACCENT_A
            self.progress.setText("已保存座驾与底盘配置。")
            self.app.notice.setText("已保存座驾配置，可在游戏车库同步。")
            return
        try:
            launched = self.launch_ue5_standalone()
        except OSError as error:
            self.app.show_error("已保存座驾，但游戏启动失败", error)
            return
        self.progress['fg'] = LAB_ACCENT_A
        if launched == "already_running":
            self.progress.setText("已保存座驾；游戏已在运行，在车库点击「同步座驾」即可加载。")
            self.app.notice.setText("已保存座驾，请在游戏车库点击「同步座驾」加载。")
        elif launched is not None:
            self.progress.setText("已保存座驾，正在启动游戏试驾。")
            self.app.notice.setText("已保存座驾，正在启动游戏试驾。")
        else:
            self.progress.setText("已保存座驾，未检测到游戏客户端。")
            self.app.notice.setText("已保存座驾，未检测到游戏客户端。")

    def close(self):
        if self.comparison is not None:
            self.comparison.close()
            self.comparison = None
        self.refresh_buttons()
