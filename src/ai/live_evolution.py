"""3D 同屏群车实时演化引擎（Live Evolution Arena）。

架构原则：
1. 每辆候选车运行在权威 120 Hz C++20 CoastalHighwayEnv（20 Hz 决策、6 子步）中，零假动画、零关闭碰撞；
2. 8 线程并行步进 12 辆候选车 + 1 辆上代冠军银色参考车，支持 1x / 2x / 4x 实时倍速观战；
3. 显式暴露 solver_issues，世代结算按安全优先秩更新权重，随时可停止并原子提交最佳权重至名册。
"""

from __future__ import annotations

import math
import os
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

import numpy as np

from ai.highway_env import CoastalHighwayEnv, action_to_control
from ai.observation import OBS_DIM
from ai.policy_runtime import MLPPolicyRuntime, modulate_driving_action
from ai.ppo_training import (
    WEIGHT_NAMES,
    _Adam,
    _advantages,
    _init_mlp,
    _mlp_backward,
    _mlp_forward_cache,
    init_scratch_policy,
)
from ai.rule_policy import RuleBaselinePolicy
from ai.scenarios import (
    CHALLENGE_BY_ID,
    REWARD_PRESETS,
    SCENARIO_BY_ID,
    SURFACE_BY_ID,
    ChallengeSpec,
    RewardConfig,
    TrainingScenarioSpec,
    evaluate_challenge_outcome,
)
from vehicle_state import FIXED_DT, Control


def _road_pose_at(road, s: float) -> tuple[float, float, float, float]:
    """查询道路中心线在弧长 s 处的世界坐标与航向（度）。"""
    if hasattr(road, "sample_lateral"):
        pt = road.sample_lateral(float(s), 0.0)
    else:
        pt = road.curve.sample(float(s), 0.0)
    return float(pt.x), float(pt.y), float(pt.z), float(pt.heading)


@dataclass
class _CandidateSlot:
    slot_id: int
    env: CoastalHighwayEnv
    params: dict[str, np.ndarray]
    obs: np.ndarray
    noise: dict[str, np.ndarray] | None = None
    last_action: np.ndarray | None = None
    last_raw_action: np.ndarray | None = None
    pending_action: np.ndarray | None = None
    pending_control: Control | None = None
    action_noise_std: tuple[float, float] = (0.0, 0.0)
    guided_alpha: float = 0.0  # >0 表示陪练试探车（仅提供探索样本供 AWR 学习，不参与冠军/纪录评选）
    guide_policy: RuleBaselinePolicy | None = None
    ou_noise: np.ndarray = field(default_factory=lambda: np.zeros(2, dtype=np.float32))
    slot_rng: np.random.Generator | None = None
    traj_obs: list[np.ndarray] = field(default_factory=list)
    traj_act: list[np.ndarray] = field(default_factory=list)
    traj_rew: list[float] = field(default_factory=list)
    traj_term: list[bool] = field(default_factory=list)
    alive: bool = True
    crashed: bool = False
    finished: bool = False
    crash_age_s: float = 0.0
    distance_m: float = 0.0
    total_reward: float = 0.0
    speed_sum_kmh: float = 0.0
    steps: int = 0
    collisions: int = 0
    overtakes: int = 0
    solver_issues: int = 0
    termination_reason: str = ""


