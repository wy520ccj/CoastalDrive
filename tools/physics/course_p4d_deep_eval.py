"""课程 P4-D：基于 P4-C.5 冻结版本的全量深化对照实验与制动执行器时滞扫参（零调参）。

严格覆盖三大深化矩阵（全量不精简，M1 新 Pacejka 5.2 3D + M2 CarSim Pac52 7-DOF 双模型，max_workers=16 并行）：
1. 矩阵 1 — 五策略代际对照（A / B / C / D_v3.0 课本正圆硬截断 / D_v4.0 软约束各向异性椭圆）：
   - 12 组常规留出工况（低/中/高侧向分层，含低速弱激励）+ 全部 10 组 P3-EXT 极端工况（E1–E4）；
   - 核验 M1 同工况五策略制动起点 onset_sha256 逐位一致；
   - 统计失稳率、停距、有效峰值 |β|、横摆 RMSE、制动转矩变化率 RMS 与单步控制耗时 (μs)。
2. 矩阵 2 — 三档反馈闭环深化对照（blind vs observer vs truth，附带 C 组安全基线）：
   - M1 统一经由 LabExperiment 原生 feedback_source 开关驱动（含车规噪声/延迟/±10%压力误差与 Dugoff≠Pac5.2 失配）；
   - 覆盖高/中/低附着常规弯道（3 组）+ E1 10% 湿坡 + E2 附着骤降（0.9→0.3）+ E3 外湿对开 + E3 内湿对开（7 组 × 双模型）；
   - 定量给出 observer 相对 blind 的收益、逼近 truth 天花板的比例，以及残留物理局限。
3. 矩阵 3 — 制动执行器时滞与响应带宽敏感性扫参（呼应赵轩、周兵等文献）：
   - 扫描 4 档典型执行器参数（一阶建压时间常数 τ_b + 离散纯延时 t_d）：
     EMB (15 ms / 0 ms) -> EHB 标称 (50 ms / 16.7 ms) -> 传统液压 (100 ms / 33.3 ms) -> 恶劣液压 (150 ms / 50.0 ms)；
   - 覆盖高侧向湿弯 + E1 10% 湿坡 + E3 外湿对开（3 工况 × 4 档 × C/D_v4.0 × 双模型），
     定量对比失稳临界时滞、横摆 RMSE 恶化率、ABS–DYC 冲突轮数与制动转矩振荡率。

所有 CSV、JSON 与 4 张出版级高清实图统一落盘至 logs/course-p4-final/。
"""

from __future__ import annotations

import csv
import json
import math
import sys
from collections import deque
from concurrent.futures import ProcessPoolExecutor, as_completed
from dataclasses import replace
from pathlib import Path
from time import perf_counter

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
from panda3d.core import Vec3

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))
if str(ROOT / "tools" / "physics") not in sys.path:
    sys.path.insert(0, str(ROOT / "tools" / "physics"))

from course_p2v_external_validation import (
    CARSIM_DATA,
    pacejka52_combined_iso,
    parse_carsim_pac52,
)
from course_p3_extreme_stress import EXTREME_CASES
from course_p4c_v4_eval import REGULAR_CASES

from chassis_controllers import (
    DEFAULT_CONTROLLER_PARAMS,
    V4_CONTROLLER_PARAMS,
    ABSSlipLimiter,
    ControllerInput,
    ControllerParams,
    allocate_coordinated_d,
    allocate_non_coordinated_c,
    compute_2dof_reference,
    compute_dyc_desired_moment,
    extract_controller_input,
    wheel_brake_capacities,
    wheel_positions_iso,
    wheel_yaw_lever_arms_iso,
)
from lab_experiment import LabExperiment, LabOptions
from lab_maneuvers import SteadyStateCriteria
from lab_metrics import braking_phase_metrics
from lab_state_estimator import (
    AutomotiveSensorConfig,
    AutomotiveSensorModel,
    LabEstimatorParams,
    LabStateEstimator,
)
from tire_pacejka52 import CARSIM_PAC52_101, PAC52_ANISOTROPY_RATIO, PAC52_NOMINAL_MU
from vehicle_designs import vehicle_design
from vehicle_state import FIXED_DT, VehicleCommand

G = 9.81
OUT_DIR = ROOT / "logs" / "course-p4-final"
MAX_WORKERS = 16
NOMINAL_BLIND_MU = 0.85

# 矩阵 2：三档反馈闭环 7 组代表工况（高/中/低附着常规弯道 + E1 10%湿坡 + E2 骤降 + E3 外湿/内湿对开）
FEEDBACK_CASES = (
    {
        "case_id": "F1_reg_dry_75_R80_mu09",
        "label": "干路高侧向\n(μ=0.90)",
        "category": "regular_high_mu",
        "speed_kph": 75.0, "radius_m": 80.0, "mu_init": 0.90, "brake_demand": 1.0,
        "blind_mu": NOMINAL_BLIND_MU,
    },
    {
        "case_id": "F2_reg_wet_70_R80_mu06",
        "label": "湿路高侧向\n(μ=0.60)",
        "category": "regular_mid_mu",
        "speed_kph": 70.0, "radius_m": 80.0, "mu_init": 0.60, "brake_demand": 1.0,
        "blind_mu": NOMINAL_BLIND_MU,
    },
    {
        "case_id": "F3_reg_ice_50_R80_mu03",
        "label": "冰雪低附着\n(μ=0.30)",
        "category": "regular_low_mu",
        "speed_kph": 50.0, "radius_m": 80.0, "mu_init": 0.30, "brake_demand": 1.0,
        "blind_mu": NOMINAL_BLIND_MU,
    },
    {
        "case_id": "F4_E1_downhill_10_wet",
        "label": "E1 10%湿坡\n(μ=0.50)",
        "category": "E1_downhill",
        "speed_kph": 60.0, "radius_m": 80.0, "mu_init": 0.50, "brake_demand": 1.0,
        "downhill_grade_pct": 10.0, "blind_mu": NOMINAL_BLIND_MU,
    },
    {
        "case_id": "F5_E2_mudrop_09_to_03",
        "label": "E2 附着骤降\n(0.9→0.3)",
        "category": "E2_mu_drop",
        "speed_kph": 75.0, "radius_m": 80.0, "mu_init": 0.90, "brake_demand": 1.0,
        "mu_drop_to": 0.30, "mu_drop_delay_s": 0.15, "blind_mu": 0.90,
    },
    {
        "case_id": "F6_E3_split_outer_wet",
        "label": "E3 外湿对开\n(0.25/0.85)",
        "category": "E3_split_outer",
        "speed_kph": 70.0, "radius_m": 80.0, "mu_init": 0.85, "brake_demand": 1.0,
        "split_outer_mu": 0.25, "split_inner_mu": 0.85, "blind_mu": 0.85,
    },
    {
        "case_id": "F7_E3_split_inner_wet",
        "label": "E3 内湿对开\n(0.85/0.25)",
        "category": "E3_split_inner",
        "speed_kph": 70.0, "radius_m": 80.0, "mu_init": 0.85, "brake_demand": 1.0,
        "split_outer_mu": 0.85, "split_inner_mu": 0.25, "blind_mu": 0.85,
    },
)

# 矩阵 3：4 档典型制动执行器带宽与纯延时（一阶 τ_b + 离散纯延时 t_d @ 120 Hz）
ACTUATOR_TIERS = (
    {"tier_id": "EMB", "label": "EMB 机械线控\n(15ms / 0ms)", "tau_b_ms": 15.0, "delay_ms": 0.0, "delay_ticks": 0},
    {"tier_id": "EHB_nom", "label": "EHB 标称电液\n(50ms / 16.7ms)", "tau_b_ms": 50.0, "delay_ms": 16.7, "delay_ticks": 2},
    {"tier_id": "Hyd_trad", "label": "传统液压迟滞\n(100ms / 33.3ms)", "tau_b_ms": 100.0, "delay_ms": 33.3, "delay_ticks": 4},
    {"tier_id": "Hyd_severe", "label": "恶劣液压大迟滞\n(150ms / 50.0ms)", "tau_b_ms": 150.0, "delay_ms": 50.0, "delay_ticks": 6},
)

ACTUATOR_CASES = (
    {
        "case_id": "L1_wet_high_lat_70_R80",
        "label": "高侧向湿弯 (70/R80/μ0.6)",
        "category": "high_lat_wet",
        "speed_kph": 70.0, "radius_m": 80.0, "mu_init": 0.60, "brake_demand": 1.0,
        "mu_awareness": "aware",
    },
    {
        "case_id": "L2_E1_downhill_10_wet",
        "label": "E1 10% 湿坡 (60/R80/μ0.5)",
        "category": "E1_downhill",
        "speed_kph": 60.0, "radius_m": 80.0, "mu_init": 0.50, "brake_demand": 1.0,
        "downhill_grade_pct": 10.0, "mu_awareness": "aware",
    },
    {
        "case_id": "L3_E3_split_outer_wet",
        "label": "E3 外湿对开 (0.25/0.85)",
        "category": "E3_split_outer",
        "speed_kph": 70.0, "radius_m": 80.0, "mu_init": 0.85, "brake_demand": 1.0,
        "split_outer_mu": 0.25, "split_inner_mu": 0.85, "mu_awareness": "aware",
    },
)


def configure_matplotlib() -> None:
    plt.rcParams["font.sans-serif"] = ["DengXian", "Microsoft YaHei", "DejaVu Sans"]
    plt.rcParams["axes.unicode_minus"] = False
    plt.rcParams["figure.dpi"] = 160


def _wheel_brake_max_torques(cfg) -> np.ndarray:
    t_tot = float(cfg.brake_torque)
    fs = float(cfg.front_brake_share)
    return np.array([0.5 * t_tot * fs, 0.5 * t_tot * fs, 0.5 * t_tot * (1.0 - fs), 0.5 * t_tot * (1.0 - fs)], dtype=float)


# ---------------------------------------------------------------------------
# 一、M1 通用实验执行器（新 Pacejka 5.2 3D；原生 LabExperiment 开关 + 计时 + 纯延时 FIFO）
# ---------------------------------------------------------------------------

