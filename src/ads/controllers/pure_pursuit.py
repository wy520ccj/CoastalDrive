"""纯追踪轨迹跟踪控制器（Pure-Pursuit + 齿条滞后补偿），作为 MPC 的标准工程对照组。"""

from __future__ import annotations

import math

import numpy as np

from ads.controllers.mpc import _nearest_and_preview_point
from ads.types import EgoState, PlannedTrajectory
from ads.world_map import wrap_angle_deg
from driver_assist import GAME_INPUT, steering_limit
from vehicle_config import CAR
from vehicle_state import Control


class PurePursuitTracker:
    """几何纯追踪横向跟踪 + 比例纵向跟踪（用于与 LateralMPCController 同轨迹 A/B 对照）。"""

    name = "PurePursuit"

    def __init__(self, *, lookahead_gain: float = 0.50, min_lookahead_m: float = 4.2) -> None:
        self.lookahead_gain = float(lookahead_gain)
        self.min_lookahead_m = float(min_lookahead_m)
        self.vehicle_config = CAR
        self.input_config = GAME_INPUT
        self._prev_direction = 1
        self._prev_steer_cmd = 0.0

    def reset(self, vehicle_config) -> None:
        self.vehicle_config = vehicle_config
        self._prev_direction = 1
        self._prev_steer_cmd = 0.0

    def compute(self, ego: EgoState, trajectory: PlannedTrajectory, dt: float) -> Control:
        if not trajectory.points:
            return Control(steering=0.0, throttle=0.0, brake=0.8, direction=1)

        speed = float(ego.speed_mps)
        pts = trajectory.points
        near_pt, _, near_i = _nearest_and_preview_point(ego, trajectory, 1.4)
        desired_dir = int(near_pt.direction)
        is_parking = trajectory.planner_name == "HybridAStar" or desired_dir < 0
        long_pt = pts[min(len(pts) - 1, near_i + (2 if is_parking else 3))]
        lookahead = 2.8 if (is_parking or abs(speed) < 4.5) else max(self.min_lookahead_m, self.min_lookahead_m + abs(speed) * self.lookahead_gain)
        _, target_pt, _ = _nearest_and_preview_point(ego, trajectory, lookahead)
        if desired_dir != self._prev_direction and abs(speed) > 0.25:
            self._prev_steer_cmd *= 0.8
            if speed > 0.25:
                return Control(steering=self._prev_steer_cmd, throttle=0.0, brake=0.80, direction=1)
            return Control(steering=self._prev_steer_cmd, throttle=0.80, brake=0.0, direction=-1)
        self._prev_direction = desired_dir

        ego_rad = math.radians(ego.heading_deg)
        tx, ty = target_pt.x - ego.x, target_pt.y - ego.y
        lx = tx * math.cos(ego_rad) + ty * math.sin(ego_rad)
        ly = -tx * math.sin(ego_rad) + ty * math.cos(ego_rad)
        ld = max(1.8, math.hypot(lx, ly))
        wb = float(self.vehicle_config.wheelbase)

        if desired_dir < 0:
            alpha = math.atan2(-lx, max(0.6, -ly))
            hdg_align = math.radians(wrap_angle_deg(ego.heading_deg - near_pt.heading_deg))
            delta_rad = math.atan2(2.0 * wb * math.sin(alpha), ld) + 0.92 * hdg_align
        else:
            alpha = math.atan2(-lx, max(0.5, ly))
            nominal_yaw = 2.0 * abs(speed) * math.sin(alpha) / ld
            # 按车辆真实二阶转向齿条响应时间做精确滞后补偿（与 RuleBaselinePolicy 同源）
            rack_lead = min(0.32, 2.0 / max(4.0, float(self.vehicle_config.steering_response)))
            track_err = alpha + rack_lead * (nominal_yaw - float(ego.yaw_rate_radps))
            hdg_align = math.radians(wrap_angle_deg(near_pt.heading_deg - ego.heading_deg)) if is_parking else 0.0
            delta_rad = math.atan2(2.0 * wb * math.sin(track_err), ld) + 0.65 * hdg_align

        max_lim = max(1.0, float(steering_limit(abs(speed), self.vehicle_config, self.input_config)))
        raw_steer = float(np.clip(-math.degrees(delta_rad) / max_lim, -1.0, 1.0))
        eff_rate = 3.6 if is_parking else 2.6
        max_delta = eff_rate * max(0.01, float(dt))
        steer_cmd = float(np.clip(raw_steer, self._prev_steer_cmd - max_delta, self._prev_steer_cmd + max_delta))
        self._prev_steer_cmd = steer_cmd

        return self._longitudinal_control(ego, trajectory, long_pt, steer_cmd, desired_dir)

    @staticmethod
    def _longitudinal_control(ego, trajectory, long_pt, steer_cmd: float, desired_dir: int) -> Control:
        """同轨迹下各几何跟踪器复用速度前馈与制动规则。"""
        speed = float(ego.speed_mps)
        target_v = max(0.0, float(long_pt.speed_mps))
        cur_v = max(0.0, speed * desired_dir)
        v_err = target_v - cur_v
        if target_v < 0.22 and abs(speed) < 0.35:
            return Control(steering=steer_cmd, throttle=0.0, brake=0.0, direction=desired_dir)
        desired_acc = float(long_pt.accel_mps2) * 0.55 + 1.45 * v_err + 9.81 * float(ego.road_grade_tan) * (1.0 if desired_dir > 0 else -1.0)
        if trajectory.is_emergency:
            desired_acc = min(desired_acc, -6.5)
        if desired_dir > 0:
            if desired_acc >= 0.0:
                return Control(steering=steer_cmd, throttle=float(np.clip(desired_acc / 2.8, 0.0, 1.0)), brake=0.0, direction=1)
            brk = float(np.clip(-desired_acc / 7.5, 0.0, 1.0)) if speed > 0.28 else 0.0
            return Control(steering=steer_cmd, throttle=0.0, brake=brk, direction=1)
        if desired_acc >= 0.0:
            return Control(steering=steer_cmd, throttle=0.0, brake=float(np.clip(desired_acc / 2.6, 0.0, 0.85)), direction=-1)
        thr = float(np.clip(-desired_acc / 6.5, 0.0, 0.85)) if speed < -0.25 else 0.0
        return Control(steering=steer_cmd, throttle=thr, brake=0.0, direction=-1)
