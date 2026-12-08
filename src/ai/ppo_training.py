"""纯 NumPy 策略更新（PPO、ES 演化策略与 BC/DAgger 模仿学习），可在独立游戏中零 Torch 运行。"""

from __future__ import annotations

import math
from concurrent.futures import ThreadPoolExecutor
from queue import SimpleQueue

import numpy as np

from ai.observation import OBS_DIM

WEIGHT_NAMES = ("W0", "b0", "W1", "b1", "W2", "b2")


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
        step_size = self.lr / (1.0 - b1**self.t)
        inv_sqrt_bc2 = 1.0 / math.sqrt(1.0 - b2**self.t)
        for k, g in grads.items():
            gk = g if scale == 1.0 else (g * scale)
            mk = self.m[k]
            vk = self.v[k]
            mk *= b1
            mk += (1.0 - b1) * gk
            vk *= b2
            vk += (1.0 - b2) * (gk * gk)
            params[k] -= step_size * mk / (np.sqrt(vk) * inv_sqrt_bc2 + self.eps)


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


def init_scratch_policy(hidden_dim: int, rng: np.random.Generator) -> tuple[dict[str, np.ndarray], np.ndarray, np.ndarray]:
    """从零初始化一辆萌新 AI 车手策略（小幅输出权重保证初始居中探索，适度油门起步）。"""
    h = int(hidden_dim)
    params = _init_mlp(OBS_DIM, h, h, 2, rng)
    # 遵循 CleanRL 策略输出层小增益原则，避免随机偏转在 1 秒内直接撞墙
    params["W2"] = (rng.standard_normal((h, 2)).astype(np.float32) * (0.02 / math.sqrt(h)))
    params["b2"][0] = 0.0
    params["b2"][1] = 0.35
    obs_mean = np.zeros(OBS_DIM, dtype=np.float32)
    # 车辆运动学、路宽几何与附着特征 [0..27] 放大 2 倍灵敏度，4 方位邻车雷达 [28..43] 保持 1.0
    obs_std = np.ones(OBS_DIM, dtype=np.float32)
    obs_std[:28] = 0.5
    return params, obs_mean, obs_std


def _mlp_forward_cache(x: np.ndarray, p: dict[str, np.ndarray], *, tanh_out: bool = True, relu: bool = False):
    z1 = x @ p["W0"] + p["b0"]
    h1 = np.maximum(z1, 0) if relu else np.tanh(z1)
    z2 = h1 @ p["W1"] + p["b1"]
    h2 = np.maximum(z2, 0) if relu else np.tanh(z2)
    z3 = h2 @ p["W2"] + p["b2"]
    out = np.tanh(z3) if tanh_out else z3
    return out, (x, h1, h2, out)


def _mlp_backward(d_out: np.ndarray, cache, p: dict[str, np.ndarray], *, tanh_out: bool = True,
                  relu: bool = False) -> dict[str, np.ndarray]:
    x, h1, h2, out = cache
    dz3 = d_out * (1.0 - out * out) if tanh_out else d_out
    gW2 = h2.T @ dz3
    gb2 = np.sum(dz3, axis=0)
    dh2 = dz3 @ p["W2"].T
    dz2 = dh2 * ((h2 > 0) if relu else 1.0 - h2 * h2)
    gW1 = h1.T @ dz2
    gb1 = np.sum(dz2, axis=0)
    dh1 = dz2 @ p["W1"].T
    dz1 = dh1 * ((h1 > 0) if relu else 1.0 - h1 * h1)
    gW0 = x.T @ dz1
    gb0 = np.sum(dz1, axis=0)
    return {"W0": gW0, "b0": gb0, "W1": gW1, "b1": gb1, "W2": gW2, "b2": gb2}


def _advantages(rewards, values, next_values, episode_ends, *, gamma=0.99, lam=0.95):
    """时间上限和采样批次末尾保留后继价值，优势递推止于回合边界。"""
    advantages = np.empty_like(rewards)
    carry = 0.0
    for i in reversed(range(len(rewards))):
        delta = rewards[i] + gamma * next_values[i] - values[i]
        carry = delta + gamma * lam * (not episode_ends[i]) * carry
        advantages[i] = carry
    return advantages


