"""通过本机 UDP 验证 UE5 宿主的协议、玩法和存档。"""

import json
import math
import select
import socket
from contextlib import contextmanager
from dataclasses import replace
from threading import Thread
from time import monotonic, perf_counter
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from career_garage import DEFAULT_PAINT, GARAGE_CARS
from driving_systems.profile import ChassisConfig, VehicleDrivingSystemProfile
from game_fast_backend import FastGameSimulation
from impact_events import ImpactEvent
from race import GameMode
from session import Phase
from simulation import FIXED_DT
from ue5 import ue5_game_host as bridge
from vehicle_designs import vehicle_design


class UdpClient:
    def __init__(self, host, sock):
        self.host = host
        self.sock = sock
        self.addr = ("127.0.0.1", host.sim_port)
        self.seq = 0

    def send(self, data):
        self.sock.sendto(data, self.addr)

    def receive(self, prefix, match=lambda _: True):
        deadline = monotonic() + 3
        while (remaining := deadline - monotonic()) > 0:
            self.sock.settimeout(remaining)
            packet, addr = self.sock.recvfrom(65536)
            assert addr == self.addr
            assert packet.endswith(b"\n")
            if packet.startswith(prefix) and match(packet):
                return packet
        pytest.fail(f"未收到 {prefix!r} 数据包")

    def pump(self):
        assert select.select([self.host.sock], [], [], 3)[0]
        self.host._poll_packets()

    def command(self, op, *, seq=None, **params):
        if seq is None:
            self.seq += 1
            seq = self.seq
        body = json.dumps({"op": op, **params}, ensure_ascii=False)
        self.send(f"CMD {seq} {body}\n".encode())
        self.pump()
        state = self.state()
        assert state["last_cmd_seq"] == self.seq
        return state

    def control(self, keys=0, action=0, seq=0):
        self.send(f"CTRL {keys} {action} {seq}\n".encode("ascii"))
        self.pump()

    def state(self):
        packet = self.receive(b"STATE ")
        assert len(packet) < 48_000
        return json.loads(packet[6:].decode("utf-8"))


@pytest.fixture
def open_host(monkeypatch, tmp_path):
    root = tmp_path / "CoastalDrive"
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setattr(bridge, "user_data", lambda: root)
    monkeypatch.setattr(bridge, "workspace_vehicle_path", lambda: root / "vehicle.json")

    @contextmanager
    def open_isolated_host(**options):
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.bind(("127.0.0.1", 0))
            host = bridge.UE5GameHost(
                sock.getsockname()[1], disable_audio=True, physics_backend="fast_cpp", **options
            )
            try:
                yield host, UdpClient(host, sock)
            finally:
                if host.sock.fileno() != -1:
                    host.close()

    return open_isolated_host


def snapshot_fields(packet):
    fields = packet.decode("ascii").split()[1:]
    assert len(fields) == 39
    assert all(math.isfinite(float(value)) for value in fields)
    return fields


def traffic_fields(packet):
    count, payload = packet[5:].decode("ascii").strip().split("|", 1)
    cars = [car.split(",") for car in payload.split(";")] if payload else []
    assert len(cars) == int(count)
    for car in cars:
        assert len(car) == 13
        assert all(math.isfinite(float(value)) for value in car)
        assert 0 <= int(car[7]) < 6 and 0 <= int(car[8]) < 6
        assert set(car[9:12]) <= {"0", "1"}
    assert len({int(car[12]) for car in cars}) == len(cars)
    return cars


def test_udp_handshake_and_quit_close_host(open_host):
    with open_host() as (host, client):
        thread = Thread(target=host.run, daemon=True)
        thread.start()
        try:
            hello = client.receive(b"HELLO ").decode("ascii").strip().split()
            assert hello[:2] == ["HELLO", str(host.sim_port)] and len(hello) == 3 and hello[2]
            client.send(b"CTRL 0 0 0\n")
            client.send(b'CMD 1 {"op":"sync_state"}\n')
            packet = client.receive(b"STATE ", lambda raw: json.loads(raw[6:])["last_cmd_seq"] == 1)
            assert len(packet) < 48_000
            assert "沿海冲刺" in packet.decode("utf-8")
            assert json.loads(packet[6:])["phase"] == "menu"
            assert int(snapshot_fields(client.receive(b"SNAP "))[12]) == 0

            client.send(b'CMD 2 {"op":"start_endless","traffic_density":"busy"}\n')
            state = json.loads(client.receive(b"STATE ", lambda raw: json.loads(raw[6:])["last_cmd_seq"] == 2)[6:])
            assert state["run_mode"] == "endless"
            assert len(traffic_fields(client.receive(b"TRAF "))) == 18

            client.send(b"CTRL 1 0 0\n")
            driving = client.receive(
                b"SNAP ", lambda raw: float(snapshot_fields(raw)[33]) > 0
            )
            assert int(snapshot_fields(driving)[12]) == 2

            client.send(b"CMD 3 {\n")
            client.send(b"CTRL 1 2\n")
            client.send(b'CMD 3 {"op":"quit"}\n')
            thread.join(timeout=2)
            assert not thread.is_alive()
            assert not host.running
            assert host.sock.fileno() == -1
            assert not host._winmm_period_active
        finally:
            host.running = False
            thread.join(timeout=3)


def test_snapshot_field_order_matches_ue5_reader(open_host):
    with open_host() as (host, client):
        client.command("start_endless", map_id="expressway-amber", traffic_density="light")
        client.control(keys=5)
        host._step_driving_ticks(3.1 * FIXED_DT)
        host._send_snapshot(0.25)

        snap = host.session.current
        p = snap.player
        conf = host.session.vehicle_config
        hw = host.session.highway.snapshot
        expected = (
            p.position[0], p.position[1] + snap.origin_y,
            sum(w.position[2] for w in p.wheels) / len(p.wheels) - conf.wheel_radius,
            p.heading, p.pitch, p.roll, abs(p.speed) * 3.6, p.gear, p.rpm,
            hw.distance, 0, hw.elapsed, 2, 0, 0, 0, 0,
            1 | (2 if any(b.abs_active for b in p.brake_states) else 0)
            | 4 | (8 if p.traction_state.active else 0)
            | 16 | (32 if p.stability_state.active else 0),
            *bridge.SKINS[host.paint_index].color,
            p.steering, snap.collisions, *p.velocity, 3 * FIXED_DT, p.speed,
            p.steering, 0.25,
            min(1, max(math.hypot(w.kappa or 0, math.sin(w.alpha or 0))
                       for w in p.wheel_dynamics if w.sample_support)),
            p.lateral_acceleration / 9.80665, p.acceleration / 9.80665,
            p.throttle, p.brake, 8, 0, -9999, 0,
        )
        fields = snapshot_fields(client.receive(b"SNAP "))
        tolerances = (
            0.00005, 0.00005, 0.00005, 0.0005, 0.0005, 0.0005, 0.005, 0, 0.05,
            0.005, 0.05, 0.0005, 0, 0, 0.05, 0.05, 0, 0, 0.00005, 0.00005, 0.00005,
            0.0005, 0, 0.0005, 0.0005, 0.0005, 0.00005, 0.0005, 0.005,
            0.00005, 0.00005, 0.00005, 0.00005, 0.00005, 0.00005, 0.0005, 0, 0.005, 0.0005,
        )
        for i, (wire, value, tolerance) in enumerate(zip(fields, expected, tolerances, strict=True), 1):
            assert float(wire) == pytest.approx(value, abs=tolerance + 1e-10), f"SNAP 字段 {i}"

        cars = traffic_fields(client.receive(b"TRAF "))
        active = [(i, car) for i, car in enumerate(snap.traffic) if car.active]
        for wire, (i, car) in zip(cars, active, strict=True):
            traffic_z = (
                sum(w.position[2] for w in car.wheels) / len(car.wheels) - conf.wheel_radius
                if car.wheels else car.position[2] - conf.center_of_mass_height
            )
            assert tuple(map(float, wire[:7])) == pytest.approx((
                car.position[0], car.position[1] + snap.origin_y, traffic_z,
                car.heading, car.pitch, car.roll, car.speed,
            ), abs=0.005000001)
            assert tuple(map(int, wire[7:])) == (
                (i + car.generation * 3) % 6, (i * 2 + car.generation + 1) % 6,
                int(car.hazards or car.signal < 0), int(car.hazards or car.signal > 0),
                int(car.braking), car.generation * 32 + i,
            )


def test_idempotent_commands_and_malformed_datagrams(open_host):
    with open_host() as (host, client):
        first = client.command("toggle_unit")
        second = client.command("sync_state")
        assert first["settings"]["use_mph"]
        assert client.command("toggle_unit", seq=2) == second
        assert client.command("toggle_unit", seq=1) == second
        for malformed in (
            b'CMD 3 {"op":', b"CMD 3 [1]", b"CMD x {}", b"CTRL 1 2",
            b"CTRL x 2 3", b'CMD 3 {"op":"qui\xfft"}',
            b"CMD 3 " + b"[" * 1500 + b"]" * 1500,
        ):
            client.send(malformed)
            client.pump()
            assert host.last_cmd_seq == 2
            assert host.running
        assert client.command("sync_state")["phase"] == "menu"


