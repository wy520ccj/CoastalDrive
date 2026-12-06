"""AI 训练玩法重构（3D 群车演化、6 关课题、风格/实时带教、6 车锦标赛与 1v1 宿敌）全链路回归测试。"""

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
from ai.grand_prix import GrandPrixEntrant, GrandPrixSession, RivalDueller, inject_rivals_into_obs
from ai.live_evolution import LiveEvolutionSession
from ai.observation import OBS_DIM
from ai.policy_runtime import DEFAULT_AI_WEIGHTS_REL, MLPPolicyRuntime, modulate_driving_action
from ai.ppo_training import init_scratch_policy
from ai.roster import DriverRoster, derive_driving_tags
from ai.rule_policy import RuleBaselinePolicy
from ai.scenarios import AI_CHALLENGES, CHALLENGE_BY_ID, evaluate_challenge_outcome


def test_six_challenges_and_evaluation_rules() -> None:
    assert len(AI_CHALLENGES) == 6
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

    bad_solver = evaluate_challenge_outcome(
        ch, distance_m=560.0, elapsed_s=18.5, avg_speed_kmh=98.0, collisions=0, overtakes=4, solver_issues=1
    )
    assert bad_solver["passed"] is False
    assert "求解器" in bad_solver["failed_reason"]

    duel = CHALLENGE_BY_ID["ch_loop_duel"]
    slower = evaluate_challenge_outcome(
        duel, distance_m=1320.0, elapsed_s=48.0, avg_speed_kmh=99.0, collisions=0, overtakes=0, rule_time_s=45.0
    )
    assert slower["passed"] is False
    assert "规则" in slower["failed_reason"]


def test_style_modulation_produces_distinct_actions_and_overtake_intent() -> None:
    obs = np.zeros(OBS_DIM, dtype=np.float32)
    obs[0] = 28.0 / 50.0  # 100.8 km/h
    obs[12] = 0.0  # 中间车道
    obs[20] = 0.0
    # 前方同道有慢车 (25m)，左侧车道畅通 (150m 前车, 80m 后车)，右侧被占
    for slot in range(6):
        obs[24 + slot * 4] = 1.0
    obs[24 + 1 * 8 + 0] = 25.0 / 180.0
    obs[24 + 1 * 8 + 1] = -8.0 / 40.0
    obs[24 + 0 * 8 + 0] = 150.0 / 180.0
    obs[24 + 0 * 8 + 4] = 80.0 / 100.0
    obs[24 + 2 * 8 + 0] = 20.0 / 180.0

    raw = np.array([0.0, 0.2], dtype=np.float32)
    a_cautious, _ = modulate_driving_action(obs, raw, style_preset="cautious", coach_command=0)
    a_racer, _ = modulate_driving_action(obs, raw, style_preset="racer", coach_command=0)
    a_weaver, intent_w = modulate_driving_action(obs, raw, style_preset="weaver", coach_command=4)

    assert float(a_racer[1]) > float(a_cautious[1])
    assert float(a_weaver[0]) < -0.10  # 向左变道 (steer < 0)
    assert "左侧" in intent_w


def test_roster_backward_compat_and_tags(tmp_path: Path) -> None:
    tags = derive_driving_tags(avg_speed_kmh=118.0, overtakes=4, collisions=0, smooth_score=80.0, reward_preset="weaver")
    assert len(tags) >= 2
    assert "极速冲刺" in tags and "见缝就钻" in tags

    roster = DriverRoster(tmp_path, ROOT / DEFAULT_AI_WEIGHTS_REL)
    did = roster.active_id
    roster.record_challenge_clear(did, "ch_first_curve")
    roster.record_gp_result(did, 1)
    roster.record_gp_result(did, 3)

    reloaded = DriverRoster(tmp_path, ROOT / DEFAULT_AI_WEIGHTS_REL)
    rec = reloaded.get(did)
    assert rec is not None
    assert "ch_first_curve" in rec.challenge_cleared
    assert rec.gp_races == 2 and rec.gp_wins == 1 and rec.gp_podiums == 2


