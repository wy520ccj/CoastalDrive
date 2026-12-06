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

from ads.perception_tracker import TrackKinematics
from ads.planners.st_optimizer import STSpeedOptimizer
from ads.prediction import InteractiveTrajectoryPredictor, PredictedObstacle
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
        horizons_s: tuple[float, ...] = (1.8, 2.8),
        sample_dt: float = 0.2,
        ego_half_w: float = 0.96,
        ego_half_l: float = 2.20,
        comfort_lat_accel_dry: float = 4.6,
        use_st_optimizer: bool = True,
    ) -> None:
        self.horizons_s = horizons_s
        self.sample_dt = float(sample_dt)
        self.ego_half_w = float(ego_half_w)
        self.ego_half_l = float(ego_half_l)
        self.comfort_lat_accel_dry = float(comfort_lat_accel_dry)
        self.use_st_optimizer = bool(use_st_optimizer)
        self.predictor = InteractiveTrajectoryPredictor(horizon_s=max(horizons_s) + 0.2, dt_s=sample_dt)
        self.st_optimizer = STSpeedOptimizer(ego_half_w=ego_half_w, ego_half_l=ego_half_l)
        self.last_predictions: tuple[PredictedObstacle, ...] = ()
        self._preferred_d = 0.0
        self._scenario: ScenarioSpec | None = None

    def reset(self, scenario: ScenarioSpec, semantics: RoadSemantics) -> None:
        self._scenario = scenario
        self.last_predictions = ()
        self._preferred_d = 0.0 if 0.0 in semantics.lane_centers else semantics.lane_centers[0]

    def _curve_and_stop_speed_limit(
        self,
        ego: EgoState,
        frame: PerceptionFrame,
        semantics: RoadSemantics,
        s_query: float,
        d_query: float,
        curv_cache: dict[int, float] | None = None,
    ) -> float:
        limit = min(frame.speed_limit_mps, semantics.speed_limit_at(s_query))
        local_mu = min(ego.asphalt_mu, semantics.local_mu_at(s_query, d_query, ego.asphalt_mu))
        # 低附着与下坡坡度自适应弯道横向加速度预算（加密近端曲率前瞻以应对急回头弯与暴雨湿滑弯道）
        ay_budget = 2.60 * max(0.30, min(1.0, local_mu))
        grade_down = max(0.0, -semantics.grade_tan_at(s_query))
        dec_budget = max(1.2, 2.2 * max(0.35, local_mu) - 6.0 * grade_down)
        for ahead in (0.0, 5.0, 10.0, 16.0, 24.0, 34.0, 48.0, 66.0, 90.0):
            sq_a = s_query + ahead
            if curv_cache is not None:
                key = round(sq_a * 0.5)
                signed_c = curv_cache.get(key)
                if signed_c is None:
                    signed_c = semantics.curvature_at(sq_a, step_m=4.0)
                    curv_cache[key] = signed_c
                c = abs(signed_c)
            else:
                c = abs(semantics.curvature_at(sq_a, step_m=4.0))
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
        semantics: RoadSemantics,
    ) -> tuple[float, float, bool]:
        """找出目标横向走廊内最近的前方障碍物或车辆。"""
        min_gap = 180.0
        lead_v = 40.0
        is_static_lead = False
        for ob in obstacles:
            ds = semantics.delta_s(ob.s, ego.s)
            if ds <= -2.0 or ds > 180.0:
                continue
            is_crossing = ob.kind in ("pedestrian", "cyclist", "cross_vehicle")
            ob_lat_half = ob.half_length if is_crossing else ob.half_width
            ob_long_half = ob.half_width if is_crossing else ob.half_length
            lat_margin = self.ego_half_w + ob_lat_half + 0.65
            if abs(ob.d - d_target) < lat_margin or (
                ds < 32.0 and min(ego.d, d_target) - lat_margin <= ob.d <= max(ego.d, d_target) + lat_margin
            ):
                gap = max(0.1, ds - self.ego_half_l - ob_long_half)
                if gap < min_gap:
                    min_gap = gap
                    lead_v = 0.0 if (ob.is_static or is_crossing) else ob.speed_mps
                    is_static_lead = ob.is_static or is_crossing
        return min_gap, lead_v, is_static_lead

    def _check_st_clearance(
        self,
        pts: list[TrajectoryPoint],
        predictions: tuple[PredictedObstacle, ...],
        semantics: RoadSemantics,
    ) -> tuple[bool, float]:
        """检验候选轨迹在 [0, T] 时空内与所有预测障碍物分支（含加塞假设）及道路边界的最小净空。"""
        min_clear = 50.0
        d_start = pts[0].d if pts else 0.0
        d_end = pts[-1].d if pts else 0.0
        for idx_pt, pt in enumerate(pts):
            d_lo, d_hi = semantics.drivable_bounds_at(pt.s)
            lo_safe = d_lo + self.ego_half_w - 0.10
            hi_safe = d_hi - self.ego_half_w + 0.10
            # 允许车体从贴边状态沿五次曲线平稳拉回车道内，仅拒绝终点仍在路外或持续向路外发散的轨迹
            if pt.d < lo_safe or pt.d > hi_safe:
                recovering = (lo_safe <= d_end <= hi_safe) and (idx_pt < 5) and (abs(pt.d) <= abs(d_start) + 0.65)
                if not recovering:
                    return False, 0.0
            for pred in predictions:
                ob = pred.obstacle
                is_crossing = ob.kind in ("pedestrian", "cyclist", "cross_vehicle")
                branches = (pred.nominal, pred.cutin_branch) if pred.cutin_branch is not None else (pred.nominal,)
                for br_idx, br in enumerate(branches):
                    if not br:
                        continue
                    p_ob = br[min(idx_pt, len(br) - 1)]
                    dx = pt.x - p_ob.x
                    dy = pt.y - p_ob.y
                    if is_crossing:
                        # 横穿目标在自车航向坐标系内校验净空，防止将纵向制动余量误加到横穿方向
                        rad = math.radians(pt.heading_deg)
                        lx = abs(dx * math.cos(rad) + dy * math.sin(rad))
                        ly = abs(-dx * math.sin(rad) + dy * math.cos(rad))
                        pad_w = 0.55
                        pad_l = 1.60 + 0.12 * pt.speed_mps
                        clear_x = lx - (self.ego_half_w + ob.half_length + pad_w)
                        clear_y = ly - (self.ego_half_l + ob.half_width + pad_l)
                    else:
                        rad = math.radians(ob.heading_deg)
                        lx = abs(dx * math.cos(rad) + dy * math.sin(rad))
                        ly = abs(-dx * math.sin(rad) + dy * math.cos(rad))
                        closing_v = max(0.0, pt.speed_mps - (0.0 if ob.is_static else p_ob.speed_mps))
                        pad_w = 0.52 if ob.is_static else (0.72 if br_idx == 1 else 0.65)
                        pad_l = 0.90 if ob.is_static else (3.2 + 0.18 * closing_v + (1.4 if pred.is_hard_braking else 0.0))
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
        track_kinematics: dict[int, TrackKinematics] | None = None,
    ) -> PlannedTrajectory:
        ego = frame.ego
        d0 = ego.d
        v0 = max(0.0, ego.speed_mps)
        # CoastalDrive 中 d 向右为正，heading_err 向左为正，因此横向速度 dd0 取负号
        dd0 = -v0 * math.sin(ego.heading_err_rad)
        ddd0 = 0.0

        predictions = self.predictor.predict(frame, semantics, track_kinematics)
        self.last_predictions = predictions

        # 生成候选横向目标集合：所有开放车道中心 + 单车道避让微偏 + 可选 RL 残差目标（基于当前最近开放车道，防漂移累积）
        cand_ds: list[float] = []
        for li in frame.open_lanes:
            c = semantics.lane_centers[li]
            cand_ds.append(c)
            if len(semantics.lane_centers) == 1 and len(frame.obstacles) > 0:
                cand_ds.extend((c - 1.2, c + 1.2))
        anchor_lane_d = min(
            (semantics.lane_centers[li] for li in frame.open_lanes),
            key=lambda c: abs(c - self._preferred_d),
            default=self._preferred_d,
        )
        if abs(residual_d) > 1e-3:
            d_lo, d_hi = semantics.drivable_bounds_at(ego.s + 25.0)
            cand_ds.append(float(np.clip(anchor_lane_d + residual_d, d_lo + 1.1, d_hi - 1.1)))
        # 去重
        unique_ds: list[float] = []
        for d_val in cand_ds:
            if not any(abs(d_val - prev) < 0.35 for prev in unique_ds):
                unique_ds.append(d_val)

        # 检查红绿灯绝对停止线纵深上限
        stop_ds_lim: float | None = None
        if frame.traffic_light is not None and frame.traffic_light.phase in ("red", "yellow"):
            rem_tl = (frame.traffic_light.s_stop_line - 3.6) - ego.s
            if -1.0 < rem_tl < 120.0:
                stop_ds_lim = max(0.0, rem_tl)

        curv_cache: dict[int, float] = {}
        world_cache: dict[tuple[int, int], tuple[float, float, float]] = {}

        def _frenet_cached(sq: float, dq: float) -> tuple[float, float, float]:
            key = (round(sq * 4.0), round(dq * 20.0))
            val = world_cache.get(key)
            if val is None:
                wx, wy, rh, _ = semantics.frenet_to_world(sq, dq)
                val = (wx, wy, rh)
                world_cache[key] = val
            return val

        def _curv_cached(sq: float) -> float:
            key = round(sq * 0.5)
            val = curv_cache.get(key)
            if val is None:
                val = semantics.curvature_at(sq, step_m=7.0)
                curv_cache[key] = val
            return val

        best_traj: PlannedTrajectory | None = None
        best_cost = math.inf
        eff_speed_scale = max(0.35, min(1.25, speed_scale))

        for d_target in unique_ds:
            gap, lead_v, is_static_lead = self._corridor_lead_speed_and_gap(ego, frame.obstacles, d_target, semantics)
            speed_factors = (1.0, 0.72, 0.42) if gap < 48.0 else (1.0, 0.78)
            # 同车道保持时轻度阻尼起点的外漂横向速度，防止 20Hz 重规划追随自身漂移诱发横向振荡
            same_lane = abs(d_target - d0) < 1.35
            dd0_eff = 0.35 * dd0 if same_lane else dd0

            for T in self.horizons_s:
                coeffs = _solve_quintic_lateral(d0, dd0_eff, ddd0, d_target, T)
                n_steps = max(6, round(T / self.sample_dt))
                d_seq = []
                dd_seq = []
                ddd_seq = []
                jerk_accum = 0.0
                for k in range(n_steps + 1):
                    d_t, dd_t, ddd_t = _eval_quintic(coeffs, k * self.sample_dt)
                    d_seq.append(d_t)
                    dd_seq.append(dd_t)
                    ddd_seq.append(ddd_t)
                    jerk_accum += ddd_t * ddd_t * self.sample_dt

                # 提取基础限速剖面到外层循环，避免每个 speed_factor 重复查询数百次道路曲率
                base_v_lims = [
                    self._curve_and_stop_speed_limit(
                        ego, frame, semantics, ego.s + k * self.sample_dt * max(3.0, v0), d_seq[k], curv_cache=curv_cache
                    )
                    * eff_speed_scale
                    for k in range(n_steps + 1)
                ]

                for sf in speed_factors:
                    v_lims = [vl * sf for vl in base_v_lims]

                    st_prof = None
                    if self.use_st_optimizer:
                        st_prof = self.st_optimizer.optimize(
                            ego_s=ego.s,
                            v0=v0,
                            dt=self.sample_dt,
                            n_steps=n_steps,
                            d_by_t=d_seq,
                            v_limit_by_t=v_lims,
                            predictions=predictions,
                            asphalt_mu=ego.asphalt_mu,
                            stop_ds_limit=stop_ds_lim,
                            delta_s_fn=semantics.delta_s,
                        )
                        if not st_prof.feasible:
                            continue

                    pts: list[TrajectoryPoint] = []
                    s_cur = ego.s
                    v_cur = v0
                    solid_crossed = False
                    prev_d = d0

                    for k in range(n_steps + 1):
                        t = k * self.sample_dt
                        d_t, dd_t = d_seq[k], dd_seq[k]
                        if k > 0 and semantics.is_solid_line_crossing(s_cur, prev_d, d_t):
                            solid_crossed = True
                        prev_d = d_t

                        if st_prof is not None:
                            s_cur = ego.s + st_prof.ds_m[k]
                            v_cur = st_prof.speeds_mps[k]
                            acc_cmd = st_prof.accels_mps2[k]
                        else:
                            v_lim = v_lims[k]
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

                        wx, wy, road_h = _frenet_cached(s_cur, d_t)
                        lat_ang_deg = math.degrees(math.atan2(dd_t, max(2.5, v_cur)))
                        hdg = wrap_angle_deg(road_h - lat_ang_deg)
                        curv = _curv_cached(s_cur)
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

                    ok, min_clear = self._check_st_clearance(pts, predictions, semantics)
                    if not ok:
                        continue

                    end_v = pts[-1].speed_mps
                    end_lim = max(1.0, base_v_lims[-1] / max(0.35, eff_speed_scale))
                    min_path_mu = min(
                        semantics.local_mu_at(pts[idx_m].s, pts[idx_m].d, ego.asphalt_mu)
                        for idx_m in range(0, len(pts), 2)
                    )
                    static_block_pen = 0.0
                    if is_static_lead and gap < 165.0:
                        static_block_pen = 95.0 * (1.0 - gap / 165.0)
                    # 低附着路面避免无必要变道，防止在暴雨/冰水对开弯道盲目换入积水带
                    wet_lc_pen = 0.0
                    if abs(d_target - self._preferred_d) > 1.5 and ego.asphalt_mu < 0.72:
                        wet_lc_pen = 10.0 * (0.75 - ego.asphalt_mu)
                    # 变道前检查目标车道后方快速逼近车
                    rear_pen = 0.0
                    if abs(d_target - d0) > 1.5:
                        for pred in predictions:
                            ob = pred.obstacle
                            if ob.is_static:
                                continue
                            ds_r = semantics.delta_s(ego.s, ob.s)
                            if -2.0 <= ds_r <= 34.0 and abs(ob.d - d_target) < 2.3:
                                closing_r = max(0.0, ob.speed_mps - v0)
                                if ds_r < 14.0 + closing_r * 2.0:
                                    rear_pen += 45.0
                    # 加塞威胁车道提前规避激励
                    cutin_pen = 0.0
                    for pred in predictions:
                        if pred.is_cutin_threat and pred.cutin_branch is not None:
                            cut_end_d = pred.cutin_branch[-1].d
                            rel_cut_s = semantics.delta_s(pred.obstacle.s, ego.s)
                            if abs(d_target - cut_end_d) < 2.0 and 0.0 < rel_cut_s < 55.0:
                                cutin_pen += 18.0 * pred.cutin_prob
                    cost = (
                        2.5 * max(0.0, end_lim - end_v)
                        + static_block_pen
                        + rear_pen
                        + cutin_pen
                        + wet_lc_pen
                        + 4.5 / max(0.35, min_clear)
                        + 0.34 * jerk_accum
                        + 0.45 * abs(d_target - self._preferred_d)
                        + 0.08 * abs(d_target)
                        + (14.0 if solid_crossed else 0.0)
                        + 18.0 * max(0.0, 0.85 - min_path_mu)
                    )
                    if abs(residual_d) > 1e-3:
                        cost += 0.35 * abs(d_target - (anchor_lane_d + residual_d))
                    if cost < best_cost:
                        best_cost = cost
                        if frame.traffic_light and frame.traffic_light.phase in ("red", "yellow") and end_v < 2.0:
                            label = "红灯刹停"
                        elif abs(d_target - d0) > 1.8:
                            label = "换道避障"
                        elif st_prof is not None and st_prof.decision == "yield":
                            label = "S-T 礼让加塞"
                        elif end_v < v0 - 2.5:
                            label = "减速跟驰"
                        else:
                            label = "Frenet+ST 巡航"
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

        # 紧急兜底：若全部常规候选受阻，按路面附着缩放安全减速度并平稳拉回可行驶区中心
        d_lo0, d_hi0 = semantics.drivable_bounds_at(ego.s + 15.0)
        d_safe = float(np.clip(d0, d_lo0 + self.ego_half_w + 0.55, d_hi0 - self.ego_half_w - 0.55))
        em_dec = max(2.8, 5.5 * max(0.45, min(1.0, ego.asphalt_mu)))
        pts_em: list[TrajectoryPoint] = []
        s_cur = ego.s
        v_cur = v0
        for k in range(10):
            t = k * 0.2
            if k > 0:
                v_cur = max(0.0, v_cur - em_dec * 0.2)
                s_cur += v_cur * 0.2
            d_k = d0 + (d_safe - d0) * min(1.0, k / 4.0)
            wx, wy, road_h = _frenet_cached(s_cur, d_k)
            pts_em.append(
                TrajectoryPoint(t, wx, wy, s_cur, d_k, v_cur, -em_dec, road_h, _curv_cached(s_cur), 1)
            )
        return PlannedTrajectory(
            points=tuple(pts_em),
            planner_name=self.name,
            cost=999.0,
            behavior_label="紧急制动",
            is_emergency=True,
        )
