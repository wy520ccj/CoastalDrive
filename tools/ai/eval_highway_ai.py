"""CoastalDrive 未见种子公平评估、跨车型零微调泛化与 120 Hz 遥测 V&V 复盘脚本。

输出：
  <output>/summary.json
  <output>/report.md
  <output>/telemetry/  （标准 LabRecord 120 Hz 模拟驾驶遥测）
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from dataclasses import asdict, replace
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
SRC_DIR = REPO_ROOT / "src"
for path in (REPO_ROOT, SRC_DIR):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from ai.policy_runtime import DEFAULT_AI_WEIGHTS_REL, AIController, MLPPolicyRuntime
from ai.rule_policy import RuleBaselinePolicy
from game_fast_backend import FastGameSimulation
from lab_records import load_record
from tools.ai.highway_scenarios import CURRICULUM, SEED_SPLITS, evaluate, gate_failures
from ue5_telemetry import UE5TelemetryRecorder
from vehicle_designs import vehicle_design
from vehicle_state import FIXED_DT
from vv_metrics import compare_record_waveforms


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
        controller = AIController(sim.road, policy=pol, policy_name=name, sim=sim)
        controller.reset()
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
            for _ in range(ticks):
                sim.step(controller.sample(sim.snapshot(), FIXED_DT), FIXED_DT)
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

    lines.extend([
        "",
        "## 3. 四级课程验收（每关 5 km）",
        "",
        "| 课程 | 策略 | 完赛 | 碰撞 | 驶离路面 | 判定 |",
        "| --- | --- | ---: | ---: | ---: | --- |",
    ])
    for scenario, result in summary["curriculum"].items():
        failures = result["gate_failures"]
        for name in ("rule", "ppo", "reference"):
            if name not in result:
                continue
            row = result[name]
            status = "、".join(failures) if failures else "通过"
            lines.append(
                f"| {scenario} | {name} | {row['finished_count']}/{row['seeds']} | "
                f"{row['total_collisions']} | {row['termination_counts'].get('offroad', 0)} | "
                f"{status if name == 'ppo' else ''} |"
            )
    if summary["telemetry_vv"] is None:
        out_md.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return
    tv = summary["telemetry_vv"]
    lines.extend(
        [
            "",
            "## 4. 120 Hz 模拟驾驶遥测回灌试验台 V&V 对比",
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
    parser.add_argument("--reference", type=Path, help="可选旧权重，使用同一批课程和种子对比")
    parser.add_argument("--no-telemetry", action="store_true", help="只运行课程和跨车型评估")
    parser.add_argument("--require-gate", action="store_true", help="任一课程或车型落后规则基线时以状态码 2 退出")
    parser.add_argument("--output", default=str(REPO_ROOT / "logs" / "ai-env-01" / "eval"))
    args = parser.parse_args()

    seed_pool = SEED_SPLITS[args.split]
    if not 1 <= args.count <= len(seed_pool):
        parser.error(f"{args.split} 的种子数应为 1–{len(seed_pool)}")
    out_dir = Path(args.output)
    out_dir.mkdir(parents=True, exist_ok=True)
    weights_path = Path(args.weights)

    ppo_policy = MLPPolicyRuntime.from_npz(weights_path)
    reference = MLPPolicyRuntime.from_npz(args.reference) if args.reference else None
    main_seeds = list(seed_pool[:args.count])
    cross_seeds = main_seeds[:5]
    curriculum = {}
    cross_vehicle = {}

    for scenario in CURRICULUM:
        rule = RuleBaselinePolicy(vehicle_config=vehicle_design(scenario.vehicle).config)
        result = {"scenario": asdict(scenario)}
        result["rule"] = evaluate(rule, scenario, main_seeds)
        result["ppo"] = evaluate(ppo_policy, scenario, main_seeds)
        if reference is not None:
            result["reference"] = evaluate(reference, scenario, main_seeds)
        result["gate_failures"] = gate_failures(result["rule"], result["ppo"])
        curriculum[scenario.name] = result
        print(
            f"{scenario.name}: Rule {result['rule']['finished_count']}/{len(main_seeds)}，"
            f"PPO {result['ppo']['finished_count']}/{len(main_seeds)}，"
            f"差距 {result['gate_failures']}",
            flush=True,
        )

    main_scenario = CURRICULUM[2]
    unseen_main = curriculum[main_scenario.name]
    for car_id in ("gr86-2022-premium-6mt", "subaru-wrx-sti"):
        scenario = replace(main_scenario, vehicle=car_id)
        result = {
            "rule": evaluate(RuleBaselinePolicy(vehicle_config=vehicle_design(car_id).config), scenario, cross_seeds),
            "ppo": evaluate(ppo_policy, scenario, cross_seeds),
        }
        result["gate_failures"] = gate_failures(result["rule"], result["ppo"])
        cross_vehicle[car_id] = result

    telemetry_vv = None
    if not args.no_telemetry:
        telemetry_vv = _record_120hz_telemetry_pair(
            RuleBaselinePolicy(),
            ppo_policy,
            seed=main_seeds[0],
            telemetry_root=out_dir / "telemetry",
        )

    passed = all(not row["gate_failures"] for row in (*curriculum.values(), *cross_vehicle.values()))
    summary = {
        "split": args.split,
        "main_seeds": main_seeds,
        "cross_vehicle_seeds": cross_seeds,
        "weights_path": str(weights_path),
        "weights_sha256": hashlib.sha256(weights_path.read_bytes()).hexdigest(),
        "reference_weights": str(args.reference) if args.reference else None,
        "reference_sha256": hashlib.sha256(args.reference.read_bytes()).hexdigest() if args.reference else None,
        "unseen_main": unseen_main,
        "cross_vehicle": cross_vehicle,
        "curriculum": curriculum,
        "candidate_meets_rule": passed,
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
        f"  规则基线门槛：{'通过' if passed else '未通过'} | 报告：{out_dir / 'report.md'}"
    )
    return 2 if args.require_gate and not passed else 0


if __name__ == "__main__":
    raise SystemExit(main())
