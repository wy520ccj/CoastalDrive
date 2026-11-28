"""课程 P4-A：M1 标准 Pacejka 5.2 非圆轮胎开关与兼容性单元测试。"""

import math
from dataclasses import replace

import pytest

from chassis_controllers import make_course_controller
from lab_experiment import LAB_DEFAULT_TIRE_MODEL, LabExperiment, LabOptions
from tire_forces import tire_force
from tire_pacejka52 import (
    PAC52_ANISOTROPY_RATIO,
    PAC52_NOMINAL_MU,
    pacejka52_combined,
    pacejka52_contact_force,
    pacejka52_contact_jacobian,
    pacejka52_peak_limits,
    pacejka52_stiffness,
)
from tire_properties import tire_grip, tire_grip_xy, tire_stiffness
from vehicle_config import VehicleConfig
from vehicle_designs import vehicle_design
from vehicle_parameters import config_from_document, grouped_parameters


def test_tire_model_config_defaults_and_backward_compatible_serialization():
    cfg = VehicleConfig()
    assert cfg.tire_model == "isotropic_circle"
    assert LAB_DEFAULT_TIRE_MODEL == "pacejka52"

    # 新字段正确归入 tires 分区并可双向往返
    cfg_p52 = replace(cfg, tire_model="pacejka52")
    groups = grouped_parameters(cfg_p52)
    assert groups["tires"]["tire_model"] == "pacejka52"
    restored = config_from_document({"schema": "vehicle-engineering-v1", "parameters": groups}, cfg)
    assert restored.tire_model == "pacejka52"

    # 旧工程文件缺 tire_model 时自动保持 isotropic_circle
    legacy_groups = {k: dict(v) for k, v in groups.items()}
    legacy_groups["tires"].pop("tire_model")
    restored_legacy = config_from_document({"schema": "vehicle-engineering-v1", "parameters": legacy_groups}, cfg_p52)
    assert restored_legacy.tire_model == "isotropic_circle"

    with pytest.raises(ValueError, match="未知轮胎模型"):
        VehicleConfig(tire_model="invalid_tire")
    with pytest.raises(ValueError, match="未知试验轮胎模型"):
        LabOptions(tire_model="invalid_tire")


def test_pacejka52_anisotropy_stiffness_and_lock_drop():
    cfg_p52 = replace(vehicle_design("reference-rwd").config, tire_model="pacejka52")
    fz0 = 4100.0
    mu = PAC52_NOMINAL_MU

    dx, dy = pacejka52_peak_limits(fz0, mu)
    assert dx / dy == pytest.approx(PAC52_ANISOTROPY_RATIO, rel=1e-9)
    assert tire_grip_xy(fz0, mu, cfg_p52) == pytest.approx((dx, dy), rel=1e-12)
    assert tire_grip(fz0, mu, cfg_p52) == pytest.approx(0.5 * (dx + dy), rel=1e-12)

    # 奇对称性
    fx_pos, _ = tire_force(0.12, 0.0, fz0, mu, cfg_p52)
    fx_neg, _ = tire_force(-0.12, 0.0, fz0, mu, cfg_p52)
    assert fx_pos == pytest.approx(-fx_neg, abs=1e-9)
    _, fy_pos = tire_force(0.0, math.radians(6.0), fz0, mu, cfg_p52)
    _, fy_neg = tire_force(0.0, math.radians(-6.0), fz0, mu, cfg_p52)
    assert fy_pos == pytest.approx(-fy_neg, abs=1e-9)
    assert fy_pos < 0.0  # 正侧偏角产生负恢复力

    # 零滑移刚度与小扰动导数一致
    kx, ky = tire_stiffness(fz0, cfg_p52)
    assert (kx, ky) == pytest.approx(pacejka52_stiffness(fz0), rel=1e-12)
    h = 1e-5
    kx_num = (pacejka52_combined(h, 0.0, fz0, mu)[0] - pacejka52_combined(-h, 0.0, fz0, mu)[0]) / (2 * h)
    ky_num = -(pacejka52_combined(0.0, h, fz0, mu)[1] - pacejka52_combined(0.0, -h, fz0, mu)[1]) / (2 * h)
    assert kx_num == pytest.approx(kx, rel=1e-3)
    assert ky_num == pytest.approx(ky, rel=1e-3)

    # 抱死（κ=-1）较峰值明显掉力（约 -25%）
    fx_peak = max(tire_force(k / 100.0, 0.0, fz0, mu, cfg_p52)[0] for k in range(1, 40))
    fx_lock = abs(tire_force(-1.0, 0.0, fz0, mu, cfg_p52)[0])
    assert 0.65 < fx_lock / fx_peak < 0.82


def test_pacejka52_contact_jacobian_matches_finite_difference():
    force = (-1800.0, -950.0)
    prev = (-0.01, -0.005)
    slip = (-2.4, 1.3)
    slip_jac = ((-0.0012, 0.0001), (0.0001, -0.0009))
    denom = 18.0
    denom_grad = (0.0003, -0.0001)
    dt, k_c, c_c = 1.0 / 240.0, 150000.0, 1000.0
    load, mu = 3800.0, 0.85

    jac = pacejka52_contact_jacobian(
        force, prev, slip, slip_jac, denom, denom_grad, True, load, mu, dt, k_c, c_c
    )
    eps = 1e-2
    for j in range(2):
        df = (eps, 0.0) if j == 0 else (0.0, eps)
        f_p = (force[0] + df[0], force[1] + df[1])
        f_m = (force[0] - df[0], force[1] - df[1])
        s_p = (slip[0] + slip_jac[0][j] * eps, slip[1] + slip_jac[1][j] * eps)
        s_m = (slip[0] - slip_jac[0][j] * eps, slip[1] - slip_jac[1][j] * eps)
        d_p = denom + denom_grad[j] * eps
        d_m = denom - denom_grad[j] * eps
        t_p = pacejka52_contact_force(f_p, prev, s_p, d_p, True, load, mu, dt, k_c, c_c)[0]
        t_m = pacejka52_contact_force(f_m, prev, s_m, d_m, True, load, mu, dt, k_c, c_c)[0]
        assert jac[0][j] == pytest.approx((t_p[0] - t_m[0]) / (2 * eps), rel=1e-4, abs=1e-5)
        assert jac[1][j] == pytest.approx((t_p[1] - t_m[1]) / (2 * eps), rel=1e-4, abs=1e-5)


def test_m1_pacejka52_straight_and_cornering_braking_converge():
    run_s = LabExperiment(LabOptions(
        maneuver="braking", speed_kph=60.0, friction=0.6, duration=8.0,
        abs_enabled=True, esc_enabled=False, tire_model="pacejka52",
    ))
    try:
        while not run_s.done:
            run_s.step()
        assert run_s.reason == "stopped"
        assert run_s.error is None
    finally:
        run_s.close()

    run_c = LabExperiment(
        LabOptions(
            maneuver="steady_cornering_braking", speed_kph=60.0, radius_m=80.0, friction=0.6,
            duration=10.0, abs_enabled=False, esc_enabled=False, tire_model="pacejka52",
        ),
        controller=make_course_controller("D"),
    )
    try:
        while not run_c.done:
            run_c.step()
        assert run_c.reason == "stopped"
        assert run_c.error is None
    finally:
        run_c.close()
