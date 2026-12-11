"""驾驶策略完整性、控制权与三旗舰世界闭环。"""

import json
from dataclasses import replace
from hashlib import sha256

import numpy as np
import pytest

from ads.stack import NumpyMLPModel
from driving_systems.arbiter import (
    CAREER_LOCKOUT,
    TakeoverStateMachine,
    validate_profile_compatibility,
)
from driving_systems.catalog import StrategyCatalog, load_model
from driving_systems.profile import PRESETS, ChassisConfig, VehicleDrivingSystemProfile
from driving_systems.runtime import DrivingSystemRuntime
from game_fast_backend import FastGameSimulation
from ue5 import ue5_game_host as bridge
from vehicle_designs import vehicle_design
from vehicle_state import FIXED_DT, Control
from vehicle_workspace import WorkspaceVehicle

PPO = "ppo_highway_44d_v1"
RULE = "rule_highway_v1"
CLASSIC = "classic_frenet_mpc_v1"
CAR_ID = "gr86-2022-premium-6mt"
FLAGSHIPS = ("coastal-corridor", "mountain-touge", "metro-interchange")


def write_package(root, manifest, payload=None):
    folder = root / manifest["id"]
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "strategy.json").write_text(json.dumps(manifest), encoding="utf-8")
    if payload is not None:
        (folder / manifest["weights_file"]).write_bytes(payload)
    return folder


@pytest.fixture
def catalog(tmp_path):
    return StrategyCatalog(published_dir=tmp_path / "published")


def test_catalog_reads_and_checks_real_builtin_weights(catalog):
    assert set(catalog.strategies) == {PPO, RULE, CLASSIC}
    assert all(entry.compatible for entry in catalog.strategies.values())
    policy = catalog.strategies[PPO]
    weight = policy.folder / "weights.npz"
    assert sha256(weight.read_bytes()).hexdigest() == policy.manifest["weights_sha256"]
    with np.load(weight, allow_pickle=False) as data:
        assert data["W0"].shape == (44, 64)
        assert data["W1"].shape == (64, 64)
    assert {item["id"] for item in catalog.to_dict()["trackers"]} == {"none", "mpc", "pure_pursuit", "stanley"}


@pytest.mark.parametrize("case,reason", [
    ("missing_manifest", "strategy.json"),
    ("missing_weights", "缺少策略权重"),
    ("bad_digest", "SHA-256"),
    ("bad_dimension", "obs_dim"),
    ("bad_archive", "权重"),
])
def test_invalid_user_override_is_explicit(catalog, case, reason):
    builtin = catalog.strategies[PPO]
    manifest = dict(builtin.manifest)
    if case == "missing_manifest":
        (catalog.published_dir / PPO).mkdir(parents=True)
    else:
        payload = b"bad"
        if case == "bad_dimension":
            manifest["obs_dim"] = 48
        if case == "bad_archive":
            manifest["weights_sha256"] = sha256(payload).hexdigest()
        write_package(catalog.published_dir, manifest, None if case == "missing_weights" else payload)
    catalog.refresh()
    entry = catalog.strategies[PPO]
    assert entry.source == "published" and not entry.compatible
    assert reason in entry.incompatible_reason
    result = validate_profile_compatibility(PRESETS["ai_cruise"], catalog)
    assert not result.ok and reason in result.errors[0]


@pytest.fixture
def residual_catalog(catalog):
    source = catalog.strategies[PPO]
    manifest = dict(
        source.manifest, id="residual", action_contract="residual-frenet-2d-v1",
        requires_planner="frenet_lattice", compatible_trackers=["mpc", "pure_pursuit", "stanley"],
        supported_vehicles=[CAR_ID], supported_maps=["coastal-corridor"],
    )
    write_package(catalog.published_dir, manifest, (source.folder / "weights.npz").read_bytes())
    catalog.refresh()
    return catalog


