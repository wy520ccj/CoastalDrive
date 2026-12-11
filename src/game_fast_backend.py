"""纯 C++20 高速游戏物理后端适配层（用于 UE5 新版游戏，彻底替代旧 Bullet 求解器）。

提供与 src/simulation.py::Simulation 同接口的 FastGameSimulation：
1. 复用 native/fast_solver 的 34 状态独立簧下四轮隐式求解器、Pacejka 5.2 / 刷子胎、ABS/TCS/ESC、动力总成与自动换挡；
2. 覆盖全部 8 张 UE5 地图的解析 3D 样条道路接触（Straight / HighwayCurve / CareerCourse / CoastalLoop）；
3. 内置 6-DOF 车身-护栏连续碰撞与刮擦脉冲、纯 C++20 多车道 AI 交通车流与车-车 SAT 碰撞；
4. 单拍约 0.08–0.18 ms，零 Bullet / Panda3D 物理开销，直接输出标准 Snapshot 供 Session / Soundscape / UE5 使用。
"""

from __future__ import annotations

import ctypes
import math
import sys
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

from career_courses import COURSES, CareerCourse
from coastal_map import MAP_POINTS as COASTAL_MAP_POINTS
from coastal_map import RAIL_OFFSET as COASTAL_RAIL_OFFSET
from coastal_map import ROAD_WIDTH as COASTAL_ROAD_WIDTH
from coastal_map import SHOULDER_WIDTH as COASTAL_SHOULDER_WIDTH
from driver_assist import GAME_INPUT, DriverAssist
from flagship_roads import FLAGSHIP_ROAD_BUILDERS, get_flagship_road
from impact_events import ContactState, ImpactEvent, new_contact_epoch
from powertrain import PowertrainState
from simulation import Snapshot, SolverDiagnostics
from traffic import Road
from vehicle_brakes import BrakeState
from vehicle_config import CAR, design_spawn
from vehicle_dynamics import DynamicsState
from vehicle_stability import StabilityState
from vehicle_state import (
    FIXED_DT,
    CarState,
    Control,
    VehicleCommand,
    WheelContactState,
    WheelDynamicsState,
    WheelState,
)
from vehicle_traction import TractionState

_NATIVE_DIR = Path(__file__).resolve().parents[1] / "native" / "fast_solver"
_GAME_LIB: ctypes.CDLL | None = None

MAX_GAME_TRAFFIC = 24
MAX_GAME_IMPACTS = 4
MAX_STATIC_OBSTACLES = 64
MAX_SURFACE_ZONES = 16
MAX_ACTOR_TRIGGERS = 16
MAX_CROSSING_ACTORS = 8
MAX_AI_RACERS = 6
RL_OBS_DIM = 44

ROAD_STRAIGHT = 0
ROAD_HIGHWAY_CURVE = 1
ROAD_POLYLINE_OPEN = 2
ROAD_POLYLINE_CLOSED = 3


def _load_fast_solver():
    native_str = str(_NATIVE_DIR)
    if native_str not in sys.path:
        sys.path.insert(0, native_str)
    import fast_solver as fs

    return fs


class GameRoadPoint(ctypes.Structure):
    _fields_ = [
        ("x", ctypes.c_double),
        ("y", ctypes.c_double),
        ("z", ctypes.c_double),
        ("heading", ctypes.c_double),
        ("grade", ctypes.c_double),
    ]


class GameRoadDesc(ctypes.Structure):
    _fields_ = [
        ("kind", ctypes.c_int),
        ("seed", ctypes.c_int),
        ("hills", ctypes.c_int),
        ("point_count", ctypes.c_int),
        ("points", ctypes.POINTER(GameRoadPoint)),
        ("asphalt_half_width", ctypes.c_double),
        ("shoulder_half_width", ctypes.c_double),
        ("rail_half_width", ctypes.c_double),
    ]


class GameWorldConfig(ctypes.Structure):
    _fields_ = [
        ("spawn_x", ctypes.c_double),
        ("spawn_y", ctypes.c_double),
        ("spawn_z", ctypes.c_double),
        ("spawn_heading_deg", ctypes.c_double),
        ("spawn_pitch_deg", ctypes.c_double),
        ("asphalt_mu", ctypes.c_double),
        ("grass_mu", ctypes.c_double),
        ("grass_rolling_scale", ctypes.c_double),
        ("body_half_width", ctypes.c_double),
        ("body_half_length", ctypes.c_double),
        ("body_height", ctypes.c_double),
        ("abs_enabled", ctypes.c_int),
        ("tcs_enabled", ctypes.c_int),
        ("esc_enabled", ctypes.c_int),
        ("traffic_count", ctypes.c_int),
        ("traffic_span", ctypes.c_double),
        ("traffic_seed", ctypes.c_int),
        ("settle_on_create", ctypes.c_int),
    ]


class GameStaticObstacle(ctypes.Structure):
    _fields_ = [
        ("x", ctypes.c_double),
        ("y", ctypes.c_double),
        ("heading_deg", ctypes.c_double),
        ("half_width", ctypes.c_double),
        ("half_length", ctypes.c_double),
        ("height", ctypes.c_double),
        ("kind", ctypes.c_int),
        ("collidable", ctypes.c_int),
    ]


class GameSurfaceZone(ctypes.Structure):
    _fields_ = [
        ("s_start", ctypes.c_double),
        ("s_end", ctypes.c_double),
        ("lat_min", ctypes.c_double),
        ("lat_max", ctypes.c_double),
        ("mu", ctypes.c_double),
        ("kind", ctypes.c_int),
        ("value", ctypes.c_double),
    ]


class GameActorTrigger(ctypes.Structure):
    _fields_ = [
        ("actor_slot", ctypes.c_int),
        ("trigger_kind", ctypes.c_int),
        ("trigger_value", ctypes.c_double),
        ("action_kind", ctypes.c_int),
        ("action_param", ctypes.c_double),
        ("duration_s", ctypes.c_double),
    ]


class GameCrossingActor(ctypes.Structure):
    _fields_ = [
        ("s_station", ctypes.c_double),
        ("d_start", ctypes.c_double),
        ("d_end", ctypes.c_double),
        ("trigger_ego_s", ctypes.c_double),
        ("cross_speed_mps", ctypes.c_double),
        ("half_width", ctypes.c_double),
        ("half_length", ctypes.c_double),
        ("height", ctypes.c_double),
        ("kind", ctypes.c_int),
        ("collidable", ctypes.c_int),
    ]


class GameCrossingState(ctypes.Structure):
    _fields_ = [
        ("active", ctypes.c_int),
        ("triggered", ctypes.c_int),
        ("kind", ctypes.c_int),
        ("x", ctypes.c_double),
        ("y", ctypes.c_double),
        ("z", ctypes.c_double),
        ("vx", ctypes.c_double),
        ("vy", ctypes.c_double),
        ("heading_deg", ctypes.c_double),
        ("s", ctypes.c_double),
        ("d", ctypes.c_double),
        ("half_width", ctypes.c_double),
        ("half_length", ctypes.c_double),
        ("height", ctypes.c_double),
    ]


class GameAiRacerSpawn(ctypes.Structure):
    _fields_ = [
        ("s", ctypes.c_double),
        ("lateral", ctypes.c_double),
        ("speed", ctypes.c_double),
        ("active", ctypes.c_int),
    ]


class GameAiRacerControl(ctypes.Structure):
    _fields_ = [
        ("steering", ctypes.c_double),
        ("throttle", ctypes.c_double),
        ("brake", ctypes.c_double),
    ]


class GameAiRacerState(ctypes.Structure):
    _fields_ = [
        ("active", ctypes.c_int),
        ("braking", ctypes.c_int),
        ("on_asphalt", ctypes.c_int),
        ("collisions", ctypes.c_int),
        ("x", ctypes.c_double),
        ("y", ctypes.c_double),
        ("z", ctypes.c_double),
        ("heading", ctypes.c_double),
        ("pitch", ctypes.c_double),
        ("roll", ctypes.c_double),
        ("speed", ctypes.c_double),
        ("accel", ctypes.c_double),
        ("lateral_accel", ctypes.c_double),
        ("yaw_rate", ctypes.c_double),
        ("sideslip", ctypes.c_double),
        ("steering", ctypes.c_double),
        ("throttle", ctypes.c_double),
        ("brake", ctypes.c_double),
        ("s", ctypes.c_double),
        ("lateral", ctypes.c_double),
        ("grade", ctypes.c_double),
    ]


class GameImpactInfo(ctypes.Structure):
    _fields_ = [
        ("material", ctypes.c_int),
        ("side", ctypes.c_int),
        ("source_id", ctypes.c_int),
        ("speed", ctypes.c_double),
        ("normal_impulse", ctypes.c_double),
        ("tangent_speed", ctypes.c_double),
    ]


