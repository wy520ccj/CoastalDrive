"""课程 P3-EXT：四类真实极端弯道制动工况双模型压力测试（M1 CoastalDrive 3D + M2 CarSim Pac5.2 独立 7-DOF）。

严格遵守科研公平与如实记录原则：
1. A / B / C / C_cap / D 全部沿用冻结基线 course-ctrl-v3.0，零针对极端工况调参；
2. 四类现实极端工况（紧扣贵州山区与典型事故）：
   - E1 陡坡下坡弯道制动（10% / 12% 下坡：+mg*sinθ 前推力、mg*cosθ 法向力与静态轴荷前移）；
   - E2 弯中路面附着骤降（干路入弯突遇积水/碎石 μ: 0.90 -> 0.30 / 0.35，分别检验“盲视无先验”与“已知附着”）；
   - E3 弯道对开路面（Split-μ：外侧踩水 μ=0.25 / 内侧干路 μ=0.85，及反向对开，检验盲视与分轮 μ 感知上限）；
   - E4 弯中突发急打方向避险 + 重刹（盲区遇来车：加急收弯 / 反向猛打方向，非稳态强瞬态激励）；
3. 同步在 M2（CarSim Pac52_101.par 各向异性非圆轮胎）上加入探索性对比组 D_ellipse（各向异性摩擦椭圆前馈上限），
   直接检验能否在保持 D 组稳定优势的同时收回正圆简化带来的额外停车距离代价。
4. 全部失败、失稳、超时与不利结果均如实记录并输出至 logs/course-p3-ext/。
"""

from __future__ import annotations

import csv
import json
import math
import sys
from dataclasses import dataclass, replace
from itertools import pairwise
from pathlib import Path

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

from chassis_controllers import (
    CONTROLLER_VERSION,
    ABSSlipLimiter,
    ControllerInput,
    ControllerParams,
    CourseBrakingController,
    compute_2dof_reference,
    compute_dyc_desired_moment,
    compute_friction_circle_limits,
    make_course_controller,
    solve_box_qp_4,
    wheel_brake_capacities,
    wheel_positions_iso,
    wheel_yaw_lever_arms_iso,
)
from course_coordinates import samples_to_iso
from lab_experiment import LabExperiment, LabOptions
from lab_maneuvers import SteadyStateCriteria
from lab_metrics import braking_control_diagnostics, braking_phase_metrics
from tire_properties import tire_grip
from vehicle_designs import vehicle_design
from vehicle_state import FIXED_DT, VehicleCommand

G = 9.81
WHEELS = ("fl", "fr", "rl", "rr")
OUT_DIR = ROOT / "logs" / "course-p3-ext"


def configure_matplotlib():
    plt.rcParams["font.sans-serif"] = ["DengXian", "Microsoft YaHei", "DejaVu Sans"]
    plt.rcParams["axes.unicode_minus"] = False
    plt.rcParams["figure.dpi"] = 150


@dataclass(frozen=True)
class ExtremeCase:
    case_id: str
    category: str
    label_cn: str
    speed_kph: float
    radius_m: float
    mu_init: float
    brake_demand: float = 1.0
    # 极端激励参数
    downhill_grade_pct: float = 0.0  # >0 表示下坡（如 10.0 表示 10% 下坡）
    mu_drop_to: float | None = None
    mu_drop_delay_s: float = 0.15
    split_outer_mu: float | None = None  # 外侧轮（右转时为左轮 FL/RL）
    split_inner_mu: float | None = None  # 内侧轮（右转时为右轮 FR/RR）
    steer_ramp_delta_deg: float = 0.0  # CD 符号（右转为正；+5.0 表示向弯内再急打 5°，-6.0 表示反向猛打 6°）
    steer_ramp_duration_s: float = 0.25
    # 控制器对突发路面变化的认知模式：blind（保持初始标称 μ）或 aware（实时知晓新 μ）
    mu_awareness: str = "blind"


EXTREME_CASES: tuple[ExtremeCase, ...] = (
    # E1: 陡坡下坡弯道制动（与贵州山区陡坡视频首尾呼应）
    ExtremeCase(
        case_id="E1_downhill_10_wet",
        category="E1_downhill",
        label_cn="下坡10%湿弯(70/R80/μ0.60)",
        speed_kph=70.0, radius_m=80.0, mu_init=0.60,
        downhill_grade_pct=10.0,
    ),
    ExtremeCase(
        case_id="E1_downhill_12_dry",
        category="E1_downhill",
        label_cn="下坡12%急弯(80/R80/μ0.90)",
        speed_kph=80.0, radius_m=80.0, mu_init=0.90,
        downhill_grade_pct=12.0,
    ),
    # E2: 弯中路面附着骤降（干路入弯突遇积水/碎石）
    ExtremeCase(
        case_id="E2_mudrop_80_blind",
        category="E2_mu_drop",
        label_cn="附着骤降·盲视(80/R80/0.9→0.3)",
        speed_kph=80.0, radius_m=80.0, mu_init=0.90,
        mu_drop_to=0.30, mu_drop_delay_s=0.15, mu_awareness="blind",
    ),
    ExtremeCase(
        case_id="E2_mudrop_80_aware",
        category="E2_mu_drop",
        label_cn="附着骤降·感知(80/R80/0.9→0.3)",
        speed_kph=80.0, radius_m=80.0, mu_init=0.90,
        mu_drop_to=0.30, mu_drop_delay_s=0.15, mu_awareness="aware",
    ),
    ExtremeCase(
        case_id="E2_mudrop_60_blind",
        category="E2_mu_drop",
        label_cn="急弯附着骤降·盲视(60/R50/0.9→0.35)",
        speed_kph=60.0, radius_m=50.0, mu_init=0.90,
        mu_drop_to=0.35, mu_drop_delay_s=0.15, mu_awareness="blind",
    ),
    # E3: 弯道对开路面（外侧踩水 vs 内侧干路，及反向）
    ExtremeCase(
        case_id="E3_split_outer_wet_blind",
        category="E3_split_mu",
        label_cn="外侧踩水对开·盲视(70/R80/外0.25内0.85)",
        speed_kph=70.0, radius_m=80.0, mu_init=0.85,
        split_outer_mu=0.25, split_inner_mu=0.85, mu_awareness="blind",
    ),
    ExtremeCase(
        case_id="E3_split_outer_wet_aware",
        category="E3_split_mu",
        label_cn="外侧踩水对开·分轮感知(70/R80/外0.25内0.85)",
        speed_kph=70.0, radius_m=80.0, mu_init=0.85,
        split_outer_mu=0.25, split_inner_mu=0.85, mu_awareness="aware",
    ),
    ExtremeCase(
        case_id="E3_split_inner_wet_blind",
        category="E3_split_mu",
        label_cn="内侧踩水对开·盲视(80/R100/内0.25外0.85)",
        speed_kph=80.0, radius_m=100.0, mu_init=0.85,
        split_outer_mu=0.85, split_inner_mu=0.25, mu_awareness="blind",
    ),
    # E4: 弯中突发急打方向避险 + 重刹（非稳态强瞬态）
    ExtremeCase(
        case_id="E4_evade_tighten",
        category="E4_evade",
        label_cn="急收弯避险重刹(70/R80/μ0.7/+5°)",
        speed_kph=70.0, radius_m=80.0, mu_init=0.70,
        steer_ramp_delta_deg=5.0, steer_ramp_duration_s=0.25,
    ),
    ExtremeCase(
        case_id="E4_evade_counter",
        category="E4_evade",
        label_cn="反打避险重刹(75/R100/μ0.65/-6°)",
        speed_kph=75.0, radius_m=100.0, mu_init=0.65,
        steer_ramp_delta_deg=-6.0, steer_ramp_duration_s=0.25,
    ),
)


