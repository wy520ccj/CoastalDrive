"""CoastalDrive 智能驾驶仿真与训练平台（ADS-PLATFORM-V1）端到端回归测试。

覆盖：
1. P1：C++20 静态 OBB 碰撞、单轮对开路面附着区、确定性交通脚本触发器、10 个声明式场景与统计/LiDAR/BEV 感知模型；
2. P2：Frenet+MPC、Frenet+PurePursuit、Hybrid A* APA 自动泊车闭环通过与 SIL 评测报告/LabRecord 导出；
3. P3：ADSUniversalGymEnv 全观测/动作范式 check_env 合规性、纯 NumPy 权重导出与 PyTorch/SB3 训练推理闭环；
4. P4：UE5 3D 规划轨迹带与障碍物 UDP 报文（ADTRAJ / ADOBS / ADPERC）格式契约。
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
from ads.controllers.pure_pursuit import PurePursuitTracker
from ads.evaluator import run_benchmark_suite, run_episode
from ads.gym_env import ADSUniversalGymEnv, LearnedPolicyADAgent
from ads.perception import BEV_CHANNELS, BEV_SIZE, LIDAR_RAYS, SensorConfig, SensorModel
from ads.scenario import ADSWorld, ScenarioSpec, load_scenario_catalog
from ads.stack import DomainAdaptiveModularAgent
from ads.types import EgoState, ObstacleObject, WorldTruth
from game_fast_backend import FastGameSimulation
from tools.ads.replay_in_ue5 import format_adobs_packet, format_adtraj_packet
from tools.ads.train_ads_rl import NumpyMLPModel
from vehicle_state import Control


def test_cpp_static_obb_collision_response() -> None:
    """C++20 静态 OBB 障碍物应产生真实刚体碰撞响应与碰撞计数，且零紧急阻尼兜底。"""
    sim = FastGameSimulation(seed=42, track="endless", road_shape="straight", traffic_count=0)
    try:
        pt = sim.road.sample_lateral(24.0, 0.0)
        sim.set_static_obstacles([
            {
                "x": float(pt.x),
                "y": float(pt.y),
                "heading_deg": float(pt.heading),
                "half_width": 1.2,
                "half_length": 1.2,
                "height": 1.2,
                "kind": 1,
                "collidable": 1,
            }
        ])
        for _ in range(90):
            sim.step_fast_control(Control(steering=0.0, throttle=0.85, brake=0.0, direction=1), substeps=6)
            if int(sim._raw.collisions) > 0:
                break
        assert int(sim._raw.collisions) >= 1
        assert sim.solver_diagnostics.emergency_damped_count == 0
    finally:
        sim.close()


def test_cpp_split_mu_surface_zone_induces_asymmetric_yaw() -> None:
    """单侧低附着冰水区（左 1.0 / 右 0.25）下全力制动应产生显著非对称横摆拉偏。"""
    def run_brake_yaw(with_split_mu: bool) -> float:
        sim = FastGameSimulation(seed=7, track="endless", road_shape="straight", traffic_count=0, asphalt_mu=1.0)
        try:
            if with_split_mu:
                sim.set_surface_zones([
                    {
                        "s_start": 40.0,
                        "s_end": 180.0,
                        "lat_min": 0.0,
                        "lat_max": 7.0,
                        "mu": 0.25,
                        "kind": 0,
                        "value": 0.0,
                    }
                ])
            for _ in range(70):
                sim.step_fast_control(Control(steering=0.0, throttle=1.0, brake=0.0, direction=1), substeps=6)
            max_abs_yaw = 0.0
            for _ in range(30):
                sim.step_fast_control(Control(steering=0.0, throttle=0.0, brake=0.95, direction=1), substeps=6)
                max_abs_yaw = max(max_abs_yaw, abs(float(sim._raw.yaw_rate)))
            return max_abs_yaw
        finally:
            sim.close()

    yaw_sym = run_brake_yaw(False)
    yaw_split = run_brake_yaw(True)
    assert yaw_split > yaw_sym + 0.02, f"对开路面横摆响应不足：split={yaw_split:.4f}, sym={yaw_sym:.4f}"


def test_all_10_declarative_scenarios_load_and_step() -> None:
    """scenarios/ads/*.json 全部 10 个智驾场景均应可无错加载并稳定步进。"""
    catalog = load_scenario_catalog()
    assert len(catalog) >= 10
    expected_ids = {
        "highway_cutin_dry",
        "highway_cutin_wet",
        "workzone_lane_drop",
        "ramp_merge_dense",
        "split_mu_emergency_avoid",
        "signalized_stop_go",
        "mountain_hairpin_wet",
        "stalled_double_block",
        "apa_parallel_park",
        "procedural_highway_mix",
    }
    assert expected_ids.issubset(set(catalog.keys()))

    for sid in sorted(expected_ids):
        spec = catalog[sid]
        world = ADSWorld(spec, seed=spec.seed, substeps=6)
        try:
            assert world.semantics is not None
            tr = world.read_truth()
            assert tr.ego.solver_emergency_count == 0
            for _ in range(5):
                tr = world.step(Control(steering=0.0, throttle=0.3, brake=0.0, direction=1))
            assert np.isfinite(tr.ego.x) and np.isfinite(tr.ego.y)
        finally:
            world.close()


def test_realistic_sensor_occlusion_latency_lidar_and_bev() -> None:
    """统计感知模型应正确执行前车遮挡剔除、延迟环形队列、72 线 LiDAR 与 6x64x64 BEV 栅格化。"""
    spec = load_scenario_catalog()["workzone_lane_drop"]
    world = ADSWorld(spec, seed=spec.seed, substeps=6)
    try:
        assert world.semantics is not None
        sensor = SensorModel(
            SensorConfig(
                mode="realistic",
                latency_steps=2,
                pos_noise_std_m=0.1,
                vel_noise_std_mps=0.2,
                dropout_prob=0.0,
                enable_occlusion=True,
                enable_lidar=True,
                enable_bev=True,
            ),
            seed=123,
        )
        # 构造前后同方位角两辆车，验证远车被近车遮挡剔除
        ego = EgoState(
            time_s=1.0, x=0.0, y=0.0, z=0.0, heading_deg=0.0, pitch_deg=0.0, roll_deg=0.0,
            s=10.0, d=0.0, heading_err_rad=0.0, speed_mps=20.0, accel_mps2=0.0, lat_accel_mps2=0.0,
            yaw_rate_radps=0.0, sideslip_rad=0.0, steering_deg=0.0, throttle=0.2, brake=0.0, gear=3,
            on_asphalt=True, abs_active=False, tcs_active=False, esc_active=False, collisions=0,
            asphalt_mu=1.0, road_grade_tan=0.0, solver_fail_count=0, solver_emergency_count=0,
        )
        near_car = ObstacleObject(1, "vehicle", 0.0, 20.0, 30.0, 0.0, 0.0, 20.0, 20.0, 0.0, 1.0, 2.2, 1.5, is_static=False)
        far_car = ObstacleObject(2, "vehicle", 0.0, 50.0, 60.0, 0.0, 0.0, 20.0, 20.0, 0.0, 1.0, 2.2, 1.5, is_static=False)
        truth = WorldTruth(
            ego=ego,
            obstacles=(near_car, far_car),
            traffic_light=None,
            speed_limit_mps=30.0,
            open_lanes=(0, 1, 2),
            curvatures=(0.0, 0.0, 0.0, 0.0, 0.0),
            lookahead_headings_rad=(0.0, 0.0, 0.0, 0.0, 0.0),
        )

        f0 = sensor.sense(truth, world.semantics)
        f1 = sensor.sense(truth, world.semantics)
        f2 = sensor.sense(truth, world.semantics)
        ids = {o.obj_id for o in f2.obstacles}
        assert 1 in ids and 2 not in ids, f"遮挡剔除失效，可见目标={ids}"
        assert f0.lidar_ranges is not None and f0.lidar_ranges.shape == (LIDAR_RAYS,)
        assert float(np.min(f0.lidar_ranges)) < 25.0
        assert f1.bev_grid is not None and f1.bev_grid.shape == (BEV_CHANNELS, BEV_SIZE, BEV_SIZE)
        assert float(np.max(f1.bev_grid[0])) > 0.5  # 道路通道非空
        assert float(np.max(f1.bev_grid[1])) > 0.5  # 动态车通道非空
    finally:
        world.close()


@pytest.mark.parametrize(
    "scenario_id",
    ["workzone_lane_drop", "split_mu_emergency_avoid", "signalized_stop_go", "apa_parallel_park"],
)
def test_frenet_hybrid_astar_mpc_passes_core_scenarios(scenario_id: str) -> None:
    """Frenet+HybridA*+MPC 标准分层栈应零碰撞通过施工封道、对开避障、红绿灯刹停与 APA 侧方泊车。"""
    spec = load_scenario_catalog()[scenario_id]
    agent = DomainAdaptiveModularAgent(LateralMPCController(), name="Frenet+HybridA*+MPC")
    ep = run_episode(spec, agent, sensor_config=SensorConfig(mode="ideal"))
    assert ep.collisions == 0
    assert not ep.red_light_violation
    assert ep.goal_reached, f"{scenario_id} 未抵达目标：reason={ep.termination_reason}, park={ep.parking_err_m}"
    if scenario_id == "apa_parallel_park":
        assert ep.solver_emergency_count <= 1
    else:
        assert ep.solver_emergency_count == 0
        assert ep.passed, f"{scenario_id} 未通过：reason={ep.termination_reason}, score={ep.ads_score}"


def test_benchmark_suite_exports_clean_reports_and_lab_record(tmp_path: Path) -> None:
    """SIL 评测套件应导出 JSON / Markdown / HTML 与 120 Hz LabRecord，且零段首圆点字符。"""
    spec = load_scenario_catalog()["signalized_stop_go"]
    out_dir = tmp_path / "bench_out"
    summary = run_benchmark_suite(
        [spec],
        {
            "frenet_mpc": lambda: DomainAdaptiveModularAgent(LateralMPCController(), name="Frenet+HybridA*+MPC"),
            "frenet_pp": lambda: DomainAdaptiveModularAgent(PurePursuitTracker(), name="Frenet+HybridA*+PurePursuit"),
        },
        sensor_config=SensorConfig(mode="realistic", latency_steps=1),
        output_dir=out_dir,
        workers=2,
        export_lab=True,
    )
    assert len(summary["leaderboard"]) == 2
    for fname in ("summary.json", "leaderboard.md", "report.html"):
        text = (out_dir / fname).read_text(encoding="utf-8")
        assert "\u2022" not in text, f"{fname} 含有禁用圆点字符"
    lab_files = list((out_dir / "lab_records").rglob("*.json"))
    assert len(lab_files) >= 2
    assert any("current" in json.loads(p.read_text(encoding="utf-8")) for p in lab_files)


@pytest.mark.parametrize(
    ("obs_mode", "action_mode"),
    [("vector", "direct"), ("lidar", "high_level"), ("bev", "residual_frenet")],
)
def test_universal_gym_env_check_env(obs_mode: str, action_mode: str) -> None:
    """ADSUniversalGymEnv 应通过 Gymnasium 官方 check_env 规范校验。"""
    from gymnasium.utils.env_checker import check_env

    env = ADSUniversalGymEnv(
        scenarios="workzone_lane_drop",
        sensor_config=SensorConfig(mode="realistic", latency_steps=1),
        obs_mode=obs_mode,
        action_mode=action_mode,
        seed=11,
    )
    try:
        check_env(env, skip_render_check=True)
    finally:
        env.close()


def test_numpy_policy_and_optional_sb3_roundtrip(tmp_path: Path) -> None:
    """纯 NumPy 权重模型与 SB3 模型（若已安装）均应能无缝接入 LearnedPolicyADAgent。"""
    spec = load_scenario_catalog()["workzone_lane_drop"]
    model = NumpyMLPModel.random_init(obs_dim=72, act_dim=2, hidden=64, seed=5)
    npz_path = tmp_path / "policy.npz"
    model.save_npz(npz_path, meta={"obs_mode": "vector"})
    loaded, meta = NumpyMLPModel.load_npz(npz_path)
    assert meta["obs_mode"] == "vector"

    agent = LearnedPolicyADAgent(loaded, name="NumPy-Test", obs_mode="vector", action_mode="residual_frenet")
    world = ADSWorld(spec, seed=spec.seed, substeps=6)
    try:
        assert world.semantics is not None
        agent.reset(spec, world.semantics, world.vehicle_config)
        frame = SensorModel(SensorConfig(mode="ideal"), seed=1).sense(world.read_truth(), world.semantics)
        out = agent.step(frame, world.semantics, 0.05)
        assert out.trajectory is not None and len(out.trajectory.points) >= 5
    finally:
        world.close()

    # 在独立子进程中验证 PyTorch/SB3 PPO 训练 + 纯 NumPy .npz 导出闭环（隔离 Windows DLL 加载顺序）
    out_npz = tmp_path / "sb3_export.npz"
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
        "env = ADSUniversalGymEnv(scenarios='workzone_lane_drop', obs_mode='vector', action_mode='residual_frenet', seed=3)\n"
        "ppo = PPO('MlpPolicy', env, n_steps=64, batch_size=32, n_epochs=2, "
        "policy_kwargs={'activation_fn': nn.Tanh, 'net_arch': {'pi': [64, 64], 'vf': [64, 64]}}, device='cpu', verbose=0)\n"
        "ppo.learn(total_timesteps=64, progress_bar=False)\n"
        f"out = Path({str(out_npz)!r})\n"
        "assert export_sb3_mlp_to_npz(ppo, out, {'algo': 'ppo'})\n"
        "m_exp, _ = NumpyMLPModel.load_npz(out)\n"
        "obs0, _ = env.reset(seed=3)\n"
        "act_np, _ = m_exp.predict(obs0, deterministic=True)\n"
        "assert act_np.shape == (2,) and np.all(np.isfinite(act_np))\n"
        "env.close()\n"
    )
    proc = subprocess.run([sys.executable, "-c", script], check=False, capture_output=True, text=True)
    assert proc.returncode == 0, f"SB3 导出闭环子进程失败：{proc.stderr}"


def test_ue5_ads_udp_packet_formatters() -> None:
    """UE5 3D 轨迹带与静态/感知障碍物 UDP 报文应符合解析契约。"""
    spec = load_scenario_catalog()["workzone_lane_drop"]
    world = ADSWorld(spec, seed=spec.seed, substeps=6)
    try:
        assert world.semantics is not None
        agent = DomainAdaptiveModularAgent(LateralMPCController())
        agent.reset(spec, world.semantics, world.vehicle_config)
        truth = world.read_truth()
        frame = SensorModel(SensorConfig(mode="ideal"), seed=1).sense(truth, world.semantics)
        out = agent.step(frame, world.semantics, 0.05)
        pkt_traj = format_adtraj_packet(out.trajectory, world.semantics)
        pkt_obs = format_adobs_packet(world.static_objects, world.semantics, perception=False)
        pkt_perc = format_adobs_packet(frame.obstacles, world.semantics, perception=True)
        assert pkt_traj.startswith("ADTRAJ ") and "|" in pkt_traj
        assert pkt_obs.startswith("ADOBS ") and "|" in pkt_obs
        assert pkt_perc.startswith("ADPERC ") and "|" in pkt_perc
    finally:
        world.close()


def test_rule_adapter_requires_sim_and_uses_v2_observations(monkeypatch):
    from unittest.mock import Mock

    from ads.stack import RuleBaselineAdapter
    from ai.observation import OBS_DIM

    adapter = RuleBaselineAdapter()
    with pytest.raises(RuntimeError, match="尚未绑定仿真"):
        adapter.step(None, None, 0.05)
    scenario = ScenarioSpec(id="test", name="测试", domain="highway", description="", traffic_count=0)
    world = ADSWorld(scenario)
    try:
        world.reset()
        adapter.bind_sim(world.sim)
        adapter.reset(scenario, world.semantics, world.sim.config)
        predict = Mock(wraps=adapter._policy.predict)
        monkeypatch.setattr(adapter._policy, "predict", predict)
        adapter.step(None, world.semantics, 0.05)
        assert predict.call_args.args[0].shape == (OBS_DIM,)
    finally:
        world.close()