def policy_action_mse(
    params: dict[str, np.ndarray],
    obs_mean: np.ndarray,
    obs_std: np.ndarray,
    obs_batch: np.ndarray,
    act_batch: np.ndarray,
) -> float:
    obs = np.clip((np.asarray(obs_batch, dtype=np.float32) - obs_mean) / np.maximum(obs_std, 0.25), -4.0, 4.0)
    pred, _ = _mlp_forward_cache(obs, params)
    return float(np.mean(np.square(pred - act_batch)))


def bc_fit(
    params: dict[str, np.ndarray],
    obs_mean: np.ndarray,
    obs_std: np.ndarray,
    obs_batch: np.ndarray,
    act_batch: np.ndarray,
    rng: np.random.Generator,
    *,
    sample_weights: np.ndarray | None = None,
    epochs: int = 6,
    batch_size: int = 128,
    learning_rate: float = 1.5e-3,
    l2_anchor: float = 0.0,
    anchor_params: dict[str, np.ndarray] | None = None,
    should_stop=lambda: False,
) -> float:
    """行为克隆 / DAgger 监督更新：用人工示范或救车纠错样本直接训练策略网络。"""
    n = len(obs_batch)
    if n < 4:
        return 0.0
    safe_std = np.maximum(obs_std, 0.25)
    x_all = np.clip((obs_batch.astype(np.float32) - obs_mean) / safe_std, -4.0, 4.0)
    y_all = np.clip(act_batch.astype(np.float32), -0.98, 0.98)
    w_all = np.ones(n, dtype=np.float32) if sample_weights is None else np.asarray(sample_weights, dtype=np.float32)
    anchor = None
    if l2_anchor > 0.0:
        source = params if anchor_params is None else anchor_params
        anchor = {k: source[k].copy() for k in params}
    opt = _Adam(params, lr=learning_rate)
    last_loss = 0.0
    for _ in range(max(1, int(epochs))):
        if should_stop():
            break
        perm = rng.permutation(n)
        epoch_loss = 0.0
        batches = 0
        for start in range(0, n, batch_size):
            idx = perm[start : start + batch_size]
            xb = x_all[idx]
            yb = y_all[idx]
            wb = w_all[idx][:, None]
            pred, cache = _mlp_forward_cache(xb, params, tanh_out=True)
            diff = pred - yb
            epoch_loss += float(np.mean(wb * (diff * diff)))
            batches += 1
            d_out = (2.0 / max(1.0, float(np.sum(wb)))) * wb * diff
            grads = _mlp_backward(d_out, cache, params, tanh_out=True)
            if anchor is not None:
                for k in grads:
                    grads[k] += l2_anchor * (params[k] - anchor[k])
            opt.step(params, grads, max_norm=1.5)
        if batches:
            last_loss = epoch_loss / batches
    return last_loss


