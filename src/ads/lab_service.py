"""智驾研发工作台统一服务层：数据集、实验、检查点、闭环评测发布与隔离后台作业。"""

from __future__ import annotations

import csv
import json
import os
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from ads import lab_registry
from driving_systems.catalog import StrategyCatalog
from paths import resource_root, user_data
from ue5_telemetry import live_telemetry_root

REPO_ROOT = Path(__file__).resolve().parents[2]
TRAIN_SCRIPT = REPO_ROOT / "tools/ads/train_ads_rl.py"
PUBLISH_SCRIPT = REPO_ROOT / "tools/ads/publish_strategy.py"

ALGO_OPTIONS = (
    ("ppo", "PPO"),
    ("sac", "SAC"),
    ("td3", "TD3"),
    ("bc", "BC 模仿学习"),
    ("dagger", "DAgger"),
    ("es", "进化策略 (ES)"),
)
PRESET_OPTIONS = (
    ("recommended", "平衡"),
    ("conservative", "稳健"),
    ("fast", "快速"),
)
CONTRACT_OPTIONS = (
    ("vector", "residual_frenet", "规划残差（72 维）"),
    ("highway44", "direct", "直接控制（44 维）"),
    ("vector", "direct", "直接控制（72 维）"),
)
SCENARIO_BUNDLES = (
    ("procedural_highway_mix,highway_cutin_dry,workzone_lane_drop", "综合高速"),
    ("highway_cutin_dry,highway_cutin_wet,rain_night_split_curve", "切入与湿滑"),
    ("mountain_hairpin_wet,slow_truck_overtake_two_lane,split_mu_emergency_avoid", "盘山与避险"),
    ("all", "全路况"),
)


def _creation_flags() -> int:
    return getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0


def _read_curve(metrics_csv: Path) -> list[tuple[int, dict]]:
    if not metrics_csv.is_file():
        return []
    rows: list[tuple[int, dict]] = []
    with metrics_csv.open("r", encoding="utf-8", newline="") as stream:
        for row in csv.DictReader(stream):
            try:
                steps = int(row["timesteps"])
                metrics = json.loads(row["metrics"])
            except (KeyError, ValueError, TypeError):
                continue
            if isinstance(metrics, dict):
                rows.append((steps, metrics))
    return rows


def _primary_metric(metrics: dict) -> tuple[str, float] | None:
    for key, label in (
        ("mean_score", "评测均分"),
        ("best_reward", "最佳回报"),
        ("val_loss", "验证损失"),
        ("train_loss", "训练损失"),
    ):
        value = metrics.get(key)
        if isinstance(value, (int, float)):
            return label, float(value)
    return None


def list_datasets(*, lab_root: Path = lab_registry.LAB_ROOT) -> tuple[list[dict], list[str]]:
    """列举全部数据集元数据，隔离损坏目录并显式返回错误。"""
    items: list[dict] = []
    errors: list[str] = []
    root = Path(lab_root) / "datasets"
    if not root.is_dir():
        return items, errors
    for folder in sorted(root.iterdir()):
        if not folder.is_dir() or folder.name.startswith("."):
            continue
        try:
            meta = lab_registry.read_json(folder / "dataset.json", lab_registry.DATASET_SCHEMA)
            items.append(meta | {"folder": str(folder)})
        except (OSError, ValueError, TypeError, KeyError) as exc:
            errors.append(f"{folder.name}: {exc}")
    items.sort(key=lambda item: item.get("created_utc", ""), reverse=True)
    return items, errors


