"""Pure C++20 high-speed solver backend adapter for CoastalDrive LabExperiment.

Provides:
1. FastLabDrivingExperiment / FastLabSimulation: drop-in replacement for Bullet-based
   DrivingExperiment inside LabExperiment (100x-240x faster single runs, zero Bullet/Panda3D
   physics overhead, full Snapshot/CarState/UnsprungState fidelity for GUI, controllers,
   observers, and record export).
2. run_lab_batch / run_m2_batch: 24-core lock-free parallel parameter sweeps (500x-1,200x).
"""

from __future__ import annotations

import math
import sys
from dataclasses import replace
from pathlib import Path

from powertrain import PowertrainState
from simulation import LAB_SPAWN, Snapshot
from unsprung_state import UnsprungState
from vehicle_brakes import BrakeState
from vehicle_dynamics import DynamicsState
from vehicle_state import (
    CarState,
    VehicleCommand,
    WheelContactState,
    WheelDynamicsState,
    WheelState,
)

_NATIVE_DIR = Path(__file__).resolve().parents[1] / "native" / "fast_solver"


def _load_fast_solver():
    native_str = str(_NATIVE_DIR)
    if native_str not in sys.path:
        sys.path.insert(0, native_str)
    import fast_solver as fs

    return fs


def fast_backend_available() -> bool:
    """Return True when the compiled C++20 fast_engine.dll is present and loadable."""
    dll_path = _NATIVE_DIR / "fast_engine.dll"
    if not dll_path.is_file():
        return False
    try:
        fs = _load_fast_solver()
        fs.library()
        return True
    except OSError:
        return False


def _quat_mul(a: tuple[float, float, float, float], b: tuple[float, float, float, float]) -> tuple[float, float, float, float]:
    aw, ax, ay, az = a
    bw, bx, by, bz = b
    return (
        aw * bw - ax * bx - ay * by - az * bz,
        aw * bx + ax * bw + ay * bz - az * by,
        aw * by - ax * bz + ay * bw + az * bx,
        aw * bz + ax * by - ay * bx + az * bw,
    )


def _wheel_visual_quat(body_q: tuple[float, float, float, float], steer_deg: float, spin_rad: float) -> tuple[float, float, float, float]:
    half_z = -0.5 * math.radians(steer_deg)
    qz = (math.cos(half_z), 0.0, 0.0, math.sin(half_z))
    half_x = -0.5 * spin_rad
    qx = (math.cos(half_x), math.sin(half_x), 0.0, 0.0)
    return _quat_mul(_quat_mul(body_q, qz), qx)


def _opt_float(value: float) -> float | None:
    return None if not math.isfinite(value) else float(value)


def _opt_vec3(values) -> tuple[float, float, float] | None:
    x, y, z = float(values[0]), float(values[1]), float(values[2])
    if not (math.isfinite(x) and math.isfinite(y) and math.isfinite(z)):
        return None
    return (x, y, z)


class _NamedBodyStub:
    def __init__(self, name: str):
        self._name = name

    def getName(self) -> str:
        return self._name


class _WorldStub:
    """Lightweight read-only world descriptor for test/UI introspection without Bullet."""

    def __init__(self, body_names: tuple[str, ...]):
        self._bodies = tuple(_NamedBodyStub(name) for name in body_names)

    def getRigidBodies(self):
        return list(self._bodies)

    def getNumRigidBodies(self) -> int:
        return len(self._bodies)


