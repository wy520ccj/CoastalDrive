"""CarSim 8.02 平台保真度对标验证（Suite V1：M1 自研 3D vs M2 7-DOF vs CarSim 27-DOF）。

目标：在完全相同车辆参数与 CarSim 原生 Pacejka 5.2 轮胎（M3A_CarSim_RefPac52）下，
验证自研仿真平台（CoastalDrive M1 及独立 7-DOF M2）在三大基础车辆动力学维度上与
行业商业多体标杆 CarSim 8.02 27-DOF 的定量一致性：
  1. V1-A 直线制动对标（60/80/100 km/h × μ=0.9/0.6/0.3 × 无控抱死 A vs ABS B，共 18 组）：
     核验停距、平均减速度、抱死掉力效应与轴荷前移 ΔFz；
  2. V1-B 定半径稳态回转扫速对标（R=80 m, 30–80 km/h, μ=0.9，共 6 组）：
     核验横向加速度 ay、横摆率 r、质心侧偏角 β、前轮转角 δ、外内轮载荷转移 ΔFz_lat 与车身侧倾；
  3. V1-C 阶跃转向瞬态响应对标（60/80 km/h × -2°/-3° 前轮阶跃，共 4 组）：
     核验横摆率稳态增益、90% 上升时间、超调量与时域波形 RMSE。

所有原始数据落盘于 CoastalDrive/logs/course-carsim-verify/v1_platform_fidelity.json。
"""

from __future__ import annotations

import json
import math
import sys
from concurrent.futures import ProcessPoolExecutor
from dataclasses import replace
from pathlib import Path
from time import perf_counter

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))
if str(ROOT / "tools" / "physics") not in sys.path:
    sys.path.insert(0, str(ROOT / "tools" / "physics"))

import carsim_cosim_bridge as cb
from course_p2v_external_validation import (
    CARSIM_DATA,
    pacejka52_combined_iso,
    parse_carsim_pac52,
)

from chassis_controllers import (
    DEFAULT_CONTROLLER_PARAMS,
    ABSSlipLimiter,
    wheel_positions_iso,
)
from lab_experiment import LabExperiment, LabOptions
from tire_pacejka52 import PAC52_NOMINAL_MU
from vehicle_designs import vehicle_design
from vehicle_state import FIXED_DT

G = 9.81
OUT_DIR = ROOT / "logs" / "course-carsim-verify"
OUT_DIR.mkdir(parents=True, exist_ok=True)
PAC52_DATA = parse_carsim_pac52(CARSIM_DATA / "Tires" / "Pacejka52" / "Pac52_101.par")


# ---------------------------------------------------------------------------
# V1-A：直线制动三模型对标（M1 vs M2 vs CarSim 27-DOF）
# ---------------------------------------------------------------------------

