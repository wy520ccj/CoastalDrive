"""CoastalDrive 自动化对抗场景挖坑器（Adversarial Corner-Case Finder）。

对任意智驾算法（Frenet+ST+MPC / PurePursuit / Rule / 训练好的 SB3 模型）在合法物理参数空间
（触发时机、路面附着、侧向横风、交通种子与感知延迟）中执行两轮多线程进化搜索，自动挖掘导致碰撞、
极小 TTC 或失稳的高危 Corner Cases，并一键导出为可复现的标准 ScenarioSpec JSON 供回归与对抗训练闭环。
"""

from __future__ import annotations

import argparse
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, replace
from datetime import UTC, datetime
from pathlib import Path

if "--sb3-model" in sys.argv:
    try:
        import torch as _preload_torch  # noqa: F401
    except ImportError:
        pass

import numpy as np

REPO_ROOT = Path(__file__).resolve().parents[2]
SRC_DIR = REPO_ROOT / "src"
for _p in (REPO_ROOT, SRC_DIR):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from ads.controllers.mpc import LateralMPCController
from ads.controllers.pure_pursuit import PurePursuitTracker
from ads.evaluator import EpisodeMetrics, run_episode
from ads.gym_env import LearnedPolicyADAgent
from ads.perception import SensorConfig
from ads.scenario import ActorTriggerDef, ScenarioSpec, load_scenario_catalog
from ads.stack import DomainAdaptiveModularAgent, RuleBaselineAdapter


def _mutate_spec(
    base: ScenarioSpec,
    rng: np.random.Generator,
    center: dict | None = None,
    scale: float = 1.0,
) -> tuple[ScenarioSpec, SensorConfig, dict]:
    """在合法物理边界内对场景与传感器参数采样或围绕高危中心点微扰。"""
    if center is None:
        seed = int(rng.integers(100, 9999))
        mu = float(np.round(rng.uniform(max(0.42, base.asphalt_mu - 0.35), min(1.0, base.asphalt_mu + 0.05)), 2))
        wind_x = float(np.round(rng.uniform(-9.0, 9.0), 2))
        trig_shift = float(np.round(rng.uniform(-35.0, 35.0), 1))
        trig_param_scale = float(np.round(rng.uniform(0.85, 1.15), 2))
        lat_steps = int(rng.choice([0, 1, 2, 3]))
        pos_noise = float(np.round(rng.uniform(0.0, 0.28), 3))
    else:
        seed = int(center["seed"]) if rng.random() < 0.45 else int(rng.integers(100, 9999))
        mu = float(np.round(np.clip(center["asphalt_mu"] + rng.normal(0.0, 0.08 * scale), 0.40, 1.0), 2))
        wind_x = float(np.round(np.clip(center["wind_x"] + rng.normal(0.0, 2.2 * scale), -10.0, 10.0), 2))
        trig_shift = float(np.round(np.clip(center["trig_shift"] + rng.normal(0.0, 10.0 * scale), -45.0, 45.0), 1))
        trig_param_scale = float(np.round(np.clip(center["trig_param_scale"] + rng.normal(0.0, 0.08 * scale), 0.75, 1.25), 2))
        lat_steps = int(np.clip(round(center["latency_steps"] + rng.normal(0.0, 0.8 * scale)), 0, 3))
        pos_noise = float(np.round(np.clip(center["pos_noise_std_m"] + rng.normal(0.0, 0.06 * scale), 0.0, 0.32), 3))

    new_triggers: list[ActorTriggerDef] = []
    for tr in base.triggers:
        if tr.trigger_kind == "ego_s_reach":
            val = max(35.0, tr.trigger_value + trig_shift)
        else:
            val = tr.trigger_value
        new_triggers.append(
            replace(
                tr,
                trigger_value=round(val, 1),
                action_param=round(float(np.clip(tr.action_param * trig_param_scale, 0.35, 1.0)), 2),
            )
        )

    mut_spec = replace(
        base,
        seed=seed,
        asphalt_mu=mu,
        wind=(wind_x, 0.0, 0.0),
        triggers=tuple(new_triggers),
    )
    s_cfg = SensorConfig(
        mode="realistic" if (lat_steps > 0 or pos_noise > 0.01) else "ideal",
        latency_steps=lat_steps,
        pos_noise_std_m=pos_noise,
        vel_noise_std_mps=round(pos_noise * 1.4, 3),
        enable_occlusion=(lat_steps > 0 or pos_noise > 0.01),
    )
    params = {
        "seed": seed,
        "asphalt_mu": mu,
        "wind_x": wind_x,
        "trig_shift": trig_shift,
        "trig_param_scale": trig_param_scale,
        "latency_steps": lat_steps,
        "pos_noise_std_m": pos_noise,
    }
    return mut_spec, s_cfg, params


