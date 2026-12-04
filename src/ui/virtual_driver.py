"""方案库内的道路复测内容；顺序关闭原世界、A与B，不叠加物理会话。"""

from datetime import UTC, datetime

from direct.gui import DirectGuiGlobals as DGG
from direct.gui.DirectGui import DirectFrame
from panda3d.core import LineSegs, TextNode

from road_comparison import (
    RoadComparison,
    RoadResults,
    comparison_rows,
    context_mismatches,
    export_comparison,
)
from slalom_lesson import GATES
from ui.lab_widgets import (
    LAB_ACCENT_A,
    LAB_ACCENT_B,
    LAB_CARD,
    LAB_ERROR,
    LAB_GRID,
    LAB_SUCCESS,
    LAB_SURFACE,
    LAB_TEXT,
    LAB_TRACK,
    MUTED,
    button_textures,
    rounded_panel,
)
from ui.road_review import RoadReviewPanel
from vehicle_parameters import config_from_document
from vehicle_schemes import load_scheme
from vehicle_state import FIXED_DT
from virtual_test_driver import target_x

METRICS = (('valid_seconds', '有效用时', 's'), ('gates', '通过门数', '/6'),
           ('minimum_clearance_m', '最小车身余量', 'm'), ('peak_beta_deg', '峰值侧偏', '°'),
           ('peak_roll_deg', '峰值侧倾', '°'), ('esc_seconds', 'ESC介入', 's'))
RESULT_NOTE = '轨迹与指标统计至各自结束时刻；完整通过六门计入有效用时，玩家成绩独立保存。'


