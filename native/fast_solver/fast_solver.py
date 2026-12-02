"""ctypes declarations and CoastalDrive parameter translation for fast_engine.dll."""

import ctypes as ct
from functools import lru_cache
from itertools import permutations
import math
from pathlib import Path
import sys
from dataclasses import dataclass, replace
from threading import RLock

import numpy as np

HERE = Path(__file__).resolve().parent
COASTAL = HERE.parents[1] if (HERE.parents[1] / "src" / "lab_experiment.py").is_file() else HERE.parents[1] / "CoastalDrive"
D, I, P = ct.c_double, ct.c_int, ct.c_void_p
DT = 1 / 120
MANEUVERS = (
    "braking", "split_braking", "step_steer", "sine_steer", "circle", "step_steer_braking",
    "ride_bump", "ride_braking", "iso_rough_road", "constant_radius", "double_lane_change",
    "cornering_braking", "mu_jump_cornering_braking",
    "manual", "quasi_steady_circle", "steady_cornering_braking",
)
WHEEL_NAMES = ("fl", "fr", "rl", "rr")


@dataclass(frozen=True)
class FastOptions:
    """Headless scenario settings for the bundled reference RWD vehicle."""

    maneuver: str = "braking"
    speed_kph: float = 100.
    friction: float = 1.1
    abs_enabled: bool = True
    esc_enabled: bool = False
    duration: float = 12.
    steering_deg: float = 3.
    onset: float = .5
    seed: int = 0
    radius_m: float = 60.
    right_friction: float = .3
    bump_height_m: float = .01
    bump_length_m: float = .9
    bump_distance_m: float = 6.
    road_class: str = "C"
    brake_demand: float = 1.
    tire_model: str | None = None
    vehicle_id: str = "reference-rwd"
    cg_height: float | None = None
    tire_reference_load: float | None = None
    controller_mode: str = "native"
    feedback_source: str = "truth"


def doubles(spec):
    fields = []
    for item in spec.split():
        name, *shape = item.split(":")
        kind = D
        for dimension in reversed(shape):
            kind *= int(dimension)
        fields.append((name, kind))
    return fields


def fill(dst, field, value):
    target = getattr(dst, field)
    if isinstance(target, ct.Array):
        array = np.ctypeslib.as_array(target)
        values = np.asarray(value, dtype=np.float64)
        if values.ndim == array.ndim and values.shape != array.shape:
            array[:len(values)] = values
        else:
            array[...] = values
    else:
        setattr(dst, field, value)


def extract(target, source, **overrides):
    for field, _ in target._fields_:
        value = overrides[field] if field in overrides else getattr(source, field)
        fill(target, field, value)


class BodyParams(ct.Structure):
    _fields_ = doubles("""
        sprung_mass principal_axes:3:3 principal_inertia:3 partition_center:3
        wheel_arms:4:3 wheel_masses:4 unsprung_reference:4 inertia:3:3 mass yaw_inertia spawn_z angular_damping
    """)


class SteeringParams(ct.Structure):
    _fields_ = doubles("""
        steering_degrees steering_response steering_return steering_rate wheelbase front_track suspension_kc_enabled
        static_toe_deg:2 bump_steer_gains:2 static_camber_deg:2 camber_jounce_gains:2 camber_jounce_quad:2 camber_steer_gain
    """)


class BrakeParams(ct.Structure):
    _fields_ = doubles("""
        response_time target_slip hysteresis minimum_speed release_rate apply_rate rate_gain brake_torque front_brake_share
    """)


class TractionParams(ct.Structure):
    _fields_ = doubles("""
        tcs_enabled target_slip hysteresis slip_speed prediction_time release_rate apply_rate rate_gain brake_gain maximum_brake
    """)


class StabilityParams(ct.Structure):
    _fields_ = doubles("""
        minimum_speed reference_response yaw_gain sideslip_gain yaw_threshold sideslip_threshold
        moment_threshold engine_cut_gain continuous_reference front_weight_share rear_lateral_stiffness
    """)


class PowertrainParams(ct.Structure):
    _fields_ = doubles("""
        engine_axis:3 input_shaft_axis:3 downstream_axes:3:3 downstream_inertias:3 drive_weights:4
        differential_capacity:3 axle_torque_bias_ratios:2 differential_damping:3 front_drive_share final_drive
        drivetrain_efficiency engine_inertia input_shaft_inertia wheel_inertia reverse_gear_ratio
        gear_count gear_ratios:12 torque_count torque_curve:32:2 idle_rpm engine_redline_rpm engine_braking
        torque_response engine_idle_torque_limit engine_idle_response clutch_capacity clutch_launch_response
        clutch_release_time clutch_engage_time synchronizer_capacity game_speed_limits reverse_force reverse_speed max_speed
    """)


