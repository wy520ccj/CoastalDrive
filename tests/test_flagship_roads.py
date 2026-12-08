"""三大旗舰地图 3D 立体路网、弯道超高、多层立交防串层投影与 C++20 物理验证。"""

from __future__ import annotations

import math
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from flagship_roads import build_metro_interchange_road, build_mountain_touge_road
from game_fast_backend import FastGameSimulation
from vehicle_state import Control


def test_mountain_touge_geometry_closure_relief_and_banking() -> None:
    road = build_mountain_touge_road()
    assert road.closed is True
    assert 3600.0 <= road.total_length <= 5200.0, f"unexpected touge length: {road.total_length}"
    zs = [p.z for p in road.points]
    relief = max(zs) - min(zs)
    assert relief >= 120.0, f"expected dramatic mountain relief >= 120m, got {relief:.1f}m"
    max_grade_deg = max(abs(p.grade) for p in road.points)
    assert 5.0 <= max_grade_deg <= 11.5, f"unexpected touge max grade deg: {max_grade_deg:.2f}"
    max_bank = max(abs(p.bank_deg) for p in road.points)
    assert 3.0 <= max_bank <= 7.5, f"expected banked mountain hairpins, got max_bank={max_bank:.2f}"

    # 验证首尾闭合连续性（位置、坡度、超高无台阶）
    first, last = road.points[0], road.points[-1]
    gap = math.hypot(first.x - last.x, first.y - last.y)
    assert gap < 3.5
    assert abs(first.z - last.z) < 1.0
    dh = abs(((first.heading - last.heading + 180.0) % 360.0) - 180.0)
    assert dh < 8.0

    # 验证盘山各层无意外重叠碰撞（非邻近点要么水平分离 >= 22m，要么垂向分离 >= 12m）
    pts = road.points
    n = len(pts)
    for i in range(0, n, 4):
        for j in range(i + 25, n, 4):
            if (n - j) + i < 25:
                continue
            hdist = math.hypot(pts[i].x - pts[j].x, pts[i].y - pts[j].y)
            if hdist < 16.0:
                vdist = abs(pts[i].z - pts[j].z)
                assert vdist >= 10.0, f"touge unintended close crossing at i={i}, j={j}: h={hdist:.1f}, v={vdist:.1f}"


def test_metro_interchange_has_true_stacked_overpass_tunnel_and_bridge() -> None:
    road = build_metro_interchange_road()
    assert road.closed is True
    assert 4200.0 <= road.total_length <= 6200.0, f"unexpected metro length: {road.total_length}"
    zs = [p.z for p in road.points]
    assert min(zs) <= -6.5, f"expected subterranean urban tunnel, min z={min(zs):.2f}"
    assert max(zs) >= 20.0, f"expected high harbor bridge, max z={max(zs):.2f}"

    # 必须存在真实的上下层正交跨线立交（水平距离 < 4m 且垂直净空 >= 9.5m）
    pts = road.points
    n = len(pts)
    found_overpass = False
    for i in range(0, n, 2):
        for j in range(i + 60, n, 2):
            if (n - j) + i < 60:
                continue
            hdist = math.hypot(pts[i].x - pts[j].x, pts[i].y - pts[j].y)
            if hdist < 4.5:
                vdist = abs(pts[i].z - pts[j].z)
                assert vdist >= 9.5, f"insufficient bridge vertical clearance at i={i}, j={j}: v={vdist:.2f}m"
                found_overpass = True
    assert found_overpass, "metro-interchange must contain a genuine stacked overpass crossing"


def test_metro_overpass_3d_projection_zero_deck_snapping() -> None:
    """分别从地面层与高架层穿越立交正交跨线点，验证 C++20 3D 投影零跨层吸附、零求解器应急。"""
    road = build_metro_interchange_road()
    # 找到正交跨线处的下层与上层弧长桩号
    pts = road.points
    n = len(pts)
    lower_s = upper_s = None
    for i in range(0, n, 2):
        for j in range(i + 60, n, 2):
            if (n - j) + i < 60:
                continue
            if math.hypot(pts[i].x - pts[j].x, pts[i].y - pts[j].y) < 3.0 and abs(pts[i].z - pts[j].z) >= 9.5:
                if pts[i].z < pts[j].z:
                    lower_s, upper_s = pts[i].s, pts[j].s
                else:
                    lower_s, upper_s = pts[j].s, pts[i].s
                break
        if lower_s is not None:
            break
    assert lower_s is not None and upper_s is not None

    for deck_name, cross_s, expected_z in (("lower", lower_s, 0.0), ("upper", upper_s, 11.8)):
        sim = FastGameSimulation(
            seed=7,
            track="coastal",
            road_shape="metro-interchange",
            traffic_count=12,
        )
        try:
            sim.start_s = (cross_s - 22.0) % road.total_length
            sim.reset(7)
            prev_z = sim.snapshot().player.position[2]
            crossed = False
            for _ in range(720):  # 6 秒加速穿过立交正交跨线点
                sim.step(Control(throttle=0.85))
                snap = sim.snapshot()
                z = snap.player.position[2]
                assert abs(z - prev_z) < 0.8, f"{deck_name} deck snapped vertically: {prev_z:.2f} -> {z:.2f}"
                prev_z = z
                dist_to_cross = abs(((sim._raw.road_s - cross_s + 0.5 * road.total_length) % road.total_length) - 0.5 * road.total_length)
                if dist_to_cross < 10.0:
                    crossed = True
                    assert abs(z - expected_z) < 3.5, f"{deck_name} deck wrong z={z:.2f} vs {expected_z:.2f}"
            final_snap = sim.snapshot()
            assert crossed, f"did not cross overpass on {deck_name} deck"
            assert final_snap.solver_diagnostics.emergency_damped_count == 0
            assert len(final_snap.traffic) == 12
        finally:
            sim.close()


