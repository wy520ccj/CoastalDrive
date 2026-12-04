"""CoastalDrive 未见种子公平评估、跨车型零微调泛化与 120 Hz 遥测 V&V 复盘脚本。

输出：
  <output>/summary.json
  <output>/report.md
  logs/ai-env-01/telemetry/{rule,ppo}_seed200/  （标准 LabRecord 120 Hz 实驾遥测）
"""

from __future__ import annotations

import argparse
import json
import math
import sys
import time
from pathlib import Path

import numpy as np

REPO_ROOT = Path(__file__).resolve().parents[2]
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from ai.highway_env import CoastalHighwayEnv, action_to_control
from ai.policy_runtime import DEFAULT_AI_WEIGHTS_REL, MLPPolicyRuntime
from ai.rule_policy import RuleBaselinePolicy
from game_fast_backend import FastGameSimulation
from lab_records import load_record
from ue5_telemetry import UE5TelemetryRecorder
from vehicle_designs import vehicle_design
from vehicle_state import FIXED_DT
from vv_metrics import compare_record_waveforms


def _eval_policy_on_seeds(
    policy,
    *,
    seeds: list[int],
    traffic_count: int,
    vehicle_config,
    target_distance_m: float = 5000.0,
) -> dict:
    env = CoastalHighwayEnv(
        mode="highway" if traffic_count > 0 else "track",
        traffic_count=traffic_count,
        target_distance_m=target_distance_m,
        max_steps=4400,
        vehicle_config=vehicle_config,
    )
    finished = 0
    total_km = 0.0
    total_collisions = 0
    speeds_kmh: list[float] = []
    ay_abs: list[float] = []
    steer_deltas: list[float] = []
    solver_fails = 0
    solver_emerg = 0
    infer_ms: list[float] = []
    per_seed: list[dict] = []

    try:
        for sd in seeds:
            obs, _ = env.reset(seed=sd)
            if hasattr(policy, "reset"):
                policy.reset()
            prev_steer = 0.0
            ep_speeds: list[float] = []
            for _ in range(4400):
                t0 = time.perf_counter()
                act, _ = policy.predict(obs)
                infer_ms.append((time.perf_counter() - t0) * 1000.0)
                steer = float(act[0])
                steer_deltas.append(steer - prev_steer)
                prev_steer = steer
                obs, _, term, trunc, info = env.step(act)
                ep_speeds.append(float(info["speed_kmh"]))
                ay_abs.append(abs(float(info["lateral_acceleration"] if "lateral_acceleration" in info else info["lateral_accel"])))
                if term or trunc:
                    break
            finished += int(info["finished"])
            km = max(1e-3, float(info["progress_m"]) / 1000.0)
            total_km += km
            total_collisions += int(info["collisions"])
            speeds_kmh.extend(ep_speeds)
            diag = info["solver_diagnostics"]
            solver_fails += int(diag["fail_count"])
            solver_emerg += int(diag["emergency_damped_count"])
            per_seed.append(
                {
                    "seed": sd,
                    "progress_m": round(float(info["progress_m"]), 1),
                    "finished": bool(info["finished"]),
                    "collisions": int(info["collisions"]),
                    "avg_speed_kmh": round(float(np.mean(ep_speeds)) if ep_speeds else 0.0, 2),
                    "reason": str(info["termination_reason"]),
                }
            )
    finally:
        env.close()

    return {
        "seeds": len(seeds),
        "completion_rate": round(finished / max(1, len(seeds)), 4),
        "finished_count": finished,
        "collisions_per_km": round(total_collisions / max(total_km, 1e-3), 4),
        "total_collisions": total_collisions,
        "total_km": round(total_km, 2),
        "avg_speed_kmh": round(float(np.mean(speeds_kmh)) if speeds_kmh else 0.0, 2),
        "lateral_accel_p95_mps2": round(float(np.percentile(ay_abs, 95)) if ay_abs else 0.0, 3),
        "steer_jitter_rms": round(float(math.sqrt(np.mean(np.square(steer_deltas)))) if steer_deltas else 0.0, 4),
        "mean_infer_ms": round(float(np.mean(infer_ms)) if infer_ms else 0.0, 4),
        "solver_fail_count": solver_fails,
        "solver_emergency_count": solver_emerg,
        "per_seed": per_seed,
    }


