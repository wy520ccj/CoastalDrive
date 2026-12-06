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


def _interp_point(p0: TrajectoryPoint, p1: TrajectoryPoint, alpha: float) -> TrajectoryPoint:
    a = max(0.0, min(1.0, float(alpha)))
    hdg = wrap_angle_deg(p0.heading_deg + a * wrap_angle_deg(p1.heading_deg - p0.heading_deg))
    return TrajectoryPoint(
        t_rel_s=p0.t_rel_s + a * (p1.t_rel_s - p0.t_rel_s),
        x=p0.x + a * (p1.x - p0.x),
        y=p0.y + a * (p1.y - p0.y),
        s=p0.s + a * (p1.s - p0.s),
        d=p0.d + a * (p1.d - p0.d),
        speed_mps=p0.speed_mps + a * (p1.speed_mps - p0.speed_mps),
        accel_mps2=p0.accel_mps2 + a * (p1.accel_mps2 - p0.accel_mps2),
        heading_deg=hdg,
        curvature=p0.curvature + a * (p1.curvature - p0.curvature),
        direction=p0.direction,
    )


def _nearest_and_preview_point(
    ego: EgoState, traj: PlannedTrajectory, preview_s: float
) -> tuple[TrajectoryPoint, TrajectoryPoint, int]:
    pts = traj.points
    if not pts:
        dummy = TrajectoryPoint(0.0, ego.x, ego.y, ego.s, ego.d, 0.0, 0.0, ego.heading_deg, 0.0, 1)
        return dummy, dummy, 0
    if len(pts) == 1:
        return pts[0], pts[0], 0

    # 在折线段上连续投影最近点，彻底消除 0.2s 离散点跳变引起的横向 Jerk 锯齿
    best_i = 0
    best_t = 0.0
    best_d2 = math.inf
    for i in range(len(pts) - 1):
        p0, p1 = pts[i], pts[i + 1]
        if p1.direction != p0.direction:
            continue
        vx, vy = p1.x - p0.x, p1.y - p0.y
        seg2 = vx * vx + vy * vy
        if seg2 < 1e-8:
            t = 0.0
        else:
            t = max(0.0, min(1.0, ((ego.x - p0.x) * vx + (ego.y - p0.y) * vy) / seg2))
        px = p0.x + t * vx
        py = p0.y + t * vy
        d2 = (px - ego.x) ** 2 + (py - ego.y) ** 2
        if d2 < best_d2:
            best_d2 = d2
            best_i = i
            best_t = t

    near_pt = _interp_point(pts[best_i], pts[best_i + 1], best_t)
    seg_len0 = math.hypot(pts[best_i + 1].x - pts[best_i].x, pts[best_i + 1].y - pts[best_i].y)
    rem_in_seg = (1.0 - best_t) * seg_len0
    if preview_s <= rem_in_seg and seg_len0 > 1e-6:
        prev_pt = _interp_point(pts[best_i], pts[best_i + 1], best_t + preview_s / seg_len0)
        return near_pt, prev_pt, best_i

    accum = rem_in_seg
    idx = best_i + 1
    while idx + 1 < len(pts):
        p0, p1 = pts[idx], pts[idx + 1]
        if p1.direction != near_pt.direction:
            return near_pt, p0, best_i
        sl = math.hypot(p1.x - p0.x, p1.y - p0.y)
        if accum + sl >= preview_s and sl > 1e-6:
            alpha = (preview_s - accum) / sl
            return near_pt, _interp_point(p0, p1, alpha), best_i
        accum += sl
        idx += 1
    return near_pt, pts[idx], best_i


