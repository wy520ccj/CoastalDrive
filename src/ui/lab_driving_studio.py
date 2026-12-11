"""试验台内嵌智驾研发工作台：全幅浅瓷工程界面、KPI 指标卡、带刻度学习曲线与隔离后台作业。"""

from __future__ import annotations

import os
from datetime import UTC, datetime
from pathlib import Path
from time import perf_counter

from direct.gui import DirectGuiGlobals as DGG
from direct.gui.DirectGui import DirectEntry, DirectFrame
from panda3d.core import LineSegs, TextNode, TransparencyAttrib

from ads import lab_registry, lab_service
from ui import theme
from ui.lab_widgets import (
    BORDER,
    LAB_ACCENT_A,
    LAB_ACCENT_B,
    LAB_BG,
    LAB_CARD,
    LAB_ERROR,
    LAB_FIELD_FOCUS,
    LAB_GRID,
    LAB_HEADER,
    LAB_LINE_A,
    LAB_LINE_B,
    LAB_SUCCESS,
    LAB_SURFACE,
    LAB_TEXT,
    LAB_TINT_A,
    LAB_TINT_B,
    MUTED,
    rounded_panel,
)
from vehicle_designs import vehicle_design

LAB_TINT_OK = (0.900, 0.968, 0.938, 1)
LAB_LINE_OK = (0.580, 0.835, 0.720, 1)
LAB_TINT_ERR = (0.988, 0.918, 0.918, 1)
LAB_LINE_ERR = (0.895, 0.625, 0.615, 1)


def _panel_card(parent, name: str, box: tuple[float, float, float, float], radius: float = .022,
                fill=LAB_CARD, edge=BORDER):
    left, right, bottom, top = box
    rounded_panel(parent, name + "-edge", (left - .0035, right + .0035, bottom - .0035, top + .0035), edge,
                  radius + .002)
    return rounded_panel(parent, name, box, fill, radius)


