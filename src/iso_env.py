"""面向驾驶策略与底盘控制研究的统一 ISO 8855 + 纯 SI 边界接口层。

设计目标：
1. 底层物理求解器（Panda3D / Bullet / C++20 fast_solver）保持原坐标系冻结不动，
   避免破坏 3D 渲染、碰撞与 239 项历史回归测试；
2. 所有新接入的驾驶策略（MPC / LQR / Pure Pursuit / RL / ACC / AEB / 漂移 / ABS–DYC）
   与状态观测器均通过本模块读写，内部只见唯一的一套教科书级标准符号：
   - 坐标系：ISO 8855 Z-Up 右手系（+X 向前，+Y 向左，+Z 向上）；
   - 转向与横摆：左转为正（delta_rad > 0, psi_rad > 0, r_radps > 0, ay_mps2 > 0, beta_rad > 0）；
   - 姿态：roll_rad 右倾为正，pitch_rad 低头为正；
   - 轮胎：kappa 有符号（驱动 > 0，制动 < 0），brake_slip 显式非负（制动 > 0），
     alpha_rad 向左滑移为正（产生反向恢复力 fy_N < 0）；
   - 单位：全量纯 SI（m, s, rad, rad/s, N, N·m），每个带量纲字段均带单位后缀。
3. 同时支持两种后端：
   - backend="lab"：封装 LabExperiment（全 16 工况、观测器、曲线/报告导出，底层自动启用 fast_cpp）；
   - backend="fast_session"：直连纯 C++20 FastSession（极低 Python 开销，适合 RL 训练与高频扫参）。
"""

from __future__ import annotations

import math
from dataclasses import dataclass, replace
from typing import Any, Protocol, Self

from course_coordinates import (
    ISOStateEstimate,
    cd_pitch_deg_to_iso_rad,
    cd_pos_to_iso,
    cd_quat_body_velocity_to_iso,
    cd_roll_deg_to_iso_rad,
    cd_steer_deg_to_iso,
    estimate_to_iso,
    iso_steer_deg_to_cd,
)
from lab_experiment import LAB_DEFAULTS, LabExperiment, LabOptions
from lab_fast_backend import _load_fast_solver, fast_backend_available
from vehicle_designs import vehicle_design
from vehicle_state import FIXED_DT, VehicleCommand

WHEELS = ("fl", "fr", "rl", "rr")


def _opt_float(value: float | None) -> float | None:
    if value is None:
        return None
    val = float(value)
    return None if not math.isfinite(val) else val


@dataclass(frozen=True)
class ISOWheelState:
    """单轮状态（ISO 8855 + 纯 SI 单位）。"""

    omega_radps: float
    relative_omega_radps: float
    steer_rad: float
    vx_mps: float
    vy_mps: float
    kappa: float | None
    brake_slip: float | None
    alpha_rad: float | None
    fx_N: float
    fy_N: float
    fz_N: float
    grip_N: float
    brake_pressure: float
    abs_active: bool
    in_contact: bool
    surface: str | None


@dataclass(frozen=True)
class ISOVehicleState:
    """整车单拍统一状态包（ISO 8855 符号约定 + 纯 SI 单位）。"""

    time_s: float
    tick: int
    X_m: float
    Y_m: float
    Z_m: float
    psi_rad: float
    pitch_rad: float
    roll_rad: float
    u_mps: float
    v_mps: float
    w_mps: float
    speed_mps: float
    r_radps: float
    beta_rad: float
    ax_mps2: float
    ay_mps2: float
    delta_rad: float
    throttle: float
    brake: float
    gear: int
    rpm: float
    clutch: float | None
    wheels: tuple[ISOWheelState, ISOWheelState, ISOWheelState, ISOWheelState]
    phase: str | None = None
    estimate: ISOStateEstimate | None = None
    coordinate_frame: str = "ISO-8855"

    @property
    def wheel_fx_N(self) -> tuple[float, float, float, float]:
        return tuple(w.fx_N for w in self.wheels)

    @property
    def wheel_fy_N(self) -> tuple[float, float, float, float]:
        return tuple(w.fy_N for w in self.wheels)

    @property
    def wheel_fz_N(self) -> tuple[float, float, float, float]:
        return tuple(w.fz_N for w in self.wheels)

    @property
    def wheel_kappa(self) -> tuple[float | None, float | None, float | None, float | None]:
        return tuple(w.kappa for w in self.wheels)

    @property
    def wheel_brake_slip(self) -> tuple[float | None, float | None, float | None, float | None]:
        return tuple(w.brake_slip for w in self.wheels)

    @property
    def wheel_alpha_rad(self) -> tuple[float | None, float | None, float | None, float | None]:
        return tuple(w.alpha_rad for w in self.wheels)

    @property
    def wheel_omega_radps(self) -> tuple[float, float, float, float]:
        return tuple(w.omega_radps for w in self.wheels)

    @property
    def wheel_steer_rad(self) -> tuple[float, float, float, float]:
        return tuple(w.steer_rad for w in self.wheels)

    @property
    def wheel_brake_pressure(self) -> tuple[float, float, float, float]:
        return tuple(w.brake_pressure for w in self.wheels)

    @property
    def wheel_abs_active(self) -> tuple[bool, bool, bool, bool]:
        return tuple(w.abs_active for w in self.wheels)


