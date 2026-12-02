"""在 Unreal Engine 5.8 Editor 中自动化建造全部 7 张全新独立高画质地图关卡（.umap）。

保留现有 `/Game/CoastSprint/CoastSprint` 完整不受破坏，为每张新地图打造截然不同的
Nanite + Lumen + Two-Sided Foliage SSS + SkyAtmosphere + VolumetricCloud + ExponentialHeightFog + HISM
视觉主题与材质色板，输出至 `/Game/Maps/<MapName>/<MapName>.umap`：
  1. RidgeClub         - 金秋红叶高山脊（18° 金橙秋阳 4200K / 深钴高空 / 金白云海 / 红橙黄三套秋叶）
  2. CoastFinal        - 熔金晚霞赤壁海岬（7.2° 落日熔金 2900K / 紫绯橘红晚霞 / 深靛碎金海 / 赤壁灯塔）
  3. EmeraldValley     - 翡翠晨雾幽谷（26° 清冽晨阳 6800K / 浓润青白谷底晨雾 / 微湿柏油 / 苍翠松林与清溪）
  4. TuscanBend        - 暖阳托斯卡纳花丘（42° 暖白南欧日光 5600K / 麦穗金+薰衣草紫花丘 / 银橄榄+柏树农庄）
  5. CoastalLoop       - 碧海白崖地中海度假环岛（54° 正午日光 6000K / 蔚蓝晴空 / 宝石海 / 奶白石灰岩 / 红白路肩灯塔）
  6. ExpresswayMorning - 晴晨滨海高速（30° 清爽晨阳 6300K / 青蓝海湾晴空 / 三车道高速与鲜翠林带）
  7. ExpresswayAmber   - 暮金红岩山海高速（13° 暖琥珀晚午阳 3600K / 紫金暮霞 / 赭石红岩山海 / 暖金秋林）

运行方式：
  D:\\UE_5.8\\Engine\\Binaries\\Win64\\UnrealEditor-Cmd.exe ^
    B:\\CoastalDriveUE5\\CoastalCareerUE.uproject ^
    -ExecutePythonScript=B:\\CoastalDriveUE5\\Tools\\build_all_ue5_maps.py ^
    -unattended -nop4 -nosplash -NullRHI
"""

from __future__ import annotations

import csv
import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import unreal as ue

COAST_SPRINT_ROOT = "/Game/CoastSprint"
MAPS_CONTENT_ROOT = "/Game/Maps"
GENERATED_TAG = "GeneratedUE5MapActor"

PROJECT_DIR = Path(ue.Paths.convert_relative_path_to_full(ue.Paths.project_dir()))
IMPORT_MAPS_DIR = PROJECT_DIR / "Import" / "Maps"
ENDLESS_TILES_DIR = IMPORT_MAPS_DIR / "EndlessTiles"
SPLINES_DIR = PROJECT_DIR / "Content" / "Data" / "splines"

ASSETS = ue.get_editor_subsystem(ue.EditorAssetSubsystem)
ACTORS = ue.get_editor_subsystem(ue.EditorActorSubsystem)
LEVELS = ue.get_editor_subsystem(ue.LevelEditorSubsystem)
UNREAL_EDITOR = ue.get_editor_subsystem(ue.UnrealEditorSubsystem)
ASSET_TOOLS = ue.AssetToolsHelpers.get_asset_tools()

RGB = tuple[float, float, float]


@dataclass(frozen=True)
class FoliageVariant:
    """单套 HISM 植被/树冠色彩与 SSS 材质配置。"""

    key: str
    leaf0: RGB
    leaf1: RGB
    leaf2: RGB
    sss0: RGB
    sss1: RGB
    sss2: RGB
    roughness: float = 0.62


@dataclass(frozen=True)
class MapVisualTheme:
    """单张 UE 5.8 地图的完整光照、大气、体积云、高度雾、水面与材质色板。"""

    map_name: str
    display_title: str

    # --- 太阳光（对齐 CoastSprint -4 EV 曝光标定：基准强度 ~4062.5 lux，绝不爆白或死黑） ---
    sun_pitch: float
    sun_yaw: float
    sun_intensity: float
    sun_temperature: float
    sun_color_rgb8: tuple[int, int, int] = (255, 255, 255)
    sun_disk_color_scale: RGB = (1.0, 1.0, 1.0)

    # --- SkyAtmosphere 瑞利/米氏/臭氧散射 ---
    rayleigh_scattering: RGB = (0.175, 0.410, 1.000)
    rayleigh_scale: float = 0.0331
    mie_scattering: RGB = (1.0, 1.0, 1.0)
    mie_scale: float = 0.0040
    mie_absorption_scale: float = 0.000444
    mie_anisotropy: float = 0.80
    other_absorption_scale: float = 0.001881
    sky_luminance_factor: RGB = (1.0, 1.0, 1.0)
    ground_albedo_rgb8: tuple[int, int, int] = (90, 96, 86)

    # --- SkyLight 天光补光（real_time_capture=False，运行时由 GameMode 自动 RecaptureSky） ---
    skylight_intensity: float = 2.20
    skylight_color_rgb8: tuple[int, int, int] = (255, 255, 255)
    lower_hemisphere_black: bool = False
    lower_hemisphere_color: RGB = (0.10, 0.11, 0.12)

    # --- ExponentialHeightFog 空气透视与谷底高度雾 ---
    fog_density: float = 0.015
    fog_height_falloff: float = 0.20
    fog_start_distance: float = 18000.0
    fog_max_opacity: float = 0.40
    fog_inscattering_color: RGB = (0.45, 0.62, 0.80)
    fog_dir_inscattering_color: RGB = (0.95, 0.78, 0.55)
    fog_dir_exponent: float = 4.0
    fog_z_cm: float = 0.0

    # --- VolumetricCloud 体积云 ---
    cloud_bottom_km: float = 2.2
    cloud_height_km: float = 0.85
    cloud_tracing_km: float = 26.0
    cloud_view_sample_scale: float = 0.30
    cloud_shadow_sample_scale: float = 0.14

    # --- 路面与设施色板 ---
    asphalt_tint: RGB = (0.58, 0.60, 0.64)
    asphalt_roughness_override: float | None = None
    paint_white: RGB = (0.78, 0.77, 0.74)
    paint_yellow: RGB = (0.82, 0.56, 0.08)
    curb_tint: RGB = (0.84, 0.82, 0.78)
    guardrail_tint: RGB = (0.76, 0.79, 0.82)
    guardrail_roughness: float = 0.42
    guardrail_metallic: float = 0.62

    # --- 地表、崖壁、远山、水体/云海 ---
    meadow_tint: RGB = (0.34, 0.52, 0.22)
    gravel_tint: RGB = (0.66, 0.62, 0.56)
    cliff_tint: RGB = (0.74, 0.68, 0.60)
    cliff_roughness: float = 0.86
    mountain_rock_tint: RGB = (0.56, 0.52, 0.46)
    mountain_slope_tint: RGB = (0.24, 0.34, 0.18)

    water_color: RGB = (0.010, 0.085, 0.155)
    water_roughness: float = 0.06
    water_drift: tuple[float, float] = (0.018, -0.012)
    stream_color: RGB = (0.014, 0.22, 0.20)
    stream_roughness: float = 0.055
    cloud_sea_color: RGB = (0.94, 0.88, 0.76)
    cloud_sea_emissive: RGB = (0.20, 0.17, 0.12)

    # --- 岩石与树干 ---
    boulder_tint: RGB = (0.86, 0.82, 0.76)
    boulder_roughness: float = 0.85
    bark_tint: RGB = (0.86, 0.80, 0.72)

    # --- HISM 树木、灌木、草甸与野花 ---
    oak_variants: tuple[FoliageVariant, ...] = ()
    shrub_bark: RGB = (0.09, 0.07, 0.05)
    shrub_leaf: RGB = (0.052, 0.10, 0.026)
    shrub_sss: RGB = (0.11, 0.16, 0.028)
    shrub_alt_leaf: RGB | None = None
    shrub_alt_sss: RGB | None = None
    grass_fescue: RGB = (0.10, 0.135, 0.036)
    grass_fescue_sss: RGB = (0.14, 0.17, 0.036)
    grass_rye: RGB = (0.068, 0.12, 0.030)
    grass_rye_sss: RGB = (0.12, 0.16, 0.032)
    wildflower: RGB = (0.68, 0.64, 0.48)
    wildflower_sss: RGB = (0.30, 0.26, 0.14)
    wildflower_alt: RGB | None = None
    wildflower_alt_sss: RGB | None = None

    # --- 地标材质微调 ---
    prop_wall_tint: RGB = (0.90, 0.86, 0.78)
    prop_roof_tint: RGB = (0.86, 0.24, 0.14)
    prop_cypress_tint: RGB = (0.12, 0.24, 0.10)
    prop_lantern_emissive: RGB = (2.8, 1.85, 0.55)
    extra_mountains: tuple[tuple[RGB, float, RGB], ...] = field(default_factory=tuple)


