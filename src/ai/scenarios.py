"""AI 车手学院的三大旗舰世界目录、6 关闯关课题、路面工况与风格奖励预设。"""

from __future__ import annotations

from dataclasses import asdict, dataclass


@dataclass(frozen=True)
class TrainingScenarioSpec:
    id: str
    name: str
    short_name: str
    description: str
    map_id: str
    track: str
    road_shape: str
    supports_traffic: bool = True
    default_traffic: int = 8
    traffic_scenario: int = 0
    traffic_intensity: float = 0.0
    target_distance_m: float = 1200.0
    trial_seconds: int = 35
    road_seed: int | None = None


@dataclass(frozen=True)
class SurfaceCondition:
    id: str
    name: str
    asphalt_mu: float
    wind: tuple[float, float, float]


@dataclass(frozen=True)
class RewardConfig:
    speed_weight: float = 1.0
    safety_weight: float = 1.0
    lane_weight: float = 1.0
    smooth_weight: float = 1.0
    overtake_weight: float = 1.0

    def clamped(self) -> RewardConfig:
        return RewardConfig(
            speed_weight=max(0.2, min(2.0, float(self.speed_weight))),
            safety_weight=max(0.2, min(2.5, float(self.safety_weight))),
            lane_weight=max(0.0, min(2.0, float(self.lane_weight))),
            smooth_weight=max(0.0, min(2.0, float(self.smooth_weight))),
            overtake_weight=max(0.0, min(2.0, float(self.overtake_weight))),
        )

    def to_dict(self) -> dict[str, float]:
        return {k: round(float(v), 3) for k, v in asdict(self.clamped()).items()}

    @classmethod
    def from_mapping(cls, data: dict | None, preset: str = "balanced") -> RewardConfig:
        base = REWARD_PRESETS.get(preset, REWARD_PRESETS["balanced"])
        if not data:
            return base
        return cls(
            speed_weight=float(data.get("speed_weight", base.speed_weight)),
            safety_weight=float(data.get("safety_weight", base.safety_weight)),
            lane_weight=float(data.get("lane_weight", base.lane_weight)),
            smooth_weight=float(data.get("smooth_weight", base.smooth_weight)),
            overtake_weight=float(data.get("overtake_weight", base.overtake_weight)),
        ).clamped()


TRAINING_SCENARIOS: tuple[TrainingScenarioSpec, ...] = (
    TrainingScenarioSpec(
        id="coastal-corridor",
        name="海滨山海长廊",
        short_name="海滨长廊",
        description="三车道海崖弯坡高速，综合考验高速巡航、弯道控速与车流超车。",
        map_id="coastal-corridor",
        track="endless",
        road_shape="hills",
        supports_traffic=True,
        default_traffic=8,
        target_distance_m=1200.0,
        trial_seconds=35,
        road_seed=53,
    ),
    TrainingScenarioSpec(
        id="mountain-touge",
        name="云岭盘山绝壁",
        short_name="云岭盘山",
        description="双车道盘山陡坡起伏与连续急弯，考验精准循迹与大曲率控速。",
        map_id="mountain-touge",
        track="coastal",
        road_shape="mountain-touge",
        supports_traffic=True,
        default_traffic=4,
        target_distance_m=950.0,
        trial_seconds=45,
        road_seed=11,
    ),
    TrainingScenarioSpec(
        id="metro-interchange",
        name="繁华都会立交",
        short_name="繁华都会",
        description="三车道立体高架、隧道与跨海大桥大环线，考验高速节奏与都市车流博弈。",
        map_id="metro-interchange",
        track="coastal",
        road_shape="metro-interchange",
        supports_traffic=True,
        default_traffic=10,
        target_distance_m=1320.0,
        trial_seconds=45,
        road_seed=29,
    ),
)
SCENARIO_BY_ID: dict[str, TrainingScenarioSpec] = {item.id: item for item in TRAINING_SCENARIOS}

_LEGACY_SCENARIO_MAP: dict[str, str] = {
    "expressway-amber": "coastal-corridor",
    "expressway-morning": "coastal-corridor",
    "coast-club": "coastal-corridor",
    "ridge-club": "mountain-touge",
    "coastal-loop": "metro-interchange",
    "adversarial-amber": "metro-interchange",
}


def resolve_scenario_id(scenario_id: str | None) -> str:
    """将旧存档或外部传入的场景 ID 统一映射到三大旗舰世界 ID。"""
    key = str(scenario_id or "").strip()
    if key in SCENARIO_BY_ID:
        return key
    return _LEGACY_SCENARIO_MAP.get(key, "coastal-corridor")