@dataclass(frozen=True)
class ISOControlAction:
    """统一控制指令（ISO 8855：左转 delta_rad > 0，纯 SI 弧度制）。"""

    delta_rad: float = 0.0
    throttle: float = 0.0
    brake: float = 0.0
    wheel_brakes: tuple[float, float, float, float] | None = None
    direction: int = 1
    gear: int | None = None
    clutch: float | None = None

    def __post_init__(self) -> None:
        if not math.isfinite(self.delta_rad):
            raise ValueError("delta_rad 须为有限数值")
        if not (0.0 <= self.throttle <= 1.0):
            raise ValueError(f"throttle 须在 [0, 1] 范围内，当前为 {self.throttle}")
        if not (0.0 <= self.brake <= 1.0):
            raise ValueError(f"brake 须在 [0, 1] 范围内，当前为 {self.brake}")
        if self.direction not in (-1, 0, 1):
            raise ValueError(f"direction 须为 -1、0 或 1，当前为 {self.direction}")
        if self.wheel_brakes is not None and (
            len(self.wheel_brakes) != 4 or any(not (0.0 <= float(v) <= 1.0) for v in self.wheel_brakes)
        ):
            raise ValueError("wheel_brakes 须为 4 个 [0, 1] 数值（FL, FR, RL, RR）")
        if self.clutch is not None and not (0.0 <= self.clutch <= 1.0):
            raise ValueError(f"clutch 须在 [0, 1] 范围内，当前为 {self.clutch}")

    def to_cd_command(self) -> VehicleCommand:
        """转换为底层 CoastalDrive / Panda3D 口径 VehicleCommand（右转为正，角度制）。"""
        return VehicleCommand(
            steering=iso_steer_deg_to_cd(math.degrees(self.delta_rad)),
            throttle=float(self.throttle),
            brake=float(self.brake),
            direction=int(self.direction),
            wheel_brakes=None if self.wheel_brakes is None else tuple(float(v) for v in self.wheel_brakes),
            gear=None if self.gear is None else int(self.gear),
            clutch=None if self.clutch is None else float(self.clutch),
        )

    @classmethod
    def from_cd_command(cls, command: VehicleCommand) -> ISOControlAction:
        """将底层 VehicleCommand 转换为 ISO 8855 弧度口径 ISOControlAction。"""
        return cls(
            delta_rad=math.radians(cd_steer_deg_to_iso(command.steering)),
            throttle=float(command.throttle),
            brake=float(command.brake),
            wheel_brakes=None if command.wheel_brakes is None else tuple(float(v) for v in command.wheel_brakes),
            direction=int(command.direction),
            gear=None if command.gear is None else int(command.gear),
            clutch=None if command.clutch is None else float(command.clutch),
        )


def _derive_brake_slip(kappa: float | None, braking_slip_raw: float | None) -> float | None:
    if braking_slip_raw is not None and math.isfinite(braking_slip_raw):
        return max(0.0, float(braking_slip_raw))
    if kappa is not None and math.isfinite(kappa):
        return max(0.0, -float(kappa))
    return None


