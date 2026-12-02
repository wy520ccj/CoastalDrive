"""Full testbed integration tests for the pure C++20 fast_cpp backend."""

from __future__ import annotations

from dataclasses import replace
import math
from time import perf_counter

import pytest

from lab_experiment import LabExperiment, LabOptions, run_lab_batch, run_m2_batch
from lab_fast_backend import fast_backend_available
from lab_records import LabRecord, export_record, load_record
from vehicle_designs import REFERENCE_DESIGN, vehicle_design
from vehicle_state import FIXED_DT, VehicleCommand


pytestmark = pytest.mark.skipif(
    not fast_backend_available(),
    reason="fast_engine.dll not built",
)


def _run_all(exp: LabExperiment):
    while not exp.done:
        exp.step()
    return exp.summary()


def test_backend_selection_modes_and_reference_preservation():
    unsprung_cfg = replace(REFERENCE_DESIGN, unsprung_enabled=True)

    run_auto = LabExperiment(LabOptions(duration=0.1), config=unsprung_cfg)
    try:
        assert run_auto.backend == "fast_cpp"
        assert run_auto.summary()["backend"] == "fast_cpp"
    finally:
        run_auto.close()

    run_ref = LabExperiment(LabOptions(duration=0.1), config=unsprung_cfg, backend="reference")
    try:
        assert run_ref.backend == "reference"
        assert run_ref.summary()["backend"] == "reference"
    finally:
        run_ref.close()

    # Explicit fast_cpp upgrades default design cleanly to 34-state unsprung C++ engine.
    run_explicit = LabExperiment(LabOptions(duration=0.1), backend="fast_cpp")
    try:
        assert run_explicit.backend == "fast_cpp"
        assert run_explicit.config.unsprung_enabled is True
        _run_all(run_explicit)
        assert run_explicit.reason == "time_limit"
    finally:
        run_explicit.close()


@pytest.mark.parametrize(
    "opts,max_dist_diff,max_speed_diff,max_yaw_diff",
    [
        (LabOptions(maneuver="braking", speed_kph=100.0, friction=1.1, abs_enabled=True, tire_model="pacejka52", duration=5.0), 0.002, 0.01, 0.001),
        (LabOptions(maneuver="step_steer_braking", speed_kph=80.0, steering_deg=3.0, brake_demand=1.0, tire_model="pacejka52", duration=4.0), 0.002, 0.01, 0.002),
        (LabOptions(maneuver="split_braking", speed_kph=100.0, friction=1.1, right_friction=0.3, abs_enabled=True, tire_model="pacejka52", duration=5.0), 0.005, 0.02, 0.003),
        (LabOptions(maneuver="ride_bump", speed_kph=45.0, bump_distance_m=2.0, tire_model="pacejka52", duration=2.0), 0.002, 0.01, 0.001),
        (LabOptions(maneuver="iso_rough_road", road_class="C", seed=3, speed_kph=45.0, tire_model="pacejka52", duration=2.5), 0.005, 0.02, 0.002),
        (LabOptions(maneuver="mu_jump_cornering_braking", speed_kph=60.0, radius_m=60.0, friction=0.9, right_friction=0.35, onset=0.5, duration=4.0, tire_model="pacejka52"), 0.01, 0.05, 0.005),
    ],
)
def test_fast_cpp_matches_reference_lab_experiment(opts, max_dist_diff, max_speed_diff, max_yaw_diff):
    cfg = replace(REFERENCE_DESIGN, unsprung_enabled=True)

    t0 = perf_counter()
    ref = LabExperiment(opts, config=cfg, backend="reference")
    try:
        ref_summary = _run_all(ref)
        ref_samples = ref.samples
    finally:
        ref.close()
    ref_wall = perf_counter() - t0

    t1 = perf_counter()
    fast = LabExperiment(opts, config=cfg, backend="fast_cpp", iso_road_entry="reference")
    try:
        fast_summary = _run_all(fast)
        fast_samples = fast.samples
    finally:
        fast.close()
    fast_wall = perf_counter() - t1

    assert fast_summary["reason"] == ref_summary["reason"]
    assert fast_summary["ticks"] == ref_summary["ticks"]
    assert len(fast_samples) == len(ref_samples)
    assert abs(fast_summary["distance_m"] - ref_summary["distance_m"]) <= max_dist_diff
    if ref_summary["stopping_distance_m"] is not None:
        assert abs(fast_summary["stopping_distance_m"] - ref_summary["stopping_distance_m"]) <= max_dist_diff

    max_spd = max(abs(a["speed"] - b["speed"]) for a, b in zip(fast_samples, ref_samples))
    max_yaw = max(abs(a["yaw"] - b["yaw"]) for a, b in zip(fast_samples, ref_samples))
    max_z = max(abs(a["sprung_z"] - b["sprung_z"]) for a, b in zip(fast_samples, ref_samples))
    assert max_spd <= max_speed_diff
    assert max_yaw <= max_yaw_diff
    assert max_z <= 5e-5
    # Pure C++ backend should be dramatically faster than Python+Bullet reference.
    assert fast_wall < ref_wall * 0.35


