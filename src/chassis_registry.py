"""L3 底盘稳定控制器单一真相注册表与运行期插件发现。

所有内置底盘控制器（原厂 ESC、协调 ABS-DYC、滑模相平面 ISMC-DYC）以及用户部署到
`user_data()/chassis-controllers/*.py` 的外部插件均经此模块统一发现、校验与实例化，
供车辆动力学试验台、随车驾驶系统、C++20 游戏物理核与 UE5 海岸车库动态消费。
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from paths import user_data

DEFAULT_FEEDBACKS = ("truth", "sensor_ekf", "observer")
FEEDBACK_LABELS = {
    "truth": "真值反馈",
    "sensor_ekf": "传感器 EKF",
    "observer": "状态观测器",
}
LAB_FEEDBACK_LABELS = {
    "truth": "仿真真值",
    "sensor_ekf": "传感器 EKF",
    "observer": "分轮附着观测器",
}
ID_PATTERN = re.compile(r"^[a-z][a-z0-9_]{1,31}$")
RESERVED_IDS = frozenset({"native", "course_A", "course_B", "course_C", "course_D"})


@dataclass(frozen=True)
class ChassisControllerSpec:
    id: str
    name: str
    short_name: str
    subtitle: str
    hud_tag: str
    lab_tag: str
    lab_name: str = ""
    takeover_tag: str = ""
    abs_takeover_label: str = ""
    takeover_toast: str = ""
    arbiter_warning: str = ""
    external_takeover: bool = True
    versions: tuple[str, ...] = ()
    version_labels: tuple[tuple[str, str], ...] = ()
    default_version: str = ""
    feedbacks: tuple[str, ...] = DEFAULT_FEEDBACKS
    default_feedback: str = "sensor_ekf"
    handles_coasting: bool = True
    source: str = "builtin"
    builder: Callable | None = None
    module_path: Path | None = None
    compatible: bool = True
    incompatible_reason: str = ""
    eval_summary: str = ""

    @property
    def menu_label(self) -> str:
        return self.lab_name or self.name

    @property
    def lab_abs_label(self) -> str:
        return self.abs_takeover_label or f"ABS 由{self.takeover_tag or '外置接管'}"

    def version_label(self, version: str) -> str:
        for vid, label in self.version_labels:
            if vid == version:
                return label
        return version

    def to_catalog_dict(self) -> dict:
        return {
            "id": self.id,
            "display_name": self.name,
            "short_name": self.short_name,
            "subtitle": self.subtitle,
            "hud_tag": self.hud_tag,
            "takeover_tag": self.takeover_tag,
            "external_takeover": self.external_takeover,
            "versions": [{"id": v, "display_name": self.version_label(v)} for v in self.versions],
            "default_version": self.default_version,
            "feedbacks": [{"id": fb, "display_name": FEEDBACK_LABELS.get(fb, fb)} for fb in self.feedbacks],
            "default_feedback": self.default_feedback,
            "source": self.source,
            "compatible": self.compatible,
            "incompatible_reason": self.incompatible_reason,
            "eval_summary": self.eval_summary,
        }


def _build_coord_abs_dyc(*, version: str = "v4.0", feedback_source: str = "truth", allow_coasting_tv: bool = True):
    del allow_coasting_tv
    from chassis_controllers import make_course_controller

    return make_course_controller("D", version=version or "v4.0", feedback_source=feedback_source)


def _build_ismc_dyc(*, version: str = "", feedback_source: str = "truth", allow_coasting_tv: bool = True):
    del version
    from chassis_controllers import make_ismc_controller

    return make_ismc_controller(feedback_source=feedback_source, allow_coasting_tv=allow_coasting_tv)


BUILTIN_CHASSIS_SPECS: tuple[ChassisControllerSpec, ...] = (
    ChassisControllerSpec(
        id="stock_esc",
        name="原厂 ABS/TCS/ESC",
        short_name="原厂 ESC",
        subtitle="ABS · TCS · ESC",
        hud_tag="原厂 ESC",
        lab_tag="ABS+ESC",
        external_takeover=False,
        versions=(),
        feedbacks=(),
        default_feedback="truth",
        handles_coasting=False,
        source="builtin",
        builder=None,
    ),
    ChassisControllerSpec(
        id="coord_abs_dyc",
        name="协调 ABS-DYC",
        lab_name="协调控制（ABS–DYC）",
        short_name="协调 DYC",
        subtitle="协调稳定控制",
        hud_tag="ABS-DYC",
        lab_tag="ABS–DYC",
        takeover_tag="协调接管",
        abs_takeover_label="ABS 由协调控制",
        takeover_toast="当前已启用协调 ABS-DYC，由协调底盘接管",
        arbiter_warning="协调 ABS-DYC 已接管原厂 ABS 与 ESC",
        external_takeover=True,
        versions=("v4.0", "v3.0"),
        version_labels=(("v4.0", "v4.0 摩擦椭圆"), ("v3.0", "v3.0 正圆")),
        default_version="v4.0",
        feedbacks=DEFAULT_FEEDBACKS,
        default_feedback="sensor_ekf",
        handles_coasting=False,
        source="builtin",
        builder=_build_coord_abs_dyc,
    ),
    ChassisControllerSpec(
        id="ismc_dyc",
        name="滑模相平面 ISMC-DYC",
        lab_name="滑模相平面（ISMC–DYC）",
        short_name="滑模 ISMC",
        subtitle="滑模稳定控制",
        hud_tag="ISMC-DYC",
        lab_tag="ISMC",
        takeover_tag="滑模接管",
        abs_takeover_label="ABS 由滑模接管",
        takeover_toast="当前已启用 ISMC-DYC，由滑模底盘接管",
        arbiter_warning="滑模相平面 ISMC-DYC 已接管原厂 ABS 与 ESC",
        external_takeover=True,
        versions=(),
        feedbacks=DEFAULT_FEEDBACKS,
        default_feedback="sensor_ekf",
        handles_coasting=True,
        source="builtin",
        builder=_build_ismc_dyc,
    ),
)

BUILTIN_CHASSIS_IDS = frozenset(spec.id for spec in BUILTIN_CHASSIS_SPECS)

_CACHE_SIGNATURE: tuple[str, tuple[tuple[str, int, int], ...]] | None = None
_REGISTRY: dict[str, ChassisControllerSpec] = {spec.id: spec for spec in BUILTIN_CHASSIS_SPECS}


def chassis_plugins_dir() -> Path:
    """用户部署的外部 L3 底盘控制器插件目录。"""
    return user_data() / "chassis-controllers"


def _read_eval_summary(plugin_path: Path) -> str:
    sidecar = plugin_path.with_suffix(".eval.json")
    if not sidecar.is_file():
        return ""
    try:
        data = json.loads(sidecar.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    summary = data.get("eval_summary", "") if isinstance(data, dict) else ""
    return summary.strip() if isinstance(summary, str) else ""


def _parse_versions(raw) -> tuple[tuple[str, ...], tuple[tuple[str, str], ...]]:
    if not raw:
        return (), ()
    if not isinstance(raw, (list, tuple)):
        raise TypeError("CHASSIS_SPEC.versions 须为列表")
    ids: list[str] = []
    labels: list[tuple[str, str]] = []
    for item in raw:
        if isinstance(item, str) and item.strip():
            vid = item.strip()
            ids.append(vid)
            labels.append((vid, vid))
        elif isinstance(item, dict) and isinstance(item.get("id"), str) and item["id"].strip():
            vid = item["id"].strip()
            lbl = item.get("display_name")
            ids.append(vid)
            labels.append((vid, lbl.strip() if isinstance(lbl, str) and lbl.strip() else vid))
        else:
            raise ValueError("CHASSIS_SPEC.versions 元素无效")
    return tuple(ids), tuple(labels)


def load_chassis_plugin(path: Path | str) -> ChassisControllerSpec:
    """从单个 `.py` 文件加载并校验外部 L3 底盘控制器插件。"""
    plugin_path = Path(path).resolve()
    if not plugin_path.is_file():
        raise FileNotFoundError(f"找不到底盘控制器插件：{plugin_path}")
    stat = plugin_path.stat()
    digest = hashlib.sha256(f"{plugin_path}:{stat.st_mtime_ns}:{stat.st_size}".encode()).hexdigest()[:12]
    module_name = f"_coastal_chassis_plugin_{plugin_path.stem}_{digest}"
    spec_loader = importlib.util.spec_from_file_location(module_name, plugin_path)
    if spec_loader is None or spec_loader.loader is None:
        raise ValueError(f"无法解析插件模块：{plugin_path.name}")
    module = importlib.util.module_from_spec(spec_loader)
    spec_loader.loader.exec_module(module)

    raw_spec = getattr(module, "CHASSIS_SPEC", None)
    factory = getattr(module, "create_controller", None)
    if not callable(factory):
        raise TypeError("插件须提供可调用的 create_controller(*, version=..., feedback_source=..., allow_coasting_tv=...)")

    if isinstance(raw_spec, ChassisControllerSpec):
        cid = raw_spec.id
        if not ID_PATTERN.fullmatch(cid) or cid in BUILTIN_CHASSIS_IDS or cid in RESERVED_IDS:
            raise ValueError(f"插件 id 无效或与内置保留名冲突：{cid!r}")
        return ChassisControllerSpec(
            id=cid,
            name=raw_spec.name,
            short_name=raw_spec.short_name,
            subtitle=raw_spec.subtitle,
            hud_tag=raw_spec.hud_tag,
            lab_tag=raw_spec.lab_tag,
            takeover_tag=raw_spec.takeover_tag or "外置接管",
            takeover_toast=raw_spec.takeover_toast or f"当前已装配{raw_spec.name}，ABS/ESC 由外置底盘接管",
            arbiter_warning=raw_spec.arbiter_warning or f"{raw_spec.name} 已接管原厂 ABS 与 ESC",
            external_takeover=True,
            versions=raw_spec.versions,
            version_labels=raw_spec.version_labels,
            default_version=raw_spec.default_version or (raw_spec.versions[0] if raw_spec.versions else ""),
            feedbacks=raw_spec.feedbacks or DEFAULT_FEEDBACKS,
            default_feedback=raw_spec.default_feedback or "sensor_ekf",
            handles_coasting=bool(raw_spec.handles_coasting),
            source="plugin",
            builder=factory,
            module_path=plugin_path,
            compatible=True,
            eval_summary=raw_spec.eval_summary or _read_eval_summary(plugin_path),
        )

    if not isinstance(raw_spec, dict):
        raise TypeError("插件须定义字典 CHASSIS_SPEC")
    cid = raw_spec.get("id")
    name = raw_spec.get("name")
    if not isinstance(cid, str) or not ID_PATTERN.fullmatch(cid):
        raise ValueError(f"CHASSIS_SPEC.id 须匹配 ^[a-z][a-z0-9_]{{1,31}}$：{cid!r}")
    if cid in BUILTIN_CHASSIS_IDS or cid in RESERVED_IDS:
        raise ValueError(f"CHASSIS_SPEC.id 不能覆盖内置或保留标识：{cid!r}")
    if not isinstance(name, str) or not name.strip():
        raise ValueError("CHASSIS_SPEC.name 须为非空字符串")
    name = name.strip()
    short_name = str(raw_spec.get("short_name") or name[:8]).strip()
    subtitle = str(raw_spec.get("subtitle") or "自定义底盘").strip()
    hud_tag = str(raw_spec.get("hud_tag") or cid.upper().replace("_", "-")).strip()
    lab_tag = str(raw_spec.get("lab_tag") or hud_tag).strip()
    takeover_tag = str(raw_spec.get("takeover_tag") or "外置接管").strip()
    takeover_toast = str(
        raw_spec.get("takeover_toast") or f"当前已装配{name}，ABS/ESC 由外置底盘接管"
    ).strip()
    arbiter_warning = str(
        raw_spec.get("arbiter_warning") or f"{name} 已接管原厂 ABS 与 ESC"
    ).strip()
    versions, version_labels = _parse_versions(raw_spec.get("versions"))
    default_version = str(raw_spec.get("default_version") or (versions[0] if versions else "")).strip()
    if versions and default_version not in versions:
        raise ValueError(f"CHASSIS_SPEC.default_version {default_version!r} 不在 versions 中")

    raw_fbs = raw_spec.get("feedbacks", DEFAULT_FEEDBACKS)
    if not isinstance(raw_fbs, (list, tuple)) or not raw_fbs:
        raise ValueError("CHASSIS_SPEC.feedbacks 须为非空反馈源列表")
    feedbacks = tuple(str(fb) for fb in raw_fbs)
    if any(fb not in DEFAULT_FEEDBACKS for fb in feedbacks):
        raise ValueError(f"CHASSIS_SPEC.feedbacks 含未知反馈源：{feedbacks!r}")
    default_feedback = str(raw_spec.get("default_feedback") or feedbacks[0]).strip()
    if default_feedback not in feedbacks:
        raise ValueError(f"CHASSIS_SPEC.default_feedback {default_feedback!r} 不在 feedbacks 中")

    handles_coasting = bool(raw_spec.get("handles_coasting", True))
    eval_summary = str(raw_spec.get("eval_summary") or "").strip() or _read_eval_summary(plugin_path)

    return ChassisControllerSpec(
        id=cid,
        name=name,
        short_name=short_name,
        subtitle=subtitle,
        hud_tag=hud_tag,
        lab_tag=lab_tag,
        takeover_tag=takeover_tag,
        takeover_toast=takeover_toast,
        arbiter_warning=arbiter_warning,
        external_takeover=True,
        versions=versions,
        version_labels=version_labels,
        default_version=default_version,
        feedbacks=feedbacks,
        default_feedback=default_feedback,
        handles_coasting=handles_coasting,
        source="plugin",
        builder=factory,
        module_path=plugin_path,
        compatible=True,
        eval_summary=eval_summary,
    )


def _dir_signature(folder: Path) -> tuple[str, tuple[tuple[str, int, int], ...]]:
    if not folder.is_dir():
        return (str(folder), ())
    rows = []
    for path in sorted(folder.iterdir()):
        if path.is_file() and path.suffix in (".py", ".json") and not path.name.startswith(("_", ".")):
            try:
                st = path.stat()
            except OSError:
                continue
            rows.append((path.name, st.st_mtime_ns, st.st_size))
    return (str(folder), tuple(rows))


def _scan_registry(folder: Path) -> dict[str, ChassisControllerSpec]:
    entries: dict[str, ChassisControllerSpec] = {spec.id: spec for spec in BUILTIN_CHASSIS_SPECS}
    if not folder.is_dir():
        return entries
    for path in sorted(folder.glob("*.py")):
        if path.name.startswith(("_", ".")):
            continue
        try:
            spec = load_chassis_plugin(path)
            if spec.id in entries:
                raise ValueError(f"底盘插件 ID 重复：{spec.id}")
            entries[spec.id] = spec
        except (OSError, SyntaxError, ImportError, AttributeError, KeyError, TypeError, ValueError, RuntimeError) as exc:
            stem = path.stem.lower()
            fallback_id = stem if ID_PATTERN.fullmatch(stem) and stem not in entries else f"broken_{stem}"
            entries[fallback_id] = ChassisControllerSpec(
                id=fallback_id,
                name=f"{path.stem}（损坏）",
                short_name=path.stem[:8],
                subtitle="加载失败",
                hud_tag=fallback_id.upper(),
                lab_tag=fallback_id,
                takeover_tag="外置接管",
                external_takeover=True,
                source="plugin",
                module_path=path,
                compatible=False,
                incompatible_reason=str(exc),
            )
    return entries


def refresh_chassis_registry(plugin_dir: Path | None = None) -> dict[str, ChassisControllerSpec]:
    """强制重新扫描内置与插件底盘控制器。"""
    global _CACHE_SIGNATURE, _REGISTRY
    folder = chassis_plugins_dir() if plugin_dir is None else Path(plugin_dir)
    entries = _scan_registry(folder)
    if plugin_dir is None:
        _CACHE_SIGNATURE = _dir_signature(folder)
        _REGISTRY = entries
    return dict(entries)


def _active_registry(plugin_dir: Path | None = None) -> dict[str, ChassisControllerSpec]:
    global _CACHE_SIGNATURE, _REGISTRY
    if plugin_dir is not None:
        return _scan_registry(Path(plugin_dir))
    folder = chassis_plugins_dir()
    sig = _dir_signature(folder)
    if sig != _CACHE_SIGNATURE:
        _REGISTRY = _scan_registry(folder)
        _CACHE_SIGNATURE = sig
    return _REGISTRY


def list_chassis_specs(
    *, include_incompatible: bool = False, plugin_dir: Path | None = None
) -> tuple[ChassisControllerSpec, ...]:
    reg = _active_registry(plugin_dir)
    return tuple(spec for spec in reg.values() if include_incompatible or spec.compatible)


def get_chassis_spec(
    mode_id: str, *, include_incompatible: bool = False, plugin_dir: Path | None = None
) -> ChassisControllerSpec | None:
    spec = _active_registry(plugin_dir).get(mode_id)
    if spec is None or (not include_incompatible and not spec.compatible):
        return None
    return spec


def is_external_chassis_mode(mode_id: str | None) -> bool:
    if not mode_id or mode_id in ("stock_esc", "native"):
        return False
    spec = get_chassis_spec(mode_id, include_incompatible=True)
    return bool(spec is not None and spec.external_takeover)


def build_chassis_controller(
    mode_id: str,
    *,
    version: str = "",
    feedback_source: str = "truth",
    allow_coasting_tv: bool = True,
    spec: ChassisControllerSpec | None = None,
):
    """按注册表或显式 Spec 构造底盘控制器实例。"""
    resolved = spec if spec is not None else get_chassis_spec(mode_id, include_incompatible=True)
    if resolved is None:
        raise ValueError(f"未知底盘控制器模式：{mode_id!r}")
    if not resolved.compatible:
        raise ValueError(f"底盘控制器不可用（{resolved.name}）：{resolved.incompatible_reason}")
    if not resolved.external_takeover or resolved.builder is None:
        return None
    ver = version or resolved.default_version
    if resolved.versions and ver not in resolved.versions:
        raise ValueError(f"未知底盘控制器版本：{ver!r}")
    fb = feedback_source or resolved.default_feedback
    if resolved.feedbacks and fb not in resolved.feedbacks:
        raise ValueError(f"未知底盘控制器反馈源：{fb!r}")
    return resolved.builder(version=ver, feedback_source=fb, allow_coasting_tv=allow_coasting_tv)


def normalize_chassis_profile(profile: dict | None) -> dict | None:
    """校验并规范化底盘控制器配置字典；None 表示默认原厂 ESC。"""
    if profile is None:
        return None
    if not isinstance(profile, dict):
        raise TypeError("底盘控制器方案须为对象")
    mode = profile.get("mode", "stock_esc")
    spec = get_chassis_spec(mode, include_incompatible=True)
    if spec is None:
        raise ValueError(f"未知底盘控制器模式：{mode!r}")
    if not spec.external_takeover:
        return {"mode": spec.id}
    default_fb = "truth" if (not spec.feedbacks or "truth" in spec.feedbacks) else spec.default_feedback
    feedback = profile.get("feedback", default_fb)
    if spec.feedbacks and feedback not in spec.feedbacks:
        raise ValueError(f"未知底盘控制器反馈源：{feedback!r}")
    if not spec.versions:
        return {"mode": spec.id, "feedback": feedback}
    version = profile.get("version", spec.default_version)
    if version not in spec.versions:
        raise ValueError(f"未知底盘控制器版本：{version!r}")
    return {"mode": spec.id, "version": version, "feedback": feedback}


def format_chassis_label(mode: str, version: str = "", feedback: str = "truth", *, for_lab: bool = False) -> str:
    spec = get_chassis_spec(mode, include_incompatible=True)
    if spec is None:
        return mode
    if not spec.external_takeover:
        return "原厂 ABS / ESC" if for_lab else spec.name
    fb_map = LAB_FEEDBACK_LABELS if for_lab else FEEDBACK_LABELS
    fb = fb_map.get(feedback, feedback)
    title = spec.name.replace("-", "–") if for_lab else spec.name
    if spec.versions:
        ver = version or spec.default_version
        return f"{title} {ver} · {fb}"
    return f"{title} · {fb}"


def format_chassis_hud_label(profile: dict | None) -> str:
    if not profile:
        return "原厂 ESC"
    mode = profile.get("mode", "stock_esc")
    spec = get_chassis_spec(mode, include_incompatible=True)
    if spec is None or not spec.external_takeover:
        return "原厂 ESC"
    if spec.versions:
        ver = profile.get("version", spec.default_version)
        return f"{spec.hud_tag} {ver}" if ver else spec.hud_tag
    return spec.hud_tag


def format_lab_mode_tag(options: dict | None) -> str | None:
    """试验台 A/B 对比卡与遥测摘要用的紧凑控制短标。"""
    if not isinstance(options, dict):
        return None
    fb = options.get("feedback_source")
    suffix = "·EKF" if fb == "sensor_ekf" else "·OBS" if fb == "observer" else ""
    mode = options.get("controller_mode")
    if mode and mode not in ("native", "stock_esc"):
        spec = get_chassis_spec(mode, include_incompatible=True)
        if spec is not None and spec.external_takeover:
            ver = options.get("controller_version", "")
            ver_tag = f" {ver.removesuffix('.0')}" if (spec.versions and ver and ver != spec.default_version) else ""
            return f"{spec.lab_tag}{ver_tag}{suffix}"
        return f"{mode}{suffix}"
    if "abs_enabled" not in options and "esc_enabled" not in options:
        return suffix.lstrip("·") or None
    abs_on = bool(options.get("abs_enabled", False))
    esc_on = bool(options.get("esc_enabled", False))
    if abs_on and esc_on:
        base = "ABS+ESC"
    elif abs_on:
        base = "ABS"
    elif esc_on:
        base = "ESC"
    else:
        base = "无控"
    return base + suffix


def chassis_modes_map(plugin_dir: Path | None = None) -> dict[str, str]:
    """向后兼容的扁平 `chassis_modes` 映射表。"""
    out: dict[str, str] = {}
    for spec in list_chassis_specs(include_incompatible=False, plugin_dir=plugin_dir):
        if not spec.external_takeover:
            out[spec.id] = spec.name
            continue
        versions = spec.versions or ("",)
        for ver in versions:
            for fb in spec.feedbacks or ("truth",):
                key = f"{spec.id}:{ver}:{fb}" if ver else f"{spec.id}:{fb}"
                fb_lbl = FEEDBACK_LABELS.get(fb, fb)
                out[key] = f"{spec.name} {ver} · {fb_lbl}" if ver else f"{spec.name} · {fb_lbl}"
    return out


def chassis_controller_catalog_rows(plugin_dir: Path | None = None) -> list[dict]:
    """供 UE5 `driving_catalog["chassis_controllers"]` 动态渲染的结构化目录。"""
    return [
        spec.to_catalog_dict()
        for spec in list_chassis_specs(include_incompatible=True, plugin_dir=plugin_dir)
    ]
