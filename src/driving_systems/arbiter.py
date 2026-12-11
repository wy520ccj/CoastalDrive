"""校验驾驶系统装配并在每个物理拍仲裁控制权。"""

from dataclasses import dataclass

from chassis_registry import get_chassis_spec
from driving_systems.catalog import ASSIST_MODES, PLANNERS, PRESET_LABELS, TRACKERS, StrategyCatalog
from driving_systems.profile import VehicleDrivingSystemProfile
from vehicle_state import Control

CAREER_LOCKOUT = "生涯赛事仅支持人工驾驶"


@dataclass(frozen=True)
class ValidationResult:
    ok: bool
    errors: tuple[str, ...]
    warnings: tuple[str, ...]
    effective_chassis_flags: dict[str, bool]


def validate_profile_compatibility(
    profile: VehicleDrivingSystemProfile, catalog: StrategyCatalog, *, vehicle_id: str = "*", map_id: str = "*",
) -> ValidationResult:
    errors = []
    notes = []
    chassis = profile.chassis
    spec = get_chassis_spec(chassis.mode, include_incompatible=True)
    external = bool(spec is not None and spec.external_takeover)
    flags = {
        "abs_enabled": chassis.abs_enabled and not external,
        "tcs_enabled": chassis.tcs_enabled,
        "esc_enabled": chassis.esc_enabled and not external,
    }
    if spec is None:
        errors.append(f"未知底盘控制器：{chassis.mode}")
    elif not spec.compatible:
        errors.append(f"{spec.name}：{spec.incompatible_reason}")
    elif external and spec.arbiter_warning:
        notes.append(spec.arbiter_warning)
    valid_presets = (*PRESET_LABELS, "custom")
    for selected, options, label in (
        (profile.preset_name, valid_presets, "预设"),
        (profile.planner_id, PLANNERS, "规划器"),
        (profile.tracker_id, TRACKERS, "跟踪器"),
        (profile.assist_mode, ASSIST_MODES, "局部辅助"),
    ):
        if selected not in options:
            errors.append(f"未知{label}：{selected}")
    if (profile.planner_id == "none") != (profile.tracker_id == "none"):
        errors.append("规划器与跟踪器须成对装配")

    if profile.driver_policy_id != "none":
        entry = catalog.strategies.get(profile.driver_policy_id)
        if entry is None:
            errors.append(f"找不到驾驶策略：{profile.driver_policy_id}")
        elif not entry.compatible:
            errors.append(f"{entry.display_name}：{entry.incompatible_reason}")
        else:
            manifest = entry.manifest
            if manifest["action_contract"] == "direct-2d-v1":
                if profile.planner_id != "none" or profile.tracker_id != "none":
                    errors.append("直接控制策略与规划器或跟踪器冲突")
            elif profile.planner_id != "frenet_lattice" or profile.tracker_id not in manifest["compatible_trackers"]:
                errors.append("所选策略需要 Frenet 格点规划及兼容跟踪器")
            for supported, selected, label in (
                ("supported_vehicles", vehicle_id, "车辆"),
                ("supported_maps", map_id, "地图"),
            ):
                choices = manifest.get(supported, ["*"])
                if selected != "*" and selected not in choices and "*" not in choices:
                    errors.append(f"{entry.display_name} 不支持当前{label}：{selected}")
    if profile.assist_mode in ("acc", "lka") and profile.driver_policy_id != "none":
        notes.append("局部辅助在人工驾驶时启用，AI 接管期间挂起")
    return ValidationResult(not errors, tuple(errors), tuple(notes), flags)


