"""随车保存的驾驶系统配置。"""

from __future__ import annotations

from dataclasses import asdict, dataclass, fields, replace

from chassis_registry import (
    DEFAULT_FEEDBACKS,
    get_chassis_spec,
    is_external_chassis_mode,
)


@dataclass(frozen=True)
class ChassisConfig:
    mode: str = "stock_esc"
    version: str = "v4.0"
    feedback: str = "truth"
    abs_enabled: bool = True
    tcs_enabled: bool = True
    esc_enabled: bool = True

    def __post_init__(self) -> None:
        spec = get_chassis_spec(self.mode, include_incompatible=True)
        if spec is None:
            raise ValueError(f"未知底盘模式：{self.mode!r}")
        if spec.versions:
            if self.version not in spec.versions:
                raise ValueError(f"未知底盘版本：{self.version!r}")
        elif not isinstance(self.version, str):
            raise ValueError(f"未知底盘版本：{self.version!r}")
        allowed_fbs = spec.feedbacks or DEFAULT_FEEDBACKS
        if self.feedback not in allowed_fbs:
            raise ValueError(f"未知底盘反馈：{self.feedback!r}")
        if any(type(flag) is not bool for flag in (self.abs_enabled, self.tcs_enabled, self.esc_enabled)):
            raise ValueError("底盘开关须为布尔值")

    def controller_profile(self) -> dict:
        spec = get_chassis_spec(self.mode, include_incompatible=True)
        if spec is None or not spec.external_takeover:
            return {"mode": self.mode}
        if spec.versions:
            return {"mode": self.mode, "version": self.version, "feedback": self.feedback}
        return {"mode": self.mode, "feedback": self.feedback}


@dataclass(frozen=True)
class VehicleDrivingSystemProfile:
    preset_name: str = "stock"
    handling_mode: str = "game"
    driver_policy_id: str = "none"
    planner_id: str = "none"
    tracker_id: str = "none"
    assist_mode: str = "none"
    shadow_mode_default: bool = False
    chassis: ChassisConfig = ChassisConfig()

    def __post_init__(self) -> None:
        for field in fields(self):
            value = getattr(self, field.name)
            if field.name == "chassis":
                expected = ChassisConfig
            elif field.name == "shadow_mode_default":
                expected = bool
            else:
                expected = str
            if type(value) is not expected:
                raise ValueError(f"驾驶系统字段 {field.name} 类型无效")
        if self.handling_mode not in ("game", "simulation"):
            raise ValueError(f"未知驾驶手感模式：{self.handling_mode!r}")

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> VehicleDrivingSystemProfile:
        if not isinstance(data, dict) or not isinstance(data.get("chassis", {}), dict):
            raise TypeError("驾驶系统与底盘配置须为对象")
        return cls(**{**data, "chassis": ChassisConfig(**data.get("chassis", {}))})

    @classmethod
    def from_legacy(cls, config, controller_profile: dict | None) -> VehicleDrivingSystemProfile:
        chassis = ChassisConfig(
            **(controller_profile or {}),
            abs_enabled=config.braking.abs_enabled,
            tcs_enabled=config.traction.tcs_enabled,
            esc_enabled=config.stability.esc_enabled,
        )
        return cls(preset_name="lab_custom" if is_external_chassis_mode(chassis.mode) else "stock", chassis=chassis)


PRESETS = {
    "stock": VehicleDrivingSystemProfile(),
    "sport": VehicleDrivingSystemProfile(preset_name="sport", handling_mode="simulation"),
    "ai_cruise": VehicleDrivingSystemProfile(preset_name="ai_cruise", driver_policy_id="ppo_highway_44d_v1"),
    "lab_custom": VehicleDrivingSystemProfile(preset_name="lab_custom"),
}


def apply_preset(preset_name: str, current: VehicleDrivingSystemProfile) -> VehicleDrivingSystemProfile:
    if preset_name not in PRESETS:
        raise ValueError(f"未知驾驶系统预设：{preset_name!r}")
    if preset_name == "lab_custom":
        chassis = current.chassis
        if not is_external_chassis_mode(chassis.mode):
            chassis = replace(chassis, mode="coord_abs_dyc", version="v4.0", feedback="sensor_ekf")
        return replace(current, preset_name=preset_name, chassis=chassis)
    return PRESETS[preset_name]