class TireParams(ct.Structure):
    _fields_ = doubles("""
        geometry:5 tire_radial_stiffness:4 tire_radial_damping:4 rolling_coefficient tire_reference_load
        tire_peak_load_exponent longitudinal_load_exponent lateral_load_exponent camber_load_exponent longitudinal_stiffness
        lateral_stiffness:2 camber_stiffness:2 pacejka p52:11 tire_aligning_enabled tire_contact_half_length
        static_contact_speed slip_speed rolling_transition_speed tire_contact_stiffness tire_contact_damping tire_shape tire_curvature
    """)


class NormalCurve(ct.Structure):
    _fields_ = [("count", I), *((name, P) for name in ("q", "x", "m", "square", "cubic")), ("reference", D)]


class NormalParams(ct.Structure):
    _fields_ = doubles("rates:4 bars:2 stops:4 travel preloads:4 compression:4 extension:4") + [
        ("coil", I), ("installation", I), ("nonlinear_damper", I),
        *((name, NormalCurve * 4) for name in ("spring", "damper", "force")),
    ]


class VehicleParams(ct.Structure):
    _fields_ = [
        ("body", BodyParams), ("steering", SteeringParams), ("braking", BrakeParams),
        ("traction", TractionParams), ("stability", StabilityParams), ("powertrain", PowertrainParams),
        ("tire", TireParams), ("suspension", NormalParams),
    ] + doubles("aerodynamic_factor wind:3 tire_substeps")


class ScenarioParams(ct.Structure):
    _fields_ = doubles("""
        maneuver speed_kph duration steering_deg onset radius_m brake_demand friction right_friction abs_enabled esc_enabled
        bump_height_m bump_length_m bump_distance_m relative_road
    """) + [("reuse_settle", I), ("iso_steering_deg", D), ("initial_gear", D), ("unbounded_session", D)]


class SampleRow(ct.Structure):
    _fields_ = doubles("""
        time tick speed pos_x pos_y pos_z yaw beta horizontal_speed sprung_z sprung_vz sprung_az cg_speed cg_ax cg_ay cg_beta
        ax ay steering steering_request throttle brake engine_throttle rpm gear clutch path_error roll heading cg_pos_x cg_pos_y
        load:4 pressure:4 abs:4 omega:4 fx:4 fy:4 kappa:4 alpha:4 grip:4 force_grip:4 trail:4
        hub_z:4 hub_vz:4 hub_az:4 travel:4 travel_rate:4 radial:4 force_radial:4 brake_torque:4 residual:3
    """)


class RunSummary(ct.Structure):
    _fields_ = doubles("""
        ticks initialization_ticks status stopped solver_failures samples_written final_speed_kph pos_y distance_m
        braking_distance_m duration_s total_seconds stepping_seconds residual:3 peak_deceleration_mps2
        peak_lateral_acceleration_mps2 peak_yaw_rate_radps abs_ticks settle_seconds settle_reused
    """)


class SessionCommand(ct.Structure):
    """Controls for one 120 Hz tick. Gear -2 and clutch -1 select automatic control."""
    _fields_ = doubles("steering throttle brake") + [("gear", I), ("direction", I), ("clutch", D),
                ("has_wheel_brakes", I), ("wheel_brakes", D * 4)]

    @classmethod
    def from_controls(cls, controls):
        if isinstance(controls, cls):
            return controls
        if isinstance(controls, dict):
            return cls.from_keywords(**controls)
        return cls.from_keywords(**{name: getattr(controls, name) for name in (
            "steering", "throttle", "brake", "direction", "gear", "clutch", "wheel_brakes")})

    @classmethod
    def from_keywords(cls, steering=0., throttle=0., brake=0., direction=0, gear=None, clutch=None,
                      wheel_brakes=None):
        value = cls(steering, throttle, brake, -2 if gear is None else gear, direction,
                    -1. if clutch is None else clutch, wheel_brakes is not None)
        if wheel_brakes is not None:
            values = tuple(wheel_brakes)
            if len(values) != 4:
                raise ValueError("wheel_brakes must contain four values in FL, FR, RL, RR order")
            value.wheel_brakes[:] = values
        return value


