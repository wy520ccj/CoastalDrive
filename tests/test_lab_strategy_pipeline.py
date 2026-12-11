"""Lab 四层持久化、续训、派生及发布回归。"""

import subprocess
import sys
from functools import wraps
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from ads import lab_registry
from ads.stack import NumpyMLPModel
from driving_systems.profile import VehicleDrivingSystemProfile
from game_fast_backend import FastGameSimulation
from tools.ads.lab_training_state import restore_sb3_checkpoint
from tools.ads.publish_strategy import publish_strategy
from tools.ads.train_ads_rl import (
    _make_ads_env,
    collect_lab_demos,
    experiment_config,
    export_sb3_mlp_to_npz,
    run_experiment,
)
from ue5_telemetry import UE5TelemetryRecorder
from vehicle_designs import vehicle_design
from vehicle_state import FIXED_DT, Control

SCENARIO = "highway_cutin_dry"
CAR = "gr86-2022-premium-6mt"
MAP = "coastal-corridor"
BASE = {"scenarios": SCENARIO, "action_mode": "direct", "device": "cpu", "seed": 123}
PPO = BASE | {"timesteps": 128, "n_steps": 32, "batch_size": 32, "n_epochs": 1, "hidden_sizes": [16, 16]}


def _torch_test(test):
    @wraps(test)
    def run(*args, **kwargs):
        import os

        if os.environ.get("COASTAL_LAB_TEST_WORKER") == "1":
            return test(*args, **kwargs)
        # Windows 的 Torch DLL 必须先于 Panda3D 加载。训练测试在独立进程保留该顺序。
        script = (
            "import sys, torch, pytest; torch.set_num_threads(1); "
            "raise SystemExit(pytest.main(['-q', '--tb=short', sys.argv[1]]))"
        )
        result = subprocess.run(
            [sys.executable, "-c", script, f"{Path(__file__).resolve()}::{test.__name__}"],
            cwd=Path(__file__).resolve().parents[1], env=os.environ | {"COASTAL_LAB_TEST_WORKER": "1"},
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=90, check=False,
        )
        assert result.returncode == 0, result.stdout + result.stderr

    return run


@pytest.fixture
def sb3_models():
    envs = []

    def load(checkpoint, *, obs="vector", action="direct"):
        from stable_baselines3.common.vec_env import DummyVecEnv

        env = DummyVecEnv([lambda: _make_ads_env(SCENARIO, "ideal", 0, obs, action, BASE["seed"])])
        envs.append(env)
        return restore_sb3_checkpoint(checkpoint, env)

    yield load
    for env in envs:
        env.close()


@_torch_test
def test_ppo_exact_checkpoint_resume(tmp_path, sb3_models):
    import torch

    start = run_experiment(algo="ppo", exp_id="ppo", root=tmp_path, overrides=PPO)
    first = sb3_models(start)
    assert first.num_timesteps == 128
    assert first.policy.optimizer.state
    assert lab_registry.load_checkpoint_meta(start)["has_vec_normalize"]
    old_vec = first.get_vec_normalize_env()
    old_optimizer = first.policy.optimizer.state_dict()["state"]

    later = run_experiment(resume=tmp_path / "experiments/ppo", overrides={"timesteps": 128})
    resumed = sb3_models(later)
    vec = resumed.get_vec_normalize_env()
    uninterrupted = sb3_models(run_experiment(
        algo="ppo", exp_id="control", root=tmp_path, overrides=PPO | {"timesteps": 256},
    ))
    assert resumed.num_timesteps == uninterrupted.num_timesteps == 256
    assert vec.obs_rms.count == old_vec.obs_rms.count + 128
    np.testing.assert_array_equal(vec.obs_rms.mean, uninterrupted.env.obs_rms.mean)
    np.testing.assert_array_equal(vec.returns, uninterrupted.env.returns)
    next_optimizer = resumed.policy.optimizer.state_dict()["state"]
    reference_optimizer = uninterrupted.policy.optimizer.state_dict()["state"]
    for key, slots in old_optimizer.items():
        assert next_optimizer[key]["step"] > slots["step"]
        for state_key in slots:
            torch.testing.assert_close(next_optimizer[key][state_key], reference_optimizer[key][state_key], rtol=0, atol=0)
    for key, value in resumed.policy.state_dict().items():
        torch.testing.assert_close(value, uninterrupted.policy.state_dict()[key], rtol=0, atol=0)

    with np.load(later / "weights.npz", allow_pickle=False) as weights:
        assert weights["obs_mean"].dtype == weights["obs_std"].dtype == np.float32
        np.testing.assert_array_equal(weights["obs_mean"], vec.obs_rms.mean.astype(np.float32))
        np.testing.assert_array_equal(weights["obs_std"], np.sqrt(vec.obs_rms.var + vec.epsilon).astype(np.float32))
    actor, _ = NumpyMLPModel.load_npz(later / "weights.npz")
    raw = np.linspace(-4., 4., 72, dtype=np.float32)
    np.testing.assert_allclose(actor.predict(raw)[0], resumed.predict(vec.normalize_obs(raw), deterministic=True)[0],
                               rtol=0, atol=1e-6)


