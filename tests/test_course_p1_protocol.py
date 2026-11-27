"""课程 P1：弯道制动显式状态机、稳态判据、分级制动、ISO 坐标转换与遥测落盘测试。"""

import csv
import math
from dataclasses import replace

import pytest

from course_coordinates import (
    cd_body_vec_to_iso,
    cd_pos_to_iso,
    cd_steer_deg_to_iso,
    cd_tire_to_iso,
    iso_body_vec_to_cd,
    iso_pos_to_cd,
    iso_steer_deg_to_cd,
    iso_tire_to_cd,
    sample_row_to_iso,
    samples_to_iso,
)
from driving_modes import REFERENCE_CAR
from lab_experiment import LabExperiment, LabOptions
from lab_maneuvers import SteadyStateCriteria
from lab_metrics import braking_phase_metrics
from lab_records import LabRecord, export_record, load_record
from paths import resource_root
from vehicle_parameters import load_vehicle_config


class _DummyRecordingController:
    """最小测试控制器：仅按给定比例输出四轮制动并回传遥测，验证 P1 接口隔离与落盘。"""

    def __init__(self, scale: float = 1.0):
        self.scale = scale
        self.reset_ticks = []
        self.compute_calls = 0
        self._last = {}

    def reset(self, config, options, initial_snapshot):
        self.reset_ticks.append(initial_snapshot.tick)
        self._last = {"r_ref_radps": float(initial_snapshot.player.dynamics.yaw_rate), "scale": self.scale}

    def compute(self, snapshot, command, elapsed, dt):
        self.compute_calls += 1
        b = max(0.0, min(1.0, command.brake * self.scale))
        self._last = {
            "r_ref_radps": float(snapshot.player.dynamics.yaw_rate) * 0.95,
            "cmd_brake_scaled": b,
            "scale": self.scale,
        }
        return replace(command, wheel_brakes=(b, b, b, b))

    def telemetry(self):
        return self._last


def test_iso_coordinate_transforms_are_invertible_and_sign_consistent():
    origin = (12.5, -4.0)
    pos_cd = (17.5, 6.0)  # 右偏 5 m，前移 10 m
    pos_iso = cd_pos_to_iso(pos_cd, origin)
    assert pos_iso == pytest.approx((10.0, -5.0))
    assert iso_pos_to_cd(pos_iso, origin) == pytest.approx(pos_cd)

    # 左转在 ISO 中转向/横摆/侧向加速度均为正；右转均为负
    assert cd_steer_deg_to_iso(-4.5) == pytest.approx(4.5)
    assert iso_steer_deg_to_cd(4.5) == pytest.approx(-4.5)
    assert cd_body_vec_to_iso(20.0, -2.5) == pytest.approx((20.0, 2.5))
    assert iso_body_vec_to_cd(20.0, 2.5) == pytest.approx((20.0, -2.5))

    # 轮胎侧偏与侧向力符号同步翻转，纵向力/滑移率/垂向载荷保持同号
    tire_iso = cd_tire_to_iso(-1200.0, -900.0, 0.08, -0.12, 3500.0)
    assert tire_iso == {
        "fx_N": -1200.0,
        "fy_N": 900.0,
        "fz_N": 3500.0,
        "alpha_rad": -0.08,
        "kappa": -0.12,
    }
    assert iso_tire_to_cd(
        tire_iso["fx_N"], tire_iso["fy_N"], tire_iso["alpha_rad"], tire_iso["kappa"], tire_iso["fz_N"]
    ) == {"fx_N": -1200.0, "fy_N": -900.0, "fz_N": 3500.0, "alpha_rad": 0.08, "kappa": -0.12}


def test_infeasible_precheck_blocks_formal_braking():
    # v=80 km/h (22.22 m/s), R=50 m -> v^2/R = 9.88 m/s^2 > mu*g = 2.943 m/s^2
    opts = LabOptions(
        maneuver="steady_cornering_braking",
        speed_kph=80.0,
        radius_m=50.0,
        friction=0.3,
        duration=8.0,
        abs_enabled=False,
        esc_enabled=False,
    )
    run = LabExperiment(opts)
    try:
        assert run.done
        assert run.reason == "infeasible_precheck"
        assert run.phase == "infeasible_precheck"
        assert run.brake_onset_tick is None
        assert len(run.samples) == 1
        assert run.steady_report["precheck_failed"] is True
        bp = braking_phase_metrics(run.samples, run.snapshots, run.summary()["options"], run.reason)
        assert bp["available"] is False
    finally:
        run.close()


