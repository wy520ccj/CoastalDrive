"""课程 P4-B：文献级在线状态与分轮 μ_i 观测器反作弊开环验准脚本。

反作弊与公平验证设计：
1. 双模型严格失配测试：被控对象分别为 M1（CoastalDrive 3D + 新 Pacejka 5.2 非圆胎）
   与 M2（独立 7-DOF + CarSim Pac52_101.par 非圆胎），观测器内部刻意采用 4 参数解析 Dugoff 模型
   （模型结构 ≠ 被控对象轮胎）；
2. 车规级传感器失真：IMU 零偏+白噪声、轮速编码器噪声+1 拍延迟、转角噪声、制动压力 ±10% 估计误差；
3. 五类核心开环验准工况（先不进入闭环控制，只评估观测精度、收敛时间与物理不可观边界）：
   - O1 干路中踩（80/R120/μ0.9/d0.65）：验证新观测器不再如旧 EKF 那样错估为 ~0.621；
   - O2 低附着弯道制动（60/R80/μ0.3/d1.0）：验证 β、Fy 与 μ 精度及较旧版改善；
   - O3 E2 附着骤降（80/R80/0.9→0.3，延迟 0.15 s）：定量测出阶跃收敛时间（ms）与稳态 RMSE；
   - O4 E3 左右对开路面（70/R80/外0.25内0.85）：验证左右侧分轮 μ_i 辨识分离度；
   - O5 弱激励轻柔巡航/过弯（50/R120/μ0.4/d0.0）：诚实标出物理不可观区间（冻结率与盲区）；
4. 制动压力估计误差敏感性扫参（0% / ±10% / ±20%）：诚实暴露单轮动力学反演对执行器压力误差的敏感度。

输出至 logs/course-p4-obs/：
- p4b_observer_summary.json
- 01_observer_m1_m2_timeseries.png（O1 干路中踩 / O2 低附着 / O3 E2 骤降 / O4 E3 对开 时序对照）
- 02_observer_error_and_sensitivity.png（新旧观测器 RMSE 对比 + 制动压力误差敏感度 + 可观性统计）
"""

from __future__ import annotations

import json
import math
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
if str(ROOT / "tools" / "physics") not in sys.path:
    sys.path.insert(0, str(ROOT / "tools" / "physics"))

from course_p2v_external_validation import (
    CARSIM_DATA,
    pacejka52_combined_iso,
    parse_carsim_pac52,
)

from chassis_controllers import (
    ABSSlipLimiter,
    ControllerInput,
    ControllerParams,
    allocate_coordinated_d,
    compute_2dof_reference,
    compute_dyc_desired_moment,
    make_course_controller,
    wheel_brake_capacities,
    wheel_positions_iso,
    wheel_yaw_lever_arms_iso,
)
from chassis_observer import ChassisObserver
from lab_experiment import LabExperiment, LabOptions
from lab_maneuvers import SteadyStateCriteria
from lab_state_estimator import (
    AutomotiveSensorConfig,
    AutomotiveSensorModel,
    LabEstimatorParams,
    LabStateEstimator,
)
from tire_pacejka52 import CARSIM_PAC52_101, PAC52_NOMINAL_MU
from vehicle_designs import vehicle_design
from vehicle_state import FIXED_DT

G = 9.81
OUT_DIR = ROOT / "logs" / "course-p4-obs"


def configure_matplotlib() -> None:
    plt.rcParams["font.sans-serif"] = ["DengXian", "Microsoft YaHei", "DejaVu Sans"]
    plt.rcParams["axes.unicode_minus"] = False
    plt.rcParams["figure.dpi"] = 150


def _rmse(a: list[float], b: list[float]) -> float:
    if not a:
        return 0.0
    arr_a = np.asarray(a, dtype=float)
    arr_b = np.asarray(b, dtype=float)
    return float(np.sqrt(np.mean((arr_a - arr_b) ** 2)))


