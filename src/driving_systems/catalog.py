"""读取内置和 Lab 发布的驾驶策略，校验清单与实际权重。"""

import json
import re
from dataclasses import dataclass, field, replace
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from zipfile import BadZipFile

import numpy as np

from ads.stack import VECTOR_OBS_DIM, NumpyMLPModel
from ai.observation import OBS_DIM, OBS_VERSION
from ai.policy_runtime import MLPPolicyRuntime
from paths import resource_root, user_data

SCHEMA = "coastal-driving-strategy-v1"
BUILTIN_IDS = ("ppo_highway_44d_v1", "rule_highway_v1", "classic_frenet_mpc_v1")
VECTOR_CONTRACTS = ("ads-vector-72d-v1", "obs-72d-v1")
OBS_DIMS = {"obs-44d-v2": OBS_DIM, **dict.fromkeys(VECTOR_CONTRACTS, VECTOR_OBS_DIM)}
ACTION_KINDS = {
    "direct-2d-v1": "direct",
    "residual-frenet-2d-v1": "residual",
    "planner-driven-v1": "planner_driven",
}
PLANNERS = {"none": "关闭", "frenet_lattice": "Frenet 格点规划"}
TRACKERS = {"none": "关闭", "mpc": "MPC", "pure_pursuit": "Pure Pursuit", "stanley": "Stanley"}
ASSIST_MODES = {"none": "关闭", "acc": "ACC 自适应巡航", "lka": "LKA 车道保持"}
CHASSIS_MODES = {
    "stock_esc": "原厂 ABS/TCS/ESC",
    "coord_abs_dyc:v4.0:truth": "协调 ABS-DYC v4.0 · 真值",
    "coord_abs_dyc:v4.0:sensor_ekf": "协调 ABS-DYC v4.0 · 传感器 EKF",
    "coord_abs_dyc:v4.0:observer": "协调 ABS-DYC v4.0 · 观测器",
    "coord_abs_dyc:v3.0:truth": "协调 ABS-DYC v3.0 · 真值",
}
PRESET_LABELS = {"stock": "原厂", "sport": "运动", "ai_cruise": "AI 巡航", "lab_custom": "试验台自定义"}
WEIGHT_FORMATS = ("numpy_mlp_v2", "numpy_mlp_v1")


@dataclass(frozen=True)
class StrategyEntry:
    id: str
    source: str
    folder: Path
    manifest: dict = field(default_factory=dict)
    compatible: bool = True
    incompatible_reason: str = ""

    @property
    def display_name(self) -> str:
        return self.manifest.get("display_name", self.id)

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "display_name": self.display_name,
            "version": self.manifest.get("version", ""),
            "algorithm": self.manifest.get("algorithm", ""),
            "action_kind": ACTION_KINDS.get(self.manifest.get("action_contract"), ""),
            "requires_planner": self.manifest.get("requires_planner", "none"),
            "source": self.source,
            "compatible": self.compatible,
            "incompatible_reason": self.incompatible_reason,
            "eval_summary": self.manifest.get("eval_summary", ""),
        }


def _string_list(data: dict, key: str, default: list[str]) -> list[str]:
    value = data.get(key, default)
    if not isinstance(value, list) or any(not isinstance(item, str) or not item for item in value):
        raise ValueError(f"{key} 须为字符串列表")
    return value


