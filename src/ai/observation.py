"""统一 44 维自适应路宽物理观测提取器 v2（训练环境、同世界竞速与 UE5 实车运行共用同一布局）。

观测布局（float32, shape=(44,)）：
  [0..11]  自车运动学与电控状态（12 维）
  [12..27] 真实路宽归一化横向/左右边缘余量/路宽/航向/坡度/5 点航向前瞻/3 点曲率/实时路面附着系数（16 维）
  [28..43] 自车中心 4 方位邻车雷达（正前、左前/左并排、右前/右并排、正后；每槽 4 维：距离、相对速度、相对横向偏移、制动/警示）
"""

from __future__ import annotations

import math

import numpy as np

OBS_VERSION = 2
OBS_DIM = 44
LOOKAHEAD_DISTANCES = (15.0, 35.0, 65.0, 100.0, 150.0)
CURVATURE_DISTANCES = (25.0, 70.0, 130.0)
DEFAULT_ASPHALT_HALF_WIDTH = 6.75
FRONT_RANGE_M = 180.0
REAR_RANGE_M = 100.0


def lane_centers_for_width(asphalt_half_width: float) -> tuple[float, ...]:
    """根据真实沥青半宽自动返回三车道或双车道中心线（对齐 C++20 TrafficSystem::setup_lanes）。"""
    if float(asphalt_half_width) >= 5.5:
        return (-4.5, 0.0, 4.5)
    return (-2.15, 2.15)


def road_asphalt_half_width(road, s: float = 0.0) -> float:
    """查询道路在弧长 s 处的真实沥青半宽（米），与 C++20 GameRoad::sample_at 逐位一致。"""
    curve = getattr(road, "curve", None)
    if curve is not None:
        sample_full = getattr(curve, "sample_full", None)
        if sample_full is not None:
            pt = sample_full(float(s))
            lw = float(getattr(pt, "asphalt_half_width", 0.0))
            if lw > 0.5:
                return lw
        ahw = float(getattr(curve, "asphalt_half_width", 0.0))
        if ahw > 0.5:
            return ahw
    sample_full = getattr(road, "sample_full", None)
    if sample_full is not None:
        pt = sample_full(float(s))
        lw = float(getattr(pt, "asphalt_half_width", 0.0))
        if lw > 0.5:
            return lw
    ahw = float(getattr(road, "asphalt_half_width", 0.0))
    if ahw > 0.5:
        return ahw
    rw = float(getattr(road, "road_width", 0.0))
    if rw > 1.0:
        return 0.5 * rw
    return DEFAULT_ASPHALT_HALF_WIDTH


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


def _fill_road_features(
    obs: np.ndarray,
    road,
    road_s: float,
    road_lateral: float,
    ego_heading_deg: float,
    road_grade_tan: float,
    asphalt_mu: float,
) -> None:
    half_w = road_asphalt_half_width(road, road_s)
    road_hdg = _road_heading(road, road_s)
    heading_err_rad = math.radians(_wrap_deg(ego_heading_deg - road_hdg))

    obs[12] = _clip(road_lateral / half_w)
    obs[13] = _clip((road_lateral + half_w) / 10.0)
    obs[14] = _clip((half_w - road_lateral) / 10.0)
    obs[15] = _clip(half_w / 7.0, 2.0)
    obs[16] = _clip(heading_err_rad / 0.5)
    obs[17] = _clip(road_grade_tan / 0.15)

    for idx, dist in enumerate(LOOKAHEAD_DISTANCES):
        ahead_hdg = _road_heading(road, road_s + dist)
        delta_rad = math.radians(_wrap_deg(ahead_hdg - road_hdg))
        obs[18 + idx] = _clip(delta_rad / 0.5)

    for idx, dist in enumerate(CURVATURE_DISTANCES):
        h_lo = _road_heading(road, road_s + dist - 10.0)
        h_hi = _road_heading(road, road_s + dist + 10.0)
        curvature = math.radians(_wrap_deg(h_hi - h_lo)) / 20.0
        obs[23 + idx] = _clip(curvature * 50.0)

    ahead_grade = _road_grade_tan(road, road_s + 50.0)
    obs[26] = _clip(ahead_grade / 0.15)
    obs[27] = _clip(float(asphalt_mu), 2.0)


def _init_neighbor_slots(obs: np.ndarray) -> None:
    obs[28:44] = 0.0
    for slot in range(4):
        obs[28 + slot * 4] = 1.0


