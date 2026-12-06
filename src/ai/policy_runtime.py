"""纯 NumPy 零 PyTorch 策略推理运行时与权威 AIController。

架构边界：
  AIController 实现 controls.Controller 协议，直接输出标准 Control(steer, throttle, brake, 1)，
  绝不模拟键盘按键；推理仅依赖 numpy，可在独立 UE5 SimBundle 中零 Torch 运行且单步 < 0.1 ms。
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
    ASPHALT_HALF_WIDTH,
    FRONT_RANGE_M,
    LANE_CENTERS,
    OBS_DIM,
    REAR_RANGE_M,
    extract_observation_from_raw,
    extract_observation_from_snapshot,
)
from ai.rule_policy import RuleBaselinePolicy
from ai.scenarios import STYLE_BEHAVIORS, TACTICAL_COMMANDS
from vehicle_state import Control

DEFAULT_AI_WEIGHTS_REL = Path("assets") / "game" / "ai" / "highway-ppo-v1.npz"


def save_mlp_weights(
    path: str | Path,
    weights: dict[str, np.ndarray],
    metadata: dict | None = None,
) -> Path:
    """将 3 层 MLP 权重原子保存为紧凑 .npz 文件（纯 NumPy 格式）。"""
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
    meta_str = json.dumps(metadata or {}, ensure_ascii=False)
    payload["metadata_json"] = np.array(meta_str)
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
        label = "AI巡航 (PPO)"
        if float(out[1]) < -0.25:
            label = "AI减速 (PPO)"
        elif abs(float(out[0])) > 0.22:
            label = "AI转向 (PPO)"
        return out, label


_COACH_TO_STYLE = {
    1: "cautious",
    2: "balanced",
    3: "racer",
    4: "weaver",
}


def modulate_driving_action(
    obs: np.ndarray,
    raw_action: np.ndarray,
    *,
    style_preset: str = "balanced",
    coach_command: int = 0,
    asphalt_mu: float = 1.0,
) -> tuple[np.ndarray, str]:
    """将车手性格风格或赛道内 B-Spec 教练指令显式映射到方向/油门偏置，并返回可读意图说明。"""
    cmd = int(coach_command)
    eff_style = _COACH_TO_STYLE.get(cmd, style_preset)
    spec = STYLE_BEHAVIORS.get(eff_style, STYLE_BEHAVIORS["balanced"])
    steer = float(raw_action[0])
    accel = float(raw_action[1])

    speed_mps = max(0.0, float(obs[0]) * 50.0)
    speed_kmh = speed_mps * 3.6
    road_lat = float(obs[12]) * ASPHALT_HALF_WIDTH
    heading_err = float(obs[13]) * 0.5
    curv_near = abs(float(obs[20])) / 50.0
    curv_mid = abs(float(obs[21])) / 50.0
    curv_peak = max(curv_near, curv_mid)

    cur_lane = 0 if road_lat < -2.25 else (2 if road_lat > 2.25 else 1)
    front_gap = [float(obs[24 + i * 8]) * FRONT_RANGE_M for i in range(3)]
    front_rel_v = [float(obs[24 + i * 8 + 1]) * 40.0 for i in range(3)]
    rear_gap = [float(obs[24 + i * 8 + 4]) * REAR_RANGE_M for i in range(3)]

    mu_eff = max(0.35, float(asphalt_mu))
    wet_scale = 0.78 if mu_eff < 0.55 else (0.90 if mu_eff < 0.80 else 1.0)
    # 与 DriverAssist 真实 4.5 m/s^2 转向侧向限幅对齐，避免 racer 在急弯中强行推油导致推头撞墙
    lat_budget = min(5.6, 4.6 / max(0.5, spec.curve_caution)) * mu_eff
    curve_speed_kmh = 3.6 * math.sqrt(lat_budget / max(curv_peak, 1e-4))
    target_kmh = min(spec.target_speed_kmh * wet_scale, curve_speed_kmh)

    intent = f"{TACTICAL_COMMANDS.get(cmd, ('自主发挥', ''))[0]} · {spec.label}" if cmd > 0 else spec.label
    cur_front = front_gap[cur_lane]
    cur_rel_v = front_rel_v[cur_lane]

    # 1. 纵向速度与弯道安全调制
    if cur_front < 24.0 and cur_rel_v < -1.5:
        brake_push = min(0.65, (24.0 - cur_front) / 26.0 * spec.curve_caution)
        accel = min(accel, -brake_push)
        intent = "前车逼近 · 提前收油跟刹"
    elif speed_kmh > target_kmh + 6.0:
        over = min(1.0, (speed_kmh - target_kmh) / 30.0)
        accel -= over * (0.52 if curv_peak > 0.004 else 0.28) * max(0.85, spec.curve_caution)
        intent = "弯前提前收油控速" if curv_peak > 0.004 else "压低巡航车速"
    elif speed_kmh < target_kmh - 6.0 and cur_front > 28.0 and curv_peak < 0.0055:
        accel += spec.throttle_bias
        if cmd == 3 or eff_style == "racer":
            intent = "出弯全油门冲刺"

    # 2. 横向车道居中与主动抽头超车调制（steer > 0 向右增大 road_lat，steer < 0 向左减小 road_lat）
    overtaking = False
    if (
        spec.overtake_bias > 0.01
        and cur_front < spec.overtake_gap_m
        and cur_rel_v < 2.5
        and speed_kmh > 36.0
        and curv_near < 0.0085
    ):
        best_lane = cur_lane
        best_gap = cur_front
        for cand in (cur_lane - 1, cur_lane + 1):
            if 0 <= cand <= 2:
                fg = front_gap[cand]
                rg = rear_gap[cand]
                if fg > max(34.0, cur_front + 16.0) and rg > 15.0 and fg > best_gap:
                    best_gap = fg
                    best_lane = cand
        if best_lane != cur_lane:
            target_lat = LANE_CENTERS[best_lane]
            lat_delta = target_lat - road_lat
            steer_nudge = max(-spec.overtake_bias, min(spec.overtake_bias, lat_delta * 0.11 + heading_err * 0.25))
            steer += steer_nudge
            accel = max(accel, 0.28 + spec.throttle_bias * 0.5)
            overtaking = True
            intent = "向左侧寻缝抽头超车" if best_lane < cur_lane else "向右侧寻缝抽头超车"

    if not overtaking and spec.lane_pull > 0.01 and abs(road_lat) < ASPHALT_HALF_WIDTH - 0.5:
        lat_err = LANE_CENTERS[cur_lane] - road_lat
        steer += max(-0.18, min(0.18, lat_err * 0.08 * spec.lane_pull))

    out = np.array([max(-1.0, min(1.0, steer)), max(-1.0, min(1.0, accel))], dtype=np.float32)
    return out, intent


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
        style_preset: str = "balanced",
        coach_command: int = 0,
        enable_style_modulation: bool = False,
    ) -> None:
        self.road = road
        self.sim = sim
        self.policy = policy
        self.policy_name = policy_name
        self.control_interval = float(control_interval)
        self.style_preset = str(style_preset or "balanced")
        self.coach_command = int(coach_command)
        self.enable_style_modulation = bool(enable_style_modulation)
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
            if self.sim is not None and hasattr(self.sim, "_raw"):
                obs = extract_observation_from_raw(self.sim._raw, self.road)
            else:
                obs = extract_observation_from_snapshot(state, self.road)
            prev_steer = float(self.last_action[0])
            action, label = self.policy.predict(obs, dt=self.control_interval)
            intent = label
            if (self.enable_style_modulation or self.coach_command > 0) and not isinstance(
                self.policy, RuleBaselinePolicy
            ):
                mu = float(getattr(self.sim, "asphalt_mu", 1.0)) if self.sim is not None else 1.0
                action, intent = modulate_driving_action(
                    obs,
                    action,
                    style_preset=self.style_preset,
                    coach_command=self.coach_command,
                    asphalt_mu=mu,
                )
            self.last_obs = obs.copy()
            self.last_action = np.asarray(action, dtype=np.float32).reshape(2)
            self.last_steer_delta = float(self.last_action[0]) - prev_steer
            self.intent_label = intent
            self.status_label = f"训练策略 · {intent}" if self.policy_name == "trained" and intent else (
                "训练策略试跑" if self.policy_name == "trained" else label
            )
            self._last_control = action_to_control(self.last_action)
        return self._last_control
