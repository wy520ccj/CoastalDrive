"""课程 P2.5：控制策略深度分析、单变量敏感性、消融实验、Pareto 权衡与指令-实测解耦诊断。

明确区分数据集角色：本脚本所跑 4 组代表性工况为 P2.5 分析与参数标定集（p25_analysis_tuning_set），
与后续 P3 完整正式评价矩阵严格隔离。

输出至 logs/course-p25/：
- p25_summary.json（完整实验数据、全量四类结果分类与物理诊断指标、保留所有失稳/失败/退化案例）
- p25_all_runs.csv（逐运行展开明细表，含制动时长与时长归一化指标）
- 01_pareto_tradeoff.png（4 工况：停距-有效侧偏角、停距-横摆 RMSE 散点图与 Pareto 前沿）
- 02_single_var_sensitivity.png（coord_friction_margin 与横摆权重单变量敏感性曲线）
- 03_ablation_decomposition.png（C / C_cap / D_no_ellipse / D_mu_only / D 消融与物理指标对比）
- 04_command_vs_actual_diagnosis.png（不利/权衡/改善工况的期望力-指令力-实际轮胎力与滑移时序诊断）
- 05_truth_vs_ekf_and_fy_assumptions.png（truth 与 sensor_ekf 分列对比及轮荷比例 Fy 估算前后轴误差）
"""

from __future__ import annotations

import csv
import json
import sys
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
from lab_metrics import braking_control_diagnostics, braking_phase_metrics
from lab_runtime import runtime_fingerprint
from vehicle_designs import vehicle_design
from vehicle_parameters import load_vehicle_config

GR86_CALIBRATED_PATH = ROOT / "assets/game/vehicle-configs/gr86-2022-kc-calibrated.json"
WHEELS = ("fl", "fr", "rl", "rr")


def configure_matplotlib():
    plt.rcParams["font.sans-serif"] = ["Microsoft YaHei", "SimHei", "DejaVu Sans"]
    plt.rcParams["axes.unicode_minus"] = False
    plt.rcParams["figure.dpi"] = 140


def run_eval(vehicle_id: str, config, strategy: str, *, speed_kph: float, radius_m: float,
             friction: float, brake_demand: float, duration: float = 12.0,
             feedback_source: str = "truth", params: ControllerParams | None = None,
             keep_series: bool = False) -> dict:
    p = ControllerParams() if params is None else params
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
    ctrl = make_course_controller(strategy, params=p, feedback_source=feedback_source)
    run = LabExperiment(opts, config=config, controller=ctrl)
    try:
        try:
            while not run.done:
                run.step()
        except ArithmeticError:
            pass
        summary = run.summary()
        iso = samples_to_iso(run.samples)
        bp = braking_phase_metrics(
            run.samples, run.snapshots, summary["options"], run.reason,
            brake_onset_tick=run.brake_onset_tick, controller_trace=run.controller_trace,
        )
        diag = braking_control_diagnostics(
            iso, run.controller_trace, run.nominal_config,
            onset_tick=run.brake_onset_tick,
        )
        out = {
            "strategy": strategy,
            "feedback_source": feedback_source,
            "params": {
                "coord_friction_margin": p.coord_friction_margin,
                "weight_brake": p.weight_brake,
                "weight_yaw": p.weight_yaw,
                "weight_yaw_high_risk": p.weight_yaw_high_risk,
                "weight_util": p.weight_util,
                "control_hz": 120.0 / p.control_step_multiple,
            },
            "reason": summary["reason"],
            "error": summary["error"],
            "brake_onset_tick": summary["brake_onset_tick"],
            "brake_onset_state_sha256": summary["brake_onset_state_sha256"],
            "braking_phase": bp,
            "control_diagnostics": diag,
        }
        if keep_series:
            out["iso_samples"] = iso
            out["controller_trace"] = list(run.controller_trace)
        return out
    finally:
        run.close()


