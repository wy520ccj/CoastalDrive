"""ISO 8855 + 纯 SI 边界适配层物理符号不变式、观测器统一与原生电控解耦验证。"""

from __future__ import annotations

import math

import pytest

from chassis_observer import ChassisEstimate
from course_coordinates import estimate_to_iso
from iso_env import (
    ISOControlAction,
    ISOControllerAdapter,
    ISOLabEnv,
    ISOVehicleState,
)
from lab_experiment import LabExperiment, LabOptions
from lab_fast_backend import fast_backend_available
from lab_state_estimator import LabStateEstimate


def test_iso_left_turn_physics_sign_invariants():
    """左转正指令 delta_rad > 0 必满足全量 ISO 8855 物理符号不变式。"""
    opts = LabOptions(
        maneuver="manual",
        speed_kph=60.0,
        friction=1.0,
        abs_enabled=False,
        esc_enabled=False,
        duration=2.0,
    )
    action = ISOControlAction(delta_rad=math.radians(4.0), throttle=0.0, brake=0.0, gear=0, clutch=0.0)
    with ISOLabEnv(opts, backend="lab") as env:
        for _ in range(90):  # 0.75 s
            state, done, _ = env.step(action)
            if done:
                break
        assert state.coordinate_frame == "ISO-8855"
        assert state.delta_rad > math.radians(3.0)
        assert state.X_m > 5.0
        assert state.Y_m > 0.2          # 向左偏移 (+Y)
        assert state.psi_rad > 0.05     # 左转航向为正
        assert state.r_radps > 0.1      # 左转横摆角速度为正
        assert state.ay_mps2 > 1.0      # 向左向心加速度为正
        assert state.roll_rad > 0.005   # 左转时车身右倾（右侧下沉）为正
        # 左转时右侧（外侧）增载：FR > FL 且 RR > RL
        assert state.wheel_fz_N[1] > state.wheel_fz_N[0] + 200.0
        assert state.wheel_fz_N[3] > state.wheel_fz_N[2] + 150.0
        # 前轮产生向左（正）侧向力推动车头左转
        assert state.wheel_fy_N[0] > 0.0
        assert state.wheel_fy_N[1] > 0.0


def test_iso_straight_braking_physics_sign_invariants():
    """纯直线制动必满足减速度、纵力、有符号滑移率 kappa 与非负 brake_slip 符号约定。"""
    opts = LabOptions(
        maneuver="manual",
        speed_kph=80.0,
        friction=0.95,
        abs_enabled=False,
        esc_enabled=False,
        duration=2.0,
    )
    action = ISOControlAction(delta_rad=0.0, throttle=0.0, brake=0.75, gear=0, clutch=0.0)
    with ISOLabEnv(opts, backend="lab") as env:
        for _ in range(48):  # 0.4 s
            state, done, _ = env.step(action)
            if done:
                break
        assert state.ax_mps2 < -4.0
        assert state.pitch_rad > 0.002  # 制动点头：ISO 低头为正
        assert abs(state.r_radps) < 0.05
        # 前轴增载、后轴减载
        assert (state.wheel_fz_N[0] + state.wheel_fz_N[1]) > (state.wheel_fz_N[2] + state.wheel_fz_N[3]) + 1000.0
        for idx in range(4):
            assert state.wheel_fx_N[idx] < -200.0
            assert state.wheel_kappa[idx] is not None and state.wheel_kappa[idx] < -0.01
            assert state.wheel_brake_slip[idx] is not None and state.wheel_brake_slip[idx] > 0.01


def test_iso_differential_braking_yaw_direction_invariants():
    """左侧单独制动产生正横摆角速度（左偏），右侧单独制动产生负横摆角速度（右偏）。"""
    opts = LabOptions(
        maneuver="manual",
        speed_kph=70.0,
        friction=0.95,
        abs_enabled=False,
        esc_enabled=False,
        duration=1.5,
    )
    left_brake = ISOControlAction(wheel_brakes=(0.6, 0.0, 0.6, 0.0), brake=0.6, gear=0, clutch=0.0)
    right_brake = ISOControlAction(wheel_brakes=(0.0, 0.6, 0.0, 0.6), brake=0.6, gear=0, clutch=0.0)

    with ISOLabEnv(opts, backend="lab") as env_l:
        for _ in range(48):
            s_l, _, _ = env_l.step(left_brake)
    with ISOLabEnv(opts, backend="lab") as env_r:
        for _ in range(48):
            s_r, _, _ = env_r.step(right_brake)

    assert s_l.r_radps > 0.05 and s_l.psi_rad > 0.005
    assert s_r.r_radps < -0.05 and s_r.psi_rad < -0.005
    assert s_l.r_radps == pytest.approx(-s_r.r_radps, rel=0.05)


