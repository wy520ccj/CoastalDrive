"""通过分级课程训练 BC、DAgger 与 PPO，按留出验证保存最佳权重。"""

from __future__ import annotations

import argparse
import json
import math
import sys
import time
from dataclasses import asdict
from datetime import UTC, datetime
from itertools import cycle
from pathlib import Path

import numpy as np

REPO_ROOT = Path(__file__).resolve().parents[2]
SRC_DIR = REPO_ROOT / "src"
for path in (REPO_ROOT, SRC_DIR):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from ai.observation import OBS_DIM
from ai.policy_runtime import MLPPolicyRuntime, save_mlp_weights
from ai.ppo_training import PPOUpdates, _Adam, _init_mlp, _mlp_backward, _mlp_forward_cache
from ai.rule_policy import RuleBaselinePolicy
from tools.ai.highway_scenarios import CURRICULUM, SEED_SPLITS, evaluate, validation_key


def _collect_dataset(
    train_seeds: list[int],
    rng: np.random.Generator,
    *,
    student: MLPPolicyRuntime | None = None,
    student_fraction: float = 0.0,
    max_ep_steps: int = 2400,
) -> tuple[np.ndarray, np.ndarray]:
    """按课程采样，DAgger 由规则老师标注学生实际遇到的状态。"""
    observations = []
    actions = []
    for scenario in CURRICULUM:
        env = scenario.environment(max_steps=max_ep_steps)
        teacher = RuleBaselinePolicy(vehicle_config=env.vehicle_config)
        try:
            for seed in train_seeds:
                obs, _ = env.reset(seed=seed)
                teacher.reset()
                for step in range(max_ep_steps):
                    expert_action, _ = teacher.predict(obs)
                    observations.append(obs)
                    actions.append(expert_action)
                    action = expert_action.copy()
                    if student is not None and rng.random() < student_fraction:
                        action, _ = student.predict(obs)
                    if step > 40 and rng.random() < 0.15:
                        action[0] = np.clip(action[0] + rng.normal(0.0, 0.035), -1.0, 1.0)
                    obs, _, terminated, truncated, _ = env.step(action)
                    if terminated or truncated:
                        break
        finally:
            env.close()
    return np.asarray(observations), np.asarray(actions)


def _runtime(params: dict[str, np.ndarray], mean: np.ndarray, std: np.ndarray) -> MLPPolicyRuntime:
    return MLPPolicyRuntime(**params, obs_mean=mean, obs_std=std)


def _train_bc_epochs(
    policy: dict[str, np.ndarray],
    opt: _Adam,
    Xn: np.ndarray,
    Y: np.ndarray,
    rng: np.random.Generator,
    *,
    epochs: int,
    base_lr: float,
    batch_size: int = 256,
) -> float:
    n = len(Xn)
    weights = np.array([3.0, 1.0], dtype=np.float32)
    last_loss = 0.0
    for epoch in range(epochs):
        opt.lr = base_lr * (0.2 + 0.8 * 0.5 * (1.0 + math.cos(math.pi * epoch / max(1, epochs))))
        perm = rng.permutation(n)
        epoch_loss = 0.0
        batches = 0
        for start in range(0, n, batch_size):
            idx = perm[start : start + batch_size]
            xb = Xn[idx]
            yb = Y[idx]
            pred, cache = _mlp_forward_cache(xb, policy, tanh_out=True)
            diff = pred - yb
            loss = float(np.mean((diff * diff) * weights))
            d_out = (2.0 / len(xb)) * diff * weights
            grads = _mlp_backward(d_out, cache, policy, tanh_out=True)
            opt.step(policy, grads)
            epoch_loss += loss
            batches += 1
        last_loss = epoch_loss / max(1, batches)
    return last_loss