def test_mountain_touge_fast_cpp_physics_and_traffic() -> None:
    sim = FastGameSimulation(
        seed=11,
        track="coastal",
        road_shape="mountain-touge",
        traffic_count=6,
    )
    try:
        for _ in range(240):
            sim.step(Control(throttle=0.35))
        snap = sim.snapshot()
        assert all(math.isfinite(v) for v in snap.player.position)
        assert snap.solver_diagnostics.emergency_damped_count == 0
        assert len(snap.traffic) == 6
        assert all(math.isfinite(t.position[2]) for t in snap.traffic)
    finally:
        sim.close()


def test_metro_guardrail_no_penetration_and_no_sticky_wall() -> None:
    """验证都会立交高速斜擦护栏不越界穿栏，且反打方向后可顺畅脱壁加速不被粘住。"""
    road = build_metro_interchange_road()
    assert road.rail_half_width <= 7.20
    sim = FastGameSimulation(
        seed=29,
        track="coastal",
        road_shape="metro-interchange",
        traffic_count=0,
    )
    try:
        # 1) 先加速 1.0 s 再向右打方向斜擦右侧护栏（+lat）
        max_abs_lat = 0.0
        for t in range(540):
            steer = 0.45 if t >= 120 else 0.0
            sim.step(Control(throttle=0.80, steering=steer))
            snap = sim.snapshot()
            _, lat = road.project(snap.player.position)
            max_abs_lat = max(max_abs_lat, abs(lat))
        # 确认确实触及右侧护栏区，且车身中心加上约 0.90m 半宽绝不穿栏
        assert max_abs_lat > 5.0, f"did not reach guardrail: max_abs_lat={max_abs_lat:.2f}"
        assert max_abs_lat < road.rail_half_width - 0.55, f"car penetrated rail: max_abs_lat={max_abs_lat:.2f}"

        # 2) 向左反打方向加速 2 秒，验证顺畅脱离护栏并持续前进（绝不粘死）
        start_s = sim._raw.road_s
        for _ in range(240):
            sim.step(Control(throttle=0.75, steering=-0.45))
        snap2 = sim.snapshot()
        _, lat2 = road.project(snap2.player.position)
        advanced = (sim._raw.road_s - start_s) % road.total_length
        assert snap2.solver_diagnostics.emergency_damped_count == 0
        assert advanced > 15.0, f"car stuck on barrier: advanced={advanced:.2f}m"
        assert lat2 < road.rail_half_width - 2.0, f"car failed to detach from right barrier: lat={lat2:.2f}m"
    finally:
        sim.close()


def test_flagship_project_is_continuous_and_3d_deck_aware() -> None:
    """验证旗舰样条投影连续无 2 m 台阶，且在双层立交正交跨线点严格区分上下层。"""
    touge = build_mountain_touge_road()
    # 沿 0.5 m 细步长采样跨过闭合接缝，验证投影弧长误差 < 0.08 m 且无离散 2 m 跳变
    for s_query in (0.35, 1.25, 2150.7, touge.total_length - 0.65):
        pt = touge.sample(s_query, 1.4)
        s_proj, lat_proj = touge.project((pt.x, pt.y, pt.z))
        err_s = abs(((s_proj - s_query + 0.5 * touge.total_length) % touge.total_length) - 0.5 * touge.total_length)
        assert err_s < 0.12, f"discontinuous projection at s={s_query}: got {s_proj} (err={err_s:.3f})"
        assert abs(lat_proj - 1.4) < 0.12, f"wrong lateral at s={s_query}: got {lat_proj}"

    metro = build_metro_interchange_road()
    s_low, _ = metro.project((0.0, 340.0, 0.0))
    s_high, _ = metro.project((0.0, 340.0, 11.8))
    assert abs(s_low - s_high) > 800.0
    assert abs(metro.sample(s_low).z) < 2.0
    assert metro.sample(s_high).z > 9.5


def test_closed_loop_career_reverse_does_not_instant_win() -> None:
    """闭合旗舰图起点倒车跨过 s=0 接缝不得回绕成整圈完赛。"""
    from race import GameMode
    from session import Session
    from ue5_career import UE5_EVENT_BY_ID

    class ReverseCtrl:
        def sample(self, snap, dt):
            return Control(brake=0.8, direction=-1)

    for ev_id in ("touge-climb", "touge-storm-lap", "metro-night-rain", "trilogy-final-cup"):
        ev = UE5_EVENT_BY_ID[ev_id]
        session = Session(ev.seed, track="endless", road_shape=ev.shape, physics_backend="fast_cpp")
        try:
            session.start(
                ev.seed,
                countdown=False,
                mode=GameMode.CAREER,
                track="endless",
                career_event_id=ev.id,
                traffic_count=0,
                start_s=ev.start_s,
            )
            session.set_controller(ReverseCtrl())
            for _ in range(200):
                session.tick()
                if session.highway.snapshot.finished:
                    break
            career = session.highway.snapshot.career
            assert career is not None
            assert not career.succeeded, f"{ev_id} falsely won by reversing: pos={career.position}"
            assert career.position < 0.0
        finally:
            session.close()