def _validate_manifest(entry: StrategyEntry) -> None:
    data = entry.manifest
    if data.get("schema") != SCHEMA or data.get("id") != entry.id:
        raise ValueError("策略 schema 或 id 与目录不符")
    for key in ("display_name", "algorithm", "version", "runtime_format", "action_contract"):
        if not isinstance(data.get(key), str) or not data[key].strip():
            raise ValueError(f"策略字段 {key} 无效")
    for key in ("eval_summary", "requires_planner"):
        if key in data and not isinstance(data[key], str):
            raise ValueError(f"???? {key} ?????")
    fmt, action = data["runtime_format"], data["action_contract"]
    if action not in ACTION_KINDS or fmt not in (*WEIGHT_FORMATS, "builtin_rule", "builtin_planner_stack"):
        raise ValueError(f"未知策略运行或动作契约：{fmt} / {action}")
    if (fmt == "builtin_planner_stack") != (action == "planner-driven-v1"):
        raise ValueError("规划驱动动作须由经典规划栈提供")
    if fmt == "builtin_rule" and action != "direct-2d-v1":
        raise ValueError("规则巡航仅支持直接控制")
    for key in ("supported_vehicles", "supported_maps"):
        _string_list(data, key, ["*"])
    if action == "direct-2d-v1" and data.get("requires_planner", "none") != "none":
        raise ValueError("?????????????")
    if action != "direct-2d-v1":
        trackers = _string_list(data, "compatible_trackers", [])
        if data.get("requires_planner") != "frenet_lattice" or not trackers or any(
            tracker == "none" or tracker not in TRACKERS for tracker in trackers
        ):
            raise ValueError("Frenet 策略须声明 frenet_lattice 与兼容跟踪器")
    if fmt == "builtin_planner_stack" and "observation_contract" not in data and "obs_dim" not in data:
        return
    contract = data.get("observation_contract")
    obs_dim = data.get("obs_dim")
    if not isinstance(contract, str) or contract not in OBS_DIMS or type(obs_dim) is not int or obs_dim != OBS_DIMS[contract]:
        raise ValueError("obs_dim 与 observation_contract 不匹配")
    if fmt == "builtin_rule" and contract != "obs-44d-v2":
        raise ValueError(f"{fmt} 要求 obs-44d-v2")


def load_model(entry: StrategyEntry) -> MLPPolicyRuntime | NumpyMLPModel:
    """校验和推理加载使用同一份文件内容。"""
    data = entry.manifest
    name, expected = data.get("weights_file"), data.get("weights_sha256")
    if not isinstance(name, str) or not re.fullmatch(r"[\w.-]+\.npz", name):
        raise ValueError("weights_file 须为策略目录内的 NPZ 文件名")
    if not isinstance(expected, str) or not re.fullmatch(r"[0-9a-fA-F]{64}", expected):
        raise ValueError("weights_sha256 须为 SHA-256")
    path = entry.folder / name
    try:
        payload = path.read_bytes()
    except FileNotFoundError as exc:
        raise ValueError(f"缺少策略权重 {name}") from exc
    if sha256(payload).hexdigest() != expected.lower():
        raise ValueError(f"{name} 的 SHA-256 不匹配")

    obs_dim = data["obs_dim"]
    hidden = data.get("hidden_sizes")
    if not isinstance(hidden, list) or len(hidden) != 2 or any(type(n) is not int or n <= 0 for n in hidden):
        raise ValueError("hidden_sizes 须为两个正整数")
    action_dim = data.get("action_dim", 2)
    if type(action_dim) is not int or action_dim != 2:
        raise ValueError("策略须输出二维动作")
    h1, h2 = hidden
    try:
        with np.load(BytesIO(payload), allow_pickle=False) as arrays:
            mean, std = arrays.get("obs_mean"), arrays.get("obs_std")
            if mean is not None and std is not None:
                if mean.dtype.kind not in "iuf" or std.dtype.kind not in "iuf":
                    raise ValueError("obs_mean / obs_std 须为实数数组")
                if data["runtime_format"] == "numpy_mlp_v2":
                    with np.errstate(over="ignore", under="ignore"):
                        mean, std = mean.astype(np.float32), std.astype(np.float32)
            if (mean is None) != (std is None) or (
                mean is not None and (
                    mean.shape != (obs_dim,) or std.shape != (obs_dim,)
                    or not np.all(np.isfinite(mean)) or not np.all(np.isfinite(std)) or np.any(std <= 0)
                )
            ):
                raise ValueError("obs_mean / obs_std 形状或数值无效")
            if data["runtime_format"] == "numpy_mlp_v2":
                keys = ("W0", "b0", "W1", "b1", "W2", "b2")
                shapes = ((obs_dim, h1), (h1,), (h1, h2), (h2,), (h2, 2), (2,))
            else:
                keys = ("w1", "b1", "w2", "b2", "w3", "b3")
                shapes = ((h1, obs_dim), (h1,), (h2, h1), (h2,), (2, h2), (2,))
            tensors = {key: arrays[key] for key in keys}
            for key, shape in zip(keys, shapes, strict=True):
                array = tensors[key]
                if array.dtype.kind not in "iuf" or array.shape != shape or not np.all(np.isfinite(array)):
                    raise ValueError(f"{key} 类型、形状或数值与策略清单不符")
            if data["runtime_format"] == "numpy_mlp_v2":
                metadata = json.loads(arrays["metadata_json"].item()) if "metadata_json" in arrays else {}
                version = OBS_VERSION if obs_dim == OBS_DIM else 1
                if metadata.get("obs_dim", obs_dim) != obs_dim or metadata.get("obs_version", version) != version:
                    raise ValueError("权重内部观测版本或维数与契约不符")
                model = MLPPolicyRuntime(
                    **tensors, obs_mean=mean, obs_std=std,
                    obs_dim=obs_dim, metadata=metadata,
                )
            else:
                model, metadata = NumpyMLPModel.from_arrays(arrays)
                if model.hidden_act not in ("relu", "tanh") or type(model.squash_output) is not bool:
                    raise ValueError("未知 MLP 激活函数")
                if metadata.get("obs_dim", obs_dim) != obs_dim:
                    raise ValueError("权重内部观测维数与契约不符")
            clip = model.obs_clip
            if clip is not None and (type(clip) not in (int, float) or not np.isfinite(clip) or clip <= 0):
                raise ValueError("obs_clip 须为有限正数")
            return model
    except (AttributeError, BadZipFile, EOFError, KeyError, OSError, TypeError, ValueError) as exc:
        raise ValueError(f"策略权重 {name} 无效：{exc}") from exc


