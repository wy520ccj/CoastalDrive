"""课程 P2F：两项 P0 修复（改进三态预测比例 ABS + QP 增量横摆力矩目标）联合验收与同 7-DOF 换胎控制变量实验。

输出至 logs/course-p2f/：
- p2f_verify_summary.json
- 01_straight_abs_acceptance.png（高/中/低附着直线制动 ABS 验收：停距、滑移、过滑移与转矩变化率）
- 02_2x2_joint_verification.png（2×2 联合修复矩阵 + course-ctrl-v3.0 五策略对照）
- 03_same_7dof_tire_swap.png（同一独立 7-DOF 整车仅切换 CoastalDrive 轮胎 vs CarSim Pac52 轮胎控制变量）
"""

from __future__ import annotations

import json
import math
import sys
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
    compute_2dof_reference,
    compute_dyc_desired_moment,
    compute_friction_circle_limits,
    make_course_controller,
    solve_box_qp_4,
    wheel_brake_capacities,
    wheel_positions_iso,
    wheel_yaw_lever_arms_iso,
)
from course_coordinates import samples_to_iso
from driving_modes import REFERENCE_CAR
from lab_experiment import LabExperiment, LabOptions
from lab_metrics import braking_control_diagnostics, braking_phase_metrics
from lab_runtime import runtime_fingerprint
from tire_forces import tire_force as cd_tire_force
from tools.physics.course_p2v_external_validation import (
    CARSIM_DATA,
    pacejka52_combined_iso,
    parse_carsim_pac52,
)
from vehicle_designs import vehicle_design
from vehicle_parameters import load_vehicle_config
from vehicle_state import FIXED_DT

GR86_CALIBRATED_PATH = ROOT / "assets/game/vehicle-configs/gr86-2022-kc-calibrated.json"
G = 9.81


def configure_matplotlib():
    plt.rcParams["font.sans-serif"] = ["Microsoft YaHei", "SimHei", "DejaVu Sans"]
    plt.rcParams["axes.unicode_minus"] = False
    plt.rcParams["figure.dpi"] = 140


def run_cd(vid: str, cfg, strategy: str, *, maneuver: str, speed_kph: float,
           friction: float, brake_demand: float = 1.0, radius_m: float = 80.0,
           params: ControllerParams | None = None, duration: float = 12.0) -> dict:
    p = ControllerParams() if params is None else params
    opts = LabOptions(
        vehicle_id=vid,
        maneuver=maneuver,
        speed_kph=speed_kph,
        radius_m=radius_m,
        friction=friction,
        brake_demand=brake_demand,
        duration=duration,
        abs_enabled=False,
        esc_enabled=False,
        feedback_source="truth",
    )
    ctrl = make_course_controller(strategy, params=p, feedback_source="truth")
    run = LabExperiment(opts, config=cfg, controller=ctrl)
    try:
        try:
            while not run.done:
                run.step()
        except ArithmeticError:
            pass
        summary = run.summary()
        iso = samples_to_iso(run.samples)
        onset = 0 if maneuver == "braking" else run.brake_onset_tick
        bp = braking_phase_metrics(
            run.samples, run.snapshots, summary["options"], run.reason,
            brake_onset_tick=onset, controller_trace=run.controller_trace,
        )
        diag = braking_control_diagnostics(
            iso, run.controller_trace, run.nominal_config, onset_tick=onset,
        )
        return {
            "reason": summary["reason"],
            "outcome": bp["outcome_category"],
            "physical_instability": bp["physical_instability"],
            "onset_sha256": summary.get("brake_onset_state_sha256"),
            "stopping_m": bp["stopping_distance_m"],
            "mfdd_mps2": bp["mfdd_mps2"],
            "braking_duration_s": bp["braking_duration_s"],
            "valid_peak_beta_deg": bp["valid_speed_peak_abs_beta_deg"],
            "yaw_rmse_radps": bp["yaw_rate_rmse_radps"],
            "fx_actual_mean_N": diag.get("fx_actual_mean_N"),
            "mz_act_err_rmse_nm": diag.get("mz_fx_actual_err_rmse_nm"),
            "slip_exceed_dur_s": diag.get("slip_exceed_target_duration_s"),
            "slip_over20_dur_s": diag.get("slip_over_20pct_duration_s"),
            "max_brake_slip": diag.get("max_brake_slip_valid"),
            "torque_rate_rms_nmps": diag.get("brake_torque_rate_rms_nmps"),
        }
    finally:
        run.close()


