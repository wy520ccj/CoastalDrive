"""全局动态天时与气象导演（支持全部三大旗舰地图与自动流转 / 锁定单章模式）。

以平滑循环的时间/里程状态机驱动春夏秋冬与璀璨夜幕无缝融洽切换：
  0: 春 · 樱风初晴（樱瓣与嫩叶飘舞、清澈春阳）
  1: 夏 · 烈日艳阳（高悬烈日、浓翠林海与碧蓝远海）
  2: 夏末 · 烈日夕阳（低角熔金晚霞、长影与炽热余晖）
  3: 骤雨 · 电闪雷鸣（浓墨雷云、倾盆大雨、积水反光、闪电与滚雷、湿地附着降低）
  4: 秋 · 落叶金风（漫天红枫金叶飘零、清冽秋阳）
  5: 冬 · 霜雪山海（山脊与林冠覆雪、细雪纷飞、清寒冬阳）
  6: 夜 · 璀璨夜幕（深靛星月夜空、城市霓虹与路灯自发光、双远近光车灯领航）

严格保持纯状态/数据职责，不依赖渲染、UI 或物理实现；
物理层仅按权威输出读取 asphalt_mu，表现层与音频层同步消费 WeatherSnapshot。
"""

from __future__ import annotations

import math
from dataclasses import dataclass

# 完整七章节天时轮回的基准跨度（里程与时间共同推进，单章节约 40–50 秒充分沉浸）
CYCLE_DISTANCE_M = 12600.0
CYCLE_TIME_S = 630.0
MENU_CYCLE_TIME_S = 350.0
CHAPTER_HOLD_FRAC = 0.58  # 每个章节前 58% 稳定停留展现核心氛围，后 42% C1 平滑过渡至下一章节

WEATHER_MODES = ("auto", "locked")


@dataclass(frozen=True)
class WeatherChapter:
    """单个天时章节的基准锚点参数（章节间以 C1 平滑余弦曲线插值）。"""

    index: int
    key: str
    label: str
    season_phase: float       # 0=春, 1=夏, 2=秋, 3=冬 (循环至 4=春)
    sun_pitch: float          # 太阳俯仰角（负值向下照射，度）
    sun_yaw: float            # 太阳方位角（度）
    sun_temp: float           # 色温（K）
    sun_intensity: float      # 直射强度（对齐 CoastSprint -4 EV 基准）
    sun_glow: float           # 前向大气太阳光晕强度
    rain_intensity: float     # 降雨强度 0..1
    storm_intensity: float    # 雷暴乌云强度 0..1
    snow_coverage: float      # 积雪/覆霜覆盖率 0..1
    wind_strength: float      # 风力强度 0..1
    leaf_rate: float          # 飘落物密度 0..1
    leaf_kind: int            # 0=春樱嫩叶, 1=夏翠叶, 2=秋红枫金叶, 3=冬雪花
    road_wetness: float       # 路面湿滑积水反光 0..1
    asphalt_mu: float         # 物理轮胎干/湿/霜雪附着系数
    night_factor: float = 0.0 # 夜幕与都市灯火强度 0..1