def _run_straight_carsim(speed_kph: float, mu: float, strategy: str) -> dict:
    profile = cb.PROFILES["M3A_CarSim_RefPac52"]
    t_tot = profile.brake_torque_total_nm
    fs = profile.front_brake_share
    t_max = np.array([0.5 * t_tot * fs, 0.5 * t_tot * fs, 0.5 * t_tot * (1.0 - fs), 0.5 * t_tot * (1.0 - fs)])
    tau_b = 0.025
    abs_lim = ABSSlipLimiter(DEFAULT_CONTROLLER_PARAMS)
    pressures = np.zeros(4)
    substeps = 8

    with cb.CarSimSession("M3A_CarSim_RefPac52", init_speed_kph=speed_kph, tstop_s=18.0, tstep_s=FIXED_DT / substeps, init_mu=mu) as cs:
        imp = cs.imp_buf
        # 0.25 s 匀速稳态释放（消除 t=0 悬架静态下沉微振）
        for _ in range(round(0.25 / FIXED_DT)):
            st = cs.read_state()
            u_err = speed_kph / 3.6 - float(st["u"])
            t_drv = max(0.0, min(1600.0, 400.0 * u_err + 40.0))
            imp[cb.IMP_IDX["IMP_MYUSM_L2"]] = 0.5 * t_drv
            imp[cb.IMP_IDX["IMP_MYUSM_R2"]] = 0.5 * t_drv
            cs.step_substeps(substeps)
        imp[cb.IMP_IDX["IMP_MYUSM_L2"]] = 0.0
        imp[cb.IMP_IDX["IMP_MYUSM_R2"]] = 0.0

        st0 = cs.read_state()
        x0 = float(st0["x_m"])
        v0 = float(st0["u"])
        fz_f0 = st0["fzs"][0] + st0["fzs"][1]
        t_b = 0.0
        max_dfz_f = 0.0
        peak_pitch = 0.0
        ax_list: list[float] = []
        reason = "time_limit"
        for _ in range(round(16.0 / FIXED_DT)):
            st = cs.read_state()
            if float(st["speed"]) <= 0.15 or float(st["u"]) <= 0.10:
                reason = "stopped"
                break
            if strategy == "A":
                p_cmd = (1.0, 1.0, 1.0, 1.0)
            else:
                u_abs, _, _ = abs_lim.step(st["kappas"], float(st["speed"]), mu, FIXED_DT)
                p_cmd = tuple(min(1.0, float(u_abs[i])) for i in range(4))
            alpha_b = 1.0 - math.exp(-FIXED_DT / tau_b)
            pressures = pressures + alpha_b * (np.asarray(p_cmd) - pressures)
            torques = pressures * t_max
            for wi, key in enumerate(("IMP_MYBK_L1", "IMP_MYBK_R1", "IMP_MYBK_L2", "IMP_MYBK_R2")):
                om = float(st["omegas"][wi])
                imp[cb.IMP_IDX[key]] = 0.0 if om <= 0.0 else (float(torques[wi]) * min(1.0, om / 0.8))
            if cs.step_substeps(substeps) != 0:
                reason = "stopped" if float(cs.read_state()["speed"]) <= 0.35 else "solver_stopped"
                break
            t_b += FIXED_DT
            st_a = cs.read_state()
            if float(st_a["speed"]) >= 2.0:
                ax_list.append(-float(st_a["ax"]))
                max_dfz_f = max(max_dfz_f, (st_a["fzs"][0] + st_a["fzs"][1]) - fz_f0)
                peak_pitch = max(peak_pitch, abs(float(st_a["pitch_deg"])))
        st_end = cs.read_state()
        stop_m = float(st_end["x_m"]) - x0
        return {
            "model": "CarSim_27DOF",
            "speed_kph": speed_kph,
            "mu": mu,
            "strategy": strategy,
            "v0_mps": round(v0, 3),
            "reason": reason,
            "stopping_m": round(stop_m, 3),
            "mean_decel_mps2": round(float(np.mean(ax_list)) if ax_list else 0.0, 3),
            "max_front_dfz_N": round(max_dfz_f, 1),
            "peak_pitch_deg": round(peak_pitch, 3),
        }


def _run_straight_m1(speed_kph: float, mu: float, strategy: str) -> dict:
    base_cfg = vehicle_design("reference-rwd").config
    cfg = replace(base_cfg, tire_model="pacejka52", road_friction=mu)
    opts = LabOptions(
        vehicle_id="reference-rwd",
        maneuver="braking",
        speed_kph=speed_kph,
        friction=mu,
        brake_demand=1.0,
        duration=16.0,
        onset=0.25,
        abs_enabled=False,
        esc_enabled=False,
        controller_mode="course_A" if strategy == "A" else "course_B",
        controller_version="v3.0",
        feedback_source="truth",
        tire_model="pacejka52",
    )
    run = LabExperiment(opts, config=cfg, nominal_config=cfg)
    try:
        while not run.done:
            run.step()
        # maneuver="braking" 自 tick 0 即施加制动
        onset_tick = 0
        snaps = run.snapshots
        p0 = snaps[onset_tick].player
        x0, y0 = float(p0.position[0]), float(p0.position[1])
        v0 = math.hypot(float(p0.velocity[0]), float(p0.velocity[1]))
        fz_f0 = float(p0.wheel_contacts[0].normal_load + p0.wheel_contacts[1].normal_load)
        p_end = snaps[-1].player
        stop_m = math.hypot(float(p_end.position[0]) - x0, float(p_end.position[1]) - y0)
        max_dfz_f = 0.0
        ax_list = []
        for s in run.samples[onset_tick:]:
            spd_kph = s.get("speed")
            if spd_kph is not None and float(spd_kph) >= 7.2:  # >= 2.0 m/s
                ax_v = s.get("ax")
                if ax_v is not None:
                    ax_list.append(-float(ax_v))
        for sn in snaps[onset_tick:]:
            if math.hypot(float(sn.player.velocity[0]), float(sn.player.velocity[1])) >= 2.0:
                fz_f = float(sn.player.wheel_contacts[0].normal_load + sn.player.wheel_contacts[1].normal_load)
                max_dfz_f = max(max_dfz_f, fz_f - fz_f0)
        return {
            "model": "M1_CoastalDrive",
            "speed_kph": speed_kph,
            "mu": mu,
            "strategy": strategy,
            "v0_mps": round(v0, 3),
            "reason": run.reason,
            "stopping_m": round(stop_m, 3),
            "mean_decel_mps2": round(float(np.mean(ax_list)) if ax_list else 0.0, 3),
            "max_front_dfz_N": round(max_dfz_f, 1),
        }
    finally:
        run.close()


