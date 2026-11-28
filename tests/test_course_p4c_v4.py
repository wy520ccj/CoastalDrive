"""课程 P4-C：v4.0 软约束各向异性协调控制器单元测试与 v3.0 冻结回归核查。"""

import math
from dataclasses import replace

import numpy as np
import pytest

from chassis_controllers import (
    CONTROLLER_VERSION,
    CONTROLLER_VERSION_V4,
    DEFAULT_CONTROLLER_PARAMS,
    V4_CONTROLLER_PARAMS,
    ABSSlipLimiter,
    ControllerInput,
    allocate_coordinated_d,
    compute_anisotropic_soft_ellipse_limits,
    compute_dyc_desired_moment,
    extract_controller_input,
    make_course_controller,
    solve_box_qp_4,
    solve_soft_box_qp_4,
    wheel_brake_capacities,
    wheel_yaw_lever_arms_iso,
)
from lab_experiment import LabExperiment, LabOptions
from lab_state_estimator import LabStateEstimate
from vehicle_designs import vehicle_design


def test_soft_box_qp_matches_hard_qp_and_satisfies_kkt():
    H = np.array([
        [4.0, 0.8, 0.4, 0.2],
        [0.8, 3.5, 0.2, 0.4],
        [0.4, 0.2, 2.5, 0.3],
        [0.2, 0.4, 0.3, 2.2],
    ])
    g = np.array([-12000.0, -9000.0, -6000.0, -5000.0])
    lo = np.zeros(4)
    hi = np.array([4000.0, 4000.0, 3000.0, 3000.0])

    # 1. 当 soft_limit >= hi 时，与原 solve_box_qp_4 严格一致
    x_hard, kkt_h = solve_box_qp_4(H, g, lo, hi)
    x_soft_eq, kkt_se = solve_soft_box_qp_4(H, g, lo, hi, hi.copy(), np.full(4, 5.0))
    assert kkt_h < 1e-8 and kkt_se < 1e-8
    assert np.allclose(x_soft_eq, x_hard, atol=1e-6)

    # 2. 当 soft_limit < hi 时，解严格落在 [soft_limit, hi] 之间且随惩罚增大向 soft_limit 收紧
    soft_lim = np.array([1000.0, 1000.0, 800.0, 800.0])
    x_mild, kkt_m = solve_soft_box_qp_4(H, g, lo, hi, soft_lim, np.full(4, 0.5))
    x_strict, kkt_s = solve_soft_box_qp_4(H, g, lo, hi, soft_lim, np.full(4, 50.0))
    assert kkt_m < 1e-8 and kkt_s < 1e-8
    assert np.all(x_mild >= x_strict - 1e-6)
    assert float(np.sum(x_mild)) > float(np.sum(x_strict))


def test_v4_soft_ellipse_prevents_zero_floor_when_stable_and_tightens_under_risk():
    cfg_p52 = replace(vehicle_design("reference-rwd").config, tire_model="pacejka52")
    # 极端急打避险：瞬时 |Fy| 贴近甚至略超侧向峰值 Dy，但车身尚未失稳（β=2.5°, yaw_err=0.05）
    inp_stable = ControllerInput(
        feedback_source="truth", uses_ideal_tire_force_truth=True,
        u_mps=18.0, v_mps=-0.8, speed_mps=18.02, r_radps=-0.25, beta_rad=math.radians(2.5),
        ax_mps2=-5.0, ay_mps2=-6.0, delta_rad=-0.12, mu_est=0.70,
        wheel_omega=(52.0,) * 4, wheel_kappa=(-0.03,) * 4,
        wheel_fz=(4500.0, 2200.0, 3200.0, 1800.0),
        wheel_fy=(3200.0, 1600.0, 2300.0, 1300.0),
        wheel_steer_rad=(-0.12, -0.12, 0.0, 0.0),
        wheel_mu=(0.70,) * 4,
    )
    dx, dy, fx_ell, fx_soft, risk_low = compute_anisotropic_soft_ellipse_limits(
        inp_stable, cfg_p52, V4_CONTROLLER_PARAMS, yaw_err_radps=0.05
    )
    assert risk_low == pytest.approx(0.0)
    assert np.all(dx > dy)  # Pacejka 5.2 非圆各向异性 μx > μy
    assert np.all(fx_ell < 500.0)  # 硬截断几乎归零
    assert np.all(fx_soft >= 0.50 * 0.98 * dx)  # 软约束保底走廊保持充足制动力空间

    # 真实甩尾高风险状态（β=10.5°）：保底走廊收紧至硬保险下限 soft_floor_min_ratio，而非归零死锁
    inp_risk = replace(inp_stable, beta_rad=math.radians(10.5))
    dx_r, _, fx_ell_r, fx_soft_r, risk_high = compute_anisotropic_soft_ellipse_limits(
        inp_risk, cfg_p52, V4_CONTROLLER_PARAMS, yaw_err_radps=0.35
    )
    assert risk_high == pytest.approx(1.0)
    expected_floor_r = np.maximum(
        fx_ell_r,
        V4_CONTROLLER_PARAMS.soft_floor_min_ratio * V4_CONTROLLER_PARAMS.coord_friction_margin * dx_r,
    )
    assert np.allclose(fx_soft_r, expected_floor_r, atol=1e-9)
    assert np.all(fx_soft_r > 0.0)

    # 低激励死区检验：|yaw_err| < 0.0015 且 |beta| < 1.5° 时 v4.0 输出零附加力矩，v3.0 保持原值
    inp_low = replace(inp_stable, beta_rad=math.radians(0.6), r_radps=-0.15)
    mz_v4, _, _, _ = compute_dyc_desired_moment(inp_low, -0.151, 0.0, inp_low.beta_rad, 1.0 / 120.0, V4_CONTROLLER_PARAMS)
    mz_v3, _, _, _ = compute_dyc_desired_moment(inp_low, -0.151, 0.0, inp_low.beta_rad, 1.0 / 120.0, DEFAULT_CONTROLLER_PARAMS)
    assert mz_v4 == pytest.approx(0.0)
    assert abs(mz_v3) > 2.0