def flatten_row(group: str, case_name: str, label: str, rec: dict) -> dict:
    bp = rec["braking_phase"]
    dg = rec["control_diagnostics"]
    p = rec["params"]
    return {
        "group": group,
        "case": case_name,
        "label": label,
        "strategy": rec["strategy"],
        "feedback": rec["feedback_source"],
        "margin": p["coord_friction_margin"],
        "weight_yaw": p["weight_yaw"],
        "weight_yaw_hr": p["weight_yaw_high_risk"],
        "outcome": bp.get("outcome_category"),
        "reason": rec["reason"],
        "physical_instability": bp.get("physical_instability"),
        "braking_duration_s": bp.get("braking_duration_s"),
        "stopping_m": bp.get("stopping_distance_m"),
        "braking_dist_m": bp.get("braking_distance_m"),
        "mfdd_mps2": bp.get("mfdd_mps2"),
        "valid_peak_beta_deg": bp.get("valid_speed_peak_abs_beta_deg"),
        "full_peak_beta_deg": bp.get("peak_abs_beta_deg"),
        "yaw_rmse_radps": bp.get("yaw_rate_rmse_radps"),
        "cum_heading_deg": bp.get("cumulative_heading_change_deg"),
        "conflict_dur_s": dg.get("abs_dyc_conflict_duration_s"),
        "conflict_ratio": dg.get("abs_dyc_conflict_ratio"),
        "fx_rem_sat_dur_s": dg.get("fx_rem_sat_duration_s"),
        "fx_rem_sat_ratio": dg.get("fx_rem_sat_ratio"),
        "abs_act_dur_s": dg.get("abs_active_duration_s"),
        "abs_act_ratio": dg.get("abs_active_ratio"),
        "fb_des_mean_N": dg.get("fb_des_mean_N"),
        "fb_alloc_mean_N": dg.get("fb_alloc_mean_N"),
        "fx_actual_mean_N": dg.get("fx_actual_mean_N"),
        "fx_act_vs_des_rmse_N": dg.get("fx_actual_vs_des_rmse_N"),
        "fx_act_vs_cmd_rmse_N": dg.get("fx_actual_vs_cmd_rmse_N"),
        "mz_alloc_err_rmse_nm": dg.get("mz_alloc_err_rmse_nm"),
        "mz_act_err_rmse_nm": dg.get("mz_fx_actual_err_rmse_nm"),
        "mz_alloc_vs_act_rmse_nm": dg.get("mz_alloc_vs_actual_rmse_nm"),
        "slip_exceed_dur_s": dg.get("slip_exceed_target_duration_s"),
        "slip_over20_dur_s": dg.get("slip_over_20pct_duration_s"),
        "max_brake_slip": dg.get("max_brake_slip_valid"),
        "mean_util": dg.get("mean_actual_utilization"),
        "torque_rate_rms_nmps": dg.get("brake_torque_rate_rms_nmps"),
        "fy_est_front_rmse_N": dg.get("fy_input_front_rmse_N"),
        "fy_est_rear_rmse_N": dg.get("fy_input_rear_rmse_N"),
    }


def pareto_front_indices(xs: list[float], ys: list[float]) -> list[int]:
    """返回最小化 (x, y) 的非支配 Pareto 前沿索引（按 x 升序）。"""
    pts = [(i, x, y) for i, (x, y) in enumerate(zip(xs, ys, strict=True))
           if x is not None and y is not None]
    pts.sort(key=lambda item: (item[1], item[2]))
    front = []
    best_y = float("inf")
    for idx, _, y in pts:
        if y < best_y - 1e-12:
            front.append(idx)
            best_y = y
    return front