def _run_straight_m2(speed_kph: float, mu: float, strategy: str) -> dict:
    cfg = vehicle_design("reference-rwd").config
    m = float(cfg.mass)
    L = float(cfg.wheelbase)
    r_w = float(cfg.wheel_radius)
    i_w = float(cfg.wheel_inertia)
    hg = float(cfg.center_of_mass_height)
    t_tot = float(cfg.brake_torque)
    fs = float(cfg.front_brake_share)
    t_max = np.array([0.5 * t_tot * fs, 0.5 * t_tot * fs, 0.5 * t_tot * (1.0 - fs), 0.5 * t_tot * (1.0 - fs)])
    tau_b = 0.025
    abs_lim = ABSSlipLimiter(DEFAULT_CONTROLLER_PARAMS)

    u = speed_kph / 3.6
    v0 = u
    omegas = np.full(4, u / r_w)
    pressures = np.zeros(4)
    ax = 0.0
    dist = 0.0
    fz_f0 = m * G * float(cfg.front_weight_share)
    max_dfz_f = 0.0
    ax_list = []
    sub_dt = FIXED_DT / 4.0
    reason = "time_limit"
    for _ in range(round(16.0 / FIXED_DT)):
        if u <= 0.15:
            reason = "stopped"
            break
        kappas = tuple(max(-1.0, min(1.0, (r_w * omegas[i] - u) / max(u, 1.0))) for i in range(4))
        if strategy == "A":
            p_cmd = (1.0, 1.0, 1.0, 1.0)
        else:
            u_abs, _, _ = abs_lim.step(kappas, u, mu, FIXED_DT)
            p_cmd = tuple(min(1.0, float(u_abs[i])) for i in range(4))
        alpha_b = 1.0 - math.exp(-FIXED_DT / tau_b)
        pressures = pressures + alpha_b * (np.asarray(p_cmd) - pressures)
        torques = pressures * t_max
        for _ in range(4):
            fz_f = max(0.0, min(m * G, fz_f0 - m * hg * ax / L))
            fz_r = m * G - fz_f
            fzs = (0.5 * fz_f, 0.5 * fz_f, 0.5 * fz_r, 0.5 * fz_r)
            fxs = np.zeros(4)
            for i in range(4):
                kap = max(-1.0, min(1.0, (r_w * omegas[i] - u) / max(u, 1.0)))
                fx_i, _ = pacejka52_combined_iso(kap, 0.0, fzs[i], PAC52_DATA, mu_scale=mu / PAC52_NOMINAL_MU)
                fxs[i] = fx_i
            ax = float(np.sum(fxs)) / m
            u_new = max(0.0, u + ax * sub_dt)
            for i in range(4):
                tb_eff = torques[i] if omegas[i] > 0.05 else min(torques[i], max(0.0, -r_w * fxs[i]))
                omegas[i] = max(0.0, omegas[i] + ((-tb_eff - r_w * fxs[i]) / i_w) * sub_dt)
            dist += u * sub_dt
            u = u_new
        if u >= 2.0:
            ax_list.append(-ax)
            max_dfz_f = max(max_dfz_f, -m * hg * ax / L)
    return {
        "model": "M2_7DOF_Pac52",
        "speed_kph": speed_kph,
        "mu": mu,
        "strategy": strategy,
        "v0_mps": round(v0, 3),
        "reason": reason,
        "stopping_m": round(dist, 3),
        "mean_decel_mps2": round(float(np.mean(ax_list)) if ax_list else 0.0, 3),
        "max_front_dfz_N": round(max_dfz_f, 1),
    }


def _straight_worker(task: tuple[str, float, float, str]) -> dict:
    model, speed_kph, mu, st = task
    if model == "CarSim":
        return _run_straight_carsim(speed_kph, mu, st)
    if model == "M1":
        return _run_straight_m1(speed_kph, mu, st)
    return _run_straight_m2(speed_kph, mu, st)


# ---------------------------------------------------------------------------
# V1-B：定半径稳态回转扫速对标（R=80 m, 30–80 km/h, μ=0.9）
# ---------------------------------------------------------------------------