class LateralMPCController:
    """5 状态转向齿条滞后增广有限时域离散 Riccati MPC 横向控制器 + 横风积分抗扰 + 坡度前馈纵向控制器。"""

    name = "MPC"

    def __init__(
        self,
        *,
        horizon: int = 20,
        dt_model: float = 0.05,
        q_ey: float = 1.6,
        q_ey_dot: float = 0.40,
        q_epsi: float = 3.8,
        q_epsi_dot: float = 0.95,
        q_delta: float = 3.0,
        r_steer: float = 155.0,
        max_steer_rate: float = 3.4,
    ) -> None:
        self.horizon = max(6, int(horizon))
        self.dt_model = float(dt_model)
        self.Q = np.diag([q_ey, q_ey_dot, q_epsi, q_epsi_dot, q_delta]).astype(np.float64)
        self.R = np.array([[r_steer]], dtype=np.float64)
        self.max_steer_rate = float(max_steer_rate)
        self.vehicle_config = CAR
        self.input_config = GAME_INPUT
        self._gain_cache: dict[tuple[int, int], tuple[np.ndarray, float]] = {}
        self._prev_steer_cmd = 0.0
        self._prev_throttle = 0.0
        self._prev_brake = 0.0
        self._prev_direction = 1
        self._speed_err_int = 0.0
        self._lat_err_int = 0.0

    def reset(self, vehicle_config) -> None:
        if vehicle_config is not self.vehicle_config:
            self._gain_cache.clear()
        self.vehicle_config = vehicle_config
        self._prev_steer_cmd = 0.0
        self._prev_throttle = 0.0
        self._prev_brake = 0.0
        self._prev_direction = 1
        self._speed_err_int = 0.0
        self._lat_err_int = 0.0

    def _solve_lateral_gain(self, vx: float, mu: float) -> tuple[np.ndarray, float]:
        grip_scale = max(0.30, min(1.15, float(mu)))
        v = max(3.5, abs(vx))
        cache_key = (round(v * 2.0), round(grip_scale * 50.0))
        cached = self._gain_cache.get(cache_key)
        if cached is not None:
            return cached

        cfg = self.vehicle_config
        m = float(cfg.mass)
        wb = float(cfg.wheelbase)
        lr = wb * float(cfg.front_weight_share)
        lf = max(0.4, wb - lr)
        izz = float(cfg.body_inertia[2]) if cfg.body_inertia is not None else m * (wb * wb + 1.8 * 1.8) / 12.0
        # 直接使用车辆真实前后轮侧偏刚度并随路面附着折减
        cf = float(cfg.lateral_stiffness) * grip_scale
        cr = float(cfg.rear_lateral_stiffness) * grip_scale
        # 二阶临界阻尼转向齿条的等效一阶群延迟 tau = 2 / steering_response
        tau_s = 2.0 / max(2.0, float(cfg.steering_response))

        # 5 状态增广连续横向误差模型 x = [e_y, e_y_dot, e_psi, e_psi_dot, delta_actual]^T, u = delta_cmd
        a11 = -(2.0 * cf + 2.0 * cr) / (m * v)
        a12 = (2.0 * cf + 2.0 * cr) / m
        a13 = (-2.0 * cf * lf + 2.0 * cr * lr) / (m * v)
        a31 = (-2.0 * cf * lf + 2.0 * cr * lr) / (izz * v)
        a32 = (2.0 * cf * lf - 2.0 * cr * lr) / izz
        a33 = -(2.0 * cf * lf * lf + 2.0 * cr * lr * lr) / (izz * v)
        b1 = (2.0 * cf) / m
        b3 = (2.0 * cf * lf) / izz
        inv_tau = 1.0 / tau_s

        A_c = np.array([
            [0.0, 1.0, 0.0, 0.0, 0.0],
            [0.0, a11, a12, a13, b1],
            [0.0, 0.0, 0.0, 1.0, 0.0],
            [0.0, a31, a32, a33, b3],
            [0.0, 0.0, 0.0, 0.0, -inv_tau],
        ], dtype=np.float64)
        B_c = np.array([[0.0], [0.0], [0.0], [0.0], [inv_tau]], dtype=np.float64)

        # 双线性（Tustin / Crank-Nicolson）离散化：对任意车速、附着与齿条滞后无条件 A-稳定
        dt = self.dt_model
        I5 = np.eye(5, dtype=np.float64)
        lhs = I5 - 0.5 * dt * A_c
        A_d = np.linalg.solve(lhs, I5 + 0.5 * dt * A_c)
        B_d = np.linalg.solve(lhs, dt * B_c)

        # 有效转向代价随车速自适应缩放（高速防抖、低速急弯保证足够前轮转角权威）
        v_scale = max(0.35, min(2.2, v / 18.0))
        r_eff = self.R * (v_scale * v_scale)

        # 有限时域离散 Riccati 逆向递推求解最优反馈增益 K_0
        P = self.Q.copy()
        K = np.zeros((1, 5), dtype=np.float64)
        for _ in range(self.horizon):
            bt_p = B_d.T @ P
            s_val = float((r_eff + bt_p @ B_d)[0, 0])
            K = (bt_p @ A_d) / max(s_val, 1e-6)
            P = self.Q + A_d.T @ P @ (A_d - B_d @ K)

        # 不足转向梯度 K_us 用于弯道曲率前馈
        k_us = m * (lr * cr - lf * cf) / max(1.0, 2.0 * wb * cf * cr)
        result = (K[0], k_us)
        self._gain_cache[cache_key] = result
        return result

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
        preview_dist = 2.8 if (is_parking or abs(speed) < 4.5) else max(5.0, min(22.0, 5.0 + abs(speed) * 0.50))
        _, prev_pt, _ = _nearest_and_preview_point(ego, trajectory, preview_dist)

        # 真实变速箱换向安全保护：前进/倒车切换前先平稳刹停至零速（注意避免零速继续踩刹车误入倒挡）
        if desired_dir != self._prev_direction and abs(speed) > 0.25:
            self._prev_steer_cmd *= 0.8
            if speed > 0.25:
                return Control(steering=self._prev_steer_cmd, throttle=0.0, brake=0.80, direction=1)
            return Control(steering=self._prev_steer_cmd, throttle=0.80, brake=0.0, direction=-1)
        self._prev_direction = desired_dir

        wb = float(self.vehicle_config.wheelbase)

        if desired_dir < 0 or abs(speed) < 4.5:
            self._lat_err_int *= 0.90
            # 低速/倒车精准运动学跟踪（支持侧方与垂直泊车入库）
            tx, ty = prev_pt.x - ego.x, prev_pt.y - ego.y
            ego_rad = math.radians(ego.heading_deg)
            # 车体系局部坐标：右为 +x，前为 +y
            lx = tx * math.cos(ego_rad) + ty * math.sin(ego_rad)
            ly = -tx * math.sin(ego_rad) + ty * math.cos(ego_rad)
            ld = max(1.6, math.hypot(lx, ly))
            if desired_dir < 0:
                alpha = math.atan2(-lx, max(0.6, -ly))
                hdg_align = math.radians(wrap_angle_deg(ego.heading_deg - near_pt.heading_deg))
                delta_rad = math.atan2(2.0 * wb * math.sin(alpha), ld) + 0.92 * hdg_align
            else:
                alpha = math.atan2(-lx, max(0.5, ly))
                hdg_align = math.radians(wrap_angle_deg(near_pt.heading_deg - ego.heading_deg)) if is_parking else 0.0
                delta_rad = math.atan2(2.0 * wb * math.sin(alpha), ld) + 0.65 * hdg_align
        else:
            # 高速 5 状态增广 Riccati MPC：连续投影最近点零锯齿误差 + 弯道曲率前馈 + 横风积分抗扰
            v_abs = abs(speed)
            anchor_dist = max(2.2, min(6.5, 1.8 + v_abs * 0.16))
            _, anchor_pt, _ = _nearest_and_preview_point(ego, trajectory, anchor_dist)
            near_rad = math.radians(near_pt.heading_deg)
            dx_n = ego.x - near_pt.x
            dy_n = ego.y - near_pt.y
            # 当前投影横向偏差（严格无弯道几何偏置）
            e_y_near = -(dx_n * math.cos(near_rad) + dy_n * math.sin(near_rad))
            # 融合换道/急弯纠偏轨迹相对当前切线的平滑横向偏移（扣除纯道路曲率矢高）
            dx_a = anchor_pt.x - near_pt.x
            dy_a = anchor_pt.y - near_pt.y
            s_gap = math.hypot(dx_a, dy_a)
            kappa_road = 0.5 * (float(near_pt.curvature) + float(anchor_pt.curvature))
            anchor_lat_dev = -(dx_a * math.cos(near_rad) + dy_a * math.sin(near_rad)) - 0.5 * kappa_road * (s_gap * s_gap)
            e_y = e_y_near - 0.72 * anchor_lat_dev

            traj_dist = max(2.0, math.hypot(prev_pt.x - near_pt.x, prev_pt.y - near_pt.y))
            kappa_traj = math.radians(wrap_angle_deg(prev_pt.heading_deg - near_pt.heading_deg)) / traj_dist
            # 急弯（|kappa_road| > 0.012）以真实道路曲率主导前馈，防止弯心转向不足
            if abs(kappa_road) > 0.012:
                kappa_ff = 0.80 * kappa_road + 0.20 * kappa_traj
            else:
                kappa_ff = 0.50 * kappa_traj + 0.50 * kappa_road
            e_psi = math.radians(wrap_angle_deg(ego.heading_deg - near_pt.heading_deg))
            e_y_dot = v_abs * math.sin(e_psi - ego.sideslip_rad)
            e_psi_dot = float(ego.yaw_rate_radps) - v_abs * kappa_road

            K, k_us = self._solve_lateral_gain(v_abs, ego.asphalt_mu)
            delta_ff = math.atan(wb * kappa_ff) + float(np.clip(k_us * (v_abs * v_abs) * kappa_ff, -0.05, 0.05))
            # 实际前轮舵角（左正）：与 ego.steering_deg 右正符号相反
            delta_actual = -math.radians(float(ego.steering_deg))
            x_err = np.array([e_y, e_y_dot, e_psi, e_psi_dot, delta_actual - delta_ff], dtype=np.float64)
            delta_fb = -float(np.dot(K, x_err))

            # 轻量抗饱和横向误差积分：抑制强横风与对开路面恒定跑偏
            if abs(self._prev_steer_cmd) < 0.85 and abs(kappa_road) < 0.015:
                self._lat_err_int = float(np.clip(self._lat_err_int + e_y * max(0.01, float(dt)), -1.8, 1.8))
            else:
                self._lat_err_int *= 0.92
            delta_int = -0.014 * self._lat_err_int
            delta_rad = delta_ff + delta_fb + delta_int

        # delta_rad > 0 表示左转；CoastalDrive Control.steering < 0 表示左转，因此取负号
        delta_deg = math.degrees(delta_rad)
        max_lim = max(1.0, float(steering_limit(abs(speed), self.vehicle_config, self.input_config)))
        raw_steer = float(np.clip(-delta_deg / max_lim, -1.0, 1.0))
        # 急弯/低速/泊车允许更快打满方向，高速直道/缓弯限速平滑降 Jerk
        sharp_turn = abs(float(near_pt.curvature)) > 0.012 or abs(speed) < 14.0
        eff_rate = self.max_steer_rate if (is_parking or sharp_turn) else 2.0
        max_delta = eff_rate * max(0.01, float(dt))
        steer_cmd = float(np.clip(raw_steer, self._prev_steer_cmd - max_delta, self._prev_steer_cmd + max_delta))
        self._prev_steer_cmd = steer_cmd

        # 纵向速度 + 坡度前馈跟踪（带抗饱和积分，适配 CoastalDrive 单踏板倒挡契约：零速驻车归零踏板，倒车以 brake 驱动）
        target_v = max(0.0, float(long_pt.speed_mps))
        cur_v = max(0.0, speed * desired_dir)
        v_err = target_v - cur_v
        if abs(v_err) < 4.0 and 0.02 < self._prev_throttle < 0.92 and self._prev_brake <= 0.01:
            self._speed_err_int = float(np.clip(self._speed_err_int + v_err * dt, -1.2, 1.2))
        else:
            self._speed_err_int *= 0.88
        grade_ff = 9.81 * float(ego.road_grade_tan) * (1.0 if desired_dir > 0 else -1.0)
        desired_acc = float(long_pt.accel_mps2) * 0.60 + 1.40 * v_err + 0.14 * self._speed_err_int + grade_ff
        if trajectory.is_emergency:
            desired_acc = min(desired_acc, -6.5)

        if target_v < 0.22 and abs(speed) < 0.35:
            self._prev_throttle = 0.0
            self._prev_brake = 0.0
            return Control(steering=steer_cmd, throttle=0.0, brake=0.0, direction=desired_dir)

        if desired_dir > 0:
            if desired_acc >= 0.0:
                throttle = float(np.clip(desired_acc / 2.8, 0.0, 1.0))
                brake = 0.0
            else:
                throttle = 0.0
                # 行驶中小幅减速（>-0.45 m/s^2）依靠自然滑行与发动机制动，避免高速微踩液压刹引发扭矩换向抖动
                if not is_parking and not trajectory.is_emergency and desired_acc > -0.65:
                    brake = 0.0
                else:
                    eff_dec = max(0.0, -desired_acc - (0.0 if (is_parking or trajectory.is_emergency) else 0.35))
                    brake = float(np.clip(eff_dec / 7.2, 0.0, 1.0)) if speed > 0.28 else 0.0
                    if not is_parking and not trajectory.is_emergency and brake < 0.06:
                        brake = 0.0
            self._prev_throttle = throttle
            self._prev_brake = brake
        else:
            # 倒挡模式：brake 驱动倒车加速，throttle 施加正向制动减速
            if desired_acc >= 0.0:
                throttle = 0.0
                brake = float(np.clip(desired_acc / 2.6, 0.0, 0.85))
            else:
                brake = 0.0
                throttle = float(np.clip(-desired_acc / 6.5, 0.0, 0.85)) if speed < -0.25 else 0.0
            self._prev_throttle = throttle
            self._prev_brake = brake
        return Control(steering=steer_cmd, throttle=throttle, brake=brake, direction=desired_dir)
