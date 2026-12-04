"""离线实验会话；输入和120Hz时间推进独立于窗口与播放时钟。"""

import hashlib
import json
import math
import sys
from dataclasses import asdict, dataclass, replace
from importlib import import_module
from itertools import pairwise
from pathlib import Path
from time import perf_counter

from panda3d.bullet import BulletBoxShape, BulletRigidBodyNode
from panda3d.core import BitMask32, TransformState, Vec3

from chassis_controllers import CourseBrakingController, make_course_controller
from chassis_observer import ChassisObserver, EstimatedNativeStabilityController
from driving_experiment import DrivingExperiment, ExperimentOptions
from driving_modes import DrivingMode
from iso_ride import install_iso_road
from lab_fast_backend import (
    FastLabDrivingExperiment,
    fast_backend_available,
    run_lab_batch,
    run_m2_batch,
)
from lab_inputs import LabInputError, active_fields, validate_number
from lab_maneuvers import (
    CIRCLE_BRAKING_MANEUVERS,
    FISHHOOK_RECOVERY_S,
    ISO_3888_2_ENTRY_LEAD_M,
    PATH_MANEUVERS,
    SteadyStateCriteria,
    bump_geometry,
    chirp_steering,
    cruise_gear_for_speed,
    evaluate_iso_3888_2_cones,
    evaluate_steady_circle_window,
    fishhook_completed,
    iso_3888_2_finish_distance,
    iso_3888_2_steering,
    path_command,
    path_error,
    sine_with_dwell_steering,
    steady_circle_step,
    target_speed_mps,
)
from lab_metrics import (
    DELAYED_BRAKING_MANEUVERS,
    NEW_BRAKING_MANEUVERS,
    brake_start_index,
    cg_motion,
)
from lab_records import model_fingerprint
from lab_runtime import runtime_fingerprint
from lab_signals import sample_signals
from lab_state_estimator import (
    AutomotiveSensorConfig,
    AutomotiveSensorModel,
    LabEstimatorParams,
    LabStateEstimator,
)
from vehicle_contacts import read_wheel_contacts
from vehicle_designs import vehicle_design
from vehicle_state import FIXED_DT, VehicleCommand

__all__ = [
    "ENGINEERING_PRESETS", "LAB_DEFAULTS", "LAB_DEFAULT_TIRE_MODEL", "MANEUVERS",
    "LabExperiment", "LabOptions", "install_bump", "load_coordinated_controller",
    "run_lab_batch", "run_m2_batch", "snapshot_state_digest",
]

MANEUVERS = {"braking": "直线制动", "step_steer": "阶跃转向", "circle": "固定转角",
             "sine_steer": "正弦转向", "manual": "执行器输入", "constant_radius": "定圆试验",
             "quasi_steady_circle": "准稳态定圆扫点",
             "double_lane_change": "参考双移线", "split_braking": "对开附着制动", "ride_bump":"单侧凸起 / 轮跳",
             "ride_braking":"单侧凸起 / 制动",
             "iso_rough_road": "标准等级随机路面",
             "cornering_braking": "定圆弯道制动", "steady_cornering_braking": "稳态定圆弯道制动",
             "step_steer_braking": "阶跃转向同步制动",
             "mu_jump_cornering_braking": "对接附着弯道制动",
             "full_throttle_accel": "直线全油门加速",
             "coastdown": "空挡自由滑行",
             "sine_with_dwell": "正弦停滞 (FMVSS 126)",
             "iso_3888_2": "紧急双移线 (ISO 3888-2)",
             "chirp_steer": "正弦扫频频响 (ISO 7401)",
             "fishhook": "鱼钩抗侧翻 (NHTSA)"}

ENGINEERING_PRESETS = {
    "full_throttle_accel": {"speed_kph": 0., "duration": 16.},
    "coastdown": {"speed_kph": 100., "duration": 30.},
    "sine_with_dwell": {"speed_kph": 80., "steering_deg": 8., "sine_freq_hz": .7, "duration": 5., "friction": .9},
    "iso_3888_2": {"speed_kph": 65., "duration": 8., "friction": .9},
    "chirp_steer": {"speed_kph": 80., "steering_deg": 2., "sine_freq_hz": .1, "duration": 16.},
    "fishhook": {"speed_kph": 80., "steering_deg": 6.5, "duration": 6.5, "friction": .9},
}
STEERING_ROBOT_MANEUVERS = ("sine_with_dwell", "fishhook")
FISHHOOK_INITIAL_RAMP_S = .25
FISHHOOK_MIN_DWELL_S = .15
FISHHOOK_MAX_DWELL_S = .85
FISHHOOK_ROLL_RATE_THRESHOLD_DEGPS = 1.5
FISHHOOK_ROLL_RATE_FILTER_S = .05
FISHHOOK_COUNTER_HOLD_S = 3.

MU_JUMP_DISTANCE_M = 10.
GRAVITY_MPS2 = 9.81