@_torch_test
def test_sac_replay_buffer_resumes_and_grows(tmp_path, sb3_models):
    config = BASE | {"timesteps": 40, "learning_starts": 16, "batch_size": 8, "buffer_size": 128,
                     "hidden_sizes": [16, 16]}
    start = run_experiment(algo="sac", exp_id="sac", root=tmp_path, overrides=config)
    original = sb3_models(start)
    assert original.num_timesteps == original.replay_buffer.size() == 40
    assert original.actor.optimizer.state
    assert (start / "replay_buffer.pkl").is_file()
    later = run_experiment(resume=start, overrides={"timesteps": 20})
    resumed = sb3_models(later)
    assert resumed.num_timesteps == resumed.replay_buffer.size() == 60
    for key in ("observations", "next_observations", "actions", "rewards", "dones"):
        np.testing.assert_array_equal(getattr(original.replay_buffer, key)[:40],
                                      getattr(resumed.replay_buffer, key)[:40])
    uninterrupted = sb3_models(run_experiment(
        algo="sac", exp_id="sac-control", root=tmp_path, overrides=config | {"timesteps": 60},
    ))
    for key in ("observations", "next_observations", "actions", "rewards", "dones"):
        np.testing.assert_array_equal(getattr(uninterrupted.replay_buffer, key)[:60],
                                      getattr(resumed.replay_buffer, key)[:60])
    _assert_v2_runtime(resumed, tmp_path, "ads-vector-72d-v1")
    old_contract = run_experiment(
        algo="ppo", exp_id="ppo-44", root=tmp_path,
        overrides=PPO | {"obs_mode": "highway44", "timesteps": 32, "use_vec_normalize": False},
    )
    _assert_v2_runtime(sb3_models(old_contract, obs="highway44"), tmp_path, "obs-44d-v2")


def _assert_v2_runtime(model, root, obs_contract):
    from driving_systems.catalog import StrategyCatalog, load_model
    from driving_systems.runtime import DrivingSystemRuntime

    published = root / "formats"
    folder = published / obs_contract
    weights = folder / "weights.npz"
    export_sb3_mlp_to_npz(model, weights, {}, runtime_format="numpy_mlp_v2")
    dim = model.observation_space.shape[0]
    lab_registry.write_json(folder / "strategy.json", {
        "schema": "coastal-driving-strategy-v1", "id": obs_contract, "display_name": obs_contract,
        "algorithm": model.__class__.__name__, "version": "1", "observation_contract": obs_contract,
        "obs_dim": dim, "runtime_format": "numpy_mlp_v2", "hidden_sizes": [16, 16],
        "weights_file": weights.name, "weights_sha256": lab_registry.digest(weights), "action_contract": "direct-2d-v1",
    })
    catalog = StrategyCatalog(published_dir=published)
    entry = catalog.strategies[obs_contract]
    assert entry.compatible, entry.incompatible_reason
    x = np.linspace(-4.0, 4.0, dim, dtype=np.float32)
    norm = model.get_vec_normalize_env()
    np.testing.assert_allclose(load_model(entry).predict(x)[0],
                               model.predict(norm.normalize_obs(x) if norm else x, deterministic=True)[0], atol=1e-6)
    sim = FastGameSimulation(41003, track="endless", road_shape="hills", traffic_count=0)
    try:
        runtime = DrivingSystemRuntime(VehicleDrivingSystemProfile(driver_policy_id=obs_contract), catalog)
        runtime.bind(sim, vehicle_id=CAR, map_id=MAP, ai_allowed=True)
        assert runtime.toggle_ai()
        sim.step(runtime.step(Control(), FIXED_DT), FIXED_DT)
        assert runtime.takeover.state == "BLENDING_TO_AI"
    finally:
        sim.close()


