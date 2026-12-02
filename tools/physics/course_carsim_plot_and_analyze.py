"""CarSim 8.02 27-DOF 大规模验证结果深度统计与 6 张出版级高清对比图生成器。

读取 CoastalDrive/logs/course-carsim-verify/ 下全部原始数据（V1/V2/V3/V4）及
归档 P4-D 数据，生成 6 张高分辨率中文字体规范实图（DengXian + STIX，无压字）：
  - 01_platform_fidelity_parity.png         (平台保真度：M1 vs M2 vs CarSim 27-DOF)
  - 02_carsim_m3a_generational_matrix.png   (M3A 孪生车五策略代际矩阵 + 极端热力图)
  - 03_carsim_feedback_mc_and_waveforms.png (三档反馈闭环 + 5 种子蒙特卡洛 + E2/E3 时域波形)
  - 04_carsim_actuator_lag_robustness.png   (四档执行器时滞扫参跨三车型鲁棒性)
  - 05_carsim_full_domain_envelope.png      (Suite V3 大规模 4D 全工况网格包络与 Pareto)
  - 06_carsim_cross_vehicle_generalization.png (M3A / M3B B-Class / M3C D-Class 零调参跨车泛化)
"""

from __future__ import annotations

import csv
import json
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = ROOT / "logs" / "course-carsim-verify"
FIG_DIR = DATA_DIR / "figures"
FIG_DIR.mkdir(parents=True, exist_ok=True)
P4D_M1_CSV = ROOT / "logs" / "course-p4-final" / "p4d_matrix1_generation.csv"

STRATEGIES = ("A", "B", "C", "D_v3", "D_v4")
ST_LABELS = {"A": "A 无控", "B": "B 单独ABS", "C": "C 非协调", "D_v3": "D v3.0(正圆)", "D_v4": "D v4.0(软椭圆)"}
ST_COLORS = {"A": "#7F8C8D", "B": "#5DADE2", "C": "#E67E22", "D_v3": "#8E44AD", "D_v4": "#1E8449"}


def configure_matplotlib() -> None:
    plt.rcParams["font.sans-serif"] = ["DengXian", "Microsoft YaHei", "DejaVu Sans"]
    plt.rcParams["axes.unicode_minus"] = False
    plt.rcParams["mathtext.fontset"] = "stix"
    plt.rcParams["figure.dpi"] = 180
    plt.rcParams["axes.grid"] = True
    plt.rcParams["grid.alpha"] = 0.25
    plt.rcParams["axes.spines.top"] = False
    plt.rcParams["axes.spines.right"] = False