class TakeoverStateMachine:
    AI_STATES = ("BLENDING_TO_AI", "AI_ACTIVE", "BLENDING_TO_MANUAL")
    max_steer_rate = 3.0

    def __init__(self, *, ai_allowed: bool = True) -> None:
        self.ai_allowed = ai_allowed
        self.state = "MANUAL"
        self.blend_alpha = 0.0
        self.notice = ""
        self._last = Control()
        self._blend_from = Control()
        self._elapsed = 0.0
        self._exit_alpha = 0.0

    @property
    def last_control(self) -> Control:
        return self._last

    @property
    def ai_enabled(self) -> bool:
        return self.state in self.AI_STATES

    def request_engage(self, *, ai_ready: bool = True, reason: str = "") -> bool:
        if not self.ai_allowed or not ai_ready:
            self.notice = CAREER_LOCKOUT if not self.ai_allowed else (reason or "请先装配驾驶策略")
            return False
        if self.state in ("BLENDING_TO_AI", "AI_ACTIVE"):
            return True
        self._blend_from = self._last
        self._elapsed = 0.0
        self.blend_alpha = 0.0
        self.state = "BLENDING_TO_AI"
        self.notice = ""
        return True

    def request_disengage(self) -> None:
        if self.state in ("BLENDING_TO_AI", "AI_ACTIVE"):
            self._blend_from = self._last
            self._exit_alpha = self.blend_alpha
            self._elapsed = 0.0
            self.state = "BLENDING_TO_MANUAL"

    def request_shadow(self, *, ai_ready: bool = True, reason: str = "") -> bool:
        if self.state == "SHADOW":
            self.cancel()
            return True
        if not self.ai_allowed or not ai_ready or self.ai_enabled or self.state == "FAILSAFE":
            self.notice = (
                CAREER_LOCKOUT if not self.ai_allowed else "请先恢复人工驾驶"
                if self.ai_enabled or self.state == "FAILSAFE" else (reason or "请先装配驾驶策略")
            )
            return False
        self.state = "SHADOW"
        self.notice = ""
        return True

    def cancel(self, notice: str = "") -> None:
        self.state = "MANUAL"
        self.blend_alpha = 0.0
        self.notice = notice

    def hard_override(self, human: Control, *, keyboard_override: bool = False) -> bool:
        if self.ai_enabled and (
            human.direction < 0 or abs(human.steering) > 0.25 or human.brake > 0.20 or keyboard_override
        ):
            self.cancel("人工已接管驾驶")
            return True
        return False

    def fail(self, reason: str, *, human: Control | None = None) -> Control:
        self.state = "FAILSAFE"
        self.blend_alpha = 0.0
        self.notice = f"驾驶策略运行失败：{reason}"
        self._last = human if human is not None else Control(
            steering=self._last.steering, brake=0.15, allow_auto_reverse=False,
        )
        return self._last

    def step(self, human: Control, ai: Control, dt: float, *, keyboard_override: bool = False) -> Control:
        if self.state == "FAILSAFE":
            self.cancel(self.notice)
        self.hard_override(human, keyboard_override=keyboard_override)
        if not self.ai_enabled:
            self._last = human
            return human
        if dt == 0:
            return self._last

        self._elapsed += dt
        exiting = self.state == "BLENDING_TO_MANUAL"
        if exiting:
            fraction = min(1.0, (self._elapsed + 1e-9) / 0.18)
            self.blend_alpha = self._exit_alpha * (1.0 - fraction)
            start, target = self._blend_from, human
        else:
            fraction = min(1.0, (self._elapsed + 1e-9) / 0.25)
            self.blend_alpha = fraction
            start, target = self._blend_from, ai

        steering = start.steering + fraction * (target.steering - start.steering)
        max_delta = self.max_steer_rate * dt
        steering = max(self._last.steering - max_delta, min(self._last.steering + max_delta, steering))
        accel_start = start.throttle - start.brake
        accel_target = target.throttle - target.brake
        accel = accel_start + fraction * (accel_target - accel_start)
        self._last = Control(steering, max(0.0, accel), max(0.0, -accel), target.direction,
                             allow_auto_reverse=exiting and fraction == 1.0 and target.allow_auto_reverse)
        if fraction == 1.0:
            if not exiting:
                self.state = "AI_ACTIVE"
            elif steering == target.steering:
                self.cancel()
        return self._last