def snapshot_to_iso(
    snapshot,
    *,
    origin_xy: tuple[float, float] = (0.0, 0.0),
    start_time: float = 0.0,
    phase: str | None = None,
    estimate: Any = None,
) -> ISOVehicleState:
    """将 CoastalDrive `Snapshot` 转换为统一 ISO 8855 + 纯 SI `ISOVehicleState`。"""
    player = snapshot.player
    x_iso, y_iso = cd_pos_to_iso((player.position[0], player.position[1]), origin_xy)
    z_iso = float(player.position[2])
    psi_rad = math.radians(float(player.heading))
    pitch_rad = cd_pitch_deg_to_iso_rad(player.pitch)
    roll_rad = cd_roll_deg_to_iso_rad(player.roll)

    if player.velocity is not None and player.orientation is not None:
        u_mps, v_mps, w_mps = cd_quat_body_velocity_to_iso(player.velocity, player.orientation)
    else:
        u_mps = float(player.speed)
        beta_fallback = -math.radians(float(player.dynamics.sideslip)) if abs(u_mps) > 1.0 else 0.0
        v_mps = abs(u_mps) * math.tan(beta_fallback)
        w_mps = 0.0

    speed_mps = math.hypot(u_mps, v_mps)
    beta_rad = math.atan2(v_mps, abs(u_mps)) if speed_mps > 1e-6 else 0.0
    r_radps = float(player.dynamics.yaw_rate)
    ax_mps2 = float(player.acceleration)
    ay_mps2 = -float(player.lateral_acceleration)
    delta_rad = math.radians(cd_steer_deg_to_iso(player.steering))
    clutch = None if player.powertrain_state is None else float(player.powertrain_state.clutch_position)

    wheels_list: list[ISOWheelState] = []
    for idx in range(4):
        wd = player.wheel_dynamics[idx]
        wc = player.wheel_contacts[idx]
        bs = player.brake_states[idx]
        kappa = _opt_float(wd.kappa)
        alpha_cd = _opt_float(wd.alpha)
        wheels_list.append(
            ISOWheelState(
                omega_radps=float(wd.omega),
                relative_omega_radps=float(wd.relative_omega),
                steer_rad=math.radians(cd_steer_deg_to_iso(wd.steering)),
                vx_mps=float(wd.longitudinal_speed),
                vy_mps=-float(wd.lateral_speed),
                kappa=kappa,
                brake_slip=_derive_brake_slip(kappa, _opt_float(bs.braking_slip)),
                alpha_rad=None if alpha_cd is None else -alpha_cd,
                fx_N=float(wd.fx),
                fy_N=-float(wd.fy),
                fz_N=float(wc.normal_load),
                grip_N=float(wd.sample_grip),
                brake_pressure=float(bs.pressure),
                abs_active=bool(bs.abs_active),
                in_contact=bool(wc.in_contact),
                surface=wc.surface,
            )
        )

    return ISOVehicleState(
        time_s=float(snapshot.time) - float(start_time),
        tick=int(snapshot.tick),
        X_m=x_iso,
        Y_m=y_iso,
        Z_m=z_iso,
        psi_rad=psi_rad,
        pitch_rad=pitch_rad,
        roll_rad=roll_rad,
        u_mps=u_mps,
        v_mps=v_mps,
        w_mps=w_mps,
        speed_mps=speed_mps,
        r_radps=r_radps,
        beta_rad=beta_rad,
        ax_mps2=ax_mps2,
        ay_mps2=ay_mps2,
        delta_rad=delta_rad,
        throttle=float(player.throttle),
        brake=float(player.brake),
        gear=int(player.gear),
        rpm=float(player.rpm),
        clutch=clutch,
        wheels=tuple(wheels_list),  # type: ignore[arg-type]
        phase=phase,
        estimate=estimate_to_iso(estimate),
    )