class PPOUpdates:
    """离线课程和游戏内训练共用同一批次更新，支持单环境与多线程并行采样。"""

    def __init__(
        self,
        policy,
        obs_mean,
        obs_std,
        rng,
        *,
        learning_rate: float,
        action_std: tuple[float, float] = (0.08, 0.11),
        min_action_std: tuple[float, float] | None = None,
        anneal_updates: int = 24,
        gamma: float = 0.99,
        clip_eps: float = 0.20,
        ppo_epochs: int = 4,
        batch_size: int = 128,
        target_kl: float = 0.045,
        noise_corr: float = 0.65,
        critic_warmup_epochs: int = 10,
    ):
        self.policy = policy
        self.obs_mean = obs_mean
        self.obs_std = obs_std
        self.safe_std = np.maximum(obs_std, 0.25)
        self.inv_safe_std = (1.0 / self.safe_std).astype(np.float32)
        self.rng = rng
        hidden = int(policy["W0"].shape[1])
        self.value_net = _init_mlp(OBS_DIM, hidden, hidden, 1, rng)
        self.opt_pi = _Adam(policy, lr=learning_rate)
        self.opt_v = _Adam(self.value_net, lr=max(2.5e-3, learning_rate * 3.0))
        self._init_action_std = np.array(action_std, dtype=np.float32)
        self._min_action_std = (
            np.array(min_action_std, dtype=np.float32)
            if min_action_std is not None
            else self._init_action_std.copy()
        )
        self.action_std = self._init_action_std.copy()
        self._anneal_updates = max(1, int(anneal_updates))
        self._updates = 0
        self._need_critic_warmup = True
        self._critic_warmup_epochs = max(4, int(critic_warmup_epochs))
        self._noise_corr = max(0.0, min(0.88, float(noise_corr)))
        self._pulse_hold = 0
        self.gamma = float(gamma)
        self.clip_eps = float(clip_eps)
        self.ppo_epochs = max(1, int(ppo_epochs))
        self.batch_size = max(32, int(batch_size))
        self.target_kl = float(target_kl)

    def reset_critic_warmup(self) -> None:
        """跨科目晋级或工况切换时重新校准价值网络，避免旧场景价值估计污染新优势。"""
        self._need_critic_warmup = True
        for k in self.opt_v.m:
            self.opt_v.m[k] *= 0.25

    def pulse_exploration(self, factor: float = 1.35, max_scale: float = 1.25, hold_updates: int = 3) -> None:
        self.action_std = np.minimum(self.action_std * factor, self._init_action_std * max_scale)
        self._pulse_hold = max(0, int(hold_updates))

    def _collect_worker(
        self,
        env,
        obs: np.ndarray,
        steps: int,
        seed_base: int,
        worker_rng: np.random.Generator,
        policy_snap: dict[str, np.ndarray],
        value_snap: dict[str, np.ndarray],
        should_stop,
        episode_seeds=None,
    ):
        obs_mean = self.obs_mean
        inv_safe_std = self.inv_safe_std
        action_std = self.action_std
        W0, b0 = policy_snap["W0"], policy_snap["b0"]
        W1, b1 = policy_snap["W1"], policy_snap["b1"]
        W2, b2 = policy_snap["W2"], policy_snap["b2"]

        buf_obs = np.empty((steps, OBS_DIM), dtype=np.float32)
        buf_next_obs = np.empty((steps, OBS_DIM), dtype=np.float32)
        buf_terminated = np.zeros(steps, dtype=bool)
        buf_mu = np.empty((steps, 2), dtype=np.float32)
        buf_act = np.empty((steps, 2), dtype=np.float32)
        buf_rew = np.empty(steps, dtype=np.float32)
        buf_done = np.zeros(steps, dtype=bool)

        # 生成方差归一化 AR(1) 时间相关探索噪声，避免 20 Hz 独立白噪声经转向齿条相互抵消
        raw_noise = worker_rng.standard_normal((steps, 2)).astype(np.float32)
        rho = self._noise_corr
        if rho > 0.0:
            scale_in = math.sqrt(1.0 - rho * rho)
            corr = np.empty_like(raw_noise)
            cur = raw_noise[0]
            corr[0] = cur
            for t_i in range(1, steps):
                cur = rho * cur + scale_in * raw_noise[t_i]
                corr[t_i] = cur
            raw_noise = corr
        scaled_noise = raw_noise * action_std
        buf_logp = (-0.5 * np.sum(raw_noise * raw_noise, axis=1)).astype(np.float32)

        reasons: dict[str, int] = {}
        ep_seed = seed_base
        xn = np.clip((obs - obs_mean) * inv_safe_std, -4.0, 4.0)
        for t in range(steps):
            if should_stop():
                return None, reasons, ep_seed, t
            h1 = np.tanh(xn @ W0 + b0)
            h2 = np.tanh(h1 @ W1 + b1)
            mu = np.tanh(h2 @ W2 + b2)
            action = mu + scaled_noise[t]

            buf_obs[t] = xn
            buf_mu[t] = mu
            buf_act[t] = action

            next_obs, reward, terminated, truncated, info = env.step(action)
            buf_rew[t] = reward
            done = terminated or truncated
            buf_done[t] = done
            buf_terminated[t] = terminated
            next_xn = np.clip((next_obs - obs_mean) * inv_safe_std, -4.0, 4.0)
            buf_next_obs[t] = next_xn
            if done:
                reason = info["termination_reason"]
                reasons[reason] = reasons.get(reason, 0) + 1
                ep_seed = (ep_seed + 1) % 100 if episode_seeds is None else next(episode_seeds)
                obs, _ = env.reset(seed=ep_seed)
                xn = np.clip((obs - obs_mean) * inv_safe_std, -4.0, 4.0)
            else:
                obs = next_obs
                xn = next_xn

        # 批量向量化计算 Critic 价值，省去采样循环中每步 2 次 batch=1 小矩阵前向
        buf_val = _mlp_forward_cache(buf_obs, value_snap, tanh_out=False)[0][:, 0]
        buf_next_val = np.zeros(steps, dtype=np.float32)
        if steps > 1:
            cont_mask = ~buf_done[:-1]
            buf_next_val[:-1] = np.where(cont_mask, buf_val[1:], 0.0)
        # 仅对批次末帧（未 terminated）及时间截断帧（done & ~terminated）补算 next_value
        extra_mask = (~buf_terminated) & buf_done
        if not buf_terminated[steps - 1]:
            extra_mask[steps - 1] = True
        extra_idx = np.flatnonzero(extra_mask)
        if len(extra_idx) > 0:
            buf_next_val[extra_idx] = _mlp_forward_cache(buf_next_obs[extra_idx], value_snap, tanh_out=False)[0][:, 0]

        adv = _advantages(buf_rew, buf_val, buf_next_val, buf_done, gamma=self.gamma)
        returns = adv + buf_val
        return (
            obs,
            (buf_obs, buf_mu, buf_act, buf_logp, adv, returns, buf_next_obs, buf_terminated, buf_rew, buf_done),
        ), reasons, ep_seed, steps

    def _fit_value_epochs(self, buf_obs, returns, epochs: int, should_stop) -> None:
        value_net, opt_v, rng = self.value_net, self.opt_v, self.rng
        n = len(buf_obs)
        bs = self.batch_size
        for _ in range(epochs):
            if should_stop():
                return
            perm = rng.permutation(n)
            for start in range(0, n, bs):
                idx = perm[start : start + bs]
                xb = buf_obs[idx]
                ret_b = returns[idx]
                v_pred, v_cache = _mlp_forward_cache(xb, value_net, tanh_out=False)
                d_v = (2.0 / len(xb)) * (v_pred - ret_b[:, None])
                g_v = _mlp_backward(d_v, v_cache, value_net, tanh_out=False)
                opt_v.step(value_net, g_v, max_norm=1.5)

    def _optimize_batch(self, chunks, should_stop) -> None:
        buf_obs, buf_mu, buf_act, buf_logp, adv, returns = (
            np.concatenate(arrays, axis=0) for arrays in zip(*(chunk[:6] for chunk in chunks))
        )
        policy, value_net, rng = self.policy, self.value_net, self.rng
        opt_pi, opt_v = self.opt_pi, self.opt_v
        action_std = self.action_std
        # 首次更新或跨科目晋级先预热价值网络，避免未校准的 Critic 污染优势估计
        if self._need_critic_warmup:
            self._fit_value_epochs(buf_obs, returns, self._critic_warmup_epochs, should_stop)
            if should_stop():
                return
            self._need_critic_warmup = False
            offset = 0
            for chunk in chunks:
                obs = chunk[0]
                next_obs, terminated, rewards, ends = chunk[6:]
                values = _mlp_forward_cache(obs, value_net, tanh_out=False)[0][:, 0]
                next_values = _mlp_forward_cache(next_obs, value_net, tanh_out=False)[0][:, 0] * ~terminated
                chunk_adv = _advantages(rewards, values, next_values, ends, gamma=self.gamma)
                rows = slice(offset, offset + len(obs))
                adv[rows] = chunk_adv
                returns[rows] = chunk_adv + values
                offset += len(obs)
        adv = (adv - np.mean(adv)) / (np.std(adv) + 1e-8)
        n = len(buf_obs)
        bs = self.batch_size
        clip_eps = self.clip_eps
        inv_var = 1.0 / (action_std * action_std)
        for _ in range(self.ppo_epochs):
            if should_stop():
                return
            perm = rng.permutation(n)
            kl_accum = 0.0
            kl_batches = 0
            for start in range(0, n, bs):
                idx = perm[start : start + bs]
                xb = buf_obs[idx]
                old_mu = buf_mu[idx]
                ab = buf_act[idx]
                old_lp = buf_logp[idx]
                adv_b = adv[idx]
                ret_b = returns[idx]

                mu, p_cache = _mlp_forward_cache(xb, policy, tanh_out=True)
                lp = -0.5 * np.sum(((ab - mu) / action_std) ** 2, axis=1)
                ratio = np.exp(np.clip(lp - old_lp, -5.0, 5.0))
                # 精确高斯解析 KL（零采样方差，彻底避免旧版 old_lp - lp 噪点误触发早停）
                kl = 0.5 * float(np.mean(np.sum(((mu - old_mu) / action_std) ** 2, axis=1)))
                kl_accum += kl
                kl_batches += 1

                clipped_mask = ((adv_b >= 0.0) & (ratio > 1.0 + clip_eps)) | ((adv_b < 0.0) & (ratio < 1.0 - clip_eps))
                eff_coeff = np.where(clipped_mask, 0.0, ratio * adv_b)
                d_mu = -(eff_coeff[:, None] * (ab - mu) * inv_var) / len(xb)
                g_pi = _mlp_backward(d_mu, p_cache, policy, tanh_out=True)
                opt_pi.step(policy, g_pi, max_norm=1.0)

                v_pred, v_cache = _mlp_forward_cache(xb, value_net, tanh_out=False)
                d_v = (2.0 / len(xb)) * (v_pred - ret_b[:, None])
                g_v = _mlp_backward(d_v, v_cache, value_net, tanh_out=False)
                opt_v.step(value_net, g_v, max_norm=1.5)
            if kl_batches and (kl_accum / kl_batches) > self.target_kl:
                break
        self._updates += 1
        if self._pulse_hold > 0:
            self._pulse_hold -= 1
            return
        frac = min(1.0, self._updates / float(self._anneal_updates))
        self.action_std = (self._init_action_std * (1.0 - frac) + self._min_action_std * frac).astype(np.float32)

    def update(self, env, obs, episode_seeds, ppo_steps_per_iter, *, should_stop=lambda: False):
        payload, reasons, _, _ = self._collect_worker(
            env, obs, ppo_steps_per_iter, 0, self.rng, self.policy, self.value_net, should_stop,
            episode_seeds=episode_seeds,
        )
        if payload is None:
            return None, reasons
        obs, chunk = payload
        self._optimize_batch([chunk], should_stop)
        return obs, reasons

    def update_parallel(
        self,
        envs: list,
        obs_list: list[np.ndarray],
        seed_cursors: list[int],
        total_steps: int,
        *,
        executor: ThreadPoolExecutor | None = None,
        should_stop=lambda: False,
    ) -> tuple[list[np.ndarray] | None, list[int], dict[str, int], int]:
        """利用 C++20 释放 GIL 的特性，多线程并行采样并合并执行 PPO 更新。"""
        workers = len(envs)
        per_worker = max(256, int(total_steps) // max(1, workers))
        policy_snap = {k: v.copy() for k, v in self.policy.items()}
        value_snap = {k: v.copy() for k, v in self.value_net.items()}
        worker_rngs = [np.random.default_rng(int(self.rng.integers(1, 1 << 31))) for _ in range(workers)]

        def _run_one(idx: int):
            return self._collect_worker(
                envs[idx], obs_list[idx], per_worker, seed_cursors[idx],
                worker_rngs[idx], policy_snap, value_snap, should_stop,
            )

        if executor is not None and workers > 1:
            results = list(executor.map(_run_one, range(workers)))
        else:
            results = [_run_one(i) for i in range(workers)]

        merged_reasons: dict[str, int] = {}
        new_obs: list[np.ndarray] = []
        new_seeds: list[int] = list(seed_cursors)
        chunks = []
        collected_total = sum(result[3] for result in results)
        for idx, (payload, reasons, end_seed, _) in enumerate(results):
            for k, cnt in reasons.items():
                merged_reasons[k] = merged_reasons.get(k, 0) + cnt
            if payload is None:
                continue
            ob_end, chunk = payload
            new_obs.append(ob_end)
            new_seeds[idx] = end_seed
            chunks.append(chunk)

        if len(chunks) != workers:
            return None, new_seeds, merged_reasons, collected_total
        self._optimize_batch(chunks, should_stop)
        return new_obs, new_seeds, merged_reasons, collected_total


class ESUpdates:
    """纯 NumPy 对偶高斯演化策略（OpenAI-ES），零价值网络，天然适合 C++20 多线程评估。"""

    def __init__(
        self,
        policy: dict[str, np.ndarray],
        obs_mean: np.ndarray,
        obs_std: np.ndarray,
        rng: np.random.Generator,
        *,
        learning_rate: float = 2.0e-2,
        sigma: float = 0.08,
        population: int = 24,
        weight_decay: float = 1e-4,
    ) -> None:
        self.policy = policy
        self.obs_mean = obs_mean
        self.safe_std = np.maximum(obs_std, 0.25)
        self.inv_safe_std = (1.0 / self.safe_std).astype(np.float32)
        self.rng = rng
        self.sigma = max(0.01, float(sigma))
        self.population = max(4, int(population) // 2 * 2)
        self.weight_decay = float(weight_decay)
        self.opt = _Adam(policy, lr=max(1e-3, float(learning_rate)))
        self.last_best_candidate: dict[str, np.ndarray] | None = None
        self.last_best_return: float = float("-inf")

    def _rollout_candidate(
        self,
        env,
        candidate: dict[str, np.ndarray],
        seed: int,
        max_steps: int,
        should_stop,
    ) -> tuple[float | None, str, int]:
        obs, _ = env.reset(seed=seed)
        obs_mean = self.obs_mean
        inv_safe_std = self.inv_safe_std
        W0, b0 = candidate["W0"], candidate["b0"]
        W1, b1 = candidate["W1"], candidate["b1"]
        W2, b2 = candidate["W2"], candidate["b2"]
        total_r = 0.0
        steps = 0
        reason = ""
        for _ in range(max_steps):
            if should_stop():
                return None, reason, steps
            xn = np.clip((obs - obs_mean) * inv_safe_std, -4.0, 4.0)
            h1 = np.tanh(xn @ W0 + b0)
            h2 = np.tanh(h1 @ W1 + b1)
            mu = np.tanh(h2 @ W2 + b2)
            obs, reward, term, trunc, info = env.step(mu)
            total_r += reward
            steps += 1
            if term or trunc:
                reason = info["termination_reason"]
                break
        return total_r, reason, steps

    def update_parallel(
        self,
        envs: list,
        eval_steps: int,
        seed_base: int,
        *,
        executor: ThreadPoolExecutor | None = None,
        should_stop=lambda: False,
    ) -> tuple[bool, dict[str, int], int]:
        pairs = self.population // 2
        hidden_dim = int(self.policy["W0"].shape[1])

        def _layer_sigma(k: str) -> float:
            if k == "W2":
                return self.sigma * (1.8 / math.sqrt(max(16, hidden_dim)))
            if k == "b2":
                return self.sigma * 0.45
            return self.sigma

        noises: list[dict[str, np.ndarray]] = []
        candidates: list[dict[str, np.ndarray]] = []
        for _ in range(pairs):
            eps = {k: self.rng.standard_normal(v.shape).astype(np.float32) for k, v in self.policy.items()}
            noises.append(eps)
            candidates.append({k: self.policy[k] + _layer_sigma(k) * eps[k] for k in WEIGHT_NAMES})
            candidates.append({k: self.policy[k] - _layer_sigma(k) * eps[k] for k in WEIGHT_NAMES})

        # 每对正负扰动共用同一随机种子，大幅降低方差
        pair_seeds = [(seed_base + i) % 100 for i in range(pairs)]
        cand_seeds = [pair_seeds[i // 2] for i in range(len(candidates))]
        scores = np.zeros(len(candidates), dtype=np.float32)
        reasons: dict[str, int] = {}
        total_steps = 0

        workers = max(1, len(envs))
        if executor is not None and workers > 1 and len(candidates) > 1:
            # 动态队列认领环境槽位：早撞早释放，彻底消除固定分批木桶等待
            env_queue: SimpleQueue = SimpleQueue()
            for env in envs:
                env_queue.put(env)

            def _eval_dynamic(cid: int):
                env = env_queue.get()
                try:
                    return cid, self._rollout_candidate(
                        env, candidates[cid], cand_seeds[cid], eval_steps, should_stop
                    )
                finally:
                    env_queue.put(env)

            outs = list(executor.map(_eval_dynamic, range(len(candidates))))
        else:
            outs = [
                (cid, self._rollout_candidate(envs[0], candidates[cid], cand_seeds[cid], eval_steps, should_stop))
                for cid in range(len(candidates))
            ]

        total_steps = sum(result[2] for _, result in outs)
        aborted = False
        for cid, (ret, reason, _) in outs:
            if ret is None:
                aborted = True
            else:
                scores[cid] = float(ret)
            if reason:
                reasons[reason] = reasons.get(reason, 0) + 1
        if aborted:
            return False, reasons, total_steps

        # 记录本代回报最高的扰动个体，供上层保留突破性精英解
        tied = float(np.ptp(scores)) <= 1e-8
        self.last_best_candidate = None
        self.last_best_return = float(np.max(scores))
        if tied:
            if self.weight_decay > 0.0:
                grads = {k: self.weight_decay * v for k, v in self.policy.items()}
                self.opt.step(self.policy, grads, max_norm=1.5)
            return True, reasons, total_steps

        best_cid = int(np.argmax(scores))
        self.last_best_candidate = {k: candidates[best_cid][k].copy() for k in WEIGHT_NAMES}

        # 居中秩变换 + 精英加权（保留对异常值鲁棒性，同时突出真正突破弯道/长里程的精英个体）
        order = np.argsort(scores)
        ranks = np.empty_like(scores)
        _, counts = np.unique(scores, return_counts=True)
        midranks = np.cumsum(counts) - (counts + 1) / 2
        ranks[order] = np.repeat(midranks / (len(scores) - 1) - 0.5, counts)
        s_std = float(np.std(scores))
        if s_std > 1e-4:
            z_scores = np.clip((scores - float(np.mean(scores))) / s_std, -2.5, 2.5) * 0.25
            shaped = 0.70 * ranks + 0.30 * z_scores
        else:
            shaped = ranks

        grads = {k: np.zeros_like(v) for k, v in self.policy.items()}
        inv = 1.0 / (2.0 * pairs * self.sigma)
        for p_idx, eps in enumerate(noises):
            diff_rank = float(shaped[2 * p_idx] - shaped[2 * p_idx + 1])
            for k in WEIGHT_NAMES:
                # Adam 执行最小化，因此梯度取负号以最大化回报
                grads[k] -= (diff_rank * inv) * eps[k]
        if self.weight_decay > 0.0:
            for k in WEIGHT_NAMES:
                grads[k] += self.weight_decay * self.policy[k]
        self.opt.step(self.policy, grads, max_norm=1.5)
        return True, reasons, total_steps