def list_experiments(*, lab_root: Path = lab_registry.LAB_ROOT) -> tuple[list[dict], list[str]]:
    """列举实验及其检查点、学习曲线与血缘摘要。"""
    items: list[dict] = []
    errors: list[str] = []
    root = Path(lab_root) / "experiments"
    if not root.is_dir():
        return items, errors
    for folder in sorted(root.iterdir()):
        if not folder.is_dir() or folder.name.startswith("."):
            continue
        try:
            exp = lab_registry.load_experiment(folder)
        except (OSError, ValueError, TypeError, KeyError) as exc:
            errors.append(f"{folder.name}: {exc}")
            continue
        checkpoints: list[dict] = []
        for steps, ckpt_path in lab_registry.list_checkpoints(folder, root=lab_root):
            try:
                meta = lab_registry.load_checkpoint_meta(ckpt_path)
                checkpoints.append({
                    "name": ckpt_path.name,
                    "timesteps": steps,
                    "path": str(ckpt_path),
                    "backend": meta["backend"],
                    "obs_contract": meta["obs_contract"],
                    "action_contract": meta["action_contract"],
                    "has_vec_normalize": meta["has_vec_normalize"],
                    "has_replay_buffer": meta["has_replay_buffer"],
                    "weights_sha256": meta["weights_sha256"],
                    "metrics": meta.get("metrics", {}),
                    "created_utc": meta.get("created_utc", ""),
                    "valid": True,
                    "error": "",
                })
            except (OSError, ValueError, TypeError, KeyError) as exc:
                checkpoints.append({
                    "name": ckpt_path.name,
                    "timesteps": steps,
                    "path": str(ckpt_path),
                    "valid": False,
                    "error": str(exc),
                })
        curve = _read_curve(folder / "metrics.csv")
        points: list[tuple[int, float]] = []
        metric_label = "指标"
        for steps, metrics in curve:
            picked = _primary_metric(metrics)
            if picked is not None:
                metric_label, value = picked
                points.append((steps, value))
        items.append(exp | {
            "folder": str(folder),
            "checkpoints": checkpoints,
            "curve_label": metric_label,
            "curve_points": points,
        })
    items.sort(key=lambda item: item["exp_id"], reverse=True)
    return items, errors


def list_telemetry_records(*, telemetry_root: Path | None = None) -> list[dict]:
    """扫描 UE5 120 Hz 实驾遥测记录目录，按最新时间倒序返回。"""
    root = live_telemetry_root() if telemetry_root is None else Path(telemetry_root)
    if not root.is_dir():
        return []
    records: list[dict] = []
    for folder in sorted(root.iterdir(), key=lambda p: p.stat().st_mtime, reverse=True):
        manifest = folder / "experiment.json"
        if not folder.is_dir() or not manifest.is_file():
            continue
        try:
            meta = json.loads(manifest.read_text(encoding="utf-8"))
            if meta.get("mode") != "ue5_live_drive":
                continue
            ctx = meta.get("drive_context") or {}
            summary = meta.get("summary") or {}
            records.append({
                "folder": str(folder),
                "name": folder.name,
                "vehicle_name": str(meta.get("vehicle_name", "未知车辆")),
                "map_id": str(ctx.get("map_id", "unknown")),
                "control_source": str(ctx.get("control_source", "human")),
                "duration_s": float(summary.get("simulation_seconds", 0.0)),
            })
        except (OSError, ValueError, TypeError, KeyError):
            continue
    return records


def import_telemetry_dataset(
    record_path: Path | str,
    dataset_id: str,
    *,
    lab_root: Path = lab_registry.LAB_ROOT,
    road_seed: int | None = None,
) -> Path:
    """将 UE5 120 Hz 实驾遥测记录直接转换为 Lab 标准示范数据集。"""
    return lab_registry.convert_telemetry_to_dataset(
        Path(record_path),
        lab_registry.checked_id(dataset_id.strip()),
        root=lab_root,
        road_seed=road_seed,
    )


