"""CoastalDrive 通用多范式智驾强化学习与模仿学习训练入口（PyTorch/SB3 GPU + 纯 NumPy 双后端）。

支持：
1. --backend sb3：在 RTX 4060 CUDA 上运行 PPO / SAC / TD3，支持 vector / lidar / bev(自定义 CNN) 三种观测范式
   与 direct / residual_frenet / high_level 三种动作范式，自动导出 .zip 与零 PyTorch 推理 .npz；
2. --backend numpy：纯 NumPy 多线程自然进化策略（ES）与行为克隆（BC），零深度学习框架依赖；
3. --collect-demos：使用 Frenet+MPC 专家栈自动采集专家示范集供 BC 预训练与热启动；
4. --config <json>：加载声明式实验配置（experiments/ads/*.json），保证每次实验可完整复现。
"""

from __future__ import annotations

import argparse
import csv
import json
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from functools import partial
from pathlib import Path

import numpy as np

# Windows 下 SB3 命令须先加载 PyTorch，再导入会加载 Panda3D 的仿真模块。
if __name__ in ("__main__", "__mp_main__"):
    bootstrap = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    bootstrap.add_argument("--algo")
    bootstrap.add_argument("--backend")
    bootstrap.add_argument("--config", type=Path)
    bootstrap.add_argument("--telemetry-record", type=Path)
    bootstrap.add_argument("--collect-demos", nargs="?", const=True)
    boot, _unknown = bootstrap.parse_known_args()
    boot_cfg = json.loads(boot.config.read_text(encoding="utf-8")) if boot.config else {}
    boot_algo = boot.algo or boot_cfg.get("algo", "es" if boot.backend == "numpy" else "ppo")
    if boot_algo in ("ppo", "sac", "td3") and not (boot.telemetry_record or boot.collect_demos):
        import torch as _preload_torch  # noqa: F401

REPO_ROOT = Path(__file__).resolve().parents[2]
SRC_DIR = REPO_ROOT / "src"
for p in (REPO_ROOT, SRC_DIR):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from ads import lab_registry
from ads.controllers.mpc import LateralMPCController
from ads.evaluator import run_episode
from ads.gym_env import (
    ADSUniversalGymEnv,
    LearnedPolicyADAgent,
    encode_ego_compact,
    encode_vector_obs,
)
from ads.perception import LIDAR_MAX_RANGE_M, LIDAR_RAYS, SensorConfig, SensorModel
from ads.planners.frenet_lattice import FrenetLatticePlanner
from ads.scenario import ADSWorld, load_scenario_catalog
from ads.stack import NumpyMLPModel
from tools.ads.lab_training_state import restore_sb3_checkpoint, save_sb3_checkpoint


def _make_ads_env(
    scenarios: str,
    sensor_mode: str,
    latency_steps: int,
    obs_mode: str,
    action_mode: str,
    seed: int,
) -> ADSUniversalGymEnv:
    """顶层可 Pickle 环境工厂，支持 Windows SubprocVecEnv 多核并行采样。"""
    scfg = SensorConfig(
        mode=sensor_mode,
        latency_steps=latency_steps,
        enable_lidar=(obs_mode == "lidar"),
        enable_bev=(obs_mode == "bev"),
    )
    return ADSUniversalGymEnv(
        scenarios=scenarios,
        sensor_config=scfg,
        obs_mode=obs_mode,
        action_mode=action_mode,
        seed=seed,
    )


def _plot_learning_curve(curve_rows: list[dict], out_png: Path, title: str) -> None:
    if len(curve_rows) < 2:
        return
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    steps = [r["timesteps"] for r in curve_rows]
    scores = [r["mean_score"] for r in curve_rows]
    pass_rates = [r["pass_rate_pct"] for r in curve_rows]
    fig, ax1 = plt.subplots(figsize=(7.6, 4.2), dpi=130)
    ax1.plot(steps, scores, color="#1f77b4", marker="o", linewidth=2.2, label="SIL Mean Score (0-100)")
    ax1.set_xlabel("Environment Timesteps")
    ax1.set_ylabel("SIL Mean Score", color="#1f77b4")
    ax1.set_ylim(0, 105)
    ax1.grid(True, alpha=0.25)

    ax2 = ax1.twinx()
    ax2.plot(steps, pass_rates, color="#2ca02c", linestyle="--", marker="s", linewidth=2.0, label="Pass Rate (%)")
    ax2.set_ylabel("Pass Rate (%)", color="#2ca02c")
    ax2.set_ylim(0, 105)

    plt.title(title)
    fig.tight_layout()
    out_png.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out_png)
    plt.close(fig)


def _sb3_actor_layers(model):
    from stable_baselines3 import PPO, SAC, TD3
    from torch import nn

    policy = model.policy
    if isinstance(model, PPO):
        network = policy.mlp_extractor.policy_net
        layers = [*network, policy.action_net]
    elif isinstance(model, SAC):
        layers = [*policy.actor.latent_pi, policy.actor.mu]
    elif isinstance(model, TD3):
        layers = list(policy.actor.mu)[:-1]
    else:
        raise TypeError(f"未知 SB3 actor：{type(model).__name__}")
    if (len(layers) != 5 or not all(isinstance(layers[i], nn.Linear) for i in (0, 2, 4))
            or type(layers[1]) is not type(layers[3]) or not isinstance(layers[1], (nn.Tanh, nn.ReLU))
            or model.observation_space.shape is None):
        raise ValueError("导出要求二维动作、向量输入和两层同激活函数的 MLP")
    if layers[-1].out_features != 2:
        raise ValueError("导出要求二维动作")
    return (layers[0], layers[2], layers[4]), "relu" if isinstance(layers[1], nn.ReLU) else "tanh"


def extract_sb3_numpy_actor(model) -> NumpyMLPModel:
    """提取确定性 actor，保留 VecNormalize 的方差、epsilon 和裁剪。"""
    layers, activation = _sb3_actor_layers(model)
    vec = model.get_vec_normalize_env()
    dim = layers[0].in_features
    mean, std = np.zeros(dim, dtype=np.float32), np.ones(dim, dtype=np.float32)
    clip = count = None
    if vec is not None and vec.norm_obs:
        mean = vec.obs_rms.mean.astype(np.float32)
        std = np.sqrt(vec.obs_rms.var + vec.epsilon).astype(np.float32)
        clip, count = float(vec.clip_obs), float(vec.obs_rms.count)
    arrays = [t.detach().cpu().numpy().copy() for layer in layers for t in (layer.weight, layer.bias)]
    return NumpyMLPModel(
        *arrays, squash_output=model.__class__.__name__ != "PPO", hidden_act=activation,
        obs_mean=mean, obs_std=std, obs_clip=clip, obs_count=count,
    )