# ---------------------------------------------------------------------------
# 一、辅助：分轮 μ / 椭圆摩擦包络的前馈探索控制器（仅用于探索对比，不改冻结基线）
# ---------------------------------------------------------------------------

def compute_anisotropic_ellipse_limits(
    fzs: tuple[float, float, float, float],
    fys: tuple[float, float, float, float],
    mu_wheels: tuple[float, float, float, float],
    nominal_config,
    *,
    margin: float = 0.98,
    anisotropy_x_over_y: float = 1.0,
) -> tuple[np.ndarray, np.ndarray]:
    """计算支持分轮附着 μ_i 与纵横向各向异性比（μx/μy）的前馈剩余纵向附着上限。

    当 anisotropy_x_over_y = 1.0 且四轮 μ_i 相同时，严格退化为冻结基线各向同性摩擦圆。
    Pac52_101.par 中 PDX1=1.035, |PDY1|=0.900 -> μx/μy = 1.15，且按平均附着对齐时：
      mu_x_eff = mu_i * (1.035 / 0.9675) = 1.0698 * mu_i
      mu_y_eff = mu_i * (0.900 / 0.9675) = 0.9302 * mu_i
    """
    d_y = np.zeros(4, dtype=float)
    d_x = np.zeros(4, dtype=float)
    if abs(anisotropy_x_over_y - 1.0) < 1e-6:
        for i in range(4):
            g_i = tire_grip(max(0.0, fzs[i]), max(0.05, mu_wheels[i]), nominal_config)
            d_x[i] = g_i
            d_y[i] = g_i
    else:
        scale_x = 2.0 * anisotropy_x_over_y / (1.0 + anisotropy_x_over_y)
        scale_y = 2.0 / (1.0 + anisotropy_x_over_y)
        for i in range(4):
            d_x[i] = tire_grip(max(0.0, fzs[i]), max(0.05, mu_wheels[i] * scale_x), nominal_config)
            d_y[i] = tire_grip(max(0.0, fzs[i]), max(0.05, mu_wheels[i] * scale_y), nominal_config)

    fy_arr = np.array(fys, dtype=float)
    ratio_y = np.minimum(1.0, np.abs(fy_arr) / np.maximum(margin * d_y, 1e-6))
    fx_rem = margin * d_x * np.sqrt(np.maximum(0.0, 1.0 - ratio_y * ratio_y))
    return d_x, fx_rem


class PerWheelMuAwareDController(CourseBrakingController):
    """仅在 split-μ 'aware' 探索模式下使用的分轮 μ 感知 D 控制器（共享全部冻结上层与 QP 权重）。"""

    def __init__(self, params: ControllerParams, mu_wheels_fn):
        super().__init__(strategy="D", params=params, feedback_source="truth")
        self._mu_wheels_fn = mu_wheels_fn

    def compute(self, snapshot, command: VehicleCommand, elapsed: float, dt: float) -> VehicleCommand:
        from chassis_controllers import extract_controller_input

        inp = extract_controller_input(snapshot, self.nominal_config, feedback_source="truth")
        mu_w = self._mu_wheels_fn(snapshot)
        mu_mean = float(np.mean(mu_w))
        inp = replace(inp, mu_est=mu_mean)

        r_ref, _r_lin, _r_max = compute_2dof_reference(inp, self.nominal_config, self.params)
        f_cap = wheel_brake_capacities(self.nominal_config)
        lever_arms = wheel_yaw_lever_arms_iso(self.nominal_config, inp.wheel_steer_rad)
        brake_demand = max(0.0, min(1.0, float(command.brake)))
        if brake_demand <= 1e-6:
            return super().compute(snapshot, command, elapsed, dt)

        mz_des, yaw_err, _, self._yaw_int = compute_dyc_desired_moment(
            inp, r_ref, self._yaw_int, self._prev_beta_rad, dt, self.params
        )
        # 仍调用共享 ABSSlipLimiter（按均 μ 步进）保证上层可比
        u_abs_max, _abs_act, _lam_ref = self.abs_limiter.step(inp.wheel_kappa, inp.speed_mps, mu_mean, dt)
        self._prev_beta_rad = inp.beta_rad

        d_grip, fx_rem = compute_anisotropic_ellipse_limits(
            inp.wheel_fz, inp.wheel_fy, mu_w, self.nominal_config,
            margin=self.params.coord_friction_margin, anisotropy_x_over_y=1.0,
        )
        f_cap_arr = np.array(f_cap, dtype=float)
        f_abs_cap = np.array([u_abs_max[i] * f_cap[i] for i in range(4)], dtype=float)
        c_m = np.array(lever_arms, dtype=float)
        cos_d = np.array([math.cos(d) for d in inp.wheel_steer_rad], dtype=float)
        f_upper = f_cap_arr.copy() if inp.speed_mps < self.params.abs_min_speed_mps else np.minimum(np.minimum(f_cap_arr, f_abs_cap), fx_rem)
        fb_des = float(brake_demand * np.sum(f_cap_arr * cos_d))
        f_base = np.minimum(brake_demand * f_cap_arr, f_upper)
        mz_base = float(c_m @ f_base)
        mz_min = float(np.sum(np.where(c_m < 0.0, c_m * f_upper, 0.0)))
        mz_max = float(np.sum(np.where(c_m > 0.0, c_m * f_upper, 0.0)))
        mz_target = max(mz_min, min(mz_max, mz_base + mz_des))

        f_scale = max(float(np.sum(f_cap_arr)), 1000.0)
        m_scale = max(float(np.sum(f_cap_arr * np.abs(c_m))) * 0.5, 500.0)
        risk = min(1.0, abs(inp.beta_rad) / math.radians(6.0))
        w_m = self.params.weight_yaw + (self.params.weight_yaw_high_risk - self.params.weight_yaw) * risk
        a_b, b_b = cos_d / f_scale, fb_des / f_scale
        a_m, b_m = c_m / m_scale, mz_target / m_scale
        reg = (self.params.weight_util / 4.0) / (np.maximum(d_grip, 250.0) ** 2)
        H = 2.0 * (self.params.weight_brake * np.outer(a_b, a_b) + w_m * np.outer(a_m, a_m) + np.diag(reg))
        g_vec = -2.0 * (self.params.weight_brake * b_b * a_b + w_m * b_m * a_m)
        f_opt, kkt_res = solve_box_qp_4(H, g_vec, np.zeros(4), f_upper, x0=f_base)
        pressures = tuple(max(0.0, min(1.0, float(f_opt[i]) / max(f_cap[i], 1e-6))) for i in range(4))
        self._held_pressures = pressures
        self._last_telemetry = {
            "controller_version": CONTROLLER_VERSION,
            "strategy": "D_mu_aware",
            "feedback_source": "truth",
            "uses_ideal_tire_force_truth": True,
            "r_ref_radps": r_ref,
            "yaw_err_radps": yaw_err,
            "beta_iso_deg": math.degrees(inp.beta_rad),
            "mz_des_nm": mz_des,
            "mz_alloc_nm": float(c_m @ f_opt),
            "fb_des_N": fb_des,
            "fb_alloc_N": float(cos_d @ f_opt),
            "abs_dyc_conflict_wheels": 0,
            "qp_kkt_residual": kkt_res,
            **{f"p_cmd_{w}": pressures[idx] for idx, w in enumerate(WHEELS)},
            **{f"f_cmd_{w}_N": float(f_opt[idx]) for idx, w in enumerate(WHEELS)},
        }
        return replace(command, wheel_brakes=pressures)


