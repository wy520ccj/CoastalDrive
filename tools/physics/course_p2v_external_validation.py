"""课程 P2-V：外部证据、轮胎模型外部对照、专项缺陷诊断与独立 7-DOF Pacejka-5.2 跨模型验证。

严格遵循外部验证纪律：
1. 不伪造外部数据，不将其他仿真模型冒充实车真值；明确标注证据来源与等级。
2. 本地 CarSim 8.02 运行时求解器在无交互 GUI 许可实例下于 T=0 报错终止（已如实记录），
   本脚本直接读取本地合法安装的 CarSim 8.02 官方轮胎数据集（Delft-Tyre 查表 TireFx106/TireFy106、
   典型轿车查表 TireFx101/TireFy101、Pacejka 5.2 非对称实测参数 Pac52_101.par）作为独立外部轮胎参照，
   并基于标准 Pacejka 5.2 联合滑移加权函数（Gxa/Gyk，非圆各向异性 μx≠μy）构建独立 7-DOF 车辆模型，
   以打破“被控对象与控制器共享同一各向同性摩擦圆先验”的循环验证陷阱。
3. 同步开展三项 P0 专项源码诊断实验（不改生产代码，仅用于因果检验）：
   - 诊断 A：将 P2 简易 ABS（无滑移率预测、固定最小 -18/s 泄压）与三态预测比例 ABS（同原生 brakes_advance 机理）
     对比，检验 C_cap 相对 C 的停距优势究竟多少来自简易 ABS 泄压缺陷；
   - 诊断 B：保持高横摆权重 w_M=14 不变，将 D 组 QP 目标由“绝对总横摆力矩 = mz_des”改为“增量目标
     M_z = M_{z,nat} + mz_des”，检验外侧前轮削减悖论是否源于目标定义错误而非仅权重偏大；
   - 诊断 C：将完全相同的控制器代码接入独立 7-DOF Pacejka 5.2 非圆各向异性模型，检验策略排序是否依赖 CoastalDrive 模型假设。

输出至 logs/course-p2v/：
- p2v_validation_summary.json
- 01_tire_external_validation.png（6 类曲线：纯纵/纯横/联合 Fx/联合 Fy/Fx-Fy 包络/轮荷敏感度）
- 02_abs_and_qp_target_diagnosis.png（P0 诊断 A：三态预测 ABS；P0 诊断 B：增量目标 QP）
- 03_cross_model_ranking.png（CoastalDrive vs 独立 7-DOF Pacejka-5.2 跨模型策略排序对比）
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
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from chassis_controllers import (
    ABSSlipLimiter,
    ControllerInput,
    ControllerParams,
    CourseBrakingController,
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
from tire_properties import tire_grip
from vehicle_designs import vehicle_design
from vehicle_parameters import load_vehicle_config
from vehicle_state import FIXED_DT, VehicleCommand

CARSIM_DATA = Path(r"C:\Users\Public\Documents\CarSim_Data")
GR86_CALIBRATED_PATH = ROOT / "assets/game/vehicle-configs/gr86-2022-kc-calibrated.json"
G = 9.81
WHEELS = ("fl", "fr", "rl", "rr")


def configure_matplotlib():
    plt.rcParams["font.sans-serif"] = ["Microsoft YaHei", "SimHei", "DejaVu Sans"]
    plt.rcParams["axes.unicode_minus"] = False
    plt.rcParams["figure.dpi"] = 140


# ---------------------------------------------------------------------------
# 一、解析本地 CarSim 8.02 官方轮胎表（Delft-Tyre & Typical Car）与 Pacejka 5.2
# ---------------------------------------------------------------------------

def parse_carsim_carpet(path: Path, keyword: str) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """解析 CarSim .par 中的 FX_TIRE_CARPET / FY_TIRE_CARPET 查表。"""
    lines = path.read_text(errors="ignore").splitlines()
    start = next(i for i, l in enumerate(lines) if l.strip() == keyword) + 1
    header = [float(x) for x in lines[start].split(",")]
    fzs = np.array(header[1:], dtype=float)
    slips = []
    rows = []
    for line in lines[start + 1 :]:
        s = line.strip()
        if not s or not (s[0].isdigit() or s[0] == "-" or s[0] == "."):
            break
        parts = [float(x) for x in s.split(",")]
        slips.append(parts[0])
        rows.append(parts[1:])
    return fzs, np.array(slips, dtype=float), np.array(rows, dtype=float)


def parse_carsim_pac52(path: Path) -> dict[str, float]:
    """解析 CarSim Pacejka 5.2 参数文件（Pac52_101.par 等）。"""
    params: dict[str, float] = {}
    in_block = False
    for line in path.read_text(errors="ignore").splitlines():
        s = line.strip()
        if s == "BEGIN_PACEJKA_52_DATA":
            in_block = True
            continue
        if s == "END_PACEJKA_52_DATA":
            break
        if in_block and s:
            parts = s.split()
            if len(parts) >= 2 and parts[0].startswith("P52_"):
                params[parts[0][4:]] = float(parts[1])
    return params


def pacejka52_combined_iso(kappa: float, alpha_rad: float, fz: float,
                           p: dict[str, float], mu_scale: float = 1.0) -> tuple[float, float]:
    """标准 Pacejka Magic Formula 5.2 联合滑移（带 Gxa/Gyk 加权函数，ISO 8855 符号约定）。

    ISO 符号：驱动 κ>0 -> Fx>0，制动 κ<0 -> Fx<0；
    左滑侧偏角 α = atan2(v_y_iso, |v_x|) > 0 -> 轮胎产生向右（-Y_iso）恢复侧向力 Fy < 0。
    注：Pac52_101.par 中 PDX1 = 1.035, |PDY1| = 0.900（各向异性比 1.15:1），
    当 mu_scale != 1.0 时按 CarSim LMUX/LMUY 等比缩放路面对纵/横附着（保持固有各向异性）。
    """
    if fz <= 1.0:
        return 0.0, 0.0
    fz0 = p["FZ0"]
    dfz = (fz - fz0) / fz0

    # 1. 纯纵滑 Fx0
    cx = p["PCX1"] * p.get("LCX", 1.0)
    mux = max(0.05, (p["PDX1"] + p["PDX2"] * dfz) * mu_scale)
    dx = mux * fz
    kx = fz * (p["PKX1"] + p["PKX2"] * dfz) * math.exp(p["PKX3"] * dfz)
    bx = kx / max(cx * dx, 1e-6)
    ex = min(0.99, (p["PEX1"] + p["PEX2"] * dfz + p["PEX3"] * dfz * dfz) * (1.0 - p["PEX4"] * math.copysign(1.0, kappa)))
    bxk = bx * kappa
    fx0 = dx * math.sin(cx * math.atan(bxk - ex * (bxk - math.atan(bxk))))

    # 2. 纯侧偏 Fy0（取对称零偏移以聚焦核心机理，保持 Pac52 实测斜率/曲率/峰荷敏感度）
    cy = p["PCY1"] * p.get("LCY", 1.0)
    muy = max(0.05, (abs(p["PDY1"]) - p["PDY2"] * dfz) * mu_scale)
    dy = muy * fz
    ky_mag = abs(p["PKY1"]) * fz0 * math.sin(2.0 * math.atan(fz / max(p["PKY2"] * fz0, 1.0)))
    by = ky_mag / max(cy * dy, 1e-6)
    ey = min(0.99, p["PEY1"] + p["PEY2"] * dfz)
    tan_a = math.tan(max(-1.4, min(1.4, alpha_rad)))
    bya = by * tan_a
    # ISO 约定：α > 0（轮心向左滑）产生向右恢复力 Fy < 0
    fy0 = -dy * math.sin(cy * math.atan(bya - ey * (bya - math.atan(bya))))

    # 3. 联合滑移加权函数 Gxa(alpha, kappa) 与 Gyk(kappa, alpha)
    bxa = p["RBX1"] * math.cos(math.atan(p["RBX2"] * kappa))
    cxa = p["RCX1"]
    exa = min(0.99, p["REX1"] + p["REX2"] * dfz)
    shxa = p["RHX1"]
    a_s = tan_a + shxa
    gxa_0 = math.cos(cxa * math.atan(bxa * shxa - exa * (bxa * shxa - math.atan(bxa * shxa))))
    gxa = math.cos(cxa * math.atan(bxa * a_s - exa * (bxa * a_s - math.atan(bxa * a_s)))) / max(gxa_0, 1e-6)
    gxa = max(0.0, min(1.0, gxa))

    byk = p["RBY1"] * math.cos(math.atan(p["RBY2"] * (tan_a - p["RBY3"])))
    cyk = p["RCY1"]
    eyk = min(0.99, p["REY1"] + p["REY2"] * dfz)
    shyk = p["RHY1"] + p["RHY2"] * dfz
    k_s = kappa + shyk
    gyk_0 = math.cos(cyk * math.atan(byk * shyk - eyk * (byk * shyk - math.atan(byk * shyk))))
    gyk = math.cos(cyk * math.atan(byk * k_s - eyk * (byk * k_s - math.atan(byk * k_s)))) / max(gyk_0, 1e-6)
    gyk = max(0.0, min(1.0, gyk))

    return fx0 * gxa, fy0 * gyk


# ---------------------------------------------------------------------------
# 二、P0 专项诊断控制器（仅放验证脚本，不修改生产默认代码）
# ---------------------------------------------------------------------------

class PredictiveThreeStateABS:
    """三态预测比例 ABS（带执行器滞后滑移率导数前馈 + 保压死区 + 比例泄压，对照原生 brakes_advance 机理）。"""

    def __init__(self, params: ControllerParams, response_time: float = 0.025):
        self.params = params
        self.tau = response_time
        self.caps = [1.0] * 4
        self.active = [False] * 4
        self.prev_slips: list[float | None] = [None] * 4

    def reset(self):
        self.caps = [1.0] * 4
        self.active = [False] * 4
        self.prev_slips = [None] * 4

    def target_slip(self, mu_est: float) -> float:
        p = self.params
        if p.abs_fixed_target_slip is not None:
            return float(p.abs_fixed_target_slip)
        return max(p.abs_slip_min, min(p.abs_slip_max, p.abs_slip_mu_slope * max(0.1, mu_est)))

    def step(self, kappas: tuple[float, ...], speed_mps: float, mu_est: float, dt: float):
        p = self.params
        lam_ref = self.target_slip(mu_est)
        if speed_mps < p.abs_min_speed_mps:
            self.caps = [1.0] * 4
            self.active = [False] * 4
            self.prev_slips = [None] * 4
            return tuple(self.caps), tuple(self.active), lam_ref

        for i in range(4):
            lam = max(0.0, -float(kappas[i]))
            pred = lam
            if self.prev_slips[i] is not None:
                pred = lam + self.tau * (lam - self.prev_slips[i]) / max(dt, 1e-6)
            self.prev_slips[i] = lam

            if self.active[i] or pred > lam_ref + p.abs_hysteresis:
                self.active[i] = True
                err = lam_ref - pred  # <0 过滑移需减压，>0 欠滑移需增压
                if err < -p.abs_hysteresis:
                    # 比例减压（限制最大减压率，不以固定 -18/s 直接砸零）
                    rate = max(-25.0, 22.0 * err)
                    self.caps[i] = max(0.0, self.caps[i] + rate * dt)
                elif err > p.abs_hysteresis:
                    rate = min(10.0, 14.0 * err)
                    self.caps[i] = min(1.0, self.caps[i] + rate * dt)
                    if self.caps[i] >= 0.999:
                        self.active[i] = False
                # 中间死区保压（HOLD）
        return tuple(self.caps), tuple(self.active), lam_ref


class DiagnosticController(CourseBrakingController):
    """P2-V 因果诊断包装器：支持三态预测 ABS 与“增量横摆力矩目标 QP”对照实验。"""

    def __init__(self, strategy: str, params: ControllerParams | None = None, *,
                 predictive_abs: bool = False, incremental_mz_target: bool = False):
        p = ControllerParams() if params is None else params
        super().__init__(strategy=strategy, params=p, feedback_source="truth")
        self.predictive_abs = predictive_abs
        self.incremental_mz_target = incremental_mz_target
        if predictive_abs:
            self.abs_limiter = PredictiveThreeStateABS(p)

    def reset(self, nominal_config, options, initial_snapshot):
        if self.predictive_abs:
            self.abs_limiter = PredictiveThreeStateABS(
                self.params, response_time=float(nominal_config.braking.response_time)
            )
        super().reset(nominal_config, options, initial_snapshot)

    def compute(self, snapshot, command: VehicleCommand, elapsed: float, dt: float) -> VehicleCommand:
        if not self.incremental_mz_target:
            return super().compute(snapshot, command, elapsed, dt)
        # 增量横摆力矩目标诊断：与原 D 组共享全部上层 r_ref/mz_des/u_abs 与权重，
        # 唯一差异是将 QP 横摆目标设为 M_z_target = M_{z,nat} + mz_des，
        # 其中 M_{z,nat} 为各轮按可行上限自然对称制动产生的固有横摆力矩。
        from chassis_controllers import extract_controller_input

        inp = extract_controller_input(snapshot, self.nominal_config, feedback_source="truth")
        r_ref, r_lin, r_max = compute_2dof_reference(inp, self.nominal_config, self.params)
        f_cap = wheel_brake_capacities(self.nominal_config)
        lever_arms = wheel_yaw_lever_arms_iso(self.nominal_config, inp.wheel_steer_rad)
        brake_demand = max(0.0, min(1.0, float(command.brake)))
        if brake_demand <= 1e-6:
            return super().compute(snapshot, command, elapsed, dt)

        mz_des, yaw_err, _, self._yaw_int = compute_dyc_desired_moment(
            inp, r_ref, self._yaw_int, self._prev_beta_rad, dt, self.params
        )
        u_abs_max, abs_act, lam_ref = self.abs_limiter.step(inp.wheel_kappa, inp.speed_mps, inp.mu_est, dt)
        self._prev_beta_rad = inp.beta_rad

        cos_d = np.array([math.cos(d) for d in inp.wheel_steer_rad], dtype=float)
        c_m = np.array(lever_arms, dtype=float)
        f_cap_arr = np.array(f_cap, dtype=float)
        fb_des = float(brake_demand * np.sum(f_cap_arr * cos_d))
        d_grip, fx_rem = compute_friction_circle_limits(inp, self.nominal_config, self.params)
        f_abs_cap = np.array([u_abs_max[i] * f_cap[i] for i in range(4)], dtype=float)
        if inp.speed_mps < self.params.abs_min_speed_mps:
            f_upper = f_cap_arr.copy()
        else:
            f_upper = np.minimum(np.minimum(f_cap_arr, f_abs_cap), fx_rem)

        # 关键对照点：自然可行基准制动产生的固有横摆力矩 M_{z,nat}
        f_nat = np.minimum(brake_demand * f_cap_arr, f_upper)
        mz_nat = float(c_m @ f_nat)
        mz_target = mz_nat + mz_des

        f_scale = max(float(np.sum(f_cap_arr)), 1000.0)
        m_scale = max(float(np.sum(f_cap_arr * np.abs(c_m))) * 0.5, 500.0)
        risk = min(1.0, abs(inp.beta_rad) / math.radians(6.0))
        w_m = self.params.weight_yaw + (self.params.weight_yaw_high_risk - self.params.weight_yaw) * risk
        a_b = cos_d / f_scale
        b_b = fb_des / f_scale
        a_m = c_m / m_scale
        b_m = mz_target / m_scale
        reg_diag = (self.params.weight_util / 4.0) / (np.maximum(d_grip, 250.0) ** 2)
        hessian = 2.0 * (self.params.weight_brake * np.outer(a_b, a_b) + w_m * np.outer(a_m, a_m) + np.diag(reg_diag))
        grad = -2.0 * (self.params.weight_brake * b_b * a_b + w_m * b_m * a_m)
        f_opt, kkt_res = solve_box_qp_4(hessian, grad, np.zeros(4), f_upper, x0=f_nat)

        pressures = tuple(max(0.0, min(1.0, float(f_opt[i]) / max(f_cap[i], 1e-6))) for i in range(4))
        self._held_pressures = pressures
        self._last_telemetry = {
            "strategy": "D_inc",
            "feedback_source": "truth",
            "uses_ideal_tire_force_truth": True,
            "control_hz": 120.0,
            "mu_used": inp.mu_est,
            "r_ref_radps": r_ref,
            "r_lin_radps": r_lin,
            "r_max_radps": r_max,
            "yaw_err_radps": yaw_err,
            "beta_iso_deg": math.degrees(inp.beta_rad),
            "mz_des_nm": mz_des,
            "mz_nat_nm": mz_nat,
            "mz_alloc_nm": float(c_m @ f_opt),
            "fb_des_N": fb_des,
            "fb_alloc_N": float(cos_d @ f_opt),
            "abs_target_slip": lam_ref,
            "abs_dyc_conflict_wheels": 0,
            "fx_rem_sat_wheels": sum(1 for i in range(4) if fx_rem[i] < f_abs_cap[i] - 1.0 and f_opt[i] >= f_upper[i] - 1.0),
            "abs_dyc_clipped_nm": 0.0,
            "qp_kkt_residual": kkt_res,
            "updated_this_tick": True,
            **{f"u_abs_{w}": u_abs_max[idx] for idx, w in enumerate(WHEELS)},
            **{f"abs_act_{w}": abs_act[idx] for idx, w in enumerate(WHEELS)},
            **{f"p_cmd_{w}": pressures[idx] for idx, w in enumerate(WHEELS)},
            **{f"f_cmd_{w}_N": float(f_opt[idx]) for idx, w in enumerate(WHEELS)},
            **{f"f_upper_{w}_N": float(f_upper[idx]) for idx, w in enumerate(WHEELS)},
            **{f"fz_ctrl_{w}_N": inp.wheel_fz[idx] for idx, w in enumerate(WHEELS)},
            **{f"fy_ctrl_{w}_N": inp.wheel_fy[idx] for idx, w in enumerate(WHEELS)},
            **{f"fx_rem_{w}_N": float(fx_rem[idx]) for idx, w in enumerate(WHEELS)},
        }
        return replace(command, wheel_brakes=pressures)


def run_coastal_case(vid: str, cfg, ctrl, *, speed_kph: float, radius_m: float,
                     friction: float, brake_demand: float) -> dict:
    opts = LabOptions(
        vehicle_id=vid,
        maneuver="steady_cornering_braking",
        speed_kph=speed_kph,
        radius_m=radius_m,
        friction=friction,
        brake_demand=brake_demand,
        duration=12.0,
        abs_enabled=False,
        esc_enabled=False,
        feedback_source="truth",
    )
    run = LabExperiment(opts, config=cfg, controller=ctrl)
    try:
        try:
            while not run.done:
                run.step()
        except ArithmeticError:
            pass
        summary = run.summary()
        iso = samples_to_iso(run.samples)
        bp = braking_phase_metrics(
            run.samples, run.snapshots, summary["options"], run.reason,
            brake_onset_tick=run.brake_onset_tick, controller_trace=run.controller_trace,
        )
        diag = braking_control_diagnostics(
            iso, run.controller_trace, run.nominal_config, onset_tick=run.brake_onset_tick,
        )
        return {
            "reason": summary["reason"],
            "outcome": bp["outcome_category"],
            "physical_instability": bp["physical_instability"],
            "stopping_m": bp["stopping_distance_m"],
            "braking_duration_s": bp["braking_duration_s"],
            "valid_peak_beta_deg": bp["valid_speed_peak_abs_beta_deg"],
            "yaw_rmse_radps": bp["yaw_rate_rmse_radps"],
            "fx_actual_mean_N": diag["fx_actual_mean_N"],
            "mz_act_err_rmse_nm": diag["mz_fx_actual_err_rmse_nm"],
            "slip_over20_dur_s": diag["slip_over_20pct_duration_s"],
            "torque_rate_rms_nmps": diag["brake_torque_rate_rms_nmps"],
        }
    finally:
        run.close()


# ---------------------------------------------------------------------------
# 三、独立 7-DOF Pacejka-5.2 跨模型整车植物（完全独立于 Panda3D/Bullet，非圆各向异性轮胎）
# ---------------------------------------------------------------------------

def run_independent_7dof_pac52(cfg, pac52: dict[str, float], strategy: str, *,
                               speed_kph: float, radius_m: float, mu: float,
                               brake_demand: float, params: ControllerParams,
                               predictive_abs: bool = False,
                               incremental_mz_target: bool = False) -> dict:
    """在独立 7-DOF 非线性整车 + CarSim Pacejka 5.2 非圆各向异性轮胎植物上运行同源控制器。

    说明：植物轮胎严格使用 Pac52_101.par 的各向异性峰值（μx=1.035, μy=0.900）与 Gxa/Gyk 联合滑移加权，
    不遵守各向同性摩擦圆；而控制器 C_cap/D 仍按标称 cfg 与摩擦圆公式计算上限，直接打破循环先验。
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

    # 路面缩放比：Pac52 标称横向 μy=0.900, 纵向 μx=1.035，缩放使平均附着对齐目标 mu 但保留 1.15:1 各向异性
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
            alp = math.atan2(vy_w, denom)
            fx_i, fy_i = pacejka52_combined_iso(kap, alp, fzs[i], pac52, mu_scale=mu_scale)
            fxs[i], fys[i], kappas[i] = fx_i, fy_i, kap
        return fxs, fys, fzs, kappas, steers

    # 1. 稳态右转定圆预平衡（ISO：右转 delta < 0, r < 0, ay < 0）
    u_target = speed_kph / 3.6
    r_target = -u_target / radius_m
    delta_ss = -L / radius_m
    u, v, r = u_target, 0.0, r_target
    omegas = np.full(4, u_target / r_w)
    ax, ay = 0.0, u_target * r_target
    # 闭环微调前轮转角与驱动力收敛至稳态圆周
    for _ in range(360):
        fxs, fys, fzs, _, steers = eval_forces(u, v, r, omegas, delta_ss, ax, ay)
        fx_body = sum(fxs[i] * math.cos(steers[i]) - fys[i] * math.sin(steers[i]) for i in range(4))
        fy_body = sum(fxs[i] * math.sin(steers[i]) + fys[i] * math.cos(steers[i]) for i in range(4))
        mz_body = sum(
            positions[i][0] * (fxs[i] * math.sin(steers[i]) + fys[i] * math.cos(steers[i]))
            - positions[i][1] * (fxs[i] * math.cos(steers[i]) - fys[i] * math.sin(steers[i]))
            for i in range(4)
        )
        # 简单后驱巡航驱动力维持 u_target，转角微调使 r -> r_target
        t_drv = max(0.0, min(1500.0, 220.0 * (u_target - u) - 0.5 * fx_body * r_w))
        delta_ss = max(-0.45, min(-0.005, delta_ss + 0.04 * (r_target - r) * FIXED_DT))
        du = fx_body / m + r * v + 2.0 * (u_target - u)
        dv = fy_body / m - r * u
        dr = mz_body / iz
        u += du * FIXED_DT
        v += dv * FIXED_DT
        r += dr * FIXED_DT
        for i in range(4):
            drv_i = 0.5 * t_drv if i >= 2 else 0.0
            omegas[i] = max(0.0, omegas[i] + ((drv_i - r_w * fxs[i]) / i_w) * FIXED_DT)
        ax, ay = fx_body / m, fy_body / m

    # 2. 锁定转角 delta_ss，脱离驱动，执行制动对照（120 Hz 控制，4 子步物理积分）
    abs_lim = PredictiveThreeStateABS(params, tau_b) if predictive_abs else ABSSlipLimiter(params)
    yaw_int = 0.0
    prev_beta = math.atan2(v, max(abs(u), 1.0))
    pressures = np.zeros(4)
    dist = 0.0
    t_brake = 0.0
    valid_betas = []
    yaw_errs = []
    fx_acts = []
    slip20_ticks = 0
    torque_hist = []

    substeps = 4
    sub_dt = FIXED_DT / substeps
    max_ticks = int(12.0 / FIXED_DT)
    reason = "time_limit"

    for _ in range(max_ticks):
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

        if strategy in ("C", "C_cap", "D", "D_inc"):
            mz_des, _, _, yaw_int = compute_dyc_desired_moment(inp, r_ref, yaw_int, prev_beta, FIXED_DT, params)
        else:
            mz_des = 0.0
        if strategy in ("B", "C", "C_cap", "D", "D_inc"):
            u_abs_max, _, _ = abs_lim.step(inp.wheel_kappa, speed, mu, FIXED_DT)
        else:
            u_abs_max = (1.0, 1.0, 1.0, 1.0)
        prev_beta = beta

        # 控制器仍使用标称各向同性摩擦圆公式（与 Pac52 植物形成真实结构失配！）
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
            if strategy == "C_cap" and speed >= params.abs_min_speed_mps:
                f_up = np.minimum(f_abs_cap, fx_rem)
            else:
                f_up = f_abs_cap
            f_cmd = np.minimum(f_dyc, f_up)
            p_cmd = np.clip(f_cmd / np.maximum(f_cap_arr, 1e-6), 0.0, 1.0)
        else:
            f_up = f_cap_arr.copy() if speed < params.abs_min_speed_mps else np.minimum(np.minimum(f_cap_arr, f_abs_cap), fx_rem)
            fb_des = float(brake_demand * np.sum(f_cap_arr * cos_d))
            f_nat = np.minimum(brake_demand * f_cap_arr, f_up)
            mz_target = (float(c_m @ f_nat) + mz_des) if (incremental_mz_target or strategy == "D_inc") else mz_des
            f_scale = max(float(np.sum(f_cap_arr)), 1000.0)
            m_scale = max(float(np.sum(f_cap_arr * np.abs(c_m))) * 0.5, 500.0)
            risk = min(1.0, abs(beta) / math.radians(6.0))
            w_m = params.weight_yaw + (params.weight_yaw_high_risk - params.weight_yaw) * risk
            a_b, b_b = cos_d / f_scale, fb_des / f_scale
            a_m, b_m = c_m / m_scale, mz_target / m_scale
            reg = (params.weight_util / 4.0) / (np.maximum(d_grip, 250.0) ** 2)
            H = 2.0 * (params.weight_brake * np.outer(a_b, a_b) + w_m * np.outer(a_m, a_m) + np.diag(reg))
            g_vec = -2.0 * (params.weight_brake * b_b * a_b + w_m * b_m * a_m)
            f_opt, _ = solve_box_qp_4(H, g_vec, np.zeros(4), f_up, x0=f_nat)
            p_cmd = np.clip(f_opt / np.maximum(f_cap_arr, 1e-6), 0.0, 1.0)

        # 推进执行器与 7-DOF 植物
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
            ax = fx_body / m
            ay = fy_body / m
            u_new = max(0.0, u + (ax + r * v) * sub_dt)
            v_new = v + (ay - r * u) * sub_dt
            r_new = r + (mz_body / iz) * sub_dt
            for i in range(4):
                # 干式制动矩仅阻滞滚动，不令车轮倒转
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


