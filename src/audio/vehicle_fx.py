"""车辆机械反馈（换挡、泄压、回火、ABS 脉冲、倒挡齿轮、点火、鸣笛、复位）与 3D 错车呼啸。"""

from __future__ import annotations

import math

from panda3d.core import Filename

from vehicle_state import forward


class VehicleFxAudio:
    """由物理快照实时驱动的车辆机械细节与交通流 3D 空间呼啸层。"""

    def __init__(self, base, directory):
        sfx_dir = directory / "sfx"
        self.gear_shift = self._load(base, sfx_dir / "gear_shift.wav")
        self.exhaust_pop = self._load(base, sfx_dir / "exhaust_pop.wav")
        self.turbo_bov = self._load(base, sfx_dir / "turbo_bov.wav")
        self.car_horn = self._load(base, sfx_dir / "car_horn.wav")
        self.ignition = self._load(base, sfx_dir / "ignition.wav")
        self.recover_ok = self._load(base, sfx_dir / "recover_ok.wav")
        self.recover_blocked = self._load(base, sfx_dir / "recover_blocked.wav")
        self.abs_pulse = self._load(base, sfx_dir / "abs_pulse.wav", loop=True)
        self.reverse_whine = self._load(base, sfx_dir / "reverse_whine.wav", loop=True)
        self.whooshes = tuple(
            s
            for s in (
                self._load(base, sfx_dir / f"whoosh_{i}.wav", positional=True)
                for i in (1, 2, 3)
            )
            if s is not None
        )

        self._prev_gear: int | None = None
        self._prev_rpm: float = 900.0
        self._prev_throttle: float = 0.0
        self._abs_level: float = 0.0
        self._rev_level: float = 0.0
        self._abs_playing: bool = False
        self._rev_playing: bool = False
        self._bov_cd: float = 0.0
        self._pop_cd: float = 0.0
        self._horn_cd: float = 0.0
        self._whoosh_cursor: int = 0
        self._traffic_rel_y: dict[int, float] = {}
        self._traffic_cd: dict[int, float] = {}
        self._was_driving: bool = False

    @staticmethod
    def _load(base, path, *, loop: bool = False, positional: bool = False):
        if not path.is_file():
            return None
        sound = base.loader.loadSfx(Filename.fromOsSpecific(str(path)), positional=positional)
        if sound is None:
            return None
        sound.setLoop(loop)
        sound.setVolume(0.0)
        return sound

    def play_ignition(self, scale: float) -> None:
        if self.ignition is not None and scale > 0.0:
            self.ignition.stop()
            self.ignition.setVolume(0.28 * scale)
            self.ignition.setPlayRate(1.0)
            self.ignition.play()

    def play_horn(self, scale: float) -> None:
        if self.car_horn is not None and scale > 0.0 and self._horn_cd <= 0.0:
            self._horn_cd = 0.30
            self.car_horn.stop()
            self.car_horn.setVolume(0.32 * scale)
            self.car_horn.setPlayRate(1.0)
            self.car_horn.play()

    def _update_loops(self, player, control, dt: float, scale: float) -> None:
        # 1) ABS 液压脉动（优先读取分轮 brake_states.abs_active，兼容简化测试帧）
        abs_active = any(bs.abs_active for bs in player.brake_states) if player.brake_states else False
        if not abs_active and player.abs_enabled and player.brake > 0.72 and abs(player.speed) > 9.0:
            abs_active = player.acceleration < -5.5
        abs_target = 0.16 if abs_active else 0.0
        self._abs_level += (abs_target - self._abs_level) * (1.0 - math.exp(-dt / 0.045))
        if self.abs_pulse is not None:
            if self._abs_level > 0.005 and not self._abs_playing:
                self.abs_pulse.play()
                self._abs_playing = True
            elif self._abs_level <= 0.005 and self._abs_playing:
                self.abs_pulse.stop()
                self._abs_playing = False
            self.abs_pulse.setVolume(self._abs_level * scale)

        # 2) 直齿倒挡齿轮轻啸（挂倒挡且车速 > 0.6 m/s 时随车速变调）
        in_reverse = (player.gear < 0) or (control is not None and control.direction < 0)
        speed = abs(player.speed)
        rev_target = min(0.11, 0.03 + 0.012 * speed) if (in_reverse and speed > 0.6) else 0.0
        self._rev_level += (rev_target - self._rev_level) * (1.0 - math.exp(-dt / 0.08))
        if self.reverse_whine is not None:
            if self._rev_level > 0.004 and not self._rev_playing:
                self.reverse_whine.play()
                self._rev_playing = True
            elif self._rev_level <= 0.004 and self._rev_playing:
                self.reverse_whine.stop()
                self._rev_playing = False
            self.reverse_whine.setVolume(self._rev_level * scale)
            self.reverse_whine.setPlayRate(max(0.60, min(1.55, 0.65 + 0.055 * speed)))

    def _update_traffic_whoosh(self, state, dt: float, scale: float) -> None:
        if not self.whooshes or not state.traffic:
            self._traffic_rel_y.clear()
            return
        px, py, _ = state.player.position
        fx, fy, _ = forward(state.player.heading)
        # 车身右向量 (rx, ry)：forward=(fx, fy) 顺时针 90° => (fy, -fx)
        rx, ry = fy, -fx
        player_speed = float(state.player.speed)

        for idx in list(self._traffic_cd):
            self._traffic_cd[idx] -= dt
            if self._traffic_cd[idx] <= 0.0:
                del self._traffic_cd[idx]

        new_rel: dict[int, float] = {}
        for idx, car in enumerate(state.traffic):
            if not car.active:
                continue
            dx = car.position[0] - px
            dy = car.position[1] - py
            rel_x = dx * rx + dy * ry
            rel_y = dx * fx + dy * fy
            new_rel[idx] = rel_y
            prev_y = self._traffic_rel_y.get(idx)
            if prev_y is None or idx in self._traffic_cd:
                continue
            # 侧向 5.4 m 内且相对速度 > 8.5 m/s 擦身穿过 rel_y = 0
            crossed = (prev_y > 0.0 >= rel_y) or (prev_y < 0.0 <= rel_y)
            if not crossed or abs(rel_x) > 5.4:
                continue
            rel_speed = abs(player_speed - float(car.speed))
            if rel_speed < 8.5:
                continue
            clip = self.whooshes[self._whoosh_cursor % len(self.whooshes)]
            self._whoosh_cursor += 1
            prox = max(0.25, 1.0 - abs(rel_x) / 5.8)
            spd_factor = min(1.0, (rel_speed - 6.0) / 26.0)
            vol = (0.14 + 0.24 * spd_factor) * prox * scale
            rate = max(0.84, min(1.26, 0.88 + 0.34 * spd_factor))
            pan_x = -0.85 if rel_x < 0.0 else 0.85
            clip.stop()
            clip.set3dAttributes(pan_x, 0.25, 0.0, 0.0, 0.0, 0.0)
            clip.setPlayRate(rate)
            clip.setVolume(vol)
            clip.play()
            self._traffic_cd[idx] = 0.55
        self._traffic_rel_y = new_rel

    def update(self, state, throttle: float, control, dt: float, scale: float, driving: bool) -> None:
        self._bov_cd = max(0.0, self._bov_cd - dt)
        self._pop_cd = max(0.0, self._pop_cd - dt)
        self._horn_cd = max(0.0, self._horn_cd - dt)

        if not driving or scale <= 0.0:
            self.stop(preserve_cooldowns=True)
            return

        player = state.player
        if not self._was_driving:
            self._prev_gear = player.gear
            self._prev_rpm = float(player.rpm)
            self._prev_throttle = float(throttle)
            self._traffic_rel_y.clear()
            self._was_driving = True

        # 1) 换挡机械顿挫与高转升挡排气轻噗
        if self._prev_gear is not None and player.gear != self._prev_gear:
            upshift = player.gear > self._prev_gear
            if self.gear_shift is not None:
                self.gear_shift.stop()
                self.gear_shift.setPlayRate(1.05 if upshift else 0.90)
                self.gear_shift.setVolume((0.15 if upshift else 0.13) * scale)
                self.gear_shift.play()
            if upshift and self._prev_rpm >= 4800.0 and self._pop_cd <= 0.0 and self.exhaust_pop is not None:
                self._pop_cd = 0.55
                self.exhaust_pop.stop()
                self.exhaust_pop.setPlayRate(0.96 + 0.08 * min(1.0, (self._prev_rpm - 4800.0) / 2200.0))
                self.exhaust_pop.setVolume(0.18 * scale)
                self.exhaust_pop.play()
            self._prev_gear = player.gear

        # 2) 高转大油门急松油：涡轮泄压 + 轻微回火
        if (
            self._prev_throttle >= 0.65
            and throttle <= 0.15
            and self._prev_rpm >= 4300.0
            and self._bov_cd <= 0.0
        ):
            self._bov_cd = 0.75
            if self.turbo_bov is not None:
                boost = min(1.0, (self._prev_rpm - 4300.0) / 2500.0)
                self.turbo_bov.stop()
                self.turbo_bov.setPlayRate(0.94 + 0.20 * boost)
                self.turbo_bov.setVolume((0.11 + 0.09 * boost) * scale)
                self.turbo_bov.play()
            if self._prev_rpm >= 5300.0 and self._pop_cd <= 0.0 and self.exhaust_pop is not None:
                self._pop_cd = 0.60
                self.exhaust_pop.stop()
                self.exhaust_pop.setPlayRate(0.92)
                self.exhaust_pop.setVolume(0.14 * scale)
                self.exhaust_pop.play()

        # 3) 原地安全复位反馈音
        if state.events:
            if "player_reset" in state.events and self.recover_ok is not None:
                self.recover_ok.stop()
                self.recover_ok.setVolume(0.24 * scale)
                self.recover_ok.play()
            elif "reset_blocked" in state.events and self.recover_blocked is not None:
                self.recover_blocked.stop()
                self.recover_blocked.setVolume(0.24 * scale)
                self.recover_blocked.play()

        # 4) 循环层（ABS / 倒挡）与 3D 车流呼啸
        self._update_loops(player, control, dt, scale)
        self._update_traffic_whoosh(state, dt, scale)

        self._prev_rpm = float(player.rpm)
        self._prev_throttle = float(throttle)

    def stop(self, *, preserve_cooldowns: bool = False) -> None:
        if self._abs_playing and self.abs_pulse is not None:
            self.abs_pulse.stop()
        if self.abs_pulse is not None:
            self.abs_pulse.setVolume(0.0)
        self._abs_playing = False
        self._abs_level = 0.0

        if self._rev_playing and self.reverse_whine is not None:
            self.reverse_whine.stop()
        if self.reverse_whine is not None:
            self.reverse_whine.setVolume(0.0)
        self._rev_playing = False
        self._rev_level = 0.0

        for clip in self.whooshes:
            clip.stop()
        self._traffic_rel_y.clear()
        self._was_driving = False
        self._prev_gear = None
        if not preserve_cooldowns:
            self._traffic_cd.clear()
            self._bov_cd = 0.0
            self._pop_cd = 0.0
            self._horn_cd = 0.0
