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
from ai.lab_bridge import export_ai_vs_rule_lab_report
from ai.observation import extract_observation_from_raw, extract_observation_from_snapshot
from ai.policy_runtime import (
    DEFAULT_AI_WEIGHTS_REL,
    AIController,
    MLPPolicyRuntime,
)
from ai.rule_policy import RuleBaselinePolicy
from ai.scenarios import (
    REWARD_PRESETS,
    SCENARIO_BY_ID,
    SURFACE_BY_ID,
    RewardConfig,
    scenario_catalog_payload,
)
from ai.xray import format_ai_xray_packet, record_reference_ghost_lap
from audio.music import STATIONS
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
        self._training_trial_result: dict | None = None
        self._ai_xray_enabled = True
        self._ai_xray_was_visible = False
        self._last_xray_t = 0.0
        self._trial_scenario_id = "expressway-amber"
        self._trial_surface_id = "dry"
        self._trial_duration_s = 30.0
        self._trial_reward_cfg = RewardConfig()
        self._trial_start_s = 0.0
        self._demo_recording = False
        self._dagger_capturing = False
        self._dagger_ticks_left = 0
        self._demo_obs_buf: list = []
        self._demo_act_buf: list = []
        self._demo_is_dagger = False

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

    def _install_ai(self, chosen: str, policy: RuleBaselinePolicy | MLPPolicyRuntime) -> None:
        sim = self.session.simulation
        self._ai_policy_name = chosen
        self._ai_controller = AIController(
            sim.road,
            policy=policy,
            policy_name=chosen,
            sim=sim,
        )
        self._ai_controller.reset()
        self.session.keyboard.clear()
        self._analog_controller.clear()
        self.session.controller = self._ai_controller
        self._ai_enabled = True
        self._ai_assisted_run = True
        # 滨海计时圈在 Session.tick 内保存，必须在当局第一次启用 AI 时关闭写榜。
        if self.run_mode == "time_trial":
            self.session.race.record_scores = False
            self.session.ghost_recording = None
        labels = {"ppo": "AI巡航 (PPO)", "rule": "AI巡航 (规则)", "trained": "训练策略试跑"}
        self._ai_label = labels[chosen]
        if self._ghost_recorder is not None:
            self._ghost_recorder.invalidate()
        self._emit_toast("已开启 AI 驾驶（转向或刹车随时接管）")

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
        hidden_dim = _command_int(cmd.get("hidden_dim", 64))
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
        if reward_preset not in REWARD_PRESETS:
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
        self._state_dirty = True

    def _start_training_trial(self, cmd: dict | None = None) -> None:
        if self.session.phase != Phase.MENU:
            return
        spec = self.ai_training.best_trial_spec(self._ai_training_context())
        if spec is None:
            self._training_trial_result = {"notice": "请先用当前车辆完成至少一次评估"}
            self._state_dirty = True
            return
        model = spec["model"]
        sc_id = str((cmd or {}).get("scenario_id") or spec["scenario_id"])
        if sc_id not in SCENARIO_BY_ID:
            sc_id = spec["scenario_id"]
        sf_id = str((cmd or {}).get("surface_id") or spec["surface_id"])
        if sf_id not in SURFACE_BY_ID:
            sf_id = spec["surface_id"]
        sc = SCENARIO_BY_ID[sc_id]
        surf = SURFACE_BY_ID[sf_id]
        traffic = int(spec["traffic"]) if sc.supports_traffic else 0
        self.active_map = MAP_BY_ID[sc.map_id]
        self._trial_scenario_id = sc.id
        self._trial_surface_id = surf.id
        self._trial_duration_s = float(sc.trial_seconds)
        self._trial_reward_cfg = spec["reward_config"]
        self._training_trial_result = None
        self._demo_recording = False
        self._dagger_capturing = False
        self._dagger_ticks_left = 0
        self._demo_obs_buf.clear()
        self._demo_act_buf.clear()

        run_mode = "endless" if self.active_map.is_endless else "free_drive"
        self._start_run(
            run_mode,
            training_traffic=traffic,
            asphalt_mu=surf.asphalt_mu,
            wind=surf.wind,
            traffic_scenario=sc.traffic_scenario,
            traffic_intensity=sc.traffic_intensity,
        )
        self._trial_start_s = float(getattr(self.session.simulation._raw, "road_s", 0.0)) if hasattr(self.session.simulation, "_raw") else 0.0
        # 生成同种子规则基线幽灵车用于同屏对比竞速
        try:
            ref_policy = spec.get("baseline_model") or RuleBaselinePolicy(
                vehicle_config=self.session.vehicle_config,
                input_config=self.session.driving_mode.input_config,
                allow_lane_changes=bool(traffic > 0),
            )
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
            )
        except (OSError, ValueError, RuntimeError):
            self._active_ghost = None

        self._install_ai("trained", model)
        self._emit_toast(
            f"{spec['driver_name']} Gen {spec['generation']} 试跑 · {sc.short_name}/{surf.name} · 转向或刹车可随时示范救车"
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
        self._trial_scenario_id = sc.id
        self._trial_surface_id = surf.id
        self._trial_duration_s = 60.0
        self._demo_obs_buf.clear()
        self._demo_act_buf.clear()
        self._demo_is_dagger = False
        run_mode = "endless" if self.active_map.is_endless else "free_drive"
        self._start_run(
            run_mode,
            training_traffic=None,
            asphalt_mu=surf.asphalt_mu,
            wind=surf.wind,
            traffic_scenario=sc.traffic_scenario,
            traffic_intensity=sc.traffic_intensity,
            override_traffic=traffic,
        )
        self._demo_recording = True
        self._training_trial = False
        self._emit_toast(f"人工示范录制中 · {sc.short_name}/{surf.name}（开完按 Esc 返回即可供 AI 模仿学习）")

    def _commit_demo_buffer(self) -> int:
        if not self._demo_obs_buf:
            return 0
        added = self.ai_training.record_demo_samples(
            self._demo_obs_buf, self._demo_act_buf, is_dagger=self._demo_is_dagger
        )
        self._demo_obs_buf.clear()
        self._demo_act_buf.clear()
        return added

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
        rec = self.ai_training.roster.active_record()
        try:
            policy = self.ai_training.roster.load_policy(rec.driver_id)
            vcfg, icfg, cprof = self._ai_training_context()
            folder, report = export_ai_vs_rule_lab_report(
                live_telemetry_root(self.data_root),
                policy=policy,
                driver_name=rec.name,
                generation=rec.generation,
                scenario_id=sc_id,
                surface_id=sf_id,
                traffic=traffic,
                vehicle_design_id=self.vehicle.design_id,
                vehicle_config=vcfg,
                input_config=icfg,
                controller_profile=cprof,
            )
            ai_s = report["ai_driver"]
            ru_s = report["rule_baseline"]
            self._last_telemetry_dir = str(folder)
            notice = (
                f"已导出试验台对比报告（AI {ai_s['distance_m']:.0f}m / g-g {ai_s['gg_utilization_pct']:.0f}% "
                f"vs 规则 {ru_s['distance_m']:.0f}m）：{folder.name}"
            )
            self._training_trial_result = {"notice": notice, "report_dir": str(folder)}
            self._emit_toast("AI vs 规则 120 Hz 试验台对比报告已导出")
        except (OSError, ValueError, RuntimeError) as exc:
            self._training_trial_result = {"notice": f"试验台对比导出失败：{exc}"}
            self._state_dirty = True

    def _disable_ai(self, *, reason_toast: str = "", restore_analog: bool = False) -> None:
        was_enabled = self._ai_enabled
        self._ai_enabled = False
        self._ai_label = ""
        if self._training_trial and was_enabled:
            # 试跑期间人工介入：自动开启 5 秒 DAgger 救车示范采集，而不是直接作废试跑
            self._dagger_capturing = True
            self._dagger_ticks_left = round(5.0 / FIXED_DT)
            self._demo_is_dagger = True
            self._demo_obs_buf.clear()
            self._demo_act_buf.clear()
            reason_toast = "人工接管救车 · 正在录制 5 秒 DAgger 纠错样本"
        if self._ai_controller is not None:
            self._ai_controller.reset()
        self.session.keyboard.clear()
        self._analog_controller.clear()
        self.session.controller = self._analog_controller if restore_analog else self.session.keyboard
        if reason_toast and was_enabled:
            self._emit_toast(reason_toast)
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
                "radio_name": STATIONS[self.audio_store.radio_station],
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
            "ai_scenarios": scenario_catalog_payload(),
            "ai_training": self.ai_training.view(),
            "ai_training_trial": self._training_trial,
            "ai_training_result": self._training_trial_result,
        }

    def _send_state(self) -> None:
        payload = self._build_state_payload()
        raw = ("STATE " + json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
        self._send_bytes(raw)
        self._state_dirty = False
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
            vx, vy, vz = float(vel[0]), float(vel[1]), float(vel[2])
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
            else:
                progress = max(0.0, self._project_progress(wx, wy))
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
            for g_idx, g_ok in enumerate(c_snap.passed[:8]):
                career_gate_mask |= (1 if g_ok else 2) << (g_idx * 2)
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
        self._send_traffic()
        self._send_ghost()
        self._send_ai_xray(now)
        self._last_snap_t = now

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
            if hasattr(sim, "_raw"):
                obs = extract_observation_from_raw(sim._raw, sim.road)
                mu = float(getattr(sim, "asphalt_mu", 1.0))
            else:
                obs = extract_observation_from_snapshot(self.session.current, sim.road)
                mu = 1.0
            if self._ai_enabled and self._ai_controller is not None:
                action = self._ai_controller.last_action
                label = self._ai_controller.status_label
            else:
                ctrl = self.session.last_control
                action = [float(ctrl.steering), float(ctrl.throttle) - float(ctrl.brake)]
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
            )
            if self._send_bytes(pkt.encode("utf-8")):
                self._ai_xray_was_visible = True
            # 同步下发 3D 预测路径带（供 UE5 渲染路面立体绿色/琥珀色轨迹带）
            if self._ai_enabled:
                snap = self.session.current
                if hasattr(sim, "_raw"):
                    s0 = float(sim._raw.road_s)
                    d0 = float(sim._raw.road_lateral)
                else:
                    s0, d0 = sim.road.project((float(snap.player.position[0]), float(snap.player.position[1])))
                spd = max(4.0, abs(float(snap.player.speed)))
                pts_str: list[str] = []
                for k in range(1, 13):
                    sk = s0 + spd * (k * 0.16)
                    dk = d0 * max(0.0, 1.0 - k * 0.06)
                    pt = sim.road.sample_lateral(sk, dk) if hasattr(sim.road, "sample_lateral") else sim.road.curve.sample(sk, dk)
                    pts_str.append(f"{float(pt.x):.3f},{float(pt.y):.3f},{float(pt.z):.3f}")
                self._send_bytes(f"ADTRAJ 0 {len(pts_str)}|{';'.join(pts_str)}\n".encode("ascii"))
            return
        if self._ai_xray_was_visible and self._send_bytes(b"AIXRAY 0\n"):
            self._ai_xray_was_visible = False
            self._send_bytes(b"ADTRAJ 0 0|\n")

    def _send_traffic(self) -> None:
        """与 SNAP 同频发送交通车位姿、转向灯、双闪与刹车灯状态。"""
        snap = self.session.current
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
    ) -> None:
        self.ai_training.stop()
        self._training_trial = training_traffic is not None
        eff_override_traffic = training_traffic if training_traffic is not None else override_traffic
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
                asphalt_mu=asphalt_mu,
                wind=wind,
                traffic_scenario=traffic_scenario,
                traffic_intensity=traffic_intensity,
            )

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
        if continue_recording and self._telemetry_recorder is None:
            self._start_telemetry_recording(emit_toast=False)
        self._play_cue("confirm")
        self._state_dirty = True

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
        if self._demo_recording or self._dagger_capturing:
            added = self._commit_demo_buffer()
            if added > 0:
                kind = "救车纠错" if self._demo_is_dagger else "人工示范"
                self._training_trial_result = {
                    "notice": f"已保存 {added} 帧{kind}样本，可在工坊点击「消化纠错」教导 AI",
                }
            elif self._training_trial and self._training_trial_result is None:
                self._training_trial_result = {"notice": "试跑已中断"}
        elif self._training_trial and self._training_trial_result is None:
            self._training_trial_result = {"notice": "试跑已中断"}
        self._training_trial = False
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
                self._start_run(self.run_mode)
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
                self.ai_training.clear_demos()
                self._training_trial_result = {"notice": "已清空人工示范与纠错样本库"}
                self._state_dirty = True
            elif op == "run_ai_license":
                did = cmd.get("driver_id")
                if self.ai_training.start_license_exam(
                    self._ai_training_context(), driver_id=str(did) if did else None
                ):
                    self._training_trial_result = None
                self._state_dirty = True
            elif op == "toggle_ai_xray":
                self._ai_xray_enabled = not self._ai_xray_enabled
                self._emit_toast("AI 感知透视：开启" if self._ai_xray_enabled else "AI 感知透视：关闭")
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
                if cue in ("select", "confirm", "radio"):
                    self._play_cue(cue)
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
                    self._play_cue("confirm")
                    self._state_dirty = True
                    self._send_snapshot()
            elif op == "select_paint":
                idx = _command_int(cmd.get("paint_index", 0))
                if not 0 <= idx < len(SKINS):
                    raise InvalidCommandValue
                save_paint(self.garage_dir, self.vehicle.design_id, idx)
                self.paint_index = idx
                self.status_notice = f"已更换车漆：{SKINS[idx].name}"
                self._play_cue("select")
                self._state_dirty = True
                self._send_snapshot()
            elif op == "reset_paint":
                idx = DEFAULT_PAINT.get(self.vehicle.design_id, 0)
                save_paint(self.garage_dir, self.vehicle.design_id, idx)
                self.paint_index = idx
                self.status_notice = f"已恢复原厂车漆：{SKINS[idx].name}"
                self._play_cue("select")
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
                    self._play_cue("confirm")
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
        if self.soundscape is not None:
            self.soundscape.music.select(next_station)
            self.soundscape.cues.play("radio")
        self.status_notice = f"电台：{STATIONS[next_station]}"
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
                self._start_run(self.run_mode)
            elif action_flag == 3 and self.session.phase == Phase.DRIVING:
                self._recover()
                return True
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
                self._disable_ai(reason_toast="控制连接中断，已退出 AI 驾驶")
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
            # 20 Hz 采样人工示范或试跑救车纠错样本（DAgger）
            if (self._demo_recording or self._dagger_capturing) and (self._sim_tick_count % 6 == 0):
                sim = self.session.simulation
                obs = (
                    extract_observation_from_raw(sim._raw, sim.road)
                    if hasattr(sim, "_raw")
                    else extract_observation_from_snapshot(snap, sim.road)
                )
                ctrl = self.session.last_control
                act = [float(ctrl.steering), float(ctrl.throttle) - float(ctrl.brake)]
                self._demo_obs_buf.append(obs)
                self._demo_act_buf.append(act)
            if self._dagger_capturing:
                self._dagger_ticks_left -= 1
                if self._dagger_ticks_left <= 0 or snap.collisions:
                    added = self._commit_demo_buffer()
                    self._dagger_capturing = False
                    self._training_trial_result = {
                        "notice": f"试跑人工救车 · 已采集 {added} 帧 DAgger 样本，点击「消化纠错」即可让 AI 学会",
                    }
                    self._return_to_menu()
                    break
            elif self._training_trial and (
                self._sim_tick_count >= round(self._trial_duration_s / FIXED_DT) or snap.collisions
            ):
                if self.active_map.is_endless:
                    road_s = self.session.highway.snapshot.distance
                elif hasattr(self.session.simulation, "_raw"):
                    road_s = max(0.0, float(self.session.simulation._raw.road_s) - self._trial_start_s)
                else:
                    road_s = 0.0
                self._training_trial_result = {
                    "notice": f"试跑 · {road_s:.0f} m · 碰撞 {snap.collisions}",
                }
                self._return_to_menu()
                break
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
            s_now = self._project_progress(wx, wy)
            if s_now >= self.active_map.wrap_max or s_now <= self.active_map.wrap_min:
                self._start_run("free_drive")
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
                    training_view = self.ai_training.view()
                    if training_view != self._training_view:
                        self._training_view = training_view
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
                if in_active_drive:
                    stepped, impact_peak, impacts = self._step_driving_ticks(dt)

                if self.soundscape is not None and self.audio_base is not None:
                    self.soundscape.update(
                        replace(self.session.current, impacts=impacts),
                        self.session.phase,
                        self.session.last_control,
                        audio_dt=dt,
                        countdown_ticks=self.session.countdown_ticks,
                        music_preview=self.music_preview,
                    )
                    self.audio_base.update()

                if stepped or (now - self._last_snap_t >= 0.05):
                    self._send_snapshot(impact_peak)

                if self._state_dirty or (not self.ue_connected and now - self._last_state_t >= 0.5):
                    self._send_state()

                if not stepped:
                    if in_active_drive:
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
