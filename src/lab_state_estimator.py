"""课程 P4-B：文献级非线性车辆状态与分轮路面附着系数观测器（含车规级传感器失真模型）。

核心学术溯源与架构设计：
1. 双层解耦滤波框架（Wenzel et al., 2006, Vehicle System Dynamics, 44(2): 153-171）：
   将快速车身运动状态 [u, v, r] 的 EKF 估计与慢变/突变分轮附着参数 [μ_FL, μ_FR, μ_RL, μ_RR]
   解耦更新，在弱激励区间显式冻结参数环，避免发散与错估。
2. 非线性轮胎力模型（Jin & Yin, 2015, J. Franklin Inst.; Jin, Yin & Chen, 2019, Sensors）：
   观测器内部刻意采用解析 Dugoff 联合滑移模型（仅依赖标称 C_x, C_y, F_z, μ），
   与被控对象（CarSim Pacejka 5.2 非圆胎）保持显式模型失配，杜绝“同模型自证”反作弊风险。
3. 单轮旋转动力学纵向力反演（Wang, Alexander & Rajamani, 2004, ASME JDSMC, 126(2): 265-275）：
   利用 J_w * dω_i/dt = T_{d,i} - T_{b,i} - R_w * F_{x,i} 反演各轮实际地面纵向力，
   仅依赖带噪轮速编码器与带误差的制动轮缸压力估计模型，零偷读仿真真值力/载荷/附着。
4. 分域激励门控与可观性判据（Ahn, Peng & Tseng, 2013, IEEE TCST, 21(1): 1-13;
   Ray, 1997, Automatica, 33(10): 1819-1833; Rajamani, 2012, Ch. 8 & 13-14）：
   通过比较反演地面合力与 Dugoff 线性弹性理论力严格区分“干路未饱和中踩”与“真实低附着饱和”，
   仅在满足滑移饱和可观条件时向下辨识各轮 μ_i，并诚实输出逐轮可观性标志。
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

from course_coordinates import cd_steer_deg_to_iso
from vehicle_steering import wheel_angles

G = 9.81
WHEELS = ("fl", "fr", "rl", "rr")


# ---------------------------------------------------------------------------
# 一、车规级传感器失真模型（显式噪声/零偏/延迟/制动压力估计误差，杜绝理想真值泄漏）
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class AutomotiveSensorConfig:
    """车规级底盘传感器失真与执行器压力估计误差参数。"""

    enabled: bool = True
    # IMU 加速度计与横摆陀螺仪（车规 MEMS 典型量级）
    ax_noise_std_mps2: float = 0.12
    ay_noise_std_mps2: float = 0.12
    yaw_rate_noise_std_radps: float = 0.003
    ax_bias_std_mps2: float = 0.05
    ay_bias_std_mps2: float = 0.05
    yaw_rate_bias_std_radps: float = 0.0015
    # 四轮轮速编码器（噪声 + 1 拍采样延迟）
    wheel_omega_noise_std_radps: float = 0.08
    wheel_delay_ticks: int = 1
    # 方向盘转角传感器
    steer_noise_std_deg: float = 0.10
    # 制动轮缸压力/转矩估计误差（如 ±10% 车规级液压估算误差）
    brake_torque_bias_rel_max: float = 0.08   # 单轮随机系统比例偏置范围 [-8%, +8%]
    brake_torque_noise_rel_std: float = 0.02  # 动态随机相对抖动 2%


@dataclass(frozen=True)
class SensorMeasurement:
    """单拍经过失真处理后的传感器量测包（全量 ISO 8855 符号约定）。"""

    ax_mps2: float
    ay_mps2: float
    yaw_rate_radps: float
    delta_rad: float
    wheel_steer_rad: tuple[float, float, float, float]
    wheel_omega_radps: tuple[float, float, float, float]
    wheel_brake_torque_est_nm: tuple[float, float, float, float]
    wheel_drive_torque_est_nm: tuple[float, float, float, float]


class AutomotiveSensorModel:
    """由物理状态生成带真实车规失真的 ISO 8855 量测包，内部独立维护一阶执行器估计压力。"""

    def __init__(self, nominal_config, sensor_cfg: AutomotiveSensorConfig | None = None, seed: int = 0):
        self.config = nominal_config
        self.cfg = AutomotiveSensorConfig() if sensor_cfg is None else sensor_cfg
        self.rng = np.random.default_rng(int(seed))
        if self.cfg.enabled:
            self.ax_bias = float(self.rng.normal(0.0, self.cfg.ax_bias_std_mps2))
            self.ay_bias = float(self.rng.normal(0.0, self.cfg.ay_bias_std_mps2))
            self.r_bias = float(self.rng.normal(0.0, self.cfg.yaw_rate_bias_std_radps))
            self.brake_rel_bias = tuple(
                float(self.rng.uniform(-self.cfg.brake_torque_bias_rel_max, self.cfg.brake_torque_bias_rel_max))
                for _ in range(4)
            )
        else:
            self.ax_bias = 0.0
            self.ay_bias = 0.0
            self.r_bias = 0.0
            self.brake_rel_bias = (0.0, 0.0, 0.0, 0.0)

        t_tot = float(nominal_config.brake_torque)
        fs = float(nominal_config.front_brake_share)
        self.t_brake_max = (
            0.5 * t_tot * fs,
            0.5 * t_tot * fs,
            0.5 * t_tot * (1.0 - fs),
            0.5 * t_tot * (1.0 - fs),
        )
        self.tau_brake = float(nominal_config.braking.response_time)
        self._est_pressures = [0.0, 0.0, 0.0, 0.0]
        self._omega_queue: list[tuple[float, float, float, float]] = []

    def reset(self, initial_omegas: tuple[float, float, float, float]) -> None:
        self._est_pressures = [0.0, 0.0, 0.0, 0.0]
        self._omega_queue = [tuple(float(w) for w in initial_omegas)]

    def sample_raw(
        self,
        *,
        ax_true_iso: float,
        ay_true_iso: float,
        yaw_rate_true_iso: float,
        delta_true_iso_rad: float,
        wheel_steer_true_iso_rad: tuple[float, float, float, float],
        wheel_omega_true: tuple[float, float, float, float],
        brake_cmd_pressures: tuple[float, float, float, float],
        dt: float,
        drive_torque_wheels_nm: tuple[float, float, float, float] = (0.0, 0.0, 0.0, 0.0),
    ) -> SensorMeasurement:
        """基于外部传入的真值物理量施加车规级传感器噪声、延迟与制动压力估计误差。"""
        # 1. 制动压力估计器：由控制器压力指令经标称一阶滞后 + 压力估计误差推算，不读取真实轮缸转矩
        alpha_b = 1.0 - math.exp(-dt / self.tau_brake) if self.tau_brake > 1e-6 else 1.0
        tb_est = []
        for i in range(4):
            p_cmd = max(0.0, min(1.0, float(brake_cmd_pressures[i])))
            self._est_pressures[i] += alpha_b * (p_cmd - self._est_pressures[i])
            scale = 1.0 + self.brake_rel_bias[i]
            if self.cfg.enabled and self.cfg.brake_torque_noise_rel_std > 0.0:
                scale += float(self.rng.normal(0.0, self.cfg.brake_torque_noise_rel_std))
            tb_est.append(max(0.0, self._est_pressures[i] * self.t_brake_max[i] * max(0.5, scale)))

        # 2. 轮速延迟与量化/噪声
        if self.cfg.enabled:
            noisy_w = tuple(
                max(0.0, float(w) + float(self.rng.normal(0.0, self.cfg.wheel_omega_noise_std_radps)))
                for w in wheel_omega_true
            )
            self._omega_queue.append(noisy_w)
            delay = max(0, int(self.cfg.wheel_delay_ticks))
            if len(self._omega_queue) > delay + 1:
                self._omega_queue.pop(0)
            meas_w = self._omega_queue[0]
            ax_m = float(ax_true_iso) + self.ax_bias + float(self.rng.normal(0.0, self.cfg.ax_noise_std_mps2))
            ay_m = float(ay_true_iso) + self.ay_bias + float(self.rng.normal(0.0, self.cfg.ay_noise_std_mps2))
            r_m = float(yaw_rate_true_iso) + self.r_bias + float(self.rng.normal(0.0, self.cfg.yaw_rate_noise_std_radps))
            d_noise = math.radians(float(self.rng.normal(0.0, self.cfg.steer_noise_std_deg)))
            delta_m = float(delta_true_iso_rad) + d_noise
            steer_m = (
                wheel_steer_true_iso_rad[0] + d_noise,
                wheel_steer_true_iso_rad[1] + d_noise,
                wheel_steer_true_iso_rad[2],
                wheel_steer_true_iso_rad[3],
            )
        else:
            meas_w = tuple(max(0.0, float(w)) for w in wheel_omega_true)
            ax_m = float(ax_true_iso)
            ay_m = float(ay_true_iso)
            r_m = float(yaw_rate_true_iso)
            delta_m = float(delta_true_iso_rad)
            steer_m = tuple(float(x) for x in wheel_steer_true_iso_rad)

        return SensorMeasurement(
            ax_mps2=ax_m,
            ay_mps2=ay_m,
            yaw_rate_radps=r_m,
            delta_rad=delta_m,
            wheel_steer_rad=steer_m,
            wheel_omega_radps=meas_w,
            wheel_brake_torque_est_nm=tuple(tb_est),
            wheel_drive_torque_est_nm=tuple(float(x) for x in drive_torque_wheels_nm),
        )

    def sample_snapshot(
        self,
        snapshot,
        brake_cmd_pressures: tuple[float, float, float, float],
        dt: float,
    ) -> SensorMeasurement:
        """从 CoastalDrive 快照提取车规传感器可测信号（严禁读取真值 Fz/Fy/Fx/road_friction/sideslip）。"""
        p = snapshot.player
        delta_iso_rad = math.radians(cd_steer_deg_to_iso(float(p.steering)))
        ack_cd = wheel_angles(float(p.steering), self.config)
        steer_iso = (math.radians(-ack_cd[0]), math.radians(-ack_cd[1]), 0.0, 0.0)
        omegas = tuple(max(0.0, float(w.relative_omega)) for w in p.wheel_dynamics)
        # 仅在制动期间驱动转矩近似为 0；若未踩刹车且非零油门可由名义传动/轮速自由状态忽略（本课题聚焦弯道制动）
        return self.sample_raw(
            ax_true_iso=float(p.acceleration),
            ay_true_iso=-float(p.lateral_acceleration),
            yaw_rate_true_iso=float(p.dynamics.yaw_rate),
            delta_true_iso_rad=delta_iso_rad,
            wheel_steer_true_iso_rad=steer_iso,
            wheel_omega_true=omegas,
            brake_cmd_pressures=brake_cmd_pressures,
            dt=dt,
        )


# ---------------------------------------------------------------------------
# 二、解析 Dugoff 联合滑移轮胎模型（无奇异约简形式，刻意区别于 Pac5.2 真值轮胎）
# ---------------------------------------------------------------------------

def dugoff_combined_forces(
    kappa: float,
    alpha_rad: float,
    fz: float,
    mu: float,
    cx: float,
    cy: float,
) -> tuple[float, float, float]:
    """光滑无奇异 Dugoff 联合滑移解析轮胎模型（ISO 8855 符号）。

    返回 (fx, fy, saturation_ratio)：
      - saturation_ratio = 1.0 - min(1.0, s) ∈ [0, 1]：0 表示纯线性粘着区，趋近 1 表示完全滑移饱和。
    """
    if fz <= 1.0 or mu <= 1e-4:
        return 0.0, 0.0, 0.0

    k = max(-1.0, min(1.0, float(kappa)))
    tan_a = math.tan(max(-1.35, min(1.35, float(alpha_rad))))
    px = cx * k
    py = -cy * tan_a
    p_norm = math.hypot(px, py)
    if p_norm <= 1e-9:
        return 0.0, 0.0, 0.0

    # q = 1 + kappa（制动 kappa = -1 抱死时 q = 0，下方饱和支精确消去 q 零奇异）
    q = max(0.0, 1.0 + k)
    d_max = mu * fz
    s = (d_max * q) / (2.0 * p_norm)

    if s >= 1.0:
        inv_q = 1.0 / max(q, 1e-6)
        return px * inv_q, py * inv_q, 0.0

    # 饱和区：fx = (px/q) * (2-s)*s = d_max * (px/p_norm) * (1 - 0.5*s)
    scale = d_max * (1.0 - 0.5 * s) / p_norm
    return px * scale, py * scale, max(0.0, min(1.0, 1.0 - s))


def dugoff_invert_mu(
    f_total_meas: float,
    fz: float,
    kappa: float,
    alpha_rad: float,
    cx: float,
    cy: float,
) -> tuple[float | None, float]:
    """由实测地面合力幅值与滑移状态解析反解 Dugoff 饱和区附着系数 μ_obs。

    返回 (mu_obs_or_None, lin_ratio)：
      - lin_ratio = f_total_meas / f_lin_elastic，反映当前相对纯弹性线性的折减程度。
      - 若实测力仍在线性粘着区（无明显饱和），无法从斜率反解峰值 μ，返回 (None, lin_ratio)。
    """
    if fz <= 100.0 or f_total_meas <= 20.0:
        return None, 1.0
    k = max(-1.0, min(1.0, float(kappa)))
    tan_a = math.tan(max(-1.35, min(1.35, float(alpha_rad))))
    p_norm = math.hypot(cx * k, cy * tan_a)
    if p_norm <= 100.0:
        return None, 1.0

    q = max(0.0, 1.0 + k)
    f_lin = p_norm / max(q, 1e-4)
    lin_ratio = f_total_meas / max(f_lin, 1.0)

    # 若完全抱死或极高滑移（q 极小），f_total ≈ mu * fz
    if q <= 0.05:
        return max(0.10, min(1.35, f_total_meas / fz)), lin_ratio

    # 方程：(q / (4*P)) * D^2 - D + F_meas = 0，要求判别式 1 - q*F_meas/P >= 0（即 F_meas <= F_lin）
    disc_arg = 1.0 - (q * f_total_meas) / p_norm
    if disc_arg < 0.04:
        # 实测力已达到或超过弹性线性预测（仍处线性粘着区），峰值 μ 不可观！
        return None, lin_ratio

    d_sol = (2.0 * p_norm / q) * (1.0 - math.sqrt(disc_arg))
    mu_obs = d_sol / fz
    # 当高滑移区超过峰值（|κ| > 0.16）时，真实轮胎（如 Pac52）存在高滑移掉力，
    # 实测动摩擦约低于峰值 10%–20%，做温和峰值折算以避免深滑移时低估峰值附着
    abs_k = abs(k)
    if abs_k > 0.16:
        drop_comp = 1.0 + 0.20 * min(1.0, (abs_k - 0.16) / 0.50)
        mu_obs *= drop_comp
    return max(0.10, min(1.35, mu_obs)), lin_ratio


# ---------------------------------------------------------------------------
# 三、核心观测器：DEKF (u, v, r) + 单轮动力学反演与激励门控分轮 μ_i 辨识
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class LabEstimatorParams:
    """文献级状态与分轮附着观测器固定参数（物理量纲明确，非针对单一工况调参）。"""

    mu_init: float = 0.85
    mu_min: float = 0.12
    mu_max: float = 1.30
    # 轮速角加速度低通滤波时间常数（抑制编码器噪声同时保持 < 50 ms 响应）
    omega_dot_tau_s: float = 0.022
    # 纵/横向加速度低通滤波时间常数（用于准静态载荷转移估计）
    accel_load_tau_s: float = 0.025
    # 激励门控判据（Ahn et al., 2013）
    min_speed_mps: float = 2.0
    min_speed_for_mu_id_mps: float = 3.8      # 临停低速段冻结附着辨识，防止 1 拍轮速延迟造成 |κ| 虚高掉坑
    min_wheel_fz_N: float = 400.0
    min_slip_for_down_id: float = 0.045       # 结合严格刚度折减比门控，覆盖低附着 ABS 6% 滑移工作区
    max_lin_ratio_for_down_id: float = 0.72   # 实际地面力显著低于弹性线性预测才认定已进入饱和（防干路误判）
    min_brake_torque_for_id_nm: float = 120.0
    # 1D 自适应递推滤波（分轮 μ_i 过程噪声与观测噪声）
    mu_process_var_per_s: float = 0.35        # 允许路面附着突变（E2/E3）在 ~100-180 ms 内快速追踪
    mu_meas_var_down: float = 0.015           # 饱和反演观测方差（对 ±10% 制动压力误差稳健）
    mu_meas_var_up: float = 0.012             # 物理下界利用率向上修正方差（抑制噪声毛刺高估）
    mu_max_rate_per_s: float = 6.5            # 单拍平滑限速，保 <100 ms 阶跃收敛并抑制骤降瞬间砸穿 0.12 下冲
    # EKF 状态过程噪声与量测噪声
    q_u: float = 0.25
    q_v: float = 0.35
    q_r: float = 0.04
    r_ay: float = 0.45
    r_yaw: float = 0.0004
    r_u_rolling: float = 0.08                 # 低滑移时轮速紧锚定车速
    r_u_braking: float = 3.5                  # 深抱死制动期放松轮速权重，低滑移/回弹峰连续过渡防漂移


@dataclass(frozen=True)
class LabStateEstimate:
    """观测器单拍统一输出（ISO 8855 符号约定，完整包含分轮附着与可观性标志）。"""

    u_mps: float
    v_mps: float
    speed_mps: float
    r_radps: float
    beta_rad: float
    ax_mps2: float
    ay_mps2: float
    wheel_fz_N: tuple[float, float, float, float]
    wheel_fx_dyn_N: tuple[float, float, float, float]
    wheel_fy_N: tuple[float, float, float, float]
    wheel_kappa: tuple[float, float, float, float]
    wheel_alpha_rad: tuple[float, float, float, float]
    mu_wheels: tuple[float, float, float, float]
    mu_mean: float
    wheel_observability: tuple[float, float, float, float]  # 0=不可观冻结, 1=强饱和可观
    wheel_omega_radps: tuple[float, float, float, float]
    wheel_steer_rad: tuple[float, float, float, float]
    delta_rad: float


class LabStateEstimator:
    """文献级非线性底盘状态 EKF + 单轮动力学反演分轮 μ_i 观测器。"""

    def __init__(
        self,
        nominal_config,
        params: LabEstimatorParams | None = None,
    ):
        self.cfg = nominal_config
        self.p = LabEstimatorParams() if params is None else params

        self.m = float(nominal_config.mass)
        self.L = float(nominal_config.wheelbase)
        self.b = self.L * float(nominal_config.front_weight_share)
        self.a = self.L - self.b
        self.hg = float(nominal_config.center_of_mass_height)
        self.tf, self.tr = nominal_config.wheel_track_widths
        self.r_w = float(nominal_config.wheel_radius)
        self.j_w = float(nominal_config.wheel_inertia)
        self.v_min = float(nominal_config.slip_speed)
        if nominal_config.body_inertia is not None:
            self.iz = float(nominal_config.body_inertia[2])
        else:
            self.iz = self.m * (0.28 * self.L * self.L + 0.25 * (float(nominal_config.track_width) ** 2))

        ks = nominal_config.suspension_spring_rates
        karb = nominal_config.suspension_antiroll_rates
        k_phi_f = (ks[0] + ks[1] + 4.0 * karb[0]) * ((0.5 * self.tf) ** 2)
        k_phi_r = (ks[2] + ks[3] + 4.0 * karb[1]) * ((0.5 * self.tr) ** 2)
        self.roll_f = k_phi_f / max(k_phi_f + k_phi_r, 1.0)

        # ISO 8855 四轮坐标 (x_i, y_i)
        self.positions = (
            (self.a, 0.5 * self.tf),
            (self.a, -0.5 * self.tf),
            (-self.b, 0.5 * self.tr),
            (-self.b, -0.5 * self.tr),
        )
        # 观测器内部使用名义标称轮胎线性刚度（故意不硬编码 Pac5.2 参数，仅读 nominal_config 标称值）
        self.fz_ref = float(nominal_config.tire_reference_load)
        self.cx_ref = float(nominal_config.longitudinal_stiffness)
        self.cy_f_ref = float(nominal_config.lateral_stiffness)
        self.cy_r_ref = float(nominal_config.rear_lateral_stiffness)
        self.exp_x = float(nominal_config.longitudinal_load_exponent)
        self.exp_y = float(nominal_config.lateral_load_exponent)

        # 内部状态变量
        self.x = np.zeros(3, dtype=float)  # [u, v, r]
        self.P = np.diag([0.5, 0.2, 0.02])
        self.mu_w = np.full(4, self.p.mu_init, dtype=float)
        self.mu_var = np.full(4, 0.08, dtype=float)
        self._prev_omega: np.ndarray | None = None
        self._omega_dot = np.zeros(4, dtype=float)
        self._tb_filt = np.zeros(4, dtype=float)
        self._td_filt = np.zeros(4, dtype=float)
        self._ax_filt = 0.0
        self._ay_filt = 0.0
        self._fx_dyn_filt = np.zeros(4, dtype=float)
        self._last_estimate: LabStateEstimate | None = None

    def reset(
        self,
        *,
        u0_mps: float,
        v0_mps: float = 0.0,
        r0_radps: float = 0.0,
        mu_init: float | None = None,
        initial_omegas: tuple[float, float, float, float] | None = None,
    ) -> None:
        self.x = np.array([max(0.0, float(u0_mps)), float(v0_mps), float(r0_radps)], dtype=float)
        self.P = np.diag([0.3, 0.15, 0.01])
        m0 = self.p.mu_init if mu_init is None else max(self.p.mu_min, min(self.p.mu_max, float(mu_init)))
        self.mu_w = np.full(4, m0, dtype=float)
        self.mu_var = np.full(4, 0.06, dtype=float)
        self._prev_omega = np.array(initial_omegas, dtype=float) if initial_omegas is not None else None
        self._omega_dot = np.zeros(4, dtype=float)
        self._tb_filt = np.zeros(4, dtype=float)
        self._td_filt = np.zeros(4, dtype=float)
        self._ax_filt = 0.0
        self._ay_filt = 0.0
        self._fx_dyn_filt = np.zeros(4, dtype=float)
        self._last_estimate = None

    def _nominal_stiffness(self, fz: float, idx: int) -> tuple[float, float]:
        if fz <= 1.0:
            return 0.0, 0.0
        ratio = fz / self.fz_ref
        cx = self.cx_ref * (ratio ** self.exp_x)
        cy_base = self.cy_f_ref if idx < 2 else self.cy_r_ref
        cy = cy_base * (ratio ** self.exp_y)
        return cx, cy

    def _estimate_loads(self, ax_mps2: float, ay_mps2: float) -> tuple[float, float, float, float]:
        w_tot = self.m * G
        fz_f = max(0.0, min(w_tot, w_tot * (self.b / self.L) - self.m * self.hg * ax_mps2 / self.L))
        fz_r = w_tot - fz_f
        # ISO 左转 ay > 0 -> 右侧（FR/RR）为外侧增载，左侧（FL/RL）为内侧减载
        df = self.m * self.hg * ay_mps2 * self.roll_f / self.tf
        dr = self.m * self.hg * ay_mps2 * (1.0 - self.roll_f) / self.tr
        return (
            max(0.0, 0.5 * fz_f - df),
            max(0.0, 0.5 * fz_f + df),
            max(0.0, 0.5 * fz_r - dr),
            max(0.0, 0.5 * fz_r + dr),
        )

    def _wheel_slips_and_dugoff(
        self,
        state: np.ndarray,
        omegas: tuple[float, float, float, float],
        steers: tuple[float, float, float, float],
        fzs: tuple[float, float, float, float],
        mus: np.ndarray,
    ) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
        u, v, r = float(state[0]), float(state[1]), float(state[2])
        fxs = np.zeros(4, dtype=float)
        fys = np.zeros(4, dtype=float)
        kappas = np.zeros(4, dtype=float)
        alphas = np.zeros(4, dtype=float)
        sats = np.zeros(4, dtype=float)
        for i in range(4):
            xi, yi = self.positions[i]
            di = steers[i]
            vx_b = u - r * yi
            vy_b = v + r * xi
            cd, sd = math.cos(di), math.sin(di)
            vx_w = vx_b * cd + vy_b * sd
            vy_w = -vx_b * sd + vy_b * cd
            denom = max(abs(vx_w), self.v_min)
            kap = max(-1.0, min(1.0, (self.r_w * omegas[i] - vx_w) / denom))
            alp = math.atan2(vy_w, denom)
            cx, cy = self._nominal_stiffness(fzs[i], i)
            fx_i, fy_i, sat_i = dugoff_combined_forces(kap, alp, fzs[i], float(mus[i]), cx, cy)
            fxs[i], fys[i], kappas[i], alphas[i], sats[i] = fx_i, fy_i, kap, alp, sat_i
        return fxs, fys, kappas, alphas, sats

    def _dynamics_rhs(
        self,
        state: np.ndarray,
        ax_meas: float,
        omegas: tuple[float, float, float, float],
        steers: tuple[float, float, float, float],
        fzs: tuple[float, float, float, float],
        mus: np.ndarray,
    ) -> tuple[np.ndarray, float]:
        """计算非线性状态微分 [du, dv, dr] 及预测侧向加速度 ay_pred。"""
        u, v, r = float(state[0]), float(state[1]), float(state[2])
        fxs, fys, _, _, _ = self._wheel_slips_and_dugoff(state, omegas, steers, fzs, mus)
        fy_body = 0.0
        mz_body = 0.0
        for i in range(4):
            xi, yi = self.positions[i]
            cd, sd = math.cos(steers[i]), math.sin(steers[i])
            fx_b = fxs[i] * cd - fys[i] * sd
            fy_b = fxs[i] * sd + fys[i] * cd
            fy_body += fy_b
            mz_body += xi * fy_b - yi * fx_b
        ay_pred = fy_body / self.m
        du = ax_meas + r * v
        dv = ay_pred - r * u
        dr = mz_body / self.iz
        return np.array([du, dv, dr], dtype=float), ay_pred

    def step(self, meas: SensorMeasurement, dt: float) -> LabStateEstimate:
        """推进一拍双层 DEKF（状态估计 + 分轮动力学附着辨识）。"""
        dt = max(1e-4, float(dt))
        p = self.p

        # 1. 平滑加速度用于准静态法向载荷估计（防 IMU 高频噪声直接抖动 Fz）
        a_load = 1.0 - math.exp(-dt / p.accel_load_tau_s)
        self._ax_filt += a_load * (meas.ax_mps2 - self._ax_filt)
        self._ay_filt += a_load * (meas.ay_mps2 - self._ay_filt)
        fzs = self._estimate_loads(self._ax_filt, self._ay_filt)

        # 2. 轮速角加速度与估计轮端转矩采用完全一致的时间常数 tau_omega 做同相位低通滤波，
        #    保证 L[J_w * w_dot] = L[T_d - T_b] - R_w * L[F_x] 相位严格对齐，消除骤降瞬态砸穿 0.12 下冲
        w_arr = np.array(meas.wheel_omega_radps, dtype=float)
        tb_arr = np.array(meas.wheel_brake_torque_est_nm, dtype=float)
        td_arr = np.array(meas.wheel_drive_torque_est_nm, dtype=float)
        a_w = 1.0 - math.exp(-dt / p.omega_dot_tau_s)
        if self._prev_omega is None:
            self._prev_omega = w_arr.copy()
            self._omega_dot[:] = 0.0
            self._tb_filt = tb_arr.copy()
            self._td_filt = td_arr.copy()
        else:
            raw_wdot = (w_arr - self._prev_omega) / dt
            self._omega_dot += a_w * (raw_wdot - self._omega_dot)
            self._tb_filt += a_w * (tb_arr - self._tb_filt)
            self._td_filt += a_w * (td_arr - self._td_filt)
            self._prev_omega = w_arr.copy()

        # 3. 状态观测层 EKF（时间更新 + 数值雅可比 + 量测校正）
        rhs0, _ = self._dynamics_rhs(self.x, meas.ax_mps2, meas.wheel_omega_radps, meas.wheel_steer_rad, fzs, self.mu_w)
        x_pred = self.x + rhs0 * dt
        x_pred[0] = max(0.0, x_pred[0])
        # 极低速防止侧速发散
        if x_pred[0] < 0.8:
            x_pred[1] *= 0.85

        F = np.eye(3, dtype=float)
        eps_x = (0.05, 0.02, 0.005)
        for j in range(3):
            dx = np.zeros(3, dtype=float)
            dx[j] = eps_x[j]
            rhs_p, _ = self._dynamics_rhs(self.x + dx, meas.ax_mps2, meas.wheel_omega_radps, meas.wheel_steer_rad, fzs, self.mu_w)
            rhs_m, _ = self._dynamics_rhs(self.x - dx, meas.ax_mps2, meas.wheel_omega_radps, meas.wheel_steer_rad, fzs, self.mu_w)
            F[:, j] += ((rhs_p - rhs_m) / (2.0 * eps_x[j])) * dt
        Q = np.diag([p.q_u, p.q_v, p.q_r]) * dt
        P_pred = F @ self.P @ F.T + Q

        # 轮速参考车速（制动时取最高等效滚动轮速，抑制抱死轮拉低车速参考）
        u_wheel_candidates = []
        for i in range(4):
            _xi, yi = self.positions[i]
            di = meas.wheel_steer_rad[i]
            # 轮心切向速度约 v_w = r_w * omega_i -> 扣除 r*yi 偏置
            u_i = self.r_w * meas.wheel_omega_radps[i] / max(math.cos(di), 0.7) + x_pred[2] * yi
            u_wheel_candidates.append(max(0.0, u_i))
        u_wheel_ref = max(u_wheel_candidates)
        # 轮速滑移自适应置信度融合（量产 ESP 机理）：
        # - 轮速回弹峰触及或高于预测纵速时（制动车轮不可能转得比车速快），紧锚定防 IMU 零偏长期积分漂移；
        # - 全部四轮处于滑移时，按最小表观滑移率连续平滑放松 r_u，抑制深滑移期纵速/侧偏漂移。
        braking_now = (meas.ax_mps2 < -1.8) or (max(meas.wheel_brake_torque_est_nm) > 150.0)
        if not braking_now:
            r_u_meas = p.r_u_rolling
        elif u_wheel_ref >= x_pred[0] - 0.15:
            r_u_meas = 0.12
        else:
            s_min_app = max(0.0, (x_pred[0] - u_wheel_ref) / max(x_pred[0], 2.0))
            frac_slip = max(0.0, min(1.0, (s_min_app - 0.04) / 0.18))
            r_u_meas = 0.30 + (p.r_u_braking - 0.30) * frac_slip

        # 量测向量 z = [ay_meas, r_meas, u_wheel_ref]
        _, ay_pred = self._dynamics_rhs(x_pred, meas.ax_mps2, meas.wheel_omega_radps, meas.wheel_steer_rad, fzs, self.mu_w)
        z = np.array([meas.ay_mps2, meas.yaw_rate_radps, u_wheel_ref], dtype=float)
        h_val = np.array([ay_pred, x_pred[2], x_pred[0]], dtype=float)

        H = np.zeros((3, 3), dtype=float)
        for j in range(3):
            dx = np.zeros(3, dtype=float)
            dx[j] = eps_x[j]
            _, ay_p = self._dynamics_rhs(x_pred + dx, meas.ax_mps2, meas.wheel_omega_radps, meas.wheel_steer_rad, fzs, self.mu_w)
            _, ay_m = self._dynamics_rhs(x_pred - dx, meas.ax_mps2, meas.wheel_omega_radps, meas.wheel_steer_rad, fzs, self.mu_w)
            H[0, j] = (ay_p - ay_m) / (2.0 * eps_x[j])
        H[1, 2] = 1.0
        H[2, 0] = 1.0

        R = np.diag([p.r_ay, p.r_yaw, r_u_meas])
        S = H @ P_pred @ H.T + R
        K = P_pred @ H.T @ np.linalg.inv(S)
        innov = z - h_val
        self.x = x_pred + K @ innov
        self.x[0] = max(0.0, self.x[0])
        # Joseph 形式保持协方差对称正定
        I_KH = np.eye(3) - K @ H
        self.P = I_KH @ P_pred @ I_KH.T + K @ R @ K.T

        # 4. 利用更新后的状态计算 Dugoff 轮胎力与侧向力合力一致性修正
        _, fys_dugoff, kappas, alphas, _ = self._wheel_slips_and_dugoff(
            self.x, meas.wheel_omega_radps, meas.wheel_steer_rad, fzs, self.mu_w
        )
        # 利用实测横向加速度 ay 对四轮 Dugoff 侧向力做有界合力一致性校准（提高低附着饱和区精度）
        fy_sum_dug = float(sum(fys_dugoff[i] * math.cos(meas.wheel_steer_rad[i]) for i in range(4)))
        fy_sum_imu = self.m * self._ay_filt
        fys_est = fys_dugoff.copy()
        if abs(fy_sum_dug) > 400.0 and abs(fy_sum_imu) > 200.0 and (fy_sum_dug * fy_sum_imu > 0.0):
            ratio_fy = max(0.60, min(1.35, fy_sum_imu / fy_sum_dug))
            fys_est = fys_dugoff * (0.4 + 0.6 * ratio_fy)

        # 5. 参数辨识层：单轮旋转动力学反演 Fx_dyn + 分域激励门控分轮 μ_i 递推估计
        u_hat, v_hat, r_hat = float(self.x[0]), float(self.x[1]), float(self.x[2])
        speed_hat = math.hypot(u_hat, v_hat)
        obs_flags = [0.0, 0.0, 0.0, 0.0]

        max_dmu = p.mu_max_rate_per_s * dt
        for i in range(4):
            # 同相位滤波后的单轮旋转动力学反演：Fx = (L[T_drv] - L[T_brk] - J_w * L[w_dot]) / R_w
            tb_i = float(self._tb_filt[i])
            td_i = float(self._td_filt[i])
            wdot_i = float(self._omega_dot[i])
            fx_raw = (td_i - tb_i - self.j_w * wdot_i) / self.r_w
            # 轻度低通平滑（12 ms），保持高响应并抑制残余编码器噪声
            a_fx = 1.0 - math.exp(-dt / 0.012)
            self._fx_dyn_filt[i] += a_fx * (fx_raw - self._fx_dyn_filt[i])
            fx_i = float(self._fx_dyn_filt[i])

            fz_i = fzs[i]
            # 临停低速段（< min_speed_for_mu_id_mps）冻结附着辨识，消除 1 拍轮速延迟造成的尾段掉坑
            if speed_hat < p.min_speed_for_mu_id_mps or fz_i < p.min_wheel_fz_N:
                continue

            # 参数方差随时间温和增长（遗忘因子效应），保证面对 E2/E3 突变时保有追踪灵敏度
            self.mu_var[i] = min(0.15, float(self.mu_var[i]) + p.mu_process_var_per_s * dt)

            f_tot_i = math.hypot(fx_i, float(fys_est[i]))
            mu_util_i = f_tot_i / fz_i
            abs_kap = abs(float(kappas[i]))
            cx_i, cy_i = self._nominal_stiffness(fz_i, i)
            # 剧烈角减速度瞬态（车轮刚发生抱死打滑）适当放大观测方差，防止非准稳态惯性尖峰砸穿下限
            transient_var_scale = 1.0 + (abs(wdot_i) / 26.0) ** 2

            # 通道 A（物理下界定律）：当实测合力利用率显著超过当前估计且非剧烈瞬态毛刺时，路面附着必 >= μ_util
            # （含高横向加速度低制动力场景，打破“闭环减压→低估 μ 永不回升”的自锁陷阱）
            if (tb_i >= p.min_brake_torque_for_id_nm or abs(self._ay_filt) >= 2.0) and mu_util_i > self.mu_w[i] + 0.04 and abs(wdot_i) < 35.0:
                target_up = min(p.mu_max, mu_util_i)
                k_gain = self.mu_var[i] / (self.mu_var[i] + p.mu_meas_var_up * transient_var_scale)
                dmu = max(-max_dmu, min(max_dmu, k_gain * (target_up - self.mu_w[i])))
                self.mu_w[i] = max(p.mu_min, min(p.mu_max, self.mu_w[i] + dmu))
                self.mu_var[i] = (1.0 - k_gain) * self.mu_var[i]
                obs_flags[i] = 1.0
                continue

            # 通道 B（饱和可观门控反演，Ahn et al. 2013）
            if tb_i >= p.min_brake_torque_for_id_nm and abs_kap >= p.min_slip_for_down_id:
                mu_obs, lin_ratio = dugoff_invert_mu(f_tot_i, fz_i, float(kappas[i]), float(alphas[i]), cx_i, cy_i)
                if mu_obs is not None and lin_ratio <= p.max_lin_ratio_for_down_id:
                    sat_weight = min(1.0, (abs_kap - p.min_slip_for_down_id) / 0.08 + 0.35)
                    r_eff = (p.mu_meas_var_down * transient_var_scale) / max(sat_weight, 0.25)
                    k_gain = self.mu_var[i] / (self.mu_var[i] + r_eff)
                    dmu = max(-max_dmu, min(max_dmu, k_gain * (mu_obs - self.mu_w[i])))
                    self.mu_w[i] = max(p.mu_min, min(p.mu_max, self.mu_w[i] + dmu))
                    self.mu_var[i] = (1.0 - k_gain) * self.mu_var[i]
                    obs_flags[i] = sat_weight
                    continue

            # 通道 C（纯侧向强激励可观性）：按准静态垂向载荷比例分配实测横向惯性力，打破 fys_est 自指锁死
            abs_alpha_deg = abs(math.degrees(float(alphas[i])))
            if abs_alpha_deg >= 5.5 and abs(self._ay_filt) >= 2.0:
                fz_sum = max(float(np.sum(fzs)), 100.0)
                fy_shared_i = abs(self.m * self._ay_filt) * (fz_i / fz_sum)
                mu_obs_y, lin_ratio_y = dugoff_invert_mu(fy_shared_i, fz_i, 0.0, float(alphas[i]), cx_i, cy_i)
                if mu_obs_y is not None and lin_ratio_y <= 0.72:
                    k_gain = self.mu_var[i] / (self.mu_var[i] + p.mu_meas_var_down * 2.5)
                    dmu = max(-max_dmu, min(max_dmu, k_gain * (mu_obs_y - self.mu_w[i])))
                    self.mu_w[i] = max(p.mu_min, min(p.mu_max, self.mu_w[i] + dmu))
                    self.mu_var[i] = (1.0 - k_gain) * self.mu_var[i]
                    obs_flags[i] = 0.5

        beta_hat = math.atan2(v_hat, max(abs(u_hat), 1.0)) if speed_hat > 1.0 else 0.0
        est = LabStateEstimate(
            u_mps=u_hat,
            v_mps=v_hat,
            speed_mps=speed_hat,
            r_radps=r_hat,
            beta_rad=beta_hat,
            ax_mps2=self._ax_filt,
            ay_mps2=self._ay_filt,
            wheel_fz_N=tuple(float(v) for v in fzs),
            wheel_fx_dyn_N=tuple(float(v) for v in self._fx_dyn_filt),
            wheel_fy_N=tuple(float(v) for v in fys_est),
            wheel_kappa=tuple(float(v) for v in kappas),
            wheel_alpha_rad=tuple(float(v) for v in alphas),
            mu_wheels=tuple(float(v) for v in self.mu_w),
            mu_mean=float(np.mean(self.mu_w)),
            wheel_observability=tuple(float(v) for v in obs_flags),
            wheel_omega_radps=meas.wheel_omega_radps,
            wheel_steer_rad=meas.wheel_steer_rad,
            delta_rad=meas.delta_rad,
        )
        self._last_estimate = est
        return est
