"""课程项目 P0：六项基础车辆动力学模型校核与步长敏感性分析。

本脚本刻意将「独立解析理论计算」写在本文件内，不调用 src/theory_baselines.py 做内部自证，
并在输出中明确区分三层证据：
1. 内部一致性（对称性、摩擦圆包络、总轮荷守恒、步长收敛）；
2. 独立解析理论校核（教材准静态载荷转移、独立 Magic Formula、独立制动与二自由度稳态方程）；
3. 外部参照与模型局限（GR86 公开媒体干地实测与明确标出的适用边界，不冒充全工况实车真值）。
"""

from __future__ import annotations

import argparse
import csv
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

from driving_modes import REFERENCE_CAR
from lab_experiment import LabExperiment, LabOptions
from lab_records import model_fingerprint
from lab_runtime import runtime_fingerprint
from tire_forces import tire_force
from vehicle_designs import vehicle_design
from vehicle_parameters import load_vehicle_config
from vehicle_state import FIXED_DT, VehicleCommand

G = 9.81
WHEELS = ("fl", "fr", "rl", "rr")
DEFAULT_VEHICLES = ("reference-rwd", "gr86-2022-kc-calibrated")
GR86_CALIBRATED_PATH = ROOT / "assets/game/vehicle-configs/gr86-2022-kc-calibrated.json"

# 2022 GR86 Premium 6MT 公开媒体实测参照（Car & Driver, 2022-01-03）。
# 注意：70-0 mph 与 300 ft 定圆曾作为 gr86-2022-kc-calibrated 的干地标定锚点，
# 100-0 mph 为干地留出盲测参照；低附着（μ=0.3/0.6）与弯道制动无实车时程真值。
GR86_EXTERNAL_DRY_REFS = {
    "source": "Car and Driver (2022-01-03), 2022 Toyota GR86 Premium 6MT",
    "brake_70_0_mph_m": 156.0 * 0.3048,
    "brake_70_0_role": "calibration_anchor",
    "brake_100_0_mph_m": 325.0 * 0.3048,
    "brake_100_0_role": "dry_holdout_reference",
    "skidpad_300ft_g": 0.98,
    "skidpad_300ft_radius_m": 150.0 * 0.3048,
    "skidpad_role": "calibration_anchor",
}


def configure_matplotlib():
    """配置离线无头绘图字体与负号显示。"""
    plt.rcParams["font.sans-serif"] = ["Microsoft YaHei", "SimHei", "DejaVu Sans"]
    plt.rcParams["axes.unicode_minus"] = False
    plt.rcParams["figure.dpi"] = 140


def resolve_course_vehicle(vehicle_id: str) -> tuple[str, object, str]:
    """加载 P0 校核车辆配置，返回 (显示名, VehicleConfig, 参数来源说明)。"""
    if vehicle_id == "reference-rwd":
        design = vehicle_design("reference-rwd")
        return design.name, design.config, "通用后驱设计参考车（对称参数，便于与教材方程逐项对账）"
    if vehicle_id == "gr86-2022-kc-calibrated":
        config = load_vehicle_config(GR86_CALIBRATED_PATH, REFERENCE_CAR)
        return (
            "2022 GR86 Premium 6MT (K&C Calibrated)",
            config,
            "2022 GR86 公开几何/动力 + 干地标定参数（含悬架 K&C）",
        )
    design = vehicle_design(vehicle_id)
    return design.name, design.config, design.basis


# ---------------------------------------------------------------------------
# 独立解析理论公式（与 src/theory_baselines.py 及 C 内核完全独立实现）
# ---------------------------------------------------------------------------

def independent_tire_grip(normal_load: float, mu: float, config) -> float:
    """独立计算带次线性轮荷敏感度的峰值附着力 D(Fz)。"""
    if normal_load <= 0.0:
        return 0.0
    ratio = normal_load / float(config.tire_reference_load)
    return float(mu) * normal_load * (ratio ** (float(config.tire_peak_load_exponent) - 1.0))


def independent_tire_stiffness(normal_load: float, config) -> tuple[float, float]:
    """独立计算纵横向滑移/侧偏刚度 Cx(Fz), Cy(Fz)。"""
    if normal_load <= 0.0:
        return 0.0, 0.0
    ratio = normal_load / float(config.tire_reference_load)
    cx = float(config.longitudinal_stiffness) * (ratio ** float(config.longitudinal_load_exponent))
    cy = float(config.lateral_stiffness) * (ratio ** float(config.lateral_load_exponent))
    return cx, cy


def independent_pure_mf_longitudinal(kappa: float, normal_load: float, mu: float, config) -> float:
    """独立 Magic Formula 纯纵向力解析式。"""
    grip = independent_tire_grip(normal_load, mu, config)
    if grip <= 0.0:
        return 0.0
    cx, _ = independent_tire_stiffness(normal_load, config)
    c_shape = float(config.tire_shape)
    e_curv = float(config.tire_curvature)
    b_factor = cx / (c_shape * grip)
    bx = b_factor * kappa
    return grip * math.sin(c_shape * math.atan(bx - e_curv * (bx - math.atan(bx))))


def independent_pure_mf_lateral(alpha_rad: float, normal_load: float, mu: float, config) -> float:
    """独立 Magic Formula 纯横向力解析式（与轮胎系 Fy = -Cy*tan(alpha) 同口径）。"""
    grip = independent_tire_grip(normal_load, mu, config)
    if grip <= 0.0:
        return 0.0
    _, cy = independent_tire_stiffness(normal_load, config)
    c_shape = float(config.tire_shape)
    e_curv = float(config.tire_curvature)
    b_factor = cy / (c_shape * grip)
    ba = b_factor * math.tan(alpha_rad)
    return -grip * math.sin(c_shape * math.atan(ba - e_curv * (ba - math.atan(ba))))


def independent_longitudinal_load_transfer(mass: float, wheelbase: float, front_weight_share: float,
                                           cg_height: float, decel_mps2: float) -> tuple[float, float]:
    """独立《汽车理论》准静态制动前后轴垂向载荷解析式（decel_mps2 > 0 表示减速）。"""
    b = wheelbase * front_weight_share
    a = wheelbase - b
    fz_front = (mass * G * b + mass * decel_mps2 * cg_height) / wheelbase
    fz_rear = (mass * G * a - mass * decel_mps2 * cg_height) / wheelbase
    return fz_front, fz_rear


def independent_lateral_load_transfer_diff(mass: float, cg_height: float, mean_track: float,
                                           ay_abs_mps2: float) -> float:
    """独立准静态稳态转弯外侧与内侧总轮荷之差 Fz_outer - Fz_inner = 2*m*|ay|*hg/B。"""
    return 2.0 * mass * abs(ay_abs_mps2) * cg_height / mean_track