def test_per_wheel_abs_and_observer_input_adapter():
    # 分轮 μ_i 驱动 ABS：低附着左轮（0.25）先触发泄压，高附着右轮（0.85）保持满压
    abs_lim = ABSSlipLimiter(V4_CONTROLLER_PARAMS)
    caps, act, _ = abs_lim.step((-0.10, -0.10, -0.10, -0.10), 18.0, (0.25, 0.85, 0.25, 0.85), 1.0 / 120.0)
    assert act[0] is True and act[2] is True
    assert act[1] is False and act[3] is False
    assert caps[0] < caps[1]

    # observer 反馈源严格读取 LabStateEstimate 且不标记为理想真值
    cfg = vehicle_design("reference-rwd").config
    run = LabExperiment(LabOptions(maneuver="braking", speed_kph=40.0, duration=0.1))
    try:
        est = LabStateEstimate(
            u_mps=11.0, v_mps=0.1, speed_mps=11.0005, r_radps=0.05, beta_rad=0.009,
            ax_mps2=-5.0, ay_mps2=1.0,
            wheel_fz_N=(3500.0, 3500.0, 2400.0, 2400.0),
            wheel_fx_dyn_N=(-1800.0, -1800.0, -1200.0, -1200.0),
            wheel_fy_N=(300.0, 300.0, 200.0, 200.0),
            wheel_kappa=(-0.05, -0.05, -0.04, -0.04),
            wheel_alpha_rad=(0.02, 0.02, 0.01, 0.01),
            mu_wheels=(0.25, 0.85, 0.25, 0.85), mu_mean=0.55,
            wheel_observability=(1.0, 1.0, 1.0, 1.0),
            wheel_omega_radps=(31.0, 31.0, 31.0, 31.0),
            wheel_steer_rad=(0.02, 0.02, 0.0, 0.0), delta_rad=0.02,
        )
        inp = extract_controller_input(run.snapshots[0], cfg, feedback_source="observer", estimate=est)
        assert inp.feedback_source == "observer"
        assert inp.uses_ideal_tire_force_truth is False
        assert inp.wheel_mu == (0.25, 0.85, 0.25, 0.85)
        assert inp.mu_est == pytest.approx(0.55)
    finally:
        run.close()