def export_sb3_mlp_to_npz(model, out_path: Path, meta: dict, *, runtime_format="numpy_mlp_v1") -> bool:
    actor = extract_sb3_numpy_actor(model)
    dim = actor.w1.shape[1]
    meta = {**meta, "obs_dim": dim}
    if runtime_format == "numpy_mlp_v1":
        actor.save_npz(out_path, meta=meta)
    elif runtime_format == "numpy_mlp_v2":
        out_path.parent.mkdir(parents=True, exist_ok=True)
        meta.update(obs_version=2 if dim == 44 else 1, obs_min_std=0.0, hidden_act=actor.hidden_act,
                    squash_output=actor.squash_output, obs_clip=actor.obs_clip, obs_count=actor.obs_count)
        np.savez(out_path, W0=actor.w1.T, b0=actor.b1, W1=actor.w2.T, b1=actor.b2,
                 W2=actor.w3.T, b2=actor.b3, obs_mean=actor.obs_mean, obs_std=actor.obs_std,
                 metadata_json=np.array(json.dumps(meta, ensure_ascii=False)))
    else:
        raise ValueError(f"未知 NumPy 权重格式：{runtime_format}")
    return True


def _initialize_actor(model, parent: NumpyMLPModel) -> None:
    import torch

    layers, activation = _sb3_actor_layers(model)
    if activation != parent.hidden_act:
        raise ValueError("父子 actor 激活函数不一致")
    with torch.no_grad():
        for layer, w, b in zip(layers, (parent.w1, parent.w2, parent.w3),
                               (parent.b1, parent.b2, parent.b3), strict=True):
            if tuple(layer.weight.shape) != w.shape or tuple(layer.bias.shape) != b.shape:
                raise ValueError("父子 actor 权重维数不一致")
            layer.weight.copy_(torch.as_tensor(w))
            layer.bias.copy_(torch.as_tensor(b))
    if model.__class__.__name__ == "TD3":
        model.policy.actor_target.load_state_dict(model.policy.actor.state_dict())

    vec = model.get_vec_normalize_env()
    if parent.obs_mean is not None:
        if vec is None:
            if np.any(parent.obs_mean != 0) or np.any(parent.obs_std != 1) or parent.obs_clip is not None:
                raise ValueError("父策略含归一化状态，子实验须启用 VecNormalize")
        else:
            vec.obs_rms.mean = parent.obs_mean.astype(np.float64)
            vec.obs_rms.var = np.maximum(0., np.square(parent.obs_std.astype(np.float64)) - vec.epsilon)
            if parent.obs_count is not None:
                vec.obs_rms.count = parent.obs_count


def collect_expert_demos(
    scenario_ids: str,
    obs_mode: str,
    sensor_cfg: SensorConfig,
    out_path: Path,
    episodes_per_scenario: int = 2,
) -> Path:
    """使用 Frenet+MPC 专家栈批量采集专家 (obs, direct_action) 示范数据集供行为克隆。"""
    cat = load_scenario_catalog()
    specs = (
        [s for s in cat.values() if s.goal.kind != "parking_slot"]
        if scenario_ids == "all"
        else [cat[sid.strip()] for sid in scenario_ids.split(",") if sid.strip()]
    )
    obs_list: list[np.ndarray] = []
    act_list: list[np.ndarray] = []

    for spec in specs:
        for ep in range(episodes_per_scenario):
            seed = spec.seed + ep * 37
            world = ADSWorld(spec, seed=seed, substeps=6)
            sensor = SensorModel(sensor_cfg, seed=seed)
            planner = FrenetLatticePlanner()
            controller = LateralMPCController()
            assert world.semantics is not None
            planner.reset(spec, world.semantics)
            controller.reset(world.vehicle_config)
            truth = world.read_truth()
            max_steps = max(40, round(spec.max_duration_s / 0.05))
            try:
                for _ in range(max_steps):
                    frame = sensor.sense(truth, world.semantics)
                    traj = planner.plan(frame, world.semantics)
                    ctrl = controller.compute(frame.ego, traj, 0.05)
                    if obs_mode == "lidar":
                        ego_v = encode_ego_compact(frame, spec, world.semantics)
                        lid = (
                            frame.lidar_ranges / LIDAR_MAX_RANGE_M
                            if frame.lidar_ranges is not None
                            else np.ones(LIDAR_RAYS, dtype=np.float32)
                        )
                        obs_vec = np.clip(np.concatenate([ego_v, lid.astype(np.float32)]), -5.0, 5.0)
                    else:
                        obs_vec = encode_vector_obs(frame, spec, world.semantics)
                    accel_cmd = float(ctrl.throttle - ctrl.brake)
                    obs_list.append(obs_vec)
                    act_list.append(np.array([float(ctrl.steering), accel_cmd], dtype=np.float32))
                    truth = world.step(ctrl)
                    reached, _ = world.check_goal_reached(truth.ego)
                    if truth.ego.collisions > 0 or reached:
                        break
            finally:
                world.close()

    out_path.parent.mkdir(parents=True, exist_ok=True)
    np.savez(
        out_path,
        obs=np.asarray(obs_list, dtype=np.float32),
        actions=np.asarray(act_list, dtype=np.float32),
    )
    print(f"Collected {len(obs_list)} expert transitions -> {out_path}")
    return out_path