@_torch_test
def test_mpc_bc_fork_and_dagger(tmp_path, sb3_models, monkeypatch):
    cfg = experiment_config("bc", "fast", BASE | {"demo_steps": 16, "demo_episodes": 1, "bc_epochs": 3})
    collect_lab_demos("expert", cfg, root=tmp_path)
    dataset, trajectory = lab_registry.load_dataset("expert", root=tmp_path)
    assert dataset["sample_count"] == 16 and dataset["source"] == "expert_mpc"
    np.testing.assert_array_equal(trajectory["next_obs"][:-1], trajectory["obs"][1:])
    bc = run_experiment(algo="bc", exp_id="bc", root=tmp_path, overrides=cfg, dataset_id="expert")
    from tools.ads import train_ads_rl

    copy_actor = train_ads_rl._initialize_actor
    transferred = []

    def verify_transfer(model, actor):
        copy_actor(model, actor)
        vec = model.get_vec_normalize_env()
        assert vec.obs_rms.count == 16
        raw = trajectory["obs"][2]
        np.testing.assert_allclose(model.predict(vec.normalize_obs(raw), deterministic=True)[0], actor.predict(raw)[0],
                                   rtol=0, atol=1e-6)
        transferred.append(True)

    monkeypatch.setattr(train_ads_rl, "_initialize_actor", verify_transfer)
    fork = run_experiment(algo="ppo", exp_id="fork", root=tmp_path, overrides=PPO | {"timesteps": 32}, fork_from=bc)
    exp = lab_registry.load_experiment("fork", root=tmp_path)
    assert exp["lineage"] == {
        "parent_experiment_id": "bc", "parent_checkpoint": str(bc.resolve()),
        "parent_strategy_id": None, "dataset_id": "expert",
    }
    assert transferred and sb3_models(fork).num_timesteps == 32

    dagger = run_experiment(algo="dagger", exp_id="dagger", root=tmp_path, dataset_id="expert",
                            overrides=BASE | {"dagger_rounds": 2, "demo_steps": 8, "demo_episodes": 1, "bc_epochs": 2})
    meta = lab_registry.load_checkpoint_meta(dagger)
    assert meta["metrics"]["datasets"] == ["expert", "dagger-r01", "dagger-r02"]
    assert meta["timesteps"] == 32
    assert [d["source"] for d in lab_registry.list_datasets(root=tmp_path)].count("dagger") == 2


def _suite(path: Path, *, route_m=10.0, duration_s=7.0, seed=41003) -> Path:
    lab_registry.write_json(path, {"id": "closed-loop-test-v1", "episodes": [{
        "map_id": MAP, "seed": seed, "traffic_count": 0, "asphalt_mu": 1.0,
        "route_m": route_m, "duration_s": duration_s,
    }]})
    return path


