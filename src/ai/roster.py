"""AI 车手学院名册持久化（切换、分支克隆、改名、删除、44 维 v2 权重自动升级）。"""

from __future__ import annotations

import json
import logging
import os
import tempfile
import time
import unicodedata
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path

import numpy as np

from ai.observation import OBS_DIM, OBS_VERSION
from ai.policy_runtime import MLPPolicyRuntime, save_mlp_weights
from ai.ppo_training import init_scratch_policy
from ai.scenarios import REWARD_PRESETS, resolve_scenario_id

MAX_ROSTER_DRIVERS = 12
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


def derive_driving_tags(
    *,
    avg_speed_kmh: float = 0.0,
    overtakes: int = 0,
    collisions: int = 0,
    reward_preset: str = "balanced",
    cleared_count: int = 0,
) -> list[str]:
    """根据实跑表现与养成风格提炼 2~3 个直白驾驶指纹标签。"""
    tags: list[str] = []
    if avg_speed_kmh >= 110.0 or reward_preset == "racer":
        tags.append("极速冲刺")
    elif avg_speed_kmh >= 90.0:
        tags.append("快节奏控车")
    elif reward_preset == "cautious":
        tags.append("稳健守法")
    if overtakes >= 3 or reward_preset == "weaver":
        tags.append("见缝就钻")
    elif collisions == 0 and avg_speed_kmh >= 55.0:
        tags.append("零碰老司机")
    if cleared_count >= 6:
        tags.append("全关大师")
    elif cleared_count >= 3:
        tags.append("全地形车手")
    if not tags:
        tags.append("潜力新秀")
    return tags[:3]


def _driver_rank_title(cleared_count: int, gp_wins: int) -> str:
    if cleared_count >= 6 and gp_wins >= 1:
        return "传奇"
    if cleared_count >= 6:
        return "王牌"
    if cleared_count >= 4:
        return "精英"
    if cleared_count >= 2:
        return "进阶"
    if cleared_count >= 1:
        return "新锐"
    return "新秀"


@dataclass
class DriverRecord:
    driver_id: str
    name: str
    generation: int = 1
    parent_id: str = ""
    hidden_dim: int = 64
    scenario_id: str = "coastal-corridor"
    surface_id: str = "dry"
    reward_preset: str = "balanced"
    total_steps: int = 0
    best_distance_m: float = 0.0
    best_speed_kmh: float = 0.0
    best_collisions: int = 0
    best_overtakes: int = 0
    challenge_cleared: list[str] = field(default_factory=list)
    style_tags: list[str] = field(default_factory=list)
    gp_races: int = 0
    gp_wins: int = 0
    gp_podiums: int = 0
    updated_at: float = field(default_factory=time.time)
    weights_file: str = ""

    @property
    def rank_title(self) -> str:
        return _driver_rank_title(len(self.challenge_cleared), int(self.gp_wins))

    def to_summary(self) -> dict:
        summary = asdict(self)
        del summary["weights_file"]
        summary["license_tier"] = self.rank_title
        return summary