def test_invalid_settings_and_setup_leave_persisted_values_intact(open_host):
    with open_host() as (host, client):
        client.command("set_setup", key="power_pct", value=108)
        client.command("select_paint", paint_index=3)
        client.command("set_gameplay", fov=72, dynamic_fov=False)
        client.command("set_audio", master=80, music=23, radio=2)
        expected = client.command("cycle_radio", step=-1)
        before = {p: p.read_bytes() for p in host.data_root.rglob("*") if p.is_file()}
        for op, params in (
            ("set_setup", {"key": "power_pct", "value": float("nan")}),
            ("set_setup", {"key": "mass_pct", "value": float("inf")}),
            ("set_setup", {"key": "drag_pct", "value": "-Infinity"}),
            ("set_setup", {"key": "front_spring", "value": "invalid"}),
            ("set_setup", {"key": "power_pct", "value": 10**400}),
            ("set_setup", {"key": "power_pct"}),
            ("select_paint", {"paint_index": float("inf")}),
            ("select_paint", {"paint_index": []}),
            ("set_gameplay", {"fov": float("nan"), "dynamic_fov": True}),
            ("set_gameplay", {"fov": 80, "dynamic_fov": "false"}),
            ("set_audio", {"master": 20, "music": float("inf")}),
            ("set_audio", {"effects": {}}),
            ("cycle_radio", {"step": float("inf")}),
            ("cycle_radio", {"step": None}),
        ):
            state = client.command(op, **params)
            assert state["notice"] == "参数数值无效，未保存"
            assert state["vehicle"] == expected["vehicle"]
            assert state["settings"] == expected["settings"]
            assert state["setup_fields"] == expected["setup_fields"]
        assert "未知调校参数" in client.command("set_setup", key="unknown", value=1)["notice"]
        assert {p: p.read_bytes() for p in host.data_root.rglob("*") if p.is_file()} == before


MODE_COMMANDS = {
    "career": ("start_career", GameMode.CAREER),
    "free_drive": ("start_free_drive", GameMode.FREE_DRIVE),
    "time_trial": ("start_time_trial", GameMode.TIME_TRIAL),
    "endless": ("start_endless", GameMode.FREE_DRIVE),
    "distance_challenge": ("start_endless", GameMode.DISTANCE_CHALLENGE),
}
MAP_IDS = (
    "coastal-corridor", "mountain-touge", "metro-interchange",
)


def complete_countdown(host):
    if host.session.phase == Phase.COUNTDOWN:
        host.session.countdown_step(host.session.countdown_ticks)
    assert host.session.phase == Phase.DRIVING


@pytest.mark.parametrize("map_id", MAP_IDS)
@pytest.mark.parametrize("mode", MODE_COMMANDS)
def test_start_mode_on_each_map(open_host, monkeypatch, map_id, mode):
    with open_host(map_id=map_id) as (host, client):
        reset = FastGameSimulation.reset
        resets = []

        def count_reset(sim, seed):
            resets.append(sim.traffic_count)
            return reset(sim, seed)

        monkeypatch.setattr(FastGameSimulation, "reset", count_reset)
        op, game_mode = MODE_COMMANDS[mode]
        state = client.command(op, map_id=map_id, challenge=mode == "distance_challenge")
        # 前端的环岛计时赛、巡航/挑战与生涯赛事各自绑定到三大旗舰图。
        if mode == "time_trial":
            expected_map = map_id if bridge.MAP_BY_ID[map_id].track == "coastal" else "mountain-touge"
        else:
            expected_map = map_id
        assert state["run_mode"] == mode
        assert state["active_map_id"] == expected_map
        assert host.session.mode == game_mode
        assert host.session.simulation.road_shape == bridge.MAP_BY_ID[expected_map].road_shape
        assert state["phase"] == (
            "countdown" if mode in {"career", "time_trial", "distance_challenge"} else "driving"
        )
        if mode == "free_drive":
            if expected_map == "metro-interchange":
                expected_traffic = bridge.TRAFFIC_DENSITIES[host.traffic_density].cars
                assert resets == [expected_traffic]
                assert host.session.simulation.traffic_count == expected_traffic
                assert len(host.session.current.traffic) == expected_traffic
            else:
                assert resets == [0]
                assert host.session.simulation.traffic_count == 0
                assert not host.session.current.traffic
        complete_countdown(host)
        tick = host.session.current.tick
        client.control(keys=1)
        host._step_driving_ticks(3.1 * FIXED_DT)
        assert host.session.current.tick == tick + 3
        assert host.session.last_control.throttle > 0
        host._send_snapshot()
        assert int(snapshot_fields(client.receive(b"SNAP "))[12]) == 2


@pytest.mark.parametrize("density,count", [("light", 6), ("normal", 12), ("busy", 18)])
@pytest.mark.parametrize("challenge", [False, True])
def test_endless_modes_apply_traffic_density(open_host, density, count, challenge):
    with open_host() as (host, client):
        state = client.command(
            "start_endless", map_id="expressway-amber", traffic_density=density, challenge=challenge
        )
        assert state["traffic_density"] == density
        assert host.session.simulation.traffic_count == count
        complete_countdown(host)
        host._step_driving_ticks(FIXED_DT)
        host._send_snapshot()
        assert len(traffic_fields(client.receive(b"TRAF "))) == count
        client.command("menu")
        host._send_snapshot()
        assert traffic_fields(client.receive(b"TRAF ")) == []


def test_garage_commands_and_persistence(open_host):
    with open_host() as (host, client):
        assert len(GARAGE_CARS) == 8
        for car in GARAGE_CARS:
            state = client.command("select_car", design_id=car.design_id)
            assert state["vehicle"]["id"] == car.design_id
            assert [c["id"] for c in state["cars"] if c["selected"]] == [car.design_id]
        design_id = "gr86-2022-premium-6mt"
        client.command("select_car", design_id=design_id)
        assert client.command("select_paint", paint_index=3)["vehicle"]["paint_index"] == 3

    with open_host() as (host, client):
        assert client.command("sync_state")["vehicle"]["paint_index"] == 3
        assert client.command("reset_paint")["vehicle"]["paint_index"] == DEFAULT_PAINT[design_id]

        base = vehicle_design(design_id).config
        for key, value in (("power_pct", 110), ("mass_pct", 96), ("drag_pct", 90), ("front_spring", 42)):
            state = client.command("set_setup", key=key, value=value)
            assert next(row["value"] for row in state["setup_fields"] if row["key"] == key) == value
        tuned = host.vehicle.config
        assert tuned.mass == pytest.approx(base.mass * 0.96)
        assert tuned.drag_coefficient == pytest.approx(base.drag_coefficient * 0.90)
        assert tuned.suspension_spring_rates[:2] == (42000, 42000)
        assert [t for _, t in tuned.torque_curve] == pytest.approx([t * 1.1 for _, t in base.torque_curve])

        part = "street-power"
        state = client.command("install_part", part_id=part)
        assert next(p["installed"] for p in state["parts"] if p["id"] == part)
        assert host.vehicle.config != tuned
        client.command("restore_stock")
        assert host.vehicle.config == tuned
        assert not client.command("reset_factory")["vehicle"]["is_modified"]
        assert host.vehicle.config == base

    with open_host() as (host, client):
        assert client.command("sync_state")["vehicle"]["paint_index"] == DEFAULT_PAINT[design_id]
        assert host.vehicle.config == base


def test_paused_settings_wait_for_next_run_and_clear_input(open_host):
    with open_host() as (host, client):
        assert client.command("set_driving_mode", mode="simulation")["settings"]["driving_mode"] == "simulation"
        for assist in ("abs", "tcs", "esc"):
            state = client.command("toggle_assist", assist=assist)
            assert state["settings"][assist] is False

        client.command("start_free_drive")
        locked = host.session.simulation.config
        client.control(keys=5)
        assert host.session.keyboard.pressed == {"w", "a"}
        host._accum = FIXED_DT / 2
        client.control(keys=5, action=1, seq=7)
        assert host.session.phase == Phase.PAUSED
        assert not host.session.keyboard.pressed
        assert host._accum == 0

        state = client.command("set_driving_mode", mode="game")
        assert state["settings"]["driving_mode"] == "game"
        assert "下一场驾驶生效" in state["notice"]
        for assist in ("abs", "tcs", "esc"):
            state = client.command("toggle_assist", assist=assist)
            assert state["settings"][assist] is True
            assert "下一场驾驶生效" in state["notice"]
        assert host.session.simulation.config is locked
        assert host.session.driving_mode == bridge.DrivingMode.SIMULATION
        host._send_snapshot()
        fields = snapshot_fields(client.receive(b"SNAP "))
        assert int(fields[12]) == 3
        assert int(fields[17]) == 0

        client.control(action=1, seq=7)
        assert host.session.phase == Phase.PAUSED
        client.control(action=1, seq=8)
        assert host.session.phase == Phase.DRIVING
        host._step_driving_ticks(FIXED_DT)
        assert host.session.current.tick == 1
        client.control(action=2, seq=9)
        assert host.session.current.tick == 0
        assert host.session.driving_mode == bridge.DrivingMode.GAME
        host._send_snapshot()
        assert int(snapshot_fields(client.receive(b"SNAP "))[17]) & 21 == 21

        client.control(keys=1)
        host._accum = FIXED_DT / 2
        client.command("menu")
        assert not host.session.keyboard.pressed
        assert host._accum == 0


