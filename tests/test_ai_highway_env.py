"""CoastalHighwayEnv、RuleBaselinePolicy 与纯 NumPy MLPPolicyRuntime 回归测试。"""

from __future__ import annotations

import time
from pathlib import Path

import numpy as np
import pytest

from ai import (
    OBS_DIM,
    AIController,
    CoastalHighwayEnv,
    MLPPolicyRuntime,
    RuleBaselinePolicy,
    extract_observation_from_snapshot,
    save_mlp_weights,
)
from ai.highway_env import action_to_control
from ai.observation import extract_observation_from_raw
from ai.policy_runtime import DEFAULT_AI_WEIGHTS_REL
from ai.ppo_training import _advantages
from game_fast_backend import FastGameSimulation
from vehicle_designs import vehicle_design

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_rollout_advantages_bootstrap_truncation_without_crossing_episode_boundary():
    rewards = np.array([1.0, 2.0, 3.0, 4.0])
    values = np.array([0.0, 1.0, 2.0, 3.0])
    next_values = np.array([1.0, 5.0, 0.0, 6.0])
    # 第 2 步超时，第 3 步真正终止，最后一步只是采样批次结束。
    ends = np.array([False, True, True, False])
    advantage = _advantages(rewards, values, next_values, ends, gamma=0.9, lam=0.5)
    assert advantage == pytest.approx([1.9 + 0.45 * 5.5, 5.5, 1.0, 6.4])


def test_rule_takeover_holds_current_lane_when_road_is_clear():
    env = CoastalHighwayEnv(mode="track")
    try:
        obs, _ = env.reset(seed=100)
        obs[0] = 0.5
        obs[12] = 4.5 / 6.75
        obs[15] = 6.75 / 7.0
        obs[16:26] = 0.0
        obs[27] = 1.0
        rule = RuleBaselinePolicy()
        for _ in range(20):
            action, _ = rule.predict(obs)
            assert action[0] == pytest.approx(0.0, abs=1e-6)
        centerline_rule = RuleBaselinePolicy(allow_lane_changes=False)
        action, _ = centerline_rule.predict(obs)
        assert action[0] < 0.0
    finally:
        env.close()


def test_rule_drives_coastal_lap_without_guardrail_contact():
    config = vehicle_design("gr86-2022-premium-6mt").config
    sim = FastGameSimulation(seed=0, track="coastal", config=config, traffic_count=0)
    rule = RuleBaselinePolicy(vehicle_config=config, allow_lane_changes=False)
    try:
        previous_s = sim._raw.road_s
        progress = 0.0
        for _ in range(1500):
            obs = extract_observation_from_raw(sim._raw, sim.road)
            action, _ = rule.predict(obs)
            sim.step_fast_control(action_to_control(action), substeps=6)
            state = sim._raw
            progress += sim.road.delta(state.road_s, previous_s)
            previous_s = state.road_s
            assert state.collisions == 0
            assert state.on_asphalt
            if progress >= sim.road.length:
                break
        assert progress >= sim.road.length
        assert sim.solver_diagnostics.emergency_damped_count == 0
    finally:
        sim.close()


def test_gymnasium_api_compliance_and_observation_parity():
    env = CoastalHighwayEnv(mode="highway", traffic_count=6, target_distance_m=2000.0, max_steps=200)
    try:
        try:
            from gymnasium.utils.env_checker import check_env

            check_env(env, skip_render_check=True)
        except ImportError:
            pass

        obs, info = env.reset(seed=200)
        assert obs.shape == (OBS_DIM,)
        assert obs.dtype == np.float32
        assert np.all(np.isfinite(obs))
        assert info["solver_diagnostics"]["fail_count"] == 0
        assert info["solver_diagnostics"]["emergency_damped_count"] == 0

        obs2, rew, term, trunc, _info2 = env.step(np.array([0.0, 0.4], dtype=np.float32))
        assert obs2.shape == (OBS_DIM,)
        assert np.isfinite(rew)
        assert isinstance(term, bool) and isinstance(trunc, bool)
        obs_snap = extract_observation_from_snapshot(env.sim.snapshot(), env.sim.road)
        assert float(np.max(np.abs(obs2 - obs_snap))) < 1e-4
    finally:
        env.close()


def test_deterministic_fixed_seed_replay():
    def _run_trace(seed: int) -> tuple[np.ndarray, float, float]:
        env = CoastalHighwayEnv(mode="highway", traffic_count=12, target_distance_m=5000.0, max_steps=120)
        pol = RuleBaselinePolicy()
        try:
            obs, _ = env.reset(seed=seed)
            total_r = 0.0
            for _ in range(60):
                act, _ = pol.predict(obs)
                obs, r, term, trunc, info = env.step(act)
                total_r += r
                if term or trunc:
                    break
            return obs, total_r, float(info["progress_m"])
        finally:
            env.close()

    obs_a, rew_a, prog_a = _run_trace(205)
    obs_b, rew_b, prog_b = _run_trace(205)
    assert np.allclose(obs_a, obs_b, atol=1e-6)
    assert rew_a == pytest.approx(rew_b, abs=1e-6)
    assert prog_a == pytest.approx(prog_b, abs=1e-6)


def test_offroad_or_collision_termination_and_diagnostics():
    env = CoastalHighwayEnv(mode="track", traffic_count=0, target_distance_m=5000.0, max_steps=600)
    try:
        env.reset(seed=201)
        terminated = False
        reason = ""
        diag = {}
        for _ in range(400):
            _, _, term, trunc, info = env.step(np.array([1.0, 0.9], dtype=np.float32))
            diag = info["solver_diagnostics"]
            if term or trunc:
                terminated = term
                reason = info["termination_reason"]
                break
        assert terminated is True
        assert reason in ("collision", "offroad")
        assert diag["fail_count"] == 0
        assert diag["emergency_damped_count"] == 0
    finally:
        env.close()


