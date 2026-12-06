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
import socket
import sys
import tempfile
import time
import traceback
from dataclasses import dataclass, replace
from functools import cached_property, lru_cache
from pathlib import Path
from types import SimpleNamespace

import numpy as np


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

from ai.game_training import (
    ALGORITHMS,
    DURATIONS,
    EXPLORE_STDS,
    HIDDEN_DIMS,
    INIT_MODES,
    LEARNING_RATES,
    TRAFFIC_OPTIONS,
    GameAITraining,
)
from ai.grand_prix import GrandPrixEntrant, GrandPrixSession, RivalDueller
from ai.live_evolution import LiveEvolutionSession
from ai.observation import extract_observation_from_raw, extract_observation_from_snapshot
from ai.policy_runtime import (
    DEFAULT_AI_WEIGHTS_REL,
    AIController,
    MLPPolicyRuntime,
)
from ai.rule_policy import RuleBaselinePolicy
from ai.scenarios import (
    CHALLENGE_BY_ID,
    REWARD_PRESETS,
    SCENARIO_BY_ID,
    SURFACE_BY_ID,
    TACTICAL_COMMANDS,
    RewardConfig,
    scenario_catalog_payload,
)
from ai.xray import (
    compute_neural_short_trajectory,
    format_ai_xray_packet,
    record_reference_ghost_lap,
)
from audio.music import SCENE_LABELS, STATIONS
from career import CHAPTERS, EVENT_BY_ID, EVENTS, PARTS, CareerProgress
from career_courses import COURSES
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
from coastal_map import MAP_POINTS as COASTAL_MAP_POINTS
from coastal_map import map_length as coastal_map_length
from coastal_map import project as coastal_project
from controls import AnalogController
from driving_modes import DrivingMode
from dynamic_weather import DynamicWeatherDirector, WeatherSnapshot, format_weather_packet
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
from highway_run import TRAFFIC_DENSITIES
from impact_events import ImpactEvent
from paths import user_data
from race import GameMode
from session import Phase, Session
from settings import AudioSettingsStore, DrivingModeStore, GameSettingsStore
from simulation import FIXED_DT
from skins import SKINS
from soundscape import Soundscape
from tire_tuning import _install_config as install_tuning_config
from tire_tuning import install as install_front_tire
from tire_tuning import install_brakes as install_brake_balance
from tire_tuning import previous_path as tuning_previous_path
from tire_tuning import restore as restore_tuning
from ue5_ghost import UE5GhostLap, UE5GhostRecorder, UE5GhostStore, compute_physics_version
from ue5_telemetry import UE5TelemetryRecorder, live_telemetry_root
from vehicle_designs import vehicle_design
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
AMBER_TILE_ADVANCE_M = float(HighwayCurve(23, hills=True).advance)
VALID_TRAFFIC_DENSITIES = tuple(TRAFFIC_DENSITIES.keys())
VALID_RUN_MODES = ("career", "free_drive", "time_trial", "endless", "distance_challenge")

UE5_MAPS: tuple[UE5MapSpec, ...] = (
    UE5MapSpec(
        id="coast-club",
        name="沿海冲刺",
        theme="明媚海岸",
        subtitle="900 m 碧海悬崖组合弯 · 经典俱乐部赛段",
        ue_level="/Game/CoastSprint/CoastSprint",
        spline_name="CoastSprint",
        track="endless",
        road_shape="coast-club",
        seed=17,
        distance=900.0,
        category="赛季赛道",
        thumb="maps/coast-club.png",
        drive_tip="沿海崖路连续过弯，入弯前减速，车身回正后再加速。",
        default_event_id="coast-sprint",
        wrap_max=955.0,
    ),
    UE5MapSpec(
        id="ridge-club",
        name="金秋红叶山脊",
        theme="金秋云海",
        subtitle="1000 m 红叶盘山与双回头弯 · 谷底云海秋阳",
        ue_level="/Game/Maps/RidgeClub/RidgeClub",
        spline_name="RidgeClub",
        track="endless",
        road_shape="ridge-club",
        seed=0,
        distance=1000.0,
        category="赛季赛道",
        thumb="maps/ridge-club.png",
        drive_tip="山脊有两处回头弯，下坡提前减速，出弯再逐步加油。",
        default_event_id="ridge-run",
        wrap_max=1055.0,
    ),
    UE5MapSpec(
        id="coast-final",
        name="熔金晚霞海岬",
        theme="落日熔金",
        subtitle="1800 m 赤壁灯塔长距决赛 · 组合弯接双回头弯",
        ue_level="/Game/Maps/CoastFinal/CoastFinal",
        spline_name="CoastFinal",
        track="endless",
        road_shape="coast-final",
        seed=17,
        distance=1800.0,
        category="赛季赛道",
        thumb="maps/coast-final.png",
        drive_tip="海岬路段由组合弯接双回头弯，进窄弯前留出制动距离。",
        default_event_id="coastal-cup",
        wrap_max=1855.0,
    ),
    UE5MapSpec(
        id="budget-valley",
        name="翡翠晨雾幽谷",
        theme="晨雾清溪",
        subtitle="1000 m 山谷节奏下坡再爬坡 · 湿苔岩壁与谷底晨雾",
        ue_level="/Game/Maps/EmeraldValley/EmeraldValley",
        spline_name="EmeraldValley",
        track="endless",
        road_shape="budget-valley",
        seed=17,
        distance=1000.0,
        category="主题赛段",
        thumb="maps/budget-valley.png",
        drive_tip="山谷先下坡后爬坡，下坡提前收油，谷底入弯前把车速降稳。",
        default_event_id="",
        wrap_max=1055.0,
    ),
    UE5MapSpec(
        id="budget-bend",
        name="暖阳托斯卡纳花丘",
        theme="南欧暖阳",
        subtitle="1800 m 平路连弯极速换向 · 薰衣草花丘与柏树庄园",
        ue_level="/Game/Maps/TuscanBend/TuscanBend",
        spline_name="TuscanBend",
        track="endless",
        road_shape="budget-bend",
        seed=17,
        distance=1800.0,
        category="主题赛段",
        thumb="maps/budget-bend.png",
        drive_tip="花丘平路多连续反向弯，给下一次换向留出车道空间。",
        default_event_id="",
        wrap_max=1855.0,
    ),
    UE5MapSpec(
        id="coastal-loop",
        name="碧海白崖环岛",
        theme="地中海正午",
        subtitle="1.35 km 闭合海岛计时环路 · 白崖灯塔与宝石蓝海",
        ue_level="/Game/Maps/CoastalLoop/CoastalLoop",
        spline_name="CoastalLoop",
        track="coastal",
        road_shape="coastal",
        seed=0,
        distance=COASTAL_LOOP_LENGTH,
        category="环岛计时",
        thumb="maps/coastal-loop.png",
        drive_tip="沿海岛环路行驶，弯前减速，出弯车身回正后再加速。",
        default_event_id="",
        wrap_max=0.0,
    ),
    UE5MapSpec(
        id="expressway-morning",
        name="晴晨滨海高速",
        theme="晴晨海湾",
        subtitle="三车道滨海直道 · 车流巡航 / 5公里挑战",
        ue_level="/Game/Maps/ExpresswayMorning/ExpresswayMorning",
        spline_name="ExpresswayMorning",
        track="endless",
        road_shape="straight",
        seed=0,
        distance=5000.0,
        category="无限高速",
        thumb="maps/expressway-morning.png",
        drive_tip="晴晨高速为三车道直路，保持跟车距离，变道前留意相邻车道后方来车。",
        default_event_id="first-drive",
        wrap_max=0.0,
        tile_advance_m=1000.0,
        is_endless=True,
    ),
    UE5MapSpec(
        id="expressway-amber",
        name="暮金红岩高速",
        theme="暮金红岩",
        subtitle="山海起伏弯坡高速 · 暖琥珀晚霞 / 车流巡航 / 5公里挑战",
        ue_level="/Game/Maps/ExpresswayAmber/ExpresswayAmber",
        spline_name="ExpresswayAmber",
        track="endless",
        road_shape="hills",
        seed=23,
        distance=5000.0,
        category="无限高速",
        thumb="maps/expressway-amber.png",
        drive_tip="暮金高速有连续弯坡，进弯前收油，坡顶视线受限时多留跟车距离。",
        default_event_id="",
        wrap_max=0.0,
        tile_advance_m=AMBER_TILE_ADVANCE_M,
        is_endless=True,
    ),
    UE5MapSpec(
        id="four-seasons",
        name="四季山海长廊",
        theme="四季流转 · 风云山海",
        subtitle="春夏秋冬自然融洽切换 · 樱雨落叶 · 烈日夕阳 · 电闪雷鸣倾盆大雨",
        ue_level="/Game/Maps/FourSeasons/FourSeasons",
        spline_name="FourSeasons",
        track="endless",
        road_shape="hills",
        seed=53,
        distance=5000.0,
        category="无限高速",
        thumb="maps/four-seasons.png",
        drive_tip="四季风景与天时随里程自然流转：樱风初晴、烈日夕阳、电闪雷鸣大雨、金秋落叶与冬雪山海。驾驶期按 K 可切换下一天时。",
        default_event_id="",
        wrap_max=0.0,
        tile_advance_m=AMBER_TILE_ADVANCE_M,
        is_endless=True,
    ),
)
MAP_BY_ID: dict[str, UE5MapSpec] = {m.id: m for m in UE5_MAPS}

EVENT_MAP_ID: dict[str, str] = {
    "first-drive": "expressway-morning",
    "parking": "expressway-morning",
    "slalom": "expressway-morning",
    "coast-sprint": "coast-club",
    "ridge-run": "ridge-club",
    "coastal-cup": "coast-final",
}

