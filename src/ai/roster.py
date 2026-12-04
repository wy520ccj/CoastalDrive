"""AI 车手名册持久化、人工示范/DAgger 纠错样本库与盲测执照考评。"""

from __future__ import annotations

import json
import math
import os
import shutil
import tempfile
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from pathlib import Path

import numpy as np

from ai.highway_env import CoastalHighwayEnv
from ai.observation import OBS_DIM
from ai.policy_runtime import MLPPolicyRuntime, save_mlp_weights
from ai.scenarios import (
    LICENSE_EXAM_SUITE,
    SCENARIO_BY_ID,
    SURFACE_BY_ID,
    LicenseExamItem,
    RewardConfig,
)

MAX_ROSTER_DRIVERS = 12
MAX_DEMO_SAMPLES = 24000


def _atomic_write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.stem}-", suffix=".json")
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
        tmp_path.replace(path)
    finally:
        tmp_path.unlink(missing_ok=True)


def _license_tier_for_score(score: float) -> str:
    if score >= 88.0:
        return "传奇"
    if score >= 74.0:
        return "金牌"
    if score >= 58.0:
        return "银牌"
    if score >= 40.0:
        return "铜牌"
    return "见习"


@dataclass
class DriverRecord:
    driver_id: str
    name: str
    generation: int = 1
    parent_id: str = ""
    algo: str = "ppo"
    hidden_dim: int = 64
    scenario_id: str = "expressway-amber"
    surface_id: str = "dry"
    reward_preset: str = "balanced"
    total_steps: int = 0
    best_distance_m: float = 0.0
    best_speed_kmh: float = 0.0
    best_collisions: int = 0
    best_overtakes: int = 0
    license_tier: str = "未考"
    license_score: float = 0.0
    radar: dict[str, int] = field(
        default_factory=lambda: {"speed": 0, "safety": 0, "smooth": 0, "overtake": 0, "wet_adapt": 0}
    )
    updated_at: float = field(default_factory=time.time)

    def to_summary(self) -> dict:
        return asdict(self)