@pytest.mark.skipif(not fast_backend_available(), reason="fast_engine.dll not built")
def test_iso_lab_and_fast_session_backends_agree_and_support_multistep():
    """验证 backend='lab' 与直连 backend='fast_session' 逐量一致，并支持 20 Hz 多步控制周期。"""
    opts = LabOptions(
        maneuver="manual",
        speed_kph=72.0,
        friction=0.9,
        abs_enabled=True,
        esc_enabled=False,
        duration=2.0,
    )
    action = ISOControlAction(delta_rad=math.radians(3.0), brake=0.5, gear=0, clutch=0.0)

    with (
        ISOLabEnv(opts, backend="lab", lab_backend="fast_cpp", control_step_multiple=6) as env_lab,
        ISOLabEnv(opts, backend="fast_session", control_step_multiple=6) as env_fast,
    ):
        for _ in range(15):  # 15 * 6 = 90 ticks = 0.75 s
            s_lab, done_lab, info_lab = env_lab.step(action)
            s_fast, done_fast, info_fast = env_fast.step(action)
            assert info_lab["ticks_run"] == 6
            assert info_fast["ticks_run"] == 6
            assert done_lab == done_fast

    assert s_lab.time_s == pytest.approx(s_fast.time_s, abs=1e-9)
    assert s_lab.X_m == pytest.approx(s_fast.X_m, abs=1e-4)
    assert s_lab.Y_m == pytest.approx(s_fast.Y_m, abs=1e-4)
    assert s_lab.psi_rad == pytest.approx(s_fast.psi_rad, abs=1e-4)
    assert s_lab.u_mps == pytest.approx(s_fast.u_mps, abs=1e-4)
    assert s_lab.v_mps == pytest.approx(s_fast.v_mps, abs=1e-4)
    assert s_lab.r_radps == pytest.approx(s_fast.r_radps, abs=1e-4)
    assert s_lab.ay_mps2 == pytest.approx(s_fast.ay_mps2, abs=1e-3)
    for idx in range(4):
        assert s_lab.wheel_fz_N[idx] == pytest.approx(s_fast.wheel_fz_N[idx], abs=1e-2)
        assert s_lab.wheel_fx_N[idx] == pytest.approx(s_fast.wheel_fx_N[idx], abs=1e-2)
        assert s_lab.wheel_fy_N[idx] == pytest.approx(s_fast.wheel_fy_N[idx], abs=1e-2)


class _DummyUpperDriver:
    """示例纯 ISO 上层驾驶策略：施加左转与全制动，测试原生 ABS 兜底开关解耦。"""

    def __init__(self):
        self.seen_estimates = []

    def reset(self, nominal_config, options: LabOptions, initial_state: ISOVehicleState) -> None:
        self.seen_estimates.clear()
        if initial_state.estimate is not None:
            self.seen_estimates.append(initial_state.estimate)

    def compute(
        self,
        state: ISOVehicleState,
        base_action: ISOControlAction,
        elapsed_s: float,
        dt_s: float,
    ) -> ISOControlAction:
        if state.estimate is not None:
            self.seen_estimates.append(state.estimate)
        return ISOControlAction(delta_rad=math.radians(2.0), brake=1.0, gear=0, clutch=0.0)

    def telemetry(self) -> dict:
        return {"mode": "dummy_upper"}


