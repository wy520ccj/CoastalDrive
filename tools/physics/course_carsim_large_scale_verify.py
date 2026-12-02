"""CarSim 8.02 27-DOF 大规模闭环联合验证总脚本（Suite V2 + V3 + V4，~825+ 次真实多体仿真）。

三大验证矩阵：
  1. Suite V2（M3A_CarSim_RefPac52 孪生车 · 全量 P4-D 复现 + 5 种子观测器蒙特卡洛）：
     - V2-M1 五策略代际对照（12 常规 + 10 极端 E1–E4 × A/B/C/D_v3/D_v4 = 110 项），
       并与归档 P4-D（M1_pacejka52 & M2_CarSimPac52）逐项配对计算跨平台相关性与排序一致性；
     - V2-M2 三档反馈闭环（F1–F7 × C/blind/truth + 5 随机噪声种子 observer 蒙特卡洛 = 56 项）；
     - V2-M3 四档执行器时滞扫参（L1–L3 × EMB/EHB/Hyd_trad/Hyd_severe × C/D_v4 = 24 项）；
     - V2-TS 代表性极端工况高密时域波形记录（用于出版级对比图绘制）。
  2. Suite V3（M3A_CarSim_RefPac52 · 4D 全工况可行域大规模压力网格扫参）：
     - 车速 [40, 60, 80, 100] km/h × 半径 [50, 80, 120] m × 附着 [0.3, 0.5, 0.7, 0.9] ×
       制动强度 [0.65, 1.0]（按入弯稳态可行域 ay/(μg) <= 0.85 筛选）× 5 策略 ≈ 300+ 项；
  3. Suite V4（零调参跨车型/跨经验胎泛化验证 · 原厂未改参 CarSim 27-DOF 实车）：
     - M3B_CarSim_BClass（原厂 B-Class Sports Car, RWD 1140 kg, SLA K&C, 215/45R17+245/40R17 经验查表胎）
     - M3C_CarSim_DClass（原厂 D-Class Sedan, FWD 1530 kg, 60/40 轴荷, 高质心, 215/55R17 经验查表胎）
     - 每款原厂车均零调参运行完整 162 项（22×5 代际 + 7×4 反馈闭环 + 3×4×2 执行器时滞）= 324 项！

所有原始 CSV、时序 JSON 与统计汇总落盘至 CoastalDrive/logs/course-carsim-verify/。
"""

from __future__ import annotations

import csv
import json
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from time import perf_counter

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))
if str(ROOT / "tools" / "physics") not in sys.path:
    sys.path.insert(0, str(ROOT / "tools" / "physics"))

import carsim_cosim_bridge as cb
from course_p3_extreme_stress import EXTREME_CASES
from course_p4c_v4_eval import REGULAR_CASES
from course_p4d_deep_eval import ACTUATOR_CASES, ACTUATOR_TIERS, FEEDBACK_CASES

G = 9.81
OUT_DIR = ROOT / "logs" / "course-carsim-verify"
OUT_DIR.mkdir(parents=True, exist_ok=True)
P4D_M1_CSV = ROOT / "logs" / "course-p4-final" / "p4d_matrix1_generation.csv"
MAX_WORKERS = 12
STRATEGIES = ("A", "B", "C", "D_v3", "D_v4")
MC_SEEDS = (42, 101, 202, 303, 404)


def _save_csv(path: Path, rows: list[dict]) -> None:
    if not rows:
        return
    cols = [
        "suite", "matrix", "pool", "model", "case_id", "category",
        "strategy", "feedback_source", "tier_id", "tau_b_ms", "delay_ms", "sensor_seed",
        "speed_kph", "radius_m", "mu_init", "brake_demand",
        "reason", "onset_sha256", "onset_speed_mps", "onset_r_radps", "onset_ay_mps2",
        "physical_instability", "stopping_m", "valid_peak_beta_deg", "yaw_rmse_radps",
        "torque_rate_rms_nm_s", "abs_dyc_conflict_wheels_mean", "abs_dyc_conflict_duration_s",
        "peak_roll_deg", "peak_pitch_deg", "min_fz_N", "step_compute_us",
    ]
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow(r)


