"""时间轴与工作方式切换的所有权；真实图形另由lab_ui_check验证。"""

from types import SimpleNamespace

import pytest

from lab_application import VehicleLab
from lab_experiment import LabOptions
from ui.lab_widgets import LabOptionMenu


def test_menu_hover_does_not_shrink_hitbox_or_change_text_size():
    item = {"frameSize": (0, .60, -.04, .04), "text_scale": (.038, .038),
            "frameColor": (1, 1, 1, 1)}
    menu = {"highlightColor": (.85, .91, .91, 1)}
    class HoverMenu(dict):
        highlightedIndex = None

    fake = HoverMenu(menu)
    for _ in range(20):
        LabOptionMenu._highlightItem(fake, item, 2)
        assert fake.highlightedIndex == 2
        assert item["frameSize"] == (0, .60, -.04, .04)
        assert item["text_scale"] == (.038, .038)
        LabOptionMenu._unhighlightItem(fake, item, (1, 1, 1, 1))
        assert fake.highlightedIndex is None
    assert item["frameColor"] == (1, 1, 1, 1)


def test_programmatic_slider_events_do_not_pause_computation_and_user_scrub_does():
    shown = []
    run = SimpleNamespace(paused=False)
    fake = SimpleNamespace(_seeking=False, pointer_pressed=False,
        run_state=run, timeline=SimpleNamespace(getValue=lambda: .25), show_sample=shown.append, playing=True)
    VehicleLab.seek(fake)
    assert not run.paused and shown == []
    fake.pointer_pressed = True
    VehicleLab.seek(fake)
    assert run.paused and shown == [30]
    assert not fake.playing


def test_widget_press_release_reads_last_native_value_before_queued_adjust(workbench):
    from direct.gui import DirectGuiGlobals as DGG

    app = workbench
    app.set_options(LabOptions(speed_kph=15, duration=.1))
    app.start_experiment()
    while not app.run_state.done:
        app.run_state.step()
    app.refresh_plots()
    app.show_sample(12)
    app.engine.messenger.send(DGG.B1PRESS+app.timeline.thumb.guiId, [None])
    assert app.pointer_pressed
    app.timeline.guiItem.setValue(.025)
    app.engine.messenger.send(DGG.B1RELEASE+app.timeline.thumb.guiId, [None])
    assert not app.pointer_pressed and app.view_index == 3
    assert "0.025" in app.cursor_label.getText()


def test_switch_requests_exit_and_cleanup_releases_world_once():
    calls = []
    fake = SimpleNamespace(userExit=lambda: calls.append("exit"))
    VehicleLab.exit_lab(fake)
    assert calls == ["exit"]
    fake = SimpleNamespace(_closed=False,
        engine=SimpleNamespace(taskMgr=SimpleNamespace(remove=lambda _: None),
                               destroy=lambda: calls.append("window-close")),
        ignoreAll=lambda: None, design_loop=SimpleNamespace(close=lambda: None),
        driving_studio=SimpleNamespace(close=lambda: calls.append("studio-stop")),
        schemes=SimpleNamespace(hide=lambda: calls.append("schemes-stop")),
        run_state=SimpleNamespace(close=lambda: calls.append("world-close")),
        scene=SimpleNamespace(close=lambda: calls.append("scene-close")),
        root=SimpleNamespace(destroy=lambda: None))
    VehicleLab.close_game(fake)
    VehicleLab.close_game(fake)
    assert calls.count("studio-stop") == 1 and calls.index("studio-stop") < calls.index("world-close")
    assert calls.count("schemes-stop") == 1 and calls.index("schemes-stop") < calls.index("world-close")
    assert calls.count("world-close") == 1
    assert calls.index("world-close") < calls.index("window-close")


@pytest.fixture(scope="module")
def workbench(tmp_path_factory):
    app = VehicleLab(offscreen=True, output=tmp_path_factory.mktemp("lab-ui"))
    app.engine.taskMgr.remove("lab-update")
    yield app
    app.close_game()


def test_lab_environment_is_scoped_to_scene_and_shadow_tracks_on_texel_grid(workbench):
    from panda3d.core import Vec3

    from rendering import ScenePipeline

    app = workbench
    scene = app.scene
    assert isinstance(app.pipeline, ScenePipeline)
    texture = scene.environment.filtered_env_map
    assert scene.root.getShaderInput('filtered_env_map').getTexture() == texture
    for node in (scene.vehicle, *scene.wheels):
        assert node.getShaderInput('filtered_env_map').getTexture() == texture
    # 窗口关闭后仍复用主渲染器，实验环境不能写到共享render上。
    assert app.engine.render.getShaderInput('filtered_env_map').getTexture() != texture
    original = scene.vehicle.getPos()
    try:
        for distance in (0, .001, .02):
            scene.vehicle.setPos(original+Vec3(distance, 0, 0))
            scene.frame_vehicle()
            light = scene.light
            position = light.getQuat().conjugate().xform(light.getPos())
            lens = light.node().getLens()
            size = light.node().getShadowBufferSize()
            for axis, step in ((0, lens.getFilmSize().x/size.x), (2, lens.getFilmSize().y/size.y)):
                assert abs(position[axis]/step-round(position[axis]/step)) < .002
    finally:
        scene.vehicle.setPos(original)
        scene.frame_vehicle()


