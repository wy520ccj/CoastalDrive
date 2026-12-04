"""六种工程工况的执行器、车辆响应与记录复算。"""

import math
from dataclasses import asdict, replace
from itertools import pairwise

import pytest

from lab_experiment import (
    ENGINEERING_PRESETS,
    LabExperiment,
    LabOptions,
    load_coordinated_controller,
)
from lab_inputs import LabInputError
from lab_maneuvers import (
    ISO_3888_2_ENTRY_LEAD_M,
    evaluate_iso_3888_2_cones,
    iso_3888_2_centerline,
    iso_3888_2_corridor,
)
from lab_records import LabRecord, export_record, load_record, recalculate
from vehicle_state import FIXED_DT


def _run(maneuver, backend="fast_cpp", **overrides):
    options = LabOptions(maneuver=maneuver, **(ENGINEERING_PRESETS[maneuver] | overrides))
    run = LabExperiment(options, backend=backend)
    try:
        while not run.done:
            run.step()
        assert run.reason in ("stopped", "time_limit", "corridor_finished")
        assert run.backend == backend
        return LabRecord.from_run(run)
    finally:
        run.close()


def test_new_scalar_ranges_and_old_sine_at_default_frequency():
    old_options = asdict(LabOptions(maneuver="sine_steer", steering_deg=2.))
    for key in ("sine_freq_hz", "chirp_end_hz", "dwell_s"):
        old_options.pop(key)
    options = LabOptions(**old_options)
    assert (options.sine_freq_hz, options.chirp_end_hz, options.dwell_s) == (.5, 3.5, .5)
    for changes in ({"sine_freq_hz": .049}, {"chirp_end_hz": 8.01}, {"dwell_s": -1.}):
        with pytest.raises(LabInputError):
            replace(options, **changes)
    run = LabExperiment(options, backend="fast_cpp")
    try:
        for tick in range(361):
            time = tick * FIXED_DT
            wanted = 0. if time < options.onset else 2. * math.sin(2 * math.pi * .5 * (time - options.onset))
            assert run.command_at(time).steering.hex() == wanted.hex()
    finally:
        run.close()


@pytest.mark.parametrize("backend", ["fast_cpp", "reference"])
def test_full_throttle_from_rest_engages_and_shifts(backend):
    record = _run("full_throttle_accel", backend)
    speeds = [snapshot.player.speed * 3.6 for snapshot in record.snapshots]
    assert abs(speeds[0]) < 1e-6
    assert speeds[-1] > 110.
    assert 7. < next(i * FIXED_DT for i, speed in enumerate(speeds) if speed >= 100.) < 14.
    # 接合瞬态可短暂回落，持续加速期间逐秒车速保持上升。
    assert all(b > a for a, b in pairwise(speeds[::120]))
    assert min(b-a for a, b in pairwise(speeds)) > -.02
    assert {0, 1, 2, 3} <= {s.player.gear for s in record.snapshots}
    assert all(c.throttle == 1. and c.direction == 1 and c.gear is None and c.clutch is None
               and c.brake == 0. and c.steering == 0. for c in record.commands[1:])


def test_coastdown_slows_smoothly_in_neutral():
    record = _run("coastdown")
    speeds = [snapshot.player.speed * 3.6 for snapshot in record.snapshots]
    assert speeds[0] == pytest.approx(100.)
    assert 60. < speeds[-1] < 80.
    assert all(0. < a-b < .03 for a, b in pairwise(speeds))
    assert all(c.gear == 0 and c.clutch == 0. and c.throttle == c.brake == c.steering == 0.
               for c in record.commands[1:])


def test_sine_with_dwell_phase_and_steering_robot_response():
    record = _run("sine_with_dwell")
    options = LabOptions(**record.metadata["summary"]["options"])
    period = 1. / options.sine_freq_hz
    plateau_start = options.onset + .75 * period
    plateau_end = plateau_start + options.dwell_s
    plateau = []
    for tick, command in enumerate(record.commands[1:]):
        time = tick * FIXED_DT
        if time < options.onset or time >= options.onset + period + options.dwell_s:
            expected = 0.
        elif plateau_start <= time < plateau_end:
            expected = -options.steering_deg
            plateau.append(tick + 1)
        else:
            tau = time - options.onset - (options.dwell_s if time >= plateau_end else 0.)
            expected = options.steering_deg * math.sin(math.tau * tau / period)
        assert command.steering == pytest.approx(expected, abs=1e-12)
        assert command.gear == 0 and command.clutch == 0.
    assert len(plateau) == 60
    actual = [row["steering"] for row in record.samples]
    assert max(actual) > 7.6
    assert actual[plateau[-1]] == pytest.approx(-8., abs=.01)
    assert max(abs(b-a) * 120. for a, b in pairwise(actual)) < 40.
    assert record.metadata["summary"]["steering_robot"] == {
        "steering_rate": 160., "steering_response": 25., "steering_return": 25.,
    }