def run_7dof_with_tire(cfg, pac52: dict[str, float], *, tire_model: str, strategy: str,
                       speed_kph: float, radius_m: float, mu: float, brake_demand: float,
                       params: ControllerParams) -> dict:
    """同一独立 7-DOF 整车模型，仅切换轮胎函数（coastaldrive vs pac52）以严格隔离轮胎模型贡献。

    路面附着系数统一说明：
    - tire_model="coastaldrive"：直接将 mu 传入 cd_tire_force(..., mu, cfg)（各向同性 μx=μy=μ）。
    - tire_model="pac52"：按 Pac52_101 标称平均附着 (1.035+0.900)/2=0.9675 等比缩放至 mu，
      保持真实纵横各向异性 μx/μy = 1.15 与 Gxa/Gyk 非圆联合滑移。
    """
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
    nom_cfg = replace(cfg, road_friction=mu)
    rear_cfg = replace(cfg, road_friction=mu, lateral_stiffness=cfg.rear_lateral_stiffness)
    mu_scale = mu / 0.9675

    def wheel_loads(ax_val: float, ay_val: float) -> np.ndarray:
        w_tot = m * G
        fz_f = max(0.0, min(w_tot, w_tot * float(cfg.front_weight_share) - m * hg * ax_val / L))
        fz_r = w_tot - fz_f
        df = m * hg * ay_val * roll_f / tf
        dr = m * hg * ay_val * (1.0 - roll_f) / tr
        return np.array([max(50.0, 0.5 * fz_f - df), max(50.0, 0.5 * fz_f + df),
                         max(50.0, 0.5 * fz_r - dr), max(50.0, 0.5 * fz_r + dr)])

    def eval_forces(u: float, v: float, r: float, omegas: np.ndarray, delta: float,
                    ax_prev: float, ay_prev: float):
        fzs = wheel_loads(ax_prev, ay_prev)
        steers = (delta, delta, 0.0, 0.0)
        fxs = np.zeros(4)
        fys = np.zeros(4)
        kappas = np.zeros(4)
        for i in range(4):
            xi, yi = positions[i]
            di = steers[i]
            vx_b = u - r * yi
            vy_b = v + r * xi
            cd, sd = math.cos(di), math.sin(di)
            vx_w = vx_b * cd + vy_b * sd
            vy_w = -vx_b * sd + vy_b * cd
            denom = max(abs(vx_w), 1.0)
            kap = max(-1.0, min(1.0, (r_w * omegas[i] - vx_w) / denom))
            alp_iso = math.atan2(vy_w, denom)
            if tire_model == "pac52":
                fx_i, fy_i = pacejka52_combined_iso(kap, alp_iso, fzs[i], pac52, mu_scale=mu_scale)
            elif tire_model == "coastaldrive":
                # CoastalDrive tire_force 使用向右为正的 α_cd = -α_iso，返回 (fx_fwd, fy_right)，取 ISO Fy = -fy_right
                w_cfg = nom_cfg if i < 2 else rear_cfg
                fx_cd, fy_cd = cd_tire_force(kap, -alp_iso, fzs[i], mu, w_cfg)
                fx_i, fy_i = fx_cd, -fy_cd
            else:
                raise ValueError(tire_model)
            fxs[i], fys[i], kappas[i] = fx_i, fy_i, kap
        return fxs, fys, fzs, kappas, steers

    # 1. 稳态右转定圆预平衡
    u_target = speed_kph / 3.6
    r_target = -u_target / radius_m
    delta_ss = -L / radius_m
    u, v, r = u_target, 0.0, r_target
    omegas = np.full(4, u_target / r_w)
    ax, ay = 0.0, u_target * r_target
    for _ in range(360):
        fxs, fys, _, _, steers = eval_forces(u, v, r, omegas, delta_ss, ax, ay)
        fx_body = sum(fxs[i] * math.cos(steers[i]) - fys[i] * math.sin(steers[i]) for i in range(4))
        fy_body = sum(fxs[i] * math.sin(steers[i]) + fys[i] * math.cos(steers[i]) for i in range(4))
        mz_body = sum(
            positions[i][0] * (fxs[i] * math.sin(steers[i]) + fys[i] * math.cos(steers[i]))
            - positions[i][1] * (fxs[i] * math.cos(steers[i]) - fys[i] * math.sin(steers[i]))
            for i in range(4)
        )
        t_drv = max(0.0, min(1500.0, 220.0 * (u_target - u) - 0.5 * fx_body * r_w))
        delta_ss = max(-0.45, min(-0.005, delta_ss + 0.04 * (r_target - r) * FIXED_DT))
        u += (fx_body / m + r * v + 2.0 * (u_target - u)) * FIXED_DT
        v += (fy_body / m - r * u) * FIXED_DT
        r += (mz_body / iz) * FIXED_DT
        for i in range(4):
            drv_i = 0.5 * t_drv if i >= 2 else 0.0
            omegas[i] = max(0.0, omegas[i] + ((drv_i - r_w * fxs[i]) / i_w) * FIXED_DT)
        ax, ay = fx_body / m, fy_body / m

    # 2. 锁定转角、脱离驱动、运行冻结策略
    abs_lim = ABSSlipLimiter(params)
    yaw_int = 0.0
    prev_beta = math.atan2(v, max(abs(u), 1.0))
    pressures = np.zeros(4)
    dist = 0.0
    t_brake = 0.0
    valid_betas, yaw_errs, fx_acts, torque_hist = [], [], [], []
    slip20_ticks = 0
    substeps = 4
    sub_dt = FIXED_DT / substeps
    reason = "time_limit"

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
        r_ref, _, _ = compute_2dof_reference(inp, nom_cfg, params)
        lever_arms = wheel_yaw_lever_arms_iso(nom_cfg, steers)

        if strategy in ("C", "C_cap", "D"):
            mz_des, _, _, yaw_int = compute_dyc_desired_moment(inp, r_ref, yaw_int, prev_beta, FIXED_DT, params)
        else:
            mz_des = 0.0
        if strategy in ("B", "C", "C_cap", "D"):
            u_abs_max, _, _ = abs_lim.step(inp.wheel_kappa, speed, mu, FIXED_DT)
        else:
            u_abs_max = (1.0, 1.0, 1.0, 1.0)
        prev_beta = beta

        d_grip, fx_rem = compute_friction_circle_limits(inp, nom_cfg, params)
        f_cap_arr = np.array(f_cap, dtype=float)
        f_abs_cap = np.array([u_abs_max[i] * f_cap[i] for i in range(4)], dtype=float)
        c_m = np.array(lever_arms, dtype=float)
        cos_d = np.array([math.cos(d) for d in steers], dtype=float)

        if strategy == "A":
            p_cmd = np.full(4, brake_demand)
        elif strategy == "B":
            p_cmd = np.array([min(brake_demand, u_abs_max[i]) for i in range(4)])
        elif strategy in ("C", "C_cap"):
            denom = float(c_m @ c_m)
            f_dyc = np.clip(brake_demand * f_cap_arr + (mz_des / max(denom, 1e-9)) * c_m, 0.0, f_cap_arr)
            f_up = np.minimum(f_abs_cap, fx_rem) if (strategy == "C_cap" and speed >= params.abs_min_speed_mps) else f_abs_cap
            p_cmd = np.clip(np.minimum(f_dyc, f_up) / np.maximum(f_cap_arr, 1e-6), 0.0, 1.0)
        else:
            f_up = f_cap_arr.copy() if speed < params.abs_min_speed_mps else np.minimum(np.minimum(f_cap_arr, f_abs_cap), fx_rem)
            f_base = np.minimum(brake_demand * f_cap_arr, f_up)
            mz_base = float(c_m @ f_base)
            mz_min = float(np.sum(np.where(c_m < 0.0, c_m * f_up, 0.0)))
            mz_max = float(np.sum(np.where(c_m > 0.0, c_m * f_up, 0.0)))
            mz_target = max(mz_min, min(mz_max, mz_base + mz_des)) if params.qp_mz_mode == "incremental" else mz_des
            fb_des = float(brake_demand * np.sum(f_cap_arr * cos_d))
            f_scale = max(float(np.sum(f_cap_arr)), 1000.0)
            m_scale = max(float(np.sum(f_cap_arr * np.abs(c_m))) * 0.5, 500.0)
            risk = min(1.0, abs(beta) / math.radians(6.0))
            w_m = params.weight_yaw + (params.weight_yaw_high_risk - params.weight_yaw) * risk
            a_b, b_b = cos_d / f_scale, fb_des / f_scale
            a_m, b_m = c_m / m_scale, mz_target / m_scale
            reg = (params.weight_util / 4.0) / (np.maximum(d_grip, 250.0) ** 2)
            H = 2.0 * (params.weight_brake * np.outer(a_b, a_b) + w_m * np.outer(a_m, a_m) + np.diag(reg))
            g_vec = -2.0 * (params.weight_brake * b_b * a_b + w_m * b_m * a_m)
            f_opt, _ = solve_box_qp_4(H, g_vec, np.zeros(4), f_up, x0=f_base)
            p_cmd = np.clip(f_opt / np.maximum(f_cap_arr, 1e-6), 0.0, 1.0)

        alpha_b = 1.0 - math.exp(-FIXED_DT / tau_b) if tau_b > 0 else 1.0
        pressures = pressures + alpha_b * (p_cmd - pressures)
        torques = pressures * t_max
        torque_hist.append(torques.copy())

        for _ in range(substeps):
            fxs, fys, fzs, kappas, steers = eval_forces(u, v, r, omegas, delta_ss, ax, ay)
            fx_body = sum(fxs[i] * math.cos(steers[i]) - fys[i] * math.sin(steers[i]) for i in range(4))
            fy_body = sum(fxs[i] * math.sin(steers[i]) + fys[i] * math.cos(steers[i]) for i in range(4))
            mz_body = sum(
                positions[i][0] * (fxs[i] * math.sin(steers[i]) + fys[i] * math.cos(steers[i]))
                - positions[i][1] * (fxs[i] * math.cos(steers[i]) - fys[i] * math.sin(steers[i]))
                for i in range(4)
            )
            ax, ay = fx_body / m, fy_body / m
            u_new = max(0.0, u + (ax + r * v) * sub_dt)
            v_new = v + (ay - r * u) * sub_dt
            r_new = r + (mz_body / iz) * sub_dt
            for i in range(4):
                t_b_eff = torques[i] if omegas[i] > 0.05 else min(torques[i], max(0.0, -r_w * fxs[i]))
                omegas[i] = max(0.0, omegas[i] + ((-t_b_eff - r_w * fxs[i]) / i_w) * sub_dt)
            dist += math.hypot(u, v) * sub_dt
            u, v, r = u_new, v_new, r_new

        t_brake += FIXED_DT
        if math.hypot(u, v) >= 2.0:
            valid_betas.append(abs(math.degrees(math.atan2(v, max(abs(u), 1.0)))))
            yaw_errs.append(abs(r - r_ref))
            fx_acts.append(sum(-fxs[i] * math.cos(steers[i]) for i in range(4)))
            if max(max(0.0, -float(k)) for k in kappas) > 0.20:
                slip20_ticks += 1

    trq_rates = []
    for a_t, b_t in pairwise(torque_hist):
        trq_rates.extend(((b_t - a_t) / FIXED_DT) ** 2)
    valid_peak_beta = max(valid_betas) if valid_betas else 0.0
    return {
        "reason": reason,
        "physical_instability": valid_peak_beta >= 15.0,
        "stopping_m": dist if reason == "stopped" else None,
        "braking_duration_s": t_brake,
        "valid_peak_beta_deg": valid_peak_beta,
        "yaw_rmse_radps": math.sqrt(sum(e * e for e in yaw_errs) / len(yaw_errs)) if yaw_errs else 0.0,
        "fx_actual_mean_N": float(np.mean(fx_acts)) if fx_acts else 0.0,
        "slip_over20_dur_s": slip20_ticks * FIXED_DT,
        "torque_rate_rms_nmps": math.sqrt(sum(trq_rates) / len(trq_rates)) if trq_rates else 0.0,
    }