class GameTrafficSnapshot(ctypes.Structure):
    _fields_ = [
        ("active", ctypes.c_int),
        ("generation", ctypes.c_int),
        ("signal", ctypes.c_int),
        ("hazards", ctypes.c_int),
        ("lane", ctypes.c_int),
        ("braking", ctypes.c_int),
        ("x", ctypes.c_double),
        ("y", ctypes.c_double),
        ("z", ctypes.c_double),
        ("heading", ctypes.c_double),
        ("pitch", ctypes.c_double),
        ("roll", ctypes.c_double),
        ("speed", ctypes.c_double),
        ("s", ctypes.c_double),
        ("lateral", ctypes.c_double),
    ]


class GameSnapshotStruct(ctypes.Structure):
    _fields_ = [
        ("tick", ctypes.c_int),
        ("collisions", ctypes.c_int),
        ("impact_count", ctypes.c_int),
        ("traffic_count", ctypes.c_int),
        ("time", ctypes.c_double),
        ("origin_y", ctypes.c_double),
        ("ref_position", ctypes.c_double * 3),
        ("ref_quaternion", ctypes.c_double * 4),
        ("velocity", ctypes.c_double * 3),
        ("angular_velocity", ctypes.c_double * 3),
        ("heading", ctypes.c_double),
        ("pitch", ctypes.c_double),
        ("roll", ctypes.c_double),
        ("speed", ctypes.c_double),
        ("acceleration", ctypes.c_double),
        ("lateral_acceleration", ctypes.c_double),
        ("yaw_rate", ctypes.c_double),
        ("sideslip", ctypes.c_double),
        ("steering", ctypes.c_double),
        ("throttle", ctypes.c_double),
        ("brake", ctypes.c_double),
        ("rpm", ctypes.c_double),
        ("engine_throttle", ctypes.c_double),
        ("clutch", ctypes.c_double),
        ("engine_omega", ctypes.c_double),
        ("shaft_omega", ctypes.c_double),
        ("gear", ctypes.c_int),
        ("on_asphalt", ctypes.c_int),
        ("abs_active", ctypes.c_int),
        ("tcs_active", ctypes.c_int),
        ("esc_active", ctypes.c_int),
        ("traction_limited", ctypes.c_int),
        ("aero_drag", ctypes.c_double),
        ("rolling_drag", ctypes.c_double),
        ("front_load", ctypes.c_double),
        ("rear_load", ctypes.c_double),
        ("road_s", ctypes.c_double),
        ("road_lateral", ctypes.c_double),
        ("road_grade", ctypes.c_double),
        ("wheel_pos", (ctypes.c_double * 3) * 4),
        ("wheel_steering", ctypes.c_double * 4),
        ("wheel_rotation", ctypes.c_double * 4),
        ("wheel_omega", ctypes.c_double * 4),
        ("wheel_vx", ctypes.c_double * 4),
        ("wheel_vy", ctypes.c_double * 4),
        ("wheel_fx", ctypes.c_double * 4),
        ("wheel_fy", ctypes.c_double * 4),
        ("wheel_normal_load", ctypes.c_double * 4),
        ("wheel_compression", ctypes.c_double * 4),
        ("wheel_kappa", ctypes.c_double * 4),
        ("wheel_alpha", ctypes.c_double * 4),
        ("wheel_in_contact", ctypes.c_double * 4),
        ("wheel_asphalt", ctypes.c_double * 4),
        ("wheel_brake_pressure", ctypes.c_double * 4),
        ("wheel_abs_active", ctypes.c_double * 4),
        ("impacts", GameImpactInfo * MAX_GAME_IMPACTS),
        ("traffic", GameTrafficSnapshot * MAX_GAME_TRAFFIC),
        ("solver_substep_count", ctypes.c_int),
        ("solver_fail_count", ctypes.c_int),
        ("half_step_retry_count", ctypes.c_int),
        ("emergency_damped_count", ctypes.c_int),
        ("last_solver_status", ctypes.c_int),
        ("wheel_contact_point", (ctypes.c_double * 3) * 4),
        ("wheel_contact_normal", (ctypes.c_double * 3) * 4),
        ("wheel_suspension_force", ctypes.c_double * 4),
        ("grade_force", ctypes.c_double),
        ("engine_torque", ctypes.c_double),
        ("clutch_torque", ctypes.c_double),
        ("drive_torque", ctypes.c_double),
        ("shift_phase", ctypes.c_int),
    ]


def _game_library() -> ctypes.CDLL:
    global _GAME_LIB
    if _GAME_LIB is not None:
        return _GAME_LIB
    dll_path = _NATIVE_DIR / "fast_game_engine.dll"
    if not dll_path.is_file():
        raise FileNotFoundError(f"缺少纯 C++20 游戏物理库：{dll_path}")
    fs = _load_fast_solver()
    lib = ctypes.CDLL(str(dll_path))
    lib.fast_game_create.argtypes = [
        ctypes.POINTER(fs.VehicleParams),
        ctypes.POINTER(GameRoadDesc),
        ctypes.POINTER(GameWorldConfig),
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(GameSnapshotStruct),
    ]
    lib.fast_game_create.restype = ctypes.c_int

    lib.fast_game_step.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(fs.SessionCommand),
        ctypes.POINTER(GameSnapshotStruct),
    ]
    lib.fast_game_step.restype = ctypes.c_int

    lib.fast_game_snapshot.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(GameSnapshotStruct),
    ]
    lib.fast_game_snapshot.restype = ctypes.c_int

    try:
        snapshot_v2 = lib.fast_game_snapshot_v2
        recover_player = lib.fast_game_recover_player
    except AttributeError as error:
        raise OSError("游戏物理 DLL 的接口版本过旧，请重新编译") from error
    snapshot_v2.argtypes = lib.fast_game_snapshot.argtypes
    snapshot_v2.restype = ctypes.c_int

    lib.fast_game_reset.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(GameWorldConfig),
        ctypes.POINTER(GameSnapshotStruct),
    ]
    lib.fast_game_reset.restype = ctypes.c_int

    recover_player.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(GameWorldConfig),
        ctypes.c_int,
        ctypes.POINTER(GameSnapshotStruct),
    ]
    recover_player.restype = ctypes.c_int

    set_scenario = getattr(lib, "fast_game_set_traffic_scenario", None)
    if set_scenario is not None:
        set_scenario.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_double]
        set_scenario.restype = ctypes.c_int

    for fn_name, struct_cls in (
        ("fast_game_set_obstacles", GameStaticObstacle),
        ("fast_game_set_surface_zones", GameSurfaceZone),
        ("fast_game_set_actor_triggers", GameActorTrigger),
        ("fast_game_set_crossing_actors", GameCrossingActor),
        ("fast_game_get_crossing_actors", GameCrossingState),
        ("fast_game_set_ai_racers", GameAiRacerSpawn),
        ("fast_game_set_ai_racer_controls", GameAiRacerControl),
        ("fast_game_get_ai_racers", GameAiRacerState),
    ):
        fn = getattr(lib, fn_name, None)
        if fn is not None:
            fn.argtypes = [ctypes.c_void_p, ctypes.POINTER(struct_cls), ctypes.c_int]
            fn.restype = ctypes.c_int

    step_batch = getattr(lib, "fast_game_step_batch", None)
    if step_batch is not None:
        step_batch.argtypes = [
            ctypes.c_void_p,
            ctypes.POINTER(fs.SessionCommand),
            ctypes.c_int,
            ctypes.POINTER(GameSnapshotStruct),
            ctypes.POINTER(ctypes.c_float),
        ]
        step_batch.restype = ctypes.c_int

    extract_obs = getattr(lib, "fast_game_extract_obs", None)
    if extract_obs is not None:
        extract_obs.argtypes = [
            ctypes.c_void_p,
            ctypes.POINTER(GameSnapshotStruct),
            ctypes.POINTER(ctypes.c_float),
        ]
        extract_obs.restype = ctypes.c_int

    reset_seed = getattr(lib, "fast_game_reset_seed", None)
    if reset_seed is not None:
        reset_seed.argtypes = [
            ctypes.c_void_p,
            ctypes.c_int,
            ctypes.POINTER(GameWorldConfig),
            ctypes.POINTER(GameSnapshotStruct),
            ctypes.POINTER(ctypes.c_float),
        ]
        reset_seed.restype = ctypes.c_int

    set_profile = getattr(lib, "fast_game_set_road_profile", None)
    if set_profile is not None:
        set_profile.argtypes = [
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_double),
            ctypes.POINTER(ctypes.c_double),
            ctypes.c_int,
        ]
        set_profile.restype = ctypes.c_int

    extract_racer_obs = getattr(lib, "fast_game_extract_racer_obs", None)
    if extract_racer_obs is not None:
        extract_racer_obs.argtypes = [
            ctypes.c_void_p,
            ctypes.c_int,
            ctypes.POINTER(ctypes.c_float),
        ]
        extract_racer_obs.restype = ctypes.c_int

    lib.fast_game_destroy.argtypes = [ctypes.c_void_p]
    lib.fast_game_destroy.restype = None
    _GAME_LIB = lib
    return lib


def fast_game_backend_available() -> bool:
    """当 fast_game_engine.dll 已编译且可加载时返回 True。"""
    if not (_NATIVE_DIR / "fast_game_engine.dll").is_file():
        return False
    try:
        _game_library()
        return True
    except OSError:
        return False


