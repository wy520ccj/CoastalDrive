"""Pure C++20 UE5 game physics backend integration & performance tests."""

from __future__ import annotations

import ctypes
import math
from time import perf_counter

import pytest

from career_garage import GARAGE_CARS
from game_fast_backend import FastGameSimulation, GameSnapshotStruct, fast_game_backend_available
from race import GameMode
from session import Session
from simulation import FIXED_DT, Control, Simulation
from vehicle_designs import vehicle_design
from vehicle_state import VehicleCommand

pytestmark = pytest.mark.skipif(
    not fast_game_backend_available(),
    reason="fast_game_engine.dll not built",
)

ALL_8_MAPS = (
    ("coast-club", "endless", "coast-club", 17, 0),
    ("ridge-club", "endless", "ridge-club", 0, 0),
    ("coast-final", "endless", "coast-final", 17, 0),
    ("budget-valley", "endless", "budget-valley", 17, 0),
    ("budget-bend", "endless", "budget-bend", 17, 0),
    ("coastal-loop", "coastal", "coastal", 0, 8),
    ("expressway-morning", "endless", "straight", 0, 12),
    ("expressway-amber", "endless", "hills", 23, 12),
)


@pytest.mark.parametrize("map_id,track,road_shape,seed,traffic_count", ALL_8_MAPS)
def test_all_8_ue5_maps_drive_cleanly_on_fast_cpp(map_id, track, road_shape, seed, traffic_count):
    cfg = vehicle_design("gr86-2022-premium-6mt").config
    sim = FastGameSimulation(
        seed,
        track=track,
        road_shape=road_shape,
        traffic_count=traffic_count,
        config=cfg,
    )
    try:
        s0 = sim.snapshot()
        assert len(s0.traffic) == traffic_count
        assert all(math.isfinite(v) for v in s0.player.position)

        # 3 seconds of throttle + slight steering, then 0.5 s braking.
        prev_emerg = s0.solver_diagnostics.emergency_damped_count
        moving_emerg = 0
        for i in range(360):
            ctrl = Control(throttle=0.85, steering=0.05 if i > 60 else 0.0)
            sim.step(ctrl, FIXED_DT)
            cur = sim.snapshot()
            if cur.solver_diagnostics.emergency_damped_count > prev_emerg:
                if abs(cur.player.speed) > 0.5:
                    moving_emerg += cur.solver_diagnostics.emergency_damped_count - prev_emerg
                prev_emerg = cur.solver_diagnostics.emergency_damped_count
        s_mid = sim.snapshot()
        assert s_mid.player.speed > 9.0, f"{map_id}: vehicle failed to accelerate ({s_mid.player.speed:.2f} m/s)"
        assert all(math.isfinite(v) for v in s_mid.player.position)
        assert all(math.isfinite(v) for v in s_mid.player.velocity)

        for _ in range(60):
            sim.step(Control(brake=0.9), FIXED_DT)
            cur = sim.snapshot()
            if cur.solver_diagnostics.emergency_damped_count > prev_emerg:
                if abs(cur.player.speed) > 0.5:
                    moving_emerg += cur.solver_diagnostics.emergency_damped_count - prev_emerg
                prev_emerg = cur.solver_diagnostics.emergency_damped_count
        s_end = sim.snapshot()
        assert s_end.player.speed < s_mid.player.speed
        assert all(math.isfinite(v) for v in s_end.player.position)
        diag = s_end.solver_diagnostics
        assert diag.substep_count >= 420
        assert 0 <= diag.half_step_retry_count <= diag.fail_count
        assert 0 <= diag.emergency_damped_count <= diag.fail_count
        assert moving_emerg == 0, f"{map_id}: unexpected emergency damping while moving (>0.5 m/s): {diag}"
        assert diag.emergency_damped_count <= 5, f"{map_id}: excessive low-speed emergency damping: {diag}"
    finally:
        sim.close()