def main():
    out_dir = ROOT / "logs/course-p2f"
    out_dir.mkdir(parents=True, exist_ok=True)
    ref_cfg = vehicle_design("reference-rwd").config
    gr86_cfg = load_vehicle_config(GR86_CALIBRATED_PATH, REFERENCE_CAR)
    pac52 = parse_carsim_pac52(CARSIM_DATA / "Tires/Pacejka52/Pac52_101.par")

    p_legacy_abs = ControllerParams(abs_mode="legacy_p2", qp_mz_mode="absolute_p2", coord_friction_margin=0.98)
    p_pred_abs = ControllerParams(abs_mode="predictive", qp_mz_mode="absolute_p2", coord_friction_margin=0.98)
    p_legacy_inc = ControllerParams(abs_mode="legacy_p2", qp_mz_mode="incremental", coord_friction_margin=0.98)
    p_v30 = ControllerParams(abs_mode="predictive", qp_mz_mode="incremental", coord_friction_margin=0.98)

    # 1. 高/中/低附着直线制动 ABS 专项验收（主车 80 km/h + 辅车 GR86 80 km/h）
    straight_specs = [
        ("ref_80_mu09", "reference-rwd", ref_cfg, 80.0, 0.9),
        ("ref_80_mu06", "reference-rwd", ref_cfg, 80.0, 0.6),
        ("ref_60_mu03", "reference-rwd", ref_cfg, 60.0, 0.3),
        ("gr86_80_mu06", "gr86-2022-premium-6mt", gr86_cfg, 80.0, 0.6),
    ]
    straight_res = {}
    for name, vid, cfg, v_kph, mu in straight_specs:
        straight_res[name] = {
            "A_no_abs": run_cd(vid, cfg, "A", maneuver="braking", speed_kph=v_kph, friction=mu, params=p_v30),
            "B_legacy": run_cd(vid, cfg, "B", maneuver="braking", speed_kph=v_kph, friction=mu, params=p_legacy_abs),
            "B_predictive": run_cd(vid, cfg, "B", maneuver="braking", speed_kph=v_kph, friction=mu, params=p_v30),
        }

    # 2. 四组分析工况：2×2 联合修复验收 + v3.0 五策略公平对照（A/B/C/C_cap/D）
    cases = [
        ("ref_80_R80_mu09_d065", "reference-rwd", ref_cfg, 80.0, 80.0, 0.9, 0.65),
        ("ref_60_R80_mu09_d100", "reference-rwd", ref_cfg, 60.0, 80.0, 0.9, 1.00),
        ("gr86_60_R80_mu06_d100", "gr86-2022-premium-6mt", gr86_cfg, 60.0, 80.0, 0.6, 1.00),
        ("ref_40_R50_mu03_d100", "reference-rwd", ref_cfg, 40.0, 50.0, 0.3, 1.00),
    ]
    joint_2x2 = {}
    v30_five = {}
    for cname, vid, cfg, v_kph, rad, mu, d in cases:
        joint_2x2[cname] = {
            "D_orig_p2": run_cd(vid, cfg, "D", maneuver="steady_cornering_braking", speed_kph=v_kph, radius_m=rad, friction=mu, brake_demand=d, params=p_legacy_abs),
            "D_abs_only": run_cd(vid, cfg, "D", maneuver="steady_cornering_braking", speed_kph=v_kph, radius_m=rad, friction=mu, brake_demand=d, params=p_pred_abs),
            "D_qp_only": run_cd(vid, cfg, "D", maneuver="steady_cornering_braking", speed_kph=v_kph, radius_m=rad, friction=mu, brake_demand=d, params=p_legacy_inc),
            "D_joint_v30": run_cd(vid, cfg, "D", maneuver="steady_cornering_braking", speed_kph=v_kph, radius_m=rad, friction=mu, brake_demand=d, params=p_v30),
        }
        v30_five[cname] = {
            strat: (
                joint_2x2[cname]["D_joint_v30"] if strat == "D"
                else run_cd(vid, cfg, strat, maneuver="steady_cornering_braking", speed_kph=v_kph, radius_m=rad, friction=mu, brake_demand=d, params=p_v30)
            )
            for strat in ("A", "B", "C", "C_cap", "D")
        }

    # 3. 同一独立 7-DOF 整车仅切换轮胎（CoastalDrive 轮胎 vs CarSim Pac52 轮胎）控制变量实验
    tire_swap = {}
    for cname, _, cfg, v_kph, rad, mu, d in cases:
        tire_swap[cname] = {"cd_tire": {}, "pac52_tire": {}}
        for tmode, key in (("coastaldrive", "cd_tire"), ("pac52", "pac52_tire")):
            for strat in ("A", "B", "C", "C_cap", "D"):
                tire_swap[cname][key][strat] = run_7dof_with_tire(
                    cfg, pac52, tire_model=tmode, strategy=strat,
                    speed_kph=v_kph, radius_m=rad, mu=mu, brake_demand=d, params=p_v30,
                )

    # 绘图 1：直线制动 ABS 验收
    configure_matplotlib()
    fig, axes = plt.subplots(1, 3, figsize=(15, 4.6))
    x_s = np.arange(len(straight_specs))
    ws = 0.25
    for idx, (k, lb, col) in enumerate([
        ("A_no_abs", "A 无ABS", "#777777"),
        ("B_legacy", "B 旧简易ABS", "#ff7f0e"),
        ("B_predictive", "B 改进三态预测ABS", "#1f77b4"),
    ]):
        axes[0].bar(x_s + (idx - 1) * ws, [straight_res[n][k]["stopping_m"] or 0.0 for n, *_ in straight_specs], ws, label=lb, color=col)
        axes[1].bar(x_s + (idx - 1) * ws, [straight_res[n][k]["slip_over20_dur_s"] or 0.0 for n, *_ in straight_specs], ws, label=lb, color=col)
        axes[2].bar(x_s + (idx - 1) * ws, [straight_res[n][k]["torque_rate_rms_nmps"] or 0.0 for n, *_ in straight_specs], ws, label=lb, color=col)
    axes[0].set_title("直线制动停车距离 (m)")
    axes[1].set_title("过滑移(>20%)累计时长 (s)")
    axes[2].set_title("制动转矩变化率 RMS (N·m/s)")
    for ax in axes:
        ax.set_xticks(x_s, [n for n, *_ in straight_specs], fontsize=8.5)
        ax.grid(True, axis="y", alpha=0.3)
        ax.legend(fontsize=8)
    fig.suptitle("P2F 直线紧急制动 ABS 研究基线验收（高/中/低附着，双车）", fontsize=11.5)
    fig.tight_layout()
    fig.savefig(out_dir / "01_straight_abs_acceptance.png")
    plt.close(fig)

    # 绘图 2：2×2 联合修复矩阵 + v3.0 五策略
    short = {"ref_80_R80_mu09_d065": "主车80/μ0.9", "ref_60_R80_mu09_d100": "主车60/μ0.9",
             "gr86_60_R80_mu06_d100": "GR86 60/μ0.6", "ref_40_R50_mu03_d100": "主车40/μ0.3"}
    x = np.arange(len(cases))
    w = 0.14
    fig, axes = plt.subplots(1, 3, figsize=(15.5, 4.8))
    plot_items = [
        ("C (v3.0)", lambda c: v30_five[c]["C"], "#ff7f0e"),
        ("C_cap (v3.0)", lambda c: v30_five[c]["C_cap"], "#d62728"),
        ("D 原P2", lambda c: joint_2x2[c]["D_orig_p2"], "#9467bd"),
        ("D 仅修ABS", lambda c: joint_2x2[c]["D_abs_only"], "#8c564b"),
        ("D 仅修QP", lambda c: joint_2x2[c]["D_qp_only"], "#17becf"),
        ("D 联合v3.0", lambda c: joint_2x2[c]["D_joint_v30"], "#2ca02c"),
    ]
    for idx, (lb, fn, col) in enumerate(plot_items):
        axes[0].bar(x + (idx - 2.5) * w, [fn(c)["stopping_m"] or 0.0 for c, *_ in cases], w, label=lb, color=col)
        axes[1].bar(x + (idx - 2.5) * w, [fn(c)["valid_peak_beta_deg"] or 0.0 for c, *_ in cases], w, label=lb, color=col)
        axes[2].bar(x + (idx - 2.5) * w, [fn(c)["yaw_rmse_radps"] or 0.0 for c, *_ in cases], w, label=lb, color=col)
    axes[0].set_title("停车距离 (m)")
    axes[1].set_title("有效峰值 |β| (deg)")
    axes[2].set_title("横摆角速度 RMSE (rad/s)")
    for ax in axes:
        ax.set_xticks(x, [short[c] for c, *_ in cases], fontsize=8.5)
        ax.grid(True, axis="y", alpha=0.3)
        ax.legend(fontsize=7.3)
    fig.suptitle("P2F 2×2 联合修复验收与 course-ctrl-v3.0 对照（CoastalDrive, η=0.98, w_M=14/36）", fontsize=11.5)
    fig.tight_layout()
    fig.savefig(out_dir / "02_2x2_joint_verification.png")
    plt.close(fig)

    # 绘图 3：同一独立 7-DOF 仅切换轮胎的控制变量实验
    fig, axes = plt.subplots(2, 2, figsize=(14.5, 8.6))
    strats = [("B", "#1f77b4"), ("C", "#ff7f0e"), ("C_cap", "#d62728"), ("D", "#2ca02c")]
    w4 = 0.19
    for r_i, (tkey, tlabel) in enumerate([
        ("cd_tire", "同一 7-DOF 整车 + CoastalDrive 轮胎（各向同性圆，抱死保 91%）"),
        ("pac52_tire", "同一 7-DOF 整车 + CarSim Pac5.2 轮胎（各向异性 μx/μy=1.15，抱死保 75%）"),
    ]):
        for idx, (st, col) in enumerate(strats):
            axes[r_i, 0].bar(x + (idx - 1.5) * w4, [tire_swap[c][tkey][st]["stopping_m"] or 0.0 for c, *_ in cases], w4, label=st, color=col)
            axes[r_i, 1].bar(x + (idx - 1.5) * w4, [tire_swap[c][tkey][st]["valid_peak_beta_deg"] or 0.0 for c, *_ in cases], w4, label=st, color=col)
        axes[r_i, 0].set_title(f"{tlabel} — 停车距离 (m)")
        axes[r_i, 1].set_title(f"{tlabel} — 有效峰值 |β| (deg)")
        for c_i in range(2):
            axes[r_i, c_i].set_xticks(x, [short[c] for c, *_ in cases], fontsize=8.5)
            axes[r_i, c_i].grid(True, axis="y", alpha=0.3)
            axes[r_i, c_i].legend(fontsize=8)
    fig.suptitle("P2F 严格控制变量实验：同一 7-DOF 整车模型下仅切换轮胎模型对策略排序的独立影响", fontsize=11.5)
    fig.tight_layout()
    fig.savefig(out_dir / "03_same_7dof_tire_swap.png")
    plt.close(fig)

    summary = {
        "schema": "course-p2f-joint-verify-v1",
        "controller_version": CONTROLLER_VERSION,
        "runtime": runtime_fingerprint(),
        "straight_abs_acceptance": straight_res,
        "joint_2x2_coastaldrive": joint_2x2,
        "v30_five_strategies_coastaldrive": v30_five,
        "same_7dof_tire_swap": tire_swap,
    }
    (out_dir / "p2f_verify_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
        encoding="utf-8",
    )
    print(json.dumps({"output": str(out_dir), "controller_version": CONTROLLER_VERSION}, ensure_ascii=False))


if __name__ == "__main__":
    main()
