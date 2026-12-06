"""下载并精细加工 CoastalDrive 场景环境音、车辆机械音、3D 超车呼啸与车库/交互音效（可复现）。

设计原则：
1. 自然生态与核心机械/车库音效优先采用 100% CC0 公共领域真实录音（OpenGameArt / Freesound），
   并记录精确 source_url、download_url、source_sha256 与 output_sha256 到 sfx-manifest.json；
2. 对一次性真实录音自动按 RMS 能量峰定位有效窗口，去除静音头尾并施加平滑淡入淡出，杜绝爆音；
3. 对循环环境音采用等功率尾首交叉淡化（crossfade loop），确保循环接缝零咔哒；
4. 保留既有 upgrade-manifest.json 与 impact-bank.json 资产逐字节不变。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
import urllib.request
import wave
from pathlib import Path

import numpy as np

REPO_ROOT = Path(__file__).resolve().parents[2]
AUDIO_ROOT = REPO_ROOT / "assets" / "game" / "audio"
AMBIENT_DIR = AUDIO_ROOT / "ambient"
SFX_DIR = AUDIO_ROOT / "sfx"
CACHE_DIR = Path.home() / ".cache" / "coastaldrive-sfx-sources"
SAMPLE_RATE = 44100


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def download_source(url: str, dst: Path) -> Path:
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.is_file() and dst.stat().st_size > 2_000:
        return dst
    req = urllib.request.Request(url, headers={"User-Agent": "CoastalDriveSfxFetcher/1.0"})
    with urllib.request.urlopen(req, timeout=45) as resp:
        payload = resp.read()
    if len(payload) < 2_000:
        raise RuntimeError(f"Downloaded SFX too small ({len(payload)} bytes): {url}")
    tmp = dst.with_suffix(dst.suffix + ".tmp")
    tmp.write_bytes(payload)
    tmp.replace(dst)
    return dst


def decode_to_float(path: Path, channels: int = 1, extra_af: str = "") -> np.ndarray:
    """使用 ffmpeg 解码为 44.1 kHz float32 数组，形状为 (N,) 或 (N, channels)。"""
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-i", str(path), "-vn", "-ar", str(SAMPLE_RATE), "-ac", str(channels)]
    if extra_af:
        cmd += ["-af", extra_af]
    cmd += ["-f", "f32le", "-"]
    res = subprocess.run(cmd, capture_output=True, check=True)
    arr = np.frombuffer(res.stdout, dtype=np.float32).copy()
    if channels > 1:
        n = (len(arr) // channels) * channels
        arr = arr[:n].reshape(-1, channels)
    return arr


def write_wav_pcm16(path: Path, samples: np.ndarray) -> float:
    path.parent.mkdir(parents=True, exist_ok=True)
    clipped = np.clip(samples, -0.96, 0.96)
    pcm = np.round(clipped * 32767.0).astype("<i2")
    channels = 1 if pcm.ndim == 1 else pcm.shape[1]
    tmp = path.with_suffix(".tmp.wav")
    with wave.open(str(tmp), "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(2)
        wf.setframerate(SAMPLE_RATE)
        wf.writeframes(pcm.tobytes())
    tmp.replace(path)
    return float(len(pcm)) / SAMPLE_RATE


def write_ogg_vorbis(path: Path, samples: np.ndarray) -> float:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_wav = path.with_suffix(".tmp.wav")
    dur = write_wav_pcm16(tmp_wav, samples)
    tmp_ogg = path.with_suffix(".tmp.ogg")
    try:
        subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-hide_banner",
                "-loglevel",
                "error",
                "-i",
                str(tmp_wav),
                "-ar",
                str(SAMPLE_RATE),
                "-c:a",
                "libvorbis",
                "-q:a",
                "6",
                str(tmp_ogg),
            ],
            check=True,
        )
        tmp_ogg.replace(path)
    finally:
        tmp_wav.unlink(missing_ok=True)
    return dur


def normalize_peak_rms(samples: np.ndarray, *, target_rms: float = 0.14, peak_cap: float = 0.72) -> np.ndarray:
    rms = float(np.sqrt(np.mean(samples**2)) + 1e-9)
    out = samples * (target_rms / rms)
    peak = float(np.max(np.abs(out)) + 1e-9)
    if peak > peak_cap:
        out = out * (peak_cap / peak)
    return out.astype(np.float32)


def make_seamless_loop(samples: np.ndarray, target_sec: float, xfade_sec: float = 1.6) -> np.ndarray:
    """截取能量平稳段并以等功率尾首交叉淡化构筑零爆音循环。"""
    xfade = int(xfade_sec * SAMPLE_RATE)
    target = int(target_sec * SAMPLE_RATE)
    mono = samples.mean(axis=1) if samples.ndim == 2 else samples
    total = len(mono)

    # 音频不够长时先安全缩短目标时长，保证至少留出交叠区
    if total < target + xfade:
        target = max(int(3.5 * SAMPLE_RATE), total - xfade)
        if target + xfade > total:
            xfade = max(int(0.4 * SAMPLE_RATE), total // 6)
            target = total - xfade

    # 跳过前 0.5 秒可能存在的录制启停杂音，选择能量适中的稳定片段
    skip = min(int(0.5 * SAMPLE_RATE), max(0, (total - (target + xfade)) // 2))
    seg = samples[skip : skip + target + xfade].copy()
    head = seg[:target].copy()
    tail = seg[target : target + xfade]

    t = np.linspace(0.0, 1.0, xfade, dtype=np.float32)
    fade_in = np.sin(0.5 * np.pi * t)
    fade_out = np.cos(0.5 * np.pi * t)
    if head.ndim == 2:
        fade_in = fade_in[:, None]
        fade_out = fade_out[:, None]
    head[:xfade] = head[:xfade] * fade_in + tail * fade_out
    return head


def extract_peak_window(
    samples: np.ndarray,
    *,
    duration_s: float,
    pre_peak_s: float,
    fade_in_s: float = 0.012,
    fade_out_s: float = 0.045,
) -> np.ndarray:
    """按短时 RMS 能量峰自动居中/前置定位主事件窗口并平滑包络。"""
    n = len(samples)
    win_len = min(n, int(duration_s * SAMPLE_RATE))
    rms_win = max(64, int(0.04 * SAMPLE_RATE))
    sq = samples.astype(np.float64) ** 2
    kernel = np.ones(rms_win, dtype=np.float64) / rms_win
    env = np.convolve(sq, kernel, mode="same")
    peak_idx = int(np.argmax(env))
    start = max(0, min(n - win_len, peak_idx - int(pre_peak_s * SAMPLE_RATE)))
    clip = samples[start : start + win_len].copy()
    fi = min(len(clip) // 3, int(fade_in_s * SAMPLE_RATE))
    fo = min(len(clip) // 2, int(fade_out_s * SAMPLE_RATE))
    if fi > 1:
        clip[:fi] *= np.linspace(0.0, 1.0, fi, dtype=np.float32)
    if fo > 1:
        clip[-fo:] *= np.linspace(1.0, 0.0, fo, dtype=np.float32)
    return clip


# ---------------------------------------------------------------------------
# 1) CC0 真实录音清单（16 项）
# ---------------------------------------------------------------------------

AMBIENT_CC0_SPECS = [
    {
        "id": "ocean_waves",
        "file": "ambient/ocean_waves.ogg",
        "title": "Beach/Ocean Ambience",
        "author": "IanStarGem",
        "source_url": "https://freesound.org/people/IanStarGem/sounds/271097/",
        "download_url": "https://cdn.freesound.org/previews/271/271097_4965320-hq.mp3",
        "source_file": "271097-hq.mp3",
        "license": "CC0 1.0",
        "license_url": "https://creativecommons.org/publicdomain/zero/1.0/",
        "target_sec": 14.0,
        "xfade_sec": 2.2,
        "extra_af": "highpass=f=45,lowpass=f=8200",
        "target_rms": 0.11,
        "use": "Coastal maps and home ocean ambience loop",
    },
    {
        "id": "forest_birds",
        "file": "ambient/forest_birds.ogg",
        "title": "Forest Ambience",
        "author": "TinyWorlds",
        "source_url": "https://opengameart.org/content/forest-ambience",
        "download_url": "https://opengameart.org/sites/default/files/Forest_Ambience.mp3",
        "source_file": "Forest_Ambience.mp3",
        "license": "CC0 1.0",
        "license_url": "https://creativecommons.org/publicdomain/zero/1.0/",
        "target_sec": 14.0,
        "xfade_sec": 2.0,
        "extra_af": "highpass=f=120,lowpass=f=9500",
        "target_rms": 0.09,
        "use": "Mountain ridge, emerald valley and four-seasons woodland ambience",
    },
    {
        "id": "meadow_breeze",
        "file": "ambient/meadow_breeze.ogg",
        "title": "Cicada Swarm with Birds and Wind Ambience",
        "author": "loganzsound",
        "source_url": "https://freesound.org/people/loganzsound/sounds/872852/",
        "download_url": "https://cdn.freesound.org/previews/872/872852_16682330-hq.mp3",
        "source_file": "872852-hq.mp3",
        "license": "CC0 1.0",
        "license_url": "https://creativecommons.org/publicdomain/zero/1.0/",
        "target_sec": 12.0,
        "xfade_sec": 1.8,
        "extra_af": "highpass=f=180,lowpass=f=6800",
        "target_rms": 0.085,
        "use": "Tuscan meadow and amber sunset warm breeze ambience",
    },
    {
        "id": "valley_stream",
        "file": "ambient/valley_stream.ogg",
        "title": "Mountain stream water sounds",
        "author": "xunguidaojv",
        "source_url": "https://freesound.org/people/xunguidaojv/sounds/872927/",
        "download_url": "https://cdn.freesound.org/previews/872/872927_19232683-hq.mp3",
        "source_file": "872927-hq.mp3",
        "license": "CC0 1.0",
        "license_url": "https://creativecommons.org/publicdomain/zero/1.0/",
        "target_sec": 11.0,
        "xfade_sec": 1.8,
        "extra_af": "highpass=f=180,lowpass=f=7800",
        "target_rms": 0.095,
        "use": "Emerald valley creek water ambience",
    },
    {
        "id": "wet_spray",
        "file": "ambient/wet_spray.ogg",
        "title": "car_rain_15",
        "author": "nsdhhdw",
        "source_url": "https://freesound.org/people/nsdhhdw/sounds/838725/",
        "download_url": "https://cdn.freesound.org/previews/838/838725_18262122-hq.mp3",
        "source_file": "838725-hq.mp3",
        "license": "CC0 1.0",
        "license_url": "https://creativecommons.org/publicdomain/zero/1.0/",
        "target_sec": 6.5,
        "xfade_sec": 1.2,
        "extra_af": "highpass=f=420,lowpass=f=7600",
        "target_rms": 0.12,
        "use": "Wet asphalt tire spray loop during rainy driving",
    },
]

SFX_CC0_SPECS = [
    {
        "id": "whoosh_1",
        "file": "sfx/whoosh_1.wav",
        "title": "car_19",
        "author": "Vsalmi",
        "source_url": "https://freesound.org/people/Vsalmi/sounds/715379/",
        "download_url": "https://cdn.freesound.org/previews/715/715379_15517018-hq.mp3",
        "source_file": "715379-hq.mp3",
        "license": "CC0 1.0",
        "license_url": "https://creativecommons.org/publicdomain/zero/1.0/",
        "duration_s": 1.15,
        "pre_peak_s": 0.52,
        "fade_in_s": 0.14,
        "fade_out_s": 0.24,
        "extra_af": "highpass=f=75,lowpass=f=6500",
        "target_rms": 0.16,
        "use": "3D spatial highway traffic overtake whoosh variant 1",
    },
    {
        "id": "whoosh_2",
        "file": "sfx/whoosh_2.wav",
        "title": "car7passing",
        "author": "fireflyhugz",
        "source_url": "https://freesound.org/people/fireflyhugz/sounds/714431/",
        "download_url": "https://cdn.freesound.org/previews/714/714431_15506408-hq.mp3",
        "source_file": "714431-hq.mp3",
        "license": "CC0 1.0",
        "license_url": "https://creativecommons.org/publicdomain/zero/1.0/",
        "duration_s": 1.15,
        "pre_peak_s": 0.52,
        "fade_in_s": 0.14,
        "fade_out_s": 0.24,
        "extra_af": "highpass=f=75,lowpass=f=6500",
        "target_rms": 0.16,
        "use": "3D spatial highway traffic overtake whoosh variant 2",
    },
    {
        "id": "whoosh_3",
        "file": "sfx/whoosh_3.wav",
        "title": "car_4.wav",
        "author": "koirankarva84581682",
        "source_url": "https://freesound.org/people/koirankarva84581682/sounds/664770/",
        "download_url": "https://cdn.freesound.org/previews/664/664770_14565628-hq.mp3",
        "source_file": "664770-hq.mp3",
        "license": "CC0 1.0",
        "license_url": "https://creativecommons.org/publicdomain/zero/1.0/",
        "duration_s": 1.15,
        "pre_peak_s": 0.52,
        "fade_in_s": 0.14,
        "fade_out_s": 0.24,
        "extra_af": "highpass=f=75,lowpass=f=6500",
        "target_rms": 0.16,
        "use": "3D spatial highway traffic overtake whoosh variant 3",
    },
    {
        "id": "gear_shift",
        "file": "sfx/gear_shift.wav",
        "title": "Gear Shift",
        "author": "microman502",
        "source_url": "https://freesound.org/people/microman502/sounds/818294/",
        "download_url": "https://cdn.freesound.org/previews/818/818294_13610145-hq.mp3",
        "source_file": "818294-hq.mp3",
        "license": "CC0 1.0",
        "license_url": "https://creativecommons.org/publicdomain/zero/1.0/",
        "duration_s": 0.26,
        "pre_peak_s": 0.05,
        "fade_in_s": 0.006,
        "fade_out_s": 0.045,
        "extra_af": "highpass=f=90,lowpass=f=7200",
        "target_rms": 0.15,
        "use": "Mechanical transmission shift engagement click",
    },
    {
        "id": "exhaust_pop",
        "file": "sfx/exhaust_pop.wav",
        "title": "Car Antilag",
        "author": "modusmogulus",
        "source_url": "https://freesound.org/people/modusmogulus/sounds/797835/",
        "download_url": "https://cdn.freesound.org/previews/797/797835_15956618-hq.mp3",
        "source_file": "797835-hq.mp3",
        "license": "CC0 1.0",
        "license_url": "https://creativecommons.org/publicdomain/zero/1.0/",
        "duration_s": 0.24,
        "pre_peak_s": 0.03,
        "fade_in_s": 0.005,
        "fade_out_s": 0.06,
        "extra_af": "highpass=f=55,lowpass=f=4800",
        "target_rms": 0.16,
        "use": "High-RPM upshift and throttle-lift exhaust pop",
    },
    {
        "id": "turbo_bov",
        "file": "sfx/turbo_bov.wav",
        "title": "Air pressure release",
        "author": "brunoboselli",
        "source_url": "https://freesound.org/people/brunoboselli/sounds/457294/",
        "download_url": "https://cdn.freesound.org/previews/457/457294_300738-hq.mp3",
        "source_file": "457294-hq.mp3",
        "license": "CC0 1.0",
        "license_url": "https://creativecommons.org/publicdomain/zero/1.0/",
        "duration_s": 0.40,
        "pre_peak_s": 0.06,
        "fade_in_s": 0.015,
        "fade_out_s": 0.12,
        "extra_af": "highpass=f=900,lowpass=f=9500",
        "target_rms": 0.12,
        "use": "High-RPM throttle-lift turbo blow-off valve hiss",
    },
    {
        "id": "car_horn",
        "file": "sfx/car_horn.wav",
        "title": "Alfa Romeo MiTo car horn",
        "author": "boedie",
        "source_url": "https://freesound.org/people/boedie/sounds/457425/",
        "download_url": "https://cdn.freesound.org/previews/457/457425_5613947-hq.mp3",
        "source_file": "457425-hq.mp3",
        "license": "CC0 1.0",
        "license_url": "https://creativecommons.org/publicdomain/zero/1.0/",
        "duration_s": 0.42,
        "pre_peak_s": 0.06,
        "fade_in_s": 0.015,
        "fade_out_s": 0.08,
        "extra_af": "highpass=f=220,lowpass=f=6500",
        "target_rms": 0.16,
        "use": "Player car dual-tone horn (F key)",
    },
    {
        "id": "ignition",
        "file": "sfx/ignition.wav",
        "title": "Car engine start 01",
        "author": "looneybits",
        "source_url": "https://opengameart.org/content/car-engine-start-01",
        "download_url": "https://opengameart.org/sites/default/files/engine_start_01.mp3",
        "source_file": "engine_start_01.mp3",
        "license": "CC0 1.0",
        "license_url": "https://creativecommons.org/publicdomain/zero/1.0/",
        "duration_s": 0.95,
        "pre_peak_s": 0.22,
        "fade_in_s": 0.02,
        "fade_out_s": 0.16,
        "extra_af": "highpass=f=55,lowpass=f=5500",
        "target_rms": 0.15,
        "use": "Run start engine ignition crank",
    },
    {
        "id": "car_rev",
        "file": "sfx/car_rev.wav",
        "title": "Muscle Car Revving Engine",
        "author": "logancircle2",
        "source_url": "https://freesound.org/people/logancircle2/sounds/794264/",
        "download_url": "https://cdn.freesound.org/previews/794/794264_3694371-hq.mp3",
        "source_file": "794264-hq.mp3",
        "license": "CC0 1.0",
        "license_url": "https://creativecommons.org/publicdomain/zero/1.0/",
        "duration_s": 0.85,
        "pre_peak_s": 0.25,
        "fade_in_s": 0.03,
        "fade_out_s": 0.18,
        "extra_af": "highpass=f=55,lowpass=f=5200",
        "target_rms": 0.14,
        "use": "Garage vehicle selection rev preview",
    },
    {
        "id": "garage_wrench",
        "file": "sfx/garage_wrench.wav",
        "title": "ratchet socket wrench tool",
        "author": "AlaskaRobotics",
        "source_url": "https://freesound.org/people/AlaskaRobotics/sounds/551497/",
        "download_url": "https://cdn.freesound.org/previews/551/551497_1282865-hq.mp3",
        "source_file": "551497-hq.mp3",
        "license": "CC0 1.0",
        "license_url": "https://creativecommons.org/publicdomain/zero/1.0/",
        "duration_s": 0.42,
        "pre_peak_s": 0.08,
        "fade_in_s": 0.008,
        "fade_out_s": 0.06,
        "extra_af": "highpass=f=300,lowpass=f=11000",
        "target_rms": 0.15,
        "use": "Garage upgrade part install ratchet click",
    },
    {
        "id": "paint_spray",
        "file": "sfx/paint_spray.wav",
        "title": "SPRAY NOISE",
        "author": "invasormunne",
        "source_url": "https://freesound.org/people/invasormunne/sounds/635824/",
        "download_url": "https://cdn.freesound.org/previews/635/635824_5669912-hq.mp3",
        "source_file": "635824-hq.mp3",
        "license": "CC0 1.0",
        "license_url": "https://creativecommons.org/publicdomain/zero/1.0/",
        "duration_s": 0.44,
        "pre_peak_s": 0.12,
        "fade_in_s": 0.025,
        "fade_out_s": 0.10,
        "extra_af": "highpass=f=700,lowpass=f=9500",
        "target_rms": 0.13,
        "use": "Garage body paint spray hiss",
    },
    {
        "id": "camera_click",
        "file": "sfx/camera_click.wav",
        "title": "Film Camera Click Shutter",
        "author": "drewtait",
        "source_url": "https://freesound.org/people/drewtait/sounds/676375/",
        "download_url": "https://cdn.freesound.org/previews/676/676375_14682229-hq.mp3",
        "source_file": "676375-hq.mp3",
        "license": "CC0 1.0",
        "license_url": "https://creativecommons.org/publicdomain/zero/1.0/",
        "duration_s": 0.16,
        "pre_peak_s": 0.02,
        "fade_in_s": 0.004,
        "fade_out_s": 0.035,
        "extra_af": "highpass=f=220,lowpass=f=11000",
        "target_rms": 0.15,
        "use": "Driving camera switch mechanical shutter click",
    },
]


# ---------------------------------------------------------------------------
# 2) 项目原创精准机械/电子交互音效合成（7 项）
# ---------------------------------------------------------------------------

def _synth_abs_pulse() -> np.ndarray:
    """16 Hz 液压 ABS 阀体脉动循环（精确整数周期，零接缝咔哒）。"""
    dur = 0.50  # 恰好 8 个 16 Hz 周期
    n = int(dur * SAMPLE_RATE)
    t = np.arange(n, dtype=np.float64) / SAMPLE_RATE
    rng = np.random.default_rng(20261206)
    out = np.zeros(n, dtype=np.float64)
    period = 1.0 / 16.0
    for k in range(8):
        dt = (t - k * period) % dur
        env = np.exp(-dt * 78.0) * (dt < 0.045)
        thump = np.sin(2.0 * np.pi * (95.0 + 35.0 * np.exp(-dt * 60.0)) * dt)
        valve = 0.35 * np.sin(2.0 * np.pi * 410.0 * dt) * np.exp(-dt * 120.0)
        out += env * (thump + valve)
    # 叠加极轻液压底噪
    noise = rng.standard_normal(n)
    b = np.exp(-np.linspace(0, 6, 48))
    b /= b.sum()
    filtered = np.convolve(noise, b, mode="same")
    out += 0.08 * filtered
    return normalize_peak_rms(out.astype(np.float32), target_rms=0.14, peak_cap=0.65)


def _synth_reverse_whine() -> np.ndarray:
    """真实直齿倒挡齿轮啸声循环（整数周期谐波，1.0s 无缝循环）。"""
    dur = 1.0
    n = int(dur * SAMPLE_RATE)
    t = np.arange(n, dtype=np.float64) / SAMPLE_RATE
    # 基频 360 Hz + 二次/三次直齿谐波 + 轻微 4 Hz 机械旋转调制
    mod = 1.0 + 0.06 * np.sin(2.0 * np.pi * 4.0 * t)
    sig = (
        0.55 * np.sin(2.0 * np.pi * 360.0 * t)
        + 0.32 * np.sin(2.0 * np.pi * 720.0 * t + 0.4)
        + 0.14 * np.sin(2.0 * np.pi * 1080.0 * t + 1.1)
        + 0.06 * np.sin(2.0 * np.pi * 1440.0 * t)
    ) * mod
    return normalize_peak_rms(sig.astype(np.float32), target_rms=0.10, peak_cap=0.45)


def _synth_tone_seq(notes: list[tuple[float, float, float]], dur: float) -> np.ndarray:
    """合成柔和温暖的电钢琴/钟琴风格提示音（零方波刺耳感）。"""
    n = int(dur * SAMPLE_RATE)
    t = np.arange(n, dtype=np.float64) / SAMPLE_RATE
    out = np.zeros(n, dtype=np.float64)
    for start, freq, amp in notes:
        dt = t - start
        mask = dt >= 0.0
        d = np.where(mask, dt, 0.0)
        attack = np.minimum(1.0, d / 0.008)
        decay = np.exp(-d * 11.5)
        tone = (
            0.78 * np.sin(2.0 * np.pi * freq * d)
            + 0.18 * np.sin(2.0 * np.pi * freq * 2.0 * d)
            + 0.04 * np.sin(2.0 * np.pi * freq * 3.0 * d)
        )
        out += np.where(mask, amp * attack * decay * tone, 0.0)
    fo = min(n // 4, int(0.03 * SAMPLE_RATE))
    out[-fo:] *= np.linspace(1.0, 0.0, fo)
    return normalize_peak_rms(out.astype(np.float32), target_rms=0.14, peak_cap=0.65)


SYNTH_SFX_SPECS = [
    ("abs_pulse", "sfx/abs_pulse.wav", _synth_abs_pulse, "ABS hydraulic pulse loop"),
    ("reverse_whine", "sfx/reverse_whine.wav", _synth_reverse_whine, "Straight-cut reverse gear whine loop"),
    (
        "ai_engage",
        "sfx/ai_engage.wav",
        lambda: _synth_tone_seq([(0.0, 587.33, 0.8), (0.075, 880.0, 1.0)], 0.28),
        "AI autopilot engage ascending chime",
    ),
    (
        "ai_disengage",
        "sfx/ai_disengage.wav",
        lambda: _synth_tone_seq([(0.0, 783.99, 0.9), (0.065, 523.25, 0.85)], 0.24),
        "AI autopilot disengage / human takeover chime",
    ),
    (
        "gate_pass",
        "sfx/gate_pass.wav",
        lambda: _synth_tone_seq([(0.0, 659.25, 0.75), (0.055, 987.77, 0.85), (0.11, 1318.51, 0.7)], 0.34),
        "Slalom gate cleared crisp triad chime",
    ),
    (
        "recover_ok",
        "sfx/recover_ok.wav",
        lambda: _synth_tone_seq([(0.0, 440.0, 0.8), (0.07, 659.25, 0.9)], 0.28),
        "Safe on-road recovery confirmation chime",
    ),
    (
        "recover_blocked",
        "sfx/recover_blocked.wav",
        lambda: _synth_tone_seq([(0.0, 311.13, 0.9), (0.075, 246.94, 0.9)], 0.24),
        "Recovery blocked soft low warning tone",
    ),
]


def main() -> int:
    parser = argparse.ArgumentParser(description="Prepare CoastalDrive CC0 & procedural SFX library.")
    parser.add_argument("--force", action="store_true", help="Rebuild existing outputs.")
    args = parser.parse_args()

    AMBIENT_DIR.mkdir(parents=True, exist_ok=True)
    SFX_DIR.mkdir(parents=True, exist_ok=True)
    CACHE_DIR.mkdir(parents=True, exist_ok=True)

    manifest_entries: list[dict] = []

    # 1) 场景自然环境循环音（stereo OGG）
    for spec in AMBIENT_CC0_SPECS:
        out_path = AUDIO_ROOT / spec["file"]
        src_path = CACHE_DIR / f"{spec['id']}{Path(spec['source_file']).suffix}"
        print(f"[AMB] {spec['id']:16s} <- {spec['title']} ({spec['author']}, {spec['license']})")
        download_source(spec["download_url"], src_path)
        src_sha = sha256_file(src_path)
        if args.force or not out_path.is_file():
            raw = decode_to_float(src_path, channels=2, extra_af=spec["extra_af"])
            looped = make_seamless_loop(raw, spec["target_sec"], spec["xfade_sec"])
            norm = normalize_peak_rms(looped, target_rms=spec["target_rms"], peak_cap=0.58)
            dur = write_ogg_vorbis(out_path, norm)
        else:
            raw = decode_to_float(out_path, channels=2)
            dur = len(raw) / SAMPLE_RATE
        entry = {
            "id": spec["id"],
            "file": spec["file"],
            "category": "ambient",
            "title": spec["title"],
            "author": spec["author"],
            "source_url": spec["source_url"],
            "download_url": spec["download_url"],
            "license": spec["license"],
            "license_url": spec["license_url"],
            "source_sha256": src_sha,
            "output_sha256": sha256_file(out_path),
            "duration": round(dur, 3),
            "sample_rate": SAMPLE_RATE,
            "channels": 2,
            "use": spec["use"],
        }
        manifest_entries.append(entry)
        print(f"      -> {spec['file']} ({dur:.2f}s, {out_path.stat().st_size / 1024:.1f} KB)")

    # 2) CC0 真实物理一次性/空间音效（mono WAV PCM16）
    for spec in SFX_CC0_SPECS:
        out_path = AUDIO_ROOT / spec["file"]
        src_path = CACHE_DIR / f"{spec['id']}{Path(spec['source_file']).suffix}"
        print(f"[SFX] {spec['id']:16s} <- {spec['title']} ({spec['author']}, {spec['license']})")
        download_source(spec["download_url"], src_path)
        src_sha = sha256_file(src_path)
        if args.force or not out_path.is_file():
            raw = decode_to_float(src_path, channels=1, extra_af=spec["extra_af"])
            clip = extract_peak_window(
                raw,
                duration_s=spec["duration_s"],
                pre_peak_s=spec["pre_peak_s"],
                fade_in_s=spec["fade_in_s"],
                fade_out_s=spec["fade_out_s"],
            )
            norm = normalize_peak_rms(clip, target_rms=spec["target_rms"], peak_cap=0.72)
            dur = write_wav_pcm16(out_path, norm)
        else:
            with wave.open(str(out_path), "rb") as wf:
                dur = wf.getnframes() / wf.getframerate()
        entry = {
            "id": spec["id"],
            "file": spec["file"],
            "category": "sfx",
            "title": spec["title"],
            "author": spec["author"],
            "source_url": spec["source_url"],
            "download_url": spec["download_url"],
            "license": spec["license"],
            "license_url": spec["license_url"],
            "source_sha256": src_sha,
            "output_sha256": sha256_file(out_path),
            "duration": round(dur, 3),
            "sample_rate": SAMPLE_RATE,
            "channels": 1,
            "use": spec["use"],
        }
        manifest_entries.append(entry)
        print(f"      -> {spec['file']} ({dur:.2f}s, {out_path.stat().st_size / 1024:.1f} KB)")

    # 3) 项目原创物理/和声合成音效（mono WAV PCM16）
    for sid, rel_file, fn, use_desc in SYNTH_SFX_SPECS:
        out_path = AUDIO_ROOT / rel_file
        samples = fn()
        dur = write_wav_pcm16(out_path, samples)
        entry = {
            "id": sid,
            "file": rel_file,
            "category": "sfx_original",
            "title": sid,
            "author": "CoastalDrive Project",
            "source_url": "project:tools/audio/prepare_sfx.py",
            "download_url": "",
            "license": "Project Original",
            "license_url": "",
            "source_sha256": "",
            "output_sha256": sha256_file(out_path),
            "duration": round(dur, 3),
            "sample_rate": SAMPLE_RATE,
            "channels": 1,
            "use": use_desc,
        }
        manifest_entries.append(entry)
        print(f"[GEN] {sid:16s} -> {rel_file} ({dur:.2f}s, {out_path.stat().st_size / 1024:.1f} KB)")

    manifest = {
        "version": 1,
        "generator": "tools/audio/prepare_sfx.py",
        "processing": (
            "CC0 real-world recordings peak-windowed or equal-power crossfaded into seamless loops; "
            "44.1 kHz stereo OGG Vorbis (-q:a 6) for ambience, 44.1 kHz mono 16-bit PCM WAV for SFX; "
            "deterministic procedural mechanical/chime cues for ABS/reverse/AI/gate/recovery."
        ),
        "assets": manifest_entries,
    }
    (AUDIO_ROOT / "sfx-manifest.json").write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    total_kb = sum((AUDIO_ROOT / e["file"]).stat().st_size for e in manifest_entries) / 1024.0
    print(f"\nDone! Prepared {len(manifest_entries)} SFX/ambient assets ({total_kb / 1024.0:.2f} MB total).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