def test_shortcuts_use_actual_mouse_focus_and_ignore_hidden_entries(workbench):
    app = workbench
    app.blur_entries()
    entry = app.entries["speed"]
    # 鼠标点击只更新PGEntry，不回写DirectEntry的focus选项。
    entry.guiItem.setFocus(True)
    assert entry["focus"] == 0 and entry.guiItem.getFocus()
    calls = []
    app.hotkey(lambda: calls.append("step"))
    assert calls == []
    entry.hide()
    app.hotkey(lambda: calls.append("step"))
    assert calls == ["step"]
    entry.show()
    app.blur_entries()


def test_closing_advanced_releases_real_focus_and_tab_skips_hidden_fields(workbench):
    app = workbench
    app.toggle_advanced()
    app.entries["duration"].guiItem.setFocus(True)
    app.cycle_entry(1)
    assert app.entries["cg"].guiItem.getFocus()
    app.toggle_advanced()
    assert not any(entry.guiItem.getFocus() for entry in app.entries.values())
    app.cycle_entry(-1)
    assert app.entries["mu"].guiItem.getFocus()
    app.blur_entries()


def test_modal_blocks_shortcuts_and_closes_other_input_panel(workbench):
    app = workbench
    app.manual_panel.show()
    app.manual_entries["gear"].guiItem.setFocus(True)
    app.toggle_advanced()
    assert app.manual_panel.isHidden()
    assert not app.manual_entries["gear"].guiItem.getFocus()
    calls = []
    app.hotkey(lambda: calls.append("pause"))
    assert calls == []
    app.escape()
    assert app.advanced_panel.isHidden()
    app.hotkey(lambda: calls.append("pause"))
    assert calls == ["pause"]


def test_engineering_configuration_status_changes_with_vehicle(workbench):
    from pathlib import Path

    app = workbench
    path = Path(__file__).resolve().parents[1]/"tests/data/fixtures/SIM-UNSPRUNG-01/production/engineering-preview.json"
    app.import_engineering(path)
    assert app.engineered_config.unsprung_enabled
    assert app.configuration_note.getText() == "工程模型 · 独立轮心"
    config = app.engineered_config
    app.vehicle_menu.set(app.vehicle_menu.selectedIndex)
    assert app.engineered_config is config
    app.vehicle_menu.set(3)
    assert app.engineered_config is None and app.parameter_metadata is None
    assert app.configuration_note.getText() == "车型默认 · 独立轮心"
    assert "已解除" in app.notice.getText()


@pytest.mark.parametrize("maneuver", ("ride_bump", "ride_braking"))
def test_ride_maneuvers_work_on_fast_cpp_and_block_on_reference_without_wheel_model(workbench, maneuver):
    app = workbench
    # 默认 C++20 后端对全部车型原生启用独立轮心，不再锁死凸起试验
    app.set_options(LabOptions(maneuver=maneuver, speed_kph=18, duration=.05, onset=.025))
    assert app.start_button.guiItem.getActive()
    app.start_experiment()
    assert app.run_state is not None and app.run_state.backend == "fast_cpp"
    app.run_state.step()
    app.run_state.close()
    app.run_state = None

    # 切到参照后端且无独立轮心时仍应拦截并保留既有结果
    app.set_options(LabOptions(speed_kph=10, duration=1/120))
    app.start_experiment()
    app.toggle_pause()
    app.single_step()
    app.present_summary(app.run_state.summary())
    app.pin_baseline()
    baseline = app.baseline
    run = app.run_state
    value = app.metric.getText()
    assert app.candidate_value.getText() != "—"
    app.solver_backend = "reference"
    try:
        app.set_options(LabOptions(maneuver=maneuver, speed_kph=18, duration=.1, onset=.025))
        assert not app.start_button.guiItem.getActive()
        app.start_experiment()
        assert app.run_state is run and not run.closed
        assert app.baseline is baseline
        assert app.metric.getText() == app.candidate_value.getText() == value
        assert "记录 → 导入车辆模型" in app.notice.getText()
    finally:
        delattr(app, "solver_backend")
        app.refresh_configuration_note()
    app.clear_baseline()
    assert app.baseline_value.getText() == "—"
    assert "已清除对照 A" in app.notice.getText()


def test_focusing_entry_highlights_it_and_blur_restores_color(workbench):
    app = workbench
    entry = app.entries["duration"]
    color = entry["frameColor"]
    entry.guiItem.setFocus(True)
    app.engine.taskMgr.step()
    assert entry["frameColor"] != color
    app.blur_entries()
    app.engine.taskMgr.step()
    assert entry["frameColor"] == color


def test_numeric_focus_closes_window_ime_but_does_not_call_graphics_buffer_api(monkeypatch):
    import lab_application

    calls = []
    class NumericWindow:
        def closeIme(self):
            calls.append("close-ime")

    monkeypatch.setattr(lab_application, "GraphicsWindow", NumericWindow)
    entry = {"frameColor": (1, 1, 1, 1), "state": "normal"}
    fake = SimpleNamespace(engine=SimpleNamespace(win=NumericWindow()), focused_parameter=None)
    VehicleLab.focus_parameter(fake, "duration", entry)
    assert calls == ["close-ime"] and fake.focused_parameter == "duration"
    fake.engine.win = object()
    VehicleLab.focus_parameter(fake, "manual.gear", entry)
    assert calls == ["close-ime"] and fake.focused_parameter == "manual.gear"