def independent_braking_theory(v0_mps: float, mu: float, config) -> dict:
    """独立教材直线制动解析基线：理想峰值附着下界 + 固定分配 I-β 同步附着与效率。"""
    m = float(config.mass)
    L = float(config.wheelbase)
    b = L * float(config.front_weight_share)
    a = L - b
    hg = float(config.center_of_mass_height)
    beta = float(config.front_brake_share)
    tau_b = float(config.braking.response_time)

    # 同步附着系数 φ0 = (L*β - b) / hg
    phi0 = (L * beta - b) / hg if hg > 0.0 else None
    # 固定分配 β 下的轴先抱死效率（余志生《汽车理论》第 4 章）
    if mu <= phi0:
        # 前轴先抱死：z_lock = μ*b / (L*β - μ*hg)
        denom = L * beta - mu * hg
        z_first_lock = (mu * b / denom) if denom > 1e-6 else mu
        first_lock_axle = "front"
    else:
        # 后轴先抱死：z_lock = μ*a / (L*(1-β) + μ*hg)
        denom = L * (1.0 - beta) + mu * hg
        z_first_lock = (mu * a / denom) if denom > 1e-6 else mu
        first_lock_axle = "rear"
    efficiency = min(1.0, z_first_lock / mu) if mu > 0.0 else 0.0

    # 计入轮荷次线性敏感度：四轮均载下的有效峰值附着系数略不同于标称 μ
    fz_nom = 0.25 * m * G
    mu_eff_peak = independent_tire_grip(fz_nom, mu, config) / fz_nom
    # 锁死工况（κ=-1）下的单轮有效滑移附着系数
    fx_lock = abs(independent_pure_mf_longitudinal(-1.0, fz_nom, mu, config))
    mu_eff_lock = fx_lock / fz_nom

    # 简化一阶建压有效延迟约 τ_b，忽略风阻和滚阻的解析参考距离
    a_ideal = mu_eff_peak * G
    s_ideal = v0_mps * tau_b + (v0_mps * v0_mps) / (2.0 * a_ideal)
    a_locked = mu_eff_lock * G
    s_locked = v0_mps * tau_b + (v0_mps * v0_mps) / (2.0 * a_locked)
    return {
        "phi0": phi0,
        "first_lock_axle": first_lock_axle,
        "fixed_beta_efficiency": efficiency,
        "mu_eff_peak": mu_eff_peak,
        "mu_eff_lock": mu_eff_lock,
        "ideal_peak_decel_mps2": a_ideal,
        "ideal_peak_stop_m": s_ideal,
        "locked_wheel_decel_mps2": a_locked,
        "locked_wheel_stop_m": s_locked,
    }


def independent_2dof_steady_circle(speed_mps: float, radius_m: float, config) -> dict:
    """独立《汽车理论》二自由度线性单轨模型稳态圆周解析解。"""
    m = float(config.mass)
    L = float(config.wheelbase)
    b = L * float(config.front_weight_share)
    a = L - b
    fz_f_wheel = 0.5 * m * G * (b / L)
    fz_r_wheel = 0.5 * m * G * (a / L)
    _, cy_f = independent_tire_stiffness(fz_f_wheel, config)
    rear_cfg = replace(config, lateral_stiffness=config.rear_lateral_stiffness)
    _, cy_r = independent_tire_stiffness(fz_r_wheel, rear_cfg)
    cf = 2.0 * cy_f
    cr = 2.0 * cy_r

    k_rad_per_mps2 = (m / L) * (b / cf - a / cr)
    k_deg_per_g = math.degrees(k_rad_per_mps2 * G)
    ay = speed_mps * speed_mps / radius_m
    r_kin = speed_mps / radius_m
    delta_rad = L / radius_m + k_rad_per_mps2 * ay
    yaw_gain_2dof = speed_mps / (L + k_rad_per_mps2 * speed_mps * speed_mps)
    return {
        "cf_N_per_rad": cf,
        "cr_N_per_rad": cr,
        "K_2dof_rad_per_mps2": k_rad_per_mps2,
        "K_2dof_deg_per_g": k_deg_per_g,
        "ay_kin_mps2": ay,
        "yaw_rate_kin_radps": r_kin,
        "delta_2dof_deg": math.degrees(delta_rad),
        "yaw_gain_2dof_1_per_s": yaw_gain_2dof,
    }


# ---------------------------------------------------------------------------
# 1–3. 轮胎特性校核（纯纵、纯横、联合滑移）
# ---------------------------------------------------------------------------

def check_pure_longitudinal(config) -> dict:
    fz0 = float(config.tire_reference_load)
    loads = (0.5 * fz0, fz0, 1.5 * fz0)
    mus = (0.3, 0.6, 0.9)
    kappas = np.linspace(-1.0, 1.0, 201)

    max_sym_err = 0.0
    max_theory_err = 0.0
    max_envelope_ratio = 0.0
    curves = {}
    stiffness_checks = []
    peak_info = {}

    for mu in mus:
        for mult, fz in zip((0.5, 1.0, 1.5), loads, strict=True):
            fx_sim = np.array([tire_force(float(k), 0.0, fz, mu, config)[0] for k in kappas])
            fx_th = np.array([independent_pure_mf_longitudinal(float(k), fz, mu, config) for k in kappas])
            grip = independent_tire_grip(fz, mu, config)
            sym_err = float(np.max(np.abs(fx_sim + fx_sim[::-1])))
            th_err = float(np.max(np.abs(fx_sim - fx_th)))
            env_ratio = float(np.max(np.abs(fx_sim)) / grip)
            max_sym_err = max(max_sym_err, sym_err)
            max_theory_err = max(max_theory_err, th_err)
            max_envelope_ratio = max(max_envelope_ratio, env_ratio)

            if mult == 1.0:
                pos_mask = kappas >= 0.0
                idx_peak = int(np.argmax(fx_sim[pos_mask]))
                k_peak = float(kappas[pos_mask][idx_peak])
                f_peak = float(fx_sim[pos_mask][idx_peak])
                f_lock = float(abs(fx_sim[0]))
                peak_info[f"mu_{mu:.1f}"] = {
                    "kappa_peak": k_peak,
                    "fx_peak_N": f_peak,
                    "fx_locked_N": f_lock,
                    "lock_to_peak_ratio": f_lock / f_peak if f_peak > 0 else 0.0,
                }
            if mu == 0.9:
                curves[f"fz_{mult:.1f}x"] = {
                    "fz_N": fz,
                    "kappa": kappas.tolist(),
                    "fx_sim_N": fx_sim.tolist(),
                    "fx_theory_N": fx_th.tolist(),
                }
                dk = 1e-4
                slope_sim = tire_force(dk, 0.0, fz, mu, config)[0] / dk
                cx_th, _ = independent_tire_stiffness(fz, config)
                stiffness_checks.append({
                    "fz_mult": mult,
                    "fz_N": fz,
                    "slope_sim_N": slope_sim,
                    "cx_theory_N": cx_th,
                    "rel_err": abs(slope_sim - cx_th) / cx_th,
                })

    # 次线性轮荷敏感度检查：高载荷单位轮荷峰值附着系数应低于低载荷（当 p_D < 1）
    f_low = max(abs(x) for x in curves["fz_0.5x"]["fx_sim_N"]) / (0.5 * fz0)
    f_high = max(abs(x) for x in curves["fz_1.5x"]["fx_sim_N"]) / (1.5 * fz0)
    return {
        "internal_consistency": {
            "max_odd_symmetry_err_N": max_sym_err,
            "max_envelope_ratio": max_envelope_ratio,
            "mu_norm_0p5_fz0": f_low,
            "mu_norm_1p5_fz0": f_high,
            "sublinear_load_sensitivity_holds": f_high < f_low if config.tire_peak_load_exponent < 1.0 else True,
        },
        "independent_theory": {
            "max_curve_abs_err_N": max_theory_err,
            "small_slip_stiffness_checks": stiffness_checks,
        },
        "external_and_mechanism": {
            "nominal_load_peaks": peak_info,
            "note": "典型乘用车轮胎纵向峰值滑移率通常在 0.08–0.20；模型无温度、速度与胎压依赖。",
        },
        "plot_curves_mu09": curves,
    }


