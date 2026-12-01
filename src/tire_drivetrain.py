"""四轮接触、曲轴/输入轴、有限离合与制动的共同末状态。"""

import math
from dataclasses import dataclass, replace
from functools import lru_cache
from struct import pack
from threading import get_ident

from differential import (
    differential_branches,
    differential_gradients,
    differential_torques,
    torque_bias_capacities,
    viscous_projection,
)
from mechanical_kernels import (
    dot,
    drivetrain_prepare,
    joint_differential_torques,
    joint_mechanical_prepare,
    joint_mechanical_workspace,
    joint_solve,
    joint_workspace,
    known_state,
    load_coefficients,
    loaded_wheel_force_solution,
    mass_response_prepared,
    pacejka52_parameters,
    rotor_spin_prepared,
    shared_load_solution,
    shared_map_coefficients,
    suspension_coefficients,
    suspension_forces,
    suspension_projection,
    suspension_residuals,
    tire_combined_force,
    tire_contact_jacobian,
    wheel_brake_correction,
    wheel_contact_state,
    wheel_free_state,
    wheel_load_prepared,
    wheel_map_coefficients,
    wheel_map_derivatives,
    wheel_map_state,
    wheel_residuals,
)
from rolling_resistance import rolling_torques
from rotor_dynamics import bearing_torques, cross
from shaft_transmission import (
    shaft_brake_plans,
    synchronizer_brake_plans,
)
from suspension import SuspensionInput, SuspensionStep, _solve, shared_suspension
from suspension_kinematics import finite_contact_system
from tire_compliance import energy_terms
from tire_forces import combined_force, slip_state
from tire_pacejka52 import (
    CARSIM_PAC52_101,
    PAC52_NOMINAL_MU,
    pacejka52_combined,
    pacejka52_contact_force,
    pacejka52_contact_jacobian,
    pacejka52_peak_limits,
)
from tire_properties import tire_grip, tire_stiffness
from transmission_ports import (
    PORT_TOLERANCE,
    clutch_brake_plans,
    clutch_brake_state,
    transmission_state,
)
from wheel_contact_kernels import (
    joint_contact_prepare,
    joint_contact_queries_world,
    joint_contact_query_prepare,
    joint_surface_prepare,
)
from wheel_dynamics import WheelStep, _solve_force, _solve_rolling_force

_PAC52_PARAMETERS = pacejka52_parameters(CARSIM_PAC52_101, PAC52_NOMINAL_MU)


@dataclass(frozen=True)
class DrivetrainInput:
    """当前子步的机械输入；求解不提交车身冲量或修改车辆状态。"""

    values: tuple
    parameters: dict

    def solve(self, *, query_lock=None):
        return advance_drivetrain(*self.values, **self.parameters, query_lock=query_lock)


def solve_drivetrain_stages(stages):
    """直接调用仍按原时序读状态、求解、提交；世界推进可在求解处暂停。"""
    try:
        request = next(stages)
    except StopIteration as finished:
        return finished.value
    while True:
        result = request.solve()
        try:
            request = stages.send(result)
        except StopIteration as finished:
            return finished.value


@dataclass(frozen=True)
class DrivetrainStep:
    """单次求解结果；速度供功/残差核对，调用方只向唯一Bullet车身提交冲量。"""

    wheels: tuple
    velocity: tuple
    angular: tuple
    engine_omega: float
    engine_relative_omega: float
    drive_torque: float
    clutch_torque: float
    clutch_slip: float
    gear_loss_torque: float
    gear_input_speed: float
    engine_body_torque: tuple
    engine_work: float
    engine_drag_heat: float
    clutch_heat: float
    gear_heat: float
    sweeps: int
    wheel_drive_torques: tuple
    differential_torques: tuple
    differential_slips: tuple
    differential_heat: tuple
    shaft_omega: float | None = None
    shaft_relative_omega: float | None = None
    gear_reaction: float = 0.
    synchronizer_slip: float = 0.
    synchronizer_heat: float = 0.
    shaft_body_torque: tuple = (0., 0., 0.)
    downstream_omega: tuple = ()
    downstream_body_torque: tuple = (0., 0., 0.)
    downstream_wheel_torques: tuple = (0.,) * 4
    downstream_kinetic_energy: tuple = ()
    downstream_numerical_dissipation: tuple = ()
    suspension: SuspensionStep | None = None
    normal_residual: float = 0.
    suspension_system: SuspensionInput | None = None


@lru_cache(maxsize=32)
def _native_joint_workspace(thread):
    return joint_workspace()


def native_joint_workspace(config, thread):
    """每线程顺序求解复用工作区；当前子步状态在原生入口完整重置。"""
    return _native_joint_workspace(thread)


@lru_cache(maxsize=32)
def _native_mechanical_workspace(thread):
    return joint_mechanical_workspace()


def native_mechanical_workspace(config, thread):
    """每线程顺序复用分区数值；当前状态、容量、几何仍逐子步刷新。"""
    return _native_mechanical_workspace(thread)


def _near_wheel_hulls(shapes, kinematics, velocity, angular, dt):
    """逐轮检查保守子步包络内的未接管刚体：全为已注册纯数值凸体时返回逐轮凸体列表，否则返回 None 回退原查询。"""
    from wheel_contact_kernels import prepared_support_candidates

    from convex_queries import wheel_hull

    if velocity is None or angular is None or dt <= 0. or dt > 0.02:
        return None
    linear_speed = math.sqrt(velocity[0] * velocity[0] + velocity[1] * velocity[1] + velocity[2] * velocity[2])
    angular_speed = math.sqrt(angular[0] * angular[0] + angular[1] * angular[1] + angular[2] * angular[2])
    per_wheel = []
    any_hull = False
    for plane in kinematics:
        if plane is None:
            per_wheel.append(None)
            continue
        surface = plane.surface
        ox, oy, oz = surface.offset
        hx, hy, hz = plane.hub
        dx, dy, dz = plane.direction
        radius = surface.wheel_radius
        reach = surface.reach
        hub_r = math.sqrt(hx * hx + hy * hy + hz * hz) + abs(reach) + radius
        pad = radius + surface.width * 0.5 + 0.35 + (linear_speed + 60.0) * dt + (angular_speed + 30.0) * dt * hub_r
        sx, sy, sz = ox + hx - radius * dx, oy + hy - radius * dy, oz + hz - radius * dz
        ex, ey, ez = ox + hx + reach * dx, oy + hy + reach * dy, oz + hz + reach * dz
        low = (min(sx, ex) - pad, min(sy, ey) - pad, min(sz, ez) - pad)
        high = (max(sx, ex) + pad, max(sy, ey) + pad, max(sz, ez) + pad)
        candidates = prepared_support_candidates(shapes.native, low, high)
        wheel_groups = []
        for body, supported, parts in candidates:
            if supported:
                continue
            if not surface.crown or body not in shapes.hulls:
                return None
            selected = tuple(shapes.hull_parts[id(part)] for part, _center, _half in parts)
            if selected:
                wheel_groups.append(selected)
        if wheel_groups:
            wh = wheel_hull(radius, surface.width, surface.shoulder, surface.crown)
            if wh is None:
                return None
            any_hull = True
            per_wheel.append((wh, tuple(wheel_groups)))
        else:
            per_wheel.append(None)
    return tuple(per_wheel) if any_hull else ()


def _unsupported_near_wheels(shapes, kinematics, velocity, angular, dt):
    """保守包络内无未接管刚体时，可直接走已支持表面的原生求解路径。"""
    result = _near_wheel_hulls(shapes, kinematics, velocity, angular, dt)
    return result is None or bool(result)


