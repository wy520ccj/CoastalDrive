"""Fixed-step world, shared vehicles, traffic lifecycle and read-only snapshots."""

import json
import logging
import math
import random
import time
from dataclasses import dataclass, field, replace

from panda3d.bullet import (
    BulletBoxShape,
    BulletPlaneShape,
    BulletRigidBodyNode,
    BulletSphereShape,
    BulletTriangleMesh,
    BulletTriangleMeshShape,
    BulletWorld,
)
from panda3d.core import BitMask32, TransformState, Vec3

from coastal_collision import build_rail_bodies
from coastal_map import SEA_LEVEL, map_meshes, on_road
from driver_assist import GAME_INPUT
from highway_driver import HighwayDriver
from highway_map import HIGHWAY_LENGTH, collision_boxes, traffic_spawns
from highway_map import SPAWN as HIGHWAY_SPAWN
from highway_map import on_road as highway_on_road
from highway_segments import REBASE_DISTANCE, SEGMENT_LENGTH
from impact_events import ContactSample, ImpactTracker, aggregate_contacts, new_contact_epoch
from streamed_road import StreamedRoad
from suspension_contacts import static_support_shapes
from test_track import OBSTACLES, SPAWN, on_asphalt
from traffic import Driver, Road, extents
from traffic_recovery import TrafficRecovery
from triangle_support import TriangleSupport
from vehicle import Vehicle
from vehicle_config import CAR, body_center, design_spawn
from vehicle_contacts import shift_contacts
from vehicle_state import (
    FIXED_DT,
    CarState,
    Control,
    VehicleCommand,
    WheelState,
    forward,
    heading_for,
)
from world_props import collision_box, props_for
from world_step import advance_world, physical_substeps

__all__ = [
    "FIXED_DT",
    "CarState",
    "Control",
    "Simulation",
    "Snapshot",
    "SolverDiagnostics",
    "WheelState",
    "forward",
    "heading_for",
    "interpolate",
]

# 实验场从局部原点创建，避免继承测试道路95m横向坐标的单精度位移量化。
LAB_SPAWN = (0.,0.,SPAWN[2])
_LOG = logging.getLogger(__name__)


@dataclass(frozen=True)
class SolverDiagnostics:
    """原生求解器数值退化与兜底诊断计数（自最近一次 reset 累计）。"""

    substep_count: int = 0
    fail_count: int = 0
    half_step_retry_count: int = 0
    emergency_damped_count: int = 0
    last_status: int = 0


@dataclass(frozen=True)
class Snapshot:
    tick: int
    time: float
    player: CarState
    traffic: tuple[CarState, ...]
    events: tuple[str, ...] = ()
    origin_y: float = 0.0
    collisions: int = 0
    contact_epoch: int = field(default=0, compare=False)
    impacts: tuple = ()
    contacts: tuple = ()
    solver_diagnostics: SolverDiagnostics = field(default_factory=SolverDiagnostics)