class DriverRoster:
    """持久化管理多名可切换、可克隆分支、可导入导出的 AI 车手。"""

    def __init__(self, root: Path, default_weights: Path) -> None:
        self.root = Path(root) / "roster"
        self.default_weights = Path(default_weights)
        self.index_path = self.root / "roster.json"
        self._records: dict[str, DriverRecord] = {}
        self._active_id: str = ""
        self._load()

    def _weights_path(self, driver_id: str) -> Path:
        return self.root / f"{driver_id}.npz"

    def _load(self) -> None:
        self._records.clear()
        if self.index_path.is_file():
            try:
                raw = json.loads(self.index_path.read_text(encoding="utf-8"))
                for item in raw.get("drivers", []):
                    did = str(item.get("driver_id", "")).strip()
                    if not did or not self._weights_path(did).is_file():
                        continue
                    self._records[did] = DriverRecord(
                        driver_id=did,
                        name=str(item.get("name", did)),
                        generation=max(1, int(item.get("generation", 1))),
                        parent_id=str(item.get("parent_id", "")),
                        algo=str(item.get("algo", "ppo")),
                        hidden_dim=int(item.get("hidden_dim", 64)),
                        scenario_id=str(item.get("scenario_id", "expressway-amber")),
                        surface_id=str(item.get("surface_id", "dry")),
                        reward_preset=str(item.get("reward_preset", "balanced")),
                        total_steps=max(0, int(item.get("total_steps", 0))),
                        best_distance_m=float(item.get("best_distance_m", 0.0)),
                        best_speed_kmh=float(item.get("best_speed_kmh", 0.0)),
                        best_collisions=int(item.get("best_collisions", 0)),
                        best_overtakes=int(item.get("best_overtakes", 0)),
                        license_tier=str(item.get("license_tier", "未考")),
                        license_score=float(item.get("license_score", 0.0)),
                        radar=dict(item.get("radar") or {"speed": 0, "safety": 0, "smooth": 0, "overtake": 0, "wet_adapt": 0}),
                        updated_at=float(item.get("updated_at", time.time())),
                    )
                self._active_id = str(raw.get("active_id", ""))
            except (OSError, ValueError, TypeError):
                self._records.clear()
        if not self._records:
            self._ensure_starter()
        if self._active_id not in self._records:
            self._active_id = next(iter(self._records))

    def _ensure_starter(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        did = "coastal-alpha"
        dst = self._weights_path(did)
        hidden = 64
        if self.default_weights.is_file():
            shutil.copy2(self.default_weights, dst)
            try:
                pol = MLPPolicyRuntime.from_npz(dst)
                hidden = int(pol.W0.shape[1])
            except (OSError, ValueError):
                hidden = 64
        else:
            from ai.ppo_training import init_scratch_policy

            params, mean, std = init_scratch_policy(64, np.random.default_rng(42))
            save_mlp_weights(dst, {**params, "obs_mean": mean, "obs_std": std}, {"origin": "starter"})
        self._records[did] = DriverRecord(
            driver_id=did,
            name="海岸一号",
            generation=1,
            hidden_dim=hidden,
        )
        self._active_id = did
        self._save_index()

    def _save_index(self) -> None:
        ordered = sorted(self._records.values(), key=lambda r: r.updated_at, reverse=True)
        _atomic_write_json(
            self.index_path,
            {
                "active_id": self._active_id,
                "drivers": [r.to_summary() for r in ordered],
            },
        )

    @property
    def active_id(self) -> str:
        if self._active_id not in self._records:
            self._ensure_starter()
        return self._active_id

    def active_record(self) -> DriverRecord:
        return self._records[self.active_id]

    def get(self, driver_id: str) -> DriverRecord | None:
        return self._records.get(driver_id)

    def select(self, driver_id: str) -> DriverRecord | None:
        if driver_id not in self._records:
            return None
        self._active_id = driver_id
        self._save_index()
        return self._records[driver_id]

    def list_summaries(self) -> list[dict]:
        ordered = sorted(self._records.values(), key=lambda r: (r.driver_id != self._active_id, -r.updated_at))
        return [r.to_summary() for r in ordered]

    def load_policy(self, driver_id: str | None = None) -> MLPPolicyRuntime:
        did = driver_id or self.active_id
        path = self._weights_path(did)
        if path.is_file():
            return MLPPolicyRuntime.from_npz(path)
        return MLPPolicyRuntime.from_npz(self.default_weights)

    def save_checkpoint(
        self,
        *,
        driver_id: str | None,
        name: str | None,
        weights: dict[str, np.ndarray],
        metadata: dict,
        algo: str,
        hidden_dim: int,
        scenario_id: str,
        surface_id: str,
        reward_preset: str,
        added_steps: int,
        best_distance_m: float,
        best_speed_kmh: float,
        best_collisions: int,
        best_overtakes: int,
        increment_gen: bool = True,
    ) -> DriverRecord:
        self.root.mkdir(parents=True, exist_ok=True)
        if driver_id and driver_id in self._records:
            rec = self._records[driver_id]
            if increment_gen:
                rec.generation += 1
        else:
            if len(self._records) >= MAX_ROSTER_DRIVERS:
                oldest = min(
                    (r for r in self._records.values() if r.driver_id != self._active_id),
                    key=lambda r: r.updated_at,
                    default=None,
                )
                if oldest is not None:
                    self.delete(oldest.driver_id)
            did = f"drv-{uuid.uuid4().hex[:8]}"
            label = (name or "").strip() or f"车手 {len(self._records) + 1:02d}"
            rec = DriverRecord(driver_id=did, name=label, generation=1)
            self._records[did] = rec
        rec.algo = algo
        rec.hidden_dim = int(hidden_dim)
        rec.scenario_id = scenario_id
        rec.surface_id = surface_id
        rec.reward_preset = reward_preset
        rec.total_steps += max(0, int(added_steps))
        rec.best_distance_m = round(float(best_distance_m), 1)
        rec.best_speed_kmh = round(float(best_speed_kmh), 1)
        rec.best_collisions = int(best_collisions)
        rec.best_overtakes = int(best_overtakes)
        rec.updated_at = time.time()
        save_mlp_weights(self._weights_path(rec.driver_id), weights, metadata)
        self._active_id = rec.driver_id
        self._save_index()
        return rec

    def update_license(self, driver_id: str, report: dict) -> DriverRecord | None:
        rec = self._records.get(driver_id)
        if rec is None:
            return None
        rec.license_score = round(float(report["overall_score"]), 1)
        rec.license_tier = str(report["tier"])
        rec.radar = dict(report["radar"])
        rec.updated_at = time.time()
        self._save_index()
        return rec

    def clone(self, driver_id: str | None = None, new_name: str | None = None) -> DriverRecord | None:
        src_id = driver_id or self.active_id
        src = self._records.get(src_id)
        if src is None or len(self._records) >= MAX_ROSTER_DRIVERS:
            return None
        did = f"drv-{uuid.uuid4().hex[:8]}"
        shutil.copy2(self._weights_path(src_id), self._weights_path(did))
        label = (new_name or "").strip() or f"{src.name}·分支"
        rec = DriverRecord(
            driver_id=did,
            name=label,
            generation=src.generation,
            parent_id=src_id,
            algo=src.algo,
            hidden_dim=src.hidden_dim,
            scenario_id=src.scenario_id,
            surface_id=src.surface_id,
            reward_preset=src.reward_preset,
            total_steps=src.total_steps,
            best_distance_m=src.best_distance_m,
            best_speed_kmh=src.best_speed_kmh,
            best_collisions=src.best_collisions,
            best_overtakes=src.best_overtakes,
            license_tier=src.license_tier,
            license_score=src.license_score,
            radar=dict(src.radar),
        )
        self._records[did] = rec
        self._active_id = did
        self._save_index()
        return rec

    def delete(self, driver_id: str) -> bool:
        if driver_id not in self._records or len(self._records) <= 1:
            return False
        self._records.pop(driver_id, None)
        self._weights_path(driver_id).unlink(missing_ok=True)
        if self._active_id == driver_id:
            self._active_id = next(iter(self._records))
        self._save_index()
        return True

    def export_driver(self, driver_id: str, export_dir: Path) -> Path | None:
        rec = self._records.get(driver_id)
        src = self._weights_path(driver_id)
        if rec is None or not src.is_file():
            return None
        export_dir.mkdir(parents=True, exist_ok=True)
        out_path = export_dir / f"{rec.driver_id}-gen{rec.generation}.npz"
        shutil.copy2(src, out_path)
        return out_path


class DemoBufferStore:
    """持久化管理人工示范（BC）与试跑人工救车纠错（DAgger）样本。"""

    def __init__(self, root: Path) -> None:
        self.path = Path(root) / "demos" / "samples.npz"

    def _load_arrays(self) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
        if not self.path.is_file():
            return (
                np.zeros((0, OBS_DIM), dtype=np.float32),
                np.zeros((0, 2), dtype=np.float32),
                np.zeros((0,), dtype=np.float32),
                np.zeros((0,), dtype=np.uint8),
            )
        try:
            with np.load(self.path, allow_pickle=False) as data:
                obs = np.asarray(data["obs"], dtype=np.float32)
                act = np.asarray(data["act"], dtype=np.float32)
                weights = np.asarray(data["weights"], dtype=np.float32)
                is_dagger = np.asarray(data["is_dagger"], dtype=np.uint8)
                if obs.ndim == 2 and obs.shape[1] == OBS_DIM and len(obs) == len(act) == len(weights) == len(is_dagger):
                    return obs, act, weights, is_dagger
        except (OSError, ValueError, KeyError):
            pass
        return (
            np.zeros((0, OBS_DIM), dtype=np.float32),
            np.zeros((0, 2), dtype=np.float32),
            np.zeros((0,), dtype=np.float32),
            np.zeros((0,), dtype=np.uint8),
        )

    def _save_arrays(self, obs: np.ndarray, act: np.ndarray, weights: np.ndarray, is_dagger: np.ndarray) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if len(obs) > MAX_DEMO_SAMPLES:
            obs = obs[-MAX_DEMO_SAMPLES:]
            act = act[-MAX_DEMO_SAMPLES:]
            weights = weights[-MAX_DEMO_SAMPLES:]
            is_dagger = is_dagger[-MAX_DEMO_SAMPLES:]
        fd, tmp_name = tempfile.mkstemp(dir=self.path.parent, prefix=".demos-", suffix=".npz")
        tmp_path = Path(tmp_name)
        try:
            with os.fdopen(fd, "wb") as handle:
                np.savez_compressed(handle, obs=obs, act=act, weights=weights, is_dagger=is_dagger)
            tmp_path.replace(self.path)
        finally:
            tmp_path.unlink(missing_ok=True)

    def append(self, obs_rows: list[np.ndarray] | np.ndarray, act_rows: list[np.ndarray] | np.ndarray, *, is_dagger: bool = False) -> int:
        if len(obs_rows) == 0:
            return 0
        new_obs = np.asarray(obs_rows, dtype=np.float32).reshape(-1, OBS_DIM)
        new_act = np.clip(np.asarray(act_rows, dtype=np.float32).reshape(-1, 2), -1.0, 1.0)
        finite = np.all(np.isfinite(new_obs), axis=1) & np.all(np.isfinite(new_act), axis=1)
        new_obs = new_obs[finite]
        new_act = new_act[finite]
        if len(new_obs) == 0:
            return 0
        w_val = 2.5 if is_dagger else 1.0
        new_w = np.full(len(new_obs), w_val, dtype=np.float32)
        new_dag = np.full(len(new_obs), 1 if is_dagger else 0, dtype=np.uint8)
        old_obs, old_act, old_w, old_dag = self._load_arrays()
        self._save_arrays(
            np.concatenate([old_obs, new_obs], axis=0),
            np.concatenate([old_act, new_act], axis=0),
            np.concatenate([old_w, new_w], axis=0),
            np.concatenate([old_dag, new_dag], axis=0),
        )
        return len(new_obs)

    def counts(self) -> tuple[int, int]:
        obs, _act, _w, is_dagger = self._load_arrays()
        total = len(obs)
        dagger = int(np.sum(is_dagger > 0)) if total else 0
        return total - dagger, dagger

    def load(self, *, dagger_only: bool = False) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        obs, act, weights, is_dagger = self._load_arrays()
        if dagger_only:
            mask = is_dagger > 0
            return obs[mask], act[mask], weights[mask]
        return obs, act, weights

    def clear(self) -> None:
        self.path.unlink(missing_ok=True)


def _eval_license_item(
    item: LicenseExamItem,
    policy: MLPPolicyRuntime,
    vehicle_config,
    input_config,
    controller_profile,
) -> dict:
    sc = SCENARIO_BY_ID[item.scenario_id]
    surf = SURFACE_BY_ID[item.surface_id]
    env = CoastalHighwayEnv(
        mode="highway" if item.traffic > 0 else "track",
        track=sc.track,
        road_shape=sc.road_shape,
        traffic_count=item.traffic,
        asphalt_mu=surf.asphalt_mu,
        wind=surf.wind,
        traffic_scenario=sc.traffic_scenario,
        traffic_intensity=sc.traffic_intensity,
        target_distance_m=max(item.target_distance_m, sc.target_distance_m),
        max_steps=item.steps,
        vehicle_config=vehicle_config,
        input_config=input_config,
        controller_profile=controller_profile,
        reward_config=RewardConfig(),
    )
    total_dist = 0.0
    total_col = 0
    total_inc = 0
    total_ot = 0
    total_solver = 0
    speeds: list[float] = []
    steer_sq: list[float] = []
    try:
        for seed in item.seeds:
            obs, _ = env.reset(seed=seed)
            prev_s = 0.0
            for _ in range(item.steps):
                act, _ = policy.predict(obs)
                steer_sq.append((float(act[0]) - prev_s) ** 2)
                prev_s = float(act[0])
                obs, _, term, trunc, info = env.step(act)
                speeds.append(float(info["speed_kmh"]))
                if term or trunc:
                    break
            total_dist += max(0.0, float(info["progress_m"]))
            total_col += int(info["collisions"])
            total_inc += int(info["termination_reason"] in ("offroad", "stalled"))
            total_ot += int(info["overtakes"])
            diag = info["solver_diagnostics"]
            total_solver += int(diag["fail_count"] + diag["emergency_damped_count"])
    finally:
        env.close()

    n = max(1, len(item.seeds))
    avg_dist = total_dist / n
    avg_speed = float(np.mean(speeds)) if speeds else 0.0
    jitter = math.sqrt(float(np.mean(steer_sq))) if steer_sq else 0.0
    dist_ratio = min(1.0, avg_dist / max(100.0, item.target_distance_m))
    safety_pen = total_col * 28.0 + total_inc * 18.0 + total_solver * 15.0
    smooth_bonus = max(0.0, 12.0 * (1.0 - min(1.0, jitter / 0.25)))
    ot_bonus = min(10.0, (total_ot / n) * 2.5) if item.traffic > 0 else 8.0 * dist_ratio
    score = max(0.0, min(100.0, dist_ratio * 80.0 + smooth_bonus + ot_bonus - safety_pen))
    return {
        "id": item.id,
        "label": item.label,
        "score": round(score, 1),
        "distance_m": round(avg_dist, 1),
        "speed_kmh": round(avg_speed, 1),
        "collisions": total_col,
        "overtakes": total_ot,
        "jitter_rms": round(jitter, 4),
        "solver_issues": total_solver,
        "passed": total_col == 0 and total_inc == 0 and score >= 58.0,
    }


def run_license_exam(
    policy: MLPPolicyRuntime,
    vehicle_config,
    input_config,
    controller_profile=None,
    *,
    workers: int = 4,
) -> dict:
    """运行 5 项未见种子 AI 驾照盲测，输出综合评级与五维能力雷达分。"""
    w = max(1, min(len(LICENSE_EXAM_SUITE), int(workers)))
    with ThreadPoolExecutor(max_workers=w) as pool:
        futures = [
            pool.submit(_eval_license_item, item, policy, vehicle_config, input_config, controller_profile)
            for item in LICENSE_EXAM_SUITE
        ]
        items = [f.result() for f in futures]

    by_id = {x["id"]: x for x in items}
    overall = float(np.mean([x["score"] for x in items])) if items else 0.0
    avg_spd = float(np.mean([x["speed_kmh"] for x in items])) if items else 0.0
    total_col = sum(x["collisions"] for x in items)
    total_ot = sum(x["overtakes"] for x in items)
    avg_jit = float(np.mean([x["jitter_rms"] for x in items])) if items else 0.2
    wet_score = by_id.get("highway_wet", {}).get("score", overall)
    adv_score = by_id.get("adversarial", {}).get("score", overall)

    radar = {
        "speed": round(max(0.0, min(100.0, (avg_spd / 105.0) * 100.0))),
        "safety": round(max(0.0, min(100.0, 100.0 - total_col * 18.0 - (100.0 - adv_score) * 0.35))),
        "smooth": round(max(0.0, min(100.0, (1.0 - min(1.0, avg_jit / 0.25)) * 100.0))),
        "overtake": round(max(0.0, min(100.0, total_ot * 12.0 + 20.0))),
        "wet_adapt": round(max(0.0, min(100.0, wet_score))),
    }
    return {
        "overall_score": round(overall, 1),
        "tier": _license_tier_for_score(overall),
        "passed_count": sum(1 for x in items if x["passed"]),
        "total_count": len(items),
        "total_collisions": total_col,
        "solver_issues": sum(x["solver_issues"] for x in items),
        "radar": radar,
        "items": items,
    }
