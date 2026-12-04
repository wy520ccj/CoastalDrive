"""AI 脑内透视（X-Ray）20 Hz 遥测打包器与对比幽灵车无头录制器。"""

from __future__ import annotations

import math

import numpy as np

from ai.highway_env import action_to_control
from ai.observation import (
    ASPHALT_HALF_WIDTH,
    FRONT_RANGE_M,
    LANE_CENTERS,
    REAR_RANGE_M,
    extract_observation_from_raw,
)
from ai.policy_runtime import MLPPolicyRuntime
from ai.rule_policy import RuleBaselinePolicy
from ai.scenarios import RewardConfig
from game_fast_backend import FastGameSimulation
from ue5_ghost import UE5GhostLap, UE5GhostRecorder
from vehicle_state import FIXED_DT


def compute_xray_metrics(
    obs: np.ndarray,
    action: np.ndarray,
    reward_cfg: RewardConfig,
    asphalt_mu: float,
) -> dict:
    """从统一 48 维观测和 2 维动作解析 AI 当前感知与单步奖励拆分。"""
    speed_mps = max(0.0, float(obs[0]) * 50.0)
    speed_kmh = speed_mps * 3.6
    ay = float(obs[2]) * 12.0
    on_asphalt = float(obs[8]) > 0.5
    road_lat = float(obs[12]) * ASPHALT_HALF_WIDTH
    curv_near = float(obs[20]) / 50.0
    curv_mid = float(obs[21]) / 50.0
    curv_far = float(obs[22]) / 50.0

    front_gaps = []
    rear_gaps = []
    min_ttc = 99.0
    cur_lane = 0 if road_lat < -2.25 else (2 if road_lat > 2.25 else 1)
    for lane in range(3):
        base = 24 + lane * 8
        fg = float(obs[base + 0]) * FRONT_RANGE_M
        frv = float(obs[base + 1]) * 40.0
        rg = float(obs[base + 4]) * REAR_RANGE_M
        front_gaps.append(fg)
        rear_gaps.append(rg)
        if lane == cur_lane and fg < FRONT_RANGE_M - 1.0:
            closing = -frv
            if closing > 0.5:
                ttc = max(0.05, (fg - 4.3) / closing)
                min_ttc = min(min_ttc, ttc)

    steer = float(np.clip(action[0], -1.0, 1.0))
    accel = float(np.clip(action[1], -1.0, 1.0))
    rc = reward_cfg.clamped()

    r_speed = min(1.0, (speed_mps / 32.0) * rc.speed_weight)
    ttc_pen = ((2.2 - min_ttc) / 2.2) ** 2 if min_ttc < 2.2 else 0.0
    r_safety = max(-1.0, (0.4 if on_asphalt else -0.8) - ttc_pen * rc.safety_weight)
    lane_off = min(abs(road_lat - c) for c in LANE_CENTERS)
    r_lane = max(-1.0, 0.35 - 0.16 * (lane_off * lane_off) * rc.lane_weight)
    excess_ay = max(0.0, abs(ay) - 4.5 * max(0.45, asphalt_mu))
    r_smooth = max(-1.0, 0.35 - 0.08 * (excess_ay * excess_ay) * rc.smooth_weight)
    r_overtake = min(1.0, max(0.0, (speed_mps - 20.0) / 18.0) * (0.45 if front_gaps[cur_lane] > 60.0 else 0.15) * rc.overtake_weight)

    return {
        "steer": steer,
        "accel": accel,
        "speed_kmh": speed_kmh,
        "asphalt_mu": float(asphalt_mu),
        "min_ttc": min(99.0, min_ttc),
        "front_gaps": front_gaps,
        "rear_gaps": rear_gaps,
        "curvatures": (curv_near, curv_mid, curv_far),
        "r_speed": r_speed,
        "r_safety": r_safety,
        "r_lane": r_lane,
        "r_smooth": r_smooth,
        "r_overtake": r_overtake,
    }