@pytest.mark.parametrize("vehicle_id", ["reference-rwd", "gr86-2022-premium-6mt"])
@pytest.mark.parametrize("backend", ["fast_cpp", "reference"])
def test_iso_low_speed_passes_and_retains_in_gear_coasting(vehicle_id, backend):
    record = _run("iso_3888_2", backend, speed_kph=60., vehicle_id=vehicle_id)
    report = record.metadata["summary"]["iso_3888_2_report"]
    assert report["passed"]
    assert report["hit_count"] == 0
    assert report["min_clearance_m"] > 0.
    assert report["entry_speed_kph"] == pytest.approx(60., abs=1.)
    assert report["exit_speed_kph"] < report["entry_speed_kph"]
    y0 = record.snapshots[0].player.position[1]
    commands = [command for snapshot, command in zip(record.snapshots, record.commands[1:])
                if snapshot.player.position[1] - y0 >= ISO_3888_2_ENTRY_LEAD_M]
    assert all(c.gear == record.metadata["driver"]["cruise_gear"] and c.clutch == 1.
               and c.throttle == c.brake == 0. for c in commands)
    assert record.metadata["reference_path"][-1][1] == y0 + 71.


def test_iso_high_speed_reports_cones_and_shares_geometry():
    options = LabOptions(maneuver="iso_3888_2", speed_kph=95., friction=.9, duration=8.)
    run = LabExperiment(options, backend="fast_cpp")
    try:
        origin = run.current.player.position
        sections, cones = iso_3888_2_corridor(run.config, origin)
        assert [segment[0] for segment in sections] == [1, 2, 3, 4, 5]
        assert {c[1] for c in cones} == {1, 3, 5}
        x1_left = sections[0][1][0][0]
        x3_right = sections[2][2][0][0]
        assert x1_left - x3_right == pytest.approx(1.)
        assert sections[4][2][1][0] == sections[0][2][0][0]
        assert iso_3888_2_centerline(40., run.config) < 0.
        while not run.done:
            run.step()
        report = evaluate_iso_3888_2_cones(run.snapshots, run.config)
        assert report["entry_speed_kph"] == pytest.approx(95., abs=2.)
        assert not report["passed"] and report["hit_count"] > 0
        assert report["min_clearance_m"] < 0.
        assert len({hit["cone_id"] for hit in report["cone_hits"]}) == report["hit_count"]
    finally:
        run.close()


@pytest.mark.parametrize("backend", ["fast_cpp", "reference"])
def test_linear_chirp_covers_sweep_in_fixed_gear(backend):
    record = _run("chirp_steer", backend)
    options = LabOptions(**record.metadata["summary"]["options"])
    frequency_delta = options.chirp_end_hz - options.sine_freq_hz
    sweep_s = options.duration - options.onset
    for tick, command in enumerate(record.commands[1:]):
        tau = tick * FIXED_DT - options.onset
        phase = math.tau * (options.sine_freq_hz * tau + frequency_delta * tau*tau / (2*sweep_s))
        assert command.steering == pytest.approx(0. if tau < 0. else options.steering_deg * math.sin(phase), abs=1e-12)
        assert command.gear == record.metadata["driver"]["cruise_gear"]
    angles = [command.steering for command in record.commands]
    changes = [i for i, (a, b) in enumerate(pairwise(angles)) if a*b < 0.]
    assert changes[1] - changes[0] > 3 * (changes[-1] - changes[-2])
    assert max(abs(state.player.speed * 3.6 - 80.) for state in record.snapshots) < 2.


