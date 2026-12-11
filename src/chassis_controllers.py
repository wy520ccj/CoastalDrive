"""课程 P2：统一底盘控制器接口与 A/B/C/D 四组公平对照架构（全量 ISO 8855 口径）。

设计铁律：
1. A（常规制动）、B（单独 ABS）、C（非协调 ABS+DYC）、D（协调 ABS–DYC）共享完全一致的
   上层 2-DOF 参考模型（带附着极限）、上层 DYC 横摆力矩求算器、上层 ABS 滑移率限幅器与参数，
   且均经由同一四轮执行器滞后（Brakes）作用，底层原生 ABS/ESC/TCS 全部强制关闭。
2. C 与 D 的唯一有意差异在底层制动力分配层：
   - C：基于最小范数力臂对称叠加 DYC 差分制动力至驾驶员基础制动力，再由单轮 ABS 独立限幅
        （不感知各轮剩余联合附着能力，也不故意削弱其增益或保护逻辑）；
   - D：结合各轮垂向载荷 Fz、侧向力需求 Fy 与联合附着摩擦圆剩余纵向能力 |Fx|_max 及共享 ABS 上限，
        通过 4 维箱式约束二次规划（QP）协调分配四轮制动力。
3. 明确隔离 feedback_source="truth"（理想仿真真值假设，不代表实车可直接测量）与
   feedback_source="sensor_ekf"（仅读 EKF 估计运动量、轮速编码器与标称参数，严禁偷读真实 Fz/Fy/μ）。
4. 支持可配置控制更新周期（control_step_multiple，默认 1 对应 120 Hz），便于开展控制周期敏感性验收。
"""

from __future__ import annotations

import math
from dataclasses import dataclass, replace

import numpy as np
from mechanical_kernels import soft_qp_coordinates

from course_coordinates import cd_steer_deg_to_iso
from tire_properties import tire_grip, tire_grip_xy, tire_stiffness
from vehicle_state import VehicleCommand
from vehicle_steering import wheel_angles

G = 9.81
WHEELS = ("fl", "fr", "rl", "rr")
VALID_STRATEGIES = ("A", "B", "C", "D", "C_cap", "D_no_ellipse", "D_mu_only", "ISMC")
CONTROLLER_VERSION = "course-ctrl-v3.0"
CONTROLLER_VERSION_V4 = "course-ctrl-v4.0"
CONTROLLER_VERSION_ISMC = "ismc-phase-plane-v1.0"


@dataclass(frozen=True)
class ControllerParams:
    """四组对照共享控制器参数（C 与 D 上层完全同源）。"""

    # 2-DOF 参考模型附着极限安全裕度 |r_ref| <= eta * mu * g / u
    yaw_adhesion_margin: float = 0.85

    # 上层 DYC 横摆力矩控制参数（C 与 D 共享）
    dyc_min_speed_mps: float = 2.0
    yaw_kp: float = 4200.0
    yaw_ki: float = 800.0
    yaw_int_limit: float = 0.35
    beta_deadband_deg: float = 2.0
    beta_kp: float = 5500.0
    beta_kd: float = 1200.0
    max_yaw_moment_nm: float = 6500.0

    # 上层 ABS 滑移率控制参数（B、C、C_cap、D 共享）
    # predictive：改进的三态预测比例 ABS 研究基线（非量产 ABS）；legacy_p2：P2 历史对照
    abs_mode: str = "predictive"
    abs_min_speed_mps: float = 1.5
    abs_fixed_target_slip: float | None = None
    abs_slip_mu_slope: float = 0.16
    abs_slip_min: float = 0.06
    abs_slip_max: float = 0.14
    abs_hysteresis: float = 0.015
    abs_lead_time_s: float = 0.025
    abs_deriv_filter_tau_s: float = 0.015
    abs_pred_release_rate: float = 25.0
    abs_pred_apply_rate: float = 10.0
    abs_pred_release_gain: float = 22.0
    abs_pred_apply_gain: float = 14.0
    # P2 历史简易 ABS 参数（仅 abs_mode="legacy_p2" 对照使用）
    abs_release_rate: float = 18.0
    abs_apply_rate: float = 6.0
    abs_slip_gain: float = 22.0

    # D 组联合附着协调分配参数（对应规划第 5.4 节及 P2-V 增量目标修正）
    # incremental：Mz_target = clip(Mz_base + ΔMz_DYC, [Mz_min, Mz_max])；absolute_p2：P2 历史绝对目标
    qp_mz_mode: str = "incremental"
    coord_friction_margin: float = 0.98
    weight_brake: float = 1.0
    weight_yaw: float = 14.0
    weight_yaw_high_risk: float = 36.0
    weight_util: float = 0.02

    # 控制周期倍率（1 -> 120 Hz / 8.33 ms；2 -> 60 Hz；3 -> 40 Hz；6 -> 20 Hz）
    control_step_multiple: int = 1

    # P4-C 控制律代际开关：
    # - "circle_hard"：冻结的 course-ctrl-v3.0（课本各向同性正圆硬截断，100% 保持历史结果不变）；
    # - "ellipse_soft"：course-ctrl-v4.0（各向异性摩擦椭圆 + 风险自适应软约束松弛 QP + 应急保底制动 + 低激励死区 + 原生分轮 μ_i）。
    constraint_form: str = "circle_hard"
    soft_floor_ratio: float = 0.78
    soft_floor_min_ratio: float = 0.25
    soft_slack_weight_base: float = 0.03
    soft_slack_weight_high: float = 8.0
    soft_risk_beta_start_deg: float = 3.0
    soft_risk_beta_span_deg: float = 5.5
    soft_risk_yaw_start_radps: float = 0.10
    soft_risk_yaw_span_radps: float = 0.22
    low_exc_yaw_deadband_radps: float = 0.0015
    low_exc_beta_max_deg: float = 1.5
    ellipse_anisotropy_override: float | None = None

    def __post_init__(self):
        if not isinstance(self.control_step_multiple, int) or self.control_step_multiple < 1:
            raise ValueError("control_step_multiple 须为正整数")
        if not 0.1 <= self.yaw_adhesion_margin <= 1.0:
            raise ValueError("yaw_adhesion_margin 须在 [0.1, 1.0]")
        if self.abs_mode not in ("predictive", "legacy_p2"):
            raise ValueError(f"未知 abs_mode={self.abs_mode!r}")
        if self.qp_mz_mode not in ("incremental", "absolute_p2"):
            raise ValueError(f"未知 qp_mz_mode={self.qp_mz_mode!r}")
        if self.constraint_form not in ("circle_hard", "ellipse_soft"):
            raise ValueError(f"未知 constraint_form={self.constraint_form!r}")


DEFAULT_CONTROLLER_PARAMS = ControllerParams()
V4_CONTROLLER_PARAMS = ControllerParams(constraint_form="ellipse_soft")


@dataclass(frozen=True)
class ControllerInput:
    """统一 ISO 8855 口径控制器输入包（+X 前，+Y 左，左转 delta/r/ay/beta > 0）。"""

    feedback_source: str
    uses_ideal_tire_force_truth: bool
    u_mps: float
    v_mps: float
    speed_mps: float
    r_radps: float
    beta_rad: float
    ax_mps2: float
    ay_mps2: float
    delta_rad: float
    mu_est: float
    wheel_omega: tuple[float, float, float, float]
    wheel_kappa: tuple[float, float, float, float]
    wheel_fz: tuple[float, float, float, float]
    wheel_fy: tuple[float, float, float, float]
    wheel_steer_rad: tuple[float, float, float, float]
    wheel_mu: tuple[float, float, float, float] | None = None


def wheel_positions_iso(config) -> tuple[tuple[float, float], ...]:
    """返回四轮（FL, FR, RL, RR）在 ISO 车身系下的平面坐标 (x_i, y_i)（+X 前，+Y 左）。"""
    L = float(config.wheelbase)
    b = L * float(config.front_weight_share)
    a = L - b
    tf, tr = config.wheel_track_widths
    return (
        (a, 0.5 * tf),
        (a, -0.5 * tf),
        (-b, 0.5 * tr),
        (-b, -0.5 * tr),
    )


def wheel_brake_capacities(config) -> tuple[float, float, float, float]:
    """标称配置下四轮最大制动地面力容量 f_cap,i = T_b * share / (2 * R_w) (N)。"""
    r_w = float(config.wheel_radius)
    t_tot = float(config.brake_torque)
    front_s = float(config.front_brake_share)
    rear_s = 1.0 - front_s
    f_front = t_tot * front_s / (2.0 * r_w)
    f_rear = t_tot * rear_s / (2.0 * r_w)
    return (f_front, f_front, f_rear, f_rear)


def wheel_yaw_lever_arms_iso(config, wheel_steer_rad: tuple[float, float, float, float]) -> tuple[float, ...]:
    """计算四轮制动力幅值 f_i >= 0 对质心的 ISO 横摆力臂 c_M,i = y_i cos(δ_i) - x_i sin(δ_i)。

    直行 δ=0 时：左轮 y_i > 0 -> c_M > 0（左轮制动产生逆时针左转横摆力矩 +Mz），
    右轮 y_i < 0 -> c_M < 0（右轮制动产生顺时针右转横摆力矩 -Mz）。
    """
    positions = wheel_positions_iso(config)
    return tuple(
        y * math.cos(d) - x * math.sin(d)
        for (x, y), d in zip(positions, wheel_steer_rad, strict=True)
    )


def estimate_normal_loads_iso(ax_mps2: float, ay_iso_mps2: float, config) -> tuple[float, float, float, float]:
    """基于标称参数与纵/横向加速度准静态估算四轮垂向载荷 Fz（ISO 口径：ay_iso > 0 为左转）。"""
    m = float(config.mass)
    L = float(config.wheelbase)
    hg = float(config.center_of_mass_height)
    tf, tr = config.wheel_track_widths
    ks = config.suspension_spring_rates
    karb = config.suspension_antiroll_rates
    k_phi_f = (ks[0] + ks[1] + 4.0 * karb[0]) * ((0.5 * tf) ** 2)
    k_phi_r = (ks[2] + ks[3] + 4.0 * karb[1]) * ((0.5 * tr) ** 2)
    roll_f = k_phi_f / max(k_phi_f + k_phi_r, 1.0)

    total_w = m * G
    fz_front = max(0.0, min(total_w, total_w * float(config.front_weight_share) - m * hg * ax_mps2 / L))
    fz_rear = total_w - fz_front
    # 左转 ay_iso > 0 时右侧为外侧（增载），左侧为内侧（减载）
    df = m * hg * ay_iso_mps2 * roll_f / tf
    dr = m * hg * ay_iso_mps2 * (1.0 - roll_f) / tr
    return (
        max(0.0, 0.5 * fz_front - df),  # FL
        max(0.0, 0.5 * fz_front + df),  # FR
        max(0.0, 0.5 * fz_rear - dr),   # RL
        max(0.0, 0.5 * fz_rear + dr),   # RR
    )


