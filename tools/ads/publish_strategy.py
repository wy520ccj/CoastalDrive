"""闭环评测 Lab 检查点并发布 Game 可直接发现的纯 NumPy 策略。"""

from __future__ import annotations

import argparse
from contextlib import ExitStack
from html import escape
from pathlib import Path
from shutil import copytree
from tempfile import TemporaryDirectory

if __name__ == "__main__":
    import sys

    repo = Path(__file__).resolve().parents[2]
    sys.path[:0] = [str(repo), str(repo / "src")]

import numpy as np

from ads import lab_registry
from ads.evaluator import FLAGSHIP_EVAL_SUITE, PUBLISH_EVAL_THRESHOLDS, evaluate_published_strategy
from ads.stack import NumpyMLPModel
from driving_systems.catalog import OBS_DIMS, SCHEMA, StrategyCatalog
from paths import resource_root, user_data


def _report(name: str, version: str, evaluation: dict) -> str:
    def cell(value) -> str:
        label = f"{value:.3f}" if isinstance(value, float) else str(value)
        return escape(label.translate(dict.fromkeys((0x2022, 0x25CF, 0x25AA), "-")))

    def table(headers, rows):
        header = "".join(f'<th scope="col">{cell(key)}</th>' for key in headers)
        body = "".join("<tr>" + "".join(f"<td>{cell(v)}</td>" for v in row) + "</tr>" for row in rows)
        return f"<table><thead><tr>{header}</tr></thead><tbody>{body}</tbody></table>"

    metrics = table(("指标", "结果", "阈值"), [
        (key, evaluation[key], limit) for key, limit in evaluation["thresholds"].items()
    ])
    keys = ("map_id", "seed", "traffic_count", "asphalt_mu", "score", "route_completion_pct", "collision",
            "min_ttc_s", "rms_lat_jerk_mps3", "rms_lon_jerk_mps3", "solver_emerg_count", "termination_reason")
    episodes = table(keys, ([episode[key] for key in keys] for episode in evaluation["episodes"]))
    failures = "".join(f"<li>{cell(failure)}</li>" for failure in evaluation["failures"])
    return f"""<!doctype html>
<html lang="zh-CN">
<head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{cell(name)} {cell(version)} | 闭环评测</title></head>
<body>
<h1>{cell(name)} {cell(version)} | 闭环评测</h1>
<p>{cell(evaluation["suite"])} / {cell(evaluation["vehicle_id"])} / {cell(evaluation["status"])}</p>
<h2>1. 验收指标</h2>
{metrics}
<ol>{failures}</ol>
<h2>2. 场景与种子</h2>
{episodes}
<p>TTC 为各回合最小值。无冲突时记录 99 s。Jerk 按 20 Hz 取样，汇总报告各回合 RMS 的最大值。</p>
</body>
</html>
"""


def _check_catalog(root: Path, key: str) -> StrategyCatalog:
    catalog = StrategyCatalog(published_dir=root)
    catalog.refresh()
    entry = catalog.strategies[key]
    if not entry.compatible or entry.folder.resolve() != (root / key).resolve():
        raise ValueError(f"发布包未通过 Game 目录校验：{entry.incompatible_reason}")
    return catalog


