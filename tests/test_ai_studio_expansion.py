"""AI 训练工坊全链路回归测试：对抗交通、多场景/湿滑物理、奖励塑形、PPO/ES、车手名册、BC/DAgger、执照盲测、X-Ray 与试验台导出。"""

from __future__ import annotations

import json
from pathlib import Path
from time import monotonic, sleep

import numpy as np
import pytest

from ai.highway_env import CoastalHighwayEnv
from ai.lab_bridge import export_ai_vs_rule_lab_report
from ai.observation import OBS_DIM
from ai.policy_runtime import DEFAULT_AI_WEIGHTS_REL, MLPPolicyRuntime
from ai.ppo_training import bc_fit, init_scratch_policy, policy_action_mse
from ai.roster import DemoBufferStore, DriverRoster, run_license_exam
from ai.rule_policy import RuleBaselinePolicy
from ai.scenarios import (
    REWARD_PRESETS,
    SURFACE_BY_ID,
    TRAINING_SCENARIOS,
    RewardConfig,
)
from ai.xray import format_ai_xray_packet, record_reference_ghost_lap
from driver_assist import GAME_INPUT
from lab_records import load_record
from vehicle_designs import vehicle_design
from vehicle_state import FIXED_DT

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_adversarial_traffic_is_deterministic_and_physically_clean():
    def _run(scenario_mode: int) -> tuple[float, int, int, int]:
        env = CoastalHighwayEnv(
            mode="highway",
            track="endless",
            road_shape="hills",
            traffic_count=12,
            traffic_scenario=scenario_mode,
            traffic_intensity=0.9 if scenario_mode else 0.0,
            max_steps=160,
        )
        pol = RuleBaselinePolicy(allow_lane_changes=True)
        hazards_seen = 0
        brakes_seen = 0
        try:
            obs, _ = env.reset(seed=205)
            for _ in range(140):
                act, _ = pol.predict(obs)
                obs, _, term, trunc, info = env.step(act)
                raw = env.sim._raw
                for i in range(int(raw.traffic_count)):
                    if int(raw.traffic[i].hazards):
                        hazards_seen += 1
                    if int(raw.traffic[i].braking):
                        brakes_seen += 1
                if term or trunc:
                    break
            diag = info["solver_diagnostics"]
            assert diag["fail_count"] == 0
            assert diag["emergency_damped_count"] == 0
            return float(info["progress_m"]), int(info["collisions"]), hazards_seen, brakes_seen
        finally:
            env.close()

    run_a = _run(1)
    run_b = _run(1)
    assert run_a == run_b
    assert run_a[2] > 0 or run_a[3] > 0


def test_all_six_scenarios_and_reward_shaping_profiles():
    for sc in TRAINING_SCENARIOS:
        surf = SURFACE_BY_ID["wet"] if sc.id == "coastal-loop" else SURFACE_BY_ID["dry"]
        env = CoastalHighwayEnv(
            mode="highway" if sc.supports_traffic else "track",
            track=sc.track,
            road_shape=sc.road_shape,
            traffic_count=sc.default_traffic,
            asphalt_mu=surf.asphalt_mu,
            wind=surf.wind,
            traffic_scenario=sc.traffic_scenario,
            traffic_intensity=sc.traffic_intensity,
            target_distance_m=sc.target_distance_m,
            max_steps=80,
            reward_config=REWARD_PRESETS["racer"],
        )
        try:
            obs, _ = env.reset(seed=sc.validation_seeds[0])
            pol = RuleBaselinePolicy(allow_lane_changes=sc.supports_traffic)
            for _ in range(50):
                act, _ = pol.predict(obs)
                obs, rew, term, trunc, info = env.step(act)
                assert np.isfinite(rew)
                assert set(info["reward_terms"].keys()) == {"speed", "safety", "lane", "smooth", "overtake"}
                if term or trunc:
                    break
            assert info["progress_m"] > 5.0
            assert info["solver_diagnostics"]["emergency_damped_count"] == 0
        finally:
            env.close()

    # 不同奖励配置对同一轨迹给出明显不同的速度项权重
    env_fast = CoastalHighwayEnv(mode="track", road_shape="curves", reward_config=REWARD_PRESETS["racer"], max_steps=60)
    env_slow = CoastalHighwayEnv(mode="track", road_shape="curves", reward_config=REWARD_PRESETS["cautious"], max_steps=60)
    try:
        env_fast.reset(seed=10)
        env_slow.reset(seed=10)
        act = np.array([0.0, 0.7], dtype=np.float32)
        for _ in range(25):
            _, _, _, _, info_f = env_fast.step(act)
            _, _, _, _, info_s = env_slow.step(act)
        assert info_f["reward_terms"]["speed"] > info_s["reward_terms"]["speed"] * 1.5
    finally:
        env_fast.close()
        env_slow.close()


def test_bc_fit_decreases_loss_and_roster_crud_and_exam(tmp_path: Path):
    rng = np.random.default_rng(123)
    params, mean, std = init_scratch_policy(32, rng)
    obs_x = rng.normal(0.0, 0.5, (128, OBS_DIM)).astype(np.float32)
    act_y = np.tanh(obs_x[:, :2] * 0.8).astype(np.float32)
    loss_1 = bc_fit(params, mean, std, obs_x, act_y, rng, epochs=1, learning_rate=3e-3)
    loss_2 = bc_fit(params, mean, std, obs_x, act_y, rng, epochs=12, learning_rate=3e-3)
    assert loss_2 < loss_1

    # DemoBufferStore
    store = DemoBufferStore(tmp_path)
    assert store.counts() == (0, 0)
    assert store.append(obs_x[:20], act_y[:20], is_dagger=False) == 20
    assert store.append(obs_x[20:32], act_y[20:32], is_dagger=True) == 12
    assert store.counts() == (20, 12)
    obs_dag, _act_dag, w_dag = store.load(dagger_only=True)
    assert len(obs_dag) == 12
    assert float(np.mean(w_dag)) == pytest.approx(2.5)

    # DriverRoster CRUD + export
    weights_path = REPO_ROOT / DEFAULT_AI_WEIGHTS_REL
    roster = DriverRoster(tmp_path, weights_path)
    assert len(roster.list_summaries()) == 1
    cloned = roster.clone(new_name="山路分支")
    assert cloned is not None and cloned.name == "山路分支"
    assert len(roster.list_summaries()) == 2
    exported = roster.export_driver(cloned.driver_id, tmp_path / "exports")
    assert exported is not None and exported.is_file()
    loaded_pol = MLPPolicyRuntime.from_npz(exported)
    assert loaded_pol.W0.shape[0] == OBS_DIM
    assert roster.delete(cloned.driver_id) is True
    assert len(roster.list_summaries()) == 1

    # 5-scenario License Blind Exam
    cfg = vehicle_design("gr86-2022-premium-6mt").config
    report = run_license_exam(roster.load_policy(), cfg, GAME_INPUT, None, workers=3)
    assert len(report["items"]) == 5
    assert 0.0 <= report["overall_score"] <= 100.0
    assert report["tier"] in ("见习", "铜牌", "银牌", "金牌", "传奇")
    assert set(report["radar"].keys()) == {"speed", "safety", "smooth", "overtake", "wet_adapt"}


def test_xray_packet_ghost_trace_and_lab_report_export(tmp_path: Path):
    weights_path = REPO_ROOT / DEFAULT_AI_WEIGHTS_REL
    pol = MLPPolicyRuntime.from_npz(weights_path)
    cfg = vehicle_design("gr86-2022-premium-6mt").config

    # 1. X-Ray packet format
    obs = np.zeros(OBS_DIM, dtype=np.float32)
    obs[0] = 0.55
    obs[8] = 1.0
    pkt = format_ai_xray_packet(obs, np.array([0.12, 0.45], dtype=np.float32), "AI巡航", "暮金高速", RewardConfig(), 0.68, 12)
    assert pkt.startswith("AIXRAY 1 ")
    assert "AI巡航|暮金高速" in pkt
    assert "•" not in pkt

    # 2. Comparison Ghost Trace
    ghost = record_reference_ghost_lap(
        RuleBaselinePolicy(vehicle_config=cfg, allow_lane_changes=False),
        map_id="coast-club",
        track="endless",
        road_shape="coast-club",
        seed=17,
        traffic_count=0,
        asphalt_mu=0.68,
        wind=(4.5, 0.0, 0.0),
        traffic_scenario=0,
        traffic_intensity=0.0,
        vehicle_design_id="gr86-2022-premium-6mt",
        vehicle_config=cfg,
        input_config=GAME_INPUT,
        duration_s=5.0,
    )
    assert ghost is not None and ghost.frames >= 80
    pose = ghost.pose_at(2.0)
    assert pose is not None and pose.speed_mps > 5.0

    # 3. Lab 120 Hz AI vs Rule comparison export
    folder, report = export_ai_vs_rule_lab_report(
        tmp_path,
        policy=pol,
        driver_name="海岸一号",
        generation=3,
        scenario_id="expressway-amber",
        surface_id="wet",
        traffic=6,
        vehicle_design_id="gr86-2022-premium-6mt",
        vehicle_config=cfg,
        input_config=GAME_INPUT,
        duration_s=4.0,
    )
    assert (folder / "comparison.json").is_file()
    html_text = (folder / "report.html").read_text(encoding="utf-8")
    assert "•" not in html_text
    assert "AI 车手 vs 规则基线" in html_text
    assert report["ai_driver"]["ticks"] >= 100
    assert report["rule_baseline"]["ticks"] >= 100
    # 验证导出的 120 Hz 记录可直接被试验台 load_record 读取
    ai_lab_rec = load_record(Path(report["ai_telemetry_dir"]))
    rule_lab_rec = load_record(Path(report["rule_telemetry_dir"]))
    assert len(ai_lab_rec.samples) == report["ai_driver"]["ticks"]
    assert len(rule_lab_rec.samples) == report["rule_baseline"]["ticks"]
    # 验证 raw.sideslip（已为角度制）未被误乘 57.3 倍
    assert report["ai_driver"]["peak_sideslip_deg"] < 35.0
    assert report["rule_baseline"]["peak_sideslip_deg"] < 35.0


