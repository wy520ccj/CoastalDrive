"""CoastalDrive UE5 独立版权威后台宿主（120 Hz 物理 + 玩法/车库/存档 + OpenAL 完整音频）。

严格保持主项目架构边界：
  UE5 渲染与输入前端 (Controller/Presentation/UI)
    <-- 本机回环 UDP (动态端口, 无防火墙冲突) -->
  本进程 (Session + 120 Hz Simulation + CareerProgress + Garage + Soundscape)
"""

from __future__ import annotations

import argparse
import ctypes
import json
import math
import os
import select
import socket
import sys
import tempfile
import time
import traceback
from dataclasses import dataclass, replace
from functools import cached_property, lru_cache
from pathlib import Path
from types import SimpleNamespace


def _resolve_src_dir() -> Path:
    here = Path(__file__).resolve().parent
    if (here / "src" / "simulation.py").is_file():
        return here / "src"
    repo_src = here.parents[1] / "src"
    if (repo_src / "simulation.py").is_file():
        return repo_src
    raise FileNotFoundError(f"无法定位 CoastalDrive src 目录：{here}")


SRC_DIR = _resolve_src_dir()
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from panda3d.core import AudioManager, loadPrcFileData

loadPrcFileData("", "window-type none")
loadPrcFileData("", "audio-library-name p3openal_audio")
loadPrcFileData("", "notify-level warning")

from audio.music import SCENE_LABELS, STATIONS
from career import PARTS
from career_garage import (
    CAR_BY_DESIGN,
    DEFAULT_PAINT,
    GARAGE_CARS,
    save_paint,
    saved_paint,
    saved_vehicle,
    select_vehicle,
)
from career_run import GATE_HALF_WIDTH
from career_tuning import install as install_career_part
from career_tuning import is_installed as is_part_installed
from chassis_registry import (
    format_chassis_hud_label,
    get_chassis_spec,
    is_external_chassis_mode,
)
from coastal_map import MAP_POINTS as COASTAL_MAP_POINTS
from coastal_map import map_length as coastal_map_length
from coastal_map import project as coastal_project
from controls import AnalogController
from driving_modes import DrivingMode
from driving_systems.arbiter import validate_profile_compatibility
from driving_systems.catalog import StrategyCatalog
from driving_systems.profile import VehicleDrivingSystemProfile, apply_preset
from driving_systems.runtime import DrivingSystemRuntime
from dynamic_weather import (
    CHAPTERS as WEATHER_CHAPTERS,
)
from dynamic_weather import (
    DynamicWeatherDirector,
    WeatherSnapshot,
    format_weather_packet,
)
from flagship_roads import (
    FLAGSHIP_ROAD_BUILDERS,
    build_metro_interchange_road,
    build_mountain_touge_road,
    get_flagship_road,
)
from garage_setup import (
    BY_KEY as SETUP_BY_KEY,
)
from garage_setup import (
    FIELDS as SETUP_FIELDS,
)
from garage_setup import (
    GROUPS as SETUP_GROUPS,
)
from garage_setup import (
    HELP as SETUP_HELP,
)
from garage_setup import (
    install as install_garage_setup,
)
from garage_setup import (
    values as garage_setup_values,
)
from highway_curve import HighwayCurve
from highway_run import TRAFFIC_DENSITIES, HighwayRun
from impact_events import ImpactEvent
from paths import user_data
from race import GameMode
from session import Phase, Session
from settings import AudioSettingsStore, GameSettingsStore
from simulation import FIXED_DT
from skins import SKINS
from soundscape import Soundscape
from tire_tuning import _install_config as install_tuning_config
from tire_tuning import install as install_front_tire
from tire_tuning import install_brakes as install_brake_balance
from tire_tuning import previous_path as tuning_previous_path
from tire_tuning import restore as restore_tuning
from ue5_career import (
    UE5_CHAPTERS as CHAPTERS,
)
from ue5_career import (
    UE5_EVENT_BY_ID as EVENT_BY_ID,
)
from ue5_career import (
    UE5_EVENTS as EVENTS,
)
from ue5_career import (
    UE5CareerProgress as CareerProgress,
)
from ue5_career import (
    resolve_ue5_event_id,
)
from ue5_ghost import UE5GhostLap, UE5GhostRecorder, UE5GhostStore, compute_physics_version
from ue5_telemetry import UE5TelemetryRecorder, live_telemetry_root
from vehicle_designs import vehicle_design
from vehicle_state import Control
from vehicle_workspace import WorkspaceVehicle, workspace_vehicle_path


@dataclass(frozen=True)
class UE5MapSpec:
    """UE5 独立版权威地图目录项（物理道路、UE 关卡路径、样条与 UI 元信息单一真源）。"""

    id: str
    name: str
    theme: str
    subtitle: str
    ue_level: str
    spline_name: str
    track: str
    road_shape: str
    seed: int
    distance: float
    category: str
    thumb: str
    drive_tip: str
    default_event_id: str = ""
    wrap_max: float = 0.0
    wrap_min: float = -45.0
    tile_advance_m: float = 0.0
    is_endless: bool = False


COASTAL_LOOP_LENGTH = round(float(coastal_map_length()), 1)
MOUNTAIN_TOUGE_LENGTH = round(float(build_mountain_touge_road().total_length), 1)
METRO_INTERCHANGE_LENGTH = round(float(build_metro_interchange_road().total_length), 1)
AMBER_TILE_ADVANCE_M = float(HighwayCurve(23, hills=True).advance)
VALID_TRAFFIC_DENSITIES = tuple(TRAFFIC_DENSITIES.keys())
VALID_RUN_MODES = ("career", "free_drive", "time_trial", "endless", "distance_challenge")

# 三大高差异度旗舰世界（全局动态四季/天时/雷暴/夜幕全图通用）
UE5_MAPS: tuple[UE5MapSpec, ...] = (
    UE5MapSpec(
        id="coastal-corridor",
        name="海滨山海长廊",
        theme="山海高速 · 碧海灯塔",
        subtitle="依山傍海的起伏海崖公路，海风、灯塔与无尽地平线一路延伸。",
        ue_level="/Game/Maps/FourSeasons/FourSeasons",
        spline_name="FourSeasons",
        track="endless",
        road_shape="hills",
        seed=53,
        distance=5000.0,
        category="海滨高速",
        thumb="maps/coastal-corridor.png",
        drive_tip="视野开阔的三车道海滨弯坡高速，变道前留意后方车流。",
        default_event_id="coast-first-drive",
        wrap_max=0.0,
        tile_advance_m=AMBER_TILE_ADVANCE_M,
        is_endless=True,
    ),
    UE5MapSpec(
        id="mountain-touge",
        name="云岭盘山绝壁",
        theme="高山险道 · 云海发卡",
        subtitle="穿越防落石明洞与五连发卡弯，在云海与峭壁间直面百米落差。",
        ue_level="/Game/Maps/MountainTouge/MountainTouge",
        spline_name="MountainTouge",
        track="coastal",
        road_shape="mountain-touge",
        seed=11,
        distance=MOUNTAIN_TOUGE_LENGTH,
        category="盘山绝壁",
        thumb="maps/mountain-touge.png",
        drive_tip="下坡五连发卡弯提前重刹入弯，雨雪天留足制动距离。",
        default_event_id="touge-climb",
        wrap_max=0.0,
        tile_advance_m=0.0,
        is_endless=False,
    ),
    UE5MapSpec(
        id="metro-interchange",
        name="繁华都会立交",
        theme="都市环线 · 霓虹高架",
        subtitle="穿梭商业霓虹大道、下穿隧道、双层螺旋立交与港湾跨海大桥。",
        ue_level="/Game/Maps/MetroInterchange/MetroInterchange",
        spline_name="MetroInterchange",
        track="coastal",
        road_shape="metro-interchange",
        seed=29,
        distance=METRO_INTERCHANGE_LENGTH,
        category="都会立交",
        thumb="maps/metro-interchange.png",
        drive_tip="进出隧道与立交留意汇流慢车，提前规划超车。",
        default_event_id="metro-rush",
        wrap_max=0.0,
        tile_advance_m=0.0,
        is_endless=False,
    ),
)
MAP_BY_ID: dict[str, UE5MapSpec] = {m.id: m for m in UE5_MAPS}

# 历史 9 图 ID 无损兼容别名（确保旧存档、幽灵车、命令行脚本与 AI 名册零崩溃）
LEGACY_MAP_ALIASES: dict[str, str] = {
    "four-seasons": "coastal-corridor",
    "expressway-amber": "coastal-corridor",
    "expressway-morning": "coastal-corridor",
    "coast-club": "coastal-corridor",
    "coast-final": "coastal-corridor",
    "ridge-club": "mountain-touge",
    "budget-valley": "mountain-touge",
    "budget-bend": "mountain-touge",
    "coastal-loop": "metro-interchange",
}


def resolve_map_id(map_id: str | None) -> str:
    if not map_id:
        return DEFAULT_MAP_ID
    key = str(map_id).strip()
    if key in MAP_BY_ID:
        return key
    mapped = LEGACY_MAP_ALIASES.get(key)
    if mapped and mapped in MAP_BY_ID:
        return mapped
    return DEFAULT_MAP_ID


def resolve_map_spec(map_id: str | None) -> UE5MapSpec:
    return MAP_BY_ID[resolve_map_id(map_id)]


EVENT_MAP_ID: dict[str, str] = {ev.id: ev.map_id for ev in EVENTS}

DEFAULT_MAP_ID = "coastal-corridor"
DEFAULT_EVENT_ID = "coast-first-drive"
KEY_BITS = ((1, "w"), (2, "s"), (4, "a"), (8, "d"))
CONTROL_TIMEOUT_S = 0.25

PI_CLASSES = (
    ("S2", 901),
    ("S1", 801),
    ("A", 701),
    ("B", 601),
    ("C", 501),
    ("D", 100),
)

PAINT_NOTES = (
    "暖金清漆金属质感",
    "深海镜面金属漆",
    "经典赛道竞速红",
    "暗松林深邃金属漆",
    "纯净高光珠光白",
)

SETUP_STEPS: dict[str, tuple[float, int]] = {
    "power_pct": (2.0, 0),
    "mass_pct": (1.0, 0),
    "drag_pct": (2.0, 0),
    "front_tire": (2.0, 1),
    "rear_tire": (2.0, 1),
    "brake_share": (1.0, 0),
    "brake_torque": (150.0, 0),
    "front_spring": (2.0, 1),
    "front_bump": (0.25, 2),
    "front_rebound": (0.25, 2),
    "front_bar": (2.0, 1),
    "rear_spring": (2.0, 1),
    "rear_bump": (0.25, 2),
    "rear_rebound": (0.25, 2),
    "rear_bar": (2.0, 1),
    "final_drive": (0.10, 2),
    "front_diff": (10.0, 0),
    "rear_diff": (10.0, 0),
    "front_cap": (50.0, 0),
    "rear_cap": (50.0, 0),
}


def _vehicle_pi(config) -> dict:
    """与 src/ui/theme.py::vehicle_pi 一致的性能评级与四维显示条计算（纯界面显示）。"""
    power_kw = max(rpm * torque / 9549.3 for rpm, torque in config.torque_curve)
    pw_ratio = power_kw / max(500.0, config.mass) * 1000.0
    grip = (config.lateral_stiffness + config.rear_lateral_stiffness) / 2000.0
    brake = config.brake_torque / max(500.0, config.mass)
    score = round(max(280.0, min(998.0, 320.0 + pw_ratio * 2.15 + grip * 0.85 + brake * 18.0)))
    letter = "D"
    for code, threshold in PI_CLASSES:
        if score >= threshold:
            letter = code
            break
    return {
        "pi_letter": letter,
        "pi_score": int(score),
        "power_kw": round(float(power_kw)),
        "pw_ratio": round(float(pw_ratio)),
        "stat_power": round(min(1.0, max(0.18, power_kw / 280.0)), 3),
        "stat_pw": round(min(1.0, max(0.18, pw_ratio / 220.0)), 3),
        "stat_light": round(min(1.0, max(0.18, 1.0 - (config.mass - 750.0) / 1100.0)), 3),
        "stat_brake": round(min(1.0, max(0.18, brake / 3.8)), 3),
    }


def _drive_layout_label(config) -> str:
    wheels = getattr(config, "driven_wheels", (2, 3))
    if len(wheels) >= 4:
        return "四轮驱动 AWD"
    if all(w < 2 for w in wheels):
        return "前轮驱动 FWD"
    return "后轮驱动 RWD"


class HeadlessAudioBase:
    """无窗口 Panda3D OpenAL 适配层，供原版 Soundscape 直接复用。"""

    def __init__(self) -> None:
        self.sfx_manager = AudioManager.createAudioManager()
        self.musicManager = AudioManager.createAudioManager()
        if not self.sfx_manager.isValid() or not self.musicManager.isValid():
            raise RuntimeError("OpenAL AudioManager 初始化失败")
        self.loader = SimpleNamespace(loadSfx=self._load_sfx)

    def _load_sfx(self, filename, positional: bool = False):
        return self.sfx_manager.getSound(filename, positional)

    def update(self) -> None:
        self.sfx_manager.update()
        self.musicManager.update()

    def close(self) -> None:
        self.sfx_manager.shutdown()
        self.musicManager.shutdown()


def _is_parent_alive(parent_pid: int) -> bool:
    if parent_pid <= 0 or os.name != "nt":
        return True
    SYNCHRONIZE = 0x00100000
    WAIT_TIMEOUT = 0x00000102
    handle = ctypes.windll.kernel32.OpenProcess(SYNCHRONIZE, False, int(parent_pid))
    if not handle:
        return False
    try:
        return ctypes.windll.kernel32.WaitForSingleObject(handle, 0) == WAIT_TIMEOUT
    finally:
        ctypes.windll.kernel32.CloseHandle(handle)


class DistanceChallengeStore:
    """按地图与车流密度保存五公里挑战的最佳成绩。"""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.records: dict[str, tuple[int, float]] = {}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, RecursionError):
            return
        if not isinstance(data, dict):
            return
        for key, record in data.items():
            if not isinstance(record, list) or len(record) != 2:
                continue
            stars, seconds = record
            if type(stars) is int and 1 <= stars <= 3 and (
                type(seconds) in (int, float) and 0 < seconds < math.inf
            ):
                self.records[key] = (stars, float(seconds))

    def record(self, key: str, stars: int, seconds: float) -> None:
        best = self.records.get(key)
        if best is not None and (stars, -seconds) <= (best[0], -best[1]):
            return
        records = self.records | {key: (stars, seconds)}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", dir=self.path.parent, delete=False
            ) as stream:
                temporary = Path(stream.name)
                json.dump(records, stream, allow_nan=False)
            os.replace(temporary, self.path)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
        self.records = records


class InvalidCommandValue(ValueError):
    """UDP 命令参数无法转换为界面所需的数值。"""


def _command_int(value: object) -> int:
    if isinstance(value, bool):
        raise InvalidCommandValue
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise InvalidCommandValue from exc


