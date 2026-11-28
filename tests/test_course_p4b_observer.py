"""课程 P4-B：文献级非线性状态与分轮附着观测器单元测试（含反作弊与边界检验）。"""

import math

import numpy as np
import pytest

from lab_state_estimator import (
    AutomotiveSensorConfig,
    AutomotiveSensorModel,
    LabEstimatorParams,
    LabStateEstimator,
    SensorMeasurement,
    dugoff_combined_forces,
    dugoff_invert_mu,
)
from vehicle_designs import vehicle_design


def test_dugoff_model_smooth_at_lockup_and_invertible_in_saturation():
    fz, mu, cx, cy = 3500.0, 0.65, 65000.0, 52000.0
    # 抱死 κ=-1 无除零奇异且趋近 -mu*Fz
    fx_lock, fy_lock, sat_lock = dugoff_combined_forces(-1.0, 0.0, fz, mu, cx, cy)
    assert math.isfinite(fx_lock) and math.isfinite(fy_lock)
    assert fx_lock == pytest.approx(-mu * fz, rel=1e-6)
    assert sat_lock == pytest.approx(1.0)

    # 线性区不误反演（返回 None）
    fx_lin, _fy_lin, sat_lin = dugoff_combined_forces(-0.015, 0.0, fz, 0.90, cx, cy)
    assert sat_lin == 0.0
    mu_inv_lin, _ = dugoff_invert_mu(abs(fx_lin), fz, -0.015, 0.0, cx, cy)
    assert mu_inv_lin is None

    # 饱和区解析反演精确还原真实 μ
    fx_sat, fy_sat, sat_s = dugoff_combined_forces(-0.12, math.radians(3.0), fz, 0.35, cx, cy)
    assert sat_s > 0.3
    mu_inv, lin_ratio = dugoff_invert_mu(math.hypot(fx_sat, fy_sat), fz, -0.12, math.radians(3.0), cx, cy)
    assert mu_inv is not None
    assert lin_ratio < 0.78
    assert mu_inv == pytest.approx(0.35, abs=0.01)


def test_estimator_identifies_split_mu_and_freezes_when_unexcited():
    cfg = vehicle_design("reference-rwd").config
    est = LabStateEstimator(cfg, LabEstimatorParams(mu_init=0.85))
    r_w = float(cfg.wheel_radius)
    u0 = 20.0
    est.reset(u0_mps=u0, v0_mps=0.0, r0_radps=0.0, mu_init=0.85, initial_omegas=(u0 / r_w,) * 4)

    # 1. 弱激励直线巡航：无制动无大滑移，四轮 μ 必须冻结在初值附近，可观性为 0
    dt = 1.0 / 120.0
    for _ in range(30):
        meas = SensorMeasurement(
            ax_mps2=0.0, ay_mps2=0.0, yaw_rate_radps=0.0, delta_rad=0.0,
            wheel_steer_rad=(0.0, 0.0, 0.0, 0.0),
            wheel_omega_radps=(u0 / r_w,) * 4,
            wheel_brake_torque_est_nm=(0.0, 0.0, 0.0, 0.0),
            wheel_drive_torque_est_nm=(0.0, 0.0, 0.0, 0.0),
        )
        out = est.step(meas, dt)
    assert all(o == 0.0 for o in out.wheel_observability)
    assert all(abs(m - 0.85) < 1e-6 for m in out.mu_wheels)

    # 2. 左湿右干对开制动合成激励：左侧轮产生 15% 滑移且地面力仅对应 μ≈0.25，右侧正常干路高减速
    # 设各轮 Fz≈3000 N，左侧 Fx≈-750 N -> Tb≈250 Nm，右侧 Fx≈-2400 N -> Tb≈800 Nm（均速轮角减速度近似）
    w_left = (u0 * (1.0 - 0.14)) / r_w
    w_right = (u0 * (1.0 - 0.05)) / r_w
    for _ in range(45):
        meas = SensorMeasurement(
            ax_mps2=-5.0, ay_mps2=0.0, yaw_rate_radps=0.0, delta_rad=0.0,
            wheel_steer_rad=(0.0, 0.0, 0.0, 0.0),
            wheel_omega_radps=(w_left, w_right, w_left, w_right),
            wheel_brake_torque_est_nm=(260.0, 820.0, 220.0, 720.0),
            wheel_drive_torque_est_nm=(0.0, 0.0, 0.0, 0.0),
        )
        out = est.step(meas, dt)
    mu_left = 0.5 * (out.mu_wheels[0] + out.mu_wheels[2])
    mu_right = 0.5 * (out.mu_wheels[1] + out.mu_wheels[3])
    assert mu_left < 0.45
    assert mu_right > 0.72
    assert mu_right - mu_left > 0.30