def extract_controller_input(snapshot, nominal_config, *, feedback_source: str = "truth",
                             estimate=None, fixed_mu_override: float | None = None,
                             fixed_mu_wheels_override: tuple[float, float, float, float] | None = None) -> ControllerInput:
    """将仿真快照、旧 EKF 或 P4-B 文献级观测器估计转换为统一 ISO 8855 控制器输入，严防非真值模式偷读真值。

    fixed_mu_override / fixed_mu_wheels_override 仅用于估计器隔离诊断与分轮附着上限基准对照。
    """
    player = snapshot.player
    if feedback_source == "observer":
        if estimate is None:
            raise ValueError("feedback_source='observer' 须提供 P4-B LabStateEstimate 实例")
        mu_wheels = tuple(float(v) for v in estimate.mu_wheels)
        if fixed_mu_wheels_override is not None:
            mu_wheels = tuple(float(v) for v in fixed_mu_wheels_override)
        elif fixed_mu_override is not None:
            mu_wheels = (float(fixed_mu_override),) * 4
        mu_mean = float(sum(mu_wheels) / 4.0)
        return ControllerInput(
            feedback_source="observer",
            uses_ideal_tire_force_truth=False,
            u_mps=float(estimate.u_mps),
            v_mps=float(estimate.v_mps),
            speed_mps=float(estimate.speed_mps),
            r_radps=float(estimate.r_radps),
            beta_rad=float(estimate.beta_rad),
            ax_mps2=float(estimate.ax_mps2),
            ay_mps2=float(estimate.ay_mps2),
            delta_rad=float(estimate.delta_rad),
            mu_est=mu_mean,
            wheel_omega=tuple(float(v) for v in estimate.wheel_omega_radps),
            wheel_kappa=tuple(float(v) for v in estimate.wheel_kappa),
            wheel_fz=tuple(float(v) for v in estimate.wheel_fz_N),
            wheel_fy=tuple(float(v) for v in estimate.wheel_fy_N),
            wheel_steer_rad=tuple(float(v) for v in estimate.wheel_steer_rad),
            wheel_mu=mu_wheels,
        )
    if feedback_source == "sensor_ekf":
        if estimate is None:
            # 退化到已适配快照中可观测的车身运动学量 + 轮速编码器，仍严禁读真值 Fz/Fy/road_friction
            u_mps = float(player.speed)
            beta_cd = float(player.dynamics.sideslip) if abs(u_mps) > 1.0 else 0.0
            beta_rad = -math.radians(beta_cd)
            v_mps = abs(u_mps) * math.tan(beta_rad)
            r_radps = float(player.dynamics.yaw_rate)
            ax_mps2 = float(player.acceleration)
            ay_mps2 = -float(player.lateral_acceleration)
            mu_est = float(nominal_config.road_friction)
        else:
            u_mps = float(estimate.vx_mps)
            v_mps = -float(estimate.vy_right_mps)
            r_radps = float(estimate.yaw_rate_radps)
            beta_rad = -math.radians(float(estimate.sideslip_deg))
            ax_mps2 = float(estimate.ax_mps2)
            ay_mps2 = -float(estimate.ay_right_mps2)
            mu_est = float(estimate.mu_est)
        if fixed_mu_override is not None:
            mu_est = float(fixed_mu_override)

        speed_mps = math.hypot(u_mps, v_mps)
        delta_iso_deg = cd_steer_deg_to_iso(player.steering)
        delta_rad = math.radians(delta_iso_deg)
        ack_cd = wheel_angles(player.steering, nominal_config)
        steer_iso = (math.radians(-ack_cd[0]), math.radians(-ack_cd[1]), 0.0, 0.0)
        omegas = tuple(float(w.relative_omega) for w in player.wheel_dynamics)
        fz_hat = estimate_normal_loads_iso(ax_mps2, ay_mps2, nominal_config)
        positions = wheel_positions_iso(nominal_config)
        r_w = float(nominal_config.wheel_radius)
        v_min = float(nominal_config.slip_speed)
        total_fz_hat = max(sum(fz_hat), 1.0)
        total_fy_est = float(nominal_config.mass) * ay_mps2

        kappas_hat = []
        fys_hat = []
        for idx, ((x_i, y_i), d_i) in enumerate(zip(positions, steer_iso, strict=True)):
            vx_b = u_mps - r_radps * y_i
            vy_b = v_mps + r_radps * x_i
            c_d, s_d = math.cos(d_i), math.sin(d_i)
            vx_w = vx_b * c_d + vy_b * s_d
            denom = max(abs(vx_w), v_min)
            kappa_i = max(-1.0, min(1.0, (r_w * omegas[idx] - vx_w) / denom))
            kappas_hat.append(kappa_i)
            # 由 IMU 横向加速度按估算垂向载荷比例分配估算各轮侧向力（避免放大 EKF 侧偏角噪声），并受附着圆限幅
            d_cap = tire_grip(fz_hat[idx], max(0.1, mu_est), nominal_config)
            fy_i = total_fy_est * (fz_hat[idx] / total_fz_hat)
            fys_hat.append(max(-0.85 * d_cap, min(0.85 * d_cap, fy_i)))

        return ControllerInput(
            feedback_source="sensor_ekf",
            uses_ideal_tire_force_truth=False,
            u_mps=u_mps,
            v_mps=v_mps,
            speed_mps=speed_mps,
            r_radps=r_radps,
            beta_rad=beta_rad,
            ax_mps2=ax_mps2,
            ay_mps2=ay_mps2,
            delta_rad=delta_rad,
            mu_est=mu_est,
            wheel_omega=omegas,
            wheel_kappa=tuple(kappas_hat),
            wheel_fz=fz_hat,
            wheel_fy=tuple(fys_hat),
            wheel_steer_rad=steer_iso,
        )

    # feedback_source in ("truth", "blind")：
    # - "truth"：理想真值状态与轮胎力（可接受 fixed_mu_override / fixed_mu_wheels_override 上限基准）；
    # - "blind"：固定标称初值 μ（不随路面突变更新、忽略分轮 μ 覆盖），用于三档闭环下限基准。
    is_blind = feedback_source == "blind"
    u_mps = float(player.speed)
    speed_mps = math.hypot(*player.velocity[:2])
    beta_cd_deg = float(player.dynamics.sideslip) if speed_mps > 1.0 else 0.0
    beta_rad = -math.radians(beta_cd_deg)
    v_mps = abs(u_mps) * math.tan(beta_rad) if speed_mps > 1.0 else 0.0
    r_radps = float(player.dynamics.yaw_rate)
    ax_mps2 = float(player.acceleration)
    ay_mps2 = -float(player.lateral_acceleration)
    delta_rad = math.radians(cd_steer_deg_to_iso(player.steering))
    if is_blind:
        mu_nom = float(nominal_config.road_friction) if fixed_mu_override is None else float(fixed_mu_override)
        wheel_mu = (mu_nom,) * 4
    elif fixed_mu_wheels_override is not None:
        wheel_mu = tuple(float(v) for v in fixed_mu_wheels_override)
        mu_nom = float(sum(wheel_mu) / 4.0)
    else:
        mu_nom = float(nominal_config.road_friction) if fixed_mu_override is None else float(fixed_mu_override)
        wheel_mu = (mu_nom,) * 4

    omegas = tuple(float(w.omega) for w in player.wheel_dynamics)
    kappas = tuple(0.0 if w.kappa is None else float(w.kappa) for w in player.wheel_dynamics)
    fzs = tuple(max(0.0, float(c.normal_load)) for c in player.wheel_contacts)
    fys = tuple(-float(w.fy) for w in player.wheel_dynamics)
    steer_iso = tuple(math.radians(-float(w.steering)) for w in player.wheel_dynamics)
    return ControllerInput(
        feedback_source="blind" if is_blind else "truth",
        uses_ideal_tire_force_truth=True,
        u_mps=u_mps,
        v_mps=v_mps,
        speed_mps=speed_mps,
        r_radps=r_radps,
        beta_rad=beta_rad,
        ax_mps2=ax_mps2,
        ay_mps2=ay_mps2,
        delta_rad=delta_rad,
        mu_est=mu_nom,
        wheel_omega=omegas,
        wheel_kappa=kappas,
        wheel_fz=fzs,
        wheel_fy=fys,
        wheel_steer_rad=steer_iso,
        wheel_mu=wheel_mu,
    )


def compute_2dof_reference(inp: ControllerInput, nominal_config,
                           params: ControllerParams = DEFAULT_CONTROLLER_PARAMS) -> tuple[float, float, float]:
    """二自由度线性单轨参考横摆角速度模型（带路面附着极限饱和）。

    返回 (r_ref, r_linear, r_max)（单位 rad/s，ISO 左转为正）。
    """
    m = float(nominal_config.mass)
    L = float(nominal_config.wheelbase)
    b = L * float(nominal_config.front_weight_share)
    a = L - b
    fz_f0 = 0.5 * m * G * (b / L)
    fz_r0 = 0.5 * m * G * (a / L)
    _, cy_f = tire_stiffness(fz_f0, nominal_config)
    _, cy_r = tire_stiffness(fz_r0, nominal_config, rear=True)
    cf = max(1.0, 2.0 * cy_f)
    cr = max(1.0, 2.0 * cy_r)
    k_understeer = (m / L) * (b / cf - a / cr)

    u = max(0.0, inp.u_mps)
    denom = max(0.25 * L, L + k_understeer * u * u)
    r_lin = (u / denom) * inp.delta_rad
    r_max = params.yaw_adhesion_margin * max(0.1, inp.mu_est) * G / max(u, 1.0)
    r_ref = max(-r_max, min(r_max, r_lin))
    return r_ref, r_lin, r_max