class ScenarioJob(ct.Structure):
    _fields_ = [
        ("vehicle", ct.POINTER(VehicleParams)), ("scenario", ct.POINTER(ScenarioParams)), ("surfaces", P),
        ("road_count", I), ("road_bodies", P), ("samples", P), ("max_samples", I), ("summary", ct.POINTER(RunSummary)),
    ]


class M2Params(ct.Structure):
    _fields_ = doubles("""
        tire:35 positions:4:2 mass wheelbase front_share cg_height front_track rear_track front_roll_share
        radius inertia yaw_inertia grade_sin grade_cos gravity dt
    """)


class M2Sample(ct.Structure):
    _fields_ = doubles("u v yaw omega:4 ax ay fx:4 fy:4 load:4 slip:4 time distance steer")


class M2Job(ct.Structure):
    _fields_ = [
        ("vehicle", ct.POINTER(M2Params)), ("speed_mps", D), ("radius_m", D), ("balance_mu", D),
        ("ticks", I), ("steering", P), ("friction", P), ("brakes", P), ("samples", P),
    ]


class SessionSnapshot(ct.Structure):
    _fields_ = doubles("""
        tick time
        ref_position:3 ref_quaternion:4
        sprung_position:3 sprung_velocity:3 sprung_acceleration:3
        angular_velocity:3
        cg_position:3 cg_velocity:3 cg_acceleration:3
        speed heading pitch roll acceleration lateral_acceleration
        yaw_rate sideslip steering throttle brake rpm gear
        engine_throttle clutch engine_omega shaft_omega
        aero_drag rolling_drag front_load rear_load traction_limited
        air_velocity:3 air_force:3 aero_power
        wheel_pos:4:3 wheel_vel:4:3 wheel_acc:4:3
        wheel_q:4 wheel_u:4
        wheel_omega:4 wheel_rotation:4 wheel_relative_omega:4
        wheel_vx:4 wheel_vy:4 wheel_kappa:4 wheel_alpha:4
        wheel_fx:4 wheel_fy:4 wheel_drive_torque:4 wheel_brake_capacity:4 wheel_brake_torque:4
        wheel_normal_load:4 wheel_road_support:4 wheel_sample_support:4 wheel_steering:4
        wheel_force_tick:4 wheel_sample_tick:4 wheel_force_residual:4
        wheel_force_grip:4 wheel_sample_grip:4 wheel_trail:4
        wheel_aligning_moment:4 wheel_contact_steering_work:4
        wheel_radial:4 wheel_force_radial:4 wheel_rolling_radius:4
        contact_in_contact:4 contact_point:4:3 contact_normal:4:3
        contact_suspension_force:4 contact_compression:4 contact_asphalt:4
        brake_requested:4 brake_commanded:4 brake_pressure:4 brake_active:4 brake_slip:4
        residual:3
        has_stepped
    """)


@lru_cache(maxsize=1)
def library():
    dll = ct.CDLL(str(HERE / "fast_engine.dll"))
    dll.fast_run_scenario.argtypes = [ct.POINTER(VehicleParams), ct.POINTER(ScenarioParams), P, I, P, P, I, ct.POINTER(RunSummary)]
    dll.fast_run_scenario.restype = I
    dll.fast_run_batch.argtypes = [ct.POINTER(ScenarioJob), I, I]
    dll.fast_run_batch.restype = I
    dll.fast_run_m2_batch.argtypes = [ct.POINTER(M2Job), I, I]
    dll.fast_run_m2_batch.restype = I
    dll.fast_session_create.argtypes = [
        ct.POINTER(VehicleParams), ct.POINTER(ScenarioParams), P, I, P, ct.POINTER(P),
        ct.POINTER(SampleRow), ct.POINTER(RunSummary),
    ]
    dll.fast_session_create.restype = I
    dll.fast_session_step.argtypes = [P, ct.POINTER(SessionCommand), ct.POINTER(SampleRow), ct.POINTER(RunSummary)]
    dll.fast_session_step.restype = I
    dll.fast_session_snapshot.argtypes = [P, ct.POINTER(SessionSnapshot)]
    dll.fast_session_snapshot.restype = I
    dll.fast_session_set_mu_jump.argtypes = [P, I]
    dll.fast_session_set_mu_jump.restype = I
    dll.fast_session_destroy.argtypes = [P]
    dll.fast_session_destroy.restype = None
    return dll


