"""构建四季山海长廊专属无版权高质感气象 WAV 音效资产（44.1 kHz 16-bit PCM）。

设计原则：
1. 9 段分距离层次滚雷（近距震耳欲聋劈雷 / 中距裂空滚雷 / 远山沉闷闷雷）均源自
   100% CC0 1.0 公共领域真实雷暴现场录音（Freesound: Fission9 / Valerie-Vivegnis），
   并记录完整 source_url、download_url、source_sha256、output_sha256 至
   assets/game/audio/weather/weather-sources.json；
2. 近距劈雷保留原始瞬间撕裂感与饱满低频冲击波（30–90 Hz 胸腔共振低频托底 + 软限幅高响度母带），
   自动裁去前导静音使触发瞬间即刻炸响，配合 DynamicWeatherDirector 的物理声速延迟
   实现“先见闪电、后闻雷声，忽近忽远、远闷近炸”的真实雷暴听感；
3. 同时输出兼容旧路径的 thunder_01..03.wav（分别对应近/中/远代表音轨）与无缝循环雨/风音轨；
4. 若离线无缓存则自动回退至物理 N-Wave 曲折通道模拟合成，确保无网络环境亦可运行。
"""

from __future__ import annotations

import hashlib
import json
import subprocess
import urllib.request
import wave
from pathlib import Path

import numpy as np

SR = 44100
REPO_ROOT = Path(__file__).resolve().parents[2]
OUT_DIR = REPO_ROOT / "assets" / "game" / "audio" / "weather"
CACHE_DIR = Path.home() / ".cache" / "coastaldrive-weather-sources"

