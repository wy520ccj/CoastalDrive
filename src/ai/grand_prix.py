"""真·同物理世界多车 AI 锦标赛（2~6 车）与 1v1 实体宿敌引擎。

核心设计（彻底告别平行宇宙拼画面）：
1. GrandPrixSession：全部 2~6 位参赛车运行在**同一个 120 Hz C++20 FastGameSimulation 物理世界**中——
   1 号车驾驶主刚体车，2~6 号车作为同世界 AI 参赛车实装 4 轮摩擦圆动力学与真实 2D OBB 车-车/车-车流/车-护栏刚体碰撞；
2. RivalDueller（1v1 宿敌）：直接将自训 AI 宿敌放进玩家正在驾驶的**同一个 FastGameSimulation 物理世界**中，
   玩家与宿敌共享同一批社会车流、同一路面抓地力，彼此实时感知、卡位防守与真实碰撞；
3. 零隐形规则外挂代驾：每辆 AI 车完全按自身 44 维自适应观测纯神经网络推理输出控制量。
"""

from __future__ import annotations

import math
from dataclasses import dataclass, replace

from ai.highway_env import action_to_control
from ai.observation import lane_centers_for_width, road_asphalt_half_width
from ai.policy_runtime import MLPPolicyRuntime
from ai.rule_policy import RuleBaselinePolicy
from ai.scenarios import SCENARIO_BY_ID, SURFACE_BY_ID, TrainingScenarioSpec, resolve_scenario_id
from driver_assist import GAME_INPUT
from game_fast_backend import FastGameSimulation
from vehicle_config import CAR
from vehicle_state import FIXED_DT, Control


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
class _SameWorldRacer:
    slot_id: int  # 0 = 主刚体车，1..5 = sim.ai_racers[slot_id - 1]
    entrant: GrandPrixEntrant
    grid_offset_m: float
    grid_lateral_m: float
    prev_s: float = 0.0
    distance_m: float = 0.0
    x: float = 0.0
    y: float = 0.0
    z: float = 0.0
    heading: float = 0.0
    pitch: float = 0.0
    roll: float = 0.0
    steering: float = 0.0
    speed_mps: float = 0.0
    road_s: float = 0.0
    road_lat: float = 0.0
    braking: bool = False
    speed_sum_kmh: float = 0.0
    steps: int = 0
    collisions: int = 0
    finished: bool = False
    finish_time_s: float = 0.0
    retired: bool = False
    last_rank: int = 1


