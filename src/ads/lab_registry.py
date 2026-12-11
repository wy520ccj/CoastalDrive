"""Lab 数据集、实验和训练检查点的磁盘契约。"""

import csv
import json
import os
import re
from contextlib import contextmanager
from datetime import UTC, datetime
from hashlib import file_digest
from itertools import pairwise
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory

import numpy as np

LAB_ROOT = Path(__file__).resolve().parents[2] / "data/lab"
DATASET_SCHEMA = "coastal-lab-dataset-v1"
EXPERIMENT_SCHEMA = "coastal-lab-experiment-v1"
CHECKPOINT_SCHEMA = "coastal-lab-checkpoint-v1"
OBS_DIMS = {"obs-44d-v2": 44, "ads-vector-72d-v1": 72, "obs-72d-v1": 72}
SOURCES = ("expert_mpc", "human_telemetry", "dagger", "rl_rollout")
ALGORITHMS = ("MPC", "BC", "DAgger", "PPO", "SAC", "TD3", "ES")
LINEAGE_FIELDS = ("parent_experiment_id", "parent_checkpoint", "parent_strategy_id", "dataset_id")


def checked_id(value: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,79}", value):
        raise ValueError(f"Lab 编号无效：{value!r}")
    return value


def digest(path: Path) -> str:
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def _valid_digest(value: str) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[0-9a-fA-F]{64}", value) is not None


@contextmanager
def training_lock(folder: Path):
    """操作系统在训练进程退出时释放锁，包括非正常退出。"""
    with (folder / ".training.lock").open("a+b") as stream:
        stream.seek(0)
        try:
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise ValueError(f"无法独占实验训练锁：{folder}") from exc
        yield


def read_json(path: Path, schema: str | None = None) -> dict:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or (schema is not None and data.get("schema") != schema):
        raise ValueError(f"{path} 的清单格式无效")
    return data


def write_json(path: Path, value: dict) -> None:
    payload = json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    with NamedTemporaryFile(dir=path.parent, prefix=".", delete=False) as stream:
        pending = Path(stream.name)
        try:
            stream.write(payload.encode("utf-8"))
            stream.close()
            pending.replace(path)
        finally:
            pending.unlink(missing_ok=True)


def _transitions(obs, actions, obs_contract):
    obs = np.asarray(obs, dtype=np.float32)
    actions = np.asarray(actions, dtype=np.float32)
    if (obs.ndim != 2 or obs.shape[0] == 0 or obs.shape[1] != OBS_DIMS[obs_contract]
            or actions.shape != (len(obs), 2) or not np.isfinite(obs).all()
            or not np.isfinite(actions).all() or np.any(np.abs(actions) > 1)):
        raise ValueError("示范观测或动作的形状、范围或数值无效")
    return obs, actions


def save_dataset(dataset_id: str, obs, actions, *, source: str, obs_contract: str,
                 action_contract: str, scenarios, vehicle_id: str, root: Path = LAB_ROOT,
                 next_obs=None, terminated=None, behavior_actions=None, seeds=()) -> Path:
    if source not in SOURCES or action_contract not in ("direct-2d-v1", "residual-frenet-2d-v1"):
        raise ValueError("未知数据集来源或动作契约")
    obs, actions = _transitions(obs, actions, obs_contract)
    arrays = {"obs": obs, "actions": actions}
    if next_obs is not None:
        arrays["next_obs"], _ = _transitions(next_obs, actions, obs_contract)
    if behavior_actions is not None:
        _, arrays["behavior_actions"] = _transitions(obs, behavior_actions, obs_contract)
    if terminated is not None:
        arrays["terminated"] = np.asarray(terminated, dtype=bool)
        if arrays["terminated"].shape != (len(obs),):
            raise ValueError("terminated 与示范样本数不符")
    folder = Path(root) / "datasets" / checked_id(dataset_id)
    folder.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".dataset-", dir=folder.parent) as staging:
        pending = Path(staging)
        path = pending / "transitions.npz"
        np.savez_compressed(path, **arrays)
        write_json(pending / "dataset.json", {
            "schema": DATASET_SCHEMA, "dataset_id": dataset_id, "source": source,
            "obs_contract": obs_contract, "action_contract": action_contract,
            "scenarios": list(scenarios), "vehicle_id": vehicle_id, "sample_count": len(obs),
            "seeds": list(seeds), "created_utc": datetime.now(UTC).isoformat(), "sha256": digest(path),
        })
        pending.rename(folder)
    return folder


