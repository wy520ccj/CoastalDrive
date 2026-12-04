"""Frenet 坐标五次/四次多项式轨迹采样规划器（Lattice Planner）。

支持：
1. 开放车道 + 施工封道绕行 + 车道内横向微避让多候选采样；
2. 附着系数自适应弯道限速（含急弯近端曲率前瞻）、红绿灯停止线平稳刹停、IDM 动态跟驰；
3. 静态障碍物 OBB 与动态车未来 3 秒时空（ST）防撞筛选；
4. 可选残差偏置接口（供 Residual RL 直接微调目标横向偏移与速度系数）。
"""

from __future__ import annotations

import math

import numpy as np

from ads.scenario import ScenarioSpec
from ads.types import EgoState, ObstacleObject, PerceptionFrame, PlannedTrajectory, TrajectoryPoint
from ads.world_map import RoadSemantics, wrap_angle_deg


def _solve_quintic_lateral(d0: float, dd0: float, ddd0: float, d1: float, T: float) -> tuple[float, ...]:
    """求解边界 (d0, dd0, ddd0) -> (d1, 0, 0) 的五次多项式系数 (a0..a5)。"""
    a0, a1, a2 = d0, dd0, 0.5 * ddd0
    t2 = T * T
    t3 = t2 * T
    t4 = t3 * T
    t5 = t4 * T
    A = np.array([
        [t3, t4, t5],
        [3.0 * t2, 4.0 * t3, 5.0 * t4],
        [6.0 * T, 12.0 * t2, 20.0 * t3],
    ], dtype=np.float64)
    b = np.array([
        d1 - a0 - a1 * T - a2 * t2,
        -a1 - 2.0 * a2 * T,
        -2.0 * a2,
    ], dtype=np.float64)
    a3, a4, a5 = np.linalg.solve(A, b)
    return (a0, a1, a2, float(a3), float(a4), float(a5))


def _eval_quintic(coeffs: tuple[float, ...], t: float) -> tuple[float, float, float]:
    a0, a1, a2, a3, a4, a5 = coeffs
    t2 = t * t
    t3 = t2 * t
    t4 = t3 * t
    t5 = t4 * t
    d = a0 + a1 * t + a2 * t2 + a3 * t3 + a4 * t4 + a5 * t5
    dd = a1 + 2.0 * a2 * t + 3.0 * a3 * t2 + 4.0 * a4 * t3 + 5.0 * a5 * t4
    ddd = 2.0 * a2 + 6.0 * a3 * t + 12.0 * a4 * t2 + 20.0 * a5 * t3
    return d, dd, ddd