class StrategyCatalog:
    def __init__(self, builtin_dir: Path | None = None, published_dir: Path | None = None) -> None:
        self.builtin_dir = resource_root() / "assets/game/driving-systems" if builtin_dir is None else Path(builtin_dir)
        self.published_dir = user_data() / "driving-systems" if published_dir is None else Path(published_dir)
        self.strategies: dict[str, StrategyEntry] = {}
        self.refresh()

    def refresh(self) -> None:
        entries = {}
        for source, root in (("builtin", self.builtin_dir), ("published", self.published_dir)):
            ids = {p.name for p in root.iterdir() if p.is_dir() and not p.name.startswith(".")} if root.exists() else set()
            if source == "builtin":
                ids.update(BUILTIN_IDS)
            for key in sorted(ids - {"none"}):
                entry = StrategyEntry(key, source, root / key)
                try:
                    raw = json.loads((entry.folder / "strategy.json").read_text(encoding="utf-8"))
                    if not isinstance(raw, dict):
                        raise TypeError("策略清单须为对象")
                    entry = replace(entry, manifest=raw)
                    _validate_manifest(entry)
                    if raw["runtime_format"] in WEIGHT_FORMATS:
                        load_model(entry)
                except (OSError, TypeError, ValueError) as exc:
                    # 无效的发布包也保留该 ID，供界面明确显示错误。
                    label = entry.display_name
                    entry = replace(
                        entry, manifest={"display_name": label if isinstance(label, str) else key},
                        compatible=False, incompatible_reason=str(exc),
                    )
                entries[key] = entry
        self.strategies = entries

    def to_dict(self) -> dict:
        return {
            "policies": [
                {"id": "none", "display_name": "人工驾驶", "compatible": True, "source": "builtin"},
                *(entry.to_dict() for entry in self.strategies.values()),
            ],
            **{
                key: [{"id": item, "display_name": label} for item, label in options.items()]
                for key, options in (
                    ("planners", PLANNERS), ("trackers", TRACKERS), ("assist_modes", ASSIST_MODES),
                    ("chassis_modes", CHASSIS_MODES), ("presets", PRESET_LABELS),
                )
            },
        }
