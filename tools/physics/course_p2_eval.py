"""课程 P2 公平对照验收脚本：四组策略（A/B/C/D）、双车、同车制动力分配对照、EKF 反馈与控制周期敏感性。

输出至 logs/course-p2/：
- p2_eval_summary.json（完整四类结果分类、有效车速区间侧偏角指标、冲突指标与失败保留）
- p2_comparison.csv（逐工况 × 策略对照表）
- 01_abcd_mu06_60kph.png（主车 60 km/h, R=80m, μ=0.6 紧急制动四组核心时序对比）
- 02_control_period_and_ekf.png（控制周期 120/60/40/20 Hz 敏感性与 truth vs sensor_ekf 对比）
"""

from __future__ import annotations

import csv
import json
import sys
from dataclasses import replace
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from chassis_controllers import ControllerParams, make_course_controller
from course_coordinates import samples_to_iso
from driving_modes import REFERENCE_CAR
from lab_experiment import LabExperiment, LabOptions
from lab_metrics import braking_phase_metrics
from lab_runtime import runtime_fingerprint
from vehicle_designs import vehicle_design
from vehicle_parameters import load_vehicle_config

GR86_CALIBRATED_PATH = ROOT / "assets/game/vehicle-configs/gr86-2022-kc-calibrated.json"


def configure_matplotlib():
    plt.rcParams["font.sans-serif"] = ["Microsoft YaHei", "SimHei", "DejaVu Sans"]
    plt.rcParams["axes.unicode_minus"] = False
    plt.rcParams["figure.dpi"] = 140


def run_single(vehicle_id: str, config, strategy: str, *, speed_kph: float, radius_m: float,
               friction: float, brake_demand: float = 1.0, duration: float = 12.0,
               feedback_source: str = "truth", params: ControllerParams | None = None,
               nominal_config=None) -> dict:
    opts = LabOptions(
        vehicle_id=vehicle_id,
        maneuver="steady_cornering_braking",
        speed_kph=speed_kph,
        radius_m=radius_m,
        friction=friction,
        brake_demand=brake_demand,
        duration=duration,
        abs_enabled=False,
        esc_enabled=False,
        feedback_source=feedback_source,
    )
    ctrl = make_course_controller(
        strategy,
        params=ControllerParams() if params is None else params,
        feedback_source=feedback_source,
    )
    run = LabExperiment(opts, config=config, nominal_config=nominal_config, controller=ctrl)
    try:
        try:
            while not run.done:
                run.step()
        except ArithmeticError:
            pass
        summary = run.summary()
        bp = braking_phase_metrics(
            run.samples, run.snapshots, summary["options"], run.reason,
            brake_onset_tick=run.brake_onset_tick, controller_trace=run.controller_trace,
        )
        # 统计制动段控制器内部冲突指标（仅在有效制动拍内统计）
        onset = run.brake_onset_tick
        b_trace = (
            [t for t in run.controller_trace[onset + 1 :] if isinstance(t, dict)]
            if onset is not None else []
        )
        conflict_ticks = sum(1 for t in b_trace if t.get("abs_dyc_conflict_wheels", 0) > 0)
        mean_clipped_nm = (
            float(np.mean([t.get("abs_dyc_clipped_nm", 0.0) for t in b_trace])) if b_trace else 0.0
        )
        max_kkt = max((t.get("qp_kkt_residual", 0.0) for t in b_trace), default=0.0)
        return {
            "strategy": strategy,
            "feedback_source": feedback_source,
            "control_hz": 120.0 / (1 if params is None else params.control_step_multiple),
            "summary": summary,
            "braking_phase": bp,
            "controller_stats": {
                "braking_ticks": len(b_trace),
                "abs_dyc_conflict_ticks": conflict_ticks,
                "mean_abs_dyc_clipped_nm": mean_clipped_nm,
                "max_qp_kkt_residual": max_kkt,
            },
            "samples": list(run.samples),
            "iso_samples": samples_to_iso(run.samples),
            "controller_trace": list(run.controller_trace),
        }
    finally:
        run.close()


