"""多车同场 AI 锦标赛（2~6 车电子斗蛐蛐）与 1v1 实体宿敌引擎。

核心设计：
1. 每位参赛 AI 运行在独立权威 120 Hz C++20 CoastalHighwayEnv（同一赛道与车流种子，错位发车格避免起点重叠）；
2. 每步决策前将其他参赛 AI 的真实道路弧长 (s, d, v) 注入各车 48 维观测邻车槽位，实现真实互相感知、防守与抽头超车；
3. 支持自动导播（追踪领跑或最胶着攻防组）与手动 Tab 切机位跟拍，完赛自动输出名次、差距与颁奖台战绩。
"""

from __future__ import annotations

import math
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

import numpy as np

from ai.highway_env import CoastalHighwayEnv, action_to_control
from ai.observation import FRONT_RANGE_M, LANE_CENTERS, REAR_RANGE_M
from ai.policy_runtime import MLPPolicyRuntime, modulate_driving_action
from ai.rule_policy import RuleBaselinePolicy
from ai.scenarios import SCENARIO_BY_ID, SURFACE_BY_ID, TrainingScenarioSpec
from vehicle_state import FIXED_DT, Control


def _lane_index(lateral: float) -> int:
    if lateral < -2.25:
        return 0
    if lateral > 2.25:
        return 2
    return 1


def inject_rivals_into_obs(
    obs: np.ndarray,
    *,
    ego_s: float,
    ego_speed: float,
    rivals: list[tuple[float, float, float, bool]],
    road_length: float = 0.0,
) -> np.ndarray:
    """将其他参赛 AI 车位 (s, lateral, speed, braking) 注入 48 维邻车槽位，使参赛车真实互相感知避让与超车。"""
    out = obs.copy()
    for r_s, r_lat, r_spd, r_braking in rivals:
        ds = float(r_s) - float(ego_s)
        if road_length > 1.0:
            half = 0.5 * road_length
            if ds > half:
                ds -= road_length
            elif ds < -half:
                ds += road_length
        lane = _lane_index(float(r_lat))
        rel_v = max(-5.0, min(5.0, (float(r_spd) - float(ego_speed)) / 40.0))
        lat_off = max(-5.0, min(5.0, (float(r_lat) - LANE_CENTERS[lane]) / 4.5))
        if 0.5 < ds <= FRONT_RANGE_M:
            base = 24 + lane * 8
            norm_ds = min(1.0, ds / FRONT_RANGE_M)
            if norm_ds < float(out[base]):
                out[base] = norm_ds
                out[base + 1] = rel_v
                out[base + 2] = lat_off
                out[base + 3] = 1.0 if r_braking else 0.0
        elif -REAR_RANGE_M <= ds < -0.5:
            base = 24 + lane * 8 + 4
            norm_gap = min(1.0, (-ds) / REAR_RANGE_M)
            if norm_gap < float(out[base]):
                out[base] = norm_gap
                out[base + 1] = rel_v
                out[base + 2] = lat_off
                out[base + 3] = 0.0
    return out


@dataclass
class GrandPrixEntrant:
    entrant_id: str
    driver_id: str  # 对应名册 ID，内置对手为 ""
    name: str
    policy: MLPPolicyRuntime | RuleBaselinePolicy
    style_preset: str = "balanced"
    skin_idx: int = 0
    is_rule: bool = False


@dataclass
class _RacerSlot:
    slot_id: int
    entrant: GrandPrixEntrant
    env: CoastalHighwayEnv
    obs: np.ndarray
    last_action: np.ndarray
    grid_offset_m: float
    grid_lateral_m: float
    pending_action: np.ndarray | None = None
    pending_control: Control | None = None
    distance_m: float = 0.0
    road_s: float = 0.0
    road_lat: float = 0.0
    speed_mps: float = 0.0
    braking: bool = False
    speed_sum_kmh: float = 0.0
    steps: int = 0
    collisions: int = 0
    racer_contacts: int = 0
    overtakes: int = 0
    solver_issues: int = 0
    finished: bool = False
    finish_time_s: float = 0.0
    retired: bool = False
    last_rank: int = 1


