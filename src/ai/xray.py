"""AI 脑内透视（X-Ray）20 Hz 遥测打包器与对比幽灵车无头录制器。"""

from __future__ import annotations

import math

import numpy as np

from ai.evolution_scenarios import RewardConfig
from ai.highway_env import action_to_control, instantaneous_reward_terms
from ai.observation import (
    FRONT_RANGE_M,
    REAR_RANGE_M,
    extract_observation_from_raw,
    lane_centers_for_width,
)
from ai.policy_runtime import MLPPolicyRuntime
from ai.rule_policy import RuleBaselinePolicy
from game_fast_backend import FastGameSimulation
from ue5_ghost import UE5GhostLap, UE5GhostRecorder
from vehicle_state import FIXED_DT


def compute_xray_metrics(
    obs: np.ndarray,
    action: np.ndarray,
    reward_cfg: RewardConfig,
    asphalt_mu: float,
    *,
    has_traffic: bool = True,
    steer_delta: float = 0.0,
    r_overtake: float = 0.0,
) -> dict:
    """从统一 44 维 v2 观测和 2 维动作解析 AI 当前感知与单步奖励拆分。"""
    speed_mps = max(0.0, float(obs[0]) * 50.0)
    speed_kmh = speed_mps * 3.6
    ay = float(obs[2]) * 12.0
    on_asphalt = float(obs[8]) > 0.5
    half_w = max(2.8, float(obs[15]) * 7.0)
    road_lat = float(obs[12]) * half_w
    curv_near = float(obs[23]) / 50.0
    curv_mid = float(obs[24]) / 50.0
    curv_far = float(obs[25]) / 50.0

    front_center = float(obs[28]) * FRONT_RANGE_M
    front_left = float(obs[32]) * FRONT_RANGE_M
    front_right = float(obs[36]) * FRONT_RANGE_M
    rear_center = float(obs[40]) * REAR_RANGE_M
    front_gaps = [front_left, front_center, front_right]
    rear_gaps = [REAR_RANGE_M, rear_center, REAR_RANGE_M]

    min_ttc = 99.0
    if has_traffic and 0.0 < front_center <= 95.0:
        closing = -(float(obs[29]) * 40.0)
        if closing > 0.5:
            min_ttc = min(min_ttc, max(0.05, (front_center - 4.3) / closing))

    steer = float(np.clip(action[0], -1.0, 1.0))
    accel = float(np.clip(action[1], -1.0, 1.0))
    rc = reward_cfg.clamped()

    heading_error = float(obs[16]) * 0.5
    lanes = lane_centers_for_width(half_w)
    lane_off = min(abs(road_lat - c) for c in lanes) if has_traffic else abs(road_lat)
    r_safety, r_lane, r_smooth = instantaneous_reward_terms(
        rc, speed=speed_mps, lat=road_lat, lane_offset=lane_off, heading_err_rad=heading_error,
        ay=ay, steer_delta=steer_delta, on_asphalt=on_asphalt, min_ttc=min_ttc, asphalt_mu=asphalt_mu,
        ahead_curv=max(abs(curv_near), abs(curv_mid), abs(curv_far)),
        asphalt_half_width=half_w,
    )
    # 单帧观测只能估计进度，无法判断已完成的超车或终止事件。
    r_speed = 0.14 * speed_mps * 0.05 * math.cos(heading_error) * rc.speed_weight
    if on_asphalt and speed_mps >= 4.0:
        r_speed += 0.06 * min(speed_mps / 30.0, 1.35) * rc.speed_weight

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
        "r_overtake": float(r_overtake),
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
    *,
    has_traffic: bool = True,
    steer_delta: float = 0.0,
    r_overtake: float = 0.0,
) -> str:
    """编码单行 AIXRAY UDP 包，供 UE5 驾驶 HUD 实时呈现 AI 脑内感知与奖励拆分。"""
    m = compute_xray_metrics(
        obs, action, reward_cfg, asphalt_mu,
        has_traffic=has_traffic, steer_delta=steer_delta, r_overtake=r_overtake,
    )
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