def test_nonlinear_damper_setup_is_locked(open_host):
    with open_host() as (host, _):
        curve = (
            (-0.5, -1500.0), (-0.2, -900.0), (-0.05, -250.0), (0.0, 0.0),
            (0.05, 400.0), (0.2, 1300.0), (0.5, 2400.0),
        )
        config = replace(
            host.vehicle.config, unsprung_enabled=True, suspension_damper_curves=(curve,) * 4
        )
        replace(host.vehicle, config=config).save(host.workspace_path)

    with open_host() as (host, client):
        assert host.vehicle.config == config
        saved = host.workspace_path.read_bytes()
        for key in ("front_bump", "rear_rebound"):
            state = client.command("set_setup", key=key, value=13)
            assert next(row["locked"] for row in state["setup_fields"] if row["key"] == key)
            assert "原厂固定调校" in state["notice"]
        assert host.vehicle.config == config
        assert host.workspace_path.read_bytes() == saved


@pytest.mark.parametrize("op", ["start_free_drive", "start_endless"])
@pytest.mark.parametrize("via_ctrl", [False, True])
def test_recover_preserves_tick_and_traffic(open_host, op, via_ctrl):
    with open_host() as (host, client):
        client.command(op, map_id="expressway-morning", traffic_density="busy")
        client.control(keys=1)
        host._step_driving_ticks(3.1 * FIXED_DT)
        before = host.session.current
        host._impact_intensity = 0.75
        if via_ctrl:
            client.control(action=3, seq=1)
            assert host._state_dirty
            host._send_state()  # 生产主循环发送 CTRL 触发的 dirty STATE。
        else:
            client.send(b'CMD 2 {"op":"recover"}\n')
            client.pump()
        fields = snapshot_fields(client.receive(b"SNAP "))
        state = client.state()
        after = host.session.current
        assert after.tick == before.tick > 0
        assert after.traffic == before.traffic
        assert len(after.traffic) == (18 if op == "start_endless" else 0)
        assert after.contact_epoch != before.contact_epoch
        assert "player_reset" in after.events
        assert state["notice"] == "已复位至当前路段中心"
        assert state["phase"] == "driving"
        assert float(fields[29]) == 0


def test_recover_reports_blocked_and_finishes_career(open_host, monkeypatch):
    with open_host() as (host, client):
        client.command("start_career", event_id="first-drive")
        complete_countdown(host)
        sim = host.session.simulation
        before = host.session.current
        with monkeypatch.context() as patch:
            patch.setattr(sim, "recover_player", lambda: False)
            blocked = client.command("recover")
        assert blocked["notice"] == host.session.notice == "附近暂时没有安全空位，请稍后再试"
        assert blocked["phase"] == "driving"
        assert host.session.current is before

        client.control(keys=1)
        host._accum = FIXED_DT / 2
        finished = client.command("recover")
        assert finished["phase"] == "results"
        assert finished["notice"] == "已复位至当前路段中心"
        assert not finished["result"]["succeeded"]
        assert "复位" in finished["result"]["reason"]
        assert not host.session.keyboard.pressed
        assert host._accum == 0


@pytest.mark.parametrize("reset_epoch", [False, True])
def test_audio_receives_earlier_impacts_in_batch(open_host, monkeypatch, reset_epoch):
    with open_host() as (host, client):
        client.command("start_free_drive")
        initial = host.session.current
        impact = ImpactEvent(
            initial.contact_epoch, initial.tick + 1, 0, (1,), "steel", 900, 850,
            2, 0, (0, 0, 0), (1, 0, 0), "front", 1,
        )
        epoch = initial.contact_epoch + int(reset_epoch)
        snapshots = iter((
            replace(initial, tick=initial.tick + 1, impacts=(impact,)),
            replace(initial, tick=initial.tick + 2, contact_epoch=epoch,
                    events=("player_reset",) if reset_epoch else ()),
            replace(initial, tick=initial.tick + 3, contact_epoch=epoch),
        ))

        def tick():
            host.session.current = next(snapshots)

        def finish_after_audio(*args, **kwargs):
            host.running = False

        step = host._step_driving_ticks
        monkeypatch.setattr(host.session, "tick", tick)
        monkeypatch.setattr(host, "_step_driving_ticks", lambda _: step(3.1 * FIXED_DT))
        host.soundscape = SimpleNamespace(update=Mock(side_effect=finish_after_audio), close=Mock())
        host.audio_base = SimpleNamespace(update=Mock(), close=Mock())
        host._impact_intensity = 0.75
        host.run()
        host.soundscape.update.assert_called_once()
        snapshot = host.soundscape.update.call_args.args[0]
        assert snapshot.tick == initial.tick + 3
        assert snapshot.impacts == (() if reset_epoch else (impact,))
        if reset_epoch:
            assert host._impact_intensity == 0


def finish_from_progress(host, client, elapsed):
    complete_countdown(host)
    start = host.session.highway_progress()
    run = host.session.highway
    # 将规则输入推进到终点，随后用真实物理步触发宿主结算和 UDP 回包。
    run.update(start + run.snapshot.target, 0, elapsed)
    assert run.snapshot.finished and run.snapshot.succeeded
    host._step_driving_ticks(FIXED_DT)
    assert host.session.phase == Phase.RESULTS
    assert host._accum == 0
    return client.command("sync_state")["result"]


def test_distance_challenge_best_persists_and_is_keyed(open_host):
    def start(client, map_id="coastal-corridor", density="normal"):
        client.command("start_endless", map_id=map_id, challenge=True, traffic_density=density)

    with open_host() as (host, client):
        start(client)
        complete_countdown(host)
        client.command("set_traffic_density", density="busy")
        first = finish_from_progress(host, client, 160)
        path = host.data_root / "distance-challenge-best.json"
        assert (first["best_stars"], first["best_seconds"]) == (2, 160)
        assert json.loads(path.read_bytes()) == {"coastal-corridor:normal": [2, 160]}

    with open_host() as (host, client):
        start(client)
        complete_countdown(host)
        failed = client.command("recover")["result"]
        assert not failed["succeeded"]
        assert (failed["best_stars"], failed["best_seconds"]) == (2, 160)

        for elapsed, best in ((165, (2, 160)), (135, (3, 135)), (120, (3, 120))):
            start(client)
            result = finish_from_progress(host, client, elapsed)
            assert (result["best_stars"], result["best_seconds"]) == best
        assert json.loads(path.read_bytes()) == {"coastal-corridor:normal": [3, 120]}

        for map_id, density in (("metro-interchange", "normal"), ("coastal-corridor", "busy")):
            start(client, map_id, density)
            complete_countdown(host)
            result = client.command("recover")["result"]
            assert (result["best_stars"], result["best_seconds"]) == (0, None)

    path.write_text("{broken", encoding="utf-8")
    with open_host() as (host, client):
        start(client)
        complete_countdown(host)
        failed = client.command("recover")["result"]
        assert (failed["best_stars"], failed["best_seconds"]) == (0, None)
        start(client)
        finish_from_progress(host, client, 130)
        assert json.loads(path.read_bytes()) == {"coastal-corridor:normal": [3, 130]}


def test_first_career_win_is_saved_and_reloaded(open_host):
    with open_host() as (host, client):
        client.command("start_career", event_id="first-drive")
        complete_countdown(host)
        client.control(keys=1)
        assert host.session.keyboard.pressed == {"w"}
        result = finish_from_progress(host, client, 25)
        assert result["succeeded"]
        assert result["best_stars"] == 3
        assert result["best_seconds"] == 25
        assert result["credits_earned"] > 0
        assert not host.session.keyboard.pressed
        assert (host.data_root / "career.json").is_file()

    with open_host() as (_, client):
        state = client.command("select_event", event_id="first-drive")
        assert state["event"]["best_stars"] == 3
        assert state["event"]["best_seconds"] == 25
        assert state["career"]["credits"] == result["credits_earned"]