def _build_m1_generation_jobs(profile_id: str, suite_tag: str) -> list[dict]:
    jobs: list[dict] = []
    for cid, spd, rad, mu, dem, cat in REGULAR_CASES:
        for st in STRATEGIES:
            jobs.append({
                "suite": suite_tag,
                "matrix": "M1_generation",
                "pool": "regular",
                "profile_id": profile_id,
                "case_id": cid,
                "category": cat,
                "speed_kph": spd,
                "radius_m": rad,
                "mu_init": mu,
                "brake_demand": dem,
                "strategy": st,
                "feedback_source": "truth",
                "mu_awareness": "aware",
            })
    for ec in EXTREME_CASES:
        for st in STRATEGIES:
            jobs.append({
                "suite": suite_tag,
                "matrix": "M1_generation",
                "pool": "extreme",
                "profile_id": profile_id,
                "case_id": ec.case_id,
                "category": ec.category,
                "speed_kph": ec.speed_kph,
                "radius_m": ec.radius_m,
                "mu_init": ec.mu_init,
                "brake_demand": ec.brake_demand,
                "downhill_grade_pct": ec.downhill_grade_pct,
                "mu_drop_to": ec.mu_drop_to,
                "mu_drop_delay_s": ec.mu_drop_delay_s,
                "split_outer_mu": ec.split_outer_mu,
                "split_inner_mu": ec.split_inner_mu,
                "steer_ramp_delta_deg": ec.steer_ramp_delta_deg,
                "steer_ramp_duration_s": ec.steer_ramp_duration_s,
                "mu_awareness": ec.mu_awareness,
                "strategy": st,
                "feedback_source": "truth",
            })
    return jobs


def _build_m2_feedback_jobs(profile_id: str, suite_tag: str, *, seeds: tuple[int, ...] = (42,)) -> list[dict]:
    jobs: list[dict] = []
    for fc in FEEDBACK_CASES:
        base = {
            "suite": suite_tag,
            "matrix": "M2_feedback",
            "pool": "feedback",
            "profile_id": profile_id,
            "case_id": fc["case_id"],
            "category": fc["category"],
            "speed_kph": fc["speed_kph"],
            "radius_m": fc["radius_m"],
            "mu_init": fc["mu_init"],
            "brake_demand": fc["brake_demand"],
            "downhill_grade_pct": fc.get("downhill_grade_pct", 0.0),
            "mu_drop_to": fc.get("mu_drop_to"),
            "mu_drop_delay_s": fc.get("mu_drop_delay_s", 0.15),
            "split_outer_mu": fc.get("split_outer_mu"),
            "split_inner_mu": fc.get("split_inner_mu"),
            "blind_mu": fc.get("blind_mu", 0.85),
        }
        # C_truth 基线、D_v4_blind、D_v4_truth
        jobs.append({**base, "strategy": "C", "feedback_source": "truth", "mu_awareness": "aware", "sensor_seed": 42})
        jobs.append({**base, "strategy": "D_v4", "feedback_source": "blind", "mu_awareness": "blind", "sensor_seed": 42})
        jobs.append({**base, "strategy": "D_v4", "feedback_source": "truth", "mu_awareness": "aware", "sensor_seed": 42})
        # D_v4_observer（支持单种子或多种子蒙特卡洛）
        for sd in seeds:
            jobs.append({**base, "strategy": "D_v4", "feedback_source": "observer", "mu_awareness": "blind", "sensor_seed": sd})
    return jobs


def _build_m3_actuator_jobs(profile_id: str, suite_tag: str) -> list[dict]:
    jobs: list[dict] = []
    for ac in ACTUATOR_CASES:
        for tier in ACTUATOR_TIERS:
            for st in ("C", "D_v4"):
                jobs.append({
                    "suite": suite_tag,
                    "matrix": "M3_actuator_lag",
                    "pool": "actuator",
                    "profile_id": profile_id,
                    "case_id": ac["case_id"],
                    "category": ac["category"],
                    "speed_kph": ac["speed_kph"],
                    "radius_m": ac["radius_m"],
                    "mu_init": ac["mu_init"],
                    "brake_demand": ac["brake_demand"],
                    "downhill_grade_pct": ac.get("downhill_grade_pct", 0.0),
                    "split_outer_mu": ac.get("split_outer_mu"),
                    "split_inner_mu": ac.get("split_inner_mu"),
                    "mu_awareness": ac.get("mu_awareness", "aware"),
                    "tier_id": tier["tier_id"],
                    "tau_b_ms": tier["tau_b_ms"],
                    "delay_ms": tier["delay_ms"],
                    "delay_ticks": tier["delay_ticks"],
                    "strategy": st,
                    "feedback_source": "truth",
                })
    return jobs


