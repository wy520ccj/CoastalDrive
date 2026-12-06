"""可插拔传感器与感知抽象层：理想真值、遮挡/噪声/延迟统计感知模型、72线 2D LiDAR 与 6x64x64 BEV 栅格。"""

from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass, replace

import numpy as np

from ads.types import EgoState, ObstacleObject, PerceptionFrame, WorldTruth
from ads.world_map import RoadSemantics

LIDAR_RAYS = 72
LIDAR_MAX_RANGE_M = 80.0
BEV_SIZE = 64
BEV_CHANNELS = 6
BEV_EXTENT_X = 24.0  # 左右各 24 m
BEV_BACK_Y = 16.0    # 后向 16 m
BEV_FRONT_Y = 48.0   # 前向 48 m（总计 64 m，每像素 1.0 m / 0.75 m）


@dataclass(frozen=True)
class SensorConfig:
    mode: str = "ideal"  # "ideal" | "realistic"
    max_range_m: float = 140.0
    pos_noise_std_m: float = 0.22
    vel_noise_std_mps: float = 0.35
    latency_steps: int = 2  # 20 Hz 下 2 步 = 100 ms 感知延迟
    dropout_prob: float = 0.03
    enable_occlusion: bool = True
    enable_lidar: bool = False
    enable_bev: bool = False
    prediction_horizon_s: float = 3.0
    prediction_dt_s: float = 0.5


def _predict_cv(ob: ObstacleObject, horizon_s: float, dt_s: float) -> tuple[tuple[float, float, float], ...]:
    if ob.is_static or ob.speed_mps < 0.2:
        steps = max(1, round(horizon_s / dt_s))
        return tuple((round(k * dt_s, 2), ob.x, ob.y) for k in range(1, steps + 1))
    steps = max(1, round(horizon_s / dt_s))
    return tuple(
        (round(k * dt_s, 2), ob.x + ob.vx * (k * dt_s), ob.y + ob.vy * (k * dt_s))
        for k in range(1, steps + 1)
    )


def _ego_local_xy(ego: EgoState, wx: float, wy: float) -> tuple[float, float]:
    """将世界坐标转换到自车车体系 (x_right, y_forward)。"""
    dx = wx - ego.x
    dy = wy - ego.y
    rad = math.radians(ego.heading_deg)
    c, s = math.cos(rad), math.sin(rad)
    # heading=0 时朝 +Y，右向为 +X
    lx = dx * c + dy * s
    ly = -dx * s + dy * c
    return lx, ly


def compute_2d_lidar(ego: EgoState, obstacles: tuple[ObstacleObject, ...], num_rays: int = LIDAR_RAYS) -> np.ndarray:
    """纯 NumPy 矢量化 72 线 2D 射线激光雷达（单步 < 0.15 ms）。"""
    angles = np.linspace(0.0, 2.0 * math.pi, num_rays, endpoint=False, dtype=np.float32)
    dx_ray = np.sin(angles)
    dy_ray = np.cos(angles)
    ranges = np.full(num_rays, LIDAR_MAX_RANGE_M, dtype=np.float32)

    for ob in obstacles:
        lx, ly = _ego_local_xy(ego, ob.x, ob.y)
        dist_sq = lx * lx + ly * ly
        r_bound = math.hypot(ob.half_width, ob.half_length)
        if dist_sq > (LIDAR_MAX_RANGE_M + r_bound) ** 2:
            continue
        # 射线-圆近似求交（快速且对车辆/锥桶保守安全）
        proj = lx * dx_ray + ly * dy_ray
        perp_sq = dist_sq - proj * proj
        hit_mask = (proj > 0.0) & (perp_sq <= r_bound * r_bound)
        if np.any(hit_mask):
            hit_d = proj[hit_mask] - np.sqrt(np.maximum(0.0, r_bound * r_bound - perp_sq[hit_mask]))
            hit_d = np.maximum(0.5, hit_d)
            ranges[hit_mask] = np.minimum(ranges[hit_mask], hit_d)
    return ranges


