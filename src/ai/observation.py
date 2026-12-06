"""统一 48 维只读物理观测提取器（训练环境与 UE5 实车运行共用同一实现）。

观测布局（float32, shape=(48,)）：
  [0..11]  自车运动学与电控状态（12 维）
  [12..23] 道路横向/航向/坡度与 5 点曲率前瞻（12 维）
  [24..47] 三车道前后 6 槽位邻车状态（每槽 4 维：距离、相对速度、车道偏移、刹车/信号）
"""

from __future__ import annotations

import math

import numpy as np

OBS_DIM = 48
LANE_CENTERS = (-4.5, 0.0, 4.5)
LOOKAHEAD_DISTANCES = (15.0, 35.0, 65.0, 100.0, 150.0)
CURVATURE_DISTANCES = (25.0, 70.0, 130.0)
ASPHALT_HALF_WIDTH = 6.75
FRONT_RANGE_M = 180.0
REAR_RANGE_M = 100.0


def _wrap_deg(angle_deg: float) -> float:
    return (angle_deg + 180.0) % 360.0 - 180.0


def _clip(value: float, limit: float = 5.0) -> float:
    if not math.isfinite(value):
        return 0.0
    if value > limit:
        return limit
    if value < -limit:
        return -limit
    return value


def _road_heading(road, s: float) -> float:
    """查询道路在弧长 s 处的航向（度）。"""
    curve = getattr(road, "curve", None)
    if curve is not None:
        return float(curve.heading_at(s))
    sample_lat = getattr(road, "sample_lateral", None)
    if sample_lat is not None:
        return float(sample_lat(s, 0.0).heading)
    return 0.0


def _road_grade_tan(road, s: float) -> float:
    """查询道路在弧长 s 处的前向坡度（tan 值）。"""
    curve = getattr(road, "curve", None)
    if curve is not None:
        grade_deg = float(curve.sample(s, 0.0).grade)
        return math.tan(math.radians(grade_deg))
    sample_lat = getattr(road, "sample_lateral", None)
    if sample_lat is not None:
        grade_deg = float(sample_lat(s, 0.0).grade)
        return math.tan(math.radians(grade_deg))
    return 0.0


def _fill_road_features(obs: np.ndarray, road, road_s: float, road_lateral: float, ego_heading_deg: float, road_grade: float) -> None:
    road_hdg = _road_heading(road, road_s)
    heading_err_rad = math.radians(_wrap_deg(ego_heading_deg - road_hdg))

    obs[12] = _clip(road_lateral / ASPHALT_HALF_WIDTH)
    obs[13] = _clip(heading_err_rad / 0.5)
    obs[14] = _clip(road_grade / 0.15)

    for idx, dist in enumerate(LOOKAHEAD_DISTANCES):
        ahead_hdg = _road_heading(road, road_s + dist)
        delta_rad = math.radians(_wrap_deg(ahead_hdg - road_hdg))
        obs[15 + idx] = _clip(delta_rad / 0.5)

    for idx, dist in enumerate(CURVATURE_DISTANCES):
        h_lo = _road_heading(road, road_s + dist - 10.0)
        h_hi = _road_heading(road, road_s + dist + 10.0)
        curvature = math.radians(_wrap_deg(h_hi - h_lo)) / 20.0
        obs[20 + idx] = _clip(curvature * 50.0)

    ahead_grade = _road_grade_tan(road, road_s + 50.0)
    obs[23] = _clip(ahead_grade / 0.15)


def _lane_index_from_lateral(lateral: float) -> int:
    if lateral < -2.25:
        return 0
    if lateral > 2.25:
        return 2
    return 1


def _init_neighbor_slots(obs: np.ndarray) -> None:
    obs[24:48] = 0.0
    for slot in range(6):
        obs[24 + slot * 4] = 1.0