def fast_raw_snapshot_to_iso(
    raw,
    *,
    origin_xy: tuple[float, float] = (0.0, 0.0),
    start_time: float = 0.0,
) -> ISOVehicleState:
    """将纯 C++20 `FastSession.raw_snapshot()` 直接转换为 ISO 8855 + 纯 SI `ISOVehicleState`。"""
    x_iso, y_iso = cd_pos_to_iso((float(raw.ref_position[0]), float(raw.ref_position[1])), origin_xy)
    z_iso = float(raw.ref_position[2])
    psi_rad = math.radians(float(raw.heading))
    pitch_rad = cd_pitch_deg_to_iso_rad(float(raw.pitch))
    roll_rad = cd_roll_deg_to_iso_rad(float(raw.roll))

    u_mps, v_mps, w_mps = cd_quat_body_velocity_to_iso(
        (float(raw.sprung_velocity[0]), float(raw.sprung_velocity[1]), float(raw.sprung_velocity[2])),
        (
            float(raw.ref_quaternion[0]),
            float(raw.ref_quaternion[1]),
            float(raw.ref_quaternion[2]),
            float(raw.ref_quaternion[3]),
        ),
    )
    speed_mps = math.hypot(u_mps, v_mps)
    beta_rad = math.atan2(v_mps, abs(u_mps)) if speed_mps > 1e-6 else 0.0

    wheels_list: list[ISOWheelState] = []
    for idx in range(4):
        kappa = _opt_float(raw.wheel_kappa[idx])
        alpha_cd = _opt_float(raw.wheel_alpha[idx])
        in_contact = bool(raw.contact_in_contact[idx] > 0.5)
        surface = ("asphalt" if raw.contact_asphalt[idx] > 0.5 else "grass") if in_contact else None
        wheels_list.append(
            ISOWheelState(
                omega_radps=float(raw.wheel_omega[idx]),
                relative_omega_radps=float(raw.wheel_relative_omega[idx]),
                steer_rad=math.radians(cd_steer_deg_to_iso(float(raw.wheel_steering[idx]))),
                vx_mps=float(raw.wheel_vx[idx]),
                vy_mps=-float(raw.wheel_vy[idx]),
                kappa=kappa,
                brake_slip=_derive_brake_slip(kappa, _opt_float(raw.brake_slip[idx])),
                alpha_rad=None if alpha_cd is None else -alpha_cd,
                fx_N=float(raw.wheel_fx[idx]),
                fy_N=-float(raw.wheel_fy[idx]),
                fz_N=float(raw.wheel_normal_load[idx]),
                grip_N=float(raw.wheel_sample_grip[idx]),
                brake_pressure=float(raw.brake_pressure[idx]),
                abs_active=bool(raw.brake_active[idx] > 0.5),
                in_contact=in_contact,
                surface=surface,
            )
        )

    return ISOVehicleState(
        time_s=float(raw.time) - float(start_time),
        tick=round(raw.tick),
        X_m=x_iso,
        Y_m=y_iso,
        Z_m=z_iso,
        psi_rad=psi_rad,
        pitch_rad=pitch_rad,
        roll_rad=roll_rad,
        u_mps=u_mps,
        v_mps=v_mps,
        w_mps=w_mps,
        speed_mps=speed_mps,
        r_radps=float(raw.yaw_rate),
        beta_rad=beta_rad,
        ax_mps2=float(raw.acceleration),
        ay_mps2=-float(raw.lateral_acceleration),
        delta_rad=math.radians(cd_steer_deg_to_iso(float(raw.steering))),
        throttle=float(raw.throttle),
        brake=float(raw.brake),
        gear=round(raw.gear),
        rpm=float(raw.rpm),
        clutch=float(raw.clutch),
        wheels=tuple(wheels_list),  # type: ignore[arg-type]
        phase=None,
        estimate=None,
    )


class ISOController(Protocol):
    """纯 ISO 8855 + SI 外部控制器协议（可直接经 ISOControllerAdapter 挂入 LabExperiment）。"""

    def reset(self, nominal_config, options: LabOptions, initial_state: ISOVehicleState) -> None: ...

    def compute(
        self,
        state: ISOVehicleState,
        base_action: ISOControlAction,
        elapsed_s: float,
        dt_s: float,
    ) -> ISOControlAction: ...