def compute_bev_grid(
    ego: EgoState,
    obstacles: tuple[ObstacleObject, ...],
    semantics: RoadSemantics,
) -> np.ndarray:
    """纯 NumPy 矢量化构建自车中心 6x64x64 多通道 BEV 栅格（供 CNN/BEV 强化学习与模仿学习）。

    通道定义：
      0: 可行驶沥青区域 (0/1)
      1: 车道中心线导引 (0/1)
      2: 静态障碍物占位 (0/1)
      3: 动态交通车占位 (0/1)
      4: 动态车局部横向速度 (归一化)
      5: 动态车局部纵向速度 (归一化)
    """
    grid = np.zeros((BEV_CHANNELS, BEV_SIZE, BEV_SIZE), dtype=np.float32)
    cell_x = (2.0 * BEV_EXTENT_X) / BEV_SIZE
    cell_y = (BEV_FRONT_Y + BEV_BACK_Y) / BEV_SIZE
    inv_cx = 1.0 / cell_x
    inv_cy = 1.0 / cell_y

    rad_ego = math.radians(ego.heading_deg)
    c_e, s_e = math.cos(rad_ego), math.sin(rad_ego)
    ex, ey = ego.x, ego.y

    # 通道 0 & 1：每个纵深断面仅查询一次道路中心线，再矢量化展开沥青宽度与车道中心
    t_frac = np.linspace(0.0, 1.0, 11, dtype=np.float64)
    lane_arr = np.asarray(semantics.lane_centers, dtype=np.float64)
    for ds in range(-14, 48, 2):
        s_q = ego.s + ds
        d_lo, d_hi = semantics.drivable_bounds_at(s_q)
        cx0, cy0, h_deg, _ = semantics.frenet_to_world(s_q, 0.0)
        h_rad = math.radians(h_deg)
        # 道路右向法向量 (cos(h), sin(h))
        rx, ry = math.cos(h_rad), math.sin(h_rad)

        d_vals = d_lo + (d_hi - d_lo) * t_frac
        dx = (cx0 + d_vals * rx) - ex
        dy = (cy0 + d_vals * ry) - ey
        lx = dx * c_e + dy * s_e
        ly = -dx * s_e + dy * c_e
        ix = ((lx + BEV_EXTENT_X) * inv_cx).astype(np.int32)
        iy = ((ly + BEV_BACK_Y) * inv_cy).astype(np.int32)
        valid = (ix >= 0) & (ix < BEV_SIZE) & (iy >= 0) & (iy < BEV_SIZE)
        if np.any(valid):
            grid[0, iy[valid], ix[valid]] = 1.0

        open_lanes = lane_arr[(lane_arr >= d_lo) & (lane_arr <= d_hi)]
        if open_lanes.size > 0:
            dx_l = (cx0 + open_lanes * rx) - ex
            dy_l = (cy0 + open_lanes * ry) - ey
            lx_l = dx_l * c_e + dy_l * s_e
            ly_l = -dx_l * s_e + dy_l * c_e
            ix_l = ((lx_l + BEV_EXTENT_X) * inv_cx).astype(np.int32)
            iy_l = ((ly_l + BEV_BACK_Y) * inv_cy).astype(np.int32)
            valid_l = (ix_l >= 0) & (ix_l < BEV_SIZE) & (iy_l >= 0) & (iy_l < BEV_SIZE)
            if np.any(valid_l):
                grid[1, iy_l[valid_l], ix_l[valid_l]] = 1.0

    # 通道 2-5：栅格化静态与动态障碍物
    for ob in obstacles:
        lx, ly = _ego_local_xy(ego, ob.x, ob.y)
        if abs(lx) > BEV_EXTENT_X + 3.0 or ly < -BEV_BACK_Y - 3.0 or ly > BEV_FRONT_Y + 3.0:
            continue
        rx_c = max(1, math.ceil(ob.half_width * inv_cx))
        ry_c = max(1, math.ceil(ob.half_length * inv_cy))
        cx = int((lx + BEV_EXTENT_X) * inv_cx)
        cy = int((ly + BEV_BACK_Y) * inv_cy)
        x0, x1 = max(0, cx - rx_c), min(BEV_SIZE, cx + rx_c + 1)
        y0, y1 = max(0, cy - ry_c), min(BEV_SIZE, cy + ry_c + 1)
        if x0 >= x1 or y0 >= y1:
            continue
        if ob.is_static:
            grid[2, y0:y1, x0:x1] = 1.0
        else:
            grid[3, y0:y1, x0:x1] = 1.0
            lvx = ob.vx * c_e + ob.vy * s_e
            lvy = -ob.vx * s_e + ob.vy * c_e
            grid[4, y0:y1, x0:x1] = float(np.clip(lvx / 30.0, -1.5, 1.5))
            grid[5, y0:y1, x0:x1] = float(np.clip((lvy - ego.speed_mps) / 40.0, -1.5, 1.5))
    return grid