MAP_THEMES: dict[str, MapVisualTheme] = {
    # 1. 金秋红叶高山脊（太阳自右侧开阔山谷斜射 -132° 照亮左侧红叶山坡与沥青，背阴通透不死黑）
    "RidgeClub": MapVisualTheme(
        map_name="RidgeClub",
        display_title="金秋红叶高山脊",
        sun_pitch=-22.0,
        sun_yaw=-132.0,
        sun_intensity=4550.0,
        sun_temperature=4400.0,
        sun_color_rgb8=(255, 228, 186),
        sun_disk_color_scale=(1.45, 1.05, 0.65),
        rayleigh_scattering=(0.11, 0.34, 1.00),
        rayleigh_scale=0.036,
        mie_scattering=(1.0, 0.82, 0.60),
        mie_scale=0.0050,
        mie_anisotropy=0.84,
        sky_luminance_factor=(1.08, 1.12, 1.24),
        ground_albedo_rgb8=(136, 102, 68),
        skylight_intensity=3.20,
        skylight_color_rgb8=(224, 234, 255),
        lower_hemisphere_black=False,
        lower_hemisphere_color=(0.38, 0.30, 0.20),
        fog_density=0.024,
        fog_height_falloff=0.46,
        fog_start_distance=12000.0,
        fog_max_opacity=0.50,
        fog_inscattering_color=(0.94, 0.78, 0.54),
        fog_dir_inscattering_color=(1.00, 0.72, 0.34),
        fog_dir_exponent=5.0,
        fog_z_cm=-1400.0,
        cloud_bottom_km=2.8,
        cloud_height_km=0.70,
        asphalt_tint=(0.72, 0.74, 0.78),
        paint_yellow=(0.98, 0.72, 0.08),
        curb_tint=(0.90, 0.84, 0.76),
        meadow_tint=(0.92, 0.78, 0.58),
        gravel_tint=(0.86, 0.74, 0.62),
        cliff_tint=(0.96, 0.84, 0.68),
        mountain_rock_tint=(0.98, 0.88, 0.76),
        mountain_slope_tint=(0.78, 0.42, 0.18),
        cloud_sea_color=(0.98, 0.92, 0.80),
        cloud_sea_emissive=(0.24, 0.20, 0.14),
        boulder_tint=(0.92, 0.70, 0.52),
        bark_tint=(0.88, 0.76, 0.64),
        oak_variants=(
            FoliageVariant(
                key="Crimson",
                leaf0=(0.24, 0.022, 0.012),
                leaf1=(0.44, 0.048, 0.018),
                leaf2=(0.62, 0.088, 0.024),
                sss0=(0.38, 0.045, 0.015),
                sss1=(0.58, 0.080, 0.020),
                sss2=(0.74, 0.120, 0.028),
                roughness=0.58,
            ),
            FoliageVariant(
                key="Orange",
                leaf0=(0.34, 0.085, 0.012),
                leaf1=(0.56, 0.175, 0.018),
                leaf2=(0.74, 0.265, 0.026),
                sss0=(0.48, 0.140, 0.018),
                sss1=(0.70, 0.240, 0.024),
                sss2=(0.84, 0.340, 0.032),
                roughness=0.58,
            ),
            FoliageVariant(
                key="Gold",
                leaf0=(0.36, 0.220, 0.018),
                leaf1=(0.58, 0.385, 0.032),
                leaf2=(0.78, 0.540, 0.050),
                sss0=(0.52, 0.320, 0.024),
                sss1=(0.72, 0.480, 0.036),
                sss2=(0.88, 0.620, 0.056),
                roughness=0.56,
            ),
            FoliageVariant(
                key="Bronze",
                leaf0=(0.14, 0.105, 0.026),
                leaf1=(0.24, 0.180, 0.040),
                leaf2=(0.34, 0.255, 0.055),
                sss0=(0.24, 0.180, 0.038),
                sss1=(0.38, 0.280, 0.052),
                sss2=(0.50, 0.360, 0.068),
                roughness=0.62,
            ),
        ),
        shrub_leaf=(0.44, 0.09, 0.020),
        shrub_sss=(0.58, 0.15, 0.028),
        shrub_alt_leaf=(0.58, 0.32, 0.032),
        shrub_alt_sss=(0.72, 0.42, 0.042),
        grass_fescue=(0.42, 0.28, 0.08),
        grass_fescue_sss=(0.54, 0.36, 0.10),
        grass_rye=(0.34, 0.22, 0.06),
        grass_rye_sss=(0.46, 0.30, 0.08),
        wildflower=(0.78, 0.48, 0.12),
        wildflower_sss=(0.58, 0.32, 0.08),
    ),
    # 2. 熔金晚霞赤壁海岬
    "CoastFinal": MapVisualTheme(
        map_name="CoastFinal",
        display_title="熔金晚霞赤壁海岬",
        sun_pitch=-7.2,
        sun_yaw=-160.0,
        sun_intensity=4650.0,
        sun_temperature=2900.0,
        sun_color_rgb8=(255, 168, 92),
        sun_disk_color_scale=(2.30, 1.15, 0.50),
        rayleigh_scattering=(0.28, 0.28, 0.96),
        rayleigh_scale=0.038,
        mie_scattering=(1.00, 0.46, 0.22),
        mie_scale=0.0115,
        mie_absorption_scale=0.0007,
        mie_anisotropy=0.88,
        other_absorption_scale=0.0044,
        sky_luminance_factor=(1.36, 0.78, 0.86),
        ground_albedo_rgb8=(108, 52, 40),
        skylight_intensity=2.15,
        skylight_color_rgb8=(238, 168, 178),
        lower_hemisphere_black=False,
        lower_hemisphere_color=(0.14, 0.07, 0.10),
        fog_density=0.022,
        fog_height_falloff=0.22,
        fog_start_distance=14000.0,
        fog_max_opacity=0.50,
        fog_inscattering_color=(0.88, 0.34, 0.24),
        fog_dir_inscattering_color=(1.00, 0.48, 0.14),
        fog_dir_exponent=6.0,
        fog_z_cm=-1500.0,
        cloud_bottom_km=1.8,
        cloud_height_km=1.10,
        cloud_tracing_km=32.0,
        asphalt_tint=(0.48, 0.46, 0.50),
        asphalt_roughness_override=0.60,
        curb_tint=(0.94, 0.88, 0.84),
        guardrail_tint=(0.82, 0.72, 0.68),
        meadow_tint=(0.72, 0.52, 0.36),
        gravel_tint=(0.82, 0.56, 0.42),
        cliff_tint=(0.94, 0.58, 0.42),
        mountain_rock_tint=(0.48, 0.28, 0.36),
        mountain_slope_tint=(0.30, 0.16, 0.22),
        water_color=(0.005, 0.018, 0.068),
        water_roughness=0.045,
        water_drift=(0.022, -0.015),
        boulder_tint=(0.78, 0.42, 0.30),
        bark_tint=(0.74, 0.54, 0.44),
        oak_variants=(
            FoliageVariant(
                key="Copper",
                leaf0=(0.14, 0.095, 0.028),
                leaf1=(0.24, 0.150, 0.036),
                leaf2=(0.36, 0.210, 0.044),
                sss0=(0.46, 0.200, 0.038),
                sss1=(0.64, 0.280, 0.048),
                sss2=(0.82, 0.360, 0.060),
                roughness=0.60,
            ),
        ),
        shrub_leaf=(0.22, 0.12, 0.034),
        shrub_sss=(0.48, 0.22, 0.044),
        grass_fescue=(0.32, 0.18, 0.045),
        grass_fescue_sss=(0.52, 0.28, 0.060),
        grass_rye=(0.24, 0.14, 0.038),
        grass_rye_sss=(0.44, 0.24, 0.050),
        wildflower=(0.82, 0.46, 0.16),
        wildflower_sss=(0.66, 0.34, 0.10),
        prop_wall_tint=(0.94, 0.88, 0.82),
        prop_roof_tint=(0.82, 0.12, 0.08),
        prop_lantern_emissive=(3.6, 2.2, 0.55),
    ),
    # 3. 翡翠晨雾幽谷
    "EmeraldValley": MapVisualTheme(
        map_name="EmeraldValley",
        display_title="翡翠晨雾幽谷",
        sun_pitch=-26.0,
        sun_yaw=138.0,
        sun_intensity=3750.0,
        sun_temperature=6800.0,
        sun_color_rgb8=(224, 245, 255),
        sun_disk_color_scale=(1.05, 1.12, 1.18),
        rayleigh_scattering=(0.14, 0.48, 0.98),
        rayleigh_scale=0.034,
        mie_scattering=(0.86, 0.98, 1.00),
        mie_scale=0.0078,
        mie_anisotropy=0.76,
        sky_luminance_factor=(0.86, 1.05, 1.12),
        ground_albedo_rgb8=(44, 82, 74),
        skylight_intensity=2.35,
        skylight_color_rgb8=(192, 238, 244),
        lower_hemisphere_black=False,
        lower_hemisphere_color=(0.12, 0.22, 0.22),
        fog_density=0.056,
        fog_height_falloff=0.58,
        fog_start_distance=4200.0,
        fog_max_opacity=0.68,
        fog_inscattering_color=(0.54, 0.78, 0.80),
        fog_dir_inscattering_color=(0.76, 0.92, 0.88),
        fog_dir_exponent=3.5,
        fog_z_cm=-450.0,
        cloud_bottom_km=1.9,
        cloud_height_km=0.95,
        asphalt_tint=(0.48, 0.54, 0.58),
        asphalt_roughness_override=0.34,
        curb_tint=(0.72, 0.80, 0.82),
        guardrail_tint=(0.78, 0.88, 0.92),
        guardrail_roughness=0.35,
        meadow_tint=(0.76, 0.90, 0.84),
        gravel_tint=(0.60, 0.72, 0.74),
        cliff_tint=(0.72, 0.86, 0.82),
        cliff_roughness=0.72,
        mountain_rock_tint=(0.54, 0.76, 0.80),
        mountain_slope_tint=(0.10, 0.34, 0.24),
        water_color=(0.010, 0.16, 0.17),
        water_roughness=0.055,
        stream_color=(0.014, 0.24, 0.21),
        stream_roughness=0.05,
        water_drift=(0.034, -0.008),
        cloud_sea_color=(0.72, 0.86, 0.88),
        cloud_sea_emissive=(0.14, 0.20, 0.20),
        boulder_tint=(0.44, 0.58, 0.62),
        boulder_roughness=0.66,
        bark_tint=(0.56, 0.64, 0.62),
        oak_variants=(
            FoliageVariant(
                key="Emerald",
                leaf0=(0.016, 0.072, 0.044),
                leaf1=(0.028, 0.125, 0.074),
                leaf2=(0.048, 0.178, 0.102),
                sss0=(0.036, 0.140, 0.082),
                sss1=(0.062, 0.210, 0.118),
                sss2=(0.095, 0.275, 0.148),
                roughness=0.58,
            ),
        ),
        shrub_leaf=(0.024, 0.115, 0.072),
        shrub_sss=(0.058, 0.195, 0.115),
        grass_fescue=(0.036, 0.135, 0.082),
        grass_fescue_sss=(0.068, 0.205, 0.120),
        grass_rye=(0.028, 0.118, 0.072),
        grass_rye_sss=(0.056, 0.185, 0.108),
        wildflower=(0.66, 0.82, 0.76),
        wildflower_sss=(0.30, 0.44, 0.38),
        prop_wall_tint=(0.52, 0.62, 0.66),
    ),
    # 4. 暖阳托斯卡纳花丘（收敛曝光，保留高饱和麦穗金 + 薰衣草紫顶点色与清晰浅蓝晴空）
    "TuscanBend": MapVisualTheme(
        map_name="TuscanBend",
        display_title="暖阳托斯卡纳花丘",
        sun_pitch=-38.0,
        sun_yaw=122.0,
        sun_intensity=3450.0,
        sun_temperature=5600.0,
        sun_color_rgb8=(255, 245, 224),
        sun_disk_color_scale=(1.12, 1.04, 0.90),
        rayleigh_scattering=(0.16, 0.38, 1.00),
        rayleigh_scale=0.034,
        mie_scattering=(1.00, 0.94, 0.82),
        mie_scale=0.0040,
        mie_anisotropy=0.78,
        sky_luminance_factor=(0.90, 0.96, 1.10),
        ground_albedo_rgb8=(128, 108, 68),
        skylight_intensity=1.75,
        skylight_color_rgb8=(248, 240, 224),
        lower_hemisphere_black=False,
        lower_hemisphere_color=(0.18, 0.15, 0.10),
        fog_density=0.012,
        fog_height_falloff=0.18,
        fog_start_distance=20000.0,
        fog_max_opacity=0.32,
        fog_inscattering_color=(0.76, 0.70, 0.56),
        fog_dir_inscattering_color=(0.95, 0.84, 0.60),
        cloud_bottom_km=2.6,
        cloud_height_km=0.72,
        asphalt_tint=(0.48, 0.45, 0.41),
        curb_tint=(0.82, 0.76, 0.66),
        guardrail_tint=(0.78, 0.74, 0.68),
        meadow_tint=(0.82, 0.78, 0.74),
        gravel_tint=(0.76, 0.70, 0.58),
        cliff_tint=(0.78, 0.68, 0.52),
        mountain_rock_tint=(0.76, 0.66, 0.50),
        mountain_slope_tint=(0.64, 0.56, 0.30),
        boulder_tint=(0.90, 0.78, 0.58),
        bark_tint=(0.84, 0.78, 0.68),
        oak_variants=(
            FoliageVariant(
                key="SilverOlive",
                leaf0=(0.11, 0.145, 0.068),
                leaf1=(0.17, 0.210, 0.105),
                leaf2=(0.24, 0.275, 0.145),
                sss0=(0.16, 0.200, 0.088),
                sss1=(0.24, 0.285, 0.125),
                sss2=(0.32, 0.360, 0.165),
                roughness=0.68,
            ),
        ),
        shrub_leaf=(0.36, 0.16, 0.48),
        shrub_sss=(0.48, 0.24, 0.62),
        shrub_alt_leaf=(0.16, 0.22, 0.095),
        shrub_alt_sss=(0.24, 0.30, 0.130),
        grass_fescue=(0.46, 0.36, 0.12),
        grass_fescue_sss=(0.58, 0.46, 0.16),
        grass_rye=(0.38, 0.30, 0.10),
        grass_rye_sss=(0.50, 0.38, 0.14),
        wildflower=(0.44, 0.20, 0.62),
        wildflower_sss=(0.56, 0.28, 0.76),
        wildflower_alt=(0.86, 0.68, 0.18),
        wildflower_alt_sss=(0.74, 0.56, 0.14),
        prop_wall_tint=(0.94, 0.85, 0.68),
        prop_roof_tint=(0.84, 0.34, 0.18),
        prop_cypress_tint=(0.08, 0.17, 0.065),
    ),
    # 5. 碧海白崖地中海度假环岛（校准正午曝光不过曝，红白赛道路肩与白崖宝石海鲜明通透）
    "CoastalLoop": MapVisualTheme(
        map_name="CoastalLoop",
        display_title="碧海白崖地中海度假环岛",
        sun_pitch=-50.0,
        sun_yaw=145.0,
        sun_intensity=3450.0,
        sun_temperature=6000.0,
        sun_color_rgb8=(255, 253, 245),
        sun_disk_color_scale=(1.06, 1.05, 1.00),
        rayleigh_scattering=(0.12, 0.42, 1.00),
        rayleigh_scale=0.036,
        mie_scattering=(0.94, 0.98, 1.00),
        mie_scale=0.0026,
        mie_anisotropy=0.76,
        sky_luminance_factor=(0.88, 1.02, 1.15),
        ground_albedo_rgb8=(148, 144, 134),
        skylight_intensity=1.80,
        skylight_color_rgb8=(216, 238, 255),
        lower_hemisphere_black=False,
        lower_hemisphere_color=(0.10, 0.24, 0.32),
        fog_density=0.010,
        fog_height_falloff=0.16,
        fog_start_distance=24000.0,
        fog_max_opacity=0.28,
        fog_inscattering_color=(0.42, 0.74, 0.94),
        fog_dir_inscattering_color=(0.90, 0.94, 0.92),
        cloud_bottom_km=2.5,
        cloud_height_km=0.90,
        asphalt_tint=(0.44, 0.48, 0.54),
        curb_tint=(0.94, 0.92, 0.90),
        guardrail_tint=(0.82, 0.86, 0.90),
        meadow_tint=(0.42, 0.66, 0.22),
        gravel_tint=(0.68, 0.64, 0.58),
        cliff_tint=(0.82, 0.79, 0.73),
        mountain_rock_tint=(0.74, 0.76, 0.74),
        mountain_slope_tint=(0.30, 0.54, 0.18),
        water_color=(0.008, 0.24, 0.34),
        water_roughness=0.055,
        water_drift=(0.016, -0.014),
        boulder_tint=(0.95, 0.92, 0.85),
        bark_tint=(0.92, 0.88, 0.82),
        oak_variants=(
            FoliageVariant(
                key="ResortGreen",
                leaf0=(0.045, 0.125, 0.022),
                leaf1=(0.088, 0.210, 0.036),
                leaf2=(0.145, 0.285, 0.052),
                sss0=(0.095, 0.210, 0.038),
                sss1=(0.165, 0.310, 0.054),
                sss2=(0.240, 0.400, 0.072),
                roughness=0.58,
            ),
        ),
        shrub_leaf=(0.078, 0.195, 0.038),
        shrub_sss=(0.16, 0.30, 0.056),
        grass_fescue=(0.12, 0.23, 0.048),
        grass_fescue_sss=(0.20, 0.33, 0.068),
        grass_rye=(0.095, 0.20, 0.042),
        grass_rye_sss=(0.17, 0.29, 0.060),
        wildflower=(0.92, 0.88, 0.78),
        wildflower_sss=(0.48, 0.44, 0.34),
        prop_wall_tint=(0.98, 0.97, 0.95),
        prop_roof_tint=(0.88, 0.12, 0.10),
        prop_lantern_emissive=(3.2, 2.4, 0.95),
    ),
    # 6. 晴晨滨海高速
    "ExpresswayMorning": MapVisualTheme(
        map_name="ExpresswayMorning",
        display_title="晴晨滨海高速",
        sun_pitch=-30.0,
        sun_yaw=118.0,
        sun_intensity=4150.0,
        sun_temperature=6300.0,
        sun_color_rgb8=(242, 249, 255),
        sun_disk_color_scale=(1.10, 1.08, 1.02),
        rayleigh_scattering=(0.15, 0.45, 1.00),
        rayleigh_scale=0.034,
        mie_scattering=(0.95, 0.98, 1.00),
        mie_scale=0.0042,
        mie_anisotropy=0.78,
        sky_luminance_factor=(0.96, 1.05, 1.12),
        ground_albedo_rgb8=(94, 118, 102),
        skylight_intensity=2.30,
        skylight_color_rgb8=(220, 240, 255),
        lower_hemisphere_black=False,
        lower_hemisphere_color=(0.10, 0.20, 0.26),
        fog_density=0.013,
        fog_height_falloff=0.20,
        fog_start_distance=22000.0,
        fog_max_opacity=0.36,
        fog_inscattering_color=(0.52, 0.74, 0.90),
        fog_dir_inscattering_color=(0.96, 0.90, 0.74),
        cloud_bottom_km=2.4,
        cloud_height_km=0.80,
        asphalt_tint=(0.64, 0.67, 0.72),
        paint_white=(0.90, 0.92, 0.94),
        curb_tint=(0.82, 0.84, 0.86),
        meadow_tint=(0.24, 0.48, 0.18),
        gravel_tint=(0.64, 0.66, 0.62),
        cliff_tint=(0.78, 0.80, 0.76),
        mountain_rock_tint=(0.52, 0.56, 0.58),
        mountain_slope_tint=(0.14, 0.34, 0.16),
        water_color=(0.008, 0.16, 0.28),
        water_roughness=0.06,
        water_drift=(0.018, -0.012),
        boulder_tint=(0.82, 0.84, 0.80),
        bark_tint=(0.88, 0.84, 0.78),
        oak_variants=(
            FoliageVariant(
                key="FreshMorning",
                leaf0=(0.036, 0.098, 0.028),
                leaf1=(0.068, 0.165, 0.044),
                leaf2=(0.112, 0.228, 0.062),
                sss0=(0.075, 0.170, 0.045),
                sss1=(0.130, 0.255, 0.065),
                sss2=(0.195, 0.330, 0.088),
                roughness=0.60,
            ),
        ),
        shrub_leaf=(0.056, 0.145, 0.042),
        shrub_sss=(0.12, 0.24, 0.064),
        grass_fescue=(0.095, 0.185, 0.048),
        grass_fescue_sss=(0.16, 0.27, 0.072),
        grass_rye=(0.068, 0.155, 0.040),
        grass_rye_sss=(0.13, 0.23, 0.060),
        wildflower=(0.82, 0.84, 0.74),
        wildflower_sss=(0.42, 0.44, 0.32),
    ),
    # 7. 暮金红岩山海高速
    "ExpresswayAmber": MapVisualTheme(
        map_name="ExpresswayAmber",
        display_title="暮金红岩山海高速",
        sun_pitch=-13.0,
        sun_yaw=-152.0,
        sun_intensity=4350.0,
        sun_temperature=3600.0,
        sun_color_rgb8=(255, 198, 130),
        sun_disk_color_scale=(1.85, 1.15, 0.62),
        rayleigh_scattering=(0.22, 0.30, 0.96),
        rayleigh_scale=0.036,
        mie_scattering=(1.00, 0.58, 0.30),
        mie_scale=0.0085,
        mie_absorption_scale=0.0006,
        mie_anisotropy=0.86,
        other_absorption_scale=0.0034,
        sky_luminance_factor=(1.22, 0.86, 0.92),
        ground_albedo_rgb8=(128, 72, 46),
        skylight_intensity=2.05,
        skylight_color_rgb8=(236, 188, 174),
        lower_hemisphere_black=False,
        lower_hemisphere_color=(0.16, 0.10, 0.09),
        fog_density=0.018,
        fog_height_falloff=0.22,
        fog_start_distance=16000.0,
        fog_max_opacity=0.44,
        fog_inscattering_color=(0.86, 0.48, 0.28),
        fog_dir_inscattering_color=(1.00, 0.58, 0.22),
        fog_dir_exponent=5.5,
        cloud_bottom_km=2.0,
        cloud_height_km=1.00,
        cloud_tracing_km=30.0,
        asphalt_tint=(0.56, 0.52, 0.48),
        curb_tint=(0.88, 0.78, 0.66),
        guardrail_tint=(0.82, 0.74, 0.66),
        meadow_tint=(0.76, 0.54, 0.32),
        gravel_tint=(0.84, 0.58, 0.40),
        cliff_tint=(0.94, 0.56, 0.38),
        mountain_rock_tint=(0.88, 0.52, 0.34),
        mountain_slope_tint=(0.64, 0.40, 0.18),
        water_color=(0.005, 0.034, 0.108),
        water_roughness=0.05,
        water_drift=(0.020, -0.014),
        boulder_tint=(0.92, 0.54, 0.36),
        bark_tint=(0.82, 0.64, 0.50),
        oak_variants=(
            FoliageVariant(
                key="Gold",
                leaf0=(0.30, 0.180, 0.020),
                leaf1=(0.52, 0.310, 0.030),
                leaf2=(0.72, 0.440, 0.044),
                sss0=(0.46, 0.260, 0.028),
                sss1=(0.68, 0.390, 0.040),
                sss2=(0.84, 0.510, 0.054),
                roughness=0.58,
            ),
            FoliageVariant(
                key="Orange",
                leaf0=(0.32, 0.095, 0.016),
                leaf1=(0.54, 0.175, 0.024),
                leaf2=(0.70, 0.255, 0.032),
                sss0=(0.48, 0.150, 0.022),
                sss1=(0.68, 0.240, 0.032),
                sss2=(0.82, 0.320, 0.042),
                roughness=0.60,
            ),
            FoliageVariant(
                key="Bronze",
                leaf0=(0.18, 0.115, 0.024),
                leaf1=(0.30, 0.190, 0.036),
                leaf2=(0.42, 0.265, 0.048),
                sss0=(0.30, 0.190, 0.034),
                sss1=(0.46, 0.285, 0.048),
                sss2=(0.60, 0.370, 0.062),
                roughness=0.62,
            ),
        ),
        shrub_leaf=(0.36, 0.19, 0.036),
        shrub_sss=(0.52, 0.28, 0.048),
        grass_fescue=(0.42, 0.26, 0.072),
        grass_fescue_sss=(0.56, 0.35, 0.095),
        grass_rye=(0.34, 0.21, 0.058),
        grass_rye_sss=(0.46, 0.29, 0.078),
        wildflower=(0.84, 0.56, 0.18),
        wildflower_sss=(0.62, 0.38, 0.12),
    ),
}

