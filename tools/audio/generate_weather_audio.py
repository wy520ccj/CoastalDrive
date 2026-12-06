"""程序化合成四季山海长廊专属无版权高质感气象 WAV 音效资产（44.1 kHz 16-bit PCM）。

输出至 assets/game/audio/weather/：
  - rain_loop.wav   (6.0 s 无缝循环倾盆大雨 + 车顶/挡风细密雨滴敲击感)
  - wind_loop.wav   (6.0 s 无缝循环山谷阵风 + 落叶沙沙质感)
  - thunder_01..03.wav (5.5–6.5 s 层次丰富的劈雷裂空 + 深沉山谷滚雷回响)
"""

from __future__ import annotations

import wave
from pathlib import Path

import numpy as np

SR = 44100
OUT_DIR = Path(__file__).resolve().parents[2] / "assets" / "game" / "audio" / "weather"


def _save_wav(path: Path, samples: np.ndarray) -> None:
    peak = float(np.max(np.abs(samples)))
    if peak > 1e-6:
        samples = samples / max(peak, 1.0) * 0.90
    pcm = np.clip(samples * 32767.0, -32767.0, 32767.0).astype(np.int16)
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(SR)
        wf.writeframes(pcm.tobytes())


def _bandpass_fft(sig: np.ndarray, low_hz: float, high_hz: float) -> np.ndarray:
    n = len(sig)
    freqs = np.fft.rfftfreq(n, 1.0 / SR)
    spec = np.fft.rfft(sig)
    lo = np.clip((freqs - low_hz * 0.65) / max(low_hz * 0.7, 1.0), 0.0, 1.0)
    hi = np.clip((high_hz * 1.35 - freqs) / max(high_hz * 0.7, 1.0), 0.0, 1.0)
    mask = (lo * lo * (3.0 - 2.0 * lo)) * (hi * hi * (3.0 - 2.0 * hi))
    return np.fft.irfft(spec * mask, n=n)


def _make_seamless(sig: np.ndarray, fade_s: float = 0.65) -> np.ndarray:
    fade = int(SR * fade_s)
    body = len(sig) - fade
    out = sig[:body].copy()
    w = np.linspace(0.0, 1.0, fade, dtype=np.float64)
    w = 0.5 - 0.5 * np.cos(np.pi * w)
    out[:fade] = out[:fade] * w + sig[body:] * (1.0 - w)
    return out


def generate_rain_loop() -> np.ndarray:
    rng = np.random.default_rng(20261206)
    total_n = int(SR * 6.65)
    white = rng.standard_normal(total_n)

    # 1) 丰厚粉噪雨幕基底 + 2) 高频细密雨丝沙沙 + 3) 车顶低频雨压
    bed_mid = _bandpass_fft(white, 380.0, 4200.0) * 0.58
    bed_hi = _bandpass_fft(rng.standard_normal(total_n), 2800.0, 9200.0) * 0.36
    bed_lo = _bandpass_fft(rng.standard_normal(total_n), 90.0, 420.0) * 0.24

    # 4) 稀疏柔和挡风/车顶雨滴敲击瞬态
    drops = np.zeros(total_n, dtype=np.float64)
    t_pulse = np.arange(int(SR * 0.018), dtype=np.float64) / SR
    for _ in range(420):
        pos = int(rng.integers(0, total_n - len(t_pulse) - 1))
        freq = rng.uniform(1100.0, 3600.0)
        amp = rng.uniform(0.04, 0.16)
        env = np.exp(-t_pulse * rng.uniform(220.0, 520.0))
        drops[pos : pos + len(t_pulse)] += amp * env * np.sin(2.0 * np.pi * freq * t_pulse)

    sig = bed_mid + bed_hi + bed_lo + drops
    sig = _make_seamless(sig, fade_s=0.65)
    sig /= max(float(np.max(np.abs(sig))), 1e-6)
    return sig * 0.85


def generate_wind_loop() -> np.ndarray:
    rng = np.random.default_rng(20261207)
    total_n = int(SR * 6.65)
    t = np.arange(total_n, dtype=np.float64) / SR

    # 柔和起伏的山谷气流 + 落叶沙沙高频
    base = _bandpass_fft(rng.standard_normal(total_n), 110.0, 520.0)
    whistle = _bandpass_fft(rng.standard_normal(total_n), 420.0, 1250.0)
    leaves = _bandpass_fft(rng.standard_normal(total_n), 1800.0, 5400.0)

    swell = 0.68 + 0.32 * np.sin(2.0 * np.pi * t / 6.0)
    rustle = 0.55 + 0.45 * np.sin(2.0 * np.pi * (t / 3.0 + 0.25))
    sig = base * swell * 0.72 + whistle * (0.4 + 0.6 * swell) * 0.28 + leaves * rustle * 0.18
    sig = _make_seamless(sig, fade_s=0.65)
    sig /= max(float(np.max(np.abs(sig))), 1e-6)
    return sig * 0.80


def generate_thunder(variant: int) -> np.ndarray:
    rng = np.random.default_rng(20261210 + variant * 97)
    dur = 5.6 + variant * 0.45
    n = int(SR * dur)
    t = np.arange(n, dtype=np.float64) / SR

    # 1) 初始近场撕裂霹雳声（短促中高频爆裂）
    crack_noise = _bandpass_fft(rng.standard_normal(n), 180.0, 2600.0)
    crack_env = np.exp(-((t - 0.08) / 0.055) ** 2) * 1.0 + 0.62 * np.exp(-((t - 0.24) / 0.10) ** 2)
    crack_env *= np.clip(t / 0.025, 0.0, 1.0)

    # 2) 深沉滚雷低频轰鸣（28..165 Hz）+ 多段山谷回声起伏
    rumble_noise = _bandpass_fft(rng.standard_normal(n), 28.0, 165.0)
    sub_noise = _bandpass_fft(rng.standard_normal(n), 22.0, 75.0)

    echo = np.zeros(n, dtype=np.float64)
    peaks = (
        (0.18, 0.35, 1.00),
        (0.92 + variant * 0.12, 0.55, 0.78),
        (1.85 + variant * 0.18, 0.75, 0.58),
        (3.05 + variant * 0.15, 0.95, 0.36),
    )
    for center, width, amp in peaks:
        echo += amp * np.exp(-((t - center) / width) ** 2)
    tail_fade = np.clip((dur - t) / 0.85, 0.0, 1.0) ** 1.6
    attack = np.clip(t / 0.04, 0.0, 1.0)

    sig = (crack_noise * crack_env * 0.78 + rumble_noise * echo * 1.15 + sub_noise * echo * 0.85) * attack * tail_fade
    sig = np.tanh(sig * 1.45)
    sig /= max(float(np.max(np.abs(sig))), 1e-6)
    return sig * 0.92


def main() -> None:
    _save_wav(OUT_DIR / "rain_loop.wav", generate_rain_loop())
    _save_wav(OUT_DIR / "wind_loop.wav", generate_wind_loop())
    for idx in (1, 2, 3):
        _save_wav(OUT_DIR / f"thunder_0{idx}.wav", generate_thunder(idx))
    print(f"[WeatherAudio] Generated 5 WAV assets in {OUT_DIR}")


if __name__ == "__main__":
    main()