def run_m1_job(job: dict) -> dict:
    base_cfg = vehicle_design("reference-rwd").config
    speed_kph = float(job["speed_kph"])
    radius_m = float(job["radius_m"])
    mu_init = float(job["mu_init"])
    brake_demand = float(job["brake_demand"])
    strategy = str(job["strategy"])  # A / B / C / D_v3 / D_v4
    fb_source = str(job.get("feedback_source", "truth"))  # truth / blind / observer
    mu_awareness = str(job.get("mu_awareness", "aware" if fb_source == "truth" else "blind"))
    downhill_grade_pct = float(job.get("downhill_grade_pct", 0.0))
    mu_drop_to = job.get("mu_drop_to")
    mu_drop_delay_s = float(job.get("mu_drop_delay_s", 0.15))
    split_outer_mu = job.get("split_outer_mu")
    split_inner_mu = job.get("split_inner_mu")
    steer_ramp_delta_deg = float(job.get("steer_ramp_delta_deg", 0.0))
    steer_ramp_duration_s = float(job.get("steer_ramp_duration_s", 0.25))
    blind_mu = float(job.get("blind_mu", mu_init))
    tau_b_ms = job.get("tau_b_ms")
    delay_ticks = int(job.get("delay_ticks", 0))
    record_ts = bool(job.get("record_ts", False))

    low_mu, high_mu = mu_init, mu_init
    if mu_drop_to is not None:
        low_mu = min(low_mu, float(mu_drop_to))
    if split_outer_mu is not None and split_inner_mu is not None:
        low_mu = min(float(split_outer_mu), float(split_inner_mu))
        high_mu = max(float(split_outer_mu), float(split_inner_mu))

    braking_cfg = (
        replace(base_cfg.braking, response_time=float(tau_b_ms) / 1000.0)
        if tau_b_ms is not None
        else base_cfg.braking
    )
    plant_cfg = replace(
        base_cfg,
        tire_model="pacejka52",
        road_friction=high_mu,
        grass_friction=low_mu,
        grass_rolling_coefficient=base_cfg.rolling_coefficient,
        braking=braking_cfg,
    )
    nom_mu = blind_mu if fb_source in ("blind", "observer") else mu_init
    nom_cfg = replace(base_cfg, tire_model="pacejka52", road_friction=nom_mu, braking=braking_cfg)

    mode_map = {
        "A": ("course_A", "v3.0"),
        "B": ("course_B", "v3.0"),
        "C": ("course_C", "v3.0"),
        "D_v3": ("course_D", "v3.0"),
        "D_v4": ("course_D", "v4.0"),
    }
    ctrl_mode, ctrl_ver = mode_map[strategy]

    opts = LabOptions(
        vehicle_id="reference-rwd",
        maneuver="steady_cornering_braking",
        speed_kph=speed_kph,
        radius_m=radius_m,
        friction=high_mu,
        brake_demand=brake_demand,
        duration=22.0 if fb_source == "observer" else 16.0,
        abs_enabled=False,
        esc_enabled=False,
        controller_mode=ctrl_mode,
        controller_version=ctrl_ver,
        feedback_source=fb_source,
        tire_model="pacejka52",
        seed=42,
    )
    run = LabExperiment(
        opts,
        config=plant_cfg,
        nominal_config=nom_cfg,
        steady_criteria=SteadyStateCriteria(),
        precheck_feasibility=True,
    )
    ctrl = run.controller

    # 非侵入式单步控制耗时计时 + 可选执行器离散纯延时 FIFO 环缓（不修改生产 src/）
    step_times_s: list[float] = []
    delay_buf: deque[tuple[float, float, float, float]] = deque([(0.0, 0.0, 0.0, 0.0)] * max(0, delay_ticks))
    orig_compute = ctrl.compute

    def wrapped_compute(snapshot, command, elapsed, dt):
        t0 = perf_counter()
        out = orig_compute(snapshot, command, elapsed, dt)
        step_times_s.append(perf_counter() - t0)
        if delay_ticks > 0:
            cur_wb = (
                tuple(float(v) for v in out.wheel_brakes)
                if out.wheel_brakes is not None
                else (float(out.brake),) * 4
            )
            delay_buf.append(cur_wb)
            delayed_wb = delay_buf.popleft()
            out = replace(out, brake=max(delayed_wb), wheel_brakes=delayed_wb)
        return out

    ctrl.compute = wrapped_compute

    try:
        sim = run.experiment.simulation
        x0, y0, _ = run.snapshots[0].player.position
        cx_circ, cy_circ = x0 + radius_m, y0
        grade_rad = math.atan(downhill_grade_pct / 100.0) if downhill_grade_pct > 0.0 else 0.0
        brake_active = False
        brake_t0 = None
        split_r_ref = radius_m
        ts_rows: list[dict] = []
        m1_yaw_errs: list[float] = []

        def dynamic_on_asphalt(wx: float, wy: float) -> bool:
            if not brake_active:
                return True
            t_since = run.elapsed - (brake_t0 or 0.0)
            if mu_drop_to is not None:
                return t_since < mu_drop_delay_s
            if split_outer_mu is not None and split_inner_mu is not None:
                is_outer = math.hypot(wx - cx_circ, wy - cy_circ) >= split_r_ref
                mu_here = float(split_outer_mu) if is_outer else float(split_inner_mu)
                return abs(mu_here - high_mu) < 1e-6
            return True

        sim.on_asphalt = dynamic_on_asphalt
        sim.player.on_asphalt = dynamic_on_asphalt

        try:
            while not run.done:
                if run.phase in ("brake_latch", "braking") and not brake_active:
                    brake_active = True
                    brake_t0 = run.elapsed
                    px, py, _ = run.current.player.position
                    split_r_ref = math.hypot(px - cx_circ, py - cy_circ)

                if brake_active and grade_rad > 0.0:
                    hdg = math.radians(run.current.player.heading)
                    fx_dir, fy_dir = -math.sin(hdg), math.cos(hdg)
                    sim._world.setGravity(Vec3(
                        G * math.sin(grade_rad) * fx_dir,
                        G * math.sin(grade_rad) * fy_dir,
                        -G * math.cos(grade_rad),
                    ))

                if brake_active and fb_source == "truth" and mu_awareness == "aware":
                    t_since = run.elapsed - (brake_t0 or 0.0)
                    if mu_drop_to is not None and t_since >= mu_drop_delay_s:
                        ctrl.fixed_mu_override = float(mu_drop_to)
                        ctrl.fixed_mu_wheels_override = (float(mu_drop_to),) * 4
                    elif split_outer_mu is not None and split_inner_mu is not None:
                        w_mu = (float(split_outer_mu), float(split_inner_mu), float(split_outer_mu), float(split_inner_mu))
                        if strategy == "D_v4":
                            ctrl.fixed_mu_wheels_override = w_mu
                        else:
                            ctrl.fixed_mu_override = 0.5 * (float(split_outer_mu) + float(split_inner_mu))
                elif brake_active and fb_source == "truth" and mu_awareness == "blind":
                    # 极端工况 P3-EXT 里的 *_blind 组（即使在 truth 运动学反馈下，路面附着仍锁初值）
                    ctrl.fixed_mu_override = mu_init
                    ctrl.fixed_mu_wheels_override = (mu_init,) * 4

                custom_cmd = None
                if brake_active and abs(steer_ramp_delta_deg) > 1e-6:
                    t_since = run.elapsed - (brake_t0 or 0.0)
                    frac = min(1.0, max(0.0, t_since / max(steer_ramp_duration_s, 1e-3)))
                    base_st = run.latched_steering if run.latched_steering is not None else run.current.player.steering
                    st_lim = float(run.config.steering_degrees)
                    st_cmd = max(-st_lim, min(st_lim, base_st + steer_ramp_delta_deg * frac))
                    custom_cmd = VehicleCommand(steering=st_cmd, throttle=0.0, brake=brake_demand, gear=0, clutch=0.0)

                run.step(custom_cmd)

                if brake_active:
                    t_since_eval = run.elapsed - (brake_t0 or 0.0)
                    if mu_drop_to is not None:
                        mu_plant_mean = float(mu_drop_to) if t_since_eval >= mu_drop_delay_s else mu_init
                    elif split_outer_mu is not None and split_inner_mu is not None:
                        mu_plant_mean = 0.5 * (float(split_outer_mu) + float(split_inner_mu))
                    else:
                        mu_plant_mean = mu_init
                    eval_nom = replace(plant_cfg, road_friction=mu_plant_mean)
                    eval_inp = extract_controller_input(
                        run.current, eval_nom, feedback_source="truth", fixed_mu_override=mu_plant_mean
                    )
                    if eval_inp.speed_mps >= 2.0:
                        r_ref_eval, _, _ = compute_2dof_reference(eval_inp, eval_nom, DEFAULT_CONTROLLER_PARAMS)
                        m1_yaw_errs.append(abs(eval_inp.r_radps - r_ref_eval))

                if record_ts and brake_active and len(run.samples) % 3 == 0:
                    s = run.samples[-1]
                    t_rel = run.elapsed - (brake_t0 or 0.0)
                    est_obj = run.lab_estimator._last_estimate if run.lab_estimator is not None else None
                    mu_t = est_obj.mu_wheels if est_obj is not None else (nom_mu, nom_mu, nom_mu, nom_mu)
                    beta_val = s.get("beta")
                    spd_val = s.get("speed")
                    ts_rows.append({
                        "t": round(t_rel, 4),
                        "speed_mps": round(0.0 if spd_val is None else float(spd_val), 3),
                        "beta_deg": round(0.0 if beta_val is None else float(beta_val), 3),
                        "mu_fl": round(float(mu_t[0]), 4),
                        "mu_fr": round(float(mu_t[1]), 4),
                        "mu_rl": round(float(mu_t[2]), 4),
                        "mu_rr": round(float(mu_t[3]), 4),
                    })
        except (ArithmeticError, RuntimeError, ValueError) as exc:
            run.reason = "failed"
            run.error = str(exc)

        sim._world.setGravity(Vec3(0.0, 0.0, -G))
        summary = run.summary()
        bp = braking_phase_metrics(
            run.samples, run.snapshots, summary["options"], run.reason,
            brake_onset_tick=run.brake_onset_tick, controller_trace=run.controller_trace,
        )

        # 制动转矩变化率 RMS（Nm/s，剔除制动前巡航拍与纯延时 FIFO 前导全零拍）与 ABS-DYC 冲突统计
        t_max = _wheel_brake_max_torques(plant_cfg)
        onset_idx = run.brake_onset_tick if run.brake_onset_tick is not None else 0
        brk_cmds = run.commands[onset_idx + 1:]
        p_hist = np.array([
            tuple(float(v) for v in c.wheel_brakes) if c.wheel_brakes is not None else (float(c.brake),) * 4
            for c in brk_cmds
        ], dtype=float) if brk_cmds else np.zeros((0, 4), dtype=float)
        p_eff = p_hist[delay_ticks:]
        if len(p_eff) >= 2:
            dt_arr = np.diff(p_eff * t_max, axis=0) / FIXED_DT
            torque_rate_rms = float(np.sqrt(np.mean(dt_arr ** 2)))
        else:
            torque_rate_rms = 0.0

        conflict_list = [
            int(tr.get("abs_dyc_conflict_wheels", 0))
            for tr in run.controller_trace[onset_idx:]
            if tr is not None
        ]
        conflict_mean = float(np.mean(conflict_list)) if conflict_list else 0.0
        conflict_dur_s = sum(1 for c in conflict_list if c > 0) * FIXED_DT

        yaw_rmse_unified = (
            math.sqrt(sum(e * e for e in m1_yaw_errs) / len(m1_yaw_errs)) if m1_yaw_errs else 0.0
        )

        res = {
            "matrix": job["matrix"],
            "model": "M1_pacejka52",
            "case_id": job["case_id"],
            "category": job["category"],
            "strategy": strategy,
            "feedback_source": fb_source,
            "tier_id": job.get("tier_id", "default"),
            "tau_b_ms": float(tau_b_ms) if tau_b_ms is not None else float(base_cfg.braking.response_time * 1000.0),
            "delay_ms": float(job.get("delay_ms", 0.0)),
            "reason": summary["reason"],
            "onset_sha256": summary.get("brake_onset_state_sha256"),
            "physical_instability": bool(bp.get("physical_instability", False)),
            "stopping_m": bp.get("stopping_distance_m"),
            "valid_peak_beta_deg": float(bp.get("valid_speed_peak_abs_beta_deg") or 0.0),
            "yaw_rmse_radps": yaw_rmse_unified,
            "yaw_rmse_controller_ref_radps": float(bp.get("yaw_rate_rmse_radps") or 0.0),
            "torque_rate_rms_nm_s": torque_rate_rms,
            "abs_dyc_conflict_wheels_mean": conflict_mean,
            "abs_dyc_conflict_duration_s": conflict_dur_s,
            "step_compute_us": float(np.mean(step_times_s) * 1e6) if step_times_s else 0.0,
        }
        if record_ts:
            res["timeseries"] = ts_rows
        return res
    finally:
        run.close()


