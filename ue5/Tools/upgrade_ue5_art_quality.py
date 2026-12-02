"""在 Unreal Engine 5.8 Editor 中一键全面重构 CoastalDrive 美术资产与 PBR 材质画质（UE5-VISUAL-OVERHAUL-V3）：

1. 导入 5 套全新 2048x2048 幂次高清洁净 PBR 贴图（asphalt / meadow / rock / gravel / water_nor）；
2. 重塑全 8 图地形/远山/崖壁/草坡材质（保明度 World-Space Triplanar + 远山岩脊高频法线 + 海拔林线草岩分层）；
3. 重塑全 8 图海面与溪流材质（地中海翡翠浅海 → 湛蓝深海 + 阳光微波闪光 + 清透 Fresnel）；
4. 彻底重塑全 8 图树冠、灌木、丝柏、3D 草簇与野花材质（显式鲜活分图色板 + 近似球面 4 档清新明暗 + 强透光 SSS）；
5. 提亮全 8 图苔藓巨岩、洁净亮银护栏、高对比热熔标线与 ClearCoat 双层金属清漆车漆；
6. 导出最新 `Content/Data/shader_prewarm_manifest.json` 供首次启动着色器预编译使用。
"""

from __future__ import annotations

import json
from pathlib import Path

import unreal as ue

PROJECT_DIR = Path(ue.Paths.convert_relative_path_to_full(ue.Paths.project_dir()))
IMPORT_DIR = PROJECT_DIR / "Import" / "ArtUpgrade"
MANIFEST_OUT = PROJECT_DIR / "Content" / "Data" / "shader_prewarm_manifest.json"

COAST_ROOT = "/Game/CoastSprint"
ASSETS = ue.get_editor_subsystem(ue.EditorAssetSubsystem)
ASSET_TOOLS = ue.AssetToolsHelpers.get_asset_tools()
LIB = ue.MaterialEditingLibrary
MP = ue.MaterialProperty


# ---------------------------------------------------------------------------
# 1. 导入 5 套全新 2048x2048 幂次高清洁净 PBR 贴图
# ---------------------------------------------------------------------------


def import_shared_texture(src: Path, dest_name: str, *, normal: bool = False, linear: bool = False):
    if not src.is_file():
        raise FileNotFoundError(f"缺少预生成 2K 贴图: {src}（请先运行 generate_art_textures.py）")
    task = ue.AssetImportTask()
    for k, v in {
        "filename": str(src),
        "destination_path": f"{COAST_ROOT}/Textures",
        "destination_name": dest_name,
        "automated": True,
        "replace_existing": True,
        "save": False,
    }.items():
        task.set_editor_property(k, v)
    ASSET_TOOLS.import_asset_tasks([task])
    tex = ASSETS.load_asset(f"{COAST_ROOT}/Textures/{dest_name}")
    if tex is None:
        raise RuntimeError(f"导入贴图失败: {src} -> {dest_name}")
    if normal:
        tex.set_editor_property("compression_settings", ue.TextureCompressionSettings.TC_NORMALMAP)
        tex.set_editor_property("srgb", False)
    elif linear:
        tex.set_editor_property("srgb", False)
    else:
        tex.set_editor_property("srgb", True)
        try:
            tex.set_editor_property("mip_gen_settings", ue.TextureMipGenSettings.TMGS_SHARPEN2)
        except Exception:
            pass
    ASSETS.save_asset(f"{COAST_ROOT}/Textures/{dest_name}", only_if_is_dirty=False)
    return tex


def import_all_overhaul_textures() -> None:
    specs = (
        ("asphalt_diff_2k.png", "asphalt_diff", False, False),
        ("asphalt_nor_2k.png", "asphalt_nor", True, False),
        ("asphalt_rough_2k.png", "asphalt_rough", False, True),
        ("meadow_diff_2k.png", "meadow_diff", False, False),
        ("meadow_nor_2k.png", "meadow_nor", True, False),
        ("meadow_rough_2k.png", "meadow_rough", False, True),
        ("rock_diff_2k.png", "rock_diff", False, False),
        ("rock_nor_2k.png", "rock_nor", True, False),
        ("rock_rough_2k.png", "rock_rough", False, True),
        ("gravel_diff_2k.png", "gravel_diff", False, False),
        ("gravel_nor_2k.png", "gravel_nor", True, False),
        ("water_nor_2k.png", "water_nor", True, False),
    )
    for fname, dest, is_nor, is_lin in specs:
        import_shared_texture(IMPORT_DIR / fname, dest, normal=is_nor, linear=is_lin)
    ue.log(f"[ArtUpgrade] Imported all {len(specs)} fresh 2048x2048 POT PBR textures")


# ---------------------------------------------------------------------------
# 2. 通用材质节点辅助
# ---------------------------------------------------------------------------


def _connect(src, src_pin: str, dst, dst_pin: str, ctx: str) -> None:
    if not LIB.connect_material_expressions(src, src_pin, dst, dst_pin):
        raise RuntimeError(f"[ArtUpgrade] 连线失败 ({ctx}): {src.get_name()}.{src_pin} -> {dst.get_name()}.{dst_pin}")


def _make_tex_obj(mat, tex, x: int, y: int):
    node = LIB.create_material_expression(mat, ue.MaterialExpressionTextureObject, x, y)
    node.set_editor_property("texture", tex)
    stype = (
        ue.MaterialSamplerType.SAMPLERTYPE_NORMAL
        if tex.compression_settings == ue.TextureCompressionSettings.TC_NORMALMAP
        else (
            ue.MaterialSamplerType.SAMPLERTYPE_COLOR
            if tex.srgb
            else ue.MaterialSamplerType.SAMPLERTYPE_LINEAR_COLOR
        )
    )
    node.set_editor_property("sampler_type", stype)
    return node


def _set_custom_io(custom, inputs: tuple[str, ...], extra_outputs: tuple[tuple[str, object], ...] = ()):
    in_list = []
    for n in inputs:
        ci = ue.CustomInput()
        ci.set_editor_property("input_name", n)
        in_list.append(ci)
    custom.set_editor_property("inputs", in_list)
    if extra_outputs:
        out_list = []
        for n, ct in extra_outputs:
            co = ue.CustomOutput()
            co.set_editor_property("output_name", n)
            co.set_editor_property("output_type", ct)
            out_list.append(co)
        custom.set_editor_property("additional_outputs", out_list)


def _const3(mat, rgb: tuple[float, float, float], x: int, y: int):
    c = LIB.create_material_expression(mat, ue.MaterialExpressionConstant3Vector, x, y)
    c.set_editor_property("constant", ue.LinearColor(float(rgb[0]), float(rgb[1]), float(rgb[2]), 1.0))
    return c


def _const1(mat, val: float, x: int, y: int):
    c = LIB.create_material_expression(mat, ue.MaterialExpressionConstant, x, y)
    c.set_editor_property("r", float(val))
    return c


# ---------------------------------------------------------------------------
# 3. 保明度 World-Space Triplanar + 远山岩脊/林线分层 地形材质
# ---------------------------------------------------------------------------