CHAPTERS: tuple[WeatherChapter, ...] = (
    WeatherChapter(
        index=0,
        key="spring_blossom",
        label="春 · 樱风初晴",
        season_phase=0.00,
        sun_pitch=-32.0,
        sun_yaw=-126.0,
        sun_temp=6100.0,
        sun_intensity=4400.0,
        sun_glow=0.22,
        rain_intensity=0.0,
        storm_intensity=0.0,
        snow_coverage=0.0,
        wind_strength=0.26,
        leaf_rate=0.74,
        leaf_kind=0,
        road_wetness=0.05,
        asphalt_mu=1.00,
    ),
    WeatherChapter(
        index=1,
        key="summer_blaze",
        label="夏 · 烈日艳阳",
        season_phase=0.95,
        sun_pitch=-48.0,
        sun_yaw=-114.0,
        sun_temp=5650.0,
        sun_intensity=4750.0,
        sun_glow=0.26,
        rain_intensity=0.0,
        storm_intensity=0.0,
        snow_coverage=0.0,
        wind_strength=0.20,
        leaf_rate=0.24,
        leaf_kind=1,
        road_wetness=0.02,
        asphalt_mu=1.00,
    ),
    WeatherChapter(
        index=2,
        key="golden_sunset",
        label="夏末 · 烈日夕阳",
        season_phase=1.42,
        sun_pitch=-6.8,
        sun_yaw=-156.0,
        sun_temp=3350.0,
        sun_intensity=4850.0,
        sun_glow=0.85,
        rain_intensity=0.0,
        storm_intensity=0.04,
        snow_coverage=0.0,
        wind_strength=0.34,
        leaf_rate=0.46,
        leaf_kind=2,
        road_wetness=0.22,
        asphalt_mu=0.98,
        night_factor=0.26,
    ),
    WeatherChapter(
        index=3,
        key="thunderstorm",
        label="骤雨 · 电闪雷鸣",
        season_phase=1.72,
        sun_pitch=-24.0,
        sun_yaw=-118.0,
        sun_temp=7200.0,
        sun_intensity=380.0,
        sun_glow=0.01,
        rain_intensity=1.00,
        storm_intensity=1.00,
        snow_coverage=0.0,
        wind_strength=0.92,
        leaf_rate=0.56,
        leaf_kind=2,
        road_wetness=0.96,
        asphalt_mu=0.74,
        night_factor=0.48,
    ),
    WeatherChapter(
        index=4,
        key="autumn_leaves",
        label="秋 · 落叶金风",
        season_phase=1.96,
        sun_pitch=-22.0,
        sun_yaw=-132.0,
        sun_temp=4450.0,
        sun_intensity=4550.0,
        sun_glow=0.32,
        rain_intensity=0.0,
        storm_intensity=0.0,
        snow_coverage=0.0,
        wind_strength=0.52,
        leaf_rate=1.00,
        leaf_kind=2,
        road_wetness=0.10,
        asphalt_mu=0.96,
        night_factor=0.04,
    ),
    WeatherChapter(
        index=5,
        key="winter_snow",
        label="冬 · 霜雪山海",
        season_phase=3.00,
        sun_pitch=-20.0,
        sun_yaw=-136.0,
        sun_temp=6950.0,
        sun_intensity=3950.0,
        sun_glow=0.20,
        rain_intensity=0.0,
        storm_intensity=0.06,
        snow_coverage=0.94,
        wind_strength=0.40,
        leaf_rate=0.92,
        leaf_kind=3,
        road_wetness=0.28,
        asphalt_mu=0.82,
        night_factor=0.14,
    ),
    WeatherChapter(
        index=6,
        key="nightfall",
        label="夜 · 璀璨夜幕",
        season_phase=3.55,
        sun_pitch=-14.0,
        sun_yaw=-142.0,
        sun_temp=7800.0,
        sun_intensity=185.0,
        sun_glow=0.06,
        rain_intensity=0.0,
        storm_intensity=0.12,
        snow_coverage=0.0,
        wind_strength=0.24,
        leaf_rate=0.08,
        leaf_kind=1,
        road_wetness=0.38,
        asphalt_mu=0.96,
        night_factor=1.00,
    ),
)

CHAPTER_COUNT = len(CHAPTERS)
CHAPTER_BY_KEY: dict[str, WeatherChapter] = {c.key: c for c in CHAPTERS}