def compute_dyc_desired_moment(inp: ControllerInput, r_ref: float, yaw_int: float,
                               prev_beta_rad: float, dt: float,
                               params: ControllerParams = DEFAULT_CONTROLLER_PARAMS) -> tuple[float, float, float, float]:
    """C 组与 D 组完全共享的上层 DYC 期望附加横摆力矩计算（ISO：+Mz 为逆时针左转）。"""
    yaw_err = r_ref - inp.r_radps
    beta_db = math.radians(params.beta_deadband_deg)
    beta_ex = math.copysign(max(0.0, abs(inp.beta_rad) - beta_db), inp.beta_rad)
    beta_dot = (inp.beta_rad - prev_beta_rad) / max(dt, 1e-6)

    if inp.speed_mps < params.dyc_min_speed_mps:
        return 0.0, yaw_err, beta_ex, 0.0

    eff_yaw_err = yaw_err
    # v4.0 低激励温和死区：消除低速温和弯道极小误差区的微小过调（v3.0 circle_hard 严格跳过）
    if (
        params.constraint_form == "ellipse_soft"
        and abs(inp.beta_rad) < math.radians(params.low_exc_beta_max_deg)
        and params.low_exc_yaw_deadband_radps > 0.0
    ):
        db = params.low_exc_yaw_deadband_radps
        abs_e = abs(yaw_err)
        if abs_e <= db:
            eff_yaw_err = 0.0
        elif abs_e < 2.0 * db:
            eff_yaw_err = yaw_err * ((abs_e - db) / db)

    cand_int = max(-params.yaw_int_limit, min(params.yaw_int_limit, yaw_int + eff_yaw_err * dt))
    raw_mz = (
        params.yaw_kp * eff_yaw_err
        + params.yaw_ki * cand_int
        + params.beta_kp * beta_ex
        + params.beta_kd * (beta_dot if abs(inp.beta_rad) > beta_db else 0.0)
    )
    clamped_mz = max(-params.max_yaw_moment_nm, min(params.max_yaw_moment_nm, raw_mz))
    # 抗饱和：已达力矩上限且误差继续推向饱和方向时冻结积分
    if abs(raw_mz) > params.max_yaw_moment_nm and eff_yaw_err * raw_mz > 0.0:
        new_int = yaw_int
    else:
        new_int = cand_int
    return clamped_mz, yaw_err, beta_ex, new_int


class ABSSlipLimiter:
    """B、C、C_cap、D 完全共享的滑移率防抱死上层限幅模块。

    默认 abs_mode="predictive" 为改进的三态预测比例 ABS 研究基线：
    - 统一制动正滑移率 s_b = max(0, -kappa)；
    - 对滑移率微分做一阶低通滤波（tau_d）以抑制噪声，再按执行器滞后做前馈预测 s_pred = s_b + tau_lead * ds_filt；
    - 采用增压（apply）/ 保压（hold）/ 减压（release）三态比例调制，保留低速保护与速率约束。
    abs_mode="legacy_p2" 仅用于 P2-V/P2F 2×2 历史对照复核。
    """

    def __init__(self, params: ControllerParams = DEFAULT_CONTROLLER_PARAMS):
        self.params = params
        self.caps = [1.0, 1.0, 1.0, 1.0]
        self.active = [False, False, False, False]
        self.phases = ["normal", "normal", "normal", "normal"]
        self._prev_slips: list[float | None] = [None, None, None, None]
        self._deriv_filt = [0.0, 0.0, 0.0, 0.0]

    def reset(self):
        self.caps = [1.0, 1.0, 1.0, 1.0]
        self.active = [False, False, False, False]
        self.phases = ["normal", "normal", "normal", "normal"]
        self._prev_slips = [None, None, None, None]
        self._deriv_filt = [0.0, 0.0, 0.0, 0.0]

    def target_slip(self, mu_est: float) -> float:
        p = self.params
        if p.abs_fixed_target_slip is not None:
            return float(p.abs_fixed_target_slip)
        return max(p.abs_slip_min, min(p.abs_slip_max, p.abs_slip_mu_slope * max(0.1, mu_est)))

    def step(self, kappas: tuple[float, float, float, float], speed_mps: float,
             mu_est: float | tuple[float, float, float, float], dt: float) -> tuple[tuple[float, ...], tuple[bool, ...], float]:
        p = self.params
        if isinstance(mu_est, (tuple, list)):
            lam_refs = tuple(self.target_slip(float(m)) for m in mu_est)
            lam_ref = float(sum(lam_refs) / 4.0)
        else:
            lam_ref = self.target_slip(float(mu_est))
            lam_refs = (lam_ref,) * 4
        if speed_mps < p.abs_min_speed_mps:
            self.reset()
            return tuple(self.caps), tuple(self.active), lam_ref

        if p.abs_mode == "legacy_p2":
            for i in range(4):
                lam = max(0.0, -float(kappas[i]))
                ref_i = lam_refs[i]
                if lam > ref_i + p.abs_hysteresis:
                    err = lam - ref_i
                    drop = (p.abs_release_rate + p.abs_slip_gain * err) * dt
                    self.caps[i] = max(0.0, self.caps[i] - drop)
                    self.active[i] = True
                    self.phases[i] = "release"
                elif lam < ref_i - p.abs_hysteresis:
                    self.caps[i] = min(1.0, self.caps[i] + p.abs_apply_rate * dt)
                    if self.caps[i] >= 0.999:
                        self.active[i] = False
                        self.phases[i] = "normal"
                    else:
                        self.phases[i] = "apply"
                else:
                    self.phases[i] = "hold" if self.active[i] else "normal"
            return tuple(self.caps), tuple(self.active), lam_ref

        # 改进的三态预测比例 ABS 研究基线（原生支持分轮 μ_i 目标滑移率）
        safe_dt = max(dt, 1e-6)
        alpha_d = safe_dt / (p.abs_deriv_filter_tau_s + safe_dt) if p.abs_deriv_filter_tau_s > 0.0 else 1.0
        for i in range(4):
            ref_i = lam_refs[i]
            s_b = max(0.0, -float(kappas[i]))
            if self._prev_slips[i] is not None:
                raw_deriv = (s_b - self._prev_slips[i]) / safe_dt
                self._deriv_filt[i] += alpha_d * (raw_deriv - self._deriv_filt[i])
            else:
                self._deriv_filt[i] = 0.0
            self._prev_slips[i] = s_b
            s_pred = max(0.0, min(1.0, s_b + p.abs_lead_time_s * self._deriv_filt[i]))

            if self.active[i] or s_pred > ref_i + p.abs_hysteresis:
                self.active[i] = True
                err = ref_i - s_pred  # <0 过滑移减压；>0 欠滑移增压；死区内保压
                if err < -p.abs_hysteresis:
                    rate = max(-p.abs_pred_release_rate, p.abs_pred_release_gain * err)
                    self.caps[i] = max(0.0, self.caps[i] + rate * safe_dt)
                    self.phases[i] = "release"
                elif err > p.abs_hysteresis:
                    rate = min(p.abs_pred_apply_rate, p.abs_pred_apply_gain * err)
                    self.caps[i] = min(1.0, self.caps[i] + rate * safe_dt)
                    if self.caps[i] >= 0.999:
                        self.caps[i] = 1.0
                        self.active[i] = False
                        self.phases[i] = "normal"
                    else:
                        self.phases[i] = "apply"
                else:
                    self.phases[i] = "hold"
            else:
                self.phases[i] = "normal"
        return tuple(self.caps), tuple(self.active), lam_ref


def solve_box_qp_4(hessian: np.ndarray, grad: np.ndarray,
                   lower: np.ndarray, upper: np.ndarray,
                   x0: np.ndarray | None = None, max_iter: int = 40) -> tuple[np.ndarray, float]:
    """求解 4 维严格凸箱式约束二次规划：min 0.5 x^T H x + g^T x, s.t. l <= x <= u。

    采用无外部依赖的确定性投影坐标/有效集精化，对 4 维正定问题精确收敛至 KKT 残差 < 1e-9。
    """
    x = np.clip(np.zeros(4) if x0 is None else np.array(x0, dtype=float), lower, upper)
    diag = np.maximum(np.diag(hessian), 1e-12)
    for _ in range(max_iter):
        prev = x.copy()
        # 高斯-赛德尔投影步（单调下降、天然保箱式约束）
        for i in range(4):
            if upper[i] <= lower[i] + 1e-12:
                x[i] = lower[i]
                continue
            r_i = float(hessian[i] @ x + grad[i])
            x[i] = float(np.clip(x[i] - r_i / diag[i], lower[i], upper[i]))
        # 自由变量子空间精确牛顿一步加速收敛
        g_cur = hessian @ x + grad
        free = (
            (upper > lower + 1e-12)
            & ~((x <= lower + 1e-10) & (g_cur >= 0.0))
            & ~((x >= upper - 1e-10) & (g_cur <= 0.0))
        )
        if np.any(free):
            idx = np.flatnonzero(free)
            h_ff = hessian[np.ix_(idx, idx)]
            try:
                step_f = -np.linalg.solve(h_ff, g_cur[idx])
                cand = x.copy()
                cand[idx] = np.clip(x[idx] + step_f, lower[idx], upper[idx])
                if float(0.5 * cand @ (hessian @ cand) + grad @ cand) <= float(0.5 * x @ (hessian @ x) + grad @ x):
                    x = cand
            except np.linalg.LinAlgError:
                pass
        if float(np.max(np.abs(x - prev))) < 1e-11:
            break

    # 投影梯度 KKT 残差（以无量纲步长尺度衡量）
    g_end = hessian @ x + grad
    proj_step = x - np.clip(x - g_end / diag, lower, upper)
    kkt_res = float(np.max(np.abs(proj_step)))
    return x, kkt_res