def test_keep_native_controls_decouples_external_driver_from_native_abs():
    """验证 keep_native_controls=True 时外部 ISO 控制器可保留车辆原生 ABS 兜底，False 时彻底关闭。"""
    opts = LabOptions(
        maneuver="manual",
        speed_kph=80.0,
        friction=0.35,
        abs_enabled=True,
        esc_enabled=False,
        duration=1.2,
    )

    exp_off = LabExperiment(opts, controller=ISOControllerAdapter(_DummyUpperDriver()), keep_native_controls=False)
    exp_on = LabExperiment(opts, controller=ISOControllerAdapter(_DummyUpperDriver()), keep_native_controls=True)
    try:
        assert exp_off.config.braking.abs_enabled is False
        assert exp_on.config.braking.abs_enabled is True
        abs_seen_off = False
        abs_seen_on = False
        for _ in range(96):
            if not exp_off.done:
                s_off = exp_off.step()
                abs_seen_off |= any(b.abs_active for b in s_off.player.brake_states)
            if not exp_on.done:
                s_on = exp_on.step()
                abs_seen_on |= any(b.abs_active for b in s_on.player.brake_states)
        assert abs_seen_off is False
        assert abs_seen_on is True
    finally:
        exp_off.close()
        exp_on.close()


def test_estimate_to_iso_unifies_chassis_observer_and_lab_estimator():
    """验证两类观测器输出经 estimate_to_iso 后符号完全统一，并可透传至纯 ISO 控制器。"""
    # 模拟同一左转工况：Panda3D 下右向速度/加速度/侧偏角均为负，ISO 下全部为正
    cd_ekf = ChassisEstimate(
        tick=10,
        vx_mps=20.0,
        vy_right_mps=-0.8,
        speed_mps=math.hypot(20.0, 0.8),
        yaw_rate_radps=0.25,
        sideslip_deg=-2.29,
        ax_mps2=-3.0,
        ay_right_mps2=-4.5,
        mu_est=0.82,
        vx_std_mps=0.1,
        beta_std_deg=0.5,
        gnss_nis=None,
        wheel_nis=None,
        wheel_accepted=None,
    )
    iso_from_ekf = estimate_to_iso(cd_ekf)
    assert iso_from_ekf is not None
    assert iso_from_ekf.source == "sensor_ekf"
    assert iso_from_ekf.u_mps == pytest.approx(20.0)
    assert iso_from_ekf.v_mps == pytest.approx(0.8)
    assert iso_from_ekf.ay_mps2 == pytest.approx(4.5)
    assert iso_from_ekf.beta_rad == pytest.approx(math.radians(2.29))
    assert iso_from_ekf.r_radps == pytest.approx(0.25)

    lab_est = LabStateEstimate(
        u_mps=20.0,
        v_mps=0.8,
        speed_mps=math.hypot(20.0, 0.8),
        r_radps=0.25,
        beta_rad=math.radians(2.29),
        ax_mps2=-3.0,
        ay_mps2=4.5,
        wheel_fz_N=(3500.0, 4500.0, 2800.0, 3600.0),
        wheel_fx_dyn_N=(-1000.0, -1200.0, -700.0, -800.0),
        wheel_fy_N=(1500.0, 1900.0, 1100.0, 1400.0),
        wheel_kappa=(-0.05, -0.05, -0.04, -0.04),
        wheel_alpha_rad=(-0.04, -0.04, -0.03, -0.03),
        mu_wheels=(0.8, 0.85, 0.8, 0.85),
        mu_mean=0.825,
        wheel_observability=(1.0, 1.0, 0.5, 0.5),
        wheel_omega_radps=(60.0, 60.0, 61.0, 61.0),
        wheel_steer_rad=(0.05, 0.05, 0.0, 0.0),
        delta_rad=0.05,
    )
    iso_from_lab = estimate_to_iso(lab_est)
    assert iso_from_lab is not None
    assert iso_from_lab.source == "observer"
    assert iso_from_lab.v_mps == pytest.approx(iso_from_ekf.v_mps)
    assert iso_from_lab.ay_mps2 == pytest.approx(iso_from_ekf.ay_mps2)
    assert iso_from_lab.beta_rad == pytest.approx(iso_from_ekf.beta_rad)
    assert iso_from_lab.wheel_mu == (0.8, 0.85, 0.8, 0.85)

    # 端到端闭环检查：observer 与 sensor_ekf 模式均能向 ISOControllerAdapter 透传统一 ISO 估计
    for fb in ("observer", "sensor_ekf"):
        driver = _DummyUpperDriver()
        opts = LabOptions(
            maneuver="manual",
            speed_kph=60.0,
            friction=0.85,
            duration=0.3,
            feedback_source=fb,
        )
        with ISOLabEnv(opts, backend="lab", iso_controller=driver) as env:
            for _ in range(12):
                state, _, _ = env.step()
            assert len(driver.seen_estimates) > 0
            assert state.estimate is not None
            assert state.estimate.source == fb
