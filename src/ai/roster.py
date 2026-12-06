"""AI 车手名册持久化、人工示范/DAgger 纠错样本库与盲测执照考评。"""

from __future__ import annotations

import contextlib
import json
import logging
import math
import os
import shutil
import tempfile
import time
import unicodedata
import uuid
import zipfile
import zlib
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field, replace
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
EMPTY_RADAR = dict.fromkeys(("speed", "safety", "smooth", "overtake", "wet_adapt"), 0)
LOG = logging.getLogger(__name__)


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


def _sanitize_driver_name(name, fallback: str) -> str:
    label = "".join(
        char for char in str(name or "")
        if char != "|" and unicodedata.category(char) not in ("Cc", "Cf", "Cs", "Zl", "Zp")
    ).strip()
    return (label or fallback)[:32].encode("utf-8")[:64].decode("utf-8", errors="ignore")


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


def _grade_license_exam(
    overall: float,
    passed_count: int,
    total_count: int,
    total_collisions: int,
    solver_issues: int,
) -> tuple[str, str]:
    """综合均分与硬性安全/过科门槛评定驾照等级，杜绝带碰撞或挂科获颁高等级执照。"""
    raw_tier = _license_tier_for_score(overall)
    if (
        overall >= 88.0
        and passed_count >= total_count
        and total_collisions == 0
        and solver_issues == 0
    ):
        return "传奇", ""
    if (
        overall >= 74.0
        and passed_count >= max(1, total_count - 1)
        and total_collisions == 0
        and solver_issues == 0
    ):
        tier = "金牌"
    elif overall >= 58.0 and passed_count >= min(3, total_count) and total_collisions <= 1 and solver_issues == 0:
        tier = "银牌"
    elif overall >= 40.0 and passed_count >= 1:
        tier = "铜牌"
    else:
        tier = "见习"
    if tier == raw_tier:
        return tier, ""
    reasons: list[str] = []
    if total_collisions > 0:
        reasons.append(f"存在 {total_collisions} 次碰撞")
    if solver_issues > 0:
        reasons.append(f"求解器异常 {solver_issues} 次")
    if passed_count < total_count:
        reasons.append(f"通过 {passed_count}/{total_count} 科")
    return tier, f"均分达{raw_tier}，因{'、'.join(reasons)}暂定{tier}"