def test_menu_open_cancel_and_every_maneuver_release_old_focus(workbench):
    from lab_experiment import MANEUVERS

    app = workbench
    app.advanced_panel.show()
    for mode, label in MANEUVERS.items():
        entry = app.entries["duration"]
        entry.guiItem.setFocus(True)
        app.maneuver_menu.showPopupMenu()
        assert not entry.guiItem.getFocus()
        app.maneuver_menu.hidePopupMenu()
        entry.guiItem.setFocus(True)
        app.maneuver_menu.set(label)
        assert not entry.guiItem.getFocus()
        options = app.default_options(mode)
        assert float(entry.get()) == options.duration
        assert float(app.entries["speed"].get()) == options.speed_kph
        assert float(app.entries["onset"].get()) == options.onset
    app.advanced_panel.hide()


def test_clicking_already_focused_entry_prepares_window_again(monkeypatch, workbench):
    app = workbench
    calls = []
    monkeypatch.setattr(app, "focus_parameter", lambda key, entry: calls.append(key))
    app.entries["speed"].guiItem.setFocus(True)
    app.click_parameter("speed", app.entries["speed"])
    app.click_parameter("speed", app.entries["speed"])
    assert calls == ["speed", "speed"]
    app.blur_entries()


def test_reset_restores_all_fields_for_current_maneuver_and_preserves_engineering_and_results(workbench):
    from pathlib import Path

    from lab_records import LabRecord

    app = workbench
    app.set_options(LabOptions(speed_kph=10, duration=1/120))
    app.start_experiment()
    app.single_step()
    app.record = LabRecord.from_run(app.run_state)
    app.pin_baseline()
    assert app.record.samples and app.baseline.samples and app.run_state is not None
    app.import_engineering(Path(__file__).resolve().parents[1]/
        "tests/data/fixtures/SIM-UNSPRUNG-01/production/engineering-preview.json")
    app.maneuver_menu.set("单侧凸起 / 制动")
    config, metadata = app.engineered_config, app.parameter_metadata
    run, record, baseline = app.run_state, app.record, app.baseline
    for entry in (*app.entries.values(), *app.manual_entries.values()):
        entry.enterText("invalid")
    app.entries["duration"].guiItem.setFocus(True)
    app.reset_parameters()
    assert app.read_options() == app.default_options("ride_braking")
    assert app.entries["cg"].get() == app.entries["tire_load"].get() == ""
    assert {key: entry.get() for key, entry in app.manual_entries.items()} == {
        "throttle": "0", "brake": "0", "gear": "1", "clutch": "100"}
    assert app.engineered_config is config and app.parameter_metadata is metadata
    assert app.run_state is run and app.record is record and app.baseline is baseline
    assert not any(entry.guiItem.getFocus() for entry in app.entries.values())
    assert "重新开始" in app.notice.getText()
    app.engineered_config = app.engineered_vehicle_id = app.parameter_metadata = None
    app.refresh_configuration_note()
    app.clear_baseline()


def test_invalid_text_opens_chinese_banner_and_focuses_exact_field(workbench):
    app = workbench
    app.set_options(LabOptions())
    app.entries["duration"].enterText("22wd")
    app.start_experiment()
    assert not app.notice.root.isHidden() and not app.advanced_panel.isHidden()
    assert app.entries["duration"].guiItem.getFocus()
    assert app.entries["duration"].get() == "22wd"
    assert "时长须填写数字" in app.notice.getText()
    assert "could not" not in app.notice.getText()
    app.set_options(LabOptions())
    app.notice.dismiss()
    app.advanced_panel.hide()
    app.blur_entries()


def test_bad_manual_input_does_not_close_or_replace_existing_world(workbench):
    app = workbench
    app.set_options(LabOptions(speed_kph=10, duration=.1))
    app.start_experiment()
    app.toggle_pause()
    original = app.run_state
    app.set_options(LabOptions(maneuver="manual", duration=.1))
    app.manual_entries["throttle"].enterText("bad")
    app.start_experiment()
    assert app.run_state is original and not original.closed
    assert "油门" in app.notice.getText() and not app.manual_panel.isHidden()
    app.manual_entries["throttle"].enterText("0")
    original.close()
    app.run_state = None
    app.manual_panel.hide()
    app.notice.dismiss()


def test_single_candidate_is_b_and_loaded_replay_pauses_and_steps_without_physics(workbench, tmp_path):
    from lab_records import LabRecord, export_record

    app = workbench
    app.set_options(LabOptions(speed_kph=10, duration=.025))
    app.start_experiment()
    app.toggle_pause()
    for _ in range(3):
        app.single_step()
    app.refresh_plots()
    assert app.plots[0].labels == ["B"]
    assert " B " in app.plots[0].readout.getText()
    app.record = LabRecord.from_run(app.run_state)
    app.run_state.close()
    app.run_state = None
    export_record(app.record, tmp_path/"loaded")
    app.import_record(tmp_path/"loaded")
    assert "已保存试验模型" in app.model_note.getText()
    assert "已载入保存的试验" in app.notice.getText()
    app.show_sample(0)
    app.toggle_playback()
    assert app.playing
    app.toggle_pause()
    assert not app.playing
    app.single_step()
    assert app.run_state is None and app.view_index == 1
    assert app.playhead == app.record.samples[1]["time"]


@pytest.mark.parametrize("document", ([], {"schema": "vehicle-engineering-v1", "parameters": []}))
def test_malformed_engineering_files_keep_current_config_and_show_chinese(workbench, tmp_path, document):
    import json

    app = workbench
    config = app.engineered_config
    path = tmp_path/"wrong.json"
    path.write_text(json.dumps(document), encoding="utf-8")
    app.import_engineering(path)
    assert app.engineered_config is config
    assert not app.notice.root.isHidden()
    assert "工程配置载入失败" in app.notice.getText()
    app.notice.dismiss()