# ---------------------------------------------------------------------------
# 二、M1（CoastalDrive 3D Bullet/Panda3D）极端工况执行器
# ---------------------------------------------------------------------------

def run_m1_extreme(case: ExtremeCase, strategy: str, params: ControllerParams) -> dict:
    """在 M1 三维物理引擎上运行单组极端弯道制动工况，严守稳态入弯与同初态公平对照。"""
    base_cfg = vehicle_design("reference-rwd").config
    # 若涉及路面低附着切换或对开路面，配置 grass_friction 为低附着区，且滚动阻力保持一致
    low_mu = case.mu_init
    if case.mu_drop_to is not None:
        low_mu = min(low_mu, case.mu_drop_to)
    if case.split_outer_mu is not None and case.split_inner_mu is not None:
        low_mu = min(case.split_outer_mu, case.split_inner_mu)
    high_mu = case.mu_init
    if case.split_outer_mu is not None and case.split_inner_mu is not None:
        high_mu = max(case.split_outer_mu, case.split_inner_mu)

    plant_cfg = replace(
        base_cfg,
        road_friction=high_mu,
        grass_friction=low_mu,
        grass_rolling_coefficient=base_cfg.rolling_coefficient,
    )

    # 决定控制器构造
    ctrl_mu_state = {"wheels": (case.mu_init,) * 4}
    if strategy == "D_mu_aware":
        ctrl = PerWheelMuAwareDController(params, lambda _snap: ctrl_mu_state["wheels"])
    else:
        ctrl = make_course_controller(strategy, params=params, feedback_source="truth")

    opts = LabOptions(
        vehicle_id="reference-rwd",
        maneuver="steady_cornering_braking",
        speed_kph=case.speed_kph,
        radius_m=case.radius_m,
        friction=high_mu,
        brake_demand=case.brake_demand,
        duration=16.0,
        abs_enabled=False,
        esc_enabled=False,
        feedback_source="truth",
    )

    run = LabExperiment(
        opts,
        config=plant_cfg,
        nominal_config=replace(base_cfg, road_friction=case.mu_init),
        controller=ctrl,
        steady_criteria=SteadyStateCriteria(),
        precheck_feasibility=True,
    )
    try:
        sim = run.experiment.simulation
        x0, y0, _ = run.snapshots[0].player.position
        cx_circ, cy_circ = x0 + case.radius_m, y0
        grade_rad = math.atan(case.downhill_grade_pct / 100.0) if case.downhill_grade_pct > 0.0 else 0.0

        # 运行期动态路面状态（制动触发前始终为高附着均质路面，保证各策略稳态入弯逐位一致！）
        brake_active = False
        brake_t0 = None
        split_radius_ref = case.radius_m

        def dynamic_on_asphalt(wx: float, wy: float) -> bool:
            if not brake_active:
                return True
            t_since = run.elapsed - (brake_t0 or 0.0)
            if case.mu_drop_to is not None:
                return t_since < case.mu_drop_delay_s
            if case.split_outer_mu is not None and case.split_inner_mu is not None:
                # 右转定圆：dist >= split_radius_ref 为外侧（左轮 FL/RL），< 为内侧（右轮 FR/RR）
                is_outer = math.hypot(wx - cx_circ, wy - cy_circ) >= split_radius_ref
                mu_here = case.split_outer_mu if is_outer else case.split_inner_mu
                return abs(mu_here - high_mu) < 1e-6
            return True

        sim.on_asphalt = dynamic_on_asphalt
        sim.player.on_asphalt = dynamic_on_asphalt

        ts_t, ts_r, ts_rref, ts_beta, ts_fx = [], [], [], [], []
        try:
            while not run.done:
                if run.phase in ("brake_latch", "braking") and not brake_active:
                    brake_active = True
                    brake_t0 = run.elapsed
                    px, py, _ = run.current.player.position
                    split_radius_ref = math.hypot(px - cx_circ, py - cy_circ)

                # 1. 下坡重力矢量（制动阶段沿瞬时车头切向施加 +g*sinθ，法向 -g*cosθ）
                if brake_active and grade_rad > 0.0:
                    hdg = math.radians(run.current.player.heading)
                    # CoastalDrive 航向：heading=0 朝 +Y，左转为正 -> forward = (-sin hdg, cos hdg)
                    fx_dir, fy_dir = -math.sin(hdg), math.cos(hdg)
                    sim._world.setGravity(Vec3(
                        G * math.sin(grade_rad) * fx_dir,
                        G * math.sin(grade_rad) * fy_dir,
                        -G * math.cos(grade_rad),
                    ))

                # 2. 更新控制器对路面 μ 的认知（仅 aware 模式）
                if brake_active and case.mu_awareness == "aware":
                    t_since = run.elapsed - (brake_t0 or 0.0)
                    if case.mu_drop_to is not None and t_since >= case.mu_drop_delay_s:
                        if isinstance(ctrl, CourseBrakingController):
                            ctrl.fixed_mu_override = case.mu_drop_to
                        ctrl_mu_state["wheels"] = (case.mu_drop_to,) * 4
                    elif case.split_outer_mu is not None and case.split_inner_mu is not None:
                        # 右转：FL(0)/RL(2) 为外侧，FR(1)/RR(3) 为内侧
                        ctrl_mu_state["wheels"] = (
                            case.split_outer_mu, case.split_inner_mu,
                            case.split_outer_mu, case.split_inner_mu,
                        )
                        if isinstance(ctrl, CourseBrakingController) and strategy != "D_mu_aware":
                            ctrl.fixed_mu_override = 0.5 * (case.split_outer_mu + case.split_inner_mu)

                # 3. 若为弯中急打方向避险，构造叠加转向斜坡的制动指令
                custom_cmd = None
                if brake_active and abs(case.steer_ramp_delta_deg) > 1e-6:
                    t_since = run.elapsed - (brake_t0 or 0.0)
                    frac = min(1.0, max(0.0, t_since / max(case.steer_ramp_duration_s, 1e-3)))
                    base_st = run.latched_steering if run.latched_steering is not None else run.current.player.steering
                    st_lim = float(run.config.steering_degrees)
                    st_cmd = max(-st_lim, min(st_lim, base_st + case.steer_ramp_delta_deg * frac))
                    custom_cmd = VehicleCommand(steering=st_cmd, throttle=0.0, brake=case.brake_demand, gear=0, clutch=0.0)

                run.step(custom_cmd)

                if brake_active and run.brake_onset_time is not None:
                    t_b = run.elapsed - run.brake_onset_time
                    st = run.current.player
                    telem = run.controller_trace[-1] or {}
                    spd = math.hypot(*st.velocity[:2])
                    ts_t.append(t_b)
                    ts_r.append(float(st.dynamics.yaw_rate))
                    ts_rref.append(float(telem.get("r_ref_radps", 0.0)))
                    ts_beta.append(-float(st.dynamics.sideslip) if spd > 1.0 else 0.0)
                    ts_fx.append(sum(-float(w.fx) for w in st.wheel_dynamics))
        except (ArithmeticError, RuntimeError, ValueError) as exc:
            run.reason = "failed"
            run.error = str(exc)

        # 恢复重力，防止污染
        sim._world.setGravity(Vec3(0.0, 0.0, -G))
        summary = run.summary()
        iso = samples_to_iso(run.samples)
        bp = braking_phase_metrics(
            run.samples, run.snapshots, summary["options"], run.reason,
            brake_onset_tick=run.brake_onset_tick, controller_trace=run.controller_trace,
        )
        diag = braking_control_diagnostics(
            iso, run.controller_trace, run.nominal_config, onset_tick=run.brake_onset_tick,
        )
        return {
            "model": "M1_CoastalDrive",
            "case_id": case.case_id,
            "category": case.category,
            "label_cn": case.label_cn,
            "strategy": strategy,
            "reason": summary["reason"],
            "outcome": bp["outcome_category"],
            "onset_sha256": summary.get("brake_onset_state_sha256"),
            "physical_instability": bool(bp.get("physical_instability", False)),
            "stopping_m": bp.get("stopping_distance_m"),
            "braking_duration_s": bp.get("braking_duration_s"),
            "valid_peak_beta_deg": bp.get("valid_speed_peak_abs_beta_deg") or 0.0,
            "yaw_rmse_radps": bp.get("yaw_rate_rmse_radps") or 0.0,
            "fx_actual_mean_N": diag.get("fx_actual_mean_N") or 0.0,
            "slip_over20_dur_s": diag.get("slip_over_20pct_duration_s") or 0.0,
            "torque_rate_rms_nmps": diag.get("brake_torque_rate_rms_nmps") or 0.0,
            "timeseries": {"t": ts_t, "r": ts_r, "r_ref": ts_rref, "beta_deg": ts_beta, "fx_N": ts_fx},
        }
    finally:
        run.close()


