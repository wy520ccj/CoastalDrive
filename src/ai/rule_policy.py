"""基于统一 48 维观测的规则基线驾驶策略（IDM 跟车 + MOBIL 风格变道 + 曲率前瞻转向）。

与强化学习策略读取完全相同的 48 维只读物理观测，输出完全相同的 2 维连续动作
(steer, accel_or_brake)，确保公平基准对照并可用于 RL 行为克隆热启动。
"""

from __future__ import annotations

import math

import numpy as np

from ai.observation import (
    ASPHALT_HALF_WIDTH,
    FRONT_RANGE_M,
    LANE_CENTERS,
    REAR_RANGE_M,
)
from driver_assist import GAME_INPUT, steering_limit
from vehicle_config import CAR


class RuleBaselinePolicy:
    """确定性规则驾驶策略（20 Hz 调用）。"""

    def __init__(
        self,
        *,
        cruise_speed_mps: float = 35.0,
        max_lateral_accel: float = 5.0,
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

    def reset(self) -> None:
        self._target_lane: int | None = None
        self._preview_lat = 0.0
        self._cooldown_s = 0.0

    def predict(self, obs: np.ndarray, dt: float = 0.05) -> tuple[np.ndarray, str]:
        """输入 48 维观测，返回 (action[2], 中文状态标签)。"""
        speed = max(0.0, float(obs[0]) * 50.0)
        road_lat = float(obs[12]) * ASPHALT_HALF_WIDTH
        heading_err = float(obs[13]) * 0.5  # rad (ego - road)
        ahead_15 = float(obs[15]) * 0.5
        ahead_35 = float(obs[16]) * 0.5

        # 1. 前瞻曲率限速
        curv_near = float(obs[20]) / 50.0
        curv_mid = float(obs[21]) / 50.0
        curv_far = float(obs[22]) / 50.0
        max_curv = max(abs(curv_near), abs(curv_mid), abs(curv_far))
        curve_speed = self.cruise_speed_mps
        if max_curv > 1e-4:
            curve_speed = min(curve_speed, math.sqrt(self.max_lateral_accel / max_curv))
        if not self.allow_lane_changes:
            # 滨海 S 弯的两个弯心可能都落在高速的曲率测点之间。
            # 用近端航向增量补充限速，并给车辆转向包络预留跟踪余量。
            lateral_budget = min(self.max_lateral_accel, 0.7 * self.input_config.assisted_lateral_acceleration)
            entry_curvature = max(1e-4, abs(ahead_15) / 15.0)
            next_curvature = max(1e-4, abs(ahead_35 - ahead_15) / 20.0)
            entry_speed = math.sqrt(lateral_budget / entry_curvature)
            approach_speed = math.sqrt(lateral_budget / next_curvature + 2.0 * 2.5 * 10.0)
            curve_speed = min(curve_speed, entry_speed, approach_speed)

        # 2. 解析三车道前后车槽位
        front_gap = [0.0, 0.0, 0.0]
        front_rel_v = [0.0, 0.0, 0.0]
        front_brake = [False, False, False]
        rear_gap = [0.0, 0.0, 0.0]
        rear_rel_v = [0.0, 0.0, 0.0]
        for lane in range(3):
            base = 24 + lane * 8
            front_gap[lane] = float(obs[base + 0]) * FRONT_RANGE_M
            front_rel_v[lane] = float(obs[base + 1]) * 40.0
            front_brake[lane] = float(obs[base + 3]) > 0.5
            rear_gap[lane] = float(obs[base + 4]) * REAR_RANGE_M
            rear_rel_v[lane] = float(obs[base + 5]) * 40.0

        # 当前所在车道
        if road_lat < -2.25:
            cur_lane = 0
        elif road_lat > 2.25:
            cur_lane = 2
        else:
            cur_lane = 1
        if self._target_lane is None:
            self._target_lane = cur_lane if self.allow_lane_changes else 1
            self._preview_lat = max(-4.2, min(4.2, road_lat))

        # 3. MOBIL 风格变道决策
        self._cooldown_s = max(0.0, self._cooldown_s - dt)
        cur_gap = front_gap[self._target_lane]
        cur_other_v = speed + front_rel_v[self._target_lane]
        blocked = cur_gap < 75.0 and (cur_other_v < curve_speed - 2.5 or cur_gap < 38.0)

        label = "AI巡航"
        settled = abs(road_lat - LANE_CENTERS[self._target_lane]) < 0.85
        if self.allow_lane_changes and settled and blocked and self._cooldown_s <= 0.0 and speed > 8.0 and abs(curv_near) < 0.008:
            best_lane = self._target_lane
            best_score = cur_gap
            for cand in (cur_lane - 1, cur_lane + 1):
                if cand < 0 or cand > 2 or cand == self._target_lane:
                    continue
                fg = front_gap[cand]
                rg = rear_gap[cand]
                rv = rear_rel_v[cand]
                safe_front = fg > max(26.0, cur_gap + 16.0)
                safe_rear = rg > max(16.0, 12.0 + max(0.0, rv) * 2.2)
                if safe_front and safe_rear and fg > best_score:
                    best_score = fg
                    best_lane = cand
            if best_lane != self._target_lane:
                self._target_lane = best_lane
                self._cooldown_s = self.lane_change_cooldown_s
                label = "AI变道超车"

        # 4. 纵向 IDM 跟车 + 曲率限速控制
        active_lane = self._target_lane
        eff_gap = front_gap[active_lane]
        eff_rel_v = front_rel_v[active_lane]
        if active_lane != cur_lane and front_gap[cur_lane] < 24.0:
            # 变道初期防擦碰当前车道前车
            eff_gap = min(eff_gap, front_gap[cur_lane])
            eff_rel_v = min(eff_rel_v, front_rel_v[cur_lane])

        v_target = max(12.0, curve_speed) if self.allow_lane_changes else curve_speed
        if curve_speed < self.cruise_speed_mps - 3.0 and label == "AI巡航":
            label = "AI弯道减速"

        desired_acc = 2.6 * (1.0 - (speed / max(v_target, 1.0)) ** 4)
        if eff_gap < FRONT_RANGE_M - 1.0:
            closing_v = -eff_rel_v  # >0 表示正在逼近前车
            s_star = 10.0 + max(0.0, speed * 1.25 + (speed * closing_v) / (2.0 * math.sqrt(2.6 * 4.5)))
            idm_acc = 2.6 * (1.0 - (speed / max(v_target, 1.0)) ** 4 - (s_star / max(eff_gap, 1.5)) ** 2)
            if front_brake[active_lane] and eff_gap < 45.0:
                idm_acc -= 1.8
            desired_acc = min(desired_acc, idm_acc)
            if eff_gap < 55.0 and label == "AI巡航":
                label = "AI跟车"

        # 紧急制动兜底
        if eff_gap < 15.0 and eff_rel_v < -1.0:
            desired_acc = min(desired_acc, -6.0)

        if desired_acc >= 0.0:
            accel_cmd = min(1.0, desired_acc / 2.8)
        else:
            accel_cmd = max(-1.0, desired_acc / 6.5)

        # 5. 横向 Pure-Pursuit + 期望横摆齿条滞后补偿（与 traffic.py 同源，仅读取 48 维观测）
        # 变道目标横向位置按 1.9 m/s 平滑过渡，防止阶跃 4.5 m 引起外侧车道超调碰护栏
        target_lat_raw = LANE_CENTERS[self._target_lane]
        max_lat_step = 1.9 * dt
        delta_lat = target_lat_raw - self._preview_lat
        self._preview_lat += max(-max_lat_step, min(max_lat_step, delta_lat))
        target_lat = max(-4.2, min(4.2, self._preview_lat))
        lat_err = target_lat - road_lat
        yaw_rate = float(obs[3]) * 1.5  # rad/s, CCW 正

        lookahead = 5.0 + speed * 0.65
        if lookahead <= 15.0:
            ahead_hdg = ahead_15 * (lookahead / 15.0)
        elif lookahead <= 35.0:
            t = (lookahead - 15.0) / 20.0
            ahead_hdg = ahead_15 * (1.0 - t) + ahead_35 * t
        else:
            ahead_hdg = ahead_35 + (ahead_35 - ahead_15) * ((lookahead - 35.0) / 20.0)

        # 弯道前瞻点在当前道路切向系下的右侧偏移（ahead_hdg < 0 表示弯向右）
        lateral_target = lat_err - 0.5 * ahead_hdg * lookahead
        distance_to_target = math.hypot(lookahead, lateral_target)
        # error: 车头朝向到前瞻目标的 CCW 夹角（rad）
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