def test_long_parameter_help_is_scrollable_and_preview_camera_works(workbench):
    app = workbench
    app.parameter_help.show("suspension_installation_curves")
    lower = app.parameter_help.notes.getTightBounds(app.parameter_help.content)[0].z
    assert app.parameter_help.content_scroll["canvasSize"][2] < lower
    app.scroll_parameter_help(1)
    assert app.parameter_help.content_scroll.verticalScroll["value"] > 0
    app.parameter_help.hide()
    app.run_state = None
    app.record = None
    previous = app.engine.camera.getPos()
    app.cycle_camera()
    assert app.engine.camera.getPos() != previous


@pytest.mark.parametrize("mode,extra", (
    ("braking", set()), ("split_braking", {"right_mu"}),
    ("step_steer", {"steer", "onset"}), ("circle", {"steer", "onset"}),
    ("sine_steer", {"steer", "onset", "sine_freq"}), ("constant_radius", {"radius"}),
    ("double_lane_change", set()),
    ("steady_cornering_braking", {"radius", "brake_demand"}),
    ("manual", {"steer", "manual.throttle", "manual.brake", "manual.gear", "manual.clutch"}),
    ("ride_bump", {"bump_height", "bump_length", "bump_distance"}),
    ("ride_braking", {"bump_height", "bump_length", "bump_distance", "onset"}),
))
def test_maneuver_only_enables_consumed_fields_and_ignores_inactive_invalid_text(workbench, mode, extra):
    from lab_experiment import MANEUVERS
    from lab_inputs import COMMON_FIELDS

    app = workbench
    app.set_options(LabOptions())
    app.maneuver_menu.set(MANEUVERS[mode])
    expected = COMMON_FIELDS | extra
    for key, entry in (*app.entries.items(), *(("manual."+key, entry)
                        for key, entry in app.manual_entries.items())):
        assert entry.guiItem.getActive() == (key in expected)
        if key not in expected:
            entry.enterText("22wd")
    assert app.read_options() == app.default_options(mode)
    assert ("目标车速" in app.field_labels["speed"].getText()) == (mode in (
        "constant_radius", "double_lane_change"))
    app.set_options(LabOptions())


def test_inactive_field_rejects_focus_and_tab_but_switching_back_restores_editing(workbench):
    app = workbench
    app.set_options(LabOptions(maneuver="step_steer"))
    app.advanced_panel.show()
    app.entries["steer"].guiItem.setFocus(True)
    app.maneuver_menu.set("直线制动")
    app.engine.taskMgr.step()
    assert not app.entries["steer"].guiItem.getFocus()
    app.focus_parameter("steer", app.entries["steer"])
    assert not app.entries["steer"].guiItem.getFocus()
    seen = set()
    for _ in range(10):
        app.cycle_entry(1)
        seen.update(key for key, entry in app.entries.items() if entry.guiItem.getFocus())
    assert seen == {"speed", "mu", "duration", "cg", "tire_load"}
    app.maneuver_menu.set("阶跃转向")
    app.entries["steer"]["focus"] = 1
    assert app.entries["steer"].guiItem.getFocus()
    app.blur_entries()
    app.advanced_panel.hide()


def test_active_onset_must_precede_end_but_unused_onset_does_not_block_start(workbench):
    from lab_inputs import LabInputError

    app = workbench
    app.set_options(LabOptions(maneuver="step_steer", duration=.5, onset=.5))
    with pytest.raises(LabInputError, match="输入起始须小于"):
        app.read_options()
    app.maneuver_menu.set("直线制动")
    app.entries["onset"].enterText("bad")
    assert app.read_options().maneuver == "braking"
    app.set_options(LabOptions())


def test_manual_initial_inputs_can_be_confirmed_before_creating_world(workbench):
    app = workbench
    if app.run_state is not None:
        app.run_state.close()
    app.run_state = None
    record, baseline = app.record, app.baseline
    app.set_options(LabOptions(maneuver="manual", speed_kph=10, duration=.025))
    assert not app.manual_button.isHidden()
    app.show_manual()
    assert not app.manual_panel.isHidden()
    app.manual_entries["throttle"].enterText("25")
    app.manual_entries["brake"].enterText("0")
    app.manual_entries["gear"].enterText("1")
    app.manual_entries["clutch"].enterText("100")
    app.apply_manual()
    assert app.run_state is None and app.record is record and app.baseline is baseline
    assert "初始执行器输入已确认" in app.notice.getText()
    app.start_experiment()
    assert app.run_state.manual_command.throttle == .25
    assert app.run_state.manual_command.gear == 1
    app.run_state.close()
    app.run_state = None
    app.manual_entries["throttle"].enterText("0")
    app.manual_panel.hide()
    app.set_options(LabOptions())


def test_no_finite_drivetrain_does_not_parse_gear_or_clutch_and_requests_forward(workbench):
    from lab_inputs import active_fields

    app = workbench
    app.manual_entries["gear"].enterText("unused")
    app.manual_entries["clutch"].enterText("unused")
    command = app.read_manual_command(SimpleNamespace(finite_drivetrain=False, steering_degrees=90.))
    assert command.gear is command.clutch is None and command.direction == 1
    assert "manual.gear" not in active_fields("manual", finite_drivetrain=False)
    app.reset_parameters()