def _record_120hz_telemetry_pair(
    rule_policy: RuleBaselinePolicy,
    ppo_policy: MLPPolicyRuntime,
    *,
    seed: int,
    telemetry_root: Path,
    duration_s: float = 20.0,
) -> dict:
    """在相同未见种子上录制 120 Hz Rule vs PPO 实驾遥测并调用试验台 V&V 波形对比。"""
    telemetry_root.mkdir(parents=True, exist_ok=True)
    record_paths: dict[str, Path] = {}
    ticks = round(duration_s / FIXED_DT)

    for name, pol in (("rule", rule_policy), ("ppo", ppo_policy)):
        sim = FastGameSimulation(seed=seed, track="endless", road_shape="curves", traffic_count=12)
        if hasattr(pol, "reset"):
            pol.reset()
        rec = UE5TelemetryRecorder(
            vehicle_design_id="game-tuned",
            vehicle_name="Game Tuned",
            vehicle_config=sim.config,
            map_id="expressway-curves",
            run_mode="highway",
            control_source=f"ai_{name}",
            controller_profile={"mode": "stock_esc"},
        )
        try:
            ctrl = action_to_control(np.zeros(2, dtype=np.float32))
            for t in range(ticks):
                if t % 6 == 0:
                    from ai.observation import extract_observation_from_raw

                    obs = extract_observation_from_raw(sim._raw, sim.road)
                    act, _ = pol.predict(obs)
                    ctrl = action_to_control(act)
                sim.step(ctrl, FIXED_DT)
                rec.append(sim.snapshot(), sim.last_vehicle_command)
            saved = rec.export(output_root=telemetry_root)
            record_paths[name] = saved
        finally:
            sim.close()

    rec_rule = load_record(record_paths["rule"])
    rec_ppo = load_record(record_paths["ppo"])
    vv = compare_record_waveforms(rec_rule.samples, rec_ppo.samples)
    return {
        "seed": seed,
        "duration_s": duration_s,
        "rule_record": str(record_paths["rule"]),
        "ppo_record": str(record_paths["ppo"]),
        "rule_samples": len(rec_rule.samples),
        "ppo_samples": len(rec_ppo.samples),
        "mean_iso_18571": round(float(vv["mean_iso_18571"]), 4),
        "channels": {
            ch: round(float(metrics["iso_18571"]["score"]), 4)
            for ch, metrics in vv["channels"].items()
        },
    }