MAP_BUILD_ORDER: tuple[str, ...] = (
    "RidgeClub",
    "CoastFinal",
    "EmeraldValley",
    "TuscanBend",
    "CoastalLoop",
    "ExpresswayMorning",
    "ExpresswayAmber",
)


# ---------------------------------------------------------------------------
# 通用属性与资产辅助函数
# ---------------------------------------------------------------------------


def set_props(obj, **fields) -> None:
    for key, value in fields.items():
        try:
            obj.set_editor_property(key, value)
        except Exception as exc:
            ue.log_warning(f"[set_props] 跳过属性 {obj.get_name()}.{key}: {exc}")


def lin_color(rgb: RGB, a: float = 1.0) -> ue.LinearColor:
    return ue.LinearColor(float(rgb[0]), float(rgb[1]), float(rgb[2]), float(a))


def srgb_color(rgb8: tuple[int, int, int], a: int = 255) -> ue.Color:
    # ue.Color 字段为 b, g, r, a（uint8）
    c = ue.Color()
    c.r = int(rgb8[0])
    c.g = int(rgb8[1])
    c.b = int(rgb8[2])
    c.a = int(a)
    return c


def load_shared_texture(name: str):
    return ASSETS.load_asset(f"{COAST_SPRINT_ROOT}/Textures/{name}")


def load_shared_mesh(name: str):
    return ASSETS.load_asset(f"{COAST_SPRINT_ROOT}/Meshes/{name}")


def import_map_texture(src_file: Path, dest_folder: str, asset_name: str, *, normal: bool = False, linear: bool = False):
    task = ue.AssetImportTask()
    for key, value in {
        "filename": str(src_file),
        "destination_path": dest_folder,
        "destination_name": asset_name,
        "automated": True,
        "replace_existing": True,
        "save": False,
    }.items():
        task.set_editor_property(key, value)
    ASSET_TOOLS.import_asset_tasks([task])
    tex = ASSETS.load_asset(f"{dest_folder}/{asset_name}")
    if tex is None:
        raise RuntimeError(f"贴图导入失败: {src_file}")
    if normal:
        tex.set_editor_property("compression_settings", ue.TextureCompressionSettings.TC_NORMALMAP)
        tex.set_editor_property("flip_green_channel", True)
        tex.set_editor_property("srgb", False)
    elif linear or "rough" in src_file.name.lower():
        tex.set_editor_property("srgb", False)
    return tex


def resolve_map_textures(map_import_dir: Path, tex_ue_dir: str) -> dict[str, Any]:
    """优先导入地图专属漫反射/法线贴图，缺失槽自动回退复用 /Game/CoastSprint/Textures/*。"""
    tex_src_dir = map_import_dir / "textures"
    resolved: dict[str, Any] = {}

    def find_local(candidates: tuple[str, ...]) -> Path | None:
        if not tex_src_dir.is_dir():
            return None
        for cand in candidates:
            p = tex_src_dir / cand
            if p.is_file():
                return p
        return None

    specs = (
        ("asphalt_diff", ("asphalt-diff.jpg", "asphalt_diff.png", "asphalt_diff.jpg"), "asphalt_diff", False, False),
        ("asphalt_nor", ("asphalt-nor.png", "asphalt_nor.png"), "asphalt_nor", True, False),
        ("asphalt_rough", ("asphalt-rough.png", "asphalt_rough.png"), "asphalt_rough", False, True),
        ("curb_diff", ("curb-diff.jpg", "curb_diff.png", "curb_diff.jpg"), "curb_diff", False, False),
        ("curb_nor", ("curb-nor.png", "curb_nor.png"), "curb_nor", True, False),
        ("curb_rough", ("curb-rough.png", "curb_rough.png"), "curb_rough", False, True),
        ("guardrail_diff", ("guardrail-diff.jpg", "guardrail_diff.png"), "guardrail_diff", False, False),
        ("guardrail_nor", ("guardrail-nor.png", "guardrail_nor.png"), "guardrail_nor", True, False),
        ("guardrail_rough", ("guardrail-rough.png", "guardrail_rough.png"), "guardrail_rough", False, True),
        ("gravel_diff", ("gravel-diff.jpg", "gravel_diff.png"), "gravel_diff", False, False),
        ("gravel_nor", ("gravel-nor.png", "gravel_nor.png"), "gravel_nor", True, False),
        ("meadow_diff", ("meadow-diff.jpg", "meadow_diff.jpg", "meadow_diff.png"), "meadow_diff", False, False),
        ("meadow_nor", ("meadow-nor.png", "meadow_nor.jpg", "meadow_nor.png"), "meadow_nor", True, False),
        ("meadow_rough", ("meadow-rough.png", "meadow_rough.jpg", "meadow_rough.png"), "meadow_rough", False, True),
        ("rock_diff", ("rock-diff.jpg", "rock_diff.png", "rock_diff.jpg"), "rock_diff", False, False),
        ("rock_nor", ("rock-nor.png", "rock_nor.png"), "rock_nor", True, False),
        ("rock_rough", ("rock-rough.png", "rock_rough.png"), "rock_rough", False, True),
        ("cliff_diff", ("cliff-diff.jpg", "cliff_diff.png", "cliff_diff.jpg"), "cliff_diff", False, False),
        ("mountain_nor", ("mountain-nor.png", "mountain_nor.png"), "mountain_nor", True, False),
        ("water_nor", ("water-nor.png", "water_nor.png"), "water_nor", True, False),
        ("oak_bark_diff", ("oak_bark_diff.png",), "oak_bark_diff", False, False),
        ("oak_bark_nor", ("oak_bark_nor.png",), "oak_bark_nor", True, False),
        ("oak_bark_rough", ("oak_bark_rough.png",), "oak_bark_rough", False, True),
    )

    for key, local_names, shared_name, is_nor, is_lin in specs:
        # 仅当漫反射贴图存在于本图 textures/ 目录时导入专属版本（法线/粗糙度可安全复用高清 2K 共享贴图以节省 Cook 体积与显存）
        local_p = find_local(local_names) if (not is_nor and not is_lin) else None
        if local_p is not None:
            resolved[key] = import_map_texture(local_p, tex_ue_dir, f"T_{key}", normal=is_nor, linear=is_lin)
        else:
            tex = load_shared_texture(shared_name)
            if tex is None:
                local_any = find_local(local_names)
                if local_any is not None:
                    tex = import_map_texture(local_any, tex_ue_dir, f"T_{key}", normal=is_nor, linear=is_lin)
            resolved[key] = tex
    return resolved