def derive_driving_tags(
    *,
    avg_speed_kmh: float = 0.0,
    overtakes: int = 0,
    collisions: int = 0,
    smooth_score: float = 0.0,
    wet_adapt: float = 0.0,
    reward_preset: str = "balanced",
) -> list[str]:
    """根据实跑遥测与训练风格提炼 2~3 个鲜明驾驶指纹标签。"""
    tags: list[str] = []
    if avg_speed_kmh >= 112.0 or reward_preset == "racer":
        tags.append("极速冲刺")
    elif avg_speed_kmh >= 96.0:
        tags.append("快节奏控车")
    elif avg_speed_kmh > 10.0 and reward_preset == "cautious":
        tags.append("稳健守法")
    if overtakes >= 3 or reward_preset == "weaver":
        tags.append("见缝就钻")
    elif collisions == 0 and avg_speed_kmh >= 60.0:
        tags.append("零碰老司机")
    if wet_adapt >= 70.0:
        tags.append("雨战冷静")
    elif smooth_score >= 72.0:
        tags.append("贴线教科书")
    if not tags:
        tags.append("潜力新秀")
    return tags[:3]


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
    radar: dict[str, int] = field(default_factory=EMPTY_RADAR.copy)
    challenge_cleared: list[str] = field(default_factory=list)
    style_tags: list[str] = field(default_factory=list)
    gp_races: int = 0
    gp_wins: int = 0
    gp_podiums: int = 0
    updated_at: float = field(default_factory=time.time)

    weights_file: str = ""

    def to_summary(self) -> dict:
        summary = asdict(self)
        del summary["weights_file"]
        return summary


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
        rec = self._records.get(driver_id)
        return self.root / (rec.weights_file if rec and rec.weights_file else f"{driver_id}.npz")

    def _load(self) -> None:
        if self.index_path.is_file():
            try:
                raw = json.loads(self.index_path.read_text(encoding="utf-8"))
                if not isinstance(raw, dict) or not isinstance(raw.get("drivers"), list):
                    raise TypeError("车手名册格式无效")
            except (TypeError, ValueError):
                backup = self.index_path.with_suffix(".json.corrupt")
                if not backup.exists():
                    self.index_path.replace(backup)
            else:
                for item in raw["drivers"]:
                    if not isinstance(item, dict):
                        continue
                    try:
                        did = item.get("driver_id", "")
                        if not isinstance(did, str) or not did or not all(
                            c.isascii() and (c.isalnum() or c in "-_") for c in did
                        ):
                            continue
                        weights_file = item.get("weights_file") or ""
                        if weights_file and (
                            not isinstance(weights_file, str)
                            or not weights_file.startswith(f"{did}-")
                            or not weights_file.endswith(".npz")
                            or Path(weights_file).name != weights_file
                        ):
                            continue
                        if not (self.root / (weights_file or f"{did}.npz")).is_file():
                            continue
                        record = DriverRecord(
                            driver_id=did,
                            name=_sanitize_driver_name(item.get("name"), did),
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
                            radar=dict(item.get("radar") or EMPTY_RADAR),
                            challenge_cleared=[str(x) for x in (item.get("challenge_cleared") or []) if isinstance(x, str)],
                            style_tags=[str(x) for x in (item.get("style_tags") or []) if isinstance(x, str)][:3],
                            gp_races=max(0, int(item.get("gp_races", 0))),
                            gp_wins=max(0, int(item.get("gp_wins", 0))),
                            gp_podiums=max(0, int(item.get("gp_podiums", 0))),
                            updated_at=float(item.get("updated_at", time.time())),
                            weights_file=weights_file,
                        )
                        if all(math.isfinite(v) for v in (
                            record.best_distance_m, record.best_speed_kmh, record.license_score, record.updated_at,
                        )):
                            self._records[did] = record
                    except (TypeError, ValueError, AttributeError, OverflowError):
                        continue
                self._active_id = str(raw.get("active_id", ""))
        if not self._records:
            self._ensure_starter()
        else:
            # 为历史旧档中的同名车手按时间先后自动编号，避免名册条目混淆。
            seen_names: set[str] = set()
            renamed = False
            for rec in sorted(self._records.values(), key=lambda r: (r.updated_at, r.driver_id)):
                if rec.name in seen_names:
                    base = rec.name
                    number = 2
                    label = base
                    while label in seen_names:
                        suffix = f" #{number}"
                        prefix = base[:32 - len(suffix)].encode("utf-8")[:64 - len(suffix)].decode(
                            "utf-8", errors="ignore"
                        )
                        label = prefix.rstrip() + suffix
                        number += 1
                    rec.name = label
                    renamed = True
                seen_names.add(rec.name)
            if renamed:
                try:
                    self._save_index()
                except OSError:
                    LOG.warning("迁移旧名册重名消歧结果写盘失败，已保留内存状态等待下次持久化", exc_info=True)
        if self._active_id not in self._records:
            self._active_id = next(iter(self._records))

    def _ensure_starter(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        did = "coastal-alpha"
        dst = self._weights_path(did)
        try:
            policy = MLPPolicyRuntime.from_npz(dst)
        except (OSError, ValueError):
            try:
                policy = MLPPolicyRuntime.from_npz(self.default_weights)
            except (OSError, ValueError):
                from ai.ppo_training import init_scratch_policy

                params, mean, std = init_scratch_policy(64, np.random.default_rng(42))
                save_mlp_weights(dst, {**params, "obs_mean": mean, "obs_std": std}, {"origin": "starter"})
                policy = MLPPolicyRuntime.from_npz(dst)
            else:
                shutil.copy2(self.default_weights, dst)
        self._records[did] = DriverRecord(did, "海岸一号", hidden_dim=int(policy.W0.shape[1]))
        self._active_id = did
        self._save_index()

    def _write_index(self, records: dict[str, DriverRecord], active_id: str) -> None:
        ordered = sorted(records.values(), key=lambda r: r.updated_at, reverse=True)
        _atomic_write_json(self.index_path, {"active_id": active_id, "drivers": [asdict(r) for r in ordered]})

    def _save_index(self) -> None:
        self._write_index(self._records, self._active_id)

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
        self._write_index(self._records, driver_id)
        self._active_id = driver_id
        return self._records[driver_id]

    def list_summaries(self) -> list[dict]:
        ordered = sorted(self._records.values(), key=lambda r: (r.driver_id != self._active_id, -r.updated_at))
        return [r.to_summary() for r in ordered]

    def load_policy(self, driver_id: str | None = None) -> MLPPolicyRuntime:
        did = driver_id or self.active_id
        path = self._weights_path(did)
        if not path.is_file():
            raise FileNotFoundError(f"车手 {did} 权重文件缺失：{path.name}")
        return MLPPolicyRuntime.from_npz(path)

    def rename(self, driver_id: str, new_name: str) -> DriverRecord | None:
        rec = self._records.get(driver_id)
        if rec is None:
            return None
        cleaned = _sanitize_driver_name(new_name, rec.name)
        if cleaned == rec.name:
            return rec
        other_names = {r.name for k, r in self._records.items() if k != driver_id}
        label = cleaned
        number = 2
        while label in other_names:
            suffix = f" #{number}"
            prefix = cleaned[:32 - len(suffix)].encode("utf-8")[:64 - len(suffix)].decode("utf-8", errors="ignore")
            label = prefix.rstrip() + suffix
            number += 1
        updated = replace(rec, name=label, updated_at=time.time())
        records = {**self._records, driver_id: updated}
        self._write_index(records, self._active_id)
        self._records = records
        return updated

    def unique_name(self, name: str | None, fallback: str) -> str:
        base = _sanitize_driver_name(name, fallback)
        existing = {record.name for record in self._records.values()}
        label = base
        number = 2
        while label in existing:
            suffix = f" #{number}"
            prefix = base[:32 - len(suffix)].encode("utf-8")[:64 - len(suffix)].decode("utf-8", errors="ignore")
            label = prefix.rstrip() + suffix
            number += 1
        return label

    def add_training_steps(self, driver_id: str, added_steps: int) -> None:
        rec = self._records.get(driver_id)
        if rec is None or added_steps <= 0:
            return
        records = {**self._records, driver_id: replace(rec, total_steps=rec.total_steps + int(added_steps))}
        self._write_index(records, self._active_id)
        self._records = records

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
        previous = self._records.get(driver_id) if driver_id else None
        records = self._records.copy()
        retired_path = None
        if previous is not None:
            retired_path = self._weights_path(previous.driver_id)
            # 索引提交前保留旧权重，重启时按索引读取已提交的版本。
            rec = replace(
                previous,
                name=_sanitize_driver_name(name or previous.name, previous.driver_id),
                generation=previous.generation + int(increment_gen),
                license_tier="未考",
                license_score=0.0,
                radar=EMPTY_RADAR.copy(),
                weights_file=f"{previous.driver_id}-{uuid.uuid4().hex}.npz",
            )
        else:
            if len(records) >= MAX_ROSTER_DRIVERS:
                oldest = min(
                    (r for r in records.values() if r.driver_id != self._active_id),
                    key=lambda r: r.updated_at,
                )
                retired_path = self._weights_path(oldest.driver_id)
                del records[oldest.driver_id]
            did = f"drv-{uuid.uuid4().hex[:8]}"
            rec = DriverRecord(did, self.unique_name(name, f"车手 {len(records) + 1:02d}"))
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
        rec.style_tags = derive_driving_tags(
            avg_speed_kmh=float(best_speed_kmh),
            overtakes=int(best_overtakes),
            collisions=int(best_collisions),
            smooth_score=float(rec.radar.get("smooth", 0)),
            wet_adapt=float(rec.radar.get("wet_adapt", 0)),
            reward_preset=reward_preset,
        )
        rec.updated_at = time.time()
        weights_path = self.root / (rec.weights_file or f"{rec.driver_id}.npz")
        records[rec.driver_id] = rec
        committed = False
        try:
            save_mlp_weights(weights_path, weights, metadata)
            self._write_index(records, rec.driver_id)
            committed = True
        finally:
            if not committed:
                with contextlib.suppress(OSError):
                    weights_path.unlink(missing_ok=True)
        self._records = records
        self._active_id = rec.driver_id
        if retired_path is not None:
            with contextlib.suppress(OSError):
                retired_path.unlink(missing_ok=True)
        return rec

    def update_license(self, driver_id: str, report: dict) -> DriverRecord | None:
        rec = self._records.get(driver_id)
        if rec is None:
            return None
        rec.license_score = round(float(report["overall_score"]), 1)
        rec.license_tier = str(report["tier"])
        rec.radar = dict(report["radar"])
        rec.style_tags = derive_driving_tags(
            avg_speed_kmh=rec.best_speed_kmh,
            overtakes=rec.best_overtakes,
            collisions=rec.best_collisions,
            smooth_score=float(rec.radar.get("smooth", 0)),
            wet_adapt=float(rec.radar.get("wet_adapt", 0)),
            reward_preset=rec.reward_preset,
        )
        rec.updated_at = time.time()
        self._save_index()
        return rec

    def record_challenge_clear(self, driver_id: str, challenge_id: str) -> DriverRecord | None:
        rec = self._records.get(driver_id)
        if rec is None or not challenge_id:
            return None
        if challenge_id not in rec.challenge_cleared:
            rec.challenge_cleared = [*rec.challenge_cleared, str(challenge_id)]
            rec.updated_at = time.time()
            self._save_index()
        return rec

    def record_gp_result(self, driver_id: str, rank: int) -> DriverRecord | None:
        rec = self._records.get(driver_id)
        if rec is None:
            return None
        rec.gp_races += 1
        if int(rank) == 1:
            rec.gp_wins += 1
        if int(rank) <= 3:
            rec.gp_podiums += 1
        rec.updated_at = time.time()
        self._save_index()
        return rec

    def update_style_tags(self, driver_id: str, tags: list[str]) -> DriverRecord | None:
        rec = self._records.get(driver_id)
        if rec is None:
            return None
        cleaned = [str(t).strip() for t in tags if str(t).strip()][:3]
        if cleaned:
            rec.style_tags = cleaned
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
        label = self.unique_name(new_name, f"{src.name}·分支")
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
            challenge_cleared=list(src.challenge_cleared),
            style_tags=list(src.style_tags),
        )
        records = {**self._records, did: rec}
        try:
            self._write_index(records, did)
        except OSError:
            self._weights_path(did).unlink(missing_ok=True)
            raise
        self._records = records
        self._active_id = did
        return rec

    def delete(self, driver_id: str) -> bool:
        if driver_id not in self._records or len(self._records) <= 1:
            return False
        old_weights = self._weights_path(driver_id)
        records = self._records.copy()
        del records[driver_id]
        active_id = self._active_id if self._active_id in records else next(iter(records))
        self._write_index(records, active_id)
        self._records, self._active_id = records, active_id
        with contextlib.suppress(OSError):
            old_weights.unlink(missing_ok=True)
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

    def _load_arrays(
        self,
    ) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
        if self.path.is_file():
            try:
                with np.load(self.path, allow_pickle=False) as data:
                    obs = np.asarray(data["obs"], dtype=np.float32)
                    act = np.asarray(data["act"], dtype=np.float32)
                    weights = np.asarray(data["weights"], dtype=np.float32)
                    is_dagger = np.asarray(data["is_dagger"], dtype=np.uint8)
                    n = len(obs)
                    if (obs.ndim == 2 and obs.shape[1] == OBS_DIM and act.shape == (n, 2)
                            and weights.shape == is_dagger.shape == (n,)):
                        scenes = np.asarray(data["scenario_ids"], dtype=str) if "scenario_ids" in data else None
                        times = np.asarray(data["timestamps"], dtype=np.float64) if "timestamps" in data else None
                        surfaces = np.asarray(data["surface_ids"], dtype=str) if "surface_ids" in data else None
                        drivers = np.asarray(data["driver_ids"], dtype=str) if "driver_ids" in data else None
                        if scenes is None or scenes.shape != (n,):
                            scenes = np.full(n, "")
                        if times is None or times.shape != (n,):
                            times = np.zeros(n, dtype=np.float64)
                        if surfaces is None or surfaces.shape != (n,):
                            surfaces = np.full(n, "")
                        if drivers is None or drivers.shape != (n,):
                            drivers = np.full(n, "")
                        return obs, act, weights, is_dagger, scenes, times, surfaces, drivers
            except (OSError, TypeError, ValueError, KeyError, zipfile.BadZipFile, EOFError, zlib.error):
                pass
        return (
            np.zeros((0, OBS_DIM), dtype=np.float32),
            np.zeros((0, 2), dtype=np.float32),
            np.zeros(0, dtype=np.float32),
            np.zeros(0, dtype=np.uint8),
            np.full(0, ""),
            np.zeros(0, dtype=np.float64),
            np.full(0, ""),
            np.full(0, ""),
        )

    def _save_arrays(self, obs, act, weights, is_dagger, scenario_ids, timestamps, surface_ids, driver_ids) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tail = slice(-MAX_DEMO_SAMPLES, None)
        fd, tmp_name = tempfile.mkstemp(dir=self.path.parent, prefix=".demos-", suffix=".npz")
        tmp_path = Path(tmp_name)
        try:
            with os.fdopen(fd, "wb") as handle:
                np.savez_compressed(
                    handle,
                    obs=obs[tail],
                    act=act[tail],
                    weights=weights[tail],
                    is_dagger=is_dagger[tail],
                    scenario_ids=scenario_ids[tail],
                    timestamps=timestamps[tail],
                    surface_ids=surface_ids[tail],
                    driver_ids=driver_ids[tail],
                )
            tmp_path.replace(self.path)
        finally:
            tmp_path.unlink(missing_ok=True)

    def append(
        self,
        obs_rows: list[np.ndarray] | np.ndarray,
        act_rows: list[np.ndarray] | np.ndarray,
        *,
        is_dagger: bool = False,
        scenario_id: str = "",
        surface_id: str = "",
        driver_id: str = "",
    ) -> int:
        if len(obs_rows) == 0:
            return 0
        new_obs = np.asarray(obs_rows, dtype=np.float32).reshape(-1, OBS_DIM)
        new_act = np.clip(np.asarray(act_rows, dtype=np.float32).reshape(-1, 2), -1.0, 1.0)
        finite = np.all(np.isfinite(new_obs), axis=1) & np.all(np.isfinite(new_act), axis=1)
        new_obs = new_obs[finite]
        new_act = new_act[finite]
        n = len(new_obs)
        if not n:
            return 0
        old_obs, old_act, old_w, old_dag, old_scenes, old_times, old_surfaces, old_drivers = self._load_arrays()
        self._save_arrays(
            np.concatenate([old_obs, new_obs]),
            np.concatenate([old_act, new_act]),
            np.concatenate([old_w, np.full(n, 2.5 if is_dagger else 1.0, dtype=np.float32)]),
            np.concatenate([old_dag, np.full(n, is_dagger, dtype=np.uint8)]),
            np.concatenate([old_scenes, np.full(n, scenario_id)]),
            np.concatenate([old_times, np.full(n, time.time(), dtype=np.float64)]),
            np.concatenate([old_surfaces, np.full(n, surface_id)]),
            np.concatenate([old_drivers, np.full(n, driver_id if is_dagger else "")]),
        )
        return n

    def counts(self) -> tuple[int, int]:
        obs, _act, _w, is_dagger, _scenes, _times, _surfaces, _drivers = self._load_arrays()
        dagger = int(np.count_nonzero(is_dagger))
        return len(obs) - dagger, dagger

    def load(self, *, dagger_only: bool = False) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        obs, act, weights, is_dagger, _scenes, _times, _surfaces, _drivers = self._load_arrays()
        if dagger_only:
            mask = is_dagger > 0
            return obs[mask], act[mask], weights[mask]
        return obs, act, weights

    @staticmethod
    def _select_scenario_rows(
        act: np.ndarray,
        is_dagger: np.ndarray,
        scenes: np.ndarray,
        times: np.ndarray,
        surfaces: np.ndarray,
        drivers: np.ndarray,
        scenario_id: str,
        *,
        surface_id: str = "",
        driver_id: str | None = None,
        max_samples: int = 800,
    ) -> tuple[np.ndarray, np.ndarray]:
        """按场景/路面/车手归属选样：救车样本默认隔离到原车手与原路面，人工示范按同场景同路面共享。"""
        limit = max(0, int(max_samples))
        recent = np.argsort(times, kind="stable")[::-1]
        # driver_id=None 表示未限定车手（兼容通用查询）；driver_id="" 表示新建车手（仅用共享示范，不混入他人救车）；
        # 指定车手 ID 时仅匹配该车手救车与共享示范
        if driver_id is None:
            driver_ok = np.ones(len(act), dtype=bool)
        elif driver_id == "":
            driver_ok = (is_dagger == 0) | (drivers == "")
        else:
            driver_ok = (is_dagger == 0) | (drivers == "") | (drivers == driver_id)
        # 路面过滤：若样本标记了路面且调用方指定了路面，避免把暴雨/湿滑的救车操作混入干地训练
        surface_exact = (surfaces == "") | (not surface_id) | (surfaces == surface_id)
        same_scene = (scenes == scenario_id) & (scenes != "")

        exact_mask = same_scene & driver_ok & surface_exact
        tagged = recent[exact_mask[recent]][:limit]

        # 仅当指定路面且同赛道 BC 示范不足时，允许同赛道其他路面的通用人工示范（不含异路面救车）做低权补充
        rem = limit - len(tagged)
        if rem > 0 and surface_id:
            bc_other_surf = same_scene & (is_dagger == 0) & (surfaces != "") & (surfaces != surface_id)
            bc_extra = recent[bc_other_surf[recent]][:rem]
        else:
            bc_extra = np.zeros(0, dtype=recent.dtype)

        # 旧版接管时松手会误录空转。保留原始档案，只在选取训练样本时跳过这些帧。
        rem = limit - len(tagged) - len(bc_extra)
        if rem > 0:
            idle_takeover = (times == 0) & (is_dagger > 0) & np.all(act == 0.0, axis=1)
            legacy = (scenes == "") & driver_ok & surface_exact & ~idle_takeover
            fallback = recent[legacy[recent]][:rem]
        else:
            fallback = np.zeros(0, dtype=recent.dtype)

        weights = np.concatenate([
            np.where(is_dagger[tagged] > 0, 3.0, 1.8),
            np.full(len(bc_extra), 0.9, dtype=np.float32),
            np.where(is_dagger[fallback] > 0, 2.0, 0.8),
        ]).astype(np.float32)
        rows = np.concatenate([tagged, bc_extra, fallback])
        return rows, weights

    def load_for_scenario(
        self,
        scenario_id: str,
        *,
        surface_id: str = "",
        driver_id: str | None = None,
        max_samples: int = 800,
    ) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        obs, act, _weights, is_dagger, scenes, times, surfaces, drivers = self._load_arrays()
        rows, weights = self._select_scenario_rows(
            act, is_dagger, scenes, times, surfaces, drivers, scenario_id,
            surface_id=surface_id, driver_id=driver_id, max_samples=max_samples,
        )
        return obs[rows], act[rows], weights

    def usable_counts_by_scenario(
        self,
        scenario_ids,
        *,
        surface_id: str = "",
        driver_id: str | None = None,
        max_samples: int = 800,
    ) -> dict[str, int]:
        """一次读取统计各赛道可用于学习示范的有效帧数，与 load_for_scenario 口径完全一致。"""
        _obs, act, _weights, is_dagger, scenes, times, surfaces, drivers = self._load_arrays()
        out: dict[str, int] = {}
        for sc_id in scenario_ids:
            rows, _ = self._select_scenario_rows(
                act, is_dagger, scenes, times, surfaces, drivers, str(sc_id),
                surface_id=surface_id, driver_id=driver_id, max_samples=max_samples,
            )
            out[str(sc_id)] = len(rows)
        return out

    def clear(self, scenario_id: str | None = None) -> int:
        obs, act, weights, is_dagger, scenes, times, surfaces, drivers = self._load_arrays()
        total = len(obs)
        if total == 0:
            self.path.unlink(missing_ok=True)
            return 0
        if not scenario_id:
            self.path.unlink(missing_ok=True)
            return total
        keep = scenes != str(scenario_id)
        removed = int(total - np.count_nonzero(keep))
        if removed <= 0:
            return 0
        if not np.any(keep):
            self.path.unlink(missing_ok=True)
        else:
            self._save_arrays(
                obs[keep], act[keep], weights[keep], is_dagger[keep],
                scenes[keep], times[keep], surfaces[keep], drivers[keep],
            )
        return removed


