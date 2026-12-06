"""多目标卡尔曼追踪器（Kalman MOT）：噪声平滑、横向变道速度估计与短时遮挡航迹保持。"""

from __future__ import annotations

import math
from dataclasses import dataclass, replace

import numpy as np

from ads.types import ObstacleObject, PerceptionFrame
from ads.world_map import RoadSemantics


@dataclass(frozen=True)
class TrackKinematics:
    """单个动态目标经过卡尔曼滤波后的运动学估计与追踪置信度。"""

    obj_id: int
    s: float
    d: float
    vs: float
    vd: float
    accel_s: float
    confidence: float
    age_steps: int
    coast_steps: int


class _KalmanTrack:
    """四维 Frenet 恒速卡尔曼航迹 x = [s, d, vs, vd]^T。"""

    def __init__(self, ob: ObstacleObject, road_hdg_deg: float) -> None:
        self.obj_id = ob.obj_id
        self.last_obs = ob
        hdg_err = math.radians(((ob.heading_deg - road_hdg_deg) + 180.0) % 360.0 - 180.0)
        vs0 = float(ob.speed_mps) * math.cos(hdg_err)
        # CoastalDrive 中 d 向右为正、heading 向左为正，故横向速度 vd = -v * sin(hdg_err)
        vd0 = -float(ob.speed_mps) * math.sin(hdg_err)
        self.x = np.array([ob.s, ob.d, vs0, vd0], dtype=np.float64)
        self.P = np.diag([1.0, 0.35, 3.0, 1.2]).astype(np.float64)
        self.prev_vs = vs0
        self.accel_s = 0.0
        self.confidence = 1.0
        self.age_steps = 1
        self.coast_steps = 0

    def predict(self, dt: float) -> None:
        F = np.array(
            [
                [1.0, 0.0, dt, 0.0],
                [0.0, 1.0, 0.0, dt],
                [0.0, 0.0, 1.0, 0.0],
                [0.0, 0.0, 0.0, 1.0],
            ],
            dtype=np.float64,
        )
        # 过程噪声：允许车辆纵横向机动（急刹与变道）
        q_s = 12.0
        q_d = 3.2
        dt2 = dt * dt
        dt3 = dt2 * dt
        dt4 = dt2 * dt2
        Q = np.array(
            [
                [0.25 * dt4 * q_s, 0.0, 0.5 * dt3 * q_s, 0.0],
                [0.0, 0.25 * dt4 * q_d, 0.0, 0.5 * dt3 * q_d],
                [0.5 * dt3 * q_s, 0.0, dt2 * q_s, 0.0],
                [0.0, 0.5 * dt3 * q_d, 0.0, dt2 * q_d],
            ],
            dtype=np.float64,
        )
        self.x = F @ self.x
        self.P = F @ self.P @ F.T + Q
        self.coast_steps += 1
        self.confidence *= 0.88

    def update(self, ob: ObstacleObject, road_hdg_deg: float, dt: float, semantics: RoadSemantics) -> None:
        hdg_err = math.radians(((ob.heading_deg - road_hdg_deg) + 180.0) % 360.0 - 180.0)
        vs_meas = float(ob.speed_mps) * math.cos(hdg_err)
        vd_meas = -float(ob.speed_mps) * math.sin(hdg_err)
        is_crossing = ob.kind in ("pedestrian", "cyclist", "cross_vehicle")

        # 闭环赛道对纵向新息做环长折返，避免终点线跨零跳变
        y = np.array(
            [
                semantics.delta_s(ob.s, float(self.x[0])),
                ob.d - float(self.x[1]),
                vs_meas - float(self.x[2]),
                vd_meas - float(self.x[3]),
            ],
            dtype=np.float64,
        )
        # 横穿目标直接以较紧方差观测横向速度 vd，普通车辆则给予较宽方差以抑制航向噪声
        r_vd = 0.40 if is_crossing else 1.80
        R = np.diag([0.28, 0.16, 0.65, r_vd]).astype(np.float64)
        S = self.P + R
        K = np.linalg.solve(S.T, self.P.T).T
        self.x = self.x + K @ y
        if semantics.is_closed and semantics.length > 1.0:
            self.x[0] = float(self.x[0]) % semantics.length
        I_K = np.eye(4, dtype=np.float64) - K
        # Joseph 形式协方差更新，保证数值正定
        self.P = I_K @ self.P @ I_K.T + K @ R @ K.T

        raw_acc = (float(self.x[2]) - self.prev_vs) / max(0.02, dt)
        self.accel_s = 0.65 * self.accel_s + 0.35 * float(np.clip(raw_acc, -9.0, 5.0))
        self.prev_vs = float(self.x[2])
        self.last_obs = ob
        self.age_steps += 1
        self.coast_steps = 0
        self.confidence = min(1.0, self.confidence + 0.25)

    def to_obstacle(self, semantics: RoadSemantics) -> ObstacleObject:
        s_est = float(self.x[0])
        d_est = float(self.x[1])
        is_crossing = self.last_obs.kind in ("pedestrian", "cyclist", "cross_vehicle")
        vs_est = 0.0 if is_crossing else max(0.0, float(self.x[2]))
        vd_est = float(self.x[3])
        wx, wy, road_h, _ = semantics.frenet_to_world(s_est, d_est)
        spd = math.hypot(vs_est, vd_est)
        if spd > 0.35:
            lat_deg = math.degrees(math.atan2(vd_est, vs_est))
            hdg = ((road_h - lat_deg) + 180.0) % 360.0 - 180.0
        else:
            hdg = self.last_obs.heading_deg
        rad = math.radians(hdg)
        vx = -math.sin(rad) * spd
        vy = math.cos(rad) * spd
        return replace(
            self.last_obs,
            x=wx,
            y=wy,
            s=s_est,
            d=d_est,
            vx=vx,
            vy=vy,
            speed_mps=spd,
            heading_deg=hdg,
        )

    def kinematics(self) -> TrackKinematics:
        return TrackKinematics(
            obj_id=self.obj_id,
            s=float(self.x[0]),
            d=float(self.x[1]),
            vs=float(self.x[2]),
            vd=float(self.x[3]),
            accel_s=float(self.accel_s),
            confidence=float(self.confidence),
            age_steps=self.age_steps,
            coast_steps=self.coast_steps,
        )