def _excluded_seeds(exp: dict, meta: dict, root: Path) -> set[int]:
    excluded = set()
    visited = set()

    def add(experiment, checkpoint, lab):
        key = (lab.resolve(), experiment["exp_id"])
        if key in visited:
            return
        visited.add(key)
        seed, cfg = experiment["seed"], experiment["hyperparams"]
        # SB3 首次 reset 用 VecEnv.seed 的 seed + 下标，后续回合由环境在 [0, 10000) 采样。
        excluded.update(seed + index for index in range(cfg.get("n_envs", 1)))
        excluded.update(cfg.get("parent_training_seeds", ()))
        if experiment["algorithm"] == "ES":
            excluded.update(seed + gen * 17 for gen in range(cfg["generations"]))
        lineage = checkpoint["lineage"]
        datasets = checkpoint["metrics"].get("datasets", [])
        if lineage["dataset_id"] is not None and ((lab / "datasets" / lineage["dataset_id"]).is_dir() or not
                                                  (lineage["parent_checkpoint"] or lineage["parent_strategy_id"])):
            datasets = [lineage["dataset_id"], *datasets]
        for dataset_id in set(datasets):
            data = lab_registry.read_json(lab / "datasets" / lab_registry.checked_id(dataset_id) / "dataset.json",
                                          lab_registry.DATASET_SCHEMA)
            excluded.update(data.get("seeds", ()))
        if lineage["parent_checkpoint"] is not None:
            parent = Path(lineage["parent_checkpoint"])
            parent_meta = lab_registry.load_checkpoint_meta(parent)
            parent_lab = parent.parents[2]
            add(lab_registry.load_experiment(parent_meta["exp_id"], root=parent_lab), parent_meta, parent_lab)

    add(exp, meta, root)
    return excluded