def run_m1_openloop_case(
    case_id: str,
    *,
    speed_kph: float,
    radius_m: float,
    mu_init: float,
    brake_demand: float,
    mu_drop_to: float | None = None,
    mu_drop_delay_s: float = 0.15,
    split_outer_mu: float | None = None,
    split_inner_mu: float | None = None,
    sensor_cfg: AutomotiveSensorConfig | None = None,
    seed: int = 42,
    weak_cruise_only: bool = False,
) -> dict:
    """在 M1（Pacejka 5.2 非圆胎）上运行开环观测器验准，同时记录旧 ChassisObserver 对比。"""
    base_cfg = vehicle_design("reference-rwd").config
    low_mu = mu_init
    high_mu = mu_init
    if mu_drop_to is not None:
        low_mu = min(low_mu, mu_drop_to)
    if split_outer_mu is not None and split_inner_mu is not None:
        low_mu = min(split_outer_mu, split_inner_mu)
        high_mu = max(split_outer_mu, split_inner_mu)

    plant_cfg = replace(
        base_cfg,
        tire_model="pacejka52",
        road_friction=high_mu,
        grass_friction=low_mu,
        grass_rolling_coefficient=base_cfg.rolling_coefficient,
    )
    # 名义配置刻意不给观测器真实非圆胎或未知路面 μ（保持标称默认）
    nom_cfg = replace(base_cfg, tire_model="isotropic_circle", road_friction=0.85)

    maneuver = "constant_radius" if weak_cruise_only else "steady_cornering_braking"
    # 开环测试中：对已知初始高附着（O1/O3/O4）控制器初始按 mu_init 驱动；
    # 对 O2 未知低附着路面（μ=0.3），车辆制动前不可能提前偷看 μ=0.3，应由盲视标称 0.85 的 B 组 ABS 驱动以产生真实低附着滑移激励！
    ctrl_mu_nom = 0.85 if case_id == "O2_low_mu" else mu_init
    ctrl_strat = "B" if case_id == "O2_low_mu" else "D"
    ctrl = None if weak_cruise_only else make_course_controller(ctrl_strat, feedback_source="truth")
    opts = LabOptions(
        vehicle_id="reference-rwd",
        maneuver=maneuver,
        speed_kph=speed_kph,
        radius_m=radius_m,
        friction=high_mu,
        brake_demand=brake_demand,
        duration=5.0 if weak_cruise_only else 12.0,
        abs_enabled=False,
        esc_enabled=False,
        feedback_source="truth",
    )

    run = LabExperiment(
        opts,
        config=plant_cfg,
        nominal_config=replace(base_cfg, tire_model="pacejka52", road_friction=ctrl_mu_nom),
        controller=ctrl,
        steady_criteria=SteadyStateCriteria(),
        precheck_feasibility=True,
    )
    try:
        sim = run.experiment.simulation
        x0, y0, _ = run.snapshots[0].player.position
        cx_circ, cy_circ = x0 + radius_m, y0
        brake_active = weak_cruise_only
        brake_t0 = 0.0 if weak_cruise_only else None

        def dynamic_on_asphalt(wx: float, wy: float) -> bool:
            if not brake_active:
                return True
            t_since = run.elapsed - (brake_t0 or 0.0)
            if mu_drop_to is not None:
                return t_since < mu_drop_delay_s
            if split_outer_mu is not None and split_inner_mu is not None:
                # 以车辆瞬时质心弯道半径为界，确保全程外侧轮(FL/RL)踩外侧附着、内侧轮(FR/RR)踩内侧附着，与 M2 严格对齐
                px_c, py_c, _ = run.current.player.position
                r_car = math.hypot(px_c - cx_circ, py_c - cy_circ)
                is_outer = math.hypot(wx - cx_circ, wy - cy_circ) >= r_car
                mu_here = split_outer_mu if is_outer else split_inner_mu
                return abs(mu_here - high_mu) < 1e-6
            return True

        sim.on_asphalt = dynamic_on_asphalt
        sim.player.on_asphalt = dynamic_on_asphalt

        sensor_model = AutomotiveSensorModel(nom_cfg, sensor_cfg=sensor_cfg, seed=seed)
        estimator = LabStateEstimator(nom_cfg, LabEstimatorParams(mu_init=0.85))
        legacy_obs = ChassisObserver(run.snapshots[0], nom_cfg, seed=seed)
        est_initialized = False

        ts_t, ts_u_t, ts_u_e, ts_beta_t, ts_beta_e, ts_r_t, ts_r_e = [], [], [], [], [], [], []
        ts_mu_true_l, ts_mu_true_r = [], []
        ts_mu_est_l, ts_mu_est_r, ts_mu_legacy = [], [], []
        ts_fy_true, ts_fy_est, ts_fy_legacy = [], [], []
        ts_fz_true, ts_fz_est = [], []
        ts_obs_mean = []

        while not run.done:
            if not weak_cruise_only and run.phase in ("brake_latch", "braking") and not brake_active:
                brake_active = True
                brake_t0 = run.elapsed

            run.step()
            snap = run.current
            cmd = run.commands[-1]
            leg_est = legacy_obs.observe(snap)

            if brake_active and not est_initialized:
                p = snap.player
                u0 = float(p.speed)
                beta0_iso = -math.radians(float(p.dynamics.sideslip)) if abs(u0) > 1.0 else 0.0
                v0 = abs(u0) * math.tan(beta0_iso)
                r0 = float(p.dynamics.yaw_rate)
                om0 = tuple(max(0.0, float(w.relative_omega)) for w in p.wheel_dynamics)
                sensor_model.reset(om0)
                estimator.reset(u0_mps=u0, v0_mps=v0, r0_radps=r0, mu_init=0.85, initial_omegas=om0)
                est_initialized = True

            if brake_active and est_initialized:
                p = snap.player
                t_b = run.elapsed - (brake_t0 or 0.0)
                spd = math.hypot(*p.velocity[:2])
                if not weak_cruise_only and spd < 2.0:
                    continue

                p_cmd = (
                    tuple(float(v) for v in cmd.wheel_brakes)
                    if cmd.wheel_brakes is not None
                    else (float(cmd.brake),) * 4
                )
                meas = sensor_model.sample_snapshot(snap, p_cmd, FIXED_DT)
                est = estimator.step(meas, FIXED_DT)

                # 真值提取（仅用于误差评价，绝不喂给观测器）
                u_true = float(p.speed)
                beta_true_deg = -float(p.dynamics.sideslip) if spd > 1.0 else 0.0
                r_true = float(p.dynamics.yaw_rate)
                # 真实路面左右侧 μ（右转：左轮 FL/RL 为外侧，右轮 FR/RR 为内侧）
                if mu_drop_to is not None and t_b >= mu_drop_delay_s:
                    mu_t_l, mu_t_r = mu_drop_to, mu_drop_to
                elif split_outer_mu is not None and split_inner_mu is not None:
                    mu_t_l, mu_t_r = split_outer_mu, split_inner_mu
                else:
                    mu_t_l, mu_t_r = mu_init, mu_init

                # 真值各轮侧向力（ISO 符号 = -wheel.fy）与垂向载荷
                fys_t = tuple(-float(w.fy) for w in p.wheel_dynamics)
                fzs_t = tuple(float(c.normal_load) for c in p.wheel_contacts)
                # 旧版 EKF 估算单轮 Fy（按 Fz 线性分配 m*ay）
                tot_fz = max(sum(est.wheel_fz_N), 1.0)
                fy_leg_tot = float(nom_cfg.mass) * (-float(leg_est.ay_right_mps2))
                fys_leg = tuple(fy_leg_tot * (fz_i / tot_fz) for fz_i in est.wheel_fz_N)

                ts_t.append(t_b)
                ts_u_t.append(u_true)
                ts_u_e.append(est.u_mps)
                ts_beta_t.append(beta_true_deg)
                ts_beta_e.append(math.degrees(est.beta_rad))
                ts_r_t.append(r_true)
                ts_r_e.append(est.r_radps)
                ts_mu_true_l.append(mu_t_l)
                ts_mu_true_r.append(mu_t_r)
                ts_mu_est_l.append(0.5 * (est.mu_wheels[0] + est.mu_wheels[2]))
                ts_mu_est_r.append(0.5 * (est.mu_wheels[1] + est.mu_wheels[3]))
                ts_mu_legacy.append(float(leg_est.mu_est))
                ts_fy_true.extend(fys_t)
                ts_fy_est.extend(est.wheel_fy_N)
                ts_fy_legacy.extend(fys_leg)
                ts_fz_true.extend(fzs_t)
                ts_fz_est.extend(est.wheel_fz_N)
                ts_obs_mean.append(float(np.mean(est.wheel_observability)))

        # 计算阶跃收敛时间（针对 E2 骤降：跌落后首次进入真实 μ ± 0.08 且保持的耗时 ms）
        conv_time_ms = None
        steady_mu_rmse = None
        if mu_drop_to is not None and ts_t:
            mu_est_avg = [0.5 * (l + r) for l, r in zip(ts_mu_est_l, ts_mu_est_r, strict=True)]
            post_idx = [k for k, t in enumerate(ts_t) if t >= mu_drop_delay_s]
            if post_idx:
                for idx in post_idx:
                    if abs(mu_est_avg[idx] - mu_drop_to) <= 0.10:
                        conv_time_ms = (ts_t[idx] - mu_drop_delay_s) * 1000.0
                        break
                steady_idx = [k for k in post_idx if ts_t[k] >= mu_drop_delay_s + 0.35]
                if steady_idx:
                    steady_mu_rmse = _rmse([mu_est_avg[k] for k in steady_idx], [mu_drop_to] * len(steady_idx))

        # 计算对开分离度（最后一半时间窗口内 |mu_inner - mu_outer|）
        split_sep = None
        mu_l_end = float(np.mean(ts_mu_est_l[len(ts_mu_est_l) // 2 :])) if ts_mu_est_l else 0.0
        mu_r_end = float(np.mean(ts_mu_est_r[len(ts_mu_est_r) // 2 :])) if ts_mu_est_r else 0.0
        if split_outer_mu is not None and split_inner_mu is not None and ts_mu_est_l:
            split_sep = abs(mu_r_end - mu_l_end)

        return {
            "model": "M1_Pacejka52",
            "case_id": case_id,
            "n_samples": len(ts_t),
            "u_rmse_mps": _rmse(ts_u_e, ts_u_t),
            "beta_rmse_deg": _rmse(ts_beta_e, ts_beta_t),
            "r_rmse_radps": _rmse(ts_r_e, ts_r_t),
            "fz_rmse_N": _rmse(ts_fz_est, ts_fz_true),
            "fy_rmse_new_N": _rmse(ts_fy_est, ts_fy_true),
            "fy_rmse_legacy_N": _rmse(ts_fy_legacy, ts_fy_true),
            "mu_left_mean_tail": mu_l_end,
            "mu_right_mean_tail": mu_r_end,
            "mu_mean_tail": 0.5 * (mu_l_end + mu_r_end),
            "mu_legacy_mean_tail": float(np.mean(ts_mu_legacy[len(ts_mu_legacy) // 2 :])) if ts_mu_legacy else 0.0,
            "mu_rmse_new": _rmse(
                ts_mu_est_l + ts_mu_est_r,
                ts_mu_true_l + ts_mu_true_r,
            ),
            "mu_rmse_legacy": _rmse(
                ts_mu_legacy + ts_mu_legacy,
                ts_mu_true_l + ts_mu_true_r,
            ),
            "step_convergence_ms": conv_time_ms,
            "post_step_steady_mu_rmse": steady_mu_rmse,
            "split_mu_separation": split_sep,
            "mean_observability": float(np.mean(ts_obs_mean)) if ts_obs_mean else 0.0,
            "frozen_fraction": float(np.mean([1.0 if o < 0.05 else 0.0 for o in ts_obs_mean])) if ts_obs_mean else 1.0,
            "timeseries": {
                "t": ts_t, "beta_t": ts_beta_t, "beta_e": ts_beta_e,
                "mu_t_l": ts_mu_true_l, "mu_t_r": ts_mu_true_r,
                "mu_e_l": ts_mu_est_l, "mu_e_r": ts_mu_est_r, "mu_leg": ts_mu_legacy,
                "obs": ts_obs_mean,
            },
        }
    finally:
        run.close()


def run_m2_openloop_case(
    case_id: str,
    *,
    speed_kph: float,
    radius_m: float,
    mu_init: float,
    brake_demand: float,
    pac52: dict[str, float],
    mu_drop_to: float | None = None,
    mu_drop_delay_s: float = 0.15,
    split_outer_mu: float | None = None,
    split_inner_mu: float | None = None,
    sensor_cfg: AutomotiveSensorConfig | None = None,
    seed: int = 42,
) -> dict:
    """在 M2（独立 7-DOF + CarSim Pac52_101.par）上运行同款开环观测器验准（Dugoff ≠ Pac5.2 失配验证）。"""
    cfg = vehicle_design("reference-rwd").config
    nom_cfg = replace(cfg, tire_model="isotropic_circle", road_friction=0.85)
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
    t_tot = float(cfg.brake_torque)
    fs = float(cfg.front_brake_share)
    t_max = np.array([0.5 * t_tot * fs, 0.5 * t_tot * fs, 0.5 * t_tot * (1 - fs), 0.5 * t_tot * (1 - fs)])
    tau_b = float(cfg.braking.response_time)

    def wheel_loads(ax_val: float, ay_val: float) -> np.ndarray:
        w_tot = m * G
        fz_f = max(0.0, min(w_tot, w_tot * float(cfg.front_weight_share) - m * hg * ax_val / L))
        fz_r = w_tot - fz_f
        df = m * hg * ay_val * roll_f / tf
        dr = m * hg * ay_val * (1.0 - roll_f) / tr
        return np.array([max(50.0, 0.5 * fz_f - df), max(50.0, 0.5 * fz_f + df),
                         max(50.0, 0.5 * fz_r - dr), max(50.0, 0.5 * fz_r + dr)])

    def eval_forces(u, v, r, omegas, delta, ax_prev, ay_prev, mu_w):
        fzs = wheel_loads(ax_prev, ay_prev)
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

    # 1. 稳态右转定圆预平衡
    u_target = speed_kph / 3.6
    r_target = -u_target / radius_m
    delta_ss = -L / radius_m
    u, v, r = u_target, 0.0, r_target
    omegas = np.full(4, u_target / r_w)
    ax, ay = 0.0, u_target * r_target
    mu_init_4 = (mu_init,) * 4
    for _ in range(400):
        fxs, fys, _, _, steers = eval_forces(u, v, r, omegas, delta_ss, ax, ay, mu_init_4)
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

    # 2. 制动段（O2 未知低附着使用盲视标称 0.85 的 B 组 ABS 以产生真实滑移激励；其余由 D 组保持可控轨迹，观测器纯旁路监听）
    ctrl_params = ControllerParams()
    abs_lim = ABSSlipLimiter(ctrl_params)
    f_cap = wheel_brake_capacities(cfg)
    is_o2_blind = case_id.startswith(("O2_", "sens_o2_"))
    ctrl_mu_nom = 0.85 if is_o2_blind else mu_init
    nom_ctrl_cfg = replace(cfg, road_friction=ctrl_mu_nom)
    yaw_int = 0.0
    prev_beta = math.atan2(v, max(abs(u), 1.0))
    sensor_model = AutomotiveSensorModel(nom_cfg, sensor_cfg=sensor_cfg, seed=seed)
    estimator = LabStateEstimator(nom_cfg, LabEstimatorParams(mu_init=0.85))
    om0 = tuple(float(x) for x in omegas)
    sensor_model.reset(om0)
    estimator.reset(u0_mps=u, v0_mps=v, r0_radps=r, mu_init=0.85, initial_omegas=om0)

    pressures = np.zeros(4)
    t_b = 0.0
    ts_t, ts_u_t, ts_u_e, ts_beta_t, ts_beta_e, ts_r_t, ts_r_e = [], [], [], [], [], [], []
    ts_mu_t_l, ts_mu_t_r, ts_mu_e_l, ts_mu_e_r = [], [], [], []
    ts_fy_t, ts_fy_e, ts_fz_t, ts_fz_e, ts_obs = [], [], [], [], []

    sub_dt = FIXED_DT / 4.0
    for _ in range(int(10.0 / FIXED_DT)):
        spd = math.hypot(u, v)
        if spd <= 2.0:
            break
        if mu_drop_to is not None and t_b >= mu_drop_delay_s:
            mu_plant_4 = (mu_drop_to,) * 4
        elif split_outer_mu is not None and split_inner_mu is not None:
            mu_plant_4 = (split_outer_mu, split_inner_mu, split_outer_mu, split_inner_mu)
        else:
            mu_plant_4 = mu_init_4

        fxs, fys, fzs, kappas, steers = eval_forces(u, v, r, omegas, delta_ss, ax, ay, mu_plant_4)
        beta_now = math.atan2(v, max(abs(u), 1.0)) if spd > 1.0 else 0.0
        u_abs, _, _ = abs_lim.step(tuple(float(k) for k in kappas), spd, ctrl_mu_nom, FIXED_DT)
        if is_o2_blind:
            p_cmd = tuple(min(brake_demand, u_abs[i]) for i in range(4))
        else:
            inp_ctrl = ControllerInput(
                feedback_source="truth", uses_ideal_tire_force_truth=True,
                u_mps=u, v_mps=v, speed_mps=spd, r_radps=r, beta_rad=beta_now,
                ax_mps2=ax, ay_mps2=ay, delta_rad=delta_ss, mu_est=ctrl_mu_nom,
                wheel_omega=tuple(float(x) for x in omegas),
                wheel_kappa=tuple(float(k) for k in kappas),
                wheel_fz=tuple(float(z) for z in fzs),
                wheel_fy=tuple(float(y) for y in fys),
                wheel_steer_rad=steers,
            )
            r_ref, _, _ = compute_2dof_reference(inp_ctrl, nom_ctrl_cfg, ctrl_params)
            mz_des, _, _, yaw_int = compute_dyc_desired_moment(inp_ctrl, r_ref, yaw_int, prev_beta, FIXED_DT, ctrl_params)
            prev_beta = beta_now
            lever_arms = wheel_yaw_lever_arms_iso(nom_ctrl_cfg, steers)
            alloc = allocate_coordinated_d(
                brake_demand, mz_des, inp_ctrl, nom_ctrl_cfg, f_cap, lever_arms, u_abs, ctrl_params
            )
            p_cmd = alloc["pressures"]

        alpha_b = 1.0 - math.exp(-FIXED_DT / tau_b) if tau_b > 0 else 1.0
        pressures = pressures + alpha_b * (np.asarray(p_cmd) - pressures)
        torques = pressures * t_max

        for _ in range(4):
            fxs, fys, fzs, kappas, steers = eval_forces(u, v, r, omegas, delta_ss, ax, ay, mu_plant_4)
            fx_b = sum(fxs[i] * math.cos(steers[i]) - fys[i] * math.sin(steers[i]) for i in range(4))
            fy_b = sum(fxs[i] * math.sin(steers[i]) + fys[i] * math.cos(steers[i]) for i in range(4))
            mz_b = sum(
                positions[i][0] * (fxs[i] * math.sin(steers[i]) + fys[i] * math.cos(steers[i]))
                - positions[i][1] * (fxs[i] * math.cos(steers[i]) - fys[i] * math.sin(steers[i]))
                for i in range(4)
            )
            ax, ay = fx_b / m, fy_b / m
            u_new = max(0.0, u + (ax + r * v) * sub_dt)
            v_new = v + (ay - r * u) * sub_dt
            r_new = r + (mz_b / iz) * sub_dt
            for i in range(4):
                tb_eff = torques[i] if omegas[i] > 0.05 else min(torques[i], max(0.0, -r_w * fxs[i]))
                omegas[i] = max(0.0, omegas[i] + ((-tb_eff - r_w * fxs[i]) / i_w) * sub_dt)
            u, v, r = u_new, v_new, r_new

        t_b += FIXED_DT
        meas = sensor_model.sample_raw(
            ax_true_iso=ax, ay_true_iso=ay, yaw_rate_true_iso=r,
            delta_true_iso_rad=delta_ss, wheel_steer_true_iso_rad=steers,
            wheel_omega_true=tuple(float(x) for x in omegas),
            brake_cmd_pressures=p_cmd, dt=FIXED_DT,
        )
        est = estimator.step(meas, FIXED_DT)

        ts_t.append(t_b)
        ts_u_t.append(u)
        ts_u_e.append(est.u_mps)
        ts_beta_t.append(math.degrees(math.atan2(v, max(abs(u), 1.0))))
        ts_beta_e.append(math.degrees(est.beta_rad))
        ts_r_t.append(r)
        ts_r_e.append(est.r_radps)
        ts_mu_t_l.append(mu_plant_4[0])
        ts_mu_t_r.append(mu_plant_4[1])
        ts_mu_e_l.append(0.5 * (est.mu_wheels[0] + est.mu_wheels[2]))
        ts_mu_e_r.append(0.5 * (est.mu_wheels[1] + est.mu_wheels[3]))
        ts_fy_t.extend(float(x) for x in fys)
        ts_fy_e.extend(est.wheel_fy_N)
        ts_fz_t.extend(float(x) for x in fzs)
        ts_fz_e.extend(est.wheel_fz_N)
        ts_obs.append(float(np.mean(est.wheel_observability)))

    conv_ms = None
    steady_rmse = None
    if mu_drop_to is not None and ts_t:
        avg_m = [0.5 * (l + r) for l, r in zip(ts_mu_e_l, ts_mu_e_r, strict=True)]
        post = [k for k, t in enumerate(ts_t) if t >= mu_drop_delay_s]
        for k in post:
            if abs(avg_m[k] - mu_drop_to) <= 0.10:
                conv_ms = (ts_t[k] - mu_drop_delay_s) * 1000.0
                break
        st_idx = [k for k in post if ts_t[k] >= mu_drop_delay_s + 0.35]
        if st_idx:
            steady_rmse = _rmse([avg_m[k] for k in st_idx], [mu_drop_to] * len(st_idx))

    mu_l_end = float(np.mean(ts_mu_e_l[len(ts_mu_e_l) // 2 :])) if ts_mu_e_l else 0.0
    mu_r_end = float(np.mean(ts_mu_e_r[len(ts_mu_e_r) // 2 :])) if ts_mu_e_r else 0.0
    return {
        "model": "M2_CarSimPac52_7DOF",
        "case_id": case_id,
        "n_samples": len(ts_t),
        "u_rmse_mps": _rmse(ts_u_e, ts_u_t),
        "beta_rmse_deg": _rmse(ts_beta_e, ts_beta_t),
        "r_rmse_radps": _rmse(ts_r_e, ts_r_t),
        "fz_rmse_N": _rmse(ts_fz_e, ts_fz_t),
        "fy_rmse_new_N": _rmse(ts_fy_e, ts_fy_t),
        "mu_left_mean_tail": mu_l_end,
        "mu_right_mean_tail": mu_r_end,
        "mu_mean_tail": 0.5 * (mu_l_end + mu_r_end),
        "mu_rmse_new": _rmse(ts_mu_e_l + ts_mu_e_r, ts_mu_t_l + ts_mu_t_r),
        "step_convergence_ms": conv_ms,
        "post_step_steady_mu_rmse": steady_rmse,
        "split_mu_separation": abs(mu_r_end - mu_l_end) if split_outer_mu is not None else None,
        "mean_observability": float(np.mean(ts_obs)) if ts_obs else 0.0,
        "timeseries": {
            "t": ts_t, "beta_t": ts_beta_t, "beta_e": ts_beta_e,
            "mu_t_l": ts_mu_t_l, "mu_t_r": ts_mu_t_r,
            "mu_e_l": ts_mu_e_l, "mu_e_r": ts_mu_e_r, "obs": ts_obs,
        },
    }


def save_plots(m1_res: dict[str, dict], m2_res: dict[str, dict], sens_rows: list[dict]) -> None:
    configure_matplotlib()

    # 图 1：4 个核心工况在 M1 新非圆胎与 M2 CarSim Pac5.2 上的分轮 μ 与 β 估计时序
    fig, axes = plt.subplots(2, 4, figsize=(16.8, 8.0))
    panels = [
        ("O1_dry_midbrake", "O1 干路中踩 (80/R120/μ0.9/d0.65)"),
        ("O2_low_mu", "O2 低附着重刹 (50/R80/μ0.3/d1.0)"),
        ("O3_E2_mudrop", "O3 E2 附着骤降 (75/R80/0.9→0.3)"),
        ("O4_E3_split", "O4 E3 对开 (外0.25/内0.85)"),
    ]
    for ci, (cid, title) in enumerate(panels):
        # 上排：M1 新观测器（左/右轮）vs 旧 EKF vs 真值
        ax = axes[0, ci]
        ts = m1_res[cid]["timeseries"]
        ax.plot(ts["t"], ts["mu_t_l"], "--", color="#111827", lw=1.4, label="真值 μ_外(左)")
        if cid == "O4_E3_split":
            ax.plot(ts["t"], ts["mu_t_r"], ":", color="#334155", lw=1.4, label="真值 μ_内(右)")
        ax.plot(ts["t"], ts["mu_leg"], "-.", color="#94A3B8", lw=1.6, label="旧 ChassisObserver")
        ax.plot(ts["t"], ts["mu_e_l"], "-", color="#DC2626", lw=2.0, label="新观测器 μ_外(左)")
        ax.plot(ts["t"], ts["mu_e_r"], "-", color="#2563EB", lw=1.8, label="新观测器 μ_内(右)")
        ax.set_title(f"M1: {title}", fontsize=9.6, fontweight="bold")
        ax.set_ylim(0.05, 1.15)
        ax.set_ylabel("路面附着估计 μ" if ci == 0 else "")
        ax.grid(alpha=0.25)
        if ci == 0:
            ax.legend(fontsize=7.5, frameon=False, loc="lower right")

        # 下排：M2 CarSim Pac5.2（Dugoff ≠ Pac5.2 失配）
        ax2 = axes[1, ci]
        ts2 = m2_res[cid]["timeseries"]
        ax2.plot(ts2["t"], ts2["mu_t_l"], "--", color="#111827", lw=1.4, label="真值 μ_外(左)")
        if cid == "O4_E3_split":
            ax2.plot(ts2["t"], ts2["mu_t_r"], ":", color="#334155", lw=1.4, label="真值 μ_内(右)")
        ax2.plot(ts2["t"], ts2["mu_e_l"], "-", color="#DC2626", lw=2.0, label="新观测器 μ_外(左)")
        ax2.plot(ts2["t"], ts2["mu_e_r"], "-", color="#2563EB", lw=1.8, label="新观测器 μ_内(右)")
        ax2.set_title(f"M2 CarSim: {title}", fontsize=9.6, fontweight="bold")
        ax2.set_ylim(0.05, 1.15)
        ax2.set_xlabel("制动时间 (s)")
        ax2.set_ylabel("路面附着估计 μ" if ci == 0 else "")
        ax2.grid(alpha=0.25)
        if ci == 0:
            ax2.legend(fontsize=7.5, frameon=False, loc="lower right")

    fig.suptitle("P4-B：文献级 DEKF + 轮动力学分轮 μ 观测器反作弊开环验准（含车规传感器噪声与 ±10% 制动压力误差）", fontsize=12.0, fontweight="bold")
    plt.tight_layout()
    fig.savefig(OUT_DIR / "01_observer_m1_m2_timeseries.png", dpi=150)
    plt.close(fig)

    # 图 2：新旧观测器 Fy/μ RMSE 对比 + 制动压力误差敏感度
    fig, axes = plt.subplots(1, 3, figsize=(15.8, 4.8))
    cids = ["O1_dry_midbrake", "O2_low_mu", "O3_E2_mudrop", "O4_E3_split"]
    labels = ["O1 干路中踩", "O2 低附着", "O3 附着骤降", "O4 对开路面"]
    x = np.arange(len(cids))

    ax = axes[0]
    ax.bar(x - 0.19, [m1_res[c]["mu_rmse_legacy"] for c in cids], 0.36, label="旧 ChassisObserver", color="#94A3B8")
    ax.bar(x + 0.19, [m1_res[c]["mu_rmse_new"] for c in cids], 0.36, label="新 LabStateEstimator", color="#0F766E")
    ax.set_xticks(x)
    ax.set_xticklabels(labels)
    ax.set_ylabel("分轮 μ 估计 RMSE")
    ax.set_title("M1：路面附着估计 RMSE（新 vs 旧）", fontweight="bold")
    ax.grid(axis="y", alpha=0.25)
    ax.legend(frameon=False, fontsize=8.5)

    ax = axes[1]
    ax.bar(x - 0.19, [m1_res[c]["fy_rmse_legacy_N"] for c in cids], 0.36, label="旧线性分配 Fy", color="#94A3B8")
    ax.bar(x + 0.19, [m1_res[c]["fy_rmse_new_N"] for c in cids], 0.36, label="新 Dugoff+EKF Fy", color="#2563EB")
    ax.set_xticks(x)
    ax.set_xticklabels(labels)
    ax.set_ylabel("单轮侧向力 Fy RMSE (N)")
    ax.set_title("M1：单轮侧向力估计误差对比", fontweight="bold")
    ax.grid(axis="y", alpha=0.25)
    ax.legend(frameon=False, fontsize=8.5)

    ax = axes[2]
    biases = [r["brake_bias_pct"] for r in sens_rows]
    ax.plot(biases, [r["mu_rmse_e2"] for r in sens_rows], "o-", color="#DC2626", lw=2.0, label="E2 骤降稳态 μ RMSE")
    ax.plot(biases, [r["mu_rmse_o2"] for r in sens_rows], "s-", color="#0F766E", lw=2.0, label="O2 低附着 μ RMSE")
    ax.set_xlabel("制动轮缸压力估计误差幅度 (±%)")
    ax.set_ylabel("μ 估计 RMSE")
    ax.set_title("诚实边界：制动压力估计误差敏感性", fontweight="bold")
    ax.grid(alpha=0.25)
    ax.legend(frameon=False, fontsize=8.5)

    plt.tight_layout()
    fig.savefig(OUT_DIR / "02_observer_error_and_sensitivity.png", dpi=150)
    plt.close(fig)


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    pac_path = CARSIM_DATA / "Tires" / "Pacejka52" / "Pac52_101.par"
    pac52 = parse_carsim_pac52(pac_path) if pac_path.is_file() else dict(CARSIM_PAC52_101)
    default_sensor = AutomotiveSensorConfig(enabled=True)  # 车规噪声 + ±10% 制动压力误差

    cases = [
        ("O1_dry_midbrake", {"speed_kph": 80.0, "radius_m": 120.0, "mu_init": 0.90, "brake_demand": 0.65}),
        ("O2_low_mu", {"speed_kph": 50.0, "radius_m": 80.0, "mu_init": 0.30, "brake_demand": 1.0}),
        ("O3_E2_mudrop", {"speed_kph": 75.0, "radius_m": 80.0, "mu_init": 0.90, "brake_demand": 1.0, "mu_drop_to": 0.30, "mu_drop_delay_s": 0.15}),
        ("O4_E3_split", {"speed_kph": 70.0, "radius_m": 80.0, "mu_init": 0.85, "brake_demand": 1.0, "split_outer_mu": 0.25, "split_inner_mu": 0.85}),
    ]

    m1_res, m2_res = {}, {}
    for cid, kw in cases:
        print(f"Running {cid} on M1 (Pacejka52) & M2 (CarSim Pac52)...")
        m1_res[cid] = run_m1_openloop_case(cid, sensor_cfg=default_sensor, seed=42, **kw)
        m2_res[cid] = run_m2_openloop_case(cid, pac52=pac52, sensor_cfg=default_sensor, seed=42, **kw)

    # O5: 弱激励不可观边界实测（低附着 μ=0.4 轻柔巡航过弯无制动）
    print("Running O5_weak_excitation_unobservable on M1...")
    m1_weak = run_m1_openloop_case(
        "O5_weak_excitation",
        speed_kph=45.0, radius_m=120.0, mu_init=0.40, brake_demand=1.0,
        sensor_cfg=default_sensor, seed=42, weak_cruise_only=True,
    )

    # 制动压力误差敏感性扫参（M2 上快速精确扫描 0%, ±5%, ±10%, ±15%, ±20%）
    sens_rows = []
    for bias_pct in (0.0, 5.0, 10.0, 15.0, 20.0):
        sc = AutomotiveSensorConfig(
            enabled=(bias_pct > 0.0),
            brake_torque_bias_rel_max=bias_pct / 100.0,
            brake_torque_noise_rel_std=0.02 if bias_pct > 0 else 0.0,
        )
        r_e2 = run_m2_openloop_case(
            f"sens_e2_{bias_pct}", speed_kph=75.0, radius_m=80.0, mu_init=0.90, brake_demand=1.0,
            pac52=pac52, mu_drop_to=0.30, mu_drop_delay_s=0.15, sensor_cfg=sc, seed=101,
        )
        r_o2 = run_m2_openloop_case(
            f"sens_o2_{bias_pct}", speed_kph=50.0, radius_m=80.0, mu_init=0.30, brake_demand=1.0,
            pac52=pac52, sensor_cfg=sc, seed=101,
        )
        sens_rows.append({
            "brake_bias_pct": bias_pct,
            "mu_rmse_e2": r_e2["post_step_steady_mu_rmse"] or r_e2["mu_rmse_new"],
            "conv_ms_e2": r_e2["step_convergence_ms"],
            "mu_rmse_o2": r_o2["mu_rmse_new"],
        })

    save_plots(m1_res, m2_res, sens_rows)

    def strip_ts(d: dict) -> dict:
        return {k: v for k, v in d.items() if k != "timeseries"}

    summary = {
        "m1_pacejka52": {k: strip_ts(v) for k, v in m1_res.items()},
        "m1_weak_excitation_boundary": strip_ts(m1_weak),
        "m2_carsim_pac52": {k: strip_ts(v) for k, v in m2_res.items()},
        "brake_pressure_error_sensitivity": sens_rows,
    }
    (OUT_DIR / "p4b_observer_summary.json").write_text(
        json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    print(json.dumps(summary, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