def test_guardrail_collision_no_tunneling_and_records_impacts():
    cfg = vehicle_design("game-tuned").config
    sim = FastGameSimulation(
        0, track="endless", road_shape="straight", traffic_count=0, config=cfg
    )
    try:
        saw_barrier_impact = False
        max_abs_x = 0.0
        # Accelerate hard while steering straight into the right guardrail.
        for _ in range(360):
            sim.step(Control(throttle=1.0, steering=0.65), FIXED_DT)
            snap = sim.snapshot()
            max_abs_x = max(max_abs_x, abs(snap.player.position[0]))
            if any(imp.material == "metal_barrier" for imp in snap.impacts):
                saw_barrier_impact = True
            assert all(math.isfinite(v) for v in snap.player.position)
        assert sim.player_collisions >= 1
        assert saw_barrier_impact
        # Barrier inner edge is 7.88 m; vehicle center must never tunnel past the barrier.
        assert max_abs_x < 8.1
    finally:
        sim.close()


def test_session_fast_cpp_endless_18_traffic_and_recover():
    cfg = vehicle_design("gr86-2022-premium-6mt").config
    session = Session(
        23,
        track="endless",
        road_shape="hills",
        vehicle_config=cfg,
        physics_backend="fast_cpp",
    )
    try:
        assert session.physics_backend == "fast_cpp"
        session.traffic_density = "busy"
        session.start(23, countdown=False, mode=GameMode.FREE_DRIVE, track="endless")
        assert len(session.current.traffic) == 18

        session.keyboard.press("w")
        for _ in range(360):
            session.tick()
        assert session.current.player.speed > 10.0
        assert all(t.active for t in session.current.traffic)
        assert session.simulation.recover_player() is True
    finally:
        session.close()


@pytest.mark.parametrize("design_id", [car.design_id for car in GARAGE_CARS])
def test_garage_car_accelerates_steers_and_brakes_without_emergency_damping(design_id):
    sim = FastGameSimulation(
        0, track="endless", traffic_count=0, config=vehicle_design(design_id).config
    )
    try:
        assert sim.solver_diagnostics.emergency_damped_count == 0
        for control, ticks in (
            (Control(throttle=0.95), 480),
            (Control(throttle=0.6, steering=0.35), 100),
            (Control(brake=1.0), 120),
        ):
            before = sim.snapshot().player
            for _ in range(ticks):
                sim.step(control)
                snap = sim.snapshot()
                player = snap.player
                assert all(math.isfinite(v) for v in (*player.position, *player.velocity, player.speed, player.heading))
                assert snap.solver_diagnostics.emergency_damped_count == 0, (snap.tick, snap.solver_diagnostics)
            if control.steering:
                assert abs(player.heading - before.heading) > 1.0
            elif control.brake:
                assert player.speed < before.speed - 3.0
            else:
                assert player.speed > 8.0
    finally:
        sim.close()


def test_recover_player_preserves_world_and_publishes_one_step_event():
    sim = FastGameSimulation(0, track="endless", traffic_count=12)
    try:
        for _ in range(360):
            sim.step(Control(throttle=1.0, steering=0.65))
        before = sim.snapshot()
        assert before.collisions > 0
        assert abs(before.player.position[0]) > 1.0
        assert abs(before.player.speed) > 0.5
        assert sum(car.active for car in before.traffic) == 12
        s_before = float(sim._raw.road_s)

        assert sim.recover_player() is True
        after = sim.snapshot()
        assert (after.tick, after.time, after.collisions) == (before.tick, before.time, before.collisions)
        assert after.traffic == before.traffic
        assert after.solver_diagnostics == before.solver_diagnostics
        assert after.player.position[:2] == pytest.approx((0.0, s_before), abs=0.02)
        assert after.player.velocity == (0.0, 0.0, 0.0)
        assert after.player.speed == 0.0
        assert after.impacts == ()
        assert after.contact_epoch > before.contact_epoch
        assert after.events == ("player_reset",)
        assert sim.snapshot().events == after.events

        sim.step(Control())
        assert sim.snapshot().events == ()
        assert sim.snapshot().tick == before.tick + 1
    finally:
        sim.close()