def plot_pareto(out_dir: Path, cases_meta: list[tuple], ablation_092: dict,
                ablation_098: dict, margin_scan: dict, yaw_uni_scan: dict):
    configure_matplotlib()
    fig, axes = plt.subplots(4, 2, figsize=(13.5, 16.5))
    titles_map = {
        "ref_80_R80_mu09_d065": "主车 80 km/h, R80, μ=0.9, d=0.65（高强弯道权衡）",
        "ref_60_R80_mu09_d100": "主车 60 km/h, R80, μ=0.9, d=1.00（原 D 组退化工况）",
        "gr86_60_R80_mu06_d100": "辅车 GR86 60 km/h, R80, μ=0.6, d=1.00（原 D 组改善工况）",
        "ref_40_R50_mu03_d100": "主车 40 km/h, R50, μ=0.3, d=1.00（低附着工况）",
    }
    style = {
        "A": ("#555555", "x", "A 常规"),
        "B": ("#1f77b4", "^", "B 单独ABS"),
        "C": ("#ff7f0e", "o", "C 传统ABS+DYC"),
        "C_cap": ("#d62728", "s", "C_cap (C+附着上限)"),
        "D_no_ellipse": ("#9467bd", "D", "D_no_ellipse (纯QP)"),
        "D_mu_only": ("#8c564b", "P", "D_mu_only (仅ηD)"),
        "D(0.92)": ("#2ca02c", "*", "D (η=0.92, P2基线)"),
        "D(0.98)": ("#17becf", "*", "D (η=0.98)"),
    }

    for row_i, (cname, *_) in enumerate(cases_meta):
        ax_b, ax_r = axes[row_i, 0], axes[row_i, 1]
        pts_stop, pts_beta, pts_yaw = [], [], []

        for strat in ("A", "B", "C", "C_cap", "D_no_ellipse", "D_mu_only"):
            c, m, lb = style[strat]
            bp = ablation_092[cname][strat]["braking_phase"]
            stop = bp["stopping_distance_m"]
            beta = bp["valid_speed_peak_abs_beta_deg"]
            yrmse = bp["yaw_rate_rmse_radps"]
            if stop is None:
                continue
            pts_stop.append(stop)
            pts_beta.append(beta)
            pts_yaw.append(yrmse)
            ax_b.scatter(stop, beta, c=c, marker=m, s=65, label=lb if row_i == 0 else None, zorder=4)
            ax_r.scatter(stop, yrmse, c=c, marker=m, s=65, label=lb if row_i == 0 else None, zorder=4)
            ax_b.annotate(strat, (stop, beta), textcoords="offset points", xytext=(4, 3), fontsize=7)
            ax_r.annotate(strat, (stop, yrmse), textcoords="offset points", xytext=(4, 3), fontsize=7)

        # margin 扫描轨迹线（η = 0.90..1.00）
        ms = [0.90, 0.92, 0.95, 0.98, 1.00]
        m_stops, m_betas, m_yaws = [], [], []
        for eta in ms:
            rec = margin_scan[cname][f"eta_{eta:.2f}"]
            bp = rec["braking_phase"]
            if bp["stopping_distance_m"] is not None:
                m_stops.append(bp["stopping_distance_m"])
                m_betas.append(bp["valid_speed_peak_abs_beta_deg"])
                m_yaws.append(bp["yaw_rate_rmse_radps"])
                pts_stop.append(bp["stopping_distance_m"])
                pts_beta.append(bp["valid_speed_peak_abs_beta_deg"])
                pts_yaw.append(bp["yaw_rate_rmse_radps"])
        ax_b.plot(m_stops, m_betas, "g-o", lw=1.3, ms=5, label="D η扫频(0.90→1.00)" if row_i == 0 else None, zorder=3)
        ax_r.plot(m_stops, m_yaws, "g-o", lw=1.3, ms=5, label="D η扫频(0.90→1.00)" if row_i == 0 else None, zorder=3)
        for eta, s_v, b_v, y_v in zip(ms, m_stops, m_betas, m_yaws, strict=True):
            if eta in (0.90, 0.92, 0.98, 1.00):
                ax_b.annotate(f"η{eta:.2f}", (s_v, b_v), textcoords="offset points", xytext=(3, -8), fontsize=7, color="darkgreen")
                ax_r.annotate(f"η{eta:.2f}", (s_v, y_v), textcoords="offset points", xytext=(3, -8), fontsize=7, color="darkgreen")

        # 均匀横摆权重扫描轨迹线（η=0.98, w_M=0.5..28）
        ws = [0.5, 1.0, 2.0, 4.0, 8.0, 14.0, 28.0]
        w_stops, w_betas, w_yaws = [], [], []
        for wm in ws:
            rec = yaw_uni_scan[cname][f"wm_{wm:g}"]
            bp = rec["braking_phase"]
            if bp["stopping_distance_m"] is not None:
                w_stops.append(bp["stopping_distance_m"])
                w_betas.append(bp["valid_speed_peak_abs_beta_deg"])
                w_yaws.append(bp["yaw_rate_rmse_radps"])
                pts_stop.append(bp["stopping_distance_m"])
                pts_beta.append(bp["valid_speed_peak_abs_beta_deg"])
                pts_yaw.append(bp["yaw_rate_rmse_radps"])
        ax_b.plot(w_stops, w_betas, "c--.", lw=1.2, ms=5, label="D(η=0.98) w_M扫频(0.5→28)" if row_i == 0 else None, zorder=3)
        ax_r.plot(w_stops, w_yaws, "c--.", lw=1.2, ms=5, label="D(η=0.98) w_M扫频(0.5→28)" if row_i == 0 else None, zorder=3)
        for wm, s_v, b_v, y_v in zip(ws, w_stops, w_betas, w_yaws, strict=True):
            if wm in (0.5, 2.0, 14.0):
                ax_b.annotate(f"w{wm:g}", (s_v, b_v), textcoords="offset points", xytext=(-12, 4), fontsize=7, color="teal")
                ax_r.annotate(f"w{wm:g}", (s_v, y_v), textcoords="offset points", xytext=(-12, 4), fontsize=7, color="teal")

        # Pareto 前沿连线（越靠近左下角越优）
        pf_b = pareto_front_indices(pts_stop, pts_beta)
        if len(pf_b) >= 2:
            ax_b.plot([pts_stop[i] for i in pf_b], [pts_beta[i] for i in pf_b], "k:", lw=1.4,
                      label="Pareto 前沿" if row_i == 0 else None, zorder=2)
        pf_r = pareto_front_indices(pts_stop, pts_yaw)
        if len(pf_r) >= 2:
            ax_r.plot([pts_stop[i] for i in pf_r], [pts_yaw[i] for i in pf_r], "k:", lw=1.4,
                      label="Pareto 前沿" if row_i == 0 else None, zorder=2)

        ax_b.set_title(f"{titles_map[cname]} — 停距 vs 有效|β|")
        ax_b.set_xlabel("完整停车距离 (m)（越小越优）")
        ax_b.set_ylabel("有效区间(≥2 m/s)峰值 |β| (deg)")
        ax_r.set_title(f"{titles_map[cname]} — 停距 vs 横摆 RMSE")
        ax_r.set_xlabel("完整停车距离 (m)（越小越优）")
        ax_r.set_ylabel("横摆角速度跟踪 RMSE (rad/s)")
        ax_b.grid(True, alpha=0.3)
        ax_r.grid(True, alpha=0.3)

    handles, labels = axes[0, 0].get_legend_handles_labels()
    fig.legend(handles, labels, loc="upper center", ncol=5, fontsize=8.5, bbox_to_anchor=(0.5, 0.995))
    fig.suptitle("P2.5 性能权衡与 Pareto 前沿分析（理想真值反馈；注：A 组 80 km/h 因临停数值失败不记完整停距）",
                 fontsize=12, y=1.01)
    fig.tight_layout(rect=(0, 0, 1, 0.965))
    fig.savefig(out_dir / "01_pareto_tradeoff.png", bbox_inches="tight")
    plt.close(fig)