# ---------------------------------------------------------------------------
# 四、第一层：轮胎外部 6 组曲线量化对比与绘图
# ---------------------------------------------------------------------------

def run_tire_external_comparison(out_dir: Path, ref_cfg, pac52: dict[str, float]) -> dict:
    fz_fx_dt, kap_dt, fx_dt = parse_carsim_carpet(CARSIM_DATA / "Tires/Fx/TireFx106.par", "FX_TIRE_CARPET")
    fz_fy_dt, alp_dt, fy_dt = parse_carsim_carpet(CARSIM_DATA / "Tires/Fy/TireFy106.par", "FY_TIRE_CARPET")
    fz_fx_car, kap_car, fx_car = parse_carsim_carpet(CARSIM_DATA / "Tires/Fx/TireFx101.par", "FX_TIRE_CARPET")
    fz_fy_car, alp_car, fy_car = parse_carsim_carpet(CARSIM_DATA / "Tires/Fy/TireFy101.par", "FY_TIRE_CARPET")

    fz_nom = 4000.0
    mu_ref = 1.0
    kaps = np.linspace(0.0, 1.0, 201)
    alps_deg = np.linspace(0.0, 20.0, 201)

    # 1. 纯纵滑曲线（归一化到 Fz=4000 N, μ=1.0）
    cd_fx_pure = np.array([-cd_tire_force(-k, 0.0, fz_nom, mu_ref, ref_cfg)[0] for k in kaps])
    p52_fx_pure = np.array([-pacejka52_combined_iso(-k, 0.0, fz_nom, pac52, mu_scale=1.0)[0] for k in kaps])
    dt_fx_4k = fx_dt[:, int(np.argmin(np.abs(fz_fx_dt - 4000.0)))]
    car_fx_4k = fx_car[:, int(np.argmin(np.abs(fz_fx_car - 3995.0)))]

    # 2. 纯侧偏曲线（Fz=4000 N, μ=1.0）
    cd_fy_pure = np.array([abs(cd_tire_force(0.0, math.radians(a), fz_nom, mu_ref, ref_cfg)[1]) for a in alps_deg])
    p52_fy_pure = np.array([abs(pacejka52_combined_iso(0.0, math.radians(a), fz_nom, pac52, mu_scale=1.0)[1]) for a in alps_deg])
    dt_fy_4k = fy_dt[:, int(np.argmin(np.abs(fz_fy_dt - 4000.0)))]
    car_fy_35k = fy_car[:, int(np.argmin(np.abs(fz_fy_car - 3500.0)))] * (4000.0 / 3500.0)

    # 3. 关键特征指标量化对比
    cd_fx_pk, cd_k_pk = float(np.max(cd_fx_pure)), float(kaps[int(np.argmax(cd_fx_pure))])
    p52_fx_pk, p52_k_pk = float(np.max(p52_fx_pure)), float(kaps[int(np.argmax(p52_fx_pure))])
    dt_fx_pk, dt_k_pk = float(np.max(dt_fx_4k)), float(kap_dt[int(np.argmax(dt_fx_4k))])
    car_fx_pk, car_k_pk = float(np.max(car_fx_4k)), float(kap_car[int(np.argmax(car_fx_4k))])

    cd_lock_ratio = float(cd_fx_pure[-1] / cd_fx_pk)
    p52_lock_ratio = float(p52_fx_pure[-1] / p52_fx_pk)
    dt_lock_ratio = float(dt_fx_4k[-1] / dt_fx_pk)
    car_lock_ratio = float(car_fx_4k[-1] / car_fx_pk)

    # 抱死（κ=-1.0）时 α=6° 侧向力保留率（CoastalDrive vs CarSim Pacejka 5.2 Gyk）
    a6 = math.radians(6.0)
    cd_fy_a6_0 = abs(cd_tire_force(0.0, a6, fz_nom, mu_ref, ref_cfg)[1])
    cd_fy_a6_lock = abs(cd_tire_force(-1.0, a6, fz_nom, mu_ref, ref_cfg)[1])
    p52_fy_a6_0 = abs(pacejka52_combined_iso(0.0, a6, fz_nom, pac52, mu_scale=1.0)[1])
    p52_fy_a6_lock = abs(pacejka52_combined_iso(-1.0, a6, fz_nom, pac52, mu_scale=1.0)[1])

    # 联合滑移包络偏离摩擦圆量化（Pac52 在 α=6° 扫 κ∈[-1, 0] 时 sqrt((Fx/Dx)^2+(Fy/Dy)^2) 及与等向圆的偏差）
    p52_fy_pk = float(np.max(p52_fy_pure))
    p52_anisotropy = p52_fx_pk / p52_fy_pk
    dt_anisotropy = dt_fx_pk / float(np.max(dt_fy_4k))

    # 绘图：6 类外部轮胎对比曲线
    configure_matplotlib()
    fig, axes = plt.subplots(2, 3, figsize=(15.5, 9.2))

    # (1) 纯纵滑 Fx(κ)
    ax = axes[0, 0]
    ax.plot(kaps, cd_fx_pure / fz_nom, "b-", lw=2.0, label=f"CoastalDrive (C=1.9,E=0.97, 抱死比={cd_lock_ratio:.2f})")
    ax.plot(kaps, p52_fx_pure / fz_nom, "r--", lw=1.8, label=f"CarSim Pac5.2 (抱死比={p52_lock_ratio:.2f})")
    ax.plot(kap_dt, dt_fx_4k / fz_nom, "g-.", lw=1.6, label=f"CarSim Delft-Tyre (抱死比={dt_lock_ratio:.2f})")
    ax.plot(kap_car, car_fx_4k / 3995.0, "k:", lw=1.5, label=f"CarSim Car Fx (抱死比={car_lock_ratio:.2f})")
    ax.set_title("1. 纯纵滑归一化 Fx/Fz (Fz=4000 N, μ=1.0)")
    ax.set_xlabel("制动滑移率 |κ|")
    ax.set_ylabel("|Fx| / Fz")

    # (2) 纯侧偏 Fy(α)
    ax = axes[0, 1]
    ax.plot(alps_deg, cd_fy_pure / fz_nom, "b-", lw=2.0, label="CoastalDrive (各向同性 μy=μx)")
    ax.plot(alps_deg, p52_fy_pure / fz_nom, "r--", lw=1.8, label=f"CarSim Pac5.2 (μy/μx={1/p52_anisotropy:.2f})")
    ax.plot(alp_dt, dt_fy_4k / fz_nom, "g-.", lw=1.6, label=f"CarSim Delft-Tyre (μy/μx={1/dt_anisotropy:.2f})")
    ax.plot(alp_car, car_fy_35k / fz_nom, "k:", lw=1.5, label="CarSim Car Fy")
    ax.set_title("2. 纯侧偏归一化 Fy/Fz (Fz=4000 N, μ=1.0)")
    ax.set_xlabel("侧偏角 |α| (deg)")
    ax.set_ylabel("|Fy| / Fz")

    # (3) 不同侧偏角下的联合 Fx(κ | α)
    ax = axes[0, 2]
    for a_deg, col in ((0.0, "C0"), (4.0, "C1"), (8.0, "C2")):
        cd_c = np.array([-cd_tire_force(-k, math.radians(a_deg), fz_nom, mu_ref, ref_cfg)[0] for k in kaps])
        p52_c = np.array([-pacejka52_combined_iso(-k, math.radians(a_deg), fz_nom, pac52, 1.0)[0] for k in kaps])
        ax.plot(kaps, cd_c / fz_nom, color=col, ls="-", lw=1.5, label=f"CD α={a_deg:g}°")
        ax.plot(kaps, p52_c / fz_nom, color=col, ls="--", lw=1.4, label=f"Pac5.2 α={a_deg:g}°")
    ax.set_title("3. 联合滑移 Fx(κ | α) 对比")
    ax.set_xlabel("制动滑移率 |κ|")
    ax.set_ylabel("|Fx| / Fz")

    # (4) 不同滑移率下的联合 Fy(α | κ)
    ax = axes[1, 0]
    for k_val, col in ((0.0, "C0"), (0.12, "C1"), (0.30, "C2"), (1.0, "C3")):
        cd_c = np.array([abs(cd_tire_force(-k_val, math.radians(a), fz_nom, mu_ref, ref_cfg)[1]) for a in alps_deg])
        p52_c = np.array([abs(pacejka52_combined_iso(-k_val, math.radians(a), fz_nom, pac52, 1.0)[1]) for a in alps_deg])
        ax.plot(alps_deg, cd_c / fz_nom, color=col, ls="-", lw=1.5, label=f"CD |κ|={k_val:g}")
        ax.plot(alps_deg, p52_c / fz_nom, color=col, ls="--", lw=1.4, label=f"Pac5.2 |κ|={k_val:g}")
    ax.set_title("4. 联合滑移 Fy(α | κ) 对比（含抱死 |κ|=1）")
    ax.set_xlabel("侧偏角 |α| (deg)")
    ax.set_ylabel("|Fy| / Fz")

    # (5) Fx–Fy 联合包络对比（α=2,4,6,10° 扫 κ∈[-1, 0]）
    ax = axes[1, 1]
    theta = np.linspace(0, math.pi / 2, 100)
    r_cd = tire_grip(fz_nom, mu_ref, ref_cfg) / fz_nom
    ax.plot(r_cd * np.cos(theta), r_cd * np.sin(theta), "b:", lw=1.4, label="CD 理想各向同性摩擦圆")
    for a_deg, col in ((3.0, "C0"), (6.0, "C1"), (10.0, "C2")):
        cd_pts = [cd_tire_force(-k, math.radians(a_deg), fz_nom, mu_ref, ref_cfg) for k in kaps]
        p52_pts = [pacejka52_combined_iso(-k, math.radians(a_deg), fz_nom, pac52, 1.0) for k in kaps]
        ax.plot([-pt[0] / fz_nom for pt in cd_pts], [abs(pt[1]) / fz_nom for pt in cd_pts], color=col, ls="-", lw=1.4, label=f"CD α={a_deg:g}°")
        ax.plot([-pt[0] / fz_nom for pt in p52_pts], [abs(pt[1]) / fz_nom for pt in p52_pts], color=col, ls="--", lw=1.4, label=f"Pac5.2 α={a_deg:g}°")
    ax.set_title("5. 联合滑移 Fx–Fy 包络（各向同性圆 vs 非圆各向异性）")
    ax.set_xlabel("|Fx| / Fz")
    ax.set_ylabel("|Fy| / Fz")
    ax.axis("equal")

    # (6) 垂向载荷敏感度 F_peak / Fz vs Fz
    ax = axes[1, 2]
    fz_grid = np.linspace(1500.0, 6500.0, 26)
    cd_mu_fz = [tire_grip(fz, mu_ref, ref_cfg) / fz for fz in fz_grid]
    p52_mux_fz = [max(-pacejka52_combined_iso(-k, 0.0, fz, pac52, 1.0)[0] for k in np.linspace(0.05, 0.3, 26)) / fz for fz in fz_grid]
    p52_muy_fz = [max(abs(pacejka52_combined_iso(0.0, math.radians(a), fz, pac52, 1.0)[1]) for a in np.linspace(2.0, 16.0, 29)) / fz for fz in fz_grid]
    ax.plot(fz_grid, cd_mu_fz, "b-", lw=2.0, label="CoastalDrive (幂律 p=0.90)")
    ax.plot(fz_grid, p52_mux_fz, "r--", lw=1.8, label="CarSim Pac5.2 纵向 μx(Fz)")
    ax.plot(fz_grid, p52_muy_fz, "r:", lw=1.8, label="CarSim Pac5.2 横向 μy(Fz)")
    ax.plot(fz_fx_dt, np.max(fx_dt, axis=0) / fz_fx_dt, "go-", ms=5, label="CarSim Delft-Tyre 纵向")
    ax.plot(fz_fy_dt, np.max(fy_dt, axis=0) / fz_fy_dt, "gs--", ms=5, label="CarSim Delft-Tyre 横向")
    ax.set_title("6. 轮荷敏感度 F_peak / Fz")
    ax.set_xlabel("垂向载荷 Fz (N)")
    ax.set_ylabel("峰值附着系数 F_peak / Fz")

    for ax in axes.flat:
        ax.grid(True, alpha=0.3)
        ax.legend(fontsize=7.2)
    fig.suptitle("P2-V 外部轮胎验证：CoastalDrive 简化各向同性模型 vs CarSim 8.02 官方 Delft-Tyre / Pacejka 5.2 实测参数", fontsize=11.5)
    fig.tight_layout()
    fig.savefig(out_dir / "01_tire_external_validation.png")
    plt.close(fig)

    return {
        "fz_nom_N": fz_nom,
        "peak_slip_kappa": {"coastaldrive": cd_k_pk, "carsim_pac52": p52_k_pk, "carsim_delft_tyre": dt_k_pk, "carsim_car": car_k_pk},
        "locked_wheel_fx_to_peak_ratio": {"coastaldrive": cd_lock_ratio, "carsim_pac52": p52_lock_ratio, "carsim_delft_tyre": dt_lock_ratio, "carsim_car": car_lock_ratio},
        "anisotropy_mux_over_muy": {"coastaldrive": 1.0, "carsim_pac52": p52_anisotropy, "carsim_delft_tyre": dt_anisotropy},
        "locked_wheel_fy_retention_at_6deg": {"coastaldrive": cd_fy_a6_lock / cd_fy_a6_0, "carsim_pac52": p52_fy_a6_lock / p52_fy_a6_0},
    }


