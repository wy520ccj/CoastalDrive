"""L3 底盘控制策略标准化注册表、插件热加载与自动验收部署端到端测试。"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from chassis_registry import (
    chassis_controller_catalog_rows,
    chassis_plugins_dir,
    get_chassis_spec,
    list_chassis_specs,
    refresh_chassis_registry,
)
from driving_systems.arbiter import validate_profile_compatibility
from driving_systems.catalog import StrategyCatalog
from driving_systems.profile import ChassisConfig, VehicleDrivingSystemProfile
from lab_application import VehicleLab, control_mode_label
from vehicle_designs import vehicle_design
from vehicle_state import FIXED_DT, Control
from vehicle_workspace import WorkspaceVehicle

TOOLS_CHASSIS_DIR = Path(__file__).resolve().parents[1] / "tools" / "chassis"
if str(TOOLS_CHASSIS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_CHASSIS_DIR))

import verify_and_deploy_chassis as cli


def test_broken_plugin_is_isolated_and_rejected_by_arbiter(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    pdir = chassis_plugins_dir()
    pdir.mkdir(parents=True, exist_ok=True)
    (pdir / "broken_syntax.py").write_text("def oops(:\n    pass\n", encoding="utf-8")
    (pdir / "shadow_builtin.py").write_text(
        'CHASSIS_SPEC = {"id": "ismc_dyc", "name": "非法覆盖"}\n'
        "def create_controller(**kw): return None\n",
        encoding="utf-8",
    )
    refresh_chassis_registry()

    valid_ids = {s.id for s in list_chassis_specs(include_incompatible=False)}
    assert {"stock_esc", "coord_abs_dyc", "ismc_dyc"} == valid_ids

    all_specs = {s.id: s for s in list_chassis_specs(include_incompatible=True)}
    assert not all_specs["broken_syntax"].compatible
    assert not all_specs["shadow_builtin"].compatible
    assert "不能覆盖内置" in all_specs["shadow_builtin"].incompatible_reason

    catalog = StrategyCatalog(published_dir=tmp_path / "pub")
    bad_profile = VehicleDrivingSystemProfile(
        preset_name="custom",
        chassis=ChassisConfig(mode="broken_syntax", feedback="truth"),
    )
    val = validate_profile_compatibility(bad_profile, catalog)
    assert not val.ok
    assert any("broken_syntax" in err for err in val.errors)


def test_scaffold_verify_deploy_and_hot_discover_in_lab_and_ue5_host(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    refresh_chassis_registry()

    # 1. 使用 CLI 脚手架生成一个全新 L3 控制器插件源码
    src_plugin = tmp_path / "workspace_src" / "lqr_tv_demo.py"
    created = cli.init_controller_scaffold(
        src_plugin,
        controller_id="lqr_tv_demo",
        name="线性二次型 LQR-TV",
        short_name="线性 LQR",
        subtitle="状态反馈 QP",
        hud_tag="LQR-TV",
    )
    assert created.is_file()

    # 2. 启动 UE5GameHost（此时插件尚未部署，目录中只有 3 个内置 L3 控制器）
    from ue5.ue5_game_host import UE5GameHost

    host = UE5GameHost(ue_port=0, disable_audio=True)
    try:
        before_ids = [item["id"] for item in host._build_state_payload()["driving_catalog"]["chassis_controllers"]]
        assert before_ids == ["stock_esc", "coord_abs_dyc", "ismc_dyc"]

        # 3. 预设一段带 L1 策略的随车档案，确认 --activate 会保留 L1/L2 配置
        design = vehicle_design("gr86-2022-premium-6mt")
        ws_path = tmp_path / "CoastalDrive" / "design-loop" / "vehicle.json"
        base_profile = VehicleDrivingSystemProfile(
            preset_name="custom",
            driver_policy_id="rule_highway_v1",
            chassis=ChassisConfig(mode="stock_esc"),
        )
        WorkspaceVehicle(design.id, design.config).with_driving_system(base_profile).save(ws_path)

        # 4. 一键自动验收 + 部署 + 装配（零改游戏代码、零重编 UE5）
        report_dir = tmp_path / "eval_out"
        report = cli.run_pipeline(
            controller_path=created,
            suite="quick",
            feedbacks=("truth",),
            report_dir=report_dir,
            deploy=True,
            activate=True,
            workspace_path=ws_path,
        )
        assert report["passed"] is True
        assert all(m["ok"] and m["emergency_damped_count"] == 0 for m in report["game_gate"]["maps"])
        assert (report_dir / "summary.json").is_file()
        assert (report_dir / "report.html").is_file()
        deployed_py = Path(report["deployed_path"])
        assert deployed_py.is_file()
        assert deployed_py.with_suffix(".eval.json").is_file()

        # 验证保留了 L1 策略且切换了 L3 底盘
        activated = WorkspaceVehicle.load(ws_path)
        assert activated is not None
        assert activated.driving_profile.driver_policy_id == "rule_highway_v1"
        assert activated.controller_profile == {"mode": "lqr_tv_demo", "feedback": "sensor_ekf"}

        # 5. 运行中的 UE5GameHost 执行 refresh_driving_catalog 热发现新插件，无需重启或重编
        host._apply_command(1, {"op": "refresh_driving_catalog"})
        state_after = host._build_state_payload()
        ctrl_rows = {row["id"]: row for row in state_after["driving_catalog"]["chassis_controllers"]}
        assert "lqr_tv_demo" in ctrl_rows
        assert ctrl_rows["lqr_tv_demo"]["source"] == "plugin"
        assert ctrl_rows["lqr_tv_demo"]["short_name"] == "线性 LQR"
        assert ctrl_rows["lqr_tv_demo"]["eval_summary"]

        # 6. 通过车库补丁装配该插件并在 120 Hz C++20 物理核下零异常运行
        host._apply_command(
            2,
            {
                "op": "patch_driving_system",
                "vehicle_id": host.vehicle.design_id,
                "patch": {"preset_name": "custom", "chassis": {"mode": "lqr_tv_demo", "feedback": "sensor_ekf"}},
            },
        )
        assert host.vehicle.driving_profile.chassis.mode == "lqr_tv_demo"
        assert host._controller_mode_label() == "LQR-TV"
        assert "LQR-TV" in host.driving.status()["chassis_label"]

        # 验证 ABS 接管防护提示来自插件元数据
        host._apply_command(3, {"op": "toggle_assist", "assist": "abs"})
        assert "外置底盘接管" in host.status_notice

        # 跑 120 拍 120 Hz C++20 物理验证零紧急阻尼
        for _ in range(120):
            host.session.simulation.step(Control(steering=0.3, throttle=0.0, brake=0.8), FIXED_DT)
        assert host.session.simulation.solver_diagnostics.emergency_damped_count == 0
    finally:
        host.close()

    # 7. 试验台同样零改代码自动发现并运行新部署的 L3 插件
    spec = get_chassis_spec("lqr_tv_demo")
    assert spec is not None and spec.source == "plugin"
    assert control_mode_label({"controller_mode": "lqr_tv_demo", "feedback_source": "sensor_ekf"}) == "LQR-TV·EKF"
    assert any(r["id"] == "lqr_tv_demo" for r in chassis_controller_catalog_rows())

    lab = VehicleLab(offscreen=True, workspace_path=ws_path)
    try:
        assert "线性二次型 LQR-TV" in lab.esc_menu["items"]
        lab.sync_ue5_vehicle()
        # 验证动态刷新下拉菜单不丢失字体缩放与默认隐藏态（防 DirectOptionMenu.setItems 巨字泄漏）
        lab.esc_menu.replace_items([*lab.esc_menu["items"], "临时测试策略"], index=2)
        assert lab.esc_menu.popupMenu.isHidden()
        item0 = lab.esc_menu.component("item0")
        assert item0 is not None and abs(float(item0["text_scale"][0]) - 0.033) < 1e-4
        lab.refresh_chassis_menu(keep_mode="lqr_tv_demo")
        assert lab.esc_menu.popupMenu.isHidden()
        opts = lab.read_options()
        assert opts.controller_mode == "lqr_tv_demo"
        assert lab.abs_menu["text"] == "ABS 由外置接管"
        lab.entries["duration"].enterText("1.0")
        lab.start_experiment()
        assert lab.run_state is not None
        while not lab.run_state.done:
            lab.run_state.step()
        assert len(lab.run_state.samples) > 10
        saved_meta = json.loads(deployed_py.with_suffix(".eval.json").read_text(encoding="utf-8"))
        assert saved_meta["passed"] is True
    finally:
        if lab.run_state is not None:
            lab.run_state.close()
        lab.engine.destroy()
