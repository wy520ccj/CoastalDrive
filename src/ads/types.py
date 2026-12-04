"""CoastalDrive 智能驾驶仿真平台核心数据结构（平直 dataclass，零隐式状态）。"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

from vehicle_state import Control


@dataclass(frozen=True)
class EgoState:
    time_s: float
    x: float
    y: float
    z: float
    heading_deg: float
    pitch_deg: float
    roll_deg: float
    s: float
    d: float
    heading_err_rad: float
    speed_mps: float
    accel_mps2: float
    lat_accel_mps2: float
    yaw_rate_radps: float
    sideslip_rad: float
    steering_deg: float
    throttle: float
    brake: float
    gear: int
    on_asphalt: bool
    abs_active: bool
    tcs_active: bool
    esc_active: bool
    collisions: int
    asphalt_mu: float
    road_grade_tan: float
    solver_fail_count: int = 0
    solver_emergency_count: int = 0


@dataclass(frozen=True)
class ObstacleObject:
    obj_id: int
    kind: str  # "vehicle" | "cone" | "barrier" | "parked_car" | "workzone_block"
    x: float
    y: float
    s: float
    d: float
    vx: float
    vy: float
    speed_mps: float
    heading_deg: float
    half_width: float
    half_length: float
    height: float = 1.45
    braking: bool = False
    signal: int = 0
    hazards: bool = False
    is_static: bool = False
    occluded: bool = False
    predicted_xy: tuple[tuple[float, float, float], ...] = ()  # (t_rel_s, x, y)


@dataclass(frozen=True)
class TrafficLightState:
    s_stop_line: float
    phase: str  # "green" | "yellow" | "red"
    time_remaining_s: float


@dataclass(frozen=True)
class SurfaceZoneSpec:
    s_start: float
    s_end: float
    lat_min: float
    lat_max: float
    mu: float = 1.0
    kind: str = "grip_patch"  # "grip_patch" | "closed_lane" | "speed_limit"
    value: float = 0.0

    def kind_code(self) -> int:
        return {"grip_patch": 0, "closed_lane": 1, "speed_limit": 2}.get(self.kind, 0)


@dataclass(frozen=True)
class GoalSpec:
    kind: str = "distance"  # "distance" | "stop_box" | "parking_slot" | "circuit_lap"
    target_s: float = 600.0
    target_d: float = 0.0
    target_heading_deg: float = 0.0
    pos_tol_m: float = 2.0
    lat_tol_m: float = 0.45
    heading_tol_deg: float = 7.0
    max_speed_mps: float = 0.35


@dataclass(frozen=True)
class WorldTruth:
    ego: EgoState
    obstacles: tuple[ObstacleObject, ...]
    traffic_light: TrafficLightState | None
    speed_limit_mps: float
    open_lanes: tuple[int, ...]
    curvatures: tuple[float, ...]  # 前方多点曲率 (1/m)
    lookahead_headings_rad: tuple[float, ...]


@dataclass(frozen=True)
class PerceptionFrame:
    timestamp_s: float
    latency_s: float
    ego: EgoState
    obstacles: tuple[ObstacleObject, ...]
    traffic_light: TrafficLightState | None
    speed_limit_mps: float
    open_lanes: tuple[int, ...]
    curvatures: tuple[float, ...]
    lookahead_headings_rad: tuple[float, ...]
    lidar_ranges: np.ndarray | None = None  # shape (72,), meters
    bev_grid: np.ndarray | None = None      # shape (6, 64, 64), float32
    occluded_ids: tuple[int, ...] = ()


@dataclass(frozen=True)
class TrajectoryPoint:
    t_rel_s: float
    x: float
    y: float
    s: float
    d: float
    speed_mps: float
    accel_mps2: float
    heading_deg: float
    curvature: float
    direction: int = 1  # +1 前进, -1 倒车


@dataclass(frozen=True)
class PlannedTrajectory:
    points: tuple[TrajectoryPoint, ...]
    planner_name: str = ""
    cost: float = 0.0
    behavior_label: str = "巡航"
    is_emergency: bool = False


@dataclass
class AgentOutput:
    control: Control
    trajectory: PlannedTrajectory | None = None
    debug: dict = field(default_factory=dict)