@pytest.mark.parametrize("feedback_source", ["truth", "observer"])
def test_steady_cornering_braking_with_course_controller_on_fast_cpp(feedback_source):
    opts = LabOptions(
        maneuver="steady_cornering_braking",
        speed_kph=60.0,
        radius_m=80.0,
        friction=0.85,
        duration=4.0,
        tire_model="pacejka52",
        controller_mode="course_D",
        controller_version="v4.0",
        feedback_source=feedback_source,
    )
    run = LabExperiment(opts, backend="fast_cpp")
    try:
        summary = _run_all(run)
        assert run.backend == "fast_cpp"
        assert summary["reason"] in ("stopped", "time_limit")
        assert summary["brake_onset_tick"] is not None
        assert summary["brake_onset_state_sha256"] is not None
        assert summary["steady_report"]["passed"] is True
        assert any(t is not None for t in run.controller_trace)
    finally:
        run.close()


def test_fast_cpp_manual_record_export_and_failure_isolation(tmp_path, monkeypatch):
    run = LabExperiment(
        LabOptions(maneuver="manual", speed_kph=40.0, duration=0.1, abs_enabled=False),
        backend="fast_cpp",
    )
    try:
        run.manual_command = VehicleCommand(brake=0.75, gear=0, clutch=0.0, steering=1.5)
        run.paused = False
        while not run.done:
            run.advance(0.05)
        assert run.reason == "time_limit"
        assert len(run.samples) == 13
        assert all(row["brake_request"] == 0.75 for row in run.samples[1:])
        record = LabRecord.from_run(run)
        out_dir = tmp_path / "fast_rec"
        export_record(record, out_dir)
        loaded = load_record(out_dir)
        assert len(loaded.samples) == len(run.samples)
        assert loaded.metadata["summary"]["backend"] == "fast_cpp"
    finally:
        run.close()

    run2 = LabExperiment(LabOptions(duration=0.1), backend="fast_cpp")
    try:
        def fail(command):
            raise ArithmeticError("求解残差未收敛")

        monkeypatch.setattr(run2.experiment.simulation, "step", fail)
        with pytest.raises(ArithmeticError, match="残差"):
            run2.step()
        assert run2.reason == "failed" and run2.paused and len(run2.samples) == 1
    finally:
        run2.close()


def test_parallel_batch_34state_and_m2():
    batch_opts = [
        LabOptions(maneuver="braking", speed_kph=v, friction=mu, duration=4.0, tire_model="pacejka52")
        for v in (60.0, 80.0, 100.0, 120.0)
        for mu in (0.4, 0.7, 0.9, 1.1)
    ]
    t0 = perf_counter()
    results = run_lab_batch(batch_opts, threads=16)
    elapsed = perf_counter() - t0
    assert len(results) == 16
    assert all(summary["solver_failures"] == 0 for _, summary in results)
    assert all(summary["reason"] in ("stopped", "time_limit") for _, summary in results)
    # 16 full 34-state braking runs should finish in well under 1 second across threads.
    assert elapsed < 1.5

    # Also verify 7-DOF Course M2 parallel batch API.
    import numpy as np
    from lab_fast_backend import _load_fast_solver

    fs = _load_fast_solver()
    cfg = vehicle_design("reference-rwd").config
    m2_params = fs.extract_m2_params(cfg)
    ticks = 240
    steer = np.zeros(ticks, dtype=np.float64)
    mu_arr = np.full((ticks, 4), 0.85, dtype=np.float64)
    brk_arr = np.full((ticks, 4), 0.8, dtype=np.float64)
    cases = [
        {"vehicle": m2_params, "speed_mps": 20.0 + 0.1 * i, "radius_m": 80.0, "balance_mu": 0.85,
         "steering": steer, "friction": mu_arr, "brakes": brk_arr}
        for i in range(128)
    ]
    t1 = perf_counter()
    m2_out = run_m2_batch(cases, threads=16)
    m2_elapsed = perf_counter() - t1
    assert len(m2_out) == 128
    assert m2_elapsed < 1.0
