"""三大旗舰地图权威 3D 样条与几何单一真源（物理核 / 遥测 / UE5 网格生成共用）。

坐标系约定（与 coastal_map.py / fast_game_road.hpp 完全一致）：
  - 平面：+Y 为北（heading = 0°），-X 为东/左偏正航向，heading = atan2(-dx, dy)（度）
  - 高程：+Z 向上（米），grade = atan2(dz, hypot(dx, dy))（度）
  - 弯道超高：bank_deg > 0 抬高右侧路面（左弯内倾），bank_deg < 0 抬高左侧路面（右弯内倾）

内置两大全新 3D 闭合立体旗舰路线：
  1. `mountain-touge`（云岭盘山绝壁）：~4.2 km 闭合环山双车道（140 m 落差、陡坡爬升、明洞隧道、五连发卡弯下山与弯道超高）
  2. `metro-interchange`（繁华都会立交）：~4.6 km 闭合立体三车道（霓虹商业街、下穿隧道、正交跨线双层高架立交、跨海斜拉大桥与摩天楼高架）
"""

from __future__ import annotations

import csv
import math
from bisect import bisect_right
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

try:
    from coastal_map import MapPoint
except ImportError:
    @dataclass(frozen=True)
    class MapPoint:  # type: ignore[no-redef]
        x: float
        y: float
        z: float
        heading: float
        grade: float


@dataclass(frozen=True)
class FlagshipRoadPoint:
    """旗舰地图单个弧长采样点（物理与 UE5 网格逐厘米对齐）。"""

    s: float
    x: float
    y: float
    z: float
    heading: float      # 度：atan2(-dx, dy)
    grade: float        # 度：atan2(dz, horiz)
    bank_deg: float     # 度：正值抬高右侧路面
    half_width: float   # 沥青半宽（米）
    zone: str           # 功能区段标识（供 UE5 建筑/隧道/桥梁/路灯与生涯赛段使用）