def coastal_imports():
    source = str(COASTAL / "src")
    if source not in sys.path:
        sys.path.insert(0, source)


def normal_params(config):
    from unsprung_contact import _normal_parameters

    capsule, _ = _normal_parameters(
        config.suspension_spring_rates, config.suspension_antiroll_rates, config.suspension_stop_rates,
        config.suspension_travel, config.suspension_coil_enabled, config.suspension_spring_preloads,
        config.suspension_compression_damping, config.suspension_extension_damping,
        config.suspension_installation_curves, config.suspension_damper_curves,
    )
    pointer = ct.pythonapi.PyCapsule_GetPointer
    pointer.argtypes = (ct.py_object, ct.c_char_p)
    pointer.restype = P
    return capsule, ct.cast(pointer(capsule, b"CoastalDrive.LabNormalParameters"), ct.POINTER(NormalParams)).contents


def extract_vehicle_params(config):
    """Pack an immutable vehicle configuration. The caller can reuse it across jobs."""
    coastal_imports()
    from tire_pacejka52 import CARSIM_PAC52_101 as pac, PAC52_NOMINAL_MU
    from unsprung_dynamics import partition_vehicle
    from vehicle_config import design_spawn, wheel_hubs

    if not all((config.finite_drivetrain, config.input_shaft_enabled, config.tire_compliance,
                config.wheel_rotor_transport, config.suspension_coupled_enabled, config.suspension_si_enabled)):
        raise ValueError("the native unsprung solver requires the finite drivetrain and SI suspension")
    if config.tire_model not in ("pacejka52", "isotropic_circle"):
        raise ValueError(f"unsupported unsprung tire model {config.tire_model!r}")
    if len(config.gear_ratios) > 12 or len(config.torque_curve) > 32:
        raise ValueError("gear or torque curve exceeds the configuration ABI capacity")

    spec = VehicleParams()
    hubs = np.asarray(wheel_hubs(config))
    wheel_centers = hubs.copy()
    wheel_centers[:, 2] = config.wheel_radius - config.center_of_mass_height
    p = partition_vehicle(config.mass, np.diag(config.body_inertia), config.unsprung_masses, wheel_centers)
    # Keep the reference principal-axis ordering without loading the Bullet body module.
    moments, axes = np.linalg.eigh(p.inertia)
    order = max(permutations(range(3)), key=lambda order: sum(abs(axes[i, order[i]]) for i in range(3)))
    axes, moments = axes[:, order].copy(), moments[list(order)]
    for i in range(3):
        if axes[i, i] < 0.:
            axes[:, i] *= -1.
    if np.linalg.det(axes) < 0.:
        axes[:, int(np.argmin(np.abs(np.diag(axes))))] *= -1.
    rest_length = np.float32(.4).item()
    reference = wheel_centers[:, 2] - (hubs[:, 2] - rest_length)
    extract(spec.body, config, sprung_mass=p.mass, principal_axes=axes,
            principal_inertia=moments, partition_center=p.center, wheel_arms=p.wheel_arms,
            wheel_masses=p.wheel_masses, unsprung_reference=reference, inertia=p.inertia,
            yaw_inertia=config.body_inertia[2], spawn_z=design_spawn((0., 0., .55), config)[2])
    extract(spec.steering, config, front_track=config.wheel_track_widths[0])
    extract(spec.braking, config.braking, hysteresis=config.braking.slip_hysteresis,
            rate_gain=config.braking.slip_rate_gain, brake_torque=config.brake_torque,
            front_brake_share=config.front_brake_share)
    extract(spec.traction, config.traction, hysteresis=config.traction.slip_hysteresis,
            rate_gain=config.traction.slip_rate_gain)
    extract(spec.stability, config.stability, front_weight_share=config.front_weight_share,
            rear_lateral_stiffness=config.rear_lateral_stiffness)
    downstream = (config.downstream_inertias[0],
                  config.downstream_inertias[1] if config.front_drive_share > 0 else 0.,
                  config.downstream_inertias[2] if config.front_drive_share < 1 else 0.)
    extract(spec.powertrain, config, gear_count=len(config.gear_ratios), torque_count=len(config.torque_curve),
            downstream_inertias=downstream if config.downstream_inertia_enabled else (0., 0., 0.))
    p52 = (pac["FZ0"], PAC52_NOMINAL_MU, *(pac[name] for name in (
        "PDX1", "PDX2", "PDY1", "PDY2", "PKX1", "PKX2", "PKX3", "PKY1", "PKY2",
    )))
    extract(spec.tire, config, geometry=(config.wheel_radius, config.wheel_width / 2,
            config.wheel_shoulder_radius, config.wheel_crown_height, config.wheel_radius + config.suspension_travel),
            pacejka=config.tire_model == "pacejka52", p52=p52,
            rolling_coefficient=config.rolling_coefficient if config.wheel_rolling_resistance else 0.,
            lateral_stiffness=(config.lateral_stiffness, config.rear_lateral_stiffness),
            camber_stiffness=(config.camber_stiffness, config.rear_camber_stiffness))
    spec._curve_owner, spec.suspension = normal_params(config)
    spec.aerodynamic_factor = .5 * config.air_density * config.drag_coefficient * config.frontal_area
    spec.tire_substeps = config.tire_substeps
    return spec