class GrandPrixSession:
    """2~6 车同场 AI 锦标赛会话（真实并行物理 + 互相感知 + 导播切机位）。"""

    def __init__(
        self,
        *,
        entrants: list[GrandPrixEntrant],
        scenario_id: str = "coastal-loop",
        surface_id: str = "dry",
        traffic: int | None = None,
        race_distance_m: float | None = None,
        max_seconds: float = 68.0,
        vehicle_config=None,
        input_config=None,
        controller_profile: dict | None = None,
        seed: int = 301,
    ) -> None:
        if len(entrants) < 2:
            raise ValueError("AI 锦标赛至少需要 2 位参赛车手")
        self.scenario: TrainingScenarioSpec = SCENARIO_BY_ID.get(scenario_id, SCENARIO_BY_ID["coastal-loop"])
        self.surface = SURFACE_BY_ID.get(surface_id, SURFACE_BY_ID["dry"])
        self.traffic = (
            int(self.scenario.default_traffic)
            if traffic is None
            else (int(traffic) if self.scenario.supports_traffic else 0)
        )
        self.race_distance_m = (
            float(race_distance_m)
            if race_distance_m is not None
            else min(1400.0, max(780.0, float(self.scenario.target_distance_m)))
        )
        self.max_seconds = float(max_seconds)
        self.max_steps = max(200, round(self.max_seconds / 0.05))
        self.seed = int(seed)
        self.vehicle_config = vehicle_config
        self.input_config = input_config
        self.controller_profile = controller_profile

        self.elapsed_s = 0.0
        self.finished = False
        self.paused = False
        self.speed_multiplier = 1.0
        self._accum_dt = 0.0
        self._sub_phase = 0
        self._visual_dt = FIXED_DT * 2.0
        self.auto_director = True
        self.focus_slot = 0
        self._director_hold_s = 0.0
        self.total_solver_issues = 0
        self.last_event_banner = f"发车！{len(entrants)} 车 AI 大奖赛 · {self.scenario.short_name}"
        self._banner_seq = 1

        workers = min(6, max(2, len(entrants)))
        self._pool = ThreadPoolExecutor(max_workers=workers)
        # 3 车道错位发车格（左/中/右车道交错），防止起跑重影及首秒 IDM 误触发急刹
        grid_lanes = (-3.6, 0.0, 3.6)

        def _create_racer(pair: tuple[int, GrandPrixEntrant]) -> _RacerSlot:
            idx, entrant = pair
            env = self._make_env()
            obs, _ = env.reset(seed=self.seed)
            if isinstance(entrant.policy, RuleBaselinePolicy):
                entrant.policy.reset()
            row = idx // 3
            grid_off = -float(row) * 14.0
            grid_lat = grid_lanes[idx % 3]
            dist = 0.0
            # 前排 3 车轻推 6 步拉开约 8~12m 纵距，形成真实 F1 阶梯发车格
            if idx < 3:
                for _ in range(6):
                    steer_grid = max(-0.16, min(0.16, (grid_lat - float(env.sim._raw.road_lateral)) * 0.08))
                    obs, _, _, _, info = env.step(np.array([steer_grid, 0.55], dtype=np.float32))
                    dist = float(info["progress_m"])
            raw = env.sim._raw
            return _RacerSlot(
                slot_id=idx,
                entrant=entrant,
                env=env,
                obs=obs,
                last_action=np.zeros(2, dtype=np.float32),
                grid_offset_m=grid_off,
                grid_lateral_m=grid_lat,
                distance_m=dist,
                road_s=float(raw.road_s),
                road_lat=float(raw.road_lateral),
                speed_mps=float(raw.speed),
                last_rank=idx + 1,
            )

        futs = [self._pool.submit(_create_racer, (idx, ent)) for idx, ent in enumerate(entrants[:6])]
        self.racers: list[_RacerSlot] = [fut.result() for fut in futs]
        self._road_length = (
            float(self.racers[0].env.sim.road.length)
            if getattr(self.racers[0].env.sim.road, "closed", False)
            else 0.0
        )

    def _make_env(self) -> CoastalHighwayEnv:
        kwargs = {
            "mode": "highway" if self.scenario.supports_traffic and self.traffic > 0 else "track",
            "track": self.scenario.track,
            "traffic_count": self.traffic,
            "road_shape": self.scenario.road_shape,
            "target_distance_m": self.race_distance_m + 300.0,
            "max_steps": self.max_steps + 40,
            "substeps": 6,
            "asphalt_mu": self.surface.asphalt_mu,
            "wind": self.surface.wind,
            "traffic_scenario": self.scenario.traffic_scenario,
            "traffic_intensity": self.scenario.traffic_intensity,
            "seed": self.seed,
        }
        if self.vehicle_config is not None:
            kwargs["vehicle_config"] = self.vehicle_config
        if self.input_config is not None:
            kwargs["input_config"] = self.input_config
        if self.controller_profile is not None:
            kwargs["controller_profile"] = self.controller_profile
        return CoastalHighwayEnv(**kwargs)

    def _decide_racer_action(self, slot: _RacerSlot, poses: list[tuple[float, float, float, bool]]) -> np.ndarray:
        if self.elapsed_s >= 2.2:
            rivals = [
                poses[i]
                for i in range(len(self.racers))
                if i != slot.slot_id
                and not self.racers[i].retired
                and self.racers[i].speed_mps > 2.5
                and abs(self.racers[i].road_lat) < 6.4
            ]
            aug_obs = inject_rivals_into_obs(
                slot.obs,
                ego_s=slot.road_s,
                ego_speed=slot.speed_mps,
                rivals=rivals,
                road_length=self._road_length,
            )
        else:
            aug_obs = slot.obs
        act, _ = slot.entrant.policy.predict(aug_obs, dt=0.05)
        if not slot.entrant.is_rule:
            act, _ = modulate_driving_action(
                aug_obs,
                act,
                style_preset=slot.entrant.style_preset,
                coach_command=0,
                asphalt_mu=self.surface.asphalt_mu,
            )
        # 起跑前 1.2 秒轻微拉向各自分列发车横向偏置，避免视觉叠车
        if self.elapsed_s < 1.2:
            lat_nudge = max(-0.18, min(0.18, (slot.grid_lateral_m - slot.road_lat) * 0.08))
            act = np.array([max(-1.0, min(1.0, float(act[0]) + lat_nudge)), float(act[1])], dtype=np.float32)
        return np.asarray(act, dtype=np.float32)

    def _finish_racer_control_step(self, slot: _RacerSlot, act: np.ndarray, substeps: int) -> None:
        next_obs, _, terminated, truncated, info = slot.env.step(act, substeps_override=substeps)
        slot.obs = next_obs
        slot.last_action = act
        slot.pending_action = None
        slot.pending_control = None
        slot.steps += 1
        slot.distance_m = float(info["progress_m"])
        slot.speed_sum_kmh += float(info["speed_kmh"])
        slot.collisions = int(info["collisions"])
        slot.overtakes = int(info["overtakes"])
        sdiag = info["solver_diagnostics"]
        slot.solver_issues = int(sdiag["emergency_damped_count"]) + int(sdiag["fail_count"])
        raw = slot.env.sim._raw
        slot.road_s = float(raw.road_s)
        slot.road_lat = float(raw.road_lateral)
        slot.speed_mps = float(raw.speed)
        slot.braking = float(raw.brake) > 0.15
        if slot.distance_m >= self.race_distance_m:
            slot.finished = True
            slot.finish_time_s = self.elapsed_s + 0.05
        elif (terminated or truncated) and (slot.collisions >= 2 or info.get("termination_reason") == "stalled"):
            slot.retired = True

    def _after_control_frame(self) -> None:
        self.elapsed_s += 0.05
        self.total_solver_issues = sum(r.solver_issues for r in self.racers)

        # 2. 更新排名与真实超车播报
        ordered = self._ordered_racers()
        for rank_idx, slot in enumerate(ordered, start=1):
            if rank_idx < slot.last_rank and self.elapsed_s > 2.5 and not slot.finished:
                slot.overtakes += 1
                if rank_idx == 1:
                    self._emit_banner(f"易主！{slot.entrant.name} 强势超越升至第 1 名！")
            slot.last_rank = rank_idx

        # 3. 自动导播：优先聚焦领跑或前两名紧咬缠斗者
        if self.auto_director:
            self._director_hold_s += 0.05
            if self._director_hold_s >= 2.2:
                self._director_hold_s = 0.0
                active_ord = [r for r in ordered if not r.retired]
                if len(active_ord) >= 2 and abs(active_ord[0].distance_m - active_ord[1].distance_m) < 28.0:
                    self.focus_slot = active_ord[1].slot_id
                elif active_ord:
                    self.focus_slot = active_ord[0].slot_id

        # 4. 完赛判定：全部完赛/退赛、超时，或头车冲线后再等 4 秒结算全员
        finished_racers = [r for r in self.racers if r.finished]
        all_done = all(r.finished or r.retired for r in self.racers)
        leader_done_grace = bool(finished_racers) and (
            self.elapsed_s - min(r.finish_time_s for r in finished_racers) >= 4.0
        )
        if all_done or leader_done_grace or self.elapsed_s >= self.max_seconds:
            self.finished = True
            champ = ordered[0]
            self._emit_banner(
                f"冲线！冠军：{champ.entrant.name}（{champ.distance_m:.0f}m · 碰撞 {champ.collisions} 次）"
            )

    def _step_visual_subframe(self) -> None:
        """60 Hz 视觉子步推进（每次 2 个 120 Hz C++ 子步），每 3 次完成 1 个 20 Hz 决策帧。"""
        if self.finished:
            return
        phase = self._sub_phase
        if phase < 2:
            poses = [(r.road_s, r.road_lat, r.speed_mps, r.braking) for r in self.racers] if phase == 0 else []

            def _step_sub(slot: _RacerSlot) -> None:
                if slot.finished or slot.retired:
                    return
                if phase == 0 or slot.pending_control is None:
                    act = self._decide_racer_action(slot, poses)
                    slot.pending_action = act
                    slot.pending_control = action_to_control(act)
                    slot.last_action = act
                slot.env.sim.step_fast_control(slot.pending_control, substeps=2, dt=FIXED_DT, extract_obs=False)

            futs = [self._pool.submit(_step_sub, slot) for slot in self.racers]
            for fut in futs:
                fut.result()
            self._sub_phase = phase + 1
            return

        def _finish_racer(slot: _RacerSlot) -> None:
            if slot.finished or slot.retired:
                return
            act = slot.pending_action if slot.pending_action is not None else slot.last_action
            self._finish_racer_control_step(slot, act, substeps=2)

        futs = [self._pool.submit(_finish_racer, slot) for slot in self.racers]
        for fut in futs:
            fut.result()
        self._sub_phase = 0
        self._after_control_frame()

    def _step_one_frame(self) -> None:
        if self.finished:
            return
        if self._sub_phase != 0:
            while self._sub_phase != 0 and not self.finished:
                self._step_visual_subframe()
            return
        poses = [(r.road_s, r.road_lat, r.speed_mps, r.braking) for r in self.racers]

        def _step_racer(slot: _RacerSlot) -> None:
            if slot.finished or slot.retired:
                return
            act = self._decide_racer_action(slot, poses)
            self._finish_racer_control_step(slot, act, substeps=6)

        futs = [self._pool.submit(_step_racer, slot) for slot in self.racers]
        for fut in futs:
            fut.result()
        self._after_control_frame()

    def _emit_banner(self, text: str) -> None:
        self.last_event_banner = str(text)
        self._banner_seq += 1

    def _ordered_racers(self) -> list[_RacerSlot]:
        return sorted(
            self.racers,
            key=lambda r: (
                int(r.finished),
                -r.finish_time_s if r.finished else 0.0,
                int(not r.retired),
                r.distance_m - 25.0 * r.collisions,
            ),
            reverse=True,
        )

    def step_realtime(self, wall_dt: float) -> int:
        if self.paused or self.finished:
            return 0
        dt = max(0.0, min(0.05, float(wall_dt))) * self.speed_multiplier
        self._accum_dt = min(self._accum_dt + dt, 0.25)
        subframes = 0
        while self._accum_dt + 1e-9 >= self._visual_dt and subframes < 9 and not self.finished:
            self._accum_dt -= self._visual_dt
            self._step_visual_subframe()
            subframes += 1
        return subframes

    def next_step_sleep_s(self) -> float:
        if self.paused or self.finished:
            return 0.008
        rem_sim = max(0.0, self._visual_dt - self._accum_dt)
        rem_wall = rem_sim / max(1.0, self.speed_multiplier)
        return min(0.004, max(0.0005, rem_wall * 0.6))

    def cycle_focus(self) -> str:
        if self.auto_director:
            self.auto_director = False
            self.focus_slot = 0
        else:
            self.focus_slot += 1
            if self.focus_slot >= len(self.racers):
                self.auto_director = True
                self.focus_slot = self._ordered_racers()[0].slot_id
        return self.focus_label()

    def focus_label(self) -> str:
        slot = self.focused_slot()
        prefix = "自动导播" if self.auto_director else "手动跟拍"
        return f"{prefix} · {slot.entrant.name}"

    def focused_slot(self) -> _RacerSlot:
        if 0 <= self.focus_slot < len(self.racers):
            return self.racers[self.focus_slot]
        return self._ordered_racers()[0]

    def focused_snapshot(self):
        return self.focused_slot().env.sim.snapshot()

    def focused_sim(self):
        return self.focused_slot().env.sim

    def focused_action(self) -> np.ndarray:
        return self.focused_slot().last_action

    def fleet_entries(self) -> list[dict]:
        """导出除当前跟拍车之外的所有参赛实体车位姿（跟拍车由 SNAP 渲染）。"""
        focus = self.focused_slot()
        wheel_r = float(focus.env.vehicle_config.wheel_radius)
        com_h = float(focus.env.vehicle_config.center_of_mass_height)
        entries: list[dict] = []
        for slot in self.racers:
            if slot.slot_id == focus.slot_id:
                continue
            raw = slot.env.sim._raw
            origin_y = float(raw.origin_y)
            wx = float(raw.ref_position[0])
            wy = float(raw.ref_position[1]) + origin_y
            wz = (sum(float(raw.wheel_pos[w][2]) for w in range(4)) * 0.25) - wheel_r
            if not math.isfinite(wz):
                wz = float(raw.ref_position[2]) - com_h
            steer_deg = 0.5 * (float(raw.wheel_steering[0]) + float(raw.wheel_steering[1]))
            entries.append({
                "slot_id": slot.slot_id,
                "wx": wx,
                "wy": wy,
                "wz": wz,
                "heading": float(raw.heading),
                "pitch": float(raw.pitch),
                "roll": float(raw.roll),
                "speed": float(raw.speed),
                "steer": steer_deg,
                "role": 4,  # 4 = 实体锦标赛竞速车（不透明涂装）
                "skin_idx": slot.entrant.skin_idx % 6,
                "label": f"P{slot.last_rank} {slot.entrant.name[:10]}",
            })
        return entries

    def standings(self) -> list[dict]:
        ordered = self._ordered_racers()
        lead_dist = ordered[0].distance_m if ordered else 0.0
        rows: list[dict] = []
        for idx, slot in enumerate(ordered, start=1):
            gap_m = max(0.0, lead_dist - slot.distance_m)
            avg_spd = slot.speed_sum_kmh / max(1, slot.steps)
            rows.append({
                "rank": idx,
                "slot_id": slot.slot_id,
                "driver_id": slot.entrant.driver_id,
                "name": slot.entrant.name,
                "skin_idx": slot.entrant.skin_idx % 6,
                "distance_m": round(slot.distance_m, 1),
                "gap_m": round(gap_m, 1),
                "speed_kmh": round(slot.speed_mps * 3.6, 1),
                "avg_speed_kmh": round(avg_spd, 1),
                "collisions": slot.collisions,
                "overtakes": slot.overtakes,
                "finished": slot.finished,
                "finish_time_s": round(slot.finish_time_s, 2),
                "retired": slot.retired,
                "focused": slot.slot_id == self.focused_slot().slot_id,
            })
        return rows

    def hud_state(self) -> dict:
        return {
            "active": True,
            "finished": self.finished,
            "elapsed_s": round(self.elapsed_s, 1),
            "target_m": round(self.race_distance_m, 1),
            "scenario_name": self.scenario.short_name,
            "focus_label": self.focus_label(),
            "auto_director": self.auto_director,
            "banner_seq": self._banner_seq,
            "banner": self.last_event_banner,
            "solver_issues": self.total_solver_issues,
            "standings": self.standings(),
        }

    def close(self) -> None:
        self._pool.shutdown(wait=False)
        for slot in self.racers:
            slot.env.close()