def _write_markdown_report(summary: dict, out_md: Path) -> None:
    lines = [
        "# CoastalDrive AI 自动驾驶未见种子评估与跨车型泛化报告",
        "",
        f"权重文件：`{summary['weights_path']}`（纯 NumPy 零 PyTorch 推理）",
        "",
        "## 1. 未见测试种子主对比（12 车弯道高速，目标 5 km）",
        "",
        "| 策略 | 5 km 完赛率 | 每公里碰撞率 | 平均车速 (km/h) | 横向加速度 P95 (m/s^2) | 转向抖动 RMS | 单步推理 (ms) | 求解器异常 |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for label, key in (("Rule 基线 (IDM+MOBIL)", "rule"), ("Neural PPO (纯 NumPy)", "ppo")):
        m = summary["unseen_main"][key]
        lines.append(
            f"| {label} | {m['completion_rate']*100:.0f}% ({m['finished_count']}/{m['seeds']}) | "
            f"{m['collisions_per_km']:.3f} | {m['avg_speed_kmh']:.1f} | {m['lateral_accel_p95_mps2']:.2f} | "
            f"{m['steer_jitter_rms']:.4f} | {m['mean_infer_ms']:.4f} | {m['solver_fail_count'] + m['solver_emergency_count']} |"
        )

    lines.extend(
        [
            "",
            "## 2. 跨车型零微调泛化（12 车弯道高速，未见种子）",
            "",
            "| 车型 | 策略 | 5 km 完赛率 | 每公里碰撞率 | 平均车速 (km/h) | 横向加速度 P95 (m/s^2) |",
            "| --- | --- | ---: | ---: | ---: | ---: |",
        ]
    )
    for car_id, res in summary["cross_vehicle"].items():
        for pol_name in ("rule", "ppo"):
            m = res[pol_name]
            lines.append(
                f"| `{car_id}` | `{pol_name}` | {m['completion_rate']*100:.0f}% ({m['finished_count']}/{m['seeds']}) | "
                f"{m['collisions_per_km']:.3f} | {m['avg_speed_kmh']:.1f} | {m['lateral_accel_p95_mps2']:.2f} |"
            )

    tv = summary["telemetry_vv"]
    lines.extend(
        [
            "",
            "## 3. 120 Hz 实驾遥测回灌试验台 V&V 对比（seed=200）",
            "",
            f"1. Rule 遥测样本数：`{tv['rule_samples']}`（`{tv['rule_record']}`）",
            f"2. PPO 遥测样本数：`{tv['ppo_samples']}`（`{tv['ppo_record']}`）",
            f"3. 波形综合相似度（ISO/TS 18571 风格均值）：`{tv['mean_iso_18571']:.4f}`",
        ]
    )
    out_md.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description="评估 Rule 基线与纯 NumPy PPO 策略")
    parser.add_argument("--split", choices=("unseen", "val"), default="unseen")
    parser.add_argument("--count", type=int, default=10, help="主评估种子数量")
    parser.add_argument("--weights", default=str(REPO_ROOT / DEFAULT_AI_WEIGHTS_REL))
    parser.add_argument("--output", default=str(REPO_ROOT / "logs" / "ai-env-01" / "eval"))
    args = parser.parse_args()

    out_dir = Path(args.output)
    out_dir.mkdir(parents=True, exist_ok=True)
    weights_path = Path(args.weights)

    rule_policy = RuleBaselinePolicy()
    ppo_policy = MLPPolicyRuntime.from_npz(weights_path)

    base_seed = 200 if args.split == "unseen" else 100
    main_seeds = list(range(base_seed, base_seed + args.count))
    cross_seeds = main_seeds[:5]

    default_cfg = vehicle_design("game-tuned").config
    unseen_main = {
        "rule": _eval_policy_on_seeds(rule_policy, seeds=main_seeds, traffic_count=12, vehicle_config=default_cfg),
        "ppo": _eval_policy_on_seeds(ppo_policy, seeds=main_seeds, traffic_count=12, vehicle_config=default_cfg),
    }

    cross_vehicle: dict[str, dict] = {}
    for car_id in ("game-tuned", "gr86-2022-premium-6mt", "subaru-wrx-sti"):
        cfg = vehicle_design(car_id).config
        cross_vehicle[car_id] = {
            "rule": _eval_policy_on_seeds(rule_policy, seeds=cross_seeds, traffic_count=12, vehicle_config=cfg),
            "ppo": _eval_policy_on_seeds(ppo_policy, seeds=cross_seeds, traffic_count=12, vehicle_config=cfg),
        }

    telemetry_vv = _record_120hz_telemetry_pair(
        rule_policy,
        ppo_policy,
        seed=base_seed,
        telemetry_root=REPO_ROOT / "logs" / "ai-env-01" / "telemetry",
    )

    summary = {
        "split": args.split,
        "main_seeds": main_seeds,
        "weights_path": str(weights_path),
        "unseen_main": unseen_main,
        "cross_vehicle": cross_vehicle,
        "telemetry_vv": telemetry_vv,
    }
    (out_dir / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    _write_markdown_report(summary, out_dir / "report.md")

    print(
        f"评估完成 ({args.split}, {len(main_seeds)} seeds):\n"
        f"  Rule: 完赛={unseen_main['rule']['completion_rate']*100:.0f}% 碰撞/km={unseen_main['rule']['collisions_per_km']:.3f} "
        f"均速={unseen_main['rule']['avg_speed_kmh']:.1f}km/h 推理={unseen_main['rule']['mean_infer_ms']:.4f}ms\n"
        f"  PPO : 完赛={unseen_main['ppo']['completion_rate']*100:.0f}% 碰撞/km={unseen_main['ppo']['collisions_per_km']:.3f} "
        f"均速={unseen_main['ppo']['avg_speed_kmh']:.1f}km/h 推理={unseen_main['ppo']['mean_infer_ms']:.4f}ms\n"
        f"  120Hz 遥测 V&V 均值={telemetry_vv['mean_iso_18571']:.4f} | 报告：{out_dir / 'report.md'}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
