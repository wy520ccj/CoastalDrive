"""AI 训练工坊的场景目录、路面物理条件、奖励塑形预设与执照盲测套件。"""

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
    default_traffic: int = 6
    traffic_scenario: int = 0
    traffic_intensity: float = 0.0
    target_distance_m: float = 2000.0
    validation_steps: int = 600
    trial_seconds: int = 30
    validation_seeds: tuple[int, ...] = (101, 107)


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
        id="expressway-amber",
        name="暮金红岩弯坡高速",
        short_name="暮金高速",
        description="三车道弯坡高速，综合考验高速巡航、弯道控速与变道超车。",
        map_id="expressway-amber",
        track="endless",
        road_shape="hills",
        supports_traffic=True,
        default_traffic=6,
        target_distance_m=2000.0,
        validation_steps=600,
        trial_seconds=30,
        validation_seeds=(101, 107),
    ),
    TrainingScenarioSpec(
        id="expressway-morning",
        name="晴晨滨海极速高速",
        short_name="晴晨高速",
        description="三车道大直道高速，适合演练高密度车流穿插与高速跟驰。",
        map_id="expressway-morning",
        track="endless",
        road_shape="straight",
        supports_traffic=True,
        default_traffic=12,
        target_distance_m=2200.0,
        validation_steps=600,
        trial_seconds=30,
        validation_seeds=(101, 107),
    ),
    TrainingScenarioSpec(
        id="coast-club",
        name="沿海连续 S 弯赛段",
        short_name="沿海 S 弯",
        description="900 米滨海悬崖连续组合弯，重点训练弯前制动与重心转移。",
        map_id="coast-club",
        track="endless",
        road_shape="coast-club",
        supports_traffic=False,
        default_traffic=0,
        target_distance_m=880.0,
        validation_steps=700,
        trial_seconds=35,
        validation_seeds=(117, 123),
    ),
    TrainingScenarioSpec(
        id="ridge-club",
        name="金秋山脊双回头弯",
        short_name="山脊急弯",
        description="1000 米盘山起伏与双回头弯，考验下坡重刹与大曲率控车。",
        map_id="ridge-club",
        track="endless",
        road_shape="ridge-club",
        supports_traffic=False,
        default_traffic=0,
        target_distance_m=960.0,
        validation_steps=800,
        trial_seconds=40,
        validation_seeds=(111, 119),
    ),
    TrainingScenarioSpec(
        id="coastal-loop",
        name="碧海白崖环岛赛道",
        short_name="环岛赛道",
        description="1.35 公里闭合海岛赛道，检验整圈节奏、走线与连续稳定控制。",
        map_id="coastal-loop",
        track="coastal",
        road_shape="coastal",
        supports_traffic=False,
        default_traffic=0,
        target_distance_m=1320.0,
        validation_steps=900,
        trial_seconds=45,
        validation_seeds=(103, 109),
    ),
    TrainingScenarioSpec(
        id="adversarial-amber",
        name="突发险情对抗高速",
        short_name="突发险情",
        description="暮金高速注入前车急刹、临道加塞与双闪故障车，模拟自动驾驶高危场景。",
        map_id="expressway-amber",
        track="endless",
        road_shape="hills",
        supports_traffic=True,
        default_traffic=12,
        traffic_scenario=1,
        traffic_intensity=0.85,
        target_distance_m=2000.0,
        validation_steps=600,
        trial_seconds=30,
        validation_seeds=(101, 107),
    ),
)
SCENARIO_BY_ID: dict[str, TrainingScenarioSpec] = {item.id: item for item in TRAINING_SCENARIOS}

SURFACE_CONDITIONS: tuple[SurfaceCondition, ...] = (
    SurfaceCondition("dry", "干爽沥青", 1.00, (0.0, 0.0, 0.0)),
    SurfaceCondition("wet", "雨后湿滑", 0.68, (4.5, 0.0, 0.0)),
    SurfaceCondition("storm", "暴雨横风", 0.45, (10.0, 0.0, 0.0)),
)
SURFACE_BY_ID: dict[str, SurfaceCondition] = {item.id: item for item in SURFACE_CONDITIONS}

REWARD_PRESETS: dict[str, RewardConfig] = {
    "balanced": RewardConfig(1.0, 1.0, 1.0, 1.0, 1.0),
    "cautious": RewardConfig(0.65, 2.0, 1.5, 1.6, 0.3),
    "racer": RewardConfig(1.8, 0.8, 0.15, 0.4, 1.2),
    "weaver": RewardConfig(1.5, 1.2, 0.4, 0.6, 2.0),
}
REWARD_PRESET_LABELS: dict[str, str] = {
    "balanced": "均衡巡航",
    "cautious": "稳健守法",
    "racer": "赛道刷圈",
    "weaver": "高速穿插",
}
REWARD_PRESET_DESCS: dict[str, str] = {
    "balanced": "兼顾速度与安全，适合日常综合练车",
    "cautious": "提早弯前减速、拉大跟车距、严守车道中心",
    "racer": "高目标巡航与强势出弯油门，主打极限速度",
    "weaver": "遇慢车主动寻缝变道抽头，主打高频超车",
}


@dataclass(frozen=True)
class StyleBehaviorSpec:
    """将驾驶风格显式映射为可感知的高层驾驶意图偏置，避免短训时风格差异肉眼难辨。"""

    id: str
    label: str
    target_speed_kmh: float
    curve_caution: float
    lane_pull: float
    overtake_gap_m: float
    overtake_bias: float
    throttle_bias: float