class Simulation:
    def __init__(self, seed=0, *, track="coastal", wind=(0, 0, 0), traffic_count=None,
                 road_shape="straight", traffic_span=540, config=CAR,
                 input_config=GAME_INPUT, traffic_input_config=GAME_INPUT, physics_workers=0):
        self.config = config
        self._query_lock = None
        self.input_config = input_config
        self.traffic_input_config = traffic_input_config
        self.wind = Vec3(*wind)
        self.track = track
        self.road_shape = road_shape
        self.traffic_span = traffic_span
        self.traffic_count = (
            (12 if track == "endless" else 8 if track == "highway" else 0)
            if traffic_count is None
            else traffic_count
        )
        self.road = Road(track)
        self.on_asphalt = {
            "coastal": on_road,
            "highway": highway_on_road,
            "test": on_asphalt,
            "lab": lambda x, y: True,
            "endless": lambda x, y: abs(x) <= 6.75,
        }[track]
        self.spawn = LAB_SPAWN if track=="lab" else HIGHWAY_SPAWN if track in ("highway", "endless") else SPAWN
        self.closed = False
        from physics_workers import PhysicsWorkers

        self._physics_workers = PhysicsWorkers(physics_workers) if physics_workers else None
        self._world = None
        self.player = None
        self.npcs = []
        self.contact_epoch = 0
        self.impact_tracker = ImpactTracker()
        self._body_source_ids = {}
        self._next_body_source_id = 1
        self._impact_events = ()
        self._contact_states = ()
        self._collision_refinement_ticks = 0
        self._impact_diagnostic = None
        self._impact_scenario = None
        self._diagnostic_contact_keys = set()
        self.reset(seed)

    def reset(self, seed=0):
        if self.closed:
            raise RuntimeError("Simulation is closed")
        self._destroy_physics()
        if self._physics_workers is not None:
            self._physics_workers.clear_geometry()
        self._reset_contact_history()
        self.seed = seed
        self.origin_y = 0.0
        self.spawn = LAB_SPAWN if self.track=="lab" else HIGHWAY_SPAWN if self.track in ("highway", "endless") else SPAWN
        self.road = Road(self.track, seed=seed, shape=self.road_shape)
        if self.track == "endless" and not self.road.curve:
            self.on_asphalt = lambda x, y: abs(x) <= 6.75
        if self.road.curve:
            self.on_asphalt = lambda x, y: self.road.curve.on_asphalt(x, y + self.origin_y)
            p = self.road.sample(8, 1)
            self.spawn = design_spawn((p.x, p.y, p.z + 0.55), self.config, p.heading, p.grade)
        else:
            self.spawn = design_spawn(self.spawn, self.config)
        self.rebases = 0
        self.stream = None
        self._tick = 0
        self.initialisation_ticks = 0
        self._static_support_cache = {}
        self._static_support_packet = {}
        self._events = ()
        self.npcs = []
        self.drivers = []
        self._traffic_bodies = []
        self._traffic = []
        self._traffic_controls = []
        self._retired_traffic = set()
        self._generations = []
        self.traffic_cycles = 0
        self._prop_bodies = []
        self.collision_count = 0
        self.player_collisions = 0
        self._last_contact_tick = -120
        self.props = []
        self._build_world()
        self._build_traffic()

    def prepare_physics(self, *, background=False):
        """进入对局前准备固定数值资源；不施力、不改变tick或当前物理快照。"""
        if self._physics_workers is None or not self.npcs or physical_substeps(self.config) <= 1:
            return
        shapes = static_support_shapes(self._world,None,BitMask32.bit(0),
            cache=self._static_support_cache,packet_cache=self._static_support_packet)
        self._physics_workers.prepare(shapes,(self.track,self.road.curve,self.origin_y),
                                      tuple(car.config for car in (self.player,*self.npcs)
                                            if car.coupled_suspension and car.config.finite_drivetrain),
                                      background=background)

    def physics_ready(self):
        return self._physics_workers is None or self._physics_workers.preparation_ready()

    def settle_initial(self, *, loading_ticks=None):
        """加载时真实落地；可将剩余悬架稳定留在倒计时，GO前必须完成。"""
        if self._tick != 0:
            raise RuntimeError("落地初始化只能用于新建对局")
        self.prepare_physics()
        # 执行器端口保持刹车/分离离合，避免正常模式的S键自动倒车规则。
        command = VehicleCommand(brake=1.,direction=1,gear=1,clutch=0.)
        self._initialisation_command = command
        self._initialisation_quiet = 0
        for _ in range(360 if loading_ticks is None else loading_ticks):
            if self.settle_initial_step():
                return self._tick
        return None

    def settle_initial_step(self):
        """初始悬架在唯一世界按120Hz推进，执行器锁定起步；圈速尚未开始。"""
        command = self._initialisation_command
        self.step(command,traffic_controls=(command,)*len(self.npcs))
        bodies = (self.player,*self.npcs)
        stable = all(car.settled() for car in bodies)
        self._initialisation_quiet = self._initialisation_quiet+1 if stable else 0
        if self._initialisation_quiet>=24:
            self._reset_contact_history()
            self.initialisation_ticks = self._tick
            return True
        if self._tick>=360:
            raise RuntimeError("出生车辆在三秒物理时间内未完成落地稳定")
        return False

    def _reset_contact_history(self):
        old_epoch = self.contact_epoch
        self.contact_epoch = new_contact_epoch()
        self.impact_tracker.clear()
        self._body_source_ids.clear()
        self._next_body_source_id = 1
        self._impact_events = ()
        self._contact_states = ()
        self._collision_refinement_ticks = 0
        self._diagnostic_contact_keys.clear()
        if old_epoch and self._impact_diagnostic is not None:
            self._impact_diagnostic.write(json.dumps({
                "type": "epoch_change", "scenario": self._impact_scenario,
                "old_epoch": old_epoch, "epoch": self.contact_epoch,
            }, ensure_ascii=False) + "\n")

    def set_impact_diagnostic(self, sink=None, *, scenario=None):
        """设置可选的 JSONL 诊断输出；None 关闭文件写入。"""
        self._impact_diagnostic = sink
        self._impact_scenario = scenario

    def _source_id(self, body):
        generation = 0
        if body in self._traffic_bodies:
            generation = self._generations[self._traffic_bodies.index(body)]
        key = (body, generation)
        source = self._body_source_ids.get(key)
        if source is None:
            source = self._next_body_source_id
            self._next_body_source_id += 1
            self._body_source_ids[key] = source
        return source

    def _prune_contact_sources(self):
        active = set(self._world.getRigidBodies())
        generations = {body: self._generations[index]
                       for index, body in enumerate(self._traffic_bodies)}
        for body, generation in tuple(self._body_source_ids):
            if body not in active or generation != generations.get(body, generation):
                del self._body_source_ids[(body, generation)]

    @staticmethod
    def _contact_material(name):
        if name.startswith("traffic-"):
            return "vehicle", None
        if name in ("inner-rail", "outer-rail"):
            return "metal_barrier", name.removesuffix("-rail")
        if name in ("highway-rail-1", "highway-rail--1"):
            return "metal_barrier", "right" if name == "highway-rail-1" else "left"
        if name.startswith("segment-") and "-rail-" in name:
            return "metal_barrier", name.rsplit("-", 1)[-1]
        return "hard_solid", None

    @staticmethod
    def _tuple(vector):
        return (float(vector.x), float(vector.y), float(vector.z))

    @staticmethod
    def _contact_zone(position, normal, config=CAR):
        x, y, z = (a - b for a, b in zip(position, body_center(config)))
        nx, ny, nz = normal
        # Bullet 法线指向玩家，受撞的车身面位于反方向。
        by_normal = max((abs(nx), "right" if nx < 0 else "left"),
                        (abs(ny), "front" if ny < 0 else "rear"),
                        (abs(nz), "roof" if nz < 0 else "underbody"))
        by_position = max((abs(x) / config.collision_half_width, "left" if x < 0 else "right"),
                          (abs(y) / config.collision_half_length, "rear" if y < 0 else "front"),
                          (abs(z) / config.collision_half_height, "underbody" if z < 0 else "roof"))
        return by_normal[1] if abs(by_position[0] - by_normal[0]) < 0.3 else by_position[1]

    @staticmethod
    def _contact_velocity(body, point, saved):
        values = saved.get(body)
        if values is None:
            values = (Vec3(body.getLinearVelocity()), Vec3(body.getAngularVelocity()),
                      Vec3(body.getTransform().getPos()))
        linear, angular, origin = values
        return linear + angular.cross(point - origin)

    def _player_manifolds(self):
        chassis = self._chassis
        for manifold in self._world.getManifolds():
            if manifold.getNumManifoldPoints() <= 0:
                continue
            node0 = manifold.getNode0()
            if node0 == chassis:
                yield manifold, manifold.getNode1(), True
            elif manifold.getNode1() == chassis:
                yield manifold, node0, False

    def _read_impact_contacts(self, before, *, accumulated=None, publish=True, manifolds=None):
        sampled_at_ns = time.perf_counter_ns() if self._impact_diagnostic is not None else None
        samples = []
        post_motion = {}
        active_manifolds = tuple(self._player_manifolds()) if manifolds is None else manifolds
        if active_manifolds:
            player_mat = self._chassis.getTransform().getMat()
            inverse = type(player_mat)(player_mat)
            inverse.invertInPlace()
        for manifold, other, player_is_a in active_manifolds:
            material, barrier_side = self._contact_material(other.getName())
            source_id = self._source_id(other)
            for point in manifold.getManifoldPoints():
                impulse = max(0.0, float(point.getAppliedImpulse()))
                distance = float(point.getDistance())
                if distance > 0 and impulse <= 0:
                    continue
                point_a = Vec3(point.getPositionWorldOnA())
                point_b = Vec3(point.getPositionWorldOnB())
                player_point, other_point = ((point_a, point_b) if player_is_a
                                              else (point_b, point_a))
                normal = Vec3(point.getNormalWorldOnB())
                if not player_is_a:
                    normal = -normal
                normal.normalize()
                relative = (self._contact_velocity(self._chassis, player_point, before)
                            - self._contact_velocity(other, other_point, before))
                normal_velocity = relative.dot(normal)
                normal_speed = max(0.0, -normal_velocity)
                tangent_speed = (relative - normal * normal_velocity).length()
                post_relative = (self._contact_velocity(self._chassis, player_point, {})
                                 - self._contact_velocity(other, other_point, {}))
                post_nv = post_relative.dot(normal)
                local_position = inverse.xformPoint((player_point + other_point) * 0.5)
                local_normal = inverse.xformVec(normal)
                local_normal.normalize()
                local_position = self._tuple(local_position)
                local_normal = self._tuple(local_normal)
                sample = ContactSample(
                    (source_id,), material, barrier_side, impulse, distance,
                    int(point.getLifeTime()), normal_speed, tangent_speed,
                    local_position, local_normal,
                    self._contact_zone(local_position, local_normal, self.config),
                )
                samples.append(sample)
                key = ImpactTracker.key(sample)
                motion = (max(0.0, -post_nv),
                          (post_relative - normal * post_nv).length())
                weight = impulse if impulse > 0 else 1.0
                old = post_motion.get(key, (0.0, 0.0, 0.0))
                post_motion[key] = (
                    old[0] + weight,
                    old[1] + motion[0] * weight,
                    old[2] + motion[1] * weight,
                )
        if accumulated is not None:
            accumulated[0].extend(samples)
            for key, values in post_motion.items():
                previous = accumulated[1].get(key, (0., 0., 0.))
                accumulated[1][key] = tuple(a + b for a, b in zip(previous, values))
            samples, post_motion = accumulated
        if not publish:
            return
        clusters = aggregate_contacts(samples)
        motion = {key: (values[1] / values[0], values[2] / values[0])
                  for key, values in post_motion.items()}
        events, contacts = self.impact_tracker.update(
            clusters, self._tick + 1, self.contact_epoch, motion
        )
        self._impact_events = events
        self._contact_states = contacts
        if self._impact_diagnostic is not None:
            current_keys = {ImpactTracker.key(cluster) for cluster in clusters}
            diagnostic_tick = self._tick + 1
            for cluster_index, cluster in enumerate(clusters):
                key = ImpactTracker.key(cluster)
                event = next((impact for impact in events if impact.index == cluster_index), None)
                if event is None and diagnostic_tick % 6 and key in self._diagnostic_contact_keys:
                    continue
                age = (event.contact_age_ticks if event else next(
                    (contact.contact_age_ticks for contact in contacts
                     if contact.sources == cluster.sources and contact.material == cluster.material), 1
                ))
                row = {
                    "type": "pulse" if event else "contact",
                    "scenario": self._impact_scenario,
                    "epoch": self.contact_epoch,
                    "tick": diagnostic_tick,
                    "event_id": event.event_id if event else None,
                    "sample_monotonic_ns": sampled_at_ns,
                    "group": f"{self.contact_epoch}:{key}",
                    "sources": cluster.sources,
                    "material": cluster.material,
                    "raw_impulse_ns": cluster.raw_impulse,
                    "excess_impulse_ns": event.excess_impulse if event else None,
                    "normal_component_m_s": cluster.normal_speed,
                    "tangential_component_m_s": cluster.tangential_speed,
                    "zone": cluster.zone,
                    "contact_age_ticks": age,
                    "new_impact": event is not None,
                    "continuing_contact": age > 1,
                    "point_count": cluster.point_count,
                    "max_bullet_lifetime": cluster.max_lifetime,
                    "min_distance_m": cluster.min_distance,
                    "contact_points": [
                        {"raw_impulse_ns": sample.impulse, "distance_m": sample.distance,
                         "bullet_lifetime": sample.lifetime}
                        for sample in samples
                        if ImpactTracker.key(sample) == key
                    ],
                }
                self._impact_diagnostic.write(json.dumps(row, ensure_ascii=False) + "\n")
            for key in self._diagnostic_contact_keys - current_keys:
                self._impact_diagnostic.write(json.dumps({
                    "type": "contact_end", "scenario": self._impact_scenario,
                    "epoch": self.contact_epoch, "tick": diagnostic_tick,
                    "group": f"{self.contact_epoch}:{key}",
                    "new_impact": False, "continuing_contact": False,
                }, ensure_ascii=False) + "\n")
            self._diagnostic_contact_keys = current_keys
        return samples, clusters, events, contacts

    def set_checkpoint_frames_enabled(self, enabled):
        # Hidden frames must not remain under wheel rays or ground-height queries.
        for body in self._prop_bodies:
            if body.getName().startswith("checkpoint"):
                body.setIntoCollideMask(BitMask32(3) if enabled else BitMask32.allOff())

    def _build_world(self):
        self._world = BulletWorld()
        self._world.setGravity(Vec3(0, 0, -9.81))

        if self.track == "coastal":
            self._build_road(map_meshes())
        elif self.track == "endless":
            self.stream = StreamedRoad(self._world, self.seed, self.road.curve)
            self.stream.update(8, self.origin_y, [])
        elif self.track == "highway":
            for name, (half, center) in collision_boxes().items():
                # Short boxes keep Bullet's wheel rays accurate along this long road.
                count = math.ceil(half[1] * 2 / 40)
                length = half[1] * 2 / count
                for index in range(count):
                    body = BulletRigidBodyNode(name)
                    if "rail" in name:
                        shape = BulletBoxShape(Vec3(half[0], length / 2, half[2]))
                    else:
                        # Triangle rays avoid the convex solver's false heights near slab ends.
                        mesh = BulletTriangleMesh()
                        a = Vec3(-half[0], -length / 2, half[2])
                        b = Vec3(half[0], -length / 2, half[2])
                        c = Vec3(half[0], length / 2, half[2])
                        d = Vec3(-half[0], length / 2, half[2])
                        mesh.addTriangle(a, b, c)
                        mesh.addTriangle(a, c, d)
                        body.setPythonTag("suspension_mesh", TriangleSupport.build(((a,b,c),(a,c,d))))
                        shape = BulletTriangleMeshShape(mesh, dynamic=False)
                        shape.setMargin(0.01)
                    body.addShape(shape)
                    y = center[1] - half[1] + (index + 0.5) * length
                    body.setTransform(TransformState.makePos(Vec3(center[0], y, center[2])))
                    body.setIntoCollideMask(BitMask32(7))
                    self._world.attachRigidBody(body)
        else:
            ground = BulletRigidBodyNode("test-ground")
            ground.addShape(BulletPlaneShape(Vec3(0, 0, 1), 0))
            self._world.attachRigidBody(ground)
            for obstacle in OBSTACLES if self.track == "test" else ():
                body = BulletRigidBodyNode(obstacle.name)
                body.addShape(BulletBoxShape(Vec3(*obstacle.half_size)))
                body.setTransform(
                    TransformState.makePosHpr(Vec3(*obstacle.center), Vec3(0, obstacle.pitch, 0))
                )
                self._world.attachRigidBody(body)

        self._build_props()
        self.player = Vehicle(
            self._world, self.on_asphalt, self.spawn, wind=self.wind,
            config=self.config, input_config=self.input_config,
        )
        self.player.game_solver_tolerance = self.input_config is GAME_INPUT
        if self.road.curve:
            p = self.road.sample(8, 1)
            self.player.reset(self.spawn, p.heading, p.grade)
        self._chassis = self.player._chassis
        self._vehicle = self.player._vehicle

    def _build_road(self, meshes):
        for name, (vertices, triangles) in meshes.items():
            if name in ("inner-rail", "outer-rail"):
                for body in build_rail_bodies(name, vertices):
                    # Bits 0/1/2 are surface queries, vehicle collision and camera obstruction.
                    body.setIntoCollideMask(BitMask32(7))
                    self._world.attachRigidBody(body)
                continue
            body = BulletRigidBodyNode(name)
            mesh = BulletTriangleMesh()
            for triangle in triangles:
                mesh.addTriangle(*(Vec3(*vertices[i]) for i in triangle))
            shape = BulletTriangleMeshShape(mesh, dynamic=False)
            shape.setMargin(0.01)
            body.addShape(shape)
            body.setPythonTag("suspension_mesh", TriangleSupport.build(tuple(tuple(vertices[i] for i in triangle) for triangle in triangles)))
            # Bits 0/1/2 are surface queries, vehicle collision and camera obstruction.
            body.setIntoCollideMask(BitMask32(7))
            self._world.attachRigidBody(body)

    def _build_props(self):
        for index, prop in enumerate(props_for(self.track)):
            z = self.ground_height(prop.x, prop.y)
            if prop.kind in ("tree", "rock"):
                z += 0.05 * prop.scale
            half, height = collision_box(prop)
            center = Vec3(prop.x, prop.y, z + height)
            body = BulletRigidBodyNode(f"{prop.kind}-{index}")
            body.addShape(BulletBoxShape(Vec3(*half)))
            body.setTransform(TransformState.makePosHpr(center, Vec3(prop.heading, 0, 0)))
            # Frames collide with cars but do not pull the chase camera forward.
            body.setIntoCollideMask(BitMask32(3 if prop.kind.startswith("checkpoint") else 7))
            self._world.attachRigidBody(body)
            self.props.append((prop, z))
            self._prop_bodies.append(body)

    def _build_traffic(self):
        from npc_physics import TrafficVehicle

        vehicle_type = TrafficVehicle if self.input_config is GAME_INPUT else Vehicle
        rng = random.Random(self.seed)
        spawns = traffic_spawns(self.seed)
        for i in range(self.traffic_count):
            if self.track in ("highway", "endless"):
                initial = spawns[i % len(spawns)]
                lane, distance, speed = (
                    initial.lane,
                    90 + i * (self.traffic_span if self.track == "endless" else 1200) / self.traffic_count,
                    initial.speed,
                )
            else:
                lane, distance, speed = (
                    i % 2,
                    (i + 1) * self.road.length / (self.traffic_count + 1),
                    rng.uniform(12, 17),
                )
            p = self.road.sample(distance, lane)
            car = vehicle_type(
                self._world,
                self.on_asphalt,
                design_spawn((p.x, p.y, p.z + 0.55), self.config, p.heading, p.grade),
                name=f"traffic-{i}",
                wind=self.wind,
                heading=p.heading,
                pitch=p.grade,
                reverse_enabled=False,
                config=self.config, input_config=self.traffic_input_config,
            )
            self.npcs.append(car)
            self.drivers.append(Driver(lane, speed, config=self.config, input_config=self.traffic_input_config))
            if self.track == "endless":
                self.drivers[-1] = HighwayDriver(
                    lane, self.seed * 1009 + i * 9176 + 41,
                    config=self.config, input_config=self.traffic_input_config,
                )
            self._traffic_bodies.append(car._chassis)
            self._traffic.append([lane, distance, speed])
            self._traffic_controls.append(Control())
            self._generations.append(0)

    def _drive_traffic(self):
        states = [self.player.snapshot(include_wheels=False),
                  *[n.snapshot(include_wheels=False) for n in self.npcs]]
        locations = [self.road.locate(state) for state in states]
        lane_states = (
            [self.road.lane_frame(state, p) for state, p in zip(states, locations)]
            if self.road.curve else None
        )
        reservations = {
            i: (d.target_lane, locations[i + 1][0], states[i + 1].speed)
            for i, d in enumerate(self.drivers)
            if isinstance(d, HighwayDriver)
            and d.phase in ("signal", "changing")
            and self.npcs[i]._chassis not in self._retired_traffic
        }
        for i, (car, driver) in enumerate(zip(self.npcs, self.drivers)):
            if car._chassis in self._retired_traffic:
                continue
            neighbors = [
                j for j in range(len(states))
                if j != i + 1 and (j == 0 or self.npcs[j - 1]._chassis not in self._retired_traffic)
            ]
            others = [states[j] for j in neighbors]
            positions = [locations[i + 1], *[locations[j] for j in neighbors]]
            if isinstance(driver, HighwayDriver):
                sensed = (
                    [lane_states[i + 1], *[lane_states[j] for j in neighbors]]
                    if lane_states is not None else None
                )
                occupied = [value for key, value in reservations.items() if key != i]
                lane_neighbors = {}
                driver.plan(states[i + 1], others, self.road, occupied,
                            lane_states=sensed, lane_neighbors=lane_neighbors)
                if driver.phase in ("signal", "changing"):
                    reservations[i] = (
                        driver.target_lane,
                        locations[i + 1][0],
                        states[i + 1].speed,
                    )
                else:
                    reservations.pop(i, None)
                self._traffic_controls[i] = driver.control(
                    states[i + 1], others, self.road, positions,
                    lane_states=sensed, lane_neighbors=lane_neighbors
                )
            else:
                self._traffic_controls[i] = driver.control(
                    states[i + 1], others, self.road, positions
                )

    def _position_clear(self, point, heading, *, ignore=None, speed=0):
        candidate = CarState(tuple(point), heading, speed)
        distance, lateral = self.road.locate(candidate)
        road_heading = self.road.sample(distance, 0).heading
        width, length = extents(heading, road_heading, self.config)
        for car in [self.player, *self.npcs]:
            if car is ignore or car._chassis in self._retired_traffic:
                continue
            state = car.snapshot(include_wheels=False)
            other_s, other_lateral = self.road.locate(state)
            other_width, other_length = extents(state.heading, road_heading, self.config)
            if abs(other_lateral - lateral) > width + other_width + 0.4:
                continue
            delta = self.road.delta(other_s, distance)
            gap = abs(delta) - length - other_length
            # Require the approaching car's stopping distance as well as empty space.
            other_speed = state.speed * math.cos(math.radians(state.heading - road_heading))
            closing = max(0, (other_speed - speed) if delta < 0 else (speed - other_speed))
            if gap < 3 + closing * 0.5 + closing**2 / 8:
                return False
        return True

    def _outside_player_view(self, position):
        player = self.player.snapshot(include_wheels=False)
        delta = Vec3(*position) - Vec3(*player.position)
        distance = delta.length()
        # Beyond the fog, or well behind the broad chase-camera view.
        return distance > 900 or (
            distance > 160 and delta.dot(forward(player.heading)) < -0.3 * distance
        )

    def _recycle_traffic(self):
        if self.track != "highway":
            return
        for i, car in enumerate(self.npcs):
            body = car._chassis
            if (
                body not in self._retired_traffic
                and body.getTransform().getPos().y < HIGHWAY_LENGTH - 15
            ):
                continue
            if body not in self._retired_traffic:
                if not self._outside_player_view(body.getTransform().getPos()):
                    continue
                car.detach_physics()
                self._retired_traffic.add(body)
                self._generations[i] += 1
            lane = self.drivers[i].lane
            for distance in range(30, 1250, 40):
                p = self.road.sample(distance, lane)
                position = design_spawn((p.x, p.y, p.z + 0.55), self.config, p.heading, p.grade)
                if not self._outside_player_view(position):
                    continue
                if not self._position_clear(position, p.heading, ignore=car):
                    continue
                car.reset(position, p.heading, p.grade)
                car.attach_physics()
                self._retired_traffic.remove(body)
                self.drivers[i].recovering = False
                self._traffic_controls[i] = Control()
                self._generations[i] += 1
                self.traffic_cycles += 1
                self._events += (f"traffic_recycled:{i}",)
                break

    def _update_stream(self):
        player_y = self.road.locate(self.player.snapshot(include_wheels=False))[0]
        coordinate_offset = 0 if self.road.curve else self.origin_y
        occupied = [player_y + coordinate_offset]
        for i, car in enumerate(self.npcs):
            body = car._chassis
            if body not in self._retired_traffic:
                distance = self.road.locate(car.snapshot(include_wheels=False))[0]
                if abs(distance - player_y) < 1100:
                    occupied.append(distance + coordinate_offset)
                    continue
                car.detach_physics()
                self._retired_traffic.add(body)
                self._generations[i] += 1
            # Alternate front and rear entries; no visible car is moved.
            direction = 1 if (i + self._generations[i] // 2) % 2 else -1
            lane = self.drivers[i].lane
            for offset in (960, 1000, 1040):
                p = self.road.sample(player_y + direction * offset, lane)
                point = design_spawn((p.x, p.y, p.z + 0.55), self.config, p.heading, p.grade)
                if not self._position_clear(point, p.heading, ignore=car):
                    continue
                car.reset(point, p.heading, p.grade)
                car.attach_physics()
                self._retired_traffic.remove(body)
                self.drivers[i].recovering = False
                self.drivers[i].cancel()
                self.drivers[i].recovery = TrafficRecovery(self.config, self.traffic_input_config)
                self.drivers[i].recovery_action = None
                self._traffic_controls[i] = Control()
                self._generations[i] += 1
                self.traffic_cycles += 1
                self._events += (f"traffic_recycled:{i}",)
                occupied.append(self.road.locate(car.snapshot(include_wheels=False))[0] + coordinate_offset)
                break
        self.stream.update(player_y + coordinate_offset, self.origin_y, occupied)

    def _rebase(self):
        local_y = self.player._chassis.getTransform().getPos().y
        if abs(local_y) < REBASE_DISTANCE:
            return
        amount = math.trunc(local_y / SEGMENT_LENGTH) * SEGMENT_LENGTH
        for car in [self.player, *self.npcs]:
            car.shift(amount)
        if not self.road.curve:
            for driver in self.drivers:
                driver.start_y -= amount
        self.stream.shift(amount)
        self.origin_y += amount
        self.road.origin_y = self.origin_y
        self.rebases += 1
        self._events += ("origin_shift",)

    def recover_player(self):
        if self.track == "test":
            self.reset_player()
            return True
        state = self.player.snapshot()
        distance, lateral = self.road.locate(state)
        lanes = sorted(range(len(self.road.lanes)), key=lambda i: abs(self.road.lanes[i] - lateral))
        for offset in (0, -8, 8, -16, 16, -30, 30):
            target_s = distance + offset
            if not self.road.closed and not self.road.endless:
                target_s = max(8, min(HIGHWAY_LENGTH - 10, target_s))
            for lane in lanes:
                p = self.road.sample(target_s, lane)
                position = design_spawn((p.x, p.y, p.z + 0.55), self.config, p.heading, p.grade)
                if self._position_clear(position, p.heading, ignore=self.player):
                    self.reset_player(position, p.heading, p.grade)
                    return True
        self._events = ("reset_blocked",)
        return False

    def reset_player(self, position=None, heading=None, pitch=0):
        if self.closed:
            raise RuntimeError("Simulation is closed")
        at_spawn = position is None
        if at_spawn and self.stream:
            distance = 8 if self.road.curve else 8 - self.origin_y
            p = self.road.sample(distance, 1)
            heading = p.heading if heading is None else heading
            pitch = p.grade
            position = design_spawn((p.x, p.y, p.z + 0.55), self.config, heading, pitch)
        self.player.reset(
            self.spawn if position is None else position, 0 if heading is None else heading, pitch
        )
        self._reset_contact_history()
        if at_spawn and self.stream:
            self._update_stream()
        self._events = ("player_reset",)

    def _destroy_physics(self):
        if self._world is not None:
            for car in [self.player, *self.npcs]:
                if car._chassis not in self._retired_traffic:
                    car.close()
            self._world = None
            self._static_support_cache.clear()
            self._static_support_packet.clear()
        self.player = None
        self._chassis = self._vehicle = None

    def _approaching_body_contact(self):
        """对车身边缘做100ms前视；射线只决定积分细分，不施力或替代真实碰撞。"""
        body = self._chassis
        velocity = body.getLinearVelocity()
        if velocity.lengthSquared() < 4:
            return False
        pose = body.getTransform().getMat()
        center = Vec3(*body_center(self.config))
        # 低护栏常低于高车身中心，前视取车身下部，覆盖实际可碰撞的护栏高度。
        center.z -= self.config.collision_half_height*.65
        origin = pose.xformPoint(center)
        half_x, half_y = self.config.collision_half_width, self.config.collision_half_length
        for x, y in ((-1, -1), (0, -1), (1, -1), (-1, 0), (1, 0), (-1, 1), (0, 1), (1, 1)):
            target = pose.xformPoint(center+Vec3(x*half_x, y*half_y, 0))+velocity*.1
            if any(hit.getNode() != body for hit in self._world.rayTestAll(origin, target, BitMask32.bit(1)).getHits()):
                return True
        return False

    def _recover_physics_substep(self, dt, error, vehicles=None):
        _LOG.debug("游戏物理第 %d 拍子步使用刚体阻尼推进", self._tick, exc_info=error)
        for vehicle in (self.player,) if vehicles is None else vehicles:
            vehicle._chassis.clearForces()
            vehicle.damp_solver_step(dt)

    def step(self, control: Control | VehicleCommand, dt=FIXED_DT, *, traffic_controls=None):
        if self.closed:
            raise RuntimeError("Simulation is closed")
        if not math.isclose(dt, FIXED_DT, rel_tol=0, abs_tol=1e-12):
            raise ValueError("Simulation requires a 1/120 second step")
        self._events = ()
        if self._tick % 6 == 0:
            if self.stream:
                self._update_stream()
            self._recycle_traffic()
            self._prune_contact_sources()
            if traffic_controls is None:
                self._drive_traffic()
        cars = [
            (self.player, control),
            *[
                (car, action)
                for car, action in zip(self.npcs,self._traffic_controls if traffic_controls is None else traffic_controls)
                if car._chassis not in self._retired_traffic
            ],
        ]
        accumulated, traffic_contacts = ([], {}), set()

        def observe(before, final):
            # 子步接触完整累加，撞击事件与接触年龄仍只按120Hz更新一次。
            manifolds = tuple(self._player_manifolds())
            self._read_impact_contacts(before, accumulated=accumulated, publish=final, manifolds=manifolds)
            if self._traffic_bodies:
                player_pos = self._chassis.getTransform().getPos()
                for body in self._traffic_bodies:
                    if body in self._retired_traffic or body in traffic_contacts:
                        continue
                    diff = body.getTransform().getPos() - player_pos
                    if diff.lengthSquared() <= 144.0 and self._world.contactTestPair(self._chassis, body).getNumContacts() > 0:
                        traffic_contacts.add(body)
            self._count_player_collisions(manifolds)

        # 车身撞击带来速度/姿态突变，单个8.33ms机械步会使接触活动集交替发散。
        # 真实碰撞后短时细分同一个120Hz拍；不改变输入采样、碰撞、物理方程或验收门槛。
        game = self.input_config is GAME_INPUT
        if game:
            if self._impact_events:
                self._collision_refinement_ticks = 16
        elif self._impact_events or (not self._collision_refinement_ticks and self._approaching_body_contact()):
            self._collision_refinement_ticks = 120
        substeps = physical_substeps(self.config)
        # 弯坡折面上四轮支撑方向不同，细分真实机械步以解析接点变化。
        # 使用上一完成拍的接触；平整路面仍单步，控制/快照仍为120Hz。
        if self.road.curve is not None and self.player.coupled_suspension and self.config.finite_drivetrain:
            normals = {contact.contact_normal for contact in self.player._wheel_contacts if contact.in_contact}
            if len(normals) > 1:
                substeps = max(2, substeps)
        if self._collision_refinement_ticks and self.player.coupled_suspension and self.config.finite_drivetrain:
            refinement = 4 if not game or self._collision_refinement_ticks > 10 else 2
            substeps = max(refinement, substeps)
            self._collision_refinement_ticks -= 1
        advance_world(self._world, cars, substeps=substeps, observe=observe,
                      static_cache=self._static_support_cache, packet_cache=self._static_support_packet,
                      workers=self._physics_workers, material=(self.track,self.road.curve,self.origin_y),
                      query_lock=self._query_lock, recover=self._recover_physics_substep if game else None)
        self.collision_count += len(traffic_contacts)
        self._tick += 1
        if self.stream:
            self._rebase()
        if self._chassis.getTransform().getPos().z < SEA_LEVEL - 1:
            self.recover_player()
        if self._tick % 120 == 0:
            # Headless runs have no render loop to collect Panda's cached transforms.
            TransformState.garbageCollect()

    def _count_player_collisions(self, manifolds=None):
        # 与动力学使用同一批完成步接触；重新contactTest会漏掉有求解冲量的margin接触。
        for manifold, other, _player_is_a in self._player_manifolds() if manifolds is None else manifolds:
            name = other.getName()
            if not any(kind in name for kind in ("traffic", "rail", "tree", "rock", "checkpoint", "wall")):
                continue
            if not any(point.getDistance() <= 0 or point.getAppliedImpulse() > 0
                       for point in manifold.getManifoldPoints()):
                continue
            if self._tick - self._last_contact_tick >= 120:
                self.player_collisions += 1
                self._events += ("player_collision",)
            self._last_contact_tick = self._tick
            break

    def snapshot(self):
        traffic = tuple(
            car.snapshot(
                active=car._chassis not in self._retired_traffic,
                generation=self._generations[i],
                signal=self.drivers[i].signal if isinstance(self.drivers[i], HighwayDriver) else 0,
                hazards=self.drivers[i].recovering,
            )
            for i, car in enumerate(self.npcs)
        )
        return Snapshot(
            self._tick,
            self._tick * FIXED_DT,
            self.player.snapshot(),
            traffic,
            self._events,
            self.origin_y,
            self.player_collisions,
            self.contact_epoch,
            self._impact_events,
            self._contact_states,
        )

    def close(self):
        if self.closed:
            return
        if self._physics_workers is not None:
            self._physics_workers.close()
        self._destroy_physics()
        self.npcs.clear()
        self._traffic.clear()
        self.closed = True

    def camera_position(self, anchor, desired):
        """Keep a camera-sized sphere clear of scenery, without advancing the world."""
        anchor, desired = Vec3(*anchor), Vec3(*desired)
        hit = self._world.sweepTestClosest(
            BulletSphereShape(0.3),
            TransformState.makePos(anchor),
            TransformState.makePos(desired),
            BitMask32.bit(2),
        )
        if hit.hasHit():
            return anchor + (desired - anchor) * max(0, hit.getHitFraction() - 0.025)
        return desired

    def ground_height(self, x, y):
        hit = self._world.rayTestClosest(Vec3(x, y, 50), Vec3(x, y, -30), BitMask32.bit(0))
        return hit.getHitPos().z if hit.hasHit() else SEA_LEVEL


def interpolate(previous: Snapshot, current: Snapshot, alpha: float):
    if previous.origin_y != current.origin_y:
        previous = shift_snapshot(previous, current.origin_y)

    def angle(a, b):
        return a + ((b - a + 180) % 360 - 180) * alpha

    def vector(a, b):
        return tuple(x + (y - x) * alpha for x, y in zip(a, b))

    def orientation(a, b):
        sign = 1 if sum(x * y for x, y in zip(a, b)) >= 0 else -1
        value = vector(a, tuple(sign * x for x in b))
        length = math.sqrt(sum(x * x for x in value))
        return tuple(x / length for x in value)

    def car(a, b):
        if a.generation != b.generation or a.active != b.active:
            return b
        return CarState(
            vector(a.position, b.position),
            angle(a.heading, b.heading),
            a.speed + (b.speed - a.speed) * alpha,
            angle(a.pitch, b.pitch),
            angle(a.roll, b.roll),
            tuple(
                WheelState(
                    vector(x.position, y.position), orientation(x.orientation, y.orientation)
                )
                for x, y in zip(a.wheels, b.wheels)
            ),
            b.surface,
            a.steering + (b.steering - a.steering) * alpha,
            a.throttle + (b.throttle - a.throttle) * alpha,
            a.brake + (b.brake - a.brake) * alpha,
            a.rpm + (b.rpm - a.rpm) * alpha,
            b.gear,
            a.acceleration + (b.acceleration - a.acceleration) * alpha,
            a.lateral_acceleration + (b.lateral_acceleration - a.lateral_acceleration) * alpha,
            b.dynamics,
            b.active,
            b.generation,
            b.signal,
            vector(a.velocity, b.velocity) if a.velocity and b.velocity else b.velocity,
            b.hazards,
            b.wheel_contacts,
            b.contact_tick,
            b.wheel_dynamics,
            brake_states=b.brake_states,
            abs_enabled=b.abs_enabled,
            tcs_enabled=b.tcs_enabled,
            traction_state=b.traction_state,
            esc_enabled=b.esc_enabled,
            stability_state=b.stability_state,
            orientation=orientation(a.orientation, b.orientation),
        )

    return replace(
        current,
        player=car(previous.player, current.player),
        traffic=tuple(car(a, b) for a, b in zip(previous.traffic, current.traffic)),
    )


def shift_snapshot(state, origin):
    offset = state.origin_y - origin

    def shift(car):
        x, y, z = car.position
        return replace(
            car,
            position=(x, y + offset, z),
            wheels=tuple(
                replace(w, position=(w.position[0], w.position[1] + offset, w.position[2]))
                for w in car.wheels
            ),
            wheel_contacts=shift_contacts(car.wheel_contacts, -offset),
        )

    return replace(
        state, player=shift(state.player), traffic=tuple(map(shift, state.traffic)), origin_y=origin
    )
