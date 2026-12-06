"""玩家可操作的 AI 训练工坊会话（多场景、多算法 PPO/ES、奖励塑形、人机共训、车手名册与盲测执照）。"""

from __future__ import annotations

import json
import logging
import math
import os
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event, Lock, Thread

import numpy as np

from ai.highway_env import CoastalHighwayEnv
from ai.lab_bridge import export_ai_vs_rule_lab_report
from ai.policy_runtime import MLPPolicyRuntime, save_mlp_weights
from ai.ppo_training import (
    WEIGHT_NAMES,
    ESUpdates,
    PPOUpdates,
    bc_fit,
    init_scratch_policy,
    policy_action_mse,
)
from ai.roster import (
    MAX_ROSTER_DRIVERS,
    DemoBufferStore,
    DriverRoster,
    _atomic_write_json,
    _grade_license_exam,
    run_driver_pk,
    run_license_exam,
)
from ai.rule_policy import RuleBaselinePolicy
from ai.scenarios import (
    AI_CHALLENGES,
    CHALLENGE_BY_ID,
    CURRICULUM_STAGES,
    REWARD_PRESETS,
    SCENARIO_BY_ID,
    SURFACE_BY_ID,
    CurriculumStage,
    RewardConfig,
    SurfaceCondition,
    TrainingScenarioSpec,
    challenge_catalog_payload,
)

DURATIONS = (30, 60, 180)
TRAFFIC_OPTIONS = (0, 6, 12, 18)
LEARNING_RATES = (2.0e-4, 4.5e-4, 9.0e-4)
EXPLORE_STDS = ((0.045, 0.065), (0.075, 0.105), (0.125, 0.165))
SCRATCH_PPO_LRS = (1.2e-3, 2.4e-3, 4.2e-3)
SCRATCH_PPO_STDS = ((0.18, 0.22), (0.26, 0.28), (0.36, 0.38))
CONTINUE_ES_LRS = (0.006, 0.015, 0.030)
CONTINUE_ES_SIGMAS = (0.020, 0.036, 0.060)
SCRATCH_ES_LRS = (0.020, 0.038, 0.065)
SCRATCH_ES_SIGMAS = (0.085, 0.135, 0.200)
HIDDEN_DIMS = (32, 64, 96, 128)
ALGORITHMS = ("ppo", "es")
INIT_MODES = ("continue", "scratch", "pretrained")
VALIDATION_SEEDS = (101, 107)
VALIDATION_STEPS = 600
ROAD_SHAPE = "hills"
CURVE_LIMIT = 64
CURVE_METRICS = {
    "points": "distance", "speed_points": "speed_kmh", "safety_points": "safety_pct", "reward_points": "reward",
}
BEST_METRICS = {
    "best_m": "distance", "best_speed_kmh": "speed_kmh", "best_collisions": "collisions",
    "best_safety_pct": "safety_pct", "best_overtakes": "overtakes",
}
LOG = logging.getLogger(__name__)


def _safe_float(value, default=None):
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        return default
    return result if math.isfinite(result) else default


def _safe_int(value, default=None):
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return default


def _context_tag(context: tuple | None) -> str:
    """为当前车辆配置与电控开关生成紧凑指纹，避免换车或换辅助后拼接不同工况曲线。"""
    if not context or len(context) < 2:
        return ""
    vcfg, icfg = context[0], context[1]
    ctrl = context[2] if len(context) >= 3 else None
    try:
        abs_on = int(bool(vcfg.braking.abs_enabled))
        tcs_on = int(bool(vcfg.traction.tcs_enabled))
        esc_on = int(bool(vcfg.stability.esc_enabled))
        ctrl_mode = ctrl.get("mode", "esc") if isinstance(ctrl, dict) else "esc"
        return (
            f"m{round(float(vcfg.mass))}-wb{round(float(vcfg.wheelbase) * 100)}"
            f"-a{abs_on}{tcs_on}{esc_on}-{ctrl_mode}-{round(float(icfg.assisted_lateral_acceleration) * 10)}"
        )
    except AttributeError:
        return ""


def _no_safety_regression(score: dict, baseline: dict) -> bool:
    """严格安全非退步校验：总体与逐验证种子均不得新增碰撞、越界或求解器异常。"""
    if (
        score["solver"] > baseline["solver"]
        or score["collisions"] > baseline["collisions"]
        or score["incidents"] > baseline["incidents"]
    ):
        return False
    s_seeds = score.get("seed_safety")
    b_seeds = baseline.get("seed_safety")
    if isinstance(s_seeds, list) and isinstance(b_seeds, list) and len(s_seeds) == len(b_seeds):
        for (sc, si, ss), (bc, bi, bs) in zip(s_seeds, b_seeds, strict=True):
            if sc > bc or si > bi or ss > bs:
                return False
    return True
def _score_rank_from_metrics(metrics: dict) -> tuple:
    if not metrics or metrics.get("best_m") is None:
        return (-999999, -1, -1, -1e9, -1e9)
    dist = float(metrics.get("best_m", 0.0))
    speed = float(metrics.get("best_speed_kmh") or 0.0)
    cols = int(metrics.get("best_collisions") or 0)
    safety_pct = metrics.get("best_safety_pct")
    incidents = 0 if (safety_pct is not None and float(safety_pct) >= 99.5 and cols == 0) else int(cols == 0 and safety_pct is not None and float(safety_pct) < 99.5)
    stalled = int(dist < 35.0 and speed < 15.0)
    clean = int(cols == 0 and incidents == 0 and not stalled)
    if clean:
        return (0, 1, 1, dist, speed)
    return (0, 0, 1 - stalled, dist - 60.0 * cols - 40.0 * incidents, dist)


