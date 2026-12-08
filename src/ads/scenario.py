"""声明式智驾场景规范（JSON 加载与校验）与统一 C++20 权威仿真世界封装 ADSWorld。"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from pathlib import Path

from ads.types import (
    EgoState,
    GoalSpec,
    ObstacleObject,
    SurfaceZoneSpec,
    TrafficLightState,
    WorldTruth,
)
from ads.world_map import RoadSemantics, wrap_angle_deg
from driver_assist import GAME_INPUT
from game_fast_backend import FastGameSimulation
from vehicle_designs import vehicle_design
from vehicle_state import FIXED_DT, Control

DEFAULT_SCENARIO_DIR = Path(__file__).resolve().parents[2] / "scenarios" / "ads"
OBSTACLE_KIND_TO_INT = {"cone": 0, "barrier": 1, "parked_car": 2, "workzone_block": 3}
CROSSING_KIND_TO_INT = {"pedestrian": 0, "cyclist": 1, "cross_vehicle": 2}
INT_TO_CROSSING_KIND = {0: "pedestrian", 1: "cyclist", 2: "cross_vehicle"}
TRIGGER_KIND_TO_INT = {"ego_s_reach": 0, "ttc_below": 1, "time_reach": 2}
ACTION_KIND_TO_INT = {"hard_brake": 0, "cut_in_ego_lane": 1, "stall_hazard": 2, "merge_center": 3}


@dataclass(frozen=True)
class StaticObstacleDef:
    s: float
    d: float
    heading_offset_deg: float = 0.0
    half_width: float = 0.45
    half_length: float = 0.45
    height: float = 1.0
    kind: str = "cone"
    collidable: bool = True


@dataclass(frozen=True)
class ActorTriggerDef:
    actor_slot: int = -1
    trigger_kind: str = "ego_s_reach"
    trigger_value: float = 120.0
    action_kind: str = "hard_brake"
    action_param: float = 0.8
    duration_s: float = 2.5


@dataclass(frozen=True)
class CrossingActorDef:
    s_station: float
    d_start: float
    d_end: float
    trigger_ego_s: float
    cross_speed_mps: float = 2.5
    half_width: float = 0.40
    half_length: float = 0.40
    height: float = 1.70
    kind: str = "pedestrian"
    collidable: bool = True


@dataclass(frozen=True)
class TrafficLightDef:
    s_stop_line: float
    cycle_s: float = 18.0
    red_duration_s: float = 8.0
    yellow_duration_s: float = 2.0
    initial_offset_s: float = 0.0

    def state_at(self, time_s: float) -> TrafficLightState:
        cycle = max(4.0, float(self.cycle_s))
        t = (float(time_s) + float(self.initial_offset_s)) % cycle
        if t < self.red_duration_s:
            return TrafficLightState(self.s_stop_line, "red", round(self.red_duration_s - t, 2))
        if t < self.red_duration_s + self.yellow_duration_s:
            rem = self.red_duration_s + self.yellow_duration_s - t
            return TrafficLightState(self.s_stop_line, "yellow", round(rem, 2))
        return TrafficLightState(self.s_stop_line, "green", round(cycle - t, 2))


@dataclass(frozen=True)
class ScenarioSpec:
    id: str
    name: str
    domain: str  # "highway" | "workzone" | "split_mu" | "urban_signal" | "mountain" | "apa_parking" | "procedural"
    description: str
    map_id: str = "expressway-amber"
    track: str = "endless"
    road_shape: str = "hills"
    vehicle_id: str = "gr86-2022-premium-6mt"
    controller_profile: dict | None = None
    seed: int = 200
    max_duration_s: float = 35.0
    asphalt_mu: float = 1.0
    wind: tuple[float, float, float] = (0.0, 0.0, 0.0)
    traffic_count: int = 6
    traffic_scenario: int = 0
    traffic_intensity: float = 0.0
    speed_limit_mps: float = 33.33
    lane_centers: tuple[float, ...] = (-4.5, 0.0, 4.5)
    asphalt_half_width: float = 6.75
    obstacles: tuple[StaticObstacleDef, ...] = ()
    surface_zones: tuple[SurfaceZoneSpec, ...] = ()
    triggers: tuple[ActorTriggerDef, ...] = ()
    crossing_actors: tuple[CrossingActorDef, ...] = ()
    traffic_light: TrafficLightDef | None = None
    solid_line_s_ranges: tuple[tuple[float, float], ...] = ()
    goal: GoalSpec = field(default_factory=GoalSpec)
    procedural_randomize: bool = False

    @classmethod
    def from_dict(cls, data: dict) -> ScenarioSpec:
        obstacles = tuple(
            StaticObstacleDef(
                s=float(o["s"]),
                d=float(o["d"]),
                heading_offset_deg=float(o.get("heading_offset_deg", 0.0)),
                half_width=float(o.get("half_width", 0.45)),
                half_length=float(o.get("half_length", 0.45)),
                height=float(o.get("height", 1.0)),
                kind=str(o.get("kind", "cone")),
                collidable=bool(o.get("collidable", True)),
            )
            for o in data.get("obstacles", ())
        )
        zones = tuple(
            SurfaceZoneSpec(
                s_start=float(z["s_start"]),
                s_end=float(z["s_end"]),
                lat_min=float(z["lat_min"]),
                lat_max=float(z["lat_max"]),
                mu=float(z.get("mu", data.get("asphalt_mu", 1.0))),
                kind=str(z.get("kind", "grip_patch")),
                value=float(z.get("value", 0.0)),
            )
            for z in data.get("surface_zones", ())
        )
        triggers = tuple(
            ActorTriggerDef(
                actor_slot=int(tr.get("actor_slot", -1)),
                trigger_kind=str(tr.get("trigger_kind", "ego_s_reach")),
                trigger_value=float(tr.get("trigger_value", 100.0)),
                action_kind=str(tr.get("action_kind", "hard_brake")),
                action_param=float(tr.get("action_param", 0.8)),
                duration_s=float(tr.get("duration_s", 2.5)),
            )
            for tr in data.get("triggers", ())
        )
        crossing_actors = tuple(
            CrossingActorDef(
                s_station=float(ca["s_station"]),
                d_start=float(ca["d_start"]),
                d_end=float(ca["d_end"]),
                trigger_ego_s=float(ca.get("trigger_ego_s", 0.0)),
                cross_speed_mps=float(ca.get("cross_speed_mps", 2.5)),
                half_width=float(ca.get("half_width", 0.40)),
                half_length=float(ca.get("half_length", 0.40)),
                height=float(ca.get("height", 1.70)),
                kind=str(ca.get("kind", "pedestrian")),
                collidable=bool(ca.get("collidable", True)),
            )
            for ca in data.get("crossing_actors", ())
        )
        tl_raw = data.get("traffic_light")
        tl = (
            TrafficLightDef(
                s_stop_line=float(tl_raw["s_stop_line"]),
                cycle_s=float(tl_raw.get("cycle_s", 18.0)),
                red_duration_s=float(tl_raw.get("red_duration_s", 8.0)),
                yellow_duration_s=float(tl_raw.get("yellow_duration_s", 2.0)),
                initial_offset_s=float(tl_raw.get("initial_offset_s", 0.0)),
            )
            if tl_raw
            else None
        )
        g_raw = data.get("goal") or {}
        goal = GoalSpec(
            kind=str(g_raw.get("kind", "distance")),
            target_s=float(g_raw.get("target_s", 600.0)),
            target_d=float(g_raw.get("target_d", 0.0)),
            target_heading_deg=float(g_raw.get("target_heading_deg", 0.0)),
            pos_tol_m=float(g_raw.get("pos_tol_m", 2.0)),
            lat_tol_m=float(g_raw.get("lat_tol_m", 0.45)),
            heading_tol_deg=float(g_raw.get("heading_tol_deg", 7.0)),
            max_speed_mps=float(g_raw.get("max_speed_mps", 0.35)),
        )
        wind_raw = data.get("wind", (0.0, 0.0, 0.0))
        wind = (float(wind_raw[0]), float(wind_raw[1]), float(wind_raw[2]))
        solid_ranges = tuple((float(r[0]), float(r[1])) for r in data.get("solid_line_s_ranges", ()))
        return cls(
            id=str(data["id"]),
            name=str(data.get("name", data["id"])),
            domain=str(data.get("domain", "highway")),
            description=str(data.get("description", "")),
            map_id=str(data.get("map_id", "expressway-amber")),
            track=str(data.get("track", "endless")),
            road_shape=str(data.get("road_shape", "hills")),
            vehicle_id=str(data.get("vehicle_id", "gr86-2022-premium-6mt")),
            controller_profile=data.get("controller_profile"),
            seed=int(data.get("seed", 200)),
            max_duration_s=float(data.get("max_duration_s", 35.0)),
            asphalt_mu=float(data.get("asphalt_mu", 1.0)),
            wind=wind,
            traffic_count=int(data.get("traffic_count", 6)),
            traffic_scenario=int(data.get("traffic_scenario", 0)),
            traffic_intensity=float(data.get("traffic_intensity", 0.0)),
            speed_limit_mps=float(data.get("speed_limit_mps", 33.33)),
            lane_centers=tuple(float(c) for c in data.get("lane_centers", (-4.5, 0.0, 4.5))),
            asphalt_half_width=float(data.get("asphalt_half_width", 6.75)),
            obstacles=obstacles,
            surface_zones=zones,
            triggers=triggers,
            crossing_actors=crossing_actors,
            traffic_light=tl,
            solid_line_s_ranges=solid_ranges,
            goal=goal,
            procedural_randomize=bool(data.get("procedural_randomize", False)),
        )

    @classmethod
    def from_json(cls, path: str | Path) -> ScenarioSpec:
        return cls.from_dict(json.loads(Path(path).read_text(encoding="utf-8")))


def load_scenario_catalog(directory: Path = DEFAULT_SCENARIO_DIR) -> dict[str, ScenarioSpec]:
    catalog: dict[str, ScenarioSpec] = {}
    if not directory.is_dir():
        return catalog
    for path in sorted(directory.glob("*.json")):
        spec = ScenarioSpec.from_json(path)
        catalog[spec.id] = spec
    return catalog


def read_game_ego_and_traffic(sim, sem: RoadSemantics) -> tuple[EgoState, tuple[ObstacleObject, ...]]:
    """从原生道路投影读取自车和交通，避免高架重叠处二次二维投影。"""
    raw = sim._raw
    ego_s = float(raw.road_s)
    ego_d = float(raw.road_lateral)
    road_hdg = sem.heading_at(ego_s)
    hdg_err_rad = math.radians(wrap_angle_deg(float(raw.heading) - road_hdg))
    diag = sim.solver_diagnostics
    local_mu = sem.local_mu_at(ego_s, ego_d, sim.asphalt_mu)
    ego = EgoState(
        time_s=float(raw.time),
        x=float(raw.ref_position[0]),
        y=float(raw.ref_position[1]) + float(raw.origin_y),
        z=float(raw.ref_position[2]),
        heading_deg=float(raw.heading),
        pitch_deg=float(raw.pitch),
        roll_deg=float(raw.roll),
        s=ego_s,
        d=ego_d,
        heading_err_rad=hdg_err_rad,
        speed_mps=float(raw.speed),
        accel_mps2=float(raw.acceleration),
        lat_accel_mps2=float(raw.lateral_acceleration),
        yaw_rate_radps=float(raw.yaw_rate),
        sideslip_rad=math.radians(float(raw.sideslip)),
        steering_deg=float(raw.steering),
        throttle=float(raw.throttle),
        brake=float(raw.brake),
        gear=int(raw.gear),
        on_asphalt=bool(int(raw.on_asphalt)),
        abs_active=bool(int(raw.abs_active)),
        tcs_active=bool(int(raw.tcs_active)),
        esc_active=bool(int(raw.esc_active)),
        collisions=int(raw.collisions),
        asphalt_mu=local_mu,
        road_grade_tan=math.tan(math.radians(float(raw.road_grade))),
        solver_fail_count=int(diag.fail_count),
        solver_emergency_count=int(diag.emergency_damped_count),
    )

    obstacles: list[ObstacleObject] = []
    t_count = min(int(raw.traffic_count), len(raw.traffic))
    for i in range(t_count):
        car = raw.traffic[i]
        if not int(car.active):
            continue
        hdg_rad = math.radians(float(car.heading))
        spd = float(car.speed)
        vx = -math.sin(hdg_rad) * spd
        vy = math.cos(hdg_rad) * spd
        obstacles.append(
            ObstacleObject(
                obj_id=i + 1,
                kind="vehicle",
                x=float(car.x),
                y=float(car.y) + float(raw.origin_y),
                s=float(car.s),
                d=float(car.lateral),
                vx=vx,
                vy=vy,
                speed_mps=spd,
                heading_deg=float(car.heading),
                half_width=0.95,
                half_length=2.15,
                height=1.45,
                braking=bool(int(car.braking)),
                signal=int(car.signal),
                hazards=bool(int(car.hazards)),
                is_static=False,
            )
        )

    return ego, tuple(obstacles)


class ADSWorld:
    """将 ScenarioSpec 实例化为 120 Hz C++20 权威仿真世界，并以 20 Hz 导出结构化 WorldTruth。"""

    def __init__(
        self,
        spec: ScenarioSpec,
        *,
        seed: int | None = None,
        vehicle_config=None,
        input_config=GAME_INPUT,
        controller_profile: dict | None = None,
        substeps: int = 6,
    ) -> None:
        self.spec = spec
        self.seed = spec.seed if seed is None else int(seed)
        self.vehicle_config = vehicle_config if vehicle_config is not None else vehicle_design(spec.vehicle_id).config
        self.input_config = input_config
        self.controller_profile = controller_profile if controller_profile is not None else spec.controller_profile
        self.substeps = max(1, int(substeps))
        self.sim: FastGameSimulation | None = None
        self.semantics: RoadSemantics | None = None
        self.static_objects: tuple[ObstacleObject, ...] = ()
        self._start_s = 0.0
        self._prev_s = 0.0
        self.progress_m = 0.0
        self.sim_time_s = 0.0
        self.reset(self.seed)

    def _build_procedural_overrides(self, seed: int) -> tuple[float, tuple[float, float, float], tuple[StaticObstacleDef, ...], tuple[SurfaceZoneSpec, ...]]:
        if not self.spec.procedural_randomize:
            return self.spec.asphalt_mu, self.spec.wind, self.spec.obstacles, self.spec.surface_zones
        import numpy as np

        rng = np.random.default_rng(seed * 7919 + 13)
        mu = float(rng.choice([1.0, 0.85, 0.68, 0.52]))
        wind_x = float(rng.uniform(-8.0, 8.0))
        obs_list = list(self.spec.obstacles)
        zones_list = list(self.spec.surface_zones)
        # 随机注入一处局部湿滑带与一处封道锥桶段
        patch_s = float(rng.uniform(110.0, 320.0))
        zones_list.append(SurfaceZoneSpec(patch_s, patch_s + 80.0, -7.0, 7.0, mu=max(0.35, mu * 0.65), kind="grip_patch"))
        if rng.random() < 0.65:
            wz_s = float(rng.uniform(180.0, 420.0))
            side_lane = float(rng.choice([-4.5, 4.5]))
            lat_lo = -6.8 if side_lane < 0 else 2.25
            lat_hi = -2.25 if side_lane < 0 else 6.8
            zones_list.append(SurfaceZoneSpec(wz_s, wz_s + 70.0, lat_lo, lat_hi, mu=mu, kind="closed_lane"))
            for step_m in range(0, 72, 12):
                obs_list.append(StaticObstacleDef(s=wz_s + step_m, d=side_lane, half_width=0.5, half_length=0.5, height=0.9, kind="cone"))
        return mu, (wind_x, 0.0, 0.0), tuple(obs_list), tuple(zones_list)

    def reset(self, seed: int | None = None) -> WorldTruth:
        if seed is not None:
            self.seed = int(seed)
        mu, wind, obs_defs, zone_defs = self._build_procedural_overrides(self.seed)
        if self.sim is None or self.sim.closed:
            self.sim = FastGameSimulation(
                seed=self.seed,
                track=self.spec.track,
                wind=wind,
                road_shape=self.spec.road_shape,
                traffic_count=self.spec.traffic_count,
                config=self.vehicle_config,
                input_config=self.input_config,
                controller_profile=self.controller_profile,
                asphalt_mu=mu,
                traffic_scenario=self.spec.traffic_scenario,
                traffic_intensity=self.spec.traffic_intensity,
            )
        else:
            self.sim.asphalt_mu = mu
            self.sim.wind = wind
            self.sim.traffic_scenario = self.spec.traffic_scenario
            self.sim.traffic_intensity = self.spec.traffic_intensity
            self.sim.reset(self.seed)

        self.semantics = RoadSemantics(
            self.sim.road,
            lane_centers=self.spec.lane_centers,
            asphalt_half_width=self.spec.asphalt_half_width,
            default_speed_limit_mps=self.spec.speed_limit_mps,
            surface_zones=zone_defs,
            solid_line_s_ranges=self.spec.solid_line_s_ranges,
        )

        # 解析并注入静态 OBB 障碍物
        c_obs: list[dict] = []
        static_objs: list[ObstacleObject] = []
        for idx, odef in enumerate(obs_defs):
            wx, wy, road_h, _ = self.semantics.frenet_to_world(odef.s, odef.d)
            hdg = wrap_angle_deg(road_h + odef.heading_offset_deg)
            c_obs.append({
                "x": wx,
                "y": wy,
                "heading_deg": hdg,
                "half_width": odef.half_width,
                "half_length": odef.half_length,
                "height": odef.height,
                "kind": OBSTACLE_KIND_TO_INT.get(odef.kind, 0),
                "collidable": 1 if odef.collidable else 0,
            })
            static_objs.append(
                ObstacleObject(
                    obj_id=1000 + idx,
                    kind=odef.kind,
                    x=wx,
                    y=wy,
                    s=odef.s,
                    d=odef.d,
                    vx=0.0,
                    vy=0.0,
                    speed_mps=0.0,
                    heading_deg=hdg,
                    half_width=odef.half_width,
                    half_length=odef.half_length,
                    height=odef.height,
                    is_static=True,
                )
            )
        self.static_objects = tuple(static_objs)
        self.sim.set_static_obstacles(c_obs)

        c_zones = [
            {
                "s_start": z.s_start,
                "s_end": z.s_end,
                "lat_min": z.lat_min,
                "lat_max": z.lat_max,
                "mu": z.mu,
                "kind": z.kind_code(),
                "value": z.value,
            }
            for z in zone_defs
        ]
        self.sim.set_surface_zones(c_zones)

        c_triggers = [
            {
                "actor_slot": tr.actor_slot,
                "trigger_kind": TRIGGER_KIND_TO_INT.get(tr.trigger_kind, 0),
                "trigger_value": tr.trigger_value,
                "action_kind": ACTION_KIND_TO_INT.get(tr.action_kind, 0),
                "action_param": tr.action_param,
                "duration_s": tr.duration_s,
            }
            for tr in self.spec.triggers
        ]
        self.sim.set_actor_triggers(c_triggers)

        c_cross = [
            {
                "s_station": ca.s_station,
                "d_start": ca.d_start,
                "d_end": ca.d_end,
                "trigger_ego_s": ca.trigger_ego_s,
                "cross_speed_mps": ca.cross_speed_mps,
                "half_width": ca.half_width,
                "half_length": ca.half_length,
                "height": ca.height,
                "kind": CROSSING_KIND_TO_INT.get(ca.kind, 0),
                "collidable": 1 if ca.collidable else 0,
            }
            for ca in self.spec.crossing_actors
        ]
        self.sim.set_crossing_actors(c_cross)

        raw = self.sim._raw
        self._start_s = float(raw.road_s)
        self._prev_s = self._start_s
        self.progress_m = 0.0
        self.sim_time_s = 0.0
        return self.read_truth()

    def step(self, control: Control) -> WorldTruth:
        assert self.sim is not None and self.semantics is not None
        self.sim.step_fast_control(control, substeps=self.substeps, dt=FIXED_DT)
        raw = self.sim._raw
        cur_s = float(raw.road_s)
        self.progress_m += self.semantics.delta_s(cur_s, self._prev_s)
        self._prev_s = cur_s
        self.sim_time_s = float(raw.time)
        return self.read_truth()

    def read_truth(self) -> WorldTruth:
        assert self.sim is not None and self.semantics is not None
        raw = self.sim._raw
        sem = self.semantics
        ego, traffic = read_game_ego_and_traffic(self.sim, sem)
        obstacles = [*self.static_objects, *traffic]
        for idx, cst in enumerate(self.sim.get_crossing_actors()):
            spd_c = math.hypot(float(cst.vx), float(cst.vy))
            obstacles.append(
                ObstacleObject(
                    obj_id=2000 + idx,
                    kind=INT_TO_CROSSING_KIND.get(int(cst.kind), "pedestrian"),
                    x=float(cst.x),
                    y=float(cst.y) + float(raw.origin_y),
                    s=float(cst.s),
                    d=float(cst.d),
                    vx=float(cst.vx),
                    vy=float(cst.vy),
                    speed_mps=spd_c,
                    heading_deg=float(cst.heading_deg),
                    half_width=float(cst.half_width),
                    half_length=float(cst.half_length),
                    height=float(cst.height),
                    is_static=False,
                )
            )

        curvs = tuple(sem.curvature_at(ego.s + dist) for dist in (15.0, 35.0, 65.0, 100.0, 140.0))
        look_hdgs = tuple(
            math.radians(wrap_angle_deg(sem.heading_at(ego.s + dist) - sem.heading_at(ego.s)))
            for dist in (15.0, 35.0, 65.0, 100.0, 140.0)
        )
        tl_state = self.spec.traffic_light.state_at(ego.time_s) if self.spec.traffic_light is not None else None
        return WorldTruth(
            ego=ego,
            obstacles=tuple(obstacles),
            traffic_light=tl_state,
            speed_limit_mps=sem.speed_limit_at(ego.s),
            open_lanes=sem.open_lanes_at(ego.s, lookahead_m=60.0),
            curvatures=curvs,
            lookahead_headings_rad=look_hdgs,
        )

    def check_goal_reached(self, ego: EgoState) -> tuple[bool, dict]:
        g = self.spec.goal
        if g.kind == "distance" or g.kind == "circuit_lap":
            reached = self.progress_m >= g.target_s
            return reached, {"progress_m": self.progress_m, "target_s": g.target_s}
        if g.kind == "stop_box":
            err_s = abs(ego.s - g.target_s)
            reached = err_s <= g.pos_tol_m and abs(ego.speed_mps) <= g.max_speed_mps
            return reached, {"err_s": err_s, "speed_mps": abs(ego.speed_mps)}
        if g.kind == "parking_slot":
            err_s = abs(ego.s - g.target_s)
            err_d = abs(ego.d - g.target_d)
            err_h = abs(wrap_angle_deg(ego.heading_deg - g.target_heading_deg))
            reached = (
                err_s <= g.pos_tol_m
                and err_d <= g.lat_tol_m
                and err_h <= g.heading_tol_deg
                and abs(ego.speed_mps) <= g.max_speed_mps
            )
            return reached, {"err_s": err_s, "err_d": err_d, "err_heading_deg": err_h}
        return False, {}

    def close(self) -> None:
        if self.sim is not None:
            self.sim.close()
            self.sim = None