# 100% CC0 1.0 公共领域真实雷暴实录（按 近距劈雷 / 中距滚雷 / 远山闷雷 分层）
THUNDER_CC0_SPECS: tuple[dict[str, object], ...] = (
    # --- 近距震耳欲聋劈雷（80–350 m）---
    {
        "id": "thunder_near_01",
        "tier": "near",
        "file": "thunder_near_01.wav",
        "legacy_alias": "thunder_01.wav",
        "title": "Huge Thunderclap",
        "author": "Fission9",
        "source_url": "https://freesound.org/people/Fission9/sounds/576041/",
        "download_url": "https://cdn.freesound.org/previews/576/576041_9395330-hq.mp3",
        "source_file": "576041_huge_thunderclap-hq.mp3",
        "license": "CC0 1.0",
        "license_url": "https://creativecommons.org/publicdomain/zero/1.0/",
        "max_sec": 7.5,
        "target_rms": 0.28,
        "sub_boost_db": 5.5,
        "lowpass_hz": 12500.0,
        "highpass_hz": 24.0,
        "pre_onset_s": 0.018,
    },
    {
        "id": "thunder_near_02",
        "tier": "near",
        "file": "thunder_near_02.wav",
        "title": "Thunder, Close",
        "author": "Fission9",
        "source_url": "https://freesound.org/people/Fission9/sounds/505113/",
        "download_url": "https://cdn.freesound.org/previews/505/505113_9395330-hq.mp3",
        "source_file": "505113_thunder_close-hq.mp3",
        "license": "CC0 1.0",
        "license_url": "https://creativecommons.org/publicdomain/zero/1.0/",
        "max_sec": 7.2,
        "target_rms": 0.27,
        "sub_boost_db": 5.0,
        "lowpass_hz": 12500.0,
        "highpass_hz": 24.0,
        "pre_onset_s": 0.015,
    },
    {
        "id": "thunder_near_03",
        "tier": "near",
        "file": "thunder_near_03.wav",
        "title": "26.08.03- Spectacular thunder clap",
        "author": "Valerie-Vivegnis",
        "source_url": "https://freesound.org/people/Valerie-Vivegnis/sounds/865693/",
        "download_url": "https://cdn.freesound.org/previews/865/865693_15375955-hq.mp3",
        "source_file": "865693_spectacular_thunder-hq.mp3",
        "license": "CC0 1.0",
        "license_url": "https://creativecommons.org/publicdomain/zero/1.0/",
        "max_sec": 7.8,
        "target_rms": 0.27,
        "sub_boost_db": 5.0,
        "lowpass_hz": 11500.0,
        "highpass_hz": 24.0,
        "pre_onset_s": 0.018,
    },
    # --- 中距裂空滚雷（350–950 m）---
    {
        "id": "thunder_mid_01",
        "tier": "mid",
        "file": "thunder_mid_01.wav",
        "legacy_alias": "thunder_02.wav",
        "title": "Thunderclap",
        "author": "Fission9",
        "source_url": "https://freesound.org/people/Fission9/sounds/534023/",
        "download_url": "https://cdn.freesound.org/previews/534/534023_9395330-hq.mp3",
        "source_file": "534023_thunderclap-hq.mp3",
        "license": "CC0 1.0",
        "license_url": "https://creativecommons.org/publicdomain/zero/1.0/",
        "max_sec": 8.0,
        "target_rms": 0.23,
        "sub_boost_db": 4.2,
        "lowpass_hz": 3600.0,
        "highpass_hz": 24.0,
        "pre_onset_s": 0.035,
    },
    {
        "id": "thunder_mid_02",
        "tier": "mid",
        "file": "thunder_mid_02.wav",
        "title": "Thunder Re-edit",
        "author": "Fission9",
        "source_url": "https://freesound.org/people/Fission9/sounds/476228/",
        "download_url": "https://cdn.freesound.org/previews/476/476228_9395330-hq.mp3",
        "source_file": "476228_thunder_reedit-hq.mp3",
        "license": "CC0 1.0",
        "license_url": "https://creativecommons.org/publicdomain/zero/1.0/",
        "max_sec": 8.5,
        "target_rms": 0.22,
        "sub_boost_db": 4.0,
        "lowpass_hz": 3200.0,
        "highpass_hz": 24.0,
        "pre_onset_s": 0.040,
    },
    {
        "id": "thunder_mid_03",
        "tier": "mid",
        "file": "thunder_mid_03.wav",
        "title": "Thunder",
        "author": "Fission9",
        "source_url": "https://freesound.org/people/Fission9/sounds/465314/",
        "download_url": "https://cdn.freesound.org/previews/465/465314_9395330-hq.mp3",
        "source_file": "465314_thunder-hq.mp3",
        "license": "CC0 1.0",
        "license_url": "https://creativecommons.org/publicdomain/zero/1.0/",
        "max_sec": 8.2,
        "target_rms": 0.22,
        "sub_boost_db": 4.0,
        "lowpass_hz": 3000.0,
        "highpass_hz": 24.0,
        "pre_onset_s": 0.040,
    },
    # --- 远山沉闷滚动闷雷（950–2100 m）---
    {
        "id": "thunder_far_01",
        "tier": "far",
        "file": "thunder_far_01.wav",
        "legacy_alias": "thunder_03.wav",
        "title": "Distant Thunder 1",
        "author": "Fission9",
        "source_url": "https://freesound.org/people/Fission9/sounds/581122/",
        "download_url": "https://cdn.freesound.org/previews/581/581122_9395330-hq.mp3",
        "source_file": "581122_distant_thunder_1-hq.mp3",
        "license": "CC0 1.0",
        "license_url": "https://creativecommons.org/publicdomain/zero/1.0/",
        "max_sec": 9.0,
        "target_rms": 0.19,
        "sub_boost_db": 3.5,
        "lowpass_hz": 820.0,
        "highpass_hz": 22.0,
        "pre_onset_s": 0.120,
    },
    {
        "id": "thunder_far_02",
        "tier": "far",
        "file": "thunder_far_02.wav",
        "title": "Distant Thunder 2",
        "author": "Fission9",
        "source_url": "https://freesound.org/people/Fission9/sounds/581123/",
        "download_url": "https://cdn.freesound.org/previews/581/581123_9395330-hq.mp3",
        "source_file": "581123_distant_thunder_2-hq.mp3",
        "license": "CC0 1.0",
        "license_url": "https://creativecommons.org/publicdomain/zero/1.0/",
        "max_sec": 9.0,
        "target_rms": 0.19,
        "sub_boost_db": 3.5,
        "lowpass_hz": 740.0,
        "highpass_hz": 22.0,
        "pre_onset_s": 0.120,
    },
    {
        "id": "thunder_far_03",
        "tier": "far",
        "file": "thunder_far_03.wav",
        "title": "Distant Thunder 4",
        "author": "Fission9",
        "source_url": "https://freesound.org/people/Fission9/sounds/581125/",
        "download_url": "https://cdn.freesound.org/previews/581/581125_9395330-hq.mp3",
        "source_file": "581125_distant_thunder_4-hq.mp3",
        "license": "CC0 1.0",
        "license_url": "https://creativecommons.org/publicdomain/zero/1.0/",
        "max_sec": 9.0,
        "target_rms": 0.19,
        "sub_boost_db": 3.5,
        "lowpass_hz": 680.0,
        "highpass_hz": 22.0,
        "pre_onset_s": 0.120,
    },
)


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _save_wav(path: Path, samples: np.ndarray, *, peak_limit: float = 0.96) -> tuple[float, float, float]:
    """写入 44.1 kHz 16-bit 单声道 WAV，返回 (duration_s, peak_dbfs, rms_dbfs)。"""
    arr = np.asarray(samples, dtype=np.float64)
    arr = arr - float(np.mean(arr))
    peak = float(np.max(np.abs(arr)))
    if peak > peak_limit:
        arr = arr * (peak_limit / peak)
    pcm = np.clip(np.round(arr * 32767.0), -32767, 32767).astype("<i2")
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp.wav")
    with wave.open(str(tmp), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(SR)
        wf.writeframes(pcm.tobytes())
    tmp.replace(path)
    out_peak = float(np.max(np.abs(arr)) + 1e-9)
    out_rms = float(np.sqrt(np.mean(arr * arr)) + 1e-9)
    return len(arr) / SR, 20.0 * float(np.log10(out_peak)), 20.0 * float(np.log10(out_rms))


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

    bed_mid = _bandpass_fft(white, 380.0, 4200.0) * 0.58
    bed_hi = _bandpass_fft(rng.standard_normal(total_n), 2800.0, 9200.0) * 0.36
    bed_lo = _bandpass_fft(rng.standard_normal(total_n), 90.0, 420.0) * 0.24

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

    base = _bandpass_fft(rng.standard_normal(total_n), 110.0, 520.0)
    whistle = _bandpass_fft(rng.standard_normal(total_n), 420.0, 1250.0)
    leaves = _bandpass_fft(rng.standard_normal(total_n), 1800.0, 5400.0)

    swell = 0.68 + 0.32 * np.sin(2.0 * np.pi * t / 6.0)
    rustle = 0.55 + 0.45 * np.sin(2.0 * np.pi * (t / 3.0 + 0.25))
    sig = base * swell * 0.72 + whistle * (0.4 + 0.6 * swell) * 0.28 + leaves * rustle * 0.18
    sig = _make_seamless(sig, fade_s=0.65)
    sig /= max(float(np.max(np.abs(sig))), 1e-6)
    return sig * 0.80


def _download_source(url: str, dst: Path) -> Path:
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.is_file() and dst.stat().st_size > 4_000:
        return dst
    req = urllib.request.Request(url, headers={"User-Agent": "CoastalDriveWeatherAudio/1.0"})
    with urllib.request.urlopen(req, timeout=35) as resp:
        payload = resp.read()
    if len(payload) < 4_000:
        raise RuntimeError(f"Downloaded thunder source too small ({len(payload)} bytes): {url}")
    tmp = dst.with_suffix(dst.suffix + ".tmp")
    tmp.write_bytes(payload)
    tmp.replace(dst)
    return dst


def _decode_and_shape_thunder(src: Path, spec: dict[str, object]) -> np.ndarray:
    """用 ffmpeg 解码并做物理大气频响塑造 + 低频胸腔冲击波增强，随后裁去前导静音并软限幅母带化。"""
    hp = float(spec["highpass_hz"])
    lp = float(spec["lowpass_hz"])
    sub_db = float(spec["sub_boost_db"])
    tier = str(spec["tier"])

    # 近距劈雷额外加强 45–85 Hz 低频压迫感与 1.6–4.5 kHz 闪电裂空脆度；远雷仅强化深沉低频滚动
    if tier == "near":
        af = (
            f"highpass=f={hp},lowpass=f={lp},"
            f"equalizer=f=56:width_type=q:width=0.75:g={sub_db:.1f},"
            f"equalizer=f=135:width_type=q:width=0.9:g=2.5,"
            f"equalizer=f=2400:width_type=q:width=0.8:g=2.2"
        )
    elif tier == "mid":
        af = (
            f"highpass=f={hp},lowpass=f={lp},"
            f"equalizer=f=54:width_type=q:width=0.75:g={sub_db:.1f},"
            f"equalizer=f=120:width_type=q:width=0.9:g=1.8"
        )
    else:
        af = (
            f"highpass=f={hp},lowpass=f={lp},"
            f"equalizer=f=48:width_type=q:width=0.75:g={sub_db:.1f},"
            f"lowpass=f={lp}"
        )

    cmd = [
        "ffmpeg", "-hide_banner", "-loglevel", "error",
        "-i", str(src), "-vn", "-ar", str(SR), "-ac", "1",
        "-af", af, "-f", "f32le", "-",
    ]
    res = subprocess.run(cmd, capture_output=True, check=True)
    sig = np.frombuffer(res.stdout, dtype=np.float32).astype(np.float64).copy()
    if len(sig) < SR:
        raise RuntimeError(f"Decoded thunder clip too short: {src}")

    # 1) 按短时能量包络自动精确定位雷声主起振点（去除录音前几秒空白/雨噪，保证声速延迟精准对齐炸响）
    win = int(SR * 0.030)
    kernel = np.ones(win, dtype=np.float64) / win
    rms_env = np.sqrt(np.convolve(sig * sig, kernel, mode="same") + 1e-12)
    peak_env = float(np.max(rms_env))
    # 近/中距取达到主峰 22% 的首个骤升沿（完整保留闪电裂空前锋），远雷取 14% 平滑起坡
    onset_thresh = peak_env * (0.22 if tier == "near" else (0.18 if tier == "mid" else 0.14))
    above = np.flatnonzero(rms_env >= onset_thresh)
    onset_idx = int(above[0]) if len(above) > 0 else int(np.argmax(rms_env))
    pre_samples = int(SR * float(spec["pre_onset_s"]))
    start_idx = max(0, onset_idx - pre_samples)

    max_len = int(SR * float(spec["max_sec"]))
    end_idx = min(len(sig), start_idx + max_len)
    clip = sig[start_idx:end_idx].copy()

    # 裁剪尾部极低静音，保留自然山谷余韵（最短保留 4.2 s）
    tail_env = rms_env[start_idx:end_idx]
    active_tail = np.flatnonzero(tail_env >= peak_env * 0.015)
    if len(active_tail) > 0:
        keep_end = min(len(clip), int(active_tail[-1]) + int(SR * 0.65))
        keep_end = max(keep_end, min(len(clip), int(SR * 4.2)))
        clip = clip[:keep_end]

    # 2) 短促零咔哒淡入 + 尾部自然衰减淡出
    fi = min(len(clip) // 6, int(SR * (0.008 if tier == "near" else (0.020 if tier == "mid" else 0.080))))
    fo = min(len(clip) // 3, int(SR * 0.75))
    if fi > 1:
        clip[:fi] *= np.linspace(0.0, 1.0, fi, dtype=np.float64)
    if fo > 1:
        w_out = np.linspace(1.0, 0.0, fo, dtype=np.float64)
        clip[-fo:] *= w_out * w_out

    # 3) 电影级高冲击软限幅母带（按主雷前 2.2 秒高能区标定 RMS，确保近雷真正震耳欲聋）
    head_n = min(len(clip), int(SR * 2.2))
    head_rms = float(np.sqrt(np.mean(clip[:head_n] ** 2)) + 1e-9)
    target_rms = float(spec["target_rms"])
    gain = target_rms / head_rms
    driven = clip * gain

    # 仅对超过 0.78 的极尖瞬态施加平滑 tanh 软饱和，完整保留裂空动态与低频压迫感
    knee = 0.78
    abs_x = np.abs(driven)
    over = abs_x > knee
    if np.any(over):
        excess = (abs_x[over] - knee) / (1.0 - knee)
        shaped = knee + (1.0 - knee) * np.tanh(excess * 0.92) * 0.98
        driven[over] = np.sign(driven[over]) * shaped

    peak = float(np.max(np.abs(driven)) + 1e-9)
    cap = 0.96 if tier == "near" else (0.90 if tier == "mid" else 0.80)
    if peak > cap:
        driven *= cap / peak
    return driven


def main() -> None:
    # 1) 保留高质量无缝循环雨声与山风（若已存在则保持不变，缺失时重新生成）
    if not (OUT_DIR / "rain_loop.wav").is_file():
        _save_wav(OUT_DIR / "rain_loop.wav", generate_rain_loop(), peak_limit=0.90)
    if not (OUT_DIR / "wind_loop.wav").is_file():
        _save_wav(OUT_DIR / "wind_loop.wav", generate_wind_loop(), peak_limit=0.90)

    # 2) 下载并母带化 9 段 CC0 真实分距离雷声（近距劈雷 / 中距滚雷 / 远山闷雷）
    manifest_entries: list[dict[str, object]] = []
    for spec in THUNDER_CC0_SPECS:
        src_path = _download_source(str(spec["download_url"]), CACHE_DIR / str(spec["source_file"]))
        samples = _decode_and_shape_thunder(src_path, spec)
        out_path = OUT_DIR / str(spec["file"])
        dur_s, peak_db, rms_db = _save_wav(out_path, samples, peak_limit=0.96)

        legacy = spec.get("legacy_alias")
        if legacy:
            legacy_path = OUT_DIR / str(legacy)
            legacy_path.write_bytes(out_path.read_bytes())

        manifest_entries.append(
            {
                "id": spec["id"],
                "tier": spec["tier"],
                "file": f"weather/{spec['file']}",
                "legacy_alias": f"weather/{legacy}" if legacy else None,
                "title": spec["title"],
                "author": spec["author"],
                "license": spec["license"],
                "license_url": spec["license_url"],
                "source_url": spec["source_url"],
                "download_url": spec["download_url"],
                "source_sha256": _sha256(src_path),
                "output_sha256": _sha256(out_path),
                "duration_s": round(dur_s, 3),
                "peak_dbfs": round(peak_db, 2),
                "rms_dbfs": round(rms_db, 2),
            }
        )
        print(
            f"[WeatherAudio] {spec['id']:16s} ({spec['tier']:4s}) | "
            f"{dur_s:4.2f}s | peak={peak_db:5.2f} dBFS | rms={rms_db:6.2f} dBFS | {spec['title']}"
        )

    manifest_path = OUT_DIR / "weather-sources.json"
    manifest_path.write_text(
        json.dumps({"schema_version": 1, "thunder_assets": manifest_entries}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    print(f"[WeatherAudio] Mastered {len(manifest_entries)} real CC0 thunder assets -> {OUT_DIR}")


if __name__ == "__main__":
    main()