def _train_sb3(cfg: dict, out_dir: Path, *, exp_id: str, root: Path,
               resume: Path | None = None, parent: NumpyMLPModel | None = None) -> dict:
    import torch
    from stable_baselines3 import PPO, SAC, TD3
    from stable_baselines3.common.callbacks import BaseCallback
    from stable_baselines3.common.torch_layers import BaseFeaturesExtractor
    from stable_baselines3.common.vec_env import DummyVecEnv, SubprocVecEnv, VecNormalize
    from torch import nn

    class _SILEvalCallback(BaseCallback):
        """训练期间定期在留出场景上执行真实 C++20 SIL 评测并保存最佳检查点与曲线。"""

        def __init__(self, eval_specs, eval_sensor: SensorConfig, eval_freq: int) -> None:
            super().__init__(verbose=0)
            self.eval_specs = eval_specs
            self.eval_sensor = eval_sensor
            self.eval_freq = max(512, int(eval_freq))
            self.next_eval = self.eval_freq
            self.best_score = -1.0
            self.curve: list[dict] = []
            self.t_start = time.perf_counter()

        def _run_eval(self) -> None:
            agent = LearnedPolicyADAgent(
                self,
                name="EvalPolicy",
                obs_mode=cfg["obs_mode"],
                action_mode=cfg["action_mode"],
            )
            eps = [run_episode(sp, agent, sensor_config=self.eval_sensor, seed=sp.seed + 77) for sp in self.eval_specs]
            mean_score = round(float(np.mean([e.ads_score for e in eps])), 1)
            pass_pct = round(100.0 * sum(1 for e in eps if e.passed) / max(1, len(eps)), 1)
            cols = sum(e.collisions for e in eps)
            row = {
                "timesteps": int(self.num_timesteps),
                "mean_score": mean_score,
                "pass_rate_pct": pass_pct,
                "collisions": int(cols),
                "elapsed_s": round(time.perf_counter() - self.t_start, 1),
            }
            self.curve.append(row)
            print(
                f"  [Eval @ {self.num_timesteps:6d} steps] pass={pass_pct:5.1f}% score={mean_score:5.1f} col={cols} ({row['elapsed_s']:.1f}s)",
                flush=True,
            )
            if mean_score >= self.best_score:
                self.best_score = mean_score
                out_dir.mkdir(parents=True, exist_ok=True)
                self.model.save(str(out_dir / "best_model.zip"))
                if cfg["obs_mode"] != "bev":
                    export_sb3_mlp_to_npz(self.model, out_dir / "best_policy_numpy.npz", {"best_score": mean_score})

        def predict(self, obs, deterministic=True):
            vec = self.model.get_vec_normalize_env()
            if vec is not None:
                obs = vec.normalize_obs(obs)
            return self.model.predict(obs, deterministic=deterministic)

        def _on_step(self) -> bool:
            if self.num_timesteps >= self.next_eval:
                self._run_eval()
                self.next_eval += self.eval_freq
            return True

    class BEVCnnExtractor(BaseFeaturesExtractor):
        """针对 6x64x64 鸟瞰栅格 + 16 维自车状态的轻量 CNN-MLP 特征融合网络（RTX 4060 友好）。"""

        def __init__(self, observation_space, features_dim: int = 192) -> None:
            super().__init__(observation_space, features_dim)
            bev_ch = observation_space["bev"].shape[0]
            ego_dim = observation_space["ego"].shape[0]
            self.cnn = nn.Sequential(
                nn.Conv2d(bev_ch, 16, kernel_size=5, stride=2, padding=2),
                nn.ReLU(),
                nn.Conv2d(16, 32, kernel_size=3, stride=2, padding=1),
                nn.ReLU(),
                nn.Conv2d(32, 64, kernel_size=3, stride=2, padding=1),
                nn.ReLU(),
                nn.AdaptiveAvgPool2d((4, 4)),
                nn.Flatten(),
            )
            self.ego_net = nn.Sequential(
                nn.Linear(ego_dim, 64),
                nn.Tanh(),
                nn.Linear(64, 64),
                nn.Tanh(),
            )
            self.fuse = nn.Sequential(
                nn.Linear(64 * 4 * 4 + 64, features_dim),
                nn.ReLU(),
            )

        def forward(self, observations: dict[str, torch.Tensor]) -> torch.Tensor:
            bev_feat = self.cnn(observations["bev"])
            ego_feat = self.ego_net(observations["ego"])
            return self.fuse(torch.cat([bev_feat, ego_feat], dim=1))

    n_envs = max(1, int(cfg.get("n_envs", 4)))
    seed = int(cfg.get("seed", 42))
    env_fns = [
        partial(
            _make_ads_env,
            cfg["scenarios"],
            cfg["sensor_mode"],
            int(cfg.get("latency_steps", 0)),
            cfg["obs_mode"],
            cfg["action_mode"],
            seed + i * 101,
        )
        for i in range(n_envs)
    ]
    vec_mode = str(cfg.get("vec_env", "dummy")).lower()
    vec_env = SubprocVecEnv(env_fns, start_method="spawn") if (vec_mode == "subproc" and n_envs > 1) else DummyVecEnv(env_fns)
    try:
        device = cfg.get("device", "auto")
        algo_name = cfg.get("algo", "ppo").lower()
        obs_mode = cfg["obs_mode"]

        policy_name = "MultiInputPolicy" if obs_mode == "bev" else "MlpPolicy"
        policy_kwargs: dict = {}
        if obs_mode == "bev":
            policy_kwargs = {
                "features_extractor_class": BEVCnnExtractor,
                "features_extractor_kwargs": {"features_dim": 192},
                "net_arch": [128, 128],
            }
        elif algo_name == "ppo":
            policy_kwargs = {
                "activation_fn": nn.Tanh if cfg["activation"] == "tanh" else nn.ReLU,
                "net_arch": {"pi": cfg["hidden_sizes"], "vf": cfg["hidden_sizes"]},
            }
        else:
            policy_kwargs = {
                "net_arch": cfg["hidden_sizes"],
                "activation_fn": nn.Tanh if cfg["activation"] == "tanh" else nn.ReLU,
            }

        lr = float(cfg.get("learning_rate", 3e-4))
        t0 = time.perf_counter()
        if resume is not None:
            model = restore_sb3_checkpoint(resume, vec_env, device=device)
        else:
            env = VecNormalize(vec_env, gamma=cfg["gamma"], clip_obs=cfg["clip_obs"],
                               clip_reward=cfg["clip_reward"], epsilon=cfg["normalize_epsilon"]) \
                if cfg["use_vec_normalize"] else vec_env
            if algo_name == "ppo":
                n_steps = cfg["n_steps"]
                batch_size = cfg["batch_size"]
                model = PPO(
                    policy_name,
                    env,
                    learning_rate=lr,
                    n_steps=n_steps,
                    batch_size=batch_size,
                    n_epochs=int(cfg.get("n_epochs", 6)),
                    gamma=float(cfg.get("gamma", 0.99)),
                    gae_lambda=cfg["gae_lambda"],
                    clip_range=cfg["clip_range"],
                    ent_coef=cfg["ent_coef"], vf_coef=cfg["vf_coef"], max_grad_norm=cfg["max_grad_norm"],
                    normalize_advantage=cfg["normalize_advantage"], target_kl=cfg["target_kl"],
                    policy_kwargs=policy_kwargs,
                    device=device,
                    seed=seed,
                    verbose=0,
                )
            elif algo_name == "sac":
                model = SAC(
                    policy_name,
                    env,
                    learning_rate=lr,
                    buffer_size=int(cfg.get("buffer_size", 50000)),
                    batch_size=int(cfg.get("batch_size", 128)),
                    learning_starts=cfg["learning_starts"],
                    gamma=cfg["gamma"],
                    train_freq=cfg["train_freq"],
                    gradient_steps=cfg["gradient_steps"],
                    tau=cfg["tau"], ent_coef=cfg["ent_coef"], target_entropy=cfg["target_entropy"],
                    target_update_interval=cfg["target_update_interval"],
                    policy_kwargs=policy_kwargs,
                    device=device,
                    seed=seed,
                    verbose=0,
                )
            elif algo_name == "td3":
                model = TD3(
                    policy_name,
                    env,
                    learning_rate=lr,
                    buffer_size=int(cfg.get("buffer_size", 50000)),
                    batch_size=int(cfg.get("batch_size", 128)),
                    learning_starts=cfg["learning_starts"],
                    gamma=cfg["gamma"],
                    train_freq=cfg["train_freq"],
                    gradient_steps=cfg["gradient_steps"],
                    tau=cfg["tau"], policy_delay=cfg["policy_delay"], target_policy_noise=cfg["target_policy_noise"],
                    target_noise_clip=cfg["target_noise_clip"],
                    policy_kwargs=policy_kwargs,
                    device=device,
                    seed=seed,
                    verbose=0,
                )
            else:
                raise ValueError(f"不支持的 SB3 算法：{algo_name}")

        if parent is not None:
            _initialize_actor(model, parent)

        # 兼容旧实验传入的独立示范文件。
        bc_path = cfg.get("bc_demos", "")
        if resume is None and bc_path and obs_mode != "bev" and algo_name == "ppo":
            if cfg["action_mode"] != "direct":
                print(f"[BC] 跳过直接控制示范热启动：当前 action_mode={cfg['action_mode']!r} 与 direct 示范动作语义不一致", flush=True)
            else:
                with np.load(bc_path, allow_pickle=False) as demo:
                    obs_t = torch.tensor(demo["obs"], dtype=torch.float32, device=model.device)
                    act_t = torch.tensor(demo["actions"], dtype=torch.float32, device=model.device)
                opt = torch.optim.Adam(model.policy.parameters(), lr=1e-3)
                for _ in range(int(cfg.get("bc_epochs", 25))):
                    opt.zero_grad()
                    feat = model.policy.extract_features(obs_t)
                    latent_pi = model.policy.mlp_extractor.forward_actor(feat)
                    pred = torch.clamp(model.policy.action_net(latent_pi), -1.0, 1.0)
                    loss = nn.functional.mse_loss(pred, act_t)
                    loss.backward()
                    opt.step()

        total_steps = int(cfg["timesteps"])
        eval_cb = None
        eval_freq = int(cfg.get("eval_freq", 0))
        if eval_freq > 0:
            cat = load_scenario_catalog()
            eval_ids = [s.strip() for s in str(cfg.get("eval_scenarios", "workzone_lane_drop,split_mu_emergency_avoid,highway_cutin_wet")).split(",") if s.strip() in cat]
            if eval_ids:
                eval_scfg = SensorConfig(
                    mode=cfg["sensor_mode"],
                    latency_steps=int(cfg.get("latency_steps", 0)),
                    enable_lidar=(cfg["obs_mode"] == "lidar"),
                    enable_bev=(cfg["obs_mode"] == "bev"),
                )
                eval_cb = _SILEvalCallback([cat[sid] for sid in eval_ids], eval_scfg, eval_freq)

        start_steps = model.num_timesteps
        if eval_cb is not None:
            eval_cb.next_eval += start_steps
        model.learn(total_timesteps=total_steps, callback=eval_cb, progress_bar=False,
                    reset_num_timesteps=resume is None)
        if eval_cb is not None and (not eval_cb.curve or eval_cb.curve[-1]["timesteps"] < int(model.num_timesteps)):
            eval_cb._run_eval()
        elapsed = time.perf_counter() - t0

        out_dir.mkdir(parents=True, exist_ok=True)
        zip_path = out_dir / f"{algo_name}_{obs_mode}_{cfg['action_mode']}.zip"
        model.save(str(zip_path))

        npz_exported = False
        npz_path = out_dir / "policy_numpy.npz"
        meta = {
            "backend": "sb3",
            "algo": algo_name,
            "vec_env": vec_mode,
            "obs_mode": obs_mode,
            "action_mode": cfg["action_mode"],
            "sensor_mode": cfg["sensor_mode"],
            "scenarios": cfg["scenarios"],
            "timesteps": model.num_timesteps,
            "start_timesteps": start_steps,
            "device": str(model.device),
            "cuda_name": torch.cuda.get_device_name(0) if torch.cuda.is_available() else "cpu",
            "elapsed_s": round(elapsed, 2),
            "steps_per_sec": round(total_steps / max(0.05, elapsed), 1),
            "model_zip": str(zip_path),
        }
        if eval_cb is not None and eval_cb.curve:
            meta["best_eval_score"] = eval_cb.best_score
            meta["best_model_zip"] = str(out_dir / "best_model.zip")
            meta["eval_curve"] = eval_cb.curve
            (out_dir / "training_curve.json").write_text(json.dumps(eval_cb.curve, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            with (out_dir / "training_curve.csv").open("w", newline="", encoding="utf-8") as fh:
                w = csv.DictWriter(fh, fieldnames=["timesteps", "mean_score", "pass_rate_pct", "collisions", "elapsed_s"])
                w.writeheader()
                w.writerows(eval_cb.curve)
            _plot_learning_curve(eval_cb.curve, out_dir / "learning_curve.png", f"{algo_name.upper()} ({obs_mode} / {cfg['action_mode']})")
        if obs_mode != "bev":
            npz_exported = export_sb3_mlp_to_npz(model, npz_path, meta)
            if npz_exported:
                meta["policy_numpy"] = str(npz_path)

        checkpoint = save_sb3_checkpoint(
            model, exp_id, root, export_actor=export_sb3_mlp_to_npz if obs_mode != "bev" else None,
            metrics={"timesteps": model.num_timesteps, "elapsed_s": elapsed,
                     **({"mean_score": eval_cb.curve[-1]["mean_score"]} if eval_cb else {})},
        )
        meta["checkpoint"] = str(checkpoint)
        (out_dir / "run_meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return meta
    finally:
        vec_env.close()


def _train_numpy_es(cfg: dict, out_dir: Path, *, parent: NumpyMLPModel | None = None) -> dict:
    """纯 NumPy 多线程自然进化策略（OpenAI-ES 风格），零 PyTorch 依赖。"""
    if cfg["obs_mode"] == "bev":
        raise ValueError("纯 NumPy 后端暂不支持 BEV 图像输入，请使用 --backend sb3")
    sensor_cfg = SensorConfig(
        mode=cfg["sensor_mode"],
        latency_steps=int(cfg.get("latency_steps", 0)),
        enable_lidar=(cfg["obs_mode"] == "lidar"),
    )
    probe = ADSUniversalGymEnv(
        scenarios=cfg["scenarios"],
        sensor_config=sensor_cfg,
        obs_mode=cfg["obs_mode"],
        action_mode=cfg["action_mode"],
        seed=int(cfg.get("seed", 42)),
    )
    obs_dim = int(probe.observation_space.shape[0])
    probe.close()

    rng = np.random.default_rng(int(cfg.get("seed", 42)))
    base_model = parent or NumpyMLPModel.random_init(
        obs_dim, act_dim=2, hidden=cfg["hidden_sizes"][0], seed=cfg["seed"], hidden_act=cfg["activation"],
    )
    theta = base_model.to_flat()
    pop = cfg["population"]
    gens = cfg["generations"]
    sigma = float(cfg.get("sigma", 0.08))
    lr = float(cfg.get("learning_rate", 0.04))
    workers = max(1, int(cfg.get("n_envs", 4)))
    max_ep_steps = int(cfg.get("max_ep_steps", 240))

    def eval_candidate(args_tuple: tuple[np.ndarray, int]) -> tuple[float, int]:
        w_flat, ep_seed = args_tuple
        pol = base_model.load_flat(w_flat)
        env = ADSUniversalGymEnv(
            scenarios=cfg["scenarios"],
            sensor_config=sensor_cfg,
            obs_mode=cfg["obs_mode"],
            action_mode=cfg["action_mode"],
            seed=ep_seed,
        )
        try:
            obs, _ = env.reset(seed=ep_seed)
            total_r = 0.0
            for step in range(1, max_ep_steps + 1):
                act, _ = pol.predict(obs, deterministic=True)
                obs, r, term, trunc, _ = env.step(act)
                total_r += float(r)
                if term or trunc:
                    break
            return total_r, step
        finally:
            env.close()

    t0 = time.perf_counter()
    best_r = -1e9
    best_theta = theta.copy()
    history: list[dict] = []
    timesteps = 0
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for gen in range(gens):
            eps = rng.normal(0.0, 1.0, size=(pop, theta.size)).astype(np.float32)
            ep_seed = int(cfg.get("seed", 42)) + gen * 17
            jobs = [(theta + sigma * eps[i], ep_seed) for i in range(pop)]
            scores, steps = zip(*pool.map(eval_candidate, jobs), strict=True)
            rewards = np.asarray(scores, dtype=np.float32)
            timesteps += sum(steps)
            idx_best = int(np.argmax(rewards))
            if float(rewards[idx_best]) > best_r:
                best_r = float(rewards[idx_best])
                best_theta = (theta + sigma * eps[idx_best]).copy()
            std_r = float(np.std(rewards))
            if std_r > 1e-6:
                adv = (rewards - float(np.mean(rewards))) / std_r
                grad = (eps.T @ adv) / (pop * sigma)
                theta = theta + lr * grad.astype(np.float32)
            history.append({"gen": gen, "mean_reward": round(float(np.mean(rewards)), 2), "best_reward": round(best_r, 2)})

    elapsed = time.perf_counter() - t0
    out_dir.mkdir(parents=True, exist_ok=True)
    npz_path = out_dir / "policy_numpy.npz"
    meta = {
        "backend": "numpy",
        "algo": "es",
        "obs_mode": cfg["obs_mode"],
        "action_mode": cfg["action_mode"],
        "sensor_mode": cfg["sensor_mode"],
        "scenarios": cfg["scenarios"],
        "generations": gens,
        "population": pop,
        "best_reward": round(best_r, 2),
        "elapsed_s": round(elapsed, 2),
        "policy_numpy": str(npz_path),
        "history": history,
        "timesteps": timesteps,
        "rng_state": rng.bit_generator.state,
    }
    base_model.load_flat(best_theta).save_npz(npz_path, meta=meta)
    (out_dir / "run_meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return meta


ALGORITHM_PRESETS = {
    "bc": {
        "recommended": {"bc_epochs": 80, "learning_rate": 0.001, "hidden_sizes": [64, 64]},
        "conservative": {"bc_epochs": 120, "learning_rate": 0.0003, "hidden_sizes": [64, 64]},
        "fast": {"bc_epochs": 20, "learning_rate": 0.002, "hidden_sizes": [32, 32]},
    },
    "dagger": {
        "recommended": {"bc_epochs": 60, "learning_rate": 0.001, "hidden_sizes": [64, 64], "dagger_rounds": 4},
        "conservative": {"bc_epochs": 100, "learning_rate": 0.0003, "hidden_sizes": [64, 64], "dagger_rounds": 6},
        "fast": {"bc_epochs": 16, "learning_rate": 0.002, "hidden_sizes": [32, 32], "dagger_rounds": 2},
    },
    "ppo": {
        "recommended": {"timesteps": 4096, "n_steps": 256, "batch_size": 128, "n_epochs": 6, "learning_rate": 0.0003},
        "conservative": {"timesteps": 8192, "n_steps": 512, "batch_size": 128, "n_epochs": 8, "learning_rate": 0.0001},
        "fast": {"timesteps": 1024, "n_steps": 64, "batch_size": 64, "n_epochs": 3, "learning_rate": 0.0005},
    },
    "sac": {
        "recommended": {"timesteps": 8192, "buffer_size": 50000, "batch_size": 128, "learning_starts": 256,
                        "learning_rate": 0.0003, "gradient_steps": 1},
        "conservative": {"timesteps": 16384, "buffer_size": 100000, "batch_size": 256, "learning_starts": 1024,
                         "learning_rate": 0.0001, "gradient_steps": 2},
        "fast": {"timesteps": 1024, "buffer_size": 4096, "batch_size": 64, "learning_starts": 64,
                 "learning_rate": 0.0005, "gradient_steps": 1},
    },
    "td3": {
        "recommended": {"timesteps": 8192, "buffer_size": 50000, "batch_size": 128, "learning_starts": 256,
                        "learning_rate": 0.0003, "gradient_steps": 1},
        "conservative": {"timesteps": 16384, "buffer_size": 100000, "batch_size": 256, "learning_starts": 1024,
                         "learning_rate": 0.0001, "gradient_steps": 2},
        "fast": {"timesteps": 1024, "buffer_size": 4096, "batch_size": 64, "learning_starts": 64,
                 "learning_rate": 0.0005, "gradient_steps": 1},
    },
    "es": {
        "recommended": {"population": 12, "generations": 8, "sigma": 0.08, "learning_rate": 0.04, "max_ep_steps": 240},
        "conservative": {"population": 24, "generations": 12, "sigma": 0.04, "learning_rate": 0.02, "max_ep_steps": 360},
        "fast": {"population": 4, "generations": 2, "sigma": 0.10, "learning_rate": 0.05, "max_ep_steps": 120},
    },
}
SB3_ALGOS = ("ppo", "sac", "td3")
OBS_CONTRACTS = {
    "vector": "ads-vector-72d-v1", "highway44": "obs-44d-v2",
    "lidar": "ads-lidar-v1", "bev": "ads-bev-v1",
}
ACTION_CONTRACTS = {
    "direct": "direct-2d-v1", "residual_frenet": "residual-frenet-2d-v1", "high_level": "ads-high-level-2d-v1",
}


def experiment_config(algo: str, preset: str, overrides: dict | None = None) -> dict:
    sb3 = algo in SB3_ALGOS
    cfg = {
        "algo": algo, "backend": "sb3" if sb3 else "numpy", "device": "cpu",
        "scenarios": "procedural_highway_mix,highway_cutin_dry,workzone_lane_drop",
        "obs_mode": "vector", "action_mode": "residual_frenet" if sb3 else "direct",
        "sensor_mode": "ideal", "latency_steps": 0, "seed": 42, "n_envs": 1, "vec_env": "dummy",
        "use_vec_normalize": sb3, "clip_obs": 10.0, "clip_reward": 10.0, "normalize_epsilon": 1e-8,
        "gamma": 0.99, "hidden_sizes": [64, 64] if algo not in ("sac", "td3") else [128, 128],
        "activation": "relu" if algo in ("sac", "td3") else "tanh",
        "eval_freq": 0, "eval_scenarios": "workzone_lane_drop,split_mu_emergency_avoid,highway_cutin_wet",
        "demo_episodes": 2, "demo_steps": 600, "bc_epochs": 25, "bc_learning_rate": 0.001,
    }
    if algo == "ppo":
        cfg.update(gae_lambda=0.95, clip_range=0.2, ent_coef=0.0, vf_coef=0.5, max_grad_norm=0.5,
                   normalize_advantage=True, target_kl=None)
    elif algo in ("sac", "td3"):
        cfg.update(train_freq=1, tau=0.005)
        if algo == "sac":
            cfg.update(ent_coef="auto_1.0", target_entropy=-2.0, target_update_interval=1)
        else:
            cfg.update(policy_delay=2, target_policy_noise=0.2, target_noise_clip=0.5)
    return cfg | ALGORITHM_PRESETS[algo]["recommended" if preset == "custom" else preset] | (overrides or {})


def _scenario_ids(selection: str) -> list[str]:
    catalog = load_scenario_catalog()
    if selection == "all":
        return [sid for sid, spec in catalog.items() if spec.goal.kind != "parking_slot"]
    ids = [sid.strip() for sid in selection.split(",") if sid.strip()]
    if not ids or any(sid not in catalog for sid in ids):
        raise ValueError(f"训练场景无效：{selection}")
    return ids


def collect_lab_demos(dataset_id: str, cfg: dict, *, root: Path = lab_registry.LAB_ROOT,
                      student: NumpyMLPModel | None = None) -> Path:
    if cfg["obs_mode"] not in ("vector", "highway44") or cfg["action_mode"] != "direct":
        raise ValueError("Frenet + MPC 示范需要 vector/highway44 观测和直接动作")
    scenarios = _scenario_ids(cfg["scenarios"])
    catalog = load_scenario_catalog()
    vehicle_ids = {catalog[sid].vehicle_id for sid in scenarios}
    if len(vehicle_ids) != 1:
        raise ValueError("同一数据集须使用同一车辆")
    states, actions, following, ends, seeds, applied_actions = [], [], [], [], [], []
    for index, scenario in enumerate(scenarios):
        for episode in range(cfg["demo_episodes"]):
            seed = cfg["seed"] + index * 1009 + episode * 37
            seeds.append(seed)
            env = _make_ads_env(scenario, cfg["sensor_mode"], cfg["latency_steps"], cfg["obs_mode"], "direct", seed)
            try:
                obs, _ = env.reset(seed=seed)
                for _ in range(cfg["demo_steps"]):
                    expert = env.expert_action()
                    applied = expert if student is None else student.predict(obs)[0]
                    next_obs, _, terminal, truncated, _ = env.step(applied)
                    states.append(obs)
                    actions.append(expert)
                    applied_actions.append(applied)
                    following.append(next_obs)
                    ends.append(terminal)
                    obs = next_obs
                    if terminal or truncated:
                        break
            finally:
                env.close()
    return lab_registry.save_dataset(
        dataset_id, states, actions, source="expert_mpc" if student is None else "dagger",
        obs_contract=OBS_CONTRACTS[cfg["obs_mode"]], action_contract="direct-2d-v1",
        scenarios=scenarios, vehicle_id=next(iter(vehicle_ids)), root=root, next_obs=following, terminated=ends,
        seeds=seeds, behavior_actions=applied_actions if student is not None else None,
    )


def fit_bc(obs, actions, cfg: dict, *, parent: NumpyMLPModel | None = None) -> tuple[NumpyMLPModel, float]:
    from ai.ppo_training import _Adam, _init_mlp, _mlp_backward, _mlp_forward_cache

    if parent is None:
        mean = obs.mean(axis=0, dtype=np.float64).astype(np.float32)
        std = np.maximum(obs.std(axis=0, dtype=np.float64), 0.05).astype(np.float32)
        clip, count = cfg["clip_obs"], float(len(obs))
    elif parent.obs_mean is None:
        mean = np.zeros(obs.shape[1], dtype=np.float32)
        std = np.ones(obs.shape[1], dtype=np.float32)
        clip, count = None, float(len(obs))
    else:
        mean, std, clip, count = parent.obs_mean, parent.obs_std, parent.obs_clip, parent.obs_count
    keys = ("W0", "b0", "W1", "b1", "W2", "b2")
    if parent is None:
        params = _init_mlp(obs.shape[1], *cfg["hidden_sizes"], 2, np.random.default_rng(cfg["seed"]))
    else:
        params = dict(zip(keys, (
            parent.w1.T.copy(), parent.b1.copy(), parent.w2.T.copy(), parent.b2.copy(),
            parent.w3.T.copy(), parent.b3.copy(),
        ), strict=True))
    x = (obs - mean) / std
    if clip is not None:
        x = np.clip(x, -clip, clip)
    opt = _Adam(params, lr=cfg["learning_rate"])
    squash = parent.squash_output if parent is not None else False
    relu = cfg["activation"] == "relu"
    for _ in range(cfg["bc_epochs"]):
        pred, cache = _mlp_forward_cache(x, params, tanh_out=squash, relu=relu)
        grads = _mlp_backward(2.0 / actions.size * (pred - actions), cache, params, tanh_out=squash, relu=relu)
        opt.step(params, grads)
    pred, _ = _mlp_forward_cache(x, params, tanh_out=squash, relu=relu)
    loss = float(np.mean(np.square(pred - actions)))
    return NumpyMLPModel(
        params["W0"].T, params["b0"], params["W1"].T, params["b1"], params["W2"].T, params["b2"],
        squash_output=squash, hidden_act=cfg["activation"], obs_mean=mean, obs_std=std, obs_clip=clip,
        obs_count=count,
    ), loss


def _parent_actor(folder: Path) -> tuple[NumpyMLPModel, dict]:
    from ai.policy_runtime import MLPPolicyRuntime
    from driving_systems.catalog import SCHEMA, StrategyEntry, load_model

    folder = Path(folder)
    if (folder / "checkpoint.json").exists() or folder.parent.parent.name == "checkpoints":
        meta = lab_registry.load_checkpoint_meta(folder)
        if "weights.npz" not in meta["files"]:
            raise ValueError(f"父检查点没有可移植 actor：{folder}")
        actor, _ = NumpyMLPModel.load_npz(folder / "weights.npz")
        lineage = dict(meta["lineage"], parent_experiment_id=meta["exp_id"], parent_checkpoint=str(folder.resolve()),
                       parent_strategy_id=None)
        return actor, {**meta, "lineage": lineage}

    manifest = lab_registry.read_json(folder / "strategy.json", SCHEMA)
    if manifest["id"] != folder.name:
        raise ValueError("父策略清单编号与目录不符")
    policy = load_model(StrategyEntry(folder.name, "published", folder, manifest))
    if isinstance(policy, MLPPolicyRuntime):
        policy = NumpyMLPModel(
            policy.W0.T, policy.b0, policy.W1.T, policy.b1, policy.W2.T, policy.b2,
            obs_mean=policy.obs_mean, obs_std=(None if policy.obs_std is None else 1.0 / policy._inv_safe_std),
            obs_clip=policy.obs_clip, obs_count=policy.metadata.get("obs_count"),
            hidden_act=policy.hidden_act, squash_output=policy.squash_output,
        )
    lineage = dict.fromkeys(lab_registry.LINEAGE_FIELDS) | {
        "parent_experiment_id": manifest.get("lineage", {}).get("experiment_id"),
        "parent_strategy_id": manifest["id"], "dataset_id": manifest.get("lineage", {}).get("dataset_id"),
    }
    return policy, {"obs_contract": manifest["observation_contract"], "action_contract": manifest["action_contract"],
                    "lineage": lineage, "training_seeds": manifest.get("lineage", {}).get("training_seeds", [])}


def _configure_source_contract(meta: dict, cfg: dict, overrides: dict) -> None:
    obs = "ads-vector-72d-v1" if meta["obs_contract"] == "obs-72d-v1" else meta["obs_contract"]
    for key, contract, options in (
        ("obs_mode", obs, OBS_CONTRACTS), ("action_mode", meta["action_contract"], ACTION_CONTRACTS),
    ):
        if key not in overrides:
            cfg[key] = next(mode for mode, value in options.items() if value == contract)
    _matches_contract(meta, cfg)


def _matches_contract(meta: dict, cfg: dict) -> None:
    obs = meta["obs_contract"]
    if obs == "obs-72d-v1":
        obs = "ads-vector-72d-v1"
    if obs != OBS_CONTRACTS[cfg["obs_mode"]] or meta["action_contract"] != ACTION_CONTRACTS[cfg["action_mode"]]:
        raise ValueError("父策略或数据集的观测/动作契约与子实验不一致")


def _train_imitation(cfg, exp_id, root, dataset_id, parent):
    if dataset_id is None:
        dataset_id = f"{exp_id}-expert"
        collect_lab_demos(dataset_id, cfg, root=root)
    meta, arrays = lab_registry.load_dataset(dataset_id, root=root)
    _matches_contract(meta, cfg)
    obs, actions = arrays["obs"], arrays["actions"]
    actor, loss = fit_bc(obs, actions, cfg, parent=parent)
    dataset_ids = [dataset_id]
    if cfg["algo"] == "dagger":
        for number in range(1, cfg["dagger_rounds"] + 1):
            round_id = f"{exp_id}-r{number:02d}"
            collect_lab_demos(round_id, cfg | {"seed": cfg["seed"] + 100003 * number}, root=root, student=actor)
            _, batch = lab_registry.load_dataset(round_id, root=root)
            obs = np.concatenate((obs, batch["obs"]))
            actions = np.concatenate((actions, batch["actions"]))
            actor, loss = fit_bc(obs, actions, cfg, parent=actor)
            dataset_ids.append(round_id)
    exp = lab_registry.load_experiment(exp_id, root=root)
    lab_registry.update_experiment(exp_id, root=root, lineage=dict(exp["lineage"], dataset_id=dataset_id))
    metrics = {"bc_loss": loss, "datasets": dataset_ids, "sample_count": len(obs)}
    return lab_registry.save_checkpoint(
        exp_id, len(obs), backend="numpy", root=root, metrics=metrics,
        save_artifacts=lambda folder: actor.save_npz(folder / "weights.npz", {"obs_dim": obs.shape[1]}),
        rng_state={"seed": cfg["seed"]},
    )


def _newest_valid_checkpoint(exp_id: str, *, root: Path) -> Path | None:
    """按步数倒序查找最新完好检查点，避免单个损坏新档阻断对完好旧检查点的显式恢复。"""
    candidates = lab_registry.list_checkpoints(exp_id, root=root)
    for _, folder in reversed(candidates):
        try:
            lab_registry.load_checkpoint_meta(folder)
            return folder.resolve()
        except (KeyError, OSError, TypeError, ValueError):
            continue
    return None


def run_experiment(*, algo: str | None = None, exp_id: str | None = None, preset: str | None = None,
                   root: Path = lab_registry.LAB_ROOT, overrides: dict | None = None,
                   resume: Path | None = None, fork_from: Path | None = None,
                   dataset_id: str | None = None, output: Path | None = None) -> Path:
    """训练、续训或派生实验。续训的 timesteps 表示本次追加步数。"""
    root = Path(root)
    overrides = dict(overrides or {})
    parent = checkpoint = None
    explicit_checkpoint = False
    if resume is not None:
        if fork_from is not None or dataset_id is not None:
            raise ValueError("续训须沿用原实验血缘")
        resume = Path(resume).resolve()
        if resume.parent.name == "experiments":
            checkpoint = lab_registry.latest_checkpoint(resume)
        else:
            checkpoint = resume
            explicit_checkpoint = True
        saved = lab_registry.load_checkpoint_meta(checkpoint)
        root = checkpoint.parents[2]
        exp = lab_registry.load_experiment(saved["exp_id"], root=root)
        newest_valid = (
            _newest_valid_checkpoint(saved["exp_id"], root=root)
            if explicit_checkpoint
            else lab_registry.latest_checkpoint(saved["exp_id"], root=root)
        )
        if newest_valid is not None and checkpoint != newest_valid:
            raise ValueError("续训须使用最新检查点，历史检查点可通过 fork 派生")
        cfg = exp["hyperparams"] | overrides
        if (saved["backend"] != "sb3" or (algo is not None and algo != cfg["algo"])
                or (exp_id is not None and exp_id != exp["exp_id"])
                or (preset is not None and preset != exp["preset"])
                or any(key != "timesteps" and exp["hyperparams"].get(key) != value for key, value in overrides.items())):
            raise ValueError("SB3 续训只允许修改本次追加的 timesteps")
        exp_id = exp["exp_id"]
        folder = root / "experiments" / exp_id
    else:
        algo = algo or "ppo"
        preset = preset or ("custom" if overrides else "recommended")
        cfg = experiment_config(algo, preset, overrides)
        if cfg["backend"] != ("sb3" if algo in SB3_ALGOS else "numpy"):
            raise ValueError("算法与训练后端不兼容")
        if cfg["obs_mode"] not in OBS_CONTRACTS or cfg["action_mode"] not in ACTION_CONTRACTS:
            raise ValueError("未知观测/动作模式")
        lineage = dict.fromkeys(lab_registry.LINEAGE_FIELDS)
        if fork_from is not None:
            parent, info = _parent_actor(fork_from)
            _configure_source_contract(info, cfg, overrides)
            lineage = info["lineage"]
            cfg["parent_training_seeds"] = info.get("training_seeds", [])
            cfg.update(hidden_sizes=[len(parent.b1), len(parent.b2)], activation=parent.hidden_act)
            if parent.obs_clip is not None:
                cfg["clip_obs"] = parent.obs_clip
        if dataset_id is not None:
            data_meta, data = lab_registry.load_dataset(dataset_id, root=root)
            if parent is None:
                _configure_source_contract(data_meta, cfg, overrides)
            else:
                _matches_contract(data_meta, cfg)
            if algo in SB3_ALGOS:
                parent, _ = fit_bc(
                    data["obs"], data["actions"], cfg | {"learning_rate": cfg["bc_learning_rate"]}, parent=parent,
                )
        lineage["dataset_id"] = dataset_id or lineage["dataset_id"]
        exp_id = exp_id or f"{algo}-{datetime.now(UTC):%Y%m%d-%H%M%S-%f}"
        if cfg["device"] == "auto":
            import torch

            cfg["device"] = "cuda" if torch.cuda.is_available() and algo in ("sac", "td3") else "cpu"
        if algo == "ppo":
            cfg["batch_size"] = min(cfg["batch_size"], cfg["n_steps"] * cfg["n_envs"])
        if cfg.get("bc_demos"):
            cfg["bc_demos"] = str(Path(cfg["bc_demos"]).resolve())
        git_commit = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=REPO_ROOT, text=True).strip()
        folder = lab_registry.create_experiment(
            exp_id, algorithm="DAgger" if algo == "dagger" else algo.upper(), preset=preset, hyperparams=cfg,
            obs_contract=OBS_CONTRACTS[cfg["obs_mode"]], action_contract=ACTION_CONTRACTS[cfg["action_mode"]],
            scenarios=_scenario_ids(cfg["scenarios"]), seed=cfg["seed"], git_commit=git_commit, lineage=lineage,
            root=root,
        )

    if any(cfg[key] <= 0 for key in ("n_envs", "bc_epochs", "demo_episodes", "demo_steps")) or any(
        key in cfg and cfg[key] <= 0 for key in ("timesteps", "dagger_rounds")
    ):
        raise ValueError("训练步数、环境数、回合数和迭代数须为正数")
    print(json.dumps(cfg, ensure_ascii=False, indent=2), flush=True)
    output = folder if output is None else Path(output)
    with lab_registry.training_lock(folder):
        if checkpoint is not None:
            newest_valid = (
                _newest_valid_checkpoint(exp_id, root=root)
                if explicit_checkpoint
                else lab_registry.latest_checkpoint(exp_id, root=root)
            )
            if newest_valid is not None and checkpoint != newest_valid:
                raise ValueError("实验已有更新的检查点")
        lab_registry.update_experiment(exp_id, root=root, status="training")
        try:
            if cfg["algo"] in SB3_ALGOS:
                result = _train_sb3(cfg, output, exp_id=exp_id, root=root, resume=checkpoint, parent=parent)
                return Path(result["checkpoint"])
            if cfg["algo"] in ("bc", "dagger"):
                return _train_imitation(cfg, exp_id, root, dataset_id, parent)
            result = _train_numpy_es(cfg, output, parent=parent)
            weight = Path(result["policy_numpy"])
            return lab_registry.save_checkpoint(
                exp_id, result["timesteps"], backend="numpy", root=root,
                save_artifacts=lambda pending: (pending / "weights.npz").write_bytes(weight.read_bytes()),
                rng_state=result["rng_state"], metrics={"best_reward": result["best_reward"]},
            )
        except Exception:
            lab_registry.update_experiment(exp_id, root=root, status="failed")
            raise


def main() -> None:
    parser = argparse.ArgumentParser(description="CoastalDrive Lab 智驾训练")
    parser.add_argument("--config", type=Path)
    parser.add_argument("--backend", choices=("sb3", "numpy"))
    parser.add_argument("--algo", choices=ALGORITHM_PRESETS)
    parser.add_argument("--device", choices=("auto", "cuda", "cpu"))
    parser.add_argument("--scenarios")
    parser.add_argument("--obs-mode", choices=OBS_CONTRACTS)
    parser.add_argument("--action-mode", choices=ACTION_CONTRACTS)
    parser.add_argument("--sensor-mode", choices=("ideal", "realistic"))
    for key in ("timesteps", "n-envs", "seed", "eval-freq", "dagger-rounds"):
        parser.add_argument(f"--{key}", type=int)
    parser.add_argument("--vec-env", choices=("dummy", "subproc"))
    parser.add_argument("--bc-demos")
    demos = parser.add_mutually_exclusive_group()
    demos.add_argument("--collect-demos", nargs="?", const=True, type=Path, help="采集 Frenet+MPC 专家示范")
    demos.add_argument("--telemetry-record", type=Path, help="导入 UE5 实驾 experiment.json 或记录目录")
    parser.add_argument("--road-seed", type=int, help="旧版实驾记录的道路种子")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--lab-root", type=Path, default=lab_registry.LAB_ROOT)
    parser.add_argument("--exp-id")
    parser.add_argument("--preset", choices=("recommended", "conservative", "fast"))
    parser.add_argument("--use-vec-normalize", action=argparse.BooleanOptionalAction, default=None)
    choices = parser.add_mutually_exclusive_group()
    choices.add_argument("--resume", type=Path)
    choices.add_argument("--fork-from", type=Path)
    parser.add_argument("--dataset-id")
    args = vars(parser.parse_args())
    config = lab_registry.read_json(args.pop("config")) if args["config"] else {}
    args.pop("config", None)
    default_algo = config.pop("algo", None)
    algo = args.pop("algo") or default_algo
    if algo is None and (args["backend"] or config.get("backend")) == "numpy" and not args["resume"]:
        algo = "es"
    dataset_id = args.pop("dataset_id")
    collect = args.pop("collect_demos")
    telemetry = args.pop("telemetry_record")
    road_seed = args.pop("road_seed")
    options = {key: args.pop(key) for key in ("exp_id", "preset", "resume", "fork_from", "output")}
    root = args.pop("lab_root")
    config.update({key: value for key, value in args.items() if value is not None})
    if telemetry is not None:
        if dataset_id is None:
            parser.error("--telemetry-record 须指定 --dataset-id")
        print(lab_registry.convert_telemetry_to_dataset(telemetry, dataset_id, root=root, road_seed=road_seed))
        return
    if collect is not None:
        cfg = experiment_config(algo or "bc", options["preset"] or "recommended", config)
        if dataset_id:
            folder = collect_lab_demos(dataset_id, cfg, root=root)
            if isinstance(collect, Path):
                collect.parent.mkdir(parents=True, exist_ok=True)
                collect.write_bytes((folder / "transitions.npz").read_bytes())
            print(folder)
        elif isinstance(collect, Path):
            sensor = SensorConfig(mode=cfg["sensor_mode"], latency_steps=cfg["latency_steps"],
                                  enable_lidar=cfg["obs_mode"] == "lidar")
            collect_expert_demos(cfg["scenarios"], cfg["obs_mode"], sensor, collect)
        else:
            parser.error("--collect-demos 须指定 --dataset-id 或输出路径")
        return
    print(run_experiment(algo=algo, root=root, dataset_id=dataset_id, overrides=config, **options))



if __name__ == "__main__":
    main()
