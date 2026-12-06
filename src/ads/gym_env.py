"""通用智能驾驶多范式 Gymnasium 环境（支持任意场景集、遮挡噪声感知、Vector/LiDAR/BEV 观测与 Direct/Residual-Frenet/High-Level 动作）。"""

from __future__ import annotations

import math
from threading import Lock
from typing import ClassVar

import gymnasium as gym
import numpy as np
from gymnasium import spaces

from ads.controllers.mpc import LateralMPCController
from ads.perception import (
    BEV_CHANNELS,
    BEV_SIZE,
    LIDAR_MAX_RANGE_M,
    LIDAR_RAYS,
    SensorConfig,
    SensorModel,
)
from ads.perception_tracker import KalmanMOTTracker
from ads.planners.frenet_lattice import FrenetLatticePlanner
from ads.planners.hybrid_astar import HybridAStarPlanner
from ads.scenario import ADSWorld, ScenarioSpec, load_scenario_catalog
from ads.types import AgentOutput, PerceptionFrame, PlannedTrajectory, TrajectoryPoint
from ads.world_map import RoadSemantics, wrap_angle_deg
from ai.highway_env import action_to_control
from vehicle_state import Control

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


class ADSUniversalGymEnv(gym.Env):
    """支持多场景、多传感器、多观测范式与多动作范式的标准 Gymnasium 智驾训练环境。"""

    metadata: ClassVar[dict] = {"render_modes": []}

    def __init__(
        self,
        scenarios: list[ScenarioSpec] | tuple[ScenarioSpec, ...] | str = "procedural_highway_mix",
        *,
        sensor_config: SensorConfig | None = None,
        obs_mode: str = "vector",          # "vector" | "lidar" | "bev"
        action_mode: str = "direct",       # "direct" | "residual_frenet" | "high_level"
        seed: int = 0,
    ) -> None:
        super().__init__()
        if isinstance(scenarios, str):
            cat = load_scenario_catalog()
            if scenarios == "all":
                self.scenarios = [s for s in cat.values() if s.goal.kind != "parking_slot"]
            else:
                self.scenarios = [cat[sid.strip()] for sid in scenarios.split(",") if sid.strip()]
        else:
            self.scenarios = list(scenarios)
        if not self.scenarios:
            raise ValueError("ADSUniversalGymEnv 至少需要一个场景")
        if obs_mode not in ("vector", "lidar", "bev"):
            raise ValueError(f"不支持的 obs_mode: {obs_mode!r}")
        if action_mode not in ("direct", "residual_frenet", "high_level"):
            raise ValueError(f"不支持的 action_mode: {action_mode!r}")

        self.obs_mode = obs_mode
        self.action_mode = action_mode
        base_sc = sensor_config or SensorConfig(mode="ideal")
        self.sensor_config = SensorConfig(
            mode=base_sc.mode,
            max_range_m=base_sc.max_range_m,
            pos_noise_std_m=base_sc.pos_noise_std_m,
            vel_noise_std_mps=base_sc.vel_noise_std_mps,
            latency_steps=base_sc.latency_steps,
            dropout_prob=base_sc.dropout_prob,
            enable_occlusion=base_sc.enable_occlusion,
            enable_lidar=(obs_mode == "lidar" or base_sc.enable_lidar),
            enable_bev=(obs_mode == "bev" or base_sc.enable_bev),
        )

        if obs_mode == "vector":
            self.observation_space = spaces.Box(low=-5.0, high=5.0, shape=(VECTOR_OBS_DIM,), dtype=np.float32)
        elif obs_mode == "lidar":
            self.observation_space = spaces.Box(
                low=-5.0, high=5.0, shape=(EGO_COMPACT_DIM + LIDAR_RAYS,), dtype=np.float32
            )
        else:
            self.observation_space = spaces.Dict({
                "bev": spaces.Box(low=-2.0, high=2.0, shape=(BEV_CHANNELS, BEV_SIZE, BEV_SIZE), dtype=np.float32),
                "ego": spaces.Box(low=-5.0, high=5.0, shape=(EGO_COMPACT_DIM,), dtype=np.float32),
            })
        self.action_space = spaces.Box(low=-1.0, high=1.0, shape=(2,), dtype=np.float32)

        self._rng = np.random.default_rng(int(seed))
        self.world: ADSWorld | None = None
        self.sensor = SensorModel(self.sensor_config, seed=seed)
        self._tracker = KalmanMOTTracker()
        self._planner = FrenetLatticePlanner()
        self._controller = LateralMPCController()
        self._active_spec: ScenarioSpec = self.scenarios[0]
        self._last_frame: PerceptionFrame | None = None
        self._last_kin_map = None
        self._prev_progress = 0.0
        self._prev_steer = 0.0
        self._prev_solver_issues = 0
        self._steps = 0
        self._max_steps = 600

    def _encode_obs(self, frame: PerceptionFrame) -> np.ndarray | dict[str, np.ndarray]:
        assert self.world is not None and self.world.semantics is not None
        if self.obs_mode == "vector":
            return encode_vector_obs(frame, self._active_spec, self.world.semantics)
        ego_vec = encode_ego_compact(frame, self._active_spec, self.world.semantics)
        if self.obs_mode == "lidar":
            lidar = (
                frame.lidar_ranges / LIDAR_MAX_RANGE_M
                if frame.lidar_ranges is not None
                else np.ones(LIDAR_RAYS, dtype=np.float32)
            )
            return np.clip(np.concatenate([ego_vec, lidar.astype(np.float32)]), -5.0, 5.0)
        bev = (
            frame.bev_grid
            if frame.bev_grid is not None
            else np.zeros((BEV_CHANNELS, BEV_SIZE, BEV_SIZE), dtype=np.float32)
        )
        return {"bev": np.clip(bev, -2.0, 2.0), "ego": np.clip(ego_vec, -5.0, 5.0)}

    def reset(self, *, seed: int | None = None, options: dict | None = None):
        super().reset(seed=seed)
        if seed is not None:
            self._rng = np.random.default_rng(int(seed))
        if options and "scenario_id" in options:
            match = [s for s in self.scenarios if s.id == options["scenario_id"]]
            self._active_spec = match[0] if match else self.scenarios[0]
        else:
            idx = int(self._rng.integers(0, len(self.scenarios)))
            self._active_spec = self.scenarios[idx]

        ep_seed = int(self._rng.integers(0, 10000)) if seed is None else int(seed)
        if self.world is not None:
            self.world.close()
        self.world = ADSWorld(self._active_spec, seed=ep_seed, substeps=6)
        assert self.world.semantics is not None
        self.sensor.reset(ep_seed)
        self._tracker.reset()
        self._planner.reset(self._active_spec, self.world.semantics)
        self._controller.reset(self.world.vehicle_config)
        self._prev_progress = 0.0
        self._prev_steer = 0.0
        self._steps = 0
        self._max_steps = max(40, round(self._active_spec.max_duration_s / 0.05))
        truth = self.world.read_truth()
        self._prev_solver_issues = int(truth.ego.solver_fail_count + truth.ego.solver_emergency_count)
        raw_frame = self.sensor.sense(truth, self.world.semantics)
        self._last_frame, self._last_kin_map = self._tracker.update(raw_frame, self.world.semantics, dt_fallback=0.05)
        return self._encode_obs(self._last_frame), {"scenario_id": self._active_spec.id, "seed": ep_seed}

    def _action_to_control(self, action: np.ndarray) -> Control:
        assert self.world is not None and self.world.semantics is not None and self._last_frame is not None
        act = np.clip(np.asarray(action, dtype=np.float32).reshape(2), -1.0, 1.0)
        if self.action_mode == "direct":
            return action_to_control(act)
        if self.action_mode == "residual_frenet":
            res_d = float(act[0]) * 3.0
            spd_scale = 0.90 + float(act[1]) * 0.35
            traj = self._planner.plan(
                self._last_frame,
                self.world.semantics,
                residual_d=res_d,
                speed_scale=spd_scale,
                track_kinematics=self._last_kin_map,
            )
            return self._controller.compute(self._last_frame.ego, traj, 0.05)
        # high_level：动作直接给定期望横向位置 d 与速度比例，由 MPC 跟踪执行
        ego = self._last_frame.ego
        d_lo, d_hi = self.world.semantics.drivable_bounds_at(ego.s + 20.0)
        target_d = float(np.clip(act[0] * 4.8, d_lo + 1.0, d_hi - 1.0))
        target_v = max(0.0, (0.55 + 0.55 * float(act[1])) * self._last_frame.speed_limit_mps)
        pts = []
        s_cur = ego.s
        for k in range(8):
            s_cur += max(2.5, target_v) * 0.25
            d_k = ego.d + (target_d - ego.d) * min(1.0, (k + 1) / 5.0)
            wx, wy, rh, _ = self.world.semantics.frenet_to_world(s_cur, d_k)
            pts.append(TrajectoryPoint(k * 0.25, wx, wy, s_cur, d_k, target_v, 0.0, rh, self.world.semantics.curvature_at(s_cur), 1))
        traj = PlannedTrajectory(tuple(pts), planner_name="HighLevelRL")
        return self._controller.compute(ego, traj, 0.05)

    def step(self, action):
        assert self.world is not None and self.world.semantics is not None
        ctrl = self._action_to_control(action)
        prev_s = self._last_frame.ego.s if self._last_frame is not None else 0.0
        truth = self.world.step(ctrl)
        self._steps += 1
        ego = truth.ego
        delta_prog = self.world.progress_m - self._prev_progress
        self._prev_progress = self.world.progress_m

        # 物理对齐综合奖励（含求解器异常惩罚，避免 RL 学出触发底层应急步的极端动作）
        steer_d = ctrl.steering - self._prev_steer
        self._prev_steer = ctrl.steering
        reward = 0.14 * delta_prog
        reward -= 0.025 * (steer_d * steer_d)
        excess_ay = max(0.0, abs(ego.lat_accel_mps2) - 4.5 * max(0.4, ego.asphalt_mu))
        reward -= 0.015 * (excess_ay * excess_ay)
        if not ego.on_asphalt:
            reward -= 0.35
        if abs(ego.speed_mps) > truth.speed_limit_mps + 1.5:
            reward -= 0.08
        cur_solver_issues = int(ego.solver_fail_count + ego.solver_emergency_count)
        if cur_solver_issues > self._prev_solver_issues:
            reward -= 4.0 * (cur_solver_issues - self._prev_solver_issues)
            self._prev_solver_issues = cur_solver_issues

        red_viol = (
            truth.traffic_light is not None
            and truth.traffic_light.phase == "red"
            and prev_s <= truth.traffic_light.s_stop_line < ego.s
        )
        terminated = False
        truncated = False
        reason = ""
        if ego.collisions > 0:
            reward -= 18.0
            terminated = True
            reason = "collision"
        elif red_viol:
            reward -= 12.0
            terminated = True
            reason = "red_light"
        elif abs(ego.d) > self.world.semantics.asphalt_half_width + 1.2:
            reward -= 10.0
            terminated = True
            reason = "offroad"
        else:
            reached, _ = self.world.check_goal_reached(ego)
            if reached:
                reward += 25.0
                terminated = True
                reason = "goal_reached"
            elif self._steps >= self._max_steps:
                truncated = True
                reason = "time_limit"

        raw_frame = self.sensor.sense(truth, self.world.semantics)
        self._last_frame, self._last_kin_map = self._tracker.update(raw_frame, self.world.semantics, dt_fallback=0.05)
        info = {
            "scenario_id": self._active_spec.id,
            "progress_m": self.world.progress_m,
            "speed_kmh": abs(ego.speed_mps) * 3.6,
            "collisions": ego.collisions,
            "termination_reason": reason,
            "solver_fail_count": ego.solver_fail_count,
            "solver_emergency_count": ego.solver_emergency_count,
        }
        return self._encode_obs(self._last_frame), float(reward), terminated, truncated, info

    def close(self) -> None:
        if self.world is not None:
            self.world.close()
            self.world = None