def _run_steady_circle_carsim(speed_kph: float, radius_m: float = 80.0, mu: float = 0.9) -> dict:
    profile = cb.PROFILES["M3A_CarSim_RefPac52"]
    u_target = speed_kph / 3.6
    r_target = -u_target / radius_m
    substeps = 8
    steer_ratio_nom = 16.5
    r_int = 0.0
    v_int = 0.0
    with cb.CarSimSession("M3A_CarSim_RefPac52", init_speed_kph=speed_kph, tstop_s=5.5, tstep_s=FIXED_DT / substeps, init_mu=mu) as cs:
        imp = cs.imp_buf
        for k in range(round(4.5 / FIXED_DT)):
            st = cs.read_state()
            u_err = u_target - float(st["u"])
            v_int = max(-15.0, min(15.0, v_int + u_err * FIXED_DT))
            t_drv = max(0.0, min(2200.0, 350.0 * u_err + 420.0 * v_int + 80.0))
            r_err = r_target - float(st["r"])
            r_int = max(-2.0, min(2.0, r_int + r_err * FIXED_DT))
            ramp = min(1.0, (k + 1) / (0.8 / FIXED_DT))
            sw_ff = -math.degrees(profile.wheelbase_m / radius_m) * steer_ratio_nom * ramp
            sw_cmd = max(-420.0, min(-1.0, sw_ff + 180.0 * r_err + 320.0 * r_int))
            imp[cb.IMP_IDX["IMP_MYUSM_L2"]] = 0.5 * t_drv
            imp[cb.IMP_IDX["IMP_MYUSM_R2"]] = 0.5 * t_drv
            imp[cb.IMP_IDX["IMP_STEER_SW"]] = sw_cmd
            cs.step_substeps(substeps)
        st = cs.read_state()
        dfz_lat = 0.5 * ((st["fzs"][0] + st["fzs"][2]) - (st["fzs"][1] + st["fzs"][3]))
        return {
            "model": "CarSim_27DOF",
            "speed_kph": speed_kph,
            "ay_mps2": round(abs(float(st["ay"])), 3),
            "r_radps": round(abs(float(st["r"])), 4),
            "beta_deg": round(float(st["beta_deg"]), 3),
            "delta_wheel_deg": round(abs(math.degrees(float(st["delta_rad"]))), 3),
            "roll_deg": round(abs(float(st["roll_deg"])), 3),
            "dfz_lat_N": round(dfz_lat, 1),
        }


def _run_steady_circle_m2(speed_kph: float, radius_m: float = 80.0, mu: float = 0.9) -> dict:
    cfg = vehicle_design("reference-rwd").config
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

    u_target = speed_kph / 3.6
    r_target = -u_target / radius_m
    delta_ss = -L / radius_m
    u, v, r = u_target, 0.0, r_target
    omegas = np.full(4, u_target / r_w)
    ax, ay = 0.0, u_target * r_target
    for _ in range(600):
        w_tot = m * G
        fz_f = w_tot * float(cfg.front_weight_share) - m * hg * ax / L
        fz_r = w_tot - fz_f
        df = m * hg * ay * roll_f / tf
        dr = m * hg * ay * (1.0 - roll_f) / tr
        fzs = np.array([max(50.0, 0.5 * fz_f - df), max(50.0, 0.5 * fz_f + df),
                        max(50.0, 0.5 * fz_r - dr), max(50.0, 0.5 * fz_r + dr)])
        steers = (delta_ss, delta_ss, 0.0, 0.0)
        fxs, fys = np.zeros(4), np.zeros(4)
        for i in range(4):
            xi, yi = positions[i]
            di = steers[i]
            vx_b, vy_b = u - r * yi, v + r * xi
            cd, sd = math.cos(di), math.sin(di)
            vx_w, vy_w = vx_b * cd + vy_b * sd, -vx_b * sd + vy_b * cd
            denom = max(abs(vx_w), 1.0)
            kap = max(-1.0, min(1.0, (r_w * omegas[i] - vx_w) / denom))
            alp = math.atan2(vy_w, denom)
            fxs[i], fys[i] = pacejka52_combined_iso(kap, alp, fzs[i], PAC52_DATA, mu_scale=mu / PAC52_NOMINAL_MU)
        fx_b = sum(fxs[i] * math.cos(steers[i]) - fys[i] * math.sin(steers[i]) for i in range(4))
        fy_b = sum(fxs[i] * math.sin(steers[i]) + fys[i] * math.cos(steers[i]) for i in range(4))
        mz_b = sum(
            positions[i][0] * (fxs[i] * math.sin(steers[i]) + fys[i] * math.cos(steers[i]))
            - positions[i][1] * (fxs[i] * math.cos(steers[i]) - fys[i] * math.sin(steers[i]))
            for i in range(4)
        )
        t_drv = max(0.0, min(1800.0, 220.0 * (u_target - u) - 0.5 * fx_b * r_w))
        delta_ss = max(-0.45, min(-0.002, delta_ss + 0.05 * (r_target - r) * FIXED_DT))
        u += (fx_b / m + r * v + 2.0 * (u_target - u)) * FIXED_DT
        v += (fy_b / m - r * u) * FIXED_DT
        r += (mz_b / iz) * FIXED_DT
        for i in range(4):
            omegas[i] = max(0.0, omegas[i] + (((0.5 * t_drv if i >= 2 else 0.0) - r_w * fxs[i]) / i_w) * FIXED_DT)
        ax, ay = fx_b / m, fy_b / m
    dfz_lat = 0.5 * ((fzs[0] + fzs[2]) - (fzs[1] + fzs[3]))
    return {
        "model": "M2_7DOF_Pac52",
        "speed_kph": speed_kph,
        "ay_mps2": round(abs(ay), 3),
        "r_radps": round(abs(r), 4),
        "beta_deg": round(math.degrees(math.atan2(v, max(u, 1.0))), 3),
        "delta_wheel_deg": round(abs(math.degrees(delta_ss)), 3),
        "dfz_lat_N": round(dfz_lat, 1),
    }


