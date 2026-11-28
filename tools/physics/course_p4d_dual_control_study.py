"""课程 P4-D.3：双重控制（Dual Control）/ 激励饥饿结构性矛盾验证与 6 类工程缓解策略权衡。

基于 P4-C.6 定点缺陷修复后的正式 src/ 模块（零修改任何 src/ 物理内核与默认参数），
在 M2 独立 7-DOF CarSim Pac52_101.par 平台上开展两组紧扣控制理论的正式对照：
- Part A（结构性激励饥饿验证）：
  1. 旁观对照：在 F5_E2_mudrop（75/R80, 0.90→0.30）上，令同一 P4-B 观测器分别旁观
     D_v4_truth 轨迹与 B_ABS 轨迹，量化高稳定性闭环对滑移激励与可观性的压制效应；
  2. 低估 / 低转高附着恢复对照：在 S2_up_03_to_09（60/R80, 0.30→0.90）、
     S3_underest_dry（75/R80, 真 0.90 / 初 0.35）与 S4_underest_wet（70/R80, 真 0.60 / 初 0.25）上，
     对比 B / C / D_v3 / D_v4 的纵向可观率、终态 μ̂ 与相对同策略 truth 的停距代价。
- Part B（6 类工程缓解方案量化权衡）：
  在 F1–F4（常规 + 湿坡）、F5（75 骤降）、F6（外湿对开）、F7（内湿对开）、
  S2↑、S3↓ 与 E2_80（80 km/h 强超临界骤降）共 10 组工况上，统一对比：
  truth_D4 / blind_D4 / fixed_v4_obs / tight_eta_090 / min_mu_wheel /
  mean_mu_scalar / upward_drift_035 / probe_margin_008。

落盘至 logs/course-p4-final/：
- p4d_dual_control_summary.json
- p4d_dual_control.csv
- 05_p4d_dual_control_tradeoff.png
"""

from __future__ import annotations

import csv
import json
import math
import sys
from concurrent.futures import ProcessPoolExecutor, as_completed
from dataclasses import replace
from pathlib import Path
from time import perf_counter

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))
if str(ROOT / "tools" / "physics") not in sys.path:
    sys.path.insert(0, str(ROOT / "tools" / "physics"))

from course_p2v_external_validation import (
    CARSIM_DATA,
    pacejka52_combined_iso,
    parse_carsim_pac52,
)
from course_p4d_deep_eval import FEEDBACK_CASES

from chassis_controllers import (
    DEFAULT_CONTROLLER_PARAMS,
    V4_CONTROLLER_PARAMS,
    ABSSlipLimiter,
    ControllerInput,
    ControllerParams,
    allocate_coordinated_d,
    allocate_non_coordinated_c,
    compute_2dof_reference,
    compute_dyc_desired_moment,
    wheel_brake_capacities,
    wheel_positions_iso,
    wheel_yaw_lever_arms_iso,
)
from lab_state_estimator import (
    AutomotiveSensorConfig,
    AutomotiveSensorModel,
    LabEstimatorParams,
    LabStateEstimator,
)
from tire_pacejka52 import CARSIM_PAC52_101, PAC52_ANISOTROPY_RATIO, PAC52_NOMINAL_MU
from vehicle_designs import vehicle_design
from vehicle_state import FIXED_DT

G = 9.81
OUT_DIR = ROOT / "logs" / "course-p4-final"
MAX_WORKERS = 12


def configure_matplotlib() -> None:
    plt.rcParams["font.sans-serif"] = ["DengXian", "Microsoft YaHei", "DejaVu Sans"]
    plt.rcParams["axes.unicode_minus"] = False
    plt.rcParams["figure.dpi"] = 160


# Part A：低估 / 低转高附着恢复工况
PART_A_RECOVERY_CASES: tuple[dict, ...] = (
    {
        "case_id": "S2_up_03_to_09",
        "short_label": "S2↑ 低转高\n(0.30→0.90)",
        "speed_kph": 60.0,
        "radius_m": 80.0,
        "mu_init": 0.30,
        "mu_step_to": 0.90,
        "mu_step_delay_s": 0.30,
        "obs_mu_init": 0.30,
        "blind_mu": 0.30,
        "brake_demand": 1.0,
    },
    {
        "case_id": "S3_underest_dry",
        "short_label": "S3↓ 干路低估\n(真0.90/初0.35)",
        "speed_kph": 75.0,
        "radius_m": 80.0,
        "mu_init": 0.90,
        "obs_mu_init": 0.35,
        "blind_mu": 0.35,
        "brake_demand": 1.0,
    },
    {
        "case_id": "S4_underest_wet",
        "short_label": "S4↓ 湿路低估\n(真0.60/初0.25)",
        "speed_kph": 70.0,
        "radius_m": 80.0,
        "mu_init": 0.60,
        "obs_mu_init": 0.25,
        "blind_mu": 0.25,
        "brake_demand": 1.0,
    },
)

# Part B：10 组全工况（F1–F7 + S2↑ + S3↓ + E2_80 强超临界骤降）
PART_B_CASES: tuple[dict, ...] = (
    *[
        {
            "case_id": fc["case_id"],
            "short_label": fc["case_id"].split("_")[0],
            "speed_kph": fc["speed_kph"],
            "radius_m": fc["radius_m"],
            "mu_init": fc["mu_init"],
            "brake_demand": fc["brake_demand"],
            "downhill_grade_pct": fc.get("downhill_grade_pct", 0.0),
            "mu_step_to": fc.get("mu_drop_to"),
            "mu_step_delay_s": fc.get("mu_drop_delay_s", 0.15),
            "split_outer_mu": fc.get("split_outer_mu"),
            "split_inner_mu": fc.get("split_inner_mu"),
            "obs_mu_init": fc["blind_mu"],
            "blind_mu": fc["blind_mu"],
        }
        for fc in FEEDBACK_CASES
    ],
    PART_A_RECOVERY_CASES[0],
    PART_A_RECOVERY_CASES[1],
    {
        "case_id": "E2_80_supercrit_mudrop",
        "short_label": "E2_80",
        "speed_kph": 80.0,
        "radius_m": 80.0,
        "mu_init": 0.90,
        "mu_step_to": 0.30,
        "mu_step_delay_s": 0.15,
        "obs_mu_init": 0.90,
        "blind_mu": 0.90,
        "brake_demand": 1.0,
    },
)