def test_ab_only_subtracts_matching_maneuver_and_distance_definition(workbench):
    app = workbench
    summary = {"stopping_distance_m": 10., "distance_m": 10., "simulation_seconds": 1.,
               "compute_seconds": .1, "options": {"maneuver": "braking"}}
    baseline = app.baseline
    app.baseline = SimpleNamespace(metadata={"summary": summary})
    app.present_summary({**summary, "stopping_distance_m": 12.})
    assert "+2.00" in app.result.getText()
    app.present_summary({**summary, "stopping_distance_m": None})
    assert "仅并列展示" in app.result.getText()
    app.present_summary({**summary, "options": {"maneuver": "split_braking"}})
    assert "仅并列展示" in app.result.getText()
    app.baseline = baseline


def test_coordinated_abs_dyc_control_updates_main_indicator_and_ab_labels(workbench):
    from direct.gui import DirectGuiGlobals as DGG

    app = workbench
    assert app.controller_version_menu["state"] == DGG.DISABLED
    app.set_options(LabOptions(controller_mode="coord_abs_dyc", controller_version="v3.0",
                               abs_enabled=False, esc_enabled=False))
    assert app.abs_menu["text"] == "ABS 由协调控制"
    assert app.controller_version_menu["state"] == DGG.NORMAL
    assert app.read_options().controller_version == "v3.0"
    assert app.advanced_button["text"] == "高级/DYC ›"
    summary_a = {"stopping_distance_m": 38.3, "distance_m": 38.3, "simulation_seconds": 6.5,
                 "compute_seconds": 3.5, "options": {"maneuver": "cornering_braking",
                 "controller_mode": "native", "abs_enabled": True, "esc_enabled": True}}
    summary_b = {**summary_a, "stopping_distance_m": 32.7, "options": {
                 "maneuver": "cornering_braking", "controller_mode": "coord_abs_dyc",
                 "controller_version": "v4.0", "abs_enabled": False, "esc_enabled": False}}
    baseline = app.baseline
    app.baseline = SimpleNamespace(metadata={"summary": summary_a})
    app.present_summary(summary_b)
    assert app.baseline_label.getText() == "A · ABS+ESC"
    assert app.candidate_label.getText() == "B · ABS–DYC"
    assert "\n" not in app.timing.getText()
    summary_v3 = {**summary_b, "options": {**summary_b["options"], "controller_version": "v3.0"}}
    app.present_summary(summary_v3)
    assert app.candidate_label.getText() == "B · ABS–DYC v3"
    app.baseline = baseline
    app.set_options(LabOptions())
    assert app.controller_version_menu["state"] == DGG.DISABLED
    assert app.advanced_button["text"] == "高级参数 ›"


def test_vehicle_menu_covers_every_design_vehicle(workbench):
    from vehicle_designs import DESIGN_VEHICLES

    app = workbench
    assert len(app.vehicle_menu["items"]) == len(DESIGN_VEHICLES)
    app.set_options(LabOptions(vehicle_id=DESIGN_VEHICLES[-1].id))
    assert app.vehicle_menu.selectedIndex == len(DESIGN_VEHICLES) - 1
    app.set_options(LabOptions())


def test_stage3_ui_play_speed_tire_observer_cones_and_standard_panel(workbench):
    from lab_records import LabRecord
    from parameter_help import explanation

    app = workbench
    assert app.play_speed == 1.0
    app.cycle_play_speed()
    assert app.play_speed == 2.0 and app.play_speed_button["text"] == "2×"
    app.cycle_play_speed()
    assert app.play_speed == 0.25 and app.play_speed_button["text"] == "0.25×"
    app.set_play_speed("1×")
    assert app.play_speed == 1.0 and app.play_speed_button["text"] == "1×"

    # 轮胎模型与分轮附着观测器选择读写往返
    app.set_options(LabOptions(
        maneuver="iso_3888_2", speed_kph=60.0, friction=0.9, duration=0.2,
        feedback_source="observer", tire_model="pacejka52",
    ))
    opts = app.read_options()
    assert opts.feedback_source == "observer"
    assert opts.tire_model == "pacejka52"

    # 3D 视窗自动构建 ISO 3888-2 锥桶走廊节点与 A/B 双轨迹叠加
    app.start_experiment()
    while not app.run_state.done:
        app.run_state.step()
    app.record = LabRecord.from_run(app.run_state)
    cone_nodes = app.scene.surface_node.findAllMatches("**/cone-*")
    assert cone_nodes.getNumPaths() >= 20
    app.pin_baseline()
    app.refresh_plots()
    assert not app.scene.baseline_path_node.isEmpty()

    # 新曲线组与工程指标第 5 组“标准工况 / 动力性”自动选中及 F1 帮助说明
    for group_name in ("动力传动", "四轮制动压力", "横摆 / 侧向响应"):
        app.set_plot_group(group_name)
    app.show_engineering()
    assert app.engineering_panel.group_menu.get() == "标准工况 / 动力性"
    assert explanation("metric.std.moose_hit_count").title == "碰桩总数"
    assert explanation("tire_model").title == "轮胎联合滑移模型"
    app.engineering_panel.hide()
    app.clear_baseline()
    app.run_state.close()
    app.run_state = None
    app.record = None
    app.set_options(LabOptions())


def test_lab_close_alias_and_offscreen_attribute(workbench):
    calls = []
    fake = SimpleNamespace(close_game=lambda: calls.append("closed"))
    VehicleLab.close(fake)
    assert calls == ["closed"]
    assert workbench.offscreen is True


