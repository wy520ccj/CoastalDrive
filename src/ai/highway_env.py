"""直连纯 C++20 fast_game_engine.dll 的极速无头 Gymnasium 驾驶环境。

特点：
1. 20 Hz 决策（6 x 120 Hz C++20 物理子步），零 Panda3D/UE5/OpenAL 开销；
2. 支持 Level 1（无车流弯坡道）与 Level 2（三车道 6/12/18 车无限高速）；
3. 固定种子完全确定性复现，持续暴露 SolverDiagnostics，严禁瞬移或关闭碰撞刷分。
"""

from __future__ import annotations

import math
from dataclasses import asdict
from typing import ClassVar

import numpy as np

from ai.observation import LANE_CENTERS, OBS_DIM, extract_observation_from_raw
from ai.scenarios import RewardConfig
from driver_assist import GAME_INPUT
from game_fast_backend import FastGameSimulation
from vehicle_config import CAR
from vehicle_state import FIXED_DT, Control

try:
    import gymnasium as gym
    from gymnasium import spaces

    _GYM_AVAILABLE = True
except ImportError:  # pragma: no cover - 无 gymnasium 时的轻量兼容
    gym = None
    spaces = None
    _GYM_AVAILABLE = False


class _FallbackBox:
    """无 gymnasium 安装时的轻量 Box 空间占位。"""

    def __init__(self, low: float, high: float, shape: tuple[int, ...], dtype=np.float32):
        self.low = np.full(shape, low, dtype=dtype)
        self.high = np.full(shape, high, dtype=dtype)
        self.shape = shape
        self.dtype = np.dtype(dtype)

    def sample(self) -> np.ndarray:
        return np.random.uniform(self.low, self.high).astype(self.dtype)

    def contains(self, x) -> bool:
        arr = np.asarray(x, dtype=self.dtype)
        return arr.shape == self.shape and bool(np.all(arr >= self.low) and np.all(arr <= self.high))


_EnvBase = gym.Env if _GYM_AVAILABLE else object


def action_to_control(action: np.ndarray) -> Control:
    """将连续 2 维动作 [-1, 1]^2 转换为权威 Control(steer, throttle, brake, direction=1)。"""
    steer = float(np.clip(action[0], -1.0, 1.0))
    accel = float(np.clip(action[1], -1.0, 1.0))
    if not math.isfinite(steer):
        steer = 0.0
    if not math.isfinite(accel):
        accel = 0.0
    if accel >= 0.0:
        return Control(steering=steer, throttle=accel, brake=0.0, direction=1)
    return Control(steering=steer, throttle=0.0, brake=-accel, direction=1)