def vehicle_config(options, config=None):
    coastal_imports()
    from vehicle_designs import vehicle_design

    base = vehicle_design(options.vehicle_id).config if config is None else config
    return replace(base, unsprung_enabled=True,
                   center_of_mass_height=base.center_of_mass_height if options.cg_height is None else options.cg_height,
                   tire_reference_load=base.tire_reference_load if options.tire_reference_load is None else options.tire_reference_load,
                   tire_model=base.tire_model if options.tire_model is None else options.tire_model)


def reference_vehicle(tire_model=None):
    """Load the pointer-free reference-rwd parameter packet without CoastalDrive imports."""
    if tire_model not in (None, "isotropic_circle", "pacejka52"):
        raise ValueError(f"unsupported tire model {tire_model!r}")
    vehicle = VehicleParams.from_buffer_copy((HERE / "reference_rwd_params.bin").read_bytes())
    vehicle.tire.pacejka = tire_model == "pacejka52"
    return vehicle


def plane_packet():
    row = np.zeros(27)
    row[0] = 2
    row[1:4], row[4:7] = -np.inf, np.inf
    row[7:16] = np.eye(3).ravel()
    row[21] = row[25] = 1
    return row


def iso_road(options, tire):
    """Serialize the CoastalDrive ISO profile as two tracks with complete lead-in slabs."""
    coastal_imports()
    from fast_iso_profile import generate_iso_road_profile

    profile = generate_iso_road_profile(road_class=options.road_class, seed=options.seed,
        length_m=max(160., options.speed_kph / 3.6 * options.duration + 40.), dx_m=.35)
    ramp, ys = profile["ramp"], profile["y_m"]
    lead = np.flatnonzero(ramp > 0.)
    first = max(0, int(lead[0]) - 1) if lead.size else 0
    offset = max(0., -min(np.min(profile["z_left_m"]), np.min(profile["z_right_m"]))) + .005
    reach = math.hypot(tire.geometry[0], tire.geometry[1])
    surfaces = [plane_packet()]
    bodies = [0]
    f32 = lambda value: float(np.float32(value))
    for side, heights in enumerate((profile["z_left_m"], profile["z_right_m"])):
        zs = heights + offset * ramp
        for start in range(first, len(ys) - 1, 6):
            stop = min(start + 6, len(ys) - 1)
            y_ref = .5 * (ys[start] + ys[stop])
            body_id = bodies[-1] + 1
            for i in range(start, stop):
                y0, y1, z0, z1 = ys[i], ys[i + 1], zs[i], zs[i + 1]
                dy, dz = y1 - y0, z1 - z0
                theta = math.atan2(dz, dy)
                half = np.array((2., f32(.5 * math.hypot(dy, dz)), f32(.04)))
                # The reference profile is authored through float32 shape transforms.
                angle = math.radians(f32(math.degrees(theta)))
                qx, qw = f32(math.sin(angle / 2)), f32(math.cos(angle / 2))
                q_norm = math.hypot(qx, qw)
                qx, qw = qx / q_norm, qw / q_norm
                sine, cosine = 2 * qx * qw, 1 - 2 * qx * qx
                rot = np.array(((1., 0., 0.), (0., cosine, -sine), (0., sine, cosine)))
                center = np.array((2. * (2 * side - 1), f32(y_ref) +
                    f32(.5 * (y0 + y1) + .04 * math.sin(theta) - y_ref),
                    f32(.5 * (z0 + z1) - .04 * math.cos(theta))))
                extent = abs(rot) @ half + reach
                row = np.zeros(27)
                row[0] = 1
                row[1:4], row[4:7] = center - extent, center + extent
                row[7:16], row[16:19], row[19:22] = rot.T.ravel(), -rot.T @ center, half
                row[22] = 1.  # Connected ISO slab: permit conservative incumbent pruning.
                surfaces.append(row)
                bodies.append(body_id)
    return np.asarray(surfaces), np.asarray(bodies, dtype=np.int32)