class FrenetLatticePlanner:
    """面向高速/施工/对开路面/红绿灯/山路的工业级 Frenet 采样规划器。"""

    name = "FrenetLattice"

    def __init__(
        self,
        *,
        horizons_s: tuple[float, ...] = (2.4, 3.4),
        sample_dt: float = 0.2,
        ego_half_w: float = 0.96,
        ego_half_l: float = 2.20,
        comfort_lat_accel_dry: float = 4.6,
    ) -> None:
        self.horizons_s = horizons_s
        self.sample_dt = float(sample_dt)
        self.ego_half_w = float(ego_half_w)
        self.ego_half_l = float(ego_half_l)
        self.comfort_lat_accel_dry = float(comfort_lat_accel_dry)
        self._preferred_d = 0.0
        self._scenario: ScenarioSpec | None = None

    def reset(self, scenario: ScenarioSpec, semantics: RoadSemantics) -> None:
        self._scenario = scenario
        self._preferred_d = 0.0 if 0.0 in semantics.lane_centers else semantics.lane_centers[0]

    def _curve_and_stop_speed_limit(
        self,
        ego: EgoState,
        frame: PerceptionFrame,
        semantics: RoadSemantics,
        s_query: float,
        d_query: float,
    ) -> float:
        limit = min(frame.speed_limit_mps, semantics.speed_limit_at(s_query))
        local_mu = min(ego.asphalt_mu, semantics.local_mu_at(s_query, d_query, ego.asphalt_mu))
        # 低附着与下坡坡度自适应弯道横向加速度预算（加密近端曲率前瞻以应对急回头弯）
        ay_budget = 3.20 * max(0.32, min(1.0, local_mu))
        grade_down = max(0.0, -semantics.grade_tan_at(s_query))
        dec_budget = max(1.2, 2.2 * max(0.38, local_mu) - 6.0 * grade_down)
        for ahead in (0.0, 5.0, 10.0, 16.0, 24.0, 34.0, 48.0, 66.0, 90.0):
            c = abs(semantics.curvature_at(s_query + ahead, step_m=4.0))
            if c > 8e-4:
                v_bend = math.sqrt(ay_budget / c)
                v_approach = math.sqrt(v_bend * v_bend + 2.0 * dec_budget * ahead)
                limit = min(limit, v_approach)

        # 红黄灯停止线减速约束
        tl = frame.traffic_light
        if tl is not None and tl.phase in ("red", "yellow"):
            dist_to_stop = (tl.s_stop_line - 3.6) - s_query
            if -1.5 < dist_to_stop < 115.0:
                if dist_to_stop <= 0.5:
                    limit = 0.0
                else:
                    dec = 2.5 * max(0.45, local_mu)
                    limit = min(limit, math.sqrt(max(0.0, 2.0 * dec * dist_to_stop)))
        return max(0.0, limit)

    def _corridor_lead_speed_and_gap(
        self,
        ego: EgoState,
        obstacles: tuple[ObstacleObject, ...],
        d_target: float,
    ) -> tuple[float, float, bool]:
        """找出目标横向走廊内最近的前方障碍物或车辆。"""
        min_gap = 180.0
        lead_v = 40.0
        is_static_lead = False
        for ob in obstacles:
            ds = ob.s - ego.s
            if ds <= -2.0 or ds > 155.0:
                continue
            lat_margin = self.ego_half_w + ob.half_width + 0.65
            if abs(ob.d - d_target) < lat_margin or (
                ds < 32.0 and min(ego.d, d_target) - lat_margin <= ob.d <= max(ego.d, d_target) + lat_margin
            ):
                gap = max(0.1, ds - self.ego_half_l - ob.half_length)
                if gap < min_gap:
                    min_gap = gap
                    lead_v = ob.speed_mps
                    is_static_lead = ob.is_static
        return min_gap, lead_v, is_static_lead

    def _check_st_clearance(
        self,
        pts: list[TrajectoryPoint],
        obstacles: tuple[ObstacleObject, ...],
        semantics: RoadSemantics,
    ) -> tuple[bool, float]:
        """检验候选轨迹在 [0, T] 时空内与所有动/静态障碍物及道路边界的最小净空。"""
        min_clear = 50.0
        for pt in pts:
            d_lo, d_hi = semantics.drivable_bounds_at(pt.s)
            if pt.d < d_lo + self.ego_half_w - 0.15 or pt.d > d_hi - self.ego_half_w + 0.15:
                return False, 0.0
            for ob in obstacles:
                # 预测障碍物在 pt.t_rel_s 时刻的世界位置
                if ob.is_static:
                    ox, oy = ob.x, ob.y
                else:
                    ox = ob.x + ob.vx * pt.t_rel_s
                    oy = ob.y + ob.vy * pt.t_rel_s
                dx = pt.x - ox
                dy = pt.y - oy
                rad = math.radians(ob.heading_deg)
                # 投射到障碍物局部坐标进行保守包围盒净空检查
                lx = abs(dx * math.cos(rad) + dy * math.sin(rad))
                ly = abs(-dx * math.sin(rad) + dy * math.cos(rad))
                # 给动态车预留随相对接近速度缩放的时空纵向安全缓冲，防止高速变道刮擦
                closing_v = max(0.0, pt.speed_mps - ob.speed_mps)
                pad_w = 0.55 if ob.is_static else 0.68
                pad_l = 0.90 if ob.is_static else (3.0 + 0.16 * closing_v)
                clear_x = lx - (self.ego_half_w + ob.half_width + pad_w)
                clear_y = ly - (self.ego_half_l + ob.half_length + pad_l)
                if clear_x < 0.0 and clear_y < 0.0:
                    return False, 0.0
                dist_sep = math.hypot(max(0.0, clear_x), max(0.0, clear_y))
                min_clear = min(min_clear, dist_sep)
        return True, min_clear

    def plan(
        self,
        frame: PerceptionFrame,
        semantics: RoadSemantics,
        *,
        residual_d: float = 0.0,
        speed_scale: float = 1.0,
    ) -> PlannedTrajectory:
        ego = frame.ego
        d0 = ego.d
        v0 = max(0.0, ego.speed_mps)
        # CoastalDrive 中 d 向右为正，heading_err 向左为正，因此横向速度 dd0 取负号
        dd0 = -v0 * math.sin(ego.heading_err_rad)
        ddd0 = 0.0

        # 生成候选横向目标集合：所有开放车道中心 + 当前车道保持 + 微避让偏移 + 可选 RL 残差目标
        cand_ds: list[float] = []
        for li in frame.open_lanes:
            c = semantics.lane_centers[li]
            cand_ds.append(c)
            if len(semantics.lane_centers) == 1 and len(frame.obstacles) > 0:
                cand_ds.extend((c - 1.2, c + 1.2))
        if abs(residual_d) > 1e-3:
            d_lo, d_hi = semantics.drivable_bounds_at(ego.s + 25.0)
            cand_ds.append(float(np.clip(self._preferred_d + residual_d, d_lo + 1.1, d_hi - 1.1)))
        # 去重
        unique_ds: list[float] = []
        for d_val in cand_ds:
            if not any(abs(d_val - prev) < 0.35 for prev in unique_ds):
                unique_ds.append(d_val)

        best_traj: PlannedTrajectory | None = None
        best_cost = math.inf

        for d_target in unique_ds:
            gap, lead_v, is_static_lead = self._corridor_lead_speed_and_gap(ego, frame.obstacles, d_target)
            # 走廊内若被静止障碍物堵死则跳过高速巡航，保留制动候选
            speed_factors = (1.0, 0.72, 0.42) if gap < 45.0 else (1.0, 0.75)

            for T in self.horizons_s:
                coeffs = _solve_quintic_lateral(d0, dd0, ddd0, d_target, T)
                n_steps = max(6, round(T / self.sample_dt))
                for sf in speed_factors:
                    pts: list[TrajectoryPoint] = []
                    s_cur = ego.s
                    v_cur = v0
                    jerk_accum = 0.0
                    solid_crossed = False
                    prev_d = d0

                    for k in range(n_steps + 1):
                        t = k * self.sample_dt
                        d_t, dd_t, ddd_t = _eval_quintic(coeffs, t)
                        if k > 0 and semantics.is_solid_line_crossing(s_cur, prev_d, d_t):
                            solid_crossed = True
                        prev_d = d_t
                        jerk_accum += ddd_t * ddd_t * self.sample_dt

                        v_lim = self._curve_and_stop_speed_limit(ego, frame, semantics, s_cur, d_t) * sf * max(0.3, min(1.3, speed_scale))
                        # IDM 跟车速度约束
                        if gap < 95.0:
                            rem_gap = max(0.5, gap - (s_cur - ego.s) + (0.0 if is_static_lead else lead_v * t))
                            if is_static_lead and rem_gap < 60.0:
                                dec_s = 2.8 * max(0.4, ego.asphalt_mu)
                                v_lim = min(v_lim, math.sqrt(max(0.0, 2.0 * dec_s * max(0.0, rem_gap - 4.0))))
                            elif rem_gap < 55.0:
                                safe_v = max(0.0, lead_v + (rem_gap - max(8.0, v_cur * 1.15)) * 0.45)
                                v_lim = min(v_lim, safe_v)

                        acc_cmd = float(np.clip((v_lim - v_cur) * 1.4, -5.5 * max(0.45, ego.asphalt_mu), 2.8))
                        if k > 0:
                            v_cur = max(0.0, v_cur + acc_cmd * self.sample_dt)
                            s_cur += v_cur * self.sample_dt

                        wx, wy, road_h, _ = semantics.frenet_to_world(s_cur, d_t)
                        lat_ang_deg = math.degrees(math.atan2(dd_t, max(2.5, v_cur)))
                        hdg = wrap_angle_deg(road_h - lat_ang_deg)
                        curv = semantics.curvature_at(s_cur, step_m=7.0)
                        pts.append(
                            TrajectoryPoint(
                                t_rel_s=round(t, 2),
                                x=wx,
                                y=wy,
                                s=s_cur,
                                d=d_t,
                                speed_mps=v_cur,
                                accel_mps2=acc_cmd,
                                heading_deg=hdg,
                                curvature=curv,
                                direction=1,
                            )
                        )

                    ok, min_clear = self._check_st_clearance(pts, frame.obstacles, semantics)
                    if not ok:
                        continue

                    end_v = pts[-1].speed_mps
                    end_lim = max(1.0, self._curve_and_stop_speed_limit(ego, frame, semantics, pts[-1].s, d_target))
                    # 多目标代价：速度效率 + 静止障碍提前换道惩罚 + 净空安全 + Jerk 平顺 + 车道偏好 + 实线/低附着惩罚
                    end_mu = semantics.local_mu_at(pts[-1].s, d_target, ego.asphalt_mu)
                    static_block_pen = 0.0
                    if is_static_lead and gap < 145.0:
                        static_block_pen = 85.0 * (1.0 - gap / 145.0)
                    # 变道前检查目标车道后方快速逼近车
                    rear_pen = 0.0
                    if abs(d_target - d0) > 1.5:
                        for ob in frame.obstacles:
                            if ob.is_static:
                                continue
                            ds_r = ego.s - ob.s
                            if -2.0 <= ds_r <= 28.0 and abs(ob.d - d_target) < 2.2:
                                closing_r = max(0.0, ob.speed_mps - v0)
                                if ds_r < 12.0 + closing_r * 1.8:
                                    rear_pen += 35.0
                    cost = (
                        2.4 * max(0.0, end_lim - end_v)
                        + static_block_pen
                        + rear_pen
                        + 4.0 / max(0.35, min_clear)
                        + 0.30 * jerk_accum
                        + 0.25 * abs(d_target - self._preferred_d)
                        + 0.08 * abs(d_target)
                        + (14.0 if solid_crossed else 0.0)
                        + 6.0 * max(0.0, 0.85 - end_mu)
                    )
                    if abs(residual_d) > 1e-3:
                        cost += 0.35 * abs(d_target - (self._preferred_d + residual_d))
                    if cost < best_cost:
                        best_cost = cost
                        if frame.traffic_light and frame.traffic_light.phase in ("red", "yellow") and end_v < 2.0:
                            label = "红灯刹停"
                        elif abs(d_target - d0) > 1.8:
                            label = "换道避障"
                        elif end_v < v0 - 2.5:
                            label = "减速跟驰"
                        else:
                            label = "Frenet 巡航"
                        best_traj = PlannedTrajectory(
                            points=tuple(pts),
                            planner_name=self.name,
                            cost=cost,
                            behavior_label=label,
                            is_emergency=False,
                        )

        if best_traj is not None:
            self._preferred_d = best_traj.points[-1].d
            return best_traj

        # 紧急兜底：若全部常规候选受阻，生成当前车道最大安全减速度紧急刹停轨迹
        pts_em: list[TrajectoryPoint] = []
        s_cur = ego.s
        v_cur = v0
        for k in range(10):
            t = k * 0.2
            if k > 0:
                v_cur = max(0.0, v_cur - 6.5 * 0.2)
                s_cur += v_cur * 0.2
            wx, wy, road_h, _ = semantics.frenet_to_world(s_cur, d0)
            pts_em.append(
                TrajectoryPoint(t, wx, wy, s_cur, d0, v_cur, -6.5, road_h, semantics.curvature_at(s_cur), 1)
            )
        return PlannedTrajectory(
            points=tuple(pts_em),
            planner_name=self.name,
            cost=999.0,
            behavior_label="紧急制动",
            is_emergency=True,
        )
