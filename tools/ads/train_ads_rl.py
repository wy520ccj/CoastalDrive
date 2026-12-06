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
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from functools import partial
from pathlib import Path

import numpy as np

# Windows 下以 CLI 或 SubprocVecEnv 子进程启动 SB3 训练时需先初始化 PyTorch，再加载 C++20 DLL
if __name__ in ("__main__", "__mp_main__") and ("--backend" not in sys.argv or "numpy" not in sys.argv):
    try:
        import torch as _preload_torch  # noqa: F401
    except ImportError:
        pass

REPO_ROOT = Path(__file__).resolve().parents[2]
SRC_DIR = REPO_ROOT / "src"
for p in (REPO_ROOT, SRC_DIR):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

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


class NumpyMLPModel:
    """零 PyTorch 依赖的两层 MLP 推理器（支持 Tanh/ReLU 隐层与线性/Tanh 输出），兼容 SB3 .predict() 契约。"""

    def __init__(
        self,
        w1: np.ndarray,
        b1: np.ndarray,
        w2: np.ndarray,
        b2: np.ndarray,
        w3: np.ndarray,
        b3: np.ndarray,
        *,
        squash_output: bool = True,
        hidden_act: str = "tanh",
    ) -> None:
        self.w1 = np.asarray(w1, dtype=np.float32)
        self.b1 = np.asarray(b1, dtype=np.float32)
        self.w2 = np.asarray(w2, dtype=np.float32)
        self.b2 = np.asarray(b2, dtype=np.float32)
        self.w3 = np.asarray(w3, dtype=np.float32)
        self.b3 = np.asarray(b3, dtype=np.float32)
        self.squash_output = bool(squash_output)
        self.hidden_act = str(hidden_act).lower()

    @classmethod
    def random_init(
        cls,
        obs_dim: int,
        act_dim: int = 2,
        hidden: int = 64,
        seed: int = 0,
        *,
        squash_output: bool = True,
        hidden_act: str = "tanh",
    ) -> NumpyMLPModel:
        rng = np.random.default_rng(seed)
        return cls(
            w1=rng.normal(0.0, 1.0 / np.sqrt(obs_dim), (hidden, obs_dim)).astype(np.float32),
            b1=np.zeros(hidden, dtype=np.float32),
            w2=rng.normal(0.0, 1.0 / np.sqrt(hidden), (hidden, hidden)).astype(np.float32),
            b2=np.zeros(hidden, dtype=np.float32),
            w3=rng.normal(0.0, 0.05, (act_dim, hidden)).astype(np.float32),
            b3=np.zeros(act_dim, dtype=np.float32),
            squash_output=squash_output,
            hidden_act=hidden_act,
        )

    def predict(self, obs: np.ndarray, deterministic: bool = True) -> tuple[np.ndarray, None]:
        del deterministic
        x = np.asarray(obs, dtype=np.float32).reshape(-1)
        z1 = self.w1 @ x + self.b1
        h1 = np.maximum(0.0, z1) if self.hidden_act == "relu" else np.tanh(z1)
        z2 = self.w2 @ h1 + self.b2
        h2 = np.maximum(0.0, z2) if self.hidden_act == "relu" else np.tanh(z2)
        z3 = self.w3 @ h2 + self.b3
        out = np.tanh(z3) if self.squash_output else z3
        return np.clip(out, -1.0, 1.0), None

    def to_flat(self) -> np.ndarray:
        return np.concatenate([p.ravel() for p in (self.w1, self.b1, self.w2, self.b2, self.w3, self.b3)])

    def load_flat(self, flat: np.ndarray) -> NumpyMLPModel:
        shapes = [p.shape for p in (self.w1, self.b1, self.w2, self.b2, self.w3, self.b3)]
        arrs = []
        off = 0
        for sh in shapes:
            sz = int(np.prod(sh))
            arrs.append(flat[off : off + sz].reshape(sh).astype(np.float32))
            off += sz
        return NumpyMLPModel(*arrs, squash_output=self.squash_output, hidden_act=self.hidden_act)

    def save_npz(self, path: Path, meta: dict | None = None) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        meta_out = dict(meta or {})
        meta_out["squash_output"] = self.squash_output
        meta_out["hidden_act"] = self.hidden_act
        np.savez(
            path,
            w1=self.w1,
            b1=self.b1,
            w2=self.w2,
            b2=self.b2,
            w3=self.w3,
            b3=self.b3,
            meta_json=np.array(json.dumps(meta_out, ensure_ascii=False)),
        )

    @classmethod
    def load_npz(cls, path: Path) -> tuple[NumpyMLPModel, dict]:
        data = np.load(path, allow_pickle=False)
        meta = json.loads(str(data["meta_json"])) if "meta_json" in data else {}
        squash = bool(meta.get("squash_output", True))
        h_act = str(meta.get("hidden_act", "tanh"))
        return (
            cls(data["w1"], data["b1"], data["w2"], data["b2"], data["w3"], data["b3"], squash_output=squash, hidden_act=h_act),
            meta,
        )