def load_dataset(dataset_id: str, *, root: Path = LAB_ROOT) -> tuple[dict, dict[str, np.ndarray]]:
    folder = Path(root) / "datasets" / checked_id(dataset_id)
    meta = read_json(folder / "dataset.json", DATASET_SCHEMA)
    path = folder / "transitions.npz"
    if (meta["dataset_id"] != dataset_id or not _valid_digest(meta["sha256"])
            or path.is_symlink() or digest(path) != meta["sha256"].lower()):
        raise ValueError(f"数据集编号或 SHA-256 不匹配：{folder}")
    with np.load(path, allow_pickle=False) as archive:
        arrays = dict(archive)
    obs, actions = _transitions(arrays["obs"], arrays["actions"], meta["obs_contract"])
    if len(obs) != meta["sample_count"]:
        raise ValueError(f"数据集样本数不匹配：{folder}")
    if "next_obs" in arrays:
        _transitions(arrays["next_obs"], actions, meta["obs_contract"])
    if "behavior_actions" in arrays:
        _transitions(obs, arrays["behavior_actions"], meta["obs_contract"])
    if "terminated" in arrays and (arrays["terminated"].shape != (len(obs),)
                                   or arrays["terminated"].dtype != np.bool_):
        raise ValueError(f"数据集 terminated 无效：{folder}")
    return meta, arrays


def _folders(root: Path, layer: str):
    return (p for p in sorted((Path(root) / layer).glob("*")) if p.is_dir() and not p.name.startswith("."))


def list_datasets(*, root: Path = LAB_ROOT) -> list[dict]:
    return [read_json(p / "dataset.json", DATASET_SCHEMA) for p in _folders(root, "datasets")]


def create_experiment(exp_id: str, *, algorithm: str, preset: str, hyperparams: dict,
                      obs_contract: str, action_contract: str, scenarios, seed: int,
                      git_commit: str, lineage: dict | None = None, root: Path = LAB_ROOT) -> Path:
    if algorithm not in ALGORITHMS or preset not in ("recommended", "conservative", "fast", "custom"):
        raise ValueError("未知算法或超参数预设")
    lineage = dict.fromkeys(LINEAGE_FIELDS) | (lineage or {})
    if set(lineage) != set(LINEAGE_FIELDS):
        raise ValueError("实验血缘字段无效")
    folder = Path(root) / "experiments" / checked_id(exp_id)
    folder.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".experiment-", dir=folder.parent) as staging:
        pending = Path(staging)
        write_json(pending / "experiment.json", {
            "schema": EXPERIMENT_SCHEMA, "exp_id": exp_id, "algorithm": algorithm, "preset": preset,
            "hyperparams": hyperparams, "obs_contract": obs_contract, "action_contract": action_contract,
            "scenarios": list(scenarios), "seed": seed, "git_commit": git_commit, "lineage": lineage,
            "status": "created", "total_timesteps": 0, "latest_checkpoint": None,
        })
        (pending / "metrics.csv").write_text("timesteps,metrics\n", encoding="utf-8")
        pending.rename(folder)
    return folder


def load_experiment(exp_id: str | Path, *, root: Path = LAB_ROOT) -> dict:
    folder = exp_id if isinstance(exp_id, Path) else Path(root) / "experiments" / checked_id(exp_id)
    data = read_json(folder / "experiment.json", EXPERIMENT_SCHEMA)
    if data["exp_id"] != folder.name:
        raise ValueError(f"实验编号与目录不符：{folder}")
    return data


def update_experiment(exp_id: str, *, root: Path = LAB_ROOT, **changes) -> dict:
    if changes.keys() - {"status", "total_timesteps", "latest_checkpoint", "lineage"}:
        raise ValueError("实验配置创建后不可修改")
    folder = Path(root) / "experiments" / checked_id(exp_id)
    data = load_experiment(folder) | changes
    write_json(folder / "experiment.json", data)
    return data


