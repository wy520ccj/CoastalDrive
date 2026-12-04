"""UE5 独立版只读最佳圈幽灵记录与插值模块（零 Panda3D 依赖、原子落盘、版本隔离）。"""

from __future__ import annotations

import bisect
import hashlib
import json
import logging
import math
import re
import struct
import sys
import zlib
from array import array
from dataclasses import dataclass
from pathlib import Path

SCHEMA = "coastal-ue5-ghost-v1"
MAGIC = b"CGU1"
ROW = struct.Struct("<9d")  # sim_time, x, y, z, heading, pitch, roll, steer_deg, speed_mps
HEADER_LEN = struct.Struct("<I")
MAX_FRAMES = 120 * 60 * 15  # 最长 15 分钟 @ 120 Hz
MAX_BYTES = 16 * 1024 * 1024  # 16 MiB 压缩/解压安全上限
_SAFE_KEY_RE = re.compile(r"[^A-Za-z0-9._-]+")
_LOG = logging.getLogger(__name__)


def _lerp_angle_deg(a: float, b: float, alpha: float) -> float:
    delta = (b - a + 180.0) % 360.0 - 180.0
    return a + delta * alpha


@dataclass(frozen=True)
class UE5GhostPose:
    x: float
    y: float
    z: float
    heading: float
    pitch: float
    roll: float
    steer_deg: float
    speed_mps: float


@dataclass(frozen=True)
class UE5GhostLap:
    key: str
    map_id: str
    run_mode: str
    event_id: str
    design_id: str
    physics_version: str
    seconds: float
    frames: int
    data: bytes
    times: tuple[float, ...]

    def pose_at(self, sim_time: float) -> UE5GhostPose | None:
        if not math.isfinite(sim_time) or sim_time < 0.0 or self.frames < 2:
            return None
        if sim_time > self.seconds + 1.5:
            return None
        t = min(sim_time, self.times[-1])
        idx = bisect.bisect_right(self.times, t) - 1
        if idx < 0:
            idx = 0
        elif idx >= self.frames - 1:
            idx = self.frames - 2
        t0 = self.times[idx]
        t1 = self.times[idx + 1]
        alpha = 0.0 if t1 <= t0 else max(0.0, min(1.0, (t - t0) / (t1 - t0)))
        prev = ROW.unpack_from(self.data, idx * ROW.size)
        curr = ROW.unpack_from(self.data, (idx + 1) * ROW.size)
        return UE5GhostPose(
            x=prev[1] + (curr[1] - prev[1]) * alpha,
            y=prev[2] + (curr[2] - prev[2]) * alpha,
            z=prev[3] + (curr[3] - prev[3]) * alpha,
            heading=_lerp_angle_deg(prev[4], curr[4], alpha),
            pitch=_lerp_angle_deg(prev[5], curr[5], alpha),
            roll=_lerp_angle_deg(prev[6], curr[6], alpha),
            steer_deg=prev[7] + (curr[7] - prev[7]) * alpha,
            speed_mps=prev[8] + (curr[8] - prev[8]) * alpha,
        )


class UE5GhostRecorder:
    """单局 120 Hz 权威完成步位姿录制器；发生原地复位或超长时自动标记无效。"""

    def __init__(self) -> None:
        self._values = array("d")
        self._times: list[float] = []
        self.invalidated = False

    @property
    def frames(self) -> int:
        return len(self._times)

    def invalidate(self) -> None:
        self.invalidated = True
        self._values = array("d")
        self._times.clear()

    def append(
        self,
        sim_time: float,
        x: float,
        y: float,
        z: float,
        heading: float,
        pitch: float,
        roll: float,
        steer_deg: float,
        speed_mps: float,
    ) -> None:
        if self.invalidated:
            return
        vals = (
            float(sim_time),
            float(x),
            float(y),
            float(z),
            float(heading),
            float(pitch),
            float(roll),
            float(steer_deg),
            float(speed_mps),
        )
        if not all(math.isfinite(v) and abs(v) <= 1e7 for v in vals):
            return
        if self._times and vals[0] < self._times[-1]:
            return
        if len(self._times) >= MAX_FRAMES:
            self.invalidate()
            return
        if self._times and abs(vals[0] - self._times[-1]) < 1e-9:
            return
        self._values.extend(vals)
        self._times.append(vals[0])

    def build(
        self,
        *,
        key: str,
        map_id: str,
        run_mode: str,
        event_id: str,
        design_id: str,
        physics_version: str,
        seconds: float,
    ) -> UE5GhostLap | None:
        if self.invalidated or self.frames < 2:
            return None
        if not math.isfinite(seconds) or seconds <= 0.0:
            return None
        values = self._values
        if sys.byteorder != "little":
            values = array("d", values)
            values.byteswap()
        return UE5GhostLap(
            key=key,
            map_id=map_id,
            run_mode=run_mode,
            event_id=event_id,
            design_id=design_id,
            physics_version=physics_version,
            seconds=float(seconds),
            frames=self.frames,
            data=values.tobytes(),
            times=tuple(self._times),
        )


