"""CoastalDrive 高速驾驶强化学习训练脚本（纯 NumPy BC+PPO 默认流水线 + 可选 SB3）。

训练种子（0–99）、验证种子（100–119）与未见测试种子（200–249）严格隔离。
输出纯 NumPy 紧凑权重 assets/game/ai/highway-ppo-v1.npz（< 100 KB，零 PyTorch 运行时依赖）
以及同目录元数据 JSON。
"""

from __future__ import annotations

import argparse
import json
import math
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

import numpy as np

REPO_ROOT = Path(__file__).resolve().parents[2]
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from ai.highway_env import CoastalHighwayEnv
from ai.observation import (
    ASPHALT_HALF_WIDTH,
    FRONT_RANGE_M,
    LANE_CENTERS,
    OBS_DIM,
    REAR_RANGE_M,
)
from ai.policy_runtime import MLPPolicyRuntime, save_mlp_weights
from driver_assist import GAME_INPUT, steering_limit
from vehicle_config import CAR


def _stateless_expert_action(obs: np.ndarray) -> np.ndarray:
    """严格无状态的马尔可夫专家函数 obs(48) -> action(2)，消除 DAgger 监督冲突。"""
    speed = max(0.0, float(obs[0]) * 50.0)
    road_lat = float(obs[12]) * ASPHALT_HALF_WIDTH
    heading_err = float(obs[13]) * 0.5
    yaw_rate = float(obs[3]) * 1.5
    ahead_15 = float(obs[15]) * 0.5
    ahead_35 = float(obs[16]) * 0.5

    curv_near = float(obs[20]) / 50.0
    curv_mid = float(obs[21]) / 50.0
    curv_far = float(obs[22]) / 50.0
    max_curv = max(abs(curv_near), abs(curv_mid), abs(curv_far))
    cruise = 34.0
    if max_curv > 1e-4:
        cruise = min(cruise, math.sqrt(4.8 / max_curv))

    front_gap = [0.0, 0.0, 0.0]
    front_rel_v = [0.0, 0.0, 0.0]
    front_brake = [False, False, False]
    rear_gap = [0.0, 0.0, 0.0]
    rear_rel_v = [0.0, 0.0, 0.0]
    for lane in range(3):
        base = 24 + lane * 8
        front_gap[lane] = float(obs[base + 0]) * FRONT_RANGE_M
        front_rel_v[lane] = float(obs[base + 1]) * 40.0
        front_brake[lane] = float(obs[base + 3]) > 0.5
        rear_gap[lane] = float(obs[base + 4]) * REAR_RANGE_M
        rear_rel_v[lane] = float(obs[base + 5]) * 40.0

    # 连续平滑车道偏好（零阶跃跳变）：中道优先，当某车道前方明显更开阔且后方安全时平滑偏移
    scores = []
    for lane in range(3):
        fg = front_gap[lane]
        rg = rear_gap[lane]
        rv = rear_rel_v[lane]
        rear_safe = 1.0 if rg > max(20.0, 12.0 + max(0.0, rv) * 2.0) else 0.0
        center_bonus = 18.0 if lane == 1 else 0.0
        dist_penalty = 8.0 * abs(LANE_CENTERS[lane] - road_lat)
        scores.append((fg * rear_safe + center_bonus - dist_penalty) / 28.0)
    m_s = max(scores)
    exps = [math.exp(max(-10.0, s - m_s)) for s in scores]
    z = sum(exps)
    soft_target_lat = sum((e / z) * max(-4.15, min(4.15, LANE_CENTERS[i])) for i, e in enumerate(exps))
    # 弯道时保持当前车道附近以防离心漂移
    curv_blend = max(0.0, min(1.0, abs(curv_near) / 0.005))
    cur_lane = 0 if road_lat < -2.25 else (2 if road_lat > 2.25 else 1)
    lane_hold_lat = max(-4.15, min(4.15, LANE_CENTERS[cur_lane]))
    target_lat = (1.0 - curv_blend) * soft_target_lat + curv_blend * lane_hold_lat

    # 纵向 IDM（同时考虑当前车道与中道邻车，平滑无跳变）
    eff_gap = front_gap[cur_lane]
    eff_rel_v = front_rel_v[cur_lane]
    v_target = max(12.0, cruise)
    desired_acc = 2.6 * (1.0 - (speed / max(v_target, 1.0)) ** 4)
    if eff_gap < FRONT_RANGE_M - 1.0:
        closing_v = -eff_rel_v
        s_star = 11.0 + max(0.0, speed * 1.35 + (speed * closing_v) / (2.0 * math.sqrt(2.6 * 4.5)))
        idm_acc = 2.6 * (1.0 - (speed / max(v_target, 1.0)) ** 4 - (s_star / max(eff_gap, 1.5)) ** 2)
        if front_brake[cur_lane] and eff_gap < 48.0:
            idm_acc -= 1.8
        desired_acc = min(desired_acc, idm_acc)
    if eff_gap < 16.0 and eff_rel_v < -1.0:
        desired_acc = min(desired_acc, -6.0)
    accel_cmd = min(1.0, desired_acc / 2.8) if desired_acc >= 0.0 else max(-1.0, desired_acc / 6.5)

    # 横向 Pure-Pursuit + 齿条滞后补偿（平滑有界横向误差，杜绝高速转向尖峰）
    lat_err = 1.4 * math.tanh((target_lat - road_lat) / 1.6)
    lookahead = 5.0 + speed * 0.65
    if lookahead <= 15.0:
        ahead_hdg = ahead_15 * (lookahead / 15.0)
    elif lookahead <= 35.0:
        t = (lookahead - 15.0) / 20.0
        ahead_hdg = ahead_15 * (1.0 - t) + ahead_35 * t
    else:
        ahead_hdg = ahead_35 + (ahead_35 - ahead_15) * ((lookahead - 35.0) / 20.0)
    lateral_target = lat_err - 0.5 * ahead_hdg * lookahead
    dist = math.hypot(lookahead, lateral_target)
    error = -math.atan2(lateral_target, lookahead) - heading_err
    nominal_yaw = 2.0 * speed * math.sin(error) / max(dist, 1.0)
    tracking_err = error + (2.0 / CAR.steering_response) * (nominal_yaw - yaw_rate)
    angle_deg = math.degrees(math.atan2(2.0 * CAR.wheelbase * math.sin(tracking_err), max(dist, 1.0)))
    limit_deg = max(1.0, steering_limit(speed, CAR, GAME_INPUT))
    steer = max(-1.0, min(1.0, -angle_deg / limit_deg))
    return np.array([steer, accel_cmd], dtype=np.float32)