def _numeric_hull_world_query(system):
    """全部未接管静态体均为已注册纯数值凸体且轮冠启用时，查询不访问 BulletWorld。"""
    from vehicle_suspension import WorldSurface

    if system is None or system.kinematics is None:
        return False
    checked = set()
    for plane in system.kinematics:
        if plane is None:
            continue
        surface = plane.surface
        if not isinstance(surface, WorldSurface) or not surface.crown or surface.static_shapes is None:
            return False
        shapes = surface.static_shapes
        key = id(shapes)
        if key in checked:
            continue
        checked.add(key)
        if not all(supported or body in shapes.hulls for body, supported, _parts in shapes):
            return False
    return bool(checked)


def native_contact_geometry(system, *, velocity=None, angular=None, dt=0.):
    """准备真实几何；未接管的形状保留原世界查询，共同机械迭代仍用原生内核。"""
    from panda3d.core import BitMask32

    import physics_workers
    from suspension_contacts import StaticSupportShapes, static_support_shapes
    from vehicle_suspension import WorldSurface

    complete = []
    direct_shapes = None
    checked_shapes = {}
    wheel_hulls = None

    def world_query(velocity, angular, dt):
        result = finite_contact_system(system, velocity, angular, dt)
        return result.gradients, result.alignment, result.touching

    for plane in system.kinematics:
        if plane is None:
            complete.append(None)
            continue
        shapes = (plane.surface.static_shapes if isinstance(plane.surface, WorldSurface)
                  else physics_workers._worker_geometry)
        if shapes is None:
            # 保存的单车接点可以只有唯一世界引用，实际几何仍在迭代前统一读取。
            if direct_shapes is None:
                direct_shapes = StaticSupportShapes(static_support_shapes(
                    plane.surface.world, plane.surface.chassis, BitMask32.bit(0)))
            shapes = direct_shapes
        if isinstance(shapes, StaticSupportShapes):
            if shapes.joint_supported:
                if shapes.joint_surfaces is None:
                    shapes.joint_surfaces = joint_surface_prepare(shapes)
                complete.append(shapes.joint_surfaces)
            else:
                key = id(shapes)
                if key not in checked_shapes:
                    checked_shapes[key] = _near_wheel_hulls(shapes, system.kinematics, velocity, angular, dt)
                near_hulls = checked_shapes[key]
                if near_hulls is None:
                    return joint_contact_query_prepare(world_query)
                if near_hulls:
                    if wheel_hulls is None:
                        wheel_hulls = near_hulls
                    elif wheel_hulls != near_hulls:
                        return joint_contact_query_prepare(world_query)
                if shapes.supported_joint_surfaces is None:
                    shapes.supported_joint_surfaces = joint_surface_prepare(
                        tuple(group for group in shapes if group[1])
                    )
                complete.append(shapes.supported_joint_surfaces)
        else:
            if not all(supported for _body, supported, _parts in shapes):
                return joint_contact_query_prepare(world_query)
            complete.append(joint_surface_prepare(shapes))
    if wheel_hulls is not None:
        return joint_contact_prepare(system.kinematics, system.angular_damping, tuple(complete), wheel_hulls)
    return joint_contact_prepare(system.kinematics, system.angular_damping, tuple(complete))


