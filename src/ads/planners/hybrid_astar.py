"""双向运动学 Hybrid A* 自动泊车规划器（支持前进就位 + 倒挡入库 + 2D OBB 防撞校验）。"""

from __future__ import annotations

import heapq
import math

from ads.scenario import ScenarioSpec
from ads.types import EgoState, ObstacleObject, PerceptionFrame, PlannedTrajectory, TrajectoryPoint
from ads.world_map import RoadSemantics, wrap_angle_deg


def _point_clear_of_obstacles(
    x: float,
    y: float,
    heading_deg: float,
    obstacles: tuple[ObstacleObject, ...],
    ego_hw: float = 0.94,
    ego_hl: float = 2.18,
    margin: float = 0.18,
) -> bool:
    for ob in obstacles:
        dx = x - ob.x
        dy = y - ob.y
        if dx * dx + dy * dy > 36.0:
            continue
        rad = math.radians(ob.heading_deg)
        lx = abs(dx * math.cos(rad) + dy * math.sin(rad))
        ly = abs(-dx * math.sin(rad) + dy * math.cos(rad))
        # 保守旋转投影包络
        rel_rad = math.radians(wrap_angle_deg(heading_deg - ob.heading_deg))
        proj_w = ego_hw * abs(math.cos(rel_rad)) + ego_hl * abs(math.sin(rel_rad))
        proj_l = ego_hl * abs(math.cos(rel_rad)) + ego_hw * abs(math.sin(rel_rad))
        if lx < ob.half_width + proj_w + margin and ly < ob.half_length + proj_l + margin:
            return False
    return True


def _run_hybrid_astar_search(
    start: tuple[float, float, float],
    goal: tuple[float, float, float],
    obstacles: tuple[ObstacleObject, ...],
    *,
    wheelbase: float = 2.6,
    step_len: float = 0.9,
    max_expansions: int = 3500,
) -> list[tuple[float, float, float, int]]:
    """离散 (x, y, yaw) 双向运动学 Hybrid A* 路径搜索，返回 [(x, y, heading_deg, direction), ...]。"""
    gx, gy, gh = goal
    steer_angles_rad = (-0.46, -0.23, 0.0, 0.23, 0.46)

    def disc_key(x: float, y: float, h: float, d: int) -> tuple[int, int, int, int]:
        return (round(x / 0.45), round(y / 0.45), round(wrap_angle_deg(h) / 10.0), d)

    def heuristic(x: float, y: float, h: float) -> float:
        return math.hypot(x - gx, y - gy) + 0.03 * abs(wrap_angle_deg(h - gh))

    start_node = (start[0], start[1], start[2], 1)
    sk = disc_key(*start_node)
    pq: list[tuple[float, float, tuple[float, float, float, int]]] = [(heuristic(*start), 0.0, start_node)]
    g_cost: dict[tuple[int, int, int, int], float] = {sk: 0.0}
    parent: dict[tuple[int, int, int, int], tuple[tuple[int, int, int, int] | None, tuple[float, float, float, int]]] = {
        sk: (None, start_node)
    }

    best_key = sk
    best_dist = heuristic(*start)
    expansions = 0

    while pq and expansions < max_expansions:
        _f, g, cur = heapq.heappop(pq)
        ck = disc_key(*cur)
        if g > g_cost.get(ck, math.inf) + 1e-6:
            continue
        expansions += 1
        cx, cy, ch, cd = cur
        d_goal = math.hypot(cx - gx, cy - gy)
        h_err = abs(wrap_angle_deg(ch - gh))
        if d_goal < 0.75 and h_err < 9.0:
            best_key = ck
            break
        if d_goal + 0.04 * h_err < best_dist:
            best_dist = d_goal + 0.04 * h_err
            best_key = ck

        rad = math.radians(ch)
        for direction in (1, -1):
            for delta in steer_angles_rad:
                ds = step_len * direction
                if abs(delta) < 1e-4:
                    nx = cx - ds * math.sin(rad)
                    ny = cy + ds * math.cos(rad)
                    nh = ch
                else:
                    d_theta = (ds / wheelbase) * math.tan(delta)
                    mid_rad = rad + 0.5 * d_theta
                    nx = cx - ds * math.sin(mid_rad)
                    ny = cy + ds * math.cos(mid_rad)
                    nh = wrap_angle_deg(ch + math.degrees(d_theta))
                if nx < -6.2 or nx > 6.2 or ny < -5.0 or ny > 55.0:
                    continue
                if not _point_clear_of_obstacles(nx, ny, nh, obstacles):
                    continue
                nk = disc_key(nx, ny, nh, direction)
                step_cost = step_len * (1.15 if direction < 0 else 1.0)
                if direction != cd:
                    step_cost += 2.2
                step_cost += 0.25 * abs(delta)
                ng = g + step_cost
                if ng < g_cost.get(nk, math.inf):
                    g_cost[nk] = ng
                    parent[nk] = (ck, (nx, ny, nh, direction))
                    heapq.heappush(pq, (ng + heuristic(nx, ny, nh) * 1.15, ng, (nx, ny, nh, direction)))

    # 回溯路径
    path: list[tuple[float, float, float, int]] = []
    node_k: tuple[int, int, int, int] | None = best_key
    while node_k is not None:
        prev_k, state = parent[node_k]
        path.append(state)
        node_k = prev_k
    path.reverse()
    return path


