"""Stanley 前轴跟踪与纵向速度控制。"""

import math
from dataclasses import replace

import numpy as np

from ads.controllers.mpc import _nearest_and_preview_point
from ads.controllers.pure_pursuit import PurePursuitTracker
from ads.types import EgoState, PlannedTrajectory
from ads.world_map import wrap_angle_deg
from driver_assist import steering_limit
from vehicle_state import Control


class StanleyTracker(PurePursuitTracker):
    """和纯追踪共用纵向控制，横向采用前轴横向误差和航向误差。"""

    name = "Stanley"

    def __init__(self, *, gain: float = 1.25, soft_speed_mps: float = 3.0) -> None:
        super().__init__()
        self.gain = gain
        self.soft_speed_mps = soft_speed_mps

    def compute(self, ego: EgoState, trajectory: PlannedTrajectory, dt: float) -> Control:
        if not trajectory.points:
            return Control(brake=0.8)
        near, _, near_i = _nearest_and_preview_point(ego, trajectory, 0.0)
        if near.direction < 0 or self._prev_direction < 0:
            return super().compute(ego, trajectory, dt)
        config = self.vehicle_config
        wb = float(config.wheelbase)
        heading = math.radians(ego.heading_deg)
        front = replace(ego, x=ego.x - wb * math.sin(heading), y=ego.y + wb * math.cos(heading))
        point, _, _ = _nearest_and_preview_point(front, trajectory, 0.0)
        tangent = math.radians(point.heading_deg)
        error_right = (front.x - point.x) * math.cos(tangent) + (front.y - point.y) * math.sin(tangent)
        speed = abs(ego.speed_mps)
        heading_error = math.radians(wrap_angle_deg(point.heading_deg - ego.heading_deg))
        rack_lag = min(0.32, 2.0 / max(4.0, config.steering_response))
        delta = heading_error + math.atan2(self.gain * error_right, speed + self.soft_speed_mps)
        delta += rack_lag * (speed * point.curvature - ego.yaw_rate_radps)
        limit = max(1.0, steering_limit(speed, config, self.input_config))
        raw = float(np.clip(-math.degrees(delta) / limit, -1.0, 1.0))
        max_change = 2.6 * max(0.0, dt)
        previous = self._prev_steer_cmd
        self._prev_steer_cmd = float(np.clip(raw, previous - max_change, previous + max_change))
        points = trajectory.points
        long_pt = points[min(len(points) - 1, near_i + 3)]
        return self._longitudinal_control(ego, trajectory, long_pt, self._prev_steer_cmd, 1)
