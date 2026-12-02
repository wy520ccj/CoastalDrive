"""Pure C++20 UE5 game physics backend integration & performance tests."""

from __future__ import annotations

import math
from time import perf_counter

import pytest

from game_fast_backend import FastGameSimulation, fast_game_backend_available
from race import GameMode
from session import Session
from simulation import FIXED_DT, Control, Simulation
from vehicle_designs import vehicle_design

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
                assert 0 <= diag.half_step_retry_count <= diag.fail_count
                assert 0 <= diag.emergency_damped_count <= diag.fail_count
                drive_fail = diag.fail_count - d0.fail_count
                drive_emerg = diag.emergency_damped_count - d0.emergency_damped_count
                rows.append(
                    f"  {map_id:20s} {cond_name:12s} sub={diag.substep_count:4d} "
                    f"settle_f={d0.fail_count:2d} drive_f={drive_fail:2d} "
                    f"half={diag.half_step_retry_count:2d} drive_emerg={drive_emerg:2d} "
                    f"moving_emerg={moving_emerg:2d} last={diag.last_status}"
                )
                # 行进中（|v| > 0.5 m/s）不得触发紧急阻尼兜底；零速落车/起步瞬态严格限定在实测基线内。
                assert moving_emerg == 0, f"{map_id}/{cond_name} emergency damping while moving: {diag}"
                assert d0.emergency_damped_count <= 3, f"{map_id}/{cond_name} settle emergency regression: {d0}"
                assert drive_emerg <= 2, f"{map_id}/{cond_name} launch emergency regression: {diag}"
            finally:
                sim.close()
    print("\n[Solver Fallback Matrix]\n" + "\n".join(rows))