def test_analog_control_packet_drives_and_switches_cleanly_with_keyboard(open_host):
    with open_host() as (host, client):
        client.command("start_free_drive", map_id="coast-club")
        client.send(b"CTRLA 0.75 0.0 -0.45 0 0 0\n")
        client.pump()
        assert host._human_controller is host._analog_controller
        assert host._analog_controller.throttle == pytest.approx(0.75)
        assert host._analog_controller.steering == pytest.approx(-0.45)
        for _ in range(90):
            host._step_driving_ticks(bridge.FIXED_DT)
        assert host.session.current.player.speed > 1.0
        assert host.session.current.player.steering < -0.05

        client.control(keys=1)
        assert host._human_controller is host.session.keyboard
        assert host._analog_controller.throttle == 0.0
        assert host._analog_controller.steering == 0.0
        assert host.session.keyboard.pressed == {"w"}

        client.send(b"CTRLA 0.0 0.5 0.3 0 0 16\n")
        client.pump()
        assert host._human_controller is host._analog_controller
        assert not host.session.keyboard.pressed
        assert host._analog_controller.direction == -1
        assert host._analog_controller.brake == pytest.approx(0.5)


def test_analog_control_clamps_range_and_rejects_malformed_or_nan(open_host):
    with open_host() as (host, client):
        client.command("start_free_drive", map_id="coast-club")
        client.send(b"CTRLA 2.5 -0.4 3.2 0 0\n")
        client.pump()
        assert host._analog_controller.throttle == pytest.approx(1.0)
        assert host._analog_controller.brake == pytest.approx(0.0)
        assert host._analog_controller.steering == pytest.approx(1.0)

        for bad in (
            b"CTRLA nan 0.0 0.0 0 0\n",
            b"CTRLA 0.5 inf 0.0 0 0\n",
            b"CTRLA 0.5 0.0 -inf 0 0\n",
            b"CTRLA 0.5 0.0\n",
            b"CTRLA bad 0.0 0.0 0 0\n",
        ):
            client.send(bad)
            client.pump()
        assert host._analog_controller.throttle == pytest.approx(1.0)
        assert host._analog_controller.steering == pytest.approx(1.0)


def test_recover_emits_toast_seq_for_success_and_blocked(open_host, monkeypatch):
    with open_host() as (host, client):
        client.command("start_free_drive", map_id="coast-club")
        base_seq = client.command("sync_state")["toast_seq"]
        client.send(b"CTRLA 0.0 0.0 0.0 3 1 0\n")
        client.pump()
        state = client.command("sync_state")
        assert state["toast_seq"] == base_seq + 1
        assert "复位" in state["toast_text"]

        def fake_blocked_reset():
            current = host.session.current
            host.session.current = bridge.replace(current, events=("reset_blocked",))

        monkeypatch.setattr(host.session, "reset_player", fake_blocked_reset)
        client.send(b"CTRLA 0.0 0.0 0.0 3 2 0\n")
        client.pump()
        blocked_state = client.command("sync_state")
        assert blocked_state["toast_seq"] == base_seq + 2
        assert "空位" in blocked_state["toast_text"]


def test_ue5_ghost_store_round_trip_version_isolation_and_corruption_guard(tmp_path):
    from ue5_ghost import UE5GhostRecorder, UE5GhostStore

    store = UE5GhostStore(tmp_path / "ghosts")
    key = store.ghost_key("coast-club", "career", "coast-sprint")
    rec = UE5GhostRecorder()
    rec.append(0.0, 0.0, 0.0, 0.5, 355.0, 0.0, 0.0, 0.0, 10.0)
    rec.append(0.5, 0.0, 10.0, 0.5, 5.0, 1.0, -1.0, 4.0, 20.0)
    rec.append(1.0, 2.0, 25.0, 0.6, 15.0, 0.5, 0.0, 2.0, 25.0)
    lap = rec.build(
        key=key,
        map_id="coast-club",
        run_mode="career",
        event_id="coast-sprint",
        design_id="gr86-2022-premium-6mt",
        physics_version="phys-v1",
        seconds=1.0,
    )
    assert lap is not None
    saved = store.save(lap)
    assert saved.is_file()

    loaded = store.load(
        key,
        map_id="coast-club",
        run_mode="career",
        event_id="coast-sprint",
        physics_version="phys-v1",
    )
    assert loaded is not None
    pose = loaded.pose_at(0.25)
    assert pose is not None
    assert pose.y == pytest.approx(5.0)
    assert pose.heading % 360.0 == pytest.approx(0.0, abs=1e-6)
    assert loaded.pose_at(5.0) is None

    assert (
        store.load(
            key,
            map_id="coast-club",
            run_mode="career",
            event_id="coast-sprint",
            physics_version="phys-v2",
        )
        is None
    )

    saved.write_bytes(b"corrupted-ghost-bytes")
    assert (
        store.load(
            key,
            map_id="coast-club",
            run_mode="career",
            event_id="coast-sprint",
            physics_version="phys-v1",
        )
        is None
    )


def test_career_best_saves_ghost_and_streams_udp_ghost_packet_next_run(open_host):
    with open_host() as (host, client):
        client.command("start_career", event_id="first-drive")
        complete_countdown(host)
        client.send(b"CTRLA 0.8 0.0 0.0 0 0 0\n")
        client.pump()
        for _ in range(25):
            host._step_driving_ticks(bridge.FIXED_DT)
        result = finish_from_progress(host, client, 25)
        assert result["succeeded"]
        assert host._active_ghost is not None
        assert host._active_ghost.frames >= 25

        client.command("start_career", event_id="first-drive")
        complete_countdown(host)
        host._send_snapshot()
        ghost_pkt = client.receive(b"GHOST ")
        parts = ghost_pkt.decode("ascii").strip().split()
        assert parts[0] == "GHOST"
        assert parts[1] == "1"
        assert len(parts) == 11
        assert all(math.isfinite(float(v)) for v in parts[2:10])
        assert parts[10] == host.vehicle.design_id

        client.command("menu")
        host._send_snapshot()
        hide_pkt = client.receive(b"GHOST ")
        assert hide_pkt == b"GHOST 0\n"


def test_recovered_run_invalidates_ghost_recording(open_host):
    with open_host() as (host, client):
        client.command("start_career", event_id="first-drive")
        complete_countdown(host)
        for _ in range(10):
            host._step_driving_ticks(bridge.FIXED_DT)
        client.send(b"CTRLA 0.0 0.0 0.0 3 1 0\n")
        client.pump()
        assert host._ghost_recorder is not None
        assert host._ghost_recorder.invalidated
        assert host.session.phase == Phase.RESULTS
        assert host._active_ghost is None


def test_workspace_controller_profile_handoff_and_hot_reload(open_host):
    from vehicle_designs import vehicle_design
    from vehicle_workspace import WorkspaceVehicle

    with open_host() as (host, client):
        design = vehicle_design("gr86-2022-premium-6mt")
        ws = WorkspaceVehicle(
            design.id,
            design.config,
            controller_profile={"mode": "coord_abs_dyc", "version": "v4.0", "feedback": "truth"},
        )
        ws.save(host.workspace_path)
        reloaded = WorkspaceVehicle.load(host.workspace_path)
        assert reloaded is not None
        assert reloaded.controller_profile == {
            "mode": "coord_abs_dyc",
            "version": "v4.0",
            "feedback": "truth",
        }

        state = client.command("reload_workspace_vehicle")
        assert state["vehicle"]["controller_mode"] == "ABS-DYC v4.0"
        client.command("start_free_drive", map_id="coast-club")
        assert host.session.simulation._chassis_controller is not None
        client.send(b"CTRLA 0.8 0.0 0.0 0 0 0\n")
        client.pump()
        for _ in range(90):
            host._step_driving_ticks(bridge.FIXED_DT)
        client.send(b"CTRLA 0.0 0.9 0.35 0 0 0\n")
        client.pump()
        for _ in range(30):
            host._step_driving_ticks(bridge.FIXED_DT)
        assert host.session.current.solver_diagnostics.emergency_damped_count == 0

        client.command("pause")
        next_design = vehicle_design("subaru-wrx-sti")
        WorkspaceVehicle(next_design.id, next_design.config).save(host.workspace_path)
        active_config = host.session.vehicle_config
        paused = client.command("reload_workspace_vehicle")
        assert "返回车库" in paused["toast_text"]
        assert host.vehicle.design_id == design.id
        assert host.session.vehicle_config is active_config

        client.command("menu")
        client.command("reload_workspace_vehicle")
        assert host.vehicle.design_id == next_design.id
        assert host.session.vehicle_config.mass == next_design.config.mass

        host.workspace_path.write_text("{}", encoding="utf-8")
        malformed = client.command("reload_workspace_vehicle")
        assert "读取失败" in malformed["toast_text"]
        assert host.vehicle.design_id == next_design.id