def import_static_mesh_file(src_file: Path, dest_folder: str, asset_name: str, *, nanite: bool = False):
    """兼容 .fbx / .glb / .obj 导入为 UE 5.8 StaticMesh，保留法线与顶点色。"""
    ext = src_file.suffix.lower()
    task = ue.AssetImportTask()
    for key, value in {
        "filename": str(src_file),
        "destination_path": dest_folder,
        "destination_name": asset_name,
        "automated": True,
        "replace_existing": True,
        "save": False,
    }.items():
        task.set_editor_property(key, value)

    if ext == ".fbx":
        options = ue.FbxImportUI()
        options.set_editor_property("automated_import_should_detect_type", False)
        options.set_editor_property("mesh_type_to_import", ue.FBXImportType.FBXIT_STATIC_MESH)
        options.set_editor_property("import_mesh", True)
        options.set_editor_property("import_materials", False)
        options.set_editor_property("import_textures", False)
        sdata = options.static_mesh_import_data
        set_props(
            sdata,
            combine_meshes=True,
            auto_generate_collision=False,
            build_nanite=nanite,
            force_front_x_axis=False,
            convert_scene=True,
            convert_scene_unit=True,
            transform_vertex_to_absolute=True,
            normal_import_method=ue.FBXNormalImportMethod.FBXNIM_IMPORT_NORMALS_AND_TANGENTS,
            vertex_color_import_option=ue.VertexColorImportOption.REPLACE,
        )
        task.set_editor_property("options", options)

    ASSET_TOOLS.import_asset_tasks([task])

    asset = ASSETS.load_asset(f"{dest_folder}/{asset_name}")
    if asset is None:
        # GLB/Interchange 可能按内部节点名生成静态网格，从 imported_object_paths 中查找
        for obj_path in list(task.imported_object_paths):
            loaded = ASSETS.load_asset(str(obj_path))
            if isinstance(loaded, ue.StaticMesh):
                asset = loaded
                break
    if asset is None or not isinstance(asset, ue.StaticMesh):
        raise RuntimeError(f"网格导入失败: {src_file} -> imported={list(task.imported_object_paths)}")

    if nanite and ext != ".fbx":
        ns = asset.get_editor_property("nanite_settings")
        ns.set_editor_property("enabled", True)
        asset.set_editor_property("nanite_settings", ns)

    return asset


# ---------------------------------------------------------------------------
# UE 5.8 材质图构建器（完全独立保存在 /Game/Maps/<MapName>/Materials/）
# ---------------------------------------------------------------------------


def build_pbr_material(
    mat_dir: str,
    name: str,
    color: RGB,
    roughness: float,
    *,
    metallic: float = 0.0,
    diffuse=None,
    normal=None,
    rough=None,
    instanced: bool = False,
    nanite: bool = False,
    tint: RGB | None = None,
    leaf_sss: RGB | None = None,
    two_sided: bool = False,
    drift: tuple[float, float] | None = None,
    uv_tile: float | None = None,
    use_vertex_color: bool = False,
    emissive: RGB | None = None,
    roughness_override: float | None = None,
):
    lib = ue.MaterialEditingLibrary
    mp = ue.MaterialProperty
    full_path = f"{mat_dir}/{name}"
    mat = ASSETS.load_asset(full_path) if ASSETS.does_asset_exist(full_path) else None
    if mat is None:
        mat = ASSET_TOOLS.create_asset(name, mat_dir, ue.Material, ue.MaterialFactoryNew())
    lib.delete_all_material_expressions(mat)

    if two_sided or leaf_sss is not None:
        mat.set_editor_property("two_sided", True)
    if leaf_sss is not None:
        mat.set_editor_property("shading_model", ue.MaterialShadingModel.MSM_TWO_SIDED_FOLIAGE)
    if instanced:
        lib.set_base_material_usage(mat, ue.MaterialUsage.MATUSAGE_INSTANCED_STATIC_MESHES)
    if nanite:
        lib.set_base_material_usage(mat, ue.MaterialUsage.MATUSAGE_NANITE)

    def const_val(val, x=-380, y=0):
        if isinstance(val, tuple):
            n = lib.create_material_expression(mat, ue.MaterialExpressionConstant3Vector, x, y)
            n.set_editor_property("constant", lin_color(val))
            return n
        n = lib.create_material_expression(mat, ue.MaterialExpressionConstant, x, y)
        n.set_editor_property("r", float(val))
        return n

    uv_node = None
    if uv_tile is not None:
        tc = lib.create_material_expression(mat, ue.MaterialExpressionTextureCoordinate, -860, -120)
        set_props(tc, u_tiling=float(uv_tile), v_tiling=float(uv_tile))
        uv_node = tc

    def sample(tex, y_off: int = -140, custom_uv=None):
        n = lib.create_material_expression(mat, ue.MaterialExpressionTextureSample, -580, y_off)
        n.set_editor_property("texture", tex)
        stype = (
            "SAMPLERTYPE_NORMAL"
            if tex.compression_settings == ue.TextureCompressionSettings.TC_NORMALMAP
            else ("SAMPLERTYPE_COLOR" if tex.srgb else "SAMPLERTYPE_LINEAR_COLOR")
        )
        n.set_editor_property("sampler_type", getattr(ue.MaterialSamplerType, stype))
        uv_src = custom_uv if custom_uv is not None else uv_node
        if uv_src is not None:
            lib.connect_material_expressions(uv_src, "", n, "UVs")
        return n

    # BaseColor 链：贴图或常量 -> 可选 tint 叠乘 -> 可选 VertexColor 叠乘
    if diffuse is not None:
        base_node = sample(diffuse, y_off=-200)
        base_out = "RGB"
        if tint is not None:
            mul_t = lib.create_material_expression(mat, ue.MaterialExpressionMultiply, -320, -180)
            lib.connect_material_expressions(base_node, base_out, mul_t, "A")
            lib.connect_material_expressions(const_val(tint, -560, -340), "", mul_t, "B")
            base_node, base_out = mul_t, ""
    else:
        base_node = const_val(color, -420, -180)
        base_out = ""

    if use_vertex_color:
        vc = lib.create_material_expression(mat, ue.MaterialExpressionVertexColor, -420, -360)
        mul_vc = lib.create_material_expression(mat, ue.MaterialExpressionMultiply, -140, -180)
        ok_a = lib.connect_material_expressions(base_node, base_out, mul_vc, "A")
        # UE5 MaterialExpressionVertexColor 的 RGB 主输出引脚名为 ""（而非 "RGB"）
        ok_b = lib.connect_material_expressions(vc, "", mul_vc, "B")
        if not (ok_a and ok_b):
            raise RuntimeError(f"VertexColor 连线失败: {name} (ok_a={ok_a}, ok_b={ok_b})")
        lib.connect_material_property(mul_vc, "", mp.MP_BASE_COLOR)
    else:
        lib.connect_material_property(base_node, base_out, mp.MP_BASE_COLOR)

    if normal is not None:
        n_uv = None
        if drift is not None:
            panner = lib.create_material_expression(mat, ue.MaterialExpressionPanner, -820, 80)
            set_props(panner, speed_x=float(drift[0]), speed_y=float(drift[1]))
            if uv_node is not None:
                lib.connect_material_expressions(uv_node, "", panner, "Coordinate")
            n_uv = panner
        n_node = sample(normal, y_off=80, custom_uv=n_uv)
        lib.connect_material_property(n_node, "RGB", mp.MP_NORMAL)

    if roughness_override is not None:
        lib.connect_material_property(const_val(roughness_override, -260, 260), "", mp.MP_ROUGHNESS)
    elif rough is not None:
        r_node = sample(rough, y_off=260)
        lib.connect_material_property(r_node, "R", mp.MP_ROUGHNESS)
    else:
        lib.connect_material_property(const_val(roughness, -260, 260), "", mp.MP_ROUGHNESS)

    lib.connect_material_property(const_val(metallic, -260, 380), "", mp.MP_METALLIC)

    if leaf_sss is not None:
        lib.connect_material_property(const_val(leaf_sss, -260, 480), "", mp.MP_SUBSURFACE_COLOR)

    if emissive is not None:
        lib.connect_material_property(const_val(emissive, -260, 580), "", mp.MP_EMISSIVE_COLOR)

    lib.recompile_material(mat)
    return mat


