"""按级别串行验证；终端显示简短结论，详细输出保存在每次独立的日志中。"""

import argparse
import json
import os
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
AREAS = {
    "workflow": ["test_validation_runner"],
    "challenge": ["test_challenge_build", "test_challenge_rules", "test_challenge_scores",
                  "test_challenge_run", "test_challenge_session", "test_challenge_catalog",
                  "test_challenge_specialist", "test_challenge_trace", "test_challenge_plans", "test_trial_references",
                  "test_challenge_solver", "test_challenge_circuit", "test_challenge_balance_policy",
                  "test_tour_budget",
                  "test_challenge_ui", "test_challenge_calibration", "test_challenge_migration",
                  "test_career", "test_career_ui", "test_garage_readouts",
                  "test_sprint_ui", "test_fuel", "test_snapshot_wire",
                  "test_input_shaft", "test_lab_records", "test_sprint_run", "test_sprint_session",
                  "test_session_clock", "test_session_process"],
    "design": ["test_workshop", "test_workshop_budget", "test_workshop_ui", "test_workshop_garage_ui", "test_cornering_workshop", "test_cornering_workshop_ui", "test_vehicle_schemes", "test_vehicle_schemes_ui", "test_workshop_journey", "test_workshop_journey_ui", "test_driving_journey", "test_driving_journey_ui", "test_vehicle_workspace", "test_lab_game_comparison", "test_design_loop_ui",
               "test_vehicle_design_entry", "test_vehicle_designs", "test_gr86", "test_design_spawn", "test_workspace_transition", "test_road_comparison", "test_road_review", "test_virtual_driver_ui", "test_scheme_slalom"],
    "estimation": ["test_state_estimation", "test_sensor_run"],
    "research": ["test_driving_experiment"],
    "lab": ["test_lab_experiment", "test_lab_inputs", "test_lab_records", "test_lab_ui", "test_lab_maneuvers",
            "test_lab_metrics", "test_parameter_help", "test_tire_calibration", "test_tire_aligning",
            "test_sim_fidelity_02"],
    "core": ["test_core", "test_stage4"],
    "ai": ["test_ai_highway_env", "test_ue5_game_host", "test_game_fast_backend", "test_driving_systems", "test_ads_platform", "test_lab_strategy_pipeline"],
    "vehicle": ["test_h1_vehicle", "test_driving_response", "test_curved_driving",
                "test_road_loads", "test_rolling_resistance", "test_vehicle_parameters", "test_vehicle_designs", "test_gr86", "test_design_spawn", "test_vehicle_contacts", "test_physics_testbed", "test_h2_map",
                "test_vehicle_commands", "test_npc_physics", "test_steering_geometry", "test_tire_forces",
                "test_wheel_dynamics", "test_vehicle_tires", "test_wheel_observations", "test_wheel_pose_composition", "test_native_tire_records", "test_physics_wire", "test_physics_channel", "test_vehicle_config",
                "test_suspension_si", "test_suspension_coupling", "test_suspension_native", "test_native_suspension_prepare", "test_suspension_query_lifetime", "test_suspension_contacts", "test_suspension_envelope", "test_joint_suspension", "test_finite_suspension", "test_curved_suspension", "test_world_substeps", "test_physics_workers", "test_convex_queries",
                "test_powertrain_config", "test_transmission_ports", "test_tire_drivetrain", "test_drivetrain_prepare", "test_continuous_solver", "test_continuous_reference", "test_shaft_transmission", "test_tire_shaft", "test_input_shaft", "test_driveline_inertia", "test_driveline_native", "test_differential", "test_drive_layout", "test_finite_powertrain", "test_driving_modes", "test_reference_ab",
                "test_vehicle_brakes", "test_native_vehicle_controls", "test_abs_integration", "test_physics_config_io",
                "test_vehicle_traction", "test_tcs_integration", "test_tcs_probe",
                "test_vehicle_stability", "test_esc_probe", "test_esc_integration", "test_esc_settings",
                "test_tire_loads", "test_tire_load_config", "test_tire_load_probe",
                "test_tire_compliance", "test_tire_coupling", "test_tire_compliance_config",
                "test_tire_compliance_integration", "test_tire_compliance_probe", "test_rotor_transport",
                "test_tire_compliance_substeps", "test_tire_warm_start", "test_tire_jacobian", "test_vehicle_collision", "test_vehicle_action",
                "test_guardrail_suspension", "test_cylinder_suspension", "test_triangle_support", "test_suspension_candidates", "test_static_support_cache", "test_static_support_read"],
    "traffic": ["test_h4a_traffic", "test_traffic_behavior", "test_traffic_impacts",
                "test_traffic_recovery"],
    "road": ["test_road_refinement", "test_endless", "test_highway_segments", "test_highway_curve", "test_career_courses",
             "test_highway_surface", "test_curve_mesh", "test_curved_boundaries"],
    "gameplay": ["test_career_tuning", "test_garage_setup", "test_garage_setup_ui", "test_highway_entry", "test_collision_refinement", "test_garage_readouts", "test_career_garage", "test_career", "test_career_ui", "test_career_process", "test_road_retest", "test_road_retest_ui", "test_road_ab_diagram", "test_road_ab_diagram_ui", "test_brake_road_ab", "test_brake_road_ab_ui", "test_short_braking", "test_short_braking_ui", "test_player_road_ab", "test_player_road_ab_ui", "test_result_tuning", "test_lab_driving_car", "test_tire_tuning", "test_tire_tuning_ui", "test_fast_slalom", "test_fast_slalom_ui", "test_driving_tour", "test_driving_tour_ui", "test_overtake_observations", "test_hill_traffic", "test_hill_traffic_ui", "test_overtake_run", "test_overtake_session", "test_overtake_ui", "test_valley_pace", "test_sprint_run", "test_sprint_session", "test_sprint_ui", "test_coastal_medals", "test_coastal_medals_ui", "test_coastal_rounding", "test_race", "test_race_splits", "test_race_feedback_ui", "test_lap_ghost", "test_ghost_session", "test_ghost_visual", "test_highway_run", "test_braking_lesson", "test_braking_lesson_ui", "test_driving_journey", "test_driving_journey_ui", "test_slalom_lesson", "test_slalom_session", "test_slalom_ui", "test_slalom_feedback", "test_slalom_feedback_ui", "test_slalom_process", "test_stage4", "test_h3_review", "test_mode_lifecycle", "test_session_clock", "test_session_process", "test_snapshot_wire", "test_keyboard_steering",
                 "test_brake_lifecycle", "test_traction_lifecycle", "test_drive_layout_lifecycle", "test_differential_lifecycle", "test_tire_compliance_lifecycle", "test_rotor_lifecycle"],
    "appearance": ["test_rendering", "test_driving_geometry", "test_appearance", "test_chase_camera", "test_camera_reply_handoff", "test_countdown", "test_driving_mode_ui", "test_vehicle_visual_parameters", "test_vehicle_visual_asset", "test_garage_environment", "test_garage_framing", "test_garage_reflection", "test_ui", "test_ui_assets", "test_ui_clarity", "test_ui_theme", "test_results_keyboard"],
    "environment": ["test_surface_batches", "test_kcd_tree_batches", "test_local_kcd_drive", "test_sign_clearance", "test_environment", "test_expressway", "test_expressway_route", "test_expressway_city", "test_career_coast", "test_career_lighting", "test_hd2_local_rocks", "test_rock_runtime"],
    "audio": ["test_audio_settings", "test_soundscape", "test_impact_audio",
              "test_impact_assets", "test_impact_events", "test_impact_delivery",
              "test_impact_integration", "test_audio_upgrade"],
}


