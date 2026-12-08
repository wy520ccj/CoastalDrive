"""UE5 120 Hz 实驾遥测录制与标准 LabRecord 导出（支持试验台直接载入复盘与 A/B V&V 对比）。"""

from __future__ import annotations

import json
import math
import platform
import re
from dataclasses import asdict
from datetime import UTC, datetime
from itertools import pairwise
from pathlib import Path
from tempfile import TemporaryDirectory

from lab_inputs import FIELDS
from lab_maneuvers import path_error
from lab_records import SCHEMA, LabRecord, export_record, model_fingerprint
from lab_runtime import runtime_fingerprint
from lab_signals import sample_signals
from paths import user_data
from vehicle_state import FIXED_DT, VehicleCommand

MAX_LIVE_TELEMETRY_TICKS = 120 * 300  # 单段最长录制 5 分钟 @ 120 Hz
_SAFE_SEGMENT_RE = re.compile(r"[^A-Za-z0-9._-]+")


def live_telemetry_root(base_dir: Path | None = None) -> Path:
    root = user_data() if base_dir is None else Path(base_dir)
    return root / "live-telemetry"


class UE5TelemetryRecorder:
    """仅在显式开启时缓冲 120 Hz 实驾快照与控制指令，停录/局末一次性导出标准 LabRecord。"""

    def __init__(
        self,
        *,
        vehicle_design_id: str,
        vehicle_name: str,
        vehicle_config,
        map_id: str,
        run_mode: str,
        control_source: str = "human",
        controller_profile: dict | None = None,
        road: dict | None = None,
    ) -> None:
        self.vehicle_design_id = str(vehicle_design_id)
        self.vehicle_name = str(vehicle_name)
        self.vehicle_config = vehicle_config
        self.map_id = str(map_id)
        self.run_mode = str(run_mode)
        self._default_control_source = str(control_source)
        self.controller_profile = None if controller_profile is None else dict(controller_profile)
        self._snapshots: list = []
        self.road = road
        self._commands: list[VehicleCommand] = []
        self._policy_actions: list[list[float] | None] = []
        self._asphalt_mu: list[float | None] = []
        self._control_starts: list[tuple[int, str]] = []
        self._contact_epoch: int | None = None
        self.truncated = False
        self._source_start = model_fingerprint()
        self._runtime_start = runtime_fingerprint()

    @property
    def frames(self) -> int:
        return len(self._snapshots)

    @property
    def control_source(self) -> str:
        sources = {source for _, source in self._control_starts}
        if len(sources) > 1:
            return "mixed"
        return next(iter(sources), self._default_control_source)

    def append(self, snapshot, command: VehicleCommand | None, *, control_source: str | None = None,
               policy_control=None, asphalt_mu: float | None = None) -> None:
        if self.truncated:
            return
        cmd = VehicleCommand() if command is None else command
        if self._snapshots:
            prev = self._snapshots[-1]
            # 若发生原地复位（contact_epoch 变更）或 tick 非连续，自动切换为最新连续段，
            # 以严格满足 LabRecord 120 Hz 连续时间与 tick 校验契约。
            if snapshot.contact_epoch != self._contact_epoch or snapshot.tick != prev.tick + 1:
                self._snapshots.clear()
                self._commands.clear()
                self._policy_actions.clear()
                self._asphalt_mu.clear()
                self._control_starts.clear()
        if len(self._snapshots) >= MAX_LIVE_TELEMETRY_TICKS:
            self.truncated = True
            return
        self._contact_epoch = snapshot.contact_epoch
        source = self._default_control_source if control_source is None else control_source
        if not self._control_starts or self._control_starts[-1][1] != source:
            self._control_starts.append((snapshot.tick, source))
        self._snapshots.append(snapshot)
        self._commands.append(cmd)
        self._policy_actions.append(None if policy_control is None else [
            policy_control.steering, policy_control.throttle - policy_control.brake,
        ])
        self._asphalt_mu.append(asphalt_mu)

    def build_record(self) -> LabRecord:
        from lab_experiment import LabOptions

        if len(self._snapshots) < 2:
            raise ValueError("实驾遥测帧数不足，至少需要 2 拍连续驾驶数据")

        snapshots = tuple(self._snapshots)
        commands = tuple(self._commands)
        start_time = float(snapshots[0].time)
        ticks = len(snapshots) - 1
        duration_s = ticks * FIXED_DT
        start_speed_kph = abs(float(snapshots[0].player.speed)) * 3.6
        ctrl_mode = "native"
        ctrl_ver = "v4.0"
        ctrl_fb = "truth"
        if self.controller_profile and self.controller_profile.get("mode") == "coord_abs_dyc":
            ctrl_mode = "coord_abs_dyc"
            ctrl_ver = str(self.controller_profile.get("version", "v4.0"))
            ctrl_fb = str(self.controller_profile.get("feedback", "truth"))

        options = LabOptions(
            vehicle_id=self.vehicle_design_id,
            maneuver="manual",
            # 可编辑的试验参数使用试验台范围，实驾初速和时长由原始信号与汇总保存。
            speed_kph=min(FIELDS["speed"][3], round(start_speed_kph, 3)),
            friction=float(self.vehicle_config.road_friction),
            abs_enabled=bool(self.vehicle_config.braking.abs_enabled),
            esc_enabled=bool(self.vehicle_config.stability.esc_enabled),
            duration=min(FIELDS["duration"][3], max(0.5, round(duration_s, 4))),
            controller_mode=ctrl_mode,
            controller_version=ctrl_ver,
            feedback_source=ctrl_fb,
        )
        samples = []
        for state, cmd in zip(snapshots, commands, strict=True):
            row = sample_signals(state, cmd, start_time, config=self.vehicle_config)
            row["path_error"] = path_error(options, state.player, snapshots[0].player, self.vehicle_config)
            samples.append(row)
        samples_tuple = tuple(samples)

        distance_m = 0.0
        for prev, curr in pairwise(snapshots):
            dx = float(curr.player.position[0]) - float(prev.player.position[0])
            dy = float(curr.player.position[1]) - float(prev.player.position[1])
            dz = float(curr.player.position[2]) - float(prev.player.position[2])
            distance_m += math.sqrt(dx * dx + dy * dy + dz * dz)

        def _peak_abs(key: str) -> float:
            return max((abs(float(r[key])) for r in samples_tuple if r[key] is not None), default=0.0)

        summary = {
            "options": asdict(options),
            "backend": "fast_cpp_ue5",
            "ticks": ticks,
            "simulation_seconds": duration_s,
            "compute_seconds": 0.0,
            "reason": "stopped",
            "stopping_distance_m": None,
            "distance_m": distance_m,
            "final_speed_kph": float(samples_tuple[-1]["speed"] or 0.0),
            "peak_ay_mps2": _peak_abs("ay"),
            "peak_yaw_radps": _peak_abs("yaw"),
            "peak_beta_deg": _peak_abs("beta"),
            "peak_roll_deg": _peak_abs("roll"),
        }
        segment_ends = [tick for tick, _ in self._control_starts[1:]] + [snapshots[-1].tick + 1]
        control_segments = [
            {"start_tick": start, "end_tick_exclusive": end, "source": source}
            for (start, source), end in zip(self._control_starts, segment_ends, strict=True)
        ]
        metadata = {
            "schema": SCHEMA,
            "physics_hz": 120,
            "mode": "ue5_live_drive",
            "vehicle_name": self.vehicle_name,
            "runtime_profile": "ue5_live_fast_cpp",
            "model_basis": f"UE5 实驾遥测 · {self.map_id} · {self.run_mode} · {self.control_source}",
            "parameter_metadata": None,
            "vehicle_config": json.loads(json.dumps(asdict(self.vehicle_config), allow_nan=False)),
            "nominal_config": None,
            "summary": summary,
            "reference_path": None,
            "driver": {
                "kind": "ue5_live_drive",
                "control_source": self.control_source,
                "control_segments": control_segments,
                "controller_profile": self.controller_profile,
            },
            "drive_context": {
                "map_id": self.map_id,
                "run_mode": self.run_mode,
                "control_source": self.control_source,
                "controller_profile": self.controller_profile,
                "truncated": self.truncated,
                **({"road": self.road} if self.road is not None else {}),
                **({"policy_actions": self._policy_actions} if None not in self._policy_actions else {}),
                **({"asphalt_mu": self._asphalt_mu} if None not in self._asphalt_mu else {}),
            },
            "controller_trace": None,
            "source_start": self._source_start,
            "source_end": model_fingerprint(),
            "runtime_start": self._runtime_start,
            "runtime_end": runtime_fingerprint(),
            "python": platform.python_version(),
            "hardware": platform.machine(),
        }
        return LabRecord(metadata, samples_tuple, snapshots, commands)

    def export(self, output_root: Path | None = None) -> Path:
        record = self.build_record()
        root = live_telemetry_root() if output_root is None else Path(output_root)
        stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S-%f")
        safe_map = _SAFE_SEGMENT_RE.sub("_", self.map_id)
        safe_src = _SAFE_SEGMENT_RE.sub("_", self.control_source)
        folder = root / f"{stamp}-ue5-{safe_map}-{safe_src}"
        root.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(prefix=".telemetry-", dir=root) as staging:
            pending = Path(staging) / folder.name
            export_record(record, pending)
            pending.rename(folder)
        return folder
