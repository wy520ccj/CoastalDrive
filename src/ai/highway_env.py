"""直连纯 C++20 fast_game_engine.dll 的极速无头 Gymnasium 驾驶环境。

特点：
1. 20 Hz 决策（6 x 120 Hz C++20 物理子步），零 Panda3D/UE5/OpenAL 开销；
2. 支持 Level 1（无车流弯坡道）与 Level 2（三车道 6/12/18 车无限高速）；
3. 固定种子完全确定性复现，持续暴露 SolverDiagnostics，严禁瞬移或关闭碰撞刷分。
"""

from __future__ import annotations

import ctypes
import math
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
    steer = float(action[0])
    accel = float(action[1])
    if not math.isfinite(steer):
        steer = 0.0
    elif steer > 1.0:
        steer = 1.0
    elif steer < -1.0:
        steer = -1.0
    if not math.isfinite(accel):
        accel = 0.0
    elif accel > 1.0:
        accel = 1.0
    elif accel < -1.0:
        accel = -1.0
    if accel >= 0.0:
        return Control(steering=steer, throttle=accel, brake=0.0, direction=1)
    return Control(steering=steer, throttle=0.0, brake=-accel, direction=1)


def instantaneous_reward_terms(
    rc: RewardConfig,
    *,
    speed: float,
    lat: float,
    lane_offset: float,
    heading_err_rad: float,
    ay: float,
    steer_delta: float,
    on_asphalt: bool,
    min_ttc: float,
    asphalt_mu: float,
    ahead_curv: float,
) -> tuple[float, float, float]:
    """计算训练环境与透视共用的安全、车道和平顺奖励。"""
    # 使用正值有界对中与航向奖励，避免大横向偏移在无车流场景下累积巨额负分而诱发原地停滞
    lane_align = math.exp(-0.5 * (lane_offset / 1.8) ** 2)
    hdg_align = math.exp(-0.5 * (heading_err_rad / 0.35) ** 2)
    if on_asphalt and speed >= 3.0:
        lane_term = (0.09 * lane_align * hdg_align - 0.012 * min(lane_offset, 4.5)) * rc.lane_weight
    else:
        lane_term = -0.015 * min(lane_offset, 4.5) * rc.lane_weight

    # 钳制碰撞瞬态横向加速度尖峰，防止单帧异常负分污染价值网络
    excess_ay = min(8.0, max(0.0, abs(ay) - 4.5 * max(0.45, asphalt_mu)))
    smooth_term = -(0.03 * (steer_delta * steer_delta) + 0.008 * (excess_ay * excess_ay)) * rc.smooth_weight

    safety_term = 0.0
    if not on_asphalt:
        safety_term -= 0.28 * rc.safety_weight
    elif abs(lat) > 3.8 and speed >= 4.0:
        # 提前在距护栏 2.95m 处给出连续边缘排斥梯度，避免贴墙 0.15 秒前才收到惩罚
        edge_ratio = min(1.8, (abs(lat) - 3.8) / 2.2)
        safety_term -= 0.16 * (edge_ratio * edge_ratio) * rc.safety_weight
    if min_ttc < 2.2:
        ttc_risk = (2.2 - min_ttc) / 2.2
        safety_term -= 0.14 * (ttc_risk * ttc_risk) * rc.safety_weight
    # 与 DriverAssist 真实 4.5 m/s^2 转向限幅对齐的弯道入弯车速梯度，避免奖励鼓励超速推头撞墙
    if ahead_curv > 0.0035 and speed > 7.5:
        lat_budget = min(0.65 * max(0.35, asphalt_mu) * 9.81, 4.5 * min(1.0, max(0.45, asphalt_mu)))
        grip_v = math.sqrt(max(2.0, lat_budget) / ahead_curv)
        if speed > grip_v + 1.5:
            overspeed = min(4.5, (speed - grip_v - 1.5) / 4.0)
            safety_term -= 0.15 * overspeed * rc.safety_weight
    if on_asphalt and speed >= 4.0 and min_ttc >= 2.2 and abs(lat) <= 4.4:
        safety_term += 0.03 * rc.safety_weight

    return safety_term, lane_term, smooth_term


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

    def _ensure_sim(self, seed: int) -> np.ndarray | None:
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
                build_initial_snapshot=False,
            )
            extract_fn = getattr(self.sim._lib, "fast_game_extract_obs", None)
            if extract_fn is not None and self.sim._handle.value:
                obs_buf, obs_ptr = self.sim._ensure_obs_buf()
                if extract_fn(self.sim._handle, ctypes.byref(self.sim._raw), obs_ptr) == 0:
                    return obs_buf.copy()
            return None
        self.sim.asphalt_mu = self.asphalt_mu
        self.sim.wind = self.wind
        self.sim.traffic_scenario = self.traffic_scenario
        self.sim.traffic_intensity = self.traffic_intensity
        return self.sim.reset(seed, build_snapshot=False, extract_obs=True)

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
        native_obs = self._ensure_sim(self._seed)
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

        obs = native_obs if native_obs is not None else extract_observation_from_raw(raw, self.sim.road)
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

    def step(self, action, *, substeps_override: int | None = None):
        if self.sim is None or self.sim.closed:
            raise RuntimeError("请先调用 reset() 再执行 step()")
        control = action_to_control(action)
        n_sub = self.substeps if substeps_override is None else max(1, int(substeps_override))
        native_obs = self.sim.step_fast_control(control, substeps=n_sub, dt=FIXED_DT, extract_obs=True)

        raw = self.sim._raw
        self._steps += 1
        obs = native_obs if native_obs is not None else extract_observation_from_raw(raw, self.sim.road)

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
        heading_err_rad = float(obs[13]) * 0.5
        on_asphalt = bool(int(raw.on_asphalt))
        collisions = int(raw.collisions)
        new_collision = collisions > self._prev_collisions
        self._prev_collisions = collisions

        # 防停滞与越界计数（缩短停滞判定窗口，彻底杜绝停在原地刷安全分的漏洞）
        if self._steps > 30 and speed < 2.0:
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

        speed_term = 0.14 * delta_s * rc.speed_weight
        if on_asphalt and speed >= 4.0:
            speed_term += 0.06 * min(speed / 30.0, 1.35) * rc.speed_weight
        elif self._steps > 30 and speed < 3.5:
            speed_term -= 0.18 * max(0.8, rc.speed_weight)

        ahead_curv = max(abs(float(obs[i])) for i in (20, 21, 22)) / 50.0
        safety_term, lane_term, smooth_term = instantaneous_reward_terms(
            rc, speed=speed, lat=lat, lane_offset=lane_offset, heading_err_rad=heading_err_rad,
            ay=ay, steer_delta=steer_delta, on_asphalt=on_asphalt, min_ttc=min_ttc,
            asphalt_mu=self.asphalt_mu, ahead_curv=ahead_curv,
        )

        # 提高安全净超车权重，使「高速穿插」预设能够真正养出主动安全超车风格
        overtake_term = 1.6 * gained_overtakes * rc.overtake_weight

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
        elif self._stall_steps >= 60:
            stall_pen = 15.0 * max(1.0, rc.safety_weight)
            reward -= stall_pen
            speed_term -= stall_pen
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

        info = self._build_info(finished=finished, reason=reason)
        return obs, float(reward), terminated, truncated, info

    def _build_info(self, *, finished: bool, reason: str) -> dict:
        assert self.sim is not None
        raw = self.sim._raw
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
            "solver_diagnostics": {
                "substep_count": int(raw.solver_substep_count),
                "fail_count": int(raw.solver_fail_count),
                "half_step_retry_count": int(raw.half_step_retry_count),
                "emergency_damped_count": int(raw.emergency_damped_count),
                "last_status": int(raw.last_solver_status),
            },
        }

    def close(self) -> None:
        if self.sim is not None:
            self.sim.close()
            self.sim = None
