"""真实方案控件：多方案保存、比较、恢复、UE5 同步与坏记录保留。"""

from dataclasses import replace

import pytest
from direct.gui import DirectGuiGlobals as DGG

from driving_systems.profile import VehicleDrivingSystemProfile
from lab_application import VehicleLab
from lab_experiment import LabOptions
from vehicle_designs import vehicle_design
from vehicle_schemes import compare_schemes, list_schemes
from vehicle_workspace import WorkspaceVehicle


@pytest.fixture
def lab(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "user"))
    app = VehicleLab(
        offscreen=True,
        output=tmp_path / "reports",
        scheme_root=tmp_path / "schemes",
        workspace_path=tmp_path / "current.json",
    )
    app.engine.taskMgr.remove("lab-update")
    yield app
    app.close_game()


def run_braking_trial(app, *, front_brake_share, controller_mode="native"):
    design = vehicle_design("reference-rwd")
    app.engineered_config = replace(design.config, front_brake_share=front_brake_share)
    app.engineered_vehicle_id = design.id
    app.set_options(LabOptions(
        vehicle_id=design.id,
        maneuver="braking",
        speed_kph=60.0,
        duration=1.2,
        friction=0.9,
        controller_mode=controller_mode,
        abs_enabled=controller_mode == "native",
    ))
    app.start_experiment()
    while not app.run_state.done:
        app.run_state.step()
    app.record = app.active_record()
    return app.record


def save(app, name):
    app.schemes.show()
    app.schemes.name_entry.enterText(name)
    app.schemes.save_current()
    return app.schemes.selected(1)


def test_two_real_schemes_compare_load_and_sync_to_ue5_preserving_driving_profile(lab, tmp_path, monkeypatch):
    panel = lab.schemes
    panel.show()
    assert panel.drive_button["state"] == DGG.DISABLED
    run_braking_trial(lab, front_brake_share=0.62)
    a = save(lab, "偏后制动分配")
    panel.hide()
    run_braking_trial(lab, front_brake_share=0.72)
    b = save(lab, "偏前制动分配")
    assert len(panel.schemes) == 2
    assert "B−A" in panel.comparison.getText()
    assert "直线制动" in panel.left_text.getText()
    assert "直线制动" in panel.right_text.getText()
    assert "工坊" not in panel.left_text.getText()
    assert panel.menus[1].component("item0")["text_font"] == lab.font

    comparison = compare_schemes(a, b)
    with monkeypatch.context() as patch:
        patch.setattr("ui.lab_schemes.compare_schemes", lambda _a, _b:
            {**comparison, "comparable": False, "mismatches": ["试验工况/车型/路面"]})
        panel.present()
        assert panel.curves_button["state"] == DGG.DISABLED
        assert panel.load_button["state"] == panel.drive_button["state"] == DGG.NORMAL
        assert all(row[3].getText() == "—" for row in panel.metric_rows)
        assert "条件不同" in panel.comparison.getText()
    panel.present()
    assert panel.curves_button["state"] == DGG.NORMAL
    panel.show_curves()
    assert panel.root.isHidden()
    assert lab.baseline.snapshots == a.records()[1].snapshots
    assert lab.record.snapshots == b.records()[1].snapshots

    # 预置一份带有 L1 智驾配置的 UE5 当前座驾，验证试驾方案二时保留 L1 配置并更新硬件与方案号
    preset = VehicleDrivingSystemProfile(preset_name="ai_cruise", driver_policy_id="ppo_highway_44d_v1")
    WorkspaceVehicle(b.vehicle.design_id, vehicle_design(b.vehicle.design_id).config).with_driving_system(preset).save(
        lab.workspace_path
    )
    panel.show()
    panel.load_right()
    assert lab.engineered_config == b.vehicle.config
    lab.entries["cg"].enterText(".9")
    panel.drive_right()
    current = WorkspaceVehicle.load(lab.workspace_path)
    assert current is not None
    assert current.scheme_id == b.id and current.config == b.vehicle.config
    assert current.driving_profile.driver_policy_id == "ppo_highway_44d_v1"

    panel.schemes = []
    panel.indices = [0, 0]
    panel.refresh()
    assert panel.selected(1).id == b.id
    # 左侧比较记录损坏，不能阻止使用仍完整的右侧方案。
    (a.folder / "trial" / "snapshots.bin").write_bytes(b"bad")
    panel.present()
    assert panel.curves_button["state"] == DGG.DISABLED
    assert panel.load_button["state"] == panel.drive_button["state"] == DGG.NORMAL


def test_missing_record_and_write_failure_preserve_trial_and_other_schemes(lab, tmp_path):
    candidate = run_braking_trial(lab, front_brake_share=0.68)
    item = save(lab, "好方案")
    blocked = tmp_path / "blocked"
    blocked.write_text("file", encoding="utf-8")
    lab.scheme_root = blocked / "schemes"
    lab.schemes.save_current()
    assert lab.active_record().snapshots == candidate.snapshots
    lab.notice.dismiss()
    lab.scheme_root = item.folder.parent
    (item.folder / "trial" / "snapshots.bin").write_bytes(b"bad")
    before = lab.record
    lab.schemes.load_right()
    assert lab.record is before
    lab.schemes.present()
    assert lab.schemes.drive_button["state"] == DGG.DISABLED
    assert "不可用" in lab.schemes.comparison.getText()


def test_more_than_six_schemes_have_stable_paging_popup_and_focus(lab):
    run_braking_trial(lab, front_brake_share=0.65)
    for index in range(8):
        save(lab, f"方案{index}")
    panel = lab.schemes
    assert panel.indices[1] == 7
    count = panel.root.getNumChildren()
    for _ in range(10):
        panel.move(1, 1)
        assert panel.root.getNumChildren() == count
        assert panel.menus[1].component("item0")["text_font"] == lab.font
        panel.menus[1].showPopupMenu()
        panel.menus[1].hidePopupMenu()
    panel.name_entry["focus"] = 1
    lab.escape()
    assert panel.root.isHidden() and not panel.name_entry.guiItem.getFocus()
    assert len(list_schemes(lab.scheme_root)[0]) == 8
