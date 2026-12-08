"""纯 NumPy 零 PyTorch 策略推理运行时与权威 AIController（44 维自适应观测 v2）。

架构边界：
  1. AIController 实现 controls.Controller 协议，直接输出标准 Control(steer, throttle, brake, 1)，绝不模拟键盘；
  2. 常规推理与训练直接执行神经网络原始输出，不再叠加厚重规则外挂暗中代驾；
  3. 仅当玩家在赛道带教中显式下达 [1~4] 现场战术指令时，才叠加透明、温和的战术意图偏置。
"""

from __future__ import annotations

import json
import math
import os
import tempfile
from pathlib import Path

import numpy as np

from ai.highway_env import action_to_control
from ai.observation import (
    FRONT_RANGE_M,
    OBS_DIM,
    OBS_VERSION,
    extract_observation_from_raw,
    extract_observation_from_snapshot,
)
from ai.rule_policy import RuleBaselinePolicy
from ai.scenarios import TACTICAL_COMMANDS
from vehicle_state import Control

DEFAULT_AI_WEIGHTS_REL = Path("assets") / "game" / "ai" / "highway-ppo-v1.npz"


def save_mlp_weights(
    path: str | Path,
    weights: dict[str, np.ndarray],
    metadata: dict | None = None,
) -> Path:
    """将 3 层 MLP 权重原子保存为紧凑 .npz 文件（纯 NumPy 格式，标注 obs_version=2）。"""
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    payload: dict[str, np.ndarray] = {}
    for key in ("W0", "b0", "W1", "b1", "W2", "b2"):
        if key not in weights:
            raise ValueError(f"缺少必要权重张量：{key}")
        arr = np.asarray(weights[key], dtype=np.float32)
        if not np.all(np.isfinite(arr)):
            raise ValueError(f"权重张量 {key} 含非有限值")
        payload[key] = arr
    if "obs_mean" in weights and "obs_std" in weights:
        payload["obs_mean"] = np.asarray(weights["obs_mean"], dtype=np.float32)
        payload["obs_std"] = np.asarray(weights["obs_std"], dtype=np.float32)
    meta = dict(metadata or {})
    meta["obs_version"] = OBS_VERSION
    meta["obs_dim"] = OBS_DIM
    payload["metadata_json"] = np.array(json.dumps(meta, ensure_ascii=False))
    fd, name = tempfile.mkstemp(dir=out.parent, prefix=f".{out.stem}-", suffix=".npz")
    temp_path = Path(name)
    try:
        with os.fdopen(fd, "wb") as temporary:
            np.savez_compressed(temporary, **payload)
        temp_path.replace(out)
    finally:
        temp_path.unlink(missing_ok=True)
    return out


