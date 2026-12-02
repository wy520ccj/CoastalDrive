"""CarSim 8.02 (64-bit VS Solver i_i.dll) 闭环联合仿真桥接模块。

架构说明：
1. 严格通过 CarSim 8.02 官方 VS Solver C API (`vs_read_configuration` / `vs_copy_io` /
   `vs_integrate_io` / `vs_terminate_run`) 驱动 `D:\\CarSim\\Programs\\solvers\\Default64\\i_i.dll`
   （需本地已授权的 `CarSim.exe` 保持运行，不做任何许可绕过或修改）。
2. 纯物理展开器：从 `C:\\Users\\Public\\Documents\\CarSim_Data\\` 递归展开车辆物理子数据集，
   剔除 `Animator\\*` 视觉/音频节点以消除符号冲突并将单次配置加载缩短至 ~10 ms。
3. 内置三套 CarSim 27-DOF 实车/对标模型：
   - `M3A_CarSim_RefPac52`：与自研 `reference-rwd` 参数逐项对齐的 CarSim 27-DOF 孪生体
     （1200 kg / 2.20 m / 50:50 / 1.68 m / h_g=0.42 m / I_zz=2290 / R_w=0.33 m / I_w=1.8 /
     CarSim 原生 `OPT_TIRE_MODEL 7` Pacejka 5.2 对称胎 `Pac52_102.par`）；
   - `M3B_CarSim_BClass`：原厂未改参 CarSim `B-Class, Sports Car`（RWD 1140 kg，完整原厂 SLA K&C
     悬架柔度、前束/外倾随动、215/45R17 + 245/40R17 经验查表胎 `OPT_TIRE_MODEL 1`）；
   - `M3C_CarSim_DClass`：原厂未改参 CarSim `D-Class, Sedan`（FWD 1530 kg，60/40 轴荷、2.776 m 轴距、
     0.519 m 高质心、I_zz≈4580、完整麦弗逊+三连杆 K&C、215/55R17 经验查表胎 `OPT_TIRE_MODEL 1`）。
4. 全量 ISO 8855 符号约定（+X 前、+Y 左、+Z 上，右转 δ/r/ay < 0，外侧轮为 FL/RL = L1/L2，
   内侧轮为 FR/RR = R1/R2），直接耦合冻结的独立算法模块（`chassis_controllers.py`、
   `lab_state_estimator.py`），控制周期精确锁定 120 Hz（`FIXED_DT = 1/120 s`），
   CarSim 内部多体求解步长锁定 960 Hz（`TSTEP = 1/960 s`，每控制拍精确 8 个多体子步）。
"""

from __future__ import annotations

import ctypes
import hashlib
import json
import math
import os
import shutil
import sys
import tempfile
from collections import deque
from dataclasses import dataclass, replace
from pathlib import Path
from time import perf_counter

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from typing import Self

from chassis_controllers import (
    DEFAULT_CONTROLLER_PARAMS,
    V4_CONTROLLER_PARAMS,
    ABSSlipLimiter,
    ControllerInput,
    ControllerParams,
    allocate_coordinated_d,
    allocate_non_coordinated_c,
    compute_2dof_reference,
    compute_dyc_desired_moment,
    wheel_brake_capacities,
    wheel_yaw_lever_arms_iso,
)
from lab_state_estimator import (
    AutomotiveSensorConfig,
    AutomotiveSensorModel,
    LabEstimatorParams,
    LabStateEstimator,
)
from tire_pacejka52 import PAC52_ANISOTROPY_RATIO, PAC52_NOMINAL_MU
from vehicle_designs import vehicle_design
from vehicle_state import FIXED_DT

G = 9.81
CARSIM_PROG_DIR = Path(r"D:\CarSim\Programs")
CARSIM_DLL_PATH = CARSIM_PROG_DIR / "solvers" / "Default64" / "i_i.dll"
CARSIM_DATA_DIR = Path(r"C:\Users\Public\Documents\CarSim_Data")

# 导出通道顺序（与 EXP_* 一一对应，共 41 通道）
EXPORT_CHANNELS: tuple[str, ...] = (
    "Vx", "Vy", "AVz", "Beta", "Ax", "Ay",
    "Roll", "Pitch", "Yaw", "XCG_TM", "YCG_TM",
    "Steer_L1", "Steer_R1",
    "AVy_L1", "AVy_R1", "AVy_L2", "AVy_R2",
    "Fx_L1", "Fx_R1", "Fx_L2", "Fx_R2",
    "Fy_L1", "Fy_R1", "Fy_L2", "Fy_R2",
    "Fz_L1", "Fz_R1", "Fz_L2", "Fz_R2",
    "Kappa_L1", "Kappa_R1", "Kappa_L2", "Kappa_R2",
    "Alpha_L1", "Alpha_R1", "Alpha_L2", "Alpha_R2",
    "My_Bk_L1", "My_Bk_R1", "My_Bk_L2", "My_Bk_R2",
)
EXP_IDX = {name: i for i, name in enumerate(EXPORT_CHANNELS)}

# 导入通道顺序（共 19 通道）
IMPORT_CHANNELS: tuple[str, ...] = (
    "IMP_MYBK_L1", "IMP_MYBK_R1", "IMP_MYBK_L2", "IMP_MYBK_R2",
    "IMP_MYUSM_L1", "IMP_MYUSM_R1", "IMP_MYUSM_L2", "IMP_MYUSM_R2",
    "IMP_STEER_SW",
    "IMP_MUX_L1", "IMP_MUX_R1", "IMP_MUX_L2", "IMP_MUX_R2",
    "IMP_MUY_L1", "IMP_MUY_R1", "IMP_MUY_L2", "IMP_MUY_R2",
    "IMP_FX_EXT_1", "IMP_FZ_EXT_1",
)
IMP_IDX = {name: i for i, name in enumerate(IMPORT_CHANNELS)}


@dataclass(frozen=True)
class CarSimVehicleProfile:
    """CarSim 27-DOF 车辆模板及对应标称控制器参数说明。"""

    profile_id: str
    display_name: str
    drive_layout: str  # "RWD" or "FWD"
    total_mass_kg: float
    sprung_mass_kg: float
    wheelbase_m: float
    lx_cg_mm: float
    h_cg_su_mm: float
    front_weight_share: float
    track_front_m: float
    track_rear_m: float
    cg_height_m: float
    wheel_radius_front_m: float
    wheel_radius_rear_m: float
    wheel_inertia_kgm2: float
    brake_torque_total_nm: float
    front_brake_share: float
    tire_anisotropy_ratio: float
    mu_input_scale: float  # 传给 CarSim IMP_MUX/MUY 的缩放系数 (Pac52=1/0.9675, 查表胎=1.0)
    uses_pac52: bool
    nominal_cy_front_n_per_rad: float
    nominal_cy_rear_n_per_rad: float
    nominal_cx_n: float


