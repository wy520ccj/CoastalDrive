"""多电台与场景歌单音乐系统：支持洗牌袋强随机连播、跨台去重、手切切歌、场景专属 BGM、赛道随行与暂停续播。"""

import json
import math
import random
from collections import deque

from panda3d.core import AudioManager, AudioSound, Filename

STATIONS = (
    "关闭",
    "海岸 FM",
    "夜驰 FM",
    "疾速 FM",
    "晴野 FM",
    "黑胶爵士 FM",
    "场景随行 FM",
)

SCENE_LABELS = {
    "home": "海岸主页",
    "garage": "海岸车库",
    "ai_training": "AI 训练工坊",
    "briefing": "赛事简报",
}


class MusicAudio:
    def __init__(self, base, directory, station=1, *, shuffle=True, rng=None):
        manifest = json.loads((directory / "music-sources.json").read_text(encoding="utf-8"))
        files = manifest["runtime_files"]
        # 既有 WAV 保持样本预载（兼容既有测试）；新增 OGG 使用流式解码，低内存占用。
        self.tracks = tuple(
            base.musicManager.getSound(
                Filename.fromOsSpecific(str(directory / name)),
                False,
                AudioManager.SM_sample if name.lower().endswith(".wav") else AudioManager.SM_stream,
            )
            for name in files
        )
        for sound in self.tracks:
            sound.setLoop(False)
            sound.setVolume(0)

        self.track_meta = list(manifest.get("tracks", []))
        self.track_index_by_id = {}
        file_to_index = {name: idx for idx, name in enumerate(files)}
        for meta in self.track_meta:
            rel = meta.get("file")
            tid = meta.get("id")
            if tid and rel in file_to_index:
                self.track_index_by_id[tid] = file_to_index[rel]

        self.station_defs = list(manifest.get("stations", []))
        self.scene_playlists = dict(manifest.get("scene_playlists", {}))
        self.map_playlists = dict(manifest.get("map_playlists", {}))

        # 若缺少新版歌单定义（兼容极旧精简清单），按默认 3 首回退。
        if not self.station_defs:
            self.station_defs = [
                {"id": "off", "name": "关闭", "tagline": "", "tracks": []},
                {"id": "coastal-fm", "name": "海岸 FM", "tagline": "", "tracks": ["sunset-run"]},
                {"id": "midnight-fm", "name": "夜驰 FM", "tagline": "", "tracks": ["midnight-circuit"]},
            ]
        if not self.scene_playlists:
            self.scene_playlists = {"home": ["home-coast"]}
        if not self.track_index_by_id and len(self.tracks) >= 3:
            self.track_index_by_id = {"sunset-run": 0, "midnight-circuit": 1, "home-coast": 2}

        self.station = max(0, min(len(STATIONS) - 1, int(station)))
        self.scene_context = "home"
        self.map_id = ""
        self.shuffle = bool(shuffle)
        # 默认使用操作系统真熵随机源，确保每次启动、切台与新一轮连播都具有强随机性。
        self._rng = rng if rng is not None else random.SystemRandom()
        self.levels = [0.0] * len(self.tracks)
        self.playing = [False] * len(self.tracks)
        self.positions = [0.0] * len(self.tracks)
        self._playlist_order = {}
        self._playlist_cursor = {}
        self._recent_tracks = deque(maxlen=4)
        self._last_started_track = -1
        self.duck = 1.0
        self.track_change_revision = 0
        self._playlist_cache_key = None
        self._playlist_cache_val = None
        self._playlist_sig: dict[str, tuple[int, ...]] = {}
        self._last_vol = [-1.0] * len(self.tracks)

    def _build_bag(self, indices, *, avoid=()):
        """按 Fisher-Yates 洗牌构建新一轮播放袋，优先避开刚播过或近期播放曲目作为首曲。"""
        bag = list(indices)
        if not self.shuffle or len(bag) <= 1:
            return bag
        self._rng.shuffle(bag)
        avoid_set = {idx for idx in avoid if idx is not None and idx >= 0}
        if bag[0] in avoid_set:
            fresh = [pos for pos, tid in enumerate(bag) if tid not in avoid_set]
            if fresh:
                swap_pos = self._rng.choice(fresh)
                bag[0], bag[swap_pos] = bag[swap_pos], bag[0]
        return bag

    def _ensure_bag(self, key, indices):
        """获取指定歌单的当前洗牌袋；若歌单首次使用或曲目集合已变更则生成新洗牌袋。"""
        sig = tuple(indices)
        existing = self._playlist_order.get(key)
        if existing is None or self._playlist_sig.get(key) != sig:
            avoid = list(self._recent_tracks)
            if self._last_started_track >= 0:
                avoid.append(self._last_started_track)
            self._playlist_order[key] = self._build_bag(indices, avoid=avoid)
            self._playlist_sig[key] = sig
            self._playlist_cursor[key] = 0
        return self._playlist_order[key]

    def _record_recent(self, track_idx):
        if track_idx < 0:
            return
        self._last_started_track = track_idx
        if track_idx in self._recent_tracks:
            self._recent_tracks.remove(track_idx)
        self._recent_tracks.append(track_idx)

    def reshuffle(self, key=None):
        """重置指定（或全部）歌单的洗牌袋，下次起播将从全新随机顺序选取。"""
        if key is None:
            self._playlist_order.clear()
            self._playlist_cursor.clear()
        else:
            self._playlist_order.pop(key, None)
            self._playlist_cursor.pop(key, None)

    def select(self, station):
        next_station = max(0, min(len(STATIONS) - 1, int(station)))
        if next_station != self.station:
            self.station = next_station
            # 切到新电台时强制重洗该电台洗牌袋，避免每次切台都落回旧首曲。
            if self.shuffle and next_station > 0:
                self._playlist_order.pop(f"station:{next_station}", None)
                self._playlist_cursor.pop(f"station:{next_station}", None)
                if self.map_id:
                    self._playlist_order.pop(f"map:{self.map_id}", None)
                    self._playlist_cursor.pop(f"map:{self.map_id}", None)

    def set_context(self, *, scene_context=None, map_id=None):
        if scene_context is not None and scene_context in SCENE_LABELS:
            if scene_context != self.scene_context and self.shuffle:
                self._playlist_order.pop(f"scene:{scene_context}", None)
                self._playlist_cursor.pop(f"scene:{scene_context}", None)
            self.scene_context = scene_context
        if map_id is not None:
            new_map = str(map_id)
            if new_map != self.map_id and self.shuffle and new_map:
                self._playlist_order.pop(f"map:{new_map}", None)
                self._playlist_cursor.pop(f"map:{new_map}", None)
            self.map_id = new_map

    def _resolve_playlist(self, phase, *, preview=False):
        cache_key = (phase, bool(preview), self.station, self.scene_context, self.map_id)
        if cache_key == self._playlist_cache_key and self._playlist_cache_val is not None:
            return self._playlist_cache_val
        if phase == "menu" and not preview:
            ctx = self.scene_context if self.scene_context in self.scene_playlists else "home"
            ids = self.scene_playlists.get(ctx) or self.scene_playlists.get("home") or []
            indices = [self.track_index_by_id[tid] for tid in ids if tid in self.track_index_by_id]
            res = (f"scene:{ctx}", indices, SCENE_LABELS.get(ctx, "海岸主页"), "场景背景音乐")
        elif self.station <= 0 or self.station >= len(self.station_defs):
            res = ("station:0", [], STATIONS[0], "仅保留引擎与环境声")
        else:
            st = self.station_defs[self.station]
            if st.get("auto_scene") and self.map_id and self.map_id in self.map_playlists:
                ids = self.map_playlists[self.map_id]
                indices = [self.track_index_by_id[tid] for tid in ids if tid in self.track_index_by_id]
                if indices:
                    res = (f"map:{self.map_id}", indices, st["name"], st.get("tagline", ""))
                else:
                    ids = st.get("tracks", [])
                    indices = [self.track_index_by_id[tid] for tid in ids if tid in self.track_index_by_id]
                    res = (f"station:{self.station}", indices, st["name"], st.get("tagline", ""))
            else:
                ids = st.get("tracks", [])
                indices = [self.track_index_by_id[tid] for tid in ids if tid in self.track_index_by_id]
                res = (f"station:{self.station}", indices, st["name"], st.get("tagline", ""))
        self._playlist_cache_key = cache_key
        self._playlist_cache_val = res
        return res

    def _target_for(self, phase, *, preview=False):
        key, indices, _, _ = self._resolve_playlist(phase, preview=preview)
        if not indices:
            return key, [], -1, 0
        bag = self._ensure_bag(key, indices)
        cursor = self._playlist_cursor.get(key, 0) % len(bag)
        return key, bag, bag[cursor], cursor

    def _advance_playlist(self, key, raw_indices, step=1):
        """在洗牌袋内推进或回退；一轮播完后自动重新洗牌且杜绝相邻两首重复。"""
        bag = self._ensure_bag(key, raw_indices)
        prev_cursor = self._playlist_cursor.get(key, 0) % len(bag)
        prev_track = bag[prev_cursor]
        if step >= 0:
            next_cursor = prev_cursor + 1
            if next_cursor >= len(bag):
                avoid = [prev_track]
                if len(raw_indices) > 2:
                    avoid.extend(list(self._recent_tracks)[-2:])
                bag = self._build_bag(raw_indices, avoid=avoid)
                self._playlist_order[key] = bag
                next_cursor = 0
        else:
            next_cursor = (prev_cursor - 1) % len(bag)
        self._playlist_cursor[key] = next_cursor
        return bag[next_cursor]

    def next_track(self, step=1, *, phase="driving", preview=False):
        """在当前电台或场景歌单内切换下一首/上一首，并从头起播新曲。"""
        key, raw_indices, _, _ = self._resolve_playlist(phase, preview=preview)
        if not raw_indices:
            return self.now_playing(phase, preview=preview)
        next_idx = self._advance_playlist(key, raw_indices, step=step)
        self.positions[next_idx] = 0.0
        # 单曲歌单重播时强制停掉当前流以便从 0 秒淡入。
        if len(raw_indices) == 1 and self.playing[next_idx]:
            self.tracks[next_idx].stop()
            self.playing[next_idx] = False
            self.levels[next_idx] = 0.0
        self.track_change_revision += 1
        return self.now_playing(phase, preview=preview)

    def now_playing(self, phase="driving", *, preview=False):
        """返回当前电台/场景与正在播放曲目的结构化信息。"""
        _, bag, target, cursor = self._target_for(phase, preview=preview)
        _, _, station_name, tagline = self._resolve_playlist(phase, preview=preview)
        if target < 0 or target >= len(self.tracks):
            return {
                "active": False,
                "station": self.station,
                "station_name": station_name,
                "tagline": tagline,
                "track_id": "",
                "track_title": "",
                "track_author": "",
                "track_license": "",
                "track_index": 0,
                "track_count": 0,
                "display_name": STATIONS[0],
            }
        meta = self.track_meta[target] if target < len(self.track_meta) else {}
        title = meta.get("title", "")
        author = meta.get("author", "")
        display = f"{station_name} · {title}" if title else station_name
        return {
            "active": True,
            "station": self.station,
            "station_name": station_name,
            "tagline": tagline,
            "track_id": meta.get("id", ""),
            "track_title": title,
            "track_author": author,
            "track_license": meta.get("license", ""),
            "track_index": cursor + 1,
            "track_count": len(bag),
            "display_name": display,
        }

    def radio_info(self):
        """返回当前车载电台（用于驾驶 HUD、设置页与底栏）的实时信息。"""
        return self.now_playing("driving", preview=True)

    def scene_info(self):
        """返回当前非驾驶场景歌单的实时信息。"""
        return self.now_playing("menu", preview=False)

    @staticmethod
    def _track_finished(sound):
        status_fn = getattr(sound, "status", None)
        if status_fn is None:
            return False
        return status_fn() != AudioSound.PLAYING

    def update(self, phase, dt, scale, duck, *, preview=False, scene_context=None, map_id=None):
        if scene_context is not None or map_id is not None:
            self.set_context(scene_context=scene_context, map_id=map_id)
        if (phase == "paused" and not preview) or scale <= 0:
            self.stop(preserve=True)
            return

        playlist_key, bag, target, _ = self._target_for(phase, preview=preview)

        # 检测当前曲目是否自然播完；若已播完则推进洗牌袋下一首（满轮后自动重洗且不连播同曲）。
        if target >= 0 and self.playing[target] and self._track_finished(self.tracks[target]):
            self.tracks[target].stop()
            self.tracks[target].setVolume(0)
            self.playing[target] = False
            self.levels[target] = 0.0
            self.positions[target] = 0.0
            if len(bag) > 1:
                _, raw_indices, _, _ = self._resolve_playlist(phase, preview=preview)
                target = self._advance_playlist(playlist_key, raw_indices, step=1)
                self.positions[target] = 0.0
                self.track_change_revision += 1

        gain = 0.36 if phase in ("driving", "countdown") else 0.20
        self.duck += (duck - self.duck) * (1 - math.exp(-dt / (.03 if duck < self.duck else .24)))

        # 先淡出并停止旧曲，再允许新曲起播；快速往返切台/切歌也不能两首同时响。
        for i, sound in enumerate(self.tracks):
            if i == target:
                continue
            if self.levels[i] == 0.0 and not self.playing[i]:
                continue
            self.levels[i] = max(0.0, self.levels[i] - dt * 6)
            sound.setVolume(self.levels[i] * scale * self.duck)
            if self.levels[i] == 0.0 and self.playing[i]:
                self.positions[i] = sound.getTime()
                sound.stop()
                self.playing[i] = False

        if target < 0 or any(active for i, active in enumerate(self.playing) if i != target):
            return

        sound = self.tracks[target]
        self.levels[target] += max(-dt * 4, min(dt * 4, gain - self.levels[target]))
        if self.levels[target] > 0.0 and not self.playing[target]:
            sound.setTime(self.positions[target])
            sound.play()
            self.playing[target] = True
            self._record_recent(target)
        vol = self.levels[target] * scale * self.duck
        if abs(vol - self._last_vol[target]) > 5e-4 or (vol == 0.0 and self._last_vol[target] != 0.0):
            sound.setVolume(vol)
            self._last_vol[target] = vol

    def stop(self, preserve=False):
        for i, sound in enumerate(self.tracks):
            if self.playing[i]:
                if preserve:
                    self.positions[i] = sound.getTime()
                sound.stop()
            if self._last_vol[i] != 0.0:
                sound.setVolume(0)
                self._last_vol[i] = 0.0
            self.playing[i] = False
            self.levels[i] = 0.0
        if not preserve:
            self.positions = [0.0] * len(self.tracks)