class UE5GameHost:
    """维护唯一权威物理世界、多地图切换、生涯存档、车库改装与完整音频。"""

    def __init__(
        self,
        ue_port: int,
        *,
        sim_port: int = 0,
        parent_pid: int = 0,
        disable_audio: bool = False,
        map_id: str | None = None,
        event_id: str | None = None,
        run_mode: str | None = None,
        traffic_density: str = "normal",
        physics_backend: str = "auto",
    ) -> None:
        self.ue_addr = ("127.0.0.1", ue_port)
        self.parent_pid = parent_pid
        self.physics_backend = physics_backend
        self.running = True
        self.music_preview = False
        self.music_context = "home"
        self._last_music_rev = 0
        self._last_gate_passed = 0
        self.last_cmd_seq = 0
        self._seen_cmd_seqs: set[int] = set()
        self._last_driving_cfg_seq = 0
        self._host_instance_id = f"{os.getpid()}-{time.time_ns()}"
        self._client_instance_id = ""
        self.last_action_seq = 0
        self.last_ctrl_time = time.perf_counter()
        self._control_link_timed_out = False
        self.ue_connected = False
        self.muted = False
        self.status_notice = ""
        self._toast_seq = 0
        self._toast_text = ""
        self.result_summary: dict | None = None
        self._result_recorded = False
        self._last_collisions = 0
        self._last_solver_fail_count = 0
        self._last_solver_emergency_count = 0
        self.traffic_density = traffic_density if traffic_density in TRAFFIC_DENSITIES else "normal"

        self._run_traffic_density = self.traffic_density
        self.data_root = user_data()
        self.garage_dir = self.data_root / "career-garage"
        self.workspace_path = workspace_vehicle_path()
        self.career = CareerProgress(self.data_root / "career.json")
        self.distance_challenge = DistanceChallengeStore(self.data_root / "distance-challenge-best.json")
        self.ghost_store = UE5GhostStore(self.data_root / "ghosts")
        self.audio_store = AudioSettingsStore(self.data_root / "audio.json")
        self.settings_store = GameSettingsStore(self.data_root / "game-settings.json")

        self.active_map, self.event, self.run_mode = self._resolve_initial_selection(
            map_id, event_id, run_mode
        )

        self.vehicle = self._load_initial_vehicle()
        self.paint_index = saved_paint(self.garage_dir, self.vehicle.design_id)
        self._analog_controller = AnalogController()
        self._active_ghost: UE5GhostLap | None = None
        self._ghost_recorder: UE5GhostRecorder | None = None
        self._ghost_was_visible = False
        self._telemetry_recorder: UE5TelemetryRecorder | None = None
        self._telemetry_recording = False
        self._last_telemetry_dir = ""
        self.driving_catalog = StrategyCatalog(published_dir=self.data_root / "driving-systems")
        self._ai_assisted_run = False
        self._ai_xray_enabled = False
        self._ai_xray_was_visible = False
        self._adtraj_was_visible = False
        self._last_drvsys_signature = None
        self._last_drvsys_t = 0.0
        self._keyboard_override = False
        self._hard_override_pending = False
        self._control_link_timed_out = False

        self.session = self._create_menu_session()
        self._human_controller = self.session.keyboard
        self._bind_driving_runtime()

        self.audio_base: HeadlessAudioBase | None = None
        self.soundscape: Soundscape | None = None
        if not disable_audio:
            self._init_audio()

        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", sim_port))
        self.sock.setblocking(False)
        self.sim_port = self.sock.getsockname()[1]

        self._accum = 0.0
        self._sim_tick_count = 0
        self._last_tick_t = time.perf_counter()
        self._last_hello_t = 0.0
        self._last_state_t = 0.0
        self._state_packet_revision = 0
        self._last_state_body_bytes = b""
        self._last_snap_t = 0.0
        self._last_traf_send_t = 0.0
        self._last_traf_sig: tuple[int, int] = (-1, -1)
        self._last_weather_send_t = 0.0
        self._last_weather_chapter = -1
        self._impact_intensity = 0.0
        self._traffic_was_present = False
        self._weather_director = DynamicWeatherDirector(seed=53)
        self._weather_director.set_mode(
            self.settings_store.weather_mode,
            self.settings_store.weather_chapter,
            instant=True,
        )
        self._weather_snapshot: WeatherSnapshot | None = self._weather_director.snapshot
        self._weather_was_active = False
        self._weather_event_override = False
        self._last_weather_mu = 1.0
        self._weather_accum = 0.0
        self._weather_dirty = True
        self._audio_accum = 0.0
        self._audio_pump_accum = 0.0
        self._last_audio_phase: Phase | None = None
        self._last_audio_epoch = -1
        self._last_parent_check_t = time.perf_counter()
        self._state_dirty = True
        self._winmm_period_active = False
        if os.name == "nt":
            try:
                if ctypes.windll.winmm.timeBeginPeriod(1) == 0:
                    self._winmm_period_active = True
            except OSError:
                pass

    def _bind_driving_runtime(
        self, profile: VehicleDrivingSystemProfile | None = None, *, start_shadow: bool = False,
    ) -> None:
        self.driving = DrivingSystemRuntime(profile or self.vehicle.driving_profile, self.driving_catalog)
        self.driving.bind(
            self.session.simulation, vehicle_id=self.vehicle.design_id, map_id=self.active_map.id,
            ai_allowed=self.session.phase == Phase.MENU or self.run_mode != "career",
            native=self.session.physics_backend == "fast_cpp",
        )
        self.driving.cancel()
        if self.session.phase in (Phase.COUNTDOWN, Phase.DRIVING, Phase.PAUSED):
            self.driving.takeover.step(self.session.last_control, Control(), 0.0)
            if start_shadow and self.driving.profile.shadow_mode_default and self.driving.ai_ready:
                self.driving.toggle_shadow()

    def _clear_driving_input(self) -> None:
        self.driving.cancel()
        self.driving.takeover.step(Control(), Control(), 0.0)
        self.session.last_control = Control()
        self.session.keyboard.clear()
        self._analog_controller.clear()
        self._human_controller = self.session.keyboard
        self._keyboard_override = False
        self._hard_override_pending = False
        self._control_link_timed_out = False

    def _apply_vehicle_settings(self) -> None:
        profile = self.vehicle.driving_profile
        self.session.set_driving_mode(DrivingMode(profile.handling_mode))
        self.session.set_vehicle_config(self.vehicle.config)
        self.session.set_controller_profile(self.vehicle.controller_profile)
        self.session.set_abs_enabled(profile.chassis.abs_enabled)
        self.session.set_tcs_enabled(profile.chassis.tcs_enabled)
        self.session.set_esc_enabled(profile.chassis.esc_enabled)

    def _save_driving_profile(self, profile: VehicleDrivingSystemProfile, *, validate: bool = True) -> None:
        if is_external_chassis_mode(profile.chassis.mode) and self.session.physics_backend != "fast_cpp":
            raise ValueError("当前模式暂不支持自定义底盘控制")
        if validate:
            self.driving_catalog.refresh()
            result = validate_profile_compatibility(
                profile, self.driving_catalog, vehicle_id=self.vehicle.design_id, map_id=self.active_map.id,
            )
            if not result.ok:
                raise ValueError("；".join(result.errors))
        previous = self.vehicle.driving_profile
        vehicle = self.vehicle.with_driving_system(profile)
        vehicle.save(self.garage_dir / f"{vehicle.design_id}.json")
        vehicle.save(self.workspace_path)
        self.vehicle = vehicle
        physics_changed = profile.chassis != previous.chassis or profile.handling_mode != previous.handling_mode
        if self.session.phase == Phase.MENU:
            if physics_changed:
                self._switch_menu_world(self.active_map)
            else:
                self._bind_driving_runtime()
            self.status_notice = f"已保存驾驶系统 · {self.driving.status()['active_stack_label']}"
        elif (
            self.driving.takeover.state in ("MANUAL", "SHADOW")
            and profile.chassis == self.driving.profile.chassis
            and profile.handling_mode == self.driving.profile.handling_mode
        ):
            self._bind_driving_runtime()
            self.status_notice = f"已更新驾驶系统 · {self.driving.status()['active_stack_label']}"
        else:
            self.status_notice = "已保存，下一场驾驶生效"
        self._play_cue("select")
        self._state_dirty = True

    def _toggle_ai(self, *, shadow: bool = False) -> None:
        if self.run_mode == "career":
            self._emit_toast("生涯赛事仅支持人工驾驶")
            return
        if self.session.phase not in (Phase.COUNTDOWN, Phase.DRIVING):
            self._emit_toast("请先发车进入驾驶")
            return
        prior = self.driving.takeover.state
        human = self._human_controller.sample(self.session.current, 0.0)
        if not shadow and prior not in ("BLENDING_TO_AI", "AI_ACTIVE"):
            if human.direction < 0 or self.session.current.player.speed < -0.2:
                self._emit_toast("倒车时无法启用 AI 驾驶")
                return
            if self._keyboard_override or abs(human.steering) > 0.25 or human.brake > 0.20:
                self._emit_toast("请松开转向或制动后再启用 AI 驾驶")
                return
        accepted = self.driving.toggle_shadow() if shadow else self.driving.toggle_ai()
        if not accepted:
            self._emit_toast(self.driving.takeover.notice)
        elif not shadow and self.driving.takeover.state == "BLENDING_TO_AI":
            self._mark_ai_assisted()
            self._play_cue("ai_engage")
        elif not shadow and prior != "BLENDING_TO_MANUAL":
            self._play_cue("ai_disengage")
        self._state_dirty = True

    def _mark_ai_assisted(self) -> None:
        self._ai_assisted_run = True
        if self.run_mode == "time_trial":
            self.session.race.record_scores = False
            self.session.ghost_recording = None
        if self._ghost_recorder is not None:
            self._ghost_recorder.invalidate()

    def sample(self, snapshot, dt: float) -> Control:
        human = self._human_controller.sample(snapshot, dt)
        if self._hard_override_pending:
            self._hard_override_pending = False
            return self.driving.takeover.step(human, Control(), dt)
        before = self.driving.takeover.state
        control = self.driving.step(
            human,
            dt,
            keyboard_override=self._keyboard_override,
            control_link_alive=not self._control_link_timed_out,
        )
        if self.driving.assist_active and not self._ai_assisted_run:
            self._mark_ai_assisted()
        if self.driving.takeover.state != before:
            self._state_dirty = True
            if self.driving.takeover.notice and self.driving.takeover.state in ("MANUAL", "FAILSAFE"):
                self._emit_toast(self.driving.takeover.notice)
        return control

    @staticmethod
    def _resolve_initial_selection(
        map_id: str | None,
        event_id: str | None,
        run_mode: str | None,
    ) -> tuple[UE5MapSpec, object, str]:
        chosen_event = EVENT_BY_ID.get(resolve_ue5_event_id(event_id)) if event_id else None
        if map_id and (map_id in MAP_BY_ID or map_id in LEGACY_MAP_ALIASES):
            chosen_map = resolve_map_spec(map_id)
        elif chosen_event is not None:
            chosen_map = resolve_map_spec(EVENT_MAP_ID[chosen_event.id])
        else:
            if map_id:
                print(f"[UE5GameHost] unknown map '{map_id}', fallback to '{DEFAULT_MAP_ID}'", file=sys.stderr, flush=True)
            chosen_map = MAP_BY_ID[DEFAULT_MAP_ID]

        if chosen_event is None:
            ev_key = chosen_map.default_event_id or DEFAULT_EVENT_ID
            chosen_event = EVENT_BY_ID[ev_key]

        if run_mode in VALID_RUN_MODES:
            chosen_mode = run_mode
        elif chosen_map.default_event_id and EVENT_MAP_ID.get(chosen_event.id) == chosen_map.id:
            chosen_mode = "career"
        else:
            chosen_mode = "free_drive"

        return chosen_map, chosen_event, chosen_mode

    def _create_menu_session(self) -> Session:
        profile = self.vehicle.driving_profile
        session = Session(
            self.active_map.seed,
            track=self.active_map.track,
            road_shape=self.active_map.road_shape,
            driving_mode=DrivingMode(profile.handling_mode),
            abs_enabled=profile.chassis.abs_enabled,
            tcs_enabled=profile.chassis.tcs_enabled,
            esc_enabled=profile.chassis.esc_enabled,
            vehicle_config=self.vehicle.config,
            physics_workers=0,
            independent_clock=False,
            physics_backend=self.physics_backend,
            controller_profile=self.vehicle.controller_profile,
        )
        if is_external_chassis_mode(profile.chassis.mode) and session.physics_backend != "fast_cpp":
            session.close()
            raise ValueError("外部底盘控制需要 C++20 游戏物理")
        session.traffic_density = self.traffic_density
        session.phase = Phase.MENU
        return session

    def _switch_menu_world(self, map_spec: UE5MapSpec) -> None:
        """在菜单态同步物理世界到目标地图，供车库展台与后续起步使用。"""
        if self._telemetry_recording:
            self._stop_and_export_telemetry(emit_toast=False)
        self.active_map = map_spec
        session = self._create_menu_session()
        self._clear_driving_input()
        self._ai_assisted_run = False
        self._active_ghost = None
        self._ghost_recorder = None
        self.session.close()
        self.session = session
        self._human_controller = session.keyboard
        self._keyboard_override = False
        self._bind_driving_runtime()
        self.result_summary = None
        self._result_recorded = False
        self._accum = 0.0
        self._sim_tick_count = 0

    def _menu_spawn_pose(self) -> tuple[float, float, float, float, float]:
        """返回当前地图菜单/车库展台的世界坐标 (wx, wy, wz, heading, pitch)。"""
        if self.active_map.road_shape in FLAGSHIP_ROAD_BUILDERS:
            froad = get_flagship_road(self.active_map.road_shape)
            assert froad is not None
            # 盘山与都会图均停放在起步平直柏油路面上（s=22 m），确保车库 360° 旋转完全实接地、背靠标志性实景！
            pt = froad.sample(22.0, 0.0)
            return float(pt.x), float(pt.y), float(pt.z), float(pt.heading), float(pt.grade)
        if self.active_map.track == "coastal":
            pt = COASTAL_MAP_POINTS[0]
            return float(pt.x), float(pt.y), float(pt.z), float(pt.heading), float(pt.grade)
        curve = self.session.simulation.road.curve
        if curve is not None:
            pt = curve.sample(8.0, 0.0)
            return float(pt.x), float(pt.y), float(pt.z), float(pt.heading), float(pt.grade)
        return 0.0, 8.0, 0.0, 0.0, 0.0

    def _project_progress(self, wx: float, wy: float, wz: float | None = None) -> float:
        """将世界坐标 (wx, wy[, wz]) 投影为沿当前道路的里程（米）。"""
        if self.active_map.road_shape in FLAGSHIP_ROAD_BUILDERS:
            froad = get_flagship_road(self.active_map.road_shape)
            assert froad is not None
            pos = (wx, wy, wz) if wz is not None else (wx, wy)
            return float(froad.project(pos)[0])
        if self.active_map.track == "coastal":
            _, _, dist = coastal_project(wx, wy)
            return float(dist)
        curve = self.session.simulation.road.curve
        if curve is not None:
            return float(curve.project((wx, wy))[0])
        return float(wy)

    def _default_event_start_progress(self) -> float:
        if self.event.shape in FLAGSHIP_ROAD_BUILDERS:
            return float(getattr(self.event, "start_s", 0.0))
        return 8.0

    def _load_initial_vehicle(self) -> WorkspaceVehicle:
        loaded = WorkspaceVehicle.load(self.workspace_path)
        if loaded is not None:
            return loaded
        design = vehicle_design("gr86-2022-premium-6mt")
        return WorkspaceVehicle(design.id, design.config)

    def _init_audio(self) -> None:
        try:
            self.audio_base = HeadlessAudioBase()
            self.soundscape = Soundscape(
                self.audio_base,
                master_volume=self.audio_store.master_volume,
                effects_volume=self.audio_store.effects_volume,
                music_volume=self.audio_store.music_volume,
                radio_station=self.audio_store.radio_station,
                engine_volume=self.audio_store.engine_volume,
                ui_volume=self.audio_store.ui_volume,
            )
        except Exception as exc:  # noqa: BLE001 - 外部音频设备边界容错
            print(f"[UE5GameHost] audio fallback to silent: {exc}", file=sys.stderr, flush=True)
            self.audio_base = None
            self.soundscape = None

    def _play_cue(self, name: str) -> None:
        if self.soundscape is not None:
            self.soundscape.cues.play(name)

    def _send_bytes(self, payload: bytes) -> bool:
        try:
            self.sock.sendto(payload, self.ue_addr)
        except OSError:
            return False
        return True

    def _send_hello(self) -> None:
        self._send_bytes(f"HELLO {self.sim_port} {self._host_instance_id}\n".encode("ascii"))

    @staticmethod
    @lru_cache(maxsize=len(UE5_MAPS))
    def _maps_list(active_map_id: str) -> list[dict]:
        return [
            {
                "id": m.id,
                "name": m.name,
                "theme": m.theme,
                "subtitle": m.subtitle,
                "ue_level": m.ue_level,
                "spline_name": m.spline_name,
                "track": m.track,
                "road_shape": m.road_shape,
                "seed": int(m.seed),
                "distance": float(m.distance),
                "category": m.category,
                "thumb": m.thumb,
                "default_event_id": m.default_event_id,
                "tile_advance_m": float(m.tile_advance_m),
                "is_endless": bool(m.is_endless),
                "active": m.id == active_map_id,
            }
            for m in UE5_MAPS
        ]

    @staticmethod
    @lru_cache(maxsize=len(SKINS))
    def _paints_list(paint_index: int) -> list[dict]:
        return [
            {
                "index": idx,
                "id": skin.id,
                "name": skin.name,
                "note": PAINT_NOTES[idx] if idx < len(PAINT_NOTES) else "金属清漆涂装",
                "r": round(skin.color[0], 4),
                "g": round(skin.color[1], 4),
                "b": round(skin.color[2], 4),
                "selected": idx == paint_index,
            }
            for idx, skin in enumerate(SKINS)
        ]

    @cached_property
    def _setup_groups(self) -> list[dict]:
        help_overrides = {
            "rear": "左右轮同步调整，与前悬架共同决定车身动态与过弯响应。",
        }
        return [
            {"id": "engine", "title": "动力车身", "help": "调整发动机扭矩输出、轻量化减重与气动风阻，直接影响加速与极速。"},
            *(
                {"id": gid, "title": gtitle, "help": help_overrides.get(gid, SETUP_HELP[gid])}
                for gid, gtitle in SETUP_GROUPS.items()
            ),
        ]

    def _build_state_payload(self) -> dict:
        profile = self.vehicle.driving_profile
        rec = self.career.course_record(self.event)
        best_stars = 0 if rec is None else int(rec["stars"])
        best_seconds = None if rec is None else round(float(rec["seconds"]), 2)
        stars_total = int(self.career.stars)

        events_list = []
        for ev in EVENTS:
            ev_rec = self.career.course_record(ev)
            ev_map = MAP_BY_ID[EVENT_MAP_ID[ev.id]]
            events_list.append({
                "id": ev.id,
                "name": ev.name,
                "chapter": int(ev.chapter),
                "chapter_name": CHAPTERS[ev.chapter],
                "kind": ev.kind,
                "distance": float(ev.distance),
                "limit": float(ev.limit),
                "unlock": 0,
                "unlocked": True,
                "playable": True,
                "map_id": ev_map.id,
                "ue_level": ev_map.ue_level,
                "map_name": ev_map.name,
                "map_theme": ev_map.theme,
                "thumb": ev_map.thumb,
                "gold": float(ev.gold),
                "silver": float(ev.silver),
                "goal": ev.goal,
                "tip": ev.tip,
                "targets": list(ev.targets),
                "gates": [[float(s), float(lat)] for s, lat in ev.gates],
                "gate_half_width": float(GATE_HALF_WIDTH),
                "best_stars": 0 if ev_rec is None else int(ev_rec["stars"]),
                "best_seconds": None if ev_rec is None else round(float(ev_rec["seconds"]), 2),
            })

        cars_list = []
        for car in GARAGE_CARS:
            d = vehicle_design(car.design_id)
            pi = _vehicle_pi(d.config)
            cars_list.append({
                "id": car.design_id,
                "name": car.name,
                "category": car.category,
                "desc": car.description,
                "mass_kg": round(float(d.config.mass)),
                "power_kw": pi["power_kw"],
                "pi_letter": pi["pi_letter"],
                "pi_score": pi["pi_score"],
                "drive": _drive_layout_label(d.config),
                "unlock": 0,
                "unlocked": True,
                "selected": car.design_id == self.vehicle.design_id,
            })

        parts_list = [
            {
                "id": part.id,
                "topic": part.topic,
                "name": part.name,
                "hardware": part.hardware,
                "desc": part.description,
                "installed": bool(is_part_installed(self.vehicle, part)),
            }
            for part in PARTS
        ]

        can_restore = tuning_previous_path(self.vehicle, self.workspace_path) is not None
        base_cfg = vehicle_design(self.vehicle.design_id).config
        cfg = self.vehicle.config
        is_modified = cfg != base_cfg

        # 完整改装调校系统：工程动力/轻量化/风阻 + garage_setup 5 大分组 17 项实车物理参数
        base_peak_t = max(t for _, t in base_cfg.torque_curve)
        cur_peak_t = max(t for _, t in cfg.torque_curve)
        power_pct = round(cur_peak_t / max(1.0, base_peak_t) * 100.0, 1)
        mass_pct = round(float(cfg.mass) / max(1.0, float(base_cfg.mass)) * 100.0, 1)
        drag_pct = round(float(cfg.drag_coefficient) / max(1e-4, float(base_cfg.drag_coefficient)) * 100.0, 1)

        cur_setup_vals = garage_setup_values(cfg)
        stock_setup_vals = garage_setup_values(base_cfg)
        has_nonlinear_dampers = cfg.suspension_damper_curves is not None

        setup_fields = [
            {"key": "power_pct", "group": "engine", "title": "发动机扭矩输出", "unit": "%", "value": power_pct, "stock": 100.0, "low": 100.0, "high": 120.0, "step": 2.0, "decimals": 0, "locked": False},
            {"key": "mass_pct", "group": "engine", "title": "车身质量（轻量化）", "unit": "%", "value": mass_pct, "stock": 100.0, "low": 92.0, "high": 100.0, "step": 1.0, "decimals": 0, "locked": False},
            {"key": "drag_pct", "group": "engine", "title": "空气动力风阻", "unit": "%", "value": drag_pct, "stock": 100.0, "low": 88.0, "high": 100.0, "step": 2.0, "decimals": 0, "locked": False},
        ]
        for gid, gfields in SETUP_FIELDS.items():
            for f in gfields:
                step, dec = SETUP_STEPS.get(f.key, (1.0, 1))
                locked = bool(has_nonlinear_dampers and ("bump" in f.key or "rebound" in f.key))
                setup_fields.append({
                    "key": f.key,
                    "group": gid,
                    "title": f.title,
                    "unit": f.unit,
                    "value": round(float(cur_setup_vals[f.key]), dec + 1),
                    "stock": round(float(stock_setup_vals[f.key]), dec + 1),
                    "low": float(f.low),
                    "high": float(f.high),
                    "step": float(step),
                    "decimals": int(dec),
                    "locked": locked,
                })

        active_car_info = CAR_BY_DESIGN.get(self.vehicle.design_id)
        active_car_name = active_car_info.name if active_car_info else vehicle_design(self.vehicle.design_id).name
        active_car_cat = active_car_info.category if active_car_info else "跑车"
        active_pi = _vehicle_pi(cfg)
        peak_torque = cur_peak_t
        skin = SKINS[self.paint_index]
        active_ev_map = MAP_BY_ID[EVENT_MAP_ID[self.event.id]]
        rec_ev = self.career.recommended()
        rec_ev_map = MAP_BY_ID[EVENT_MAP_ID[rec_ev.id]]
        hw_snap = self.session.highway.snapshot
        tip = self.active_map.drive_tip
        if self.run_mode == "career" and active_ev_map.id == self.active_map.id:
            tip = self.event.tip
        elif self.run_mode == "distance_challenge":
            tip = f"驶完 5 公里，尽量避免碰撞。{tip}"
        elif self.run_mode == "time_trial":
            tip = f"按检查点顺序完成计时圈。{tip}"
        return {
            "last_cmd_seq": self.last_cmd_seq,
            "phase": self.session.phase.value,
            "run_mode": self.run_mode,
            "active_map_id": self.active_map.id,
            "active_ue_level": self.active_map.ue_level,
            "active_spline_name": self.active_map.spline_name,
            "traffic_density": self.traffic_density,
            "endless_challenge": self.run_mode == "distance_challenge",
            "endless_distance": round(float(hw_snap.distance), 1),
            "endless_collisions": int(self.session.current.collisions),
            "tile_advance_m": float(self.active_map.tile_advance_m),
            "tile_seed": int(self.active_map.seed if self.active_map.is_endless else 0),
            "weather_mode": self._weather_director.mode,
            "weather_chapter": int(self._weather_director.snapshot.chapter_index),
            "weather_label": self._weather_director.snapshot.label,
            "weather_chapters": [
                {"index": int(c.index), "key": c.key, "label": c.label}
                for c in WEATHER_CHAPTERS
            ],
            "maps": self._maps_list(self.active_map.id),
            "event": {
                "id": self.event.id,
                "name": self.event.name,
                "kind": self.event.kind,
                "map_id": active_ev_map.id,
                "ue_level": active_ev_map.ue_level,
                "distance": float(self.event.distance),
                "gold": float(self.event.gold),
                "silver": float(self.event.silver),
                "limit": float(self.event.limit),
                "goal": self.event.goal,
                "tip": tip,
                "targets": list(self.event.targets),
                "gates": [[float(s), float(lat)] for s, lat in self.event.gates],
                "gate_half_width": float(GATE_HALF_WIDTH),
                "start_progress": (
                    float(hw_snap.career.start_progress)
                    if hw_snap.career is not None
                    else self._default_event_start_progress()
                ),
                "best_stars": best_stars,
                "best_seconds": best_seconds,
            },
            "events": events_list,
            "career": {
                "stars": stars_total,
                "credits": int(self.career.credits),
                "recommended_id": rec_ev.id,
                "recommended_name": rec_ev.name,
                "recommended_map_id": rec_ev_map.id,
                "recommended_ue_level": rec_ev_map.ue_level,
            },
            "vehicle": {
                "id": self.vehicle.design_id,
                "name": active_car_name,
                "category": active_car_cat,
                "mass_kg": round(float(cfg.mass)),
                "power_kw": active_pi["power_kw"],
                "peak_torque_nm": round(float(peak_torque)),
                "pi_letter": active_pi["pi_letter"],
                "pi_score": active_pi["pi_score"],
                "stat_power": active_pi["stat_power"],
                "stat_pw": active_pi["stat_pw"],
                "stat_light": active_pi["stat_light"],
                "stat_brake": active_pi["stat_brake"],
                "front_stiffness_kn": round(float(cfg.lateral_stiffness) / 1000.0, 1),
                "rear_stiffness_kn": round(float(cfg.rear_lateral_stiffness) / 1000.0, 1),
                "front_brake_pct": round(float(cfg.front_brake_share) * 100.0),
                "brake_torque_nm": round(float(cfg.brake_torque)),
                "spring_kn": round(float(cfg.suspension_stiffness) / 1000.0, 1),
                "wheel_radius_mm": round(float(cfg.wheel_radius) * 1000.0),
                "drive": _drive_layout_label(cfg),
                "paint_index": self.paint_index,
                "paint_name": skin.name,
                "can_restore": can_restore,
                "is_modified": is_modified,
                "controller_mode": self._controller_mode_label(),
            },
            "cars": cars_list,
            "paints": self._paints_list(self.paint_index),
            "parts": parts_list,
            "setup_groups": self._setup_groups,
            "setup_fields": setup_fields,
            "settings": {
                "driving_mode": profile.handling_mode,
                "abs": profile.chassis.abs_enabled,
                "tcs": profile.chassis.tcs_enabled,
                "esc": profile.chassis.esc_enabled,
                "use_mph": self.settings_store.speed_unit == "mph",
                "body_half_width_m": self.session.vehicle_config.collision_half_width,
                "body_half_length_m": self.session.vehicle_config.collision_half_length,
                "fov": int(self.settings_store.fov),
                "dynamic_fov": bool(self.settings_store.dynamic_fov),
                "master_volume": int(self.audio_store.master_volume),
                "effects_volume": int(self.audio_store.effects_volume),
                "engine_volume": int(self.audio_store.engine_volume),
                "music_volume": int(self.audio_store.music_volume),
                "ui_volume": int(self.audio_store.ui_volume),
                "radio_station": int(self.audio_store.radio_station),
                **self._audio_radio_payload(),
                "muted": bool(self.muted),
            },
            "result": self.result_summary,
            "notice": self.status_notice,
            "toast_seq": self._toast_seq,
            "toast_text": self._toast_text,
            "telemetry_recording": bool(self._telemetry_recording),
            "telemetry_frames": (
                self._telemetry_recorder.frames if self._telemetry_recorder is not None else 0
            ),
            "last_telemetry_dir": self._last_telemetry_dir,
            "ai_enabled": self.driving.takeover.ai_enabled,
            "ai_xray_enabled": self._ai_xray_enabled,
            "ai_label": self.driving.ai_label,
            "ai_assisted_run": self._ai_assisted_run,
            "driving_system": self.vehicle.driving_system,
            "driving_status": self.driving.status(),
            "driving_catalog": self.driving_catalog.to_dict(),
        }

    def _send_state(self) -> None:
        state_payload = self._build_state_payload()
        body_bytes = json.dumps(state_payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        if body_bytes != self._last_state_body_bytes or self._state_packet_revision == 0:
            self._state_packet_revision += 1
            self._last_state_body_bytes = body_bytes
        state_payload["state_rev"] = self._state_packet_revision
        payload = json.dumps(state_payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        if len(payload) + 7 <= 48000:
            sent = self._send_bytes(b"STATE " + payload + b"\n")
        else:
            size = 32000
            count = (len(payload) + size - 1) // size
            if count > 256:
                raise ValueError(f"STATE 分片数超限：{count} > 256")
            sent = all(
                self._send_bytes(
                    f"STATEPART {self._state_packet_revision} {index} {count}|".encode("ascii")
                    + payload[index * size:(index + 1) * size] + b"\n"
                )
                for index in range(count)
            )
        self._state_dirty = not sent
        self._last_state_t = time.perf_counter()

    def _phase_code(self) -> int:
        phase = self.session.phase
        if phase == Phase.MENU:
            return 0
        if phase == Phase.COUNTDOWN:
            return 1
        if phase == Phase.DRIVING:
            return 2
        if phase == Phase.PAUSED:
            return 3
        if phase == Phase.RESULTS:
            return 4
        return 0

    def _send_snapshot(self, impact_peak: float = 0.0) -> None:
        now = time.perf_counter()
        snap = self.session.current
        p = snap.player
        if self.session.phase == Phase.MENU:
            # 菜单/车库展台固定停放在当前地图起点平整路面，避免上局撞击后歪斜停在护栏旁
            wx, wy, wz, heading, pitch = self._menu_spawn_pose()
            vx, vy, vz = 0.0, 0.0, 0.0
            roll = 0.0
            speed_kph, gear, rpm = 0.0, 1, 900.0
            progress, elapsed = 0.0, 0.0
        else:
            wx = float(p.position[0])
            wy = float(p.position[1]) + float(snap.origin_y)
            if p.wheels:
                wz = (sum(float(w.position[2]) for w in p.wheels) / len(p.wheels)) - float(
                    self.session.vehicle_config.wheel_radius
                )
            else:
                wz = float(p.position[2]) - float(self.session.vehicle_config.center_of_mass_height)
            vel = p.velocity
            vx, vy, vz = map(float, vel)
            heading, pitch, roll = float(p.heading), float(p.pitch), float(p.roll)
            speed_kph, gear, rpm = abs(float(p.speed)) * 3.6, int(p.gear), float(p.rpm)
            hw = self.session.highway.snapshot
            if self.run_mode == "career" and hw.career is not None:
                progress = max(0.0, float(hw.career.position))
                elapsed = max(0.0, float(hw.career.elapsed))
            elif self.run_mode in ("endless", "distance_challenge") and self.session.simulation.track == "endless":
                progress = max(0.0, float(hw.distance))
                elapsed = max(0.0, float(hw.elapsed))
            elif self.active_map.track == "coastal":
                if self.run_mode == "time_trial":
                    progress = max(0.0, float(self.session.race.distance))
                    elapsed = max(0.0, float(self.session.race.snapshot.elapsed))
                else:
                    raw = getattr(self.session.simulation, "_raw", None)
                    progress = max(
                        0.0,
                        float(raw.road_s)
                        if raw is not None
                        else self._project_progress(wx, wy, float(p.position[2])),
                    )
                    elapsed = max(0.0, float(self._sim_tick_count) * FIXED_DT)
            else:
                raw = getattr(self.session.simulation, "_raw", None)
                progress = max(
                    0.0,
                    float(raw.road_s)
                    if raw is not None
                    else self._project_progress(wx, wy, float(p.position[2])),
                )
                elapsed = max(0.0, float(hw.elapsed))

        if self.run_mode == "career":
            goal = float(self.event.distance)
            gold_s = float(self.event.gold)
            silver_s = float(self.event.silver)
        elif self.run_mode == "endless":
            goal = 0.0
            gold_s = 0.0
            silver_s = 0.0
        elif self.run_mode == "distance_challenge":
            goal = float(self.session.highway.snapshot.target)
            gold_s = 0.0
            silver_s = 0.0
        else:
            goal = float(self.active_map.distance)
            gold_s = 0.0
            silver_s = 0.0
        phase_code = self._phase_code()
        countdown_num = math.ceil(self.session.countdown_ticks / 120.0) if phase_code == 1 else 0
        use_mph = 1 if self.settings_store.speed_unit == "mph" else 0
        coord_chassis = is_external_chassis_mode(self.vehicle.driving_profile.chassis.mode)
        abs_active = any(brake.abs_active for brake in p.brake_states)
        tcs_active = bool(p.traction_state.active)
        esc_active = bool(p.stability_state.active)
        assists = (
            (1 if (self.session.abs_enabled or coord_chassis) else 0)
            | (2 if abs_active else 0)
            | (4 if self.session.tcs_enabled else 0)
            | (8 if tcs_active else 0)
            | (16 if (self.session.esc_enabled or coord_chassis) else 0)
            | (32 if esc_active else 0)
        )
        r, g, b = SKINS[self.paint_index].color
        steer_val = float(p.steering)
        signed_speed_mps = 0.0 if self.session.phase == Phase.MENU else float(p.speed)
        front_steer_deg = 0.0 if self.session.phase == Phase.MENU else steer_val
        sim_t = float(self._sim_tick_count) * FIXED_DT
        if phase_code == 0:
            self._impact_intensity = 0.0
        else:
            # 45 ms 半衰期，让低于物理频率的渲染端也能读到冲击脉冲。
            decay = math.exp2(-(now - self._last_snap_t) / 0.045)
            self._impact_intensity = max(impact_peak, self._impact_intensity * decay)
        tire_slip = lat_g = long_g = throttle = brake = 0.0
        if phase_code == 2:
            max_slip = 0.0
            for w in p.wheel_dynamics:
                if w.sample_support:
                    sl = math.hypot(w.kappa or 0.0, math.sin(w.alpha or 0.0))
                    max_slip = max(max_slip, sl)
            tire_slip = min(max_slip, 1.0)
            lat_g = float(p.lateral_acceleration) * (1.0 / 9.80665)
            long_g = float(p.acceleration) * (1.0 / 9.80665)
            throttle = max(0.0, min(1.0, float(p.throttle)))
            brake = max(0.0, min(1.0, float(p.brake)))
        career_start_prog = self._default_event_start_progress()
        career_gate_mask = 0
        career_parking_err = -9999.0
        career_stopping_pct = 0.0
        if self.run_mode == "career" and self.session.highway.snapshot.career is not None:
            c_snap = self.session.highway.snapshot.career
            career_start_prog = float(c_snap.start_progress)
            passed_ok = 0
            for g_idx, g_ok in enumerate(c_snap.passed[:8]):
                career_gate_mask |= (1 if g_ok else 2) << (g_idx * 2)
                if g_ok:
                    passed_ok += 1
            if passed_ok > self._last_gate_passed:
                self._play_cue("gate_pass")
            self._last_gate_passed = passed_ok
            if self.event.kind == "parking":
                career_parking_err = float(c_snap.position) - float(self.event.distance)
                career_stopping_pct = min(1.0, max(0.0, float(c_snap.stopping_ticks) / 60.0))
        msg = (
            f"SNAP {wx:.4f} {wy:.4f} {wz:.4f} "
            f"{heading:.3f} {pitch:.3f} {roll:.3f} "
            f"{speed_kph:.2f} {gear} {rpm:.1f} "
            f"{progress:.2f} {goal:.1f} {elapsed:.3f} "
            f"{phase_code} {countdown_num} {gold_s:.1f} {silver_s:.1f} "
            f"{use_mph} {assists} {r:.4f} {g:.4f} {b:.4f} "
            f"{steer_val:.3f} {snap.collisions} "
            f"{vx:.3f} {vy:.3f} {vz:.3f} {sim_t:.4f} "
            f"{signed_speed_mps:.3f} {front_steer_deg:.2f} "
            f"{self._impact_intensity:.4f} {tire_slip:.4f} {lat_g:.4f} {long_g:.4f} "
            f"{throttle:.4f} {brake:.4f} "
            f"{career_start_prog:.3f} {career_gate_mask} {career_parking_err:.2f} {career_stopping_pct:.3f}\n"
        )
        self._send_bytes(msg.encode("ascii"))
        self._send_traffic(override_snap=snap, now=now)
        self._send_ghost()
        self._send_driving_status(now)
        self._send_weather(force=False, now=now)
        self._last_snap_t = now

    def _is_dynamic_weather_map(self) -> bool:
        # 全局动态天时气象已面向全部三大旗舰世界统一开启
        return True

    def _apply_weather_surface_friction(self, mu: float) -> None:
        sim = getattr(self.session, "simulation", None)
        if sim is None or not hasattr(sim, "set_surface_zones"):
            return
        if abs(mu - self._last_weather_mu) < 0.015:
            return
        self._last_weather_mu = float(mu)
        if mu >= 0.995:
            sim.set_surface_zones([])
        else:
            sim.set_surface_zones([
                {
                    "s_start": -1.0e8,
                    "s_end": 1.0e8,
                    "lat_min": -40.0,
                    "lat_max": 40.0,
                    "mu": float(mu),
                    "kind": 0,
                    "value": 0.0,
                }
            ])

    def _update_dynamic_weather(self, dt: float) -> WeatherSnapshot | None:
        if not self._is_dynamic_weather_map():
            if self._weather_was_active:
                self._weather_snapshot = None
                self._apply_weather_surface_friction(1.0)
            return None
        driving = self.session.phase in (Phase.COUNTDOWN, Phase.DRIVING)
        station_m = 0.0
        if driving:
            sim = self.session.simulation
            raw = getattr(sim, "_raw", None)
            if raw is not None:
                station_m = float(raw.road_s)
            else:
                p = self.session.current.player
                wx = float(p.position[0])
                wy = float(p.position[1]) + float(self.session.current.origin_y)
                station_m = self._project_progress(wx, wy, float(p.position[2]))
        snap = self._weather_director.update(dt, station_m=station_m, driving=driving)
        self._weather_snapshot = snap
        self._weather_dirty = True
        if driving:
            self._apply_weather_surface_friction(snap.asphalt_mu)
        return snap

    def _send_weather(self, *, force: bool = True, now: float | None = None) -> None:
        if self._is_dynamic_weather_map() and self._weather_snapshot is not None:
            ws = self._weather_snapshot
            if not force and self._weather_was_active:
                t_now = time.perf_counter() if now is None else now
                urgent = (
                    ws.chapter_index != self._last_weather_chapter
                    or ws.lightning_flash > 0.01
                )
                if not urgent and (not self._weather_dirty or (t_now - self._last_weather_send_t) < (1.0 / 15.0)):
                    return
                self._last_weather_send_t = t_now
            else:
                self._last_weather_send_t = time.perf_counter() if now is None else now
            self._last_weather_chapter = ws.chapter_index
            self._send_bytes(format_weather_packet(ws))
            self._weather_was_active = True
            self._weather_dirty = False
        elif self._weather_was_active:
            self._send_bytes(format_weather_packet(None))
            self._weather_was_active = False
            self._weather_dirty = False

    def _emit_toast(self, text: str) -> None:
        self._toast_seq += 1
        self._toast_text = text
        self.status_notice = text
        self._state_dirty = True

    def _controller_mode_label(self) -> str:
        return format_chassis_hud_label(self.vehicle.controller_profile)

    def _start_telemetry_recording(self, *, control_source: str = "human", emit_toast: bool = True) -> None:
        if self._telemetry_recorder is not None and self._stop_and_export_telemetry() is None:
            return
        design = vehicle_design(self.vehicle.design_id)
        from game_fast_backend import FastGameSimulation

        simulation = self.session.simulation
        road_seed = self.session.seed
        if isinstance(simulation, FastGameSimulation) and simulation.road_seed is not None:
            road_seed = simulation.road_seed
        self._telemetry_recorder = UE5TelemetryRecorder(
            vehicle_design_id=self.vehicle.design_id,
            vehicle_name=design.name,
            vehicle_config=self.session.vehicle_config,
            map_id=self.active_map.id,
            run_mode=self.run_mode,
            control_source=control_source,
            controller_profile=self.vehicle.controller_profile,
            road={"track": simulation.track, "shape": simulation.road_shape, "seed": road_seed},
        )
        self._telemetry_recording = True
        if emit_toast:
            self._emit_toast("开始录制遥测（按 F9 停止）")

    def _stop_and_export_telemetry(self, *, emit_toast: bool = True) -> Path | None:
        recorder = self._telemetry_recorder
        self._telemetry_recording = False
        self._state_dirty = True
        if recorder is None or recorder.frames < 2:
            self._telemetry_recorder = None
            if emit_toast:
                self._emit_toast("录制时间过短，未保存")
            return None
        try:
            folder = recorder.export(live_telemetry_root(self.data_root))
        except (OSError, ValueError) as exc:
            message = f"遥测导出失败，按 F9 重试：{exc}"
            if emit_toast:
                self._emit_toast(message)
            else:
                print(f"[UE5GameHost] {message}", file=sys.stderr, flush=True)
            return None
        self._telemetry_recorder = None
        self._last_telemetry_dir = str(folder)
        if emit_toast:
            self._emit_toast("遥测已保存，可在试验台回看")
        return folder

    def _ghost_physics_version(self) -> str:
        dll_path = SRC_DIR.parent / "native" / "fast_solver" / "fast_game_engine.dll"
        if not dll_path.is_file():
            dll_path = Path(__file__).resolve().parent / "native" / "fast_solver" / "fast_game_engine.dll"
        return compute_physics_version(
            dll_path if dll_path.is_file() else None,
            self.vehicle.design_id,
            self.session.vehicle_config,
        ) + "-steer-deg"

    def _current_ghost_event_id(self) -> str:
        return self.event.id if self.run_mode == "career" else ""

    def _current_ghost_time(self) -> float:
        if self.active_map.track == "coastal" and self.run_mode == "time_trial":
            return float(self.session.race.snapshot.elapsed)
        hw = self.session.highway.snapshot
        if hw.career is not None:
            return float(hw.career.elapsed)
        return float(hw.elapsed)

    def _record_ghost_step(self) -> None:
        if self._ghost_recorder is None or self.session.phase != Phase.DRIVING:
            return
        snap = self.session.current
        p = snap.player
        wx = float(p.position[0])
        wy = float(p.position[1]) + float(snap.origin_y)
        wheel_r = float(self.session.vehicle_config.wheel_radius)
        if p.wheels:
            wz = (sum(float(w.position[2]) for w in p.wheels) / len(p.wheels)) - wheel_r
        else:
            wz = float(p.position[2]) - float(self.session.vehicle_config.center_of_mass_height)
        self._ghost_recorder.append(
            self._current_ghost_time(),
            wx,
            wy,
            wz,
            float(p.heading),
            float(p.pitch),
            float(p.roll),
            p.steering,
            float(p.speed),
        )

    def _send_ghost(self) -> None:
        if self._active_ghost is not None and self.session.phase in (Phase.COUNTDOWN, Phase.DRIVING):
            sim_t = 0.0 if self.session.phase == Phase.COUNTDOWN else self._current_ghost_time()
            pose = self._active_ghost.pose_at(sim_t)
            if pose is not None:
                payload = (
                    f"GHOST 1 {pose.x:.3f} {pose.y:.3f} {pose.z:.3f} "
                    f"{pose.heading:.2f} {pose.pitch:.2f} {pose.roll:.2f} "
                    f"{pose.steer_deg:.2f} {pose.speed_mps:.2f} {self._active_ghost.design_id}\n"
                )
                if self._send_bytes(payload.encode("ascii")):
                    self._ghost_was_visible = True
                return
        if self._ghost_was_visible and self._send_bytes(b"GHOST 0\n"):
            self._ghost_was_visible = False

    def _send_driving_status(self, now: float) -> None:
        machine = self.driving.takeover
        signature = (self.session.phase, self.active_map.id, self._ai_xray_enabled, machine.state,
                     self.driving.ai_ready, machine.ai_allowed, self.driving.has_current_decision)
        if now - self._last_drvsys_t < 0.05 and signature == self._last_drvsys_signature:
            return
        self._last_drvsys_signature = signature
        self._last_drvsys_t = now
        status = self.driving.status()
        self._send_bytes((
            f"DRVSYS {status['control_state']} {status['blend_alpha']:.4f} "
            f"{status['shadow_steer']:.4f} {status['shadow_throttle']:.4f} {status['shadow_brake']:.4f} "
            f"{int(status['ai_ready'])} {int(status['ai_allowed'])}\n"
        ).encode("ascii"))

        xray_sent = False
        traj_sent = False
        if self._ai_xray_enabled and self.session.phase == Phase.DRIVING:
            packet = self.driving.build_xray_packet(self.active_map.name)
            if packet != "AIXRAY 0\n" and self._send_bytes(packet.encode("utf-8")):
                self._ai_xray_was_visible = True
                xray_sent = True
            mode, points = self.driving.build_traj_points()
            if points:
                coords = ";".join(f"{x:.3f},{y:.3f},{z:.3f}" for x, y, z in points)
                if self._send_bytes(f"ADTRAJ {mode} {len(points)}|{coords}\n".encode("ascii")):
                    self._adtraj_was_visible = True
                    traj_sent = True
        if not xray_sent and self._ai_xray_was_visible and self._send_bytes(b"AIXRAY 0\n"):
            self._ai_xray_was_visible = False
        if not traj_sent and self._adtraj_was_visible and self._send_bytes(b"ADTRAJ 0 0|\n"):
            self._adtraj_was_visible = False

    def _send_traffic(self, override_snap=None, now: float | None = None) -> None:
        """以 60 Hz 节拍（或数量/代数变化即时）发送交通车位姿、转向灯、双闪与刹车灯状态。"""
        snap = override_snap if override_snap is not None else self.session.current
        traffic = () if self.session.phase == Phase.MENU else snap.traffic
        if not traffic and not self._traffic_was_present:
            return
        t_now = time.perf_counter() if now is None else now
        t_len = len(traffic)
        gen_sum = sum(t.generation for t in traffic) if t_len else 0
        sig = (t_len, gen_sum)
        if sig == self._last_traf_sig and self._traffic_was_present and (t_now - self._last_traf_send_t) < (1.0 / 62.0):
            return
        self._last_traf_sig = sig
        self._last_traf_send_t = t_now
        origin_y = float(snap.origin_y)
        wheel_r = float(self.session.vehicle_config.wheel_radius)
        com_h = float(self.session.vehicle_config.center_of_mass_height)
        entries: list[str] = []
        for idx, t in enumerate(traffic):
            if not t.active:
                continue
            pos = t.position
            wx = pos[0]
            wy = pos[1] + origin_y
            if t.wheels:
                wz = (sum(w.position[2] for w in t.wheels) / len(t.wheels)) - wheel_r
            else:
                wz = pos[2] - com_h
            gen = t.generation
            model_idx = (idx + gen * 3) % 6
            skin_idx = (idx * 2 + gen + 1) % 6
            sig_l = 1 if (t.hazards or t.signal < 0) else 0
            sig_r = 1 if (t.hazards or t.signal > 0) else 0
            entries.append(
                f"{wx:.3f},{wy:.3f},{wz:.3f},"
                f"{t.heading:.2f},{t.pitch:.2f},{t.roll:.2f},"
                f"{t.speed:.2f},{model_idx},{skin_idx},{sig_l},{sig_r},{1 if t.braking else 0},"
                f"{gen * 32 + idx}"
            )
        if not entries:
            if self._traffic_was_present and self._send_bytes(b"TRAF 0|\n"):
                self._traffic_was_present = False
            return
        payload = f"TRAF {len(entries)}|{';'.join(entries)}\n"
        if self._send_bytes(payload.encode("ascii")):
            self._traffic_was_present = True

    def _start_run(
        self,
        mode: str,
        *,
        asphalt_mu: float = 1.0,
        wind: tuple[float, float, float] = (0.0, 0.0, 0.0),
        override_traffic: int | None = None,
    ) -> None:
        continue_recording = self._telemetry_recording
        if continue_recording:
            self._stop_and_export_telemetry()
        if mode == "time_trial" and self.active_map.track == "coastal":
            self.run_mode = "time_trial"
        elif mode == "endless":
            self.run_mode = "endless"
        elif mode == "distance_challenge":
            self.run_mode = "distance_challenge"
        elif mode == "free_drive":
            self.run_mode = "free_drive"
        else:
            self.run_mode = "career"
        self.music_preview = False
        self.result_summary = None
        self._result_recorded = False
        self._last_collisions = 0
        self.status_notice = ""
        self.session.phase = Phase.MENU
        self._apply_vehicle_settings()
        self.session.traffic_density = self.traffic_density
        self._run_traffic_density = self.traffic_density

        if self.run_mode == "career":
            self.active_map = resolve_map_spec(EVENT_MAP_ID[self.event.id])
            self.session.road_shape = self.event.shape
            ev_traffic = int(getattr(self.event, "traffic_count", 0))
            ev_start_s = float(getattr(self.event, "start_s", 0.0))
            self.session.start(
                self.event.seed,
                countdown=True,
                mode=GameMode.CAREER,
                track="endless",
                career_event_id=self.event.id,
                traffic_count=ev_traffic,
                start_s=ev_start_s,
            )
            ev_ch = getattr(self.event, "weather_chapter", None)
            self._weather_event_override = True
            if ev_ch is not None:
                self._weather_director.set_mode("locked", int(ev_ch), instant=True)
            else:
                self._weather_director.set_mode("auto", None, instant=False)
        elif self.run_mode == "time_trial":
            self.session.road_shape = self.active_map.road_shape
            self.session.start(
                self.active_map.seed,
                countdown=True,
                mode=GameMode.TIME_TRIAL,
                track="coastal",
            )
            if self._weather_event_override:
                self._weather_event_override = False
                self._weather_director.set_mode(self.settings_store.weather_mode, self.settings_store.weather_chapter, instant=True)
        elif self.run_mode == "endless":
            self.session.road_shape = self.active_map.road_shape
            self.session.start(
                self.active_map.seed,
                countdown=False,
                mode=GameMode.FREE_DRIVE,
                track="endless",
                traffic_count=override_traffic,
                asphalt_mu=asphalt_mu,
                wind=wind,
            )
            if self._weather_event_override:
                self._weather_event_override = False
                self._weather_director.set_mode(self.settings_store.weather_mode, self.settings_store.weather_chapter, instant=True)
        elif self.run_mode == "distance_challenge":
            self.session.road_shape = self.active_map.road_shape
            self.session.start(
                self.active_map.seed,
                countdown=True,
                mode=GameMode.DISTANCE_CHALLENGE,
                track="endless",
            )
            if self._weather_event_override:
                self._weather_event_override = False
                self._weather_director.set_mode(self.settings_store.weather_mode, self.settings_store.weather_chapter, instant=True)
        else:
            self.session.road_shape = self.active_map.road_shape
            # 繁华都会立交自由驾驶默认启用符合当前密度的三车道智能社会车流（避免空城），仍支持显式 traffic_count=0 覆盖
            default_free_traffic = (
                TRAFFIC_DENSITIES[self.traffic_density].cars
                if self.active_map.id == "metro-interchange"
                else 0
            )
            self.session.start(
                self.active_map.seed,
                countdown=False,
                mode=GameMode.FREE_DRIVE,
                track=self.active_map.track,
                traffic_count=default_free_traffic if override_traffic is None else override_traffic,
                asphalt_mu=asphalt_mu,
                wind=wind,
            )
            if self._weather_event_override:
                self._weather_event_override = False
                self._weather_director.set_mode(self.settings_store.weather_mode, self.settings_store.weather_chapter, instant=True)

        self._accum = 0.0
        self._sim_tick_count = 0
        self._impact_intensity = 0.0
        self._ai_assisted_run = False
        self._analog_controller.clear()
        self._human_controller = self.session.keyboard
        self._keyboard_override = False
        self._bind_driving_runtime(start_shadow=self.run_mode != "career")
        self.session.controller = self
        self._hard_override_pending = False
        if self.run_mode in ("career", "time_trial"):
            ev_id = self._current_ghost_event_id()
            gkey = self.ghost_store.ghost_key(self.active_map.id, self.run_mode, ev_id)
            self._active_ghost = self.ghost_store.load(
                gkey,
                map_id=self.active_map.id,
                run_mode=self.run_mode,
                event_id=ev_id,
                physics_version=self._ghost_physics_version(),
            )
            self._ghost_recorder = UE5GhostRecorder()
        else:
            self._active_ghost = None
            self._ghost_recorder = None
        self._last_tick_t = time.perf_counter()
        self.last_ctrl_time = self._last_tick_t
        self._last_weather_mu = -1.0
        if self._is_dynamic_weather_map():
            self._weather_snapshot = self._weather_director.snapshot
            self._apply_weather_surface_friction(self._weather_snapshot.asphalt_mu)
        self._last_gate_passed = 0
        if continue_recording and self._telemetry_recorder is None:
            self._start_telemetry_recording(emit_toast=False)
        self._play_cue("confirm")
        if isinstance(self.soundscape, Soundscape):
            self.soundscape.play_ignition()
        self._state_dirty = True

    def _restart_run(self) -> None:
        self._start_run(self.run_mode)

    def _pause(self) -> None:
        self._clear_driving_input()
        if self.session.physics_backend == "fast_cpp":
            self.session.simulation.clear_driver_input()
        self.session.pause()
        self._accum = 0.0
        self._play_cue("select")
        self._state_dirty = True

    def _resume(self) -> None:
        self.music_preview = False
        self.session.resume()
        self._last_tick_t = time.perf_counter()
        self._accum = 0.0
        self._play_cue("confirm")
        self._state_dirty = True

    def _recover(self) -> None:
        before_epoch = self.session.current.contact_epoch
        self.session.reset_player()
        snap = self.session.current
        blocked = "reset_blocked" in snap.events or (
            snap.contact_epoch == before_epoch and "player_reset" not in snap.events
        )
        self._impact_intensity = 0.0
        if blocked:
            self._emit_toast(self.session.notice or "附近暂时没有安全空位，请稍后再试")
        else:
            self._clear_driving_input()
            self._accum = 0.0
            if self._ghost_recorder is not None:
                self._ghost_recorder.invalidate()
            self._emit_toast(self.session.notice or "已复位至当前路段中心")
        if self.session.phase == Phase.RESULTS:
            self._handle_run_finished()
        self._send_snapshot()
        self._state_dirty = True

    def _return_to_menu(self) -> None:
        if self._telemetry_recording:
            self._stop_and_export_telemetry(emit_toast=False)
        self._clear_driving_input()
        self._ai_assisted_run = False
        self.session.controller = self.session.keyboard
        self._active_ghost = None
        self._ghost_recorder = None
        self._accum = 0.0
        self.session.phase = Phase.MENU
        self._apply_vehicle_settings()
        self._bind_driving_runtime()
        self.session.highway = HighwayRun()
        if self._weather_event_override:
            self._weather_event_override = False
            w_snap = self._weather_director.set_mode(
                self.settings_store.weather_mode,
                self.settings_store.weather_chapter,
                instant=True,
            )
            self._weather_snapshot = w_snap
            self._last_weather_mu = -1.0
            self._apply_weather_surface_friction(1.0)
            self._send_weather()
        self.music_preview = False
        self.result_summary = None
        self._result_recorded = False
        self.status_notice = ""
        self._play_cue("select")
        self._state_dirty = True

    def _record_career_result(self, c) -> dict:
        """全部 9 场生涯赛事在 UE5 独立版中完赛均真实写入 career.json，不因星级门槛吞掉首胜成绩或解锁提示。"""
        if not c.finished or not c.succeeded or not 1 <= c.stars <= 3:
            return {"credits": 0, "unlocked": (), "vehicles": (), "saved": True}
        return self.career.record(c)

    def _save_ghost_if_valid(self, elapsed: float) -> None:
        if self._ghost_recorder is None:
            return
        ev_id = self._current_ghost_event_id()
        gkey = self.ghost_store.ghost_key(self.active_map.id, self.run_mode, ev_id)
        lap = self._ghost_recorder.build(
            key=gkey,
            map_id=self.active_map.id,
            run_mode=self.run_mode,
            event_id=ev_id,
            design_id=self.vehicle.design_id,
            physics_version=self._ghost_physics_version(),
            seconds=elapsed,
        )
        if lap is None:
            return
        try:
            self.ghost_store.save(lap)
            self._active_ghost = lap
        except (OSError, ValueError):
            pass

    def _handle_run_finished(self) -> None:
        if self._result_recorded:
            return
        self._result_recorded = True
        ai_assisted = bool(self._ai_assisted_run)
        if self._telemetry_recording:
            self._stop_and_export_telemetry(emit_toast=False)
        self._clear_driving_input()
        self.session.controller = self.session.keyboard
        self._accum = 0.0

        if self.active_map.track == "coastal" and self.run_mode == "time_trial":
            race = self.session.race.snapshot
            succeeded = bool(race.finished and not race.invalidated)
            elapsed = float(race.last_lap if race.last_lap is not None else race.elapsed)
            if succeeded and not ai_assisted and (race.new_best or self._active_ghost is None):
                self._save_ghost_if_valid(elapsed)
            best_lap = None if race.best_lap is None else round(float(race.best_lap), 2)
            self._play_cue("success" if succeeded else "failure")
            reason = str(race.invalid_reason if race.invalidated else "完成滨海环岛计时圈")
            if ai_assisted:
                reason += "（AI 辅助局不计入人工最佳）"
            self.result_summary = {
                "succeeded": succeeded,
                "stars": 3 if succeeded and race.new_best else (2 if succeeded else 0),
                "elapsed": round(elapsed, 2),
                "distance": round(float(self.active_map.distance), 1),
                "reason": reason,
                "credits_earned": 0,
                "unlocked": [],
                "best_seconds": best_lap,
                "best_stars": 3 if best_lap is not None else 0,
                "ai_assisted": ai_assisted,
            }
            self._state_dirty = True
            return

        if self.run_mode == "distance_challenge":
            hw = self.session.highway.snapshot
            succeeded = bool(hw.succeeded)
            self._play_cue("success" if succeeded else "failure")
            stars = 3 if succeeded and hw.elapsed <= 140.0 else (2 if succeeded and hw.elapsed <= 180.0 else (1 if succeeded else 0))
            record_key = f"{self.active_map.id}:{self._run_traffic_density}"
            if succeeded and not ai_assisted:
                try:
                    self.distance_challenge.record(record_key, stars, hw.elapsed)
                except OSError:
                    self.status_notice = "挑战成绩未能保存，请检查存储目录"
            best_stars, best_seconds = self.distance_challenge.records.get(record_key, (0, None))
            reason = str(hw.reason or ("完成 5 公里无碰撞挑战" if succeeded else "5 公里无碰撞挑战结束"))
            if ai_assisted:
                reason += "（AI 辅助局不计入人工最佳）"
            self.result_summary = {
                "succeeded": succeeded,
                "stars": stars,
                "elapsed": round(float(hw.elapsed), 2),
                "distance": round(float(hw.distance), 1),
                "reason": reason,
                "credits_earned": 0,
                "unlocked": [],
                "best_seconds": None if best_seconds is None else round(best_seconds, 2),
                "best_stars": best_stars,
                "ai_assisted": ai_assisted,
            }
            self._state_dirty = True
            return

        hw = self.session.highway.snapshot
        c = hw.career
        if c is None:
            return
        reward_info = {"credits": 0, "unlocked": (), "vehicles": (), "saved": True}
        old_rec = self.career.course_record(self.event)
        if c.succeeded:
            is_new_best = old_rec is None or (int(c.stars), -float(c.elapsed)) > (
                int(old_rec["stars"]),
                -float(old_rec["seconds"]),
            )
            if not ai_assisted:
                reward_info = self._record_career_result(c)
                if is_new_best or self._active_ghost is None:
                    self._save_ghost_if_valid(float(c.elapsed))
            self._play_cue("success" if c.stars >= 2 else "finish")
        else:
            self._play_cue("failure")

        rec = self.career.course_record(self.event)
        reason = str(c.reason)
        if ai_assisted:
            reason += "（AI 辅助局不计入人工最佳）"
        self.result_summary = {
            "succeeded": bool(c.succeeded),
            "stars": int(c.stars),
            "elapsed": round(float(c.elapsed), 2),
            "distance": round(float(c.position), 1),
            "reason": reason,
            "credits_earned": int(reward_info["credits"]),
            "unlocked": list(reward_info["unlocked"]),
            "best_seconds": None if rec is None else round(float(rec["seconds"]), 2),
            "best_stars": 0 if rec is None else int(rec["stars"]),
            "ai_assisted": ai_assisted,
        }
        self._state_dirty = True

    def _is_career_weather_locked(self) -> bool:
        return (
            self.run_mode == "career"
            and self.session.phase in (Phase.COUNTDOWN, Phase.DRIVING, Phase.PAUSED)
        )

    def _apply_command(self, seq: int, cmd: dict) -> None:
        client_id = str(cmd.get("client_id", "")).strip()
        if client_id and client_id != self._client_instance_id:
            self._client_instance_id = client_id
            self.last_cmd_seq = 0
            self._seen_cmd_seqs.clear()
            self._last_driving_cfg_seq = 0
            self.last_action_seq = 0
        if seq > 0:
            ack_suffix = f" {self._host_instance_id}"
            self._send_bytes(f"CMDACK {seq}{ack_suffix}\n".encode("ascii"))
        if seq <= 0 or seq in self._seen_cmd_seqs or seq <= self.last_cmd_seq - 256:
            self._send_state()
            return
        self._seen_cmd_seqs.add(seq)
        if seq > self.last_cmd_seq:
            self.last_cmd_seq = seq
            cutoff = self.last_cmd_seq - 256
            if len(self._seen_cmd_seqs) > 256:
                self._seen_cmd_seqs = {item for item in self._seen_cmd_seqs if item > cutoff}
        op = cmd.get("op", "")
        self.status_notice = ""
        try:
            if op == "select_map":
                raw_map_id = str(cmd.get("map_id", ""))
                if raw_map_id in MAP_BY_ID or raw_map_id in LEGACY_MAP_ALIASES:
                    target_map = resolve_map_spec(raw_map_id)
                    if target_map.default_event_id:
                        self.event = EVENT_BY_ID[target_map.default_event_id]
                    if target_map.id != self.active_map.id or self.session.phase != Phase.MENU:
                        self._switch_menu_world(target_map)
                    self.status_notice = f"已切换地图：{target_map.name}"
                    self._play_cue("select")
                    self._state_dirty = True
                    self._send_snapshot()
            elif op == "select_event":
                raw_ev_id = str(cmd.get("event_id", ""))
                resolved_ev_id = resolve_ue5_event_id(raw_ev_id) if raw_ev_id else ""
                if resolved_ev_id in EVENT_BY_ID:
                    self.event = EVENT_BY_ID[resolved_ev_id]
                    target_map = resolve_map_spec(EVENT_MAP_ID[resolved_ev_id])
                    if target_map.id != self.active_map.id or self.session.phase != Phase.MENU:
                        self._switch_menu_world(target_map)
                    self.status_notice = f"已选择赛事：{self.event.name}"
                    self._play_cue("select")
                    self._state_dirty = True
                    self._send_snapshot()
            elif op == "start_career":
                raw_ev_id = str(cmd.get("event_id", ""))
                if raw_ev_id:
                    self.event = EVENT_BY_ID[resolve_ue5_event_id(raw_ev_id)]
                elif self.active_map.default_event_id and EVENT_MAP_ID.get(self.event.id) != self.active_map.id:
                    self.event = EVENT_BY_ID[self.active_map.default_event_id]
                self._start_run("career")
            elif op == "start_free_drive":
                raw_map_id = str(cmd.get("map_id", ""))
                if raw_map_id in MAP_BY_ID or raw_map_id in LEGACY_MAP_ALIASES:
                    self.active_map = resolve_map_spec(raw_map_id)
                req_traffic = cmd.get("traffic_count")
                override_t = max(0, min(18, _command_int(req_traffic))) if req_traffic is not None else None
                self._start_run("free_drive", override_traffic=override_t)
            elif op == "start_time_trial":
                raw_map_id = str(cmd.get("map_id", ""))
                if raw_map_id in MAP_BY_ID or raw_map_id in LEGACY_MAP_ALIASES:
                    cand = resolve_map_spec(raw_map_id)
                    if cand.track == "coastal":
                        self.active_map = cand
                if self.active_map.track != "coastal":
                    self.active_map = MAP_BY_ID["mountain-touge"]
                self._start_run("time_trial")
            elif op == "set_traffic_density":
                density = str(cmd.get("density", "normal"))
                if density in TRAFFIC_DENSITIES:
                    self.traffic_density = density
                    self.session.traffic_density = density
                    self.status_notice = f"车流密度已切换：{TRAFFIC_DENSITIES[density].label}（{TRAFFIC_DENSITIES[density].cars} 车）"
                    self._play_cue("select")
                    self._state_dirty = True
            elif op == "start_endless":
                raw_map_id = str(cmd.get("map_id", ""))
                if raw_map_id in MAP_BY_ID or raw_map_id in LEGACY_MAP_ALIASES:
                    self.active_map = resolve_map_spec(raw_map_id)
                req_density = str(cmd.get("traffic_density", ""))
                if req_density in TRAFFIC_DENSITIES:
                    self.traffic_density = req_density
                challenge = bool(cmd.get("challenge", False))
                self._start_run("distance_challenge" if challenge else "endless")
            elif op == "restart":
                self._restart_run()
            elif op == "pause":
                if self.session.phase in (Phase.DRIVING, Phase.COUNTDOWN):
                    self._pause()
            elif op == "resume":
                if self.session.phase == Phase.PAUSED:
                    self._resume()
            elif op == "recover":
                if self.session.phase == Phase.DRIVING:
                    self._recover()
            elif op == "set_driving_system":
                req_vid = cmd.get("vehicle_id")
                if seq < self._last_driving_cfg_seq or (req_vid is not None and str(req_vid) != self.vehicle.design_id):
                    self._state_dirty = True
                else:
                    profile = VehicleDrivingSystemProfile.from_dict(cmd["driving_system"])
                    self._save_driving_profile(profile)
                    self._last_driving_cfg_seq = seq
            elif op == "patch_driving_system":
                req_vid = cmd.get("vehicle_id")
                if seq < self._last_driving_cfg_seq or (req_vid is not None and str(req_vid) != self.vehicle.design_id):
                    self._state_dirty = True
                else:
                    patch = cmd.get("patch")
                    if not isinstance(patch, dict):
                        raise InvalidCommandValue("驾驶系统补丁必须是对象")
                    merged = dict(self.vehicle.driving_system)
                    merged_chassis = dict(merged.get("chassis", {}))
                    for k, v in patch.items():
                        if k == "chassis":
                            if not isinstance(v, dict):
                                raise InvalidCommandValue("底盘补丁必须是对象")
                            merged_chassis.update(v)
                            spec = get_chassis_spec(merged_chassis.get("mode", "stock_esc"), include_incompatible=True)
                            if spec is not None:
                                if spec.versions and merged_chassis.get("version") not in spec.versions:
                                    merged_chassis["version"] = spec.default_version
                                if spec.feedbacks and merged_chassis.get("feedback") not in spec.feedbacks:
                                    merged_chassis["feedback"] = spec.default_feedback
                        else:
                            merged[k] = v
                    merged["chassis"] = merged_chassis
                    profile = VehicleDrivingSystemProfile.from_dict(merged)
                    self._save_driving_profile(profile)
                    self._last_driving_cfg_seq = seq
            elif op == "apply_driving_preset":
                if seq < self._last_driving_cfg_seq:
                    self._state_dirty = True
                else:
                    profile = apply_preset(cmd["preset"], self.vehicle.driving_profile)
                    self._save_driving_profile(profile)
                    self._last_driving_cfg_seq = seq
            elif op == "refresh_driving_catalog":
                previous = self.driving
                key = previous.profile.driver_policy_id
                self.driving_catalog.refresh()
                if previous.entry != self.driving_catalog.strategies.get(key):
                    self._bind_driving_runtime(previous.profile)
                    machine = previous.takeover
                    if machine.ai_enabled and not self.driving.ai_ready:
                        self.driving.takeover = machine
                        self.driving.fail_next_tick(self.driving.blocked_reason)
                    elif machine.state == "BLENDING_TO_MANUAL":
                        self.driving.takeover = machine
                    elif machine.ai_enabled:
                        self.driving.toggle_ai()
                    elif machine.state == "SHADOW" and self.driving.ai_ready:
                        self.driving.toggle_shadow()
                    if not self.driving.ai_ready and (machine.ai_enabled or machine.state == "SHADOW"):
                        self._emit_toast(self.driving.blocked_reason)
                self._state_dirty = True
            elif op == "toggle_ai_xray":
                if self.session.phase in (Phase.COUNTDOWN, Phase.DRIVING):
                    self._ai_xray_enabled = not self._ai_xray_enabled
                    self._state_dirty = True
            elif op == "toggle_ai_shadow":
                self._toggle_ai(shadow=True)
            elif op == "cycle_weather":
                if self._is_career_weather_locked():
                    self._emit_toast("本场生涯赛事已锁定专属天时")
                else:
                    w_snap = self._weather_director.cycle_next_chapter()
                    self._weather_snapshot = w_snap
                    if not self._weather_event_override:
                        self.settings_store.weather_chapter = int(w_snap.chapter_index)
                        self.settings_store.save()
                    self._send_weather()
            elif op == "toggle_weather_lock":
                if self._is_career_weather_locked():
                    self._emit_toast("本场生涯赛事已锁定专属天时")
                else:
                    w_snap = self._weather_director.toggle_locked()
                    self._weather_snapshot = w_snap
                    if not self._weather_event_override:
                        self.settings_store.weather_mode = self._weather_director.mode
                        self.settings_store.weather_chapter = int(w_snap.chapter_index)
                        self.settings_store.save()
                    self._send_weather()
                    mode_lbl = f"已锁定天时：{w_snap.label}" if w_snap.locked else "已恢复自动天时"
                    self._emit_toast(mode_lbl)
            elif op == "set_weather_mode":
                if self._is_career_weather_locked():
                    self._emit_toast("本场生涯赛事已锁定专属天时")
                    self._state_dirty = True
                else:
                    req_mode = str(cmd.get("mode", "auto")).strip().lower()
                    req_ch = cmd.get("chapter")
                    ch_val = _command_int(req_ch) if req_ch is not None else None
                    instant = bool(cmd.get("instant", True))
                    persist = bool(cmd.get("persist", True))
                    w_snap = self._weather_director.set_mode(req_mode, ch_val, instant=instant)
                    self._weather_snapshot = w_snap
                    if persist and not self._weather_event_override:
                        self.settings_store.weather_mode = self._weather_director.mode
                        self.settings_store.weather_chapter = int(w_snap.chapter_index)
                        self.settings_store.save()
                    if self.session.phase in (Phase.COUNTDOWN, Phase.DRIVING):
                        self._apply_weather_surface_friction(w_snap.asphalt_mu)
                    self._send_weather()
                    self._state_dirty = True
                    if bool(cmd.get("toast", True)):
                        mode_lbl = f"锁定天时 · {w_snap.label}" if w_snap.locked else f"自动天时 · {w_snap.label}"
                        self._emit_toast(mode_lbl)
            elif op == "set_weather_chapter":
                if self._is_career_weather_locked():
                    self._emit_toast("本场生涯赛事已锁定专属天时")
                    self._state_dirty = True
                else:
                    ch_idx = _command_int(cmd.get("chapter", 0))
                    instant = bool(cmd.get("instant", True))
                    persist = bool(cmd.get("persist", True))
                    if "locked" in cmd:
                        self._weather_director.set_locked(bool(cmd.get("locked")))
                    w_snap = self._weather_director.set_chapter(ch_idx, instant=instant)
                    if bool(cmd.get("trigger_lightning", False)):
                        w_snap = self._weather_director.trigger_lightning_now(
                            azimuth_deg=float(cmd.get("lightning_azimuth", 4.0))
                        )
                    self._weather_snapshot = w_snap
                    if persist and not self._weather_event_override:
                        self.settings_store.weather_chapter = int(w_snap.chapter_index)
                        self.settings_store.save()
                    if self.session.phase in (Phase.COUNTDOWN, Phase.DRIVING):
                        self._apply_weather_surface_friction(w_snap.asphalt_mu)
                    self._send_weather()
                    if bool(cmd.get("toast", False)):
                        self._emit_toast(f"天时章节：{w_snap.label}")
            elif op == "toggle_ai":
                self._toggle_ai()
            elif op == "toggle_telemetry":
                if self._telemetry_recorder is not None:
                    self._stop_and_export_telemetry(emit_toast=True)
                elif self.session.phase in (Phase.COUNTDOWN, Phase.DRIVING, Phase.PAUSED):
                    self._start_telemetry_recording()
                else:
                    self._emit_toast("请先发车后再录制遥测")
            elif op == "set_telemetry":
                want = bool(cmd.get("enabled", False))
                if want and not self._telemetry_recording:
                    if self.session.phase in (Phase.COUNTDOWN, Phase.DRIVING, Phase.PAUSED):
                        self._start_telemetry_recording(control_source=str(cmd.get("control_source", "human")))
                elif not want and self._telemetry_recorder is not None:
                    self._stop_and_export_telemetry(emit_toast=True)
            elif op == "reload_workspace_vehicle":
                if self.session.phase != Phase.MENU:
                    self.status_notice = "请先返回车库，再同步座驾"
                else:
                    try:
                        reloaded = WorkspaceVehicle.load(self.workspace_path)
                    except (OSError, ValueError, KeyError, TypeError):
                        self.status_notice = "座驾读取失败，已保留当前车辆"
                    else:
                        if reloaded is None:
                            self.status_notice = "请先在试验台保存座驾"
                        else:
                            paint_index = saved_paint(self.garage_dir, reloaded.design_id)
                            self.vehicle = reloaded
                            self._switch_menu_world(self.active_map)
                            self.paint_index = paint_index
                            self.status_notice = f"已同步座驾 · {self._controller_mode_label()}"
                            self._send_snapshot()
                self._emit_toast(self.status_notice)
            elif op == "menu":
                self._return_to_menu()
            elif op == "ui_cue":
                cue = str(cmd.get("name", "select"))
                if cue in ("select", "confirm", "radio", "camera"):
                    self._play_cue(cue)
                return
            elif op == "horn":
                if isinstance(self.soundscape, Soundscape) and self.session.phase in (Phase.COUNTDOWN, Phase.DRIVING):
                    self.soundscape.play_horn()
                return
            elif op == "set_music_preview":
                self.music_preview = bool(cmd.get("enabled", False))
                return
            elif op == "select_car":
                design_id = str(cmd.get("design_id", ""))
                if self.session.phase != Phase.MENU:
                    raise ValueError("请先返回车库，再切换车辆")
                if design_id in CAR_BY_DESIGN and design_id != self.vehicle.design_id:
                    candidate = saved_vehicle(self.vehicle, design_id, self.garage_dir)
                    self.vehicle = select_vehicle(self.vehicle, candidate, self.garage_dir, self.workspace_path)
                    self.paint_index = saved_paint(self.garage_dir, self.vehicle.design_id)
                    self._switch_menu_world(self.active_map)
                    self.status_notice = f"已切换车辆：{CAR_BY_DESIGN[design_id].name}"
                    self._play_cue("car_rev")
                    self._state_dirty = True
                    self._send_snapshot()
            elif op == "select_paint":
                idx = _command_int(cmd.get("paint_index", 0))
                if not 0 <= idx < len(SKINS):
                    raise InvalidCommandValue
                save_paint(self.garage_dir, self.vehicle.design_id, idx)
                self.paint_index = idx
                self.status_notice = f"已更换车漆：{SKINS[idx].name}"
                self._play_cue("paint_spray")
                self._state_dirty = True
                self._send_snapshot()
            elif op == "reset_paint":
                idx = DEFAULT_PAINT.get(self.vehicle.design_id, 0)
                save_paint(self.garage_dir, self.vehicle.design_id, idx)
                self.paint_index = idx
                self.status_notice = f"已恢复原厂车漆：{SKINS[idx].name}"
                self._play_cue("paint_spray")
                self._state_dirty = True
                self._send_snapshot()
            elif op == "set_setup":
                key = str(cmd.get("key", ""))
                value = cmd.get("value")
                try:
                    val = float(value) if not isinstance(value, bool) else math.nan
                except (TypeError, ValueError, OverflowError) as exc:
                    raise InvalidCommandValue from exc
                if not math.isfinite(val):
                    raise InvalidCommandValue
                if key not in SETUP_BY_KEY and key not in ("power_pct", "mass_pct", "drag_pct"):
                    self.status_notice = "未知调校参数，未保存"
                    self._send_state()
                    return
                base_cfg = vehicle_design(self.vehicle.design_id).config
                if key == "power_pct":
                    pct = max(100.0, min(120.0, val)) / 100.0
                    new_cfg = replace(
                        self.vehicle.config,
                        torque_curve=tuple((rpm, torque * pct) for rpm, torque in base_cfg.torque_curve),
                    )
                    self.vehicle = install_tuning_config(self.vehicle, new_cfg, self.workspace_path, "动力")
                    self.status_notice = f"已调整发动机扭矩输出：{round(pct * 100)}%"
                elif key == "mass_pct":
                    pct = max(92.0, min(100.0, val)) / 100.0
                    new_inertia = (
                        None
                        if base_cfg.body_inertia is None
                        else tuple(v * pct for v in base_cfg.body_inertia)
                    )
                    new_cfg = replace(self.vehicle.config, mass=base_cfg.mass * pct, body_inertia=new_inertia)
                    self.vehicle = install_tuning_config(self.vehicle, new_cfg, self.workspace_path, "轻量化")
                    self.status_notice = f"已调整车身质量：{round(new_cfg.mass)} kg（{round(pct * 100)}%）"
                elif key == "drag_pct":
                    pct = max(88.0, min(100.0, val)) / 100.0
                    new_cfg = replace(self.vehicle.config, drag_coefficient=base_cfg.drag_coefficient * pct)
                    self.vehicle = install_tuning_config(self.vehicle, new_cfg, self.workspace_path, "空气动力")
                    self.status_notice = f"已调整风阻系数：{round(pct * 100)}%"
                elif key in SETUP_BY_KEY:
                    field = SETUP_BY_KEY[key]
                    clamped = max(float(field.low), min(float(field.high), val))
                    try:
                        self.vehicle = install_garage_setup(self.vehicle, {key: clamped}, self.workspace_path)
                        self.status_notice = f"已调整{field.title}：{clamped:g} {field.unit}".strip()
                    except ValueError as err:
                        err_text = str(err)
                        self.status_notice = "该车阻尼为原厂固定调校" if "非线性减振器" in err_text else err_text
                if self.session.phase == Phase.MENU:
                    self.session.set_vehicle_config(self.vehicle.config)
                self._play_cue("select")
                self._state_dirty = True
            elif op == "reset_factory":
                base_cfg = vehicle_design(self.vehicle.design_id).config
                if self.vehicle.config != base_cfg:
                    self.vehicle = WorkspaceVehicle(self.vehicle.design_id, base_cfg).with_driving_system(
                        self.vehicle.driving_profile
                    )
                    self.vehicle.save(self.workspace_path)
                    if self.session.phase == Phase.MENU:
                        self.session.set_vehicle_config(self.vehicle.config)
                self.status_notice = "已恢复原厂设定"
                self._play_cue("confirm")
                self._state_dirty = True
            elif op == "install_part":
                part_id = str(cmd.get("part_id", ""))
                part = next((p for p in PARTS if p.id == part_id), None)
                if part is not None and not is_part_installed(self.vehicle, part):
                    if part.topic == "tires":
                        self.vehicle = install_front_tire(self.vehicle, part.recipe, self.workspace_path)
                    elif part.topic == "brakes":
                        self.vehicle = install_brake_balance(self.vehicle, part.recipe, self.workspace_path)
                    else:
                        self.vehicle = install_career_part(self.vehicle, part.id, self.workspace_path)
                    if self.session.phase == Phase.MENU:
                        self.session.set_vehicle_config(self.vehicle.config)
                    self.status_notice = f"已装配：{part.name}"
                    self._play_cue("garage_wrench")
                    self._state_dirty = True
            elif op == "restore_stock":
                if tuning_previous_path(self.vehicle, self.workspace_path) is not None:
                    self.vehicle = restore_tuning(self.vehicle, self.workspace_path)
                    if self.session.phase == Phase.MENU:
                        self.session.set_vehicle_config(self.vehicle.config)
                    self.status_notice = "已撤销上一步调校"
                    self._play_cue("select")
                    self._state_dirty = True
            elif op == "set_driving_mode":
                profile = replace(self.vehicle.driving_profile, handling_mode=cmd["mode"], preset_name="custom")
                self._save_driving_profile(profile, validate=False)
            elif op in ("toggle_assist", "set_abs", "set_tcs", "set_esc"):
                which = cmd.get("assist") if op == "toggle_assist" else op.removeprefix("set_")
                if which not in ("abs", "tcs", "esc"):
                    raise InvalidCommandValue
                profile = self.vehicle.driving_profile
                if is_external_chassis_mode(profile.chassis.mode) and which in ("abs", "esc"):
                    spec = get_chassis_spec(profile.chassis.mode, include_incompatible=True)
                    toast = (
                        spec.takeover_toast
                        if spec is not None and spec.takeover_toast
                        else "当前已装配外部底盘控制器，ABS/ESC 由外置底盘接管"
                    )
                    self._emit_toast(toast)
                    self._send_state()
                    return
                field = f"{which}_enabled"
                enabled = not getattr(profile.chassis, field) if op == "toggle_assist" else cmd["enabled"]
                if type(enabled) is not bool:
                    raise InvalidCommandValue
                chassis = replace(profile.chassis, **{field: enabled})
                self._save_driving_profile(replace(profile, chassis=chassis, preset_name="custom"), validate=False)
            elif op == "toggle_unit":
                self.settings_store.speed_unit = "mph" if self.settings_store.speed_unit == "kmh" else "kmh"
                self.settings_store.save()
                self._play_cue("select")
                self._state_dirty = True
            elif op == "set_gameplay":
                fov = _command_int(cmd.get("fov", self.settings_store.fov))
                dynamic_fov = cmd.get("dynamic_fov", self.settings_store.dynamic_fov)
                if not isinstance(dynamic_fov, bool):
                    raise InvalidCommandValue
                self.settings_store.fov = max(60, min(82, fov))
                self.settings_store.dynamic_fov = dynamic_fov
                self.settings_store.save()
                self._play_cue("select")
                self._state_dirty = True
            elif op == "set_audio":
                master = max(0, min(100, _command_int(cmd.get("master", self.audio_store.master_volume))))
                effects = max(0, min(100, _command_int(cmd.get("effects", self.audio_store.effects_volume))))
                engine = max(0, min(100, _command_int(cmd.get("engine", self.audio_store.engine_volume))))
                music = max(0, min(100, _command_int(cmd.get("music", self.audio_store.music_volume))))
                ui_vol = max(0, min(100, _command_int(cmd.get("ui", self.audio_store.ui_volume))))
                radio = _command_int(cmd.get("radio", self.audio_store.radio_station)) % len(STATIONS)
                self.audio_store.save(
                    master_volume=master,
                    effects_volume=effects,
                    engine_volume=engine,
                    music_volume=music,
                    ui_volume=ui_vol,
                    radio_station=radio,
                )
                if self.soundscape is not None:
                    self.soundscape.set_volumes(
                        self.audio_store.master_volume,
                        self.audio_store.effects_volume,
                        self.audio_store.music_volume,
                        engine_volume=self.audio_store.engine_volume,
                        ui_volume=self.audio_store.ui_volume,
                    )
                    self.soundscape.music.select(self.audio_store.radio_station)
                self._play_cue("select")
                self._state_dirty = True
            elif op == "cycle_radio":
                step = _command_int(cmd.get("step", 1))
                self._cycle_radio(step)
            elif op == "next_track":
                step = _command_int(cmd.get("step", 1))
                self._next_track(step)
            elif op == "set_music_context":
                ctx = str(cmd.get("context", "home"))
                if ctx not in ("home", "garage", "briefing"):
                    raise InvalidCommandValue
                self.music_context = ctx
                if isinstance(self.soundscape, Soundscape):
                    self.soundscape.music.set_context(scene_context=ctx, map_id=self.active_map.id)
                self._state_dirty = True
            elif op == "toggle_mute":
                self._toggle_mute()
            elif op == "sync_state":
                self._state_dirty = True
            elif op == "quit":
                self.running = False
                return
        except InvalidCommandValue:
            self.status_notice = "参数数值无效，未保存"
        except (OSError, ValueError, TypeError, KeyError) as exc:
            self._emit_toast(f"操作失败：{exc}")
        self._send_state()
        self._send_driving_status(time.perf_counter())

    def _audio_radio_payload(self) -> dict[str, str]:
        if isinstance(self.soundscape, Soundscape):
            self.soundscape.music.set_context(scene_context=self.music_context, map_id=self.active_map.id)
            radio = self.soundscape.music.radio_info()
            scene = self.soundscape.music.scene_info()
            pos = f"{radio['track_index']}/{radio['track_count']}" if radio["track_count"] > 0 else ""
            scene_label = (
                f"{scene['display_name']} — {scene['track_author']}"
                if scene["active"] and scene["track_author"]
                else scene["display_name"]
            )
            return {
                "radio_name": radio["display_name"],
                "radio_station_name": radio["station_name"],
                "radio_track_title": radio["track_title"],
                "radio_track_author": radio["track_author"],
                "radio_track_pos": pos,
                "radio_tagline": radio["tagline"],
                "scene_music_label": scene_label,
            }
        station_name = STATIONS[self.audio_store.radio_station]
        return {
            "radio_name": station_name,
            "radio_station_name": station_name,
            "radio_track_title": "",
            "radio_track_author": "",
            "radio_track_pos": "",
            "radio_tagline": "",
            "scene_music_label": SCENE_LABELS.get(self.music_context, "海岸主页"),
        }

    def _cycle_radio(self, step: int = 1) -> None:
        next_station = (self.audio_store.radio_station + step) % len(STATIONS)
        self.audio_store.save(
            self.audio_store.master_volume,
            self.audio_store.effects_volume,
            music_volume=self.audio_store.music_volume,
            radio_station=next_station,
            engine_volume=self.audio_store.engine_volume,
            ui_volume=self.audio_store.ui_volume,
        )
        label = STATIONS[next_station]
        if isinstance(self.soundscape, Soundscape):
            self.soundscape.music.select(next_station)
            self.soundscape.music.set_context(scene_context=self.music_context, map_id=self.active_map.id)
            self.soundscape.cues.play("radio")
            label = self.soundscape.music.radio_info()["display_name"]
        self.status_notice = f"电台：{label}"
        self._state_dirty = True

    def _next_track(self, step: int = 1) -> None:
        if isinstance(self.soundscape, Soundscape):
            self.soundscape.music.set_context(scene_context=self.music_context, map_id=self.active_map.id)
            phase_val = self.session.phase.value
            if phase_val == "paused" and self.music_preview:
                info = self.soundscape.music.next_track(step, phase="paused", preview=True)
            else:
                info = self.soundscape.music.next_track(step, phase=phase_val, preview=self.music_preview)
            self.soundscape.cues.play("radio")
            if info["active"]:
                suffix = f" — {info['track_author']}" if info["track_author"] else ""
                self.status_notice = f"切歌：{info['display_name']}{suffix} ({info['track_index']}/{info['track_count']})"
            else:
                self.status_notice = "当前电台已关闭，按 N 开启电台"
        else:
            self.status_notice = f"电台：{STATIONS[self.audio_store.radio_station]}"
        self._state_dirty = True

    def _toggle_mute(self) -> None:
        self.muted = not self.muted
        if self.soundscape is not None:
            self.soundscape.set_muted(self.muted)
        self.status_notice = "已静音" if self.muted else "已恢复声音"
        self._state_dirty = True

    def _handle_action_flag(self, action_flag: int, action_seq: int) -> bool:
        """处理暂停/重开/原地安全复位；单调序号防乱序回放，若执行了原地复位则返回 True。"""
        if action_flag != 0 and action_seq > self.last_action_seq:
            self.last_action_seq = action_seq
            if action_flag == 1:
                if self.session.phase in (Phase.DRIVING, Phase.COUNTDOWN):
                    self._pause()
                elif self.session.phase == Phase.PAUSED:
                    self._resume()
            elif action_flag == 2 and self.session.phase in (
                Phase.DRIVING, Phase.COUNTDOWN, Phase.PAUSED, Phase.RESULTS
            ):
                self._restart_run()
            elif action_flag == 3 and self.session.phase == Phase.DRIVING:
                self._recover()
                return True
        return False

    def _apply_control(self, keys_mask: int, action_flag: int, action_seq: int) -> None:
        self.last_ctrl_time = time.perf_counter()
        self._control_link_timed_out = False
        self.ue_connected = True

        if keys_mask & 64:
            self._cycle_radio(1)
        if keys_mask & 128:
            self._toggle_mute()

        if self._handle_action_flag(action_flag, action_seq):
            return

        if self.session.phase in (Phase.DRIVING, Phase.COUNTDOWN):
            if self._human_controller is not self.session.keyboard:
                self.session.keyboard.direction = self._analog_controller.direction
                self._analog_controller.clear()
                self._human_controller = self.session.keyboard
            kb = self.session.keyboard
            for bit, key in KEY_BITS:
                if keys_mask & bit:
                    kb.press(key)
                else:
                    kb.release(key)
            if keys_mask & 16:
                kb.direction = -1
            if keys_mask & 32:
                kb.direction = 1
            self._override_ai(keys_mask, kb.sample(self.session.current, 0.0))

    def _apply_analog_control(
        self,
        throttle: float,
        brake: float,
        steer: float,
        action_flag: int,
        action_seq: int,
        keys_mask: int = 0,
    ) -> None:
        self.last_ctrl_time = time.perf_counter()
        self._control_link_timed_out = False
        self.ue_connected = True

        if keys_mask & 64:
            self._cycle_radio(1)
        if keys_mask & 128:
            self._toggle_mute()

        if self._handle_action_flag(action_flag, action_seq):
            return

        if self.session.phase in (Phase.DRIVING, Phase.COUNTDOWN):
            if self._human_controller is not self._analog_controller:
                direction = self.session.keyboard.direction
                self.session.keyboard.clear()
                self._analog_controller.direction = direction
                self._human_controller = self._analog_controller
            direction_override = -1 if (keys_mask & 16) else (1 if (keys_mask & 32) else None)
            self._analog_controller.set_analog(throttle, brake, steer, direction=direction_override)
            self._override_ai(keys_mask, self._analog_controller.sample(self.session.current, 0.0))

    def _override_ai(self, keys_mask: int, human: Control | None = None) -> None:
        self._keyboard_override = bool(keys_mask & 30)
        if self.driving.takeover.hard_override(human or Control(), keyboard_override=self._keyboard_override):
            self.driving.cancel("人工已接管驾驶")
            self._hard_override_pending = True
            self._play_cue("ai_disengage")
            self._emit_toast(self.driving.takeover.notice)

    def _poll_packets(self) -> None:
        while True:
            try:
                data, addr = self.sock.recvfrom(32768)
            except BlockingIOError:
                break
            except OSError:
                break
            if addr[0] != "127.0.0.1":
                continue
            try:
                text = data.decode("utf-8").strip()
                packet_kind = ""
                if text.startswith("CTRL "):
                    parts = text.split()
                    if len(parts) < 4:
                        continue
                    keys_mask, action_flag, action_seq = map(int, parts[1:4])
                    packet_kind = "CTRL"
                elif text.startswith("CTRLA "):
                    parts = text.split()
                    if len(parts) < 6:
                        continue
                    throttle, brake, steer = map(float, parts[1:4])
                    if not (math.isfinite(throttle) and math.isfinite(brake) and math.isfinite(steer)):
                        continue
                    action_flag, action_seq = map(int, parts[4:6])
                    keys_mask = int(parts[6]) if len(parts) >= 7 else 0
                    packet_kind = "CTRLA"
                elif text.startswith("CMD "):
                    _, seq_text, body = text.split(" ", 2)
                    seq = int(seq_text)
                    cmd = json.loads(body)
                    if not isinstance(cmd, dict):
                        continue
                    packet_kind = "CMD"
                else:
                    continue
            except (ValueError, RecursionError):
                continue

            self.ue_connected = True
            self.ue_addr = addr
            if packet_kind == "CTRL":
                self._apply_control(keys_mask, action_flag, action_seq)
            elif packet_kind == "CTRLA":
                self._apply_analog_control(throttle, brake, steer, action_flag, action_seq, keys_mask)
            else:
                self._apply_command(seq, cmd)
                if not self.running:
                    return

    def _step_driving_ticks(self, dt: float) -> tuple[int, float, tuple[ImpactEvent, ...]]:
        if time.perf_counter() - self.last_ctrl_time >= CONTROL_TIMEOUT_S:
            self._control_link_timed_out = True
            if self.driving.takeover.ai_enabled or self.driving.takeover.state != "MANUAL":
                self.driving.cancel("控制连接中断，已退出 AI 驾驶")
                self._emit_toast(self.driving.takeover.notice)
            self.session.keyboard.clear()
            self._analog_controller.set_analog(0., 0., 0.)
            self._keyboard_override = False
        self._accum += dt
        if self._accum > FIXED_DT * 6.0:
            self._accum = FIXED_DT * 4.0
        steps = 0
        impacts = []
        impact_peak = 0.0
        epoch = self.session.current.contact_epoch
        while self._accum >= FIXED_DT and steps < 4:
            before_tick = self.session.current.tick
            self.session.tick()
            snap = self.session.current
            if snap.contact_epoch != epoch:
                epoch = snap.contact_epoch
                impacts.clear()
                impact_peak = 0.0
            if snap.tick > before_tick:
                impacts.extend(snap.impacts)
                self._record_ghost_step()
                if self._telemetry_recording and self._telemetry_recorder is not None:
                    self._telemetry_recorder.append(
                        snap,
                        getattr(self.session.simulation, "last_vehicle_command", None),
                        policy_control=self.session.last_control,
                        asphalt_mu=(self.session.simulation.effective_asphalt_mu()
                                    if self.session.physics_backend == "fast_cpp" else None),
                        control_source=(
                            f"ai_{self.driving.profile.driver_policy_id}" if self.driving.takeover.ai_enabled
                            else f"assist_{self.driving.profile.assist_mode}" if self.driving.assist_active
                            else None
                        ),
                    )
            if "player_reset" in snap.events:
                self._impact_intensity = impact_peak = 0.0
            elif snap.tick > before_tick and snap.impacts:
                # 冲量换算为等效速度，8 m/s 对应满量程。
                impulse = max(impact.excess_impulse for impact in snap.impacts)
                impact_peak = max(impact_peak, min(1.0, impulse / (8.0 * self.session.vehicle_config.mass)))
            self._sim_tick_count += 1
            self._accum -= FIXED_DT
            steps += 1
            if self.session.phase == Phase.RESULTS:
                self._handle_run_finished()
                break

        if not steps:
            return 0, 0.0, ()
        if self.session.current.collisions != self._last_collisions:
            self._last_collisions = int(self.session.current.collisions)
            self._state_dirty = True
        diag = self.session.current.solver_diagnostics
        if diag.fail_count < self._last_solver_fail_count:
            self._last_solver_fail_count = 0
            self._last_solver_emergency_count = 0
        if (
            diag.emergency_damped_count > self._last_solver_emergency_count
            or diag.fail_count > self._last_solver_fail_count
        ):
            print(
                f"[UE5GameHost][SolverDiag] map={self.active_map.id} mode={self.run_mode} "
                f"tick={self.session.current.tick} substeps={diag.substep_count} "
                f"fails={diag.fail_count} half_retries={diag.half_step_retry_count} "
                f"emergency_damped={diag.emergency_damped_count} last_status={diag.last_status}",
                file=sys.stderr,
                flush=True,
            )
            self._last_solver_fail_count = diag.fail_count
            self._last_solver_emergency_count = diag.emergency_damped_count
        # 自由驾驶驶出非闭合道路延展段或倒车越界时平滑回到起点（闭合环岛与无限高速永不回绕）
        if (
            self.run_mode == "free_drive"
            and self.session.phase == Phase.DRIVING
            and self.active_map.wrap_max > 0.0
        ):
            p = self.session.current.player
            wx = float(p.position[0])
            wy = float(p.position[1]) + float(self.session.current.origin_y)
            s_now = self._project_progress(wx, wy, float(p.position[2]))
            if s_now >= self.active_map.wrap_max or s_now <= self.active_map.wrap_min:
                self._restart_run()
                self.status_notice = f"已驶完{self.active_map.name}全段，已回到起点继续巡游"
                self._state_dirty = True
                return steps, 0.0, ()
        return steps, impact_peak, tuple(impacts)

    def run(self) -> None:
        print(
            f"[CoastalDrive UE5 Host] Ready on UDP 127.0.0.1:{self.sim_port} -> UE5 :{self.ue_addr[1]} "
            f"(map={self.active_map.id}, event={self.event.id}, mode={self.run_mode}, "
            f"vehicle={self.vehicle.design_id}, physics={self.session.physics_backend}, "
            f"audio={'ON' if self.soundscape else 'OFF'})",
            flush=True,
        )
        try:
            while self.running:
                self._poll_packets()
                if not self.running:
                    break
                now = time.perf_counter()
                if now - self._last_parent_check_t >= 1.0:
                    self._last_parent_check_t = now
                    if self.parent_pid > 0 and not _is_parent_alive(self.parent_pid):
                        break

                if not self.ue_connected and now - self._last_hello_t >= 0.15:
                    self._last_hello_t = now
                    self._send_hello()

                dt = min(max(0.0, now - self._last_tick_t), 0.05)
                self._last_tick_t = now
                stepped, impact_peak, impacts = 0, 0.0, ()
                in_active_drive = self.session.phase in (Phase.COUNTDOWN, Phase.DRIVING)
                if in_active_drive:
                    stepped, impact_peak, impacts = self._step_driving_ticks(dt)
                self._weather_accum += dt
                weather_period = (1.0 / 30.0) if in_active_drive else 0.08
                if self._weather_accum >= weather_period or self._weather_snapshot is None:
                    weather_snap = self._update_dynamic_weather(self._weather_accum)
                    self._weather_accum = 0.0
                else:
                    weather_snap = self._weather_snapshot

                self._audio_accum += dt
                self._audio_pump_accum += dt
                if self.soundscape is not None and self.audio_base is not None:
                    cur_phase = self.session.phase
                    cur_epoch = int(self.session.current.contact_epoch)
                    audio_period = (1.0 / 30.0) if in_active_drive else (1.0 / 15.0)
                    need_audio = (
                        bool(impacts)
                        or cur_phase != self._last_audio_phase
                        or cur_epoch != self._last_audio_epoch
                        or self._audio_accum >= audio_period
                    )
                    if need_audio:
                        audio_dt = self._audio_accum
                        self._audio_accum = 0.0
                        self._last_audio_phase = cur_phase
                        self._last_audio_epoch = cur_epoch
                        snap_for_audio = (
                            replace(self.session.current, impacts=impacts)
                            if impacts
                            else self.session.current
                        )
                        self.soundscape.update(
                            snap_for_audio,
                            cur_phase,
                            self.session.last_control,
                            audio_dt=audio_dt,
                            countdown_ticks=self.session.countdown_ticks,
                            music_preview=self.music_preview,
                            weather=weather_snap,
                            scene_context=self.music_context,
                            map_id=self.active_map.id,
                        )
                        if bool(impacts) or self._audio_pump_accum >= 0.05:
                            self._audio_pump_accum = 0.0
                            self.audio_base.update()
                        if isinstance(self.soundscape, Soundscape):
                            rev = self.soundscape.music.track_change_revision
                            if rev != self._last_music_rev:
                                self._last_music_rev = rev
                                self._state_dirty = True

                if stepped or (now - self._last_snap_t >= 0.05):
                    self._send_snapshot(impact_peak)

                if self._state_dirty or (not self.ue_connected and now - self._last_state_t >= 0.5):
                    self._send_state()

                if not stepped:
                    if in_active_drive:
                        rem = FIXED_DT - self._accum
                        sleep_s = max(0.0005, min(0.007, rem - 0.0004)) if rem > 0.0008 else 0.0002
                    else:
                        sleep_s = 0.010
                    try:
                        select.select([self.sock], [], [], sleep_s)
                    except (OSError, ValueError):
                        time.sleep(sleep_s)
        except KeyboardInterrupt:
            pass
        except Exception:  # noqa: BLE001
            traceback.print_exc()
        finally:
            self.close()

    def close(self) -> None:
        try:
            if self._telemetry_recorder is not None:
                self._stop_and_export_telemetry(emit_toast=False)
            if self.soundscape is not None:
                self.soundscape.close()
            if self.audio_base is not None:
                self.audio_base.close()
        finally:
            try:
                self.session.close()
            except Exception as exc:  # noqa: BLE001
                print(f"[UE5GameHost] close session warning: {exc}", file=sys.stderr, flush=True)
            self.sock.close()
            if self._winmm_period_active and os.name == "nt":
                try:
                    ctypes.windll.winmm.timeEndPeriod(1)
                except OSError:
                    pass
                self._winmm_period_active = False


def main() -> None:
    parser = argparse.ArgumentParser(description="CoastalDrive UE5 120 Hz 权威后台宿主")
    parser.add_argument("--ue-port", type=int, default=28461, help="UE5 监听的本机 UDP 端口")
    parser.add_argument("--sim-port", type=int, default=0, help="本进程绑定的本机 UDP 端口（0=自动分配）")
    parser.add_argument("--parent-pid", type=int, default=0, help="UE5 主进程 PID，退出时自动关闭后台")
    parser.add_argument("--map", dest="map_id", default=None, help="目标地图 ID（见 UE5_MAPS）")
    parser.add_argument("--event", dest="event_id", default=None, help="目标生涯赛事 ID")
    parser.add_argument(
        "--run-mode",
        choices=VALID_RUN_MODES,
        default=None,
        help="运行模式（career / free_drive / time_trial / endless / distance_challenge）",
    )
    parser.add_argument(
        "--traffic-density",
        choices=VALID_TRAFFIC_DENSITIES,
        default="normal",
        help="无限高速 AI 车流密度（light=6车 / normal=12车 / busy=18车）",
    )
    parser.add_argument(
        "--physics-backend",
        choices=("auto", "fast_cpp", "reference"),
        default="auto",
        help="物理引擎后端（默认 auto 自动启用纯 C++20 高速求解器）",
    )
    parser.add_argument("--no-audio", action="store_true", help="禁用音频（用于自动化无头自检）")
    args = parser.parse_args()

    host = UE5GameHost(
        ue_port=args.ue_port,
        sim_port=args.sim_port,
        parent_pid=args.parent_pid,
        disable_audio=args.no_audio,
        map_id=args.map_id,
        event_id=args.event_id,
        run_mode=args.run_mode,
        traffic_density=args.traffic_density,
        physics_backend=args.physics_backend,
    )
    host.run()


if __name__ == "__main__":
    main()