PROFILES: dict[str, CarSimVehicleProfile] = {
    "M3A_CarSim_RefPac52": CarSimVehicleProfile(
        profile_id="M3A_CarSim_RefPac52",
        display_name="CarSim 27-DOF 对标孪生车 (Pac5.2)",
        drive_layout="RWD",
        total_mass_kg=1200.0,
        sprung_mass_kg=1040.0,
        wheelbase_m=2.200,
        lx_cg_mm=1100.0,
        h_cg_su_mm=433.8,
        front_weight_share=0.50,
        track_front_m=1.680,
        track_rear_m=1.680,
        cg_height_m=0.420,
        wheel_radius_front_m=0.330,
        wheel_radius_rear_m=0.330,
        wheel_inertia_kgm2=1.80,
        brake_torque_total_nm=3643.2,
        front_brake_share=0.60,
        tire_anisotropy_ratio=PAC52_ANISOTROPY_RATIO,
        mu_input_scale=1.0 / PAC52_NOMINAL_MU,
        uses_pac52=True,
        nominal_cy_front_n_per_rad=50000.0,
        nominal_cy_rear_n_per_rad=50000.0,
        nominal_cx_n=60000.0,
    ),
    "M3B_CarSim_BClass": CarSimVehicleProfile(
        profile_id="M3B_CarSim_BClass",
        display_name="CarSim 原厂 B-Class Sports Car (RWD 经验胎)",
        drive_layout="RWD",
        total_mass_kg=1140.0,
        sprung_mass_kg=1020.0,
        wheelbase_m=2.330,
        lx_cg_mm=1165.0,
        h_cg_su_mm=375.0,
        front_weight_share=0.50,
        track_front_m=1.481,
        track_rear_m=1.486,
        cg_height_m=0.369,
        wheel_radius_front_m=0.333,
        wheel_radius_rear_m=0.299,
        wheel_inertia_kgm2=0.60,
        brake_torque_total_nm=4800.0,
        front_brake_share=0.625,
        tire_anisotropy_ratio=1.15,
        mu_input_scale=1.0,
        uses_pac52=False,
        nominal_cy_front_n_per_rad=52000.0,
        nominal_cy_rear_n_per_rad=54000.0,
        nominal_cx_n=62000.0,
    ),
    "M3C_CarSim_DClass": CarSimVehicleProfile(
        profile_id="M3C_CarSim_DClass",
        display_name="CarSim 原厂 D-Class Sedan (FWD 经验胎)",
        drive_layout="FWD",
        total_mass_kg=1530.0,
        sprung_mass_kg=1370.0,
        wheelbase_m=2.77622,
        lx_cg_mm=1110.0,
        h_cg_su_mm=540.0,
        front_weight_share=0.600,
        track_front_m=1.550,
        track_rear_m=1.550,
        cg_height_m=0.519,
        wheel_radius_front_m=0.330,
        wheel_radius_rear_m=0.330,
        wheel_inertia_kgm2=0.90,
        brake_torque_total_nm=6750.0,
        front_brake_share=0.667,
        tire_anisotropy_ratio=1.15,
        mu_input_scale=1.0,
        uses_pac52=False,
        nominal_cy_front_n_per_rad=58000.0,
        nominal_cy_rear_n_per_rad=52000.0,
        nominal_cx_n=70000.0,
    ),
}


def build_nominal_config(profile: CarSimVehicleProfile, mu_nom: float, tau_b_s: float | None = None):
    """构建对应 CarSim 车型的标称 VehicleConfig（仅含整车公开几何/质量/制动标称参数，零调参）。"""
    base = vehicle_design("reference-rwd").config
    braking = replace(base.braking, response_time=tau_b_s) if tau_b_s is not None else base.braking
    if profile.profile_id == "M3A_CarSim_RefPac52":
        return replace(
            base,
            tire_model="pacejka52",
            road_friction=float(mu_nom),
            braking=braking,
        )
    r_eff = 0.5 * (profile.wheel_radius_front_m + profile.wheel_radius_rear_m)
    return replace(
        base,
        mass=profile.total_mass_kg,
        wheelbase=profile.wheelbase_m,
        front_weight_share=profile.front_weight_share,
        track_width=0.5 * (profile.track_front_m + profile.track_rear_m),
        axle_track_widths=(profile.track_front_m, profile.track_rear_m),
        center_of_mass_height=profile.cg_height_m,
        wheel_radius=r_eff,
        wheel_inertia=profile.wheel_inertia_kgm2,
        brake_torque=profile.brake_torque_total_nm,
        front_brake_share=profile.front_brake_share,
        longitudinal_stiffness=profile.nominal_cx_n,
        lateral_stiffness=profile.nominal_cy_front_n_per_rad,
        rear_lateral_stiffness=profile.nominal_cy_rear_n_per_rad,
        tire_reference_load=0.25 * profile.total_mass_kg * G,
        tire_model="isotropic_circle",
        road_friction=float(mu_nom),
        braking=braking,
    )


def _expand_par_physics_only(rel_path: str, *, _depth: int = 0) -> list[str]:
    """递归展开 CarSim .par 物理子文件，跳过所有 Animator/Sound 视觉音效节点。"""
    if _depth > 12:
        return []
    full = CARSIM_DATA_DIR / rel_path
    if not full.is_file():
        raise FileNotFoundError(f"CarSim parsfile not found: {full}")
    out: list[str] = []
    with full.open("r", encoding="latin-1") as fh:
        for raw in fh:
            line = raw.strip()
            if not line or line.startswith(("!", "*", "#")):
                continue
            upper = line.upper()
            if upper in ("PARSFILE", "END"):
                continue
            if upper.startswith(("LOG_ENTRY", "WRITE_ADD_REFERENCE_FRAME", "WRITE_WHEEL_OFFSET",
                                 "SET_NUM_POINTS", "SET_THICKNESS_SGUI", "SYMBOL_PUSH", "SYMBOL_ADD",
                                 "ANI_", "ADD_REFERENCE_FRAME", "SET_EULER_ANGLES", "SET_CAMERA")):
                continue
            if upper.startswith("PARSFILE "):
                sub = line.split(None, 1)[1].strip().strip('"')
                if sub.lower().startswith("animator\\") or sub.lower().startswith("animator/"):
                    continue
                out.extend(_expand_par_physics_only(sub, _depth=_depth + 1))
            else:
                out.append(line)
    return out


_PAR_TEMPLATE_CACHE: dict[str, str] = {}