def list_game_strategies(
    *,
    builtin_dir: Path | None = None,
    published_dir: Path | None = None,
    lab_root: Path = lab_registry.LAB_ROOT,
) -> list[dict]:
    """读取 Game 当前可发现的全部策略（内置 + Lab 发布），附加评测报告路径。"""
    catalog = StrategyCatalog(
        builtin_dir=resource_root() / "assets/game/driving-systems" if builtin_dir is None else Path(builtin_dir),
        published_dir=user_data() / "driving-systems" if published_dir is None else Path(published_dir),
    )
    rows: list[dict] = []
    for entry in catalog.strategies.values():
        report = entry.folder / "report.html"
        if not report.is_file():
            archived = Path(lab_root) / "published" / entry.id / "report.html"
            report = archived if archived.is_file() else None
        eval_json = entry.folder / "eval_summary.json"
        if not eval_json.is_file():
            archived_eval = Path(lab_root) / "published" / entry.id / "eval_summary.json"
            eval_json = archived_eval if archived_eval.is_file() else None
        evaluation = None
        if eval_json is not None:
            try:
                evaluation = json.loads(eval_json.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                evaluation = None
        rows.append(entry.to_dict() | {
            "folder": str(entry.folder),
            "report_path": "" if report is None else str(report),
            "evaluation": evaluation,
        })
    rows.sort(key=lambda item: (0 if item["source"] == "published" else 1, item["id"]))
    return rows


def remove_published_strategy(strategy_id: str, *, published_dir: Path | None = None) -> None:
    """仅删除用户发布目录中的策略包，拒绝内置策略或越界路径。"""
    key = lab_registry.checked_id(strategy_id.strip())
    root = (user_data() / "driving-systems" if published_dir is None else Path(published_dir)).resolve()
    target = (root / key).resolve()
    if target.parent != root or not target.is_dir():
        raise FileNotFoundError(f"用户策略目录不存在：{key}")
    shutil.rmtree(target)


@dataclass
class LabJobStatus:
    job_id: str
    kind: str
    title: str
    status: str  # running | completed | failed | cancelled
    started_at: float
    finished_at: float | None = None
    returncode: int | None = None
    log_path: str = ""
    result_line: str = ""
    tail_lines: tuple[str, ...] = ()

    @property
    def elapsed_s(self) -> float:
        end = time.monotonic() if self.finished_at is None else self.finished_at
        return max(0.0, end - self.started_at)


class LabJobRunner:
    """用隔离 Python 子进程执行耗时训练、示范采集与闭环评测发布，避免阻塞试验台或冲突 DLL。"""

    def __init__(self, *, lab_root: Path = lab_registry.LAB_ROOT, published_dir: Path | None = None,
                 python_executable: str | None = None) -> None:
        self.lab_root = Path(lab_root)
        self.published_dir = None if published_dir is None else Path(published_dir)
        self.python = python_executable or sys.executable
        self._proc: subprocess.Popen | None = None
        self._log_handle = None
        self.current: LabJobStatus | None = None

    @property
    def busy(self) -> bool:
        self.poll()
        return self.current is not None and self.current.status == "running"

    def _spawn(self, kind: str, title: str, argv: list[str]) -> LabJobStatus:
        if self.busy:
            raise RuntimeError(f"已有后台任务运行中：{self.current.title}")
        job_id = f"{kind}-{datetime.now(UTC):%Y%m%d-%H%M%S-%f}"
        folder = self.lab_root / "jobs" / job_id
        folder.mkdir(parents=True, exist_ok=True)
        log_path = folder / "output.log"
        meta_path = folder / "job.json"
        lab_registry.write_json(meta_path, {
            "job_id": job_id,
            "kind": kind,
            "title": title,
            "argv": argv,
            "status": "running",
            "started_utc": datetime.now(UTC).isoformat(),
        })
        env = os.environ.copy()
        env["PYTHONUTF8"] = "1"
        env["PYTHONUNBUFFERED"] = "1"
        stream = log_path.open("w", encoding="utf-8", errors="replace")
        try:
            proc = subprocess.Popen(
                [self.python, *argv],
                cwd=str(REPO_ROOT),
                env=env,
                stdout=stream,
                stderr=subprocess.STDOUT,
                creationflags=_creation_flags(),
            )
        except OSError:
            stream.close()
            raise
        self._proc = proc
        self._log_handle = stream
        self.current = LabJobStatus(
            job_id=job_id,
            kind=kind,
            title=title,
            status="running",
            started_at=time.monotonic(),
            log_path=str(log_path),
        )
        return self.current

    def start_collect_demos(
        self,
        *,
        dataset_id: str,
        scenarios: str,
        obs_mode: str = "vector",
    ) -> LabJobStatus:
        key = lab_registry.checked_id(dataset_id.strip())
        argv = [
            str(TRAIN_SCRIPT),
            "--collect-demos",
            "--dataset-id", key,
            "--lab-root", str(self.lab_root),
            "--scenarios", scenarios,
            "--obs-mode", obs_mode,
            "--action-mode", "direct",
        ]
        return self._spawn("collect_demos", f"采集专家示范 · {key}", argv)

    def start_train(
        self,
        *,
        algo: str,
        preset: str,
        obs_mode: str,
        action_mode: str,
        scenarios: str,
        exp_id: str = "",
        timesteps: int | None = None,
        dataset_id: str | None = None,
        fork_from: Path | str | None = None,
        seed: int | None = None,
    ) -> LabJobStatus:
        argv = [
            str(TRAIN_SCRIPT),
            "--algo", algo,
            "--preset", preset,
            "--lab-root", str(self.lab_root),
            "--scenarios", scenarios,
            "--obs-mode", obs_mode,
            "--action-mode", action_mode,
        ]
        cleaned_exp = exp_id.strip()
        if cleaned_exp:
            argv += ["--exp-id", lab_registry.checked_id(cleaned_exp)]
        if timesteps is not None:
            if timesteps <= 0:
                raise ValueError("训练步数须为正整数")
            argv += ["--timesteps", str(int(timesteps))]
        if dataset_id:
            argv += ["--dataset-id", lab_registry.checked_id(dataset_id.strip())]
        if fork_from:
            argv += ["--fork-from", str(Path(fork_from))]
        if seed is not None:
            argv += ["--seed", str(int(seed))]
        label = cleaned_exp or f"{algo.upper()} 新实验"
        action_label = "派生训练" if fork_from else "训练"
        return self._spawn("train", f"{action_label} · {label}", argv)

    def start_resume(self, *, experiment_folder: Path | str, extra_timesteps: int) -> LabJobStatus:
        if extra_timesteps <= 0:
            raise ValueError("追加步数须为正整数")
        folder = Path(experiment_folder)
        argv = [
            str(TRAIN_SCRIPT),
            "--resume", str(folder),
            "--lab-root", str(self.lab_root),
            "--timesteps", str(int(extra_timesteps)),
        ]
        return self._spawn("resume", f"续训 · {folder.name} (+{extra_timesteps})", argv)

    def start_publish(
        self,
        *,
        checkpoint: Path | str,
        strategy_id: str,
        display_name: str,
        version: str,
        allow_unvalidated: bool = False,
    ) -> LabJobStatus:
        key = lab_registry.checked_id(strategy_id.strip())
        if not display_name.strip() or not version.strip():
            raise ValueError("策略名称与版本号不能为空")
        argv = [
            str(PUBLISH_SCRIPT),
            "--checkpoint", str(Path(checkpoint)),
            "--strategy-id", key,
            "--display-name", display_name.strip(),
            "--version", version.strip(),
        ]
        if self.published_dir is not None:
            argv += ["--target-dir", str(self.published_dir / key)]
        if allow_unvalidated:
            argv.append("--allow-unvalidated")
        return self._spawn("publish", f"闭环评测并发布 · {key}", argv)

    def read_log_tail(self, max_lines: int = 10) -> tuple[str, ...]:
        if self.current is None or not self.current.log_path:
            return ()
        path = Path(self.current.log_path)
        if not path.is_file():
            return ()
        try:
            lines = [line.rstrip() for line in path.read_text(encoding="utf-8", errors="replace").splitlines()
                     if line.strip()]
        except OSError:
            return ()
        return tuple(lines[-max_lines:])

    def poll(self) -> LabJobStatus | None:
        if self.current is None:
            return None
        tail = self.read_log_tail(10)
        self.current.tail_lines = tail
        if self._proc is None:
            return self.current
        rc = self._proc.poll()
        if rc is None:
            return self.current
        if self._log_handle is not None:
            self._log_handle.close()
            self._log_handle = None
        self._proc = None
        tail = self.read_log_tail(12)
        self.current.tail_lines = tail
        self.current.returncode = rc
        self.current.finished_at = time.monotonic()
        if self.current.status != "cancelled":
            self.current.status = "completed" if rc == 0 else "failed"
        self.current.result_line = tail[-1] if tail else ""
        meta_path = Path(self.current.log_path).parent / "job.json"
        if meta_path.is_file():
            try:
                meta = json.loads(meta_path.read_text(encoding="utf-8"))
                meta.update({
                    "status": self.current.status,
                    "returncode": rc,
                    "result_line": self.current.result_line,
                    "finished_utc": datetime.now(UTC).isoformat(),
                })
                lab_registry.write_json(meta_path, meta)
            except (OSError, ValueError):
                pass
        return self.current

    def cancel(self) -> None:
        if self._proc is not None and self._proc.poll() is None:
            if self.current is not None:
                self.current.status = "cancelled"
            self._proc.terminate()
            try:
                self._proc.wait(timeout=3.0)
            except subprocess.TimeoutExpired:
                self._proc.kill()
                self._proc.wait(timeout=2.0)
        self.poll()
