"""20 Hz 策略与规划、120 Hz 控制权仲裁及局部辅助。"""

import math
from dataclasses import replace

import numpy as np

from ads.controllers.mpc import LateralMPCController
from ads.controllers.pure_pursuit import PurePursuitTracker
from ads.controllers.stanley import StanleyTracker
from ads.planners.frenet_lattice import FrenetLatticePlanner
from ads.scenario import ScenarioSpec, read_game_ego_and_traffic
from ads.stack import encode_vector_obs
from ads.types import GoalSpec, PerceptionFrame
from ads.world_map import RoadSemantics, wrap_angle_deg
from ai.observation import (
    FRONT_RANGE_M,
    REAR_RANGE_M,
    extract_sim_observation_44d,
    road_asphalt_half_width,
)
from ai.rule_policy import RuleBaselinePolicy
from chassis_registry import format_chassis_label
from driver_assist import steering_limit
from driving_systems.arbiter import (
    CAREER_LOCKOUT,
    TakeoverStateMachine,
    validate_profile_compatibility,
)
from driving_systems.catalog import (
    ASSIST_MODES,
    TRACKERS,
    VECTOR_CONTRACTS,
    WEIGHT_FORMATS,
    StrategyCatalog,
    load_model,
)
from driving_systems.profile import VehicleDrivingSystemProfile
from vehicle_state import Control

POLICY_DT = 0.05
_TRACKERS = {"mpc": LateralMPCController, "pure_pursuit": PurePursuitTracker, "stanley": StanleyTracker}
_SPEED_LIMITS = {"coastal-corridor": 33.33, "mountain-touge": 20.0, "metro-interchange": 27.78}


def action_to_control(action: np.ndarray) -> Control:
    """连续转向、加速度动作转为统一控制请求。"""
    steer, accel = np.asarray(action, dtype=float).reshape(2)
    if not np.all(np.isfinite((steer, accel))):
        raise ValueError("策略动作含 NaN/Inf")
    steering, signed_pedal = (float(value) for value in np.clip((steer, accel), -1.0, 1.0))
    return Control(steering, max(0.0, signed_pedal), max(0.0, -signed_pedal), allow_auto_reverse=False)


class FlagshipRoadSemanticsAdapter(RoadSemantics):
    """沿用权威道路的里程、坡度、车道和闭环关系。"""

    def __init__(self, road, map_id: str) -> None:
        super().__init__(
            road, lane_centers=road.lanes, asphalt_half_width=road_asphalt_half_width(road),
            default_speed_limit_mps=_SPEED_LIMITS.get(map_id, 27.78),
            solid_line_s_ranges=((0.0, road.length),) if map_id == "mountain-touge" else (),
        )

    def sample(self, s: float, d: float = 0.0):
        point = self.road.sample_lateral(s, d)
        return replace(point, y=point.y + self.road.origin_y)

    def world_to_frenet(self, x: float, y: float) -> tuple[float, float]:
        from types import SimpleNamespace

        return self.road.locate(SimpleNamespace(position=(x, y - self.road.origin_y)))

    def is_solid_line_crossing(self, s: float, prev_d: float, cur_d: float) -> bool:
        return super().is_solid_line_crossing(s % self.length if self.is_closed else s, prev_d, cur_d)

    def drivable_bounds_at(self, s: float) -> tuple[float, float]:
        width = road_asphalt_half_width(self.road, s)
        return -width, width

    def frame(self, sim) -> PerceptionFrame:
        ego, traffic = read_game_ego_and_traffic(sim, self)
        heading = self.heading_at(ego.s)
        lookahead = (15.0, 35.0, 65.0, 100.0, 140.0)
        return PerceptionFrame(
            timestamp_s=ego.time_s, latency_s=0.0, ego=ego, obstacles=traffic,
            traffic_light=None, speed_limit_mps=self.speed_limit_at(ego.s),
            open_lanes=self.open_lanes_at(ego.s),
            curvatures=tuple(self.curvature_at(ego.s + ds) for ds in lookahead),
            lookahead_headings_rad=tuple(
                math.radians(wrap_angle_deg(self.heading_at(ego.s + ds) - heading)) for ds in lookahead
            ),
        )