# ---------------------------------------------------------------------------
# 二、M2 通用实验执行器（独立 CarSim Pac52_101.par 7-DOF；支持 A/B/C/D_v3/D_v4 + 3 档反馈 + 纯延时）
# ---------------------------------------------------------------------------

def run_m2_job(job: dict) -> dict:
    pac52 = job["pac52"]
    speed_kph = float(job["speed_kph"])
    radius_m = float(job["radius_m"])
    mu_init = float(job["mu_init"])
    brake_demand = float(job["brake_demand"])
    strategy = str(job["strategy"])
    fb_source = str(job.get("feedback_source", "truth"))
    mu_awareness = str(job.get("mu_awareness", "aware" if fb_source == "truth" else "blind"))
    downhill_grade_pct = float(job.get("downhill_grade_pct", 0.0))
    mu_drop_to = job.get("mu_drop_to")
    mu_drop_delay_s = float(job.get("mu_drop_delay_s", 0.15))
    split_outer_mu = job.get("split_outer_mu")
    split_inner_mu = job.get("split_inner_mu")
    steer_ramp_delta_deg = float(job.get("steer_ramp_delta_deg", 0.0))
    steer_ramp_duration_s = float(job.get("steer_ramp_duration_s", 0.25))
    blind_mu = float(job.get("blind_mu", mu_init))
    tau_b_ms = job.get("tau_b_ms")
    delay_ticks = int(job.get("delay_ticks", 0))
    record_ts = bool(job.get("record_ts", False))

    cfg = vehicle_design("reference-rwd").config
    cfg_p52 = replace(cfg, tire_model="pacejka52")
    m = float(cfg.mass)
    L = float(cfg.wheelbase)
    iz = m * (0.28 * L * L + 0.25 * (float(cfg.track_width) ** 2))
    r_w = float(cfg.wheel_radius)
    i_w = float(cfg.wheel_inertia)
    hg = float(cfg.center_of_mass_height)
    tf, tr = cfg.wheel_track_widths
    ks = cfg.suspension_spring_rates
    karb = cfg.suspension_antiroll_rates
    k_phi_f = (ks[0] + ks[1] + 4.0 * karb[0]) * ((0.5 * tf) ** 2)
    k_phi_r = (ks[2] + ks[3] + 4.0 * karb[1]) * ((0.5 * tr) ** 2)
    roll_f = k_phi_f / max(k_phi_f + k_phi_r, 1.0)
    positions = wheel_positions_iso(cfg)
    t_max = _wheel_brake_max_torques(cfg)
    tau_b = (float(tau_b_ms) / 1000.0) if tau_b_ms is not None else float(cfg.braking.response_time)
    f_cap = wheel_brake_capacities(cfg)
    grade_rad = math.atan(downhill_grade_pct / 100.0) if downhill_grade_pct > 0.0 else 0.0
    sin_th, cos_th = math.sin(grade_rad), math.cos(grade_rad)

    params: ControllerParams = (
        replace(V4_CONTROLLER_PARAMS, ellipse_anisotropy_override=PAC52_ANISOTROPY_RATIO)
        if strategy == "D_v4"
        else DEFAULT_CONTROLLER_PARAMS
    )

    def wheel_loads(ax_val: float, ay_val: float, use_grade: bool) -> np.ndarray:
        c_g = cos_th if use_grade else 1.0
        s_g = sin_th if use_grade else 0.0
        w_tot = m * G * c_g
        fz_f = max(0.0, min(w_tot, w_tot * float(cfg.front_weight_share) + m * hg * (G * s_g - ax_val) / L))
        fz_r = w_tot - fz_f
        df = m * hg * ay_val * roll_f / tf
        dr = m * hg * ay_val * (1.0 - roll_f) / tr
        return np.array([max(50.0, 0.5 * fz_f - df), max(50.0, 0.5 * fz_f + df),
                         max(50.0, 0.5 * fz_r - dr), max(50.0, 0.5 * fz_r + dr)])

    def eval_forces(u, v, r, omegas, delta, ax_prev, ay_prev, mu_w, use_grade):
        fzs = wheel_loads(ax_prev, ay_prev, use_grade)
        steers = (delta, delta, 0.0, 0.0)
        fxs, fys, kappas = np.zeros(4), np.zeros(4), np.zeros(4)
        for i in range(4):
            xi, yi = positions[i]
            di = steers[i]
            vx_b, vy_b = u - r * yi, v + r * xi
            cd, sd = math.cos(di), math.sin(di)
            vx_w, vy_w = vx_b * cd + vy_b * sd, -vx_b * sd + vy_b * cd
            denom = max(abs(vx_w), 1.0)
            kap = max(-1.0, min(1.0, (r_w * omegas[i] - vx_w) / denom))
            alp = math.atan2(vy_w, denom)
            fx_i, fy_i = pacejka52_combined_iso(kap, alp, fzs[i], pac52, mu_scale=mu_w[i] / PAC52_NOMINAL_MU)
            fxs[i], fys[i], kappas[i] = fx_i, fy_i, kap
        return fxs, fys, fzs, kappas, steers

    # 1. 稳态预平衡
    u_target = speed_kph / 3.6
    r_target = -u_target / radius_m
    delta_ss = -L / radius_m
    u, v, r = u_target, 0.0, r_target
    omegas = np.full(4, u_target / r_w)
    ax, ay = 0.0, u_target * r_target
    mu_init_4 = (mu_init,) * 4
    for _ in range(400):
        fxs, fys, _, _, steers = eval_forces(u, v, r, omegas, delta_ss, ax, ay, mu_init_4, False)
        fx_b = sum(fxs[i] * math.cos(steers[i]) - fys[i] * math.sin(steers[i]) for i in range(4))
        fy_b = sum(fxs[i] * math.sin(steers[i]) + fys[i] * math.cos(steers[i]) for i in range(4))
        mz_b = sum(
            positions[i][0] * (fxs[i] * math.sin(steers[i]) + fys[i] * math.cos(steers[i]))
            - positions[i][1] * (fxs[i] * math.cos(steers[i]) - fys[i] * math.sin(steers[i]))
            for i in range(4)
        )
        t_drv = max(0.0, min(1800.0, 220.0 * (u_target - u) - 0.5 * fx_b * r_w))
        delta_ss = max(-0.45, min(-0.005, delta_ss + 0.04 * (r_target - r) * FIXED_DT))
        u += (fx_b / m + r * v + 2.0 * (u_target - u)) * FIXED_DT
        v += (fy_b / m - r * u) * FIXED_DT
        r += (mz_b / iz) * FIXED_DT
        for i in range(4):
            omegas[i] = max(0.0, omegas[i] + (((0.5 * t_drv if i >= 2 else 0.0) - r_w * fxs[i]) / i_w) * FIXED_DT)
        ax, ay = fx_b / m, fy_b / m

    # 2. 制动段
    abs_lim = ABSSlipLimiter(params)
    yaw_int = 0.0
    prev_beta = math.atan2(v, max(abs(u), 1.0))
    pressures = np.zeros(4)
    p_cmd_prev = (0.0,) * 4
    delay_buf: deque[tuple[float, float, float, float]] = deque([(0.0, 0.0, 0.0, 0.0)] * max(0, delay_ticks))
    dist = 0.0
    t_b = 0.0
    valid_betas: list[float] = []
    yaw_errs: list[float] = []
    p_cmd_hist: list[tuple[float, float, float, float]] = []
    conflict_list: list[int] = []
    step_times_s: list[float] = []
    ts_rows: list[dict] = []
    reason = "time_limit"

    use_obs = fb_source == "observer"
    obs_nom = replace(cfg, tire_model="isotropic_circle", road_friction=blind_mu)
    sensor_model = AutomotiveSensorModel(obs_nom, AutomotiveSensorConfig(enabled=True), seed=42) if use_obs else None
    estimator = LabStateEstimator(obs_nom, LabEstimatorParams(mu_init=blind_mu)) if use_obs else None
    if use_obs:
        om0 = tuple(float(x) for x in omegas)
        sensor_model.reset(om0)
        estimator.reset(u0_mps=u, v0_mps=v, r0_radps=r, mu_init=blind_mu, initial_omegas=om0)

    sub_dt = FIXED_DT / 4.0
    max_s = 22.0 if use_obs else 16.0
    ax_sens, ay_sens = ax, ay
    for step_idx in range(int(max_s / FIXED_DT)):
        spd = math.hypot(u, v)
        if spd <= 0.15:
            reason = "stopped"
            break
        if mu_drop_to is not None and t_b >= mu_drop_delay_s:
            mu_plant_4 = (float(mu_drop_to),) * 4
        elif split_outer_mu is not None and split_inner_mu is not None:
            mu_plant_4 = (float(split_outer_mu), float(split_inner_mu), float(split_outer_mu), float(split_inner_mu))
        else:
            mu_plant_4 = mu_init_4

        if abs(steer_ramp_delta_deg) > 1e-6:
            frac = min(1.0, max(0.0, t_b / max(steer_ramp_duration_s, 1e-3)))
            delta_now = max(-0.55, min(0.55, delta_ss - math.radians(steer_ramp_delta_deg * frac)))
        else:
            delta_now = delta_ss

        fxs, fys, fzs, kappas, steers = eval_forces(u, v, r, omegas, delta_now, ax, ay, mu_plant_4, True)
        beta_true = math.atan2(v, max(abs(u), 1.0)) if spd > 1.0 else 0.0

        est_mu_for_ts = (blind_mu,) * 4
        if use_obs:
            # 传入 4 子步步长平均加速度（抗混叠），避免低速显式子步奇偶拍数值振荡污染 120 Hz IMU 采样
            meas = sensor_model.sample_raw(
                ax_true_iso=ax_sens, ay_true_iso=ay_sens, yaw_rate_true_iso=r,
                delta_true_iso_rad=delta_now, wheel_steer_true_iso_rad=steers,
                wheel_omega_true=tuple(float(x) for x in omegas),
                brake_cmd_pressures=p_cmd_prev, dt=FIXED_DT,
            )
            est = estimator.step(meas, FIXED_DT)
            est_mu_for_ts = est.mu_wheels
            inp = ControllerInput(
                feedback_source="observer", uses_ideal_tire_force_truth=False,
                u_mps=est.u_mps, v_mps=est.v_mps, speed_mps=est.speed_mps,
                r_radps=est.r_radps, beta_rad=est.beta_rad,
                ax_mps2=est.ax_mps2, ay_mps2=est.ay_mps2,
                delta_rad=est.delta_rad, mu_est=est.mu_mean,
                wheel_omega=est.wheel_omega_radps, wheel_kappa=est.wheel_kappa,
                wheel_fz=est.wheel_fz_N, wheel_fy=est.wheel_fy_N,
                wheel_steer_rad=est.wheel_steer_rad, wheel_mu=est.mu_wheels,
            )
            nom_now = replace(cfg_p52, road_friction=est.mu_mean)
        else:
            if fb_source == "truth" and mu_awareness == "aware":
                mu_ctrl_4 = mu_plant_4
                mu_ctrl_s = float(np.mean(mu_plant_4))
            else:
                mu_ctrl_4 = (blind_mu,) * 4
                mu_ctrl_s = blind_mu
            est_mu_for_ts = mu_ctrl_4
            inp = ControllerInput(
                feedback_source=fb_source, uses_ideal_tire_force_truth=(fb_source in ("truth", "blind")),
                u_mps=u, v_mps=v, speed_mps=spd, r_radps=r, beta_rad=beta_true,
                ax_mps2=ax, ay_mps2=ay, delta_rad=delta_now, mu_est=mu_ctrl_s,
                wheel_omega=tuple(float(x) for x in omegas),
                wheel_kappa=tuple(float(k) for k in kappas),
                wheel_fz=tuple(float(z) for z in fzs),
                wheel_fy=tuple(float(y) for y in fys),
                wheel_steer_rad=steers,
                wheel_mu=mu_ctrl_4 if strategy == "D_v4" else (mu_ctrl_s,) * 4,
            )
            nom_now = replace(cfg_p52, road_friction=mu_ctrl_s)

        t0_c = perf_counter()
        conflict_w = 0
        if strategy == "A":
            p_cmd = (brake_demand,) * 4
        elif strategy == "B":
            u_abs, _, _ = abs_lim.step(inp.wheel_kappa, inp.speed_mps, inp.mu_est, FIXED_DT)
            p_cmd = tuple(min(brake_demand, float(u_abs[i])) for i in range(4))
        else:
            r_ref, _, _ = compute_2dof_reference(inp, nom_now, params)
            mz_des, yaw_err, _, yaw_int = compute_dyc_desired_moment(inp, r_ref, yaw_int, prev_beta, FIXED_DT, params)
            prev_beta = inp.beta_rad
            abs_mu = inp.wheel_mu if (strategy == "D_v4" and inp.wheel_mu is not None) else inp.mu_est
            u_abs, _, _ = abs_lim.step(inp.wheel_kappa, inp.speed_mps, abs_mu, FIXED_DT)
            arms = wheel_yaw_lever_arms_iso(nom_now, inp.wheel_steer_rad)
            if strategy == "C":
                alloc = allocate_non_coordinated_c(brake_demand, mz_des, f_cap, arms, u_abs)
            else:
                alloc = allocate_coordinated_d(
                    brake_demand, mz_des, inp, nom_now, f_cap, arms, u_abs, params, yaw_err_radps=yaw_err
                )
            p_cmd = alloc["pressures"]
            conflict_w = int(alloc.get("conflict_wheels", 0))
        step_times_s.append(perf_counter() - t0_c)
        conflict_list.append(conflict_w)

        if delay_ticks > 0:
            delay_buf.append(p_cmd)
            p_delayed = delay_buf.popleft()
        else:
            p_delayed = p_cmd
        p_cmd_prev = p_delayed
        p_cmd_hist.append(p_delayed)

        alpha_b = 1.0 - math.exp(-FIXED_DT / tau_b) if tau_b > 0 else 1.0
        pressures = pressures + alpha_b * (np.asarray(p_delayed) - pressures)
        torques = pressures * t_max

        ax_sub_sum, ay_sub_sum = 0.0, 0.0
        for _ in range(4):
            fxs, fys, fzs, kappas, steers = eval_forces(u, v, r, omegas, delta_now, ax, ay, mu_plant_4, True)
            fx_b = sum(fxs[i] * math.cos(steers[i]) - fys[i] * math.sin(steers[i]) for i in range(4))
            fy_b = sum(fxs[i] * math.sin(steers[i]) + fys[i] * math.cos(steers[i]) for i in range(4))
            mz_b = sum(
                positions[i][0] * (fxs[i] * math.sin(steers[i]) + fys[i] * math.cos(steers[i]))
                - positions[i][1] * (fxs[i] * math.cos(steers[i]) - fys[i] * math.sin(steers[i]))
                for i in range(4)
            )
            ax = fx_b / m + G * sin_th
            ay = fy_b / m
            ax_sub_sum += ax
            ay_sub_sum += ay
            u_new = max(0.0, u + (ax + r * v) * sub_dt)
            v_new = v + (ay - r * u) * sub_dt
            r_new = r + (mz_b / iz) * sub_dt
            for i in range(4):
                tb_eff = torques[i] if omegas[i] > 0.05 else min(torques[i], max(0.0, -r_w * fxs[i]))
                omegas[i] = max(0.0, omegas[i] + ((-tb_eff - r_w * fxs[i]) / i_w) * sub_dt)
            dist += math.hypot(u, v) * sub_dt
            u, v, r = u_new, v_new, r_new
        ax_sens = 0.25 * ax_sub_sum
        ay_sens = 0.25 * ay_sub_sum

        t_b += FIXED_DT
        spd_now = math.hypot(u, v)
        beta_deg_now = math.degrees(math.atan2(v, max(abs(u), 1.0))) if spd_now > 1.0 else 0.0
        if record_ts and step_idx % 3 == 0:
            ts_rows.append({
                "t": round(t_b, 4),
                "speed_mps": round(spd_now, 3),
                "beta_deg": round(beta_deg_now, 3),
                "mu_fl": round(float(est_mu_for_ts[0]), 4),
                "mu_fr": round(float(est_mu_for_ts[1]), 4),
                "mu_rl": round(float(est_mu_for_ts[2]), 4),
                "mu_rr": round(float(est_mu_for_ts[3]), 4),
            })

        if spd_now >= 2.0:
            valid_betas.append(abs(beta_deg_now))
            r_ref_eval, _, _ = compute_2dof_reference(
                ControllerInput(
                    feedback_source="truth", uses_ideal_tire_force_truth=True,
                    u_mps=u, v_mps=v, speed_mps=spd_now, r_radps=r, beta_rad=0.0,
                    ax_mps2=ax, ay_mps2=ay, delta_rad=delta_now, mu_est=float(np.mean(mu_plant_4)),
                    wheel_omega=(0.0,) * 4, wheel_kappa=(0.0,) * 4, wheel_fz=(0.0,) * 4,
                    wheel_fy=(0.0,) * 4, wheel_steer_rad=steers,
                ),
                replace(cfg_p52, road_friction=float(np.mean(mu_plant_4))),
                DEFAULT_CONTROLLER_PARAMS,
            )
            yaw_errs.append(abs(r - r_ref_eval))

    p_eff = np.asarray(p_cmd_hist[delay_ticks:], dtype=float)
    if len(p_eff) >= 2:
        dt_arr = np.diff(p_eff * t_max, axis=0) / FIXED_DT
        torque_rate_rms = float(np.sqrt(np.mean(dt_arr ** 2)))
    else:
        torque_rate_rms = 0.0

    peak_b = max(valid_betas) if valid_betas else 0.0
    res = {
        "matrix": job["matrix"],
        "model": "M2_CarSimPac52",
        "case_id": job["case_id"],
        "category": job["category"],
        "strategy": strategy,
        "feedback_source": fb_source,
        "tier_id": job.get("tier_id", "default"),
        "tau_b_ms": float(tau_b * 1000.0),
        "delay_ms": float(job.get("delay_ms", 0.0)),
        "reason": reason,
        "onset_sha256": None,
        "physical_instability": bool(peak_b >= 15.0),
        "stopping_m": dist if reason == "stopped" else None,
        "valid_peak_beta_deg": peak_b,
        "yaw_rmse_radps": math.sqrt(sum(e * e for e in yaw_errs) / len(yaw_errs)) if yaw_errs else 0.0,
        "torque_rate_rms_nm_s": torque_rate_rms,
        "abs_dyc_conflict_wheels_mean": float(np.mean(conflict_list)) if conflict_list else 0.0,
        "abs_dyc_conflict_duration_s": sum(1 for c in conflict_list if c > 0) * FIXED_DT,
        "step_compute_us": float(np.mean(step_times_s) * 1e6) if step_times_s else 0.0,
    }
    if record_ts:
        res["timeseries"] = ts_rows
    return res