@pytest.mark.parametrize("policy,planner,tracker,assist,expected", [
    ("none", "none", "none", "none", True),
    ("none", "none", "none", "acc", True),
    ("none", "none", "none", "lka", True),
    (PPO, "none", "none", "lka", True),
    (PPO, "frenet_lattice", "mpc", "none", False),
    (PPO, "none", "mpc", "none", False),
    (RULE, "frenet_lattice", "pure_pursuit", "none", False),
    ("residual", "none", "none", "none", False),
    ("residual", "frenet_lattice", "mpc", "none", True),
    ("residual", "frenet_lattice", "pure_pursuit", "none", True),
    ("residual", "frenet_lattice", "stanley", "none", True),
    (CLASSIC, "frenet_lattice", "mpc", "none", True),
    (CLASSIC, "frenet_lattice", "pure_pursuit", "acc", True),
    (CLASSIC, "frenet_lattice", "stanley", "lka", True),
    (CLASSIC, "frenet_lattice", "none", "none", False),
    (CLASSIC, "frenet_lattice", "unknown", "none", False),
])
def test_compatibility_matrix(residual_catalog, policy, planner, tracker, assist, expected):
    chassis = ChassisConfig(mode="coord_abs_dyc", feedback="observer", tcs_enabled=False)
    profile = VehicleDrivingSystemProfile(
        driver_policy_id=policy, planner_id=planner, tracker_id=tracker, assist_mode=assist, chassis=chassis,
    )
    result = validate_profile_compatibility(profile, residual_catalog)
    assert result.ok is expected
    assert bool(result.errors) is not expected
    assert result.effective_chassis_flags == {"abs_enabled": False, "tcs_enabled": False, "esc_enabled": False}
    assert "协调 ABS-DYC 已接管原厂 ABS 与 ESC" in result.warnings


def test_strategy_vehicle_and_map_restrictions(residual_catalog):
    profile = VehicleDrivingSystemProfile(driver_policy_id="residual", planner_id="frenet_lattice", tracker_id="mpc")
    ok = validate_profile_compatibility(profile, residual_catalog, vehicle_id=CAR_ID, map_id=FLAGSHIPS[0])
    bad = validate_profile_compatibility(profile, residual_catalog, vehicle_id="other", map_id=FLAGSHIPS[1])
    assert ok.ok and not bad.ok
    assert len(bad.errors) == 2


def test_takeover_ramps_caps_steering_and_returns_cleanly():
    machine = TakeoverStateMachine()
    human = Control(steering=-0.4, throttle=0.2)
    assert machine.step(human, Control(), FIXED_DT) == human
    human = Control(throttle=0.2)
    ai = Control(steering=0.8, throttle=0.7)
    assert machine.request_engage()
    assert machine.state == "BLENDING_TO_AI"
    prev = -0.4
    for _ in range(30):
        cmd = machine.step(human, ai, FIXED_DT)
        assert abs(cmd.steering - prev) <= 3 * FIXED_DT + 1e-10
        prev = cmd.steering
    assert machine.state == "AI_ACTIVE" and machine.blend_alpha == 1
    machine.request_disengage()
    assert machine.state == "BLENDING_TO_MANUAL"
    for _ in range(45):
        cmd = machine.step(human, ai, FIXED_DT)
        assert abs(cmd.steering - prev) <= 3 * FIXED_DT + 1e-10
        prev = cmd.steering
    assert machine.state == "MANUAL" and cmd == human


@pytest.mark.parametrize("human,keys", [(Control(steering=0.26), False), (Control(brake=0.21), False), (Control(), True)])
def test_takeover_immediate_human_override(human, keys):
    machine = TakeoverStateMachine()
    machine.request_engage()
    machine.step(Control(), Control(throttle=1), FIXED_DT)
    assert machine.step(human, Control(throttle=1), FIXED_DT, keyboard_override=keys) == human
    assert machine.state == "MANUAL" and machine.blend_alpha == 0


def test_career_lockout():
    machine = TakeoverStateMachine(ai_allowed=False)
    assert not machine.request_engage() and machine.notice == CAREER_LOCKOUT
    assert not machine.request_shadow() and machine.state == "MANUAL"


@pytest.fixture
def live_sim():
    sim = FastGameSimulation(53, track="endless", road_shape="hills", traffic_count=0)
    try:
        yield sim
    finally:
        sim.close()


