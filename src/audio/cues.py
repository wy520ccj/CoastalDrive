"""界面操作、发车、检查点、车库改装、相机快门、AI 接管与结算短音。"""

from panda3d.core import Filename

CORE_CUES = (
    "select",
    "confirm",
    "countdown",
    "go",
    "checkpoint",
    "success",
    "finish",
    "failure",
    "radio",
)

EXTRA_SFX_CUES = {
    "garage_wrench": ("sfx/garage_wrench.wav", 0.30),
    "paint_spray": ("sfx/paint_spray.wav", 0.28),
    "car_rev": ("sfx/car_rev.wav", 0.30),
    "camera": ("sfx/camera_click.wav", 0.26),
    "ai_engage": ("sfx/ai_engage.wav", 0.26),
    "ai_disengage": ("sfx/ai_disengage.wav", 0.26),
    "gate_pass": ("sfx/gate_pass.wav", 0.30),
}


class CueAudio:
    def __init__(self, base, directory):
        self.sounds = {
            name: base.loader.loadSfx(Filename.fromOsSpecific(str(directory / "cues" / f"{name}.wav")))
            for name in CORE_CUES
        }
        self.gains = dict.fromkeys(CORE_CUES, 0.24)
        for name, (rel_path, gain) in EXTRA_SFX_CUES.items():
            full_path = directory / rel_path
            if full_path.is_file():
                self.sounds[name] = base.loader.loadSfx(Filename.fromOsSpecific(str(full_path)))
                self.gains[name] = gain
        self.scale = 1.0

    def play(self, name):
        if self.scale > 0 and name in self.sounds:
            sound = self.sounds[name]
            sound.stop()
            sound.setVolume(self.gains[name] * self.scale)
            sound.play()

    def set_volume(self, scale):
        self.scale = scale
        for name, sound in self.sounds.items():
            sound.setVolume(self.gains[name] * scale)
            if scale == 0:
                sound.stop()

    def stop(self):
        for sound in self.sounds.values():
            sound.stop()