# ---------------------------------------------------------------------------
# 三、M2（独立 7-DOF + CarSim Pac52_101.par 非圆各向异性轮胎）极端工况执行器
# ---------------------------------------------------------------------------

def run_m2_carsim_extreme(case: ExtremeCase, strategy: str, pac52: dict[str, float], params: ControllerParams) -> dict:
    """在独立 7-DOF + CarSim Pac52_101.par（μx/μy = 1.15 非圆各向异性）上运行完全对应的极端工况。"""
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
    t_tot = float(cfg.brake_torque)
    fs = float(cfg.front_brake_share)
    t_max = np.array([0.5 * t_tot * fs, 0.5 * t_tot * fs, 0.5 * t_tot * (1 - fs), 0.5 * t_tot * (1 - fs)])
    tau_b = float(cfg.braking.response_time)
    f_cap = wheel_brake_capacities(cfg)

    grade_rad = math.atan(case.downhill_grade_pct / 100.0) if case.downhill_grade_pct > 0.0 else 0.0
    sin_th, cos_th = math.sin(grade_rad), math.cos(grade_rad)

    def wheel_loads(ax_val: float, ay_val: float, use_grade: bool) -> np.ndarray:
        c_g = cos_th if use_grade else 1.0
        s_g = sin_th if use_grade else 0.0
        w_tot = m * G * c_g
        # 下坡时静态轴荷进一步向前轴转移：+(m*hg/L)*(g*sinθ)
        # 注意：此处 ax_val 为地面切向减速度（不含重力分量，或用总加速度 - g*sinθ）：
        # 当车体受重力前推 +g*sinθ 且地面制动合力为 Fx_body，地面惯性减速度对应 Fx_body/m，
        # 绕接触面力矩平衡给出前轴增载 = -(m*hg/L)*ax_total + (m*hg/L)*g*sinθ = -(m*hg/L)*(Fx_body/m) + 0?
        # 仔细校验刚体俯仰力矩平衡：
        # 沿坡动力学：m * ax_total = Fx_body + m*g*sinθ  =>  m*(ax_total - g*sinθ) = Fx_body!
        # 绕后轮接地点取矩：Fz_f * L = m*g*cosθ*b + m*g*sinθ*hg - m*ax_total*hg = m*g*cosθ*b - Fx_body*hg!
        # 因此：若传入 ax_total（真实质心沿坡加速度），前轴载荷 = w_tot*front_share + (m*hg/L)*(g*sinθ - ax_total)！
        fz_f = max(0.0, min(w_tot, w_tot * float(cfg.front_weight_share) + m * hg * (G * s_g - ax_val) / L))
        fz_r = w_tot - fz_f
        df = m * hg * ay_val * roll_f / tf
        dr = m * hg * ay_val * (1.0 - roll_f) / tr
        return np.array([
            max(50.0, 0.5 * fz_f - df),
            max(50.0, 0.5 * fz_f + df),
            max(50.0, 0.5 * fz_r - dr),
            max(50.0, 0.5 * fz_r + dr),
        ])

    def eval_forces(u: float, v: float, r: float, omegas: np.ndarray, delta: float,
                    ax_prev: float, ay_prev: float, mu_wheels: tuple[float, float, float, float],
                    use_grade: bool):
        fzs = wheel_loads(ax_prev, ay_prev, use_grade=use_grade)
        steers = (delta, delta, 0.0, 0.0)
        fxs = np.zeros(4)
        fys = np.zeros(4)
        kappas = np.zeros(4)
        for i in range(4):
            xi, yi = positions[i]
            di = steers[i]
            vx_b = u - r * yi
            vy_b = v + r * xi
            cd, sd = math.cos(di), math.sin(di)
            vx_w = vx_b * cd + vy_b * sd
            vy_w = -vx_b * sd + vy_b * cd
            denom = max(abs(vx_w), 1.0)
            kap = max(-1.0, min(1.0, (r_w * omegas[i] - vx_w) / denom))
            alp = math.atan2(vy_w, denom)
            mu_scale = mu_wheels[i] / 0.9675
            fx_i, fy_i = pacejka52_combined_iso(kap, alp, fzs[i], pac52, mu_scale=mu_scale)
            fxs[i], fys[i], kappas[i] = fx_i, fy_i, kap
        return fxs, fys, fzs, kappas, steers

    # 1. 稳态右转定圆预平衡（平路均质 μ_init，所有策略严格同起点）
    u_target = case.speed_kph / 3.6
    r_target = -u_target / case.radius_m
    delta_ss = -L / case.radius_m
    u, v, r = u_target, 0.0, r_target
    omegas = np.full(4, u_target / r_w)
    ax, ay = 0.0, u_target * r_target
    mu_init_4 = (case.mu_init,) * 4
    for _ in range(400):
        fxs, fys, fzs, _, steers = eval_forces(u, v, r, omegas, delta_ss, ax, ay, mu_init_4, use_grade=False)
        fx_body = sum(fxs[i] * math.cos(steers[i]) - fys[i] * math.sin(steers[i]) for i in range(4))
        fy_body = sum(fxs[i] * math.sin(steers[i]) + fys[i] * math.cos(steers[i]) for i in range(4))
        mz_body = sum(
            positions[i][0] * (fxs[i] * math.sin(steers[i]) + fys[i] * math.cos(steers[i]))
            - positions[i][1] * (fxs[i] * math.cos(steers[i]) - fys[i] * math.sin(steers[i]))
            for i in range(4)
        )
        t_drv = max(0.0, min(1800.0, 220.0 * (u_target - u) - 0.5 * fx_body * r_w))
        delta_ss = max(-0.45, min(-0.005, delta_ss + 0.04 * (r_target - r) * FIXED_DT))
        du = fx_body / m + r * v + 2.0 * (u_target - u)
        dv = fy_body / m - r * u
        dr = mz_body / iz
        u += du * FIXED_DT
        v += dv * FIXED_DT
        r += dr * FIXED_DT
        for i in range(4):
            drv_i = 0.5 * t_drv if i >= 2 else 0.0
            omegas[i] = max(0.0, omegas[i] + ((drv_i - r_w * fxs[i]) / i_w) * FIXED_DT)
        ax, ay = fx_body / m, fy_body / m

    # 2. 制动阶段（120 Hz 控制，4 子步物理积分）
    abs_lim = ABSSlipLimiter(params)
    yaw_int = 0.0
    prev_beta = math.atan2(v, max(abs(u), 1.0))
    pressures = np.zeros(4)
    dist = 0.0
    t_brake = 0.0
    valid_betas, yaw_errs, fx_acts, torque_hist = [], [], [], []
    slip20_ticks = 0
    ts_t, ts_r, ts_rref, ts_beta, ts_fx = [], [], [], [], []

    substeps = 4
    sub_dt = FIXED_DT / substeps
    max_ticks = int(16.0 / FIXED_DT)
    reason = "time_limit"
    aniso_ratio = pac52["PDX1"] / abs(pac52["PDY1"])  # 1.035 / 0.900 = 1.15

    for _ in range(max_ticks):
        speed = math.hypot(u, v)
        if speed <= 0.15:
            reason = "stopped"
            break

        # 当前拍真实路面四轮 μ
        if case.mu_drop_to is not None and t_brake >= case.mu_drop_delay_s:
            mu_plant_4 = (case.mu_drop_to,) * 4
        elif case.split_outer_mu is not None and case.split_inner_mu is not None:
            # 右转：FL(0)/RL(2) 外侧，FR(1)/RR(3) 内侧
            mu_plant_4 = (case.split_outer_mu, case.split_inner_mu, case.split_outer_mu, case.split_inner_mu)
        else:
            mu_plant_4 = mu_init_4

        # 当前拍转向角（ISO：右转为负，CD 正增量对应 ISO 负增量）
        if abs(case.steer_ramp_delta_deg) > 1e-6:
            frac = min(1.0, max(0.0, t_brake / max(case.steer_ramp_duration_s, 1e-3)))
            delta_now = max(-0.55, min(0.55, delta_ss - math.radians(case.steer_ramp_delta_deg * frac)))
        else:
            delta_now = delta_ss

        fxs, fys, fzs, kappas, steers = eval_forces(u, v, r, omegas, delta_now, ax, ay, mu_plant_4, use_grade=True)
        beta = math.atan2(v, max(abs(u), 1.0)) if speed > 1.0 else 0.0

        # 控制器对 μ 的认知
        if case.mu_awareness == "aware":
            mu_ctrl_4 = mu_plant_4
            mu_ctrl_scalar = float(np.mean(mu_plant_4))
        else:
            mu_ctrl_4 = mu_init_4
            mu_ctrl_scalar = case.mu_init
        nom_cfg_now = replace(cfg, road_friction=mu_ctrl_scalar)

        inp = ControllerInput(
            feedback_source="truth", uses_ideal_tire_force_truth=True,
            u_mps=u, v_mps=v, speed_mps=speed, r_radps=r, beta_rad=beta,
            ax_mps2=ax, ay_mps2=ay, delta_rad=delta_now, mu_est=mu_ctrl_scalar,
            wheel_omega=tuple(float(x) for x in omegas),
            wheel_kappa=tuple(float(x) for x in kappas),
            wheel_fz=tuple(float(x) for x in fzs),
            wheel_fy=tuple(float(x) for x in fys),
            wheel_steer_rad=steers,
        )
        r_ref, _, _ = compute_2dof_reference(inp, nom_cfg_now, params)
        lever_arms = wheel_yaw_lever_arms_iso(nom_cfg_now, steers)

        if strategy in ("C", "C_cap", "D", "D_mu_aware", "D_ellipse"):
            mz_des, _, _, yaw_int = compute_dyc_desired_moment(inp, r_ref, yaw_int, prev_beta, FIXED_DT, params)
        else:
            mz_des = 0.0
        if strategy in ("B", "C", "C_cap", "D", "D_mu_aware", "D_ellipse"):
            u_abs_max, _, _ = abs_lim.step(inp.wheel_kappa, speed, mu_ctrl_scalar, FIXED_DT)
        else:
            u_abs_max = (1.0, 1.0, 1.0, 1.0)
        prev_beta = beta

        # 前馈附着上限：默认冻结基线用单标量各向同性摩擦圆；D_mu_aware 用分轮 μ 圆；D_ellipse 用各向异性椭圆
        if strategy == "D_mu_aware":
            d_grip, fx_rem = compute_anisotropic_ellipse_limits(
                inp.wheel_fz, inp.wheel_fy, mu_ctrl_4, nom_cfg_now,
                margin=params.coord_friction_margin, anisotropy_x_over_y=1.0,
            )
        elif strategy == "D_ellipse":
            d_grip, fx_rem = compute_anisotropic_ellipse_limits(
                inp.wheel_fz, inp.wheel_fy, mu_ctrl_4, nom_cfg_now,
                margin=params.coord_friction_margin, anisotropy_x_over_y=aniso_ratio,
            )
        else:
            d_grip, fx_rem = compute_friction_circle_limits(inp, nom_cfg_now, params)

        f_cap_arr = np.array(f_cap, dtype=float)
        f_abs_cap = np.array([u_abs_max[i] * f_cap[i] for i in range(4)], dtype=float)
        c_m = np.array(lever_arms, dtype=float)
        cos_d = np.array([math.cos(d) for d in steers], dtype=float)

        if strategy == "A":
            p_cmd = np.full(4, case.brake_demand)
        elif strategy == "B":
            p_cmd = np.array([min(case.brake_demand, u_abs_max[i]) for i in range(4)])
        elif strategy in ("C", "C_cap"):
            denom = float(c_m @ c_m)
            f_dyc = np.clip(case.brake_demand * f_cap_arr + (mz_des / max(denom, 1e-9)) * c_m, 0.0, f_cap_arr)
            f_up = np.minimum(f_abs_cap, fx_rem) if (strategy == "C_cap" and speed >= params.abs_min_speed_mps) else f_abs_cap
            f_cmd = np.minimum(f_dyc, f_up)
            p_cmd = np.clip(f_cmd / np.maximum(f_cap_arr, 1e-6), 0.0, 1.0)
        else:
            f_up = f_cap_arr.copy() if speed < params.abs_min_speed_mps else np.minimum(np.minimum(f_cap_arr, f_abs_cap), fx_rem)
            fb_des = float(case.brake_demand * np.sum(f_cap_arr * cos_d))
            f_base = np.minimum(case.brake_demand * f_cap_arr, f_up)
            mz_base = float(c_m @ f_base)
            mz_min = float(np.sum(np.where(c_m < 0.0, c_m * f_up, 0.0)))
            mz_max = float(np.sum(np.where(c_m > 0.0, c_m * f_up, 0.0)))
            mz_target = max(mz_min, min(mz_max, mz_base + mz_des))
            f_scale = max(float(np.sum(f_cap_arr)), 1000.0)
            m_scale = max(float(np.sum(f_cap_arr * np.abs(c_m))) * 0.5, 500.0)
            risk = min(1.0, abs(beta) / math.radians(6.0))
            w_m = params.weight_yaw + (params.weight_yaw_high_risk - params.weight_yaw) * risk
            a_b, b_b = cos_d / f_scale, fb_des / f_scale
            a_m, b_m = c_m / m_scale, mz_target / m_scale
            reg = (params.weight_util / 4.0) / (np.maximum(d_grip, 250.0) ** 2)
            H = 2.0 * (params.weight_brake * np.outer(a_b, a_b) + w_m * np.outer(a_m, a_m) + np.diag(reg))
            g_vec = -2.0 * (params.weight_brake * b_b * a_b + w_m * b_m * a_m)
            f_opt, _ = solve_box_qp_4(H, g_vec, np.zeros(4), f_up, x0=f_base)
            p_cmd = np.clip(f_opt / np.maximum(f_cap_arr, 1e-6), 0.0, 1.0)

        alpha_b = 1.0 - math.exp(-FIXED_DT / tau_b) if tau_b > 0 else 1.0
        pressures = pressures + alpha_b * (p_cmd - pressures)
        torques = pressures * t_max
        torque_hist.append(torques.copy())

        for _ in range(substeps):
            fxs, fys, fzs, kappas, steers = eval_forces(u, v, r, omegas, delta_now, ax, ay, mu_plant_4, use_grade=True)
            fx_body = sum(fxs[i] * math.cos(steers[i]) - fys[i] * math.sin(steers[i]) for i in range(4))
            fy_body = sum(fxs[i] * math.sin(steers[i]) + fys[i] * math.cos(steers[i]) for i in range(4))
            mz_body = sum(
                positions[i][0] * (fxs[i] * math.sin(steers[i]) + fys[i] * math.cos(steers[i]))
                - positions[i][1] * (fxs[i] * math.cos(steers[i]) - fys[i] * math.sin(steers[i]))
                for i in range(4)
            )
            # 下坡沿坡前推力 +g*sinθ
            ax = fx_body / m + G * sin_th
            ay = fy_body / m
            u_new = max(0.0, u + (ax + r * v) * sub_dt)
            v_new = v + (ay - r * u) * sub_dt
            r_new = r + (mz_body / iz) * sub_dt
            for i in range(4):
                t_b_eff = torques[i] if omegas[i] > 0.05 else min(torques[i], max(0.0, -r_w * fxs[i]))
                omegas[i] = max(0.0, omegas[i] + ((-t_b_eff - r_w * fxs[i]) / i_w) * sub_dt)
            dist += math.hypot(u, v) * sub_dt
            u, v, r = u_new, v_new, r_new

        t_brake += FIXED_DT
        spd_now = math.hypot(u, v)
        ts_t.append(t_brake)
        ts_r.append(r)
        ts_rref.append(r_ref)
        ts_beta.append(math.degrees(math.atan2(v, max(abs(u), 1.0))) if spd_now > 1.0 else 0.0)
        ts_fx.append(sum(-fxs[i] * math.cos(steers[i]) for i in range(4)))
        if spd_now >= 2.0:
            valid_betas.append(abs(math.degrees(math.atan2(v, max(abs(u), 1.0)))))
            yaw_errs.append(abs(r - r_ref))
            fx_acts.append(sum(-fxs[i] * math.cos(steers[i]) for i in range(4)))
            if max(max(0.0, -float(k)) for k in kappas) > 0.20:
                slip20_ticks += 1

    trq_rates = []
    for a_t, b_t in pairwise(torque_hist):
        trq_rates.extend(((b_t - a_t) / FIXED_DT) ** 2)

    valid_peak_beta = max(valid_betas) if valid_betas else 0.0
    return {
        "model": "M2_CarSimPac52_7DOF",
        "case_id": case.case_id,
        "category": case.category,
        "label_cn": case.label_cn,
        "strategy": strategy,
        "reason": reason,
        "outcome": "unstable" if valid_peak_beta >= 15.0 else reason,
        "onset_sha256": None,
        "physical_instability": bool(valid_peak_beta >= 15.0),
        "stopping_m": dist if reason == "stopped" else None,
        "braking_duration_s": t_brake,
        "valid_peak_beta_deg": valid_peak_beta,
        "yaw_rmse_radps": math.sqrt(sum(e * e for e in yaw_errs) / len(yaw_errs)) if yaw_errs else 0.0,
        "fx_actual_mean_N": float(np.mean(fx_acts)) if fx_acts else 0.0,
        "slip_over20_dur_s": slip20_ticks * FIXED_DT,
        "torque_rate_rms_nmps": math.sqrt(sum(trq_rates) / len(trq_rates)) if trq_rates else 0.0,
        "timeseries": {"t": ts_t, "r": ts_r, "r_ref": ts_rref, "beta_deg": ts_beta, "fx_N": ts_fx},
    }