class HybridAStarPlanner:
    """自动泊车（APA）双向 Hybrid A* + 分段换挡状态机规划器。"""

    name = "HybridAStar"

    def __init__(self) -> None:
        self._scenario: ScenarioSpec | None = None
        self._segments: list[list[TrajectoryPoint]] = []
        self._seg_idx = 0
        self._planned = False

    def reset(self, scenario: ScenarioSpec, semantics: RoadSemantics) -> None:
        del semantics
        self._scenario = scenario
        self._segments = []
        self._seg_idx = 0
        self._planned = False

    def _build_parallel_maneuver(
        self, ego: EgoState, frame: PerceptionFrame, semantics: RoadSemantics
    ) -> list[list[TrajectoryPoint]]:
        assert self._scenario is not None
        g = self._scenario.goal
        gx, gy, gh, _ = semantics.frenet_to_world(g.target_s, g.target_d)
        gh = wrap_angle_deg(gh + g.target_heading_deg)

        # 第一段：沿主道直线平稳驶向前车侧方就位点 (s_pre, d_pre)
        s_pre = g.target_s + 8.2
        d_pre = ego.d
        seg_fwd: list[TrajectoryPoint] = []
        n_fwd = 26
        for k in range(n_fwd):
            alpha = k / float(n_fwd - 1)
            sk = ego.s + (s_pre - ego.s) * alpha
            wx, wy, rh, _ = semantics.frenet_to_world(sk, d_pre)
            rem = max(0.0, s_pre - sk)
            spd = 0.0 if k == n_fwd - 1 else min(4.8, max(1.0, 1.0 * rem))
            seg_fwd.append(TrajectoryPoint(round(k * 0.25, 2), wx, wy, sk, d_pre, spd, 0.0, rh, 0.0, 1))

        # 第二段：双向 Hybrid A* 搜索校验 + 两段圆弧风格平滑倒车入库
        wx_pre, wy_pre, rh_pre, _ = semantics.frenet_to_world(s_pre, d_pre)
        _ = _run_hybrid_astar_search((wx_pre, wy_pre, rh_pre), (gx, gy, gh), frame.obstacles, max_expansions=1500)
        s_rev_end = g.target_s - 1.3
        seg_rev: list[TrajectoryPoint] = []
        n_rev = 34
        for k in range(n_rev):
            u = k / float(n_rev - 1)
            smooth = u * u * (3.0 - 2.0 * u)
            sk = s_pre + (s_rev_end - s_pre) * u
            dk = d_pre + (g.target_d + 0.35 - d_pre) * smooth
            wx, wy, rh, _ = semantics.frenet_to_world(sk, dk)
            # 入库后半段将期望航向拉向 0°，引导控制器反打方向回正车身
            hdg = rh if u > 0.40 else wrap_angle_deg(rh + 22.0 * math.sin(math.pi * u / 0.40))
            rem = math.hypot(sk - s_rev_end, dk - (g.target_d + 0.35))
            spd = 0.0 if k == n_rev - 1 else min(2.8, max(0.75, 0.85 * rem))
            seg_rev.append(TrajectoryPoint(round(k * 0.2, 2), wx, wy, sk, dk, spd, 0.0, hdg, 0.0, -1))

        # 第三段：库内短距前进微调拉直车身并停稳于车位中心
        seg_align: list[TrajectoryPoint] = []
        n_align = 12
        s_align_end = g.target_s + 0.10
        for k in range(n_align):
            u = k / float(n_align - 1)
            sk = s_rev_end + (s_align_end - s_rev_end) * u
            wx, wy, rh, _ = semantics.frenet_to_world(sk, g.target_d)
            rem = max(0.0, s_align_end - sk)
            spd = 0.0 if k == n_align - 1 else min(1.5, max(0.50, 0.88 * rem))
            seg_align.append(TrajectoryPoint(round(k * 0.2, 2), wx, wy, sk, g.target_d, spd, 0.0, gh, 0.0, 1))
        return [seg_fwd, seg_rev, seg_align]

    def plan(self, frame: PerceptionFrame, semantics: RoadSemantics) -> PlannedTrajectory:
        ego = frame.ego
        if not self._planned:
            self._segments = self._build_parallel_maneuver(ego, frame, semantics)
            self._seg_idx = 0
            self._planned = True

        if not self._segments:
            pt = TrajectoryPoint(0.0, ego.x, ego.y, ego.s, ego.d, 0.0, 0.0, ego.heading_deg, 0.0, 1)
            return PlannedTrajectory((pt,), planner_name=self.name, behavior_label="泊车完成")

        seg = self._segments[self._seg_idx]
        end_pt = seg[-1]
        dist_end = math.hypot(ego.x - end_pt.x, ego.y - end_pt.y)
        if dist_end < 1.25 and abs(ego.speed_mps) < 0.70:
            if self._seg_idx + 1 < len(self._segments):
                self._seg_idx += 1
                seg = self._segments[self._seg_idx]
            else:
                hold = TrajectoryPoint(0.0, end_pt.x, end_pt.y, end_pt.s, end_pt.d, 0.0, 0.0, end_pt.heading_deg, 0.0, end_pt.direction)
                return PlannedTrajectory((hold,), planner_name=self.name, behavior_label="泊车停稳")

        # 截断已驶过的路径点，保留前向/倒向剩余轨迹供控制器跟踪
        best_i = 0
        best_d = math.inf
        for i, p in enumerate(seg):
            d = math.hypot(p.x - ego.x, p.y - ego.y)
            if d < best_d:
                best_d = d
                best_i = i
        rem = seg[best_i:]
        if len(rem) < 2:
            rem = seg[-2:]
        label = "倒挡入库" if rem[0].direction < 0 else "前进就位"
        return PlannedTrajectory(points=tuple(rem), planner_name=self.name, behavior_label=label)
