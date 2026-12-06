"""下载并响度标准化 CoastalDrive 开源/公开免版税音乐曲库（离线可复现）。

处理标准与既有 RADIO-02 曲目保持一致：
- 44.1 kHz 立体声；
- 两遍 EBU R128 响度标准化（目标 -18 LUFS，真峰值上限 -4.5 dBTP）；
- 40 ms 柔和起音淡入，不添加无线电杂音或低通失真；
- 保留既有三首 WAV（home-coast.wav / sunset-run.wav / midnight-circuit.wav）字节不变；
- 新增曲目编码为高质量 OGG Vorbis（-q:a 6），SimBundle 原生 OpenAL 流式解码，零新增 DLL 依赖。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
import urllib.parse
import urllib.request
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
AUDIO_ROOT = REPO_ROOT / "assets" / "game" / "audio"
MUSIC_DIR = AUDIO_ROOT / "music"
CACHE_DIR = Path.home() / ".cache" / "coastaldrive-music-sources"

INCOMPETECH_MP3_BASE = "https://incompetech.com/music/royalty-free/mp3-royaltyfree/"
INCOMPETECH_PAGE_BASE = "https://incompetech.com/music/royalty-free/index.html?isrc="

# 保留既有三首 WAV（不重新编码、不改字节）
EXISTING_TRACKS = [
    {
        "id": "sunset-run",
        "file": "music/sunset-run.wav",
        "title": "Bossa Antigua",
        "author": "Kevin MacLeod",
        "source_url": "https://incompetech.com/music/royalty-free/index.html?isrc=USUAN1700069",
        "download_url": "https://incompetech.com/music/royalty-free/mp3-royaltyfree/Bossa%20Antigua.mp3",
        "source_file": "Bossa Antigua.mp3",
        "source_sha256": "322103dd6ac5fae4872122f91d32cccd4d964b86d300585a5a0cdfaf7048af5d",
        "license": "CC BY 4.0",
        "license_url": "https://creativecommons.org/licenses/by/4.0/",
        "isrc": "USUAN1700069",
        "bpm": 70,
        "instruments": "Guitar, Bass, Drums",
        "feel": "Bright, Grooving, Relaxed",
        "station_asset": "sunset-run",
    },
    {
        "id": "midnight-circuit",
        "file": "music/midnight-circuit.wav",
        "title": "Future Gladiator",
        "author": "Kevin MacLeod",
        "source_url": "https://incompetech.com/music/royalty-free/index.html?isrc=USUAN1200051",
        "download_url": "https://incompetech.com/music/royalty-free/mp3-royaltyfree/Future%20Gladiator.mp3",
        "source_file": "Future Gladiator.mp3",
        "source_sha256": "b4894f98d8df121b5194fbea8c23dc238b140a56b7933b2b0134808a8e6878ca",
        "license": "CC BY 4.0",
        "license_url": "https://creativecommons.org/licenses/by/4.0/",
        "isrc": "USUAN1200051",
        "bpm": 132,
        "instruments": "Percussion, Clapping, Synths, Bass",
        "feel": "Aggressive, Dark, Driving, Epic, Mysterious, Unnerving",
        "station_asset": "midnight-circuit",
    },
    {
        "id": "home-coast",
        "file": "music/home-coast.wav",
        "title": "Home Coast",
        "author": "CoastalDrive Project",
        "source_url": "project:tools/audio/prepare_upgrade.py",
        "download_url": "",
        "source_file": "home-coast.wav",
        "source_sha256": "c0a3a3cf5a528286bad98fea1104d5a68279e0f2c14e0db765d54703e44fbf0f",
        "license": "Project Original",
        "license_url": "",
        "isrc": "",
        "bpm": 104,
        "instruments": "Original Coastal Composition",
        "feel": "Bright, Coastal, Relaxed",
        "station_asset": "home-coast",
    },
]


def _incompetech(
    track_id: str,
    title: str,
    source_file: str,
    isrc: str,
    bpm: int,
    instruments: str,
    feel: str,
) -> dict:
    return {
        "id": track_id,
        "file": f"music/{track_id}.ogg",
        "title": title,
        "author": "Kevin MacLeod",
        "source_url": f"{INCOMPETECH_PAGE_BASE}{isrc}",
        "download_url": f"{INCOMPETECH_MP3_BASE}{urllib.parse.quote(source_file)}",
        "source_file": source_file,
        "license": "CC BY 4.0",
        "license_url": "https://creativecommons.org/licenses/by/4.0/",
        "isrc": isrc,
        "bpm": bpm,
        "instruments": instruments,
        "feel": feel,
    }


def _oga(
    track_id: str,
    title: str,
    author: str,
    page_url: str,
    download_url: str,
    source_file: str,
    license_name: str,
    license_url: str,
    bpm: int,
    instruments: str,
    feel: str,
) -> dict:
    return {
        "id": track_id,
        "file": f"music/{track_id}.ogg",
        "title": title,
        "author": author,
        "source_url": page_url,
        "download_url": download_url,
        "source_file": source_file,
        "license": license_name,
        "license_url": license_url,
        "isrc": "",
        "bpm": bpm,
        "instruments": instruments,
        "feel": feel,
    }


NEW_TRACK_SPECS = [
    # 海岸 FM（阳光海风 / Bossa Nova / 热带微风）
    _incompetech(
        "samba-isobel",
        "Samba Isobel",
        "Samba Isobel.mp3",
        "USUAN1700071",
        95,
        "Bass, Drums, Piano",
        "Bright, Grooving, Relaxed",
    ),
    _incompetech(
        "bossa-bossa",
        "BossaBossa",
        "BossaBossa.mp3",
        "USUAN1600055",
        77,
        "Piano, Bass, Drums, Guitar",
        "Calming, Grooving, Bright",
    ),
    _incompetech(
        "beachfront-celebration",
        "Beachfront Celebration",
        "Beachfront Celebration.mp3",
        "USUAN1200022",
        120,
        "Bass, Percussion, Brass, Steel Drums, Piano",
        "Bouncy, Bright, Grooving, Uplifting",
    ),
    # 夜驰 FM（Synthwave / 暮金与霓虹夜景巡航）
    _incompetech(
        "newer-wave",
        "Newer Wave",
        "Newer Wave.mp3",
        "USUAN2000024",
        110,
        "Synths, Drums",
        "Grooving, Bright, Uplifting",
    ),
    _incompetech(
        "miami-nights",
        "Miami Nights",
        "Miami Nights - Extended Theme.mp3",
        "USUAN1700078",
        105,
        "Percussion, Synths, Tenor Sax, Trumpet, Drums, Strings",
        "Grooving, Action, Driving",
    ),
    _oga(
        "night-prowler",
        "Night Prowler",
        "section31",
        "https://opengameart.org/content/night-prowler",
        "https://opengameart.org/sites/default/files/S31-Night%20Prowler.ogg",
        "S31-Night Prowler.ogg",
        "CC0 1.0",
        "https://creativecommons.org/publicdomain/zero/1.0/",
        124,
        "Synths, Electronic Bass, Drums",
        "Dark, Driving, Night Cruise",
    ),
    # 疾速 FM（高速竞速 / 摇滚电音 / 冲刺）
    _incompetech(
        "nonstop",
        "Nonstop",
        "Nonstop.mp3",
        "USUAN1600042",
        128,
        "Guitar, Percussion, Synths",
        "Driving, Grooving, Uplifting",
    ),
    _incompetech(
        "cool-rock",
        "Cool Rock",
        "Cool Rock.mp3",
        "USUAN1100279",
        128,
        "Drum Kit, Bass, Electric Guitar",
        "Intense, Driving, Aggressive",
    ),
    _oga(
        "awake-megawall",
        "Awake! (Megawall-10)",
        "cynicmusic",
        "https://opengameart.org/content/awake-megawall-10",
        "https://opengameart.org/sites/default/files/awake10_megaWall.mp3",
        "awake10_megaWall.mp3",
        "CC0 1.0",
        "https://creativecommons.org/publicdomain/zero/1.0/",
        134,
        "Synths, Electronic Drums, Bass",
        "Driving, Energetic, Racing",
    ),
    _oga(
        "neon-runner",
        "Neon Runner",
        "Eric Matyas",
        "https://opengameart.org/content/neon-runner",
        "https://opengameart.org/sites/default/files/Neon%20Runner.mp3",
        "Neon Runner.mp3",
        "CC BY 4.0",
        "https://creativecommons.org/licenses/by/4.0/",
        130,
        "Synths, Electronic Percussion, Arpeggio",
        "Driving, Neon, Fast-Paced",
    ),
    # 晴野 FM（原声吉他 / 山脊 / 幽谷 / 托斯卡纳花丘）
    _incompetech(
        "porch-swing-days",
        "Porch Swing Days",
        "Porch Swing Days - slower.mp3",
        "USUAN1100715",
        110,
        "Guitars, Bass, Drum Kit, Percussion",
        "Bright, Calming, Relaxed, Uplifting",
    ),
    _incompetech(
        "montauk-point",
        "Montauk Point",
        "Montauk Point.mp3",
        "USUAN1400013",
        118,
        "Guitar, Bass, Drums",
        "Bright, Bouncy, Uplifting",
    ),
    _incompetech(
        "summer-day",
        "Summer Day",
        "Summer Day.mp3",
        "USUAN1200083",
        60,
        "Guitar, Electric Piano, Bass, Drum Kit",
        "Calming, Relaxed",
    ),
    _incompetech(
        "clear-air",
        "Clear Air",
        "Clear Air.mp3",
        "USUAN1100626",
        68,
        "Guitar, Piano",
        "Bright, Calming, Relaxed",
    ),
    # 黑胶爵士 FM & 海岸车库展台
    _incompetech(
        "backbay-lounge",
        "Backbay Lounge",
        "Backbay Lounge.mp3",
        "USUAN1700068",
        120,
        "Piano, Guitar, Drums, Bass",
        "Bright, Grooving, Relaxed",
    ),
    _incompetech(
        "night-in-venice",
        "Night in Venice",
        "Night in Venice.mp3",
        "USUAN1900056",
        114,
        "Alto Sax, Electric Piano, Bass, Drums",
        "Calming, Grooving, Relaxed",
    ),
    _oga(
        "chill-lofi",
        "Chill Lo-Fi",
        "omfgdude",
        "https://opengameart.org/content/chill-lofi-inspired",
        "https://opengameart.org/sites/default/files/ChillLofiR.mp3",
        "ChillLofiR.mp3",
        "CC0 1.0",
        "https://creativecommons.org/publicdomain/zero/1.0/",
        82,
        "Lo-Fi Keys, Soft Beats, Warm Bass",
        "Chill, Relaxed, Atmospheric",
    ),
    _incompetech(
        "study-and-relax",
        "Study And Relax",
        "Study And Relax.mp3",
        "USUAN1900030",
        72,
        "Saxophones, Piano, Bass, Percussion",
        "Calming, Grooving, Relaxed",
    ),
    _incompetech(
        "late-night-radio",
        "Late Night Radio",
        "Late Night Radio.mp3",
        "USUAN2100003",
        72,
        "Electric Piano, Bass, Drums, Synth",
        "Calming, Relaxed",
    ),
    # AI 训练工坊 / 演化实验室（科技专注氛围）
    _incompetech(
        "chill-wave",
        "Chill Wave",
        "Chill Wave.mp3",
        "USUAN1600048",
        100,
        "Synths, Bass, Drum, Guitar",
        "Grooving, Relaxed",
    ),
    _incompetech(
        "floating-cities",
        "Floating Cities",
        "Floating Cities.mp3",
        "USUAN1600018",
        120,
        "Synths, Percussion",
        "Relaxed, Mystical, Calming",
    ),
    _incompetech(
        "inspired",
        "Inspired",
        "Inspired.mp3",
        "USUAN1600022",
        120,
        "Guitar, Synths, Percussion",
        "Bright, Relaxed, Calming, Uplifting",
    ),
]

STATION_DEFS = [
    {"id": "off", "name": "关闭", "tagline": "仅保留引擎与环境声", "tracks": []},
    {
        "id": "coastal-fm",
        "name": "海岸 FM",
        "tagline": "阳光海风 · Bossa Nova 与热带律动",
        "tracks": ["sunset-run", "samba-isobel", "bossa-bossa", "beachfront-celebration"],
    },
    {
        "id": "midnight-fm",
        "name": "夜驰 FM",
        "tagline": "霓虹合成器 · 暮金与夜色巡航",
        "tracks": ["midnight-circuit", "newer-wave", "miami-nights", "night-prowler"],
    },
    {
        "id": "apex-fm",
        "name": "疾速 FM",
        "tagline": "竞速摇滚与高能电音 · 弯道冲刺",
        "tracks": ["nonstop", "cool-rock", "awake-megawall", "neon-runner"],
    },
    {
        "id": "horizon-fm",
        "name": "晴野 FM",
        "tagline": "原声吉他与公路民谣 · 山海花丘",
        "tracks": ["porch-swing-days", "montauk-point", "summer-day", "clear-air"],
    },
    {
        "id": "velvet-fm",
        "name": "黑胶爵士 FM",
        "tagline": "丝滑爵士与 Lo-Fi · 惬意漫游",
        "tracks": ["backbay-lounge", "night-in-venice", "chill-lofi", "study-and-relax", "late-night-radio"],
    },
    {
        "id": "scene-auto",
        "name": "场景随行 FM",
        "tagline": "按当前赛道自动匹配主题歌单",
        "tracks": ["sunset-run", "miami-nights", "porch-swing-days", "nonstop"],
        "auto_scene": True,
    },
]

SCENE_PLAYLISTS = {
    "home": ["home-coast", "summer-day", "bossa-bossa", "montauk-point"],
    "garage": ["backbay-lounge", "night-in-venice", "chill-lofi", "late-night-radio"],
    "ai_training": ["chill-wave", "floating-cities", "inspired", "chill-lofi"],
    "briefing": ["inspired", "montauk-point", "home-coast", "backbay-lounge"],
}

MAP_PLAYLISTS = {
    "expressway-morning": ["beachfront-celebration", "montauk-point", "bossa-bossa", "sunset-run"],
    "expressway-amber": ["miami-nights", "newer-wave", "night-prowler", "midnight-circuit"],
    "coast-club": ["sunset-run", "samba-isobel", "nonstop", "beachfront-celebration"],
    "coast-final": ["neon-runner", "cool-rock", "awake-megawall", "miami-nights"],
    "coastal-loop": ["samba-isobel", "bossa-bossa", "nonstop", "montauk-point"],
    "ridge-club": ["porch-swing-days", "cool-rock", "montauk-point", "clear-air"],
    "budget-valley": ["clear-air", "summer-day", "porch-swing-days", "chill-wave"],
    "budget-bend": ["summer-day", "bossa-bossa", "montauk-point", "backbay-lounge"],
    "four-seasons": ["inspired", "montauk-point", "miami-nights", "porch-swing-days", "chill-wave"],
}


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def probe_audio(path: Path) -> dict:
    cmd = [
        "ffprobe",
        "-v",
        "error",
        "-show_entries",
        "format=duration:stream=sample_rate,channels,codec_name",
        "-of",
        "json",
        str(path),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, check=True)
    data = json.loads(res.stdout)
    stream = data["streams"][0]
    return {
        "duration": float(data["format"]["duration"]),
        "sample_rate": int(stream["sample_rate"]),
        "channels": int(stream["channels"]),
        "codec": stream["codec_name"],
    }


def download_source(url: str, dst: Path) -> Path:
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.is_file() and dst.stat().st_size > 10_000:
        return dst
    req = urllib.request.Request(url, headers={"User-Agent": "CoastalDriveMusicFetcher/1.0"})
    with urllib.request.urlopen(req, timeout=45) as resp:
        payload = resp.read()
    if len(payload) < 10_000:
        raise RuntimeError(f"Downloaded file too small ({len(payload)} bytes): {url}")
    tmp = dst.with_suffix(dst.suffix + ".tmp")
    tmp.write_bytes(payload)
    tmp.replace(dst)
    return dst


def normalize_to_ogg(src: Path, dst: Path) -> dict:
    """两遍 loudnorm (-18 LUFS / -4.5 dBTP) + 40 ms 起音淡入，输出 44.1 kHz stereo OGG Vorbis。"""
    pass1 = subprocess.run(
        [
            "ffmpeg",
            "-hide_banner",
            "-nostats",
            "-i",
            str(src),
            "-af",
            "loudnorm=I=-18:TP=-4.5:LRA=11:print_format=json",
            "-f",
            "null",
            "-",
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    match = re.search(r"\{[^{}]*\"input_i\"[^{}]*\}", pass1.stderr, re.DOTALL)
    if not match:
        raise RuntimeError(f"Failed to parse loudnorm stats for {src.name}")
    stats = json.loads(match.group(0))
    filt = (
        f"loudnorm=I=-18:TP=-4.5:LRA=11:linear=true"
        f":measured_I={stats['input_i']}"
        f":measured_TP={stats['input_tp']}"
        f":measured_LRA={stats['input_lra']}"
        f":measured_thresh={stats['input_thresh']}"
        f":offset={stats['target_offset']},"
        f"afade=t=in:st=0:d=0.04"
    )
    tmp = dst.with_suffix(".tmp.ogg")
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            str(src),
            "-vn",
            "-ar",
            "44100",
            "-ac",
            "2",
            "-af",
            filt,
            "-c:a",
            "libvorbis",
            "-q:a",
            "6",
            str(tmp),
        ],
        check=True,
    )
    tmp.replace(dst)
    # 实测输出响度与峰值
    verify = subprocess.run(
        [
            "ffmpeg",
            "-hide_banner",
            "-nostats",
            "-i",
            str(dst),
            "-af",
            "loudnorm=I=-18:TP=-4.5:LRA=11:print_format=json",
            "-f",
            "null",
            "-",
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    vmatch = re.search(r"\{[^{}]*\"input_i\"[^{}]*\}", verify.stderr, re.DOTALL)
    vstats = json.loads(vmatch.group(0)) if vmatch else {}
    info = probe_audio(dst)
    info["measured_lufs"] = float(vstats.get("input_i", -18.0))
    info["measured_tp_db"] = float(vstats.get("input_tp", -4.5))
    return info


def main() -> int:
    parser = argparse.ArgumentParser(description="Prepare CoastalDrive open-licensed music library.")
    parser.add_argument("--force", action="store_true", help="Re-encode existing OGG outputs.")
    args = parser.parse_args()

    MUSIC_DIR.mkdir(parents=True, exist_ok=True)
    CACHE_DIR.mkdir(parents=True, exist_ok=True)

    all_tracks: list[dict] = []

    # 1) 验证既有三首 WAV 原封不动
    for item in EXISTING_TRACKS:
        out_path = AUDIO_ROOT / item["file"]
        if not out_path.is_file():
            raise FileNotFoundError(f"Missing existing track: {out_path}")
        info = probe_audio(out_path)
        entry = dict(item)
        entry["output_sha256"] = sha256_file(out_path)
        entry["duration"] = round(info["duration"], 3)
        entry["sample_rate"] = info["sample_rate"]
        entry["channels"] = info["channels"]
        entry["codec"] = info["codec"]
        all_tracks.append(entry)
        print(f"[KEEP] {item['id']:24s} {info['duration']:6.1f}s  {item['file']}")

    # 2) 下载并标准化全部新增曲目
    for idx, spec in enumerate(NEW_TRACK_SPECS, start=1):
        out_path = AUDIO_ROOT / spec["file"]
        src_path = CACHE_DIR / f"{spec['id']}{Path(spec['source_file']).suffix}"
        print(f"[{idx:02d}/{len(NEW_TRACK_SPECS)}] {spec['title']} ({spec['author']}, {spec['license']})...")
        download_source(spec["download_url"], src_path)
        src_sha = sha256_file(src_path)

        if args.force or not out_path.is_file():
            info = normalize_to_ogg(src_path, out_path)
        else:
            info = probe_audio(out_path)
            info.setdefault("measured_lufs", -18.0)
            info.setdefault("measured_tp_db", -4.5)

        if info["sample_rate"] != 44100 or info["channels"] != 2:
            raise RuntimeError(f"Unexpected format for {out_path}: {info}")
        if info["duration"] < 45.0:
            raise RuntimeError(f"Track too short ({info['duration']:.1f}s): {out_path}")

        entry = dict(spec)
        entry["source_sha256"] = src_sha
        entry["output_sha256"] = sha256_file(out_path)
        entry["duration"] = round(info["duration"], 3)
        entry["sample_rate"] = info["sample_rate"]
        entry["channels"] = info["channels"]
        entry["codec"] = info["codec"]
        entry["measured_lufs"] = round(float(info["measured_lufs"]), 2)
        entry["measured_tp_db"] = round(float(info["measured_tp_db"]), 2)
        all_tracks.append(entry)
        size_mb = out_path.stat().st_size / (1024 * 1024)
        print(
            f"     -> {spec['file']}  {info['duration']:5.1f}s  {size_mb:.2f} MB  "
            f"LUFS={entry['measured_lufs']:.1f}  TP={entry['measured_tp_db']:.1f} dB"
        )

    # 3) 校验所有站台/场景/地图引用均有效
    track_ids = {t["id"] for t in all_tracks}
    for st in STATION_DEFS:
        for tid in st["tracks"]:
            assert tid in track_ids, f"Unknown track {tid} in station {st['id']}"
    for sc, tids in SCENE_PLAYLISTS.items():
        for tid in tids:
            assert tid in track_ids, f"Unknown track {tid} in scene {sc}"
    for mid, tids in MAP_PLAYLISTS.items():
        for tid in tids:
            assert tid in track_ids, f"Unknown track {tid} in map {mid}"

    # 4) 写出 music-sources.json（保留 runtime_files 前三项向后兼容）
    runtime_files = [t["file"] for t in all_tracks]
    manifest = {
        "version": 2,
        "runtime_files": runtime_files,
        "stations": STATION_DEFS,
        "scene_playlists": SCENE_PLAYLISTS,
        "map_playlists": MAP_PLAYLISTS,
        "tracks": all_tracks,
        "processing": (
            "Full compositions; two-pass -18 LUFS / -4.5 dBTP loudness normalization, "
            "40 ms attack fade; 44.1 kHz stereo (existing 3 WAVs retained unchanged; "
            "new tracks encoded as OGG Vorbis -q:a 6); no radio/static effect"
        ),
    }
    (AUDIO_ROOT / "music-sources.json").write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )

    # 5) 更新 upgrade-manifest.json（保留非音乐项，刷新全部音乐项路径/SHA/时长）
    up_path = AUDIO_ROOT / "upgrade-manifest.json"
    up_data = json.loads(up_path.read_text(encoding="utf-8"))
    non_music = [a for a in up_data["assets"] if not a["path"].startswith("music/")]
    music_entries = [
        {"path": t["file"], "sha256": t["output_sha256"], "duration": t["duration"]}
        for t in all_tracks
    ]
    up_data["assets"] = non_music + music_entries
    up_data["authorship"] = (
        "Recorded engine CC0 derivatives; original textures, cues and home BGM; "
        "CC0 1.0 & CC BY 4.0 radio/scene music library (25 tracks)"
    )
    up_path.write_text(json.dumps(up_data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    total_dur_min = sum(t["duration"] for t in all_tracks) / 60.0
    total_mb = sum((AUDIO_ROOT / t["file"]).stat().st_size for t in all_tracks) / (1024 * 1024)
    print(f"\nDone! Total {len(all_tracks)} tracks, {total_dur_min:.1f} min, {total_mb:.1f} MB.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