def list_experiments(*, root: Path = LAB_ROOT) -> list[dict]:
    return [load_experiment(p) for p in _folders(root, "experiments")]


def save_checkpoint(exp_id: str, timesteps: int, *, backend: str, save_artifacts,
                    rng_state: dict, metrics: dict, root: Path = LAB_ROOT) -> Path:
    exp = load_experiment(exp_id, root=root)
    if type(timesteps) is not int or timesteps <= exp["total_timesteps"] or backend not in ("sb3", "numpy"):
        raise ValueError("检查点须使用递增的实际步数和已知后端")
    folder = Path(root) / "checkpoints" / exp_id / f"step_{timesteps}"
    folder.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".checkpoint-", dir=folder.parent) as staging:
        pending = Path(staging)
        save_artifacts(pending)
        write_json(pending / "rng_state.json", rng_state)
        weights = "model.zip" if backend == "sb3" else "weights.npz"
        checksums = {p.name: digest(p) for p in pending.iterdir()}
        write_json(pending / "checkpoint.json", {
            "schema": CHECKPOINT_SCHEMA, "exp_id": exp_id, "timesteps": timesteps,
            "backend": backend, "algorithm": exp["algorithm"], "obs_contract": exp["obs_contract"],
            "action_contract": exp["action_contract"], "lineage": exp["lineage"],
            "has_vec_normalize": "vec_normalize.pkl" in checksums,
            "has_replay_buffer": "replay_buffer.pkl" in checksums,
            "metrics": metrics, "weights_sha256": checksums[weights], "files": checksums,
            "created_utc": datetime.now(UTC).isoformat(),
        })
        load_checkpoint_meta(pending, staged=True)
        pending.rename(folder)
    with (Path(root) / "experiments" / exp_id / "metrics.csv").open("a", encoding="utf-8", newline="") as stream:
        csv.writer(stream).writerow((timesteps, json.dumps(metrics, ensure_ascii=False, allow_nan=False)))
    update_experiment(exp_id, root=root, latest_checkpoint=folder.name, total_timesteps=timesteps, status="completed")
    return folder


def load_checkpoint_meta(folder: Path, *, staged: bool = False) -> dict:
    folder = Path(folder)
    meta = read_json(folder / "checkpoint.json", CHECKPOINT_SCHEMA)
    if not staged and (folder.name != f"step_{meta['timesteps']}" or folder.parent.name != meta["exp_id"]):
        raise ValueError(f"检查点目录与清单不符：{folder}")
    backend = meta["backend"]
    if backend not in ("sb3", "numpy"):
        raise ValueError(f"未知检查点后端：{backend}")
    weights = "model.zip" if backend == "sb3" else "weights.npz"
    files = meta["files"]
    replay = backend == "sb3" and meta["algorithm"] in ("SAC", "TD3")
    if (weights not in files or "rng_state.json" not in files
            or not _valid_digest(files[weights]) or not _valid_digest(meta["weights_sha256"])
            or files[weights].lower() != meta["weights_sha256"].lower()
            or meta["has_vec_normalize"] != ("vec_normalize.pkl" in files)
            or meta["has_replay_buffer"] != ("replay_buffer.pkl" in files)
            or meta["has_replay_buffer"] != replay):
        raise ValueError(f"检查点文件清单不完整：{folder}")
    for name, expected in files.items():
        path = folder / name
        if (not re.fullmatch(r"[a-z_]+\.(npz|zip|pkl|json)", name) or not _valid_digest(expected)
                or path.is_symlink() or digest(path) != expected.lower()):
            raise ValueError(f"检查点文件名或 SHA-256 无效：{path}")
    return meta


def list_checkpoints(exp_id: str | Path, *, root: Path = LAB_ROOT) -> list[tuple[int, Path]]:
    folder = exp_id if isinstance(exp_id, Path) else Path(root) / "experiments" / checked_id(exp_id)
    meta = load_experiment(folder)
    parent = folder.parent.parent / "checkpoints" / meta["exp_id"]
    return sorted(
        (int(path.name[5:]), path)
        for path in parent.glob("step_*")
        if path.is_dir() and re.fullmatch(r"step_[1-9][0-9]*", path.name)
    )


