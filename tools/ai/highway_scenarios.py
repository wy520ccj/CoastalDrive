"""高速驾驶训练课程和可复现的评估口径。"""

from __future__ import annotations

import math
import time
from collections import Counter
from dataclasses import dataclass

import numpy as np

from ai.highway_env import CoastalHighwayEnv
from ai.rule_policy import RuleBaselinePolicy
from vehicle_designs import vehicle_design

SEED_SPLITS = {
    "train": range(100),
    "val": range(100, 120),
    "unseen": range(200, 250),
}


@dataclass(frozen=True)
class DrivingScenario:
    name: str
    shape: str
    traffic: int
    vehicle: str = "game-tuned"

    def environment(self, *, max_steps: int = 4400, distance_m: float = 5000.0) -> CoastalHighwayEnv:
        return CoastalHighwayEnv(
            mode="highway" if self.traffic else "track",
            road_shape=self.shape,
            traffic_count=self.traffic,
            target_distance_m=distance_m,
            max_steps=max_steps,
            vehicle_config=vehicle_design(self.vehicle).config,
        )


CURRICULUM = (
    DrivingScenario("cornering", "curves", 0),
    DrivingScenario("following", "curves", 6),
    DrivingScenario("overtaking", "curves", 12),
    DrivingScenario("dense-hills", "hills", 18),
)


def evaluate(policy, scenario: DrivingScenario, seeds: list[int]) -> dict:
    env = scenario.environment()
    speeds: list[float] = []
    lateral_accel: list[float] = []
    steering_delta: list[float] = []
    infer_ms: list[float] = []
    episodes: list[dict] = []
    try:
        for seed in seeds:
            obs, _ = env.reset(seed=seed)
            if isinstance(policy, RuleBaselinePolicy):
                policy.reset()
            previous_steer = 0.0
            speed_start = len(speeds)
            reward = 0.0
            for _ in range(env.max_steps):
                start = time.perf_counter()
                action, _ = policy.predict(obs)
                infer_ms.append((time.perf_counter() - start) * 1000.0)
                steer = float(action[0])
                steering_delta.append(steer - previous_steer)
                previous_steer = steer
                obs, step_reward, terminated, truncated, info = env.step(action)
                reward += step_reward
                speeds.append(info["speed_kmh"])
                lateral_accel.append(abs(info["lateral_accel"]))
                if terminated or truncated:
                    break
            diag = info["solver_diagnostics"]
            episodes.append({
                "seed": seed,
                "progress_m": info["progress_m"],
                "finished": info["finished"],
                "collisions": info["collisions"],
                "avg_speed_kmh": float(np.mean(speeds[speed_start:])),
                "reason": info["termination_reason"],
                "reward": reward,
                "solver_fail_count": diag["fail_count"],
                "solver_emergency_count": diag["emergency_damped_count"],
            })
    finally:
        env.close()

    finished = sum(ep["finished"] for ep in episodes)
    total_km = sum(max(0.0, ep["progress_m"]) for ep in episodes) / 1000.0
    collisions = sum(ep["collisions"] for ep in episodes)
    return {
        "seeds": len(seeds),
        "completion_rate": finished / len(seeds),
        "finished_count": finished,
        "collisions_per_km": collisions / max(total_km, 1e-3),
        "total_collisions": collisions,
        "total_km": total_km,
        "avg_speed_kmh": float(np.mean(speeds)),
        "lateral_accel_p95_mps2": float(np.percentile(lateral_accel, 95)),
        "steer_jitter_rms": math.sqrt(float(np.mean(np.square(steering_delta)))),
        "mean_infer_ms": float(np.mean(infer_ms)),
        "solver_fail_count": sum(ep["solver_fail_count"] for ep in episodes),
        "solver_emergency_count": sum(ep["solver_emergency_count"] for ep in episodes),
        "termination_counts": dict(Counter(ep["reason"] for ep in episodes)),
        "mean_reward": float(np.mean([ep["reward"] for ep in episodes])),
        "per_seed": episodes,
    }


def rule_for(scenario: DrivingScenario) -> RuleBaselinePolicy:
    return RuleBaselinePolicy(
        vehicle_config=vehicle_design(scenario.vehicle).config,
        allow_lane_changes=bool(scenario.traffic),
    )


def validation_key(results: dict[str, dict]) -> tuple:
    """以最弱场景的完赛率起排，防止单一场景的平均回报掩盖退化。"""
    metrics = list(results.values())
    completion = [m["completion_rate"] for m in metrics]
    failures = sum(m["solver_fail_count"] + m["solver_emergency_count"] for m in metrics)
    incidents = sum(m["total_collisions"] + m["termination_counts"].get("offroad", 0) for m in metrics)
    return (-failures, min(completion), sum(completion), -incidents, sum(m["total_km"] for m in metrics))


def gate_failures(rule: dict, candidate: dict) -> list[str]:
    checks = {
        "completion": candidate["finished_count"] >= rule["finished_count"],
        "collision": candidate["total_collisions"] <= rule["total_collisions"],
        "offroad": candidate["termination_counts"].get("offroad", 0) <= rule["termination_counts"].get("offroad", 0),
        "solver_fail": candidate["solver_fail_count"] <= rule["solver_fail_count"],
        "solver_emergency": candidate["solver_emergency_count"] <= rule["solver_emergency_count"],
    }
    return [metric for metric, passed in checks.items() if not passed]