class CoastalHighwayEnv(_EnvBase):
    """CoastalDrive 纯 C++20 极速强化学习驾驶环境。"""

    metadata: ClassVar[dict] = {"render_modes": []}

    def __init__(
        self,
        *,
        mode: str = "highway",
        track: str = "endless",
        traffic_count: int | None = None,
        road_shape: str = "curves",
        target_distance_m: float = 5000.0,
        max_steps: int = 4400,
        substeps: int = 6,
        vehicle_config=CAR,
        input_config=GAME_INPUT,
        controller_profile: dict | None = None,
        asphalt_mu: float = 1.0,
        wind: tuple[float, float, float] = (0.0, 0.0, 0.0),
        traffic_scenario: int = 0,
        traffic_intensity: float = 0.0,
        reward_config: RewardConfig | None = None,
        seed: int = 0,
    ) -> None:
        if _GYM_AVAILABLE:
            super().__init__()
        if mode not in ("track", "highway"):
            raise ValueError(f"不支持的环境模式：{mode!r}，可选 'track' 或 'highway'")
        self.mode = mode
        self.track = str(track)
        self.road_shape = road_shape
        self.traffic_count = 0 if mode == "track" else (12 if traffic_count is None else int(traffic_count))
        self.target_distance_m = float(target_distance_m)
        self.max_steps = int(max_steps)
        self.substeps = max(1, int(substeps))
        self.vehicle_config = vehicle_config
        self.input_config = input_config
        self.controller_profile = controller_profile
        self.asphalt_mu = max(0.25, min(1.3, float(asphalt_mu)))
        self.wind = tuple(float(v) for v in wind)
        self.traffic_scenario = int(traffic_scenario)
        self.traffic_intensity = max(0.0, min(1.0, float(traffic_intensity)))
        self.reward_config = (reward_config or RewardConfig()).clamped()
        self._seed = int(seed)

        box_cls = spaces.Box if _GYM_AVAILABLE else _FallbackBox
        self.observation_space = box_cls(low=-5.0, high=5.0, shape=(OBS_DIM,), dtype=np.float32)
        self.action_space = box_cls(low=-1.0, high=1.0, shape=(2,), dtype=np.float32)

        self.sim: FastGameSimulation | None = None
        self._start_s = 0.0
        self._prev_s = 0.0
        self._progress_m = 0.0
        self._prev_steer = 0.0
        self._prev_collisions = 0
        self._steps = 0
        self._stall_steps = 0
        self._offroad_steps = 0
        self._overtakes = 0
        self._passed_npcs: set[tuple[int, int]] = set()
        self._ahead_npcs: set[tuple[int, int]] = set()
        self._last_min_ttc = 99.0
        self._last_reward_terms: dict[str, float] = {
            "speed": 0.0,
            "safety": 0.0,
            "lane": 0.0,
            "smooth": 0.0,
            "overtake": 0.0,
        }

    def _ensure_sim(self, seed: int) -> None:
        if self.sim is None or self.sim.closed:
            self.sim = FastGameSimulation(
                seed=seed,
                track=self.track,
                wind=self.wind,
                road_shape=self.road_shape,
                traffic_count=self.traffic_count,
                config=self.vehicle_config,
                input_config=self.input_config,
                controller_profile=self.controller_profile,
                asphalt_mu=self.asphalt_mu,
                traffic_scenario=self.traffic_scenario,
                traffic_intensity=self.traffic_intensity,
            )
        else:
            self.sim.asphalt_mu = self.asphalt_mu
            self.sim.wind = self.wind
            self.sim.traffic_scenario = self.traffic_scenario
            self.sim.traffic_intensity = self.traffic_intensity
            self.sim.reset(seed)

    def reset(self, *, seed: int | None = None, options: dict | None = None):
        if _GYM_AVAILABLE:
            super().reset(seed=seed)
        if seed is not None:
            self._seed = int(seed)
        if options:
            rebuild = False
            if "traffic_count" in options:
                new_tc = int(options["traffic_count"])
                if new_tc != self.traffic_count:
                    self.traffic_count = new_tc
                    rebuild = True
            if "track" in options and str(options["track"]) != self.track:
                self.track = str(options["track"])
                rebuild = True
            if "road_shape" in options and str(options["road_shape"]) != self.road_shape:
                self.road_shape = str(options["road_shape"])
                rebuild = True
            if "asphalt_mu" in options:
                self.asphalt_mu = max(0.25, min(1.3, float(options["asphalt_mu"])))
            if "wind" in options:
                self.wind = tuple(float(v) for v in options["wind"])
            if "traffic_scenario" in options:
                self.traffic_scenario = int(options["traffic_scenario"])
            if "traffic_intensity" in options:
                self.traffic_intensity = max(0.0, min(1.0, float(options["traffic_intensity"])))
            if "reward_config" in options and isinstance(options["reward_config"], RewardConfig):
                self.reward_config = options["reward_config"].clamped()
            if rebuild and self.sim is not None:
                self.sim.close()
                self.sim = None
        self._ensure_sim(self._seed)
        assert self.sim is not None
        raw = self.sim._raw
        self._start_s = float(raw.road_s)
        self._prev_s = self._start_s
        self._progress_m = 0.0
        self._prev_steer = 0.0
        self._prev_collisions = int(raw.collisions)
        self._steps = 0
        self._stall_steps = 0
        self._offroad_steps = 0
        self._overtakes = 0
        self._passed_npcs.clear()
        self._ahead_npcs.clear()
        self._last_min_ttc = 99.0
        self._last_reward_terms = {
            "speed": 0.0,
            "safety": 0.0,
            "lane": 0.0,
            "smooth": 0.0,
            "overtake": 0.0,
        }

        obs = extract_observation_from_raw(raw, self.sim.road)
        return obs, self._build_info(finished=False, reason="")

    def _update_overtakes_and_ttc(self, raw, cur_s: float, lat: float, speed: float) -> tuple[int, float]:
        count = min(int(raw.traffic_count), len(raw.traffic))
        if count <= 0:
            return 0, 99.0
        gained = 0
        min_ttc = 99.0
        for i in range(count):
            car = raw.traffic[i]
            if not int(car.active):
                continue
            key = (i, int(car.generation))
            ds = float(car.s) - cur_s
            if 0.0 < ds <= 95.0:
                self._ahead_npcs.add(key)
                if abs(float(car.lateral) - lat) < 2.2:
                    closing = speed - float(car.speed)
                    if closing > 0.5:
                        ttc = max(0.05, (ds - 4.3) / closing)
                        min_ttc = min(min_ttc, ttc)
            elif -45.0 <= ds <= -3.0 and key in self._ahead_npcs and key not in self._passed_npcs:
                self._passed_npcs.add(key)
                gained += 1
        return gained, min_ttc

    def step(self, action):
        if self.sim is None or self.sim.closed:
            raise RuntimeError("请先调用 reset() 再执行 step()")
        act = np.asarray(action, dtype=np.float32).reshape(2)
        control = action_to_control(act)
        self.sim.step_fast_control(control, substeps=self.substeps, dt=FIXED_DT)

        raw = self.sim._raw
        self._steps += 1

        cur_s = float(raw.road_s)
        if self.track == "coastal":
            delta_s = float(self.sim.road.delta(cur_s, self._prev_s))
        else:
            delta_s = cur_s - self._prev_s
        self._prev_s = cur_s
        self._progress_m += delta_s
        progress_m = self._progress_m

        speed = float(raw.speed)
        lat = float(raw.road_lateral)
        ay = float(raw.lateral_acceleration)
        on_asphalt = bool(int(raw.on_asphalt))
        collisions = int(raw.collisions)
        new_collision = collisions > self._prev_collisions
        self._prev_collisions = collisions

        # 防停滞与越界计数
        if self._steps > 40 and speed < 1.5:
            self._stall_steps += 1
        else:
            self._stall_steps = 0

        if not on_asphalt:
            self._offroad_steps += 1
        else:
            self._offroad_steps = 0

        # 物理对齐、防钻漏洞的参数化奖励（支持玩家实时调参）
        rc = self.reward_config
        steer_delta = control.steering - self._prev_steer
        self._prev_steer = control.steering
        lane_offset = min(abs(lat - c) for c in LANE_CENTERS) if self.traffic_count > 0 else abs(lat)
        gained_overtakes, min_ttc = self._update_overtakes_and_ttc(raw, cur_s, lat, speed)
        if gained_overtakes and on_asphalt and not new_collision:
            self._overtakes += gained_overtakes
        else:
            gained_overtakes = 0
        self._last_min_ttc = min_ttc

        speed_term = 0.12 * delta_s * rc.speed_weight
        if on_asphalt and speed >= 8.0:
            speed_term += 0.04 * min(speed / 32.0, 1.15) * rc.speed_weight
        elif self._steps > 40 and speed < 4.0:
            speed_term -= 0.08 * rc.speed_weight

        lane_term = -0.015 * (lane_offset * lane_offset) * rc.lane_weight

        excess_ay = max(0.0, abs(ay) - 4.5 * max(0.45, self.asphalt_mu))
        smooth_term = -(0.03 * (steer_delta * steer_delta) + 0.01 * (excess_ay * excess_ay)) * rc.smooth_weight

        safety_term = 0.0
        if not on_asphalt:
            safety_term -= 0.25 * rc.safety_weight
        if min_ttc < 2.2:
            ttc_risk = (2.2 - min_ttc) / 2.2
            safety_term -= 0.12 * (ttc_risk * ttc_risk) * rc.safety_weight

        overtake_term = 0.45 * gained_overtakes * rc.overtake_weight

        reward = speed_term + lane_term + smooth_term + safety_term + overtake_term

        terminated = False
        truncated = False
        finished = False
        reason = ""

        if new_collision:
            col_pen = 15.0 * rc.safety_weight
            reward -= col_pen
            safety_term -= col_pen
            terminated = True
            reason = "collision"
        elif abs(lat) > 7.6 or self._offroad_steps >= 20:
            off_pen = 10.0 * rc.safety_weight
            reward -= off_pen
            safety_term -= off_pen
            terminated = True
            reason = "offroad"
        elif self._stall_steps >= 100:
            reward -= 5.0
            terminated = True
            reason = "stalled"
        elif progress_m >= self.target_distance_m:
            reward += 20.0
            terminated = True
            finished = True
            reason = "finished"
        elif self._steps >= self.max_steps:
            truncated = True
            reason = "time_limit"

        self._last_reward_terms = {
            "speed": round(speed_term, 4),
            "safety": round(safety_term, 4),
            "lane": round(lane_term, 4),
            "smooth": round(smooth_term, 4),
            "overtake": round(overtake_term, 4),
        }

        obs = extract_observation_from_raw(raw, self.sim.road)
        info = self._build_info(finished=finished, reason=reason)
        return obs, float(reward), terminated, truncated, info

    def _build_info(self, *, finished: bool, reason: str) -> dict:
        assert self.sim is not None
        raw = self.sim._raw
        diag = self.sim.solver_diagnostics
        return {
            "step": self._steps,
            "progress_m": float(self._progress_m),
            "speed_kmh": float(raw.speed) * 3.6,
            "road_lateral": float(raw.road_lateral),
            "lateral_accel": float(raw.lateral_acceleration),
            "on_asphalt": bool(int(raw.on_asphalt)),
            "collisions": int(raw.collisions),
            "overtakes": int(self._overtakes),
            "min_ttc_s": float(self._last_min_ttc),
            "asphalt_mu": float(self.asphalt_mu),
            "reward_terms": dict(self._last_reward_terms),
            "finished": finished,
            "termination_reason": reason,
            "solver_diagnostics": asdict(diag),
        }

    def close(self) -> None:
        if self.sim is not None:
            self.sim.close()
            self.sim = None