@dataclass(frozen=True)
class WeatherSnapshot:
    """供物理、音频与 UE5 渲染统一消费的动态天时快照。"""

    active: bool
    chapter_index: int
    label: str
    season_phase: float       # [0, 4)
    rain_intensity: float     # [0, 1]
    storm_intensity: float    # [0, 1]
    snow_coverage: float      # [0, 1]
    wind_strength: float      # [0, 1]
    leaf_rate: float          # [0, 1]
    leaf_kind: int            # 0..3
    road_wetness: float       # [0, 1]
    sun_pitch: float          # deg
    sun_yaw: float            # deg
    sun_temp: float           # K
    sun_intensity: float      # lux-scale
    sun_glow: float           # [0, 1]
    lightning_flash: float    # [0, 1]
    lightning_azimuth: float  # [-35, +35] deg relative to forward
    lightning_seq: int        # monotonic strike id
    asphalt_mu: float         # [0.65, 1.00]
    night_factor: float = 0.0 # [0, 1] 夜景/路灯/楼宇自发光驱动
    locked: bool = False      # True=锁定单章, False=自动流转
    lightning_distance_m: float = 350.0  # 闪电物理距离（m），联动视觉亮暗与物理声速延迟
    thunder_trigger: bool = False
    thunder_strength: float = 0.0
    thunder_distance_m: float = 350.0
    thunder_azimuth: float = 0.0
    thunder_tier: int = 1     # 0=近距震耳劈雷, 1=中距滚雷, 2=远山沉闷闷雷
    thunder_seq: int = 0      # 单调递增雷声事件序号，防止音频高频/冲击唤醒重复消费同一雷声
    weather_epoch: int = 0    # 天气世代号，切图或即时切章递增以作废旧世代未播雷声


def _smoothstep01(t: float) -> float:
    t = max(0.0, min(1.0, t))
    return t * t * (3.0 - 2.0 * t)


def _lerp(a: float, b: float, t: float) -> float:
    return a + (b - a) * t


def _lerp_season(a: float, b: float, t: float) -> float:
    """循环平滑插值 [0, 4) 季节相位（确保冬 3.28 -> 春 0.05 向前过渡而非倒转）。"""
    delta = (b - a) % 4.0
    return (a + delta * t) % 4.0


def _lerp_angle(a: float, b: float, t: float) -> float:
    delta = ((b - a + 180.0) % 360.0) - 180.0
    return a + delta * t


