"""在 Unreal Engine 5.8 Editor 中批量导入全部 8 款车库车辆（Body + 4 独立车轮）与动态车漆/精细 PBR 材质。

运行方式：
  D:\\UE_5.8\\Engine\\Binaries\\Win64\\UnrealEditor-Cmd.exe ^
    B:\\CoastalDriveUE5\\CoastalCareerUE.uproject ^
    -ExecutePythonScript=B:\\CoastalDriveUE5\\Tools\\import_all_vehicles.py ^
    -unattended -nop4 -nosplash -NullRHI
"""

from __future__ import annotations

import json
from pathlib import Path

import unreal as ue

ROOT = "/Game/CoastSprint"
VEH_ROOT = f"{ROOT}/Vehicles"
MAT_ROOT = f"{VEH_ROOT}/Materials"
MAP = f"{ROOT}/CoastSprint"

PROJECT_DIR = Path(ue.Paths.convert_relative_path_to_full(ue.Paths.project_dir()))
IMPORT_DIR = PROJECT_DIR / "Import" / "Vehicles"
MANIFEST_PATH = PROJECT_DIR / "Content" / "Data" / "vehicles_manifest.json"

ASSETS = ue.get_editor_subsystem(ue.EditorAssetSubsystem)
ACTORS = ue.get_editor_subsystem(ue.EditorActorSubsystem)
LEVELS = ue.get_editor_subsystem(ue.LevelEditorSubsystem)
ASSET_TOOLS = ue.AssetToolsHelpers.get_asset_tools()


def get_or_create_mat(name: str, folder: str = MAT_ROOT):
    full = f"{folder}/{name}"
    mat = ASSETS.load_asset(full) if ASSETS.does_asset_exist(full) else None
    if mat is None:
        mat = ASSET_TOOLS.create_asset(name, folder, ue.Material, ue.MaterialFactoryNew())
    ue.MaterialEditingLibrary.delete_all_material_expressions(mat)
    return mat


def build_simple_mat(
    name: str,
    color: tuple[float, float, float],
    roughness: float,
    metallic: float = 0.0,
    specular: float = 0.5,
    emissive: tuple[float, float, float] | None = None,
):
    lib = ue.MaterialEditingLibrary
    mp = ue.MaterialProperty
    mat = get_or_create_mat(name)

    c = lib.create_material_expression(mat, ue.MaterialExpressionConstant3Vector, -360, -100)
    c.set_editor_property("constant", ue.LinearColor(*color, 1.0))
    lib.connect_material_property(c, "", mp.MP_BASE_COLOR)

    m = lib.create_material_expression(mat, ue.MaterialExpressionConstant, -360, 60)
    m.set_editor_property("r", float(metallic))
    lib.connect_material_property(m, "", mp.MP_METALLIC)

    r = lib.create_material_expression(mat, ue.MaterialExpressionConstant, -360, 160)
    r.set_editor_property("r", float(roughness))
    lib.connect_material_property(r, "", mp.MP_ROUGHNESS)

    s = lib.create_material_expression(mat, ue.MaterialExpressionConstant, -360, 260)
    s.set_editor_property("r", float(specular))
    lib.connect_material_property(s, "", mp.MP_SPECULAR)

    if emissive is not None:
        e = lib.create_material_expression(mat, ue.MaterialExpressionConstant3Vector, -360, 360)
        e.set_editor_property("constant", ue.LinearColor(*emissive, 1.0))
        lib.connect_material_property(e, "", mp.MP_EMISSIVE_COLOR)

    lib.recompile_material(mat)
    return mat