def _build_v3_grid_jobs() -> list[dict]:
    jobs: list[dict] = []
    for spd in (40.0, 60.0, 80.0, 100.0):
        for rad in (50.0, 80.0, 120.0):
            for mu in (0.3, 0.5, 0.7, 0.9):
                ay_ratio = ((spd / 3.6) ** 2 / rad) / (mu * G)
                if ay_ratio > 0.85:
                    continue
                stratum = "low_lat" if ay_ratio < 0.35 else ("mid_lat" if ay_ratio < 0.60 else "high_lat")
                for dem in (0.65, 1.0):
                    cid = f"grid_v{int(spd)}_R{int(rad)}_mu{round(mu*10):02d}_d{round(dem*100):03d}"
                    for st in STRATEGIES:
                        jobs.append({
                            "suite": "V3_grid",
                            "matrix": "V3_grid",
                            "pool": stratum,
                            "profile_id": "M3A_CarSim_RefPac52",
                            "case_id": cid,
                            "category": stratum,
                            "speed_kph": spd,
                            "radius_m": rad,
                            "mu_init": mu,
                            "brake_demand": dem,
                            "strategy": st,
                            "feedback_source": "truth",
                            "mu_awareness": "aware",
                        })
    return jobs


def _worker(job: dict) -> dict:
    res = cb.run_carsim_cornering_braking_job(job)
    res["suite"] = job["suite"]
    res["pool"] = job["pool"]
    res["speed_kph"] = job["speed_kph"]
    res["radius_m"] = job["radius_m"]
    res["mu_init"] = job["mu_init"]
    res["brake_demand"] = job["brake_demand"]
    return res


def _run_pool(jobs: list[dict], label: str) -> list[dict]:
    t0 = perf_counter()
    with ProcessPoolExecutor(max_workers=MAX_WORKERS) as ex:
        rows = list(ex.map(_worker, jobs))
    dt = perf_counter() - t0
    n_stop = sum(1 for r in rows if r["reason"] == "stopped")
    n_instab = sum(1 for r in rows if r["physical_instability"])
    print(f"[{label}] {len(rows)} CarSim 27-DOF runs done in {dt:.1f}s ({len(rows)/max(dt,0.1):.1f} runs/s) | stopped={n_stop}/{len(rows)} | instab={n_instab}")
    return rows


def _summarize_generation(rows: list[dict]) -> dict:
    out: dict = {}
    for pool in ("regular", "extreme", "all"):
        sub_pool = rows if pool == "all" else [r for r in rows if r["pool"] == pool]
        out[pool] = {}
        for st in STRATEGIES:
            sub = [r for r in sub_pool if r["strategy"] == st and r["reason"] != "steady_state_not_reached"]
            stopped = [r for r in sub if r["reason"] == "stopped" and r["stopping_m"] is not None]
            instab = sum(1 for r in sub if r["physical_instability"])
            out[pool][st] = {
                "n_admitted": len(sub),
                "n_stopped": len(stopped),
                "instab_count": instab,
                "instab_rate_pct": round(100.0 * instab / max(len(sub), 1), 2),
                "mean_stop_m": round(float(np.mean([r["stopping_m"] for r in stopped])), 3) if stopped else None,
                "mean_peak_beta_deg": round(float(np.mean([r["valid_peak_beta_deg"] for r in sub])), 3) if sub else None,
                "mean_yaw_rmse": round(float(np.mean([r["yaw_rmse_radps"] for r in sub])), 5) if sub else None,
                "mean_torque_rate_rms": round(float(np.mean([r["torque_rate_rms_nm_s"] for r in sub])), 1) if sub else None,
                "mean_conflict_dur_s": round(float(np.mean([r["abs_dyc_conflict_duration_s"] for r in sub])), 3) if sub else None,
                "mean_peak_roll_deg": round(float(np.mean([r["peak_roll_deg"] for r in sub])), 3) if sub else None,
                "mean_peak_pitch_deg": round(float(np.mean([r["peak_pitch_deg"] for r in sub])), 3) if sub else None,
            }
    # 核验 onset_sha256 同工况五策略一致性
    by_case: dict[str, set[str]] = {}
    for r in rows:
        by_case.setdefault(r["case_id"], set()).add(str(r["onset_sha256"]))
    n_consistent = sum(1 for s in by_case.values() if len(s) == 1)
    out["onset_sha256_consistent"] = f"{n_consistent}/{len(by_case)}"
    return out