def snapshot_state_digest(snapshot) -> str:
    """对制动触发瞬间的完整物理状态计算确定性 SHA-256 指纹，用于验证多组对照起点一致。"""
    p = snapshot.player
    payload = {
        "tick": int(snapshot.tick),
        "position": [float(v) for v in p.position],
        "velocity": [float(v) for v in p.velocity],
        "orientation": [float(v) for v in p.orientation],
        "heading": float(p.heading),
        "steering": float(p.steering),
        "yaw_rate": float(p.dynamics.yaw_rate),
        "wheel_omega": [float(w.omega) for w in p.wheel_dynamics],
        "wheel_loads": [float(c.normal_load) for c in p.wheel_contacts],
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


@dataclass(frozen=True)
class LabOptions:
    vehicle_id: str = "reference-rwd"
    maneuver: str = "braking"
    speed_kph: float = 100.
    friction: float = 1.1
    abs_enabled: bool = True
    esc_enabled: bool = False
    duration: float = 12.
    steering_deg: float = 3.
    onset: float = .5
    seed: int = 0
    cg_height: float | None = None
    radius_m: float = 60.
    right_friction: float = .3
    tire_reference_load: float | None = None
    bump_height_m: float = .01
    bump_length_m: float = .9
    bump_distance_m: float = 6.
    controller_mode: str = "native"
    sweep_end_kph: float = 60.
    road_class: str = "C"
    feedback_source: str = "truth"
    brake_demand: float = 1.0
    tire_model: str | None = None
    controller_version: str = "v4.0"
    sine_freq_hz: float = .5
    chirp_end_hz: float = 3.5
    dwell_s: float = .5

    def __post_init__(self):
        vehicle_design(self.vehicle_id)
        if self.maneuver not in MANEUVERS:
            raise ValueError("未知试验工况")
        if self.road_class not in ("A", "B", "C", "D"):
            raise ValueError("ISO 路面等级须为 A、B、C 或 D")
        if self.feedback_source not in ("truth", "blind", "observer", "sensor_ekf"):
            raise ValueError("控制器反馈源须为 truth、blind、observer 或 sensor_ekf")
        if self.tire_model not in (None, "isotropic_circle", "pacejka52"):
            raise ValueError(f"未知试验轮胎模型：{self.tire_model!r}")
        if self.controller_version not in ("v3.0", "v4.0"):
            raise ValueError(f"未知控制器版本：{self.controller_version!r}")
        for key, value in (("speed", self.speed_kph), ("mu", self.friction),
                ("radius", self.radius_m), ("right_mu", self.right_friction),
                ("duration", self.duration), ("onset", self.onset),
                ("bump_height", self.bump_height_m), ("bump_length", self.bump_length_m),
                ("bump_distance", self.bump_distance_m), ("sweep_end", self.sweep_end_kph),
                ("brake_demand", self.brake_demand), ("sine_freq", self.sine_freq_hz),
                ("chirp_end", self.chirp_end_hz), ("dwell", self.dwell_s)):
            validate_number(key, value)
        validate_number("steer", self.steering_deg)
        if self.cg_height is not None:
            validate_number("cg", self.cg_height)
        if self.tire_reference_load is not None:
            validate_number("tire_load", self.tire_reference_load)


LAB_DEFAULTS = LabOptions()
LAB_DEFAULT_TIRE_MODEL = "pacejka52"


def load_coordinated_controller():
    """显式调用时兼容旧课程控制器，独立仓库使用内置 D。"""
    homework = Path(__file__).resolve().parents[2] / "汽车理论" / "作业"
    source = homework / "cornering_braking_control" / "src" / "abs_dyc_controller.py"
    if not source.is_file():
        return make_course_controller("D", version="v4.0", feedback_source="truth")
    import_root = str(homework)
    added = import_root not in sys.path
    if added:
        sys.path.insert(0, import_root)
    try:
        module = import_module("cornering_braking_control.src.abs_dyc_controller")
    except ModuleNotFoundError as error:
        raise ValueError(f"无法加载 ABS–DYC 协调控制器，缺少模块：{error.name}") from error
    finally:
        if added:
            sys.path.remove(import_root)
    return module.CoordinatedABSDYCController()


class LabExperiment:
    def __init__(self, options=LAB_DEFAULTS, *, config=None, nominal_config=None,
                 parameter_metadata=None, runtime_profile="reference", controller=None,
                 steady_criteria: SteadyStateCriteria | None = None,
                 precheck_feasibility: bool = True,
                 observer_sensor_config: AutomotiveSensorConfig | None = None,
                 observer_params: LabEstimatorParams | None = None,
                 backend: str = "auto",
                 reuse_settle: bool = True,
                 iso_road_entry: str = "continuous",
                 keep_native_controls: bool | None = None):
        if backend not in ("auto", "fast_cpp", "reference"):
            raise ValueError(f"未知求解器后端：{backend!r}，须为 auto / fast_cpp / reference")
        if iso_road_entry not in ("continuous", "reference"):
            raise ValueError(f"未知 ISO 路面引入模式：{iso_road_entry!r}")
        if controller is None and options.controller_mode in (
            "coord_abs_dyc", "course_A", "course_B", "course_C", "course_D"
        ):
            controller = make_course_controller(
                "D" if options.controller_mode == "coord_abs_dyc" else options.controller_mode[-1],
                version=options.controller_version,
                feedback_source=options.feedback_source,
            )
        elif (controller is None and options.feedback_source == "sensor_ekf"
              and options.controller_mode == "native"
              and (options.abs_enabled or options.esc_enabled)):
            controller = EstimatedNativeStabilityController(seed=options.seed + 100)
        self.options = options
        self.design = vehicle_design(options.vehicle_id)
        self.parameter_metadata = parameter_metadata
        self.effective_abs = options.abs_enabled
        self.effective_esc = options.esc_enabled
        self.feedback_source = options.feedback_source
        if runtime_profile not in ("reference", "game"):
            raise ValueError("未知实验积分配置")
        self.runtime_profile = runtime_profile
        if keep_native_controls is None:
            internal_controls = controller is None and options.feedback_source not in ("sensor_ekf", "observer")
            tcs_override = False if controller is not None else None
        else:
            internal_controls = bool(keep_native_controls)
            tcs_override = None if internal_controls else False
        config = DrivingMode.SIMULATION.configured_vehicle(
            options.abs_enabled if internal_controls else False,
            tcs_enabled=tcs_override,
            esc_enabled=options.esc_enabled if internal_controls else False,
            base_config=self.design.config if config is None else config)
        config = replace(config, road_friction=options.friction)
        if options.maneuver in ("split_braking", "mu_jump_cornering_braking"):
            config = replace(config, grass_friction=options.right_friction,
                             grass_rolling_coefficient=config.rolling_coefficient)
        if options.cg_height is not None:
            config = replace(config, center_of_mass_height=options.cg_height)
        if options.tire_reference_load is not None:
            config = replace(config, tire_reference_load=options.tire_reference_load)
        if options.tire_model is not None:
            config = replace(config, tire_model=options.tire_model)
        if runtime_profile == "game":
            config = DrivingMode.GAME.configured_vehicle(base_config=config)
        self.steering_robot = None
        if options.maneuver in STEERING_ROBOT_MANEUVERS:
            self.steering_robot = {
                "steering_rate": max(config.steering_rate, 160.),
                "steering_response": max(config.steering_response, 25.),
                "steering_return": max(config.steering_return, 25.),
            }
            config = replace(config, **self.steering_robot)
        self.config = config
        self.nominal_config = config if nominal_config is None else nominal_config
        self.active_tire_model = self.config.tire_model
        self._observer_sensor_config = observer_sensor_config
        self._observer_params = observer_params
        self.lab_sensor_model: AutomotiveSensorModel | None = None
        self.lab_estimator: LabStateEstimator | None = None
        self._lab_observer_ready = False
        self.latest_lab_estimate = None
        if (
            options.feedback_source == "blind"
            and isinstance(controller, CourseBrakingController)
            and controller.fixed_mu_override is None
        ):
            controller.fixed_mu_override = float(self.nominal_config.road_friction)
        self.steady_criteria = SteadyStateCriteria() if steady_criteria is None else steady_criteria
        self.precheck_feasibility = bool(precheck_feasibility)
        if "steer" in active_fields(options.maneuver) and abs(options.steering_deg) > config.steering_degrees:
            raise LabInputError("steer", f"目标转角须在当前模型的±{config.steering_degrees:g}°范围内。")
        if options.maneuver in ("ride_bump","ride_braking") and not config.unsprung_enabled:
            raise ValueError("轮跳/颠簸制动需要独立轮心模型，请先导入对应工程配置")
        if backend == "fast_cpp":
            if not fast_backend_available():
                raise RuntimeError("C++20 高速求解后端 fast_engine.dll 不可用，请先编译 native/fast_solver/build.py")
            if not config.unsprung_enabled:
                config = replace(config, unsprung_enabled=True)
                self.config = config
                if nominal_config is None:
                    self.nominal_config = config
            self.backend = "fast_cpp"
        elif backend == "auto":
            if fast_backend_available() and runtime_profile == "reference":
                if not config.unsprung_enabled:
                    config = replace(config, unsprung_enabled=True)
                    self.config = config
                    if nominal_config is None:
                        self.nominal_config = config
                self.backend = "fast_cpp"
            else:
                self.backend = "reference"
        else:
            self.backend = "reference"
        self._native_gr86_protocol = (
            self.backend == "fast_cpp" and options.vehicle_id == "gr86-2022-premium-6mt"
            and options.maneuver in ENGINEERING_PRESETS
        )
        if self._native_gr86_protocol and config.tire_substeps == 2:
            # 两机械子步在现有 Lab DLL 的 GR86 静置落车阶段返回 -3。
            self.config = config = replace(config, tire_substeps=1)
            if nominal_config is None:
                self.nominal_config = config
        self.source_start = model_fingerprint()
        self.runtime_start = runtime_fingerprint()
        self.controller = controller
        self.controller_telemetry = getattr(controller, "telemetry", None)
        self.compute_seconds = 0.
        self.error = None
        self.reason = None
        self.paused = True
        self.closed = False
        self.manual_command = VehicleCommand(gear=0, clutch=0.)
        self.speed_integral = 0.
        self.radial_integral = 0.
        self.latched_steering = None
        self.braking_distance = 0.
        self.controller_trace = [None]
        self.phase: str | None = None
        self.fishhook_report: dict | None = None
        if options.maneuver == "fishhook":
            self.phase = "approach"
            amplitude = options.steering_deg
            limit = self.config.steering_degrees
            counter = max(-limit, min(limit, -2. * amplitude))
            self.fishhook_report = {
                "countersteer_time_s": None,
                "countersteer_trigger": None,
                "first_peak_steering_deg": amplitude,
                "countersteer_target_deg": counter,
                "min_two_wheel_load_N": None,
                "two_wheel_lift": False,
            }
            self._fishhook_phase_start = options.onset
            self._fishhook_roll_rate = 0.
            # 反打沿用首段斜坡的转向速率。
            self._fishhook_counter_ramp_s = (
                FISHHOOK_INITIAL_RAMP_S * abs(counter - amplitude) / abs(amplitude)
                if amplitude else FISHHOOK_INITIAL_RAMP_S
            )
        self.brake_onset_tick: int | None = None
        self.brake_onset_time: float | None = None
        self.brake_onset_state_sha256: str | None = None
        self.steady_report: dict | None = None
        self.cruise_gear: int | None = None
        if options.maneuver in ("steady_cornering_braking", "iso_3888_2", "chirp_steer"):
            # GR86 原生扫频用较低巡航挡，避免默认挡在负荷反复变化时出现 -3。
            target_rpm = 4200. if self._native_gr86_protocol and options.maneuver == "chirp_steer" else 3200.
            self.cruise_gear = cruise_gear_for_speed(options.speed_kph / 3.6, config, target_rpm=target_rpm)
        self.initial_gear = self.cruise_gear
        if self._native_gr86_protocol and options.maneuver in ("coastdown", *STEERING_ROBOT_MANEUVERS):
            # 先同步滚动初值。第一拍仍请求空挡与离合分离，保留真实脱挡瞬态。
            self.initial_gear = cruise_gear_for_speed(options.speed_kph / 3.6, config)
        self.iso_road_info = None
        if self.backend == "fast_cpp":
            self.experiment = FastLabDrivingExperiment(
                options,
                self.config,
                cruise_gear=self.initial_gear,
                reuse_settle=reuse_settle,
                iso_road_entry=iso_road_entry,
            )
            self.iso_road_info = self.experiment.simulation.iso_road_info
        else:
            self.experiment = DrivingExperiment(config, ExperimentOptions(seed=options.seed, track="lab"))
        try:
            initial_command = VehicleCommand(gear=0, clutch=0.)
            if self.backend == "fast_cpp":
                initial = self.experiment.simulation.snapshot()
            else:
                simulation = self.experiment.simulation
                if options.maneuver == "split_braking":
                    # 道路分类读取实际轮胎接触点x；车轮跨越分界线时随空间位置改变。
                    boundary = simulation.spawn[0]
                    simulation.on_asphalt = lambda x, y: x < boundary
                elif options.maneuver == "mu_jump_cornering_braking":
                    # 完成拍累计质心水平路程，达阈值后下一拍四轮同时进入新附着。
                    simulation.on_asphalt = lambda x, y: self.braking_distance < MU_JUMP_DISTANCE_M
                if options.maneuver in ("split_braking", "mu_jump_cornering_braking"):
                    simulation.player.on_asphalt = simulation.on_asphalt
                simulation.settle_initial()
                # 先在真实固定步释放落地锁车制动，再施加研究初速；不把预载压力带入试验。
                for _ in range(max(1, math.ceil(8*config.braking.response_time/FIXED_DT))):
                    simulation.step(initial_command)
                if options.maneuver in ("ride_bump","ride_braking"):
                    install_bump(simulation,options,config)
                if options.maneuver == "iso_rough_road":
                    self.iso_road_info = install_iso_road(
                        simulation,
                        road_class=options.road_class,
                        length_m=max(160.0, (options.speed_kph / 3.6) * options.duration + 40.0),
                        seed=options.seed,
                    )
                # 只在初始化设置滚动初值；试验中的姿态/轮速全部由真实物理推进。
                player = simulation.player
                player.initialize_rolling(options.speed_kph/3.6, gear=self.cruise_gear)
                initial = simulation.snapshot()
                if not config.unsprung_enabled:
                    player.tires.observe(player._chassis,
                        read_wheel_contacts(player._vehicle, player.on_asphalt), initial.tick)
                initial = simulation.snapshot()
            self.start_time = initial.time
            self.initial_collisions = initial.collisions
            self.snapshots = [initial]
            self.commands = [initial_command]
            if options.maneuver == "steady_cornering_braking":
                v0_mps = options.speed_kph / 3.6
                ay_req = v0_mps * v0_mps / options.radius_m
                mu_g = options.friction * GRAVITY_MPS2
                if self.precheck_feasibility and ay_req >= mu_g:
                    self.phase = "infeasible_precheck"
                    self.reason = "infeasible_precheck"
                    self.steady_report = {
                        "passed": False,
                        "precheck_failed": True,
                        "required_ay_mps2": ay_req,
                        "mu_g_mps2": mu_g,
                        "failed_checks": ["v2_over_R_ge_mu_g"],
                        "criteria": asdict(self.steady_criteria),
                    }
                else:
                    self.phase = "approach_circle"
            self.observer = None
            if options.feedback_source == "sensor_ekf":
                if isinstance(controller, EstimatedNativeStabilityController):
                    self.observer = controller.observer
                else:
                    self.observer = ChassisObserver(initial, self.nominal_config, seed=options.seed + 100)
            elif options.feedback_source == "observer":
                # 故意使用标称 isotropic_circle 配置构造内部 Dugoff 观测器，与 Pac5.2 被控对象保持显式失配
                obs_nom = replace(self.nominal_config, tire_model="isotropic_circle")
                s_cfg = (
                    AutomotiveSensorConfig(enabled=True)
                    if self._observer_sensor_config is None
                    else self._observer_sensor_config
                )
                e_params = (
                    LabEstimatorParams(mu_init=float(self.nominal_config.road_friction))
                    if self._observer_params is None
                    else self._observer_params
                )
                self.lab_sensor_model = AutomotiveSensorModel(obs_nom, sensor_cfg=s_cfg, seed=options.seed + 42)
                self.lab_estimator = LabStateEstimator(obs_nom, params=e_params)
                if options.maneuver != "steady_cornering_braking":
                    self._reset_lab_observer(initial)
                    if controller is not None and hasattr(controller, "set_estimate"):
                        controller.set_estimate(self.latest_lab_estimate)
            if controller is not None and options.maneuver != "steady_cornering_braking":
                controller.reset(self.nominal_config, options, initial)
            initial_estimate = self.observer.observe(initial) if self.observer is not None else None
            self.samples = [sample_signals(initial, self.commands[0], self.start_time,
                                           config=self.config, estimate=initial_estimate, phase=self.phase)]
            self.samples[0]["path_error"] = path_error(options, initial.player, initial.player, self.config)
            if self.fishhook_report is not None:
                self._record_fishhook_load(self.samples[0])
            self.distance = 0.
        except Exception:
            self.experiment.close()
            raise

    @property
    def current(self):
        return self.snapshots[-1]

    @property
    def elapsed(self):
        return (len(self.snapshots)-1)*FIXED_DT

    @property
    def done(self):
        return self.reason is not None

    def _reset_lab_observer(self, snapshot) -> None:
        """在试验初态或 steady_cornering_braking 切入制动瞬间初始化 P4-B 文献观测器。"""
        if self.lab_sensor_model is None or self.lab_estimator is None:
            return
        p = snapshot.player
        u0 = float(p.speed)
        b0 = -math.radians(float(p.dynamics.sideslip)) if abs(u0) > 1.0 else 0.0
        om0 = tuple(max(0.0, float(w.relative_omega)) for w in p.wheel_dynamics)
        self.lab_sensor_model.reset(om0)
        self.lab_estimator.reset(
            u0_mps=u0,
            v0_mps=abs(u0) * math.tan(b0),
            r0_radps=float(p.dynamics.yaw_rate),
            mu_init=float(self.nominal_config.road_friction),
            initial_omegas=om0,
        )
        meas0 = self.lab_sensor_model.sample_snapshot(snapshot, (0.0, 0.0, 0.0, 0.0), FIXED_DT)
        self.latest_lab_estimate = self.lab_estimator.step(meas0, FIXED_DT)
        self._lab_observer_ready = True

    def _step_lab_observer(self, snapshot, prev_command: VehicleCommand):
        """步进一拍 P4-B 文献观测器（仅读取车规可测信号与上一拍制动指令压力）。"""
        if self.lab_sensor_model is None or self.lab_estimator is None:
            return None
        if not self._lab_observer_ready:
            self._reset_lab_observer(snapshot)
            return self.latest_lab_estimate
        p_prev = (
            tuple(float(v) for v in prev_command.wheel_brakes)
            if prev_command.wheel_brakes is not None
            else (float(prev_command.brake),) * 4
        )
        meas = self.lab_sensor_model.sample_snapshot(snapshot, p_prev, FIXED_DT)
        self.latest_lab_estimate = self.lab_estimator.step(meas, FIXED_DT)
        return self.latest_lab_estimate

    def _advance_fishhook_phase(self, time):
        if time < self.options.onset:
            return
        prev_rate = self._fishhook_roll_rate
        if len(self.snapshots) > 1:
            rate = (self.current.player.roll - self.snapshots[-2].player.roll) / FIXED_DT
            alpha = FIXED_DT / (FISHHOOK_ROLL_RATE_FILTER_S + FIXED_DT)
            self._fishhook_roll_rate += alpha * (rate - prev_rate)
        phase_time = time - self._fishhook_phase_start + 1e-9
        if self.phase == "approach":
            self.phase = "ramp_1"
        if self.phase == "ramp_1" and phase_time >= FISHHOOK_INITIAL_RAMP_S:
            self.phase = "dwell_for_roll_zero"
            self._fishhook_phase_start = time
        elif self.phase == "dwell_for_roll_zero" and phase_time >= FISHHOOK_MIN_DWELL_S:
            roll_rate = self._fishhook_roll_rate
            near_zero = abs(roll_rate) <= FISHHOOK_ROLL_RATE_THRESHOLD_DEGPS or prev_rate * roll_rate < 0.
            if near_zero or phase_time >= FISHHOOK_MAX_DWELL_S:
                self.phase = "counter_ramp"
                self._fishhook_phase_start = time
                self.fishhook_report["countersteer_time_s"] = time
                self.fishhook_report["countersteer_trigger"] = "roll_rate_zero" if near_zero else "timeout"
        elif self.phase == "counter_ramp" and phase_time >= self._fishhook_counter_ramp_s:
            self.phase = "counter_hold"
            self._fishhook_phase_start = time
        elif self.phase == "counter_hold" and phase_time >= FISHHOOK_COUNTER_HOLD_S:
            self.phase = "recovery"
            self._fishhook_phase_start = time

    def _record_fishhook_load(self, row):
        # 同侧前后轮必须在同一拍卸载。
        report = self.fishhook_report
        for front, rear in (("fl", "rl"), ("fr", "rr")):
            front_n, rear_n = row[f"sample_load_{front}"], row[f"sample_load_{rear}"]
            side_load = front_n + rear_n
            minimum = report["min_two_wheel_load_N"]
            report["min_two_wheel_load_N"] = side_load if minimum is None else min(minimum, side_load)
            report["two_wheel_lift"] |= front_n <= 0. and rear_n <= 0.

    def _fishhook_steering(self, time):
        elapsed = time - self._fishhook_phase_start
        initial = self.fishhook_report["first_peak_steering_deg"]
        counter = self.fishhook_report["countersteer_target_deg"]
        if self.phase == "ramp_1":
            return initial * min(1., max(0., elapsed / FISHHOOK_INITIAL_RAMP_S))
        if self.phase == "dwell_for_roll_zero":
            return initial
        if self.phase == "counter_ramp":
            fraction = min(1., elapsed / self._fishhook_counter_ramp_s)
            return initial + (counter - initial) * fraction
        if self.phase == "counter_hold":
            return counter
        if self.phase == "recovery":
            fraction = min(1., elapsed / FISHHOOK_RECOVERY_S)
            return counter * (1. - fraction*fraction*(3. - 2.*fraction))
        return 0.

    def command_at(self, time):
        options = self.options
        if options.maneuver == "manual":
            return self.manual_command
        if options.maneuver == "full_throttle_accel":
            return VehicleCommand(throttle=1., direction=1)
        if options.maneuver == "coastdown":
            return VehicleCommand(gear=0, clutch=0.)
        if options.maneuver == "sine_with_dwell":
            return VehicleCommand(steering=sine_with_dwell_steering(time, options), gear=0, clutch=0.)
        if options.maneuver == "fishhook":
            return VehicleCommand(steering=self._fishhook_steering(time), gear=0, clutch=0.)
        if options.maneuver == "iso_3888_2":
            initial = self.snapshots[0].player
            state = self.current.player
            if state.position[1] - initial.position[1] >= ISO_3888_2_ENTRY_LEAD_M:
                steering = iso_3888_2_steering(state, initial, self.config)
                return VehicleCommand(steering=steering, direction=1, gear=self.cruise_gear, clutch=1.)
            return self._cruise_command(0.)
        if options.maneuver=="ride_bump":
            return VehicleCommand(gear=0,clutch=0.)
        if options.maneuver=="ride_braking":
            return VehicleCommand(gear=0,clutch=0.,brake=options.brake_demand if time>=options.onset else 0.)
        if options.maneuver == "steady_cornering_braking":
            if self.phase in ("brake_latch", "braking"):
                steering = self.current.player.steering if self.latched_steering is None else self.latched_steering
                return VehicleCommand(steering=steering, throttle=0., brake=options.brake_demand,
                                      gear=0, clutch=0.)
            cmd, _, _ = steady_circle_step(
                options, self.current.player, self.snapshots[0].player, self.config,
                self.speed_integral, self.radial_integral, FIXED_DT, gear=self.cruise_gear,
            )
            return cmd
        if options.maneuver in PATH_MANEUVERS:
            if options.maneuver in CIRCLE_BRAKING_MANEUVERS:
                if time >= options.onset:
                    steering = self.current.player.steering if self.latched_steering is None else self.latched_steering
                    return VehicleCommand(steering=steering, brake=options.brake_demand, gear=0, clutch=0.)
                # 空挡滑行建立侧向加速度，避免高速自动挂挡反拖后轮。
                steering = path_command(options, self.current.player, self.snapshots[0].player,
                                        self.config, 0.).steering
                return VehicleCommand(steering=steering, throttle=0., brake=0., gear=0, clutch=0.)
            return path_command(options, self.current.player, self.snapshots[0].player,
                                self.config, self.speed_integral, target_speed_mps(options, time))
        if options.maneuver == "iso_rough_road":
            return self._cruise_command(0.)
        if options.maneuver == "chirp_steer":
            return self._cruise_command(chirp_steering(time, options))
        steering, brake = 0., 0.
        if options.maneuver in ("braking", "split_braking"):
            brake = options.brake_demand
        elif time >= options.onset:
            steering = options.steering_deg
            if options.maneuver == "step_steer_braking":
                brake = options.brake_demand
            elif options.maneuver == "sine_steer":
                steering *= math.sin(2*math.pi*options.sine_freq_hz*(time-options.onset))
        return VehicleCommand(steering=steering, brake=brake, gear=0, clutch=0.)

    def _cruise_command(self, steering):
        error = self.options.speed_kph / 3.6 - self.current.player.speed
        throttle = max(0., min(1., .12 + .20 * error + self.speed_integral))
        brake = max(0., min(1., -.12 * error)) if error < -1. else 0.
        return VehicleCommand(steering=steering, throttle=throttle, brake=brake, direction=1,
                              gear=self.cruise_gear, clutch=1. if self.cruise_gear is not None else None)

    def step(self, command=None):
        """单步不受暂停按钮影响；每次严格完成一个外层机械拍。"""
        if self.closed or self.done:
            raise RuntimeError("实验已结束或关闭，请新建试验")
        maneuver = self.options.maneuver
        elapsed = self.elapsed
        is_steady_cb = maneuver == "steady_cornering_braking"
        after_onset = (self.phase in ("brake_latch", "braking")) if is_steady_cb else (elapsed >= self.options.onset)
        previous = self.current
        if maneuver == "fishhook":
            self._advance_fishhook_phase(elapsed)
        if is_steady_cb and self.phase == "brake_latch":
            self.phase = "braking"
        if not is_steady_cb and maneuver in CIRCLE_BRAKING_MANEUVERS and after_onset and self.latched_steering is None:
            self.latched_steering = previous.player.steering
        if command is None:
            if is_steady_cb and not after_onset:
                command, self.speed_integral, self.radial_integral = steady_circle_step(
                    self.options, self.current.player, self.snapshots[0].player, self.config,
                    self.speed_integral, self.radial_integral, FIXED_DT, gear=self.cruise_gear,
                )
            else:
                if maneuver in PATH_MANEUVERS and maneuver not in CIRCLE_BRAKING_MANEUVERS:
                    error = target_speed_mps(self.options, elapsed) - self.current.player.speed
                    self.speed_integral = max(-.1, min(.4, self.speed_integral+.08*error*FIXED_DT))
                elif (maneuver in ("iso_rough_road", "chirp_steer")
                      or (maneuver == "iso_3888_2" and
                          previous.player.position[1] - self.snapshots[0].player.position[1] < ISO_3888_2_ENTRY_LEAD_M)):
                    error = self.options.speed_kph/3.6 - self.current.player.speed
                    self.speed_integral = max(-.1, min(.4, self.speed_integral+.08*error*FIXED_DT))
                command = self.command_at(elapsed)
        started = perf_counter()
        controller_active = self.controller is not None and (not is_steady_cb or after_onset)
        try:
            if controller_active:
                if self.lab_estimator is not None and hasattr(self.controller, "set_estimate"):
                    lab_est = self._step_lab_observer(previous, self.commands[-1])
                    self.controller.set_estimate(lab_est)
                    controller_snapshot = previous
                elif self.observer is not None and not isinstance(self.controller, EstimatedNativeStabilityController):
                    est = self.observer.observe(previous)
                    if hasattr(self.controller, "set_estimate"):
                        self.controller.set_estimate(est)
                    controller_snapshot = self.observer.adapt_snapshot(previous, est)
                else:
                    controller_snapshot = previous
                command = self.controller.compute(controller_snapshot, command, elapsed, FIXED_DT)
            if self.backend == "fast_cpp" and maneuver == "mu_jump_cornering_braking":
                self.experiment.simulation.set_mu_jump(self.braking_distance >= MU_JUMP_DISTANCE_M)
            self.experiment.simulation.step(command)
            state = self.experiment.simulation.snapshot()
            telemetry = None if (not controller_active or self.controller_telemetry is None) else dict(self.controller_telemetry())
        except (ArithmeticError, ValueError, RuntimeError) as error:
            self.reason, self.error, self.paused = "failed", str(error), True
            raise
        finally:
            self.compute_seconds += perf_counter()-started
        self.snapshots.append(state)
        self.commands.append(command)
        estimate = self.observer.observe(state) if self.observer is not None else None
        step_phase = self.phase
        sample = sample_signals(state, command, self.start_time,
                                config=self.config, estimate=estimate, phase=step_phase)
        sample["path_error"] = path_error(self.options, state.player, self.snapshots[0].player, self.config)
        self.samples.append(sample)
        if self.fishhook_report is not None:
            self._record_fishhook_load(sample)
        if self.controller is not None:
            if estimate is not None and telemetry is not None:
                telemetry.setdefault("est_vx_mps", estimate.vx_mps)
                telemetry.setdefault("est_vy_right_mps", estimate.vy_right_mps)
                telemetry.setdefault("est_yaw_rate_radps", estimate.yaw_rate_radps)
                telemetry.setdefault("est_sideslip_deg", estimate.sideslip_deg)
                telemetry.setdefault("est_mu", estimate.mu_est)
            elif self.latest_lab_estimate is not None and telemetry is not None:
                le = self.latest_lab_estimate
                telemetry.setdefault("est_u_mps", le.u_mps)
                telemetry.setdefault("est_beta_deg", math.degrees(le.beta_rad))
                telemetry.setdefault("est_r_radps", le.r_radps)
                telemetry.setdefault("est_mu_mean", le.mu_mean)
                for idx, w_name in enumerate(("fl", "fr", "rl", "rr")):
                    telemetry.setdefault(f"est_mu_{w_name}", le.mu_wheels[idx])
            self.controller_trace.append(telemetry)
        self.distance += math.dist(previous.player.position, state.player.position)
        if maneuver == "mu_jump_cornering_braking" and after_onset:
            self.braking_distance += math.dist(cg_motion(previous.player)[0][:2], cg_motion(state.player)[0][:2])

        # 显式稳态判定状态转移：未达稳态严禁进入制动阶段
        if is_steady_cb and not after_onset and self.elapsed >= self.steady_criteria.min_approach_s - 1e-9:
            self.phase = "steady_verify"
            self.samples[-1]["phase"] = self.phase
            report = evaluate_steady_circle_window(
                self.samples, self.options.speed_kph / 3.6, self.options.radius_m, self.steady_criteria
            )
            self.steady_report = report
            if report["passed"]:
                self.phase = "brake_latch"
                self.samples[-1]["phase"] = self.phase
                self.latched_steering = state.player.steering
                self.brake_onset_tick = len(self.snapshots) - 1
                self.brake_onset_time = self.elapsed
                self.brake_onset_state_sha256 = snapshot_state_digest(state)
                if self.controller is not None:
                    if self.lab_estimator is not None and hasattr(self.controller, "set_estimate"):
                        self._reset_lab_observer(state)
                        self.controller.set_estimate(self.latest_lab_estimate)
                    elif self.observer is not None and hasattr(self.controller, "set_estimate"):
                        self.controller.set_estimate(self.observer.observe(state))
                    self.controller.reset(self.nominal_config, self.options, state)
            elif self.elapsed >= self.steady_criteria.max_entry_s - 1e-9:
                self.phase = "steady_state_not_reached"
                self.samples[-1]["phase"] = self.phase
                self.reason = "steady_state_not_reached"

        stop_check = (maneuver in ("braking", "split_braking")
                      or (maneuver == "ride_braking" and self.elapsed >= self.options.onset)
                      or (maneuver in NEW_BRAKING_MANEUVERS and after_onset))
        if state.collisions > self.initial_collisions:
            self.reason = "collision"
        elif "player_reset" in state.events:
            self.reason = "reset"
        elif (maneuver == "iso_3888_2" and
              state.player.position[1] - self.snapshots[0].player.position[1] >= iso_3888_2_finish_distance(self.config)):
            self.reason = "corridor_finished"
        elif maneuver == "coastdown" and math.hypot(*state.player.velocity[:2]) < .5:
            self.reason = "stopped"
        elif stop_check:
            velocity = (cg_motion(state.player)[1] if maneuver in DELAYED_BRAKING_MANEUVERS
                        else state.player.velocity)
            if math.hypot(*velocity[:2]) <= .1:
                self.reason = "stopped"
        if self.reason is None:
            if is_steady_cb:
                if self.brake_onset_time is not None and (self.elapsed - self.brake_onset_time) >= self.options.duration - 1e-9:
                    self.reason = "time_limit"
            elif len(self.samples)-1 >= math.ceil(self.options.duration/FIXED_DT):
                self.reason = "time_limit"
        if self.done:
            self.paused = True
        return state

    def advance(self, budget_seconds=.006):
        """界面分批离线计算；预算只限制本帧工作量，不改变积分步或丢弃时间。"""
        if self.paused or self.done:
            return 0
        started, count = perf_counter(), 0
        while perf_counter()-started < budget_seconds and not self.done:
            self.step()
            count += 1
        return count

    def summary(self):
        errors = [abs(row["path_error"]) for row in self.samples if row["path_error"] is not None]
        summary = {"status": self.reason or ("paused" if self.paused else "running"),
                "backend": self.backend,
                "reason": self.reason, "error": self.error,
                "simulation_seconds": self.elapsed, "compute_seconds": self.compute_seconds,
                "distance_m": self.distance,
                "stopping_distance_m": self.distance if self.reason == "stopped" else None,
                "peak_deceleration_mps2": min(row["ax"] for row in self.samples),
                "peak_lateral_acceleration_mps2": max(abs(row["ay"]) for row in self.samples),
                "peak_yaw_rate_radps": max(abs(row["yaw"]) for row in self.samples),
                "mean_path_error_m": sum(errors)/len(errors) if errors else None,
                "maximum_path_error_m": max(errors) if errors else None,
                "abs_ticks": sum(any(row[f"abs_{wheel}"] for wheel in ("fl", "fr", "rl", "rr"))
                                 for row in self.samples[1:]),
                "ticks": len(self.samples)-1, "initialization_ticks": self.snapshots[0].tick,
                "options": asdict(self.options)}
        if self.options.maneuver=="ride_braking":
            accelerations = [row["cg_ax"] for row in self.samples if row["cg_ax"] is not None]
            summary["peak_deceleration_mps2"] = min(accelerations) if accelerations else None
        if self.options.maneuver in DELAYED_BRAKING_MANEUVERS:
            index = (self.brake_onset_tick if self.options.maneuver == "steady_cornering_braking"
                     else brake_start_index(self.samples, self.options.maneuver))
            summary["braking_reference"] = None if index is None else {
                "tick": index,
                "time_s": self.samples[index]["time"],
                "speed_mps": math.hypot(*cg_motion(self.snapshots[index].player)[1][:2]),
                "latched_steering_deg": self.latched_steering,
                "onset_state_sha256": self.brake_onset_state_sha256,
                "distance_basis": "制动请求前样本至停止，整车质量加权CG水平路径"}
            summary["stopping_distance_m"] = None
            summary["braking_duration_s"] = None
            if self.reason == "stopped" and index is not None:
                positions = [cg_motion(s.player)[0] for s in self.snapshots[index:]]
                summary["stopping_distance_m"] = sum(math.dist(a[:2], b[:2]) for a, b in pairwise(positions))
                summary["braking_duration_s"] = self.samples[-1]["time"] - self.samples[index]["time"]
        if self.options.maneuver == "steady_cornering_braking":
            summary["phase"] = self.phase
            summary["cruise_gear"] = self.cruise_gear
            summary["brake_onset_tick"] = self.brake_onset_tick
            summary["brake_onset_time_s"] = self.brake_onset_time
            summary["brake_onset_state_sha256"] = self.brake_onset_state_sha256
            summary["steady_report"] = self.steady_report
        if self.steering_robot is not None:
            summary["steering_robot"] = dict(self.steering_robot)
        if self._native_gr86_protocol:
            summary["native_initialization"] = {
                "tire_substeps": self.config.tire_substeps,
                "initial_gear": self.snapshots[0].player.gear,
            }
        if self.options.maneuver == "iso_3888_2":
            summary["iso_3888_2_report"] = evaluate_iso_3888_2_cones(self.snapshots, self.config)
        if self.fishhook_report is not None:
            summary["phase"] = self.phase
            summary["fishhook_report"] = dict(self.fishhook_report, completed=fishhook_completed(self.samples))
        return summary

    def close(self):
        if not self.closed:
            self.experiment.close()
            self.closed = True


def install_bump(simulation, options, config):
    """左侧实体路面刺激；几何与碰撞留在唯一世界，运行中不移动道路或车轮。"""
    center, half = bump_geometry(options, simulation.player.reference_pose().getPos(), config)
    body = BulletRigidBodyNode("lab-left-bump")
    shape = BulletBoxShape(Vec3(*half))
    shape.setMargin(0.)
    body.addShape(shape)
    body.setTransform(TransformState.makePos(Vec3(*center)))
    body.setIntoCollideMask(BitMask32(7))
    simulation._world.attachRigidBody(body)
    simulation._prop_bodies.append(body)