DEFAULT_MAP_ID = "coast-club"
DEFAULT_EVENT_ID = "coast-sprint"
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
        self.last_action_seq = 0
        self.last_ctrl_time = time.perf_counter()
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
        self.mode_store = DrivingModeStore(self.data_root / "driving-mode.json")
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
        self._ai_enabled = False
        self._ai_policy_name = "rule"
        self._ai_controller: AIController | None = None
        self._ai_label = ""
        self._ai_assisted_run = False
        self._ai_weights_path = self._resolve_ai_weights_path()
        self.ai_training = GameAITraining(self.data_root / "ai-training", self._ai_weights_path)
        self._training_view = self.ai_training.view()
        self._last_training_check = 0.0
        self._training_trial = False
        self._trial_model: MLPPolicyRuntime | None = None
        self._training_trial_result: dict | None = None
        self._ai_xray_enabled = True
        self._ai_xray_was_visible = False
        self._adtraj_was_visible = False
        self._aighost_was_visible = False
        self._last_aighost_t = 0.0
        self._last_xray_t = 0.0
        self._last_xray_steer = 0.0
        self._trial_scenario_id = "expressway-amber"
        self._trial_surface_id = "dry"
        self._trial_driver_id = ""
        self._trial_duration_s = 30.0
        self._trial_reward_cfg = RewardConfig()
        self._trial_start_s = 0.0
        self._trial_prev_s = 0.0
        self._trial_progress_m = 0.0
        self._trial_start_sim_t = 0.0
        self._trial_ghost_label = ""
        self._trial_ghost_meta: dict | None = None
        self._last_human_input_t = 0.0
        self._active_trial_launch: dict | None = None
        self._active_demo_launch: dict | None = None
        self._demo_recording = False
        self._dagger_capturing = False
        self._dagger_ticks_left = 0
        self._demo_obs_buf: list = []
        self._demo_act_buf: list = []
        self._demo_is_dagger = False
        self._pending_demo_commits: list[tuple[list, list, bool, str, str, str]] = []
        self._last_demo_state_sync_t = 0.0
        # 3D 群车演化 / 赛道实时带教 / 6 车 AI 锦标赛 / 1v1 实体宿敌状态
        self._live_evo: LiveEvolutionSession | None = None
        self._grand_prix: GrandPrixSession | None = None
        self._rival_dueller: RivalDueller | None = None
        self._gp_result_recorded = False
        self._ai_coach_cmd = 0
        self._trial_style_preset = "balanced"
        self._ai_live_ring: list[tuple] = []
        self._ai_feedback_obs: list = []
        self._ai_feedback_act: list = []
        self._ai_feedback_w: list[float] = []
        self._inplace_teaching = False
        self._inplace_teach_obs: list = []
        self._inplace_teach_act: list = []
        self._inplace_ref_pts: list[tuple[float, float, float]] = []
        self._aifleet_was_visible = False
        self._aimark_was_visible = False
        self._adref_was_visible = False
        self._aievo_was_visible = False
        self._airace_was_visible = False
        self._aicoach_was_visible = False
        self._last_arena_pkt_t = 0.0
        self._arena_render_t = 0.0
        self._last_training_major_key: tuple | None = None
        self._last_training_elapsed_push_t = 0.0

        self.session = self._create_menu_session()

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
        self._last_snap_t = 0.0
        self._impact_intensity = 0.0
        self._traffic_was_present = False
        self._weather_director = DynamicWeatherDirector(seed=53)
        self._weather_snapshot: WeatherSnapshot | None = None
        self._weather_was_active = False
        self._last_weather_mu = 1.0
        self._last_parent_check_t = time.perf_counter()
        self._state_dirty = True
        self._winmm_period_active = False
        if os.name == "nt":
            try:
                if ctypes.windll.winmm.timeBeginPeriod(1) == 0:
                    self._winmm_period_active = True
            except OSError:
                pass

    @staticmethod
    def _resolve_ai_weights_path() -> Path:
        here = Path(__file__).resolve().parent
        bundled = here / DEFAULT_AI_WEIGHTS_REL
        if bundled.is_file():
            return bundled
        return here.parents[1] / DEFAULT_AI_WEIGHTS_REL

    def _enable_ai(self, policy_name: str | None = None) -> bool:
        if self.session.phase not in (Phase.DRIVING, Phase.COUNTDOWN):
            self._emit_toast("请先发车进入驾驶后再开启 AI 驾驶")
            return False
        if self._demo_recording:
            self._emit_toast("人工示范录制中，请亲自驾驶（按 Esc 暂停或返回工坊）")
            return False
        # 试跑途中手动救车后再按 T：先保存刚录制的纠错样本，再无缝交还给当前正在试跑的训练 AI
        if self._training_trial and self._trial_model is not None and policy_name is None:
            if self._dagger_capturing:
                added = self._commit_demo_buffer()
                self._dagger_capturing = False
                self._dagger_ticks_left = 0
                if added > 0:
                    toast = f"已保存 {added} 帧救车样本，并交还给当前训练 AI 驾驶"
                else:
                    toast = "已交还给当前训练 AI 驾驶"
            else:
                toast = "已交还给当前训练 AI 驾驶"
            self._install_ai("trained", self._trial_model, emit_toast=False)
            self._emit_toast(toast)
            return True
        previous = self._ai_policy_name if self._ai_policy_name != "trained" else "rule"
        chosen = previous if policy_name is None else str(policy_name).strip().lower()
        if chosen not in ("ppo", "rule"):
            self._emit_toast("未知 AI 驾驶策略")
            return False
        sim = self.session.simulation
        try:
            if chosen == "rule":
                policy = RuleBaselinePolicy(
                    vehicle_config=sim.config,
                    input_config=sim.input_config,
                    allow_lane_changes=sim.track == "endless",
                )
            else:
                policy = MLPPolicyRuntime.from_npz(self._ai_weights_path)
        except (FileNotFoundError, ValueError, OSError):
            self._ai_enabled = False
            self._ai_label = ""
            self._ai_controller = None
            self.session.keyboard.clear()
            self._analog_controller.clear()
            self.session.controller = self.session.keyboard
            self._emit_toast("AI 模型缺失或损坏，已保持人工驾驶")
            return False

        self._install_ai(chosen, policy)
        return True

    def _install_ai(self, chosen: str, policy: RuleBaselinePolicy | MLPPolicyRuntime, *, emit_toast: bool = True) -> None:
        sim = self.session.simulation
        self._ai_policy_name = chosen
        style_preset = self._trial_style_preset if chosen == "trained" else "balanced"
        self._ai_controller = AIController(
            sim.road,
            policy=policy,
            policy_name=chosen,
            sim=sim,
            style_preset=style_preset,
            coach_command=self._ai_coach_cmd if chosen == "trained" else 0,
            enable_style_modulation=(chosen == "trained"),
        )
        self._ai_controller.reset()
        self.session.keyboard.clear()
        self._analog_controller.clear()
        self.session.controller = self._ai_controller
        self._ai_enabled = True
        self._ai_assisted_run = True
        self._play_cue("ai_engage")
        # 滨海计时圈在 Session.tick 内保存，必须在当局第一次启用 AI 时关闭写榜。
        if self.run_mode == "time_trial":
            self.session.race.record_scores = False
            self.session.ghost_recording = None
        labels = {"ppo": "AI巡航 (PPO)", "rule": "AI巡航 (规则)", "trained": "训练策略试跑"}
        self._ai_label = labels[chosen]
        if self._ghost_recorder is not None:
            self._ghost_recorder.invalidate()
        if emit_toast:
            self._emit_toast("已开启 AI 驾驶（转向或刹车随时接管）")
        self._state_dirty = True

    def _ai_training_context(self) -> tuple:
        mode = self.mode_store.mode
        config = mode.configured_vehicle(
            self.mode_store.abs_enabled, self.mode_store.tcs_enabled, self.mode_store.esc_enabled,
            base_config=self.vehicle.config,
        )
        return config, mode.input_config, self.vehicle.controller_profile

    def _start_ai_training(self, cmd: dict) -> None:
        if self.session.phase != Phase.MENU:
            return
        duration = _command_int(cmd.get("duration", 60))
        traffic = _command_int(cmd.get("traffic", 6))
        rate = _command_int(cmd.get("rate", 1))
        explore = _command_int(cmd.get("explore", 1))
        hidden_dim = _command_int(cmd.get("hidden_dim", 96))
        scenario_id = str(cmd.get("scenario_id", "expressway-amber")).strip()
        surface_id = str(cmd.get("surface_id", "dry")).strip()
        algo = str(cmd.get("algo", "ppo")).strip().lower()
        init_mode = str(cmd.get("init_mode", "continue")).strip().lower()
        reward_preset = str(cmd.get("reward_preset", "balanced")).strip().lower()
        curriculum = bool(cmd.get("curriculum", False))
        use_demos = bool(cmd.get("use_demos", False))
        driver_id = cmd.get("driver_id")
        driver_name = cmd.get("driver_name")
        reward_weights = cmd.get("reward_weights")
        if reward_weights is not None and not isinstance(reward_weights, dict):
            raise InvalidCommandValue
        if (
            duration not in DURATIONS
            or traffic not in TRAFFIC_OPTIONS
            or rate not in range(len(LEARNING_RATES))
            or explore not in range(len(EXPLORE_STDS))
            or hidden_dim not in HIDDEN_DIMS
            or scenario_id not in SCENARIO_BY_ID
            or surface_id not in SURFACE_BY_ID
            or algo not in ALGORITHMS
            or init_mode not in INIT_MODES
        ):
            raise InvalidCommandValue
        if reward_preset not in REWARD_PRESETS and reward_preset != "custom":
            reward_preset = "balanced"
        if self.ai_training.start(
            duration,
            traffic,
            rate,
            self._ai_training_context(),
            scenario_id=scenario_id,
            surface_id=surface_id,
            algo=algo,
            hidden_dim=hidden_dim,
            init_mode=init_mode,
            explore_index=explore,
            curriculum=curriculum,
            use_demos=use_demos,
            reward_preset=reward_preset,
            reward_weights=reward_weights,
            driver_id=str(driver_id) if driver_id else None,
            driver_name=str(driver_name) if driver_name else None,
        ):
            self._training_trial_result = None
        elif init_mode != "continue" and not self.ai_training.is_busy():
            self._training_trial_result = {"notice": "车手名册已满，请继续培养现有车手，或移除一名车手后再新建"}
        self._state_dirty = True

    def _start_training_trial(self, cmd: dict | None = None) -> None:
        if self.session.phase != Phase.MENU:
            return
        spec = self.ai_training.best_trial_spec(self._ai_training_context())
        if spec is None:
            self._training_trial_result = {"notice": "请先用当前车辆完成至少一次评估"}
            self._state_dirty = True
            return
        cmd = cmd or {}
        model = spec["model"]
        sc_id = str(cmd.get("scenario_id") or spec["scenario_id"])
        if sc_id not in SCENARIO_BY_ID:
            sc_id = spec["scenario_id"]
        sf_id = str(cmd.get("surface_id") or spec["surface_id"])
        if sf_id not in SURFACE_BY_ID:
            sf_id = spec["surface_id"]
        sc = SCENARIO_BY_ID[sc_id]
        surf = SURFACE_BY_ID[sf_id]
        requested = cmd.get("traffic")
        if requested is None:
            requested = self.ai_training.view().get("traffic", spec["traffic"])
        traffic = max(0, min(18, _command_int(requested))) if sc.supports_traffic else 0
        self.ai_training.save_studio_prefs({"scenario_id": sc.id, "surface_id": surf.id})
        self.active_map = MAP_BY_ID[sc.map_id]
        self._commit_demo_buffer()
        self._trial_scenario_id = sc.id
        self._trial_surface_id = surf.id
        self._trial_driver_id = str(spec.get("driver_id", ""))
        self._trial_duration_s = float(sc.trial_seconds)
        self._trial_style_preset = str(cmd.get("reward_preset") or spec.get("reward_preset") or "balanced")
        self._ai_coach_cmd = 0
        self._inplace_teaching = False
        self._inplace_teach_obs.clear()
        self._inplace_teach_act.clear()
        self._inplace_ref_pts.clear()
        self._ai_live_ring.clear()
        self._ai_feedback_obs.clear()
        self._ai_feedback_act.clear()
        self._ai_feedback_w.clear()
        self._trial_reward_cfg = spec["reward_config"]
        self._training_trial_result = None
        run_mode = "endless" if self.active_map.is_endless else "free_drive"
        self._active_trial_launch = {
            "mode": run_mode, "training_traffic": traffic, "asphalt_mu": surf.asphalt_mu,
            "wind": surf.wind, "traffic_scenario": sc.traffic_scenario, "traffic_intensity": sc.traffic_intensity,
        }
        self._start_run(**self._active_trial_launch)
        self._trial_model = model
        # 生成同种子、同 540m 车流范围的对比幽灵车：支持名册对手 PK、规则基线或本轮训练前基线
        ghost_label = "规则基线"
        self._trial_ghost_meta = None
        try:
            opp_pref = str(cmd.get("ghost_opponent") or spec.get("ghost_opponent") or "auto")
            opp_model = spec.get("opponent_model")
            opp_label = str(spec.get("opponent_label") or "")
            base_model = spec.get("baseline_model")
            same_as_model = (
                base_model is not None
                and base_model.W0.shape == model.W0.shape
                and np.array_equal(base_model.W2, model.W2)
                and np.array_equal(base_model.b2, model.b2)
            )
            if opp_pref.startswith("driver:") and opp_model is not None:
                ref_policy = opp_model
                ghost_label = opp_label or "名册对手"
            elif opp_pref == "rule":
                ref_policy = RuleBaselinePolicy(
                    vehicle_config=self.session.vehicle_config,
                    input_config=self.session.driving_mode.input_config,
                    allow_lane_changes=bool(traffic > 0),
                )
            elif base_model is not None and not same_as_model:
                ref_policy = base_model
                ghost_label = "本轮训练前"
            else:
                ref_policy = RuleBaselinePolicy(
                    vehicle_config=self.session.vehicle_config,
                    input_config=self.session.driving_mode.input_config,
                    allow_lane_changes=bool(traffic > 0),
                )
            ghost_meta: dict = {}
            self._active_ghost = record_reference_ghost_lap(
                ref_policy,
                map_id=self.active_map.id,
                track=self.active_map.track,
                road_shape=self.active_map.road_shape,
                seed=self.active_map.seed,
                traffic_count=traffic,
                asphalt_mu=surf.asphalt_mu,
                wind=surf.wind,
                traffic_scenario=sc.traffic_scenario,
                traffic_intensity=sc.traffic_intensity,
                vehicle_design_id=self.vehicle.design_id,
                vehicle_config=self.session.vehicle_config,
                input_config=self.session.driving_mode.input_config,
                controller_profile=self.vehicle.controller_profile,
                duration_s=self._trial_duration_s,
                meta_out=ghost_meta,
            )
            self._trial_ghost_meta = ghost_meta if ghost_meta else None
            self._trial_ghost_label = ghost_label
        except (OSError, ValueError, RuntimeError):
            self._active_ghost = None
            self._trial_ghost_meta = None
            self._trial_ghost_label = ""

        self._install_ai("trained", model, emit_toast=False)
        self._emit_toast(
            f"{spec['driver_name']} Gen {spec['generation']} 试跑中 · {sc.short_name}/{surf.name}（幽灵：{ghost_label}）· 按 A/D/S 救车，按 T 交还 AI，按 Esc 返回"
        )

    def _start_demo_record(self, cmd: dict) -> None:
        if self.session.phase != Phase.MENU or self.ai_training.is_busy():
            return
        sc_id = str(cmd.get("scenario_id", "expressway-amber")).strip()
        sf_id = str(cmd.get("surface_id", "dry")).strip()
        if sc_id not in SCENARIO_BY_ID:
            sc_id = "expressway-amber"
        if sf_id not in SURFACE_BY_ID:
            sf_id = "dry"
        sc = SCENARIO_BY_ID[sc_id]
        surf = SURFACE_BY_ID[sf_id]
        req_traffic = _command_int(cmd.get("traffic", sc.default_traffic))
        traffic = max(0, min(18, req_traffic)) if sc.supports_traffic else 0
        self.active_map = MAP_BY_ID[sc.map_id]
        self._commit_demo_buffer()
        self._trial_scenario_id = sc.id
        self._trial_surface_id = surf.id
        self._trial_driver_id = str(self.ai_training.view().get("driver_id", ""))
        self._trial_duration_s = 60.0
        run_mode = "endless" if self.active_map.is_endless else "free_drive"
        self._active_demo_launch = {
            "mode": run_mode, "demo_recording": True, "asphalt_mu": surf.asphalt_mu, "wind": surf.wind,
            "traffic_scenario": sc.traffic_scenario, "traffic_intensity": sc.traffic_intensity, "override_traffic": traffic,
        }
        view = self.ai_training.view()
        self._trial_reward_cfg = RewardConfig.from_mapping(view["reward_weights"], preset=view.get("reward_preset", "balanced"))
        self._start_run(**self._active_demo_launch)
        self._emit_toast(f"人工示范录制中 · {sc.short_name}/{surf.name} · 按 Esc 暂停或返回工坊")

    def _commit_demo_buffer(self) -> int:
        # 先重试此前写盘失败而保留在队列中的完整批次（自带原车手/赛道/路面标签）
        total_added = 0
        while self._pending_demo_commits:
            batch = self._pending_demo_commits[0]
            try:
                total_added += self.ai_training.record_demo_samples(
                    batch[0], batch[1],
                    is_dagger=batch[2], scenario_id=batch[3], surface_id=batch[4], driver_id=batch[5],
                )
            except OSError as exc:
                print(f"[UE5GameHost] 重试保存待写示教批次失败：{exc}", file=sys.stderr, flush=True)
                self._emit_toast("示教样本保存失败，已保留待重试队列")
                if self._demo_obs_buf:
                    self._pending_demo_commits.append((
                        list(self._demo_obs_buf), list(self._demo_act_buf),
                        self._demo_is_dagger, self._trial_scenario_id, self._trial_surface_id,
                        self._trial_driver_id if self._demo_is_dagger else "",
                    ))
                    self._demo_obs_buf.clear()
                    self._demo_act_buf.clear()
                return -1
            self._pending_demo_commits.pop(0)
        if not self._demo_obs_buf:
            return total_added
        obs_batch = list(self._demo_obs_buf)
        act_batch = list(self._demo_act_buf)
        is_dag = self._demo_is_dagger
        sc_id = self._trial_scenario_id
        sf_id = self._trial_surface_id
        drv_id = self._trial_driver_id if is_dag else ""
        try:
            added = self.ai_training.record_demo_samples(
                obs_batch, act_batch,
                is_dagger=is_dag, scenario_id=sc_id, surface_id=sf_id, driver_id=drv_id,
            )
        except OSError as exc:
            # 写盘失败时移入独立待重试队列，避免后续接管清空缓冲造成样本丢失或异常击穿物理主循环
            self._pending_demo_commits.append((obs_batch, act_batch, is_dag, sc_id, sf_id, drv_id))
            self._demo_obs_buf.clear()
            self._demo_act_buf.clear()
            print(f"[UE5GameHost] 保存示教样本失败，已入待重试队列：{exc}", file=sys.stderr, flush=True)
            self._emit_toast("示教样本保存失败，已保留待重试队列（下次保存或退出时自动重试）")
            return -1
        self._demo_obs_buf.clear()
        self._demo_act_buf.clear()
        return total_added + added

    def _close_arena_modes(self, *, commit_evo: bool = True) -> None:
        """统一关闭 3D 群车演化、6 车锦标赛与 1v1 宿敌会话并清理 UE5 侧渲染实体。"""
        if self._live_evo is not None:
            evo = self._live_evo
            self._live_evo = None
            if commit_evo and evo._total_env_steps > 0:
                try:
                    res = self.ai_training.commit_live_evolution_result(
                        driver_id=evo.driver_id,
                        weights=evo.best_weights_dict(),
                        scenario_id=evo.scenario.id,
                        surface_id=evo.surface.id,
                        style_preset=evo.style_preset,
                        hidden_dim=evo.hidden_dim,
                        added_steps=evo._total_env_steps,
                        best_distance_m=evo.record_distance_m,
                        best_speed_kmh=evo.best_speed_kmh,
                        best_collisions=evo.best_collisions,
                        best_overtakes=evo.best_overtakes,
                        challenge_id=evo.challenge.id if evo.challenge is not None else "",
                        challenge_cleared=evo.challenge_cleared,
                        history_points=evo.history_points,
                    )
                    self._training_trial_result = {"notice": res["message"]}
                except (OSError, ValueError):
                    pass
            evo.close()
        if self._grand_prix is not None:
            gp = self._grand_prix
            self._grand_prix = None
            if gp.finished and not self._gp_result_recorded:
                self.ai_training.record_gp_standings(gp.standings())
                self._gp_result_recorded = True
            gp.close()
        if self._rival_dueller is not None:
            self._rival_dueller.close()
            self._rival_dueller = None
        self._inplace_teaching = False
        self._inplace_teach_obs.clear()
        self._inplace_teach_act.clear()
        self._inplace_ref_pts.clear()
        self._ai_coach_cmd = 0
        self._arena_render_t = 0.0
        self._send_clear_arena_packets()

    def _send_clear_arena_packets(self) -> None:
        if self._aifleet_was_visible and self._send_bytes(b"AIFLEET 0|\n"):
            self._aifleet_was_visible = False
        if self._aimark_was_visible and self._send_bytes(b"AIMARK 0|\n"):
            self._aimark_was_visible = False
        if self._adref_was_visible and self._send_bytes(b"ADREF 0|\n"):
            self._adref_was_visible = False
        if self._aievo_was_visible and self._send_bytes(b"AIEVO 0\n"):
            self._aievo_was_visible = False
        if self._airace_was_visible and self._send_bytes(b"AIRACE 0\n"):
            self._airace_was_visible = False
        if self._aicoach_was_visible and self._send_bytes(b"AICOACH 0\n"):
            self._aicoach_was_visible = False

    def _start_live_evolution(self, cmd: dict) -> None:
        if self.session.phase != Phase.MENU:
            return
        self.ai_training.stop()
        self._close_arena_modes(commit_evo=False)
        view = self.ai_training.view()
        challenge_id = str(cmd.get("challenge_id") or "").strip()
        ch = CHALLENGE_BY_ID.get(challenge_id) if challenge_id else None
        sc_id = ch.scenario_id if ch is not None else str(cmd.get("scenario_id") or view.get("scenario_id") or "coast-club")
        sf_id = ch.surface_id if ch is not None else str(cmd.get("surface_id") or view.get("surface_id") or "dry")
        if sc_id not in SCENARIO_BY_ID:
            sc_id = "coast-club"
        if sf_id not in SURFACE_BY_ID:
            sf_id = "dry"
        sc = SCENARIO_BY_ID[sc_id]
        style_preset = str(
            cmd.get("style_preset")
            or cmd.get("reward_preset")
            or (ch.recommended_style if ch is not None else view.get("reward_preset") or "balanced")
        )
        if style_preset not in REWARD_PRESETS:
            style_preset = "balanced"
        init_mode = str(cmd.get("init_mode") or (ch.default_init_mode if ch is not None else "continue"))
        traffic = ch.traffic if ch is not None else _command_int(cmd.get("traffic", view.get("traffic", sc.default_traffic)))
        population = max(4, min(14, _command_int(cmd.get("population", 12))))
        rec = self.ai_training.roster.active_record()
        base_policy = None
        if init_mode != "scratch":
            try:
                base_policy = self.ai_training.roster.load_policy(rec.driver_id)
            except (OSError, ValueError):
                base_policy = None
        vcfg, icfg, ctrl_prof = self._ai_training_context()
        self._live_evo = LiveEvolutionSession(
            driver_id=rec.driver_id,
            driver_name=rec.name,
            base_policy=base_policy,
            scenario_id=sc.id,
            surface_id=sf_id,
            traffic=traffic,
            style_preset=style_preset,
            init_mode=init_mode,
            hidden_dim=int(view.get("hidden_dim", rec.hidden_dim)),
            challenge_id=challenge_id,
            population=population,
            vehicle_config=vcfg,
            input_config=icfg,
            controller_profile=ctrl_prof,
        )
        self.active_map = MAP_BY_ID[sc.map_id]
        self.run_mode = "endless" if self.active_map.is_endless else "free_drive"
        self.session.phase = Phase.DRIVING
        self._training_trial = False
        self._ai_enabled = False
        self._training_trial_result = None
        self._arena_render_t = 0.0
        self._last_tick_t = time.perf_counter()
        self._play_cue("confirm")
        self._emit_toast(
            f"3D 群车演化开始 · {population} 车同屏（[1/2/3] 切倍速 · [Space] 暂停 · [C] 视角 · [Esc] 收兵保存）"
        )
        self._state_dirty = True

    def _start_ai_grand_prix(self, cmd: dict) -> None:
        if self.session.phase != Phase.MENU:
            return
        self.ai_training.stop()
        self._close_arena_modes(commit_evo=False)
        sc_id = str(cmd.get("scenario_id") or "coastal-loop").strip()
        sf_id = str(cmd.get("surface_id") or "dry").strip()
        if sc_id not in SCENARIO_BY_ID:
            sc_id = "coastal-loop"
        if sf_id not in SURFACE_BY_ID:
            sf_id = "dry"
        sc = SCENARIO_BY_ID[sc_id]
        vcfg, icfg, ctrl_prof = self._ai_training_context()
        entrants: list[GrandPrixEntrant] = []
        requested_ids = cmd.get("driver_ids")
        summaries = self.ai_training.roster.list_summaries()
        if isinstance(requested_ids, list) and requested_ids:
            pick_ids = [str(x) for x in requested_ids][:6]
        else:
            pick_ids = [s["driver_id"] for s in summaries[:4]]
        for idx, did in enumerate(pick_ids):
            rec = self.ai_training.roster.get(did)
            if rec is None:
                continue
            try:
                pol = self.ai_training.roster.load_policy(did)
            except (OSError, ValueError):
                continue
            entrants.append(
                GrandPrixEntrant(
                    entrant_id=f"drv-{idx}",
                    driver_id=rec.driver_id,
                    name=rec.name,
                    policy=pol,
                    style_preset=rec.reward_preset if rec.reward_preset in REWARD_PRESETS else "balanced",
                    skin_idx=idx % 6,
                    is_rule=False,
                )
            )
        # 自动补齐内置高水平对手至 6 车（规则大师 + 极速刷圈手 + 穿插狂魔 + 稳健老将），单车手也能爽看 6 车大战
        builtin_specs = [
            ("规则大师", "balanced", True),
            ("极速赤狐", "racer", False),
            ("穿插幽影", "weaver", False),
            ("稳健绅士", "cautious", False),
            ("海岸基准", "balanced", False),
        ]
        fallback_policy = None
        if self._ai_weights_path.is_file():
            try:
                fallback_policy = MLPPolicyRuntime.from_npz(self._ai_weights_path)
            except (OSError, ValueError):
                fallback_policy = None
        for b_name, b_style, b_is_rule in builtin_specs:
            if len(entrants) >= 6:
                break
            if b_is_rule or fallback_policy is None:
                pol = RuleBaselinePolicy(
                    vehicle_config=vcfg,
                    input_config=icfg,
                    allow_lane_changes=True,
                )
                is_r = True
            else:
                pol = fallback_policy
                is_r = False
            entrants.append(
                GrandPrixEntrant(
                    entrant_id=f"ai-{len(entrants)}",
                    driver_id="",
                    name=b_name,
                    policy=pol,
                    style_preset=b_style,
                    skin_idx=len(entrants) % 6,
                    is_rule=is_r,
                )
            )
        self._grand_prix = GrandPrixSession(
            entrants=entrants,
            scenario_id=sc.id,
            surface_id=sf_id,
            traffic=0 if not sc.supports_traffic else 6,
            vehicle_config=vcfg,
            input_config=icfg,
            controller_profile=ctrl_prof,
        )
        self._gp_result_recorded = False
        self.active_map = MAP_BY_ID[sc.map_id]
        self.run_mode = "endless" if self.active_map.is_endless else "free_drive"
        self.session.phase = Phase.DRIVING
        self._training_trial = False
        self._ai_enabled = False
        self._last_tick_t = time.perf_counter()
        self._play_cue("confirm")
        self._emit_toast(
            f"6 车 AI 锦标赛发车 · {sc.short_name}（[Tab] 切跟拍 · [C] 视角 · [1/2/3] 倍速 · [Esc] 返回）"
        )
        self._state_dirty = True

    def _start_ai_rival_1v1(self, cmd: dict) -> None:
        """1v1 实体宿敌挑战：玩家驾驶主车，选定自训 AI 在同赛道真车竞速。"""
        if self.session.phase != Phase.MENU:
            return
        self.ai_training.stop()
        self._close_arena_modes(commit_evo=False)
        view = self.ai_training.view()
        sc_id = str(cmd.get("scenario_id") or view.get("scenario_id") or "coastal-loop").strip()
        sf_id = str(cmd.get("surface_id") or view.get("surface_id") or "dry").strip()
        if sc_id not in SCENARIO_BY_ID:
            sc_id = "coastal-loop"
        if sf_id not in SURFACE_BY_ID:
            sf_id = "dry"
        sc = SCENARIO_BY_ID[sc_id]
        surf = SURFACE_BY_ID[sf_id]
        rec = self.ai_training.roster.active_record()
        vcfg, icfg, ctrl_prof = self._ai_training_context()
        try:
            pol = self.ai_training.roster.load_policy(rec.driver_id)
        except (OSError, ValueError):
            pol = RuleBaselinePolicy(vehicle_config=vcfg, input_config=icfg, allow_lane_changes=bool(sc.supports_traffic))
        traffic = sc.default_traffic if sc.supports_traffic else 0
        self.active_map = MAP_BY_ID[sc.map_id]
        run_mode = "endless" if self.active_map.is_endless else "free_drive"
        self._start_run(
            run_mode,
            override_traffic=traffic,
            asphalt_mu=surf.asphalt_mu,
            wind=surf.wind,
            traffic_scenario=sc.traffic_scenario,
            traffic_intensity=sc.traffic_intensity,
        )
        self._rival_dueller = RivalDueller(
            driver_id=rec.driver_id,
            name=rec.name,
            policy=pol,
            style_preset=rec.reward_preset if rec.reward_preset in REWARD_PRESETS else "balanced",
            scenario_id=sc.id,
            surface_id=sf_id,
            traffic=traffic,
            seed=self.active_map.seed,
            vehicle_config=vcfg,
            input_config=icfg,
            controller_profile=ctrl_prof,
        )
        self._emit_toast(f"1v1 宿敌对决开始！你的对手：{rec.name} (Gen {rec.generation}) · 亲自上阵飙车吧！")
        self._state_dirty = True

    def _set_ai_coach_command(self, cmd_code: int) -> None:
        code = max(0, min(4, int(cmd_code)))
        self._ai_coach_cmd = code
        if self._ai_controller is not None:
            self._ai_controller.coach_command = code
            self._ai_controller.enable_style_modulation = True
        label, desc = TACTICAL_COMMANDS.get(code, ("自主发挥", ""))
        self._emit_toast(f"赛道指令：{label}（{desc}）")
        self._play_cue("select")
        self._state_dirty = True

    def _record_live_feedback(self, kind: str) -> None:
        if not self._training_trial or not self._ai_live_ring:
            return
        recent = self._ai_live_ring[-40:]  # 最近 2 秒 (20 Hz * 2s)
        if kind == "praise":
            for obs, act in recent:
                self._ai_feedback_obs.append(obs)
                self._ai_feedback_act.append(act)
                self._ai_feedback_w.append(2.2)
            self._emit_toast(f"已夸奖漂亮操作（+{len(recent)} 帧强化正样本 · 按 Space 可原地吸收）")
        else:
            # 纠错标记：对失误前 2 秒给予温和回正减速纠偏目标，并提示玩家按 F 亲自示范
            for obs, act in recent:
                corr_steer = float(act[0]) * 0.55
                corr_accel = min(float(act[1]), -0.15)
                self._ai_feedback_obs.append(obs)
                self._ai_feedback_act.append([corr_steer, corr_accel])
                self._ai_feedback_w.append(1.4)
            self._emit_toast("已标记此处失误！按 [F] 亲自示范一遍，再按 [Space] 当场看 AI 复现")
        self._play_cue("select")

    def _start_inplace_teach(self) -> None:
        """零切图原地示范：在当前 3D 赛道直接交由玩家驾驶并画出发光青色参考线。"""
        if self.session.phase != Phase.DRIVING or not self._training_trial:
            return
        if self._inplace_teaching:
            self._finish_inplace_teach()
            return
        self._inplace_teaching = True
        self._inplace_teach_obs.clear()
        self._inplace_teach_act.clear()
        self._inplace_ref_pts.clear()
        self._dagger_capturing = False
        self._disable_ai(reason_toast="", capture_dagger=False)
        self._emit_toast("进入原地亲自示范！车尾正在绘制青色教学走线，跑 5~10 秒后按 [Space] 让 AI 当场学会并复现")
        self._play_cue("confirm")
        self._state_dirty = True

    def _finish_inplace_teach(self) -> None:
        """零切图原地 1 秒拟合：吸收示范与赞/踩样本并立即交还 AI 复现走线。"""
        if self.session.phase != Phase.DRIVING or not self._training_trial:
            return
        obs_all = list(self._inplace_teach_obs) + list(self._ai_feedback_obs)
        act_all = list(self._inplace_teach_act) + list(self._ai_feedback_act)
        w_all = [2.0] * len(self._inplace_teach_obs) + list(self._ai_feedback_w)
        self._inplace_teaching = False
        if len(obs_all) < 12:
            self._emit_toast("示范帧数还不够（至少开 2 秒以上），请先按 [F] 亲自开一段再按 [Space]")
            self._state_dirty = True
            return
        ok, new_model, msg = self.ai_training.quick_inplace_dagger_fit(
            driver_id=self._trial_driver_id,
            scenario_id=self._trial_scenario_id,
            surface_id=self._trial_surface_id,
            obs_batch=obs_all,
            act_batch=act_all,
            sample_weights=w_all,
        )
        self._inplace_teach_obs.clear()
        self._inplace_teach_act.clear()
        self._ai_feedback_obs.clear()
        self._ai_feedback_act.clear()
        self._ai_feedback_w.clear()
        if ok and new_model is not None:
            self._trial_model = new_model
            self._install_ai("trained", new_model, emit_toast=False)
            self._emit_toast(msg)
            self._play_cue("confirm")
        else:
            self._emit_toast(msg)
        self._state_dirty = True

    def _send_ai_arena_packets(self, now: float) -> None:
        """发送 AIFLEET / AIMARK / AIEVO / AIRACE / AICOACH / ADREF 实时数据包。"""
        fleet_entries: list[dict] = []
        if self._live_evo is not None:
            fleet_entries = self._live_evo.fleet_entries()
        elif self._grand_prix is not None:
            fleet_entries = self._grand_prix.fleet_entries()
        elif self._rival_dueller is not None and self.session.phase == Phase.DRIVING:
            fleet_entries = [self._rival_dueller.fleet_entry()]

        if fleet_entries:
            rows = []
            for e in fleet_entries[:16]:
                lbl = str(e.get("label", "")).replace("|", "/").replace(";", " ").replace(",", " ")[:18]
                rows.append(
                    f"{int(e['slot_id'])},{e['wx']:.3f},{e['wy']:.3f},{e['wz']:.3f},"
                    f"{e['heading']:.2f},{e['pitch']:.2f},{e['roll']:.2f},"
                    f"{e['speed']:.2f},{e['steer']:.2f},{int(e['role'])},{int(e['skin_idx'])},{lbl}"
                )
            pkt = f"AIFLEET {len(rows)}|{';'.join(rows)}\n"
            if self._send_bytes(pkt.encode("utf-8")):
                self._aifleet_was_visible = True
        elif self._aifleet_was_visible and self._send_bytes(b"AIFLEET 0|\n"):
            self._aifleet_was_visible = False

        if now - self._last_arena_pkt_t < 0.08:
            return
        self._last_arena_pkt_t = now

        # 3D 光门标线 (AIMARK)
        if self._live_evo is not None:
            markers = self._live_evo.gate_markers()
            if markers:
                m_rows = []
                for m in markers[:4]:
                    mlbl = str(m["label"]).replace("|", "/").replace(";", " ").replace(",", " ")
                    m_rows.append(
                        f"{int(m['kind'])},{m['wx']:.3f},{m['wy']:.3f},{m['wz']:.3f},"
                        f"{m['heading']:.2f},{m['dist_m']:.1f},{mlbl}"
                    )
                if self._send_bytes(f"AIMARK {len(m_rows)}|{';'.join(m_rows)}\n".encode()):
                    self._aimark_was_visible = True
            elif self._aimark_was_visible and self._send_bytes(b"AIMARK 0|\n"):
                self._aimark_was_visible = False

            evo_json = json.dumps(self._live_evo.hud_state(), ensure_ascii=False, separators=(",", ":"))
            if self._send_bytes(f"AIEVO {evo_json}\n".encode()):
                self._aievo_was_visible = True

            # 为群车演化领跑车下发 3D 预测轨迹带
            traj_mode, traj_pts = compute_neural_short_trajectory(
                self._live_evo.leader_sim(),
                self._live_evo.leader_action(),
                vehicle_config=self.session.vehicle_config,
                input_config=self.session.driving_mode.input_config,
            )
            pts_str = [f"{px:.3f},{py:.3f},{pz:.3f}" for px, py, pz in traj_pts]
            if self._send_bytes(f"ADTRAJ {traj_mode} {len(pts_str)}|{';'.join(pts_str)}\n".encode("ascii")):
                self._adtraj_was_visible = True
        else:
            if self._aimark_was_visible and self._send_bytes(b"AIMARK 0|\n"):
                self._aimark_was_visible = False
            if self._aievo_was_visible and self._send_bytes(b"AIEVO 0\n"):
                self._aievo_was_visible = False

        # 6 车锦标赛实时榜单 (AIRACE)
        if self._grand_prix is not None:
            gp_json = json.dumps(self._grand_prix.hud_state(), ensure_ascii=False, separators=(",", ":"))
            if self._send_bytes(f"AIRACE {gp_json}\n".encode()):
                self._airace_was_visible = True
        elif self._airace_was_visible and self._send_bytes(b"AIRACE 0\n"):
            self._airace_was_visible = False

        # 赛道实时带教状态条 (AICOACH) 与青色教学走线 (ADREF)
        if self._training_trial and self.session.phase == Phase.DRIVING:
            intent = ""
            if self._inplace_teaching:
                intent = f"正在绘制教学走线（已采 {len(self._inplace_teach_obs)} 帧）"
            elif self._ai_enabled and self._ai_controller is not None:
                intent = self._ai_controller.intent_label or self._ai_controller.status_label
            else:
                intent = "人工控车中 · 按 T 交还 AI"
            safe_intent = intent.replace("|", "/").replace("\n", " ")[:48]
            coach_pkt = (
                f"AICOACH 1|{self._ai_coach_cmd}|{int(self._inplace_teaching)}|"
                f"{len(self._inplace_teach_obs) + len(self._ai_feedback_obs)}|{safe_intent}\n"
            )
            if self._send_bytes(coach_pkt.encode("utf-8")):
                self._aicoach_was_visible = True
            if self._inplace_ref_pts:
                # 均匀抽样最多 36 个点下发发光青色参考走线
                pts = self._inplace_ref_pts
                step = max(1, len(pts) // 36)
                sampled = pts[::step][-36:]
                ref_str = ";".join(f"{x:.3f},{y:.3f},{z:.3f}" for x, y, z in sampled)
                if self._send_bytes(f"ADREF {len(sampled)}|{ref_str}\n".encode("ascii")):
                    self._adref_was_visible = True
            elif self._adref_was_visible and self._send_bytes(b"ADREF 0|\n"):
                self._adref_was_visible = False
        else:
            if self._aicoach_was_visible and self._send_bytes(b"AICOACH 0\n"):
                self._aicoach_was_visible = False
            if self._adref_was_visible and self._send_bytes(b"ADREF 0|\n"):
                self._adref_was_visible = False

    def _export_ai_lab_report(self, cmd: dict) -> None:
        if self.session.phase != Phase.MENU or self.ai_training.is_busy():
            return
        view = self.ai_training.view()
        sc_id = str(cmd.get("scenario_id") or view.get("scenario_id") or "expressway-amber")
        sf_id = str(cmd.get("surface_id") or view.get("surface_id") or "dry")
        if sc_id not in SCENARIO_BY_ID:
            sc_id = "expressway-amber"
        if sf_id not in SURFACE_BY_ID:
            sf_id = "dry"
        sc = SCENARIO_BY_ID[sc_id]
        traffic = _command_int(cmd.get("traffic", view.get("traffic", sc.default_traffic)))
        if self.ai_training.start_lab_export(
            live_telemetry_root(self.data_root), self._ai_training_context(),
            scenario_id=sc_id, surface_id=sf_id, traffic=traffic, vehicle_design_id=self.vehicle.design_id,
        ):
            self._training_trial_result = None
            self._state_dirty = True

    def _poll_ai_tasks(self) -> None:
        task = self.ai_training.take_task_notice()
        if task is not None:
            self._training_trial_result = {"notice": task["notice"]}
            self._emit_toast(task["toast"])
            self._state_dirty = True
        result = self.ai_training.take_lab_export_result()
        if result is None:
            return
        if "error" in result:
            notice = f"试验台对比导出失败：{result['error']}"
            self._training_trial_result = {"notice": notice}
            self._emit_toast(notice)
        else:
            folder = result["folder"]
            ai_s = result["report"]["ai_driver"]
            ru_s = result["report"]["rule_baseline"]
            self._last_telemetry_dir = str(folder)
            notice = (
                f"已导出试验台对比报告（AI {ai_s['distance_m']:.0f}m / g-g {ai_s['gg_utilization_pct']:.0f}% "
                f"vs 规则 {ru_s['distance_m']:.0f}m）：{folder.name}"
            )
            self._training_trial_result = {"notice": notice, "report_dir": str(folder)}
            self._emit_toast("AI vs 规则 120 Hz 试验台对比报告已导出")
        self._state_dirty = True

    def _disable_ai(
        self, *, reason_toast: str = "", restore_analog: bool = False, capture_dagger: bool = True,
    ) -> None:
        was_enabled = self._ai_enabled
        self._ai_enabled = False
        self._ai_label = ""
        if self._training_trial and was_enabled and capture_dagger:
            # 试跑期间人工介入：自动开启 6 秒 DAgger 救车示范采集，录完自动入库且绝不踢回菜单
            self._dagger_capturing = True
            self._dagger_ticks_left = round(6.0 / FIXED_DT)
            self._last_human_input_t = 0.0
            self._demo_is_dagger = True
            self._demo_obs_buf.clear()
            self._demo_act_buf.clear()
            reason_toast = "人工接管救车 · 自动录制纠错样本中（按 T 可随时交还 AI，按 Esc 暂停或返回工坊）"
        if self._ai_controller is not None:
            self._ai_controller.reset()
        self.session.keyboard.clear()
        self._analog_controller.clear()
        self.session.controller = self._analog_controller if restore_analog else self.session.keyboard
        if reason_toast and was_enabled:
            self._emit_toast(reason_toast)
        if was_enabled:
            self._play_cue("ai_disengage")
        self._state_dirty = True

    @staticmethod
    def _resolve_initial_selection(
        map_id: str | None,
        event_id: str | None,
        run_mode: str | None,
    ) -> tuple[UE5MapSpec, object, str]:
        chosen_event = EVENT_BY_ID.get(event_id) if event_id else None
        if map_id in MAP_BY_ID:
            chosen_map = MAP_BY_ID[map_id]
        elif chosen_event is not None:
            chosen_map = MAP_BY_ID[EVENT_MAP_ID[chosen_event.id]]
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
        session = Session(
            self.active_map.seed,
            track=self.active_map.track,
            road_shape=self.active_map.road_shape,
            driving_mode=self.mode_store.mode,
            abs_enabled=self.mode_store.abs_enabled,
            tcs_enabled=self.mode_store.tcs_enabled,
            esc_enabled=self.mode_store.esc_enabled,
            vehicle_config=self.vehicle.config,
            physics_workers=0,
            independent_clock=False,
            physics_backend=self.physics_backend,
            controller_profile=self.vehicle.controller_profile,
        )
        session.traffic_density = self.traffic_density
        session.phase = Phase.MENU
        return session

    def _switch_menu_world(self, map_spec: UE5MapSpec) -> None:
        """在菜单态同步物理世界到目标地图，供车库展台与后续起步使用。"""
        self.active_map = map_spec
        self.session.keyboard.clear()
        self.session.close()
        self.session = self._create_menu_session()
        self.result_summary = None
        self._result_recorded = False
        self._accum = 0.0
        self._sim_tick_count = 0

    def _menu_spawn_pose(self) -> tuple[float, float, float, float, float]:
        """返回当前地图菜单/车库展台的世界坐标 (wx, wy, wz, heading, pitch)。"""
        if self.active_map.track == "coastal":
            pt = COASTAL_MAP_POINTS[0]
            return float(pt.x), float(pt.y), float(pt.z), float(pt.heading), float(pt.grade)
        curve = self.session.simulation.road.curve
        if curve is not None:
            pt = curve.sample(8.0, 0.0)
            return float(pt.x), float(pt.y), float(pt.z), float(pt.heading), float(pt.grade)
        return 0.0, 8.0, 0.0, 0.0, 0.0

    def _project_progress(self, wx: float, wy: float) -> float:
        """将世界坐标 (wx, wy) 投影为沿当前道路的里程（米）。"""
        if self.active_map.track == "coastal":
            _, _, dist = coastal_project(wx, wy)
            return float(dist)
        curve = self.session.simulation.road.curve
        if curve is not None:
            return float(curve.project((wx, wy))[0])
        return float(wy)

    def _load_initial_vehicle(self) -> WorkspaceVehicle:
        try:
            loaded = WorkspaceVehicle.load(self.workspace_path)
            if loaded is not None:
                return loaded
        except (OSError, ValueError, KeyError, TypeError):
            pass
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
        self._send_bytes(f"HELLO {self.sim_port}\n".encode("ascii"))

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
                "start_progress": float(hw_snap.career.start_progress) if hw_snap.career is not None else 8.0,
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
                "driving_mode": self.mode_store.mode.value,
                "abs": self.mode_store.abs_enabled,
                "tcs": self.mode_store.tcs_enabled,
                "esc": self.mode_store.esc_enabled,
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
            "ai_enabled": bool(self._ai_enabled),
            "ai_policy": self._ai_policy_name,
            "ai_label": (
                self._ai_controller.status_label
                if self._ai_enabled and self._ai_controller is not None
                else self._ai_label
            ),
            "ai_assisted_run": bool(self._ai_assisted_run),
            "ai_xray_enabled": bool(self._ai_xray_enabled),
            "ai_demo_recording": bool(self._demo_recording),
            "ai_dagger_capturing": bool(self._dagger_capturing),
            "ai_demo_frames": len(self._demo_obs_buf),
            "ai_ghost_label": self._trial_ghost_label if self._training_trial else "",
            "ai_scenarios": scenario_catalog_payload(),
            "ai_training": self.ai_training.view(),
            "ai_training_trial": self._training_trial,
            "ai_training_result": self._training_trial_result,
            "ai_arena_mode": (
                "live_evo"
                if self._live_evo is not None
                else (
                    "grand_prix"
                    if self._grand_prix is not None
                    else ("rival_1v1" if self._rival_dueller is not None else "normal")
                )
            ),
            "ai_coach_cmd": int(self._ai_coach_cmd),
            "ai_inplace_teaching": bool(self._inplace_teaching),
        }

    def _send_state(self) -> None:
        payload = self._build_state_payload()

        def encode() -> bytes:
            return ("STATE " + json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")

        raw = encode()
        if len(raw) > 58000:
            training = payload["ai_training"]
            report = training.get("license_report")
            if isinstance(report, dict):
                items = report.get("items")
                training["license_report"] = {**report, "items": items[:2] if isinstance(items, list) else []}
            curves = ("points", "speed_points", "safety_points", "reward_points", "point_accepted")
            for key in curves:
                training[key] = training.get(key, [])[-16:]
            raw = encode()
            if len(raw) > 58000:
                training["license_report"] = None
                training["pk_report"] = None
                for key in curves:
                    training[key] = []
                raw = encode()
        self._state_dirty = len(raw) > 58000 or not self._send_bytes(raw)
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
        arena_paint_override: tuple[float, float, float] | None = None
        if self._live_evo is not None and self.session.phase != Phase.MENU:
            snap = self._live_evo.leader_snapshot()
            arena_paint_override = (0.96, 0.72, 0.12)  # 群车演化领跑冠军：耀金实体涂装
        elif self._grand_prix is not None and self.session.phase != Phase.MENU:
            snap = self._grand_prix.focused_snapshot()
            f_skin = self._grand_prix.focused_slot().entrant.skin_idx % len(SKINS)
            arena_paint_override = SKINS[f_skin].color
        else:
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
            arena_mult = (
                float(self._live_evo.speed_multiplier)
                if self._live_evo is not None
                else (float(self._grand_prix.speed_multiplier) if self._grand_prix is not None else 1.0)
            )
            vx, vy, vz = float(vel[0]) * arena_mult, float(vel[1]) * arena_mult, float(vel[2]) * arena_mult
            heading, pitch, roll = float(p.heading), float(p.pitch), float(p.roll)
            speed_kph, gear, rpm = abs(float(p.speed)) * 3.6, int(p.gear), float(p.rpm)
            hw = self.session.highway.snapshot
            if self.run_mode == "career" and self.active_map.track == "endless" and hw.career is not None:
                progress = max(0.0, float(hw.career.position))
                elapsed = max(0.0, float(hw.career.elapsed))
            elif self.run_mode in ("endless", "distance_challenge") and self.active_map.track == "endless":
                progress = max(0.0, float(hw.distance))
                elapsed = max(0.0, float(hw.elapsed))
            elif self.active_map.track == "coastal":
                if self.run_mode == "time_trial":
                    progress = max(0.0, float(self.session.race.distance))
                    elapsed = max(0.0, float(self.session.race.snapshot.elapsed))
                else:
                    progress = max(0.0, self._project_progress(wx, wy))
                    elapsed = max(0.0, float(self._sim_tick_count) * FIXED_DT)
            elif self._live_evo is not None:
                progress = max(0.0, float(self._live_evo.leader_slot().distance_m))
                elapsed = max(0.0, float(self._live_evo._gen_sim_time))
            elif self._grand_prix is not None:
                progress = max(0.0, float(self._grand_prix.focused_slot().distance_m))
                elapsed = max(0.0, float(self._grand_prix.elapsed_s))
            else:
                progress = max(0.0, self._project_progress(wx, wy))
                elapsed = max(0.0, float(hw.elapsed))

        if self._live_evo is not None:
            goal = float(self._live_evo.target_distance_m)
            gold_s = 0.0
            silver_s = 0.0
        elif self._grand_prix is not None:
            goal = float(self._grand_prix.race_distance_m)
            gold_s = 0.0
            silver_s = 0.0
        elif self.run_mode == "career":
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
        abs_active = any(brake.abs_active for brake in p.brake_states)
        tcs_active = bool(p.traction_state.active)
        esc_active = bool(p.stability_state.active)
        assists = (
            (1 if self.session.abs_enabled else 0)
            | (2 if abs_active else 0)
            | (4 if self.session.tcs_enabled else 0)
            | (8 if tcs_active else 0)
            | (16 if self.session.esc_enabled else 0)
            | (32 if esc_active else 0)
        )
        r, g, b = arena_paint_override if arena_paint_override is not None else SKINS[self.paint_index].color
        steer_val = float(p.steering)
        signed_speed_mps = 0.0 if self.session.phase == Phase.MENU else float(p.speed)
        front_steer_deg = 0.0 if self.session.phase == Phase.MENU else steer_val
        if (self._live_evo is not None or self._grand_prix is not None) and phase_code != 0:
            sim_t = float(self._arena_render_t)
        else:
            sim_t = float(self._sim_tick_count) * FIXED_DT
        if phase_code == 0:
            self._impact_intensity = 0.0
        else:
            # 45 ms 半衰期，让低于物理频率的渲染端也能读到冲击脉冲。
            decay = math.exp2(-(now - self._last_snap_t) / 0.045)
            self._impact_intensity = max(impact_peak, self._impact_intensity * decay)
        tire_slip = lat_g = long_g = throttle = brake = 0.0
        if phase_code == 2:
            tire_slip = min(1.0, max(
                (math.hypot(w.kappa or 0.0, math.sin(w.alpha or 0.0))
                 for w in p.wheel_dynamics if w.sample_support),
                default=0.0,
            ))
            lat_g = float(p.lateral_acceleration) / 9.80665
            long_g = float(p.acceleration) / 9.80665
            throttle = max(0.0, min(1.0, float(p.throttle)))
            brake = max(0.0, min(1.0, float(p.brake)))
        career_start_prog = 8.0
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
        self._send_traffic(override_snap=snap)
        self._send_ghost()
        self._send_ai_xray(now)
        self._send_ai_arena_packets(now)
        self._send_weather()
        self._last_snap_t = now

    def _is_dynamic_weather_map(self) -> bool:
        return self.active_map.id == "four-seasons"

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
            p = self.session.current.player
            wx = float(p.position[0])
            wy = float(p.position[1]) + float(self.session.current.origin_y)
            station_m = self._project_progress(wx, wy)
        snap = self._weather_director.update(dt, station_m=station_m, driving=driving)
        self._weather_snapshot = snap
        if driving and not self._training_trial:
            self._apply_weather_surface_friction(snap.asphalt_mu)
        return snap

    def _send_weather(self) -> None:
        if self._is_dynamic_weather_map() and self._weather_snapshot is not None:
            self._send_bytes(format_weather_packet(self._weather_snapshot))
            self._weather_was_active = True
        elif self._weather_was_active:
            self._send_bytes(format_weather_packet(None))
            self._weather_was_active = False

    def _emit_toast(self, text: str) -> None:
        self._toast_seq += 1
        self._toast_text = text
        self.status_notice = text
        self._state_dirty = True

    def _controller_mode_label(self) -> str:
        profile = self.vehicle.controller_profile
        if profile and profile.get("mode") == "coord_abs_dyc":
            return f"ABS-DYC {profile.get('version', 'v4.0')}"
        return "原厂 ESC"

    def _start_telemetry_recording(self, *, control_source: str = "human", emit_toast: bool = True) -> None:
        if self._telemetry_recorder is not None and self._stop_and_export_telemetry() is None:
            return
        design = vehicle_design(self.vehicle.design_id)
        self._telemetry_recorder = UE5TelemetryRecorder(
            vehicle_design_id=self.vehicle.design_id,
            vehicle_name=design.name,
            vehicle_config=self.session.vehicle_config,
            map_id=self.active_map.id,
            run_mode=self.run_mode,
            control_source=control_source,
            controller_profile=self.vehicle.controller_profile,
        )
        self._telemetry_recording = True
        if emit_toast:
            self._emit_toast("已开始录制 120 Hz 实驾遥测（按 F9 停止并导出）")

    def _stop_and_export_telemetry(self, *, emit_toast: bool = True) -> Path | None:
        recorder = self._telemetry_recorder
        self._telemetry_recording = False
        self._state_dirty = True
        if recorder is None or recorder.frames < 2:
            self._telemetry_recorder = None
            if emit_toast:
                self._emit_toast("已停止遥测录制（有效帧数不足，未导出）")
            return None
        try:
            folder = recorder.export(live_telemetry_root(self.data_root))
        except (OSError, ValueError) as exc:
            message = f"遥测导出失败，数据已保留，按 F9 重试：{exc}"
            if emit_toast:
                self._emit_toast(message)
            else:
                print(f"[UE5GameHost] {message}", file=sys.stderr, flush=True)
            return None
        self._telemetry_recorder = None
        self._last_telemetry_dir = str(folder)
        if emit_toast:
            self._emit_toast("实驾遥测已导出，可在试验台载入复盘")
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
        if self._training_trial:
            return max(0.0, float(self.session.current.time) - self._trial_start_sim_t)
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

    def _send_ai_xray(self, now: float) -> None:
        # 1) 试跑期间以 20 Hz 同步下发对比幽灵实时差值包（不受 Y 键透视开关影响）
        if self.session.phase == Phase.DRIVING and self._training_trial and self._trial_ghost_meta is not None:
            if now - self._last_aighost_t >= 0.05:
                self._last_aighost_t = now
                sim_t = self._current_ghost_time()
                meta = self._trial_ghost_meta
                g_times = meta["progress_times"]
                g_vals = meta["progress_vals"]
                ghost_m = float(np.interp(sim_t, g_times, g_vals)) if g_times else 0.0
                ego_m = float(self._trial_progress_m)
                delta_m = ego_m - ghost_m
                ended_flag = 0
                if sim_t >= float(meta["ended_s"]):
                    ended_flag = 2 if meta["ended_reason"] == "collision" else 1
                safe_lbl = (self._trial_ghost_label or "幽灵对手").replace("|", "/").replace("\n", " ")
                g_pkt = (
                    f"AIGHOST 1 {delta_m:.1f} {ended_flag} {float(meta['ended_distance_m']):.1f} "
                    f"{len(self._demo_obs_buf)} {safe_lbl}\n"
                )
                if self._send_bytes(g_pkt.encode("utf-8")):
                    self._aighost_was_visible = True
        elif self._aighost_was_visible and self._send_bytes(b"AIGHOST 0\n"):
            self._aighost_was_visible = False

        active = (
            self.session.phase == Phase.DRIVING
            and self._ai_xray_enabled
            and (self._ai_enabled or self._demo_recording or self._dagger_capturing)
        )
        if active:
            if now - self._last_xray_t < 0.05:
                return
            self._last_xray_t = now
            sim = self.session.simulation
            mu = float(getattr(sim, "asphalt_mu", 1.0)) if hasattr(sim, "_raw") else 1.0
            if self._ai_enabled and self._ai_controller is not None:
                # 严格绑定 AIController 同一 20 Hz 决策帧的观测与动作，杜绝时间错位
                if self._ai_controller.last_obs is not None:
                    obs = self._ai_controller.last_obs
                elif hasattr(sim, "_raw"):
                    obs = extract_observation_from_raw(sim._raw, sim.road)
                else:
                    obs = extract_observation_from_snapshot(self.session.current, sim.road)
                action = self._ai_controller.last_action
                steer_delta = float(self._ai_controller.last_steer_delta)
                label = self._ai_controller.status_label
            else:
                if hasattr(sim, "_raw"):
                    obs = extract_observation_from_raw(sim._raw, sim.road)
                else:
                    obs = extract_observation_from_snapshot(self.session.current, sim.road)
                ctrl = self.session.last_control
                action = [float(ctrl.steering), float(ctrl.throttle) - float(ctrl.brake)]
                steer_delta = float(action[0]) - self._last_xray_steer
                label = "DAgger 救车采集" if self._dagger_capturing else "人工示范录制"
            sc = SCENARIO_BY_ID.get(self._trial_scenario_id)
            sc_name = sc.short_name if sc is not None else self.active_map.name
            pkt = format_ai_xray_packet(
                obs,
                action,
                label,
                sc_name,
                self._trial_reward_cfg,
                mu,
                dagger_frames=len(self._demo_obs_buf),
                demo_recording=(self._demo_recording or self._dagger_capturing),
                has_traffic=bool(self.session.current.traffic),
                steer_delta=steer_delta,
            )
            self._last_xray_steer = float(action[0])
            if self._send_bytes(pkt.encode("utf-8")):
                self._ai_xray_was_visible = True
            # 同步下发 3D 预测路径带：规则策略按目标车道画平滑线，神经网络策略由实时转向/油门运动学前瞻积分
            if self._ai_enabled:
                if self._ai_controller is not None and isinstance(self._ai_controller.policy, RuleBaselinePolicy):
                    snap = self.session.current
                    if hasattr(sim, "_raw"):
                        s0 = float(sim._raw.road_s)
                        d0 = float(sim._raw.road_lateral)
                    else:
                        s0, d0 = sim.road.project((float(snap.player.position[0]), float(snap.player.position[1])))
                    spd = max(4.0, abs(float(snap.player.speed)))
                    lane_centers = (-4.5, 0.0, 4.5)
                    t_lane = self._ai_controller.policy._target_lane
                    target_d = lane_centers[t_lane] if (t_lane is not None and 0 <= t_lane < len(lane_centers)) else d0
                    act_accel = float(action[1]) if len(action) >= 2 else 0.0
                    traj_mode = 2 if act_accel < -0.45 else (1 if abs(target_d - d0) > 1.35 else 0)
                    pts_str: list[str] = []
                    for k in range(1, 13):
                        u = k / 12.0
                        smooth = u * u * (3.0 - 2.0 * u)
                        sk = s0 + spd * (k * 0.16)
                        dk = d0 + (target_d - d0) * smooth
                        pt = sim.road.sample_lateral(sk, dk) if hasattr(sim.road, "sample_lateral") else sim.road.curve.sample(sk, dk)
                        pts_str.append(f"{float(pt.x):.3f},{float(pt.y):.3f},{float(pt.z):.3f}")
                else:
                    traj_mode, traj_pts = compute_neural_short_trajectory(
                        sim,
                        action,
                        vehicle_config=self.session.vehicle_config,
                        input_config=self.session.driving_mode.input_config,
                    )
                    pts_str = [f"{px:.3f},{py:.3f},{pz:.3f}" for px, py, pz in traj_pts]
                if self._send_bytes(f"ADTRAJ {traj_mode} {len(pts_str)}|{';'.join(pts_str)}\n".encode("ascii")):
                    self._adtraj_was_visible = True
            elif self._adtraj_was_visible and self._send_bytes(b"ADTRAJ 0 0|\n"):
                self._adtraj_was_visible = False
            return
        if self._ai_xray_was_visible and self._send_bytes(b"AIXRAY 0\n"):
            self._ai_xray_was_visible = False
        if self._adtraj_was_visible and self._send_bytes(b"ADTRAJ 0 0|\n"):
            self._adtraj_was_visible = False

    def _send_traffic(self, override_snap=None) -> None:
        """与 SNAP 同频发送交通车位姿、转向灯、双闪与刹车灯状态。"""
        snap = override_snap if override_snap is not None else self.session.current
        traffic = () if self.session.phase == Phase.MENU else snap.traffic
        if not traffic and not self._traffic_was_present:
            return
        origin_y = float(snap.origin_y)
        wheel_r = float(self.session.vehicle_config.wheel_radius)
        com_h = float(self.session.vehicle_config.center_of_mass_height)
        entries: list[str] = []
        for idx, t in enumerate(traffic):
            if not t.active:
                continue
            wx = float(t.position[0])
            wy = float(t.position[1]) + origin_y
            if t.wheels:
                wz = (sum(float(w.position[2]) for w in t.wheels) / len(t.wheels)) - wheel_r
            else:
                wz = float(t.position[2]) - com_h
            model_idx = (idx + int(t.generation) * 3) % 6
            skin_idx = (idx * 2 + int(t.generation) + 1) % 6
            sig_l = 1 if (t.hazards or t.signal < 0) else 0
            sig_r = 1 if (t.hazards or t.signal > 0) else 0
            entries.append(
                f"{wx:.3f},{wy:.3f},{wz:.3f},"
                f"{float(t.heading):.2f},{float(t.pitch):.2f},{float(t.roll):.2f},"
                f"{float(t.speed):.2f},{model_idx},{skin_idx},{sig_l},{sig_r},{int(t.braking)},"
                f"{int(t.generation) * 32 + idx}"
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
        training_traffic: int | None = None,
        asphalt_mu: float = 1.0,
        wind: tuple[float, float, float] = (0.0, 0.0, 0.0),
        traffic_scenario: int = 0,
        traffic_intensity: float = 0.0,
        override_traffic: int | None = None,
        demo_recording: bool = False,
    ) -> None:
        dagger_commit_failed = False
        if self._dagger_capturing:
            dagger_commit_failed = self._commit_demo_buffer() < 0
        self.ai_training.stop()
        self._close_arena_modes(commit_evo=False)
        self._training_trial = training_traffic is not None
        self._demo_recording = demo_recording
        self._dagger_capturing = False
        self._dagger_ticks_left = 0
        if not dagger_commit_failed:
            self._demo_is_dagger = False
            self._demo_obs_buf.clear()
            self._demo_act_buf.clear()
        if not self._training_trial:
            self._active_trial_launch = None
            self._trial_model = None
            self._trial_ghost_meta = None
            self._trial_ghost_label = ""
        if not demo_recording:
            self._active_demo_launch = None
        eff_override_traffic = training_traffic if training_traffic is not None else override_traffic
        eff_traffic_span = 540.0 if (self._training_trial or demo_recording) else None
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
        self.session.set_driving_mode(self.mode_store.mode)
        self.session.set_vehicle_config(self.vehicle.config)
        self.session.set_controller_profile(self.vehicle.controller_profile)
        self.session.set_abs_enabled(self.mode_store.abs_enabled)
        self.session.set_tcs_enabled(self.mode_store.tcs_enabled)
        self.session.set_esc_enabled(self.mode_store.esc_enabled)
        self.session.traffic_density = self.traffic_density
        self._run_traffic_density = self.traffic_density

        if self.run_mode == "career":
            self.active_map = MAP_BY_ID[EVENT_MAP_ID[self.event.id]]
            self.session.road_shape = self.event.shape
            self.session.start(
                self.event.seed,
                countdown=True,
                mode=GameMode.CAREER,
                track="endless",
                career_event_id=self.event.id,
            )
        elif self.run_mode == "time_trial":
            self.session.road_shape = self.active_map.road_shape
            self.session.start(
                self.active_map.seed,
                countdown=True,
                mode=GameMode.TIME_TRIAL,
                track="coastal",
            )
        elif self.run_mode == "endless":
            if not self.active_map.is_endless:
                self.active_map = MAP_BY_ID["expressway-morning"]
            self.session.road_shape = self.active_map.road_shape
            self.session.start(
                self.active_map.seed,
                countdown=False,
                mode=GameMode.FREE_DRIVE,
                track="endless",
                traffic_count=eff_override_traffic,
                traffic_span=eff_traffic_span,
                asphalt_mu=asphalt_mu,
                wind=wind,
                traffic_scenario=traffic_scenario,
                traffic_intensity=traffic_intensity,
            )
        elif self.run_mode == "distance_challenge":
            if not self.active_map.is_endless:
                self.active_map = MAP_BY_ID["expressway-morning"]
            self.session.road_shape = self.active_map.road_shape
            self.session.start(
                self.active_map.seed,
                countdown=True,
                mode=GameMode.DISTANCE_CHALLENGE,
                track="endless",
            )
        else:
            self.session.road_shape = self.active_map.road_shape
            self.session.start(
                self.active_map.seed,
                countdown=False,
                mode=GameMode.FREE_DRIVE,
                track=self.active_map.track,
                traffic_count=0 if eff_override_traffic is None else eff_override_traffic,
                traffic_span=eff_traffic_span,
                asphalt_mu=asphalt_mu,
                wind=wind,
                traffic_scenario=traffic_scenario,
                traffic_intensity=traffic_intensity,
            )

        if self._training_trial:
            self._trial_start_sim_t = float(self.session.current.time)
            self._trial_start_s = (
                float(self.session.simulation._raw.road_s)
                if hasattr(self.session.simulation, "_raw")
                else 0.0
            )
            self._trial_prev_s = self._trial_start_s
            self._trial_progress_m = 0.0
        self._accum = 0.0
        self._sim_tick_count = 0
        self._impact_intensity = 0.0
        self._ai_enabled = False
        self._ai_assisted_run = False
        self._ai_label = ""
        self._ai_controller = None
        self._analog_controller.clear()
        self.session.controller = self.session.keyboard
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
        self._last_xray_steer = 0.0
        self._last_weather_mu = 1.0
        if self._is_dynamic_weather_map():
            self._weather_snapshot = self._weather_director.snapshot
            if not self._training_trial:
                self._apply_weather_surface_friction(self._weather_snapshot.asphalt_mu)
        self._last_gate_passed = 0
        if continue_recording and self._telemetry_recorder is None:
            self._start_telemetry_recording(emit_toast=False)
        self._play_cue("confirm")
        if isinstance(self.soundscape, Soundscape):
            self.soundscape.play_ignition()
        self._state_dirty = True

    def _restart_run(self, *, wrapped: bool = False) -> None:
        if wrapped and (self._demo_recording or self._dagger_capturing):
            self._commit_demo_buffer()
        if self._training_trial and self._active_trial_launch is not None and self._trial_model is not None:
            ghost = self._active_ghost
            ghost_meta = self._trial_ghost_meta
            ghost_label = self._trial_ghost_label
            self._start_run(**self._active_trial_launch)
            self._active_ghost = ghost
            self._trial_ghost_meta = ghost_meta
            self._trial_ghost_label = ghost_label
            self._install_ai("trained", self._trial_model)
        elif self._demo_recording and self._active_demo_launch is not None:
            self._start_run(**self._active_demo_launch)
            if not wrapped:
                self._emit_toast("已重开人工示范（未保存的旧片段已清除，请重新示范）")
        else:
            self._start_run(self.run_mode)

    def _pause(self) -> None:
        self._analog_controller.clear()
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
            if self._ghost_recorder is not None:
                self._ghost_recorder.invalidate()
            self._emit_toast(self.session.notice or "已复位至当前路段中心")
        if self.session.phase == Phase.RESULTS:
            self._handle_run_finished()
        self._send_snapshot()
        self._state_dirty = True

    def _return_to_menu(self) -> None:
        self._close_arena_modes(commit_evo=True)
        trial_dist_m = 0.0
        if self._training_trial:
            if self._trial_progress_m > 0.0:
                trial_dist_m = float(self._trial_progress_m)
            elif self.active_map.is_endless:
                trial_dist_m = float(self.session.highway.snapshot.distance)
            elif hasattr(self.session.simulation, "_raw"):
                trial_dist_m = max(0.0, float(self.session.simulation._raw.road_s) - self._trial_start_s)
        trial_cols = int(self.session.current.collisions)
        if self._demo_recording or self._dagger_capturing:
            added = self._commit_demo_buffer()
            if added > 0:
                kind = "救车纠错" if self._demo_is_dagger else "人工示范"
                self._training_trial_result = {
                    "notice": f"已保存 {added} 帧{kind}样本（试跑 {trial_dist_m:.0f} m），点右下「学习示范」即可教给 AI"
                    if self._training_trial
                    else f"已保存 {added} 帧{kind}样本，点右下「学习示范」即可教给 AI",
                }
            elif self._training_trial and self._training_trial_result is None:
                self._training_trial_result = {"notice": f"试跑结束 · {trial_dist_m:.0f} m · 碰撞 {trial_cols} 次"}
        elif self._training_trial and self._training_trial_result is None:
            self._training_trial_result = {"notice": f"试跑结束 · {trial_dist_m:.0f} m · 碰撞 {trial_cols} 次"}
        self._training_trial = False
        self._trial_model = None
        self._trial_ghost_meta = None
        self._trial_ghost_label = ""
        self._active_trial_launch = None
        self._active_demo_launch = None
        self._demo_recording = False
        self._dagger_capturing = False
        self._dagger_ticks_left = 0
        if self._telemetry_recording:
            self._stop_and_export_telemetry(emit_toast=False)
        self._ai_enabled = False
        self._ai_assisted_run = False
        self._ai_label = ""
        self._ai_controller = None
        self.session.keyboard.clear()
        self._analog_controller.clear()
        self.session.controller = self.session.keyboard
        self._active_ghost = None
        self._ghost_recorder = None
        self._accum = 0.0
        self.session.phase = Phase.MENU
        self.music_preview = False
        self.result_summary = None
        self._result_recorded = False
        self.status_notice = ""
        self._play_cue("select")
        self._state_dirty = True

    def _record_career_result(self, c) -> dict:
        """全部 6 场生涯赛事在 UE5 独立版中完赛均真实写入 career.json，不因星级门槛吞掉首胜成绩。"""
        if not c.finished or not c.succeeded or not 1 <= c.stars <= 3:
            return {"credits": 0, "unlocked": (), "vehicles": (), "saved": True}
        if self.career.available(self.event):
            return self.career.record(c)
        old = self.career.records.get(self.event.id)
        delta = max(0, c.stars - (old["stars"] if old is not None else 0))
        reward = delta * self.event.reward
        records = dict(self.career.records)
        current = self.career.course_record(self.event)
        if current is None or (c.stars, -c.elapsed) > (current["stars"], -current["seconds"]):
            updated = dict(old) if old is not None else {}
            if self.event.shape in COURSES:
                if current is None and old is not None:
                    updated["previous_course"] = dict(old)
                updated.update(course=self.event.shape, course_stars=c.stars)
            updated.update(
                stars=max(c.stars, old["stars"] if old is not None else 0),
                seconds=c.elapsed,
            )
            records[self.event.id] = updated
        saved = self.career.save(records, set(self.career.owned), self.career.credits + reward)
        return {"credits": reward if saved else 0, "unlocked": (), "vehicles": (), "saved": saved}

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
        self._ai_enabled = False
        self._ai_label = ""
        self._ai_controller = None
        self.session.keyboard.clear()
        self._analog_controller.clear()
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

    def _apply_command(self, seq: int, cmd: dict) -> None:
        if seq <= self.last_cmd_seq:
            self._send_state()
            return
        self.last_cmd_seq = seq
        op = cmd.get("op", "")
        self.status_notice = ""
        try:
            if op == "select_map":
                target_map_id = str(cmd.get("map_id", ""))
                if target_map_id in MAP_BY_ID:
                    target_map = MAP_BY_ID[target_map_id]
                    if target_map.default_event_id:
                        self.event = EVENT_BY_ID[target_map.default_event_id]
                    if target_map.id != self.active_map.id or self.session.phase != Phase.MENU:
                        self._switch_menu_world(target_map)
                    self.status_notice = f"已切换地图：{target_map.name}"
                    self._play_cue("select")
                    self._state_dirty = True
                    self._send_snapshot()
            elif op == "select_event":
                target_event_id = str(cmd.get("event_id", ""))
                if target_event_id in EVENT_BY_ID:
                    self.event = EVENT_BY_ID[target_event_id]
                    target_map = MAP_BY_ID[EVENT_MAP_ID[target_event_id]]
                    if target_map.id != self.active_map.id or self.session.phase != Phase.MENU:
                        self._switch_menu_world(target_map)
                    self.status_notice = f"已选择赛事：{self.event.name}"
                    self._play_cue("select")
                    self._state_dirty = True
                    self._send_snapshot()
            elif op == "start_career":
                req_event_id = str(cmd.get("event_id", ""))
                if req_event_id in EVENT_BY_ID:
                    self.event = EVENT_BY_ID[req_event_id]
                elif self.active_map.default_event_id and EVENT_MAP_ID.get(self.event.id) != self.active_map.id:
                    self.event = EVENT_BY_ID[self.active_map.default_event_id]
                self._start_run("career")
            elif op == "start_free_drive":
                req_map_id = str(cmd.get("map_id", ""))
                if req_map_id in MAP_BY_ID:
                    self.active_map = MAP_BY_ID[req_map_id]
                self._start_run("free_drive")
            elif op == "start_time_trial":
                req_map_id = str(cmd.get("map_id", ""))
                if req_map_id in MAP_BY_ID and MAP_BY_ID[req_map_id].track == "coastal":
                    self.active_map = MAP_BY_ID[req_map_id]
                elif self.active_map.track != "coastal":
                    self.active_map = MAP_BY_ID["coastal-loop"]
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
                req_map_id = str(cmd.get("map_id", ""))
                if req_map_id in MAP_BY_ID and MAP_BY_ID[req_map_id].is_endless:
                    self.active_map = MAP_BY_ID[req_map_id]
                elif not self.active_map.is_endless:
                    self.active_map = MAP_BY_ID["expressway-morning"]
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
            elif op == "start_ai_training":
                self._start_ai_training(cmd)
            elif op == "stop_ai_training":
                self.ai_training.stop()
                self._state_dirty = True
            elif op == "save_ai_prefs":
                self.ai_training.save_studio_prefs(cmd)
                self._state_dirty = True
            elif op == "trial_ai_training":
                self._start_training_trial(cmd)
            elif op == "select_ai_driver":
                did = str(cmd.get("driver_id", "")).strip()
                rec = self.ai_training.select_driver(did)
                if rec is not None:
                    self._training_trial_result = {"notice": f"已切换至车手：{rec['name']} (Gen {rec['generation']})"}
                self._state_dirty = True
            elif op == "clone_ai_driver":
                did = cmd.get("driver_id")
                name = cmd.get("name")
                rec = self.ai_training.clone_driver(str(did) if did else None, str(name) if name else None)
                if rec is not None:
                    self._training_trial_result = {"notice": f"已克隆车手分支：{rec['name']}"}
                else:
                    self._training_trial_result = {"notice": "车手名册已满或训练中，无法克隆"}
                self._state_dirty = True
            elif op == "delete_ai_driver":
                did = str(cmd.get("driver_id", "")).strip()
                if self.ai_training.delete_driver(did):
                    self._training_trial_result = {"notice": "已移除指定 AI 车手"}
                else:
                    self._training_trial_result = {"notice": "至少需保留 1 名车手且训练中不可删除"}
                self._state_dirty = True
            elif op == "export_ai_driver":
                out_p = self.ai_training.export_active_driver(self.data_root / "ai-training" / "exports")
                if out_p is not None:
                    self._training_trial_result = {"notice": f"已导出车手权重：{out_p.name}", "export_path": str(out_p)}
                self._state_dirty = True
            elif op == "start_demo_record":
                self._start_demo_record(cmd)
            elif op == "stop_demo_record":
                if self._demo_recording or self._dagger_capturing:
                    self._return_to_menu()
            elif op == "absorb_dagger":
                sc_id = str(cmd.get("scenario_id") or "")
                sf_id = str(cmd.get("surface_id") or "")
                if self.ai_training.start_dagger_absorb(
                    self._ai_training_context(),
                    scenario_id=sc_id or None,
                    surface_id=sf_id or None,
                ):
                    self._training_trial_result = None
                else:
                    self._training_trial_result = {"notice": "样本不足（至少 8 帧），请先录制示范或试跑接管救车"}
                self._state_dirty = True
            elif op == "clear_ai_demos":
                sc_id = str(cmd.get("scenario_id") or "").strip()
                removed = self.ai_training.clear_demos(scenario_id=sc_id or None)
                if sc_id:
                    sc = SCENARIO_BY_ID.get(sc_id)
                    sc_label = sc.name if sc is not None else sc_id
                    if removed > 0:
                        self._training_trial_result = {"notice": f"已清空「{sc_label}」专属样本（移除 {removed} 帧）"}
                    else:
                        self._training_trial_result = {"notice": f"「{sc_label}」暂无专属样本（旧版通用样本请用「清空全部」）"}
                else:
                    self._training_trial_result = {"notice": f"已清空全部人工示范与纠错样本（共 {removed} 帧）"}
                self._state_dirty = True
            elif op == "run_ai_license":
                did = cmd.get("driver_id")
                if self.ai_training.start_license_exam(
                    self._ai_training_context(), driver_id=str(did) if did else None
                ):
                    self._training_trial_result = None
                self._state_dirty = True
            elif op == "run_ai_pk":
                opp = str(cmd.get("opponent") or cmd.get("opponent_id") or "rule").strip()
                sc_id = str(cmd.get("scenario_id") or "").strip() or None
                sf_id = str(cmd.get("surface_id") or "").strip() or None
                req_t = cmd.get("traffic")
                traffic_val = _command_int(req_t) if req_t is not None else None
                if self.ai_training.start_driver_pk(
                    self._ai_training_context(), opp, scenario_id=sc_id, surface_id=sf_id, traffic=traffic_val,
                ):
                    self._training_trial_result = None
                else:
                    self._training_trial_result = {"notice": "无法发起车手对决（训练中或对手无效）"}
                self._state_dirty = True
            elif op == "set_ai_ghost_opponent":
                opp = str(cmd.get("opponent") or "auto").strip()
                chosen = self.ai_training.set_ghost_opponent(opp)
                lbl = "自动基线" if chosen == "auto" else ("规则基线" if chosen == "rule" else "名册对手")
                self._training_trial_result = {"notice": f"试跑对比幽灵已设为：{lbl}"}
                self._state_dirty = True
            elif op == "rename_ai_driver":
                did = str(cmd.get("driver_id") or "").strip() or None
                new_name = str(cmd.get("name") or "").strip()
                rec = self.ai_training.rename_driver(did, new_name) if new_name else None
                if rec is not None:
                    self._training_trial_result = {"notice": f"车手已更名为：{rec['name']}"}
                self._state_dirty = True
            elif op == "toggle_ai_xray":
                self._ai_xray_enabled = not self._ai_xray_enabled
                self._emit_toast("AI 感知透视：开启" if self._ai_xray_enabled else "AI 感知透视：关闭")
            elif op == "start_live_evolution":
                self._start_live_evolution(cmd)
            elif op == "stop_live_evolution":
                self._return_to_menu()
            elif op == "start_ai_challenge":
                ch_id = str(cmd.get("challenge_id") or "").strip()
                mode = str(cmd.get("mode") or "evo").strip().lower()
                if mode == "teach":
                    ch = CHALLENGE_BY_ID.get(ch_id)
                    trial_cmd = dict(cmd)
                    if ch is not None:
                        trial_cmd.setdefault("scenario_id", ch.scenario_id)
                        trial_cmd.setdefault("surface_id", ch.surface_id)
                        trial_cmd.setdefault("traffic", ch.traffic)
                        trial_cmd.setdefault("reward_preset", ch.recommended_style)
                    self._start_training_trial(trial_cmd)
                else:
                    self._start_live_evolution({**cmd, "challenge_id": ch_id})
            elif op == "set_evo_speed":
                mult = float(cmd.get("multiplier", 2.0))
                if self._live_evo is not None:
                    actual = self._live_evo.set_speed_multiplier(mult)
                    self._emit_toast(f"演化倍速：{actual:.0f}x")
                elif self._grand_prix is not None:
                    self._grand_prix.speed_multiplier = 1.0 if mult <= 1.25 else (2.0 if mult <= 3.0 else 4.0)
                    self._emit_toast(f"比赛倍速：{self._grand_prix.speed_multiplier:.0f}x")
                self._state_dirty = True
            elif op == "toggle_evo_pause":
                if self._live_evo is not None:
                    paused = self._live_evo.toggle_pause()
                    self._emit_toast("3D 演化已暂停" if paused else "3D 演化继续")
                elif self._grand_prix is not None:
                    self._grand_prix.paused = not self._grand_prix.paused
                    self._emit_toast("锦标赛已暂停" if self._grand_prix.paused else "锦标赛继续")
                self._state_dirty = True
            elif op == "set_ai_coach_cmd":
                self._set_ai_coach_command(_command_int(cmd.get("cmd", 0)))
            elif op == "ai_live_feedback":
                self._record_live_feedback(str(cmd.get("kind") or "praise"))
            elif op == "start_inplace_teach":
                self._start_inplace_teach()
            elif op == "finish_inplace_teach":
                self._finish_inplace_teach()
            elif op == "start_ai_grand_prix":
                self._start_ai_grand_prix(cmd)
            elif op == "stop_ai_grand_prix":
                self._return_to_menu()
            elif op == "gp_cycle_focus":
                if self._grand_prix is not None:
                    lbl = self._grand_prix.cycle_focus()
                    self._emit_toast(f"导播切换：{lbl}")
                    self._state_dirty = True
            elif op == "start_ai_rival_1v1":
                self._start_ai_rival_1v1(cmd)
            elif op == "cycle_weather":
                if self._is_dynamic_weather_map():
                    w_snap = self._weather_director.cycle_next_chapter()
                    self._weather_snapshot = w_snap
                    self._send_weather()
                    self._emit_toast(f"天时切换：{w_snap.label}")
            elif op == "set_weather_chapter":
                if self._is_dynamic_weather_map():
                    ch_idx = _command_int(cmd.get("chapter", 0))
                    instant = bool(cmd.get("instant", True))
                    w_snap = self._weather_director.set_chapter(ch_idx, instant=instant)
                    if bool(cmd.get("trigger_lightning", False)):
                        w_snap = self._weather_director.trigger_lightning_now(
                            azimuth_deg=float(cmd.get("lightning_azimuth", 4.0))
                        )
                    self._weather_snapshot = w_snap
                    if self.session.phase in (Phase.COUNTDOWN, Phase.DRIVING):
                        self._apply_weather_surface_friction(w_snap.asphalt_mu)
                    self._send_weather()
                    if bool(cmd.get("toast", False)):
                        self._emit_toast(f"天时章节：{w_snap.label}")
            elif op == "export_ai_lab_report":
                self._export_ai_lab_report(cmd)
            elif op == "toggle_ai":
                if self._ai_enabled:
                    self._disable_ai(reason_toast="已关闭 AI 驾驶，恢复人工控制")
                else:
                    req_policy = cmd.get("policy")
                    self._enable_ai(str(req_policy) if req_policy else None)
            elif op == "set_ai":
                want = bool(cmd.get("enabled", False))
                req_policy = cmd.get("policy")
                if want:
                    self._enable_ai(str(req_policy) if req_policy else None)
                else:
                    self._disable_ai(reason_toast="已关闭 AI 驾驶，恢复人工控制")
            elif op == "toggle_telemetry":
                if self._telemetry_recorder is not None:
                    self._stop_and_export_telemetry(emit_toast=True)
                elif self.session.phase in (Phase.COUNTDOWN, Phase.DRIVING, Phase.PAUSED):
                    self._start_telemetry_recording()
                else:
                    self._emit_toast("请先发车进入驾驶后再录制实驾遥测")
            elif op == "set_telemetry":
                want = bool(cmd.get("enabled", False))
                if want and not self._telemetry_recording:
                    if self.session.phase in (Phase.COUNTDOWN, Phase.DRIVING, Phase.PAUSED):
                        self._start_telemetry_recording(control_source=str(cmd.get("control_source", "human")))
                elif not want and self._telemetry_recorder is not None:
                    self._stop_and_export_telemetry(emit_toast=True)
            elif op == "reload_workspace_vehicle":
                if self.session.phase != Phase.MENU:
                    self.status_notice = "请先返回车库，再重载工程车"
                else:
                    try:
                        reloaded = WorkspaceVehicle.load(self.workspace_path)
                    except (OSError, ValueError, KeyError, TypeError):
                        self.status_notice = "工程车读取失败，当前车辆已保留"
                    else:
                        if reloaded is None:
                            self.status_notice = "请先在试验台保存工程车"
                        else:
                            paint_index = saved_paint(self.garage_dir, reloaded.design_id)
                            self.session.set_vehicle_config(reloaded.config)
                            self.session.set_controller_profile(reloaded.controller_profile)
                            self.vehicle = reloaded
                            self.paint_index = paint_index
                            self.status_notice = f"已重载工程车 · {self._controller_mode_label()}"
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
                if design_id in CAR_BY_DESIGN and design_id != self.vehicle.design_id:
                    candidate = saved_vehicle(self.vehicle, design_id, self.garage_dir)
                    self.vehicle = select_vehicle(self.vehicle, candidate, self.garage_dir, self.workspace_path)
                    self.paint_index = saved_paint(self.garage_dir, self.vehicle.design_id)
                    if self.session.phase == Phase.MENU:
                        self.session.set_vehicle_config(self.vehicle.config)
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
                    self.vehicle = WorkspaceVehicle(self.vehicle.design_id, base_cfg)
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
                mode_str = str(cmd.get("mode", "game"))
                new_mode = DrivingMode.SIMULATION if mode_str == "simulation" else DrivingMode.GAME
                saved = self.mode_store.save(
                    new_mode,
                    abs_enabled=self.mode_store.abs_enabled,
                    tcs_enabled=self.mode_store.tcs_enabled,
                    esc_enabled=self.mode_store.esc_enabled,
                )
                if not saved:
                    self.status_notice = self.mode_store.notice
                elif self.session.phase == Phase.MENU:
                    self.session.set_driving_mode(new_mode)
                    self.status_notice = "已切换至困难模拟" if new_mode == DrivingMode.SIMULATION else "已切换至游戏驾驶"
                else:
                    self.status_notice = "已保存，下一场驾驶生效"
                self._play_cue("select")
                self._state_dirty = True
            elif op == "toggle_assist":
                which = str(cmd.get("assist", ""))
                abs_en = self.mode_store.abs_enabled
                tcs_en = self.mode_store.tcs_enabled
                esc_en = self.mode_store.esc_enabled
                if which == "abs":
                    abs_en = not abs_en
                elif which == "tcs":
                    tcs_en = not tcs_en
                elif which == "esc":
                    esc_en = not esc_en
                saved = self.mode_store.save(
                    self.mode_store.mode,
                    abs_enabled=abs_en,
                    tcs_enabled=tcs_en,
                    esc_enabled=esc_en,
                )
                if not saved:
                    self.status_notice = self.mode_store.notice
                elif self.session.phase == Phase.MENU:
                    self.session.set_abs_enabled(abs_en)
                    self.session.set_tcs_enabled(tcs_en)
                    self.session.set_esc_enabled(esc_en)
                else:
                    self.status_notice = "已保存，下一场驾驶生效"
                self._play_cue("select")
                self._state_dirty = True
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
                if ctx not in SCENE_LABELS:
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
        except (OSError, ValueError) as exc:
            print(f"[UE5GameHost] command '{op}' failed: {exc}", file=sys.stderr, flush=True)
            self.status_notice = "当前操作未能保存，请稍后重试"
            self._state_dirty = True
        self._send_state()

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
        """处理暂停/重开/原地安全复位；若执行了原地复位则返回 True 以便立即返回。"""
        if action_flag != 0 and action_seq != self.last_action_seq:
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
            elif action_flag in (10, 11, 12, 13) and self.session.phase == Phase.DRIVING:
                idx = action_flag - 9  # 1, 2, 3, 4
                if self._live_evo is not None and idx <= 3:
                    actual = self._live_evo.set_speed_multiplier((1.0, 2.0, 4.0)[idx - 1])
                    self._emit_toast(f"演化倍速：{actual:.0f}x")
                elif self._grand_prix is not None and idx <= 3:
                    self._grand_prix.speed_multiplier = (1.0, 2.0, 4.0)[idx - 1]
                    self._emit_toast(f"比赛倍速：{self._grand_prix.speed_multiplier:.0f}x")
                elif self._training_trial:
                    self._set_ai_coach_command(idx)
                return False
            elif action_flag == 14 and self._training_trial and self.session.phase == Phase.DRIVING:
                self._record_live_feedback("praise")
                return False
            elif action_flag == 15 and self._training_trial and self.session.phase == Phase.DRIVING:
                self._record_live_feedback("critique")
                return False
            elif action_flag == 16 and self.session.phase == Phase.DRIVING:
                if self._live_evo is not None:
                    paused = self._live_evo.toggle_pause()
                    self._emit_toast("3D 演化已暂停" if paused else "3D 演化继续")
                elif self._grand_prix is not None:
                    self._grand_prix.paused = not self._grand_prix.paused
                    self._emit_toast("锦标赛已暂停" if self._grand_prix.paused else "锦标赛继续")
                elif self._training_trial:
                    self._start_inplace_teach()
                return False
            elif action_flag == 17 and self._grand_prix is not None and self.session.phase == Phase.DRIVING:
                lbl = self._grand_prix.cycle_focus()
                self._emit_toast(f"导播切换：{lbl}")
                return False
            elif action_flag == 18 and self._training_trial and self.session.phase == Phase.DRIVING:
                self._finish_inplace_teach()
                return False
        return False

    def _apply_control(self, keys_mask: int, action_flag: int, action_seq: int) -> None:
        self.last_ctrl_time = time.perf_counter()
        self.ue_connected = True

        if keys_mask & 64:
            self._cycle_radio(1)
        if keys_mask & 128:
            self._toggle_mute()

        if self._handle_action_flag(action_flag, action_seq):
            return

        if self.session.phase in (Phase.DRIVING, Phase.COUNTDOWN):
            if self._ai_enabled:
                # 人工按下转向 (A=4, D=8) 或刹车 (S=2) 时 1 帧内立即强制接管
                if keys_mask & 14:
                    self._disable_ai(reason_toast="人工已接管驾驶", restore_analog=False)
                else:
                    return
            if self.session.controller is not self.session.keyboard:
                self._analog_controller.clear()
                self.session.controller = self.session.keyboard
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
        self.ue_connected = True

        if keys_mask & 64:
            self._cycle_radio(1)
        if keys_mask & 128:
            self._toggle_mute()

        if self._handle_action_flag(action_flag, action_seq):
            return

        if self.session.phase in (Phase.DRIVING, Phase.COUNTDOWN):
            if self._ai_enabled:
                # 人工大幅转向 (> 0.25) 或踩刹车 (> 0.20) 时 1 帧内立即强制接管并清空旧 AI 油门
                if abs(steer) > 0.25 or brake > 0.20 or (keys_mask & 14):
                    self._disable_ai(reason_toast="人工已接管驾驶", restore_analog=True)
                else:
                    return
            if self.session.controller is not self._analog_controller:
                direction = self.session.keyboard.direction
                self.session.keyboard.clear()
                self._analog_controller.direction = direction
                self.session.controller = self._analog_controller
            direction_override = -1 if (keys_mask & 16) else (1 if (keys_mask & 32) else None)
            self._analog_controller.set_analog(throttle, brake, steer, direction=direction_override)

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
            if self._ai_enabled:
                self._disable_ai(reason_toast="控制连接中断，已退出 AI 驾驶", capture_dagger=False)
            self.session.keyboard.clear()
            analog = self._analog_controller
            analog.set_analog(0., 0., 0.)
        self._accum += dt
        if self._accum > FIXED_DT * 6.0:
            self._accum = FIXED_DT * 4.0
        steps = 0
        impacts = []
        impact_peak = 0.0
        epoch = self.session.current.contact_epoch
        while self._accum >= FIXED_DT and steps < 4:
            before_tick = self.session.current.tick
            pre_obs = None
            if (self._demo_recording or self._dagger_capturing) and (self._sim_tick_count + 1) % 6 == 0:
                sim = self.session.simulation
                pre_obs = (
                    extract_observation_from_raw(sim._raw, sim.road)
                    if hasattr(sim, "_raw")
                    else extract_observation_from_snapshot(self.session.current, sim.road)
                )
            self.session.tick()
            snap = self.session.current
            if snap.contact_epoch != epoch:
                epoch = snap.contact_epoch
                impacts.clear()
                impact_peak = 0.0
            if snap.tick > before_tick:
                impacts.extend(snap.impacts)
                self._record_ghost_step()
                if self._training_trial:
                    sim = self.session.simulation
                    if hasattr(sim, "_raw"):
                        cur_s = float(sim._raw.road_s)
                        if self.active_map.track == "coastal":
                            delta_s = float(sim.road.delta(cur_s, self._trial_prev_s))
                        else:
                            delta_s = cur_s - self._trial_prev_s
                        self._trial_prev_s = cur_s
                        self._trial_progress_m = max(0.0, self._trial_progress_m + delta_s)
                if self._telemetry_recording and self._telemetry_recorder is not None:
                    self._telemetry_recorder.append(
                        snap,
                        getattr(self.session.simulation, "last_vehicle_command", None),
                        control_source=f"ai_{self._ai_policy_name}" if self._ai_enabled else None,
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
            if pre_obs is not None and snap.tick > before_tick:
                ctrl = self.session.last_control
                human_input = abs(ctrl.steering) > 1e-3 or ctrl.throttle > 1e-3 or ctrl.brake > 1e-3
                now_t = time.perf_counter()
                if human_input:
                    self._last_human_input_t = now_t
                # 救车期间区分「主动松油滑行（1.2 秒内仍有手操且车速 > 3 m/s）」与「松手空转」，减少有效过弯帧误删
                active_coasting = (
                    abs(float(snap.player.speed)) > 3.0
                    and (now_t - self._last_human_input_t) <= 1.2
                )
                if int(ctrl.direction) >= 0 and (not self._dagger_capturing or human_input or active_coasting):
                    self._demo_obs_buf.append(pre_obs)
                    self._demo_act_buf.append([float(ctrl.steering), float(ctrl.throttle) - float(ctrl.brake)])
                    if not self._ai_xray_enabled and (now_t - self._last_demo_state_sync_t) >= 0.25:
                        self._last_demo_state_sync_t = now_t
                        self._state_dirty = True
            if self._dagger_capturing:
                self._dagger_ticks_left -= 1
                if self._dagger_ticks_left <= 0:
                    added = self._commit_demo_buffer()
                    self._dagger_capturing = False
                    if added > 0:
                        self._emit_toast(
                            f"已自动录下 {added} 帧救车纠错！按 T 交还 AI 继续观察，或继续手开，按 Esc 暂停或返回工坊"
                        )
                    elif added == 0:
                        self._emit_toast(
                            "未检测到持续转向/油门输入，未新增纠错帧 · 按 T 交还 AI 或继续手开，按 Esc 返回"
                        )
                    self._state_dirty = True
            # 20 Hz 采集实时赞/踩环形缓冲与零切图原地示范走线
            if self._training_trial and self.session.phase == Phase.DRIVING and (self._sim_tick_count % 6 == 0):
                sim = self.session.simulation
                live_obs = (
                    extract_observation_from_raw(sim._raw, sim.road)
                    if hasattr(sim, "_raw")
                    else extract_observation_from_snapshot(snap, sim.road)
                )
                if self._ai_enabled and self._ai_controller is not None:
                    self._ai_live_ring.append((live_obs.copy(), [float(self._ai_controller.last_action[0]), float(self._ai_controller.last_action[1])]))
                    if len(self._ai_live_ring) > 80:
                        self._ai_live_ring = self._ai_live_ring[-80:]
                elif self._inplace_teaching:
                    ctrl = self.session.last_control
                    if int(ctrl.direction) >= 0 and abs(float(snap.player.speed)) > 1.5:
                        self._inplace_teach_obs.append(live_obs.copy())
                        self._inplace_teach_act.append([float(ctrl.steering), float(ctrl.throttle) - float(ctrl.brake)])
                        px = float(snap.player.position[0])
                        py = float(snap.player.position[1]) + float(snap.origin_y)
                        pz = float(snap.player.position[2]) - float(self.session.vehicle_config.center_of_mass_height) + 0.25
                        self._inplace_ref_pts.append((px, py, pz))
                        if len(self._inplace_ref_pts) > 240:
                            self._inplace_ref_pts = self._inplace_ref_pts[-240:]
            if self._rival_dueller is not None and self.session.phase == Phase.DRIVING:
                sim = self.session.simulation
                p_s = float(sim._raw.road_s) if hasattr(sim, "_raw") else self._trial_progress_m
                p_lat = float(sim._raw.road_lateral) if hasattr(sim, "_raw") else 0.0
                self._rival_dueller.step(
                    FIXED_DT,
                    player_s=p_s,
                    player_lat=p_lat,
                    player_speed=float(snap.player.speed),
                    player_braking=float(snap.player.brake) > 0.15,
                )
            if self.session.phase == Phase.RESULTS:
                self._handle_run_finished()
                break

        if not steps:
            return 0, 0.0, ()
        if self.session.current.collisions != self._last_collisions:
            self._last_collisions = int(self.session.current.collisions)
            if self._training_trial and self._last_collisions > 0:
                self._emit_toast(
                    f"试跑发生碰撞（第 {self._last_collisions} 次）— 可按 A/D/S 救车示范，按 R 复位，按 Esc 暂停或返回工坊"
                )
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
            s_now = self._project_progress(wx, wy)
            if s_now >= self.active_map.wrap_max or s_now <= self.active_map.wrap_min:
                self._restart_run(wrapped=True)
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
                if now - self._last_training_check >= 0.25:
                    self._last_training_check = now
                    self._poll_ai_tasks()
                    training_view = self.ai_training.view()
                    if training_view != self._training_view:
                        major_key = (
                            training_view.get("status"),
                            training_view.get("phase_label"),
                            training_view.get("updates"),
                            training_view.get("best_m"),
                            training_view.get("driver_id"),
                            training_view.get("curriculum_stage"),
                            len(training_view.get("points") or ()),
                        )
                        is_running = training_view.get("status") in ("running", "stopping")
                        if (
                            major_key != self._last_training_major_key
                            or not is_running
                            or (now - self._last_training_elapsed_push_t) >= 0.55
                        ):
                            self._training_view = training_view
                            self._last_training_major_key = major_key
                            self._last_training_elapsed_push_t = now
                            self._state_dirty = True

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
                if self._live_evo is not None and self.session.phase == Phase.DRIVING:
                    stepped = self._live_evo.step_realtime(dt)
                    if stepped > 0:
                        self._arena_render_t += (stepped * (2.0 * FIXED_DT)) / max(1.0, self._live_evo.speed_multiplier)
                elif self._grand_prix is not None and self.session.phase == Phase.DRIVING:
                    stepped = self._grand_prix.step_realtime(dt)
                    if stepped > 0:
                        self._arena_render_t += (stepped * (2.0 * FIXED_DT)) / max(1.0, self._grand_prix.speed_multiplier)
                    if self._grand_prix.finished and not self._gp_result_recorded:
                        self.ai_training.record_gp_standings(self._grand_prix.standings())
                        self._gp_result_recorded = True
                        self._state_dirty = True
                elif in_active_drive:
                    stepped, impact_peak, impacts = self._step_driving_ticks(dt)
                weather_snap = self._update_dynamic_weather(dt)

                if self.soundscape is not None and self.audio_base is not None:
                    self.soundscape.update(
                        replace(self.session.current, impacts=impacts),
                        self.session.phase,
                        self.session.last_control,
                        audio_dt=dt,
                        countdown_ticks=self.session.countdown_ticks,
                        music_preview=self.music_preview,
                        weather=weather_snap,
                        scene_context=self.music_context,
                        map_id=self.active_map.id,
                    )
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
                    if self._live_evo is not None and self.session.phase == Phase.DRIVING:
                        time.sleep(self._live_evo.next_step_sleep_s())
                    elif self._grand_prix is not None and self.session.phase == Phase.DRIVING:
                        time.sleep(self._grand_prix.next_step_sleep_s())
                    elif in_active_drive:
                        rem = FIXED_DT - self._accum
                        time.sleep(0.001 if rem > 0.0014 else 0.0005)
                    else:
                        time.sleep(0.008)
        except KeyboardInterrupt:
            pass
        except Exception:  # noqa: BLE001
            traceback.print_exc()
        finally:
            self.close()

    def close(self) -> None:
        try:
            try:
                self._close_arena_modes(commit_evo=True)
                self._commit_demo_buffer()
            finally:
                self.ai_training.close()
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