def test_unreached_steady_state_never_enters_braking():
    # 故意设置极严稳态阈值与较短入弯时限，确认未达稳态绝不进入正式制动
    impossible = SteadyStateCriteria(
        window_s=1.0,
        min_approach_s=1.5,
        max_entry_s=3.5,
        max_radius_err_m=0.001,
        max_yaw_accel_radps2=1e-4,
    )
    opts = LabOptions(
        maneuver="steady_cornering_braking",
        speed_kph=60.0,
        radius_m=80.0,
        friction=0.9,
        duration=8.0,
        abs_enabled=False,
        esc_enabled=False,
    )
    run = LabExperiment(opts, steady_criteria=impossible)
    try:
        while not run.done:
            run.step()
        assert run.reason == "steady_state_not_reached"
        assert run.phase == "steady_state_not_reached"
        assert run.brake_onset_tick is None
        assert all(row["phase"] != "braking" for row in run.samples)
        assert run.steady_report["passed"] is False
        assert len(run.steady_report["failed_checks"]) > 0
        bp = braking_phase_metrics(run.samples, run.snapshots, run.summary()["options"], run.reason)
        assert bp["available"] is False
    finally:
        run.close()


def test_steady_cornering_braking_high_speed_entry_locked_steer_and_graded_demand():
    # 1. 验证 80 km/h 高速定圆稳态入弯（不再因 1 挡反拖甩尾），且制动段锁转角、脱开驱动
    opts_80 = LabOptions(
        maneuver="steady_cornering_braking",
        speed_kph=80.0,
        radius_m=80.0,
        friction=0.9,
        brake_demand=0.50,
        duration=10.0,
        abs_enabled=False,
        esc_enabled=False,
    )
    run = LabExperiment(opts_80)
    try:
        assert run.cruise_gear >= 2
        while not run.done:
            run.step()
        assert run.reason == "stopped"
        assert run.brake_onset_tick is not None
        assert run.steady_report["passed"] is True
        assert run.brake_onset_time < 10.0
        onset = run.brake_onset_tick
        # 制动段必须保持锁定转向、零油门、空挡、分离离合与分级制动请求
        for cmd in run.commands[onset + 1 :]:
            assert cmd.steering == pytest.approx(run.latched_steering)
            assert cmd.throttle == 0.0
            assert cmd.gear == 0
            assert cmd.clutch == 0.0
            assert cmd.brake == pytest.approx(0.50)
        # 制动段统计与 ISO 坐标转换检验（右转在 ISO 中 delta < 0, r < 0, ay < 0）
        iso_onset = sample_row_to_iso(run.samples[onset], (run.samples[0]["pos_x"], run.samples[0]["pos_y"]))
        assert iso_onset["delta_deg"] < 0.0
        assert iso_onset["r_radps"] < 0.0
        assert iso_onset["ay_mps2"] < 0.0
        assert iso_onset["coordinate_frame"] == "ISO-8855"
    finally:
        run.close()

    # 2. 验证分级 brake_demand (0.35 vs 0.85) 产生严格递增的实际减速度与更短制动距离，且制动初始状态逐位一致
    results = {}
    for demand in (0.35, 0.85):
        r = LabExperiment(
            LabOptions(
                maneuver="steady_cornering_braking",
                speed_kph=60.0,
                radius_m=80.0,
                friction=0.9,
                brake_demand=demand,
                duration=12.0,
                abs_enabled=False,
                esc_enabled=False,
            )
        )
        try:
            while not r.done:
                r.step()
            bp = braking_phase_metrics(
                r.samples, r.snapshots, r.summary()["options"], r.reason,
                brake_onset_tick=r.brake_onset_tick,
            )
            results[demand] = (r.summary(), bp)
        finally:
            r.close()

    s_low, bp_low = results[0.35]
    s_high, bp_high = results[0.85]
    assert s_low["reason"] == "stopped" and s_high["reason"] == "stopped"
    # 同一入弯参数下，不同 brake_demand 的制动触发初始状态必须逐位一致
    assert s_low["brake_onset_state_sha256"] == s_high["brake_onset_state_sha256"]
    assert s_low["brake_onset_tick"] == s_high["brake_onset_tick"]
    assert bp_low["brake_demand_ratio"] == pytest.approx(0.35)
    assert bp_high["brake_demand_ratio"] == pytest.approx(0.85)
    assert bp_high["mean_decel_mps2"] > bp_low["mean_decel_mps2"] * 1.5
    assert bp_high["stopping_distance_m"] < bp_low["stopping_distance_m"] * 0.7