def compact_record(res: dict) -> dict:
    bp = res["braking_phase"]
    return {
        "strategy": res["strategy"],
        "feedback_source": res["feedback_source"],
        "control_hz": res["control_hz"],
        "reason": res["summary"]["reason"],
        "error": res["summary"]["error"],
        "brake_onset_tick": res["summary"]["brake_onset_tick"],
        "brake_onset_state_sha256": res["summary"]["brake_onset_state_sha256"],
        "braking_phase": bp,
        "controller_stats": res["controller_stats"],
    }


def save_plots(out_dir: Path, abcd_mu06: dict, period_results: dict, ekf_results: dict):
    configure_matplotlib()
    out_dir.mkdir(parents=True, exist_ok=True)

    # 图 1：主车 reference-rwd 60 km/h, R=80m, μ=0.6 紧急制动 A/B/C/D 四组对比
    fig, axes = plt.subplots(2, 2, figsize=(13.5, 8.5))
    colors = {"A": "#666666", "B": "#1f77b4", "C": "#ff7f0e", "D": "#2ca02c"}
    labels = {"A": "A 常规制动", "B": "B 单独 ABS", "C": "C 非协调 ABS+DYC", "D": "D 协调 ABS–DYC"}

    for strat in ("A", "B", "C", "D"):
        r = abcd_mu06[strat]
        onset = r["summary"]["brake_onset_tick"]
        t0 = r["iso_samples"][onset]["time_s"]
        b_iso = r["iso_samples"][onset:]
        t = [row["time_s"] - t0 for row in b_iso]
        axes[0, 0].plot(t, [row["speed_kph"] for row in b_iso], color=colors[strat], label=labels[strat])
        axes[0, 1].plot(t, [row["r_radps"] for row in b_iso], color=colors[strat], label=labels[strat])
        if strat == "D":
            r_refs = [
                (tr["r_ref_radps"] if isinstance(tr, dict) else np.nan)
                for tr in r["controller_trace"][onset:]
            ]
            axes[0, 1].plot(t, r_refs, "k--", lw=1.1, label="2-DOF 参考 r_ref")
        betas = [row["beta_deg"] if (row["beta_deg"] is not None and row["horizontal_speed_mps"] >= 2.0) else np.nan for row in b_iso]
        axes[1, 0].plot(t, betas, color=colors[strat], label=labels[strat])
        # 平面轨迹（制动触发点归零）
        x0, y0 = b_iso[0]["X_m"], b_iso[0]["Y_m"]
        axes[1, 1].plot([row["X_m"] - x0 for row in b_iso], [row["Y_m"] - y0 for row in b_iso],
                        color=colors[strat], label=labels[strat])

    axes[0, 0].set_title("车速时程（制动段）")
    axes[0, 0].set_xlabel("制动时间 t - t_onset (s)")
    axes[0, 0].set_ylabel("车速 (km/h)")
    axes[0, 1].set_title("ISO 横摆角速度 r vs 共享 2-DOF 参考 r_ref")
    axes[0, 1].set_xlabel("制动时间 t - t_onset (s)")
    axes[0, 1].set_ylabel("横摆角速度 (rad/s)")
    axes[1, 0].set_title("有效车速区间（v ≥ 2 m/s）ISO 质心侧偏角 β")
    axes[1, 0].set_xlabel("制动时间 t - t_onset (s)")
    axes[1, 0].set_ylabel("质心侧偏角 β (deg)")
    axes[1, 1].set_title("制动段平面轨迹（制动点归零，ISO X-Y）")
    axes[1, 1].set_xlabel("X_iso (m)")
    axes[1, 1].set_ylabel("Y_iso (m)")
    axes[1, 1].axis("equal")
    for ax in axes.flat:
        ax.grid(True, alpha=0.3)
        ax.legend(fontsize=8)
    fig.suptitle("P2 公平对照：reference-rwd 60 km/h, R=80 m, μ=0.6, brake_demand=1.0（理想真值反馈）", fontsize=12)
    fig.tight_layout()
    fig.savefig(out_dir / "01_abcd_mu06_60kph.png")
    plt.close(fig)

    # 图 2：控制周期敏感性 + truth vs sensor_ekf 对比
    fig, axes = plt.subplots(1, 2, figsize=(13, 4.8))
    hzs = [120.0, 60.0, 40.0, 20.0]
    for strat, marker in (("C", "o--"), ("D", "s-")):
        stops = [period_results[f"{strat}_{int(h)}Hz"]["braking_phase"]["stopping_distance_m"] for h in hzs]
        y_rmse = [period_results[f"{strat}_{int(h)}Hz"]["braking_phase"]["yaw_rate_rmse_radps"] for h in hzs]
        axes[0].plot(hzs, stops, marker, label=f"{strat} 组停距 (m)")
        ax_r = axes[0].twinx() if strat == "C" else axes[0]._twinx_ref
        if strat == "C":
            axes[0]._twinx_ref = ax_r
        ax_r.plot(hzs, y_rmse, marker, alpha=0.55, color="C3" if strat == "C" else "C4",
                  label=f"{strat} 横摆 RMSE (rad/s)")
    axes[0].invert_xaxis()
    axes[0].set_title("控制周期敏感性（120 / 60 / 40 / 20 Hz）")
    axes[0].set_xlabel("控制器更新频率 (Hz)")
    axes[0].set_ylabel("停距 (m)")
    axes[0]._twinx_ref.set_ylabel("横摆角速度 RMSE (rad/s)")
    axes[0].grid(True, alpha=0.3)
    axes[0].legend(fontsize=8, loc="upper left")
    axes[0]._twinx_ref.legend(fontsize=8, loc="lower right")

    # 右图：truth vs sensor_ekf（C 与 D）
    keys = ("C_truth", "C_ekf", "D_truth", "D_ekf")
    x = np.arange(len(keys))
    stops_ekf = [ekf_results[k]["braking_phase"]["stopping_distance_m"] or 0.0 for k in keys]
    betas_ekf = [ekf_results[k]["braking_phase"]["valid_speed_peak_abs_beta_deg"] or 0.0 for k in keys]
    w = 0.35
    axes[1].bar(x - w / 2, stops_ekf, w, label="停距 (m)")
    ax2 = axes[1].twinx()
    ax2.bar(x + w / 2, betas_ekf, w, color="C1", alpha=0.85, label="有效区间峰值 |β| (deg)")
    axes[1].set_xticks(x, ["C (truth)", "C (EKF)", "D (truth)", "D (EKF)"])
    axes[1].set_title("理想真值反馈 vs 传感器 EKF 估计反馈（60 km/h, μ=0.6）")
    axes[1].set_ylabel("停距 (m)")
    ax2.set_ylabel("有效区间峰值 |β| (deg)")
    axes[1].grid(True, axis="y", alpha=0.3)
    axes[1].legend(fontsize=8, loc="upper left")
    ax2.legend(fontsize=8, loc="upper right")

    fig.tight_layout()
    fig.savefig(out_dir / "02_control_period_and_ekf.png")
    plt.close(fig)