@_torch_test
def test_publish_evaluates_deploys_and_discovers_without_ml_frameworks(tmp_path):
    ckpt = run_experiment(
        algo="ppo", exp_id="residual", root=tmp_path,
        overrides=PPO | {"action_mode": "residual_frenet", "timesteps": 32},
    )
    destination = tmp_path / "game-strategies"
    args = {"checkpoint": ckpt, "target_dir": destination, "display_name": "试验车巡航", "version": "1.0"}
    suite = _suite(tmp_path / "suite.json")
    tiny = _suite(tmp_path / "tiny.json", route_m=0.01, duration_s=1.0)
    with pytest.raises(ValueError, match="最低发布覆盖门槛"):
        publish_strategy(**args, strategy_id="blocked-coverage", eval_suite=suite)
    with pytest.raises(ValueError, match="参数无效"):
        publish_strategy(**args, strategy_id="blocked-tiny", eval_suite=tiny, allow_custom_suite=True)
    block = _suite(tmp_path / "block.json", route_m=200, duration_s=0.1)
    with pytest.raises(ValueError, match="闭环评测未通过"):
        publish_strategy(**args, strategy_id="blocked", eval_suite=block, allow_custom_suite=True)
    assert not (destination / "blocked").exists()
    assert not (tmp_path / "published/blocked").exists()
    allowed = publish_strategy(**args, strategy_id="preview", eval_suite=block, allow_unvalidated=True)
    assert lab_registry.read_json(allowed / "eval_summary.json")["status"] == "unvalidated"
    published = publish_strategy(**args, strategy_id="test-drive", eval_suite=suite, allow_custom_suite=True)
    report = published / "report.html"
    assert report.is_file() and all(chr(c) not in report.read_text(encoding="utf-8") for c in (0x2022, 0x25CF, 0x25AA))
    manifest = lab_registry.read_json(published / "strategy.json")
    summary = lab_registry.read_json(published / "eval_summary.json")
    assert manifest["schema"] == "coastal-driving-strategy-v1"
    assert manifest["supported_maps"] == [MAP]
    assert manifest["supported_vehicles"] == [CAR]
    assert manifest["evaluation"]["status"] == summary["status"] == "validated"
    assert summary["episodes"][0]["seed"] == 41003
    assert summary["solver_emerg_count"] == 0 and summary["route_completion_pct"] == 100
    assert manifest["weights_sha256"] == lab_registry.digest(published / "weights.npz")
    assert (tmp_path / "published/test-drive/strategy.json").read_bytes() == (published / "strategy.json").read_bytes()
    with np.load(published / "weights.npz", allow_pickle=False) as arrays:
        assert arrays["obs_mean"].shape == arrays["obs_std"].shape == (72,)

    script = """
import sys
from functools import wraps
from pathlib import Path
sys.path.insert(0, 'src')
from driving_systems.catalog import StrategyCatalog
from driving_systems.profile import VehicleDrivingSystemProfile
from driving_systems.runtime import DrivingSystemRuntime
from game_fast_backend import FastGameSimulation
from vehicle_state import Control, FIXED_DT
catalog = StrategyCatalog(published_dir=Path(sys.argv[1]))
catalog.refresh()
assert catalog.strategies['test-drive'].compatible
assert all(entry.compatible for entry in catalog.strategies.values())
sim = FastGameSimulation(41003, track='endless', road_shape='hills', traffic_count=0)
try:
    runtime = DrivingSystemRuntime(VehicleDrivingSystemProfile(driver_policy_id='test-drive',
                                   planner_id='frenet_lattice', tracker_id='mpc'), catalog)
    runtime.bind(sim, vehicle_id='gr86-2022-premium-6mt', map_id='coastal-corridor', ai_allowed=True)
    assert runtime.toggle_ai(), runtime.status()
    for _ in range(120):
        sim.step(runtime.step(Control(), FIXED_DT), FIXED_DT)
    assert runtime.takeover.state == 'AI_ACTIVE'
    assert sim.solver_diagnostics.emergency_damped_count == 0
    assert not {'torch', 'stable_baselines3', 'gymnasium'}.intersection(sys.modules)
finally:
    sim.close()
"""
    subprocess.run([sys.executable, "-c", script, str(destination)], check=True, cwd=Path(__file__).resolve().parents[1])