@pytest.mark.parametrize("mode", ["keyboard", "analog", "ai"])
def test_stale_frontend_control_releases_actuators_and_allows_fresh_input(open_host, mode):
    with open_host() as (host, client):
        client.command("start_free_drive", map_id="coast-club")
        if mode == "analog":
            client.send(b"CTRLA 0.8 0.0 0.25 0 0 0\n")
            client.pump()
        elif mode == "ai":
            client.command("set_driving_system", driving_system=VehicleDrivingSystemProfile(
                driver_policy_id="rule_highway_v1",
            ).to_dict())
            client.command("toggle_ai")
            assert host.driving.takeover.ai_enabled
        else:
            client.control(keys=1 | 8)
        host._step_driving_ticks(FIXED_DT)
        assert host.session.last_control.throttle > 0.

        host.last_ctrl_time = perf_counter() - bridge.CONTROL_TIMEOUT_S
        host._step_driving_ticks(FIXED_DT)
        neutral = host.session.last_control
        assert (neutral.throttle, neutral.brake, neutral.steering) == (0., 0., 0.)
        assert not host.driving.takeover.ai_enabled

        client.control(keys=1)
        host._step_driving_ticks(FIXED_DT)
        assert host.session.last_control.throttle == 1.


def test_small_physical_steering_angle_is_preserved_for_live_and_ghost_wheels(open_host):
    with open_host() as (host, client):
        client.command("start_time_trial", map_id="coastal-loop")
        complete_countdown(host)
        client.send(b"CTRLA 0.25 0.0 0.03 0 0 0\n")
        client.pump()
        for _ in range(36):
            host._step_driving_ticks(FIXED_DT)
        angle = host.session.current.player.steering
        assert 0.1 < angle < 1.5
        host._save_ghost_if_valid(host._current_ghost_time())
        host._send_snapshot()
        fields = snapshot_fields(client.receive(b"SNAP ", lambda p: float(snapshot_fields(p)[27]) > 0.))
        assert float(fields[28]) == pytest.approx(angle, abs=.0051)
        ghost = client.receive(b"GHOST 1 ").split()
        assert float(ghost[8]) == pytest.approx(angle, abs=.0051)


def test_restart_closes_old_telemetry_segment_and_continues_recording(open_host):
    from pathlib import Path

    from lab_records import load_record

    with open_host() as (host, client):
        client.command("start_free_drive", map_id="coast-club")
        client.command("toggle_telemetry")
        for _ in range(40):
            host._step_driving_ticks(FIXED_DT)
        client.command("pause")
        restarted = client.command("restart")
        assert restarted["telemetry_recording"] is True
        first = Path(restarted["last_telemetry_dir"])
        assert len(load_record(first).samples) == 40

        for _ in range(6):
            host._step_driving_ticks(FIXED_DT)
        stopped = client.command("toggle_telemetry")
        second = Path(stopped["last_telemetry_dir"])
        assert second != first
        assert len(load_record(second).samples) == 6
        assert first.is_dir()


def test_coastal_ai_assistance_disables_scoring_until_restart(open_host):
    with open_host() as (host, client):
        client.command("start_time_trial", map_id="coastal-loop")
        client.command("set_driving_system", driving_system=VehicleDrivingSystemProfile(
            driver_policy_id="rule_highway_v1",
        ).to_dict())
        client.command("toggle_ai")
        complete_countdown(host)
        client.control(keys=4)
        race = host.session.race
        assert host._ai_assisted_run and not host.driving.takeover.ai_enabled

        def complete_lap():
            race.begin()
            for step in range(1, 1002):
                point = race.circuit.point_at(race.circuit.length * step / 1000)
                player = SimpleNamespace(position=(point.x, point.y, point.z + .42), speed=30.)
                race.update(SimpleNamespace(player=player), .1)
            assert race.snapshot.finished and not race.snapshot.invalidated

        complete_lap()
        host._handle_run_finished()
        assert host.result_summary["ai_assisted"] is True
        assert not race.snapshot.new_best
        assert race.scores.get(GameMode.TIME_TRIAL, race.score_id) is None
        assert not race.scores.path.exists()

        client.command("restart")
        complete_countdown(host)
        complete_lap()
        assert race.snapshot.new_best and race.scores.path.is_file()


def test_live_telemetry_toggle_exports_valid_lab_record(open_host, monkeypatch):
    from pathlib import Path

    import ue5_telemetry
    from lab_records import load_record, recalculate

    with open_host() as (host, client):
        client.command("start_free_drive", map_id="coast-club")
        started = client.command("toggle_telemetry")
        assert started["telemetry_recording"] is True
        client.send(b"CTRLA 0.7 0.0 0.1 0 0 0\n")
        client.pump()
        for _ in range(30):
            host._step_driving_ticks(bridge.FIXED_DT)

        recorder = host._telemetry_recorder
        with monkeypatch.context() as patch:
            def fail_export(_record, folder):
                folder.mkdir()
                (folder / "experiment.json").write_text("{}", encoding="utf-8")
                raise OSError("暂时无法写入")

            patch.setattr(ue5_telemetry, "export_record", fail_export)
            pending = client.command("toggle_telemetry")
            assert pending["telemetry_recording"] is False
            assert host._telemetry_recorder is recorder
            assert pending["telemetry_frames"] >= 30
            assert not pending["last_telemetry_dir"]
            assert not list((host.data_root / "live-telemetry").iterdir())

        stopped = client.command("toggle_telemetry")
        assert stopped["telemetry_recording"] is False
        assert host._telemetry_recorder is None
        exported_dir = Path(stopped["last_telemetry_dir"])
        assert exported_dir.is_dir()
        assert (exported_dir / "experiment.json").is_file()
        assert (exported_dir / "snapshots.bin").is_file()

        record = load_record(exported_dir)
        assert record.metadata["mode"] == "ue5_live_drive"
        assert record.metadata["drive_context"]["map_id"] == "coastal-corridor"
        assert len(record.samples) >= 30
        with pytest.raises(ValueError, match="不支持试验台平地离线复算"):
            recalculate(record)


def test_ai_toggle_and_one_frame_human_takeover(open_host):
    with open_host() as (host, client):
        client.command("set_driving_system", driving_system=VehicleDrivingSystemProfile(
            driver_policy_id="rule_highway_v1",
        ).to_dict())
        client.command("start_endless", map_id="expressway-amber", traffic_density="normal", challenge=False)
        enabled = client.command("toggle_ai")
        assert enabled["ai_enabled"] is True
        assert enabled["driving_system"]["driver_policy_id"] == "rule_highway_v1"
        assert enabled["ai_assisted_run"] is True
        assert enabled["driving_status"]["control_state"] == "BLENDING_TO_AI"

        # AI 推进 0.75 秒，应产生明显前进车速
        for _ in range(90):
            host._step_driving_ticks(bridge.FIXED_DT)
        assert host.session.current.player.speed > 1.0

        # 键盘按刹车 (S=2) 应 1 帧立即接管，且零残留油门
        client.send(b"CTRL 2 0 0\n")
        client.pump()
        assert host.driving.takeover.ai_enabled is False
        assert host._human_controller is host.session.keyboard
        ctrl = host.session.controller.sample(host.session.current, bridge.FIXED_DT)
        assert ctrl.brake == 1.0 and ctrl.throttle == 0.0
        assert "人工已接管驾驶" in host._toast_text

        # 显式开启实验策略后也可用手柄即时接管。
        client.control(keys=0)
        client.command("apply_driving_preset", preset="ai_cruise")
        enabled2 = client.command("toggle_ai")
        assert enabled2["ai_enabled"] is True
        assert enabled2["driving_system"]["driver_policy_id"] == "ppo_highway_44d_v1"
        client.send(b"CTRLA 0.0 0.0 0.45 0 0 0\n")
        client.pump()
        assert host.driving.takeover.ai_enabled is False
        assert host._human_controller is host._analog_controller
        ctrl2 = host.session.controller.sample(host.session.current, bridge.FIXED_DT)
        assert ctrl2.throttle == 0.0 and ctrl2.steering == pytest.approx(0.45)


def test_ai_missing_or_corrupt_weights_safe_refusal(open_host, tmp_path):
    with open_host() as (host, client):
        client.command("apply_driving_preset", preset="ai_cruise")
        original = host.driving_catalog.strategies["ppo_highway_44d_v1"]
        package = tmp_path / "CoastalDrive/driving-systems" / original.id
        package.mkdir(parents=True)
        (package / "strategy.json").write_text(json.dumps(original.manifest), encoding="utf-8")
        client.command("refresh_driving_catalog")
        state = client.command("start_endless", map_id="coastal-corridor", traffic_density="light")
        assert not state["driving_status"]["ai_ready"]
        refused = client.command("toggle_ai")
        assert not refused["ai_enabled"]
        assert "缺少策略权重" in refused["toast_text"]
        assert refused["driving_system"]["driver_policy_id"] == original.id
        ctrl = host.session.controller.sample(host.session.current, FIXED_DT)
        assert ctrl.throttle == 0.0 and ctrl.brake == 0.0

        (package / "weights.npz").write_bytes(b"wrong")
        client.command("refresh_driving_catalog")
        refused = client.command("toggle_ai")
        assert not refused["ai_enabled"]
        assert "SHA-256 不匹配" in refused["toast_text"]