def solve_soft_box_qp_4(
    hessian: np.ndarray,
    grad: np.ndarray,
    lower: np.ndarray,
    upper: np.ndarray,
    soft_limit: np.ndarray,
    slack_penalty: np.ndarray,
    x0: np.ndarray | None = None,
    max_iter: int = 45,
) -> tuple[np.ndarray, float]:
    """求解带分段二次软约束松弛惩罚的 4 维严格凸箱式 QP（v4.0 核心求解器）：

        min_{l <= x <= u} 0.5 x^T H x + g^T x + sum_i 0.5 * lam_i * max(0, x_i - s_i)^2

    目标函数严格凸且 C^1 连续可微，单坐标精确两段闭式投影保证单调下降并收敛至全局唯一最优解。
    """
    x = np.clip(np.zeros(4) if x0 is None else np.array(x0, dtype=float), lower, upper)
    diag = np.maximum(np.diag(hessian), 1e-12)
    x = np.array(soft_qp_coordinates(
        hessian, grad, lower, upper, soft_limit, slack_penalty, diag, x, max_iter
    ))

    g_soft = hessian @ x + grad + slack_penalty * np.maximum(0.0, x - soft_limit)
    eff_diag = diag + np.where(x > soft_limit, slack_penalty, 0.0)
    proj_step = x - np.clip(x - g_soft / eff_diag, lower, upper)
    kkt_res = float(np.max(np.abs(proj_step)))
    return x, kkt_res


def compute_friction_circle_limits(inp: ControllerInput, nominal_config,
                                   params: ControllerParams = DEFAULT_CONTROLLER_PARAMS) -> tuple[np.ndarray, np.ndarray]:
    """计算四轮摩擦圆峰值附着力 D_i 及考虑联合附着约束后的剩余纵向附着上限 fx_rem_i。

    安全裕度 coord_friction_margin (eta) 直接施加在单轮摩擦圆总附着半径上：
        |Fx,i|_max = sqrt(max(0, (eta * D_i)^2 - Fy,i^2))
    其中 D_i = tire_grip(Fz_i, mu_est, nominal_config)。
    """
    mu_w = inp.wheel_mu if inp.wheel_mu is not None else (inp.mu_est,) * 4
    d_grip = np.array([
        tire_grip(max(0.0, inp.wheel_fz[i]), max(0.05, mu_w[i]), nominal_config)
        for i in range(4)
    ], dtype=float)
    fy_arr = np.array(inp.wheel_fy, dtype=float)
    fx_rem = np.sqrt(np.maximum(0.0, (params.coord_friction_margin * d_grip) ** 2 - fy_arr ** 2))
    return d_grip, fx_rem


def compute_anisotropic_soft_ellipse_limits(
    inp: ControllerInput,
    nominal_config,
    params: ControllerParams = DEFAULT_CONTROLLER_PARAMS,
    *,
    yaw_err_radps: float = 0.0,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, float]:
    """v4.0 核心前馈包络：各向异性摩擦椭圆 + 失稳风险自适应应急保底走廊。

    返回 (d_x, d_y, fx_ell, fx_soft_cap, risk_stab)：
      - (d_x, d_y)：各轮基于分轮 μ_i 与轮胎模型的纵/横向峰值附着力（非圆胎自动 μx/μy=1.15）；
      - fx_ell：严格各向异性椭圆剩余纵向力 η*Dx*sqrt(max(0, 1 - (Fy/(η*Dy))^2))；
      - fx_soft_cap：含低风险应急保底制动走廊的软约束上界，当车身失稳风险 risk_stab -> 1 时平滑收紧回 fx_ell。
    """
    mu_w = inp.wheel_mu if inp.wheel_mu is not None else (inp.mu_est,) * 4
    d_x = np.zeros(4, dtype=float)
    d_y = np.zeros(4, dtype=float)
    aniso = params.ellipse_anisotropy_override
    for i in range(4):
        fz_i = max(0.0, float(inp.wheel_fz[i]))
        mu_i = max(0.05, float(mu_w[i]))
        if aniso is not None and abs(aniso - 1.0) > 1e-6:
            scale_x = 2.0 * aniso / (1.0 + aniso)
            scale_y = 2.0 / (1.0 + aniso)
            d_x[i] = tire_grip(fz_i, mu_i * scale_x, nominal_config)
            d_y[i] = tire_grip(fz_i, mu_i * scale_y, nominal_config)
        else:
            dx_i, dy_i = tire_grip_xy(fz_i, mu_i, nominal_config)
            d_x[i], d_y[i] = dx_i, dy_i

    margin = params.coord_friction_margin
    fy_arr = np.array(inp.wheel_fy, dtype=float)
    if inp.feedback_source == "observer":
        # 对齐观测器各向同性 Dugoff 侧向力与控制器各向异性横向半轴 D_y 口径（各向同性胎自动退化为 1.0）
        d_mean = np.maximum(0.5 * (d_x + d_y), 1e-6)
        fy_eff = fy_arr * (d_y / d_mean)
    else:
        fy_eff = fy_arr
    ratio_y = np.minimum(1.0, np.abs(fy_eff) / np.maximum(margin * d_y, 1e-6))
    fx_ell = margin * d_x * np.sqrt(np.maximum(0.0, 1.0 - ratio_y * ratio_y))

    # 稳定性风险因子 rho_stab ∈ [0, 1]：仅在出现真实侧偏/横摆失稳趋势时收紧保底走廊并抬高松弛惩罚
    beta_deg = abs(math.degrees(inp.beta_rad))
    rho_beta = max(0.0, min(1.0, (beta_deg - params.soft_risk_beta_start_deg) / max(params.soft_risk_beta_span_deg, 1e-3)))
    rho_yaw = max(0.0, min(1.0, (abs(yaw_err_radps) - params.soft_risk_yaw_start_radps) / max(params.soft_risk_yaw_span_radps, 1e-3)))
    risk_stab = max(rho_beta, rho_yaw)

    floor_factor = params.soft_floor_min_ratio + (params.soft_floor_ratio - params.soft_floor_min_ratio) * (1.0 - risk_stab)
    fx_floor = floor_factor * margin * d_x
    fx_soft_cap = np.maximum(fx_ell, fx_floor)
    return d_x, d_y, fx_ell, fx_soft_cap, risk_stab


def allocate_non_coordinated_c(brake_demand: float, mz_des: float, f_cap: tuple[float, ...],
                               lever_arms: tuple[float, ...], u_abs_max: tuple[float, ...],
                               *, fx_cap_override: np.ndarray | None = None,
                               d_grip: np.ndarray | None = None,
                               fx_rem: np.ndarray | None = None) -> dict:
    """C 组底层分配（非协调 ABS + DYC）：独立几何叠加 DYC 力矩后由单轮 ABS 独立限压。

    当传入 fx_cap_override（C_cap 消融组）时，在单轮限压环节额外叠加与 D 组同口径的联合附着上限，
    以隔离“单轮保守附着限幅”与“QP 跨轮协调重分配”的各自贡献。
    """
    f_base = tuple(brake_demand * cap for cap in f_cap)
    denom = sum(c * c for c in lever_arms)
    f_dyc = []
    for i in range(4):
        df = (mz_des * lever_arms[i] / denom) if denom > 1e-9 else 0.0
        f_dyc.append(max(0.0, min(f_cap[i], f_base[i] + df)))
    f_abs_cap = tuple(u_abs_max[i] * f_cap[i] for i in range(4))
    if fx_cap_override is not None:
        f_upper = tuple(min(f_abs_cap[i], float(fx_cap_override[i])) for i in range(4))
    else:
        f_upper = f_abs_cap
    f_cmd = tuple(min(f_dyc[i], f_upper[i]) for i in range(4))
    pressures = tuple(max(0.0, min(1.0, f_cmd[i] / max(f_cap[i], 1e-6))) for i in range(4))
    conflict_wheels = sum(1 for i in range(4) if f_dyc[i] > f_abs_cap[i] + 1.0)
    fx_rem_sat_wheels = (
        sum(1 for i in range(4) if fx_cap_override is not None and f_cmd[i] >= float(fx_cap_override[i]) - 1.0
            and f_dyc[i] > float(fx_cap_override[i]) + 1.0)
        if fx_cap_override is not None else 0
    )
    clipped_mz = abs(sum(lever_arms[i] * (f_dyc[i] - f_cmd[i]) for i in range(4)))
    out = {
        "pressures": pressures,
        "f_cmd": f_cmd,
        "f_upper": f_upper,
        "conflict_wheels": conflict_wheels,
        "fx_rem_sat_wheels": fx_rem_sat_wheels,
        "abs_dyc_clipped_nm": clipped_mz,
        "kkt_residual": 0.0,
    }
    if d_grip is not None:
        out["d_grip"] = tuple(float(v) for v in d_grip)
    if fx_rem is not None:
        out["fx_rem"] = tuple(float(v) for v in fx_rem)
    return out


