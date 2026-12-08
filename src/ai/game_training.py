"""AI 车手学院核心管理器：车手名册、6 关课题进度、3D 群车演化存档、赛道原地 1 秒带教与锦标赛战绩。"""

from __future__ import annotations

import json
import time
from pathlib import Path
from threading import Lock

import numpy as np

from ai.observation import OBS_DIM
from ai.policy_runtime import MLPPolicyRuntime
from ai.ppo_training import WEIGHT_NAMES, bc_fit, policy_action_mse
from ai.roster import DriverRoster, _atomic_write_json, derive_driving_tags
from ai.scenarios import (
    CHALLENGE_BY_ID,
    REWARD_PRESETS,
    SCENARIO_BY_ID,
    SURFACE_BY_ID,
    RewardConfig,
    challenge_catalog_payload,
    resolve_scenario_id,
    scenario_catalog_payload,
)


class GameAITraining:
    """面向玩家的精简 AI 车手学院管理器（单一数据源，无科研调参/后台线程冗余）。"""

    def __init__(self, root: Path, initial_weights: Path):
        self.root = Path(root)
        self.initial_weights = Path(initial_weights)
        self.roster = DriverRoster(self.root, self.initial_weights)
        self._lock = Lock()
        self._prefs_path = self.root / "academy_prefs.json"
        self._scenario_id = "coastal-corridor"
        self._surface_id = "dry"
        self._reward_preset = "balanced"
        self._last_notice = ""
        self._load_prefs()

    def _load_prefs(self) -> None:
        if not self._prefs_path.is_file():
            return
        try:
            saved = json.loads(self._prefs_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if not isinstance(saved, dict):
            return
        self._scenario_id = resolve_scenario_id(saved.get("scenario_id"))
        sf = str(saved.get("surface_id", "dry")).strip()
        self._surface_id = sf if sf in SURFACE_BY_ID else "dry"
        rp = str(saved.get("reward_preset", "balanced")).strip()
        self._reward_preset = rp if rp in REWARD_PRESETS else "balanced"

    def _save_prefs_locked(self) -> None:
        try:
            _atomic_write_json(
                self._prefs_path,
                {
                    "version": 3,
                    "scenario_id": self._scenario_id,
                    "surface_id": self._surface_id,
                    "reward_preset": self._reward_preset,
                },
            )
        except OSError:
            pass

    def is_busy(self) -> bool:
        return False

    def stop(self) -> None:
        return None

    def close(self) -> None:
        return None

    def save_studio_prefs(self, prefs: dict) -> None:
        with self._lock:
            if "scenario_id" in prefs:
                self._scenario_id = resolve_scenario_id(prefs.get("scenario_id"))
            if "surface_id" in prefs:
                sf = str(prefs.get("surface_id", "dry")).strip()
                if sf in SURFACE_BY_ID:
                    self._surface_id = sf
            if "reward_preset" in prefs:
                rp = str(prefs.get("reward_preset", "balanced")).strip()
                if rp in REWARD_PRESETS:
                    self._reward_preset = rp
                    rec = self.roster.active_record()
                    rec.reward_preset = rp
                    rec.style_tags = derive_driving_tags(
                        avg_speed_kmh=rec.best_speed_kmh,
                        overtakes=rec.best_overtakes,
                        collisions=rec.best_collisions,
                        reward_preset=rp,
                        cleared_count=len(rec.challenge_cleared),
                    )
                    self.roster.save_index()
            self._save_prefs_locked()

    def select_driver(self, driver_id: str) -> bool:
        with self._lock:
            rec = self.roster.select(driver_id)
            if rec is None:
                return False
            self._reward_preset = rec.reward_preset if rec.reward_preset in REWARD_PRESETS else "balanced"
            self._last_notice = f"已切换至车手「{rec.name}」（Gen {rec.generation}）"
            self._save_prefs_locked()
            return True

    def clone_driver(self, name: str | None = None) -> dict | None:
        with self._lock:
            rec = self.roster.clone(self.roster.active_id, name)
            if rec is None:
                self._last_notice = "车手名册已满（最多 12 位），请先删除一位后再建新分支"
                return None
            self._last_notice = f"已创建新分支车手「{rec.name}」"
            return rec.to_summary()

    def rename_driver(self, new_name: str, driver_id: str | None = None) -> bool:
        with self._lock:
            did = driver_id or self.roster.active_id
            rec = self.roster.rename(did, new_name)
            if rec is None:
                return False
            self._last_notice = f"已重命名为「{rec.name}」"
            return True

    def delete_driver(self, driver_id: str) -> bool:
        with self._lock:
            ok = self.roster.delete(driver_id)
            if ok:
                rec = self.roster.active_record()
                self._last_notice = f"已移除车手，当前激活「{rec.name}」"
            return ok

    def best_trial_spec(self, context: tuple | None = None) -> dict | None:
        del context
        with self._lock:
            rec = self.roster.active_record()
            model = self.roster.load_policy(rec.driver_id)
            sc = SCENARIO_BY_ID[resolve_scenario_id(self._scenario_id)]
            sf = SURFACE_BY_ID.get(self._surface_id, SURFACE_BY_ID["dry"])
            rp = rec.reward_preset if rec.reward_preset in REWARD_PRESETS else self._reward_preset
            return {
                "model": model,
                "driver_id": rec.driver_id,
                "driver_name": rec.name,
                "generation": rec.generation,
                "scenario_id": sc.id,
                "surface_id": sf.id,
                "traffic": sc.default_traffic if sc.supports_traffic else 0,
                "reward_preset": rp,
                "reward_config": REWARD_PRESETS.get(rp, RewardConfig()),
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
        """将 3D 群车演化的最优权重与课题通关成绩原子写回车手名册。"""
        del history_points
        sc_id = resolve_scenario_id(scenario_id)
        sf_id = surface_id if surface_id in SURFACE_BY_ID else "dry"
        rp = style_preset if style_preset in REWARD_PRESETS else "balanced"
        with self._lock:
            rec = self.roster.get(driver_id) or self.roster.active_record()
            rec.generation += 1
            rec.hidden_dim = int(hidden_dim)
            rec.scenario_id = sc_id
            rec.surface_id = sf_id
            rec.reward_preset = rp
            rec.total_steps += max(0, int(added_steps))
            if float(best_distance_m) > rec.best_distance_m:
                rec.best_distance_m = round(float(best_distance_m), 1)
                rec.best_speed_kmh = round(float(best_speed_kmh), 1)
                rec.best_collisions = int(best_collisions)
                rec.best_overtakes = int(best_overtakes)
            newly_cleared = False
            if challenge_cleared and challenge_id in CHALLENGE_BY_ID and challenge_id not in rec.challenge_cleared:
                rec.challenge_cleared.append(challenge_id)
                newly_cleared = True
            rec.style_tags = derive_driving_tags(
                avg_speed_kmh=max(rec.best_speed_kmh, float(best_speed_kmh)),
                overtakes=max(rec.best_overtakes, int(best_overtakes)),
                collisions=int(best_collisions),
                reward_preset=rp,
                cleared_count=len(rec.challenge_cleared),
            )
            rec.updated_at = time.time()
            self.roster.save_policy(
                rec.driver_id,
                weights,
                {
                    "driver_id": rec.driver_id,
                    "name": rec.name,
                    "generation": rec.generation,
                    "scenario_id": sc_id,
                    "surface_id": sf_id,
                    "reward_preset": rp,
                    "challenge_id": challenge_id,
                },
            )
            if newly_cleared:
                ch = CHALLENGE_BY_ID[challenge_id]
                msg = f"通关「{ch.title}」！{rec.name} 升至 Gen {rec.generation}（最佳 {best_distance_m:.0f}m）"
            else:
                msg = f"群车演化已保存 · {rec.name} Gen {rec.generation}（最佳 {best_distance_m:.0f}m · 均速 {best_speed_kmh:.0f} km/h）"
            self._last_notice = msg
            return {"ok": True, "newly_cleared": newly_cleared, "generation": rec.generation, "message": msg}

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
        """零切图赛道带教 1 秒微调：以强 L2 锚定吸收玩家示范与赞/踩反馈，不遗忘原有控车。"""
        if len(obs_batch) < 12 or len(obs_batch) != len(act_batch):
            return False, None, "示范帧数还不够，请再多开几秒后按 [Space] 让 AI 吸收"
        obs_arr = np.asarray(obs_batch, dtype=np.float32)
        act_arr = np.asarray(act_batch, dtype=np.float32)
        if obs_arr.ndim != 2 or obs_arr.shape[1] != OBS_DIM or act_arr.ndim != 2 or act_arr.shape[1] != 2:
            return False, None, "示范样本格式异常，已跳过本次吸收"
        w_arr = (
            np.asarray(sample_weights, dtype=np.float32)
            if sample_weights is not None and len(sample_weights) == len(obs_batch)
            else np.ones(len(obs_batch), dtype=np.float32)
        )
        with self._lock:
            rec = self.roster.get(driver_id) or self.roster.active_record()
            pol = self.roster.load_policy(rec.driver_id)
            obs_mean = pol.obs_mean.copy() if pol.obs_mean is not None else np.zeros(OBS_DIM, dtype=np.float32)
            obs_std = pol.obs_std.copy() if pol.obs_std is not None else np.ones(OBS_DIM, dtype=np.float32)
            anchor = {k: getattr(pol, k).copy() for k in WEIGHT_NAMES}
            params = {k: v.copy() for k, v in anchor.items()}
            mse_before = policy_action_mse(params, obs_mean, obs_std, obs_arr, act_arr)
            rng = np.random.default_rng(int(time.time() * 1000) % (2**31 - 1))
            bc_fit(
                params,
                obs_mean,
                obs_std,
                obs_arr,
                act_arr,
                rng,
                sample_weights=w_arr,
                epochs=10,
                batch_size=min(64, len(obs_arr)),
                learning_rate=1.6e-3,
                l2_anchor=0.22,
                anchor_params=anchor,
            )
            mse_after = policy_action_mse(params, obs_mean, obs_std, obs_arr, act_arr)
            if not np.isfinite(mse_after) or mse_after > mse_before * 1.15:
                return False, pol, "本次带教微调未产生有效改进，已保留原车手权重"
            full_w = {**params, "obs_mean": obs_mean, "obs_std": obs_std}
            rec.generation += 1
            rec.total_steps += len(obs_arr)
            rec.scenario_id = resolve_scenario_id(scenario_id)
            rec.surface_id = surface_id if surface_id in SURFACE_BY_ID else "dry"
            rec.updated_at = time.time()
            self.roster.save_policy(
                rec.driver_id,
                full_w,
                {"driver_id": rec.driver_id, "name": rec.name, "generation": rec.generation, "inplace_teach": True},
            )
            new_model = MLPPolicyRuntime(
                W0=params["W0"], b0=params["b0"],
                W1=params["W1"], b1=params["b1"],
                W2=params["W2"], b2=params["b2"],
                obs_mean=obs_mean, obs_std=obs_std,
            )
            msg = f"已吸收 {len(obs_arr)} 帧示范！{rec.name} 升至 Gen {rec.generation}（贴合度 {mse_before:.3f} → {mse_after:.3f}）"
            self._last_notice = msg
            return True, new_model, msg

    def record_gp_standings(self, standings: list[dict]) -> None:
        """将同世界 AI 锦标赛名次写入名册战绩。"""
        if not standings:
            return
        with self._lock:
            changed = False
            for row in standings:
                did = str(row.get("driver_id") or "").strip()
                if not did:
                    continue
                rec = self.roster.get(did)
                if rec is None:
                    continue
                rank = int(row.get("rank", 99))
                rec.gp_races += 1
                if rank == 1:
                    rec.gp_wins += 1
                if rank <= 3:
                    rec.gp_podiums += 1
                rec.style_tags = derive_driving_tags(
                    avg_speed_kmh=rec.best_speed_kmh,
                    overtakes=rec.best_overtakes,
                    collisions=rec.best_collisions,
                    reward_preset=rec.reward_preset,
                    cleared_count=len(rec.challenge_cleared),
                )
                rec.updated_at = time.time()
                changed = True
            if changed:
                self.roster.save_index()

    def view(self) -> dict:
        with self._lock:
            rec = self.roster.active_record()
            sc = SCENARIO_BY_ID[resolve_scenario_id(self._scenario_id)]
            sf = SURFACE_BY_ID.get(self._surface_id, SURFACE_BY_ID["dry"])
            rp = rec.reward_preset if rec.reward_preset in REWARD_PRESETS else self._reward_preset
            challenges = challenge_catalog_payload(rec.challenge_cleared)
            return {
                "status": "idle",
                "driver_id": rec.driver_id,
                "driver_name": rec.name,
                "generation": rec.generation,
                "hidden_dim": rec.hidden_dim,
                "rank_title": rec.rank_title,
                "license_tier": rec.rank_title,
                "scenario_id": sc.id,
                "scenario_name": sc.short_name,
                "surface_id": sf.id,
                "surface_name": sf.name,
                "reward_preset": rp,
                "total_env_steps": rec.total_steps,
                "best_m": rec.best_distance_m if rec.best_distance_m > 0.0 else None,
                "best_speed_kmh": rec.best_speed_kmh if rec.best_speed_kmh > 0.0 else None,
                "best_collisions": rec.best_collisions,
                "best_overtakes": rec.best_overtakes,
                "style_tags": list(rec.style_tags),
                "gp_races": rec.gp_races,
                "gp_wins": rec.gp_wins,
                "gp_podiums": rec.gp_podiums,
                "challenges": challenges,
                "challenge_cleared_count": sum(1 for c in challenges if c["cleared"]),
                "challenge_total_count": len(challenges),
                "roster": self.roster.list_summaries(),
                "scenarios": scenario_catalog_payload(),
                "notice": self._last_notice,
            }