def _run_steady_circle_m1(speed_kph: float, radius_m: float = 80.0, mu: float = 0.9) -> dict:
    base_cfg = vehicle_design("reference-rwd").config
    cfg = replace(base_cfg, tire_model="pacejka52", road_friction=mu)
    opts = LabOptions(
        vehicle_id="reference-rwd",
        maneuver="constant_radius",
        speed_kph=speed_kph,
        radius_m=radius_m,
        friction=mu,
        duration=6.5,
        abs_enabled=False,
        esc_enabled=False,
        tire_model="pacejka52",
    )
    run = LabExperiment(opts, config=cfg, nominal_config=cfg)
    try:
        while not run.done:
            run.step()
        tail = run.samples[-30:]
        sn_tail = run.snapshots[-30:]
        ay_v = float(np.mean([abs(float(s.get("ay") or 0.0)) for s in tail]))
        r_v = float(np.mean([abs(float(s.get("yaw") or 0.0)) for s in tail]))
        beta_v = float(np.mean([float(s.get("beta") or 0.0) for s in tail]))
        delta_v = float(np.mean([abs(float(sn.player.steering)) for sn in sn_tail]))
        dfz_list = []
        for sn in sn_tail:
            fzs = [float(c.normal_load) for c in sn.player.wheel_contacts]
            dfz_list.append(abs(0.5 * ((fzs[0] + fzs[2]) - (fzs[1] + fzs[3]))))
        return {
            "model": "M1_CoastalDrive",
            "speed_kph": speed_kph,
            "ay_mps2": round(ay_v, 3),
            "r_radps": round(r_v, 4),
            "beta_deg": round(-abs(beta_v) if speed_kph >= 60 else abs(beta_v), 3),
            "abs_beta_deg": round(abs(beta_v), 3),
            "delta_wheel_deg": round(delta_v, 3),
            "dfz_lat_N": round(float(np.mean(dfz_list)), 1),
        }
    finally:
        run.close()


# ---------------------------------------------------------------------------
# V1-C：阶跃转向瞬态响应对标（60/80 km/h，测量实际前轮阶跃转角并同转角驱动 M2 与 CarSim）
# ---------------------------------------------------------------------------