def test_escape_closes_open_popup_menu_without_exiting_or_closing_modal(workbench, monkeypatch):
    app = workbench
    exits = []
    monkeypatch.setattr(app, "userExit", lambda: exits.append("exit"))
    app.maneuver_menu.showPopupMenu()
    assert app.maneuver_menu.is_popup_open()
    app.escape()
    assert not app.maneuver_menu.is_popup_open()
    assert exits == []

    app.toggle_advanced()
    assert not app.advanced_panel.isHidden()
    app.feedback_menu.showPopupMenu()
    assert app.feedback_menu.is_popup_open()
    app.escape()
    assert not app.feedback_menu.is_popup_open()
    assert not app.advanced_panel.isHidden()
    app.escape()
    assert app.advanced_panel.isHidden()
    assert exits == []


def test_disabled_option_menu_cannot_open_popup_and_hide_clears_highlight(workbench):
    app = workbench
    app.set_options(LabOptions(controller_mode="coord_abs_dyc"))
    app.abs_menu.showPopupMenu()
    assert not app.abs_menu.is_popup_open()
    app.set_options(LabOptions())

    app.esc_menu.showPopupMenu()
    item = app.esc_menu.component("item1")
    normal_color = item["frameColor"]
    app.esc_menu._highlightItem(item, 1)
    assert app.esc_menu.highlightedIndex == 1
    app.esc_menu.hidePopupMenu()
    assert app.esc_menu.highlightedIndex is None
    assert item["frameColor"] == normal_color


def test_schemes_refresh_does_not_leak_destroyed_option_menus(workbench):
    app = workbench
    app.schemes.show()
    app.schemes.refresh()
    app.schemes.refresh()
    assert app.close_option_menus() is False
    assert all(not menu.isEmpty() for menu in app._option_menus)
    app.schemes.hide()


def test_f1_help_covers_tire_model_and_all_standard_maneuver_metrics(workbench):
    app = workbench
    app.set_options(LabOptions(
        maneuver="full_throttle_accel", speed_kph=0, duration=0.1,
        controller_mode="coord_abs_dyc", tire_model="pacejka52",
    ))
    app.start_experiment()
    while not app.run_state.done:
        app.run_state.step()

    app.parameter_help.show("tire_model")
    assert "Pacejka 5.2" in app.parameter_help.details.getText()
    app.parameter_help.show("abs")
    assert "ABS 由协调控制" in app.parameter_help.details.getText()
    app.parameter_help.show("metric.std.accel_0_60")
    assert "0–60 km/h" in app.parameter_help.title.getText()
    # 跨工况指标查询不应抛出 StopIteration
    app.parameter_help.show("metric.std.moose_hit_count")
    assert "碰桩总数" in app.parameter_help.title.getText()
    app.parameter_help.hide()
    app.run_state.close()
    app.run_state = None
    app.record = None
    app.set_options(LabOptions())


def test_single_step_and_transport_buttons_work_after_run_done(workbench):
    app = workbench
    app.set_options(LabOptions(maneuver="braking", speed_kph=20, duration=0.05))
    app.start_experiment()
    while not app.run_state.done:
        app.run_state.step()
    app.show_sample(0)
    app.single_step()
    assert app.view_index == 1
    assert app.playhead == app.run_state.samples[1]["time"]

    app.show_sample(len(app.run_state.samples) - 1)
    app.toggle_playback()
    assert app.playing and app.view_index == 0 and app.playback_button["text"] == "停放"
    app.toggle_pause()
    assert not app.playing and app.playback_button["text"] == "回放"
    app.run_state.close()
    app.run_state = None
    app.record = None


@pytest.mark.parametrize(("maneuver", "speed", "duration", "onset", "status"), [
    ("iso_3888_2", 15., .3, .1, "走廊未完成"),
    ("fishhook", 60., .6, .5, "鱼钩试验未完成"),
])
def test_incomplete_maneuver_retains_its_own_status(workbench, maneuver, speed, duration, onset, status):
    from lab_metrics import standard_maneuver_analysis

    app = workbench
    app.set_options(LabOptions(maneuver=maneuver, speed_kph=speed, duration=duration, onset=onset))
    app.start_experiment()
    run = app.run_state
    while not run.done:
        run.step()
    app.update(SimpleNamespace(cont=None))
    assert app.status.getText() == status
    if maneuver == "fishhook":
        result = standard_maneuver_analysis(run.samples, run.snapshots, app.record.metadata["summary"]["options"],
                                           run.reason, run.config)
        assert result["verdict"] == "INCOMPLETE"
        assert next(item for item in result["metrics"] if item["key"] == "std.fishhook_wheel_lift")["value"] is None


def test_record_missing_distance_keeps_current_trial(workbench, tmp_path):
    import json

    from lab_records import export_record

    app = workbench
    app.set_options(LabOptions(speed_kph=20., duration=.05))
    app.start_experiment()
    run = app.run_state
    while not run.done:
        run.step()
    app.update(SimpleNamespace(cont=None))
    previous = app.record
    folder = tmp_path / "damaged-record"
    export_record(previous, folder)
    path = folder / "experiment.json"
    document = json.loads(path.read_text(encoding="utf-8"))
    del document["summary"]["distance_m"]
    path.write_text(json.dumps(document), encoding="utf-8")

    assert app.import_record(folder) is False
    assert app.run_state is run and not run.closed
    assert app.record is previous
    assert not app.notice.root.isHidden()


