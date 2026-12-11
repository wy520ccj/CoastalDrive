"""积分滑模相平面底盘控制（ISMC-DYC）全链路测试：算法 → 试验台 → 随车系统 → UE5 宿主与三旗舰图实车运行。"""

from __future__ import annotations

import math
from types import SimpleNamespace

import pytest
from direct.gui import DirectGuiGlobals as DGG

from chassis_controllers import compute_phase_plane_risk
from driving_systems.arbiter import validate_profile_compatibility
from driving_systems.catalog import StrategyCatalog
from driving_systems.profile import ChassisConfig, VehicleDrivingSystemProfile, apply_preset
from driving_systems.runtime import DrivingSystemRuntime
from game_fast_backend import FastGameSimulation
from lab_application import VehicleLab, control_mode_label
from lab_experiment import LabExperiment, LabOptions
from vehicle_designs import vehicle_design
from vehicle_state import FIXED_DT, Control
from vehicle_workspace import WorkspaceVehicle, validate_controller_profile


def test_ismc_phase_plane_risk_monotonic_and_mu_adaptive():
    eta_dry, rho_dry = compute_phase_plane_risk(math.radians(3.5), 0.0, 0.90)
    eta_wet, rho_wet = compute_phase_plane_risk(math.radians(3.5), 0.0, 0.45)
    eta_spin, rho_spin = compute_phase_plane_risk(math.radians(9.0), math.radians(15.0), 0.85)
    assert eta_wet > eta_dry
    assert rho_dry < rho_wet <= 1.0
    assert eta_spin > 1.25 and rho_spin == pytest.approx(1.0)


@pytest.mark.parametrize("feedback", ("truth", "sensor_ekf", "observer"))
def test_ismc_lab_experiment_runs_all_feedback_sources_and_stabilizes_sine_with_dwell(feedback):
    opts = LabOptions(
        vehicle_id="reference-rwd",
        maneuver="sine_with_dwell",
        speed_kph=80.0,
        steering_deg=8.0,
        sine_freq_hz=0.7,
        duration=4.5,
        friction=0.9,
        controller_mode="ismc_dyc",
        abs_enabled=False,
        esc_enabled=False,
        feedback_source=feedback,
    )
    exp = LabExperiment(opts, backend="fast_cpp")
    try:
        while not exp.done:
            exp.step()
        assert exp.reason == "time_limit"
        max_beta = max(abs(r["beta"]) for r in exp.samples if r["beta"] is not None)
        assert max_beta < 10.0
        assert any(t and t.get("coasting_tv_active") for t in exp.controller_trace)
    finally:
        exp.close()


def test_ismc_cornering_braking_outperforms_stock_esc():
    base_kwargs = {
        "vehicle_id": "reference-rwd",
        "maneuver": "cornering_braking",
        "speed_kph": 85.0,
        "friction": 0.85,
        "radius_m": 80.0,
        "onset": 2.0,
        "duration": 9.0,
    }
    stock = LabExperiment(LabOptions(**base_kwargs, abs_enabled=True, esc_enabled=True), backend="fast_cpp")
    ismc = LabExperiment(
        LabOptions(**base_kwargs, controller_mode="ismc_dyc", abs_enabled=False, esc_enabled=False),
        backend="fast_cpp",
    )
    try:
        while not stock.done:
            stock.step()
        while not ismc.done:
            ismc.step()
        assert stock.reason == "stopped" and ismc.reason == "stopped"
        stock_dist = stock.summary()["stopping_distance_m"]
        ismc_dist = ismc.summary()["stopping_distance_m"]
        stock_beta = max(abs(r["beta"]) for r in stock.samples if r["beta"] is not None)
        ismc_beta = max(abs(r["beta"]) for r in ismc.samples if r["beta"] is not None)
        assert ismc_dist < stock_dist
        assert ismc_beta < stock_beta * 0.5
    finally:
        stock.close()
        ismc.close()


def test_ismc_driving_system_profile_arbiter_and_workspace_roundtrip(tmp_path):
    assert validate_controller_profile({"mode": "ismc_dyc", "feedback": "sensor_ekf"}) == {
        "mode": "ismc_dyc",
        "feedback": "sensor_ekf",
    }
    design = vehicle_design("gr86-2022-premium-6mt")
    profile = VehicleDrivingSystemProfile(
        preset_name="lab_custom",
        chassis=ChassisConfig(mode="ismc_dyc", feedback="observer", abs_enabled=True, tcs_enabled=True, esc_enabled=True),
    )
    assert apply_preset("lab_custom", profile).chassis.mode == "ismc_dyc"
    catalog = StrategyCatalog(published_dir=tmp_path / "pub")
    val = validate_profile_compatibility(profile, catalog, vehicle_id=design.id, map_id="mountain-touge")
    assert val.ok
    assert val.effective_chassis_flags == {"abs_enabled": False, "tcs_enabled": True, "esc_enabled": False}
    assert any("ISMC-DYC" in note for note in val.warnings)

    runtime = DrivingSystemRuntime(profile, catalog)
    assert "ISMC-DYC" in runtime.status()["chassis_label"]

    ws_path = tmp_path / "vehicle.json"
    vehicle = WorkspaceVehicle(design.id, design.config).with_driving_system(profile)
    vehicle.save(ws_path)
    loaded = WorkspaceVehicle.load(ws_path)
    assert loaded is not None
    assert loaded.controller_profile == {"mode": "ismc_dyc", "feedback": "observer"}
    assert loaded.driving_profile.chassis.mode == "ismc_dyc"