STYLE_BEHAVIORS: dict[str, StyleBehaviorSpec] = {
    "balanced": StyleBehaviorSpec("balanced", "均衡巡航", 112.0, 1.00, 0.08, 28.0, 0.12, 0.00),
    "cautious": StyleBehaviorSpec("cautious", "稳健守法", 90.0, 1.48, 0.22, 16.0, 0.00, -0.14),
    "racer": StyleBehaviorSpec("racer", "赛道刷圈", 142.0, 0.72, 0.02, 34.0, 0.22, 0.20),
    "weaver": StyleBehaviorSpec("weaver", "高速穿插", 128.0, 0.88, 0.03, 52.0, 0.42, 0.12),
}

# 赛道内 B-Spec 实时教练指令（0=跟随车手风格，1~4=现场强制覆盖战术意图）
TACTICAL_COMMANDS: dict[int, tuple[str, str]] = {
    0: ("自主发挥", "按当前车手性格自由驾驶"),
    1: ("稳健保胎", "压低车速、提前收油、严守车道零冒险"),
    2: ("正常节奏", "按标准高速节奏均衡推进"),
    3: ("全力提速", "拉高目标速度、全力出弯冲刺"),
    4: ("伺机超车", "主动寻缝变道抽头，果断超越前车"),
}


@dataclass(frozen=True)
class ChallengeSpec:
    """面向玩家的短平快 AI 闯关课题（10~25 秒红/绿明确裁决）。"""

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
        subtitle="零基础白板起步，34 秒内零碰冲过 400m 连续弯光门",
        scenario_id="coast-club",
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
        short_title="2. 贴线 S 弯",
        subtitle="均速 48+ km/h 零碰撞通过 600m 沿海组合弯",
        scenario_id="coast-club",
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
        subtitle="12 车车流中 26 秒零碰推进 520m 并连超 3 辆慢车",
        scenario_id="expressway-morning",
        surface_id="dry",
        traffic=12,
        target_distance_m=520.0,
        max_seconds=26.0,
        min_speed_kmh=72.0,
        min_overtakes=3,
        default_init_mode="continue",
        recommended_style="weaver",
        seed=101,
    ),
    ChallengeSpec(
        id="ch_rain_hazard",
        order=4,
        title="雨夜惊魂 · 急刹避险",
        short_title="4. 雨战避险",
        subtitle="湿地 μ0.68 下躲过前车急刹与加塞，零碰推进 520m",
        scenario_id="adversarial-amber",
        surface_id="wet",
        traffic=12,
        target_distance_m=520.0,
        max_seconds=26.0,
        min_speed_kmh=68.0,
        default_init_mode="continue",
        recommended_style="cautious",
        seed=101,
    ),
    ChallengeSpec(
        id="ch_ridge_hairpin",
        order=5,
        title="山脊发卡 · 极限重刹",
        short_title="5. 山脊发卡",
        subtitle="驯服下坡双回头弯，56 秒内零碰撞冲过 750m 终点门",
        scenario_id="ridge-club",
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
        title="环岛决战 · 击败规则大师",
        short_title="6. 环岛决战",
        subtitle="碧海环岛 1.32 km 零碰完赛，冲线速度击败规则车手",
        scenario_id="coastal-loop",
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


@dataclass(frozen=True)
class CurriculumStage:
    index: int
    label: str
    scenario_id: str
    surface_id: str
    traffic: int
    promote_distance_m: float
    promote_max_collisions: int = 0


CURRICULUM_STAGES: tuple[CurriculumStage, ...] = (
    CurriculumStage(0, "科目一 · 干地无车循迹", "expressway-amber", "dry", 0, 620.0, 0),
    CurriculumStage(1, "科目二 · 轻流跟驰超车", "expressway-amber", "dry", 6, 600.0, 0),
    CurriculumStage(2, "科目三 · 沿海连续 S 弯", "coast-club", "dry", 0, 520.0, 0),
    CurriculumStage(3, "科目四 · 湿滑密流博弈", "expressway-amber", "wet", 12, 540.0, 0),
    CurriculumStage(4, "科目五 · 突发险情避让", "adversarial-amber", "wet", 12, 540.0, 0),
)


@dataclass(frozen=True)
class LicenseExamItem:
    id: str
    label: str
    scenario_id: str
    surface_id: str
    traffic: int
    seeds: tuple[int, ...]
    steps: int
    target_distance_m: float
    asphalt_mu_override: float | None = None
    wind_override: tuple[float, float, float] | None = None


LICENSE_EXAM_SUITE: tuple[LicenseExamItem, ...] = (
    LicenseExamItem("highway_dry", "干地高速 12 车", "expressway-amber", "dry", 12, (210, 211), 600, 720.0),
    LicenseExamItem("highway_wet", "湿滑高速 6 车", "expressway-amber", "wet", 6, (212, 213), 600, 650.0),
    # 固定赛段考场注入独立的湿滑附着与侧风组合，确保盲测与常规训练工况物理有差异
    LicenseExamItem(
        "coast_s", "湿滑侧风沿海 S 弯", "coast-club", "wet", 0, (217,), 700, 680.0,
        asphalt_mu_override=0.62, wind_override=(6.5, 0.0, 0.0),
    ),
    LicenseExamItem(
        "ridge_hairpin", "湿滑逆风山脊双回头弯", "ridge-club", "wet", 0, (219,), 800, 650.0,
        asphalt_mu_override=0.64, wind_override=(-5.5, 0.0, 0.0),
    ),
    LicenseExamItem("adversarial", "突发急刹与加塞", "adversarial-amber", "dry", 12, (214, 215), 600, 640.0),
)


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