def _prepare(options, config, vehicle, road, samples, *, reuse_settle=True, iso_steering_deg=0.,
             initial_gear=0, unbounded_session=False, allow_external_controller=False):
    if options.maneuver not in MANEUVERS:
        raise ValueError(f"unsupported maneuver {options.maneuver!r}")
    if not allow_external_controller and (options.controller_mode != "native" or options.feedback_source != "truth"):
        raise ValueError("the native engine uses native controls with truth feedback")
    if vehicle is None:
        if (isinstance(options, FastOptions) and config is None and options.vehicle_id == "reference-rwd"
                and options.cg_height is None and options.tire_reference_load is None):
            vehicle = reference_vehicle(options.tire_model)
        else:
            vehicle = extract_vehicle_params(vehicle_config(options, config))
    relative_road = road is None and options.maneuver == "iso_rough_road"
    if relative_road:
        road = iso_road(options, vehicle.tire)
    if not math.isfinite(iso_steering_deg) or (iso_steering_deg and options.maneuver != "iso_rough_road"):
        raise ValueError("iso_steering_deg requires a finite angle and the ISO maneuver")
    scenario = ScenarioParams()
    extract(scenario, options, maneuver=MANEUVERS.index(options.maneuver), relative_road=relative_road,
            reuse_settle=int(bool(reuse_settle)), iso_steering_deg=iso_steering_deg,
            initial_gear=float(initial_gear or 0), unbounded_session=float(bool(unbounded_session)))
    surfaces = bodies = None
    if road is not None:
        surfaces = np.ascontiguousarray(road[0], dtype=np.float64)
        bodies = np.ascontiguousarray(road[1], dtype=np.int32)
        if surfaces.ndim != 2 or surfaces.shape[1] != 27 or bodies.shape != (len(surfaces),) or not len(surfaces):
            raise ValueError("expected an N x 27 Surface packet and N int32 road body IDs")
    rows = (SampleRow * (math.ceil(options.duration / DT) + 1))() if samples else None
    summary = RunSummary()
    job = ScenarioJob(ct.pointer(vehicle), ct.pointer(scenario),
                      surfaces.ctypes.data if surfaces is not None else None, len(surfaces) if surfaces is not None else 0,
                      bodies.ctypes.data if bodies is not None else None, ct.addressof(rows) if rows is not None else None,
                      len(rows) if rows is not None else 0, ct.pointer(summary))
    # Keep NumPy geometry, caller-owned output buffers, and suspension curves alive across the CDLL call.
    return job, (vehicle, scenario, surfaces, bodies, rows, summary)


def _summary(raw):
    summary = {name: getattr(raw, name) for name, kind in raw._fields_ if kind is D}
    summary.update(
        residual=tuple(raw.residual),
        reason="failed" if raw.status else "stopped" if raw.stopped else "time_limit",
        stopping_distance_m=raw.braking_distance_m if raw.stopped else None,
        compute_seconds=raw.stepping_seconds,
    )
    return summary


def _result(options, owner):
    _, _, _, _, rows, raw = owner
    summary = _summary(raw)
    if rows is None:
        return None, summary
    structured = np.ctypeslib.as_array(rows)[:int(raw.samples_written)]
    result = {}
    for name in structured.dtype.names:
        arr = structured[name]
        if arr.ndim == 2 and arr.shape[1] == 4:
            for i, wheel in enumerate(WHEEL_NAMES):
                result[f"{name}_{wheel}"] = arr[:, i]
        else:
            result[name] = arr
    for wheel in WHEEL_NAMES:
        result[f"sample_load_{wheel}"] = result[f"load_{wheel}"]
        result[f"force_residual_{wheel}"] = result["residual"][:, 1]
    result["throttle_request"] = result["throttle"]
    result["brake_request"] = result["brake"]
    if options is not None:
        summary["maneuver"] = options.maneuver
    return result, summary