def check_pure_lateral(config) -> dict:
    fz0 = float(config.tire_reference_load)
    loads = (0.5 * fz0, fz0, 1.5 * fz0)
    mus = (0.3, 0.6, 0.9)
    alphas_deg = np.linspace(-25.0, 25.0, 201)
    alphas_rad = np.radians(alphas_deg)

    max_sym_err = 0.0
    max_theory_err = 0.0
    max_envelope_ratio = 0.0
    curves = {}
    stiffness_checks = []
    peak_info = {}

    for mu in mus:
        for mult, fz in zip((0.5, 1.0, 1.5), loads, strict=True):
            fy_sim = np.array([tire_force(0.0, float(a), fz, mu, config)[1] for a in alphas_rad])
            fy_th = np.array([independent_pure_mf_lateral(float(a), fz, mu, config) for a in alphas_rad])
            grip = independent_tire_grip(fz, mu, config)
            max_sym_err = max(max_sym_err, float(np.max(np.abs(fy_sim + fy_sim[::-1]))))
            max_theory_err = max(max_theory_err, float(np.max(np.abs(fy_sim - fy_th))))
            max_envelope_ratio = max(max_envelope_ratio, float(np.max(np.abs(fy_sim)) / grip))

            if mult == 1.0:
                pos_mask = alphas_deg >= 0.0
                idx_peak = int(np.argmax(np.abs(fy_sim[pos_mask])))
                peak_info[f"mu_{mu:.1f}"] = {
                    "alpha_peak_deg": float(alphas_deg[pos_mask][idx_peak]),
                    "fy_peak_abs_N": float(abs(fy_sim[pos_mask][idx_peak])),
                }
            if mu == 0.9:
                curves[f"fz_{mult:.1f}x"] = {
                    "fz_N": fz,
                    "alpha_deg": alphas_deg.tolist(),
                    "fy_sim_N": fy_sim.tolist(),
                    "fy_theory_N": fy_th.tolist(),
                }
                da = 1e-4
                slope_sim = -tire_force(0.0, da, fz, mu, config)[1] / da
                _, cy_th = independent_tire_stiffness(fz, config)
                stiffness_checks.append({
                    "fz_mult": mult,
                    "fz_N": fz,
                    "slope_sim_N_per_rad": slope_sim,
                    "cy_theory_N_per_rad": cy_th,
                    "rel_err": abs(slope_sim - cy_th) / cy_th,
                })

    return {
        "internal_consistency": {
            "max_odd_symmetry_err_N": max_sym_err,
            "max_envelope_ratio": max_envelope_ratio,
        },
        "independent_theory": {
            "max_curve_abs_err_N": max_theory_err,
            "small_angle_stiffness_checks": stiffness_checks,
        },
        "external_and_mechanism": {
            "nominal_load_peaks": peak_info,
            "note": "纯侧偏验证在零外倾下进行；开启悬架 K&C 时外倾推力仍受同一摩擦圆上限约束。",
        },
        "plot_curves_mu09": curves,
    }


def check_combined_slip(config) -> dict:
    fz0 = float(config.tire_reference_load)
    mu = 0.6
    grip = independent_tire_grip(fz0, mu, config)
    kappas = np.linspace(-1.0, 0.0, 101)
    alphas_deg = (0.0, 2.0, 4.0, 6.0, 10.0, 15.0)

    max_circle_ratio = 0.0
    curves = {}
    for a_deg in alphas_deg:
        a_rad = math.radians(a_deg)
        fxs, fys = [], []
        for k in kappas:
            fx, fy = tire_force(float(k), a_rad, fz0, mu, config)
            fxs.append(fx)
            fys.append(fy)
            max_circle_ratio = max(max_circle_ratio, math.hypot(fx, fy) / grip)
        curves[f"alpha_{int(a_deg)}deg"] = {
            "alpha_deg": a_deg,
            "kappa": kappas.tolist(),
            "fx_N": fxs,
            "fy_N": fys,
        }

    # 核心机理量化：α = 6° 时，纵向制动滑移率增加导致侧向力大幅衰减
    a6 = math.radians(6.0)
    fy_0 = abs(tire_force(0.0, a6, fz0, mu, config)[1])
    retention = {}
    for k_probe in (0.0, -0.08, -0.15, -0.30, -0.60, -1.0):
        fx_p, fy_p = tire_force(k_probe, a6, fz0, mu, config)
        retention[f"kappa_{k_probe:.2f}"] = {
            "fx_N": fx_p,
            "fy_N": fy_p,
            "fy_retention_ratio": abs(fy_p) / fy_0 if fy_0 > 0 else 0.0,
            "adhesion_utilization": math.hypot(fx_p, fy_p) / grip,
        }

    return {
        "fz_N": fz0,
        "mu": mu,
        "grip_circle_radius_N": grip,
        "internal_consistency": {
            "max_friction_circle_ratio": max_circle_ratio,
            "within_friction_circle": max_circle_ratio <= 1.0 + 1e-12,
        },
        "mechanism_alpha6deg_lateral_collapse": retention,
        "limitation": "模型采用各向同性联合滑移摩擦圆（μx = μy = μ），非各向异性摩擦椭圆。",
        "plot_curves": curves,
    }


# ---------------------------------------------------------------------------
# 4–6. 整车动力学仿真校核（载荷转移、直线制动、稳态圆周）
# ---------------------------------------------------------------------------

def _cruise_gear_for_speed(speed_mps: float, config, target_rpm: float = 3200.0) -> int:
    """按车速选择巡航挡位，避免空挡高速滚动起步时自动挂入 1 挡造成后轮反拖。"""
    best_gear, best_err = 1, math.inf
    for idx, ratio in enumerate(config.gear_ratios, start=1):
        rpm = (speed_mps / float(config.wheel_radius)) * float(ratio) * float(config.final_drive) * 60.0 / math.tau
        if rpm <= float(config.engine_redline_rpm) * 0.85:
            err = abs(rpm - target_rpm)
            if err < best_err:
                best_gear, best_err = idx, err
    return best_gear