def format_ai_xray_packet(
    obs: np.ndarray,
    action: np.ndarray,
    label: str,
    scenario_name: str,
    reward_cfg: RewardConfig,
    asphalt_mu: float,
    dagger_frames: int = 0,
    demo_recording: bool = False,
) -> str:
    """编码单行 AIXRAY UDP 包，供 UE5 驾驶 HUD 实时呈现 AI 脑内感知与奖励拆分。"""
    m = compute_xray_metrics(obs, action, reward_cfg, asphalt_mu)
    fg = m["front_gaps"]
    rg = m["rear_gaps"]
    cv = m["curvatures"]
    safe_label = (label or "AI").replace("|", "/").replace("\n", " ")
    safe_sc = (scenario_name or "高速").replace("|", "/").replace("\n", " ")
    mode_flag = 2 if demo_recording else 1
    return (
        f"AIXRAY {mode_flag} {m['steer']:.3f} {m['accel']:.3f} {m['speed_kmh']:.1f} "
        f"{m['asphalt_mu']:.2f} {m['min_ttc']:.2f} "
        f"{fg[0]:.1f} {fg[1]:.1f} {fg[2]:.1f} "
        f"{rg[0]:.1f} {rg[1]:.1f} {rg[2]:.1f} "
        f"{m['r_speed']:.3f} {m['r_safety']:.3f} {m['r_lane']:.3f} "
        f"{m['r_smooth']:.3f} {m['r_overtake']:.3f} "
        f"{cv[0]:.4f} {cv[1]:.4f} {cv[2]:.4f} "
        f"{int(dagger_frames)} {safe_label}|{safe_sc}\n"
    )


def record_reference_ghost_lap(
    policy: MLPPolicyRuntime | RuleBaselinePolicy,
    *,
    map_id: str,
    track: str,
    road_shape: str,
    seed: int,
    traffic_count: int,
    asphalt_mu: float,
    wind: tuple[float, float, float],
    traffic_scenario: int,
    traffic_intensity: float,
    vehicle_design_id: str,
    vehicle_config,
    input_config,
    controller_profile=None,
    duration_s: float = 30.0,
) -> UE5GhostLap | None:
    """在纯 C++20 无头物理中快速录制对比策略幽灵车（耗时约 0.15-0.3 秒），供 UE5 试跑同屏竞速。"""
    sim = FastGameSimulation(
        seed=seed,
        track=track,
        wind=wind,
        road_shape=road_shape,
        traffic_count=traffic_count,
        config=vehicle_config,
        input_config=input_config,
        controller_profile=controller_profile,
        asphalt_mu=asphalt_mu,
        traffic_scenario=traffic_scenario,
        traffic_intensity=traffic_intensity,
    )
    if isinstance(policy, RuleBaselinePolicy):
        policy.reset()
    recorder = UE5GhostRecorder()
    steps_20hz = max(40, round(duration_s * 20.0))
    wheel_r = float(vehicle_config.wheel_radius)
    com_h = float(vehicle_config.center_of_mass_height)
    try:
        for step_idx in range(steps_20hz):
            raw = sim._raw
            t_now = step_idx * 0.05
            wx = float(raw.ref_position[0])
            wy = float(raw.ref_position[1]) + float(raw.origin_y)
            wz = (sum(float(raw.wheel_pos[i][2]) for i in range(4)) / 4.0) - wheel_r
            if not math.isfinite(wz):
                wz = float(raw.ref_position[2]) - com_h
            recorder.append(
                t_now,
                wx,
                wy,
                wz,
                float(raw.heading),
                float(raw.pitch),
                float(raw.roll),
                float(raw.steering),
                float(raw.speed),
            )
            obs = extract_observation_from_raw(raw, sim.road)
            action, _ = policy.predict(obs, dt=0.05)
            sim.step_fast_control(action_to_control(action), substeps=6, dt=FIXED_DT)
            if int(sim._raw.collisions) > 0:
                break
        return recorder.build(
            key=f"ai-trial-{map_id}",
            map_id=map_id,
            run_mode="endless",
            event_id="ai-trial-compare",
            design_id=vehicle_design_id,
            physics_version="ai-trial-ghost",
            seconds=duration_s,
        )
    finally:
        sim.close()
