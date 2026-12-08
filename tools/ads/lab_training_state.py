"""SB3 检查点中的仿真回合、归一化状态与随机数状态。"""

import random
from base64 import b64decode, b64encode
from pathlib import Path

import numpy as np

from ads import lab_registry


def _tensor_bytes(tensor) -> str:
    return b64encode(tensor.cpu().numpy().tobytes()).decode("ascii")


def save_sb3_checkpoint(model, exp_id: str, root: Path, *, export_actor, metrics: dict) -> Path:
    import torch

    vec = model.get_vec_normalize_env()
    numpy_state = np.random.get_state()
    state = {
        "python": random.getstate(),
        "numpy": [numpy_state[0], numpy_state[1].tolist(), *numpy_state[2:]],
        "torch": _tensor_bytes(torch.get_rng_state()),
        "cuda": [_tensor_bytes(value) for value in torch.cuda.get_rng_state_all()]
        if model.device.type == "cuda" else [],
        "environments": model.get_env().env_method("checkpoint_state"),
        "vec_returns": None if vec is None else vec.returns.tolist(),
    }

    def save_artifacts(folder):
        model.save(folder / "model.zip")
        if vec is not None:
            vec.save(folder / "vec_normalize.pkl")
        if model.__class__.__name__ in ("SAC", "TD3"):
            model.save_replay_buffer(folder / "replay_buffer.pkl")
        if export_actor is not None:
            export_actor(model, folder / "weights.npz", {})

    return lab_registry.save_checkpoint(
        exp_id, model.num_timesteps, backend="sb3", save_artifacts=save_artifacts,
        rng_state=state, metrics=metrics, root=root,
    )


def restore_sb3_checkpoint(folder: Path, vec_env, *, device: str = "cpu"):
    import torch
    from stable_baselines3 import PPO, SAC, TD3
    from stable_baselines3.common.vec_env import VecNormalize

    folder = Path(folder)
    meta = lab_registry.load_checkpoint_meta(folder)
    if meta["backend"] != "sb3":
        raise ValueError("仅 SB3 检查点支持恢复优化器与回合")
    state = lab_registry.read_json(folder / "rng_state.json")
    if len(state["environments"]) != vec_env.num_envs:
        raise ValueError("检查点环境数量与续训配置不符")
    env = VecNormalize.load(folder / "vec_normalize.pkl", vec_env) if meta["has_vec_normalize"] else vec_env
    cls = {"PPO": PPO, "SAC": SAC, "TD3": TD3}[meta["algorithm"]]
    model = cls.load(folder / "model.zip", env=env, device=device, force_reset=False)
    if model.num_timesteps != meta["timesteps"] or model._last_obs is None:
        raise ValueError("SB3 模型步数或回合状态与检查点不符")
    if meta["has_replay_buffer"]:
        model.load_replay_buffer(folder / "replay_buffer.pkl", truncate_last_traj=False)
    observations = [
        vec_env.env_method("restore_checkpoint_state", slot, indices=index)[0]
        for index, slot in enumerate(state["environments"])
    ]
    if isinstance(observations[0], dict):
        obs = {key: np.stack([row[key] for row in observations]) for key in observations[0]}
    else:
        obs = np.stack(observations)
    if meta["has_vec_normalize"]:
        env.returns[:] = state["vec_returns"]
        env.old_obs = obs
        obs = env.normalize_obs(obs)
    pairs = (
        [(obs[key], model._last_obs[key]) for key in obs]
        if isinstance(obs, dict) else [(obs, model._last_obs)]
    )
    if any(not np.array_equal(current, saved) for current, saved in pairs):
        raise ValueError("重放原生回合后观测与 SB3 检查点不一致")
    py_state = state["python"]
    random.setstate((py_state[0], tuple(py_state[1]), py_state[2]))
    name, keys, pos, has_gauss, cached = state["numpy"]
    np.random.set_state((name, np.array(keys, dtype=np.uint32), pos, has_gauss, cached))
    torch.set_rng_state(torch.from_numpy(np.frombuffer(b64decode(state["torch"]), dtype=np.uint8).copy()))
    if state["cuda"]:
        if model.device.type != "cuda" or len(state["cuda"]) != torch.cuda.device_count():
            raise ValueError("CUDA 续训设备与检查点不匹配")
        torch.cuda.set_rng_state_all([
            torch.from_numpy(np.frombuffer(b64decode(value), dtype=np.uint8).copy()) for value in state["cuda"]
        ])
    elif model.device.type == "cuda":
        raise ValueError("CPU 检查点须在 CPU 上精确续训")
    return model