class VirtualDriverPanel:
    def __init__(self, app, schemes):
        self.app, self.schemes = app, schemes
        self.comparison = None
        self.identities, self.names = None, None
        self.report = None
        self.shown_records = -1
        self.lateral_limit = 4.
        self.root = DirectFrame(parent=schemes.root, frameColor=LAB_CARD,
            frameSize=(-1.78, 1.78, -1.5, 1.5), sortOrder=101, state=DGG.NORMAL)
        glyphs = TextNode('virtual-road-button-glyphs')
        glyphs.setFont(app.font)
        glyphs.setText('关闭驾驶B连续过门运行道路AB逐门复盘导出打开报告取消返回方案')
        self.button_glyphs = glyphs
        self.button_geometry = glyphs.generate()
        self.title = app.text("方案试车对比", -1.52, .63, .058, parent=self.root, font=app.heading_font)
        self.close_button = app.button("关闭", 1.42, .66, .28, self.hide, parent=self.root)
        app.text("按相同方式驾驶两套方案，比较过门结果。",
                 -1.52, .51, .040, LAB_ACCENT_A, parent=self.root)
        self.scheme_names, self.result_labels, self.progress_fills, self.distance_labels = [], [], [], []
        for side, left, color in ((0, -1.50, LAB_ACCENT_A), (1, .07, LAB_ACCENT_B)):
            rounded_panel(self.root, 'road-status', (left, left+1.43, .18, .43), LAB_SURFACE)
            name = app.text('', left+.08, .35, .042, color, parent=self.root)
            self.scheme_names.append(name)
            self.result_labels.append(app.text('', left+.08, .255, .045, parent=self.root))
            distance = app.text('', left+1.35, .255, .040, MUTED, parent=self.root)
            distance['align'] = TextNode.ARight
            self.distance_labels.append(distance)
            rounded_panel(self.root, 'road-progress-track', (left+.08, left+1.35, .205, .22), LAB_TRACK, .007)
            fill = rounded_panel(self.root, 'road-progress', (0., 1., 0., .015), color, .007)
            fill.setPos(left+.08, 0., .205)
            self.progress_fills.append(fill)
        rounded_panel(self.root, 'road-overview', (-1.50, .65, -.34, .15), LAB_SURFACE)
        app.text('实际行驶路线', -1.39, .06, .040, parent=self.root)
        app.text('一', -.48, .06, .040, LAB_ACCENT_A, parent=self.root)
        app.text('二', -.22, .06, .040, LAB_ACCENT_B, parent=self.root)
        app.text('0', -1.39, -.30, .040, MUTED, parent=self.root)
        self.path_legend = app.text('灰线为目标', -1.10, -.30, .040, MUTED, parent=self.root)
        app.text('320m →', .25, -.30, .040, MUTED, parent=self.root)
        self.lateral_axis = app.text('', -1.40, -.01, .040, MUTED, parent=self.root)
        self.lines = self.root.attachNewNode('road-overview-lines')
        self.paths = []
        self.gate_labels = []
        self.summary = app.text('等待试车', .80, .03, .078, LAB_ACCENT_A, parent=self.root)
        self.summary_note = app.text('选择两套方案后开始试车', .80, -.09, .040, parent=self.root)
        self.summary_note.textNode.setWordwrap(19)
        self.summary_time = app.text('', .80, -.26, .045, parent=self.root)
        self.details = DirectFrame(parent=self.root, frameColor=LAB_CARD,
            frameSize=(-1.78, 1.78, -1, .43), sortOrder=104, state=DGG.NORMAL)
        app.text('完整道路指标', -1.45, .30, .047, parent=self.details)
        self.metric_headers = []
        for label, x in (('指标', -1.42), ('方案一', -.13), ('方案二', .65), ('变化', 1.43)):
            node = app.text(label, x, .17, .040, MUTED, parent=self.details)
            if x != -1.42:
                node['align'] = TextNode.ARight
            self.metric_headers.append(node)
        self.metric_rows = []
        for index in range(6):
            row = []
            for x in (-1.42, -.13, .65, 1.43):
                node = app.text('', x, .06-index*.080, .040,
                                LAB_ACCENT_A if x == 1.43 else LAB_TEXT, parent=self.details)
                if x != -1.42:
                    node['align'] = TextNode.ARight
                row.append(node)
            self.metric_rows.append(row)
        app.button('收起', 1.17, -.83, .45, self.details.hide, parent=self.details)
        app.button('完整指标 ›', -1.15, -.66, .72, self.toggle_details, parent=self.root)
        self.details.hide()
        self.progress = app.text("", -1.52, -.45, .042, LAB_ACCENT_A, parent=self.root)
        self.note = app.text(RESULT_NOTE, -1.45, -.45, .040, LAB_ACCENT_A, parent=self.details)
        self.note.textNode.setWordwrap(66)
        self.failure = app.text("", -1.52, -.55, .040, LAB_ERROR, parent=self.root)
        self.failure.textNode.setWordwrap(85)
        self.drive_note = app.text("", -1.45, -.53, .040, LAB_ACCENT_A, parent=self.details)
        self.drive_note.textNode.setWordwrap(52)
        self.drive_button = app.button("试驾方案二", 1.15, -.86, .72, self.drive_slalom,
                                       parent=self.root, accent=True)
        self.run_button = app.button("开始试车", -1.18, -.86, .72, self.start, parent=self.root, accent=True)
        self.review = RoadReviewPanel(app, self)
        self.review_button = app.button("逐门复盘", -.37, -.86, .70, self.review.show, parent=self.root)
        self.report_button = app.button("导出/打开报告", .45, -.86, .66, self.open_report, parent=self.root)
        self.stop_button = app.button("返回方案", 1.15, .53, .72, self.hide, parent=self.root)
        self.drive_button.hide()
        self.root.hide()

    def toggle_details(self):
        self.details.show() if self.details.isHidden() else self.details.hide()

    def set_scheme_names(self):
        for side, node in enumerate(self.scheme_names):
            node.setText(f"{'方案一' if side == 0 else '方案二'} · {self.names[side][:21]}")

    def point(self, distance, lateral):
        return (-1.37+distance/320*1.92, 0., -.12+lateral/self.lateral_limit*.15)

    def draw_paths(self, records):
        for label in self.gate_labels:
            label.destroy()
        self.gate_labels.clear()
        self.lines.removeNode()
        self.lines = self.root.attachNewNode('road-overview-lines')
        self.paths = []
        self.lateral_limit = max(4., max((abs(row['x']) for record in records for row in record.rows), default=0.))
        self.lateral_axis.setText(f'±{self.lateral_limit:g}m')
        grid = LineSegs()
        grid.setColor(*LAB_GRID)
        for lateral in (-self.lateral_limit, 0., self.lateral_limit):
            grid.moveTo(*self.point(0., lateral))
            grid.drawTo(*self.point(320., lateral))
        for index, (distance, lateral) in enumerate(GATES):
            x, _, _ = self.point(distance, lateral)
            self.gate_labels.append(self.app.text(str(index+1), x-.016, -.25, .035, MUTED, parent=self.root))
            grid.moveTo(*self.point(distance, lateral-2.))
            grid.drawTo(*self.point(distance, lateral+2.))
        self.lines.attachNewNode(grid.create())
        target = LineSegs()
        target.setColor(*MUTED)
        target.moveTo(*self.point(0., target_x(0.)))
        for distance in range(2, 321, 2):
            target.drawTo(*self.point(distance, target_x(distance)))
        self.lines.attachNewNode(target.create())
        for record, color in zip(records, (LAB_ACCENT_A, LAB_ACCENT_B)):
            path = LineSegs()
            path.setColor(*color)
            path.setThickness(2.5)
            path.moveTo(*self.point(0., record.snapshots[0].player.position[0]))
            # 仅概览稀疏采点，末点保留实际停止位置；完整逐拍数据仍属于原记录/复盘。
            for row in record.rows[::12]:
                path.drawTo(*self.point(row['position'], row['x']))
            if record.rows:
                row = record.rows[-1]
                path.drawTo(*self.point(row['position'], row['x']))
            self.paths.append(self.lines.attachNewNode(path.create()))

    def update_cards(self):
        comparison = self.comparison
        records = comparison.records if comparison is not None else ()
        for side in (0, 1):
            position = 0.
            if side < len(records):
                record = records[side]
                metrics = record.metadata['metrics']
                value = (f"已完成 · {metrics['valid_seconds']:.3f}s" if metrics['completed'] else
                         f"未完成 · {metrics['gates']}/6门")
                position = record.rows[-1]['position'] if record.rows else 0.
            elif comparison is not None and not comparison.done and side == comparison.index:
                value = f"试车中 · {comparison.run.lesson.snapshot.gates}/6门"
                position = comparison.run.rows[-1]['position'] if comparison.run.rows else 0.
            else:
                value = '等待试车'
            self.result_labels[side].setText(value)
            self.distance_labels[side].setText(f'{position:.0f} / 320m')
            self.progress_fills[side].setSx(1.27*max(0., min(1., position/320)))

        if len(records) > 1:
            measured = records[1].metadata['metrics']
            self.summary.setText(f"{measured['gates']} / 6")
            self.summary['fg'] = LAB_SUCCESS if measured['completed'] else LAB_ERROR
            self.summary_note.setText('方案二全部通过' if measured['completed'] else '方案二未完成')
            seconds = measured['valid_seconds']
            self.summary_time.setText(f'{seconds:.2f} 秒' if seconds is not None else '用时 —')
        else:
            self.summary.setText('等待方案二' if records else '等待试车')
            self.summary['fg'] = LAB_ACCENT_A
            self.summary_note.setText('方案一已结束' if records else '点击“开始试车”运行对比')
            self.summary_time.setText('')

    def show(self):
        self.app.blur_entries()
        self.schemes.name_entry["focus"] = 0
        try:
            items = (self.schemes.selected(0), self.schemes.selected(1))
        except ValueError as error:
            self.app.show_error("先保存两套方案再比较道路表现", error)
            return
        identities = tuple(item.id for item in items)
        if identities != self.identities:
            self.close()
            self.identities, self.names = identities, tuple(item.name for item in items)
            self.comparison, self.report = None, None
            self.paint_records(())
            self.progress.setText("点击“开始试车”运行对比，随后查看两套方案的表现。")
            self.failure.setText("")
            self.note.setText(RESULT_NOTE)
        self.set_scheme_names()
        self.run_button['state'] = DGG.NORMAL if self.comparison is None or self.comparison.done else DGG.DISABLED
        self.report_button["state"] = DGG.NORMAL if self.comparison is not None and self.comparison.done else DGG.DISABLED
        self.review_button["state"] = (DGG.NORMAL if self.comparison is not None
            and self.comparison.done and self.comparison.records else DGG.DISABLED)
        self.set_drive_state()
        self.update_cards()
        self.root.show()

    def start(self):
        try:
            items = tuple(load_scheme(self.app.scheme_root, identity) for identity in self.identities)
            for item in items:
                item.records()
        except (OSError, ValueError, KeyError, TypeError) as error:
            self.app.show_error("原始方案未通过校验，未开始道路试车", error)
            return
        self.close()
        self.comparison, self.report = None, None
        self.names = tuple(item.name for item in items)
        self.set_scheme_names()
        self.note.setText(RESULT_NOTE)
        self.paint_records(())
        self.update_cards()
        self.report_button['state'] = self.review_button['state'] = self.drive_button['state'] = DGG.DISABLED
        self.failure.setText('')
        self.progress.setText('正在准备方案一 · 原试验记录保留')
        app = self.app
        # 保留原试验与草稿，只关闭其物理世界；道路复测不成为第二个同时运行的世界。
        if app.run_state is not None:
            app.record = app.active_record()
            app.run_state.close()
            app.run_state = None
        app.playing = False
        try:
            self.comparison = RoadComparison(items[0].vehicle, items[1].vehicle)
        except (OSError, ArithmeticError, ValueError, RuntimeError) as error:
            self.progress.setText('本轮未开始，方案与原试验记录保留')
            app.show_error("道路试车未开始，原试验保留", error)
            return
        self.run_button["state"] = self.report_button["state"] = DGG.DISABLED
        self.review_button["state"] = DGG.DISABLED
        self.drive_button["state"] = DGG.DISABLED
        self.failure.setText("")
        self.update_cards()
        self.progress.setText("正在测试方案一，关闭可取消。")

    def update(self):
        comparison = self.comparison
        if comparison is None or comparison.done:
            return
        try:
            comparison.advance()
        except (OSError, ArithmeticError, ValueError, RuntimeError) as error:
            self.app.show_error("道路试车停止，已完成步保留", error)
        if self.shown_records != len(comparison.records) or comparison.done:
            self.present()
        self.update_cards()
        if comparison.done:
            self.save_report()
        else:
            self.progress.setText(f"正在测试{'方案一' if comparison.index == 0 else '方案二'} · 仿真 {comparison.run.ticks*FIXED_DT:.1f} 秒"
                                  f" / 计算 {comparison.run.compute_seconds:.1f} 秒")

    def paint_records(self, records):
        self.shown_records = len(records)
        rows = comparison_rows(records)
        for index, (key, label, unit) in enumerate(METRICS):
            values = [f'{label} ({unit})']
            for side in (0, 1):
                value = records[side].metadata['metrics'][key] if side < len(records) else None
                values.append('待完成' if side >= len(records) else
                              '未完成' if value is None and key == 'valid_seconds' else
                              '—' if value is None else f'{value:g}' if key == 'gates' else f'{value:.3f}')
            delta = rows[index]['delta'] if rows else None
            values.append('—' if delta is None else f'{delta:+.3f}')
            for node, value in zip(self.metric_rows[index], values, strict=True):
                node.setText(value)
        self.draw_paths(records)

    def present(self):
        comparison = self.comparison
        self.set_scheme_names()
        self.paint_records(comparison.records)
        reasons = [f"方案{'一二'[index]}：{record.metadata['metrics']['reason']}" for index, record in enumerate(comparison.records)
                   if not record.metadata['metrics']['completed']]
        self.failure.setText("\n".join(reasons))
        mismatches = context_mismatches(comparison.records)
        if mismatches:
            self.failure.setText("条件变化，不计算差值："+"、".join(mismatches))
        if comparison.done:
            self.progress.setText({"complete": "试车已完成", "cancelled": "已取消，当前已完成步保留",
                                   "failed": "物理求解失败，已完成步保留"}[comparison.status])
        self.run_button["state"] = self.report_button["state"] = DGG.NORMAL if comparison.done else DGG.DISABLED
        self.review_button["state"] = DGG.NORMAL if comparison.done and comparison.records else DGG.DISABLED
        self.set_drive_state()
        self.update_cards()

    def set_drive_state(self):
        available = self.comparison is not None and self.comparison.done and len(self.comparison.records) == 2
        self.drive_button["state"] = DGG.NORMAL if available else DGG.DISABLED
        self.drive_button.show() if available else self.drive_button.hide()
        self.run_button["frameTexture"] = button_textures(False if available else "lab_primary")
        self.run_button["text_fg"] = LAB_TEXT if available else (1, 1, 1, 1)
        if available:
            friction = self.comparison.records[1].metadata["original_vehicle"]["config"]["road_friction"]
            self.drive_note.setText(f"试驾沿用方案路面 μ={friction:g} / 当前输入模式\n虚拟复测基准 μ=1.1，玩家成绩独立记录。")
        else:
            self.drive_note.setText("完成两套方案的试车后，可驾驶方案二进行同一课题。")

    def checked_right(self):
        if self.comparison is None or not self.comparison.done or len(self.comparison.records) != 2:
            raise ValueError("方案二尚无已完成的试车记录")
        item = load_scheme(self.app.scheme_root, self.identities[1])
        item.records()
        original = self.comparison.records[1].metadata["original_vehicle"]
        if (item.vehicle.design_id != original["design_id"]
                or config_from_document(original["config"], item.vehicle.config) != item.vehicle.config):
            raise ValueError("B硬件已经改变，请重新运行道路A/B")
        return item

    def drive_slalom(self):
        try:
            item = self.checked_right()
            item.vehicle.save(self.app.workspace_path)
        except (OSError, ValueError, KeyError, TypeError) as error:
            self.app.show_error("B未进入过门课题，原对比保留", error)
            return
        self.app.workspace_vehicle = item.vehicle
        self.app.driving_car_button["state"] = DGG.NORMAL
        self.app.next_drive = self.app.next_slalom = True
        self.app.back_to_game()

    def load_right(self):
        try:
            item = self.checked_right()
            self.schemes.refresh(item.id)
        except (OSError, ValueError, KeyError, TypeError) as error:
            self.app.show_error("原B方案未载回，对比保留", error)
            return
        self.schemes.load_right()

    def capture(self):
        if self.comparison is None:
            return None
        visible = not self.root.isHidden()
        reviewing = not self.review.root.isHidden()
        position = self.review.slider["value"]
        self.close()
        return {"identities": self.identities, "names": self.names,
            "records": tuple(self.comparison.records), "status": self.comparison.status,
            "report": self.report, "visible": visible, "reviewing": reviewing, "position": position}

    def restore(self, state):
        self.identities, self.names = state["identities"], state["names"]
        self.comparison = RoadResults(state["records"], state["status"])
        self.report = state["report"]
        self.set_scheme_names()
        self.present()
        if state["visible"]:
            self.schemes.show()
            for side, identity in enumerate(self.identities):
                matches = [i for i, item in enumerate(self.schemes.schemes) if item.id == identity]
                if matches:
                    self.schemes.indices[side] = matches[0]
                    self.schemes.build_menu(side)
            self.schemes.present()
            self.root.show()
            if state["reviewing"]:
                self.review.show()
                self.review.slider["value"] = state["position"]
                self.review.seek()

    def save_report(self):
        if self.comparison is None or not self.comparison.done:
            return False
        try:
            folder = self.app.output/(datetime.now(UTC).strftime("%Y%m%d-%H%M%S-%f")+"-virtual-road")
            self.report = export_comparison(self.comparison, folder, self.names)
        except (OSError, ValueError, TypeError) as error:
            self.app.show_error("道路报告未保存，内存结果保留；可点击报告重试", error)
            return False
        self.note.setText("报告已保存；余量/侧偏截止各自终点或失败步，先看是否完成再比较。")
        return True

    def open_report(self):
        if self.report is None and not self.save_report():
            return
        self.app.last_report = self.report
        self.app.open_report()

    def close(self):
        self.review.hide()
        if self.comparison is not None:
            try:
                self.comparison.close()
            except (OSError, ArithmeticError, ValueError, RuntimeError) as error:
                self.app.show_error("道路试车已关闭，部分记录整理失败", error)

    def escape(self):
        if not self.review.root.isHidden():
            self.review.hide()
        elif not self.details.isHidden():
            self.details.hide()
        else:
            self.hide()

    def hide(self):
        self.details.hide()
        self.close()
        if self.comparison is not None:
            self.present()
        self.root.hide()
