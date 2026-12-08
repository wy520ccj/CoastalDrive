"""统一智驾算法插槽协议与模块化装配器（规划器 / 控制器 / 端到端策略同接口热插拔）。"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Protocol

import numpy as np

from ads.perception_tracker import KalmanMOTTracker
from ads.scenario import ScenarioSpec
from ads.types import AgentOutput, EgoState, PerceptionFrame, PlannedTrajectory
from ads.world_map import RoadSemantics, wrap_angle_deg
from ai.observation import OBS_DIM, extract_observation_from_raw
from ai.rule_policy import RuleBaselinePolicy
from vehicle_state import Control


class TrajectoryPlanner(Protocol):
    name: str

    def reset(self, scenario: ScenarioSpec, semantics: RoadSemantics) -> None: ...

    def plan(self, frame: PerceptionFrame, semantics: RoadSemantics) -> PlannedTrajectory: ...


class TrajectoryController(Protocol):
    name: str

    def reset(self, vehicle_config) -> None: ...

    def compute(self, ego: EgoState, trajectory: PlannedTrajectory, dt: float) -> Control: ...


class ADAgent(Protocol):
    name: str

    def reset(self, scenario: ScenarioSpec, semantics: RoadSemantics, vehicle_config) -> None: ...

    def step(self, frame: PerceptionFrame, semantics: RoadSemantics, dt: float) -> AgentOutput: ...


class ModularADAgent:
    """标准工业界分层智驾栈：可选 Kalman MOT 追踪 + 任意规划器 + 任意轨迹跟踪控制器。"""

    def __init__(
        self,
        planner: TrajectoryPlanner,
        controller: TrajectoryController,
        *,
        name: str | None = None,
        use_tracker: bool = True,
    ) -> None:
        self.planner = planner
        self.controller = controller
        self.name = name or f"{planner.name}+{controller.name}"
        self.tracker = KalmanMOTTracker() if use_tracker else None

    def reset(self, scenario: ScenarioSpec, semantics: RoadSemantics, vehicle_config) -> None:
        if self.tracker is not None:
            self.tracker.reset()
        self.planner.reset(scenario, semantics)
        self.controller.reset(vehicle_config)

    def step(self, frame: PerceptionFrame, semantics: RoadSemantics, dt: float) -> AgentOutput:
        eff_frame = frame
        kin_map = None
        if self.tracker is not None:
            eff_frame, kin_map = self.tracker.update(frame, semantics, dt_fallback=dt)
        if kin_map is not None and hasattr(self.planner, "predictor"):
            traj = self.planner.plan(eff_frame, semantics, track_kinematics=kin_map)  # type: ignore[call-arg]
        else:
            traj = self.planner.plan(eff_frame, semantics)
        ctrl = self.controller.compute(eff_frame.ego, traj, dt)
        preds = getattr(self.planner, "last_predictions", ())
        return AgentOutput(
            control=ctrl,
            trajectory=traj,
            debug={
                "behavior": traj.behavior_label,
                "plan_cost": round(float(traj.cost), 3),
                "is_emergency": traj.is_emergency,
                "target_speed_mps": round(traj.points[min(2, len(traj.points) - 1)].speed_mps, 2) if traj.points else 0.0,
                "predictions": preds,
            },
        )


class DomainAdaptiveModularAgent:
    """按场景目标自动切换道路 Frenet+ST 规划器或泊车 Hybrid A* 规划器的统一全能分层栈。"""

    def __init__(
        self,
        controller: TrajectoryController,
        *,
        name: str | None = None,
        use_tracker: bool = True,
        use_st_optimizer: bool = True,
    ) -> None:
        from ads.planners.frenet_lattice import FrenetLatticePlanner
        from ads.planners.hybrid_astar import HybridAStarPlanner

        self.road_planner = FrenetLatticePlanner(use_st_optimizer=use_st_optimizer)
        self.park_planner = HybridAStarPlanner()
        self.controller = controller
        self.tracker = KalmanMOTTracker() if use_tracker else None
        self._active_planner: TrajectoryPlanner = self.road_planner
        self.name = name or f"ADS-{controller.name}"

    def reset(self, scenario: ScenarioSpec, semantics: RoadSemantics, vehicle_config) -> None:
        if self.tracker is not None:
            self.tracker.reset()
        self._active_planner = self.park_planner if scenario.goal.kind == "parking_slot" else self.road_planner
        self._active_planner.reset(scenario, semantics)
        self.controller.reset(vehicle_config)

    def step(self, frame: PerceptionFrame, semantics: RoadSemantics, dt: float) -> AgentOutput:
        eff_frame = frame
        kin_map = None
        if self.tracker is not None and self._active_planner is self.road_planner:
            eff_frame, kin_map = self.tracker.update(frame, semantics, dt_fallback=dt)
        if kin_map is not None and self._active_planner is self.road_planner:
            traj = self.road_planner.plan(eff_frame, semantics, track_kinematics=kin_map)
        else:
            traj = self._active_planner.plan(eff_frame, semantics)
        ctrl = self.controller.compute(eff_frame.ego, traj, dt)
        preds = getattr(self._active_planner, "last_predictions", ())
        return AgentOutput(
            control=ctrl,
            trajectory=traj,
            debug={
                "planner": self._active_planner.name,
                "behavior": traj.behavior_label,
                "is_emergency": traj.is_emergency,
                "predictions": preds,
            },
        )


class RuleBaselineAdapter:
    """将既有 44 维高速 RuleBaselinePolicy 适配到 ADAgent 契约，用于横向对照基准。"""

    name = f"RuleBaseline-{OBS_DIM}D"

    def __init__(self) -> None:
        self._policy: RuleBaselinePolicy | None = None
        self._sim = None

    def bind_sim(self, sim) -> None:
        self._sim = sim

    def reset(self, scenario: ScenarioSpec, semantics: RoadSemantics, vehicle_config) -> None:
        del semantics
        self._policy = RuleBaselinePolicy(
            cruise_speed_mps=min(35.0, scenario.speed_limit_mps),
            vehicle_config=vehicle_config,
            allow_lane_changes=len(scenario.lane_centers) >= 2 and scenario.traffic_count > 0,
        )

    def step(self, frame: PerceptionFrame, semantics: RoadSemantics, dt: float) -> AgentOutput:
        from driving_systems.runtime import action_to_control

        if self._sim is None:
            raise RuntimeError("RuleBaselineAdapter 尚未绑定仿真")
        if self._policy is None:
            raise RuntimeError("RuleBaselineAdapter 尚未 reset")
        obs = extract_observation_from_raw(self._sim._raw, self._sim.road, asphalt_mu=self._sim.asphalt_mu)
        act, label = self._policy.predict(obs, dt=dt)
        return AgentOutput(control=action_to_control(act), trajectory=None, debug={"behavior": label})


VECTOR_OBS_DIM = 72
EGO_COMPACT_DIM = 16


def encode_ego_compact(frame: PerceptionFrame, spec: ScenarioSpec, semantics: RoadSemantics) -> np.ndarray:
    ego = frame.ego
    out = np.zeros(EGO_COMPACT_DIM, dtype=np.float32)
    out[0] = float(np.clip(ego.speed_mps / 40.0, -2.0, 2.0))
    out[1] = float(np.clip(ego.accel_mps2 / 10.0, -2.0, 2.0))
    out[2] = float(np.clip(ego.lat_accel_mps2 / 12.0, -2.0, 2.0))
    out[3] = float(np.clip(ego.yaw_rate_radps / 1.5, -2.0, 2.0))
    out[4] = float(np.clip(ego.sideslip_rad / 0.35, -2.0, 2.0))
    out[5] = float(np.clip(ego.steering_deg / 30.0, -2.0, 2.0))
    out[6] = float(ego.asphalt_mu)
    out[7] = 1.0 if ego.on_asphalt else 0.0
    out[8] = float(np.clip(ego.d / max(1.0, semantics.asphalt_half_width), -2.0, 2.0))
    out[9] = float(np.clip(ego.heading_err_rad / 0.6, -2.0, 2.0))
    out[10] = float(np.clip(frame.speed_limit_mps / 40.0, 0.0, 2.0))
    out[11] = float(np.clip(ego.road_grade_tan / 0.15, -2.0, 2.0))
    out[12] = float(np.clip((spec.goal.target_s - ego.s) / 500.0, -1.0, 3.0))
    out[13] = float(np.clip(spec.goal.target_d / 6.75, -2.0, 2.0))
    if frame.traffic_light is not None:
        out[14] = 1.0 if frame.traffic_light.phase in ("red", "yellow") else -1.0
        out[15] = float(np.clip((frame.traffic_light.s_stop_line - ego.s) / 150.0, -1.0, 2.0))
    return out


def encode_vector_obs(frame: PerceptionFrame, spec: ScenarioSpec, semantics: RoadSemantics) -> np.ndarray:
    """将 PerceptionFrame 编码为 72 维归一化向量（覆盖自车、路网、信号灯、目标与最近 6 个动/静态障碍）。"""
    obs = np.zeros(VECTOR_OBS_DIM, dtype=np.float32)
    obs[0:16] = encode_ego_compact(frame, spec, semantics)

    ego = frame.ego
    d_lo, d_hi = semantics.drivable_bounds_at(ego.s + 25.0)
    obs[16] = float(np.clip(d_lo / 6.75, -2.0, 2.0))
    obs[17] = float(np.clip(d_hi / 6.75, -2.0, 2.0))
    for i, curv in enumerate(frame.curvatures[:5]):
        obs[18 + i] = float(np.clip(curv * 50.0, -4.0, 4.0))
    for i, lhdg in enumerate(frame.lookahead_headings_rad[:5]):
        obs[23 + i] = float(np.clip(lhdg / 0.5, -4.0, 4.0))

    obs[28] = 1.0 if ego.abs_active else 0.0
    obs[29] = 1.0 if ego.tcs_active else 0.0
    obs[30] = 1.0 if ego.esc_active else 0.0
    obs[31] = float(ego.throttle)
    obs[32] = float(ego.brake)
    obs[33] = float(len(frame.open_lanes)) / 3.0
    obs[34] = float(np.clip(wrap_angle_deg(ego.heading_deg - spec.goal.target_heading_deg) / 90.0, -2.0, 2.0))
    obs[35] = 1.0 if spec.goal.kind == "parking_slot" else 0.0

    # 按距自车欧氏距离选取最近的 6 个动/静态障碍物
    ranked = sorted(
        frame.obstacles,
        key=lambda o: math.hypot(o.x - ego.x, o.y - ego.y),
    )[:6]
    for slot in range(6):
        base = 36 + slot * 6
        if slot >= len(ranked):
            obs[base + 0] = 1.0
            continue
        ob = ranked[slot]
        ds = semantics.delta_s(ob.s, ego.s)
        dd = ob.d - ego.d
        is_crossing = ob.kind in ("pedestrian", "cyclist", "cross_vehicle")
        ob_vs = 0.0 if (ob.is_static or is_crossing) else ob.speed_mps
        obs[base + 0] = float(np.clip(ds / 140.0, -1.0, 1.0))
        obs[base + 1] = float(np.clip(dd / 9.0, -2.0, 2.0))
        obs[base + 2] = float(np.clip((ob_vs - ego.speed_mps) / 40.0, -2.0, 2.0))
        obs[base + 3] = float(np.clip(ob.half_width / 2.0, 0.0, 2.0))
        obs[base + 4] = float(np.clip(ob.half_length / 4.0, 0.0, 2.0))
        obs[base + 5] = 1.0 if (ob.is_static or is_crossing or ob.braking or ob.hazards) else 0.0
    return np.clip(obs, -5.0, 5.0)


class NumpyMLPModel:
    """零 PyTorch 依赖的两层 MLP 推理器（支持 Tanh/ReLU 隐层与线性/Tanh 输出），兼容 SB3 .predict() 契约。"""

    def __init__(
        self,
        w1: np.ndarray,
        b1: np.ndarray,
        w2: np.ndarray,
        b2: np.ndarray,
        w3: np.ndarray,
        b3: np.ndarray,
        *,
        squash_output: bool = True,
        hidden_act: str = "tanh",
        obs_mean: np.ndarray | None = None,
        obs_std: np.ndarray | None = None,
        obs_clip: float | None = None,
        obs_count: float | None = None,
    ) -> None:
        self.w1 = np.asarray(w1, dtype=np.float32)
        self.b1 = np.asarray(b1, dtype=np.float32)
        self.w2 = np.asarray(w2, dtype=np.float32)
        self.b2 = np.asarray(b2, dtype=np.float32)
        self.w3 = np.asarray(w3, dtype=np.float32)
        self.b3 = np.asarray(b3, dtype=np.float32)
        if type(squash_output) is not bool or hidden_act not in ("tanh", "relu"):
            raise ValueError("MLP 激活函数无效")
        self.squash_output = squash_output
        self.hidden_act = hidden_act
        self.obs_mean = obs_mean
        self.obs_std = obs_std
        self.obs_clip = obs_clip
        self.obs_count = obs_count

    @classmethod
    def random_init(
        cls,
        obs_dim: int,
        act_dim: int = 2,
        hidden: int = 64,
        seed: int = 0,
        *,
        squash_output: bool = True,
        hidden_act: str = "tanh",
    ) -> NumpyMLPModel:
        rng = np.random.default_rng(seed)
        return cls(
            w1=rng.normal(0.0, 1.0 / np.sqrt(obs_dim), (hidden, obs_dim)).astype(np.float32),
            b1=np.zeros(hidden, dtype=np.float32),
            w2=rng.normal(0.0, 1.0 / np.sqrt(hidden), (hidden, hidden)).astype(np.float32),
            b2=np.zeros(hidden, dtype=np.float32),
            w3=rng.normal(0.0, 0.05, (act_dim, hidden)).astype(np.float32),
            b3=np.zeros(act_dim, dtype=np.float32),
            squash_output=squash_output,
            hidden_act=hidden_act,
        )

    def predict(self, obs: np.ndarray, deterministic: bool = True) -> tuple[np.ndarray, None]:
        del deterministic
        x = np.asarray(obs, dtype=np.float32).reshape(-1)
        if self.obs_mean is not None:
            x = (x - self.obs_mean) / self.obs_std
            if self.obs_clip is not None:
                x = np.clip(x, -self.obs_clip, self.obs_clip)
        z1 = self.w1 @ x + self.b1
        h1 = np.maximum(0.0, z1) if self.hidden_act == "relu" else np.tanh(z1)
        z2 = self.w2 @ h1 + self.b2
        h2 = np.maximum(0.0, z2) if self.hidden_act == "relu" else np.tanh(z2)
        z3 = self.w3 @ h2 + self.b3
        out = np.tanh(z3) if self.squash_output else z3
        return np.clip(out, -1.0, 1.0), None

    def to_flat(self) -> np.ndarray:
        return np.concatenate([p.ravel() for p in (self.w1, self.b1, self.w2, self.b2, self.w3, self.b3)])

    def load_flat(self, flat: np.ndarray) -> NumpyMLPModel:
        shapes = [p.shape for p in (self.w1, self.b1, self.w2, self.b2, self.w3, self.b3)]
        arrs = []
        off = 0
        for sh in shapes:
            sz = int(np.prod(sh))
            arrs.append(flat[off : off + sz].reshape(sh).astype(np.float32))
            off += sz
        return NumpyMLPModel(
            *arrs, squash_output=self.squash_output, hidden_act=self.hidden_act,
            obs_mean=self.obs_mean, obs_std=self.obs_std, obs_clip=self.obs_clip, obs_count=self.obs_count,
        )

    def save_npz(self, path: Path, meta: dict | None = None) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        meta_out = dict(meta or {})
        meta_out["squash_output"] = self.squash_output
        meta_out["hidden_act"] = self.hidden_act
        meta_out["obs_clip"] = self.obs_clip
        meta_out["obs_count"] = self.obs_count
        np.savez(
            path,
            w1=self.w1,
            b1=self.b1,
            w2=self.w2,
            b2=self.b2,
            w3=self.w3,
            b3=self.b3,
            **({"obs_mean": self.obs_mean, "obs_std": self.obs_std} if self.obs_mean is not None else {}),
            meta_json=np.array(json.dumps(meta_out, ensure_ascii=False)),
        )

    @classmethod
    def from_arrays(cls, data) -> tuple[NumpyMLPModel, dict]:
        meta = json.loads(str(data["meta_json"].item())) if "meta_json" in data else {}
        if not isinstance(meta, dict):
            raise TypeError("MLP 权重清单须为对象")
        return cls(
            data["w1"], data["b1"], data["w2"], data["b2"], data["w3"], data["b3"],
            squash_output=meta.get("squash_output", True),
            hidden_act=meta.get("hidden_act", "tanh"),
            obs_mean=data.get("obs_mean"), obs_std=data.get("obs_std"),
            obs_clip=meta.get("obs_clip"), obs_count=meta.get("obs_count"),
        ), meta

    @classmethod
    def load_npz(cls, path: Path) -> tuple[NumpyMLPModel, dict]:
        with np.load(path, allow_pickle=False) as data:
            return cls.from_arrays(data)