def publish_strategy(*, strategy_id: str, display_name: str, version: str, checkpoint: Path | None = None,
                     experiment: Path | None = None, target_dir: Path | None = None, builtin: bool = False,
                     eval_suite=FLAGSHIP_EVAL_SUITE, allow_unvalidated: bool = False,
                     allow_custom_suite: bool = False) -> Path:
    if (checkpoint is None) == (experiment is None):
        raise ValueError("须指定一个 checkpoint 或 experiment")
    if builtin and target_dir is not None:
        raise ValueError("--builtin 与 --target-dir 不能同时指定")
    if not display_name.strip() or not version.strip():
        raise ValueError("策略名称和版本须填写")
    if any(chr(code) in display_name + version for code in (0x2022, 0x25CF, 0x25AA)):
        raise ValueError("策略名称和版本含不支持的字符")
    key = lab_registry.checked_id(strategy_id)
    if key == "none":
        raise ValueError("none 为人工驾驶保留编号")
    folder = Path(checkpoint).resolve() if checkpoint is not None else lab_registry.latest_checkpoint(Path(experiment).resolve())
    meta = lab_registry.load_checkpoint_meta(folder)
    root = folder.parents[2]
    exp = lab_registry.load_experiment(meta["exp_id"], root=root)
    obs_contract, action_contract = meta["obs_contract"], meta["action_contract"]
    if obs_contract not in OBS_DIMS or action_contract not in ("direct-2d-v1", "residual-frenet-2d-v1"):
        raise ValueError(f"Game 不支持此训练契约：{obs_contract} / {action_contract}")
    if "weights.npz" not in meta["files"]:
        raise ValueError(f"检查点无纯 NumPy actor：{folder}")
    actor, _ = NumpyMLPModel.load_npz(folder / "weights.npz")
    if actor.obs_mean is None and actor.obs_std is None:
        actor.obs_mean = np.zeros(actor.w1.shape[1], dtype=np.float32)
        actor.obs_std = np.ones(actor.w1.shape[1], dtype=np.float32)
    else:
        actor.obs_mean = np.asarray(actor.obs_mean, dtype=np.float32)
        actor.obs_std = np.asarray(actor.obs_std, dtype=np.float32)

    archive = root / "published" / key
    if target_dir is None:
        target_root = resource_root() / "assets/game/driving-systems" if builtin else user_data() / "driving-systems"
        target = target_root / key
    else:
        target = Path(target_dir).resolve()
        if target.name != key:
            target = target / key
    destinations = tuple(dict.fromkeys((archive.resolve(), target.resolve())))
    for dest in destinations:
        if dest.exists():
            raise FileExistsError(f"已存在同 ID 策略包：{dest}")

    archive.parent.mkdir(parents=True, exist_ok=True)
    excluded_seeds = _excluded_seeds(exp, meta, root)
    with ExitStack() as staging:
        work = Path(staging.enter_context(TemporaryDirectory(prefix=".publish-", dir=archive.parent)))
        pending = work / key
        weights = pending / "weights.npz"
        actor.save_npz(weights, {"obs_dim": actor.w1.shape[1], "observation_contract": obs_contract})
        residual = action_contract == "residual-frenet-2d-v1"
        lineage = dict(meta["lineage"], experiment_id=exp["exp_id"], checkpoint=folder.name,
                       git_commit=exp["git_commit"], checkpoint_sha256=meta["weights_sha256"],
                       training_seeds=sorted(excluded_seeds))
        manifest = {
            "schema": SCHEMA, "id": key, "display_name": display_name, "version": version,
            "algorithm": meta["algorithm"], "runtime_format": "numpy_mlp_v1",
            "observation_contract": obs_contract, "obs_dim": OBS_DIMS[obs_contract],
            "action_contract": action_contract, "action_dim": 2,
            "hidden_sizes": [len(actor.b1), len(actor.b2)], "weights_file": weights.name,
            "weights_sha256": lab_registry.digest(weights), "lineage": lineage,
            "supported_vehicles": ["*"], "supported_maps": ["*"],
            "requires_planner": "frenet_lattice" if residual else "none",
            "compatible_trackers": ["mpc"] if residual else [],
        }
        lab_registry.write_json(pending / "strategy.json", manifest)
        catalog = _check_catalog(work, key)
        evaluation = evaluate_published_strategy(
            catalog,
            key,
            suite=eval_suite,
            excluded_seeds=excluded_seeds,
            require_full_coverage=not (allow_unvalidated or allow_custom_suite),
        )
        if evaluation["status"] != "validated" and not allow_unvalidated:
            raise ValueError("闭环评测未通过，发布已拒绝：" + "；".join(evaluation["failures"]))
        if not evaluation.get("full_publish_coverage", False):
            # 仅覆盖部分地图或工况的诊断套件不得宣称支持全图全车
            manifest["supported_maps"] = list(evaluation.get("validated_maps", [])) or sorted(
                {ep["map_id"] for ep in evaluation["episodes"]}
            )
            manifest["supported_vehicles"] = [evaluation["vehicle_id"]]
        manifest["evaluation"] = {k: evaluation[k] for k in (
            "status", "suite", "vehicle_id", "full_publish_coverage", "failures", *PUBLISH_EVAL_THRESHOLDS
        )}
        manifest["eval_summary"] = f'{evaluation["status"]} / {evaluation["mean_score"]:.1f}/100'
        lab_registry.write_json(pending / "eval_summary.json", evaluation)
        lab_registry.write_json(pending / "strategy.json", manifest)
        (pending / "report.html").write_text(_report(display_name, version, evaluation), encoding="utf-8")

        ready = []
        for destination in destinations:
            destination.parent.mkdir(parents=True, exist_ok=True)
            temp = Path(staging.enter_context(TemporaryDirectory(prefix=".publish-", dir=destination.parent))) / key
            copytree(pending, temp)
            ready.append((temp, destination))
        activated = []
        try:
            for temp, destination in ready:
                temp.rename(destination)
                activated.append((temp, destination))
                _check_catalog(destination.parent, key)
        except (OSError, ValueError):
            for temp, destination in reversed(activated):
                destination.rename(temp)
            raise
    return target


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--checkpoint", type=Path)
    source.add_argument("--experiment", type=Path)
    parser.add_argument("--strategy-id", required=True)
    parser.add_argument("--display-name", required=True)
    parser.add_argument("--version", required=True)
    target = parser.add_mutually_exclusive_group()
    target.add_argument("--target-dir", type=Path, help="策略目录或包含策略的发布根目录")
    target.add_argument("--builtin", action="store_true")
    parser.add_argument("--eval-suite", default=FLAGSHIP_EVAL_SUITE, help="旗舰套件名称或套件 JSON 路径")
    parser.add_argument("--allow-unvalidated", action="store_true")
    try:
        print(publish_strategy(**vars(parser.parse_args())))
    except (KeyError, OSError, TypeError, ValueError) as exc:
        parser.exit(2, f"{exc}\n")


if __name__ == "__main__":
    main()