def test_ai_takeover_keeps_control_source_segments_in_exported_telemetry(open_host):
    from pathlib import Path

    from lab_records import load_record

    with open_host() as (host, client):
        client.command("set_driving_system", driving_system=VehicleDrivingSystemProfile(
            driver_policy_id="rule_highway_v1",
        ).to_dict())
        client.command("start_endless", map_id="expressway-morning", traffic_density="light", challenge=False)
        client.command("toggle_ai")
        client.command("toggle_telemetry")
        for _ in range(12):
            host._step_driving_ticks(bridge.FIXED_DT)
        ai_last_tick = host.session.current.tick

        client.send(b"CTRL 2 0 0\n")
        client.pump()
        for _ in range(12):
            host._step_driving_ticks(bridge.FIXED_DT)
        stopped = client.command("toggle_telemetry")
        record = load_record(Path(stopped["last_telemetry_dir"]))
        assert record.metadata["drive_context"]["control_source"] == "mixed"
        first, second = record.metadata["driver"]["control_segments"]
        assert first["source"] == "ai_rule_highway_v1"
        assert second["source"] == "human"
        assert first["end_tick_exclusive"] == second["start_tick"] == ai_last_tick + 1
        assert second["end_tick_exclusive"] - first["start_tick"] == len(record.samples)


def test_driving_catalog_and_career_lockout(open_host):
    with open_host(map_id="coastal-corridor") as (host, client):
        state = client.command("refresh_driving_catalog")
        assert {"ppo_highway_44d_v1", "rule_highway_v1", "classic_frenet_mpc_v1"} <= {
            item["id"] for item in state["driving_catalog"]["policies"]
        }
        assert "ai_training" not in state
        profile = VehicleDrivingSystemProfile(
            driver_policy_id="ppo_highway_44d_v1", planner_id="frenet_lattice", tracker_id="mpc",
        )
        rejected = client.command("set_driving_system", driving_system=profile.to_dict())
        assert "冲突" in rejected["toast_text"]
        assert rejected["driving_system"]["driver_policy_id"] == "none"

        client.command("apply_driving_preset", preset="ai_cruise")
        state = client.command("start_career")
        assert not state["driving_status"]["ai_allowed"]
        assert state["driving_status"]["ai_ready"]
        denied = client.command("toggle_ai")
        assert denied["toast_text"] == "生涯赛事仅支持人工驾驶"
        assert not denied["ai_enabled"]
        denied = client.command("toggle_ai_shadow")
        assert denied["driving_status"]["control_state"] == "MANUAL"
        removed = client.command("start_live_evolution")
        assert removed["run_mode"] == "career"
        assert not (host.data_root / "ai-training").exists()


def test_ai_assisted_run_isolates_score_and_ghost(open_host):
    with open_host() as (host, client):
        client.command("set_driving_system", driving_system=VehicleDrivingSystemProfile(
            driver_policy_id="rule_highway_v1",
        ).to_dict())
        client.command("start_endless", map_id="coastal-corridor", traffic_density="light", challenge=True)
        host.session.phase = bridge.Phase.DRIVING
        client.command("toggle_ai")
        assert host._ai_assisted_run is True
        host.session.highway.succeeded = True
        host.session.highway.finished = True
        host.session.highway.elapsed = 120.0
        host.session.highway.distance = 5000.0
        host.session.highway.reason = "完成 5 公里挑战"
        host._handle_run_finished()
        assert host.result_summary is not None
        assert host.result_summary["ai_assisted"] is True
        assert "AI 辅助局不计入人工最佳" in host.result_summary["reason"]
        assert not host.distance_challenge.records


def test_shadow_adtraj_cleanup_and_state_datagram_budget(open_host):
    with open_host(map_id="coastal-corridor") as (host, client):
        client.command("apply_driving_preset", preset="ai_cruise")
        client.command("start_free_drive", traffic_count=0)
        client.command("toggle_ai_xray")
        shadow = client.command("toggle_ai_shadow")
        assert shadow["driving_status"]["control_state"] == "SHADOW"
        client.control(keys=1)
        host._step_driving_ticks(FIXED_DT)
        assert host.session.last_control.throttle == 1.0
        assert not host._ai_assisted_run
        host._send_snapshot()
        packet = client.receive(b"DRVSYS SHADOW ").split()
        assert packet[1] == b"SHADOW" and len(packet) == 8
        client.receive(b"AIXRAY 2 ")
        client.receive(b"ADTRAJ ")
        assert host._adtraj_was_visible

        client.command("toggle_ai_shadow")
        host._last_drvsys_t = 0.0
        host._send_snapshot()
        client.receive(b"AIXRAY 0\n")
        client.receive(b"ADTRAJ 0 0|\n")
        assert not host._adtraj_was_visible


def test_multi_station_radio_scene_context_and_next_track_udp(open_host):
    from test_soundscape import FakeBase

    from soundscape import Soundscape

    with open_host(map_id="expressway-amber") as (host, client):
        host.soundscape = Soundscape(
            FakeBase(),
            master_volume=host.audio_store.master_volume,
            effects_volume=host.audio_store.effects_volume,
            music_volume=host.audio_store.music_volume,
            radio_station=host.audio_store.radio_station,
            engine_volume=host.audio_store.engine_volume,
            ui_volume=host.audio_store.ui_volume,
        )
        # 切换全 7 个电台频道（0..6）均可正常持久化并返回洗牌袋内实时曲目元数据
        st = client.command("set_audio", radio=3)
        assert st["settings"]["radio_station"] == 3
        assert st["settings"]["radio_station_name"] == "疾速 FM"
        apex_ids = set(host.soundscape.music.station_defs[3]["tracks"])
        apex_titles = {
            m["title"] for m in host.soundscape.music.track_meta if m["id"] in apex_ids
        }
        first_title = st["settings"]["radio_track_title"]
        assert first_title in apex_titles
        assert st["settings"]["radio_track_pos"] == f"1/{len(apex_ids)}"

        # 驾驶中按 B 切歌（next_track）：必切换至不同曲目且游标推进
        client.command("start_free_drive", map_id="expressway-amber")
        nxt = client.command("next_track", step=1)
        assert nxt["settings"]["radio_track_title"] in apex_titles
        assert nxt["settings"]["radio_track_title"] != first_title
        assert nxt["settings"]["radio_track_pos"] == f"2/{len(apex_ids)}"

        # 切到场景随行 FM（station 6）自动匹配海滨山海长廊专属歌单
        auto_st = client.command("set_audio", radio=6)
        assert auto_st["settings"]["radio_station_name"] == "场景随行 FM"
        coast_ids = set(host.soundscape.music.map_playlists["coastal-corridor"])
        coast_titles = {
            m["title"] for m in host.soundscape.music.track_meta if m["id"] in coast_ids
        }
        assert auto_st["settings"]["radio_track_title"] in coast_titles

        # 菜单态切换车库场景歌单，非法场景上下文应安全拒绝
        client.command("menu")
        garage_st = client.command("set_music_context", context="garage")
        assert "海岸车库" in garage_st["settings"]["scene_music_label"]
        garage_titles = {
            m["title"] for m in host.soundscape.music.track_meta
            if m["id"] in set(host.soundscape.music.scene_playlists["garage"])
        }
        assert any(t in garage_st["settings"]["scene_music_label"] for t in garage_titles)
        bad_st = client.command("set_music_context", context="unknown_screen")
        assert "参数数值无效" in bad_st["notice"]
        assert host.music_context == "garage"

        # 车库/交互/鸣笛/AI 专属音效触发验证
        client.command("select_paint", paint_index=2)
        assert host.soundscape.cues.sounds["paint_spray"].play_count >= 1
        client.command("select_car", design_id="subaru-wrx-sti")
        assert host.soundscape.cues.sounds["car_rev"].play_count >= 1
        client.seq += 1
        client.send(f'CMD {client.seq} {{"op":"ui_cue","name":"camera"}}\n'.encode())
        client.pump()
        assert host.soundscape.cues.sounds["camera"].play_count >= 1
        client.command("start_free_drive", map_id="expressway-amber")
        assert host.soundscape.vehicle_fx.ignition.play_count >= 1
        client.seq += 1
        client.send(f'CMD {client.seq} {{"op":"horn"}}\n'.encode())
        client.pump()
        assert host.soundscape.vehicle_fx.car_horn.play_count >= 1
        client.command("apply_driving_preset", preset="ai_cruise")
        client.command("toggle_ai")
        assert host.soundscape.cues.sounds["ai_engage"].play_count >= 1
        client.command("toggle_ai")
        assert host.soundscape.cues.sounds["ai_disengage"].play_count >= 1