@pytest.mark.parametrize("longitudinal_offset", [0.0, 5.5])
def test_recover_player_is_blocked_by_npc_in_target_clearance(longitudinal_offset):
    sim = FastGameSimulation(0, track="endless", traffic_count=2)
    try:
        # 在中间车道的 NPC 旁布置玩家；5.5 m 工况仅触及纵向安全余量。
        npc = sim.snapshot().traffic[1]
        assert npc.active and npc.position[0] == pytest.approx(0.0)
        pose = sim._make_world_config(
            (4.5, npc.position[1] + longitudinal_offset, npc.position[2], 0.0, 0.0), settle=False
        )
        assert sim._lib.fast_game_recover_player(sim._handle, ctypes.byref(pose), 0, None) == 0
        sim.step(Control())
        before = sim.snapshot()
        before_raw = bytes(sim._raw)

        assert sim.recover_player() is False
        after = sim.snapshot()
        assert after.events == ("reset_blocked",)
        assert after.contact_epoch == before.contact_epoch
        sim._read_native_snapshot()
        assert bytes(sim._raw) == before_raw

        sim.step(Control())
        assert sim.snapshot().events == ()
    finally:
        sim.close()


def test_headwind_increases_drag_and_reduces_speed():
    results = []
    for wind in ((0.0, 0.0, 0.0), (0.0, -30.0, 0.0)):
        sim = FastGameSimulation(0, track="endless", traffic_count=0, wind=wind)
        try:
            for _ in range(600):
                sim.step(Control(throttle=0.95))
            results.append(sim.snapshot().player)
        finally:
            sim.close()
    calm, headwind = results
    assert headwind.dynamics.aerodynamic_force > 2.0 * calm.dynamics.aerodynamic_force
    assert headwind.speed < calm.speed - 0.5


def test_session_start_endless_with_zero_traffic_initializes_once(monkeypatch):
    session = Session(0, track="coastal", physics_backend="fast_cpp")
    resets = []
    original_reset = FastGameSimulation.reset

    def record_reset(sim, seed=0):
        resets.append(sim.traffic_count)
        return original_reset(sim, seed)

    monkeypatch.setattr(FastGameSimulation, "reset", record_reset)
    try:
        session.traffic_density = "busy"
        session.start(0, countdown=False, mode=GameMode.FREE_DRIVE, track="endless", traffic_count=0)
        assert session.simulation.traffic_count == 0
        assert session.current.traffic == ()
        assert resets == [0]
    finally:
        session.close()


def test_fast_cpp_dramatically_faster_than_bullet_reference():
    cfg = vehicle_design("gr86-2022-premium-6mt").config
    n_ticks = 240

    sim_ref = Simulation(23, track="endless", road_shape="hills", traffic_count=12, config=cfg)
    try:
        t0 = perf_counter()
        for _ in range(n_ticks):
            sim_ref.step(Control(throttle=0.75))
        ref_s = perf_counter() - t0
    finally:
        sim_ref.close()

    sim_fast = FastGameSimulation(23, track="endless", road_shape="hills", traffic_count=12, config=cfg)
    try:
        t1 = perf_counter()
        for _ in range(n_ticks):
            sim_fast.step(Control(throttle=0.75))
        fast_s = perf_counter() - t1
    finally:
        sim_fast.close()

    speedup = ref_s / max(1e-9, fast_s)
    print(f"\n[Benchmark hills+12traffic] Bullet={ref_s*1000/n_ticks:.3f} ms/tick, fast_cpp={fast_s*1000/n_ticks:.3f} ms/tick, speedup={speedup:.1f}x")
    assert fast_s < ref_s * 0.25
    assert (fast_s * 1000.0 / n_ticks) < 1.0


def test_fast_cpp_traffic_full_highway_driver_lane_changes_and_stay_in_bounds():
    """验证 C++20 交通系统具备完整 HighwayDriver 打灯、平滑变道、三车道布局与护栏内行驶能力。"""
    cfg = vehicle_design("gr86-2022-premium-6mt").config
    sim = FastGameSimulation(
        23, track="endless", road_shape="straight", traffic_count=18, config=cfg
    )
    try:
        saw_signal = False
        saw_lane_change = False
        initial_lanes = [round(t.position[0] / 4.5) for t in sim.snapshot().traffic]
        # 持续 25 秒（3000 步）自由巡航，让不同驾驶风格车流自然出现跟驰与超车变道
        for _ in range(3000):
            sim.step(Control(throttle=0.22), FIXED_DT)
            snap = sim.snapshot()
            for idx, car in enumerate(snap.traffic):
                assert all(math.isfinite(v) for v in car.position)
                assert math.isfinite(car.heading) and math.isfinite(car.speed)
                assert abs(car.position[0]) < 8.0, f"NPC outside rail: x={car.position[0]:.2f}"
                if car.signal != 0:
                    saw_signal = True
                if car.generation == 0 and round(car.position[0] / 4.5) != initial_lanes[idx]:
                    saw_lane_change = True
        assert saw_signal, "expected HighwayDriver to signal before/during lane changes"
        assert saw_lane_change, "expected at least one NPC to complete a MOBIL lane change"
    finally:
        sim.close()