def test_observation_hills_grade_parity_and_roster_switch_trial(tmp_path: Path):
    """坡道上 extract_observation_from_raw 与 Snapshot 坡度特征应一致，且名册切车手后仍可试跑。"""
    from ai.game_training import GameAITraining
    from ai.observation import extract_observation_from_raw, extract_observation_from_snapshot
    from game_fast_backend import FastGameSimulation
    from vehicle_state import Control

    cfg = vehicle_design("gr86-2022-premium-6mt").config
    sim = FastGameSimulation(seed=200, track="endless", road_shape="hills", traffic_count=0, config=cfg)
    try:
        for _ in range(180):
            sim.step_fast_control(Control(steering=0.0, throttle=0.55, brake=0.0, direction=1), substeps=6)
        obs_raw = extract_observation_from_raw(sim._raw, sim.road)
        obs_snap = extract_observation_from_snapshot(sim.snapshot(), sim.road)
        assert abs(float(obs_raw[14]) - float(obs_snap[14])) < 0.05, f"坡度特征失配：{obs_raw[14]} vs {obs_snap[14]}"
    finally:
        sim.close()

    # 切车手后 _context 应清零，不阻碍已有记录车手试跑
    tr = GameAITraining(tmp_path, REPO_ROOT / DEFAULT_AI_WEIGHTS_REL)
    tr._context = (cfg, GAME_INPUT, None)
    rec = tr.roster.active_record()
    rec.best_distance_m = 420.0
    cloned = tr.clone_driver(rec.driver_id, "测试分支")
    assert cloned is not None
    assert tr.best_trial_spec((cfg, GAME_INPUT, None)) is not None


def test_ue5_host_ai_studio_full_protocol(tmp_path: Path, monkeypatch):
    import sys

    ue5_tools = str(REPO_ROOT / "tools" / "ue5")
    if ue5_tools not in sys.path:
        sys.path.insert(0, ue5_tools)
    import ue5_game_host as bridge

    monkeypatch.setattr(bridge, "user_data", lambda: tmp_path)
    host = bridge.UE5GameHost(
        ue_port=0,
        sim_port=0,
        disable_audio=True,
        map_id="expressway-amber",
        run_mode="endless",
        physics_backend="fast_cpp",
    )
    sent_packets: list[str] = []
    orig_send = host._send_bytes

    def _capture_send(data: bytes) -> bool:
        sent_packets.append(data.decode("utf-8", errors="ignore"))
        return orig_send(data)

    host._send_bytes = _capture_send
    host.ue_connected = True
    try:
        # 1. Start rich ES training on coast-club wet
        host._apply_command(1, {
            "op": "start_ai_training",
            "duration": 30,
            "traffic": 0,
            "rate": 1,
            "explore": 1,
            "hidden_dim": 32,
            "scenario_id": "coast-club",
            "surface_id": "wet",
            "algo": "es",
            "init_mode": "scratch",
            "reward_preset": "racer",
            "reward_weights": {"speed_weight": 1.6, "safety_weight": 1.2, "lane_weight": 0.2, "smooth_weight": 0.5, "overtake_weight": 1.0},
        })
        deadline = monotonic() + 15.0
        while monotonic() < deadline:
            v = host.ai_training.view()
            if v["updates"] >= 1 or v["status"] != "running":
                break
            sleep(0.1)
        host._apply_command(2, {"op": "stop_ai_training"})
        while host.ai_training.is_busy():
            sleep(0.05)
        v = host.ai_training.view()
        assert v["updates"] >= 1
        assert v["scenario_id"] == "coast-club"
        assert v["surface_id"] == "wet"
        assert v["algo"] == "es"
        assert len(v["speed_points"]) >= 2

        # 2. Clone & export driver
        host._apply_command(3, {"op": "clone_ai_driver", "name": "沿海克隆"})
        host._apply_command(4, {"op": "export_ai_driver"})
        assert "已导出车手权重" in host._training_trial_result["notice"]

        # 3. Start demo recording & capture frames
        host._apply_command(5, {"op": "start_demo_record", "scenario_id": "coast-club", "surface_id": "dry", "traffic": 0})
        assert host._demo_recording is True
        host.session.keyboard.press("w")
        for _ in range(120):
            host._step_driving_ticks(FIXED_DT)
            host._last_xray_t = 0.0
            host._send_snapshot()
        assert any(p.startswith("AIXRAY 2 ") for p in sent_packets)
        host._apply_command(6, {"op": "stop_demo_record"})
        assert host.ai_training.demos.counts()[0] >= 15

        # 4. Absorb DAgger / Demo samples
        host._apply_command(7, {"op": "absorb_dagger", "scenario_id": "coast-club", "surface_id": "dry"})
        while host.ai_training.is_busy():
            sleep(0.05)
        assert host.ai_training.view()["status"] == "completed"

        # 5. Live trial emits AIXRAY 1 + comparison GHOST 1
        sent_packets.clear()
        host._apply_command(8, {"op": "trial_ai_training", "scenario_id": "coast-club", "surface_id": "dry"})
        assert host._training_trial is True and host._ai_enabled is True
        assert host._active_ghost is not None
        for _ in range(24):
            host._step_driving_ticks(FIXED_DT)
            host._last_xray_t = 0.0
            host._send_snapshot()
        assert any(p.startswith("AIXRAY 1 ") for p in sent_packets)
        assert any(p.startswith("GHOST 1 ") for p in sent_packets)
        host._return_to_menu()

        # 6. Export Lab comparison report via host op
        host._apply_command(9, {"op": "export_ai_lab_report", "scenario_id": "expressway-amber", "surface_id": "dry", "traffic": 6})
        deadline = monotonic() + 10.0
        while host.ai_training.is_busy() and monotonic() < deadline:
            sleep(0.02)
        host._poll_ai_tasks()
        assert "report_dir" in host._training_trial_result
        assert host.ai_training.view()["duration"] == 30
        report_dir = Path(host._training_trial_result["report_dir"])
        assert (report_dir / "report.html").is_file()
        assert json.loads((report_dir / "comparison.json").read_text(encoding="utf-8"))["schema"] == "coastal-ai-lab-compare-v1"
    finally:
        host.close()