def _eval_license_item(
    item: LicenseExamItem,
    policy: MLPPolicyRuntime,
    vehicle_config,
    input_config,
    controller_profile,
    should_stop=lambda: False,
) -> dict | None:
    if should_stop():
        return None
    sc = SCENARIO_BY_ID[item.scenario_id]
    surf = SURFACE_BY_ID[item.surface_id]
    eff_mu = surf.asphalt_mu if item.asphalt_mu_override is None else float(item.asphalt_mu_override)
    eff_wind = surf.wind if item.wind_override is None else tuple(float(v) for v in item.wind_override)
    env = CoastalHighwayEnv(
        mode="highway" if item.traffic > 0 else "track",
        track=sc.track,
        road_shape=sc.road_shape,
        traffic_count=item.traffic,
        asphalt_mu=eff_mu,
        wind=eff_wind,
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
            if should_stop():
                return None
            obs, reset_info = env.reset(seed=seed)
            init_diag = reset_info.get("solver_diagnostics") if isinstance(reset_info, dict) else None
            init_solver = int(init_diag["fail_count"] + init_diag["emergency_damped_count"]) if init_diag else 0
            prev_s = 0.0
            for _ in range(item.steps):
                if should_stop():
                    return None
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
            total_solver += max(0, int(diag["fail_count"] + diag["emergency_damped_count"]) - init_solver)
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
        "scenario_id": item.scenario_id,
        "surface_id": item.surface_id,
        "traffic": int(item.traffic),
        "score": round(score, 1),
        "distance_m": round(avg_dist, 1),
        "speed_kmh": round(avg_speed, 1),
        "collisions": total_col,
        "overtakes": total_ot,
        "jitter_rms": round(jitter, 4),
        "solver_issues": total_solver,
        "passed": total_col == 0 and total_inc == 0 and total_solver == 0 and score >= 58.0,
    }


