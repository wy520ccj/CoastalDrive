"""动态天气环境声：倾盆大雨、山风树叶沙沙与分距离层次真实闪电滚雷。"""

from __future__ import annotations

import math

from panda3d.core import Filename


class WeatherAudio:
    """消费 WeatherSnapshot 驱动雨声循环、风声循环与近/中/远三档真实滚雷音效。"""

    def __init__(self, base, directory):
        weather_dir = directory / "weather"
        self.rain = self._load(base, weather_dir / "rain_loop.wav", loop=True)
        self.wind = self._load(base, weather_dir / "wind_loop.wav", loop=True)
        self.thunders = tuple(
            s
            for s in (
                self._load(base, weather_dir / f"thunder_0{i}.wav", loop=False)
                for i in (1, 2, 3)
            )
            if s is not None
        )
        self.thunder_tiers: dict[int, tuple] = {}
        for tier_idx, prefix in ((0, "thunder_near"), (1, "thunder_mid"), (2, "thunder_far")):
            loaded = tuple(
                s
                for s in (
                    self._load(base, weather_dir / f"{prefix}_0{i}.wav", loop=False)
                    for i in (1, 2, 3)
                )
                if s is not None
            )
            self.thunder_tiers[tier_idx] = loaded if loaded else self.thunders

        self._rain_level = 0.0
        self._wind_level = 0.0
        self._playing_loops = False
        self._tier_cursors = {0: 0, 1: 0, 2: 0}
        self._duck_hold_s = 0.0
        self._duck_depth = 0.0
        self._duck_current = 1.0
        self._last_thunder_key: tuple[int, int] | None = None

    @staticmethod
    def _load(base, path, *, loop: bool):
        if not path.is_file():
            return None
        sound = base.loader.loadSfx(Filename.fromOsSpecific(str(path)))
        if sound is None:
            return None
        sound.setLoop(loop)
        sound.setVolume(0.0)
        return sound

    def update(self, weather, dt: float, scale: float, active: bool) -> float:
        """更新天气音轨并返回供音乐/环境声短暂让位的雷声压迫系数（近雷炸响时短暂降至 ~0.58）。"""
        if weather is None or not getattr(weather, "active", False) or not active or scale <= 0.0:
            self.stop()
            return 1.0

        dt_clamped = max(0.0, float(dt))
        rain_target = 0.34 * max(0.0, min(1.0, float(weather.rain_intensity)))
        wind_target = 0.19 * max(0.0, min(1.0, float(weather.wind_strength))) ** 1.35

        alpha = 1.0 - math.exp(-dt_clamped / 0.22)
        self._rain_level += (rain_target - self._rain_level) * alpha
        self._wind_level += (wind_target - self._wind_level) * alpha

        if (self._rain_level > 0.004 or self._wind_level > 0.004) and not self._playing_loops:
            if self.rain is not None:
                self.rain.play()
            if self.wind is not None:
                self.wind.play()
            self._playing_loops = True

        if self._playing_loops:
            if self.rain is not None:
                self.rain.setVolume(self._rain_level * scale)
                self.rain.setPlayRate(0.92 + 0.16 * float(weather.rain_intensity))
            if self.wind is not None:
                self.wind.setVolume(self._wind_level * scale)
                self.wind.setPlayRate(0.86 + 0.30 * float(weather.wind_strength))

        if getattr(weather, "thunder_trigger", False):
            thunder_seq = int(getattr(weather, "thunder_seq", 0))
            weather_epoch = int(getattr(weather, "weather_epoch", 0))
            thunder_key = (weather_epoch, thunder_seq) if thunder_seq > 0 else None
            if thunder_key is not None and thunder_key == self._last_thunder_key:
                thunder_pool = None
            else:
                if thunder_key is not None:
                    self._last_thunder_key = thunder_key
                tier = max(0, min(2, int(getattr(weather, "thunder_tier", 1))))
                thunder_pool = self.thunder_tiers.get(tier) or self.thunders
            if thunder_pool:
                cursor = self._tier_cursors.get(tier, 0)
                clip = thunder_pool[cursor % len(thunder_pool)]
                self._tier_cursors[tier] = cursor + 1

                strength = max(0.28, min(1.0, float(getattr(weather, "thunder_strength", 0.85))))
                azimuth_deg = float(getattr(weather, "thunder_azimuth", 0.0))
                balance = max(-0.58, min(0.58, azimuth_deg / 42.0))

                # 近距劈雷满幅震耳欲聋，中距厚重滚雷，远山闷雷低沉悠远
                tier_gain = 1.00 if tier == 0 else (0.86 if tier == 1 else 0.66)
                vol = min(1.0, tier_gain * strength * scale)
                # 轻微随机播放速率避免重复感，远雷略低沉、近雷更凌厉
                base_rate = 1.00 if tier == 0 else (0.97 if tier == 1 else 0.93)
                rate = base_rate + 0.06 * ((cursor % 3) - 1) * 0.5

                clip.stop()
                clip.setBalance(balance)
                clip.setVolume(vol)
                clip.setPlayRate(rate)
                clip.play()

                # 近/中距惊雷炸响瞬间让音乐与氛围短暂退让，凸显震撼空间压迫感
                if tier == 0:
                    self._duck_depth = max(self._duck_depth, 0.42 * strength)
                    self._duck_hold_s = max(self._duck_hold_s, 1.35)
                elif tier == 1:
                    self._duck_depth = max(self._duck_depth, 0.24 * strength)
                    self._duck_hold_s = max(self._duck_hold_s, 0.85)

        if self._duck_hold_s > 0.0:
            self._duck_hold_s = max(0.0, self._duck_hold_s - dt_clamped)
            target_duck = max(0.55, 1.0 - self._duck_depth)
            duck_alpha = 1.0 - math.exp(-dt_clamped / 0.045)
        else:
            self._duck_depth = 0.0
            target_duck = 1.0
            duck_alpha = 1.0 - math.exp(-dt_clamped / 0.65)
        self._duck_current += (target_duck - self._duck_current) * duck_alpha
        return self._duck_current

    def stop(self) -> None:
        if self._playing_loops:
            if self.rain is not None:
                self.rain.stop()
            if self.wind is not None:
                self.wind.stop()
            self._playing_loops = False
        if self.rain is not None:
            self.rain.setVolume(0.0)
        if self.wind is not None:
            self.wind.setVolume(0.0)
        seen: set[int] = set()
        for clip in (*self.thunders, *(c for pool in self.thunder_tiers.values() for c in pool)):
            if id(clip) in seen:
                continue
            seen.add(id(clip))
            clip.stop()
            clip.setVolume(0.0)
        self._rain_level = 0.0
        self._wind_level = 0.0
        self._duck_hold_s = 0.0
        self._duck_depth = 0.0
        self._duck_current = 1.0