def main():
    out_dir = ROOT / "logs/course-p2"
    out_dir.mkdir(parents=True, exist_ok=True)
    ref_cfg = vehicle_design("reference-rwd").config
    gr86_cfg = load_vehicle_config(GR86_CALIBRATED_PATH, REFERENCE_CAR)

    cases_spec = (
        ("ref_60_R80_mu06_d100", "reference-rwd", ref_cfg, 60.0, 80.0, 0.6, 1.0),
        ("ref_60_R80_mu09_d100", "reference-rwd", ref_cfg, 60.0, 80.0, 0.9, 1.0),
        ("ref_40_R50_mu03_d100", "reference-rwd", ref_cfg, 40.0, 50.0, 0.3, 1.0),
        ("ref_80_R80_mu09_d065", "reference-rwd", ref_cfg, 80.0, 80.0, 0.9, 0.65),
        ("gr86_60_R80_mu06_d100", "gr86-2022-premium-6mt", gr86_cfg, 60.0, 80.0, 0.6, 1.0),
        # 同车型控制变量：仅改 front_brake_share 0.60 -> 0.70（主车 reference-rwd）
        ("ref_beta070_60_R80_mu06_d100", "reference-rwd", replace(ref_cfg, front_brake_share=0.70), 60.0, 80.0, 0.6, 1.0),
    )

    abcd_cases = {}
    abcd_mu06_full = {}
    csv_rows = []
    for case_name, vid, cfg, v_kph, rad, mu, demand in cases_spec:
        group = {}
        onset_hashes = set()
        for strat in ("A", "B", "C", "D"):
            res = run_single(vid, cfg, strat, speed_kph=v_kph, radius_m=rad, friction=mu, brake_demand=demand)
            if case_name == "ref_60_R80_mu06_d100":
                abcd_mu06_full[strat] = res
            comp = compact_record(res)
            group[strat] = comp
            onset_hashes.add(comp["brake_onset_state_sha256"])
            bp = comp["braking_phase"]
            csv_rows.append({
                "case": case_name,
                "strategy": strat,
                "feedback": "truth",
                "control_hz": 120.0,
                "outcome": bp["outcome_category"],
                "physical_instability": bp["physical_instability"],
                "stopping_m": bp["stopping_distance_m"],
                "mfdd_mps2": bp["mfdd_mps2"],
                "valid_peak_beta_deg": bp["valid_speed_peak_abs_beta_deg"],
                "full_peak_beta_deg": bp["peak_abs_beta_deg"],
                "yaw_rmse_radps": bp["yaw_rate_rmse_radps"],
                "cum_heading_deg": bp["cumulative_heading_change_deg"],
                "braking_max_pe_m": bp["braking_max_path_error_m"],
                "conflict_ticks": comp["controller_stats"]["abs_dyc_conflict_ticks"],
            })
        abcd_cases[case_name] = {
            "onset_state_identical": len(onset_hashes) == 1,
            "onset_state_sha256": next(iter(onset_hashes)),
            "strategies": group,
        }

    # 控制周期敏感性试验（P0 遗留第 4 项：120 / 60 / 40 / 20 Hz）
    period_results = {}
    for strat in ("C", "D"):
        for mult in (1, 2, 3, 6):
            hz = round(120 / mult)
            res = run_single(
                "reference-rwd", ref_cfg, strat, speed_kph=60.0, radius_m=80.0, friction=0.6,
                brake_demand=1.0, params=ControllerParams(control_step_multiple=mult),
            )
            period_results[f"{strat}_{hz}Hz"] = compact_record(res)

    # 理想真值 vs 传感器 EKF 反馈对照（C 与 D）
    ekf_results = {
        "C_truth": abcd_cases["ref_60_R80_mu06_d100"]["strategies"]["C"],
        "D_truth": abcd_cases["ref_60_R80_mu06_d100"]["strategies"]["D"],
    }
    for strat in ("C", "D"):
        res = run_single(
            "reference-rwd", ref_cfg, strat, speed_kph=60.0, radius_m=80.0, friction=0.6,
            brake_demand=1.0, feedback_source="sensor_ekf",
        )
        ekf_results[f"{strat}_ekf"] = compact_record(res)

    save_plots(out_dir, abcd_mu06_full, period_results, ekf_results)

    with (out_dir / "p2_comparison.csv").open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(csv_rows[0].keys()))
        writer.writeheader()
        writer.writerows(csv_rows)

    summary = {
        "schema": "course-p2-fair-eval-v1",
        "runtime": runtime_fingerprint(),
        "abcd_cases": abcd_cases,
        "control_period_sensitivity_60kph_mu06": period_results,
        "truth_vs_sensor_ekf_60kph_mu06": ekf_results,
    }
    (out_dir / "p2_eval_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
        encoding="utf-8",
    )
    print(json.dumps({
        "output": str(out_dir),
        "cases": list(abcd_cases.keys()),
        "all_onset_identical": all(v["onset_state_identical"] for v in abcd_cases.values()),
    }, ensure_ascii=False))


if __name__ == "__main__":
    main()
