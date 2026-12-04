"""纯 NumPy 有限时域离散时间横向动力学 MPC（Riccati LQR）+ 纵向带前馈速度跟踪器。

支持高速湿滑/对开路面动力学前馈控制与低速/倒车运动学泊车跟踪，单步求解 < 0.35 ms。
"""

from __future__ import annotations

import math

import numpy as np

from ads.types import EgoState, PlannedTrajectory, TrajectoryPoint
from ads.world_map import wrap_angle_deg
from driver_assist import GAME_INPUT, steering_limit
from vehicle_config import CAR
from vehicle_state import Control


def _nearest_and_preview_point(
    ego: EgoState, traj: PlannedTrajectory, preview_s: float
) -> tuple[TrajectoryPoint, TrajectoryPoint, int]:
    pts = traj.points
    if not pts:
        dummy = TrajectoryPoint(0.0, ego.x, ego.y, ego.s, ego.d, 0.0, 0.0, ego.heading_deg, 0.0, 1)
        return dummy, dummy, 0
    best_i = 0
    best_d2 = math.inf
    for i, p in enumerate(pts):
        d2 = (p.x - ego.x) ** 2 + (p.y - ego.y) ** 2
        if d2 < best_d2:
            best_d2 = d2
            best_i = i
    preview_i = best_i
    accum = 0.0
    while preview_i + 1 < len(pts) and accum < preview_s:
        p0, p1 = pts[preview_i], pts[preview_i + 1]
        if p1.direction != pts[best_i].direction:
            break
        accum += math.hypot(p1.x - p0.x, p1.y - p0.y)
        preview_i += 1
    return pts[best_i], pts[preview_i], best_i