@pytest.mark.parametrize("backend", ["fast_cpp", "reference"])
def test_fishhook_countersteers_on_roll_rate_and_reports_wheel_lift(backend):
    record = _run("fishhook", backend)
    report = record.metadata["summary"]["fishhook_report"]
    assert .9 <= report["countersteer_time_s"] <= 1.6
    assert report["countersteer_trigger"] == "roll_rate_zero"
    assert report["first_peak_steering_deg"] == 6.5
    assert report["countersteer_target_deg"] == -13.
    assert 0. < report["min_two_wheel_load_N"] < 4000.
    assert report["two_wheel_lift"] is False
    phases = list(dict.fromkeys(row["phase"] for row in record.samples))
    assert phases == ["approach", "ramp_1", "dwell_for_roll_zero", "counter_ramp", "counter_hold", "recovery"]
    assert sum(row["phase"] == "counter_hold" for row in record.samples) == 360
    assert abs(record.samples[-1]["steering"]) < .001


@pytest.mark.parametrize("maneuver", ENGINEERING_PRESETS)
def test_fast_maneuver_record_round_trip(maneuver, tmp_path):
    # 保存通过双移线的原生 GR86，覆盖机械子步与走廊报告复算。
    overrides = {"vehicle_id": "gr86-2022-premium-6mt", "speed_kph": 60.} if maneuver == "iso_3888_2" else {}
    original = _run(maneuver, **overrides)
    export_record(original, tmp_path / "trial")
    loaded = load_record(tmp_path / "trial")
    repeated = recalculate(loaded)
    assert repeated.samples == loaded.samples == original.samples
    assert repeated.snapshots == loaded.snapshots == original.snapshots
    assert repeated.commands == loaded.commands == original.commands
    assert repeated.metadata["driver"] == loaded.metadata["driver"]
    assert repeated.metadata["reference_path"] == tuple(map(tuple, loaded.metadata["reference_path"]))
    assert {k: v for k, v in repeated.metadata["summary"].items() if k != "compute_seconds"} == {
        k: v for k, v in loaded.metadata["summary"].items() if k != "compute_seconds"
    }


@pytest.mark.parametrize("maneuver", [name for name in ENGINEERING_PRESETS if name != "iso_3888_2"])
def test_gr86_native_protocols_finish_with_explicit_initialization(maneuver):
    record = _run(maneuver, vehicle_id="gr86-2022-premium-6mt")
    assert record.metadata["summary"]["native_initialization"]["tire_substeps"] == 1
    if maneuver in ("coastdown", "sine_with_dwell", "fishhook"):
        assert record.snapshots[0].player.gear > 0
        assert all(c.gear == 0 and c.clutch == 0. for c in record.commands)
        assert record.snapshots[-1].player.gear == 0


@pytest.mark.parametrize("maneuver", ["coastdown", "sine_with_dwell"])
def test_reference_round_trip_and_agreement(maneuver, tmp_path):
    fast, reference = (_run(maneuver, backend) for backend in ("fast_cpp", "reference"))
    assert fast.commands == reference.commands
    if maneuver == "coastdown":
        assert max(abs(a["speed"] - b["speed"]) for a, b in zip(fast.samples, reference.samples, strict=True)) < .2
    else:
        assert max(abs(a["steering"] - b["steering"]) for a, b in zip(fast.samples, reference.samples, strict=True)) < .01
        assert fast.metadata["summary"]["peak_yaw_rate_radps"] == pytest.approx(
            reference.metadata["summary"]["peak_yaw_rate_radps"], abs=.04
        )
    export_record(reference, tmp_path / "reference")
    loaded = load_record(tmp_path / "reference")
    repeated = recalculate(loaded)
    assert repeated.snapshots == loaded.snapshots
    assert repeated.samples == loaded.samples


def test_zero_speed_coastdown_reports_stopped():
    record = _run("coastdown", speed_kph=0.)
    assert record.metadata["summary"]["reason"] == "stopped"
    assert len(record.commands) == 2


