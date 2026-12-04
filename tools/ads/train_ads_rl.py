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
import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path

import numpy as np

# Windows 下以 CLI 启动 SB3 训练时需先初始化 PyTorch CUDA 运行时，再加载 C++20 MinGW fast_game_engine.dll
if __name__ == "__main__" and ("--backend" not in sys.argv or "numpy" not in sys.argv):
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
from ads.gym_env import ADSUniversalGymEnv, encode_ego_compact, encode_vector_obs
from ads.perception import LIDAR_MAX_RANGE_M, LIDAR_RAYS, SensorConfig, SensorModel
from ads.planners.frenet_lattice import FrenetLatticePlanner
from ads.scenario import ADSWorld, load_scenario_catalog


class NumpyMLPModel:
    """零 PyTorch 依赖的两层 Tanh MLP 推理器，兼容 SB3 的 .predict(obs, deterministic=True) 契约。"""

    def __init__(self, w1: np.ndarray, b1: np.ndarray, w2: np.ndarray, b2: np.ndarray, w3: np.ndarray, b3: np.ndarray) -> None:
        self.w1 = np.asarray(w1, dtype=np.float32)
        self.b1 = np.asarray(b1, dtype=np.float32)
        self.w2 = np.asarray(w2, dtype=np.float32)
        self.b2 = np.asarray(b2, dtype=np.float32)
        self.w3 = np.asarray(w3, dtype=np.float32)
        self.b3 = np.asarray(b3, dtype=np.float32)

    @classmethod
    def random_init(cls, obs_dim: int, act_dim: int = 2, hidden: int = 64, seed: int = 0) -> NumpyMLPModel:
        rng = np.random.default_rng(seed)
        return cls(
            w1=rng.normal(0.0, 1.0 / np.sqrt(obs_dim), (hidden, obs_dim)).astype(np.float32),
            b1=np.zeros(hidden, dtype=np.float32),
            w2=rng.normal(0.0, 1.0 / np.sqrt(hidden), (hidden, hidden)).astype(np.float32),
            b2=np.zeros(hidden, dtype=np.float32),
            w3=rng.normal(0.0, 0.05, (act_dim, hidden)).astype(np.float32),
            b3=np.zeros(act_dim, dtype=np.float32),
        )

    def predict(self, obs: np.ndarray, deterministic: bool = True) -> tuple[np.ndarray, None]:
        del deterministic
        x = np.asarray(obs, dtype=np.float32).reshape(-1)
        h1 = np.tanh(self.w1 @ x + self.b1)
        h2 = np.tanh(self.w2 @ h1 + self.b2)
        out = np.tanh(self.w3 @ h2 + self.b3)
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
        return NumpyMLPModel(*arrs)

    def save_npz(self, path: Path, meta: dict | None = None) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        np.savez(
            path,
            w1=self.w1,
            b1=self.b1,
            w2=self.w2,
            b2=self.b2,
            w3=self.w3,
            b3=self.b3,
            meta_json=np.array(json.dumps(meta or {}, ensure_ascii=False)),
        )

    @classmethod
    def load_npz(cls, path: Path) -> tuple[NumpyMLPModel, dict]:
        data = np.load(path, allow_pickle=False)
        meta = json.loads(str(data["meta_json"])) if "meta_json" in data else {}
        return cls(data["w1"], data["b1"], data["w2"], data["b2"], data["w3"], data["b3"]), meta


def export_sb3_mlp_to_npz(model, out_path: Path, meta: dict) -> bool:
    """将 SB3 MlpPolicy（PPO）的 actor 线性层无损导出为纯 NumPy .npz 权重。"""
    try:
        policy = model.policy
        net = policy.mlp_extractor.policy_net
        linear_layers = [m for m in net if hasattr(m, "weight") and hasattr(m, "bias")]
        act_layer = policy.action_net
        if len(linear_layers) != 2 or not hasattr(act_layer, "weight"):
            return False
        w1 = linear_layers[0].weight.detach().cpu().numpy().astype(np.float32)
        b1 = linear_layers[0].bias.detach().cpu().numpy().astype(np.float32)
        w2 = linear_layers[1].weight.detach().cpu().numpy().astype(np.float32)
        b2 = linear_layers[1].bias.detach().cpu().numpy().astype(np.float32)
        w3 = act_layer.weight.detach().cpu().numpy().astype(np.float32)
        b3 = act_layer.bias.detach().cpu().numpy().astype(np.float32)
        NumpyMLPModel(w1, b1, w2, b2, w3, b3).save_npz(out_path, meta=meta)
        return True
    except (AttributeError, RuntimeError, TypeError, ValueError):
        return False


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
    from stable_baselines3.common.torch_layers import BaseFeaturesExtractor
    from stable_baselines3.common.vec_env import DummyVecEnv
    from torch import nn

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

    sensor_cfg = SensorConfig(
        mode=cfg["sensor_mode"],
        latency_steps=int(cfg.get("latency_steps", 0)),
        enable_lidar=(cfg["obs_mode"] == "lidar"),
        enable_bev=(cfg["obs_mode"] == "bev"),
    )
    n_envs = max(1, int(cfg.get("n_envs", 4)))
    seed = int(cfg.get("seed", 42))

    def make_env(idx: int):
        def _init():
            return ADSUniversalGymEnv(
                scenarios=cfg["scenarios"],
                sensor_config=sensor_cfg,
                obs_mode=cfg["obs_mode"],
                action_mode=cfg["action_mode"],
                seed=seed + idx * 101,
            )

        return _init

    vec_env = DummyVecEnv([make_env(i) for i in range(n_envs)])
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

    # 可选行为克隆预训练热启动
    bc_path = cfg.get("bc_demos", "")
    if bc_path and obs_mode != "bev" and algo_name == "ppo":
        demo = np.load(bc_path)
        obs_t = torch.tensor(demo["obs"], dtype=torch.float32, device=model.device)
        act_t = torch.tensor(demo["actions"], dtype=torch.float32, device=model.device)
        opt = torch.optim.Adam(model.policy.parameters(), lr=1e-3)
        for _ in range(int(cfg.get("bc_epochs", 25))):
            opt.zero_grad()
            feat = model.policy.extract_features(obs_t)
            latent_pi = model.policy.mlp_extractor.forward_actor(feat)
            pred = torch.tanh(model.policy.action_net(latent_pi))
            loss = nn.functional.mse_loss(pred, act_t)
            loss.backward()
            opt.step()

    total_steps = int(cfg["timesteps"])
    model.learn(total_timesteps=total_steps, progress_bar=False)
    elapsed = time.perf_counter() - t0

    out_dir.mkdir(parents=True, exist_ok=True)
    zip_path = out_dir / f"{algo_name}_{obs_mode}_{cfg['action_mode']}.zip"
    model.save(str(zip_path))

    npz_exported = False
    npz_path = out_dir / "policy_numpy.npz"
    meta = {
        "backend": "sb3",
        "algo": algo_name,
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
    ):
        if v:
            cfg[k] = v
    if args.timesteps > 0:
        cfg["timesteps"] = args.timesteps
    if args.n_envs > 0:
        cfg["n_envs"] = args.n_envs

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