def load_csv(path: Path) -> list[dict]:
    with path.open("r", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def fval(row: dict, key: str, default: float = 0.0) -> float:
    v = row.get(key, "")
    if v in ("", "None", None):
        return default
    return float(v)


def bval(row: dict, key: str) -> bool:
    return str(row.get(key, "")).lower() == "true"


# ---------------------------------------------------------------------------
# 图 1：自研平台保真度对标（M1 / M2 vs CarSim 8.02 27-DOF）
# ---------------------------------------------------------------------------

def plot_fig1_platform_fidelity() -> None:
    v1 = json.loads((DATA_DIR / "v1_platform_fidelity.json").read_text(encoding="utf-8"))
    v2_rows = load_csv(DATA_DIR / "v2_m3a_matrix1_generation.csv")
    p4d_rows = load_csv(P4D_M1_CSV) if P4D_M1_CSV.is_file() else []

    fig, axes = plt.subplots(2, 2, figsize=(14.5, 10.2))
    fig.suptitle(
        "图 1  自研仿真平台（CoastalDrive M1 / 7-DOF M2）与商业多体标杆 CarSim 8.02 27-DOF 保真度对标",
        fontsize=14, fontweight="bold", y=0.985,
    )

    # (a) V1-A 直线制动停距散点对标 (18 组)
    ax = axes[0, 0]
    by_k = {(r["model"], r["speed_kph"], r["mu"], r["strategy"]): r for r in v1["v1a_straight_records"]}
    cs_s, m1_s, m2_s = [], [], []
    for spd in (60.0, 80.0, 100.0):
        for mu in (0.9, 0.6, 0.3):
            for st in ("A", "B"):
                cs_s.append(by_k[("CarSim_27DOF", spd, mu, st)]["stopping_m"])
                m1_s.append(by_k[("M1_CoastalDrive", spd, mu, st)]["stopping_m"])
                m2_s.append(by_k[("M2_7DOF_Pac52", spd, mu, st)]["stopping_m"])
    hi = max(max(cs_s), max(m1_s), max(m2_s)) * 1.06
    xs = np.linspace(0, hi, 100)
    ax.plot(xs, xs, "k--", lw=1.2, alpha=0.7, label="理想一致线 y = x")
    ax.fill_between(xs, xs * 0.95, xs * 1.05, color="#BDC3C7", alpha=0.22, label="±5% 误差带")
    s1 = v1["v1a_straight_summary"]
    ax.scatter(cs_s, m1_s, s=55, color="#2980B9", marker="o", alpha=0.88,
               label=f"M1 3D (r={s1['m1_vs_carsim_stop_pearson_r']:.4f}, MAPE={s1['m1_vs_carsim_stop_mape_pct']:.1f}%)")
    ax.scatter(cs_s, m2_s, s=55, color="#E67E22", marker="^", alpha=0.88,
               label=f"M2 7-DOF (r={s1['m2_vs_carsim_stop_pearson_r']:.4f}, MAPE={s1['m2_vs_carsim_stop_mape_pct']:.1f}%)")
    ax.set_xlabel("CarSim 27-DOF 直线制动停距 (m)")
    ax.set_ylabel("自研平台停距 (m)")
    ax.set_title("(a) 直线制动停距对标（60–100 km/h × μ=0.3–0.9 × A/B，18 组）")
    ax.legend(fontsize=8.5, loc="upper left")

    # (b) V1-B 定半径稳态回转扫速对标 (R=80 m, 30-80 km/h)
    ax = axes[0, 1]
    ss = v1["v1b_steady_circle"]
    spds = [r["speed_kph"] for r in ss["carsim"]]
    ax2 = ax.twinx()
    ax2.spines["top"].set_visible(False)
    l1 = ax.plot(spds, [r["ay_mps2"] for r in ss["carsim"]], "ko-", lw=2.0, label="ay: CarSim 27-DOF")
    l2 = ax.plot(spds, [r["ay_mps2"] for r in ss["m1"]], "s--", color="#2980B9", lw=1.7, label="ay: M1 CoastalDrive")
    l3 = ax.plot(spds, [r["ay_mps2"] for r in ss["m2"]], "^:", color="#E67E22", lw=1.7, label="ay: M2 7-DOF")
    l4 = ax2.plot(spds, [r["dfz_lat_N"] for r in ss["carsim"]], "k-", lw=1.5, alpha=0.55, label="ΔFz_lat: CarSim")
    l5 = ax2.plot(spds, [r["dfz_lat_N"] for r in ss["m1"]], "s-", color="#16A085", lw=1.4, alpha=0.8, label="ΔFz_lat: M1")
    l6 = ax2.plot(spds, [r["dfz_lat_N"] for r in ss["m2"]], "^-", color="#D35400", lw=1.4, alpha=0.8, label="ΔFz_lat: M2")
    ax.set_xlabel("定圆稳态车速 (km/h，R = 80 m)")
    ax.set_ylabel("稳态侧向加速度 |ay| (m/s²)")
    ax2.set_ylabel("横向载荷转移 ΔFz_lat (N)", color="#16A085")
    ax.set_title("(b) 定半径稳态回转侧向加速度与载荷转移对标")
    lns = l1 + l2 + l3 + l4 + l5 + l6
    ax.legend(lns, [l.get_label() for l in lns], fontsize=8.0, loc="upper left", ncol=2)

    # (c) V1-C 阶跃转向瞬态横摆率波形对标 (60 & 80 km/h)
    ax = axes[1, 0]
    step_list = v1["v1c_step_steer"]
    c_pairs = [("#2C3E50", "#2980B9"), ("#7B241C", "#E67E22")]
    for idx_case, (sr, (c_cs, c_m2)) in enumerate(zip([step_list[0], step_list[2]], c_pairs)):
        ts = sr["timeseries"]
        lbl_tag = f"{int(sr['speed_kph'])}kph, δ={sr['wheel_ss_deg']:.2f}°"
        ax.plot(ts["t"], [-x for x in ts["r_carsim"]], "-", color=c_cs, lw=2.1, label=f"CarSim 27-DOF ({lbl_tag})")
        ax.plot(ts["t"], [-x for x in ts["r_m2"]], "--", color=c_m2, lw=1.8,
                label=f"M2 7-DOF ({lbl_tag}, r={sr['yaw_wave_pearson_r']:.4f})")
    ax.set_xlabel("仿真时间 t (s)")
    ax.set_ylabel("横摆角速度幅值 |r| (rad/s)")
    ax.set_title("(c) 阶跃转向瞬态横摆响应对标（同实测前轮转角输入）")
    ax.legend(fontsize=8.2, loc="lower right")

    # (d) V2-M1 110 组弯道制动配对停距三平台散点相关性
    ax = axes[1, 1]
    arch = {(r["model"], r["case_id"], r["strategy"]): r for r in p4d_rows}
    m3_map = {(r["case_id"], r["strategy"]): r for r in v2_rows}
    for ref_m, col, mk, lbl in (
        ("M1_pacejka52", "#2980B9", "o", "M1 CoastalDrive 3D"),
        ("M2_CarSimPac52", "#E67E22", "^", "M2 独立 7-DOF"),
    ):
        xs_p, ys_p = [], []
        for (cid, st), rc in m3_map.items():
            rr = arch.get((ref_m, cid, st))
            if rr is None or rc["stopping_m"] in ("", "None") or rr["stopping_m"] in ("", "None"):
                continue
            xs_p.append(float(rc["stopping_m"]))
            ys_p.append(float(rr["stopping_m"]))
        if xs_p:
            r_val = float(np.corrcoef(xs_p, ys_p)[0, 1])
            mae_val = float(np.mean(np.abs(np.array(ys_p) - np.array(xs_p))))
            ax.scatter(xs_p, ys_p, s=34, color=col, marker=mk, alpha=0.72,
                       label=f"{lbl} vs CarSim (n={len(xs_p)}, r={r_val:.4f}, MAE={mae_val:.2f}m)")
    hi_d = 120.0
    ax.plot([0, hi_d], [0, hi_d], "k--", lw=1.1, alpha=0.65, label="y = x")
    ax.set_xlim(0, hi_d)
    ax.set_ylim(0, hi_d)
    ax.set_xlabel("CarSim 27-DOF (M3A) 弯道制动停距 (m)")
    ax.set_ylabel("自研平台弯道制动停距 (m)")
    ax.set_title("(d) 弯道制动全量 22 工况×5 策略配对停距跨平台相关性")
    ax.legend(fontsize=8.3, loc="upper left")

    plt.tight_layout(rect=(0, 0, 1, 0.96))
    fig.savefig(FIG_DIR / "01_platform_fidelity_parity.png", dpi=180)
    plt.close(fig)


# ---------------------------------------------------------------------------
# 图 2：CarSim 27-DOF 孪生车（M3A）五策略代际矩阵 + 10 组极端工况热力图
# ---------------------------------------------------------------------------

def plot_fig2_m3a_generation() -> None:
    summary = json.loads((DATA_DIR / "carsim_large_scale_summary.json").read_text(encoding="utf-8"))
    gen = summary["suites"]["V2_M3A"]["matrix1_generation"]
    rows = load_csv(DATA_DIR / "v2_m3a_matrix1_generation.csv")

    fig, axes = plt.subplots(2, 2, figsize=(15.0, 10.4))
    fig.suptitle(
        f"图 2  CarSim 8.02 27-DOF 孪生车（M3A）五策略代际对照（12 常规 + 10 极端，起点 SHA-256 一致 {gen['onset_sha256_consistent']}）",
        fontsize=13.5, fontweight="bold", y=0.985,
    )

    x = np.arange(len(STRATEGIES))
    w = 0.36
    # (a) 失稳率对比
    ax = axes[0, 0]
    reg_inst = [gen["regular"][s]["instab_rate_pct"] for s in STRATEGIES]
    ext_inst = [gen["extreme"][s]["instab_rate_pct"] for s in STRATEGIES]
    b1 = ax.bar(x - w / 2, reg_inst, w, color="#5DADE2", label="12 常规留出工况")
    b2 = ax.bar(x + w / 2, ext_inst, w, color="#C0392B", label="10 极端工况 (E1–E4)")
    for bars in (b1, b2):
        for bar in bars:
            h = bar.get_height()
            ax.text(bar.get_x() + bar.get_width() / 2, h + 1.5, f"{h:.0f}%", ha="center", va="bottom", fontsize=8.5)
    ax.set_xticks(x)
    ax.set_xticklabels([ST_LABELS[s] for s in STRATEGIES], fontsize=9)
    ax.set_ylim(0, 112)
    ax.set_ylabel("物理失稳率 (|β|≥15°, %)")
    ax.set_title("(a) 常规 vs 极端工况失稳率代际对比")
    ax.legend(fontsize=9)

    # (b) 平均停距对比
    ax = axes[0, 1]
    reg_stop = [gen["regular"][s]["mean_stop_m"] or 0.0 for s in STRATEGIES]
    ext_stop = [gen["extreme"][s]["mean_stop_m"] or 0.0 for s in STRATEGIES]
    b1 = ax.bar(x - w / 2, reg_stop, w, color="#3498DB", label="12 常规均值")
    b2 = ax.bar(x + w / 2, ext_stop, w, color="#1E8449", label="10 极端均值")
    for bars in (b1, b2):
        for bar in bars:
            h = bar.get_height()
            ax.text(bar.get_x() + bar.get_width() / 2, h + 1.0, f"{h:.1f}", ha="center", va="bottom", fontsize=8.5)
    ax.set_xticks(x)
    ax.set_xticklabels([ST_LABELS[s] for s in STRATEGIES], fontsize=9)
    ax.set_ylim(0, max(max(reg_stop), max(ext_stop)) * 1.18)
    ax.set_ylabel("平均制动距离 (m)")
    ax.set_title("(b) 平均制动停距（D v4.0 软约束椭圆相对 v3.0 显著收回停距）")
    ax.legend(fontsize=9)

    # (c) 极端工况：平均峰值 |β| 与 横摆 RMSE 双轴对比
    ax = axes[1, 0]
    ax2 = ax.twinx()
    ax2.spines["top"].set_visible(False)
    ext_beta = [gen["extreme"][s]["mean_peak_beta_deg"] or 0.0 for s in STRATEGIES]
    ext_yaw = [gen["extreme"][s]["mean_yaw_rmse"] or 0.0 for s in STRATEGIES]
    bars = ax.bar(x - 0.18, ext_beta, 0.36, color=[ST_COLORS[s] for s in STRATEGIES], alpha=0.85, label="均值峰值 |β| (°)")
    ax2.plot(x + 0.18, ext_yaw, "ko-", lw=2.0, markersize=7, label="横摆率 RMSE (rad/s)")
    ax.axhline(15.0, color="#C0392B", ls="--", lw=1.2, label="失稳红线 15°")
    for i, b in enumerate(bars):
        ax.text(b.get_x() + b.get_width() / 2, b.get_height() + 0.8, f"{ext_beta[i]:.1f}°", ha="center", va="bottom", fontsize=8.2)
    for i, yv in enumerate(ext_yaw):
        ax2.text(x[i] + 0.18, yv + max(ext_yaw) * 0.04, f"{yv:.3f}", ha="center", va="bottom", fontsize=8.0, color="#1C2833")
    ax.set_xticks(x)
    ax.set_xticklabels([ST_LABELS[s] for s in STRATEGIES], fontsize=9)
    ax.set_ylabel("极端工况均值峰值 |β| (°)")
    ax2.set_ylabel("极端工况横摆率 RMSE (rad/s)")
    ax.set_ylim(0, max(ext_beta) * 1.25)
    ax2.set_ylim(0, max(ext_yaw) * 1.32)
    ax.set_title("(c) 极端工况（E1–E4）侧滑抑制与横摆跟踪精度")
    h1, l1 = ax.get_legend_handles_labels()
    h2, l2 = ax2.get_legend_handles_labels()
    ax.legend(h1 + h2, l1 + l2, fontsize=8.3, loc="upper right")

    # (d) 10 组极端工况逐算例峰值 |β| 热力图
    ax = axes[1, 1]
    ext_cases = []
    for r in rows:
        if r["pool"] == "extreme" and r["case_id"] not in ext_cases:
            ext_cases.append(r["case_id"])
    rmap = {(r["case_id"], r["strategy"]): r for r in rows if r["pool"] == "extreme"}
    mat = np.zeros((len(ext_cases), len(STRATEGIES)))
    for i, cid in enumerate(ext_cases):
        for j, st in enumerate(STRATEGIES):
            mat[i, j] = fval(rmap[(cid, st)], "valid_peak_beta_deg")
    im = ax.imshow(np.clip(mat, 0, 35.0), cmap="RdYlGn_r", aspect="auto", vmin=0, vmax=35.0)
    ax.set_xticks(np.arange(len(STRATEGIES)))
    ax.set_xticklabels([ST_LABELS[s] for s in STRATEGIES], fontsize=8.5)
    short_names = [
        c.replace("E1_downhill_", "E1下坡").replace("E2_mudrop_", "E2骤降")
         .replace("E3_split_", "E3对开").replace("E4_evade_", "E4避险")
        for c in ext_cases
    ]
    ax.set_yticks(np.arange(len(ext_cases)))
    ax.set_yticklabels(short_names, fontsize=8.2)
    for i in range(len(ext_cases)):
        for j in range(len(STRATEGIES)):
            val = mat[i, j]
            flag = "!" if val >= 15.0 else ""
            txt_c = "white" if val >= 20.0 else "#1B2631"
            ax.text(j, i, f"{val:.1f}°{flag}", ha="center", va="center", fontsize=7.8, fontweight="bold" if val >= 15.0 else "normal", color=txt_c)
    ax.set_title("(d) 10 组极端工况逐项峰值 |β| 热力图（! 表示 ≥15° 物理失稳）")
    cbar = fig.colorbar(im, ax=ax, fraction=0.042, pad=0.02)
    cbar.set_label("峰值 |β| (°，色条上限 35°)", fontsize=8.5)

    plt.tight_layout(rect=(0, 0, 1, 0.96))
    fig.savefig(FIG_DIR / "02_carsim_m3a_generational_matrix.png", dpi=180)
    plt.close(fig)


# ---------------------------------------------------------------------------
# 图 3：CarSim 27-DOF 三档闭环反馈 + 5 种子蒙特卡洛 + E3/E2 真实波形
# ---------------------------------------------------------------------------

def plot_fig3_feedback_and_waveforms() -> None:
    rows = load_csv(DATA_DIR / "v2_m3a_matrix2_feedback_mc.csv")
    ts_list = json.loads((DATA_DIR / "v2_representative_timeseries.json").read_text(encoding="utf-8"))

    fig, axes = plt.subplots(2, 2, figsize=(15.0, 10.4))
    fig.suptitle(
        "图 3  CarSim 8.02 27-DOF 闭环感知验证：blind / 独立观测器 (5 种子蒙特卡洛含车规噪声) / truth",
        fontsize=13.5, fontweight="bold", y=0.985,
    )

    fcases = []
    for r in rows:
        if r["case_id"] not in fcases:
            fcases.append(r["case_id"])
    flabels = [
        c.replace("F1_reg_dry_75_R80_mu09", "F1 干路\n(0.90)")
         .replace("F2_reg_wet_70_R80_mu06", "F2 湿路\n(0.60)")
         .replace("F3_reg_ice_50_R80_mu03", "F3 冰雪\n(0.30)")
         .replace("F4_E1_downhill_10_wet", "F4 下坡\n(10%湿)")
         .replace("F5_E2_mudrop_09_to_03", "F5 骤降\n(0.9→0.3)")
         .replace("F6_E3_split_outer_wet", "F6 外湿\n对开")
         .replace("F7_E3_split_inner_wet", "F7 内湿\n对开")
        for c in fcases
    ]

    def get_metric(cid: str, st: str, fb: str, key: str) -> tuple[float, float, float]:
        vals = [fval(r, key) for r in rows if r["case_id"] == cid and r["strategy"] == st and r["feedback_source"] == fb]
        if not vals:
            return 0.0, 0.0, 0.0
        return float(np.mean(vals)), float(np.min(vals)), float(np.max(vals))

    x = np.arange(len(fcases))
    w = 0.20

    # (a) 峰值 |β| 对比（含 5 种子误差棒）
    ax = axes[0, 0]
    for idx_g, (st, fb, lbl, col) in enumerate((
        ("C", "truth", "C 非协调 (truth)", "#E67E22"),
        ("D_v4", "blind", "D v4.0 (blind 盲视)", "#7F8C8D"),
        ("D_v4", "observer", "D v4.0 (观测器·5种子均值±极差)", "#2980B9"),
        ("D_v4", "truth", "D v4.0 (truth 真值上限)", "#1E8449"),
    )):
        means, lo, hi = [], [], []
        for cid in fcases:
            m, mn, mx = get_metric(cid, st, fb, "valid_peak_beta_deg")
            means.append(m)
            lo.append(max(0.0, m - mn))
            hi.append(max(0.0, mx - m))
        pos = x + (idx_g - 1.5) * w
        yerr = [lo, hi] if fb == "observer" else None
        ax.bar(pos, means, w, color=col, alpha=0.88, yerr=yerr, capsize=3, label=lbl)
    ax.axhline(15.0, color="#C0392B", ls="--", lw=1.2, label="失稳阈值 15°")
    ax.set_xticks(x)
    ax.set_xticklabels(flabels, fontsize=8.3)
    ax.set_ylabel("有效峰值 |β| (°)")
    ax.set_ylim(0, min(95.0, max(25.0, ax.get_ylim()[1] * 1.12)))
    ax.set_title("(a) 七工况三档反馈峰值 |β| 与 5 种子车规噪声鲁棒性")
    ax.legend(fontsize=8.0, loc="upper left")

    # (b) 横摆率 RMSE 对比
    ax = axes[0, 1]
    for idx_g, (st, fb, lbl, col) in enumerate((
        ("C", "truth", "C 非协调 (truth)", "#E67E22"),
        ("D_v4", "blind", "D v4.0 (blind)", "#7F8C8D"),
        ("D_v4", "observer", "D v4.0 (观测器·5种子)", "#2980B9"),
        ("D_v4", "truth", "D v4.0 (truth)", "#1E8449"),
    )):
        means, lo, hi = [], [], []
        for cid in fcases:
            m, mn, mx = get_metric(cid, st, fb, "yaw_rmse_radps")
            means.append(m)
            lo.append(max(0.0, m - mn))
            hi.append(max(0.0, mx - m))
        pos = x + (idx_g - 1.5) * w
        yerr = [lo, hi] if fb == "observer" else None
        ax.bar(pos, means, w, color=col, alpha=0.88, yerr=yerr, capsize=3, label=lbl)
    ax.set_xticks(x)
    ax.set_xticklabels(flabels, fontsize=8.3)
    ax.set_ylabel("统一真值参考横摆率 RMSE (rad/s)")
    ax.set_title("(b) 七工况横摆跟踪精度（独立观测器显著逼近 truth 上限）")
    ax.legend(fontsize=8.0, loc="upper left")

    # (c) CarSim 真实波形：E3 外湿对开 |β(t)| 与观测器左右分轮 μ 辨识
    ax = axes[1, 0]
    ax2 = ax.twinx()
    ax2.spines["top"].set_visible(False)
    e3_items = [it for it in ts_list if it["case_id"] == "TS_E3_outer"]
    for it in e3_items:
        ts = it["timeseries"]
        t = [p["t"] for p in ts]
        b = [abs(p["beta_deg"]) for p in ts]
        if it["strategy"] == "C":
            ax.plot(t, b, "-", color="#E67E22", lw=2.0, label=f"C 非协调 |β| (峰 {it['valid_peak_beta_deg']:.1f}° 失控)")
        elif it["feedback_source"] == "truth":
            ax.plot(t, b, "-", color="#1E8449", lw=2.0, label=f"D v4.0 truth |β| (峰 {it['valid_peak_beta_deg']:.1f}°)")
        else:
            ax.plot(t, b, "-", color="#2980B9", lw=2.2, label=f"D v4.0 observer |β| (峰 {it['valid_peak_beta_deg']:.1f}°)")
            ax2.plot(t, [p["mu_fl"] for p in ts], "--", color="#8E44AD", lw=1.6, label="观测器外侧轮 μ_FL (真值 0.25)")
            ax2.plot(t, [p["mu_fr"] for p in ts], ":", color="#16A085", lw=1.6, label="观测器内侧轮 μ_FR (真值 0.85)")
    ax.axhline(15.0, color="#C0392B", ls="--", lw=1.0, alpha=0.7)
    ax.set_xlim(0.0, 7.5)
    ax.set_xlabel("制动时间 t (s，聚焦 0–7.5 s 核心制动瞬态)")
    ax.set_ylabel("质心侧偏角幅值 |β| (°)")
    ax2.set_ylabel("分轮估计附着系数 μ_hat (-)", color="#8E44AD")
    ax2.set_ylim(0.0, 1.15)
    ax.set_title("(c) CarSim 实测波形：E3 外侧踩水对开 (0.25/0.85) 救车与分轮附着分离")
    h1, l1 = ax.get_legend_handles_labels()
    h2, l2 = ax2.get_legend_handles_labels()
    ax.legend(h1 + h2, l1 + l2, fontsize=7.6, loc="upper right")

    # (d) CarSim 真实波形：E2 附着骤降 (0.9->0.3)
    ax = axes[1, 1]
    ax2 = ax.twinx()
    ax2.spines["top"].set_visible(False)
    e2_items = [it for it in ts_list if it["case_id"] == "TS_E2_mudrop"]
    for it in e2_items:
        ts = it["timeseries"]
        t = [p["t"] for p in ts]
        b = [abs(p["beta_deg"]) for p in ts]
        if it["strategy"] == "C":
            ax.plot(t, b, "-", color="#E67E22", lw=1.8, label=f"C 非协调 |β| ({it['valid_peak_beta_deg']:.1f}°)")
        elif it["feedback_source"] == "blind":
            ax.plot(t, b, "--", color="#7F8C8D", lw=1.8, label=f"D v4.0 blind |β| ({it['valid_peak_beta_deg']:.1f}°)")
        elif it["feedback_source"] == "truth":
            ax.plot(t, b, "-", color="#1E8449", lw=1.9, label=f"D v4.0 truth |β| ({it['valid_peak_beta_deg']:.1f}°)")
        else:
            ax.plot(t, b, "-", color="#2980B9", lw=2.2, label=f"D v4.0 observer |β| ({it['valid_peak_beta_deg']:.1f}°)")
            mu_mean = [0.25 * (p["mu_fl"] + p["mu_fr"] + p["mu_rl"] + p["mu_rr"]) for p in ts]
            ax2.plot(t, mu_mean, "--", color="#8E44AD", lw=1.7, label="观测器均值 μ_hat (真值 0.90→0.30)")
    ax.axvline(0.15, color="#34495E", ls=":", lw=1.2, label="t=0.15s 路面骤降")
    ax.set_xlim(0.0, 7.5)
    ax.set_xlabel("制动时间 t (s，聚焦 0–7.5 s 核心制动瞬态)")
    ax.set_ylabel("质心侧偏角幅值 |β| (°)")
    ax2.set_ylabel("估计路面附着均值 μ_hat (-)", color="#8E44AD")
    ax2.set_ylim(0.0, 1.15)
    ax.set_title("(d) CarSim 实测波形：E2 弯中附着骤降 (0.90→0.30) 辨识收敛与抑制")
    h1, l1 = ax.get_legend_handles_labels()
    h2, l2 = ax2.get_legend_handles_labels()
    ax.legend(h1 + h2, l1 + l2, fontsize=7.6, loc="upper right")

    plt.tight_layout(rect=(0, 0, 1, 0.96))
    fig.savefig(FIG_DIR / "03_carsim_feedback_mc_and_waveforms.png", dpi=180)
    plt.close(fig)


# ---------------------------------------------------------------------------
# 图 4：CarSim 27-DOF 四档制动执行器时滞扫参跨三车型鲁棒性
# ---------------------------------------------------------------------------

def plot_fig4_actuator_lag() -> None:
    summary = json.loads((DATA_DIR / "carsim_large_scale_summary.json").read_text(encoding="utf-8"))
    tiers = ("EMB", "EHB_nom", "Hyd_trad", "Hyd_severe")
    tlabels = ["EMB 线控\n(15/0 ms)", "EHB 标称\n(50/16.7 ms)", "传统液压\n(100/33.3 ms)", "恶劣液压\n(150/50 ms)"]
    x = np.arange(len(tiers))

    models = [
        ("V2_M3A", "M3A 孪生(Pac5.2)", "#1E8449", "#E67E22", "o"),
        ("V4_M3B_CarSim_BClass", "M3B 原厂 B-Class", "#2980B9", "#D35400", "s"),
        ("V4_M3C_CarSim_DClass", "M3C 原厂 D-Class", "#8E44AD", "#C0392B", "^"),
    ]

    fig, axes = plt.subplots(1, 3, figsize=(15.5, 5.2))
    fig.suptitle(
        "图 4  CarSim 8.02 27-DOF 四档制动执行器时滞扫参（EMB → 恶劣液压）跨三车型鲁棒性验证",
        fontsize=13.2, fontweight="bold", y=0.985,
    )

    for key_s, mlbl, c_d, c_c, mk in models:
        lag = summary["suites"][key_s]["matrix3_actuator_lag"]
        axes[0].plot(x, [lag["C"][t]["mean_yaw_rmse"] for t in tiers], "--", marker=mk, color=c_c, lw=1.7, alpha=0.85, label=f"C: {mlbl}")
        axes[0].plot(x, [lag["D_v4"][t]["mean_yaw_rmse"] for t in tiers], "-", marker=mk, color=c_d, lw=2.2, label=f"D v4.0: {mlbl}")

        axes[1].plot(x, [lag["C"][t]["mean_peak_beta_deg"] for t in tiers], "--", marker=mk, color=c_c, lw=1.7, alpha=0.85, label=f"C: {mlbl}")
        axes[1].plot(x, [lag["D_v4"][t]["mean_peak_beta_deg"] for t in tiers], "-", marker=mk, color=c_d, lw=2.2, label=f"D v4.0: {mlbl}")

        axes[2].plot(x, [lag["C"][t]["mean_conflict_dur_s"] for t in tiers], "--", marker=mk, color=c_c, lw=1.7, alpha=0.85, label=f"C: {mlbl}")
        axes[2].plot(x, [lag["D_v4"][t]["mean_conflict_dur_s"] for t in tiers], "-", marker=mk, color=c_d, lw=2.2, label=f"D v4.0: {mlbl}")

    axes[0].set_title("(a) 横摆率 RMSE 随执行器时滞退化曲线")
    axes[0].set_ylabel("均值横摆率 RMSE (rad/s)")
    axes[1].axhline(15.0, color="#C0392B", ls=":", lw=1.3, label="失稳阈值 15°")
    axes[1].set_title("(b) 峰值质心侧偏角 |β| 随执行器时滞演化")
    axes[1].set_ylabel("均值峰值 |β| (°)")
    axes[2].set_title("(c) ABS–DYC 冲突持续时长对比（D v4.0 全程归零）")
    axes[2].set_ylabel("ABS–DYC 冲突时长 (s)")
    axes[2].set_ylim(-0.15, 4.35)
    for idx_ax, ax in enumerate(axes):
        ax.set_xticks(x)
        ax.set_xticklabels(tlabels, fontsize=8.3)
        ax.legend(fontsize=7.6, loc="center left" if idx_ax == 2 else "upper left")

    plt.tight_layout(rect=(0, 0, 1, 0.94))
    fig.savefig(FIG_DIR / "04_carsim_actuator_lag_robustness.png", dpi=180)
    plt.close(fig)


# ---------------------------------------------------------------------------
# 图 5：Suite V3 大规模 4D 全工况可行域压测（~300+ CarSim 27-DOF 仿真）
# ---------------------------------------------------------------------------

def plot_fig5_full_grid_envelope() -> None:
    rows = load_csv(DATA_DIR / "v3_m3a_full_grid.csv")
    summary = json.loads((DATA_DIR / "carsim_large_scale_summary.json").read_text(encoding="utf-8"))
    v3 = summary["suites"]["V3_grid"]

    fig, axes = plt.subplots(1, 3, figsize=(15.5, 5.4))
    fig.suptitle(
        f"图 5  CarSim 8.02 27-DOF 大规模 4D 全工况可行域压力扫参（Suite V3，共 {v3['n_runs']} 次闭环仿真）",
        fontsize=13.2, fontweight="bold", y=0.985,
    )

    # (a) 分层 (low/mid/high lateral utilization) 横摆 RMSE 对比
    ax = axes[0]
    strata = ("low_lat", "mid_lat", "high_lat")
    slbl = ["低侧向利用\n(ay/μg<0.35)", "中侧向利用\n(0.35–0.60)", "高侧向极限\n(0.60–0.85)"]
    x = np.arange(len(strata))
    w = 0.16
    for i, st in enumerate(STRATEGIES):
        vals = [v3["by_stratum"][s][st]["mean_yaw_rmse"] or 0.0 for s in strata]
        ax.bar(x + (i - 2) * w, vals, w, color=ST_COLORS[st], label=ST_LABELS[st])
    ax.set_xticks(x)
    ax.set_xticklabels(slbl, fontsize=8.8)
    ax.set_ylabel("均值横摆率 RMSE (rad/s)")
    ax.set_title("(a) 分侧向附着利用率层横摆跟踪误差")
    ax.legend(fontsize=7.8, loc="upper left")

    # (b) 全网格峰值 |β| 分布箱线图
    ax = axes[1]
    data_beta = [
        [fval(r, "valid_peak_beta_deg") for r in rows if r["strategy"] == st and r["reason"] != "steady_state_not_reached"]
        for st in STRATEGIES
    ]
    bp = ax.boxplot(data_beta, tick_labels=[ST_LABELS[s] for s in STRATEGIES], patch_artist=True, showfliers=True)
    for patch, st in zip(bp["boxes"], STRATEGIES):
        patch.set_facecolor(ST_COLORS[st])
        patch.set_alpha(0.75)
    ax.axhline(15.0, color="#C0392B", ls="--", lw=1.2, label="失稳阈值 15°")
    ax.set_ylabel("全工况有效峰值 |β| (°)")
    ax.set_title("(b) 全可行域峰值 |β| 统计分布（箱线图）")
    ax.tick_params(axis="x", labelsize=8.3)
    ax.legend(fontsize=8.3, loc="upper right")

    # (c) 全可行域 Pareto 权衡前沿（均值停距 vs 均值横摆 RMSE）
    ax = axes[2]
    offsets = {
        "A": (-5, 16),
        "B": (14, -8),
        "C": (-46, 36),
        "D_v3": (18, 12),
        "D_v4": (16, -42),
    }
    for st in STRATEGIES:
        bs = v3["by_strategy"][st]
        mx = bs["mean_stop_m"]
        my = bs["mean_yaw_rmse"]
        sz = 190 if st == "D_v4" else 125
        ax.scatter([mx], [my], s=sz, color=ST_COLORS[st], edgecolors="black", linewidths=1.1, zorder=4, label=ST_LABELS[st])
        ax.annotate(
            f"{ST_LABELS[st]}\n({mx:.2f}m, {my:.4f}, 失稳{bs['instab_rate_pct']:.1f}%)",
            (mx, my),
            textcoords="offset points",
            xytext=offsets[st],
            fontsize=7.7,
            color="#1B2631",
            arrowprops={"arrowstyle": "-", "color": "#7F8C8D", "lw": 0.8},
        )
    ax.set_xlabel("全可行域平均制动距离 (m)")
    ax.set_ylabel("全可行域平均横摆率 RMSE (rad/s)")
    ax.set_title(f"(c) 全工况 {v3['n_runs']} 次仿真停距–稳定 Pareto 权衡前沿")
    ax.set_xlim(21.5, 28.8)
    ax.set_ylim(0.008, 0.044)

    plt.tight_layout(rect=(0, 0, 1, 0.94))
    fig.savefig(FIG_DIR / "05_carsim_full_domain_envelope.png", dpi=180)
    plt.close(fig)


# ---------------------------------------------------------------------------
# 图 6：零调参跨原厂实车与跨经验查表胎泛化验证（M3A vs M3B vs M3C）
# ---------------------------------------------------------------------------

def plot_fig6_cross_vehicle() -> None:
    summary = json.loads((DATA_DIR / "carsim_large_scale_summary.json").read_text(encoding="utf-8"))
    vehs = [
        ("V2_M3A", "M3A 孪生车\n(1200kg RWD\nPac5.2)"),
        ("V4_M3B_CarSim_BClass", "M3B 原厂 B-Class\n(1140kg RWD\n经验查表胎+K&C)"),
        ("V4_M3C_CarSim_DClass", "M3C 原厂 D-Class\n(1530kg FWD 60:40\n经验查表胎+K&C)"),
    ]

    fig, axes = plt.subplots(2, 2, figsize=(15.0, 10.2))
    fig.suptitle(
        "图 6  零调参跨平台/跨原厂实车/跨经验轮胎泛化验证（CarSim 27-DOF 三车型 486 次综合对照）",
        fontsize=13.5, fontweight="bold", y=0.985,
    )

    x = np.arange(len(vehs))
    w = 0.16

    # (a) 极端工况失稳率跨三车对比
    ax = axes[0, 0]
    for i, st in enumerate(STRATEGIES):
        vals = [summary["suites"][k]["matrix1_generation"]["extreme"][st]["instab_rate_pct"] for k, _ in vehs]
        bars = ax.bar(x + (i - 2) * w, vals, w, color=ST_COLORS[st], label=ST_LABELS[st])
        for b in bars:
            h = b.get_height()
            ax.text(b.get_x() + b.get_width() / 2, h + 1.2, f"{h:.0f}%", ha="center", va="bottom", fontsize=7.5)
    ax.set_xticks(x)
    ax.set_xticklabels([lbl for _, lbl in vehs], fontsize=8.8)
    ax.set_ylim(0, 118)
    ax.set_ylabel("极端工况物理失稳率 (%)")
    ax.set_title("(a) 三车型极端工况（E1–E4）物理失稳率对比")
    ax.legend(fontsize=8.0, loc="upper left", ncol=2)

    # (b) 极端工况峰值 |β| 跨三车对比
    ax = axes[0, 1]
    for i, st in enumerate(STRATEGIES):
        vals = [summary["suites"][k]["matrix1_generation"]["extreme"][st]["mean_peak_beta_deg"] or 0.0 for k, _ in vehs]
        ax.bar(x + (i - 2) * w, vals, w, color=ST_COLORS[st], label=ST_LABELS[st])
    ax.axhline(15.0, color="#C0392B", ls="--", lw=1.2, label="失稳阈值 15°")
    ax.set_xticks(x)
    ax.set_xticklabels([lbl for _, lbl in vehs], fontsize=8.8)
    ax.set_ylim(0, 62)
    ax.set_ylabel("极端工况均值峰值 |β| (°)")
    ax.set_title("(b) 三车型极端工况峰值质心侧偏角抑制效果")
    ax.legend(fontsize=7.9, loc="upper center", ncol=3)

    # (c) 极端工况停距回收（D_v3 vs D_v4）与横摆 RMSE
    ax = axes[1, 0]
    for i, st in enumerate(STRATEGIES):
        vals = [summary["suites"][k]["matrix1_generation"]["extreme"][st]["mean_stop_m"] or 0.0 for k, _ in vehs]
        bars = ax.bar(x + (i - 2) * w, vals, w, color=ST_COLORS[st], label=ST_LABELS[st])
        for b in bars:
            h = b.get_height()
            ax.text(b.get_x() + b.get_width() / 2, h + 0.8, f"{h:.1f}", ha="center", va="bottom", fontsize=7.2)
    ax.set_xticks(x)
    ax.set_xticklabels([lbl for _, lbl in vehs], fontsize=8.8)
    ax.set_ylabel("极端工况均值停距 (m)")
    ax.set_ylim(0, ax.get_ylim()[1] * 1.15)
    ax.set_title("(c) 三车型极端工况平均停距（D v4.0 稳定收回 v3.0 停距代价）")
    ax.legend(fontsize=8.0, loc="upper right", ncol=2)

    # (d) 三车型三档反馈闭环（C_truth / blind / observer / truth）峰值 |β|
    ax = axes[1, 1]
    fb_keys = [
        ("C_truth", "C 非协调 (truth)", "#E67E22"),
        ("D_v4_blind", "D v4.0 (blind)", "#7F8C8D"),
        ("D_v4_observer_seed42", "D v4.0 (独立观测器)", "#2980B9"),
        ("D_v4_truth", "D v4.0 (truth)", "#1E8449"),
    ]
    w2 = 0.19
    for i, (fk, flbl, col) in enumerate(fb_keys):
        vals = [summary["suites"][k]["matrix2_feedback"][fk]["mean_peak_beta_deg"] for k, _ in vehs]
        bars = ax.bar(x + (i - 1.5) * w2, vals, w2, color=col, label=flbl)
        for b in bars:
            h = b.get_height()
            ax.text(b.get_x() + b.get_width() / 2, h + 0.4, f"{h:.1f}°", ha="center", va="bottom", fontsize=7.6)
    ax.axhline(15.0, color="#C0392B", ls="--", lw=1.2, label="失稳阈值 15°")
    ax.set_xticks(x)
    ax.set_xticklabels([lbl for _, lbl in vehs], fontsize=8.8)
    ax.set_ylabel("七工况闭环均值峰值 |β| (°)")
    ax.set_title("(d) 三车型三档反馈闭环侧滑抑制（独立观测器零调参跨车稳健）")
    ax.legend(fontsize=8.0, loc="upper right")

    plt.tight_layout(rect=(0, 0, 1, 0.96))
    fig.savefig(FIG_DIR / "06_carsim_cross_vehicle_generalization.png", dpi=180)
    plt.close(fig)


def main() -> None:
    configure_matplotlib()
    plot_fig1_platform_fidelity()
    plot_fig2_m3a_generation()
    plot_fig3_feedback_and_waveforms()
    plot_fig4_actuator_lag()
    plot_fig5_full_grid_envelope()
    plot_fig6_cross_vehicle()
    print(f"全部 6 张高清 CarSim 验证图已生成至: {FIG_DIR}")


if __name__ == "__main__":
    main()
