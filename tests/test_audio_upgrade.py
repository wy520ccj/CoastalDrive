"""转速跨档、负载响应、材质选择及音乐生命周期回归。"""

import hashlib
import json
import math
from dataclasses import replace
from itertools import pairwise

from panda3d.core import AudioManager
from test_soundscape import event, frame, make_soundscape, phase

from audio.engine import RPM_BANDS, band_mix
from paths import resource_root
from settings import AudioSettingsStore
from simulation import Simulation


def test_rpm_band_boundaries_keep_equal_power_and_matching_firing_rate():
    for rpm in range(900, 7601, 17):
        lower, upper, left, right = band_mix(rpm)
        assert upper - lower == 1
        assert abs(left * left + right * right - 1) < 1e-12
        assert 0 <= left <= 1 and 0 <= right <= 1
    sound, _ = make_soundscape()
    sound.update(frame(0, rpm=3900), phase("driving"), None, .1)
    for i, pair in enumerate(sound.engine_audio.layers):
        assert abs(pair[0].rate * RPM_BANDS[i] - sound.engine_audio.rpm) < 1e-8


def test_load_changes_timbre_and_shift_releases_after_short_cut():
    sound, _ = make_soundscape()
    steady = frame(0, rpm=3200)
    steady.player = replace(steady.player, throttle=1)
    for _ in range(10):
        sound.update(steady, phase("driving"), None, .1)
    coast, loaded = sound.engine_audio.layers[2]
    assert loaded.volumes[-1] > coast.volumes[-1] * 10
    level = sound.engine_audio.level
    steady.player = replace(steady.player, gear=2)
    sound.update(steady, phase("driving"), None, .03)
    assert sound.engine_audio.level < level
    for _ in range(10):
        sound.update(steady, phase("driving"), None, .1)
    assert math.isclose(sound.engine_audio.level, level, abs_tol=.002)
    steady.player = replace(steady.player, throttle=0)
    for _ in range(10):
        sound.update(steady, phase("driving"), None, .1)
    assert coast.volumes[-1] > loaded.volumes[-1] * 10


def test_default_engine_leaves_headroom_for_collision_and_radio():
    sound, _ = make_soundscape()
    state = frame(0, rpm=6500)
    state.player = replace(state.player, throttle=1)
    for _ in range(20):
        sound.update(state, phase("driving"), None, .1)
    assert sound.engine_audio.level <= .191
    sound.update(frame(0, (event(1, 12000),)), phase("driving"), None, .016)
    attack = next(voice for voice in sound.impact_audio.voices if voice.layer == "transient")
    body = next(voice for voice in sound.impact_audio.voices if voice.layer == "body")
    assert body.gain > .90
    assert body.gain > attack.gain * 1.3


def test_music_format_headroom_and_distinct_licensed_sources():
    import wave
    from array import array

    root = resource_root() / "assets/game/audio"
    credits = json.loads((root / "music-sources.json").read_text(encoding="utf-8"))
    tracks = credits["tracks"]
    assert len(tracks) == 25
    assert {"USUAN1700069", "USUAN1200051"}.issubset({t.get("isrc") for t in tracks})
    assert len({t["source_sha256"] for t in tracks}) == len(tracks)
    assert len({t["author"] for t in tracks}) >= 5
    allowed_licenses = {"CC BY 4.0", "CC0 1.0", "Project Original"}
    assert all(t["license"] in allowed_licenses for t in tracks)
    for t in tracks:
        path = root / t["file"]
        assert path.is_file()
        assert hashlib.sha256(path.read_bytes()).hexdigest() == t["output_sha256"]
        assert (t["sample_rate"], t["channels"]) == (44100, 2)
        if t["file"].endswith(".ogg"):
            assert -19.5 <= t["measured_lufs"] <= -16.5
            assert t["measured_tp_db"] <= -3.0
    for path in (root / "music").glob("*.wav"):
        with wave.open(str(path), "rb") as clip:
            assert (clip.getframerate(), clip.getnchannels(), clip.getsampwidth()) == (44100, 2, 2)
            pcm = array("h", clip.readframes(clip.getnframes()))
        assert 0 < max(abs(x) for x in pcm) / 32768 < .7
    # 首页原海岸曲已统一压为 OGG Vorbis（保留原始 source_sha256 血缘）。
    home_meta = next(t for t in tracks if t["id"] == "home-coast")
    assert home_meta["source_sha256"] == (
        "c0a3a3cf5a528286bad98fea1104d5a68279e0f2c14e0db765d54703e44fbf0f")
    assert hashlib.sha256((root / "music/home-coast.ogg").read_bytes()).hexdigest() == (
        "898f76f384a59fdbb976933f99bb73d2b6f3afe1c8203354465e8872be18bcd9")
    # 校验所有电台、场景歌单与 8 张赛道随行歌单引用全部有效。
    track_ids = {t["id"] for t in tracks}
    assert len(credits["stations"]) == 7
    for st in credits["stations"]:
        assert all(tid in track_ids for tid in st["tracks"])
    assert set(credits["scene_playlists"]) >= {"home", "garage", "ai_training", "briefing"}
    for tids in credits["scene_playlists"].values():
        assert len(tids) >= 3 and all(tid in track_ids for tid in tids)
    assert len(credits["map_playlists"]) >= 3
    for flag_id in ("coastal-corridor", "mountain-touge", "metro-interchange"):
        assert flag_id in credits["map_playlists"]
    for tids in credits["map_playlists"].values():
        assert len(tids) >= 3 and all(tid in track_ids for tid in tids)