@pytest.mark.parametrize("fault", [np.nan, np.inf, RuntimeError("策略出错")])
def test_runtime_failsafe_on_nonfinite_or_exception(catalog, live_sim, monkeypatch, fault):
    runtime = DrivingSystemRuntime(PRESETS["ai_cruise"], catalog)
    runtime.bind(live_sim, vehicle_id=CAR_ID, map_id=FLAGSHIPS[0], ai_allowed=True)

    def fail(*args, **kwargs):
        if isinstance(fault, Exception):
            raise fault
        return np.array([0.0, fault]), ""

    monkeypatch.setattr(runtime.policy, "predict", fail)
    assert runtime.toggle_ai()
    result = runtime.step(Control(), FIXED_DT)
    assert runtime.takeover.state == "FAILSAFE"
    assert result.throttle == 0 and 0 < result.brake <= 0.2
    assert "驾驶策略运行失败" in runtime.status()["notice"]
    assert runtime.step(Control(), FIXED_DT) == Control()
    assert runtime.takeover.state == "MANUAL"


def test_runtime_shadow_and_20_hz_hold(catalog, live_sim, monkeypatch):
    runtime = DrivingSystemRuntime(PRESETS["ai_cruise"], catalog)
    runtime.bind(live_sim, vehicle_id=CAR_ID, map_id=FLAGSHIPS[0], ai_allowed=True)
    calls = 0

    def predict(obs, dt):
        nonlocal calls
        assert obs.shape == (44,) and dt == 0.05
        calls += 1
        return np.array([-0.5, 0.8]), "影子测试"

    monkeypatch.setattr(runtime.policy, "predict", predict)
    assert runtime.toggle_shadow()
    human = Control(steering=0.75, throttle=0.1)
    for _ in range(12):
        assert runtime.step(human, FIXED_DT) is human
    assert calls == 2
    assert runtime.status()["shadow_steer"] == -0.5
    assert runtime.build_xray_packet("海滨").startswith("AIXRAY 2 ")
    assert runtime.build_traj_points()[1]


@pytest.mark.parametrize("assist", ["acc", "lka"])
def test_partial_assists_yield_to_ai_and_resume_in_manual(catalog, live_sim, assist):
    runtime = DrivingSystemRuntime(replace(PRESETS["ai_cruise"], assist_mode=assist), catalog)
    runtime.bind(live_sim, vehicle_id=CAR_ID, map_id=FLAGSHIPS[0], ai_allowed=True)
    live_sim._raw.speed = 12.0
    live_sim._raw.heading = 8.0
    live_sim._raw.on_asphalt = 1
    human = Control(steering=0.12) if assist == "acc" else Control(throttle=0.4, brake=0.12)
    assisted = runtime.step(human, FIXED_DT)
    assert runtime.assist_active
    if assist == "acc":
        assert assisted.steering == human.steering and assisted.throttle > 0
    else:
        assert assisted.steering != human.steering
        assert (assisted.throttle, assisted.brake) == (human.throttle, human.brake)

    assert runtime.toggle_ai()
    for _ in range(31):
        runtime.step(human, FIXED_DT)
        assert not runtime.assist_active
    assert runtime.takeover.state == "AI_ACTIVE"
    assert runtime.step(Control(brake=0.30), FIXED_DT) == Control(brake=0.30)
    runtime.step(human, FIXED_DT)
    assert runtime.assist_active