def test_onset_state_identical_across_controllers_and_record_exports_iso_and_trace(tmp_path):
    opts = LabOptions(
        maneuver="steady_cornering_braking",
        speed_kph=60.0,
        radius_m=80.0,
        friction=0.9,
        brake_demand=0.8,
        duration=8.0,
        abs_enabled=False,
        esc_enabled=False,
    )
    ctrl_a = _DummyRecordingController(scale=0.5)
    ctrl_b = _DummyRecordingController(scale=1.0)
    run_a = LabExperiment(opts, controller=ctrl_a)
    run_b = LabExperiment(opts, controller=ctrl_b)
    try:
        while not run_a.done:
            run_a.step()
        while not run_b.done:
            run_b.step()
        assert run_a.reason == "stopped" and run_b.reason == "stopped"
        # 控制器仅在稳态达成后 reset 一次，绝不污染入弯过程
        assert len(ctrl_a.reset_ticks) == 1 and len(ctrl_b.reset_ticks) == 1
        assert run_a.brake_onset_state_sha256 == run_b.brake_onset_state_sha256
        assert run_a.brake_onset_tick == run_b.brake_onset_tick
        assert ctrl_a.compute_calls == len(run_a.samples) - 1 - run_a.brake_onset_tick
        # 确认底层原生 ABS/ESC/TCS 全部关闭
        assert run_a.config.braking.abs_enabled is False
        assert run_a.config.stability.esc_enabled is False
        assert run_a.config.traction.tcs_enabled is False

        bp_b = braking_phase_metrics(
            run_b.samples, run_b.snapshots, run_b.summary()["options"], run_b.reason,
            brake_onset_tick=run_b.brake_onset_tick, controller_trace=run_b.controller_trace,
        )
        assert bp_b["yaw_rate_rmse_radps"] is not None
        assert bp_b["yaw_rate_rmse_radps"] > 0.0

        rec = LabRecord.from_run(run_b)
        export_record(rec, tmp_path / "p1-export")
        assert (tmp_path / "p1-export/signals_iso.csv").is_file()
        assert (tmp_path / "p1-export/controller_trace.csv").is_file()
        loaded = load_record(tmp_path / "p1-export")
        assert loaded.samples == rec.samples
        with (tmp_path / "p1-export/signals_iso.csv").open(encoding="utf-8-sig", newline="") as f:
            iso_rows = list(csv.DictReader(f))
        assert len(iso_rows) == len(rec.samples)
        assert len(samples_to_iso(rec.samples)) == len(rec.samples)
    finally:
        run_a.close()
        run_b.close()


