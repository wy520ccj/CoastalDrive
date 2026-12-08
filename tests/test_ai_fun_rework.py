"""AI 车手学院 v2 全链路回归测试（44 维自适应路宽观测、6 关课题、3D 群车演化、原地带教、真同世界 6 车锦标赛与 1v1 宿敌）。"""

from __future__ import annotations

import socket
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))
if str(ROOT / "tools" / "ue5") not in sys.path:
    sys.path.insert(0, str(ROOT / "tools" / "ue5"))

from ue5_game_host import UE5GameHost

from ai.game_training import GameAITraining
from ai.grand_prix import GrandPrixEntrant, GrandPrixSession, RivalDueller
from ai.highway_env import CoastalHighwayEnv
from ai.live_evolution import LiveEvolutionSession
from ai.observation import OBS_DIM, extract_observation_from_raw
from ai.policy_runtime import DEFAULT_AI_WEIGHTS_REL, MLPPolicyRuntime, apply_coach_command
from ai.ppo_training import init_scratch_policy
from ai.roster import DriverRoster, derive_driving_tags
from ai.rule_policy import RuleBaselinePolicy
from ai.scenarios import (
    AI_CHALLENGES,
    CHALLENGE_BY_ID,
    SCENARIO_BY_ID,
    evaluate_challenge_outcome,
    resolve_scenario_id,
)
from game_fast_backend import FastGameSimulation
from vehicle_state import Control


def test_six_challenges_and_three_flagship_worlds() -> None:
    assert len(AI_CHALLENGES) == 6
    assert set(SCENARIO_BY_ID.keys()) == {"coastal-corridor", "mountain-touge", "metro-interchange"}
    assert resolve_scenario_id("ridge-club") == "mountain-touge"
    assert resolve_scenario_id("coastal-loop") == "metro-interchange"
    assert resolve_scenario_id("expressway-amber") == "coastal-corridor"

    for ch in AI_CHALLENGES:
        assert ch.scenario_id in SCENARIO_BY_ID

    ch = CHALLENGE_BY_ID["ch_traffic_weave"]
    ok = evaluate_challenge_outcome(
        ch, distance_m=560.0, elapsed_s=18.5, avg_speed_kmh=98.0, collisions=0, overtakes=3, solver_issues=0
    )
    assert ok["passed"] is True
    assert ok["progress_pct"] == 100.0

    bad_ot = evaluate_challenge_outcome(
        ch, distance_m=560.0, elapsed_s=18.5, avg_speed_kmh=98.0, collisions=0, overtakes=1, solver_issues=0
    )
    assert bad_ot["passed"] is False
    assert "超车" in bad_ot["failed_reason"]

    duel = CHALLENGE_BY_ID["ch_loop_duel"]
    slower = evaluate_challenge_outcome(
        duel, distance_m=1320.0, elapsed_s=48.0, avg_speed_kmh=99.0, collisions=0, overtakes=0, rule_time_s=45.0
    )
    assert slower["passed"] is False
    assert "规则" in slower["failed_reason"]


def test_44dim_v2_observation_parity_on_2lane_and_3lane_worlds() -> None:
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


def test_coach_command_is_zero_hijack_at_0_and_responsive_at_1_to_4() -> None:
    obs = np.zeros(OBS_DIM, dtype=np.float32)
    obs[0] = 28.0 / 50.0  # 100.8 km/h
    obs[13] = 0.6  # left margin 6m
    obs[14] = 0.6  # right margin 6m
    obs[15] = 6.75 / 7.0
    obs[27] = 1.0
    # 前方 28m 慢车，左前 150m 畅通，右前 20m 被占
    obs[28] = 28.0 / 180.0
    obs[32] = 150.0 / 180.0
    obs[36] = 20.0 / 180.0
    obs[40] = 1.0

    raw = np.array([0.05, 0.25], dtype=np.float32)
    a_free, _ = apply_coach_command(obs, raw, coach_command=0)
    assert np.allclose(a_free, raw, atol=1e-6)  # 0 = 完全自主发挥，零外挂覆盖

    a_cautious, _ = apply_coach_command(obs, raw, coach_command=1)
    a_push, _ = apply_coach_command(obs, raw, coach_command=3)
    a_overtake, lbl_ot = apply_coach_command(obs, raw, coach_command=4)

    assert float(a_cautious[1]) < float(raw[1])
    assert float(a_push[1]) >= float(raw[1])
    assert float(a_overtake[0]) < float(raw[0]) - 0.15
    assert "左侧" in lbl_ot