class LearnedPolicyADAgent:
    """将 SB3 (.zip) 或纯 NumPy 导出模型接入统一 ADAgent 契约（含 Kalman MOT、泊车域切换与全动作模式支持）。"""

    def __init__(
        self,
        model,
        *,
        name: str = "LearnedPolicy",
        obs_mode: str = "vector",
        action_mode: str = "residual_frenet",
        use_tracker: bool = True,
        predict_lock: Lock | None = None,
    ) -> None:
        self.model = model
        self.name = name
        self.obs_mode = obs_mode
        self.action_mode = action_mode
        self._tracker = KalmanMOTTracker() if use_tracker else None
        self._planner = FrenetLatticePlanner()
        self._park_planner = HybridAStarPlanner()
        self._controller = LateralMPCController()
        self._predict_lock = predict_lock
        self._is_parking = False
        self._scenario: ScenarioSpec | None = None

    def reset(self, scenario: ScenarioSpec, semantics: RoadSemantics, vehicle_config) -> None:
        self._scenario = scenario
        self._is_parking = scenario.goal.kind == "parking_slot"
        if self._tracker is not None:
            self._tracker.reset()
        if self._is_parking:
            self._park_planner.reset(scenario, semantics)
        else:
            self._planner.reset(scenario, semantics)
        self._controller.reset(vehicle_config)

    def _predict_action(self, obs) -> np.ndarray:
        if self._predict_lock is not None:
            with self._predict_lock:
                act, _ = self.model.predict(obs, deterministic=True)
        else:
            act, _ = self.model.predict(obs, deterministic=True)
        return np.clip(np.asarray(act, dtype=np.float32).reshape(2), -1.0, 1.0)

    def step(self, frame: PerceptionFrame, semantics: RoadSemantics, dt: float) -> AgentOutput:
        assert self._scenario is not None
        # 自动泊车域安全切换至 Hybrid A* 泊车规划器，避免高速 RL 策略直冲驶过车位
        if self._is_parking:
            traj = self._park_planner.plan(frame, semantics)
            ctrl = self._controller.compute(frame.ego, traj, dt)
            return AgentOutput(
                control=ctrl,
                trajectory=traj,
                debug={"mode": "apa_hybrid_astar", "behavior": traj.behavior_label},
            )

        eff_frame = frame
        kin_map = None
        if self._tracker is not None:
            eff_frame, kin_map = self._tracker.update(frame, semantics, dt_fallback=dt)

        if self.obs_mode == "vector":
            obs = encode_vector_obs(eff_frame, self._scenario, semantics)
        elif self.obs_mode == "lidar":
            ego_vec = encode_ego_compact(eff_frame, self._scenario, semantics)
            lidar = (
                eff_frame.lidar_ranges / LIDAR_MAX_RANGE_M
                if eff_frame.lidar_ranges is not None
                else np.ones(LIDAR_RAYS, dtype=np.float32)
            )
            obs = np.clip(np.concatenate([ego_vec, lidar.astype(np.float32)]), -5.0, 5.0)
        else:
            ego_vec = encode_ego_compact(eff_frame, self._scenario, semantics)
            bev = (
                eff_frame.bev_grid
                if eff_frame.bev_grid is not None
                else np.zeros((BEV_CHANNELS, BEV_SIZE, BEV_SIZE), dtype=np.float32)
            )
            obs = {"bev": np.clip(bev, -2.0, 2.0), "ego": np.clip(ego_vec, -5.0, 5.0)}

        act = self._predict_action(obs)
        if self.action_mode == "direct":
            return AgentOutput(control=action_to_control(act), trajectory=None, debug={"mode": "direct_rl"})
        if self.action_mode == "high_level":
            ego = eff_frame.ego
            d_lo, d_hi = semantics.drivable_bounds_at(ego.s + 20.0)
            target_d = float(np.clip(act[0] * 4.8, d_lo + 1.0, d_hi - 1.0))
            target_v = max(0.0, (0.55 + 0.55 * float(act[1])) * eff_frame.speed_limit_mps)
            pts = []
            s_cur = ego.s
            for k in range(8):
                s_cur += max(2.5, target_v) * 0.25
                d_k = ego.d + (target_d - ego.d) * min(1.0, (k + 1) / 5.0)
                wx, wy, rh, _ = semantics.frenet_to_world(s_cur, d_k)
                pts.append(TrajectoryPoint(k * 0.25, wx, wy, s_cur, d_k, target_v, 0.0, rh, semantics.curvature_at(s_cur), 1))
            traj = PlannedTrajectory(tuple(pts), planner_name="HighLevelRL", behavior_label="高层 RL 引导")
            ctrl = self._controller.compute(ego, traj, dt)
            return AgentOutput(
                control=ctrl,
                trajectory=traj,
                debug={"mode": "high_level_rl", "target_d": round(target_d, 2), "target_v": round(target_v, 2)},
            )

        res_d = float(act[0]) * 3.0
        spd_scale = 0.90 + float(act[1]) * 0.35
        traj = self._planner.plan(
            eff_frame,
            semantics,
            residual_d=res_d,
            speed_scale=spd_scale,
            track_kinematics=kin_map,
        )
        ctrl = self._controller.compute(eff_frame.ego, traj, dt)
        return AgentOutput(
            control=ctrl,
            trajectory=traj,
            debug={
                "mode": "residual_rl",
                "behavior": traj.behavior_label,
                "res_d": round(res_d, 2),
                "spd_scale": round(spd_scale, 2),
                "predictions": self._planner.last_predictions,
            },
        )
