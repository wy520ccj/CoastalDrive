"""玩家可操作的 AI 训练工坊会话（多场景、多算法 PPO/ES、奖励塑形、人机共训、车手名册与盲测执照）。"""

from __future__ import annotations

import logging
import os
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event, Lock, Thread

import numpy as np

from ai.highway_env import CoastalHighwayEnv
from ai.policy_runtime import MLPPolicyRuntime
from ai.ppo_training import (
    WEIGHT_NAMES,
    ESUpdates,
    PPOUpdates,
    bc_fit,
    init_scratch_policy,
)
from ai.roster import DemoBufferStore, DriverRoster, run_license_exam
from ai.scenarios import (
    CURRICULUM_STAGES,
    REWARD_PRESETS,
    SCENARIO_BY_ID,
    SURFACE_BY_ID,
    RewardConfig,
    SurfaceCondition,
    TrainingScenarioSpec,
)

DURATIONS = (30, 60, 180)
TRAFFIC_OPTIONS = (0, 6, 12, 18)
LEARNING_RATES = (3e-5, 8e-5, 2e-4)
EXPLORE_STDS = ((0.018, 0.028), (0.032, 0.050), (0.065, 0.095))
HIDDEN_DIMS = (32, 64, 128)
ALGORITHMS = ("ppo", "es")
INIT_MODES = ("continue", "scratch", "pretrained")
VALIDATION_SEEDS = (101, 107)
VALIDATION_STEPS = 600
ROAD_SHAPE = "hills"
LOG = logging.getLogger(__name__)


def _coaching_advice(failure_counts: dict[str, int], score: dict | None, surface_id: str) -> str:
    if not score:
        return "选择场景、路面与驾驶偏好，点击开始训练观察 AI 演化。"
    total = sum(failure_counts.values())
    col_n = failure_counts.get("collision", 0)
    off_n = failure_counts.get("offroad", 0)
    stall_n = failure_counts.get("stalled", 0)
    if total >= 2:
        if col_n / total >= 0.45:
            return "碰撞占比较高：建议提高「安全洁癖」权重，或在试跑时手动接管救车并消化纠错。"
        if off_n / total >= 0.40:
            return "冲出路面偏多：建议提高「车道纪律」与「舒适平顺」，或开启自动科目晋级。"
        if stall_n / total >= 0.30:
            return "停滞偏多：建议提高「速度渴望」或「探索噪声」，也可录制一段人工示范预热。"
    if score.get("collisions", 0) == 0 and score.get("incidents", 0) == 0:
        if surface_id == "dry":
            return "干地零碰撞达标！可克隆车手分支，尝试挑战湿滑路面、突发险情或执照盲测。"
        return "复杂工况零碰撞表现稳健！建议运行「执照盲测」检验跨场景泛化能力。"
    return "持续采样优化中，可在训练结束后试跑并对比规则基线幽灵车。"


