"""游戏与实验室交接同一份工程车辆；文件保存完整参考配置。"""

import json
import os
import re
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from tempfile import mkstemp

from driving_systems.profile import ChassisConfig, VehicleDrivingSystemProfile
from paths import user_data
from vehicle_config import VehicleConfig
from vehicle_designs import vehicle_design
from vehicle_parameters import config_from_document
from workshop import validate_receipt

VALID_CONTROLLER_MODES = ("stock_esc", "coord_abs_dyc")
VALID_CONTROLLER_VERSIONS = ("v3.0", "v4.0")
VALID_CONTROLLER_FEEDBACKS = ("truth", "sensor_ekf", "observer")


def validate_controller_profile(profile):
    """校验底盘控制器方案；None 表示默认原厂 ESC，保持旧版 vehicle.json 向后兼容。"""
    if profile is None:
        return None
    if not isinstance(profile, dict):
        raise TypeError("底盘控制器方案须为对象")
    mode = profile.get("mode", "stock_esc")
    if mode not in VALID_CONTROLLER_MODES:
        raise ValueError(f"未知底盘控制器模式：{mode!r}")
    if mode == "stock_esc":
        return {"mode": "stock_esc"}
    version = profile.get("version", "v4.0")
    feedback = profile.get("feedback", "truth")
    if version not in VALID_CONTROLLER_VERSIONS:
        raise ValueError(f"未知底盘控制器版本：{version!r}")
    if feedback not in VALID_CONTROLLER_FEEDBACKS:
        raise ValueError(f"未知底盘控制器反馈源：{feedback!r}")
    return {"mode": "coord_abs_dyc", "version": version, "feedback": feedback}


def workspace_vehicle_path():
    return user_data()/"design-loop"/"vehicle.json"


@dataclass(frozen=True)
class WorkspaceVehicle:
    design_id: str
    config: VehicleConfig
    parameter_metadata: dict | None = None
    report_path: str | None = None
    workshop_result: dict | None = None
    scheme_id: str | None = None
    controller_profile: dict | None = None

    driving_system: dict | None = None

    def __post_init__(self):
        legacy = validate_controller_profile(self.controller_profile)
        if self.driving_system is None:
            profile = VehicleDrivingSystemProfile.from_legacy(self.config, legacy)
        else:
            profile = VehicleDrivingSystemProfile.from_dict(self.driving_system)
            if legacy is not None and legacy != profile.chassis.controller_profile():
                # 实验台通过 dataclasses.replace 写入旧底盘字段。
                chassis = replace(ChassisConfig(), **legacy,
                                  abs_enabled=profile.chassis.abs_enabled,
                                  tcs_enabled=profile.chassis.tcs_enabled,
                                  esc_enabled=profile.chassis.esc_enabled)
                profile = replace(profile, preset_name="lab_custom", chassis=chassis)
        object.__setattr__(self, "driving_system", profile.to_dict())
        object.__setattr__(self, "controller_profile", profile.chassis.controller_profile())

    @property
    def driving_profile(self):
        return VehicleDrivingSystemProfile.from_dict(self.driving_system)

    def with_driving_system(self, profile):
        chassis = profile.chassis
        config = replace(
            self.config,
            braking=replace(self.config.braking, abs_enabled=chassis.abs_enabled),
            traction=replace(self.config.traction, tcs_enabled=chassis.tcs_enabled),
            stability=replace(self.config.stability, esc_enabled=chassis.esc_enabled),
        )
        config_changed = config != self.config
        return replace(self, config=config, driving_system=profile.to_dict(),
                       controller_profile=chassis.controller_profile(),
                       workshop_result=None if config_changed else self.workshop_result,
                       scheme_id=None if config_changed else self.scheme_id)

    def with_electronics(self, config):
        """带回游戏实际开关；保留原工程配置的机械子步数。"""
        profile = self.driving_profile
        return self.with_driving_system(replace(
            profile, chassis=replace(profile.chassis, abs_enabled=config.braking.abs_enabled,
                                     tcs_enabled=config.traction.tcs_enabled, esc_enabled=config.stability.esc_enabled)
        ))

    def save(self, path=None):
        path = workspace_vehicle_path() if path is None else Path(path)
        validate_receipt(self.workshop_result, self.config)
        profile = self.driving_profile
        if self.scheme_id is not None and (not isinstance(self.scheme_id, str)
                or re.fullmatch(r"[0-9a-f]{32}", self.scheme_id) is None):
            raise ValueError("车辆方案编号无效")
        document = {"schema": "coastal-workspace-vehicle-v1", "design_id": self.design_id,
                    "vehicle_config": asdict(self.config), "parameter_metadata": self.parameter_metadata,
                    "report_path": self.report_path, "workshop_result": self.workshop_result,
                    "scheme_id": self.scheme_id, "driving_system": profile.to_dict(),
                    "controller_profile": profile.chassis.controller_profile()}
        payload = json.dumps(document, ensure_ascii=False, indent=2, allow_nan=False)
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, name = mkstemp(dir=path.parent, prefix=f".{path.stem}-", suffix=".tmp")
        temporary = Path(name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as output:
                output.write(payload + "\n")
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)

    @classmethod
    def load(cls, path=None):
        path = workspace_vehicle_path() if path is None else Path(path)
        try:
            document = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        if not isinstance(document, dict) or document["schema"] != "coastal-workspace-vehicle-v1":
            raise ValueError("未知车辆工作区文件格式")
        design = vehicle_design(document["design_id"])
        metadata = document["parameter_metadata"]
        if metadata is not None and not isinstance(metadata, dict):
            raise TypeError("车辆参数来源须为对象")
        report = document["report_path"]
        if report is not None and not isinstance(report, str):
            raise TypeError("车辆试验报告路径须为字符串")
        config = config_from_document(document["vehicle_config"], design.config)
        receipt = document.get("workshop_result")
        validate_receipt(receipt, config)
        scheme_id = document.get("scheme_id")
        if scheme_id is not None and (not isinstance(scheme_id, str)
                or re.fullmatch(r"[0-9a-f]{32}", scheme_id) is None):
            raise ValueError("车辆方案编号无效")
        driving_system = document.get("driving_system")
        if "driving_system" in document:
            profile = VehicleDrivingSystemProfile.from_dict(driving_system).chassis.controller_profile()
        else:
            profile = validate_controller_profile(document.get("controller_profile"))
        return cls(design.id, config, metadata, report, receipt, scheme_id, profile, driving_system)
