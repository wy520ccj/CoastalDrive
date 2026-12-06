"""CoastalDrive 智驾仿真平台二期（ADS-PLATFORM-V2）专项端到端回归测试。

覆盖：
1. Kalman MOT 多目标追踪器（噪声平滑、横向速度估计与遮挡航迹保持）；
2. 交互式轨迹预测器（转向灯/横向速度加塞识别、急刹外推与横穿目标恒速预测）；
3. Apollo EM 风格 2D S-T 速度优化器（礼让决策与平滑加加速度剖面）；
4. C++20 横穿目标原语（鬼探头/路口横穿运动与 2D SAT 刚体碰撞）及全 18 场景校验；
5. Frenet+ST+MPC 通过遮挡鬼探头、无保护路口与 90° 垂直车位 APA 泊车；
6. 自动化对抗场景挖坑器（Corner-Case Finder）、视觉端到端网络前向与 UE5 ADPRED/ADSHUD 协议。
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = REPO_ROOT / "src"
for _p in (REPO_ROOT, SRC_DIR):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from ads.controllers.mpc import LateralMPCController
from ads.evaluator import run_episode
from ads.perception import SensorConfig
from ads.perception_tracker import KalmanMOTTracker
from ads.planners.st_optimizer import STSpeedOptimizer
from ads.prediction import InteractiveTrajectoryPredictor
from ads.scenario import ADSWorld, load_scenario_catalog
from ads.stack import DomainAdaptiveModularAgent, RuleBaselineAdapter
from ads.types import EgoState, ObstacleObject, PerceptionFrame
from game_fast_backend import FastGameSimulation
from tools.ads.find_corner_cases import find_corner_cases
from tools.ads.replay_in_ue5 import format_adpred_packet, format_adshud_packet
from vehicle_state import Control


def _make_ego(time_s: float = 1.0, s: float = 50.0, d: float = 0.0, speed: float = 20.0) -> EgoState:
    return EgoState(
        time_s=time_s, x=d, y=s, z=0.0, heading_deg=0.0, pitch_deg=0.0, roll_deg=0.0,
        s=s, d=d, heading_err_rad=0.0, speed_mps=speed, accel_mps2=0.0, lat_accel_mps2=0.0,
        yaw_rate_radps=0.0, sideslip_rad=0.0, steering_deg=0.0, throttle=0.2, brake=0.0, gear=3,
        on_asphalt=True, abs_active=False, tcs_active=False, esc_active=False, collisions=0,
        asphalt_mu=1.0, road_grade_tan=0.0, solver_fail_count=0, solver_emergency_count=0,
    )


def test_kalman_mot_tracker_smooths_and_coasts_occluded_target() -> None:
    """KalmanMOTTracker 应准确估计横向变道速度，并在目标短暂遮挡/丢帧期间维持航迹外推。"""
    spec = load_scenario_catalog()["workzone_lane_drop"]
    world = ADSWorld(spec, seed=spec.seed, substeps=6)
    try:
        assert world.semantics is not None
        tracker = KalmanMOTTracker(max_coast_steps=8)
        kin_map = {}
        # 模拟邻车从 d=4.5 向 d=0.0 以 -2.0 m/s 切入，持续 10 步
        for step in range(10):
            t = step * 0.05
            ob = ObstacleObject(
                obj_id=7, kind="vehicle", x=4.5 - 2.0 * t, y=80.0 + 18.0 * t,
                s=80.0 + 18.0 * t, d=4.5 - 2.0 * t, vx=-2.0, vy=18.0, speed_mps=18.1,
                heading_deg=6.3, half_width=0.95, half_length=2.15, height=1.45, signal=-1, is_static=False,
            )
            frame = PerceptionFrame(
                timestamp_s=t,
                latency_s=0.0,
                ego=_make_ego(time_s=t, s=50.0 + 20.0 * t),
                obstacles=(ob,),
                traffic_light=None,
                speed_limit_mps=30.0,
                open_lanes=(0, 1, 2),
                curvatures=(0.0,) * 5,
                lookahead_headings_rad=(0.0,) * 5,
            )
            _, kin_map = tracker.update(frame, world.semantics, dt_fallback=0.05)

        assert 7 in kin_map
        assert kin_map[7].vd < -0.8, f"横向切入速度估计失准：vd={kin_map[7].vd:.3f}"

        # 模拟连续 3 步完全遮挡丢帧：航迹应继续惯性外推而不是立即消失
        empty_frame = PerceptionFrame(
            timestamp_s=0.55,
            latency_s=0.0,
            ego=_make_ego(time_s=0.55, s=61.0),
            obstacles=(),
            traffic_light=None,
            speed_limit_mps=30.0,
            open_lanes=(0, 1, 2),
            curvatures=(0.0,) * 5,
            lookahead_headings_rad=(0.0,) * 5,
        )
        out_f, out_kin = tracker.update(empty_frame, world.semantics, dt_fallback=0.05)
        assert any(o.obj_id == 7 for o in out_f.obstacles)
        assert out_kin[7].coast_steps == 1
    finally:
        world.close()


def test_interactive_predictor_and_st_optimizer_yield_to_cutin() -> None:
    """交互预测器应识别打转向灯加塞与急刹威胁，S-T 速度优化器应生成安全礼让减速剖面。"""
    spec = load_scenario_catalog()["workzone_lane_drop"]
    world = ADSWorld(spec, seed=spec.seed, substeps=6)
    try:
        assert world.semantics is not None
        predictor = InteractiveTrajectoryPredictor(horizon_s=3.0, dt_s=0.2)
        st_opt = STSpeedOptimizer()
        cut_car = ObstacleObject(
            obj_id=3, kind="vehicle", x=3.6, y=75.0, s=75.0, d=3.6,
            vx=-1.6, vy=14.0, speed_mps=14.1, heading_deg=6.5,
            half_width=0.95, half_length=2.15, height=1.45,
            braking=True, signal=-1, is_static=False,
        )
        frame = PerceptionFrame(
            timestamp_s=1.0,
            latency_s=0.0,
            ego=_make_ego(time_s=1.0, s=50.0, d=0.0, speed=26.0),
            obstacles=(cut_car,),
            traffic_light=None,
            speed_limit_mps=30.0,
            open_lanes=(0, 1, 2),
            curvatures=(0.0,) * 5,
            lookahead_headings_rad=(0.0,) * 5,
        )
        preds = predictor.predict(frame, world.semantics)
        assert len(preds) == 1
        assert preds[0].is_cutin_threat and preds[0].cutin_branch is not None
        assert preds[0].is_hard_braking

        n_steps = 15
        prof = st_opt.optimize(
            ego_s=50.0,
            v0=26.0,
            dt=0.2,
            n_steps=n_steps,
            d_by_t=[0.0] * (n_steps + 1),
            v_limit_by_t=[30.0] * (n_steps + 1),
            predictions=preds,
            asphalt_mu=1.0,
        )
        assert prof.feasible
        assert prof.decision == "yield"
        assert prof.speeds_mps[-1] < 20.0
    finally:
        world.close()


def test_cpp_crossing_actor_triggers_and_collides() -> None:
    """C++20 横穿目标应在触发里程后横穿主道并产生真实 2D SAT 刚体碰撞。"""
    sim = FastGameSimulation(seed=212, track="endless", road_shape="straight", traffic_count=0)
    try:
        sim.set_crossing_actors([
            {
                "s_station": 26.0,
                "d_start": 3.0,
                "d_end": -3.0,
                "trigger_ego_s": 14.0,
                "cross_speed_mps": 2.4,
                "half_width": 0.85,
                "half_length": 0.85,
                "height": 1.70,
                "kind": 0,
                "collidable": 1,
            }
        ])
        st0 = sim.get_crossing_actors()
        assert len(st0) == 1 and int(st0[0].triggered) == 0
        for _ in range(95):
            sim.step_fast_control(Control(steering=0.0, throttle=0.55, brake=0.0, direction=1), substeps=6)
            if int(sim._raw.collisions) > 0:
                break
        st1 = sim.get_crossing_actors()
        assert int(st1[0].triggered) == 1
        assert float(st1[0].d) < 1.5
        assert int(sim._raw.collisions) >= 1
    finally:
        sim.close()


def test_all_18_scenarios_load_and_step_cleanly() -> None:
    """全量 18 个声明式智驾场景应全部合法加载、实例化并零应急步前推。"""
    cat = load_scenario_catalog()
    assert len(cat) >= 18
    for sid, spec in sorted(cat.items()):
        w = ADSWorld(spec, seed=spec.seed, substeps=6)
        try:
            tr = w.read_truth()
            assert tr.ego.solver_emergency_count == 0, f"{sid} 初始化即触发应急步"
            for _ in range(4):
                tr = w.step(Control(steering=0.0, throttle=0.25, brake=0.0, direction=1))
            assert np.isfinite(tr.ego.x) and np.isfinite(tr.ego.y)
        finally:
            w.close()


@pytest.mark.parametrize(
    "scenario_id",
    ["ghost_pedestrian_occluded", "unprotected_intersection_cross", "apa_perpendicular_park"],
)
def test_frenet_st_mpc_passes_v2_flagship_scenarios(scenario_id: str) -> None:
    """升级后的 Frenet+ST+MPC+Kalman MOT 栈应在真实噪声感知下零碰撞通过鬼探头、无保护路口与垂直泊车。"""
    spec = load_scenario_catalog()[scenario_id]
    agent = DomainAdaptiveModularAgent(LateralMPCController(), name="Frenet+ST+MPC")
    scfg = SensorConfig(mode="ideal") if spec.goal.kind == "parking_slot" else SensorConfig(mode="realistic", latency_steps=2)
    ep = run_episode(spec, agent, sensor_config=scfg)
    assert ep.collisions == 0
    assert ep.solver_emergency_count == 0
    assert ep.passed, f"{scenario_id} 未通过：reason={ep.termination_reason}, score={ep.ads_score}"


def test_adversarial_corner_case_finder_exports_valid_json(tmp_path: Path) -> None:
    """对抗挖坑器应能针对弱基线挖掘并导出合法 ScenarioSpec JSON 与零圆点报告。"""
    spec = load_scenario_catalog()["workzone_lane_drop"]
    hits = find_corner_cases(
        spec,
        RuleBaselineAdapter,
        trials=4,
        top_k=2,
        workers=2,
        seed=7,
        output_dir=tmp_path,
    )
    assert len(hits) == 2
    assert hits[0]["severity"] >= 100.0
    md = (tmp_path / "corner_cases_report.md").read_text(encoding="utf-8")
    assert "\u2022" not in md
    exported_spec = json.loads((tmp_path / "adversarial_workzone_lane_drop_r1.json").read_text(encoding="utf-8"))
    assert exported_spec["id"] == "adversarial_workzone_lane_drop_r1"


def test_vision_e2e_forward_and_ue5_v2_packets() -> None:
    """视觉端到端网络应在独立进程通过前向推理校验，且 ADPRED/ADSHUD 报文符合 UE5 解析协议。"""
    spec = load_scenario_catalog()["ghost_pedestrian_occluded"]
    world = ADSWorld(spec, seed=spec.seed, substeps=6)
    try:
        assert world.semantics is not None
        ag = DomainAdaptiveModularAgent(LateralMPCController(), name="Frenet+ST+MPC")
        ag.reset(spec, world.semantics, world.vehicle_config)
        out = ag.step(
            PerceptionFrame(
                timestamp_s=0.0,
                latency_s=0.0,
                ego=world.read_truth().ego,
                obstacles=world.read_truth().obstacles,
                traffic_light=None,
                speed_limit_mps=20.0,
                open_lanes=(0, 1, 2),
                curvatures=(0.0,) * 5,
                lookahead_headings_rad=(0.0,) * 5,
            ),
            world.semantics,
            0.05,
        )
        p_pred = format_adpred_packet(out.debug.get("predictions", ()), world.semantics)
        p_hud = format_adshud_packet("Frenet+ST+MPC", "S-T 礼让", "realistic+MOT", 2.4, 1.2)
        assert p_pred.startswith("ADPRED ") and "|" in p_pred
        assert p_hud.startswith("ADSHUD 1|Frenet+ST+MPC|")
    finally:
        world.close()

    script = (
        "import importlib.util, sys\n"
        "if importlib.util.find_spec('torch') is None:\n"
        "    raise SystemExit(0)\n"
        "import torch\n"
        f"sys.path.insert(0, {str(SRC_DIR)!r})\n"
        "from ads.vision_e2e import build_vision_e2e_net\n"
        "net = build_vision_e2e_net().eval()\n"
        "out = net(torch.zeros(2, 3, 180, 320), torch.zeros(2, 1))\n"
        "assert out.shape == (2, 2) and torch.all(torch.isfinite(out))\n"
    )
    proc = subprocess.run([sys.executable, "-c", script], check=False, capture_output=True, text=True)
    assert proc.returncode == 0, f"VisionE2E 前向校验失败：{proc.stderr}"


def test_crossing_actor_heading_and_sidewalk_clearance() -> None:
    """KalmanMOTTracker 对横穿目标航向角应无 45° 畸变，且离路停驻行人不得阻塞主道中线。"""
    from ads.planners.frenet_lattice import FrenetLatticePlanner

    spec = load_scenario_catalog()["ghost_pedestrian_occluded"]
    world = ADSWorld(spec, seed=spec.seed, substeps=6)
    try:
        assert world.semantics is not None
        tracker = KalmanMOTTracker()
        # 行人垂直道路向左横穿（d: +2 -> -2, heading=+90°, vs=0, vd=-3.2 m/s）
        ped = ObstacleObject(
            obj_id=2000, kind="pedestrian", x=2.0, y=176.5, s=176.5, d=2.0,
            vx=-3.2, vy=0.0, speed_mps=3.2, heading_deg=90.0,
            half_width=0.45, half_length=0.45, height=1.72, is_static=False,
        )
        frame = PerceptionFrame(
            timestamp_s=1.0, latency_s=0.0, ego=_make_ego(time_s=1.0, s=140.0, d=0.0, speed=15.0),
            obstacles=(ped,), traffic_light=None, speed_limit_mps=20.0, open_lanes=(0, 1, 2),
            curvatures=(0.0,) * 5, lookahead_headings_rad=(0.0,) * 5,
        )
        out_f, _ = tracker.update(frame, world.semantics, dt_fallback=0.05)
        tracked_ped = next(o for o in out_f.obstacles if o.obj_id == 2000)
        assert abs(tracked_ped.heading_deg - 90.0) < 5.0, f"横穿行人航向畸变：{tracked_ped.heading_deg}"

        # 行人已横穿至左侧路边停驻（d=-6.2, v=0.0），主道中线（d=0.0）规划不得被假性阻塞
        parked_ped = ObstacleObject(
            obj_id=2000, kind="pedestrian", x=-6.2, y=176.5, s=176.5, d=-6.2,
            vx=0.0, vy=0.0, speed_mps=0.0, heading_deg=90.0,
            half_width=0.45, half_length=0.45, height=1.72, is_static=False,
        )
        planner = FrenetLatticePlanner()
        planner.reset(spec, world.semantics)
        f2 = PerceptionFrame(
            timestamp_s=2.0, latency_s=0.0, ego=_make_ego(time_s=2.0, s=169.0, d=0.0, speed=7.0),
            obstacles=(parked_ped,), traffic_light=None, speed_limit_mps=20.0, open_lanes=(0, 1, 2),
            curvatures=(0.0,) * 5, lookahead_headings_rad=(0.0,) * 5,
        )
        traj = planner.plan(f2, world.semantics)
        assert not traj.is_emergency
        assert traj.points[-1].speed_mps > 8.0, f"路边停驻行人误阻塞中线：{traj.points[-1]}"
    finally:
        world.close()


def test_mpc_passes_rain_split_curve_and_learned_agent_apa_and_high_level() -> None:
    """5 状态齿条滞后 MPC 应零碰撞通过暴雨对开弯道，LearnedPolicyADAgent 应支持 APA 泊车域与 high_level 动作。"""
    from ads.gym_env import LearnedPolicyADAgent
    from tools.ads.train_ads_rl import NumpyMLPModel

    cat = load_scenario_catalog()
    ep_rain = run_episode(
        cat["rain_night_split_curve"],
        DomainAdaptiveModularAgent(LateralMPCController(), name="Frenet+ST+MPC"),
        sensor_config=SensorConfig(mode="realistic", latency_steps=2),
    )
    assert ep_rain.passed and ep_rain.collisions == 0 and ep_rain.solver_emergency_count == 0

    # LearnedPolicyADAgent 应自动切换至 HybridA* 完成泊车，并正确处理 high_level 动作模式
    dummy_model = NumpyMLPModel.random_init(obs_dim=72, act_dim=2, hidden=32, seed=1)
    apa_agent = LearnedPolicyADAgent(dummy_model, name="RL-APA", obs_mode="vector", action_mode="residual_frenet")
    ep_apa = run_episode(cat["apa_perpendicular_park"], apa_agent, sensor_config=SensorConfig(mode="ideal"))
    assert ep_apa.passed and ep_apa.collisions == 0

    hl_agent = LearnedPolicyADAgent(dummy_model, name="RL-HL", obs_mode="vector", action_mode="high_level")
    spec = cat["workzone_lane_drop"]
    w = ADSWorld(spec, seed=spec.seed, substeps=6)
    try:
        assert w.semantics is not None
        hl_agent.reset(spec, w.semantics, w.vehicle_config)
        f0 = PerceptionFrame(
            timestamp_s=0.0, latency_s=0.0, ego=w.read_truth().ego, obstacles=w.read_truth().obstacles,
            traffic_light=None, speed_limit_mps=30.0, open_lanes=(0, 1, 2),
            curvatures=(0.0,) * 5, lookahead_headings_rad=(0.0,) * 5,
        )
        out = hl_agent.step(f0, w.semantics, 0.05)
        assert out.debug.get("mode") == "high_level_rl"
        assert out.trajectory is not None and out.trajectory.planner_name == "HighLevelRL"
    finally:
        w.close()


def test_sb3_ppo_numpy_export_is_bit_accurate(tmp_path: Path) -> None:
    """export_sb3_mlp_to_npz 导出的纯 NumPy 模型应与 SB3 PPO 确定性推理逐位一致（无多余 tanh 失真）。"""
    out_npz = tmp_path / "ppo_exact.npz"
    script = (
        "import importlib.util, sys\n"
        "if importlib.util.find_spec('torch') is None or importlib.util.find_spec('stable_baselines3') is None:\n"
        "    raise SystemExit(0)\n"
        "import torch\n"
        "from torch import nn\n"
        "from stable_baselines3 import PPO\n"
        "import numpy as np\n"
        f"sys.path.insert(0, {str(REPO_ROOT)!r})\n"
        f"sys.path.insert(0, {str(SRC_DIR)!r})\n"
        "from ads.gym_env import ADSUniversalGymEnv\n"
        "from tools.ads.train_ads_rl import NumpyMLPModel, export_sb3_mlp_to_npz\n"
        "from pathlib import Path\n"
        "env = ADSUniversalGymEnv(scenarios='workzone_lane_drop', obs_mode='vector', action_mode='residual_frenet', seed=9)\n"
        "ppo = PPO('MlpPolicy', env, n_steps=64, batch_size=32, n_epochs=2, "
        "policy_kwargs={'activation_fn': nn.Tanh, 'net_arch': {'pi': [64, 64], 'vf': [64, 64]}}, device='cpu', verbose=0)\n"
        "ppo.learn(total_timesteps=64, progress_bar=False)\n"
        f"out = Path({str(out_npz)!r})\n"
        "assert export_sb3_mlp_to_npz(ppo, out, {'algo': 'ppo'})\n"
        "m_exp, meta = NumpyMLPModel.load_npz(out)\n"
        "assert meta.get('squash_output') is False\n"
        "obs, _ = env.reset(seed=9)\n"
        "a_sb3, _ = ppo.predict(obs, deterministic=True)\n"
        "a_np, _ = m_exp.predict(obs, deterministic=True)\n"
        "diff = float(np.max(np.abs(a_sb3 - a_np)))\n"
        "assert diff < 1e-5, f'SB3 vs NumPy export mismatch: {diff} ({a_sb3} vs {a_np})'\n"
        "env.close()\n"
    )
    proc = subprocess.run([sys.executable, "-c", script], check=False, capture_output=True, text=True)
    assert proc.returncode == 0, f"SB3 无损导出一致校验失败：{proc.stderr}"