SURFACE_CONDITIONS: tuple[SurfaceCondition, ...] = (
    SurfaceCondition("dry", "干爽晴朗", 1.00, (0.0, 0.0, 0.0)),
    SurfaceCondition("wet", "雨夜湿滑", 0.68, (4.5, 0.0, 0.0)),
)
SURFACE_BY_ID: dict[str, SurfaceCondition] = {item.id: item for item in SURFACE_CONDITIONS}

REWARD_PRESETS: dict[str, RewardConfig] = {
    "balanced": RewardConfig(1.0, 1.0, 1.0, 1.0, 1.0),
    "cautious": RewardConfig(0.65, 2.0, 1.5, 1.6, 0.3),
    "racer": RewardConfig(1.8, 0.85, 0.25, 0.45, 1.2),
    "weaver": RewardConfig(1.45, 1.15, 0.4, 0.6, 2.0),
}
REWARD_PRESET_LABELS: dict[str, str] = {
    "balanced": "均衡巡航",
    "cautious": "稳健守法",
    "racer": "赛道刷圈",
    "weaver": "高速穿插",
}
REWARD_PRESET_DESCS: dict[str, str] = {
    "balanced": "兼顾速度与安全，适合综合养成",
    "cautious": "提前收油、大安全距、零碰撞优先",
    "racer": "激进出弯油门与高巡航节奏，主打极限速度",
    "weaver": "侧重车流穿插与高频净超车",
}

# 赛道内 B-Spec 实时教练指令（0=完全自主发挥，1~4=现场下达战术偏置）
TACTICAL_COMMANDS: dict[int, tuple[str, str]] = {
    0: ("自主发挥", "完全由神经网络自主控制"),
    1: ("稳健保胎", "压低巡航上限，提前收油"),
    2: ("正常节奏", "按标准节奏均衡推进"),
    3: ("全力提速", "直道与缓弯加推油门冲刺"),
    4: ("伺机超车", "遇慢车且侧方净空时果断抽头"),
}


@dataclass(frozen=True)
class ChallengeSpec:
    """三大旗舰世界 6 关 AI 闯关课题（明确里程、限时、速度/超车/对抗裁决）。"""

    id: str
    order: int
    title: str
    short_title: str
    subtitle: str
    scenario_id: str
    surface_id: str
    traffic: int
    target_distance_m: float
    max_seconds: float
    min_speed_kmh: float = 0.0
    min_overtakes: int = 0
    max_collisions: int = 0
    traffic_scenario: int = 0
    traffic_intensity: float = 0.0
    default_init_mode: str = "continue"
    recommended_style: str = "balanced"
    beat_rule: bool = False
    seed: int = 101


AI_CHALLENGES: tuple[ChallengeSpec, ...] = (
    ChallengeSpec(
        id="ch_first_curve",
        order=1,
        title="初出茅庐 · 弯道生存",
        short_title="1. 弯道生存",
        subtitle="海滨长廊白板起步，34 秒内零碰冲过 400m 光门",
        scenario_id="coastal-corridor",
        surface_id="dry",
        traffic=0,
        target_distance_m=400.0,
        max_seconds=34.0,
        min_speed_kmh=42.0,
        default_init_mode="scratch",
        recommended_style="balanced",
        seed=117,
    ),
    ChallengeSpec(
        id="ch_coast_apex",
        order=2,
        title="海风 S 弯 · 贴线疾驰",
        short_title="2. 贴线疾驰",
        subtitle="海滨长廊均速 48+ km/h 零碰撞通过 600m 连续弯",
        scenario_id="coastal-corridor",
        surface_id="dry",
        traffic=0,
        target_distance_m=600.0,
        max_seconds=46.0,
        min_speed_kmh=48.0,
        default_init_mode="continue",
        recommended_style="racer",
        seed=117,
    ),
    ChallengeSpec(
        id="ch_traffic_weave",
        order=3,
        title="车流缝隙 · 连续超车",
        short_title="3. 车流连超",
        subtitle="海滨长廊 12 车车流中 28 秒零碰推进 520m 并连超 3 辆车",
        scenario_id="coastal-corridor",
        surface_id="dry",
        traffic=12,
        target_distance_m=520.0,
        max_seconds=28.0,
        min_speed_kmh=68.0,
        min_overtakes=3,
        default_init_mode="continue",
        recommended_style="weaver",
        seed=101,
    ),
    ChallengeSpec(
        id="ch_rain_hazard",
        order=4,
        title="雨夜惊魂 · 急刹避险",
        short_title="4. 雨夜避险",
        subtitle="繁华都会雨夜湿地躲过前车急刹与加塞，零碰推进 520m",
        scenario_id="metro-interchange",
        surface_id="wet",
        traffic=12,
        target_distance_m=520.0,
        max_seconds=30.0,
        min_speed_kmh=60.0,
        traffic_scenario=1,
        traffic_intensity=0.85,
        default_init_mode="continue",
        recommended_style="cautious",
        seed=101,
    ),
    ChallengeSpec(
        id="ch_ridge_hairpin",
        order=5,
        title="云岭盘山 · 绝壁弯道",
        short_title="5. 云岭盘山",
        subtitle="双车道绝壁陡坡连续急弯，56 秒内零碰冲过 750m 终点门",
        scenario_id="mountain-touge",
        surface_id="dry",
        traffic=0,
        target_distance_m=750.0,
        max_seconds=56.0,
        min_speed_kmh=46.0,
        default_init_mode="continue",
        recommended_style="balanced",
        seed=111,
    ),
    ChallengeSpec(
        id="ch_loop_duel",
        order=6,
        title="都会决战 · 击败规则大师",
        short_title="6. 都会决战",
        subtitle="繁华都会立交 1.32 km 零碰完赛，冲线速度击败规则车手",
        scenario_id="metro-interchange",
        surface_id="dry",
        traffic=0,
        target_distance_m=1320.0,
        max_seconds=98.0,
        min_speed_kmh=46.0,
        default_init_mode="continue",
        recommended_style="racer",
        beat_rule=True,
        seed=103,
    ),
)
CHALLENGE_BY_ID: dict[str, ChallengeSpec] = {c.id: c for c in AI_CHALLENGES}


