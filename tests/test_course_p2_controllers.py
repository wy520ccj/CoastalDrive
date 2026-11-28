"""课程 P2：统一 A/B/C/D 公平对照架构、零隐藏干预、反馈源隔离与控制周期测试。"""

from dataclasses import replace

import numpy as np
import pytest

from chassis_controllers import (
    ControllerParams,
    CourseBrakingController,
    extract_controller_input,
    make_course_controller,
    solve_box_qp_4,
    wheel_brake_capacities,
)
from chassis_observer import ChassisEstimate
from course_coordinates import samples_to_iso
from lab_experiment import LabExperiment, LabOptions
from lab_metrics import braking_control_diagnostics, braking_phase_metrics
from vehicle_designs import vehicle_design
from vehicle_state import FIXED_DT, VehicleCommand


def test_box_qp_solver_satisfies_bounds_and_kkt_optimality():
    hessian = np.array([
        [4.0, 1.0, 0.2, -0.1],
        [1.0, 3.0, -0.3, 0.2],
        [0.2, -0.3, 2.5, 0.4],
        [-0.1, 0.2, 0.4, 2.0],
    ])
    grad = np.array([-3.0, -1.5, -4.0, -0.5])
    lower = np.zeros(4)
    upper = np.array([0.8, 1.2, 0.6, 1.5])
    x, kkt = solve_box_qp_4(hessian, grad, lower, upper)
    assert np.all(x >= lower - 1e-12)
    assert np.all(x <= upper + 1e-12)
    assert kkt < 1e-9


def test_strategy_a_matches_raw_conventional_braking_with_zero_hidden_controls():
    opts = LabOptions(
        maneuver="steady_cornering_braking",
        speed_kph=60.0,
        radius_m=80.0,
        friction=0.9,
        brake_demand=0.5,
        duration=8.0,
        abs_enabled=False,
        esc_enabled=False,
    )
    raw = LabExperiment(opts)
    ext_a = LabExperiment(opts, controller=make_course_controller("A"))
    try:
        while not raw.done:
            raw.step()
        while not ext_a.done:
            ext_a.step()
        assert raw.reason == "stopped" and ext_a.reason == "stopped"
        assert raw.brake_onset_state_sha256 == ext_a.brake_onset_state_sha256
        # 底层原生电子系统强制关闭且零介入
        assert ext_a.config.braking.abs_enabled is False
        assert ext_a.config.stability.esc_enabled is False
        assert ext_a.config.traction.tcs_enabled is False
        assert all(not s.player.stability_state.active for s in ext_a.snapshots)
        assert all(not s.player.traction_state.active for s in ext_a.snapshots)
        assert ext_a.summary()["stopping_distance_m"] == pytest.approx(
            raw.summary()["stopping_distance_m"], rel=1e-9
        )
    finally:
        raw.close()
        ext_a.close()


def test_c_and_d_share_exact_upper_layer_reference_dyc_and_abs_on_same_snapshot():
    """在完全相同输入快照下，断言 C 与 D 的上层 r_ref、mz_des 与 ABS 上限逐位一致。"""
    opts = LabOptions(
        maneuver="step_steer_braking",
        speed_kph=70.0,
        steering_deg=4.0,
        onset=0.1,
        friction=0.6,
        duration=0.4,
        abs_enabled=False,
        esc_enabled=False,
    )
    run = LabExperiment(opts)
    try:
        while not run.done:
            run.step()
        snap_init = run.snapshots[0]
        snap_mid = run.snapshots[-1]
        cfg = run.config
    finally:
        run.close()

    params = ControllerParams()
    ctrl_c = CourseBrakingController("C", params)
    ctrl_d = CourseBrakingController("D", params)
    ctrl_c.reset(cfg, opts, snap_init)
    ctrl_d.reset(cfg, opts, snap_init)

    cmd = VehicleCommand(steering=4.0, brake=0.9, gear=0, clutch=0.0)
    out_c = ctrl_c.compute(snap_mid, cmd, 0.4, FIXED_DT)
    out_d = ctrl_d.compute(snap_mid, cmd, 0.4, FIXED_DT)
    tc = ctrl_c.telemetry()
    td = ctrl_d.telemetry()

    assert tc["r_ref_radps"] == td["r_ref_radps"]
    assert tc["yaw_err_radps"] == td["yaw_err_radps"]
    assert tc["mz_des_nm"] == td["mz_des_nm"]
    assert tc["abs_target_slip"] == td["abs_target_slip"]
    for w in ("fl", "fr", "rl", "rr"):
        assert tc[f"u_abs_{w}"] == td[f"u_abs_{w}"]
    # D 组输出必须服从各自联合附着剩余纵向能力与 ABS 上限
    f_cap = wheel_brake_capacities(cfg)
    for i, w in enumerate(("fl", "fr", "rl", "rr")):
        assert 0.0 <= out_c.wheel_brakes[i] <= 1.0
        assert 0.0 <= out_d.wheel_brakes[i] <= 1.0
        assert td[f"f_cmd_{w}_N"] <= td[f"f_upper_{w}_N"] + 1e-6
        assert td[f"f_cmd_{w}_N"] <= f_cap[i] + 1e-6