def test_ai_training_preserves_pretrained_and_prevents_stall_ranking(tmp_path: Path):
    """续训 96 维预训练车手不得静默回退为随机权重，跨维度切换应走蒸馏，且停滞不得战胜前进。"""
    from ai.game_training import GameAITraining, _rank

    # 1. _rank 必须拒绝“停在原地 1.7m”胜过“实跑 300m”
    stalled_score = {"solver": 0, "collisions": 0, "incidents": 1, "distance": 1.7, "speed_kmh": 0.9, "reward": -20.0}
    driving_score = {"solver": 0, "collisions": 1, "incidents": 0, "distance": 300.0, "speed_kmh": 55.0, "reward": 45.0}
    clean_score = {"solver": 0, "collisions": 0, "incidents": 0, "distance": 740.0, "speed_kmh": 89.0, "reward": 240.0}
    assert _rank(driving_score) > _rank(stalled_score)
    assert _rank(clean_score) > _rank(driving_score)

    cfg = vehicle_design("gr86-2022-premium-6mt").config
    ctx = (cfg, GAME_INPUT, None)
    tr = GameAITraining(tmp_path, REPO_ROOT / DEFAULT_AI_WEIGHTS_REL)

    # 2. 未训练前出厂车手“海岸一号”应默认 96 维且立即可试跑
    idle_v = tr.view()
    assert idle_v["hidden_dim"] == 96
    assert tr.best_trial_spec(ctx) is not None

    # 3. 续训 96 维时直接承接预训练实力（基线里程 >= 500m，0 碰撞）
    tr.start(
        30, 6, 1, ctx,
        scenario_id="expressway-amber", surface_id="dry", algo="ppo",
        hidden_dim=96, init_mode="continue", reward_preset="racer",
    )
    deadline = monotonic() + 15.0
    while monotonic() < deadline:
        v = tr.view()
        if v["updates"] >= 1 or v["status"] != "running":
            break
        sleep(0.1)
    tr.stop()
    while tr.is_busy():
        sleep(0.05)
    v96 = tr.view()
    assert v96["baseline_m"] is not None and v96["baseline_m"] >= 500.0
    assert v96["best_collisions"] == 0

    # 4. 从 96 维切换至 64 维续训时执行真实知识蒸馏，而非退回 20m 随机盲开
    tr2 = GameAITraining(tmp_path / "distill", REPO_ROOT / DEFAULT_AI_WEIGHTS_REL)
    tr2.start(
        30, 6, 1, ctx,
        scenario_id="expressway-amber", surface_id="dry", algo="ppo",
        hidden_dim=64, init_mode="continue", reward_preset="balanced",
    )
    deadline = monotonic() + 18.0
    while monotonic() < deadline:
        v = tr2.view()
        if v["baseline_m"] is not None or v["status"] != "running":
            break
        sleep(0.1)
    tr2.stop()
    while tr2.is_busy():
        sleep(0.05)
    v64 = tr2.view()
    assert v64["baseline_m"] is not None and v64["baseline_m"] >= 400.0

    # 5. 工坊状态持久化：重启 GameAITraining（模拟跨图 OpenLevel 返回）后曲线与参数完整保留
    tr.save_studio_prefs({
        "scenario_id": "coast-club",
        "surface_id": "wet",
        "algo": "es",
        "hidden_dim": 96,
        "duration": 180,
        "reward_preset": "racer",
        "reward_weights": REWARD_PRESETS["racer"].to_dict(),
    })
    reloaded = GameAITraining(tmp_path, REPO_ROOT / DEFAULT_AI_WEIGHTS_REL)
    rv = reloaded.view()
    assert rv["scenario_id"] == "coast-club"
    assert rv["surface_id"] == "wet"
    assert rv["algo"] == "es"
    assert rv["duration"] == 180
    assert rv["reward_preset"] == "racer"
    assert len(rv["points"]) >= 2
    assert rv["updates"] >= 1


def test_trial_driving_never_abruptly_kicks_and_t_key_restores_trained_ai(tmp_path: Path, monkeypatch):
    """试跑途中人工救车超过 6 秒后应自动入库而不强行踢回菜单，且按 T 应交还当前训练 AI。"""
    import sys

    ue5_tools = str(REPO_ROOT / "tools" / "ue5")
    if ue5_tools not in sys.path:
        sys.path.insert(0, ue5_tools)
    import ue5_game_host as bridge

    from session import Phase

    monkeypatch.setattr(bridge, "user_data", lambda: tmp_path)
    host = bridge.UE5GameHost(
        ue_port=0,
        sim_port=0,
        disable_audio=True,
        map_id="expressway-amber",
        run_mode="endless",
        physics_backend="fast_cpp",
    )
    host.ue_connected = True
    try:
        host._apply_command(1, {"op": "trial_ai_training", "scenario_id": "expressway-amber", "surface_id": "dry"})
        assert host._training_trial is True and host._ai_enabled is True
        assert host._trial_model is not None

        # 人工接管救车，跑满 6.5 秒（超过 6 秒自动入库窗口），绝不能被强行踢回菜单
        host._disable_ai()
        assert host._dagger_capturing is True
        host.session.keyboard.press("w")
        for _ in range(round(6.5 / FIXED_DT)):
            host.last_ctrl_time = bridge.time.perf_counter()
            host._step_driving_ticks(FIXED_DT)
        assert host.session.phase == Phase.DRIVING
        assert host._dagger_capturing is False
        assert host.ai_training.demos.counts()[1] >= 100

        # 按 T 应无缝交还给当前试跑的训练 AI（而非退回 rule）
        host._apply_command(2, {"op": "toggle_ai"})
        assert host._ai_enabled is True
        assert host._ai_policy_name == "trained"

        # 玩家主动返回工坊时正常退出并给出试跑总结
        host._return_to_menu()
        assert host.session.phase == Phase.MENU
        assert "试跑" in host._training_trial_result["notice"]
    finally:
        host.close()


def _checkpoint_inputs(seed: int = 9) -> dict:
    params, mean, std = init_scratch_policy(32, np.random.default_rng(seed))
    return {
        "weights": {**params, "obs_mean": mean, "obs_std": std}, "metadata": {}, "algo": "es",
        "hidden_dim": 32, "scenario_id": "coast-club", "surface_id": "wet", "reward_preset": "custom",
        "added_steps": 12, "best_distance_m": 250.0, "best_speed_kmh": 44.0,
        "best_collisions": 0, "best_overtakes": 0,
    }


def _validation_score(distance: float, *, collisions: int = 0) -> dict:
    return {
        "distance": distance, "speed_kmh": 45.0, "collisions": collisions, "incidents": 0,
        "solver": 0, "safety_pct": 100.0, "overtakes": 0, "reward": distance / 2,
    }


def test_studio_corruption_recovers_valid_records_and_default_weights(tmp_path):
    from ai.game_training import GameAITraining
    from ai.policy_runtime import save_mlp_weights

    default = REPO_ROOT / DEFAULT_AI_WEIGHTS_REL
    roster_root = tmp_path / "roster"
    custom = _checkpoint_inputs()["weights"]
    starter = save_mlp_weights(roster_root / "coastal-alpha.npz", custom)
    saved_bytes = starter.read_bytes()
    index = roster_root / "roster.json"
    index.write_text("{", encoding="utf-8")
    samples = DemoBufferStore(tmp_path).path
    samples.parent.mkdir()
    samples.write_bytes(b"PK\x03\x04partial")
    state = tmp_path / "studio_state.json"
    state.write_text("[", encoding="utf-8")

    original = GameAITraining(tmp_path, default)
    assert original.view()["driver_id"] == "coastal-alpha"
    assert original.demos.counts() == (0, 0)
    assert starter.read_bytes() == saved_bytes
    backup = index.with_suffix(".json.corrupt")
    assert backup.read_text(encoding="utf-8") == "{"
    index.write_text('{"drivers":null}', encoding="utf-8")
    recovered = GameAITraining(tmp_path, default)
    assert recovered.view()["driver_id"] == "coastal-alpha"
    assert starter.read_bytes() == saved_bytes
    assert backup.read_text(encoding="utf-8") == "{"

    clone = recovered.roster.clone(new_name=" 海岸|\x00\r\n" + "路" * 1000)
    assert clone is not None
    assert len(clone.name) <= 32 and len(clone.name.encode("utf-8")) <= 64
    assert "|" not in clone.name and "\n" not in clone.name and "\x00" not in clone.name
    payload = json.loads(index.read_text(encoding="utf-8"))
    payload["drivers"].insert(1, None)
    payload["drivers"].insert(1, {"driver_id": clone.driver_id, "generation": []})
    payload["drivers"][-1]["name"] = " A|B\x00\n "
    index.write_text(json.dumps(payload), encoding="utf-8")
    state.write_text(json.dumps({
        "driver_id": clone.driver_id, "duration": 180, "elapsed": None, "updates": {},
        "points": [4, "bad", None, "nan", 6], "failure_counts": {"offroad": "2", "bad": [], "null": None},
        "reward_preset": "custom", "reward_weights": {"speed_weight": 1.7, "lane_weight": {}},
    }), encoding="utf-8")
    loaded = GameAITraining(tmp_path, default)
    assert [r["name"] for r in loaded.roster.list_summaries()] == [clone.name, "AB"]
    view = loaded.view()
    assert view["duration"] == 180 and view["elapsed"] == 0 and view["updates"] == 0
    assert view["points"] == [4.0, 6.0] and view["failure_counts"] == {"offroad": 2}
    assert view["reward_preset"] == "custom" and view["reward_weights"]["speed_weight"] == 1.7


def test_checkpoint_rolls_back_on_write_failures_and_resets_license(tmp_path, monkeypatch):
    from ai import roster as roster_module

    roster = DriverRoster(tmp_path, REPO_ROOT / DEFAULT_AI_WEIGHTS_REL)
    starter = roster.active_id
    clone = roster.clone()
    assert clone is not None
    roster.update_license(clone.driver_id, {"overall_score": 89.0, "tier": "传奇", "radar": {"speed": 90}})
    before = roster.list_summaries()
    folder = roster.root
    old_files = {path.name: path.read_bytes() for path in folder.iterdir()}
    monkeypatch.setattr(roster_module, "MAX_ROSTER_DRIVERS", 2)

    def disk_error(*args, **kwargs):
        raise OSError("磁盘写入失败")

    for operation in ("save_mlp_weights", "_atomic_write_json"):
        with monkeypatch.context() as m:
            m.setattr(roster_module, operation, disk_error)
            for driver_id in (clone.driver_id, None):
                with pytest.raises(OSError, match="磁盘写入失败"):
                    roster.save_checkpoint(driver_id=driver_id, name="新车手", **_checkpoint_inputs())
                assert roster.active_id == clone.driver_id and roster.list_summaries() == before
                assert {path.name: path.read_bytes() for path in folder.iterdir()} == old_files

    trained = roster.save_checkpoint(driver_id=clone.driver_id, name=" 新|车\n" + "手" * 100, **_checkpoint_inputs())
    assert trained.license_tier == "未考" and trained.license_score == 0
    assert trained.radar == dict.fromkeys(("speed", "safety", "smooth", "overtake", "wet_adapt"), 0)
    assert len(trained.name.encode()) <= 64 and "|" not in trained.name
    loaded = DriverRoster(tmp_path, REPO_ROOT / DEFAULT_AI_WEIGHTS_REL)
    np.testing.assert_array_equal(loaded.load_policy().W0, _checkpoint_inputs()["weights"]["W0"])
    new = roster.save_checkpoint(driver_id=None, name=None, **_checkpoint_inputs())
    assert roster.active_id == new.driver_id and roster.get(starter) is None
    assert not (folder / f"{starter}.npz").exists()