def compute_physics_version(dll_path: Path | None, design_id: str, vehicle_config) -> str:
    """结合求解器二进制指纹与车型核心物理摘要生成版本标识，避免跨物理版本混放幽灵。"""
    digest = hashlib.sha256()
    if dll_path is not None and dll_path.is_file():
        digest.update(hashlib.sha256(dll_path.read_bytes()).digest())
    summary = {
        "design_id": str(design_id),
        "mass": round(float(vehicle_config.mass), 3),
        "wheel_radius": round(float(vehicle_config.wheel_radius), 4),
        "road_friction": round(float(vehicle_config.road_friction), 4),
        "peak_torque": round(float(getattr(vehicle_config, "peak_torque", 0.0)), 3),
        "tire_model": str(getattr(vehicle_config, "tire_model", "isotropic_circle")),
    }
    digest.update(json.dumps(summary, sort_keys=True).encode("utf-8"))
    return digest.hexdigest()[:24]


class UE5GhostStore:
    """原子落盘与强校验读取的最佳圈幽灵存储。"""

    def __init__(self, folder: Path) -> None:
        self.folder = Path(folder)

    @staticmethod
    def ghost_key(map_id: str, run_mode: str, event_id: str = "") -> str:
        raw = f"{map_id}__{run_mode}__{event_id or 'default'}"
        return _SAFE_KEY_RE.sub("_", raw)

    def path_for(self, key: str) -> Path:
        safe = _SAFE_KEY_RE.sub("_", key)
        return self.folder / f"{safe}.ug1"

    def save(self, lap: UE5GhostLap) -> Path:
        metadata = {
            "schema": SCHEMA,
            "key": lap.key,
            "map_id": lap.map_id,
            "run_mode": lap.run_mode,
            "event_id": lap.event_id,
            "design_id": lap.design_id,
            "physics_version": lap.physics_version,
            "seconds": lap.seconds,
            "frames": lap.frames,
        }
        header = json.dumps(metadata, ensure_ascii=False, sort_keys=True, allow_nan=False).encode("utf-8")
        if len(header) > 65536:
            raise ValueError("幽灵头信息超出上限")
        compressed = zlib.compress(HEADER_LEN.pack(len(header)) + header + lap.data, level=1)
        checksum = hashlib.sha256(compressed).digest()
        blob = MAGIC + checksum + compressed
        if len(blob) > MAX_BYTES:
            raise ValueError("幽灵文件超出上限")
        self.folder.mkdir(parents=True, exist_ok=True)
        path = self.path_for(lap.key)
        tmp = path.with_suffix(".ug1.tmp")
        tmp.write_bytes(blob)
        tmp.replace(path)
        return path

    def load(
        self,
        key: str,
        *,
        map_id: str,
        run_mode: str,
        event_id: str,
        physics_version: str,
    ) -> UE5GhostLap | None:
        path = self.path_for(key)
        try:
            if not path.is_file() or path.stat().st_size > MAX_BYTES:
                return None
            blob = path.read_bytes()
        except OSError as exc:
            _LOG.warning("幽灵文件读取失败(%s): %s", path, exc)
            return None

        if len(blob) < 36 or blob[:4] != MAGIC:
            return None
        checksum = blob[4:36]
        compressed = blob[36:]
        if hashlib.sha256(compressed).digest() != checksum:
            return None
        try:
            decoder = zlib.decompressobj()
            raw = decoder.decompress(compressed, MAX_BYTES + 1)
        except zlib.error:
            return None
        if len(raw) > MAX_BYTES or not decoder.eof or decoder.unused_data or len(raw) < 4:
            return None
        (header_size,) = HEADER_LEN.unpack_from(raw)
        if header_size > 65536 or 4 + header_size > len(raw):
            return None
        try:
            meta = json.loads(raw[4 : 4 + header_size].decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            return None
        if not isinstance(meta, dict) or meta.get("schema") != SCHEMA:
            return None
        if (
            meta.get("map_id") != map_id
            or meta.get("run_mode") != run_mode
            or meta.get("event_id") != event_id
            or meta.get("physics_version") != physics_version
        ):
            return None
        frames = meta.get("frames")
        seconds = meta.get("seconds")
        design_id = meta.get("design_id")
        if (
            type(frames) is not int
            or not 2 <= frames <= MAX_FRAMES
            or not isinstance(seconds, (int, float))
            or isinstance(seconds, bool)
            or not math.isfinite(seconds)
            or seconds <= 0.0
            or not isinstance(design_id, str)
            or not design_id
        ):
            return None
        data = raw[4 + header_size :]
        if len(data) != frames * ROW.size:
            return None
        times: list[float] = []
        last_t = -1.0
        for row in ROW.iter_unpack(data):
            if not all(math.isfinite(v) and abs(v) <= 1e7 for v in row):
                return None
            if row[0] < last_t:
                return None
            last_t = row[0]
            times.append(row[0])
        return UE5GhostLap(
            key=key,
            map_id=map_id,
            run_mode=run_mode,
            event_id=event_id,
            design_id=design_id,
            physics_version=physics_version,
            seconds=float(seconds),
            frames=frames,
            data=data,
            times=tuple(times),
        )
