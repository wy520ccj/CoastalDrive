"""CoastalDrive 驾驶策略模块（44 维自适应路宽观测 v2，纯 NumPy 运行时，零 PyTorch 依赖）。"""

from ai.observation import (
    LOOKAHEAD_DISTANCES,
    OBS_DIM,
    OBS_VERSION,
    extract_observation_from_raw,
    extract_observation_from_snapshot,
    lane_centers_for_width,
)
from ai.policy_runtime import AIController, MLPPolicyRuntime, save_mlp_weights
from ai.rule_policy import RuleBaselinePolicy

__all__ = [
    "LOOKAHEAD_DISTANCES",
    "OBS_DIM",
    "OBS_VERSION",
    "AIController",
    "CoastalHighwayEnv",
    "MLPPolicyRuntime",
    "RewardConfig",
    "RuleBaselinePolicy",
    "extract_observation_from_raw",
    "extract_observation_from_snapshot",
    "lane_centers_for_width",
    "save_mlp_weights",
]


def __getattr__(name: str):
    if name == "CoastalHighwayEnv":
        from ai.highway_env import CoastalHighwayEnv

        return CoastalHighwayEnv
    if name == "RewardConfig":
        from ai.evolution_scenarios import RewardConfig

        return RewardConfig
    raise AttributeError(name)