TRIPLANAR_TERRAIN_HLSL = r"""
// 保明度三向世界空间投影 + 远山高频岩脊立体法线 + 海拔林线草岩分层（告别泥巴坡与圆馒头远山）
float3 wpM = WorldPosCm * 0.01;
float3 wn = normalize(VertexNormalWS);
float3 an = abs(wn);
float3 w = pow(an + 1e-4, 4.0);
w /= max(w.x + w.y + w.z, 1e-4);

float camDistM = length(WorldPosCm - CamPosCm) * 0.01;
float detailFade = 1.0 - smoothstep(55.0, 290.0, camDistM);
float farMtnMask = smoothstep(180.0, 650.0, camDistM);

// 宏观与超宏观山脊光影斑驳（保明度 0.80..1.24，绝不连乘变黑）
float3 macroSamp =
    Texture2DSample(RockDiff, RockDiffSampler, wpM.xy * 0.012).rgb * w.z +
    Texture2DSample(RockDiff, RockDiffSampler, wpM.xz * 0.012).rgb * w.y +
    Texture2DSample(RockDiff, RockDiffSampler, wpM.yz * 0.012).rgb * w.x;
float3 ultraSamp =
    Texture2DSample(RockDiff, RockDiffSampler, wpM.xy * 0.0042).rgb * w.z +
    Texture2DSample(RockDiff, RockDiffSampler, wpM.xz * 0.0042).rgb * w.y +
    Texture2DSample(RockDiff, RockDiffSampler, wpM.yz * 0.0042).rgb * w.x;
float macroVal = saturate(dot(macroSamp, float3(0.33, 0.34, 0.33)) * 0.56 + dot(ultraSamp, float3(0.33, 0.34, 0.33)) * 0.44);
float macroMod = lerp(0.80, 1.24, macroVal);

// 中景与近景双尺度清亮岩层三向采样
float sMid = RockScale * 0.072;
float sDet = RockScale * 0.25;
float3 rockMid =
    Texture2DSample(RockDiff, RockDiffSampler, wpM.xy * sMid).rgb * w.z +
    Texture2DSample(RockDiff, RockDiffSampler, wpM.xz * sMid).rgb * w.y +
    Texture2DSample(RockDiff, RockDiffSampler, wpM.yz * sMid).rgb * w.x;
float3 rockDet =
    Texture2DSample(RockDiff, RockDiffSampler, wpM.xy * sDet).rgb * w.z +
    Texture2DSample(RockDiff, RockDiffSampler, wpM.xz * sDet).rgb * w.y +
    Texture2DSample(RockDiff, RockDiffSampler, wpM.yz * sDet).rgb * w.x;
float3 rockTex = lerp(rockMid * 0.68 + ultraSamp * 0.34, rockMid * 0.52 + rockDet * 0.52, detailFade * 0.85);
// 保明度岩层水平层理（0.88..1.12，清晰层次而不发黑）
float strataWave = 0.5 + 0.5 * sin(wpM.z * 0.26 + ultraSamp.r * 5.0) * (0.65 + 0.35 * sin(wpM.z * 0.78 + macroSamp.r * 4.2));
float strata = lerp(0.88, 1.12, strataWave);
float3 rockCol = rockTex * RockTint * (macroMod * strata);

// 清新双尺度草甸采样（高明度洁净底图 × 鲜活草色，旋转第二层消除周期网格）
float2 uvM1 = wpM.xy * (MeadowScale * 0.16);
float2 uvM2 = float2(wpM.x * 0.866 - wpM.y * 0.5, wpM.x * 0.5 + wpM.y * 0.866) * (MeadowScale * 0.042);
float3 meadDet = Texture2DSample(MeadowDiff, MeadowDiffSampler, uvM1).rgb;
float3 meadMac = Texture2DSample(MeadowDiff, MeadowDiffSampler, uvM2).rgb;
float3 meadTex = lerp(meadMac, meadDet * 0.62 + meadMac * 0.42, detailFade * 0.85);
// 保持真实线性 PBR 明度，叠加清爽阳光明暗起伏
float3 meadCol = meadTex * MeadowTint * lerp(0.84, 1.18, macroVal);

// 物理坡度 + 远山海拔林线（山脚翠绿林带 -> 山腰明快岩壁 -> 高脊清爽亮岩）
float altFactor = saturate((wpM.z - 25.0) / 145.0);
float effectiveThresh = SlopeThresh + farMtnMask * altFactor * 0.16;
float slopeSignal = wn.z + (macroVal - 0.5) * 0.24;
float grassMask = saturate((slopeSignal - effectiveThresh) * 5.6) * GrassWeight;

// 远山林带增加深翠森林纹理斑块，打破光滑圆馒头感
float forestBand = farMtnMask * grassMask * (1.0 - altFactor * 0.72);
float treeDot = Texture2DSample(MeadowDiff, MeadowDiffSampler, wpM.xy * 0.032).g;
float3 farForestCol = meadCol * lerp(0.72, 1.16, smoothstep(0.35, 0.78, treeDot));
float3 finalMeadow = lerp(meadCol, farForestCol, forestBand * 0.65);

float3 finalCol = lerp(rockCol, finalMeadow, grassMask) * VertCol;

// 法线：强化远山超宏观岩脊法线（让 300m-5km 远山呈现出锐利沟壑与立体岩脊！）
float3 rNorUltra =
    (Texture2DSample(RockNor, RockNorSampler, wpM.xy * 0.009).xyz * 2.0 - 1.0) * w.z +
    (Texture2DSample(RockNor, RockNorSampler, wpM.xz * 0.009).xyz * 2.0 - 1.0) * w.y +
    (Texture2DSample(RockNor, RockNorSampler, wpM.yz * 0.009).xyz * 2.0 - 1.0) * w.x;
float3 rNorMid =
    (Texture2DSample(RockNor, RockNorSampler, wpM.xy * sMid).xyz * 2.0 - 1.0) * w.z +
    (Texture2DSample(RockNor, RockNorSampler, wpM.xz * sMid).xyz * 2.0 - 1.0) * w.y +
    (Texture2DSample(RockNor, RockNorSampler, wpM.yz * sMid).xyz * 2.0 - 1.0) * w.x;
float3 rNorDet =
    (Texture2DSample(RockNor, RockNorSampler, wpM.xy * sDet).xyz * 2.0 - 1.0) * w.z +
    (Texture2DSample(RockNor, RockNorSampler, wpM.xz * sDet).xyz * 2.0 - 1.0) * w.y +
    (Texture2DSample(RockNor, RockNorSampler, wpM.yz * sDet).xyz * 2.0 - 1.0) * w.x;
float3 mNor = (Texture2DSample(MeadowNor, MeadowNorSampler, uvM1).xyz * 2.0 - 1.0);

float3 rockNorMix = rNorUltra * (0.78 + 0.32 * farMtnMask) + rNorMid * (0.52 + 0.32 * detailFade) + rNorDet * (0.45 * detailFade);
float3 blendNor = lerp(rockNorMix, mNor * (0.68 * detailFade + 0.25) + rNorUltra * (0.42 + 0.28 * farMtnMask), grassMask);
float norAmp = lerp(0.88, 0.98, detailFade);
OutNormal = normalize(float3(blendNor.xy * norAmp, max(blendNor.z, 0.38)));
OutRoughness = lerp(0.78 + 0.10 * (1.0 - macroSamp.r), 0.88, grassMask);

return finalCol;
""".strip()


def upgrade_terrain_material(
    mat_path: str,
    rock_tint: tuple[float, float, float],
    meadow_tint: tuple[float, float, float],
    *,
    slope_thresh: float,
    grass_weight: float,
    rock_scale: float,
    meadow_scale: float,
    nanite: bool = False,
    use_vertex_color: bool = True,
    use_gravel_diff: bool = False,
) -> None:
    mat = ASSETS.load_asset(mat_path)
    if mat is None:
        return
    t_rock_d = ASSETS.load_asset(f"{COAST_ROOT}/Textures/{'gravel_diff' if use_gravel_diff else 'rock_diff'}")
    t_rock_n = ASSETS.load_asset(f"{COAST_ROOT}/Textures/{'gravel_nor' if use_gravel_diff else 'rock_nor'}")
    t_mead_d = ASSETS.load_asset(f"{COAST_ROOT}/Textures/meadow_diff")
    t_mead_n = ASSETS.load_asset(f"{COAST_ROOT}/Textures/meadow_nor")
    if not (t_rock_d and t_rock_n and t_mead_d and t_mead_n):
        raise RuntimeError("[ArtUpgrade] 缺少共享岩/草/碎石贴图")

    LIB.delete_all_material_expressions(mat)
    mat.set_editor_property("material_domain", ue.MaterialDomain.MD_SURFACE)
    mat.set_editor_property("shading_model", ue.MaterialShadingModel.MSM_DEFAULT_LIT)
    if nanite:
        LIB.set_base_material_usage(mat, ue.MaterialUsage.MATUSAGE_NANITE)

    n_rd = _make_tex_obj(mat, t_rock_d, -900, -320)
    n_rn = _make_tex_obj(mat, t_rock_n, -900, -180)
    n_md = _make_tex_obj(mat, t_mead_d, -900, -40)
    n_mn = _make_tex_obj(mat, t_mead_n, -900, 100)
    n_wp = LIB.create_material_expression(mat, ue.MaterialExpressionWorldPosition, -900, 240)
    n_cp = LIB.create_material_expression(mat, ue.MaterialExpressionCameraPositionWS, -900, 340)
    n_vn = LIB.create_material_expression(mat, ue.MaterialExpressionVertexNormalWS, -900, 440)
    n_rt = _const3(mat, rock_tint, -900, 560)
    n_mt = _const3(mat, meadow_tint, -900, 680)
    n_st = _const1(mat, slope_thresh, -900, 800)
    n_gw = _const1(mat, grass_weight, -900, 880)
    n_rs = _const1(mat, rock_scale, -900, 960)
    n_ms = _const1(mat, meadow_scale, -900, 1040)
    n_vc = (
        LIB.create_material_expression(mat, ue.MaterialExpressionVertexColor, -900, 1140)
        if use_vertex_color
        else _const3(mat, (1.0, 1.0, 1.0), -900, 1140)
    )

    custom = LIB.create_material_expression(mat, ue.MaterialExpressionCustom, -240, 220)
    custom.set_editor_property("description", "TriplanarMultiScaleTerrain")
    custom.set_editor_property("output_type", ue.CustomMaterialOutputType.CMOT_FLOAT3)
    _set_custom_io(
        custom,
        (
            "RockDiff", "RockNor", "MeadowDiff", "MeadowNor",
            "WorldPosCm", "CamPosCm", "VertexNormalWS",
            "RockTint", "MeadowTint", "SlopeThresh", "GrassWeight",
            "RockScale", "MeadowScale", "VertCol",
        ),
        (
            ("OutNormal", ue.CustomMaterialOutputType.CMOT_FLOAT3),
            ("OutRoughness", ue.CustomMaterialOutputType.CMOT_FLOAT1),
        ),
    )
    custom.set_editor_property("code", TRIPLANAR_TERRAIN_HLSL)

    for src, pin, dst_in in (
        (n_rd, "", "RockDiff"),
        (n_rn, "", "RockNor"),
        (n_md, "", "MeadowDiff"),
        (n_mn, "", "MeadowNor"),
        (n_wp, "", "WorldPosCm"),
        (n_cp, "", "CamPosCm"),
        (n_vn, "", "VertexNormalWS"),
        (n_rt, "", "RockTint"),
        (n_mt, "", "MeadowTint"),
        (n_st, "", "SlopeThresh"),
        (n_gw, "", "GrassWeight"),
        (n_rs, "", "RockScale"),
        (n_ms, "", "MeadowScale"),
        (n_vc, "", "VertCol"),
    ):
        _connect(src, pin, custom, dst_in, f"{mat_path}:{dst_in}")

    c_met = _const1(mat, 0.0, -240, 480)
    for src, pin, prop in (
        (custom, "return", MP.MP_BASE_COLOR),
        (custom, "OutNormal", MP.MP_NORMAL),
        (custom, "OutRoughness", MP.MP_ROUGHNESS),
        (c_met, "", MP.MP_METALLIC),
    ):
        ok = LIB.connect_material_property(src, pin, prop)
        if not ok and pin == "return":
            ok = LIB.connect_material_property(src, "", prop)
        if not ok:
            raise RuntimeError(f"[ArtUpgrade] 地形材质属性连接失败: {mat_path}")

    LIB.recompile_material(mat)
    ASSETS.save_asset(mat_path, only_if_is_dirty=False)


# ---------------------------------------------------------------------------
# 4. 真实物理线性 PBR 海面、溪流与山谷云海材质（根治高倍 SkyLight 反射过曝与泛白）
# ---------------------------------------------------------------------------

