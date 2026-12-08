"""Small, display-independent state types shared by vehicle simulation code."""

import math
from dataclasses import dataclass

from powertrain import PowertrainState
from suspension import SuspensionState
from unsprung_state import UnsprungState
from vehicle_brakes import BrakeState
from vehicle_config import CAR
from vehicle_dynamics import DynamicsState
from vehicle_stability import StabilityState
from vehicle_traction import TractionState

FIXED_DT = 1 / 120


@dataclass(frozen=True)
class Control:
    steering: float = 0.0
    throttle: float = 0.0
    brake: float = 0.0
    direction: int = 1
    allow_auto_reverse: bool = True

    def __post_init__(self):
        if not (-1 <= self.steering <= 1 and 0 <= self.throttle <= 1 and 0 <= self.brake <= 1):
            raise ValueError("Control values outside steering/throttle/brake ranges")
        if self.direction not in (-1, 1):
            raise ValueError("Control direction must select D or R")


@dataclass(frozen=True)
class VehicleCommand:
    """执行器请求绕过输入辅助；gear覆盖自动direction，有限传动反馈读取实际挡位。"""

    steering: float = 0.0
    throttle: float = 0.0
    brake: float = 0.0
    direction: int = 0
    wheel_brakes: tuple[float, float, float, float] | None = None
    gear: int | None = None
    clutch: float | None = None  # 0分离/1结合；None采用自动策略，仍经过有限执行器。

    def __post_init__(self):
        if self.wheel_brakes is not None and (
            len(self.wheel_brakes) != 4 or any(not 0 <= value <= 1 for value in self.wheel_brakes)
        ):
            raise ValueError("分轮制动请求须为四个0～1比例")
        if self.clutch is not None and not 0 <= self.clutch <= 1:
            raise ValueError("离合请求须为0～1比例")


@dataclass(frozen=True)
class WheelState:
    position: tuple[float, float, float]
    orientation: tuple[float, float, float, float]


@dataclass(frozen=True)
class WheelContactState:
    in_contact: bool
    contact_point: tuple[float, float, float] | None
    contact_normal: tuple[float, float, float] | None
    suspension_force: float
    normal_load: float
    suspension_length: float
    compression: float
    skid: float | None
    surface: str | None


@dataclass(frozen=True)
class WheelDynamicsState:
    """采样轮速/滑移与施力阶段分别记账；force_contact_tick指向采用的轮荷。"""

    omega: float = 0.0
    rotation: float = 0.0
    relative_omega: float = 0.0
    longitudinal_speed: float = 0.0
    lateral_speed: float = 0.0
    kappa: float | None = None
    alpha: float | None = None
    fx: float = 0.0
    fy: float = 0.0
    drive_torque: float = 0.0
    brake_capacity: float = 0.0
    brake_torque: float = 0.0
    normal_load: float = 0.0
    road_support: bool = False
    steering: float = 0.0
    force_contact_tick: int = 0
    force_residual: float = 0.0
    force_kappa: float | None = None
    force_alpha: float | None = None
    sample_support: bool = False
    sample_tick: int = 0
    force_mode: str = "uninitialized"
    longitudinal_impulse: float = 0.0
    lateral_impulse: float = 0.0
    brake_angular_impulse: float = 0.0
    force_grip: float = 0.0
    sample_grip: float = 0.0
    force_longitudinal_stiffness: float = 0.0
    force_lateral_stiffness: float = 0.0
    deformation_x: float = 0.0
    deformation_y: float = 0.0
    force_patch_kappa: float | None = None
    force_patch_alpha: float | None = None
    pneumatic_trail: float = 0.
    aligning_moment: float = 0.
    aligning_angular_impulse: tuple = (0., 0., 0.)
    contact_steering_work: float = 0.
    steering_lateral_velocity: float = 0.
    elastic_energy: float = 0.0
    material_dissipation: float = 0.0
    road_dissipation: float = 0.0
    elastic_numerical_dissipation: float = 0.0
    frame_dissipation: float = 0.0
    deformation_rate_x: float = 0.0
    deformation_rate_y: float = 0.0
    mechanical_axis: tuple = (0.0, 0.0, 0.0)
    rolling_radius: float | None = None
    gyro_angular_impulse: tuple = (0.0, 0.0, 0.0)
    steering_angular_impulse: tuple = (0.0, 0.0, 0.0)
    steering_work: float = 0.0
    longitudinal_angular_impulse: tuple = (0.0, 0.0, 0.0)
    lateral_angular_impulse: tuple = (0.0, 0.0, 0.0)
    rolling_torque: float = 0.0
    rolling_angular_impulse: float = 0.0
    rolling_dissipation: float = 0.0
    force_rolling_radius: float = 0.0


_DEFAULT_DYNAMICS = DynamicsState()
_DEFAULT_TRACTION = TractionState()
_DEFAULT_STABILITY = StabilityState()


@dataclass(frozen=True)
class CarState:
    position: tuple[float, float, float]
    heading: float = 0.0
    speed: float = 0.0
    pitch: float = 0.0
    roll: float = 0.0
    wheels: tuple[WheelState, ...] = ()
    surface: str = "asphalt"
    steering: float = 0.0
    throttle: float = 0.0
    brake: float = 0.0
    rpm: float = CAR.idle_rpm
    gear: int = 1
    acceleration: float = 0.0
    lateral_acceleration: float = 0.0
    dynamics: DynamicsState = _DEFAULT_DYNAMICS
    active: bool = True
    generation: int = 0
    signal: int = 0
    velocity: tuple[float, float, float] | None = None
    hazards: bool = False
    wheel_contacts: tuple[WheelContactState, ...] = ()
    contact_tick: int = 0
    wheel_dynamics: tuple[WheelDynamicsState, ...] = ()
    brake_states: tuple[BrakeState, ...] = ()
    abs_enabled: bool = False
    tcs_enabled: bool = False
    traction_state: TractionState = _DEFAULT_TRACTION
    esc_enabled: bool = False
    stability_state: StabilityState = _DEFAULT_STABILITY
    powertrain_state: PowertrainState | None = None
    suspension_state: SuspensionState | None = None
    orientation: tuple = (1., 0., 0., 0.)  # 完成物理步的body→world四元数，Hamilton标量在前。
    unsprung_state: UnsprungState | None = None
    braking: bool = False


def forward(heading):
    """Panda heading rotates local +Y toward -X; positive steering means right."""
    angle = math.radians(heading)
    return -math.sin(angle), math.cos(angle), 0.0


def heading_for(x, y):
    return math.degrees(math.atan2(-x, y))