def build_map_materials(theme: MapVisualTheme, mat_dir: str, tex: dict[str, Any]) -> dict[str, Any]:
    """为单张地图生成全套专属 PBR + Nanite + Two-Sided Foliage SSS 材质库。"""
    p = theme.map_name
    mats: dict[str, Any] = {}

    # 路面与设施
    mats["asphalt"] = build_pbr_material(
        mat_dir,
        f"M_{p}_Asphalt",
        theme.asphalt_tint,
        0.78,
        diffuse=tex.get("asphalt_diff"),
        normal=tex.get("asphalt_nor"),
        rough=tex.get("asphalt_rough"),
        tint=theme.asphalt_tint,
        roughness_override=theme.asphalt_roughness_override,
        use_vertex_color=True,
    )
    mats["white"] = build_pbr_material(mat_dir, f"M_{p}_PaintWhite", theme.paint_white, 0.72, use_vertex_color=True)
    mats["yellow"] = build_pbr_material(mat_dir, f"M_{p}_PaintYellow", theme.paint_yellow, 0.72, use_vertex_color=True)
    mats["black"] = build_pbr_material(mat_dir, f"M_{p}_PaintBlack", (0.028, 0.030, 0.034), 0.78, use_vertex_color=True)
    mats["curb"] = build_pbr_material(
        mat_dir,
        f"M_{p}_Curb",
        theme.curb_tint,
        0.84,
        diffuse=tex.get("curb_diff"),
        normal=tex.get("curb_nor"),
        rough=tex.get("curb_rough"),
        tint=theme.curb_tint,
        use_vertex_color=True,
    )
    mats["guardrail"] = build_pbr_material(
        mat_dir,
        f"M_{p}_Guardrail",
        theme.guardrail_tint,
        theme.guardrail_roughness,
        metallic=theme.guardrail_metallic,
        diffuse=tex.get("guardrail_diff"),
        normal=tex.get("guardrail_nor"),
        rough=tex.get("guardrail_rough"),
        tint=theme.guardrail_tint,
        two_sided=True,
        use_vertex_color=True,
    )

    # 地形与水体/云海（全部支持 VertexColor，完美呈现托斯卡纳薰衣草+麦田、赤壁、红白路肩与灯塔！）
    mats["meadow"] = build_pbr_material(
        mat_dir,
        f"M_{p}_Meadow",
        theme.meadow_tint,
        0.90,
        diffuse=tex.get("meadow_diff"),
        normal=tex.get("meadow_nor"),
        rough=tex.get("meadow_rough"),
        tint=theme.meadow_tint,
        use_vertex_color=True,
    )
    mats["gravel"] = build_pbr_material(
        mat_dir,
        f"M_{p}_Gravel",
        theme.gravel_tint,
        0.92,
        diffuse=tex.get("gravel_diff"),
        normal=tex.get("gravel_nor"),
        tint=theme.gravel_tint,
        use_vertex_color=True,
    )
    mats["cliff"] = build_pbr_material(
        mat_dir,
        f"M_{p}_Cliff",
        theme.cliff_tint,
        theme.cliff_roughness,
        diffuse=tex.get("rock_diff"),
        normal=tex.get("rock_nor"),
        rough=tex.get("rock_rough"),
        tint=theme.cliff_tint,
        roughness_override=theme.cliff_roughness if theme.cliff_roughness < 0.80 else None,
        use_vertex_color=True,
    )
    # 远山使用可无缝平铺的 rock_nor（严禁使用仅用于 HeroMountain 1x1 烘焙的非平铺 mountain_nor，避免格纹伪影！）
    mats["mountain"] = build_pbr_material(
        mat_dir,
        f"M_{p}_Mountain",
        theme.mountain_rock_tint,
        0.92,
        diffuse=tex.get("cliff_diff") or tex.get("rock_diff"),
        normal=tex.get("rock_nor"),
        tint=theme.mountain_rock_tint,
        nanite=True,
        use_vertex_color=True,
    )
    mats["ocean"] = build_pbr_material(
        mat_dir,
        f"M_{p}_Ocean",
        theme.water_color,
        theme.water_roughness,
        metallic=0.04,
        normal=tex.get("water_nor"),
        drift=theme.water_drift,
        uv_tile=4.0,
        use_vertex_color=True,
    )
    mats["stream"] = build_pbr_material(
        mat_dir,
        f"M_{p}_Stream",
        theme.stream_color,
        theme.stream_roughness,
        metallic=0.03,
        normal=tex.get("water_nor"),
        drift=(theme.water_drift[0] * 1.8, theme.water_drift[1] * 1.5),
        uv_tile=3.0,
        use_vertex_color=True,
    )
    mats["cloud_sea"] = build_pbr_material(
        mat_dir,
        f"M_{p}_CloudSea",
        theme.cloud_sea_color,
        0.96,
        normal=tex.get("water_nor"),
        drift=(0.005, -0.003),
        uv_tile=1.5,
        emissive=theme.cloud_sea_emissive,
        two_sided=True,
        use_vertex_color=True,
    )

    # 地标 Props 材质
    mats["prop_wall"] = build_pbr_material(
        mat_dir,
        f"M_{p}_PropWall",
        theme.prop_wall_tint,
        0.84,
        diffuse=tex.get("curb_diff"),
        normal=tex.get("curb_nor"),
        tint=theme.prop_wall_tint,
        use_vertex_color=True,
    )
    mats["prop_roof"] = build_pbr_material(
        mat_dir,
        f"M_{p}_PropRoof",
        theme.prop_roof_tint,
        0.72,
        metallic=0.08,
        diffuse=tex.get("rock_diff"),
        normal=tex.get("rock_nor"),
        tint=theme.prop_roof_tint,
        use_vertex_color=True,
    )
    mats["prop_cypress"] = build_pbr_material(
        mat_dir,
        f"M_{p}_PropCypress",
        theme.prop_cypress_tint,
        0.76,
        diffuse=tex.get("meadow_diff"),
        normal=tex.get("meadow_nor"),
        tint=theme.prop_cypress_tint,
        use_vertex_color=True,
    )
    mats["prop_lantern"] = build_pbr_material(
        mat_dir,
        f"M_{p}_PropLantern",
        (0.98, 0.90, 0.65),
        0.18,
        metallic=0.10,
        emissive=theme.prop_lantern_emissive,
        use_vertex_color=True,
    )
    mats["prop_metal"] = build_pbr_material(
        mat_dir,
        f"M_{p}_PropMetal",
        (0.68, 0.72, 0.76),
        0.38,
        metallic=0.72,
        use_vertex_color=True,
    )
    mats["prop_vc"] = build_pbr_material(
        mat_dir,
        f"M_{p}_PropVertexColor",
        (0.96, 0.96, 0.96),
        0.74,
        two_sided=True,
        use_vertex_color=True,
    )

    # Nanite HISM 巨岩与树干
    mats["rock_nanite"] = build_pbr_material(
        mat_dir,
        f"M_{p}_HeroRock",
        theme.boulder_tint,
        theme.boulder_roughness,
        diffuse=tex.get("rock_diff"),
        normal=tex.get("rock_nor"),
        rough=tex.get("rock_rough"),
        tint=theme.boulder_tint,
        roughness_override=theme.boulder_roughness if theme.boulder_roughness < 0.80 else None,
        instanced=True,
        nanite=True,
    )
    mats["oak_bark"] = build_pbr_material(
        mat_dir,
        f"M_{p}_OakBark",
        theme.bark_tint,
        0.92,
        diffuse=tex.get("oak_bark_diff"),
        normal=tex.get("oak_bark_nor"),
        rough=tex.get("oak_bark_rough"),
        tint=theme.bark_tint,
        instanced=True,
        nanite=True,
    )

    # 多变体 Nanite + Two-Sided Foliage SSS 树冠
    oak_variant_mats: dict[str, dict[str, Any]] = {}
    for var in theme.oak_variants:
        vk = var.key
        oak_variant_mats[vk] = {
            "bark": mats["oak_bark"],
            "leaf0": build_pbr_material(
                mat_dir, f"M_{p}_OakLeaf0_{vk}", var.leaf0, var.roughness + 0.04,
                instanced=True, nanite=True, leaf_sss=var.sss0,
            ),
            "leaf1": build_pbr_material(
                mat_dir, f"M_{p}_OakLeaf1_{vk}", var.leaf1, var.roughness,
                instanced=True, nanite=True, leaf_sss=var.sss1,
            ),
            "leaf2": build_pbr_material(
                mat_dir, f"M_{p}_OakLeaf2_{vk}", var.leaf2, max(0.48, var.roughness - 0.04),
                instanced=True, nanite=True, leaf_sss=var.sss2,
            ),
        }
    mats["oak_variants"] = oak_variant_mats

    # 灌木、草甸与野花
    mats["shrub_bark"] = build_pbr_material(
        mat_dir, f"M_{p}_ShrubBark", theme.shrub_bark, 0.92, instanced=True, nanite=True,
    )
    mats["shrub_leaf"] = build_pbr_material(
        mat_dir, f"M_{p}_ShrubLeaf", theme.shrub_leaf, 0.64,
        instanced=True, nanite=True, leaf_sss=theme.shrub_sss,
    )
    if theme.shrub_alt_leaf is not None:
        mats["shrub_alt_leaf"] = build_pbr_material(
            mat_dir, f"M_{p}_ShrubLeafAlt", theme.shrub_alt_leaf, 0.64,
            instanced=True, nanite=True, leaf_sss=theme.shrub_alt_sss or theme.shrub_sss,
        )

    mats["grass_fescue"] = build_pbr_material(
        mat_dir, f"M_{p}_GrassFescue", theme.grass_fescue, 0.76,
        instanced=True, leaf_sss=theme.grass_fescue_sss,
    )
    mats["grass_rye"] = build_pbr_material(
        mat_dir, f"M_{p}_GrassRye", theme.grass_rye, 0.72,
        instanced=True, leaf_sss=theme.grass_rye_sss,
    )
    mats["wildflower"] = build_pbr_material(
        mat_dir, f"M_{p}_Wildflower", theme.wildflower, 0.68,
        instanced=True, leaf_sss=theme.wildflower_sss,
    )
    if theme.wildflower_alt is not None:
        mats["wildflower_alt"] = build_pbr_material(
            mat_dir, f"M_{p}_WildflowerAlt", theme.wildflower_alt, 0.68,
            instanced=True, leaf_sss=theme.wildflower_alt_sss or theme.wildflower_sss,
        )

    return mats


def match_slot_material(slot_name: str, mats: dict[str, Any], default_mat):
    """根据材质槽名称智能匹配对应地图专属 PBR 材质，绝不遗漏产生灰白棋盘格。"""
    low = slot_name.lower().strip()
    rules = (
        ("asphalt", "asphalt"),
        ("road", "asphalt"),
        ("stripe_white", "white"),
        ("white", "white"),
        ("stripe_yellow", "yellow"),
        ("yellow", "yellow"),
        ("black", "black"),
        ("checker", "black"),
        ("curb", "curb"),
        ("kerb", "curb"),
        ("shoulder", "curb"),
        ("guardrail", "guardrail"),
        ("rail", "guardrail"),
        ("cloud_sea", "cloud_sea"),
        ("cloud", "cloud_sea"),
        ("creek_bridge", "prop_wall"),
        ("stream", "stream"),
        ("creek", "stream"),
        ("river", "stream"),
        ("ocean", "ocean"),
        ("water", "ocean"),
        ("sea", "ocean"),
        ("canyon", "meadow"),
        ("meadow", "meadow"),
        ("field", "meadow"),
        ("grass", "meadow"),
        ("gravel", "gravel"),
        ("verge", "gravel"),
        ("sand", "gravel"),
        ("mountain", "mountain"),
        ("peak", "mountain"),
        ("cliff", "cliff"),
        ("slope", "cliff"),
        ("rock", "cliff"),
        ("lantern", "prop_lantern"),
        ("beacon", "prop_lantern"),
        ("finale_lights", "prop_lantern"),
        ("chevron_glow", "prop_lantern"),
        ("reflector", "prop_lantern"),
        ("gantry_accent", "prop_lantern"),
        ("amber", "prop_lantern"),
        ("glow", "prop_lantern"),
        ("gantry_steel", "prop_metal"),
        ("finale_gantry", "prop_metal"),
        ("roof", "prop_roof"),
        ("terracotta", "prop_roof"),
        ("cypress_foliage", "prop_cypress"),
        ("foliage", "prop_cypress"),
        ("cypress_trunk", "prop_vc"),
        ("start_grid", "prop_vc"),
        ("chevron", "prop_vc"),
        ("delineator", "prop_vc"),
        ("corner_posts", "prop_vc"),
        ("gantry_sign", "prop_vc"),
        ("lighthouse", "prop_wall"),
        ("terrace", "prop_wall"),
        ("tower", "prop_wall"),
        ("villa_wall", "prop_wall"),
        ("stone_wall", "prop_wall"),
        ("retaining_wall", "prop_wall"),
        ("creek_bridge", "prop_wall"),
        ("wall", "prop_wall"),
        ("bridge", "prop_wall"),
        ("hay", "meadow"),
    )
    for key, mat_key in rules:
        if key in low and mat_key in mats:
            return mats[mat_key]
    return default_mat


def assign_mesh_materials(mesh_asset, mats: dict[str, Any], default_mat) -> list[str]:
    assigned = []
    for idx, slot in enumerate(mesh_asset.get_editor_property("static_materials")):
        sname = str(slot.material_slot_name)
        mat = match_slot_material(sname, mats, default_mat)
        mesh_asset.set_material(idx, mat)
        assigned.append(f"{sname}->{mat.get_name()}")
    return assigned


def apply_component_materials_by_slot(comp, mesh_asset, slot_map: dict[str, Any]) -> None:
    """在组件级覆写材质（绝不修改 /Game/CoastSprint/ 共享 StaticMesh 资产本身！）。"""
    slots = mesh_asset.get_editor_property("static_materials")
    for idx, slot in enumerate(slots):
        sname = str(slot.material_slot_name).lower()
        for key, mat in slot_map.items():
            if key in sname:
                comp.set_material(idx, mat)
                break


# ---------------------------------------------------------------------------
# 关卡 Actor 生成与校验
# ---------------------------------------------------------------------------


def spawn_actor(actor_class, label: str, location=None, rotation=None, tag: str | None = None):
    act = ACTORS.spawn_actor_from_class(actor_class, location or ue.Vector(), rotation or ue.Rotator())
    act.set_actor_label(label)
    tags = [GENERATED_TAG] + ([tag] if tag else [])
    act.set_editor_property("tags", tags)
    return act


def spawn_hism_group(
    label: str,
    mesh_asset,
    items: list[dict],
    cull: tuple[int, int],
    *,
    cast_shadow: bool,
    slot_materials: dict[str, Any] | None = None,
    single_material=None,
    movable: bool = False,
    attach_to=None,
    created_actors: list | None = None,
) -> int:
    if not items or mesh_asset is None:
        return 0
    inst_cls = ue.load_class(None, "/Script/CoastalCareerUE.CareerInstances")
    actor = spawn_actor(inst_cls, label, tag="Foliage")
    comp = actor.get_editor_property("instances")
    if movable:
        comp.set_mobility(ue.ComponentMobility.MOVABLE)
    comp.set_static_mesh(mesh_asset)
    comp.set_cull_distances(int(cull[0]), int(cull[1]))
    if not cast_shadow:
        set_props(comp, cast_shadow=False, affect_distance_field_lighting=False)

    if slot_materials is not None:
        apply_component_materials_by_slot(comp, mesh_asset, slot_materials)
    elif single_material is not None:
        comp.set_material(0, single_material)

    for item in items:
        loc = item["location"]
        sc = float(item.get("scale", 1.0))
        st = float(item.get("stretch", 1.0))
        tf = ue.Transform(
            location=ue.Vector(float(loc[0]), float(loc[1]), float(loc[2])),
            rotation=ue.Rotator(
                pitch=float(item.get("pitch", 0.0)),
                yaw=float(item.get("yaw", 0.0)),
                roll=float(item.get("roll", 0.0)),
            ),
            scale=ue.Vector(sc, sc * st, sc),
        )
        comp.add_instance(tf)

    if attach_to is not None:
        actor.attach_to_actor(
            attach_to,
            ue.Name(),
            ue.AttachmentRule.KEEP_RELATIVE,
            ue.AttachmentRule.KEEP_RELATIVE,
            ue.AttachmentRule.KEEP_RELATIVE,
            False,
        )
    if created_actors is not None:
        created_actors.append(actor)

    ue.log(f"  [HISM] {label}: {len(items)} instances")
    return len(items)


def _mix64(value: int) -> int:
    """与 src/highway_segments.py::_mix 逐位一致的 64 位整数混合器。"""
    mask = (1 << 64) - 1
    value &= mask
    value ^= value >> 30
    value = (value * 0xBF58476D1CE4E5B9) & mask
    value ^= value >> 27
    value = (value * 0x94D049BB133111EB) & mask
    return (value ^ (value >> 31)) & mask


def amber_tile_key_for_cell(cell_index: int, seed: int = 23) -> str:
    bits = _mix64(seed ^ _mix64(cell_index))
    side = "L" if (bits & 1) else "R"
    hill = "D" if (bits & 2) else "U"
    return f"AmberTile_{side}{hill}"


