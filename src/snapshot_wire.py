"""完成步完整快照的原生传输布局；不裁剪遥测，不积分或预测车辆状态。"""

import hashlib
from dataclasses import fields, replace

from physics_packet_kernels import decode, encode, layout

from fuel import FuelState
from impact_events import ContactState, ImpactEvent
from powertrain import PowertrainState
from simulation import Snapshot, SolverDiagnostics
from suspension import SuspensionState, SuspensionStep
from unsprung_state import UnsprungState
from vehicle_brakes import BrakeState
from vehicle_dynamics import DynamicsState
from vehicle_stability import StabilityState
from vehicle_state import CarState, WheelContactState, WheelDynamicsState, WheelState
from vehicle_traction import TractionState

_pre_fuel_records = (Snapshot,CarState,WheelState,WheelContactState,WheelDynamicsState,PowertrainState,
            SuspensionState,SuspensionStep,BrakeState,DynamicsState,StabilityState,TractionState,
            ImpactEvent,ContactState,UnsprungState)
_pre_diag_records = (*_pre_fuel_records, FuelState)
_records = (*_pre_diag_records, SolverDiagnostics)
_names = tuple(tuple(field.name for field in fields(cls)) for cls in _records)
_signature = '|'.join(cls.__module__+'.'+cls.__name__+':'+','.join(names)
                      for cls,names in zip(_records,_names)).encode()
_layout = layout(_records,_names,int.from_bytes(hashlib.sha256(_signature).digest()[:8],'little'))

# 加入求解诊断前的完整快照布局。
_pre_diag_names = tuple(tuple(name for name in names if name != 'solver_diagnostics')
                        if cls is Snapshot else names
                        for cls,names in zip(_pre_diag_records,_names))
_pre_diag_signature = int.from_bytes(hashlib.sha256('|'.join(
    cls.__module__+'.'+cls.__name__+':'+','.join(names)
    for cls,names in zip(_pre_diag_records,_pre_diag_names)).encode()).digest()[:8],'little')
_pre_diag_layout = layout(_pre_diag_records,_pre_diag_names,_pre_diag_signature)

# 旧记录没有燃油观测；保留None，不能把缺测解释为零油耗。
_pre_fuel_names = tuple(tuple(name for name in names if name != 'fuel')
                        if cls is PowertrainState else names
                        for cls,names in zip(_pre_fuel_records,_pre_diag_names))
_pre_fuel_signature = int.from_bytes(hashlib.sha256('|'.join(
    cls.__module__+'.'+cls.__name__+':'+','.join(names)
    for cls,names in zip(_pre_fuel_records,_pre_fuel_names)).encode()).digest()[:8],'little')
_pre_fuel_layout = layout(_pre_fuel_records,_pre_fuel_names,_pre_fuel_signature)

# 独立轮心首版已有真实速度，但没有发布加速度；旧记录不能虚构这些字段。
_acceleration_names = {"sprung_acceleration","total_center_acceleration","wheel_accelerations"}
_pre_kinematics_names = tuple(tuple(name for name in names if name not in _acceleration_names)
                              if cls is UnsprungState else names for cls,names in zip(_pre_fuel_records,_pre_fuel_names))
_pre_kinematics_signature = int.from_bytes(hashlib.sha256('|'.join(
    cls.__module__+'.'+cls.__name__+':'+','.join(names)
    for cls,names in zip(_pre_fuel_records,_pre_kinematics_names)).encode()).digest()[:8],'little')
_pre_kinematics_layout = layout(_pre_fuel_records,_pre_kinematics_names,_pre_kinematics_signature)

# SIM-ALIGN前的完整快照；新增量的零默认表示当时没有此机制，不回算历史物理。
_align_names = {"pneumatic_trail", "aligning_moment", "aligning_angular_impulse",
                "contact_steering_work", "steering_lateral_velocity"}
_legacy_records = _pre_fuel_records[:-1]
_pre_unsprung_names = tuple(tuple(name for name in names if name!='unsprung_state')
                           if cls is CarState else names for cls,names in zip(_legacy_records,_pre_fuel_names))
_pre_unsprung_signature = int.from_bytes(hashlib.sha256('|'.join(
    cls.__module__+'.'+cls.__name__+':'+','.join(names)
    for cls,names in zip(_legacy_records,_pre_unsprung_names)).encode()).digest()[:8],'little')
_pre_unsprung_layout = layout(_legacy_records,_pre_unsprung_names,_pre_unsprung_signature)
_legacy_names = tuple(tuple(name for name in names if name not in _align_names)
                      if cls is WheelDynamicsState else names for cls,names in zip(_legacy_records,_pre_unsprung_names))
_legacy_signature = int.from_bytes(hashlib.sha256('|'.join(
    cls.__module__+'.'+cls.__name__+':'+','.join(names)
    for cls, names in zip(_legacy_records, _legacy_names)).encode()).digest()[:8], 'little')
_legacy_layout = layout(_legacy_records, _legacy_names, _legacy_signature)


def encode_snapshots(states):
    return encode(_layout,states)


_older_layouts = {
    _pre_diag_signature: _pre_diag_layout,
    _pre_fuel_signature: _pre_fuel_layout,
    _pre_kinematics_signature: _pre_kinematics_layout,
    _pre_unsprung_signature: _pre_unsprung_layout,
    _legacy_signature: _legacy_layout,
}


def _restore_solver_diagnostics(value):
    if isinstance(value, Snapshot):
        return replace(value, solver_diagnostics=SolverDiagnostics())
    if isinstance(value, tuple):
        return tuple(_restore_solver_diagnostics(item) for item in value)
    if isinstance(value, list):
        return [_restore_solver_diagnostics(item) for item in value]
    if isinstance(value, dict):
        return {key: _restore_solver_diagnostics(item) for key, item in value.items()}
    return value


def decode_snapshots(payload):
    if payload[:4] == b'CDP1':
        older_layout = _older_layouts.get(int.from_bytes(payload[4:12], 'little'))
        if older_layout is not None:
            return _restore_solver_diagnostics(decode(older_layout, payload))
    return decode(_layout, payload)