def run_license_exam(
    policy: MLPPolicyRuntime,
    vehicle_config,
    input_config,
    controller_profile=None,
    *,
    workers: int = 4,
    should_stop=lambda: False,
) -> dict | None:
    """运行 5 项未见种子 AI 驾照盲测，输出综合评级与五维能力雷达分。"""
    if should_stop():
        return None
    w = max(1, min(len(LICENSE_EXAM_SUITE), int(workers)))
    with ThreadPoolExecutor(max_workers=w) as pool:
        futures = [
            pool.submit(_eval_license_item, item, policy, vehicle_config, input_config, controller_profile, should_stop)
            for item in LICENSE_EXAM_SUITE
        ]
        items = []
        for future in futures:
            result = future.result()
            if result is None or should_stop():
                return None
            items.append(result)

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
    passed_count = sum(1 for x in items if x["passed"])
    solver_issues = sum(x["solver_issues"] for x in items)
    tier, tier_note = _grade_license_exam(overall, passed_count, len(items), total_col, solver_issues)
    weakest = min(items, key=lambda x: (x["passed"], x["score"])) if items else None
    weakest_item = (
        {
            "id": weakest["id"],
            "label": weakest["label"],
            "scenario_id": weakest["scenario_id"],
            "surface_id": weakest["surface_id"],
            "traffic": weakest["traffic"],
            "score": weakest["score"],
        }
        if weakest is not None
        else None
    )
    return {
        "overall_score": round(overall, 1),
        "tier": tier,
        "tier_note": tier_note,
        "passed_count": passed_count,
        "total_count": len(items),
        "total_collisions": total_col,
        "solver_issues": solver_issues,
        "weakest_item": weakest_item,
        "radar": radar,
        "items": items,
    }