def allocate_coordinated_d(brake_demand: float, mz_des: float, inp: ControllerInput,
                           nominal_config, f_cap: tuple[float, ...],
                           lever_arms: tuple[float, ...], u_abs_max: tuple[float, ...],
                           params: ControllerParams = DEFAULT_CONTROLLER_PARAMS,
                           *, constraint_mode: str = "ellipse",
                           yaw_err_radps: float = 0.0) -> dict:
    """D 组底层分配（联合附着约束协调 ABS–DYC）：在剩余摩擦包络 + ABS 上限内做 4 轮 QP 协调分配。

    支持两代控制律：
    - params.constraint_form == "circle_hard"（冻结 v3.0）：严格保持原各向同性摩擦圆硬截断逻辑一字不动；
    - params.constraint_form == "ellipse_soft"（新 v4.0）：各向异性摩擦椭圆 + 风险自适应软约束松弛 QP + 应急保底制动。
    """
    cos_d = np.array([math.cos(d) for d in inp.wheel_steer_rad], dtype=float)
    c_m = np.array(lever_arms, dtype=float)
    f_cap_arr = np.array(f_cap, dtype=float)
    fb_des = float(brake_demand * np.sum(f_cap_arr * cos_d))
    f_abs_cap = np.array([u_abs_max[i] * f_cap[i] for i in range(4)], dtype=float)

    use_soft_ellipse = (params.constraint_form == "ellipse_soft" and constraint_mode == "ellipse")
    if use_soft_ellipse:
        d_grip, _d_y, fx_ell, fx_soft_cap, risk_stab = compute_anisotropic_soft_ellipse_limits(
            inp, nominal_config, params, yaw_err_radps=yaw_err_radps
        )
        fx_rem = fx_ell
        if inp.speed_mps < params.abs_min_speed_mps:
            f_upper = f_cap_arr.copy()
            soft_limit = f_cap_arr.copy()
            active_cap = None
        else:
            f_upper = np.minimum(np.minimum(f_cap_arr, f_abs_cap), fx_soft_cap)
            soft_limit = np.minimum(f_upper, fx_ell)
            active_cap = fx_ell
    else:
        # 冻结 v3.0：基于摩擦圆计算各轮剩余纵向附着能力 |Fx,i|_max = sqrt(max(0, (eta*D_i)^2 - Fy,i^2))
        d_grip, fx_rem = compute_friction_circle_limits(inp, nominal_config, params)
        risk_stab = 0.0
        soft_limit = None
        if inp.speed_mps < params.abs_min_speed_mps:
            f_upper = f_cap_arr.copy()
            active_cap = None
        elif constraint_mode == "none":
            f_upper = np.minimum(f_cap_arr, f_abs_cap)
            active_cap = None
        elif constraint_mode == "mu_only":
            active_cap = params.coord_friction_margin * d_grip
            f_upper = np.minimum(np.minimum(f_cap_arr, f_abs_cap), active_cap)
        elif constraint_mode == "ellipse":
            active_cap = fx_rem
            f_upper = np.minimum(np.minimum(f_cap_arr, f_abs_cap), fx_rem)
        else:
            raise ValueError(f"未知 constraint_mode={constraint_mode!r}")

    # 2. 严格定义不含 DYC 干预的基础可行制动力矩 Mz_base，并计算增量横摆力矩目标：
    #    - 均质路面（左右附着差 <= 0.15）：100% 保留弯道外侧增载自然稳定力矩 c_m @ f_base；
    #    - 显著左右对开路面（|μ_L - μ_R| > 0.15）：按偏航扰动方向物理区分：
    #      * 若 c_m @ f_base 与转向横摆角速度 r 同号（如外侧踩水/内侧干路，会向弯内猛拉诱发甩尾），
    #        强烈抑制该有害偏航基准（最高衰减 75%），由 QP 在保证稳定前提下自主调用干路轮制动力；
    #      * 若 c_m @ f_base 与 r 反号（如内侧踩水/外侧干路，属良性稳定方向），仅温和限幅（最高衰减 25%），
    #        避免浪费外侧干路轮制动力并防止过度外推。
    f_base = np.minimum(brake_demand * f_cap_arr, f_upper)
    mz_raw = float(c_m @ f_base)
    if use_soft_ellipse and inp.speed_mps >= params.abs_min_speed_mps:
        mu_w = inp.wheel_mu if inp.wheel_mu is not None else (inp.mu_est,) * 4
        mu_diff = max(abs(mu_w[0] - mu_w[1]), abs(mu_w[2] - mu_w[3]))
        split_blend = min(1.0, max(0.0, (mu_diff - 0.15) / 0.35))
        if split_blend > 0.0:
            if abs(inp.r_radps) > 0.03 and mz_raw * inp.r_radps < 0.0:
                damp = 0.25 * split_blend
            else:
                damp = 0.75 * split_blend
            mz_base = (1.0 - damp) * mz_raw
        else:
            mz_base = mz_raw
    else:
        mz_base = mz_raw
    mz_min = float(np.sum(np.where(c_m < 0.0, c_m * f_upper, 0.0)))
    mz_max = float(np.sum(np.where(c_m > 0.0, c_m * f_upper, 0.0)))
    if params.qp_mz_mode == "incremental":
        mz_target_raw = mz_base + mz_des
        mz_target = max(mz_min, min(mz_max, mz_target_raw))
    else:
        mz_target_raw = mz_des
        mz_target = mz_des

    # 3. 构造无量纲二次规划目标 J = wb*eb^2 + wM*eM^2 + wt*sum((f_i/D_i)^2) [+ 软约束松弛惩罚]
    f_scale = max(float(np.sum(f_cap_arr)), 1000.0)
    m_scale = max(float(np.sum(f_cap_arr * np.abs(c_m))) * 0.5, 500.0)
    risk = min(1.0, abs(inp.beta_rad) / math.radians(6.0))
    w_m = params.weight_yaw + (params.weight_yaw_high_risk - params.weight_yaw) * risk
    w_b = params.weight_brake
    w_t = params.weight_util

    a_b = cos_d / f_scale
    b_b = fb_des / f_scale
    a_m = c_m / m_scale
    b_m = mz_target / m_scale
    d_reg = np.maximum(d_grip, 250.0)
    reg_diag = (w_t / 4.0) / (d_reg ** 2)

    hessian = 2.0 * (w_b * np.outer(a_b, a_b) + w_m * np.outer(a_m, a_m) + np.diag(reg_diag))
    grad = -2.0 * (w_b * b_b * a_b + w_m * b_m * a_m)

    if use_soft_ellipse and soft_limit is not None and inp.speed_mps >= params.abs_min_speed_mps:
        w_s = params.soft_slack_weight_base + params.soft_slack_weight_high * (risk_stab * risk_stab)
        # 归一化至与制动跟踪项 (cos_d / f_scale)^2 同一物理尺度，避免低风险时松弛惩罚压过制动需求
        s_scale = np.maximum(d_reg, 0.25 * f_scale)
        slack_pen = (2.0 * w_s / 4.0) / (s_scale ** 2)
        f_opt, kkt_res = solve_soft_box_qp_4(
            hessian, grad, np.zeros(4), f_upper, soft_limit, slack_pen, x0=f_base
        )
        slack_used = np.maximum(0.0, f_opt - soft_limit)
    else:
        f_opt, kkt_res = solve_box_qp_4(hessian, grad, np.zeros(4), f_upper, x0=f_base)
        slack_used = np.zeros(4, dtype=float)

    fx_rem_sat_wheels = (
        sum(
            1 for i in range(4)
            if active_cap is not None
            and active_cap[i] < f_abs_cap[i] - 1.0
            and f_opt[i] >= f_upper[i] - 1.0
        )
        if active_cap is not None else 0
    )
    mz_alloc_val = float(c_m @ f_opt)
    pressures = tuple(max(0.0, min(1.0, float(f_opt[i]) / max(f_cap[i], 1e-6))) for i in range(4))
    return {
        "pressures": pressures,
        "f_cmd": tuple(float(v) for v in f_opt),
        "f_upper": tuple(float(v) for v in f_upper),
        "d_grip": tuple(float(v) for v in d_grip),
        "fx_rem": tuple(float(v) for v in fx_rem),
        "soft_slack_N": tuple(float(v) for v in slack_used),
        "risk_stab": float(risk_stab),
        "mz_base_nm": mz_base,
        "mz_target_raw_nm": mz_target_raw,
        "mz_target_feasible_nm": mz_target,
        "mz_alloc_delta_nm": mz_alloc_val - mz_base,
        "mz_target_clipped": abs(mz_target_raw - mz_target) > 1e-6,
        "conflict_wheels": 0,
        "fx_rem_sat_wheels": fx_rem_sat_wheels,
        "abs_dyc_clipped_nm": 0.0,
        "kkt_residual": kkt_res,
    }


