"""车型外观与明确的物理设计关联；车漆仅改变材质。"""

import random
from dataclasses import dataclass


@dataclass(frozen=True)
class Skin:
    id: str
    name: str
    color: tuple[float, float, float]


@dataclass(frozen=True)
class VehicleDefinition:
    id: str
    name: str
    visual: str
    quality: str
    player_selectable: bool
    traffic_allowed: bool
    body_scale: tuple[float, float, float] = (1, 1, 1)
    physics_id: str = "game-tuned"


SKINS = (
    Skin("orange", "日落橙", (0.88, 0.16, 0.020)),
    Skin("blue", "海湾蓝", (0.04, 0.36, 0.90)),
    Skin("red", "赛车红", (0.82, 0.055, 0.045)),
    Skin("green", "松林绿", (0.06, 0.48, 0.22)),
    Skin("white", "珍珠白", (0.90, 0.92, 0.95)),
)

# 全部车型集中描述；质量等级只决定资产表现，不改变车辆物理。
VEHICLES = (
    VehicleDefinition(
        "sports", "Subaru BRZ · 项目调校", "vehicles/subaru_brz.bam", "hero", True, False
    ),
    VehicleDefinition(
        "sedan",
        "经典轿车 · 游戏调校",
        "traffic-sedan.bam",
        "legacy",
        True,
        False,
        (0.91 / 0.75, 2.145 / 1.3, 1.3),
    ),
    VehicleDefinition("reference-rwd", "设计参考车 RWD", "vehicles/classic_coupe_v1.glb", "hero",
                      True, False, physics_id="reference-rwd"),
    VehicleDefinition("reference-fwd", "设计参考车 FWD", "vehicles/classic_coupe_v1.glb", "hero",
                      True, False, physics_id="reference-fwd"),
    VehicleDefinition("reference-awd", "设计参考车 AWD", "vehicles/classic_coupe_v1.glb", "hero",
                      True, False, physics_id="reference-awd"),
    VehicleDefinition("gr86-2022", "GR86 Premium · 6MT", "vehicles/gr86_community.bam", "hero",
                      True, False, physics_id="gr86-2022-premium-6mt"),
    VehicleDefinition('coastal-hatch', 'Hyundai i20', 'vehicles/racing_hatch.bam', 'hero',
                      True, False, physics_id='coastal-hatch'),
    VehicleDefinition('coastal-roadster', 'Lotus Elise', 'vehicles/lotus_elise.bam', 'hero',
                      True, False, physics_id='coastal-roadster'),
    VehicleDefinition('coastal-gt', '远航 GT', 'vehicles/car_concept.bam', 'hero',
                      True, False, physics_id='coastal-gt'),
    VehicleDefinition('club-coupe', 'BMW 1M Coupé', 'vehicles/club_coupe.bam', 'hero',
                      True, False, physics_id='club-coupe'),
    VehicleDefinition('porsche-930', 'Porsche 911 Turbo', 'vehicles/porsche_930.bam', 'hero',
                      True, False, physics_id='porsche-930'),
    VehicleDefinition('subaru-wrx-sti', 'Subaru WRX STI', 'vehicles/subaru_wrx_sti.bam', 'hero',
                      True, False, physics_id='subaru-wrx-sti'),
    VehicleDefinition(
        "traffic-compact",
        "轻巧掀背",
        "vehicles/traffic_compact_v1.glb",
        "traffic",
        False,
        True,
    ),
    VehicleDefinition(
        "traffic-sedan",
        "城市轿车",
        "vehicles/traffic_sedan_v1.glb",
        "traffic",
        False,
        True,
    ),
    VehicleDefinition(
        "traffic-wagon",
        "旅行车",
        "vehicles/traffic_wagon_v1.glb",
        "traffic",
        False,
        True,
    ),
)
PLAYER_VEHICLES = tuple(vehicle for vehicle in VEHICLES if vehicle.player_selectable)
TRAFFIC_VEHICLES = tuple(vehicle for vehicle in VEHICLES if vehicle.traffic_allowed)


def vehicle_definition(vehicle_id):
    try:
        return next(vehicle for vehicle in VEHICLES if vehicle.id == vehicle_id)
    except StopIteration:
        raise ValueError(f"Unknown vehicle: {vehicle_id}") from None


def vehicle_for_design(design_id, current_model_id):
    """明确工程选择对应可选车型；同硬件时保留玩家当前外观。"""
    current = vehicle_definition(current_model_id)
    if current.physics_id == design_id:
        return current
    for vehicle in PLAYER_VEHICLES:
        if vehicle.physics_id == design_id:
            return vehicle
    raise ValueError(f"工程设计没有对应的可选车型：{design_id}")


def traffic_models(seed, count):
    rng = random.Random(seed + 141)
    models = []
    while len(models) < count:
        group = [vehicle.id for vehicle in TRAFFIC_VEHICLES]
        rng.shuffle(group)
        models.extend(group)
    return tuple(models[:count])


def traffic_skins(seed, count):
    return tuple(random.Random(seed + 812).choices(range(len(SKINS)), k=count))


def paint_color(index, *, quality="legacy"):
    """PBR车辆共用线性车漆色；旧BAM保持既有颜色。"""
    if quality == "legacy":
        return SKINS[index].color
    color = (
        (0.90, 0.43, 0.10),
        (0.12, 0.45, 0.78),
        (0.78, 0.08, 0.055),
        (0.16, 0.46, 0.28),
        (0.85, 0.87, 0.86),
    )[index]
    return tuple(c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in color)


def apply_skin(model, index):
    from panda3d.core import Material, Vec4

    material = Material()
    material.setName("vehicle-paint")
    quality = model.getPythonTag("vehicle-quality") or "legacy"
    material.setBaseColor(Vec4(*paint_color(index, quality=quality), 1))
    concept = model.getName() in ('car-concept', 'club-coupe', 'racing-hatch', 'subaru-wrx-sti', 'subaru-brz', 'lotus-elise', 'gr86-community', 'porsche-930')
    material.setRoughness(.12 if concept else {"hero": 0.32, "traffic": 0.36}.get(quality, 0.45))
    material.setMetallic(.65 if concept else 0)
    for part in model.findAllMatches("**/paint"):
        part.setMaterial(material, 1)
