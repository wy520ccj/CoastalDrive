"""CoastalDrive 强化学习与自动驾驶模块（纯 NumPy 运行时，零 PyTorch 依赖）。"""

from ai.highway_env import CoastalHighwayEnv
from ai.observation import (
    LANE_CENTERS,
    LOOKAHEAD_DISTANCES,
    OBS_DIM,
    extract_observation_from_raw,
    extract_observation_from_snapshot,
)
from ai.policy_runtime import AIController, MLPPolicyRuntime, save_mlp_weights
from ai.rule_policy import RuleBaselinePolicy
from ai.scenarios import (
    CURRICULUM_STAGES,
    LICENSE_EXAM_SUITE,
    REWARD_PRESETS,
    SCENARIO_BY_ID,
    SURFACE_BY_ID,
    TRAINING_SCENARIOS,
    RewardConfig,
)

__all__ = [
    "CURRICULUM_STAGES",
    "LANE_CENTERS",
    "LICENSE_EXAM_SUITE",
    "LOOKAHEAD_DISTANCES",
    "OBS_DIM",
    "REWARD_PRESETS",
    "SCENARIO_BY_ID",
    "SURFACE_BY_ID",
    "TRAINING_SCENARIOS",
    "AIController",
    "CoastalHighwayEnv",
    "MLPPolicyRuntime",
    "RewardConfig",
    "RuleBaselinePolicy",
    "extract_observation_from_raw",
    "extract_observation_from_snapshot",
    "save_mlp_weights",
]