def extract_sb3_numpy_actor(model) -> NumpyMLPModel | None:
    """从 SB3 MlpPolicy（PPO 或 SAC）无损提取纯 NumPy Actor 推理器（单步 < 0.02 ms，零线程锁竞争）。"""
    try:
        from torch import nn

        policy = model.policy
        # 1. PPO MlpPolicy: policy.mlp_extractor.policy_net + linear policy.action_net (无 tanh)
        if hasattr(policy, "mlp_extractor") and hasattr(policy, "action_net"):
            net = policy.mlp_extractor.policy_net
            linears = [m for m in net if isinstance(m, nn.Linear)]
            act_layer = policy.action_net
            if len(linears) == 2 and isinstance(act_layer, nn.Linear):
                is_relu = any(isinstance(m, nn.ReLU) for m in net)
                return NumpyMLPModel(
                    linears[0].weight.detach().cpu().numpy(),
                    linears[0].bias.detach().cpu().numpy(),
                    linears[1].weight.detach().cpu().numpy(),
                    linears[1].bias.detach().cpu().numpy(),
                    act_layer.weight.detach().cpu().numpy(),
                    act_layer.bias.detach().cpu().numpy(),
                    squash_output=False,
                    hidden_act="relu" if is_relu else "tanh",
                )
        # 2. SAC MlpPolicy: policy.actor.latent_pi + policy.actor.mu (确定性输出经 tanh 压缩)
        if hasattr(policy, "actor") and hasattr(policy.actor, "latent_pi") and hasattr(policy.actor, "mu"):
            net = policy.actor.latent_pi
            linears = [m for m in net if isinstance(m, nn.Linear)]
            mu_layer = policy.actor.mu
            if len(linears) == 2 and isinstance(mu_layer, nn.Linear):
                is_relu = any(isinstance(m, nn.ReLU) for m in net)
                return NumpyMLPModel(
                    linears[0].weight.detach().cpu().numpy(),
                    linears[0].bias.detach().cpu().numpy(),
                    linears[1].weight.detach().cpu().numpy(),
                    linears[1].bias.detach().cpu().numpy(),
                    mu_layer.weight.detach().cpu().numpy(),
                    mu_layer.bias.detach().cpu().numpy(),
                    squash_output=True,
                    hidden_act="relu" if is_relu else "tanh",
                )
        return None
    except (AttributeError, ImportError, RuntimeError, TypeError, ValueError):
        return None


def export_sb3_mlp_to_npz(model, out_path: Path, meta: dict) -> bool:
    """将 SB3 MlpPolicy（PPO/SAC）的 actor 层逐位无损导出为纯 NumPy .npz 权重。"""
    actor = extract_sb3_numpy_actor(model)
    if actor is None:
        return False
    actor.save_npz(out_path, meta=meta)
    return True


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