def _run_lab(options: LabOptions, config, *, manual_cmd: VehicleCommand | None = None,
             cruise_gear: int | None = None):
    run = LabExperiment(options, config=config)
    try:
        if manual_cmd is not None:
            run.manual_command = manual_cmd
        while not run.done:
            if cruise_gear is not None:
                # 同步推进内置速度积分器，仅指定与车速匹配的巡航挡位，不改变物理模型。
                elapsed = run.elapsed
                if options.maneuver in ("constant_radius", "quasi_steady_circle"):
                    target_v = (
                        (options.speed_kph + (options.sweep_end_kph - options.speed_kph)
                         * min(1.0, max(0.0, elapsed) / max(options.duration, 1.0))) / 3.6
                        if options.maneuver == "quasi_steady_circle"
                        else options.speed_kph / 3.6
                    )
                    error = target_v - run.current.player.speed
                    run.speed_integral = max(-0.1, min(0.4, run.speed_integral + 0.08 * error * FIXED_DT))
                cmd = replace(run.command_at(elapsed), gear=cruise_gear)
                run.step(cmd)
            else:
                run.step()
        return {
            "summary": run.summary(),
            "samples": list(run.samples),
            "reason": run.reason,
            "compute_seconds": run.compute_seconds,
        }
    finally:
        run.close()


def check_load_transfer(config) -> dict:
    m = float(config.mass)
    L = float(config.wheelbase)
    fw = float(config.front_weight_share)
    hg = float(config.center_of_mass_height)
    track_f, track_r = config.wheel_track_widths
    mean_track = 0.5 * (track_f + track_r)

    # 4a. 纵向载荷转移：空挡恒定中等制动（brake=0.45）避开抱死抖动，观察准稳态制动窗
    braking_run = _run_lab(
        LabOptions(maneuver="manual", speed_kph=80.0, friction=0.9, duration=2.2,
                   abs_enabled=False, esc_enabled=False),
        config,
        manual_cmd=VehicleCommand(steering=0.0, throttle=0.0, brake=0.45, gear=0, clutch=0.0),
    )
    b_win = [r for r in braking_run["samples"] if 0.8 <= r["time"] <= 1.8]
    decel_mean = float(np.mean([-r["ax"] for r in b_win]))
    fz_f_sim = float(np.mean([r["sample_load_fl"] + r["sample_load_fr"] for r in b_win]))
    fz_r_sim = float(np.mean([r["sample_load_rl"] + r["sample_load_rr"] for r in b_win]))
    fz_f_th, fz_r_th = independent_longitudinal_load_transfer(m, L, fw, hg, decel_mean)
    delta_long_sim = fz_f_sim - m * G * fw
    delta_long_th = fz_f_th - m * G * fw

    # 4b. 横向载荷转移：定圆 60 km/h, R=80 m, μ=0.9（右转，外侧为左侧 FL/RL）
    circle_run = _run_lab(
        LabOptions(maneuver="constant_radius", speed_kph=60.0, radius_m=80.0,
                   friction=0.9, duration=10.0, abs_enabled=False, esc_enabled=False),
        config,
        cruise_gear=_cruise_gear_for_speed(60.0 / 3.6, config),
    )
    c_win = [r for r in circle_run["samples"] if 7.0 <= r["time"] <= 9.5]
    ay_abs_mean = float(np.mean([abs(r["ay"]) for r in c_win]))
    fz_left = float(np.mean([r["sample_load_fl"] + r["sample_load_rl"] for r in c_win]))
    fz_right = float(np.mean([r["sample_load_fr"] + r["sample_load_rr"] for r in c_win]))
    lat_diff_sim = abs(fz_left - fz_right)
    lat_diff_th = independent_lateral_load_transfer_diff(m, hg, mean_track, ay_abs_mean)
    front_diff_sim = float(np.mean([abs(r["sample_load_fl"] - r["sample_load_fr"]) for r in c_win]))
    rear_diff_sim = float(np.mean([abs(r["sample_load_rl"] - r["sample_load_rr"]) for r in c_win]))

    return {
        "longitudinal_braking": {
            "window_s": [0.8, 1.8],
            "mean_decel_mps2": decel_mean,
            "fz_front_sim_N": fz_f_sim,
            "fz_front_theory_N": fz_f_th,
            "fz_front_rel_err": abs(fz_f_sim - fz_f_th) / fz_f_th,
            "fz_rear_sim_N": fz_r_sim,
            "fz_rear_theory_N": fz_r_th,
            "fz_rear_rel_err": abs(fz_r_sim - fz_r_th) / fz_r_th,
            "load_transfer_sim_N": delta_long_sim,
            "load_transfer_theory_N": delta_long_th,
            "load_transfer_rel_err": abs(delta_long_sim - delta_long_th) / abs(delta_long_th),
            "total_load_over_mg": (fz_f_sim + fz_r_sim) / (m * G),
            "plot_series": {
                "time_s": [r["time"] for r in braking_run["samples"]],
                "fz_front_N": [r["sample_load_fl"] + r["sample_load_fr"] for r in braking_run["samples"]],
                "fz_rear_N": [r["sample_load_rl"] + r["sample_load_rr"] for r in braking_run["samples"]],
                "decel_mps2": [-r["ax"] for r in braking_run["samples"]],
            },
        },
        "lateral_steady_circle": {
            "window_s": [7.0, 9.5],
            "mean_ay_abs_mps2": ay_abs_mean,
            "fz_outer_minus_inner_sim_N": lat_diff_sim,
            "fz_outer_minus_inner_theory_N": lat_diff_th,
            "rel_err": abs(lat_diff_sim - lat_diff_th) / lat_diff_th,
            "front_axle_transfer_share": front_diff_sim / max(front_diff_sim + rear_diff_sim, 1e-6),
            "total_load_over_mg": (fz_left + fz_right) / (m * G),
            "plot_series": {
                "time_s": [r["time"] for r in circle_run["samples"]],
                "fz_fl_N": [r["sample_load_fl"] for r in circle_run["samples"]],
                "fz_fr_N": [r["sample_load_fr"] for r in circle_run["samples"]],
                "fz_rl_N": [r["sample_load_rl"] for r in circle_run["samples"]],
                "fz_rr_N": [r["sample_load_rr"] for r in circle_run["samples"]],
            },
        },
        "note": "独立准静态公式忽略车身俯仰/侧倾引起的质心瞬时下沉与空气动力学，微小偏差属预期物理差异。",
    }


