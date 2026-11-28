"""课程 P4-A：M1 Lab 标准 Pacejka 5.2 非圆轮胎升级的六项基础校核、CarSim 叠加对照与步长收敛性检查。

输出至 logs/course-p4-tire/：
- p4a_tire_validation.json（全量量化校核报告）
- 01_pac52_six_curves_parity.png（6 类曲线：M1 pacejka52 vs CarSim Pac52_101.par vs M1 isotropic_circle）
- 02_vehicle_checks_and_substeps.png（整车直线制动对照 + 载荷转移 + tire_substeps=1/2/4 步长收敛）
"""

from __future__ import annotations

import json
import math
import sys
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

from chassis_controllers import make_course_controller
from lab_experiment import LabExperiment, LabOptions
from lab_metrics import braking_phase_metrics
from tire_forces import tire_force
from tire_pacejka52 import (
    CARSIM_PAC52_101,
    PAC52_ANISOTROPY_RATIO,
    PAC52_NOMINAL_MU,
    pacejka52_peak_limits,
    pacejka52_stiffness,
)
from vehicle_designs import vehicle_design

G = 9.81
OUT_DIR = ROOT / "logs" / "course-p4-tire"


def configure_matplotlib() -> None:
    plt.rcParams["font.sans-serif"] = ["DengXian", "Microsoft YaHei", "DejaVu Sans"]
    plt.rcParams["axes.unicode_minus"] = False
    plt.rcParams["figure.dpi"] = 150


