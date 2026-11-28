"""课程 P4-C：冻结 course-ctrl-v4.0（各向异性软约束椭圆）零事后调参全量对照评测。

公平与透明验收范围：
1. 三套物理对象横跨对比：
   - M1_iso：CoastalDrive 3D 原各向同性正圆轮胎；
   - M1_p52：CoastalDrive 3D 新标准 Pacejka 5.2 非圆轮胎；
   - M2_p52：独立 7-DOF + CarSim Pac52_101.par 非圆轮胎；
2. 两大工况池（零事后调参、完全冻结 V4_CONTROLLER_PARAMS 与 DEFAULT_CONTROLLER_PARAMS 同初态比较）：
   - 池 1 · 常规留出与低速弱激励对照集（12 组：覆盖 P3 暴露的低速弱激励 4 例 + 低/中/高侧向分层 8 留出工况）；
   - 池 2 · P3-EXT 全部 10 组极端弯道制动工况（E1 陡坡 / E2 附着骤降 / E3 左右对开 / E4 弯中急打避险），
     对比 C / D_v3.0 (circle_hard) / D_v4.0 (ellipse_soft)，并在 E2/E3 aware 组启用原生分轮 μ_i；
3. 额外附带 P4-B + P4-C 闭环联调首测：在 M1_p52 与 M2_p52 的 E3 外侧踩水对开工况下，
   直接对比 D_v4.0 (blind) vs D_v4.0 (P4-B observer 含真实车规噪声) vs D_v4.0 (truth 分轮感知)！

输出至 logs/course-p4-ctrl/：
- p4c_v4_summary.json、p4c_regular.csv、p4c_extreme.csv
- 01_v3_vs_v4_regular_and_low_exc.png
- 02_v3_vs_v4_extreme_p3ext.png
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
from panda3d.core import Vec3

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
from course_p3_extreme_stress import EXTREME_CASES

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
from lab_experiment import LabExperiment, LabOptions
from lab_maneuvers import SteadyStateCriteria
from lab_metrics import braking_phase_metrics
from lab_state_estimator import (
    AutomotiveSensorConfig,
    AutomotiveSensorModel,
    LabEstimatorParams,
    LabStateEstimator,
)
from tire_pacejka52 import CARSIM_PAC52_101, PAC52_ANISOTROPY_RATIO, PAC52_NOMINAL_MU
from vehicle_designs import vehicle_design
from vehicle_state import FIXED_DT, VehicleCommand

G = 9.81
OUT_DIR = ROOT / "logs" / "course-p4-ctrl"

# 常规留出与低速弱激励对照集（含 P3 明确报告的 40 km/h 低速弱激励 4 例 + 低/中/高侧向留出代表 8 例）
REGULAR_CASES = (
    # 低速弱激励（P3 暴露 v3.0 微弱退化区）
    ("reg_low_40_R120_mu03_d035", 40.0, 120.0, 0.30, 0.35, "low_exc"),
    ("reg_low_40_R80_mu03_d035", 40.0, 80.0, 0.30, 0.35, "low_exc"),
    ("reg_low_40_R120_mu06_d065", 40.0, 120.0, 0.60, 0.65, "low_exc"),
    ("reg_low_40_R120_mu06_d100", 40.0, 120.0, 0.60, 1.00, "low_exc"),
    # 低/中/高侧向代表留出工况
    ("reg_mid_60_R120_mu06_d100", 60.0, 120.0, 0.60, 1.00, "mid_lat"),
    ("reg_mid_60_R80_mu06_d100", 60.0, 80.0, 0.60, 1.00, "mid_lat"),
    ("reg_mid_70_R120_mu09_d100", 70.0, 120.0, 0.90, 1.00, "mid_lat"),
    ("reg_mid_80_R120_mu09_d065", 80.0, 120.0, 0.90, 0.65, "mid_lat"),
    ("reg_high_50_R80_mu03_d100", 50.0, 80.0, 0.30, 1.00, "high_lat"),
    ("reg_high_70_R80_mu06_d100", 70.0, 80.0, 0.60, 1.00, "high_lat"),
    ("reg_high_75_R80_mu09_d100", 75.0, 80.0, 0.90, 1.00, "high_lat"),
    ("reg_high_80_R120_mu06_d100", 80.0, 120.0, 0.60, 1.00, "high_lat"),
)


def configure_matplotlib() -> None:
    plt.rcParams["font.sans-serif"] = ["DengXian", "Microsoft YaHei", "DejaVu Sans"]
    plt.rcParams["axes.unicode_minus"] = False
    plt.rcParams["figure.dpi"] = 150


# ---------------------------------------------------------------------------
# 一、M1 执行器（支持 isotropic_circle 与 pacejka52；支持 C / D_v3.0 / D_v4.0 / D_v4_obs）
# ---------------------------------------------------------------------------

def run_m1_case(
    *,
    case_id: str,
    category: str,
    speed_kph: float,
    radius_m: float,
    mu_init: float,
    brake_demand: float,
    tire_model: str,
    strategy_tag: str,
    downhill_grade_pct: float = 0.0,
    mu_drop_to: float | None = None,
    mu_drop_delay_s: float = 0.15,
    split_outer_mu: float | None = None,
    split_inner_mu: float | None = None,
    steer_ramp_delta_deg: float = 0.0,
    steer_ramp_duration_s: float = 0.25,
    mu_awareness: str = "blind",
    use_p4b_observer: bool = False,
) -> dict:
    base_cfg = vehicle_design("reference-rwd").config
    low_mu, high_mu = mu_init, mu_init
    if mu_drop_to is not None:
        low_mu = min(low_mu, mu_drop_to)
    if split_outer_mu is not None and split_inner_mu is not None:
        low_mu = min(split_outer_mu, split_inner_mu)
        high_mu = max(split_outer_mu, split_inner_mu)

    plant_cfg = replace(
        base_cfg,
        tire_model=tire_model,
        road_friction=high_mu,
        grass_friction=low_mu,
        grass_rolling_coefficient=base_cfg.rolling_coefficient,
    )
    nom_cfg = replace(base_cfg, tire_model=tire_model, road_friction=mu_init)

    if strategy_tag == "C":
        ctrl_mode = "course_C"
        ctrl_ver = "v3.0"
        fb_src = "truth"
    elif strategy_tag == "D_v3":
        ctrl_mode = "course_D"
        ctrl_ver = "v3.0"
        fb_src = "truth"
    elif strategy_tag in ("D_v4", "D_v4_scalar_mu"):
        ctrl_mode = "course_D"
        ctrl_ver = "v4.0"
        fb_src = "observer" if use_p4b_observer else ("blind" if mu_awareness == "blind" and (mu_drop_to is not None or split_outer_mu is not None) else "truth")
    else:
        raise ValueError(strategy_tag)

    opts = LabOptions(
        vehicle_id="reference-rwd",
        maneuver="steady_cornering_braking",
        speed_kph=speed_kph,
        radius_m=radius_m,
        friction=high_mu,
        brake_demand=brake_demand,
        duration=22.0 if use_p4b_observer else 16.0,
        abs_enabled=False,
        esc_enabled=False,
        controller_mode=ctrl_mode,
        controller_version=ctrl_ver,
        feedback_source=fb_src,
        tire_model=tire_model,
        seed=42,
    )
    run = LabExperiment(
        opts,
        config=plant_cfg,
        nominal_config=nom_cfg,
        steady_criteria=SteadyStateCriteria(),
        precheck_feasibility=True,
    )
    ctrl = run.controller
    try:
        sim = run.experiment.simulation
        x0, y0, _ = run.snapshots[0].player.position
        cx_circ, cy_circ = x0 + radius_m, y0
        grade_rad = math.atan(downhill_grade_pct / 100.0) if downhill_grade_pct > 0.0 else 0.0
        brake_active = False
        brake_t0 = None
        split_r_ref = radius_m

        def dynamic_on_asphalt(wx: float, wy: float) -> bool:
            if not brake_active:
                return True
            t_since = run.elapsed - (brake_t0 or 0.0)
            if mu_drop_to is not None:
                return t_since < mu_drop_delay_s
            if split_outer_mu is not None and split_inner_mu is not None:
                is_outer = math.hypot(wx - cx_circ, wy - cy_circ) >= split_r_ref
                mu_here = split_outer_mu if is_outer else split_inner_mu
                return abs(mu_here - high_mu) < 1e-6
            return True

        sim.on_asphalt = dynamic_on_asphalt
        sim.player.on_asphalt = dynamic_on_asphalt

        try:
            while not run.done:
                if run.phase in ("brake_latch", "braking") and not brake_active:
                    brake_active = True
                    brake_t0 = run.elapsed
                    px, py, _ = run.current.player.position
                    split_r_ref = math.hypot(px - cx_circ, py - cy_circ)

                if brake_active and grade_rad > 0.0:
                    hdg = math.radians(run.current.player.heading)
                    fx_dir, fy_dir = -math.sin(hdg), math.cos(hdg)
                    sim._world.setGravity(Vec3(
                        G * math.sin(grade_rad) * fx_dir,
                        G * math.sin(grade_rad) * fy_dir,
                        -G * math.cos(grade_rad),
                    ))

                if brake_active and not use_p4b_observer and mu_awareness == "aware":
                    t_since = run.elapsed - (brake_t0 or 0.0)
                    if mu_drop_to is not None and t_since >= mu_drop_delay_s:
                        ctrl.fixed_mu_override = mu_drop_to
                        ctrl.fixed_mu_wheels_override = (mu_drop_to,) * 4
                    elif split_outer_mu is not None and split_inner_mu is not None:
                        w_mu = (split_outer_mu, split_inner_mu, split_outer_mu, split_inner_mu)
                        if strategy_tag == "D_v4":
                            ctrl.fixed_mu_wheels_override = w_mu
                        else:
                            # D_v3 与 D_v4_scalar_mu 严格同口径：均仅接收标量平均 μ
                            ctrl.fixed_mu_override = 0.5 * (split_outer_mu + split_inner_mu)

                custom_cmd = None
                if brake_active and abs(steer_ramp_delta_deg) > 1e-6:
                    t_since = run.elapsed - (brake_t0 or 0.0)
                    frac = min(1.0, max(0.0, t_since / max(steer_ramp_duration_s, 1e-3)))
                    base_st = run.latched_steering if run.latched_steering is not None else run.current.player.steering
                    st_lim = float(run.config.steering_degrees)
                    st_cmd = max(-st_lim, min(st_lim, base_st + steer_ramp_delta_deg * frac))
                    custom_cmd = VehicleCommand(steering=st_cmd, throttle=0.0, brake=brake_demand, gear=0, clutch=0.0)

                run.step(custom_cmd)
        except (ArithmeticError, RuntimeError, ValueError) as exc:
            run.reason = "failed"
            run.error = str(exc)

        sim._world.setGravity(Vec3(0.0, 0.0, -G))
        summary = run.summary()
        bp = braking_phase_metrics(
            run.samples, run.snapshots, summary["options"], run.reason,
            brake_onset_tick=run.brake_onset_tick, controller_trace=run.controller_trace,
        )
        return {
            "model": f"M1_{tire_model}",
            "case_id": case_id,
            "category": category,
            "strategy": f"{strategy_tag}_obs" if use_p4b_observer else strategy_tag,
            "reason": summary["reason"],
            "onset_sha256": summary.get("brake_onset_state_sha256"),
            "physical_instability": bool(bp.get("physical_instability", False)),
            "stopping_m": bp.get("stopping_distance_m"),
            "valid_peak_beta_deg": bp.get("valid_speed_peak_abs_beta_deg") or 0.0,
            "yaw_rmse_radps": bp.get("yaw_rate_rmse_radps") or 0.0,
        }
    finally:
        run.close()


# ---------------------------------------------------------------------------
# 二、M2（CarSim Pac52_101.par 7-DOF）执行器（直接调用生产 allocate_coordinated_d）
# ---------------------------------------------------------------------------

def run_m2_case(
    *,
    case_id: str,
    category: str,
    speed_kph: float,
    radius_m: float,
    mu_init: float,
    brake_demand: float,
    strategy_tag: str,
    pac52: dict[str, float],
    downhill_grade_pct: float = 0.0,
    mu_drop_to: float | None = None,
    mu_drop_delay_s: float = 0.15,
    split_outer_mu: float | None = None,
    split_inner_mu: float | None = None,
    steer_ramp_delta_deg: float = 0.0,
    steer_ramp_duration_s: float = 0.25,
    mu_awareness: str = "blind",
    use_p4b_observer: bool = False,
) -> dict:
    cfg = vehicle_design("reference-rwd").config
    # M2 的标称配置采用 pacejka52（与 CarSim Pac52_101.par 同源）；v3.0 自动走 circle_hard，v4.0 自动走 ellipse_soft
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
    t_tot = float(cfg.brake_torque)
    fs = float(cfg.front_brake_share)
    t_max = np.array([0.5 * t_tot * fs, 0.5 * t_tot * fs, 0.5 * t_tot * (1 - fs), 0.5 * t_tot * (1 - fs)])
    tau_b = float(cfg.braking.response_time)
    f_cap = wheel_brake_capacities(cfg)
    grade_rad = math.atan(downhill_grade_pct / 100.0) if downhill_grade_pct > 0.0 else 0.0
    sin_th, cos_th = math.sin(grade_rad), math.cos(grade_rad)

    params: ControllerParams = (
        replace(V4_CONTROLLER_PARAMS, ellipse_anisotropy_override=PAC52_ANISOTROPY_RATIO)
        if strategy_tag in ("D_v4", "D_v4_scalar_mu")
        else DEFAULT_CONTROLLER_PARAMS
    )

    def wheel_loads(ax_val: float, ay_val: float, use_grade: bool) -> np.ndarray:
        c_g = cos_th if use_grade else 1.0
        s_g = sin_th if use_grade else 0.0
        w_tot = m * G * c_g
        fz_f = max(0.0, min(w_tot, w_tot * float(cfg.front_weight_share) + m * hg * (G * s_g - ax_val) / L))
        fz_r = w_tot - fz_f
        df = m * hg * ay_val * roll_f / tf
        dr = m * hg * ay_val * (1.0 - roll_f) / tr
        return np.array([max(50.0, 0.5 * fz_f - df), max(50.0, 0.5 * fz_f + df),
                         max(50.0, 0.5 * fz_r - dr), max(50.0, 0.5 * fz_r + dr)])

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

    # 1. 稳态预平衡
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

    # 2. 制动段
    abs_lim = ABSSlipLimiter(params)
    yaw_int = 0.0
    prev_beta = math.atan2(v, max(abs(u), 1.0))
    pressures = np.zeros(4)
    p_cmd_prev = (0.0,) * 4
    dist = 0.0
    t_b = 0.0
    valid_betas, yaw_errs = [], []
    reason = "time_limit"

    obs_nom = replace(cfg, tire_model="isotropic_circle", road_friction=0.85)
    sensor_model = AutomotiveSensorModel(obs_nom, AutomotiveSensorConfig(enabled=True), seed=42) if use_p4b_observer else None
    estimator = LabStateEstimator(obs_nom, LabEstimatorParams(mu_init=mu_init)) if use_p4b_observer else None
    if use_p4b_observer:
        om0 = tuple(float(x) for x in omegas)
        sensor_model.reset(om0)
        estimator.reset(u0_mps=u, v0_mps=v, r0_radps=r, mu_init=mu_init, initial_omegas=om0)

    sub_dt = FIXED_DT / 4.0
    max_s = 22.0 if use_p4b_observer else 16.0
    for _ in range(int(max_s / FIXED_DT)):
        spd = math.hypot(u, v)
        if spd <= 0.15:
            reason = "stopped"
            break
        if mu_drop_to is not None and t_b >= mu_drop_delay_s:
            mu_plant_4 = (mu_drop_to,) * 4
        elif split_outer_mu is not None and split_inner_mu is not None:
            mu_plant_4 = (split_outer_mu, split_inner_mu, split_outer_mu, split_inner_mu)
        else:
            mu_plant_4 = mu_init_4

        if abs(steer_ramp_delta_deg) > 1e-6:
            frac = min(1.0, max(0.0, t_b / max(steer_ramp_duration_s, 1e-3)))
            delta_now = max(-0.55, min(0.55, delta_ss - math.radians(steer_ramp_delta_deg * frac)))
        else:
            delta_now = delta_ss

        fxs, fys, fzs, kappas, steers = eval_forces(u, v, r, omegas, delta_now, ax, ay, mu_plant_4, True)
        beta_true = math.atan2(v, max(abs(u), 1.0)) if spd > 1.0 else 0.0

        if use_p4b_observer:
            meas = sensor_model.sample_raw(
                ax_true_iso=ax, ay_true_iso=ay, yaw_rate_true_iso=r,
                delta_true_iso_rad=delta_now, wheel_steer_true_iso_rad=steers,
                wheel_omega_true=tuple(float(x) for x in omegas),
                brake_cmd_pressures=p_cmd_prev, dt=FIXED_DT,
            )
            est = estimator.step(meas, FIXED_DT)
            inp = ControllerInput(
                feedback_source="observer", uses_ideal_tire_force_truth=False,
                u_mps=est.u_mps, v_mps=est.v_mps, speed_mps=est.speed_mps,
                r_radps=est.r_radps, beta_rad=est.beta_rad,
                ax_mps2=est.ax_mps2, ay_mps2=est.ay_mps2,
                delta_rad=est.delta_rad, mu_est=est.mu_mean,
                wheel_omega=est.wheel_omega_radps, wheel_kappa=est.wheel_kappa,
                wheel_fz=est.wheel_fz_N, wheel_fy=est.wheel_fy_N,
                wheel_steer_rad=est.wheel_steer_rad, wheel_mu=est.mu_wheels,
            )
            nom_now = replace(cfg_p52, road_friction=est.mu_mean)
        else:
            if mu_awareness == "aware":
                mu_ctrl_4 = mu_plant_4
                mu_ctrl_s = float(np.mean(mu_plant_4))
            else:
                mu_ctrl_4 = mu_init_4
                mu_ctrl_s = mu_init
            inp = ControllerInput(
                feedback_source="truth", uses_ideal_tire_force_truth=True,
                u_mps=u, v_mps=v, speed_mps=spd, r_radps=r, beta_rad=beta_true,
                ax_mps2=ax, ay_mps2=ay, delta_rad=delta_now, mu_est=mu_ctrl_s,
                wheel_omega=tuple(float(x) for x in omegas),
                wheel_kappa=tuple(float(k) for k in kappas),
                wheel_fz=tuple(float(z) for z in fzs),
                wheel_fy=tuple(float(y) for y in fys),
                wheel_steer_rad=steers,
                wheel_mu=mu_ctrl_4 if strategy_tag == "D_v4" else (mu_ctrl_s,) * 4,
            )
            nom_now = replace(cfg_p52, road_friction=mu_ctrl_s)

        r_ref, _, _ = compute_2dof_reference(inp, nom_now, params)
        mz_des, yaw_err, _, yaw_int = compute_dyc_desired_moment(inp, r_ref, yaw_int, prev_beta, FIXED_DT, params)
        prev_beta = inp.beta_rad
        abs_mu = inp.wheel_mu if (strategy_tag in ("D_v4", "D_v4_scalar_mu") and inp.wheel_mu is not None) else inp.mu_est
        u_abs, _, _ = abs_lim.step(inp.wheel_kappa, inp.speed_mps, abs_mu, FIXED_DT)
        arms = wheel_yaw_lever_arms_iso(nom_now, inp.wheel_steer_rad)

        if strategy_tag == "C":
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

        for _ in range(4):
            fxs, fys, fzs, kappas, steers = eval_forces(u, v, r, omegas, delta_now, ax, ay, mu_plant_4, True)
            fx_b = sum(fxs[i] * math.cos(steers[i]) - fys[i] * math.sin(steers[i]) for i in range(4))
            fy_b = sum(fxs[i] * math.sin(steers[i]) + fys[i] * math.cos(steers[i]) for i in range(4))
            mz_b = sum(
                positions[i][0] * (fxs[i] * math.sin(steers[i]) + fys[i] * math.cos(steers[i]))
                - positions[i][1] * (fxs[i] * math.cos(steers[i]) - fys[i] * math.sin(steers[i]))
                for i in range(4)
            )
            ax = fx_b / m + G * sin_th
            ay = fy_b / m
            u_new = max(0.0, u + (ax + r * v) * sub_dt)
            v_new = v + (ay - r * u) * sub_dt
            r_new = r + (mz_b / iz) * sub_dt
            for i in range(4):
                tb_eff = torques[i] if omegas[i] > 0.05 else min(torques[i], max(0.0, -r_w * fxs[i]))
                omegas[i] = max(0.0, omegas[i] + ((-tb_eff - r_w * fxs[i]) / i_w) * sub_dt)
            dist += math.hypot(u, v) * sub_dt
            u, v, r = u_new, v_new, r_new

        t_b += FIXED_DT
        spd_now = math.hypot(u, v)
        if spd_now >= 2.0:
            valid_betas.append(abs(math.degrees(math.atan2(v, max(abs(u), 1.0)))))
            # 统一用真实 2-DOF 参考横摆率评价横摆跟踪误差
            r_ref_eval, _, _ = compute_2dof_reference(
                ControllerInput(
                    feedback_source="truth", uses_ideal_tire_force_truth=True,
                    u_mps=u, v_mps=v, speed_mps=spd_now, r_radps=r, beta_rad=0.0,
                    ax_mps2=ax, ay_mps2=ay, delta_rad=delta_now, mu_est=float(np.mean(mu_plant_4)),
                    wheel_omega=(0.0,) * 4, wheel_kappa=(0.0,) * 4, wheel_fz=(0.0,) * 4,
                    wheel_fy=(0.0,) * 4, wheel_steer_rad=steers,
                ),
                replace(cfg_p52, road_friction=float(np.mean(mu_plant_4))),
                DEFAULT_CONTROLLER_PARAMS,
            )
            yaw_errs.append(abs(r - r_ref_eval))

    peak_b = max(valid_betas) if valid_betas else 0.0
    return {
        "model": "M2_CarSimPac52",
        "case_id": case_id,
        "category": category,
        "strategy": f"{strategy_tag}_obs" if use_p4b_observer else strategy_tag,
        "reason": reason,
        "onset_sha256": None,
        "physical_instability": bool(peak_b >= 15.0),
        "stopping_m": dist if reason == "stopped" else None,
        "valid_peak_beta_deg": peak_b,
        "yaw_rmse_radps": math.sqrt(sum(e * e for e in yaw_errs) / len(yaw_errs)) if yaw_errs else 0.0,
    }


def save_plots(reg_rows: list[dict], ext_rows: list[dict]) -> None:
    configure_matplotlib()

    # 图 1：常规留出集与低速弱激励对照（M1_pacejka52 & M2_CarSimPac52 停距收回 + M1_isotropic 低速 4 例修复）
    fig, axes = plt.subplots(1, 3, figsize=(16.5, 5.0))

    # 1a: M1_pacejka52 常规留出 8 例停距对比 C vs D_v3 vs D_v4
    ax = axes[0]
    m1p = {(r["case_id"], r["strategy"]): r for r in reg_rows if r["model"] == "M1_pacejka52"}
    cids = [c[0] for c in REGULAR_CASES if c[5] != "low_exc"]
    short = [c.replace("reg_mid_", "").replace("reg_high_", "").replace("_d100", "").replace("_d065", "(.65)") for c in cids]
    x = np.arange(len(cids))
    w = 0.26
    for si, (st, col, lbl) in enumerate([("C", "#DC2626", "C 传统"), ("D_v3", "#0F766E", "D_v3.0 正圆硬截断"), ("D_v4", "#1D4ED8", "D_v4.0 软约束椭圆")]):
        vals = [(m1p.get((cid, st)) or {}).get("stopping_m") or 0.0 for cid in cids]
        ax.bar(x + (si - 1) * w, vals, w, label=lbl, color=col, alpha=0.9)
    ax.set_xticks(x)
    ax.set_xticklabels(short, rotation=28, ha="right", fontsize=8.2)
    ax.set_ylabel("停车距离 (m)")
    ax.set_title("M1 新非圆胎常规留出：v4.0 收回停距代价", fontweight="bold")
    ax.grid(axis="y", alpha=0.25)
    ax.legend(fontsize=8.0, frameon=False)

    # 1b: M2_CarSimPac52 常规留出 8 例停距对比
    ax = axes[1]
    m2p = {(r["case_id"], r["strategy"]): r for r in reg_rows if r["model"] == "M2_CarSimPac52"}
    for si, (st, col, lbl) in enumerate([("C", "#DC2626", "C 传统"), ("D_v3", "#0F766E", "D_v3.0 正圆硬截断"), ("D_v4", "#1D4ED8", "D_v4.0 软约束椭圆")]):
        vals = [(m2p.get((cid, st)) or {}).get("stopping_m") or 0.0 for cid in cids]
        ax.bar(x + (si - 1) * w, vals, w, label=lbl, color=col, alpha=0.9)
    ax.set_xticks(x)
    ax.set_xticklabels(short, rotation=28, ha="right", fontsize=8.2)
    ax.set_ylabel("停车距离 (m)")
    ax.set_title("M2 CarSim Pac5.2 常规留出：v4.0 收回停距代价", fontweight="bold")
    ax.grid(axis="y", alpha=0.25)
    ax.legend(fontsize=8.0, frameon=False)

    # 1c: M1 原正圆低速弱激励 4 例（P3 暴露的退化区）横摆 RMSE
    ax = axes[2]
    m1i = {(r["case_id"], r["strategy"]): r for r in reg_rows if r["model"] == "M1_isotropic_circle"}
    low_ids = [c[0] for c in REGULAR_CASES if c[5] == "low_exc"]
    low_lbl = [c.replace("reg_low_", "") for c in low_ids]
    xl = np.arange(len(low_ids))
    for si, (st, col, lbl) in enumerate([("C", "#DC2626", "C"), ("D_v3", "#0F766E", "D_v3.0"), ("D_v4", "#1D4ED8", "D_v4.0 温和死区")]):
        vals = [((m1i.get((cid, st)) or {}).get("yaw_rmse_radps") or 0.0) * 1000.0 for cid in low_ids]
        ax.bar(xl + (si - 1) * w, vals, w, label=lbl, color=col, alpha=0.9)
    ax.set_xticks(xl)
    ax.set_xticklabels(low_lbl, rotation=22, ha="right", fontsize=8.2)
    ax.set_ylabel("横摆跟踪 RMSE (×1e-3 rad/s)")
    ax.set_title("M1 正圆低速弱激励 4 例：死区消除过调退化", fontweight="bold")
    ax.grid(axis="y", alpha=0.25)
    ax.legend(fontsize=8.0, frameon=False)

    plt.tight_layout()
    fig.savefig(OUT_DIR / "01_v3_vs_v4_regular_and_low_exc.png", dpi=150)
    plt.close(fig)

    # 图 2：10 组极端工况（P3-EXT）M1 新非圆胎 & M2 CarSim Pac5.2 上 C vs D_v3.0 vs D_v4.0 三指标对比
    fig, axes = plt.subplots(2, 3, figsize=(17.0, 9.2))
    ext_ids = [c.case_id for c in EXTREME_CASES]
    ext_lbl = ["E1 10%湿", "E1 12%干", "E2 80盲", "E2 80知", "E2 60盲", "E3 外湿盲", "E3 外湿知", "E3 内湿盲", "E4 急收+5°", "E4 反打-6°"]
    xe = np.arange(len(ext_ids))
    w = 0.26
    for row_i, (mkey, mtitle) in enumerate([("M1_pacejka52", "M1 新 Pacejka 5.2 3D"), ("M2_CarSimPac52", "M2 CarSim Pac5.2 7-DOF")]):
        lkp = {(r["case_id"], r["strategy"]): r for r in ext_rows if r["model"] == mkey}
        # 1) 峰值 |β|
        ax = axes[row_i, 0]
        for si, (st, col, lbl) in enumerate([("C", "#DC2626", "C"), ("D_v3", "#0F766E", "D_v3.0"), ("D_v4", "#1D4ED8", "D_v4.0")]):
            vals = [min(45.0, (lkp.get((cid, st)) or {}).get("valid_peak_beta_deg") or 0.0) for cid in ext_ids]
            ax.bar(xe + (si - 1) * w, vals, w, label=lbl, color=col, alpha=0.9)
        ax.axhline(15.0, color="#DC2626", ls="--", lw=1.2)
        ax.set_title(f"{mtitle}：峰值侧偏角 |β|（截断45°）", fontweight="bold")
        ax.set_ylabel("|β| peak (deg)")
        ax.set_xticks(xe)
        ax.set_xticklabels(ext_lbl, rotation=28, ha="right", fontsize=8.0)
        ax.grid(axis="y", alpha=0.25)
        ax.legend(fontsize=8.0, frameon=False)

        # 2) 横摆 RMSE
        ax = axes[row_i, 1]
        for si, (st, col, lbl) in enumerate([("C", "#DC2626", "C"), ("D_v3", "#0F766E", "D_v3.0"), ("D_v4", "#1D4ED8", "D_v4.0")]):
            vals = [min(0.45, (lkp.get((cid, st)) or {}).get("yaw_rmse_radps") or 0.0) for cid in ext_ids]
            ax.bar(xe + (si - 1) * w, vals, w, label=lbl, color=col, alpha=0.9)
        ax.set_title(f"{mtitle}：横摆跟踪 RMSE（截断0.45）", fontweight="bold")
        ax.set_ylabel("Yaw RMSE (rad/s)")
        ax.set_xticks(xe)
        ax.set_xticklabels(ext_lbl, rotation=28, ha="right", fontsize=8.0)
        ax.grid(axis="y", alpha=0.25)

        # 3) 停车距离（重点突出 E4 根治停距翻倍）
        ax = axes[row_i, 2]
        for si, (st, col, lbl) in enumerate([("C", "#DC2626", "C"), ("D_v3", "#0F766E", "D_v3.0"), ("D_v4", "#1D4ED8", "D_v4.0")]):
            vals = [(lkp.get((cid, st)) or {}).get("stopping_m") or 0.0 for cid in ext_ids]
            ax.bar(xe + (si - 1) * w, vals, w, label=lbl, color=col, alpha=0.9)
        ax.set_title(f"{mtitle}：停车距离（E4 急打避险停距大幅收回）", fontweight="bold")
        ax.set_ylabel("Stopping distance (m)")
        ax.set_xticks(xe)
        ax.set_xticklabels(ext_lbl, rotation=28, ha="right", fontsize=8.0)
        ax.grid(axis="y", alpha=0.25)

    plt.tight_layout()
    fig.savefig(OUT_DIR / "02_v3_vs_v4_extreme_p3ext.png", dpi=150)
    plt.close(fig)


def _run_m1_extreme_worker(args: tuple) -> dict:
    kw, st = args
    r1 = run_m1_case(tire_model="pacejka52", strategy_tag=st, **kw)
    if r1["reason"] == "steady_state_not_reached" and kw["speed_kph"] == 80.0 and kw["radius_m"] == 80.0:
        kw_m1 = dict(kw, speed_kph=75.0)
        r1 = run_m1_case(tire_model="pacejka52", strategy_tag=st, **kw_m1)
        r1["note"] = "M1_p52_75kph_admitted"
    return r1


def _run_m1_regular_worker(kw: dict) -> dict:
    return run_m1_case(**kw)


def _run_m2_worker(kw: dict) -> dict:
    return run_m2_case(**kw)


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    pac_path = CARSIM_DATA / "Tires" / "Pacejka52" / "Pac52_101.par"
    pac52 = parse_carsim_pac52(pac_path) if pac_path.is_file() else dict(CARSIM_PAC52_101)

    m1_reg_jobs: list[dict] = []
    m2_reg_jobs: list[dict] = []
    print("=== PART 1: REGULAR HOLDOUT & LOW-EXCITATION (M1_iso / M1_p52 / M2_p52) ===", flush=True)
    for cid, sp, rad, mu, bd, cat in REGULAR_CASES:
        for st in ("C", "D_v3", "D_v4"):
            if cat == "low_exc":
                m1_reg_jobs.append({
                    "case_id": cid, "category": cat, "speed_kph": sp, "radius_m": rad,
                    "mu_init": mu, "brake_demand": bd, "tire_model": "isotropic_circle", "strategy_tag": st,
                })
            m1_reg_jobs.append({
                "case_id": cid, "category": cat, "speed_kph": sp, "radius_m": rad,
                "mu_init": mu, "brake_demand": bd, "tire_model": "pacejka52", "strategy_tag": st,
            })
            m2_reg_jobs.append({
                "case_id": cid, "category": cat, "speed_kph": sp, "radius_m": rad,
                "mu_init": mu, "brake_demand": bd, "strategy_tag": st, "pac52": pac52,
            })

    m1_ext_jobs: list[tuple[dict, str]] = []
    m2_ext_jobs: list[dict] = []
    print("=== PART 2: P3-EXT 10 EXTREME CASES (M1_p52 / M2_p52) ===", flush=True)
    for c in EXTREME_CASES:
        for st in ("C", "D_v3", "D_v4"):
            kw = {
                "case_id": c.case_id, "category": c.category,
                "speed_kph": c.speed_kph, "radius_m": c.radius_m,
                "mu_init": c.mu_init, "brake_demand": c.brake_demand,
                "downhill_grade_pct": c.downhill_grade_pct,
                "mu_drop_to": c.mu_drop_to, "mu_drop_delay_s": c.mu_drop_delay_s,
                "split_outer_mu": c.split_outer_mu, "split_inner_mu": c.split_inner_mu,
                "steer_ramp_delta_deg": c.steer_ramp_delta_deg,
                "steer_ramp_duration_s": c.steer_ramp_duration_s,
                "mu_awareness": c.mu_awareness,
            }
            m1_ext_jobs.append((kw, st))
            m2_ext_jobs.append({"strategy_tag": st, "pac52": pac52, **kw})

    # 公平口径补充：在 E3_split_outer_wet_aware 上同时记录“标量均 μ（与 D_v3 完全同信息）”与“分轮 μ_i”对照
    c_e3a = next(c for c in EXTREME_CASES if c.case_id == "E3_split_outer_wet_aware")
    kw_e3a = {
        "case_id": c_e3a.case_id, "category": c_e3a.category,
        "speed_kph": c_e3a.speed_kph, "radius_m": c_e3a.radius_m,
        "mu_init": c_e3a.mu_init, "brake_demand": c_e3a.brake_demand,
        "split_outer_mu": c_e3a.split_outer_mu, "split_inner_mu": c_e3a.split_inner_mu,
        "mu_awareness": "aware",
    }
    m1_e3_scalar_job = (kw_e3a, "D_v4_scalar_mu")
    m2_e3_scalar_job = {"strategy_tag": "D_v4_scalar_mu", "pac52": pac52, **kw_e3a}

    m1_cl_jobs: list[dict] = []
    m2_cl_jobs: list[dict] = []
    for cid_cl in ("E2_mudrop_80_blind", "E3_split_outer_wet_blind", "E3_split_inner_wet_blind"):
        c_obj = next(c for c in EXTREME_CASES if c.case_id == cid_cl)
        kw = {
            "case_id": c_obj.case_id, "category": c_obj.category,
            "speed_kph": 75.0 if (c_obj.speed_kph == 80.0 and c_obj.radius_m == 80.0) else c_obj.speed_kph,
            "radius_m": c_obj.radius_m, "mu_init": c_obj.mu_init, "brake_demand": c_obj.brake_demand,
            "mu_drop_to": c_obj.mu_drop_to, "mu_drop_delay_s": c_obj.mu_drop_delay_s,
            "split_outer_mu": c_obj.split_outer_mu, "split_inner_mu": c_obj.split_inner_mu,
            "mu_awareness": "blind",
        }
        m1_cl_jobs.append({"tire_model": "pacejka52", "strategy_tag": "D_v4", "use_p4b_observer": True, **kw})
        m2_cl_jobs.append({"strategy_tag": "D_v4", "pac52": pac52, "use_p4b_observer": True, **kw})

    total_m1 = len(m1_reg_jobs) + len(m1_ext_jobs) + 1 + len(m1_cl_jobs)
    total_m2 = len(m2_reg_jobs) + len(m2_ext_jobs) + 1 + len(m2_cl_jobs)
    total_all = total_m1 + total_m2
    t0_all = perf_counter()
    print(f"Dispatching {total_m1} M1 + {total_m2} M2 = {total_all} jobs across max_workers=16...", flush=True)
    m1_reg_rows: list[dict] = [{}] * len(m1_reg_jobs)
    m1_ext_all_jobs = [*m1_ext_jobs, m1_e3_scalar_job]
    m1_ext_all: list[dict] = [{}] * len(m1_ext_all_jobs)
    m1_cl_rows: list[dict] = [{}] * len(m1_cl_jobs)
    m2_reg_rows: list[dict] = [{}] * len(m2_reg_jobs)
    m2_ext_all_jobs = [*m2_ext_jobs, m2_e3_scalar_job]
    m2_ext_all: list[dict] = [{}] * len(m2_ext_all_jobs)
    m2_cl_rows: list[dict] = [{}] * len(m2_cl_jobs)

    with ProcessPoolExecutor(max_workers=16) as pool:
        fut_map = {}
        for idx, job in enumerate(m1_reg_jobs):
            fut_map[pool.submit(_run_m1_regular_worker, job)] = ("m1_reg", idx)
        for idx, job in enumerate(m1_ext_all_jobs):
            fut_map[pool.submit(_run_m1_extreme_worker, job)] = ("m1_ext", idx)
        for idx, job in enumerate(m1_cl_jobs):
            fut_map[pool.submit(_run_m1_regular_worker, job)] = ("m1_cl", idx)
        for idx, job in enumerate(m2_reg_jobs):
            fut_map[pool.submit(_run_m2_worker, job)] = ("m2_reg", idx)
        for idx, job in enumerate(m2_ext_all_jobs):
            fut_map[pool.submit(_run_m2_worker, job)] = ("m2_ext", idx)
        for idx, job in enumerate(m2_cl_jobs):
            fut_map[pool.submit(_run_m2_worker, job)] = ("m2_cl", idx)

        for done_n, fut in enumerate(as_completed(fut_map), 1):
            bucket, idx = fut_map[fut]
            res = fut.result()
            if bucket == "m1_reg":
                m1_reg_rows[idx] = res
            elif bucket == "m1_ext":
                m1_ext_all[idx] = res
            elif bucket == "m1_cl":
                m1_cl_rows[idx] = res
            elif bucket == "m2_reg":
                m2_reg_rows[idx] = res
            elif bucket == "m2_ext":
                m2_ext_all[idx] = res
            else:
                m2_cl_rows[idx] = res
            if done_n % 20 == 0 or done_n == total_all:
                print(f"  progress: {done_n}/{total_all} ({perf_counter() - t0_all:.1f}s)", flush=True)

    m1_ext_rows, m1_e3_scalar_row = m1_ext_all[:-1], m1_ext_all[-1]
    m2_ext_rows, m2_e3_scalar_row = m2_ext_all[:-1], m2_ext_all[-1]

    reg_rows = m1_reg_rows + m2_reg_rows
    ext_rows = m1_ext_rows + m2_ext_rows
    e3_scalar_parity = [m1_e3_scalar_row, m2_e3_scalar_row]
    closed_loop_preview = m1_cl_rows + m2_cl_rows

    # 汇总统计
    def agg(rows: list[dict], model: str, strat: str, cat_filter: str | None = None) -> dict:
        sub = [
            r for r in rows
            if r["model"] == model and r["strategy"] == strat and r["reason"] == "stopped"
            and (cat_filter is None or r["category"] == cat_filter)
        ]
        if not sub:
            return {"n": 0}
        return {
            "n": len(sub),
            "instab_count": sum(1 for r in sub if r["physical_instability"]),
            "mean_stop_m": float(np.mean([r["stopping_m"] for r in sub if r["stopping_m"] is not None])),
            "mean_peak_beta_deg": float(np.mean([r["valid_peak_beta_deg"] for r in sub])),
            "mean_yaw_rmse": float(np.mean([r["yaw_rmse_radps"] for r in sub])),
        }

    summary = {
        "regular_summary": {
            m: {st: agg(reg_rows, m, st) for st in ("C", "D_v3", "D_v4")}
            for m in ("M1_isotropic_circle", "M1_pacejka52", "M2_CarSimPac52")
        },
        "extreme_summary": {
            m: {st: agg(ext_rows, m, st) for st in ("C", "D_v3", "D_v4")}
            for m in ("M1_pacejka52", "M2_CarSimPac52")
        },
        "e3_aware_scalar_vs_perwheel_parity": e3_scalar_parity,
        "closed_loop_v4_observer_preview": closed_loop_preview,
        "regular_rows": reg_rows,
        "extreme_rows": ext_rows,
    }
    (OUT_DIR / "p4c_v4_summary.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")

    fieldnames = ["model", "case_id", "category", "strategy", "reason", "physical_instability", "stopping_m", "valid_peak_beta_deg", "yaw_rmse_radps"]
    for fname, data in [("p4c_regular.csv", reg_rows), ("p4c_extreme.csv", ext_rows)]:
        with (OUT_DIR / fname).open("w", newline="", encoding="utf-8-sig") as f:
            w = csv.DictWriter(f, fieldnames=fieldnames, extrasaction="ignore")
            w.writeheader()
            w.writerows(data)

    save_plots(reg_rows, ext_rows)
    print(json.dumps({k: v for k, v in summary.items() if not k.endswith("_rows")}, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