class MLPPolicyRuntime:
    """纯 NumPy 2 隐层 tanh MLP 推理引擎（单步 < 0.05 ms）。"""

    def __init__(
        self,
        *,
        W0: np.ndarray,
        b0: np.ndarray,
        W1: np.ndarray,
        b1: np.ndarray,
        W2: np.ndarray,
        b2: np.ndarray,
        obs_mean: np.ndarray | None = None,
        obs_std: np.ndarray | None = None,
        metadata: dict | None = None,
    ) -> None:
        self.W0 = np.asarray(W0, dtype=np.float32)
        self.b0 = np.asarray(b0, dtype=np.float32)
        self.W1 = np.asarray(W1, dtype=np.float32)
        self.b1 = np.asarray(b1, dtype=np.float32)
        self.W2 = np.asarray(W2, dtype=np.float32)
        self.b2 = np.asarray(b2, dtype=np.float32)
        self.obs_mean = None if obs_mean is None else np.asarray(obs_mean, dtype=np.float32)
        self.obs_std = None if obs_std is None else np.asarray(obs_std, dtype=np.float32)
        self._inv_safe_std = (
            None if self.obs_std is None else (1.0 / np.maximum(self.obs_std, 0.25)).astype(np.float32)
        )
        self.metadata = dict(metadata or {})
        self._validate()

    def _validate(self) -> None:
        if self.W0.ndim != 2 or self.W0.shape[0] != OBS_DIM:
            raise ValueError(f"W0 形状无效：{self.W0.shape}，期望 ({OBS_DIM}, H1)")
        h1 = self.W0.shape[1]
        if self.b0.shape != (h1,):
            raise ValueError(f"b0 形状无效：{self.b0.shape}")
        if self.W1.ndim != 2 or self.W1.shape[0] != h1:
            raise ValueError(f"W1 形状无效：{self.W1.shape}")
        h2 = self.W1.shape[1]
        if self.b1.shape != (h2,):
            raise ValueError(f"b1 形状无效：{self.b1.shape}")
        if self.W2.shape != (h2, 2) or self.b2.shape != (2,):
            raise ValueError(f"输出层形状无效：W2={self.W2.shape}, b2={self.b2.shape}")
        for name, arr in (
            ("W0", self.W0),
            ("b0", self.b0),
            ("W1", self.W1),
            ("b1", self.b1),
            ("W2", self.W2),
            ("b2", self.b2),
        ):
            if not np.all(np.isfinite(arr)):
                raise ValueError(f"模型参数 {name} 含 NaN/Inf")
        if self.obs_mean is not None and (
            self.obs_mean.shape != (OBS_DIM,) or not np.all(np.isfinite(self.obs_mean))
        ):
            raise ValueError("obs_mean 形状或数值无效")
        if self.obs_std is not None and (
            self.obs_std.shape != (OBS_DIM,) or not np.all(np.isfinite(self.obs_std))
        ):
            raise ValueError("obs_std 形状或数值无效")

    @classmethod
    def from_npz(cls, path: str | Path) -> MLPPolicyRuntime:
        p = Path(path)
        if not p.is_file():
            raise FileNotFoundError(f"AI 策略权重文件不存在：{p}")
        try:
            with np.load(p, allow_pickle=False) as data:
                for key in ("W0", "b0", "W1", "b1", "W2", "b2"):
                    if key not in data:
                        raise ValueError(f"AI 权重文件缺少字段：{key}")
                obs_mean = data.get("obs_mean")
                obs_std = data.get("obs_std")
                metadata = {}
                if "metadata_json" in data:
                    metadata = json.loads(str(data["metadata_json"].item()))
                return cls(
                    W0=data["W0"],
                    b0=data["b0"],
                    W1=data["W1"],
                    b1=data["b1"],
                    W2=data["W2"],
                    b2=data["b2"],
                    obs_mean=obs_mean,
                    obs_std=obs_std,
                    metadata=metadata,
                )
        except FileNotFoundError:
            raise
        except Exception as exc:
            raise ValueError(f"AI 策略权重损坏或格式不兼容 ({p.name})：{exc}") from exc

    def predict(self, obs: np.ndarray, dt: float = 0.05) -> tuple[np.ndarray, str]:
        del dt
        x = obs if (isinstance(obs, np.ndarray) and obs.dtype == np.float32) else np.asarray(obs, dtype=np.float32)
        if self.obs_mean is not None and self._inv_safe_std is not None:
            x = np.clip((x - self.obs_mean) * self._inv_safe_std, -4.0, 4.0)
        h1 = np.tanh(x @ self.W0 + self.b0)
        h2 = np.tanh(h1 @ self.W1 + self.b1)
        out = np.tanh(h2 @ self.W2 + self.b2)
        if out.dtype != np.float32:
            out = out.astype(np.float32)
        label = "AI 巡航"
        if float(out[1]) < -0.25:
            label = "AI 制动"
        elif abs(float(out[0])) > 0.22:
            label = "AI 过弯"
        return out, label


