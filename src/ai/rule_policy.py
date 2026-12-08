"""基于 44 维自适应路宽观测 v2 的规则基线驾驶策略（自适应 2/3 车道 + IDM 跟车 + 曲率/附着限速 + 纯追踪转向）。

与强化学习策略读取完全相同的 44 维只读物理观测，输出完全相同的 2 维连续动作
(steer, accel_or_brake)，在海滨三车道、云岭双车道盘山与繁华都会立交全图通用。
"""

from __future__ import annotations

import math

import numpy as np

from ai.observation import FRONT_RANGE_M, lane_centers_for_width
from driver_assist import GAME_INPUT, steering_limit
from vehicle_config import CAR


class RuleBaselinePolicy:
    """确定性规则驾驶策略（20 Hz 调用，自适应双车道/三车道与干湿路面附着）。"""

    def __init__(
        self,
        *,
        cruise_speed_mps: float = 35.0,
        max_lateral_accel: float = 4.6,
        lane_change_cooldown_s: float = 1.6,
        vehicle_config=CAR,
        input_config=GAME_INPUT,
        allow_lane_changes: bool = True,
    ) -> None:
        self.cruise_speed_mps = float(cruise_speed_mps)
        self.max_lateral_accel = float(max_lateral_accel)
        self.lane_change_cooldown_s = float(lane_change_cooldown_s)
        self.vehicle_config = vehicle_config
        self.input_config = input_config
        self.allow_lane_changes = allow_lane_changes
        self.reset()

    def reset(self, *, lane_center: float | None = None) -> None:
        self._initial_lane_center = lane_center
        self._target_lat: float | None = None
        self._preview_lat = 0.0
        self._cooldown_s = 0.0

    def predict(self, obs: np.ndarray, dt: float = 0.05) -> tuple[np.ndarray, str]:
        """输入 44 维 v2 观测，返回 (action[2], 中文状态标签)。"""
        speed = max(0.0, float(obs[0]) * 50.0)
        half_w = max(2.8, float(obs[15]) * 7.0)
        road_lat = float(obs[12]) * half_w
        heading_err = float(obs[16]) * 0.5  # rad (ego - road)
        ahead_15 = float(obs[18]) * 0.5
        ahead_35 = float(obs[19]) * 0.5
        asphalt_mu = max(0.35, min(1.2, float(obs[27]) if float(obs[27]) > 0.1 else 1.0))

        lanes = lane_centers_for_width(half_w)
        safe_lat_lim = max(1.0, half_w - 1.35)

        # 1. 曲率 + 实时抓地系数限速（干/湿/暴雨自动匹配弯速）
        curv_near = float(obs[23]) / 50.0
        curv_mid = float(obs[24]) / 50.0
        curv_far = float(obs[25]) / 50.0
        max_curv = max(abs(curv_near), abs(curv_mid), abs(curv_far))
        grip_lat_budget = min(
            self.max_lateral_accel * min(1.0, asphalt_mu),
            0.78 * self.input_config.assisted_lateral_acceleration * min(1.0, asphalt_mu),
        )
        curve_speed = self.cruise_speed_mps * (0.82 if asphalt_mu < 0.60 else (0.92 if asphalt_mu < 0.85 else 1.0))
        if max_curv > 1e-4:
            curve_speed = min(curve_speed, math.sqrt(grip_lat_budget / max_curv))
        entry_curv = max(1e-4, abs(ahead_15) / 15.0)
        next_curv = max(1e-4, abs(ahead_35 - ahead_15) / 20.0)
        entry_speed = math.sqrt(grip_lat_budget / entry_curv)
        approach_speed = math.sqrt(grip_lat_budget / next_curv + 2.0 * 2.4 * 10.0)
        curve_speed = min(curve_speed, entry_speed, approach_speed)

        # 2. 读取自车中心 4 方位邻车雷达（正前 / 左前 / 右前 / 正后）
        front_gap = float(obs[28]) * FRONT_RANGE_M
        front_rel_v = float(obs[29]) * 40.0
        front_brake = float(obs[31]) > 0.5
        left_gap = float(obs[32]) * FRONT_RANGE_M
        right_gap = float(obs[36]) * FRONT_RANGE_M

        cur_lane_idx = min(range(len(lanes)), key=lambda i: abs(road_lat - lanes[i]))
        if self._target_lat is None:
            self._target_lat = self._initial_lane_center
            if self._target_lat is None:
                self._target_lat = lanes[cur_lane_idx] if self.allow_lane_changes else 0.0
            self._preview_lat = max(-safe_lat_lim, min(safe_lat_lim, road_lat))

        # 3. 寻缝变道决策（基于真实左右邻道余量与左右雷达净空）
        self._cooldown_s = max(0.0, self._cooldown_s - dt)
        front_speed = speed + front_rel_v
        blocked = front_gap < 70.0 and (front_speed < curve_speed - 2.5 or front_gap < 36.0)
        label = "AI巡航"
        settled = abs(road_lat - self._target_lat) < 0.9
        if (
            self.allow_lane_changes
            and settled
            and blocked
            and self._cooldown_s <= 0.0
            and speed > 8.0
            and abs(curv_near) < 0.009
        ):
            best_lat = self._target_lat
            best_gap = front_gap
            if cur_lane_idx > 0 and left_gap > max(32.0, front_gap + 14.0) and left_gap > best_gap:
                best_gap = left_gap
                best_lat = lanes[cur_lane_idx - 1]
            if cur_lane_idx + 1 < len(lanes) and right_gap > max(32.0, front_gap + 14.0) and right_gap > best_gap:
                best_gap = right_gap
                best_lat = lanes[cur_lane_idx + 1]
            if best_lat != self._target_lat:
                self._target_lat = best_lat
                self._cooldown_s = self.lane_change_cooldown_s
                label = "AI变道超车"

        # 4. 纵向 IDM 跟车 + 曲率限速控制
        v_target = max(10.0, curve_speed) if self.allow_lane_changes else max(9.0, curve_speed)
        if curve_speed < self.cruise_speed_mps - 3.5 and label == "AI巡航":
            label = "AI弯道减速"

        desired_acc = 2.8 * (1.0 - (speed / max(v_target, 1.0)) ** 4)
        if front_gap < FRONT_RANGE_M - 1.0:
            closing_v = -front_rel_v
            s_star = 10.0 + max(0.0, speed * 1.25 + (speed * closing_v) / (2.0 * math.sqrt(2.8 * 4.5)))
            idm_acc = 2.8 * (1.0 - (speed / max(v_target, 1.0)) ** 4 - (s_star / max(front_gap, 1.5)) ** 2)
            if front_brake and front_gap < 48.0:
                idm_acc -= 2.0
            desired_acc = min(desired_acc, idm_acc)
            if front_gap < 55.0 and label == "AI巡航":
                label = "AI跟车"

        if front_gap < 16.0 and front_rel_v < -1.0:
            desired_acc = min(desired_acc, -6.5)

        accel_cmd = min(1.0, desired_acc / 2.8) if desired_acc >= 0.0 else max(-1.0, desired_acc / 6.5)

        # 5. 横向 Pure-Pursuit + 期望横摆齿条滞后补偿
        max_lat_step = 1.9 * dt
        delta_lat = self._target_lat - self._preview_lat
        self._preview_lat += max(-max_lat_step, min(max_lat_step, delta_lat))
        target_lat = max(-safe_lat_lim, min(safe_lat_lim, self._preview_lat))
        lat_err = target_lat - road_lat
        yaw_rate = float(obs[3]) * 1.5

        lookahead = 5.0 + speed * 0.65
        if lookahead <= 15.0:
            ahead_hdg = ahead_15 * (lookahead / 15.0)
        elif lookahead <= 35.0:
            t = (lookahead - 15.0) / 20.0
            ahead_hdg = ahead_15 * (1.0 - t) + ahead_35 * t
        else:
            ahead_hdg = ahead_35 + (ahead_35 - ahead_15) * ((lookahead - 35.0) / 20.0)

        lateral_target = lat_err - 0.5 * ahead_hdg * lookahead
        distance_to_target = math.hypot(lookahead, lateral_target)
        error = -math.atan2(lateral_target, lookahead) - heading_err
        nominal_yaw_rate = 2.0 * speed * math.sin(error) / max(distance_to_target, 1.0)
        config = self.vehicle_config
        tracking_error = error + (2.0 / config.steering_response) * (nominal_yaw_rate - yaw_rate)
        angle_deg = math.degrees(
            math.atan2(2.0 * config.wheelbase * math.sin(tracking_error), max(distance_to_target, 1.0))
        )
        limit_deg = max(1.0, steering_limit(speed, config, self.input_config))
        steer = max(-1.0, min(1.0, -angle_deg / limit_deg))

        if abs(target_lat - road_lat) > 1.2 and label == "AI巡航":
            label = "AI变道超车"

        return np.array([steer, accel_cmd], dtype=np.float32), label