@pytest.mark.parametrize("case", ["reject", "rank", "mse"])
def test_dagger_evaluates_all_trust_regions_and_preserves_history(tmp_path, monkeypatch, case):
    from ai import game_training as studio

    training = studio.GameAITraining(tmp_path, REPO_ROOT / DEFAULT_AI_WEIGHTS_REL)
    inputs = _checkpoint_inputs()
    for name in ("W0", "b0", "W1", "b1", "W2", "b2"):
        inputs["weights"][name].fill(0)
    rec = training.roster.save_checkpoint(driver_id=training.roster.active_id, name=None, **inputs)
    training.roster.update_license(rec.driver_id, {"overall_score": 80, "tier": "金牌", "radar": {"speed": 90}})
    training._license_report = {"overall_score": 80}
    model = training.roster.load_policy()
    training._best = model
    training._view.update(
        points=[240.0], updates=2, best_m=250.0, history_scenario_id="coast-club", history_surface_id="wet",
    )
    training.save_studio_prefs({"duration": 180, "reward_preset": "custom", "reward_weights": {"speed_weight": 1.6}})

    seeds = []

    class ReplayEnv:
        def reset(self, *, seed):
            seeds.append(seed)
            self.seed, self.step_no = seed, 0
            return np.full(OBS_DIM, seed, dtype=np.float32), {}

        def step(self, _):
            self.step_no += 1
            crashed = self.seed == 13 and self.step_no == 36
            return np.full(OBS_DIM, self.seed, dtype=np.float32), 0, crashed, self.step_no == 20 and self.seed != 13, {
                "termination_reason": "collision" if crashed else "",
            }

        def close(self):
            pass

    monkeypatch.setattr(training, "_build_env", lambda *_: ReplayEnv())
    if case == "reject":
        distances = [300.0, 280.0, 270.0]
        scores = [_validation_score(d, collisions=1) for d in distances]
    elif case == "rank":
        scores = [_validation_score(270.0), _validation_score(270.0), _validation_score(260.0)]
    else:
        scores = [_validation_score(235.0), _validation_score(242.0), _validation_score(241.0)]
    assessments = iter([_validation_score(250.0), *scores])
    monkeypatch.setattr(studio, "_assess", lambda *_: next(assessments))
    calls = []

    def fit(
        params, _mean, _std, obs, acts, _rng, *,
        learning_rate, epochs, batch_size, l2_anchor, anchor_params, sample_weights, **_,
    ):
        assert batch_size == len(obs)
        assert len(obs) == 54 and np.count_nonzero(obs[:, 0] == 13) == 6
        assert np.count_nonzero(obs[:, 0] == 29) == np.count_nonzero(obs[:, 0] == 47) == 20
        np.testing.assert_array_equal(sample_weights[:8], 3.0)
        np.testing.assert_array_equal(sample_weights[8:], 1.0)
        np.testing.assert_array_equal(acts[8:], 0.0)
        np.testing.assert_array_equal(params["b2"], anchor_params["b2"])
        calls.append((learning_rate, epochs, l2_anchor))
        params["b2"][:] = [0.02, 0.2, 0.4][len(calls) - 1]
        return 0.05

    monkeypatch.setattr(studio, "bc_fit", fit)
    training.demos.append(np.zeros((8, OBS_DIM)), np.full((8, 2), 0.5), is_dagger=True, scenario_id="coast-club")
    assert training.start_dagger_absorb((None, None, None))
    training._thread.join(3.0)
    view = training.view()
    assert (view["status"], view["duration"], view["reward_preset"]) == ("completed", 180, "custom")
    assert seeds == [13, 29, 47]
    assert calls == [(1.5e-4, 4, 0.08), (3.5e-4, 6, 0.03), (7.0e-4, 8, 0.01)]
    saved = training.roster.active_record()
    assert saved.algo == "es" and saved.reward_preset == "custom"
    notice = training.take_task_notice()
    assert notice["notice"] == view["advice"] and notice["toast"]
    assert training.take_task_notice() is None
    if case == "reject":
        assert training._best is model and saved is rec and rec.license_tier == "金牌"
        assert "保留原权重" in notice["notice"] and "300.0 m" in notice["notice"]
        np.testing.assert_array_equal(training.roster.load_policy().b2, model.b2)
        assert view["points"] == [240.0] and view["updates"] == 2
    else:
        distance = 270.0 if case == "rank" else 242.0
        assert training._license_report is None and saved.license_tier == "未考"
        assert saved.generation == rec.generation + 1
        np.testing.assert_allclose(training.roster.load_policy().b2, 0.2)
        assert "MSE 0.250→0.092" in notice["notice"]
        assert view["points"] == [240.0, 250.0, distance] and view["updates"] == 3
        assert view["best_m"] == saved.best_distance_m == max(250.0, distance)
        assert training._driver_trial_paths(rec.driver_id)[0].is_file()


def test_bc_anchor_limits_parameter_drift():
    rng = np.random.default_rng(17)
    original, mean, std = init_scratch_policy(32, rng)
    obs = rng.normal(size=(64, OBS_DIM)).astype(np.float32)
    act = np.full((64, 2), 0.6, dtype=np.float32)
    plain = {k: v.copy() for k, v in original.items()}
    anchored = {k: v.copy() for k, v in original.items()}
    explicit = {k: v.copy() for k, v in original.items()}
    bc_fit(plain, mean, std, obs, act, np.random.default_rng(29), epochs=10)
    bc_fit(anchored, mean, std, obs, act, np.random.default_rng(29), epochs=10, l2_anchor=4.0)
    bc_fit(explicit, mean, std, obs, act, np.random.default_rng(29), epochs=10, l2_anchor=4.0, anchor_params=original)
    for key, value in anchored.items():
        np.testing.assert_array_equal(value, explicit[key])
    assert sum(np.linalg.norm(anchored[k] - v) for k, v in original.items()) < sum(
        np.linalg.norm(plain[k] - v) for k, v in original.items()
    )
    assert policy_action_mse(anchored, mean, std, obs, act) < policy_action_mse(original, mean, std, obs, act)


def test_scenario_samples_keep_legacy_data_and_prioritize_recent_matching_frames(tmp_path):
    store = DemoBufferStore(tmp_path)
    store.path.parent.mkdir()
    old_obs = np.repeat(np.arange(4, dtype=np.float32)[:, None], OBS_DIM, axis=1)
    old_act = np.array([[0.1, 0.2], [0.3, 0.4], [0.0, 0.0], [0.0, 0.0]], dtype=np.float32)
    np.savez(store.path, obs=old_obs, act=old_act, weights=np.ones(4), is_dagger=[0, 1, 1, 0])
    obs, acts, _ = store.load()
    np.testing.assert_array_equal(obs, old_obs)
    np.testing.assert_array_equal(acts, old_act)
    store.append(np.full((1, OBS_DIM), 4.0), [[0.1, 0.2]], scenario_id="coast-club")
    store.append(np.full((1, OBS_DIM), 5.0), [[0.1, 0.2]], is_dagger=True, scenario_id="coast-club")
    store.append(np.full((1, OBS_DIM), 6.0), [[0.1, 0.2]], is_dagger=True, scenario_id="ridge-club")
    with np.load(store.path, allow_pickle=False) as saved:
        assert saved["scenario_ids"].tolist() == ["", "", "", "", "coast-club", "coast-club", "ridge-club"]
        assert saved["timestamps"].dtype == np.float64
        assert list(saved["timestamps"][:4]) == [0.0] * 4
        assert np.all(saved["timestamps"][4:] > 0)
    obs, _, weights = store.load_for_scenario("coast-club", max_samples=4)
    np.testing.assert_array_equal(obs[:, 0], [5, 4, 3, 1])
    np.testing.assert_allclose(weights, [3.0, 1.8, 0.8, 2.0])
    assert store.counts() == (3, 4)
    counts_by_sc = store.usable_counts_by_scenario(("coast-club", "ridge-club", "expressway-amber"), max_samples=4)
    assert counts_by_sc == {"coast-club": 4, "ridge-club": 4, "expressway-amber": 3}
    for sc_id, expected_n in counts_by_sc.items():
        assert len(store.load_for_scenario(sc_id, max_samples=4)[0]) == expected_n