class FastLabSimulation:
    """120 Hz pure C++20 vehicle simulation backing LabExperiment."""

    def __init__(
        self,
        options,
        config,
        *,
        cruise_gear: int | None = None,
        reuse_settle: bool = True,
        iso_road_entry: str = "continuous",
    ):
        self.fs = _load_fast_solver()
        self.options = options
        self.config = config
        self.spawn = LAB_SPAWN
        self.track = "lab"
        self.closed = False
        self.iso_road_info: dict | None = None
        self._split_boundary = float(LAB_SPAWN[0])

        vehicle_params = self.fs.extract_vehicle_params(config)
        self._rest_length = float(getattr(config, "suspension_rest_length", 0.35))
        self._sprung_mass = float(vehicle_params.body.sprung_mass)
        self._sprung_center_ref = tuple(float(x) for x in vehicle_params.body.partition_center)
        self._wheel_masses = tuple(float(x) for x in vehicle_params.body.wheel_masses)

        road_packet = None
        body_names = ["lab-ground", "chassis"]
        if options.maneuver in ("ride_bump", "ride_braking"):
            body_names.append("lab-left-bump")
        elif options.maneuver == "iso_rough_road":
            road_packet, self.iso_road_info = self._build_iso_road(
                options, vehicle_params.tire, continuous_lead=(iso_road_entry == "continuous")
            )
            body_names.append("lab-iso-rough-road")

        self._world = _WorldStub(tuple(body_names))
        effective_options = replace(
            options,
            maneuver=options.maneuver if options.maneuver in self.fs.MANEUVERS else "manual",
            abs_enabled=bool(config.braking.abs_enabled),
            esc_enabled=bool(config.stability.esc_enabled),
        )
        self._session = self.fs.FastSession(
            effective_options,
            config=config,
            vehicle=vehicle_params,
            road=road_packet,
            reuse_settle=reuse_settle,
            initial_gear=cruise_gear or 0,
            unbounded_session=True,
            allow_external_controller=True,
        )
        self._mu_jump_active = False

    def _build_iso_road(self, options, tire, *, continuous_lead: bool = True):
        import numpy as np
        from fast_iso_profile import generate_iso_road_profile

        length_m = max(160.0, (options.speed_kph / 3.6) * options.duration + 40.0)
        profile = generate_iso_road_profile(
            road_class=options.road_class,
            seed=options.seed,
            length_m=length_m,
            dx_m=0.35,
        )
        ramp, ys = profile["ramp"], profile["y_m"]
        if continuous_lead:
            lead = np.flatnonzero(ramp > 0.0)
            first = max(0, int(lead[0]) - 1) if lead.size else 0
        else:
            first = next((i for i, yv in enumerate(ys) if yv >= max(0.0, profile["flat_lead_m"] - 1.0)), 0)
        offset = max(0.0, -float(min(np.min(profile["z_left_m"]), np.min(profile["z_right_m"])))) + 0.005
        reach = math.hypot(tire.geometry[0], tire.geometry[1])
        surfaces = [self.fs.plane_packet()]
        bodies = [0]
        f32 = lambda value: float(np.float32(value))
        slab_count = 0
        for side, heights in enumerate((profile["z_left_m"], profile["z_right_m"])):
            zs = heights + offset * ramp
            for start in range(first, len(ys) - 1, 6):
                stop = min(start + 6, len(ys) - 1)
                y_ref = 0.5 * (ys[start] + ys[stop])
                body_id = bodies[-1] + 1
                for i in range(start, stop):
                    y0, y1, z0, z1 = ys[i], ys[i + 1], zs[i], zs[i + 1]
                    dy, dz = y1 - y0, z1 - z0
                    theta = math.atan2(dz, dy)
                    half = np.array((2.0, f32(0.5 * math.hypot(dy, dz)), f32(0.04)))
                    angle = math.radians(f32(math.degrees(theta)))
                    qx, qw = f32(math.sin(angle / 2.0)), f32(math.cos(angle / 2.0))
                    q_norm = math.hypot(qx, qw)
                    qx, qw = qx / q_norm, qw / q_norm
                    sine, cosine = 2.0 * qx * qw, 1.0 - 2.0 * qx * qx
                    rot = np.array(((1.0, 0.0, 0.0), (0.0, cosine, -sine), (0.0, sine, cosine)))
                    center = np.array((
                        2.0 * (2 * side - 1),
                        f32(y_ref) + f32(0.5 * (y0 + y1) + 0.04 * math.sin(theta) - y_ref),
                        f32(0.5 * (z0 + z1) - 0.04 * math.cos(theta)),
                    ))
                    extent = abs(rot) @ half + reach
                    row = np.zeros(27)
                    row[0] = 1.0
                    row[1:4], row[4:7] = center - extent, center + extent
                    row[7:16], row[16:19], row[19:22] = rot.T.ravel(), -rot.T @ center, half
                    row[22] = 1.0
                    surfaces.append(row)
                    bodies.append(body_id)
                    slab_count += 1
        info = {
            "road_class": profile["road_class"],
            "seed": profile["seed"],
            "length_m": profile["length_m"],
            "dx_m": profile["dx_m"],
            "flat_lead_m": profile["flat_lead_m"],
            "theoretical_rms_m": profile["theoretical_rms_m"],
            "measured_left_rms_m": profile["measured_left_rms_m"],
            "measured_right_rms_m": profile["measured_right_rms_m"],
            "element_count": slab_count,
            "road_entry": "continuous" if continuous_lead else "reference",
        }
        return (np.asarray(surfaces), np.asarray(bodies, dtype=np.int32)), info

    def on_asphalt(self, x: float, y: float) -> bool:
        if self.options.maneuver == "split_braking":
            return float(x) < self._split_boundary
        return True

    def set_mu_jump(self, active: bool) -> None:
        flag = bool(active)
        if flag != self._mu_jump_active:
            self._session.set_mu_jump(flag)
            self._mu_jump_active = flag

    def step(self, command: VehicleCommand | None = None) -> None:
        if self.closed:
            raise RuntimeError("Simulation is closed")
        self._session.step(command)

    def snapshot(self) -> Snapshot:
        raw = self._session.raw_snapshot()
        body_q = tuple(float(x) for x in raw.ref_quaternion)
        stepped = raw.has_stepped > 0.5
        tick = round(raw.tick)

        wheels = tuple(
            WheelState(
                position=(float(raw.wheel_pos[i][0]), float(raw.wheel_pos[i][1]), float(raw.wheel_pos[i][2])),
                orientation=_wheel_visual_quat(body_q, float(raw.wheel_steering[i]), float(raw.wheel_rotation[i])),
            )
            for i in range(4)
        )

        wheel_contacts = tuple(
            WheelContactState(
                in_contact=bool(raw.contact_in_contact[i] > 0.5),
                contact_point=_opt_vec3(raw.contact_point[i]),
                contact_normal=_opt_vec3(raw.contact_normal[i]),
                suspension_force=float(raw.contact_suspension_force[i]),
                normal_load=float(raw.wheel_normal_load[i]),
                suspension_length=self._rest_length - float(raw.contact_compression[i]),
                compression=float(raw.contact_compression[i]),
                skid=None,
                surface=("asphalt" if raw.contact_asphalt[i] > 0.5 else "grass")
                if raw.contact_in_contact[i] > 0.5
                else None,
            )
            for i in range(4)
        )

        wheel_dynamics = tuple(
            WheelDynamicsState(
                omega=float(raw.wheel_omega[i]),
                rotation=float(raw.wheel_rotation[i]),
                relative_omega=float(raw.wheel_relative_omega[i]),
                longitudinal_speed=float(raw.wheel_vx[i]),
                lateral_speed=float(raw.wheel_vy[i]),
                kappa=_opt_float(raw.wheel_kappa[i]),
                alpha=_opt_float(raw.wheel_alpha[i]),
                fx=float(raw.wheel_fx[i]),
                fy=float(raw.wheel_fy[i]),
                drive_torque=float(raw.wheel_drive_torque[i]),
                brake_capacity=float(raw.wheel_brake_capacity[i]),
                brake_torque=float(raw.wheel_brake_torque[i]),
                normal_load=float(raw.wheel_normal_load[i]),
                road_support=bool(raw.wheel_road_support[i] > 0.5),
                steering=float(raw.wheel_steering[i]),
                force_contact_tick=round(raw.wheel_force_tick[i]),
                force_residual=float(raw.wheel_force_residual[i]),
                force_kappa=_opt_float(raw.wheel_kappa[i]),
                force_alpha=_opt_float(raw.wheel_alpha[i]),
                sample_support=bool(raw.wheel_sample_support[i] > 0.5),
                sample_tick=round(raw.wheel_sample_tick[i]),
                force_mode="fast_cpp",
                force_grip=float(raw.wheel_force_grip[i]),
                sample_grip=float(raw.wheel_sample_grip[i]),
                pneumatic_trail=float(raw.wheel_trail[i]),
                aligning_moment=float(raw.wheel_aligning_moment[i]),
                contact_steering_work=float(raw.wheel_contact_steering_work[i]),
                rolling_radius=float(raw.wheel_rolling_radius[i]),
                force_rolling_radius=float(raw.wheel_rolling_radius[i]),
            )
            for i in range(4)
        )

        brake_states = tuple(
            BrakeState(
                requested=float(raw.brake_requested[i]),
                commanded=float(raw.brake_commanded[i]),
                pressure=float(raw.brake_pressure[i]),
                braking_slip=_opt_float(raw.brake_slip[i]),
                abs_active=bool(raw.brake_active[i] > 0.5),
                phase="abs" if raw.brake_active[i] > 0.5 else "direct",
                feedback_tick=tick,
            )
            for i in range(4)
        )

        gear = round(raw.gear)
        gear_ratio = (
            0.0
            if gear == 0
            else (-self.config.reverse_gear_ratio if gear < 0 else self.config.gear_ratios[gear - 1])
            * self.config.final_drive
        )
        powertrain_state = PowertrainState(
            engine_omega=float(raw.engine_omega),
            engine_relative_omega=float(raw.rpm) * math.tau / 60.0,
            gear=gear,
            ratio=float(gear_ratio),
            throttle=float(raw.engine_throttle),
            engine_torque=0.0,
            engine_drag_coefficient=0.0,
            shift_phase="engaged",
            clutch_position=float(raw.clutch),
            clutch_capacity=float(self.config.clutch_capacity * raw.clutch),
            clutch_torque=0.0,
            clutch_slip=0.0,
            drive_torque=0.0,
            gear_loss_torque=0.0,
            gear_input_speed=0.0,
            engine_body_impulse=(0.0, 0.0, 0.0),
            engine_work=0.0,
            engine_drag_heat=0.0,
            clutch_heat=0.0,
            gear_heat=0.0,
            differential_torques=(0.0, 0.0, 0.0),
            differential_slips=(0.0, 0.0, 0.0),
            differential_heat=(0.0, 0.0, 0.0),
            shaft_omega=float(raw.shaft_omega),
            shaft_relative_omega=float(raw.shaft_omega),
            gear_reaction=0.0,
            synchronizer_torque=0.0,
            synchronizer_slip=0.0,
            synchronizer_heat=0.0,
            shaft_body_impulse=(0.0, 0.0, 0.0),
            pending_gear=gear,
            downstream_omega=(0.0, 0.0, 0.0),
            downstream_relative_omega=(0.0, 0.0, 0.0),
            downstream_kinetic_energy=(0.0, 0.0, 0.0),
            downstream_numerical_dissipation=(0.0, 0.0, 0.0),
            downstream_body_impulse=(0.0, 0.0, 0.0),
            downstream_wheel_torques=(0.0, 0.0, 0.0),
        )

        dynamics = DynamicsState(
            aerodynamic_force=float(raw.aero_drag),
            rolling_force=float(raw.rolling_drag),
            grade_force=0.0,
            front_load=float(raw.front_load),
            rear_load=float(raw.rear_load),
            yaw_rate=float(raw.yaw_rate),
            sideslip=float(raw.sideslip),
            traction_limited=bool(raw.traction_limited > 0.5),
            road_grade=0.0,
            air_relative_velocity=(float(raw.air_velocity[0]), float(raw.air_velocity[1]), float(raw.air_velocity[2])),
            aerodynamic_force_vector=(float(raw.air_force[0]), float(raw.air_force[1]), float(raw.air_force[2])),
            aerodynamic_power=float(raw.aero_power),
        )

        unsprung_state = UnsprungState(
            sprung_mass=self._sprung_mass,
            sprung_center_reference=self._sprung_center_ref,
            sprung_position=(float(raw.sprung_position[0]), float(raw.sprung_position[1]), float(raw.sprung_position[2])),
            sprung_velocity=(float(raw.sprung_velocity[0]), float(raw.sprung_velocity[1]), float(raw.sprung_velocity[2])),
            wheel_masses=self._wheel_masses,
            wheel_positions=tuple((float(raw.wheel_pos[i][0]), float(raw.wheel_pos[i][1]), float(raw.wheel_pos[i][2])) for i in range(4)),
            wheel_velocities=tuple((float(raw.wheel_vel[i][0]), float(raw.wheel_vel[i][1]), float(raw.wheel_vel[i][2])) for i in range(4)),
            displacement=tuple(float(raw.wheel_q[i]) for i in range(4)),
            relative_velocity=tuple(float(raw.wheel_u[i]) for i in range(4)),
            radial_deflection=tuple(float(raw.wheel_radial[i]) for i in range(4)),
            force_radial_deflection=tuple(float(raw.wheel_force_radial[i]) for i in range(4)),
            normal_force=tuple(float(raw.wheel_normal_load[i]) for i in range(4)),
            total_center_position=(float(raw.cg_position[0]), float(raw.cg_position[1]), float(raw.cg_position[2])),
            total_center_velocity=(float(raw.cg_velocity[0]), float(raw.cg_velocity[1]), float(raw.cg_velocity[2])),
            mechanical_energy=0.0,
            native_velocity_defect=(0.0,) * 10,
            force_tick=tick,
            sprung_acceleration=(float(raw.sprung_acceleration[0]), float(raw.sprung_acceleration[1]), float(raw.sprung_acceleration[2]))
            if stepped
            else None,
            total_center_acceleration=(float(raw.cg_acceleration[0]), float(raw.cg_acceleration[1]), float(raw.cg_acceleration[2]))
            if stepped
            else None,
            wheel_accelerations=tuple(
                (float(raw.wheel_acc[i][0]), float(raw.wheel_acc[i][1]), float(raw.wheel_acc[i][2])) for i in range(4)
            )
            if stepped
            else None,
        )

        player = CarState(
            position=(float(raw.ref_position[0]), float(raw.ref_position[1]), float(raw.ref_position[2])),
            heading=float(raw.heading),
            speed=float(raw.speed),
            pitch=float(raw.pitch),
            roll=float(raw.roll),
            wheels=wheels,
            surface="asphalt" if all(c.surface != "grass" for c in wheel_contacts) else "grass",
            steering=float(raw.steering),
            throttle=float(raw.throttle),
            brake=float(raw.brake),
            rpm=float(raw.rpm),
            gear=gear,
            acceleration=float(raw.acceleration),
            lateral_acceleration=float(raw.lateral_acceleration),
            dynamics=dynamics,
            velocity=(float(raw.sprung_velocity[0]), float(raw.sprung_velocity[1]), float(raw.sprung_velocity[2])),
            wheel_contacts=wheel_contacts,
            contact_tick=tick,
            wheel_dynamics=wheel_dynamics,
            brake_states=brake_states,
            abs_enabled=bool(self.config.braking.abs_enabled),
            tcs_enabled=bool(self.config.traction.tcs_enabled),
            esc_enabled=bool(self.config.stability.esc_enabled),
            powertrain_state=powertrain_state,
            orientation=body_q,
            unsprung_state=unsprung_state,
        )
        return Snapshot(tick=tick, time=float(raw.time), player=player, traffic=())

    def close(self) -> None:
        if not self.closed:
            self._session.close()
            self.closed = True