def test_ue5_live_telemetry_import_and_steady_cornering_status_labels(workbench, tmp_path):
    from lab_records import export_record
    from ue5_telemetry import UE5TelemetryRecorder
    from vehicle_designs import vehicle_design

    app = workbench
    app.set_options(LabOptions(maneuver="braking", speed_kph=30, duration=0.05))
    app.start_experiment()
    while not app.run_state.done:
        app.run_state.step()
    design = vehicle_design("reference-rwd")
    rec = UE5TelemetryRecorder(
        vehicle_design_id=design.id,
        vehicle_name=design.name,
        vehicle_config=design.config,
        map_id="coast-club",
        run_mode="free_drive",
    )
    for snap in app.run_state.snapshots[:4]:
        rec.append(snap, None)
    live_dir = tmp_path / "ue5-live"
    export_record(rec.build_record(), live_dir)
    assert app.import_record(live_dir) is True
    assert app.status.getText() == "实驾复盘"

    # 稳态定圆弯道制动预检不可行时 update 不应因缺少状态文案而 KeyError
    app.set_options(LabOptions(maneuver="steady_cornering_braking", speed_kph=90, radius_m=40, friction=0.3, duration=2.0))
    app.start_experiment()
    assert app.run_state.done and app.run_state.reason == "infeasible_precheck"
    app.update(SimpleNamespace(cont=None))
    assert app.status.getText() == "预检不可行"
    app.run_state.close()
    app.run_state = None
    app.record = None
    app.set_options(LabOptions())


def test_lab_plot_dual_channel_titles_readout_and_nan_safety(workbench):
    app = workbench
    sample_row = {
        "time": 0.0,
        "fx_fl": 100.0, "fy_fl": -50.0,
        "omega_fl": 42.0, "omega_rl": 40.0,
        "speed": float("nan"), "est_speed": 10.0,
    }
    rec = SimpleNamespace(samples=(sample_row, {**sample_row, "time": 1 / 120}))
    app.plots[0].keys = ("fx_fl", "fy_fl")
    app.plots[0].update((None, rec))
    assert "前轮" not in app.plots[0].title.getText()
    assert "/" in app.plots[0].title.getText()
    app.plots[0].seek(0.0)
    assert "100 / -50" in app.plots[0].readout.getText()

    app.plots[1].keys = ("speed", "est_speed")
    app.plots[1].update((None, rec))
    app.plots[1].seek(0.0)
    assert "— / 10" in app.plots[1].readout.getText()
    app.set_plot_group("制动响应")


def test_sync_ue5_vehicle_live_reloads_chassis_and_design_loop_saves_cleanly(workbench, tmp_path):
    from vehicle_designs import vehicle_design
    from vehicle_workspace import WorkspaceVehicle

    app = workbench
    # 无试验状态下切车应同步刷新车型提示
    app.record = None
    app.run_state = None
    app.vehicle_menu.set(4)
    assert "GR86" in app.model_note.getText()

    # 写入带有协调 ABS-DYC v3.0 + EKF 反馈的 UE5 座驾并从试验台热同步
    ws_path = tmp_path / "ws-vehicle.json"
    gr86 = vehicle_design("gr86-2022-premium-6mt")
    saved = WorkspaceVehicle(
        gr86.id, gr86.config,
        controller_profile={"mode": "coord_abs_dyc", "version": "v3.0", "feedback": "sensor_ekf"},
    )
    saved.save(ws_path)
    app.workspace_path = ws_path
    app.sync_ue5_vehicle()
    opts = app.read_options()
    assert opts.vehicle_id == gr86.id
    assert opts.controller_mode == "coord_abs_dyc"
    assert opts.controller_version == "v3.0"
    assert opts.feedback_source == "sensor_ekf"

    # F1 参数说明覆盖新增的 controller_version 与 brake_demand
    app.parameter_help.show("controller_version")
    assert "v3.0" in app.parameter_help.details.getText()
    app.parameter_help.show("brake_demand")
    assert "制动需求比例" in app.parameter_help.title.getText()
    app.parameter_help.hide()

    # 11 款车型中的默认游戏车 Subaru BRZ (angular_damping=0.2) 在默认 C++20 后端下可直接运行制动与凸起试验
    for maneuver in ("braking", "ride_bump"):
        app.set_options(LabOptions(vehicle_id="game-tuned", maneuver=maneuver, speed_kph=30, duration=0.05))
        app.start_experiment()
        assert app.run_state is not None and app.run_state.backend == "fast_cpp"
        app.run_state.step()
        app.run_state.close()
        app.run_state = None

    # DesignLoopPanel.drive() 离屏模式下直接保存工程车与底盘控制而不触发退窗
    app.set_options(LabOptions(
        maneuver="braking", speed_kph=20, duration=0.05,
        controller_mode="coord_abs_dyc", controller_version="v3.0", feedback_source="observer",
    ))
    app.start_experiment()
    while not app.run_state.done:
        app.run_state.step()
    app.design_loop.show()
    assert "ABS–DYC v3.0" in app.design_loop.info.getText()
    app.design_loop.drive()
    reloaded = WorkspaceVehicle.load(ws_path)
    assert reloaded is not None
    assert reloaded.controller_profile == {"mode": "coord_abs_dyc", "version": "v3.0", "feedback": "observer"}
    app.design_loop.hide()
    app.run_state.close()
    app.run_state = None
    app.record = None
    app.set_options(LabOptions())