def check_straight_braking(vehicle_id: str, config) -> dict:
    v0_kph = 80.0
    v0_mps = v0_kph / 3.6
    cases = []
    for mu in (0.3, 0.6, 0.9):
        theory = independent_braking_theory(v0_mps, mu, config)
        for abs_on in (False, True):
            res = _run_lab(
                LabOptions(maneuver="braking", speed_kph=v0_kph, friction=mu,
                           duration=15.0, abs_enabled=abs_on, esc_enabled=False),
                config,
            )
            samples = res["samples"]
            stop_m = res["summary"]["stopping_distance_m"]
            stop_s = res["summary"]["simulation_seconds"]
            mean_decel = (v0_mps * v0_mps) / (2.0 * stop_m) if stop_m else None
            min_kappa = min(
                (r[f"kappa_{w}"] for r in samples[1:] for w in WHEELS if r[f"kappa_{w}"] is not None),
                default=None,
            )
            cases.append({
                "mu": mu,
                "speed_kph": v0_kph,
                "abs_enabled": abs_on,
                "reason": res["reason"],
                "stopping_distance_m": stop_m,
                "stopping_time_s": stop_s,
                "mean_decel_mps2": mean_decel,
                "min_kappa": min_kappa,
                "theory_ideal_peak_stop_m": theory["ideal_peak_stop_m"],
                "theory_locked_stop_m": theory["locked_wheel_stop_m"],
                "theory_phi0": theory["phi0"],
                "theory_first_lock_axle": theory["first_lock_axle"],
                "theory_fixed_beta_efficiency": theory["fixed_beta_efficiency"],
                "rel_vs_ideal_peak": (stop_m - theory["ideal_peak_stop_m"]) / theory["ideal_peak_stop_m"] if stop_m else None,
            })

    external_checks = []
    if vehicle_id == "gr86-2022-kc-calibrated":
        dry_mu = float(config.road_friction)
        for label, mph, ref_m, role in (
            ("70-0 mph", 70.0, GR86_EXTERNAL_DRY_REFS["brake_70_0_mph_m"], GR86_EXTERNAL_DRY_REFS["brake_70_0_role"]),
            ("100-0 mph", 100.0, GR86_EXTERNAL_DRY_REFS["brake_100_0_mph_m"], GR86_EXTERNAL_DRY_REFS["brake_100_0_role"]),
        ):
            res = _run_lab(
                LabOptions(maneuver="braking", speed_kph=mph * 1.609344, friction=dry_mu,
                           duration=12.0, abs_enabled=True, esc_enabled=False),
                config,
            )
            stop_m = res["summary"]["stopping_distance_m"]
            external_checks.append({
                "test": label,
                "role": role,
                "source": GR86_EXTERNAL_DRY_REFS["source"],
                "dry_mu_used": dry_mu,
                "sim_stop_m": stop_m,
                "published_ref_m": ref_m,
                "rel_err": (stop_m - ref_m) / ref_m if stop_m else None,
            })

    return {
        "matrix_80kph": cases,
        "external_dry_references": external_checks,
        "note": "直线制动中无 ABS 时车轮抱死落在 κ≈-1 滑移区，制动距离大于理想峰值附着下界；有 ABS 时保持在峰值附着附近。",
    }


def check_steady_circle(vehicle_id: str, config) -> dict:
    radius_m = 80.0
    mu = 0.9
    cases = []
    for speed_kph in (40.0, 60.0, 80.0):
        gear = _cruise_gear_for_speed(speed_kph / 3.6, config)
        res = _run_lab(
            LabOptions(maneuver="constant_radius", speed_kph=speed_kph, radius_m=radius_m,
                       friction=mu, duration=12.0, abs_enabled=False, esc_enabled=False),
            config,
            cruise_gear=gear,
        )
        win = [r for r in res["samples"] if 9.0 <= r["time"] <= 11.5]
        v_mean = float(np.mean([r["horizontal_speed"] for r in win]))
        r_abs = float(np.mean([abs(r["yaw"]) for r in win]))
        ay_abs = float(np.mean([abs(r["ay"]) for r in win]))
        steer_deg = float(np.mean([r["steering"] for r in win]))
        beta_abs = float(np.mean([abs(r["beta"]) for r in win if r["beta"] is not None]))
        path_err_mean = float(np.mean([abs(r["path_error"]) for r in win if r["path_error"] is not None]))

        th = independent_2dof_steady_circle(v_mean, radius_m, config)
        yaw_gain_sim = r_abs / math.radians(abs(steer_deg)) if abs(steer_deg) > 1e-4 else None
        cases.append({
            "target_speed_kph": speed_kph,
            "cruise_gear": gear,
            "radius_m": radius_m,
            "mu": mu,
            "mean_speed_mps": v_mean,
            "mean_path_error_m": path_err_mean,
            "yaw_rate_sim_radps": r_abs,
            "yaw_rate_kin_radps": th["yaw_rate_kin_radps"],
            "yaw_rate_kin_rel_err": abs(r_abs - th["yaw_rate_kin_radps"]) / th["yaw_rate_kin_radps"],
            "ay_sim_mps2": ay_abs,
            "ay_kin_mps2": th["ay_kin_mps2"],
            "ay_kin_rel_err": abs(ay_abs - th["ay_kin_mps2"]) / th["ay_kin_mps2"],
            "steer_sim_deg": steer_deg,
            "steer_2dof_deg": th["delta_2dof_deg"],
            "steer_diff_deg": steer_deg - th["delta_2dof_deg"],
            "yaw_gain_sim_1_per_s": yaw_gain_sim,
            "yaw_gain_2dof_1_per_s": th["yaw_gain_2dof_1_per_s"],
            "beta_abs_deg": beta_abs,
            "K_2dof_deg_per_g": th["K_2dof_deg_per_g"],
        })

    # 如实记录原生 constant_radius 在 80 km/h 空挡→1挡自动挂入导致的后轮反拖失稳现象（指导 P1 修复）
    raw_80 = _run_lab(
        LabOptions(maneuver="constant_radius", speed_kph=80.0, radius_m=radius_m,
                   friction=mu, duration=6.0, abs_enabled=False, esc_enabled=False),
        config,
    )
    raw_peak_beta = max((abs(r["beta"]) for r in raw_80["samples"] if r["beta"] is not None), default=0.0)
    raw_min_speed = min(r["speed"] for r in raw_80["samples"])
    unpatched_entry_probe = {
        "target_speed_kph": 80.0,
        "peak_beta_deg": raw_peak_beta,
        "min_speed_kph": raw_min_speed,
        "finding": "原生 constant_radius 从空挡自动挂入 1 挡反拖后轮；P1 稳态入弯状态机必须按车速匹配巡航挡位。",
    }

    # 基于 40/60/80 km/h 三点实测估算不足转向斜率 d(delta)/d(ay/g)
    ay_g = np.array([c["ay_sim_mps2"] / G for c in cases])
    delta_arr = np.array([c["steer_sim_deg"] for c in cases])
    k_sim_linear_est = float(np.polyfit(ay_g[:2], delta_arr[:2], 1)[0])
    k_sim_full_est = float(np.polyfit(ay_g, delta_arr, 1)[0])

    external_skidpad = None
    if vehicle_id == "gr86-2022-kc-calibrated":
        # 300 ft 直径（R=45.72 m）高侧向抓地圆周验证
        r_pad = GR86_EXTERNAL_DRY_REFS["skidpad_300ft_radius_m"]
        res = _run_lab(
            LabOptions(maneuver="quasi_steady_circle", speed_kph=55.0, sweep_end_kph=85.0,
                       radius_m=r_pad, friction=float(config.road_friction), duration=20.0,
                       abs_enabled=False, esc_enabled=False),
            config,
            cruise_gear=_cruise_gear_for_speed(65.0 / 3.6, config),
        )
        valid_ay = [abs(r["ay"]) / G for r in res["samples"] if abs(r["path_error"] or 99.0) < 2.0]
        peak_g = max(valid_ay) if valid_ay else None
        ref_g = GR86_EXTERNAL_DRY_REFS["skidpad_300ft_g"]
        external_skidpad = {
            "role": GR86_EXTERNAL_DRY_REFS["skidpad_role"],
            "source": GR86_EXTERNAL_DRY_REFS["source"],
            "radius_m": r_pad,
            "sim_peak_g": peak_g,
            "published_ref_g": ref_g,
            "rel_err": (peak_g - ref_g) / ref_g if peak_g is not None else None,
        }

    return {
        "cases_R80_mu09": cases,
        "unpatched_constant_radius_80kph_probe": unpatched_entry_probe,
        "K_2dof_deg_per_g": cases[0]["K_2dof_deg_per_g"],
        "K_sim_low_mid_deg_per_g": k_sim_linear_est,
        "K_sim_all_deg_per_g": k_sim_full_est,
        "external_skidpad": external_skidpad,
        "note": "低中侧向加速度下仿真与独立二自由度理论接近；高侧向加速度下因载荷转移、轮胎非线性及侧倾/K&C 出现偏离。",
    }