def plot_sensitivity(out_dir: Path, cases_meta: list[tuple], margin_scan: dict, yaw_uni_scan: dict):
    configure_matplotlib()
    fig, axes = plt.subplots(2, 3, figsize=(15, 8.2))
    short = {
        "ref_80_R80_mu09_d065": "主车80/μ0.9/d0.65",
        "ref_60_R80_mu09_d100": "主车60/μ0.9/d1.0",
        "gr86_60_R80_mu06_d100": "GR86 60/μ0.6/d1.0",
        "ref_40_R50_mu03_d100": "主车40/μ0.3/d1.0",
    }
    ms = [0.90, 0.92, 0.95, 0.98, 1.00]
    ws = [0.5, 1.0, 2.0, 4.0, 8.0, 14.0, 28.0]

    for cname, *_ in cases_meta:
        s_m = [margin_scan[cname][f"eta_{e:.2f}"]["braking_phase"]["stopping_distance_m"] for e in ms]
        b_m = [margin_scan[cname][f"eta_{e:.2f}"]["braking_phase"]["valid_speed_peak_abs_beta_deg"] for e in ms]
        r_m = [margin_scan[cname][f"eta_{e:.2f}"]["braking_phase"]["yaw_rate_rmse_radps"] for e in ms]
        axes[0, 0].plot(ms, s_m, "o-", label=short[cname])
        axes[0, 1].plot(ms, b_m, "o-", label=short[cname])
        axes[0, 2].plot(ms, r_m, "o-", label=short[cname])

        s_w = [yaw_uni_scan[cname][f"wm_{w:g}"]["braking_phase"]["stopping_distance_m"] for w in ws]
        b_w = [yaw_uni_scan[cname][f"wm_{w:g}"]["braking_phase"]["valid_speed_peak_abs_beta_deg"] for w in ws]
        r_w = [yaw_uni_scan[cname][f"wm_{w:g}"]["braking_phase"]["yaw_rate_rmse_radps"] for w in ws]
        axes[1, 0].plot(ws, s_w, "s-", label=short[cname])
        axes[1, 1].plot(ws, b_w, "s-", label=short[cname])
        axes[1, 2].plot(ws, r_w, "s-", label=short[cname])

    axes[0, 0].set_title("单变量 η 扫描：停车距离")
    axes[0, 0].set_ylabel("停车距离 (m)")
    axes[0, 1].set_title("单变量 η 扫描：有效区间峰值 |β|")
    axes[0, 1].set_ylabel("有效峰值 |β| (deg)")
    axes[0, 2].set_title("单变量 η 扫描：横摆 RMSE")
    axes[0, 2].set_ylabel("横摆 RMSE (rad/s)")
    for ax in axes[0]:
        ax.set_xlabel("coord_friction_margin (η，其余为 P2 基线)")
        ax.grid(True, alpha=0.3)
        ax.legend(fontsize=8)

    axes[1, 0].set_title("单变量 w_M 扫描（η=0.98）：停车距离")
    axes[1, 0].set_ylabel("停车距离 (m)")
    axes[1, 1].set_title("单变量 w_M 扫描（η=0.98）：有效区间峰值 |β|")
    axes[1, 1].set_ylabel("有效峰值 |β| (deg)")
    axes[1, 2].set_title("单变量 w_M 扫描（η=0.98）：横摆 RMSE")
    axes[1, 2].set_ylabel("横摆 RMSE (rad/s)")
    for ax in axes[1]:
        ax.set_xlabel("均匀横摆权重 w_M（w_b=1.0, η=0.98）")
        ax.set_xscale("log")
        ax.set_xticks(ws, [f"{w:g}" for w in ws])
        ax.grid(True, alpha=0.3)
        ax.legend(fontsize=8)

    fig.suptitle("P2.5 单变量参数敏感性：摩擦圆裕度 η 与横摆目标权重 w_M 独立影响", fontsize=12)
    fig.tight_layout()
    fig.savefig(out_dir / "02_single_var_sensitivity.png")
    plt.close(fig)