def spawn_tile_foliage_hisims(
    placements: dict[str, Any],
    theme: MapVisualTheme,
    mats: dict[str, Any],
    *,
    prefix: str = "",
    movable: bool = False,
    attach_to=None,
    created_actors: list | None = None,
) -> tuple[int, int]:
    """生成单个世界或单个瓦片内的全部植被与巨岩 HISM（支持 Movable + AttachToActor）。"""
    total_hism = 0
    hism_actors = 0
    pfx = f"{prefix}_" if prefix else ""

    # 1) HeroOak（多变体 Nanite SSS）
    oak_mesh = load_shared_mesh("HeroOak")
    oak_items = list(placements.get("HeroOak", []))
    for pkey, pvals in placements.items():
        if pkey.startswith("HeroOak_") and isinstance(pvals, list):
            suffix = pkey[len("HeroOak_") :]
            for it in pvals:
                it_copy = dict(it)
                it_copy.setdefault("variant", suffix)
                oak_items.append(it_copy)

    if oak_items and oak_mesh is not None:
        vkeys = [v.key for v in theme.oak_variants]
        buckets: dict[str, list[dict]] = {k: [] for k in vkeys}
        for idx, it in enumerate(oak_items):
            bk = _variant_bucket_for_item(it, idx, vkeys)
            buckets[bk].append(it)
        for vk, grp in buckets.items():
            if not grp:
                continue
            total_hism += spawn_hism_group(
                f"{pfx}Forest_HeroOak_{vk}",
                oak_mesh,
                grp,
                (45000, 58000),
                cast_shadow=True,
                slot_materials=mats["oak_variants"][vk],
                movable=movable,
                attach_to=attach_to,
                created_actors=created_actors,
            )
            hism_actors += 1

    # 2) HeroBoulderCliff & HeroBoulderAng
    b_cliff = load_shared_mesh("HeroBoulderCliff")
    if b_cliff is not None and placements.get("HeroBoulderCliff"):
        total_hism += spawn_hism_group(
            f"{pfx}Rocks_CliffBoulders",
            b_cliff,
            placements["HeroBoulderCliff"],
            (36000, 50000),
            cast_shadow=True,
            single_material=mats["rock_nanite"],
            movable=movable,
            attach_to=attach_to,
            created_actors=created_actors,
        )
        hism_actors += 1

    b_ang = load_shared_mesh("HeroBoulderAng")
    if b_ang is not None and placements.get("HeroBoulderAng"):
        total_hism += spawn_hism_group(
            f"{pfx}Rocks_AngularOutcrops",
            b_ang,
            placements["HeroBoulderAng"],
            (22000, 30000),
            cast_shadow=False,
            single_material=mats["rock_nanite"],
            movable=movable,
            attach_to=attach_to,
            created_actors=created_actors,
        )
        hism_actors += 1

    # 3) HeroShrubA & HeroShrubB
    for sname in ("HeroShrubA", "HeroShrubB"):
        s_mesh = load_shared_mesh(sname)
        s_items = placements.get(sname, [])
        if s_mesh is None or not s_items:
            continue
        if "shrub_alt_leaf" in mats:
            grp_a, grp_b = [], []
            for i, it in enumerate(s_items):
                v = str(it.get("variant", "")).lower()
                if any(k in v for k in ("olive", "gold", "sunflower", "green")):
                    grp_b.append(it)
                elif any(k in v for k in ("lavender", "red", "crimson", "orange")):
                    grp_a.append(it)
                elif i % 2 == 0:
                    grp_a.append(it)
                else:
                    grp_b.append(it)
            if grp_a:
                total_hism += spawn_hism_group(
                    f"{pfx}Ecotone_{sname}_Primary",
                    s_mesh,
                    grp_a,
                    (14000, 21000),
                    cast_shadow=False,
                    slot_materials={"bark": mats["shrub_bark"], "leaf": mats["shrub_leaf"]},
                    movable=movable,
                    attach_to=attach_to,
                    created_actors=created_actors,
                )
                hism_actors += 1
            if grp_b:
                total_hism += spawn_hism_group(
                    f"{pfx}Ecotone_{sname}_Alt",
                    s_mesh,
                    grp_b,
                    (14000, 21000),
                    cast_shadow=False,
                    slot_materials={"bark": mats["shrub_bark"], "leaf": mats["shrub_alt_leaf"]},
                    movable=movable,
                    attach_to=attach_to,
                    created_actors=created_actors,
                )
                hism_actors += 1
        else:
            total_hism += spawn_hism_group(
                f"{pfx}Ecotone_{sname}",
                s_mesh,
                s_items,
                (14000, 21000),
                cast_shadow=False,
                slot_materials={"bark": mats["shrub_bark"], "leaf": mats["shrub_leaf"]},
                movable=movable,
                attach_to=attach_to,
                created_actors=created_actors,
            )
            hism_actors += 1

    # 4) Grass & Wildflower
    for gname, mat_key in (("HeroGrassFescue", "grass_fescue"), ("HeroGrassRye", "grass_rye")):
        g_mesh = load_shared_mesh(gname)
        g_items = placements.get(gname, [])
        if g_mesh is not None and g_items:
            total_hism += spawn_hism_group(
                f"{pfx}Meadow_{gname}",
                g_mesh,
                g_items,
                (5500, 8500),
                cast_shadow=False,
                single_material=mats[mat_key],
                movable=movable,
                attach_to=attach_to,
                created_actors=created_actors,
            )
            hism_actors += 1

    wf_mesh = load_shared_mesh("HeroWildflower")
    wf_items = placements.get("HeroWildflower", [])
    if wf_mesh is not None and wf_items:
        if "wildflower_alt" in mats:
            wf_a, wf_b = [], []
            for i, it in enumerate(wf_items):
                v = str(it.get("variant", "")).lower()
                if any(k in v for k in ("sunflower", "gold", "yellow")):
                    wf_b.append(it)
                elif any(k in v for k in ("lavender", "purple")):
                    wf_a.append(it)
                elif i % 3 != 2:
                    wf_a.append(it)
                else:
                    wf_b.append(it)
            if wf_a:
                total_hism += spawn_hism_group(
                    f"{pfx}Meadow_HeroWildflower_Primary",
                    wf_mesh,
                    wf_a,
                    (6500, 10000),
                    cast_shadow=False,
                    single_material=mats["wildflower"],
                    movable=movable,
                    attach_to=attach_to,
                    created_actors=created_actors,
                )
                hism_actors += 1
            if wf_b:
                total_hism += spawn_hism_group(
                    f"{pfx}Meadow_HeroWildflower_Alt",
                    wf_mesh,
                    wf_b,
                    (6500, 10000),
                    cast_shadow=False,
                    single_material=mats["wildflower_alt"],
                    movable=movable,
                    attach_to=attach_to,
                    created_actors=created_actors,
                )
                hism_actors += 1
        else:
            total_hism += spawn_hism_group(
                f"{pfx}Meadow_HeroWildflower",
                wf_mesh,
                wf_items,
                (5500, 8500),
                cast_shadow=False,
                single_material=mats["wildflower"],
                movable=movable,
                attach_to=attach_to,
                created_actors=created_actors,
            )
            hism_actors += 1

    return total_hism, hism_actors


def _variant_bucket_for_item(item: dict, idx: int, variant_keys: list[str]) -> str:
    """根据 placements 条目的 variant 字段（或稳定哈希轮转）分配材质变体。"""
    raw = str(item.get("variant") or item.get("color_variant") or item.get("style") or "").lower()
    if raw:
        for vk in variant_keys:
            vlow = vk.lower()
            if vlow in raw or raw in vlow:
                return vk
        if any(k in raw for k in ("red", "crimson", "maple")):
            for vk in variant_keys:
                if "crimson" in vk.lower() or "red" in vk.lower():
                    return vk
        if any(k in raw for k in ("orange", "rust", "russet", "persimmon")):
            for vk in variant_keys:
                if "orange" in vk.lower() or "russet" in vk.lower():
                    return vk
        if any(k in raw for k in ("gold", "yellow", "amber", "birch")):
            for vk in variant_keys:
                if "gold" in vk.lower() or "amber" in vk.lower():
                    return vk
        if any(k in raw for k in ("bronze", "olive", "green")):
            for vk in variant_keys:
                if "bronze" in vk.lower() or "olive" in vk.lower():
                    return vk
    return variant_keys[idx % len(variant_keys)]


def resolve_start_pose(map_name: str, map_import_dir: Path) -> tuple[ue.Vector, float]:
    """优先读取 map_meta.json，其次读取 Content/Data/splines/<MapName>.csv 的起跑点 UE 厘米坐标。"""
    meta_path = map_import_dir / "map_meta.json"
    if meta_path.is_file():
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        for key in ("start_ue_cm", "start_location_cm", "spawn_ue_cm", "start_ue", "spawn_ue"):
            val = meta.get(key)
            if isinstance(val, (list, tuple)) and len(val) >= 3:
                yaw = float(
                    meta.get(
                        "start_yaw_ue",
                        meta.get("start_yaw_deg", meta.get("spawn_yaw_deg", meta.get("start_yaw", 0.0))),
                    )
                )
                return ue.Vector(float(val[0]), float(val[1]), float(val[2])), yaw
        if isinstance(meta.get("start"), dict):
            st = meta["start"]
            if all(k in st for k in ("x_cm", "y_cm", "z_cm")):
                return (
                    ue.Vector(float(st["x_cm"]), float(st["y_cm"]), float(st["z_cm"])),
                    float(st.get("yaw_deg", 0.0)),
                )

    spline_csv = SPLINES_DIR / f"{map_name}.csv"
    if spline_csv.is_file():
        with spline_csv.open("r", encoding="utf-8") as fh:
            rows = list(csv.DictReader(fh))
        if rows:
            # 寻找 s >= 8.0 m 的起点（对齐 GameMode 默认起点），否则取首行
            chosen = rows[0]
            for row in rows:
                s_val = float(row.get("s_m", row.get("s", 0.0)))
                if s_val >= 8.0:
                    chosen = row
                    break
            x_cm = float(chosen.get("x_cm", chosen.get("x", 0.0)))
            y_cm = float(chosen.get("y_cm", chosen.get("y", 0.0)))
            z_cm = float(chosen.get("z_cm", chosen.get("z", 0.0)))
            yaw = float(chosen.get("yaw_deg", chosen.get("yaw", 0.0)))
            return ue.Vector(x_cm, y_cm, z_cm), yaw

    return ue.Vector(800.0, 0.0, 4.0), 0.0


def configure_world_settings() -> None:
    world = UNREAL_EDITOR.get_editor_world()
    if world is None:
        return
    ws = world.get_world_settings()
    gm_cls = ue.load_class(None, "/Script/CoastalCareerUE.CareerBridgeGameMode")
    if ws is not None and gm_cls is not None:
        ws.set_editor_property("default_game_mode", gm_cls)
        ue.log(f"  [WorldSettings] DefaultGameMode = {gm_cls.get_name()}")


def spawn_lighting_and_atmosphere(theme: MapVisualTheme, start_loc: ue.Vector) -> None:
    p = theme.map_name

    # 1. DirectionalLight（太阳）
    sun = spawn_actor(
        ue.DirectionalLight,
        f"{p}_Sun",
        rotation=ue.Rotator(pitch=theme.sun_pitch, yaw=theme.sun_yaw, roll=0.0),
    )
    sun_c = sun.get_component_by_class(ue.DirectionalLightComponent)
    sun_c.set_mobility(ue.ComponentMobility.MOVABLE)
    set_props(
        sun_c,
        intensity=float(theme.sun_intensity),
        light_color=srgb_color(theme.sun_color_rgb8),
        atmosphere_sun_light=True,
        use_temperature=True,
        temperature=float(theme.sun_temperature),
        atmosphere_sun_disk_color_scale=lin_color(theme.sun_disk_color_scale),
        dynamic_shadow_distance_movable_light=18000.0,
        dynamic_shadow_cascades=3,
        cascade_distribution_exponent=3.0,
        cascade_transition_fraction=0.15,
        shadow_bias=0.45,
        shadow_slope_bias=0.60,
        use_inset_shadows_for_movable_objects=True,
    )

    # 2. SkyAtmosphere（物理大气散射）
    sky_atmo = spawn_actor(ue.SkyAtmosphere, f"{p}_SkyAtmosphere")
    atmo_c = sky_atmo.get_component_by_class(ue.SkyAtmosphereComponent)
    if atmo_c is not None:
        set_props(
            atmo_c,
            rayleigh_scattering=lin_color(theme.rayleigh_scattering),
            rayleigh_scattering_scale=float(theme.rayleigh_scale),
            mie_scattering=lin_color(theme.mie_scattering),
            mie_scattering_scale=float(theme.mie_scale),
            mie_absorption_scale=float(theme.mie_absorption_scale),
            mie_anisotropy=float(theme.mie_anisotropy),
            other_absorption_scale=float(theme.other_absorption_scale),
            sky_luminance_factor=lin_color(theme.sky_luminance_factor),
            ground_albedo=srgb_color(theme.ground_albedo_rgb8),
        )

    # 3. SkyLight（天光环境反射与阴影填充）
    skylight = spawn_actor(ue.SkyLight, f"{p}_SkyFill")
    sky_c = skylight.get_component_by_class(ue.SkyLightComponent)
    sky_c.set_mobility(ue.ComponentMobility.MOVABLE)
    set_props(
        sky_c,
        real_time_capture=False,
        intensity=float(theme.skylight_intensity),
        light_color=srgb_color(theme.skylight_color_rgb8),
        lower_hemisphere_is_black=bool(theme.lower_hemisphere_black),
        lower_hemisphere_color=lin_color(theme.lower_hemisphere_color),
    )

    # 4. ExponentialHeightFog（空气透视与谷底高度雾）
    fog_loc = ue.Vector(start_loc.x, start_loc.y, start_loc.z + theme.fog_z_cm)
    fog = spawn_actor(ue.ExponentialHeightFog, f"{p}_HeightFog", location=fog_loc)
    fog_c = fog.get_component_by_class(ue.ExponentialHeightFogComponent)
    set_props(
        fog_c,
        fog_density=float(theme.fog_density),
        fog_height_falloff=float(theme.fog_height_falloff),
        start_distance=float(theme.fog_start_distance),
        fog_max_opacity=float(theme.fog_max_opacity),
        fog_inscattering_luminance=lin_color(theme.fog_inscattering_color),
        directional_inscattering_luminance=lin_color(theme.fog_dir_inscattering_color),
        directional_inscattering_exponent=float(theme.fog_dir_exponent),
        directional_inscattering_start_distance=float(max(6000.0, theme.fog_start_distance * 0.6)),
    )

    # 5. VolumetricCloud（UE 5.8 物理体积云）
    cloud = spawn_actor(ue.VolumetricCloud, f"{p}_VolumetricClouds")
    cloud_mat = ue.load_asset("/Engine/EngineSky/VolumetricClouds/m_SimpleVolumetricCloud_Inst")
    cloud_c = cloud.get_component_by_class(ue.VolumetricCloudComponent)
    if cloud_c is not None and cloud_mat is not None:
        set_props(
            cloud_c,
            material=cloud_mat,
            layer_bottom_altitude=float(theme.cloud_bottom_km),
            layer_height=float(theme.cloud_height_km),
            tracing_max_distance=float(theme.cloud_tracing_km),
            view_sample_count_scale=float(theme.cloud_view_sample_scale),
            shadow_view_sample_count_scale=float(theme.cloud_shadow_sample_scale),
            ground_albedo=srgb_color(theme.ground_albedo_rgb8),
        )


