"""纯 NumPy 策略更新（PPO、ES 演化策略与 BC/DAgger 模仿学习），可在独立游戏中零 Torch 运行。"""

from __future__ import annotations

import math
from concurrent.futures import ThreadPoolExecutor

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


def init_scratch_policy(hidden_dim: int, rng: np.random.Generator) -> tuple[dict[str, np.ndarray], np.ndarray, np.ndarray]:
    """从零初始化一辆萌新 AI 车手策略（带轻微起步油门偏置避免原地发呆）。"""
    h = int(hidden_dim)
    params = _init_mlp(OBS_DIM, h, h, 2, rng)
    params["b2"][1] = 0.35
    obs_mean = np.zeros(OBS_DIM, dtype=np.float32)
    obs_std = np.ones(OBS_DIM, dtype=np.float32)
    return params, obs_mean, obs_std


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


def _advantages(rewards, values, next_values, episode_ends, *, gamma=0.99, lam=0.95):
    """时间上限和采样批次末尾保留后继价值，优势递推止于回合边界。"""
    advantages = np.empty_like(rewards)
    carry = 0.0
    for i in reversed(range(len(rewards))):
        delta = rewards[i] + gamma * next_values[i] - values[i]
        carry = delta + gamma * lam * (not episode_ends[i]) * carry
        advantages[i] = carry
    return advantages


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
        action_std: tuple[float, float] = (0.025, 0.04),
        gamma: float = 0.99,
        clip_eps: float = 0.15,
    ):
        self.policy = policy
        self.obs_mean = obs_mean
        self.obs_std = obs_std
        self.safe_std = np.maximum(obs_std, 0.25)
        self.rng = rng
        hidden = int(policy["W0"].shape[1])
        self.value_net = _init_mlp(OBS_DIM, hidden, hidden, 1, rng)
        self.opt_pi = _Adam(policy, lr=learning_rate)
        self.opt_v = _Adam(self.value_net, lr=max(8e-4, learning_rate * 4.0))
        self.action_std = np.array(action_std, dtype=np.float32)
        self.gamma = float(gamma)
        self.clip_eps = float(clip_eps)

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
    ):
        obs_mean, safe_std, action_std = self.obs_mean, self.safe_std, self.action_std
        buf_obs = np.zeros((steps, OBS_DIM), dtype=np.float32)
        buf_act = np.zeros((steps, 2), dtype=np.float32)
        buf_logp = np.zeros(steps, dtype=np.float32)
        buf_rew = np.zeros(steps, dtype=np.float32)
        buf_val = np.zeros(steps, dtype=np.float32)
        buf_next_val = np.zeros(steps, dtype=np.float32)
        buf_done = np.zeros(steps, dtype=bool)
        reasons: dict[str, int] = {}
        ep_seed = seed_base
        collected = 0
        for t in range(steps):
            if should_stop():
                return None, reasons, ep_seed
            xn = np.clip((obs - obs_mean) / safe_std, -4.0, 4.0)[None, :]
            mu, _ = _mlp_forward_cache(xn, policy_snap)
            v_pred, _ = _mlp_forward_cache(xn, value_snap, tanh_out=False)
            noise = worker_rng.standard_normal(2).astype(np.float32) * action_std
            action = mu[0] + noise
            logp = -0.5 * np.sum((noise / action_std) ** 2)

            buf_obs[t] = xn[0]
            buf_act[t] = action
            buf_logp[t] = logp
            buf_val[t] = v_pred[0, 0]

            next_obs, reward, terminated, truncated, info = env.step(action)
            buf_rew[t] = reward
            buf_done[t] = terminated or truncated
            collected += 1
            if not terminated:
                next_x = np.clip((next_obs - obs_mean) / safe_std, -4.0, 4.0)[None, :]
                next_value, _ = _mlp_forward_cache(next_x, value_snap, tanh_out=False)
                buf_next_val[t] = next_value[0, 0]
            if buf_done[t]:
                reason = info["termination_reason"]
                reasons[reason] = reasons.get(reason, 0) + 1
                ep_seed = (ep_seed + 1) % 100
                obs, _ = env.reset(seed=ep_seed)
            else:
                obs = next_obs
        adv = _advantages(buf_rew, buf_val, buf_next_val, buf_done, gamma=self.gamma)
        returns = adv + buf_val
        return (obs, (buf_obs, buf_act, buf_logp, adv, returns, collected)), reasons, ep_seed

    def _optimize_batch(self, buf_obs, buf_act, buf_logp, adv, returns, should_stop) -> None:
        policy, value_net, rng = self.policy, self.value_net, self.rng
        opt_pi, opt_v = self.opt_pi, self.opt_v
        action_std = self.action_std
        adv = (adv - np.mean(adv)) / (np.std(adv) + 1e-8)
        n = len(buf_obs)
        clip_eps = self.clip_eps
        for _ in range(3):
            if should_stop():
                return
            perm = rng.permutation(n)
            kl_accum = 0.0
            kl_batches = 0
            for start in range(0, n, 256):
                idx = perm[start : start + 256]
                xb = buf_obs[idx]
                ab = buf_act[idx]
                old_lp = buf_logp[idx]
                adv_b = adv[idx]
                ret_b = returns[idx]

                mu, p_cache = _mlp_forward_cache(xb, policy, tanh_out=True)
                lp = -0.5 * np.sum(((ab - mu) / action_std) ** 2, axis=1)
                ratio = np.exp(np.clip(lp - old_lp, -5.0, 5.0))
                kl = float(np.mean(old_lp - lp))
                kl_accum += kl
                kl_batches += 1

                clipped_mask = ((adv_b >= 0.0) & (ratio > 1.0 + clip_eps)) | ((adv_b < 0.0) & (ratio < 1.0 - clip_eps))
                eff_coeff = np.where(clipped_mask, 0.0, ratio * adv_b)
                d_mu = -(eff_coeff[:, None] * (ab - mu) / (action_std * action_std)) / len(xb)
                g_pi = _mlp_backward(d_mu, p_cache, policy, tanh_out=True)
                opt_pi.step(policy, g_pi, max_norm=0.8)

                v_pred, v_cache = _mlp_forward_cache(xb, value_net, tanh_out=False)
                d_v = (2.0 / len(xb)) * (v_pred - ret_b[:, None])
                g_v = _mlp_backward(d_v, v_cache, value_net, tanh_out=False)
                opt_v.step(value_net, g_v, max_norm=1.0)
            if kl_batches and (kl_accum / kl_batches) > 0.025:
                break

    def update(self, env, obs, episode_seeds, ppo_steps_per_iter, *, should_stop=lambda: False):
        policy, value_net, rng = self.policy, self.value_net, self.rng
        obs_mean, safe_std = self.obs_mean, self.safe_std
        action_std = self.action_std
        buf_obs = np.zeros((ppo_steps_per_iter, OBS_DIM), dtype=np.float32)
        buf_act = np.zeros((ppo_steps_per_iter, 2), dtype=np.float32)
        buf_logp = np.zeros(ppo_steps_per_iter, dtype=np.float32)
        buf_rew = np.zeros(ppo_steps_per_iter, dtype=np.float32)
        buf_val = np.zeros(ppo_steps_per_iter, dtype=np.float32)
        buf_next_val = np.zeros(ppo_steps_per_iter, dtype=np.float32)
        buf_done = np.zeros(ppo_steps_per_iter, dtype=bool)
        terminal_reasons: dict[str, int] = {}
        for t in range(ppo_steps_per_iter):
            if should_stop():
                return None, terminal_reasons
            xn = np.clip((obs - obs_mean) / safe_std, -4.0, 4.0)[None, :]
            mu, _ = _mlp_forward_cache(xn, policy)
            v_pred, _ = _mlp_forward_cache(xn, value_net, tanh_out=False)
            noise = rng.standard_normal(2).astype(np.float32) * action_std
            action = mu[0] + noise
            logp = -0.5 * np.sum((noise / action_std) ** 2)

            buf_obs[t] = xn[0]
            buf_act[t] = action
            buf_logp[t] = logp
            buf_val[t] = v_pred[0, 0]

            next_obs, reward, terminated, truncated, info = env.step(action)
            buf_rew[t] = reward
            buf_done[t] = terminated or truncated
            if not terminated:
                next_x = np.clip((next_obs - obs_mean) / safe_std, -4.0, 4.0)[None, :]
                next_value, _ = _mlp_forward_cache(next_x, value_net, tanh_out=False)
                buf_next_val[t] = next_value[0, 0]
            if buf_done[t]:
                reason = info["termination_reason"]
                terminal_reasons[reason] = terminal_reasons.get(reason, 0) + 1
                obs, _ = env.reset(seed=next(episode_seeds))
            else:
                obs = next_obs

        adv = _advantages(buf_rew, buf_val, buf_next_val, buf_done, gamma=self.gamma)
        returns = adv + buf_val
        self._optimize_batch(buf_obs, buf_act, buf_logp, adv, returns, should_stop)
        return obs, terminal_reasons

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
        chunks_obs, chunks_act, chunks_lp, chunks_adv, chunks_ret = [], [], [], [], []
        collected_total = 0
        for idx, (payload, reasons, end_seed) in enumerate(results):
            for k, cnt in reasons.items():
                merged_reasons[k] = merged_reasons.get(k, 0) + cnt
            if payload is None:
                return None, new_seeds, merged_reasons, collected_total
            ob_end, (bo, ba, bl, badv, bret, n_steps) = payload
            new_obs.append(ob_end)
            new_seeds[idx] = end_seed
            chunks_obs.append(bo)
            chunks_act.append(ba)
            chunks_lp.append(bl)
            chunks_adv.append(badv)
            chunks_ret.append(bret)
            collected_total += n_steps

        self._optimize_batch(
            np.concatenate(chunks_obs, axis=0),
            np.concatenate(chunks_act, axis=0),
            np.concatenate(chunks_lp, axis=0),
            np.concatenate(chunks_adv, axis=0),
            np.concatenate(chunks_ret, axis=0),
            should_stop,
        )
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
        learning_rate: float = 1.5e-2,
        sigma: float = 0.035,
        population: int = 8,
    ) -> None:
        self.policy = policy
        self.obs_mean = obs_mean
        self.safe_std = np.maximum(obs_std, 0.25)
        self.rng = rng
        self.sigma = max(0.01, float(sigma))
        self.population = max(4, int(population) // 2 * 2)
        self.opt = _Adam(policy, lr=max(2e-3, learning_rate * 40.0))

    def _rollout_candidate(
        self,
        env,
        candidate: dict[str, np.ndarray],
        seed: int,
        max_steps: int,
        should_stop,
    ) -> tuple[float | None, str, int]:
        obs, _ = env.reset(seed=seed)
        total_r = 0.0
        steps = 0
        reason = "time_limit"
        for _ in range(max_steps):
            if should_stop():
                return None, reason, steps
            xn = np.clip((obs - self.obs_mean) / self.safe_std, -4.0, 4.0)[None, :]
            mu, _ = _mlp_forward_cache(xn, candidate, tanh_out=True)
            obs, reward, term, trunc, info = env.step(mu[0])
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
        noises: list[dict[str, np.ndarray]] = []
        candidates: list[dict[str, np.ndarray]] = []
        for _ in range(pairs):
            eps = {k: self.rng.standard_normal(v.shape).astype(np.float32) for k, v in self.policy.items()}
            noises.append(eps)
            candidates.append({k: self.policy[k] + self.sigma * eps[k] for k in WEIGHT_NAMES})
            candidates.append({k: self.policy[k] - self.sigma * eps[k] for k in WEIGHT_NAMES})

        # 每对正负扰动共用同一随机种子，大幅降低方差
        pair_seeds = [(seed_base + i) % 100 for i in range(pairs)]
        cand_seeds = [pair_seeds[i // 2] for i in range(len(candidates))]
        scores = np.zeros(len(candidates), dtype=np.float32)
        reasons: dict[str, int] = {}
        total_steps = 0

        workers = max(1, len(envs))
        idx_cursor = 0
        while idx_cursor < len(candidates):
            batch_ids = list(range(idx_cursor, min(len(candidates), idx_cursor + workers)))

            def _eval_task(slot_and_cid: tuple[int, int]):
                slot, cid = slot_and_cid
                return cid, self._rollout_candidate(
                    envs[slot], candidates[cid], cand_seeds[cid], eval_steps, should_stop
                )

            jobs = list(enumerate(batch_ids))
            if executor is not None and len(jobs) > 1:
                outs = list(executor.map(_eval_task, jobs))
            else:
                outs = [_eval_task(j) for j in jobs]

            for cid, (ret, reason, steps) in outs:
                total_steps += steps
                if ret is None:
                    return False, reasons, total_steps
                scores[cid] = float(ret)
                reasons[reason] = reasons.get(reason, 0) + 1
            idx_cursor += len(batch_ids)

        # 居中秩变换（Centered Rank Shaping），对异常碰撞罚分鲁棒
        order = np.argsort(scores)
        ranks = np.empty_like(scores)
        ranks[order] = np.linspace(-0.5, 0.5, len(scores), dtype=np.float32)

        grads = {k: np.zeros_like(v) for k, v in self.policy.items()}
        inv = 1.0 / (2.0 * pairs * self.sigma)
        for p_idx, eps in enumerate(noises):
            diff_rank = float(ranks[2 * p_idx] - ranks[2 * p_idx + 1])
            for k in WEIGHT_NAMES:
                # Adam 执行最小化，因此梯度取负号以最大化回报
                grads[k] -= (diff_rank * inv) * eps[k]
        self.opt.step(self.policy, grads, max_norm=1.5)
        return True, reasons, total_steps
