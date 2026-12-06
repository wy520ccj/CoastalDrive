"""动态天气环境声：倾盆大雨、山风树叶沙沙与闪电滚雷。"""

from __future__ import annotations

import math

from panda3d.core import Filename


class WeatherAudio:
    """消费 WeatherSnapshot 驱动雨声循环、风声循环与多段滚雷一次性音效。"""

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
        self._rain_level = 0.0
        self._wind_level = 0.0
        self._playing_loops = False
        self._thunder_cursor = 0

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

    def update(self, weather, dt: float, scale: float, active: bool) -> None:
        if weather is None or not getattr(weather, "active", False) or not active or scale <= 0.0:
            self.stop()
            return

        rain_target = 0.34 * max(0.0, min(1.0, float(weather.rain_intensity)))
        wind_target = 0.19 * max(0.0, min(1.0, float(weather.wind_strength))) ** 1.35

        alpha = 1.0 - math.exp(-max(0.0, dt) / 0.22)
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

        if getattr(weather, "thunder_trigger", False) and self.thunders:
            clip = self.thunders[self._thunder_cursor % len(self.thunders)]
            self._thunder_cursor += 1
            strength = max(0.45, min(1.0, float(getattr(weather, "thunder_strength", 0.85))))
            clip.stop()
            clip.setVolume(0.62 * strength * scale)
            clip.setPlayRate(0.92 + 0.14 * (self._thunder_cursor % 3) / 2.0)
            clip.play()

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
        for clip in self.thunders:
            clip.stop()
            clip.setVolume(0.0)
        self._rain_level = 0.0
        self._wind_level = 0.0