def test_ue5_120hz_telemetry_json_to_dataset(tmp_path):
    config = vehicle_design(CAR).config
    sim = FastGameSimulation(53, track="endless", road_shape="hills", traffic_count=0, config=config)
    rec = UE5TelemetryRecorder(
        vehicle_design_id=CAR, vehicle_name="GR86", vehicle_config=config, map_id=MAP, run_mode="free",
        road={"track": "endless", "shape": "hills", "seed": 53},
    )
    try:
        for tick in range(6):
            command = Control(steering=tick / 10, throttle=0.3)
            sim.step(command, FIXED_DT)
            rec.append(sim.snapshot(), sim.last_vehicle_command, policy_control=command, asphalt_mu=0.8)
        record = rec.export(tmp_path / "telemetry")
    finally:
        sim.close()
    folder = lab_registry.convert_telemetry_to_dataset(record / "experiment.json", "human", root=tmp_path)
    meta, arrays = lab_registry.load_dataset("human", root=tmp_path)
    assert meta["schema"] == "coastal-lab-dataset-v1" and meta["sha256"] == lab_registry.digest(folder / "transitions.npz")
    assert meta["sample_count"] == 5 and meta["source"] == "human_telemetry"
    assert arrays["obs"].shape == arrays["next_obs"].shape == (5, 44)
    np.testing.assert_allclose(arrays["obs"][:, 27], 0.8)
    np.testing.assert_allclose(arrays["actions"][:, 0], np.arange(1, 6) / 10)
    np.testing.assert_array_equal(arrays["next_obs"][:-1], arrays["obs"][1:])


def test_lab_handoff_preserves_same_car_game_configuration(tmp_path):
    from lab_application import VehicleLab
    from vehicle_workspace import WorkspaceVehicle

    path = tmp_path / "vehicle.json"
    base = WorkspaceVehicle(CAR, vehicle_design(CAR).config)
    profile = VehicleDrivingSystemProfile(driver_policy_id="classic_frenet_mpc_v1",
                                          planner_id="frenet_lattice", tracker_id="stanley")
    base.with_driving_system(profile).save(path)
    lab = SimpleNamespace(workspace_path=path, workspace_vehicle=None)
    VehicleLab.save_test_drive_vehicle(
        lab, base, {"mode": "coord_abs_dyc", "version": "v3.0", "feedback": "observer"}, tmp_path / "report.html",
    )
    saved = WorkspaceVehicle.load(path).driving_profile
    assert saved.driver_policy_id == profile.driver_policy_id and saved.tracker_id == profile.tracker_id
    assert saved.chassis.controller_profile() == {"mode": "coord_abs_dyc", "version": "v3.0", "feedback": "observer"}



def test_publish_excludes_actual_sb3_first_reset_seeds(tmp_path):
    from tools.ads.publish_strategy import _excluded_seeds

    lineage = dict.fromkeys(lab_registry.LINEAGE_FIELDS)
    exp = {"exp_id": "test", "algorithm": "PPO", "seed": 47320, "hyperparams": {"n_envs": 2}}
    assert 47321 in _excluded_seeds(exp, {"lineage": lineage, "metrics": {}}, tmp_path)


def test_latest_checkpoint_recovers_after_interrupted_manifest_update(tmp_path, monkeypatch):
    lab_registry.create_experiment(
        "audit", algorithm="BC", preset="fast", hyperparams={}, obs_contract="obs-44d-v2",
        action_contract="direct-2d-v1", scenarios=[MAP], seed=1, git_commit="test", root=tmp_path,
    )
    with monkeypatch.context() as m:
        def stop(*args, **kwargs):
            raise OSError("interrupted")

        m.setattr(lab_registry, "update_experiment", stop)
        with pytest.raises(OSError, match="interrupted"):
            lab_registry.save_checkpoint(
                "audit", 12, backend="numpy", root=tmp_path, rng_state={}, metrics={},
                save_artifacts=lambda folder: np.savez(folder / "weights.npz", weights=np.zeros(1)),
            )
    assert lab_registry.latest_checkpoint("audit", root=tmp_path).name == "step_12"


def test_lab_switch_to_other_car_keeps_both_car_profiles(tmp_path, monkeypatch):
    import lab_application
    from vehicle_workspace import WorkspaceVehicle

    path = tmp_path / "design-loop" / "vehicle.json"
    monkeypatch.setattr(lab_application, "workspace_vehicle_path", lambda: path)
    garage = tmp_path / "career-garage"
    current = WorkspaceVehicle("game-tuned", vehicle_design("game-tuned").config).with_driving_system(
        VehicleDrivingSystemProfile(driver_policy_id="rule_highway_v1"),
    )
    current.save(path)
    other = WorkspaceVehicle(CAR, vehicle_design(CAR).config)
    other.with_driving_system(VehicleDrivingSystemProfile(driver_policy_id="ppo_highway_44d_v1")).save(
        garage / f"{CAR}.json",
    )
    lab = SimpleNamespace(workspace_path=path, workspace_vehicle=current)
    updated = lab_application.VehicleLab.save_test_drive_vehicle(lab, other, {"mode": "stock_esc"}, tmp_path / "report")
    assert updated.driving_profile.driver_policy_id == "ppo_highway_44d_v1"
    assert WorkspaceVehicle.load(garage / "game-tuned.json").driving_profile == current.driving_profile