def _dispatch_worker(job: dict) -> dict:
    if job["runner"] == "m1":
        return run_m1_job(job)
    return run_m2_job(job)


# ---------------------------------------------------------------------------
# 三、生成 4 张出版级高清实图（logs/course-p4-final/）
# ---------------------------------------------------------------------------

def plot_01_generation_matrix(m1_rows: list[dict], m2_rows: list[dict]) -> None:
    configure_matplotlib()
    strats = ("A", "B", "C", "D_v3", "D_v4")
    labels = ("A 常规", "B ABS", "C 非协调", "D_v3.0 正圆", "D_v4.0 软椭圆")
    colors = ("#64748B", "#F59E0B", "#DC2626", "#0F766E", "#1D4ED8")

    fig, axes = plt.subplots(2, 4, figsize=(18.5, 8.8))
    fig.suptitle(
        "P4-D 矩阵 1：五策略代际对照（M1 新 Pacejka 5.2 3D & M2 CarSim Pac5.2 7-DOF，12 常规 + 10 极端）",
        fontsize=13.5, fontweight="bold", y=0.985,
    )

    for r_idx, (pool_name, pool_title) in enumerate([("regular", "常规留出集 (12 组)"), ("extreme", "P3-EXT 极端工况 (10 组)")]):
        sub_m1 = [r for r in m1_rows if r["pool"] == pool_name]
        sub_m2 = [r for r in m2_rows if r["pool"] == pool_name]
        x = np.arange(len(strats))
        w = 0.36

        def _vals(rows, key, stopped_only=False):
            out = []
            for st in strats:
                s = [r for r in rows if r["strategy"] == st and (not stopped_only or r["reason"] == "stopped")]
                if not s:
                    out.append(0.0)
                elif key == "instab_pct":
                    out.append(100.0 * sum(1 for r in s if r["physical_instability"]) / len(s))
                elif key == "stopping_m":
                    vs = [r["stopping_m"] for r in s if r["stopping_m"] is not None]
                    out.append(float(np.mean(vs)) if vs else 0.0)
                else:
                    out.append(float(np.mean([r[key] for r in s])))
            return out

        specs = [
            ("instab_pct", "失稳率 (%)", f"{pool_title}：物理失稳率"),
            ("stopping_m", "均值停距 (m)", f"{pool_title}：均值停车距离"),
            ("valid_peak_beta_deg", "均值峰值 |β| (deg)", f"{pool_title}：均值有效峰值 |β|"),
            ("yaw_rmse_radps", "均值横摆 RMSE (rad/s)", f"{pool_title}：均值横摆跟踪误差"),
        ]
        for c_idx, (key, ylabel, title) in enumerate(specs):
            ax = axes[r_idx, c_idx]
            v1 = _vals(sub_m1, key, stopped_only=(key == "stopping_m"))
            v2 = _vals(sub_m2, key, stopped_only=(key == "stopping_m"))
            b1 = ax.bar(x - w / 2, v1, w, label="M1 新 Pac5.2 3D", color="#2563EB", alpha=0.90)
            b2 = ax.bar(x + w / 2, v2, w, label="M2 CarSim Pac5.2", color="#0F766E", alpha=0.85)
            for bars in (b1, b2):
                for bar in bars:
                    h = bar.get_height()
                    if h > 0.0:
                        fmt = f"{h:.0f}%" if key == "instab_pct" else (f"{h:.1f}" if key in ("stopping_m", "valid_peak_beta_deg") else f"{h:.3f}")
                        ax.text(bar.get_x() + bar.get_width() / 2, h, fmt, ha="center", va="bottom", fontsize=7.0)
            if key == "valid_peak_beta_deg" and pool_name == "extreme":
                ax.axhline(15.0, color="#DC2626", ls="--", lw=1.1, alpha=0.8)
            ax.set_title(title, fontsize=10.5, fontweight="bold")
            ax.set_ylabel(ylabel, fontsize=9.2)
            ax.set_xticks(x)
            ax.set_xticklabels(labels, rotation=18, ha="right", fontsize=8.3)
            ax.set_ylim(0, max(max(v1 + v2) * 1.22, 1.0 if key == "instab_pct" else 0.02))
            ax.grid(axis="y", alpha=0.25)
            if c_idx == 0:
                ax.legend(fontsize=8.2, frameon=False, loc="upper right")

    _ = colors  # 保持调色板索引文档一致
    plt.tight_layout(rect=(0.0, 0.0, 1.0, 0.955))
    fig.savefig(OUT_DIR / "01_p4d_generation_matrix.png", dpi=160)
    plt.close(fig)