class DynamicWeatherDirector:
    """驱动四季山海长廊的连续动态季节、烈日夕阳、雷暴闪电与滚雷状态机。"""

    def __init__(self, *, seed: int = 53) -> None:
        self._seed = int(seed)
        self._phase = 0.0                # 连续章节相位 [0, CHAPTER_COUNT)
        self._target_phase: float | None = None
        self._locked = False
        self._last_station_m: float | None = None
        self._elapsed_s = 0.0

        # 确定性伪随机状态，供闪电间隔、方位与雷声延迟使用
        self._rng_state = (self._seed * 6364136223846793005 + 1442695040888963407) & ((1 << 64) - 1)
        self._lightning_cooldown = 1.6
        self._lightning_age = 99.0
        self._lightning_duration = 0.34
        self._lightning_azimuth = 6.0
        self._lightning_distance_m = 350.0
        self._lightning_flash_gain = 1.0
        self._lightning_seq = 0
        self._thunder_seq = 0
        self._weather_epoch = 1
        self._last_thunder_tier = -1
        # 多事件待到达雷声队列：(remaining_s, distance_m, strength, azimuth_deg, tier)
        # 防止远雷仍在传播途中时被下一道近闪覆盖丢失
        self._pending_thunders: list[tuple[float, float, float, float, int]] = []
        self._current = self._evaluate(lightning_flash=0.0, thunder_trigger=False, thunder_strength=0.0)

    def _next_rand01(self) -> float:
        x = self._rng_state
        x ^= (x >> 12) & ((1 << 64) - 1)
        x ^= (x << 25) & ((1 << 64) - 1)
        x ^= (x >> 27) & ((1 << 64) - 1)
        self._rng_state = x
        return float(((x * 2685821657736338717) & ((1 << 64) - 1)) >> 11) / float(1 << 53)

    @property
    def snapshot(self) -> WeatherSnapshot:
        return self._current

    @property
    def locked(self) -> bool:
        return self._locked

    @property
    def mode(self) -> str:
        return "locked" if self._locked else "auto"

    def set_locked(self, locked: bool) -> WeatherSnapshot:
        """切换自动流转（False）或锁定当前章节（True）。"""
        self._locked = bool(locked)
        if self._locked and self._target_phase is None:
            # 锁定后对齐至当前主章节核心氛围，防止停留在半过渡态
            idx = round(self._phase) % CHAPTER_COUNT
            self._target_phase = float(idx)
        self._current = self._evaluate(lightning_flash=self._compute_flash(), thunder_trigger=False, thunder_strength=0.0)
        return self._current

    def toggle_locked(self) -> WeatherSnapshot:
        return self.set_locked(not self._locked)

    def set_mode(self, mode: str, chapter_index: int | None = None, *, instant: bool = False) -> WeatherSnapshot:
        """统一配置全局天时模式：'auto' 自动流转 | 'locked' 锁定指定章节。"""
        norm_mode = "locked" if str(mode).strip().lower() == "locked" else "auto"
        self._locked = norm_mode == "locked"
        if chapter_index is not None:
            return self.set_chapter(chapter_index, instant=instant)
        if self._locked and self._target_phase is None:
            self._target_phase = float(round(self._phase) % CHAPTER_COUNT)
        self._current = self._evaluate(lightning_flash=self._compute_flash(), thunder_trigger=False, thunder_strength=0.0)
        return self._current

    def reset(self, *, chapter_index: int = 0, locked: bool | None = None) -> WeatherSnapshot:
        self._phase = float(int(chapter_index) % CHAPTER_COUNT)
        self._target_phase = None
        if locked is not None:
            self._locked = bool(locked)
        self._last_station_m = None
        self._lightning_cooldown = 1.2
        self._lightning_age = 99.0
        self._pending_thunders.clear()
        self._weather_epoch += 1
        self._last_thunder_tier = -1
        self._current = self._evaluate(lightning_flash=0.0, thunder_trigger=False, thunder_strength=0.0)
        return self._current

    def set_chapter(self, chapter_index: int, *, instant: bool = False) -> WeatherSnapshot:
        """切换至指定天时章节（默认约 1.2 s 平滑过渡，instant=True 立即到位供截屏或测试）。"""
        target = float(int(chapter_index) % CHAPTER_COUNT)
        if instant:
            self._phase = target
            self._target_phase = None
            self._pending_thunders.clear()
            self._lightning_age = 99.0
            self._weather_epoch += 1
            # 若直接切入雷暴章节，迅速安排一次闪电便于即时看到电闪雷鸣
            if int(chapter_index) % CHAPTER_COUNT == 3:
                self._lightning_cooldown = 0.25
        else:
            self._target_phase = target
        self._current = self._evaluate(lightning_flash=self._compute_flash(), thunder_trigger=False, thunder_strength=0.0)
        return self._current

    def cycle_next_chapter(self) -> WeatherSnapshot:
        """玩家按 K 键平滑切换至下一天时章节（春->夏->夕阳->雷暴->秋->冬）。"""
        base_idx = round(self._target_phase if self._target_phase is not None else self._phase) % CHAPTER_COUNT
        return self.set_chapter((base_idx + 1) % CHAPTER_COUNT, instant=False)

    def _compute_flash(self) -> float:
        age = self._lightning_age
        if age < 0.0 or age > self._lightning_duration:
            return 0.0
        # 真实闪电双脉冲回击（主闪 + 110ms 后次闪），按物理距离衰减闪光强度
        p1 = math.exp(-((age - 0.032) / 0.036) ** 2)
        p2 = 0.78 * math.exp(-((age - 0.145) / 0.055) ** 2)
        tail = 0.22 * max(0.0, 1.0 - age / self._lightning_duration)
        raw = max(0.0, min(1.0, max(p1, p2) + tail * 0.25))
        return max(0.0, min(1.0, raw * self._lightning_flash_gain))

    def trigger_lightning_now(
        self,
        *,
        azimuth_deg: float | None = None,
        distance_m: float | None = None,
    ) -> WeatherSnapshot:
        """立即触发一道闪电并按真实声速（343 m/s）排程近/中/远对应延迟与响度的滚雷。"""
        self._lightning_seq += 1
        self._lightning_age = 0.0
        self._lightning_duration = 0.34 + 0.14 * self._next_rand01()
        self._lightning_azimuth = (
            float(azimuth_deg)
            if azimuth_deg is not None
            else -30.0 + 60.0 * self._next_rand01()
        )

        # 采样忽近忽远的真实落雷距离，并避免连续两道落在同一距离档位
        if distance_m is not None:
            dist_m = max(60.0, min(2200.0, float(distance_m)))
            tier = 0 if dist_m < 340.0 else (1 if dist_m < 920.0 else 2)
        else:
            u = self._next_rand01()
            tier = 0 if u < 0.36 else (1 if u < 0.70 else 2)
            if tier == self._last_thunder_tier:
                tier = (tier + (1 if self._next_rand01() < 0.5 else 2)) % 3
            r = self._next_rand01()
            if tier == 0:
                # 近距震耳劈雷：85–285 m，声速延迟 0.25–0.83 s
                dist_m = 85.0 + 200.0 * r
            elif tier == 1:
                # 中距裂空滚雷：380–840 m，声速延迟 1.11–2.45 s
                dist_m = 380.0 + 460.0 * r
            else:
                # 远山沉闷闷雷：1020–1720 m，声速延迟 2.97–5.01 s
                dist_m = 1020.0 + 700.0 * r

        self._last_thunder_tier = tier
        self._lightning_distance_m = dist_m
        self._lightning_flash_gain = 1.00 if tier == 0 else (0.82 if tier == 1 else 0.58)

        # 真实物理声速传播延迟（c = 343 m/s）与随距离反比衰减的震撼响度
        delay_s = dist_m / 343.0
        if tier == 0:
            strength = max(0.88, min(1.00, 1.03 - (dist_m - 85.0) / 1600.0))
        elif tier == 1:
            strength = max(0.64, min(0.85, 0.85 - (dist_m - 380.0) / 2200.0))
        else:
            strength = max(0.36, min(0.56, 0.56 - (dist_m - 1020.0) / 3600.0))

        self._pending_thunders.append((delay_s, dist_m, strength, self._lightning_azimuth, tier))
        self._lightning_cooldown = 2.8 + 3.6 * self._next_rand01()
        self._current = self._evaluate(lightning_flash=self._compute_flash(), thunder_trigger=False, thunder_strength=0.0)
        return self._current

    def update(self, dt: float, *, station_m: float = 0.0, driving: bool = True) -> WeatherSnapshot:
        dt = max(0.0, min(0.25, float(dt)))
        self._elapsed_s += dt

        # 1) 推进四季/天时相位：驾驶期由里程 + 时间融合推进；手动按 K 切换时先平滑滑入目标章节
        if self._target_phase is not None:
            diff = (self._target_phase - self._phase) % float(CHAPTER_COUNT)
            if diff > float(CHAPTER_COUNT) * 0.5:
                diff -= float(CHAPTER_COUNT)
            step = min(abs(diff), max(dt * 1.15, abs(diff) * (1.0 - math.exp(-dt * 3.8))))
            if abs(diff) <= 0.008:
                self._phase = self._target_phase
                self._target_phase = None
                if round(self._phase) % CHAPTER_COUNT == 3:
                    self._lightning_cooldown = min(self._lightning_cooldown, 0.35)
            else:
                self._phase = (self._phase + math.copysign(step, diff)) % float(CHAPTER_COUNT)
            self._last_station_m = float(station_m)
        elif self._locked:
            # 锁定单章模式：保持当前天时与季节不变，仅持续演进微风、雨丝与雷暴闪电
            self._last_station_m = float(station_m) if driving else None
        else:
            delta_phase = 0.0
            if driving:
                ds = 0.0
                if self._last_station_m is not None:
                    raw_ds = float(station_m) - self._last_station_m
                    if 0.0 < raw_ds < 250.0:
                        ds = raw_ds
                self._last_station_m = float(station_m)
                delta_phase = float(CHAPTER_COUNT) * (ds / CYCLE_DISTANCE_M + dt / CYCLE_TIME_S)
            else:
                self._last_station_m = None
                delta_phase = float(CHAPTER_COUNT) * (dt / MENU_CYCLE_TIME_S)
            self._phase = (self._phase + delta_phase) % float(CHAPTER_COUNT)

        # 2) 雷暴期电闪雷鸣调度（支持远近多道雷声并发传播，不互相覆盖）
        if self._lightning_age < 10.0:
            self._lightning_age += dt

        thunder_trigger = False
        thunder_strength = 0.0
        thunder_distance_m = self._lightning_distance_m
        thunder_azimuth = self._lightning_azimuth
        thunder_tier = 1
        if self._pending_thunders:
            still_pending: list[tuple[float, float, float, float, int]] = []
            arrived: list[tuple[float, float, float, float, int]] = []
            for rem_s, dist_m, strength, az_deg, tier in self._pending_thunders:
                rem_s -= dt
                if rem_s <= 0.0:
                    arrived.append((rem_s, dist_m, strength, az_deg, tier))
                else:
                    still_pending.append((rem_s, dist_m, strength, az_deg, tier))
            self._pending_thunders = still_pending
            if arrived:
                # 若同帧多道到达，优先触发最强一道，其余延后一拍顺次播放
                arrived.sort(key=lambda item: item[2], reverse=True)
                _, thunder_distance_m, thunder_strength, thunder_azimuth, thunder_tier = arrived[0]
                thunder_trigger = True
                self._thunder_seq += 1
                for extra in arrived[1:]:
                    self._pending_thunders.append((0.06, extra[1], extra[2], extra[3], extra[4]))

        prelim = self._evaluate(lightning_flash=0.0, thunder_trigger=False, thunder_strength=0.0)
        if prelim.storm_intensity >= 0.45:
            self._lightning_cooldown -= dt * (0.65 + 0.70 * prelim.storm_intensity)
            if self._lightning_cooldown <= 0.0:
                self.trigger_lightning_now()
        else:
            self._lightning_cooldown = min(self._lightning_cooldown, 0.85)

        flash = self._compute_flash()
        self._current = self._evaluate(
            lightning_flash=flash,
            thunder_trigger=thunder_trigger,
            thunder_strength=thunder_strength,
            thunder_distance_m=thunder_distance_m,
            thunder_azimuth=thunder_azimuth,
            thunder_tier=thunder_tier,
        )
        return self._current

    def _evaluate(
        self,
        *,
        lightning_flash: float,
        thunder_trigger: bool,
        thunder_strength: float,
        thunder_distance_m: float | None = None,
        thunder_azimuth: float | None = None,
        thunder_tier: int = 1,
    ) -> WeatherSnapshot:
        p = self._phase % float(CHAPTER_COUNT)
        idx0 = math.floor(p) % CHAPTER_COUNT
        idx1 = (idx0 + 1) % CHAPTER_COUNT
        frac = p - math.floor(p)
        # 在章节前段稳定停留充分沉浸，后段以 C1 余弦曲线平滑融洽过渡至下一章节
        if frac <= CHAPTER_HOLD_FRAC:
            blend = 0.0
        else:
            blend = _smoothstep01((frac - CHAPTER_HOLD_FRAC) / (1.0 - CHAPTER_HOLD_FRAC))

        c0 = CHAPTERS[idx0]
        c1 = CHAPTERS[idx1]
        dominant = c0 if frac < (CHAPTER_HOLD_FRAC + 0.5 * (1.0 - CHAPTER_HOLD_FRAC)) else c1

        # 细微阵风呼吸，让树叶与雨丝始终有自然律动
        gust = 0.07 * math.sin(self._elapsed_s * 0.73) + 0.05 * math.sin(self._elapsed_s * 1.91 + 1.3)
        wind = max(0.08, min(1.0, _lerp(c0.wind_strength, c1.wind_strength, blend) + gust))

        return WeatherSnapshot(
            active=True,
            chapter_index=dominant.index,
            label=dominant.label,
            season_phase=_lerp_season(c0.season_phase, c1.season_phase, blend),
            rain_intensity=_lerp(c0.rain_intensity, c1.rain_intensity, blend),
            storm_intensity=_lerp(c0.storm_intensity, c1.storm_intensity, blend),
            snow_coverage=_lerp(c0.snow_coverage, c1.snow_coverage, blend),
            wind_strength=wind,
            leaf_rate=_lerp(c0.leaf_rate, c1.leaf_rate, blend),
            leaf_kind=dominant.leaf_kind,
            road_wetness=_lerp(c0.road_wetness, c1.road_wetness, blend),
            sun_pitch=_lerp(c0.sun_pitch, c1.sun_pitch, blend),
            sun_yaw=_lerp_angle(c0.sun_yaw, c1.sun_yaw, blend),
            sun_temp=_lerp(c0.sun_temp, c1.sun_temp, blend),
            sun_intensity=_lerp(c0.sun_intensity, c1.sun_intensity, blend),
            sun_glow=_lerp(c0.sun_glow, c1.sun_glow, blend),
            lightning_flash=max(0.0, min(1.0, float(lightning_flash))),
            lightning_azimuth=float(self._lightning_azimuth),
            lightning_seq=int(self._lightning_seq),
            asphalt_mu=max(0.65, min(1.0, _lerp(c0.asphalt_mu, c1.asphalt_mu, blend))),
            night_factor=max(0.0, min(1.0, _lerp(c0.night_factor, c1.night_factor, blend))),
            locked=bool(self._locked),
            lightning_distance_m=float(self._lightning_distance_m),
            thunder_trigger=bool(thunder_trigger),
            thunder_strength=float(thunder_strength),
            thunder_distance_m=float(
                self._lightning_distance_m if thunder_distance_m is None else thunder_distance_m
            ),
            thunder_azimuth=float(
                self._lightning_azimuth if thunder_azimuth is None else thunder_azimuth
            ),
            thunder_tier=int(thunder_tier),
            thunder_seq=int(self._thunder_seq) if thunder_trigger else 0,
            weather_epoch=int(self._weather_epoch),
        )