class SensorModel:
    """将权威 WorldTruth 转换为感知帧 PerceptionFrame（支持理想真值与遮挡/噪声/延迟统计感知）。"""

    def __init__(self, config: SensorConfig | None = None, *, seed: int = 0) -> None:
        self.config = config or SensorConfig()
        self._base_seed = int(seed)
        self._rng = np.random.default_rng(self._base_seed)
        self._delay_queue: deque[PerceptionFrame] = deque()

    def reset(self, seed: int | None = None) -> None:
        if seed is not None:
            self._base_seed = int(seed)
        self._rng = np.random.default_rng(self._base_seed + 4242)
        self._delay_queue.clear()

    def _filter_occluded(
        self, ego: EgoState, obstacles: tuple[ObstacleObject, ...]
    ) -> tuple[list[ObstacleObject], list[int]]:
        """2D 方位角扇区射线遮挡：近处较宽车辆会遮蔽正后方视线内的远车。"""
        candidates: list[tuple[float, float, float, ObstacleObject]] = []
        for ob in obstacles:
            lx, ly = _ego_local_xy(ego, ob.x, ob.y)
            dist = math.hypot(lx, ly)
            if dist > self.config.max_range_m or dist < 0.2:
                continue
            ang = math.atan2(lx, ly)
            half_ang = math.atan2(max(0.4, ob.half_width * 0.9), max(1.0, dist))
            candidates.append((dist, ang, half_ang, ob))

        candidates.sort(key=lambda item: item[0])
        occluders: list[tuple[float, float, float]] = []
        visible: list[ObstacleObject] = []
        occluded_ids: list[int] = []
        for dist, ang, half_ang, ob in candidates:
            blocked = False
            if self.config.enable_occlusion:
                for occ_d, occ_a, occ_ha in occluders:
                    if dist <= occ_d + 1.5:
                        continue
                    diff = abs((ang - occ_a + math.pi) % (2.0 * math.pi) - math.pi)
                    if diff < occ_ha * 0.85:
                        blocked = True
                        break
            if blocked:
                occluded_ids.append(ob.obj_id)
                continue
            visible.append(ob)
            if ob.height >= 1.1:
                occluders.append((dist, ang, half_ang))
        return visible, occluded_ids

    def sense(self, truth: WorldTruth, semantics: RoadSemantics) -> PerceptionFrame:
        cfg = self.config
        ego = truth.ego
        visible_objs: list[ObstacleObject] = []
        occluded_ids: list[int] = []

        if cfg.mode == "ideal":
            for ob in truth.obstacles:
                lx, ly = _ego_local_xy(ego, ob.x, ob.y)
                if math.hypot(lx, ly) <= cfg.max_range_m:
                    visible_objs.append(
                        replace(ob, predicted_xy=_predict_cv(ob, cfg.prediction_horizon_s, cfg.prediction_dt_s))
                    )
            latency_steps = 0
        else:
            vis_raw, occluded_ids = self._filter_occluded(ego, truth.obstacles)
            for ob in vis_raw:
                if not ob.is_static and cfg.dropout_prob > 0.0 and self._rng.random() < cfg.dropout_prob:
                    occluded_ids.append(ob.obj_id)
                    continue
                lx, ly = _ego_local_xy(ego, ob.x, ob.y)
                dist_scale = max(0.35, min(2.0, math.hypot(lx, ly) / 50.0))
                nd = float(self._rng.normal(0.0, cfg.pos_noise_std_m * dist_scale))
                ns = float(self._rng.normal(0.0, cfg.pos_noise_std_m * dist_scale))
                nv = 0.0 if ob.is_static else float(self._rng.normal(0.0, cfg.vel_noise_std_mps * dist_scale))
                noisy_spd = max(0.0, ob.speed_mps + nv) if not ob.is_static else 0.0
                road_h_rad = math.radians(semantics.heading_at(ob.s))
                # 按道路局部切/法向投影位置噪声，保证弯道上 (x, y) 与 (s, d) 几何一致
                nx = nd * math.cos(road_h_rad) - ns * math.sin(road_h_rad)
                ny = nd * math.sin(road_h_rad) + ns * math.cos(road_h_rad)
                ob_rad = math.radians(ob.heading_deg)
                noisy_vx = 0.0 if ob.is_static else (-math.sin(ob_rad) * noisy_spd)
                noisy_vy = 0.0 if ob.is_static else (math.cos(ob_rad) * noisy_spd)
                noisy = replace(
                    ob,
                    x=ob.x + nx,
                    y=ob.y + ny,
                    s=ob.s + ns,
                    d=ob.d + nd,
                    vx=noisy_vx,
                    vy=noisy_vy,
                    speed_mps=noisy_spd,
                )
                noisy = replace(
                    noisy,
                    predicted_xy=_predict_cv(noisy, cfg.prediction_horizon_s, cfg.prediction_dt_s),
                )
                visible_objs.append(noisy)
            latency_steps = max(0, int(cfg.latency_steps))

        obs_tuple = tuple(visible_objs)
        if latency_steps <= 0:
            lidar = compute_2d_lidar(ego, obs_tuple) if cfg.enable_lidar else None
            bev = compute_bev_grid(ego, obs_tuple, semantics) if cfg.enable_bev else None
            return PerceptionFrame(
                timestamp_s=ego.time_s,
                latency_s=0.0,
                ego=ego,
                obstacles=obs_tuple,
                traffic_light=truth.traffic_light,
                speed_limit_mps=truth.speed_limit_mps,
                open_lanes=truth.open_lanes,
                curvatures=truth.curvatures,
                lookahead_headings_rad=truth.lookahead_headings_rad,
                lidar_ranges=lidar,
                bev_grid=bev,
                occluded_ids=tuple(occluded_ids),
            )

        # 仅将带延迟的障碍物与遮挡列表入队，避免重复栅格化 BEV/LiDAR
        queued_frame = PerceptionFrame(
            timestamp_s=ego.time_s,
            latency_s=latency_steps * 0.05,
            ego=ego,
            obstacles=obs_tuple,
            traffic_light=truth.traffic_light,
            speed_limit_mps=truth.speed_limit_mps,
            open_lanes=truth.open_lanes,
            curvatures=truth.curvatures,
            lookahead_headings_rad=truth.lookahead_headings_rad,
            lidar_ranges=None,
            bev_grid=None,
            occluded_ids=tuple(occluded_ids),
        )
        self._delay_queue.append(queued_frame)
        delayed = self._delay_queue[0] if len(self._delay_queue) <= latency_steps else self._delay_queue.popleft()
        # 自车高精定位与地图先验实时可用，外部障碍物列表带有真实感知延迟；在当前自车系生成 LiDAR/BEV
        eff_obs = delayed.obstacles
        lidar = compute_2d_lidar(ego, eff_obs) if cfg.enable_lidar else None
        bev = compute_bev_grid(ego, eff_obs, semantics) if cfg.enable_bev else None
        return PerceptionFrame(
            timestamp_s=ego.time_s,
            latency_s=latency_steps * 0.05,
            ego=ego,
            obstacles=eff_obs,
            traffic_light=truth.traffic_light,
            speed_limit_mps=truth.speed_limit_mps,
            open_lanes=truth.open_lanes,
            curvatures=truth.curvatures,
            lookahead_headings_rad=truth.lookahead_headings_rad,
            lidar_ranges=lidar,
            bev_grid=bev,
            occluded_ids=delayed.occluded_ids,
        )
