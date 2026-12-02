"""在 Unreal Engine 5.8 Editor 中原地升级全部 8 张 .umap 关卡的天空大气、蓬松体积云、光照、空气透视与近景花草密度（UE5-VISUAL-OVERHAUL-V3）：

严格幂等与安全边界：
1. 不触碰道路几何、护栏、碰撞或 120 Hz 物理样条；
2. 全部 8 张关卡（含 6 张静态图与 2 张无限瓦片高速）原地校准 SkyAtmosphere / VolumetricCloud / DirectionalLight / SkyLight / ExponentialHeightFog；
3. 对护栏外既有 Grass / Wildflower / Shrub HISM 实例按局部坐标系安全聚簇增密（严格打上 `VisualOverhaulV3Densified` 标签防重复翻倍）。
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass

import unreal as ue

ASSETS = ue.get_editor_subsystem(ue.EditorAssetSubsystem)
LEVELS = ue.get_editor_subsystem(ue.LevelEditorSubsystem)
ACTORS = ue.get_editor_subsystem(ue.EditorActorSubsystem)
MAT_LIB = ue.MaterialEditingLibrary

FRESH_CLOUD_PATH = "/Game/CoastSprint/Materials/MI_CoastalFreshCloud"
ENGINE_CLOUD_PATH = "/Engine/EngineSky/VolumetricClouds/m_SimpleVolumetricCloud_Inst"
DENSIFY_TAG = ue.Name("VisualOverhaulV3Densified")


@dataclass(frozen=True)
class LevelOverhaulSpec:
    map_name: str
    level_path: str
    # SkyAtmosphere
    rayleigh: tuple[float, float, float]
    rayleigh_scale: float
    mie: tuple[float, float, float]
    mie_scale: float
    mie_aniso: float
    sky_lum: tuple[float, float, float]
    # DirectionalLight
    sun_intensity: float
    sun_temp: float
    sun_rgb8: tuple[int, int, int]
    # SkyLight
    sky_intensity: float
    sky_rgb8: tuple[int, int, int]
    lower_hemi: tuple[float, float, float]
    # ExponentialHeightFog
    fog_density: float
    fog_start_cm: float
    fog_max_opacity: float
    fog_color: tuple[float, float, float]
    fog_dir_color: tuple[float, float, float]
    # VolumetricCloud
    cloud_bottom_km: float
    cloud_height_km: float


LEVEL_SPECS: tuple[LevelOverhaulSpec, ...] = (
    LevelOverhaulSpec(
        map_name="CoastSprint",
        level_path="/Game/CoastSprint/CoastSprint",
        rayleigh=(0.065, 0.25, 1.00),
        rayleigh_scale=0.036,
        mie=(1.00, 0.98, 0.94),
        mie_scale=0.0022,
        mie_aniso=0.78,
        sky_lum=(0.72, 0.88, 1.16),
        sun_intensity=3400.0,
        sun_temp=6100.0,
        sun_rgb8=(255, 250, 240),
        sky_intensity=1.95,
        sky_rgb8=(178, 218, 255),
        lower_hemi=(0.08, 0.11, 0.14),
        fog_density=0.0055,
        fog_start_cm=14000.0,
        fog_max_opacity=0.28,
        fog_color=(0.32, 0.58, 0.92),
        fog_dir_color=(0.98, 0.92, 0.78),
        cloud_bottom_km=2.2,
        cloud_height_km=0.95,
    ),
    LevelOverhaulSpec(
        map_name="RidgeClub",
        level_path="/Game/Maps/RidgeClub/RidgeClub",
        rayleigh=(0.065, 0.25, 1.00),
        rayleigh_scale=0.036,
        mie=(1.00, 0.90, 0.74),
        mie_scale=0.0026,
        mie_aniso=0.80,
        sky_lum=(0.74, 0.86, 1.16),
        sun_intensity=3200.0,
        sun_temp=5200.0,
        sun_rgb8=(255, 236, 206),
        sky_intensity=1.90,
        sky_rgb8=(184, 214, 255),
        lower_hemi=(0.09, 0.09, 0.12),
        fog_density=0.0060,
        fog_start_cm=13500.0,
        fog_max_opacity=0.30,
        fog_color=(0.40, 0.60, 0.86),
        fog_dir_color=(1.00, 0.84, 0.56),
        cloud_bottom_km=2.6,
        cloud_height_km=0.78,
    ),
    LevelOverhaulSpec(
        map_name="CoastFinal",
        level_path="/Game/Maps/CoastFinal/CoastFinal",
        rayleigh=(0.18, 0.28, 1.00),
        rayleigh_scale=0.038,
        mie=(1.00, 0.62, 0.34),
        mie_scale=0.0065,
        mie_aniso=0.85,
        sky_lum=(1.02, 0.86, 1.08),
        sun_intensity=3100.0,
        sun_temp=4150.0,
        sun_rgb8=(255, 208, 152),
        sky_intensity=2.15,
        sky_rgb8=(178, 186, 245),
        lower_hemi=(0.12, 0.10, 0.15),
        fog_density=0.0072,
        fog_start_cm=13000.0,
        fog_max_opacity=0.34,
        fog_color=(0.72, 0.50, 0.44),
        fog_dir_color=(1.00, 0.70, 0.38),
        cloud_bottom_km=1.9,
        cloud_height_km=1.05,
    ),
    LevelOverhaulSpec(
        map_name="EmeraldValley",
        level_path="/Game/Maps/EmeraldValley/EmeraldValley",
        rayleigh=(0.075, 0.34, 1.00),
        rayleigh_scale=0.036,
        mie=(0.90, 0.98, 1.00),
        mie_scale=0.0032,
        mie_aniso=0.76,
        sky_lum=(0.72, 0.92, 1.14),
        sun_intensity=3250.0,
        sun_temp=6200.0,
        sun_rgb8=(248, 255, 248),
        sky_intensity=1.95,
        sky_rgb8=(168, 224, 248),
        lower_hemi=(0.07, 0.11, 0.12),
        fog_density=0.0090,
        fog_start_cm=12000.0,
        fog_max_opacity=0.36,
        fog_color=(0.36, 0.64, 0.82),
        fog_dir_color=(0.90, 0.98, 0.92),
        cloud_bottom_km=2.0,
        cloud_height_km=0.90,
    ),
    LevelOverhaulSpec(
        map_name="TuscanBend",
        level_path="/Game/Maps/TuscanBend/TuscanBend",
        rayleigh=(0.065, 0.25, 1.00),
        rayleigh_scale=0.036,
        mie=(1.00, 0.96, 0.86),
        mie_scale=0.0023,
        mie_aniso=0.78,
        sky_lum=(0.74, 0.88, 1.16),
        sun_intensity=3450.0,
        sun_temp=5750.0,
        sun_rgb8=(255, 246, 224),
        sky_intensity=1.90,
        sky_rgb8=(176, 214, 255),
        lower_hemi=(0.09, 0.10, 0.12),
        fog_density=0.0052,
        fog_start_cm=14500.0,
        fog_max_opacity=0.26,
        fog_color=(0.36, 0.60, 0.90),
        fog_dir_color=(1.00, 0.92, 0.74),
        cloud_bottom_km=2.4,
        cloud_height_km=0.80,
    ),
    LevelOverhaulSpec(
        map_name="CoastalLoop",
        level_path="/Game/Maps/CoastalLoop/CoastalLoop",
        rayleigh=(0.060, 0.25, 1.00),
        rayleigh_scale=0.037,
        mie=(1.00, 0.99, 0.96),
        mie_scale=0.0020,
        mie_aniso=0.76,
        sky_lum=(0.70, 0.88, 1.18),
        sun_intensity=3450.0,
        sun_temp=6300.0,
        sun_rgb8=(255, 252, 244),
        sky_intensity=1.95,
        sky_rgb8=(166, 218, 255),
        lower_hemi=(0.08, 0.12, 0.15),
        fog_density=0.0046,
        fog_start_cm=15500.0,
        fog_max_opacity=0.24,
        fog_color=(0.30, 0.62, 0.94),
        fog_dir_color=(1.00, 0.96, 0.86),
        cloud_bottom_km=2.4,
        cloud_height_km=0.85,
    ),
    LevelOverhaulSpec(
        map_name="ExpresswayMorning",
        level_path="/Game/Maps/ExpresswayMorning/ExpresswayMorning",
        rayleigh=(0.065, 0.25, 1.00),
        rayleigh_scale=0.037,
        mie=(1.00, 0.98, 0.94),
        mie_scale=0.0022,
        mie_aniso=0.78,
        sky_lum=(0.72, 0.88, 1.16),
        sun_intensity=3450.0,
        sun_temp=6150.0,
        sun_rgb8=(255, 250, 240),
        sky_intensity=1.95,
        sky_rgb8=(172, 218, 255),
        lower_hemi=(0.08, 0.11, 0.14),
        fog_density=0.0052,
        fog_start_cm=15000.0,
        fog_max_opacity=0.26,
        fog_color=(0.32, 0.60, 0.92),
        fog_dir_color=(0.98, 0.94, 0.82),
        cloud_bottom_km=2.4,
        cloud_height_km=0.85,
    ),
    LevelOverhaulSpec(
        map_name="ExpresswayAmber",
        level_path="/Game/Maps/ExpresswayAmber/ExpresswayAmber",
        rayleigh=(0.16, 0.30, 1.00),
        rayleigh_scale=0.038,
        mie=(1.00, 0.68, 0.38),
        mie_scale=0.0060,
        mie_aniso=0.84,
        sky_lum=(1.00, 0.88, 1.06),
        sun_intensity=3200.0,
        sun_temp=4300.0,
        sun_rgb8=(255, 218, 162),
        sky_intensity=2.05,
        sky_rgb8=(186, 196, 246),
        lower_hemi=(0.10, 0.09, 0.12),
        fog_density=0.0068,
        fog_start_cm=13500.0,
        fog_max_opacity=0.32,
        fog_color=(0.74, 0.54, 0.42),
        fog_dir_color=(1.00, 0.76, 0.44),
        cloud_bottom_km=2.0,
        cloud_height_km=1.00,
    ),
)


def _lin(rgb: tuple[float, float, float], a: float = 1.0) -> ue.LinearColor:
    return ue.LinearColor(float(rgb[0]), float(rgb[1]), float(rgb[2]), float(a))


def _srgb8(rgb8: tuple[int, int, int], a: int = 255) -> ue.Color:
    c = ue.Color()
    c.r = int(rgb8[0])
    c.g = int(rgb8[1])
    c.b = int(rgb8[2])
    c.a = int(a)
    return c


def prepare_fresh_cloud_material():
    """恢复引擎原版干净体积云材质实例 m_SimpleVolumetricCloud_Inst（零白点噪点、零全白阴天云幕）。"""
    cloud_mat = ue.load_asset(ENGINE_CLOUD_PATH)
    ue.log(f"[WorldOverhaul] Using clean engine volumetric cloud material: {ENGINE_CLOUD_PATH} -> {cloud_mat is not None}")
    return cloud_mat


def densify_foliage_actor(act, map_seed: int) -> tuple[int, int]:
    """幂等安全地按局部坐标系加密既有护栏外 Grass / Wildflower / Shrub HISM 实例。"""
    comp = act.get_component_by_class(ue.HierarchicalInstancedStaticMeshComponent)
    if comp is None:
        return 0, 0
    mesh = comp.static_mesh
    mesh_name = mesh.get_name() if mesh is not None else ""
    label = f"{act.get_name()} {act.get_actor_label()} {mesh_name}"
    low = label.lower()
    is_grass = "grass" in low
    is_flower = ("wildflower" in low) or ("flower" in low)
    is_shrub = ("shrub" in low) or ("bush" in low)
    if not (is_grass or is_flower or is_shrub):
        return 0, 0

    tags = list(act.tags)
    if DENSIFY_TAG in tags:
        return 0, 0

    orig_count = comp.get_instance_count()
    if orig_count <= 0:
        return 0, 0

    rng = random.Random(map_seed ^ hash(label))
    # 适度放大原有实例并聚簇增密（草/花 +1 个近邻，灌木仅略放大并少量 +0.4 聚簇，严格上限防卡顿）
    max_add = 1600 if (is_grass or is_flower) else 450
    base_scale_mul = 1.22 if is_grass else (1.28 if is_flower else 1.12)
    add_prob = 0.85 if is_grass else (0.95 if is_flower else 0.35)
    min_r, max_r = (95.0, 240.0) if (is_grass or is_flower) else (130.0, 290.0)

    new_transforms: list[ue.Transform] = []
    for idx in range(orig_count):
        tf = comp.get_instance_transform(idx, world_space=False)
        loc = tf.translation
        rot = tf.rotation.rotator()
        sc = tf.scale3d

        # 原地略微丰满已有实例
        boosted_sc = ue.Vector(sc.x * base_scale_mul, sc.y * base_scale_mul, sc.z * base_scale_mul)
        boosted_tf = ue.Transform(location=loc, rotation=rot, scale=boosted_sc)
        comp.update_instance_transform(
            idx, boosted_tf, world_space=False, mark_render_state_dirty=(idx == orig_count - 1), teleport=True
        )

        if len(new_transforms) < max_add and rng.random() < add_prob:
            ang = rng.uniform(0.0, math.tau)
            rad = rng.uniform(min_r, max_r)
            nx = loc.x + math.cos(ang) * rad
            ny = loc.y + math.sin(ang) * rad
            # 轻微下埋 4cm 避免在缓坡上悬空
            nz = loc.z - 4.0
            n_yaw = (rot.yaw + rng.uniform(0.0, 360.0)) % 360.0
            n_mul = rng.uniform(0.95, 1.38) * base_scale_mul
            n_tf = ue.Transform(
                location=ue.Vector(nx, ny, nz),
                rotation=ue.Rotator(pitch=rot.pitch, yaw=n_yaw, roll=rot.roll),
                scale=ue.Vector(sc.x * n_mul, sc.y * n_mul, sc.z * n_mul),
            )
            new_transforms.append(n_tf)

    if new_transforms:
        try:
            comp.add_instances(new_transforms, False, False)
        except Exception:
            for ntf in new_transforms:
                comp.add_instance(ntf, False)

    comp.modify()
    tags.append(DENSIFY_TAG)
    act.tags = tags
    return orig_count, len(new_transforms)


def overhaul_single_level(spec: LevelOverhaulSpec, cloud_mat, map_index: int) -> None:
    if not LEVELS.load_level(spec.level_path):
        raise RuntimeError(f"[WorldOverhaul] 无法加载关卡: {spec.level_path}")

    all_actors = ACTORS.get_all_level_actors()
    stats = {"sun": 0, "atmo": 0, "sky": 0, "fog": 0, "cloud": 0, "hism_orig": 0, "hism_added": 0}

    for act in all_actors:
        if act is None:
            continue
        if isinstance(act, ue.DirectionalLight):
            c = act.get_component_by_class(ue.DirectionalLightComponent)
            if c is not None:
                c.set_editor_property("intensity", float(spec.sun_intensity))
                c.set_editor_property("use_temperature", True)
                c.set_editor_property("temperature", float(spec.sun_temp))
                c.set_editor_property("light_color", _srgb8(spec.sun_rgb8))
                stats["sun"] += 1
        elif isinstance(act, ue.SkyAtmosphere):
            c = act.get_component_by_class(ue.SkyAtmosphereComponent)
            if c is not None:
                c.set_editor_property("rayleigh_scattering", _lin(spec.rayleigh))
                c.set_editor_property("rayleigh_scattering_scale", float(spec.rayleigh_scale))
                c.set_editor_property("mie_scattering", _lin(spec.mie))
                c.set_editor_property("mie_scattering_scale", float(spec.mie_scale))
                c.set_editor_property("mie_anisotropy", float(spec.mie_aniso))
                c.set_editor_property("sky_luminance_factor", _lin(spec.sky_lum))
                stats["atmo"] += 1
        elif isinstance(act, ue.SkyLight):
            c = act.get_component_by_class(ue.SkyLightComponent)
            if c is not None:
                c.set_editor_property("intensity", float(spec.sky_intensity))
                c.set_editor_property("light_color", _srgb8(spec.sky_rgb8))
                c.set_editor_property("lower_hemisphere_is_black", False)
                c.set_editor_property("lower_hemisphere_color", _lin(spec.lower_hemi))
                stats["sky"] += 1
        elif isinstance(act, ue.ExponentialHeightFog):
            c = act.get_component_by_class(ue.ExponentialHeightFogComponent)
            if c is not None:
                c.set_editor_property("fog_density", float(spec.fog_density))
                c.set_editor_property("start_distance", float(spec.fog_start_cm))
                c.set_editor_property("fog_max_opacity", float(spec.fog_max_opacity))
                c.set_editor_property("fog_inscattering_luminance", _lin(spec.fog_color))
                c.set_editor_property("directional_inscattering_luminance", _lin(spec.fog_dir_color))
                c.set_editor_property("directional_inscattering_start_distance", float(spec.fog_start_cm * 0.85))
                stats["fog"] += 1
        elif isinstance(act, ue.VolumetricCloud):
            c = act.get_component_by_class(ue.VolumetricCloudComponent)
            if c is not None:
                if cloud_mat is not None:
                    c.set_editor_property("material", cloud_mat)
                c.set_editor_property("layer_bottom_altitude", float(spec.cloud_bottom_km))
                c.set_editor_property("layer_height", float(spec.cloud_height_km))
                stats["cloud"] += 1
        else:
            o_cnt, a_cnt = densify_foliage_actor(act, 20261202 + map_index * 97)
            stats["hism_orig"] += o_cnt
            stats["hism_added"] += a_cnt

    if not LEVELS.save_current_level():
        raise RuntimeError(f"[WorldOverhaul] 关卡保存失败: {spec.level_path}")
    ue.log(
        f"[WorldOverhaul] Saved {spec.map_name:18s}: sun={stats['sun']} atmo={stats['atmo']} "
        f"sky={stats['sky']} fog={stats['fog']} cloud={stats['cloud']} "
        f"foliage_orig={stats['hism_orig']} foliage_added={stats['hism_added']}"
    )


def main() -> None:
    cloud_mat = prepare_fresh_cloud_material()
    for idx, spec in enumerate(LEVEL_SPECS):
        overhaul_single_level(spec, cloud_mat, idx)
    # 增密完成后强制校验并剔除任何侵入沥青/路肩/护栏净空的草花灌木实例
    import fix_foliage_road_clearance
    fix_foliage_road_clearance.main()
    ue.log("[WorldOverhaul] All 8 maps sky/cloud/lighting/foliage overhaul complete!")


if __name__ == "__main__":
    main()