def _vehicle_physics_block(profile_id: str) -> str:
    """生成指定 CarSim 27-DOF 车型的纯物理 PARSFILE 内容块（进程内缓存）。"""
    if profile_id in _PAR_TEMPLATE_CACHE:
        return _PAR_TEMPLATE_CACHE[profile_id]

    lines: list[str] = []
    if profile_id == "M3A_CarSim_RefPac52":
        # 基于轻量化 RWD 独立悬架底盘 + 精确对齐 reference-rwd 几何/质量/惯量/轮胎
        lines.append("OPT_PT 2")
        # Front axle
        lines.append("iaxle 1")
        lines.extend(_expand_par_physics_only(r"Suspensions\Compliance\SuspCmp107.par"))
        lines.extend(_expand_par_physics_only(r"Suspensions\Kin_Indy\IndKin107.par"))
        # 覆盖前悬参数匹配 reference-rwd
        lines.extend([
            "L_TRACK 1680",
            "M_US 80",
            "iside 1",
            "IW 1.8",
            "iside 2",
            "IW 1.8",
        ])
        # Front tires: CarSim 原生 Pacejka 5.2 对称胎 (RRE/R0=330 mm)
        for side in (1, 2):
            lines.append(f"iside {side}")
            lines.extend(_expand_par_physics_only(r"Tires\Tire\Tire135.par"))
            lines.extend(["RRE 330", "R0 330", "P52_R0 0.330", "FZ_TIRE_COEFFICIENT 200"])
        # Rear axle
        lines.append("iaxle 2")
        lines.extend(_expand_par_physics_only(r"Suspensions\Compliance\SuspCmp108.par"))
        lines.extend(_expand_par_physics_only(r"Suspensions\Kin_Indy\IndKin108.par"))
        lines.extend([
            "L_TRACK 1680",
            "M_US 80",
            "iside 1",
            "IW 1.8",
            "iside 2",
            "IW 1.8",
        ])
        for side in (1, 2):
            lines.append(f"iside {side}")
            lines.extend(_expand_par_physics_only(r"Tires\Tire\Tire135.par"))
            lines.extend(["RRE 330", "R0 330", "P52_R0 0.330", "FZ_TIRE_COEFFICIENT 200"])
        # Sprung mass matched to reference-rwd (total 1200 kg, L=2.20 m, 50:50, h_g=0.42 m, Izz_tot=2290)
        lines.extend(_expand_par_physics_only(r"Vehicles\Sprung_Mass\SprMass104.par"))
        lines.extend([
            "iaxle 2",
            "iside 1",
            "LX_AXLE 2200",
            "LX_CG_SU 1100",
            "H_CG_SU 433.8",
            "M_SU 1040",
            "IXX_SU 460.0",
            "IYY_SU 1750.0",
            "IZZ_SU 1983.5",
            "IXZ_SU 0",
            "H_WC 330",
            "iside 2",
            "H_WC 330",
            "iaxle 1",
            "iside 1",
            "H_WC 330",
            "iside 2",
            "H_WC 330",
            "iaxle 2",
            "iside 1",
        ])
        lines.extend(_expand_par_physics_only(r"Aerodynamics\Aero_Main\Aero104.par"))
        lines.extend(["R_REAR_DRIVE_SC 1", "PMAX_SC 125"])
        lines.extend(_expand_par_physics_only(r"Powertrain\Rwd\RWD101.par"))
        lines.extend(_expand_par_physics_only(r"Brakes\4W_System\Brk4W103.par"))
        lines.extend(_expand_par_physics_only(r"Steering\System2\StrSys2104.par"))
    elif profile_id == "M3B_CarSim_BClass":
        lines.extend(_expand_par_physics_only(r"Vehicles\Assembly\Vehicle104.par"))
    elif profile_id == "M3C_CarSim_DClass":
        lines.extend(_expand_par_physics_only(r"Vehicles\Assembly\Vehicle123.par"))
    else:
        raise ValueError(f"Unknown CarSim profile_id: {profile_id!r}")

    block = "\n".join(lines)
    _PAR_TEMPLATE_CACHE[profile_id] = block
    return block


# 进程内单例 DLL 句柄（每个 worker 进程只加载一次 i_i.dll）
_DLL_INSTANCE: ctypes.CDLL | None = None


def _get_carsim_dll() -> ctypes.CDLL:
    global _DLL_INSTANCE
    if _DLL_INSTANCE is None:
        dll = ctypes.CDLL(str(CARSIM_DLL_PATH))
        dll.vs_read_configuration.argtypes = [
            ctypes.c_char_p,
            ctypes.POINTER(ctypes.c_int),
            ctypes.POINTER(ctypes.c_int),
            ctypes.POINTER(ctypes.c_double),
            ctypes.POINTER(ctypes.c_double),
            ctypes.POINTER(ctypes.c_double),
        ]
        dll.vs_integrate_io.argtypes = [
            ctypes.c_double,
            ctypes.POINTER(ctypes.c_double),
            ctypes.POINTER(ctypes.c_double),
        ]
        dll.vs_integrate_io.restype = ctypes.c_int
        dll.vs_copy_io.argtypes = [
            ctypes.POINTER(ctypes.c_double),
            ctypes.POINTER(ctypes.c_double),
        ]
        dll.vs_terminate_run.argtypes = [ctypes.c_double]
        dll.vs_error_occurred.restype = ctypes.c_int
        dll.vs_get_error_message.restype = ctypes.c_char_p
        _DLL_INSTANCE = dll
    return _DLL_INSTANCE