# ---------------------------------------------------------------------------
# 7. 步长敏感性分析（tire_substeps ∈ {1, 2, 4, 8}）
# ---------------------------------------------------------------------------

def check_step_sensitivity(config, substeps_list: tuple[int, ...] = (1, 2, 4, 8)) -> dict:
    """在保持外层 120 Hz 控制采样不变下，扫描机械积分子步数的离散收敛性。"""
    scenarios = (
        ("straight_braking_no_abs",
         LabOptions(maneuver="braking", speed_kph=80.0, friction=0.6, duration=10.0,
                    abs_enabled=False, esc_enabled=False)),
        ("straight_braking_abs",
         LabOptions(maneuver="braking", speed_kph=80.0, friction=0.6, duration=10.0,
                    abs_enabled=True, esc_enabled=False)),
        ("cornering_braking_no_abs",
         LabOptions(maneuver="cornering_braking", speed_kph=60.0, radius_m=80.0,
                    friction=0.6, onset=2.0, duration=10.0,
                    abs_enabled=False, esc_enabled=False)),
    )

    results = {}
    for name, opts in scenarios:
        runs = {}
        for sub in substeps_list:
            cfg_sub = replace(config, tire_substeps=sub)
            t0 = perf_counter()
            out = _run_lab(opts, cfg_sub)
            wall_s = perf_counter() - t0
            samples = out["samples"]
            runs[sub] = {
                "tire_substeps": sub,
                "mech_dt_ms": (FIXED_DT / sub) * 1000.0,
                "reason": out["reason"],
                "stopping_distance_m": out["summary"]["stopping_distance_m"],
                "stopping_time_s": out["summary"]["simulation_seconds"],
                "peak_decel_mps2": abs(out["summary"]["peak_deceleration_mps2"]),
                "peak_yaw_rate_radps": out["summary"]["peak_yaw_rate_radps"],
                "peak_beta_deg": max((abs(r["beta"]) for r in samples if r["beta"] is not None), default=0.0),
                "wall_seconds": wall_s,
                "_samples": samples,
            }

        ref_sub = max(substeps_list)
        ref = runs[ref_sub]
        ref_samples = ref["_samples"]
        table = []
        for sub in substeps_list:
            cur = runs[sub]
            cur_samples = cur["_samples"]
            n_common = min(len(cur_samples), len(ref_samples))
            yaw_rmse = float(np.sqrt(np.mean([
                (cur_samples[i]["yaw"] - ref_samples[i]["yaw"]) ** 2 for i in range(n_common)
            ])))
            fz_fl_rmse = float(np.sqrt(np.mean([
                (cur_samples[i]["sample_load_fl"] - ref_samples[i]["sample_load_fl"]) ** 2 for i in range(n_common)
            ])))
            kappa_diffs = [
                cur_samples[i]["kappa_fl"] - ref_samples[i]["kappa_fl"]
                for i in range(1, n_common)
                if cur_samples[i]["kappa_fl"] is not None and ref_samples[i]["kappa_fl"] is not None
            ]
            kappa_fl_rmse = float(np.sqrt(np.mean(np.square(kappa_diffs)))) if kappa_diffs else None
            s_ref = ref["stopping_distance_m"]
            s_cur = cur["stopping_distance_m"]
            s_rel = (abs(s_cur - s_ref) / s_ref) if (s_cur is not None and s_ref) else None
            r_ref = ref["peak_yaw_rate_radps"]
            r_cur = cur["peak_yaw_rate_radps"]
            r_rel = (abs(r_cur - r_ref) / r_ref) if r_ref > 1e-6 else 0.0
            table.append({
                "tire_substeps": sub,
                "mech_dt_ms": cur["mech_dt_ms"],
                "reason": cur["reason"],
                "stopping_distance_m": s_cur,
                "stop_dist_rel_vs_ref": s_rel,
                "peak_decel_mps2": cur["peak_decel_mps2"],
                "peak_yaw_rate_radps": r_cur,
                "peak_yaw_rel_vs_ref": r_rel,
                "peak_beta_deg": cur["peak_beta_deg"],
                "yaw_trace_rmse_radps": yaw_rmse,
                "fz_fl_trace_rmse_N": fz_fl_rmse,
                "kappa_fl_trace_rmse": kappa_fl_rmse,
                "wall_seconds": cur["wall_seconds"],
            })
        results[name] = {"reference_substeps": ref_sub, "rows": table}

    return {
        "outer_control_hz": 120.0,
        "outer_dt_ms": FIXED_DT * 1000.0,
        "brake_tau_ms": float(config.braking.response_time) * 1000.0,
        "scenarios": results,
        "boundary_note": (
            "tire_substeps 细化的是机械与刚体内部积分子步（dt_mech = 8.333 ms / substeps）；"
            "外层控制器与执行器采样周期固定为 120 Hz（8.333 ms，为制动响应时间常数 τb=25 ms 的 1/3）。"
        ),
    }


# ---------------------------------------------------------------------------
# 绘图与落盘
# ---------------------------------------------------------------------------