def test_published_ads_v1_residual_uses_embedded_normalization(catalog, live_sim):
    source = catalog.strategies[PPO]
    model = NumpyMLPModel.random_init(72, hidden=8, seed=17)
    model.obs_mean = np.full(72, 0.5, dtype=np.float32)
    model.obs_std = np.full(72, 2.0, dtype=np.float32)
    staging = catalog.published_dir.parent / "ads-v1.npz"
    model.save_npz(staging)
    payload = staging.read_bytes()
    manifest = dict(
        source.manifest, id="ads_residual_v1", runtime_format="numpy_mlp_v1", observation_contract="obs-72d-v1",
        action_contract="residual-frenet-2d-v1", obs_dim=72, hidden_sizes=[8, 8], weights_sha256=sha256(payload).hexdigest(),
        requires_planner="frenet_lattice", compatible_trackers=["stanley"],
    )
    write_package(catalog.published_dir, manifest, payload)
    catalog.refresh()
    entry = catalog.strategies["ads_residual_v1"]
    assert entry.compatible, entry.incompatible_reason
    loaded = load_model(entry)
    observation = np.ones(72, dtype=np.float32)
    normalized = (observation - model.obs_mean) / model.obs_std
    model.obs_mean = model.obs_std = None
    assert np.allclose(loaded.predict(observation)[0], model.predict(normalized)[0])
    profile = VehicleDrivingSystemProfile(
        driver_policy_id=entry.id, planner_id="frenet_lattice", tracker_id="stanley",
    )
    runtime = DrivingSystemRuntime(profile, catalog)
    runtime.bind(live_sim, vehicle_id=CAR_ID, map_id=FLAGSHIPS[0], ai_allowed=True)
    assert runtime.toggle_ai()
    runtime.step(Control(), FIXED_DT)
    assert runtime.trajectory is not None


@pytest.mark.parametrize("map_id", FLAGSHIPS)
@pytest.mark.parametrize("strategy,tracker", [
    (PPO, "none"), (RULE, "none"), (CLASSIC, "mpc"), (CLASSIC, "pure_pursuit"), (CLASSIC, "stanley"),
])
def test_closed_loop_flagship_worlds(catalog, map_id, strategy, tracker):
    map_spec = bridge.MAP_BY_ID[map_id]
    config = vehicle_design(CAR_ID).config
    sim = FastGameSimulation(
        map_spec.seed, track=map_spec.track, road_shape=map_spec.road_shape, config=config, traffic_count=0,
    )
    try:
        profile = VehicleDrivingSystemProfile(
            driver_policy_id=strategy, planner_id="none" if tracker == "none" else "frenet_lattice", tracker_id=tracker,
        )
        runtime = DrivingSystemRuntime(profile, catalog)
        runtime.bind(sim, vehicle_id=CAR_ID, map_id=map_id, ai_allowed=True)
        assert runtime.toggle_ai(), runtime.status()
        start = sim._raw.road_s
        for _ in range(720):
            sim.step(runtime.step(Control(), FIXED_DT))
        assert runtime.takeover.state == "AI_ACTIVE", runtime.status()
        assert sim.road.delta(sim._raw.road_s, start) > 15
        assert sim.collision_count == 0
        assert sim.solver_diagnostics.emergency_damped_count == 0
    finally:
        sim.close()


def test_vehicle_profile_persists_across_car_map_and_host_restart(monkeypatch, tmp_path):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    first = VehicleDrivingSystemProfile(
        preset_name="lab_custom", handling_mode="simulation", driver_policy_id=RULE, assist_mode="lka",
        chassis=ChassisConfig(mode="coord_abs_dyc", feedback="sensor_ekf", tcs_enabled=False),
    )
    second_id = next(car.design_id for car in bridge.GARAGE_CARS if car.design_id != CAR_ID)
    host = bridge.UE5GameHost(65500, disable_audio=True, physics_backend="fast_cpp")
    workspace_path = host.workspace_path
    try:
        host._apply_command(1, {"op": "set_driving_system", "driving_system": first.to_dict()})
        assert host.vehicle.driving_profile == first
        host._apply_command(2, {"op": "select_car", "design_id": second_id})
        assert host.vehicle.driving_profile == VehicleDrivingSystemProfile.from_legacy(host.vehicle.config, None)
        host._apply_command(3, {"op": "set_abs", "enabled": False})
        host._apply_command(4, {"op": "select_car", "design_id": CAR_ID})
        host._apply_command(5, {"op": "select_map", "map_id": "metro-interchange"})
        assert host.vehicle.driving_profile == first
        assert host.session.simulation._chassis_controller.feedback_source == "sensor_ekf"
        host._apply_command(6, {"op": "start_free_drive"})
        assert host.session.driving_mode is bridge.DrivingMode.SIMULATION
        assert not host.session.tcs_enabled
    finally:
        host.close()
    assert WorkspaceVehicle.load(workspace_path).driving_profile == first
    saved = WorkspaceVehicle.load(tmp_path / "CoastalDrive/career-garage" / f"{second_id}.json")
    assert not saved.driving_profile.chassis.abs_enabled

    reopened = bridge.UE5GameHost(65500, disable_audio=True, physics_backend="fast_cpp")
    try:
        assert reopened.vehicle.driving_profile == first
        assert reopened.session.simulation.controller_profile == first.chassis.controller_profile()
    finally:
        reopened.close()