OCEAN_WATER_HLSL = r"""
float2 wpM = WorldPosCm.xy * 0.01;
float camDistM = length(WorldPosCm - CamPosCm) * 0.01;

// 三层非正交方向涌浪（大涌浪 46m + 中波 15m + 细风纹 4.5m）
float2 uv1 = wpM * 0.022 + float2(TimeSec * 0.012, -TimeSec * 0.008);
float2 uv2 = float2(wpM.x * 0.80 - wpM.y * 0.60, wpM.x * 0.60 + wpM.y * 0.80) * 0.068 + float2(-TimeSec * 0.019, TimeSec * 0.015);
float2 uv3 = float2(wpM.x * 0.50 + wpM.y * 0.866, -wpM.x * 0.866 + wpM.y * 0.50) * 0.22 + float2(TimeSec * 0.030, TimeSec * 0.020);

float3 n1 = Texture2DSample(WaterNor, WaterNorSampler, uv1).xyz * 2.0 - 1.0;
float3 n2 = Texture2DSample(WaterNor, WaterNorSampler, uv2).xyz * 2.0 - 1.0;
float3 n3 = Texture2DSample(WaterNor, WaterNorSampler, uv3).xyz * 2.0 - 1.0;

float3 viewDir = normalize(CamPosCm - WorldPosCm);
float ndotv = saturate(viewDir.z);

// 保持掠射角与中远海的有效涌浪法线（仅平滑滤除超远像素高频细节防闪烁，绝不压成死平白镜）
float grazingKeep = lerp(0.52, 1.0, smoothstep(0.02, 0.24, ndotv));
float fineFade = 1.0 - smoothstep(45.0, 220.0, camDistM);
float midFade  = lerp(0.34, 1.0, 1.0 - smoothstep(160.0, 900.0, camDistM));
float farFade  = lerp(0.46, 1.0, 1.0 - smoothstep(450.0, 2200.0, camDistM));
float2 nXY = (n1.xy * (0.48 * farFade) + n2.xy * (0.34 * midFade) + n3.xy * (0.18 * fineFade)) * grazingKeep;
OutNormal = normalize(float3(nXY, 1.0));

// 真实物理线性 PBR 水色：近岸清透翡翠浅海 -> 远海深邃蓝宝/暮海深蓝，无漫反射泛白叠加
float fresnel = pow(1.0 - ndotv, 5.0);
float waveCrest = saturate((n1.x * 0.60 + n2.y * 0.40) * 0.65 + 0.50);
float nearShoreBand = 1.0 - smoothstep(30.0, 260.0, camDistM);

float3 deepCol = WaterColor * VertCol;
float3 shallowCol = ShallowColor * VertCol;
float3 baseCol = lerp(deepCol, shallowCol, saturate(nearShoreBand * 0.65 + (1.0 - fresnel) * 0.12));

// 波谷深沉、波峰微透海色（清晰涌浪明暗层次，告别平白大面）
float waveShade = lerp(0.76, 1.24, waveCrest);
baseCol *= waveShade;

// 远海仅极克制融入深海海天基调（避免漫反射冲白）
baseCol = lerp(baseCol, HorizonTint, saturate(fresnel * 0.24));

// 电介质真水 PBR（Metallic=0, IOR 1.333 -> Specular≈0.24），粗糙度随波纹/距离柔和变化
OutRoughness = lerp(BaseRough, min(0.18, BaseRough + 0.055), smoothstep(180.0, 1400.0, camDistM));
OutRoughness = clamp(OutRoughness + (0.5 - waveCrest) * 0.022, 0.075, 0.22);
OutSpecular = lerp(0.26, 0.18, fresnel);

// 用 AmbientOcclusion 精准平衡高倍 SkyLight 下的水面天光镜面过曝（保留直射阳光波光，根治水面泛白）
float aoGrazing = lerp(0.84, 1.0, smoothstep(0.03, 0.22, ndotv));
OutAO = clamp(SkyReflAO * aoGrazing * lerp(0.86, 1.12, waveCrest), 0.08, 0.72);
return baseCol;
""".strip()


CLOUD_SEA_HLSL = r"""
// 柔和立体山谷云海：多层缓慢流动云丘 + 阳光暖亮云顶 / 冷色云谷，杜绝平白贴片感
float2 wpM = WorldPosCm.xy * 0.01;
float2 uv1 = wpM * 0.0055 + float2(TimeSec * 0.0022, -TimeSec * 0.0014);
float2 uv2 = float2(wpM.x * 0.78 - wpM.y * 0.62, wpM.x * 0.62 + wpM.y * 0.78) * 0.0145 + float2(-TimeSec * 0.0038, TimeSec * 0.0026);
float2 uv3 = float2(wpM.x * 0.45 + wpM.y * 0.89, -wpM.x * 0.89 + wpM.y * 0.45) * 0.036 + float2(TimeSec * 0.0055, TimeSec * 0.0030);

float3 n1 = Texture2DSample(WaterNor, WaterNorSampler, uv1).xyz * 2.0 - 1.0;
float3 n2 = Texture2DSample(WaterNor, WaterNorSampler, uv2).xyz * 2.0 - 1.0;
float3 n3 = Texture2DSample(WaterNor, WaterNorSampler, uv3).xyz * 2.0 - 1.0;

float billow = saturate(0.50 + n1.x * 0.34 + n1.y * 0.22 + n2.x * 0.20 + n3.y * 0.10);
billow = smoothstep(0.14, 0.88, billow);

float3 col = lerp(ValleyColor, CrestColor, billow) * VertCol;
float2 nXY = n1.xy * 0.52 + n2.xy * 0.30 + n3.xy * 0.14;
OutNormal = normalize(float3(nXY, 1.0));
OutRoughness = lerp(0.96, 0.86, billow);
OutAO = lerp(0.42, 0.72, billow);
return col;
""".strip()


def upgrade_ocean_material(
    mat_path: str,
    water_color: tuple[float, float, float],
    shallow_color: tuple[float, float, float],
    horizon_tint: tuple[float, float, float],
    base_rough: float = 0.095,
    sky_refl_ao: float = 0.44,
    use_vertex_color: bool = True,
) -> None:
    mat = ASSETS.load_asset(mat_path)
    if mat is None:
        return
    t_wnor = ASSETS.load_asset(f"{COAST_ROOT}/Textures/water_nor")
    if t_wnor is None:
        return

    LIB.delete_all_material_expressions(mat)
    mat.set_editor_property("material_domain", ue.MaterialDomain.MD_SURFACE)
    mat.set_editor_property("shading_model", ue.MaterialShadingModel.MSM_DEFAULT_LIT)

    n_wn = _make_tex_obj(mat, t_wnor, -860, -240)
    n_wp = LIB.create_material_expression(mat, ue.MaterialExpressionWorldPosition, -860, -80)
    n_cp = LIB.create_material_expression(mat, ue.MaterialExpressionCameraPositionWS, -860, 20)
    n_tm = LIB.create_material_expression(mat, ue.MaterialExpressionTime, -860, 120)
    n_wc = _const3(mat, water_color, -860, 220)
    n_sc = _const3(mat, shallow_color, -860, 340)
    n_ht = _const3(mat, horizon_tint, -860, 460)
    n_br = _const1(mat, base_rough, -860, 580)
    n_ao = _const1(mat, sky_refl_ao, -860, 660)
    n_vc = (
        LIB.create_material_expression(mat, ue.MaterialExpressionVertexColor, -860, 760)
        if use_vertex_color
        else _const3(mat, (1.0, 1.0, 1.0), -860, 760)
    )

    custom = LIB.create_material_expression(mat, ue.MaterialExpressionCustom, -220, 140)
    custom.set_editor_property("description", "MultiOctaveCoastalOcean")
    custom.set_editor_property("output_type", ue.CustomMaterialOutputType.CMOT_FLOAT3)
    _set_custom_io(
        custom,
        (
            "WaterNor", "WorldPosCm", "CamPosCm", "TimeSec",
            "WaterColor", "ShallowColor", "HorizonTint",
            "BaseRough", "SkyReflAO", "VertCol",
        ),
        (
            ("OutNormal", ue.CustomMaterialOutputType.CMOT_FLOAT3),
            ("OutRoughness", ue.CustomMaterialOutputType.CMOT_FLOAT1),
            ("OutSpecular", ue.CustomMaterialOutputType.CMOT_FLOAT1),
            ("OutAO", ue.CustomMaterialOutputType.CMOT_FLOAT1),
        ),
    )
    custom.set_editor_property("code", OCEAN_WATER_HLSL)

    for src, dst_in in (
        (n_wn, "WaterNor"),
        (n_wp, "WorldPosCm"),
        (n_cp, "CamPosCm"),
        (n_tm, "TimeSec"),
        (n_wc, "WaterColor"),
        (n_sc, "ShallowColor"),
        (n_ht, "HorizonTint"),
        (n_br, "BaseRough"),
        (n_ao, "SkyReflAO"),
        (n_vc, "VertCol"),
    ):
        _connect(src, "", custom, dst_in, f"{mat_path}:{dst_in}")

    c_met = _const1(mat, 0.0, -220, 440)
    for src, pin, prop in (
        (custom, "return", MP.MP_BASE_COLOR),
        (custom, "OutNormal", MP.MP_NORMAL),
        (custom, "OutRoughness", MP.MP_ROUGHNESS),
        (custom, "OutSpecular", MP.MP_SPECULAR),
        (custom, "OutAO", MP.MP_AMBIENT_OCCLUSION),
        (c_met, "", MP.MP_METALLIC),
    ):
        ok = LIB.connect_material_property(src, pin, prop)
        if not ok and pin == "return":
            ok = LIB.connect_material_property(src, "", prop)
        if not ok:
            raise RuntimeError(f"[ArtUpgrade] 海面材质属性连接失败: {mat_path}")

    LIB.recompile_material(mat)
    ASSETS.save_asset(mat_path, only_if_is_dirty=False)