def test_surface_and_braking_are_speed_gated():
    sound, _ = make_soundscape()
    state = frame(0, speed=0)
    state.player = replace(state.player, brake=1, lateral_acceleration=15)
    sound.update(state, phase("driving"), None, .1)
    assert sound.driving_audio.levels["tire"] == 0
    state.player = replace(state.player, speed=28)
    for _ in range(10):
        sound.update(state, phase("driving"), None, .1)
    assert sound.driving_audio.levels["tire"] > .08
    state.player = replace(state.player, surface="grass")
    for _ in range(10):
        sound.update(state, phase("driving"), None, .1)
    assert sound.driving_audio.levels["gravel"] > .10
    assert sound.driving_audio.levels["tire"] < .001


def test_radio_switch_pause_resume_and_independent_volume():
    sound, _ = make_soundscape()
    for _ in range(12):
        sound.update(frame(0), phase("driving"), None, .1)
    first_id = sound.music.radio_info()["track_id"]
    first_idx = sound.music.track_index_by_id[first_id]
    assert first_id in sound.music.station_defs[1]["tracks"]
    track = sound.music.tracks[first_idx]
    track.time = 17.5
    sound.update(frame(0), phase("paused"), None, .1)
    assert not any(sound.music.playing)
    sound.update(frame(0), phase("driving"), None, .1)
    assert track.time == 17.5
    for _ in range(10):
        sound.update(frame(0), phase("driving"), None, .1)
    sound.music.select(2)
    sound.update(frame(0), phase("driving"), None, .1)
    second_id = sound.music.radio_info()["track_id"]
    second_idx = sound.music.track_index_by_id[second_id]
    assert second_id in sound.music.station_defs[2]["tracks"]
    assert sum(sound.music.playing) == 1 and sound.music.playing[second_idx]
    for _ in range(10):
        sound.update(frame(0), phase("driving"), None, .1)
    assert sum(sound.music.playing) == 1 and sound.music.playing[second_idx]
    sound.set_volumes(100, 0, 60)
    sound.update(frame(0), phase("driving"), None, .1)
    assert not sound.loops_playing and sound.music.playing[second_idx]
    sound.music.select(0)
    for _ in range(10):
        sound.update(frame(0), phase("driving"), None, .1)
    assert not any(sound.music.playing)
    sound.close()
    assert all(not active for active in sound.music.playing)


def test_home_bgm_radio_preview_pause_and_driving_use_separate_tracks():
    sound, _ = make_soundscape()
    sound.music.select(2)
    for _ in range(10):
        sound.update(frame(0), phase("menu"), None, .1)
    home_id = sound.music.scene_info()["track_id"]
    home_idx = sound.music.track_index_by_id[home_id]
    assert home_id in sound.music.scene_playlists["home"]
    assert sum(sound.music.playing) == 1 and sound.music.playing[home_idx]
    sound.update(frame(0), phase("paused"), None, .1)
    assert not any(sound.music.playing)
    sound.music.select(1)
    for _ in range(10):
        sound.update(frame(0), phase("paused"), None, .1, music_preview=True)
    preview_id = sound.music.radio_info()["track_id"]
    preview_idx = sound.music.track_index_by_id[preview_id]
    assert preview_id in sound.music.station_defs[1]["tracks"]
    assert sum(sound.music.playing) == 1 and sound.music.playing[preview_idx]
    assert not sound.loops_playing
    sound.music.select(0)
    for _ in range(10):
        sound.update(frame(0), phase("menu"), None, .1, music_preview=True)
    assert not any(sound.music.playing)
    for _ in range(10):
        sound.update(frame(0), phase("menu"), None, .1)
    assert sum(sound.music.playing) == 1 and sound.music.playing[home_idx]
    sound.music.select(2)
    for _ in range(10):
        sound.update(frame(0), phase("driving"), None, .1)
        assert sum(sound.music.playing) <= 1
    drive_id = sound.music.radio_info()["track_id"]
    drive_idx = sound.music.track_index_by_id[drive_id]
    assert drive_id in sound.music.station_defs[2]["tracks"]
    assert sum(sound.music.playing) == 1 and sound.music.playing[drive_idx]
    sound.close()