def apply_coach_command(
    obs: np.ndarray,
    raw_action: np.ndarray,
    *,
    coach_command: int = 0,
) -> tuple[np.ndarray, str]:
    """仅响应玩家现场按 [1~4] 下达的战术指令，做轻量、透明的油门/抽头倾向偏置；0=完全自主发挥。"""
    cmd = int(coach_command)
    steer = float(raw_action[0])
    accel = float(raw_action[1])
    if cmd <= 0:
        return np.array([max(-1.0, min(1.0, steer)), max(-1.0, min(1.0, accel))], dtype=np.float32), "自主发挥"

    speed_kmh = max(0.0, float(obs[0]) * 50.0) * 3.6
    curv_peak = max(abs(float(obs[23])), abs(float(obs[24]))) / 50.0
    asphalt_mu = max(0.35, min(1.2, float(obs[27]) if float(obs[27]) > 0.1 else 1.0))
    front_gap = float(obs[28]) * FRONT_RANGE_M
    left_gap = float(obs[32]) * FRONT_RANGE_M
    right_gap = float(obs[36]) * FRONT_RANGE_M
    left_margin = float(obs[13]) * 10.0
    right_margin = float(obs[14]) * 10.0

    label = TACTICAL_COMMANDS.get(cmd, ("自主发挥", ""))[0]
    if cmd == 1:
        # 稳健保胎：压低巡航上限，弯前温和收油
        cap_kmh = min(92.0, 3.6 * math.sqrt(3.6 * asphalt_mu / max(curv_peak, 1e-4)))
        if speed_kmh > cap_kmh:
            accel -= min(0.45, (speed_kmh - cap_kmh) / 35.0)
        else:
            accel -= 0.08
    elif cmd == 2:
        # 正常节奏：轻度限速稳定巡航
        cap_kmh = min(115.0, 3.6 * math.sqrt(4.2 * asphalt_mu / max(curv_peak, 1e-4)))
        if speed_kmh > cap_kmh + 6.0:
            accel -= min(0.35, (speed_kmh - cap_kmh) / 40.0)
    elif cmd == 3:
        # 全力提速：直道与缓弯加推油门
        if front_gap > 30.0 and curv_peak < 0.006:
            accel += 0.22
    elif cmd == 4:
        # 伺机超车：前方遇慢车且侧方净空充足时给轻度抽头倾向
        if front_gap < 48.0 and curv_peak < 0.008 and speed_kmh > 36.0:
            if left_margin > 2.4 and left_gap > max(36.0, front_gap + 14.0) and left_gap >= right_gap:
                steer -= 0.22
                accel = max(accel, 0.25)
                label = "指令 · 左侧超车"
            elif right_margin > 2.4 and right_gap > max(36.0, front_gap + 14.0):
                steer += 0.22
                accel = max(accel, 0.25)
                label = "指令 · 右侧超车"

    out = np.array([max(-1.0, min(1.0, steer)), max(-1.0, min(1.0, accel))], dtype=np.float32)
    return out, label


class AIController:
    """实现 controls.Controller 的 20 Hz 权威自动驾驶控制器。"""

    def __init__(
        self,
        road,
        *,
        policy: MLPPolicyRuntime | RuleBaselinePolicy,
        policy_name: str = "ppo",
        control_interval: float = 0.05,
        sim=None,
        coach_command: int = 0,
    ) -> None:
        self.road = road
        self.sim = sim
        self.policy = policy
        self.policy_name = policy_name
        self.control_interval = float(control_interval)
        self.coach_command = int(coach_command)
        self._accum_dt = self.control_interval
        self._last_control = Control()
        self.last_action = np.zeros(2, dtype=np.float32)
        self.last_obs: np.ndarray | None = None
        self.last_steer_delta: float = 0.0
        self.status_label = "AI待命"
        self.intent_label = ""

    def reset(self) -> None:
        self._accum_dt = self.control_interval
        self._last_control = Control()
        self.last_action = np.zeros(2, dtype=np.float32)
        self.last_obs = None
        self.last_steer_delta = 0.0
        self.status_label = "AI待命"
        self.intent_label = ""
        if isinstance(self.policy, RuleBaselinePolicy):
            self.policy.reset()

    def sample(self, state, dt: float) -> Control:
        self._accum_dt += max(0.0, float(dt))
        if self._accum_dt + 1e-9 >= self.control_interval:
            self._accum_dt = 0.0
            if self.sim is not None and hasattr(self.sim, "extract_racer_obs"):
                obs = self.sim.extract_racer_obs(-1)
            elif self.sim is not None and hasattr(self.sim, "_raw"):
                mu = float(getattr(self.sim, "asphalt_mu", 1.0))
                obs = extract_observation_from_raw(self.sim._raw, self.road, asphalt_mu=mu)
            else:
                obs = extract_observation_from_snapshot(state, self.road)
            prev_steer = float(self.last_action[0])
            action, label = self.policy.predict(obs, dt=self.control_interval)
            intent = label
            if self.coach_command > 0 and not isinstance(self.policy, RuleBaselinePolicy):
                action, intent = apply_coach_command(obs, action, coach_command=self.coach_command)
            self.last_obs = obs.copy()
            self.last_action = np.asarray(action, dtype=np.float32).reshape(2)
            self.last_steer_delta = float(self.last_action[0]) - prev_steer
            self.intent_label = intent
            self.status_label = f"AI 车手 · {intent}" if self.policy_name == "trained" and intent else label
            self._last_control = action_to_control(self.last_action)
        return self._last_control