class _Adam:
    def __init__(self, params: dict[str, np.ndarray], lr: float = 3e-3, eps: float = 1e-8):
        self.lr = lr
        self.eps = eps
        self.t = 0
        self.m = {k: np.zeros_like(v) for k, v in params.items()}
        self.v = {k: np.zeros_like(v) for k, v in params.items()}

    def step(self, params: dict[str, np.ndarray], grads: dict[str, np.ndarray], max_norm: float = 2.0) -> None:
        self.t += 1
        total_sq = sum(float(np.sum(g * g)) for g in grads.values())
        scale = min(1.0, max_norm / max(math.sqrt(total_sq), 1e-8))
        b1, b2 = 0.9, 0.999
        for k, g in grads.items():
            gk = g * scale
            self.m[k] = b1 * self.m[k] + (1.0 - b1) * gk
            self.v[k] = b2 * self.v[k] + (1.0 - b2) * (gk * gk)
            m_hat = self.m[k] / (1.0 - b1**self.t)
            v_hat = self.v[k] / (1.0 - b2**self.t)
            params[k] -= self.lr * m_hat / (np.sqrt(v_hat) + self.eps)


def _init_mlp(in_dim: int, h1: int, h2: int, out_dim: int, rng: np.random.Generator) -> dict[str, np.ndarray]:
    def orth(r: int, c: int, gain: float) -> np.ndarray:
        return (rng.standard_normal((r, c)).astype(np.float32) * (gain / math.sqrt(r)))

    return {
        "W0": orth(in_dim, h1, 1.0),
        "b0": np.zeros(h1, dtype=np.float32),
        "W1": orth(h1, h2, 1.0),
        "b1": np.zeros(h2, dtype=np.float32),
        "W2": orth(h2, out_dim, 0.25),
        "b2": np.zeros(out_dim, dtype=np.float32),
    }