def plot_02_three_tier_feedback(fb_rows: list[dict]) -> None:
    configure_matplotlib()
    fig, axes = plt.subplots(2, 3, figsize=(18.2, 9.6))
    fig.suptitle(
        "P4-D 矩阵 2：三档反馈闭环深化对照（blind vs observer [车规噪声+±10%压力误差+Dugoff失配] vs truth）",
        fontsize=13.0, fontweight="bold", y=0.985,
    )

    lkp = {(r["model"], r["case_id"], r["tier_label"]): r for r in fb_rows}

    # 第一行：典型高耦合时序（1: M1 E3外湿分轮 μ_i；2: M1 E3外湿 |β| 三档；3: M1 E2骤降 |β| 与 μ_mean）
    # 子图 0,0：M1 E3 外湿对开 observer 分轮 μ_i 收敛
    ax = axes[0, 0]
    r_e3_obs = lkp.get(("M1_pacejka52", "F6_E3_split_outer_wet", "D_v4_observer"))
    if r_e3_obs and r_e3_obs.get("timeseries"):
        ts = r_e3_obs["timeseries"]
        t = [p["t"] for p in ts]
        mu_out = [0.5 * (p["mu_fl"] + p["mu_rl"]) for p in ts]
        mu_in = [0.5 * (p["mu_fr"] + p["mu_rr"]) for p in ts]
        ax.plot(t, mu_out, color="#DC2626", lw=2.0, label=r"观测器外侧(左) $\hat{\mu}$")
        ax.plot(t, mu_in, color="#1D4ED8", lw=2.0, label=r"观测器内侧(右) $\hat{\mu}$")
        ax.axhline(0.25, color="#DC2626", ls="--", lw=1.1, alpha=0.75, label="真值外侧 0.25")
        ax.axhline(0.85, color="#1D4ED8", ls=":", lw=1.1, alpha=0.75, label="真值内侧 0.85")
    ax.set_title(r"M1 E3 外湿对开：观测器分轮 $\hat{\mu}_i$ 实时分离", fontweight="bold", fontsize=10.5)
    ax.set_xlabel("制动时间 (s)")
    ax.set_ylabel(r"路面附着估计 $\hat{\mu}$")
    mu_peak = max(mu_in) if (r_e3_obs and r_e3_obs.get("timeseries")) else 1.2
    ax.set_ylim(0.05, max(1.65, mu_peak * 1.26))
    ax.grid(alpha=0.25)
    ax.legend(fontsize=8.0, ncol=2, frameon=True, facecolor="white", framealpha=0.92, edgecolor="#E2E8F0", loc="upper center")

    # 子图 0,1：M1 E3 外湿对开三档 + C 组 |β|(t)
    ax = axes[0, 1]
    tier_styles = [
        ("C_blind", "#DC2626", "--", "C 传统盲视"),
        ("D_v4_blind", "#F59E0B", "-.", "D_v4 blind 盲视"),
        ("D_v4_observer", "#1D4ED8", "-", "D_v4 observer 观测闭环"),
        ("D_v4_truth", "#0F766E", ":", "D_v4 truth 理想天花板"),
    ]
    for tl, col, ls, lbl in tier_styles:
        r = lkp.get(("M1_pacejka52", "F6_E3_split_outer_wet", tl))
        if r and r.get("timeseries"):
            ts = r["timeseries"]
            ax.plot([p["t"] for p in ts], [min(35.0, abs(p["beta_deg"])) for p in ts], color=col, ls=ls, lw=2.0, label=lbl)
    ax.axhline(15.0, color="#991B1B", ls="--", lw=1.0, alpha=0.65)
    ax.set_title("M1 E3 外湿对开：|β|(t) 三档闭环对比（截断35°）", fontweight="bold", fontsize=10.5)
    ax.set_xlabel("制动时间 (s)")
    ax.set_ylabel("|β| (deg)")
    ax.set_ylim(0, 46.5)
    ax.grid(alpha=0.25)
    ax.legend(fontsize=8.0, ncol=2, frameon=True, facecolor="white", framealpha=0.92, edgecolor="#E2E8F0", loc="upper center")

    # 子图 0,2：M1 E2 附着骤降三档 |β|(t)
    ax = axes[0, 2]
    for tl, col, ls, lbl in tier_styles:
        r = lkp.get(("M1_pacejka52", "F5_E2_mudrop_09_to_03", tl))
        if r and r.get("timeseries"):
            ts = r["timeseries"]
            ax.plot([p["t"] for p in ts], [min(25.0, abs(p["beta_deg"])) for p in ts], color=col, ls=ls, lw=2.0, label=lbl)
    ax.axhline(15.0, color="#991B1B", ls="--", lw=1.0, alpha=0.65)
    ax.set_title("M1 E2 附着骤降 (0.9→0.3)：|β|(t) 三档闭环", fontweight="bold", fontsize=10.5)
    ax.set_xlabel("制动时间 (s)")
    ax.set_ylabel("|β| (deg)")
    ax.set_ylim(0, 24.0)
    ax.grid(alpha=0.25)
    ax.legend(fontsize=8.0, frameon=False, loc="upper right")

    # 第二行：7 工况汇总柱图（M1 |β|、M2 |β|、M1 & M2 均值横摆 RMSE）
    cids = [c["case_id"] for c in FEEDBACK_CASES]
    clbls = [c["label"] for c in FEEDBACK_CASES]
    x = np.arange(len(cids))
    w = 0.20

    for idx_m, (mkey, mtitle) in enumerate([("M1_pacejka52", "M1 新 Pac5.2：7 工况峰值 |β|（截断40°）"), ("M2_CarSimPac52", "M2 CarSim Pac5.2：7 工况峰值 |β|（截断40°）")]):
        ax = axes[1, idx_m]
        for si, (tl, col, _, lbl) in enumerate(tier_styles):
            vals = [min(40.0, (lkp.get((mkey, cid, tl)) or {}).get("valid_peak_beta_deg", 0.0)) for cid in cids]
            ax.bar(x + (si - 1.5) * w, vals, w, color=col, alpha=0.90, label=lbl)
        ax.axhline(15.0, color="#991B1B", ls="--", lw=1.1, alpha=0.75)
        ax.set_title(mtitle, fontweight="bold", fontsize=10.2)
        ax.set_ylabel("|β| peak (deg)")
        ax.set_xticks(x)
        ax.set_xticklabels(clbls, fontsize=7.6)
        ax.grid(axis="y", alpha=0.25)
        if idx_m == 0:
            ax.legend(fontsize=7.6, frameon=False, loc="upper left")

    # 子图 1,2：M1 & M2 全部 7 工况平均横摆 RMSE 三档对比
    ax = axes[1, 2]
    xt = np.arange(len(tier_styles))
    wm = 0.34
    m1_means = [
        float(np.mean([(lkp.get(("M1_pacejka52", cid, tl)) or {}).get("yaw_rmse_radps", 0.0) for cid in cids]))
        for tl, _, _, _ in tier_styles
    ]
    m2_means = [
        float(np.mean([(lkp.get(("M2_CarSimPac52", cid, tl)) or {}).get("yaw_rmse_radps", 0.0) for cid in cids]))
        for tl, _, _, _ in tier_styles
    ]
    b1 = ax.bar(xt - wm / 2, m1_means, wm, color="#2563EB", alpha=0.90, label="M1 新 Pac5.2 3D")
    b2 = ax.bar(xt + wm / 2, m2_means, wm, color="#0F766E", alpha=0.85, label="M2 CarSim Pac5.2")
    for bars in (b1, b2):
        for bar in bars:
            h = bar.get_height()
            ax.text(bar.get_x() + bar.get_width() / 2, h, f"{h:.3f}", ha="center", va="bottom", fontsize=7.6)
    ax.set_title("7 工况均值横摆 RMSE：observer 逼近 truth", fontweight="bold", fontsize=10.2)
    ax.set_ylabel("均值 Yaw RMSE (rad/s)")
    ax.set_xticks(xt)
    ax.set_xticklabels(["C 盲视", "D_v4\nblind", "D_v4\nobserver", "D_v4\ntruth"], fontsize=8.4)
    ax.set_ylim(0, max(m1_means + m2_means) * 1.25)
    ax.grid(axis="y", alpha=0.25)
    ax.legend(fontsize=8.0, frameon=False, loc="upper right")

    plt.tight_layout(rect=(0.0, 0.0, 1.0, 0.955))
    fig.savefig(OUT_DIR / "02_p4d_three_tier_feedback.png", dpi=160)
    plt.close(fig)