def upgrade_cloud_sea_material(
    mat_path: str,
    valley_color: tuple[float, float, float],
    crest_color: tuple[float, float, float],
    use_vertex_color: bool = True,
) -> None:
    mat = ASSETS.load_asset(mat_path)
    if mat is None:
        return
    t_wnor = ASSETS.load_asset(f"{COAST_ROOT}/Textures/water_nor")
    if t_wnor is None:
        return

    LIB.delete_all_material_expressions(mat)
    mat.set_editor_property("material_domain", ue.MaterialDomain.MD_SURFACE)
    mat.set_editor_property("shading_model", ue.MaterialShadingModel.MSM_DEFAULT_LIT)

    n_wn = _make_tex_obj(mat, t_wnor, -820, -200)
    n_wp = LIB.create_material_expression(mat, ue.MaterialExpressionWorldPosition, -820, -40)
    n_tm = LIB.create_material_expression(mat, ue.MaterialExpressionTime, -820, 60)
    n_val = _const3(mat, valley_color, -820, 180)
    n_cr = _const3(mat, crest_color, -820, 300)
    n_vc = (
        LIB.create_material_expression(mat, ue.MaterialExpressionVertexColor, -820, 420)
        if use_vertex_color
        else _const3(mat, (1.0, 1.0, 1.0), -820, 420)
    )

    custom = LIB.create_material_expression(mat, ue.MaterialExpressionCustom, -220, 80)
    custom.set_editor_property("description", "LayeredAlpineCloudSea")
    custom.set_editor_property("output_type", ue.CustomMaterialOutputType.CMOT_FLOAT3)
    _set_custom_io(
        custom,
        ("WaterNor", "WorldPosCm", "TimeSec", "ValleyColor", "CrestColor", "VertCol"),
        (
            ("OutNormal", ue.CustomMaterialOutputType.CMOT_FLOAT3),
            ("OutRoughness", ue.CustomMaterialOutputType.CMOT_FLOAT1),
            ("OutAO", ue.CustomMaterialOutputType.CMOT_FLOAT1),
        ),
    )
    custom.set_editor_property("code", CLOUD_SEA_HLSL)

    for src, dst_in in (
        (n_wn, "WaterNor"),
        (n_wp, "WorldPosCm"),
        (n_tm, "TimeSec"),
        (n_val, "ValleyColor"),
        (n_cr, "CrestColor"),
        (n_vc, "VertCol"),
    ):
        _connect(src, "", custom, dst_in, f"{mat_path}:{dst_in}")

    c_met = _const1(mat, 0.0, -220, 340)
    c_spec = _const1(mat, 0.08, -220, 420)
    for src, pin, prop in (
        (custom, "return", MP.MP_BASE_COLOR),
        (custom, "OutNormal", MP.MP_NORMAL),
        (custom, "OutRoughness", MP.MP_ROUGHNESS),
        (custom, "OutAO", MP.MP_AMBIENT_OCCLUSION),
        (c_met, "", MP.MP_METALLIC),
        (c_spec, "", MP.MP_SPECULAR),
    ):
        ok = LIB.connect_material_property(src, pin, prop)
        if not ok and pin == "return":
            ok = LIB.connect_material_property(src, "", prop)
        if not ok:
            raise RuntimeError(f"[ArtUpgrade] 云海材质属性连接失败: {mat_path}")

    LIB.recompile_material(mat)
    ASSETS.save_asset(mat_path, only_if_is_dirty=False)


# ---------------------------------------------------------------------------
# 5. 双层金属清漆车漆 (MSM_ClearCoat) + 高反光汽车玻璃 + 精致轮毂/深黑轮胎
# ---------------------------------------------------------------------------


def upgrade_car_paint_material(mat_path: str, ao_tex=None) -> None:
    mat = ASSETS.load_asset(mat_path)
    if mat is None:
        return
    mat.set_editor_property("material_domain", ue.MaterialDomain.MD_SURFACE)
    has_clearcoat = hasattr(ue.MaterialShadingModel, "MSM_CLEAR_COAT")
    if has_clearcoat:
        mat.set_editor_property("shading_model", ue.MaterialShadingModel.MSM_CLEAR_COAT)
    else:
        mat.set_editor_property("shading_model", ue.MaterialShadingModel.MSM_DEFAULT_LIT)

    pcol = LIB.create_material_expression(mat, ue.MaterialExpressionVectorParameter, -560, -160)
    pcol.set_editor_property("parameter_name", "PaintColor")
    pcol.set_editor_property("default_value", ue.LinearColor(0.05, 0.36, 0.88, 1.0))

    if ao_tex is not None:
        tex_n = LIB.create_material_expression(mat, ue.MaterialExpressionTextureSample, -560, 40)
        tex_n.set_editor_property("texture", ao_tex)
        tex_n.set_editor_property("sampler_type", ue.MaterialSamplerType.SAMPLERTYPE_COLOR)
        mul = LIB.create_material_expression(mat, ue.MaterialExpressionMultiply, -260, -80)
        _connect(pcol, "", mul, "A", f"{mat_path}:AO_A")
        _connect(tex_n, "RGB", mul, "B", f"{mat_path}:AO_B")
        LIB.connect_material_property(mul, "", MP.MP_BASE_COLOR)
    else:
        LIB.connect_material_property(pcol, "", MP.MP_BASE_COLOR)

    # 双层汽车金属清漆：清透流光镜面清漆（ClearCoatRoughness=0.028）
    LIB.connect_material_property(_const1(mat, 0.62, -320, 200), "", MP.MP_METALLIC)
    LIB.connect_material_property(_const1(mat, 0.18 if has_clearcoat else 0.09, -320, 300), "", MP.MP_ROUGHNESS)
    LIB.connect_material_property(_const1(mat, 0.78, -320, 400), "", MP.MP_SPECULAR)
    if has_clearcoat:
        if hasattr(MP, "MP_CUSTOM_DATA0"):
            LIB.connect_material_property(_const1(mat, 1.0, -320, 500), "", MP.MP_CUSTOM_DATA0)
        if hasattr(MP, "MP_CUSTOM_DATA1"):
            LIB.connect_material_property(_const1(mat, 0.028, -320, 580), "", MP.MP_CUSTOM_DATA1)

    LIB.recompile_material(mat)
    ASSETS.save_asset(mat_path, only_if_is_dirty=False)


def upgrade_vehicle_materials() -> None:
    veh_mat_dir = f"{COAST_ROOT}/Vehicles/Materials"
    upgrade_car_paint_material(f"{veh_mat_dir}/M_CarBodyPaint_Base", ao_tex=None)
    for asset_path in ASSETS.list_assets(f"{COAST_ROOT}/Vehicles", recursive=True, include_folder=False):
        clean = str(asset_path).split(".")[0]
        name = clean.rsplit("/", 1)[-1]
        if "BodyPaint" in name and clean != f"{veh_mat_dir}/M_CarBodyPaint_Base":
            folder = clean.rsplit("/", 1)[0]
            ao = None
            for cand in ASSETS.list_assets(folder, recursive=True, include_folder=False):
                if "BodyAO" in str(cand) or "_AO" in str(cand):
                    ao = ASSETS.load_asset(str(cand).split(".")[0])
                    break
            upgrade_car_paint_material(clean, ao_tex=ao)
    if ASSETS.does_asset_exist(f"{COAST_ROOT}/Materials/M_GR86BodyPaint"):
        upgrade_car_paint_material(f"{COAST_ROOT}/Materials/M_GR86BodyPaint", ao_tex=None)

    for glass_path in (f"{veh_mat_dir}/M_CarGlass_Tinted", f"{COAST_ROOT}/Materials/M_GR86Glass"):
        mat = ASSETS.load_asset(glass_path)
        if mat is None:
            continue
        mat.set_editor_property("material_domain", ue.MaterialDomain.MD_SURFACE)
        has_cc = hasattr(ue.MaterialShadingModel, "MSM_CLEAR_COAT")
        mat.set_editor_property("shading_model", ue.MaterialShadingModel.MSM_CLEAR_COAT if has_cc else ue.MaterialShadingModel.MSM_DEFAULT_LIT)
        LIB.connect_material_property(_const3(mat, (0.008, 0.012, 0.018), -320, -100), "", MP.MP_BASE_COLOR)
        LIB.connect_material_property(_const1(mat, 0.16, -320, 40), "", MP.MP_METALLIC)
        LIB.connect_material_property(_const1(mat, 0.022, -320, 140), "", MP.MP_ROUGHNESS)
        LIB.connect_material_property(_const1(mat, 0.98, -320, 240), "", MP.MP_SPECULAR)
        if has_cc and hasattr(MP, "MP_CUSTOM_DATA0") and hasattr(MP, "MP_CUSTOM_DATA1"):
            LIB.connect_material_property(_const1(mat, 1.0, -320, 340), "", MP.MP_CUSTOM_DATA0)
            LIB.connect_material_property(_const1(mat, 0.015, -320, 420), "", MP.MP_CUSTOM_DATA1)
        LIB.recompile_material(mat)
        ASSETS.save_asset(glass_path, only_if_is_dirty=False)

    for alloy_path, col, rgh, met in (
        (f"{veh_mat_dir}/M_CarAlloy_Silver", (0.82, 0.85, 0.90), 0.15, 0.95),
        (f"{veh_mat_dir}/M_CarAlloy_Dark", (0.12, 0.13, 0.15), 0.20, 0.90),
        (f"{veh_mat_dir}/M_CarAlloy_Gold", (0.82, 0.62, 0.22), 0.18, 0.92),
        (f"{veh_mat_dir}/M_CarTire_Rubber", (0.016, 0.018, 0.020), 0.72, 0.0),
    ):
        mat = ASSETS.load_asset(alloy_path)
        if mat is None:
            continue
        LIB.connect_material_property(_const3(mat, col, -320, -80), "", MP.MP_BASE_COLOR)
        LIB.connect_material_property(_const1(mat, met, -320, 40), "", MP.MP_METALLIC)
        LIB.connect_material_property(_const1(mat, rgh, -320, 140), "", MP.MP_ROUGHNESS)
        LIB.connect_material_property(_const1(mat, 0.68 if met > 0.5 else 0.32, -320, 240), "", MP.MP_SPECULAR)
        LIB.recompile_material(mat)
        ASSETS.save_asset(alloy_path, only_if_is_dirty=False)

    ue.log("[ArtUpgrade] Upgraded ClearCoat car paint, glossy glass, alloys & deep black tires")