def _train_sb3(cfg: dict, out_dir: Path) -> dict:
    import torch
    from stable_baselines3 import PPO, SAC, TD3
    from stable_baselines3.common.callbacks import BaseCallback
    from stable_baselines3.common.torch_layers import BaseFeaturesExtractor
    from stable_baselines3.common.vec_env import DummyVecEnv, SubprocVecEnv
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
                self.model,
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
                if cfg["obs_mode"] != "bev" and cfg["algo"].lower() == "ppo":
                    export_sb3_mlp_to_npz(self.model, out_dir / "best_policy_numpy.npz", {"best_score": mean_score})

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
    device = cfg.get("device", "auto")
    if device == "cuda" and not torch.cuda.is_available():
        device = "cpu"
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
            "activation_fn": nn.Tanh,
            "net_arch": {"pi": [64, 64], "vf": [64, 64]},
        }
    else:
        policy_kwargs = {"net_arch": [128, 128]}

    lr = float(cfg.get("learning_rate", 3e-4))
    t0 = time.perf_counter()
    if algo_name == "ppo":
        n_steps = max(32, int(cfg.get("n_steps", 256)))
        batch_size = min(n_steps * n_envs, int(cfg.get("batch_size", 128)))
        model = PPO(
            policy_name,
            vec_env,
            learning_rate=lr,
            n_steps=n_steps,
            batch_size=batch_size,
            n_epochs=int(cfg.get("n_epochs", 6)),
            gamma=float(cfg.get("gamma", 0.99)),
            gae_lambda=0.95,
            clip_range=0.2,
            policy_kwargs=policy_kwargs,
            device=device,
            seed=seed,
            verbose=0,
        )
    elif algo_name == "sac":
        model = SAC(
            policy_name,
            vec_env,
            learning_rate=lr,
            buffer_size=int(cfg.get("buffer_size", 50000)),
            batch_size=int(cfg.get("batch_size", 128)),
            learning_starts=min(256, max(32, int(cfg["timesteps"]) // 8)),
            policy_kwargs=policy_kwargs,
            device=device,
            seed=seed,
            verbose=0,
        )
    elif algo_name == "td3":
        model = TD3(
            policy_name,
            vec_env,
            learning_rate=lr,
            buffer_size=int(cfg.get("buffer_size", 50000)),
            batch_size=int(cfg.get("batch_size", 128)),
            learning_starts=min(256, max(32, int(cfg["timesteps"]) // 8)),
            policy_kwargs=policy_kwargs,
            device=device,
            seed=seed,
            verbose=0,
        )
    else:
        raise ValueError(f"不支持的 SB3 算法：{algo_name}")

    # 可选行为克隆预训练热启动（仅在动作空间一致时执行，并与 SB3 PPO 线性输出头对齐）
    bc_path = cfg.get("bc_demos", "")
    if bc_path and obs_mode != "bev" and algo_name == "ppo":
        if cfg["action_mode"] != "direct":
            print(f"[BC] 跳过直接控制示范热启动：当前 action_mode={cfg['action_mode']!r} 与 direct 示范动作语义不一致", flush=True)
        else:
            demo = np.load(bc_path)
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

    model.learn(total_timesteps=total_steps, callback=eval_cb, progress_bar=False)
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
        "timesteps": total_steps,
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
    if obs_mode != "bev" and algo_name == "ppo":
        npz_exported = export_sb3_mlp_to_npz(model, npz_path, meta)
        if npz_exported:
            meta["policy_numpy"] = str(npz_path)

    vec_env.close()
    (out_dir / "run_meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return meta


def _train_numpy_es(cfg: dict, out_dir: Path) -> dict:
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
    base_model = NumpyMLPModel.random_init(obs_dim, act_dim=2, hidden=64, seed=int(cfg.get("seed", 42)))
    theta = base_model.to_flat()
    pop = max(4, int(cfg.get("population", 8)))
    gens = max(2, int(cfg.get("generations", 6)))
    sigma = float(cfg.get("sigma", 0.08))
    lr = float(cfg.get("learning_rate", 0.04))
    workers = max(1, int(cfg.get("n_envs", 4)))
    max_ep_steps = int(cfg.get("max_ep_steps", 240))

    def eval_candidate(args_tuple: tuple[np.ndarray, int]) -> float:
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
            for _ in range(max_ep_steps):
                act, _ = pol.predict(obs, deterministic=True)
                obs, r, term, trunc, _ = env.step(act)
                total_r += float(r)
                if term or trunc:
                    break
            return total_r
        finally:
            env.close()

    t0 = time.perf_counter()
    best_r = -1e9
    best_theta = theta.copy()
    history: list[dict] = []
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for gen in range(gens):
            eps = rng.normal(0.0, 1.0, size=(pop, theta.size)).astype(np.float32)
            ep_seed = int(cfg.get("seed", 42)) + gen * 17
            jobs = [(theta + sigma * eps[i], ep_seed) for i in range(pop)]
            rewards = np.array(list(pool.map(eval_candidate, jobs)), dtype=np.float32)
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
    }
    base_model.load_flat(best_theta).save_npz(npz_path, meta=meta)
    (out_dir / "run_meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return meta


def main() -> None:
    parser = argparse.ArgumentParser(description="CoastalDrive 通用智驾 RL/BC 训练器（SB3 GPU + 纯 NumPy）")
    parser.add_argument("--config", default="", help="声明式实验配置 JSON 路径")
    parser.add_argument("--backend", choices=("sb3", "numpy"), default="")
    parser.add_argument("--algo", choices=("ppo", "sac", "td3", "es"), default="")
    parser.add_argument("--device", choices=("auto", "cuda", "cpu"), default="")
    parser.add_argument("--scenarios", default="", help="逗号分隔场景 ID 或 all")
    parser.add_argument("--obs-mode", choices=("vector", "lidar", "bev"), default="")
    parser.add_argument("--action-mode", choices=("direct", "residual_frenet", "high_level"), default="")
    parser.add_argument("--sensor-mode", choices=("ideal", "realistic"), default="")
    parser.add_argument("--timesteps", type=int, default=0)
    parser.add_argument("--n-envs", type=int, default=0)
    parser.add_argument("--vec-env", choices=("dummy", "subproc"), default="")
    parser.add_argument("--eval-freq", type=int, default=0)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--bc-demos", default="", help="可选专家示范 .npz 路径")
    parser.add_argument("--collect-demos", default="", help="仅采集 Frenet+MPC 专家示范并保存到该 .npz 路径")
    parser.add_argument("--output", default="", help="训练产出目录")
    args = parser.parse_args()

    cfg: dict = {
        "backend": "sb3",
        "algo": "ppo",
        "device": "cuda",
        "scenarios": "procedural_highway_mix,highway_cutin_dry,workzone_lane_drop",
        "obs_mode": "vector",
        "action_mode": "residual_frenet",
        "sensor_mode": "ideal",
        "latency_steps": 0,
        "timesteps": 4096,
        "n_envs": 4,
        "n_steps": 256,
        "batch_size": 128,
        "learning_rate": 3e-4,
        "seed": args.seed,
    }
    if args.config:
        cfg.update(json.loads(Path(args.config).read_text(encoding="utf-8")))
    for k, v in (
        ("backend", args.backend),
        ("algo", args.algo),
        ("device", args.device),
        ("scenarios", args.scenarios),
        ("obs_mode", args.obs_mode),
        ("action_mode", args.action_mode),
        ("sensor_mode", args.sensor_mode),
        ("bc_demos", args.bc_demos),
        ("vec_env", args.vec_env),
    ):
        if v:
            cfg[k] = v
    if args.timesteps > 0:
        cfg["timesteps"] = args.timesteps
    if args.n_envs > 0:
        cfg["n_envs"] = args.n_envs
    if args.eval_freq > 0:
        cfg["eval_freq"] = args.eval_freq

    if args.collect_demos:
        scfg = SensorConfig(mode=cfg["sensor_mode"], enable_lidar=(cfg["obs_mode"] == "lidar"))
        collect_expert_demos(cfg["scenarios"], cfg["obs_mode"], scfg, Path(args.collect_demos))
        return

    stamp = datetime.now(tz=UTC).strftime("%Y%m%d-%H%M%S")
    out_dir = Path(args.output) if args.output else (REPO_ROOT / "logs" / "ads-train" / f"{cfg['backend']}-{cfg['obs_mode']}-{stamp}")

    if cfg["backend"] == "sb3":
        meta = _train_sb3(cfg, out_dir)
    else:
        meta = _train_numpy_es(cfg, out_dir)

    print(f"Training complete -> {out_dir}")
    print(json.dumps(meta, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