class ISOControllerAdapter:
    """将纯 ISO 8855 控制器适配到 LabExperiment 控制器插槽的单点转换器。"""

    def __init__(self, iso_controller: ISOController):
        self.iso_controller = iso_controller
        self._origin_xy: tuple[float, float] = (0.0, 0.0)
        self._start_time: float = 0.0
        self._latest_estimate: Any = None
        self._has_telemetry = callable(getattr(iso_controller, "telemetry", None))

    def set_estimate(self, estimate: Any) -> None:
        self._latest_estimate = estimate

    def reset(self, nominal_config, options: LabOptions, initial_snapshot) -> None:
        p0 = initial_snapshot.player.position
        self._origin_xy = (float(p0[0]), float(p0[1]))
        self._start_time = float(initial_snapshot.time)
        iso0 = snapshot_to_iso(
            initial_snapshot,
            origin_xy=self._origin_xy,
            start_time=self._start_time,
            estimate=self._latest_estimate,
        )
        self.iso_controller.reset(nominal_config, options, iso0)

    def compute(self, snapshot, command: VehicleCommand, elapsed: float, dt: float) -> VehicleCommand:
        iso_state = snapshot_to_iso(
            snapshot,
            origin_xy=self._origin_xy,
            start_time=self._start_time,
            estimate=self._latest_estimate,
        )
        base_action = ISOControlAction.from_cd_command(command)
        out_action = self.iso_controller.compute(iso_state, base_action, float(elapsed), float(dt))
        if isinstance(out_action, VehicleCommand):
            return out_action
        return out_action.to_cd_command()

    def telemetry(self) -> dict:
        if self._has_telemetry:
            return dict(self.iso_controller.telemetry())
        return {}