def run_tire_six_curve_parity() -> tuple[dict, dict]:
    """核对 M1 pacejka52 与 CarSim Pac52_101.par 六类曲线逐位一致性，并与原正圆轮胎对比。"""
    base_cfg = vehicle_design("reference-rwd").config
    cfg_iso = replace(base_cfg, tire_model="isotropic_circle")
    cfg_p52 = replace(base_cfg, tire_model="pacejka52")

    pac_file_path = CARSIM_DATA / "Tires" / "Pacejka52" / "Pac52_101.par"
    pac_carsim = parse_carsim_pac52(pac_file_path) if pac_file_path.is_file() else dict(CARSIM_PAC52_101)

    fz0 = 4100.0
    mu_nom = PAC52_NOMINAL_MU  # 0.9675 -> mu_scale = 1.0

    # 1. 纯纵滑 Fx(κ)
    kappas = np.linspace(-1.0, 1.0, 201)
    fx_p52 = np.array([tire_force(float(k), 0.0, fz0, mu_nom, cfg_p52)[0] for k in kappas])
    fx_cs = np.array([pacejka52_combined_iso(float(k), 0.0, fz0, pac_carsim, mu_scale=1.0)[0] for k in kappas])
    fx_iso = np.array([tire_force(float(k), 0.0, fz0, mu_nom, cfg_iso)[0] for k in kappas])
    pure_x_parity_err = float(np.max(np.abs(fx_p52 - fx_cs)))
    pure_x_sym_err = float(np.max(np.abs(fx_p52 + fx_p52[::-1])))
    fx_peak = float(np.max(fx_p52))
    fx_lock = float(abs(fx_p52[0]))
    lock_drop_p52_pct = 100.0 * (fx_lock - fx_peak) / fx_peak
    fx_iso_peak = float(np.max(fx_iso))
    fx_iso_lock = float(abs(fx_iso[0]))
    lock_drop_iso_pct = 100.0 * (fx_iso_lock - fx_iso_peak) / fx_iso_peak

    # 小滑移刚度检查
    hk = 1e-4
    kx_num = (tire_force(hk, 0.0, fz0, mu_nom, cfg_p52)[0] - tire_force(-hk, 0.0, fz0, mu_nom, cfg_p52)[0]) / (2 * hk)
    kx_th, ky_th = pacejka52_stiffness(fz0)
    kx_rel_err = abs(kx_num - kx_th) / kx_th

    # 2. 纯侧偏 Fy(α)
    alphas_deg = np.linspace(-18.0, 18.0, 181)
    fy_p52 = np.array([tire_force(0.0, math.radians(float(a)), fz0, mu_nom, cfg_p52)[1] for a in alphas_deg])
    fy_cs = np.array([pacejka52_combined_iso(0.0, math.radians(float(a)), fz0, pac_carsim, mu_scale=1.0)[1] for a in alphas_deg])
    fy_iso = np.array([tire_force(0.0, math.radians(float(a)), fz0, mu_nom, cfg_iso)[1] for a in alphas_deg])
    pure_y_parity_err = float(np.max(np.abs(fy_p52 - fy_cs)))
    pure_y_sym_err = float(np.max(np.abs(fy_p52 + fy_p52[::-1])))
    fy_peak = float(np.max(np.abs(fy_p52)))
    ha = 1e-4
    ky_num = -(tire_force(0.0, ha, fz0, mu_nom, cfg_p52)[1] - tire_force(0.0, -ha, fz0, mu_nom, cfg_p52)[1]) / (2 * ha)
    ky_rel_err = abs(ky_num - ky_th) / ky_th

    # 3. 联合滑移 Fx(κ | α) 与 4. Fy(α | κ)
    comb_fx = {}
    comb_fy = {}
    comb_parity_err = 0.0
    for a_deg in (0.0, 4.0, 8.0, 12.0):
        a_rad = math.radians(a_deg)
        arr_p = np.array([tire_force(float(k), a_rad, fz0, mu_nom, cfg_p52)[0] for k in kappas])
        arr_c = np.array([pacejka52_combined_iso(float(k), a_rad, fz0, pac_carsim, mu_scale=1.0)[0] for k in kappas])
        comb_parity_err = max(comb_parity_err, float(np.max(np.abs(arr_p - arr_c))))
        comb_fx[a_deg] = (arr_p, arr_c)
    for k_val in (0.0, -0.08, -0.20, -1.0):
        arr_p = np.array([tire_force(k_val, math.radians(float(a)), fz0, mu_nom, cfg_p52)[1] for a in alphas_deg])
        arr_c = np.array([pacejka52_combined_iso(k_val, math.radians(float(a)), fz0, pac_carsim, mu_scale=1.0)[1] for a in alphas_deg])
        comb_parity_err = max(comb_parity_err, float(np.max(np.abs(arr_p - arr_c))))
        comb_fy[k_val] = (arr_p, arr_c)

    # 固定 α=6° 侧向力塌陷机理
    fy_a6_free = abs(tire_force(0.0, math.radians(6.0), fz0, mu_nom, cfg_p52)[1])
    fy_a6_opt = abs(tire_force(-0.08, math.radians(6.0), fz0, mu_nom, cfg_p52)[1])
    fy_a6_lock = abs(tire_force(-1.0, math.radians(6.0), fz0, mu_nom, cfg_p52)[1])

    # 5. Fx-Fy 联合摩擦椭圆包络（扫描多组 α 与 κ）
    env_p52_x, env_p52_y = [], []
    env_iso_x, env_iso_y = [], []
    for a_deg in (-14.0, -10.0, -6.0, -3.0, 0.0, 3.0, 6.0, 10.0, 14.0):
        a_rad = math.radians(a_deg)
        for k in np.linspace(-1.0, 1.0, 61):
            fx1, fy1 = tire_force(float(k), a_rad, fz0, mu_nom, cfg_p52)
            fx2, fy2 = tire_force(float(k), a_rad, fz0, mu_nom, cfg_iso)
            env_p52_x.append(fx1)
            env_p52_y.append(fy1)
            env_iso_x.append(fx2)
            env_iso_y.append(fy2)

    # 6. 轮荷敏感度 μ_peak(Fz)
    fz_grid = np.linspace(1200.0, 7000.0, 30)
    mux_p52 = [pacejka52_peak_limits(float(fz), mu_nom)[0] / float(fz) for fz in fz_grid]
    muy_p52 = [pacejka52_peak_limits(float(fz), mu_nom)[1] / float(fz) for fz in fz_grid]
    mu_iso_eff = [
        (float(mu_nom) * (float(fz) / cfg_iso.tire_reference_load) ** (cfg_iso.tire_peak_load_exponent - 1.0))
        for fz in fz_grid
    ]

    metrics = {
        "carsim_source_file_present": pac_file_path.is_file(),
        "nominal_fz_N": fz0,
        "nominal_mu": mu_nom,
        "pure_longitudinal_parity_max_err_N": pure_x_parity_err,
        "pure_longitudinal_odd_sym_err_N": pure_x_sym_err,
        "pure_lateral_parity_max_err_N": pure_y_parity_err,
        "pure_lateral_odd_sym_err_N": pure_y_sym_err,
        "combined_slip_parity_max_err_N": comb_parity_err,
        "small_slip_kx_rel_err": kx_rel_err,
        "small_angle_ky_rel_err": ky_rel_err,
        "peak_fx_N": fx_peak,
        "peak_fy_N": fy_peak,
        "anisotropy_ratio_measured": fx_peak / fy_peak,
        "anisotropy_ratio_nominal": PAC52_ANISOTROPY_RATIO,
        "lock_drop_pacejka52_pct": lock_drop_p52_pct,
        "lock_drop_isotropic_pct": lock_drop_iso_pct,
        "alpha6_fy_retention_kappa_neg008": fy_a6_opt / fy_a6_free,
        "alpha6_fy_retention_kappa_neg100": fy_a6_lock / fy_a6_free,
        "sublinear_load_sensitivity_x": mux_p52[-1] < mux_p52[0],
        "sublinear_load_sensitivity_y": muy_p52[-1] < muy_p52[0],
    }
    plot_data = {
        "kappas": kappas, "fx_p52": fx_p52, "fx_cs": fx_cs, "fx_iso": fx_iso,
        "alphas_deg": alphas_deg, "fy_p52": fy_p52, "fy_cs": fy_cs, "fy_iso": fy_iso,
        "comb_fx": comb_fx, "comb_fy": comb_fy,
        "env_p52": (env_p52_x, env_p52_y), "env_iso": (env_iso_x, env_iso_y),
        "fz_grid": fz_grid, "mux_p52": mux_p52, "muy_p52": muy_p52, "mu_iso_eff": mu_iso_eff,
    }
    return metrics, plot_data