class GrandPrixSession:
    """2~6 车真·同物理世界 AI 锦标赛会话（共享道路/车流/真实刚体碰撞 + 导播切机位）。"""

    def __init__(
        self,
        *,
        entrants: list[GrandPrixEntrant],
        scenario_id: str = "metro-interchange",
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
        self.scenario: TrainingScenarioSpec = SCENARIO_BY_ID[resolve_scenario_id(scenario_id)]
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
        self.vehicle_config = vehicle_config or CAR
        self.input_config = input_config or GAME_INPUT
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
        self._step_count = 0

        # 单一权威 C++20 物理世界：全部参赛车与社会车流共处同一世界！
        self.sim = FastGameSimulation(
            seed=self.seed,
            track=self.scenario.track,
            wind=self.surface.wind,
            road_shape=self.scenario.road_shape,
            traffic_count=self.traffic,
            config=self.vehicle_config,
            input_config=self.input_config,
            controller_profile=self.controller_profile,
            asphalt_mu=self.surface.asphalt_mu,
            traffic_scenario=self.scenario.traffic_scenario,
            traffic_intensity=self.scenario.traffic_intensity,
            road_seed=self.scenario.road_seed,
            build_initial_snapshot=False,
        )
        self.ref_road = self.sim.road
        half_w = road_asphalt_half_width(self.ref_road, float(self.sim._raw.road_s))
        lanes = lane_centers_for_width(half_w)
        base_s = float(self.sim._raw.road_s)
        is_closed = bool(getattr(self.ref_road, "closed", False))
        road_len = float(getattr(self.ref_road, "length", 0.0))

        # 错位发车格：0 号车位于起点中心 (s=base_s, lat=0)，1..5 号车依次错列停在其前方（间隔 10m 防发车瞬间重叠）
        if len(lanes) == 2:
            lat_pattern = (0.0, -2.15, 2.15, -2.15, 2.15, -2.15)
        else:
            lat_pattern = (0.0, -3.4, 3.4, -3.4, 3.4, 0.0)

        picked = entrants[:6]
        self.racers: list[_SameWorldRacer] = []
        ai_spawns: list[dict] = []
        for idx, ent in enumerate(picked):
            if isinstance(ent.policy, RuleBaselinePolicy):
                ent.policy.reset()
            row = idx // 2
            offset_m = float(row * 10.5 + (idx % 2) * 4.5) if idx > 0 else 0.0
            lat_m = lat_pattern[idx % len(lat_pattern)]
            spawn_s = base_s + offset_m
            if is_closed and road_len > 1.0:
                spawn_s = spawn_s % road_len
            if idx > 0:
                ai_spawns.append({"s": spawn_s, "lateral": lat_m, "speed": 0.0, "active": 1})
            self.racers.append(
                _SameWorldRacer(
                    slot_id=idx,
                    entrant=ent,
                    grid_offset_m=offset_m,
                    grid_lateral_m=lat_m,
                    prev_s=spawn_s,
                    distance_m=0.0,
                    road_s=spawn_s,
                    road_lat=lat_m,
                )
            )
        if ai_spawns:
            self.sim.set_ai_racers(ai_spawns)
        self._pending_primary_ctrl = Control()
        self._sync_states_from_sim(advance_progress=False)

    def _sync_states_from_sim(self, *, advance_progress: bool) -> None:
        raw = self.sim._raw
        origin_y = float(raw.origin_y)
        is_closed = bool(getattr(self.ref_road, "closed", False))

        # Slot 0: 主刚体车
        r0 = self.racers[0]
        cur_s0 = float(raw.road_s)
        if advance_progress:
            ds0 = float(self.ref_road.delta(cur_s0, r0.prev_s)) if is_closed else (cur_s0 - r0.prev_s)
            r0.distance_m = max(0.0, r0.distance_m + ds0)
        r0.prev_s = cur_s0
        r0.x = float(raw.ref_position[0])
        r0.y = float(raw.ref_position[1]) + origin_y
        r0.z = float(raw.ref_position[2]) - float(self.vehicle_config.center_of_mass_height)
        r0.heading = float(raw.heading)
        r0.pitch = float(raw.pitch)
        r0.roll = float(raw.roll)
        r0.steering = float(raw.steering)
        r0.speed_mps = float(raw.speed)
        r0.road_s = cur_s0
        r0.road_lat = float(raw.road_lateral)
        r0.braking = float(raw.brake) > 0.12
        r0.collisions = int(raw.collisions)

        # Slots 1..N-1: 同世界 AI 参赛车
        ai_states = self.sim.get_ai_racers()
        for idx in range(1, len(self.racers)):
            if idx - 1 >= len(ai_states):
                break
            st = ai_states[idx - 1]
            r = self.racers[idx]
            cur_s = float(st.s)
            if advance_progress:
                ds = float(self.ref_road.delta(cur_s, r.prev_s)) if is_closed else (cur_s - r.prev_s)
                r.distance_m = max(0.0, r.distance_m + ds)
            r.prev_s = cur_s
            r.x = float(st.x)
            r.y = float(st.y) + origin_y
            r.z = float(st.z)
            r.heading = float(st.heading)
            r.pitch = float(st.pitch)
            r.roll = float(st.roll)
            r.steering = float(st.steering)
            r.speed_mps = float(st.speed)
            r.road_s = cur_s
            r.road_lat = float(st.lateral)
            r.braking = bool(int(st.braking))
            r.collisions = int(st.collisions)

        diag = self.sim.solver_diagnostics
        self.total_solver_issues = int(diag.fail_count + diag.emergency_damped_count)

    def toggle_pause(self) -> bool:
        self.paused = not self.paused
        return self.paused

    def set_speed_multiplier(self, mult: float) -> float:
        self.speed_multiplier = max(1.0, min(4.0, float(mult)))
        return self.speed_multiplier

    def set_auto_director(self, enabled: bool = True) -> None:
        self.auto_director = bool(enabled)

    def _choose_controls_20hz(self) -> tuple[Control, list[Control]]:
        # 0 号车（主刚体车）
        r0 = self.racers[0]
        if r0.finished or r0.retired:
            ctrl0 = Control(steering=0.0, throttle=0.0, brake=0.6, direction=1)
        else:
            obs0 = self.sim.extract_racer_obs(-1)
            act0, _ = r0.entrant.policy.predict(obs0, dt=0.05)
            ctrl0 = action_to_control(act0)

        ai_ctrls: list[Control] = []
        for idx in range(1, len(self.racers)):
            r = self.racers[idx]
            if r.finished or r.retired:
                ai_ctrls.append(Control(steering=0.0, throttle=0.0, brake=0.6, direction=1))
                continue
            obs = self.sim.extract_racer_obs(idx - 1)
            act, _ = r.entrant.policy.predict(obs, dt=0.05)
            ai_ctrls.append(action_to_control(act))
        return ctrl0, ai_ctrls

    def _step_visual_subframe(self) -> None:
        if self._sub_phase == 0:
            ctrl0, ai_ctrls = self._choose_controls_20hz()
            self._pending_primary_ctrl = ctrl0
            if ai_ctrls:
                self.sim.set_ai_racer_controls(ai_ctrls)

        self.sim.step_fast_control(self._pending_primary_ctrl, substeps=2, dt=FIXED_DT, extract_obs=False)
        self._sync_states_from_sim(advance_progress=True)
        self._sub_phase += 1
        if self._sub_phase < 3:
            return
        self._sub_phase = 0
        self._step_count += 1
        self.elapsed_s += 0.05

        for r in self.racers:
            if not r.finished and not r.retired:
                r.steps += 1
                r.speed_sum_kmh += max(0.0, r.speed_mps * 3.6)
                if r.distance_m >= self.race_distance_m:
                    r.finished = True
                    r.finish_time_s = self.elapsed_s
                elif r.collisions >= 5:
                    r.retired = True

        self._update_ranks_and_director()
        active_cnt = sum(1 for r in self.racers if not r.finished and not r.retired)
        if active_cnt == 0 or self._step_count >= self.max_steps:
            self.finished = True

    def _update_ranks_and_director(self) -> None:
        ordered = sorted(
            self.racers,
            key=lambda r: (
                0 if r.finished else (1 if not r.retired else 2),
                r.finish_time_s if r.finished else -r.distance_m,
            ),
        )
        for rank_idx, r in enumerate(ordered, start=1):
            r.last_rank = rank_idx
        if self.auto_director:
            self._director_hold_s += 0.05
            if self._director_hold_s >= 2.2:
                self._director_hold_s = 0.0
                active_ord = [r for r in ordered if not r.retired]
                if len(active_ord) >= 2:
                    best_pair = min(
                        range(len(active_ord) - 1),
                        key=lambda i: abs(active_ord[i].distance_m - active_ord[i + 1].distance_m),
                    )
                    gap = abs(active_ord[best_pair].distance_m - active_ord[best_pair + 1].distance_m)
                    self.focus_slot = active_ord[best_pair].slot_id if gap < 22.0 else active_ord[0].slot_id
                elif active_ord:
                    self.focus_slot = active_ord[0].slot_id

    def cycle_focus(self, delta: int = 1) -> str:
        if self.auto_director:
            self.auto_director = False
            self.focus_slot = (self.focus_slot + int(delta)) % len(self.racers)
            return f"跟拍 {self.racers[self.focus_slot].entrant.name}"
        next_idx = self.focus_slot + int(delta)
        if next_idx >= len(self.racers):
            self.auto_director = True
            return "自动导播"
        self.focus_slot = next_idx % len(self.racers)
        return f"跟拍 {self.racers[self.focus_slot].entrant.name}"

    def focused_slot(self) -> _SameWorldRacer:
        return self.racers[max(0, min(len(self.racers) - 1, self.focus_slot))]

    def focused_snapshot(self):
        snap = self.sim.snapshot()
        r = self.focused_slot()
        if r.slot_id == 0:
            return snap
        hr = math.radians(r.heading)
        vx = -math.sin(hr) * r.speed_mps
        vy = math.cos(hr) * r.speed_mps
        origin_y = float(snap.origin_y)
        com_h = float(self.vehicle_config.center_of_mass_height)
        est_rpm = max(1200.0, min(7200.0, 1400.0 + abs(r.speed_mps) * 145.0))
        est_gear = max(1, min(6, 1 + int(abs(r.speed_mps) * 3.6 // 34.0)))
        focused_player = replace(
            snap.player,
            position=(r.x, r.y - origin_y, r.z + com_h),
            velocity=(vx, vy, 0.0),
            heading=r.heading,
            pitch=r.pitch,
            roll=r.roll,
            speed=r.speed_mps,
            steering=r.steering,
            throttle=0.0 if r.braking else 0.7,
            brake=0.6 if r.braking else 0.0,
            gear=est_gear,
            rpm=est_rpm,
            wheels=(),
        )
        return replace(snap, player=focused_player)

    def step_realtime(self, wall_dt: float) -> int:
        if self.paused or self.finished:
            return 0
        self._accum_dt = min(0.32, self._accum_dt + max(0.0, min(0.05, float(wall_dt))) * self.speed_multiplier)
        max_sub = max(3, round(self.speed_multiplier * 4))
        ran = 0
        while self._accum_dt + 1e-6 >= self._visual_dt and ran < max_sub and not self.finished:
            self._accum_dt -= self._visual_dt
            self._step_visual_subframe()
            ran += 1
        return ran

    def next_step_sleep_s(self) -> float:
        if self.paused or self.finished:
            return 0.008
        rem_sim = max(0.0, self._visual_dt - self._accum_dt)
        rem_wall = rem_sim / max(1.0, self.speed_multiplier)
        return min(0.004, max(0.0005, rem_wall * 0.6))

    def tick_real(self, real_dt: float) -> bool:
        return self.step_realtime(real_dt) > 0

    def fleet_entries(self) -> list[dict]:
        """导出用于 UE5 AIFLEET 渲染的非聚焦参赛车（聚焦车由主 SNAP 渲染）。"""
        entries: list[dict] = []
        for r in self.racers:
            if r.slot_id == self.focus_slot:
                continue
            entries.append(
                {
                    "slot_id": r.slot_id,
                    "wx": r.x,
                    "wy": r.y,
                    "wz": r.z,
                    "heading": r.heading,
                    "pitch": r.pitch,
                    "roll": r.roll,
                    "speed": r.speed_mps,
                    "steer": r.steering * 26.0,
                    "role": 2 if r.retired else 0,
                    "skin_idx": r.entrant.skin_idx,
                    "label": f"P{r.last_rank} {r.entrant.name}",
                }
            )
        return entries

    def standings(self) -> list[dict]:
        ordered = sorted(self.racers, key=lambda r: r.last_rank)
        leader_dist = ordered[0].distance_m if ordered else 0.0
        rows: list[dict] = []
        for r in ordered:
            avg_spd = r.speed_sum_kmh / max(1, r.steps)
            rows.append(
                {
                    "rank": r.last_rank,
                    "slot_id": r.slot_id,
                    "driver_id": r.entrant.driver_id,
                    "name": r.entrant.name,
                    "skin_idx": r.entrant.skin_idx,
                    "distance_m": round(r.distance_m, 1),
                    "gap_m": round(max(0.0, leader_dist - r.distance_m), 1),
                    "speed_kmh": round(r.speed_mps * 3.6, 1),
                    "avg_speed_kmh": round(avg_spd, 1),
                    "collisions": r.collisions,
                    "overtakes": 0,
                    "finished": r.finished,
                    "retired": r.retired,
                    "focused": r.slot_id == self.focus_slot,
                    "finish_time_s": round(r.finish_time_s, 2),
                }
            )
        return rows

    def hud_state(self) -> dict:
        focus = self.focused_slot()
        rows = self.standings()
        banner = f"冠军：{rows[0]['name']}！" if (self.finished and rows) else ""
        return {
            "active": True,
            "scenario_name": self.scenario.short_name,
            "elapsed_s": round(self.elapsed_s, 1),
            "target_m": round(self.race_distance_m, 0),
            "finished": self.finished,
            "paused": self.paused,
            "speed_mult": round(self.speed_multiplier, 1),
            "auto_director": self.auto_director,
            "focus_label": f"P{focus.last_rank} {focus.entrant.name}",
            "banner": banner,
            "solver_issues": self.total_solver_issues,
            "standings": rows,
        }

    def close(self) -> None:
        self.sim.close()


class RivalDueller:
    """1v1 真·同世界实体宿敌：直接植入玩家正在驾驶的 FastGameSimulation，同享车流与真实刚体碰撞！"""

    def __init__(
        self,
        *,
        sim: FastGameSimulation,
        driver_id: str,
        name: str,
        policy: MLPPolicyRuntime | RuleBaselinePolicy,
        scenario_id: str = "metro-interchange",
        surface_id: str = "dry",
    ) -> None:
        self.sim = sim
        self.driver_id = str(driver_id)
        self.name = str(name)
        self.policy = policy
        if isinstance(self.policy, RuleBaselinePolicy):
            self.policy.reset()
        self.scenario = SCENARIO_BY_ID[resolve_scenario_id(scenario_id)]
        self.surface = SURFACE_BY_ID.get(surface_id, SURFACE_BY_ID["dry"])
        self.race_distance_m = min(1400.0, max(780.0, float(self.scenario.target_distance_m)))

        base_s = float(self.sim._raw.road_s)
        half_w = road_asphalt_half_width(self.sim.road, base_s)
        rival_lat = 2.15 if half_w < 5.5 else 3.2
        is_closed = bool(getattr(self.sim.road, "closed", False))
        road_len = float(getattr(self.sim.road, "length", 0.0))
        spawn_s = (base_s + 5.5) % road_len if (is_closed and road_len > 1.0) else (base_s + 5.5)

        self.sim.set_ai_racers([{"s": spawn_s, "lateral": rival_lat, "speed": 0.0, "active": 1}])
        self._accum_dt = 0.05
        self._prev_s = spawn_s
        self.distance_m = 0.0
        self.player_distance_m = 0.0
        self._prev_player_s = base_s
        self.elapsed_s = 0.0
        self.collisions = 0
        self.finished = False
        self.winner = ""  # "player" / "rival" / ""
        self._last_state = None
        self._refresh_state(advance=False)

    def _refresh_state(self, *, advance: bool) -> None:
        states = self.sim.get_ai_racers()
        if not states:
            return
        st = states[0]
        self._last_state = st
        is_closed = bool(getattr(self.sim.road, "closed", False))
        cur_s = float(st.s)
        cur_ps = float(self.sim._raw.road_s)
        if advance:
            ds = float(self.sim.road.delta(cur_s, self._prev_s)) if is_closed else (cur_s - self._prev_s)
            dps = float(self.sim.road.delta(cur_ps, self._prev_player_s)) if is_closed else (cur_ps - self._prev_player_s)
            self.distance_m = max(0.0, self.distance_m + ds)
            self.player_distance_m = max(0.0, self.player_distance_m + dps)
        self._prev_s = cur_s
        self._prev_player_s = cur_ps
        self.collisions = int(st.collisions)
        if not self.finished:
            if self.player_distance_m >= self.race_distance_m:
                self.finished = True
                self.winner = "player"
            elif self.distance_m >= self.race_distance_m:
                self.finished = True
                self.winner = "rival"

    def step_with_player(self, dt: float) -> None:
        """在主物理世界步进前后调用：每 20 Hz 为同世界宿敌推理并下发控制量。"""
        self.elapsed_s += max(0.0, float(dt))
        self._accum_dt += max(0.0, float(dt))
        self._refresh_state(advance=True)
        if self._accum_dt + 1e-9 >= 0.05:
            self._accum_dt = 0.0
            if self.finished:
                ctrl = Control(steering=0.0, throttle=0.0, brake=0.6, direction=1)
            else:
                obs = self.sim.extract_racer_obs(0)
                act, _ = self.policy.predict(obs, dt=0.05)
                ctrl = action_to_control(act)
            self.sim.set_ai_racer_controls([ctrl])

    def fleet_entry(self) -> dict | None:
        st = self._last_state
        if st is None or not int(st.active):
            return None
        origin_y = float(self.sim._raw.origin_y)
        return {
            "slot_id": 0,
            "wx": float(st.x),
            "wy": float(st.y) + origin_y,
            "wz": float(st.z),
            "heading": float(st.heading),
            "pitch": float(st.pitch),
            "roll": float(st.roll),
            "speed": float(st.speed),
            "steer": float(st.steering) * 26.0,
            "role": 1,
            "skin_idx": 2,
            "label": f"宿敌 · {self.name}",
        }

    def hud_state(self, player_speed_kmh: float) -> dict:
        st = self._last_state
        rival_kmh = float(st.speed) * 3.6 if st is not None else 0.0
        p_ahead = self.player_distance_m >= self.distance_m
        p_rank = 1 if p_ahead else 2
        r_rank = 2 if p_ahead else 1
        leader_d = max(self.player_distance_m, self.distance_m)
        rows = [
            {
                "rank": p_rank,
                "slot_id": 99,
                "driver_id": "",
                "name": "你（玩家）",
                "skin_idx": 0,
                "distance_m": round(self.player_distance_m, 1),
                "gap_m": round(max(0.0, leader_d - self.player_distance_m), 1),
                "speed_kmh": round(player_speed_kmh, 1),
                "collisions": int(self.sim._raw.collisions),
                "overtakes": 0,
                "finished": self.winner == "player",
                "focused": True,
            },
            {
                "rank": r_rank,
                "slot_id": 0,
                "driver_id": self.driver_id,
                "name": self.name,
                "skin_idx": 2,
                "distance_m": round(self.distance_m, 1),
                "gap_m": round(max(0.0, leader_d - self.distance_m), 1),
                "speed_kmh": round(rival_kmh, 1),
                "collisions": self.collisions,
                "overtakes": 0,
                "finished": self.winner == "rival",
                "focused": False,
            },
        ]
        rows.sort(key=lambda x: x["rank"])
        banner = (
            "1v1 对决胜利！"
            if self.winner == "player"
            else (f"宿敌 {self.name} 率先冲线！" if self.winner == "rival" else "")
        )
        return {
            "active": True,
            "scenario_name": f"1v1 · {self.scenario.short_name}",
            "elapsed_s": round(self.elapsed_s, 1),
            "target_m": round(self.race_distance_m, 0),
            "finished": self.finished,
            "paused": False,
            "speed_mult": 1.0,
            "auto_director": False,
            "focus_label": f"宿敌 {self.name}",
            "banner": banner,
            "solver_issues": 0,
            "standings": rows,
        }

    def close(self) -> None:
        if not self.sim.closed:
            self.sim.set_ai_racers([])