@pytest.mark.parametrize(
    ("map_id", "track", "shape", "seed"),
    [
        ("coastal-corridor", "endless", "hills", 53),
        ("mountain-touge", "mountain-touge", "mountain-touge", 11),
        ("metro-interchange", "metro-interchange", "metro-interchange", 29),
    ],
)
def test_ismc_fast_game_simulation_all_three_flagship_worlds(map_id, track, shape, seed):
    cfg = vehicle_design("gr86-2022-premium-6mt").config
    sim = FastGameSimulation(
        seed=seed,
        track=track,
        road_shape=shape,
        road_seed=seed,
        traffic_count=0,
        config=cfg,
        controller_profile={"mode": "ismc_dyc", "feedback": "sensor_ekf"},
    )
    try:
        assert sim._chassis_controller is not None and sim._chassis_controller.strategy == "ISMC"
        # 加速后急转向+制动，验证 120 Hz C++20 游戏物理核零崩溃、零紧急步并真实产生差动制动
        dyc_active_ticks = 0
        for tick in range(360):
            if tick < 180:
                ctrl = Control(steering=0.0, throttle=0.85, brake=0.0)
            elif tick < 270:
                ctrl = Control(steering=0.65, throttle=0.15, brake=0.0)
            else:
                ctrl = Control(steering=0.45, throttle=0.0, brake=0.85)
            sim.step(ctrl, FIXED_DT)
            snap = sim.snapshot()
            if snap.player.stability_state.active:
                dyc_active_ticks += 1
        diag = sim.solver_diagnostics
        assert diag.emergency_damped_count == 0
        assert dyc_active_ticks > 0
    finally:
        sim.close()


def test_ismc_lab_ui_to_ue5_game_host_end_to_end_handoff(tmp_path, monkeypatch):
    """端到端打通验证：试验台选择 ISMC-DYC → 试验 → 保存至工作区 → UE5 宿主热重载并实车运行。"""
    import sys
    from pathlib import Path

    tools_dir = str(Path(__file__).resolve().parents[1] / "tools" / "ue5")
    if tools_dir not in sys.path:
        sys.path.insert(0, tools_dir)
    import ue5_game_host as host_mod

    from vehicle_workspace import workspace_vehicle_path

    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    ws_path = workspace_vehicle_path()
    lab = VehicleLab(
        offscreen=True,
        output=tmp_path / "lab-out",
        scheme_root=tmp_path / "schemes",
        workspace_path=ws_path,
    )
    lab.engine.taskMgr.remove("lab-update")
    try:
        lab.set_options(LabOptions(
            vehicle_id="gr86-2022-premium-6mt",
            maneuver="cornering_braking",
            speed_kph=70.0,
            radius_m=80.0,
            onset=0.5,
            duration=1.5,
            friction=0.85,
            controller_mode="ismc_dyc",
            abs_enabled=False,
            esc_enabled=False,
            feedback_source="sensor_ekf",
        ))
        assert lab.esc_menu.selectedIndex == 3
        assert lab.abs_menu["text"] == "ABS 由滑模接管"
        assert lab.controller_version_menu["state"] == DGG.DISABLED
        assert lab.advanced_button["text"] == "高级/ISMC ›"
        assert control_mode_label(lab.read_options().__dict__) == "ISMC·EKF"

        lab.start_experiment()
        while not lab.run_state.done:
            lab.run_state.step()
        lab.update(SimpleNamespace(cont=None))

        lab.design_loop.show()
        assert "滑模相平面 ISMC–DYC" in lab.design_loop.info.getText()
        lab.design_loop.drive()
        lab.design_loop.hide()
        assert ws_path.is_file()

        # 验证从磁盘热回读至试验台也能精确还原 ISMC-DYC + EKF
        lab.set_options(LabOptions())
        lab.sync_ue5_vehicle()
        synced = lab.read_options()
        assert synced.controller_mode == "ismc_dyc"
        assert synced.feedback_source == "sensor_ekf"
    finally:
        lab.close()

    # UE5 游戏宿主直接加载同一份 vehicle.json，确认识别 ISMC-DYC 并能通过补丁切换与实际步进
    host = host_mod.UE5GameHost(
        ue_port=0,
        disable_audio=True,
        map_id="mountain-touge",
    )
    try:
        assert host.vehicle.controller_profile == {"mode": "ismc_dyc", "feedback": "sensor_ekf"}
        assert host._controller_mode_label() == "ISMC-DYC"
        assert "ISMC-DYC" in host.driving.status()["chassis_label"]
        assert host.session.simulation._chassis_controller is not None
        assert host.session.simulation._chassis_controller.strategy == "ISMC"

        # 验证 UE5 车库 patch_driving_system 实时切换反馈源与 ABS 互斥保护
        host._apply_command(1, {
            "op": "patch_driving_system",
            "vehicle_id": host.vehicle.design_id,
            "patch": {"preset_name": "custom", "chassis": {"mode": "ismc_dyc", "feedback": "observer"}},
        })
        assert host.vehicle.controller_profile == {"mode": "ismc_dyc", "feedback": "observer"}
        assert "观测器" in host.driving.status()["chassis_label"]

        host._apply_command(2, {"op": "toggle_assist", "assist": "abs"})
        assert "滑模底盘接管" in host.status_notice
    finally:
        host.session.close()
        host.sock.close()