class DrivingSystemRuntime:
    def __init__(self, profile: VehicleDrivingSystemProfile, catalog: StrategyCatalog) -> None:
        self.profile = profile
        self.catalog = catalog
        self.takeover = TakeoverStateMachine()
        self.blocked_reason = ""
        self.policy_name = ""
        self.entry = None
        self.policy = None
        self.planner = None
        self.tracker = None
        self.semantics = None
        self.scenario = None
        self._sim = None
        self._manifest = {}
        self._decision_clock = 0.0
        self._held = Control()
        self._last_obs = None
        self._label = ""
        self.trajectory = None
        self.shadow_control = Control()
        self.assist_active = False
        self._pending_failure = ""
        self.validation = validate_profile_compatibility(profile, catalog)

    @property
    def ai_ready(self) -> bool:
        return not self.blocked_reason and (self.policy is not None or self.planner is not None)

    @property
    def has_current_decision(self) -> bool:
        return self._last_obs is not None

    @property
    def ai_label(self) -> str:
        return self._label or self.policy_name

    def bind(self, sim, *, vehicle_id: str, map_id: str, ai_allowed: bool, native: bool = True) -> None:
        self._sim = sim
        self.takeover = TakeoverStateMachine(ai_allowed=ai_allowed)
        self.entry = self.catalog.strategies.get(self.profile.driver_policy_id)
        self.validation = validate_profile_compatibility(self.profile, self.catalog, vehicle_id=vehicle_id, map_id=map_id)
        self.blocked_reason = "；".join(self.validation.errors)
        self.policy = self.planner = self.tracker = None
        self.semantics = self.scenario = None
        self.policy_name = ""
        self._manifest = {}
        self._pending_failure = ""
        self._clear_decision()
        if not native:
            self.blocked_reason = self.blocked_reason or "当前模式暂不支持驾驶辅助"
            return
        if self.profile.assist_mode != "none" or self.profile.driver_policy_id != "none":
            self.semantics = FlagshipRoadSemanticsAdapter(sim.road, map_id)
        if self.blocked_reason:
            return
        if self.profile.driver_policy_id == "none":
            self.blocked_reason = "请先装配驾驶策略"
            return

        entry = self.entry
        self._manifest = entry.manifest
        self.policy_name = entry.display_name
        try:
            if self._manifest["runtime_format"] in WEIGHT_FORMATS:
                self.policy = load_model(entry)
            elif self._manifest["runtime_format"] == "builtin_rule":
                self.policy = RuleBaselinePolicy(
                    cruise_speed_mps=self.semantics.default_speed_limit_mps,
                    vehicle_config=sim.config, input_config=sim.input_config, allow_lane_changes=map_id != "mountain-touge",
                )
        except (ValueError, OSError) as exc:
            self.blocked_reason = f"{entry.display_name}：{exc}"
            return

        if self.profile.planner_id != "none" or self._manifest.get("observation_contract") in VECTOR_CONTRACTS:
            sem = self.semantics
            finish_s = sem.length if sem.is_closed else 1_000_000.0
            self.scenario = ScenarioSpec(
                id=map_id, name=map_id, domain="highway", description="", map_id=map_id,
                lane_centers=sem.lane_centers, asphalt_half_width=sem.asphalt_half_width,
                speed_limit_mps=sem.default_speed_limit_mps, goal=GoalSpec(target_s=finish_s),
            )
        if self.profile.planner_id == "frenet_lattice":
            self.planner = FrenetLatticePlanner()
            self.tracker = _TRACKERS[self.profile.tracker_id]()
            self.tracker.input_config = sim.input_config
            self.planner.reset(self.scenario, sem)
            self.tracker.reset(sim.config)

        if ai_allowed and self.profile.shadow_mode_default:
            self.toggle_shadow()

    def _clear_decision(self) -> None:
        self._decision_clock = 0.0
        self._last_obs = None
        self._held = Control()
        self._label = ""
        self.shadow_control = Control()
        self.trajectory = None
        self.assist_active = False

    def _reset_decision(self) -> None:
        self._clear_decision()
        if isinstance(self.policy, RuleBaselinePolicy):
            sem = self.semantics
            current_lane = sem.nearest_lane_index(self._sim._raw.road_lateral)
            self.policy.reset(lane_center=sem.lane_centers[current_lane])
        if self.planner is not None:
            self.planner.reset(self.scenario, self.semantics)
            self.tracker.reset(self._sim.config)

    def toggle_ai(self) -> bool:
        if self.takeover.state in ("BLENDING_TO_AI", "AI_ACTIVE"):
            self.takeover.request_disengage()
            return True
        allowed = self.takeover.request_engage(ai_ready=self.ai_ready, reason=self.blocked_reason)
        if allowed:
            self._reset_decision()
        return allowed

    def toggle_shadow(self) -> bool:
        allowed = self.takeover.request_shadow(ai_ready=self.ai_ready, reason=self.blocked_reason)
        if allowed:
            self._reset_decision()
        return allowed

    def cancel(self, notice: str = "") -> None:
        self._pending_failure = ""
        self.takeover.cancel(notice)
        self._clear_decision()

    def fail_next_tick(self, reason: str) -> None:
        self._pending_failure = reason

    def _observe(self) -> np.ndarray:
        assert self._sim is not None
        return extract_sim_observation_44d(self._sim)

    def _decide(self) -> Control:
        frame = self.semantics.frame(self._sim) if self.planner is not None or self._manifest.get(
            "observation_contract"
        ) in VECTOR_CONTRACTS else None
        self._last_obs = self._observe()
        action = None
        if self.policy is not None:
            obs = self._last_obs
            if self._manifest["observation_contract"] in VECTOR_CONTRACTS:
                obs = encode_vector_obs(frame, self.scenario, self.semantics)
            if not np.all(np.isfinite(obs)):
                raise ValueError("策略观测含 NaN/Inf")
            if self._manifest["runtime_format"] == "numpy_mlp_v1":
                action, label = self.policy.predict(obs)
            else:
                action, label = self.policy.predict(obs, dt=POLICY_DT)
            action = np.asarray(action, dtype=float).reshape(2)
            control = action_to_control(action)
            action = np.clip(action, -1.0, 1.0)
            if label and label not in ("AI 巡航", self.policy_name):
                self._label = f"{self.policy_name} · {label}"
            else:
                self._label = self.policy_name
            if self._manifest["action_contract"] == "direct-2d-v1":
                return control

        if action is None:
            trajectory = self.planner.plan(frame, self.semantics)
        else:
            trajectory = self.planner.plan(
                frame, self.semantics, residual_d=float(action[0]) * 3.0,
                speed_scale=0.90 + float(action[1]) * 0.35,
            )
        self.trajectory = trajectory
        behavior = trajectory.behavior_label
        if behavior and behavior != self.policy_name:
            self._label = f"{self.policy_name} · {behavior}" if self.policy_name else behavior
        else:
            self._label = self.policy_name
        return self.tracker.compute(frame.ego, trajectory, POLICY_DT)

    def step(
        self,
        human: Control,
        dt: float,
        *,
        keyboard_override: bool = False,
        control_link_alive: bool = True,
    ) -> Control:
        machine = self.takeover
        self.assist_active = False
        if not control_link_alive:
            if machine.state != "MANUAL":
                self.cancel("控制连接中断，已退出智驾")
            safe = Control(direction=human.direction, allow_auto_reverse=False)
            return machine.step(safe, Control(), dt)
        reversing = machine.ai_enabled and self._sim._raw.speed < -0.2
        if machine.hard_override(human, keyboard_override=keyboard_override or reversing):
            self._clear_decision()
            self._pending_failure = ""
            return machine.step(human, self._held, dt)
        if self._pending_failure:
            reason = self._pending_failure
            self._pending_failure = ""
            return machine.fail(reason)
        state = machine.state
        if state in ("BLENDING_TO_AI", "AI_ACTIVE", "SHADOW"):
            self._decision_clock += dt
            if self._last_obs is None or self._decision_clock >= POLICY_DT - 1e-9:
                self._decision_clock = 0.0 if self._last_obs is None else max(
                    0.0, (self._decision_clock + 1e-9) % POLICY_DT - 1e-9,
                )
                try:
                    self._held = self._decide()
                    if not all(math.isfinite(v) for v in (self._held.steering, self._held.throttle, self._held.brake)):
                        raise ValueError("策略控制含 NaN/Inf")
                except (ArithmeticError, RuntimeError, ValueError) as exc:
                    self._clear_decision()
                    return machine.fail(str(exc), human=human if state == "SHADOW" else None)
            if state == "SHADOW":
                self.shadow_control = self._held
        if (
            state == "MANUAL" and machine.ai_allowed and self.semantics is not None
            and self.profile.assist_mode != "none" and human.direction > 0
        ):
            assisted = self._manual_assist(human, dt, keyboard_override=keyboard_override)
            self.assist_active = assisted != replace(human, allow_auto_reverse=assisted.allow_auto_reverse)
            human = assisted
        control = machine.step(human, self._held, dt, keyboard_override=keyboard_override)
        if machine.state == "MANUAL" and state != "MANUAL":
            self._clear_decision()
        return control

    def _manual_assist(self, human: Control, dt: float, *, keyboard_override: bool) -> Control:
        sim, sem = self._sim, self.semantics
        raw = sim._raw
        s, d, v = float(raw.road_s), float(raw.road_lateral), float(raw.speed)
        lane = sem.lane_centers[sem.nearest_lane_index(d)]
        if not raw.on_asphalt or v < -0.2:
            return human
        if self.profile.assist_mode == "acc":
            if human.brake > 0 or human.throttle > 0:
                return human
            target = sem.speed_limit_at(s)
            for t in raw.traffic[:raw.traffic_count]:
                distance = sem.delta_s(t.s, s)
                if t.active and 0.0 <= distance < 104.3 and abs(t.lateral - d) < 1.9:
                    gap = distance - 4.3
                    target = min(target, t.speed + (gap - 5.0 - 1.5 * v) / 1.5)
            for ahead in (12.0, 28.0, 55.0):
                curve = max(0.001, abs(sem.curvature_at(s + ahead)))
                target = min(target, math.sqrt(2.4 * min(1.0, sim.effective_asphalt_mu()) / curve + 3.0 * ahead))
            accel = (max(0.0, target) - v) * 0.8 + 9.81 * math.tan(math.radians(raw.road_grade))
            if target <= 0.0:
                accel = min(accel, 0.0)
            return replace(human, throttle=min(0.55, max(0.0, accel / 2.8)),
                           brake=min(0.65, max(0.0, -accel / 7.5)), allow_auto_reverse=False)
        heading_error = wrap_angle_deg(raw.heading - sem.heading_at(s))
        if keyboard_override or abs(human.steering) > 0.25 or v < 2.0 or abs(heading_error) > 50:
            return human
        target = sem.sample(s + 4.0 + v * 0.5, lane)
        dx = target.x - raw.ref_position[0]
        dy = target.y - raw.ref_position[1] - raw.origin_y
        alpha = wrap_angle_deg(math.degrees(math.atan2(-dx, dy)) - raw.heading)
        delta = math.atan2(2.0 * sim.config.wheelbase * math.sin(math.radians(alpha)), max(1.0, math.hypot(dx, dy)))
        limit = max(1.0, steering_limit(v, sim.config, sim.input_config))
        steer = float(np.clip(human.steering - math.degrees(delta) / limit, -1.0, 1.0))
        previous = self.takeover.last_control.steering
        max_change = self.takeover.max_steer_rate * dt
        return replace(human, steering=float(np.clip(steer, previous - max_change, previous + max_change)))

    def status(self) -> dict:
        machine = self.takeover
        shadow = self.shadow_control
        chassis = self.profile.chassis
        chassis_label = format_chassis_label(chassis.mode, chassis.version, chassis.feedback)
        if self.policy_name:
            if self.profile.tracker_id in _TRACKERS:
                stack_label = f"{self.policy_name} ({TRACKERS[self.profile.tracker_id]})"
            else:
                stack_label = self.policy_name
        elif self.profile.assist_mode in ("acc", "lka"):
            stack_label = ASSIST_MODES[self.profile.assist_mode]
        else:
            stack_label = "纯人工驾驶"
        return {
            "control_state": machine.state,
            "blend_alpha": machine.blend_alpha,
            "shadow_steer": shadow.steering,
            "shadow_throttle": shadow.throttle,
            "shadow_brake": shadow.brake,
            "ai_ready": self.ai_ready,
            "ai_allowed": machine.ai_allowed,
            "ai_blocked_reason": CAREER_LOCKOUT if not machine.ai_allowed else self.blocked_reason,
            "active_policy_name": self.policy_name,
            "active_stack_label": stack_label,
            "chassis_label": chassis_label,
            "shadow_active": machine.state == "SHADOW",
            "notice": machine.notice or "；".join(self.validation.warnings),
        }

    def build_xray_packet(self, map_name: str) -> str:
        obs = self._last_obs
        if obs is None or not (self.takeover.ai_enabled or self.takeover.state == "SHADOW"):
            return "AIXRAY 0\n"
        mode = 2 if self.takeover.state == "SHADOW" else 1
        ctrl = self._held
        gaps = tuple(float(obs[i]) * FRONT_RANGE_M for i in (32, 28, 36))
        closing = -float(obs[29]) * 40.0
        ttc = min(99.0, max(0.0, (gaps[1] - 4.3) / closing)) if closing > 0.5 else 99.0
        rear_gap = float(obs[40]) * REAR_RANGE_M
        curvature = tuple(float(obs[i]) / 50.0 for i in (23, 24, 25))
        label, name = (" ".join(text.replace("|", "/").split()) for text in (self.ai_label, map_name))
        # 协议保留原字段位置供前端解析，旧训练字段统一填零。
        return (
            f"AIXRAY {mode} {ctrl.steering:.3f} {ctrl.throttle - ctrl.brake:.3f} "
            f"{float(obs[0]) * 180.0:.1f} {float(obs[27]):.2f} {ttc:.2f} "
            f"{gaps[0]:.1f} {gaps[1]:.1f} {gaps[2]:.1f} {REAR_RANGE_M:.1f} {rear_gap:.1f} {REAR_RANGE_M:.1f} "
            f"0 0 0 0 0 {curvature[0]:.4f} {curvature[1]:.4f} {curvature[2]:.4f} 0 {label}|{name}\n"
        )

    def build_traj_points(self) -> tuple[int, tuple[tuple[float, float, float], ...]]:
        if self._last_obs is None or not (self.takeover.ai_enabled or self.takeover.state == "SHADOW"):
            return 0, ()
        sem = self.semantics
        if self.trajectory is not None:
            points = self.trajectory.points[:16]
            mode = 2 if self.trajectory.is_emergency else int(bool(points) and abs(points[0].d - points[-1].d) > 1.35)
            return mode, tuple((p.x, p.y, sem.sample(p.s, p.d).z) for p in points)
        sim, command = self._sim, self._held
        raw = sim._raw
        x, y = raw.ref_position[0], raw.ref_position[1] + raw.origin_y
        heading, speed, s = math.radians(raw.heading), max(0.0, raw.speed), raw.road_s
        points = []
        for _ in range(12):
            limit = steering_limit(speed, sim.config, sim.input_config)
            steer = math.radians(-command.steering * limit)
            heading += speed * math.tan(steer) / sim.config.wheelbase * 0.135
            speed = max(0.0, speed + (3.8 * command.throttle - 7.5 * command.brake) * 0.135)
            distance = speed * 0.135
            x -= math.sin(heading) * distance
            y += math.cos(heading) * distance
            s += math.cos(heading - math.radians(sem.heading_at(s))) * distance
            road_point = sem.sample(s)
            angle = math.radians(road_point.heading)
            d = (x - road_point.x) * math.cos(angle) + (y - road_point.y) * math.sin(angle)
            points.append((x, y, sem.sample(s, d).z))
        mode = 2 if command.brake > 0.35 else int(abs(command.steering) > 0.16)
        return mode, tuple(points)