def discover_world_mesh_files(map_import_dir: Path) -> list[tuple[str, Path]]:
    """扫描 Import/Maps/<MapName>/ 下的静态世界网格（兼容 .fbx / .glb / .obj，按 stem 去重优先级 fbx > glb > obj）。"""
    priority = {".fbx": 0, ".glb": 1, ".obj": 2}
    found: dict[str, tuple[int, Path]] = {}
    for item in sorted(map_import_dir.iterdir()):
        if not item.is_file():
            continue
        ext = item.suffix.lower()
        if ext not in priority:
            continue
        stem = item.stem
        rank = priority[ext]
        if stem not in found or rank < found[stem][0]:
            found[stem] = (rank, item)
    return [(stem, pair[1]) for stem, pair in sorted(found.items())]


def build_endless_tile_map(theme: MapVisualTheme) -> dict[str, Any]:
    """将 ExpresswayMorning / ExpresswayAmber 建造为真正永无止境的 Movable 1 km 滑窗瓦片池关卡。"""
    map_name = theme.map_name
    is_amber = map_name == "ExpresswayAmber"
    tile_specs = (
        [
            ("AmberTile_LU", "EndlessTile_Amber_LU", 4),
            ("AmberTile_LD", "EndlessTile_Amber_LD", 4),
            ("AmberTile_RU", "EndlessTile_Amber_RU", 4),
            ("AmberTile_RD", "EndlessTile_Amber_RD", 4),
        ]
        if is_amber
        else [("MorningTile", "EndlessTile_Morning", 4)]
    )
    for tile_name, _, _ in tile_specs:
        if not (ENDLESS_TILES_DIR / tile_name).is_dir():
            raise FileNotFoundError(f"未找到无限瓦片导出目录: {ENDLESS_TILES_DIR / tile_name}")

    map_import_dir = IMPORT_MAPS_DIR / map_name
    map_root = f"{MAPS_CONTENT_ROOT}/{map_name}"
    map_asset_path = f"{map_root}/{map_name}"
    mesh_ue_dir = f"{map_root}/Meshes"
    mat_ue_dir = f"{map_root}/Materials"
    tex_ue_dir = f"{map_root}/Textures"

    ue.log(f"\n=====================================================================")
    ue.log(f"Building UE 5.8 ENDLESS TILE Level: {map_asset_path} ({theme.display_title})")
    ue.log(f"=====================================================================")

    if ASSETS.does_asset_exist(map_asset_path):
        if not LEVELS.load_level(map_asset_path):
            raise RuntimeError(f"无法打开关卡 {map_asset_path}")
        for actor in list(ACTORS.get_all_level_actors()):
            if actor.actor_has_tag(GENERATED_TAG):
                ACTORS.destroy_actor(actor)
    else:
        if not LEVELS.new_level(map_asset_path):
            raise RuntimeError(f"无法创建关卡 {map_asset_path}")

    configure_world_settings()

    # 优先复用本图目录贴图（缺失回退首块瓦片目录或共享贴图）
    tex_base_dir = map_import_dir if (map_import_dir / "textures").is_dir() else (ENDLESS_TILES_DIR / tile_specs[0][0])
    textures = resolve_map_textures(tex_base_dir, tex_ue_dir)
    mats = build_map_materials(theme, mat_ue_dir, textures)

    advance_m = 1000.0
    imported_meshes = 0
    total_hism = 0
    hism_actors = 0
    # tile_name -> list of (root_actor, attached_children)
    pools: dict[str, list[tuple[Any, list[Any]]]] = {}

    for tile_name, pool_tag, pool_count in tile_specs:
        tdir = ENDLESS_TILES_DIR / tile_name
        meta_file = tdir / "tile_meta.json"
        if meta_file.is_file():
            tmeta = json.loads(meta_file.read_text(encoding="utf-8"))
            if "advance_m" in tmeta:
                advance_m = float(tmeta["advance_m"])

        mesh_files = discover_world_mesh_files(tdir)
        tile_meshes: dict[str, Any] = {}
        for stem, src_file in mesh_files:
            asset_name = f"{tile_name}_{stem}"
            mesh_asset = import_static_mesh_file(src_file, mesh_ue_dir, asset_name, nanite=False)
            default_mat = mats["prop_vc"] if "prop" in stem.lower() else mats["cliff"]
            slot_summary = assign_mesh_materials(mesh_asset, mats, default_mat)
            tile_meshes[stem] = mesh_asset
            bounds = mesh_asset.get_bounds()
            ue.log(
                f"  [TileMesh] {asset_name}: extent=({bounds.box_extent.x:.0f}, {bounds.box_extent.y:.0f}, {bounds.box_extent.z:.0f}) cm | slots={slot_summary}"
            )
            imported_meshes += 1

        if "Road" not in tile_meshes:
            raise RuntimeError(f"瓦片 {tile_name} 缺少 Road 网格: {tdir}")

        placements_path = tdir / "placements.json"
        placements = json.loads(placements_path.read_text(encoding="utf-8")) if placements_path.is_file() else {}

        variant_pool: list[tuple[Any, list[Any]]] = []
        for idx in range(pool_count):
            root_label = f"{pool_tag}_{idx}"
            root_act = spawn_actor(ue.StaticMeshActor, root_label, location=ue.Vector(0.0, 0.0, 0.0), tag=pool_tag)
            root_comp = root_act.static_mesh_component
            root_comp.set_mobility(ue.ComponentMobility.MOVABLE)
            root_comp.set_static_mesh(tile_meshes["Road"])
            root_comp.set_editor_property("cast_shadow", False)

            children: list[Any] = []
            for stem, m_asset in tile_meshes.items():
                if stem == "Road":
                    continue
                low = stem.lower()
                cast_sh = any(k in low for k in ("terrain", "prop", "curb", "rail", "gantry"))
                child = spawn_actor(ue.StaticMeshActor, f"{root_label}_{stem}", location=ue.Vector(0.0, 0.0, 0.0))
                c_comp = child.static_mesh_component
                c_comp.set_mobility(ue.ComponentMobility.MOVABLE)
                c_comp.set_static_mesh(m_asset)
                c_comp.set_editor_property("cast_shadow", cast_sh)
                child.attach_to_actor(
                    root_act,
                    ue.Name(),
                    ue.AttachmentRule.KEEP_RELATIVE,
                    ue.AttachmentRule.KEEP_RELATIVE,
                    ue.AttachmentRule.KEEP_RELATIVE,
                    False,
                )
                children.append(child)

            if placements:
                n_inst, n_act = spawn_tile_foliage_hisims(
                    placements,
                    theme,
                    mats,
                    prefix=root_label,
                    movable=True,
                    attach_to=root_act,
                    created_actors=children,
                )
                total_hism += n_inst
                hism_actors += n_act

            variant_pool.append((root_act, children))
        pools[tile_name] = variant_pool

    # 初始摆位（槽位 slot = -1, 0, +1, +2 精确首尾拼接，未用池瓦片隐藏备勤）
    advance_cm = advance_m * 100.0
    used_cursor: dict[str, int] = {tname: 0 for tname, _, _ in tile_specs}
    for slot in (-1, 0, 1, 2):
        tname = amber_tile_key_for_cell(slot, seed=23) if is_amber else "MorningTile"
        idx = used_cursor[tname]
        used_cursor[tname] = idx + 1
        root_act, children = pools[tname][idx]
        root_act.set_actor_location(ue.Vector(slot * advance_cm, 0.0, 0.0), False, True)
        root_act.set_actor_hidden_in_game(False)
        for ch in children:
            ch.set_actor_hidden_in_game(False)
        ue.log(f"  [InitSlot] slot={slot:+d} -> {root_act.get_actor_label()} at X={slot * advance_cm:.1f} cm")

    for tname, vpool in pools.items():
        for idx in range(used_cursor[tname], len(vpool)):
            root_act, children = vpool[idx]
            root_act.set_actor_location(ue.Vector(0.0, 0.0, -50000.0), False, True)
            root_act.set_actor_hidden_in_game(True)
            for ch in children:
                ch.set_actor_hidden_in_game(True)

    # 放置起跑点 HeroCar & PlayerStart
    start_loc, start_yaw = resolve_start_pose(map_name, map_import_dir)
    car_mesh = (
        ASSETS.load_asset(f"{COAST_SPRINT_ROOT}/Vehicles/Car_GR86/SM_Car_GR86_Body")
        or load_shared_mesh("HeroCar")
    )
    if car_mesh is None:
        raise RuntimeError("未找到默认车辆静态网格 HeroCar / SM_Car_GR86_Body")

    car_actor = spawn_actor(
        ue.StaticMeshActor,
        "HeroCar",
        location=ue.Vector(start_loc.x, start_loc.y, start_loc.z + 2.0),
        rotation=ue.Rotator(pitch=0.0, yaw=start_yaw, roll=0.0),
        tag="HeroCar",
    )
    car_actor.static_mesh_component.set_mobility(ue.ComponentMobility.MOVABLE)
    car_actor.static_mesh_component.set_static_mesh(car_mesh)

    spawn_actor(
        ue.PlayerStart,
        f"{map_name}Start",
        location=ue.Vector(start_loc.x, start_loc.y, start_loc.z + 120.0),
        rotation=ue.Rotator(pitch=0.0, yaw=start_yaw, roll=0.0),
    )

    spawn_lighting_and_atmosphere(theme, start_loc)

    ASSETS.save_directory(map_root)
    if not LEVELS.save_current_level():
        raise RuntimeError(f"无限瓦片关卡保存失败: {map_asset_path}")

    total_roots = sum(len(v) for v in pools.values())
    summary = {
        "map": map_asset_path,
        "mode": "endless_tiles",
        "tile_roots": total_roots,
        "advance_m": round(advance_m, 4),
        "meshes": imported_meshes,
        "hism_actors": hism_actors,
        "hism_instances": total_hism,
        "start_cm": (round(start_loc.x, 1), round(start_loc.y, 1), round(start_loc.z, 1)),
        "start_yaw": round(start_yaw, 1),
    }
    ue.log(f"  [SAVED ENDLESS] {summary}")
    return summary