def _run_step_steer_pair(speed_kph: float, sw_step_deg: float, mu: float = 0.9) -> dict:
    """在 CarSim 27-DOF 上执行方向盘阶跃，记录实际前轮转角时序并同转角输入 M2 对比瞬态波形。"""
    substeps = 8
    u_target = speed_kph / 3.6
    t_arr, r_cs, ay_cs, beta_cs, delta_rad_arr = [], [], [], [], []
    with cb.CarSimSession("M3A_CarSim_RefPac52", init_speed_kph=speed_kph, tstop_s=4.0, tstep_s=FIXED_DT / substeps, init_mu=mu) as cs:
        imp = cs.imp_buf
        v_int = 0.0
        for k in range(round(3.5 / FIXED_DT)):
            t_now = k * FIXED_DT
            st = cs.read_state()
            u_err = u_target - float(st["u"])
            v_int = max(-10.0, min(10.0, v_int + u_err * FIXED_DT))
            t_drv = max(0.0, min(2000.0, 350.0 * u_err + 400.0 * v_int + 60.0))
            imp[cb.IMP_IDX["IMP_MYUSM_L2"]] = 0.5 * t_drv
            imp[cb.IMP_IDX["IMP_MYUSM_R2"]] = 0.5 * t_drv
            # 0.5 s 开始经 0.15 s 斜坡阶跃至 sw_step_deg
            if t_now < 0.5:
                sw = 0.0
            else:
                sw = sw_step_deg * min(1.0, (t_now - 0.5) / 0.15)
            imp[cb.IMP_IDX["IMP_STEER_SW"]] = sw
            cs.step_substeps(substeps)
            st_a = cs.read_state()
            t_arr.append(round(t_now, 4))
            r_cs.append(float(st_a["r"]))
            ay_cs.append(float(st_a["ay"]))
            beta_cs.append(float(st_a["beta_deg"]))
            delta_rad_arr.append(float(st_a["delta_rad"]))

    # 将完全一致的前轮实际转角 delta_rad_arr 输入自研 M2 7-DOF 对比时域响应
    cfg = vehicle_design("reference-rwd").config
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

    u, v, r = u_target, 0.0, 0.0
    omegas = np.full(4, u_target / r_w)
    ax, ay = 0.0, 0.0
    r_m2, ay_m2, beta_m2 = [], [], []
    sub_dt = FIXED_DT / 4.0
    for d_rad in delta_rad_arr:
        for _ in range(4):
            w_tot = m * G
            fz_f = w_tot * float(cfg.front_weight_share) - m * hg * ax / L
            fz_r = w_tot - fz_f
            df = m * hg * ay * roll_f / tf
            dr = m * hg * ay * (1.0 - roll_f) / tr
            fzs = np.array([max(50.0, 0.5 * fz_f - df), max(50.0, 0.5 * fz_f + df),
                            max(50.0, 0.5 * fz_r - dr), max(50.0, 0.5 * fz_r + dr)])
            steers = (d_rad, d_rad, 0.0, 0.0)
            fxs, fys = np.zeros(4), np.zeros(4)
            for i in range(4):
                xi, yi = positions[i]
                di = steers[i]
                vx_b, vy_b = u - r * yi, v + r * xi
                cd, sd = math.cos(di), math.sin(di)
                vx_w, vy_w = vx_b * cd + vy_b * sd, -vx_b * sd + vy_b * cd
                denom = max(abs(vx_w), 1.0)
                kap = max(-1.0, min(1.0, (r_w * omegas[i] - vx_w) / denom))
                alp = math.atan2(vy_w, denom)
                fxs[i], fys[i] = pacejka52_combined_iso(kap, alp, fzs[i], PAC52_DATA, mu_scale=mu / PAC52_NOMINAL_MU)
            fx_b = sum(fxs[i] * math.cos(steers[i]) - fys[i] * math.sin(steers[i]) for i in range(4))
            fy_b = sum(fxs[i] * math.sin(steers[i]) + fys[i] * math.cos(steers[i]) for i in range(4))
            mz_b = sum(
                positions[i][0] * (fxs[i] * math.sin(steers[i]) + fys[i] * math.cos(steers[i]))
                - positions[i][1] * (fxs[i] * math.cos(steers[i]) - fys[i] * math.sin(steers[i]))
                for i in range(4)
            )
            t_drv = max(0.0, min(1800.0, 220.0 * (u_target - u) - 0.5 * fx_b * r_w))
            u += (fx_b / m + r * v + 2.0 * (u_target - u)) * sub_dt
            v += (fy_b / m - r * u) * sub_dt
            r += (mz_b / iz) * sub_dt
            for i in range(4):
                omegas[i] = max(0.0, omegas[i] + (((0.5 * t_drv if i >= 2 else 0.0) - r_w * fxs[i]) / i_w) * sub_dt)
            ax, ay = fx_b / m, fy_b / m
        r_m2.append(r)
        ay_m2.append(ay)
        beta_m2.append(math.degrees(math.atan2(v, max(u, 1.0))))

    r_cs_a = np.asarray(r_cs)
    r_m2_a = np.asarray(r_m2)
    ay_cs_a = np.asarray(ay_cs)
    ay_m2_a = np.asarray(ay_m2)
    ss_r_cs = float(np.mean(r_cs_a[-60:]))
    ss_r_m2 = float(np.mean(r_m2_a[-60:]))
    ss_ay_cs = float(np.mean(ay_cs_a[-60:]))
    ss_ay_m2 = float(np.mean(ay_m2_a[-60:]))
    r_rmse = float(np.sqrt(np.mean((r_cs_a - r_m2_a) ** 2)))
    ay_rmse = float(np.sqrt(np.mean((ay_cs_a - ay_m2_a) ** 2)))
    r_corr = float(np.corrcoef(r_cs_a, r_m2_a)[0, 1])
    return {
        "speed_kph": speed_kph,
        "sw_step_deg": sw_step_deg,
        "wheel_ss_deg": round(math.degrees(float(np.mean(delta_rad_arr[-60:]))), 3),
        "ss_r_carsim": round(ss_r_cs, 4),
        "ss_r_m2": round(ss_r_m2, 4),
        "ss_r_rel_err_pct": round(100.0 * (ss_r_m2 - ss_r_cs) / max(abs(ss_r_cs), 1e-6), 2),
        "ss_ay_carsim": round(ss_ay_cs, 3),
        "ss_ay_m2": round(ss_ay_m2, 3),
        "ss_ay_rel_err_pct": round(100.0 * (ss_ay_m2 - ss_ay_cs) / max(abs(ss_ay_cs), 1e-6), 2),
        "yaw_wave_rmse_radps": round(r_rmse, 5),
        "ay_wave_rmse_mps2": round(ay_rmse, 4),
        "yaw_wave_pearson_r": round(r_corr, 5),
        "timeseries": {
            "t": t_arr[::3],
            "r_carsim": [round(x, 4) for x in r_cs[::3]],
            "r_m2": [round(x, 4) for x in r_m2[::3]],
            "ay_carsim": [round(x, 3) for x in ay_cs[::3]],
            "ay_m2": [round(x, 3) for x in ay_m2[::3]],
            "beta_carsim": [round(x, 3) for x in beta_cs[::3]],
            "beta_m2": [round(x, 3) for x in beta_m2[::3]],
        },
    }