@dataclass
class Check:
    name: str
    args: list[str]
    reports: tuple[Path, ...] = ()


def make_plan(tier, areas, tests, output):
    targets = list(dict.fromkeys(
        [f"tests/{name}.py" for area in areas for name in AREAS[area]] + tests
    ))
    if tier in ("T0", "T1") and not targets:
        raise ValueError("T0/T1 require --area or --tests; no implicit full suite")
    if tier in ("T2", "T3") and (areas or tests):
        raise ValueError("T2/T3 always use the full suite; omit --area and --tests")
    # 阶段长测遇到首个失败即收集报告，修复后再继续，避免无效长跑。
    stop_on_failure = ["-x"] if tier in ("T2", "T3") else []
    checks = [Check("ruff", ["-m", "ruff", "check", "src", "tests", "tools"]),
              Check("pytest", ["-m", "pytest", "-q", *stop_on_failure,
                               *(targets or ["tests"])])]
    if tier == "T0" or (tier == "T1" and areas == ["workflow"] and not tests):
        return checks
    for seed in (0, 17, 23):
        checks.append(Check(f"headless-{seed}", [
            "src/main.py", "--headless", "--track", "test", "--steps", "1200",
            "--seed", str(seed),
        ]))
    if tier == "T1":
        if set(areas) & {"traffic", "road"}:
            for seed in (0, 23):
                path = output / f"hills-{seed}.json"
                checks.append(Check(f"hills-{seed}", [
                    "tools/curve_drive_check.py", "--shape", "hills", "--seconds", "30",
                    "--seed", str(seed), "--output", str(path),
                ], (path,)))
        return checks

    handling = output / "handling"
    checks.append(Check("handling", ["tools/h1_benchmark.py", "--output", str(handling)],
                        (handling / "handling.json",)))
    for name, script in (("surface", "curve_surface_check"),
                         ("interactions", "traffic_interaction_check")):
        path = output / f"{name}.json"
        checks.append(Check(name, [f"tools/{script}.py", "--output", str(path)], (path,)))
    for track in ("coastal", "highway"):
        path = output / f"finite-{track}.json"
        checks.append(Check(f"finite-{track}", [
            "tools/h4a_traffic_check.py", "--track", track, "--seconds", "30",
            "--seed", "23", "--output", str(path),
        ], (path,)))
    for seed in (0, 17, 23):
        folder = output / f"straight-{seed}"
        checks.append(Check(f"straight-{seed}", [
            "tools/endless_check.py", "--seconds", "120", "--seed", str(seed),
            "--output", str(folder),
        ], (folder / f"seed-{seed}.json",)))
        path = output / f"hills-{seed}.json"
        checks.append(Check(f"hills-{seed}", [
            "tools/curve_drive_check.py", "--shape", "hills", "--seconds", "120",
            "--seed", str(seed), "--output", str(path),
        ], (path,)))
    if tier == "T3":
        for seed in range(10):
            path = output / f"long-hills-{seed}.json"
            checks.append(Check(f"long-hills-{seed}", [
                "tools/curve_drive_check.py", "--shape", "hills", "--seconds", "600",
                "--seed", str(seed), "--output", str(path),
            ], (path,)))
        path = output / "hills-100km.json"
        checks.append(Check("hills-100km", [
            "tools/curve_drive_check.py", "--shape", "hills", "--distance", "100000",
            "--traffic-count", "0", "--seed", "17", "--output", str(path),
        ], (path,)))
    return checks