class LiveEvolutionSession:
    """在 UE5 3D 赛道上同屏推进 12 辆候选车与 1 辆上代参考车的实时演化会话。"""

    def __init__(
        self,
        *,
        driver_id: str,
        driver_name: str,
        base_policy: MLPPolicyRuntime | None,
        scenario_id: str = "coast-club",
        surface_id: str = "dry",
        traffic: int | None = None,
        style_preset: str = "balanced",
        init_mode: str = "continue",
        hidden_dim: int = 64,
        challenge_id: str = "",
        population: int = 12,
        vehicle_config=None,
        input_config=None,
        controller_profile: dict | None = None,
        seed: int | None = None,
    ) -> None:
        self.driver_id = str(driver_id)
        self.driver_name = str(driver_name)
        self.challenge: ChallengeSpec | None = CHALLENGE_BY_ID.get(challenge_id) if challenge_id else None
        if self.challenge is not None:
            scenario_id = self.challenge.scenario_id
            surface_id = self.challenge.surface_id
            if traffic is None:
                traffic = self.challenge.traffic
        self.scenario: TrainingScenarioSpec = SCENARIO_BY_ID.get(scenario_id, SCENARIO_BY_ID["coast-club"])
        self.surface = SURFACE_BY_ID.get(surface_id, SURFACE_BY_ID["dry"])
        self.traffic = (
            int(self.scenario.default_traffic)
            if traffic is None
            else (int(traffic) if self.scenario.supports_traffic else 0)
        )
        self.style_preset = style_preset if style_preset in REWARD_PRESETS else "balanced"
        self.reward_cfg: RewardConfig = REWARD_PRESETS[self.style_preset]
        self.init_mode = str(init_mode)
        self.population = max(4, min(14, int(population)))
        self.vehicle_config = vehicle_config
        self.input_config = input_config
        self.controller_profile = controller_profile
        self.rng = np.random.default_rng(int(seed) if seed is not None else 202612)
        self.episode_seed = int(self.challenge.seed) if self.challenge is not None else int(
            (self.scenario.validation_seeds or (101,))[0]
        )

        # 世代物理时长上限：课题使用课题限时，自由演化默认 14 秒（4x 倍速仅 3.5 秒一代）
        self.gen_max_seconds = (
            float(self.challenge.max_seconds)
            if self.challenge is not None
            else (16.0 if self.scenario.track == "coastal" else 14.0)
        )
        self.gen_max_steps = max(120, round(self.gen_max_seconds / 0.05))
        self.target_distance_m = (
            float(self.challenge.target_distance_m)
            if self.challenge is not None
            else float(self.scenario.target_distance_m)
        )

        if self.init_mode == "scratch" or base_policy is None:
            scratch_h = min(int(hidden_dim), 32)
            params, mean, std = init_scratch_policy(scratch_h, self.rng)
            params["b2"][1] = 0.58  # 萌新起步给足油门冲进首个弯道，观战直观且不原地龟爬
            self.hidden_dim = scratch_h
            self._sigma = 0.14
            self._lr = 0.065
        else:
            params = {k: getattr(base_policy, k).copy() for k in WEIGHT_NAMES}
            mean = (
                base_policy.obs_mean.copy()
                if base_policy.obs_mean is not None
                else np.zeros(48, dtype=np.float32)
            )
            std = (
                base_policy.obs_std.copy()
                if base_policy.obs_std is not None
                else np.ones(48, dtype=np.float32)
            )
            self.hidden_dim = int(base_policy.W0.shape[1])
            self._sigma = 0.055
            self._lr = 0.028

        self.center_params: dict[str, np.ndarray] = {k: v.copy() for k, v in params.items()}
        self.best_params: dict[str, np.ndarray] = {k: v.copy() for k, v in params.items()}
        self.prev_best_params: dict[str, np.ndarray] = {k: v.copy() for k, v in params.items()}
        self.obs_mean = mean.astype(np.float32)
        self.obs_std = std.astype(np.float32)
        self._safe_std = np.maximum(self.obs_std, 0.25)
        self._inv_safe_std = (1.0 / self._safe_std).astype(np.float32)

        # 轻量群体 Critic 与 AWR 策略梯度优化器（充分利用每代 12 车轨迹做一阶反向传播学习）
        self._value_net = _init_mlp(OBS_DIM, 32, 32, 1, self.rng)
        self._opt_v = _Adam(self._value_net, lr=6.0e-3)
        self._opt_pi = _Adam(
            self.center_params,
            lr=6.5e-3 if self.init_mode == "scratch" else 3.2e-3,
        )
        self._elite_replay: list[tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]] = []
        self._critic_warmed = False

        self.generation = 1
        self.speed_multiplier = 2.0
        self.paused = False
        self.focus_slot = -1  # -1 = 自动追踪领跑车
        self._accum_sim_dt = 0.0
        self._sub_phase = 0  # 0/1/2：将每个 20 Hz 控制帧拆为 3 次 60 Hz 视觉子步（每次 2 个 120 Hz C++ 子步）
        self._visual_dt = FIXED_DT * 2.0
        self._gen_sim_time = 0.0
        self._gen_steps = 0
        self._total_env_steps = 0
        self._stagnant_gens = 0
        self._banner_seq = 1
        self.banner_text = (
            f"第 1 代发车 · {self.challenge.title}"
            if self.challenge is not None
            else f"第 1 代发车 · {self.scenario.short_name}（{self.population} 车同屏演化）"
        )
        self.baseline_distance_m: float | None = None
        self.record_distance_m = 0.0
        self.best_speed_kmh = 0.0
        self.best_collisions = 0
        self.best_overtakes = 0
        self.best_rank_key: tuple = (-999999, -1, -1e9, -1e9)
        self.challenge_cleared = False
        self.challenge_clear_gen = 0
        self.history_points: list[float] = []
        self.total_solver_issues = 0
        self._record_broken_this_gen = False

        workers = min(6, max(2, (os.cpu_count() or 4) // 2))
        self._workers = workers
        self._pool = ThreadPoolExecutor(max_workers=workers)

        def _create_slot(idx: int) -> _CandidateSlot:
            env = self._make_env()
            obs, _ = env.reset(seed=self.episode_seed)
            return _CandidateSlot(
                slot_id=idx,
                env=env,
                params={k: v.copy() for k, v in params.items()},
                obs=obs,
                last_action=np.zeros(2, dtype=np.float32),
                slot_rng=np.random.default_rng(int(self.episode_seed) * 97 + idx * 1009 + 17),
            )

        futs = [self._pool.submit(_create_slot, idx) for idx in range(self.population + 1)]
        created = [fut.result() for fut in futs]
        self.candidates: list[_CandidateSlot] = created[: self.population]
        self.ref_slot = created[self.population]
        self.ref_env = self.ref_slot.env
        self._all_slots: list[_CandidateSlot] = [*self.candidates, self.ref_slot]
        # 按工作线程数预先分块，降低每帧 Future 提交与同步开销
        chunk_sz = max(1, (len(self._all_slots) + workers - 1) // workers)
        self._slot_chunks: list[list[_CandidateSlot]] = [
            self._all_slots[i : i + chunk_sz] for i in range(0, len(self._all_slots), chunk_sz)
        ]
        self._start_s = float(self.candidates[0].env._start_s)
        self._spawn_generation_weights()
        # 初始环境已于 _create_slot 完成 episode_seed 重置，避免启动重复 reset 13 个世界
        self._gen_sim_time = 0.0
        self._gen_steps = 0
        self._pure_dead_grace_steps = 0
        self._sub_phase = 0
        self._record_broken_this_gen = False

    def _make_env(self) -> CoastalHighwayEnv:
        kwargs = {
            "mode": "highway" if self.scenario.supports_traffic and self.traffic > 0 else "track",
            "track": self.scenario.track,
            "traffic_count": self.traffic,
            "road_shape": self.scenario.road_shape,
            "target_distance_m": self.target_distance_m,
            "max_steps": self.gen_max_steps + 20,
            "substeps": 6,
            "asphalt_mu": self.surface.asphalt_mu,
            "wind": self.surface.wind,
            "traffic_scenario": self.scenario.traffic_scenario,
            "traffic_intensity": self.scenario.traffic_intensity,
            "reward_config": self.reward_cfg,
            "seed": self.episode_seed,
        }
        if self.vehicle_config is not None:
            kwargs["vehicle_config"] = self.vehicle_config
        if self.input_config is not None:
            kwargs["input_config"] = self.input_config
        if self.controller_profile is not None:
            kwargs["controller_profile"] = self.controller_profile
        return CoastalHighwayEnv(**kwargs)

    def _layer_sigma(self, key: str, base_sigma: float) -> float:
        """按输出层扇入缩放扰动幅度，防止 W2 扰动放大 sqrt(H) 倍直接把油门/转向打满饱和。"""
        if key == "W2":
            return base_sigma * (1.8 / math.sqrt(max(16, self.hidden_dim)))
        if key == "b2":
            return base_sigma * 0.45
        return base_sigma

    def _spawn_generation_weights(self) -> None:
        """混合种群分工：精英标杆 + 主学习策略 + OU 连贯动作探索 + 道路/输出子空间 + 对称 ES。"""
        is_scratch = self.init_mode == "scratch"
        # 0 号槽：历史最优精英（纯神经网络，零噪声）
        self.candidates[0].params = {k: v.copy() for k, v in self.best_params.items()}
        self.candidates[0].noise = None
        self.candidates[0].action_noise_std = (0.0, 0.0)
        self.candidates[0].guided_alpha = 0.0
        self.candidates[0].ou_noise[:] = 0.0

        idx = 1
        # 1 号槽：本代 AWR + ES 融合出的最新主策略（纯神经网络，零噪声，直接检验学习进步）
        if idx < self.population:
            self.candidates[idx].params = {k: v.copy() for k, v in self.center_params.items()}
            self.candidates[idx].noise = None
            self.candidates[idx].action_noise_std = (0.0, 0.0)
            self.candidates[idx].guided_alpha = 0.0
            self.candidates[idx].ou_noise[:] = 0.0
            idx += 1

        # 2..3 号槽：陪练试探车（Guided Exploration，仅用于踩出能过弯/避险的正样本喂给神经网络梯度，绝不参与冠军评选）
        n_guides = min(2, max(0, self.population - 4))
        for g_i in range(n_guides):
            if idx >= self.population:
                break
            slot = self.candidates[idx]
            slot.params = {k: v.copy() for k, v in self.center_params.items()}
            slot.noise = None
            slot.action_noise_std = (0.04, 0.05)
            # 1 辆偏安全完整过弯，1 辆更高网络占比半引导过渡
            slot.guided_alpha = 0.92 if g_i == 0 else (0.55 if self.generation <= 3 else 0.35)
            if slot.guide_policy is None:
                slot.guide_policy = RuleBaselinePolicy(
                    vehicle_config=slot.env.vehicle_config,
                    allow_lane_changes=bool(self.scenario.supports_traffic and self.traffic > 0),
                )
            slot.guide_policy.reset()
            slot.ou_noise[:] = 0.0
            idx += 1

        # 4..5 号槽：OU 平滑时间相关动作探索（纯神经网络，探索超越陪练的更快攻弯/超车动作）
        n_action_explorers = min(2, max(1, (self.population - idx) // 3))
        base_act_std = (0.24, 0.20) if is_scratch else (0.11, 0.12)
        boost = 1.0 + 0.18 * min(3, self._stagnant_gens)
        for k_exp in range(n_action_explorers):
            if idx >= self.population:
                break
            slot = self.candidates[idx]
            scale = (0.85 + 0.35 * (k_exp % 2)) * boost
            slot.params = {k: v.copy() for k, v in self.center_params.items()}
            slot.noise = None
            slot.guided_alpha = 0.0
            slot.action_noise_std = (
                min(0.42, base_act_std[0] * scale),
                min(0.36, base_act_std[1] * scale),
            )
            slot.ou_noise[:] = 0.0
            idx += 1

        # 接下来一对：低维道路几何特征 W0[12:24] + 输出行为头 W2/b2 精准子空间扰动（纯神经网络高信噪比攻弯）
        if idx + 1 < self.population:
            sub_eps: dict[str, np.ndarray] = {k: np.zeros_like(v) for k, v in self.center_params.items()}
            sub_eps["W0"][12:24, :] = self.rng.standard_normal((12, self.center_params["W0"].shape[1])).astype(np.float32)
            sub_eps["W2"] = self.rng.standard_normal(self.center_params["W2"].shape).astype(np.float32)
            sub_eps["b2"] = self.rng.standard_normal(self.center_params["b2"].shape).astype(np.float32)
            sub_scale = self._sigma * 1.45
            for sign in (1.0, -1.0):
                slot = self.candidates[idx]
                slot.noise = {k: (sign * sub_eps[k]) for k in WEIGHT_NAMES}
                slot.params = {
                    k: self.center_params[k] + self._layer_sigma(k, sub_scale) * slot.noise[k]
                    for k in WEIGHT_NAMES
                }
                slot.guided_alpha = 0.0
                slot.action_noise_std = (0.0, 0.0)
                slot.ou_noise[:] = 0.0
                idx += 1

        # 其余槽位：全参数对称标准化高斯 ES 探索（中/大两档步长）
        rem = self.population - idx
        half = rem // 2
        for pair in range(half):
            eps = {
                k: self.rng.standard_normal(v.shape).astype(np.float32)
                for k, v in self.center_params.items()
            }
            scale = self._sigma * (1.55 if pair >= max(1, half - 1) else 1.0)
            for sign in (1.0, -1.0):
                if idx >= self.population:
                    break
                slot = self.candidates[idx]
                slot.noise = {k: (sign * eps[k]) for k in WEIGHT_NAMES}
                slot.params = {
                    k: self.center_params[k] + self._layer_sigma(k, scale) * slot.noise[k]
                    for k in WEIGHT_NAMES
                }
                slot.guided_alpha = 0.0
                slot.action_noise_std = (0.0, 0.0)
                slot.ou_noise[:] = 0.0
                idx += 1
        while idx < self.population:
            eps = {
                k: self.rng.standard_normal(v.shape).astype(np.float32)
                for k, v in self.center_params.items()
            }
            slot = self.candidates[idx]
            slot.noise = eps
            slot.params = {
                k: self.center_params[k] + self._layer_sigma(k, self._sigma) * eps[k]
                for k in WEIGHT_NAMES
            }
            slot.guided_alpha = 0.0
            slot.action_noise_std = (0.0, 0.0)
            slot.ou_noise[:] = 0.0
            idx += 1
        self.ref_slot.params = {k: v.copy() for k, v in self.prev_best_params.items()}
        self.ref_slot.guided_alpha = 0.0
        self.ref_slot.action_noise_std = (0.0, 0.0)
        self.ref_slot.ou_noise[:] = 0.0

    def _reset_all_envs(self) -> None:
        def _reset_chunk(chunk: list[_CandidateSlot]) -> None:
            for slot in chunk:
                obs, _ = slot.env.reset(seed=self.episode_seed)
                slot.obs = obs
                slot.last_action = np.zeros(2, dtype=np.float32)
                slot.last_raw_action = np.zeros(2, dtype=np.float32)
                slot.pending_action = None
                slot.pending_control = None
                slot.ou_noise[:] = 0.0
                slot.traj_obs.clear()
                slot.traj_act.clear()
                slot.traj_rew.clear()
                slot.traj_term.clear()
                slot.alive = True
                slot.crashed = False
                slot.finished = False
                slot.crash_age_s = 0.0
                slot.distance_m = 0.0
                slot.total_reward = 0.0
                slot.speed_sum_kmh = 0.0
                slot.steps = 0
                slot.collisions = 0
                slot.overtakes = 0
                slot.solver_issues = 0
                slot.termination_reason = ""

        futs = [self._pool.submit(_reset_chunk, chunk) for chunk in self._slot_chunks]
        for fut in futs:
            fut.result()
        self._start_s = float(self.candidates[0].env._start_s)
        self._gen_sim_time = 0.0
        self._gen_steps = 0
        self._pure_dead_grace_steps = 0
        self._sub_phase = 0
        self._record_broken_this_gen = False

    def _predict_slot_action(self, slot: _CandidateSlot) -> tuple[np.ndarray, np.ndarray]:
        """返回 (实际执行动作, 供 AWR 学习的目标动作)。"""
        params = slot.params
        obs = slot.obs
        x = np.clip((obs - self.obs_mean) * self._inv_safe_std, -4.0, 4.0)
        h1 = np.tanh(x @ params["W0"] + params["b0"])
        h2 = np.tanh(h1 @ params["W1"] + params["b1"])
        raw_act = np.tanh(h2 @ params["W2"] + params["b2"])
        if raw_act.dtype != np.float32:
            raw_act = raw_act.astype(np.float32)
        if slot.guided_alpha > 0.0 and slot.guide_policy is not None:
            guide_act, _ = slot.guide_policy.predict(obs, dt=0.05)
            alpha = float(slot.guided_alpha)
            raw_act = np.clip((1.0 - alpha) * raw_act + alpha * guide_act, -0.98, 0.98).astype(np.float32)
        std0, std1 = slot.action_noise_std
        if std0 > 0.0 or std1 > 0.0:
            # 平滑 OU 时间相关探索：保持约 0.4~0.8 秒连贯转向/控速偏置，有效探索弯道通过轨迹
            rng_local = slot.slot_rng if slot.slot_rng is not None else self.rng
            eps = rng_local.standard_normal(2).astype(np.float32)
            slot.ou_noise[0] = 0.78 * slot.ou_noise[0] + 0.625 * std0 * float(eps[0])
            slot.ou_noise[1] = 0.78 * slot.ou_noise[1] + 0.625 * std1 * float(eps[1])
            raw_act = np.clip(raw_act + slot.ou_noise, -0.98, 0.98).astype(np.float32)
        exec_act = raw_act
        if self.style_preset != "balanced":
            exec_act, _ = modulate_driving_action(
                obs,
                raw_act,
                style_preset=self.style_preset,
                coach_command=0,
                asphalt_mu=self.surface.asphalt_mu,
            )
        return exec_act, raw_act

    def _predict_action(self, params: dict[str, np.ndarray], obs: np.ndarray) -> np.ndarray:
        x = np.clip((obs - self.obs_mean) * self._inv_safe_std, -4.0, 4.0)
        h1 = np.tanh(x @ params["W0"] + params["b0"])
        h2 = np.tanh(h1 @ params["W1"] + params["b1"])
        act = np.tanh(h2 @ params["W2"] + params["b2"])
        if act.dtype != np.float32:
            act = act.astype(np.float32)
        if self.style_preset != "balanced":
            act, _ = modulate_driving_action(
                obs,
                act,
                style_preset=self.style_preset,
                coach_command=0,
                asphalt_mu=self.surface.asphalt_mu,
            )
        return act

    def _finish_slot_control_frame(
        self, slot: _CandidateSlot, act: np.ndarray, raw_act: np.ndarray, substeps: int
    ) -> int:
        prev_obs = slot.obs
        next_obs, reward, terminated, truncated, info = slot.env.step(act, substeps_override=substeps)
        if slot.slot_id < self.population:
            slot.traj_obs.append(prev_obs)
            slot.traj_act.append(raw_act)
            slot.traj_rew.append(float(reward))
            slot.traj_term.append(bool(terminated))
        slot.obs = next_obs
        slot.last_action = act
        slot.last_raw_action = raw_act
        slot.pending_action = None
        slot.pending_control = None
        slot.steps += 1
        slot.total_reward += float(reward)
        slot.distance_m = float(info["progress_m"])
        slot.speed_sum_kmh += float(info["speed_kmh"])
        slot.collisions = int(info["collisions"])
        slot.overtakes = int(info["overtakes"])
        sdiag = info["solver_diagnostics"]
        slot.solver_issues = int(sdiag["emergency_damped_count"]) + int(sdiag["fail_count"])
        if terminated or truncated:
            slot.alive = False
            reason = str(info.get("termination_reason", ""))
            slot.termination_reason = reason
            if reason == "finished" or slot.distance_m >= self.target_distance_m:
                slot.finished = True
            elif reason in ("collision", "offroad", "stalled") or slot.collisions > 0:
                slot.crashed = True
        return 1

    def _after_control_frame(self, stepped_total: int) -> bool:
        self._total_env_steps += stepped_total
        self._gen_steps += 1
        self._gen_sim_time = self._gen_steps * 0.05

        # 检查是否实时冲破历史光门纪录
        lead = self.leader_slot()
        if (
            self.generation > 1
            and not self._record_broken_this_gen
            and lead.collisions == 0
            and lead.solver_issues == 0
            and lead.distance_m > self.record_distance_m + 15.0
        ):
            self._record_broken_this_gen = True
            self._emit_banner(
                f"第 {self.generation} 代冲破历史光门！实时推进 {lead.distance_m:.0f}m (+{lead.distance_m - self.record_distance_m:.0f}m)"
            )

        any_alive = any(c.alive for c in self.candidates)
        pure_slots = [c for c in self.candidates if c.guided_alpha <= 0.0]
        any_pure_alive = any(c.alive for c in pure_slots) if pure_slots else any_alive
        if any_pure_alive:
            self._pure_dead_grace_steps = 0
        else:
            self._pure_dead_grace_steps += 1
        # 当所有纯神经网络候选车已结束时，仅保留陪练车多示范 4.5 秒（足够演示如何攻克刚撞毁的弯道）即刻结算下一代，避免空等
        guide_grace_done = (not any_pure_alive) and self._pure_dead_grace_steps >= 90
        if (not any_alive) or guide_grace_done or self._gen_steps >= self.gen_max_steps:
            self._finish_generation()
            return True
        return False

    def _step_visual_subframe(self) -> bool:
        """推进 1 个 60 Hz 视觉子步（2 个 120 Hz C++ 子步）；每 3 次完成 1 个 20 Hz 决策帧。"""
        phase = self._sub_phase
        if phase < 2:
            def _step_sub_chunk(chunk: list[_CandidateSlot]) -> None:
                for slot in chunk:
                    if not slot.alive:
                        continue
                    if phase == 0 or slot.pending_control is None:
                        act, raw_act = self._predict_slot_action(slot)
                        slot.pending_action = act
                        slot.last_raw_action = raw_act
                        slot.pending_control = action_to_control(act)
                        slot.last_action = act
                    slot.env.sim.step_fast_control(slot.pending_control, substeps=2, dt=FIXED_DT, extract_obs=False)
                    # 实时刷新推进里程用于 HUD 平滑滚动
                    raw = slot.env.sim._raw
                    cur_s = float(raw.road_s)
                    if slot.env.track == "coastal":
                        est = slot.env._progress_m + float(slot.env.sim.road.delta(cur_s, slot.env._prev_s))
                    else:
                        est = slot.env._progress_m + (cur_s - slot.env._prev_s)
                    slot.distance_m = max(slot.distance_m, est)

            futs = [self._pool.submit(_step_sub_chunk, chunk) for chunk in self._slot_chunks]
            for fut in futs:
                fut.result()
            self._sub_phase = phase + 1
            self._gen_sim_time += self._visual_dt
            return False

        # phase == 2：推进末尾 2 拍物理并完成完整 20 Hz 决策帧结算
        def _finish_chunk(chunk: list[_CandidateSlot]) -> int:
            n = 0
            for slot in chunk:
                if not slot.alive:
                    if slot.crashed:
                        slot.crash_age_s += 0.05
                    continue
                if slot.pending_action is not None:
                    act = slot.pending_action
                    raw_act = slot.last_raw_action if slot.last_raw_action is not None else act
                else:
                    act, raw_act = self._predict_slot_action(slot)
                stepped_one = self._finish_slot_control_frame(slot, act, raw_act, substeps=2)
                if slot.slot_id < self.population:
                    n += stepped_one
            return n

        futs = [self._pool.submit(_finish_chunk, chunk) for chunk in self._slot_chunks]
        stepped_total = sum(fut.result() for fut in futs)
        self._sub_phase = 0
        return self._after_control_frame(stepped_total)

    def _step_one_control_frame(self) -> bool:
        """并行推进 1 个完整 20 Hz 决策帧（6 x 120 Hz C++ 物理步），返回是否触发了世代结算。"""
        if self._sub_phase != 0:
            # 若正处于视觉子步中途，补齐剩余子步保持 20 Hz 帧完整对齐
            gen_done = False
            while self._sub_phase != 0:
                gen_done = self._step_visual_subframe() or gen_done
            return gen_done

        def _step_chunk(chunk: list[_CandidateSlot]) -> int:
            n = 0
            for slot in chunk:
                if not slot.alive:
                    if slot.crashed:
                        slot.crash_age_s += 0.05
                    continue
                act, raw_act = self._predict_slot_action(slot)
                stepped_one = self._finish_slot_control_frame(slot, act, raw_act, substeps=6)
                if slot.slot_id < self.population:
                    n += stepped_one
            return n

        futs = [self._pool.submit(_step_chunk, chunk) for chunk in self._slot_chunks]
        stepped_total = sum(fut.result() for fut in futs)
        return self._after_control_frame(stepped_total)

    def _slot_rank(self, slot: _CandidateSlot) -> tuple:
        avg_spd = slot.speed_sum_kmh / max(1, slot.steps)
        clean = int(slot.collisions == 0 and slot.solver_issues == 0 and not slot.crashed)
        passed_ch = 0
        if self.challenge is not None:
            res = evaluate_challenge_outcome(
                self.challenge,
                distance_m=slot.distance_m,
                elapsed_s=slot.steps * 0.05,
                avg_speed_kmh=avg_spd,
                collisions=slot.collisions,
                overtakes=slot.overtakes,
                solver_issues=slot.solver_issues,
            )
            passed_ch = int(res["passed"])
        if slot.solver_issues > 0:
            return (-slot.solver_issues, 0, slot.distance_m, avg_spd)
        # 通关个体永远第一；高里程且保持合理均速的零碰个体其次；杜绝「弯前刹停龟爬零碰」锁死探索
        if passed_ch:
            return (0, 2, slot.distance_m + 40.0 * slot.overtakes, avg_spd)
        min_clean_spd = (
            max(48.0, float(self.challenge.min_speed_kmh) * 0.85)
            if self.challenge is not None
            else 52.0
        )
        if clean and slot.distance_m >= min(280.0, self.target_distance_m * 0.70) and avg_spd >= min_clean_spd:
            return (0, 1, slot.distance_m + 35.0 * slot.overtakes, avg_spd)
        prog_score = (
            slot.distance_m
            + 25.0 * slot.overtakes
            + 0.45 * avg_spd
            + (45.0 if clean and avg_spd >= 42.0 else 0.0)
            - 25.0 * slot.collisions
        )
        if slot.crashed and slot.termination_reason == "offroad":
            prog_score -= 18.0
        return (0, 0, prog_score, avg_spd)

    def _slot_fitness(self, slot: _CandidateSlot) -> float:
        avg_spd = slot.speed_sum_kmh / max(1, slot.steps)
        fit = slot.distance_m + 0.12 * slot.total_reward + 28.0 * slot.overtakes + 0.4 * avg_spd
        if slot.collisions > 0:
            fit -= 35.0 * slot.collisions
        if slot.crashed and slot.termination_reason == "offroad":
            fit -= 25.0
        if slot.solver_issues > 0:
            fit -= 300.0 * slot.solver_issues
        if slot.finished:
            fit += 140.0
        return float(fit)

    def _fleet_awr_update(self, ranked: list[_CandidateSlot]) -> None:
        """利用本代 12 辆车产出的密集轨迹执行群体优势加权策略梯度更新（AWR），直接教网络过弯与避险。"""
        ep_chunks: list[tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]] = []
        for slot in self.candidates:
            if len(slot.traj_obs) < 6 or slot.solver_issues > 0:
                continue
            # 剔除撞墙/冲出路面前最后 30 帧（1.5 秒导致事故的错误动作），避免脏动作稀释梯度
            trim_n = len(slot.traj_obs)
            if slot.crashed and trim_n > 18:
                trim_n = max(6, trim_n - 30)
                if trim_n < 10 and self.init_mode == "scratch":
                    continue
            x = np.clip(
                (np.asarray(slot.traj_obs[:trim_n], dtype=np.float32) - self.obs_mean) * self._inv_safe_std,
                -4.0,
                4.0,
            )
            a = np.clip(np.asarray(slot.traj_act[:trim_n], dtype=np.float32), -0.98, 0.98)
            r = np.asarray(slot.traj_rew[:trim_n], dtype=np.float32)
            t_arr = np.asarray(slot.traj_term[:trim_n], dtype=bool)
            ep_chunks.append((x, a, r, t_arr))

        if not ep_chunks:
            return

        # 合并最多 2 条历史最佳轨迹防灾难性遗忘
        all_chunks = [*ep_chunks, *self._elite_replay]

        def _compute_adv_returns(chunks):
            xs, acts, advs, rets = [], [], [], []
            for x, a, r, t_arr in chunks:
                n = len(r)
                v = _mlp_forward_cache(x, self._value_net, tanh_out=False)[0][:, 0]
                v_next = np.zeros(n, dtype=np.float32)
                if n > 1:
                    v_next[:-1] = v[1:]
                if not t_arr[-1]:
                    v_next[-1] = v[-1]
                dones = np.zeros(n, dtype=bool)
                dones[-1] = True
                adv = _advantages(r, v, v_next, dones, gamma=0.98, lam=0.92)
                xs.append(x)
                acts.append(a)
                advs.append(adv)
                rets.append(adv + v)
            return (
                np.concatenate(xs, axis=0),
                np.concatenate(acts, axis=0),
                np.concatenate(advs, axis=0),
                np.concatenate(rets, axis=0),
            )

        x_all, a_all, _, ret_all = _compute_adv_returns(all_chunks)
        n_total = len(x_all)
        if n_total < 16:
            return

        # 1. 先更新轻量 32 维 Critic（采样上限 1024 帧控制换代计算 < 12ms）
        bs = 256
        if n_total > 1024:
            sub_idx = self.rng.choice(n_total, size=1024, replace=False)
            x_fit, ret_fit = x_all[sub_idx], ret_all[sub_idx]
        else:
            x_fit, ret_fit = x_all, ret_all
        v_epochs = 5 if not self._critic_warmed else 3
        for _ in range(v_epochs):
            perm = self.rng.permutation(len(x_fit))
            for st in range(0, len(x_fit), bs):
                idx = perm[st : st + bs]
                xb = x_fit[idx]
                rb = ret_fit[idx]
                vp, vc = _mlp_forward_cache(xb, self._value_net, tanh_out=False)
                dv = (2.0 / len(xb)) * (vp - rb[:, None])
                gv = _mlp_backward(dv, vc, self._value_net, tanh_out=False)
                self._opt_v.step(self._value_net, gv, max_norm=1.5)
        self._critic_warmed = True

        # 2. 用校准后的 Critic 重算优势，保留全部正优势轨迹并均匀覆盖直道+入弯+弯心+出弯全路段
        x_all, a_all, adv_all, _ = _compute_adv_returns(all_chunks)
        adv_std = float(np.std(adv_all))
        if adv_std < 1e-5:
            return
        adv_norm = (adv_all - float(np.mean(adv_all))) / (adv_std + 1e-6)
        keep = adv_norm > -0.05
        if int(np.sum(keep)) < 12:
            return
        xk = x_all[keep]
        ak = a_all[keep]
        wk = np.clip(np.exp(np.clip(adv_norm[keep] * 1.10, -1.5, 2.5)), 0.25, 12.0).astype(np.float32)

        # 额外将本代最远完整无碰轨迹全路段纳入均匀监督，防止高直道奖励挤掉低速急弯关键帧
        best_traj_slot = max(
            (s for s in self.candidates if len(s.traj_obs) >= 12 and s.solver_issues == 0),
            key=self._slot_rank,
            default=ranked[0] if ranked else None,
        )
        if best_traj_slot is not None and len(best_traj_slot.traj_obs) >= 12:
            bx = np.clip(
                (np.asarray(best_traj_slot.traj_obs, dtype=np.float32) - self.obs_mean) * self._inv_safe_std,
                -4.0,
                4.0,
            )
            ba = np.clip(np.asarray(best_traj_slot.traj_act, dtype=np.float32), -0.98, 0.98)
            bw_base = 5.0 if (best_traj_slot.collisions == 0 and self.init_mode == "scratch") else (
                3.0 if best_traj_slot.collisions == 0 else 1.2
            )
            bw = np.full(len(bx), bw_base, dtype=np.float32)
            # 重点加权弯道高曲率帧（obs[20..22]）与居中修正帧，加速学会弯前减速与入弯转向
            curv_mag = np.max(np.abs(bx[:, 20:23]), axis=1)
            bw = bw * np.where(curv_mag > 0.35, 2.4, 1.0)
            xk = np.concatenate([xk, bx], axis=0)
            ak = np.concatenate([ak, ba], axis=0)
            wk = np.concatenate([wk, bw], axis=0)

        # 按权重比例随机抽样最多 512 帧（均匀覆盖直道与弯道全段，且将换代计算压在 20ms 左右）
        if len(xk) > 512:
            probs = wk.astype(np.float64)
            probs /= float(np.sum(probs))
            sub = self.rng.choice(len(xk), size=512, replace=False, p=probs)
            xk = xk[sub]
            ak = ak[sub]
            wk = wk[sub]
        wk /= float(np.mean(wk)) + 1e-6

        anchor = {k: self.center_params[k].copy() for k in WEIGHT_NAMES}
        l2_anchor = 0.002 if self.init_mode == "scratch" else 0.008
        n_keep = len(xk)
        pi_epochs = 12 if self.init_mode == "scratch" else 6
        for _ in range(pi_epochs):
            perm = self.rng.permutation(n_keep)
            for st in range(0, n_keep, bs):
                idx = perm[st : st + bs]
                xb = xk[idx]
                yb = ak[idx]
                wb = wk[idx][:, None]
                pred, cache = _mlp_forward_cache(xb, self.center_params, tanh_out=True)
                diff = pred - yb
                d_out = (2.0 / max(1.0, float(np.sum(wb)))) * wb * diff
                grads = _mlp_backward(d_out, cache, self.center_params, tanh_out=True)
                for k in WEIGHT_NAMES:
                    grads[k] += l2_anchor * (self.center_params[k] - anchor[k])
                self._opt_pi.step(self.center_params, grads, max_norm=2.0)

        if best_traj_slot is not None and len(best_traj_slot.traj_obs) >= 12:
            tx = np.clip(
                (np.asarray(best_traj_slot.traj_obs, dtype=np.float32) - self.obs_mean) * self._inv_safe_std,
                -4.0,
                4.0,
            )
            ta = np.clip(np.asarray(best_traj_slot.traj_act, dtype=np.float32), -0.98, 0.98)
            tr = np.asarray(best_traj_slot.traj_rew, dtype=np.float32)
            tt = np.asarray(best_traj_slot.traj_term, dtype=bool)
            self._elite_replay.append((tx, ta, tr, tt))
            if len(self._elite_replay) > 2:
                self._elite_replay = self._elite_replay[-2:]

    def _finish_generation(self) -> None:
        """结算当前代：仅从纯神经网络候选车评选冠军，并融合群体 AWR + 精英 ES 发起下一代。"""
        gen_solver = sum(c.solver_issues for c in self.candidates)
        self.total_solver_issues += gen_solver
        pure_slots = [c for c in self.candidates if c.guided_alpha <= 0.0] or self.candidates
        ranked = sorted(pure_slots, key=self._slot_rank, reverse=True)
        champ = ranked[0]
        champ_rank = self._slot_rank(champ)
        champ_speed = champ.speed_sum_kmh / max(1, champ.steps)
        prev_record = self.record_distance_m

        if self.baseline_distance_m is None:
            self.baseline_distance_m = round(champ.distance_m, 1)

        improved = champ_rank > self.best_rank_key and champ.solver_issues == 0
        if improved:
            self.prev_best_params = {k: v.copy() for k, v in self.best_params.items()}
            self.best_params = {k: v.copy() for k, v in champ.params.items()}
            self.best_rank_key = champ_rank
            self.record_distance_m = max(self.record_distance_m, champ.distance_m)
            self.best_speed_kmh = champ_speed
            self.best_collisions = champ.collisions
            self.best_overtakes = champ.overtakes
            self._stagnant_gens = 0
        else:
            self._stagnant_gens += 1
            if self.generation == 1:
                self.record_distance_m = max(self.record_distance_m, champ.distance_m)
                self.best_speed_kmh = champ_speed

        self.history_points.append(round(self.record_distance_m, 1))
        if len(self.history_points) > 48:
            self.history_points = self.history_points[-48:]

        # 检查课题是否在本代通关
        just_cleared = False
        if self.challenge is not None and not self.challenge_cleared:
            outcome = evaluate_challenge_outcome(
                self.challenge,
                distance_m=champ.distance_m,
                elapsed_s=champ.steps * 0.05,
                avg_speed_kmh=champ_speed,
                collisions=champ.collisions,
                overtakes=champ.overtakes,
                solver_issues=champ.solver_issues,
            )
            if outcome["passed"]:
                self.challenge_cleared = True
                self.challenge_clear_gen = self.generation
                just_cleared = True

        # 1. 群体在线 AWR 策略梯度更新（利用 12 车密集轨迹精准反向传播学习弯道转向与控速）
        self._fleet_awr_update(ranked)

        # 2. 仅当纯神经网络 ES 探索车产生真实突破时才向其融合，绝不用高维噪声或旧撞墙权重冲刷 AWR 梯度
        if improved and champ.slot_id != 0 and champ.noise is not None:
            for k in WEIGHT_NAMES:
                self.center_params[k] = (
                    0.65 * self.center_params[k] + 0.35 * champ.params[k]
                ).astype(np.float32)

        # 连续 2 代无突破时自动脉冲放大探索步长，突破局部瓶颈
        if self._stagnant_gens >= 2:
            self._sigma = min(0.20, self._sigma * 1.25)
            self._stagnant_gens = 0
        else:
            min_sigma = 0.032 if self.init_mode != "scratch" else 0.055
            self._sigma = max(min_sigma, self._sigma * 0.96)

        if just_cleared and self.challenge is not None:
            self._emit_banner(
                f"课题通关！第 {self.generation} 代零碰冲过 {self.challenge.target_distance_m:.0f}m（{champ_speed:.0f} km/h）"
            )
        elif improved and prev_record > 1.0:
            delta = self.record_distance_m - prev_record
            self._emit_banner(
                f"第 {self.generation} 代进化成功！新纪录 {self.record_distance_m:.0f}m (+{delta:.0f}m · {champ_speed:.0f} km/h)"
            )
        else:
            alive_clean = sum(1 for c in self.candidates if c.collisions == 0 and not c.crashed)
            self._emit_banner(
                f"第 {self.generation} 代结算：最远 {champ.distance_m:.0f}m | 零碰 {alive_clean}/{self.population} 车 -> 第 {self.generation + 1} 代变异发车"
            )

        self.generation += 1
        self._spawn_generation_weights()
        self._reset_all_envs()

    def _emit_banner(self, text: str) -> None:
        self.banner_text = str(text)
        self._banner_seq += 1

    def set_speed_multiplier(self, mult: float) -> float:
        m = float(mult)
        if m <= 1.25:
            self.speed_multiplier = 1.0
        elif m <= 3.0:
            self.speed_multiplier = 2.0
        else:
            self.speed_multiplier = 4.0
        return self.speed_multiplier

    def toggle_pause(self) -> bool:
        self.paused = not self.paused
        return self.paused

    def step_realtime(self, wall_dt: float) -> int:
        """按墙钟时间与倍速推进若干个 60 Hz 视觉子步（每 3 步 = 1 个 20 Hz 决策帧），返回推进的子步数。"""
        if self.paused:
            return 0
        dt = max(0.0, min(0.05, float(wall_dt))) * self.speed_multiplier
        self._accum_sim_dt = min(self._accum_sim_dt + dt, 0.25)
        subframes = 0
        # 高倍速下若累积满整控制帧且处于相位 0，直接跑整控制帧降低调度次数；否则按 60 Hz 视觉子步丝滑推进
        max_subframes = 12
        while self._accum_sim_dt + 1e-9 >= self._visual_dt and subframes < max_subframes:
            if self._sub_phase == 0 and self._accum_sim_dt + 1e-9 >= 0.05 and self.speed_multiplier >= 3.5:
                self._accum_sim_dt -= 0.05
                self._step_one_control_frame()
                subframes += 3
            else:
                self._accum_sim_dt -= self._visual_dt
                self._step_visual_subframe()
                subframes += 1
        return subframes

    def next_step_sleep_s(self) -> float:
        """返回距离下一视觉子步的建议休眠秒数，避免主循环空转。"""
        if self.paused:
            return 0.008
        rem_sim = max(0.0, self._visual_dt - self._accum_sim_dt)
        rem_wall = rem_sim / max(1.0, self.speed_multiplier)
        return min(0.004, max(0.0005, rem_wall * 0.6))

    def leader_slot(self) -> _CandidateSlot:
        if 0 <= self.focus_slot < len(self.candidates):
            return self.candidates[self.focus_slot]
        # 领跑镜头与实时里程仅追踪纯神经网络候选车（跳过陪练探索槽）
        pure = [c for c in self.candidates if c.guided_alpha <= 0.0] or self.candidates
        alive = [c for c in pure if c.alive]
        pool = alive if alive else pure
        return max(pool, key=lambda c: (c.collisions == 0, c.distance_m))

    def leader_snapshot(self):
        lead = self.leader_slot()
        return lead.env.sim.snapshot()

    def leader_sim(self):
        return self.leader_slot().env.sim

    def leader_action(self) -> np.ndarray:
        lead = self.leader_slot()
        return lead.last_action if lead.last_action is not None else np.zeros(2, dtype=np.float32)

    def build_best_policy(self) -> MLPPolicyRuntime:
        return MLPPolicyRuntime(
            W0=self.best_params["W0"].copy(),
            b0=self.best_params["b0"].copy(),
            W1=self.best_params["W1"].copy(),
            b1=self.best_params["b1"].copy(),
            W2=self.best_params["W2"].copy(),
            b2=self.best_params["b2"].copy(),
            obs_mean=self.obs_mean.copy(),
            obs_std=self.obs_std.copy(),
            metadata={
                "source": "live_evolution",
                "scenario_id": self.scenario.id,
                "surface_id": self.surface.id,
                "generation": self.generation,
                "record_distance_m": round(self.record_distance_m, 1),
            },
        )

    def best_weights_dict(self) -> dict[str, np.ndarray]:
        return {
            **{k: self.best_params[k].copy() for k in WEIGHT_NAMES},
            "obs_mean": self.obs_mean.copy(),
            "obs_std": self.obs_std.copy(),
        }

    def fleet_entries(self) -> list[dict]:
        """导出用于 UE5 AIFLEET 渲染的所有候选车 + 上代冠军参考车位姿（跳过领跑车自身，领跑车由 SNAP 渲染）。"""
        lead = self.leader_slot()
        entries: list[dict] = []
        wheel_r = float(lead.env.vehicle_config.wheel_radius)
        com_h = float(lead.env.vehicle_config.center_of_mass_height)

        def _extract(slot: _CandidateSlot, role: int, label: str, skin_idx: int) -> dict | None:
            if slot.crashed and slot.crash_age_s > 1.25:
                return None
            raw = slot.env.sim._raw
            origin_y = float(raw.origin_y)
            wx = float(raw.ref_position[0])
            wy = float(raw.ref_position[1]) + origin_y
            wz = (
                sum(float(raw.wheel_pos[w][2]) for w in range(4)) * 0.25
            ) - wheel_r
            if not math.isfinite(wz):
                wz = float(raw.ref_position[2]) - com_h
            steer_deg = 0.5 * (float(raw.wheel_steering[0]) + float(raw.wheel_steering[1]))
            return {
                "slot_id": slot.slot_id,
                "wx": wx,
                "wy": wy,
                "wz": wz,
                "heading": float(raw.heading),
                "pitch": float(raw.pitch),
                "roll": float(raw.roll),
                "speed": float(raw.speed),
                "steer": steer_deg,
                "role": role,  # 0=候选存活(青), 1=领跑(金), 2=撞毁(红), 3=上代参考(银), 4=锦标赛实体车
                "skin_idx": skin_idx,
                "label": label,
            }

        # 其余 11 辆候选车（领跑车本身由 SNAP 主车渲染，保证镜头与音效一致）
        for slot in self.candidates:
            if slot.slot_id == lead.slot_id:
                continue
            role = 2 if slot.crashed else 0
            lbl = "淘汰" if slot.crashed else (f"#{slot.slot_id + 1}" if slot.slot_id < 4 else "")
            item = _extract(slot, role, lbl, slot.slot_id % 6)
            if item is not None:
                entries.append(item)

        # 上代冠军银色参考车（第 2 代起显示）
        if self.generation >= 2 and not (self.ref_slot.crashed and self.ref_slot.crash_age_s > 1.25):
            ref_item = _extract(self.ref_slot, 3, f"上代冠军({self.record_distance_m:.0f}m)", 0)
            if ref_item is not None:
                entries.append(ref_item)
        return entries

    def gate_markers(self) -> list[dict]:
        """返回历史最远推进 3D 光门与课题终点龙门世界坐标。"""
        road = self.candidates[0].env.sim.road
        markers: list[dict] = []
        if self.record_distance_m >= 40.0:
            x, y, z, hdg = _road_pose_at(road, self._start_s + self.record_distance_m)
            markers.append({
                "kind": 0,  # 0=历史最远纪录光门(青/绿)
                "wx": x,
                "wy": y,
                "wz": z,
                "heading": hdg,
                "dist_m": round(self.record_distance_m, 1),
                "label": f"历史纪录 {self.record_distance_m:.0f}m",
            })
        if self.challenge is not None:
            tx, ty, tz, thdg = _road_pose_at(road, self._start_s + self.challenge.target_distance_m)
            markers.append({
                "kind": 1,  # 1=课题终点龙门(金)
                "wx": tx,
                "wy": ty,
                "wz": tz,
                "heading": thdg,
                "dist_m": round(self.challenge.target_distance_m, 1),
                "label": f"终点门 {self.challenge.target_distance_m:.0f}m",
            })
        return markers

    def hud_state(self) -> dict:
        lead = self.leader_slot()
        alive_count = sum(1 for c in self.candidates if c.alive)
        base = self.baseline_distance_m if self.baseline_distance_m is not None else 0.0
        delta = max(0.0, self.record_distance_m - base)
        return {
            "active": True,
            "generation": self.generation,
            "alive": alive_count,
            "total": self.population,
            "lead_m": round(lead.distance_m, 1),
            "record_m": round(self.record_distance_m, 1),
            "delta_m": round(delta, 1),
            "target_m": round(self.target_distance_m, 1),
            "speed_mult": self.speed_multiplier,
            "paused": self.paused,
            "challenge_id": self.challenge.id if self.challenge is not None else "",
            "challenge_title": self.challenge.title if self.challenge is not None else self.scenario.short_name,
            "challenge_cleared": self.challenge_cleared,
            "banner_seq": self._banner_seq,
            "banner": self.banner_text,
            "total_steps": self._total_env_steps,
            "solver_issues": self.total_solver_issues,
            "history": list(self.history_points[-24:]),
        }

    def close(self) -> None:
        self._pool.shutdown(wait=False)
        for slot in self.candidates:
            slot.env.close()
        self.ref_slot.env.close()