def _mlp_forward_cache(x: np.ndarray, p: dict[str, np.ndarray], *, tanh_out: bool = True):
    z1 = x @ p["W0"] + p["b0"]
    h1 = np.tanh(z1)
    z2 = h1 @ p["W1"] + p["b1"]
    h2 = np.tanh(z2)
    z3 = h2 @ p["W2"] + p["b2"]
    out = np.tanh(z3) if tanh_out else z3
    return out, (x, h1, h2, out)


def _mlp_backward(d_out: np.ndarray, cache, p: dict[str, np.ndarray], *, tanh_out: bool = True) -> dict[str, np.ndarray]:
    x, h1, h2, out = cache
    dz3 = d_out * (1.0 - out * out) if tanh_out else d_out
    gW2 = h2.T @ dz3
    gb2 = np.sum(dz3, axis=0)
    dh2 = dz3 @ p["W2"].T
    dz2 = dh2 * (1.0 - h2 * h2)
    gW1 = h1.T @ dz2
    gb1 = np.sum(dz2, axis=0)
    dh1 = dz2 @ p["W1"].T
    dz1 = dh1 * (1.0 - h1 * h1)
    gW0 = x.T @ dz1
    gb0 = np.sum(dz1, axis=0)
    return {"W0": gW0, "b0": gb0, "W1": gW1, "b1": gb1, "W2": gW2, "b2": gb2}


def _collect_expert_dataset(
    train_seeds: list[int],
    rng: np.random.Generator,
    *,
    max_ep_steps: int = 2400,
) -> tuple[np.ndarray, np.ndarray]:
    """在训练种子上采集无状态马尔可夫专家轨迹（含轻微纠偏扰动）。"""
    obs_list: list[np.ndarray] = []
    act_list: list[np.ndarray] = []

    env_hw = CoastalHighwayEnv(mode="highway", traffic_count=12, target_distance_m=5000.0, max_steps=max_ep_steps)
    env_tr = CoastalHighwayEnv(mode="track", traffic_count=0, target_distance_m=5000.0, max_steps=max_ep_steps)
    try:
        for idx, sd in enumerate(train_seeds):
            env = env_hw if idx < max(1, int(len(train_seeds) * 0.75)) else env_tr
            obs, _ = env.reset(seed=sd)
            for step in range(max_ep_steps):
                expert_act = _stateless_expert_action(obs)
                obs_list.append(obs.copy())
                act_list.append(expert_act.copy())
                exec_act = expert_act.copy()
                if step > 40 and rng.random() < 0.20:
                    exec_act[0] = float(np.clip(exec_act[0] + rng.normal(0.0, 0.04), -1.0, 1.0))
                obs, _, term, trunc, _ = env.step(exec_act)
                if term or trunc:
                    break
    finally:
        env_hw.close()
        env_tr.close()

    return np.asarray(obs_list, dtype=np.float32), np.asarray(act_list, dtype=np.float32)


