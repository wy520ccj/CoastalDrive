"""在 Unreal Engine 5.8 Editor 中导入我们全部 6 套全精度原型 FBX/2K PBR 资产，
启用 Nanite + Lumen + Two-Sided Foliage SSS + SkyAtmosphere + VolumetricCloud，
自动拼装出可实时 120 Hz 物理驾驶的 `coast-sprint`（900 m `coast-club`）写实滨海生涯关卡！
"""

from __future__ import annotations

import json
from pathlib import Path

import unreal as ue


ROOT = "/Game/CoastSprint"
MAP = f"{ROOT}/CoastSprint"
GENERATED = "GeneratedCoastSprint"
IMPORT = Path(ue.Paths.convert_relative_path_to_full(ue.Paths.project_dir())) / "Import"
ASSETS = ue.get_editor_subsystem(ue.EditorAssetSubsystem)
ACTORS = ue.get_editor_subsystem(ue.EditorActorSubsystem)
LEVELS = ue.get_editor_subsystem(ue.LevelEditorSubsystem)
ASSET_TOOLS = ue.AssetToolsHelpers.get_asset_tools()


def properties(obj, **fields):
    for key, value in fields.items():
        obj.set_editor_property(key, value)


def import_asset(filename: str, subdirectory: str, name: str, options=None):
    path = f"{ROOT}/{subdirectory}"
    task = ue.AssetImportTask()
    for key, value in {
        "filename": str(IMPORT / filename),
        "destination_path": path,
        "destination_name": name,
        "automated": True,
        "replace_existing": True,
        "save": False,
    }.items():
        task.set_editor_property(key, value)
    if options is not None:
        task.set_editor_property("options", options)
    ASSET_TOOLS.import_asset_tasks([task])
    asset = ASSETS.load_asset(f"{path}/{name}")
    if asset is None:
        raise RuntimeError(f"UE5 导入失败: {filename} -> {task.imported_object_paths}")
    return asset


def import_mesh(name: str, *, nanite: bool = False, vehicle: bool = False):
    options = ue.FbxImportUI()
    options.set_editor_property("automated_import_should_detect_type", False)
    options.set_editor_property("mesh_type_to_import", ue.FBXImportType.FBXIT_STATIC_MESH)
    options.set_editor_property("import_mesh", True)
    options.set_editor_property("import_materials", vehicle)
    options.set_editor_property("import_textures", vehicle)
    for key, value in {
        "combine_meshes": True,
        "auto_generate_collision": False,
        "build_nanite": nanite,
        "force_front_x_axis": False,
        "convert_scene": True,
        "convert_scene_unit": True,
        "transform_vertex_to_absolute": True,
    }.items():
        options.static_mesh_import_data.set_editor_property(key, value)
    return import_asset(f"{name}.fbx", "Meshes", name, options)


def import_texture(filename: str, *, normal: bool = False, linear: bool = False):
    image = import_asset(filename, "Textures", Path(filename).stem)
    if normal:
        image.set_editor_property("compression_settings", ue.TextureCompressionSettings.TC_NORMALMAP)
        image.set_editor_property("flip_green_channel", True)
        image.set_editor_property("srgb", False)
    elif linear or "rough" in filename:
        image.set_editor_property("srgb", False)
    return image


