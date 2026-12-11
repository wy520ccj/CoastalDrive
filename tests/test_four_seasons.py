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
    assert "coastal-corridor" in ue5_game_host.MAP_BY_ID
    assert "mountain-touge" in ue5_game_host.MAP_BY_ID
    assert "metro-interchange" in ue5_game_host.MAP_BY_ID
    assert len(ue5_game_host.UE5_MAPS) == 3
    spec = ue5_game_host.resolve_map_spec("four-seasons")
    assert spec.id == "coastal-corridor"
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
    spec = ue5_game_host.resolve_map_spec("four-seasons")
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


def test_thunder_distance_speed_of_sound_delay_and_near_far_variation() -> None:
    """验证闪电物理距离与 343 m/s 声速延迟、近/中/远三档响度及并发队列（远雷不被近闪覆盖）。"""
    director = DynamicWeatherDirector(seed=53)
    director.set_chapter(3, instant=True)

    # 1) 显式近距劈雷（120 m -> 约 0.35 s 延迟，高响度 tier=0）vs 远山闷雷（1400 m -> 约 4.08 s 延迟，低响度 tier=2）
    director.trigger_lightning_now(azimuth_deg=-18.0, distance_m=1400.0)
    # 0.5 秒后在远雷仍在传播途中追加一道近距劈雷，两道雷声都应依次触发不互相覆盖
    for _ in range(10):
        director.update(0.05, station_m=0.0, driving=True)
    director.trigger_lightning_now(azimuth_deg=15.0, distance_m=120.0)

    triggers: list[tuple[float, int, float, float]] = []
    t = 0.0
    for _ in range(120):
        t += 0.05
        snap = director.update(0.05, station_m=0.0, driving=True)
        if snap.thunder_trigger:
            triggers.append((t, snap.thunder_tier, snap.thunder_strength, snap.thunder_distance_m))

    near_hits = [tr for tr in triggers if tr[1] == 0]
    far_hits = [tr for tr in triggers if tr[1] == 2]
    assert near_hits, f"expected near thunderclap trigger, got {triggers}"
    assert far_hits, f"expected distant thunder trigger preserved in queue, got {triggers}"
    assert near_hits[0][0] < 0.65, f"near thunder delay too long: {near_hits[0]}"
    assert far_hits[0][0] > 3.0, f"far thunder delay too short: {far_hits[0]}"
    assert near_hits[0][2] > far_hits[0][2] + 0.30, "near thunder must be significantly louder than far thunder"

    # 2) 自动雷暴演进应自然出现忽近忽远的多档雷声，不会停留在单一距离
    seen_tiers: set[int] = set()
    for _ in range(600):
        snap = director.update(0.1, station_m=0.0, driving=True)
        if snap.thunder_trigger:
            seen_tiers.add(snap.thunder_tier)
    assert seen_tiers == {0, 1, 2}, f"expected near/mid/far thunder tiers, got {seen_tiers}"


def test_weather_audio_assets_exist_and_non_empty() -> None:
    audio_dir = ROOT / "assets" / "game" / "audio" / "weather"
    expected = (
        "rain_loop.wav",
        "wind_loop.wav",
        "thunder_01.wav",
        "thunder_02.wav",
        "thunder_03.wav",
        "thunder_near_01.wav",
        "thunder_near_02.wav",
        "thunder_near_03.wav",
        "thunder_mid_01.wav",
        "thunder_mid_02.wav",
        "thunder_mid_03.wav",
        "thunder_far_01.wav",
        "thunder_far_02.wav",
        "thunder_far_03.wav",
    )
    for fname in expected:
        p = audio_dir / fname
        assert p.is_file(), f"missing weather wav: {p}"
        assert p.stat().st_size > 100_000


def test_ue5_game_host_four_seasons_commands(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("COASTAL_USER_DATA_DIR", str(tmp_path))
    host = ue5_game_host.UE5GameHost(
        ue_port=0,
        sim_port=0,
        map_id="mountain-touge",
        run_mode="free_drive",
        disable_audio=True,
        physics_backend="fast_cpp",
    )
    try:
        assert host.active_map.id == "mountain-touge"
        w0 = host._update_dynamic_weather(0.05)
        assert w0 is not None and w0.active is True

        host._apply_command(1, {"op": "set_weather_chapter", "chapter": 3, "instant": True, "trigger_lightning": True})
        assert host._weather_snapshot is not None
        assert host._weather_snapshot.chapter_index == 3
        assert host._weather_snapshot.rain_intensity > 0.95
        assert host._weather_snapshot.lightning_seq >= 1

        host._toast_text = ""
        host._apply_command(2, {"op": "cycle_weather"})
        assert host._toast_text == ""
        assert host._weather_director._target_phase == 4.0

        host._apply_command(3, {"op": "set_weather_mode", "mode": "locked", "chapter": 6, "instant": True})
        assert host._weather_snapshot.chapter_index == 6
        assert host._weather_snapshot.night_factor > 0.95
        assert host._weather_snapshot.locked is True

        host._apply_command(4, {"op": "toggle_weather_lock"})
        assert host._weather_snapshot.locked is False
    finally:
        host.close()


def test_weather_thunder_is_consumed_once_and_cleared_on_instant_switch():
    from audio.weather import WeatherAudio
    from dynamic_weather import DynamicWeatherDirector

    class _Clip:
        def __init__(self):
            self.plays = 0

        def setLoop(self, _):
            pass

        def setVolume(self, _):
            pass

        def setPlayRate(self, _):
            pass

        def setBalance(self, _):
            pass

        def stop(self):
            pass

        def play(self):
            self.plays += 1

    director = DynamicWeatherDirector(seed=53)
    director.set_chapter(3, instant=True)
    director.trigger_lightning_now(distance_m=171.5)
    snap = None
    for _ in range(15):
        snap = director.update(0.05, driving=True)
        if snap.thunder_trigger:
            break
    assert snap is not None and snap.thunder_trigger and snap.thunder_seq > 0

    audio = WeatherAudio.__new__(WeatherAudio)
    clip = _Clip()
    audio.rain = None
    audio.wind = None
    audio.thunders = (clip,)
    audio.thunder_tiers = {0: (clip,), 1: (clip,), 2: (clip,)}
    audio._rain_level = 0.0
    audio._wind_level = 0.0
    audio._playing_loops = False
    audio._tier_cursors = {0: 0, 1: 0, 2: 0}
    audio._duck_hold_s = 0.0
    audio._duck_depth = 0.0
    audio._duck_current = 1.0
    audio._last_thunder_key = None

    audio.update(snap, 0.03, 1.0, True)
    audio.update(snap, 0.03, 1.0, True)
    assert clip.plays == 1

    # 雷暴急切晴章后，旧待播雷声与闪光均应立即作废
    director.trigger_lightning_now(distance_m=343.0)
    clear_snap = director.set_chapter(0, instant=True)
    assert clear_snap.lightning_flash == 0.0
    for _ in range(30):
        s = director.update(0.05, driving=True)
        assert not s.thunder_trigger and s.lightning_flash == 0.0
