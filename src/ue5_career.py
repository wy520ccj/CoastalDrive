"""UE5 旗舰生涯 v3 目录、星级成长与无损旧档迁移。

围绕三大高差异度旗舰地图构建 3 章 × 3 赛 = 9 场核心赛事：
  第 1 章「滨海起航」（coastal-corridor）：海岸初驶 / 海风绕桩 / 山海疾驰
  第 2 章「云岭试炼」（mountain-touge）：绝壁爬坡 / 五连发卡下山 / 骤雨盘山整圈
  第 3 章「都会巅峰」（metro-interchange）：立交极速穿行 / 霓虹夜幕环线 / 三境巅峰杯

保留旧版 career.json 的积分（credits）与已购零件（owned）无损迁移，不影响车辆动力学试验台既有 career.py。
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from pathlib import Path

from career import PART_BY_ID, PARTS
from career_garage import GARAGE_CARS


@dataclass(frozen=True)
class FlagshipCareerEvent:
    id: str
    name: str
    chapter: int
    map_id: str
    kind: str               # sprint | parking | slalom
    shape: str              # hills | mountain-touge | metro-interchange
    seed: int
    distance: float
    limit: float
    unlock: int
    reward: int
    silver: float
    gold: float
    goal: str
    tip: str
    gates: tuple[tuple[float, float], ...] = ()
    start_s: float = 0.0
    traffic_count: int = 0
    weather_chapter: int | None = None  # None=自动流转, 0..6=赛段专属锁章天时

    @property
    def targets(self) -> tuple[str, str, str]:
        if self.kind == "parking":
            return ("停进标记区域", "距中心不超过10米", "距中心不超过3米")
        if self.kind == "slalom":
            return ("通过至少3道门", "通过全部5道门", f"全过5门且≤{self.gold:g}秒")
        return ("在时限内抵达终点", f"用时≤{self.silver:g}秒", f"用时≤{self.gold:g}秒")


UE5_CHAPTERS: tuple[str, ...] = ("滨海起航", "云岭试炼", "都会巅峰")

UE5_EVENTS: tuple[FlagshipCareerEvent, ...] = (
    # --- 第 1 章：滨海起航（海滨山海长廊） ---
    FlagshipCareerEvent(
        id="coast-first-drive",
        name="海岸初驶",
        chapter=0,
        map_id="coastal-corridor",
        kind="sprint",
        shape="hills",
        seed=53,
        distance=600.0,
        limit=65.0,
        unlock=0,
        reward=120,
        silver=36.0,
        gold=26.0,
        goal="在樱风初晴的滨海长廊冲过 600 m 终点",
        tip="平稳给油提速，顺着海滨弯势保持流畅走线。",
        start_s=0.0,
        traffic_count=0,
        weather_chapter=0,
    ),
    FlagshipCareerEvent(
        id="coast-slalom",
        name="海风绕桩",
        chapter=0,
        map_id="coastal-corridor",
        kind="slalom",
        shape="hills",
        seed=53,
        distance=490.0,
        limit=85.0,
        unlock=0,
        reward=140,
        silver=0.0,
        gold=38.0,
        goal="在烈日艳阳下连续穿过 5 道绕桩门",
        tip="提前看清下一道门位置，入桩前轻收油门稳住车头。",
        gates=((150.0, -3.4), (235.0, 3.4), (320.0, -3.4), (405.0, 3.4), (490.0, 0.0)),
        start_s=0.0,
        traffic_count=0,
        weather_chapter=1,
    ),
    FlagshipCareerEvent(
        id="coast-express",
        name="山海夕阳疾驰",
        chapter=0,
        map_id="coastal-corridor",
        kind="sprint",
        shape="hills",
        seed=53,
        distance=2500.0,
        limit=140.0,
        unlock=2,
        reward=180,
        silver=96.0,
        gold=78.0,
        goal="在落日车流中完成 2.5 km 滨海高速冲刺",
        tip="低角夕阳下留意前车刹车灯，利用三车道提前变道超车。",
        start_s=0.0,
        traffic_count=12,
        weather_chapter=2,
    ),
    # --- 第 2 章：云岭试炼（云岭盘山绝壁） ---
    FlagshipCareerEvent(
        id="touge-climb",
        name="绝壁盘山爬坡",
        chapter=1,
        map_id="mountain-touge",
        kind="sprint",
        shape="mountain-touge",
        seed=11,
        distance=1800.0,
        limit=150.0,
        unlock=4,
        reward=200,
        silver=104.0,
        gold=84.0,
        goal="从溪谷发车，穿越双明洞直冲云海山脊",
        tip="持续上坡保持充沛转速，出明洞后顺势切入弯心。",
        start_s=0.0,
        traffic_count=0,
        weather_chapter=4,
    ),
    FlagshipCareerEvent(
        id="touge-hairpin",
        name="五连发卡下山",
        chapter=1,
        map_id="mountain-touge",
        kind="sprint",
        shape="mountain-touge",
        seed=11,
        distance=1550.0,
        limit=140.0,
        unlock=6,
        reward=220,
        silver=92.0,
        gold=74.0,
        goal="自云海山脊发车，精准攻克五连发卡弯下山段",
        tip="下坡务必在直道末端完成重刹，切勿带重刹硬掰入弯。",
        start_s=2150.0,
        traffic_count=0,
        weather_chapter=2,
    ),
    FlagshipCareerEvent(
        id="touge-storm-lap",
        name="骤雨盘山整圈",
        chapter=1,
        map_id="mountain-touge",
        kind="sprint",
        shape="mountain-touge",
        seed=11,
        distance=4140.0,
        limit=280.0,
        unlock=8,
        reward=260,
        silver=205.0,
        gold=175.0,
        goal="在暴雨湿滑山道完成 4.14 km 盘山绝壁整圈",
        tip="雨夜山道制动距离变长，提前减速并柔和给油出弯。",
        start_s=0.0,
        traffic_count=4,
        weather_chapter=3,
    ),
    # --- 第 3 章：都会巅峰（繁华都会立交） ---
    FlagshipCareerEvent(
        id="metro-rush",
        name="立交极速穿行",
        chapter=2,
        map_id="metro-interchange",
        kind="sprint",
        shape="metro-interchange",
        seed=29,
        distance=2400.0,
        limit=150.0,
        unlock=10,
        reward=260,
        silver=108.0,
        gold=88.0,
        goal="穿梭车流征服双层螺旋立交与港湾跨海大桥",
        tip="螺旋匝道切忌贴死外侧护栏，留意前方汇流慢车。",
        start_s=1350.0,
        traffic_count=12,
        weather_chapter=1,
    ),
    FlagshipCareerEvent(
        id="metro-night-rain",
        name="霓虹夜幕环线",
        chapter=2,
        map_id="metro-interchange",
        kind="sprint",
        shape="metro-interchange",
        seed=29,
        distance=5900.0,
        limit=320.0,
        unlock=12,
        reward=300,
        silver=235.0,
        gold=195.0,
        goal="在璀璨夜幕下征服 5.9 km 繁华都会整圈",
        tip="进出隧道与高架立交善用三车道视野，保持高速节奏。",
        start_s=0.0,
        traffic_count=12,
        weather_chapter=6,
    ),
    FlagshipCareerEvent(
        id="trilogy-final-cup",
        name="三境巅峰杯",
        chapter=2,
        map_id="metro-interchange",
        kind="sprint",
        shape="metro-interchange",
        seed=29,
        distance=5900.0,
        limit=330.0,
        unlock=15,
        reward=400,
        silver=240.0,
        gold=202.0,
        goal="迎战高峰车流与风云变幻，夺取三境巅峰杯",
        tip="密集车流叠加实时天气变化，遇雨提前刹车稳中求快。",
        start_s=0.0,
        traffic_count=18,
        weather_chapter=None,
    ),
)

UE5_EVENT_BY_ID: dict[str, FlagshipCareerEvent] = {ev.id: ev for ev in UE5_EVENTS}

# 旧生涯赛事 ID 无损兼容映射（老测试、命令行参数或书签传入旧 ID 时自动对应至新版）
LEGACY_EVENT_ALIASES: dict[str, str] = {
    "first-drive": "coast-first-drive",
    "parking": "coast-first-drive",
    "slalom": "coast-slalom",
    "coast-sprint": "coast-express",
    "ridge-run": "touge-climb",
    "coastal-cup": "trilogy-final-cup",
}


def resolve_ue5_event_id(event_id: str | None) -> str:
    if not event_id:
        return UE5_EVENTS[0].id
    key = str(event_id).strip()
    if key in UE5_EVENT_BY_ID:
        return key
    mapped = LEGACY_EVENT_ALIASES.get(key)
    if mapped and mapped in UE5_EVENT_BY_ID:
        return mapped
    return UE5_EVENTS[0].id


MAX_CAREER_CREDITS = 2_000_000_000


def _is_finite_number(value) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(float(value))
    except OverflowError:
        return False


def _sanitize_json_value(value):
    """递归过滤非有限浮点与超大整数，防止旧历史副本夹带脏值导致后续 allow_nan=False 存盘永久失败。"""
    if value is None or isinstance(value, (bool, str)):
        return value, False
    if isinstance(value, (int, float)):
        if _is_finite_number(value):
            return value, False
        return None, True
    if isinstance(value, list):
        out = []
        dropped = False
        for item in value:
            clean, item_dropped = _sanitize_json_value(item)
            if item_dropped:
                dropped = True
            else:
                out.append(clean)
        return out, dropped
    if isinstance(value, dict):
        out = {}
        dropped = False
        for k, v in value.items():
            clean, item_dropped = _sanitize_json_value(v)
            if item_dropped:
                dropped = True
            else:
                out[str(k)] = clean
        return out, dropped
    return None, True


class UE5CareerProgress:
    """UE5 旗舰生涯 v3 进度存档（自动无损迁移旧版 career.json 积分与已购改装件）。"""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.records: dict[str, dict] = {}
        self.legacy_records: dict[str, dict] = {}
        self.owned: set[str] = set()
        self.credits = 0
        self.budget_records: dict[str, dict] = {}
        self.notice = ""
        self.blocked = False

        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return
        except (OSError, ValueError) as error:
            self.notice, self.blocked = "生涯存档未读取，原文件已保留：" + str(error), True
            return

        if not isinstance(raw, dict):
            self.notice, self.blocked = "生涯存档格式无效，原文件已保留", True
            return

        ver = raw.get("version")
        if (
            ver not in (1, 2, 3)
            or type(raw.get("credits")) is not int
            or not (0 <= raw["credits"] <= MAX_CAREER_CREDITS)
        ):
            self.notice, self.blocked = "生涯存档版本或积分无效（超出允许范围），原文件已保留", True
            return
        if not isinstance(raw.get("records"), dict) or not isinstance(raw.get("owned"), list):
            self.notice, self.blocked = "生涯存档记录格式无效，原文件已保留", True
            return

        self.credits = int(raw["credits"])
        self.owned = {str(p) for p in raw["owned"] if str(p) in PART_BY_ID}
        if isinstance(raw.get("legacy_records"), dict):
            cleaned_legacy, dropped_legacy = _sanitize_json_value(raw["legacy_records"])
            self.legacy_records = cleaned_legacy if isinstance(cleaned_legacy, dict) else {}
            if dropped_legacy:
                self.notice = "历史生涯备份含无效数值，已隔离异常项并保留有效记录。"

        if ver in (1, 2):
            # 旧版 6 赛存档无损迁移：保留全部积分、已购件与清洗后的历史记录副本，并将已获星赛事迁移至对应新赛
            cleaned_legacy, dropped_legacy = _sanitize_json_value(raw["records"])
            self.legacy_records = cleaned_legacy if isinstance(cleaned_legacy, dict) else {}
            for old_id, rec in raw["records"].items():
                if not isinstance(rec, dict):
                    continue
                stars = rec.get("stars")
                sec = rec.get("seconds")
                if type(stars) is int and 1 <= stars <= 3 and _is_finite_number(sec) and float(sec) > 0:
                    mapped = LEGACY_EVENT_ALIASES.get(str(old_id))
                    if mapped and mapped in UE5_EVENT_BY_ID:
                        prev = self.records.get(mapped)
                        if prev is None or stars > prev.get("stars", 0):
                            self.records[mapped] = {"stars": stars, "seconds": float(sec)}
            if dropped_legacy:
                self.notice = "已迁移旧版生涯存档，并隔离异常项。"
            else:
                self.notice = "已自动迁移旧版生涯存档。"
        else:
            for key, rec in raw["records"].items():
                if key not in UE5_EVENT_BY_ID or not isinstance(rec, dict):
                    continue
                stars = rec.get("stars")
                sec = rec.get("seconds")
                if type(stars) is int and 1 <= stars <= 3 and _is_finite_number(sec) and float(sec) > 0:
                    self.records[key] = {"stars": stars, "seconds": float(sec)}

    @property
    def stars(self) -> int:
        return sum(int(self.records.get(ev.id, {}).get("stars", 0)) for ev in UE5_EVENTS)

    def available(self, event: FlagshipCareerEvent) -> bool:
        return self.stars >= event.unlock

    def course_record(self, event: FlagshipCareerEvent) -> dict | None:
        rec = self.records.get(event.id)
        if rec is None:
            return None
        return {"stars": int(rec["stars"]), "seconds": float(rec["seconds"])}

    def recommended(self) -> FlagshipCareerEvent:
        def _stars(ev: FlagshipCareerEvent) -> int:
            rec = self.course_record(ev)
            return 0 if rec is None else rec["stars"]

        cur_stars = self.stars
        avail = [ev for ev in UE5_EVENTS if cur_stars >= ev.unlock]
        return min(avail or list(UE5_EVENTS), key=_stars)

    def save(self, records: dict, owned: set[str], credits: int) -> bool:
        try:
            if self.blocked:
                raise ValueError("原生涯文件未能读取，未覆盖原文件")
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            safe_credits = max(0, min(MAX_CAREER_CREDITS, int(credits)))
            payload = {
                "version": 3,
                "records": records,
                "legacy_records": self.legacy_records,
                "owned": sorted(owned),
                "credits": safe_credits,
            }
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
            tmp.replace(self.path)
        except (OSError, ValueError) as error:
            self.notice = "生涯进度未保存：" + str(error)
            return False
        self.records, self.owned, self.credits, self.notice = records, owned, int(credits), ""
        return True

    def record(self, result) -> dict:
        event_id = resolve_ue5_event_id(result.event_id)
        event = UE5_EVENT_BY_ID[event_id]
        if not result.finished or not result.succeeded or not 1 <= result.stars <= 3:
            return {"credits": 0, "unlocked": (), "vehicles": (), "saved": True}
        old = self.records.get(event.id)
        old_stars = int(old["stars"]) if old is not None else 0
        delta = max(0, int(result.stars) - old_stars)
        reward = delta * event.reward
        records = dict(self.records)
        if old is None or (int(result.stars), -float(result.elapsed)) > (old_stars, -float(old["seconds"])):
            records[event.id] = {
                "stars": max(int(result.stars), old_stars),
                "seconds": float(result.elapsed),
            }
        before = self.stars
        saved = self.save(records, set(self.owned), self.credits + reward)
        unlocked = tuple(item.name for item in UE5_EVENTS if before < item.unlock <= self.stars)
        unlocked += tuple("零件：" + part.name for part in PARTS if before < part.unlock <= self.stars)
        vehicles = tuple(car.design_id for car in GARAGE_CARS if before < car.unlock <= self.stars)
        unlocked += tuple("新车：" + car.name for car in GARAGE_CARS if car.design_id in vehicles)
        return {"credits": reward if saved else 0, "unlocked": unlocked, "vehicles": vehicles, "saved": saved}