def test_fast_cpp_traffic_real_collision_spin_and_recovery():
    """验证玩家撞击 NPC 会产生真实偏航甩尾与横向位移（非轨道滑块），并触发双闪恢复且不出护栏。"""
    cfg = vehicle_design("game-tuned").config
    sim = FastGameSimulation(
        0, track="endless", road_shape="straight", traffic_count=12, config=cfg
    )
    try:
        hit_npc = False
        hit_idx = -1
        max_heading_disturbance = 0.0
        saw_hazards = False
        for _ in range(3000):
            snap = sim.snapshot()
            p = snap.player
            if not hit_npc:
                # 动态锁定当前前方最近的一辆 NPC，偏心瞄准其尾角以验证真实偏摆甩尾
                ahead = [
                    (i, t) for i, t in enumerate(snap.traffic)
                    if t.position[1] > p.position[1] + 2.0 and t.position[1] - p.position[1] < 220.0
                ]
                if ahead:
                    _, target = min(ahead, key=lambda pair: pair[1].position[1] - p.position[1])
                    dx = (target.position[0] + 0.65) - p.position[0]
                    dy = max(6.0, target.position[1] - p.position[1])
                    desired_heading = math.degrees(math.atan2(-dx, dy))
                    heading_err = (desired_heading - p.heading + 180.0) % 360.0 - 180.0
                    # 左转为正 heading_err -> steering 需为负；右转为负 heading_err -> steering 需为正
                    steer = max(-0.5, min(0.5, -heading_err * 0.05))
                else:
                    steer = 0.0
                ctrl = Control(throttle=1.0, steering=steer)
            else:
                ctrl = Control(brake=0.8)
            sim.step(ctrl, FIXED_DT)
            snap2 = sim.snapshot()
            for imp in snap2.impacts:
                if imp.material == "vehicle":
                    hit_npc = True
                    if hit_idx < 0:
                        hit_idx = min(
                            range(len(snap2.traffic)),
                            key=lambda k: math.hypot(
                                snap2.traffic[k].position[0] - snap2.player.position[0],
                                snap2.traffic[k].position[1] - snap2.player.position[1],
                            ),
                        )
            if hit_npc and 0 <= hit_idx < len(snap2.traffic):
                t2 = snap2.traffic[hit_idx]
                max_heading_disturbance = max(max_heading_disturbance, abs(t2.heading))
                if t2.hazards:
                    saw_hazards = True
                assert abs(t2.position[0]) < 8.0, f"NPC tunneled past guardrail: x={t2.position[0]:.2f}"
        print(f"\n[Collision Spin] hit_idx={hit_idx}, max_yaw_disturbance={max_heading_disturbance:.2f} deg, hazards={saw_hazards}")
        assert hit_npc, "test failed to make contact with any NPC"
        assert saw_hazards, "impacted NPC should activate hazard lights / recovery"
        assert max_heading_disturbance > 3.0, (
            f"NPC showed no real yaw disturbance after oblique hit ({max_heading_disturbance:.2f} deg)"
        )
    finally:
        sim.close()


@pytest.mark.parametrize("road_shape,seed", [("straight", 0), ("hills", 23)])
def test_endless_spawn_stationary_player_never_rear_ended(road_shape, seed):
    """验证高速开局所有 NPC 均在玩家前方发车，玩家静止原地等待 10 秒绝不被后方追尾。"""
    cfg = vehicle_design("gr86-2022-premium-6mt").config
    sim = FastGameSimulation(
        seed,
        track="endless",
        road_shape=road_shape,
        traffic_count=18,
        traffic_span=480.0,
        config=cfg,
    )
    try:
        s0 = sim.snapshot()
        py0 = s0.player.position[1]
        assert all(t.position[1] > py0 + 60.0 for t in s0.traffic), (
            f"NPC spawned behind or too close to player on {road_shape}: "
            f"min_dy={min(t.position[1] - py0 for t in s0.traffic):.1f} m"
        )
        for _ in range(1200):
            sim.step(Control(brake=0.5), FIXED_DT)
            snap = sim.snapshot()
            assert not any(imp.material == "vehicle" for imp in snap.impacts)
        assert sim.player_collisions == 0
    finally:
        sim.close()