def test_scene_contexts_next_track_and_auto_scene_radio():
    from panda3d.core import AudioSound

    sound, _ = make_soundscape()
    # 切换到车库场景应播放车库专属歌单内曲目
    for _ in range(10):
        sound.update(frame(0), phase("menu"), None, .1, scene_context="garage")
    garage_info = sound.music.scene_info()
    assert garage_info["station_name"] == "海岸车库"
    assert garage_info["track_id"] in sound.music.scene_playlists["garage"]
    garage_idx = sound.music.track_index_by_id[garage_info["track_id"]]
    assert sum(sound.music.playing) == 1 and sound.music.playing[garage_idx]

    # 切换到 AI 训练工坊应播放科技专注歌单内曲目
    for _ in range(12):
        sound.update(frame(0), phase("menu"), None, .1, scene_context="ai_training")
    ai_info = sound.music.scene_info()
    assert ai_info["track_id"] in sound.music.scene_playlists["ai_training"]
    ai_idx = sound.music.track_index_by_id[ai_info["track_id"]]
    assert sum(sound.music.playing) == 1 and sound.music.playing[ai_idx]

    # 切到 疾速 FM（station 3）并按 B 切歌：绝不立刻重复且自然播完无缝推进
    sound.music.select(3)
    for _ in range(12):
        sound.update(frame(0), phase("driving"), None, .1)
    first = sound.music.radio_info()
    assert first["station_name"] == "疾速 FM"
    assert first["track_id"] in sound.music.station_defs[3]["tracks"]
    nxt = sound.music.next_track(1, phase="driving")
    assert nxt["track_id"] != first["track_id"] and nxt["track_index"] == 2
    assert nxt["track_id"] in sound.music.station_defs[3]["tracks"]
    for _ in range(12):
        sound.update(frame(0), phase("driving"), None, .1)
        assert sum(sound.music.playing) <= 1
    nxt_idx = sound.music.track_index_by_id[nxt["track_id"]]
    assert sound.music.playing[nxt_idx]

    # 模拟自然播完自动连播下一首（且不与前两首重复）
    sound.music.tracks[nxt_idx].status = lambda: AudioSound.READY
    sound.update(frame(0), phase("driving"), None, .1)
    after_end = sound.music.radio_info()
    assert after_end["track_id"] in sound.music.station_defs[3]["tracks"]
    assert after_end["track_id"] not in {first["track_id"], nxt["track_id"]}

    # 场景随行 FM（station 6）按赛道地图匹配歌单
    sound.music.select(6)
    for _ in range(12):
        sound.update(frame(0), phase("driving"), None, .1, map_id="expressway-amber")
    amber_info = sound.music.radio_info()
    assert amber_info["station_name"] == "场景随行 FM"
    assert amber_info["track_id"] in sound.music.map_playlists["expressway-amber"]
    for _ in range(12):
        sound.update(frame(0), phase("driving"), None, .1, map_id="ridge-club")
    ridge_info = sound.music.radio_info()
    assert ridge_info["track_id"] in sound.music.map_playlists["ridge-club"]
    sound.close()


def test_music_shuffle_bag_randomness_and_anti_repeat():
    # 1) 多次独立实例起播同一电台应出现多首不同首曲（彻底告别每次总从第 1 首起播）
    first_picks = set()
    for _ in range(18):
        s, _ = make_soundscape()
        s.music.select(2)
        first_picks.add(s.music.radio_info()["track_id"])
        s.close()
    assert len(first_picks) >= 4

    # 2) 单轮洗牌袋不重复遍历全部曲目，跨轮重洗时首曲不与上一轮末曲重复
    s, _ = make_soundscape()
    s.music.select(2)
    station_tracks = s.music.station_defs[2]["tracks"]
    seen_round1 = [s.music.radio_info()["track_id"]]
    for _ in range(len(station_tracks) - 1):
        seen_round1.append(s.music.next_track(1, phase="driving")["track_id"])
    assert set(seen_round1) == set(station_tracks)
    assert len(seen_round1) == len(station_tracks)
    first_round2 = s.music.next_track(1, phase="driving")["track_id"]
    assert first_round2 != seen_round1[-1]
    s.close()