def test_workspace_legacy_controller_and_electronics_are_migrated(tmp_path):
    design = vehicle_design(CAR_ID)
    profile = ChassisConfig(mode="coord_abs_dyc", feedback="observer", tcs_enabled=False)
    vehicle = WorkspaceVehicle(CAR_ID, design.config).with_driving_system(VehicleDrivingSystemProfile(chassis=profile))
    path = tmp_path / "vehicle.json"
    vehicle.save(path)
    document = json.loads(path.read_text(encoding="utf-8"))
    document.pop("driving_system")
    path.write_text(json.dumps(document), encoding="utf-8")
    migrated = WorkspaceVehicle.load(path)
    assert migrated.driving_system["chassis"]["feedback"] == "observer"
    assert migrated.driving_profile.chassis == profile
    assert migrated.controller_profile == profile.controller_profile()


def test_custom_preset_lab_preset_eval_summaries_and_xray_label(tmp_path):
    from driving_systems.profile import apply_preset

    catalog = StrategyCatalog(published_dir=tmp_path)
    # 所有内置策略必须提供非空 eval_summary 供车库卡片展示
    for key in (PPO, RULE, CLASSIC):
        assert catalog.strategies[key].to_dict()["eval_summary"].strip()

    # 车库单点自定义 preset_name="custom" 必须合法通过校验
    custom = VehicleDrivingSystemProfile(
        preset_name="custom",
        driver_policy_id=PPO,
        chassis=ChassisConfig(mode="coord_abs_dyc", version="v4.0", feedback="sensor_ekf"),
    )
    res = validate_profile_compatibility(custom, catalog, vehicle_id=CAR_ID, map_id="coastal-corridor")
    assert res.ok, res.errors

    # lab_custom 快捷方案在原厂底盘下切至 Lab 协调 ABS-DYC v4.0 EKF，并保留已有协调版本与反馈源
    lab_from_stock = apply_preset("lab_custom", VehicleDrivingSystemProfile())
    assert lab_from_stock.preset_name == "lab_custom"
    assert lab_from_stock.chassis.mode == "coord_abs_dyc"
    assert lab_from_stock.chassis.version == "v4.0"
    assert lab_from_stock.chassis.feedback == "sensor_ekf"
    existing_v3 = VehicleDrivingSystemProfile(
        chassis=ChassisConfig(mode="coord_abs_dyc", version="v3.0", feedback="observer"),
    )
    lab_kept = apply_preset("lab_custom", existing_v3)
    assert lab_kept.chassis.version == "v3.0"
    assert lab_kept.chassis.feedback == "observer"

    # X-Ray 诊断名称必须呈现实际策略名而非泛称“AI 巡航”，且 active_stack_label 覆盖直出/规划/辅助/人工
    sim = FastGameSimulation(
        config=vehicle_design(CAR_ID).config, track="endless", road_shape="coastal", road_seed=21, traffic_count=0,
    )
    try:
        runtime = DrivingSystemRuntime(VehicleDrivingSystemProfile(driver_policy_id=PPO), catalog)
        runtime.bind(sim, vehicle_id=CAR_ID, map_id="coastal-corridor", ai_allowed=True)
        assert runtime.status()["active_stack_label"] == "PPO 公路巡航 v1.0"
        assert runtime.toggle_ai()
        runtime.step(Control(), FIXED_DT)
        assert runtime.ai_label == "PPO 公路巡航 v1.0"
        assert "PPO 公路巡航 v1.0|" in runtime.build_xray_packet("海滨山海长廊")

        frenet_rt = DrivingSystemRuntime(
            VehicleDrivingSystemProfile(driver_policy_id=CLASSIC, planner_id="frenet_lattice", tracker_id="stanley"),
            catalog,
        )
        frenet_rt.bind(sim, vehicle_id=CAR_ID, map_id="coastal-corridor", ai_allowed=True)
        assert frenet_rt.status()["active_stack_label"] == "经典规划跟踪智驾 (Stanley)"

        acc_rt = DrivingSystemRuntime(VehicleDrivingSystemProfile(assist_mode="acc"), catalog)
        acc_rt.bind(sim, vehicle_id=CAR_ID, map_id="coastal-corridor", ai_allowed=True)
        assert acc_rt.status()["active_stack_label"] == "ACC 自适应巡航"
    finally:
        sim.close()


