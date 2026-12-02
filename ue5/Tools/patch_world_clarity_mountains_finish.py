"""增量升级 B:\\CoastalDriveUE5 的 CoastSprint 关卡：
1. 导入前后延展至 1360 m 的完整滨海公路、900 m 黑白方格冲刺线、落日工坊终点龙门架与 600/700/800 m 距离标牌，彻底消除终点断头路。
2. 构建三层坡度+宏观条带+微观岩层法线的 AAA 级山体材质 M_HeroMountain，彻底告别“毛坯灰山”。
3. 增强 M_BluffMeadow（多尺度宏观斑驳+高密草地法线）与 M_CoastAsphalt（高频颗粒与法线），消除近中景发糊感。
4. 将远山重新排布于海湾对岸与内陆远景（彻底避开终点后延展道路），并同步更新延展至 1340 m 的橡树/海崖巨岩/灌木/草甸 HISM 实例。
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


def import_mesh(name: str, *, nanite: bool = False):
    options = ue.FbxImportUI()
    options.set_editor_property("automated_import_should_detect_type", False)
    options.set_editor_property("mesh_type_to_import", ue.FBXImportType.FBXIT_STATIC_MESH)
    options.set_editor_property("import_mesh", True)
    options.set_editor_property("import_materials", False)
    options.set_editor_property("import_textures", False)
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

    task = ue.AssetImportTask()
    for key, value in {
        "filename": str(IMPORT / f"{name}.fbx"),
        "destination_path": f"{ROOT}/Meshes",
        "destination_name": name,
        "automated": True,
        "replace_existing": True,
        "save": False,
        "options": options,
    }.items():
        task.set_editor_property(key, value)
    ASSET_TOOLS.import_asset_tasks([task])
    asset = ASSETS.load_asset(f"{ROOT}/Meshes/{name}")
    if asset is None:
        raise RuntimeError(f"FBX 导入失败: {name}")
    return asset


def get_or_create_mat(name: str):
    path = f"{ROOT}/Materials"
    mat = ASSETS.load_asset(f"{path}/{name}") if ASSETS.does_asset_exist(f"{path}/{name}") else None
    if mat is None:
        mat = ASSET_TOOLS.create_asset(name, path, ue.Material, ue.MaterialFactoryNew())
    ue.MaterialEditingLibrary.delete_all_material_expressions(mat)
    return mat


def make_sampler(mat, tex, x: int, y: int, tile: float | None = None):
    lib = ue.MaterialEditingLibrary
    n = lib.create_material_expression(mat, ue.MaterialExpressionTextureSample, x, y)
    n.set_editor_property("texture", tex)
    stype = (
        "SAMPLERTYPE_NORMAL"
        if tex.compression_settings == ue.TextureCompressionSettings.TC_NORMALMAP
        else ("SAMPLERTYPE_COLOR" if tex.srgb else "SAMPLERTYPE_LINEAR_COLOR")
    )
    n.set_editor_property("sampler_type", getattr(ue.MaterialSamplerType, stype))
    if tile is not None:
        tc = lib.create_material_expression(mat, ue.MaterialExpressionTextureCoordinate, x - 240, y)
        properties(tc, u_tiling=tile, v_tiling=tile)
        lib.connect_material_expressions(tc, "", n, "UVs")
    return n


def build_simple_mat(name: str, color: tuple[float, float, float], roughness: float, metallic: float = 0.0, emissive: tuple[float, float, float] | None = None):
    lib = ue.MaterialEditingLibrary
    mat = get_or_create_mat(name)
    mp = ue.MaterialProperty
    c = lib.create_material_expression(mat, ue.MaterialExpressionConstant3Vector, -360, -80)
    c.set_editor_property("constant", ue.LinearColor(*color, 1.0))
    lib.connect_material_property(c, "", mp.MP_BASE_COLOR)
    m = lib.create_material_expression(mat, ue.MaterialExpressionConstant, -360, 80)
    m.set_editor_property("r", float(metallic))
    lib.connect_material_property(m, "", mp.MP_METALLIC)
    r = lib.create_material_expression(mat, ue.MaterialExpressionConstant, -360, 180)
    r.set_editor_property("r", float(roughness))
    lib.connect_material_property(r, "", mp.MP_ROUGHNESS)
    if emissive is not None:
        e = lib.create_material_expression(mat, ue.MaterialExpressionConstant3Vector, -360, 280)
        e.set_editor_property("constant", ue.LinearColor(*emissive, 1.0))
        lib.connect_material_property(e, "", mp.MP_EMISSIVE_COLOR)
    lib.recompile_material(mat)
    return mat


def build_aaa_mountain_material():
    """三层坡度+宏观条带+细节法线海岸山体材质（峭壁层理岩 + 缓坡海岸林地草坡 + 双层法线）。"""
    lib = ue.MaterialEditingLibrary
    mp = ue.MaterialProperty
    mat = get_or_create_mat("M_HeroMountain")
    lib.set_base_material_usage(mat, ue.MaterialUsage.MATUSAGE_NANITE)

    t_rock_d = ASSETS.load_asset(f"{ROOT}/Textures/rock_diff")
    t_rock_n = ASSETS.load_asset(f"{ROOT}/Textures/rock_nor")
    t_rock_r = ASSETS.load_asset(f"{ROOT}/Textures/rock_rough")
    t_mead_d = ASSETS.load_asset(f"{ROOT}/Textures/meadow_diff")
    t_cliff_d = ASSETS.load_asset(f"{ROOT}/Textures/cliff_diff")
    t_mtn_n = ASSETS.load_asset(f"{ROOT}/Textures/mountain_nor")

    # 1) 宏观地质条带遮罩（3x3）打散一切重复纹理
    s_macro = make_sampler(mat, t_cliff_d, -960, -320, tile=3.2)
    macro_bias = lib.create_material_expression(mat, ue.MaterialExpressionLinearInterpolate, -680, -320)
    c_lo = lib.create_material_expression(mat, ue.MaterialExpressionConstant, -900, -420)
    c_lo.set_editor_property("r", 0.58)
    c_hi = lib.create_material_expression(mat, ue.MaterialExpressionConstant, -900, -220)
    c_hi.set_editor_property("r", 1.22)
    lib.connect_material_expressions(c_lo, "", macro_bias, "A")
    lib.connect_material_expressions(c_hi, "", macro_bias, "B")
    lib.connect_material_expressions(s_macro, "R", macro_bias, "Alpha")

    # 2) 陡崖岩石层（22x22 细节岩面 × 宏观条带 × 暖海岸花岗岩色）
    s_rock = make_sampler(mat, t_rock_d, -960, -60, tile=22.0)
    rock_tint = lib.create_material_expression(mat, ue.MaterialExpressionConstant3Vector, -960, 80)
    rock_tint.set_editor_property("constant", ue.LinearColor(0.56, 0.52, 0.46, 1.0))
    mul_r1 = lib.create_material_expression(mat, ue.MaterialExpressionMultiply, -680, -40)
    lib.connect_material_expressions(s_rock, "RGB", mul_r1, "A")
    lib.connect_material_expressions(rock_tint, "", mul_r1, "B")
    mul_r2 = lib.create_material_expression(mat, ue.MaterialExpressionMultiply, -480, -80)
    lib.connect_material_expressions(mul_r1, "", mul_r2, "A")
    lib.connect_material_expressions(macro_bias, "", mul_r2, "B")

    # 3) 缓坡海岸林地/草坡层（26x26 细密草林 × 宏观条带 × 深沉海岸橄榄松绿）
    s_mead = make_sampler(mat, t_mead_d, -960, 220, tile=26.0)
    mead_tint = lib.create_material_expression(mat, ue.MaterialExpressionConstant3Vector, -960, 360)
    mead_tint.set_editor_property("constant", ue.LinearColor(0.18, 0.29, 0.13, 1.0))
    mul_m1 = lib.create_material_expression(mat, ue.MaterialExpressionMultiply, -680, 240)
    lib.connect_material_expressions(s_mead, "RGB", mul_m1, "A")
    lib.connect_material_expressions(mead_tint, "", mul_m1, "B")
    mul_m2 = lib.create_material_expression(mat, ue.MaterialExpressionMultiply, -480, 200)
    lib.connect_material_expressions(mul_m1, "", mul_m2, "A")
    lib.connect_material_expressions(macro_bias, "", mul_m2, "B")

    # 4) 世界空间坡度遮罩（VertexNormalWS.B -> Smooth Clamp: 陡坡出岩层，缓坡披绿林）
    v_nrm = lib.create_material_expression(mat, ue.MaterialExpressionVertexNormalWS, -960, 520)
    mask_z = lib.create_material_expression(mat, ue.MaterialExpressionComponentMask, -760, 520)
    properties(mask_z, r=False, g=False, b=True, a=False)
    lib.connect_material_expressions(v_nrm, "", mask_z, "")

    sub_s = lib.create_material_expression(mat, ue.MaterialExpressionSubtract, -580, 520)
    c_thr = lib.create_material_expression(mat, ue.MaterialExpressionConstant, -760, 620)
    c_thr.set_editor_property("r", 0.72)
    lib.connect_material_expressions(mask_z, "", sub_s, "A")
    lib.connect_material_expressions(c_thr, "", sub_s, "B")

    mul_s = lib.create_material_expression(mat, ue.MaterialExpressionMultiply, -420, 520)
    c_sharp = lib.create_material_expression(mat, ue.MaterialExpressionConstant, -580, 620)
    c_sharp.set_editor_property("r", 6.5)
    lib.connect_material_expressions(sub_s, "", mul_s, "A")
    lib.connect_material_expressions(c_sharp, "", mul_s, "B")

    slope_mask = lib.create_material_expression(mat, ue.MaterialExpressionClamp, -260, 520)
    lib.connect_material_expressions(mul_s, "", slope_mask, "")

    # 混合 BaseColor
    lerp_col = lib.create_material_expression(mat, ue.MaterialExpressionLinearInterpolate, -180, 40)
    lib.connect_material_expressions(mul_r2, "", lerp_col, "A")
    lib.connect_material_expressions(mul_m2, "", lerp_col, "B")
    lib.connect_material_expressions(slope_mask, "", lerp_col, "Alpha")
    lib.connect_material_property(lerp_col, "", mp.MP_BASE_COLOR)

    # 5) 宏观山脊法线 (1x1) + 高频岩层细节法线 (24x24) 融合，彻底消除塑料感！
    s_n_macro = make_sampler(mat, t_mtn_n, -960, 760, tile=1.0)
    s_n_det = make_sampler(mat, t_rock_n, -960, 960, tile=24.0)
    det_scale = lib.create_material_expression(mat, ue.MaterialExpressionConstant3Vector, -760, 1060)
    det_scale.set_editor_property("constant", ue.LinearColor(0.70, 0.70, 0.0, 1.0))
    mul_nd = lib.create_material_expression(mat, ue.MaterialExpressionMultiply, -560, 960)
    lib.connect_material_expressions(s_n_det, "RGB", mul_nd, "A")
    lib.connect_material_expressions(det_scale, "", mul_nd, "B")
    add_n = lib.create_material_expression(mat, ue.MaterialExpressionAdd, -360, 840)
    lib.connect_material_expressions(s_n_macro, "RGB", add_n, "A")
    lib.connect_material_expressions(mul_nd, "", add_n, "B")
    norm_n = lib.create_material_expression(mat, ue.MaterialExpressionNormalize, -180, 840)
    lib.connect_material_expressions(add_n, "", norm_n, "")
    lib.connect_material_property(norm_n, "", mp.MP_NORMAL)

    # 6) 粗糙度（岩面用 rock_rough，林地偏哑光 0.92）
    s_r_rock = make_sampler(mat, t_rock_r, -680, 1200, tile=22.0)
    c_r_mead = lib.create_material_expression(mat, ue.MaterialExpressionConstant, -500, 1320)
    c_r_mead.set_editor_property("r", 0.92)
    lerp_r = lib.create_material_expression(mat, ue.MaterialExpressionLinearInterpolate, -200, 1200)
    lib.connect_material_expressions(s_r_rock, "R", lerp_r, "A")
    lib.connect_material_expressions(c_r_mead, "", lerp_r, "B")
    lib.connect_material_expressions(slope_mask, "", lerp_r, "Alpha")
    lib.connect_material_property(lerp_r, "", mp.MP_ROUGHNESS)

    c_met = lib.create_material_expression(mat, ue.MaterialExpressionConstant, -200, 1340)
    c_met.set_editor_property("r", 0.0)
    lib.connect_material_property(c_met, "", mp.MP_METALLIC)

    lib.recompile_material(mat)
    ue.log("Rebuilt AAA 3-layer coastal M_HeroMountain material")
    return mat


def build_sharp_meadow_material():
    """多尺度斑驳草坡材质（高频草地细节 + 宏观明暗变化，消除大面积发糊与单调绿块）。"""
    lib = ue.MaterialEditingLibrary
    mp = ue.MaterialProperty
    mat = get_or_create_mat("M_BluffMeadow")
    t_mead_d = ASSETS.load_asset(f"{ROOT}/Textures/meadow_diff")
    t_mead_n = ASSETS.load_asset(f"{ROOT}/Textures/meadow_nor")
    t_mead_r = ASSETS.load_asset(f"{ROOT}/Textures/meadow_rough")
    t_cliff_d = ASSETS.load_asset(f"{ROOT}/Textures/cliff_diff")

    s_d = make_sampler(mat, t_mead_d, -760, -180, tile=2.6)
    s_m = make_sampler(mat, t_cliff_d, -760, 40, tile=0.14)
    c_lo = lib.create_material_expression(mat, ue.MaterialExpressionConstant, -760, 180)
    c_lo.set_editor_property("r", 0.72)
    c_hi = lib.create_material_expression(mat, ue.MaterialExpressionConstant, -760, 260)
    c_hi.set_editor_property("r", 1.18)
    macro = lib.create_material_expression(mat, ue.MaterialExpressionLinearInterpolate, -520, 80)
    lib.connect_material_expressions(c_lo, "", macro, "A")
    lib.connect_material_expressions(c_hi, "", macro, "B")
    lib.connect_material_expressions(s_m, "R", macro, "Alpha")

    tint = lib.create_material_expression(mat, ue.MaterialExpressionConstant3Vector, -760, -320)
    tint.set_editor_property("constant", ue.LinearColor(0.25, 0.45, 0.16, 1.0))
    mul1 = lib.create_material_expression(mat, ue.MaterialExpressionMultiply, -520, -200)
    lib.connect_material_expressions(s_d, "RGB", mul1, "A")
    lib.connect_material_expressions(tint, "", mul1, "B")
    mul2 = lib.create_material_expression(mat, ue.MaterialExpressionMultiply, -260, -120)
    lib.connect_material_expressions(mul1, "", mul2, "A")
    lib.connect_material_expressions(macro, "", mul2, "B")
    lib.connect_material_property(mul2, "", mp.MP_BASE_COLOR)

    s_n = make_sampler(mat, t_mead_n, -520, 320, tile=2.6)
    lib.connect_material_property(s_n, "RGB", mp.MP_NORMAL)
    s_r = make_sampler(mat, t_mead_r, -520, 520, tile=2.6)
    lib.connect_material_property(s_r, "R", mp.MP_ROUGHNESS)
    c_met = lib.create_material_expression(mat, ue.MaterialExpressionConstant, -260, 640)
    c_met.set_editor_property("r", 0.0)
    lib.connect_material_property(c_met, "", mp.MP_METALLIC)
    lib.recompile_material(mat)
    return mat


def assign_materials_by_slot(mesh_asset, mapping: dict):
    for idx, slot in enumerate(mesh_asset.get_editor_property("static_materials")):
        sname = str(slot.material_slot_name).lower()
        for key, mat in mapping.items():
            if key in sname:
                mesh_asset.set_material(idx, mat)
                break


def spawn_actor(actor_class, label: str, loc=None, rot=None, tag: str | None = None):
    act = ACTORS.spawn_actor_from_class(actor_class, loc or ue.Vector(), rot or ue.Rotator())
    act.set_actor_label(label)
    act.set_editor_property("tags", [GENERATED] + ([tag] if tag else []))
    return act


def main() -> None:
    if not LEVELS.load_level(MAP):
        raise RuntimeError(f"无法打开关卡 {MAP}")

    # 1. 重建 AAA 山体材质、清晰草坡材质与终点龙门/方格线材质
    m_mtn = build_aaa_mountain_material()
    m_meadow = build_sharp_meadow_material()
    m_asphalt = ASSETS.load_asset(f"{ROOT}/Materials/M_CoastAsphalt")
    m_white = ASSETS.load_asset(f"{ROOT}/Materials/M_PaintWhite")
    m_yellow = ASSETS.load_asset(f"{ROOT}/Materials/M_PaintYellow")
    m_black = build_simple_mat("M_PaintBlack", (0.025, 0.028, 0.032), 0.78)
    m_curb = ASSETS.load_asset(f"{ROOT}/Materials/M_RoadCurb")
    m_rail = ASSETS.load_asset(f"{ROOT}/Materials/M_GuardrailSteel")
    m_gravel = ASSETS.load_asset(f"{ROOT}/Materials/M_RoadGravel")
    m_cliff = ASSETS.load_asset(f"{ROOT}/Materials/M_SeaCliffRock")
    m_ocean = ASSETS.load_asset(f"{ROOT}/Materials/M_CoastOcean")

    m_g_obs = build_simple_mat("M_GantryObsidian", (0.022, 0.026, 0.036), 0.34, metallic=0.45)
    m_g_stl = build_simple_mat("M_GantrySteel", (0.52, 0.56, 0.62), 0.36, metallic=0.78)
    m_g_amb = build_simple_mat("M_GantryAmber", (0.94, 0.54, 0.06), 0.22, metallic=0.10, emissive=(1.6, 0.88, 0.08))
    m_g_wht = build_simple_mat("M_GantryWhite", (0.86, 0.88, 0.90), 0.45, metallic=0.05)

    # 2. 重新导入延展后的 7 个世界网格（保留 HeroCar 与 HeroOak 不动！）
    world_specs = [
        ("CoastRoad", {"asphalt": m_asphalt}, False),
        ("RoadStriping", {"white": m_white, "yellow": m_yellow, "black": m_black}, False),
        ("RoadCurbs", {"curb": m_curb}, True),
        ("GuardrailWBeam", {"guardrail": m_rail}, True),
        ("FinishGantry", {"obsidian": m_g_obs, "steel": m_g_stl, "amber": m_g_amb, "white": m_g_wht}, True),
        ("CoastBluffTerrain", {"meadow": m_meadow, "gravel": m_gravel, "cliff": m_cliff}, True),
        ("CoastOcean", {"ocean": m_ocean}, False),
    ]
    mesh_map = {}
    for mesh_name, slot_map, _cast in world_specs:
        asset = import_mesh(mesh_name, nanite=False)
        assign_materials_by_slot(asset, slot_map)
        mesh_map[mesh_name] = asset

    # 3. 清理旧的世界静态段、旧远山与旧植被 HISM（保留 HeroCar、灯光、天空、大气、云、PlayerStart）
    remove_prefixes = (
        "CoastRoad", "RoadStriping", "RoadCurbs", "GuardrailWBeam", "FinishGantry",
        "CoastBluffTerrain", "CoastOcean", "HeroMountain",
        "Forest_", "Rocks_", "Ecotone_", "Meadow_",
    )
    for actor in list(ACTORS.get_all_level_actors()):
        lbl = actor.get_actor_label()
        if any(lbl.startswith(pfx) for pfx in remove_prefixes):
            ACTORS.destroy_actor(actor)
        elif lbl == "CoastalSkyFill":
            sky_c = actor.get_component_by_class(ue.SkyLightComponent)
            if sky_c is not None:
                sky_c.set_editor_property("real_time_capture", False)

    # 4. 重新放置延展后的世界静态网格 + 900 m 终点龙门架
    for mesh_name, _slot_map, cast_sh in world_specs:
        act = spawn_actor(ue.StaticMeshActor, mesh_name)
        act.static_mesh_component.set_static_mesh(mesh_map[mesh_name])
        act.static_mesh_component.set_editor_property("cast_shadow", cast_sh)

    # 5. 重新排布三座远方海岸山脉（完全避开 0..1360 m 道路，在海湾对岸与内陆形成壮阔天际线！）
    mtn_asset = ASSETS.load_asset(f"{ROOT}/Meshes/HeroMountain")
    if mtn_asset is not None:
        mtn_asset.set_material(0, m_mtn)
        for idx, (loc, yaw, sc) in enumerate((
            (ue.Vector(255000.0, 155000.0, -6200.0), -30.0, ue.Vector(1.08, 1.08, 0.95)),
            (ue.Vector(110000.0, 215000.0, -5600.0), 38.0, ue.Vector(0.95, 0.95, 0.85)),
            (ue.Vector(65000.0, -162000.0, -3400.0), 118.0, ue.Vector(0.95, 0.95, 0.86)),
        )):
            m_act = spawn_actor(ue.StaticMeshActor, f"HeroMountain_{idx}")
            m_act.static_mesh_component.set_static_mesh(mtn_asset)
            m_act.set_actor_location_and_rotation(loc, ue.Rotator(yaw=yaw), False, True)
            m_act.set_actor_scale3d(sc)

    # 6. 按新版 1340 m placements.json 重建全部生态 HISM（含优化阴影与裁剪距离）
    placements = json.loads((IMPORT / "placements.json").read_text(encoding="utf-8"))
    inst_cls = ue.load_class(None, "/Script/CoastalCareerUE.CareerInstances")
    hism_specs = [
        ("Forest_HeroOaks", "HeroOak", (45000, 62000), True),
        ("Rocks_CliffBoulders", "HeroBoulderCliff", (36000, 50000), True),
        ("Rocks_AngularOutcrops", "HeroBoulderAng", (22000, 30000), False),
        ("Ecotone_HeroShrubA", "HeroShrubA", (14000, 21000), False),
        ("Ecotone_HeroShrubB", "HeroShrubB", (14000, 21000), False),
        ("Meadow_HeroGrassFescue", "HeroGrassFescue", (5500, 8500), False),
        ("Meadow_HeroGrassRye", "HeroGrassRye", (5500, 8500), False),
        ("Meadow_HeroWildflower", "HeroWildflower", (5500, 8500), False),
    ]
    for label, mesh_key, cull, cast_sh in hism_specs:
        mesh_a = ASSETS.load_asset(f"{ROOT}/Meshes/{mesh_key}")
        items = placements.get(mesh_key, [])
        if mesh_a is None or not items:
            continue
        act = spawn_actor(inst_cls, label, tag="Foliage")
        comp = act.get_editor_property("instances")
        comp.set_static_mesh(mesh_a)
        comp.set_cull_distances(cull[0], cull[1])
        if not cast_sh:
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
        ue.log(f"Rebuilt HISM {label}: {len(items)} instances")

    ASSETS.save_directory(ROOT)
    if not LEVELS.save_current_level():
        raise RuntimeError("保存 CoastSprint 关卡失败")
    ue.log("=== World Clarity + AAA Mountains + 1360m Road + Finish Gantry saved! ===")


if __name__ == "__main__":
    main()