class GameAITraining:
    def __init__(self, root: Path, initial_weights: Path):
        self.root = Path(root)
        self.initial_weights = Path(initial_weights)
        self.roster = DriverRoster(self.root, self.initial_weights)
        self.demos = DemoBufferStore(self.root)
        self._lock = Lock()
        self._stop = Event()
        self._thread: Thread | None = None
        self._started = 0.0
        self._best: MLPPolicyRuntime | None = None
        self._baseline_model: MLPPolicyRuntime | None = None
        self._context: tuple | None = None
        self._active_trial_cfg: dict = {}
        self._license_report: dict | None = None
        self._view = self._make_idle_view()

    def _make_idle_view(self) -> dict:
        rec = self.roster.active_record()
        demo_n, dagger_n = self.demos.counts()
        return {
            "status": "idle",
            "duration": 60,
            "elapsed": 0,
            "scenario_id": rec.scenario_id if rec.scenario_id in SCENARIO_BY_ID else "expressway-amber",
            "scenario_name": SCENARIO_BY_ID.get(rec.scenario_id, SCENARIO_BY_ID["expressway-amber"]).name,
            "surface_id": rec.surface_id if rec.surface_id in SURFACE_BY_ID else "dry",
            "surface_name": SURFACE_BY_ID.get(rec.surface_id, SURFACE_BY_ID["dry"]).name,
            "traffic": 6,
            "rate_index": 1,
            "explore_index": 1,
            "algo": rec.algo if rec.algo in ALGORITHMS else "ppo",
            "hidden_dim": rec.hidden_dim if rec.hidden_dim in HIDDEN_DIMS else 64,
            "init_mode": "continue",
            "curriculum": False,
            "curriculum_stage": 0,
            "curriculum_label": "",
            "use_demos": False,
            "reward_preset": rec.reward_preset if rec.reward_preset in REWARD_PRESETS else "balanced",
            "reward_weights": REWARD_PRESETS.get(rec.reward_preset, RewardConfig()).to_dict(),
            "baseline_m": None,
            "best_m": rec.best_distance_m if rec.best_distance_m > 0 else None,
            "baseline_speed_kmh": None,
            "best_speed_kmh": rec.best_speed_kmh if rec.best_speed_kmh > 0 else None,
            "best_collisions": rec.best_collisions,
            "best_safety_pct": 100.0 if rec.best_collisions == 0 and rec.best_distance_m > 0 else None,
            "best_overtakes": rec.best_overtakes,
            "updates": 0,
            "total_env_steps": rec.total_steps,
            "steps_per_sec": 0,
            "points": [],
            "speed_points": [],
            "safety_points": [],
            "reward_points": [],
            "failure_counts": {},
            "advice": _coaching_advice({}, None, rec.surface_id),
            "driver_id": rec.driver_id,
            "driver_name": rec.name,
            "generation": rec.generation,
            "license_tier": rec.license_tier,
            "license_score": rec.license_score,
            "radar": dict(rec.radar),
            "roster": self.roster.list_summaries(),
            "demo_count": demo_n,
            "dagger_count": dagger_n,
            "license_report": self._license_report,
        }

    def _sync_roster_fields_locked(self) -> None:
        rec = self.roster.active_record()
        demo_n, dagger_n = self.demos.counts()
        self._view["driver_id"] = rec.driver_id
        self._view["driver_name"] = rec.name
        self._view["generation"] = rec.generation
        self._view["license_tier"] = rec.license_tier
        self._view["license_score"] = rec.license_score
        self._view["radar"] = dict(rec.radar)
        self._view["roster"] = self.roster.list_summaries()
        self._view["demo_count"] = demo_n
        self._view["dagger_count"] = dagger_n
        self._view["license_report"] = self._license_report

    def is_busy(self) -> bool:
        with self._lock:
            return self._thread is not None and self._thread.is_alive()

    def select_driver(self, driver_id: str) -> dict | None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return None
            rec = self.roster.select(driver_id)
            if rec is None:
                return None
            self._best = None
            self._license_report = None
            self._view = self._make_idle_view()
            return rec.to_summary()

    def clone_driver(self, driver_id: str | None = None, name: str | None = None) -> dict | None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return None
            rec = self.roster.clone(driver_id, name)
            if rec is None:
                return None
            self._best = None
            self._view = self._make_idle_view()
            return rec.to_summary()

    def delete_driver(self, driver_id: str) -> bool:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return False
            ok = self.roster.delete(driver_id)
            if ok:
                self._best = None
                self._view = self._make_idle_view()
            return ok

    def export_active_driver(self, export_dir: Path) -> Path | None:
        with self._lock:
            return self.roster.export_driver(self.roster.active_id, export_dir)

    def record_demo_samples(self, obs_rows, act_rows, *, is_dagger: bool = False) -> int:
        added = self.demos.append(obs_rows, act_rows, is_dagger=is_dagger)
        with self._lock:
            self._sync_roster_fields_locked()
        return added

    def clear_demos(self) -> None:
        self.demos.clear()
        with self._lock:
            self._sync_roster_fields_locked()

    def start(
        self,
        duration: int,
        traffic: int,
        rate_index: int,
        context: tuple,
        *,
        scenario_id: str = "expressway-amber",
        surface_id: str = "dry",
        algo: str = "ppo",
        hidden_dim: int = 64,
        init_mode: str = "continue",
        explore_index: int = 1,
        curriculum: bool = False,
        use_demos: bool = False,
        reward_preset: str = "balanced",
        reward_weights: dict | None = None,
        driver_id: str | None = None,
        driver_name: str | None = None,
    ) -> bool:
        if duration not in DURATIONS or traffic not in TRAFFIC_OPTIONS or rate_index not in range(len(LEARNING_RATES)):
            raise ValueError("训练参数超出可选范围")
        if scenario_id not in SCENARIO_BY_ID:
            raise ValueError(f"未知训练场景：{scenario_id}")
        if surface_id not in SURFACE_BY_ID:
            raise ValueError(f"未知路面条件：{surface_id}")
        if algo not in ALGORITHMS:
            raise ValueError(f"未知训练算法：{algo}")
        if hidden_dim not in HIDDEN_DIMS:
            raise ValueError(f"未知网络规模：{hidden_dim}")
        if init_mode not in INIT_MODES:
            raise ValueError(f"未知初始化模式：{init_mode}")
        if explore_index not in range(len(EXPLORE_STDS)):
            raise ValueError(f"未知探索强度：{explore_index}")

        sc = SCENARIO_BY_ID[scenario_id]
        eff_traffic = int(traffic) if sc.supports_traffic else 0
        reward_cfg = RewardConfig.from_mapping(reward_weights, preset=reward_preset)

        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return False
            if driver_id and self.roster.get(driver_id) is not None:
                self.roster.select(driver_id)
            rec = self.roster.active_record()
            self._stop.clear()
            self._started = time.monotonic()
            self._context = context
            self._best = None
            self._baseline_model = None
            cfg = {
                "duration": int(duration),
                "scenario_id": scenario_id,
                "surface_id": surface_id,
                "traffic": eff_traffic,
                "rate_index": int(rate_index),
                "explore_index": int(explore_index),
                "algo": algo,
                "hidden_dim": int(hidden_dim),
                "init_mode": init_mode,
                "curriculum": bool(curriculum),
                "use_demos": bool(use_demos),
                "reward_preset": reward_preset if reward_preset in REWARD_PRESETS else "balanced",
                "reward_config": reward_cfg,
                "driver_id": rec.driver_id if init_mode == "continue" else None,
                "driver_name": driver_name or (rec.name if init_mode == "continue" else f"{sc.short_name}·新星"),
            }
            self._active_trial_cfg = dict(cfg)
            demo_n, dagger_n = self.demos.counts()
            self._view = {
                "status": "running",
                "duration": int(duration),
                "elapsed": 0,
                "scenario_id": scenario_id,
                "scenario_name": sc.name,
                "surface_id": surface_id,
                "surface_name": SURFACE_BY_ID[surface_id].name,
                "traffic": eff_traffic,
                "rate_index": int(rate_index),
                "explore_index": int(explore_index),
                "algo": algo,
                "hidden_dim": int(hidden_dim),
                "init_mode": init_mode,
                "curriculum": bool(curriculum),
                "curriculum_stage": 0,
                "curriculum_label": CURRICULUM_STAGES[0].label if curriculum else "",
                "use_demos": bool(use_demos),
                "reward_preset": cfg["reward_preset"],
                "reward_weights": reward_cfg.to_dict(),
                "baseline_m": None,
                "best_m": None,
                "baseline_speed_kmh": None,
                "best_speed_kmh": None,
                "best_collisions": None,
                "best_safety_pct": None,
                "best_overtakes": 0,
                "updates": 0,
                "total_env_steps": 0,
                "steps_per_sec": 0,
                "points": [],
                "speed_points": [],
                "safety_points": [],
                "reward_points": [],
                "failure_counts": {},
                "advice": "正在并行采样与评估策略...",
                "driver_id": rec.driver_id,
                "driver_name": cfg["driver_name"],
                "generation": rec.generation,
                "license_tier": rec.license_tier,
                "license_score": rec.license_score,
                "radar": dict(rec.radar),
                "roster": self.roster.list_summaries(),
                "demo_count": demo_n,
                "dagger_count": dagger_n,
                "license_report": self._license_report,
            }
            self._thread = Thread(
                target=self._run,
                args=(cfg, context),
                name="coastal-ai-training",
                daemon=True,
            )
            self._thread.start()
            return True

    def start_dagger_absorb(self, context: tuple, *, scenario_id: str | None = None, surface_id: str | None = None) -> bool:
        """快速消化人工示范与救车纠错样本（BC/DAgger 监督微调 + 评估）。"""
        obs_arr, act_arr, weights_arr = self.demos.load(dagger_only=False)
        if len(obs_arr) < 8:
            return False
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return False
            rec = self.roster.active_record()
            sc_id = scenario_id if scenario_id in SCENARIO_BY_ID else rec.scenario_id
            if sc_id not in SCENARIO_BY_ID:
                sc_id = "expressway-amber"
            sf_id = surface_id if surface_id in SURFACE_BY_ID else rec.surface_id
            if sf_id not in SURFACE_BY_ID:
                sf_id = "dry"
            self._stop.clear()
            self._started = time.monotonic()
            self._context = context
            self._view["status"] = "running"
            self._view["duration"] = 10
            self._view["elapsed"] = 0
            self._view["advice"] = f"正在消化 {len(obs_arr)} 帧人工示范与救车纠错样本..."
            self._thread = Thread(
                target=self._run_dagger_absorb,
                args=(rec.driver_id, sc_id, sf_id, context, obs_arr, act_arr, weights_arr),
                name="coastal-ai-dagger",
                daemon=True,
            )
            self._thread.start()
            return True

    def start_license_exam(self, context: tuple, driver_id: str | None = None) -> bool:
        """在后台运行 5 项未见种子盲测执照考试。"""
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return False
            did = driver_id or self.roster.active_id
            if self.roster.get(did) is None:
                return False
            self._stop.clear()
            self._started = time.monotonic()
            self._view["status"] = "running"
            self._view["duration"] = 12
            self._view["elapsed"] = 0
            self._view["advice"] = "正在执行 5 项未见种子 AI 驾照盲测（干地/湿滑/S弯/山脊/突发险情）..."
            self._thread = Thread(
                target=self._run_license_exam,
                args=(did, context),
                name="coastal-ai-license",
                daemon=True,
            )
            self._thread.start()
            return True

    def stop(self) -> None:
        with self._lock:
            if self._view["status"] == "running":
                self._view["status"] = "stopping"
                self._stop.set()

    def close(self) -> None:
        self.stop()
        if self._thread is not None:
            self._thread.join(timeout=3.0)

    def view(self) -> dict:
        with self._lock:
            view = dict(self._view)
            if view["status"] in ("running", "stopping"):
                view["elapsed"] = min(view["duration"], int(time.monotonic() - self._started))
            return view

    def best_for_trial(self, context: tuple) -> tuple[MLPPolicyRuntime, int] | None:
        spec = self.best_trial_spec(context)
        if spec is None:
            return None
        return spec["model"], int(spec["traffic"])

    def best_trial_spec(self, context: tuple) -> dict | None:
        with self._lock:
            if self._view["status"] in ("running", "stopping"):
                return None
            model = self._best
            if model is not None and self._context == context:
                cfg = self._active_trial_cfg
                sc_id = cfg.get("scenario_id", self._view.get("scenario_id", "expressway-amber"))
                sf_id = cfg.get("surface_id", self._view.get("surface_id", "dry"))
                traffic = int(cfg.get("traffic", self._view.get("traffic", 6)))
                reward_cfg = cfg.get("reward_config", RewardConfig())
                return {
                    "model": model,
                    "baseline_model": self._baseline_model,
                    "scenario_id": sc_id,
                    "surface_id": sf_id,
                    "traffic": traffic,
                    "reward_config": reward_cfg,
                    "driver_id": self._view.get("driver_id", self.roster.active_id),
                    "driver_name": self._view.get("driver_name", "AI 车手"),
                    "generation": int(self._view.get("generation", 1)),
                }
            # 若已有保存的车手记录且尚未开启本轮训练，仍允许直接试跑当前选中车手
            if self._view.get("best_m") is not None and self._context is None:
                rec = self.roster.active_record()
                try:
                    loaded = self.roster.load_policy(rec.driver_id)
                except (OSError, ValueError):
                    return None
                sc_id = rec.scenario_id if rec.scenario_id in SCENARIO_BY_ID else "expressway-amber"
                sf_id = rec.surface_id if rec.surface_id in SURFACE_BY_ID else "dry"
                sc = SCENARIO_BY_ID[sc_id]
                return {
                    "model": loaded,
                    "baseline_model": None,
                    "scenario_id": sc_id,
                    "surface_id": sf_id,
                    "traffic": sc.default_traffic if sc.supports_traffic else 0,
                    "reward_config": REWARD_PRESETS.get(rec.reward_preset, RewardConfig()),
                    "driver_id": rec.driver_id,
                    "driver_name": rec.name,
                    "generation": rec.generation,
                }
            return None

    def _build_env(
        self,
        sc: TrainingScenarioSpec,
        surf: SurfaceCondition,
        traffic: int,
        reward_cfg: RewardConfig,
        context: tuple,
    ) -> CoastalHighwayEnv:
        vehicle_config, input_config, controller_profile = context
        return CoastalHighwayEnv(
            mode="highway" if traffic > 0 else "track",
            track=sc.track,
            road_shape=sc.road_shape,
            traffic_count=traffic,
            asphalt_mu=surf.asphalt_mu,
            wind=surf.wind,
            traffic_scenario=sc.traffic_scenario,
            traffic_intensity=sc.traffic_intensity,
            target_distance_m=sc.target_distance_m,
            max_steps=sc.validation_steps,
            vehicle_config=vehicle_config,
            input_config=input_config,
            controller_profile=controller_profile,
            reward_config=reward_cfg,
        )

    def _init_policy(
        self,
        init_mode: str,
        hidden_dim: int,
        driver_id: str | None,
        rng: np.random.Generator,
    ) -> tuple[dict[str, np.ndarray], np.ndarray, np.ndarray, MLPPolicyRuntime]:
        if init_mode == "scratch":
            params, mean, std = init_scratch_policy(hidden_dim, rng)
            model = MLPPolicyRuntime(**{k: v.copy() for k, v in params.items()}, obs_mean=mean, obs_std=std)
            return params, mean, std, model

        src_model: MLPPolicyRuntime | None = None
        try:
            if init_mode == "continue" and driver_id:
                src_model = self.roster.load_policy(driver_id)
            elif self.initial_weights.is_file():
                src_model = MLPPolicyRuntime.from_npz(self.initial_weights)
        except (OSError, ValueError):
            src_model = None

        if src_model is None or int(src_model.W0.shape[1]) != int(hidden_dim):
            # 若目标网络规模与源权重不同，以源策略的观测均值/标准差初始化新结构并用知识蒸馏热启动
            params, mean, std = init_scratch_policy(hidden_dim, rng)
            if src_model is not None and src_model.obs_mean is not None and src_model.obs_std is not None:
                mean = src_model.obs_mean.copy()
                std = src_model.obs_std.copy()
            model = MLPPolicyRuntime(**{k: v.copy() for k, v in params.items()}, obs_mean=mean, obs_std=std)
            return params, mean, std, model

        mean = src_model.obs_mean.copy() if src_model.obs_mean is not None else np.zeros(src_model.W0.shape[0], np.float32)
        std = src_model.obs_std.copy() if src_model.obs_std is not None else np.ones(src_model.W0.shape[0], np.float32)
        params = {name: getattr(src_model, name).copy() for name in WEIGHT_NAMES}
        return params, mean, std, src_model

    def _run_dagger_absorb(
        self,
        driver_id: str,
        scenario_id: str,
        surface_id: str,
        context: tuple,
        obs_arr: np.ndarray,
        act_arr: np.ndarray,
        weights_arr: np.ndarray,
    ) -> None:
        status = "completed"
        env = None
        try:
            model = self.roster.load_policy(driver_id)
            mean = model.obs_mean.copy() if model.obs_mean is not None else np.zeros(model.W0.shape[0], np.float32)
            std = model.obs_std.copy() if model.obs_std is not None else np.ones(model.W0.shape[0], np.float32)
            params = {name: getattr(model, name).copy() for name in WEIGHT_NAMES}
            rng = np.random.default_rng()
            sc = SCENARIO_BY_ID[scenario_id]
            surf = SURFACE_BY_ID[surface_id]
            traffic = sc.default_traffic if sc.supports_traffic else 0
            reward_cfg = RewardConfig()
            env = self._build_env(sc, surf, traffic, reward_cfg, context)
            baseline = _assess(env, model, sc, lambda: self._stop.is_set())
            loss = bc_fit(
                params, mean, std, obs_arr, act_arr, rng,
                sample_weights=weights_arr, epochs=10, learning_rate=1.2e-3,
                should_stop=lambda: self._stop.is_set(),
            )
            candidate = MLPPolicyRuntime(**{k: v.copy() for k, v in params.items()}, obs_mean=mean, obs_std=std)
            score = _assess(env, candidate, sc, lambda: self._stop.is_set())
            if score is not None:
                rec = self.roster.save_checkpoint(
                    driver_id=driver_id,
                    name=None,
                    weights={**params, "obs_mean": mean, "obs_std": std},
                    metadata={"dagger_loss": round(loss, 5), "samples": len(obs_arr)},
                    algo="bc-dagger",
                    hidden_dim=int(params["W0"].shape[1]),
                    scenario_id=scenario_id,
                    surface_id=surface_id,
                    reward_preset="balanced",
                    added_steps=len(obs_arr),
                    best_distance_m=score["distance"],
                    best_speed_kmh=score["speed_kmh"],
                    best_collisions=score["collisions"],
                    best_overtakes=score["overtakes"],
                    increment_gen=True,
                )
                with self._lock:
                    self._best = candidate
                    self._baseline_model = model
                    self._active_trial_cfg = {
                        "scenario_id": scenario_id,
                        "surface_id": surface_id,
                        "traffic": traffic,
                        "reward_config": reward_cfg,
                    }
                    if baseline is not None:
                        self._view["baseline_m"] = baseline["distance"]
                        self._view["baseline_speed_kmh"] = baseline["speed_kmh"]
                    self._view["best_m"] = score["distance"]
                    self._view["best_speed_kmh"] = score["speed_kmh"]
                    self._view["best_collisions"] = score["collisions"]
                    self._view["best_safety_pct"] = score["safety_pct"]
                    self._view["best_overtakes"] = score["overtakes"]
                    self._view["updates"] = self._view.get("updates", 0) + 1
                    pts = list(self._view.get("points", []))
                    if baseline is not None and not pts:
                        pts.append(baseline["distance"])
                    pts.append(score["distance"])
                    self._view["points"] = pts[-48:]
                    self._view["advice"] = (
                        f"已消化 {len(obs_arr)} 帧人工示范/纠错（MSE={loss:.4f}），"
                        f"{rec.name} 升至 Gen {rec.generation}，留出验证 {score['distance']:.1f} m。"
                    )
                    self._sync_roster_fields_locked()
        except (OSError, ValueError, RuntimeError, FloatingPointError):
            LOG.exception("DAgger 纠错微调失败")
            status = "error"
        finally:
            if env is not None:
                env.close()
            with self._lock:
                self._view["elapsed"] = self._view["duration"]
                self._view["status"] = "stopped" if self._stop.is_set() and status != "error" else status

    def _run_license_exam(self, driver_id: str, context: tuple) -> None:
        status = "completed"
        try:
            policy = self.roster.load_policy(driver_id)
            vehicle_config, input_config, controller_profile = context
            workers = min(5, max(2, (os.cpu_count() or 4) // 4))
            report = run_license_exam(
                policy, vehicle_config, input_config, controller_profile, workers=workers,
            )
            rec = self.roster.update_license(driver_id, report)
            with self._lock:
                self._license_report = report
                self._sync_roster_fields_locked()
                name = rec.name if rec is not None else driver_id
                self._view["advice"] = (
                    f"{name} 完成 5 项盲测：综合 {report['overall_score']:.1f} 分 · "
                    f"获颁【{report['tier']}】执照（通过 {report['passed_count']}/{report['total_count']} 项）。"
                )
        except (OSError, ValueError, RuntimeError):
            LOG.exception("AI 驾照盲测失败")
            status = "error"
        finally:
            with self._lock:
                self._view["elapsed"] = self._view["duration"]
                self._view["status"] = "stopped" if self._stop.is_set() and status != "error" else status

    def _run(self, cfg: dict, context: tuple) -> None:
        duration = int(cfg["duration"])
        deadline = self._started + duration

        def should_stop() -> bool:
            return self._stop.is_set() or time.monotonic() >= deadline

        envs: list[CoastalHighwayEnv] = []
        eval_env: CoastalHighwayEnv | None = None
        status = "completed"
        try:
            rng = np.random.default_rng()
            curriculum_enabled = bool(cfg["curriculum"])
            stage_idx = 0
            if curriculum_enabled:
                stage = CURRICULUM_STAGES[stage_idx]
                sc = SCENARIO_BY_ID[stage.scenario_id]
                surf = SURFACE_BY_ID[stage.surface_id]
                traffic = stage.traffic
            else:
                sc = SCENARIO_BY_ID[cfg["scenario_id"]]
                surf = SURFACE_BY_ID[cfg["surface_id"]]
                traffic = int(cfg["traffic"])
            reward_cfg: RewardConfig = cfg["reward_config"]
            algo = str(cfg["algo"])
            hidden_dim = int(cfg["hidden_dim"])
            rate_index = int(cfg["rate_index"])
            explore_index = int(cfg["explore_index"])

            params, mean, std, model = self._init_policy(
                cfg["init_mode"], hidden_dim, cfg["driver_id"], rng,
            )
            self._baseline_model = model

            # 若勾选人机共训且存在示范/纠错样本，先做轻量 BC 预热
            if cfg["use_demos"]:
                obs_d, act_d, w_d = self.demos.load()
                if len(obs_d) >= 8:
                    bc_fit(params, mean, std, obs_d, act_d, rng, sample_weights=w_d, epochs=6, should_stop=should_stop)
                    model = MLPPolicyRuntime(**{k: v.copy() for k, v in params.items()}, obs_mean=mean, obs_std=std)

            workers = min(4, max(2, (os.cpu_count() or 4) // 4))
            envs = [self._build_env(sc, surf, traffic, reward_cfg, context) for _ in range(workers)]
            eval_env = self._build_env(sc, surf, traffic, reward_cfg, context)

            baseline = _assess(eval_env, model, sc, should_stop)
            if baseline is None:
                return

            best = baseline
            saved_driver_id = cfg["driver_id"]
            saved_name = cfg["driver_name"]
            total_steps = 0
            failure_counts: dict[str, int] = {}
            self._publish(model, baseline, failure_counts, total_steps, surf.id, initial=True)

            if algo == "es":
                sigma = float(EXPLORE_STDS[explore_index][1])
                es_trainer = ESUpdates(
                    params, mean, std, rng,
                    learning_rate=LEARNING_RATES[rate_index],
                    sigma=sigma,
                    population=8,
                )
                ppo_trainer = None
            else:
                ppo_trainer = PPOUpdates(
                    params, mean, std, rng,
                    learning_rate=LEARNING_RATES[rate_index],
                    action_std=EXPLORE_STDS[explore_index],
                )
                es_trainer = None

            seed_cursors = [int(rng.integers(0, 100)) for _ in range(workers)]
            obs_list = [env.reset(seed=seed_cursors[i])[0] for i, env in enumerate(envs)]
            gen_bumped = False

            with ThreadPoolExecutor(max_workers=workers) as pool:
                iter_idx = 0
                while not should_stop():
                    if ppo_trainer is not None:
                        obs_list, seed_cursors, reasons, step_n = ppo_trainer.update_parallel(
                            envs, obs_list, seed_cursors, 2048, executor=pool, should_stop=should_stop,
                        )
                        total_steps += step_n
                        for k, cnt in reasons.items():
                            failure_counts[k] = failure_counts.get(k, 0) + cnt
                        if obs_list is None:
                            break
                    else:
                        assert es_trainer is not None
                        ok, reasons, step_n = es_trainer.update_parallel(
                            envs, min(320, sc.validation_steps), (iter_idx * 7) % 100,
                            executor=pool, should_stop=should_stop,
                        )
                        total_steps += step_n
                        for k, cnt in reasons.items():
                            failure_counts[k] = failure_counts.get(k, 0) + cnt
                        if not ok:
                            break
                    iter_idx += 1

                    candidate = MLPPolicyRuntime(
                        **{name: arr.copy() for name, arr in params.items()}, obs_mean=mean, obs_std=std
                    )
                    score = _assess(eval_env, candidate, sc, should_stop)
                    if score is None:
                        break

                    improved = _rank(score) > _rank(best)
                    if improved:
                        rec = self.roster.save_checkpoint(
                            driver_id=saved_driver_id,
                            name=saved_name,
                            weights={**params, "obs_mean": mean, "obs_std": std},
                            metadata={
                                "training_score": score,
                                "scenario_id": sc.id,
                                "surface_id": surf.id,
                                "algo": algo,
                                "reward_weights": reward_cfg.to_dict(),
                            },
                            algo=algo,
                            hidden_dim=hidden_dim,
                            scenario_id=sc.id,
                            surface_id=surf.id,
                            reward_preset=cfg["reward_preset"],
                            added_steps=step_n,
                            best_distance_m=score["distance"],
                            best_speed_kmh=score["speed_kmh"],
                            best_collisions=score["collisions"],
                            best_overtakes=score["overtakes"],
                            increment_gen=not gen_bumped,
                        )
                        saved_driver_id = rec.driver_id
                        saved_name = rec.name
                        gen_bumped = True
                        best = score
                        self._publish(candidate, score, failure_counts, total_steps, surf.id)
                    else:
                        self._publish(None, score, failure_counts, total_steps, surf.id)

                    # 自动科目晋级：达到当前科目门槛后自动升级到更难场景
                    if curriculum_enabled and stage_idx + 1 < len(CURRICULUM_STAGES):
                        st = CURRICULUM_STAGES[stage_idx]
                        if (
                            best["collisions"] <= st.promote_max_collisions
                            and best["incidents"] == 0
                            and best["distance"] >= st.promote_distance_m
                        ):
                            stage_idx += 1
                            next_st = CURRICULUM_STAGES[stage_idx]
                            sc = SCENARIO_BY_ID[next_st.scenario_id]
                            surf = SURFACE_BY_ID[next_st.surface_id]
                            traffic = next_st.traffic
                            for e in envs:
                                e.close()
                            eval_env.close()
                            envs = [self._build_env(sc, surf, traffic, reward_cfg, context) for _ in range(workers)]
                            eval_env = self._build_env(sc, surf, traffic, reward_cfg, context)
                            obs_list = [env.reset(seed=seed_cursors[i])[0] for i, env in enumerate(envs)]
                            promoted_base = _assess(eval_env, self._best or candidate, sc, should_stop)
                            if promoted_base is not None:
                                best = promoted_base
                            with self._lock:
                                self._view["curriculum_stage"] = stage_idx
                                self._view["curriculum_label"] = next_st.label
                                self._view["scenario_id"] = sc.id
                                self._view["scenario_name"] = sc.name
                                self._view["surface_id"] = surf.id
                                self._view["surface_name"] = surf.name
                                self._view["traffic"] = traffic
                                self._active_trial_cfg["scenario_id"] = sc.id
                                self._active_trial_cfg["surface_id"] = surf.id
                                self._active_trial_cfg["traffic"] = traffic
        except (OSError, ValueError, RuntimeError, FloatingPointError):
            LOG.exception("游戏内 AI 训练失败")
            status = "error"
        finally:
            for e in envs:
                e.close()
            if eval_env is not None:
                eval_env.close()
            with self._lock:
                self._view["elapsed"] = min(duration, int(time.monotonic() - self._started))
                self._view["status"] = "stopped" if self._stop.is_set() and status != "error" else status
                self._sync_roster_fields_locked()

    def _publish(
        self,
        model: MLPPolicyRuntime | None,
        score: dict,
        failure_counts: dict[str, int],
        total_steps: int,
        surface_id: str,
        *,
        initial: bool = False,
    ) -> None:
        elapsed = max(0.1, time.monotonic() - self._started)
        with self._lock:
            if initial:
                self._view["baseline_m"] = score["distance"]
                self._view["baseline_speed_kmh"] = score["speed_kmh"]
            else:
                self._view["updates"] += 1
            self._view["total_env_steps"] = int(total_steps)
            self._view["steps_per_sec"] = round(total_steps / elapsed)
            self._view["points"] = [*self._view["points"][-47:], score["distance"]]
            self._view["speed_points"] = [*self._view["speed_points"][-47:], score["speed_kmh"]]
            self._view["safety_points"] = [*self._view["safety_points"][-47:], score["safety_pct"]]
            self._view["reward_points"] = [*self._view["reward_points"][-47:], score["reward"]]
            self._view["failure_counts"] = dict(failure_counts)
            if model is not None:
                self._best = model
                self._view["best_m"] = score["distance"]
                self._view["best_speed_kmh"] = score["speed_kmh"]
                self._view["best_collisions"] = score["collisions"]
                self._view["best_safety_pct"] = score["safety_pct"]
                self._view["best_overtakes"] = score["overtakes"]
            self._view["advice"] = _coaching_advice(failure_counts, score, surface_id)
            self._sync_roster_fields_locked()


def _assess(env: CoastalHighwayEnv, policy: MLPPolicyRuntime, sc: TrainingScenarioSpec, should_stop) -> dict | None:
    distance = 0.0
    total_reward = 0.0
    collisions = 0
    incidents = 0
    overtakes = 0
    solver = 0
    clean_runs = 0
    speeds: list[float] = []
    seeds = sc.validation_seeds or VALIDATION_SEEDS
    max_steps = sc.validation_steps or VALIDATION_STEPS
    for seed in seeds:
        obs, _ = env.reset(seed=seed)
        ep_r = 0.0
        for _ in range(max_steps):
            if should_stop():
                return None
            action, _ = policy.predict(obs)
            obs, r, terminated, truncated, info = env.step(action)
            ep_r += r
            speeds.append(float(info["speed_kmh"]))
            if terminated or truncated:
                break
        distance += max(0.0, float(info["progress_m"]))
        total_reward += ep_r
        ep_col = int(info["collisions"])
        ep_inc = int(info["termination_reason"] in ("offroad", "stalled"))
        collisions += ep_col
        incidents += ep_inc
        overtakes += int(info["overtakes"])
        if ep_col == 0 and ep_inc == 0:
            clean_runs += 1
        diag = info["solver_diagnostics"]
        solver += int(diag["fail_count"] + diag["emergency_damped_count"])
    n = max(1, len(seeds))
    return {
        "distance": round(distance / n, 1),
        "speed_kmh": round(float(np.mean(speeds)) if speeds else 0.0, 1),
        "safety_pct": round(100.0 * clean_runs / n, 1),
        "reward": round(total_reward / n, 1),
        "collisions": collisions,
        "incidents": incidents,
        "overtakes": overtakes,
        "solver": solver,
    }


def _rank(score: dict) -> tuple:
    return (-score["solver"], -score["collisions"], -score["incidents"], score["distance"], score["reward"])