def test_collision_materials_choose_different_weight_and_attack_layers():
    selections = []
    for material in ("vehicle", "metal_barrier", "hard_solid"):
        sound, _ = make_soundscape()
        sound.update(frame(0, (event(1, 12000, material=material),)), phase("driving"), None)
        selections.append({v.layer: v.variant.rsplit("_", 1)[0]
                           for v in sound.impact_audio.voices})
        sound.close()
    assert len({s["body"] for s in selections}) == 3
    assert len({s["transient"] for s in selections}) == 3
    assert all("crunch" in s and "debris" in s for s in selections)


def test_standalone_collision_finishes_without_baked_in_sliding_tail():
    for material in ("vehicle", "metal_barrier", "hard_solid"):
        sound, _ = make_soundscape()
        sound.update(frame(0, (event(1, 22000, material=material),)), phase("driving"), None)
        assert sound.impact_audio.voices
        for tick in range(1, 34):
            sound.update(frame(tick/60), phase("driving"), None, 1/60)
        assert sound.impact_audio.voices == []
        assert sound.impact_audio.scrape_sound is None


def test_wider_current_chassis_corner_keeps_head_on_contact_zone():
    assert Simulation._contact_zone((-1.05, 2.15, .42), (0, -1, 0)) == "front"
    assert Simulation._contact_zone((1.05, 2.15, .42), (-1, 0, 0)) == "right"


def test_audio_settings_migrate_old_file_and_save_radio(tmp_path):
    path = tmp_path / "audio.json"
    path.write_text('{"master_volume": 70, "effects_volume": 80}')
    store = AudioSettingsStore(path)
    assert (store.master_volume, store.effects_volume, store.music_volume) == (70, 80, 55)
    assert store.save(70, 80, 45, 6)
    restored = AudioSettingsStore(path)
    assert (restored.music_volume, restored.radio_station) == (45, 6)


def test_upgrade_manifest_matches_actual_assets():
    root = resource_root() / "assets/game/audio"
    manifest = json.loads((root / "upgrade-manifest.json").read_text())
    assert len(manifest["assets"]) == 48
    for entry in manifest["assets"]:
        assert hashlib.sha256((root / entry["path"]).read_bytes()).hexdigest() == entry["sha256"]
    assert all(entry["duration"] > 45 for entry in manifest["assets"]
               if entry["path"].startswith("music/"))