def _quat_mul(a: tuple[float, float, float, float], b: tuple[float, float, float, float]):
    aw, ax, ay, az = a
    bw, bx, by, bz = b
    return (
        aw * bw - ax * bx - ay * by - az * bz,
        aw * bx + ax * bw + ay * bz - az * by,
        aw * by - ax * bz + ay * bw + az * bx,
        aw * bz + ax * by - ay * bx + az * bw,
    )


def _wheel_visual_quat(body_q, steer_deg: float, spin_rad: float):
    half_z = -0.5 * math.radians(steer_deg)
    qz = (math.cos(half_z), 0.0, 0.0, math.sin(half_z))
    half_x = -0.5 * spin_rad
    qx = (math.cos(half_x), math.sin(half_x), 0.0, 0.0)
    return _quat_mul(_quat_mul(body_q, qz), qx)


def _build_road_desc(track: str, road_shape: str, seed: int):
    """把当前赛道/地图转换为 C++20 GameRoadDesc，并返回保活点数组与可选超高/路宽数组。"""
    if road_shape in FLAGSHIP_ROAD_BUILDERS:
        flagship = get_flagship_road(road_shape)
        assert flagship is not None
        n = len(flagship.points)
        pts = (GameRoadPoint * n)(
            *(GameRoadPoint(p.x, p.y, p.z, p.heading, p.grade) for p in flagship.points)
        )
        banks = (ctypes.c_double * n)(*(p.bank_deg for p in flagship.points))
        widths = (ctypes.c_double * n)(*(p.half_width for p in flagship.points))
        desc = GameRoadDesc(
            kind=ROAD_POLYLINE_CLOSED,
            seed=seed,
            hills=0,
            point_count=n,
            points=pts,
            asphalt_half_width=flagship.asphalt_half_width,
            shoulder_half_width=flagship.shoulder_half_width,
            rail_half_width=flagship.rail_half_width,
        )
        return desc, pts, (banks, widths, n)

    if track == "coastal":
        pts = (GameRoadPoint * len(COASTAL_MAP_POINTS))(
            *(GameRoadPoint(p.x, p.y, p.z, p.heading, p.grade) for p in COASTAL_MAP_POINTS)
        )
        desc = GameRoadDesc(
            kind=ROAD_POLYLINE_CLOSED,
            seed=seed,
            hills=0,
            point_count=len(COASTAL_MAP_POINTS),
            points=pts,
            asphalt_half_width=COASTAL_ROAD_WIDTH * 0.5,
            shoulder_half_width=COASTAL_SHOULDER_WIDTH * 0.5,
            rail_half_width=COASTAL_RAIL_OFFSET - 0.12,
        )
        return desc, pts, None

    if road_shape in COURSES:
        course = CareerCourse(road_shape, seed)
        pts = (GameRoadPoint * len(course.points))(
            *(GameRoadPoint(p.x, p.y, p.z, p.heading, p.grade) for p in course.points)
        )
        desc = GameRoadDesc(
            kind=ROAD_POLYLINE_OPEN,
            seed=seed,
            hills=0,
            point_count=len(course.points),
            points=pts,
            asphalt_half_width=6.75,
            shoulder_half_width=8.50,
            rail_half_width=7.88,
        )
        return desc, pts, None

    if road_shape in ("curves", "hills"):
        desc = GameRoadDesc(
            kind=ROAD_HIGHWAY_CURVE,
            seed=seed,
            hills=1 if road_shape == "hills" else 0,
            point_count=0,
            points=None,
            asphalt_half_width=6.75,
            shoulder_half_width=8.50,
            rail_half_width=7.88,
        )
        return desc, None, None

    # Straight endless / highway / test fallback
    desc = GameRoadDesc(
        kind=ROAD_STRAIGHT,
        seed=seed,
        hills=0,
        point_count=0,
        points=None,
        asphalt_half_width=6.75,
        shoulder_half_width=8.50,
        rail_half_width=7.88,
    )
    return desc, None, None


def _prepare_solver_config(config):
    """将任意车库/改装配置规范化为 34 状态 C++20 求解器所需的完整 VehicleConfig。"""
    if config.unsprung_enabled and config.angular_damping == 0.0 and config.body_inertia is not None:
        return config
    inertia = config.body_inertia
    if inertia is None:
        w = 2.0 * float(getattr(config, "collision_half_width", 0.92))
        length = 2.0 * float(getattr(config, "collision_half_length", 2.15))
        h = max(0.7, float(getattr(config, "center_of_mass_height", 0.55)) * 1.4)
        m = float(config.mass)
        inertia = (
            m * (length * length + h * h) / 12.0,
            m * (w * w + h * h) / 12.0,
            m * (w * w + length * length) / 12.0,
        )
    return replace(
        config,
        unsprung_enabled=True,
        angular_damping=0.0,
        body_inertia=inertia,
        suspension_si_enabled=True,
        suspension_coupled_enabled=True,
        finite_drivetrain=True,
        input_shaft_enabled=True,
        tire_compliance=True,
        wheel_rotor_transport=True,
    )


