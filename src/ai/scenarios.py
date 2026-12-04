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
        validation_seeds=(17, 23),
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
        validation_seeds=(0, 11),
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
        validation_seeds=(0, 7),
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


LICENSE_EXAM_SUITE: tuple[LicenseExamItem, ...] = (
    LicenseExamItem("highway_dry", "干地高速 12 车", "expressway-amber", "dry", 12, (210, 211), 600, 720.0),
    LicenseExamItem("highway_wet", "湿滑高速 6 车", "expressway-amber", "wet", 6, (212, 213), 600, 650.0),
    LicenseExamItem("coast_s", "沿海连续 S 弯", "coast-club", "dry", 0, (17,), 700, 680.0),
    LicenseExamItem("ridge_hairpin", "山脊双回头弯", "ridge-club", "dry", 0, (0,), 800, 650.0),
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