class CourseBrakingController:
    """统一 A/B/C/C_cap/D 课程对照底盘控制器（course-ctrl-v3.0）。"""

    def __init__(self, strategy: str = "D", params: ControllerParams = DEFAULT_CONTROLLER_PARAMS,
                 *, feedback_source: str | None = None, fixed_mu_override: float | None = None,
                 fixed_mu_wheels_override: tuple[float, float, float, float] | None = None):
        if strategy not in VALID_STRATEGIES:
            raise ValueError(f"未知控制策略 {strategy!r}，须为 {VALID_STRATEGIES}")
        self.strategy = strategy
        self.params = params
        self.controller_version = (
            CONTROLLER_VERSION_V4 if params.constraint_form == "ellipse_soft" else CONTROLLER_VERSION
        )
        self._forced_feedback_source = feedback_source
        self.feedback_source = feedback_source or "truth"
        self.fixed_mu_override = fixed_mu_override
        self.fixed_mu_wheels_override = fixed_mu_wheels_override
        self.nominal_config = None
        self.options = None
        self.abs_limiter = ABSSlipLimiter(params)
        self._yaw_int = 0.0
        self._prev_beta_rad = 0.0
        self._step_counter = 0
        self._held_pressures: tuple[float, float, float, float] | None = None
        self._latest_estimate = None
        self._last_telemetry: dict = {}

    def set_estimate(self, estimate):
        """由 LabExperiment 在 sensor_ekf / observer 模式下显式传入当前状态估计，避免控制器偷读真值。"""
        self._latest_estimate = estimate

    def reset(self, nominal_config, options, initial_snapshot):
        self.nominal_config = nominal_config
        self.options = options
        self.feedback_source = self._forced_feedback_source or options.feedback_source
        self.abs_limiter.reset()
        self._yaw_int = 0.0
        self._step_counter = 0
        self._held_pressures = None
        if self.feedback_source == "observer" and self._latest_estimate is None:
            self._prev_beta_rad = 0.0
            self._last_telemetry = {
                "controller_version": self.controller_version,
                "strategy": self.strategy,
                "feedback_source": "observer",
                "uses_ideal_tire_force_truth": False,
                "updated_this_tick": True,
            }
            return
        inp = extract_controller_input(
            initial_snapshot, nominal_config,
            feedback_source=self.feedback_source, estimate=self._latest_estimate,
            fixed_mu_override=self.fixed_mu_override,
            fixed_mu_wheels_override=self.fixed_mu_wheels_override,
        )
        self._prev_beta_rad = inp.beta_rad
        r_ref, r_lin, r_max = compute_2dof_reference(inp, nominal_config, self.params)
        self._last_telemetry = {
            "controller_version": self.controller_version,
            "strategy": self.strategy,
            "feedback_source": inp.feedback_source,
            "uses_ideal_tire_force_truth": inp.uses_ideal_tire_force_truth,
            "fixed_mu_override": self.fixed_mu_override,
            "control_hz": 120.0 / self.params.control_step_multiple,
            "r_ref_radps": r_ref,
            "r_lin_radps": r_lin,
            "r_max_radps": r_max,
            "yaw_err_radps": r_ref - inp.r_radps,
            "beta_iso_deg": math.degrees(inp.beta_rad),
            "mz_des_nm": 0.0,
            "mz_base_nm": 0.0,
            "mz_target_feasible_nm": 0.0,
            "mz_alloc_nm": 0.0,
            "mz_alloc_delta_nm": 0.0,
            "fb_des_N": 0.0,
            "fb_alloc_N": 0.0,
            "abs_target_slip": self.abs_limiter.target_slip(inp.mu_est),
            "abs_dyc_conflict_wheels": 0,
            "abs_dyc_clipped_nm": 0.0,
            "qp_kkt_residual": 0.0,
            "updated_this_tick": True,
        }

    def compute(self, snapshot, command: VehicleCommand, elapsed: float, dt: float) -> VehicleCommand:
        if self.nominal_config is None:
            raise RuntimeError("控制器尚未 reset")
        mult = self.params.control_step_multiple
        should_update = (self._step_counter % mult == 0) or (self._held_pressures is None)
        self._step_counter += 1

        if not should_update:
            self._last_telemetry = {**self._last_telemetry, "updated_this_tick": False}
            return replace(command, wheel_brakes=self._held_pressures)

        eff_dt = dt * mult
        inp = extract_controller_input(
            snapshot, self.nominal_config,
            feedback_source=self.feedback_source, estimate=self._latest_estimate,
            fixed_mu_override=self.fixed_mu_override,
            fixed_mu_wheels_override=self.fixed_mu_wheels_override,
        )
        r_ref, r_lin, r_max = compute_2dof_reference(inp, self.nominal_config, self.params)
        f_cap = wheel_brake_capacities(self.nominal_config)
        lever_arms = wheel_yaw_lever_arms_iso(self.nominal_config, inp.wheel_steer_rad)
        brake_demand = max(0.0, min(1.0, float(command.brake)))

        if brake_demand <= 1e-6:
            self._held_pressures = (0.0, 0.0, 0.0, 0.0)
            self._prev_beta_rad = inp.beta_rad
            self._last_telemetry = {
                "strategy": self.strategy,
                "feedback_source": inp.feedback_source,
                "uses_ideal_tire_force_truth": inp.uses_ideal_tire_force_truth,
                "control_hz": 120.0 / mult,
                "r_ref_radps": r_ref,
                "r_lin_radps": r_lin,
                "r_max_radps": r_max,
                "yaw_err_radps": r_ref - inp.r_radps,
                "beta_iso_deg": math.degrees(inp.beta_rad),
                "mz_des_nm": 0.0,
                "mz_alloc_nm": 0.0,
                "fb_des_N": 0.0,
                "fb_alloc_N": 0.0,
                "abs_target_slip": self.abs_limiter.target_slip(inp.mu_est),
                "abs_dyc_conflict_wheels": 0,
                "abs_dyc_clipped_nm": 0.0,
                "qp_kkt_residual": 0.0,
                "updated_this_tick": True,
            }
            return replace(command, wheel_brakes=self._held_pressures)

        # 上层 DYC 对 C/D 及其消融组完全同源启用
        if self.strategy in ("C", "C_cap", "D", "D_no_ellipse", "D_mu_only"):
            mz_des, yaw_err, _, self._yaw_int = compute_dyc_desired_moment(
                inp, r_ref, self._yaw_int, self._prev_beta_rad, eff_dt, self.params
            )
        else:
            mz_des = 0.0
            yaw_err = r_ref - inp.r_radps

        # 上层 ABS 对 B/C/D 及其消融组完全同源启用（v4.0 或分轮 μ 输入时自动按各轮 μ_i 设定滑移门限）
        abs_mu_arg = (
            inp.wheel_mu
            if (inp.wheel_mu is not None and self.params.constraint_form == "ellipse_soft")
            else inp.mu_est
        )
        if self.strategy in ("B", "C", "C_cap", "D", "D_no_ellipse", "D_mu_only"):
            u_abs_max, abs_act, lam_ref = self.abs_limiter.step(inp.wheel_kappa, inp.speed_mps, abs_mu_arg, eff_dt)
        else:
            u_abs_max = (1.0, 1.0, 1.0, 1.0)
            abs_act = (False, False, False, False)
            lam_ref = self.abs_limiter.target_slip(inp.mu_est)

        self._prev_beta_rad = inp.beta_rad
        d_grip_diag, fx_rem_diag = compute_friction_circle_limits(inp, self.nominal_config, self.params)

        # 底层分配层：各对照与消融组的唯一有意变量
        if self.strategy == "A":
            pressures = (brake_demand,) * 4
            f_cmd = tuple(brake_demand * cap for cap in f_cap)
            alloc = {
                "pressures": pressures,
                "f_cmd": f_cmd,
                "f_upper": f_cap,
                "d_grip": tuple(float(v) for v in d_grip_diag),
                "fx_rem": tuple(float(v) for v in fx_rem_diag),
                "conflict_wheels": 0,
                "fx_rem_sat_wheels": 0,
                "abs_dyc_clipped_nm": 0.0,
                "kkt_residual": 0.0,
            }
        elif self.strategy == "B":
            pressures = tuple(min(brake_demand, u_abs_max[i]) for i in range(4))
            f_cmd = tuple(pressures[i] * f_cap[i] for i in range(4))
            alloc = {
                "pressures": pressures,
                "f_cmd": f_cmd,
                "f_upper": tuple(u_abs_max[i] * f_cap[i] for i in range(4)),
                "d_grip": tuple(float(v) for v in d_grip_diag),
                "fx_rem": tuple(float(v) for v in fx_rem_diag),
                "conflict_wheels": 0,
                "fx_rem_sat_wheels": 0,
                "abs_dyc_clipped_nm": 0.0,
                "kkt_residual": 0.0,
            }
        elif self.strategy == "C":
            alloc = allocate_non_coordinated_c(
                brake_demand, mz_des, f_cap, lever_arms, u_abs_max,
                d_grip=d_grip_diag, fx_rem=fx_rem_diag,
            )
        elif self.strategy == "C_cap":
            cap_arr = None if inp.speed_mps < self.params.abs_min_speed_mps else fx_rem_diag
            alloc = allocate_non_coordinated_c(
                brake_demand, mz_des, f_cap, lever_arms, u_abs_max,
                fx_cap_override=cap_arr, d_grip=d_grip_diag, fx_rem=fx_rem_diag,
            )
        elif self.strategy == "D_no_ellipse":
            alloc = allocate_coordinated_d(
                brake_demand, mz_des, inp, self.nominal_config, f_cap, lever_arms, u_abs_max,
                self.params, constraint_mode="none",
            )
        elif self.strategy == "D_mu_only":
            alloc = allocate_coordinated_d(
                brake_demand, mz_des, inp, self.nominal_config, f_cap, lever_arms, u_abs_max,
                self.params, constraint_mode="mu_only",
            )
        else:
            alloc = allocate_coordinated_d(
                brake_demand, mz_des, inp, self.nominal_config, f_cap, lever_arms, u_abs_max,
                self.params, constraint_mode="ellipse", yaw_err_radps=yaw_err,
            )

        self._held_pressures = alloc["pressures"]
        f_cmd = alloc["f_cmd"]
        fb_des = sum(brake_demand * f_cap[i] * math.cos(inp.wheel_steer_rad[i]) for i in range(4))
        fb_alloc = sum(f_cmd[i] * math.cos(inp.wheel_steer_rad[i]) for i in range(4))
        mz_alloc = sum(lever_arms[i] * f_cmd[i] for i in range(4))
        f_base_fallback = tuple(min(brake_demand * f_cap[i], alloc["f_upper"][i]) for i in range(4))
        mz_base_val = alloc.get("mz_base_nm", sum(lever_arms[i] * f_base_fallback[i] for i in range(4)))
        mz_alloc_delta = alloc.get("mz_alloc_delta_nm", mz_alloc - mz_base_val)

        telem = {
            "controller_version": self.controller_version,
            "strategy": self.strategy,
            "feedback_source": inp.feedback_source,
            "uses_ideal_tire_force_truth": inp.uses_ideal_tire_force_truth,
            "fixed_mu_override": self.fixed_mu_override,
            "control_hz": 120.0 / mult,
            "mu_used": inp.mu_est,
            "r_ref_radps": r_ref,
            "r_lin_radps": r_lin,
            "r_max_radps": r_max,
            "yaw_err_radps": yaw_err,
            "beta_iso_deg": math.degrees(inp.beta_rad),
            "mz_des_nm": mz_des,
            "mz_base_nm": mz_base_val,
            "mz_target_raw_nm": alloc.get("mz_target_raw_nm", mz_base_val + mz_des),
            "mz_target_feasible_nm": alloc.get("mz_target_feasible_nm", mz_base_val + mz_des),
            "mz_alloc_nm": mz_alloc,
            "mz_alloc_delta_nm": mz_alloc_delta,
            "mz_target_clipped": alloc.get("mz_target_clipped", False),
            "fb_des_N": fb_des,
            "fb_alloc_N": fb_alloc,
            "abs_target_slip": lam_ref,
            "abs_dyc_conflict_wheels": alloc["conflict_wheels"],
            "fx_rem_sat_wheels": alloc.get("fx_rem_sat_wheels", 0),
            "abs_dyc_clipped_nm": alloc["abs_dyc_clipped_nm"],
            "qp_kkt_residual": alloc["kkt_residual"],
            "updated_this_tick": True,
        }
        d_grip_out = alloc.get("d_grip")
        fx_rem = alloc.get("fx_rem")
        for idx, w in enumerate(WHEELS):
            telem[f"u_abs_{w}"] = u_abs_max[idx]
            telem[f"abs_act_{w}"] = abs_act[idx]
            telem[f"abs_phase_{w}"] = self.abs_limiter.phases[idx]
            telem[f"p_cmd_{w}"] = self._held_pressures[idx]
            telem[f"f_cmd_{w}_N"] = f_cmd[idx]
            telem[f"f_upper_{w}_N"] = alloc["f_upper"][idx]
            telem[f"fz_ctrl_{w}_N"] = inp.wheel_fz[idx]
            telem[f"fy_ctrl_{w}_N"] = inp.wheel_fy[idx]
            if d_grip_out is not None:
                telem[f"d_grip_{w}_N"] = d_grip_out[idx]
            if fx_rem is not None:
                telem[f"fx_rem_{w}_N"] = fx_rem[idx]
        self._last_telemetry = telem
        return replace(command, wheel_brakes=self._held_pressures)

    def telemetry(self) -> dict:
        return self._last_telemetry