def test_iso_coordinate_physical_direction_left_right_and_braking():
    """用真实仿真运行左转、右转与直线制动，独立核验 ISO 8855 全部物理方向符号。"""
    # 1. 左转（CD steering < 0 -> ISO delta > 0, r > 0, ay > 0, psi > 0, Y_m > 0, Fy_fl > 0）
    left = LabExperiment(
        LabOptions(maneuver="step_steer", speed_kph=50.0, steering_deg=-4.0, onset=0.0,
                   duration=1.2, friction=0.9, abs_enabled=False, esc_enabled=False)
    )
    try:
        while not left.done:
            left.step()
        iso_l = samples_to_iso(left.samples)
        end_l = iso_l[-1]
        assert end_l["delta_deg"] > 2.0
        assert end_l["r_radps"] > 0.1
        assert end_l["ay_mps2"] > 1.0
        assert end_l["psi_deg"] > 5.0
        assert end_l["X_m"] > 10.0 and end_l["Y_m"] > 0.5
        assert end_l["fy_fl_N"] > 200.0
    finally:
        left.close()

    # 2. 右转（CD steering > 0 -> ISO delta < 0, r < 0, ay < 0, psi < 0, Y_m < 0, Fy_fl < 0）
    right = LabExperiment(
        LabOptions(maneuver="step_steer", speed_kph=50.0, steering_deg=4.0, onset=0.0,
                   duration=1.2, friction=0.9, abs_enabled=False, esc_enabled=False)
    )
    try:
        while not right.done:
            right.step()
        iso_r = samples_to_iso(right.samples)
        end_r = iso_r[-1]
        assert end_r["delta_deg"] < -2.0
        assert end_r["r_radps"] < -0.1
        assert end_r["ay_mps2"] < -1.0
        assert end_r["psi_deg"] < -5.0
        assert end_r["X_m"] > 10.0 and end_r["Y_m"] < -0.5
        assert end_r["fy_fl_N"] < -200.0
        # 左右镜像对称核验
        assert end_l["Y_m"] == pytest.approx(-end_r["Y_m"], rel=0.02)
        assert end_l["r_radps"] == pytest.approx(-end_r["r_radps"], rel=0.02)
    finally:
        right.close()

    # 3. 直线制动（ISO ax < 0, Fx < 0, kappa < 0, Fz > 0）
    brk = LabExperiment(
        LabOptions(maneuver="braking", speed_kph=60.0, brake_demand=0.5, duration=0.8,
                   friction=0.9, abs_enabled=False, esc_enabled=False)
    )
    try:
        while not brk.done:
            brk.step()
        iso_b = samples_to_iso(brk.samples)[-1]
        assert iso_b["ax_mps2"] < -2.0
        assert iso_b["fx_fl_N"] < -500.0
        assert iso_b["kappa_fl"] < -0.01
        assert iso_b["fz_fl_N"] > 2500.0
    finally:
        brk.close()


def test_braking_metrics_separate_low_speed_beta_amplification_and_outcome_categories():
    """验证有效车速区间（>=2 m/s）排除临停侧偏角放大，并正交区分结果分类与物理失稳。"""
    # 构造带临停 1.2 m/s 处 75° 侧偏角放大、但 >=2 m/s 区间全程 < 3° 的温和制动序列
    from lab_metrics import classify_outcome

    assert classify_outcome("stopped") == "normal_completed"
    assert classify_outcome("failed") == "numerical_failure"
    assert classify_outcome("infeasible_precheck") == "not_admitted"
    assert classify_outcome("steady_state_not_reached") == "not_admitted"

    run = LabExperiment(
        LabOptions(maneuver="braking", speed_kph=40.0, brake_demand=0.5, duration=3.0,
                   friction=0.9, abs_enabled=False, esc_enabled=False)
    )
    try:
        while not run.done:
            run.step()
        # 人工注入一条仅发生在低速（1.2 m/s）处的极低速侧偏角放大点，验证不会被误判为有效区间物理失稳
        mutated = [dict(r) for r in run.samples]
        low_idx = next(i for i, r in enumerate(mutated) if 1.05 < r["horizontal_speed"] < 1.8)
        mutated[low_idx]["beta"] = 75.0
        bp = braking_phase_metrics(
            mutated, run.snapshots, run.summary()["options"], run.reason,
            valid_beta_min_speed_mps=2.0,
        )
        assert bp["outcome_category"] == "normal_completed"
        assert bp["peak_abs_beta_deg"] == pytest.approx(75.0)
        assert bp["peak_beta_speed_mps"] < 2.0
        assert bp["valid_speed_peak_abs_beta_deg"] < 2.0
        assert bp["physical_instability"] is False
        assert bp["instability_duration_s"] == 0.0
        assert bp["cumulative_heading_change_deg"] == pytest.approx(0.0, abs=0.5)
    finally:
        run.close()


def test_gr86_calibrated_passes_steady_cornering_braking_without_physics_changes():
    gr86_cfg = load_vehicle_config(
        resource_root() / "assets/game/vehicle-configs/gr86-2022-kc-calibrated.json",
        REFERENCE_CAR,
    )
    opts = LabOptions(
        vehicle_id="gr86-2022-premium-6mt",
        maneuver="steady_cornering_braking",
        speed_kph=80.0,
        radius_m=80.0,
        friction=0.9,
        brake_demand=0.6,
        duration=10.0,
        abs_enabled=False,
        esc_enabled=False,
    )
    run = LabExperiment(opts, config=gr86_cfg)
    try:
        while not run.done:
            run.step()
        assert run.reason == "stopped"
        assert run.steady_report["passed"] is True
        assert run.steady_report["measured"]["max_radius_err_m"] <= 0.50
        assert math.isfinite(run.summary()["stopping_distance_m"])
    finally:
        run.close()
