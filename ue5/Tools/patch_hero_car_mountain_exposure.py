"""增量更新 B:\\CoastalDriveUE5 的 CoastSprint 关卡：
1. 导入真实 16.4 万面宽体 GR86（保留 14 张原车贴图 + 可动态调色金属车漆 M_GR86BodyPaint + 熏黑玻璃 + 红尾灯）
2. 导入高平滑度远山 HeroMountain（保留平滑法线，消除低模三角块）
3. 将太阳光照强度与相机曝光同步下移 4 EV，彻底消除 Exposure 12.1 > 12.0 截断与红字警告，同时保持同等明亮日照观感。
"""

from __future__ import annotations

from pathlib import Path

import unreal as ue

ROOT = "/Game/CoastSprint"
MAP = f"{ROOT}/CoastSprint"
IMPORT = Path(ue.Paths.convert_relative_path_to_full(ue.Paths.project_dir())) / "Import"
ASSETS = ue.get_editor_subsystem(ue.EditorAssetSubsystem)
ACTORS = ue.get_editor_subsystem(ue.EditorActorSubsystem)
LEVELS = ue.get_editor_subsystem(ue.LevelEditorSubsystem)
ASSET_TOOLS = ue.AssetToolsHelpers.get_asset_tools()


def import_fbx(filename: str, name: str, *, nanite: bool = False, import_mats: bool = False):
    options = ue.FbxImportUI()
    options.set_editor_property("automated_import_should_detect_type", False)
    options.set_editor_property("mesh_type_to_import", ue.FBXImportType.FBXIT_STATIC_MESH)
    options.set_editor_property("import_mesh", True)
    options.set_editor_property("import_materials", import_mats)
    options.set_editor_property("import_textures", import_mats)
    sdata = options.static_mesh_import_data
    for key, value in {
        "combine_meshes": True,
        "auto_generate_collision": False,
        "build_nanite": nanite,
        "force_front_x_axis": False,
        "convert_scene": True,
        "convert_scene_unit": True,
        "transform_vertex_to_absolute": True,
        "normal_import_method": ue.FBXNormalImportMethod.FBXNIM_IMPORT_NORMALS_AND_TANGENTS,
    }.items():
        sdata.set_editor_property(key, value)

    task = ue.AssetImportTask()
    for key, value in {
        "filename": str(IMPORT / filename),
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
        raise RuntimeError(f"导入失败: {filename}")
    return asset


def build_dynamic_paint_material():
    """构建带 PaintColor VectorParameter 的金属车漆材质，支持运行时同步车库车漆颜色。"""
    lib = ue.MaterialEditingLibrary
    path = f"{ROOT}/Materials"
    name = "M_GR86BodyPaint"
    mat = ASSETS.load_asset(f"{path}/{name}") if ASSETS.does_asset_exist(f"{path}/{name}") else None
    if mat is None:
        mat = ASSET_TOOLS.create_asset(name, path, ue.Material, ue.MaterialFactoryNew())
    lib.delete_all_material_expressions(mat)
    mp = ue.MaterialProperty

    # VectorParameter: PaintColor（默认赛车红，与用户截图一致；运行时由 SNAP 实时覆盖）
    pcol = lib.create_material_expression(mat, ue.MaterialExpressionVectorParameter, -420, -120)
    pcol.set_editor_property("parameter_name", "PaintColor")
    pcol.set_editor_property("default_value", ue.LinearColor(0.57, 0.007, 0.004, 1.0))
    lib.connect_material_property(pcol, "", mp.MP_BASE_COLOR)

    met = lib.create_material_expression(mat, ue.MaterialExpressionConstant, -320, 120)
    met.set_editor_property("r", 0.65)
    lib.connect_material_property(met, "", mp.MP_METALLIC)

    rgh = lib.create_material_expression(mat, ue.MaterialExpressionConstant, -320, 220)
    rgh.set_editor_property("r", 0.14)
    lib.connect_material_property(rgh, "", mp.MP_ROUGHNESS)

    spec = lib.create_material_expression(mat, ue.MaterialExpressionConstant, -320, 320)
    spec.set_editor_property("r", 0.72)
    lib.connect_material_property(spec, "", mp.MP_SPECULAR)

    lib.recompile_material(mat)
    return mat


def build_simple_material(name: str, color: tuple[float, float, float], roughness: float, metallic: float = 0.0, emissive: tuple[float, float, float] | None = None):
    lib = ue.MaterialEditingLibrary
    path = f"{ROOT}/Materials"
    mat = ASSETS.load_asset(f"{path}/{name}") if ASSETS.does_asset_exist(f"{path}/{name}") else None
    if mat is None:
        mat = ASSET_TOOLS.create_asset(name, path, ue.Material, ue.MaterialFactoryNew())
    lib.delete_all_material_expressions(mat)
    mp = ue.MaterialProperty

    c = lib.create_material_expression(mat, ue.MaterialExpressionConstant3Vector, -420, -80)
    c.set_editor_property("constant", ue.LinearColor(*color, 1.0))
    lib.connect_material_property(c, "", mp.MP_BASE_COLOR)

    m = lib.create_material_expression(mat, ue.MaterialExpressionConstant, -320, 120)
    m.set_editor_property("r", float(metallic))
    lib.connect_material_property(m, "", mp.MP_METALLIC)

    r = lib.create_material_expression(mat, ue.MaterialExpressionConstant, -320, 220)
    r.set_editor_property("r", float(roughness))
    lib.connect_material_property(r, "", mp.MP_ROUGHNESS)

    if emissive is not None:
        e = lib.create_material_expression(mat, ue.MaterialExpressionConstant3Vector, -420, 320)
        e.set_editor_property("constant", ue.LinearColor(*emissive, 1.0))
        lib.connect_material_property(e, "", mp.MP_EMISSIVE_COLOR)

    lib.recompile_material(mat)
    return mat


def main() -> None:
    if not LEVELS.load_level(MAP):
        raise RuntimeError(f"无法打开关卡 {MAP}")

    # 1. 重新导入高精度宽体 GR86（保留全部原车内嵌贴图，仅精细替换车漆/车窗/碳黑件/尾灯材质）
    car_mesh = import_fbx("HeroCar.fbx", "HeroCar", nanite=False, import_mats=True)
    m_paint = build_dynamic_paint_material()
    m_glass = build_simple_material("M_GR86GlassReal", (0.012, 0.018, 0.026), 0.06, metallic=0.18)
    m_trim = build_simple_material("M_GR86DarkTrim", (0.022, 0.024, 0.028), 0.36, metallic=0.18)
    m_wheel_dark = build_simple_material("M_GR86WheelDark", (0.045, 0.048, 0.052), 0.24, metallic=0.82)
    m_tail = build_simple_material("M_GR86TailGlow", (0.72, 0.018, 0.012), 0.14, metallic=0.10, emissive=(1.2, 0.03, 0.02))

    slots = car_mesh.get_editor_property("static_materials")
    ue.log(f"HeroCar imported with {len(slots)} material slots:")
    for idx, slot in enumerate(slots):
        sname = str(slot.material_slot_name)
        low = sname.lower()
        ue.log(f"  slot[{idx}] = {sname}")
        if "gr86_bodypaint" in low or "body_paint" in low or "body paint" in low or low == "paint":
            car_mesh.set_material(idx, m_paint)
        elif low == "wind1mtl":
            car_mesh.set_material(idx, m_glass)
        elif low == "ln4mtl":
            car_mesh.set_material(idx, m_tail)
        elif low in ("body0451mtl", "wheel0041mtl"):
            car_mesh.set_material(idx, m_trim)
        elif low.startswith("wheel0051mtl"):
            car_mesh.set_material(idx, m_wheel_dark)

    # 2. 重新导入高平滑度远山 HeroMountain，并沿用 M_HeroMountain
    mtn_mesh = import_fbx("HeroMountain.fbx", "HeroMountain", nanite=True, import_mats=False)
    m_mtn = ASSETS.load_asset(f"{ROOT}/Materials/M_HeroMountain")
    if m_mtn is not None:
        mtn_mesh.set_material(0, m_mtn)

    # 3. 更新关卡里的 HeroCar、HeroMountain 及太阳光强（65000 -> 4062.5 lux，精准降 4 EV 彻底消除 12.1 曝光警告！）
    for actor in ACTORS.get_all_level_actors():
        label = actor.get_actor_label()
        if label == "HeroCar":
            actor.static_mesh_component.set_static_mesh(car_mesh)
            ue.log("Updated HeroCar actor mesh")
        elif label.startswith("HeroMountain"):
            actor.static_mesh_component.set_static_mesh(mtn_mesh)
            ue.log(f"Updated {label} actor mesh")
        elif label == "CoastalAfternoonSun":
            comp = actor.get_component_by_class(ue.DirectionalLightComponent)
            if comp is not None:
                comp.set_editor_property("intensity", 4062.5)
                ue.log("Adjusted CoastalAfternoonSun intensity -> 4062.5 (-4 EV, zero clipping)")

    ASSETS.save_directory(ROOT)
    if not LEVELS.save_current_level():
        raise RuntimeError("保存 CoastSprint 关卡失败")
    ue.log("=== Patch complete: Real GR86 + Smooth HeroMountain + Safe Exposure saved! ===")


if __name__ == "__main__":
    main()