def build_translucent_lens_mat(name: str):
    """构建高通透水晶前大灯罩材质，完整透出 BMW 天使眼与 Porsche 930 经典圆灯内腔。"""
    lib = ue.MaterialEditingLibrary
    mp = ue.MaterialProperty
    mat = get_or_create_mat(name)
    mat.set_editor_property("blend_mode", ue.BlendMode.BLEND_TRANSLUCENT)
    mat.set_editor_property("translucency_lighting_mode", ue.TranslucencyLightingMode.TLM_SURFACE)

    c = lib.create_material_expression(mat, ue.MaterialExpressionConstant3Vector, -360, -100)
    c.set_editor_property("constant", ue.LinearColor(0.85, 0.90, 0.95, 1.0))
    lib.connect_material_property(c, "", mp.MP_BASE_COLOR)

    op = lib.create_material_expression(mat, ue.MaterialExpressionConstant, -360, 40)
    op.set_editor_property("r", 0.16)
    lib.connect_material_property(op, "", mp.MP_OPACITY)

    r = lib.create_material_expression(mat, ue.MaterialExpressionConstant, -360, 140)
    r.set_editor_property("r", 0.04)
    lib.connect_material_property(r, "", mp.MP_ROUGHNESS)

    s = lib.create_material_expression(mat, ue.MaterialExpressionConstant, -360, 240)
    s.set_editor_property("r", 0.95)
    lib.connect_material_property(s, "", mp.MP_SPECULAR)

    lib.recompile_material(mat)
    return mat


def build_dynamic_paint_mat(name: str, folder: str = MAT_ROOT, ao_tex=None):
    """构建带 PaintColor VectorParameter（可选叠乘车身 AO 贴图）的金属清漆车漆材质。"""
    lib = ue.MaterialEditingLibrary
    mp = ue.MaterialProperty
    mat = get_or_create_mat(name, folder)

    pcol = lib.create_material_expression(mat, ue.MaterialExpressionVectorParameter, -520, -140)
    pcol.set_editor_property("parameter_name", "PaintColor")
    pcol.set_editor_property("default_value", ue.LinearColor(0.57, 0.007, 0.004, 1.0))

    if ao_tex is not None:
        tex_n = lib.create_material_expression(mat, ue.MaterialExpressionTextureSample, -520, 60)
        tex_n.set_editor_property("texture", ao_tex)
        tex_n.set_editor_property("sampler_type", ue.MaterialSamplerType.SAMPLERTYPE_COLOR)
        mul = lib.create_material_expression(mat, ue.MaterialExpressionMultiply, -240, -60)
        lib.connect_material_expressions(pcol, "", mul, "A")
        lib.connect_material_expressions(tex_n, "RGB", mul, "B")
        lib.connect_material_property(mul, "", mp.MP_BASE_COLOR)
    else:
        lib.connect_material_property(pcol, "", mp.MP_BASE_COLOR)

    met = lib.create_material_expression(mat, ue.MaterialExpressionConstant, -320, 220)
    met.set_editor_property("r", 0.62)
    lib.connect_material_property(met, "", mp.MP_METALLIC)

    rgh = lib.create_material_expression(mat, ue.MaterialExpressionConstant, -320, 320)
    rgh.set_editor_property("r", 0.14)
    lib.connect_material_property(rgh, "", mp.MP_ROUGHNESS)

    spec = lib.create_material_expression(mat, ue.MaterialExpressionConstant, -320, 420)
    spec.set_editor_property("r", 0.72)
    lib.connect_material_property(spec, "", mp.MP_SPECULAR)

    lib.recompile_material(mat)
    return mat


def import_texture_file(src_path: Path, dest_folder: str, name: str):
    task = ue.AssetImportTask()
    for key, val in {
        "filename": str(src_path),
        "destination_path": dest_folder,
        "destination_name": name,
        "automated": True,
        "replace_existing": True,
        "save": False,
    }.items():
        task.set_editor_property(key, val)
    ASSET_TOOLS.import_asset_tasks([task])
    asset = ASSETS.load_asset(f"{dest_folder}/{name}")
    if asset is None:
        raise RuntimeError(f"贴图导入失败: {src_path}")
    return asset