def _accumulate_neighbor(
    obs: np.ndarray,
    best_dist: list[float],
    *,
    ego_s: float,
    ego_lat: float,
    ego_speed: float,
    other_s: float,
    other_lat: float,
    other_speed: float,
    flag: bool,
    is_closed: bool,
    road_len: float,
) -> None:
    ds = other_s - ego_s
    if is_closed and road_len > 1.0:
        half_len = 0.5 * road_len
        if ds > half_len:
            ds -= road_len
        elif ds < -half_len:
            ds += road_len
    d_lat = other_lat - ego_lat
    rel_v = (other_speed - ego_speed) / 40.0
    flag_val = 1.0 if flag else 0.0
    if 0.0 < ds <= FRONT_RANGE_M and abs(d_lat) < 2.2:
        if ds < best_dist[0]:
            best_dist[0] = ds
            obs[28] = _clip(ds / FRONT_RANGE_M, 1.0)
            obs[29] = _clip(rel_v)
            obs[30] = _clip(d_lat / 6.0)
            obs[31] = flag_val
    elif -6.0 < ds <= FRONT_RANGE_M and -6.5 <= d_lat <= -2.2:
        metric = max(0.0, ds)
        if metric < best_dist[1]:
            best_dist[1] = metric
            obs[32] = _clip(metric / FRONT_RANGE_M, 1.0)
            obs[33] = _clip(rel_v)
            obs[34] = _clip(d_lat / 6.0)
            obs[35] = flag_val
    elif -6.0 < ds <= FRONT_RANGE_M and 2.2 <= d_lat <= 6.5:
        metric = max(0.0, ds)
        if metric < best_dist[2]:
            best_dist[2] = metric
            obs[36] = _clip(metric / FRONT_RANGE_M, 1.0)
            obs[37] = _clip(rel_v)
            obs[38] = _clip(d_lat / 6.0)
            obs[39] = flag_val
    elif -REAR_RANGE_M <= ds <= 0.0 and abs(d_lat) < 2.5:
        gap = -ds
        if gap < best_dist[3]:
            best_dist[3] = gap
            obs[40] = _clip(gap / REAR_RANGE_M, 1.0)
            obs[41] = _clip(rel_v)
            obs[42] = _clip(d_lat / 6.0)
            obs[43] = flag_val


def extract_observation_from_raw(raw, road, *, asphalt_mu: float = 1.0, extra_neighbors=()) -> np.ndarray:
    """直接从 C++20 GameSnapshotStruct 提取 44 维 v2 观测，与 C++20 原生实现逐位一致。"""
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

    raw_grade_tan = math.tan(math.radians(float(raw.road_grade)))
    _fill_road_features(obs, road, ego_s, ego_lat, ego_hdg, raw_grade_tan, asphalt_mu)
    _init_neighbor_slots(obs)

    best_dist = [FRONT_RANGE_M + 1.0, FRONT_RANGE_M + 1.0, FRONT_RANGE_M + 1.0, REAR_RANGE_M + 1.0]
    is_closed = bool(getattr(road, "closed", False))
    road_len = float(getattr(road, "length", 0.0))

    count = min(int(raw.traffic_count), len(raw.traffic))
    for i in range(count):
        car = raw.traffic[i]
        if not int(car.active):
            continue
        flag = bool(int(car.braking) or int(car.hazards))
        _accumulate_neighbor(
            obs, best_dist,
            ego_s=ego_s, ego_lat=ego_lat, ego_speed=ego_speed,
            other_s=float(car.s), other_lat=float(car.lateral), other_speed=float(car.speed),
            flag=flag, is_closed=is_closed, road_len=road_len,
        )
    for other_s, other_lat, other_speed, flag in extra_neighbors:
        _accumulate_neighbor(
            obs, best_dist,
            ego_s=ego_s, ego_lat=ego_lat, ego_speed=ego_speed,
            other_s=float(other_s), other_lat=float(other_lat), other_speed=float(other_speed),
            flag=bool(flag), is_closed=is_closed, road_len=road_len,
        )
    return obs


def extract_sim_observation_44d(sim, *, extra_neighbors=()) -> np.ndarray:
    """统一 44 维观测入口：强制读取含局部表面区的有效附着系数，保证训练/评测/实驾逐维一致。"""
    mu = float(sim.effective_asphalt_mu())
    return extract_observation_from_raw(sim._raw, sim.road, asphalt_mu=mu, extra_neighbors=extra_neighbors)


def extract_observation_from_snapshot(snapshot, road, *, asphalt_mu: float = 1.0) -> np.ndarray:
    """从标准 Snapshot 提取 44 维 v2 观测，供 UE5 宿主 AIController 兜底使用。"""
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

    _fill_road_features(obs, road, ego_s, ego_lat, ego_hdg, road_grade, asphalt_mu)
    _init_neighbor_slots(obs)

    best_dist = [FRONT_RANGE_M + 1.0, FRONT_RANGE_M + 1.0, FRONT_RANGE_M + 1.0, REAR_RANGE_M + 1.0]
    is_closed = bool(getattr(road, "closed", False))
    road_len = float(getattr(road, "length", 0.0))

    for other in getattr(snapshot, "traffic", ()):
        if not getattr(other, "active", True):
            continue
        oloc = road.locate(other)
        flag = bool(getattr(other, "braking", False) or getattr(other, "hazards", False))
        _accumulate_neighbor(
            obs, best_dist,
            ego_s=ego_s, ego_lat=ego_lat, ego_speed=ego_speed,
            other_s=float(oloc[0]), other_lat=float(oloc[1]), other_speed=float(other.speed),
            flag=flag, is_closed=is_closed, road_len=road_len,
        )
    return obs