@dataclass(frozen=True)
class FlagshipRoadData:
    """完整闭合 3D 旗舰道路数据，兼容 CareerCourse / coastal_map 投影与采样接口。"""

    road_id: str
    closed: bool
    asphalt_half_width: float
    shoulder_half_width: float
    rail_half_width: float
    points: tuple[FlagshipRoadPoint, ...]
    total_length: float
    _grid_cell: float = field(default=24.0, init=False, repr=False, compare=False)
    _grid: dict[tuple[int, int], tuple[int, ...]] = field(default_factory=dict, init=False, repr=False, compare=False)
    _s_table: tuple[float, ...] = field(default=(), init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        buckets: dict[tuple[int, int], list[int]] = {}
        inv = 1.0 / self._grid_cell
        for i, p in enumerate(self.points):
            key = (math.floor(p.x * inv), math.floor(p.y * inv))
            buckets.setdefault(key, []).append(i)
        object.__setattr__(self, "_grid", {k: tuple(v) for k, v in buckets.items()})
        object.__setattr__(self, "_s_table", tuple(p.s for p in self.points))

    def to_map_points(self) -> tuple[MapPoint, ...]:
        return tuple(MapPoint(p.x, p.y, p.z, p.heading, p.grade) for p in self.points)

    def sample(self, distance: float, lateral: float = 0.0) -> MapPoint:
        pts = self.points
        n = len(pts)
        sw = distance % self.total_length if self.closed else max(0.0, min(self.total_length, distance))
        i0 = bisect_right(self._s_table, sw) - 1
        if i0 < 0:
            i0 = 0
        elif i0 >= n:
            i0 = n - 1
        i1 = (i0 + 1) % n if self.closed else min(n - 1, i0 + 1)
        a, b = pts[i0], pts[i1]
        seg_ds = (b.s - a.s) if b.s > a.s else (self.total_length - a.s)
        t = max(0.0, min(1.0, (sw - a.s) / seg_ds)) if seg_ds > 1e-9 else 0.0
        cx = a.x + (b.x - a.x) * t
        cy = a.y + (b.y - a.y) * t
        cz = a.z + (b.z - a.z) * t
        dh = ((b.heading - a.heading + 180.0) % 360.0) - 180.0
        h = a.heading + dh * t
        g = a.grade + (b.grade - a.grade) * t
        bank = a.bank_deg + (b.bank_deg - a.bank_deg) * t
        hr, gr, br = math.radians(h), math.radians(g), math.radians(bank)
        sh, ch = math.sin(hr), math.cos(hr)
        sg, cg = math.sin(gr), math.cos(gr)
        sb, cb = math.sin(br), math.cos(br)
        rx = ch * cb + sh * sg * sb
        ry = sh * cb - ch * sg * sb
        rz = cg * sb
        return MapPoint(cx + lateral * rx, cy + lateral * ry, cz + lateral * rz, h, g)

    def sample_full(self, distance: float) -> FlagshipRoadPoint:
        pts = self.points
        n = len(pts)
        sw = distance % self.total_length if self.closed else max(0.0, min(self.total_length, distance))
        i0 = bisect_right(self._s_table, sw) - 1
        if i0 < 0:
            i0 = 0
        elif i0 >= n:
            i0 = n - 1
        i1 = (i0 + 1) % n if self.closed else min(n - 1, i0 + 1)
        a, b = pts[i0], pts[i1]
        seg_ds = (b.s - a.s) if b.s > a.s else (self.total_length - a.s)
        if seg_ds > 1e-9 and (sw - a.s) > 0.5 * seg_ds:
            return b
        return a

    def heading_at(self, distance: float) -> float:
        return self.sample(distance).heading

    def project(self, position) -> tuple[float, float]:
        x, y = float(position[0]), float(position[1])
        use_z = len(position) >= 3
        z = float(position[2]) if use_z else 0.0
        pts = self.points
        n = len(pts)
        inv = 1.0 / self._grid_cell
        cx, cy = math.floor(x * inv), math.floor(y * inv)
        best_score = math.inf
        best_i = -1
        grid = self._grid
        for gx in (cx - 1, cx, cx + 1):
            for gy in (cy - 1, cy, cy + 1):
                bucket = grid.get((gx, gy))
                if not bucket:
                    continue
                for i in bucket:
                    p = pts[i]
                    dx, dy = p.x - x, p.y - y
                    dz = (p.z - z) if use_z else 0.0
                    score = dx * dx + dy * dy + (6.0 * dz * dz if use_z else 0.0)
                    if score < best_score:
                        best_score = score
                        best_i = i
        if best_i < 0:
            for i, p in enumerate(pts):
                dx, dy = p.x - x, p.y - y
                dz = (p.z - z) if use_z else 0.0
                score = dx * dx + dy * dy + (6.0 * dz * dz if use_z else 0.0)
                if score < best_score:
                    best_score = score
                    best_i = i

        # 在最近采样点的前后相邻线段上做连续投影，消除 2 m 离散跳变并精确跨过闭合接缝
        cand_segs = []
        if self.closed:
            cand_segs.append(((best_i - 1) % n, best_i))
            cand_segs.append((best_i, (best_i + 1) % n))
        else:
            if best_i > 0:
                cand_segs.append((best_i - 1, best_i))
            if best_i + 1 < n:
                cand_segs.append((best_i, best_i + 1))

        best_seg_score = math.inf
        best_s = pts[best_i].s
        best_px = pts[best_i].x
        best_py = pts[best_i].y
        best_h = pts[best_i].heading
        for i0, i1 in cand_segs:
            a, b = pts[i0], pts[i1]
            sx, sy = b.x - a.x, b.y - a.y
            seg_len2 = sx * sx + sy * sy
            if seg_len2 <= 1e-12:
                t = 0.0
            else:
                t = max(0.0, min(1.0, ((x - a.x) * sx + (y - a.y) * sy) / seg_len2))
            px = a.x + sx * t
            py = a.y + sy * t
            pz = a.z + (b.z - a.z) * t
            dx, dy = px - x, py - y
            dz = (pz - z) if use_z else 0.0
            score = dx * dx + dy * dy + (6.0 * dz * dz if use_z else 0.0)
            if score < best_seg_score:
                best_seg_score = score
                seg_ds = (b.s - a.s) if b.s >= a.s else (self.total_length - a.s)
                s_val = a.s + seg_ds * t
                if self.closed and s_val >= self.total_length:
                    s_val -= self.total_length
                best_s = s_val
                best_px = px
                best_py = py
                dh = ((b.heading - a.heading + 180.0) % 360.0) - 180.0
                best_h = a.heading + dh * t

        hr = math.radians(best_h)
        lat = (x - best_px) * math.cos(hr) + (y - best_py) * math.sin(hr)
        return best_s, lat

    def on_asphalt(self, x: float, y: float) -> bool:
        return abs(self.project((x, y))[1]) <= self.asphalt_half_width

    def write_spline_csv(self, path: Path) -> None:
        """导出供 UE5 编辑器与运行时读取的标准样条 CSV（含超高与区段标签）。"""
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("w", encoding="utf-8", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(["s", "x", "y", "z", "heading", "grade", "bank_deg", "half_width", "zone"])
            for p in self.points:
                writer.writerow([
                    f"{p.s:.3f}",
                    f"{p.x:.4f}",
                    f"{p.y:.4f}",
                    f"{p.z:.4f}",
                    f"{p.heading:.4f}",
                    f"{p.grade:.4f}",
                    f"{p.bank_deg:.4f}",
                    f"{p.half_width:.3f}",
                    p.zone,
                ])


def _catmull_rom_closed(
    ctrl: list[tuple[float, float, float, str]],
    samples_per_seg: int = 24,
) -> list[tuple[float, float, float, str]]:
    """周期向心 Catmull-Rom 样条插值，保证闭合处位置与切线平滑无过冲。"""
    n = len(ctrl)
    dense: list[tuple[float, float, float, str]] = []
    for i in range(n):
        p0 = ctrl[(i - 1) % n]
        p1 = ctrl[i]
        p2 = ctrl[(i + 1) % n]
        p3 = ctrl[(i + 2) % n]
        zone = p1[3]
        for k in range(samples_per_seg):
            t = k / float(samples_per_seg)
            t2 = t * t
            t3 = t2 * t
            vals = []
            for dim in range(3):
                v = 0.5 * (
                    (2.0 * p1[dim])
                    + (-p0[dim] + p2[dim]) * t
                    + (2.0 * p0[dim] - 5.0 * p1[dim] + 4.0 * p2[dim] - p3[dim]) * t2
                    + (-p0[dim] + 3.0 * p1[dim] - 3.0 * p2[dim] + p3[dim]) * t3
                )
                vals.append(v)
            dense.append((vals[0], vals[1], vals[2], zone))
    return dense


def _smooth_periodic(vals: list[float], passes: int = 4, radius: int = 3) -> list[float]:
    n = len(vals)
    cur = list(vals)
    for _ in range(passes):
        nxt = [0.0] * n
        inv = 1.0 / (2 * radius + 1)
        for i in range(n):
            acc = 0.0
            for d in range(-radius, radius + 1):
                acc += cur[(i + d) % n]
            nxt[i] = acc * inv
        cur = nxt
    return cur


def _resample_closed_spline(
    ctrl: list[tuple[float, float, float, str]],
    *,
    road_id: str,
    target_spacing: float,
    asphalt_half_width: float,
    shoulder_half_width: float,
    rail_half_width: float,
    bank_scale: float,
    max_bank_deg: float,
    smooth_xyz_passes: int = 3,
    samples_per_seg: int = 28,
) -> FlagshipRoadData:
    dense = _catmull_rom_closed(ctrl, samples_per_seg=samples_per_seg)
    m = len(dense)
    cum = [0.0] * (m + 1)
    for i in range(m):
        a = dense[i]
        b = dense[(i + 1) % m]
        cum[i + 1] = cum[i] + math.hypot(b[0] - a[0], b[1] - a[1])
    raw_len = cum[-1]
    n_out = max(120, round(raw_len / target_spacing))
    step = raw_len / n_out

    xs: list[float] = []
    ys: list[float] = []
    zs: list[float] = []
    zones: list[str] = []
    seg_idx = 0
    for k in range(n_out):
        s_target = k * step
        while seg_idx + 1 < m and cum[seg_idx + 1] < s_target:
            seg_idx += 1
        seg_l = max(1e-9, cum[seg_idx + 1] - cum[seg_idx])
        frac = max(0.0, min(1.0, (s_target - cum[seg_idx]) / seg_l))
        a = dense[seg_idx]
        b = dense[(seg_idx + 1) % m]
        xs.append(a[0] + (b[0] - a[0]) * frac)
        ys.append(a[1] + (b[1] - a[1]) * frac)
        zs.append(a[2] + (b[2] - a[2]) * frac)
        zones.append(a[3])

    if smooth_xyz_passes > 0:
        xs = _smooth_periodic(xs, passes=smooth_xyz_passes, radius=2)
        ys = _smooth_periodic(ys, passes=smooth_xyz_passes, radius=2)
        zs = _smooth_periodic(zs, passes=smooth_xyz_passes + 1, radius=3)

    # 重算精确弧长、航向与坡度
    cum_s = [0.0] * (n_out + 1)
    for i in range(n_out):
        i_next = (i + 1) % n_out
        cum_s[i + 1] = cum_s[i] + math.hypot(xs[i_next] - xs[i], ys[i_next] - ys[i])
    total_len = cum_s[-1]

    headings: list[float] = []
    grades: list[float] = []
    for i in range(n_out):
        im = (i - 1) % n_out
        ip = (i + 1) % n_out
        dx = xs[ip] - xs[im]
        dy = ys[ip] - ys[im]
        dz = zs[ip] - zs[im]
        horiz = max(1e-6, math.hypot(dx, dy))
        headings.append(math.degrees(math.atan2(-dx, dy)))
        grades.append(math.degrees(math.atan2(dz, horiz)))

    # 根据有符号曲率自动生成顺滑弯道超高（左弯 > 0 抬右侧，右弯 < 0 抬左侧）
    raw_banks: list[float] = []
    for i in range(n_out):
        im = (i - 3) % n_out
        ip = (i + 3) % n_out
        dh = ((headings[ip] - headings[im] + 180.0) % 360.0) - 180.0
        ds = max(1.0, (cum_s[(i + 3) % n_out] - cum_s[(i - 3) % n_out]) % total_len)
        kappa = math.radians(dh) / ds  # rad/m，左弯为正
        b = max(-max_bank_deg, min(max_bank_deg, kappa * bank_scale))
        raw_banks.append(b)
    banks = _smooth_periodic(raw_banks, passes=5, radius=4)

    # 在隧道或商业直道段平缓收零超高，防止地下室/十字路口倾斜
    for i in range(n_out):
        if zones[i] in ("neon_boulevard", "urban_tunnel", "harbor_bridge"):
            banks[i] *= 0.15
    banks = _smooth_periodic(banks, passes=3, radius=3)

    points = tuple(
        FlagshipRoadPoint(
            s=cum_s[i],
            x=xs[i],
            y=ys[i],
            z=zs[i],
            heading=headings[i],
            grade=grades[i],
            bank_deg=banks[i],
            half_width=asphalt_half_width,
            zone=zones[i],
        )
        for i in range(n_out)
    )
    return FlagshipRoadData(
        road_id=road_id,
        closed=True,
        asphalt_half_width=asphalt_half_width,
        shoulder_half_width=shoulder_half_width,
        rail_half_width=rail_half_width,
        points=points,
        total_length=total_len,
    )


@lru_cache(maxsize=1)
def build_mountain_touge_road() -> FlagshipRoadData:
    """旗舰图 #2「云岭盘山绝壁」：~4.2 km 高落差环山双车道（140 m 落差 + 明洞 + 连续发卡弯 + 弯道超高）。"""
    # 控制点按逆时针环山布线：谷底溪桥 -> 绝壁之字形爬坡与两座明洞 -> 150m 云海山脊 -> 连续发卡弯下山 -> 林间回环
    ctrl: list[tuple[float, float, float, str]] = [
        # 1) 山脚溪谷起跑直道与 S 弯热身（z: 12 -> 34 m）
        (0.0, 0.0, 12.0, "canyon_bridge"),
        (0.0, 130.0, 14.0, "canyon_bridge"),
        (18.0, 260.0, 20.0, "canyon_bridge"),
        (85.0, 385.0, 29.0, "switchback_climb"),
        (185.0, 490.0, 40.0, "switchback_climb"),
        # 2) 绝壁爬坡 + 发卡弯 #1 & 明洞 #1（z: 40 -> 96 m）
        (315.0, 560.0, 52.0, "switchback_climb"),
        (420.0, 620.0, 63.0, "switchback_climb"),
        (465.0, 695.0, 71.0, "switchback_climb"),
        (415.0, 765.0, 79.0, "rock_gallery"),
        (285.0, 800.0, 90.0, "rock_gallery"),
        (150.0, 855.0, 102.0, "switchback_climb"),
        # 3) 发卡弯 #2 -> 穿山明洞 #2 -> 冲上 150 m 云海山脊（z: 102 -> 152 m）
        (65.0, 945.0, 113.0, "switchback_climb"),
        (85.0, 1035.0, 123.0, "switchback_climb"),
        (195.0, 1085.0, 134.0, "rock_gallery"),
        (345.0, 1130.0, 145.0, "summit_ridge"),
        (480.0, 1185.0, 152.0, "summit_ridge"),
        (595.0, 1110.0, 151.0, "summit_ridge"),
        (650.0, 980.0, 146.0, "summit_ridge"),
        # 4) 东坡五连发卡弯极限下山段（z: 146 -> 32 m，连续之字形折返）
        (640.0, 840.0, 134.0, "hairpin_descent"),
        (560.0, 745.0, 122.0, "hairpin_descent"),
        (590.0, 645.0, 110.0, "hairpin_descent"),
        (695.0, 585.0, 98.0, "hairpin_descent"),
        (735.0, 495.0, 86.0, "hairpin_descent"),
        (640.0, 420.0, 74.0, "hairpin_descent"),
        (515.0, 365.0, 62.0, "hairpin_descent"),
        (495.0, 270.0, 51.0, "hairpin_descent"),
        (595.0, 200.0, 40.0, "hairpin_descent"),
        (615.0, 100.0, 30.0, "hairpin_descent"),
        # 5) 山脚松林高速回环归位（z: 30 -> 12 m）
        (515.0, 10.0, 22.0, "forest_sweep"),
        (375.0, -55.0, 16.0, "forest_sweep"),
        (220.0, -90.0, 13.0, "forest_sweep"),
        (85.0, -105.0, 12.0, "forest_sweep"),
        (10.0, -70.0, 12.0, "canyon_bridge"),
    ]
    return _resample_closed_spline(
        ctrl,
        road_id="mountain-touge",
        target_spacing=2.0,
        asphalt_half_width=4.60,
        shoulder_half_width=5.90,
        rail_half_width=5.45,
        bank_scale=340.0,
        max_bank_deg=7.0,
        smooth_xyz_passes=3,
        samples_per_seg=28,
    )


@lru_cache(maxsize=1)
def build_metro_interchange_road() -> FlagshipRoadData:
    """旗舰图 #3「繁华都会立交」：~4.6 km 闭合立体三车道（商业街 + 下穿隧道 + 正交双层高架立交 + 跨海斜拉桥）。

    关键立体特征：
      - 地面繁华商业大道沿 x = 0, y ∈ [0, 560], z = 0.0 m；
      - 双层螺旋立体高架立交在 (x ≈ 0, y ≈ 340) 处以 z = +11.8 m 正交横跨地面商业大道，
        上下层净空 > 11 m，全面检验 C++20 3D 高度感知投影与立体都市纵深感！
    """
    ctrl: list[tuple[float, float, float, str]] = [
        # 1) 繁华霓虹商业大道（地面 z = 0 m，沿 +Y 穿越摩天楼与商业街区）
        (0.0, -90.0, 0.0, "neon_boulevard"),
        (0.0, 40.0, 0.0, "neon_boulevard"),
        (0.0, 190.0, 0.0, "neon_boulevard"),
        (0.0, 340.0, 0.0, "neon_boulevard"),    # <--- 上方 z=+11.8 m 将有高架立交正交横跨！
        (0.0, 490.0, 0.0, "neon_boulevard"),
        (12.0, 625.0, -1.5, "neon_boulevard"),
        # 2) 都市下穿隧道（平滑潜入地下 z = -8.2 m，右转出洞）
        (65.0, 755.0, -6.0, "urban_tunnel"),
        (165.0, 845.0, -8.2, "urban_tunnel"),
        (295.0, 870.0, -8.2, "urban_tunnel"),
        (420.0, 820.0, -5.5, "urban_tunnel"),
        (505.0, 715.0, 0.0, "spiral_interchange"),
        # 3) 双层螺旋立体立交枢纽（攀升至 z=+11.8 m，正交横跨 x=0, y=340 地面商业大道！）
        (535.0, 565.0, 5.5, "spiral_interchange"),
        (485.0, 425.0, 10.2, "spiral_interchange"),
        (360.0, 355.0, 11.8, "spiral_interchange"),
        (185.0, 342.0, 11.8, "spiral_interchange"),
        (0.0, 340.0, 11.8, "spiral_interchange"),    # <--- 正交跨线立交桥面（净空 11.8 m）
        (-185.0, 342.0, 12.5, "spiral_interchange"),
        (-345.0, 390.0, 15.5, "spiral_interchange"),
        (-445.0, 515.0, 18.8, "spiral_interchange"),
        # 4) 港湾双塔斜拉跨海大桥（z = +21.5 m，宏阔海湾天际线）
        (-475.0, 680.0, 21.2, "harbor_bridge"),
        (-455.0, 865.0, 21.5, "harbor_bridge"),
        (-380.0, 1030.0, 21.5, "harbor_bridge"),
        (-245.0, 1125.0, 21.0, "harbor_bridge"),
        (-95.0, 1085.0, 19.2, "harbor_bridge"),
        # 5) 摩天楼群高架快速路（东侧高速回环南下，平稳落地汇回商业大道）
        (45.0, 995.0, 16.2, "skyline_viaduct"),
        (205.0, 1035.0, 14.0, "skyline_viaduct"),
        (390.0, 1035.0, 12.8, "skyline_viaduct"),
        (560.0, 945.0, 11.5, "skyline_viaduct"),
        (655.0, 775.0, 10.5, "skyline_viaduct"),
        (675.0, 560.0, 9.5, "skyline_viaduct"),
        (645.0, 330.0, 8.2, "skyline_viaduct"),
        (565.0, 130.0, 6.0, "skyline_viaduct"),
        (420.0, -35.0, 3.2, "skyline_viaduct"),
        (240.0, -145.0, 1.0, "skyline_viaduct"),
        (85.0, -175.0, 0.0, "neon_boulevard"),
        (5.0, -150.0, 0.0, "neon_boulevard"),
    ]
    return _resample_closed_spline(
        ctrl,
        road_id="metro-interchange",
        target_spacing=2.0,
        asphalt_half_width=6.75,
        shoulder_half_width=7.20,
        rail_half_width=7.15,
        bank_scale=280.0,
        max_bank_deg=5.5,
        smooth_xyz_passes=3,
        samples_per_seg=28,
    )


FLAGSHIP_ROAD_BUILDERS = {
    "mountain-touge": build_mountain_touge_road,
    "metro-interchange": build_metro_interchange_road,
}


def get_flagship_road(road_shape: str) -> FlagshipRoadData | None:
    builder = FLAGSHIP_ROAD_BUILDERS.get(road_shape)
    return builder() if builder is not None else None