def run_check(check, logfile, timeout, env):
    started = time.monotonic()
    result = {"status": "failed", "returncode": None, "error": None}
    try:
        with logfile.open("w", encoding="utf-8") as stream:
            process = subprocess.run(
                [sys.executable, *check.args], cwd=ROOT, env=env,
                stdout=stream, stderr=subprocess.STDOUT, timeout=timeout, check=False,
            )
        result["returncode"] = process.returncode
        if process.returncode != 0:
            result["error"] = f"process exited {process.returncode}"
        else:
            for path in check.reports:
                report = json.loads(path.read_text(encoding="utf-8"))
                if not isinstance(report, dict) or report.get("passed") is not True:
                    raise ValueError(f"report does not say passed=true: {path}")
            result["status"] = "passed"
    except subprocess.TimeoutExpired:
        result.update(status="timeout", error=f"exceeded {timeout} wall seconds")
    except KeyboardInterrupt:
        result.update(status="interrupted", error="interrupted by user")
    except (OSError, ValueError) as error:
        result["error"] = str(error)
    result["seconds"] = round(time.monotonic() - started, 3)
    return result


def git_value(*args):
    result = subprocess.run(["git", *args], cwd=ROOT, capture_output=True,
                            text=True, encoding="utf-8", errors="replace", check=True)
    return result.stdout.strip()