def make_course_controller(strategy: str, *, params: ControllerParams | None = None,
                           version: str = "v3.0",
                           feedback_source: str | None = None,
                           fixed_mu_override: float | None = None,
                           fixed_mu_wheels_override: tuple[float, float, float, float] | None = None) -> CourseBrakingController:
    """按策略名 A/B/C/C_cap/D 与代际版本（v3.0 正圆硬截断 / v4.0 软约束各向异性椭圆）构造控制器。"""
    if params is None:
        if version == "v3.0":
            resolved = DEFAULT_CONTROLLER_PARAMS
        elif version == "v4.0":
            resolved = V4_CONTROLLER_PARAMS
        else:
            raise ValueError(f"未知控制器版本 {version!r}，须为 'v3.0' 或 'v4.0'")
    else:
        resolved = params
    return CourseBrakingController(
        strategy=strategy,
        params=resolved,
        feedback_source=feedback_source,
        fixed_mu_override=fixed_mu_override,
        fixed_mu_wheels_override=fixed_mu_wheels_override,
    )


@dataclass(frozen=True)
class ISMCParams:
    """积分滑模相平面协调底盘控制参数（ISMC-DYC）。"""

    # β-β̇ 附着自适应相平面稳定包络：eta = (|β| + T_pp * max(0, |β̇| - bdot_db)) / B_lim(μ)
    phase_beta_base_deg: float = 7.5
    phase_beta_dot_time_s: float = 0.22
    phase_beta_dot_deadband_radps: float = 0.05
    phase_eta_start: float = 0.65
    phase_eta_full: float = 1.25
    beta_dot_filter_tau_s: float = 0.06
    r_ref_dot_filter_tau_s: float = 0.05

    # 复合积分滑模面 s = (r - r_ref) - k_beta*(β_ex) - k_bdot*β̇_f + λ_I*∫(r - r_ref)dt
    beta_deadband_deg: float = 2.2
    surface_beta_base: float = 1.25
    surface_beta_risk_gain: float = 2.80
    surface_bdot_risk_gain: float = 0.45
    surface_int_gain: float = 1.10
    surface_int_limit: float = 0.22

    # 边界层连续滑模切换律 Mz_sw = -K_sw(rho) * tanh(s / phi)
    # 小误差斜率 K0 / phi ≈ 4700 N·m/(rad/s)，兼顾 EKF 抗噪与失稳区强收敛（最高 6600 N·m）
    boundary_layer_phi: float = 0.38
    switching_gain_base_nm: float = 1800.0
    switching_gain_risk_nm: float = 4800.0
    eq_control_weight: float = 0.22
    eq_control_max_nm: float = 1200.0
    max_yaw_moment_nm: float = 6800.0

    # 无踏板过弯主动制动矢量（Brake Torque Vectoring）门限，避免直行或微转向误制动
    coasting_min_speed_mps: float = 6.0
    coasting_surface_deadband: float = 0.08
    coasting_eta_trigger: float = 0.55
    coasting_max_yaw_moment_nm: float = 4800.0
    coasting_max_brake_pressure: float = 0.72
    min_speed_mps: float = 2.0


DEFAULT_ISMC_PARAMS = ISMCParams()


def compute_phase_plane_risk(beta_rad: float, beta_dot_radps: float, mu_est: float,
                             params: ISMCParams = DEFAULT_ISMC_PARAMS) -> tuple[float, float]:
    """计算 β-β̇ 附着自适应相平面越界比 eta 与平滑稳定权重 rho ∈ [0, 1]。"""
    mu_scale = max(0.55, min(1.15, max(0.1, mu_est) / 0.85))
    b_lim = math.radians(params.phase_beta_base_deg) * mu_scale
    bdot_eff = max(0.0, abs(beta_dot_radps) - params.phase_beta_dot_deadband_radps)
    eta = (abs(beta_rad) + params.phase_beta_dot_time_s * bdot_eff) / max(b_lim, 1e-4)
    span = max(params.phase_eta_full - params.phase_eta_start, 1e-4)
    t = max(0.0, min(1.0, (eta - params.phase_eta_start) / span))
    rho = t * t * (3.0 - 2.0 * t)
    return eta, rho


def compute_ismc_desired_moment(
    inp: ControllerInput,
    r_ref: float,
    r_ref_dot: float,
    beta_dot_filt: float,
    yaw_err_int: float,
    nominal_config,
    dt: float,
    params: ISMCParams = DEFAULT_ISMC_PARAMS,
    *,
    coasting: bool = False,
) -> dict[str, float]:
    """2-DOF 等效控制 + β-β̇ 相平面自适应积分滑模横摆力矩求算（ISO 8855：+Mz 逆时针左转）。"""
    eta, rho = compute_phase_plane_risk(inp.beta_rad, beta_dot_filt, inp.mu_est, params)
    yaw_err = r_ref - inp.r_radps
    if inp.speed_mps < params.min_speed_mps:
        return {
            "mz_des_nm": 0.0, "mz_eq_nm": 0.0, "mz_sw_nm": 0.0,
            "sliding_surface_s": 0.0, "phase_plane_eta": eta, "phase_plane_rho": rho,
            "yaw_err_radps": yaw_err, "yaw_err_int": 0.0,
        }

    m = float(nominal_config.mass)
    L = float(nominal_config.wheelbase)
    b = L * float(nominal_config.front_weight_share)
    a = L - b
    iz = float(nominal_config.body_inertia[2]) if nominal_config.body_inertia is not None else 0.25 * m * L * L
    fz_f0 = 0.5 * m * G * (b / L)
    fz_r0 = 0.5 * m * G * (a / L)
    _, cy_f = tire_stiffness(fz_f0, nominal_config)
    _, cy_r = tire_stiffness(fz_r0, nominal_config, rear=True)
    cf = max(1.0, 2.0 * cy_f)
    cr = max(1.0, 2.0 * cy_r)
    u = max(inp.u_mps, 3.0)

    # 2-DOF 稳态参考侧偏角（按附着安全边界限幅，避免追随过大侧偏）
    beta_ref_raw = (b / u - m * a * u / (L * cr)) * r_ref
    beta_ref_lim = min(0.035, 0.04 * max(0.2, inp.mu_est))
    beta_ref = max(-beta_ref_lim, min(beta_ref_lim, beta_ref_raw))

    # 滑模面 s = (r - r_ref) - k_beta(rho)*beta_ex - k_bdot(rho)*β̇_f + λ_I * ∫(r - r_ref)dt
    e_r = inp.r_radps - r_ref
    beta_db = math.radians(params.beta_deadband_deg)
    raw_eb = inp.beta_rad - beta_ref
    e_beta = math.copysign(max(0.0, abs(raw_eb) - beta_db), raw_eb)
    bdot_term = beta_dot_filt if abs(raw_eb) > beta_db else 0.0
    # 轻微死区避免直行带噪微小抖动触发积分漂移
    int_drive = 0.0 if (abs(e_r) < 0.025 and rho < 0.05) else e_r
    cand_int = max(-params.surface_int_limit, min(params.surface_int_limit, yaw_err_int + int_drive * dt))
    if rho < 0.05 and abs(e_r) < 0.04:
        cand_int *= math.exp(-dt / 0.25)

    k_beta = params.surface_beta_base + params.surface_beta_risk_gain * rho
    k_bdot = params.surface_bdot_risk_gain * rho
    s = e_r - k_beta * e_beta - k_bdot * bdot_term + params.surface_int_gain * cand_int

    # 无踏板过弯防误介入死区：未接近相平面边界且滑模面在死区内时保持零制动
    if coasting and inp.speed_mps < params.coasting_min_speed_mps:
        return {
            "mz_des_nm": 0.0, "mz_eq_nm": 0.0, "mz_sw_nm": 0.0,
            "sliding_surface_s": s, "phase_plane_eta": eta, "phase_plane_rho": rho,
            "yaw_err_radps": yaw_err, "yaw_err_int": 0.0,
        }
    if coasting and eta < params.coasting_eta_trigger and abs(s) <= params.coasting_surface_deadband:
        return {
            "mz_des_nm": 0.0, "mz_eq_nm": 0.0, "mz_sw_nm": 0.0,
            "sliding_surface_s": s, "phase_plane_eta": eta, "phase_plane_rho": rho,
            "yaw_err_radps": yaw_err, "yaw_err_int": cand_int * 0.9,
        }

    # 等效控制项：抵消 2-DOF 标称横摆动力学偏差，在深非线性失稳区平滑退让给滑模切换项
    natural_mz = a * cf * inp.delta_rad - (a * cf - b * cr) * inp.beta_rad - ((a * a * cf + b * b * cr) / u) * inp.r_radps
    eq_conf = params.eq_control_weight * (1.0 - 0.70 * rho) * (0.35 if coasting else 1.0)
    mz_eq = max(-params.eq_control_max_nm, min(params.eq_control_max_nm, eq_conf * (iz * r_ref_dot - natural_mz)))

    # 边界层连续滑模切换项（tanh 光滑过渡消除高频抖振）
    s_eff = s
    if coasting and eta < params.coasting_eta_trigger:
        s_eff = math.copysign(max(0.0, abs(s) - params.coasting_surface_deadband), s)
    k_sw = params.switching_gain_base_nm + params.switching_gain_risk_nm * rho
    mz_sw = -k_sw * math.tanh(s_eff / max(params.boundary_layer_phi, 1e-3))

    mz_limit = params.coasting_max_yaw_moment_nm if coasting else params.max_yaw_moment_nm
    raw_mz = mz_eq + mz_sw
    mz_des = max(-mz_limit, min(mz_limit, raw_mz))
    # 抗积分饱和
    if abs(raw_mz) > mz_limit and e_r * s > 0.0:
        new_int = yaw_err_int
    else:
        new_int = cand_int
    return {
        "mz_des_nm": mz_des,
        "mz_eq_nm": mz_eq,
        "mz_sw_nm": mz_sw,
        "sliding_surface_s": s,
        "phase_plane_eta": eta,
        "phase_plane_rho": rho,
        "yaw_err_radps": yaw_err,
        "yaw_err_int": new_int,
    }


