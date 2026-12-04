"""CoastalDrive 智驾 SIL 多核并行基准评测 CLI。

示例：
  .venv\\Scripts\\python.exe tools/ads/run_benchmark.py --agents frenet_mpc,frenet_pp,rule --sensor ideal
  .venv\\Scripts\\python.exe tools/ads/run_benchmark.py --agents frenet_mpc,frenet_pp --sensor realistic --export-lab
"""

from __future__ import annotations

import argparse
import sys
from datetime import UTC, datetime
from pathlib import Path

# Windows 下启用 --sb3-model 时需先加载 PyTorch，再加载 C++20 fast_game_engine.dll
if "--sb3-model" in sys.argv:
    try:
        import torch as _preload_torch  # noqa: F401
    except ImportError:
        pass

REPO_ROOT = Path(__file__).resolve().parents[2]
SRC_DIR = REPO_ROOT / "src"
for p in (REPO_ROOT, SRC_DIR):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from ads.controllers.mpc import LateralMPCController
from ads.controllers.pure_pursuit import PurePursuitTracker
from ads.evaluator import run_benchmark_suite
from ads.gym_env import LearnedPolicyADAgent
from ads.perception import SensorConfig
from ads.scenario import load_scenario_catalog
from ads.stack import DomainAdaptiveModularAgent, RuleBaselineAdapter


def build_agent_factory(key: str):
    k = key.strip().lower()
    if k == "frenet_mpc":
        return lambda: DomainAdaptiveModularAgent(LateralMPCController(), name="Frenet+HybridA*+MPC")
    if k == "frenet_pp":
        return lambda: DomainAdaptiveModularAgent(PurePursuitTracker(), name="Frenet+HybridA*+PurePursuit")
    if k == "rule":
        return lambda: RuleBaselineAdapter()
    raise ValueError(f"未知内置算法：{key!r}，可选 frenet_mpc / frenet_pp / rule")


def main() -> None:
    parser = argparse.ArgumentParser(description="CoastalDrive 智驾 SIL 多核并行基准评测")
    parser.add_argument("--scenarios", default="all", help="逗号分隔场景 ID 或 all")
    parser.add_argument("--agents", default="frenet_mpc,frenet_pp,rule", help="逗号分隔算法键")
    parser.add_argument("--sb3-model", default="", help="可选：额外接入评测的 SB3 模型 .zip 路径")
    parser.add_argument("--numpy-model", default="", help="可选：额外接入评测的纯 NumPy 权重 .npz 路径")
    parser.add_argument("--obs-mode", choices=("vector", "lidar", "bev"), default="vector")
    parser.add_argument("--action-mode", choices=("direct", "residual_frenet", "high_level"), default="residual_frenet")
    parser.add_argument("--sensor", choices=("ideal", "realistic"), default="ideal", help="传感器模式")
    parser.add_argument("--latency-steps", type=int, default=2, help="realistic 模式感知延迟步数（每步 50 ms）")
    parser.add_argument("--workers", type=int, default=8, help="并行工作线程数")
    parser.add_argument("--export-lab", action="store_true", help="同时导出 120 Hz 试验台可载入 LabRecord")
    parser.add_argument("--output", default="", help="输出目录（默认 logs/ads-bench/<stamp>）")
    args = parser.parse_args()

    catalog = load_scenario_catalog()
    if args.scenarios.strip().lower() == "all":
        scenarios = list(catalog.values())
    else:
        ids = [s.strip() for s in args.scenarios.split(",") if s.strip()]
        scenarios = [catalog[sid] for sid in ids]

    factories = {k.strip(): build_agent_factory(k) for k in args.agents.split(",") if k.strip()}
    if args.sb3_model:
        from stable_baselines3 import PPO, SAC, TD3

        mpath = Path(args.sb3_model)
        loader = SAC if "sac" in mpath.stem.lower() else (TD3 if "td3" in mpath.stem.lower() else PPO)
        sb3_model = loader.load(str(mpath), device="cpu")
        factories["sb3_policy"] = lambda m=sb3_model: LearnedPolicyADAgent(
            m,
            name=f"SB3-{mpath.stem}",
            obs_mode=args.obs_mode,
            action_mode=args.action_mode,
        )
    if args.numpy_model:
        from tools.ads.train_ads_rl import NumpyMLPModel

        npath = Path(args.numpy_model)
        np_model, _meta = NumpyMLPModel.load_npz(npath)
        factories["numpy_policy"] = lambda m=np_model: LearnedPolicyADAgent(
            m,
            name=f"NumPy-{npath.stem}",
            obs_mode=args.obs_mode,
            action_mode=args.action_mode,
        )
    s_cfg = SensorConfig(
        mode=args.sensor,
        latency_steps=args.latency_steps if args.sensor == "realistic" else 0,
        enable_lidar=(args.obs_mode == "lidar" and bool(args.sb3_model or args.numpy_model)),
        enable_bev=(args.obs_mode == "bev" and bool(args.sb3_model or args.numpy_model)),
    )
    stamp = datetime.now(tz=UTC).strftime("%Y%m%d-%H%M%S")
    out_dir = Path(args.output) if args.output else (REPO_ROOT / "logs" / "ads-bench" / f"bench-{args.sensor}-{stamp}")

    summary = run_benchmark_suite(
        scenarios,
        factories,
        sensor_config=s_cfg,
        output_dir=out_dir,
        workers=args.workers,
        export_lab=args.export_lab,
    )
    print(f"Benchmark complete -> {out_dir}")
    for row in summary["leaderboard"]:
        print(
            f"  {row['agent']:28s} pass={row['pass_rate_pct']:5.1f}% ({row['passed']}/{row['total']}) "
            f"score={row['mean_score']:5.1f} col={row['total_collisions']} "
            f"v={row['mean_speed_kmh']:5.1f}km/h jerk={row['mean_lat_jerk_p95']:4.2f} "
            f"infer={row['mean_infer_ms']:.3f}ms solver={row['solver_issues']}"
        )


if __name__ == "__main__":
    main()