def test_sensor_ekf_extractor_never_leaks_true_tire_forces_loads_or_plant_friction():
    """污染快照真值轮荷/侧向力/滑移率后，sensor_ekf 模式提取的控制器输入必须完全不变。"""
    run = LabExperiment(LabOptions(maneuver="braking", speed_kph=60.0, duration=0.1, friction=0.6))
    try:
        run.step()
        snap = run.current
        nom_cfg = vehicle_design("reference-rwd").config
    finally:
        run.close()

    est = ChassisEstimate(
        tick=snap.tick,
        vx_mps=16.0,
        vy_right_mps=0.4,
        speed_mps=16.005,
        yaw_rate_radps=-0.22,
        sideslip_deg=1.43,
        ax_mps2=-4.5,
        ay_right_mps2=3.5,
        mu_est=0.58,
        vx_std_mps=0.1,
        beta_std_deg=0.3,
        gnss_nis=1.0,
        wheel_nis=0.8,
        wheel_accepted=True,
    )
    clean_inp = extract_controller_input(snap, nom_cfg, feedback_source="sensor_ekf", estimate=est)

    # 极端污染真值 Fz、Fy、kappa（仅保留编码器轮速与转向角）
    p = snap.player
    bad_contacts = tuple(replace(c, normal_load=999999.0) for c in p.wheel_contacts)
    bad_wheels = tuple(replace(w, fy=888888.0, fx=-777777.0, kappa=-0.99, normal_load=999999.0) for w in p.wheel_dynamics)
    corrupted_snap = replace(snap, player=replace(p, wheel_contacts=bad_contacts, wheel_dynamics=bad_wheels))
    corrupted_inp = extract_controller_input(
        corrupted_snap, nom_cfg, feedback_source="sensor_ekf", estimate=est
    )

    assert clean_inp == corrupted_inp
    assert clean_inp.feedback_source == "sensor_ekf"
    assert clean_inp.uses_ideal_tire_force_truth is False
    assert clean_inp.mu_est == pytest.approx(0.58)


def test_abcd_share_identical_onset_state_and_control_period_zoh_works():
    """四组策略共享逐位一致的制动触发初态，且控制周期倍率严格按 ZOH 生效。"""
    opts = LabOptions(
        maneuver="steady_cornering_braking",
        speed_kph=60.0,
        radius_m=80.0,
        friction=0.9,
        brake_demand=0.35,
        duration=8.0,
        abs_enabled=False,
        esc_enabled=False,
    )
    onset_hashes = set()
    for strategy in ("A", "B", "C", "D"):
        run = LabExperiment(opts, controller=make_course_controller(strategy))
        try:
            while not run.done:
                run.step()
            assert run.reason == "stopped"
            onset_hashes.add(run.brake_onset_state_sha256)
            bp = braking_phase_metrics(
                run.samples, run.snapshots, run.summary()["options"], run.reason,
                brake_onset_tick=run.brake_onset_tick, controller_trace=run.controller_trace,
            )
            assert bp["outcome_category"] == "normal_completed"
            assert bp["physical_instability"] is False
            assert bp["yaw_rate_rmse_radps"] is not None
        finally:
            run.close()
    assert len(onset_hashes) == 1

    # 控制周期倍率验证：control_step_multiple=3 (40 Hz) 仅每 3 拍更新一次控制器
    ctrl_40hz = make_course_controller("D", params=ControllerParams(control_step_multiple=3))
    run_40 = LabExperiment(opts, controller=ctrl_40hz)
    try:
        while not run_40.done:
            run_40.step()
        assert run_40.reason == "stopped"
        braking_trace = [t for t in run_40.controller_trace[run_40.brake_onset_tick + 1 :] if isinstance(t, dict)]
        updates = [t["updated_this_tick"] for t in braking_trace]
        assert updates[0] is True
        assert updates[1] is False and updates[2] is False and updates[3] is True
        assert braking_trace[0]["control_hz"] == pytest.approx(40.0)
    finally:
        run_40.close()