def _severity_score(ep: EpisodeMetrics) -> float:
    """对抗危险度目标函数：越高表示该参数组合越能暴露算法薄弱环节。"""
    score = 0.0
    if ep.collisions > 0:
        score += 120.0
    if ep.red_light_violation:
        score += 70.0
    if not ep.goal_reached:
        score += 45.0
    score += min(35.0, 12.0 / max(0.20, ep.min_ttc_s))
    score += min(25.0, 2.0 * ep.lat_jerk_p95)
    score += min(20.0, 6.0 * ep.offroad_seconds)
    score += 20.0 * (ep.solver_emergency_count > 0)
    return round(score, 2)


def _spec_to_export_dict(spec: ScenarioSpec, new_id: str, note: str) -> dict:
    d = asdict(spec)
    d["id"] = new_id
    d["name"] = f"对抗挖掘高危用例：{spec.name}"
    d["description"] = note
    d["wind"] = list(spec.wind)
    d["lane_centers"] = list(spec.lane_centers)
    d["solid_line_s_ranges"] = [list(r) for r in spec.solid_line_s_ranges]
    return d


def find_corner_cases(
    base_spec: ScenarioSpec,
    agent_factory,
    *,
    trials: int = 24,
    top_k: int = 3,
    workers: int = 6,
    seed: int = 2026,
    output_dir: Path | None = None,
    export_scenarios_dir: Path | None = None,
) -> list[dict]:
    """执行两轮进化对抗搜索并返回按危险度降序排列的 Top-K 高危用例。"""
    rng = np.random.default_rng(seed)
    n_explore = max(4, trials // 2)
    n_refine = max(0, trials - n_explore)

    def _eval_cand(item: tuple[int, ScenarioSpec, SensorConfig, dict]) -> dict:
        idx, sp, scfg, params = item
        ep = run_episode(sp, agent_factory(), sensor_config=scfg, seed=sp.seed)
        return {
            "trial": idx,
            "severity": _severity_score(ep),
            "params": params,
            "spec": sp,
            "metrics": ep.to_summary_dict(),
        }

    round1 = [(i, *_mutate_spec(base_spec, rng)) for i in range(n_explore)]
    with ThreadPoolExecutor(max_workers=max(1, min(workers, len(round1)))) as pool:
        results = list(pool.map(_eval_cand, round1))

    if n_refine > 0:
        results.sort(key=lambda r: -r["severity"])
        elites = results[: max(2, min(4, len(results)))]
        round2 = []
        for j in range(n_refine):
            parent = elites[j % len(elites)]
            round2.append((n_explore + j, *_mutate_spec(base_spec, rng, center=parent["params"], scale=0.65)))
        with ThreadPoolExecutor(max_workers=max(1, min(workers, len(round2)))) as pool:
            results.extend(pool.map(_eval_cand, round2))

    results.sort(key=lambda r: -r["severity"])
    top_hits = results[:top_k]

    if output_dir is not None:
        output_dir.mkdir(parents=True, exist_ok=True)
        summary_rows = [
            {"rank": r_idx + 1, "severity": h["severity"], "params": h["params"], "metrics": h["metrics"]}
            for r_idx, h in enumerate(top_hits)
        ]
        (output_dir / "corner_cases_summary.json").write_text(
            json.dumps(
                {
                    "base_scenario": base_spec.id,
                    "trials": trials,
                    "created_utc": datetime.now(tz=UTC).isoformat(),
                    "top_cases": summary_rows,
                },
                ensure_ascii=False,
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        md_lines = [
            f"# 对抗场景自动挖掘报告（基线场景：`{base_spec.id}`）",
            "",
            f"总搜索轮次：`{trials}` | 导出高危用例数：`{len(top_hits)}`",
            "",
            "| 排名 | 危险度 | 结论 | 碰撞 | 最小 TTC (s) | 横向 Jerk | 附着 μ | 横风 (m/s) | 感知延迟 (ms) | 种子 |",
            "|---:|---:|---|---:|---:|---:|---:|---:|---:|---:|",
        ]
        for r_idx, h in enumerate(top_hits):
            m = h["metrics"]
            p = h["params"]
            md_lines.append(
                f"| #{r_idx + 1} | {h['severity']:.1f} | {m['termination_reason']} | {m['collisions']} | "
                f"{m['min_ttc_s']:.2f} | {m['lat_jerk_p95']:.2f} | {p['asphalt_mu']:.2f} | "
                f"{p['wind_x']:+.1f} | {p['latency_steps'] * 50} | {p['seed']} |"
            )
        (output_dir / "corner_cases_report.md").write_text("\n".join(md_lines) + "\n", encoding="utf-8")

        for r_idx, h in enumerate(top_hits):
            cid = f"adversarial_{base_spec.id}_r{r_idx + 1}"
            note = (
                f"由对抗搜索器自动挖掘（危险度 {h['severity']:.1f}，终止原因 {h['metrics']['termination_reason']}，"
                f"μ={h['params']['asphalt_mu']}，横风={h['params']['wind_x']:+.1f} m/s，延迟={h['params']['latency_steps']*50} ms）。"
            )
            doc = _spec_to_export_dict(h["spec"], cid, note)
            (output_dir / f"{cid}.json").write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            if export_scenarios_dir is not None:
                export_scenarios_dir.mkdir(parents=True, exist_ok=True)
                (export_scenarios_dir / f"{cid}.json").write_text(
                    json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
                )

    return [
        {"rank": r_idx + 1, "severity": h["severity"], "params": h["params"], "metrics": h["metrics"]}
        for r_idx, h in enumerate(top_hits)
    ]


def main() -> None:
    parser = argparse.ArgumentParser(description="CoastalDrive 自动化对抗场景挖坑器（Corner-Case Finder）")
    parser.add_argument("--scenario", default="highway_cutin_dry", help="基础场景 ID")
    parser.add_argument("--agent", choices=("frenet_mpc", "frenet_pp", "rule"), default="frenet_mpc")
    parser.add_argument("--sb3-model", default="", help="可选：针对已训练 SB3 模型挖掘其失效边界")
    parser.add_argument("--obs-mode", choices=("vector", "lidar", "bev"), default="vector")
    parser.add_argument("--action-mode", choices=("direct", "residual_frenet", "high_level"), default="residual_frenet")
    parser.add_argument("--trials", type=int, default=20, help="对抗搜索总试次")
    parser.add_argument("--top-k", type=int, default=3, help="导出最危险的前 K 个场景")
    parser.add_argument("--workers", type=int, default=8, help="多线程并行度")
    parser.add_argument("--seed", type=int, default=2026)
    parser.add_argument("--output", default="", help="输出目录（默认 logs/ads-adversarial/<stamp>）")
    parser.add_argument("--export-to-catalog", action="store_true", help="同时导出至 scenarios/ads/ 供回归与对抗训练")
    args = parser.parse_args()

    catalog = load_scenario_catalog()
    base = catalog[args.scenario]

    if args.sb3_model:
        from stable_baselines3 import PPO, SAC, TD3

        mpath = Path(args.sb3_model)
        loader = SAC if "sac" in mpath.stem.lower() else (TD3 if "td3" in mpath.stem.lower() else PPO)
        model = loader.load(str(mpath), device="cpu")
        factory = lambda: LearnedPolicyADAgent(model, name=f"SB3-{mpath.stem}", obs_mode=args.obs_mode, action_mode=args.action_mode)
    elif args.agent == "frenet_pp":
        factory = lambda: DomainAdaptiveModularAgent(PurePursuitTracker(), name="Frenet+HybridA*+PurePursuit")
    elif args.agent == "rule":
        factory = lambda: RuleBaselineAdapter()
    else:
        factory = lambda: DomainAdaptiveModularAgent(LateralMPCController(), name="Frenet+HybridA*+MPC")

    stamp = datetime.now(tz=UTC).strftime("%Y%m%d-%H%M%S")
    out_dir = Path(args.output) if args.output else (REPO_ROOT / "logs" / "ads-adversarial" / f"{base.id}-{stamp}")
    export_dir = (REPO_ROOT / "scenarios" / "ads") if args.export_to_catalog else None

    hits = find_corner_cases(
        base,
        factory,
        trials=args.trials,
        top_k=args.top_k,
        workers=args.workers,
        seed=args.seed,
        output_dir=out_dir,
        export_scenarios_dir=export_dir,
    )
    print(f"Adversarial search complete -> {out_dir}")
    for h in hits:
        m = h["metrics"]
        p = h["params"]
        print(
            f"  #{h['rank']} severity={h['severity']:5.1f} col={m['collisions']} ttc={m['min_ttc_s']:.2f}s "
            f"mu={p['asphalt_mu']} wind={p['wind_x']:+.1f} lat={p['latency_steps']*50}ms reason={m['termination_reason']}"
        )


if __name__ == "__main__":
    main()