def plot_ablation(out_dir: Path, cases_meta: list[tuple], ablation_092: dict, ablation_098: dict):
    configure_matplotlib()
    strats = ("C", "C_cap", "D_no_ellipse", "D_mu_only", "D")
    s_labels = ["C\n传统", "C_cap\nC+摩擦圆", "D_no_ell\n纯QP", "D_mu\nQP+ηD", "D\n完整协调"]
    short = {
        "ref_80_R80_mu09_d065": "主车80/μ0.9",
        "ref_60_R80_mu09_d100": "主车60/μ0.9",
        "gr86_60_R80_mu06_d100": "GR86 60/μ0.6",
        "ref_40_R50_mu03_d100": "主车40/μ0.3",
    }
    fig, axes = plt.subplots(2, 3, figsize=(15.5, 8.8))
    x = np.arange(len(cases_meta))
    w = 0.15

    panels = [
        (axes[0, 0], "停距 (m)（η=0.98 口径）", lambda r: r["braking_phase"]["stopping_distance_m"] or 0.0, ablation_098),
        (axes[0, 1], "有效峰值 |β| (deg)（η=0.98）", lambda r: r["braking_phase"]["valid_speed_peak_abs_beta_deg"] or 0.0, ablation_098),
        (axes[0, 2], "横摆 RMSE (rad/s)（η=0.98）", lambda r: r["braking_phase"]["yaw_rate_rmse_radps"] or 0.0, ablation_098),
        (axes[1, 0], "实际轮胎平均总制动力 (N)（η=0.98）", lambda r: r["control_diagnostics"]["fx_actual_mean_N"] or 0.0, ablation_098),
        (axes[1, 1], "实际差动横摆力矩跟踪 RMSE (N·m)", lambda r: r["control_diagnostics"]["mz_fx_actual_err_rmse_nm"] or 0.0, ablation_098),
        (axes[1, 2], "制动转矩变化率 RMS (N·m/s，时长归一化)", lambda r: r["control_diagnostics"]["brake_torque_rate_rms_nmps"] or 0.0, ablation_098),
    ]
    colors = ["#ff7f0e", "#d62728", "#9467bd", "#8c564b", "#2ca02c"]
    for ax, title, getter, src in panels:
        for idx, (st, lb, col) in enumerate(zip(strats, s_labels, colors, strict=True)):
            vals = [getter(src[cname][st]) for cname, *_ in cases_meta]
            ax.bar(x + (idx - 2) * w, vals, w, label=lb.replace("\n", " "), color=col, alpha=0.88)
        ax.set_xticks(x, [short[c] for c, *_ in cases_meta], fontsize=8.5)
        ax.set_title(title)
        ax.grid(True, axis="y", alpha=0.3)
    axes[0, 0].legend(fontsize=7.5, ncol=2)
    fig.suptitle("P2.5 消融对照与对称物理指标（η=0.98 统一样本，隔离保守限幅 / QP 分配 / 联合附着耦合）", fontsize=12)
    fig.tight_layout()
    fig.savefig(out_dir / "03_ablation_decomposition.png")
    plt.close(fig)