def test_single_core_throughput_above_800_env_steps_per_sec():
    env = CoastalHighwayEnv(mode="highway", traffic_count=12, target_distance_m=5000.0, max_steps=1000)
    pol = RuleBaselinePolicy()
    try:
        obs, _ = env.reset(seed=200)
        # 预热 20 步
        for _ in range(20):
            act, _ = pol.predict(obs)
            obs, _, _, _, _ = env.step(act)
        steps = 400
        t0 = time.perf_counter()
        for _ in range(steps):
            act, _ = pol.predict(obs)
            obs, _, term, trunc, info = env.step(act)
            if term or trunc:
                obs, _ = env.reset(seed=200)
                pol.reset()
        elapsed = time.perf_counter() - t0
        rate = steps / max(elapsed, 1e-6)
        assert rate >= 800.0, f"单核吞吐不足：{rate:.1f} env-steps/s < 800"
        assert info["solver_diagnostics"]["fail_count"] == 0
    finally:
        env.close()


def test_numpy_mlp_runtime_latency_and_corruption_guard(tmp_path: Path):
    weights_path = REPO_ROOT / DEFAULT_AI_WEIGHTS_REL
    assert weights_path.is_file(), f"缺少冻结权重：{weights_path}"
    assert weights_path.stat().st_size < 100 * 1024

    runtime = MLPPolicyRuntime.from_npz(weights_path)
    obs = np.zeros(OBS_DIM, dtype=np.float32)
    # 预热
    act, lbl = runtime.predict(obs)
    assert act.shape == (2,)
    assert np.all(np.isfinite(act))
    assert -1.0 <= float(act[0]) <= 1.0 and -1.0 <= float(act[1]) <= 1.0
    assert isinstance(lbl, str) and lbl

    n_iter = 500
    t0 = time.perf_counter()
    for _ in range(n_iter):
        runtime.predict(obs)
    mean_ms = (time.perf_counter() - t0) * 1000.0 / n_iter
    assert mean_ms < 0.1, f"纯 NumPy 推理超时：{mean_ms:.4f} ms >= 0.1 ms"

    # 缺失文件安全拒绝
    with pytest.raises(FileNotFoundError):
        MLPPolicyRuntime.from_npz(tmp_path / "missing.npz")

    # 损坏文件安全拒绝
    bad_file = tmp_path / "corrupt.npz"
    bad_file.write_bytes(b"not-a-valid-npz")
    with pytest.raises(ValueError):
        MLPPolicyRuntime.from_npz(bad_file)

    # NaN 权重安全拒绝
    nan_w = {
        "W0": np.zeros((OBS_DIM, 8), dtype=np.float32),
        "b0": np.zeros(8, dtype=np.float32),
        "W1": np.zeros((8, 8), dtype=np.float32),
        "b1": np.zeros(8, dtype=np.float32),
        "W2": np.zeros((8, 2), dtype=np.float32),
        "b2": np.zeros(2, dtype=np.float32),
    }
    nan_w["W0"][0, 0] = np.nan
    with pytest.raises(ValueError):
        save_mlp_weights(tmp_path / "nan.npz", nan_w)


def test_ai_controller_outputs_valid_control_at_20hz():
    env = CoastalHighwayEnv(mode="highway", traffic_count=6, target_distance_m=2000.0)
    try:
        env.reset(seed=200)
        pol = MLPPolicyRuntime.from_npz(REPO_ROOT / DEFAULT_AI_WEIGHTS_REL)
        ctrl_obj = AIController(env.sim.road, policy=pol, policy_name="ppo", sim=env.sim)
        snap = env.sim.snapshot()
        ctrl = ctrl_obj.sample(snap, 1.0 / 120.0)
        assert -1.0 <= ctrl.steering <= 1.0
        assert 0.0 <= ctrl.throttle <= 1.0
        assert 0.0 <= ctrl.brake <= 1.0
        assert ctrl.direction == 1
        ctrl_obj.reset()
        assert ctrl_obj.status_label == "AI待命"
    finally:
        env.close()


def test_44dim_v2_observation_parity_on_2lane_and_3lane_worlds() -> None:
    from ai.evolution_scenarios import SCENARIO_BY_ID
    from ai.observation import extract_observation_from_raw

    for sc_id, tc, mu in (
        ("coastal-corridor", 12, 1.0),
        ("mountain-touge", 0, 1.0),
        ("metro-interchange", 12, 0.68),
    ):
        sc = SCENARIO_BY_ID[sc_id]
        env = CoastalHighwayEnv(
            mode="highway" if tc > 0 else "track",
            track=sc.track,
            road_shape=sc.road_shape,
            road_seed=sc.road_seed,
            traffic_count=tc,
            asphalt_mu=mu,
            seed=101,
        )
        try:
            obs, _ = env.reset(seed=101)
            assert obs.shape == (OBS_DIM,)
            py_obs = extract_observation_from_raw(env.sim._raw, env.sim.road, asphalt_mu=mu)
            assert float(np.max(np.abs(obs - py_obs))) < 1e-5
            if sc_id == "mountain-touge":
                assert 4.0 < float(obs[15]) * 7.0 < 5.0
            else:
                assert 6.0 < float(obs[15]) * 7.0 < 7.2
            assert abs(float(obs[27]) - mu) < 1e-4
        finally:
            env.close()
