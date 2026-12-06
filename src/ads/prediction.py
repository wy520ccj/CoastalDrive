"""交互式多假设轨迹预测器：融合转向灯、刹车灯与卡尔曼横向速度提前识别加塞与急刹威胁。"""

from __future__ import annotations

import math
from dataclasses import dataclass

from ads.perception_tracker import TrackKinematics
from ads.types import EgoState, ObstacleObject, PerceptionFrame
from ads.world_map import RoadSemantics


@dataclass(frozen=True)
class PredictedPoint:
    t_s: float
    x: float
    y: float
    s: float
    d: float
    speed_mps: float


@dataclass(frozen=True)
class PredictedObstacle:
    """单个障碍物的多假设未来轨迹预测（支持名义轨迹 + 加塞切入假设轨迹）。"""

    obstacle: ObstacleObject
    nominal: tuple[PredictedPoint, ...]
    cutin_branch: tuple[PredictedPoint, ...] | None = None
    cutin_prob: float = 0.0
    is_hard_braking: bool = False
    is_cutin_threat: bool = False


class InteractiveTrajectoryPredictor:
    """基于物理运动学 + 灯光语义 + 横向速度的交互轨迹预测器。"""

    def __init__(self, *, horizon_s: float = 3.4, dt_s: float = 0.2) -> None:
        self.horizon_s = float(horizon_s)
        self.dt_s = float(dt_s)

    def _estimate_cutin_prob(
        self,
        ego: EgoState,
        ob: ObstacleObject,
        vd: float,
        semantics: RoadSemantics,
    ) -> tuple[float, float]:
        """评估邻车切入自车所在车道（或目标相邻车道）的概率与预测切入目标横向坐标。"""
        if ob.is_static or ob.kind in ("pedestrian", "cyclist", "cross_vehicle") or len(semantics.lane_centers) < 2:
            return 0.0, ob.d
        ds = semantics.delta_s(ob.s, ego.s)
        dd_to_ego = ego.d - ob.d
        if ds < -6.0 or ds > 95.0 or abs(dd_to_ego) < 1.3 or abs(dd_to_ego) > 6.5:
            return 0.0, ob.d

        dir_to_ego = 1.0 if dd_to_ego > 0.0 else -1.0
        prob = 0.0
        # 1. 转向灯明确指向自车方向（signal < 0 左转减 d，signal > 0 右转增 d）
        if ob.signal != 0 and (ob.signal * dir_to_ego) > 0.0:
            prob += 0.52
        # 2. 卡尔曼/几何横向速度明显朝自车靠拢
        toward_vd = vd * dir_to_ego
        if toward_vd > 0.28:
            prob += min(0.55, (toward_vd - 0.20) * 0.42)
        # 3. 已偏离本车道中心朝自车边界逼近
        near_lane_d = semantics.lane_centers[semantics.nearest_lane_index(ob.d)]
        drift_toward = (ob.d - near_lane_d) * dir_to_ego
        if drift_toward > 0.48:
            prob += min(0.35, (drift_toward - 0.40) * 0.35)

        prob = max(0.0, min(1.0, prob))
        target_d = semantics.lane_centers[semantics.nearest_lane_index(ego.d)]
        return prob, target_d

    def predict(
        self,
        frame: PerceptionFrame,
        semantics: RoadSemantics,
        track_kinematics: dict[int, TrackKinematics] | None = None,
    ) -> tuple[PredictedObstacle, ...]:
        ego = frame.ego
        n_steps = max(2, round(self.horizon_s / self.dt_s))
        kin_map = track_kinematics or {}
        out: list[PredictedObstacle] = []

        for ob in frame.obstacles:
            if ob.is_static:
                pts = tuple(
                    PredictedPoint(round(k * self.dt_s, 2), ob.x, ob.y, ob.s, ob.d, 0.0)
                    for k in range(n_steps + 1)
                )
                out.append(PredictedObstacle(obstacle=ob, nominal=pts))
                continue

            kin = kin_map.get(ob.obj_id)
            if kin is not None:
                vs0 = max(0.0, kin.vs)
                vd0 = kin.vd
                acc_est = kin.accel_s
            else:
                road_h = semantics.heading_at(ob.s)
                hdg_err = math.radians(((ob.heading_deg - road_h) + 180.0) % 360.0 - 180.0)
                vs0 = max(0.0, ob.speed_mps * math.cos(hdg_err))
                vd0 = -ob.speed_mps * math.sin(hdg_err)
                acc_est = 0.0

            is_hard_braking = bool(ob.braking or ob.hazards or acc_est < -2.6)
            if ob.braking or ob.hazards:
                acc_pred = min(acc_est, -4.8)
            elif acc_est < -1.2:
                acc_pred = max(-5.5, acc_est)
            else:
                acc_pred = 0.0

            cutin_prob, cutin_target_d = self._estimate_cutin_prob(ego, ob, vd0, semantics)
            is_cutin_threat = cutin_prob >= 0.35

            # 名义轨迹：横穿目标（行人/非机动车/路口横向车）保持恒定横穿速度直至离路，常规车带横向衰减与制动外推
            is_crossing = ob.kind in ("pedestrian", "cyclist", "cross_vehicle")
            nom_pts: list[PredictedPoint] = []
            s_cur, d_cur, v_cur = ob.s, ob.d, (0.0 if is_crossing else vs0)
            vd_cur = 0.0 if (is_crossing and abs(vd0) < 0.25 and ob.speed_mps < 0.25) else vd0
            d_lo, d_hi = semantics.drivable_bounds_at(ob.s)
            for k in range(n_steps + 1):
                t = k * self.dt_s
                if k > 0:
                    if is_crossing:
                        d_cur = max(d_lo - 5.0, min(d_hi + 5.0, d_cur + vd_cur * self.dt_s))
                    else:
                        v_cur = max(0.0, v_cur + acc_pred * self.dt_s)
                        s_cur += v_cur * self.dt_s
                        d_cur = max(d_lo + 0.8, min(d_hi - 0.8, d_cur + vd_cur * self.dt_s))
                        vd_cur *= 0.86
                wx, wy, _, _ = semantics.frenet_to_world(s_cur, d_cur)
                nom_pts.append(PredictedPoint(round(t, 2), wx, wy, s_cur, d_cur, 0.0 if is_crossing else v_cur))

            # 若识别到较高加塞概率，补充切入自车道的防御性假设分支（1.6s 平滑切入）
            cut_pts: list[PredictedPoint] | None = None
            if is_cutin_threat:
                cut_pts = []
                s_c, v_c = ob.s, vs0
                merge_T = 1.6
                for k in range(n_steps + 1):
                    t = k * self.dt_s
                    if k > 0:
                        v_c = max(0.0, v_c + acc_pred * self.dt_s)
                        s_c += v_c * self.dt_s
                    u = min(1.0, t / merge_T)
                    smooth = u * u * (3.0 - 2.0 * u)
                    d_c = ob.d + (cutin_target_d - ob.d) * smooth
                    wx, wy, _, _ = semantics.frenet_to_world(s_c, d_c)
                    cut_pts.append(PredictedPoint(round(t, 2), wx, wy, s_c, d_c, v_c))

            out.append(
                PredictedObstacle(
                    obstacle=ob,
                    nominal=tuple(nom_pts),
                    cutin_branch=tuple(cut_pts) if cut_pts is not None else None,
                    cutin_prob=round(cutin_prob, 2),
                    is_hard_braking=is_hard_braking,
                    is_cutin_threat=is_cutin_threat,
                )
            )
        return tuple(out)