class ISOLabEnv:
    """面向驾驶策略、最优控制与强化学习的统一 ISO 8855 + 纯 SI 仿真环境。

    支持两种后端：
    1. backend="lab"（默认）：基于 LabExperiment（支持全部 16 种试验工况、观测器、
       `keep_native_controls` 解耦以及曲线/报告导出，底层优先走 C++20 `fast_cpp`）；
    2. backend="fast_session"：直连纯 C++20 `FastSession`（零 Snapshot 装箱开销，适合 RL 训练）。
    """

    def __init__(
        self,
        options: LabOptions = LAB_DEFAULTS,
        *,
        backend: str = "lab",
        lab_backend: str = "auto",
        config=None,
        control_step_multiple: int = 1,
        keep_native_controls: bool | None = None,
        iso_controller: ISOController | None = None,
        reuse_settle: bool = True,
    ):
        if backend not in ("lab", "fast_session"):
            raise ValueError(f"未知后端 {backend!r}，须为 'lab' 或 'fast_session'")
        if not isinstance(control_step_multiple, int) or control_step_multiple < 1:
            raise ValueError("control_step_multiple 须为正整数")
        if backend == "fast_session" and iso_controller is not None:
            raise ValueError("fast_session 后端请在外部循环直接向 step(action) 传入 ISOControlAction")
        if backend == "fast_session" and not fast_backend_available():
            raise RuntimeError("C++20 fast_engine.dll 不可用，请改用 backend='lab'")

        self.options = options
        self.backend = backend
        self.lab_backend = lab_backend
        self._base_config = config
        self.control_step_multiple = control_step_multiple
        self.dt_s = FIXED_DT * control_step_multiple
        self.keep_native_controls = keep_native_controls
        self._iso_controller = iso_controller
        self._reuse_settle = reuse_settle

        self._exp: LabExperiment | None = None
        self._fast_session = None
        self._origin_xy: tuple[float, float] = (0.0, 0.0)
        self._start_time: float = 0.0
        self._state: ISOVehicleState | None = None
        self._closed = False
        self.reset()

    def reset(self, options: LabOptions | None = None) -> ISOVehicleState:
        """重置仿真并返回初始 ISO 8855 + SI 状态。"""
        self._close_handles()
        if options is not None:
            self.options = options
        self._closed = False

        if self.backend == "lab":
            adapter = None if self._iso_controller is None else ISOControllerAdapter(self._iso_controller)
            self._exp = LabExperiment(
                self.options,
                config=self._base_config,
                controller=adapter,
                backend=self.lab_backend,
                reuse_settle=self._reuse_settle,
                keep_native_controls=self.keep_native_controls,
            )
            init_snap = self._exp.snapshots[0]
            self._origin_xy = (float(init_snap.player.position[0]), float(init_snap.player.position[1]))
            self._start_time = float(self._exp.start_time)
            self._state = self._read_lab_state()
            return self._state

        # backend == "fast_session"
        fs = _load_fast_solver()
        cfg = vehicle_design(self.options.vehicle_id).config if self._base_config is None else self._base_config
        if not cfg.unsprung_enabled:
            cfg = replace(cfg, unsprung_enabled=True)
        abs_on = self.options.abs_enabled if self.keep_native_controls is None else (self.options.abs_enabled and self.keep_native_controls)
        esc_on = self.options.esc_enabled if self.keep_native_controls is None else (self.options.esc_enabled and self.keep_native_controls)
        tcs_on = cfg.traction.tcs_enabled if self.keep_native_controls is None else bool(self.keep_native_controls)
        cfg = replace(
            cfg,
            road_friction=self.options.friction,
            braking=replace(cfg.braking, abs_enabled=abs_on),
            stability=replace(cfg.stability, esc_enabled=esc_on),
            traction=replace(cfg.traction, tcs_enabled=tcs_on),
        )
        if self.options.tire_model is not None:
            cfg = replace(cfg, tire_model=self.options.tire_model)
        if self.options.cg_height is not None:
            cfg = replace(cfg, center_of_mass_height=self.options.cg_height)
        if self.options.tire_reference_load is not None:
            cfg = replace(cfg, tire_reference_load=self.options.tire_reference_load)
        eff_opts = replace(self.options, abs_enabled=abs_on, esc_enabled=esc_on)
        self._fast_session = fs.FastSession(
            eff_opts,
            config=cfg,
            reuse_settle=self._reuse_settle,
            allow_external_controller=True,
        )
        raw0 = self._fast_session.raw_snapshot()
        self._origin_xy = (float(raw0.ref_position[0]), float(raw0.ref_position[1]))
        self._start_time = float(raw0.time)
        self._state = fast_raw_snapshot_to_iso(raw0, origin_xy=self._origin_xy, start_time=self._start_time)
        return self._state

    def _read_lab_state(self) -> ISOVehicleState:
        assert self._exp is not None
        est = None
        if self._exp.latest_lab_estimate is not None:
            est = self._exp.latest_lab_estimate
        elif self._exp.observer is not None:
            est = self._exp.observer.observe(self._exp.current)
        return snapshot_to_iso(
            self._exp.current,
            origin_xy=self._origin_xy,
            start_time=self._start_time,
            phase=self._exp.phase,
            estimate=est,
        )

    @property
    def state(self) -> ISOVehicleState:
        if self._state is None:
            raise RuntimeError("环境尚未初始化")
        return self._state

    @property
    def done(self) -> bool:
        if self._exp is not None:
            return self._exp.done
        if self._fast_session is not None:
            return self._fast_session.done
        return True

    @property
    def experiment(self) -> LabExperiment | None:
        """当 backend='lab' 时暴露底层 LabExperiment，便于读取曲线、摘要或导出记录。"""
        return self._exp

    def step(self, action: ISOControlAction | None = None) -> tuple[ISOVehicleState, bool, dict]:
        """按 control_step_multiple 推进一个控制周期，返回 (iso_state, done, info)。"""
        if self._closed or self.done:
            raise RuntimeError("环境已结束或关闭，请先调用 reset()")

        cd_cmd = None if action is None else action.to_cd_command()
        ticks_run = 0
        if self._exp is not None:
            for _ in range(self.control_step_multiple):
                if self._exp.done:
                    break
                self._exp.step(command=cd_cmd)
                ticks_run += 1
            self._state = self._read_lab_state()
            info = {
                "ticks_run": ticks_run,
                "reason": self._exp.reason,
                "phase": self._exp.phase,
                "backend": self._exp.backend,
            }
            return self._state, self._exp.done, info

        assert self._fast_session is not None
        for _ in range(self.control_step_multiple):
            if self._fast_session.done:
                break
            self._fast_session.step(cd_cmd)
            ticks_run += 1
        raw = self._fast_session.raw_snapshot()
        self._state = fast_raw_snapshot_to_iso(raw, origin_xy=self._origin_xy, start_time=self._start_time)
        summary = self._fast_session.summary
        info = {
            "ticks_run": ticks_run,
            "reason": summary.get("reason"),
            "phase": None,
            "backend": "fast_session",
        }
        return self._state, self._fast_session.done, info

    def summary(self) -> dict:
        if self._exp is not None:
            return self._exp.summary()
        if self._fast_session is not None:
            return self._fast_session.summary
        return {}

    def _close_handles(self) -> None:
        if self._exp is not None:
            self._exp.close()
            self._exp = None
        if self._fast_session is not None:
            self._fast_session.close()
            self._fast_session = None

    def close(self) -> None:
        if not self._closed:
            self._close_handles()
            self._closed = True

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *args) -> None:
        self.close()