def test_training_lock_releases_on_process_exit(tmp_path):
    from os import environ

    script = (
        "import os, sys; from pathlib import Path; from ads.lab_registry import training_lock; "
        "lock=training_lock(Path(sys.argv[1])); lock.__enter__(); os._exit(0)"
    )
    subprocess.run(
        [sys.executable, "-c", script, str(tmp_path)],
        env=environ | {"PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src")},
        check=True, timeout=10,
    )
    with (lab_registry.training_lock(tmp_path), pytest.raises(ValueError, match="训练锁"),
          lab_registry.training_lock(tmp_path)):
        pytest.fail("duplicate training lock")


def test_unnormalized_parent_keeps_raw_observation_contract():
    from tools.ads.train_ads_rl import fit_bc

    actor = NumpyMLPModel(
        np.ones((2, 44), dtype=np.float32) * 0.01, np.zeros(2, dtype=np.float32),
        np.eye(2, dtype=np.float32), np.zeros(2, dtype=np.float32),
        np.eye(2, dtype=np.float32), np.zeros(2, dtype=np.float32), squash_output=False,
    )
    obs = np.full((4, 44), 0.25, dtype=np.float32)
    expert = np.stack([actor.predict(row)[0] for row in obs])
    cfg = {"bc_epochs": 1, "activation": "tanh", "learning_rate": 0.0, "clip_obs": 4.0}
    fitted, loss = fit_bc(obs, expert, cfg, parent=actor)
    assert loss == pytest.approx(0.0)
    np.testing.assert_allclose(fitted.predict(obs[0])[0], expert[0], rtol=0, atol=1e-7)


def test_publish_coverage_gate_rejects_short_episode_splitting_and_corrupt_latest_resume(tmp_path):
    from ads.evaluator import publish_coverage_failures
    from tools.ads.train_ads_rl import _newest_valid_checkpoint

    # R3-04: 200m 干地空路 + 5m 车流 + 5m 湿地不得绕过同回合完整工况门槛
    split_cases = []
    for mid in ("coastal-corridor", "mountain-touge", "metro-interchange"):
        split_cases.extend([
            {"map_id": mid, "seed": 20001, "traffic_count": 0, "asphalt_mu": 1.0, "route_m": 200.0, "duration_s": 20.0},
            {"map_id": mid, "seed": 20002, "traffic_count": 4, "asphalt_mu": 1.0, "route_m": 5.0, "duration_s": 2.0},
            {"map_id": mid, "seed": 20003, "traffic_count": 0, "asphalt_mu": 0.7, "route_m": 5.0, "duration_s": 2.0},
        ])
    failures = publish_coverage_failures(split_cases)
    assert len(failures) >= 6

    # R3-07: 最新检查点损坏时，_newest_valid_checkpoint 可回退定位到完好旧档
    lab_registry.create_experiment(
        "corrupt-latest", algorithm="BC", preset="fast", hyperparams={}, obs_contract="obs-44d-v2",
        action_contract="direct-2d-v1", scenarios=[MAP], seed=1, git_commit="test", root=tmp_path,
    )
    c1 = lab_registry.save_checkpoint(
        "corrupt-latest", 100, backend="numpy", root=tmp_path, rng_state={}, metrics={},
        save_artifacts=lambda f: np.savez(f / "weights.npz", weights=np.zeros(1)),
    )
    c2 = lab_registry.save_checkpoint(
        "corrupt-latest", 200, backend="numpy", root=tmp_path, rng_state={}, metrics={},
        save_artifacts=lambda f: np.savez(f / "weights.npz", weights=np.ones(1)),
    )
    (c2 / "weights.npz").write_bytes(b"corrupted")
    assert _newest_valid_checkpoint("corrupt-latest", root=tmp_path) == c1.resolve()