def import_fbx_mesh(src_fbx: Path, dest_folder: str, name: str, *, import_mats: bool = True):
    options = ue.FbxImportUI()
    options.set_editor_property("automated_import_should_detect_type", False)
    options.set_editor_property("mesh_type_to_import", ue.FBXImportType.FBXIT_STATIC_MESH)
    options.set_editor_property("import_mesh", True)
    options.set_editor_property("import_materials", import_mats)
    options.set_editor_property("import_textures", import_mats)
    sdata = options.static_mesh_import_data
    for key, val in {
        "combine_meshes": True,
        "auto_generate_collision": False,
        "build_nanite": False,
        "force_front_x_axis": False,
        "convert_scene": True,
        "convert_scene_unit": True,
        "transform_vertex_to_absolute": True,
        "normal_import_method": ue.FBXNormalImportMethod.FBXNIM_IMPORT_NORMALS_AND_TANGENTS,
    }.items():
        sdata.set_editor_property(key, val)

    task = ue.AssetImportTask()
    for key, val in {
        "filename": str(src_fbx),
        "destination_path": dest_folder,
        "destination_name": name,
        "automated": True,
        "replace_existing": True,
        "save": False,
        "options": options,
    }.items():
        task.set_editor_property(key, val)
    ASSET_TOOLS.import_asset_tasks([task])
    asset = ASSETS.load_asset(f"{dest_folder}/{name}")
    if asset is None:
        raise RuntimeError(f"FBX 导入失败: {src_fbx}")
    return asset


def apply_vehicle_materials(asset_name: str, mesh_asset, paint_mat, lib_mats: dict) -> None:
    """按车型与槽名精确覆盖车漆、玻璃、发光灯具、轮毂、橡胶与纯色塑料件；保留原生高精度贴图槽。"""
    slots = mesh_asset.get_editor_property("static_materials")
    for idx, slot in enumerate(slots):
        sname = str(slot.material_slot_name)
        low = sname.lower().strip()
        norm = low.replace(" ", "").replace("_", "")

        # 1. 所有车的动态车漆槽统一替换（支持运行时 5 色金属清漆切换）
        if "carbodypaint" in norm or "bodypaint" in norm or norm == "paint":
            mesh_asset.set_material(idx, paint_mat)
            continue

        # 2. 按车型精确调校关键材质槽
        if asset_name == "Car_GR86":
            if low == "wind1mtl":
                mesh_asset.set_material(idx, lib_mats["glass"])
            elif low == "ln4mtl":
                mesh_asset.set_material(idx, lib_mats["tail"])
            elif low in ("body0451mtl", "wheel0041mtl"):
                mesh_asset.set_material(idx, lib_mats["trim"])
            elif low.startswith("wheel0051mtl"):
                mesh_asset.set_material(idx, lib_mats["alloy_dark"])

        elif asset_name == "Car_SubaruBRZ":
            if "glass" in low:
                mesh_asset.set_material(idx, lib_mats["glass"])

        elif asset_name == "Car_HyundaiI20":
            if low == "glass":
                mesh_asset.set_material(idx, lib_mats["glass"])
            elif "caliper" in low:
                mesh_asset.set_material(idx, lib_mats["caliper"])

        elif asset_name == "Car_LotusElise":
            # 纯 PBR 无贴图高模，全部 11 槽精细赋材
            if "glass" in low:
                mesh_asset.set_material(idx, lib_mats["glass"])
            elif "headlamp" in low:
                mesh_asset.set_material(idx, lib_mats["head"])
            elif "tail" in low:
                mesh_asset.set_material(idx, lib_mats["tail"])
            elif "amber" in low:
                mesh_asset.set_material(idx, lib_mats["amber"])
            elif "mirror" in low:
                mesh_asset.set_material(idx, lib_mats["mirror"])
            elif "alloy" in low or "hub" in low:
                mesh_asset.set_material(idx, lib_mats["alloy_silver"])
            elif "tire" in low:
                mesh_asset.set_material(idx, lib_mats["tire"])
            elif "upholstery" in low or "plate" in low:
                mesh_asset.set_material(idx, lib_mats["trim"])

        elif asset_name == "Car_CoastalGT":
            if "paint 2" in low or "paint2" in low:
                mesh_asset.set_material(idx, lib_mats["carbon"])
            elif low == "glass":
                mesh_asset.set_material(idx, lib_mats["glass"])
            elif low == "headlight":
                mesh_asset.set_material(idx, lib_mats["head"])
            elif low == "brakelight":
                mesh_asset.set_material(idx, lib_mats["tail"])
            elif low == "signallight":
                mesh_asset.set_material(idx, lib_mats["amber"])
            elif low == "mirror":
                mesh_asset.set_material(idx, lib_mats["mirror"])
            elif low == "rim2":
                mesh_asset.set_material(idx, lib_mats["alloy_silver"])
            elif low == "rim1":
                mesh_asset.set_material(idx, lib_mats["alloy_dark"])
            elif low == "disc":
                mesh_asset.set_material(idx, lib_mats["alloy_silver"])
            elif low == "brake":
                mesh_asset.set_material(idx, lib_mats["caliper"])
            elif low == "tiretread":
                mesh_asset.set_material(idx, lib_mats["tire"])
            elif low in ("material_2", "panel sides", "interior 1", "interior 2", "floormat", "dashboard", "mechanical"):
                mesh_asset.set_material(idx, lib_mats["trim"])
            elif low == "hardware":
                mesh_asset.set_material(idx, lib_mats["chrome"])

        elif asset_name == "Car_BMW1M":
            # 纯 PBR 无贴图高模，全部 16 槽精细赋材
            if "angeleye" in norm:
                mesh_asset.set_material(idx, lib_mats["head"])
            elif "tail" in low:
                mesh_asset.set_material(idx, lib_mats["tail"])
            elif "headlightglass" in norm:
                mesh_asset.set_material(idx, lib_mats["glass_clear"])
            elif "glass" in low:
                mesh_asset.set_material(idx, lib_mats["glass"])
            elif "chrome" in low:
                mesh_asset.set_material(idx, lib_mats["chrome"])
            elif "brake" in low:
                mesh_asset.set_material(idx, lib_mats["alloy_silver"])
            elif "tire" in low:
                mesh_asset.set_material(idx, lib_mats["tire"])
            elif any(k in low for k in ("black", "interior", "material", "matte")):
                mesh_asset.set_material(idx, lib_mats["trim"])

        elif asset_name == "Car_SubaruWRX":
            if low == "glass":
                mesh_asset.set_material(idx, lib_mats["glass"])
            elif "gold" in low:
                mesh_asset.set_material(idx, lib_mats["alloy_gold"])
            elif "tire" in low:
                mesh_asset.set_material(idx, lib_mats["tire"])

        elif asset_name == "Car_Porsche930":
            if low == "glass":
                mesh_asset.set_material(idx, lib_mats["glass"])
            elif "refraction" in low:
                mesh_asset.set_material(idx, lib_mats["glass_clear"])
            elif low == "black":
                mesh_asset.set_material(idx, lib_mats["trim"])