def save_vehicle_plots(vehicle_id: str, display_name: str, report: dict, out_dir: Path):
    configure_matplotlib()
    fig_dir = out_dir / vehicle_id
    fig_dir.mkdir(parents=True, exist_ok=True)

    # 图 1：纯纵、纯横、联合滑移三联图
    fig, axes = plt.subplots(1, 3, figsize=(15, 4.4))
    ax = axes[0]
    for key, label in (("fz_0.5x", "0.5 Fz0"), ("fz_1.0x", "1.0 Fz0"), ("fz_1.5x", "1.5 Fz0")):
        c = report["check1_pure_longitudinal"]["plot_curves_mu09"][key]
        ax.plot(c["kappa"], np.array(c["fx_sim_N"]) / 1000.0, label=f"仿真 {label}")
        ax.plot(c["kappa"], np.array(c["fx_theory_N"]) / 1000.0, "--", alpha=0.7)
    ax.set_title("1. 纯纵向滑移 (μ=0.9, 虚线为独立理论)")
    ax.set_xlabel("纵向滑移率 κ")
    ax.set_ylabel("纵向力 Fx (kN)")
    ax.grid(True, alpha=0.3)
    ax.legend(fontsize=8)

    ax = axes[1]
    for key, label in (("fz_0.5x", "0.5 Fz0"), ("fz_1.0x", "1.0 Fz0"), ("fz_1.5x", "1.5 Fz0")):
        c = report["check2_pure_lateral"]["plot_curves_mu09"][key]
        ax.plot(c["alpha_deg"], np.array(c["fy_sim_N"]) / 1000.0, label=f"仿真 {label}")
        ax.plot(c["alpha_deg"], np.array(c["fy_theory_N"]) / 1000.0, "--", alpha=0.7)
    ax.set_title("2. 纯横向侧偏 (μ=0.9, 虚线为独立理论)")
    ax.set_xlabel("侧偏角 α (deg)")
    ax.set_ylabel("侧向力 Fy (kN)")
    ax.grid(True, alpha=0.3)
    ax.legend(fontsize=8)

    ax = axes[2]
    comb = report["check3_combined_slip"]
    r_grip = comb["grip_circle_radius_N"] / 1000.0
    theta = np.linspace(0, math.tau, 200)
    ax.plot(r_grip * np.cos(theta), r_grip * np.sin(theta), "k--", lw=1.1, label="理论摩擦圆 D(Fz0)")
    for key, c in comb["plot_curves"].items():
        ax.plot(np.array(c["fx_N"]) / 1000.0, np.array(c["fy_N"]) / 1000.0, label=f"α={int(c['alpha_deg'])}°")
    ax.set_title(f"3. 联合滑移摩擦圆 (Fz0, μ={comb['mu']})")
    ax.set_xlabel("纵向力 Fx (kN)")
    ax.set_ylabel("侧向力 Fy (kN)")
    ax.axis("equal")
    ax.grid(True, alpha=0.3)
    ax.legend(fontsize=7, ncol=2)

    fig.suptitle(f"{display_name} — 基础轮胎特性校核", fontsize=12)
    fig.tight_layout()
    fig.savefig(fig_dir / "01_tire_checks.png")
    plt.close(fig)

    # 图 2：纵横向载荷转移 + 直线制动 + 稳态圆周四联图
    fig, axes = plt.subplots(2, 2, figsize=(12.5, 8.2))
    lt = report["check4_load_transfer"]
    lb = lt["longitudinal_braking"]
    ax = axes[0, 0]
    ax.plot(lb["plot_series"]["time_s"], np.array(lb["plot_series"]["fz_front_N"]) / 1000.0, label="前轴仿真 Fzf")
    ax.plot(lb["plot_series"]["time_s"], np.array(lb["plot_series"]["fz_rear_N"]) / 1000.0, label="后轴仿真 Fzr")
    ax.axhline(lb["fz_front_theory_N"] / 1000.0, color="C0", ls="--", label="前轴独立理论")
    ax.axhline(lb["fz_rear_theory_N"] / 1000.0, color="C1", ls="--", label="后轴独立理论")
    ax.set_title("4a. 直线制动纵向载荷转移 (brake=0.45)")
    ax.set_xlabel("时间 (s)")
    ax.set_ylabel("轴垂向载荷 (kN)")
    ax.grid(True, alpha=0.3)
    ax.legend(fontsize=8)

    lc = lt["lateral_steady_circle"]
    ax = axes[0, 1]
    ps = lc["plot_series"]
    for w, label in (("fl", "FL(外前)"), ("fr", "FR(内前)"), ("rl", "RL(外后)"), ("rr", "RR(内后)")):
        ax.plot(ps["time_s"], np.array(ps[f"fz_{w}_N"]) / 1000.0, label=label)
    ax.set_title(f"4b. 稳态定圆横向载荷转移 (误差 {lc['rel_err']*100:.2f}%)")
    ax.set_xlabel("时间 (s)")
    ax.set_ylabel("单轮垂向载荷 (kN)")
    ax.grid(True, alpha=0.3)
    ax.legend(fontsize=8)

    sb = report["check5_straight_braking"]["matrix_80kph"]
    ax = axes[1, 0]
    mus = [0.3, 0.6, 0.9]
    x = np.arange(len(mus))
    width = 0.25
    d_no = [next(c["stopping_distance_m"] for c in sb if c["mu"] == m and not c["abs_enabled"]) for m in mus]
    d_abs = [next(c["stopping_distance_m"] for c in sb if c["mu"] == m and c["abs_enabled"]) for m in mus]
    d_id = [next(c["theory_ideal_peak_stop_m"] for c in sb if c["mu"] == m and not c["abs_enabled"]) for m in mus]
    ax.bar(x - width, d_no, width, label="无 ABS 仿真")
    ax.bar(x, d_abs, width, label="有 ABS 仿真")
    ax.bar(x + width, d_id, width, label="理想峰值理论下界")
    ax.set_xticks(x, [f"μ={m}" for m in mus])
    ax.set_title("5. 直线制动距离校核 (80 km/h)")
    ax.set_ylabel("制动距离 (m)")
    ax.grid(True, axis="y", alpha=0.3)
    ax.legend(fontsize=8)

    sc = report["check6_steady_circle"]["cases_R80_mu09"]
    ax = axes[1, 1]
    ays = [c["ay_sim_mps2"] for c in sc]
    ax.plot(ays, [c["steer_sim_deg"] for c in sc], "o-", label="仿真稳态前轮转角 δ")
    ax.plot(ays, [c["steer_2dof_deg"] for c in sc], "s--", label="独立 2-DOF 理论 δ")
    ax.set_title(f"6. 稳态圆周操稳 (R=80m, K_2DOF={report['check6_steady_circle']['K_2dof_deg_per_g']:.2f}°/g)")
    ax.set_xlabel("侧向加速度 |ay| (m/s²)")
    ax.set_ylabel("前轮转角 δ (deg)")
    ax.grid(True, alpha=0.3)
    ax.legend(fontsize=8)

    fig.suptitle(f"{display_name} — 整车基础校核（载荷转移 / 直线制动 / 稳态圆周）", fontsize=12)
    fig.tight_layout()
    fig.savefig(fig_dir / "02_vehicle_checks.png")
    plt.close(fig)

    # 图 3：步长敏感性图
    ss = report["check7_step_sensitivity"]["scenarios"]
    fig, axes = plt.subplots(1, 3, figsize=(14.5, 4.2))
    for ax, (sc_name, title) in zip(
        axes,
        (
            ("straight_braking_no_abs", "直线制动 (无 ABS)"),
            ("straight_braking_abs", "直线制动 (有 ABS)"),
            ("cornering_braking_no_abs", "弯道制动 (无 ABS)"),
        ),
        strict=True,
    ):
        rows = ss[sc_name]["rows"]
        dts = [r["mech_dt_ms"] for r in rows]
        rel_s = [(r["stop_dist_rel_vs_ref"] or 0.0) * 100.0 for r in rows]
        ax.plot(dts, rel_s, "o-", label="制动距离相对误差 (%)")
        if sc_name == "cornering_braking_no_abs":
            rel_r = [(r["peak_yaw_rel_vs_ref"] or 0.0) * 100.0 for r in rows]
            ax.plot(dts, rel_r, "s--", label="峰值横摆率相对误差 (%)")
        ax.invert_xaxis()
        ax.set_title(title)
        ax.set_xlabel("机械积分子步 Δt_mech (ms)")
        ax.set_ylabel("相对 substeps=8 误差 (%)")
        ax.grid(True, alpha=0.3)
        ax.legend(fontsize=8)
    fig.suptitle(f"{display_name} — 步长敏感性分析 (外层控制固定 120 Hz)", fontsize=12)
    fig.tight_layout()
    fig.savefig(fig_dir / "03_step_sensitivity.png")
    plt.close(fig)