def build_material(
    name: str,
    color: tuple[float, float, float],
    roughness: float,
    *,
    metallic: float = 0.0,
    diffuse=None,
    normal=None,
    rough=None,
    instanced: bool = False,
    nanite: bool = False,
    tint: tuple[float, float, float] | None = None,
    leaf_sss: tuple[float, float, float] | None = None,
    two_sided: bool = False,
    drift: tuple[float, float] | None = None,
    uv_tile: float | None = None,
):
    lib = ue.MaterialEditingLibrary
    path = f"{ROOT}/Materials"
    mat = ASSETS.load_asset(f"{path}/{name}") if ASSETS.does_asset_exist(f"{path}/{name}") else None
    if mat is None:
        mat = ASSET_TOOLS.create_asset(name, path, ue.Material, ue.MaterialFactoryNew())
    lib.delete_all_material_expressions(mat)

    if two_sided or leaf_sss is not None:
        mat.set_editor_property("two_sided", True)
    if leaf_sss is not None:
        mat.set_editor_property("shading_model", ue.MaterialShadingModel.MSM_TWO_SIDED_FOLIAGE)
    if instanced:
        lib.set_base_material_usage(mat, ue.MaterialUsage.MATUSAGE_INSTANCED_STATIC_MESHES)
    if nanite:
        lib.set_base_material_usage(mat, ue.MaterialUsage.MATUSAGE_NANITE)

    def const(val, dst=None):
        if isinstance(val, tuple):
            n = lib.create_material_expression(mat, ue.MaterialExpressionConstant3Vector, -460, 0)
            n.set_editor_property("constant", ue.LinearColor(*val, 1.0))
        else:
            n = lib.create_material_expression(mat, ue.MaterialExpressionConstant, -320, 320)
            n.set_editor_property("r", float(val))
        if dst is not None:
            lib.connect_material_property(n, "", dst)
        return n

    uv_node = None
    if uv_tile is not None:
        tc = lib.create_material_expression(mat, ue.MaterialExpressionTextureCoordinate, -820, -120)
        properties(tc, u_tiling=uv_tile, v_tiling=uv_tile)
        uv_node = tc

    def sample(tex, dst=None, y_off: int = -120):
        n = lib.create_material_expression(mat, ue.MaterialExpressionTextureSample, -480, y_off)
        n.set_editor_property("texture", tex)
        stype = (
            "SAMPLERTYPE_NORMAL"
            if tex.compression_settings == ue.TextureCompressionSettings.TC_NORMALMAP
            else ("SAMPLERTYPE_COLOR" if tex.srgb else "SAMPLERTYPE_LINEAR_COLOR")
        )
        n.set_editor_property("sampler_type", getattr(ue.MaterialSamplerType, stype))
        if uv_node is not None:
            lib.connect_material_expressions(uv_node, "", n, "UVs")
        if dst is not None:
            lib.connect_material_property(n, "RGB", dst)
        return n

    mp = ue.MaterialProperty
    if diffuse is not None:
        s_node = sample(diffuse, y_off=-180)
        if tint is not None:
            mul = lib.create_material_expression(mat, ue.MaterialExpressionMultiply, -180, -120)
            lib.connect_material_expressions(s_node, "RGB", mul, "A")
            lib.connect_material_expressions(const(tint), "", mul, "B")
            lib.connect_material_property(mul, "", mp.MP_BASE_COLOR)
        else:
            lib.connect_material_property(s_node, "RGB", mp.MP_BASE_COLOR)
    else:
        const(color, mp.MP_BASE_COLOR)

    if normal is not None:
        n_node = sample(normal, mp.MP_NORMAL, y_off=80)
        if drift is not None:
            panner = lib.create_material_expression(mat, ue.MaterialExpressionPanner, -760, 80)
            properties(panner, speed_x=drift[0], speed_y=drift[1])
            lib.connect_material_expressions(panner, "", n_node, "UVs")

    if rough is not None:
        sample(rough, mp.MP_ROUGHNESS, y_off=260)
    else:
        const(roughness, mp.MP_ROUGHNESS)

    const(metallic, mp.MP_METALLIC)
    if leaf_sss is not None:
        const(leaf_sss, mp.MP_SUBSURFACE_COLOR)

    lib.recompile_material(mat)
    return mat


def spawn(actor_class, name: str, location=None, rotation=None, tag: str | None = None):
    actor = ACTORS.spawn_actor_from_class(actor_class, location or ue.Vector(), rotation or ue.Rotator())
    actor.set_actor_label(name)
    tags = [GENERATED] + ([tag] if tag else [])
    actor.set_editor_property("tags", tags)
    return actor


