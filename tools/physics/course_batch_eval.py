"""课程 P3：双模型正式无头批量评价引擎（course-ctrl-v3.0 冻结基准）。

设计纪律：
1. 控制器参数从 tools/physics/course_scenarios.json 读取并完全冻结（course-ctrl-v3.0），
   严禁依据留出工况结果调参。
2. 两套整车模型均直接调用 src/chassis_controllers.py 同一份冻结控制律与分配函数
   （ABSSlipLimiter、compute_2dof_reference、compute_dyc_desired_moment、
   allocate_non_coordinated_c、allocate_coordinated_d），而非重写算法。
3. 严格区分两套整车模型：
   - M1：CoastalDrive 复杂三维动力学模型（主车 81 组完整矩阵×5=405 条 + 辅车 GR86 9 组留出×5=45 条
     + 有效车速下限 1/2/3 m/s 敏感性 + 最小参数失配 + 四类 EKF 反馈隔离）；
   - M2：基于 CarSim 轮胎参数集（Pac52_101.par）的独立七自由度非线性车辆模型
     （16 组与 M1 一一配对的留出工况×5=80 条，含独立稳态准入检验；严禁标称为 CarSim 官方案例）。
4. 防幸存者偏差：全量保留不可行、未达稳态、物理失稳、数值失败与超时记录；
   均值/中位数停距统计严格基于配对策略均正常停车的交集样本，并与失败率、失稳率并列公布。
5. 额外记录 C_cap 与 D 的单步控制计算耗时（μs/step），评估优化分配的计算开销。
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from dataclasses import replace
from itertools import pairwise
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

ROOT = Path(__file__).resolve().parents[2]
for _p in (str(ROOT), str(ROOT / "src")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from chassis_controllers import (
    CONTROLLER_VERSION,
    ABSSlipLimiter,
    ControllerInput,
    ControllerParams,
    CourseBrakingController,
    allocate_coordinated_d,
    allocate_non_coordinated_c,
    compute_2dof_reference,
    compute_dyc_desired_moment,
    compute_friction_circle_limits,
    wheel_brake_capacities,
    wheel_positions_iso,
    wheel_yaw_lever_arms_iso,
)
from course_coordinates import samples_to_iso
from driving_modes import REFERENCE_CAR
from lab_experiment import LabExperiment, LabOptions
from lab_metrics import braking_control_diagnostics, braking_phase_metrics
from lab_runtime import runtime_fingerprint
from tools.physics.course_p2v_external_validation import (
    CARSIM_DATA,
    pacejka52_combined_iso,
    parse_carsim_pac52,
)
from vehicle_designs import vehicle_design
from vehicle_parameters import load_vehicle_config
from vehicle_state import FIXED_DT

GR86_CALIBRATED_PATH = ROOT / "assets/game/vehicle-configs/gr86-2022-kc-calibrated.json"
SCENARIOS_PATH = ROOT / "tools/physics/course_scenarios.json"
G = 9.81
WHEELS = ("fl", "fr", "rl", "rr")


def configure_matplotlib():
    plt.rcParams["font.sans-serif"] = ["Microsoft YaHei", "SimHei", "DejaVu Sans"]
    plt.rcParams["axes.unicode_minus"] = False
    plt.rcParams["figure.dpi"] = 140


def load_manifest(path: Path = SCENARIOS_PATH) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def frozen_params_from_manifest(manifest: dict) -> ControllerParams:
    fp = manifest["frozen_params"]
    return ControllerParams(
        abs_mode=fp["abs_mode"],
        abs_deriv_filter_tau_s=float(fp["abs_deriv_filter_tau_s"]),
        abs_lead_time_s=float(fp["abs_lead_time_s"]),
        qp_mz_mode=fp["qp_mz_mode"],
        coord_friction_margin=float(fp["coord_friction_margin"]),
        weight_brake=float(fp["weight_brake"]),
        weight_yaw=float(fp["weight_yaw"]),
        weight_yaw_high_risk=float(fp["weight_yaw_high_risk"]),
        weight_util=float(fp["weight_util"]),
        control_step_multiple=int(fp["control_step_multiple"]),
    )


def lateral_demand_ratio(speed_kph: float, radius_m: float, friction: float) -> float:
    return ((speed_kph / 3.6) ** 2) / (radius_m * max(friction, 1e-6) * G)


def lateral_stratum(r_lat: float) -> str:
    if r_lat < 0.30:
        return "low_0_03"
    if r_lat < 0.60:
        return "mid_03_06"
    if r_lat < 0.85:
        return "high_06_085"
    if r_lat <= 1.00:
        return "near_085_10"
    return "over_10"


def build_m1_primary_scenarios(manifest: dict) -> list[dict]:
    g = manifest["m1_primary_grid"]
    seen = {
        (float(x["speed_kph"]), float(x["radius_m"]), float(x["friction"]), float(x["brake_demand"]))
        for x in manifest["seen_in_prior_phases"]["reference-rwd"]
    }
    out = []
    for v in g["speeds_kph"]:
        for r in g["radii_m"]:
            for mu in g["frictions"]:
                for d in g["brake_demands"]:
                    key = (float(v), float(r), float(mu), float(d))
                    r_lat = lateral_demand_ratio(v, r, mu)
                    out.append({
                        "id": f"ref_{int(v)}_R{int(r)}_mu{round(mu * 10):02d}_d{round(d * 100):03d}",
                        "vehicle_id": g["vehicle_id"],
                        "speed_kph": float(v),
                        "radius_m": float(r),
                        "friction": float(mu),
                        "brake_demand": float(d),
                        "duration_s": float(g["duration_s"]),
                        "r_lat": r_lat,
                        "stratum": lateral_stratum(r_lat),
                        "split": "seen_prior" if key in seen else "held_out",
                    })
    return out


class TimedCourseController(CourseBrakingController):
    """零侵入计时子类：直接继承冻结 CourseBrakingController（保证 LabExperiment EKF 注入链路不变）。"""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.step_times_us: list[float] = []

    def reset(self, nominal_config, options, initial_snapshot):
        self.step_times_us.clear()
        return super().reset(nominal_config, options, initial_snapshot)

    def compute(self, snapshot, command, elapsed, dt):
        t0 = time.perf_counter_ns()
        out = super().compute(snapshot, command, elapsed, dt)
        t1 = time.perf_counter_ns()
        if command.brake > 1e-6:
            self.step_times_us.append((t1 - t0) / 1000.0)
        return out


def _resolve_vehicle_cfg(vehicle_id: str, friction: float | None = None,
                         mass_scale: float = 1.0):
    if vehicle_id == "gr86-2022-kc-calibrated":
        cfg = load_vehicle_config(GR86_CALIBRATED_PATH, REFERENCE_CAR)
        lab_vid = "gr86-2022-premium-6mt"
    else:
        cfg = vehicle_design(vehicle_id).config
        lab_vid = vehicle_id
    if friction is not None:
        cfg = replace(cfg, road_friction=float(friction))
    if mass_scale != 1.0:
        cfg = replace(cfg, mass=float(cfg.mass) * float(mass_scale))
    return lab_vid, cfg


def run_m1_single(task: dict) -> dict:
    """在模型 M1（CoastalDrive）上执行单条评估任务（支持多进程并行）。"""
    params = ControllerParams(**task["params"])
    vid_key = task["vehicle_id"]
    plant_mu = float(task.get("plant_friction", task["friction"]))
    nom_mu = float(task.get("nominal_friction", task["friction"]))
    plant_mass_scale = float(task.get("plant_mass_scale", 1.0))

    lab_vid, plant_cfg = _resolve_vehicle_cfg(vid_key, friction=plant_mu, mass_scale=plant_mass_scale)
    _, nom_cfg = _resolve_vehicle_cfg(vid_key, friction=nom_mu, mass_scale=1.0)

    opts = LabOptions(
        vehicle_id=lab_vid,
        maneuver="steady_cornering_braking",
        speed_kph=float(task["speed_kph"]),
        radius_m=float(task["radius_m"]),
        friction=plant_mu,
        brake_demand=float(task["brake_demand"]),
        duration=float(task.get("duration_s", 12.0)),
        abs_enabled=False,
        esc_enabled=False,
        feedback_source=task.get("feedback_source", "truth"),
        seed=int(task.get("sensor_seed", 0)),
    )
    proxy = TimedCourseController(
        strategy=task["strategy"],
        params=params,
        feedback_source=task.get("feedback_source", "truth"),
        fixed_mu_override=task.get("fixed_mu_override"),
    )
    run = LabExperiment(opts, config=plant_cfg, nominal_config=nom_cfg, controller=proxy)
    try:
        try:
            while not run.done:
                run.step()
        except ArithmeticError:
            pass
        summary = run.summary()
        iso = samples_to_iso(run.samples)
        onset = run.brake_onset_tick
        bp = braking_phase_metrics(
            run.samples, run.snapshots, summary["options"], run.reason,
            brake_onset_tick=onset, controller_trace=run.controller_trace,
            valid_beta_min_speed_mps=2.0,
        )
        # 同步计算 1.0 / 2.0 / 3.0 m/s 有效车速下限的峰值 |β| 与失稳判定（无需重复仿真）
        beta_sens = {}
        for thr in (1.0, 2.0, 3.0):
            bp_t = braking_phase_metrics(
                run.samples, run.snapshots, summary["options"], run.reason,
                brake_onset_tick=onset, controller_trace=run.controller_trace,
                valid_beta_min_speed_mps=thr,
            )
            beta_sens[f"v{thr:.1f}"] = {
                "valid_peak_beta_deg": bp_t.get("valid_speed_peak_abs_beta_deg"),
                "physical_instability": bp_t.get("physical_instability"),
            }

        diag = braking_control_diagnostics(
            iso, run.controller_trace, run.nominal_config, onset_tick=onset,
        )
        times_us = proxy.step_times_us
        tr_active = [tr for tr in (run.controller_trace[onset:] if onset is not None else [])
                     if isinstance(tr, dict) and "mu_used" in tr]
        mu_used_mean = float(np.mean([tr["mu_used"] for tr in tr_active])) if tr_active else None
        uses_ideal_tire = bool(tr_active[0]["uses_ideal_tire_force_truth"]) if tr_active else None
        rec = {
            "model": "M1_CoastalDrive",
            "group": task["group"],
            "scenario_id": task["scenario_id"],
            "split": task.get("split", "held_out"),
            "stratum": task.get("stratum", lateral_stratum(lateral_demand_ratio(task["speed_kph"], task["radius_m"], plant_mu))),
            "r_lat": lateral_demand_ratio(task["speed_kph"], task["radius_m"], plant_mu),
            "vehicle_id": vid_key,
            "speed_kph": float(task["speed_kph"]),
            "radius_m": float(task["radius_m"]),
            "plant_friction": plant_mu,
            "nominal_friction": nom_mu,
            "plant_mass_scale": plant_mass_scale,
            "brake_demand": float(task["brake_demand"]),
            "strategy": task["strategy"],
            "feedback_label": task.get("feedback_label", task.get("feedback_source", "truth")),
            "feedback_source": task.get("feedback_source", "truth"),
            "fixed_mu_override": task.get("fixed_mu_override"),
            "mu_used_mean": mu_used_mean,
            "uses_ideal_tire_force_truth": uses_ideal_tire,
            "controller_version": CONTROLLER_VERSION,
            "reason": summary["reason"],
            "error": summary["error"],
            "outcome_category": bp["outcome_category"],
            "physical_instability": bp.get("physical_instability", False),
            "onset_sha256": summary.get("brake_onset_state_sha256"),
            "stopping_m": bp.get("stopping_distance_m"),
            "braking_dist_m": bp.get("braking_distance_m"),
            "braking_duration_s": bp.get("braking_duration_s"),
            "mfdd_mps2": bp.get("mfdd_mps2"),
            "valid_peak_beta_deg": bp.get("valid_speed_peak_abs_beta_deg"),
            "full_peak_beta_deg": bp.get("peak_abs_beta_deg"),
            "valid_peak_beta_speed_mps": bp.get("valid_peak_beta_speed_mps"),
            "instability_duration_s": bp.get("instability_duration_s"),
            "yaw_rmse_radps": bp.get("yaw_rate_rmse_radps"),
            "cum_heading_deg": bp.get("cumulative_heading_change_deg"),
            "braking_max_pe_m": bp.get("braking_max_path_error_m"),
            "beta_v1_deg": beta_sens["v1.0"]["valid_peak_beta_deg"],
            "instab_v1": beta_sens["v1.0"]["physical_instability"],
            "beta_v3_deg": beta_sens["v3.0"]["valid_peak_beta_deg"],
            "instab_v3": beta_sens["v3.0"]["physical_instability"],
            "fx_actual_mean_N": diag.get("fx_actual_mean_N"),
            "mz_act_err_rmse_nm": diag.get("mz_fx_actual_err_rmse_nm"),
            "conflict_dur_s": diag.get("abs_dyc_conflict_duration_s"),
            "fx_rem_sat_ratio": diag.get("fx_rem_sat_ratio"),
            "abs_act_ratio": diag.get("abs_active_ratio"),
            "slip_over20_dur_s": diag.get("slip_over_20pct_duration_s"),
            "torque_rate_rms_nmps": diag.get("brake_torque_rate_rms_nmps"),
            "fy_est_front_rmse_N": diag.get("fy_input_front_rmse_N"),
            "fy_est_rear_rmse_N": diag.get("fy_input_rear_rmse_N"),
            "ctrl_step_mean_us": float(np.mean(times_us)) if times_us else None,
            "ctrl_step_p95_us": float(np.percentile(times_us, 95)) if times_us else None,
        }
        if task.get("keep_series") and onset is not None:
            t0 = iso[onset]["time_s"]
            b_iso = iso[onset:]
            b_tr = run.controller_trace[onset:]
            rec["series"] = {
                "t": [round(r["time_s"] - t0, 4) for r in b_iso],
                "speed_kph": [round(r["speed_kph"], 3) for r in b_iso],
                "r_radps": [round(r["r_radps"], 5) for r in b_iso],
                "r_ref_radps": [round(tr["r_ref_radps"], 5) if isinstance(tr, dict) and "r_ref_radps" in tr else None for tr in b_tr],
                "beta_deg": [round(r["beta_deg"], 4) if (r["beta_deg"] is not None and r["horizontal_speed_mps"] >= 2.0) else None for r in b_iso],
                "fx_tot_N": [round(sum(-r[f"fx_{w}_N"] for w in WHEELS), 1) for r in b_iso],
            }
        return rec
    finally:
        run.close()


def run_m2_7dof_pac52(task: dict) -> dict:
    """模型 M2：基于 CarSim 轮胎参数集（Pac52_101.par）的独立七自由度非线性车辆模型。

    严格调用 src/chassis_controllers.py 同一份冻结控制律与分配函数，并含显式稳态准入检查。
    """
    params = ControllerParams(**task["params"])
    _, cfg = _resolve_vehicle_cfg(task["vehicle_id"], friction=float(task["friction"]))
    pac52 = parse_carsim_pac52(CARSIM_DATA / "Tires/Pacejka52/Pac52_101.par")

    speed_kph = float(task["speed_kph"])
    radius_m = float(task["radius_m"])
    mu = float(task["friction"])
    brake_demand = float(task["brake_demand"])
    strategy = task["strategy"]

    r_lat = lateral_demand_ratio(speed_kph, radius_m, mu)
    base_meta = {
        "model": "M2_Indep7DOF_Pac52",
        "group": task["group"],
        "scenario_id": task["scenario_id"],
        "split": task.get("split", "held_out"),
        "stratum": task.get("stratum", lateral_stratum(r_lat)),
        "r_lat": r_lat,
        "vehicle_id": task["vehicle_id"],
        "speed_kph": speed_kph,
        "radius_m": radius_m,
        "plant_friction": mu,
        "nominal_friction": mu,
        "plant_mass_scale": 1.0,
        "brake_demand": brake_demand,
        "strategy": strategy,
        "feedback_label": "truth",
        "feedback_source": "truth",
        "fixed_mu_override": None,
        "controller_version": CONTROLLER_VERSION,
    }
    # 与 M1 一致的初筛：超出 0.92 理论附着边界直接判为不可行未准入
    if r_lat > 0.92:
        return {
            **base_meta,
            "reason": "infeasible_precheck",
            "error": None,
            "outcome_category": "not_admitted",
            "physical_instability": False,
            "stopping_m": None,
            "braking_dist_m": None,
            "braking_duration_s": None,
            "mfdd_mps2": None,
            "valid_peak_beta_deg": None,
            "full_peak_beta_deg": None,
            "yaw_rmse_radps": None,
            "fx_actual_mean_N": None,
            "slip_over20_dur_s": None,
            "torque_rate_rms_nmps": None,
            "ctrl_step_mean_us": None,
            "ctrl_step_p95_us": None,
        }

    m = float(cfg.mass)
    L = float(cfg.wheelbase)
    iz = m * (0.28 * L * L + 0.25 * (float(cfg.track_width) ** 2))
    r_w = float(cfg.wheel_radius)
    i_w = float(cfg.wheel_inertia)
    hg = float(cfg.center_of_mass_height)
    tf, tr = cfg.wheel_track_widths
    ks = cfg.suspension_spring_rates
    karb = cfg.suspension_antiroll_rates
    k_phi_f = (ks[0] + ks[1] + 4.0 * karb[0]) * ((0.5 * tf) ** 2)
    k_phi_r = (ks[2] + ks[3] + 4.0 * karb[1]) * ((0.5 * tr) ** 2)
    roll_f = k_phi_f / max(k_phi_f + k_phi_r, 1.0)
    positions = wheel_positions_iso(cfg)
    t_tot = float(cfg.brake_torque)
    fs = float(cfg.front_brake_share)
    t_max = np.array([0.5 * t_tot * fs, 0.5 * t_tot * fs, 0.5 * t_tot * (1 - fs), 0.5 * t_tot * (1 - fs)])
    tau_b = float(cfg.braking.response_time)
    f_cap = wheel_brake_capacities(cfg)
    mu_scale = mu / 0.9675

    def wheel_loads(ax_val: float, ay_val: float) -> np.ndarray:
        w_tot = m * G
        fz_f = max(0.0, min(w_tot, w_tot * float(cfg.front_weight_share) - m * hg * ax_val / L))
        fz_r = w_tot - fz_f
        df = m * hg * ay_val * roll_f / tf
        dr = m * hg * ay_val * (1.0 - roll_f) / tr
        return np.array([max(50.0, 0.5 * fz_f - df), max(50.0, 0.5 * fz_f + df),
                         max(50.0, 0.5 * fz_r - dr), max(50.0, 0.5 * fz_r + dr)])

    def eval_forces(u: float, v: float, r: float, omegas: np.ndarray, delta: float, ax_p: float, ay_p: float):
        fzs = wheel_loads(ax_p, ay_p)
        steers = (delta, delta, 0.0, 0.0)
        fxs, fys, kappas = np.zeros(4), np.zeros(4), np.zeros(4)
        for i in range(4):
            xi, yi = positions[i]
            di = steers[i]
            vx_b, vy_b = u - r * yi, v + r * xi
            cd, sd = math.cos(di), math.sin(di)
            vx_w = vx_b * cd + vy_b * sd
            vy_w = -vx_b * sd + vy_b * cd
            denom = max(abs(vx_w), 1.0)
            kap = max(-1.0, min(1.0, (r_w * omegas[i] - vx_w) / denom))
            alp = math.atan2(vy_w, denom)
            fx_i, fy_i = pacejka52_combined_iso(kap, alp, fzs[i], pac52, mu_scale=mu_scale)
            fxs[i], fys[i], kappas[i] = fx_i, fy_i, kap
        return fxs, fys, fzs, kappas, steers

    # 1. 稳态定圆预平衡与显式稳态准入检验（采用 8 子步积分避免低速轮速刚性振荡）
    u_target = speed_kph / 3.6
    r_target = -u_target / radius_m
    delta_ss = -L / radius_m
    u, v, r = u_target, 0.0, r_target
    omegas = np.full(4, u_target / r_w)
    ax, ay = 0.0, u_target * r_target
    dr_hist, r_hist, u_hist = [], [], []
    substeps = 8
    sub_dt = FIXED_DT / substeps
    for tick in range(600):
        delta_ss = max(-0.45, min(-0.002, delta_ss + 0.30 * (r_target - r) * FIXED_DT))
        dr_last = 0.0
        for _ in range(substeps):
            fxs, fys, _, _, steers = eval_forces(u, v, r, omegas, delta_ss, ax, ay)
            fx_b = sum(fxs[i] * math.cos(steers[i]) - fys[i] * math.sin(steers[i]) for i in range(4))
            fy_b = sum(fxs[i] * math.sin(steers[i]) + fys[i] * math.cos(steers[i]) for i in range(4))
            mz_b = sum(
                positions[i][0] * (fxs[i] * math.sin(steers[i]) + fys[i] * math.cos(steers[i]))
                - positions[i][1] * (fxs[i] * math.cos(steers[i]) - fys[i] * math.sin(steers[i]))
                for i in range(4)
            )
            t_drv = max(0.0, min(2200.0, 260.0 * (u_target - u) - 0.5 * fx_b * r_w))
            dr_last = mz_b / iz
            u += (fx_b / m + r * v + 2.5 * (u_target - u)) * sub_dt
            v += (fy_b / m - r * u) * sub_dt
            r += dr_last * sub_dt
            for i in range(4):
                drv_i = 0.5 * t_drv if i >= 2 else 0.0
                omegas[i] = max(0.0, omegas[i] + ((drv_i - r_w * fxs[i]) / i_w) * sub_dt)
            ax, ay = fx_b / m, fy_b / m
        if tick >= 540:
            u_hist.append(u)
            r_hist.append(r)
            dr_hist.append(abs(dr_last))

    # 显式稳态准入检验（末尾 0.5 s 窗口）：车速误差 <= 3%、横摆率误差 <= 5%、横摆角加速度 <= 0.15 rad/s^2
    ss_ok = (
        max(abs(val - u_target) / max(u_target, 1.0) for val in u_hist) <= 0.03
        and max(abs(val - r_target) / max(abs(r_target), 1e-4) for val in r_hist) <= 0.05
        and max(dr_hist) <= 0.15
    )
    if not ss_ok:
        return {
            **base_meta,
            "reason": "steady_state_not_reached",
            "error": None,
            "outcome_category": "not_admitted",
            "physical_instability": False,
            "stopping_m": None,
            "braking_dist_m": None,
            "braking_duration_s": None,
            "mfdd_mps2": None,
            "valid_peak_beta_deg": None,
            "full_peak_beta_deg": None,
            "yaw_rmse_radps": None,
            "fx_actual_mean_N": None,
            "slip_over20_dur_s": None,
            "torque_rate_rms_nmps": None,
            "ctrl_step_mean_us": None,
            "ctrl_step_p95_us": None,
        }

    # 2. 制动段：严格直接调用 src/chassis_controllers.py 冻结函数
    abs_lim = ABSSlipLimiter(params)
    yaw_int = 0.0
    prev_beta = math.atan2(v, max(abs(u), 1.0))
    pressures = np.zeros(4)
    dist = 0.0
    t_brake = 0.0
    valid_betas, full_betas, yaw_errs, fx_acts, torque_hist, step_us = [], [], [], [], [], []
    slip20_ticks = 0
    reason = "time_limit"
    speed_hist = [(0.0, math.hypot(u, v))]

    for _ in range(int(12.0 / FIXED_DT)):
        speed = math.hypot(u, v)
        if speed <= 0.15:
            reason = "stopped"
            break
        fxs, fys, fzs, kappas, steers = eval_forces(u, v, r, omegas, delta_ss, ax, ay)
        beta = math.atan2(v, max(abs(u), 1.0)) if speed > 1.0 else 0.0
        inp = ControllerInput(
            feedback_source="truth", uses_ideal_tire_force_truth=True,
            u_mps=u, v_mps=v, speed_mps=speed, r_radps=r, beta_rad=beta,
            ax_mps2=ax, ay_mps2=ay, delta_rad=delta_ss, mu_est=mu,
            wheel_omega=tuple(float(x) for x in omegas),
            wheel_kappa=tuple(float(x) for x in kappas),
            wheel_fz=tuple(float(x) for x in fzs),
            wheel_fy=tuple(float(x) for x in fys),
            wheel_steer_rad=steers,
        )
        t0_ns = time.perf_counter_ns()
        r_ref, _, _ = compute_2dof_reference(inp, cfg, params)
        lever_arms = wheel_yaw_lever_arms_iso(cfg, steers)
        if strategy in ("C", "C_cap", "D"):
            mz_des, _, _, yaw_int = compute_dyc_desired_moment(inp, r_ref, yaw_int, prev_beta, FIXED_DT, params)
        else:
            mz_des = 0.0
        if strategy in ("B", "C", "C_cap", "D"):
            u_abs_max, _, _ = abs_lim.step(inp.wheel_kappa, speed, mu, FIXED_DT)
        else:
            u_abs_max = (1.0, 1.0, 1.0, 1.0)
        prev_beta = beta
        d_grip, fx_rem = compute_friction_circle_limits(inp, cfg, params)

        if strategy == "A":
            p_cmd = np.full(4, brake_demand)
        elif strategy == "B":
            p_cmd = np.array([min(brake_demand, u_abs_max[i]) for i in range(4)])
        elif strategy == "C":
            alloc = allocate_non_coordinated_c(brake_demand, mz_des, f_cap, lever_arms, u_abs_max, d_grip=d_grip, fx_rem=fx_rem)
            p_cmd = np.array(alloc["pressures"], dtype=float)
        elif strategy == "C_cap":
            cap_arr = None if speed < params.abs_min_speed_mps else fx_rem
            alloc = allocate_non_coordinated_c(brake_demand, mz_des, f_cap, lever_arms, u_abs_max, fx_cap_override=cap_arr, d_grip=d_grip, fx_rem=fx_rem)
            p_cmd = np.array(alloc["pressures"], dtype=float)
        else:
            alloc = allocate_coordinated_d(brake_demand, mz_des, inp, cfg, f_cap, lever_arms, u_abs_max, params, constraint_mode="ellipse")
            p_cmd = np.array(alloc["pressures"], dtype=float)
        step_us.append((time.perf_counter_ns() - t0_ns) / 1000.0)

        alpha_b = 1.0 - math.exp(-FIXED_DT / tau_b) if tau_b > 0 else 1.0
        pressures = pressures + alpha_b * (p_cmd - pressures)
        torques = pressures * t_max
        torque_hist.append(torques.copy())

        for _ in range(substeps):
            fxs, fys, fzs, kappas, steers = eval_forces(u, v, r, omegas, delta_ss, ax, ay)
            fx_b = sum(fxs[i] * math.cos(steers[i]) - fys[i] * math.sin(steers[i]) for i in range(4))
            fy_b = sum(fxs[i] * math.sin(steers[i]) + fys[i] * math.cos(steers[i]) for i in range(4))
            mz_b = sum(
                positions[i][0] * (fxs[i] * math.sin(steers[i]) + fys[i] * math.cos(steers[i]))
                - positions[i][1] * (fxs[i] * math.cos(steers[i]) - fys[i] * math.sin(steers[i]))
                for i in range(4)
            )
            ax, ay = fx_b / m, fy_b / m
            u_new = max(0.0, u + (ax + r * v) * sub_dt)
            v_new = v + (ay - r * u) * sub_dt
            r_new = r + (mz_b / iz) * sub_dt
            for i in range(4):
                t_b_eff = torques[i] if omegas[i] > 0.05 else min(torques[i], max(0.0, -r_w * fxs[i]))
                omegas[i] = max(0.0, omegas[i] + ((-t_b_eff - r_w * fxs[i]) / i_w) * sub_dt)
            dist += math.hypot(u, v) * sub_dt
            u, v, r = u_new, v_new, r_new

        t_brake += FIXED_DT
        sp_now = math.hypot(u, v)
        speed_hist.append((dist, sp_now))
        b_deg = abs(math.degrees(math.atan2(v, max(abs(u), 1.0))))
        full_betas.append(b_deg)
        if sp_now >= 2.0:
            valid_betas.append(b_deg)
            yaw_errs.append(abs(r - r_ref))
            fx_acts.append(sum(-fxs[i] * math.cos(steers[i]) for i in range(4)))
            if max(max(0.0, -float(k)) for k in kappas) > 0.20:
                slip20_ticks += 1

    # 80% -> 10% MFDD
    v0 = speed_hist[0][1]
    d80 = next((d_i for d_i, v_i in speed_hist if v_i <= 0.8 * v0), None)
    d10 = next((d_i for d_i, v_i in speed_hist if v_i <= 0.1 * v0), None)
    mfdd_val = ((0.8 * v0) ** 2 - (0.1 * v0) ** 2) / (2.0 * (d10 - d80)) if (d80 is not None and d10 is not None and d10 > d80) else None

    trq_rates = []
    for a_t, b_t in pairwise(torque_hist):
        trq_rates.extend(((b_t - a_t) / FIXED_DT) ** 2)
    valid_pk = max(valid_betas) if valid_betas else 0.0
    return {
        **base_meta,
        "reason": reason,
        "error": None,
        "outcome_category": "normal_completed",
        "physical_instability": valid_pk >= 15.0,
        "stopping_m": dist if reason == "stopped" else None,
        "braking_dist_m": dist,
        "braking_duration_s": t_brake,
        "mfdd_mps2": mfdd_val,
        "valid_peak_beta_deg": valid_pk,
        "full_peak_beta_deg": max(full_betas) if full_betas else 0.0,
        "yaw_rmse_radps": math.sqrt(sum(e * e for e in yaw_errs) / len(yaw_errs)) if yaw_errs else 0.0,
        "fx_actual_mean_N": float(np.mean(fx_acts)) if fx_acts else 0.0,
        "slip_over20_dur_s": slip20_ticks * FIXED_DT,
        "torque_rate_rms_nmps": math.sqrt(sum(trq_rates) / len(trq_rates)) if trq_rates else 0.0,
        "ctrl_step_mean_us": float(np.mean(step_us)) if step_us else None,
        "ctrl_step_p95_us": float(np.percentile(step_us, 95)) if step_us else None,
    }


def write_csv(path: Path, rows: list[dict]):
    if not rows:
        return
    keys = [k for k in rows[0] if k != "series"]
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=keys)
        w.writeheader()
        for r in rows:
            w.writerow({k: r.get(k) for k in keys})


def compute_paired_stats(rows: list[dict], *, split_filter: str | None = None) -> dict:
    """防幸存者偏差统计：公布完整准入/完成/失稳/数值失败/超时漏斗，停距均在配对交集上计算。"""
    sub = [r for r in rows if (split_filter is None or r["split"] == split_filter)]
    by_sc: dict[str, dict[str, dict]] = {}
    for r in sub:
        by_sc.setdefault(r["scenario_id"], {})[r["strategy"]] = r

    total_sc = len(by_sc)
    admitted_sc = [sid for sid, m in by_sc.items() if any(v["outcome_category"] != "not_admitted" for v in m.values())]
    not_admitted_sc = [sid for sid in by_sc if sid not in admitted_sc]

    # 逐策略终止与失稳统计（全量准入工况）
    per_strat = {}
    for st in ("A", "B", "C", "C_cap", "D"):
        recs = [by_sc[sid][st] for sid in admitted_sc if st in by_sc[sid]]
        n = len(recs)
        n_stopped = sum(1 for r in recs if r["reason"] == "stopped")
        n_timeout = sum(1 for r in recs if r["reason"] == "time_limit")
        n_numfail = sum(1 for r in recs if r["outcome_category"] == "numerical_failure")
        n_instab = sum(1 for r in recs if r["physical_instability"])
        times = [r["ctrl_step_mean_us"] for r in recs if r.get("ctrl_step_mean_us") is not None]
        per_strat[st] = {
            "admitted_count": n,
            "stopped_count": n_stopped,
            "timeout_count": n_timeout,
            "numerical_failure_count": n_numfail,
            "physical_instability_count": n_instab,
            "instability_rate": n_instab / max(n, 1),
            "failure_rate": n_numfail / max(n, 1),
            "ctrl_step_mean_us": float(np.mean(times)) if times else None,
        }

    # 四组逐级配对增量对照（严格仅在两者均正常停车且准入的配对交集上统计）
    pairs = [("A", "B"), ("B", "C"), ("C", "C_cap"), ("C_cap", "D"), ("C", "D")]
    stepwise = {}
    for s1, s2 in pairs:
        both = [
            (by_sc[sid][s1], by_sc[sid][s2])
            for sid in admitted_sc
            if s1 in by_sc[sid] and s2 in by_sc[sid]
            and by_sc[sid][s1]["reason"] == "stopped" and by_sc[sid][s2]["reason"] == "stopped"
        ]
        if not both:
            stepwise[f"{s1}_to_{s2}"] = {"paired_n": 0}
            continue
        d_stop = [b["stopping_m"] - a["stopping_m"] for a, b in both]
        d_stop_pct = [100.0 * (b["stopping_m"] - a["stopping_m"]) / max(a["stopping_m"], 1e-6) for a, b in both]
        d_beta = [b["valid_peak_beta_deg"] - a["valid_peak_beta_deg"] for a, b in both
                  if a["valid_peak_beta_deg"] is not None and b["valid_peak_beta_deg"] is not None]
        d_yaw = [b["yaw_rmse_radps"] - a["yaw_rmse_radps"] for a, b in both
                 if a["yaw_rmse_radps"] is not None and b["yaw_rmse_radps"] is not None]
        d_trq = [b["torque_rate_rms_nmps"] - a["torque_rate_rms_nmps"] for a, b in both
                 if a.get("torque_rate_rms_nmps") is not None and b.get("torque_rate_rms_nmps") is not None]
        stepwise[f"{s1}_to_{s2}"] = {
            "paired_n": len(both),
            "mean_delta_stop_m": float(np.mean(d_stop)),
            "median_delta_stop_m": float(np.median(d_stop)),
            "mean_delta_stop_pct": float(np.mean(d_stop_pct)),
            "mean_delta_beta_deg": float(np.mean(d_beta)) if d_beta else None,
            "mean_delta_yaw_rmse": float(np.mean(d_yaw)) if d_yaw else None,
            "mean_delta_torque_rate": float(np.mean(d_trq)) if d_trq else None,
            "s2_better_yaw_count": sum(1 for x in d_yaw if x < -1e-4),
            "s2_better_beta_count": sum(1 for x in d_beta if x < -0.05),
            "s2_shorter_stop_count": sum(1 for x in d_stop if x < -0.05),
        }

    # 按侧向附着需求分层统计（D vs C_cap 与 D vs C）
    by_stratum = {}
    for st_name in ("low_0_03", "mid_03_06", "high_06_085", "near_085_10"):
        sids = [sid for sid in admitted_sc if by_sc[sid]["D"]["stratum"] == st_name]
        paired_dc = [
            (by_sc[sid]["C"], by_sc[sid]["C_cap"], by_sc[sid]["D"])
            for sid in sids
            if by_sc[sid]["C"]["reason"] == "stopped"
            and by_sc[sid]["C_cap"]["reason"] == "stopped"
            and by_sc[sid]["D"]["reason"] == "stopped"
        ]
        if paired_dc:
            by_stratum[st_name] = {
                "admitted_scenarios": len(sids),
                "paired_stopped": len(paired_dc),
                "C_mean_stop": float(np.mean([c["stopping_m"] for c, _, _ in paired_dc])),
                "C_cap_mean_stop": float(np.mean([cc["stopping_m"] for _, cc, _ in paired_dc])),
                "D_mean_stop": float(np.mean([d["stopping_m"] for _, _, d in paired_dc])),
                "C_mean_beta": float(np.mean([c["valid_peak_beta_deg"] for c, _, _ in paired_dc])),
                "C_cap_mean_beta": float(np.mean([cc["valid_peak_beta_deg"] for _, cc, _ in paired_dc])),
                "D_mean_beta": float(np.mean([d["valid_peak_beta_deg"] for _, _, d in paired_dc])),
                "C_mean_yaw": float(np.mean([c["yaw_rmse_radps"] for c, _, _ in paired_dc])),
                "C_cap_mean_yaw": float(np.mean([cc["yaw_rmse_radps"] for _, cc, _ in paired_dc])),
                "D_mean_yaw": float(np.mean([d["yaw_rmse_radps"] for _, _, d in paired_dc])),
            }
    return {
        "total_scenarios": total_sc,
        "admitted_scenarios": len(admitted_sc),
        "not_admitted_scenarios": len(not_admitted_sc),
        "per_strategy": per_strat,
        "stepwise_paired": stepwise,
        "by_stratum": by_stratum,
    }


def save_p3_plots(out_dir: Path, m1_pri: list[dict], m1_gr86: list[dict], m2_rows: list[dict],
                  mm_rows: list[dict], ekf_rows: list[dict], rep_series: dict):
    configure_matplotlib()
    m1_by = {}
    for r in m1_pri:
        m1_by.setdefault(r["scenario_id"], {})[r["strategy"]] = r
    m2_by = {}
    for r in m2_rows:
        m2_by.setdefault(r["scenario_id"], {})[r["strategy"]] = r

    # 图 1：主车 81 工况适用性热图（准入、A 失稳分布、D vs C_cap 横摆改善与 D vs C 停距代价）
    fig, axes = plt.subplots(1, 3, figsize=(16.0, 5.2))
    vs = [40.0, 60.0, 80.0]
    rs = [50.0, 80.0, 120.0]
    mus = [0.3, 0.6, 0.9]
    y_labels = [f"v{int(v)}/R{int(r)}" for v in vs for r in rs]
    x_labels = [f"μ{mu:g}/d{d:g}" for mu in mus for d in (0.35, 0.65, 1.0)]
    mat_instab = np.full((9, 9), np.nan)
    mat_yaw_imp = np.full((9, 9), np.nan)
    mat_stop_pct = np.full((9, 9), np.nan)

    for yi, (v, r) in enumerate((v_, r_) for v_ in vs for r_ in rs):
        for xi, (mu, d) in enumerate((mu_, d_) for mu_ in mus for d_ in (0.35, 0.65, 1.0)):
            sid = f"ref_{int(v)}_R{int(r)}_mu{round(mu * 10):02d}_d{round(d * 100):03d}"
            grp = m1_by.get(sid)
            if not grp or grp["D"]["outcome_category"] == "not_admitted":
                continue
            mat_instab[yi, xi] = grp["A"]["valid_peak_beta_deg"] or 0.0
            if grp["D"]["reason"] == "stopped" and grp["C_cap"]["reason"] == "stopped" and grp["C"]["reason"] == "stopped":
                cc_y = grp["C_cap"]["yaw_rmse_radps"] or 1e-6
                d_y = grp["D"]["yaw_rmse_radps"] or 0.0
                mat_yaw_imp[yi, xi] = 100.0 * (cc_y - d_y) / max(cc_y, 1e-4)
                mat_stop_pct[yi, xi] = 100.0 * (grp["D"]["stopping_m"] - grp["C"]["stopping_m"]) / max(grp["C"]["stopping_m"], 1e-6)

    for ax, mat, title, cmap, vmin, vmax in [
        (axes[0], mat_instab, "A 无控有效峰值 |β| (deg)\n(空白=未准入)", "YlOrRd", 0, 45),
        (axes[1], mat_yaw_imp, "D 相对 C_cap 横摆 RMSE 降幅 (%)\n(正值=D更优)", "RdYlGn", -30, 50),
        (axes[2], mat_stop_pct, "D 相对 C 停距变化 (%)\n(正值=停距代价)", "coolwarm", -5, 15),
    ]:
        im = ax.imshow(mat, cmap=cmap, vmin=vmin, vmax=vmax, aspect="auto")
        ax.set_xticks(range(9), x_labels, rotation=45, ha="right", fontsize=7.5)
        ax.set_yticks(range(9), y_labels, fontsize=8)
        ax.set_title(title, fontsize=10)
        fig.colorbar(im, ax=ax, fraction=0.046, pad=0.04)
    fig.suptitle("P3 模型 M1（CoastalDrive）主车 81 工况适用域与策略权衡热图（course-ctrl-v3.0）", fontsize=12)
    fig.tight_layout()
    fig.savefig(out_dir / "01_m1_applicability_heatmap.png")
    plt.close(fig)

    # 图 2：分侧向附着需求层的逐级机制推进（A→B→C→C_cap→D）+ C_cap vs D 计算耗时
    fig, axes = plt.subplots(1, 3, figsize=(15.5, 4.8))
    strata = [("low_0_03", "低侧向\n0-0.3"), ("mid_03_06", "中侧向\n0.3-0.6"), ("high_06_085", "高侧向\n0.6-0.85")]
    st_list = [("B", "#1f77b4"), ("C", "#ff7f0e"), ("C_cap", "#d62728"), ("D", "#2ca02c")]
    xs = np.arange(len(strata))
    w = 0.19
    stats_all = compute_paired_stats(m1_pri)["by_stratum"]
    for idx, (st, col) in enumerate(st_list):
        if st == "B":
            # 补充 B 均值（同配对集）
            b_betas, b_yaws = [], []
            for sk, _ in strata:
                sids = [sid for sid, g in m1_by.items() if g["D"]["stratum"] == sk and g["D"]["reason"] == "stopped" and g["B"]["reason"] == "stopped" and g["C"]["reason"] == "stopped"]
                b_betas.append(float(np.mean([m1_by[s]["B"]["valid_peak_beta_deg"] for s in sids])) if sids else 0.0)
                b_yaws.append(float(np.mean([m1_by[s]["B"]["yaw_rmse_radps"] for s in sids])) if sids else 0.0)
            axes[0].bar(xs + (idx - 1.5) * w, b_betas, w, label="B", color=col)
            axes[1].bar(xs + (idx - 1.5) * w, b_yaws, w, label="B", color=col)
        else:
            axes[0].bar(xs + (idx - 1.5) * w, [stats_all.get(sk, {}).get(f"{st}_mean_beta", 0.0) for sk, _ in strata], w, label=st, color=col)
            axes[1].bar(xs + (idx - 1.5) * w, [stats_all.get(sk, {}).get(f"{st}_mean_yaw", 0.0) for sk, _ in strata], w, label=st, color=col)
    axes[0].set_title("分侧向需求层均值有效 |β| (deg)")
    axes[1].set_title("分侧向需求层均值横摆 RMSE (rad/s)")
    for ax in (axes[0], axes[1]):
        ax.set_xticks(xs, [lb for _, lb in strata])
        ax.grid(True, axis="y", alpha=0.3)
        ax.legend(fontsize=8)

    # 右图：单步控制计算耗时对比（C vs C_cap vs D，M1 与 M2）
    c_t1 = [r["ctrl_step_mean_us"] for r in m1_pri if r["strategy"] == "C" and r.get("ctrl_step_mean_us")]
    cc_t1 = [r["ctrl_step_mean_us"] for r in m1_pri if r["strategy"] == "C_cap" and r.get("ctrl_step_mean_us")]
    d_t1 = [r["ctrl_step_mean_us"] for r in m1_pri if r["strategy"] == "D" and r.get("ctrl_step_mean_us")]
    cc_t2 = [r["ctrl_step_mean_us"] for r in m2_rows if r["strategy"] == "C_cap" and r.get("ctrl_step_mean_us")]
    d_t2 = [r["ctrl_step_mean_us"] for r in m2_rows if r["strategy"] == "D" and r.get("ctrl_step_mean_us")]
    axes[2].bar([0, 1, 2, 3.5, 4.5],
                [np.mean(c_t1), np.mean(cc_t1), np.mean(d_t1), np.mean(cc_t2), np.mean(d_t2)],
                color=["#ff7f0e", "#d62728", "#2ca02c", "#d62728", "#2ca02c"], alpha=0.85)
    axes[2].set_xticks([0, 1, 2, 3.5, 4.5], ["M1 C", "M1 C_cap", "M1 D", "M2 C_cap", "M2 D"], fontsize=8.5)
    axes[2].set_ylabel("单步平均控制计算耗时 (μs)")
    axes[2].set_title("C_cap vs D 单步控制计算开销（120 Hz 步长 8333 μs）")
    axes[2].grid(True, axis="y", alpha=0.3)
    fig.suptitle("P3 逐级机制分解（B → C → C_cap → D）与优化分配计算开销统计", fontsize=12)
    fig.tight_layout()
    fig.savefig(out_dir / "02_m1_stepwise_mechanism_and_pareto.png")
    plt.close(fig)

    # 图 3：双模型 16 组留出工况一一配对对比（M1 CoastalDrive vs M2 独立 7-DOF Pac5.2）
    paired_sids = [
        sid for sid in m2_by
        if sid in m1_by
        and m1_by[sid]["D"]["reason"] == "stopped" and m2_by[sid]["D"]["reason"] == "stopped"
        and m1_by[sid]["C"]["reason"] == "stopped" and m2_by[sid]["C"]["reason"] == "stopped"
    ]
    fig, axes = plt.subplots(1, 3, figsize=(16.0, 5.2))
    xp = np.arange(len(paired_sids))
    short_p = [s.replace("ref_", "").replace("_R", "/R").replace("_mu", "/μ").replace("_d", "/d") for s in paired_sids]
    w2 = 0.36
    # (1) D 相对 C 停距变化 %
    m1_dsp = [100 * (m1_by[s]["D"]["stopping_m"] - m1_by[s]["C"]["stopping_m"]) / m1_by[s]["C"]["stopping_m"] for s in paired_sids]
    m2_dsp = [100 * (m2_by[s]["D"]["stopping_m"] - m2_by[s]["C"]["stopping_m"]) / m2_by[s]["C"]["stopping_m"] for s in paired_sids]
    axes[0].bar(xp - w2 / 2, m1_dsp, w2, label="M1 CoastalDrive", color="#1f77b4")
    axes[0].bar(xp + w2 / 2, m2_dsp, w2, label="M2 独立7-DOF(Pac52)", color="#ff7f0e")
    axes[0].axhline(0, color="k", lw=0.8)
    axes[0].set_title("D 相对 C 停距变化 (%)（跨模型敏感）")
    axes[0].set_ylabel("停距变化 (%)")

    # (2) D 相对 C 横摆 RMSE 降幅 %
    m1_dyc = [100 * (m1_by[s]["C"]["yaw_rmse_radps"] - m1_by[s]["D"]["yaw_rmse_radps"]) / max(m1_by[s]["C"]["yaw_rmse_radps"], 1e-4) for s in paired_sids]
    m2_dyc = [100 * (m2_by[s]["C"]["yaw_rmse_radps"] - m2_by[s]["D"]["yaw_rmse_radps"]) / max(m2_by[s]["C"]["yaw_rmse_radps"], 1e-4) for s in paired_sids]
    axes[1].bar(xp - w2 / 2, m1_dyc, w2, label="M1 CoastalDrive", color="#1f77b4")
    axes[1].bar(xp + w2 / 2, m2_dyc, w2, label="M2 独立7-DOF(Pac52)", color="#ff7f0e")
    axes[1].axhline(0, color="k", lw=0.8)
    axes[1].set_title("D 相对 C 横摆 RMSE 降幅 (%)（跨模型一致改善）")
    axes[1].set_ylabel("横摆 RMSE 降幅 (%)")

    # (3) D 相对 C_cap 横摆 RMSE 降幅 %（QP 协调分配的独立增量收益）
    m1_dcc = [100 * (m1_by[s]["C_cap"]["yaw_rmse_radps"] - m1_by[s]["D"]["yaw_rmse_radps"]) / max(m1_by[s]["C_cap"]["yaw_rmse_radps"], 1e-4) for s in paired_sids]
    m2_dcc = [100 * (m2_by[s]["C_cap"]["yaw_rmse_radps"] - m2_by[s]["D"]["yaw_rmse_radps"]) / max(m2_by[s]["C_cap"]["yaw_rmse_radps"], 1e-4) for s in paired_sids]
    axes[2].bar(xp - w2 / 2, m1_dcc, w2, label="M1 CoastalDrive", color="#1f77b4")
    axes[2].bar(xp + w2 / 2, m2_dcc, w2, label="M2 独立7-DOF(Pac52)", color="#ff7f0e")
    axes[2].axhline(0, color="k", lw=0.8)
    axes[2].set_title("D 相对 C_cap 横摆 RMSE 降幅 (%)（QP 独立收益）")
    axes[2].set_ylabel("相对 C_cap 横摆降幅 (%)")

    for ax in axes:
        ax.set_xticks(xp, short_p, rotation=55, ha="right", fontsize=7.0)
        ax.grid(True, axis="y", alpha=0.3)
        ax.legend(fontsize=8)
    fig.suptitle("P3 双模型留出工况配对比较：M1（CoastalDrive）vs M2（基于 CarSim 参数集的独立 7-DOF 模型）", fontsize=11.5)
    fig.tight_layout()
    fig.savefig(out_dir / "03_dual_model_paired_comparison.png")
    plt.close(fig)

    # 图 4：GR86 9 组留出工况 + 有效车速下限（1/2/3 m/s）敏感性
    fig, axes = plt.subplots(1, 3, figsize=(15.5, 4.8))
    gr_by = {}
    for r in m1_gr86:
        gr_by.setdefault(r["scenario_id"], {})[r["strategy"]] = r
    gr_ids = [s for s in gr_by if gr_by[s]["D"]["reason"] == "stopped"]
    xg = np.arange(len(gr_ids))
    wg = 0.20
    for idx, (st, col) in enumerate([("B", "#1f77b4"), ("C", "#ff7f0e"), ("C_cap", "#d62728"), ("D", "#2ca02c")]):
        axes[0].bar(xg + (idx - 1.5) * wg, [gr_by[s][st]["stopping_m"] or 0.0 for s in gr_ids], wg, label=st, color=col)
        axes[1].bar(xg + (idx - 1.5) * wg, [gr_by[s][st]["valid_peak_beta_deg"] or 0.0 for s in gr_ids], wg, label=st, color=col)
    axes[0].set_title("辅车 GR86 留出工况：停车距离 (m)")
    axes[1].set_title("辅车 GR86 留出工况：有效峰值 |β| (deg)")
    for ax in (axes[0], axes[1]):
        ax.set_xticks(xg, [s.replace("gr86_", "") for s in gr_ids], rotation=40, ha="right", fontsize=7.5)
        ax.grid(True, axis="y", alpha=0.3)
        ax.legend(fontsize=8)

    # 右图：有效车速下限 1.0 / 2.0 / 3.0 m/s 对主车全矩阵失稳计数的影响
    adm_a = [r for r in m1_pri if r["strategy"] == "A" and r["outcome_category"] != "not_admitted"]
    adm_b = [r for r in m1_pri if r["strategy"] == "B" and r["outcome_category"] != "not_admitted"]
    adm_c = [r for r in m1_pri if r["strategy"] == "C" and r["outcome_category"] != "not_admitted"]
    adm_d = [r for r in m1_pri if r["strategy"] == "D" and r["outcome_category"] != "not_admitted"]
    xt = np.arange(3)
    for idx, (lb, lst, col) in enumerate([("A", adm_a, "#777777"), ("B", adm_b, "#1f77b4"), ("C", adm_c, "#ff7f0e"), ("D", adm_d, "#2ca02c")]):
        cnts = [
            sum(1 for r in lst if r["instab_v1"]),
            sum(1 for r in lst if r["physical_instability"]),
            sum(1 for r in lst if r["instab_v3"]),
        ]
        axes[2].bar(xt + (idx - 1.5) * 0.19, cnts, 0.19, label=lb, color=col)
    axes[2].set_xticks(xt, ["v ≥ 1.0 m/s", "v ≥ 2.0 m/s\n(主口径)", "v ≥ 3.0 m/s"])
    axes[2].set_ylabel("判定物理失稳工况数（|β| ≥ 15°）")
    axes[2].set_title("有效车速下限阈值敏感性（M1 主车准入全集）")
    axes[2].grid(True, axis="y", alpha=0.3)
    axes[2].legend(fontsize=8)
    fig.suptitle("P3 辅车 GR86 留出验证与有效车速下限敏感性分析", fontsize=12)
    fig.tight_layout()
    fig.savefig(out_dir / "04_gr86_and_beta_threshold_sensitivity.png")
    plt.close(fig)

    # 图 5：最小参数失配 + 四类 EKF 反馈隔离实验
    fig, axes = plt.subplots(1, 2, figsize=(14.5, 5.0))
    # 左：参数失配（按工况×扰动汇总 C / C_cap / D 停距）
    mm_groups = []
    for cid in ("mm_60_R120_mu06_d100", "mm_80_R120_mu09_d065"):
        for cond in ("matched", "mass_+15%", "mu_+20%", "mu_-20%"):
            mm_groups.append((cid, cond))
    xmm = np.arange(len(mm_groups))
    for idx, (st, col) in enumerate([("C", "#ff7f0e"), ("C_cap", "#d62728"), ("D", "#2ca02c")]):
        vals = []
        for cid, cond in mm_groups:
            hit = next((r for r in mm_rows if r["scenario_id"] == cid and r["feedback_label"] == cond and r["strategy"] == st), None)
            vals.append(hit["stopping_m"] if (hit and hit["stopping_m"] is not None) else 0.0)
        axes[0].bar(xmm + (idx - 1) * 0.25, vals, 0.25, label=st, color=col)
    axes[0].set_xticks(xmm, [f"{'60/μ0.6' if '60' in c else '80/μ0.9'}\n{cond}" for c, cond in mm_groups], fontsize=7.5)
    axes[0].set_ylabel("完整停车距离 (m)")
    axes[0].set_title("参数失配鲁棒性（plant_config ≠ nominal_config）")
    axes[0].grid(True, axis="y", alpha=0.3)
    axes[0].legend(fontsize=8)

    # 右：四类 EKF 反馈隔离实验（D 组停距对比：truth / EKF+真μ / EKF+失配0.8μ / EKF+在线μ）
    ekf_ids = ["ekf_80_R120_mu09_d065", "ekf_60_R120_mu06_d100", "ekf_40_R80_mu03_d100"]
    xe = np.arange(len(ekf_ids))
    conds_e = [
        ("truth", "1. 完整 truth", "#2ca02c"),
        ("ekf_fixed_true_mu", "2. EKF+固定正确μ(诊断)", "#1f77b4"),
        ("ekf_fixed_mismatched_mu", "3. EKF+固定失配0.8μ", "#ff7f0e"),
        ("ekf_online_mu", "4. EKF+在线μ估计", "#d62728"),
    ]
    for idx, (ck, lb, col) in enumerate(conds_e):
        vals = []
        for cid in ekf_ids:
            hit = next((r for r in ekf_rows if r["scenario_id"] == cid and r["feedback_label"] == ck and r["strategy"] == "D"), None)
            vals.append(hit["stopping_m"] if (hit and hit["stopping_m"] is not None) else 0.0)
        axes[1].bar(xe + (idx - 1.5) * 0.19, vals, 0.19, label=lb, color=col)
    axes[1].set_xticks(xe, ["80/R120/μ0.9", "60/R120/μ0.6", "40/R80/μ0.3"], fontsize=8.5)
    axes[1].set_ylabel("D 组完整停车距离 (m)")
    axes[1].set_title("四类 EKF 反馈隔离（分离状态估计误差 vs 附着估计误差）")
    axes[1].grid(True, axis="y", alpha=0.3)
    axes[1].legend(fontsize=7.8)
    fig.suptitle("P3 参数失配与四类 EKF 反馈隔离实验（ChassisObserver 保持现状）", fontsize=12)
    fig.tight_layout()
    fig.savefig(out_dir / "05_mismatch_and_ekf_isolation.png")
    plt.close(fig)

    # 图 6：两例代表性留出工况时序曲线（高侧向留出 80/R120/μ0.6/d1.0 + 急弯留出 60/R50/μ0.9/d1.0）
    fig, axes = plt.subplots(2, 3, figsize=(15.5, 8.2))
    colors = {"A": "#666666", "B": "#1f77b4", "C": "#ff7f0e", "C_cap": "#d62728", "D": "#2ca02c"}
    for r_i, (sid, title) in enumerate([
        ("ref_80_R120_mu06_d100", "留出高侧向工况：80 km/h, R120, μ=0.6, d=1.0"),
        ("ref_60_R50_mu09_d100", "留出急弯工况：60 km/h, R50, μ=0.9, d=1.0"),
    ]):
        grp = rep_series.get(sid, {})
        for st, col in colors.items():
            ser = grp.get(st)
            if not ser:
                continue
            axes[r_i, 0].plot(ser["t"], ser["r_radps"], color=col, lw=1.3, label=st)
            if st == "D":
                axes[r_i, 0].plot(ser["t"], ser["r_ref_radps"], "k--", lw=1.0, label="2-DOF r_ref")
            axes[r_i, 1].plot(ser["t"], ser["beta_deg"], color=col, lw=1.3, label=st)
            axes[r_i, 2].plot(ser["t"], ser["fx_tot_N"], color=col, lw=1.2, label=st)
        axes[r_i, 0].set_title(f"{title}\nISO 横摆角速度 r")
        axes[r_i, 0].set_ylabel("r (rad/s)")
        axes[r_i, 1].set_title("有效区间(v ≥ 2 m/s)质心侧偏角 β")
        axes[r_i, 1].set_ylabel("β (deg)")
        axes[r_i, 2].set_title("实际轮胎总纵向制动力 ΣFx")
        axes[r_i, 2].set_ylabel("ΣFx (N)")
        for c_i in range(3):
            axes[r_i, c_i].set_xlabel("制动时间 t - t_onset (s)")
            axes[r_i, c_i].grid(True, alpha=0.3)
            axes[r_i, c_i].legend(fontsize=7.5)
    fig.suptitle("P3 代表性留出工况时序对比（M1 CoastalDrive, course-ctrl-v3.0）", fontsize=12)
    fig.tight_layout()
    fig.savefig(out_dir / "06_representative_timeseries_and_failures.png")
    plt.close(fig)


def main():
    parser = argparse.ArgumentParser(description="课程 P3 双模型正式批量评价")
    parser.add_argument("--workers", type=int, default=4, help="多进程并发数")
    parser.add_argument("--out-dir", type=str, default=str(ROOT / "logs/course-p3"))
    args = parser.parse_args()

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    manifest = load_manifest()
    params_dict = frozen_params_from_manifest(manifest).__dict__
    strategies = tuple(manifest["strategies"])
    ekf_seed = int(manifest["ekf_seed"])

    # 1. 构建全部 M1 任务（405 主车 + 45 GR86 + 24 失配 + 36 EKF 隔离）
    m1_pri_scenarios = build_m1_primary_scenarios(manifest)
    rep_ids = {"ref_80_R120_mu06_d100", "ref_60_R50_mu09_d100"}
    m1_tasks = []
    for sc in m1_pri_scenarios:
        for st in strategies:
            m1_tasks.append({
                "group": "m1_primary",
                "scenario_id": sc["id"],
                "split": sc["split"],
                "stratum": sc["stratum"],
                "vehicle_id": sc["vehicle_id"],
                "speed_kph": sc["speed_kph"],
                "radius_m": sc["radius_m"],
                "friction": sc["friction"],
                "brake_demand": sc["brake_demand"],
                "duration_s": sc["duration_s"],
                "strategy": st,
                "params": params_dict,
                "feedback_source": "truth",
                "keep_series": sc["id"] in rep_ids,
            })

    for sc in manifest["m1_gr86_held_out"]:
        for st in strategies:
            m1_tasks.append({
                "group": "m1_gr86",
                "scenario_id": sc["id"],
                "split": "held_out",
                "stratum": lateral_stratum(lateral_demand_ratio(sc["speed_kph"], sc["radius_m"], sc["friction"])),
                "vehicle_id": "gr86-2022-kc-calibrated",
                "speed_kph": sc["speed_kph"],
                "radius_m": sc["radius_m"],
                "friction": sc["friction"],
                "brake_demand": sc["brake_demand"],
                "duration_s": 12.0,
                "strategy": st,
                "params": params_dict,
                "feedback_source": "truth",
            })

    # 最小参数失配（plant_config != nominal_config，控制器严格只见 nominal_config）
    for sc in manifest["parameter_mismatch_cases"]:
        nom_mu = float(sc["nominal_mu"])
        for cond_label, m_scale, mu_scale in (
            ("matched", 1.0, 1.0),
            ("mass_+15%", 1.15, 1.0),
            ("mu_+20%", 1.0, 1.20),
            ("mu_-20%", 1.0, 0.80),
        ):
            for st in ("C", "C_cap", "D"):
                m1_tasks.append({
                    "group": "m1_mismatch",
                    "scenario_id": sc["id"],
                    "split": "held_out",
                    "vehicle_id": "reference-rwd",
                    "speed_kph": sc["speed_kph"],
                    "radius_m": sc["radius_m"],
                    "friction": nom_mu,
                    "plant_friction": nom_mu * mu_scale,
                    "nominal_friction": nom_mu,
                    "plant_mass_scale": m_scale,
                    "brake_demand": sc["brake_demand"],
                    "duration_s": 12.0,
                    "strategy": st,
                    "params": params_dict,
                    "feedback_source": "truth",
                    "feedback_label": cond_label,
                })

    # 四类 EKF 反馈隔离实验（固定 sensor_seed，不修改 ChassisObserver）
    for sc in manifest["ekf_isolation_cases"]:
        true_mu = float(sc["friction"])
        for cond_label, fb_src, mu_ovr in (
            ("truth", "truth", None),
            ("ekf_fixed_true_mu", "sensor_ekf", true_mu),
            ("ekf_fixed_mismatched_mu", "sensor_ekf", 0.80 * true_mu),
            ("ekf_online_mu", "sensor_ekf", None),
        ):
            for st in ("C", "C_cap", "D"):
                m1_tasks.append({
                    "group": "m1_ekf",
                    "scenario_id": sc["id"],
                    "split": "held_out",
                    "vehicle_id": "reference-rwd",
                    "speed_kph": sc["speed_kph"],
                    "radius_m": sc["radius_m"],
                    "friction": true_mu,
                    "brake_demand": sc["brake_demand"],
                    "duration_s": 12.0,
                    "strategy": st,
                    "params": params_dict,
                    "feedback_source": fb_src,
                    "feedback_label": cond_label,
                    "fixed_mu_override": mu_ovr,
                    "sensor_seed": ekf_seed,
                })

    # 2. 构建 M2 独立 7-DOF Pac5.2 16 组配对留出任务（80 条）
    m2_tasks = []
    for sc in manifest["m2_paired_held_out_7dof_pac52"]:
        for st in strategies:
            m2_tasks.append({
                "group": "m2_paired_held_out",
                "scenario_id": sc["id"],
                "split": "held_out",
                "stratum": sc["stratum"],
                "vehicle_id": "reference-rwd",
                "speed_kph": sc["speed_kph"],
                "radius_m": sc["radius_m"],
                "friction": sc["friction"],
                "brake_demand": sc["brake_demand"],
                "strategy": st,
                "params": params_dict,
            })

    t_start = time.perf_counter()
    if args.workers > 1:
        with ProcessPoolExecutor(max_workers=args.workers) as pool:
            m1_results = list(pool.map(run_m1_single, m1_tasks))
            m2_results = list(pool.map(run_m2_7dof_pac52, m2_tasks))
    else:
        m1_results = [run_m1_single(t) for t in m1_tasks]
        m2_results = [run_m2_7dof_pac52(t) for t in m2_tasks]
    elapsed_s = time.perf_counter() - t_start

    m1_pri = [r for r in m1_results if r["group"] == "m1_primary"]
    m1_gr86 = [r for r in m1_results if r["group"] == "m1_gr86"]
    mm_rows = [r for r in m1_results if r["group"] == "m1_mismatch"]
    ekf_rows = [r for r in m1_results if r["group"] == "m1_ekf"]

    # 提取代表性时序并从主记录剥离以保持 JSON 精简
    rep_series: dict[str, dict] = {}
    for r in m1_pri:
        if "series" in r:
            rep_series.setdefault(r["scenario_id"], {})[r["strategy"]] = r.pop("series")

    # 校验全部准入工况在 A/B/C/C_cap/D 五策略下 brake_onset_state_sha256 逐位一致
    def _check_onset(rows: list[dict]) -> dict:
        by_s: dict[str, set] = {}
        for r in rows:
            if r["outcome_category"] != "not_admitted" and r.get("onset_sha256"):
                by_s.setdefault(r["scenario_id"], set()).add(r["onset_sha256"])
        return {
            "checked_scenarios": len(by_s),
            "all_identical": all(len(v) == 1 for v in by_s.values()),
        }

    write_csv(out_dir / "p3_m1_primary.csv", m1_pri)
    write_csv(out_dir / "p3_m1_gr86.csv", m1_gr86)
    write_csv(out_dir / "p3_m2_paired_7dof.csv", m2_results)
    write_csv(out_dir / "p3_mismatch_and_ekf.csv", mm_rows + ekf_rows)

    save_p3_plots(out_dir, m1_pri, m1_gr86, m2_results, mm_rows, ekf_rows, rep_series)

    summary = {
        "schema": "course-p3-dual-model-benchmark-v1",
        "controller_version": CONTROLLER_VERSION,
        "frozen_params": manifest["frozen_params"],
        "runtime": runtime_fingerprint(),
        "wall_time_s": round(elapsed_s, 2),
        "record_counts": {
            "m1_primary": len(m1_pri),
            "m1_gr86_held_out": len(m1_gr86),
            "m2_paired_held_out": len(m2_results),
            "m1_mismatch": len(mm_rows),
            "m1_ekf_isolation": len(ekf_rows),
            "total": len(m1_results) + len(m2_results),
        },
        "onset_hash_check": {
            "m1_primary": _check_onset(m1_pri),
            "m1_gr86": _check_onset(m1_gr86),
        },
        "stats_m1_primary_all": compute_paired_stats(m1_pri),
        "stats_m1_primary_held_out": compute_paired_stats(m1_pri, split_filter="held_out"),
        "stats_m1_gr86_held_out": compute_paired_stats(m1_gr86, split_filter="held_out"),
        "stats_m2_paired_held_out": compute_paired_stats(m2_results, split_filter="held_out"),
        "mismatch_rows": mm_rows,
        "ekf_isolation_rows": ekf_rows,
        "numerical_failures": [r for r in m1_results + m2_results if r["outcome_category"] == "numerical_failure"],
        "timeouts": [r for r in m1_results + m2_results if r["reason"] == "time_limit"],
    }
    (out_dir / "p3_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
        encoding="utf-8",
    )
    print(json.dumps({
        "output": str(out_dir),
        "wall_time_s": round(elapsed_s, 2),
        "record_counts": summary["record_counts"],
        "onset_hash_check": summary["onset_hash_check"],
    }, ensure_ascii=False))


if __name__ == "__main__":
    main()