def compute_neural_short_trajectory(
    sim,
    action,
    *,
    vehicle_config,
    input_config,
    horizon_s: float = 1.65,
    steps: int = 12,
) -> tuple[int, list[tuple[float, float, float]]]:
    """基于自行车运动学短时积分神经网络当前 (steer, accel) 意图，输出真实 3D 预测轨迹点。"""
    from driver_assist import steering_limit

    if hasattr(sim, "_raw"):
        raw = sim._raw
        x = float(raw.ref_position[0])
        y = float(raw.ref_position[1]) + float(raw.origin_y)
        z0 = float(raw.ref_position[2]) - float(vehicle_config.center_of_mass_height)
        hdg_rad = math.radians(float(raw.heading))
        spd = max(0.0, float(raw.speed))
        d0 = float(raw.road_lateral)
    else:
        snap = sim.snapshot()
        p = snap.player
        x = float(p.position[0])
        y = float(p.position[1]) + float(snap.origin_y)
        z0 = float(p.position[2]) - float(vehicle_config.center_of_mass_height)
        hdg_rad = math.radians(float(p.heading))
        spd = max(0.0, float(p.speed))
        _, d0 = sim.road.project((float(p.position[0]), float(p.position[1])))

    act_steer = max(-1.0, min(1.0, float(action[0]) if len(action) >= 1 else 0.0))
    act_accel = max(-1.0, min(1.0, float(action[1]) if len(action) >= 2 else 0.0))
    dt = max(0.05, float(horizon_s) / max(1, int(steps)))
    wheelbase = max(1.8, float(vehicle_config.wheelbase))
    v_sim = max(3.5, spd)
    ax = (3.8 * act_accel) if act_accel >= 0.0 else (7.5 * act_accel)
    # 沿用 CoastalDrive 坐标系：heading=0 朝 +Y，heading 逆时针（CCW）为正，正 steer 向右（减小 heading）
    pts: list[tuple[float, float, float]] = []
    for k in range(1, int(steps) + 1):
        decay = max(0.35, 1.0 - 0.55 * (k / max(1, int(steps))))
        limit_deg = max(2.0, float(steering_limit(v_sim, vehicle_config, input_config)))
        delta_rad = math.radians(-act_steer * decay * limit_deg)
        yaw_rate = (v_sim / wheelbase) * math.tan(max(-0.55, min(0.55, delta_rad)))
        hdg_rad += yaw_rate * dt
        v_sim = max(2.0, min(55.0, v_sim + ax * dt))
        x += (-math.sin(hdg_rad)) * v_sim * dt
        y += math.cos(hdg_rad) * v_sim * dt
        # 贴合道路纵断面高程（将预测点投影回当前道路取路面 Z，防止上下坡浮空或穿地）
        try:
            s_p, d_p = sim.road.project((x, y))
            road_pt = (
                sim.road.sample_lateral(s_p, d_p)
                if hasattr(sim.road, "sample_lateral")
                else sim.road.curve.sample(s_p, d_p)
            )
            pz = float(road_pt.z)
        except (AttributeError, ValueError, RuntimeError):
            pz = z0
        pts.append((x, y, pz))

    traj_mode = 2 if act_accel < -0.35 else (1 if abs(act_steer) > 0.16 or abs(d0) > 2.4 else 0)
    return traj_mode, pts


def record_reference_ghost_with_meta(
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
) -> tuple[UE5GhostLap | None, dict]:
    """无头录制对比策略幽灵车，同时返回精确结束时刻、原因与里程曲线，供试跑 HUD 实时差值对比。"""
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
    progress_m = 0.0
    prev_s = float(sim._raw.road_s)
    ended_s = 0.0
    ended_reason = "completed"
    progress_times: list[float] = []
    progress_vals: list[float] = []
    try:
        for step_idx in range(steps_20hz):
            raw = sim._raw
            t_now = step_idx * 0.05
            cur_s = float(raw.road_s)
            if step_idx > 0:
                delta_s = float(sim.road.delta(cur_s, prev_s)) if track == "coastal" else (cur_s - prev_s)
                progress_m += delta_s
            prev_s = cur_s
            progress_times.append(t_now)
            progress_vals.append(max(0.0, progress_m))
            ended_s = t_now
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
            obs = extract_observation_from_raw(raw, sim.road, asphalt_mu=asphalt_mu)
            action, _ = policy.predict(obs, dt=0.05)
            sim.step_fast_control(action_to_control(action), substeps=6, dt=FIXED_DT)
            if int(sim._raw.collisions) > 0:
                ended_reason = "collision"
                ended_s = t_now + 0.05
                break
        # 幽灵时长使用真实有效运行秒数，避免提前碰撞后幽灵在原处长时间静止占位
        lap = recorder.build(
            key=f"ai-trial-{map_id}",
            map_id=map_id,
            run_mode="endless",
            event_id="ai-trial-compare",
            design_id=vehicle_design_id,
            physics_version="ai-trial-ghost",
            seconds=max(0.1, ended_s),
        )
        meta = {
            "ended_s": round(ended_s, 2),
            "ended_reason": ended_reason,
            "ended_distance_m": round(max(0.0, progress_m), 1),
            "progress_times": progress_times,
            "progress_vals": progress_vals,
        }
        return lap, meta
    finally:
        sim.close()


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
    meta_out: dict | None = None,
) -> UE5GhostLap | None:
    """在纯 C++20 无头物理中快速录制对比策略幽灵车（耗时约 0.15-0.3 秒），供 UE5 试跑同屏竞速。"""
    lap, meta = record_reference_ghost_with_meta(
        policy,
        map_id=map_id,
        track=track,
        road_shape=road_shape,
        seed=seed,
        traffic_count=traffic_count,
        asphalt_mu=asphalt_mu,
        wind=wind,
        traffic_scenario=traffic_scenario,
        traffic_intensity=traffic_intensity,
        vehicle_design_id=vehicle_design_id,
        vehicle_config=vehicle_config,
        input_config=input_config,
        controller_profile=controller_profile,
        duration_s=duration_s,
    )
    if meta_out is not None:
        meta_out.update(meta)
    return lap