def test_v3_frozen_default_and_v4_version_tag():
    c3 = make_course_controller("D")
    c4 = make_course_controller("D", version="v4.0")
    assert c3.controller_version == CONTROLLER_VERSION
    assert c4.controller_version == CONTROLLER_VERSION_V4
    assert c3.params.constraint_form == "circle_hard"
    assert c4.params.constraint_form == "ellipse_soft"

    # 验证 allocate_coordinated_d 在 v4.0 稳定高侧向时分配制动力显著大于 v3.0 零底截断
    cfg_p52 = replace(vehicle_design("reference-rwd").config, tire_model="pacejka52")
    inp = ControllerInput(
        feedback_source="truth", uses_ideal_tire_force_truth=True,
        u_mps=18.0, v_mps=-0.8, speed_mps=18.02, r_radps=-0.25, beta_rad=math.radians(2.2),
        ax_mps2=-4.0, ay_mps2=-6.0, delta_rad=-0.12, mu_est=0.70,
        wheel_omega=(52.0,) * 4, wheel_kappa=(-0.03,) * 4,
        wheel_fz=(4500.0, 2200.0, 3200.0, 1800.0),
        wheel_fy=(3100.0, 1550.0, 2250.0, 1280.0),
        wheel_steer_rad=(-0.12, -0.12, 0.0, 0.0),
        wheel_mu=(0.70,) * 4,
    )
    f_cap = wheel_brake_capacities(cfg_p52)
    arms = wheel_yaw_lever_arms_iso(cfg_p52, inp.wheel_steer_rad)
    a3 = allocate_coordinated_d(1.0, 300.0, inp, cfg_p52, f_cap, arms, (1.0,) * 4, DEFAULT_CONTROLLER_PARAMS)
    a4 = allocate_coordinated_d(1.0, 300.0, inp, cfg_p52, f_cap, arms, (1.0,) * 4, V4_CONTROLLER_PARAMS, yaw_err_radps=0.05)
    assert sum(a4["f_cmd"]) > sum(a3["f_cmd"]) * 2.0


@pytest.mark.parametrize("fb_source", ("truth", "blind", "observer"))
@pytest.mark.parametrize("ctrl_ver", ("v3.0", "v4.0"))
def test_lab_experiment_native_three_orthogonal_switches(fb_source, ctrl_ver):
    """验证 LabExperiment 原生支持 feedback_source / controller_version / tire_model 三正交开关。"""
    tm = "pacejka52" if ctrl_ver == "v4.0" else "isotropic_circle"
    run = LabExperiment(LabOptions(
        maneuver="braking",
        speed_kph=45.0,
        friction=0.70,
        duration=0.30,
        controller_mode="course_D",
        controller_version=ctrl_ver,
        feedback_source=fb_source,
        tire_model=tm,
    ))
    try:
        assert run.config.tire_model == tm
        assert run.controller.controller_version == (CONTROLLER_VERSION_V4 if ctrl_ver == "v4.0" else CONTROLLER_VERSION)
        if fb_source == "observer":
            assert run.lab_estimator is not None
            assert run.lab_sensor_model is not None
            # 确认观测器内部刻意使用 isotropic_circle 标称配置（与 Pac5.2 被控对象失配）
            assert run.lab_estimator.cfg.tire_model == "isotropic_circle"
        while not run.done:
            run.step()
        assert run.error is None
        last_telem = run.controller_trace[-1]
        assert last_telem is not None
        assert last_telem["feedback_source"] == fb_source
        assert last_telem["controller_version"] == (CONTROLLER_VERSION_V4 if ctrl_ver == "v4.0" else CONTROLLER_VERSION)
        if fb_source == "observer":
            assert last_telem["uses_ideal_tire_force_truth"] is False
            assert "est_mu_fl" in last_telem
    finally:
        run.close()