# Part B：8 类对比方案（6 类工程缓解方案 + truth/blind 上下界）
MITIGATION_VARIANTS: tuple[tuple[str, str, str], ...] = (
    ("truth_D4", "truth_D4\n(理想上限)", "#0F766E"),
    ("blind_D4", "blind_D4\n(锁标称μ)", "#64748B"),
    ("fixed_v4_obs", "fixed_v4_obs\n(正式修复基线)", "#1D4ED8"),
    ("tight_eta_090", "tight_eta_090\n(收紧η=0.90)", "#DC2626"),
    ("min_mu_wheel", "min_mu_wheel\n(四轮取min μ̂)", "#EA580C"),
    ("mean_mu_scalar", "mean_mu_scalar\n(标量均值μ̄̂)", "#7C3AED"),
    ("upward_drift_035", "upward_drift_035\n(无激励+0.35/s)", "#0284C7"),
    ("probe_margin_008", "probe_margin_008\n(前馈+0.08裕度)", "#059669"),
)


def _wheel_brake_max_torques(cfg) -> np.ndarray:
    t_tot = float(cfg.brake_torque)
    fs = float(cfg.front_brake_share)
    return np.array([0.5 * t_tot * fs, 0.5 * t_tot * fs, 0.5 * t_tot * (1.0 - fs), 0.5 * t_tot * (1.0 - fs)], dtype=float)