def plot_03_actuator_lag(lag_rows: list[dict]) -> None:
    configure_matplotlib()
    fig, axes = plt.subplots(2, 3, figsize=(18.0, 9.2))
    fig.suptitle(
        "P4-D 矩阵 3：制动执行器时滞与响应带宽敏感性扫参（EMB → EHB → 传统液压 → 恶劣液压，C vs D_v4.0）",
        fontsize=13.0, fontweight="bold", y=0.985,
    )

    tier_ids = [t["tier_id"] for t in ACTUATOR_TIERS]
    tier_lbls = [t["label"] for t in ACTUATOR_TIERS]
    x = np.arange(len(tier_ids))
    lkp = {(r["model"], r["case_id"], r["tier_id"], r["strategy"]): r for r in lag_rows}

    for r_idx, (mkey, mtitle) in enumerate([("M1_pacejka52", "M1 新 Pacejka 5.2 3D"), ("M2_CarSimPac52", "M2 CarSim Pac5.2 7-DOF")]):
        # 列 0：3 工况峰值 |β| 随执行器时滞变化
        ax = axes[r_idx, 0]
        case_styles = [
            ("L1_wet_high_lat_70_R80", "o", "湿弯"),
            ("L2_E1_downhill_10_wet", "s", "E1湿坡"),
            ("L3_E3_split_outer_wet", "^", "E3对开"),
        ]
        for cid, mk, clbl in case_styles:
            yc = [min(45.0, (lkp.get((mkey, cid, tid, "C")) or {}).get("valid_peak_beta_deg", 0.0)) for tid in tier_ids]
            yd = [min(45.0, (lkp.get((mkey, cid, tid, "D_v4")) or {}).get("valid_peak_beta_deg", 0.0)) for tid in tier_ids]
            ax.plot(x, yc, color="#DC2626", ls="--", marker=mk, lw=1.7, ms=5.5, alpha=0.85, label=f"C · {clbl}")
            ax.plot(x, yd, color="#1D4ED8", ls="-", marker=mk, lw=2.1, ms=5.8, label=f"D_v4 · {clbl}")
        ax.axhline(15.0, color="#991B1B", ls=":", lw=1.2)
        ax.set_title(f"{mtitle}：峰值 |β| 随时滞演进（截断45°）", fontweight="bold", fontsize=10.2)
        ax.set_ylabel("|β| peak (deg)")
        ax.set_ylim(0, 49.0)
        ax.set_xticks(x)
        ax.set_xticklabels(tier_lbls, fontsize=7.6)
        ax.grid(alpha=0.25)
        ax.legend(fontsize=7.6, ncol=2, frameon=True, facecolor="white", framealpha=0.88, edgecolor="#E2E8F0", loc="center left")

        # 列 1：3 工况均值横摆 RMSE 与恶化曲线
        ax = axes[r_idx, 1]
        for cid, mk, clbl in case_styles:
            yc = [min(0.50, (lkp.get((mkey, cid, tid, "C")) or {}).get("yaw_rmse_radps", 0.0)) for tid in tier_ids]
            yd = [min(0.50, (lkp.get((mkey, cid, tid, "D_v4")) or {}).get("yaw_rmse_radps", 0.0)) for tid in tier_ids]
            ax.plot(x, yc, color="#DC2626", ls="--", marker=mk, lw=1.7, ms=5.5, alpha=0.85, label=f"C · {clbl}")
            ax.plot(x, yd, color="#1D4ED8", ls="-", marker=mk, lw=2.1, ms=5.8, label=f"D_v4 · {clbl}")
        ax.set_title(f"{mtitle}：横摆跟踪 RMSE（截断0.50）", fontweight="bold", fontsize=10.2)
        ax.set_ylabel("Yaw RMSE (rad/s)")
        ax.set_xticks(x)
        ax.set_xticklabels(tier_lbls, fontsize=7.6)
        ax.grid(alpha=0.25)

        # 列 2：制动转矩振荡率 RMS (左轴) 与 C 组 ABS-DYC 冲突时长 (右轴柱图)
        ax = axes[r_idx, 2]
        tr_c = [float(np.mean([(lkp.get((mkey, c["case_id"], tid, "C")) or {}).get("torque_rate_rms_nm_s", 0.0) for c in ACTUATOR_CASES])) / 1000.0 for tid in tier_ids]
        tr_d = [float(np.mean([(lkp.get((mkey, c["case_id"], tid, "D_v4")) or {}).get("torque_rate_rms_nm_s", 0.0) for c in ACTUATOR_CASES])) / 1000.0 for tid in tier_ids]
        cf_c = [float(np.mean([(lkp.get((mkey, c["case_id"], tid, "C")) or {}).get("abs_dyc_conflict_duration_s", 0.0) for c in ACTUATOR_CASES])) for tid in tier_ids]
        ax2 = ax.twinx()
        ax2.bar(x, cf_c, width=0.42, color="#FCA5A5", alpha=0.45, label="C 组 ABS-DYC 冲突时长 (s)")
        ax.plot(x, tr_c, color="#DC2626", ls="--", marker="o", lw=2.0, label="C 组转矩变化率 (kNm/s)")
        ax.plot(x, tr_d, color="#1D4ED8", ls="-", marker="s", lw=2.2, label="D_v4 转矩变化率 (kNm/s)")
        ax.set_title(f"{mtitle}：转矩振荡率与 ABS-DYC 冲突", fontweight="bold", fontsize=10.2)
        ax.set_ylabel("制动转矩变化率 RMS (kNm/s)")
        ax2.set_ylabel("C 组冲突持续时长 (s)", color="#B91C1C")
        ax.set_ylim(0, max(max(tr_c + tr_d) * 1.48, 4.5))
        ax2.set_ylim(0, max(max(cf_c) * 1.48, 1.0))
        ax.set_xticks(x)
        ax.set_xticklabels(tier_lbls, fontsize=7.6)
        ax.grid(alpha=0.25)
        h1, l1 = ax.get_legend_handles_labels()
        h2, l2 = ax2.get_legend_handles_labels()
        ax2.legend(
            h1 + h2, l1 + l2, fontsize=7.6, ncol=2, frameon=True,
            facecolor="white", framealpha=0.92, edgecolor="#E2E8F0", loc="upper center",
        )

    plt.tight_layout(rect=(0.0, 0.0, 1.0, 0.955))
    fig.savefig(OUT_DIR / "03_p4d_actuator_lag_sensitivity.png", dpi=160)
    plt.close(fig)


def plot_04_pareto_tradeoffs(m1_rows: list[dict], m2_rows: list[dict]) -> None:
    configure_matplotlib()
    fig, axes = plt.subplots(2, 2, figsize=(15.2, 10.0))
    fig.suptitle(
        "P4-D 停距—稳定性 Pareto 前沿演进图（A → B → C → D_v3.0 正圆硬截断 → D_v4.0 软约束椭圆）",
        fontsize=13.0, fontweight="bold", y=0.985,
    )

    strats = [
        ("A", "A 常规制动", "#64748B", "X"),
        ("B", "B 单独 ABS", "#F59E0B", "D"),
        ("C", "C 非协调 ABS+DYC", "#DC2626", "^"),
        ("D_v3", "D_v3.0 正圆硬截断", "#0F766E", "s"),
        ("D_v4", "D_v4.0 软约束椭圆", "#1D4ED8", "o"),
    ]

    # 按象限定制向内偏移（单位：pt），杜绝任何标签压点/压线/压图例/裁边
    offsets_map = {
        ("regular", 0): {"A": (-70, -24), "B": (12, 10), "C": (12, 10), "D_v3": (12, -16), "D_v4": (-88, 12)},
        ("regular", 1): {"A": (-74, -24), "B": (12, 10), "C": (-72, -24), "D_v3": (10, 14), "D_v4": (-86, 12)},
        ("extreme", 0): {"A": (-110, 10), "B": (14, 4), "C": (14, -22), "D_v3": (-118, 16), "D_v4": (14, 14)},
        ("extreme", 1): {"A": (14, -10), "B": (14, 14), "C": (-118, -26), "D_v3": (-20, 26), "D_v4": (-90, 18)},
    }

    for r_idx, (pool_name, pool_title) in enumerate([("regular", "常规留出集 (12 组)"), ("extreme", "P3-EXT 极端工况 (10 组)")]):
        for c_idx, (rows, mtitle) in enumerate([(m1_rows, "M1 新 Pacejka 5.2 3D"), (m2_rows, "M2 CarSim Pac5.2 7-DOF")]):
            ax = axes[r_idx, c_idx]
            sub = [r for r in rows if r["pool"] == pool_name]
            pts_x, pts_y = [], []
            off_tbl = offsets_map[(pool_name, c_idx)]
            for st, lbl, col, mk in strats:
                s = [r for r in sub if r["strategy"] == st and r["stopping_m"] is not None]
                if not s:
                    continue
                mx = float(np.mean([r["stopping_m"] for r in s]))
                my = float(np.mean([r["yaw_rmse_radps"] for r in s]))
                mb = float(np.mean([r["valid_peak_beta_deg"] for r in s]))
                instab = sum(1 for r in sub if r["strategy"] == st and r["physical_instability"])
                pts_x.append(mx)
                pts_y.append(my)
                size = 145 if st == "D_v4" else 105
                ax.scatter(mx, my, s=size, color=col, marker=mk, edgecolor="white", lw=1.0, zorder=5, label=lbl)
                ox, oy = off_tbl[st]
                tag = f"{st} ({mx:.1f}m, |β|={mb:.1f}°, 失稳{instab})" if pool_name == "extreme" else f"{st} ({mx:.1f}m, |β|={mb:.1f}°)"
                ax.annotate(
                    tag,
                    xy=(mx, my),
                    xytext=(ox, oy),
                    textcoords="offset points",
                    fontsize=7.9,
                    fontweight="bold" if st == "D_v4" else "normal",
                    color=col,
                    bbox={"boxstyle": "round,pad=0.2", "facecolor": "white", "edgecolor": "none", "alpha": 0.78},
                    arrowprops={"arrowstyle": "-", "color": col, "alpha": 0.50, "lw": 0.9},
                )
            # 连线展示 C -> D_v3 -> D_v4 演进轨迹
            if len(pts_x) >= 5:
                ax.plot(pts_x[2:5], pts_y[2:5], color="#334155", ls="--", lw=1.3, alpha=0.6, zorder=3)
            ax.set_title(f"{mtitle} · {pool_title}", fontweight="bold", fontsize=10.8)
            ax.set_xlabel("均值停车距离 (m)  ← 越短越好", fontsize=9.2)
            ax.set_ylabel("均值横摆跟踪 RMSE (rad/s)  ← 越低越好", fontsize=9.2)
            if pts_x and pts_y:
                xspan = max(pts_x) - min(pts_x)
                yspan = max(pts_y) - min(pts_y)
                ax.set_xlim(min(pts_x) - max(xspan * 0.30, 1.7), max(pts_x) + max(xspan * 0.44, 2.2))
                ax.set_ylim(max(0.0, min(pts_y) - max(yspan * 0.16, 0.005)), max(pts_y) + max(yspan * 0.24, 0.015))
            ax.grid(alpha=0.25)
            if r_idx == 0 and c_idx == 0:
                ax.legend(fontsize=8.0, frameon=True, facecolor="white", framealpha=0.9, edgecolor="#E2E8F0", loc="upper left")

    plt.tight_layout(rect=(0.0, 0.0, 1.0, 0.955))
    fig.savefig(OUT_DIR / "04_p4d_pareto_and_tradeoffs.png", dpi=160)
    plt.close(fig)