def test_radio_preloads_samples_and_never_overlaps_during_rapid_switches():
    sound, _ = make_soundscape()
    for track in sound.music.tracks:
        expected_mode = AudioManager.SM_sample if track.path.endswith(".wav") else AudioManager.SM_stream
        assert track.mode == expected_mode
    for tick in range(300):
        if tick % 7 == 0:
            sound.music.select((tick // 7) % 7)
        state = phase("paused" if tick % 31 == 0 else "driving")
        sound.update(frame(tick/120), state, None, 1/120)
        assert sum(sound.music.playing) <= 1
    sound.music.select(2)
    for _ in range(24):
        sound.update(frame(0), phase("driving"), None, 1/120)
    active_id = sound.music.radio_info()["track_id"]
    active_idx = sound.music.track_index_by_id[active_id]
    assert active_id in sound.music.station_defs[2]["tracks"]
    assert sum(sound.music.playing) == 1 and sound.music.playing[active_idx]
    sound.close()


def test_recorded_engine_loops_have_signal_and_no_seam_spike():
    import wave
    from array import array

    root = resource_root() / "assets/game/audio"
    for path in (root / "engine").glob("*.wav"):
        with wave.open(str(path), "rb") as clip:
            samples = array("h", clip.readframes(clip.getnframes()))
        assert len(samples) >= .3 * 44100
        # 环缝跳变须落在实录正常相邻采样差值内，避免每圈固定出现一次爆音。
        derivative_rms = math.sqrt(sum((b-a)**2 for a, b in pairwise(samples))
                                   / (len(samples)-1))
        assert derivative_rms > 1
        assert abs(samples[0]-samples[-1]) < derivative_rms * 4


def test_sfx_manifest_matches_actual_assets_and_formats():
    import wave
    from array import array

    root = resource_root() / "assets/game/audio"
    manifest = json.loads((root / "sfx-manifest.json").read_text(encoding="utf-8"))
    assets = manifest["assets"]
    assert len(assets) == 24
    for entry in assets:
        path = root / entry["file"]
        assert path.is_file()
        assert hashlib.sha256(path.read_bytes()).hexdigest() == entry["output_sha256"]
        assert entry["license"] in {"CC0 1.0", "Project Original"}
        assert entry["duration"] > 0.1
        if entry["file"].endswith(".wav"):
            with wave.open(str(path), "rb") as clip:
                assert (clip.getframerate(), clip.getnchannels(), clip.getsampwidth()) == (44100, 1, 2)
                pcm = array("h", clip.readframes(clip.getnframes()))
            assert 0 < max(abs(x) for x in pcm) / 32768 < 0.9


def test_vehicle_fx_shift_bov_abs_reverse_whoosh_and_ambient():
    from types import SimpleNamespace

    from vehicle_state import CarState, Control

    sound, _ = make_soundscape()
    # 1) 初始驾驶并升挡 + 高转松油触发换挡/回火/涡轮泄压
    s0 = frame(0.0, rpm=5600, speed=32)
    s0.player = replace(s0.player, gear=2, throttle=0.95)
    sound.update(s0, phase("driving"), Control(throttle=0.95), .05, map_id="coast-club")
    assert sound.ambient_audio.playing["ocean_waves"]

    s1 = frame(0.1, rpm=5500, speed=34)
    s1.player = replace(s1.player, gear=3, throttle=0.0)
    sound.update(s1, phase("driving"), Control(throttle=0.0), .05, map_id="coast-club")
    assert sound.vehicle_fx.gear_shift.play_count == 1
    assert sound.vehicle_fx.exhaust_pop.play_count >= 1
    assert sound.vehicle_fx.turbo_bov.play_count == 1

    # 2) ABS 脉冲与倒挡齿轮轻啸
    s_abs = frame(0.2, rpm=3200, speed=26)
    s_abs.player = replace(s_abs.player, gear=3, brake=0.95, abs_enabled=True, acceleration=-8.5)
    for _ in range(5):
        sound.update(s_abs, phase("driving"), Control(brake=0.95), .05, map_id="ridge-club")
    assert sound.vehicle_fx._abs_playing
    assert sound.ambient_audio.playing["forest_birds"]

    s_rev = frame(0.5, rpm=1900, speed=6.0)
    s_rev.player = replace(s_rev.player, gear=-1, brake=0.0)
    for _ in range(5):
        sound.update(s_rev, phase("driving"), Control(direction=-1, throttle=0.4), .05, map_id="budget-valley")
    assert sound.vehicle_fx._rev_playing
    assert sound.ambient_audio.playing["valley_stream"]

    # 3) 3D 车流高速错车呼啸
    npc_before = CarState((2.8, 4.0, 0.5), speed=12.0, active=True)
    npc_after = CarState((2.8, -3.0, 0.5), speed=12.0, active=True)
    sound.update(frame(0.8, speed=34.0, traffic=(npc_before,)), phase("driving"), None, .05, map_id="expressway-amber")
    sound.update(frame(0.85, speed=34.0, traffic=(npc_after,)), phase("driving"), None, .05, map_id="expressway-amber")
    assert sum(w.play_count for w in sound.vehicle_fx.whooshes) == 1
    played_whoosh = next(w for w in sound.vehicle_fx.whooshes if w.play_count == 1)
    assert played_whoosh.position[0] > 0.5  # 右侧超车

    # 4) 雨天湿路轮胎溅水 + 原地复位 + 鸣笛 + 车库扩展 cue
    rain = SimpleNamespace(active=True, rain_intensity=0.85, wind_strength=0.4, thunder_trigger=False)
    for _ in range(5):
        sound.update(frame(1.0, speed=25.0, events=("player_reset",)), phase("driving"), None, .08,
                     weather=rain, map_id="four-seasons")
    assert sound.ambient_audio.playing["wet_spray"]
    assert sound.vehicle_fx.recover_ok.play_count >= 1
    sound.play_horn()
    sound.play_ignition()
    assert sound.vehicle_fx.car_horn.play_count == 1
    assert sound.vehicle_fx.ignition.play_count == 1
    for cue_name in ("garage_wrench", "paint_spray", "car_rev", "camera", "ai_engage", "ai_disengage", "gate_pass"):
        sound.cues.play(cue_name)
        assert sound.cues.sounds[cue_name].play_count == 1
    sound.close()