def test_per_driver_history_migrates_switches_clones_and_deletes(tmp_path):
    from ai.game_training import GameAITraining

    default = REPO_ROOT / DEFAULT_AI_WEIGHTS_REL
    training = GameAITraining(tmp_path, default)
    rec = training.roster.save_checkpoint(driver_id=training.roster.active_id, name="甲", **_checkpoint_inputs())
    report = {"tier": "金牌", "overall_score": 80.04, "radar": {"speed": 70}}
    training.roster.update_license(rec.driver_id, report)
    legacy_state = {
        "driver_id": rec.driver_id, "scenario_id": "coast-club", "surface_id": "wet", "traffic": 0,
        "points": [200, 250], "speed_points": [39, 44], "safety_points": [50, 100], "reward_points": [60, 80],
        "baseline_m": 200, "best_m": 250, "best_speed_kmh": 44, "updates": 3, "total_env_steps": 21,
        "failure_counts": {"stalled": 2}, "license_report": report, "duration": 180, "status": "completed",
    }
    (tmp_path / "studio_state.json").write_text(json.dumps(legacy_state), encoding="utf-8")
    training = GameAITraining(tmp_path, default)
    state_path = training._driver_state_path(rec.driver_id)
    assert state_path.is_file()
    clone = training.clone_driver(name="乙")
    assert clone is not None and clone["driver_id"] != rec.driver_id
    for key in ("points", "speed_points", "safety_points", "reward_points", "updates", "total_env_steps",
                "failure_counts", "baseline_m", "best_m", "license_report"):
        assert training.view()[key] == legacy_state[key]
    assert training.view()["scenario_records"]["coast-club/wet"]["best_m"] == 250
    training.save_studio_prefs({"scenario_id": "ridge-club", "surface_id": "dry", "traffic": 12})
    assert training.select_driver(rec.driver_id) is not None
    assert training.view()["scenario_id"] == "coast-club"
    assert training.view()["traffic"] == 0 and training.view()["license_report"] == report
    restored = GameAITraining(tmp_path, default)
    assert restored.view()["points"] == [200.0, 250.0]
    assert restored.view()["updates"] == 3 and restored.view()["failure_counts"] == {"stalled": 2}
    assert restored.select_driver(clone["driver_id"]) is not None
    assert restored.view()["scenario_id"] == "ridge-club" and restored.view()["traffic"] == 12
    assert restored.delete_driver(clone["driver_id"])
    assert not restored._driver_state_path(clone["driver_id"]).exists()
    assert restored.view()["best_m"] == 250.0