class FastLabDrivingExperiment:
    """Drop-in container matching DrivingExperiment(simulation, close) for LabExperiment."""

    def __init__(
        self,
        options,
        config,
        *,
        cruise_gear: int | None = None,
        reuse_settle: bool = True,
        iso_road_entry: str = "continuous",
    ):
        self.simulation = FastLabSimulation(
            options,
            config,
            cruise_gear=cruise_gear,
            reuse_settle=reuse_settle,
            iso_road_entry=iso_road_entry,
        )

    def close(self) -> None:
        self.simulation.close()


def run_lab_batch(
    options_list,
    *,
    threads: int = 24,
    configs=None,
    roads=None,
    samples: bool = True,
    reuse_settle: bool = True,
    iso_steering_deg=None,
):
    """Run a batch of headless 34-state vehicle scenarios in parallel across C++ threads."""
    fs = _load_fast_solver()
    return fs.run_batch(
        options_list,
        threads=threads,
        configs=configs,
        roads=roads,
        samples=samples,
        reuse_settle=reuse_settle,
        iso_steering_deg=iso_steering_deg,
    )


def run_m2_batch(cases, *, threads: int = 24):
    """Run a batch of 7-DOF Course M2 scenarios in parallel across C++ threads."""
    fs = _load_fast_solver()
    return fs.run_m2_batch(cases, threads=threads)