def main():
    out_dir = ROOT / "logs/course-p2v"
    out_dir.mkdir(parents=True, exist_ok=True)
    ref_cfg = vehicle_design("reference-rwd").config
    gr86_cfg = load_vehicle_config(GR86_CALIBRATED_PATH, REFERENCE_CAR)
    pac52 = parse_carsim_pac52(CARSIM_DATA / "Tires/Pacejka52/Pac52_101.par")

    # 1. 轮胎外部 6 组曲线对比
    tire_summary = run_tire_external_comparison(out_dir, ref_cfg, pac52)

    cases = [
        ("ref_80_R80_mu09_d065", "reference-rwd", ref_cfg, 80.0, 80.0, 0.9, 0.65),
        ("ref_60_R80_mu09_d100", "reference-rwd", ref_cfg, 60.0, 80.0, 0.9, 1.00),
        ("gr86_60_R80_mu06_d100", "gr86-2022-premium-6mt", gr86_cfg, 60.0, 80.0, 0.6, 1.00),
        ("ref_40_R50_mu03_d100", "reference-rwd", ref_cfg, 40.0, 50.0, 0.3, 1.00),
    ]

    # 2. P0 诊断 A（三态预测 ABS）与诊断 B（增量横摆力矩目标 QP）——均在 CoastalDrive 内部对照
    p_base98 = ControllerParams(coord_friction_margin=0.98)  # w_M = 14/36（原高权重）
    p_w05 = ControllerParams(coord_friction_margin=0.98, weight_yaw=0.5, weight_yaw_high_risk=0.5)
    cd_diag = {}
    for cname, vid, cfg, v_kph, rad, mu, d in cases:
        cd_diag[cname] = {
            "C_p2_abs": run_coastal_case(vid, cfg, make_course_controller("C", params=p_base98), speed_kph=v_kph, radius_m=rad, friction=mu, brake_demand=d),
            "C_pred_abs": run_coastal_case(vid, cfg, DiagnosticController("C", p_base98, predictive_abs=True), speed_kph=v_kph, radius_m=rad, friction=mu, brake_demand=d),
            "C_cap_098": run_coastal_case(vid, cfg, make_course_controller("C_cap", params=p_base98), speed_kph=v_kph, radius_m=rad, friction=mu, brake_demand=d),
            "D_abs_w14": run_coastal_case(vid, cfg, make_course_controller("D", params=p_base98), speed_kph=v_kph, radius_m=rad, friction=mu, brake_demand=d),
            "D_inc_w14": run_coastal_case(vid, cfg, DiagnosticController("D", p_base98, incremental_mz_target=True), speed_kph=v_kph, radius_m=rad, friction=mu, brake_demand=d),
            "D_abs_w05": run_coastal_case(vid, cfg, make_course_controller("D", params=p_w05), speed_kph=v_kph, radius_m=rad, friction=mu, brake_demand=d),
        }

    # 3. 跨模型验证：在独立 7-DOF Pacejka-5.2（非圆各向异性轮胎）上跑完全相同的策略组合
    cross_7dof = {}
    for cname, _, cfg, v_kph, rad, mu, d in cases:
        cross_7dof[cname] = {
            "A": run_independent_7dof_pac52(cfg, pac52, "A", speed_kph=v_kph, radius_m=rad, mu=mu, brake_demand=d, params=p_base98),
            "B": run_independent_7dof_pac52(cfg, pac52, "B", speed_kph=v_kph, radius_m=rad, mu=mu, brake_demand=d, params=p_base98),
            "C_p2_abs": run_independent_7dof_pac52(cfg, pac52, "C", speed_kph=v_kph, radius_m=rad, mu=mu, brake_demand=d, params=p_base98),
            "C_pred_abs": run_independent_7dof_pac52(cfg, pac52, "C", speed_kph=v_kph, radius_m=rad, mu=mu, brake_demand=d, params=p_base98, predictive_abs=True),
            "C_cap_098": run_independent_7dof_pac52(cfg, pac52, "C_cap", speed_kph=v_kph, radius_m=rad, mu=mu, brake_demand=d, params=p_base98),
            "D_abs_w14": run_independent_7dof_pac52(cfg, pac52, "D", speed_kph=v_kph, radius_m=rad, mu=mu, brake_demand=d, params=p_base98),
            "D_inc_w14": run_independent_7dof_pac52(cfg, pac52, "D_inc", speed_kph=v_kph, radius_m=rad, mu=mu, brake_demand=d, params=p_base98, incremental_mz_target=True),
            "D_abs_w05": run_independent_7dof_pac52(cfg, pac52, "D", speed_kph=v_kph, radius_m=rad, mu=mu, brake_demand=d, params=p_w05),
        }

    # 图 2：P0 诊断 A（三态预测 ABS）与诊断 B（增量横摆力矩目标 QP）
    configure_matplotlib()
    short = {
        "ref_80_R80_mu09_d065": "主车80/μ0.9",
        "ref_60_R80_mu09_d100": "主车60/μ0.9",
        "gr86_60_R80_mu06_d100": "GR86 60/μ0.6",
        "ref_40_R50_mu03_d100": "主车40/μ0.3",
    }
    x = np.arange(len(cases))
    w = 0.14
    keys_d = [
        ("C_p2_abs", "C (P2简易ABS)", "#ff7f0e"),
        ("C_pred_abs", "C (三态预测ABS)", "#ffb347"),
        ("C_cap_098", "C_cap (η=0.98)", "#d62728"),
        ("D_abs_w14", "D 原绝对目标(w14)", "#9467bd"),
        ("D_inc_w14", "D 增量目标(w14)", "#2ca02c"),
        ("D_abs_w05", "D 绝对目标(w0.5)", "#17becf"),
    ]
    fig, axes = plt.subplots(1, 3, figsize=(15.5, 4.8))
    for idx, (k, lb, col) in enumerate(keys_d):
        axes[0].bar(x + (idx - 2.5) * w, [cd_diag[c][k]["stopping_m"] or 0.0 for c, *_ in cases], w, label=lb, color=col)
        axes[1].bar(x + (idx - 2.5) * w, [cd_diag[c][k]["valid_peak_beta_deg"] or 0.0 for c, *_ in cases], w, label=lb, color=col)
        axes[2].bar(x + (idx - 2.5) * w, [cd_diag[c][k]["yaw_rmse_radps"] or 0.0 for c, *_ in cases], w, label=lb, color=col)
    axes[0].set_title("停车距离 (m)（CoastalDrive）")
    axes[0].set_ylabel("停距 (m)")
    axes[1].set_title("有效峰值 |β| (deg)")
    axes[1].set_ylabel("|β| (deg)")
    axes[2].set_title("横摆角速度 RMSE (rad/s)")
    axes[2].set_ylabel("RMSE (rad/s)")
    for ax in axes:
        ax.set_xticks(x, [short[c] for c, *_ in cases], fontsize=8.5)
        ax.grid(True, axis="y", alpha=0.3)
        ax.legend(fontsize=7.2)
    fig.suptitle("P2-V 专项因果诊断：三态预测 ABS 效应 与 QP 增量横摆力矩目标修正效应", fontsize=12)
    fig.tight_layout()
    fig.savefig(out_dir / "02_abs_and_qp_target_diagnosis.png")
    plt.close(fig)

    # 图 3：跨模型策略排序对比（CoastalDrive 各向同性圆 vs 独立 7-DOF Pacejka-5.2 非圆各向异性）
    fig, axes = plt.subplots(2, 2, figsize=(14.5, 9.0))
    for r_i, (model_name, src) in enumerate([
        ("模型 1：CoastalDrive（各向同性摩擦圆）", cd_diag),
        ("模型 2：独立 7-DOF + CarSim Pac5.2（非圆各向异性 μx/μy=1.15）", cross_7dof),
    ]):
        for idx, (k, lb, col) in enumerate(keys_d):
            axes[r_i, 0].bar(x + (idx - 2.5) * w, [src[c][k]["stopping_m"] or 0.0 for c, *_ in cases], w, label=lb, color=col)
            axes[r_i, 1].bar(x + (idx - 2.5) * w, [src[c][k]["valid_peak_beta_deg"] or 0.0 for c, *_ in cases], w, label=lb, color=col)
        axes[r_i, 0].set_title(f"{model_name} — 停车距离 (m)")
        axes[r_i, 0].set_ylabel("停距 (m)")
        axes[r_i, 1].set_title(f"{model_name} — 有效峰值 |β| (deg)")
        axes[r_i, 1].set_ylabel("|β| (deg)")
        for c_i in range(2):
            axes[r_i, c_i].set_xticks(x, [short[c] for c, *_ in cases], fontsize=8.5)
            axes[r_i, c_i].grid(True, axis="y", alpha=0.3)
            axes[r_i, c_i].legend(fontsize=7.2, ncol=2)
    fig.suptitle("P2-V 跨模型验证：打破共享摩擦圆先验后，各控制策略相对排序对比", fontsize=12)
    fig.tight_layout()
    fig.savefig(out_dir / "03_cross_model_ranking.png")
    plt.close(fig)

    summary = {
        "schema": "course-p2v-external-validation-v1",
        "runtime": runtime_fingerprint(),
        "carsim_runtime_status": {
            "installed_path": r"D:\CarSim",
            "version": "CarSim 8.02",
            "headless_solver_usable": False,
            "reason": "Error occurred at T = 0: You need a running copy of CarSim 8.02 in order to use this math model.",
            "usable_reference_datasets": [
                str(CARSIM_DATA / "Tires/Fx/TireFx106.par"),
                str(CARSIM_DATA / "Tires/Fy/TireFy106.par"),
                str(CARSIM_DATA / "Tires/Fx/TireFx101.par"),
                str(CARSIM_DATA / "Tires/Fy/TireFy101.par"),
                str(CARSIM_DATA / "Tires/Pacejka52/Pac52_101.par"),
            ],
        },
        "tire_external_comparison": tire_summary,
        "coastaldrive_p0_diagnosis": cd_diag,
        "independent_7dof_pac52_cross_model": cross_7dof,
    }
    (out_dir / "p2v_validation_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
        encoding="utf-8",
    )
    print(json.dumps({
        "output": str(out_dir),
        "tire_external_comparison": tire_summary,
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