def advance_drivetrain(velocity, angular, omega, engine_omega, frames, deformations,
                       engine_torque, capacity, ratio, brakes, config, rear_config, dt, *,
                       inverse_inertia, engine_inertia, engine_axis, engine_drag, efficiency,
                       steering_torques=((0., 0., 0.),) * 4, force_initial=((0., 0., 0.),) * 4,
                       shaft_omega=None, shaft_inertia=None, shaft_axis=None,
                       synchronizing=False, synchronizer_capacity=0.,
                       downstream_omega=(), downstream_inertias=(), downstream_axes=(),
                       suspension=None, rolling_coefficients=(0.,) * 4, query_lock=None,
                       game_solver_tolerance=False, inclination_rad=(0.,) * 4):
    """九维q含实体输入轴；未指定输入轴时保留原八维机制供旧/新A/B。"""
    mass, wheel_inertia = config.mass, config.wheel_inertia
    game = game_solver_tolerance
    game_option = (True,) if game else ()
    wheel_tolerance = .1 if game else .0001
    shaft = shaft_omega is not None
    wheel_start, dimensions = (5, 9) if shaft else (4, 8)
    hard_gear = bool(ratio and not synchronizing) if shaft else bool(ratio)
    rolling_active = any(rolling_coefficients)
    road_torques = (0.,) * 4
    rotor = config.wheel_rotor_transport
    downstream = bool(downstream_omega)
    (initial, axes, radii, moments_x, moments_y, engine_gradient, clutch_gradient,
     gear_gradient, shaft_gear_gradient, brake_gradients, longitudinal, lateral,
     inertias, gradients, mobility_coefficients, spin_coefficients, free_base) = drivetrain_prepare(
        tuple(angular), tuple(omega), engine_omega, tuple(frames), engine_torque, config, ratio,
        inverse_inertia, dt, engine_axis, engine_inertia, steering_torques, engine_drag,
        shaft_omega, shaft_inertia, shaft_axis, tuple(downstream_omega), downstream_inertias, downstream_axes)

    def mobility(vector):
        return mass_response_prepared(mobility_coefficients, vector)

    configurations = (config, config, rear_config, rear_config)
    front_hw = (config.slip_speed, config.tire_contact_stiffness, config.tire_contact_damping,
                config.tire_shape, config.tire_curvature)
    rear_hw = (rear_config.slip_speed, rear_config.tire_contact_stiffness, rear_config.tire_contact_damping,
               rear_config.tire_shape, rear_config.tire_curvature)
    tire_hardware = (front_hw, front_hw, rear_hw, rear_hw)
    wheel_loads = (frames[0].load, frames[1].load, frames[2].load, frames[3].load)
    wheel_supported = (frames[0].supported, frames[1].supported, frames[2].supported, frames[3].supported)
    tire_compliance = (config.tire_compliance, config.tire_compliance,
                       rear_config.tire_compliance, rear_config.tire_compliance)
    use_pacejka52 = any(c.tire_model == "pacejka52" for c in configurations)
    native_p52 = (not game and use_pacejka52
                  and all(c.tire_model == "pacejka52" for c in configurations))

    native = ((not use_pacejka52 or native_p52) and shaft and all(tire_compliance) and suspension is not None
              and suspension.kinematics is not None
              and all(plane is None or type(plane.surface).__name__ in ('WorldSurface', 'FrozenWorldSurface')
                      for plane in suspension.kinematics))
    geometry = native_contact_geometry(suspension, velocity=velocity, angular=angular, dt=dt) if native else None
    prepared_native = geometry is not None and (hard_gear or native_p52)

    def load_parameters():
        # 轮荷刷新时重算本构参数，后续力/Jacobian试探共用同一组数值。
        return tuple((tire_grip(load, frame.mu, car), *tire_stiffness(load, car))
                     for load, frame, car in zip(wheel_loads, frames, configurations))

    contact_parameters = () if geometry is not None else load_parameters()
    normal_forces = (0.,) * 4
    normal_responses, normal_mobility = (), ()
    reference_suspension = suspension
    if suspension is not None:
        hardware = suspension.config
        normal_coefficients = suspension_coefficients(suspension.compression, suspension.geometry,
            hardware.suspension_spring_rates, hardware.suspension_compression_damping,
            hardware.suspension_extension_damping, hardware.suspension_antiroll_rates,
            hardware.suspension_stop_rates, hardware.suspension_travel, dt)
    geometry_results = {}
    projection_results = {}

    def contact_system(end_velocity, end_angular):
        # 唯一世界在本advance内冻结；相同末速度的同一几何方程只计算一次。
        key = pack("6d", *end_velocity, *end_angular)
        if key not in geometry_results:
            geometry_results[key] = finite_contact_system(reference_suspension, end_velocity, end_angular, dt)
        return geometry_results[key]

    def normal_projection():
        nonlocal normal_responses, normal_mobility
        key = suspension.gradients
        if key in projection_results:
            normal_responses, normal_mobility = projection_results[key]
            return
        normal_responses, normal_mobility = suspension_projection(mobility_coefficients, suspension.gradients, mass)
        projection_results[key] = normal_responses, normal_mobility

    def normal_load_solution(end_velocity, end_angular, *, mobility=None, forces=(0.,) * 4):
        # 试探阶段只用反力；完整能量账在同一收敛末状态计算一次。
        return suspension_forces(normal_coefficients, suspension.gradients, end_velocity, end_angular,
                                 suspension.touching, mobility, forces)

    if suspension is not None and geometry is None:
        normal_projection()

    def normal_loads():
        nonlocal wheel_loads, contact_parameters
        # 支持几何在本次推进内固定，法向力只刷新四个实际轮荷。
        wheel_loads = tuple(force / alignment if frame.supported and contact and force > 0. else 0.
                       for frame, force, alignment, contact in
                       zip(frames, normal_forces, suspension.alignment, suspension.touching))
        contact_parameters = load_parameters()

    responses = (() if prepared_native else tuple((mobility(longitudinal[i]), mobility(lateral[i]),
        mobility(brake_gradients[i])) for i in range(4)))
    differential = differential_gradients(axes)
    if shaft:
        differential = tuple(g[:4] + (0.,) + g[4:] for g in differential)
    damping, limits = config.differential_damping, config.differential_capacity
    limited = any(c and limit for c, limit in zip(damping, limits))
    torque_bias = any(value > 1. for value in config.axle_torque_bias_ratios)
    active_limits, bias_ports = limits, (0., 0.)
    differential_responses = tuple(mobility(g) for g in differential) if torque_bias else ()
    if not prepared_native:
        branches = []
        for branch in differential_branches(differential, damping, limits, mobility, dt):
            projections = branch[0]
            mc = viscous_projection(mobility(clutch_gradient), projections)
            ml = viscous_projection(mobility(gear_gradient), projections)
            dcc, dcl, dll = dot(clutch_gradient, mc), dot(clutch_gradient, ml), dot(gear_gradient, ml)
            wheel_responses = tuple(tuple(viscous_projection(r, projections) for r in wheel) for wheel in responses)
            local_response = tuple(((dcc, dcl, dot(clutch_gradient, wheel_responses[i][2])),
                                   (dcl, dll, dot(gear_gradient, wheel_responses[i][2])),
                                   (dot(clutch_gradient, wheel_responses[i][2]), dot(gear_gradient, wheel_responses[i][2]),
                                    dot(brake_gradients[i], wheel_responses[i][2]))) for i in range(4))
            shaft_data = None
            if shaft:
                mg = viscous_projection(mobility(shaft_gear_gradient), projections)
                port_gradients = (clutch_gradient, shaft_gear_gradient, gear_gradient) if hard_gear else (clutch_gradient, shaft_gear_gradient)
                port_responses = (mc, mg, ml) if hard_gear else (mc, mg)
                local_response = tuple(tuple(tuple(dot(g, r) for r in (*port_responses, wheel_responses[i][2]))
                                             for g in (*port_gradients, brake_gradients[i])) for i in range(4))
                if hard_gear:
                    plans = tuple(shaft_brake_plans(local_response[i], capacity, brakes[i], efficiency) for i in range(4))
                    shared_plans = shaft_brake_plans(local_response[0], capacity, 0., efficiency)
                else:
                    plans = tuple(synchronizer_brake_plans(local_response[i], (capacity, synchronizer_capacity, brakes[i])) for i in range(4))
                    shared_plans = synchronizer_brake_plans(local_response[0], (capacity, synchronizer_capacity, 0.))
                shaft_data = mg, shared_plans
            else:
                plans = (tuple(clutch_brake_plans(local_response[i], capacity, brakes[i], efficiency) for i in range(4))
                         if ratio else ((),) * 4)
            branches.append((branch, mc, ml, ((dcc, dcl), (dcl, dll)), wheel_responses, local_response, plans, shaft_data))
    else:
        branches = ()
    warm_modes = [[None] * 4 for _ in branches]
    warm_branches = [0] * 4
    shared_branch = 0
    shared_port_index = None

    def branch_free(free, branch):
        if not limited:
            return free
        projected = viscous_projection(free, branch[0])
        offset = branch[1]
        if torque_bias:
            offset = (0.,) * dimensions
            for mode, limit, response in zip(branch[2], active_limits, differential_responses):
                if mode:
                    offset = tuple(offset[a] - dt * mode * limit * response[a] for a in range(dimensions))
            offset = viscous_projection(offset, branch[0])
        return tuple(projected[a] + offset[a] for a in range(dimensions))

    def bias_limits(state, gear_reaction, loss):
        # 限滑负载是实际齿轮输出减去实体轴储能反力，不读取路面μ或预设抓地分配。
        axial = tuple(j * (dot(g, state) - old) / dt for j, g, old in
                      zip(inertias, gradients, downstream_omega)) if downstream else (0., 0., 0.)
        output = ratio * (gear_reaction - loss)
        front = config.front_drive_share * output - config.final_drive * (config.front_drive_share * axial[0] + axial[1])
        rear = (1 - config.front_drive_share) * output - config.final_drive * ((1 - config.front_drive_share) * axial[0] + axial[2])
        return (*torque_bias_capacities(limits[:2], config.axle_torque_bias_ratios, (front, rear)), limits[2])

    forces = list(force_initial)
    modes = [None] * 4
    rolling = tuple(max(abs(dot(velocity, frame.tangent) + dot(angular, moments_x[i])),
                        abs(radii[i] * omega[i])) >= config.static_contact_speed for i, frame in enumerate(frames))
    camber_law = ()
    if any(inclination_rad) and (config.camber_stiffness or rear_config.camber_stiffness):
        # 固定子步初速的低速系数，切向求解中只随构型刷新实际轮荷。
        camber_law = tuple((car.camber_stiffness * math.sin(gamma)
                            * min(1., abs(dot(velocity, frame.tangent) + dot(angular, moments_x[i])) / car.slip_speed)
                            if rolling[i] and gamma != 0. and car.camber_stiffness != 0. else 0.,
                            car.camber_load_exponent)
                           for i, (frame, car, gamma) in enumerate(zip(frames, configurations, inclination_rad)))

    def camber_offset(i):
        load = wheel_loads[i]
        if not camber_law or load == 0. or camber_law[i][0] == 0.:
            return 0.
        return camber_law[i][0] * (load / configurations[i].tire_reference_load) ** camber_law[i][1]

    static = tuple((wheel_loads[i] > 0 if suspension is None else suspension.touching[i]) and max(abs(dot(velocity, frame.tangent) + dot(angular, moments_x[i])),
                   abs(dot(velocity, frame.axle) + dot(angular, moments_y[i])), abs(radii[i] * omega[i]))
                   < config.static_contact_speed for i, frame in enumerate(frames))
    wheel_coefficients = ((longitudinal, lateral, tuple(frame.tangent for frame in frames),
                          tuple(frame.axle for frame in frames), mass) if prepared_native else
        load_coefficients(responses, tuple(frame.tangent for frame in frames),
                          tuple(frame.axle for frame in frames), dt, mass, dimensions))

    def spin(state):
        return rotor_spin_prepared(spin_coefficients, state[:dimensions])

    def load_terms(exclude=None):
        # 法向响应会随末姿态刷新；当前力和梯度逐次传入，固定轮端矩阵只读复用。
        return wheel_load_prepared(wheel_coefficients, forces, velocity,
            normal_forces if suspension is not None else None, normal_responses,
            suspension.gradients if suspension is not None else None, exclude)

    def known(gyro, loads):
        return known_state(mobility_coefficients, free_base, gyro, loads, dt,
                           road_torques if rolling_active else None)

    # 固定机械分区只属于本次advance；法向力、当前轮荷与试探状态逐次传入。
    if prepared_native:
        shared_map, wheel_map = joint_mechanical_prepare(
            native_mechanical_workspace(config, get_ident()), mobility_coefficients, spin_coefficients,
            free_base, wheel_coefficients, (clutch_gradient, shaft_gear_gradient, gear_gradient, brake_gradients[0])
            if hard_gear else (clutch_gradient, shaft_gear_gradient, brake_gradients[0]),
            differential, damping, limits, differential_responses, dt, capacity, efficiency,
            synchronizer_capacity, hard_gear, (radii, rolling_coefficients, config.rolling_transition_speed),
            (ratio, config.front_drive_share, config.final_drive, config.axle_torque_bias_ratios,
             inertias, gradients, tuple(downstream_omega)), brake_gradients, brakes)
    else:
        shared_map = (shared_map_coefficients(mobility_coefficients, spin_coefficients, free_base,
            tuple(branches), (clutch_gradient, shaft_gear_gradient, gear_gradient, brake_gradients[0])
            if hard_gear else (clutch_gradient, shaft_gear_gradient, brake_gradients[0]),
            differential, damping, limits, differential_responses, dt, capacity, efficiency,
            synchronizer_capacity, hard_gear, (radii, rolling_coefficients, config.rolling_transition_speed),
            (ratio, config.front_drive_share, config.final_drive, config.axle_torque_bias_ratios,
             inertias, gradients, tuple(downstream_omega))) if shaft else None)

        wheel_map = (wheel_map_coefficients(shared_map, wheel_coefficients, tuple(branches),
                                              brake_gradients, brakes) if shaft else None)

    def shared(guess):
        nonlocal shared_branch, shared_port_index, road_torques, active_limits, bias_ports
        if shaft:
            end, end_velocity, clutch, loss, gear_reaction, shared_branch, shared_port_index, road_torques, active_limits, bias_ports = shared_load_solution(
                wheel_map, guess, forces, velocity, normal_forces if suspension is not None else None,
                normal_responses, suspension.gradients if suspension is not None else None,
                wheel_loads, wheel_supported, shared_branch, bias_ports)
            return end, end_velocity, clutch, loss, gear_reaction
        loads = load_terms()
        def mapped(state):
            nonlocal shared_branch, shared_port_index, road_torques, active_limits
            # 八维旧机械对照保留原两端口机制。
            if torque_bias:
                active_limits = bias_limits(state[:dimensions], *state[dimensions:])
            if rolling_active:
                road_torques = rolling_torques(frames,radii,state[wheel_start:],rolling_coefficients,
                                               config.rolling_transition_speed, loads=wheel_loads)
            free, end_velocity = known(cross(spin(state), state[:3]), loads)
            order = [shared_branch] + [i for i in range(len(branches)) if i != shared_branch]
            for branch_index in order:
                branch, mc, ml, response, _wheels, _local_response, _plans, _shaft_data = branches[branch_index]
                projected = branch_free(free, branch)
                if ratio:
                    (clutch, loss), _speeds = transmission_state(
                        (dot(clutch_gradient, projected), dot(gear_gradient, projected)),
                        response, dt, capacity, efficiency)
                else:
                    clutch = loss = 0.
                end = tuple(projected[a] - dt * (clutch * mc[a] + loss * ml[a] + 0.) for a in range(dimensions))
                if differential_torques(end, branch, differential, damping, active_limits) is not None:
                    shared_branch = branch_index
                    break
            else:
                raise ArithmeticError("限滑/离合共同末状态无可行分区")
            return (end + (0., loss) if torque_bias else end), end_velocity, clutch, loss, 0.

        variables = dimensions + 2 if torque_bias else dimensions

        def residual_size(state, target):
            if not torque_bias:
                return max(abs(a - b) for a, b in zip(state, target))
            # 角速度与端口转矩使用各自原精度；不能用Nm残差接受更差的rad/s试探步。
            return max(abs(state[a] - target[a]) / (max(1e-14, math.ulp(state[a]), math.ulp(target[a]))
                       if a < dimensions else PORT_TOLERANCE) for a in range(variables))

        state = tuple(guess) + bias_ports if torque_bias else guess
        for iteration in range(30):
            end, end_velocity, clutch, loss, gear_reaction = mapped(state)
            residual = tuple(state[a] - end[a] for a in range(variables))
            error = max(abs(value) for value in residual)
            # 逐坐标保留绝对精度；大转速处容纳一次状态舍入的浮点间隔。
            angular_converged = all(abs(residual[a]) <= max(1e-14, math.ulp(state[a]), math.ulp(end[a]))
                                    for a in range(dimensions))
            ports_converged = not torque_bias or all(abs(value) <= PORT_TOLERANCE for value in residual[dimensions:])
            if angular_converged and ports_converged:
                if torque_bias:
                    bias_ports = gear_reaction, loss
                    active_limits = bias_limits(end[:dimensions], gear_reaction, loss)
                    if differential_torques(end[:dimensions], branches[shared_branch][0], differential,
                                            damping, active_limits) is None:
                        state = end
                        continue
                return end[:dimensions], end_velocity, clutch, loss, gear_reaction
            if (rolling_active or torque_bias) and iteration >= 4:
                # 大轮荷低速滚阻与轴系共同求根，固定点初迭代后用带步长搜索的Newton修正。
                # 冻结的旧八维对照机制保留原中心差分。
                columns = []
                for j in range(variables):
                    plus, minus = list(state), list(state)
                    plus[j] += .0001
                    minus[j] -= .0001
                    high, low = mapped(plus)[0], mapped(minus)[0]
                    columns.append(tuple(float(a == j) - (high[a]-low[a])/.0002 for a in range(variables)))
                delta = _solve(tuple(tuple(columns[j][a] for j in range(variables)) for a in range(variables)),
                               tuple(-value for value in residual))
                before = residual_size(state, end)
                for attempt in range(8):
                    candidate = tuple(state[a] + 2.**-attempt * delta[a] for a in range(variables))
                    target = mapped(candidate)[0]
                    if residual_size(candidate, target) < before:
                        state = candidate
                        # 下一次mapped前恢复该候选的负载，避免试探步残留容量。
                        if torque_bias:
                            active_limits = bias_limits(state[:dimensions], *state[dimensions:])
                        break
                else:
                    # 线搜索已无下降步时，半步固定点抑制末位舍入循环；原30轮／精度保持。
                    state = tuple(math.fsum((state[a], end[a])) / 2 for a in range(variables))
            else:
                state = end
        raise ArithmeticError(f"曲轴/四轮转子共同末状态超过30次迭代：{error:g}")

    def velocities(index, state, end_velocity):
        frame = frames[index]
        vx = dot(end_velocity, frame.tangent) + dot(state[:3], moments_x[index])
        vy = (dot(end_velocity, frame.axle) + dot(state[:3], moments_y[index])
              + frame.steering_lateral_velocity)
        return vx, vy, (radii[index] * state[index + wheel_start] - vx, -vy)

    def contact(index, state, end_velocity, fx, fy):
        car = configurations[index]
        frame = frames[index]
        if car.tire_model == "pacejka52":
            vx, vy, slip = velocities(index, state, end_velocity)
            camber = camber_offset(index)
            if car.tire_compliance:
                target, elastic, rate, patch, pk, pa, mode = pacejka52_contact_force(
                    (fx, fy), deformations[index], slip, max(abs(vx), car.slip_speed),
                    rolling[index], wheel_loads[index], frame.mu, dt,
                    car.tire_contact_stiffness, car.tire_contact_damping, camber_offset=camber,
                )
                return target, (elastic, rate, patch, pk, pa, mode)
            kappa, alpha = slip_state(vx, vy, state[index + wheel_start], radii[index], car)
            return pacejka52_combined(kappa, alpha, wheel_loads[index], frame.mu, camber_offset=camber), None
        if car.tire_compliance:
            return wheel_contact_state(state, end_velocity, wheel_start, index, frame.tangent, frame.axle,
                moments_x[index], moments_y[index], radii[index], (fx, fy), deformations[index],
                contact_parameters[index], tire_hardware[index], dt, rolling[index], None if shaft else math.hypot,
                frame.steering_lateral_velocity, camber_offset(index))
        vx, vy, _slip = velocities(index, state, end_velocity)
        grip, cx, cy = contact_parameters[index]
        kappa, alpha = slip_state(vx, vy, state[index + wheel_start], radii[index], car)
        camber = camber_offset(index)
        if camber != 0.:
            return tire_combined_force(kappa, alpha, grip, cx, cy, car.tire_shape, car.tire_curvature, math.hypot, camber), None
        return combined_force(kappa, alpha, grip, cx, cy, car.tire_shape, car.tire_curvature), None

    def solve_wheel(i, gyro):
        frame, car = frames[i], configurations[i]
        is_p52 = car.tire_model == "pacejka52"
        grip = (max(pacejka52_peak_limits(wheel_loads[i], frame.mu)) * 1.05
                if is_p52 else contact_parameters[i][0])
        force_limit = grip if game else None
        if shaft and car.tire_compliance and (not is_p52 or not game):
            args = (game, camber_offset(i), _PAC52_PARAMETERS, wheel_loads[i], frame.mu) if is_p52 else (
                (game, camber_offset(i)) if camber_law else game_option)
            fx, fy, brake, _error = loaded_wheel_force_solution(wheel_map, i, forces, velocity,
                normal_forces if suspension is not None else None, normal_responses,
                suspension.gradients if suspension is not None else None, gyro,
                road_torques if rolling_active else None, active_limits, warm_branches, warm_modes,
                moments_x[i], moments_y[i], deformations[i], contact_parameters[i], tire_hardware[i],
                rolling[i], wheel_tolerance, forces[i][:2],
                suspension is not None and sweep == 0 and rolling[i] and wheel_loads[i] > 0, None,
                frame.steering_lateral_velocity, *args)
            return (fx, fy, brake), "magic-formula" if wheel_loads[i] > 0 else "airborne"
        if shaft:
            free_base_wheel, velocity_base = wheel_free_state(wheel_map, forces, velocity,
                normal_forces if suspension is not None else None, normal_responses,
                suspension.gradients if suspension is not None else None, gyro,
                road_torques if rolling_active else None, i)
        else:
            free_base_wheel, velocity_base = known(gyro, load_terms(exclude=i))
        rx, ry, _rb = responses[i]
        scale_x = dt * (1 / mass + dot(longitudinal[i], rx))
        scale_y = dt * (1 / mass + dot(lateral[i], ry))

        def local_state(fx, fy):
            if shaft:
                end, velocity_end, brake, partition = wheel_map_state(
                    wheel_map, i, free_base_wheel, velocity_base, fx, fy, active_limits,
                    warm_branches[i], warm_modes, frame.tangent, frame.axle)
                warm_branches[i] = partition[0]
                return end, velocity_end, brake, partition
            free = tuple(free_base_wheel[a] + dt * (rx[a] * fx + ry[a] * fy) for a in range(dimensions))
            order = [warm_branches[i]] + [j for j in range(len(branches)) if j != warm_branches[i]]
            for branch_index in order:
                branch, mc, ml, _response, wheel_responses, local_response, plans, _shaft_data = branches[branch_index]
                projected = branch_free(free, branch)
                local_rb = wheel_responses[i][2]
                if ratio:
                    value, _speeds, index = clutch_brake_state(
                        (dot(clutch_gradient, projected), dot(gear_gradient, projected), dot(brake_gradients[i], projected)),
                        local_response[i], dt, capacity, brakes[i], efficiency, plans[i], warm_modes[branch_index][i])
                    warm_modes[branch_index][i] = index
                    local_clutch, local_loss, brake = value
                else:
                    local_clutch = local_loss = 0.
                    brake = max(-brakes[i], min(brakes[i], dot(brake_gradients[i], projected)
                                                / (dt * dot(brake_gradients[i], local_rb))))
                    index = None
                end = tuple(projected[a] - dt * (local_clutch * mc[a] + local_loss * ml[a]
                                                + brake * local_rb[a] + 0.) for a in range(dimensions))
                if differential_torques(end, branch, differential, damping, active_limits) is not None:
                    warm_branches[i] = branch_index
                    break
            else:
                raise ArithmeticError("限滑/离合/制动共同末状态无可行分区")
            velocity_end = tuple(velocity_base[a] + dt / mass * (fx * frame.tangent[a] + fy * frame.axle[a]) for a in range(3))
            return end, velocity_end, brake, (branch_index, index)

        def residual(fx, fy):
            end, velocity_end, _brake, _index = local_state(fx, fy)
            target, _details = contact(i, end, velocity_end, fx, fy)
            return fx - target[0], fy - target[1]

        def derivatives(fx, fy):
            end, velocity_end, brake, (branch_index, index) = local_state(fx, fy)
            if shaft:
                vx, vy, slip, gradients = wheel_map_derivatives(wheel_map, i, branch_index, index, end, velocity_end,
                                             moments_x[i], moments_y[i], radii[i], frame.tangent, frame.axle)
                return vx, vy + frame.steering_lateral_velocity, (slip[0], slip[1] - frame.steering_lateral_velocity), gradients
            _branch, mc, ml, _response, wheel_responses, _local_response, plans, _shaft_data = branches[branch_index]
            local_rx, local_ry, local_rb = wheel_responses[i]
            vx, vy, slip = velocities(i, end, velocity_end)
            gradients = []
            for response, direction in ((local_rx, frame.tangent), (local_ry, frame.axle)):
                if ratio:
                    active, _sign, columns = plans[i][index]
                    rhs = tuple(dot(g, response) if mode in ("locked", "static") else 0.
                                for g, mode in zip((clutch_gradient, gear_gradient, brake_gradients[i]), active))
                    dc, dl, db = tuple(sum(columns[j][a] * rhs[j] for j in range(3)) for a in range(3))
                else:
                    dc = dl = 0.
                    db = (dot(brake_gradients[i], response) / dot(brake_gradients[i], local_rb)
                          if abs(brake) < brakes[i] else 0.)
                dq = tuple(dt * (response[a] - dc * mc[a] - dl * ml[a] - db * local_rb[a]) for a in range(dimensions))
                dx = dt / mass * dot(direction, frame.tangent) + dot(dq[:3], moments_x[i])
                dy = dt / mass * dot(direction, frame.axle) + dot(dq[:3], moments_y[i])
                gradients.append((radii[i] * dq[i + wheel_start] - dx, -dy, dx))
            return vx, vy, slip, gradients

        def jacobian(fx, fy):
            vx, _vy, slip, gradients = derivatives(fx, fy)
            slip_jacobian = tuple(tuple(gradients[j][a] for j in range(2)) for a in range(2))
            denominator_gradient = (tuple(math.copysign(1., vx) * value[2] for value in gradients)
                                    if abs(vx) > car.slip_speed else (0., 0.))
            if is_p52:
                target = pacejka52_contact_jacobian(
                    (fx, fy), deformations[i], slip, slip_jacobian,
                    max(abs(vx), car.slip_speed), denominator_gradient, rolling[i],
                    wheel_loads[i], frame.mu, dt, car.tire_contact_stiffness,
                    car.tire_contact_damping, camber_offset=camber_offset(i),
                )
            else:
                target = tire_contact_jacobian((fx, fy), deformations[i], slip, slip_jacobian,
                    max(abs(vx), car.slip_speed), denominator_gradient, rolling[i], contact_parameters[i][0],
                    *contact_parameters[i][1:], dt, car.tire_contact_stiffness, car.tire_contact_damping,
                    car.tire_shape, car.tire_curvature, math.hypot, camber_offset(i))
            return 1 - target[0][0], -target[0][1], -target[1][0], 1 - target[1][1]

        def sticking_residual(fx, fy):
            end, velocity_end, _brake, _index = local_state(fx, fy)
            _vx, _vy, slip = velocities(i, end, velocity_end)
            return -slip[0] / scale_x, -slip[1] / scale_y

        def sticking_jacobian(fx, fy):
            _vx, _vy, _slip, gradients = derivatives(fx, fy)
            return (-gradients[0][0] / scale_x, -gradients[1][0] / scale_x,
                    -gradients[0][1] / scale_y, -gradients[1][1] / scale_y)

        mode = "magic-formula" if wheel_loads[i] > 0 else "airborne"
        if car.tire_compliance:
            guess = forces[i][:2]
            if suspension is not None and sweep == 0 and rolling[i] and wheel_loads[i] > 0:
                # 姿态/轮荷刷新后，旧力可能位于曲线下降支。用同一隐式方程的零滑移切线预测初值。
                vx, _vy, slip, gradients = derivatives(0., 0.)
                impedance = car.tire_contact_stiffness * dt + car.tire_contact_damping
                stiffnesses = contact_parameters[i][1:]
                slopes = tuple(value / max(abs(vx), car.slip_speed) for value in stiffnesses)
                patch = tuple(slip[a] + car.tire_contact_stiffness * deformations[i][a] / impedance for a in range(2))
                matrix = tuple(tuple(float(a == b) - slopes[a] * (
                    gradients[b][a] - float(a == b) / impedance) for b in range(2)) for a in range(2))
                a, b = matrix[0]
                c, d = matrix[1]
                rhs_x, rhs_y = tuple(slopes[a] * patch[a] for a in range(2))
                if camber_law:
                    rhs_y += camber_offset(i)
                determinant = a * d - b * c
                if not game or abs(determinant) > 1e-12:
                    guess = ((d * rhs_x - b * rhs_y) / determinant, (a * rhs_y - c * rhs_x) / determinant)
            if rolling[i]:
                fx, fy, _error = _solve_rolling_force(residual, jacobian, grip,
                    tolerance=wheel_tolerance, initial=guess, game_solver_tolerance=game)
            else:
                fx, fy, _error = _solve_force(residual, tolerance=wheel_tolerance, initial=guess,
                                             jacobian=jacobian, grip=force_limit)
        else:
            sticking = False
            if static[i]:
                fx, fy, error = _solve_force(sticking_residual, tolerance=wheel_tolerance,
                                            initial=forces[i][:2], jacobian=sticking_jacobian, grip=force_limit)
                sticking = math.hypot(fx, fy) <= grip and (not game or error < wheel_tolerance)
            if sticking:
                mode = "sticking"
            else:
                fx, fy, _error = _solve_force(residual, tolerance=wheel_tolerance, initial=forces[i][:2], grip=force_limit)
        _end, _velocity, brake, _index = local_state(fx, fy)
        return (fx, fy, brake), mode

    def correct_brakes(state):
        forces[:] = wheel_brake_correction(wheel_map, state, forces, shared_branch, shared_port_index)

    def limit_forces():
        changed = False
        for i, ((fx, fy, brake), (grip, _cx, _cy)) in enumerate(zip(forces, contact_parameters)):
            magnitude = math.hypot(fx, fy)
            if not math.isfinite(magnitude) or not math.isfinite(grip) or grip < 0.:
                raise ArithmeticError("游戏轮胎力非有限值")
            if magnitude > grip:
                scale = math.nextafter(grip / magnitude, 0.)
                forces[i] = fx * scale, fy * scale, brake
                changed = True
        return changed

    def correct_contacts(guess):
        """强耦合时联合修正八个接触力；仍解同一末状态，不改力/制动门槛。"""
        original = tuple(forces)
        values = tuple(value for force in forces for value in force[:2])

        def residual(values):
            for i in range(4):
                forces[i] = values[2 * i], values[2 * i + 1], original[i][2]
            state, end_velocity, _clutch, _loss, _gear = shared(guess)
            correct_brakes(state)
            state, end_velocity, _clutch, _loss, _gear = shared(state)
            errors = []
            for i in range(4):
                fx, fy, _brake = forces[i]
                if modes[i] == "sticking":
                    _vx, _vy, slip = velocities(i, state, end_velocity)
                    errors.extend((-slip[0] / (dt * (1 / mass + dot(longitudinal[i], responses[i][0]))),
                                   -slip[1] / (dt * (1 / mass + dot(lateral[i], responses[i][1])))))
                else:
                    target, _details = contact(i, state, end_velocity, fx, fy)
                    errors.extend((fx - target[0], fy - target[1]))
            return tuple(errors)

        errors = residual(values)
        columns = []
        for j in range(8):
            plus, minus = list(values), list(values)
            plus[j] += .01
            minus[j] -= .01
            high, low = residual(plus), residual(minus)
            columns.append(tuple((high[i] - low[i]) / .02 for i in range(8)))
        rows = [[columns[j][i] for j in range(8)] + [-errors[i]] for i in range(8)]
        # 静摩擦接触可存在相关约束；增量仅解独立行，旧力的零空间分量保持。
        pivots, row = [], 0
        rounding = 32 * math.ulp(max(abs(value) for line in rows for value in line[:8]))
        for column in range(8):
            pivot = max(range(row, 8), key=lambda i: abs(rows[i][column]))
            if abs(rows[pivot][column]) <= rounding:
                continue
            rows[row], rows[pivot] = rows[pivot], rows[row]
            scale = rows[row][column]
            rows[row] = [value / scale for value in rows[row]]
            for i in range(8):
                if i != row:
                    factor = rows[i][column]
                    rows[i] = [rows[i][j] - factor * rows[row][j] for j in range(9)]
            pivots.append((row, column))
            row += 1
            if row == 8:
                break
        delta = [0.] * 8
        for row, column in pivots:
            delta[column] = rows[row][8]
        before = max(math.hypot(*errors[2 * i:2 * i + 2]) for i in range(4))
        for attempt in range(8):
            scale = 2.**-attempt
            candidate = tuple(values[i] + scale * delta[i] for i in range(8))
            if any(modes[i] == "sticking" and math.hypot(*candidate[2 * i:2 * i + 2])
                   > contact_parameters[i][0] for i in range(4)):
                continue
            after = residual(candidate)
            if max(math.hypot(*after[2 * i:2 * i + 2]) for i in range(4)) < before:
                return True
        forces[:] = original
        return False

    def correct_suspension(guess, velocity_guess):
        """联立修正六维末速度与曲面反力，消除大轮荷时滞后几何的慢收敛。"""
        nonlocal suspension, normal_forces
        original_system, original_forces = suspension, normal_forces
        values = tuple(velocity_guess) + tuple(guess[:3])

        def residual(values):
            nonlocal suspension, normal_forces
            suspension = contact_system(values[:3], values[3:])
            normal_projection()
            normal_forces = normal_load_solution(values[:3], values[3:])
            state, velocity_end, _clutch, _loss, _gear = shared(tuple(values[3:]) + tuple(guess[3:]))
            return tuple(values[a] - end for a, end in enumerate(tuple(velocity_end) + tuple(state[:3])))

        errors = residual(values)
        columns = []
        for j in range(6):
            plus, minus = list(values), list(values)
            plus[j] += .0001
            minus[j] -= .0001
            high, low = residual(plus), residual(minus)
            columns.append(tuple((high[i] - low[i]) / .0002 for i in range(6)))
        delta = _solve(tuple(tuple(columns[j][i] for j in range(6)) for i in range(6)),
                       tuple(-value for value in errors))
        before = max(abs(value) for value in errors)
        for attempt in range(8):
            candidate = tuple(values[i] + 2.**-attempt * delta[i] for i in range(6))
            after = residual(candidate)
            if max(abs(value) for value in after) < before:
                normal_loads()
                return True
        suspension, normal_forces = original_system, original_forces
        normal_projection()
        return False

    if geometry is not None:
        laws = tuple((frame.mu, car.tire_reference_load, car.tire_peak_load_exponent,
                      car.longitudinal_stiffness, car.longitudinal_load_exponent,
                      car.lateral_stiffness, car.lateral_load_exponent)
                     for frame, car in zip(frames, configurations))
        # 纯数值包或全部护栏走已注册纯数值凸体时可交出世界锁，避免海岸撞栏阻塞相机与快照线程。
        release_query_lock = query_lock is not None and (
            not joint_contact_queries_world(geometry) or _numeric_hull_world_query(suspension)
        )
        joint_options = (
            (game, camber_law or None, _PAC52_PARAMETERS, tuple(frame.mu for frame in frames))
            if native_p52 else (game, camber_law) if camber_law else game_option
        )
        if release_query_lock:
            query_lock.release()
        try:
            (state, end_velocity, clutch, loss, gear_reaction, native_forces, native_modes,
             normal_forces, native_gradients, alignment, touching, wheel_loads, contact_parameters,
             shared_branch, shared_port_index, road_torques, active_limits, bias_ports, sweeps,
             normal_error, geometry_error, maximum, brake_error) = joint_solve(
                native_joint_workspace(config, get_ident()), wheel_map, normal_coefficients, geometry,
                (initial, velocity, tuple(forces), deformations, moments_x, moments_y,
                 rolling, wheel_supported, wheel_loads, tire_hardware, laws,
                 suspension.gradients, suspension.touching,
                 tuple(0. if value is None else value for value in suspension.alignment),
                 tuple(frame.steering_lateral_velocity for frame in frames)),
                *joint_options)
        finally:
            if release_query_lock:
                query_lock.acquire()
        forces[:] = native_forces
        modes[:] = native_modes
        suspension = replace(suspension, gradients=native_gradients,
            alignment=alignment, touching=touching)
        sweep = sweeps - 1
    else:
        state = initial
        normal_error = 0.
        geometry_error = 0.
        force_tol, brake_tol, normal_tol, geometry_tol = (.5, .05, 1., 1e-4) if game else (.001, 1e-9, 1e-10, 1e-12)
        limit = (10 if dt < 1. / 180 else 14) if game else (35 if use_pacejka52 else 20)
        best = None
        best_merit = previous_merit = math.inf
        converged = corrected = False
        try:
            for sweep in range(limit):
                if game and sweep >= 5:
                    old_state, old_forces, old_normal = state, tuple(forces), normal_forces
                state, end_velocity, clutch, loss, gear_reaction = shared(state)
                if suspension is not None:
                    suspension = contact_system(end_velocity, state[:3])
                    normal_projection()
                    normal_forces = normal_load_solution(end_velocity, state[:3],
                                                        mobility=normal_mobility, forces=normal_forces)
                    normal_loads()
                    state, end_velocity, clutch, loss, gear_reaction = shared(state)
                gyro = cross(spin(state), state[:3])
                for i in (range(4) if sweep % 2 == 0 else range(3, -1, -1)):
                    forces[i], modes[i] = solve_wheel(i, gyro)


                state, end_velocity, clutch, loss, gear_reaction = shared(state)
                if shaft:
                    correct_brakes(state)
                    state, end_velocity, clutch, loss, gear_reaction = shared(state)
                if suspension is not None:
                    # 接触块之后用实际末速度刷新硬件反力，再同步机械速度。
                    # 预条件块的力与直接本构式可能相差一个舍入位，不能把它留作收敛残差。
                    normal_forces = normal_load_solution(end_velocity, state[:3])
                    normal_loads()
                    clamped = game and limit_forces()
                    state, end_velocity, clutch, loss, gear_reaction = shared(state)
                    if shaft and clamped:
                        correct_brakes(state)
                        state, end_velocity, clutch, loss, gear_reaction = shared(state)
                if shaft and not use_pacejka52:
                    maximum, brake_error = wheel_residuals(wheel_map, state, end_velocity, forces, modes,
                        deformations, contact_parameters, tire_hardware, rolling, moments_x, moments_y,
                        tire_compliance, None, tuple(frame.steering_lateral_velocity for frame in frames),
                        tuple(camber_offset(i) for i in range(4)) if camber_law else None)
                elif shaft and use_pacejka52:
                    maximum = 0.
                    for i in range(4):
                        fx, fy, _brake = forces[i]
                        target, _details = contact(i, state, end_velocity, fx, fy)
                        maximum = max(maximum, math.hypot(fx - target[0], fy - target[1]))
                    corrected_brakes = wheel_brake_correction(wheel_map, state, forces, shared_branch, shared_port_index)
                    brake_error = max(abs(forces[i][2] - corrected_brakes[i][2]) for i in range(4))
                else:
                    maximum, brake_error = 0., 0.
                    for i in range(4):
                        fx, fy, brake = forces[i]
                        if modes[i] == "sticking":
                            _vx, _vy, slip = velocities(i, state, end_velocity)
                            error = math.hypot(slip[0] / (dt * (1 / mass + dot(longitudinal[i], responses[i][0]))),
                                               slip[1] / (dt * (1 / mass + dot(lateral[i], responses[i][1]))))
                        else:
                            target, _details = contact(i, state, end_velocity, fx, fy)
                            error = math.hypot(fx - target[0], fy - target[1])
                        maximum = max(maximum, error)
                        target_brake = max(-brakes[i], min(brakes[i], brake + dot(brake_gradients[i], state)
                                           / (dt * dot(brake_gradients[i], responses[i][2]))))
                        brake_error = max(brake_error, abs(brake - target_brake))
                if suspension is not None:
                    target_forces = normal_load_solution(end_velocity, state[:3])
                    target_system = contact_system(end_velocity, state[:3])
                    normal_error, geometry_error = suspension_residuals(normal_forces, target_forces,
                        suspension.gradients, target_system.gradients, dt)
                if game and not all(map(math.isfinite, (
                        maximum, brake_error, normal_error, geometry_error, *state, *end_velocity, clutch, loss,
                        gear_reaction, *normal_forces, *wheel_loads, *road_torques, *active_limits, *bias_ports,
                        *(value for force in forces for value in force)))):
                    break
                if maximum < force_tol and brake_error < brake_tol and normal_error < normal_tol and geometry_error < geometry_tol:
                    converged = True
                    break
                if game:
                    merit = max(maximum / force_tol, brake_error / brake_tol, normal_error, geometry_error / geometry_tol)
                    if merit < best_merit:
                        best_merit = merit
                        best = (state, end_velocity, clutch, loss, gear_reaction, tuple(forces), tuple(modes),
                                suspension, wheel_loads, contact_parameters, shared_branch, road_torques,
                                active_limits, maximum, normal_error)
                    stalled = merit >= previous_merit
                    previous_merit = merit
                    if sweep >= 5 and stalled:
                        state = tuple(.5 * a + .5 * b for a, b in zip(old_state, state))
                        forces[:] = [tuple(.5 * a + .5 * b for a, b in zip(old, new))
                                     for old, new in zip(old_forces, forces)]
                        if suspension is not None:
                            normal_forces = tuple(.5 * a + .5 * b if touching else 0.
                                                  for a, b, touching in zip(old_normal, normal_forces, suspension.touching))
                            normal_loads()
                        limit_forces()
                        continue
                    if corrected or sweep + 1 == limit:
                        continue
                # 接触误差已小于力门槛时，仍会推动末姿态；几何或 Pacejka 5.2 临停制动残差未收敛也需联立细化接触力。
                if shaft and sweep >= 8 and (maximum >= force_tol or geometry_error >= geometry_tol or (use_pacejka52 and brake_error >= brake_tol)):
                    accepted = correct_contacts(state)
                    if game:
                        if not accepted:
                            break
                        corrected = True
                        limit_forces()
                if (suspension is not None and sweep >= 8 and maximum < force_tol
                        and (normal_error >= normal_tol or geometry_error >= geometry_tol)
                        and (not game or not corrected)):
                    accepted = correct_suspension(state, end_velocity)
                    if game and not accepted:
                        break
                    corrected = True
            else:
                if not game:
                    raise ArithmeticError(f"传动/四轮共同求解超过20轮：{maximum:g}N，制动{brake_error:g}Nm，法向{normal_error:g}N，几何共轭冲量{geometry_error:g}Ns/Nms")
        except ArithmeticError:
            if not game:
                raise
        if game and not converged:
            if best is not None:
                (state, end_velocity, clutch, loss, gear_reaction, best_forces, best_modes,
                 suspension, wheel_loads, contact_parameters, shared_branch, road_torques,
                 active_limits, maximum, normal_error) = best
                forces[:], modes[:] = best_forces, best_modes
            else:
                sweep = -1
                state = tuple(value if math.isfinite(value) else 0. for value in initial)
                end_velocity = tuple(value if math.isfinite(value) else 0. for value in velocity)
                clutch = loss = gear_reaction = maximum = normal_error = 0.
                forces[:] = [(0., 0., 0.)] * 4
                modes[:] = ["airborne"] * 4
                wheel_loads, road_torques = (0.,) * 4, (0.,) * 4
                contact_parameters = ((0., 0., 0.),) * 4
                if reference_suspension is not None:
                    suspension = replace(reference_suspension, gradients=((0.,) * 6,) * 4,
                                         alignment=(None,) * 4, touching=(False,) * 4)
    safe_coast = game and sweep == -1
    if safe_coast:
        engine_torque = engine_drag = 0.
        steering_torques = ((0., 0., 0.),) * 4
    normal_step = shared_suspension(suspension, end_velocity, state[:3], dt) if suspension is not None else None
    gyro_torques = bearing_torques(axes, state[wheel_start:], wheel_inertia, state[:3]) if rotor and not safe_coast else ((0., 0., 0.),) * 4
    wheels = []
    for i, frame in enumerate(frames):
        fx, fy, brake = forces[i]
        vx, vy, _slip = velocities(i, state, end_velocity)
        kappa, alpha = slip_state(vx, vy, state[i + wheel_start], radii[i], configurations[i])
        elastic = rate = (0., 0.)
        patch_kappa = patch_alpha = None
        energy = material = road = numerical = 0.
        mode = modes[i]
        if config.tire_compliance:
            _target, details = contact(i, state, end_velocity, fx, fy)
            elastic, rate, patch, patch_kappa, patch_alpha, mode = details
            energy, material, road, numerical = energy_terms((fx, fy), deformations[i], elastic, rate, patch,
                dt, config.tire_contact_stiffness, config.tire_contact_damping)
            if wheel_loads[i] == 0:
                mode = "airborne"
        wheels.append(WheelStep(state[i + wheel_start], dot(brake_gradients[i], state), vx, vy, dot(state[:3], axes[i]),
            kappa, alpha, fx, fy, brake, maximum, mode, *elastic, patch_kappa, patch_alpha,
            energy, material, road, numerical, *rate, gyro_torques[i], steering_torques[i],
            road_torques[i], dt * road_torques[i] * state[i + wheel_start]))
    engine_speed = dot(engine_gradient, state)
    clutch_slip, gear_speed = dot(clutch_gradient, state), dot(gear_gradient, state)
    engine_gyro = cross(tuple(engine_inertia * state[3] * value for value in engine_axis), state[:3])
    engine_body = tuple((clutch + engine_drag * engine_speed - engine_torque) * engine_axis[a] + engine_gyro[a] for a in range(3))
    differential_slips = tuple(dot(g, state) for g in differential)
    if safe_coast:
        limited_torques = (0.,) * 3
    elif prepared_native:
        limited_torques = joint_differential_torques(shared_map, state, shared_branch, active_limits)
    else:
        limited_torques = differential_torques(state, branches[shared_branch][0], differential, damping, active_limits)
    shaft_speed = (state[4] - dot(shaft_axis, state[:3])) if shaft else None
    shaft_gyro = cross(tuple(shaft_inertia * state[4] * value for value in shaft_axis), state[:3]) if shaft else (0.,) * 3
    shaft_body = tuple((gear_reaction - clutch) * shaft_axis[a] + shaft_gyro[a] for a in range(3)) if shaft else (0.,) * 3
    drive_torque = ratio * ((gear_reaction if shaft else clutch) - loss)
    downstream_speeds = tuple(dot(g, state) if j else 0. for j, g in zip(inertias, gradients))
    if safe_coast:
        downstream_speeds = tuple(old if j else 0. for j, old in zip(inertias, downstream_omega))
    inertia_torques = tuple(j * (new - old) / dt for j, new, old in
                           zip(inertias, downstream_speeds, downstream_omega))
    downstream_wheels = tuple(-sum(torque * g[i + wheel_start] for torque, g in zip(inertia_torques, gradients))
                             for i in range(4))
    downstream_spin = tuple(sum(j * speed * axis[a] for j, speed, axis in
                               zip(inertias, downstream_speeds, downstream_axes)) for a in range(3))
    downstream_gyro = cross(downstream_spin, state[:3])
    downstream_body = tuple(-sum(torque * axis[a] for torque, axis in zip(inertia_torques, downstream_axes))
                            + downstream_gyro[a] for a in range(3))
    wheel_drives = tuple((drive_torque * weight if weight else 0.)
                        - sum(g[i + wheel_start] * torque for g, torque in zip(differential, limited_torques))
                        for i, weight in enumerate(config.drive_weights))
    if downstream:
        wheel_drives = tuple(wheel_drives[i] + downstream_wheels[i] for i in range(4))
    if safe_coast:
        engine_body = shaft_body = downstream_body = (0., 0., 0.)
        wheel_drives = (0.,) * 4
    return DrivetrainStep(tuple(wheels), end_velocity, state[:3], state[3], engine_speed, drive_torque,
        clutch, clutch_slip, loss, gear_speed, engine_body, dt * engine_torque * engine_speed,
        dt * engine_drag * engine_speed**2, dt * clutch * clutch_slip, dt * loss * gear_speed, sweep + 1,
        wheel_drives, limited_torques, differential_slips,
        tuple(dt * torque * slip for torque, slip in zip(limited_torques, differential_slips)),
        state[4] if shaft else None, shaft_speed, gear_reaction,
        dot(shaft_gear_gradient, state) if shaft and not hard_gear else 0.,
        dt * gear_reaction * dot(shaft_gear_gradient, state) if shaft and not hard_gear else 0., shaft_body,
        downstream_speeds, downstream_body, downstream_wheels,
        tuple(.5 * j * speed**2 for j, speed in zip(inertias, downstream_speeds)),
        tuple(.5 * j * (new - old)**2 for j, new, old in zip(inertias, downstream_speeds, downstream_omega)),
        normal_step if suspension is not None else None, normal_error, suspension)