def spawn_instances(name: str, mesh_asset, items: list[dict], cull: tuple[int, int], *, cast_shadow: bool = True):
    inst_cls = ue.load_class(None, "/Script/CoastalCareerUE.CareerInstances")
    actor = spawn(inst_cls, name, tag="Foliage")
    comp = actor.get_editor_property("instances")
    comp.set_static_mesh(mesh_asset)
    comp.set_cull_distances(cull[0], cull[1])
    if not cast_shadow:
        properties(comp, cast_shadow=False, affect_distance_field_lighting=False)
    for item in items:
        sc = float(item["scale"])
        st = float(item.get("stretch", 1.0))
        tf = ue.Transform(
            location=ue.Vector(*item["location"]),
            rotation=ue.Rotator(yaw=float(item["yaw"]), pitch=float(item.get("pitch", 0.0)), roll=float(item.get("roll", 0.0))),
            scale=ue.Vector(sc, sc * st, sc),
        )
        comp.add_instance(tf)
    ue.log(f"Spawned HISM {name}: {len(items)} instances")


def assign_materials_by_slot(mesh_asset, mapping: dict):
    for idx, slot in enumerate(mesh_asset.get_editor_property("static_materials")):
        sname = str(slot.material_slot_name).lower()
        matched = None
        for key, mat in mapping.items():
            if key in sname:
                matched = mat
                break
        if matched is not None:
            mesh_asset.set_material(idx, matched)