def _cross_platform_correlation(m3a_rows: list[dict]) -> dict:
    """将 CarSim M3A (110 项) 与归档 P4-D (M1_pacejka52 & M2_CarSimPac52) 逐工况逐策略配对统计。"""
    if not P4D_M1_CSV.is_file():
        return {"available": False}
    archived: dict[tuple[str, str, str], dict] = {}
    with P4D_M1_CSV.open("r", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            archived[(row["model"], row["case_id"], row["strategy"])] = row

    m3_map = {(r["case_id"], r["strategy"]): r for r in m3a_rows}
    out = {"available": True}
    for ref_model in ("M1_pacejka52", "M2_CarSimPac52"):
        stops_ref, stops_cs = [], []
        yaws_ref, yaws_cs = [], []
        betas_ref, betas_cs = [], []
        instab_agree = 0
        instab_total = 0
        for (cid, st), r_cs in m3_map.items():
            r_ref = archived.get((ref_model, cid, st))
            if r_ref is None or r_cs["reason"] == "steady_state_not_reached":
                continue
            inst_ref = str(r_ref["physical_instability"]).lower() == "true"
            inst_cs = bool(r_cs["physical_instability"])
            instab_total += 1
            if inst_ref == inst_cs:
                instab_agree += 1
            if r_cs["stopping_m"] is not None and r_ref["stopping_m"] not in ("", "None"):
                stops_cs.append(float(r_cs["stopping_m"]))
                stops_ref.append(float(r_ref["stopping_m"]))
            yaws_cs.append(float(r_cs["yaw_rmse_radps"]))
            yaws_ref.append(float(r_ref["yaw_rmse_radps"]))
            betas_cs.append(float(r_cs["valid_peak_beta_deg"]))
            betas_ref.append(float(r_ref["valid_peak_beta_deg"]))

        s_ref, s_cs = np.asarray(stops_ref), np.asarray(stops_cs)
        # 计算五策略平均排名一致性（Spearman）
        st_ranks_ref, st_ranks_cs = [], []
        for st in STRATEGIES:
            vals_r = [float(archived[(ref_model, cid, st)]["valid_peak_beta_deg"])
                      for (cid, s2) in m3_map if s2 == st and (ref_model, cid, st) in archived]
            vals_c = [float(m3_map[(cid, st)]["valid_peak_beta_deg"])
                      for (cid, s2) in m3_map if s2 == st and (ref_model, cid, st) in archived]
            st_ranks_ref.append(float(np.mean(vals_r)))
            st_ranks_cs.append(float(np.mean(vals_c)))
        rk_r = np.argsort(np.argsort(st_ranks_ref))
        rk_c = np.argsort(np.argsort(st_ranks_cs))
        spearman_beta = float(np.corrcoef(rk_r, rk_c)[0, 1])

        out[ref_model] = {
            "n_paired": instab_total,
            "n_stopped_paired": len(s_cs),
            "stop_pearson_r": round(float(np.corrcoef(s_ref, s_cs)[0, 1]), 5) if len(s_cs) >= 2 else None,
            "stop_mae_m": round(float(np.mean(np.abs(s_ref - s_cs))), 3) if len(s_cs) >= 1 else None,
            "stop_bias_ref_minus_cs_m": round(float(np.mean(s_ref - s_cs)), 3) if len(s_cs) >= 1 else None,
            "stop_mape_pct": round(float(np.mean(np.abs(s_ref - s_cs) / np.maximum(s_cs, 1.0)) * 100.0), 2) if len(s_cs) >= 1 else None,
            "instability_concordance_pct": round(100.0 * instab_agree / max(instab_total, 1), 2),
            "strategy_beta_spearman_rho": round(spearman_beta, 4),
            "strategy_mean_beta_ref": {st: round(st_ranks_ref[i], 2) for i, st in enumerate(STRATEGIES)},
            "strategy_mean_beta_carsim": {st: round(st_ranks_cs[i], 2) for i, st in enumerate(STRATEGIES)},
        }
    return out


def _summarize_feedback(rows: list[dict]) -> dict:
    out: dict = {}
    for key, filt in (
        ("C_truth", lambda r: r["strategy"] == "C" and r["feedback_source"] == "truth"),
        ("D_v4_blind", lambda r: r["strategy"] == "D_v4" and r["feedback_source"] == "blind"),
        ("D_v4_observer_all_seeds", lambda r: r["strategy"] == "D_v4" and r["feedback_source"] == "observer"),
        ("D_v4_observer_seed42", lambda r: r["strategy"] == "D_v4" and r["feedback_source"] == "observer" and r["sensor_seed"] == 42),
        ("D_v4_truth", lambda r: r["strategy"] == "D_v4" and r["feedback_source"] == "truth"),
    ):
        sub = [r for r in rows if filt(r) and r["reason"] != "steady_state_not_reached"]
        if not sub:
            continue
        stopped = [r for r in sub if r["reason"] == "stopped" and r["stopping_m"] is not None]
        instab = sum(1 for r in sub if r["physical_instability"])
        out[key] = {
            "n_total": len(sub),
            "n_stopped": len(stopped),
            "instab_count": instab,
            "instab_rate_pct": round(100.0 * instab / max(len(sub), 1), 2),
            "mean_stop_m": round(float(np.mean([r["stopping_m"] for r in stopped])), 3) if stopped else None,
            "mean_peak_beta_deg": round(float(np.mean([r["valid_peak_beta_deg"] for r in sub])), 3),
            "mean_yaw_rmse": round(float(np.mean([r["yaw_rmse_radps"] for r in sub])), 5),
        }
    return out


def _summarize_actuator(rows: list[dict]) -> dict:
    out: dict = {}
    for st in ("C", "D_v4"):
        out[st] = {}
        for tier in ACTUATOR_TIERS:
            tid = tier["tier_id"]
            sub = [r for r in rows if r["strategy"] == st and r["tier_id"] == tid and r["reason"] != "steady_state_not_reached"]
            stopped = [r for r in sub if r["reason"] == "stopped" and r["stopping_m"] is not None]
            instab = sum(1 for r in sub if r["physical_instability"])
            out[st][tid] = {
                "tau_b_ms": tier["tau_b_ms"],
                "delay_ms": tier["delay_ms"],
                "n_total": len(sub),
                "n_stopped": len(stopped),
                "instab_count": instab,
                "mean_stop_m": round(float(np.mean([r["stopping_m"] for r in stopped])), 3) if stopped else None,
                "mean_peak_beta_deg": round(float(np.mean([r["valid_peak_beta_deg"] for r in sub])), 3) if sub else None,
                "mean_yaw_rmse": round(float(np.mean([r["yaw_rmse_radps"] for r in sub])), 5) if sub else None,
                "mean_conflict_dur_s": round(float(np.mean([r["abs_dyc_conflict_duration_s"] for r in sub])), 3) if sub else None,
                "mean_torque_rate_rms": round(float(np.mean([r["torque_rate_rms_nm_s"] for r in sub])), 1) if sub else None,
            }
    return out


def main() -> None:
    t_all = perf_counter()
    summary: dict = {"suites": {}}

    # =========================================================================
    # SUITE V2: M3A_CarSim_RefPac52 全量 P4-D 复现 + 5 种子蒙特卡洛 (190 runs)
    # =========================================================================
    print("\n=== SUITE V2: CarSim 27-DOF 孪生车 M3A 全量 P4-D 复现 + 5 种子观测器蒙特卡洛 ===")
    v2_m1_jobs = _build_m1_generation_jobs("M3A_CarSim_RefPac52", "V2_M3A")
    v2_m2_jobs = _build_m2_feedback_jobs("M3A_CarSim_RefPac52", "V2_M3A", seeds=MC_SEEDS)
    v2_m3_jobs = _build_m3_actuator_jobs("M3A_CarSim_RefPac52", "V2_M3A")

    v2_m1 = _run_pool(v2_m1_jobs, "V2-M1 Generational")
    v2_m2 = _run_pool(v2_m2_jobs, "V2-M2 Feedback+MC")
    v2_m3 = _run_pool(v2_m3_jobs, "V2-M3 ActuatorLag")

    _save_csv(OUT_DIR / "v2_m3a_matrix1_generation.csv", v2_m1)
    _save_csv(OUT_DIR / "v2_m3a_matrix2_feedback_mc.csv", v2_m2)
    _save_csv(OUT_DIR / "v2_m3a_matrix3_actuator_lag.csv", v2_m3)

    summary["suites"]["V2_M3A"] = {
        "n_runs": len(v2_m1) + len(v2_m2) + len(v2_m3),
        "matrix1_generation": _summarize_generation(v2_m1),
        "cross_platform_correlation": _cross_platform_correlation(v2_m1),
        "matrix2_feedback": _summarize_feedback(v2_m2),
        "matrix3_actuator_lag": _summarize_actuator(v2_m3),
    }

    # 代表性高密时域波形录制（供论文级可视化图）
    ts_jobs = [
        # E3 外湿对开 (70/R80, 0.25/0.85) — C vs D_v3 vs D_v4(truth) vs D_v4(observer)
        {"suite": "V2_TS", "pool": "ts", "matrix": "TS", "profile_id": "M3A_CarSim_RefPac52", "case_id": "TS_E3_outer",
         "category": "E3_split_outer", "speed_kph": 70.0, "radius_m": 80.0, "mu_init": 0.85, "brake_demand": 1.0,
         "split_outer_mu": 0.25, "split_inner_mu": 0.85, "strategy": "C", "feedback_source": "truth", "mu_awareness": "aware", "record_ts": True},
        {"suite": "V2_TS", "pool": "ts", "matrix": "TS", "profile_id": "M3A_CarSim_RefPac52", "case_id": "TS_E3_outer",
         "category": "E3_split_outer", "speed_kph": 70.0, "radius_m": 80.0, "mu_init": 0.85, "brake_demand": 1.0,
         "split_outer_mu": 0.25, "split_inner_mu": 0.85, "strategy": "D_v4", "feedback_source": "truth", "mu_awareness": "aware", "record_ts": True},
        {"suite": "V2_TS", "pool": "ts", "matrix": "TS", "profile_id": "M3A_CarSim_RefPac52", "case_id": "TS_E3_outer",
         "category": "E3_split_outer", "speed_kph": 70.0, "radius_m": 80.0, "mu_init": 0.85, "brake_demand": 1.0,
         "split_outer_mu": 0.25, "split_inner_mu": 0.85, "strategy": "D_v4", "feedback_source": "observer", "blind_mu": 0.85, "record_ts": True},
        # E2 附着骤降 (75/R80, 0.9->0.3) — C vs D_v4(blind) vs D_v4(observer) vs D_v4(truth)
        {"suite": "V2_TS", "pool": "ts", "matrix": "TS", "profile_id": "M3A_CarSim_RefPac52", "case_id": "TS_E2_mudrop",
         "category": "E2_mu_drop", "speed_kph": 75.0, "radius_m": 80.0, "mu_init": 0.90, "brake_demand": 1.0,
         "mu_drop_to": 0.30, "mu_drop_delay_s": 0.15, "strategy": "C", "feedback_source": "truth", "mu_awareness": "aware", "record_ts": True},
        {"suite": "V2_TS", "pool": "ts", "matrix": "TS", "profile_id": "M3A_CarSim_RefPac52", "case_id": "TS_E2_mudrop",
         "category": "E2_mu_drop", "speed_kph": 75.0, "radius_m": 80.0, "mu_init": 0.90, "brake_demand": 1.0,
         "mu_drop_to": 0.30, "mu_drop_delay_s": 0.15, "strategy": "D_v4", "feedback_source": "blind", "blind_mu": 0.90, "record_ts": True},
        {"suite": "V2_TS", "pool": "ts", "matrix": "TS", "profile_id": "M3A_CarSim_RefPac52", "case_id": "TS_E2_mudrop",
         "category": "E2_mu_drop", "speed_kph": 75.0, "radius_m": 80.0, "mu_init": 0.90, "brake_demand": 1.0,
         "mu_drop_to": 0.30, "mu_drop_delay_s": 0.15, "strategy": "D_v4", "feedback_source": "observer", "blind_mu": 0.90, "record_ts": True},
        {"suite": "V2_TS", "pool": "ts", "matrix": "TS", "profile_id": "M3A_CarSim_RefPac52", "case_id": "TS_E2_mudrop",
         "category": "E2_mu_drop", "speed_kph": 75.0, "radius_m": 80.0, "mu_init": 0.90, "brake_demand": 1.0,
         "mu_drop_to": 0.30, "mu_drop_delay_s": 0.15, "strategy": "D_v4", "feedback_source": "truth", "mu_awareness": "aware", "record_ts": True},
        # E4 急收弯避险 (+5°) — C vs D_v3 vs D_v4
        {"suite": "V2_TS", "pool": "ts", "matrix": "TS", "profile_id": "M3A_CarSim_RefPac52", "case_id": "TS_E4_tighten",
         "category": "E4_evade", "speed_kph": 70.0, "radius_m": 80.0, "mu_init": 0.70, "brake_demand": 1.0,
         "steer_ramp_delta_deg": 5.0, "steer_ramp_duration_s": 0.25, "strategy": "C", "feedback_source": "truth", "mu_awareness": "blind", "record_ts": True},
        {"suite": "V2_TS", "pool": "ts", "matrix": "TS", "profile_id": "M3A_CarSim_RefPac52", "case_id": "TS_E4_tighten",
         "category": "E4_evade", "speed_kph": 70.0, "radius_m": 80.0, "mu_init": 0.70, "brake_demand": 1.0,
         "steer_ramp_delta_deg": 5.0, "steer_ramp_duration_s": 0.25, "strategy": "D_v3", "feedback_source": "truth", "mu_awareness": "blind", "record_ts": True},
        {"suite": "V2_TS", "pool": "ts", "matrix": "TS", "profile_id": "M3A_CarSim_RefPac52", "case_id": "TS_E4_tighten",
         "category": "E4_evade", "speed_kph": 70.0, "radius_m": 80.0, "mu_init": 0.70, "brake_demand": 1.0,
         "steer_ramp_delta_deg": 5.0, "steer_ramp_duration_s": 0.25, "strategy": "D_v4", "feedback_source": "truth", "mu_awareness": "blind", "record_ts": True},
    ]
    ts_res = _run_pool(ts_jobs, "V2-TS Waveforms")
    (OUT_DIR / "v2_representative_timeseries.json").write_text(
        json.dumps(ts_res, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    # =========================================================================
    # SUITE V3: M3A 4D 全工况可行域大规模网格扫参 (~300+ runs)
    # =========================================================================
    print("\n=== SUITE V3: CarSim 27-DOF 4D 全工况可行域大规模压力网格扫参 ===")
    v3_jobs = _build_v3_grid_jobs()
    v3_rows = _run_pool(v3_jobs, "V3 Full-Domain Grid")
    _save_csv(OUT_DIR / "v3_m3a_full_grid.csv", v3_rows)

    v3_sum: dict = {"n_runs": len(v3_rows), "by_strategy": {}, "by_stratum": {}}
    for st in STRATEGIES:
        sub = [r for r in v3_rows if r["strategy"] == st and r["reason"] != "steady_state_not_reached"]
        stopped = [r for r in sub if r["reason"] == "stopped" and r["stopping_m"] is not None]
        instab = sum(1 for r in sub if r["physical_instability"])
        v3_sum["by_strategy"][st] = {
            "n_admitted": len(sub),
            "n_stopped": len(stopped),
            "instab_count": instab,
            "instab_rate_pct": round(100.0 * instab / max(len(sub), 1), 2),
            "mean_stop_m": round(float(np.mean([r["stopping_m"] for r in stopped])), 3) if stopped else None,
            "mean_peak_beta_deg": round(float(np.mean([r["valid_peak_beta_deg"] for r in sub])), 3) if sub else None,
            "mean_yaw_rmse": round(float(np.mean([r["yaw_rmse_radps"] for r in sub])), 5) if sub else None,
            "mean_torque_rate_rms": round(float(np.mean([r["torque_rate_rms_nm_s"] for r in sub])), 1) if sub else None,
        }
    for strat in ("low_lat", "mid_lat", "high_lat"):
        v3_sum["by_stratum"][strat] = {}
        for st in STRATEGIES:
            sub = [r for r in v3_rows if r["pool"] == strat and r["strategy"] == st and r["reason"] != "steady_state_not_reached"]
            stopped = [r for r in sub if r["reason"] == "stopped" and r["stopping_m"] is not None]
            instab = sum(1 for r in sub if r["physical_instability"])
            v3_sum["by_stratum"][strat][st] = {
                "n_admitted": len(sub),
                "instab_count": instab,
                "instab_rate_pct": round(100.0 * instab / max(len(sub), 1), 2),
                "mean_stop_m": round(float(np.mean([r["stopping_m"] for r in stopped])), 3) if stopped else None,
                "mean_peak_beta_deg": round(float(np.mean([r["valid_peak_beta_deg"] for r in sub])), 3) if sub else None,
                "mean_yaw_rmse": round(float(np.mean([r["yaw_rmse_radps"] for r in sub])), 5) if sub else None,
            }
    summary["suites"]["V3_grid"] = v3_sum

    # =========================================================================
    # SUITE V4: 原厂未改参 CarSim 实车（M3B B-Class Sports + M3C D-Class Sedan）零调参泛化 (324 runs)
    # =========================================================================
    for pid, short_tag in (("M3B_CarSim_BClass", "v4_m3b_bclass"), ("M3C_CarSim_DClass", "v4_m3c_dclass")):
        print(f"\n=== SUITE V4 ({pid}): 原厂未改参 CarSim 27-DOF 零调参跨车型/经验胎泛化 (162 runs) ===")
        m1_j = _build_m1_generation_jobs(pid, f"V4_{pid}")
        m2_j = _build_m2_feedback_jobs(pid, f"V4_{pid}", seeds=(42,))
        m3_j = _build_m3_actuator_jobs(pid, f"V4_{pid}")
        r_m1 = _run_pool(m1_j, f"{pid} M1-Gen")
        r_m2 = _run_pool(m2_j, f"{pid} M2-FB")
        r_m3 = _run_pool(m3_j, f"{pid} M3-Lag")
        _save_csv(OUT_DIR / f"{short_tag}_matrix1_generation.csv", r_m1)
        _save_csv(OUT_DIR / f"{short_tag}_matrix2_feedback.csv", r_m2)
        _save_csv(OUT_DIR / f"{short_tag}_matrix3_actuator_lag.csv", r_m3)
        summary["suites"][f"V4_{pid}"] = {
            "n_runs": len(r_m1) + len(r_m2) + len(r_m3),
            "matrix1_generation": _summarize_generation(r_m1),
            "matrix2_feedback": _summarize_feedback(r_m2),
            "matrix3_actuator_lag": _summarize_actuator(r_m3),
        }

    total_runs = sum(v["n_runs"] for v in summary["suites"].values()) + len(ts_res)
    summary["total_carsim_runs"] = total_runs
    summary["total_elapsed_s"] = round(perf_counter() - t_all, 2)
    sum_path = OUT_DIR / "carsim_large_scale_summary.json"
    sum_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n=== 全部大规模 CarSim 27-DOF 验证完成！总计 {total_runs} 次仿真，耗时 {summary['total_elapsed_s']}s -> {sum_path} ===")


if __name__ == "__main__":
    main()