# ---------------------------------------------------------------------------
# 6. 洁净亮银护栏 + 近似球面 4 档树冠/灌木/草簇/野花材质体系
# ---------------------------------------------------------------------------


def upgrade_guardrail_material(mat_path: str, tint: tuple[float, float, float], use_vc: bool = True) -> None:
    mat = ASSETS.load_asset(mat_path)
    if mat is None:
        return
    td = ASSETS.load_asset(f"{COAST_ROOT}/Textures/guardrail_diff")
    tn = ASSETS.load_asset(f"{COAST_ROOT}/Textures/guardrail_nor")
    tr = ASSETS.load_asset(f"{COAST_ROOT}/Textures/guardrail_rough")
    if not td:
        return

    LIB.delete_all_material_expressions(mat)
    mat.set_editor_property("two_sided", True)

    sd = LIB.create_material_expression(mat, ue.MaterialExpressionTextureSample, -680, -180)
    sd.set_editor_property("texture", td)
    sd.set_editor_property("sampler_type", ue.MaterialSamplerType.SAMPLERTYPE_COLOR)
    # 提亮洁净镀锌钢板，消除旧锈斑灰暗感
    lerp_clean = LIB.create_material_expression(mat, ue.MaterialExpressionLinearInterpolate, -480, -180)
    _connect(sd, "RGB", lerp_clean, "A", f"{mat_path}:CleanA")
    _connect(_const3(mat, tint, -680, -320), "", lerp_clean, "B", f"{mat_path}:CleanB")
    _connect(_const1(mat, 0.48, -680, -400), "", lerp_clean, "Alpha", f"{mat_path}:CleanAlpha")

    if use_vc:
        vc = LIB.create_material_expression(mat, ue.MaterialExpressionVertexColor, -480, -340)
        mul2 = LIB.create_material_expression(mat, ue.MaterialExpressionMultiply, -240, -180)
        _connect(lerp_clean, "", mul2, "A", f"{mat_path}:VC_A")
        _connect(vc, "", mul2, "B", f"{mat_path}:VC_B")
        LIB.connect_material_property(mul2, "", MP.MP_BASE_COLOR)
    else:
        LIB.connect_material_property(lerp_clean, "", MP.MP_BASE_COLOR)

    if tn:
        sn = LIB.create_material_expression(mat, ue.MaterialExpressionTextureSample, -680, 60)
        sn.set_editor_property("texture", tn)
        sn.set_editor_property("sampler_type", ue.MaterialSamplerType.SAMPLERTYPE_NORMAL)
        LIB.connect_material_property(sn, "RGB", MP.MP_NORMAL)
    if tr:
        sr = LIB.create_material_expression(mat, ue.MaterialExpressionTextureSample, -680, 260)
        sr.set_editor_property("texture", tr)
        sr.set_editor_property("sampler_type", ue.MaterialSamplerType.SAMPLERTYPE_LINEAR_COLOR)
        lerp_r = LIB.create_material_expression(mat, ue.MaterialExpressionLinearInterpolate, -320, 260)
        _connect(_const1(mat, 0.22, -520, 380), "", lerp_r, "A", f"{mat_path}:RA")
        _connect(_const1(mat, 0.44, -520, 440), "", lerp_r, "B", f"{mat_path}:RB")
        _connect(sr, "R", lerp_r, "Alpha", f"{mat_path}:RAlpha")
        LIB.connect_material_property(lerp_r, "", MP.MP_ROUGHNESS)
    else:
        LIB.connect_material_property(_const1(mat, 0.30, -320, 260), "", MP.MP_ROUGHNESS)

    LIB.connect_material_property(_const1(mat, 0.84, -320, 400), "", MP.MP_METALLIC)
    LIB.recompile_material(mat)
    ASSETS.save_asset(mat_path, only_if_is_dirty=False)


# 近似球面 4 档清新明暗 + 强逆光透光 SSS 树冠/灌木着色器（借鉴 Hillpasstrail）
FOLIAGE_VARIATION_HLSL = r"""
float3 wpM = WorldPosCm * 0.01;
float3 cellA = floor(wpM * 0.085);
float3 cellB = floor(wpM * 0.26);
float hA = frac(sin(dot(cellA, float3(12.9898, 78.233, 37.719))) * 43758.5453);
float hB = frac(sin(dot(cellB, float3(39.346, 11.135, 83.155))) * 24634.6345);
float macroShift = sin(wpM.x * 0.095 + wpM.y * 0.075) * 0.5 + 0.5;
float treeVar = macroShift * 0.52 + hA * 0.34 + hB * 0.14;

// 鲜活个体色相微变（暖阳嫩绿 <-> 清凉翠绿，绝不发灰发脏）
float3 warmTint = float3(1.16, 1.08, 0.84);
float3 coolTint = float3(0.84, 1.02, 1.12);
float3 hueMod = lerp(coolTint, warmTint, treeVar);

// 近似球面 4 档清新树冠明暗（底暗冷青 -> 中调鲜纯 -> 顶冠阳光暖亮）
float hemiUp = saturate(VertexNormalWS.z * 0.45 + 0.55);
float tMid = smoothstep(0.18, 0.52, hemiUp);
float tLit = smoothstep(0.56, 0.90, hemiUp);

float3 shadCol = LeafBase * float3(0.42, 0.56, 0.70);
float3 midCol  = LeafBase * hueMod * 1.02;
float3 litCol  = LeafBase * hueMod * float3(1.18, 1.16, 0.96);

float3 canopyCol = lerp(shadCol, midCol, tMid);
canopyCol = lerp(canopyCol, litCol, tLit);
canopyCol *= lerp(0.90, 1.12, macroShift * 0.60 + hA * 0.40);

// 克制通透逆光次表面散射（浓郁立体绝不发白发粉）
OutSSS = LeafSSS * hueMod * lerp(0.65, 1.10, tLit * 0.7 + tMid * 0.3);
OutRoughness = lerp(0.58, 0.46, tLit);
return canopyCol;
""".strip()

GRASS_BLADE_HLSL = r"""
// 3D 草簇根暗尖亮垂直渐变 + 明快逆光 SSS（消除死灰平贴感）
float3 wpM = WorldPosCm * 0.01;
float hCell = frac(sin(dot(floor(wpM * 0.8), float2(127.1, 311.7))) * 43758.5453);
float patch = sin(wpM.x * 0.14 + wpM.y * 0.11) * 0.5 + 0.5;
float up = saturate(VertexNormalWS.z * 0.5 + 0.5);
float3 rootCol = GrassBase * float3(0.42, 0.54, 0.52);
float3 tipCol  = GrassBase * float3(1.42, 1.38, 1.04);
float3 hueMod = lerp(float3(0.88, 1.04, 1.06), float3(1.14, 1.06, 0.84), patch * 0.6 + hCell * 0.4);
float3 col = lerp(rootCol, tipCol, smoothstep(0.15, 0.88, up)) * hueMod;
OutSSS = GrassSSS * hueMod * lerp(0.90, 1.45, up);
OutRoughness = lerp(0.62, 0.48, up);
return col;
""".strip()

WILDFLOWER_HLSL = r"""
// 明快多色随机野花簇（每簇按世界坐标在主色/副色间鲜亮跳色，点亮整片路肩！）
float2 cell = floor(WorldPosCm.xy * 0.008);
float h1 = frac(sin(dot(cell, float2(127.1, 311.7))) * 43758.5453);
float h2 = frac(sin(dot(cell + 17.3, float2(269.5, 183.3))) * 43758.5453);
float3 blossom = lerp(FlowerA, FlowerB, step(0.46, h1));
blossom *= lerp(0.88, 1.18, h2);
float up = saturate(VertexNormalWS.z * 0.5 + 0.5);
OutSSS = blossom * lerp(0.65, 1.15, up);
OutRoughness = 0.46;
return blossom * lerp(0.75, 1.18, up);
""".strip()

ROAD_PAINT_HLSL = r"""
// 洁净高对比热熔道路标线：微沥青肌理透底 + 清爽亮白/明黄
float2 pM = WorldPosCm.xy * 0.01;
float n1 = frac(sin(dot(floor(pM * 18.0), float2(127.1, 311.7))) * 43758.5453);
float wear = sin(pM.x * 0.42 + sin(pM.y * 0.34) * 2.0) * 0.5 + 0.5;
float grain = lerp(0.94, 1.04, n1 * 0.5 + wear * 0.5);
OutRoughness = lerp(0.40, 0.62, wear * 0.6 + n1 * 0.4);
return PaintColor * VertCol * grain;
""".strip()