def main() -> None:
    if not MANIFEST_PATH.is_file():
        raise FileNotFoundError(f"缺少车辆清单: {MANIFEST_PATH}")
    manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    vehicles = manifest.get("vehicles", [])
    if not vehicles:
        raise RuntimeError("vehicles_manifest.json 中无车辆条目")

    # 1. 构建共享车漆与精细 PBR 材质库
    base_paint = build_dynamic_paint_mat("M_CarBodyPaint_Base", MAT_ROOT, ao_tex=None)
    lib_mats = {
        "glass": build_simple_mat("M_CarGlass_Tinted", (0.014, 0.022, 0.032), 0.05, metallic=0.22, specular=0.85),
        "glass_clear": build_translucent_lens_mat("M_CarGlass_Clear"),
        "trim": build_simple_mat("M_CarTrim_Dark", (0.022, 0.024, 0.028), 0.42, metallic=0.12),
        "carbon": build_simple_mat("M_CarTrim_Carbon", (0.032, 0.035, 0.040), 0.26, metallic=0.45),
        "tire": build_simple_mat("M_CarTire_Rubber", (0.018, 0.019, 0.021), 0.76, metallic=0.0, specular=0.25),
        "chrome": build_simple_mat("M_CarChrome", (0.82, 0.84, 0.86), 0.10, metallic=0.95, specular=0.90),
        "alloy_silver": build_simple_mat("M_CarAlloy_Silver", (0.56, 0.58, 0.62), 0.22, metallic=0.88),
        "alloy_dark": build_simple_mat("M_CarAlloy_Dark", (0.055, 0.058, 0.064), 0.24, metallic=0.82),
        "alloy_gold": build_simple_mat("M_CarAlloy_Gold", (0.58, 0.36, 0.09), 0.22, metallic=0.88),
        "caliper": build_simple_mat("M_CarCaliper_Red", (0.68, 0.03, 0.02), 0.28, metallic=0.25),
        "head": build_simple_mat("M_CarHeadlight_Glow", (0.95, 0.96, 1.0), 0.08, metallic=0.1, emissive=(1.5, 1.55, 1.7)),
        "tail": build_simple_mat("M_CarTaillight_Glow", (0.72, 0.018, 0.012), 0.12, metallic=0.1, emissive=(1.35, 0.03, 0.02)),
        "amber": build_simple_mat("M_CarAmber_Glow", (0.82, 0.34, 0.02), 0.14, metallic=0.1, emissive=(1.1, 0.42, 0.03)),
        "mirror": build_simple_mat("M_CarMirror", (0.92, 0.94, 0.96), 0.03, metallic=0.98),
    }

    # 2. 仅更新共享材质库时跳过 FBX 重导，秒级完成
    import os
    if os.environ.get("VEH_MATS_ONLY") == "1":
        ASSETS.save_directory(MAT_ROOT)
        ue.log("=== Updated shared vehicle materials (VEH_MATS_ONLY=1) & saved! ===")
        return

    # 2. 逐车导入 Body + 4 Wheels 并赋材
    gr86_body_mesh = None
    for entry in vehicles:
        asset_name = entry["asset_name"]
        ue_dir = f"{VEH_ROOT}/{asset_name}"
        src_dir = IMPORT_DIR / asset_name
        ue.log(f"\n=== Importing {asset_name} ({entry['display_name']}) ===")

        paint_mat = base_paint
        ao_rel = entry.get("paint_ao_rel")
        if ao_rel:
            ao_path = IMPORT_DIR / ao_rel
            if ao_path.is_file():
                ao_tex = import_texture_file(ao_path, ue_dir, f"T_{asset_name}_BodyAO")
                paint_mat = build_dynamic_paint_mat(f"M_{asset_name}_BodyPaint", ue_dir, ao_tex=ao_tex)
                ue.log(f"  Built AO-multiplied dynamic paint material -> M_{asset_name}_BodyPaint")

        parts = ["Body", "WheelFL", "WheelFR", "WheelRL", "WheelRR"]
        for part in parts:
            fbx_file = src_dir / f"{asset_name}_{part}.fbx"
            mesh_name = f"SM_{asset_name}_{part}"
            mesh_asset = import_fbx_mesh(fbx_file, ue_dir, mesh_name, import_mats=True)
            apply_vehicle_materials(asset_name, mesh_asset, paint_mat, lib_mats)
            ue.log(f"  [OK] {ue_dir}/{mesh_name} (slots={len(mesh_asset.get_editor_property('static_materials'))})")
            if asset_name == "Car_GR86" and part == "Body":
                gr86_body_mesh = mesh_asset

    # 3. 同步更新 CoastSprint 关卡中默认 HeroCar 的初始 Body 网格（四轮在运行时由 GameMode 动态挂载）
    if LEVELS.load_level(MAP):
        if gr86_body_mesh is not None:
            for actor in ACTORS.get_all_level_actors():
                if actor.get_actor_label() == "HeroCar":
                    actor.static_mesh_component.set_static_mesh(gr86_body_mesh)
                    ue.log("Updated default HeroCar actor mesh -> SM_Car_GR86_Body")
        ASSETS.save_directory(VEH_ROOT)
        ASSETS.save_directory(ROOT)
        if not LEVELS.save_current_level():
            raise RuntimeError("保存 CoastSprint 关卡失败")
    else:
        ASSETS.save_directory(VEH_ROOT)
        raise RuntimeError(f"无法打开关卡 {MAP}")

    ue.log(f"=== All {len(vehicles)} vehicles imported & saved successfully! ===")


if __name__ == "__main__":
    main()