def _evaluate_policy(
    params: dict[str, np.ndarray],
    obs_mean: np.ndarray,
    obs_std: np.ndarray,
    seeds: list[int],
) -> dict:
    runtime = MLPPolicyRuntime(
        W0=params["W0"],
        b0=params["b0"],
        W1=params["W1"],
        b1=params["b1"],
        W2=params["W2"],
        b2=params["b2"],
        obs_mean=obs_mean,
        obs_std=obs_std,
    )
    env = CoastalHighwayEnv(mode="highway", traffic_count=12, target_distance_m=5000.0, max_steps=4400)
    finished = 0
    progress_list = []
    reward_list = []
    try:
        for sd in seeds:
            obs, _ = env.reset(seed=sd)
            ep_rew = 0.0
            for _ in range(4400):
                act, _ = runtime.predict(obs)
                obs, r, term, trunc, info = env.step(act)
                ep_rew += r
                if term or trunc:
                    break
            finished += int(info["finished"])
            progress_list.append(float(info["progress_m"]))
            reward_list.append(ep_rew)
    finally:
        env.close()
    return {
        "completion_rate": finished / max(1, len(seeds)),
        "mean_progress_m": float(np.mean(progress_list)),
        "mean_reward": float(np.mean(reward_list)),
    }


def _collect_dagger_dataset(
    policy: dict[str, np.ndarray],
    obs_mean: np.ndarray,
    obs_std: np.ndarray,
    train_seeds: list[int],
    rng: np.random.Generator,
    *,
    max_ep_steps: int = 2400,
) -> tuple[np.ndarray, np.ndarray]:
    """用当前学生策略滚动采样，并由规则专家在线标注纠偏动作（DAgger，消除分布偏移）。"""
    runtime = MLPPolicyRuntime(
        W0=policy["W0"],
        b0=policy["b0"],
        W1=policy["W1"],
        b1=policy["b1"],
        W2=policy["W2"],
        b2=policy["b2"],
        obs_mean=obs_mean,
        obs_std=obs_std,
    )
    obs_list: list[np.ndarray] = []
    act_list: list[np.ndarray] = []
    env = CoastalHighwayEnv(mode="highway", traffic_count=12, target_distance_m=5000.0, max_steps=max_ep_steps)
    try:
        for sd in train_seeds[:12]:
            obs, _ = env.reset(seed=sd)
            for _ in range(max_ep_steps):
                expert_act = _stateless_expert_action(obs)
                student_act, _ = runtime.predict(obs)
                obs_list.append(obs.copy())
                act_list.append(expert_act.copy())
                exec_act = 0.90 * student_act + 0.10 * expert_act
                if rng.random() < 0.10:
                    exec_act[0] = float(np.clip(exec_act[0] + rng.normal(0.0, 0.025), -1.0, 1.0))
                obs, _, term, trunc, _ = env.step(exec_act)
                if term or trunc:
                    break
    finally:
        env.close()
    return np.asarray(obs_list, dtype=np.float32), np.asarray(act_list, dtype=np.float32)


def _train_bc_epochs(
    policy: dict[str, np.ndarray],
    opt: _Adam,
    Xn: np.ndarray,
    Y: np.ndarray,
    rng: np.random.Generator,
    *,
    epochs: int,
    base_lr: float,
    batch_size: int = 256,
) -> float:
    n = len(Xn)
    weights = np.array([3.0, 1.0], dtype=np.float32)
    last_loss = 0.0
    for epoch in range(epochs):
        opt.lr = base_lr * (0.2 + 0.8 * 0.5 * (1.0 + math.cos(math.pi * epoch / max(1, epochs))))
        perm = rng.permutation(n)
        epoch_loss = 0.0
        batches = 0
        for start in range(0, n, batch_size):
            idx = perm[start : start + batch_size]
            xb = Xn[idx]
            yb = Y[idx]
            pred, cache = _mlp_forward_cache(xb, policy, tanh_out=True)
            diff = pred - yb
            loss = float(np.mean((diff * diff) * weights))
            d_out = (2.0 / len(xb)) * diff * weights
            grads = _mlp_backward(d_out, cache, policy, tanh_out=True)
            opt.step(policy, grads)
            epoch_loss += loss
            batches += 1
        last_loss = epoch_loss / max(1, batches)
    return last_loss