def run_m2_dual_control_case(job: dict) -> dict:
    """在 M2 CarSim Pac52 7-DOF 上执行单个双重控制 / 缓解策略对照任务（支持旁观观测器）。"""
    pac52 = job["pac52"]
    speed_kph = float(job["speed_kph"])
    radius_m = float(job["radius_m"])
    mu_init = float(job["mu_init"])
    brake_demand = float(job.get("brake_demand", 1.0))
    strategy = str(job["strategy"])  # B / C / D_v3 / D_v4
    fb_source = str(job["feedback_source"])  # truth / blind / observer
    variant = str(job.get("variant", "baseline"))
    downhill_grade_pct = float(job.get("downhill_grade_pct", 0.0))
    mu_step_to = job.get("mu_step_to")
    mu_step_delay_s = float(job.get("mu_step_delay_s", 0.15))
    split_outer_mu = job.get("split_outer_mu")
    split_inner_mu = job.get("split_inner_mu")
    obs_mu_init = float(job.get("obs_mu_init", mu_init))
    blind_mu = float(job.get("blind_mu", mu_init))
    seed = int(job.get("seed", 42))
    run_passive_observer = bool(job.get("run_passive_observer", False))

    cfg = vehicle_design("reference-rwd").config
    cfg_p52 = replace(cfg, tire_model="pacejka52")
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
    t_max = _wheel_brake_max_torques(cfg)
    tau_b = float(cfg.braking.response_time)
    f_cap = wheel_brake_capacities(cfg)
    grade_rad = math.atan(downhill_grade_pct / 100.0) if downhill_grade_pct > 0.0 else 0.0
    sin_th, cos_th = math.sin(grade_rad), math.cos(grade_rad)

    params: ControllerParams = (
        replace(V4_CONTROLLER_PARAMS, ellipse_anisotropy_override=PAC52_ANISOTROPY_RATIO)
        if strategy == "D_v4"
        else DEFAULT_CONTROLLER_PARAMS
    )
    if variant == "tight_eta_090":
        params = replace(params, coord_friction_margin=0.90)

    def wheel_loads(ax_val: float, ay_val: float, use_grade: bool) -> np.ndarray:
        c_g = cos_th if use_grade else 1.0
        s_g = sin_th if use_grade else 0.0
        w_tot = m * G * c_g
        fz_f = max(0.0, min(w_tot, w_tot * float(cfg.front_weight_share) + m * hg * (G * s_g - ax_val) / L))
        fz_r = w_tot - fz_f
        df = m * hg * ay_val * roll_f / tf
        dr = m * hg * ay_val * (1.0 - roll_f) / tr
        return np.array([
            max(50.0, 0.5 * fz_f - df),
            max(50.0, 0.5 * fz_f + df),
            max(50.0, 0.5 * fz_r - dr),
            max(50.0, 0.5 * fz_r + dr),
        ])

    def eval_forces(u, v, r, omegas, delta, ax_prev, ay_prev, mu_w, use_grade):
        fzs = wheel_loads(ax_prev, ay_prev, use_grade)
        steers = (delta, delta, 0.0, 0.0)
        fxs, fys, kappas = np.zeros(4), np.zeros(4), np.zeros(4)
        for i in range(4):
            xi, yi = positions[i]
            di = steers[i]
            vx_b, vy_b = u - r * yi, v + r * xi
            cd, sd = math.cos(di), math.sin(di)
            vx_w, vy_w = vx_b * cd + vy_b * sd, -vx_b * sd + vy_b * cd
            denom = max(abs(vx_w), 1.0)
            kap = max(-1.0, min(1.0, (r_w * omegas[i] - vx_w) / denom))
            alp = math.atan2(vy_w, denom)
            fx_i, fy_i = pacejka52_combined_iso(kap, alp, fzs[i], pac52, mu_scale=mu_w[i] / PAC52_NOMINAL_MU)
            fxs[i], fys[i], kappas[i] = fx_i, fy_i, kap
        return fxs, fys, fzs, kappas, steers

    # 1. 稳态右转定圆预平衡
    u_target = speed_kph / 3.6
    r_target = -u_target / radius_m
    delta_ss = -L / radius_m
    u, v, r = u_target, 0.0, r_target
    omegas = np.full(4, u_target / r_w)
    ax, ay = 0.0, u_target * r_target
    mu_init_4 = (mu_init,) * 4
    for _ in range(400):
        fxs, fys, _, _, steers = eval_forces(u, v, r, omegas, delta_ss, ax, ay, mu_init_4, False)
        fx_b = sum(fxs[i] * math.cos(steers[i]) - fys[i] * math.sin(steers[i]) for i in range(4))
        fy_b = sum(fxs[i] * math.sin(steers[i]) + fys[i] * math.cos(steers[i]) for i in range(4))
        mz_b = sum(
            positions[i][0] * (fxs[i] * math.sin(steers[i]) + fys[i] * math.cos(steers[i]))
            - positions[i][1] * (fxs[i] * math.cos(steers[i]) - fys[i] * math.sin(steers[i]))
            for i in range(4)
        )
        t_drv = max(0.0, min(1800.0, 220.0 * (u_target - u) - 0.5 * fx_b * r_w))
        delta_ss = max(-0.45, min(-0.005, delta_ss + 0.04 * (r_target - r) * FIXED_DT))
        u += (fx_b / m + r * v + 2.0 * (u_target - u)) * FIXED_DT
        v += (fy_b / m - r * u) * FIXED_DT
        r += (mz_b / iz) * FIXED_DT
        for i in range(4):
            omegas[i] = max(0.0, omegas[i] + (((0.5 * t_drv if i >= 2 else 0.0) - r_w * fxs[i]) / i_w) * FIXED_DT)
        ax, ay = fx_b / m, fy_b / m

    # 2. 制动闭环段（可叠加旁观观测器）
    abs_lim = ABSSlipLimiter(params)
    yaw_int = 0.0
    prev_beta = math.atan2(v, max(abs(u), 1.0))
    pressures = np.zeros(4)
    p_cmd_prev = (0.0,) * 4
    dist = 0.0
    t_b = 0.0
    reason = "time_limit"

    use_obs_ctrl = fb_source == "observer"
    need_obs = use_obs_ctrl or run_passive_observer
    obs_nom = replace(cfg, tire_model="isotropic_circle", road_friction=obs_mu_init)
    sensor_model = AutomotiveSensorModel(obs_nom, AutomotiveSensorConfig(enabled=True), seed=seed) if need_obs else None
    estimator = LabStateEstimator(obs_nom, LabEstimatorParams(mu_init=obs_mu_init)) if need_obs else None
    if need_obs:
        om0 = tuple(float(x) for x in omegas)
        sensor_model.reset(om0)
        estimator.reset(u0_mps=u, v0_mps=v, r0_radps=r, mu_init=obs_mu_init, initial_omegas=om0)

    valid_betas: list[float] = []
    yaw_errs: list[float] = []
    mu_err_sq: list[float] = []
    mu_mean_hist: list[float] = []
    long_obs_hits = 0
    any_obs_hits = 0
    obs_total_wheel_steps = 0
    sub_dt = FIXED_DT / 4.0
    max_s = 22.0
    ax_sens, ay_sens = ax, ay

    for _step_idx in range(int(max_s / FIXED_DT)):
        spd = math.hypot(u, v)
        if spd <= 0.15:
            reason = "stopped"
            break

        if mu_step_to is not None and t_b >= mu_step_delay_s:
            mu_plant_4 = (float(mu_step_to),) * 4
        elif split_outer_mu is not None and split_inner_mu is not None:
            mu_plant_4 = (float(split_outer_mu), float(split_inner_mu), float(split_outer_mu), float(split_inner_mu))
        else:
            mu_plant_4 = mu_init_4

        fxs, fys, fzs, kappas, steers = eval_forces(u, v, r, omegas, delta_ss, ax, ay, mu_plant_4, True)
        beta_true = math.atan2(v, max(abs(u), 1.0)) if spd > 1.0 else 0.0

        est = None
        if need_obs:
            # 传入 4 子步步长平均加速度（抗混叠），消除低速显式子步奇偶振荡对 120 Hz IMU 采样的伪影
            meas = sensor_model.sample_raw(
                ax_true_iso=ax_sens,
                ay_true_iso=ay_sens,
                yaw_rate_true_iso=r,
                delta_true_iso_rad=delta_ss,
                wheel_steer_true_iso_rad=steers,
                wheel_omega_true=tuple(float(x) for x in omegas),
                brake_cmd_pressures=p_cmd_prev,
                dt=FIXED_DT,
            )
            est = estimator.step(meas, FIXED_DT)

            # 缓解策略：无激励区温和向上漂移（+0.35/s，仅在脚本层作用于未激励轮参数）
            if variant == "upward_drift_035" and brake_demand > 0.1 and est.speed_mps >= estimator.p.min_speed_for_mu_id_mps:
                for i in range(4):
                    if est.wheel_observability[i] < 0.05:
                        estimator.mu_w[i] = min(estimator.p.mu_max, float(estimator.mu_w[i]) + 0.35 * FIXED_DT)
                mu_drifted = tuple(float(x) for x in estimator.mu_w)
                est = replace(est, mu_wheels=mu_drifted, mu_mean=float(np.mean(mu_drifted)))

            if spd >= 2.0:
                mu_mean_hist.append(float(est.mu_mean))
                for i in range(4):
                    mu_err_sq.append((float(est.mu_wheels[i]) - float(mu_plant_4[i])) ** 2)
                    obs_total_wheel_steps += 1
                    obs_i = float(est.wheel_observability[i])
                    if obs_i > 0.05:
                        any_obs_hits += 1
                    # 纵向可观判据：制动转矩充足且触发通道 A（下界抬升，obs=1.0）或通道 B（纵向滑移 >= 0.045 反演）
                    tb_i = float(estimator._tb_filt[i])
                    if tb_i >= estimator.p.min_brake_torque_for_id_nm and (
                        obs_i >= 0.99 or (obs_i > 0.05 and abs(float(est.wheel_kappa[i])) >= estimator.p.min_slip_for_down_id)
                    ):
                        long_obs_hits += 1

        if use_obs_ctrl:
            raw_mu_w = tuple(float(x) for x in est.mu_wheels)
            if variant == "min_mu_wheel":
                m_min = min(raw_mu_w)
                ctrl_mu_w = (m_min,) * 4
                ctrl_mu_s = m_min
            elif variant == "mean_mu_scalar":
                m_avg = float(est.mu_mean)
                ctrl_mu_w = (m_avg,) * 4
                ctrl_mu_s = m_avg
            elif variant == "probe_margin_008":
                ctrl_mu_w = tuple(min(estimator.p.mu_max, m_i + 0.08) for m_i in raw_mu_w)
                ctrl_mu_s = float(np.mean(ctrl_mu_w))
            else:
                ctrl_mu_w = raw_mu_w
                ctrl_mu_s = float(est.mu_mean)

            inp = ControllerInput(
                feedback_source="observer",
                uses_ideal_tire_force_truth=False,
                u_mps=est.u_mps,
                v_mps=est.v_mps,
                speed_mps=est.speed_mps,
                r_radps=est.r_radps,
                beta_rad=est.beta_rad,
                ax_mps2=est.ax_mps2,
                ay_mps2=est.ay_mps2,
                delta_rad=est.delta_rad,
                mu_est=ctrl_mu_s,
                wheel_omega=est.wheel_omega_radps,
                wheel_kappa=est.wheel_kappa,
                wheel_fz=est.wheel_fz_N,
                wheel_fy=est.wheel_fy_N,
                wheel_steer_rad=est.wheel_steer_rad,
                wheel_mu=ctrl_mu_w if strategy == "D_v4" else (ctrl_mu_s,) * 4,
            )
            nom_now = replace(cfg_p52, road_friction=ctrl_mu_s)
        else:
            if fb_source == "truth":
                mu_ctrl_4 = mu_plant_4
                mu_ctrl_s = float(np.mean(mu_plant_4))
            else:
                mu_ctrl_4 = (blind_mu,) * 4
                mu_ctrl_s = blind_mu
            inp = ControllerInput(
                feedback_source=fb_source,
                uses_ideal_tire_force_truth=True,
                u_mps=u,
                v_mps=v,
                speed_mps=spd,
                r_radps=r,
                beta_rad=beta_true,
                ax_mps2=ax,
                ay_mps2=ay,
                delta_rad=delta_ss,
                mu_est=mu_ctrl_s,
                wheel_omega=tuple(float(x) for x in omegas),
                wheel_kappa=tuple(float(k) for k in kappas),
                wheel_fz=tuple(float(z) for z in fzs),
                wheel_fy=tuple(float(y) for y in fys),
                wheel_steer_rad=steers,
                wheel_mu=mu_ctrl_4 if strategy == "D_v4" else (mu_ctrl_s,) * 4,
            )
            nom_now = replace(cfg_p52, road_friction=mu_ctrl_s)

        if strategy == "B":
            u_abs, _, _ = abs_lim.step(inp.wheel_kappa, inp.speed_mps, inp.mu_est, FIXED_DT)
            p_cmd = tuple(min(brake_demand, float(u_abs[i])) for i in range(4))
        else:
            r_ref, _, _ = compute_2dof_reference(inp, nom_now, params)
            mz_des, yaw_err, _, yaw_int = compute_dyc_desired_moment(inp, r_ref, yaw_int, prev_beta, FIXED_DT, params)
            prev_beta = inp.beta_rad
            abs_mu = inp.wheel_mu if (strategy == "D_v4" and inp.wheel_mu is not None) else inp.mu_est
            u_abs, _, _ = abs_lim.step(inp.wheel_kappa, inp.speed_mps, abs_mu, FIXED_DT)
            arms = wheel_yaw_lever_arms_iso(nom_now, inp.wheel_steer_rad)
            if strategy == "C":
                alloc = allocate_non_coordinated_c(brake_demand, mz_des, f_cap, arms, u_abs)
            else:
                alloc = allocate_coordinated_d(
                    brake_demand, mz_des, inp, nom_now, f_cap, arms, u_abs, params, yaw_err_radps=yaw_err
                )
            p_cmd = alloc["pressures"]

        p_cmd_prev = p_cmd
        alpha_b = 1.0 - math.exp(-FIXED_DT / tau_b) if tau_b > 0 else 1.0
        pressures = pressures + alpha_b * (np.asarray(p_cmd) - pressures)
        torques = pressures * t_max

        ax_sub_sum, ay_sub_sum = 0.0, 0.0
        for _ in range(4):
            fxs, fys, fzs, kappas, steers = eval_forces(u, v, r, omegas, delta_ss, ax, ay, mu_plant_4, True)
            fx_b = sum(fxs[i] * math.cos(steers[i]) - fys[i] * math.sin(steers[i]) for i in range(4))
            fy_b = sum(fxs[i] * math.sin(steers[i]) + fys[i] * math.cos(steers[i]) for i in range(4))
            mz_b = sum(
                positions[i][0] * (fxs[i] * math.sin(steers[i]) + fys[i] * math.cos(steers[i]))
                - positions[i][1] * (fxs[i] * math.cos(steers[i]) - fys[i] * math.sin(steers[i]))
                for i in range(4)
            )
            ax = fx_b / m + G * sin_th
            ay = fy_b / m
            ax_sub_sum += ax
            ay_sub_sum += ay
            u_new = max(0.0, u + (ax + r * v) * sub_dt)
            v_new = v + (ay - r * u) * sub_dt
            r_new = r + (mz_b / iz) * sub_dt
            for i in range(4):
                tb_eff = torques[i] if omegas[i] > 0.05 else min(torques[i], max(0.0, -r_w * fxs[i]))
                omegas[i] = max(0.0, omegas[i] + ((-tb_eff - r_w * fxs[i]) / i_w) * sub_dt)
            dist += math.hypot(u, v) * sub_dt
            u, v, r = u_new, v_new, r_new
        ax_sens = 0.25 * ax_sub_sum
        ay_sens = 0.25 * ay_sub_sum

        t_b += FIXED_DT
        spd_now = math.hypot(u, v)
        beta_deg_now = math.degrees(math.atan2(v, max(abs(u), 1.0))) if spd_now > 1.0 else 0.0
        if spd_now >= 2.0:
            valid_betas.append(abs(beta_deg_now))
            r_ref_eval, _, _ = compute_2dof_reference(
                ControllerInput(
                    feedback_source="truth",
                    uses_ideal_tire_force_truth=True,
                    u_mps=u,
                    v_mps=v,
                    speed_mps=spd_now,
                    r_radps=r,
                    beta_rad=0.0,
                    ax_mps2=ax,
                    ay_mps2=ay,
                    delta_rad=delta_ss,
                    mu_est=float(np.mean(mu_plant_4)),
                    wheel_omega=(0.0,) * 4,
                    wheel_kappa=(0.0,) * 4,
                    wheel_fz=(0.0,) * 4,
                    wheel_fy=(0.0,) * 4,
                    wheel_steer_rad=steers,
                ),
                replace(cfg_p52, road_friction=float(np.mean(mu_plant_4))),
                DEFAULT_CONTROLLER_PARAMS,
            )
            yaw_errs.append(abs(r - r_ref_eval))

    peak_b = max(valid_betas) if valid_betas else 0.0
    mu_end = float(np.mean(mu_mean_hist[-max(1, len(mu_mean_hist) // 8) :])) if mu_mean_hist else None
    mu_rmse = math.sqrt(sum(mu_err_sq) / len(mu_err_sq)) if mu_err_sq else None
    long_obs_pct = (100.0 * long_obs_hits / obs_total_wheel_steps) if obs_total_wheel_steps > 0 else None
    any_obs_pct = (100.0 * any_obs_hits / obs_total_wheel_steps) if obs_total_wheel_steps > 0 else None

    return {
        "part": job["part"],
        "case_id": job["case_id"],
        "strategy": strategy,
        "feedback_source": fb_source,
        "variant": variant,
        "reason": reason,
        "physical_instability": bool(peak_b >= 15.0),
        "stopping_m": round(dist, 3) if reason == "stopped" else None,
        "end_dist_m": round(dist, 3),
        "brake_time_s": round(t_b, 3),
        "valid_peak_beta_deg": round(peak_b, 3),
        "yaw_rmse_radps": round(math.sqrt(sum(e * e for e in yaw_errs) / len(yaw_errs)), 5) if yaw_errs else 0.0,
        "long_obs_rate_pct": round(long_obs_pct, 2) if long_obs_pct is not None else None,
        "any_obs_rate_pct": round(any_obs_pct, 2) if any_obs_pct is not None else None,
        "mu_end": round(mu_end, 4) if mu_end is not None else None,
        "mu_rmse": round(mu_rmse, 4) if mu_rmse is not None else None,
    }


def plot_05_dual_control_tradeoff(
    part_a_bystander: list[dict],
    part_a_recovery: list[dict],
    part_b_rows: list[dict],
) -> None:
    configure_matplotlib()
    fig, axes = plt.subplots(2, 2, figsize=(17.6, 10.4))
    fig.suptitle(
        "P4-D.3 双重控制（Dual Control）/ 激励饥饿结构性矛盾验证与 6 类工程缓解方案权衡（M2 CarSim Pac5.2）",
        fontsize=13.2,
        fontweight="bold",
        y=0.985,
    )

    # ---- 子图 (a)：Part A 纵向可观率对比（低估/低转高 + F5 旁观对照） ----
    ax = axes[0, 0]
    rec_ids = [c["case_id"] for c in PART_A_RECOVERY_CASES]
    rec_lbls = [c["short_label"] for c in PART_A_RECOVERY_CASES]
    strats_a = [
        ("B", "B 单独 ABS", "#F59E0B"),
        ("C", "C 非协调", "#DC2626"),
        ("D_v3", "D_v3.0 正圆", "#0F766E"),
        ("D_v4", "D_v4.0 软椭圆", "#1D4ED8"),
    ]
    lkp_a = {(r["case_id"], r["strategy"], r["feedback_source"]): r for r in part_a_recovery}
    x_a = np.arange(len(rec_ids))
    w_a = 0.19
    for idx_s, (st, lbl, col) in enumerate(strats_a):
        vals = [(lkp_a.get((cid, st, "observer")) or {}).get("long_obs_rate_pct", 0.0) or 0.0 for cid in rec_ids]
        bars = ax.bar(x_a + (idx_s - 1.5) * w_a, vals, w_a, color=col, alpha=0.90, label=lbl)
        for bar, v in zip(bars, vals, strict=True):
            ax.text(bar.get_x() + bar.get_width() / 2, v + 1.0, f"{v:.1f}%", ha="center", va="bottom", fontsize=7.2)

    # 旁观对照注记卡片（F5_E2_mudrop：同一观测器旁观 B_ABS 轨迹 vs D_v4_truth 轨迹）
    by_map = {r["variant"]: r for r in part_a_bystander}
    b_by = by_map.get("bystander_B_ABS", {})
    d_by = by_map.get("bystander_D_v4_truth", {})
    by_note = (
        "F5 骤降旁观对照（同一观测器）：\n"
        f"• B_ABS 轨迹：纵向可观 {b_by.get('long_obs_rate_pct', 0):.1f}%，终态 $\\hat{{\\mu}}$={b_by.get('mu_end', 0):.3f}，RMSE={b_by.get('mu_rmse', 0):.3f}\n"
        f"• D_v4_truth 轨迹：纵向可观 {d_by.get('long_obs_rate_pct', 0):.1f}%，终态 $\\hat{{\\mu}}$={d_by.get('mu_end', 0):.3f}，RMSE={d_by.get('mu_rmse', 0):.3f}"
    )
    ax.text(
        0.985,
        0.96,
        by_note,
        transform=ax.transAxes,
        ha="right",
        va="top",
        fontsize=7.8,
        bbox={"boxstyle": "round,pad=0.4", "facecolor": "#F8FAFC", "edgecolor": "#CBD5E1", "alpha": 0.95},
    )
    ax.set_title("(a) 结构性激励饥饿：低估/回升工况下的纵向可观率", fontweight="bold", fontsize=10.6)
    ax.set_ylabel("纵向可观步占比 (%)")
    ax.set_xticks(x_a)
    ax.set_xticklabels(rec_lbls, fontsize=8.4)
    ax.set_ylim(0, 118.0)
    ax.grid(axis="y", alpha=0.25)
    ax.legend(fontsize=8.0, ncol=2, frameon=True, facecolor="white", edgecolor="#E2E8F0", loc="upper left")

    # ---- 子图 (b)：Part A 相对同策略 truth 的停距代价 + 终态 μ̂ 标注 ----
    ax = axes[0, 1]
    pen_max = 10.0
    for idx_s, (st, lbl, col) in enumerate(strats_a):
        pens = []
        mu_ends = []
        for cid in rec_ids:
            r_obs = lkp_a.get((cid, st, "observer")) or {}
            r_tru = lkp_a.get((cid, st, "truth")) or {}
            s_o = r_obs.get("stopping_m")
            s_t = r_tru.get("stopping_m")
            pen = (s_o - s_t) if (s_o is not None and s_t is not None) else 0.0
            pens.append(pen)
            mu_ends.append(r_obs.get("mu_end"))
            pen_max = max(pen_max, pen)
        bars = ax.bar(x_a + (idx_s - 1.5) * w_a, pens, w_a, color=col, alpha=0.90, label=lbl)
        for bar, p_val, m_val in zip(bars, pens, mu_ends, strict=True):
            y_pos = max(p_val, 0.0) + 0.8
            m_txt = f"\n$\\hat{{\\mu}}$={m_val:.2f}" if m_val is not None else ""
            ax.text(
                bar.get_x() + bar.get_width() / 2,
                y_pos,
                f"{p_val:+.1f}m{m_txt}",
                ha="center",
                va="bottom",
                fontsize=6.7,
            )
    ax.axhline(0.0, color="#334155", lw=0.9)
    ax.set_title(r"(b) 激励饥饿代价：相对同策略 truth 的停距增量与终态 $\hat{\mu}$", fontweight="bold", fontsize=10.6)
    ax.set_ylabel(r"相对同策略 truth 停距增量 $\Delta d$ (m)")
    ax.set_xticks(x_a)
    ax.set_xticklabels(rec_lbls, fontsize=8.4)
    ax.set_ylim(-5.0, pen_max * 1.32)
    ax.grid(axis="y", alpha=0.25)
    ax.legend(fontsize=8.0, ncol=2, frameon=True, facecolor="white", edgecolor="#E2E8F0", loc="upper left")

    # ---- 子图 (c)：Part B 8 类方案在 5 个代表工况（F5/F6/F7/S3↓/E2_80）上的停距对比 ----
    ax = axes[1, 0]
    key_cids = [
        ("F5_E2_mudrop_09_to_03", "F5\n75骤降"),
        ("F6_E3_split_outer_wet", "F6\n外湿对开"),
        ("F7_E3_split_inner_wet", "F7\n内湿对开"),
        ("S3_underest_dry", "S3↓\n干路低估"),
        ("E2_80_supercrit_mudrop", "E2_80\n80超临界"),
    ]
    lkp_b = {(r["case_id"], r["variant"]): r for r in part_b_rows}
    xc = np.arange(len(key_cids))
    n_var = len(MITIGATION_VARIANTS)
    wc = 0.82 / n_var
    cap_y = 185.0
    for idx_v, (vid, vlbl, col) in enumerate(MITIGATION_VARIANTS):
        vals = []
        raw_rows = []
        for cid, _ in key_cids:
            rr = lkp_b.get((cid, vid)) or {}
            raw_rows.append(rr)
            sm = rr.get("stopping_m")
            vals.append(min(cap_y, sm) if sm is not None else cap_y)
        bars = ax.bar(xc + (idx_v - (n_var - 1) / 2.0) * wc, vals, wc * 0.94, color=col, alpha=0.90, label=vlbl.split("\n")[0])
        for bar, rr in zip(bars, raw_rows, strict=True):
            sm = rr.get("stopping_m")
            if sm is None:
                ax.text(bar.get_x() + bar.get_width() / 2, cap_y + 2.0, "TL", ha="center", va="bottom", fontsize=6.4, color="#B91C1C", fontweight="bold")
            elif sm > cap_y:
                ax.text(bar.get_x() + bar.get_width() / 2, cap_y + 2.0, f"{sm:.0f}", ha="center", va="bottom", fontsize=6.2, color="#B91C1C")
            elif rr.get("physical_instability"):
                ax.text(bar.get_x() + bar.get_width() / 2, bar.get_height() + 2.0, "*", ha="center", va="bottom", fontsize=8.5, color="#B91C1C", fontweight="bold")

    ax.set_title("(c) 6 类工程缓解方案代表工况停距对比（* 标失稳，TL 标超时）", fontweight="bold", fontsize=10.4)
    ax.set_ylabel("停车距离 (m)")
    ax.set_xticks(xc)
    ax.set_xticklabels([lbl for _, lbl in key_cids], fontsize=8.3)
    ax.set_ylim(0, 158.0)
    ax.grid(axis="y", alpha=0.25)
    ax.legend(fontsize=7.5, ncol=4, frameon=True, facecolor="white", framealpha=0.92, edgecolor="#E2E8F0", loc="upper center")

    # ---- 子图 (d)：Part B 10 工况综合权衡散点图（均值停距 vs 均值峰值 |β|） ----
    ax = axes[1, 1]
    pts_x, pts_y = [], []
    # 手工精调各标签偏移，确保 8 点标注互不压字/压线/裁边
    label_offsets = {
        "truth_D4": (12, -16),
        "blind_D4": (12, 8),
        "probe_margin_008": (-26, 22),
        "upward_drift_035": (-118, -14),
        "mean_mu_scalar": (-70, -48),
        "fixed_v4_obs": (14, 24),
        "tight_eta_090": (14, -4),
        "min_mu_wheel": (-30, -44),
    }
    markers = {
        "truth_D4": "*",
        "blind_D4": "X",
        "fixed_v4_obs": "o",
        "tight_eta_090": "v",
        "min_mu_wheel": "s",
        "mean_mu_scalar": "D",
        "upward_drift_035": "^",
        "probe_margin_008": "P",
    }
    for vid, vlbl, col in MITIGATION_VARIANTS:
        sub = [r for r in part_b_rows if r["variant"] == vid]
        stopped_d = [r["stopping_m"] for r in sub if r["stopping_m"] is not None]
        mean_d = float(np.mean(stopped_d)) if stopped_d else 0.0
        mean_b = float(np.mean([r["valid_peak_beta_deg"] for r in sub]))
        instab_n = sum(1 for r in sub if r["physical_instability"])
        tl_n = sum(1 for r in sub if r["reason"] != "stopped")
        e2_80_row = lkp_b.get(("E2_80_supercrit_mudrop", vid)) or {}
        e2_80_b = e2_80_row.get("valid_peak_beta_deg", 0.0)

        pts_x.append(mean_d)
        pts_y.append(mean_b)
        sz = 190 if vid in ("truth_D4", "fixed_v4_obs") else 125
        ax.scatter(mean_d, mean_b, s=sz, color=col, marker=markers[vid], edgecolor="white", lw=1.0, zorder=5)
        ox, oy = label_offsets[vid]
        extra = f", 失稳{instab_n}" if instab_n > 0 else ", 0失稳"
        if tl_n > 0:
            extra += f", TL{tl_n}"
        tag = f"{vid}\n({mean_d:.1f}m, $|\\bar{{\\beta}}|$={mean_b:.1f}°, E2_80={e2_80_b:.1f}°{extra})"
        ax.annotate(
            tag,
            xy=(mean_d, mean_b),
            xytext=(ox, oy),
            textcoords="offset points",
            fontsize=7.3,
            fontweight="bold" if vid in ("fixed_v4_obs", "truth_D4", "probe_margin_008") else "normal",
            color=col,
            bbox={"boxstyle": "round,pad=0.2", "facecolor": "white", "edgecolor": "none", "alpha": 0.80},
            arrowprops={"arrowstyle": "-", "color": col, "alpha": 0.55, "lw": 0.9},
        )

    ax.set_title(r"(d) 全 10 工况综合权衡：均值停距 vs 均值峰值 $|\beta|$（含 E2_80 超临界检验）", fontweight="bold", fontsize=10.4)
    ax.set_xlabel("全 10 工况正常停车均值停距 (m)  ← 越短越好")
    ax.set_ylabel(r"全 10 工况均值峰值 $|\beta|$ (deg)  ← 越稳越好")
    if pts_x and pts_y:
        xsp = max(pts_x) - min(pts_x)
        ysp = max(pts_y) - min(pts_y)
        ax.set_xlim(min(pts_x) - max(xsp * 0.44, 6.0), max(pts_x) + max(xsp * 0.72, 10.0))
        ax.set_ylim(max(0.0, min(pts_y) - max(ysp * 0.28, 0.8)), max(pts_y) + max(ysp * 0.28, 0.9))
    ax.grid(alpha=0.25)

    plt.tight_layout(rect=(0.0, 0.0, 1.0, 0.955))
    fig.savefig(OUT_DIR / "05_p4d_dual_control_tradeoff.png", dpi=160)
    plt.close(fig)


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    pac_path = CARSIM_DATA / "Tires" / "Pacejka52" / "Pac52_101.par"
    pac52 = parse_carsim_pac52(pac_path) if pac_path.is_file() else dict(CARSIM_PAC52_101)

    jobs: list[dict] = []

    # Part A.1：旁观对照（F5_E2_mudrop 上同一观测器旁观 D_v4_truth 轨迹 vs B_ABS 轨迹）
    f5 = next(c for c in FEEDBACK_CASES if c["case_id"] == "F5_E2_mudrop_09_to_03")
    for var_name, st, fb in (
        ("bystander_B_ABS", "B", "truth"),
        ("bystander_D_v4_truth", "D_v4", "truth"),
    ):
        jobs.append({
            "part": "A_bystander",
            "case_id": f5["case_id"],
            "speed_kph": f5["speed_kph"],
            "radius_m": f5["radius_m"],
            "mu_init": f5["mu_init"],
            "mu_step_to": f5["mu_drop_to"],
            "mu_step_delay_s": f5["mu_drop_delay_s"],
            "obs_mu_init": f5["blind_mu"],
            "blind_mu": f5["blind_mu"],
            "brake_demand": f5["brake_demand"],
            "strategy": st,
            "feedback_source": fb,
            "variant": var_name,
            "run_passive_observer": True,
            "pac52": pac52,
        })

    # Part A.2：低估 / 低转高附着恢复对照（S2↑ / S3↓ / S4↓ × B / C / D_v3 / D_v4 × observer & truth）
    for rc in PART_A_RECOVERY_CASES:
        for st in ("B", "C", "D_v3", "D_v4"):
            for fb in ("observer", "truth"):
                jobs.append({
                    "part": "A_recovery",
                    "case_id": rc["case_id"],
                    "speed_kph": rc["speed_kph"],
                    "radius_m": rc["radius_m"],
                    "mu_init": rc["mu_init"],
                    "mu_step_to": rc.get("mu_step_to"),
                    "mu_step_delay_s": rc.get("mu_step_delay_s", 0.15),
                    "obs_mu_init": rc["obs_mu_init"],
                    "blind_mu": rc["blind_mu"],
                    "brake_demand": rc["brake_demand"],
                    "strategy": st,
                    "feedback_source": fb,
                    "variant": f"{st}_{fb}",
                    "pac52": pac52,
                })

    # Part B：6 类工程缓解方案 + truth/blind 上下界（10 工况 × 8 方案）
    for bc in PART_B_CASES:
        for vid, _, _ in MITIGATION_VARIANTS:
            fb = "truth" if vid == "truth_D4" else ("blind" if vid == "blind_D4" else "observer")
            jobs.append({
                "part": "B_mitigation",
                "case_id": bc["case_id"],
                "speed_kph": bc["speed_kph"],
                "radius_m": bc["radius_m"],
                "mu_init": bc["mu_init"],
                "mu_step_to": bc.get("mu_step_to"),
                "mu_step_delay_s": bc.get("mu_step_delay_s", 0.15),
                "split_outer_mu": bc.get("split_outer_mu"),
                "split_inner_mu": bc.get("split_inner_mu"),
                "downhill_grade_pct": bc.get("downhill_grade_pct", 0.0),
                "obs_mu_init": bc["obs_mu_init"],
                "blind_mu": bc["blind_mu"],
                "brake_demand": bc["brake_demand"],
                "strategy": "D_v4",
                "feedback_source": fb,
                "variant": vid,
                "pac52": pac52,
            })

    t0 = perf_counter()
    print(f"=== P4-D.3 Dual-Control & Mitigation Study: {len(jobs)} M2 jobs ===", flush=True)
    results: list[dict] = [{}] * len(jobs)
    with ProcessPoolExecutor(max_workers=MAX_WORKERS) as pool:
        fut_map = {pool.submit(run_m2_dual_control_case, job): idx for idx, job in enumerate(jobs)}
        for fut in as_completed(fut_map):
            idx = fut_map[fut]
            results[idx] = fut.result()

    part_a_bystander = [r for r in results if r["part"] == "A_bystander"]
    part_a_recovery = [r for r in results if r["part"] == "A_recovery"]
    part_b_rows = [r for r in results if r["part"] == "B_mitigation"]

    # 汇总 Part A 低估/低转高对照（计算相对同策略 truth 停距代价）
    lkp_a = {(r["case_id"], r["strategy"], r["feedback_source"]): r for r in part_a_recovery}
    part_a_recovery_summary = []
    for rc in PART_A_RECOVERY_CASES:
        cid = rc["case_id"]
        for st in ("B", "C", "D_v3", "D_v4"):
            ro = lkp_a[(cid, st, "observer")]
            rt = lkp_a[(cid, st, "truth")]
            pen_m = round(ro["stopping_m"] - rt["stopping_m"], 3) if (ro["stopping_m"] and rt["stopping_m"]) else None
            pen_pct = round(100.0 * pen_m / rt["stopping_m"], 2) if (pen_m is not None and rt["stopping_m"]) else None
            part_a_recovery_summary.append({
                "case_id": cid,
                "strategy": st,
                "long_obs_rate_pct": ro["long_obs_rate_pct"],
                "any_obs_rate_pct": ro["any_obs_rate_pct"],
                "mu_end": ro["mu_end"],
                "mu_rmse": ro["mu_rmse"],
                "obs_stop_m": ro["stopping_m"],
                "truth_stop_m": rt["stopping_m"],
                "stop_penalty_m": pen_m,
                "stop_penalty_pct": pen_pct,
                "obs_peak_beta_deg": ro["valid_peak_beta_deg"],
                "obs_instab": ro["physical_instability"],
            })

    # 汇总 Part B 8 类方案整体表现
    part_b_summary: dict[str, dict] = {}
    f1_f7_ids = {fc["case_id"] for fc in FEEDBACK_CASES}
    for vid, _, _ in MITIGATION_VARIANTS:
        sub = [r for r in part_b_rows if r["variant"] == vid]
        sub_f7 = [r for r in sub if r["case_id"] in f1_f7_ids]
        stopped_all = [r["stopping_m"] for r in sub if r["stopping_m"] is not None]
        stopped_f7 = [r["stopping_m"] for r in sub_f7 if r["stopping_m"] is not None]
        part_b_summary[vid] = {
            "n_total": len(sub),
            "n_stopped": len(stopped_all),
            "instab_count": sum(1 for r in sub if r["physical_instability"]),
            "f1_f7_stopped": len(stopped_f7),
            "f1_f7_instab": sum(1 for r in sub_f7 if r["physical_instability"]),
            "f1_f7_mean_stop_m": round(float(np.mean(stopped_f7)), 3) if stopped_f7 else None,
            "all10_mean_stop_m": round(float(np.mean(stopped_all)), 3) if stopped_all else None,
            "all10_mean_peak_beta_deg": round(float(np.mean([r["valid_peak_beta_deg"] for r in sub])), 3),
            "all10_mean_yaw_rmse": round(float(np.mean([r["yaw_rmse_radps"] for r in sub])), 5),
            "key_cases": {
                cid: {
                    "reason": r["reason"],
                    "stopping_m": r["stopping_m"],
                    "peak_beta_deg": r["valid_peak_beta_deg"],
                    "yaw_rmse": r["yaw_rmse_radps"],
                    "instab": r["physical_instability"],
                    "mu_end": r["mu_end"],
                }
                for cid in (
                    "F5_E2_mudrop_09_to_03",
                    "F6_E3_split_outer_wet",
                    "F7_E3_split_inner_wet",
                    "S2_up_03_to_09",
                    "S3_underest_dry",
                    "E2_80_supercrit_mudrop",
                )
                for r in sub
                if r["case_id"] == cid
            },
        }

    # 写 CSV 与 JSON
    csv_fields = [
        "part", "case_id", "strategy", "feedback_source", "variant", "reason",
        "physical_instability", "stopping_m", "end_dist_m", "brake_time_s",
        "valid_peak_beta_deg", "yaw_rmse_radps", "long_obs_rate_pct",
        "any_obs_rate_pct", "mu_end", "mu_rmse",
    ]
    with (OUT_DIR / "p4d_dual_control.csv").open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=csv_fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(results)

    summary = {
        "elapsed_s": round(perf_counter() - t0, 2),
        "total_jobs": len(jobs),
        "part_a_bystander": part_a_bystander,
        "part_a_recovery_summary": part_a_recovery_summary,
        "part_b_mitigation_summary": part_b_summary,
        "all_rows": results,
    }
    (OUT_DIR / "p4d_dual_control_summary.json").write_text(
        json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8"
    )

    plot_05_dual_control_tradeoff(part_a_bystander, part_a_recovery, part_b_rows)

    brief = {k: v for k, v in summary.items() if k != "all_rows"}
    print(json.dumps(brief, indent=2, ensure_ascii=False))
    print(f"\nSaved 05_p4d_dual_control_tradeoff.png & data in {perf_counter() - t0:.2f}s")


def replot_from_saved() -> None:
    """基于已落盘的 p4d_dual_control_summary.json 快速重绘第 5 张高清实图。"""
    saved = json.loads((OUT_DIR / "p4d_dual_control_summary.json").read_text(encoding="utf-8"))
    rows = saved["all_rows"]
    plot_05_dual_control_tradeoff(
        [r for r in rows if r["part"] == "A_bystander"],
        [r for r in rows if r["part"] == "A_recovery"],
        [r for r in rows if r["part"] == "B_mitigation"],
    )
    print("Replotted 05_p4d_dual_control_tradeoff.png cleanly.")


if __name__ == "__main__":
    if "--replot-only" in sys.argv:
        replot_from_saved()
    else:
        main()