def test_solver_diagnostics_matrix_per_map_and_condition():
    """分地图、分工况统计 C++20 求解器失败/半步重试/紧急阻尼兜底次数，禁止行进中静默退化。"""
    cfg = vehicle_design("gr86-2022-premium-6mt").config
    maneuvers = (
        ("accel_brake", lambda i: Control(throttle=0.95) if i < 180 else Control(brake=1.0)),
        ("sine_steer", lambda i: Control(throttle=0.65, steering=0.35 * math.sin(i * 0.08))),
        ("rail_scrape", lambda i: Control(throttle=0.95, steering=0.55 if i > 30 else 0.0)),
    )
    rows: list[str] = []
    for map_id, track, road_shape, seed, traffic_count in ALL_8_MAPS:
        for cond_name, ctrl_fn in maneuvers:
            sim = FastGameSimulation(
                seed,
                track=track,
                road_shape=road_shape,
                traffic_count=traffic_count,
                config=cfg,
            )
            try:
                d0 = sim.solver_diagnostics
                prev_emerg = d0.emergency_damped_count
                moving_emerg = 0
                for i in range(240):
                    sim.step(ctrl_fn(i), FIXED_DT)
                    cur = sim.snapshot()
                    if cur.solver_diagnostics.emergency_damped_count > prev_emerg:
                        if abs(cur.player.speed) > 0.5:
                            moving_emerg += cur.solver_diagnostics.emergency_damped_count - prev_emerg
                        prev_emerg = cur.solver_diagnostics.emergency_damped_count
                diag = sim.snapshot().solver_diagnostics
                assert diag == sim.solver_diagnostics
                assert diag.substep_count >= 240
                assert diag.fail_count >= 0
                assert diag.half_step_retry_count == diag.fail_count
                assert 0 <= diag.emergency_damped_count <= diag.fail_count
                drive_fail = diag.fail_count - d0.fail_count
                drive_emerg = diag.emergency_damped_count - d0.emergency_damped_count
                rows.append(
                    f"  {map_id:20s} {cond_name:12s} sub={diag.substep_count:4d} "
                    f"settle_f={d0.fail_count:2d} settle_emerg={d0.emergency_damped_count:2d} drive_f={drive_fail:2d} "
                    f"half={diag.half_step_retry_count:2d} drive_emerg={drive_emerg:2d} "
                    f"moving_emerg={moving_emerg:2d} last={diag.last_status}"
                )
                # 落车、起步与行进均须避免紧急阻尼，半步重试仍须记账。
                assert moving_emerg == 0, f"{map_id}/{cond_name} emergency damping while moving: {diag}"
                assert d0.emergency_damped_count == 0, f"{map_id}/{cond_name} settle emergency regression: {d0}"
                assert drive_emerg == 0, f"{map_id}/{cond_name} launch emergency regression: {diag}"
            finally:
                sim.close()
    print("\n[Solver Fallback Matrix]\n" + "\n".join(rows))


def test_snapshot_physics_telemetry_and_legacy_buffer():
    cfg = vehicle_design("gr86-2022-premium-6mt").config
    sim = FastGameSimulation(0, track="endless", road_shape="ridge-club", traffic_count=0, config=cfg)
    try:
        player = sim.snapshot().player
        assert player.dynamics.grade_force == pytest.approx(
            -cfg.mass * 9.81 * math.sin(math.radians(player.dynamics.road_grade))
        )
        assert abs(player.dynamics.grade_force) > 10.0
        assert all(brake.pressure == 0.0 for brake in player.brake_states)
        for wheel, contact in zip(player.wheels, player.wheel_contacts, strict=True):
            assert contact.in_contact
            assert contact.contact_point[2] < wheel.position[2]
            assert math.hypot(*contact.contact_normal) == pytest.approx(1.0)
            assert abs(contact.contact_normal[1]) > 0.001
            assert contact.suspension_force > 0
            assert contact.suspension_force != contact.normal_load

        for _ in range(90):
            sim.step(Control(throttle=0.95))
        drive = sim.snapshot().player.powertrain_state
        assert drive.engine_torque > 0.0
        assert drive.clutch_torque > 0.0
        assert drive.drive_torque > 0.0
        sim.step(VehicleCommand(gear=2, clutch=1.0))
        assert sim.snapshot().player.powertrain_state.shift_phase == "releasing"

        old_size = GameSnapshotStruct.wheel_contact_point.offset
        legacy_buffer = ctypes.create_string_buffer(old_size + 8)
        marker = b"x" * 8
        legacy_buffer[old_size:] = marker
        legacy = ctypes.cast(legacy_buffer, ctypes.POINTER(GameSnapshotStruct))
        assert sim._lib.fast_game_snapshot(sim._handle, legacy) == 0
        assert legacy.contents.tick == sim.snapshot().tick
        assert legacy_buffer[old_size:] == marker
    finally:
        sim.close()