def build_single_map(theme: MapVisualTheme) -> dict[str, Any]:
    map_name = theme.map_name
    if map_name in ("ExpresswayMorning", "ExpresswayAmber") and ENDLESS_TILES_DIR.is_dir():
        required = "AmberTile_LU" if map_name == "ExpresswayAmber" else "MorningTile"
        if (ENDLESS_TILES_DIR / required).is_dir() and os.environ.get("LIGHTING_ONLY", "").strip() != "1":
            return build_endless_tile_map(theme)
    map_import_dir = IMPORT_MAPS_DIR / map_name
    if not map_import_dir.is_dir():
        raise FileNotFoundError(f"未找到地图导出目录: {map_import_dir}")

    map_root = f"{MAPS_CONTENT_ROOT}/{map_name}"
    map_asset_path = f"{map_root}/{map_name}"
    mesh_ue_dir = f"{map_root}/Meshes"
    mat_ue_dir = f"{map_root}/Materials"
    tex_ue_dir = f"{map_root}/Textures"

    ue.log(f"\n=====================================================================")
    ue.log(f"Building UE 5.8 Level: {map_asset_path} ({theme.display_title})")
    ue.log(f"=====================================================================")

    lighting_only = os.environ.get("LIGHTING_ONLY", "").strip() == "1"
    mats_and_lighting = os.environ.get("MATS_AND_LIGHTING", "").strip() == "1"
    if (lighting_only or mats_and_lighting) and ASSETS.does_asset_exist(map_asset_path):
        if not LEVELS.load_level(map_asset_path):
            raise RuntimeError(f"无法打开关卡 {map_asset_path}")
        if mats_and_lighting:
            textures = resolve_map_textures(map_import_dir, tex_ue_dir)
            mats = build_map_materials(theme, mat_ue_dir, textures)
            for stem in ("Props", "Road", "Terrain"):
                mesh_asset = ASSETS.load_asset(f"{mesh_ue_dir}/{stem}")
                if mesh_asset is not None:
                    default_mat = mats["prop_vc"] if "prop" in stem.lower() else mats["cliff"]
                    slot_summary = assign_mesh_materials(mesh_asset, mats, default_mat)
                    ue.log(f"  [Reassign] {stem}: slots={slot_summary}")
            ASSETS.save_directory(map_root)
        light_classes = (
            ue.DirectionalLight,
            ue.SkyAtmosphere,
            ue.SkyLight,
            ue.ExponentialHeightFog,
            ue.VolumetricCloud,
        )
        for actor in list(ACTORS.get_all_level_actors()):
            if isinstance(actor, light_classes):
                ACTORS.destroy_actor(actor)
        start_loc, start_yaw = resolve_start_pose(map_name, map_import_dir)
        spawn_lighting_and_atmosphere(theme, start_loc)
        configure_world_settings()
        if not LEVELS.save_current_level():
            raise RuntimeError(f"关卡保存失败: {map_asset_path}")
        mode_tag = "mats_and_lighting" if mats_and_lighting else "lighting_only"
        summary = {
            "map": map_asset_path,
            "mode": mode_tag,
            "start_cm": (round(start_loc.x, 1), round(start_loc.y, 1), round(start_loc.z, 1)),
            "start_yaw": round(start_yaw, 1),
        }
        ue.log(f"  [SAVED {mode_tag.upper()}] {summary}")
        return summary

    # 1. 打开或新建关卡（绝不触碰 /Game/CoastSprint/CoastSprint）
    if ASSETS.does_asset_exist(map_asset_path):
        if not LEVELS.load_level(map_asset_path):
            raise RuntimeError(f"无法打开关卡 {map_asset_path}")
        for actor in list(ACTORS.get_all_level_actors()):
            if actor.actor_has_tag(GENERATED_TAG):
                ACTORS.destroy_actor(actor)
    else:
        if not LEVELS.new_level(map_asset_path):
            raise RuntimeError(f"无法创建关卡 {map_asset_path}")

    configure_world_settings()

    # 2. 解析贴图与构建本图专属 PBR/Nanite/SSS 材质库
    textures = resolve_map_textures(map_import_dir, tex_ue_dir)
    mats = build_map_materials(theme, mat_ue_dir, textures)

    # 3. 导入并布置本图全部静态世界网格（Road / Terrain / Props / Ocean / CloudSea 等）
    mesh_files = discover_world_mesh_files(map_import_dir)
    if not mesh_files:
        raise RuntimeError(f"{map_import_dir} 中未找到任何 .fbx / .glb / .obj 世界网格")

    imported_meshes = 0
    for stem, src_file in mesh_files:
        low = stem.lower()
        use_nanite = False
        cast_shadow = not any(k in low for k in ("ocean", "water", "cloud", "strip", "road"))
        if "terrain" in low or "prop" in low or "curb" in low or "rail" in low or "gantry" in low:
            cast_shadow = True
        mesh_asset = import_static_mesh_file(src_file, mesh_ue_dir, stem, nanite=use_nanite)
        default_mat = mats["prop_vc"] if "prop" in low else mats["cliff"]
        slot_summary = assign_mesh_materials(mesh_asset, mats, default_mat)
        act = spawn_actor(ue.StaticMeshActor, f"{map_name}_{stem}")
        act.static_mesh_component.set_static_mesh(mesh_asset)
        act.static_mesh_component.set_editor_property("cast_shadow", cast_shadow)
        bounds = mesh_asset.get_bounds()
        ue.log(
            f"  [Mesh] {stem} ({src_file.name}): extent=({bounds.box_extent.x:.0f}, {bounds.box_extent.y:.0f}, {bounds.box_extent.z:.0f}) cm | slots={slot_summary}"
        )
        imported_meshes += 1

    # 4. 读取 placements.json 并按本图专属材质覆写生成全部 Nanite/HISM 实例
    placements_path = map_import_dir / "placements.json"
    total_hism = 0
    hism_actors = 0
    if placements_path.is_file():
        placements = json.loads(placements_path.read_text(encoding="utf-8"))

        # 4a) HeroOak（支持多套秋叶/暮金变体独立 Nanite SSS 材质！）
        oak_mesh = load_shared_mesh("HeroOak")
        oak_items = list(placements.get("HeroOak", []))
        # 同时兼容 placements.json 中按 HeroOak_* 分组键的情况
        for pkey, pvals in placements.items():
            if pkey.startswith("HeroOak_") and isinstance(pvals, list):
                suffix = pkey[len("HeroOak_") :]
                for it in pvals:
                    it_copy = dict(it)
                    it_copy.setdefault("variant", suffix)
                    oak_items.append(it_copy)

        if oak_items and oak_mesh is not None:
            vkeys = [v.key for v in theme.oak_variants]
            buckets: dict[str, list[dict]] = {k: [] for k in vkeys}
            for idx, it in enumerate(oak_items):
                bk = _variant_bucket_for_item(it, idx, vkeys)
                buckets[bk].append(it)
            for vk, grp in buckets.items():
                if not grp:
                    continue
                total_hism += spawn_hism_group(
                    f"Forest_HeroOak_{vk}",
                    oak_mesh,
                    grp,
                    (45000, 62000),
                    cast_shadow=True,
                    slot_materials=mats["oak_variants"][vk],
                )
                hism_actors += 1

        # 4b) HeroBoulderCliff & HeroBoulderAng
        b_cliff = load_shared_mesh("HeroBoulderCliff")
        if b_cliff is not None and placements.get("HeroBoulderCliff"):
            total_hism += spawn_hism_group(
                "Rocks_CliffBoulders",
                b_cliff,
                placements["HeroBoulderCliff"],
                (36000, 50000),
                cast_shadow=True,
                single_material=mats["rock_nanite"],
            )
            hism_actors += 1

        b_ang = load_shared_mesh("HeroBoulderAng")
        if b_ang is not None and placements.get("HeroBoulderAng"):
            total_hism += spawn_hism_group(
                "Rocks_AngularOutcrops",
                b_ang,
                placements["HeroBoulderAng"],
                (22000, 30000),
                cast_shadow=False,
                single_material=mats["rock_nanite"],
            )
            hism_actors += 1

        # 4c) HeroShrubA & HeroShrubB（优先按 placements variant 精确分色：如托斯卡纳薰衣草紫/橄榄绿、秋日红/金）
        for sname in ("HeroShrubA", "HeroShrubB"):
            s_mesh = load_shared_mesh(sname)
            s_items = placements.get(sname, [])
            if s_mesh is None or not s_items:
                continue
            if "shrub_alt_leaf" in mats:
                grp_a, grp_b = [], []
                for i, it in enumerate(s_items):
                    v = str(it.get("variant", "")).lower()
                    if any(k in v for k in ("olive", "gold", "sunflower", "green")):
                        grp_b.append(it)
                    elif any(k in v for k in ("lavender", "red", "crimson", "orange")):
                        grp_a.append(it)
                    elif i % 2 == 0:
                        grp_a.append(it)
                    else:
                        grp_b.append(it)
                if grp_a:
                    total_hism += spawn_hism_group(
                        f"Ecotone_{sname}_Primary",
                        s_mesh,
                        grp_a,
                        (14000, 21000),
                        cast_shadow=False,
                        slot_materials={"bark": mats["shrub_bark"], "leaf": mats["shrub_leaf"]},
                    )
                    hism_actors += 1
                if grp_b:
                    total_hism += spawn_hism_group(
                        f"Ecotone_{sname}_Alt",
                        s_mesh,
                        grp_b,
                        (14000, 21000),
                        cast_shadow=False,
                        slot_materials={"bark": mats["shrub_bark"], "leaf": mats["shrub_alt_leaf"]},
                    )
                    hism_actors += 1
            else:
                total_hism += spawn_hism_group(
                    f"Ecotone_{sname}",
                    s_mesh,
                    s_items,
                    (14000, 21000),
                    cast_shadow=False,
                    slot_materials={"bark": mats["shrub_bark"], "leaf": mats["shrub_leaf"]},
                )
                hism_actors += 1

        # 4d) Grass & Wildflower
        for gname, mat_key in (
            ("HeroGrassFescue", "grass_fescue"),
            ("HeroGrassRye", "grass_rye"),
        ):
            g_mesh = load_shared_mesh(gname)
            g_items = placements.get(gname, [])
            if g_mesh is not None and g_items:
                total_hism += spawn_hism_group(
                    f"Meadow_{gname}",
                    g_mesh,
                    g_items,
                    (5500, 8500),
                    cast_shadow=False,
                    single_material=mats[mat_key],
                )
                hism_actors += 1

        wf_mesh = load_shared_mesh("HeroWildflower")
        wf_items = placements.get("HeroWildflower", [])
        if wf_mesh is not None and wf_items:
            if "wildflower_alt" in mats:
                wf_a, wf_b = [], []
                for i, it in enumerate(wf_items):
                    v = str(it.get("variant", "")).lower()
                    if any(k in v for k in ("sunflower", "gold", "yellow")):
                        wf_b.append(it)
                    elif any(k in v for k in ("lavender", "purple")):
                        wf_a.append(it)
                    elif i % 3 != 2:
                        wf_a.append(it)
                    else:
                        wf_b.append(it)
                if wf_a:
                    total_hism += spawn_hism_group(
                        "Meadow_HeroWildflower_Primary",
                        wf_mesh,
                        wf_a,
                        (6500, 10000),
                        cast_shadow=False,
                        single_material=mats["wildflower"],
                    )
                    hism_actors += 1
                if wf_b:
                    total_hism += spawn_hism_group(
                        "Meadow_HeroWildflower_Alt",
                        wf_mesh,
                        wf_b,
                        (6500, 10000),
                        cast_shadow=False,
                        single_material=mats["wildflower_alt"],
                    )
                    hism_actors += 1
            else:
                total_hism += spawn_hism_group(
                    "Meadow_HeroWildflower",
                    wf_mesh,
                    wf_items,
                    (5500, 8500),
                    cast_shadow=False,
                    single_material=mats["wildflower"],
                )
                hism_actors += 1
    else:
        ue.log_warning(f"  [Warn] 未找到 placements.json: {placements_path}")

    # 5. 放置起跑点 HeroCar（Tag="HeroCar", Movable）与 PlayerStart
    start_loc, start_yaw = resolve_start_pose(map_name, map_import_dir)
    car_mesh = (
        ASSETS.load_asset(f"{COAST_SPRINT_ROOT}/Vehicles/Car_GR86/SM_Car_GR86_Body")
        or load_shared_mesh("HeroCar")
    )
    if car_mesh is None:
        raise RuntimeError("未找到默认车辆静态网格 HeroCar / SM_Car_GR86_Body")

    car_actor = spawn_actor(
        ue.StaticMeshActor,
        "HeroCar",
        location=ue.Vector(start_loc.x, start_loc.y, start_loc.z + 2.0),
        rotation=ue.Rotator(pitch=0.0, yaw=start_yaw, roll=0.0),
        tag="HeroCar",
    )
    car_actor.static_mesh_component.set_mobility(ue.ComponentMobility.MOVABLE)
    car_actor.static_mesh_component.set_static_mesh(car_mesh)

    spawn_actor(
        ue.PlayerStart,
        f"{map_name}Start",
        location=ue.Vector(start_loc.x, start_loc.y, start_loc.z + 120.0),
        rotation=ue.Rotator(pitch=0.0, yaw=start_yaw, roll=0.0),
    )

    # 6. 配置本图专属光照、物理大气、体积云与高度雾
    spawn_lighting_and_atmosphere(theme, start_loc)

    # 7. 保存全部资产与关卡
    ASSETS.save_directory(map_root)
    if not LEVELS.save_current_level():
        raise RuntimeError(f"关卡保存失败: {map_asset_path}")

    summary = {
        "map": map_asset_path,
        "meshes": imported_meshes,
        "hism_actors": hism_actors,
        "hism_instances": total_hism,
        "start_cm": (round(start_loc.x, 1), round(start_loc.y, 1), round(start_loc.z, 1)),
        "start_yaw": round(start_yaw, 1),
    }
    ue.log(f"  [SAVED] {summary}")
    return summary


def main() -> None:
    raw_filter = os.environ.get("MAP_FILTER", "").strip()
    if raw_filter:
        targets = [x.strip() for x in raw_filter.split(",") if x.strip()]
    else:
        targets = list(MAP_BUILD_ORDER)

    results = []
    for map_name in targets:
        if map_name not in MAP_THEMES:
            raise ValueError(f"未知地图名称: {map_name}，可选: {list(MAP_THEMES)}")
        results.append(build_single_map(MAP_THEMES[map_name]))

    ue.log("\n=====================================================================")
    ue.log(f"=== ALL {len(results)} UE 5.8 LEVELS BUILT AND SAVED SUCCESSFULLY! ===")
    for item in results:
        if item.get("mode") in ("lighting_only", "mats_and_lighting"):
            ue.log(f"  OK  {item['map']} | {item['mode']} | start={item['start_cm']} yaw={item['start_yaw']}")
        elif item.get("mode") == "endless_tiles":
            ue.log(
                f"  OK  {item['map']} | ENDLESS_TILES roots={item['tile_roots']} advance={item['advance_m']}m "
                f"| meshes={item['meshes']} | HISM={item['hism_actors']} ({item['hism_instances']} inst) | start={item['start_cm']}"
            )
        else:
            ue.log(f"  OK  {item['map']} | meshes={item['meshes']} | HISM={item['hism_actors']} ({item['hism_instances']} inst) | start={item['start_cm']} yaw={item['start_yaw']}")
    ue.log("=====================================================================")


if __name__ == "__main__":
    main()