def _coaching_advice(
    failure_counts: dict[str, int],
    score: dict | None,
    surface_id: str,
    *,
    baseline_m: float | None = None,
    failure_spot: str = "",
) -> str:
    if not score:
        return "先点左下角「开始训练」看曲线进化，或直接点「上路试跑」体验当前车手（行驶中随时手动救车即可教它）。"
    total = sum(failure_counts.values())
    col_n = failure_counts.get("collision", 0)
    off_n = failure_counts.get("offroad", 0)
    stall_n = failure_counts.get("stalled", 0)
    delta_txt = ""
    if baseline_m is not None and score["distance"] > baseline_m + 20.0:
        delta_txt = f"本轮已进步 +{score['distance'] - baseline_m:.0f}m！"
    spot_txt = f"（最近失误：{failure_spot}）" if failure_spot else ""
    if score.get("collisions", 0) == 0 and score.get("incidents", 0) == 0:
        if surface_id == "dry":
            return f"{delta_txt}干地零碰撞达标！点「上路试跑」看实车效果，或去「驾照考评」挑战 5 项全能考场。"
        return f"{delta_txt}复杂湿滑工况零碰撞稳健通过！建议点「驾照考评」检验跨赛道泛化能力。"
    if total >= 2:
        if col_n / total >= 0.45:
            return f"{delta_txt}碰撞偏多{spot_txt}：可在「性格」提高安全权重、切「ES 演化」攻弯，或「上路试跑」手动救车后点「学习示范」。"
        if off_n / total >= 0.40:
            return f"{delta_txt}冲出路面偏多{spot_txt}：建议提高「车道」与「平顺」权重，或开启「自动科目晋级」由易到难。"
        if stall_n / total >= 0.30:
            return f"{delta_txt}起步偏慢{spot_txt}：建议提高「速度」权重或调高探索强度，也可点「亲自示范」跑一段带它起步。"
    return f"{delta_txt}策略持续进化中{spot_txt}，训练结束后点「上路试跑」可与幽灵对手同场对比。"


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
        self._train_duration = 60
        self._saved_train_elapsed = 0
        self._trial_driver_id = ""
        self.last_export_result: dict | None = None
        self._pending_task_notice: dict[str, str] | None = None
        self._new_driver_pending = False
        self._state_path = self.root / "studio_state.json"
        self._view = self._make_idle_view()
        self._restore_studio_state()

    def _driver_state_path(self, driver_id: str) -> Path:
        return self.roster.root / f"{driver_id}.state.json"

    @staticmethod
    def _read_studio_state(path: Path) -> dict:
        try:
            saved = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return saved if isinstance(saved, dict) else {}

    def _state_payload_locked(self) -> dict:
        v = self._view
        status = v.get("status", "idle")
        if status in ("running", "stopping"):
            status = "completed" if int(v.get("updates", 0)) > 0 else "idle"
        return {
            "version": 2,
            "driver_id": v.get("driver_id", self.roster.active_id),
            "status": status,
            "duration": self._train_duration,
            "trial_driver_id": self._trial_driver_id,
            "elapsed": int(v.get("elapsed", 0)),
            "scenario_id": v.get("scenario_id", "expressway-amber"),
            "surface_id": v.get("surface_id", "dry"),
            "traffic": int(v.get("traffic", 6)),
            "rate_index": int(v.get("rate_index", 1)),
            "explore_index": int(v.get("explore_index", 1)),
            "algo": v.get("algo", "ppo"),
            "hidden_dim": int(v.get("hidden_dim", 96)),
            "init_mode": v.get("init_mode", "continue"),
            "curriculum": bool(v.get("curriculum", False)),
            "curriculum_stage": int(v.get("curriculum_stage", 0)),
            "curriculum_label": str(v.get("curriculum_label", "")),
            "use_demos": bool(v.get("use_demos", False)),
            "reward_preset": v.get("reward_preset", "balanced"),
            "reward_weights": dict(v.get("reward_weights") or RewardConfig().to_dict()),
            "baseline_m": v.get("baseline_m"),
            "best_m": v.get("best_m"),
            "baseline_speed_kmh": v.get("baseline_speed_kmh"),
            "best_speed_kmh": v.get("best_speed_kmh"),
            "best_collisions": v.get("best_collisions"),
            "best_safety_pct": v.get("best_safety_pct"),
            "best_overtakes": int(v.get("best_overtakes", 0)),
            "updates": int(v.get("updates", 0)),
            "total_env_steps": int(v.get("total_env_steps", 0)),
            "steps_per_sec": int(v.get("steps_per_sec", 0)),
            "points": list(v.get("points", []))[-CURVE_LIMIT:],
            "speed_points": list(v.get("speed_points", []))[-CURVE_LIMIT:],
            "safety_points": list(v.get("safety_points", []))[-CURVE_LIMIT:],
            "reward_points": list(v.get("reward_points", []))[-CURVE_LIMIT:],
            "point_accepted": list(v.get("point_accepted", []))[-CURVE_LIMIT:],
            "failure_counts": dict(v.get("failure_counts", {})),
            "last_failure_spot": str(v.get("last_failure_spot", "")),
            "ghost_opponent": str(v.get("ghost_opponent", "auto")),
            "pk_report": v.get("pk_report"),
            "advice": str(v.get("advice", "")),
            "license_report": self._license_report,
            "history_scenario_id": v["history_scenario_id"],
            "history_surface_id": v["history_surface_id"],
            "history_traffic": int(v.get("history_traffic", 6)),
            "history_context_tag": str(v.get("history_context_tag", "")),
            "scenario_records": dict(v["scenario_records"]),
        }

    def _write_studio_state(self, path: Path, payload: dict) -> None:
        try:
            _atomic_write_json(path, payload)
        except OSError:
            LOG.warning("保存 AI 训练工坊状态失败：%s", path, exc_info=True)

    def _save_studio_state_locked(self) -> None:
        if self._new_driver_pending:
            return
        payload = self._state_payload_locked()
        self._write_studio_state(self._driver_state_path(payload["driver_id"]), payload)
        self._write_studio_state(self._state_path, payload)

    def _restore_studio_state(self) -> None:
        with self._lock:
            saved = self._read_studio_state(self._state_path)
            owner = saved.get("driver_id")
            # 旧全局档的车手可能与名册当前激活项不同，按档案自己的归属迁移。
            if isinstance(owner, str) and self.roster.get(owner) is not None:
                path = self._driver_state_path(owner)
                if not path.exists():
                    self._write_studio_state(path, saved)
            if saved.get("duration") in DURATIONS:
                self._train_duration = int(saved["duration"])
            self._load_active_driver_state_locked(
                fallback=saved if owner == self.roster.active_id else None,
            )

    def _load_active_driver_state_locked(self, *, fallback: dict | None = None) -> None:
        self._clear_trial_locked()
        self._license_report = None
        self._view = self._make_idle_view()
        driver_id = self.roster.active_id
        saved = self._read_studio_state(self._driver_state_path(driver_id))
        if saved.get("driver_id") != driver_id:
            saved = fallback or {}
        if not saved:
            return
        sc_id = str(saved.get("scenario_id", ""))
        if sc_id in SCENARIO_BY_ID:
            self._view["scenario_id"] = sc_id
            self._view["scenario_name"] = SCENARIO_BY_ID[sc_id].name
        sf_id = str(saved.get("surface_id", ""))
        if sf_id in SURFACE_BY_ID:
            self._view["surface_id"] = sf_id
            self._view["surface_name"] = SURFACE_BY_ID[sf_id].name
        if saved.get("traffic") in TRAFFIC_OPTIONS:
            self._view["traffic"] = int(saved["traffic"])
        if saved.get("rate_index") in range(len(LEARNING_RATES)):
            self._view["rate_index"] = int(saved["rate_index"])
        if saved.get("explore_index") in range(len(EXPLORE_STDS)):
            self._view["explore_index"] = int(saved["explore_index"])
        if saved.get("algo") in ALGORITHMS:
            self._view["algo"] = str(saved["algo"])
        if saved.get("hidden_dim") in HIDDEN_DIMS:
            self._view["hidden_dim"] = int(saved["hidden_dim"])
        if saved.get("init_mode") in INIT_MODES:
            self._view["init_mode"] = str(saved["init_mode"])
        self._view["curriculum"] = bool(saved.get("curriculum", False))
        self._view["use_demos"] = bool(saved.get("use_demos", False))
        preset = str(saved.get("reward_preset", self._view["reward_preset"]))
        if preset in REWARD_PRESETS or preset == "custom":
            self._view["reward_preset"] = preset
            base = REWARD_PRESETS.get(preset, RewardConfig()).to_dict()
            rw = saved.get("reward_weights")
            if isinstance(rw, dict):
                base = {k: _safe_float(rw.get(k), v) for k, v in base.items()}
            self._view["reward_weights"] = RewardConfig.from_mapping(base, preset=preset).to_dict()
        if saved.get("trial_driver_id") == driver_id:
            self._trial_driver_id = driver_id
        sc_id = saved.get("history_scenario_id", self._view["scenario_id"])
        sf_id = saved.get("history_surface_id", self._view["surface_id"])
        if isinstance(sc_id, str) and isinstance(sf_id, str) and sc_id in SCENARIO_BY_ID and sf_id in SURFACE_BY_ID:
            self._view.update(history_scenario_id=sc_id, history_surface_id=sf_id)
        hist_t = _safe_int(saved.get("history_traffic"))
        if hist_t is not None and hist_t >= 0:
            self._view["history_traffic"] = hist_t
        else:
            self._view["history_traffic"] = self._view["traffic"]
        hist_ctx = saved.get("history_context_tag")
        if isinstance(hist_ctx, str):
            self._view["history_context_tag"] = hist_ctx
        records = saved.get("scenario_records")
        if isinstance(records, dict):
            for key, record in records.items():
                scenario, _, surface = key.partition("/")
                if not isinstance(record, dict) or scenario not in SCENARIO_BY_ID or surface not in SURFACE_BY_ID:
                    continue
                metrics = {name: _safe_float(record.get(name)) for name in BEST_METRICS}
                if metrics["best_m"] is not None:
                    for name in ("best_collisions", "best_overtakes"):
                        metrics[name] = int(metrics[name] or 0)
                    rec_t = _safe_int(record.get("traffic"))
                    if rec_t is not None and rec_t >= 0:
                        metrics["traffic"] = rec_t
                    rec_ctx = record.get("context_tag")
                    if isinstance(rec_ctx, str):
                        metrics["context_tag"] = rec_ctx
                    self._view["scenario_records"][key] = metrics
        status = saved.get("status")
        if status in ("idle", "completed", "stopped", "error"):
            self._view["status"] = status
        for key in (
            "elapsed", "curriculum_stage", "best_collisions", "best_overtakes",
            "updates", "total_env_steps", "steps_per_sec",
        ):
            val = _safe_int(saved.get(key))
            if val is not None and val >= 0:
                self._view[key] = val
        self._view["elapsed"] = min(self._train_duration, self._view["elapsed"])
        label = saved.get("curriculum_label")
        if isinstance(label, str):
            self._view["curriculum_label"] = label
        for key in ("baseline_m", "best_m", "baseline_speed_kmh", "best_speed_kmh", "best_safety_pct"):
            val = _safe_float(saved.get(key))
            if val is not None:
                self._view[key] = val
        for key in ("points", "speed_points", "safety_points", "reward_points"):
            val = saved.get(key)
            if isinstance(val, list):
                self._view[key] = [n for x in val[-CURVE_LIMIT:] if (n := _safe_float(x)) is not None]
        acc = saved.get("point_accepted")
        if isinstance(acc, list):
            self._view["point_accepted"] = [bool(x) for x in acc[-CURVE_LIMIT:]]
        else:
            self._view["point_accepted"] = [True] * len(self._view["points"])
        spot = saved.get("last_failure_spot")
        if isinstance(spot, str):
            self._view["last_failure_spot"] = spot
        opp = saved.get("ghost_opponent")
        if isinstance(opp, str) and (opp in ("auto", "rule") or opp.startswith("driver:")):
            self._view["ghost_opponent"] = opp
        pk = saved.get("pk_report")
        if isinstance(pk, dict):
            self._view["pk_report"] = pk
        fc = saved.get("failure_counts")
        if isinstance(fc, dict):
            self._view["failure_counts"] = {
                k: n for k, v in fc.items() if (n := _safe_int(v)) is not None and n >= 0
            }
        adv = saved.get("advice")
        if isinstance(adv, str) and adv:
            self._view["advice"] = adv
        report = saved.get("license_report")
        driver = self.roster.active_record()
        if (isinstance(report, dict) and driver.license_tier != "未考"
                and round(_safe_float(report.get("overall_score"), -1.0), 1) == driver.license_score):
            # 对旧档按新安全门槛重算定级，杜绝旧档带碰撞高分绕过金牌/传奇门槛
            items = report.get("items")
            if isinstance(items, list) and items:
                passed_n = sum(
                    1 for x in items
                    if isinstance(x, dict) and x.get("passed") and int(x.get("collisions", 0)) == 0
                    and int(x.get("solver_issues", 0)) == 0
                )
                cols_n = sum(int(x.get("collisions", 0)) for x in items if isinstance(x, dict))
                solver_n = sum(int(x.get("solver_issues", 0)) for x in items if isinstance(x, dict))
                new_tier, new_note = _grade_license_exam(
                    float(report["overall_score"]), passed_n, len(items), cols_n, solver_n,
                )
                if new_tier != report.get("tier") or new_note != report.get("tier_note"):
                    report = {**report, "tier": new_tier, "tier_note": new_note, "passed_count": passed_n}
                    driver.license_tier = new_tier
                    self._view["license_tier"] = new_tier
            if report.get("tier") == driver.license_tier:
                self._license_report = report
                self._view["license_report"] = report

        self._remember_scenario_best_locked()
        self._sync_roster_fields_locked()

    def _remember_scenario_best_locked(self) -> None:
        view = self._view
        if view["best_m"] is None:
            return
        key = f"{view['history_scenario_id']}/{view['history_surface_id']}"
        records = view["scenario_records"]
        candidate = {
            **{name: view[name] for name in BEST_METRICS},
            "traffic": int(view.get("history_traffic", 0)),
            "context_tag": str(view.get("history_context_tag", "")),
        }
        if key not in records or _score_rank_from_metrics(candidate) >= _score_rank_from_metrics(records[key]):
            records[key] = candidate

    def save_studio_prefs(self, prefs: dict) -> None:
        """在切图试跑/录制示范前即时保存当前工坊 UI 参数，返回时原样恢复。"""
        with self._lock:
            sc_id = str(prefs.get("scenario_id", "")).strip()
            if sc_id in SCENARIO_BY_ID:
                self._view["scenario_id"] = sc_id
                self._view["scenario_name"] = SCENARIO_BY_ID[sc_id].name
            sf_id = str(prefs.get("surface_id", "")).strip()
            if sf_id in SURFACE_BY_ID:
                self._view["surface_id"] = sf_id
                self._view["surface_name"] = SURFACE_BY_ID[sf_id].name
            if prefs.get("duration") in DURATIONS:
                self._train_duration = int(prefs["duration"])
                if self._view["status"] not in ("running", "stopping"):
                    self._view["duration"] = self._train_duration
            if prefs.get("traffic") in TRAFFIC_OPTIONS:
                self._view["traffic"] = int(prefs["traffic"])
            if prefs.get("rate") in range(len(LEARNING_RATES)):
                self._view["rate_index"] = int(prefs["rate"])
            if prefs.get("explore") in range(len(EXPLORE_STDS)):
                self._view["explore_index"] = int(prefs["explore"])
            algo = str(prefs.get("algo", "")).strip().lower()
            if algo in ALGORITHMS:
                self._view["algo"] = algo
            if prefs.get("hidden_dim") in HIDDEN_DIMS:
                self._view["hidden_dim"] = int(prefs["hidden_dim"])
            imode = str(prefs.get("init_mode", "")).strip().lower()
            if imode in INIT_MODES:
                self._view["init_mode"] = imode
            if "curriculum" in prefs:
                self._view["curriculum"] = bool(prefs["curriculum"])
            if "use_demos" in prefs:
                self._view["use_demos"] = bool(prefs["use_demos"])
            opp = prefs.get("ghost_opponent")
            if isinstance(opp, str) and (opp in ("auto", "rule") or opp.startswith("driver:")):
                self._view["ghost_opponent"] = opp
            rw = prefs.get("reward_weights")
            preset = str(prefs.get("reward_preset", self._view["reward_preset"])).strip().lower()
            if preset in REWARD_PRESETS or preset == "custom":
                if isinstance(rw, dict):
                    base = REWARD_PRESETS.get(preset, RewardConfig()).to_dict()
                    rw = {k: _safe_float(rw.get(k), v) for k, v in base.items()}
                elif preset == self._view["reward_preset"]:
                    rw = self._view["reward_weights"]
                else:
                    rw = None
                self._view["reward_preset"] = preset
                self._view["reward_weights"] = RewardConfig.from_mapping(rw, preset=preset).to_dict()
            self._sync_roster_fields_locked()
            self._save_studio_state_locked()

    def _make_idle_view(self) -> dict:
        rec = self.roster.active_record()
        demo_n, dagger_n = self.demos.counts()
        preset = rec.reward_preset if rec.reward_preset in REWARD_PRESETS or rec.reward_preset == "custom" else "balanced"
        weights = None
        if preset == "custom":
            try:
                weights = self.roster.load_policy(rec.driver_id).metadata.get("reward_weights")
            except (OSError, ValueError):
                pass
        init_sc = rec.scenario_id if rec.scenario_id in SCENARIO_BY_ID else "expressway-amber"
        init_sf = rec.surface_id if rec.surface_id in SURFACE_BY_ID else "dry"
        return {
            "status": "idle",
            "phase_label": "就绪",
            "history_scenario_id": init_sc,
            "history_surface_id": init_sf,
            "history_traffic": 6,
            "history_context_tag": "",
            "scenario_records": {},
            "duration": self._train_duration,
            "elapsed": 0,
            "scenario_id": init_sc,
            "scenario_name": SCENARIO_BY_ID[init_sc].name,
            "surface_id": init_sf,
            "surface_name": SURFACE_BY_ID[init_sf].name,
            "traffic": 6,
            "rate_index": 1,
            "explore_index": 1,
            "algo": rec.algo if rec.algo in ALGORITHMS else "ppo",
            "hidden_dim": rec.hidden_dim if rec.hidden_dim in HIDDEN_DIMS else 96,
            "init_mode": "continue",
            "curriculum": False,
            "curriculum_stage": 0,
            "curriculum_label": "",
            "use_demos": False,
            "reward_preset": preset,
            "reward_weights": RewardConfig.from_mapping(weights, preset=preset).to_dict(),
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
            "point_accepted": [],
            "failure_counts": {},
            "last_failure_spot": "",
            "ghost_opponent": "auto",
            "pk_report": None,
            "advice": _coaching_advice({}, None, init_sf),
            "driver_id": rec.driver_id,
            "driver_name": rec.name,
            "generation": rec.generation,
            "license_tier": rec.license_tier,
            "license_score": rec.license_score,
            "radar": dict(rec.radar),
            "style_tags": list(rec.style_tags),
            "challenge_cleared": list(rec.challenge_cleared),
            "challenge_cleared_count": len(rec.challenge_cleared),
            "challenge_total_count": len(AI_CHALLENGES),
            "challenges": challenge_catalog_payload(rec.challenge_cleared),
            "gp_races": rec.gp_races,
            "gp_wins": rec.gp_wins,
            "gp_podiums": rec.gp_podiums,
            "roster": self.roster.list_summaries(),
            "demo_count": demo_n,
            "dagger_count": dagger_n,
            "scenario_demo_counts": self.demos.usable_counts_by_scenario(
                SCENARIO_BY_ID, surface_id=init_sf, driver_id=rec.driver_id,
            ),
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
        self._view["style_tags"] = list(rec.style_tags)
        self._view["challenge_cleared"] = list(rec.challenge_cleared)
        self._view["challenge_cleared_count"] = len(rec.challenge_cleared)
        self._view["challenge_total_count"] = len(AI_CHALLENGES)
        self._view["challenges"] = challenge_catalog_payload(rec.challenge_cleared)
        self._view["gp_races"] = rec.gp_races
        self._view["gp_wins"] = rec.gp_wins
        self._view["gp_podiums"] = rec.gp_podiums
        self._view["roster"] = self.roster.list_summaries()
        self._view["demo_count"] = demo_n
        self._view["dagger_count"] = dagger_n
        self._view["scenario_demo_counts"] = self.demos.usable_counts_by_scenario(
            SCENARIO_BY_ID,
            surface_id=str(self._view.get("surface_id", "")),
            driver_id=rec.driver_id,
        )
        self._view["license_report"] = self._license_report

    def is_busy(self) -> bool:
        with self._lock:
            return self._thread is not None and self._thread.is_alive()

    def _clear_trial_locked(self) -> None:
        self._best = None
        self._baseline_model = None
        self._context = None
        self._active_trial_cfg.clear()
        self._trial_driver_id = ""
    def _driver_trial_paths(self, driver_id: str) -> tuple[Path, Path]:
        return tuple(self.roster.root / f"{driver_id}.trial_{kind}.npz" for kind in ("best", "baseline"))

    def _save_trial_locked(self) -> None:
        rec = self.roster.active_record()
        tag = {"driver_id": rec.driver_id, "weights_file": rec.weights_file}
        self._trial_driver_id = ""
        try:
            for path, policy in zip(self._driver_trial_paths(rec.driver_id), (self._best, self._baseline_model), strict=True):
                if policy is None:
                    path.unlink(missing_ok=True)
                    continue
                weights = {key: getattr(policy, key) for key in WEIGHT_NAMES}
                if policy.obs_mean is not None and policy.obs_std is not None:
                    weights.update(obs_mean=policy.obs_mean, obs_std=policy.obs_std)
                save_mlp_weights(path, weights, tag)
        except (OSError, ValueError):
            LOG.warning("保存 AI 试跑快照失败", exc_info=True)
        else:
            self._trial_driver_id = rec.driver_id

    def select_driver(self, driver_id: str) -> dict | None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return None
            if self.roster.get(driver_id) is None:
                return None
            if driver_id != self.roster.active_id:
                self._save_studio_state_locked()
                self.roster.select(driver_id)
                self._load_active_driver_state_locked()
                self._save_studio_state_locked()
            return self.roster.active_record().to_summary()

    def clone_driver(self, driver_id: str | None = None, name: str | None = None) -> dict | None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return None
            source = driver_id or self.roster.active_id
            if self.roster.get(source) is None:
                return None
            self._save_studio_state_locked()
            saved = self._read_studio_state(self._driver_state_path(source))
            rec = self.roster.clone(source, name)
            if rec is None:
                return None
            if saved.get("driver_id") == source:
                # 分支从名册已提交的权重出发，保留历史成绩与执照。
                self._write_studio_state(self._driver_state_path(rec.driver_id), {
                    **saved, "driver_id": rec.driver_id, "trial_driver_id": "",
                })
            self._load_active_driver_state_locked()
            self._save_studio_state_locked()
            return rec.to_summary()

    def delete_driver(self, driver_id: str) -> bool:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return False
            ok = self.roster.delete(driver_id)
            if ok:
                for path in (self._driver_state_path(driver_id), *self._driver_trial_paths(driver_id)):
                    try:
                        path.unlink(missing_ok=True)
                    except OSError:
                        LOG.warning("删除 AI 车手档案失败：%s", path, exc_info=True)
                if self.roster.active_id != self._view["driver_id"]:
                    self._load_active_driver_state_locked()
                else:
                    self._sync_roster_fields_locked()
                self._save_studio_state_locked()
            return ok

    def rename_driver(self, driver_id: str | None, new_name: str) -> dict | None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return None
            did = driver_id or self.roster.active_id
            rec = self.roster.rename(did, new_name)
            if rec is None:
                return None
            self._sync_roster_fields_locked()
            self._save_studio_state_locked()
            return rec.to_summary()

    def set_ghost_opponent(self, opponent: str) -> str:
        with self._lock:
            if opponent in ("auto", "rule") or (
                opponent.startswith("driver:") and self.roster.get(opponent.split(":", 1)[1]) is not None
            ):
                chosen = opponent
            else:
                chosen = "auto"
            self._view["ghost_opponent"] = chosen
            self._save_studio_state_locked()
            return chosen

    def export_active_driver(self, export_dir: Path) -> Path | None:
        with self._lock:
            return self.roster.export_driver(self.roster.active_id, export_dir)

    def record_demo_samples(
        self,
        obs_rows,
        act_rows,
        *,
        is_dagger: bool = False,
        scenario_id: str = "",
        surface_id: str = "",
        driver_id: str = "",
    ) -> int:
        with self._lock:
            eff_driver = driver_id or (self.roster.active_id if is_dagger else "")
            added = self.demos.append(
                obs_rows,
                act_rows,
                is_dagger=is_dagger,
                scenario_id=scenario_id,
                surface_id=surface_id,
                driver_id=eff_driver,
            )
            self._sync_roster_fields_locked()
            return added

    def clear_demos(self, scenario_id: str | None = None) -> int:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return 0
            removed = self.demos.clear(scenario_id=scenario_id)
            self._sync_roster_fields_locked()
            return removed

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

        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return False
            is_continue = init_mode == "continue"
            if not is_continue and len(self._view["roster"]) >= MAX_ROSTER_DRIVERS:
                return False
            self._save_studio_state_locked()
            if driver_id and driver_id != self.roster.active_id and self.roster.get(driver_id) is not None:
                self.roster.select(driver_id)
                self._load_active_driver_state_locked()
            rec = self.roster.active_record()
            previous = self._view
            # 续训开启自动科目晋级时，承接当前车手已解锁的科目阶段，避免每次重新从科目一打起
            start_stage = 0
            if curriculum:
                if is_continue:
                    start_stage = min(len(CURRICULUM_STAGES) - 1, max(0, int(previous.get("curriculum_stage", 0))))
                stage = CURRICULUM_STAGES[start_stage]
                scenario_id, surface_id, traffic = stage.scenario_id, stage.surface_id, stage.traffic
            sc = SCENARIO_BY_ID[scenario_id]
            eff_traffic = int(traffic) if sc.supports_traffic else 0
            reward_cfg = RewardConfig.from_mapping(reward_weights, preset=reward_preset)
            ctx_tag = _context_tag(context)
            same_history = (
                is_continue
                and not curriculum
                and (scenario_id, surface_id, eff_traffic)
                == (previous["history_scenario_id"], previous["history_surface_id"], int(previous.get("history_traffic", eff_traffic)))
                and (not previous.get("history_context_tag") or previous.get("history_context_tag") == ctx_tag)
            )
            self._remember_scenario_best_locked()
            self._train_duration = int(duration)
            self._stop.clear()
            self._started = time.monotonic()
            self._context = context
            self._best = None
            self._baseline_model = None
            self._new_driver_pending = not is_continue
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
                "curriculum_stage": start_stage,
                "use_demos": bool(use_demos),
                "reward_preset": reward_preset if reward_preset in REWARD_PRESETS or reward_preset == "custom" else "balanced",
                "reward_config": reward_cfg,
                "driver_id": rec.driver_id if is_continue else None,
                "driver_name": (driver_name or rec.name) if is_continue else self.roster.unique_name(
                    driver_name, f"{sc.short_name}·新星",
                ),
                "same_history": same_history,
                "context_tag": ctx_tag,
            }
            self._active_trial_cfg = {
                **cfg, "scenario_name": sc.name, "surface_name": SURFACE_BY_ID[surface_id].name,
            }
            view = dict(previous)
            if not same_history:
                view.update(
                    {series: [] for series in CURVE_METRICS},
                    point_accepted=[],
                    baseline_m=None, baseline_speed_kmh=None,
                    best_m=None, best_speed_kmh=None, best_collisions=None, best_safety_pct=None,
                    best_overtakes=0, updates=0, failure_counts={}, last_failure_spot="",
                )
                if is_continue:
                    prev_rec = previous["scenario_records"].get(f"{scenario_id}/{surface_id}")
                    if (
                        isinstance(prev_rec, dict)
                        and prev_rec.get("traffic") == eff_traffic
                        and (not prev_rec.get("context_tag") or prev_rec.get("context_tag") == ctx_tag)
                    ):
                        view.update({name: prev_rec[name] for name in BEST_METRICS if name in prev_rec})
            if not is_continue:
                self._license_report = None
                view.update(
                    scenario_records={}, license_report=None, license_tier="未考",
                    license_score=0.0, radar={}, pk_report=None, ghost_opponent="auto",
                )
            view.update(
                {key: cfg[key] for key in (
                    "duration", "scenario_id", "surface_id", "traffic", "rate_index", "explore_index",
                    "algo", "hidden_dim", "init_mode", "curriculum", "use_demos", "reward_preset", "driver_name",
                )},
                status="running", phase_label="评估基线", elapsed=0, steps_per_sec=0,
                history_scenario_id=scenario_id, history_surface_id=surface_id,
                history_traffic=eff_traffic, history_context_tag=ctx_tag,
                scenario_name=sc.name,
                surface_name=SURFACE_BY_ID[surface_id].name, curriculum_stage=start_stage,
                curriculum_label=CURRICULUM_STAGES[start_stage].label if curriculum else "",
                reward_weights=reward_cfg.to_dict(),
                total_env_steps=max(previous["total_env_steps"], rec.total_steps) if is_continue else 0,
                advice="正在评估初始基线与并行采样...",
            )
            self._view = view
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
            obs_arr, act_arr, weights_arr = self.demos.load_for_scenario(
                sc_id, surface_id=sf_id, driver_id=rec.driver_id,
            )
            if len(obs_arr) < 8:
                return False
            self._stop.clear()
            self._started = time.monotonic()
            self._context = context
            self._saved_train_elapsed = int(self._view.get("elapsed", 0))
            self._view["status"] = "running"
            self._view["phase_label"] = "学习示范"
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

    def start_driver_pk(
        self,
        context: tuple,
        opponent: str,
        *,
        scenario_id: str | None = None,
        surface_id: str | None = None,
        traffic: int | None = None,
    ) -> bool:
        """后台运行当前车手 vs 指定对手（名册车手或规则基线）的 3 种子公平 PK 对决。"""
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return False
            rec = self.roster.active_record()
            sc_id = scenario_id if scenario_id in SCENARIO_BY_ID else self._view["scenario_id"]
            if sc_id not in SCENARIO_BY_ID:
                sc_id = "expressway-amber"
            sf_id = surface_id if surface_id in SURFACE_BY_ID else self._view["surface_id"]
            if sf_id not in SURFACE_BY_ID:
                sf_id = "dry"
            sc = SCENARIO_BY_ID[sc_id]
            eff_traffic = (
                max(0, min(18, int(self._view["traffic"] if traffic is None else traffic)))
                if sc.supports_traffic
                else 0
            )
            if opponent == "rule":
                opp_key = "rule"
                opp_name = "官方规则基线"
            else:
                opp_id = opponent.split(":", 1)[1] if opponent.startswith("driver:") else opponent
                opp_rec = self.roster.get(opp_id)
                if opp_rec is None or opp_id == rec.driver_id:
                    return False
                opp_key = f"driver:{opp_id}"
                opp_name = f"{opp_rec.name} (Gen {opp_rec.generation})"
            self._stop.clear()
            self._started = time.monotonic()
            self._context = context
            self._saved_train_elapsed = int(self._view.get("elapsed", 0))
            self._view["status"] = "running"
            self._view["phase_label"] = "车手对决"
            self._view["duration"] = 8
            self._view["elapsed"] = 0
            self._view["advice"] = f"正在同场 3 种子对决：{rec.name} vs {opp_name}..."
            self._thread = Thread(
                target=self._run_driver_pk,
                args=(rec.driver_id, opp_key, sc_id, sf_id, eff_traffic, context),
                name="coastal-ai-pk",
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
            self._saved_train_elapsed = int(self._view.get("elapsed", 0))
            self._view["status"] = "running"
            self._view["phase_label"] = "驾照盲测"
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

    def start_lab_export(
        self, output_root: Path, context: tuple, *, scenario_id: str, surface_id: str, traffic: int,
        vehicle_design_id: str,
    ) -> bool:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return False
            rec = self.roster.active_record()
            self.last_export_result = None
            self._stop.clear()
            self._started = time.monotonic()
            self._saved_train_elapsed = int(self._view.get("elapsed", 0))
            self._view.update(
                status="running", phase_label="导出报告", duration=2, elapsed=0, advice="正在导出试验台对比报告…",
            )
            self._thread = Thread(
                target=self._run_lab_export,
                args=(output_root, context, rec.driver_id),
                kwargs={
                    "driver_name": rec.name, "generation": rec.generation, "scenario_id": scenario_id,
                    "surface_id": surface_id, "traffic": traffic, "vehicle_design_id": vehicle_design_id,
                },
                name="coastal-ai-lab-export",
                daemon=True,
            )
            self._thread.start()
            return True

    def _finish_aux_task_locked(self, status: str) -> None:
        # 辅助任务（学习示范/驾照/PK/导出）结束后恢复原训练进度计时，避免把 1 分钟训练覆盖成 00:02 / 01:00
        self._view["elapsed"] = min(self._train_duration, max(0, int(self._saved_train_elapsed)))
        self._view["duration"] = self._train_duration
        self._view["status"] = "stopped" if self._stop.is_set() and status != "error" else status
        self._view["phase_label"] = "就绪"
        self._save_studio_state_locked()

    def _run_lab_export(self, output_root: Path, context: tuple, driver_id: str, **options) -> None:
        status = "completed"
        result = {}
        try:
            vehicle_config, input_config, controller_profile = context
            exported = export_ai_vs_rule_lab_report(
                output_root,
                policy=self.roster.load_policy(driver_id),
                vehicle_config=vehicle_config,
                input_config=input_config,
                controller_profile=controller_profile,
                should_stop=self._stop.is_set,
                **options,
            )
            if exported is None or self._stop.is_set():
                status = "stopped"
                result = None
            else:
                folder, report = exported
                result = {"folder": folder, "report": report}
        except (OSError, ValueError, RuntimeError) as exc:
            LOG.exception("AI 试验台对比导出失败")
            status = "error"
            result = {"error": str(exc)}
        finally:
            with self._lock:
                self.last_export_result = result
                self._view["advice"] = (
                    "已停止导出试验台对比报告"
                    if status == "stopped"
                    else ("试验台对比报告已导出" if status == "completed" else "试验台对比报告导出失败")
                )
                self._finish_aux_task_locked(status)

    def _run_driver_pk(
        self,
        driver_id: str,
        opp_key: str,
        scenario_id: str,
        surface_id: str,
        traffic: int,
        context: tuple,
    ) -> None:
        status = "completed"
        notice = toast = "已停止车手对决"
        try:
            vehicle_config, input_config, controller_profile = context
            left_rec = self.roster.get(driver_id)
            if left_rec is None:
                raise ValueError("当前车手不存在")
            left_pol = self.roster.load_policy(driver_id)
            if opp_key == "rule":
                right_pol = RuleBaselinePolicy(
                    vehicle_config=vehicle_config,
                    input_config=input_config,
                    allow_lane_changes=bool(traffic > 0),
                )
                right_name = "官方规则基线"
            else:
                opp_id = opp_key.split(":", 1)[1]
                opp_rec = self.roster.get(opp_id)
                if opp_rec is None:
                    raise ValueError("对手车手不存在")
                right_pol = self.roster.load_policy(opp_id)
                right_name = f"{opp_rec.name} (Gen {opp_rec.generation})"
            report = run_driver_pk(
                left_pol,
                right_pol,
                left_name=f"{left_rec.name} (Gen {left_rec.generation})",
                right_name=right_name,
                scenario_id=scenario_id,
                surface_id=surface_id,
                traffic=traffic,
                vehicle_config=vehicle_config,
                input_config=input_config,
                controller_profile=controller_profile,
                should_stop=self._stop.is_set,
            )
            with self._lock:
                if report is None or self._stop.is_set():
                    return
                self._view["pk_report"] = report
                self._view["ghost_opponent"] = opp_key
                sc_short = SCENARIO_BY_ID[scenario_id].short_name
                sf_short = SURFACE_BY_ID[surface_id].name
                l_r = report["left"]
                r_r = report["right"]
                verdict = "胜出" if report["winner"] == "left" else ("惜败" if report["winner"] == "right" else "战平")
                toast = f"PK {verdict} · {left_rec.name} vs {right_name}"
                notice = (
                    f"{sc_short}/{sf_short} 3 种子对决{verdict}："
                    f"{left_rec.name} {l_r['distance_m']:.0f}m (撞{l_r['collisions']}) vs "
                    f"{right_name} {r_r['distance_m']:.0f}m (撞{r_r['collisions']}) · 已设为试跑幽灵对手"
                )
                self._sync_roster_fields_locked()
        except (OSError, ValueError, RuntimeError):
            LOG.exception("AI 车手对决失败")
            status = "error"
            notice = toast = "车手对决失败"
        finally:
            with self._lock:
                self._notice_task_finished_locked(notice, toast)
                self._finish_aux_task_locked(status)

    def take_lab_export_result(self) -> dict | None:
        with self._lock:
            result = self.last_export_result
            self.last_export_result = None
            return result

    def take_task_notice(self) -> dict[str, str] | None:
        with self._lock:
            result = self._pending_task_notice
            self._pending_task_notice = None
            return result

    def _notice_task_finished_locked(self, notice: str, toast: str) -> None:
        self._view["advice"] = notice
        self._pending_task_notice = {"notice": notice, "toast": toast}

    def stop(self) -> None:
        with self._lock:
            if self._view["status"] == "running":
                self._view["status"] = "stopping"
                self._stop.set()

    def close(self) -> None:
        self.stop()
        if self._thread is not None:
            self._thread.join(timeout=2.0)
        with self._lock:
            self._save_studio_state_locked()

    def view(self) -> dict:
        with self._lock:
            view = {**self._view, "train_duration": self._train_duration}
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
            rec = self.roster.active_record()
            model = self._best if self._context == context else None
            baseline = self._baseline_model if model is not None else None
            if model is None and self._trial_driver_id == rec.driver_id:
                tag = {"driver_id": rec.driver_id, "weights_file": rec.weights_file}
                trials = []
                for kind, path in zip(("best", "baseline"), self._driver_trial_paths(rec.driver_id), strict=True):
                    if not path.is_file():
                        path = self.root / f"trial_{kind}.npz"
                    try:
                        policy = MLPPolicyRuntime.from_npz(path)
                    except (OSError, ValueError):
                        policy = None
                    trials.append(policy if policy is not None and policy.metadata == tag else None)
                model, baseline = trials
            if model is None:
                try:
                    model = self.roster.load_policy(rec.driver_id)
                except (OSError, ValueError):
                    return None
            opponent_key = str(self._view.get("ghost_opponent", "auto"))
            opponent_model = None
            opponent_label = ""
            if opponent_key.startswith("driver:"):
                opp_id = opponent_key.split(":", 1)[1]
                opp_rec = self.roster.get(opp_id)
                if opp_rec is not None and opp_id != rec.driver_id:
                    try:
                        opponent_model = self.roster.load_policy(opp_id)
                        opponent_label = f"{opp_rec.name} (Gen {opp_rec.generation})"
                    except (OSError, ValueError):
                        opponent_model = None
            return {
                "model": model,
                "baseline_model": baseline,
                "ghost_opponent": opponent_key,
                "opponent_model": opponent_model,
                "opponent_label": opponent_label,
                "scenario_id": self._view["scenario_id"],
                "surface_id": self._view["surface_id"],
                "traffic": self._view["traffic"],
                "reward_preset": self._view["reward_preset"],
                "reward_config": RewardConfig.from_mapping(self._view["reward_weights"], self._view["reward_preset"]),
                "driver_id": rec.driver_id,
                "driver_name": rec.name,
                "generation": rec.generation,
            }

    def commit_live_evolution_result(
        self,
        *,
        driver_id: str,
        weights: dict[str, np.ndarray],
        scenario_id: str,
        surface_id: str,
        style_preset: str,
        hidden_dim: int,
        added_steps: int,
        best_distance_m: float,
        best_speed_kmh: float,
        best_collisions: int,
        best_overtakes: int,
        challenge_id: str = "",
        challenge_cleared: bool = False,
        history_points: list[float] | None = None,
    ) -> dict:
        """将 3D 同屏群车演化的最佳权重、步数与课题通关结果原子提交至车手名册。"""
        with self._lock:
            rec = self.roster.get(driver_id) or self.roster.active_record()
            preset = style_preset if style_preset in REWARD_PRESETS else rec.reward_preset
            updated = self.roster.save_checkpoint(
                driver_id=rec.driver_id,
                name=rec.name,
                weights=weights,
                metadata={
                    "source": "live_evolution",
                    "scenario_id": scenario_id,
                    "surface_id": surface_id,
                    "reward_preset": preset,
                    "challenge_id": challenge_id,
                },
                algo="es",
                hidden_dim=hidden_dim,
                scenario_id=scenario_id,
                surface_id=surface_id,
                reward_preset=preset,
                added_steps=max(0, int(added_steps)),
                best_distance_m=max(rec.best_distance_m, float(best_distance_m)),
                best_speed_kmh=max(rec.best_speed_kmh, float(best_speed_kmh)),
                best_collisions=int(best_collisions),
                best_overtakes=max(rec.best_overtakes, int(best_overtakes)),
                increment_gen=added_steps > 0,
            )
            if challenge_cleared and challenge_id and challenge_id in CHALLENGE_BY_ID:
                self.roster.record_challenge_clear(updated.driver_id, challenge_id)
            self._view["scenario_id"] = scenario_id
            self._view["scenario_name"] = SCENARIO_BY_ID.get(scenario_id, SCENARIO_BY_ID["expressway-amber"]).name
            self._view["surface_id"] = surface_id
            self._view["surface_name"] = SURFACE_BY_ID.get(surface_id, SURFACE_BY_ID["dry"]).name
            self._view["reward_preset"] = preset
            self._view["reward_weights"] = RewardConfig.from_mapping(None, preset=preset).to_dict()
            self._view["best_m"] = round(float(best_distance_m), 1)
            self._view["best_speed_kmh"] = round(float(best_speed_kmh), 1)
            self._view["best_collisions"] = int(best_collisions)
            self._view["best_overtakes"] = int(best_overtakes)
            self._view["total_env_steps"] = updated.total_steps
            if history_points:
                self._view["points"] = [round(float(x), 1) for x in history_points[-CURVE_LIMIT:]]
            msg = (
                f"{updated.name} 3D 演化已保存（Gen {updated.generation} · 最远 {best_distance_m:.0f}m · 均速 {best_speed_kmh:.0f} km/h）"
            )
            if challenge_cleared and challenge_id in CHALLENGE_BY_ID:
                msg = f"通关「{CHALLENGE_BY_ID[challenge_id].title}」！{msg}"
            self._view["advice"] = msg
            self._sync_roster_fields_locked()
            self._save_studio_state_locked()
            return {"driver_id": updated.driver_id, "generation": updated.generation, "message": msg}

    def quick_inplace_dagger_fit(
        self,
        *,
        driver_id: str,
        scenario_id: str,
        surface_id: str,
        obs_batch: list,
        act_batch: list,
        sample_weights: list[float] | None = None,
    ) -> tuple[bool, MLPPolicyRuntime | None, str]:
        """赛道内零切图 1 秒轻量 DAgger 拟合：吸收玩家刚示范的走线或赞/踩反馈，L2 锚定防遗忘。"""
        if len(obs_batch) < 12:
            return False, None, "示范帧数不足（至少需要约 1 秒有效操控）"
        obs_arr = np.asarray(obs_batch, dtype=np.float32)
        act_arr = np.asarray(act_batch, dtype=np.float32)
        if obs_arr.ndim != 2 or act_arr.ndim != 2 or len(obs_arr) != len(act_arr):
            return False, None, "示范样本格式无效"
        w_arr = (
            np.ones(len(obs_arr), dtype=np.float32)
            if sample_weights is None
            else np.asarray(sample_weights, dtype=np.float32)
        )
        with self._lock:
            rec = self.roster.get(driver_id) or self.roster.active_record()
            try:
                model = self.roster.load_policy(rec.driver_id)
            except (OSError, ValueError) as exc:
                return False, None, f"加载车手权重失败：{exc}"
            mean = model.obs_mean.copy() if model.obs_mean is not None else np.zeros(model.W0.shape[0], np.float32)
            std = model.obs_std.copy() if model.obs_std is not None else np.ones(model.W0.shape[0], np.float32)
            anchor = {k: getattr(model, k).copy() for k in WEIGHT_NAMES}
            cand = {k: v.copy() for k, v in anchor.items()}
            base_mse = policy_action_mse(anchor, mean, std, obs_arr, act_arr)
            rng = np.random.default_rng(int(time.time() * 1000) & 0xFFFFFFFF)
            bc_fit(
                cand,
                mean,
                std,
                obs_arr,
                act_arr,
                rng,
                sample_weights=w_arr,
                epochs=12,
                batch_size=min(128, len(obs_arr)),
                learning_rate=1.8e-3,
                l2_anchor=0.045,
                anchor_params=anchor,
            )
            new_mse = policy_action_mse(cand, mean, std, obs_arr, act_arr)
            new_model = MLPPolicyRuntime(
                **{k: v.copy() for k, v in cand.items()},
                obs_mean=mean,
                obs_std=std,
                metadata={**model.metadata, "inplace_dagger": True},
            )
            self.demos.append(
                obs_arr,
                act_arr,
                is_dagger=True,
                scenario_id=scenario_id,
                surface_id=surface_id,
                driver_id=rec.driver_id,
            )
            updated = self.roster.save_checkpoint(
                driver_id=rec.driver_id,
                name=rec.name,
                weights={**cand, "obs_mean": mean, "obs_std": std},
                metadata=new_model.metadata,
                algo=rec.algo,
                hidden_dim=int(cand["W0"].shape[1]),
                scenario_id=scenario_id,
                surface_id=surface_id,
                reward_preset=rec.reward_preset,
                added_steps=len(obs_arr),
                best_distance_m=rec.best_distance_m,
                best_speed_kmh=rec.best_speed_kmh,
                best_collisions=rec.best_collisions,
                best_overtakes=rec.best_overtakes,
                increment_gen=True,
            )
            self._best = new_model
            self._sync_roster_fields_locked()
            self._save_studio_state_locked()
            msg = (
                f"原地学会 {len(obs_arr)} 帧示范（误差 {base_mse:.3f} -> {new_mse:.3f} · 升至 Gen {updated.generation}），立即复现走线！"
            )
            return True, new_model, msg

    def record_gp_standings(self, standings: list[dict]) -> None:
        """锦标赛完赛后将各名册车手的参赛/冠军/领奖台战绩写盘。"""
        with self._lock:
            changed = False
            for row in standings:
                did = str(row.get("driver_id") or "")
                rank = int(row.get("rank", 99))
                if did and self.roster.get(did) is not None:
                    self.roster.record_gp_result(did, rank)
                    changed = True
            if changed:
                self._sync_roster_fields_locked()
                self._save_studio_state_locked()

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
        distill_env: CoastalHighwayEnv | None = None,
        should_stop=lambda: False,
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

        if src_model is None:
            params, mean, std = init_scratch_policy(hidden_dim, rng)
            model = MLPPolicyRuntime(**{k: v.copy() for k, v in params.items()}, obs_mean=mean, obs_std=std)
            return params, mean, std, model

        if int(src_model.W0.shape[1]) != int(hidden_dim):
            # 目标网络宽度与源权重不同时，用源策略快速采样并做行为克隆蒸馏，避免退回随机盲开
            params, mean, std = init_scratch_policy(hidden_dim, rng)
            if src_model.obs_mean is not None and src_model.obs_std is not None:
                mean = src_model.obs_mean.copy()
                std = src_model.obs_std.copy()
            if distill_env is not None and not should_stop():
                obs_rows: list[np.ndarray] = []
                act_rows: list[np.ndarray] = []
                for seed in (11, 29, 47):
                    if should_stop():
                        break
                    ob, _ = distill_env.reset(seed=seed)
                    for _ in range(360):
                        if should_stop():
                            break
                        act, _ = src_model.predict(ob)
                        obs_rows.append(ob.copy())
                        act_rows.append(act.copy())
                        ob, _, term, trunc, _ = distill_env.step(act)
                        if term or trunc:
                            break
                if len(obs_rows) >= 32:
                    bc_fit(
                        params,
                        mean,
                        std,
                        np.asarray(obs_rows, dtype=np.float32),
                        np.asarray(act_rows, dtype=np.float32),
                        rng,
                        epochs=14,
                        batch_size=128,
                        learning_rate=4.0e-3,
                        should_stop=should_stop,
                    )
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
        obs_h: np.ndarray,
        act_h: np.ndarray,
        w_h: np.ndarray,
    ) -> None:
        status = "completed"
        notice = toast = "已停止学习示范"
        env = None
        try:
            driver = self.roster.active_record()
            model = self.roster.load_policy(driver_id)
            mean = model.obs_mean.copy() if model.obs_mean is not None else np.zeros(model.W0.shape[0], np.float32)
            std = model.obs_std.copy() if model.obs_std is not None else np.ones(model.W0.shape[0], np.float32)
            anchor = {name: getattr(model, name).copy() for name in WEIGHT_NAMES}
            sc = SCENARIO_BY_ID[scenario_id]
            surf = SURFACE_BY_ID[surface_id]
            with self._lock:
                traffic = self._view["traffic"] if sc.supports_traffic else 0
                weights = self._view["reward_weights"] if self._view["reward_preset"] == driver.reward_preset else None
            if weights is None and driver.reward_preset == "custom":
                weights = model.metadata.get("reward_weights")
            reward_cfg = RewardConfig.from_mapping(weights, driver.reward_preset)
            should_stop = self._stop.is_set
            env = self._build_env(sc, surf, traffic, reward_cfg, context)
            obs_self, act_self = _collect_safe_replay(env, model, should_stop)
            if should_stop():
                return
            enough_replay = len(obs_self) >= 32
            if enough_replay:
                obs_fit = np.concatenate([obs_h, obs_self])
                act_fit = np.concatenate([act_h, act_self])
                w_fit = np.concatenate([w_h, np.ones(len(obs_self), dtype=np.float32)])
            else:
                obs_fit, act_fit, w_fit = obs_h, act_h, w_h

            base_mse = policy_action_mse(anchor, mean, std, obs_h, act_h)
            baseline = _assess(env, model, sc, should_stop)
            if baseline is None or should_stop():
                return
            candidates = []
            for lr, epochs, strength in ((1.5e-4, 4, 0.08), (3.5e-4, 6, 0.03), (7.0e-4, 8, 0.01)):
                params = {k: v.copy() for k, v in anchor.items()}
                # 每个 epoch 用完整混合批次，让纠偏与安全回放共同约束每次权重更新。
                bc_fit(
                    params, mean, std, obs_fit, act_fit, np.random.default_rng(13),
                    sample_weights=w_fit, epochs=epochs, batch_size=len(obs_fit), learning_rate=lr,
                    l2_anchor=strength if enough_replay else 2.0 * strength, anchor_params=anchor,
                    should_stop=should_stop,
                )
                if should_stop():
                    return
                candidate = MLPPolicyRuntime(**params, obs_mean=mean, obs_std=std)
                score = _assess(env, candidate, sc, should_stop)
                if score is None or should_stop():
                    return
                mse = policy_action_mse(params, mean, std, obs_h, act_h)
                # 严格执行「不退步才升级」安全门槛：总体与逐种子均严禁新增碰撞、越界或求解器异常
                acceptable = _no_safety_regression(score, baseline) and (
                    _rank(score) >= _rank(baseline)
                    or (score["distance"] >= baseline["distance"] * 0.95 and mse <= base_mse * 0.80)
                )
                candidates.append((acceptable, score, mse, candidate, params))
            accepted, score, mse, candidate, params = max(
                candidates, key=lambda item: (item[0], _rank(item[1]), -item[2]),
            )
            if not accepted:
                toast = "纠偏未通过验证，已保留原权重"
                notice = (
                    f"3 档纠偏均未通过验证，已保留原权重。"
                    f"最佳候选 {score['distance']:.1f} m · 原策略 {baseline['distance']:.1f} m"
                )
                return

            with self._lock:
                if should_stop():
                    return
                scenario_key = f"{sc.id}/{surf.id}"
                history_key = f"{self._view['history_scenario_id']}/{self._view['history_surface_id']}"
                prior = (
                    self._view if scenario_key == history_key
                    else self._view["scenario_records"].get(scenario_key, {})
                )
                historical = self._best_metrics(score, prior)
                rec = self.roster.save_checkpoint(
                    driver_id=driver_id,
                    name=None,
                    weights={**params, "obs_mean": mean, "obs_std": std},
                    metadata={
                        "dagger_loss": round(mse, 5), "samples": len(obs_h), "reward_weights": reward_cfg.to_dict(),
                    },
                    algo=driver.algo if driver.algo in ALGORITHMS else "ppo",
                    hidden_dim=int(params["W0"].shape[1]),
                    scenario_id=scenario_id,
                    surface_id=surface_id,
                    reward_preset=driver.reward_preset,
                    added_steps=0,
                    best_distance_m=historical["best_m"],
                    best_speed_kmh=historical["best_speed_kmh"],
                    best_collisions=historical["best_collisions"],
                    best_overtakes=historical["best_overtakes"],
                )
                self._license_report = None
                self._best = candidate
                self._baseline_model = model
                trial = {
                    "scenario_id": sc.id, "scenario_name": sc.name, "surface_id": surf.id,
                    "surface_name": surf.name, "traffic": traffic,
                }
                self._active_trial_cfg = {**trial, "reward_config": reward_cfg}
                self._view.update(
                    trial, algo=rec.algo, reward_preset=rec.reward_preset, reward_weights=reward_cfg.to_dict(),
                    history_scenario_id=sc.id, history_surface_id=surf.id, history_traffic=traffic,
                    history_context_tag=_context_tag(context),
                )
                if scenario_key != history_key:
                    # 跨赛道/路面学习示范时先清空旧赛道曲线，防止不同赛道折线混画在同一坐标轴
                    for series in CURVE_METRICS:
                        self._view[series] = []
                    self._view["point_accepted"] = []
                    self._view["updates"] = 0
                    self._view["baseline_m"] = baseline["distance"]
                    self._view["baseline_speed_kmh"] = baseline["speed_kmh"]
                elif self._view["baseline_m"] is None:
                    self._view["baseline_m"] = baseline["distance"]
                    self._view["baseline_speed_kmh"] = baseline["speed_kmh"]
                self._view.update(historical)
                self._remember_scenario_best_locked()
                self._view["updates"] += 1
                self._view["last_failure_spot"] = str(score.get("failure_spot", ""))
                self._append_curve_locked((baseline, False), (score, True))
                toast = f"纠偏验证通过 · Gen {rec.generation}"
                notice = (
                    f"已吸收 {len(obs_h)} 帧示范与纠偏样本（MSE {base_mse:.3f}→{mse:.3f}，"
                    f"验证 {baseline['distance']:.1f}→{score['distance']:.1f} m），车手升至 Gen {rec.generation}"
                )
                self._save_trial_locked()
                self._sync_roster_fields_locked()
        except (OSError, ValueError, RuntimeError, FloatingPointError):
            LOG.exception("DAgger 纠错微调失败")
            status = "error"
            notice = toast = "学习示范失败"
        finally:
            try:
                if env is not None:
                    env.close()
            finally:
                with self._lock:
                    self._notice_task_finished_locked(notice, toast)
                    self._finish_aux_task_locked(status)

    def _run_license_exam(self, driver_id: str, context: tuple) -> None:
        status = "completed"
        notice = toast = "已停止执照考评"
        try:
            policy = self.roster.load_policy(driver_id)
            vehicle_config, input_config, controller_profile = context
            workers = min(5, max(2, (os.cpu_count() or 4) // 4))
            report = run_license_exam(
                policy, vehicle_config, input_config, controller_profile, workers=workers, should_stop=self._stop.is_set,
            )
            with self._lock:
                if report is None or self._stop.is_set():
                    return
                rec = self.roster.update_license(driver_id, report)
                toast = f"驾照考评完成 · {report['tier']}执照"
                tier_note = f"（{report['tier_note']}）" if report.get("tier_note") else ""
                notice = (
                    f"{rec.name} 完成盲测，综合 {report['overall_score']:.1f} 分，"
                    f"获颁{report['tier']}执照（通过 {report['passed_count']}/{report['total_count']} 项）{tier_note}"
                )
                if driver_id == self.roster.active_id:
                    self._license_report = report
                else:
                    path = self._driver_state_path(driver_id)
                    saved = self._read_studio_state(path)
                    self._write_studio_state(path, {
                        **saved, "driver_id": driver_id, "license_report": report, "advice": notice,
                    })
                self._sync_roster_fields_locked()
        except (OSError, ValueError, RuntimeError):
            LOG.exception("AI 驾照盲测失败")
            status = "error"
            notice = toast = "驾照盲测失败"
        finally:
            with self._lock:
                self._notice_task_finished_locked(notice, toast)
                self._finish_aux_task_locked(status)

    def _run(self, cfg: dict, context: tuple) -> None:
        duration = int(cfg["duration"])
        deadline = self._started + duration

        def should_stop() -> bool:
            return self._stop.is_set() or time.monotonic() >= deadline

        envs: list[CoastalHighwayEnv] = []
        eval_envs: list[CoastalHighwayEnv] = []
        status = "completed"
        saved_driver_id = cfg["driver_id"]
        saved_name = cfg["driver_name"]
        previous_steps = self._view["total_env_steps"]
        total_steps = 0
        booked_steps = 0
        failure_counts = dict(self._view["failure_counts"])
        try:
            rng = np.random.default_rng()
            curriculum_enabled = bool(cfg["curriculum"])
            stage_idx = int(cfg.get("curriculum_stage", 0))
            sc = SCENARIO_BY_ID[cfg["scenario_id"]]
            surf = SURFACE_BY_ID[cfg["surface_id"]]
            traffic = int(cfg["traffic"])
            reward_cfg: RewardConfig = cfg["reward_config"]
            algo = str(cfg["algo"])
            hidden_dim = int(cfg["hidden_dim"])
            rate_index = int(cfg["rate_index"])
            explore_index = int(cfg["explore_index"])
            is_scratch = cfg["init_mode"] == "scratch"

            def set_phase(label: str) -> None:
                with self._lock:
                    self._view["phase_label"] = label

            workers = min(8, max(2, (os.cpu_count() or 4) // 2))
            for _ in range(workers):
                envs.append(self._build_env(sc, surf, traffic, reward_cfg, context))
            for _ in sc.validation_seeds or VALIDATION_SEEDS:
                eval_envs.append(self._build_env(sc, surf, traffic, reward_cfg, context))

            params, mean, std, model = self._init_policy(
                cfg["init_mode"],
                hidden_dim,
                cfg["driver_id"],
                rng,
                distill_env=eval_envs[0],
                should_stop=should_stop,
            )
            live_model = self.roster.load_policy(saved_driver_id) if saved_driver_id else model

            # 若勾选人机共训且存在示范/纠错样本：从零模式直接 BC 起步，续训/出厂模式延后到基线评估后做锚定自回放预热
            demo_warmup = None
            if cfg["use_demos"]:
                with self._lock:
                    obs_d, act_d, w_d = self.demos.load_for_scenario(
                        sc.id, surface_id=surf.id, driver_id=saved_driver_id or "",
                    )
                if len(obs_d) >= 8:
                    if is_scratch:
                        set_phase("BC 预热")
                        bc_fit(params, mean, std, obs_d, act_d, rng, sample_weights=w_d, epochs=8, should_stop=should_stop)
                        model = MLPPolicyRuntime(**{k: v.copy() for k, v in params.items()}, obs_mean=mean, obs_std=std)
                    else:
                        demo_warmup = (obs_d, act_d, w_d)

            self._baseline_model = live_model if saved_driver_id else model
            if algo == "es":
                es_lr = SCRATCH_ES_LRS[rate_index] if is_scratch else CONTINUE_ES_LRS[rate_index]
                es_sigma = SCRATCH_ES_SIGMAS[explore_index] if is_scratch else CONTINUE_ES_SIGMAS[explore_index]
                es_init_sigma = es_sigma
                # 短时训练（30s/60s）按时长收紧种群规模，确保计时内必定产出多轮完整更新与评估
                es_pop = 16 if duration <= 30 else (24 if duration <= 60 else 32)
                es_trainer = ESUpdates(
                    params,
                    mean,
                    std,
                    rng,
                    learning_rate=es_lr,
                    sigma=es_sigma,
                    population=es_pop,
                )
                ppo_trainer = None
            else:
                ppo_lr = SCRATCH_PPO_LRS[rate_index] if is_scratch else LEARNING_RATES[rate_index]
                ppo_std = SCRATCH_PPO_STDS[explore_index] if is_scratch else EXPLORE_STDS[explore_index]
                min_std = (0.10, 0.12) if is_scratch else (max(0.04, ppo_std[0] * 0.55), max(0.05, ppo_std[1] * 0.55))
                ppo_trainer = PPOUpdates(
                    params,
                    mean,
                    std,
                    rng,
                    learning_rate=ppo_lr,
                    action_std=ppo_std,
                    min_action_std=min_std,
                    anneal_updates=max(32, int(duration)),
                    target_kl=0.045 if is_scratch else 0.022,
                    noise_corr=0.68 if is_scratch else 0.62,
                    critic_warmup_epochs=8 if is_scratch else 12,
                )
                es_init_sigma = 0.0
                es_trainer = None

            seed_cursors = [int(rng.integers(0, 100)) for _ in range(workers)]
            obs_list = [env.reset(seed=seed_cursors[i])[0] for i, env in enumerate(envs)]
            gen_bumped = False

            with ThreadPoolExecutor(max_workers=workers) as pool:
                set_phase("评估基线")
                baseline = _assess_parallel(eval_envs, self._baseline_model, sc, should_stop, executor=pool)
                if saved_driver_id is None:
                    with self._lock:
                        rec = self.roster.save_checkpoint(
                            driver_id=None, name=saved_name,
                            weights={**params, "obs_mean": mean, "obs_std": std},
                            metadata={"training_score": baseline, "reward_weights": reward_cfg.to_dict()},
                            algo=algo, hidden_dim=hidden_dim, scenario_id=sc.id, surface_id=surf.id,
                            reward_preset=cfg["reward_preset"], added_steps=0,
                            best_distance_m=baseline["distance"] if baseline else 0.0,
                            best_speed_kmh=baseline["speed_kmh"] if baseline else 0.0,
                            best_collisions=baseline["collisions"] if baseline else 0,
                            best_overtakes=baseline["overtakes"] if baseline else 0,
                            increment_gen=False,
                        )
                        saved_driver_id, saved_name = rec.driver_id, rec.name
                        self._new_driver_pending = False
                        self._trial_driver_id = ""
                        self._sync_roster_fields_locked()
                if baseline is None:
                    return

                best = baseline
                best_params = {k: v.copy() for k, v in params.items()}
                # 跨宽度续训时单独维护目标宽度下的训练最优与晋级模型，杜绝旧宽度达标却用未达标学生权重采样
                width_changed = int(self._baseline_model.W0.shape[1]) != int(params["W0"].shape[1])
                if width_changed and not should_stop():
                    student_base = _assess_parallel(eval_envs, model, sc, should_stop, executor=pool)
                    train_best = student_base if student_base is not None else baseline
                    train_best_model = model
                else:
                    train_best = baseline
                    train_best_model = self._baseline_model
                self._publish(
                    self._baseline_model, baseline, failure_counts, previous_steps + total_steps, surf.id,
                    initial=True, preserve_baseline=cfg["same_history"], run_steps=total_steps, accepted=True,
                )

                # 续训/出厂模式开启 BC 预热时，使用安全自回放 + L2 锚定微调并做严格不退步门禁；
                # 若预热策略直接超过基线，立即提交检查点并发布，确保试跑/名册/曲线指向同一版权重。
                if demo_warmup is not None and not should_stop():
                    set_phase("BC 预热")
                    obs_d, act_d, w_d = demo_warmup
                    anchor = {k: v.copy() for k, v in params.items()}
                    base_mse = policy_action_mse(anchor, mean, std, obs_d, act_d)
                    obs_self, act_self = _collect_safe_replay(eval_envs[0], model, should_stop)
                    if not should_stop():
                        enough_replay = len(obs_self) >= 32
                        if enough_replay:
                            obs_fit = np.concatenate([obs_d, obs_self])
                            act_fit = np.concatenate([act_d, act_self])
                            w_fit = np.concatenate([w_d, np.ones(len(obs_self), dtype=np.float32)])
                        else:
                            obs_fit, act_fit, w_fit = obs_d, act_d, w_d
                        cand_params = {k: v.copy() for k, v in anchor.items()}
                        bc_fit(
                            cand_params, mean, std, obs_fit, act_fit, rng,
                            sample_weights=w_fit, epochs=5, batch_size=len(obs_fit), learning_rate=3.5e-4,
                            l2_anchor=0.03 if enough_replay else 0.06, anchor_params=anchor,
                            should_stop=should_stop,
                        )
                        if not should_stop():
                            bc_cand = MLPPolicyRuntime(**{k: v.copy() for k, v in cand_params.items()}, obs_mean=mean, obs_std=std)
                            bc_score = _assess_parallel(eval_envs, bc_cand, sc, should_stop, executor=pool)
                            if bc_score is not None:
                                bc_mse = policy_action_mse(cand_params, mean, std, obs_d, act_d)
                                acceptable = _no_safety_regression(bc_score, train_best) and (
                                    _rank(bc_score) >= _rank(train_best)
                                    or (bc_score["distance"] >= train_best["distance"] * 0.95 and bc_mse <= base_mse * 0.80)
                                )
                                if acceptable:
                                    for k in WEIGHT_NAMES:
                                        params[k][:] = cand_params[k]
                                    model = bc_cand
                                    if _rank(bc_score) > _rank(train_best):
                                        train_best = bc_score
                                        train_best_model = bc_cand
                                        best_params = {k: cand_params[k].copy() for k in WEIGHT_NAMES}
                                    if _rank(bc_score) > _rank(best):
                                        best_weights_snap = {k: cand_params[k].copy() for k in WEIGHT_NAMES}
                                        with self._lock:
                                            historical = self._best_metrics(bc_score, self._view)
                                            rec = self.roster.save_checkpoint(
                                                driver_id=saved_driver_id,
                                                name=saved_name,
                                                weights={**best_weights_snap, "obs_mean": mean, "obs_std": std},
                                                metadata={
                                                    "training_score": bc_score,
                                                    "scenario_id": sc.id,
                                                    "surface_id": surf.id,
                                                    "algo": algo,
                                                    "reward_weights": reward_cfg.to_dict(),
                                                    "bc_warmup": True,
                                                },
                                                algo=algo,
                                                hidden_dim=hidden_dim,
                                                scenario_id=sc.id,
                                                surface_id=surf.id,
                                                reward_preset=cfg["reward_preset"],
                                                added_steps=0,
                                                best_distance_m=historical["best_m"],
                                                best_speed_kmh=historical["best_speed_kmh"],
                                                best_collisions=historical["best_collisions"],
                                                best_overtakes=historical["best_overtakes"],
                                                increment_gen=not gen_bumped,
                                            )
                                        saved_driver_id, saved_name = rec.driver_id, rec.name
                                        gen_bumped = True
                                        best = bc_score
                                        best_params = best_weights_snap
                                        self._publish(
                                            bc_cand, bc_score, failure_counts, previous_steps + total_steps, surf.id,
                                            checkpoint=True, run_steps=total_steps, accepted=True,
                                        )
                stale_iters = 0
                collapse_streak = 0
                restart_phase = 0

                iter_idx = 0
                while not should_stop():
                    set_phase("并行采样")
                    if ppo_trainer is not None:
                        # 30 秒短训前两轮用 1024 步快速出首批评估点，后续切回 2048 步稳步爬升
                        ppo_batch = 1024 if (duration <= 30 and iter_idx < 2) else 2048
                        obs_list, seed_cursors, reasons, step_n = ppo_trainer.update_parallel(
                            envs, obs_list, seed_cursors, ppo_batch, executor=pool, should_stop=should_stop,
                        )
                        total_steps += step_n
                        for k, cnt in reasons.items():
                            failure_counts[k] = failure_counts.get(k, 0) + cnt
                        if obs_list is None:
                            break
                    else:
                        assert es_trainer is not None
                        # ES 评估视野随当前最佳里程动态放开，避免在长弯道被截断而永远学不到后半段
                        est_need_steps = int(max(420, (best["distance"] / max(10.0, best["speed_kmh"] / 3.6)) * 20.0 * 1.65))
                        es_horizon = min(sc.validation_steps, max(420, est_need_steps))
                        ok, reasons, step_n = es_trainer.update_parallel(
                            envs, es_horizon, (iter_idx * 7) % 100,
                            executor=pool, should_stop=should_stop,
                        )
                        total_steps += step_n
                        for k, cnt in reasons.items():
                            failure_counts[k] = failure_counts.get(k, 0) + cnt
                        if not ok:
                            break
                    iter_idx += 1

                    set_phase("留出评估")
                    candidate = MLPPolicyRuntime(
                        **{name: arr.copy() for name, arr in params.items()}, obs_mean=mean, obs_std=std
                    )
                    # ES 同时并发评估均值策略与本代最优扰动个体（共用线程池消除串行等待）
                    elite_cand = None
                    if es_trainer is not None and es_trainer.last_best_candidate is not None and not should_stop():
                        elite_cand = MLPPolicyRuntime(
                            **{name: arr.copy() for name, arr in es_trainer.last_best_candidate.items()},
                            obs_mean=mean,
                            obs_std=std,
                        )
                    if elite_cand is not None and len(envs) >= len(eval_envs):
                        seeds = sc.validation_seeds or VALIDATION_SEEDS
                        max_steps = sc.validation_steps or VALIDATION_STEPS
                        n_seeds = len(seeds)
                        eval_jobs = [
                            (eval_envs[i], candidate, seeds[i]) for i in range(n_seeds)
                        ] + [
                            (envs[i], elite_cand, seeds[i]) for i in range(n_seeds)
                        ]
                        raw_outs = list(
                            pool.map(
                                lambda job, limit=max_steps: _eval_one_seed(job[0], job[1], job[2], limit, should_stop),
                                eval_jobs,
                            )
                        )
                        score = _aggregate_eval_results(raw_outs[:n_seeds])
                        elite_score = _aggregate_eval_results(raw_outs[n_seeds:])
                        if score is None:
                            break
                        if elite_score is not None and _rank(elite_score) > _rank(score):
                            candidate = elite_cand
                            score = elite_score
                            for k in WEIGHT_NAMES:
                                params[k][:] = 0.75 * es_trainer.last_best_candidate[k] + 0.25 * params[k]
                    else:
                        score = _assess_parallel(eval_envs, candidate, sc, should_stop, executor=pool)
                        if score is None:
                            break
                        if elite_cand is not None and not should_stop():
                            elite_score = _assess_parallel(eval_envs, elite_cand, sc, should_stop, executor=pool)
                            if elite_score is not None and _rank(elite_score) > _rank(score):
                                candidate = elite_cand
                                score = elite_score
                                for k in WEIGHT_NAMES:
                                    params[k][:] = 0.75 * es_trainer.last_best_candidate[k] + 0.25 * params[k]

                    if _rank(score) > _rank(train_best):
                        train_best = score
                        train_best_model = candidate
                        best_params = {name: getattr(candidate, name).copy() for name in WEIGHT_NAMES}
                    improved = _rank(score) > _rank(best)
                    if improved:
                        best_weights_snap = {name: getattr(candidate, name).copy() for name in WEIGHT_NAMES}
                        with self._lock:
                            historical = self._best_metrics(score, self._view)
                            rec = self.roster.save_checkpoint(
                                driver_id=saved_driver_id,
                                name=saved_name,
                                weights={**best_weights_snap, "obs_mean": mean, "obs_std": std},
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
                                added_steps=total_steps - booked_steps,
                                best_distance_m=historical["best_m"],
                                best_speed_kmh=historical["best_speed_kmh"],
                                best_collisions=historical["best_collisions"],
                                best_overtakes=historical["best_overtakes"],
                                increment_gen=not gen_bumped,
                            )
                        booked_steps = total_steps
                        saved_driver_id = rec.driver_id
                        saved_name = rec.name
                        gen_bumped = True
                        best = score
                        train_best = score
                        train_best_model = candidate
                        best_params = best_weights_snap
                        stale_iters = 0
                        collapse_streak = 0
                        if es_trainer is not None:
                            es_trainer.sigma = max(es_init_sigma * 0.55, es_trainer.sigma * 0.96)
                        self._publish(
                            candidate, score, failure_counts, previous_steps + total_steps, surf.id,
                            checkpoint=True, run_steps=total_steps, accepted=True,
                        )
                    else:
                        stale_iters += 1
                        self._publish(
                            None, score, failure_counts, previous_steps + total_steps, surf.id,
                            run_steps=total_steps, accepted=False,
                        )
                        # 长时训练防停滞机制：仅在连续严重退化时回锚；平台期采用周期性探索脉冲跳出局部最优，避免被锁死
                        severe_drop = (
                            score["distance"] < best["distance"] * (0.45 if is_scratch else 0.72)
                            and score["reward"] < best["reward"] - (45.0 if is_scratch else 20.0)
                            and best["distance"] >= 140.0
                        )
                        collapse_streak = (collapse_streak + 1) if severe_drop else 0
                        if es_trainer is not None:
                            if collapse_streak >= 2 or stale_iters >= 4:
                                for k in WEIGHT_NAMES:
                                    params[k][:] = 0.88 * best_params[k] + 0.12 * params[k]
                                    es_trainer.opt.m[k] *= 0.25
                                restart_phase += 1
                                # 交替放大/收紧扰动：奇数次放大跳出瓶颈，偶数次收紧精细打磨
                                if restart_phase % 2 == 1:
                                    es_trainer.sigma = min(0.26, max(es_init_sigma * 1.45, es_trainer.sigma * 1.35))
                                else:
                                    es_trainer.sigma = max(0.022, es_init_sigma * 0.65)
                                stale_iters = 0
                                collapse_streak = 0
                        elif ppo_trainer is not None:
                            if collapse_streak >= (2 if is_scratch else 1):
                                for k in WEIGHT_NAMES:
                                    params[k][:] = 0.85 * best_params[k] + 0.15 * params[k]
                                    ppo_trainer.opt_pi.m[k] *= 0.25
                                collapse_streak = 0
                                stale_iters = 0
                            elif stale_iters >= 8:
                                # 连续 8 轮无突破时提升探索脉冲，帮助 PPO 跳出局部平台期
                                ppo_trainer.pulse_exploration()
                                stale_iters = 0

                    # 自动科目晋级：仅当当前训练宽度下的最优策略达标时才晋级，严格携带同一套权重进入下一科
                    if curriculum_enabled and stage_idx + 1 < len(CURRICULUM_STAGES):
                        st = CURRICULUM_STAGES[stage_idx]
                        if (
                            train_best["collisions"] <= st.promote_max_collisions
                            and train_best["incidents"] == 0
                            and train_best["distance"] >= st.promote_distance_m
                        ):
                            set_phase("科目晋级")
                            next_st = CURRICULUM_STAGES[stage_idx + 1]
                            next_sc = SCENARIO_BY_ID[next_st.scenario_id]
                            next_surf = SURFACE_BY_ID[next_st.surface_id]
                            next_traffic = next_st.traffic
                            # 新科目基线完成前，保留当前阶段投影与曲线。
                            for e in [*envs, *eval_envs]:
                                e.close()
                            envs, eval_envs = [], []
                            for _ in range(workers):
                                envs.append(self._build_env(next_sc, next_surf, next_traffic, reward_cfg, context))
                            for _ in next_sc.validation_seeds or VALIDATION_SEEDS:
                                eval_envs.append(self._build_env(next_sc, next_surf, next_traffic, reward_cfg, context))
                            obs_list = [env.reset(seed=seed_cursors[i])[0] for i, env in enumerate(envs)]
                            promoted_model = train_best_model
                            promoted_base = _assess_parallel(
                                eval_envs, promoted_model, next_sc, should_stop, executor=pool,
                            )
                            if promoted_base is None or should_stop() or not self._publish(
                                promoted_model, promoted_base, {}, previous_steps + total_steps, next_surf.id,
                                initial=True, promotion=(stage_idx + 1, next_st), run_steps=total_steps, accepted=True,
                            ):
                                break
                            stage_idx += 1
                            sc, surf, traffic = next_sc, next_surf, next_traffic
                            best = promoted_base
                            train_best = promoted_base
                            train_best_model = promoted_model
                            best_params = {k: getattr(promoted_model, k).copy() for k in WEIGHT_NAMES}
                            for key in WEIGHT_NAMES:
                                params[key][:] = best_params[key]
                            if es_trainer is not None:
                                es_trainer.sigma = es_init_sigma
                                for key in WEIGHT_NAMES:
                                    es_trainer.opt.m[key] *= 0.25
                            elif ppo_trainer is not None:
                                ppo_trainer.reset_critic_warmup()
                                ppo_trainer.pulse_exploration(hold_updates=3)
                                for key in WEIGHT_NAMES:
                                    ppo_trainer.opt_pi.m[key] *= 0.25
                            failure_counts = {}
                            stale_iters = collapse_streak = 0
        except (OSError, ValueError, RuntimeError, FloatingPointError):
            LOG.exception("游戏内 AI 训练失败")
            status = "error"
        finally:
            for e in envs:
                e.close()
            for e in eval_envs:
                e.close()
            with self._lock:
                if self._new_driver_pending:
                    self._new_driver_pending = False
                    self._load_active_driver_state_locked()
                else:
                    self._view["total_env_steps"] = previous_steps + total_steps
                    self._view["failure_counts"] = failure_counts
                    if total_steps:
                        elapsed = max(0.1, time.monotonic() - self._started)
                        self._view["steps_per_sec"] = round(total_steps / elapsed)
                if saved_driver_id and total_steps > booked_steps:
                    try:
                        self.roster.add_training_steps(saved_driver_id, total_steps - booked_steps)
                    except OSError:
                        LOG.exception("保存 AI 车手累计训练步数失败")
                        status = "error"
                self._view["elapsed"] = min(duration, int(time.monotonic() - self._started))
                self._view["status"] = "stopped" if self._stop.is_set() and status != "error" else status
                self._view["phase_label"] = "就绪"
                self._sync_roster_fields_locked()
                self._save_studio_state_locked()

    @staticmethod
    def _best_metrics(score: dict, prior: dict) -> dict:
        candidate = {key: score[metric] for key, metric in BEST_METRICS.items()}
        if prior and prior.get("best_m") is not None:
            prior_norm = {
                key: prior[key] if prior.get(key) is not None else candidate[key]
                for key in BEST_METRICS
            }
            if _score_rank_from_metrics(prior_norm) > _score_rank_from_metrics(candidate):
                return prior_norm
        return candidate

    def _append_curve_locked(self, *entries) -> None:
        scores: list[dict] = []
        flags: list[bool] = []
        for entry in entries:
            if isinstance(entry, tuple):
                scores.append(entry[0])
                flags.append(bool(entry[1]))
            else:
                scores.append(entry)
                flags.append(True)
        for series, metric in CURVE_METRICS.items():
            self._view[series] = [*self._view[series], *(score[metric] for score in scores)][-CURVE_LIMIT:]
        self._view["point_accepted"] = [*self._view.get("point_accepted", []), *flags][-CURVE_LIMIT:]

    def _publish(
        self,
        model: MLPPolicyRuntime | None,
        score: dict,
        failure_counts: dict[str, int],
        total_steps: int,
        surface_id: str,
        *,
        initial: bool = False,
        checkpoint: bool = False,
        promotion: tuple[int, CurriculumStage] | None = None,
        preserve_baseline: bool = False,
        run_steps: int | None = None,
        accepted: bool | None = None,
    ) -> bool:
        elapsed = max(0.1, time.monotonic() - self._started)
        with self._lock:
            if promotion is not None:
                if self._stop.is_set():
                    return False
                stage_idx, stage = promotion
                trial = {
                    "scenario_id": stage.scenario_id, "scenario_name": SCENARIO_BY_ID[stage.scenario_id].name,
                    "surface_id": stage.surface_id, "surface_name": SURFACE_BY_ID[stage.surface_id].name,
                    "traffic": stage.traffic,
                }
                self._active_trial_cfg.update(trial)
                self._view.update(
                    trial, curriculum_stage=stage_idx, curriculum_label=stage.label,
                    history_scenario_id=stage.scenario_id, history_surface_id=stage.surface_id,
                    history_traffic=stage.traffic,
                    best_m=None, best_speed_kmh=None, best_collisions=None, best_safety_pct=None, best_overtakes=0,
                    last_failure_spot="",
                )
                for key in CURVE_METRICS:
                    self._view[key] = []
                self._view["point_accepted"] = []
                self._baseline_model = model
            if checkpoint:
                self._license_report = None
            if initial:
                if not preserve_baseline or self._view["baseline_m"] is None:
                    self._view["baseline_m"] = score["distance"]
                    self._view["baseline_speed_kmh"] = score["speed_kmh"]
            else:
                self._view["updates"] += 1
            self._view["total_env_steps"] = int(total_steps)
            self._view["steps_per_sec"] = round((total_steps if run_steps is None else run_steps) / elapsed)
            is_accepted = bool(model is not None) if accepted is None else bool(accepted)
            self._append_curve_locked((score, is_accepted))
            self._view["failure_counts"] = dict(failure_counts)
            failure_spot = str(score.get("failure_spot", ""))
            self._view["last_failure_spot"] = failure_spot
            if model is not None:
                self._best = model
                self._save_trial_locked()
                self._view.update(self._best_metrics(score, self._view))
                self._remember_scenario_best_locked()
            self._view["advice"] = _coaching_advice(
                failure_counts,
                score,
                surface_id,
                baseline_m=self._view.get("baseline_m"),
                failure_spot=failure_spot,
            )
            self._sync_roster_fields_locked()
            self._save_studio_state_locked()
            return True


def _collect_safe_replay(env: CoastalHighwayEnv, policy: MLPPolicyRuntime, should_stop) -> tuple[list, list]:
    obs_rows, act_rows = [], []
    for seed in (13, 29, 47):
        if should_stop():
            break
        start = len(obs_rows)
        obs, _ = env.reset(seed=seed)
        for _ in range(450):
            if should_stop():
                return obs_rows, act_rows
            action, _ = policy.predict(obs)
            obs_rows.append(obs.copy())
            act_rows.append(action.copy())
            obs, _, terminated, truncated, info = env.step(action)
            if info["termination_reason"] in ("collision", "offroad", "stalled"):
                keep = max(start, len(obs_rows) - 30)
                del obs_rows[keep:]
                del act_rows[keep:]
                break
            if terminated or truncated:
                break
    return obs_rows, act_rows


def _eval_one_seed(
    env: CoastalHighwayEnv,
    policy: MLPPolicyRuntime,
    seed: int,
    max_steps: int,
    should_stop,
) -> dict | None:
    obs, reset_info = env.reset(seed=seed)
    init_diag = reset_info.get("solver_diagnostics") if isinstance(reset_info, dict) else None
    init_solver = int(init_diag["fail_count"] + init_diag["emergency_damped_count"]) if init_diag else 0
    ep_r = 0.0
    speed_sum = 0.0
    step_count = 0
    info = reset_info
    for _ in range(max_steps):
        if should_stop():
            return None
        action, _ = policy.predict(obs)
        obs, r, terminated, truncated, info = env.step(action)
        ep_r += r
        speed_sum += float(info["speed_kmh"])
        step_count += 1
        if terminated or truncated:
            break
    ep_col = int(info["collisions"])
    ep_inc = int(info["termination_reason"] in ("offroad", "stalled"))
    diag = info["solver_diagnostics"]
    reason = str(info.get("termination_reason", ""))
    dist_m = max(0.0, float(info["progress_m"]))
    return {
        "distance": dist_m,
        "reward": ep_r,
        "mean_speed": (speed_sum / step_count) if step_count else 0.0,
        "collisions": ep_col,
        "incidents": ep_inc,
        "overtakes": int(info["overtakes"]),
        "clean": 1 if (ep_col == 0 and ep_inc == 0) else 0,
        "solver": max(0, int(diag["fail_count"] + diag["emergency_damped_count"]) - init_solver),
        "failure_reason": reason if reason in ("collision", "offroad", "stalled") else "",
        "failure_s": dist_m if reason in ("collision", "offroad", "stalled") else None,
    }


def _aggregate_eval_results(results: list[dict | None]) -> dict | None:
    if any(r is None for r in results) or not results:
        return None
    valid = [r for r in results if r is not None]
    n = len(valid)
    reason_cn = {"collision": "碰撞", "offroad": "冲出路面", "stalled": "低速停滞"}
    fails = [r for r in valid if r.get("failure_reason")]
    failure_spot = ""
    if fails:
        earliest = min(fails, key=lambda r: float(r.get("failure_s") or 0.0))
        failure_spot = f"{float(earliest['failure_s']):.0f}m 处{reason_cn.get(earliest['failure_reason'], '失误')}"
    return {
        "distance": round(sum(r["distance"] for r in valid) / n, 1),
        "speed_kmh": round(sum(r["mean_speed"] for r in valid) / n, 1),
        "safety_pct": round(100.0 * sum(r["clean"] for r in valid) / n, 1),
        "reward": round(sum(r["reward"] for r in valid) / n, 1),
        "collisions": sum(r["collisions"] for r in valid),
        "incidents": sum(r["incidents"] for r in valid),
        "overtakes": sum(r["overtakes"] for r in valid),
        "solver": sum(r["solver"] for r in valid),
        "seed_safety": [(r["collisions"], r["incidents"], r["solver"]) for r in valid],
        "failure_spot": failure_spot,
    }


def _assess(env: CoastalHighwayEnv, policy: MLPPolicyRuntime, sc: TrainingScenarioSpec, should_stop) -> dict | None:
    seeds = sc.validation_seeds or VALIDATION_SEEDS
    max_steps = sc.validation_steps or VALIDATION_STEPS
    out = [_eval_one_seed(env, policy, seed, max_steps, should_stop) for seed in seeds]
    return _aggregate_eval_results(out)


def _assess_parallel(
    eval_envs: list[CoastalHighwayEnv],
    policy: MLPPolicyRuntime,
    sc: TrainingScenarioSpec,
    should_stop,
    *,
    executor: ThreadPoolExecutor | None = None,
) -> dict | None:
    seeds = sc.validation_seeds or VALIDATION_SEEDS
    max_steps = sc.validation_steps or VALIDATION_STEPS
    if executor is None or len(eval_envs) < len(seeds) or len(seeds) <= 1:
        return _assess(eval_envs[0], policy, sc, should_stop)
    outs = list(
        executor.map(
            lambda pair: _eval_one_seed(eval_envs[pair[0]], policy, pair[1], max_steps, should_stop),
            enumerate(seeds),
        )
    )
    return _aggregate_eval_results(outs)


def _rank(score: dict) -> tuple:
    stalled = int(score["distance"] < 35.0 and score["speed_kmh"] < 15.0)
    clean = int(score["collisions"] == 0 and score["incidents"] == 0 and not stalled)
    if clean:
        return (-score["solver"], 1, 1, score["distance"] + 0.4 * score["reward"], score["distance"])
    progress_score = (
        score["distance"]
        + 1.5 * score["reward"]
        - 60.0 * score["collisions"]
        - 40.0 * score["incidents"]
    )
    return (-score["solver"], 0, 1 - stalled, progress_score, score["distance"])