def strip_plot_arrays(obj):
    """生成轻量摘要 JSON 时剔除大数组，保留全部量化指标。"""
    if isinstance(obj, dict):
        return {
            k: strip_plot_arrays(v)
            for k, v in obj.items()
            if k not in ("plot_curves_mu09", "plot_curves", "plot_series")
        }
    if isinstance(obj, list):
        return [strip_plot_arrays(v) for v in obj]
    return obj


def write_summary_csv(all_reports: dict, out_dir: Path):
    """写出步长敏感性与直线制动核心对比 CSV，便于表格复查。"""
    with (out_dir / "step_sensitivity.csv").open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerow([
            "vehicle", "scenario", "tire_substeps", "mech_dt_ms", "reason",
            "stopping_distance_m", "stop_dist_rel_vs_ref",
            "peak_yaw_rate_radps", "peak_yaw_rel_vs_ref",
            "peak_beta_deg", "yaw_trace_rmse_radps", "fz_fl_trace_rmse_N",
            "kappa_fl_trace_rmse", "wall_seconds",
        ])
        for vid, rep in all_reports.items():
            for sc_name, sc in rep["check7_step_sensitivity"]["scenarios"].items():
                for row in sc["rows"]:
                    writer.writerow([
                        vid, sc_name, row["tire_substeps"], f"{row['mech_dt_ms']:.4f}", row["reason"],
                        row["stopping_distance_m"], row["stop_dist_rel_vs_ref"],
                        row["peak_yaw_rate_radps"], row["peak_yaw_rel_vs_ref"],
                        row["peak_beta_deg"], row["yaw_trace_rmse_radps"], row["fz_fl_trace_rmse_N"],
                        row["kappa_fl_trace_rmse"], f"{row['wall_seconds']:.3f}",
                    ])


def run_validation(vehicles: tuple[str, ...] = DEFAULT_VEHICLES,
                   out_dir: Path = ROOT / "logs/course-p0",
                   substeps_list: tuple[int, ...] = (1, 2, 4, 8),
                   save_plots: bool = True) -> dict:
    out_dir.mkdir(parents=True, exist_ok=True)
    all_reports = {}
    for vid in vehicles:
        display_name, config, basis = resolve_course_vehicle(vid)
        rep = {
            "vehicle_id": vid,
            "display_name": display_name,
            "basis": basis,
            "key_params": {
                "mass_kg": config.mass,
                "wheelbase_m": config.wheelbase,
                "track_widths_m": list(config.wheel_track_widths),
                "front_weight_share": config.front_weight_share,
                "cg_height_m": config.center_of_mass_height,
                "front_brake_share": config.front_brake_share,
                "brake_torque_Nm": config.brake_torque,
                "brake_response_time_s": config.braking.response_time,
                "tire_reference_load_N": config.tire_reference_load,
                "tire_peak_load_exponent": config.tire_peak_load_exponent,
                "suspension_kc_enabled": config.suspension_kc_enabled,
                "default_tire_substeps": config.tire_substeps,
            },
            "check1_pure_longitudinal": check_pure_longitudinal(config),
            "check2_pure_lateral": check_pure_lateral(config),
            "check3_combined_slip": check_combined_slip(config),
            "check4_load_transfer": check_load_transfer(config),
            "check5_straight_braking": check_straight_braking(vid, config),
            "check6_steady_circle": check_steady_circle(vid, config),
            "check7_step_sensitivity": check_step_sensitivity(config, substeps_list=substeps_list),
        }
        if save_plots:
            save_vehicle_plots(vid, display_name, rep, out_dir)
        all_reports[vid] = rep

    write_summary_csv(all_reports, out_dir)
    summary_doc = {
        "schema": "course-p0-model-validation-v1",
        "runtime": runtime_fingerprint(),
        "source_file_count": len(model_fingerprint()),
        "evidence_tiers": {
            "tier1_internal_consistency": "对称性、摩擦圆包络、总轮荷守恒、机械子步离散收敛性",
            "tier2_independent_theory": "脚本独立编写的纯 Magic Formula、准静态载荷转移、I-β 制动效率与 2-DOF 稳态方程",
            "tier3_external_reference": "仅 GR86 干地公开媒体制动与定圆数据；低附着及动态弯道制动缺乏实车真值，结论限于仿真假设",
        },
        "vehicles": strip_plot_arrays(all_reports),
    }
    (out_dir / "validation_summary.json").write_text(
        json.dumps(summary_doc, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
        encoding="utf-8",
    )
    return summary_doc


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--vehicles", nargs="+", default=list(DEFAULT_VEHICLES))
    parser.add_argument("--output", type=Path, default=ROOT / "logs/course-p0")
    parser.add_argument("--no-plots", action="store_true")
    args = parser.parse_args()
    summary = run_validation(tuple(args.vehicles), args.output, save_plots=not args.no_plots)
    print(json.dumps({
        "output": str(args.output),
        "vehicles": list(summary["vehicles"].keys()),
        "math_scalar_bits": summary["runtime"]["math_scalar_bits"],
    }, ensure_ascii=False))


if __name__ == "__main__":
    main()