def evaluate_challenge_outcome(
    challenge: ChallengeSpec,
    *,
    distance_m: float,
    elapsed_s: float,
    avg_speed_kmh: float,
    collisions: int,
    overtakes: int,
    solver_issues: int = 0,
    rule_time_s: float | None = None,
) -> dict:
    """统一裁决 AI 闯关课题是否通关，并给出直白原因与完成度。"""
    dist = max(0.0, float(distance_m))
    progress_pct = min(100.0, 100.0 * dist / max(1.0, float(challenge.target_distance_m)))
    reasons: list[str] = []
    if int(solver_issues) > 0:
        reasons.append(f"求解器异常 {solver_issues} 次")
    if int(collisions) > int(challenge.max_collisions):
        reasons.append(f"碰撞 {collisions} 次")
    if dist < float(challenge.target_distance_m):
        reasons.append(f"里程 {dist:.0f}/{challenge.target_distance_m:.0f}m")
    if float(elapsed_s) > float(challenge.max_seconds) + 0.15:
        reasons.append(f"超时 {elapsed_s:.1f}/{challenge.max_seconds:.0f}s")
    if float(challenge.min_speed_kmh) > 0.0 and float(avg_speed_kmh) < float(challenge.min_speed_kmh):
        reasons.append(f"均速 {avg_speed_kmh:.0f}<{challenge.min_speed_kmh:.0f} km/h")
    if int(challenge.min_overtakes) > 0 and int(overtakes) < int(challenge.min_overtakes):
        reasons.append(f"超车 {overtakes}/{challenge.min_overtakes}")
    if challenge.beat_rule and rule_time_s is not None and float(elapsed_s) > float(rule_time_s):
        reasons.append(f"慢于规则 {elapsed_s - rule_time_s:+.1f}s")
    passed = not reasons
    summary = (
        f"通关「{challenge.title}」（{dist:.0f}m · {avg_speed_kmh:.0f} km/h · 超车 {overtakes}）"
        if passed
        else f"未达标：{' / '.join(reasons)}"
    )
    return {
        "challenge_id": challenge.id,
        "passed": passed,
        "progress_pct": round(progress_pct, 1),
        "failed_reason": "" if passed else " / ".join(reasons),
        "summary": summary,
    }


def challenge_catalog_payload(cleared_ids: set[str] | list[str] | tuple[str, ...] = ()) -> list[dict]:
    cleared = set(cleared_ids)
    return [
        {
            "id": c.id,
            "order": c.order,
            "title": c.title,
            "short_title": c.short_title,
            "subtitle": c.subtitle,
            "scenario_id": c.scenario_id,
            "surface_id": c.surface_id,
            "traffic": c.traffic,
            "target_distance_m": c.target_distance_m,
            "max_seconds": c.max_seconds,
            "min_speed_kmh": c.min_speed_kmh,
            "min_overtakes": c.min_overtakes,
            "default_init_mode": c.default_init_mode,
            "recommended_style": c.recommended_style,
            "beat_rule": c.beat_rule,
            "cleared": c.id in cleared,
        }
        for c in AI_CHALLENGES
    ]


def scenario_catalog_payload() -> list[dict]:
    return [
        {
            "id": s.id,
            "name": s.name,
            "short_name": s.short_name,
            "description": s.description,
            "map_id": s.map_id,
            "supports_traffic": s.supports_traffic,
            "default_traffic": s.default_traffic,
            "trial_seconds": s.trial_seconds,
        }
        for s in TRAINING_SCENARIOS
    ]