def test_coord_abs_dyc_reports_active_intervention_in_snapshot():
    sim = FastGameSimulation(
        config=vehicle_design(CAR_ID).config,
        track="endless",
        road_shape="coastal",
        road_seed=19,
        traffic_count=0,
        asphalt_mu=0.55,
        controller_profile={"mode": "coord_abs_dyc", "version": "v4.0", "feedback": "truth"},
    )
    try:
        for _ in range(180):
            sim.step(Control(throttle=1.0), FIXED_DT)
        saw_abs = False
        saw_dyc = False
        for _ in range(180):
            sim.step(Control(steering=0.35, brake=1.0), FIXED_DT)
            snap = sim.snapshot().player
            if any(b.abs_active for b in snap.brake_states):
                saw_abs = True
            if snap.stability_state.active:
                saw_dyc = True
            if saw_abs and saw_dyc:
                break
        assert saw_abs or saw_dyc
    finally:
        sim.close()


def test_reverse_overrides_ai_and_zero_dt_freezes_blend():
    machine = TakeoverStateMachine()
    machine.request_engage()
    assert machine.step(Control(), Control(throttle=1), 0.0) == Control()
    assert machine.blend_alpha == 0.0
    reverse = Control(throttle=0.5, direction=-1)
    assert machine.step(reverse, Control(throttle=1), FIXED_DT) == reverse
    assert machine.state == "MANUAL" and machine.last_control == reverse


def test_catalog_requires_scalar_ui_metadata_and_reserves_manual_id(catalog):
    entry = catalog.strategies[RULE]
    write_package(catalog.published_dir, dict(entry.manifest, eval_summary={"score": 98}))
    write_package(catalog.published_dir, dict(entry.manifest, id="none"))
    catalog.refresh()
    assert not catalog.strategies[RULE].compatible
    assert [item["id"] for item in catalog.to_dict()["policies"]].count("none") == 1


def test_acc_waits_behind_overlapping_stationary_lead(catalog, live_sim):
    runtime = DrivingSystemRuntime(VehicleDrivingSystemProfile(assist_mode="acc"), catalog)
    runtime.bind(live_sim, vehicle_id=CAR_ID, map_id="coastal-corridor", ai_allowed=True)
    raw = live_sim._raw
    raw.on_asphalt, raw.speed, raw.road_grade, raw.traffic_count = 1, 0, 0, 1
    lead = raw.traffic[0]
    lead.active, lead.s, lead.lateral, lead.speed = 1, raw.road_s, raw.road_lateral, 0
    assert runtime.step(Control(), FIXED_DT).throttle == 0


@pytest.mark.parametrize("std", [np.complex64(1 + 1j), np.float64(1e-100), np.float64(1e100)])
def test_catalog_rejects_normalization_values_lost_in_runtime_dtype(catalog, std):
    from io import BytesIO

    builtin = catalog.strategies[PPO]
    with np.load(builtin.folder / "weights.npz", allow_pickle=False) as weights:
        tensors = dict(weights)
    tensors["obs_mean"] = np.zeros(44, dtype=np.float32)
    tensors["obs_std"] = np.full(44, std)
    payload = BytesIO()
    np.savez(payload, **tensors)
    blob = payload.getvalue()
    write_package(catalog.published_dir, dict(builtin.manifest, weights_sha256=sha256(blob).hexdigest().upper()), blob)
    catalog.refresh()
    assert not catalog.strategies[PPO].compatible
    assert "obs_mean / obs_std" in catalog.strategies[PPO].incompatible_reason