def execute_plan(checks, output, tier, timeout, metadata):
    # 每次使用新目录，避免上次的成功文件掩盖本次失败。
    output.mkdir(parents=True, exist_ok=False)
    env = {**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8",
           "LOCALAPPDATA": str(output / "user-data")}
    summary = {
        **metadata, "tier": tier, "status": "running", "passed": False,
        "stage_gate": "not_assessed", "human_gate": "pending",
        "checks": [{"name": check.name, "command": [sys.executable, *check.args],
                    "reports": [str(path) for path in check.reports],
                    "log": str(output / f"{check.name}.log"), "status": "not_run"}
                   for check in checks],
    }
    summary_path = output / "summary.json"

    def save():
        summary_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n",
                                encoding="utf-8")

    save()
    for check, row in zip(checks, summary["checks"], strict=True):
        row["status"] = "running"
        save()
        print(f"RUN {check.name}", flush=True)
        row.update(run_check(check, Path(row["log"]), timeout, env))
        save()
        print(f"{row['status'].upper()} {check.name} ({row['seconds']:.1f}s)", flush=True)
        if row["status"] != "passed":
            summary["status"] = row["status"]
            print(f"  {row['error']}\n  Log: {row['log']}", flush=True)
            break
    else:
        summary.update(status="passed", passed=True)
    save()
    print(f"Summary: {summary_path}", flush=True)
    if tier == "T3":
        print("Automatic checks only. Visible-window, performance and human gates remain pending.")
    return 0 if summary["passed"] else 130 if summary["status"] == "interrupted" else 1


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tier", choices=("T0", "T1", "T2", "T3"))
    parser.add_argument("--area", choices=tuple(AREAS), action="append", default=[])
    parser.add_argument("--tests", nargs="+", default=[], help="pytest paths or node IDs")
    parser.add_argument("--dry-run", action="store_true", help="list commands without running")
    parser.add_argument("--output", type=Path, help="new directory; relative to repository root")
    parser.add_argument("--timeout", type=float, default=1800, help="wall seconds per check")
    args = parser.parse_args(argv)
    if not 0 < args.timeout < float("inf"):
        parser.error("--timeout must be positive and finite")
    output = args.output or Path("logs/validation") / (
        datetime.now(UTC).strftime("%Y%m%d-%H%M%S-%fZ") + f"-{args.tier}"
    )
    output = (ROOT / output).resolve()
    try:
        checks = make_plan(args.tier, args.area, args.tests, output)
    except ValueError as error:
        parser.error(str(error))
    if args.dry_run:
        for check in checks:
            print(subprocess.list2cmdline([sys.executable, *check.args]))
        print("Stage/human gates are separate; see docs/tasks/README.md.")
        return 0
    if output.exists():
        parser.error(f"refusing to overwrite existing run: {output}")
    metadata = {"started_utc": datetime.now(UTC).isoformat(),
                "git_head": git_value("rev-parse", "HEAD"),
                "git_status": git_value("status", "--short"),
                "python": sys.version, "areas": args.area, "tests": args.tests}
    return execute_plan(checks, output, args.tier, args.timeout, metadata)


if __name__ == "__main__":
    raise SystemExit(main())