def plot_diagnosis(out_dir: Path, diag_series: dict):
    """三组代表性工况的指令 vs 实际轮胎力深潜诊断图（含不利工况退化成因）。"""
    configure_matplotlib()
    fig, axes = plt.subplots(3, 3, figsize=(15.5, 11.2))
    order = [
        ("ref_60_R80_mu09_d100", "不利工况：主车 60 km/h, μ=0.9（为何 D 退化）"),
        ("ref_80_R80_mu09_d065", "权衡工况：主车 80 km/h, μ=0.9, d=0.65"),
        ("gr86_60_R80_mu06_d100", "改善工况：GR86 60 km/h, μ=0.6（为何 D 胜出）"),
    ]
    for r_i, (cname, label) in enumerate(order):
        c_rec = diag_series[cname]["C"]
        d92_rec = diag_series[cname]["D_092"]
        d98_rec = diag_series[cname]["D_098"]

        def _extract(rec):
            on = rec["brake_onset_tick"]
            iso = rec["iso_samples"][on + 1 :]
            tr = rec["controller_trace"][on + 1 :]
            t0 = rec["iso_samples"][on]["time_s"]
            t, fb_des, fb_alloc, fx_act, mz_des, mz_alloc, fl_cmd, fl_rem, fl_act, max_kap = (
                [], [], [], [], [], [], [], [], [], []
            )
            for s, ti in zip(iso, tr, strict=True):
                if not isinstance(ti, dict):
                    continue
                t.append(s["time_s"] - t0)
                fb_des.append(ti.get("fb_des_N", 0.0))
                fb_alloc.append(ti.get("fb_alloc_N", 0.0))
                fx_act.append(sum(-s[f"fx_{w}_N"] for w in WHEELS))
                mz_des.append(ti.get("mz_des_nm", 0.0))
                mz_alloc.append(ti.get("mz_alloc_nm", 0.0))
                fl_cmd.append(ti.get("f_cmd_fl_N", 0.0))
                fl_rem.append(ti.get("fx_rem_fl_N", np.nan))
                fl_act.append(-s["fx_fl_N"])
                slips = [max(0.0, -(s[f"kappa_{w}"] or 0.0)) for w in WHEELS]
                max_kap.append(max(slips))
            return t, fb_des, fb_alloc, fx_act, mz_des, mz_alloc, fl_cmd, fl_rem, fl_act, max_kap

        tc, c_fbd, _, c_fxa, _, _, _, _, c_fla, c_kap = _extract(c_rec)
        t92, _, d_fba, d_fxa, _, _, d_flc, d_flr, d_fla, d_kap = _extract(d92_rec)
        t98, _, _, d98_fxa, _, _, _, _, _, d98_kap = _extract(d98_rec)

        # 列 1：总制动力（期望 vs 分配指令 vs 实际轮胎总纵向力）
        ax = axes[r_i, 0]
        ax.plot(tc, c_fbd, "k:", lw=1.0, label="期望 Fb_des")
        ax.plot(tc, c_fxa, color="#ff7f0e", lw=1.3, label="C 实际 ΣFx")
        ax.plot(t92, d_fba, "--", color="#2ca02c", alpha=0.65, label="D(0.92) QP指令")
        ax.plot(t92, d_fxa, color="#2ca02c", lw=1.4, label="D(0.92) 实际 ΣFx")
        ax.plot(t98, d98_fxa, color="#17becf", lw=1.3, label="D(0.98) 实际 ΣFx")
        ax.set_title(f"{label}\n总制动力：期望 vs 指令 vs 实际")
        ax.set_ylabel("总制动力 (N)")

        # 列 2：外侧前轮 FL 指令/实际力 vs 剩余摩擦圆上限（直击退化机制）
        ax = axes[r_i, 1]
        ax.plot(t92, d_flr, "--", color="#2ca02c", alpha=0.8, label="D(0.92) FL 剩余上限 fx_rem")
        ax.plot(t92, d_flc, color="#2ca02c", lw=1.4, label="D(0.92) FL QP指令 f_cmd")
        ax.plot(t92, d_fla, ":", color="darkgreen", lw=1.3, label="D(0.92) FL 实际 Fx")
        ax.plot(tc, c_fla, color="#ff7f0e", alpha=0.85, label="C FL 实际 Fx")
        ax.set_title("外侧前轮 FL：fx_rem vs QP削减 vs 实际力")
        ax.set_ylabel("FL 纵向制动力 (N)")

        # 列 3：最大制动滑移率与横摆力矩指令对比
        ax = axes[r_i, 2]
        ax.plot(tc, c_kap, color="#ff7f0e", lw=1.2, label="C 最大制动滑移率 λ")
        ax.plot(t92, d_kap, color="#2ca02c", lw=1.2, label="D(0.92) 最大滑移率 λ")
        ax.plot(t98, d98_kap, color="#17becf", lw=1.2, label="D(0.98) 最大滑移率 λ")
        ax.axhline(0.20, color="r", ls="--", lw=0.9, label="20% 过滑移参考线")
        ax.set_title("四轮最大制动滑移率（ABS 干预区 vs 附着上限区）")
        ax.set_ylabel("最大制动滑移率 λ")

        for c_i in range(3):
            axes[r_i, c_i].set_xlabel("制动时间 t - t_onset (s)")
            axes[r_i, c_i].grid(True, alpha=0.3)
            axes[r_i, c_i].legend(fontsize=7.2)

    fig.suptitle("P2.5 指令与实际轮胎输出深度诊断：解释 D 组退化、权衡与改善的真实物理机制", fontsize=12)
    fig.tight_layout()
    fig.savefig(out_dir / "04_command_vs_actual_diagnosis.png")
    plt.close(fig)