def test_mountain_solid_line_is_enforced_on_both_sides_of_seam():
    from driving_systems.runtime import FlagshipRoadSemanticsAdapter
    from traffic import Road

    road = Road("coastal", seed=11, shape="mountain-touge")
    sem = FlagshipRoadSemanticsAdapter(road, "mountain-touge")
    assert road.closed
    assert sem.is_solid_line_crossing(road.length + 1, -2.0, 2.0)
    assert sem.is_solid_line_crossing(-1, -2.0, 2.0)
    before = sem.sample(road.length + 1, 0.4)
    road.origin_y = 2000
    assert sem.sample(1, 0.4).y == pytest.approx(before.y)


def test_workspace_rejects_explicit_null_driving_system(tmp_path):
    path = tmp_path / "vehicle.json"
    WorkspaceVehicle(CAR_ID, vehicle_design(CAR_ID).config).save(path)
    content = json.loads(path.read_text(encoding="utf-8"))
    content["driving_system"] = None
    path.write_text(json.dumps(content), encoding="utf-8")
    with pytest.raises(TypeError, match="须为对象"):
        WorkspaceVehicle.load(path)


def test_shadow_failure_keeps_reported_last_control_and_recovers(catalog, live_sim, monkeypatch):
    runtime = DrivingSystemRuntime(replace(PRESETS["ai_cruise"], shadow_mode_default=True), catalog)
    runtime.bind(live_sim, vehicle_id=CAR_ID, map_id="coastal-corridor", ai_allowed=True)
    decide = runtime._decide
    with monkeypatch.context() as m:
        def fail():
            raise ValueError("shadow failure")

        m.setattr(runtime, "_decide", fail)
        human = Control(steering=0.2, throttle=0.3)
        assert runtime.step(human, FIXED_DT) == runtime.takeover.last_control == human
        assert runtime.takeover.state == "FAILSAFE"
    assert runtime._decide == decide
    assert runtime.toggle_ai()
    next_control = runtime.step(Control(), FIXED_DT)
    assert next_control.throttle > 0.25 and runtime.takeover.state == "BLENDING_TO_AI"


def test_control_link_timeout_inhibits_acc_and_lka(catalog, live_sim):
    for assist_mode in ("acc", "lka"):
        runtime = DrivingSystemRuntime(
            VehicleDrivingSystemProfile(driver_policy_id="none", assist_mode=assist_mode),
            catalog,
        )
        runtime.bind(live_sim, vehicle_id=CAR_ID, map_id="coastal-corridor", ai_allowed=True)
        safe = runtime.step(Control(), FIXED_DT, control_link_alive=False)
        assert safe == Control(direction=1, allow_auto_reverse=False)
        assert not runtime.assist_active


def test_lab_gym_and_game_44d_observation_match_on_local_wet_surface_zone(catalog):
    from ads.gym_env import ADSUniversalGymEnv
    from ads.scenario import ScenarioSpec
    from ads.types import SurfaceZoneSpec

    spec = ScenarioSpec(
        id="audit_wet_zone_44d",
        name="audit wet zone",
        domain="split_mu",
        description="local wet zone parity",
        track="endless",
        road_shape="hills",
        seed=53,
        traffic_count=0,
        asphalt_mu=1.0,
        surface_zones=(SurfaceZoneSpec(s_start=-20.0, s_end=200.0, lat_min=-8.0, lat_max=8.0, mu=0.42),),
    )
    env = ADSUniversalGymEnv(scenarios=(spec,), obs_mode="highway44", action_mode="direct", seed=53)
    try:
        lab_obs, _ = env.reset(seed=53)
        runtime = DrivingSystemRuntime(VehicleDrivingSystemProfile(driver_policy_id="rule_highway_v1"), catalog)
        runtime.bind(env.world.sim, vehicle_id=CAR_ID, map_id="coastal-corridor", ai_allowed=True)
        game_obs = runtime._observe()
        assert lab_obs[27] == pytest.approx(0.42, abs=1e-5)
        np.testing.assert_allclose(lab_obs, game_obs, rtol=0, atol=1e-6)
    finally:
        env.close()
