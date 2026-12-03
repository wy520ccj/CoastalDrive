"""车辆动力学试验台无头批处理 DOE 与标准工况基准 CLI。

支持预设矩阵（standard-suite / esc-swd / moose-sweep）或自定义 JSON 清单，
利用 C++20 fast_cpp 后端并发执行多车型/多工况/多策略试验，导出 summary.csv、
summary.json、report.md 及可选专业诊断图谱（g-g 摩擦圆、β-r 相平面、Bode 频响）。
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import sys
from concurrent.futures import ProcessPoolExecutor
from dataclasses import asdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SRC_DIR = ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))


def build_preset_cases(preset: str, vehicles: list[str] | None = None) -> list[dict]:
    """根据预设名称生成标准批处理试验矩阵。"""
    veh_list = vehicles or ["reference-rwd", "gr86-2022-premium-6mt"]
    cases: list[dict] = []
    if preset == "standard-suite":
        from lab_experiment import ENGINEERING_PRESETS

        for vid in veh_list:
            cases.append({
                "id": f"{vid}_braking_100",
                "vehicle_id": vid,
                "maneuver": "braking",
                "speed_kph": 100.0,
                "friction": 1.0,
                "abs_enabled": True,
                "esc_enabled": False,
                "duration": 8.0,
            })
            for maneuver, defaults in ENGINEERING_PRESETS.items():
                overrides = dict(defaults)
                if maneuver == "iso_3888_2":
                    overrides["speed_kph"] = 60.0
                cases.append({
                    "id": f"{vid}_{maneuver}",
                    "vehicle_id": vid,
                    "maneuver": maneuver,
                    **overrides,
                })
        return cases

    if preset == "esc-swd":
        vid = veh_list[0]
        for esc_enabled in (False, True):
            tag = "esc_on" if esc_enabled else "esc_off"
            for amp in (4.0, 6.0, 8.0, 10.0):
                cases.append({
                    "id": f"{vid}_swd_{tag}_{amp:g}deg",
                    "vehicle_id": vid,
                    "maneuver": "sine_with_dwell",
                    "speed_kph": 80.0,
                    "friction": 0.9,
                    "steering_deg": amp,
                    "onset": 0.5,
                    "sine_freq_hz": 0.7,
                    "dwell_s": 0.5,
                    "duration": 5.0,
                    "abs_enabled": True,
                    "esc_enabled": esc_enabled,
                })
        return cases

    if preset == "moose-sweep":
        for vid in veh_list:
            for speed in (50.0, 55.0, 60.0, 65.0, 70.0):
                cases.append({
                    "id": f"{vid}_moose_{speed:g}kph",
                    "vehicle_id": vid,
                    "maneuver": "iso_3888_2",
                    "speed_kph": speed,
                    "friction": 0.9,
                    "duration": 8.0,
                    "abs_enabled": True,
                    "esc_enabled": False,
                })
        return cases

    raise ValueError(f"未知批处理预设：{preset!r}，可选 standard-suite / esc-swd / moose-sweep")


def run_single_case(spec: dict, *, backend: str = "fast_cpp", capture_series: bool = False) -> dict:
    """执行单个声明式试验案例；若发生数值或初始化失败则如实记账，不中断整批任务。"""
    from lab_experiment import ENGINEERING_PRESETS, LabExperiment, LabOptions
    from lab_metrics import engineering_analysis

    case_id = str(spec.get("id") or f"{spec.get('vehicle_id', 'reference-rwd')}_{spec.get('maneuver', 'braking')}")
    maneuver = spec.get("maneuver", "braking")
    merged = {**ENGINEERING_PRESETS.get(maneuver, {}), **spec}
    option_keys = set(LabOptions.__dataclass_fields__)
    opts_kwargs = {k: v for k, v in merged.items() if k in option_keys}
    options = LabOptions(**opts_kwargs)

    run = None
    try:
        run = LabExperiment(options, backend=backend)
        while not run.done:
            run.step()
        summary = run.summary()
        analysis = engineering_analysis(
            run.samples,
            run.snapshots,
            summary["options"],
            summary["reason"],
            config=run.config,
        )
        std_section = analysis.get("standard", {})
        std_map = {item["key"]: item["value"] for item in std_section.get("metrics", [])}
        core_map = {item["key"]: item["value"] for item in analysis.get("metrics", [])}

        flat = {
            "id": case_id,
            "vehicle_id": options.vehicle_id,
            "maneuver": options.maneuver,
            "backend": run.backend,
            "reason": summary["reason"],
            "speed_kph": options.speed_kph,
            "friction": options.friction,
            "abs_enabled": options.abs_enabled,
            "esc_enabled": options.esc_enabled,
            "controller_mode": options.controller_mode,
            "sim_s": round(float(summary["simulation_seconds"]), 4),
            "compute_s": round(float(summary["compute_seconds"]), 4),
            "distance_m": round(float(summary["distance_m"]), 3),
            "stopping_distance_m": (
                round(float(summary["stopping_distance_m"]), 3)
                if summary.get("stopping_distance_m") is not None
                else None
            ),
            "mfdd_mps2": _round_opt(core_map.get("mfdd"), 3),
            "peak_ay_mps2": _round_opt(summary.get("peak_lateral_acceleration_mps2"), 3),
            "peak_yaw_radps": _round_opt(summary.get("peak_yaw_rate_radps"), 4),
            "peak_beta_deg": _round_opt(core_map.get("beta"), 3),
            "peak_roll_deg": _round_opt(core_map.get("roll"), 3),
            "verdict": std_section.get("verdict"),
            "standard_metrics": {k: _round_opt(v, 5) for k, v in std_map.items() if v is not None},
            "standard_notes": std_section.get("notes", ""),
        }
        result = {
            "row": flat,
            "options": asdict(options),
            "summary": summary,
            "standard": std_section,
        }
        if capture_series:
            result["series"] = {
                "time": [float(r["time"]) for r in run.samples],
                "speed": [float(r["speed"]) for r in run.samples],
                "ax": [float(r["ax"]) for r in run.samples],
                "ay": [float(r["ay"]) for r in run.samples],
                "yaw": [float(r["yaw"]) for r in run.samples],
                "beta": [math.nan if r.get("beta") is None else float(r["beta"]) for r in run.samples],
                "steering": [float(r["steering"]) for r in run.samples],
            }
        return result
    except (ArithmeticError, ValueError, RuntimeError) as exc:
        sim_s = round(float(run.elapsed), 4) if run is not None else 0.0
        comp_s = round(float(run.compute_seconds), 4) if run is not None else 0.0
        dist_m = round(float(run.distance), 3) if run is not None else 0.0
        flat = {
            "id": case_id,
            "vehicle_id": options.vehicle_id,
            "maneuver": options.maneuver,
            "backend": run.backend if run is not None else backend,
            "reason": "failed",
            "speed_kph": options.speed_kph,
            "friction": options.friction,
            "abs_enabled": options.abs_enabled,
            "esc_enabled": options.esc_enabled,
            "controller_mode": options.controller_mode,
            "sim_s": sim_s,
            "compute_s": comp_s,
            "distance_m": dist_m,
            "stopping_distance_m": None,
            "mfdd_mps2": None,
            "peak_ay_mps2": None,
            "peak_yaw_radps": None,
            "peak_beta_deg": None,
            "peak_roll_deg": None,
            "verdict": "ABORTED",
            "standard_metrics": {},
            "standard_notes": f"运行失败：{exc}",
        }
        return {
            "row": flat,
            "options": asdict(options),
            "summary": {"reason": "failed", "error": str(exc)},
            "standard": {"metrics": [], "verdict": "ABORTED", "notes": f"运行失败：{exc}"},
        }
    finally:
        if run is not None:
            run.close()


def _round_opt(value, ndigits: int = 4):
    if value is None or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    return round(float(value), ndigits)


def _worker_call(args: tuple[dict, str, bool]) -> dict:
    spec, backend, capture_series = args
    return run_single_case(spec, backend=backend, capture_series=capture_series)


def _write_markdown_report(results: list[dict], out_path: Path, title: str) -> None:
    lines = [
        f"# {title}",
        "",
        f"共完成 **{len(results)}** 组试验（120 Hz 固定步求解）。",
        "",
        "| 编号 | 车型 | 工况 | 状态 | 裁决 | 仿真/计算(s) | 停距/距离(m) | 峰值 ay(m/s²) | 峰值 β(deg) | 关键指标摘要 |",
        "|---|---|---|---|---|---:|---:|---:|---:|---|",
    ]
    for item in results:
        row = item["row"]
        dist_val = row["stopping_distance_m"] if row["stopping_distance_m"] is not None else row["distance_m"]
        std_pairs = [f"{k.removeprefix('std.')}={v:.4g}" for k, v in list(row["standard_metrics"].items())[:4]]
        note = (
            "; ".join(std_pairs)
            if std_pairs
            else (
                f"MFDD={row['mfdd_mps2']}"
                if row["mfdd_mps2"]
                else (row["standard_notes"] or "—")
            )
        )
        verdict = row["verdict"] or "—"
        lines.append(
            f"| {row['id']} | {row['vehicle_id']} | {row['maneuver']} | {row['reason']} | {verdict} "
            f"| {row['sim_s']:.2f}/{row['compute_s']:.3f} | {dist_val:.2f} "
            f"| {row['peak_ay_mps2'] if row['peak_ay_mps2'] is not None else '—'} "
            f"| {row['peak_beta_deg'] if row['peak_beta_deg'] is not None else '—'} | {note} |"
        )
    lines.append("")
    out_path.write_text("\n".join(lines), encoding="utf-8")


def _generate_diagnostic_plots(results: list[dict], output_dir: Path) -> list[str]:
    """基于 matplotlib Agg 无头后端生成 g-g 摩擦圆、β-r 相平面与扫频 Bode 图。"""
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    plt.rcParams["font.sans-serif"] = ["Microsoft YaHei", "SimHei", "DejaVu Sans"]
    plt.rcParams["axes.unicode_minus"] = False

    created: list[str] = []
    series_items = [item for item in results if "series" in item]
    if not series_items:
        return created

    # 1. g-g 摩擦圆 + β-r 相平面联合图
    fig, (ax_gg, ax_br) = plt.subplots(1, 2, figsize=(11.5, 4.8), dpi=150)
    for item in series_items[:8]:
        label = item["row"]["id"]
        s = item["series"]
        ax_g = [v / 9.81 for v in s["ax"]]
        ay_g = [v / 9.81 for v in s["ay"]]
        ax_gg.plot(ay_g, ax_g, linewidth=1.2, alpha=0.85, label=label)
        ax_br.plot(s["beta"], s["yaw"], linewidth=1.2, alpha=0.85, label=label)

    ax_gg.set_title("g-g 加速度包络图")
    ax_gg.set_xlabel("侧向加速度 ay (g)")
    ax_gg.set_ylabel("纵向加速度 ax (g)")
    ax_gg.grid(True, linestyle="--", alpha=0.35)
    ax_gg.set_aspect("equal", adjustable="datalim")

    ax_br.set_title("β-r 横摆稳定相平面")
    ax_br.set_xlabel("车身侧偏角 β (deg)")
    ax_br.set_ylabel("横摆角速度 r (rad/s)")
    ax_br.grid(True, linestyle="--", alpha=0.35)
    ax_br.legend(fontsize=7, loc="best")

    fig.tight_layout()
    gg_path = output_dir / "diagnostics_gg_beta_r.png"
    fig.savefig(gg_path)
    plt.close(fig)
    created.append(str(gg_path))

    # 2. 若包含 chirp_steer 频响曲线，绘制 Bode 幅频/相频图
    chirp_items = [
        item for item in results
        if item["row"]["maneuver"] == "chirp_steer"
        and isinstance(item.get("standard", {}).get("bode"), dict)
        and item["standard"]["bode"].get("freq_hz")
    ]
    if chirp_items:
        fig, (ax_mag, ax_ph) = plt.subplots(2, 1, figsize=(8.5, 6.2), dpi=150, sharex=True)
        for item in chirp_items:
            bode = item["standard"]["bode"]
            label = item["row"]["id"]
            ax_mag.plot(bode["freq_hz"], bode["yaw_gain"], linewidth=1.4, label=label)
            ax_ph.plot(bode["freq_hz"], bode["yaw_phase_deg"], linewidth=1.4, label=label)
        ax_mag.set_title("ISO 7401 扫频横摆角速度频率响应（Bode）")
        ax_mag.set_ylabel("横摆增益 |r / δ| (1/s)")
        ax_mag.grid(True, linestyle="--", alpha=0.35)
        ax_mag.legend(fontsize=8, loc="best")
        ax_ph.set_xlabel("频率 f (Hz)")
        ax_ph.set_ylabel("相位角 (deg)")
        ax_ph.grid(True, linestyle="--", alpha=0.35)
        fig.tight_layout()
        bode_path = output_dir / "diagnostics_chirp_bode.png"
        fig.savefig(bode_path)
        plt.close(fig)
        created.append(str(bode_path))

    return created


def run_batch_suite(
    cases: list[dict],
    output_dir: Path,
    *,
    backend: str = "fast_cpp",
    workers: int = 1,
    plots: bool = False,
    title: str = "CoastalDrive 试验台批量试验报告",
) -> dict:
    """运行一批声明式试验并导出 CSV、JSON、Markdown 与可选图表。"""
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    jobs = [(case, backend, plots) for case in cases]
    if workers > 1 and len(jobs) > 1:
        with ProcessPoolExecutor(max_workers=min(workers, len(jobs))) as pool:
            results = list(pool.map(_worker_call, jobs))
    else:
        results = [_worker_call(job) for job in jobs]

    rows = [item["row"] for item in results]
    csv_fields = [
        "id", "vehicle_id", "maneuver", "backend", "reason", "verdict",
        "speed_kph", "friction", "abs_enabled", "esc_enabled", "controller_mode",
        "sim_s", "compute_s", "distance_m", "stopping_distance_m",
        "mfdd_mps2", "peak_ay_mps2", "peak_yaw_radps", "peak_beta_deg", "peak_roll_deg",
        "standard_notes",
    ]
    with (output_dir / "summary.csv").open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=csv_fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)

    json_payload = {
        "title": title,
        "backend": backend,
        "case_count": len(results),
        "cases": [
            {
                "row": item["row"],
                "options": item["options"],
                "standard": item["standard"],
            }
            for item in results
        ],
    }
    (output_dir / "summary.json").write_text(
        json.dumps(json_payload, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
        encoding="utf-8",
    )
    _write_markdown_report(results, output_dir / "report.md", title)
    plot_files = _generate_diagnostic_plots(results, output_dir) if plots else []
    return {
        "output_dir": str(output_dir),
        "case_count": len(results),
        "rows": rows,
        "plots": plot_files,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="CoastalDrive 车辆动力学试验台声明式无头批处理 CLI")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--preset", choices=("standard-suite", "esc-swd", "moose-sweep"), help="使用内置标准工况矩阵")
    group.add_argument("--manifest", type=Path, help="自定义 JSON 试验矩阵文件（含 cases 数组）")
    parser.add_argument("--vehicles", nargs="+", help="覆盖预设矩阵的车型 ID 列表")
    parser.add_argument("--backend", choices=("fast_cpp", "reference", "auto"), default="fast_cpp")
    parser.add_argument("--workers", type=int, default=1, help="多进程并发数（默认 1）")
    parser.add_argument("--plots", action="store_true", help="生成 g-g / β-r / Bode 诊断图谱")
    parser.add_argument("--output", type=Path, required=True, help="输出目录")
    args = parser.parse_args(argv)

    if args.manifest is not None:
        doc = json.loads(args.manifest.read_text(encoding="utf-8"))
        cases = doc["cases"] if isinstance(doc, dict) else doc
        title = doc.get("title", f"批量试验报告 · {args.manifest.stem}") if isinstance(doc, dict) else "批量试验报告"
    else:
        cases = build_preset_cases(args.preset, args.vehicles)
        title = f"CoastalDrive 试验台预设矩阵 · {args.preset}"

    result = run_batch_suite(
        cases,
        args.output,
        backend=args.backend,
        workers=max(1, args.workers),
        plots=args.plots,
        title=title,
    )
    print(f"已完成 {result['case_count']} 组试验，结果已保存至：{result['output_dir']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
