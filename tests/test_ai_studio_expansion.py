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
from ai.ppo_training import bc_fit, init_scratch_policy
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
        assert "report_dir" in host._training_trial_result
        report_dir = Path(host._training_trial_result["report_dir"])
        assert (report_dir / "report.html").is_file()
        assert json.loads((report_dir / "comparison.json").read_text(encoding="utf-8"))["schema"] == "coastal-ai-lab-compare-v1"
    finally:
        host.close()