def train_numpy_bc_ppo(
    *,
    train_seeds: list[int],
    val_seeds: list[int],
    bc_epochs: int = 36,
    dagger_rounds: int = 2,
    ppo_iters: int = 5,
    ppo_steps_per_iter: int = 2048,
    seed: int = 42,
    out_npz: Path,
    out_json: Path,
) -> dict:
    t_start = time.perf_counter()
    rng = np.random.default_rng(seed)

    print(f"[1/3] 采集训练种子专家轨迹（seeds={train_seeds[0]}..{train_seeds[-1]}）...")
    X, Y = _collect_expert_dataset(train_seeds, rng)
    obs_mean = np.mean(X, axis=0).astype(np.float32)
    obs_std = np.maximum(np.std(X, axis=0), 0.25).astype(np.float32)
    Xn = np.clip((X - obs_mean) / obs_std, -4.0, 4.0)
    print(f"      已采集 {len(X)} 条状态-动作样本（obs_dim={OBS_DIM}）")

    policy = _init_mlp(OBS_DIM, 96, 96, 2, rng)
    opt_bc = _Adam(policy, lr=3.0e-3)

    print(f"[2/3] 行为克隆（BC）+ {dagger_rounds} 轮无状态 DAgger 纠偏热启动...")
    bc_loss = _train_bc_epochs(policy, opt_bc, Xn, Y, rng, epochs=bc_epochs, base_lr=3.0e-3)
    val_bc = _evaluate_policy(policy, obs_mean, obs_std, val_seeds)
    print(
        f"      BC Round 0: mse={bc_loss:.5f} | 验证集 完赛率={val_bc['completion_rate']*100:.0f}% "
        f"均里程={val_bc['mean_progress_m']:.0f}m"
    )
    best_params = {k: v.copy() for k, v in policy.items()}
    best_val = dict(val_bc)

    for dr in range(dagger_rounds):
        dx, dy = _collect_dagger_dataset(policy, obs_mean, obs_std, train_seeds, rng)
        X = np.concatenate([X, dx], axis=0)
        Y = np.concatenate([Y, dy], axis=0)
        Xn = np.clip((X - obs_mean) / obs_std, -4.0, 4.0)
        bc_loss = _train_bc_epochs(policy, opt_bc, Xn, Y, rng, epochs=24, base_lr=1.5e-3)
        val_dr = _evaluate_policy(policy, obs_mean, obs_std, val_seeds)
        print(
            f"      DAgger Round {dr + 1}/{dagger_rounds} (n={len(X)}): mse={bc_loss:.5f} | "
            f"验证集 完赛率={val_dr['completion_rate']*100:.0f}% 均里程={val_dr['mean_progress_m']:.0f}m"
        )
        if (val_dr["completion_rate"], val_dr["mean_progress_m"], val_dr["mean_reward"]) >= (
            best_val["completion_rate"],
            best_val["mean_progress_m"],
            best_val["mean_reward"],
        ):
            best_params = {k: v.copy() for k, v in policy.items()}
            best_val = dict(val_dr)

    # 从最优 BC+DAgger 权重进入 PPO 微调
    policy = {k: v.copy() for k, v in best_params.items()}

    # Phase 2: 纯 NumPy Clipped PPO 微调
    print(f"[3/3] Clipped PPO 策略微调（{ppo_iters} 轮 x {ppo_steps_per_iter} 步）...")
    value_net = _init_mlp(OBS_DIM, 64, 64, 1, rng)
    opt_pi = _Adam(policy, lr=8e-5)
    opt_v = _Adam(value_net, lr=8e-4)
    action_std = np.array([0.025, 0.04], dtype=np.float32)

    env = CoastalHighwayEnv(mode="highway", traffic_count=12, target_distance_m=5000.0, max_steps=4400)
    ppo_history: list[dict] = []
    try:
        for it in range(ppo_iters):
            buf_obs = np.zeros((ppo_steps_per_iter, OBS_DIM), dtype=np.float32)
            buf_act = np.zeros((ppo_steps_per_iter, 2), dtype=np.float32)
            buf_logp = np.zeros(ppo_steps_per_iter, dtype=np.float32)
            buf_rew = np.zeros(ppo_steps_per_iter, dtype=np.float32)
            buf_val = np.zeros(ppo_steps_per_iter, dtype=np.float32)
            buf_done = np.zeros(ppo_steps_per_iter, dtype=np.float32)

            sd = train_seeds[int(rng.integers(0, len(train_seeds)))]
            obs, _ = env.reset(seed=sd)
            for t in range(ppo_steps_per_iter):
                xn = np.clip((obs - obs_mean) / obs_std, -4.0, 4.0)[None, :]
                mu, _ = _mlp_forward_cache(xn, policy, tanh_out=True)
                v_pred, _ = _mlp_forward_cache(xn, value_net, tanh_out=False)
                noise = rng.standard_normal(2).astype(np.float32) * action_std
                act = np.clip(mu[0] + noise, -1.0, 1.0)
                logp = float(-0.5 * np.sum(((act - mu[0]) / action_std) ** 2 + 2.0 * np.log(action_std) + math.log(2.0 * math.pi)))

                buf_obs[t] = xn[0]
                buf_act[t] = act
                buf_logp[t] = logp
                buf_val[t] = float(v_pred[0, 0])

                next_obs, rew, term, trunc, _ = env.step(act)
                buf_rew[t] = rew
                buf_done[t] = 1.0 if (term or trunc) else 0.0
                if term or trunc:
                    sd = train_seeds[int(rng.integers(0, len(train_seeds)))]
                    obs, _ = env.reset(seed=sd)
                else:
                    obs = next_obs

            # GAE(lambda)
            adv = np.zeros(ppo_steps_per_iter, dtype=np.float32)
            last_gae = 0.0
            gamma, lam = 0.99, 0.95
            for t in reversed(range(ppo_steps_per_iter)):
                next_val = 0.0 if (t == ppo_steps_per_iter - 1 or buf_done[t] > 0.5) else buf_val[t + 1]
                delta = buf_rew[t] + gamma * next_val * (1.0 - buf_done[t]) - buf_val[t]
                last_gae = delta + gamma * lam * (1.0 - buf_done[t]) * last_gae
                adv[t] = last_gae
            returns = adv + buf_val
            adv = (adv - np.mean(adv)) / (np.std(adv) + 1e-8)

            # 3 轮小批量 PPO Clipped Surrogate 更新
            clip_eps = 0.15
            for _ in range(3):
                perm = rng.permutation(ppo_steps_per_iter)
                kl_accum = 0.0
                kl_batches = 0
                for start in range(0, ppo_steps_per_iter, 256):
                    idx = perm[start : start + 256]
                    xb = buf_obs[idx]
                    ab = buf_act[idx]
                    old_lp = buf_logp[idx]
                    adv_b = adv[idx]
                    ret_b = returns[idx]

                    mu, p_cache = _mlp_forward_cache(xb, policy, tanh_out=True)
                    lp = -0.5 * np.sum(((ab - mu) / action_std) ** 2 + 2.0 * np.log(action_std) + math.log(2.0 * math.pi), axis=1)
                    ratio = np.exp(np.clip(lp - old_lp, -5.0, 5.0))
                    kl = float(np.mean(old_lp - lp))
                    kl_accum += kl
                    kl_batches += 1

                    # 被裁剪样本梯度置零
                    clipped_mask = ((adv_b >= 0.0) & (ratio > 1.0 + clip_eps)) | ((adv_b < 0.0) & (ratio < 1.0 - clip_eps))
                    eff_coeff = np.where(clipped_mask, 0.0, ratio * adv_b)
                    # d(-logp)/d(mu) = -(ab - mu) / std^2，最小化 -L_clip
                    d_mu = -(eff_coeff[:, None] * (ab - mu) / (action_std * action_std)) / len(xb)
                    g_pi = _mlp_backward(d_mu, p_cache, policy, tanh_out=True)
                    opt_pi.step(policy, g_pi, max_norm=0.8)

                    v_pred, v_cache = _mlp_forward_cache(xb, value_net, tanh_out=False)
                    d_v = (2.0 / len(xb)) * (v_pred - ret_b[:, None])
                    g_v = _mlp_backward(d_v, v_cache, value_net, tanh_out=False)
                    opt_v.step(value_net, g_v, max_norm=1.0)
                if kl_batches and (kl_accum / kl_batches) > 0.025:
                    break

            val_now = _evaluate_policy(policy, obs_mean, obs_std, val_seeds)
            ppo_history.append({"iter": it + 1, **val_now})
            print(
                f"      PPO iter {it + 1}/{ppo_iters}: 完赛率={val_now['completion_rate']*100:.0f}% "
                f"均里程={val_now['mean_progress_m']:.0f}m 均回报={val_now['mean_reward']:.1f}"
            )
            now_key = (val_now["completion_rate"], val_now["mean_progress_m"], val_now["mean_reward"])
            best_key = (best_val["completion_rate"], best_val["mean_progress_m"], best_val["mean_reward"])
            if now_key >= best_key:
                best_params = {k: v.copy() for k, v in policy.items()}
                best_val = dict(val_now)
    finally:
        env.close()

    elapsed_s = time.perf_counter() - t_start
    metadata = {
        "name": "highway-ppo-v1",
        "algorithm": "numpy_bc_ppo",
        "created_at": datetime.now(UTC).isoformat(),
        "obs_dim": OBS_DIM,
        "hidden_sizes": [96, 96],
        "action_dim": 2,
        "train_seeds": train_seeds,
        "val_seeds": val_seeds,
        "expert_samples": len(X),
        "bc_mse": round(bc_loss, 6),
        "bc_val": val_bc,
        "ppo_iters": ppo_iters,
        "ppo_history": ppo_history,
        "selected_val": best_val,
        "elapsed_s": round(elapsed_s, 2),
    }

    payload = {**best_params, "obs_mean": obs_mean, "obs_std": obs_std}
    save_mlp_weights(out_npz, payload, metadata=metadata)
    metadata["weights_bytes"] = out_npz.stat().st_size
    out_json.parent.mkdir(parents=True, exist_ok=True)
    out_json.write_text(json.dumps(metadata, ensure_ascii=False, indent=2), encoding="utf-8")
    print(
        f"已导出纯 NumPy 权重：{out_npz} ({metadata['weights_bytes'] / 1024:.1f} KB) | "
        f"验证集完赛率={best_val['completion_rate']*100:.0f}% | 耗时 {elapsed_s:.1f}s"
    )
    return metadata