# 全 8 图真正 UE5 线性 PBR 量级鲜活植被色板（浓郁立体、绝不过曝发白）
MAP_FOLIAGE_PALETTES: dict[str, dict[str, tuple[float, float, float]]] = {
    "CoastSprint": {
        "oak0": (0.034, 0.140, 0.020),
        "oak1": (0.054, 0.175, 0.026),
        "oak2": (0.024, 0.105, 0.018),
        "oak_sss": (0.095, 0.260, 0.036),
        "shrub": (0.036, 0.130, 0.022),
        "shrub_sss": (0.085, 0.220, 0.034),
        "grass": (0.042, 0.150, 0.024),
        "grass_sss": (0.095, 0.245, 0.038),
        "flower_a": (0.82, 0.80, 0.72),
        "flower_b": (0.86, 0.64, 0.08),
        "cypress": (0.022, 0.095, 0.024),
    },
    "ExpresswayMorning": {
        "oak0": (0.034, 0.140, 0.020),
        "oak1": (0.054, 0.175, 0.026),
        "oak2": (0.024, 0.105, 0.018),
        "oak_sss": (0.095, 0.260, 0.036),
        "shrub": (0.036, 0.130, 0.022),
        "shrub_sss": (0.085, 0.220, 0.034),
        "grass": (0.042, 0.150, 0.024),
        "grass_sss": (0.095, 0.245, 0.038),
        "flower_a": (0.82, 0.80, 0.72),
        "flower_b": (0.86, 0.64, 0.08),
        "cypress": (0.022, 0.095, 0.024),
    },
    "CoastalLoop": {
        "oak0": (0.034, 0.140, 0.020),
        "oak1": (0.054, 0.175, 0.026),
        "oak2": (0.024, 0.105, 0.018),
        "oak_sss": (0.095, 0.260, 0.036),
        "shrub": (0.036, 0.130, 0.022),
        "shrub_sss": (0.085, 0.220, 0.034),
        "grass": (0.042, 0.150, 0.024),
        "grass_sss": (0.095, 0.245, 0.038),
        "flower_a": (0.82, 0.80, 0.72),
        "flower_b": (0.84, 0.22, 0.30),
        "cypress": (0.022, 0.095, 0.024),
    },
    "EmeraldValley": {
        "oak0": (0.018, 0.120, 0.040),
        "oak1": (0.030, 0.155, 0.050),
        "oak2": (0.012, 0.088, 0.032),
        "oak_sss": (0.055, 0.240, 0.080),
        "shrub": (0.020, 0.110, 0.038),
        "shrub_sss": (0.050, 0.200, 0.072),
        "grass": (0.024, 0.132, 0.044),
        "grass_sss": (0.060, 0.220, 0.075),
        "flower_a": (0.78, 0.84, 0.80),
        "flower_b": (0.30, 0.68, 0.82),
        "cypress": (0.015, 0.085, 0.034),
    },
    "TuscanBend": {
        "oak0": (0.056, 0.138, 0.026),
        "oak1": (0.080, 0.168, 0.032),
        "oak2": (0.042, 0.110, 0.022),
        "oak_sss": (0.140, 0.245, 0.046),
        "shrub": (0.068, 0.142, 0.034),
        "shrub_alt": (0.180, 0.075, 0.320),
        "shrub_sss": (0.145, 0.230, 0.055),
        "grass": (0.115, 0.155, 0.032),
        "grass_sss": (0.200, 0.245, 0.055),
        "flower_a": (0.48, 0.18, 0.72),
        "flower_b": (0.86, 0.64, 0.10),
        "cypress": (0.024, 0.095, 0.026),
    },
    "RidgeClub": {
        "oak0": (0.280, 0.042, 0.008),
        "oak1": (0.380, 0.125, 0.014),
        "oak2": (0.420, 0.245, 0.022),
        "oak_sss": (0.480, 0.190, 0.028),
        "shrub": (0.240, 0.075, 0.016),
        "shrub_alt": (0.340, 0.160, 0.024),
        "shrub_sss": (0.380, 0.145, 0.026),
        "grass": (0.165, 0.118, 0.028),
        "grass_sss": (0.260, 0.185, 0.042),
        "flower_a": (0.82, 0.50, 0.10),
        "flower_b": (0.76, 0.18, 0.06),
        "cypress": (0.026, 0.095, 0.024),
    },
    "CoastFinal": {
        "oak0": (0.085, 0.145, 0.026),
        "oak1": (0.260, 0.115, 0.020),
        "oak2": (0.160, 0.130, 0.024),
        "oak_sss": (0.420, 0.240, 0.042),
        "shrub": (0.110, 0.135, 0.028),
        "shrub_sss": (0.260, 0.180, 0.040),
        "grass": (0.140, 0.145, 0.032),
        "grass_sss": (0.280, 0.200, 0.048),
        "flower_a": (0.84, 0.56, 0.14),
        "flower_b": (0.84, 0.74, 0.54),
        "cypress": (0.030, 0.092, 0.026),
    },
    "ExpresswayAmber": {
        "oak0": (0.340, 0.135, 0.016),
        "oak1": (0.440, 0.235, 0.024),
        "oak2": (0.240, 0.070, 0.014),
        "oak_sss": (0.520, 0.280, 0.038),
        "shrub": (0.220, 0.110, 0.022),
        "shrub_sss": (0.380, 0.200, 0.040),
        "grass": (0.180, 0.135, 0.034),
        "grass_sss": (0.320, 0.220, 0.055),
        "flower_a": (0.84, 0.58, 0.12),
        "flower_b": (0.86, 0.76, 0.56),
        "cypress": (0.032, 0.095, 0.026),
    },
}


def _resolve_map_key(asset_path: str) -> str:
    for key in MAP_FOLIAGE_PALETTES:
        if f"/{key}/" in asset_path or f"M_{key}_" in asset_path:
            return key
    return "CoastSprint"


def _build_custom_foliage_mat(
    mat_path: str,
    code: str,
    desc: str,
    col_a: tuple[float, float, float],
    col_b: tuple[float, float, float],
    in_a: str,
    in_b: str,
) -> None:
    mat = ASSETS.load_asset(mat_path)
    if mat is None:
        return
    LIB.delete_all_material_expressions(mat)
    mat.set_editor_property("two_sided", True)
    mat.set_editor_property("shading_model", ue.MaterialShadingModel.MSM_TWO_SIDED_FOLIAGE)
    LIB.set_base_material_usage(mat, ue.MaterialUsage.MATUSAGE_INSTANCED_STATIC_MESHES)
    LIB.set_base_material_usage(mat, ue.MaterialUsage.MATUSAGE_NANITE)

    n_a = _const3(mat, col_a, -740, -160)
    n_b = _const3(mat, col_b, -740, -20)
    n_wp = LIB.create_material_expression(mat, ue.MaterialExpressionWorldPosition, -740, 120)
    n_vn = LIB.create_material_expression(mat, ue.MaterialExpressionVertexNormalWS, -740, 220)

    custom = LIB.create_material_expression(mat, ue.MaterialExpressionCustom, -260, 40)
    custom.set_editor_property("description", desc)
    custom.set_editor_property("output_type", ue.CustomMaterialOutputType.CMOT_FLOAT3)
    _set_custom_io(
        custom,
        (in_a, in_b, "WorldPosCm", "VertexNormalWS"),
        (
            ("OutSSS", ue.CustomMaterialOutputType.CMOT_FLOAT3),
            ("OutRoughness", ue.CustomMaterialOutputType.CMOT_FLOAT1),
        ),
    )
    custom.set_editor_property("code", code)
    _connect(n_a, "", custom, in_a, f"{mat_path}:{in_a}")
    _connect(n_b, "", custom, in_b, f"{mat_path}:{in_b}")
    _connect(n_wp, "", custom, "WorldPosCm", f"{mat_path}:WorldPosCm")
    _connect(n_vn, "", custom, "VertexNormalWS", f"{mat_path}:VertexNormalWS")

    c_met = _const1(mat, 0.0, -260, 280)
    for src, pin, prop in (
        (custom, "return", MP.MP_BASE_COLOR),
        (custom, "OutSSS", MP.MP_SUBSURFACE_COLOR),
        (custom, "OutRoughness", MP.MP_ROUGHNESS),
        (c_met, "", MP.MP_METALLIC),
    ):
        ok = LIB.connect_material_property(src, pin, prop)
        if not ok and pin == "return":
            ok = LIB.connect_material_property(src, "", prop)
        if not ok:
            raise RuntimeError(f"[ArtUpgrade] 植被材质连接失败: {mat_path}")

    LIB.recompile_material(mat)
    ASSETS.save_asset(mat_path, only_if_is_dirty=False)


def upgrade_foliage_materials() -> None:
    """原地升级全部 8 图橡树叶、灌木、丝柏、草簇与野花材质，显式写入鲜活色板。"""
    counts = {"canopy": 0, "grass": 0, "flower": 0}
    for root in (f"{COAST_ROOT}/Materials", "/Game/Maps"):
        for raw_path in sorted(ASSETS.list_assets(root, recursive=True, include_folder=False)):
            clean = str(raw_path).split(".")[0]
            name = clean.rsplit("/", 1)[-1]
            pal = MAP_FOLIAGE_PALETTES[_resolve_map_key(clean)]

            if "OakLeaf" in name:
                if name.endswith("1"):
                    base = pal["oak1"]
                elif name.endswith("2"):
                    base = pal["oak2"]
                else:
                    base = pal["oak0"]
                _build_custom_foliage_mat(
                    clean, FOLIAGE_VARIATION_HLSL, "SphericalFreshCanopy",
                    base, pal["oak_sss"], "LeafBase", "LeafSSS",
                )
                counts["canopy"] += 1
            elif "ShrubAltLeaf" in name:
                alt_col = pal.get("shrub_alt", pal["shrub"])
                alt_sss = (alt_col[0] * 1.5, alt_col[1] * 1.5, alt_col[2] * 1.4)
                _build_custom_foliage_mat(
                    clean, FOLIAGE_VARIATION_HLSL, "SphericalFreshShrubAlt",
                    alt_col, alt_sss, "LeafBase", "LeafSSS",
                )
                counts["canopy"] += 1
            elif "ShrubLeaf" in name:
                _build_custom_foliage_mat(
                    clean, FOLIAGE_VARIATION_HLSL, "SphericalFreshShrub",
                    pal["shrub"], pal["shrub_sss"], "LeafBase", "LeafSSS",
                )
                counts["canopy"] += 1
            elif "ShrubBark" in name:
                mat = ASSETS.load_asset(clean)
                if mat is not None:
                    LIB.delete_all_material_expressions(mat)
                    mat.set_editor_property("shading_model", ue.MaterialShadingModel.MSM_DEFAULT_LIT)
                    LIB.set_base_material_usage(mat, ue.MaterialUsage.MATUSAGE_INSTANCED_STATIC_MESHES)
                    LIB.set_base_material_usage(mat, ue.MaterialUsage.MATUSAGE_NANITE)
                    LIB.connect_material_property(_const3(mat, (0.15, 0.105, 0.068), -320, -80), "", MP.MP_BASE_COLOR)
                    LIB.connect_material_property(_const1(mat, 0.78, -320, 60), "", MP.MP_ROUGHNESS)
                    LIB.connect_material_property(_const1(mat, 0.0, -320, 160), "", MP.MP_METALLIC)
                    LIB.recompile_material(mat)
                    ASSETS.save_asset(clean, only_if_is_dirty=False)
                    counts["canopy"] += 1
            elif "PropCypress" in name:
                _build_custom_foliage_mat(
                    clean, FOLIAGE_VARIATION_HLSL, "SphericalFreshCypress",
                    pal["cypress"], (pal["cypress"][0] * 1.8, pal["cypress"][1] * 1.8, pal["cypress"][2] * 1.5),
                    "LeafBase", "LeafSSS",
                )
                counts["canopy"] += 1
            elif "GrassFescue" in name or "GrassRye" in name:
                base = pal["grass"] if "Fescue" in name else (
                    pal["grass"][0] * 0.88, pal["grass"][1] * 1.06, pal["grass"][2] * 0.94
                )
                _build_custom_foliage_mat(
                    clean, GRASS_BLADE_HLSL, "GradientSunlitGrass",
                    base, pal["grass_sss"], "GrassBase", "GrassSSS",
                )
                counts["grass"] += 1
            elif "Wildflower" in name:
                _build_custom_foliage_mat(
                    clean, WILDFLOWER_HLSL, "VibrantWildflowerCluster",
                    pal["flower_a"], pal["flower_b"], "FlowerA", "FlowerB",
                )
                counts["flower"] += 1

    ue.log(
        f"[ArtUpgrade] Upgraded foliage materials: canopy/shrub/cypress={counts['canopy']}, "
        f"grass={counts['grass']}, wildflower={counts['flower']}"
    )


