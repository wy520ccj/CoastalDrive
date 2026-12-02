"""在 Unreal Engine 5.8 Editor 中导入升级版 GT 跑车 3D 驾驶舱资产与完整 PBR 纹理材质。

资产目标目录：/Game/CoastSprint/Vehicles/Cockpit/
  - SM_Cockpit_Shell          一体化流线皮革仪表罩 + 层次中控 + 2K 双圆仪表盘 + 中控大屏 + 细 A 柱 + 后视镜 + 引擎盖
  - SM_Cockpit_SteeringWheel  独立高精度 D 型运动方向盘 + 金属换挡拨片
  - SM_Cockpit_Needle         独立 3D 发光红色仪表指针
  - 2K 仪表盘/中控屏贴图 + 4 套 1K 无缝内饰 PBR 法线/粗糙度贴图

运行方式：
  D:\\UE_5.8\\Engine\\Binaries\\Win64\\UnrealEditor-Cmd.exe ^
    "B:\\AI agent\\CoastalDriveUE5\\CoastalCareerUE.uproject" ^
    -ExecutePythonScript="B:\\AI agent\\CoastalDriveUE5\\Tools\\import_cockpit_assets.py" ^
    -unattended -nop4 -nosplash -NullRHI
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import unreal as ue

COCKPIT_ROOT = "/Game/CoastSprint/Vehicles/Cockpit"
MAT_ROOT = f"{COCKPIT_ROOT}/Materials"
TEX_ROOT = f"{COCKPIT_ROOT}/Textures"
CAR_PAINT_MAT_PATH = "/Game/CoastSprint/Vehicles/Materials/M_CarBodyPaint_Base"

PROJECT_DIR = Path(ue.Paths.convert_relative_path_to_full(ue.Paths.project_dir()))
IMPORT_DIR = PROJECT_DIR / "Import" / "Cockpit"

ASSETS = ue.get_editor_subsystem(ue.EditorAssetSubsystem)
ASSET_TOOLS = ue.AssetToolsHelpers.get_asset_tools()
LIB = ue.MaterialEditingLibrary
MP = ue.MaterialProperty


def get_or_create_mat(name: str):
    full = f"{MAT_ROOT}/{name}"
    mat = ASSETS.load_asset(full) if ASSETS.does_asset_exist(full) else None
    if mat is None:
        mat = ASSET_TOOLS.create_asset(name, MAT_ROOT, ue.Material, ue.MaterialFactoryNew())
    return mat


def _sample(mat, tex, x: int, y: int, tile: float = 1.0):
    n = LIB.create_material_expression(mat, ue.MaterialExpressionTextureSample, x, y)
    n.set_editor_property("texture", tex)
    stype = (
        ue.MaterialSamplerType.SAMPLERTYPE_NORMAL
        if tex.compression_settings == ue.TextureCompressionSettings.TC_NORMALMAP
        else (
            ue.MaterialSamplerType.SAMPLERTYPE_COLOR
            if tex.srgb
            else ue.MaterialSamplerType.SAMPLERTYPE_LINEAR_COLOR
        )
    )
    n.set_editor_property("sampler_type", stype)
    if abs(tile - 1.0) > 1e-4:
        tc = LIB.create_material_expression(mat, ue.MaterialExpressionTextureCoordinate, x - 220, y)
        tc.set_editor_property("u_tiling", float(tile))
        tc.set_editor_property("v_tiling", float(tile))
        LIB.connect_material_expressions(tc, "", n, "UVs")
    return n


def build_pbr_mat(
    name: str,
    base_color: tuple[float, float, float],
    roughness: float,
    metallic: float = 0.0,
    specular: float = 0.5,
    emissive: tuple[float, float, float] | None = None,
    two_sided: bool = True,
    diff_tex=None,
    nor_tex=None,
    rough_tex=None,
    tile: float = 1.0,
):
    mat = get_or_create_mat(name)
    mat.set_editor_property("two_sided", bool(two_sided))

    if diff_tex is not None:
        sd = _sample(mat, diff_tex, -620, -140, tile=tile)
        tint = LIB.create_material_expression(mat, ue.MaterialExpressionConstant3Vector, -620, -320)
        tint.set_editor_property("constant", ue.LinearColor(*base_color, 1.0))
        mul = LIB.create_material_expression(mat, ue.MaterialExpressionMultiply, -320, -180)
        LIB.connect_material_expressions(sd, "RGB", mul, "A")
        LIB.connect_material_expressions(tint, "", mul, "B")
        LIB.connect_material_property(mul, "", MP.MP_BASE_COLOR)
    else:
        c = LIB.create_material_expression(mat, ue.MaterialExpressionConstant3Vector, -360, -120)
        c.set_editor_property("constant", ue.LinearColor(*base_color, 1.0))
        LIB.connect_material_property(c, "", MP.MP_BASE_COLOR)

    m = LIB.create_material_expression(mat, ue.MaterialExpressionConstant, -360, 40)
    m.set_editor_property("r", float(metallic))
    LIB.connect_material_property(m, "", MP.MP_METALLIC)

    if rough_tex is not None:
        sr = _sample(mat, rough_tex, -620, 140, tile=tile)
        LIB.connect_material_property(sr, "R", MP.MP_ROUGHNESS)
    else:
        r = LIB.create_material_expression(mat, ue.MaterialExpressionConstant, -360, 140)
        r.set_editor_property("r", float(roughness))
        LIB.connect_material_property(r, "", MP.MP_ROUGHNESS)

    s = LIB.create_material_expression(mat, ue.MaterialExpressionConstant, -360, 240)
    s.set_editor_property("r", float(specular))
    LIB.connect_material_property(s, "", MP.MP_SPECULAR)

    if nor_tex is not None:
        sn = _sample(mat, nor_tex, -620, 340, tile=tile)
        LIB.connect_material_property(sn, "RGB", MP.MP_NORMAL)

    if emissive is not None:
        e = LIB.create_material_expression(mat, ue.MaterialExpressionConstant3Vector, -360, 420)
        e.set_editor_property("constant", ue.LinearColor(*emissive, 1.0))
        LIB.connect_material_property(e, "", MP.MP_EMISSIVE_COLOR)

    LIB.recompile_material(mat)
    ASSETS.save_asset(f"{MAT_ROOT}/{name}", only_if_is_dirty=False)
    return mat


def build_emissive_screen_mat(name: str, tex_asset, emissive_boost: float = 1.75, roughness: float = 0.12):
    """构建带微光泽抗反光玻璃质感的高清自发光仪表盘/中控屏材质。"""
    mat = get_or_create_mat(name)
    mat.set_editor_property("two_sided", True)

    tex = LIB.create_material_expression(mat, ue.MaterialExpressionTextureSample, -580, -40)
    tex.set_editor_property("texture", tex_asset)
    tex.set_editor_property("sampler_type", ue.MaterialSamplerType.SAMPLERTYPE_COLOR)

    base_mul = LIB.create_material_expression(mat, ue.MaterialExpressionMultiply, -280, -140)
    base_k = LIB.create_material_expression(mat, ue.MaterialExpressionConstant, -480, -200)
    base_k.set_editor_property("r", 0.14)
    LIB.connect_material_expressions(tex, "RGB", base_mul, "A")
    LIB.connect_material_expressions(base_k, "", base_mul, "B")
    LIB.connect_material_property(base_mul, "", MP.MP_BASE_COLOR)

    em_mul = LIB.create_material_expression(mat, ue.MaterialExpressionMultiply, -280, 120)
    em_k = LIB.create_material_expression(mat, ue.MaterialExpressionConstant, -480, 200)
    em_k.set_editor_property("r", float(emissive_boost))
    LIB.connect_material_expressions(tex, "RGB", em_mul, "A")
    LIB.connect_material_expressions(em_k, "", em_mul, "B")
    LIB.connect_material_property(em_mul, "", MP.MP_EMISSIVE_COLOR)

    r = LIB.create_material_expression(mat, ue.MaterialExpressionConstant, -280, 280)
    r.set_editor_property("r", float(roughness))
    LIB.connect_material_property(r, "", MP.MP_ROUGHNESS)

    s = LIB.create_material_expression(mat, ue.MaterialExpressionConstant, -280, 380)
    s.set_editor_property("r", 0.78)
    LIB.connect_material_property(s, "", MP.MP_SPECULAR)

    LIB.recompile_material(mat)
    ASSETS.save_asset(f"{MAT_ROOT}/{name}", only_if_is_dirty=False)
    return mat


def import_texture(src: Path, name: str, *, normal: bool = False, linear: bool = False, ui_sharp: bool = False):
    task = ue.AssetImportTask()
    for k, v in {
        "filename": str(src),
        "destination_path": TEX_ROOT,
        "destination_name": name,
        "automated": True,
        "replace_existing": True,
        "save": False,
    }.items():
        task.set_editor_property(k, v)
    ASSET_TOOLS.import_asset_tasks([task])
    tex = ASSETS.load_asset(f"{TEX_ROOT}/{name}")
    if tex is None:
        raise RuntimeError(f"贴图导入失败: {src}")
    if normal:
        tex.set_editor_property("compression_settings", ue.TextureCompressionSettings.TC_NORMALMAP)
        tex.set_editor_property("srgb", False)
    elif linear:
        tex.set_editor_property("srgb", False)
    else:
        tex.set_editor_property("srgb", True)
    if ui_sharp:
        tex.set_editor_property("lod_bias", -1)
        try:
            tex.set_editor_property("mip_gen_settings", ue.TextureMipGenSettings.TMGS_SHARPEN4)
        except Exception:
            pass
    ASSETS.save_asset(f"{TEX_ROOT}/{name}", only_if_is_dirty=False)
    return tex


def import_obj_mesh(src: Path, name: str):
    options = ue.FbxImportUI()
    options.set_editor_property("automated_import_should_detect_type", False)
    options.set_editor_property("mesh_type_to_import", ue.FBXImportType.FBXIT_STATIC_MESH)
    options.set_editor_property("import_mesh", True)
    options.set_editor_property("import_materials", True)
    options.set_editor_property("import_textures", False)
    sdata = options.static_mesh_import_data
    for k, v in {
        "combine_meshes": True,
        "auto_generate_collision": False,
        "build_nanite": False,
        "force_front_x_axis": False,
        "convert_scene": False,
        "convert_scene_unit": False,
        "transform_vertex_to_absolute": True,
        "import_rotation": ue.Rotator(0.0, 0.0, 0.0),
        "import_uniform_scale": 1.0,
        "normal_import_method": ue.FBXNormalImportMethod.FBXNIM_IMPORT_NORMALS,
    }.items():
        try:
            sdata.set_editor_property(k, v)
        except Exception as exc:
            ue.log_warning(f"[Cockpit] skip prop {k}: {exc}")

    task = ue.AssetImportTask()
    for k, v in {
        "filename": str(src),
        "destination_path": COCKPIT_ROOT,
        "destination_name": name,
        "automated": True,
        "replace_existing": True,
        "save": False,
        "options": options,
    }.items():
        task.set_editor_property(k, v)
    ASSET_TOOLS.import_asset_tasks([task])
    mesh = ASSETS.load_asset(f"{COCKPIT_ROOT}/{name}")
    if mesh is None:
        raise RuntimeError(f"网格导入失败: {src}")
    return mesh


def assign_materials(mesh, mat_map: dict) -> None:
    slots = mesh.get_editor_property("static_materials")
    slot_names = []
    for idx, slot in enumerate(slots):
        sname = str(slot.material_slot_name).strip()
        slot_names.append(sname)
        chosen = mat_map.get(sname)
        if chosen is None:
            for k, v in mat_map.items():
                if k.lower() in sname.lower():
                    chosen = v
                    break
        if chosen is not None:
            mesh.set_material(idx, chosen)
    ue.log(f"[Cockpit] {mesh.get_name()} slots={slot_names}")


def main() -> None:
    shell_only = os.environ.get("COASTAL_COCKPIT_SHELL_ONLY") == "1" or any(
        arg.lower() in ("-shellonly", "--shell-only") for arg in sys.argv[1:]
    )
    m_paint = ASSETS.load_asset(CAR_PAINT_MAT_PATH)
    if m_paint is None:
        raise RuntimeError(f"缺少车漆主材质: {CAR_PAINT_MAT_PATH}")

    if shell_only:
        existing_mat_names = {
            "Mat_CarPaint": CAR_PAINT_MAT_PATH,
            "Mat_Alcantara": f"{MAT_ROOT}/M_Cockpit_Alcantara",
            "Mat_Leather_Dark": f"{MAT_ROOT}/M_Cockpit_Leather",
            "Mat_Carbon": f"{MAT_ROOT}/M_Cockpit_Carbon",
            "Mat_BrushedMetal": f"{MAT_ROOT}/M_Cockpit_BrushedMetal",
            "Mat_TrimDark": f"{MAT_ROOT}/M_Cockpit_TrimDark",
            "Mat_AccentOrange": f"{MAT_ROOT}/M_Cockpit_AccentOrange",
            "Mat_Mirror": f"{MAT_ROOT}/M_Cockpit_Mirror",
            "Mat_GaugeFace": f"{MAT_ROOT}/M_Cockpit_GaugeFace",
            "Mat_Infotainment": f"{MAT_ROOT}/M_Cockpit_Infotainment",
        }
        mats = {}
        for slot_key, asset_path in existing_mat_names.items():
            mat = ASSETS.load_asset(asset_path)
            if mat is None:
                raise RuntimeError(f"缺少既有驾驶舱材质: {asset_path}")
            mats[slot_key] = mat
        mesh = import_obj_mesh(IMPORT_DIR / "SM_Cockpit_Shell.obj", "SM_Cockpit_Shell")
        assign_materials(mesh, mats)
        ASSETS.save_asset(f"{COCKPIT_ROOT}/SM_Cockpit_Shell", only_if_is_dirty=False)
        ue.log("[Cockpit] ShellOnly: SM_Cockpit_Shell re-imported with existing materials preserved!")
        return

    tex_gauge = import_texture(IMPORT_DIR / "T_Cockpit_GaugeFace.png", "T_Cockpit_GaugeFace", ui_sharp=True)
    tex_info = import_texture(IMPORT_DIR / "T_Cockpit_Infotainment.png", "T_Cockpit_Infotainment", ui_sharp=True)

    t_leath_n = import_texture(IMPORT_DIR / "T_Cockpit_Leather_Nor.png", "T_Cockpit_Leather_Nor", normal=True)
    t_leath_r = import_texture(IMPORT_DIR / "T_Cockpit_Leather_Rough.png", "T_Cockpit_Leather_Rough", linear=True)
    t_alc_n = import_texture(IMPORT_DIR / "T_Cockpit_Alcantara_Nor.png", "T_Cockpit_Alcantara_Nor", normal=True)
    t_alc_r = import_texture(IMPORT_DIR / "T_Cockpit_Alcantara_Rough.png", "T_Cockpit_Alcantara_Rough", linear=True)
    t_carb_d = import_texture(IMPORT_DIR / "T_Cockpit_Carbon_Diff.png", "T_Cockpit_Carbon_Diff")
    t_carb_n = import_texture(IMPORT_DIR / "T_Cockpit_Carbon_Nor.png", "T_Cockpit_Carbon_Nor", normal=True)
    t_carb_r = import_texture(IMPORT_DIR / "T_Cockpit_Carbon_Rough.png", "T_Cockpit_Carbon_Rough", linear=True)
    t_brsh_n = import_texture(IMPORT_DIR / "T_Cockpit_Brushed_Nor.png", "T_Cockpit_Brushed_Nor", normal=True)
    t_brsh_r = import_texture(IMPORT_DIR / "T_Cockpit_Brushed_Rough.png", "T_Cockpit_Brushed_Rough", linear=True)

    mats = {
        "Mat_CarPaint": m_paint,
        "Mat_Alcantara": build_pbr_mat(
            "M_Cockpit_Alcantara", (0.068, 0.072, 0.080), 0.84, metallic=0.0, specular=0.28,
            nor_tex=t_alc_n, rough_tex=t_alc_r, tile=8.0,
        ),
        "Mat_Leather_Dark": build_pbr_mat(
            "M_Cockpit_Leather", (0.078, 0.080, 0.088), 0.38, metallic=0.0, specular=0.56,
            nor_tex=t_leath_n, rough_tex=t_leath_r, tile=9.0,
        ),
        "Mat_Carbon": build_pbr_mat(
            "M_Cockpit_Carbon", (1.05, 1.08, 1.12), 0.24, metallic=0.16, specular=0.72,
            diff_tex=t_carb_d, nor_tex=t_carb_n, rough_tex=t_carb_r, tile=6.0,
        ),
        "Mat_BrushedMetal": build_pbr_mat(
            "M_Cockpit_BrushedMetal", (0.68, 0.71, 0.76), 0.22, metallic=0.94, specular=0.82,
            nor_tex=t_brsh_n, rough_tex=t_brsh_r, tile=5.0,
        ),
        "Mat_TrimDark": build_pbr_mat("M_Cockpit_TrimDark", (0.036, 0.038, 0.044), 0.52, metallic=0.04, specular=0.40),
        "Mat_AccentOrange": build_pbr_mat("M_Cockpit_AccentOrange", (0.90, 0.26, 0.04), 0.32, metallic=0.06, specular=0.58),
        "Mat_Mirror": build_pbr_mat("M_Cockpit_Mirror", (0.78, 0.82, 0.88), 0.025, metallic=0.96, specular=0.96),
        "Mat_GaugeFace": build_emissive_screen_mat("M_Cockpit_GaugeFace", tex_gauge, emissive_boost=1.95, roughness=0.10),
        "Mat_Infotainment": build_emissive_screen_mat("M_Cockpit_Infotainment", tex_info, emissive_boost=2.35, roughness=0.08),
        "Mat_NeedleRed": build_pbr_mat(
            "M_Cockpit_NeedleRed", (0.95, 0.08, 0.04), 0.20, metallic=0.0, specular=0.6, emissive=(3.6, 0.24, 0.08)
        ),
    }

    for fname, aname in (
        ("SM_Cockpit_Shell.obj", "SM_Cockpit_Shell"),
        ("SM_Cockpit_SteeringWheel.obj", "SM_Cockpit_SteeringWheel"),
        ("SM_Cockpit_Needle.obj", "SM_Cockpit_Needle"),
    ):
        mesh = import_obj_mesh(IMPORT_DIR / fname, aname)
        assign_materials(mesh, mats)
        ASSETS.save_asset(f"{COCKPIT_ROOT}/{aname}", only_if_is_dirty=False)

    ue.log("[Cockpit] All upgraded 3D cockpit meshes, 2K screens & PBR materials imported and saved!")


if __name__ == "__main__":
    main()