def test_v4_observer_anisotropy_alignment_high_risk_floor_and_low_speed_stop():
    """验证 P4-C.6 定点修复：观测器 Fy 各向异性口径对齐、高风险非零保险下限、低速临停不衰减对开 mz_base。"""
    cfg_p52 = replace(vehicle_design("reference-rwd").config, tire_model="pacejka52")
    cfg_iso = replace(vehicle_design("reference-rwd").config, tire_model="isotropic_circle")

    # 1. 观测器各向同性 Fy 与 Pac5.2 各向异性 Dy 口径对齐
    # 构造各向同性饱和侧向力 Fy = 0.96 * d_mean（介于 0.98*Dy 与 0.98*d_mean 之间）
    base_inp = ControllerInput(
        feedback_source="truth", uses_ideal_tire_force_truth=True,
        u_mps=16.0, v_mps=-1.2, speed_mps=16.04, r_radps=-0.22, beta_rad=math.radians(4.3),
        ax_mps2=-2.0, ay_mps2=-3.0, delta_rad=-0.10, mu_est=0.30,
        wheel_omega=(45.0,) * 4, wheel_kappa=(-0.02,) * 4,
        wheel_fz=(4000.0, 2500.0, 3000.0, 2000.0),
        wheel_fy=(0.0, 0.0, 0.0, 0.0),
        wheel_steer_rad=(-0.10, -0.10, 0.0, 0.0),
        wheel_mu=(0.30,) * 4,
    )
    dx_ref, dy_ref, _, _, _ = compute_anisotropic_soft_ellipse_limits(base_inp, cfg_p52, V4_CONTROLLER_PARAMS)
    fy_iso_sat = tuple(float(0.96 * 0.5 * (dx_ref[i] + dy_ref[i])) for i in range(4))
    inp_obs = replace(base_inp, feedback_source="observer", uses_ideal_tire_force_truth=False, wheel_fy=fy_iso_sat)
    inp_truth = replace(base_inp, feedback_source="truth", uses_ideal_tire_force_truth=True, wheel_fy=fy_iso_sat)
    _, _, fx_ell_obs, _, _ = compute_anisotropic_soft_ellipse_limits(inp_obs, cfg_p52, V4_CONTROLLER_PARAMS)
    _, _, fx_ell_truth, _, _ = compute_anisotropic_soft_ellipse_limits(inp_truth, cfg_p52, V4_CONTROLLER_PARAMS)
    # 未对齐时 |Fy| > 0.98 * Dy 导致 fx_ell_truth 归零，对齐后 observer 保留非零剩余纵向包络
    assert np.all(fx_ell_truth == 0.0)
    assert np.all(fx_ell_obs > 0.0)

    # 各向同性胎（Dx == Dy）时对齐系数自动退化为 1.0，与 truth 严格一致
    _, _, fx_ell_iso_obs, _, _ = compute_anisotropic_soft_ellipse_limits(inp_obs, cfg_iso, V4_CONTROLLER_PARAMS)
    _, _, fx_ell_iso_truth, _, _ = compute_anisotropic_soft_ellipse_limits(inp_truth, cfg_iso, V4_CONTROLLER_PARAMS)
    assert np.allclose(fx_ell_iso_obs, fx_ell_iso_truth, atol=1e-9)

    # 2. 高风险区（risk_stab = 1.0 且 fx_ell = 0）仍保留非零制动力分配，防止全零死锁
    inp_deadlock = replace(inp_truth, beta_rad=math.radians(10.0))
    f_cap = wheel_brake_capacities(cfg_p52)
    arms = wheel_yaw_lever_arms_iso(cfg_p52, inp_deadlock.wheel_steer_rad)
    alloc_hi = allocate_coordinated_d(
        1.0, 400.0, inp_deadlock, cfg_p52, f_cap, arms, (1.0,) * 4, V4_CONTROLLER_PARAMS, yaw_err_radps=0.35
    )
    assert sum(alloc_hi["f_cmd"]) > 500.0

    # 3. 低速临停（speed < abs_min_speed_mps=1.5）对开路面不再衰减 mz_base，四轮满额可靠刹停
    inp_split_low = ControllerInput(
        feedback_source="observer", uses_ideal_tire_force_truth=False,
        u_mps=1.2, v_mps=0.0, speed_mps=1.2, r_radps=-0.01, beta_rad=0.0,
        ax_mps2=-0.5, ay_mps2=-0.1, delta_rad=-0.08, mu_est=0.55,
        wheel_omega=(3.5,) * 4, wheel_kappa=(0.0,) * 4,
        wheel_fz=(3600.0, 3400.0, 2500.0, 2400.0),
        wheel_fy=(50.0, 40.0, 30.0, 20.0),
        wheel_steer_rad=(-0.08, -0.08, 0.0, 0.0),
        wheel_mu=(0.85, 0.25, 0.85, 0.25),
    )
    arms_low = wheel_yaw_lever_arms_iso(cfg_p52, inp_split_low.wheel_steer_rad)
    alloc_low = allocate_coordinated_d(
        1.0, 0.0, inp_split_low, cfg_p52, f_cap, arms_low, (1.0,) * 4, V4_CONTROLLER_PARAMS
    )
    mz_raw_expected = float(np.array(arms_low, dtype=float) @ np.array(f_cap, dtype=float))
    assert alloc_low["mz_base_nm"] == pytest.approx(mz_raw_expected, abs=1e-6)
    assert all(p >= 0.70 for p in alloc_low["pressures"])
    # 对比高于 abs_min_speed_mps 时仍对对开路面 mz_base 实施平滑抑制
    inp_split_hi = replace(inp_split_low, u_mps=15.0, speed_mps=15.0, r_radps=-0.20)
    alloc_split_hi = allocate_coordinated_d(
        1.0, 0.0, inp_split_hi, cfg_p52, f_cap, arms_low, (1.0,) * 4, V4_CONTROLLER_PARAMS
    )
    mz_raw_hi = float(np.array(arms_low, dtype=float) @ np.array(alloc_split_hi["f_upper"], dtype=float))
    assert abs(alloc_split_hi["mz_base_nm"]) < abs(mz_raw_hi) * 0.90