def test_tall_option_menu_opens_beside_trigger_and_does_not_close_on_opening_release(workbench):
    from direct.gui import DirectGuiGlobals as DGG

    app = workbench
    screen = app.engine.render2d
    for menu in (app.maneuver_menu, app.plot_menu):
        btn_pos = menu.getPos(screen)
        btn_scale = menu.getScale(screen)
        b = menu["frameSize"]
        assert menu.maxWidth == pytest.approx(b[1] - b[0])
        assert menu.maxHeight == pytest.approx(b[3] - b[2])
        assert menu.component("item0")["frameSize"] == b
        btn_x0, btn_x1 = btn_pos.x + b[0] * btn_scale.x, btn_pos.x + b[1] * btn_scale.x
        btn_z0, btn_z1 = btn_pos.z + b[2] * btn_scale.z, btn_pos.z + b[3] * btn_scale.z

        initial = menu.get()
        menu.showPopupMenu()
        assert menu.is_popup_open()
        popup = menu.popupMenu
        p_pos = popup.getPos(screen)
        p_scale = popup.getScale(screen)
        pb = popup["frameSize"]
        p_x0, p_x1 = p_pos.x + pb[0] * p_scale.x, p_pos.x + pb[1] * p_scale.x
        p_z0, p_z1 = p_pos.z + pb[2] * p_scale.z, p_pos.z + pb[3] * p_scale.z
        assert -1.0 <= p_x0 < p_x1 <= 1.0
        assert -1.0 <= p_z0 < p_z1 <= 1.0
        overlaps = not (p_x1 < btn_x0 or p_x0 > btn_x1 or p_z1 < btn_z0 or p_z0 > btn_z1)
        assert not overlaps

        # 模拟打开点击在松开瞬间触发悬停与 B1RELEASE：弹窗不得被立即关闭或误选
        item = menu.component("item5")
        menu._highlightItem(item, 5)
        menu.selectHighlightedIndex()
        app.engine.messenger.send(DGG.B1RELEASE + item.guiId, [None])
        assert menu.is_popup_open()
        assert menu.get() == initial

        # 真正点击条目（按下+松开同一项）后选中并收起
        menu._select_item(1)
        assert not menu.is_popup_open()
        assert menu.selectedIndex == 1
    for menu in (app.vehicle_menu, app.esc_menu):
        b = menu["frameSize"]
        assert menu.maxWidth == pytest.approx(b[1] - b[0])
        assert menu.maxHeight == pytest.approx(b[3] - b[2])
        assert menu.component("item0")["frameSize"] == b
    app.set_options(LabOptions())


def test_post_experiment_idle_and_same_size_window_event_avoid_spurious_redraws(workbench, monkeypatch):
    app = workbench
    app.set_options(LabOptions(maneuver="braking", speed_kph=40, duration=0.1))
    app.start_experiment()
    while not app.run_state.done:
        app.run_state.step()
    app.update(SimpleNamespace(cont=None))

    summary_calls = 0
    plot_calls = 0
    orig_summary = app.present_summary
    orig_plots = app.refresh_plots
    monkeypatch.setattr(app, "present_summary", lambda s: (orig_summary(s), summary_calls.__add__(0)))

    def count_summary(summary):
        nonlocal summary_calls
        summary_calls += 1
        return orig_summary(summary)

    def count_plots():
        nonlocal plot_calls
        plot_calls += 1
        return orig_plots()

    monkeypatch.setattr(app, "present_summary", count_summary)
    monkeypatch.setattr(app, "refresh_plots", count_plots)
    app.last_plot = 0.0
    for _ in range(10):
        app.update(SimpleNamespace(cont=None))
    assert summary_calls == 0
    assert plot_calls == 0

    # 同尺寸 window-event（例如 closeIme / 窗口聚焦切换）不应触发 FBO 重建
    fm = app.pipeline._filtermgr
    buf_sizes = [(b.getXSize(), b.getYSize()) for b in fm.buffers]
    fm.windowEvent(app.engine.win)
    assert [(b.getXSize(), b.getYSize()) for b in fm.buffers] == buf_sizes

    app.run_state.close()
    app.run_state = None
    app.record = None
    app.set_options(LabOptions())


def test_braking_defaults_to_stop_cap_and_allows_blank_duration(workbench):
    app = workbench
    for mode in ("braking", "split_braking", "cornering_braking", "step_steer_braking", "mu_jump_cornering_braking"):
        opts = app.default_options(mode)
        assert opts.duration == 30.0
    app.maneuver_menu.set("定圆弯道制动")
    assert app.field_labels["duration"].getText() == "停稳上限 s"
    assert float(app.entries["duration"].get()) == 30.0
    # 制动工况停稳上限留空表示不设短时长，自动持续到车速归零（60 s 防超时保护）
    app.entries["duration"].enterText("")
    assert app.read_options().duration == 60.0
    # 点击参数标签也能聚焦到对应可用输入框，禁用项标签不夺取焦点
    app.advanced_panel.show()
    app.blur_entries()
    app.click_label("radius")
    assert app.entries["radius"].guiItem.getFocus()
    app.click_label("steer")
    assert not app.entries["steer"].guiItem.getFocus()
    app.advanced_panel.hide()
    # 非制动工况恢复常规“时长 s”标签
    app.maneuver_menu.set("阶跃转向")
    assert app.field_labels["duration"].getText() == "时长 s"
    app.set_options(LabOptions())