@pytest.mark.parametrize("source", ["truth", "sensor_ekf", "observer"])
def test_coordinated_controller_independent_of_external_source(source, monkeypatch):
    with monkeypatch.context() as external_missing:
        external_missing.setattr("lab_experiment.Path.is_file", lambda _: False)
        assert load_coordinated_controller().strategy == "D"

    def unexpected_legacy_load():
        pytest.fail("正常试验尝试加载仓库外控制器")

    monkeypatch.setattr("lab_experiment.load_coordinated_controller", unexpected_legacy_load)
    options = LabOptions(maneuver="mu_jump_cornering_braking", speed_kph=80., friction=.85,
                         radius_m=80., onset=1., duration=1.3, controller_mode="coord_abs_dyc",
                         esc_enabled=True, feedback_source=source)
    run = LabExperiment(options, backend="fast_cpp")
    try:
        while not run.done:
            run.step()
        assert run.reason == "time_limit"
        assert run.controller.strategy == "D"
        assert run.controller.feedback_source == source
        assert run.commands[-1].wheel_brakes is not None
        assert run.controller_trace[-1] is not None
    finally:
        run.close()


@pytest.mark.parametrize(
    ("maneuver", "speed_kph", "friction", "duration", "expected_reason"),
    [
        ("braking", 100.0, 1.1, 6.0, "stopped"),
        ("iso_3888_2", 50.0, 0.9, 8.0, "corridor_finished"),
    ],
)
def test_gr86_fast_cpp_braking_and_moose_50_no_solver_abort(
    maneuver, speed_kph, friction, duration, expected_reason
):
    """回归覆盖 GR86 零速落车与 Torsen 差速器黏滑拐点，确保 fast_cpp 零 -3 中止且残差严格达标。"""
    options = LabOptions(
        vehicle_id="gr86-2022-premium-6mt",
        maneuver=maneuver,
        speed_kph=speed_kph,
        friction=friction,
        abs_enabled=True,
        esc_enabled=False,
        duration=duration,
    )
    run = LabExperiment(options, backend="fast_cpp")
    try:
        while not run.done:
            run.step()
        assert run.reason == expected_reason
        summary = run.summary()
        assert summary["distance_m"] > 30.0
    finally:
        run.close()


def test_ue5_live_telemetry_recorder_round_trip_and_vv_compare(tmp_path):
    from game_fast_backend import FastGameSimulation
    from simulation import Control
    from ue5_telemetry import UE5TelemetryRecorder
    from vehicle_designs import vehicle_design
    from vv_metrics import compare_record_waveforms

    design = vehicle_design("gr86-2022-premium-6mt")
    sim = FastGameSimulation(0, track="endless", road_shape="coast-club", traffic_count=0, config=design.config)
    try:
        rec = UE5TelemetryRecorder(
            vehicle_design_id=design.id,
            vehicle_name=design.name,
            vehicle_config=design.config,
            map_id="coast-club",
            run_mode="free_drive",
            control_source="human",
            controller_profile={"mode": "stock_esc"},
        )
        for _ in range(40):
            sim.step(Control(0.1, 0.7, 0.0, 1))
            rec.append(sim.snapshot(), sim.last_vehicle_command)
        folder = rec.export(tmp_path / "live-telemetry")
    finally:
        sim.close()

    loaded = load_record(folder)
    assert loaded.metadata["mode"] == "ue5_live_drive"
    assert len(loaded.samples) == 40
    vv = compare_record_waveforms(loaded.samples, loaded.samples)
    assert vv["available"] is True
    assert vv["mean_iso_18571"] == pytest.approx(1.0, abs=1e-6)


def test_live_telemetry_beyond_lab_duration_exports_the_complete_segment(tmp_path):
    from game_fast_backend import FastGameSimulation
    from simulation import Control
    from ue5_telemetry import UE5TelemetryRecorder
    from vehicle_designs import vehicle_design

    design = vehicle_design("gr86-2022-premium-6mt")
    recorder = UE5TelemetryRecorder(vehicle_design_id=design.id, vehicle_name=design.name, vehicle_config=design.config,
                                    map_id="coast-club", run_mode="free_drive")
    sim = FastGameSimulation(0, track="endless", road_shape="coast-club", traffic_count=0, config=design.config)
    try:
        control = Control(0., 0., 1., 1)
        for _ in range(7202):
            sim.step(control)
            recorder.append(sim.snapshot(), sim.last_vehicle_command)
        folder = recorder.export(tmp_path)
    finally:
        sim.close()

    loaded = load_record(folder)
    summary = loaded.metadata["summary"]
    assert summary["options"]["duration"] == 60.
    assert summary["simulation_seconds"] == pytest.approx(7201 / 120)
    assert loaded.samples[-1]["time"] == pytest.approx(7201 / 120)
    assert len(loaded.samples) == 7202
    assert list(tmp_path.iterdir()) == [folder]
