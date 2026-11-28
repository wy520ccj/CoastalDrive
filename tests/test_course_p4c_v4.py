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

    # 真实甩尾高风险状态（β=10.5°）：保底走廊自动收紧回 0，回到严格摩擦椭圆护栏
    inp_risk = replace(inp_stable, beta_rad=math.radians(10.5))
    _, _, fx_ell_r, fx_soft_r, risk_high = compute_anisotropic_soft_ellipse_limits(
        inp_risk, cfg_p52, V4_CONTROLLER_PARAMS, yaw_err_radps=0.35
    )
    assert risk_high == pytest.approx(1.0)
    assert np.allclose(fx_soft_r, fx_ell_r, atol=1e-9)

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
