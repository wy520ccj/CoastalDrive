"""CoastalDrive 游戏 AI 车手学院模块（44 维自适应路宽观测 v2，纯 NumPy 运行时，零 PyTorch 依赖）。"""

from ai.highway_env import CoastalHighwayEnv
from ai.observation import (
    LOOKAHEAD_DISTANCES,
    OBS_DIM,
    OBS_VERSION,
    extract_observation_from_raw,
    extract_observation_from_snapshot,
    lane_centers_for_width,
)
from ai.policy_runtime import AIController, MLPPolicyRuntime, apply_coach_command, save_mlp_weights
from ai.rule_policy import RuleBaselinePolicy
from ai.scenarios import (
    AI_CHALLENGES,
    CHALLENGE_BY_ID,
    REWARD_PRESETS,
    SCENARIO_BY_ID,
    SURFACE_BY_ID,
    TRAINING_SCENARIOS,
    RewardConfig,
)

__all__ = [
    "AI_CHALLENGES",
    "CHALLENGE_BY_ID",
    "LOOKAHEAD_DISTANCES",
    "OBS_DIM",
    "OBS_VERSION",
    "REWARD_PRESETS",
    "SCENARIO_BY_ID",
    "SURFACE_BY_ID",
    "TRAINING_SCENARIOS",
    "AIController",
    "CoastalHighwayEnv",
    "MLPPolicyRuntime",
    "RewardConfig",
    "RuleBaselinePolicy",
    "apply_coach_command",
    "extract_observation_from_raw",
    "extract_observation_from_snapshot",
    "lane_centers_for_width",
    "save_mlp_weights",
]