def test_roster_auto_upgrades_legacy_48dim_weights_and_persists_records(tmp_path: Path) -> None:
    tags = derive_driving_tags(avg_speed_kmh=118.0, overtakes=4, collisions=0, reward_preset="weaver", cleared_count=6)
    assert "极速冲刺" in tags and "见缝就钻" in tags

    roster = DriverRoster(tmp_path, ROOT / DEFAULT_AI_WEIGHTS_REL)
    did = roster.active_id
    # 模拟旧版 48 维权重损坏/不兼容文件，重载时应自动无缝升级为 44 维 v2
    legacy_npz = roster.root / f"{did}.npz"
    np.savez_compressed(
        legacy_npz,
        W0=np.zeros((48, 32), dtype=np.float32),
        b0=np.zeros(32, dtype=np.float32),
        W1=np.zeros((32, 32), dtype=np.float32),
        b1=np.zeros(32, dtype=np.float32),
        W2=np.zeros((32, 2), dtype=np.float32),
        b2=np.zeros(2, dtype=np.float32),
    )

    reloaded = DriverRoster(tmp_path, ROOT / DEFAULT_AI_WEIGHTS_REL)
    pol = reloaded.load_policy(did)
    assert pol.W0.shape[0] == OBS_DIM

    cloned = reloaded.clone(did, "山道专家")
    assert cloned is not None and cloned.name == "山道专家"
    assert reloaded.rename(cloned.driver_id, "云岭之王") is not None
    assert reloaded.delete(cloned.driver_id) is True


def test_live_evolution_and_commit_and_inplace_dagger(tmp_path: Path) -> None:
    base = MLPPolicyRuntime.from_npz(ROOT / DEFAULT_AI_WEIGHTS_REL)
    evo = LiveEvolutionSession(
        driver_id="driver-01",
        driver_name="海岸一号",
        base_policy=base,
        challenge_id="ch_coast_apex",
        init_mode="continue",
        style_preset="racer",
        population=6,
        seed=42,
    )
    try:
        evo.set_speed_multiplier(4.0)
        for _ in range(180):
            evo.step_realtime(0.05)
            if evo.generation >= 3:
                break
        state = evo.hud_state()
        assert state["generation"] >= 2
        assert state["record_m"] > 80.0
        assert state["solver_issues"] == 0
        assert len(evo.gate_markers()) >= 1
        assert isinstance(evo.fleet_entries(), list)

        training = GameAITraining(tmp_path, ROOT / DEFAULT_AI_WEIGHTS_REL)
        did = training.roster.active_id
        res = training.commit_live_evolution_result(
            driver_id=did,
            weights=evo.best_weights_dict(),
            scenario_id=evo.scenario.id,
            surface_id=evo.surface.id,
            style_preset=evo.style_preset,
            hidden_dim=evo.hidden_dim,
            added_steps=evo._total_env_steps,
            best_distance_m=evo.record_distance_m,
            best_speed_kmh=evo.best_speed_kmh,
            best_collisions=evo.best_collisions,
            best_overtakes=evo.best_overtakes,
            challenge_id="ch_coast_apex",
            challenge_cleared=True,
            history_points=evo.history_points,
        )
        assert res["generation"] >= 2
        assert training.view()["challenge_cleared_count"] == 1

        rng = np.random.default_rng(7)
        obs_b = rng.normal(0.0, 0.2, size=(32, OBS_DIM)).astype(np.float32).tolist()
        act_b = np.tile(np.array([[0.15, 0.45]], dtype=np.float32), (32, 1)).tolist()
        ok, new_pol, msg = training.quick_inplace_dagger_fit(
            driver_id=did,
            scenario_id="coastal-corridor",
            surface_id="dry",
            obs_batch=obs_b,
            act_batch=act_b,
        )
        assert ok is True and new_pol is not None
        assert "已吸收" in msg
    finally:
        evo.close()