def upgrade_road_paint_material(mat_path: str, color: tuple[float, float, float], use_vc: bool = True) -> None:
    mat = ASSETS.load_asset(mat_path)
    if mat is None:
        return
    LIB.delete_all_material_expressions(mat)
    n_col = _const3(mat, color, -660, -120)
    n_wp = LIB.create_material_expression(mat, ue.MaterialExpressionWorldPosition, -660, 40)
    n_vc = (
        LIB.create_material_expression(mat, ue.MaterialExpressionVertexColor, -660, 160)
        if use_vc
        else _const3(mat, (1.0, 1.0, 1.0), -660, 160)
    )
    custom = LIB.create_material_expression(mat, ue.MaterialExpressionCustom, -240, 20)
    custom.set_editor_property("description", "TexturedRoadPaint")
    custom.set_editor_property("output_type", ue.CustomMaterialOutputType.CMOT_FLOAT3)
    _set_custom_io(custom, ("PaintColor", "WorldPosCm", "VertCol"), (("OutRoughness", ue.CustomMaterialOutputType.CMOT_FLOAT1),))
    custom.set_editor_property("code", ROAD_PAINT_HLSL)
    _connect(n_col, "", custom, "PaintColor", f"{mat_path}:PaintColor")
    _connect(n_wp, "", custom, "WorldPosCm", f"{mat_path}:WorldPosCm")
    _connect(n_vc, "", custom, "VertCol", f"{mat_path}:VertCol")

    for src, pin, prop in (
        (custom, "return", MP.MP_BASE_COLOR),
        (custom, "OutRoughness", MP.MP_ROUGHNESS),
        (_const1(mat, 0.0, -240, 240), "", MP.MP_METALLIC),
    ):
        ok = LIB.connect_material_property(src, pin, prop)
        if not ok and pin == "return":
            ok = LIB.connect_material_property(src, "", prop)
    LIB.recompile_material(mat)
    ASSETS.save_asset(mat_path, only_if_is_dirty=False)


def upgrade_boulder_material(mat_path: str, rock_tint: tuple[float, float, float], moss_tint: tuple[float, float, float]) -> None:
    """将巨岩升级为明亮阳光层理岩 + 朝天面鲜翠青苔（告别黑煤球）。"""
    mat = ASSETS.load_asset(mat_path)
    if mat is None:
        return
    LIB.set_base_material_usage(mat, ue.MaterialUsage.MATUSAGE_INSTANCED_STATIC_MESHES)
    bright_rock = (
        min(0.98, rock_tint[0] * 1.12),
        min(0.98, rock_tint[1] * 1.12),
        min(0.98, rock_tint[2] * 1.12),
    )
    upgrade_terrain_material(
        mat_path, bright_rock, moss_tint,
        slope_thresh=0.64, grass_weight=0.46, rock_scale=1.20, meadow_scale=1.15,
        nanite=True, use_vertex_color=False,
    )


def upgrade_chevron_prop_material(mat_path: str) -> None:
    mat = ASSETS.load_asset(mat_path)
    if mat is None:
        return
    LIB.delete_all_material_expressions(mat)
    mat.set_editor_property("two_sided", True)
    vc = LIB.create_material_expression(mat, ue.MaterialExpressionVertexColor, -420, -100)
    LIB.connect_material_property(vc, "", MP.MP_BASE_COLOR)
    LIB.connect_material_property(_const1(mat, 0.16, -320, 80), "", MP.MP_METALLIC)
    LIB.connect_material_property(_const1(mat, 0.26, -320, 180), "", MP.MP_ROUGHNESS)
    LIB.connect_material_property(_const1(mat, 0.78, -320, 280), "", MP.MP_SPECULAR)
    LIB.recompile_material(mat)
    ASSETS.save_asset(mat_path, only_if_is_dirty=False)


# ---------------------------------------------------------------------------
# 7. 全 8 图鲜活次世代配置表与主入口 + Shader 预热清单导出
# ---------------------------------------------------------------------------


MAP_ART_SPECS: tuple[dict, ...] = (
    {
        "prefix": "CoastSprint",
        "mat_dir": "/Game/CoastSprint/Materials",
        "mountain": "M_HeroMountain",
        "cliff": "M_SeaCliffRock",
        "meadow": "M_BluffMeadow",
        "gravel": "M_RoadGravel",
        "ocean": "M_CoastOcean",
        "guardrail": "M_GuardrailSteel",
        "use_vc": False,
        "rock_tint": (0.46, 0.44, 0.40),
        "meadow_tint": (0.095, 0.245, 0.050),
        "cliff_tint": (0.52, 0.49, 0.43),
        "gravel_tint": (0.50, 0.48, 0.44),
        "water_color": (0.0025, 0.024, 0.068),
        "shallow_color": (0.0045, 0.062, 0.092),
        "horizon_tint": (0.012, 0.048, 0.110),
        "water_rough": 0.095,
        "sky_refl_ao": 0.42,
        "guardrail_tint": (0.82, 0.85, 0.89),
    },
    {
        "prefix": "RidgeClub",
        "mat_dir": "/Game/Maps/RidgeClub/Materials",
        "rock_tint": (0.48, 0.42, 0.35),
        "meadow_tint": (0.28, 0.19, 0.055),
        "cliff_tint": (0.52, 0.45, 0.37),
        "gravel_tint": (0.52, 0.46, 0.38),
        "water_color": (0.003, 0.024, 0.062),
        "shallow_color": (0.005, 0.056, 0.086),
        "horizon_tint": (0.015, 0.045, 0.095),
        "water_rough": 0.095,
        "sky_refl_ao": 0.40,
        "cloud_sea_valley": (0.10, 0.13, 0.20),
        "cloud_sea_crest": (0.36, 0.30, 0.23),
        "guardrail_tint": (0.80, 0.83, 0.87),
    },
    {
        "prefix": "CoastFinal",
        "mat_dir": "/Game/Maps/CoastFinal/Materials",
        "rock_tint": (0.58, 0.36, 0.26),
        "meadow_tint": (0.26, 0.18, 0.078),
        "cliff_tint": (0.64, 0.40, 0.28),
        "gravel_tint": (0.56, 0.40, 0.32),
        "water_color": (0.002, 0.011, 0.036),
        "shallow_color": (0.004, 0.024, 0.052),
        "horizon_tint": (0.032, 0.022, 0.028),
        "water_rough": 0.105,
        "sky_refl_ao": 0.24,
        "guardrail_tint": (0.84, 0.78, 0.74),
    },
    {
        "prefix": "EmeraldValley",
        "mat_dir": "/Game/Maps/EmeraldValley/Materials",
        "rock_tint": (0.38, 0.42, 0.40),
        "meadow_tint": (0.052, 0.205, 0.068),
        "cliff_tint": (0.42, 0.46, 0.44),
        "gravel_tint": (0.46, 0.48, 0.46),
        "water_color": (0.002, 0.032, 0.044),
        "shallow_color": (0.005, 0.068, 0.064),
        "horizon_tint": (0.008, 0.042, 0.058),
        "water_rough": 0.090,
        "sky_refl_ao": 0.34,
        "cloud_sea_valley": (0.045, 0.095, 0.115),
        "cloud_sea_crest": (0.175, 0.245, 0.255),
        "guardrail_tint": (0.80, 0.84, 0.87),
    },
    {
        "prefix": "TuscanBend",
        "mat_dir": "/Game/Maps/TuscanBend/Materials",
        "rock_tint": (0.54, 0.48, 0.38),
        "meadow_tint": (0.25, 0.26, 0.065),
        "cliff_tint": (0.58, 0.52, 0.40),
        "gravel_tint": (0.56, 0.50, 0.42),
        "water_color": (0.003, 0.026, 0.066),
        "shallow_color": (0.005, 0.062, 0.090),
        "horizon_tint": (0.012, 0.046, 0.105),
        "water_rough": 0.095,
        "sky_refl_ao": 0.42,
        "guardrail_tint": (0.82, 0.82, 0.80),
    },
    {
        "prefix": "CoastalLoop",
        "mat_dir": "/Game/Maps/CoastalLoop/Materials",
        "rock_tint": (0.64, 0.62, 0.56),
        "meadow_tint": (0.105, 0.255, 0.056),
        "cliff_tint": (0.68, 0.66, 0.60),
        "gravel_tint": (0.58, 0.56, 0.50),
        "water_color": (0.002, 0.028, 0.076),
        "shallow_color": (0.004, 0.078, 0.108),
        "horizon_tint": (0.010, 0.052, 0.120),
        "water_rough": 0.090,
        "sky_refl_ao": 0.44,
        "guardrail_tint": (0.84, 0.87, 0.90),
    },
    {
        "prefix": "ExpresswayMorning",
        "mat_dir": "/Game/Maps/ExpresswayMorning/Materials",
        "rock_tint": (0.46, 0.44, 0.40),
        "meadow_tint": (0.095, 0.245, 0.050),
        "cliff_tint": (0.52, 0.49, 0.43),
        "gravel_tint": (0.50, 0.48, 0.44),
        "water_color": (0.002, 0.022, 0.064),
        "shallow_color": (0.004, 0.056, 0.088),
        "horizon_tint": (0.010, 0.044, 0.106),
        "water_rough": 0.095,
        "sky_refl_ao": 0.36,
        "guardrail_tint": (0.82, 0.85, 0.89),
    },
    {
        "prefix": "ExpresswayAmber",
        "mat_dir": "/Game/Maps/ExpresswayAmber/Materials",
        "rock_tint": (0.52, 0.32, 0.22),
        "meadow_tint": (0.26, 0.175, 0.065),
        "cliff_tint": (0.58, 0.36, 0.24),
        "gravel_tint": (0.54, 0.40, 0.30),
        "water_color": (0.0025, 0.013, 0.040),
        "shallow_color": (0.005, 0.026, 0.056),
        "horizon_tint": (0.036, 0.026, 0.028),
        "water_rough": 0.105,
        "sky_refl_ao": 0.26,
        "guardrail_tint": (0.84, 0.78, 0.72),
    },
)