def train_numpy_bc_ppo(
    *,
    train_seeds: list[int],
    val_seeds: list[int],
    bc_epochs: int = 26,
    dagger_rounds: int = 2,
    ppo_iters: int = 8,
    ppo_steps_per_iter: int = 2048,
    seed: int = 42,
    out_npz: Path,
    out_json: Path,
    warm_start: Path | None = None,
) -> dict:
    if not train_seeds or not set(train_seeds) <= set(SEED_SPLITS["train"]):
        raise ValueError("训练种子必须属于 0–99")
    if not val_seeds or not set(val_seeds) <= set(SEED_SPLITS["val"]):
        raise ValueError("验证种子必须属于 100–119")

    started = time.perf_counter()
    rng = np.random.default_rng(seed)
    if warm_start is None or bc_epochs or dagger_rounds:
        print("采集四级课程的规则示范...", flush=True)
        X, Y = _collect_dataset(train_seeds, rng)
    else:
        X, Y = np.empty((0, OBS_DIM), dtype=np.float32), np.empty((0, 2), dtype=np.float32)
    if warm_start is None:
        obs_mean = np.mean(X, axis=0).astype(np.float32)
        obs_std = np.maximum(np.std(X, axis=0), 0.25).astype(np.float32)
        policy = _init_mlp(OBS_DIM, 96, 96, 2, rng)
    else:
        weights = MLPPolicyRuntime.from_npz(warm_start)
        obs_mean = weights.obs_mean if weights.obs_mean is not None else np.zeros(OBS_DIM, dtype=np.float32)
        obs_std = weights.obs_std if weights.obs_std is not None else np.ones(OBS_DIM, dtype=np.float32)
        policy = {key: getattr(weights, key).copy() for key in ("W0", "b0", "W1", "b1", "W2", "b2")}

    metadata = {
        "name": out_npz.stem,
        "algorithm": "numpy_bc_dagger_ppo",
        "created_at": datetime.now(UTC).isoformat(),
        "obs_dim": OBS_DIM,
        "hidden_sizes": [policy["W0"].shape[1], policy["W1"].shape[1]],
        "action_dim": 2,
        "seed": seed,
        "train_seeds": train_seeds,
        "val_seeds": val_seeds,
        "curriculum": [asdict(scenario) for scenario in CURRICULUM],
        "bc_epochs": bc_epochs,
        "dagger_rounds": dagger_rounds,
        "ppo_iters": ppo_iters,
        "ppo_steps": ppo_steps_per_iter,
        "warm_start": str(warm_start) if warm_start else None,
        "expert_samples": len(X),
        "history": [],
    }
    best_params: dict[str, np.ndarray] = {}
    best_key = None

    def validate(stage: str, **training_metrics) -> None:
        nonlocal best_key, best_params
        runtime = _runtime(policy, obs_mean, obs_std)
        scores = {scenario.name: evaluate(runtime, scenario, val_seeds) for scenario in CURRICULUM}
        # 推理耗时仅用于离线报告，训练履历保留可复现的指标。
        for result in scores.values():
            del result["mean_infer_ms"]
        trial = {"stage": stage, "validation": scores, **training_metrics}
        metadata["history"].append(trial)
        key = validation_key(scores)
        if best_key is None or key > best_key:
            best_key = key
            best_params = {k: v.copy() for k, v in policy.items()}
            metadata["selected_stage"] = stage
            metadata["selected_val"] = scores
            save_mlp_weights(out_npz, {**best_params, "obs_mean": obs_mean, "obs_std": obs_std}, metadata)
        results = " | ".join(f"{name}: {m['finished_count']}/{m['seeds']}，碰撞 {m['total_collisions']}"
                             for name, m in scores.items())
        print(f"{stage} 留出验证 | {results}", flush=True)

    if warm_start is not None:
        validate("warm-start")
    opt_bc = _Adam(policy, lr=3e-3)
    if bc_epochs:
        Xn = np.clip((X - obs_mean) / obs_std, -4.0, 4.0)
        loss = _train_bc_epochs(policy, opt_bc, Xn, Y, rng, epochs=bc_epochs, base_lr=3e-3)
        validate("bc", mse=loss)

    for dr in range(dagger_rounds):
        subset = rng.permutation(train_seeds)[: min(len(train_seeds), 6)].tolist()
        fraction = 0.55 + 0.35 * (dr + 1) / dagger_rounds
        dx, dy = _collect_dataset(subset, rng, student=_runtime(policy, obs_mean, obs_std), student_fraction=fraction)
        X = np.concatenate([X, dx], axis=0)
        Y = np.concatenate([Y, dy], axis=0)
        metadata["expert_samples"] = len(X)
        Xn = np.clip((X - obs_mean) / obs_std, -4.0, 4.0)
        loss = _train_bc_epochs(policy, opt_bc, Xn, Y, rng, epochs=16, base_lr=1.5e-3)
        validate(f"dagger-{dr + 1}", mse=loss, student_fraction=fraction, episode_seeds=subset)

    policy = {k: v.copy() for k, v in best_params.items()}
    ppo = PPOUpdates(policy, obs_mean, obs_std, rng, learning_rate=8e-5)

    env = None
    active_scenario = None
    try:
        for it in range(ppo_iters):
            scenario = CURRICULUM[it * len(CURRICULUM) // ppo_iters]
            if scenario != active_scenario:
                if env is not None:
                    env.close()
                active_scenario = scenario
                env = scenario.environment()
                episode_seeds = cycle(map(int, rng.permutation(train_seeds)))
                obs, _ = env.reset(seed=next(episode_seeds))
            obs, terminal_reasons = ppo.update(
                env, obs, episode_seeds, ppo_steps_per_iter,
            )
            validate(f"ppo-{it + 1}", scenario=scenario.name, terminal_reasons=terminal_reasons)
    finally:
        if env is not None:
            env.close()

    metadata["elapsed_s"] = round(time.perf_counter() - started, 2)
    payload = {**best_params, "obs_mean": obs_mean, "obs_std": obs_std}
    save_mlp_weights(out_npz, payload, metadata=metadata)
    metadata["weights_bytes"] = out_npz.stat().st_size
    out_json.write_text(json.dumps(metadata, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"最佳策略 {metadata['selected_stage']} 已导出到 {out_npz}，用时 {metadata['elapsed_s']:.1f}s")
    return metadata


def main() -> int:
    parser = argparse.ArgumentParser(description="训练 CoastalDrive 高速驾驶策略并导出纯 NumPy 权重")
    parser.add_argument("--train-seeds", type=int, default=12, help="训练种子数（从 0 开始）")
    parser.add_argument("--val-seeds", type=int, default=3, help="验证种子数（从 100 开始）")
    parser.add_argument("--bc-epochs", type=int, default=26)
    parser.add_argument("--dagger-rounds", type=int, default=2)
    parser.add_argument("--ppo-iters", type=int, default=8, help="PPO 总轮数，0 跳过或至少一轮覆盖每级课程")
    parser.add_argument("--ppo-steps", type=int, default=2048)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--warm-start", type=Path, help="读取已有 NumPy 权重，重新初始化优化器")
    parser.add_argument("--out", type=Path, help="新候选权重文件，默认写入专用日志目录")
    args = parser.parse_args()

    if not 1 <= args.train_seeds <= len(SEED_SPLITS["train"]) or not 1 <= args.val_seeds <= len(SEED_SPLITS["val"]):
        parser.error("训练种子数应为 1–100，验证种子数应为 1–20")
    if args.bc_epochs < 0 or args.dagger_rounds < 0 or args.ppo_steps < 2:
        parser.error("BC 轮数和 DAgger 轮数应非负，PPO 采样步数至少为 2")
    if args.ppo_iters != 0 and args.ppo_iters < len(CURRICULUM):
        parser.error("PPO 总轮数应为 0 或至少为课程关数（4）")
    if args.bc_epochs == 0 and args.warm_start is None:
        parser.error("跳过 BC 时需要通过 --warm-start 提供已有策略")

    stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S-%f")
    out_npz = args.out or REPO_ROOT / "logs" / "ai-training" / stamp / "policy.npz"
    out_json = out_npz.with_suffix(".json")
    if out_npz.suffix.lower() != ".npz" or out_npz.exists() or out_json.exists():
        parser.error("--out 需指向新的 .npz 文件")

    train_numpy_bc_ppo(
        train_seeds=list(SEED_SPLITS["train"][:args.train_seeds]),
        val_seeds=list(SEED_SPLITS["val"][:args.val_seeds]),
        bc_epochs=args.bc_epochs,
        dagger_rounds=args.dagger_rounds,
        ppo_iters=args.ppo_iters,
        ppo_steps_per_iter=args.ppo_steps,
        seed=args.seed,
        out_npz=out_npz,
        out_json=out_json,
        warm_start=args.warm_start,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