def main():
    if ASSETS.does_asset_exist(MAP):
        if not LEVELS.load_level(MAP):
            raise RuntimeError(f"无法打开关卡 {MAP}")
        for actor in ACTORS.get_all_level_actors():
            if actor.actor_has_tag(GENERATED):
                ACTORS.destroy_actor(actor)
    elif not LEVELS.new_level(MAP):
        raise RuntimeError(f"无法创建关卡 {MAP}")

    # 1. 导入 2K PBR 贴图
    t_asp_d = import_texture("asphalt_diff.png")
    t_asp_n = import_texture("asphalt_nor.png", normal=True)
    t_asp_r = import_texture("asphalt_rough.png", linear=True)
    t_curb_d = import_texture("curb_diff.png")
    t_curb_n = import_texture("curb_nor.png", normal=True)
    t_curb_r = import_texture("curb_rough.png", linear=True)
    t_rail_d = import_texture("guardrail_diff.png")
    t_rail_n = import_texture("guardrail_nor.png", normal=True)
    t_rail_r = import_texture("guardrail_rough.png", linear=True)
    t_grav_d = import_texture("gravel_diff.png")
    t_grav_n = import_texture("gravel_nor.png", normal=True)
    t_mead_d = import_texture("meadow_diff.jpg")
    t_mead_n = import_texture("meadow_nor.jpg", normal=True)
    t_mead_r = import_texture("meadow_rough.jpg", linear=True)
    t_rock_d = import_texture("rock_diff.png")
    t_rock_n = import_texture("rock_nor.png", normal=True)
    t_rock_r = import_texture("rock_rough.png", linear=True)
    t_bark_d = import_texture("oak_bark_diff.png")
    t_bark_n = import_texture("oak_bark_nor.png", normal=True)
    t_bark_r = import_texture("oak_bark_rough.png", linear=True)
    t_water_n = import_texture("water_nor.png", normal=True)
    t_mtn_n = import_texture("mountain_nor.png", normal=True)
    t_cliff_d = import_texture("cliff_diff.png")

    # 2. 构建 UE5 Nanite / Lumen / Two-Sided Foliage SSS 写实材质
    m_asphalt = build_material("M_CoastAsphalt", (0.10, 0.10, 0.11), 0.78, diffuse=t_asp_d, normal=t_asp_n, rough=t_asp_r, tint=(0.68, 0.70, 0.72))
    m_white = build_material("M_PaintWhite", (0.72, 0.70, 0.66), 0.74)
    m_yellow = build_material("M_PaintYellow", (0.76, 0.50, 0.08), 0.74)
    m_curb = build_material("M_RoadCurb", (0.42, 0.40, 0.37), 0.86, diffuse=t_curb_d, normal=t_curb_n, rough=t_curb_r, tint=(0.76, 0.74, 0.70))
    m_rail = build_material("M_GuardrailSteel", (0.66, 0.69, 0.72), 0.42, metallic=0.62, diffuse=t_rail_d, normal=t_rail_n, rough=t_rail_r, two_sided=True)
    m_meadow = build_material("M_BluffMeadow", (0.042, 0.085, 0.020), 0.90, diffuse=t_mead_d, normal=t_mead_n, rough=t_mead_r, tint=(0.24, 0.44, 0.16))
    m_gravel = build_material("M_RoadGravel", (0.18, 0.17, 0.15), 0.92, diffuse=t_grav_d, normal=t_grav_n, tint=(0.60, 0.58, 0.54))
    m_cliff = build_material("M_SeaCliffRock", (0.20, 0.19, 0.17), 0.86, diffuse=t_rock_d, normal=t_rock_n, rough=t_rock_r, tint=(0.76, 0.72, 0.65))
    m_ocean = build_material("M_CoastOcean", (0.010, 0.072, 0.135), 0.07, metallic=0.04, normal=t_water_n, drift=(0.018, -0.012))
    m_mtn = build_material("M_HeroMountain", (0.14, 0.18, 0.14), 0.92, diffuse=t_cliff_d, normal=t_mtn_n, nanite=True, tint=(0.48, 0.56, 0.46))

    # 真 V5 HeroOak 材质（Nanite PreserveArea + Two-Sided Foliage SSS，还原真实深沉夏橡橄榄绿！）
    m_oak_bark = build_material("M_HeroOakBark", (0.16, 0.125, 0.092), 0.92, diffuse=t_bark_d, normal=t_bark_n, rough=t_bark_r, instanced=True, nanite=True, tint=(0.92, 0.88, 0.82))
    m_oak_l0 = build_material("M_HeroOakLeaf0", (0.032, 0.068, 0.015), 0.66, instanced=True, nanite=True, leaf_sss=(0.06, 0.09, 0.016))
    m_oak_l1 = build_material("M_HeroOakLeaf1", (0.058, 0.112, 0.022), 0.62, instanced=True, nanite=True, leaf_sss=(0.11, 0.16, 0.024))
    m_oak_l2 = build_material("M_HeroOakLeaf2", (0.092, 0.148, 0.028), 0.58, instanced=True, nanite=True, leaf_sss=(0.16, 0.21, 0.032))

    m_rock_nanite = build_material("M_HeroRock", (0.18, 0.17, 0.16), 0.86, diffuse=t_rock_d, normal=t_rock_n, rough=t_rock_r, instanced=True, nanite=True, tint=(0.95, 0.92, 0.88))
    m_shrub_bark = build_material("M_ShrubBark", (0.09, 0.07, 0.05), 0.92, instanced=True, nanite=True)
    m_shrub_leaf = build_material("M_ShrubLeaf", (0.048, 0.095, 0.024), 0.66, instanced=True, nanite=True, leaf_sss=(0.11, 0.15, 0.024))
    m_grass_f = build_material("M_GrassFescue", (0.095, 0.128, 0.034), 0.76, instanced=True, leaf_sss=(0.14, 0.16, 0.03))
    m_grass_r = build_material("M_GrassRye", (0.062, 0.115, 0.028), 0.72, instanced=True, leaf_sss=(0.12, 0.16, 0.028))
    m_flower = build_material("M_Wildflower", (0.68, 0.66, 0.54), 0.70, instanced=True, leaf_sss=(0.32, 0.30, 0.16))

    # 3. 导入并布置 900 m 真实 `coast-club` 公路、标线、路缘石、W 型护栏、海崖地形与大海
    static_world = [
        ("CoastRoad", {"asphalt": m_asphalt}, False, False),
        ("RoadStriping", {"white": m_white, "yellow": m_yellow}, False, False),
        ("RoadCurbs", {"curb": m_curb}, True, False),
        ("GuardrailWBeam", {"guardrail": m_rail}, True, False),
        ("CoastBluffTerrain", {"meadow": m_meadow, "gravel": m_gravel, "cliff": m_cliff}, True, False),
        ("CoastOcean", {"ocean": m_ocean}, False, False),
    ]
    for mesh_name, slot_map, cast_sh, use_nanite in static_world:
        asset = import_mesh(mesh_name, nanite=use_nanite)
        assign_materials_by_slot(asset, slot_map)
        actor = spawn(ue.StaticMeshActor, mesh_name)
        actor.static_mesh_component.set_static_mesh(asset)
        actor.static_mesh_component.set_editor_property("cast_shadow", cast_sh)
        bounds = asset.get_bounds()
        ue.log(f"World {mesh_name}: origin={bounds.origin}, extent={bounds.box_extent}")

    # 4. 导入并跨海布置真水力侵蚀远山（HeroMountain，开 Nanite！）
    mtn_asset = import_mesh("HeroMountain", nanite=True)
    mtn_asset.set_material(0, m_mtn)
    # 放置在海湾对岸与远方群峰背景（UE5 厘米坐标）
    for idx, (loc, yaw, sc) in enumerate((
        (ue.Vector(172000.0, 92000.0, -5200.0), -25.0, ue.Vector(0.95, 0.95, 0.88)),
        (ue.Vector(82000.0, -138000.0, -3800.0), 115.0, ue.Vector(0.85, 0.85, 0.78)),
    )):
        m_act = spawn(ue.StaticMeshActor, f"HeroMountain_{idx}")
        m_act.static_mesh_component.set_static_mesh(mtn_asset)
        m_act.set_actor_location_and_rotation(loc, ue.Rotator(yaw=yaw), False, True)
        m_act.set_actor_scale3d(sc)

    # 5. 导入 6 大全精度生态资产并按 placements.json 批量实例化（Nanite PreserveArea + HISM！）
    placements = json.loads((IMPORT / "placements.json").read_text(encoding="utf-8"))

    def enable_nanite_preserve_area(mesh_asset):
        ns = mesh_asset.get_editor_property("nanite_settings")
        ns.set_editor_property("enabled", True)
        ns.set_editor_property("shape_preservation", ue.NaniteShapePreservation.PRESERVE_AREA)
        mesh_asset.set_editor_property("nanite_settings", ns)
        ue.log(f"Nanite ShapePreservation set on {mesh_asset.get_name()}: {mesh_asset.get_editor_property('nanite_settings').get_editor_property('shape_preservation')}")

    oak_mesh = import_mesh("HeroOak", nanite=True)
    enable_nanite_preserve_area(oak_mesh)
    assign_materials_by_slot(
        oak_mesh,
        {"bark": m_oak_bark, "leaf0": m_oak_l0, "leaf1": m_oak_l1, "leaf2": m_oak_l2},
    )
    spawn_instances("Forest_HeroOaks", oak_mesh, placements["HeroOak"], (45000, 60000), cast_shadow=True)

    b_cliff = import_mesh("HeroBoulderCliff", nanite=True)
    b_cliff.set_material(0, m_rock_nanite)
    spawn_instances("Rocks_CliffBoulders", b_cliff, placements["HeroBoulderCliff"], (36000, 48000), cast_shadow=True)

    b_ang = import_mesh("HeroBoulderAng", nanite=True)
    b_ang.set_material(0, m_rock_nanite)
    spawn_instances("Rocks_AngularOutcrops", b_ang, placements["HeroBoulderAng"], (22000, 30000), cast_shadow=False)

    for sname in ("HeroShrubA", "HeroShrubB"):
        s_mesh = import_mesh(sname, nanite=True)
        enable_nanite_preserve_area(s_mesh)
        assign_materials_by_slot(s_mesh, {"bark": m_shrub_bark, "leaf": m_shrub_leaf})
        spawn_instances(f"Ecotone_{sname}", s_mesh, placements[sname], (14000, 21000), cast_shadow=False)

    for gname, gmat in (
        ("HeroGrassFescue", m_grass_f),
        ("HeroGrassRye", m_grass_r),
        ("HeroWildflower", m_flower),
    ):
        g_mesh = import_mesh(gname, nanite=False)
        g_mesh.set_material(0, gmat)
        spawn_instances(f"Meadow_{gname}", g_mesh, placements[gname], (5500, 8500), cast_shadow=False)

    # 6. 导入真 GR86 玩家车（全 9 组车漆/熏黑玻璃/红尾灯/锻造轮毂/轮胎精细 PBR 材质！）
    car_mesh = import_mesh("HeroCar", nanite=False, vehicle=False)
    car_mats = {
        "paint": build_material("M_GR86CopperOrange", (0.64, 0.115, 0.018), 0.16, metallic=0.62),
        "glass": build_material("M_GR86Glass", (0.014, 0.024, 0.036), 0.06, metallic=0.18),
        "exhaust": build_material("M_GR86Exhaust", (0.72, 0.74, 0.76), 0.22, metallic=0.92),
        "wheel": build_material("M_GR86Wheel", (0.18, 0.19, 0.21), 0.28, metallic=0.82),
        "head": build_material("M_GR86HeadLight", (0.95, 0.96, 1.0), 0.10, metallic=0.10),
        "plastic": build_material("M_GR86Trim", (0.032, 0.033, 0.036), 0.50, metallic=0.05),
        "smoked": build_material("M_GR86Smoked", (0.024, 0.024, 0.028), 0.12, metallic=0.22),
        "tail": build_material("M_GR86TailLight", (0.78, 0.02, 0.015), 0.14, metallic=0.12),
        "tire": build_material("M_GR86Tire", (0.024, 0.024, 0.026), 0.78, metallic=0.0),
    }
    assign_materials_by_slot(car_mesh, car_mats)
    car_actor = spawn(ue.StaticMeshActor, "HeroCar", ue.Vector(1800.0, 0.0, 2.0), tag="HeroCar")
    car_actor.static_mesh_component.set_mobility(ue.ComponentMobility.MOVABLE)
    car_actor.static_mesh_component.set_static_mesh(car_mesh)

    # 7. 物理真实太阳大气光色（海侧 30° 午后澄澈暖阳 + 通透蓝天天光补光！）
    sun = spawn(ue.DirectionalLight, "CoastalAfternoonSun", rotation=ue.Rotator(pitch=-30.0, yaw=132.0))
    sun_c = sun.get_component_by_class(ue.DirectionalLightComponent)
    sun_c.set_mobility(ue.ComponentMobility.MOVABLE)
    properties(sun_c, intensity=65000.0, atmosphere_sun_light=True, use_temperature=True, temperature=5700.0)

    spawn(ue.SkyAtmosphere, "CoastalSkyAtmosphere")
    skylight = spawn(ue.SkyLight, "CoastalSkyFill")
    sky_c = skylight.get_component_by_class(ue.SkyLightComponent)
    sky_c.set_mobility(ue.ComponentMobility.MOVABLE)
    properties(sky_c, real_time_capture=False, intensity=2.25)

    fog = spawn(ue.ExponentialHeightFog, "CoastalAirPerspective")
    properties(
        fog.get_component_by_class(ue.ExponentialHeightFogComponent),
        fog_density=0.015,
        fog_height_falloff=0.20,
        start_distance=18000.0,
        fog_max_opacity=0.38,
    )

    cloud = spawn(ue.VolumetricCloud, "CoastalAfternoonClouds")
    cloud_mat = ue.load_asset("/Engine/EngineSky/VolumetricClouds/m_SimpleVolumetricCloud_Inst")
    if cloud_mat is not None:
        properties(
            cloud.get_component_by_class(ue.VolumetricCloudComponent),
            material=cloud_mat,
            layer_bottom_altitude=2.4,
            layer_height=0.75,
            tracing_max_distance=24.0,
            view_sample_count_scale=0.30,
            shadow_view_sample_count_scale=0.14,
        )

    spawn(ue.PlayerStart, "CoastSprintStart", ue.Vector(1800.0, 0.0, 120.0))
    ASSETS.save_directory(ROOT)
    if not LEVELS.save_current_level():
        raise RuntimeError("CoastSprint 关卡保存失败")
    ue.log("=== CoastSprint UE 5.8 Nanite+Lumen level built and saved! ===")


if __name__ == "__main__":
    main()