def test_p25_ablation_variants_share_upper_layer_and_diagnostics_report_physical_metrics():
    """验证 P2.5 消融变体 C_cap / D_no_ellipse / D_mu_only 与 C/D 共享完全同源上层及对称物理指标。"""
    opts = LabOptions(
        maneuver="steady_cornering_braking",
        speed_kph=60.0,
        radius_m=80.0,
        friction=0.6,
        brake_demand=1.0,
        duration=6.0,
        abs_enabled=False,
        esc_enabled=False,
    )
    # 1. 同快照上层一致性校验
    probe = LabExperiment(opts, controller=make_course_controller("C"))
    try:
        while not probe.done and probe.brake_onset_tick is None:
            probe.step()
        for _ in range(30):
            if not probe.done:
                probe.step()
        snap0 = probe.snapshots[probe.brake_onset_tick]
        snap_mid = probe.snapshots[-1]
        cfg = probe.config
    finally:
        probe.close()

    params = ControllerParams(coord_friction_margin=0.95)
    ctrls = {s: CourseBrakingController(s, params) for s in ("C", "C_cap", "D_no_ellipse", "D_mu_only", "D")}
    cmd = VehicleCommand(steering=snap_mid.player.steering, brake=1.0, gear=0, clutch=0.0)
    telems = {}
    for s, c in ctrls.items():
        c.reset(cfg, opts, snap0)
        c.compute(snap_mid, cmd, 0.25, FIXED_DT)
        telems[s] = c.telemetry()

    ref_t = telems["C"]
    for s in ("C_cap", "D_no_ellipse", "D_mu_only", "D"):
        assert telems[s]["r_ref_radps"] == ref_t["r_ref_radps"]
        assert telems[s]["mz_des_nm"] == ref_t["mz_des_nm"]
        assert telems[s]["abs_target_slip"] == ref_t["abs_target_slip"]
        for w in ("fl", "fr", "rl", "rr"):
            assert telems[s][f"u_abs_{w}"] == ref_t[f"u_abs_{w}"]
            assert telems[s][f"fx_rem_{w}_N"] == pytest.approx(ref_t[f"fx_rem_{w}_N"], rel=1e-12)
        # C_cap 与 D 必须严格服从摩擦圆上限
        if s in ("C_cap", "D"):
            for w in ("fl", "fr", "rl", "rr"):
                assert telems[s][f"f_cmd_{w}_N"] <= telems[s][f"fx_rem_{w}_N"] + 1e-6

    # 2. 对称物理诊断指标计算校验
    run_d = LabExperiment(opts, controller=make_course_controller("D", params=params))
    try:
        while not run_d.done:
            run_d.step()
        assert run_d.reason == "stopped"
        iso = samples_to_iso(run_d.samples)
        diag = braking_control_diagnostics(iso, run_d.controller_trace, run_d.nominal_config,
                                           onset_tick=run_d.brake_onset_tick)
        assert diag["available"] is True
        assert diag["fx_actual_mean_N"] > 0.0
        assert diag["fx_actual_vs_cmd_rmse_N"] >= 0.0
        assert diag["mz_fx_actual_err_rmse_nm"] >= 0.0
        assert diag["brake_torque_rate_rms_nmps"] > 0.0
        assert 0.0 <= diag["fx_rem_sat_ratio"] <= 1.0
        assert diag["fy_input_front_rmse_N"] == pytest.approx(0.0, abs=1e-6)
    finally:
        run_d.close()