@pytest.mark.parametrize("feedback", ["truth", "sensor_ekf", "observer"])
def test_coordinated_chassis_disables_native_abs_esc_and_tracks_estimate(feedback):
    from dataclasses import replace

    from vehicle_config import CAR

    cfg = replace(CAR, traction=replace(CAR.traction, tcs_enabled=False))
    sim = FastGameSimulation(0, track="endless", traffic_count=0, config=cfg)
    try:
        assert (sim._make_world_config().abs_enabled, sim._make_world_config().esc_enabled) == (1, 1)
        sim.set_controller_profile({"mode": "coord_abs_dyc", "feedback": feedback})
        world = sim._make_world_config()
        assert (world.abs_enabled, world.tcs_enabled, world.esc_enabled) == (0, 0, 0)
        assert sim._chassis_controller.feedback_source == feedback
        for _ in range(360):
            sim.step(Control(throttle=0.65))
        assert sim._raw.speed > 1.5
        sim.step(VehicleCommand(brake=0.5))
        assert sim.last_vehicle_command.wheel_brakes is not None
        assert sim._chassis_controller.telemetry()["feedback_source"] == feedback
        sim.set_controller_profile({"mode": "stock_esc"})
        assert sim._chassis_controller is None
        world = sim._make_world_config()
        assert (world.abs_enabled, world.tcs_enabled, world.esc_enabled) == (1, 0, 1)
    finally:
        sim.close()


def test_coordinated_chassis_yaw_intervention_without_driver_brake():
    sim = FastGameSimulation(0, track="endless", traffic_count=0,
                             controller_profile={"mode": "coord_abs_dyc"})
    try:
        for _ in range(600):
            sim.step(Control(throttle=0.7))
        assert sim._raw.speed > 5.0
        sim.step(VehicleCommand())
        assert sim.last_vehicle_command.wheel_brakes is None
        # 注入侧滑读数和超额横摆，验证控制分支及真实提交到原生分轮制动的命令。
        sim._raw.sideslip = 5.0
        sim._raw.yaw_rate = 0.65
        sim._cached_snapshot = None
        sim.step(VehicleCommand())
        pressures = sim.last_vehicle_command.wheel_brakes
        assert pressures is not None and max(pressures) > 0.0
        assert max(pressures) > min(pressures)
        assert sim.last_vehicle_command.brake == 0.0
        assert sim._c_cmd.has_wheel_brakes == 1
    finally:
        sim.close()


@pytest.mark.parametrize("batch", [False, True])
def test_automated_brake_at_rest_cannot_become_reverse(batch):
    sim = FastGameSimulation(track="endless", traffic_count=0)
    try:
        held = Control(brake=0.8, allow_auto_reverse=False)
        if batch:
            sim.step_fast_control(held, substeps=60)
        else:
            for _ in range(60):
                sim.step(held)
        assert sim.last_vehicle_command.direction == 0
        assert sim.last_vehicle_command.throttle == 0
        assert sim.last_vehicle_command.brake == pytest.approx(0.8)
    finally:
        sim.close()


