"""智驾高精地图语义层：封装 GameRoad 并提供 Frenet 坐标、车道拓扑、封道区、限速与实线规则查询。"""

from __future__ import annotations

import math

from ads.types import SurfaceZoneSpec


def wrap_angle_deg(angle_deg: float) -> float:
    return (angle_deg + 180.0) % 360.0 - 180.0


class RoadSemantics:
    """将底层解析道路包装为结构化智驾路网语义接口。"""

    def __init__(
        self,
        road,
        *,
        lane_centers: tuple[float, ...] = (-4.5, 0.0, 4.5),
        asphalt_half_width: float = 6.75,
        default_speed_limit_mps: float = 33.33,
        surface_zones: tuple[SurfaceZoneSpec, ...] = (),
        solid_line_s_ranges: tuple[tuple[float, float], ...] = (),
    ) -> None:
        self.road = road
        self.lane_centers = tuple(float(c) for c in lane_centers)
        self.asphalt_half_width = float(asphalt_half_width)
        self.default_speed_limit_mps = float(default_speed_limit_mps)
        self.surface_zones = tuple(surface_zones)
        self.solid_line_s_ranges = tuple(solid_line_s_ranges)
        self.is_closed = bool(getattr(road, "closed", False))
        self.length = float(getattr(road, "length", 0.0))

    def sample(self, s: float, d: float = 0.0):
        sample_lat = getattr(self.road, "sample_lateral", None)
        if sample_lat is not None:
            return sample_lat(s, d)
        return self.road.curve.sample(s, d)

    def frenet_to_world(self, s: float, d: float) -> tuple[float, float, float, float]:
        """将道路 Frenet 坐标 (s, d) 转换为世界坐标 (x, y, heading_deg, grade_deg)。"""
        pt = self.sample(s, d)
        return float(pt.x), float(pt.y), float(pt.heading), float(pt.grade)

    def world_to_frenet(self, x: float, y: float) -> tuple[float, float]:
        """将世界坐标 (x, y) 投影至道路 Frenet (s, d)。"""
        proj = getattr(self.road, "project", None)
        if proj is not None:
            s, d = proj((x, y))
            return float(s), float(d)
        s, d = self.road.curve.project((x, y))
        return float(s), float(d)

    def heading_at(self, s: float) -> float:
        curve = getattr(self.road, "curve", None)
        if curve is not None:
            return float(curve.heading_at(s))
        return float(self.sample(s, 0.0).heading)

    def curvature_at(self, s: float, step_m: float = 8.0) -> float:
        h_lo = self.heading_at(s - step_m)
        h_hi = self.heading_at(s + step_m)
        return math.radians(wrap_angle_deg(h_hi - h_lo)) / (2.0 * step_m)

    def grade_tan_at(self, s: float) -> float:
        grade_deg = float(self.sample(s, 0.0).grade)
        return math.tan(math.radians(grade_deg))

    def delta_s(self, cur_s: float, prev_s: float) -> float:
        if self.is_closed and self.length > 1.0:
            return float(self.road.delta(cur_s, prev_s))
        return float(cur_s - prev_s)

    def nearest_lane_index(self, d: float) -> int:
        best_i = 0
        best_dist = math.inf
        for i, center in enumerate(self.lane_centers):
            dist = abs(d - center)
            if dist < best_dist:
                best_dist = dist
                best_i = i
        return best_i

    def is_lane_open(self, s: float, lane_idx: int, lookahead_m: float = 0.0) -> bool:
        if lane_idx < 0 or lane_idx >= len(self.lane_centers):
            return False
        center = self.lane_centers[lane_idx]
        s_lo = s
        s_hi = s + max(0.0, lookahead_m)
        for z in self.surface_zones:
            if z.kind == "closed_lane" and z.lat_min <= center <= z.lat_max and z.s_end >= s_lo and z.s_start <= s_hi:
                return False
        return True

    def open_lanes_at(self, s: float, lookahead_m: float = 45.0) -> tuple[int, ...]:
        lanes = tuple(i for i in range(len(self.lane_centers)) if self.is_lane_open(s, i, lookahead_m=lookahead_m))
        return lanes if lanes else (self.nearest_lane_index(0.0),)

    def speed_limit_at(self, s: float) -> float:
        limit = self.default_speed_limit_mps
        for z in self.surface_zones:
            if z.kind == "speed_limit" and z.s_start <= s <= z.s_end and z.value > 1.0:
                limit = min(limit, float(z.value))
        return limit

    def drivable_bounds_at(self, s: float) -> tuple[float, float]:
        """返回弧长 s 处允许通行的横向范围 [d_min, d_max]（自动扣除施工封闭车道）。"""
        d_min = -self.asphalt_half_width
        d_max = self.asphalt_half_width
        for z in self.surface_zones:
            if z.kind == "closed_lane" and z.s_start <= s <= z.s_end:
                if z.lat_min <= d_min + 0.5:
                    d_min = max(d_min, z.lat_max)
                elif z.lat_max >= d_max - 0.5:
                    d_max = min(d_max, z.lat_min)
        if d_min >= d_max - 1.5:
            return -self.asphalt_half_width, self.asphalt_half_width
        return d_min, d_max

    def is_solid_line_crossing(self, s: float, prev_d: float, cur_d: float) -> bool:
        """判断是否在实线区跨越车道分界线。"""
        in_solid = any(lo <= s <= hi for lo, hi in self.solid_line_s_ranges)
        if not in_solid or len(self.lane_centers) < 2:
            return False
        for i in range(len(self.lane_centers) - 1):
            mid = 0.5 * (self.lane_centers[i] + self.lane_centers[i + 1])
            if (prev_d - mid) * (cur_d - mid) < 0.0:
                return True
        return False

    def local_mu_at(self, s: float, d: float, base_mu: float) -> float:
        mu = float(base_mu)
        for z in self.surface_zones:
            if z.kind == "grip_patch" and z.s_start <= s <= z.s_end and z.lat_min <= d <= z.lat_max:
                mu = float(z.mu)
                break
        return mu