# ---------------------------------------------------------------------------
# 四、主入口：统一组装全量三矩阵任务并在 max_workers=16 池中执行
# ---------------------------------------------------------------------------

def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    pac_path = CARSIM_DATA / "Tires" / "Pacejka52" / "Pac52_101.par"
    pac52 = parse_carsim_pac52(pac_path) if pac_path.is_file() else dict(CARSIM_PAC52_101)

    jobs: list[dict] = []

    # 1) 矩阵 1：五策略代际对照（12 常规 + 10 极端 × 5 策略 × M1/M2）
    for cid, sp, rad, mu, bd, cat in REGULAR_CASES:
        for st in ("A", "B", "C", "D_v3", "D_v4"):
            base = {
                "matrix": "M1_generation", "pool": "regular",
                "case_id": cid, "category": cat, "speed_kph": sp, "radius_m": rad,
                "mu_init": mu, "brake_demand": bd, "strategy": st,
                "feedback_source": "truth", "mu_awareness": "aware",
            }
            jobs.append({"runner": "m1", **base})
            jobs.append({"runner": "m2", "pac52": pac52, **base})

    for c in EXTREME_CASES:
        # M1 新 Pac5.2 轮胎在 80/R80/μ0.9 超过横峰稳态准入极限，全五策略统一使用已验证可准入的 75 km/h 以保同起点 SHA-256 一致
        sp_m1 = 75.0 if (c.speed_kph == 80.0 and c.radius_m == 80.0 and c.mu_init >= 0.85) else c.speed_kph
        for st in ("A", "B", "C", "D_v3", "D_v4"):
            common = {
                "matrix": "M1_generation", "pool": "extreme",
                "case_id": c.case_id, "category": c.category,
                "radius_m": c.radius_m, "mu_init": c.mu_init, "brake_demand": c.brake_demand,
                "downhill_grade_pct": c.downhill_grade_pct,
                "mu_drop_to": c.mu_drop_to, "mu_drop_delay_s": c.mu_drop_delay_s,
                "split_outer_mu": c.split_outer_mu, "split_inner_mu": c.split_inner_mu,
                "steer_ramp_delta_deg": c.steer_ramp_delta_deg,
                "steer_ramp_duration_s": c.steer_ramp_duration_s,
                "mu_awareness": c.mu_awareness, "blind_mu": c.mu_init,
                "strategy": st, "feedback_source": "truth",
            }
            jobs.append({"runner": "m1", "speed_kph": sp_m1, **common})
            jobs.append({"runner": "m2", "speed_kph": c.speed_kph, "pac52": pac52, **common})

    # 2) 矩阵 2：三档反馈闭环深化对照（7 工况 × C_blind / D_v4_blind / D_v4_observer / D_v4_truth × M1/M2）
    ts_cases = {"F5_E2_mudrop_09_to_03", "F6_E3_split_outer_wet"}
    fb_specs = (
        ("C_blind", "C", "blind", "blind"),
        ("D_v4_blind", "D_v4", "blind", "blind"),
        ("D_v4_observer", "D_v4", "observer", "blind"),
        ("D_v4_truth", "D_v4", "truth", "aware"),
    )
    for fc in FEEDBACK_CASES:
        for tier_label, st, fb_src, aware in fb_specs:
            common = {
                "matrix": "M2_feedback", "tier_label": tier_label,
                "case_id": fc["case_id"], "category": fc["category"],
                "speed_kph": fc["speed_kph"], "radius_m": fc["radius_m"],
                "mu_init": fc["mu_init"], "brake_demand": fc["brake_demand"],
                "downhill_grade_pct": fc.get("downhill_grade_pct", 0.0),
                "mu_drop_to": fc.get("mu_drop_to"), "mu_drop_delay_s": fc.get("mu_drop_delay_s", 0.15),
                "split_outer_mu": fc.get("split_outer_mu"), "split_inner_mu": fc.get("split_inner_mu"),
                "blind_mu": fc["blind_mu"], "strategy": st,
                "feedback_source": fb_src, "mu_awareness": aware,
                "record_ts": fc["case_id"] in ts_cases,
            }
            jobs.append({"runner": "m1", **common})
            jobs.append({"runner": "m2", "pac52": pac52, **common})

    # 3) 矩阵 3：制动执行器时滞与带宽扫参（3 高耦合工况 × 4 档执行器 × C/D_v4 × M1/M2）
    for ac in ACTUATOR_CASES:
        for tier in ACTUATOR_TIERS:
            for st in ("C", "D_v4"):
                common = {
                    "matrix": "M3_actuator_lag",
                    "case_id": ac["case_id"], "category": ac["category"],
                    "speed_kph": ac["speed_kph"], "radius_m": ac["radius_m"],
                    "mu_init": ac["mu_init"], "brake_demand": ac["brake_demand"],
                    "downhill_grade_pct": ac.get("downhill_grade_pct", 0.0),
                    "split_outer_mu": ac.get("split_outer_mu"), "split_inner_mu": ac.get("split_inner_mu"),
                    "mu_awareness": ac["mu_awareness"], "strategy": st,
                    "feedback_source": "truth",
                    "tier_id": tier["tier_id"], "tau_b_ms": tier["tau_b_ms"],
                    "delay_ms": tier["delay_ms"], "delay_ticks": tier["delay_ticks"],
                }
                jobs.append({"runner": "m1", **common})
                jobs.append({"runner": "m2", "pac52": pac52, **common})

    total = len(jobs)
    t0_all = perf_counter()
    print(f"=== P4-D FULL DEEP EVAL: dispatching {total} jobs (M1 + M2) across max_workers={MAX_WORKERS} ===", flush=True)
    results: list[dict] = [{}] * total
    with ProcessPoolExecutor(max_workers=MAX_WORKERS) as pool:
        fut_map = {pool.submit(_dispatch_worker, job): idx for idx, job in enumerate(jobs)}
        for done_n, fut in enumerate(as_completed(fut_map), 1):
            idx = fut_map[fut]
            res = fut.result()
            # 透传额外元数据字段（pool / tier_label）
            if "pool" in jobs[idx]:
                res["pool"] = jobs[idx]["pool"]
            if "tier_label" in jobs[idx]:
                res["tier_label"] = jobs[idx]["tier_label"]
            results[idx] = res
            if done_n % 30 == 0 or done_n == total:
                print(f"  progress: {done_n}/{total} ({perf_counter() - t0_all:.1f}s)", flush=True)

    # 分拣三矩阵结果
    m1_gen = [r for r in results if r["matrix"] == "M1_generation" and r["model"] == "M1_pacejka52"]
    m2_gen = [r for r in results if r["matrix"] == "M1_generation" and r["model"] == "M2_CarSimPac52"]
    fb_rows = [r for r in results if r["matrix"] == "M2_feedback"]
    lag_rows = [r for r in results if r["matrix"] == "M3_actuator_lag"]

    # 核验矩阵 1 M1 同工况五策略 onset_sha256 逐位一致
    sha_checks: dict[str, bool] = {}
    for cid in sorted({r["case_id"] for r in m1_gen}):
        hashes = {r["onset_sha256"] for r in m1_gen if r["case_id"] == cid}
        sha_checks[cid] = (len(hashes) == 1 and None not in hashes)

    def _agg_gen(rows: list[dict], pool_name: str) -> dict:
        out = {}
        for st in ("A", "B", "C", "D_v3", "D_v4"):
            sub = [r for r in rows if r["pool"] == pool_name and r["strategy"] == st]
            stopped = [r for r in sub if r["reason"] == "stopped" and r["stopping_m"] is not None]
            out[st] = {
                "n_total": len(sub),
                "n_stopped": len(stopped),
                "instab_count": sum(1 for r in sub if r["physical_instability"]),
                "instab_rate_pct": round(100.0 * sum(1 for r in sub if r["physical_instability"]) / max(len(sub), 1), 2),
                "mean_stop_m": round(float(np.mean([r["stopping_m"] for r in stopped])), 3) if stopped else None,
                "mean_peak_beta_deg": round(float(np.mean([r["valid_peak_beta_deg"] for r in sub])), 3),
                "mean_yaw_rmse": round(float(np.mean([r["yaw_rmse_radps"] for r in sub])), 5),
                "mean_torque_rate_rms_nm_s": round(float(np.mean([r["torque_rate_rms_nm_s"] for r in sub])), 1),
                "mean_step_compute_us": round(float(np.mean([r["step_compute_us"] for r in sub])), 2),
            }
        return out

    # 矩阵 2 汇总：计算 observer 相对 blind 改善幅度、逼近 truth 天花板比例及严格同停配对停距
    fb_summary: dict[str, dict] = {}
    all_fb_cids = [fc["case_id"] for fc in FEEDBACK_CASES]
    fb_tier_labels = [tl for tl, _, _, _ in fb_specs]
    for mkey in ("M1_pacejka52", "M2_CarSimPac52"):
        stopped_by_tier = {
            tl: {
                r["case_id"]
                for r in fb_rows
                if r["model"] == mkey
                and r["tier_label"] == tl
                and r["reason"] == "stopped"
                and r["stopping_m"] is not None
            }
            for tl in fb_tier_labels
        }
        paired_stopped_cids = [
            cid for cid in all_fb_cids if all(cid in stopped_by_tier[tl] for tl in fb_tier_labels)
        ]
        paired_set = set(paired_stopped_cids)
        non_stopped_cases = [
            {"tier_label": r["tier_label"], "case_id": r["case_id"], "reason": r["reason"]}
            for r in fb_rows
            if r["model"] == mkey and (r["reason"] != "stopped" or r["stopping_m"] is None)
        ]

        tier_stats: dict = {
            "paired_stopped_case_ids": paired_stopped_cids,
            "non_stopped_cases": non_stopped_cases,
        }
        for tl, _, _, _ in fb_specs:
            sub = [r for r in fb_rows if r["model"] == mkey and r["tier_label"] == tl]
            stopped = [r for r in sub if r["reason"] == "stopped" and r["stopping_m"] is not None]
            paired_stops = [r["stopping_m"] for r in stopped if r["case_id"] in paired_set]
            tier_stats[tl] = {
                "n_total": len(sub),
                "n_stopped": len(stopped),
                "instab_count": sum(1 for r in sub if r["physical_instability"]),
                "mean_stop_m": round(float(np.mean([r["stopping_m"] for r in stopped])), 3) if stopped else None,
                "paired_n_stopped": len(paired_stops),
                "paired_mean_stop_m": round(float(np.mean(paired_stops)), 3) if paired_stops else None,
                "mean_peak_beta_deg": round(float(np.mean([r["valid_peak_beta_deg"] for r in sub])), 3),
                "mean_yaw_rmse": round(float(np.mean([r["yaw_rmse_radps"] for r in sub])), 5),
            }
        b_yaw = tier_stats["D_v4_blind"]["mean_yaw_rmse"]
        o_yaw = tier_stats["D_v4_observer"]["mean_yaw_rmse"]
        t_yaw = tier_stats["D_v4_truth"]["mean_yaw_rmse"]
        b_beta = tier_stats["D_v4_blind"]["mean_peak_beta_deg"]
        o_beta = tier_stats["D_v4_observer"]["mean_peak_beta_deg"]
        t_beta = tier_stats["D_v4_truth"]["mean_peak_beta_deg"]
        tier_stats["observer_gain_analysis"] = {
            "yaw_rmse_reduction_vs_blind_pct": round(100.0 * (b_yaw - o_yaw) / max(b_yaw, 1e-9), 2),
            "yaw_ceiling_capture_pct": round(100.0 * (b_yaw - o_yaw) / max(b_yaw - t_yaw, 1e-9), 2) if b_yaw > t_yaw + 1e-6 else None,
            "beta_reduction_vs_blind_pct": round(100.0 * (b_beta - o_beta) / max(b_beta, 1e-9), 2),
            "beta_ceiling_capture_pct": round(100.0 * (b_beta - o_beta) / max(b_beta - t_beta, 1e-9), 2) if b_beta > t_beta + 1e-6 else None,
        }
        fb_summary[mkey] = tier_stats

    # 矩阵 3 汇总：按执行器档位统计失稳数、横摆 RMSE 相对 EMB 恶化率、冲突与转矩振荡
    lag_summary: dict[str, dict] = {}
    for mkey in ("M1_pacejka52", "M2_CarSimPac52"):
        lag_summary[mkey] = {}
        for st in ("C", "D_v4"):
            base_sub = [r for r in lag_rows if r["model"] == mkey and r["strategy"] == st and r["tier_id"] == "EMB"]
            base_yaw = float(np.mean([r["yaw_rmse_radps"] for r in base_sub]))
            tiers_out = {}
            for tier in ACTUATOR_TIERS:
                tid = tier["tier_id"]
                sub = [r for r in lag_rows if r["model"] == mkey and r["strategy"] == st and r["tier_id"] == tid]
                m_yaw = float(np.mean([r["yaw_rmse_radps"] for r in sub]))
                tiers_out[tid] = {
                    "tau_b_ms": tier["tau_b_ms"],
                    "delay_ms": tier["delay_ms"],
                    "instab_count": sum(1 for r in sub if r["physical_instability"]),
                    "mean_stop_m": round(float(np.mean([r["stopping_m"] for r in sub if r["stopping_m"] is not None])), 3),
                    "mean_peak_beta_deg": round(float(np.mean([r["valid_peak_beta_deg"] for r in sub])), 3),
                    "mean_yaw_rmse": round(m_yaw, 5),
                    "yaw_degradation_vs_emb_pct": round(100.0 * (m_yaw - base_yaw) / max(base_yaw, 1e-9), 2),
                    "mean_conflict_wheels": round(float(np.mean([r["abs_dyc_conflict_wheels_mean"] for r in sub])), 3),
                    "mean_conflict_duration_s": round(float(np.mean([r["abs_dyc_conflict_duration_s"] for r in sub])), 3),
                    "mean_torque_rate_rms_nm_s": round(float(np.mean([r["torque_rate_rms_nm_s"] for r in sub])), 1),
                }
            lag_summary[mkey][st] = tiers_out

    # 生成 4 张出版级高清实图
    plot_01_generation_matrix(m1_gen, m2_gen)
    plot_02_three_tier_feedback(fb_rows)
    plot_03_actuator_lag(lag_rows)
    plot_04_pareto_tradeoffs(m1_gen, m2_gen)

    # 剥离冗长时序后写 CSV 与主汇总 JSON
    def _strip_ts(rows: list[dict]) -> list[dict]:
        return [{k: v for k, v in r.items() if k != "timeseries"} for r in rows]

    csv_fields = [
        "matrix", "pool", "tier_label", "tier_id", "model", "case_id", "category",
        "strategy", "feedback_source", "tau_b_ms", "delay_ms", "reason", "onset_sha256",
        "physical_instability", "stopping_m", "valid_peak_beta_deg", "yaw_rmse_radps",
        "yaw_rmse_controller_ref_radps", "torque_rate_rms_nm_s",
        "abs_dyc_conflict_wheels_mean", "abs_dyc_conflict_duration_s", "step_compute_us",
    ]
    for fname, subset in [
        ("p4d_matrix1_generation.csv", m1_gen + m2_gen),
        ("p4d_matrix2_feedback.csv", fb_rows),
        ("p4d_matrix3_actuator_lag.csv", lag_rows),
    ]:
        with (OUT_DIR / fname).open("w", newline="", encoding="utf-8-sig") as f:
            writer = csv.DictWriter(f, fieldnames=csv_fields, extrasaction="ignore")
            writer.writeheader()
            writer.writerows(_strip_ts(subset))

    summary = {
        "total_jobs": total,
        "elapsed_s": round(perf_counter() - t0_all, 2),
        "max_workers": MAX_WORKERS,
        "matrix1_onset_sha256_all_match": all(sha_checks.values()),
        "matrix1_onset_sha256_by_case": sha_checks,
        "matrix1_generation_summary": {
            "M1_pacejka52": {"regular": _agg_gen(m1_gen, "regular"), "extreme": _agg_gen(m1_gen, "extreme")},
            "M2_CarSimPac52": {"regular": _agg_gen(m2_gen, "regular"), "extreme": _agg_gen(m2_gen, "extreme")},
        },
        "matrix2_three_tier_feedback_summary": fb_summary,
        "matrix3_actuator_lag_summary": lag_summary,
        "matrix1_rows": _strip_ts(m1_gen + m2_gen),
        "matrix2_rows": _strip_ts(fb_rows),
        "matrix3_rows": _strip_ts(lag_rows),
    }
    (OUT_DIR / "p4d_summary.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")

    # 控制台打印核心汇总
    brief = {k: v for k, v in summary.items() if not k.endswith("_rows") and k != "matrix1_onset_sha256_by_case"}
    print(json.dumps(brief, indent=2, ensure_ascii=False))