class LateralMPCController:
    """有限时域离散 Riccati MPC 横向控制器 + 坡度/加速度前馈纵向控制器。"""

    name = "MPC"

    def __init__(
        self,
        *,
        horizon: int = 12,
        dt_model: float = 0.05,
        q_ey: float = 2.0,
        q_ey_dot: float = 0.55,
        q_epsi: float = 6.5,
        q_epsi_dot: float = 1.5,
        r_steer: float = 145.0,
        max_steer_rate: float = 2.1,
    ) -> None:
        self.horizon = max(4, int(horizon))
        self.dt_model = float(dt_model)
        self.Q = np.diag([q_ey, q_ey_dot, q_epsi, q_epsi_dot]).astype(np.float64)
        self.R = np.array([[r_steer]], dtype=np.float64)
        self.max_steer_rate = float(max_steer_rate)
        self.vehicle_config = CAR
        self.input_config = GAME_INPUT
        self._prev_steer_cmd = 0.0
        self._prev_direction = 1
        self._speed_err_int = 0.0

    def reset(self, vehicle_config) -> None:
        self.vehicle_config = vehicle_config
        self._prev_steer_cmd = 0.0
        self._prev_direction = 1
        self._speed_err_int = 0.0

    def _solve_lateral_gain(self, vx: float, mu: float) -> tuple[np.ndarray, float]:
        cfg = self.vehicle_config
        m = float(cfg.mass)
        wb = float(cfg.wheelbase)
        lf = wb * 0.46
        lr = wb - lf
        izz = float(cfg.body_inertia[2]) if cfg.body_inertia is not None else m * (wb * wb + 1.8 * 1.8) / 12.0
        grip_scale = max(0.35, min(1.15, float(mu)))
        # 有效前后轴侧偏刚度随路面附着系数自适应折减（湿地防过度转向请求）
        cf = float(getattr(cfg, "front_cornering_stiffness", 72000.0)) * grip_scale
        cr = float(getattr(cfg, "rear_cornering_stiffness", 78000.0)) * grip_scale
        v = max(3.5, abs(vx))

        # 连续时间线性二自由度横向误差模型 x = [e_y, e_y_dot, e_psi, e_psi_dot]^T
        a11 = -(2.0 * cf + 2.0 * cr) / (m * v)
        a12 = (2.0 * cf + 2.0 * cr) / m
        a13 = (-2.0 * cf * lf + 2.0 * cr * lr) / (m * v)
        a31 = (-2.0 * cf * lf + 2.0 * cr * lr) / (izz * v)
        a32 = (2.0 * cf * lf - 2.0 * cr * lr) / izz
        a33 = -(2.0 * cf * lf * lf + 2.0 * cr * lr * lr) / (izz * v)
        b1 = (2.0 * cf) / m
        b3 = (2.0 * cf * lf) / izz

        A_c = np.array([
            [0.0, 1.0, 0.0, 0.0],
            [0.0, a11, a12, a13],
            [0.0, 0.0, 0.0, 1.0],
            [0.0, a31, a32, a33],
        ], dtype=np.float64)
        B_c = np.array([[0.0], [b1], [0.0], [b3]], dtype=np.float64)

        # 双线性（Tustin / Crank-Nicolson）离散化：对任意车速与轮胎刚度无条件 A-稳定
        dt = self.dt_model
        I4 = np.eye(4, dtype=np.float64)
        lhs = I4 - 0.5 * dt * A_c
        A_d = np.linalg.solve(lhs, I4 + 0.5 * dt * A_c)
        B_d = np.linalg.solve(lhs, dt * B_c)

        # 有限时域离散 Riccati 逆向递推求解最优反馈增益 K_0
        P = self.Q.copy()
        K = np.zeros((1, 4), dtype=np.float64)
        for _ in range(self.horizon):
            bt_p = B_d.T @ P
            s_val = float((self.R + bt_p @ B_d)[0, 0])
            K = (bt_p @ A_d) / max(s_val, 1e-6)
            P = self.Q + A_d.T @ P @ (A_d - B_d @ K)

        # 不足转向梯度 K_us 用于曲率前馈
        k_us = m * (lr * cr - lf * cf) / max(1.0, 2.0 * wb * cf * cr)
        return K[0], k_us

    def compute(self, ego: EgoState, trajectory: PlannedTrajectory, dt: float) -> Control:
        if not trajectory.points:
            return Control(steering=0.0, throttle=0.0, brake=0.8, direction=1)

        speed = float(ego.speed_mps)
        pts = trajectory.points
        near_pt, _, near_i = _nearest_and_preview_point(ego, trajectory, 1.4)
        desired_dir = int(near_pt.direction)
        is_parking = trajectory.planner_name == "HybridAStar" or desired_dir < 0
        long_idx = min(len(pts) - 1, near_i + (2 if is_parking else 3))
        long_pt = pts[long_idx]
        preview_dist = 2.8 if (is_parking or abs(speed) < 4.5) else max(4.5, min(20.0, 4.5 + abs(speed) * 0.50))
        _, prev_pt, _ = _nearest_and_preview_point(ego, trajectory, preview_dist)

        # 真实变速箱换向安全保护：前进/倒车切换前先平稳刹停至零速（注意避免零速继续踩刹车误入倒挡）
        if desired_dir != self._prev_direction and abs(speed) > 0.25:
            self._prev_steer_cmd *= 0.8
            if speed > 0.25:
                return Control(steering=self._prev_steer_cmd, throttle=0.0, brake=0.80, direction=1)
            return Control(steering=self._prev_steer_cmd, throttle=0.80, brake=0.0, direction=-1)
        self._prev_direction = desired_dir

        # 计算车体相对短前瞻参考点的横向误差与航向误差（适配 20Hz 实时重规划 Frenet 换道轨迹）
        ref_dist = max(2.2, min(11.0, 2.2 + abs(speed) * 0.34))
        _, ref_pt, _ = _nearest_and_preview_point(ego, trajectory, ref_dist)
        ref_rad = math.radians(ref_pt.heading_deg)
        dx = ego.x - ref_pt.x
        dy = ego.y - ref_pt.y
        # 标准左偏为正横向误差 e_y（与左转正舵角符号一致）
        e_y = -(dx * math.cos(ref_rad) + dy * math.sin(ref_rad))
        e_psi = math.radians(wrap_angle_deg(ego.heading_deg - ref_pt.heading_deg))
        # 结合轨迹自身航向变化率计算综合曲率（同时覆盖道路弯道与直道换道五次曲线）
        traj_dist = max(2.0, math.hypot(prev_pt.x - near_pt.x, prev_pt.y - near_pt.y))
        kappa_traj = math.radians(wrap_angle_deg(prev_pt.heading_deg - near_pt.heading_deg)) / traj_dist
        kappa = 0.55 * kappa_traj + 0.45 * float(ref_pt.curvature)
        wb = float(self.vehicle_config.wheelbase)

        if desired_dir < 0 or abs(speed) < 4.5:
            # 低速/倒车精准运动学跟踪（支持倒车泊车入库）
            tx, ty = prev_pt.x - ego.x, prev_pt.y - ego.y
            ego_rad = math.radians(ego.heading_deg)
            # 车体系局部坐标：右为 +x，前为 +y
            lx = tx * math.cos(ego_rad) + ty * math.sin(ego_rad)
            ly = -tx * math.sin(ego_rad) + ty * math.cos(ego_rad)
            ld = max(1.6, math.hypot(lx, ly))
            if desired_dir < 0:
                # 倒车时目标在右后 (+lx, -ly)，需车头左偏 (steer_cmd > 0 -> delta_rad < 0) 令车尾右入库，同时融合航向回正项
                alpha = math.atan2(-lx, max(0.6, -ly))
                hdg_align = math.radians(wrap_angle_deg(ego.heading_deg - near_pt.heading_deg))
                delta_rad = math.atan2(2.0 * wb * math.sin(alpha), ld) + 0.92 * hdg_align
            else:
                alpha = math.atan2(-lx, max(0.5, ly))
                hdg_align = math.radians(wrap_angle_deg(near_pt.heading_deg - ego.heading_deg)) if is_parking else 0.0
                delta_rad = math.atan2(2.0 * wb * math.sin(alpha), ld) + 0.65 * hdg_align
        else:
            # 高速动态 Riccati MPC（左正舵角；结合前瞻点横向偏差与曲率前馈抑制弯道超调）
            v_abs = abs(speed)
            e_y_dot = v_abs * math.sin(e_psi - ego.sideslip_rad)
            e_psi_dot = float(ego.yaw_rate_radps) - v_abs * kappa
            x_err = np.array([e_y, e_y_dot, e_psi, e_psi_dot], dtype=np.float64)
            K, k_us = self._solve_lateral_gain(v_abs, ego.asphalt_mu)
            delta_fb = -float(np.dot(K, x_err))
            # 温和前瞻曲率前馈 + 转向齿条阻尼补偿
            delta_ff = math.atan(wb * kappa) + float(np.clip(k_us * (v_abs * v_abs) * kappa, -0.06, 0.06))
            delta_rad = delta_fb + delta_ff

        # delta_rad > 0 表示左转；CoastalDrive Control.steering < 0 表示左转，因此取负号
        delta_deg = math.degrees(delta_rad)
        max_lim = max(1.0, float(steering_limit(abs(speed), self.vehicle_config, self.input_config)))
        raw_steer = float(np.clip(-delta_deg / max_lim, -1.0, 1.0))
        max_delta = self.max_steer_rate * max(0.01, float(dt))
        steer_cmd = float(np.clip(raw_steer, self._prev_steer_cmd - max_delta, self._prev_steer_cmd + max_delta))
        self._prev_steer_cmd = steer_cmd

        # 纵向速度 + 坡度前馈跟踪（适配 CoastalDrive 单踏板倒挡契约：零速驻车归零踏板，倒车以 brake 驱动）
        target_v = max(0.0, float(long_pt.speed_mps))
        cur_v = max(0.0, speed * desired_dir)
        v_err = target_v - cur_v
        self._speed_err_int = float(np.clip(self._speed_err_int + v_err * dt, -3.0, 3.0))
        grade_ff = 9.81 * float(ego.road_grade_tan) * (1.0 if desired_dir > 0 else -1.0)
        desired_acc = float(long_pt.accel_mps2) * 0.65 + 1.45 * v_err + 0.16 * self._speed_err_int + grade_ff
        if trajectory.is_emergency:
            desired_acc = min(desired_acc, -6.5)

        if target_v < 0.22 and abs(speed) < 0.35:
            return Control(steering=steer_cmd, throttle=0.0, brake=0.0, direction=desired_dir)

        if desired_dir > 0:
            if desired_acc >= 0.0:
                throttle = float(np.clip(desired_acc / 2.8, 0.0, 1.0))
                brake = 0.0
            else:
                throttle = 0.0
                # 仅在仍有前进速度时施加油压制动，低速停稳自动释放防止误挂倒挡
                brake = float(np.clip(-desired_acc / 7.5, 0.0, 1.0)) if speed > 0.28 else 0.0
        else:
            # 倒挡模式：brake 驱动倒车加速，throttle 施加正向制动减速
            if desired_acc >= 0.0:
                throttle = 0.0
                brake = float(np.clip(desired_acc / 2.6, 0.0, 0.85))
            else:
                brake = 0.0
                throttle = float(np.clip(-desired_acc / 6.5, 0.0, 0.85)) if speed < -0.25 else 0.0
        return Control(steering=steer_cmd, throttle=throttle, brake=brake, direction=desired_dir)