def plot_truth_vs_ekf(out_dir: Path, cases_meta: list[tuple], ekf_compare: dict):
    configure_matplotlib()
    fig, axes = plt.subplots(1, 3, figsize=(15.2, 4.8))
    short = {
        "ref_80_R80_mu09_d065": "主车80/μ0.9",
        "ref_60_R80_mu09_d100": "主车60/μ0.9",
        "gr86_60_R80_mu06_d100": "GR86 60/μ0.6",
        "ref_40_R50_mu03_d100": "主车40/μ0.3",
    }
    x = np.arange(len(cases_meta))
    w = 0.19
    keys = [("C_truth", "C (truth)", "#ff7f0e"), ("C_ekf", "C (EKF)", "#ffbb78"),
            ("D_truth", "D (truth)", "#2ca02c"), ("D_ekf", "D (EKF)", "#98df8a")]

    for idx, (k, lb, col) in enumerate(keys):
        stops = [ekf_compare[c][k]["braking_phase"]["stopping_distance_m"] or 0.0 for c, *_ in cases_meta]
        betas = [ekf_compare[c][k]["braking_phase"]["valid_speed_peak_abs_beta_deg"] or 0.0 for c, *_ in cases_meta]
        axes[0].bar(x + (idx - 1.5) * w, stops, w, label=lb, color=col)
        axes[1].bar(x + (idx - 1.5) * w, betas, w, label=lb, color=col)

    # 右图：EKF 按轮荷比例估算侧向力相对真值 Fy 的前/后轴 RMSE
    f_err = [ekf_compare[c]["D_ekf"]["control_diagnostics"]["fy_input_front_rmse_N"] or 0.0 for c, *_ in cases_meta]
    r_err = [ekf_compare[c]["D_ekf"]["control_diagnostics"]["fy_input_rear_rmse_N"] or 0.0 for c, *_ in cases_meta]
    axes[2].bar(x - 0.18, f_err, 0.35, label="前轴 Fy 估算 RMSE (N)", color="#1f77b4")
    axes[2].bar(x + 0.18, r_err, 0.35, label="后轴 Fy 估算 RMSE (N)", color="#d62728")

    axes[0].set_title("停车距离：truth 与 sensor_ekf 分列对照（η=0.92）")
    axes[0].set_ylabel("停车距离 (m)")
    axes[1].set_title("有效峰值 |β|：truth 与 sensor_ekf 分列对照")
    axes[1].set_ylabel("有效峰值 |β| (deg)")
    axes[2].set_title("EKF 轮荷比例法估算单轮 Fy 前/后轴误差")
    axes[2].set_ylabel("单轮侧向力估算 RMSE (N)")
    for ax in axes:
        ax.set_xticks(x, [short[c] for c, *_ in cases_meta], fontsize=8.5)
        ax.grid(True, axis="y", alpha=0.3)
        ax.legend(fontsize=8)
    fig.suptitle("P2.5 真值反馈与 EKF 估计反馈独立对比及轮荷比例侧向力估算假设误差", fontsize=11.5)
    fig.tight_layout()
    fig.savefig(out_dir / "05_truth_vs_ekf_and_fy_assumptions.png")
    plt.close(fig)