# ---------------------------------------------------------------------------
# 四、可视化与汇总输出
# ---------------------------------------------------------------------------

def plot_summary(results: list[dict]) -> None:
    configure_matplotlib()

    # 图 1：双模型（M1 vs M2 CarSim）极端工况峰值侧偏角与横摆误差对比
    fig, axes = plt.subplots(2, 2, figsize=(15.5, 9.6))
    case_ids = [c.case_id for c in EXTREME_CASES]
    short_labels = [
        "E1 下坡10%湿", "E1 下坡12%干",
        "E2 骤降80盲", "E2 骤降80知", "E2 骤降60盲",
        "E3 外湿对开盲", "E3 外湿对开知", "E3 内湿对开盲",
        "E4 急收弯+5°", "E4 反打-6°",
    ]
    x = np.arange(len(case_ids))
    strats_m1 = ["A", "B", "C", "C_cap", "D"]
    strats_m2 = ["A", "B", "C", "D", "D_ellipse"]
    colors = {"A": "#94A3B8", "B": "#F59E0B", "C": "#DC2626", "C_cap": "#7C3AED", "D": "#0F766E", "D_ellipse": "#1D4ED8"}

    for row_i, (model_key, model_title, s_list) in enumerate([
        ("M1_CoastalDrive", "M1 CoastalDrive 3D", strats_m1),
        ("M2_CarSimPac52_7DOF", "M2 CarSim Pac5.2 7-DOF", strats_m2),
    ]):
        lookup = {(r["case_id"], r["strategy"]): r for r in results if r["model"] == model_key}
        w = 0.16
        # 左图：峰值有效侧偏角 |β|
        ax = axes[row_i, 0]
        for si, st in enumerate(s_list):
            vals = [min(45.0, (lookup.get((cid, st)) or {}).get("valid_peak_beta_deg") or 0.0) for cid in case_ids]
            ax.bar(x + (si - (len(s_list) - 1) / 2) * w, vals, w, label=st, color=colors[st], alpha=0.90)
        ax.axhline(15.0, color="#DC2626", ls="--", lw=1.3, label="失稳红线 15°")
        ax.set_title(f"{model_title}：极端工况有效峰值侧偏角 |β|（截断于 45°）", fontsize=11.5, fontweight="bold")
        ax.set_ylabel("|β| peak (deg)")
        ax.set_xticks(x)
        ax.set_xticklabels(short_labels, rotation=28, ha="right", fontsize=8.8)
        ax.grid(axis="y", alpha=0.25)
        ax.legend(ncol=3, fontsize=8.5, frameon=False)

        # 右图：横摆角速度跟踪 RMSE（仅 B/C/C_cap/D/D_ellipse，避免 A 爆炸拉飞纵轴）
        ax2 = axes[row_i, 1]
        s_ctrl = [s for s in s_list if s != "A"]
        w2 = 0.19
        for si, st in enumerate(s_ctrl):
            vals = [(lookup.get((cid, st)) or {}).get("yaw_rmse_radps") or 0.0 for cid in case_ids]
            ax2.bar(x + (si - (len(s_ctrl) - 1) / 2) * w2, vals, w2, label=st, color=colors[st], alpha=0.90)
        ax2.set_title(f"{model_title}：极端工况横摆角速度跟踪误差 RMSE", fontsize=11.5, fontweight="bold")
        ax2.set_ylabel("Yaw Rate RMSE (rad/s)")
        ax2.set_xticks(x)
        ax2.set_xticklabels(short_labels, rotation=28, ha="right", fontsize=8.8)
        ax2.grid(axis="y", alpha=0.25)
        ax2.legend(ncol=4, fontsize=8.8, frameon=False)

    plt.tight_layout()
    fig.savefig(OUT_DIR / "01_extreme_dual_model_overview.png", dpi=150)
    plt.close(fig)

    # 图 2：CarSim M2 上 C vs D（正圆）vs D_ellipse（各向异性椭圆）停距与横摆权衡对比
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(14.5, 5.2))
    m2_lkp = {(r["case_id"], r["strategy"]): r for r in results if r["model"] == "M2_CarSimPac52_7DOF"}
    d_dist_circle, d_dist_ell = [], []
    d_yaw_circle, d_yaw_ell = [], []
    for cid in case_ids:
        rc, rd, rde = m2_lkp[(cid, "C")], m2_lkp[(cid, "D")], m2_lkp[(cid, "D_ellipse")]
        if rc["stopping_m"] and rd["stopping_m"] and rde["stopping_m"]:
            d_dist_circle.append(rd["stopping_m"] - rc["stopping_m"])
            d_dist_ell.append(rde["stopping_m"] - rc["stopping_m"])
        else:
            d_dist_circle.append(0.0)
            d_dist_ell.append(0.0)
        d_yaw_circle.append(100.0 * (rd["yaw_rmse_radps"] - rc["yaw_rmse_radps"]) / max(rc["yaw_rmse_radps"], 1e-6))
        d_yaw_ell.append(100.0 * (rde["yaw_rmse_radps"] - rc["yaw_rmse_radps"]) / max(rc["yaw_rmse_radps"], 1e-6))

    ax1.bar(x - 0.19, d_dist_circle, 0.36, label="D（正圆）相对 C 停距变化", color="#0F766E")
    ax1.bar(x + 0.19, d_dist_ell, 0.36, label="D_ellipse（各向异性椭圆）相对 C", color="#1D4ED8")
    ax1.axhline(0.0, color="#334155", lw=1.0)
    ax1.set_title("M2 CarSim 非圆胎：椭圆上限对停距代价的改善（负值为更短）", fontsize=11.0, fontweight="bold")
    ax1.set_ylabel("Δ 停车距离 (m)")
    ax1.set_xticks(x)
    ax1.set_xticklabels(short_labels, rotation=28, ha="right", fontsize=8.8)
    ax1.grid(axis="y", alpha=0.25)
    ax1.legend(frameon=False)

    ax2.bar(x - 0.19, d_yaw_circle, 0.36, label="D（正圆）相对 C 横摆误差变化", color="#0F766E")
    ax2.bar(x + 0.19, d_yaw_ell, 0.36, label="D_ellipse（各向异性椭圆）相对 C", color="#1D4ED8")
    ax2.axhline(0.0, color="#334155", lw=1.0)
    ax2.set_title("M2 CarSim 非圆胎：横摆跟踪 RMSE 相对 C 变化（负值为更优）", fontsize=11.0, fontweight="bold")
    ax2.set_ylabel("Δ Yaw RMSE (%)")
    ax2.set_xticks(x)
    ax2.set_xticklabels(short_labels, rotation=28, ha="right", fontsize=8.8)
    ax2.grid(axis="y", alpha=0.25)
    ax2.legend(frameon=False)

    plt.tight_layout()
    fig.savefig(OUT_DIR / "02_carsim_ellipse_vs_circle.png", dpi=150)
    plt.close(fig)

    # 图 3：4 个最具代表性极端场景的 M1 实时时序（下坡12%、附着骤降、外侧踩水对开、反打避险）
    rep_ids = ["E1_downhill_12_dry", "E2_mudrop_80_blind", "E3_split_outer_wet_blind", "E4_evade_counter"]
    fig, axes = plt.subplots(2, 4, figsize=(16.5, 7.6))
    m1_lkp = {(r["case_id"], r["strategy"]): r for r in results if r["model"] == "M1_CoastalDrive"}
    for ci, cid in enumerate(rep_ids):
        case_obj = next(c for c in EXTREME_CASES if c.case_id == cid)
        ax_r, ax_b = axes[0, ci], axes[1, ci]
        for st, lw, ls in [("A", 1.2, ":"), ("B", 1.5, "--"), ("C", 1.8, "-."), ("D", 2.2, "-")]:
            rec = m1_lkp.get((cid, st))
            if not rec or not rec["timeseries"]["t"]:
                continue
            ts = rec["timeseries"]
            ax_r.plot(ts["t"], ts["r"], label=st, color=colors[st], lw=lw, ls=ls)
            ax_b.plot(ts["t"], ts["beta_deg"], label=st, color=colors[st], lw=lw, ls=ls)
        rec_d = m1_lkp.get((cid, "D"))
        if rec_d and rec_d["timeseries"]["t"]:
            ax_r.plot(rec_d["timeseries"]["t"], rec_d["timeseries"]["r_ref"], color="#111827", lw=1.2, ls=":", label="r_ref")
        ax_r.set_title(case_obj.label_cn, fontsize=9.8, fontweight="bold")
        ax_r.set_ylabel("Yaw rate (rad/s)" if ci == 0 else "")
        ax_r.grid(alpha=0.25)
        ax_b.axhline(15.0, color="#DC2626", ls="--", lw=0.9)
        ax_b.axhline(-15.0, color="#DC2626", ls="--", lw=0.9)
        ax_b.set_xlabel("Brake time (s)")
        ax_b.set_ylabel("Sideslip β (deg)" if ci == 0 else "")
        ax_b.grid(alpha=0.25)
        if ci == 0:
            ax_r.legend(fontsize=8.2, frameon=False)
    plt.tight_layout()
    fig.savefig(OUT_DIR / "03_extreme_timeseries_m1.png", dpi=150)
    plt.close(fig)


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    params = ControllerParams()  # 严格冻结 course-ctrl-v3.0
    pac52 = parse_carsim_pac52(CARSIM_DATA / "Tires" / "Pacejka52" / "Pac52_101.par")

    all_rows: list[dict] = []
    for case in EXTREME_CASES:
        m1_strats = ["A", "B", "C", "C_cap", "D"]
        if case.category == "E3_split_mu" and case.mu_awareness == "aware":
            m1_strats.append("D_mu_aware")
        print(f"\n=== [{case.case_id}] {case.label_cn} ===")
        sha_set = set()
        for st in m1_strats:
            rec = run_m1_extreme(case, st, params)
            if rec["onset_sha256"]:
                sha_set.add(rec["onset_sha256"])
            all_rows.append(rec)
            sd = f"{rec['stopping_m']:.2f}m" if rec["stopping_m"] is not None else "N/A"
            print(
                f"  M1 {st:10s} | {rec['reason']:10s} | instab={rec['physical_instability']!s:5s} | "
                f"|β|={rec['valid_peak_beta_deg']:6.2f}° | r_rmse={rec['yaw_rmse_radps']:.4f} | stop={sd}"
            )
        if len(sha_set) > 1:
            print(f"  [WARN] M1 onset SHA256 mismatch: {sha_set}")

        m2_strats = ["A", "B", "C", "C_cap", "D", "D_ellipse"]
        if case.category == "E3_split_mu" and case.mu_awareness == "aware":
            m2_strats.append("D_mu_aware")
        for st in m2_strats:
            rec = run_m2_carsim_extreme(case, st, pac52, params)
            all_rows.append(rec)
            sd = f"{rec['stopping_m']:.2f}m" if rec["stopping_m"] is not None else "N/A"
            print(
                f"  M2 {st:10s} | {rec['reason']:10s} | instab={rec['physical_instability']!s:5s} | "
                f"|β|={rec['valid_peak_beta_deg']:6.2f}° | r_rmse={rec['yaw_rmse_radps']:.4f} | stop={sd}"
            )

    # 保存无时序精简摘要 JSON & CSV
    slim = [{k: v for k, v in r.items() if k != "timeseries"} for r in all_rows]
    (OUT_DIR / "p3_ext_summary.json").write_text(json.dumps(slim, indent=2, ensure_ascii=False), encoding="utf-8")
    fieldnames = [
        "model", "case_id", "category", "label_cn", "strategy", "reason", "outcome",
        "physical_instability", "stopping_m", "braking_duration_s",
        "valid_peak_beta_deg", "yaw_rmse_radps", "fx_actual_mean_N",
        "slip_over20_dur_s", "torque_rate_rms_nmps",
    ]
    with (OUT_DIR / "p3_ext_summary.csv").open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=fieldnames, extrasaction="ignore")
        w.writeheader()
        w.writerows(slim)

    plot_summary(all_rows)
    print(f"\nDONE! Saved {len(all_rows)} runs & 3 plots to {OUT_DIR}")


if __name__ == "__main__":
    main()