def test_same_world_grand_prix_and_1v1_rival_real_collision() -> None:
    params, mean, std = init_scratch_policy(32, np.random.default_rng(11))
    mlp = MLPPolicyRuntime(**params, obs_mean=mean, obs_std=std)
    entrants = [
        GrandPrixEntrant("e0", "", "规则大师", RuleBaselinePolicy(), style_preset="balanced", skin_idx=0, is_rule=True),
        GrandPrixEntrant("e1", "", "萌新测试", mlp, style_preset="racer", skin_idx=1, is_rule=False),
        GrandPrixEntrant("e2", "", "山道车手", RuleBaselinePolicy(cruise_speed_mps=32.0), style_preset="racer", skin_idx=2, is_rule=True),
    ]
    gp = GrandPrixSession(entrants=entrants, scenario_id="mountain-touge", race_distance_m=300.0, max_seconds=12.0, traffic=0)
    try:
        gp.speed_multiplier = 4.0
        for _ in range(60):
            gp.step_realtime(0.05)
        hud = gp.hud_state()
        assert len(hud["standings"]) == 3
        assert hud["solver_issues"] == 0
        assert len(gp.fleet_entries()) == 2  # 聚焦车由 SNAP 渲染，其余 2 车进 AIFLEET
        lbl = gp.cycle_focus()
        assert "跟拍" in lbl or "导播" in lbl
    finally:
        gp.close()

    # 1v1 真·同世界实体碰撞验证：玩家直线全油门追尾前方静止宿敌，双方在同一个 C++20 世界里触发真实刚体碰撞
    sim = FastGameSimulation(seed=53, track="endless", road_shape="hills", traffic_count=0, road_seed=53)
    try:
        rival = RivalDueller(
            sim=sim,
            driver_id="d1",
            name="静止靶车",
            policy=MLPPolicyRuntime(
                W0=np.zeros((OBS_DIM, 8), dtype=np.float32),
                b0=np.zeros(8, dtype=np.float32),
                W1=np.zeros((8, 8), dtype=np.float32),
                b1=np.zeros(8, dtype=np.float32),
                W2=np.zeros((8, 2), dtype=np.float32),
                b2=np.array([0.0, -1.0], dtype=np.float32),
            ),
            scenario_id="coastal-corridor",
            surface_id="dry",
        )
        # 将宿敌停在玩家正前方 8m 处验证同世界刚体碰撞
        s0 = float(sim._raw.road_s)
        sim.set_ai_racers([{"s": s0 + 8.0, "lateral": 0.0, "speed": 0.0, "active": 1}])
        for _ in range(180):
            rival.step_with_player(1.0 / 60.0)
            sim.step_fast_control(Control(steering=0.0, throttle=0.9, brake=0.0, direction=1), substeps=2)
            if int(sim._raw.collisions) > 0:
                rival.step_with_player(0.0)
                break
        assert int(sim._raw.collisions) > 0, "同世界 1v1 玩家与宿敌必须发生真实刚体碰撞"
        assert rival.collisions > 0
        assert rival.fleet_entry() is not None
        assert len(rival.hud_state(50.0)["standings"]) == 2
        rival.close()
    finally:
        sim.close()


def test_ue5_host_udp_loopback_for_arena_modes(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr("ue5_game_host.user_data", lambda: tmp_path)
    ue_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    ue_sock.bind(("127.0.0.1", 0))
    ue_sock.setblocking(False)
    ue_port = ue_sock.getsockname()[1]

    host = UE5GameHost(ue_port=ue_port, sim_port=0, disable_audio=True, map_id="coastal-corridor", run_mode="endless")
    try:
        def drain() -> list[str]:
            msgs: list[str] = []
            while True:
                try:
                    data, _ = ue_sock.recvfrom(65535)
                except BlockingIOError:
                    break
                msgs.extend(data.decode("utf-8", errors="ignore").splitlines())
            return msgs

        host.ue_connected = True
        # 1. 启动 3D 群车演化
        host._apply_command(1, {"op": "start_live_evolution", "challenge_id": "ch_first_curve", "population": 4})
        assert host._live_evo is not None
        host._live_evo.step_realtime(0.05)
        host._last_arena_pkt_t = 0.0
        host._send_snapshot()
        lines = drain()
        assert any(line.startswith("AIFLEET ") for line in lines)
        assert any(line.startswith("AIEVO {") for line in lines)
        assert any(line.startswith("AIMARK ") for line in lines)

        host._apply_command(2, {"op": "menu"})
        assert host._live_evo is None
        lines = drain()
        assert any(line == "AIEVO 0" for line in lines)

        # 2. 启动真同世界 6 车 AI 锦标赛
        host._apply_command(3, {"op": "start_ai_grand_prix", "scenario_id": "metro-interchange", "surface_id": "wet"})
        assert host._grand_prix is not None
        host._grand_prix.step_realtime(0.05)
        host._last_arena_pkt_t = 0.0
        host._send_snapshot()
        lines = drain()
        assert any(line.startswith("AIRACE {") for line in lines)
        assert any(line.startswith("AIFLEET ") for line in lines)

        host._apply_command(4, {"op": "menu"})
        assert host._grand_prix is None

        # 3. 启动真同世界 1v1 宿敌对决
        host._apply_command(5, {"op": "start_ai_rival_1v1", "scenario_id": "mountain-touge", "surface_id": "dry"})
        assert host._rival_dueller is not None
        assert host._rival_dueller.sim is host.session.simulation
        host._step_driving_ticks(0.05)
        host._last_arena_pkt_t = 0.0
        host._send_snapshot()
        lines = drain()
        assert any(line.startswith("AIRACE {") for line in lines)
        assert any(line.startswith("AIFLEET ") for line in lines)

        host._apply_command(6, {"op": "menu"})
        assert host._rival_dueller is None
    finally:
        host.close()
        ue_sock.close()
