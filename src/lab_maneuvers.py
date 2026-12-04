"""平面研究工况、闭环定圆入弯与可配置稳态判据；只生成真实执行器输入。"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass

from vehicle_config import body_center
from vehicle_state import FIXED_DT, VehicleCommand

CIRCLE_BRAKING_MANEUVERS = ("cornering_braking", "mu_jump_cornering_braking", "steady_cornering_braking")
CIRCLE_MANEUVERS = ("constant_radius", "quasi_steady_circle", *CIRCLE_BRAKING_MANEUVERS)
PATH_MANEUVERS = (*CIRCLE_MANEUVERS, "double_lane_change")
WHEELS = ("fl", "fr", "rl", "rr")
ISO_3888_2_ENTRY_LEAD_M = 10.
ISO_3888_2_CONE_RADIUS_M = .15
ISO_3888_2_SPANS = ((0., 12.), (12., 25.5), (25.5, 36.5), (36.5, 49.), (49., 61.))
FISHHOOK_RECOVERY_S = .5


def fishhook_completed(rows):
    """回正阶段的首个样本对应开始回正的控制拍。"""
    if not rows or rows[-1].get("phase") != "recovery":
        return False
    recovery_start = next(row["time"] for row in rows if row.get("phase") == "recovery")
    return rows[-1]["time"] - recovery_start >= FISHHOOK_RECOVERY_S - 1e-9


def _cone_reach(config):
    _, body_y, _ = body_center(config)
    return (math.hypot(config.collision_half_width, config.collision_half_length + abs(body_y))
            + ISO_3888_2_CONE_RADIUS_M)


def iso_3888_2_finish_distance(config):
    """车尾与末排桩桶分离后才结束，涵盖仍可能碰桩的退出瞬态。"""
    return ISO_3888_2_ENTRY_LEAD_M + ISO_3888_2_SPANS[-1][1] + _cone_reach(config)


def _iso_3888_2_lanes(config):
    width = 2 * config.collision_half_width
    entry_half = (1.1 * width + .25) / 2
    offset_width = width + 1.
    offset_right = -entry_half - 1.
    exit_width = max(1.3 * width + .25, 3.)
    return ((-entry_half, entry_half), (offset_right - offset_width, offset_right),
            (entry_half - exit_width, entry_half))


def iso_3888_2_corridor(config, origin):
    """返回 (段号, 左边界两端, 右边界两端) 与 (桩号, 段号, 侧别, x, y)。"""
    x0, y0 = origin[:2]
    y0 += ISO_3888_2_ENTRY_LEAD_M
    entry, offset, exit_lane = _iso_3888_2_lanes(config)
    ends = ((entry, entry), (entry, offset), (offset, offset), (offset, exit_lane), (exit_lane, exit_lane))
    sections, cones = [], []
    for section, ((start, end), (lane_start, lane_end)) in enumerate(zip(ISO_3888_2_SPANS, ends, strict=True), 1):
        left, right = (((x0 + a, y0 + start), (x0 + b, y0 + end))
                       for a, b in zip(lane_start, lane_end, strict=True))
        sections.append((section, left, right))
        if section % 2:
            intervals = math.ceil((end - start) / 2.)
            # 桩桶底圆与走廊边界相切，底圆中心位于走廊外侧。
            for side, boundary, sign in (("left", left, -1), ("right", right, 1)):
                cone_x = boundary[0][0] + sign * ISO_3888_2_CONE_RADIUS_M
                for i in range(intervals + 1):
                    cones.append((f"{section}-{side}-{i + 1}", section, side,
                                  cone_x, y0 + start + (end - start) * i / intervals))
    return tuple(sections), tuple(cones)


def iso_3888_2_centerline(y_rel, config):
    """按车辆出生点的纵向距离返回横向偏移。"""
    s = y_rel - ISO_3888_2_ENTRY_LEAD_M
    entry, offset, exit_lane = (sum(lane) / 2 for lane in _iso_3888_2_lanes(config))
    for index, (start, end) in enumerate(ISO_3888_2_SPANS[1::2]):
        before, after = (entry, offset) if index == 0 else (offset, exit_lane)
        if s <= start:
            return before
        if s < end:
            return before + (after - before) * _smooth_transition(s, start, end)
    return exit_lane


def _smooth_transition(y, start, end):
    u = max(0., min(1., (y - start) / (end - start)))
    return u**3 * (10. - 15. * u + 6. * u*u)


def iso_3888_2_steering(state, initial, config):
    """由近、中、远三点估计前方曲率，反馈横向、航向和横摆率误差。"""
    x = state.position[0] - initial.position[0]
    y = state.position[1] - initial.position[1]
    if y < ISO_3888_2_ENTRY_LEAD_M:
        return 0.

    # 通过桶列时使用内侧净空，给车身偏航留出余量。
    entry, offset, exit_lane = (sum(lane) / 2 for lane in _iso_3888_2_lanes(config))
    bias = .27
    entry -= .3 * bias
    offset += bias
    exit_lane -= .8 * bias
    lead_y = ISO_3888_2_ENTRY_LEAD_M
    entry_end, offset_start = ISO_3888_2_SPANS[1]
    offset_end, exit_start = ISO_3888_2_SPANS[3]

    def line(distance):
        settle = _smooth_transition(distance, lead_y, lead_y + 8.)
        left = _smooth_transition(distance, lead_y + entry_end - 2.7, lead_y + offset_start + 1.55)
        right = _smooth_transition(distance, lead_y + offset_end - 1.5, lead_y + exit_start + 2.45)
        return entry * settle + (offset - entry) * left + (exit_lane - offset) * right

    vx, vy = state.velocity[:2]
    forward_speed = max(1., vy)
    preview = min(8., .255 * forward_speed)
    near, mid, far = (line(y + preview + d) for d in (-2., 0., 2.))
    slope = (far - near) / 4.
    curvature = (near - 2. * mid + far) / (4. * (1. + slope*slope)**1.5)
    heading = math.radians(state.heading)
    velocity_heading = -math.atan2(vx, vy)
    reference_heading = math.atan(line(y + .5) - line(y - .5))
    heading_error = .35 * heading + .65 * velocity_heading + reference_heading
    steer = (math.degrees(math.atan(config.wheelbase * curvature))
             + .74 * forward_speed**2 * curvature
             + 5.25 * (line(y) - x)
             + .55 * math.degrees(heading_error)
             + 17. * (state.dynamics.yaw_rate + forward_speed * curvature))
    return max(-config.steering_degrees, min(config.steering_degrees, steer))


def evaluate_iso_3888_2_cones(snapshots, config):
    """在每个快照的车体坐标中计算桩桶圆与车身矩形的净空。"""
    initial = snapshots[0]
    sections, cones = iso_3888_2_corridor(config, initial.player.position)
    entry_y = sections[0][1][0][1]
    exit_y = sections[-1][1][1][1]
    # 车须依次从三组桩桶之间驶出，绕过整组桶列不算完成。
    gates = tuple((left[1][1], left[1][0], right[1][0]) for _, left, right in sections[::2])
    next_gate = 0
    previous_x, previous_y = initial.player.position[:2]
    entry_speed = exit_speed = None
    min_clearance = math.inf
    _, body_y, _ = body_center(config)
    radius = ISO_3888_2_CONE_RADIUS_M
    reach = _cone_reach(config)
    hits = {}
    for snapshot in snapshots:
        player = snapshot.player
        x, y, _ = player.position
        if entry_speed is None and y >= entry_y:
            entry_speed = math.hypot(*player.velocity[:2]) * 3.6
        if exit_speed is None and entry_speed is not None and y >= exit_y:
            exit_speed = math.hypot(*player.velocity[:2]) * 3.6
        if next_gate < len(gates):
            gate_y, left, right = gates[next_gate]
            if previous_y < gate_y <= y:
                crossing_x = previous_x + (x - previous_x) * (gate_y - previous_y) / (y - previous_y)
                if left <= crossing_x <= right:
                    next_gate += 1
        previous_x, previous_y = x, y
        angle = math.radians(player.heading)
        sin_h, cos_h = math.sin(angle), math.cos(angle)
        for cone_id, section, _, cone_x, cone_y in cones:
            dy = cone_y - y
            if abs(dy) - reach > max(0., min_clearance):
                continue
            dx = cone_x - x
            lateral = abs(dx * cos_h + dy * sin_h) - config.collision_half_width
            longitudinal = abs(-dx * sin_h + dy * cos_h - body_y) - config.collision_half_length
            clearance = math.hypot(max(0., lateral), max(0., longitudinal)) - radius
            min_clearance = min(min_clearance, clearance)
            if clearance <= 0. and cone_id not in hits:
                hits[cone_id] = {"cone_id": cone_id, "section": section, "time_s": snapshot.time - initial.time}
    completed = next_gate == len(gates)
    return {"cone_hits": list(hits.values()), "hit_count": len(hits), "min_clearance_m": min_clearance,
            "completed_corridor": completed, "entry_speed_kph": entry_speed, "exit_speed_kph": exit_speed,
            "passed": completed and not hits}


def sine_with_dwell_steering(time, options):
    tau = time - options.onset
    period = 1. / options.sine_freq_hz
    pause_start = .75 * period
    if tau < 0. or tau >= period + options.dwell_s:
        return 0.
    if pause_start <= tau < pause_start + options.dwell_s:
        return -options.steering_deg
    phase_time = tau - options.dwell_s if tau >= pause_start else tau
    return options.steering_deg * math.sin(math.tau * options.sine_freq_hz * phase_time)


def chirp_steering(time, options):
    tau = time - options.onset
    if tau < 0.:
        return 0.
    sweep_s = max(options.duration - options.onset, 1.)
    frequency_delta = options.chirp_end_hz - options.sine_freq_hz
    return options.steering_deg * math.sin(math.tau * (options.sine_freq_hz * tau
                                                       + frequency_delta * tau**2 / (2 * sweep_s)))


@dataclass(frozen=True)
class SteadyStateCriteria:
    """弯道制动前稳态圆周入弯判据（可配置、可记录；参考 ISO 7975 开环思路，非标准合规认证）。"""

    window_s: float = 1.0
    min_approach_s: float = 2.0
    max_entry_s: float = 15.0
    max_speed_err_mps: float = 0.35
    max_radius_err_m: float = 0.50
    max_yaw_rate_err_rel: float = 0.05
    max_yaw_rate_span_radps: float = 0.015
    max_long_accel_mps2: float = 0.25
    max_yaw_accel_radps2: float = 0.08
    max_beta_rate_degps: float = 1.5
    max_abs_beta_deg: float = 10.0
    max_abs_kappa: float = 0.15
    derivative_span_s: float = 0.10

    def __post_init__(self):
        for name, val in (
            ("window_s", self.window_s),
            ("min_approach_s", self.min_approach_s),
            ("max_entry_s", self.max_entry_s),
            ("max_speed_err_mps", self.max_speed_err_mps),
            ("max_radius_err_m", self.max_radius_err_m),
            ("max_yaw_rate_err_rel", self.max_yaw_rate_err_rel),
            ("max_yaw_rate_span_radps", self.max_yaw_rate_span_radps),
            ("max_long_accel_mps2", self.max_long_accel_mps2),
            ("max_yaw_accel_radps2", self.max_yaw_accel_radps2),
            ("max_beta_rate_degps", self.max_beta_rate_degps),
            ("max_abs_beta_deg", self.max_abs_beta_deg),
            ("max_abs_kappa", self.max_abs_kappa),
            ("derivative_span_s", self.derivative_span_s),
        ):
            if not math.isfinite(val) or val <= 0.0:
                raise ValueError(f"稳态判据 {name} 须为有限正数")
        if self.max_entry_s < self.min_approach_s + self.window_s:
            raise ValueError("稳态最大入弯时长 max_entry_s 须不小于 min_approach_s + window_s")


def cruise_gear_for_speed(speed_mps: float, config, target_rpm: float = 3200.0) -> int:
    """按目标车速选择合适巡航挡位，避免高速从空挡自动挂入 1 挡反拖后轮。"""
    best_gear, best_err = 1, math.inf
    redline_cap = float(config.engine_redline_rpm) * 0.85
    for idx, ratio in enumerate(config.gear_ratios, start=1):
        rpm = (abs(speed_mps) / float(config.wheel_radius)) * float(ratio) * float(config.final_drive) * 60.0 / math.tau
        if rpm <= redline_cap:
            err = abs(rpm - target_rpm)
            if err < best_err:
                best_gear, best_err = idx, err
    return best_gear


def bump_geometry(options, origin, config):
    """真实实体和视窗标记共用几何，左轮轨迹上固定矩形凸起。"""
    half = (.24, options.bump_length_m/2, options.bump_height_m/2)
    center = (origin[0]-config.wheel_track_widths[0]/2,
              origin[1]+options.bump_distance_m+half[1], half[2])
    return center, half


def lane_offset(distance):
    """3.5m参考双移线：20m入段、30m横移、20m保持、30m回线。"""
    if distance < 20:
        return 0.
    if distance < 50:
        fraction = (distance-20)/30
        return 3.5*fraction*fraction*(3-2*fraction)
    if distance < 70:
        return 3.5
    if distance < 100:
        fraction = (distance-70)/30
        return 3.5*(1-fraction*fraction*(3-2*fraction))
    return 0.


def target_point(options, state, initial):
    x, y, _ = state.position
    x0, y0, _ = initial.position
    preview = max(6., abs(state.speed)*1.2)
    if options.maneuver in CIRCLE_MANEUVERS:
        center_x, center_y = x0+options.radius_m, y0
        phase = math.atan2(y-center_y, center_x-x)+preview/options.radius_m
        return center_x-options.radius_m*math.cos(phase), center_y+options.radius_m*math.sin(phase)
    return x0+lane_offset(y-y0+preview), y+preview


def target_speed_mps(options, elapsed=0.):
    """准稳态定圆扫点按时长线性缓增车速，其余路径工况保持恒定目标车速。"""
    if options.maneuver == "quasi_steady_circle":
        fraction = min(1., max(0., elapsed) / max(options.duration, 1.))
        return (options.speed_kph + (options.sweep_end_kph - options.speed_kph) * fraction) / 3.6
    return options.speed_kph / 3.6


def path_command(options, state, initial, config, speed_integral=0., target_speed=None):
    target_x, target_y = target_point(options, state, initial)
    dx, dy = target_x-state.position[0], target_y-state.position[1]
    angle = math.radians(state.heading)
    lateral = dx*math.cos(angle)+dy*math.sin(angle)
    curvature = 2*lateral/(dx*dx+dy*dy)
    steering = math.degrees(math.atan(config.wheelbase*curvature))
    steering = max(-config.steering_degrees, min(config.steering_degrees, steering))
    desired_speed = options.speed_kph/3.6 if target_speed is None else target_speed
    error = desired_speed-state.speed
    throttle = max(0., min(1., .12+.20*error+speed_integral))
    brake = max(0., min(1., -.12*error)) if error < -1. else 0.
    return VehicleCommand(steering=steering, throttle=throttle, brake=brake, direction=1)


def steady_circle_step(options, state, initial, config, speed_integral, radial_integral, dt=FIXED_DT,
                       *, target_speed=None, gear=None):
    """闭环稳态定圆入弯控制器：几何阿克曼前馈 + 径向误差 PI + 切向航向反馈 + 车速 PI。

    定圆几何与 constant_radius 一致（右转，圆心位于 (x0 + R, y0)），消除纯追踪高速稳态外漂。
    """
    radius = float(options.radius_m)
    x, y, _ = state.position
    x0, y0, _ = initial.position
    cx, cy = x0 + radius, y0
    rx, ry = x - cx, y - cy
    r_actual = math.hypot(rx, ry)
    radial_err = r_actual - radius  # >0 表示偏出圆外，需增大右转角

    if r_actual > 1e-6:
        # 右转顺时针单位切向量（起点 rx=-R, ry=0 时切向量为 (0, +1)）
        tx, ty = ry / r_actual, -rx / r_actual
    else:
        tx, ty = 0.0, 1.0

    heading_rad = math.radians(state.heading)
    fx, fy = -math.sin(heading_rad), math.cos(heading_rad)
    # t × f > 0 表示车头偏向切线左侧（圆外），需增大右转角
    heading_err_rad = math.atan2(tx * fy - ty * fx, tx * fx + ty * fy)

    # 基于运动学二阶极点配置（ωn=0.75 rad/s, ζ=0.90）按轴距 L 与车速 v 自适应缩放增益，
    # 保证 40–80 km/h 与紧弯定圆下均接近临界阻尼、无高速振荡，并由积分项消除稳态径向偏置。
    vx_w, vy_w = float(state.velocity[0]), float(state.velocity[1])
    speed_mps = max(3.0, math.hypot(vx_w, vy_w))
    wheelbase = float(config.wheelbase)
    omega_n, zeta = 0.75, 0.90
    kr_deg = math.degrees(wheelbase * (omega_n ** 2) / (speed_mps ** 2))
    kpsi_deg = math.degrees(2.0 * zeta * omega_n * wheelbase / speed_mps)
    ki_deg = math.degrees(0.28 * wheelbase * (omega_n ** 3) / (speed_mps ** 2))

    # radial_integral 直接保存积分转向角补偿量（deg），限幅 ±10° 以覆盖高侧向加速度不足转向需求
    if abs(radial_err) < 6.0:
        new_radial_integral = max(-10.0, min(10.0, radial_integral + ki_deg * radial_err * dt))
    else:
        new_radial_integral = radial_integral
    ackermann_deg = math.degrees(math.atan(wheelbase / radius))
    steering = ackermann_deg + kr_deg * radial_err + new_radial_integral + kpsi_deg * heading_err_rad
    steering = max(-config.steering_degrees, min(config.steering_degrees, steering))

    desired_speed = options.speed_kph / 3.6 if target_speed is None else float(target_speed)
    horiz_speed = math.hypot(*state.velocity[:2])
    speed_err = desired_speed - horiz_speed
    new_speed_integral = max(-0.25, min(0.75, speed_integral + 0.25 * speed_err * dt))
    throttle_raw = 0.12 + 0.32 * speed_err + new_speed_integral
    throttle = max(0.0, min(1.0, throttle_raw))
    brake = max(0.0, min(0.25, -0.15 * speed_err)) if speed_err < -0.6 else 0.0

    selected_gear = cruise_gear_for_speed(desired_speed, config) if gear is None else int(gear)
    cmd = VehicleCommand(steering=steering, throttle=throttle, brake=brake,
                         direction=1, gear=selected_gear, clutch=1.0)
    return cmd, new_speed_integral, new_radial_integral


DEFAULT_STEADY_CRITERIA = SteadyStateCriteria()


def evaluate_steady_circle_window(samples, target_speed_mps: float, target_radius_m: float,
                                  criteria: SteadyStateCriteria = DEFAULT_STEADY_CRITERIA) -> dict:
    """在末尾连续 criteria.window_s 窗口内评估圆周稳态是否达标，返回逐项测量值与失败原因。"""
    if len(samples) < 4:
        return {
            "passed": False,
            "failed_checks": ["insufficient_samples"],
            "measured": {},
            "criteria": asdict(criteria),
        }
    end_t = float(samples[-1]["time"])
    start_t = end_t - criteria.window_s - 1e-9
    if end_t < criteria.min_approach_s - 1e-9 or samples[0]["time"] > start_t + 1e-6:
        return {
            "passed": False,
            "failed_checks": ["window_too_short"],
            "measured": {"elapsed_s": end_t},
            "criteria": asdict(criteria),
        }

    # 取窗口起点下标；额外保留前导 span 样本用于平滑有限差分导数
    span_ticks = max(1, round(criteria.derivative_span_s / FIXED_DT))
    win_start = next((i for i, r in enumerate(samples) if r["time"] >= start_t), len(samples))
    if len(samples) - win_start < max(2, round(criteria.window_s / FIXED_DT)):
        return {
            "passed": False,
            "failed_checks": ["window_samples_insufficient"],
            "measured": {"elapsed_s": end_t},
            "criteria": asdict(criteria),
        }

    window = samples[win_start:]
    target_yaw_abs = abs(target_speed_mps) / float(target_radius_m)

    speed_errs = [abs(float(r["horizontal_speed"]) - target_speed_mps) for r in window]
    radius_errs = [abs(float(r["path_error"])) for r in window if r["path_error"] is not None]
    yaw_abs = [abs(float(r["yaw"])) for r in window]
    yaw_rel_errs = [abs(val - target_yaw_abs) / max(target_yaw_abs, 1e-6) for val in yaw_abs]
    yaw_span = max(yaw_abs) - min(yaw_abs)
    long_accels = [abs(float(r["ax"])) for r in window]
    betas = [float(r["beta"]) for r in window if r["beta"] is not None]
    kappas = [abs(float(r[f"kappa_{w}"])) for r in window for w in WHEELS if r.get(f"kappa_{w}") is not None]

    yaw_accels = []
    beta_rates = []
    for idx in range(max(span_ticks, win_start), len(samples)):
        dt_span = float(samples[idx]["time"]) - float(samples[idx - span_ticks]["time"])
        if dt_span <= 0.0:
            continue
        yaw_accels.append(abs(float(samples[idx]["yaw"]) - float(samples[idx - span_ticks]["yaw"])) / dt_span)
        b_cur = samples[idx].get("beta")
        b_prev = samples[idx - span_ticks].get("beta")
        if b_cur is not None and b_prev is not None:
            beta_rates.append(abs(float(b_cur) - float(b_prev)) / dt_span)

    measured = {
        "window_start_s": float(window[0]["time"]),
        "window_end_s": end_t,
        "window_duration_s": end_t - float(window[0]["time"]),
        "max_speed_err_mps": max(speed_errs),
        "mean_speed_mps": sum(float(r["horizontal_speed"]) for r in window) / len(window),
        "max_radius_err_m": max(radius_errs) if radius_errs else math.inf,
        "mean_radius_err_m": sum(radius_errs) / len(radius_errs) if radius_errs else math.inf,
        "max_yaw_rate_err_rel": max(yaw_rel_errs),
        "yaw_rate_span_radps": yaw_span,
        "mean_yaw_rate_abs_radps": sum(yaw_abs) / len(yaw_abs),
        "mean_ay_abs_mps2": sum(abs(float(r["ay"])) for r in window) / len(window),
        "max_long_accel_mps2": max(long_accels),
        "max_yaw_accel_radps2": max(yaw_accels) if yaw_accels else math.inf,
        "max_beta_rate_degps": max(beta_rates) if beta_rates else math.inf,
        "max_abs_beta_deg": max((abs(b) for b in betas), default=math.inf),
        "max_abs_kappa": max(kappas) if kappas else 0.0,
    }

    failed = []
    if measured["max_speed_err_mps"] > criteria.max_speed_err_mps:
        failed.append("speed_err")
    if measured["max_radius_err_m"] > criteria.max_radius_err_m:
        failed.append("radius_err")
    if measured["max_yaw_rate_err_rel"] > criteria.max_yaw_rate_err_rel:
        failed.append("yaw_rate_err")
    if measured["yaw_rate_span_radps"] > criteria.max_yaw_rate_span_radps:
        failed.append("yaw_rate_span")
    if measured["max_long_accel_mps2"] > criteria.max_long_accel_mps2:
        failed.append("long_accel")
    if measured["max_yaw_accel_radps2"] > criteria.max_yaw_accel_radps2:
        failed.append("yaw_accel")
    if measured["max_beta_rate_degps"] > criteria.max_beta_rate_degps:
        failed.append("beta_rate")
    if measured["max_abs_beta_deg"] > criteria.max_abs_beta_deg:
        failed.append("abs_beta")
    if measured["max_abs_kappa"] > criteria.max_abs_kappa:
        failed.append("wheel_slip")

    return {
        "passed": len(failed) == 0,
        "failed_checks": failed,
        "measured": measured,
        "criteria": asdict(criteria),
    }


def path_error(options, state, initial, config=None):
    x, y, _ = state.position
    x0, y0, _ = initial.position
    if options.maneuver in CIRCLE_MANEUVERS:
        return math.hypot(x-x0-options.radius_m, y-y0)-options.radius_m
    if options.maneuver == "double_lane_change":
        return x-x0-lane_offset(y-y0)
    if options.maneuver == "iso_3888_2":
        return x-x0-iso_3888_2_centerline(y-y0, config)
    return None


def reference_path(options, initial, config=None):
    x0, y0, _ = initial.position
    if options.maneuver in CIRCLE_MANEUVERS:
        radius = options.radius_m
        return tuple((x0+radius-radius*math.cos(index*2*math.pi/180),
                      y0+radius*math.sin(index*2*math.pi/180)) for index in range(181))
    if options.maneuver == "double_lane_change":
        return tuple((x0+lane_offset(distance), y0+distance) for distance in range(181))
    if options.maneuver == "iso_3888_2":
        end = ISO_3888_2_ENTRY_LEAD_M + ISO_3888_2_SPANS[-1][1]
        return tuple((x0 + iso_3888_2_centerline(i / 2, config), y0 + i / 2) for i in range(round(2 * end) + 1))
    return ()