def latest_checkpoint(exp_id: str | Path, *, root: Path = LAB_ROOT) -> Path:
    folder = exp_id if isinstance(exp_id, Path) else Path(root) / "experiments" / checked_id(exp_id)
    meta = load_experiment(folder)
    candidates = list_checkpoints(folder, root=root)
    if not candidates:
        raise ValueError(f"实验缺少有效的最新检查点：{folder}")
    timesteps, path = max(candidates)
    if timesteps < meta["total_timesteps"] or (
        timesteps == meta["total_timesteps"] and meta["latest_checkpoint"] != path.name
    ):
        raise ValueError(f"最新检查点与实验清单不符：{folder}")
    load_checkpoint_meta(path)
    return path


def convert_telemetry_to_dataset(record_path: Path, dataset_id: str, *, root: Path = LAB_ROOT,
                                 road_seed: int | None = None) -> Path:
    """使用记录中的真实姿态和交通，按拍后命令对齐 120 Hz 转移。"""
    from ai.observation import extract_observation_from_snapshot
    from driver_assist import steering_limit
    from lab_records import LabRecord, load_record
    from traffic import Road
    from vehicle_designs import vehicle_design
    from vehicle_parameters import config_from_document

    if isinstance(record_path, LabRecord):
        record = record_path
    else:
        path = Path(record_path)
        if path.is_file() and path.name != "experiment.json":
            raise ValueError("遥测 JSON 须为 LabRecord 的 experiment.json")
        record = load_record(path.parent if path.is_file() else path)
    meta = record.metadata
    if meta["mode"] != "ue5_live_drive" or meta["physics_hz"] != 120 or len(record.snapshots) < 2:
        raise ValueError("需要至少两拍连续的 UE5 120 Hz 实驾记录")
    if any(after.tick != before.tick + 1 or after.contact_epoch != before.contact_epoch
           for before, after in pairwise(record.snapshots)):
        raise ValueError("遥测包含不连续的物理拍或车辆复位")
    context = meta["drive_context"]
    map_id = context["map_id"]
    geometry = context.get("road")
    if geometry is None:
        # 旧宿主的标准地图使用固定种子。自定义旧录制可提供实际种子。
        track, shape, seed = {
            "coastal-corridor": ("endless", "hills", 53),
            "mountain-touge": ("coastal", "mountain-touge", 11),
            "metro-interchange": ("coastal", "metro-interchange", 29),
        }[map_id]
        geometry = {"track": track, "shape": shape, "seed": seed if road_seed is None else road_seed}
    road = Road(**geometry)
    vehicle_id = meta["summary"]["options"]["vehicle_id"]
    config = config_from_document(meta["vehicle_config"], vehicle_design(vehicle_id).config)
    samples = []
    surface_mu = context.get("asphalt_mu", config.road_friction)
    if isinstance(surface_mu, list) and len(surface_mu) != len(record.snapshots):
        raise ValueError("遥测路面附着与快照数量不符")
    if any(type(value) not in (int, float) or not np.isfinite(value) or value <= 0
           for value in (surface_mu if isinstance(surface_mu, list) else [surface_mu])):
        raise ValueError("遥测路面附着须为有限正数")
    for index, snapshot in enumerate(record.snapshots):
        road.origin_y = snapshot.origin_y
        samples.append(extract_observation_from_snapshot(
            snapshot, road, asphalt_mu=surface_mu[index] if isinstance(surface_mu, list) else surface_mu,
        ))
    controls = context.get("policy_actions")
    if controls is None:
        command = np.asarray([
            (np.clip(c.steering / steering_limit(s.player.speed, config), -1, 1), c.throttle - c.brake)
            for s, c in zip(record.snapshots[:-1], record.commands[1:], strict=True)
        ])
    else:
        if len(controls) != len(samples):
            raise ValueError("遥测策略动作与快照数量不符")
        command = controls[1:]
    return save_dataset(dataset_id, samples[:-1], command, next_obs=samples[1:], source="human_telemetry",
                        obs_contract="obs-44d-v2", action_contract="direct-2d-v1", scenarios=[map_id],
                        vehicle_id=vehicle_id, root=root,
                        seeds=[geometry["seed"]])