def upgrade_all_water_and_cloud_sea() -> None:
    """仅升级全部 8 图的海面、溪流与山谷云海材质（快速精确修复水体泛白）。"""
    for spec in MAP_ART_SPECS:
        p = spec["prefix"]
        mdir = spec["mat_dir"]
        use_vc = spec.get("use_vc", True)
        m_ocn = f"{mdir}/{spec.get('ocean', f'M_{p}_Ocean')}"
        m_str = f"{mdir}/M_{p}_Stream"
        m_cld = f"{mdir}/M_{p}_CloudSea"

        upgrade_ocean_material(
            m_ocn,
            spec["water_color"],
            spec["shallow_color"],
            spec["horizon_tint"],
            base_rough=spec.get("water_rough", 0.095),
            sky_refl_ao=spec.get("sky_refl_ao", 0.42),
            use_vertex_color=use_vc,
        )
        if ASSETS.does_asset_exist(m_str):
            upgrade_ocean_material(
                m_str,
                spec["water_color"],
                spec["shallow_color"],
                spec["horizon_tint"],
                base_rough=max(0.08, spec.get("water_rough", 0.095) - 0.005),
                sky_refl_ao=spec.get("sky_refl_ao", 0.42),
                use_vertex_color=use_vc,
            )
        if ASSETS.does_asset_exist(m_cld) and "cloud_sea_valley" in spec:
            upgrade_cloud_sea_material(
                m_cld,
                spec["cloud_sea_valley"],
                spec["cloud_sea_crest"],
                use_vertex_color=use_vc,
            )
        ue.log(f"[ArtUpgrade] Upgraded water/cloud-sea materials: {p}")


def export_shader_prewarm_manifest() -> None:
    """扫描所有关键车辆网格、驾驶舱网格与全 8 图材质，输出供首次启动着色器预编译系统读取的 JSON 清单。"""
    meshes: list[str] = []
    materials: list[str] = []

    for root in (f"{COAST_ROOT}/Vehicles", f"{COAST_ROOT}/Materials", "/Game/Maps"):
        for raw_path in sorted(ASSETS.list_assets(root, recursive=True, include_folder=False)):
            clean = str(raw_path).split(".")[0]
            name = clean.rsplit("/", 1)[-1]
            if name.startswith("SM_"):
                meshes.append(f"{clean}.{name}")
            elif name.startswith("M_") or name.startswith("MI_"):
                materials.append(f"{clean}.{name}")

    reg_path = PROJECT_DIR / "Saved" / "Cooked" / "Windows" / "CoastalCareerUE" / "AssetRegistry.bin"
    if reg_path.is_file():
        reg_bytes = reg_path.read_bytes()
        meshes = [m for m in meshes if m.split(".")[0].encode("utf-8") in reg_bytes]
        materials = [m for m in materials if m.split(".")[0].encode("utf-8") in reg_bytes]

    payload = {
        "schema_version": 1,
        "assets": meshes + materials,
        "meshes": meshes,
        "materials": materials,
    }
    MANIFEST_OUT.parent.mkdir(parents=True, exist_ok=True)
    MANIFEST_OUT.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    ue.log(f"[ArtUpgrade] Exported shader prewarm manifest: {len(meshes)} meshes, {len(materials)} materials -> {MANIFEST_OUT}")


def main() -> None:
    cmdline_tokens = ue.SystemLibrary.get_command_line().lower().split()
    if "-manifestonly" in cmdline_tokens:
        export_shader_prewarm_manifest()
        return
    if "-wateronly" in cmdline_tokens:
        upgrade_all_water_and_cloud_sea()
        export_shader_prewarm_manifest()
        ue.log("[ArtUpgrade] Water & CloudSea Upgrade Complete!")
        return

    # 1) 导入全部 5 套全新 2048x2048 幂次高清洁净 PBR 贴图
    import_all_overhaul_textures()

    # 2) 全面升级 8 张地图地形/远山/崖壁/草坡/碎石/海面/云海/护栏/标线/巨岩材质
    for spec in MAP_ART_SPECS:
        p = spec["prefix"]
        mdir = spec["mat_dir"]
        use_vc = spec.get("use_vc", True)
        m_mtn = f"{mdir}/{spec.get('mountain', f'M_{p}_Mountain')}"
        m_clf = f"{mdir}/{spec.get('cliff', f'M_{p}_Cliff')}"
        m_mdw = f"{mdir}/{spec.get('meadow', f'M_{p}_Meadow')}"
        m_grv = f"{mdir}/{spec.get('gravel', f'M_{p}_Gravel')}"
        m_ocn = f"{mdir}/{spec.get('ocean', f'M_{p}_Ocean')}"
        m_str = f"{mdir}/M_{p}_Stream"
        m_cld = f"{mdir}/M_{p}_CloudSea"
        m_grd = f"{mdir}/{spec.get('guardrail', f'M_{p}_Guardrail')}"

        upgrade_terrain_material(
            m_mtn, spec["rock_tint"], spec["meadow_tint"],
            slope_thresh=0.66, grass_weight=0.76, rock_scale=0.42, meadow_scale=0.38,
            nanite=True, use_vertex_color=use_vc,
        )
        upgrade_terrain_material(
            m_clf, spec["cliff_tint"], spec["meadow_tint"],
            slope_thresh=0.72, grass_weight=0.58, rock_scale=0.68, meadow_scale=0.58,
            nanite=False, use_vertex_color=use_vc,
        )
        upgrade_terrain_material(
            m_mdw, spec["cliff_tint"], spec["meadow_tint"],
            slope_thresh=0.54, grass_weight=0.94, rock_scale=0.82, meadow_scale=0.92,
            nanite=False, use_vertex_color=use_vc,
        )
        upgrade_terrain_material(
            m_grv, spec["gravel_tint"], spec["meadow_tint"],
            slope_thresh=0.82, grass_weight=0.22, rock_scale=1.35, meadow_scale=0.90,
            nanite=False, use_vertex_color=use_vc, use_gravel_diff=True,
        )
        upgrade_ocean_material(
            m_ocn,
            spec["water_color"],
            spec["shallow_color"],
            spec["horizon_tint"],
            base_rough=spec.get("water_rough", 0.095),
            sky_refl_ao=spec.get("sky_refl_ao", 0.42),
            use_vertex_color=use_vc,
        )
        if ASSETS.does_asset_exist(m_str):
            upgrade_ocean_material(
                m_str,
                spec["water_color"],
                spec["shallow_color"],
                spec["horizon_tint"],
                base_rough=max(0.08, spec.get("water_rough", 0.095) - 0.005),
                sky_refl_ao=spec.get("sky_refl_ao", 0.42),
                use_vertex_color=use_vc,
            )
        if ASSETS.does_asset_exist(m_cld) and "cloud_sea_valley" in spec:
            upgrade_cloud_sea_material(
                m_cld,
                spec["cloud_sea_valley"],
                spec["cloud_sea_crest"],
                use_vertex_color=use_vc,
            )
        upgrade_guardrail_material(m_grd, spec["guardrail_tint"], use_vc=use_vc)

        m_pw = f"{mdir}/M_PaintWhite" if p == "CoastSprint" else f"{mdir}/M_{p}_PaintWhite"
        m_py = f"{mdir}/M_PaintYellow" if p == "CoastSprint" else f"{mdir}/M_{p}_PaintYellow"
        m_rk = f"{mdir}/M_HeroRock" if p == "CoastSprint" else f"{mdir}/M_{p}_HeroRock"
        m_pv = f"{mdir}/M_{p}_PropVertexColor"
        upgrade_road_paint_material(m_pw, (0.94, 0.94, 0.92), use_vc=use_vc)
        upgrade_road_paint_material(m_py, (0.98, 0.72, 0.08), use_vc=use_vc)
        upgrade_boulder_material(m_rk, spec["cliff_tint"], spec["meadow_tint"])
        if ASSETS.does_asset_exist(m_pv):
            upgrade_chevron_prop_material(m_pv)
        ue.log(f"[ArtUpgrade] Upgraded map art materials: {p}")

    # 3) 升级全 8 图树冠、灌木、丝柏、草簇与野花材质
    upgrade_foliage_materials()

    # 4) 升级 8 款车辆双层金属清漆、高反光玻璃、金属轮毂与深黑轮胎
    upgrade_vehicle_materials()

    # 5) 导出首次启动着色器预编译资产清单
    export_shader_prewarm_manifest()
    ue.log("[ArtUpgrade] Visual Overhaul V3 Complete!")


if __name__ == "__main__":
    main()