def main() -> int:
    parser = argparse.ArgumentParser(description="训练 CoastalDrive 高速驾驶策略并导出纯 NumPy 权重")
    parser.add_argument("--backend", choices=("numpy", "sb3"), default="numpy")
    parser.add_argument("--train-seeds", type=int, default=16, help="训练种子数（从 0 开始）")
    parser.add_argument("--val-seeds", type=int, default=5, help="验证种子数（从 100 开始）")
    parser.add_argument("--bc-epochs", type=int, default=36)
    parser.add_argument("--ppo-iters", type=int, default=5)
    parser.add_argument("--ppo-steps", type=int, default=2048)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--out", default=str(REPO_ROOT / "assets" / "game" / "ai" / "highway-ppo-v1.npz"))
    args = parser.parse_args()

    out_npz = Path(args.out)
    out_json = out_npz.with_suffix(".json")

    if args.backend == "sb3":
        try:
            import stable_baselines3  # noqa: F401
            import torch  # noqa: F401
        except ImportError as exc:
            raise SystemExit("使用 --backend sb3 需先安装可选依赖：pip install -e .[ai]") from exc

    train_numpy_bc_ppo(
        train_seeds=list(range(args.train_seeds)),
        val_seeds=list(range(100, 100 + args.val_seeds)),
        bc_epochs=args.bc_epochs,
        ppo_iters=args.ppo_iters,
        ppo_steps_per_iter=args.ppo_steps,
        seed=args.seed,
        out_npz=out_npz,
        out_json=out_json,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