def run_vehicle_checks_and_substeps() -> dict:
    """运行 M1 整车 4-6 项校核（载荷转移、直线制动对比、稳态定圆）与 tire_substeps=1/2/4 步长一致性。"""
    base_cfg = vehicle_design("reference-rwd").config
    m = float(base_cfg.mass)
    L = float(base_cfg.wheelbase)
    hg = float(base_cfg.center_of_mass_height)
    b = L * float(base_cfg.front_weight_share)
    mean_track = 0.5 * sum(base_cfg.wheel_track_widths)

    # Check 4 & 5: 直线制动矩阵（80 km/h，μ=0.3/0.6/0.9，ABS 开/关，比较 isotropic_circle vs pacejka52）
    straight_rows = []
    long_load_transfer = None
    for tm in ("isotropic_circle", "pacejka52"):
        for mu in (0.3, 0.6, 0.9):
            for abs_on in (False, True):
                run = LabExperiment(LabOptions(
                    vehicle_id="reference-rwd",
                    maneuver="braking",
                    speed_kph=80.0,
                    friction=mu,
                    duration=15.0,
                    abs_enabled=abs_on,
                    esc_enabled=False,
                    tire_model=tm,
                ))
                try:
                    while not run.done:
                        run.step()
                    bp = braking_phase_metrics(run.samples, run.snapshots, run.summary()["options"], run.reason)
                    row = {
                        "tire_model": tm,
                        "mu": mu,
                        "abs_enabled": abs_on,
                        "reason": run.reason,
                        "stopping_distance_m": bp.get("stopping_distance_m"),
                        "braking_duration_s": bp.get("braking_duration_s"),
                    }
                    straight_rows.append(row)
                    # 记录 pacejka52 0.6 ABS 中段纵载荷转移校核
                    if tm == "pacejka52" and mu == 0.6 and abs_on:
                        mid = run.snapshots[len(run.snapshots) // 2]
                        p = mid.player
                        fzs = [float(c.normal_load) for c in p.wheel_contacts]
                        fz_f_sim = fzs[0] + fzs[1]
                        fz_tot = sum(fzs)
                        decel = -float(p.acceleration)
                        fz_f_th = (m * G * b + m * decel * hg) / L
                        long_load_transfer = {
                            "decel_mps2": decel,
                            "total_load_over_mg": fz_tot / (m * G),
                            "fz_front_sim_N": fz_f_sim,
                            "fz_front_theory_N": fz_f_th,
                            "fz_front_rel_err": abs(fz_f_sim - fz_f_th) / max(fz_f_th, 1.0),
                        }
                finally:
                    run.close()

    # Check 6: 稳态定圆运动学与横向载荷转移（R=80 m, μ=0.9, v=40/60 km/h）
    circle_rows = []
    for v_kph in (40.0, 60.0):
        run = LabExperiment(LabOptions(
            vehicle_id="reference-rwd",
            maneuver="constant_radius",
            speed_kph=v_kph,
            radius_m=80.0,
            friction=0.9,
            duration=8.0,
            abs_enabled=False,
            esc_enabled=False,
            tire_model="pacejka52",
        ))
        try:
            while not run.done:
                run.step()
            tail = run.snapshots[-120:]
            v_mean = float(np.mean([math.hypot(*s.player.velocity[:2]) for s in tail]))
            r_mean = float(np.mean([abs(float(s.player.dynamics.yaw_rate)) for s in tail]))
            ay_mean = float(np.mean([abs(float(s.player.lateral_acceleration)) for s in tail]))
            fz_outer = float(np.mean([float(s.player.wheel_contacts[0].normal_load) + float(s.player.wheel_contacts[2].normal_load) for s in tail]))
            fz_inner = float(np.mean([float(s.player.wheel_contacts[1].normal_load) + float(s.player.wheel_contacts[3].normal_load) for s in tail]))
            r_kin = v_mean / 80.0
            ay_kin = v_mean * v_mean / 80.0
            diff_sim = abs(fz_outer - fz_inner)
            diff_th = 2.0 * m * ay_mean * hg / mean_track
            circle_rows.append({
                "speed_kph": v_kph,
                "v_mean_mps": v_mean,
                "yaw_rate_sim_radps": r_mean,
                "yaw_rate_kin_radps": r_kin,
                "yaw_rate_kin_rel_err": abs(r_mean - r_kin) / r_kin,
                "ay_sim_mps2": ay_mean,
                "ay_kin_mps2": ay_kin,
                "ay_kin_rel_err": abs(ay_mean - ay_kin) / ay_kin,
                "total_load_over_mg": (fz_outer + fz_inner) / (m * G),
                "lat_load_diff_rel_err": abs(diff_sim - diff_th) / max(diff_th, 1.0),
            })
        finally:
            run.close()

    # Check 7: tire_substeps = 1 / 2 / 4 步长收敛性检查（直线 + 弯道制动）
    substep_rows = {"straight_80_mu06": [], "corner_70_R80_mu06_D": []}
    for sub in (1, 2, 4):
        cfg_sub = replace(base_cfg, tire_model="pacejka52", tire_substeps=sub)
        # 直线
        t0 = perf_counter()
        run = LabExperiment(
            LabOptions(maneuver="braking", speed_kph=80.0, friction=0.6, duration=10.0, abs_enabled=True, esc_enabled=False),
            config=cfg_sub,
        )
        try:
            while not run.done:
                run.step()
            bp = braking_phase_metrics(run.samples, run.snapshots, run.summary()["options"], run.reason)
            substep_rows["straight_80_mu06"].append({
                "tire_substeps": sub,
                "reason": run.reason,
                "stopping_distance_m": bp.get("stopping_distance_m"),
                "wall_s": perf_counter() - t0,
            })
        finally:
            run.close()

        # 弯道制动 D
        t0 = perf_counter()
        run = LabExperiment(
            LabOptions(maneuver="steady_cornering_braking", speed_kph=70.0, radius_m=80.0, friction=0.6,
                       duration=12.0, abs_enabled=False, esc_enabled=False),
            config=cfg_sub,
            controller=make_course_controller("D"),
        )
        try:
            while not run.done:
                run.step()
            bp = braking_phase_metrics(
                run.samples, run.snapshots, run.summary()["options"], run.reason,
                brake_onset_tick=run.brake_onset_tick, controller_trace=run.controller_trace,
            )
            substep_rows["corner_70_R80_mu06_D"].append({
                "tire_substeps": sub,
                "reason": run.reason,
                "stopping_distance_m": bp.get("stopping_distance_m"),
                "valid_peak_beta_deg": bp.get("valid_speed_peak_abs_beta_deg"),
                "yaw_rmse_radps": bp.get("yaw_rate_rmse_radps"),
                "wall_s": perf_counter() - t0,
            })
        finally:
            run.close()

    # Check 8: 历史基线回归检查（切回 isotropic_circle 对比 P3 存档，含 onset_sha256 逐位核对）
    p3_csv = ROOT / "logs" / "course-p3" / "p3_m1_primary.csv"
    regression = {"checked": False}
    if p3_csv.is_file():
        import csv
        with p3_csv.open(encoding="utf-8-sig") as f:
            target_row = next(
                (r for r in csv.DictReader(f) if r["scenario_id"] == "ref_60_R80_mu06_d100" and r["strategy"] == "D"),
                None,
            )
        if target_row is not None:
            run = LabExperiment(
                LabOptions(
                    vehicle_id="reference-rwd", maneuver="steady_cornering_braking",
                    speed_kph=60.0, radius_m=80.0, friction=0.6, brake_demand=1.0,
                    duration=12.0, abs_enabled=False, esc_enabled=False,
                    tire_model="isotropic_circle",
                ),
                controller=make_course_controller("D"),
            )
            try:
                while not run.done:
                    run.step()
                bp = braking_phase_metrics(
                    run.samples, run.snapshots, run.summary()["options"], run.reason,
                    brake_onset_tick=run.brake_onset_tick, controller_trace=run.controller_trace,
                )
                ref_stop = float(target_row["stopping_m"])
                ref_beta = float(target_row["valid_peak_beta_deg"])
                ref_yaw = float(target_row["yaw_rmse_radps"])
                cur_stop = float(bp["stopping_distance_m"])
                cur_beta = float(bp["valid_speed_peak_abs_beta_deg"])
                cur_yaw = float(bp["yaw_rate_rmse_radps"])
                regression = {
                    "checked": True,
                    "case": "ref_60_R80_mu06_d100 / D / isotropic_circle",
                    "onset_sha256_exact_match": run.brake_onset_state_sha256 == target_row["onset_sha256"],
                    "p3_stop_m": ref_stop, "cur_stop_m": cur_stop, "stop_abs_diff_m": abs(cur_stop - ref_stop),
                    "p3_beta_deg": ref_beta, "cur_beta_deg": cur_beta, "beta_abs_diff_deg": abs(cur_beta - ref_beta),
                    "p3_yaw_rmse": ref_yaw, "cur_yaw_rmse": cur_yaw, "yaw_abs_diff": abs(cur_yaw - ref_yaw),
                }
            finally:
                run.close()

    return {
        "check4_longitudinal_load_transfer": long_load_transfer,
        "check5_straight_braking": straight_rows,
        "check6_steady_circle": circle_rows,
        "check7_substep_sensitivity": substep_rows,
        "check8_isotropic_regression": regression,
    }


def save_plots(tire_metrics: dict, plot_data: dict, veh_report: dict) -> None:
    configure_matplotlib()

    # 图 1：6 类曲线与 CarSim Pac52_101.par 叠加对照
    fig, axes = plt.subplots(2, 3, figsize=(16.0, 9.5))

    ax = axes[0, 0]
    ax.plot(plot_data["kappas"], plot_data["fx_iso"], "--", color="#94A3B8", lw=1.8, label="M1 原各向同性正圆")
    ax.plot(plot_data["kappas"], plot_data["fx_cs"], "-", color="#1D4ED8", lw=3.0, alpha=0.55, label="CarSim Pac52_101.par")
    ax.plot(plot_data["kappas"], plot_data["fx_p52"], ":", color="#DC2626", lw=2.0, label="M1 新 pacejka52 (重合)")
    ax.set_title(f"1. 纯纵滑 Fx(κ) | 抱死掉力 {tire_metrics['lock_drop_pacejka52_pct']:.1f}%", fontweight="bold")
    ax.set_xlabel("纵向滑移率 κ")
    ax.set_ylabel("Fx (N)")
    ax.grid(alpha=0.25)
    ax.legend(fontsize=8.2, frameon=False)

    ax = axes[0, 1]
    ax.plot(plot_data["alphas_deg"], plot_data["fy_iso"], "--", color="#94A3B8", lw=1.8, label="M1 原正圆")
    ax.plot(plot_data["alphas_deg"], plot_data["fy_cs"], "-", color="#1D4ED8", lw=3.0, alpha=0.55, label="CarSim Pac52_101.par")
    ax.plot(plot_data["alphas_deg"], plot_data["fy_p52"], ":", color="#DC2626", lw=2.0, label="M1 新 pacejka52 (重合)")
    ax.set_title("2. 纯侧偏 Fy(α) | 侧向刚度与饱和特性", fontweight="bold")
    ax.set_xlabel("侧偏角 α (deg)")
    ax.set_ylabel("Fy (N)")
    ax.grid(alpha=0.25)
    ax.legend(fontsize=8.2, frameon=False)

    ax = axes[0, 2]
    colors_a = ["#0F766E", "#2563EB", "#D97706", "#DC2626"]
    for col, (a_deg, (arr_p, arr_c)) in zip(colors_a, plot_data["comb_fx"].items(), strict=True):
        ax.plot(plot_data["kappas"], arr_c, "-", color=col, lw=2.5, alpha=0.45)
        ax.plot(plot_data["kappas"], arr_p, "--", color=col, lw=1.5, label=f"α={a_deg:g}°")
    ax.set_title("3. 联合纵滑 Fx(κ|α)（实线CarSim/虚线M1）", fontweight="bold")
    ax.set_xlabel("纵向滑移率 κ")
    ax.set_ylabel("Fx (N)")
    ax.grid(alpha=0.25)
    ax.legend(fontsize=8.2, frameon=False)

    ax = axes[1, 0]
    for col, (k_val, (arr_p, arr_c)) in zip(colors_a, plot_data["comb_fy"].items(), strict=True):
        ax.plot(plot_data["alphas_deg"], arr_c, "-", color=col, lw=2.5, alpha=0.45)
        ax.plot(plot_data["alphas_deg"], arr_p, "--", color=col, lw=1.5, label=f"κ={k_val:g}")
    ax.set_title("4. 联合侧偏 Fy(α|κ)（实线CarSim/虚线M1）", fontweight="bold")
    ax.set_xlabel("侧偏角 α (deg)")
    ax.set_ylabel("Fy (N)")
    ax.grid(alpha=0.25)
    ax.legend(fontsize=8.2, frameon=False)

    ax = axes[1, 1]
    ax.scatter(plot_data["env_iso"][1], plot_data["env_iso"][0], s=4, alpha=0.35, color="#94A3B8", label="M1 原正圆 (μx/μy=1.00)")
    ax.scatter(plot_data["env_p52"][1], plot_data["env_p52"][0], s=5, alpha=0.55, color="#0F766E", label=f"M1 新 pacejka52 (μx/μy={tire_metrics['anisotropy_ratio_measured']:.2f})")
    ax.set_title("5. Fx–Fy 联合摩擦包络（非圆椭圆 vs 正圆）", fontweight="bold")
    ax.set_xlabel("侧向力 Fy (N)")
    ax.set_ylabel("纵向力 Fx (N)")
    ax.set_aspect("equal", adjustable="box")
    ax.grid(alpha=0.25)
    ax.legend(fontsize=8.2, frameon=False)

    ax = axes[1, 2]
    ax.plot(plot_data["fz_grid"], plot_data["mu_iso_eff"], "--", color="#94A3B8", lw=1.8, label="M1 原正圆等效 μ")
    ax.plot(plot_data["fz_grid"], plot_data["mux_p52"], "-", color="#DC2626", lw=2.0, label="Pac52 纵向 μx(Fz)")
    ax.plot(plot_data["fz_grid"], plot_data["muy_p52"], "-", color="#2563EB", lw=2.0, label="Pac52 侧向 μy(Fz)")
    ax.set_title("6. 轮荷敏感度 μ_peak(Fz)（Fz0=4100 N）", fontweight="bold")
    ax.set_xlabel("法向载荷 Fz (N)")
    ax.set_ylabel("等效峰值附着系数")
    ax.grid(alpha=0.25)
    ax.legend(fontsize=8.2, frameon=False)

    fig.suptitle(
        f"P4-A：M1 Lab 标准 Pacejka 5.2 非圆轮胎与 CarSim Pac52_101.par 六类曲线叠加核对（最大误差 {max(tire_metrics['pure_longitudinal_parity_max_err_N'], tire_metrics['pure_lateral_parity_max_err_N'], tire_metrics['combined_slip_parity_max_err_N']):.2e} N）",
        fontsize=12.5, fontweight="bold",
    )
    plt.tight_layout()
    fig.savefig(OUT_DIR / "01_pac52_six_curves_parity.png", dpi=150)
    plt.close(fig)

    # 图 2：整车直线制动对比（原正圆 vs Pac52）+ 步长收敛性
    fig, axes = plt.subplots(1, 3, figsize=(15.5, 4.8))

    # 2a: 直线制动距离（80 km/h，ABS 开/关，原正圆 vs Pac52）
    ax = axes[0]
    mus = [0.3, 0.6, 0.9]
    x = np.arange(len(mus))
    rows = veh_report["check5_straight_braking"]
    def get_d(tm, mu, abs_on):
        return next(r["stopping_distance_m"] for r in rows if r["tire_model"] == tm and r["mu"] == mu and r["abs_enabled"] == abs_on)
    w = 0.19
    ax.bar(x - 1.5 * w, [get_d("isotropic_circle", m, False) for m in mus], w, label="正圆·无ABS", color="#CBD5E1")
    ax.bar(x - 0.5 * w, [get_d("isotropic_circle", m, True) for m in mus], w, label="正圆·ABS", color="#64748B")
    ax.bar(x + 0.5 * w, [get_d("pacejka52", m, False) for m in mus], w, label="Pac52·无ABS", color="#FCA5A5")
    ax.bar(x + 1.5 * w, [get_d("pacejka52", m, True) for m in mus], w, label="Pac52·ABS", color="#0F766E")
    ax.set_xticks(x)
    ax.set_xticklabels([f"μ={m}" for m in mus])
    ax.set_ylabel("80-0 km/h 停车距离 (m)")
    ax.set_title("直线制动对比：Pac52 抱死掉力更强，ABS 收益更显著", fontsize=10.0, fontweight="bold")
    ax.grid(axis="y", alpha=0.25)
    ax.legend(fontsize=8.0, frameon=False)

    # 2b: 步长敏感性 - 直线与弯道停距
    ax = axes[1]
    subs = [r["tire_substeps"] for r in veh_report["check7_substep_sensitivity"]["straight_80_mu06"]]
    s_str = [r["stopping_distance_m"] for r in veh_report["check7_substep_sensitivity"]["straight_80_mu06"]]
    s_cor = [r["stopping_distance_m"] for r in veh_report["check7_substep_sensitivity"]["corner_70_R80_mu06_D"]]
    ax.plot(subs, s_str, "o-", color="#2563EB", lw=2.0, label="直线制动 80/μ0.6/ABS")
    ax.plot(subs, s_cor, "s-", color="#0F766E", lw=2.0, label="弯道制动 70/R80/μ0.6/D")
    ax.set_xticks(subs)
    ax.set_xlabel("tire_substeps (每 120 Hz 步)")
    ax.set_ylabel("停车距离 (m)")
    ax.set_title("步长一致性：停距收敛（无数值振荡）", fontsize=10.0, fontweight="bold")
    ax.grid(alpha=0.25)
    ax.legend(fontsize=8.2, frameon=False)

    # 2c: 步长敏感性 - 弯道侧偏角与横摆 RMSE
    ax = axes[2]
    b_cor = [r["valid_peak_beta_deg"] for r in veh_report["check7_substep_sensitivity"]["corner_70_R80_mu06_D"]]
    y_cor = [r["yaw_rmse_radps"] * 100.0 for r in veh_report["check7_substep_sensitivity"]["corner_70_R80_mu06_D"]]
    ax.plot(subs, b_cor, "o-", color="#DC2626", lw=2.0, label="有效峰值 |β| (deg)")
    ax.plot(subs, y_cor, "s-", color="#7C3AED", lw=2.0, label="横摆 RMSE ×100 (rad/s)")
    ax.set_xticks(subs)
    ax.set_xlabel("tire_substeps (每 120 Hz 步)")
    ax.set_ylabel("稳定性指标")
    ax.set_title("步长一致性：弯道侧偏与横摆误差收敛", fontsize=10.0, fontweight="bold")
    ax.grid(alpha=0.25)
    ax.legend(fontsize=8.2, frameon=False)

    plt.tight_layout()
    fig.savefig(OUT_DIR / "02_vehicle_checks_and_substeps.png", dpi=150)
    plt.close(fig)


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    t0 = perf_counter()
    tire_metrics, plot_data = run_tire_six_curve_parity()
    veh_report = run_vehicle_checks_and_substeps()
    save_plots(tire_metrics, plot_data, veh_report)
    summary = {
        "wall_seconds": perf_counter() - t0,
        "tire_six_curve_parity": tire_metrics,
        "vehicle_checks": veh_report,
    }
    (OUT_DIR / "p4a_tire_validation.json").write_text(
        json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    print(json.dumps(summary, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