class DrivingStudioPanel:
    """嵌入车辆试验台的全幅浅瓷智驾研发工作台，与主试验台共享统一工程视觉体系。"""

    TABS = (
        ("datasets", "数据集"),
        ("experiments", "训练"),
        ("publish", "评测发布"),
        ("catalog", "策略库"),
    )

    def __init__(self, app, *, lab_root: Path | None = None, published_dir: Path | None = None,
                 telemetry_root: Path | None = None) -> None:
        self.app = app
        self.lab_root = lab_registry.LAB_ROOT if lab_root is None else Path(lab_root)
        self.published_dir = None if published_dir is None else Path(published_dir)
        self.telemetry_root = None if telemetry_root is None else Path(telemetry_root)
        self.runner = lab_service.LabJobRunner(lab_root=self.lab_root, published_dir=self.published_dir)

        self.active_tab = "datasets"
        self.datasets: list[dict] = []
        self.dataset_errors: list[str] = []
        self.dataset_index = 0
        self.telemetry_records: list[dict] = []
        self.telemetry_index = 0
        self.custom_telemetry_path: Path | None = None

        self.experiments: list[dict] = []
        self.experiment_errors: list[str] = []
        self.experiment_index = 0
        self.publish_exp_index = 0
        self.publish_ckpt_index = 0

        self.strategies: list[dict] = []
        self.strategy_index = 0
        self.fork_source: Path | None = None
        self.fork_source_label = "从头训练"
        self.last_published_report: Path | None = None
        self._last_poll = 0.0
        self._last_job_state = ""

        self._dynamic_menus: dict[str, object] = {}
        self._entries: list[DirectEntry] = []
        self._curve_labels: list[object] = []

        # 全幅浅瓷工作台底板（完全遮蔽主试验台，杜绝底部残字透出）
        self.root = DirectFrame(
            parent=app.root,
            frameColor=LAB_BG,
            frameSize=(-1.78, 1.78, -1.02, 1.02),
            sortOrder=96,
            state=DGG.NORMAL,
        )

        # 与主试验台同高的通栏浅瓷顶栏 + 海岸三色精密细线
        DirectFrame(parent=self.root, frameColor=LAB_HEADER, frameSize=(-1.78, 1.78, .828, 1.02))
        DirectFrame(parent=self.root, frameColor=LAB_ACCENT_B, frameSize=(-1.78, -.58, .824, .831))
        DirectFrame(parent=self.root, frameColor=theme.AMBER, frameSize=(-.58, .60, .824, .831))
        DirectFrame(parent=self.root, frameColor=LAB_ACCENT_A, frameSize=(.60, 1.78, .824, .831))

        app.text("COASTAL DRIVE", -1.70, .900, .052, LAB_TEXT, parent=self.root, font=app.display_font)
        DirectFrame(parent=self.root, frameColor=LAB_ACCENT_A, frameSize=(-1.125, -1.116, .880, .948))
        app.text("智驾工作台", -1.08, .900, .048, LAB_TEXT, parent=self.root, font=app.heading_font)

        # 居中一体式分段导航胶囊槽
        _panel_card(self.root, "studio-seg-track", (-.58, .86, .860, .968), .018, fill=LAB_SURFACE, edge=BORDER)
        self.tab_pills: dict[str, object] = {}
        self.tab_buttons: dict[str, object] = {}
        for idx, (tab_key, label) in enumerate(self.TABS):
            cx = -.40 + idx * .36
            pill = rounded_panel(
                self.root, f"studio-tab-pill-{tab_key}",
                (cx - .168, cx + .168, .872, .956), LAB_CARD, .014,
            )
            pill.hide()
            self.tab_pills[tab_key] = pill
            btn = DirectFrame(parent=self.root, frameColor=(0, 0, 0, 0), relief=None,
                              frameSize=(-.168, .168, -.042, .042), pos=(cx, 0, .914), state=DGG.NORMAL)
            btn.bind(DGG.B1PRESS, lambda _ev, key=tab_key: self.switch_tab(key))
            txt = app.text(label, 0, -.011, .034, MUTED, parent=btn, align=TextNode.ACenter)
            self.tab_buttons[tab_key] = txt

        app.button("刷新", 1.07, .914, .26, self.refresh_all, parent=self.root)
        app.button("返回试验台", 1.46, .914, .42, self.hide, parent=self.root, dark=True)

        # 4 个独立工作区容器
        self.tab_frames: dict[str, DirectFrame] = {}
        for tab_key, _ in self.TABS:
            frame = DirectFrame(parent=self.root, frameColor=(0, 0, 0, 0), relief=None,
                                frameSize=(-1.74, 1.74, -.76, .80))
            self.tab_frames[tab_key] = frame

        self._build_datasets_tab(self.tab_frames["datasets"])
        self._build_experiments_tab(self.tab_frames["experiments"])
        self._build_publish_tab(self.tab_frames["publish"])
        self._build_catalog_tab(self.tab_frames["catalog"])

        # 底部全宽精密作业栏
        _panel_card(self.root, "studio-job-dock", (-1.72, 1.72, -.95, -.77), .020, fill=LAB_CARD, edge=BORDER)
        self.job_dot = rounded_panel(self.root, "studio-job-dot", (-1.66, -1.625, -.842, -.808), LAB_ACCENT_A, .017)
        self.job_summary = app.text("任务空闲", -1.59, -.836, .033, LAB_TEXT, parent=self.root,
                                    font=app.heading_font)
        self.job_detail = app.text("训练与评测均在后台运行，不阻塞当前界面。",
                                   -1.59, -.904, .028, MUTED, parent=self.root)
        self.log_button = app.button("查看日志", 1.06, -.860, .32, self.toggle_log_panel, parent=self.root)
        self.stop_button = app.button("停止任务", 1.46, -.860, .36, self.cancel_job, parent=self.root)
        self.stop_button["state"] = DGG.DISABLED

        # 日志抽屉浮层
        self.log_panel = DirectFrame(
            parent=self.root,
            frameColor=(.06, .08, .11, .42),
            frameSize=(-1.78, 1.78, -1.02, 1.02),
            sortOrder=105,
            state=DGG.NORMAL,
        )
        self.log_panel.setTransparency(TransparencyAttrib.MAlpha)
        _panel_card(self.log_panel, "studio-log-card", (-1.50, 1.50, -.70, .66), .024)
        DirectFrame(parent=self.log_panel, frameColor=LAB_ACCENT_A, frameSize=(-1.42, -1.41, .535, .592))
        app.text("任务日志", -1.38, .548, .044, LAB_TEXT, parent=self.log_panel, font=app.heading_font)
        self.open_log_btn = app.button("打开日志文件", .78, .562, .44, self.open_log_file, parent=self.log_panel)
        app.button("收起", 1.26, .562, .28, self.log_panel.hide, parent=self.log_panel)
        _panel_card(self.log_panel, "studio-log-body", (-1.42, 1.42, -.62, .48), .016, fill=LAB_SURFACE, edge=BORDER)
        self.log_text = app.text("暂无日志。", -1.37, .41, .029, LAB_TEXT, parent=self.log_panel)
        self.log_text.textNode.setWordwrap(86)
        self.log_panel.hide()

        self.switch_tab("datasets")
        self.root.hide()

    def _section_heading(self, parent, x: float, z: float, title: str, color=LAB_ACCENT_B) -> None:
        DirectFrame(parent=parent, frameColor=color, frameSize=(x - .036, x - .026, z - .014, z + .040))
        self.app.text(title, x, z, .041, LAB_TEXT, parent=parent, font=self.app.heading_font)

    def _kpi_tile(self, parent, name: str, box: tuple[float, float, float, float], title: str,
                  *, fill=LAB_SURFACE, edge=BORDER, accent=LAB_TEXT, value_scale: float = .056):
        left, _right, bottom, top = box
        _panel_card(parent, name, box, .016, fill=fill, edge=edge)
        self.app.text(title, left + .045, top - .060, .027, MUTED, parent=parent)
        val = self.app.text("—", left + .045, bottom + .095, value_scale, accent, parent=parent,
                            font=self.app.heading_font)
        sub = self.app.text("", left + .045, bottom + .032, .026, MUTED, parent=parent)
        return val, sub

    def _entry(self, parent, x: float, z: float, width: float, initial: str = "") -> DirectEntry:
        # 带精密细描边的纯白输入框，聚焦切换柔蓝高光，与浅瓷界面完全融为一体
        rounded_panel(parent, "entry-edge", (x - .003, x + width + .003, z - .038, z + .036), BORDER, .010)
        rounded_panel(parent, "entry-bg", (x, x + width, z - .035, z + .033), LAB_CARD, .008)
        scale = .032
        pad_x = .32
        span = width / scale
        widget = DirectEntry(
            parent=parent,
            initialText=initial,
            text_font=self.app.font,
            text_fg=LAB_TEXT,
            scale=scale,
            width=max(2.0, span - 2 * pad_x),
            numLines=1,
            focus=0,
            frameSize=(-pad_x, span - pad_x, -.56, 1.08),
            frameColor=(0, 0, 0, 0),
            pos=(x + pad_x * scale, 0, z - .011),
            relief=DGG.FLAT,
            focusInCommand=self._focus_studio_entry,
        )
        widget["focusInExtraArgs"] = [widget]
        widget["focusOutCommand"] = self._blur_studio_entry
        widget["focusOutExtraArgs"] = [widget]
        self._entries.append(widget)
        return widget

    def _focus_studio_entry(self, widget: DirectEntry) -> None:
        self.app.blur_entries()
        widget["frameColor"] = LAB_FIELD_FOCUS

    def _blur_studio_entry(self, widget: DirectEntry) -> None:
        widget["frameColor"] = (0, 0, 0, 0)

    def blur_entries(self) -> None:
        for widget in self._entries:
            widget["focus"] = 0
            widget["frameColor"] = (0, 0, 0, 0)

    def _replace_menu(self, key: str, items: list[str], x: float, z: float, width: float,
                      command, parent, selected: int = 0, enabled: bool = True):
        old = self._dynamic_menus.get(key)
        if old is not None:
            old.hidePopupMenu()
            if old in self.app._option_menus:
                self.app._option_menus.remove(old)
            old.destroy()
        labels = items or ["暂无记录"]
        menu = self.app.option(labels, x, z, width, command, parent=parent)
        menu.set(max(0, min(selected, len(labels) - 1)), fCommand=0)
        state = DGG.NORMAL if (enabled and bool(items)) else DGG.DISABLED
        menu["state"] = state
        menu["popupMarker_state"] = state
        self._dynamic_menus[key] = menu
        return menu

    # ── Tab 1: 数据集 ────────────────────────────────────────────────────────────
    def _build_datasets_tab(self, parent) -> None:
        app = self.app
        # 左卡：数据集总览 + 4 格 KPI 磁贴
        _panel_card(parent, "ds-left", (-1.72, -.04, -.72, .78))
        self._section_heading(parent, -1.61, .695, "数据集", LAB_ACCENT_A)
        app.button("‹", -1.60, .590, .10, lambda: self._step_dataset(-1), parent=parent)
        app.button("›", -.16, .590, .10, lambda: self._step_dataset(1), parent=parent)

        self.ds_title = app.text("暂无数据集", -1.64, .478, .044, LAB_TEXT, parent=parent, font=app.heading_font)
        self.ds_sub = app.text("在右侧导入实驾或采集示范", -1.64, .422, .028, MUTED, parent=parent)

        self.ds_kpi_samples, self.ds_kpi_samples_sub = self._kpi_tile(
            parent, "ds-kpi-1", (-1.64, -.90, .11, .37), "样本步数",
            fill=LAB_TINT_A, edge=LAB_LINE_A, accent=LAB_ACCENT_A, value_scale=.066,
        )
        self.ds_kpi_contract, self.ds_kpi_contract_sub = self._kpi_tile(
            parent, "ds-kpi-2", (-.86, -.12, .11, .37), "数据格式",
            fill=LAB_TINT_B, edge=LAB_LINE_B, accent=LAB_ACCENT_B, value_scale=.052,
        )
        self.ds_kpi_source, self.ds_kpi_source_sub = self._kpi_tile(
            parent, "ds-kpi-3", (-1.64, -.90, -.19, .06), "来源",
            fill=LAB_SURFACE, edge=BORDER, accent=LAB_TEXT, value_scale=.044,
        )
        self.ds_kpi_car, self.ds_kpi_car_sub = self._kpi_tile(
            parent, "ds-kpi-4", (-.86, -.12, -.19, .06), "适用车辆",
            fill=LAB_SURFACE, edge=BORDER, accent=LAB_TEXT, value_scale=.040,
        )

        _panel_card(parent, "ds-foot", (-1.64, -.12, -.64, -.24), .016, fill=LAB_SURFACE, edge=BORDER)
        app.text("场景与详情", -1.59, -.305, .028, MUTED, parent=parent)
        self.ds_meta = app.text("暂无选中数据集。", -1.59, -.378, .030, LAB_TEXT, parent=parent)
        self.ds_meta.textNode.setWordwrap(46)
        self.ds_errors = app.text("", -1.59, -.590, .027, LAB_ERROR, parent=parent)
        self.ds_errors.textNode.setWordwrap(46)

        # 右上卡：导入实驾记录
        _panel_card(parent, "ds-rt", (.04, 1.72, .06, .78))
        self._section_heading(parent, .15, .695, "导入实驾记录", LAB_ACCENT_B)
        app.text("实驾记录", .12, .575, .029, MUTED, parent=parent)
        app.button("浏览…", 1.52, .585, .24, self.browse_telemetry_record, parent=parent)
        app.text("数据集名", .12, .445, .029, MUTED, parent=parent)
        self.tel_ds_id_entry = self._entry(parent, .46, .455, 1.18, initial="human-drive-01")
        _panel_card(parent, "ds-tel-note", (.12, 1.64, .24, .37), .014, fill=LAB_TINT_A, edge=LAB_LINE_A)
        app.text("将游戏内按 F9 录制的实驾数据转为训练集。",
                 .17, .295, .028, LAB_ACCENT_A, parent=parent)
        app.button("导入数据集", 1.30, .145, .68, self.import_selected_telemetry, parent=parent, accent=True)

        # 右下卡：采集专家示范
        _panel_card(parent, "ds-rb", (.04, 1.72, -.72, .00))
        self._section_heading(parent, .15, -.085, "采集专家示范", LAB_ACCENT_A)
        app.text("数据集名", .12, -.205, .029, MUTED, parent=parent)
        self.demo_ds_id_entry = self._entry(parent, .46, -.195, 1.18, initial="expert-mpc-01")
        app.text("采集场景", .12, -.330, .029, MUTED, parent=parent)
        self.demo_scene_menu = app.option(
            [label for _, label in lab_service.SCENARIO_BUNDLES], .46, -.320, 1.18, parent=parent,
        )
        app.text("特征维度", .12, -.455, .029, MUTED, parent=parent)
        self.demo_obs_menu = app.option(
            ["72 维（规划残差）", "44 维（直接控制）"], .46, -.445, 1.18, parent=parent,
        )
        self.demo_start_btn = app.button(
            "开始采集", 1.30, -.610, .68, self.start_collect_demos, parent=parent, accent=True,
        )

    # ── Tab 2: 训练 ──────────────────────────────────────────────────────────
    def _build_experiments_tab(self, parent) -> None:
        app = self.app
        # 左卡：已有实验 + 3 KPI 磁贴 + 带刻度学习曲线 + 续训/派生
        _panel_card(parent, "exp-left", (-1.72, -.04, -.72, .78))
        self._section_heading(parent, -1.61, .695, "训练记录", LAB_ACCENT_A)
        self.exp_status_badge = app.text("—", -.12, .700, .030, LAB_ACCENT_A, parent=parent, align=TextNode.ARight)
        app.button("‹", -1.60, .590, .10, lambda: self._step_experiment(-1), parent=parent)
        app.button("›", -.16, .590, .10, lambda: self._step_experiment(1), parent=parent)

        self.exp_kpi_algo, self.exp_kpi_algo_sub = self._kpi_tile(
            parent, "exp-kpi-1", (-1.64, -1.15, .28, .51), "算法",
            fill=LAB_SURFACE, edge=BORDER, accent=LAB_TEXT, value_scale=.044,
        )
        self.exp_kpi_steps, self.exp_kpi_steps_sub = self._kpi_tile(
            parent, "exp-kpi-2", (-1.12, -.63, .28, .51), "累计步数",
            fill=LAB_TINT_A, edge=LAB_LINE_A, accent=LAB_ACCENT_A, value_scale=.052,
        )
        self.exp_kpi_ckpts, self.exp_kpi_ckpts_sub = self._kpi_tile(
            parent, "exp-kpi-3", (-.60, -.12, .28, .51), "存档点",
            fill=LAB_TINT_B, edge=LAB_LINE_B, accent=LAB_ACCENT_B, value_scale=.052,
        )
        self.exp_lineage_line = app.text("来源：—", -1.64, .212, .028, MUTED, parent=parent)

        # 带坐标刻度与数据节点的工程学习曲线卡
        _panel_card(parent, "exp-curve-card", (-1.64, -.12, -.34, .17), .016, fill=LAB_CARD, edge=BORDER)
        self.curve_title = app.text("学习曲线 · 评测均分", -1.58, .112, .029, LAB_TEXT, parent=parent,
                                    font=app.heading_font)
        self.curve_stats = app.text("暂无数据", -.18, .112, .028, LAB_ACCENT_A, parent=parent, align=TextNode.ARight)
        self.curve_node = parent.attachNewNode("studio-curve-lines")

        # 底部续训与派生操作条
        _panel_card(parent, "exp-act-bar", (-1.64, -.12, -.65, -.40), .016, fill=LAB_SURFACE, edge=BORDER)
        app.text("追加步数", -1.59, -.490, .029, MUTED, parent=parent)
        self.resume_steps_entry = self._entry(parent, -1.32, -.480, .30, initial="20000")
        self.resume_btn = app.button("继续训练", -.79, -.480, .36, self.start_resume_selected, parent=parent, accent=True)
        self.fork_btn = app.button("派生训练", -.37, -.480, .36, self.fork_selected_experiment, parent=parent)
        self.goto_pub_btn = app.button("去评测发布 ›", -.46, -.588, .58, self.goto_publish_selected, parent=parent)
        app.text("从最新存档点继续训练", -1.59, -.596, .026, MUTED, parent=parent)

        # 右卡：新建训练
        _panel_card(parent, "exp-right", (.04, 1.72, -.72, .78))
        self._section_heading(parent, .15, .695, "新建训练", LAB_ACCENT_B)

        app.text("名称", .12, .570, .029, MUTED, parent=parent)
        self.new_exp_id_entry = self._entry(parent, .46, .580, 1.18, initial="")
        app.text("算法", .12, .455, .029, MUTED, parent=parent)
        self.algo_menu = app.option([label for _, label in lab_service.ALGO_OPTIONS], .46, .465, 1.18, parent=parent)
        app.text("预设", .12, .340, .029, MUTED, parent=parent)
        self.preset_menu = app.option([label for _, label in lab_service.PRESET_OPTIONS], .46, .350, 1.18, parent=parent)
        app.text("控制模式", .12, .225, .029, MUTED, parent=parent)
        self.contract_menu = app.option(
            [label for _, _, label in lab_service.CONTRACT_OPTIONS], .46, .235, 1.18, parent=parent,
        )
        app.text("场景", .12, .110, .029, MUTED, parent=parent)
        self.train_scene_menu = app.option(
            [label for _, label in lab_service.SCENARIO_BUNDLES], .46, .120, 1.18, parent=parent,
        )
        app.text("步数", .12, -.005, .029, MUTED, parent=parent)
        self.train_steps_entry = self._entry(parent, .46, .005, .42, initial="20000")
        app.text("种子", .96, -.005, .029, MUTED, parent=parent)
        self.train_seed_entry = self._entry(parent, 1.24, .005, .40, initial="42")

        DirectFrame(parent=parent, frameColor=BORDER, frameSize=(.12, 1.64, -.095, -.091))
        app.text("参考数据", .12, -.190, .029, MUTED, parent=parent)
        _panel_card(parent, "exp-fork-box", (.12, 1.64, -.46, -.27), .014, fill=LAB_TINT_A, edge=LAB_LINE_A)
        app.text("基础模型", .17, -.335, .026, MUTED, parent=parent)
        self.fork_label = app.text("从头训练", .17, -.412, .031, LAB_ACCENT_A, parent=parent, font=app.heading_font)
        app.button("重置", 1.44, -.365, .32, self.clear_fork_source, parent=parent)
        self.train_start_btn = app.button(
            "开始训练", 1.27, -.595, .74, self.start_new_train, parent=parent, accent=True,
        )

    # ── Tab 3: 评测发布 ──────────────────────────────────────────────────────────
    def _build_publish_tab(self, parent) -> None:
        app = self.app
        # 左卡：待评测检查点 + 4 格校验 KPI 磁贴
        _panel_card(parent, "pub-left", (-1.72, -.04, -.72, .78))
        self._section_heading(parent, -1.61, .695, "选择存档点", LAB_ACCENT_A)
        app.text("训练记录", -1.64, .575, .029, MUTED, parent=parent)
        app.text("存档点", -1.64, .455, .029, MUTED, parent=parent)

        self.ckpt_kpi_step, self.ckpt_kpi_step_sub = self._kpi_tile(
            parent, "ckpt-kpi-1", (-1.64, -.90, .09, .35), "训练步数",
            fill=LAB_TINT_A, edge=LAB_LINE_A, accent=LAB_ACCENT_A, value_scale=.062,
        )
        self.ckpt_kpi_contract, self.ckpt_kpi_contract_sub = self._kpi_tile(
            parent, "ckpt-kpi-2", (-.86, -.12, .09, .35), "控制格式",
            fill=LAB_TINT_B, edge=LAB_LINE_B, accent=LAB_ACCENT_B, value_scale=.050,
        )
        self.ckpt_kpi_state, self.ckpt_kpi_state_sub = self._kpi_tile(
            parent, "ckpt-kpi-3", (-1.64, -.90, -.21, .04), "存档状态",
            fill=LAB_SURFACE, edge=BORDER, accent=LAB_TEXT, value_scale=.042,
        )
        self.ckpt_kpi_hash, self.ckpt_kpi_hash_sub = self._kpi_tile(
            parent, "ckpt-kpi-4", (-.86, -.12, -.21, .04), "文件校验",
            fill=LAB_TINT_OK, edge=LAB_LINE_OK, accent=LAB_SUCCESS, value_scale=.042,
        )

        _panel_card(parent, "ckpt-foot", (-1.64, -.12, -.64, -.26), .016, fill=LAB_SURFACE, edge=BORDER)
        app.text("训练指标", -1.59, -.325, .028, MUTED, parent=parent)
        self.ckpt_meta = app.text("选择存档点后显示训练指标。", -1.59, -.405, .031, LAB_TEXT, parent=parent)
        self.ckpt_meta.textNode.setWordwrap(46)

        # 右卡：闭环评测与发布表单
        _panel_card(parent, "pub-right", (.04, 1.72, -.72, .78))
        self._section_heading(parent, .15, .695, "评测并发布", LAB_ACCENT_B)

        app.text("策略 ID", .12, .570, .029, MUTED, parent=parent)
        self.pub_id_entry = self._entry(parent, .46, .580, 1.18, initial="lab_policy_v1")
        app.text("显示名称", .12, .450, .029, MUTED, parent=parent)
        self.pub_name_entry = self._entry(parent, .46, .460, 1.18, initial="自研智驾策略 v1.0")
        app.text("版本", .12, .330, .029, MUTED, parent=parent)
        self.pub_ver_entry = self._entry(parent, .46, .340, .46, initial="1.0")

        # 全路况自动评测预览条
        app.text("发布前将自动完成全路况闭环评测", .12, .205, .028, MUTED, parent=parent)
        for idx, (m_name, m_sub) in enumerate((
            ("海滨山海长廊", "高速变道与车流"),
            ("云岭盘山绝壁", "急弯限速与护栏"),
            ("繁华都会立交", "立体跨层与汇入"),
        )):
            mx = .12 + idx * .515
            _panel_card(parent, f"gate-map-{idx}", (mx, mx + .49, .01, .165), .014,
                        fill=LAB_TINT_A, edge=LAB_LINE_A)
            app.text(m_name, mx + .035, .108, .029, LAB_ACCENT_A, parent=parent, font=app.heading_font)
            app.text(m_sub, mx + .035, .048, .025, MUTED, parent=parent)

        _panel_card(parent, "pub-res-box", (.12, 1.64, -.46, -.06), .016, fill=LAB_SURFACE, edge=BORDER)
        app.text("发布状态", .17, -.130, .028, MUTED, parent=parent)
        self.pub_feedback = app.text("评测通过后将自动发布至游戏。",
                                     .17, -.215, .030, LAB_TEXT, parent=parent)
        self.pub_feedback.textNode.setWordwrap(46)

        self.pub_report_btn = app.button("查看报告", .46, -.595, .56, self.open_last_publish_report, parent=parent)
        self.pub_report_btn["state"] = DGG.DISABLED
        self.pub_start_btn = app.button(
            "评测并发布", 1.24, -.595, .78, self.start_publish_selected, parent=parent, accent=True,
        )

    # ── Tab 4: 策略库 ────────────────────────────────────────────────────────
    def _build_catalog_tab(self, parent) -> None:
        app = self.app
        # 左卡：策略列表 + 主视觉头卡 + 规格卡
        _panel_card(parent, "cat-left", (-1.72, -.04, -.72, .78))
        self._section_heading(parent, -1.61, .695, "可用策略", LAB_ACCENT_A)
        app.button("‹", -1.60, .590, .10, lambda: self._step_strategy(-1), parent=parent)
        app.button("›", -.16, .590, .10, lambda: self._step_strategy(1), parent=parent)

        _panel_card(parent, "cat-hero", (-1.64, -.12, .24, .51), .018, fill=LAB_TINT_A, edge=LAB_LINE_A)
        DirectFrame(parent=parent, frameColor=LAB_ACCENT_A, frameSize=(-1.64, -1.628, .28, .47))
        self.cat_title = app.text("暂无策略", -1.58, .418, .046, LAB_TEXT, parent=parent, font=app.heading_font)
        self.cat_badge = app.text("", -1.58, .348, .032, LAB_SUCCESS, parent=parent, font=app.heading_font)
        self.cat_src = app.text("", -1.58, .284, .028, MUTED, parent=parent)

        self.cat_kpi_algo, self.cat_kpi_algo_sub = self._kpi_tile(
            parent, "cat-kpi-1", (-1.64, -.90, -.09, .18), "算法",
            fill=LAB_SURFACE, edge=BORDER, accent=LAB_TEXT, value_scale=.044,
        )
        self.cat_kpi_act, self.cat_kpi_act_sub = self._kpi_tile(
            parent, "cat-kpi-2", (-.86, -.12, -.09, .18), "控制方式",
            fill=LAB_SURFACE, edge=BORDER, accent=LAB_ACCENT_A, value_scale=.040,
        )
        _panel_card(parent, "cat-id-box", (-1.64, -.12, -.64, -.15), .016, fill=LAB_SURFACE, edge=BORDER)
        app.text("策略说明", -1.59, -.220, .028, MUTED, parent=parent)
        self.cat_meta = app.text("", -1.59, -.300, .030, LAB_TEXT, parent=parent)
        self.cat_meta.textNode.setWordwrap(46)

        # 右卡：4 格评测结果 + 操作
        _panel_card(parent, "cat-right", (.04, 1.72, -.72, .78))
        self._section_heading(parent, .15, .695, "评测结果", LAB_ACCENT_B)

        self.eval_kpi_score, self.eval_kpi_score_sub = self._kpi_tile(
            parent, "eval-kpi-1", (.12, .86, .33, .62), "评测均分",
            fill=LAB_TINT_A, edge=LAB_LINE_A, accent=LAB_ACCENT_A, value_scale=.072,
        )
        self.eval_kpi_comp, self.eval_kpi_comp_sub = self._kpi_tile(
            parent, "eval-kpi-2", (.90, 1.64, .33, .62), "完赛率",
            fill=LAB_TINT_OK, edge=LAB_LINE_OK, accent=LAB_SUCCESS, value_scale=.066,
        )
        self.eval_kpi_ttc, self.eval_kpi_ttc_sub = self._kpi_tile(
            parent, "eval-kpi-3", (.12, .86, .00, .28), "最小安全时距",
            fill=LAB_TINT_B, edge=LAB_LINE_B, accent=LAB_ACCENT_B, value_scale=.060,
        )
        self.eval_kpi_emerg, self.eval_kpi_emerg_sub = self._kpi_tile(
            parent, "eval-kpi-4", (.90, 1.64, .00, .28), "异常步数",
            fill=LAB_SURFACE, edge=BORDER, accent=LAB_TEXT, value_scale=.060,
        )

        self.cat_eval_note = app.text("", .12, -.110, .029, MUTED, parent=parent)
        self.cat_eval_note.textNode.setWordwrap(48)

        self.cat_fork_btn = app.button(
            "派生新训练", .52, -.280, .78, self.fork_selected_strategy, parent=parent, accent=True,
        )
        self.cat_report_btn = app.button("查看报告", 1.32, -.280, .62, self.open_strategy_report, parent=parent)
        self.cat_delete_btn = app.button("移除策略", .52, -.410, .78, self.remove_selected_strategy, parent=parent)

        _panel_card(parent, "cat-handoff", (.12, 1.64, -.64, -.51), .014, fill=LAB_TINT_A, edge=LAB_LINE_A)
        app.text("在游戏车库「驾驶系统」点击「刷新策略库」即可使用。",
                 .17, -.585, .028, LAB_ACCENT_A, parent=parent)

    # ── 生命周期与切换 ────────────────────────────────────────────────────────────
    def show(self, *, tab: str | None = None, telemetry_folder: Path | None = None) -> None:
        app = self.app
        app.blur_entries()
        app.close_option_menus()
        app.design_loop.hide()
        app.schemes.hide()
        for panel in (app.advanced_panel, app.manual_panel, app.details_panel, app.record_menu,
                      app.parameter_help.root, app.engineering_panel.root):
            panel.hide()
        if app.run_state is not None:
            app.run_state.paused = True
        if telemetry_folder is not None:
            self.custom_telemetry_path = Path(telemetry_folder)
        self.refresh_all()
        if tab is not None:
            self.switch_tab(tab)
        self.root.show()

    def hide(self) -> None:
        self.blur_entries()
        self.log_panel.hide()
        for menu in self._dynamic_menus.values():
            menu.hidePopupMenu()
        self.root.hide()

    def escape(self) -> None:
        if not self.log_panel.isHidden():
            self.log_panel.hide()
            return
        self.hide()

    def close(self) -> None:
        self.runner.cancel()
        self.hide()

    def switch_tab(self, tab_key: str) -> None:
        self.active_tab = tab_key
        self.blur_entries()
        self.app.close_option_menus()
        for key, frame in self.tab_frames.items():
            active = key == tab_key
            frame.show() if active else frame.hide()
            self.tab_pills[key].show() if active else self.tab_pills[key].hide()
            self.tab_buttons[key].setFg(LAB_TEXT if active else MUTED)

    def refresh_all(self) -> None:
        self.datasets, self.dataset_errors = lab_service.list_datasets(lab_root=self.lab_root)
        self.telemetry_records = lab_service.list_telemetry_records(telemetry_root=self.telemetry_root)
        self.experiments, self.experiment_errors = lab_service.list_experiments(lab_root=self.lab_root)
        self.strategies = lab_service.list_game_strategies(
            published_dir=self.published_dir, lab_root=self.lab_root,
        )
        self.dataset_index = min(self.dataset_index, max(0, len(self.datasets) - 1))
        self.telemetry_index = min(self.telemetry_index, max(0, len(self.telemetry_records) - 1))
        self.experiment_index = min(self.experiment_index, max(0, len(self.experiments) - 1))
        self.publish_exp_index = min(self.publish_exp_index, max(0, len(self.experiments) - 1))
        self.strategy_index = min(self.strategy_index, max(0, len(self.strategies) - 1))
        self._rebuild_dynamic_menus()
        self._present_datasets()
        self._present_experiments()
        self._present_publish()
        self._present_catalog()
        self._sync_job_ui()

    def _rebuild_dynamic_menus(self) -> None:
        ds_labels = [f"{item['dataset_id']} ({item['sample_count']} 步)" for item in self.datasets]
        self._replace_menu(
            "ds_list", ds_labels, -1.52, .590, 1.28,
            self._select_dataset, self.tab_frames["datasets"], selected=self.dataset_index,
        )

        tel_labels = [f"{item['name'][:20]} · {item['map_id']}" for item in self.telemetry_records]
        if self.custom_telemetry_path is not None:
            tel_labels = [f"[已选] {self.custom_telemetry_path.name[:22]}", *tel_labels]
            self.telemetry_index = 0
        self._replace_menu(
            "tel_list", tel_labels, .46, .585, .92,
            self._select_telemetry, self.tab_frames["datasets"], selected=self.telemetry_index,
        )

        exp_labels = [f"{item['exp_id']} ({item['algorithm']})" for item in self.experiments]
        self._replace_menu(
            "exp_list", exp_labels, -1.52, .590, 1.28,
            self._select_experiment, self.tab_frames["experiments"], selected=self.experiment_index,
        )

        train_ds_labels = ["不使用示范数据集", *(item["dataset_id"] for item in self.datasets)]
        self._replace_menu(
            "train_ds", train_ds_labels, .46, -.180, 1.18,
            lambda _sel: None, self.tab_frames["experiments"], selected=0, enabled=True,
        )

        self._replace_menu(
            "pub_exp", exp_labels, -1.32, .585, 1.20,
            self._select_publish_exp, self.tab_frames["publish"], selected=self.publish_exp_index,
        )
        self._rebuild_publish_ckpt_menu()

        cat_labels = [
            f"{'[自研]' if item['source'] == 'published' else '[内置]'} {item['display_name'][:18]}"
            for item in self.strategies
        ]
        self._replace_menu(
            "cat_list", cat_labels, -1.52, .590, 1.28,
            self._select_strategy, self.tab_frames["catalog"], selected=self.strategy_index,
        )

    def _rebuild_publish_ckpt_menu(self) -> None:
        ckpts = self._publish_checkpoints()
        self.publish_ckpt_index = min(self.publish_ckpt_index, max(0, len(ckpts) - 1))
        labels = [f"{c['name']} ({'有效' if c['valid'] else '损坏'})" for c in ckpts]
        self._replace_menu(
            "pub_ckpt", labels, -1.32, .465, 1.20,
            self._select_publish_ckpt, self.tab_frames["publish"], selected=self.publish_ckpt_index,
        )

    def _publish_checkpoints(self) -> list[dict]:
        if not self.experiments:
            return []
        return list(reversed(self.experiments[self.publish_exp_index]["checkpoints"]))

    # ── 数据集操作 ───────────────────────────────────────────────────────────────
    def _step_dataset(self, delta: int) -> None:
        if not self.datasets:
            return
        self.dataset_index = (self.dataset_index + delta) % len(self.datasets)
        self._dynamic_menus["ds_list"].set(self.dataset_index, fCommand=0)
        self._present_datasets()

    def _select_dataset(self, _label: str) -> None:
        self.dataset_index = self._dynamic_menus["ds_list"].selectedIndex
        self._present_datasets()

    def _select_telemetry(self, _label: str) -> None:
        self.telemetry_index = self._dynamic_menus["tel_list"].selectedIndex

    def _present_datasets(self) -> None:
        src_map = {
            "human_telemetry": "实驾遥测",
            "expert_mpc": "MPC 专家",
            "dagger": "DAgger",
            "rl_rollout": "RL 采样",
        }
        if not self.datasets:
            self.ds_title.setText("暂无数据集")
            self.ds_sub.setText("在右侧导入实驾或采集示范")
            for val, sub in (
                (self.ds_kpi_samples, self.ds_kpi_samples_sub),
                (self.ds_kpi_contract, self.ds_kpi_contract_sub),
                (self.ds_kpi_source, self.ds_kpi_source_sub),
                (self.ds_kpi_car, self.ds_kpi_car_sub),
            ):
                val.setText("—")
                sub.setText("")
            self.ds_meta.setText("暂无数据集。")
        else:
            item = self.datasets[self.dataset_index]
            obs_short = "44 维" if "44d" in item["obs_contract"] else "72 维"
            act_map = {
                "direct-2d-v1": "直接控制",
                "residual-frenet-2d-v1": "规划残差",
                "planner-driven-v1": "轨迹规划",
            }
            self.ds_title.setText(item["dataset_id"])
            self.ds_sub.setText(f"创建于 {item.get('created_utc', '')[:19].replace('T', ' ')}")
            self.ds_kpi_samples.setText(f"{item['sample_count']:,}")
            self.ds_kpi_samples_sub.setText("校验通过")
            self.ds_kpi_contract.setText(obs_short)
            self.ds_kpi_contract_sub.setText(act_map.get(item["action_contract"], item["action_contract"]))
            self.ds_kpi_source.setText(src_map.get(item["source"], item["source"]))
            self.ds_kpi_source_sub.setText("已入库")
            vid = item.get("vehicle_id", "—")
            try:
                vname = vehicle_design(vid).name.split(" · ")[0]
            except (KeyError, ValueError):
                vname = vid
            self.ds_kpi_car.setText(vname[:16])
            self.ds_kpi_car_sub.setText(vid)
            scenes = " / ".join(item.get("scenarios", [])) or "—"
            seeds = ", ".join(str(s) for s in item.get("seeds", [])) or "—"
            self.ds_meta.setText(f"场景：{scenes}\n种子：{seeds}")
        self.ds_errors.setText(f"损坏目录：{self.dataset_errors[0]}" if self.dataset_errors else "")

    def browse_telemetry_record(self) -> None:
        path = self.app._pick_file("选择 UE5 实驾遥测（experiment.json）", [("实驾记录", "experiment.json")])
        if not path:
            return
        self.custom_telemetry_path = Path(path).parent
        self._rebuild_dynamic_menus()
        self.job_detail.setText(f"已选实驾目录：{self.custom_telemetry_path.name}")

    def _selected_telemetry_folder(self) -> Path | None:
        if self.custom_telemetry_path is not None:
            if self.telemetry_index == 0:
                return self.custom_telemetry_path
            idx = self.telemetry_index - 1
            return Path(self.telemetry_records[idx]["folder"]) if 0 <= idx < len(self.telemetry_records) else None
        if 0 <= self.telemetry_index < len(self.telemetry_records):
            return Path(self.telemetry_records[self.telemetry_index]["folder"])
        return None

    def import_selected_telemetry(self) -> None:
        folder = self._selected_telemetry_folder()
        if folder is None:
            self.app.show_error("未找到实驾记录，请在驾驶中按 F9 录制，或点击「浏览…」选择。")
            return
        ds_id = self.tel_ds_id_entry.get().strip() or f"human-{datetime.now(UTC):%Y%m%d-%H%M%S}"
        try:
            saved = lab_service.import_telemetry_dataset(folder, ds_id, lab_root=self.lab_root)
        except (OSError, ValueError, TypeError, KeyError) as exc:
            self.app.show_error("导入失败", exc)
            return
        self.custom_telemetry_path = None
        self.refresh_all()
        self.job_summary.setText(f"导入完成 · {saved.name}")
        self.job_detail.setText("数据集已就绪，可用于后续训练。")

    def start_collect_demos(self) -> None:
        ds_id = self.demo_ds_id_entry.get().strip() or f"expert-{datetime.now(UTC):%Y%m%d-%H%M%S}"
        scenarios = lab_service.SCENARIO_BUNDLES[self.demo_scene_menu.selectedIndex][0]
        obs_mode = "vector" if self.demo_obs_menu.selectedIndex == 0 else "highway44"
        try:
            self.runner.start_collect_demos(dataset_id=ds_id, scenarios=scenarios, obs_mode=obs_mode)
        except (OSError, ValueError, RuntimeError) as exc:
            self.app.show_error("专家示范采集未启动", exc)
            return
        self._sync_job_ui()

    # ── 实验训练与学习曲线 ───────────────────────────────────────────────────────
    def _step_experiment(self, delta: int) -> None:
        if not self.experiments:
            return
        self.experiment_index = (self.experiment_index + delta) % len(self.experiments)
        self._dynamic_menus["exp_list"].set(self.experiment_index, fCommand=0)
        self._present_experiments()

    def _select_experiment(self, _label: str) -> None:
        self.experiment_index = self._dynamic_menus["exp_list"].selectedIndex
        self._present_experiments()

    def _draw_curve(self, points: list[tuple[int, float]], label: str) -> None:
        self.curve_node.removeNode()
        for node in self._curve_labels:
            node.destroy()
        self._curve_labels.clear()
        parent = self.tab_frames["experiments"]
        self.curve_node = parent.attachNewNode("studio-curve-lines")
        self.curve_title.setText(f"学习曲线 · {label}")
        if not points:
            self.curve_stats.setText("暂无检查点指标")
            return

        xs = [p[0] for p in points]
        ys = [p[1] for p in points]
        self.curve_stats.setText(f"最新 {ys[-1]:.2f}  ·  共 {len(points)} 个检查点")
        left, right, bottom, top = -1.42, -.18, -.25, .05
        lo_x, hi_x = min(xs), max(xs)
        lo_y, hi_y = min(ys), max(ys)
        if hi_y == lo_y:
            lo_y -= 1.0
            hi_y += 1.0
        else:
            pad = (hi_y - lo_y) * 0.12
            lo_y -= pad
            hi_y += pad
        span_x = max(1, hi_x - lo_x)
        span_y = max(1e-6, hi_y - lo_y)

        # 坐标网格线与 Y/X 刻度文字
        grid = LineSegs("curve-grid")
        grid.setColor(*LAB_GRID)
        grid.setThickness(1.0)
        for frac in (0.0, 0.5, 1.0):
            z = bottom + (top - bottom) * frac
            grid.moveTo(left, 0, z)
            grid.drawTo(right, 0, z)
            val = lo_y + span_y * frac
            self._curve_labels.append(
                self.app.text(f"{val:.1f}", left - .025, z - .009, .024, MUTED,
                              parent=parent, align=TextNode.ARight)
            )
        grid.moveTo(left, 0, bottom)
        grid.drawTo(left, 0, top)
        self.curve_node.attachNewNode(grid.create())

        # X 轴起止步数刻度
        self._curve_labels.append(
            self.app.text(f"{lo_x:,} 步", left, bottom - .052, .023, MUTED, parent=parent)
        )
        if hi_x != lo_x:
            self._curve_labels.append(
                self.app.text(f"{hi_x:,} 步", right, bottom - .052, .023, MUTED,
                              parent=parent, align=TextNode.ARight)
            )

        # 钢蓝粗折线 + 检查点菱形标记
        coords = [
            (
                left + (right - left) * (0.5 if len(points) == 1 else (step - lo_x) / span_x),
                bottom + (top - bottom) * ((val - lo_y) / span_y),
            )
            for step, val in points
        ]
        line = LineSegs("curve-series")
        line.setColor(*LAB_ACCENT_A)
        line.setThickness(2.6)
        for idx, (px, pz) in enumerate(coords):
            if idx == 0:
                line.moveTo(px, 0, pz)
            else:
                line.drawTo(px, 0, pz)
        self.curve_node.attachNewNode(line.create())

        for px, pz in coords:
            rounded_panel(self.curve_node, "curve-dot", (px - .014, px + .014, pz - .014, pz + .014),
                          LAB_ACCENT_B, .007)

    def _present_experiments(self) -> None:
        if not self.experiments:
            self.exp_status_badge.setText("暂无记录")
            self.exp_status_badge.setFg(MUTED)
            for val, sub in (
                (self.exp_kpi_algo, self.exp_kpi_algo_sub),
                (self.exp_kpi_steps, self.exp_kpi_steps_sub),
                (self.exp_kpi_ckpts, self.exp_kpi_ckpts_sub),
            ):
                val.setText("—")
                sub.setText("")
            self.exp_lineage_line.setText("在右侧新建训练任务")
            self._draw_curve([], "指标")
            for btn in (self.resume_btn, self.fork_btn, self.goto_pub_btn):
                btn["state"] = DGG.DISABLED
            return

        exp = self.experiments[self.experiment_index]
        status_map = {
            "completed": ("已完成", LAB_SUCCESS),
            "training": ("训练中", LAB_ACCENT_B),
            "failed": ("失败", LAB_ERROR),
            "created": ("已创建", MUTED),
        }
        st_txt, st_col = status_map.get(exp["status"], (exp["status"], LAB_ACCENT_A))
        self.exp_status_badge.setText(st_txt)
        self.exp_status_badge.setFg(st_col)

        self.exp_kpi_algo.setText(exp["algorithm"])
        self.exp_kpi_algo_sub.setText(f"预设 {exp['preset']}")
        self.exp_kpi_steps.setText(f"{exp['total_timesteps']:,}")
        self.exp_kpi_steps_sub.setText("44 维" if "44d" in exp["obs_contract"] else "72 维")
        ckpts = exp["checkpoints"]
        valid_ckpts = [c for c in ckpts if c["valid"]]
        self.exp_kpi_ckpts.setText(str(len(valid_ckpts)))
        self.exp_kpi_ckpts_sub.setText(valid_ckpts[-1]["name"] if valid_ckpts else "无可用存档")

        lineage = exp.get("lineage") or {}
        parent = (lineage.get("parent_checkpoint") or lineage.get("parent_strategy_id")
                  or lineage.get("dataset_id") or "从头训练")
        if len(str(parent)) > 36:
            parent = "…" + str(parent)[-35:]
        act_lbl = "直接控制" if "direct" in exp["action_contract"] else "规划残差"
        self.exp_lineage_line.setText(f"模式：{act_lbl}   ·   来源：{parent}")

        self._draw_curve(exp["curve_points"], exp["curve_label"])
        busy = self.runner.busy
        has_valid = bool(valid_ckpts)
        self.resume_btn["state"] = DGG.NORMAL if (has_valid and not busy) else DGG.DISABLED
        self.fork_btn["state"] = DGG.NORMAL if has_valid else DGG.DISABLED
        self.goto_pub_btn["state"] = DGG.NORMAL if has_valid else DGG.DISABLED

    def clear_fork_source(self) -> None:
        self.fork_source = None
        self.fork_source_label = "从头训练"
        self.fork_label.setText(self.fork_source_label)

    def fork_selected_experiment(self) -> None:
        if not self.experiments:
            return
        exp = self.experiments[self.experiment_index]
        valid = [c for c in exp["checkpoints"] if c["valid"]]
        if not valid:
            self.app.show_error("该实验没有有效检查点可供派生。")
            return
        latest = valid[-1]
        self.fork_source = Path(latest["path"])
        self.fork_source_label = f"{exp['exp_id']} / {latest['name']}"
        self.fork_label.setText(self.fork_source_label)

    def goto_publish_selected(self) -> None:
        if not self.experiments:
            return
        self.publish_exp_index = self.experiment_index
        self.publish_ckpt_index = 0
        self._rebuild_dynamic_menus()
        self._present_publish()
        self.switch_tab("publish")

    def start_resume_selected(self) -> None:
        if not self.experiments:
            return
        exp = self.experiments[self.experiment_index]
        try:
            extra = int(self.resume_steps_entry.get().strip())
            self.runner.start_resume(experiment_folder=exp["folder"], extra_timesteps=extra)
        except (OSError, ValueError, RuntimeError) as exc:
            self.app.show_error("续训未启动", exc)
            return
        self._sync_job_ui()

    def start_new_train(self) -> None:
        algo = lab_service.ALGO_OPTIONS[self.algo_menu.selectedIndex][0]
        preset = lab_service.PRESET_OPTIONS[self.preset_menu.selectedIndex][0]
        obs_mode, action_mode, _ = lab_service.CONTRACT_OPTIONS[self.contract_menu.selectedIndex]
        scenarios = lab_service.SCENARIO_BUNDLES[self.train_scene_menu.selectedIndex][0]
        exp_id = self.new_exp_id_entry.get().strip()
        ds_menu = self._dynamic_menus.get("train_ds")
        ds_id = None
        if ds_menu is not None and ds_menu.selectedIndex > 0:
            ds_id = self.datasets[ds_menu.selectedIndex - 1]["dataset_id"]
        try:
            steps_raw = self.train_steps_entry.get().strip()
            steps = int(steps_raw) if steps_raw and algo not in ("bc", "dagger", "es") else None
            seed_raw = self.train_seed_entry.get().strip()
            seed = int(seed_raw) if seed_raw else 42
            self.runner.start_train(
                algo=algo,
                preset=preset,
                obs_mode=obs_mode,
                action_mode=action_mode,
                scenarios=scenarios,
                exp_id=exp_id,
                timesteps=steps,
                dataset_id=ds_id,
                fork_from=self.fork_source,
                seed=seed,
            )
        except (OSError, ValueError, RuntimeError) as exc:
            self.app.show_error("训练任务未启动", exc)
            return
        self._sync_job_ui()

    # ── 评测发布 ─────────────────────────────────────────────────────────────────
    def _select_publish_exp(self, _label: str) -> None:
        self.publish_exp_index = self._dynamic_menus["pub_exp"].selectedIndex
        self.publish_ckpt_index = 0
        self._rebuild_publish_ckpt_menu()
        self._present_publish()

    def _select_publish_ckpt(self, _label: str) -> None:
        self.publish_ckpt_index = self._dynamic_menus["pub_ckpt"].selectedIndex
        self._present_publish()

    def _selected_publish_checkpoint(self) -> dict | None:
        ckpts = self._publish_checkpoints()
        if not ckpts or not (0 <= self.publish_ckpt_index < len(ckpts)):
            return None
        return ckpts[self.publish_ckpt_index]

    def _present_publish(self) -> None:
        ckpt = self._selected_publish_checkpoint()
        if ckpt is None:
            for val, sub in (
                (self.ckpt_kpi_step, self.ckpt_kpi_step_sub),
                (self.ckpt_kpi_contract, self.ckpt_kpi_contract_sub),
                (self.ckpt_kpi_state, self.ckpt_kpi_state_sub),
                (self.ckpt_kpi_hash, self.ckpt_kpi_hash_sub),
            ):
                val.setText("—")
                sub.setText("")
            self.ckpt_meta.setText("暂无可发布存档点，请先完成训练。")
            self.pub_start_btn["state"] = DGG.DISABLED
            return
        if not ckpt["valid"]:
            self.ckpt_kpi_step.setText(str(ckpt["timesteps"]))
            self.ckpt_kpi_step_sub.setText("校验未通过")
            self.ckpt_kpi_hash.setText("损坏")
            self.ckpt_kpi_hash.setFg(LAB_ERROR)
            self.ckpt_kpi_hash_sub.setText("")
            self.ckpt_meta.setText(f"存档点 {ckpt['name']} 校验失败：{ckpt['error']}")
            self.pub_start_btn["state"] = DGG.DISABLED
            return

        obs_short = "44 维" if "44d" in ckpt["obs_contract"] else "72 维"
        act_lbl = "直接控制" if "direct" in ckpt["action_contract"] else "规划残差"
        self.ckpt_kpi_step.setText(f"{ckpt['timesteps']:,}")
        self.ckpt_kpi_step_sub.setText(ckpt["backend"])
        self.ckpt_kpi_contract.setText(obs_short)
        self.ckpt_kpi_contract_sub.setText(act_lbl)
        full_state = ckpt["has_vec_normalize"] or ckpt["has_replay_buffer"]
        self.ckpt_kpi_state.setText("完整" if full_state else "仅权重")
        self.ckpt_kpi_state_sub.setText("可续训" if full_state else "可发布")
        self.ckpt_kpi_hash.setText("通过")
        self.ckpt_kpi_hash.setFg(LAB_SUCCESS)
        self.ckpt_kpi_hash_sub.setText("校验正常")

        metrics_str = "   ·   ".join(
            f"{k} = {v:.3f}" if isinstance(v, float) else f"{k} = {v}"
            for k, v in list(ckpt.get("metrics", {}).items())[:4]
        ) or "暂无训练指标"
        self.ckpt_meta.setText(metrics_str)
        self.pub_start_btn["state"] = DGG.DISABLED if self.runner.busy else DGG.NORMAL

    def start_publish_selected(self) -> None:
        ckpt = self._selected_publish_checkpoint()
        if ckpt is None or not ckpt["valid"]:
            self.app.show_error("请先选择一个有效检查点。")
            return
        try:
            self.runner.start_publish(
                checkpoint=ckpt["path"],
                strategy_id=self.pub_id_entry.get().strip(),
                display_name=self.pub_name_entry.get().strip(),
                version=self.pub_ver_entry.get().strip(),
            )
            self.pub_feedback.setText("正在后台评测并发布，请稍候…")
        except (OSError, ValueError, RuntimeError) as exc:
            self.app.show_error("闭环评测发布未启动", exc)
            return
        self._sync_job_ui()

    def open_last_publish_report(self) -> None:
        if self.last_published_report is None or not self.last_published_report.is_file():
            self.app.show_error("暂无可打开的闭环评测报告。")
            return
        try:
            os.startfile(self.last_published_report)
        except OSError as exc:
            self.app.show_error("无法打开评测报告", exc)

    # ── 游戏策略库 ───────────────────────────────────────────────────────────────
    def _step_strategy(self, delta: int) -> None:
        if not self.strategies:
            return
        self.strategy_index = (self.strategy_index + delta) % len(self.strategies)
        self._dynamic_menus["cat_list"].set(self.strategy_index, fCommand=0)
        self._present_catalog()

    def _select_strategy(self, _label: str) -> None:
        self.strategy_index = self._dynamic_menus["cat_list"].selectedIndex
        self._present_catalog()

    def _present_catalog(self) -> None:
        if not self.strategies:
            self.cat_title.setText("尚无策略")
            self.cat_badge.setText("")
            self.cat_src.setText("")
            self.cat_meta.setText("")
            self.cat_eval_note.setText("")
            for btn in (self.cat_fork_btn, self.cat_report_btn, self.cat_delete_btn):
                btn["state"] = DGG.DISABLED
            return

        item = self.strategies[self.strategy_index]
        self.cat_title.setText(item["display_name"])
        if item["compatible"]:
            self.cat_badge.setText("游戏可用" if item["source"] == "published" else "内置就绪")
            self.cat_badge.setFg(LAB_SUCCESS)
        else:
            self.cat_badge.setText(f"不可用 · {item['incompatible_reason']}")
            self.cat_badge.setFg(LAB_ERROR)
        self.cat_src.setText("自研策略" if item["source"] == "published" else "内置策略")

        kind_map = {"direct": "直接控制", "residual": "规划残差", "planner_driven": "轨迹规划"}
        plan_lbl = "Frenet 规划" if item.get("requires_planner") == "frenet_lattice" else "无规划器"
        self.cat_kpi_algo.setText(item.get("algorithm") or "—")
        self.cat_kpi_algo_sub.setText(f"v{item.get('version') or '1.0'}")
        self.cat_kpi_act.setText(kind_map.get(item.get("action_kind"), item.get("action_kind") or "—"))
        self.cat_kpi_act_sub.setText(plan_lbl)
        self.cat_meta.setText(
            f"ID：{item['id']}\n{item.get('eval_summary') or '—'}"
        )

        ev = item.get("evaluation")
        if isinstance(ev, dict):
            self.eval_kpi_score.setText(f"{ev.get('mean_score', 0.0):.1f}")
            self.eval_kpi_score_sub.setText("/ 100")
            self.eval_kpi_comp.setText(f"{ev.get('completion_rate_pct', 0.0):.0f}%")
            self.eval_kpi_comp_sub.setText(f"碰撞率 {ev.get('collision_rate_pct', 0.0):.1f}%")
            self.eval_kpi_ttc.setText(f"{ev.get('min_ttc_s', 0.0):.1f} s")
            self.eval_kpi_ttc_sub.setText("最小前向时距")
            self.eval_kpi_emerg.setText(str(ev.get("solver_emerg_count", 0)))
            self.eval_kpi_emerg_sub.setText("求解异常")
            self.cat_eval_note.setText("已通过全路况闭环评测。")
        else:
            for val, sub in (
                (self.eval_kpi_score, self.eval_kpi_score_sub),
                (self.eval_kpi_comp, self.eval_kpi_comp_sub),
                (self.eval_kpi_ttc, self.eval_kpi_ttc_sub),
                (self.eval_kpi_emerg, self.eval_kpi_emerg_sub),
            ):
                val.setText("内置")
                sub.setText("默认可用")
            self.cat_eval_note.setText(item.get("eval_summary") or "内置默认策略。")

        can_fork = item["compatible"] and (Path(item["folder"]) / "weights.npz").is_file()
        self.cat_fork_btn["state"] = DGG.NORMAL if can_fork else DGG.DISABLED
        self.cat_report_btn["state"] = DGG.NORMAL if item.get("report_path") else DGG.DISABLED
        self.cat_delete_btn["state"] = DGG.NORMAL if item["source"] == "published" else DGG.DISABLED

    def fork_selected_strategy(self) -> None:
        if not self.strategies:
            return
        item = self.strategies[self.strategy_index]
        self.fork_source = Path(item["folder"])
        self.fork_source_label = f"策略 {item['id']}"
        self.fork_label.setText(self.fork_source_label)
        self.switch_tab("experiments")

    def open_strategy_report(self) -> None:
        if not self.strategies:
            return
        report = self.strategies[self.strategy_index].get("report_path", "")
        if not report:
            self.app.show_error("该策略暂无 HTML 评测报告。")
            return
        try:
            os.startfile(report)
        except OSError as exc:
            self.app.show_error("无法打开评测报告", exc)

    def remove_selected_strategy(self) -> None:
        if not self.strategies:
            return
        item = self.strategies[self.strategy_index]
        if item["source"] != "published":
            self.app.show_error("内置策略不可删除。")
            return
        try:
            lab_service.remove_published_strategy(item["id"], published_dir=self.published_dir)
        except (OSError, ValueError) as exc:
            self.app.show_error("下架策略失败", exc)
            return
        self.refresh_all()
        self.job_summary.setText(f"已移除策略 · {item['id']}")
        self.job_detail.setText("在游戏车库「驾驶系统」点击「刷新策略库」即可同步。")

    # ── 作业轮询与日志抽屉 ───────────────────────────────────────────────────────
    def cancel_job(self) -> None:
        self.runner.cancel()
        self._sync_job_ui()

    def toggle_log_panel(self) -> None:
        if self.log_panel.isHidden():
            self._refresh_log_text()
            self.log_panel.show()
        else:
            self.log_panel.hide()

    def _refresh_log_text(self) -> None:
        lines = self.runner.read_log_tail(16)
        self.log_text.setText("\n".join(lines) if lines else "暂无后台作业日志。")
        has_file = self.runner.current is not None and bool(self.runner.current.log_path)
        self.open_log_btn["state"] = DGG.NORMAL if has_file else DGG.DISABLED

    def open_log_file(self) -> None:
        job = self.runner.current
        if job is None or not job.log_path or not Path(job.log_path).is_file():
            self.app.show_error("日志文件不存在。")
            return
        try:
            os.startfile(job.log_path)
        except OSError as exc:
            self.app.show_error("无法打开日志文件", exc)

    def _sync_job_ui(self) -> None:
        job = self.runner.poll()
        busy = job is not None and job.status == "running"
        self.stop_button["state"] = DGG.NORMAL if busy else DGG.DISABLED
        self.demo_start_btn["state"] = DGG.DISABLED if busy else DGG.NORMAL
        self.train_start_btn["state"] = DGG.DISABLED if busy else DGG.NORMAL
        if job is None:
            return
        state_labels = {
            "running": ("运行中", LAB_ACCENT_B),
            "completed": ("已完成", LAB_SUCCESS),
            "failed": ("失败", LAB_ERROR),
            "cancelled": ("已停止", MUTED),
        }
        tag, color = state_labels[job.status]
        self.job_dot.setColor(*color)
        self.job_summary.setText(f"{tag} · {job.title}  ({job.elapsed_s:.1f} s)")
        self.job_summary.setFg(color)
        latest = job.tail_lines[-1] if job.tail_lines else "等待输出…"
        if len(latest) > 76:
            latest = latest[:75] + "…"
        self.job_detail.setText(latest)
        if not self.log_panel.isHidden():
            self._refresh_log_text()

        token = f"{job.job_id}:{job.status}"
        if token != self._last_job_state:
            self._last_job_state = token
            if job.status in ("completed", "failed", "cancelled"):
                if job.kind == "publish":
                    if job.status == "completed" and job.result_line:
                        report = Path(job.result_line) / "report.html"
                        self.last_published_report = report if report.is_file() else None
                        self.pub_report_btn["state"] = (
                            DGG.NORMAL if self.last_published_report is not None else DGG.DISABLED
                        )
                        self.pub_feedback.setText(f"发布成功：{job.result_line}\n已同步至游戏策略库。")
                    else:
                        self.pub_feedback.setText(f"发布未通过或中止：\n{job.result_line or '详见作业日志。'}")
                self.refresh_all()

    def update(self) -> None:
        if self.runner.current is None:
            return
        now = perf_counter()
        if self.runner.current.status == "running" and now - self._last_poll >= 0.25:
            self._last_poll = now
            self._sync_job_ui()