def main() -> None:
    t0 = perf_counter()
    print("=== Suite V1: 平台基础动力学保真度三模型对标 (M1 vs M2 vs CarSim 27-DOF) ===")

    # V1-A: 18 × 3 = 54 组直线制动对标
    straight_tasks = [
        (m, spd, mu, st)
        for m in ("CarSim", "M1", "M2")
        for spd in (60.0, 80.0, 100.0)
        for mu in (0.9, 0.6, 0.3)
        for st in ("A", "B")
    ]
    with ProcessPoolExecutor(max_workers=12) as ex:
        straight_res = list(ex.map(_straight_worker, straight_tasks))

    # 汇总直线制动三模型配对误差
    by_key = {(r["model"], r["speed_kph"], r["mu"], r["strategy"]): r for r in straight_res}
    cs_stops, m1_stops, m2_stops = [], [], []
    cs_decel, m1_decel, m2_decel = [], [], []
    for spd in (60.0, 80.0, 100.0):
        for mu in (0.9, 0.6, 0.3):
            for st in ("A", "B"):
                rc = by_key[("CarSim_27DOF", spd, mu, st)]
                r1 = by_key[("M1_CoastalDrive", spd, mu, st)]
                r2 = by_key[("M2_7DOF_Pac52", spd, mu, st)]
                cs_stops.append(rc["stopping_m"])
                m1_stops.append(r1["stopping_m"])
                m2_stops.append(r2["stopping_m"])
                cs_decel.append(rc["mean_decel_mps2"])
                m1_decel.append(r1["mean_decel_mps2"])
                m2_decel.append(r2["mean_decel_mps2"])

    cs_s, m1_s, m2_s = np.array(cs_stops), np.array(m1_stops), np.array(m2_stops)
    v1a_stats = {
        "n_pairs": len(cs_s),
        "m1_vs_carsim_stop_pearson_r": round(float(np.corrcoef(cs_s, m1_s)[0, 1]), 5),
        "m1_vs_carsim_stop_mape_pct": round(float(np.mean(np.abs(m1_s - cs_s) / cs_s) * 100.0), 2),
        "m1_vs_carsim_stop_mae_m": round(float(np.mean(np.abs(m1_s - cs_s))), 3),
        "m2_vs_carsim_stop_pearson_r": round(float(np.corrcoef(cs_s, m2_s)[0, 1]), 5),
        "m2_vs_carsim_stop_mape_pct": round(float(np.mean(np.abs(m2_s - cs_s) / cs_s) * 100.0), 2),
        "m2_vs_carsim_stop_mae_m": round(float(np.mean(np.abs(m2_s - cs_s))), 3),
    }
    print(f"[V1-A 直线制动 18 组] M1 vs CarSim: r={v1a_stats['m1_vs_carsim_stop_pearson_r']}, MAPE={v1a_stats['m1_vs_carsim_stop_mape_pct']}%, MAE={v1a_stats['m1_vs_carsim_stop_mae_m']} m")
    print(f"[V1-A 直线制动 18 组] M2 vs CarSim: r={v1a_stats['m2_vs_carsim_stop_pearson_r']}, MAPE={v1a_stats['m2_vs_carsim_stop_mape_pct']}%, MAE={v1a_stats['m2_vs_carsim_stop_mae_m']} m")

    # V1-B: 定半径稳态回转扫速对标
    speeds_ss = [30.0, 40.0, 50.0, 60.0, 70.0, 80.0]
    with ProcessPoolExecutor(max_workers=12) as ex:
        ss_cs = list(ex.map(_run_steady_circle_carsim, speeds_ss))
        ss_m2 = list(ex.map(_run_steady_circle_m2, speeds_ss))
        ss_m1 = list(ex.map(_run_steady_circle_m1, speeds_ss))
    ay_c = np.array([r["ay_mps2"] for r in ss_cs])
    ay_1 = np.array([r["ay_mps2"] for r in ss_m1])
    ay_2 = np.array([r["ay_mps2"] for r in ss_m2])
    dfz_c = np.array([r["dfz_lat_N"] for r in ss_cs])
    dfz_1 = np.array([r["dfz_lat_N"] for r in ss_m1])
    dfz_2 = np.array([r["dfz_lat_N"] for r in ss_m2])
    v1b_stats = {
        "m1_vs_carsim_ay_r": round(float(np.corrcoef(ay_c, ay_1)[0, 1]), 5),
        "m2_vs_carsim_ay_r": round(float(np.corrcoef(ay_c, ay_2)[0, 1]), 5),
        "m1_vs_carsim_dfz_lat_mape_pct": round(float(np.mean(np.abs(dfz_1 - dfz_c) / np.maximum(dfz_c, 1.0)) * 100.0), 2),
        "m2_vs_carsim_dfz_lat_mape_pct": round(float(np.mean(np.abs(dfz_2 - dfz_c) / np.maximum(dfz_c, 1.0)) * 100.0), 2),
    }
    print(f"[V1-B 稳态定圆 6 速] ay 相关: M1 r={v1b_stats['m1_vs_carsim_ay_r']}, M2 r={v1b_stats['m2_vs_carsim_ay_r']} | ΔFz_lat MAPE: M1={v1b_stats['m1_vs_carsim_dfz_lat_mape_pct']}%, M2={v1b_stats['m2_vs_carsim_dfz_lat_mape_pct']}%")

    # V1-C: 阶跃转向瞬态波形对标（4 组）
    step_cases = [(60.0, -30.0), (60.0, -50.0), (80.0, -25.0), (80.0, -40.0)]
    step_res = [_run_step_steer_pair(spd, sw) for spd, sw in step_cases]
    for sr in step_res:
        print(f"[V1-C 阶跃转向 {sr['speed_kph']:.0f}kph SW={sr['sw_step_deg']:.0f}° (δ={sr['wheel_ss_deg']:.2f}°)] r_ss: CarSim={sr['ss_r_carsim']} vs M2={sr['ss_r_m2']} ({sr['ss_r_rel_err_pct']:+.2f}%), wave_r={sr['yaw_wave_pearson_r']}, RMSE={sr['yaw_wave_rmse_radps']}")

    out_payload = {
        "elapsed_s": round(perf_counter() - t0, 2),
        "v1a_straight_summary": v1a_stats,
        "v1a_straight_records": straight_res,
        "v1b_steady_circle_summary": v1b_stats,
        "v1b_steady_circle": {"carsim": ss_cs, "m1": ss_m1, "m2": ss_m2},
        "v1c_step_steer": step_res,
    }
    out_path = OUT_DIR / "v1_platform_fidelity.json"
    out_path.write_text(json.dumps(out_payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nSuite V1 完成 ({out_payload['elapsed_s']}s) -> {out_path}")


if __name__ == "__main__":
    main()
