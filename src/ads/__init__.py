"""CoastalDrive 智能驾驶仿真与训练平台（ADS Platform）。"""

from ads.controllers import LateralMPCController, PurePursuitTracker
from ads.controllers.stanley import StanleyTracker
from ads.evaluator import EpisodeMetrics, run_benchmark_suite, run_episode
from ads.perception import SensorConfig, SensorModel
from ads.planners import FrenetLatticePlanner, HybridAStarPlanner
from ads.scenario import ADSWorld, ScenarioSpec, load_scenario_catalog
from ads.stack import ADAgent, DomainAdaptiveModularAgent, ModularADAgent, RuleBaselineAdapter
from ads.types import (
    AgentOutput,
    EgoState,
    GoalSpec,
    ObstacleObject,
    PerceptionFrame,
    PlannedTrajectory,
    SurfaceZoneSpec,
    TrafficLightState,
    TrajectoryPoint,
    WorldTruth,
)
from ads.world_map import RoadSemantics

__all__ = [
    "ADAgent",
    "ADSUniversalGymEnv",
    "ADSWorld",
    "AgentOutput",
    "DomainAdaptiveModularAgent",
    "EgoState",
    "EpisodeMetrics",
    "FrenetLatticePlanner",
    "GoalSpec",
    "HybridAStarPlanner",
    "LateralMPCController",
    "LearnedPolicyADAgent",
    "ModularADAgent",
    "ObstacleObject",
    "PerceptionFrame",
    "PlannedTrajectory",
    "PurePursuitTracker",
    "RoadSemantics",
    "RuleBaselineAdapter",
    "ScenarioSpec",
    "SensorConfig",
    "SensorModel",
    "StanleyTracker",
    "SurfaceZoneSpec",
    "TrafficLightState",
    "TrajectoryPoint",
    "WorldTruth",
    "load_scenario_catalog",
    "run_benchmark_suite",
    "run_episode",
]


def __getattr__(name: str):
    if name in ("ADSUniversalGymEnv", "LearnedPolicyADAgent"):
        from ads.gym_env import ADSUniversalGymEnv, LearnedPolicyADAgent

        return {"ADSUniversalGymEnv": ADSUniversalGymEnv, "LearnedPolicyADAgent": LearnedPolicyADAgent}[name]
    raise AttributeError(name)