def test_flagship_career_snap_progress_weather_isolation_and_slalom_finish(open_host):
    from career_run import CareerResult
    from ue5_career import UE5_EVENT_BY_ID

    slalom_ev = UE5_EVENT_BY_ID["coast-slalom"]
    assert slalom_ev.distance == slalom_ev.gates[-1][0]

    with open_host(map_id="mountain-touge", run_mode="career") as (host, client):
        # 预先设置玩家自由驾驶偏好为锁定晴春（chapter 0），验证生涯赛事结束后完整恢复
        client.command("set_weather_mode", mode="locked", chapter=0, instant=True, toast=False)
        assert host.settings_store.weather_mode == "locked"
        assert host.settings_store.weather_chapter == 0

        # 1) 启动中段起跑的五连发卡下山（start_s=2150, distance=1550），验证 SNAP 进度为相对距离 0 而非 2150
        st = client.command("start_career", event_id="touge-hairpin")
        assert st["event"]["id"] == "touge-hairpin"
        assert abs(st["event"]["start_progress"] - 2150.0) < 5.0
        host.session.countdown_ticks = 0
        host.session.phase = bridge.Phase.DRIVING
        host.session.begin_driving()
        host._send_snapshot()
        snap_pkt = client.receive(b"SNAP ", lambda pkt: pkt.split()[13] == b"2").decode("ascii")
        parts = snap_pkt.split()
        progress_m = float(parts[10])
        goal_m = float(parts[11])
        elapsed_s = float(parts[12])
        career_start_m = float(parts[36])
        assert progress_m < 2.0, f"expected relative career progress near 0, got {progress_m}"
        assert goal_m == 1550.0
        assert elapsed_s < 0.2
        assert abs(career_start_m - 2150.0) < 5.0

        # 2) 启动暴雨整圈（locked chapter 3, mu=0.74）：按 K 不可改写赛事天时或玩家设置
        client.command("start_career", event_id="touge-storm-lap")
        assert host._weather_snapshot is not None
        assert host._weather_snapshot.chapter_index == 3
        assert host._last_weather_mu < 0.85
        client.command("cycle_weather")
        assert host._weather_snapshot.chapter_index == 3
        assert "锁定专属天时" in host._toast_text
        assert host.settings_store.weather_chapter == 0

        # 3) 切到金秋爬坡赛（同图同 start_s=0 复用句柄）：必须主动清掉暴雨湿滑表面区，恢复为该章节实际附着 μ=0.96
        client.command("start_career", event_id="touge-climb")
        assert host._weather_snapshot.chapter_index == 4
        assert abs(host._last_weather_mu - host._weather_snapshot.asphalt_mu) < 1e-6
        assert host._last_weather_mu >= 0.95

        # 4) 返回菜单时必须恢复玩家原锁定晴春天时偏好，并清掉旧生涯结果
        client.command("menu")
        assert host._weather_snapshot.chapter_index == 0
        assert host._weather_snapshot.locked is True
        assert host.session.highway.snapshot.career is None

        # 5) 越级完赛第 3 章赛事也应正常保存并结算新车/零件解锁提示
        client.command("start_career", event_id="metro-rush")
        win = CareerResult("metro-rush", 1350.0, position=2400.0, elapsed=82.0, finished=True, succeeded=True, stars=3, reason="完成赛事。")
        reward = host._record_career_result(win)
        assert reward["saved"] is True
        assert reward["credits"] == 3 * UE5_EVENT_BY_ID["metro-rush"].reward
        assert len(reward["unlocked"]) > 0


def test_driving_system_custom_click_xray_no_flicker_and_coord_guard(open_host):
    with open_host(map_id="coastal-corridor") as (host, client):
        # 1) 模拟车库单点编辑（preset_name="custom"）：必须正常保存而非被“未知预设”拒绝
        custom = VehicleDrivingSystemProfile(
            preset_name="custom",
            driver_policy_id="ppo_highway_44d_v1",
            chassis=ChassisConfig(mode="coord_abs_dyc", version="v4.0", feedback="sensor_ekf"),
        )
        st = client.command("set_driving_system", driving_system=custom.to_dict())
        assert st["driving_system"]["preset_name"] == "custom"
        assert st["driving_system"]["chassis"]["mode"] == "coord_abs_dyc"
        assert st["driving_system"]["chassis"]["feedback"] == "sensor_ekf"

        # 2) 在协调 ABS-DYC 启用时从系统设置点击 ABS/ESC 必须显式提示“协调底盘接管”
        guarded = client.command("toggle_assist", assist="abs")
        assert "协调底盘接管" in guarded["toast_text"]
        assert guarded["driving_system"]["chassis"]["abs_enabled"] is True

        # 3) 即使轨迹点列表暂时为空，AIXRAY 也不得误发 AIXRAY 0 闪烁掉线
        client.command("start_free_drive", traffic_count=0)
        client.command("toggle_ai_xray")
        client.command("toggle_ai_shadow")
        client.control(keys=1)
        host._step_driving_ticks(FIXED_DT)
        original_traj = host.driving.build_traj_points
        host.driving.build_traj_points = lambda: (0, ())
        try:
            host._last_drvsys_t = 0.0
            host._send_snapshot()
            client.receive(b"AIXRAY 2 ")
            assert host._ai_xray_was_visible is True
            assert host._adtraj_was_visible is False
        finally:
            host.driving.build_traj_points = original_traj





@pytest.mark.parametrize("op", ["pause", "recover"])
def test_drive_interruption_clears_ai_and_held_analog(open_host, op):
    with open_host() as (host, client):
        client.command("apply_driving_preset", preset="ai_cruise")
        client.command("start_free_drive", traffic_count=0)
        client.command("toggle_ai")
        client.send(b"CTRLA 0.8 0 0 0 0 0\n")
        client.pump()
        host._step_driving_ticks(FIXED_DT)
        assert host.driving.takeover.ai_enabled
        assert host.session.simulation.last_vehicle_command.throttle > 0.0
        state = client.command(op)
        assert state["driving_status"]["control_state"] == "MANUAL"
        if op == "pause":
            client.command("resume")
        host._step_driving_ticks(FIXED_DT)
        assert host.session.last_control.throttle == 0.0
        assert host.session.simulation.last_vehicle_command.throttle == 0.0


def test_catalog_refresh_preserves_manual_with_default_shadow(open_host):
    with open_host() as (host, client):
        profile = VehicleDrivingSystemProfile(driver_policy_id="rule_highway_v1", shadow_mode_default=True)
        client.command("set_driving_system", driving_system=profile.to_dict())
        client.command("start_time_trial", map_id="mountain-touge")
        complete_countdown(host)
        assert client.command("toggle_ai_shadow")["driving_status"]["control_state"] == "MANUAL"
        assert client.command("refresh_driving_catalog")["driving_status"]["control_state"] == "MANUAL"


def test_restore_tune_keeps_latest_driving_configuration(open_host):
    with open_host() as (host, client):
        client.command("set_setup", key="power_pct", value=110)
        profile = VehicleDrivingSystemProfile(
            driver_policy_id="rule_highway_v1", chassis=ChassisConfig(abs_enabled=False),
        )
        client.command("set_driving_system", driving_system=profile.to_dict())
        state = client.command("restore_stock")
        assert state["driving_system"] == profile.to_dict()
        assert host.vehicle.config.torque_curve == vehicle_design(host.vehicle.design_id).config.torque_curve
        assert not host.vehicle.config.braking.abs_enabled


def test_garage_cli_and_blending_hud_contract():
    from pathlib import Path

    source = (Path(bridge.__file__).resolve().parents[2] /
              "ue5/Source/CoastalCareerUE/CareerBridgeGameMode.cpp").read_text(encoding="utf-8")
    assert 'InitGarageTab <= 4' in source
    parser = source.split("void ACareerBridgeGameMode::ParseDrvSysPacket", 1)[1].split(
        "void ACareerBridgeGameMode::ParseAiXrayPacket", 1,
    )[0]
    assert 'TEXT("BLENDING_TO_MANUAL")' in parser


def test_oversized_state_preserves_entire_utf8_catalog(open_host, monkeypatch):
    with open_host() as (host, client):
        client.sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1048576)
        expected = [{"id": f"lab-{i}", "display_name": "闭环评测" * 120} for i in range(80)]
        monkeypatch.setattr(host.driving_catalog, "to_dict", lambda: {"policies": expected})
        host._send_state()
        parts = {}
        revision = None
        while True:
            packet = client.receive(b"STATEPART ")
            assert len(packet) <= 32100
            header, body = packet[:-1].split(b"|", 1)
            _, current, index, count = header.split()
            revision = current if revision is None else revision
            assert current == revision
            parts[int(index)] = body
            if len(parts) == int(count):
                break
        state = json.loads(b"".join(parts[index] for index in range(int(count))))
        assert state["driving_catalog"]["policies"] == expected
        assert not host._state_dirty


