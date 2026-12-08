"""场景自然生态氛围循环（海浪、山林鸟鸣、田园微风、山谷溪流）与雨天湿滑路面轮胎水花声。"""

from __future__ import annotations

import math

from panda3d.core import Filename

# 三大旗舰地图与兼容旧地图的自然生态氛围混音权重
MAP_AMBIENCE: dict[str, dict[str, float]] = {
    "coastal-corridor": {"ocean_waves": 0.22, "forest_birds": 0.14, "valley_stream": 0.08},
    "mountain-touge": {"forest_birds": 0.24, "valley_stream": 0.18, "meadow_breeze": 0.12},
    "metro-interchange": {"ocean_waves": 0.12, "meadow_breeze": 0.10},
    "coast-club": {"ocean_waves": 0.24},
    "coast-final": {"ocean_waves": 0.27},
    "coastal-loop": {"ocean_waves": 0.25},
    "expressway-morning": {"ocean_waves": 0.19},
    "expressway-amber": {"meadow_breeze": 0.15, "ocean_waves": 0.12},
    "ridge-club": {"forest_birds": 0.24},
    "budget-valley": {"forest_birds": 0.18, "valley_stream": 0.22},
    "budget-bend": {"meadow_breeze": 0.23},
    "four-seasons": {"forest_birds": 0.19, "valley_stream": 0.12, "ocean_waves": 0.10},
}

SCENE_AMBIENCE: dict[str, dict[str, float]] = {
    "home": {"ocean_waves": 0.15},
    "briefing": {"ocean_waves": 0.13},
    "garage": {"ocean_waves": 0.06},
    "ai_training": {"ocean_waves": 0.04},
}


class AmbientAudio:
    """按当前地图、页面上下文、车速与降雨强度驱动立体声自然生态与湿路水花循环。"""

    LAYERS = ("ocean_waves", "forest_birds", "meadow_breeze", "valley_stream", "wet_spray")

    def __init__(self, base, directory):
        amb_dir = directory / "ambient"
        self.sounds = {}
        for name in self.LAYERS:
            path = amb_dir / f"{name}.ogg"
            if path.is_file():
                snd = base.loader.loadSfx(Filename.fromOsSpecific(str(path)))
                if snd is not None:
                    snd.setLoop(True)
                    snd.setVolume(0.0)
                    self.sounds[name] = snd
        self.levels = dict.fromkeys(self.LAYERS, 0.0)
        self.playing = dict.fromkeys(self.LAYERS, False)
        self._last_vol = dict.fromkeys(self.LAYERS, -1.0)
        self._last_spray_rate = -1.0

    def update(
        self,
        *,
        phase_value: str,
        speed: float,
        offroad: bool,
        weather,
        scene_context: str | None,
        map_id: str | None,
        dt: float,
        scale: float,
    ) -> None:
        if scale <= 0.0 or phase_value == "paused" or not self.sounds:
            self.stop()
            return

        targets = dict.fromkeys(self.LAYERS, 0.0)
        driving = phase_value in ("driving", "countdown")

        if driving:
            # 高速行驶时自然环境声柔和让位给风噪和引擎声，低速/停靠时细腻浮现
            speed_duck = max(0.32, 1.0 - 0.68 * min(1.0, abs(speed) / 38.0))
            rain = float(weather.rain_intensity) if (weather is not None and getattr(weather, "active", False)) else 0.0
            rain_duck = max(0.25, 1.0 - 0.70 * rain)
            profile = MAP_AMBIENCE.get(map_id or "", {})
            for layer, gain in profile.items():
                targets[layer] = gain * speed_duck * rain_duck
            # 降雨行驶时随车速叠加湿滑沥青轮胎溅水声
            if rain > 0.05 and not offroad and abs(speed) > 2.5:
                spd_ratio = min(1.0, (abs(speed) - 2.5) / 30.0)
                targets["wet_spray"] = 0.24 * rain * spd_ratio
        elif phase_value == "menu":
            profile = SCENE_AMBIENCE.get(scene_context or "home", SCENE_AMBIENCE["home"])
            for layer, gain in profile.items():
                targets[layer] = gain
        elif phase_value == "results":
            profile = MAP_AMBIENCE.get(map_id or "", SCENE_AMBIENCE["home"])
            for layer, gain in profile.items():
                targets[layer] = gain * 0.55

        alpha = 1.0 - math.exp(-max(0.0, dt) / 0.35)
        for name, snd in self.sounds.items():
            self.levels[name] += (targets[name] - self.levels[name]) * alpha
            vol = self.levels[name] * scale
            if vol > 0.003 and not self.playing[name]:
                snd.play()
                self.playing[name] = True
            elif vol <= 0.003 and self.playing[name]:
                snd.stop()
                self.playing[name] = False
                self.levels[name] = 0.0
                vol = 0.0
            if abs(vol - self._last_vol[name]) > 5e-4 or (vol == 0.0 and self._last_vol[name] != 0.0):
                snd.setVolume(vol)
                self._last_vol[name] = vol
            if name == "wet_spray" and self.playing[name]:
                rate = 0.84 + 0.34 * min(1.0, abs(speed) / 36.0)
                if abs(rate - self._last_spray_rate) > 1e-3:
                    snd.setPlayRate(rate)
                    self._last_spray_rate = rate

    def stop(self) -> None:
        for name, snd in self.sounds.items():
            if self.playing[name]:
                snd.stop()
            if self._last_vol[name] != 0.0:
                snd.setVolume(0.0)
                self._last_vol[name] = 0.0
            self.levels[name] = 0.0
            self.playing[name] = False