class ISMCChassisController:
    """积分滑模相平面底盘控制器（ISMC-DYC）：制动与无踏板过弯统一四轮摩擦椭圆 QP 分配。"""

    def __init__(
        self,
        *,
        ismc_params: ISMCParams = DEFAULT_ISMC_PARAMS,
        alloc_params: ControllerParams = V4_CONTROLLER_PARAMS,
        feedback_source: str | None = None,
        allow_coasting_tv: bool = True,
        fixed_mu_override: float | None = None,
        fixed_mu_wheels_override: tuple[float, float, float, float] | None = None,
    ):
        self.strategy = "ISMC"
        self.ismc_params = ismc_params
        self.params = alloc_params
        self.controller_version = CONTROLLER_VERSION_ISMC
        self.allow_coasting_tv = bool(allow_coasting_tv)
        self._explicit_feedback_source = feedback_source
        self.feedback_source = feedback_source or "truth"
        self.fixed_mu_override = fixed_mu_override
        self.fixed_mu_wheels_override = fixed_mu_wheels_override
        self.nominal_config = None
        self.options = None
        self.abs_limiter = ABSSlipLimiter(alloc_params)
        self._latest_estimate = None
        self._yaw_err_int = 0.0
        self._prev_beta_rad = 0.0
        self._beta_dot_filt = 0.0
        self._prev_r_ref = 0.0
        self._r_ref_dot_filt = 0.0
        self._step_counter = 0
        self._held_pressures: tuple[float, float, float, float] | None = None
        self._last_telemetry: dict = {}

    def set_estimate(self, estimate) -> None:
        self._latest_estimate = estimate

    def reset(self, nominal_config, options, initial_snapshot) -> None:
        self.nominal_config = nominal_config
        self.options = options
        if self._explicit_feedback_source is not None:
            self.feedback_source = self._explicit_feedback_source
        else:
            self.feedback_source = getattr(options, "feedback_source", "truth")
        self.abs_limiter.reset()
        self._yaw_err_int = 0.0
        self._beta_dot_filt = 0.0
        self._r_ref_dot_filt = 0.0
        self._step_counter = 0
        self._held_pressures = None
        if initial_snapshot is not None:
            inp = extract_controller_input(
                initial_snapshot, nominal_config,
                feedback_source=self.feedback_source, estimate=self._latest_estimate,
                fixed_mu_override=self.fixed_mu_override,
                fixed_mu_wheels_override=self.fixed_mu_wheels_override,
            )
            self._prev_beta_rad = inp.beta_rad
            r_ref, _, _ = compute_2dof_reference(inp, nominal_config, self.params)
            self._prev_r_ref = r_ref
        else:
            self._prev_beta_rad = 0.0
            self._prev_r_ref = 0.0
        self._last_telemetry = {}

    def compute(self, snapshot, command: VehicleCommand, elapsed: float, dt: float) -> VehicleCommand:
        if self.nominal_config is None:
            raise RuntimeError("ISMC 控制器尚未 reset")
        eff_dt = max(float(dt), 1e-4)
        self._step_counter += 1
        inp = extract_controller_input(
            snapshot, self.nominal_config,
            feedback_source=self.feedback_source, estimate=self._latest_estimate,
            fixed_mu_override=self.fixed_mu_override,
            fixed_mu_wheels_override=self.fixed_mu_wheels_override,
        )
        r_ref, r_lin, r_max = compute_2dof_reference(inp, self.nominal_config, self.params)

        # 一阶低通滤波计算 β̇ 与 ṙ_ref，抑制 EKF/观测器微分噪声
        alpha_b = eff_dt / (self.ismc_params.beta_dot_filter_tau_s + eff_dt)
        raw_bdot = (inp.beta_rad - self._prev_beta_rad) / eff_dt
        self._beta_dot_filt += alpha_b * (raw_bdot - self._beta_dot_filt)
        self._prev_beta_rad = inp.beta_rad

        alpha_r = eff_dt / (self.ismc_params.r_ref_dot_filter_tau_s + eff_dt)
        raw_rdot = (r_ref - self._prev_r_ref) / eff_dt
        self._r_ref_dot_filt += alpha_r * (raw_rdot - self._r_ref_dot_filt)
        self._prev_r_ref = r_ref

        brake_demand = max(0.0, min(1.0, float(command.brake)))
        coasting = brake_demand <= 1e-6

        if coasting and not self.allow_coasting_tv:
            self._held_pressures = (0.0, 0.0, 0.0, 0.0)
            self.abs_limiter.reset()
            self._yaw_err_int = 0.0
            eta, rho = compute_phase_plane_risk(inp.beta_rad, self._beta_dot_filt, inp.mu_est, self.ismc_params)
            self._last_telemetry = {
                "controller_version": self.controller_version,
                "strategy": self.strategy,
                "feedback_source": inp.feedback_source,
                "r_ref_radps": r_ref,
                "yaw_err_radps": r_ref - inp.r_radps,
                "beta_iso_deg": math.degrees(inp.beta_rad),
                "sliding_surface_s": 0.0,
                "phase_plane_eta": eta,
                "phase_plane_rho": rho,
                "mz_des_nm": 0.0,
                "mz_alloc_delta_nm": 0.0,
                "coasting_tv_active": False,
                "updated_this_tick": True,
            }
            return replace(command, wheel_brakes=self._held_pressures)

        ismc = compute_ismc_desired_moment(
            inp, r_ref, self._r_ref_dot_filt, self._beta_dot_filt, self._yaw_err_int,
            self.nominal_config, eff_dt, self.ismc_params, coasting=coasting,
        )
        self._yaw_err_int = ismc["yaw_err_int"]
        mz_des = ismc["mz_des_nm"]
        yaw_err = ismc["yaw_err_radps"]

        if coasting and abs(mz_des) < 1e-3:
            self._held_pressures = (0.0, 0.0, 0.0, 0.0)
            if any(self.abs_limiter.active):
                self.abs_limiter.reset()
            self._last_telemetry = {
                "controller_version": self.controller_version,
                "strategy": self.strategy,
                "feedback_source": inp.feedback_source,
                "r_ref_radps": r_ref,
                "r_lin_radps": r_lin,
                "r_max_radps": r_max,
                "yaw_err_radps": yaw_err,
                "beta_iso_deg": math.degrees(inp.beta_rad),
                "sliding_surface_s": ismc["sliding_surface_s"],
                "phase_plane_eta": ismc["phase_plane_eta"],
                "phase_plane_rho": ismc["phase_plane_rho"],
                "mz_eq_nm": 0.0,
                "mz_sw_nm": 0.0,
                "mz_des_nm": 0.0,
                "mz_alloc_nm": 0.0,
                "mz_alloc_delta_nm": 0.0,
                "coasting_tv_active": False,
                "abs_act_fl": False, "abs_act_fr": False, "abs_act_rl": False, "abs_act_rr": False,
                "updated_this_tick": True,
            }
            return replace(command, wheel_brakes=self._held_pressures)

        f_cap = wheel_brake_capacities(self.nominal_config)
        lever_arms = wheel_yaw_lever_arms_iso(self.nominal_config, inp.wheel_steer_rad)
        abs_mu_arg = inp.wheel_mu if inp.wheel_mu is not None else inp.mu_est
        u_abs_max, abs_act, lam_ref = self.abs_limiter.step(inp.wheel_kappa, inp.speed_mps, abs_mu_arg, eff_dt)
        if coasting:
            cap_p = self.ismc_params.coasting_max_brake_pressure
            u_abs_max = tuple(min(cap_p, float(u)) for u in u_abs_max)

        alloc = allocate_coordinated_d(
            brake_demand, mz_des, inp, self.nominal_config, f_cap, lever_arms, u_abs_max,
            self.params, constraint_mode="ellipse", yaw_err_radps=yaw_err,
        )
        pressures = alloc["pressures"]
        self._held_pressures = pressures
        f_cmd = alloc["f_cmd"]
        mz_alloc = sum(lever_arms[i] * f_cmd[i] for i in range(4))
        mz_alloc_delta = float(alloc.get("mz_alloc_delta_nm", mz_alloc))

        telem = {
            "controller_version": self.controller_version,
            "strategy": self.strategy,
            "feedback_source": inp.feedback_source,
            "uses_ideal_tire_force_truth": inp.uses_ideal_tire_force_truth,
            "r_ref_radps": r_ref,
            "r_lin_radps": r_lin,
            "r_max_radps": r_max,
            "yaw_err_radps": yaw_err,
            "beta_iso_deg": math.degrees(inp.beta_rad),
            "sliding_surface_s": ismc["sliding_surface_s"],
            "phase_plane_eta": ismc["phase_plane_eta"],
            "phase_plane_rho": ismc["phase_plane_rho"],
            "mz_eq_nm": ismc["mz_eq_nm"],
            "mz_sw_nm": ismc["mz_sw_nm"],
            "mz_des_nm": mz_des,
            "mz_alloc_nm": mz_alloc,
            "mz_alloc_delta_nm": mz_alloc_delta,
            "abs_target_slip": lam_ref,
            "abs_dyc_conflict_wheels": alloc["conflict_wheels"],
            "qp_kkt_residual": alloc["kkt_residual"],
            "coasting_tv_active": coasting and (abs(mz_alloc_delta) > 60.0 or max(pressures) > 0.03),
            "updated_this_tick": True,
        }
        for idx, w in enumerate(WHEELS):
            telem[f"u_abs_{w}"] = u_abs_max[idx]
            telem[f"abs_act_{w}"] = abs_act[idx]
            telem[f"p_cmd_{w}"] = pressures[idx]
            telem[f"f_cmd_{w}_N"] = f_cmd[idx]
        self._last_telemetry = telem
        return replace(command, wheel_brakes=pressures)

    def telemetry(self) -> dict:
        return self._last_telemetry


def make_ismc_controller(
    *,
    feedback_source: str | None = None,
    allow_coasting_tv: bool = True,
    ismc_params: ISMCParams = DEFAULT_ISMC_PARAMS,
    fixed_mu_override: float | None = None,
    fixed_mu_wheels_override: tuple[float, float, float, float] | None = None,
) -> ISMCChassisController:
    """构造积分滑模相平面协调底盘控制器（ISMC-DYC）。"""
    return ISMCChassisController(
        ismc_params=ismc_params,
        alloc_params=V4_CONTROLLER_PARAMS,
        feedback_source=feedback_source,
        allow_coasting_tv=allow_coasting_tv,
        fixed_mu_override=fixed_mu_override,
        fixed_mu_wheels_override=fixed_mu_wheels_override,
    )