def main():
    out_dir = ROOT / "logs/course-p25"
    out_dir.mkdir(parents=True, exist_ok=True)

    ref_cfg = vehicle_design("reference-rwd").config
    gr86_cfg = load_vehicle_config(GR86_CALIBRATED_PATH, REFERENCE_CAR)

    cases_meta = [
        ("ref_80_R80_mu09_d065", "reference-rwd", ref_cfg, 80.0, 80.0, 0.9, 0.65),
        ("ref_60_R80_mu09_d100", "reference-rwd", ref_cfg, 60.0, 80.0, 0.9, 1.00),
        ("gr86_60_R80_mu06_d100", "gr86-2022-premium-6mt", gr86_cfg, 60.0, 80.0, 0.6, 1.00),
        ("ref_40_R50_mu03_d100", "reference-rwd", ref_cfg, 40.0, 50.0, 0.3, 1.00),
    ]

    all_rows = []
    ablation_092 = {}
    ablation_098 = {}
    margin_scan = {}
    yaw_base_scan = {}
    yaw_uni_scan = {}
    ekf_compare = {}
    diag_series = {}
    onset_check = {}

    for cname, vid, cfg, v_kph, rad, mu, demand in cases_meta:
        onset_hashes = set()
        # 1. 消融对照（η=0.92 P2 基线口径）
        ablation_092[cname] = {}
        diag_series[cname] = {}
        for strat in ("A", "B", "C", "C_cap", "D_no_ellipse", "D_mu_only", "D"):
            keep = strat in ("C", "D") and cname != "ref_40_R50_mu03_d100"
            rec = run_eval(
                vid, cfg, strat, speed_kph=v_kph, radius_m=rad, friction=mu, brake_demand=demand,
                params=ControllerParams(coord_friction_margin=0.92), keep_series=keep,
            )
            if keep:
                diag_series[cname]["C" if strat == "C" else "D_092"] = rec
                rec = {k: v for k, v in rec.items() if k not in ("iso_samples", "controller_trace")}
            ablation_092[cname][strat] = rec
            onset_hashes.add(rec["brake_onset_state_sha256"])
            all_rows.append(flatten_row("ablation_eta092", cname, strat, rec))

        # 2. 消融对照（η=0.98 较小保守裕度口径，检验消融结论对 η 的稳健性）
        ablation_098[cname] = {}
        for strat in ("C", "C_cap", "D_no_ellipse", "D_mu_only", "D"):
            keep = strat == "D" and cname != "ref_40_R50_mu03_d100"
            rec = run_eval(
                vid, cfg, strat, speed_kph=v_kph, radius_m=rad, friction=mu, brake_demand=demand,
                params=ControllerParams(coord_friction_margin=0.98), keep_series=keep,
            )
            if keep:
                diag_series[cname]["D_098"] = rec
                rec = {k: v for k, v in rec.items() if k not in ("iso_samples", "controller_trace")}
            ablation_098[cname][strat] = rec
            onset_hashes.add(rec["brake_onset_state_sha256"])
            all_rows.append(flatten_row("ablation_eta098", cname, strat, rec))

        # 3. 单变量 coord_friction_margin 扫描（其余参数严格固定于 P2 基线）
        margin_scan[cname] = {}
        for eta in (0.90, 0.92, 0.95, 0.98, 1.00):
            if eta == 0.92:
                rec = ablation_092[cname]["D"]
            elif eta == 0.98:
                rec = ablation_098[cname]["D"]
            else:
                rec = run_eval(
                    vid, cfg, "D", speed_kph=v_kph, radius_m=rad, friction=mu, brake_demand=demand,
                    params=ControllerParams(coord_friction_margin=eta),
                )
                onset_hashes.add(rec["brake_onset_state_sha256"])
            margin_scan[cname][f"eta_{eta:.2f}"] = rec
            all_rows.append(flatten_row("scan_margin_base", cname, f"D_eta_{eta:.2f}", rec))

        # 4a. 单变量仅改 weight_yaw（保持 η=0.92, weight_yaw_high_risk=36.0 不变）
        yaw_base_scan[cname] = {}
        for wy in (1.0, 4.0, 14.0, 28.0):
            if wy == 14.0:
                rec = ablation_092[cname]["D"]
            else:
                rec = run_eval(
                    vid, cfg, "D", speed_kph=v_kph, radius_m=rad, friction=mu, brake_demand=demand,
                    params=ControllerParams(coord_friction_margin=0.92, weight_yaw=wy, weight_yaw_high_risk=36.0),
                )
                onset_hashes.add(rec["brake_onset_state_sha256"])
            yaw_base_scan[cname][f"wy_{wy:g}"] = rec
            all_rows.append(flatten_row("scan_wy_only_eta092", cname, f"D_wy_{wy:g}", rec))

        # 4b. 单变量均匀横摆权重比 w_M/w_b（固定 η=0.98, weight_yaw == weight_yaw_high_risk == w_M）
        yaw_uni_scan[cname] = {}
        for wm in (0.5, 1.0, 2.0, 4.0, 8.0, 14.0, 28.0):
            rec = run_eval(
                vid, cfg, "D", speed_kph=v_kph, radius_m=rad, friction=mu, brake_demand=demand,
                params=ControllerParams(coord_friction_margin=0.98, weight_yaw=wm, weight_yaw_high_risk=wm),
            )
            onset_hashes.add(rec["brake_onset_state_sha256"])
            yaw_uni_scan[cname][f"wm_{wm:g}"] = rec
            all_rows.append(flatten_row("scan_wm_uniform_eta098", cname, f"D_wm_{wm:g}", rec))

        # 5. truth vs sensor_ekf 分列对照（C、C_cap、D，固定 η=0.92 基线）
        ekf_compare[cname] = {
            "C_truth": ablation_092[cname]["C"],
            "C_cap_truth": ablation_092[cname]["C_cap"],
            "D_truth": ablation_092[cname]["D"],
        }
        for strat in ("C", "C_cap", "D"):
            rec = run_eval(
                vid, cfg, strat, speed_kph=v_kph, radius_m=rad, friction=mu, brake_demand=demand,
                feedback_source="sensor_ekf", params=ControllerParams(coord_friction_margin=0.92),
            )
            onset_hashes.add(rec["brake_onset_state_sha256"])
            ekf_compare[cname][f"{strat}_ekf"] = rec
            all_rows.append(flatten_row("ekf_eta092", cname, f"{strat}_ekf", rec))

        onset_check[cname] = {
            "onset_state_identical": len(onset_hashes) == 1,
            "onset_state_sha256": next(iter(onset_hashes)),
        }

    # 生成 5 组分析图表
    plot_pareto(out_dir, cases_meta, ablation_092, ablation_098, margin_scan, yaw_uni_scan)
    plot_sensitivity(out_dir, cases_meta, margin_scan, yaw_uni_scan)
    plot_ablation(out_dir, cases_meta, ablation_092, ablation_098)
    plot_diagnosis(out_dir, diag_series)
    plot_truth_vs_ekf(out_dir, cases_meta, ekf_compare)

    with (out_dir / "p25_all_runs.csv").open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(all_rows[0].keys()))
        writer.writeheader()
        writer.writerows(all_rows)

    summary = {
        "schema": "course-p25-ablation-v1",
        "dataset_role": "p25_analysis_tuning_set",
        "runtime": runtime_fingerprint(),
        "onset_check": onset_check,
        "ablation_eta092": ablation_092,
        "ablation_eta098": ablation_098,
        "margin_scan": margin_scan,
        "yaw_base_scan_eta092": yaw_base_scan,
        "yaw_uniform_scan_eta098": yaw_uni_scan,
        "truth_vs_sensor_ekf_eta092": ekf_compare,
    }
    (out_dir / "p25_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
        encoding="utf-8",
    )
    print(json.dumps({
        "output": str(out_dir),
        "total_rows": len(all_rows),
        "all_onset_identical": all(v["onset_state_identical"] for v in onset_check.values()),
    }, ensure_ascii=False))


if __name__ == "__main__":
    main()