def run_scenario(options, *, config=None, vehicle=None, road=None, samples=True,
                 reuse_settle=True, iso_steering_deg=0.):
    """Run native initialization and stepping. Return signal arrays and a summary dict."""
    job, owner = _prepare(options, config, vehicle, road, samples, reuse_settle=reuse_settle,
                          iso_steering_deg=iso_steering_deg)
    library().fast_run_scenario(job.vehicle, job.scenario, job.surfaces, job.road_count, job.road_bodies,
                               job.samples, job.max_samples, job.summary)
    return _result(options, owner)


def run_batch(options_list, threads=24, *, configs=None, roads=None, samples=True,
              reuse_settle=True, iso_steering_deg=None):
    """Run independent jobs through one GIL-free call. Return results in input order."""
    options_list = list(options_list)
    count = len(options_list)
    configs = [None] * count if configs is None else configs
    roads = [None] * count if roads is None else roads
    steers = [0.] * count if iso_steering_deg is None else iso_steering_deg
    prepared = [_prepare(options, config, None, road, samples, reuse_settle=reuse_settle, iso_steering_deg=steer)
                for options, config, road, steer in zip(options_list, configs, roads, steers, strict=True)]
    jobs = (ScenarioJob * count)(*(job for job, _ in prepared))
    status = library().fast_run_batch(jobs, count, threads)
    if status < 0:
        raise RuntimeError(f"fast_run_batch failed with status {status}")
    return [_result(options, owner) for options, (_, owner) in zip(options_list, prepared, strict=True)]


class FastSession:
    """One native vehicle at 120 Hz. Read observation, then supply controls to step().

    Controls can be a SessionCommand, a mapping, or a VehicleCommand-compatible object.
    Wheel brakes are normalized FL/FR/RL/RR requests. Set ABS and ESC through options.
    With no controls, step() advances the built-in maneuver. Use as a context manager.
    """

    def __init__(self, options=FastOptions(), *, config=None, vehicle=None, road=None, reuse_settle=True,
                 iso_steering_deg=0., initial_gear=0, unbounded_session=False, allow_external_controller=False):
        self._handle = P()
        self._lock = RLock()
        self._dll = library()
        self._limit = math.ceil(options.duration / DT)
        self._unbounded = bool(unbounded_session)
        self._row = SampleRow()
        self._summary = RunSummary()
        job, owner = _prepare(options, config, vehicle, road, False, reuse_settle=reuse_settle,
                              iso_steering_deg=iso_steering_deg, initial_gear=initial_gear,
                              unbounded_session=unbounded_session,
                              allow_external_controller=allow_external_controller)
        self._vehicle = owner[0]  # Retain the native suspension curve storage.
        status = self._dll.fast_session_create(job.vehicle, job.scenario, job.surfaces, job.road_count,
                                               job.road_bodies, ct.byref(self._handle), ct.byref(self._row),
                                               ct.byref(self._summary))
        if status:
            raise ArithmeticError(f"native session initialization failed with status {status}")

    @property
    def done(self):
        if self._unbounded:
            return bool(self._summary.status)
        return bool(self._summary.status or self._summary.stopped or self._summary.ticks >= self._limit)

    def raw_snapshot(self):
        snap = SessionSnapshot()
        with self._lock:
            if not self._handle:
                raise RuntimeError("native session is closed")
            status = self._dll.fast_session_snapshot(self._handle, ct.byref(snap))
            if status:
                raise RuntimeError(f"fast_session_snapshot failed with status {status}")
        return snap

    def set_mu_jump(self, active):
        with self._lock:
            if not self._handle:
                raise RuntimeError("native session is closed")
            status = self._dll.fast_session_set_mu_jump(self._handle, int(bool(active)))
            if status:
                raise RuntimeError(f"fast_session_set_mu_jump failed with status {status}")

    @property
    def summary(self):
        with self._lock:
            result = _summary(self._summary)
            if not self.done:
                result["reason"] = "running"
            return result

    @property
    def sample(self):
        """Return a copy of the current C ABI row."""
        with self._lock:
            return SampleRow.from_buffer_copy(self._row)

    @property
    def observation(self):
        row = self.sample
        return {name: getattr(row, name) if kind is D else tuple(getattr(row, name))
                for name, kind in SampleRow._fields_}

    def step(self, command=None, **controls):
        if command is not None and controls:
            raise TypeError("provide a command object or keyword controls")
        if controls:
            command = controls
        packed = None if command is None else SessionCommand.from_controls(command)
        with self._lock:
            if not self._handle:
                raise RuntimeError("native session is closed")
            status = self._dll.fast_session_step(self._handle, None if packed is None else ct.byref(packed),
                                                 ct.byref(self._row), ct.byref(self._summary))
            if status == 1:
                raise StopIteration("native session has finished")
            if status == -5:
                raise ValueError("invalid native controls")
            if status:
                raise ArithmeticError(f"native session step failed with status {status}")
            return self.observation

    def close(self):
        with self._lock:
            if self._handle:
                self._dll.fast_session_destroy(self._handle)
                self._handle = P()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    def __del__(self):
        if getattr(self, "_handle", None):
            self.close()