def format_weather_packet(snap: WeatherSnapshot | None) -> bytes:
    """将动态天时快照编码为单行 UDP `WEATHER` 数据包（兼容旧前 20 字段 + night_factor + locked + UTF-8 标签）。"""
    if snap is None or not snap.active:
        return b"WEATHER 0 0 0 0 0 0.15 0 0 0.08 -30 -120 5800 4200 0.15 0 0 0 0 1.00 0.000 0 \n"
    line = (
        f"WEATHER 1 {snap.season_phase:.4f} {snap.rain_intensity:.4f} {snap.storm_intensity:.4f} "
        f"{snap.snow_coverage:.4f} {snap.wind_strength:.4f} {snap.leaf_rate:.4f} {int(snap.leaf_kind)} "
        f"{snap.road_wetness:.4f} {snap.sun_pitch:.3f} {snap.sun_yaw:.3f} {snap.sun_temp:.1f} "
        f"{snap.sun_intensity:.1f} {snap.sun_glow:.4f} {snap.lightning_flash:.4f} "
        f"{snap.lightning_azimuth:.2f} {int(snap.lightning_seq)} {int(snap.chapter_index)} "
        f"{snap.asphalt_mu:.3f} {snap.night_factor:.4f} {1 if snap.locked else 0} {snap.label}\n"
    )
    return line.encode("utf-8")