class DriverRoster:
    """持久化管理多名可切换、可克隆分支、可改名的 AI 车手。"""

    def __init__(self, root: Path, default_weights: Path) -> None:
        self.root = Path(root) / "drivers"
        self.default_weights = Path(default_weights)
        self.index_path = self.root / "roster.json"
        self.drivers: dict[str, DriverRecord] = {}
        self.order: list[str] = []
        self.active_id: str = ""
        self._load_or_init()

    def _weights_path_for(self, driver_id: str) -> Path:
        return self.root / f"{driver_id}.npz"

    def _default_weights_dict(self) -> tuple[dict[str, np.ndarray], int]:
        if self.default_weights.is_file():
            try:
                pol = MLPPolicyRuntime.from_npz(self.default_weights)
                w = {
                    "W0": pol.W0, "b0": pol.b0,
                    "W1": pol.W1, "b1": pol.b1,
                    "W2": pol.W2, "b2": pol.b2,
                }
                if pol.obs_mean is not None and pol.obs_std is not None:
                    w["obs_mean"] = pol.obs_mean
                    w["obs_std"] = pol.obs_std
                return w, int(pol.W0.shape[1])
            except (OSError, ValueError):
                pass
        rng = np.random.default_rng(202612)
        params, mean, std = init_scratch_policy(64, rng)
        return {**params, "obs_mean": mean, "obs_std": std}, 64

    def _ensure_v2_weights(self, rec: DriverRecord) -> Path:
        """若旧车手存档仍为旧版 48 维权重或缺失，则无缝升级为 44 维 v2 权重。"""
        wp = self._weights_path_for(rec.driver_id)
        if wp.is_file():
            try:
                pol = MLPPolicyRuntime.from_npz(wp)
                rec.hidden_dim = int(pol.W0.shape[1])
                rec.weights_file = wp.name
                return wp
            except (OSError, ValueError):
                LOG.info("车手 %s 权重维度与 v%d (%d 维) 不兼容，自动升级为新版权重", rec.driver_id, OBS_VERSION, OBS_DIM)
        w_dict, hdim = self._default_weights_dict()
        save_mlp_weights(wp, w_dict, {"driver_id": rec.driver_id, "name": rec.name, "migrated_v2": True})
        rec.hidden_dim = hdim
        rec.weights_file = wp.name
        return wp

    def _load_or_init(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        loaded = False
        if self.index_path.is_file():
            try:
                raw = json.loads(self.index_path.read_text(encoding="utf-8"))
                for item in raw.get("drivers", []):
                    did = str(item.get("driver_id") or "").strip()
                    if not did or did in self.drivers:
                        continue
                    preset = str(item.get("reward_preset", "balanced"))
                    if preset not in REWARD_PRESETS:
                        preset = "balanced"
                    cleared = [str(x) for x in item.get("challenge_cleared", []) if str(x)]
                    rec = DriverRecord(
                        driver_id=did,
                        name=_sanitize_driver_name(item.get("name"), did),
                        generation=max(1, int(item.get("generation", 1))),
                        parent_id=str(item.get("parent_id", "")),
                        hidden_dim=int(item.get("hidden_dim", 64)),
                        scenario_id=resolve_scenario_id(item.get("scenario_id")),
                        surface_id="wet" if str(item.get("surface_id")) in ("wet", "storm") else "dry",
                        reward_preset=preset,
                        total_steps=max(0, int(item.get("total_steps", 0))),
                        best_distance_m=float(item.get("best_distance_m", 0.0)),
                        best_speed_kmh=float(item.get("best_speed_kmh", 0.0)),
                        best_collisions=int(item.get("best_collisions", 0)),
                        best_overtakes=int(item.get("best_overtakes", 0)),
                        challenge_cleared=cleared,
                        style_tags=[str(t) for t in item.get("style_tags", [])][:3],
                        gp_races=max(0, int(item.get("gp_races", 0))),
                        gp_wins=max(0, int(item.get("gp_wins", 0))),
                        gp_podiums=max(0, int(item.get("gp_podiums", 0))),
                        updated_at=float(item.get("updated_at", time.time())),
                        weights_file=f"{did}.npz",
                    )
                    if not rec.style_tags:
                        rec.style_tags = derive_driving_tags(
                            avg_speed_kmh=rec.best_speed_kmh,
                            overtakes=rec.best_overtakes,
                            collisions=rec.best_collisions,
                            reward_preset=rec.reward_preset,
                            cleared_count=len(rec.challenge_cleared),
                        )
                    self._ensure_v2_weights(rec)
                    self.drivers[did] = rec
                    self.order.append(did)
                act = str(raw.get("active_id", "")).strip()
                if act in self.drivers:
                    self.active_id = act
                elif self.order:
                    self.active_id = self.order[0]
                loaded = bool(self.drivers)
            except (OSError, ValueError, KeyError, TypeError):
                self.drivers.clear()
                self.order.clear()
                loaded = False

        if not loaded:
            first = DriverRecord(
                driver_id="driver-01",
                name="海岸一号",
                generation=1,
                scenario_id="coastal-corridor",
                surface_id="dry",
                reward_preset="balanced",
                style_tags=["潜力新秀"],
                weights_file="driver-01.npz",
            )
            self._ensure_v2_weights(first)
            self.drivers[first.driver_id] = first
            self.order = [first.driver_id]
            self.active_id = first.driver_id
        self.save_index()

    def save_index(self) -> None:
        payload = {
            "version": 3,
            "obs_version": OBS_VERSION,
            "active_id": self.active_id,
            "drivers": [asdict(self.drivers[did]) for did in self.order if did in self.drivers],
        }
        _atomic_write_json(self.index_path, payload)

    def active_record(self) -> DriverRecord:
        if self.active_id not in self.drivers:
            self.active_id = self.order[0]
        return self.drivers[self.active_id]

    def get(self, driver_id: str) -> DriverRecord | None:
        return self.drivers.get(driver_id)

    def weights_path(self, driver_id: str | None = None) -> Path:
        did = driver_id or self.active_id
        rec = self.drivers.get(did) or self.active_record()
        return self._ensure_v2_weights(rec)

    def load_policy(self, driver_id: str | None = None) -> MLPPolicyRuntime:
        return MLPPolicyRuntime.from_npz(self.weights_path(driver_id))

    def save_policy(self, driver_id: str, weights: dict[str, np.ndarray], metadata: dict | None = None) -> Path:
        rec = self.drivers[driver_id]
        wp = self._weights_path_for(driver_id)
        save_mlp_weights(wp, weights, metadata or {"driver_id": driver_id, "name": rec.name})
        rec.weights_file = wp.name
        rec.hidden_dim = int(weights["W0"].shape[1])
        rec.updated_at = time.time()
        self.save_index()
        return wp

    def select(self, driver_id: str) -> DriverRecord | None:
        if driver_id not in self.drivers:
            return None
        self.active_id = driver_id
        self.save_index()
        return self.drivers[driver_id]

    def clone(self, source_id: str | None = None, name: str | None = None) -> DriverRecord | None:
        if len(self.drivers) >= MAX_ROSTER_DRIVERS:
            return None
        src = self.drivers.get(source_id or self.active_id) or self.active_record()
        did = f"drv-{uuid.uuid4().hex[:8]}"
        new_name = _sanitize_driver_name(name, f"{src.name}·分支{len(self.drivers) + 1}")
        pol = self.load_policy(src.driver_id)
        w_dict = {
            "W0": pol.W0, "b0": pol.b0,
            "W1": pol.W1, "b1": pol.b1,
            "W2": pol.W2, "b2": pol.b2,
        }
        if pol.obs_mean is not None and pol.obs_std is not None:
            w_dict["obs_mean"] = pol.obs_mean
            w_dict["obs_std"] = pol.obs_std
        rec = DriverRecord(
            driver_id=did,
            name=new_name,
            generation=src.generation,
            parent_id=src.driver_id,
            hidden_dim=src.hidden_dim,
            scenario_id=src.scenario_id,
            surface_id=src.surface_id,
            reward_preset=src.reward_preset,
            total_steps=src.total_steps,
            best_distance_m=src.best_distance_m,
            best_speed_kmh=src.best_speed_kmh,
            best_collisions=src.best_collisions,
            best_overtakes=src.best_overtakes,
            challenge_cleared=list(src.challenge_cleared),
            style_tags=list(src.style_tags),
            weights_file=f"{did}.npz",
        )
        self.drivers[did] = rec
        self.order.append(did)
        self.active_id = did
        self.save_policy(did, w_dict, {"driver_id": did, "name": new_name, "parent_id": src.driver_id})
        return rec

    def rename(self, driver_id: str, new_name: str) -> DriverRecord | None:
        rec = self.drivers.get(driver_id)
        if rec is None:
            return None
        rec.name = _sanitize_driver_name(new_name, rec.name)
        rec.updated_at = time.time()
        self.save_index()
        return rec

    def delete(self, driver_id: str) -> bool:
        if driver_id not in self.drivers or len(self.drivers) <= 1:
            return False
        wp = self._weights_path_for(driver_id)
        wp.unlink(missing_ok=True)
        del self.drivers[driver_id]
        self.order = [x for x in self.order if x != driver_id]
        if self.active_id == driver_id:
            self.active_id = self.order[0]
        self.save_index()
        return True

    def list_summaries(self) -> list[dict]:
        return [self.drivers[did].to_summary() for did in self.order if did in self.drivers]
