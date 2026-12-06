"""统一智驾算法插槽协议与模块化装配器（规划器 / 控制器 / 端到端策略同接口热插拔）。"""

from __future__ import annotations

from typing import Protocol

from ads.perception_tracker import KalmanMOTTracker
from ads.scenario import ScenarioSpec
from ads.types import AgentOutput, EgoState, PerceptionFrame, PlannedTrajectory
from ads.world_map import RoadSemantics
from ai.highway_env import action_to_control
from ai.observation import extract_observation_from_raw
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
    """将既有 48 维高速 RuleBaselinePolicy 适配到 ADAgent 契约，用于横向对照基准。"""

    name = "RuleBaseline-48D"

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
        assert self._policy is not None
        if self._sim is not None and hasattr(self._sim, "_raw"):
            obs = extract_observation_from_raw(self._sim._raw, self._sim.road)
        else:
            import numpy as np

            obs = np.zeros(48, dtype=np.float32)
            obs[0] = frame.ego.speed_mps / 50.0
            obs[12] = frame.ego.d / max(1.0, semantics.asphalt_half_width)
            obs[13] = frame.ego.heading_err_rad / 0.5
        act, label = self._policy.predict(obs, dt=dt)
        return AgentOutput(control=action_to_control(act), trajectory=None, debug={"behavior": label})