def test_wet_track_mu_matches_policy_and_exported_telemetry(open_host):
    with open_host() as (host, client):
        client.command("apply_driving_preset", preset="ai_cruise")
        client.command("start_free_drive", traffic_count=0)
        client.command("toggle_ai_shadow")
        client.command("toggle_telemetry")
        host._apply_weather_surface_friction(0.61)
        host._step_driving_ticks(2 * FIXED_DT)
        assert host.driving._last_obs[27] == pytest.approx(0.61)
        assert host.driving.build_xray_packet("test").split()[5] == "0.61"
        record = host._telemetry_recorder.build_record()
        assert record.metadata["drive_context"]["asphalt_mu"] == [0.61, 0.61]
        host._telemetry_recorder = None
        host._telemetry_recording = False


def test_legacy_tuning_backup_survives_profile_migration(open_host):
    from dataclasses import asdict
    from hashlib import sha256

    with open_host() as (host, client):
        data = asdict(host.vehicle)
        data.pop("driving_system")
        data["controller_profile"] = None
        digest = sha256(json.dumps(data, sort_keys=True, allow_nan=False).encode()).hexdigest()
        folder = host.workspace_path.parent / "tuning-backups"
        folder.mkdir()
        backup = folder / f"{digest}.json"
        backup.write_text(json.dumps({
            "schema": "coastal-workspace-vehicle-v1", "vehicle_config": data.pop("config"),
            **{key: value for key, value in data.items() if key != "controller_profile"},
        }), encoding="utf-8")
        tuned = replace(host.vehicle, config=replace(host.vehicle.config, mass=host.vehicle.config.mass + 10),
                        parameter_metadata={"tuning_previous": backup.name})
        tuned.save(host.workspace_path)
        client.command("reload_workspace_vehicle")
        client.command("apply_driving_preset", preset="ai_cruise")
        restored = client.command("restore_stock")
        assert host.vehicle.config.mass == vehicle_design(host.vehicle.design_id).config.mass
        assert restored["driving_system"]["driver_policy_id"] == "ppo_highway_44d_v1"


def test_keyboard_and_analog_override_respect_thresholds(open_host):
    with open_host() as (host, client):
        client.command("apply_driving_preset", preset="ai_cruise")
        client.command("start_free_drive", traffic_count=0)
        client.command("toggle_ai")
        client.send(b"CTRLA 0.12 0.01 0.04 0 0 0\n")
        client.pump()
        assert host.driving.takeover.ai_enabled
        client.send(b"CTRLA 0 0 0.35 0 0 0\n")
        client.pump()
        host._step_driving_ticks(FIXED_DT)
        assert host.session.last_control.steering == 0.35
        assert host.driving.takeover.state == "MANUAL"
        client.control(keys=0)
        client.command("toggle_ai")
        client.control(keys=2)
        host._step_driving_ticks(FIXED_DT)
        assert host.session.last_control.brake == 1
        assert host.driving.takeover.state == "MANUAL"


def test_control_timeout_inhibits_acc_and_recovers_on_fresh_packet(open_host):
    with open_host() as (host, client):
        client.command("set_driving_system", driving_system=VehicleDrivingSystemProfile(
            driver_policy_id="none", assist_mode="acc",
        ).to_dict())
        client.command("start_free_drive", map_id="coastal-corridor", traffic_count=0)
        host.last_ctrl_time = perf_counter() - bridge.CONTROL_TIMEOUT_S
        host._step_driving_ticks(FIXED_DT)
        assert (host.session.last_control.throttle, host.session.last_control.brake) == (0.0, 0.0)
        assert not host.driving.assist_active
        client.control(keys=0)
        host._step_driving_ticks(FIXED_DT)
        assert host.session.last_control.throttle > 0.0 and host.driving.assist_active


@pytest.mark.parametrize("map_id", ["mountain-touge", "metro-interchange"])
def test_flagship_closed_maps_run_time_trial_without_first_tick_invalidation(open_host, map_id):
    with open_host(map_id=map_id) as (host, client):
        client.command("start_time_trial", map_id=map_id)
        complete_countdown(host)
        assert host.session.race.circuit.score_id == f"{map_id}-v1"
        assert host.session.race.circuit.length > 4000.0
        client.control(keys=1)
        for _ in range(30):
            host._step_driving_ticks(FIXED_DT)
        assert not host.session.race.snapshot.invalidated, host.session.race.snapshot.invalid_reason


def test_career_locked_weather_blocks_all_weather_commands_and_preserves_settings(open_host):
    with open_host(map_id="mountain-touge") as (host, client):
        client.command("set_weather_mode", mode="locked", chapter=1, instant=True)
        assert host.settings_store.weather_chapter == 1
        client.command("start_career", event_id="touge-storm-lap")
        assert host._weather_snapshot.chapter_index == 3
        client.command("set_weather_mode", mode="locked", chapter=1, instant=True)
        assert host._weather_snapshot.chapter_index == 3
        assert host._weather_event_override is True
        client.command("set_weather_chapter", chapter=0, instant=True)
        assert host._weather_snapshot.chapter_index == 3
        assert host.settings_store.weather_chapter == 1


def test_out_of_order_commands_monotonic_action_flag_and_driving_patch_merge(open_host):
    with open_host() as (host, client):
        # 1) 乱序命令不因后发命令先到而被吞掉，且返回 CMDACK
        client.send(b'CMD 10 {"op":"set_music_context","context":"garage"}\n')
        client.send(b'CMD 9 {"op":"toggle_unit"}\n')
        client.pump()
        client.receive(b"CMDACK 10")
        client.receive(b"CMDACK 9")
        client.seq = 10
        client.send(b'CMD 11 {"op":"sync_state"}\n')
        client.pump()
        client.seq = 11
        state = json.loads(
            client.receive(b"STATE ", lambda p: json.loads(p[6:])["last_cmd_seq"] == 11)[6:]
        )
        assert state["settings"]["use_mph"] is True

        # 2) 车库快点两个独立开关走补丁合并，后一包不覆写前一包
        vid = host.vehicle.design_id
        s1 = client.command("patch_driving_system", vehicle_id=vid, patch={"preset_name": "custom", "chassis": {"abs_enabled": False}})
        s2 = client.command("patch_driving_system", vehicle_id=vid, patch={"preset_name": "custom", "chassis": {"tcs_enabled": False}})
        assert s1["driving_system"]["chassis"]["abs_enabled"] is False
        assert s2["driving_system"]["chassis"]["abs_enabled"] is False
        assert s2["driving_system"]["chassis"]["tcs_enabled"] is False
        # 过期车型 ID 补丁被忽略
        s3 = client.command("patch_driving_system", vehicle_id="wrong-car-id", patch={"chassis": {"abs_enabled": True}})
        assert s3["driving_system"]["chassis"]["abs_enabled"] is False

        # 3) ActionFlag 乱序回放（10 -> 11 -> 10）不得再次翻转暂停状态
        client.command("start_free_drive", map_id="coastal-corridor", traffic_count=0)
        host._apply_control(0, 1, 10)
        assert host.session.phase == Phase.PAUSED
        host._apply_control(0, 1, 11)
        assert host.session.phase == Phase.DRIVING
        host._apply_control(0, 1, 10)
        assert host.session.phase == Phase.DRIVING


def test_round3_client_reconnect_config_ordering_and_auto_career_weather_lock(open_host):
    with open_host(map_id="metro-interchange") as (host, _client):
        # R3-02: 乱序到达的旧驾驶系统补丁不得覆盖较新的选择
        vid = host.vehicle.design_id
        host._apply_command(20, {"op": "patch_driving_system", "vehicle_id": vid, "patch": {"chassis": {"abs_enabled": False}}})
        host._apply_command(19, {"op": "patch_driving_system", "vehicle_id": vid, "patch": {"chassis": {"abs_enabled": True}}})
        assert host.vehicle.driving_profile.chassis.abs_enabled is False

        # R3-01: 新 client_id 重连后重置序号窗口，seq=1 可正常生效
        host._apply_command(1, {"op": "toggle_mute", "client_id": "ue5-restart-1"})
        assert host.muted is True

        # R3-03: 自动天时生涯（trilogy-final-cup）同样禁止赛中改天时
        host._apply_command(2, {"op": "start_career", "event_id": "trilogy-final-cup", "client_id": "ue5-restart-1"})
        before_ch = host._weather_snapshot.chapter_index
        host._apply_command(3, {"op": "set_weather_chapter", "chapter": (before_ch + 2) % 7, "instant": True, "persist": False, "client_id": "ue5-restart-1"})
        assert host._weather_snapshot.chapter_index == before_ch