class CarSimSession:
    """单次 CarSim 8.02 27-DOF 步进联合仿真会话（上下文管理器，自动清理临时目录）。"""

    def __init__(
        self,
        profile_id: str,
        *,
        init_speed_kph: float,
        tstop_s: float = 28.0,
        tstep_s: float = FIXED_DT / 8.0,  # 1/960 s -> 每控制拍精确 8 个多体子步
        init_mu: float = 0.85,
    ):
        self.profile = PROFILES[profile_id]
        self.init_speed_kph = float(init_speed_kph)
        self.tstop_s = float(tstop_s)
        self.tstep_s = float(tstep_s)
        self.init_mu = float(init_mu)
        self._tmp_dir: str | None = None
        self._dll = _get_carsim_dll()
        self.t = 0.0
        self.dt_io = 0.0
        self.n_imp = 0
        self.n_exp = 0
        self.imp_buf = None
        self.exp_buf = None
        self._active = False

    def __enter__(self) -> Self:
        os.chdir(str(CARSIM_DATA_DIR))
        self._tmp_dir = tempfile.mkdtemp(prefix="cs802_v_")
        par_path = os.path.join(self._tmp_dir, "run.par")
        sim_path = os.path.join(self._tmp_dir, "simfile.sim")

        p = self.profile
        mu_cs = self.init_mu * p.mu_input_scale
        veh_block = _vehicle_physics_block(p.profile_id)

        imp_lines = [
            "IMP_MYBK_L1 Replace 0.0 1",
            "IMP_MYBK_R1 Replace 0.0 1",
            "IMP_MYBK_L2 Replace 0.0 1",
            "IMP_MYBK_R2 Replace 0.0 1",
            "IMP_MYUSM_L1 Replace 0.0 1",
            "IMP_MYUSM_R1 Replace 0.0 1",
            "IMP_MYUSM_L2 Replace 0.0 1",
            "IMP_MYUSM_R2 Replace 0.0 1",
            "IMP_STEER_SW Replace 0.0 1",
            f"IMP_MUX_L1 Replace {mu_cs:.6f} 1",
            f"IMP_MUX_R1 Replace {mu_cs:.6f} 1",
            f"IMP_MUX_L2 Replace {mu_cs:.6f} 1",
            f"IMP_MUX_R2 Replace {mu_cs:.6f} 1",
            f"IMP_MUY_L1 Replace {mu_cs:.6f} 1",
            f"IMP_MUY_R1 Replace {mu_cs:.6f} 1",
            f"IMP_MUY_L2 Replace {mu_cs:.6f} 1",
            f"IMP_MUY_R2 Replace {mu_cs:.6f} 1",
            "IMP_FX_EXT_1 Replace 0.0 1",
            "IMP_FZ_EXT_1 Replace 0.0 1",
        ]
        exp_lines = [f"EXP_{ch}" for ch in EXPORT_CHANNELS]

        road_xy = "\n".join(_expand_par_physics_only(r"Roads\Center_XY\RoadXY101.par"))
        road_mu = "\n".join(_expand_par_physics_only(r"Roads\Friction\RdFric101.par"))

        extra_m3a = (
            [
                "A_CAMBER(1,1) 0", "A_CAMBER(1,2) 0", "A_CAMBER(2,1) 0", "A_CAMBER(2,2) 0",
                "A_TOE(1,1) 0", "A_TOE(1,2) 0", "A_TOE(2,1) 0", "A_TOE(2,2) 0",
            ]
            if p.profile_id == "M3A_CarSim_RefPac52"
            else []
        )

        par_text = "\n".join([
            "PARSFILE",
            "PRODUCT_NAME CarSim",
            "OPT_ALL_WRITE 0",
            "OPT_WRITE 0",
            "OPT_PAUSE 0",
            "OPT_STOP 0",
            "OPT_INT_METHOD 2",
            "OPT_IO_UPDATE 0",  # 使 vs_integrate_io 步长精确等于 TSTEP
            "TSTART 0",
            f"TSTOP {self.tstop_s:.4f}",
            f"TSTEP {self.tstep_s:.12f}",
            "IPRINT 10",
            veh_block,
            *extra_m3a,
            road_xy,
            road_mu,
            # 关闭内部 ABS、速度控制器、预瞄驾驶员模型，纯方向盘转角输入 + 空挡滑行
            "OPT_ABS_CTRL(1) 0",
            "OPT_ABS_CTRL(2) 0",
            "OPT_ABS_CTRL(3) 0",
            "OPT_ABS_CTRL(4) 0",
            "OPT_SC 0",
            "OPT_DRIVER_MODEL 0",
            "OPT_STEER 0",
            "OPT_CLUTCH_MODE 0",
            "OPT_GEAR_MODE 0",
            "GEAR_INIT 0",
            f"SPEED {self.init_speed_kph:.6f}",
            # 外部重力参考点 1 设于质心处（用于 E1 下坡重力精确加载）
            f"X_RP(1) {-p.lx_cg_mm:.3f}",
            "Y_RP(1) 0.0",
            f"Z_RP(1) {p.h_cg_su_mm:.3f}",
            *imp_lines,
            *exp_lines,
            "END",
            "",
        ])
        with open(par_path, "w", encoding="ascii") as f:
            f.write(par_text)

        sim_text = (
            "SIMFILE\n"
            f"PROGDIR {CARSIM_PROG_DIR}\\\n"
            f"DATADIR {CARSIM_DATA_DIR}\\\n"
            f"INPUT {par_path}\n"
            f"ECHO {os.path.join(self._tmp_dir, 'echo.par')}\n"
            f"FINAL {os.path.join(self._tmp_dir, 'end.par')}\n"
            f"LOGFILE {os.path.join(self._tmp_dir, 'log.txt')}\n"
            "END\n"
        )
        with open(sim_path, "w", encoding="ascii") as f:
            f.write(sim_text)

        n_imp = ctypes.c_int(0)
        n_exp = ctypes.c_int(0)
        tstart = ctypes.c_double(0.0)
        tstop = ctypes.c_double(0.0)
        tstep = ctypes.c_double(0.0)

        self._dll.vs_read_configuration(
            sim_path.encode("ascii"),
            ctypes.byref(n_imp),
            ctypes.byref(n_exp),
            ctypes.byref(tstart),
            ctypes.byref(tstop),
            ctypes.byref(tstep),
        )
        if self._dll.vs_error_occurred():
            msg = self._dll.vs_get_error_message()
            raise RuntimeError(f"CarSim init error: {msg.decode('latin-1', errors='replace') if msg else 'unknown'}")
        if n_imp.value != len(IMPORT_CHANNELS) or n_exp.value != len(EXPORT_CHANNELS):
            raise RuntimeError(
                f"CarSim IO count mismatch: got ({n_imp.value}, {n_exp.value}), "
                f"expected ({len(IMPORT_CHANNELS)}, {len(EXPORT_CHANNELS)})"
            )
        self.n_imp = n_imp.value
        self.n_exp = n_exp.value
        self.t = float(tstart.value)
        self.dt_io = float(tstep.value)
        self.imp_buf = (ctypes.c_double * self.n_imp)()
        self.exp_buf = (ctypes.c_double * self.n_exp)()
        # 初始化摩擦系数导入
        for k in ("IMP_MUX_L1", "IMP_MUX_R1", "IMP_MUX_L2", "IMP_MUX_R2",
                  "IMP_MUY_L1", "IMP_MUY_R1", "IMP_MUY_L2", "IMP_MUY_R2"):
            self.imp_buf[IMP_IDX[k]] = mu_cs
        self._dll.vs_copy_io(self.imp_buf, self.exp_buf)
        self._active = True
        return self

    def step_substeps(self, n_substeps: int) -> int:
        """推进指定个 CarSim 内部步长，并累计加速度均值以防混叠。"""
        status = 0
        ax_sum = 0.0
        ay_sum = 0.0
        count = 0
        for _ in range(n_substeps):
            self.t += self.dt_io
            status = int(self._dll.vs_integrate_io(self.t, self.imp_buf, self.exp_buf))
            ax_sum += float(self.exp_buf[EXP_IDX["Ax"]]) * G
            ay_sum += float(self.exp_buf[EXP_IDX["Ay"]]) * G
            count += 1
            if status != 0:
                break
        self.last_ax_mean = ax_sum / max(count, 1)
        self.last_ay_mean = ay_sum / max(count, 1)
        return status

    def read_state(self) -> dict[str, float | tuple[float, float, float, float]]:
        """将当前 CarSim 导出缓冲转换为标准 SI + ISO 8855 物理量。"""
        e = self.exp_buf
        u = float(e[EXP_IDX["Vx"]]) / 3.6
        v = float(e[EXP_IDX["Vy"]]) / 3.6
        r = math.radians(float(e[EXP_IDX["AVz"]]))
        spd = math.hypot(u, v)
        beta_rad = math.atan2(v, max(abs(u), 1.0)) if spd > 1.0 else 0.0
        ax = float(e[EXP_IDX["Ax"]]) * G
        ay = float(e[EXP_IDX["Ay"]]) * G
        rpm_to_radps = 2.0 * math.pi / 60.0
        omegas = (
            float(e[EXP_IDX["AVy_L1"]]) * rpm_to_radps,
            float(e[EXP_IDX["AVy_R1"]]) * rpm_to_radps,
            float(e[EXP_IDX["AVy_L2"]]) * rpm_to_radps,
            float(e[EXP_IDX["AVy_R2"]]) * rpm_to_radps,
        )
        steers = (
            math.radians(float(e[EXP_IDX["Steer_L1"]])),
            math.radians(float(e[EXP_IDX["Steer_R1"]])),
            0.0,
            0.0,
        )
        fxs = (
            float(e[EXP_IDX["Fx_L1"]]),
            float(e[EXP_IDX["Fx_R1"]]),
            float(e[EXP_IDX["Fx_L2"]]),
            float(e[EXP_IDX["Fx_R2"]]),
        )
        fys = (
            float(e[EXP_IDX["Fy_L1"]]),
            float(e[EXP_IDX["Fy_R1"]]),
            float(e[EXP_IDX["Fy_L2"]]),
            float(e[EXP_IDX["Fy_R2"]]),
        )
        fzs = (
            max(0.0, float(e[EXP_IDX["Fz_L1"]])),
            max(0.0, float(e[EXP_IDX["Fz_R1"]])),
            max(0.0, float(e[EXP_IDX["Fz_L2"]])),
            max(0.0, float(e[EXP_IDX["Fz_R2"]])),
        )
        kappas = (
            max(-1.0, min(1.0, float(e[EXP_IDX["Kappa_L1"]]))),
            max(-1.0, min(1.0, float(e[EXP_IDX["Kappa_R1"]]))),
            max(-1.0, min(1.0, float(e[EXP_IDX["Kappa_L2"]]))),
            max(-1.0, min(1.0, float(e[EXP_IDX["Kappa_R2"]]))),
        )
        return {
            "u": u,
            "v": v,
            "speed": spd,
            "r": r,
            "beta_rad": beta_rad,
            "beta_deg": math.degrees(beta_rad),
            "ax": ax,
            "ay": ay,
            "roll_deg": float(e[EXP_IDX["Roll"]]),
            "pitch_deg": float(e[EXP_IDX["Pitch"]]),
            "yaw_deg": float(e[EXP_IDX["Yaw"]]),
            "x_m": float(e[EXP_IDX["XCG_TM"]]),
            "y_m": float(e[EXP_IDX["YCG_TM"]]),
            "delta_rad": 0.5 * (steers[0] + steers[1]),
            "steers": steers,
            "omegas": omegas,
            "fxs": fxs,
            "fys": fys,
            "fzs": fzs,
            "kappas": kappas,
        }

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        if self._active:
            try:
                self._dll.vs_terminate_run(self.t)
            except (OSError, ValueError, ctypes.ArgumentError) as exc:
                sys.stderr.write(f"CarSim terminate warning: {exc}\n")
            self._active = False
        if self._tmp_dir and os.path.isdir(self._tmp_dir):
            shutil.rmtree(self._tmp_dir, ignore_errors=True)