def test_continue_accumulates_evaluations_and_books_partial_non_checkpoint_steps(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from ai import game_training as studio

    training = studio.GameAITraining(tmp_path, REPO_ROOT / DEFAULT_AI_WEIGHTS_REL)
    monkeypatch.setattr(training, "_build_env", lambda *_: SimpleNamespace(
        reset=lambda **_: (np.zeros(OBS_DIM, dtype=np.float32), {}), close=lambda: None,
    ))

    for scores, rollouts in (
        ([100, 90, 150], [(True, {"offroad": 1}, 10), (True, {"collision": 1}, 20), (False, {}, 7)]),
        ([140, 130], [(True, {"offroad": 2}, 25), (False, {"stalled": 1}, 11)]),
    ):
        assessments, batches = iter(scores), iter(rollouts)
        monkeypatch.setattr(
            studio, "_assess_parallel", lambda *_a, progress=assessments, **_kw: _validation_score(next(progress)),
        )

        def update(*_a, outcomes=batches, **_kw):
            result = next(outcomes)
            if not result[0]:
                training.stop()
            return result

        monkeypatch.setattr(studio.ESUpdates, "update_parallel", update)
        assert training.start(
            30, 6, 1, (None, None, None), algo="es", hidden_dim=training.roster.active_record().hidden_dim,
        )
        training._thread.join(3.0)
        assert training.view()["status"] == "stopped"

    driver = training.roster.active_record()
    view = training.view()
    assert view["points"] == [100, 90, 150, 140, 130]
    assert view["baseline_m"] == 100 and view["best_m"] == driver.best_distance_m == 150
    assert driver.generation == 2 and view["updates"] == 3
    assert view["total_env_steps"] == driver.total_steps == 73
    assert view["failure_counts"] == {"offroad": 3, "collision": 1, "stalled": 1}
    restored = studio.GameAITraining(tmp_path, REPO_ROOT / DEFAULT_AI_WEIGHTS_REL)
    assert restored.view()["points"] == view["points"]
    assert restored.view()["total_env_steps"] == restored.roster.active_record().total_steps == 73


def test_new_drivers_get_unique_names_and_preserve_previous_state(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from ai import game_training as studio

    training = studio.GameAITraining(tmp_path, REPO_ROOT / DEFAULT_AI_WEIGHTS_REL)
    starter = training.roster.active_id
    training._view["points"] = [680]
    monkeypatch.setattr(training, "_build_env", lambda *_: SimpleNamespace(
        reset=lambda **_: (np.zeros(OBS_DIM, dtype=np.float32), {}), close=lambda: None,
    ))
    monkeypatch.setattr(studio, "_assess_parallel", lambda *_a, **_kw: _validation_score(150))
    monkeypatch.setattr(studio.ESUpdates, "update_parallel", lambda *_a, **_kw: (False, {}, 12))
    records = []
    for _ in range(2):
        assert training.start(
            30, 0, 1, (None, None, None), scenario_id="coast-club", algo="es", init_mode="scratch",
        )
        training._thread.join(3.0)
        records.append(training.roster.active_record())
    first, second = records
    assert first.driver_id != second.driver_id
    assert second.name == first.name + " #2"
    assert first.total_steps == second.total_steps == 12
    assert training.select_driver(starter)
    assert training.view()["points"] == [680]


@pytest.mark.parametrize("cancel_promotion", [False, True])
def test_curriculum_commits_only_after_next_stage_baseline(tmp_path, monkeypatch, cancel_promotion):
    from threading import Event
    from types import SimpleNamespace

    from ai import game_training as studio

    training = studio.GameAITraining(tmp_path, REPO_ROOT / DEFAULT_AI_WEIGHTS_REL)
    baseline_entered, release_baseline = Event(), Event()
    first, second = studio.CURRICULUM_STAGES[:2]
    monkeypatch.setattr(training, "_build_env", lambda *_: SimpleNamespace(
        reset=lambda **_: (np.zeros(OBS_DIM), {}), close=lambda: None,
    ))
    monkeypatch.setattr(studio.ESUpdates, "update_parallel", lambda *_args, **_kwargs: (True, {}, 12))
    assessments = 0

    def assess(*_args, **_kwargs):
        nonlocal assessments
        assessments += 1
        if assessments == 1:
            baseline_entered.set()
            assert release_baseline.wait(3.0)
            return _validation_score(first.promote_distance_m)
        if assessments == 2:
            return _validation_score(200.0)
        if assessments == 3:
            assert training.view()["curriculum_stage"] == 0
            assert training._active_trial_cfg["traffic"] == first.traffic
            if cancel_promotion:
                training.stop()
            return _validation_score(120.0)
        training.stop()
        return None

    monkeypatch.setattr(studio, "_assess_parallel", assess)
    assert training.start(
        30, 18, 1, (None, None, None), curriculum=True, scenario_id="ridge-club", surface_id="storm",
        algo="es", init_mode="scratch", reward_preset="custom", reward_weights={"speed_weight": 1.6},
    )
    try:
        assert baseline_entered.wait(3.0)
        for cfg in (training.view(), training._active_trial_cfg):
            assert (cfg["scenario_id"], cfg["surface_id"], cfg["traffic"]) == (first.scenario_id, first.surface_id, first.traffic)
            assert cfg["scenario_name"] and cfg["surface_name"]
    finally:
        release_baseline.set()
        training._thread.join(3.0)
    assert not training.is_busy()
    view = training.view()
    assert view["reward_preset"] == "custom" and view["reward_weights"]["speed_weight"] == 1.6
    stage = first if cancel_promotion else second
    assert view["curriculum_stage"] == stage.index and view["traffic"] == stage.traffic
    if cancel_promotion:
        assert view["points"] == [first.promote_distance_m, 200.0]
    else:
        assert view["baseline_m"] == view["best_m"] == 120.0
        assert view["points"] == [120.0] and view["reward_points"] == [60.0]
    saved = json.loads((tmp_path / "studio_state.json").read_text(encoding="utf-8"))
    assert saved["curriculum_stage"] == stage.index and saved["points"] == view["points"]


def test_stop_license_exam_before_issuing_license(tmp_path, monkeypatch):
    from threading import Event

    from ai import roster as roster_module
    from ai.game_training import GameAITraining

    training = GameAITraining(tmp_path, REPO_ROOT / DEFAULT_AI_WEIGHTS_REL)
    training.save_studio_prefs({"duration": 180})
    started, release = Event(), Event()

    class ExamEnv:
        def __init__(self, **_kwargs):
            pass

        def reset(self, *, seed):
            return np.zeros(OBS_DIM), {}

        def step(self, _):
            started.set()
            assert release.wait(3.0)
            return np.zeros(OBS_DIM), 0, False, False, {"speed_kmh": 0.0}

        def close(self):
            pass

    monkeypatch.setattr(roster_module, "CoastalHighwayEnv", ExamEnv)
    before = training.roster.index_path.read_bytes()
    assert training.start_license_exam((None, None, None))
    try:
        assert started.wait(3.0)
        assert training.view()["duration"] == 12
        training.stop()
    finally:
        release.set()
        training._thread.join(3.0)
    assert training.view()["status"] == "stopped"
    assert training.view()["duration"] == 180
    assert training.view()["license_report"] is None and training.roster.index_path.read_bytes() == before


@pytest.mark.parametrize("fail", [False, True])
def test_license_notice_and_report_for_inactive_driver(tmp_path, monkeypatch, fail):
    from ai import game_training as studio

    default = REPO_ROOT / DEFAULT_AI_WEIGHTS_REL
    training = studio.GameAITraining(tmp_path, default)
    starter = training.roster.active_id
    clone = training.clone_driver()
    report = {"tier": "金牌", "overall_score": 80.0, "radar": {"speed": 70}, "passed_count": 4, "total_count": 5}

    def exam(*_a, **_kw):
        if fail:
            raise RuntimeError("盲测失败")
        return report

    monkeypatch.setattr(studio, "run_license_exam", exam)
    assert training.start_license_exam((None, None, None), driver_id=starter)
    training._thread.join(3.0)
    assert training.roster.active_id == clone["driver_id"]
    assert training.view()["license_report"] is None
    notice = training.take_task_notice()
    assert "失败" in notice["toast"] if fail else "金牌" in notice["toast"]
    assert training.select_driver(starter)
    assert training.view()["license_report"] == (None if fail else report)


def test_trial_uses_view_preferences_and_recovers_models_after_restart_or_early_stop(tmp_path):
    from ai.game_training import GameAITraining

    default = REPO_ROOT / DEFAULT_AI_WEIGHTS_REL
    training = GameAITraining(tmp_path, default)
    context = (None, None, None)
    training._context = context
    training._view["status"] = "stopped"
    training.save_studio_prefs({
        "scenario_id": "adversarial-amber", "surface_id": "wet", "traffic": 12,
        "reward_preset": "custom", "reward_weights": {"speed_weight": 1.8},
    })
    initial = training.best_trial_spec(context)
    np.testing.assert_array_equal(initial["model"].W0, training.roster.load_policy().W0)
    training._baseline_model = initial["model"]
    candidate = MLPPolicyRuntime(**_checkpoint_inputs()["weights"])
    training._publish(candidate, _validation_score(205.0), {}, 0, "wet", initial=True)

    new_host = GameAITraining(tmp_path, default)
    spec = new_host.best_trial_spec(context)
    assert (spec["scenario_id"], spec["surface_id"], spec["traffic"]) == ("adversarial-amber", "wet", 12)
    assert spec["reward_config"].speed_weight == 1.8
    np.testing.assert_array_equal(spec["model"].W0, candidate.W0)
    np.testing.assert_array_equal(spec["baseline_model"].W0, initial["model"].W0)
    assert new_host.clone_driver() is not None
    spec = new_host.best_trial_spec(context)
    assert spec["baseline_model"] is None
    np.testing.assert_array_equal(spec["model"].W0, initial["model"].W0)


class _TrainingRollout:
    def __init__(self, reasons=()):
        self.reasons = reasons
        self.step_no = 0

    def reset(self, *, seed):
        del seed
        return np.zeros(OBS_DIM, dtype=np.float32), {}

    def step(self, action):
        del action
        self.step_no += 1
        step = self.step_no
        reason = self.reasons[(step - 1) % len(self.reasons)] if self.reasons else ""
        obs = np.zeros(OBS_DIM, dtype=np.float32)
        obs[0] = (step % 5) / 2.0
        return obs, float(step % 7), reason == "collision", reason == "time_limit", {"termination_reason": reason}


@pytest.mark.parametrize("parallel", [False, True])
def test_ppo_first_actor_update_uses_warmed_value_estimates(monkeypatch, parallel):
    from itertools import count

    from ai import ppo_training as ppo

    def actor_gradient(warmed):
        rng = np.random.default_rng(18)
        policy, mean, std = init_scratch_policy(32, rng)
        trainer = ppo.PPOUpdates(policy, mean, std, rng, learning_rate=1e-3, ppo_epochs=1)
        for param in trainer.value_net.values():
            param.fill(0.0)

        def warm(*_args, **_kwargs):
            if warmed:
                for key in ("W0", "W1", "W2"):
                    trainer.value_net[key][0, 0] = 1.0

        monkeypatch.setattr(trainer, "_fit_value_epochs", warm)
        grads = []
        monkeypatch.setattr(trainer.opt_pi, "step", lambda _p, g, **_kw: grads.append(g["b2"].copy()))
        env = _TrainingRollout(("", "time_limit", "", "collision"))
        obs = env.reset(seed=0)[0]
        if parallel:
            trainer.update_parallel([env, _TrainingRollout()], [obs, obs], [0, 1], 512)
        else:
            trainer.update(env, obs, count(), 32)
        assert grads
        return grads[0]

    assert not np.allclose(actor_gradient(False), actor_gradient(True))


def test_ppo_exploration_pulse_spans_successful_updates(monkeypatch):
    from itertools import count

    from ai.ppo_training import PPOUpdates

    rng = np.random.default_rng(5)
    policy, mean, std = init_scratch_policy(32, rng)
    trainer = PPOUpdates(
        policy, mean, std, rng, learning_rate=1e-3, ppo_epochs=1,
        action_std=(0.1, 0.1), min_action_std=(0.04, 0.04), anneal_updates=8,
    )
    monkeypatch.setattr(trainer, "_fit_value_epochs", lambda *_: None)
    env = _TrainingRollout()
    obs = env.reset(seed=0)[0]
    trainer.pulse_exploration()
    pulse = trainer.action_std.copy()
    assert pulse[0] == pytest.approx(0.125)
    for _ in range(3):
        obs, _ = trainer.update(env, obs, count(), 32)
        np.testing.assert_array_equal(trainer.action_std, pulse)
    trainer.update(env, obs, count(), 32)
    np.testing.assert_allclose(trainer.action_std, (0.07, 0.07), atol=1e-6)


def test_es_tied_scores_do_not_drift_or_report_fake_timeouts(monkeypatch):
    from ai.ppo_training import WEIGHT_NAMES, ESUpdates

    rng = np.random.default_rng(91)
    params, mean, std = init_scratch_policy(32, rng)
    trainer = ESUpdates(params, mean, std, rng, population=4, weight_decay=0.0)
    score, reason, steps = trainer._rollout_candidate(_TrainingRollout(), params, 3, 2, lambda: False)
    assert (score, reason, steps) == (3.0, "", 2)
    assert trainer._rollout_candidate(_TrainingRollout(("time_limit",)), params, 3, 2, lambda: False)[1] == "time_limit"

    def update(scores):
        returns = iter(scores)
        monkeypatch.setattr(trainer, "_rollout_candidate", lambda *_: (next(returns), "", 2))
        assert trainer.update_parallel([None], 2, 7) == (True, {}, 8)

    before = {k: v.copy() for k, v in params.items()}
    update((1.0, 1.0, 2.0, 2.0))
    for key in WEIGHT_NAMES:
        np.testing.assert_array_equal(params[key], before[key])
    update((1.0, 2.0, 3.0, 4.0))
    assert not np.array_equal(params["W0"], before["W0"])
    before = {k: v.copy() for k, v in params.items()}
    update((1.0, 1.0, 1.0, 1.0))
    assert trainer.last_best_candidate is None
    for key in WEIGHT_NAMES:
        np.testing.assert_array_equal(params[key], before[key])


def test_blind_exam_seeds_do_not_overlap_training_validation():
    from ai.game_training import VALIDATION_SEEDS
    from ai.scenarios import LICENSE_EXAM_SUITE

    validation = set(VALIDATION_SEEDS).union(*(sc.validation_seeds for sc in TRAINING_SCENARIOS))
    assert validation.isdisjoint(seed for item in LICENSE_EXAM_SUITE for seed in item.seeds)
    items = {item.id: item for item in LICENSE_EXAM_SUITE}
    assert items["coast_s"].seeds == (217,) and items["coast_s"].surface_id == "wet"
    assert items["ridge_hairpin"].seeds == (219,)


def test_xray_stationary_reward_matches_training():
    from ai.xray import compute_xray_metrics

    with_env = CoastalHighwayEnv(mode="track", traffic_count=0)
    try:
        with_env.reset(seed=15)
        act = np.zeros(2, dtype=np.float32)
        obs, _, _, _, info = with_env.step(act)
        metrics = compute_xray_metrics(obs, act, RewardConfig(), 1.0, has_traffic=False)
        assert metrics["speed_kmh"] < 3.0
        assert metrics["r_safety"] == info["reward_terms"]["safety"] == 0
        assert metrics["r_lane"] == pytest.approx(info["reward_terms"]["lane"])
        assert metrics["r_lane"] <= 0 and metrics["r_smooth"] == info["reward_terms"]["smooth"]
        obs[2] = 0.5
        assert compute_xray_metrics(obs, act, RewardConfig(), 1.0)["r_smooth"] == pytest.approx(-0.008 * (6.0 - 4.5) ** 2)
    finally:
        with_env.close()


def test_demo_clear_supports_per_scenario_and_full_clear(tmp_path):
    store = DemoBufferStore(tmp_path / "demos" / "samples.npz")
    store.append(np.full((2, OBS_DIM), 1.0), [[0.1, 0.2], [0.2, 0.3]], is_dagger=False, scenario_id="")
    store.append(np.full((3, OBS_DIM), 2.0), [[0.1, 0.3]] * 3, is_dagger=True, scenario_id="coast-club")
    store.append(np.full((2, OBS_DIM), 3.0), [[-0.2, 0.4]] * 2, is_dagger=False, scenario_id="ridge-club")
    assert store.counts() == (4, 3)

    removed_coast = store.clear(scenario_id="coast-club")
    assert removed_coast == 3
    assert store.counts() == (4, 0)
    assert store.usable_counts_by_scenario(("coast-club", "ridge-club")) == {"coast-club": 2, "ridge-club": 4}
    assert store.clear(scenario_id="coast-club") == 0

    removed_all = store.clear()
    assert removed_all == 4
    assert store.counts() == (0, 0)
    assert not store.path.exists()


def test_legacy_duplicate_driver_names_are_disambiguated_on_load(tmp_path):
    default = REPO_ROOT / DEFAULT_AI_WEIGHTS_REL
    roster_dir = tmp_path / "roster"
    roster_dir.mkdir(parents=True)
    for did in ("drv-a", "drv-b", "drv-c"):
        (roster_dir / f"{did}.npz").write_bytes(default.read_bytes())
    (roster_dir / "roster.json").write_text(
        json.dumps(
            {
                "active_id": "drv-c",
                "drivers": [
                    {"driver_id": "drv-a", "name": "沿海 S 弯·新星", "updated_at": 100.0},
                    {"driver_id": "drv-b", "name": "沿海 S 弯·新星", "updated_at": 200.0},
                    {"driver_id": "drv-c", "name": "沿海 S 弯·新星", "updated_at": 300.0},
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    roster = DriverRoster(tmp_path, default)
    names = {r["driver_id"]: r["name"] for r in roster.list_summaries()}
    assert names == {
        "drv-a": "沿海 S 弯·新星",
        "drv-b": "沿海 S 弯·新星 #2",
        "drv-c": "沿海 S 弯·新星 #3",
    }
    reloaded = DriverRoster(tmp_path, default)
    assert {r["driver_id"]: r["name"] for r in reloaded.list_summaries()} == names


def test_continue_bc_warmup_is_anchored_and_never_regresses_policy(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from ai import game_training as studio

    training = studio.GameAITraining(tmp_path, REPO_ROOT / DEFAULT_AI_WEIGHTS_REL)
    # 故意注入一批极端错误示范（全左打死 + 全刹停），验证 continue 模式开启 BC 预热时不会破坏既有策略
    bad_obs = np.zeros((16, OBS_DIM), dtype=np.float32)
    bad_act = np.tile(np.array([-1.0, -1.0], dtype=np.float32), (16, 1))
    training.record_demo_samples(bad_obs, bad_act, is_dagger=True, scenario_id="expressway-amber")

    monkeypatch.setattr(training, "_build_env", lambda *_: SimpleNamespace(
        reset=lambda **_: (np.zeros(OBS_DIM, dtype=np.float32), {}), close=lambda: None,
    ))
    monkeypatch.setattr(studio, "_collect_safe_replay", lambda *_a, **_kw: ([], []))
    scores = iter([_validation_score(680.0), _validation_score(320.0)])
    monkeypatch.setattr(studio, "_assess_parallel", lambda *_a, **_kw: next(scores))
    captured_w2 = []

    def stop_on_first_update(self, *_a, **_kw):
        captured_w2.append(self.policy["W2"].copy())
        training.stop()
        return False, {}, 0

    monkeypatch.setattr(studio.ESUpdates, "update_parallel", stop_on_first_update)
    before_w2 = training.roster.load_policy().W2.copy()
    assert training.start(
        30, 6, 1, (None, None, None),
        scenario_id="expressway-amber", algo="es", hidden_dim=training.roster.active_record().hidden_dim,
        init_mode="continue", use_demos=True,
    )
    training._thread.join(5.0)
    assert len(captured_w2) == 1
    np.testing.assert_array_equal(captured_w2[0], before_w2)


def test_missing_driver_weights_raise_instead_of_fallback_and_bc_warmup_commits(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from ai import game_training as studio

    roster = DriverRoster(tmp_path / "missing", REPO_ROOT / DEFAULT_AI_WEIGHTS_REL)
    active = roster.active_record()
    roster._weights_path(active.driver_id).unlink()
    with pytest.raises(FileNotFoundError):
        roster.load_policy(active.driver_id)

    # BC 预热若超过基线，必须立即提交检查点并同步发布到试跑/名册，不留旧权重
    training = studio.GameAITraining(tmp_path / "bc_commit", REPO_ROOT / DEFAULT_AI_WEIGHTS_REL)
    obs = np.zeros((16, OBS_DIM), dtype=np.float32)
    act = np.tile(np.array([0.05, 0.45], dtype=np.float32), (16, 1))
    training.record_demo_samples(obs, act, is_dagger=True, scenario_id="expressway-amber", surface_id="dry")
    monkeypatch.setattr(training, "_build_env", lambda *_: SimpleNamespace(
        reset=lambda **_: (np.zeros(OBS_DIM, dtype=np.float32), {}), close=lambda: None,
    ))
    monkeypatch.setattr(studio, "_collect_safe_replay", lambda *_a, **_kw: ([], []))
    scores = iter([_validation_score(520.0), _validation_score(690.0)])
    monkeypatch.setattr(studio, "_assess_parallel", lambda *_a, **_kw: next(scores))
    monkeypatch.setattr(studio.ESUpdates, "update_parallel", lambda *_a, **_kw: (False, {}, 0))
    before_gen = training.roster.active_record().generation
    assert training.start(
        30, 6, 1, (None, None, None),
        scenario_id="expressway-amber", surface_id="dry", algo="es",
        hidden_dim=training.roster.active_record().hidden_dim, init_mode="continue", use_demos=True,
    )
    training._thread.join(5.0)
    assert training.roster.active_record().generation == before_gen + 1
    assert training.view()["best_m"] == pytest.approx(690.0)


def test_condition_scoped_history_and_rank_based_best_metrics(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from ai import game_training as studio

    training = studio.GameAITraining(tmp_path, REPO_ROOT / DEFAULT_AI_WEIGHTS_REL)
    # 0 车曲线后切到 18 车，不得拼接旧曲线
    training._view.update(
        history_scenario_id="expressway-amber",
        history_surface_id="dry",
        history_traffic=0,
        points=[300.0, 450.0],
        speed_points=[60.0, 80.0],
        safety_points=[100.0, 100.0],
        reward_points=[80.0, 140.0],
        point_accepted=[True, True],
        updates=2,
    )
    monkeypatch.setattr(training, "_build_env", lambda *_: SimpleNamespace(
        reset=lambda **_: (np.zeros(OBS_DIM, dtype=np.float32), {}), close=lambda: None,
    ))
    monkeypatch.setattr(studio, "_assess_parallel", lambda *_a, **_kw: _validation_score(410.0))
    monkeypatch.setattr(studio.PPOUpdates, "update_parallel", lambda *_a, **_kw: (None, [0], {}, 0))
    assert training.start(
        30, 18, 1, (None, None, None),
        scenario_id="expressway-amber", surface_id="dry", algo="ppo",
        hidden_dim=training.roster.active_record().hidden_dim, init_mode="continue",
    )
    training._thread.join(5.0)
    view = training.view()
    assert view["history_traffic"] == 18
    assert len(view["points"]) == 1 and view["points"][0] == pytest.approx(410.0)

    # _best_metrics 应优先采用零碰撞策略，而非碰撞但距离更远的旧策略
    dirty_prior = {"best_m": 620.0, "best_speed_kmh": 92.0, "best_collisions": 1, "best_safety_pct": 50.0, "best_overtakes": 2}
    clean_score = _validation_score(540.0, collisions=0)
    chosen = studio.GameAITraining._best_metrics(clean_score, dirty_prior)
    assert chosen["best_collisions"] == 0 and chosen["best_m"] == pytest.approx(540.0)


def test_dagger_scoping_by_driver_and_surface_and_strict_no_collision_regression(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from ai import game_training as studio

    store = DemoBufferStore(tmp_path / "demos_scope")
    obs = np.zeros((10, OBS_DIM), dtype=np.float32)
    act = np.tile(np.array([0.2, 0.5], dtype=np.float32), (10, 1))
    # 车手 A 在暴雨下录制的 DAgger 救车样本不得自动混入车手 B 的干地训练或新建车手（driver_id=""）
    store.append(obs, act, is_dagger=True, scenario_id="expressway-amber", surface_id="storm", driver_id="drv-a")
    obs_b, _, _ = store.load_for_scenario("expressway-amber", surface_id="dry", driver_id="drv-b")
    assert len(obs_b) == 0
    obs_new_storm, _, _ = store.load_for_scenario("expressway-amber", surface_id="storm", driver_id="")
    assert len(obs_new_storm) == 0
    obs_a_dry, _, _ = store.load_for_scenario("expressway-amber", surface_id="dry", driver_id="drv-a")
    assert len(obs_a_dry) == 0
    obs_a_storm, _, _ = store.load_for_scenario("expressway-amber", surface_id="storm", driver_id="drv-a")
    assert len(obs_a_storm) == 10

    # 逐种子安全校验：一个种子改善但另一个种子新增碰撞时仍不得通过
    assert not studio._no_safety_regression(
        {**_validation_score(500.0, collisions=1), "seed_safety": [(0, 0, 0), (1, 0, 0)]},
        {**_validation_score(400.0, collisions=1), "seed_safety": [(1, 0, 0), (0, 0, 0)]},
    )

    # DAgger 严格不退步：候选距离更远但新增 1 次碰撞时必须被拒收
    training = studio.GameAITraining(tmp_path / "strict_dagger", REPO_ROOT / DEFAULT_AI_WEIGHTS_REL)
    did = training.roster.active_id
    training.record_demo_samples(obs, act, is_dagger=True, scenario_id="expressway-amber", surface_id="dry", driver_id=did)
    monkeypatch.setattr(training, "_build_env", lambda *_: SimpleNamespace(close=lambda: None))
    monkeypatch.setattr(studio, "_collect_safe_replay", lambda *_a, **_kw: ([], []))
    base_score = {**_validation_score(300.0, collisions=1), "reward": 10.0}
    worse_col_score = {**_validation_score(520.0, collisions=2), "reward": 260.0}
    evals = iter([base_score, worse_col_score, worse_col_score, worse_col_score])
    monkeypatch.setattr(studio, "_assess", lambda *_a, **_kw: next(evals))
    before_gen = training.roster.active_record().generation
    assert training.start_dagger_absorb((None, None, None), scenario_id="expressway-amber", surface_id="dry")
    training._thread.join(5.0)
    assert training.roster.active_record().generation == before_gen
    assert "保留原权重" in (training.take_task_notice() or {}).get("notice", "")


def test_license_tier_gates_collisions_and_validation_seeds_isolated():
    from ai.roster import _grade_license_exam

    # 均分 94.4 但存在 1 次碰撞不得获颁传奇或金牌，必须降级并给出说明
    tier, note = _grade_license_exam(94.4, passed_count=4, total_count=5, total_collisions=1, solver_issues=0)
    assert tier == "银牌"
    assert "碰撞" in note
    tier_ok, note_ok = _grade_license_exam(91.0, passed_count=5, total_count=5, total_collisions=0, solver_issues=0)
    assert tier_ok == "传奇" and note_ok == ""

    # 所有场景验证种子不得落入 0..99 训练采样区间
    for sc in TRAINING_SCENARIOS:
        assert all(seed >= 100 for seed in sc.validation_seeds), f"{sc.id} 验证种子与训练区间重叠：{sc.validation_seeds}"


def test_trial_traffic_span_matches_ghost_and_demo_save_error_does_not_crash_host(tmp_path, monkeypatch):
    import sys

    ue5_tools = str(REPO_ROOT / "tools" / "ue5")
    if ue5_tools not in sys.path:
        sys.path.insert(0, ue5_tools)
    import ue5_game_host as bridge

    monkeypatch.setattr(bridge, "user_data", lambda: tmp_path)
    host = bridge.UE5GameHost(
        ue_port=0, sim_port=0, disable_audio=True,
        map_id="expressway-amber", run_mode="endless", physics_backend="fast_cpp",
    )
    try:
        # 即使自由驾驶此前切到「繁忙」（480m），AI 试跑仍强制使用 540m 与幽灵/训练对齐
        host._apply_command(1, {"op": "set_traffic_density", "density": "busy"})
        host._apply_command(2, {"op": "trial_ai_training", "scenario_id": "expressway-amber", "surface_id": "dry", "traffic": 6})
        assert host.session.simulation.traffic_span == pytest.approx(540.0)
        assert host._trial_ghost_meta is not None and host._trial_ghost_meta["ended_s"] > 0.0

        # 注入写盘 OSError：宿主不得崩溃，样本移入独立待重试队列且后续接管不得丢失，恢复后成功补写
        host._disable_ai(reason_toast="接管")
        host._demo_obs_buf.append(np.zeros(OBS_DIM, dtype=np.float32))
        host._demo_act_buf.append([0.1, 0.4])
        orig_record = host.ai_training.record_demo_samples
        monkeypatch.setattr(host.ai_training, "record_demo_samples", lambda *_a, **_kw: (_ for _ in ()).throw(OSError("disk full")))
        assert host._commit_demo_buffer() == -1
        assert len(host._pending_demo_commits) == 1
        host._ai_enabled = True
        host._disable_ai(reason_toast="二次接管")
        assert len(host._pending_demo_commits) == 1
        monkeypatch.setattr(host.ai_training, "record_demo_samples", orig_record)
        assert host._commit_demo_buffer() == 1
        assert len(host._pending_demo_commits) == 0
    finally:
        host.close()


def test_driver_pk_ghost_opponent_and_neural_short_trajectory(tmp_path):
    from ai.game_training import GameAITraining
    from ai.highway_env import action_to_control
    from ai.xray import compute_neural_short_trajectory
    from game_fast_backend import FastGameSimulation

    cfg = vehicle_design("gr86-2022-premium-6mt").config
    ctx = (cfg, GAME_INPUT, None)
    tr = GameAITraining(tmp_path, REPO_ROOT / DEFAULT_AI_WEIGHTS_REL)
    renamed = tr.rename_driver(None, "海岸旗舰")
    assert renamed is not None and renamed["name"] == "海岸旗舰"
    branch = tr.clone_driver(None, "弯道分支")
    assert branch is not None
    assert tr.start_driver_pk(ctx, "rule", scenario_id="coast-club", surface_id="dry", traffic=0)
    tr._thread.join(15.0)
    view = tr.view()
    assert view["status"] == "completed"
    assert view["pk_report"] is not None
    assert view["pk_report"]["winner"] in ("left", "right", "draw")
    assert view["ghost_opponent"] == "rule"

    # 辅助任务（PK/驾照/学习示范）完成后不得把原训练已用时长覆写为几秒
    with tr._lock:
        tr._train_duration = 60
        tr._view["duration"] = 60
        tr._view["elapsed"] = 60
    assert tr.start_driver_pk(ctx, "rule", scenario_id="coast-club", surface_id="dry", traffic=0)
    tr._thread.join(15.0)
    assert tr.view()["elapsed"] == 60 and tr.view()["duration"] == 60

    # 神经网络短时轨迹应随真实转向指令明显左/右弯曲
    sim = FastGameSimulation(seed=101, track="endless", road_shape="straight", traffic_count=0, config=cfg)
    try:
        for _ in range(30):
            sim.step_fast_control(action_to_control(np.array([0.0, 0.7], dtype=np.float32)), substeps=6, dt=FIXED_DT)
        mode_l, pts_l = compute_neural_short_trajectory(sim, np.array([-0.55, 0.2]), vehicle_config=cfg, input_config=GAME_INPUT)
        mode_r, pts_r = compute_neural_short_trajectory(sim, np.array([0.55, -0.6]), vehicle_config=cfg, input_config=GAME_INPUT)
        assert mode_l == 1 and mode_r == 2
        assert len(pts_l) == 12 and len(pts_r) == 12
        assert pts_l[-1][0] < pts_r[-1][0] - 2.0
    finally:
        sim.close()


def test_lab_export_honors_cancellation_without_leftover_dir(tmp_path):
    weights_path = REPO_ROOT / DEFAULT_AI_WEIGHTS_REL
    pol = MLPPolicyRuntime.from_npz(weights_path)
    cfg = vehicle_design("gr86-2022-premium-6mt").config
    out = export_ai_vs_rule_lab_report(
        tmp_path,
        policy=pol,
        driver_name="海岸一号",
        generation=1,
        scenario_id="expressway-amber",
        surface_id="dry",
        traffic=6,
        vehicle_design_id="gr86-2022-premium-6mt",
        vehicle_config=cfg,
        input_config=GAME_INPUT,
        duration_s=10.0,
        should_stop=lambda: True,
    )
    assert out is None
    assert list(tmp_path.iterdir()) == []