def extract_m2_params(config, *, dt=DT, grade_deg=0.):
    """Pack the Course M2 plant with the source Pac52_101 parameter set."""
    coastal_imports()
    from tire_pacejka52 import CARSIM_PAC52_101 as pac, PAC52_NOMINAL_MU

    plant = M2Params()
    keys = (
        "FZ0", "LCX", "PCX1", "PDX1", "PDX2", "PEX1", "PEX2", "PEX3", "PEX4", "PKX1", "PKX2", "PKX3",
        "RBX1", "RBX2", "RCX1", "REX1", "REX2", "RHX1", "LCY", "PCY1", "PDY1", "PDY2", "PEY1",
        "PEY2", "PKY1", "PKY2", "RBY1", "RBY2", "RBY3", "RCY1", "REY1", "REY2", "RHY1", "RHY2",
    )
    fill(plant, "tire", [*(pac[key] for key in keys), PAC52_NOMINAL_MU])
    front = config.wheelbase * (1. - config.front_weight_share)
    rear = -config.wheelbase * config.front_weight_share
    tf, tr = config.wheel_track_widths
    # Course coordinates use X forward and Y left. Wheel order remains FL, FR, RL, RR.
    fill(plant, "positions", ((front, tf / 2), (front, -tf / 2), (rear, tr / 2), (rear, -tr / 2)))
    plant.mass, plant.wheelbase, plant.front_share = config.mass, config.wheelbase, config.front_weight_share
    plant.cg_height, plant.front_track, plant.rear_track = config.center_of_mass_height, tf, tr
    rates = np.asarray(config.suspension_spring_rates).reshape(2, 2)
    bars = np.asarray(config.suspension_antiroll_rates)
    axle_roll = (.25 * rates.sum(axis=1) + bars) * np.square((tf, tr))
    plant.front_roll_share = axle_roll[0] / axle_roll.sum()
    plant.radius, plant.inertia, plant.yaw_inertia = config.wheel_radius, config.wheel_inertia, config.body_inertia[2]
    plant.grade_sin, plant.grade_cos = math.sin(math.radians(grade_deg)), math.cos(math.radians(grade_deg))
    plant.gravity, plant.dt = 9.81, dt
    return plant


def run_m2_batch(cases, threads=24):
    """Run Course M2 sweeps. Each case supplies plant, speed, radius, mu, friction, brakes, and optional steering."""
    prepared = []
    for case in cases:
        plant = case["vehicle"]
        friction = np.ascontiguousarray(case["friction"], dtype=np.float64)
        brakes = np.ascontiguousarray(case["brakes"], dtype=np.float64)
        turn = case.get("steering")
        steering = None if turn is None else np.ascontiguousarray(turn, dtype=np.float64)
        if friction.ndim != 2 or friction.shape[1] != 4 or brakes.shape != friction.shape:
            raise ValueError("M2 friction and brake torque must have shape (ticks, 4)")
        if steering is not None and steering.shape != (len(friction),):
            raise ValueError("M2 steering must have shape (ticks,)")
        rows = (M2Sample * (len(friction) + 1))()
        job = M2Job(ct.pointer(plant), case["speed_mps"], case["radius_m"], case["balance_mu"], len(friction),
                    steering.ctypes.data if steering is not None else None, friction.ctypes.data, brakes.ctypes.data,
                    ct.addressof(rows))
        prepared.append((job, (plant, friction, brakes, steering, rows)))
    jobs = (M2Job * len(prepared))(*(job for job, _ in prepared))
    status = library().fast_run_m2_batch(jobs, len(jobs), threads)
    if status:
        raise RuntimeError(f"fast_run_m2_batch failed with status {status}")
    return [np.ctypeslib.as_array(buffers[-1]) for _, buffers in prepared]