def _eval_pk_policy(
    policy,
    *,
    scenario_id: str,
    surface_id: str,
    traffic: int,
    seeds: tuple[int, ...],
    vehicle_config,
    input_config,
    controller_profile,
    should_stop=lambda: False,
) -> dict | None:
    from ai.rule_policy import RuleBaselinePolicy

    sc = SCENARIO_BY_ID[scenario_id]
    surf = SURFACE_BY_ID[surface_id]
    eff_traffic = int(traffic) if sc.supports_traffic else 0
    env = CoastalHighwayEnv(
        mode="highway" if eff_traffic > 0 else "track",
        track=sc.track,
        road_shape=sc.road_shape,
        traffic_count=eff_traffic,
        asphalt_mu=surf.asphalt_mu,
        wind=surf.wind,
        traffic_scenario=sc.traffic_scenario,
        traffic_intensity=sc.traffic_intensity,
        target_distance_m=sc.target_distance_m,
        max_steps=sc.validation_steps,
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
    try:
        for seed in seeds:
            if should_stop():
                return None
            if isinstance(policy, RuleBaselinePolicy):
                policy.reset()
            obs, reset_info = env.reset(seed=seed)
            init_diag = reset_info.get("solver_diagnostics") if isinstance(reset_info, dict) else None
            init_solver = int(init_diag["fail_count"] + init_diag["emergency_damped_count"]) if init_diag else 0
            for _ in range(sc.validation_steps):
                if should_stop():
                    return None
                act, _ = policy.predict(obs)
                obs, _, term, trunc, info = env.step(act)
                speeds.append(float(info["speed_kmh"]))
                if term or trunc:
                    break
            total_dist += max(0.0, float(info["progress_m"]))
            total_col += int(info["collisions"])
            total_inc += int(info["termination_reason"] in ("offroad", "stalled"))
            total_ot += int(info["overtakes"])
            diag = info["solver_diagnostics"]
            total_solver += max(0, int(diag["fail_count"] + diag["emergency_damped_count"]) - init_solver)
    finally:
        env.close()
    n = max(1, len(seeds))
    return {
        "distance_m": round(total_dist / n, 1),
        "speed_kmh": round(float(np.mean(speeds)) if speeds else 0.0, 1),
        "collisions": total_col,
        "incidents": total_inc,
        "overtakes": total_ot,
        "solver_issues": total_solver,
    }


def run_driver_pk(
    left_policy,
    right_policy,
    *,
    left_name: str,
    right_name: str,
    scenario_id: str,
    surface_id: str,
    traffic: int,
    vehicle_config,
    input_config,
    controller_profile=None,
    seeds: tuple[int, ...] = (221, 223, 227),
    should_stop=lambda: False,
) -> dict | None:
    """同车、同路、同 3 组未见种子下的双车手公平对抗 PK。"""
    if should_stop():
        return None
    with ThreadPoolExecutor(max_workers=2) as pool:
        f_left = pool.submit(
            _eval_pk_policy, left_policy, scenario_id=scenario_id, surface_id=surface_id,
            traffic=traffic, seeds=seeds, vehicle_config=vehicle_config, input_config=input_config,
            controller_profile=controller_profile, should_stop=should_stop,
        )
        f_right = pool.submit(
            _eval_pk_policy, right_policy, scenario_id=scenario_id, surface_id=surface_id,
            traffic=traffic, seeds=seeds, vehicle_config=vehicle_config, input_config=input_config,
            controller_profile=controller_profile, should_stop=should_stop,
        )
        left_res = f_left.result()
        right_res = f_right.result()
    if left_res is None or right_res is None or should_stop():
        return None

    def _pk_key(res: dict) -> tuple:
        clean = int(res["collisions"] == 0 and res["incidents"] == 0 and res["solver_issues"] == 0)
        return (
            -res["solver_issues"],
            clean,
            -(res["collisions"] * 2 + res["incidents"]),
            res["distance_m"],
            res["speed_kmh"],
        )

    lk, rk = _pk_key(left_res), _pk_key(right_res)
    if lk > rk:
        winner = "left"
    elif rk > lk:
        winner = "right"
    else:
        winner = "draw"
    return {
        "scenario_id": scenario_id,
        "surface_id": surface_id,
        "traffic": int(traffic),
        "seeds": list(seeds),
        "left_name": left_name,
        "right_name": right_name,
        "left": left_res,
        "right": right_res,
        "winner": winner,
        "delta_distance_m": round(left_res["distance_m"] - right_res["distance_m"], 1),
    }