def replot_from_saved() -> None:
    """基于已落盘的 p4d_summary.json 快速重绘 4 张出版级实图（仅补跑 8 条 M1 时序记录供图 2 使用）。"""
    summary = json.loads((OUT_DIR / "p4d_summary.json").read_text(encoding="utf-8"))
    m1_gen = [r for r in summary["matrix1_rows"] if r["model"] == "M1_pacejka52"]
    m2_gen = [r for r in summary["matrix1_rows"] if r["model"] == "M2_CarSimPac52"]
    fb_rows = list(summary["matrix2_rows"])
    lag_rows = list(summary["matrix3_rows"])

    ts_cases = {"F5_E2_mudrop_09_to_03", "F6_E3_split_outer_wet"}
    fb_specs = (
        ("C_blind", "C", "blind", "blind"),
        ("D_v4_blind", "D_v4", "blind", "blind"),
        ("D_v4_observer", "D_v4", "observer", "blind"),
        ("D_v4_truth", "D_v4", "truth", "aware"),
    )
    ts_jobs = []
    for fc in FEEDBACK_CASES:
        if fc["case_id"] not in ts_cases:
            continue
        for tier_label, st, fb_src, aware in fb_specs:
            ts_jobs.append({
                "runner": "m1", "matrix": "M2_feedback", "tier_label": tier_label,
                "case_id": fc["case_id"], "category": fc["category"],
                "speed_kph": fc["speed_kph"], "radius_m": fc["radius_m"],
                "mu_init": fc["mu_init"], "brake_demand": fc["brake_demand"],
                "downhill_grade_pct": fc.get("downhill_grade_pct", 0.0),
                "mu_drop_to": fc.get("mu_drop_to"), "mu_drop_delay_s": fc.get("mu_drop_delay_s", 0.15),
                "split_outer_mu": fc.get("split_outer_mu"), "split_inner_mu": fc.get("split_inner_mu"),
                "blind_mu": fc["blind_mu"], "strategy": st,
                "feedback_source": fb_src, "mu_awareness": aware, "record_ts": True,
            })
    with ProcessPoolExecutor(max_workers=8) as pool:
        ts_results = list(pool.map(run_m1_job, ts_jobs))
    ts_map = {(j["case_id"], j["tier_label"]): r.get("timeseries", []) for j, r in zip(ts_jobs, ts_results, strict=True)}
    for r in fb_rows:
        if r["model"] == "M1_pacejka52" and (r["case_id"], r["tier_label"]) in ts_map:
            r["timeseries"] = ts_map[(r["case_id"], r["tier_label"])]

    plot_01_generation_matrix(m1_gen, m2_gen)
    plot_02_three_tier_feedback(fb_rows)
    plot_03_actuator_lag(lag_rows)
    plot_04_pareto_tradeoffs(m1_gen, m2_gen)
    print("Replotted all 4 figures cleanly into logs/course-p4-final/")


if __name__ == "__main__":
    if "--replot-only" in sys.argv:
        replot_from_saved()
    else:
        main()