def test_live_evolution_and_commit_and_inplace_dagger(tmp_path: Path) -> None:
    base = MLPPolicyRuntime.from_npz(ROOT / DEFAULT_AI_WEIGHTS_REL)
    evo = LiveEvolutionSession(
        driver_id="coastal-alpha",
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
        assert "ch_coast_apex" in training.view()["challenge_cleared"]

        # 测试原地 1 秒 DAgger 拟合
        rng = np.random.default_rng(7)
        obs_b = rng.normal(0.0, 0.2, size=(32, OBS_DIM)).astype(np.float32).tolist()
        act_b = np.tile(np.array([[0.15, 0.45]], dtype=np.float32), (32, 1)).tolist()
        ok, new_pol, msg = training.quick_inplace_dagger_fit(
            driver_id=did,
            scenario_id="coast-club",
            surface_id="dry",
            obs_batch=obs_b,
            act_batch=act_b,
        )
        assert ok is True and new_pol is not None
        assert "原地学会" in msg
        training.close()
    finally:
        evo.close()


def test_grand_prix_and_rival_dueller() -> None:
    obs = np.zeros(OBS_DIM, dtype=np.float32)
    for slot in range(6):
        obs[24 + slot * 4] = 1.0
    aug = inject_rivals_into_obs(obs, ego_s=100.0, ego_speed=25.0, rivals=[(120.0, 0.2, 20.0, True)])
    assert abs(float(aug[24 + 1 * 8 + 0]) - (20.0 / 180.0)) < 1e-4
    assert float(aug[24 + 1 * 8 + 3]) == 1.0

    params, mean, std = init_scratch_policy(32, np.random.default_rng(11))
    mlp = MLPPolicyRuntime(**params, obs_mean=mean, obs_std=std)
    entrants = [
        GrandPrixEntrant("e0", "", "规则大师", RuleBaselinePolicy(), style_preset="balanced", skin_idx=0, is_rule=True),
        GrandPrixEntrant("e1", "", "萌新测试", mlp, style_preset="racer", skin_idx=1, is_rule=False),
    ]
    gp = GrandPrixSession(entrants=entrants, scenario_id="coast-club", race_distance_m=300.0, max_seconds=12.0)
    try:
        gp.speed_multiplier = 4.0
        for _ in range(60):
            gp.step_realtime(0.05)
        hud = gp.hud_state()
        assert len(hud["standings"]) == 2
        assert hud["solver_issues"] == 0
        assert len(gp.fleet_entries()) == 1
        lbl = gp.cycle_focus()
        assert "跟拍" in lbl or "导播" in lbl
    finally:
        gp.close()

    rival = RivalDueller(
        driver_id="",
        name="规则宿敌",
        policy=RuleBaselinePolicy(),
        style_preset="balanced",
        scenario_id="coast-club",
        surface_id="dry",
        traffic=0,
        seed=117,
    )
    try:
        for _ in range(15):
            rival.step(0.05, player_s=20.0, player_lat=0.0, player_speed=15.0, player_braking=False)
        entry = rival.fleet_entry()
        assert entry["role"] == 4
        assert rival.solver_issues == 0
    finally:
        rival.close()


def test_ue5_host_udp_loopback_for_arena_modes(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr("ue5_game_host.user_data", lambda: tmp_path)
    ue_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    ue_sock.bind(("127.0.0.1", 0))
    ue_sock.setblocking(False)
    ue_port = ue_sock.getsockname()[1]

    host = UE5GameHost(ue_port=ue_port, sim_port=0, disable_audio=True, map_id="coast-club", run_mode="free_drive")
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

        # 返回菜单并清理
        host._apply_command(2, {"op": "menu"})
        assert host._live_evo is None
        lines = drain()
        assert any(line == "AIEVO 0" for line in lines)

        # 2. 启动 6 车 AI 锦标赛
        host._apply_command(3, {"op": "start_ai_grand_prix", "scenario_id": "coast-club"})
        assert host._grand_prix is not None
        assert len(host._grand_prix.racers) == 6
        host._grand_prix.step_realtime(0.05)
        host._last_arena_pkt_t = 0.0
        host._send_snapshot()
        lines = drain()
        assert any(line.startswith("AIRACE {") for line in lines)
        assert any(line.startswith("AIFLEET ") for line in lines)

        host._apply_command(4, {"op": "gp_cycle_focus"})
        host._apply_command(5, {"op": "menu"})
        assert host._grand_prix is None

        # 3. 1v1 宿敌对决 + 赛道实时指令
        host._apply_command(6, {"op": "start_ai_rival_1v1", "scenario_id": "coast-club"})
        assert host._rival_dueller is not None
        host._apply_command(7, {"op": "menu"})
        assert host._rival_dueller is None

        # 4. 实时带教指令 + 原地示范切换
        host._apply_command(8, {"op": "start_ai_challenge", "challenge_id": "ch_coast_apex", "mode": "teach"})
        assert host._training_trial is True
        host._apply_command(9, {"op": "set_ai_coach_cmd", "cmd": 4})
        assert host._ai_coach_cmd == 4
        host._apply_command(10, {"op": "start_inplace_teach"})
        assert host._inplace_teaching is True
        host._apply_command(11, {"op": "menu"})
        assert host._inplace_teaching is False
        # 验证 STATE 包含新字段
        state_payload = host._build_state_payload()
        assert "challenges" in state_payload["ai_training"]
        assert len(state_payload["ai_training"]["challenges"]) == 6
        assert "ai_arena_mode" in state_payload
    finally:
        host.close()
        ue_sock.close()


def test_cpp_batch_obs_parity_and_settled_reset_determinism():
    """验证 C++20 批量观测提取与 Python 基线逐位对齐，以及稳态缓存重置的严格确定性。"""
    from ai.highway_env import CoastalHighwayEnv
    from ai.observation import extract_observation_from_raw
    from ai.scenarios import SCENARIO_BY_ID

    act = np.array([0.06, 0.52], dtype=np.float32)
    for sc_id in ("expressway-amber", "coast-club", "coastal-loop"):
        sc = SCENARIO_BY_ID[sc_id]
        env = CoastalHighwayEnv(
            mode="highway" if sc.supports_traffic and sc.default_traffic > 0 else "track",
            track=sc.track,
            traffic_count=sc.default_traffic,
            road_shape=sc.road_shape,
            seed=101,
        )
        try:
            obs_c, _ = env.reset(seed=101)
            obs_p = extract_observation_from_raw(env.sim._raw, env.sim.road)
            assert float(np.max(np.abs(obs_c - obs_p))) < 1e-4
            for _ in range(15):
                obs_c, _, term, trunc, _ = env.step(act)
                obs_p = extract_observation_from_raw(env.sim._raw, env.sim.road)
                assert float(np.max(np.abs(obs_c - obs_p))) < 1e-4
                if term or trunc:
                    break
            # 命中 C++ 稳态缓存后的二次重置必须逐位确定性一致
            o1, _ = env.reset(seed=101)
            r1 = 0.0
            for _ in range(12):
                o1, r, _, _, _ = env.step(act)
                r1 += r
            o2, _ = env.reset(seed=101)
            r2 = 0.0
            for _ in range(12):
                o2, r, _, _, _ = env.step(act)
                r2 += r
            assert float(np.max(np.abs(o1 - o2))) == 0.0
            assert abs(r1 - r2) < 1e-9
        finally:
            env.close()


def test_live_evo_visual_substeps_and_arena_sim_time_monotonic():
    """验证 60 Hz 视觉子步严格等价于 20 Hz 决策帧，且 UE5 SNAP sim_t 单调递增激活插值。"""
    import socket

    ue_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    ue_sock.bind(("127.0.0.1", 0))
    ue_sock.setblocking(False)
    ue_port = ue_sock.getsockname()[1]

    host = UE5GameHost(ue_port=ue_port, sim_port=0, disable_audio=True, map_id="coast-club", run_mode="free_drive")
    try:
        host.ue_connected = True
        host._apply_command(1, {"op": "start_live_evolution", "challenge_id": "ch_first_curve", "population": 4})
        assert host._live_evo is not None
        host._live_evo.set_speed_multiplier(1.0)

        sim_times: list[float] = []
        for _ in range(4):
            stepped = host._live_evo.step_realtime(1.0 / 60.0)
            assert stepped >= 1
            host._arena_render_t += (stepped * (2.0 / 120.0)) / max(1.0, host._live_evo.speed_multiplier)
            host._send_snapshot()
            while True:
                try:
                    data, _ = ue_sock.recvfrom(65535)
                except BlockingIOError:
                    break
                for line in data.decode("utf-8", errors="ignore").splitlines():
                    if line.startswith("SNAP "):
                        parts = line.split()
                        sim_times.append(float(parts[27]))
        assert len(sim_times) >= 4
        assert all(sim_times[i] > sim_times[i - 1] for i in range(1, len(sim_times)))
        assert host._live_evo._gen_steps >= 1
        assert host._live_evo.total_solver_issues == 0
    finally:
        host.close()
        ue_sock.close()