def test_coordinated_abs_resets_pressure_caps_after_pedal_release():
    sim = FastGameSimulation(track="endless", traffic_count=0, controller_profile={"mode": "coord_abs_dyc"})
    try:
        for _ in range(160):
            sim.step(Control(throttle=1.0))
        sim.step(VehicleCommand(brake=0.7))
        controller = sim._chassis_controller
        assert sim._coord_braking
        controller.abs_limiter.caps[:] = [0.1] * 4
        controller._yaw_int = 0.24
        sim.step(VehicleCommand())
        assert not sim._coord_braking and controller.abs_limiter.caps == [1.0] * 4
        assert sim._coord_wheel_abs == (False,) * 4
        sim.step(VehicleCommand(brake=0.7))
        assert abs(controller._yaw_int) < 0.01
    finally:
        sim.close()


def test_metro_interchange_stacked_decks_do_not_collide_or_block_recovery():
    """验证繁华都会立交正交双层跨线处上下层（高差 ~11.8 m）互不碰撞、互不阻塞安全复位。"""
    from flagship_roads import get_flagship_road

    road = get_flagship_road("metro-interchange")
    # 找出立交上下层 XY 最近且 Z 高差 > 8 m 的正交交点
    best = None
    pts = road.points
    for i, a in enumerate(pts):
        for j in range(i + 40, len(pts)):
            b = pts[j]
            if abs(a.z - b.z) < 8.0:
                continue
            d2 = (a.x - b.x) ** 2 + (a.y - b.y) ** 2
            if best is None or d2 < best[0]:
                best = (d2, a, b)
    assert best is not None and best[0] < 4.0
    _, low_pt, high_pt = best
    sim = FastGameSimulation(
        29, track="coastal", road_shape="metro-interchange",
        traffic_count=0, build_initial_snapshot=False,
    )
    try:
        import ctypes

        from simulation import design_spawn

        # 在上层放置 1 辆 AI 参赛车：同层复位必须阻塞(rc==1)，下层同 XY（高差 > 8 m）复位通过(rc==0)且零跨层碰撞
        sim.set_ai_racers([{"s": high_pt.s, "lateral": 0.0, "speed": 0.0}])
        sp_hi = design_spawn((high_pt.x, high_pt.y, high_pt.z + 0.55), sim.config, high_pt.heading, high_pt.grade)
        cfg_hi = sim._make_world_config(
            (float(sp_hi[0]), float(sp_hi[1]), float(sp_hi[2]), float(high_pt.heading), float(high_pt.grade)),
            settle=True,
        )
        assert sim._lib.fast_game_recover_player(sim._handle, ctypes.byref(cfg_hi), 1, ctypes.byref(sim._raw)) == 1

        sp_lo = design_spawn((low_pt.x, low_pt.y, low_pt.z + 0.55), sim.config, low_pt.heading, low_pt.grade)
        cfg_lo = sim._make_world_config(
            (float(sp_lo[0]), float(sp_lo[1]), float(sp_lo[2]), float(low_pt.heading), float(low_pt.grade)),
            settle=True,
        )
        assert sim._lib.fast_game_recover_player(sim._handle, ctypes.byref(cfg_lo), 1, ctypes.byref(sim._raw)) == 0
        start_col = int(sim._raw.collisions)
        for _ in range(10):
            sim.step(Control(), FIXED_DT)
        assert int(sim._raw.collisions) == start_col
    finally:
        sim.close()


def test_guardrail_does_not_push_airborne_car_high_above_deck():
    """R3-06：高出路面 5 m 的悬空车辆位于护栏外侧时，不得被二维护栏横推。"""
    from flagship_roads import get_flagship_road

    road = get_flagship_road("metro-interchange")
    pt = road.sample(120.0, 9.5)
    sim = FastGameSimulation(
        29, track="coastal", road_shape="metro-interchange",
        traffic_count=0, build_initial_snapshot=False,
    )
    try:
        import ctypes

        cfg = sim._make_world_config(
            (float(pt.x), float(pt.y), float(pt.z + 5.0), float(pt.heading), 0.0),
            settle=False,
        )
        assert sim._lib.fast_game_recover_player(sim._handle, ctypes.byref(cfg), 0, ctypes.byref(sim._raw)) == 0
        x0, y0 = float(sim._raw.ref_position[0]), float(sim._raw.ref_position[1])
        sim.step(Control(), FIXED_DT)
        dx = float(sim._raw.ref_position[0]) - x0
        dy = float(sim._raw.ref_position[1]) - y0
        assert math.hypot(dx, dy) < 0.05
    finally:
        sim.close()