class RivalDueller:
    """1v1 实体宿敌控制器：玩家驾驶主车，选定自训 AI 在同条赛道同步实车竞速。"""

    def __init__(
        self,
        *,
        driver_id: str,
        name: str,
        policy: MLPPolicyRuntime | RuleBaselinePolicy,
        style_preset: str,
        scenario_id: str,
        surface_id: str,
        traffic: int,
        seed: int,
        vehicle_config=None,
        input_config=None,
        controller_profile: dict | None = None,
    ) -> None:
        self.driver_id = str(driver_id)
        self.name = str(name)
        self.policy = policy
        self.style_preset = style_preset
        self.is_rule = isinstance(policy, RuleBaselinePolicy)
        sc = SCENARIO_BY_ID.get(scenario_id, SCENARIO_BY_ID["coastal-loop"])
        surf = SURFACE_BY_ID.get(surface_id, SURFACE_BY_ID["dry"])
        kwargs = {
            "mode": "highway" if sc.supports_traffic and traffic > 0 else "track",
            "track": sc.track,
            "traffic_count": traffic if sc.supports_traffic else 0,
            "road_shape": sc.road_shape,
            "target_distance_m": 6000.0,
            "max_steps": 6000,
            "substeps": 6,
            "asphalt_mu": surf.asphalt_mu,
            "wind": surf.wind,
            "traffic_scenario": sc.traffic_scenario,
            "traffic_intensity": sc.traffic_intensity,
            "seed": int(seed),
        }
        if vehicle_config is not None:
            kwargs["vehicle_config"] = vehicle_config
        if input_config is not None:
            kwargs["input_config"] = input_config
        if controller_profile is not None:
            kwargs["controller_profile"] = controller_profile
        self.env = CoastalHighwayEnv(**kwargs)
        self.obs, _ = self.env.reset(seed=int(seed))
        if self.is_rule:
            self.policy.reset()
        self._accum_dt = 0.0
        self.distance_m = 0.0
        self.collisions = 0
        self.solver_issues = 0
        self._road_length = float(self.env.sim.road.length) if getattr(self.env.sim.road, "closed", False) else 0.0

    def step(self, dt: float, *, player_s: float, player_lat: float, player_speed: float, player_braking: bool) -> None:
        self._accum_dt += max(0.0, float(dt))
        while self._accum_dt + 1e-9 >= 0.05:
            self._accum_dt -= 0.05
            raw = self.env.sim._raw
            aug_obs = inject_rivals_into_obs(
                self.obs,
                ego_s=float(raw.road_s),
                ego_speed=float(raw.speed),
                rivals=[(player_s, player_lat, player_speed, player_braking)],
                road_length=self._road_length,
            )
            act, _ = self.policy.predict(aug_obs, dt=0.05)
            if not self.is_rule:
                act, _ = modulate_driving_action(
                    aug_obs,
                    act,
                    style_preset=self.style_preset,
                    coach_command=0,
                    asphalt_mu=self.env.asphalt_mu,
                )
            self.obs, _, terminated, truncated, info = self.env.step(act)
            self.distance_m = float(info["progress_m"])
            self.collisions = int(info["collisions"])
            sdiag = info["solver_diagnostics"]
            self.solver_issues = int(sdiag["emergency_damped_count"]) + int(sdiag["fail_count"])
            if terminated or truncated:
                break

    def fleet_entry(self) -> dict:
        raw = self.env.sim._raw
        wheel_r = float(self.env.vehicle_config.wheel_radius)
        com_h = float(self.env.vehicle_config.center_of_mass_height)
        wx = float(raw.ref_position[0])
        wy = float(raw.ref_position[1]) + float(raw.origin_y)
        wz = (sum(float(raw.wheel_pos[w][2]) for w in range(4)) * 0.25) - wheel_r
        if not math.isfinite(wz):
            wz = float(raw.ref_position[2]) - com_h
        steer_deg = 0.5 * (float(raw.wheel_steering[0]) + float(raw.wheel_steering[1]))
        return {
            "slot_id": 0,
            "wx": wx,
            "wy": wy,
            "wz": wz,
            "heading": float(raw.heading),
            "pitch": float(raw.pitch),
            "roll": float(raw.roll),
            "speed": float(raw.speed),
            "steer": steer_deg,
            "role": 4,
            "skin_idx": 1,
            "label": f"宿敌 {self.name[:10]}",
        }

    def close(self) -> None:
        self.env.close()