def extract_observation_from_raw(raw, road) -> np.ndarray:
    """直接从 C++20 GameSnapshotStruct 提取 48 维观测，零 Python Snapshot 分配。"""
    obs = np.zeros(OBS_DIM, dtype=np.float32)

    ego_speed = float(raw.speed)
    ego_s = float(raw.road_s)
    ego_lat = float(raw.road_lateral)
    ego_hdg = float(raw.heading)

    obs[0] = _clip(ego_speed / 50.0)
    obs[1] = _clip(float(raw.acceleration) / 10.0)
    obs[2] = _clip(float(raw.lateral_acceleration) / 12.0)
    obs[3] = _clip(float(raw.yaw_rate) / 1.5)
    obs[4] = _clip(float(raw.sideslip) / 0.35)
    obs[5] = _clip(float(raw.steering), 1.0)
    obs[6] = _clip(float(raw.throttle), 1.0)
    obs[7] = _clip(float(raw.brake), 1.0)
    obs[8] = 1.0 if int(raw.on_asphalt) else 0.0
    obs[9] = 1.0 if int(raw.abs_active) else 0.0
    obs[10] = 1.0 if int(raw.tcs_active) else 0.0
    obs[11] = 1.0 if int(raw.esc_active) else 0.0

    # C++20 raw.road_grade 为角度制（度），转为坡度 tan 值与 Snapshot 路径逐位对齐
    raw_grade_tan = math.tan(math.radians(float(raw.road_grade)))
    _fill_road_features(obs, road, ego_s, ego_lat, ego_hdg, raw_grade_tan)
    _init_neighbor_slots(obs)

    best_front = [FRONT_RANGE_M + 1.0, FRONT_RANGE_M + 1.0, FRONT_RANGE_M + 1.0]
    best_rear = [REAR_RANGE_M + 1.0, REAR_RANGE_M + 1.0, REAR_RANGE_M + 1.0]

    count = min(int(raw.traffic_count), len(raw.traffic))
    for i in range(count):
        car = raw.traffic[i]
        if not int(car.active):
            continue
        other_lat = float(car.lateral)
        lane = _lane_index_from_lateral(other_lat)
        ds = float(car.s) - ego_s
        if getattr(road, "closed", False) and getattr(road, "length", 0.0) > 1.0:
            half_len = 0.5 * float(road.length)
            if ds > half_len:
                ds -= float(road.length)
            elif ds < -half_len:
                ds += float(road.length)
        rel_v = (float(car.speed) - ego_speed) / 40.0
        lat_off = (other_lat - LANE_CENTERS[lane]) / 4.5
        if 0.0 < ds <= FRONT_RANGE_M and ds < best_front[lane]:
            best_front[lane] = ds
            base = 24 + lane * 8
            obs[base + 0] = _clip(ds / FRONT_RANGE_M, 1.0)
            obs[base + 1] = _clip(rel_v)
            obs[base + 2] = _clip(lat_off)
            obs[base + 3] = 1.0 if int(car.braking) else 0.0
        elif -REAR_RANGE_M <= ds <= 0.0 and (-ds) < best_rear[lane]:
            gap = -ds
            best_rear[lane] = gap
            base = 24 + lane * 8 + 4
            obs[base + 0] = _clip(gap / REAR_RANGE_M, 1.0)
            obs[base + 1] = _clip(rel_v)
            obs[base + 2] = _clip(lat_off)
            sig = 1.0 if (int(car.signal) != 0 or int(car.hazards) != 0) else 0.0
            obs[base + 3] = sig

    return obs


def extract_observation_from_snapshot(snapshot, road) -> np.ndarray:
    """从标准 Snapshot 提取 48 维观测，供 UE5 宿主 AIController 使用。"""
    obs = np.zeros(OBS_DIM, dtype=np.float32)

    car = snapshot.player
    ego_speed = float(car.speed)
    ego_hdg = float(car.heading)

    loc = road.locate(car)
    ego_s = float(loc[0])
    ego_lat = float(loc[1])
    road_grade = _road_grade_tan(road, ego_s)

    yaw_rate = float(car.dynamics.yaw_rate) if car.dynamics is not None else 0.0
    sideslip = float(car.dynamics.sideslip) if car.dynamics is not None else 0.0
    abs_active = any(bool(b.abs_active) for b in (car.brake_states or ()))
    tcs_active = bool(car.traction_state.active) if car.traction_state is not None else False
    esc_active = bool(car.stability_state.active) if car.stability_state is not None else False

    obs[0] = _clip(ego_speed / 50.0)
    obs[1] = _clip(float(car.acceleration) / 10.0)
    obs[2] = _clip(float(car.lateral_acceleration) / 12.0)
    obs[3] = _clip(yaw_rate / 1.5)
    obs[4] = _clip(sideslip / 0.35)
    obs[5] = _clip(float(car.steering), 1.0)
    obs[6] = _clip(float(car.throttle), 1.0)
    obs[7] = _clip(float(car.brake), 1.0)
    obs[8] = 1.0 if car.surface == "asphalt" else 0.0
    obs[9] = 1.0 if abs_active else 0.0
    obs[10] = 1.0 if tcs_active else 0.0
    obs[11] = 1.0 if esc_active else 0.0

    _fill_road_features(obs, road, ego_s, ego_lat, ego_hdg, road_grade)
    _init_neighbor_slots(obs)

    best_front = [FRONT_RANGE_M + 1.0, FRONT_RANGE_M + 1.0, FRONT_RANGE_M + 1.0]
    best_rear = [REAR_RANGE_M + 1.0, REAR_RANGE_M + 1.0, REAR_RANGE_M + 1.0]

    for other in getattr(snapshot, "traffic", ()):
        if not getattr(other, "active", True):
            continue
        oloc = road.locate(other)
        other_s = float(oloc[0])
        other_lat = float(oloc[1])
        lane = _lane_index_from_lateral(other_lat)
        ds = other_s - ego_s
        if getattr(road, "closed", False) and getattr(road, "length", 0.0) > 1.0:
            half_len = 0.5 * float(road.length)
            if ds > half_len:
                ds -= float(road.length)
            elif ds < -half_len:
                ds += float(road.length)
        rel_v = (float(other.speed) - ego_speed) / 40.0
        lat_off = (other_lat - LANE_CENTERS[lane]) / 4.5
        if 0.0 < ds <= FRONT_RANGE_M and ds < best_front[lane]:
            best_front[lane] = ds
            base = 24 + lane * 8
            obs[base + 0] = _clip(ds / FRONT_RANGE_M, 1.0)
            obs[base + 1] = _clip(rel_v)
            obs[base + 2] = _clip(lat_off)
            obs[base + 3] = 1.0 if getattr(other, "braking", False) else 0.0
        elif -REAR_RANGE_M <= ds <= 0.0 and (-ds) < best_rear[lane]:
            gap = -ds
            best_rear[lane] = gap
            base = 24 + lane * 8 + 4
            obs[base + 0] = _clip(gap / REAR_RANGE_M, 1.0)
            obs[base + 1] = _clip(rel_v)
            obs[base + 2] = _clip(lat_off)
            sig = 1.0 if (getattr(other, "signal", 0) or getattr(other, "hazards", False)) else 0.0
            obs[base + 3] = sig

    return obs