class KalmanMOTTracker:
    """面向有噪/遮挡/漏检传感器的轻量多目标卡尔曼追踪器。"""

    def __init__(self, *, max_coast_steps: int = 10, gate_ds_m: float = 8.5, gate_dd_m: float = 2.6) -> None:
        self.max_coast_steps = max(0, int(max_coast_steps))
        self.gate_ds_m = float(gate_ds_m)
        self.gate_dd_m = float(gate_dd_m)
        self._tracks: dict[int, _KalmanTrack] = {}
        self._last_time_s: float | None = None

    def reset(self) -> None:
        self._tracks.clear()
        self._last_time_s = None

    def update(
        self, frame: PerceptionFrame, semantics: RoadSemantics, dt_fallback: float = 0.05
    ) -> tuple[PerceptionFrame, dict[int, TrackKinematics]]:
        dt = dt_fallback if self._last_time_s is None else max(0.01, min(0.25, frame.ego.time_s - self._last_time_s))
        self._last_time_s = frame.ego.time_s

        # 1. 所有现存动态航迹前向预测一步
        for tr in self._tracks.values():
            tr.predict(dt)

        static_obs: list[ObstacleObject] = []
        dyn_obs: list[ObstacleObject] = []
        for ob in frame.obstacles:
            if ob.is_static:
                static_obs.append(ob)
            else:
                dyn_obs.append(ob)

        # 2. 目标关联：优先按 obj_id 精确匹配，其次按 (ds, dd) 门限最近邻匹配
        matched_track_ids: set[int] = set()
        unmatched_obs: list[ObstacleObject] = []
        for ob in dyn_obs:
            road_h = semantics.heading_at(ob.s)
            tr = self._tracks.get(ob.obj_id)
            if (
                tr is not None
                and ob.obj_id not in matched_track_ids
                and abs(semantics.delta_s(ob.s, float(tr.x[0]))) < self.gate_ds_m
                and abs(ob.d - float(tr.x[1])) < self.gate_dd_m
            ):
                tr.update(ob, road_h, dt, semantics)
                matched_track_ids.add(ob.obj_id)
            else:
                unmatched_obs.append(ob)

        for ob in unmatched_obs:
            road_h = semantics.heading_at(ob.s)
            best_tid: int | None = None
            best_cost = math.inf
            for tid, tr in self._tracks.items():
                if tid in matched_track_ids:
                    continue
                ds = abs(semantics.delta_s(ob.s, float(tr.x[0])))
                dd = abs(ob.d - float(tr.x[1]))
                if ds < self.gate_ds_m and dd < self.gate_dd_m:
                    cost = ds + 2.5 * dd
                    if cost < best_cost:
                        best_cost = cost
                        best_tid = tid
            if best_tid is not None:
                self._tracks[best_tid].update(ob, road_h, dt, semantics)
                matched_track_ids.add(best_tid)
            else:
                self._tracks[ob.obj_id] = _KalmanTrack(ob, road_h)
                matched_track_ids.add(ob.obj_id)

        # 3. 清理超时失跟或距离过远的航迹，保留短时遮挡外推目标
        ego_s = frame.ego.s
        expired = [
            tid
            for tid, tr in self._tracks.items()
            if tr.coast_steps > self.max_coast_steps or abs(semantics.delta_s(float(tr.x[0]), ego_s)) > 190.0
        ]
        for tid in expired:
            del self._tracks[tid]

        filtered_obs: list[ObstacleObject] = list(static_obs)
        kin_map: dict[int, TrackKinematics] = {}
        for tid, tr in self._tracks.items():
            # 仅对近期观测或处于自车前方危险区的遮挡航迹继续外推
            rel_s = semantics.delta_s(float(tr.x[0]), ego_s)
            if tr.coast_steps == 0 or (tr.age_steps >= 2 and -10.0 <= rel_s <= 130.0):
                filtered_obs.append(tr.to_obstacle(semantics))
                kin_map[tid] = tr.kinematics()

        new_frame = replace(frame, obstacles=tuple(filtered_obs))
        return new_frame, kin_map