def test_sensor_model_adds_distortion_when_enabled_and_clean_when_disabled():
    cfg = vehicle_design("reference-rwd").config
    clean = AutomotiveSensorModel(cfg, AutomotiveSensorConfig(enabled=False), seed=7)
    noisy = AutomotiveSensorModel(cfg, AutomotiveSensorConfig(enabled=True), seed=7)
    clean.reset((50.0,) * 4)
    noisy.reset((50.0,) * 4)
    m_clean = clean.sample_raw(
        ax_true_iso=-6.0, ay_true_iso=3.0, yaw_rate_true_iso=0.2,
        delta_true_iso_rad=0.05, wheel_steer_true_iso_rad=(0.05, 0.05, 0.0, 0.0),
        wheel_omega_true=(48.0,) * 4, brake_cmd_pressures=(0.8,) * 4, dt=1.0 / 120.0,
    )
    m_noisy = noisy.sample_raw(
        ax_true_iso=-6.0, ay_true_iso=3.0, yaw_rate_true_iso=0.2,
        delta_true_iso_rad=0.05, wheel_steer_true_iso_rad=(0.05, 0.05, 0.0, 0.0),
        wheel_omega_true=(48.0,) * 4, brake_cmd_pressures=(0.8,) * 4, dt=1.0 / 120.0,
    )
    assert m_clean.ax_mps2 == pytest.approx(-6.0)
    assert m_noisy.ax_mps2 != pytest.approx(-6.0)
    # 1 拍延迟使第一拍轮速仍为初值 50.0 附近而非 48.0
    assert m_noisy.wheel_omega_radps[0] > 49.0


def test_channel_c_pure_lateral_saturation_breaks_self_referential_lock():
    """均匀低附着纯侧向饱和下，通道 C 按准静态 Fz 比例分配 m*ay，不再锁死虚假左右不对称 μ_i。"""
    cfg = vehicle_design("reference-rwd").config
    est = LabStateEstimator(cfg, LabEstimatorParams(mu_init=0.85))
    r_w = float(cfg.wheel_radius)
    u0, v0, r0 = 18.0, 2.8, -0.22
    est.reset(u0_mps=u0, v0_mps=v0, r0_radps=r0, mu_init=0.85, initial_omegas=(u0 / r_w,) * 4)
    # 人为注入虚假左右不对称附着估计（模拟骤降后通道 B 退出时的瞬态偏置）
    est.mu_w = np.array([0.14, 0.48, 0.14, 0.48], dtype=float)
    est.mu_var = np.full(4, 0.08, dtype=float)

    dt = 1.0 / 120.0
    # 纯侧向饱和：无制动（通道 A/B 均不介入），真实均匀路面 μ≈0.30 -> ay≈-2.94 m/s^2，大侧偏角 > 5.5°
    for _ in range(180):
        meas = SensorMeasurement(
            ax_mps2=0.0,
            ay_mps2=-2.94,
            yaw_rate_radps=r0,
            delta_rad=-0.12,
            wheel_steer_rad=(-0.12, -0.12, 0.0, 0.0),
            wheel_omega_radps=(u0 / r_w,) * 4,
            wheel_brake_torque_est_nm=(0.0, 0.0, 0.0, 0.0),
            wheel_drive_torque_est_nm=(0.0, 0.0, 0.0, 0.0),
        )
        out = est.step(meas, dt)

    # 虚假左右不对称被迅速消除，四轮同步收敛至真实低附着区间
    assert max(out.mu_wheels) - min(out.mu_wheels) < 0.06
    assert 0.22 < out.mu_mean < 0.42