class FastGameSimulation:
    """120 Hz 纯 C++20 游戏世界权威物理引擎（无缝替代旧 Bullet Simulation）。"""

    def __init__(
        self,
        seed: int = 0,
        *,
        track: str = "coastal",
        wind: tuple[float, float, float] = (0.0, 0.0, 0.0),
        traffic_count: int | None = None,
        road_shape: str = "straight",
        traffic_span: float = 540.0,
        config=CAR,
        input_config=GAME_INPUT,
        traffic_input_config=GAME_INPUT,
        physics_workers: int = 0,
        controller_profile: dict | None = None,
        asphalt_mu: float = 1.0,
        traffic_scenario: int = 0,
        traffic_intensity: float = 0.0,
        road_seed: int | None = None,
        build_initial_snapshot: bool = True,
    ) -> None:
        from vehicle_workspace import validate_controller_profile

        self._fs = _load_fast_solver()
        self._lib = _game_library()
        self.config = config
        self._solver_config = _prepare_solver_config(config)
        self.input_config = input_config
        self.traffic_input_config = traffic_input_config
        self.controller_profile = validate_controller_profile(controller_profile)
        self._chassis_controller = None
        self._chassis_handles_coasting = False
        self._coord_wheel_abs: tuple[bool, bool, bool, bool] = (False, False, False, False)
        self._coord_dyc_active: bool = False
        self.last_vehicle_command: VehicleCommand = VehicleCommand()
        self.wind = wind
        self.asphalt_mu = max(0.25, min(1.3, float(asphalt_mu)))
        self._surface_grip_zones: tuple[tuple[float, float, float, float, float], ...] = ()
        self.traffic_scenario = int(traffic_scenario)
        self.traffic_intensity = max(0.0, min(1.0, float(traffic_intensity)))
        self.track = track
        self.road_shape = road_shape
        self.road_seed: int | None = None if road_seed is None else int(road_seed)
        self.start_s = 0.0
        self.traffic_span = float(traffic_span)
        self.traffic_count = (
            (12 if track == "endless" else 8 if track == "highway" else 0)
            if traffic_count is None
            else int(traffic_count)
        )
        self.closed = False
        self.stream = None
        self.origin_y = 0.0
        self.contact_epoch = 0
        self.collision_count = 0
        self.player_collisions = 0
        self._handle = ctypes.c_void_p()
        self._raw = GameSnapshotStruct()
        self._c_cmd = self._fs.SessionCommand()
        self._rest_len = float(getattr(config, "suspension_rest_length", 0.35))
        self._com_h = float(config.center_of_mass_height)
        self._gear_ratios = tuple(float(r) * float(config.final_drive) for r in config.gear_ratios)
        self._rev_ratio = -float(config.reverse_gear_ratio) * float(config.final_drive)
        self._clutch_cap = float(config.clutch_capacity)
        self._abs_on = bool(config.braking.abs_enabled)
        self._tcs_on = bool(config.traction.tcs_enabled)
        self._esc_on = bool(config.stability.esc_enabled)
        self._road_pts_keepalive = None
        self._vehicle_params = None
        self._created_wind: tuple[float, float, float] | None = None
        self._created_road_shape: str | None = None
        self._created_start_s: float = 0.0
        self._created_controller_profile = None
        self._batch_cmds_cap = 8
        self._batch_cmds = (self._fs.SessionCommand * self._batch_cmds_cap)()
        self._obs_buf = None
        self._obs_ptr = None
        self._skip_snapshot_on_reset = not build_initial_snapshot
        self._assist = DriverAssist(self.config, self.input_config)
        self._cached_snapshot: Snapshot | None = None
        self._pending_events: tuple[str, ...] = ()
        self.player = SimpleNamespace(
            powertrain=SimpleNamespace(
                fuel=SimpleNamespace(samples=None, consumed_litres=0.0, distance_m=0.0)
            )
        )
        self.reset(seed)
        self._skip_snapshot_on_reset = False

    def _destroy_handle(self) -> None:
        if self._handle.value:
            self._lib.fast_game_destroy(self._handle)
            self._handle = ctypes.c_void_p()

    def _spawn_pose(self) -> tuple[float, float, float, float, float]:
        if self.road_shape in FLAGSHIP_ROAD_BUILDERS and self.road.curve is not None:
            p = (
                self.road.sample(max(0.0, float(self.start_s)), 1)
                if len(self.road.lanes) >= 3
                else self.road.sample_lateral(max(0.0, float(self.start_s)), 0.0)
            )
            sp = design_spawn((p.x, p.y, p.z + 0.55), self.config, p.heading, p.grade)
            return float(sp[0]), float(sp[1]), float(sp[2]), float(p.heading), float(p.grade)
        if self.track == "coastal":
            p = COASTAL_MAP_POINTS[0]
            sp = design_spawn((p.x, p.y, p.z + 0.55), self.config, p.heading, p.grade)
            return float(sp[0]), float(sp[1]), float(sp[2]), float(p.heading), float(p.grade)
        if self.road.curve is not None:
            p = self.road.sample(8.0, 1)
            sp = design_spawn((p.x, p.y, p.z + 0.55), self.config, p.heading, p.grade)
            return float(sp[0]), float(sp[1]), float(sp[2]), float(p.heading), float(p.grade)
        sp = design_spawn((0.0, 8.0, 0.55), self.config, 0.0, 0.0)
        return float(sp[0]), float(sp[1]), float(sp[2]), 0.0, 0.0

    def set_controller_profile(self, profile: dict | None) -> None:
        from vehicle_workspace import validate_controller_profile

        profile = validate_controller_profile(profile)
        if profile != self.controller_profile:
            self.controller_profile = profile
            self.reset(self.seed)

    def _make_world_config(self, spawn_pose=None, *, settle: bool = True) -> GameWorldConfig:
        sx, sy, sz, sh, sp = self._spawn_pose() if spawn_pose is None else spawn_pose
        cfg = self.config
        half_w = float(getattr(cfg, "collision_half_width", 0.92))
        half_l = float(getattr(cfg, "collision_half_length", 2.15))
        body_h = max(1.0, float(getattr(cfg, "center_of_mass_height", 0.55)) * 2.1)
        from chassis_registry import is_external_chassis_mode

        external = self.controller_profile is not None and is_external_chassis_mode(self.controller_profile["mode"])
        return GameWorldConfig(
            spawn_x=sx,
            spawn_y=sy,
            spawn_z=sz,
            spawn_heading_deg=sh,
            spawn_pitch_deg=sp,
            asphalt_mu=float(self.asphalt_mu),
            grass_mu=min(0.65, 0.65 * float(self.asphalt_mu)),
            grass_rolling_scale=3.0,
            body_half_width=half_w,
            body_half_length=half_l,
            body_height=body_h,
            abs_enabled=int(cfg.braking.abs_enabled and not external),
            tcs_enabled=1 if cfg.traction.tcs_enabled else 0,
            esc_enabled=int(cfg.stability.esc_enabled and not external),
            traffic_count=max(0, min(MAX_GAME_TRAFFIC, int(self.traffic_count))),
            traffic_span=float(self.traffic_span),
            traffic_seed=int(self.seed) + 1337,
            settle_on_create=1 if settle else 0,
        )

    def _ensure_obs_buf(self):
        if self._obs_buf is None:
            import numpy as np

            self._obs_buf = np.zeros(RL_OBS_DIM, dtype=np.float32)
            self._obs_ptr = self._obs_buf.ctypes.data_as(ctypes.POINTER(ctypes.c_float))
        return self._obs_buf, self._obs_ptr

    def reset(self, seed: int = 0, *, build_snapshot: bool = True, extract_obs: bool = False):
        if self.closed:
            raise RuntimeError("Simulation is closed")
        build_snapshot = build_snapshot and (not self._skip_snapshot_on_reset)
        self._pending_events = ()
        self.last_vehicle_command = VehicleCommand()
        self.seed = int(seed)
        eff_road_seed = self.seed if self.road_seed is None else self.road_seed
        self.origin_y = 0.0
        self.contact_epoch = new_contact_epoch()
        self.collision_count = 0
        self.player_collisions = 0
        self._assist = DriverAssist(self.config, self.input_config)

        reset_seed_fn = getattr(self._lib, "fast_game_reset_seed", None)
        can_reuse = (
            bool(self._handle.value)
            and reset_seed_fn is not None
            and self._created_wind == self.wind
            and self._created_road_shape == self.road_shape
            and self._created_start_s == float(self.start_s)
            and self._chassis_controller is None
            and self._created_controller_profile == self.controller_profile
        )
        if can_reuse:
            # 复用已有 C++20 世界与稳态落车缓存，避免销毁重建与 180 拍重复落车
            if self.road.curve is not None and hasattr(self.road.curve, "reset_seed"):
                self.road.curve.reset_seed(eff_road_seed)
            self.road.seed = eff_road_seed
            world_cfg = self._make_world_config(settle=True)
            obs_buf, obs_ptr = self._ensure_obs_buf() if extract_obs else (None, None)
            rc = reset_seed_fn(
                self._handle,
                int(eff_road_seed),
                ctypes.byref(world_cfg),
                ctypes.byref(self._raw),
                obs_ptr,
            )
            if rc != 0:
                raise RuntimeError(f"C++20 游戏物理快速重置失败 (rc={rc})")
            if self.traffic_scenario != 0 and hasattr(self._lib, "fast_game_set_traffic_scenario"):
                self._lib.fast_game_set_traffic_scenario(
                    self._handle, int(self.traffic_scenario), float(self.traffic_intensity)
                )
            self._cached_snapshot = self._convert_snapshot(self._raw) if build_snapshot else None
            self._reset_chassis_controller()
            return obs_buf.copy() if obs_buf is not None else None

        self._destroy_handle()
        self.road = Road(self.track, seed=eff_road_seed, shape=self.road_shape)
        self._surface_grip_zones = ()
        self._vehicle_params = self._fs.extract_vehicle_params(self._solver_config)
        self._vehicle_params.wind[:] = self.wind
        self._created_wind = self.wind
        self._created_road_shape = self.road_shape
        self._created_start_s = float(self.start_s)
        self._created_controller_profile = self.controller_profile
        road_desc, pts_keepalive, profile_keepalive = _build_road_desc(self.track, self.road_shape, eff_road_seed)
        self._road_pts_keepalive = (pts_keepalive, profile_keepalive)
        has_profile = profile_keepalive is not None and hasattr(self._lib, "fast_game_set_road_profile")
        world_cfg = self._make_world_config(settle=not has_profile)

        handle = ctypes.c_void_p()
        rc = self._lib.fast_game_create(
            ctypes.byref(self._vehicle_params),
            ctypes.byref(road_desc),
            ctypes.byref(world_cfg),
            ctypes.byref(handle),
            None,
        )
        if rc != 0 or not handle.value:
            raise RuntimeError(f"C++20 游戏物理初始化失败 (rc={rc}, track={self.track}, shape={self.road_shape})")
        self._handle = handle
        if has_profile:
            banks, widths, pcount = profile_keepalive
            self._lib.fast_game_set_road_profile(self._handle, banks, widths, pcount)
            settled_cfg = self._make_world_config(settle=True)
            rc_rst = self._lib.fast_game_reset(self._handle, ctypes.byref(settled_cfg), None)
            if rc_rst != 0:
                self._destroy_handle()
                raise RuntimeError(f"C++20 旗舰道路超高落车失败 (rc={rc_rst})")
        if self.traffic_scenario != 0 and hasattr(self._lib, "fast_game_set_traffic_scenario"):
            self._lib.fast_game_set_traffic_scenario(
                self._handle, int(self.traffic_scenario), float(self.traffic_intensity)
            )
        try:
            self._read_native_snapshot()
        except RuntimeError:
            self._destroy_handle()
            raise
        self._cached_snapshot = self._convert_snapshot(self._raw) if build_snapshot else None
        self._reset_chassis_controller()
        if extract_obs:
            extract_fn = getattr(self._lib, "fast_game_extract_obs", None)
            if extract_fn is not None:
                obs_buf, obs_ptr = self._ensure_obs_buf()
                if extract_fn(self._handle, ctypes.byref(self._raw), obs_ptr) == 0:
                    return obs_buf.copy()
        return None

    def _reset_chassis_controller(self) -> None:
        self._chassis_ekf = None
        self._chassis_estimator = None
        self._chassis_sensor = None
        self._coast_beta = None
        self._coast_yaw_int = 0.0
        self._coord_wheel_abs = (False, False, False, False)
        self._coord_dyc_active = False
        self._coord_braking = False
        from chassis_registry import (
            build_chassis_controller,
            get_chassis_spec,
            is_external_chassis_mode,
        )

        self._chassis_handles_coasting = False
        profile = self.controller_profile
        if profile is None or not is_external_chassis_mode(profile["mode"]):
            self._chassis_controller = None
            return
        spec = get_chassis_spec(profile["mode"], include_incompatible=True)
        if spec is None or not spec.compatible:
            raise ValueError(
                f"底盘控制器不可用：{profile['mode']}" if spec is None else f"{spec.name}：{spec.incompatible_reason}"
            )
        controller = build_chassis_controller(
            spec.id,
            version=profile.get("version", spec.default_version),
            feedback_source=profile.get("feedback", spec.default_feedback),
            allow_coasting_tv=True,
            spec=spec,
        )
        self._chassis_handles_coasting = bool(spec.handles_coasting)
        options_stub = SimpleNamespace(
            friction=float(self.config.road_friction),
            right_friction=float(self.config.road_friction),
            abs_enabled=True,
            esc_enabled=True,
            maneuver="manual",
        )
        initial = self.snapshot()
        feedback = profile["feedback"]
        if feedback == "sensor_ekf":
            from chassis_observer import ChassisObserver

            self._chassis_ekf = ChassisObserver(initial, self.config, seed=self.seed + 100)
            controller.set_estimate(self._chassis_ekf.observe(initial))
        elif feedback == "observer":
            from lab_state_estimator import (
                AutomotiveSensorModel,
                LabEstimatorParams,
                LabStateEstimator,
            )

            nominal = replace(self.config, tire_model="isotropic_circle")
            self._chassis_sensor = AutomotiveSensorModel(nominal, seed=self.seed + 42)
            self._chassis_estimator = LabStateEstimator(nominal, params=LabEstimatorParams(mu_init=nominal.road_friction))
            car = initial.player
            omegas = tuple(w.relative_omega for w in car.wheel_dynamics)
            self._chassis_sensor.reset(omegas)
            self._chassis_estimator.reset(
                u0_mps=car.speed,
                v0_mps=-abs(car.speed) * math.tan(math.radians(car.dynamics.sideslip)),
                r0_radps=car.dynamics.yaw_rate,
                initial_omegas=omegas,
            )
            measurement = self._chassis_sensor.sample_snapshot(initial, (0.0,) * 4, FIXED_DT)
            controller.set_estimate(self._chassis_estimator.step(measurement, FIXED_DT))
        controller.reset(self.config, options_stub, initial)
        self._chassis_controller = controller

    def _coasting_yaw_control(self, snapshot, command, estimate, dt):
        """借用课程控制器的目标力矩与轮胎约束，允许无踏板时产生差动制动。"""
        from chassis_controllers import (
            allocate_coordinated_d,
            compute_2dof_reference,
            compute_dyc_desired_moment,
            extract_controller_input,
            wheel_brake_capacities,
            wheel_yaw_lever_arms_iso,
        )

        controller = self._chassis_controller
        params = controller.params
        inp = extract_controller_input(
            snapshot, self.config, feedback_source=controller.feedback_source, estimate=estimate,
        )
        target, _, _ = compute_2dof_reference(inp, self.config, params)
        previous_beta = inp.beta_rad if self._coast_beta is None else self._coast_beta
        moment, yaw_error, _, self._coast_yaw_int = compute_dyc_desired_moment(
            inp, target, self._coast_yaw_int, previous_beta, dt, params,
        )
        self._coast_beta = inp.beta_rad
        # 实际横摆跟随参考值时不因过弯本身加刹车。
        if abs(moment) < 1e-6:
            if any(self._coord_wheel_abs):
                controller.abs_limiter.reset()
            self._coord_wheel_abs = (False, False, False, False)
            self._coord_dyc_active = False
            return command
        caps = wheel_brake_capacities(self.config)
        arms = wheel_yaw_lever_arms_iso(self.config, inp.wheel_steer_rad)
        mu = inp.wheel_mu if inp.wheel_mu is not None else inp.mu_est
        pressure_limits, abs_act, _ = controller.abs_limiter.step(inp.wheel_kappa, inp.speed_mps, mu, dt)
        alloc = allocate_coordinated_d(
            command.brake, moment, inp, self.config, caps, arms, pressure_limits,
            params, yaw_err_radps=yaw_error,
        )
        brakes = alloc["pressures"]
        self._coord_wheel_abs = tuple(bool(flag) for flag in abs_act)
        self._coord_dyc_active = abs(float(alloc.get("mz_alloc_delta_nm", 0.0))) > 60.0 or max(brakes) > 0.03
        return replace(command, wheel_brakes=brakes)


    def prepare_physics(self, *, background: bool = False) -> None:
        return None

    def physics_ready(self) -> bool:
        return True

    def settle_initial(self, *, loading_ticks=None) -> int:
        return 0

    def settle_initial_step(self) -> bool:
        return True

    def set_checkpoint_frames_enabled(self, enabled: bool) -> None:
        return None

    def set_static_obstacles(self, items: list[dict] | tuple[dict, ...]) -> None:
        """向 C++20 权威世界注入静态 OBB 障碍物（锥桶/施工护栏/停放车辆），参与真实 2D SAT 碰撞。"""
        if self.closed or not self._handle.value or not hasattr(self._lib, "fast_game_set_obstacles"):
            return
        n = min(len(items), MAX_STATIC_OBSTACLES)
        if n == 0:
            self._lib.fast_game_set_obstacles(self._handle, None, 0)
            return
        arr = (GameStaticObstacle * n)()
        for idx, it in enumerate(items[:n]):
            arr[idx] = GameStaticObstacle(
                x=float(it["x"]),
                y=float(it["y"]),
                heading_deg=float(it.get("heading_deg", 0.0)),
                half_width=float(it.get("half_width", 0.45)),
                half_length=float(it.get("half_length", 0.45)),
                height=float(it.get("height", 1.0)),
                kind=int(it.get("kind", 0)),
                collidable=int(it.get("collidable", 1)),
            )
        rc = self._lib.fast_game_set_obstacles(self._handle, arr, n)
        if rc != 0:
            raise RuntimeError(f"C++20 静态障碍物注入失败 (rc={rc})")

    def set_surface_zones(self, items: list[dict] | tuple[dict, ...]) -> None:
        """向 C++20 权威世界注入空间附着区（对开冰面/局域水洼）、施工封道区与限速区。"""
        if self.closed or not self._handle.value or not hasattr(self._lib, "fast_game_set_surface_zones"):
            return
        n = min(len(items), MAX_SURFACE_ZONES)
        if n == 0:
            rc = self._lib.fast_game_set_surface_zones(self._handle, None, 0)
            if rc != 0:
                raise RuntimeError(f"C++20 空间表面区清除失败 (rc={rc})")
            self._surface_grip_zones = ()
            return
        arr = (GameSurfaceZone * n)()
        for idx, it in enumerate(items[:n]):
            arr[idx] = GameSurfaceZone(
                s_start=float(it["s_start"]),
                s_end=float(it["s_end"]),
                lat_min=float(it["lat_min"]),
                lat_max=float(it["lat_max"]),
                mu=float(it.get("mu", self.asphalt_mu)),
                kind=int(it.get("kind", 0)),
                value=float(it.get("value", 0.0)),
            )
        rc = self._lib.fast_game_set_surface_zones(self._handle, arr, n)
        if rc != 0:
            raise RuntimeError(f"C++20 空间表面区注入失败 (rc={rc})")
        self._surface_grip_zones = tuple(
            (zone.s_start, zone.s_end, zone.lat_min, zone.lat_max, zone.mu) for zone in arr if zone.kind == 0
        )

    def effective_asphalt_mu(self) -> float:
        s, d = self._raw.road_s, self._raw.road_lateral
        for start, end, left, right, mu in self._surface_grip_zones:
            if start <= s <= end and left <= d <= right:
                return max(0.12, min(1.4, mu))
        return self.asphalt_mu

    def set_actor_triggers(self, items: list[dict] | tuple[dict, ...]) -> None:
        """向 C++20 交通系统注入确定性脚本事件触发器（按自车弧长/TTC/时刻触发急刹/加塞/故障/汇入）。"""
        if self.closed or not self._handle.value or not hasattr(self._lib, "fast_game_set_actor_triggers"):
            return
        n = min(len(items), MAX_ACTOR_TRIGGERS)
        if n == 0:
            self._lib.fast_game_set_actor_triggers(self._handle, None, 0)
            return
        arr = (GameActorTrigger * n)()
        for idx, it in enumerate(items[:n]):
            arr[idx] = GameActorTrigger(
                actor_slot=int(it.get("actor_slot", -1)),
                trigger_kind=int(it.get("trigger_kind", 0)),
                trigger_value=float(it.get("trigger_value", 0.0)),
                action_kind=int(it.get("action_kind", 0)),
                action_param=float(it.get("action_param", 0.0)),
                duration_s=float(it.get("duration_s", 2.5)),
            )
        rc = self._lib.fast_game_set_actor_triggers(self._handle, arr, n)
        if rc != 0:
            raise RuntimeError(f"C++20 脚本事件注入失败 (rc={rc})")

    def set_crossing_actors(self, items: list[dict] | tuple[dict, ...]) -> None:
        """向 C++20 权威世界注入横穿目标（行人鬼探头 / 非机动车 / 无保护路口横向车流）。"""
        if self.closed or not self._handle.value or not hasattr(self._lib, "fast_game_set_crossing_actors"):
            return
        n = min(len(items), MAX_CROSSING_ACTORS)
        if n == 0:
            self._lib.fast_game_set_crossing_actors(self._handle, None, 0)
            return
        arr = (GameCrossingActor * n)()
        for idx, it in enumerate(items[:n]):
            arr[idx] = GameCrossingActor(
                s_station=float(it["s_station"]),
                d_start=float(it["d_start"]),
                d_end=float(it["d_end"]),
                trigger_ego_s=float(it.get("trigger_ego_s", 0.0)),
                cross_speed_mps=float(it.get("cross_speed_mps", 2.5)),
                half_width=float(it.get("half_width", 0.40)),
                half_length=float(it.get("half_length", 0.40)),
                height=float(it.get("height", 1.70)),
                kind=int(it.get("kind", 0)),
                collidable=int(it.get("collidable", 1)),
            )
        rc = self._lib.fast_game_set_crossing_actors(self._handle, arr, n)
        if rc != 0:
            raise RuntimeError(f"C++20 横穿目标注入失败 (rc={rc})")

    def get_crossing_actors(self) -> list[GameCrossingState]:
        """读取当前所有横穿目标的 120 Hz 权威世界位置、速度与包围盒。"""
        if self.closed or not self._handle.value or not hasattr(self._lib, "fast_game_get_crossing_actors"):
            return []
        buf = (GameCrossingState * MAX_CROSSING_ACTORS)()
        cnt = int(self._lib.fast_game_get_crossing_actors(self._handle, buf, MAX_CROSSING_ACTORS))
        if cnt <= 0:
            return []
        return [buf[i] for i in range(cnt) if int(buf[i].active)]

    def set_ai_racers(self, spawns: list[dict] | tuple[dict, ...]) -> None:
        """在当前权威物理世界中布置 0..6 辆同世界 AI 参赛车（与玩家和车流真实刚体碰撞）。"""
        if self.closed or not self._handle.value or not hasattr(self._lib, "fast_game_set_ai_racers"):
            return
        n = min(len(spawns), MAX_AI_RACERS)
        if n == 0:
            self._lib.fast_game_set_ai_racers(self._handle, None, 0)
            return
        arr = (GameAiRacerSpawn * n)()
        for idx, it in enumerate(spawns[:n]):
            arr[idx] = GameAiRacerSpawn(
                s=float(it["s"]),
                lateral=float(it["lateral"]),
                speed=float(it.get("speed", 0.0)),
                active=int(it.get("active", 1)),
            )
        rc = self._lib.fast_game_set_ai_racers(self._handle, arr, n)
        if rc != 0:
            raise RuntimeError(f"C++20 同世界 AI 参赛车布置失败 (rc={rc})")

    def set_ai_racer_controls(self, controls: list[Control] | tuple[Control, ...]) -> None:
        """向同世界 AI 参赛车批量写入转向/油门/制动控制量。"""
        if self.closed or not self._handle.value or not hasattr(self._lib, "fast_game_set_ai_racer_controls"):
            return
        n = min(len(controls), MAX_AI_RACERS)
        if n == 0:
            return
        arr = (GameAiRacerControl * n)()
        for idx, ctrl in enumerate(controls[:n]):
            arr[idx] = GameAiRacerControl(
                steering=float(ctrl.steering),
                throttle=float(ctrl.throttle),
                brake=float(ctrl.brake),
            )
        rc = self._lib.fast_game_set_ai_racer_controls(self._handle, arr, n)
        if rc != 0:
            raise RuntimeError(f"C++20 同世界 AI 参赛车控制写入失败 (rc={rc})")

    def get_ai_racers(self) -> list[GameAiRacerState]:
        """读取同世界所有 AI 参赛车的 120 Hz 权威世界位姿、速度与碰撞状态。"""
        if self.closed or not self._handle.value or not hasattr(self._lib, "fast_game_get_ai_racers"):
            return []
        buf = (GameAiRacerState * MAX_AI_RACERS)()
        cnt = int(self._lib.fast_game_get_ai_racers(self._handle, buf, MAX_AI_RACERS))
        if cnt <= 0:
            return []
        return [buf[i] for i in range(cnt)]

    def extract_racer_obs(self, racer_index: int = -1):
        """从 C++20 同世界提取玩家（-1）或第 racer_index 辆 AI 参赛车的 44 维自适应观测。"""
        if self.closed or not self._handle.value:
            raise RuntimeError("Simulation is closed")
        obs_buf, obs_ptr = self._ensure_obs_buf()
        fn = getattr(self._lib, "fast_game_extract_racer_obs", None)
        if fn is None:
            raise RuntimeError("当前 fast_game_engine.dll 缺少 fast_game_extract_racer_obs")
        rc = int(fn(self._handle, int(racer_index), obs_ptr))
        if rc != 0:
            raise RuntimeError(f"C++20 车手观测提取失败 (racer_index={racer_index}, rc={rc})")
        return obs_buf.copy()

    def recover_player(self) -> bool:
        """车位安全时，将玩家车停放在当前里程的道路中心。"""
        if self.closed or not self._handle.value:
            return False
        s_now = float(self._raw.road_s)
        sample = self.road.sample_lateral(s_now, 0.0)
        sp = design_spawn((sample.x, sample.y, sample.z + 0.55), self.config, sample.heading, sample.grade)
        world_cfg = self._make_world_config(
            (float(sp[0]), float(sp[1]), float(sp[2]), float(sample.heading), float(sample.grade)),
            settle=True,
        )
        rc = self._lib.fast_game_recover_player(
            self._handle, ctypes.byref(world_cfg), int(self.traffic_count > 0), ctypes.byref(self._raw)
        )
        if rc == 1:
            self._pending_events = ("reset_blocked",)
            self._cached_snapshot = None
            return False
        if rc != 0:
            raise RuntimeError(f"C++20 玩家车辆复位失败 (rc={rc})")
        self.contact_epoch = new_contact_epoch()
        self._assist = DriverAssist(self.config, self.input_config)
        self._pending_events = ("player_reset",)
        self.last_vehicle_command = VehicleCommand()
        self._cached_snapshot = self._convert_snapshot(self._raw)
        self._reset_chassis_controller()
        return True

    def clear_driver_input(self) -> None:
        self._assist = DriverAssist(self.config, self.input_config)

    def step(self, control: Control | VehicleCommand, dt: float = FIXED_DT) -> None:
        if self.closed or not self._handle.value:
            raise RuntimeError("Simulation is closed")
        self._pending_events = ()
        if isinstance(control, Control):
            speed = float(self._raw.speed)
            gear = int(self._raw.gear)
            cmd = self._assist.command(control, speed, gear, True, dt)
        else:
            cmd = control

        controller = self._chassis_controller
        if controller is not None:
            estimate = None
            if self._chassis_ekf is not None:
                estimate = self._chassis_ekf.observe(self.snapshot())
            elif self._chassis_estimator is not None:
                prev = self.last_vehicle_command
                pressures = prev.wheel_brakes if prev.wheel_brakes is not None else (prev.brake,) * 4
                measurement = self._chassis_sensor.sample_snapshot(self.snapshot(), pressures, dt)
                estimate = self._chassis_estimator.step(measurement, dt)
            controller.set_estimate(estimate)
            if self._chassis_handles_coasting:
                if self._raw.speed > 1.5:
                    cmd = controller.compute(self.snapshot(), cmd, float(self._raw.time), dt)
                    telem = controller.telemetry()
                    self._coord_wheel_abs = (
                        bool(telem.get("abs_act_fl", False)),
                        bool(telem.get("abs_act_fr", False)),
                        bool(telem.get("abs_act_rl", False)),
                        bool(telem.get("abs_act_rr", False)),
                    )
                    self._coord_dyc_active = (
                        bool(telem.get("coasting_tv_active", False))
                        or bool(telem.get("dyc_active", False))
                        or abs(float(telem.get("mz_alloc_delta_nm", 0.0))) > 60.0
                        or abs(float(telem.get("mz_cmd_nm", 0.0))) > 60.0
                    )
                    self._coord_braking = True
                else:
                    if self._coord_braking:
                        controller.reset(self.config, controller.options, self.snapshot())
                        self._coord_braking = False
                    self._coord_wheel_abs = (False, False, False, False)
                    self._coord_dyc_active = False
            else:
                braking = self._raw.speed > 1.5 and cmd.brake > 0.05
                if braking != self._coord_braking:
                    if braking:
                        controller.reset(self.config, controller.options, self.snapshot())
                    else:
                        controller.abs_limiter.reset()
                    self._coord_braking = braking
                unstable = abs(self._raw.yaw_rate) > 0.18 or abs(math.radians(self._raw.sideslip)) > 0.06
                if self._raw.speed > 1.5 and (braking or unstable):
                    if not braking:
                        cmd = self._coasting_yaw_control(self.snapshot(), cmd, estimate, dt)
                    else:
                        self._coast_beta = None
                        self._coast_yaw_int = 0.0
                        cmd = controller.compute(self.snapshot(), cmd, float(self._raw.time), dt)
                        telem = controller.telemetry()
                        self._coord_wheel_abs = (
                            bool(telem.get("abs_act_fl", False)),
                            bool(telem.get("abs_act_fr", False)),
                            bool(telem.get("abs_act_rl", False)),
                            bool(telem.get("abs_act_rr", False)),
                        )
                        self._coord_dyc_active = abs(float(telem.get("mz_alloc_delta_nm", 0.0))) > 60.0
                else:
                    if any(self._coord_wheel_abs):
                        controller.abs_limiter.reset()
                    self._coast_beta = None
                    self._coast_yaw_int = 0.0
                    self._coord_wheel_abs = (False, False, False, False)
                    self._coord_dyc_active = False
        else:
            self._coord_wheel_abs = (False, False, False, False)
            self._coord_dyc_active = False
        self.last_vehicle_command = cmd

        c_cmd = self._c_cmd
        c_cmd.steering = float(cmd.steering)
        c_cmd.throttle = float(cmd.throttle)
        c_cmd.brake = float(cmd.brake)
        c_cmd.direction = int(cmd.direction)
        c_cmd.gear = -2 if cmd.gear is None else int(cmd.gear)
        c_cmd.clutch = -1.0 if cmd.clutch is None else float(cmd.clutch)
        if cmd.wheel_brakes is not None:
            c_cmd.has_wheel_brakes = 1
            for i in range(4):
                c_cmd.wheel_brakes[i] = float(cmd.wheel_brakes[i])
        else:
            c_cmd.has_wheel_brakes = 0

        rc = self._lib.fast_game_step(self._handle, ctypes.byref(c_cmd), None)
        if rc != 0:
            raise RuntimeError(f"C++20 游戏物理步进失败 (rc={rc})")
        self._read_native_snapshot()
        self.collision_count = int(self._raw.collisions)
        self.player_collisions = int(self._raw.collisions)
        self._cached_snapshot = None

    def step_fast_control(
        self,
        control: Control,
        substeps: int = 6,
        dt: float = FIXED_DT,
        *,
        extract_obs: bool = False,
    ):
        """无头极速多子步推进：单次进入 C++20 连续推进 substeps 拍并可选直接提取 48 维 RL 观测。

        供强化学习环境（20 Hz 控制 / 120 Hz 物理）跳过逐拍 Python Snapshot 与 ctypes 往返，
        保持与 120 Hz 权威物理及 DriverAssist 完全一致，不修改任何物理参数或容差。
        """
        if self.closed or not self._handle.value:
            raise RuntimeError("Simulation is closed")
        steps = max(1, int(substeps))
        if self._chassis_controller is not None:
            for _ in range(steps):
                self.step(control, dt)
            if extract_obs:
                extract_fn = getattr(self._lib, "fast_game_extract_obs", None)
                if extract_fn is not None:
                    obs_buf, obs_ptr = self._ensure_obs_buf()
                    if extract_fn(self._handle, ctypes.byref(self._raw), obs_ptr) == 0:
                        return obs_buf.copy()
            return None
        self._pending_events = ()
        speed = float(self._raw.speed)
        gear = int(self._raw.gear)
        step_batch_fn = getattr(self._lib, "fast_game_step_batch", None)
        if step_batch_fn is not None:
            if steps > self._batch_cmds_cap:
                self._batch_cmds_cap = steps
                self._batch_cmds = (self._fs.SessionCommand * steps)()
            cmds = self._batch_cmds
            assist = self._assist
            icfg = assist.input_config
            # 与 DriverAssist.command 逐位一致，预计算单次 steering_limit 并直接写入预分配缓冲
            if icfg.speed_sensitive_steering:
                steer_lim = min(
                    self.config.steering_degrees,
                    math.degrees(
                        math.atan(self.config.wheelbase * icfg.assisted_lateral_acceleration / (speed * speed + 16.0))
                    ),
                )
            else:
                steer_lim = self.config.steering_degrees
            steer_deg = control.steering * steer_lim
            ctrl_brake = control.brake
            ctrl_throttle = control.throttle
            target_thr = ctrl_throttle if ctrl_brake == 0 else 0.0
            progressive = icfg.progressive_pedals
            auto_rev = icfg.automatic_reverse
            thr_rise = icfg.throttle_rise * dt
            thr_rel = icfg.throttle_release * dt
            brk_rise = icfg.brake_rise * dt
            brk_rel = icfg.brake_release * dt
            rev_delay = icfg.reverse_delay
            thr_state = assist.throttle
            brk_state = assist.brake
            rev_wait = assist.reverse_wait
            last_pedal = 0.0
            last_brake = 0.0
            last_dir = control.direction
            for i in range(steps):
                if progressive:
                    d_t = target_thr - thr_state
                    step_t = thr_rise if target_thr > thr_state else thr_rel
                    if d_t > step_t:
                        thr_state += step_t
                    elif d_t < -step_t:
                        thr_state -= step_t
                    else:
                        thr_state = target_thr
                    d_b = ctrl_brake - brk_state
                    step_b = brk_rise if ctrl_brake > brk_state else brk_rel
                    if d_b > step_b:
                        brk_state += step_b
                    elif d_b < -step_b:
                        brk_state -= step_b
                    else:
                        brk_state = ctrl_brake
                else:
                    thr_state = target_thr
                    brk_state = ctrl_brake

                if not auto_rev:
                    pedal = thr_state
                    brk = brk_state
                    direction = control.direction
                else:
                    direction = 1 if thr_state > 0.0 else 0
                    pedal = thr_state
                    brk = brk_state if gear > 0 else 0.0
                    if ctrl_brake > 0.0:
                        direction = 0
                        if speed > 0.15:
                            brk = brk_state
                            rev_wait = 0.0
                        else:
                            rev_wait = rev_wait + dt if control.allow_auto_reverse else 0.0
                            if rev_wait >= rev_delay:
                                direction = -1
                                pedal = brk_state
                                brk = 0.0
                            else:
                                brk = brk_state
                    elif ctrl_throttle > 0.0:
                        rev_wait = 0.0
                        if speed < -0.15:
                            direction = 0
                            brk = thr_state
                    else:
                        rev_wait = 0.0
                c = cmds[i]
                c.steering = steer_deg
                c.throttle = pedal
                c.brake = brk
                c.gear = -2
                c.direction = direction
                c.clutch = -1.0
                c.has_wheel_brakes = 0
                last_pedal, last_brake, last_dir = pedal, brk, direction

            assist.throttle = thr_state
            assist.brake = brk_state
            assist.reverse_wait = rev_wait
            self.last_vehicle_command = VehicleCommand(
                steering=steer_deg, throttle=last_pedal, brake=last_brake, direction=last_dir
            )
            obs_buf, obs_ptr = self._ensure_obs_buf() if extract_obs else (None, None)
            rc = step_batch_fn(self._handle, cmds, steps, ctypes.byref(self._raw), obs_ptr)
            if rc != 0:
                raise RuntimeError(f"C++20 游戏物理批量步进失败 (rc={rc})")
            self.collision_count = int(self._raw.collisions)
            self.player_collisions = int(self._raw.collisions)
            self._cached_snapshot = None
            return obs_buf.copy() if obs_buf is not None else None

        last_cmd = self.last_vehicle_command
        for _ in range(steps):
            last_cmd = self._assist.command(control, speed, gear, True, dt)
            c_cmd = self._fs.SessionCommand.from_controls(last_cmd)
            rc = self._lib.fast_game_step(self._handle, ctypes.byref(c_cmd), None)
            if rc != 0:
                raise RuntimeError(f"C++20 游戏物理步进失败 (rc={rc})")
        self.last_vehicle_command = last_cmd
        self._read_native_snapshot()
        self.collision_count = int(self._raw.collisions)
        self.player_collisions = int(self._raw.collisions)
        self._cached_snapshot = None
        return None

    def _read_native_snapshot(self) -> None:
        rc = self._lib.fast_game_snapshot_v2(self._handle, ctypes.byref(self._raw))
        if rc != 0:
            raise RuntimeError(f"C++20 游戏物理快照读取失败 (rc={rc})")

    @property
    def solver_diagnostics(self) -> SolverDiagnostics:
        """返回当前累计的 C++20 求解器子步与兜底诊断计数。"""
        return SolverDiagnostics(
            substep_count=int(self._raw.solver_substep_count),
            fail_count=int(self._raw.solver_fail_count),
            half_step_retry_count=int(self._raw.half_step_retry_count),
            emergency_damped_count=int(self._raw.emergency_damped_count),
            last_status=int(self._raw.last_solver_status),
        )

    def snapshot(self) -> Snapshot:
        if self._cached_snapshot is None:
            self._cached_snapshot = self._convert_snapshot(self._raw)
        return self._cached_snapshot

    def _convert_snapshot(self, raw: GameSnapshotStruct) -> Snapshot:
        tick = int(raw.tick)
        rq = raw.ref_quaternion
        body_q = (rq[0], rq[1], rq[2], rq[3])
        rest_len = self._rest_len
        brake_val = float(raw.brake)

        w_pos = raw.wheel_pos
        w_steer = raw.wheel_steering
        w_rot = raw.wheel_rotation
        w_ic = raw.wheel_in_contact
        w_cp = raw.wheel_contact_point
        w_cn = raw.wheel_contact_normal
        w_sf = raw.wheel_suspension_force
        w_nl = raw.wheel_normal_load
        w_cmp = raw.wheel_compression
        w_asp = raw.wheel_asphalt
        w_om = raw.wheel_omega
        w_vx = raw.wheel_vx
        w_vy = raw.wheel_vy
        w_kp = raw.wheel_kappa
        w_al = raw.wheel_alpha
        w_fx = raw.wheel_fx
        w_fy = raw.wheel_fy
        w_bp = raw.wheel_brake_pressure
        w_abs = raw.wheel_abs_active

        wheels_l = []
        contacts_l = []
        wdyn_l = []
        brakes_l = []
        for i in range(4):
            wp = w_pos[i]
            st_i = w_steer[i]
            rt_i = w_rot[i]
            wheels_l.append(WheelState((wp[0], wp[1], wp[2]), _wheel_visual_quat(body_q, st_i, rt_i)))
            ic_i = w_ic[i] > 0.5
            nl_i = w_nl[i]
            if ic_i:
                cp = w_cp[i]
                cn = w_cn[i]
                contacts_l.append(
                    WheelContactState(
                        True,
                        (cp[0], cp[1], cp[2]),
                        (cn[0], cn[1], cn[2]),
                        w_sf[i],
                        nl_i,
                        rest_len - w_cmp[i],
                        w_cmp[i],
                        None,
                        "asphalt" if w_asp[i] > 0.5 else "grass",
                    )
                )
            else:
                contacts_l.append(
                    WheelContactState(False, None, None, w_sf[i], nl_i, rest_len - w_cmp[i], w_cmp[i], None, None)
                )
            om_i = w_om[i]
            kp_i = w_kp[i]
            wdyn_l.append(
                WheelDynamicsState(
                    omega=om_i,
                    rotation=rt_i,
                    relative_omega=om_i,
                    longitudinal_speed=w_vx[i],
                    lateral_speed=w_vy[i],
                    kappa=kp_i,
                    alpha=w_al[i],
                    fx=w_fx[i],
                    fy=w_fy[i],
                    normal_load=nl_i,
                    road_support=ic_i,
                    steering=st_i,
                    sample_support=ic_i,
                    sample_tick=tick,
                    force_mode="fast_cpp_game",
                )
            )
            coord_abs_i = self._coord_wheel_abs[i]
            abs_i = (w_abs[i] > 0.5) or coord_abs_i
            brakes_l.append(
                BrakeState(
                    brake_val,
                    brake_val,
                    w_bp[i],
                    kp_i,
                    abs_i,
                    "coord_abs" if coord_abs_i else ("abs" if abs_i else "direct"),
                    tick,
                )
            )

        gear = int(raw.gear)
        gear_ratio = 0.0 if gear == 0 else (self._rev_ratio if gear < 0 else self._gear_ratios[gear - 1])
        zero3 = (0.0, 0.0, 0.0)
        shaft_om = float(raw.shaft_omega)
        clutch_pos = float(raw.clutch)
        powertrain_state = PowertrainState(
            engine_omega=float(raw.engine_omega),
            engine_relative_omega=float(raw.rpm) * (math.tau / 60.0),
            gear=gear,
            ratio=gear_ratio,
            throttle=float(raw.engine_throttle),
            engine_torque=float(raw.engine_torque),
            engine_drag_coefficient=0.0,
            shift_phase=("engaged", "releasing", "synchronizing", "engaging")[raw.shift_phase],
            clutch_position=clutch_pos,
            clutch_capacity=self._clutch_cap * clutch_pos,
            clutch_torque=float(raw.clutch_torque),
            clutch_slip=0.0,
            drive_torque=float(raw.drive_torque),
            gear_loss_torque=0.0,
            gear_input_speed=0.0,
            engine_body_impulse=zero3,
            engine_work=0.0,
            engine_drag_heat=0.0,
            clutch_heat=0.0,
            gear_heat=0.0,
            differential_torques=zero3,
            differential_slips=zero3,
            differential_heat=zero3,
            shaft_omega=shaft_om,
            shaft_relative_omega=shaft_om,
            gear_reaction=0.0,
            synchronizer_torque=0.0,
            synchronizer_slip=0.0,
            synchronizer_heat=0.0,
            shaft_body_impulse=zero3,
            pending_gear=gear,
            downstream_omega=zero3,
            downstream_relative_omega=zero3,
            downstream_kinetic_energy=zero3,
            downstream_numerical_dissipation=zero3,
            downstream_body_impulse=zero3,
            downstream_wheel_torques=zero3,
        )
        dynamics = DynamicsState(
            float(raw.aero_drag),
            float(raw.rolling_drag),
            float(raw.grade_force),
            float(raw.front_load),
            float(raw.rear_load),
            float(raw.yaw_rate),
            float(raw.sideslip),
            bool(raw.traction_limited),
            float(raw.road_grade),
        )
        rp = raw.ref_position
        rv = raw.velocity
        player = CarState(
            position=(rp[0], rp[1], rp[2]),
            heading=float(raw.heading),
            speed=float(raw.speed),
            pitch=float(raw.pitch),
            roll=float(raw.roll),
            wheels=tuple(wheels_l),
            surface="asphalt" if raw.on_asphalt else "grass",
            steering=float(raw.steering),
            throttle=float(raw.throttle),
            brake=brake_val,
            rpm=float(raw.rpm),
            gear=gear,
            acceleration=float(raw.acceleration),
            lateral_acceleration=float(raw.lateral_acceleration),
            dynamics=dynamics,
            velocity=(rv[0], rv[1], rv[2]),
            wheel_contacts=tuple(contacts_l),
            contact_tick=tick,
            wheel_dynamics=tuple(wdyn_l),
            brake_states=tuple(brakes_l),
            abs_enabled=self._abs_on,
            tcs_enabled=self._tcs_on,
            traction_state=TractionState(active=bool(raw.tcs_active)),
            esc_enabled=self._esc_on,
            stability_state=StabilityState(active=bool(raw.esc_active) or self._coord_dyc_active),
            powertrain_state=powertrain_state,
            orientation=body_q,
        )

        # Convert C++ AI traffic cars to lightweight slotted CarState tuples.
        com_h = self._com_h
        t_arr = raw.traffic
        traffic_list = [
            CarState(
                position=(t.x, t.y, t.z + com_h),
                heading=t.heading,
                speed=t.speed,
                pitch=t.pitch,
                roll=t.roll,
                active=bool(t.active),
                generation=t.generation,
                signal=t.signal,
                hazards=bool(t.hazards),
                braking=bool(t.braking),
            )
            for t in (t_arr[idx] for idx in range(raw.traffic_count))
        ]

        # Convert barrier/vehicle impacts for Soundscape impact audio (common path: 0 impacts).
        imp_cnt = int(raw.impact_count)
        if imp_cnt == 0:
            impacts_t: tuple[ImpactEvent, ...] = ()
            contacts_t: tuple[ContactState, ...] = ()
        else:
            impacts: list[ImpactEvent] = []
            contacts: list[ContactState] = []
            for idx in range(imp_cnt):
                imp = raw.impacts[idx]
                mat = "metal_barrier" if imp.material == 1 else "vehicle"
                zone = "right" if imp.side > 0 else ("left" if imp.side < 0 else "front")
                local_n = (-1.0, 0.0, 0.0) if imp.side > 0 else (1.0, 0.0, 0.0)
                impacts.append(
                    ImpactEvent(
                        epoch=self.contact_epoch,
                        tick=tick,
                        index=idx,
                        sources=(int(imp.source_id),),
                        material=mat,
                        raw_impulse=float(imp.normal_impulse),
                        excess_impulse=float(imp.normal_impulse),
                        normal_speed=float(imp.speed),
                        tangential_speed=float(imp.tangent_speed),
                        local_position=(float(imp.side) * 0.9, 0.0, 0.0),
                        local_normal=local_n,
                        zone=zone,
                        contact_age_ticks=1,
                    )
                )
                contacts.append(
                    ContactState(
                        sources=(int(imp.source_id),),
                        material=mat,
                        tick=tick,
                        raw_impulse=float(imp.normal_impulse),
                        normal_speed=float(imp.speed),
                        tangential_speed=float(imp.tangent_speed),
                        local_position=(float(imp.side) * 0.9, 0.0, 0.0),
                        local_normal=local_n,
                        zone=zone,
                        contact_age_ticks=1,
                    )
                )
            impacts_t = tuple(impacts)
            contacts_t = tuple(contacts)

        solver_diag = SolverDiagnostics(
            raw.solver_substep_count,
            raw.solver_fail_count,
            raw.half_step_retry_count,
            raw.emergency_damped_count,
            raw.last_solver_status,
        )
        return Snapshot(
            tick=tick,
            time=float(raw.time),
            player=player,
            traffic=tuple(traffic_list),
            events=self._pending_events,
            origin_y=float(raw.origin_y),
            collisions=int(raw.collisions),
            contact_epoch=self.contact_epoch,
            impacts=impacts_t,
            contacts=contacts_t,
            solver_diagnostics=solver_diag,
        )

    def close(self) -> None:
        if not self.closed:
            self._destroy_handle()
            self.closed = True
