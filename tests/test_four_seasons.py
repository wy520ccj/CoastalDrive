"""四季山海长廊（four-seasons）动态天时、物理附着、音频与 UDP 宿主端到端回归测试。"""

from __future__ import annotations

import math
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))
if str(ROOT / "tools" / "ue5") not in sys.path:
    sys.path.insert(0, str(ROOT / "tools" / "ue5"))

import ue5_game_host

from dynamic_weather import CHAPTERS, DynamicWeatherDirector, format_weather_packet
from race import GameMode
from session import Session


def test_four_seasons_registered_in_ue5_maps() -> None:
    assert "four-seasons" in ue5_game_host.MAP_BY_ID
    spec = ue5_game_host.MAP_BY_ID["four-seasons"]
    assert spec.is_endless is True
    assert spec.road_shape == "hills"
    assert spec.seed == 53
    assert spec.ue_level == "/Game/Maps/FourSeasons/FourSeasons"
    assert abs(spec.tile_advance_m - ue5_game_host.AMBER_TILE_ADVANCE_M) < 1e-6


def test_dynamic_weather_director_cycles_all_seasons_and_thunderstorm() -> None:
    director = DynamicWeatherDirector(seed=53)
    seen_chapters: set[int] = set()
    max_rain = 0.0
    max_snow = 0.0
    min_sun_pitch = 0.0
    max_sun_pitch = -90.0
    saw_lightning = False
    saw_thunder = False

    station_m = 0.0
    for _ in range(3600):
        station_m += 3.0
        snap = director.update(0.1, station_m=station_m, driving=True)
        assert snap.active is True
        assert 0.0 <= snap.season_phase < 4.0
        assert 0.65 <= snap.asphalt_mu <= 1.0
        assert math.isfinite(snap.sun_pitch) and math.isfinite(snap.sun_temp)
        seen_chapters.add(snap.chapter_index)
        max_rain = max(max_rain, snap.rain_intensity)
        max_snow = max(max_snow, snap.snow_coverage)
        min_sun_pitch = min(min_sun_pitch, snap.sun_pitch)
        max_sun_pitch = max(max_sun_pitch, snap.sun_pitch)
        if snap.lightning_flash > 0.3:
            saw_lightning = True
        if snap.thunder_trigger:
            saw_thunder = True

    assert seen_chapters == {c.index for c in CHAPTERS}
    assert max_rain > 0.90, f"expected torrential rain peak, got {max_rain}"
    assert max_snow > 0.85, f"expected winter snow peak, got {max_snow}"
    assert max_sun_pitch > -12.0, f"expected low blazing sunset pitch, got {max_sun_pitch}"
    assert min_sun_pitch < -46.0, f"expected high summer sun pitch, got {min_sun_pitch}"
    assert saw_lightning, "expected lightning flashes during thunderstorm chapter"
    assert saw_thunder, "expected delayed rolling thunder trigger after lightning"


def test_dynamic_weather_chapter_dwell_duration() -> None:
    """每个天时章节在高速巡航下应稳定停留足够长时间，不会十秒内草草切走。"""
    director = DynamicWeatherDirector(seed=53)
    director.set_chapter(3, instant=True)
    station_m = 0.0
    # 以 ~108 km/h（30 m/s）连续行驶 20 秒，仍稳定保持在雷暴章节核心氛围内
    for _ in range(200):
        station_m += 3.0
        snap = director.update(0.1, station_m=station_m, driving=True)
    assert snap.chapter_index == 3
    assert snap.rain_intensity > 0.90
    assert snap.storm_intensity > 0.90


def test_weather_packet_roundtrip_format() -> None:
    director = DynamicWeatherDirector(seed=53)
    snap = director.set_chapter(3, instant=True)
    snap = director.trigger_lightning_now(azimuth_deg=8.5)
    raw = format_weather_packet(snap).decode("utf-8")
    assert raw.startswith("WEATHER 1 ")
    assert "骤雨 · 电闪雷鸣" in raw
    parts = raw.strip().split(" ")
    assert len(parts) >= 20
    assert float(parts[3]) > 0.95  # rain_intensity
    assert float(parts[15]) > 0.1  # lightning_flash

    off_raw = format_weather_packet(None).decode("utf-8")
    assert off_raw.startswith("WEATHER 0 ")


def test_four_seasons_fast_cpp_physics_and_dynamic_mu_zero_emergencies() -> None:
    spec = ue5_game_host.MAP_BY_ID["four-seasons"]
    session = Session(
        spec.seed,
        track=spec.track,
        road_shape=spec.road_shape,
        physics_workers=0,
        independent_clock=False,
        physics_backend="fast_cpp",
    )
    try:
        session.start(spec.seed, countdown=False, mode=GameMode.FREE_DRIVE, track=spec.track)
        # 模拟暴雨湿地路面动态降附着，确认零求解器应急阻尼且交通不受干扰
        session.simulation.set_surface_zones([
            {
                "s_start": -1.0e8,
                "s_end": 1.0e8,
                "lat_min": -40.0,
                "lat_max": 40.0,
                "mu": 0.74,
                "kind": 0,
                "value": 0.0,
            }
        ])
        for _ in range(120):
            session.tick()
        snap = session.current
        assert all(math.isfinite(v) for v in snap.player.position)
        assert snap.solver_diagnostics.emergency_damped_count == 0
        assert len(snap.traffic) == 12
    finally:
        session.close()


def test_weather_audio_assets_exist_and_non_empty() -> None:
    audio_dir = ROOT / "assets" / "game" / "audio" / "weather"
    for fname in ("rain_loop.wav", "wind_loop.wav", "thunder_01.wav", "thunder_02.wav", "thunder_03.wav"):
        p = audio_dir / fname
        assert p.is_file(), f"missing weather wav: {p}"
        assert p.stat().st_size > 100_000


def test_ue5_game_host_four_seasons_commands(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("COASTAL_USER_DATA_DIR", str(tmp_path))
    host = ue5_game_host.UE5GameHost(
        ue_port=0,
        sim_port=0,
        map_id="four-seasons",
        run_mode="endless",
        disable_audio=True,
        physics_backend="fast_cpp",
    )
    try:
        assert host.active_map.id == "four-seasons"
        w0 = host._update_dynamic_weather(0.05)
        assert w0 is not None and w0.active is True

        host._apply_command(1, {"op": "set_weather_chapter", "chapter": 3, "instant": True, "trigger_lightning": True})
        assert host._weather_snapshot is not None
        assert host._weather_snapshot.chapter_index == 3
        assert host._weather_snapshot.rain_intensity > 0.95
        assert host._weather_snapshot.lightning_seq >= 1

        host._apply_command(2, {"op": "cycle_weather"})
        assert "天时切换" in host._toast_text
    finally:
        host.close()