def _onset_digest_from_state(st: dict) -> str:
    payload = {
        "u": round(float(st["u"]), 6),
        "v": round(float(st["v"]), 6),
        "r": round(float(st["r"]), 6),
        "delta": round(float(st["delta_rad"]), 6),
        "roll": round(float(st["roll_deg"]), 5),
        "pitch": round(float(st["pitch_deg"]), 5),
        "omegas": [round(float(w), 5) for w in st["omegas"]],
        "fzs": [round(float(z), 3) for z in st["fzs"]],
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def run_carsim_cornering_braking_job(job: dict) -> dict:
    """在真实 CarSim 8.02 27-DOF 多体求解器上执行单次弯道制动闭环联合仿真。

    与 `course_p4d_deep_eval.py` 中的 `run_m1_job` / `run_m2_job` 严格同口径：
    - 支持五策略：`A / B / C / D_v3 / D_v4`
    - 支持三档反馈：`truth / blind / observer`（含车规级噪声/零偏/延迟/±10% 制动误差 + Dugoff 失配）
    - 支持四类极端工况：E1 下坡（10%/12%）、E2 附着骤降、E3 外/内侧对开、E4 急打避险
    - 支持执行器一阶滞后 `tau_b_ms` 与离散纯延时 `delay_ticks`
    - 支持多车型：`M3A_CarSim_RefPac52`、`M3B_CarSim_BClass`、`M3C_CarSim_DClass`
    """
    profile_id = str(job.get("profile_id", "M3A_CarSim_RefPac52"))
    profile = PROFILES[profile_id]
    speed_kph = float(job["speed_kph"])
    radius_m = float(job["radius_m"])
    mu_init = float(job["mu_init"])
    brake_demand = float(job["brake_demand"])
    strategy = str(job["strategy"])
    fb_source = str(job.get("feedback_source", "truth"))
    mu_awareness = str(job.get("mu_awareness", "aware" if fb_source == "truth" else "blind"))
    downhill_grade_pct = float(job.get("downhill_grade_pct", 0.0))
    mu_drop_to = job.get("mu_drop_to")
    mu_drop_delay_s = float(job.get("mu_drop_delay_s", 0.15))
    split_outer_mu = job.get("split_outer_mu")
    split_inner_mu = job.get("split_inner_mu")
    steer_ramp_delta_deg = float(job.get("steer_ramp_delta_deg", 0.0))
    steer_ramp_duration_s = float(job.get("steer_ramp_duration_s", 0.25))
    blind_mu = float(job.get("blind_mu", mu_init))
    tau_b_ms = job.get("tau_b_ms")
    delay_ticks = int(job.get("delay_ticks", 0))
    sensor_seed = int(job.get("sensor_seed", 42))
    record_ts = bool(job.get("record_ts", False))

    tau_b = (float(tau_b_ms) / 1000.0) if tau_b_ms is not None else 0.025
    nom_cfg_base = build_nominal_config(profile, mu_init, tau_b_s=tau_b)
    f_cap = wheel_brake_capacities(nom_cfg_base)
    t_tot = profile.brake_torque_total_nm
    fs = profile.front_brake_share
    t_max = np.array([0.5 * t_tot * fs, 0.5 * t_tot * fs, 0.5 * t_tot * (1.0 - fs), 0.5 * t_tot * (1.0 - fs)], dtype=float)

    params: ControllerParams = (
        replace(V4_CONTROLLER_PARAMS, ellipse_anisotropy_override=profile.tire_anisotropy_ratio)
        if strategy == "D_v4"
        else DEFAULT_CONTROLLER_PARAMS
    )

    grade_rad = math.atan(downhill_grade_pct / 100.0) if downhill_grade_pct > 0.0 else 0.0
    fx_grade = profile.total_mass_kg * G * math.sin(grade_rad)
    fz_grade = profile.total_mass_kg * G * (1.0 - math.cos(grade_rad))

    u_target = speed_kph / 3.6
    r_target = -u_target / radius_m  # ISO 右转：r < 0, delta < 0
    entry_duration_s = 3.5
    max_brake_s = 22.0 if fb_source == "observer" else 16.0
    substeps_per_ctrl = 8  # TSTEP = FIXED_DT / 8 -> 每 120 Hz 控制拍精确 8 步

    mu_scale = profile.mu_input_scale

    with CarSimSession(
        profile_id,
        init_speed_kph=speed_kph,
        tstop_s=entry_duration_s + max_brake_s + 2.0,
        tstep_s=FIXED_DT / substeps_per_ctrl,
        init_mu=mu_init,
    ) as cs:
        imp = cs.imp_buf

        # -------------------------------------------------------------------
        # 阶段 1：稳态右转定圆入弯（同工况所有策略完全一致，保证制动起点 SHA-256 逐位一致）
        # -------------------------------------------------------------------
        steer_ratio_nom = 16.5  # 方向盘/前轮标称传动比，用于前馈与 E4 避险转角换算
        sw_cmd_deg = -math.degrees(profile.wheelbase_m / radius_m) * steer_ratio_nom
        r_int_entry = 0.0
        v_int_entry = 0.0
        n_entry = round(entry_duration_s / FIXED_DT)
        entry_steady_ok = True
        for k in range(n_entry):
            st = cs.read_state()
            u_err = u_target - float(st["u"])
            v_int_entry = max(-15.0, min(15.0, v_int_entry + u_err * FIXED_DT))
            t_drv = max(0.0, min(2200.0, 350.0 * u_err + 420.0 * v_int_entry + 80.0))

            r_err = r_target - float(st["r"])
            r_int_entry = max(-2.0, min(2.0, r_int_entry + r_err * FIXED_DT))
            # 软斜坡入弯（前 0.8 s）后平滑闭环锁定稳态横摆率
            ramp = min(1.0, (k + 1) / (0.8 / FIXED_DT))
            sw_ff_deg = -math.degrees(profile.wheelbase_m / radius_m) * steer_ratio_nom * ramp
            sw_cmd_deg = max(-420.0, min(-2.0, sw_ff_deg + 180.0 * r_err + 320.0 * r_int_entry))

            # 写入导入：驱动转矩 + 方向盘转角 + 零制动
            imp[IMP_IDX["IMP_MYBK_L1"]] = 0.0
            imp[IMP_IDX["IMP_MYBK_R1"]] = 0.0
            imp[IMP_IDX["IMP_MYBK_L2"]] = 0.0
            imp[IMP_IDX["IMP_MYBK_R2"]] = 0.0
            if profile.drive_layout == "RWD":
                imp[IMP_IDX["IMP_MYUSM_L1"]] = 0.0
                imp[IMP_IDX["IMP_MYUSM_R1"]] = 0.0
                imp[IMP_IDX["IMP_MYUSM_L2"]] = 0.5 * t_drv
                imp[IMP_IDX["IMP_MYUSM_R2"]] = 0.5 * t_drv
            else:
                imp[IMP_IDX["IMP_MYUSM_L1"]] = 0.5 * t_drv
                imp[IMP_IDX["IMP_MYUSM_R1"]] = 0.5 * t_drv
                imp[IMP_IDX["IMP_MYUSM_L2"]] = 0.0
                imp[IMP_IDX["IMP_MYUSM_R2"]] = 0.0
            imp[IMP_IDX["IMP_STEER_SW"]] = sw_cmd_deg
            imp[IMP_IDX["IMP_FX_EXT_1"]] = 0.0
            imp[IMP_IDX["IMP_FZ_EXT_1"]] = 0.0

            if cs.step_substeps(substeps_per_ctrl) != 0:
                entry_steady_ok = False
                break

        st0 = cs.read_state()
        onset_sha = _onset_digest_from_state(st0)
        onset_speed_mps = float(st0["speed"])
        onset_r_radps = float(st0["r"])
        onset_ay_mps2 = float(st0["ay"])
        sw_ss_deg = sw_cmd_deg
        wheel_ss_deg = math.degrees(float(st0["delta_rad"]))
        eff_steer_ratio = abs(sw_ss_deg / wheel_ss_deg) if abs(wheel_ss_deg) > 0.2 else steer_ratio_nom

        # 判断入弯是否失控/不可达（例如极限附着下超速无法维持弯道）
        if (not entry_steady_ok) or abs(onset_speed_mps - u_target) > 2.5 or abs(float(st0["beta_deg"])) > 10.0:
            return {
                "matrix": job.get("matrix", "custom"),
                "model": profile_id,
                "case_id": job["case_id"],
                "category": job.get("category", "general"),
                "strategy": strategy,
                "feedback_source": fb_source,
                "tier_id": job.get("tier_id", "default"),
                "tau_b_ms": float(tau_b * 1000.0),
                "delay_ms": float(job.get("delay_ms", 0.0)),
                "reason": "steady_state_not_reached",
                "onset_sha256": onset_sha,
                "onset_speed_mps": round(onset_speed_mps, 3),
                "physical_instability": False,
                "stopping_m": None,
                "valid_peak_beta_deg": abs(float(st0["beta_deg"])),
                "yaw_rmse_radps": 0.0,
                "torque_rate_rms_nm_s": 0.0,
                "abs_dyc_conflict_wheels_mean": 0.0,
                "abs_dyc_conflict_duration_s": 0.0,
                "peak_roll_deg": abs(float(st0["roll_deg"])),
                "peak_pitch_deg": abs(float(st0["pitch_deg"])),
                "min_fz_N": float(min(st0["fzs"])),
                "step_compute_us": 0.0,
            }

        # -------------------------------------------------------------------
        # 阶段 2：正式弯道制动闭环联合仿真（切断驱动转矩，启动选定控制器 + 观测器）
        # -------------------------------------------------------------------
        for k in ("IMP_MYUSM_L1", "IMP_MYUSM_R1", "IMP_MYUSM_L2", "IMP_MYUSM_R2"):
            imp[IMP_IDX[k]] = 0.0

        abs_lim = ABSSlipLimiter(params)
        yaw_int = 0.0
        prev_beta = float(st0["beta_rad"])
        pressures = np.zeros(4, dtype=float)
        p_cmd_prev = (0.0, 0.0, 0.0, 0.0)
        delay_buf: deque[tuple[float, float, float, float]] = deque([(0.0, 0.0, 0.0, 0.0)] * max(0, delay_ticks))

        use_obs = fb_source == "observer"
        obs_nom = replace(build_nominal_config(profile, blind_mu, tau_b_s=tau_b), tire_model="isotropic_circle")
        sensor_model = AutomotiveSensorModel(obs_nom, AutomotiveSensorConfig(enabled=True), seed=sensor_seed) if use_obs else None
        estimator = LabStateEstimator(obs_nom, LabEstimatorParams(mu_init=blind_mu)) if use_obs else None
        if use_obs:
            om0 = tuple(float(w) for w in st0["omegas"])
            sensor_model.reset(om0)
            estimator.reset(
                u0_mps=float(st0["u"]),
                v0_mps=float(st0["v"]),
                r0_radps=float(st0["r"]),
                mu_init=blind_mu,
                initial_omegas=om0,
            )

        dist = 0.0
        t_b = 0.0
        prev_x = float(st0["x_m"])
        prev_y = float(st0["y_m"])
        valid_betas: list[float] = []
        yaw_errs: list[float] = []
        p_cmd_hist: list[tuple[float, float, float, float]] = []
        conflict_list: list[int] = []
        step_times_s: list[float] = []
        ts_rows: list[dict] = []
        peak_roll = abs(float(st0["roll_deg"]))
        peak_pitch = abs(float(st0["pitch_deg"]))
        min_fz = float(min(st0["fzs"]))
        reason = "time_limit"
        ax_sens = float(st0["ax"])
        ay_sens = float(st0["ay"])

        n_brake_steps = round(max_brake_s / FIXED_DT)
        for step_idx in range(n_brake_steps):
            st = cs.read_state()
            u = float(st["u"])
            v = float(st["v"])
            spd = float(st["speed"])
            r = float(st["r"])
            beta_rad = float(st["beta_rad"])
            float(st["beta_deg"])
            ax = float(st["ax"])
            ay = float(st["ay"])
            omegas = st["omegas"]
            steers = st["steers"]
            fzs = st["fzs"]
            fys = st["fys"]
            kappas = st["kappas"]

            if spd <= 0.15 or u <= 0.10:
                reason = "stopped"
                break

            # 动态路面附着（E2 附着骤降 / E3 对开路面）
            if mu_drop_to is not None and t_b >= mu_drop_delay_s:
                mu_plant_4 = (float(mu_drop_to),) * 4
            elif split_outer_mu is not None and split_inner_mu is not None:
                # 右转：FL(L1), RL(L2) 为外侧轮；FR(R1), RR(R2) 为内侧轮
                mu_plant_4 = (float(split_outer_mu), float(split_inner_mu),
                              float(split_outer_mu), float(split_inner_mu))
            else:
                mu_plant_4 = (mu_init,) * 4

            imp[IMP_IDX["IMP_MUX_L1"]] = mu_plant_4[0] * mu_scale
            imp[IMP_IDX["IMP_MUX_R1"]] = mu_plant_4[1] * mu_scale
            imp[IMP_IDX["IMP_MUX_L2"]] = mu_plant_4[2] * mu_scale
            imp[IMP_IDX["IMP_MUX_R2"]] = mu_plant_4[3] * mu_scale
            imp[IMP_IDX["IMP_MUY_L1"]] = mu_plant_4[0] * mu_scale
            imp[IMP_IDX["IMP_MUY_R1"]] = mu_plant_4[1] * mu_scale
            imp[IMP_IDX["IMP_MUY_L2"]] = mu_plant_4[2] * mu_scale
            imp[IMP_IDX["IMP_MUY_R2"]] = mu_plant_4[3] * mu_scale

            # 下坡重力载荷（E1）
            imp[IMP_IDX["IMP_FX_EXT_1"]] = fx_grade
            imp[IMP_IDX["IMP_FZ_EXT_1"]] = fz_grade

            # 转向角（定方向盘保持或 E4 急打避险斜坡，按实测传动比换算至前轮等价转角）
            if abs(steer_ramp_delta_deg) > 1e-6:
                frac = min(1.0, max(0.0, t_b / max(steer_ramp_duration_s, 1e-3)))
                sw_now_deg = max(-540.0, min(540.0, sw_ss_deg - steer_ramp_delta_deg * eff_steer_ratio * frac))
            else:
                sw_now_deg = sw_ss_deg
            imp[IMP_IDX["IMP_STEER_SW"]] = sw_now_deg
            delta_now_rad = float(st["delta_rad"])

            # 构建控制器输入包（严格隔离 observer vs blind vs truth）
            est_mu_for_ts = (blind_mu,) * 4
            if use_obs:
                meas = sensor_model.sample_raw(
                    ax_true_iso=ax_sens,
                    ay_true_iso=ay_sens,
                    yaw_rate_true_iso=r,
                    delta_true_iso_rad=delta_now_rad,
                    wheel_steer_true_iso_rad=steers,
                    wheel_omega_true=omegas,
                    brake_cmd_pressures=p_cmd_prev,
                    dt=FIXED_DT,
                )
                est = estimator.step(meas, FIXED_DT)
                est_mu_for_ts = est.mu_wheels
                inp = ControllerInput(
                    feedback_source="observer",
                    uses_ideal_tire_force_truth=False,
                    u_mps=est.u_mps,
                    v_mps=est.v_mps,
                    speed_mps=est.speed_mps,
                    r_radps=est.r_radps,
                    beta_rad=est.beta_rad,
                    ax_mps2=est.ax_mps2,
                    ay_mps2=est.ay_mps2,
                    delta_rad=est.delta_rad,
                    mu_est=est.mu_mean,
                    wheel_omega=est.wheel_omega_radps,
                    wheel_kappa=est.wheel_kappa,
                    wheel_fz=est.wheel_fz_N,
                    wheel_fy=est.wheel_fy_N,
                    wheel_steer_rad=est.wheel_steer_rad,
                    wheel_mu=est.mu_wheels,
                )
                nom_now = replace(nom_cfg_base, road_friction=est.mu_mean)
            else:
                if fb_source == "truth" and mu_awareness == "aware":
                    mu_ctrl_4 = mu_plant_4
                    mu_ctrl_s = float(np.mean(mu_plant_4))
                else:
                    mu_ctrl_4 = (blind_mu,) * 4
                    mu_ctrl_s = blind_mu
                est_mu_for_ts = mu_ctrl_4
                inp = ControllerInput(
                    feedback_source=fb_source,
                    uses_ideal_tire_force_truth=(fb_source in ("truth", "blind")),
                    u_mps=u,
                    v_mps=v,
                    speed_mps=spd,
                    r_radps=r,
                    beta_rad=beta_rad,
                    ax_mps2=ax,
                    ay_mps2=ay,
                    delta_rad=delta_now_rad,
                    mu_est=mu_ctrl_s,
                    wheel_omega=omegas,
                    wheel_kappa=kappas,
                    wheel_fz=fzs,
                    wheel_fy=fys,
                    wheel_steer_rad=steers,
                    wheel_mu=mu_ctrl_4 if strategy == "D_v4" else (mu_ctrl_s,) * 4,
                )
                nom_now = replace(nom_cfg_base, road_friction=mu_ctrl_s)

            # 执行冻结控制律
            t0_c = perf_counter()
            conflict_w = 0
            if strategy == "A":
                p_cmd = (brake_demand,) * 4
            elif strategy == "B":
                u_abs, _, _ = abs_lim.step(inp.wheel_kappa, inp.speed_mps, inp.mu_est, FIXED_DT)
                p_cmd = tuple(min(brake_demand, float(u_abs[i])) for i in range(4))
            else:
                r_ref, _, _ = compute_2dof_reference(inp, nom_now, params)
                mz_des, yaw_err, _, yaw_int = compute_dyc_desired_moment(
                    inp, r_ref, yaw_int, prev_beta, FIXED_DT, params
                )
                prev_beta = inp.beta_rad
                abs_mu = inp.wheel_mu if (strategy == "D_v4" and inp.wheel_mu is not None) else inp.mu_est
                u_abs, _, _ = abs_lim.step(inp.wheel_kappa, inp.speed_mps, abs_mu, FIXED_DT)
                arms = wheel_yaw_lever_arms_iso(nom_now, inp.wheel_steer_rad)
                if strategy == "C":
                    alloc = allocate_non_coordinated_c(brake_demand, mz_des, f_cap, arms, u_abs)
                else:
                    alloc = allocate_coordinated_d(
                        brake_demand, mz_des, inp, nom_now, f_cap, arms, u_abs, params, yaw_err_radps=yaw_err
                    )
                p_cmd = alloc["pressures"]
                conflict_w = int(alloc.get("conflict_wheels", 0))
            step_times_s.append(perf_counter() - t0_c)
            conflict_list.append(conflict_w)

            # 纯延时 FIFO + 一阶建压滞后
            if delay_ticks > 0:
                delay_buf.append(p_cmd)
                p_delayed = delay_buf.popleft()
            else:
                p_delayed = p_cmd
            p_cmd_prev = p_delayed
            p_cmd_hist.append(p_delayed)

            alpha_b = 1.0 - math.exp(-FIXED_DT / tau_b) if tau_b > 1e-6 else 1.0
            pressures = pressures + alpha_b * (np.asarray(p_delayed, dtype=float) - pressures)
            torques = pressures * t_max

            # 极低轮速干摩擦平稳过渡（防止 CarSim 导入恒定力矩引起车轮倒转）
            for wi, imp_key in enumerate(("IMP_MYBK_L1", "IMP_MYBK_R1", "IMP_MYBK_L2", "IMP_MYBK_R2")):
                om_i = float(omegas[wi])
                if om_i <= 0.0:
                    imp[IMP_IDX[imp_key]] = 0.0
                elif om_i < 0.8:
                    imp[IMP_IDX[imp_key]] = float(torques[wi]) * (om_i / 0.8)
                else:
                    imp[IMP_IDX[imp_key]] = float(torques[wi])

            # 推进 CarSim 27-DOF 多体求解器 1 控制拍（8 × 1/960 s）
            st_code = cs.step_substeps(substeps_per_ctrl)
            ax_sens = cs.last_ax_mean
            ay_sens = cs.last_ay_mean
            t_b += FIXED_DT

            st_after = cs.read_state()
            cur_x = float(st_after["x_m"])
            cur_y = float(st_after["y_m"])
            dist += math.hypot(cur_x - prev_x, cur_y - prev_y)
            prev_x, prev_y = cur_x, cur_y

            peak_roll = max(peak_roll, abs(float(st_after["roll_deg"])))
            peak_pitch = max(peak_pitch, abs(float(st_after["pitch_deg"])))
            min_fz = min(min_fz, float(min(st_after["fzs"])))

            spd_now = float(st_after["speed"])
            beta_deg_now = float(st_after["beta_deg"])
            r_now = float(st_after["r"])

            if record_ts and step_idx % 3 == 0:
                ts_rows.append({
                    "t": round(t_b, 4),
                    "speed_mps": round(spd_now, 3),
                    "beta_deg": round(beta_deg_now, 3),
                    "yaw_rate_radps": round(r_now, 4),
                    "roll_deg": round(float(st_after["roll_deg"]), 3),
                    "pitch_deg": round(float(st_after["pitch_deg"]), 3),
                    "mu_fl": round(float(est_mu_for_ts[0]), 4),
                    "mu_fr": round(float(est_mu_for_ts[1]), 4),
                    "mu_rl": round(float(est_mu_for_ts[2]), 4),
                    "mu_rr": round(float(est_mu_for_ts[3]), 4),
                })

            if spd_now >= 2.0:
                valid_betas.append(abs(beta_deg_now))
                mu_mean_true = float(np.mean(mu_plant_4))
                eval_inp = ControllerInput(
                    feedback_source="truth",
                    uses_ideal_tire_force_truth=True,
                    u_mps=float(st_after["u"]),
                    v_mps=float(st_after["v"]),
                    speed_mps=spd_now,
                    r_radps=r_now,
                    beta_rad=float(st_after["beta_rad"]),
                    ax_mps2=float(st_after["ax"]),
                    ay_mps2=float(st_after["ay"]),
                    delta_rad=delta_now_rad,
                    mu_est=mu_mean_true,
                    wheel_omega=st_after["omegas"],
                    wheel_kappa=st_after["kappas"],
                    wheel_fz=st_after["fzs"],
                    wheel_fy=st_after["fys"],
                    wheel_steer_rad=st_after["steers"],
                )
                r_ref_eval, _, _ = compute_2dof_reference(
                    eval_inp, replace(nom_cfg_base, road_friction=mu_mean_true), DEFAULT_CONTROLLER_PARAMS
                )
                yaw_errs.append(abs(r_now - r_ref_eval))

            if st_code != 0:
                if spd_now <= 0.35:
                    reason = "stopped"
                else:
                    reason = "solver_stopped"
                break

        p_eff = np.asarray(p_cmd_hist[delay_ticks:], dtype=float)
        if len(p_eff) >= 2:
            dt_arr = np.diff(p_eff * t_max, axis=0) / FIXED_DT
            torque_rate_rms = float(np.sqrt(np.mean(dt_arr ** 2)))
        else:
            torque_rate_rms = 0.0

        peak_b = max(valid_betas) if valid_betas else 0.0
        res = {
            "matrix": job.get("matrix", "custom"),
            "model": profile_id,
            "case_id": job["case_id"],
            "category": job.get("category", "general"),
            "strategy": strategy,
            "feedback_source": fb_source,
            "tier_id": job.get("tier_id", "default"),
            "tau_b_ms": float(tau_b * 1000.0),
            "delay_ms": float(job.get("delay_ms", 0.0)),
            "sensor_seed": sensor_seed,
            "reason": reason,
            "onset_sha256": onset_sha,
            "onset_speed_mps": round(onset_speed_mps, 3),
            "onset_r_radps": round(onset_r_radps, 4),
            "onset_ay_mps2": round(onset_ay_mps2, 3),
            "physical_instability": bool(peak_b >= 15.0),
            "stopping_m": round(dist, 4) if reason == "stopped" else None,
            "valid_peak_beta_deg": round(peak_b, 4),
            "yaw_rmse_radps": round(math.sqrt(sum(e * e for e in yaw_errs) / len(yaw_errs)), 6) if yaw_errs else 0.0,
            "torque_rate_rms_nm_s": round(torque_rate_rms, 2),
            "abs_dyc_conflict_wheels_mean": round(float(np.mean(conflict_list)), 4) if conflict_list else 0.0,
            "abs_dyc_conflict_duration_s": round(sum(1 for c in conflict_list if c > 0) * FIXED_DT, 4),
            "peak_roll_deg": round(peak_roll, 3),
            "peak_pitch_deg": round(peak_pitch, 3),
            "min_fz_N": round(min_fz, 1),
            "step_compute_us": round(float(np.mean(step_times_s) * 1e6), 2) if step_times_s else 0.0,
        }
        if record_ts:
            res["timeseries"] = ts_rows
        return res
