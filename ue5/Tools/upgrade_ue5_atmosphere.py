"""在 Unreal Engine 5.8 Editor 中一键升级 CoastalDrive 全 8 张地图的核心后处理与晴雨分治沥青材质（UE5-VISUAL-OVERHAUL-V3）：

1. 创建/更新全局材质参数集 `/Game/CoastSprint/Materials/MPC_CoastalAtmosphere`；
2. 升级电影后处理材质 `/Game/CoastSprint/Materials/M_PP_CoastalAtmosphere`：
   - 接入 AMD FidelityFX 风格深度感知 5-tap CAS 锐化（0–160 m 近中景刀切级清晰，跳过天空与极远山体零噪点）；
   - 柔和局部通透增鲜（Local Vibrance）；
   - 保留 165+ km/h 外围微动感模糊与克制远景太阳光晕，常驻 Weight=1.0 零切换闪烁；
3. 升级全部 8 张地图的晴雨分治沥青主材质：
   - 晴朗赛道（Wetness <= 0.18）：彻底关闭大面积模糊蜡膜水洼，呈现干爽深炭灰高微对比玄武岩颗粒与细腻胎痕；
   - 雨后/水汽赛道（Wetness > 0.18）：仅在低洼排水带生成边界清晰、镜面高反光（0.045–0.12）的局部分散水洼。
"""

from __future__ import annotations

import unreal as ue

ASSETS = ue.get_editor_subsystem(ue.EditorAssetSubsystem)
ASSET_TOOLS = ue.AssetToolsHelpers.get_asset_tools()
LIB = ue.MaterialEditingLibrary
MP = ue.MaterialProperty

COAST_ROOT = "/Game/CoastSprint"
COAST_MAT_DIR = f"{COAST_ROOT}/Materials"
MPC_PATH = f"{COAST_MAT_DIR}/MPC_CoastalAtmosphere"
PP_MAT_PATH = f"{COAST_MAT_DIR}/M_PP_CoastalAtmosphere"


# 干净利落的深中性/微冷灰沥青色板（不再发紫/发褐/发灰白）
ASPHALT_SPECS: tuple[tuple[str, str, tuple[float, float, float], float | None, bool], ...] = (
    (
        "/Game/CoastSprint/Materials/M_CoastAsphalt",
        "/Game/CoastSprint/Textures/asphalt_diff",
        (0.56, 0.59, 0.63),
        None,
        False,
    ),
    (
        "/Game/Maps/RidgeClub/Materials/M_RidgeClub_Asphalt",
        "/Game/CoastSprint/Textures/asphalt_diff",
        (0.58, 0.60, 0.63),
        None,
        True,
    ),
    (
        "/Game/Maps/CoastFinal/Materials/M_CoastFinal_Asphalt",
        "/Game/CoastSprint/Textures/asphalt_diff",
        (0.54, 0.55, 0.58),
        None,
        True,
    ),
    (
        "/Game/Maps/EmeraldValley/Materials/M_EmeraldValley_Asphalt",
        "/Game/CoastSprint/Textures/asphalt_diff",
        (0.52, 0.56, 0.60),
        None,
        True,
    ),
    (
        "/Game/Maps/TuscanBend/Materials/M_TuscanBend_Asphalt",
        "/Game/CoastSprint/Textures/asphalt_diff",
        (0.60, 0.60, 0.58),
        None,
        True,
    ),
    (
        "/Game/Maps/CoastalLoop/Materials/M_CoastalLoop_Asphalt",
        "/Game/CoastSprint/Textures/asphalt_diff",
        (0.56, 0.59, 0.64),
        None,
        True,
    ),
    (
        "/Game/Maps/ExpresswayMorning/Materials/M_ExpresswayMorning_Asphalt",
        "/Game/CoastSprint/Textures/asphalt_diff",
        (0.56, 0.59, 0.63),
        None,
        True,
    ),
    (
        "/Game/Maps/ExpresswayAmber/Materials/M_ExpresswayAmber_Asphalt",
        "/Game/CoastSprint/Textures/asphalt_diff",
        (0.56, 0.56, 0.58),
        None,
        True,
    ),
)


def _set_prop(obj, name: str, val) -> None:
    obj.set_editor_property(name, val)


def _lin(rgb: tuple[float, float, float], a: float = 1.0) -> ue.LinearColor:
    return ue.LinearColor(float(rgb[0]), float(rgb[1]), float(rgb[2]), float(a))


def build_mpc():
    """创建或增量补全全局材质参数集 MPC_CoastalAtmosphere（保留既有参数 GUID）。"""
    mpc = ASSETS.load_asset(MPC_PATH) if ASSETS.does_asset_exist(MPC_PATH) else None
    is_new = mpc is None
    if is_new:
        mpc = ASSET_TOOLS.create_asset(
            "MPC_CoastalAtmosphere",
            COAST_MAT_DIR,
            ue.MaterialParameterCollection,
            ue.MaterialParameterCollectionFactoryNew(),
        )
    if mpc is None:
        raise RuntimeError(f"无法创建材质参数集: {MPC_PATH}")

    scalar_defs = (
        ("SpeedNorm", 0.0),
        ("RoadWetness", 0.08),
        ("BrakeGlow", 0.0),
        ("RadialBlurStrength", 0.0),
        ("CAShiftStrength", 0.0),
        ("SunGlowStrength", 0.0),
        ("SunVis", 0.0),
        ("IsDriving", 0.0),
    )
    vector_defs = (
        ("PlayerWorldPos", (0.0, 0.0, 0.0, 1.0)),
        ("PlayerForward", (1.0, 0.0, 0.0, 0.0)),
        ("PlayerRight", (0.0, 1.0, 0.0, 0.0)),
        ("SunScreenUV", (0.5, 0.25, 1.7778, 0.0)),
        ("SunGlowColor", (1.0, 0.86, 0.62, 1.0)),
        ("PuddleSkyTint", (0.38, 0.68, 0.96, 1.0)),
    )

    existing_scalars = list(mpc.get_editor_property("scalar_parameters"))
    existing_vectors = list(mpc.get_editor_property("vector_parameters"))
    have_s = {str(p.get_editor_property("parameter_name")) for p in existing_scalars}
    have_v = {str(p.get_editor_property("parameter_name")) for p in existing_vectors}

    changed = is_new
    for pname, default_val in scalar_defs:
        if pname not in have_s:
            p = ue.CollectionScalarParameter()
            p.set_editor_property("parameter_name", pname)
            p.set_editor_property("default_value", float(default_val))
            existing_scalars.append(p)
            changed = True

    for pname, rgba in vector_defs:
        if pname not in have_v:
            p = ue.CollectionVectorParameter()
            p.set_editor_property("parameter_name", pname)
            p.set_editor_property("default_value", ue.LinearColor(*rgba))
            existing_vectors.append(p)
            changed = True

    if changed:
        mpc.set_editor_property("scalar_parameters", existing_scalars)
        mpc.set_editor_property("vector_parameters", existing_vectors)
        ASSETS.save_asset(MPC_PATH, only_if_is_dirty=False)
        ue.log(f"[Atmosphere] Updated MPC {MPC_PATH} ({len(existing_scalars)} scalars, {len(existing_vectors)} vectors)")
    else:
        ue.log(f"[Atmosphere] Preserved existing MPC {MPC_PATH} GUIDs")
    return mpc


def _rebind_mpc_nodes(mat, mpc, expected_names: tuple[str, ...]) -> int:
    rebound = 0
    for idx, pname in enumerate(expected_names):
        node = ue.find_object(mat, f"MaterialExpressionCollectionParameter_{idx}")
        if node is not None:
            node.set_editor_property("collection", None)
            node.set_editor_property("collection", mpc)
            node.set_editor_property("parameter_name", "")
            node.set_editor_property("parameter_name", pname)
            rebound += 1
    return rebound


def _make_mpc_param(mat, mpc, param_name: str, x: int, y: int):
    node = LIB.create_material_expression(mat, ue.MaterialExpressionCollectionParameter, x, y)
    node.set_editor_property("collection", mpc)
    node.set_editor_property("parameter_name", param_name)
    return node


def _set_custom_inputs(custom_node, names: tuple[str, ...]):
    items = []
    for n in names:
        inp = ue.CustomInput()
        inp.set_editor_property("input_name", n)
        items.append(inp)
    custom_node.set_editor_property("inputs", items)


def _set_custom_additional_outputs(custom_node, outputs: tuple[tuple[str, object], ...]):
    items = []
    for name, ctype in outputs:
        out = ue.CustomOutput()
        out.set_editor_property("output_name", name)
        out.set_editor_property("output_type", ctype)
        items.append(out)
    custom_node.set_editor_property("additional_outputs", items)


def _connect_checked(src, src_pin: str, dst, dst_pin: str, ctx: str) -> None:
    ok = LIB.connect_material_expressions(src, src_pin, dst, dst_pin)
    if not ok:
        raise RuntimeError(f"[Atmosphere] 连线失败 ({ctx}): {src.get_name()}.{src_pin} -> {dst.get_name()}.{dst_pin}")


def _find_existing_custom(mat, expected_desc: str):
    for idx in range(8):
        cand = ue.find_object(mat, f"MaterialExpressionCustom_{idx}")
        if cand is not None:
            try:
                if str(cand.get_editor_property("description")) == expected_desc:
                    return cand
            except Exception:
                pass
    return None


def build_post_process_material(mpc):
    """创建或原地更新后处理材质 M_PP_CoastalAtmosphere（深度感知 CAS 锐化 + 通透微鲜活 + 极速边角模糊 + 克制远景太阳光晕）。"""
    hlsl = r"""
float3 col = BaseCol;
float2 uv = ViewUV;
float aspect = max(SunUV.z, 0.5);

// 1) AMD FidelityFX 风格深度感知 5-tap CAS 锐化（0-160m 近中景清脆锐利，严格跳过天空与极远山体零噪点）
float casMask = 1.0 - smoothstep(11000.0, 22000.0, BaseDepth);
if (casMask > 0.01)
{
    float2 texel = View.ViewSizeAndInvSize.zw;
    float2 uvN = clamp(uv + float2(0.0, -texel.y), float2(0.001, 0.001), float2(0.999, 0.999));
    float2 uvS = clamp(uv + float2(0.0,  texel.y), float2(0.001, 0.001), float2(0.999, 0.999));
    float2 uvE = clamp(uv + float2( texel.x, 0.0), float2(0.001, 0.001), float2(0.999, 0.999));
    float2 uvW = clamp(uv + float2(-texel.x, 0.0), float2(0.001, 0.001), float2(0.999, 0.999));

    float3 cN = SceneTextureLookup(ViewportUVToSceneTextureUV(uvN, 14), 14, false).rgb;
    float3 cS = SceneTextureLookup(ViewportUVToSceneTextureUV(uvS, 14), 14, false).rgb;
    float3 cE = SceneTextureLookup(ViewportUVToSceneTextureUV(uvE, 14), 14, false).rgb;
    float3 cW = SceneTextureLookup(ViewportUVToSceneTextureUV(uvW, 14), 14, false).rgb;

    float3 mn = min(col, min(min(cN, cS), min(cE, cW)));
    float3 mx = max(col, max(max(cN, cS), max(cE, cW)));
    float3 amp = saturate(min(mn, 1.0 - mx) / max(mx, float3(1e-4, 1e-4, 1e-4)));
    float3 w = sqrt(amp) * (-0.165 * 0.62 * casMask);
    col = saturate((col + (cN + cS + cE + cW) * w) / max(1.0 + 4.0 * w, float3(0.25, 0.25, 0.25)));
}

// 2) 温和局部清透增鲜（Local Vibrance：优先提纯中低饱和自然景物，不令已高饱和区域爆色）
{
    float lum = dot(col, float3(0.2126, 0.7152, 0.0722));
    float maxC = max(col.r, max(col.g, col.b));
    float minC = min(col.r, min(col.g, col.b));
    float sat = maxC - minC;
    float vib = (1.0 - saturate(sat * 1.45)) * 0.09;
    col = saturate(lerp(float3(lum, lum, lum), col, 1.0 + vib));
}

// 3) 极克制极速边角动感模糊（仅 165+ km/h 极速时作用于最外围边角，主车与驾驶舱 100% 原生锐利）
if (RadialBlur > 0.002)
{
    float2 center = float2(0.50, 0.48);
    float2 dir = uv - center;
    float rDist = length(dir * float2(aspect, 1.0));
    float edgeW = smoothstep(0.66, 1.05, rDist);

    float depthSafe = smoothstep(1800.0, 3000.0, BaseDepth);
    float2 carRel = (uv - float2(0.50, 0.72)) / float2(0.38, 0.36);
    float carSafe = smoothstep(0.98, 1.48, dot(carRel, carRel));
    float blurW = edgeW * depthSafe * carSafe * RadialBlur;

    if (blurW > 0.005)
    {
        float2 stepUV = dir * (0.009 * blurW);
        float3 acc = col * 0.46;
        float wSum = 0.46;
        [unroll]
        for (int i = 1; i <= 4; ++i)
        {
            float fi = (float)i / 4.0;
            float2 sUV = clamp(uv - stepUV * fi, float2(0.002, 0.002), float2(0.998, 0.998));
            float sDepth = SceneTextureLookup(ViewportUVToSceneTextureUV(sUV, 1), 1, false).r;
            float sSafe = smoothstep(1500.0, 2600.0, sDepth);
            float w = (1.0 - fi * 0.55) * sSafe;
            if (w > 0.001)
            {
                float3 sCol = SceneTextureLookup(ViewportUVToSceneTextureUV(sUV, 14), 14, false).rgb;
                acc += sCol * w;
                wSum += w;
            }
        }
        float3 blurred = acc / max(wSum, 1e-4);
        col = lerp(col, blurred, saturate(blurW * 0.36));
    }
}

// 4) 克制的远景太阳前向大气光晕（仅限极远天空与海平线）
if (SunAmt > 0.001)
{
    float2 dSun = (uv - SunUV.xy) * float2(aspect, 1.0);
    float dist2 = dot(dSun, dSun);
    float halo = exp(-dist2 * 6.8) * 0.62 + exp(-dist2 * 1.9) * 0.38;
    float farMask = smoothstep(11000.0, 36000.0, BaseDepth);
    float3 glow = SunCol.rgb * (halo * farMask * SunAmt);
    col = col + glow * (1.0 - saturate(col) * 0.65);
}

return saturate(col);
""".strip()

    mat = ASSETS.load_asset(PP_MAT_PATH) if ASSETS.does_asset_exist(PP_MAT_PATH) else None
    if mat is not None:
        existing_custom = _find_existing_custom(mat, "CoastalSpeedBlurAndSunGlow")
        if existing_custom is not None:
            rebound = _rebind_mpc_nodes(
                mat,
                mpc,
                ("RadialBlurStrength", "CAShiftStrength", "SunScreenUV", "SunGlowColor", "SunGlowStrength"),
            )
            existing_custom.set_editor_property("code", hlsl)
            LIB.recompile_material(mat)
            ASSETS.save_asset(PP_MAT_PATH, only_if_is_dirty=False)
            ue.log(f"[Atmosphere] Updated PostProcess HLSL in-place with depth-aware CAS (rebound={rebound}) & saved {PP_MAT_PATH}")
            return mat
    if mat is None:
        mat = ASSET_TOOLS.create_asset("M_PP_CoastalAtmosphere", COAST_MAT_DIR, ue.Material, ue.MaterialFactoryNew())

    mat.set_editor_property("material_domain", ue.MaterialDomain.MD_POST_PROCESS)
    bl_enum = ue.BlendableLocation
    for cand in ("BL_SCENE_COLOR_AFTER_TONEMAPPING", "BL_AFTER_TONEMAPPING", "BL_BEFORE_TONEMAPPING"):
        if hasattr(bl_enum, cand):
            mat.set_editor_property("blendable_location", getattr(bl_enum, cand))
            break

    st_col = LIB.create_material_expression(mat, ue.MaterialExpressionSceneTexture, -780, -280)
    st_col.set_editor_property("scene_texture_id", ue.SceneTextureId.PPI_POST_PROCESS_INPUT0)
    st_col.set_editor_property("filtered", True)

    mask_rgb = LIB.create_material_expression(mat, ue.MaterialExpressionComponentMask, -520, -280)
    _set_prop(mask_rgb, "r", True)
    _set_prop(mask_rgb, "g", True)
    _set_prop(mask_rgb, "b", True)
    _set_prop(mask_rgb, "a", False)
    _connect_checked(st_col, "Color", mask_rgb, "", "PP_ColMask")

    st_depth = LIB.create_material_expression(mat, ue.MaterialExpressionSceneTexture, -780, -80)
    st_depth.set_editor_property("scene_texture_id", ue.SceneTextureId.PPI_SCENE_DEPTH)
    st_depth.set_editor_property("filtered", False)

    mask_r = LIB.create_material_expression(mat, ue.MaterialExpressionComponentMask, -520, -80)
    _set_prop(mask_r, "r", True)
    _set_prop(mask_r, "g", False)
    _set_prop(mask_r, "b", False)
    _set_prop(mask_r, "a", False)
    _connect_checked(st_depth, "Color", mask_r, "", "PP_DepthMask")

    screen_pos = LIB.create_material_expression(mat, ue.MaterialExpressionScreenPosition, -780, 110)

    p_blur = _make_mpc_param(mat, mpc, "RadialBlurStrength", -780, 260)
    p_ca = _make_mpc_param(mat, mpc, "CAShiftStrength", -780, 380)
    p_sun_uv = _make_mpc_param(mat, mpc, "SunScreenUV", -780, 500)
    p_sun_col = _make_mpc_param(mat, mpc, "SunGlowColor", -780, 620)
    p_sun_amt = _make_mpc_param(mat, mpc, "SunGlowStrength", -780, 740)

    custom = LIB.create_material_expression(mat, ue.MaterialExpressionCustom, -180, 120)
    custom.set_editor_property("description", "CoastalSpeedBlurAndSunGlow")
    custom.set_editor_property("output_type", ue.CustomMaterialOutputType.CMOT_FLOAT3)
    _set_custom_inputs(
        custom,
        ("BaseCol", "BaseDepth", "ViewUV", "RadialBlur", "CAShift", "SunUV", "SunCol", "SunAmt"),
    )
    custom.set_editor_property("code", hlsl)

    _connect_checked(mask_rgb, "", custom, "BaseCol", "PP_BaseCol")
    _connect_checked(mask_r, "", custom, "BaseDepth", "PP_BaseDepth")
    _connect_checked(screen_pos, "ViewportUV", custom, "ViewUV", "PP_ViewUV")
    _connect_checked(p_blur, "", custom, "RadialBlur", "PP_RadialBlur")
    _connect_checked(p_ca, "", custom, "CAShift", "PP_CAShift")
    _connect_checked(p_sun_uv, "", custom, "SunUV", "PP_SunUV")
    _connect_checked(p_sun_col, "", custom, "SunCol", "PP_SunCol")
    _connect_checked(p_sun_amt, "", custom, "SunAmt", "PP_SunAmt")

    if not LIB.connect_material_property(custom, "", MP.MP_EMISSIVE_COLOR):
        raise RuntimeError("[Atmosphere] 连接 M_PP_CoastalAtmosphere EmissiveColor 失败")

    LIB.recompile_material(mat)
    ASSETS.save_asset(PP_MAT_PATH, only_if_is_dirty=False)
    ue.log(f"[Atmosphere] Compiled & saved PostProcess material {PP_MAT_PATH}")
    return mat


WET_ASPHALT_HLSL = r"""
// 晴雨分治 + 干爽颗粒咬合公路沥青着色器（彻底消灭晴天灰蓝蜡膜油糊！）
struct WetNoise
{
    static float Hash21(float2 p)
    {
        float3 p3 = frac(float3(p.x, p.y, p.x) * 0.1031);
        p3 += dot(p3, p3.yzx + 33.33);
        return frac((p3.x + p3.y) * p3.z);
    }

    static float ValueNoise(float2 p)
    {
        float2 i = floor(p);
        float2 f = frac(p);
        float2 u = f * f * f * (f * (f * 6.0 - 15.0) + 10.0);
        float a = Hash21(i + float2(0.0, 0.0));
        float b = Hash21(i + float2(1.0, 0.0));
        float c = Hash21(i + float2(0.0, 1.0));
        float d = Hash21(i + float2(1.0, 1.0));
        return lerp(lerp(a, b, u.x), lerp(c, d, u.x), u.y);
    }
};

float wet = saturate(Wetness);
float2 pM = WorldPosCm.xy * 0.01;
float camDistM = length(WorldPosCm - CamPosCm) * 0.01;

// 1) 宏观路面磨损 + 细腻顺路向轮胎磨光压痕
float macroTone = WetNoise::ValueNoise(pM * 0.032 + float2(3.1, -7.4));
float rutWave = WetNoise::ValueNoise(pM * float2(0.06, 0.85) + float2(1.7, -4.2));
float tirePolish = smoothstep(0.36, 0.78, rutWave);

// 2) 晴雨分治：Wetness <= 0.18 保持 100% 干爽锐利炭灰沥青；Wetness > 0.18 生成边界清晰的局部分散水洼（约 18-24%）
float puddle = 0.0;
float damp = 0.0;
if (wet > 0.18)
{
    float wetActive = saturate((wet - 0.18) / 0.45);
    float warpX = WetNoise::ValueNoise(pM * 0.048 + float2(13.7, 4.1)) - 0.5;
    float warpY = WetNoise::ValueNoise(pM * 0.048 + float2(-6.3, 19.2)) - 0.5;
    float2 pw = pM * float2(0.50, 1.30) + float2(warpX * 4.5, warpY * 2.2);

    float nMacro = WetNoise::ValueNoise(pw * 0.088);
    float nMid   = WetNoise::ValueNoise(pw * 0.24 + float2(5.2, -3.8));
    float nFine  = WetNoise::ValueNoise(pM * 0.68 + float2(-11.4, 8.6));
    float basin  = nMacro * 0.52 + nMid * 0.34 + nFine * 0.14;

    float thresh = lerp(0.76, 0.64, wetActive);
    puddle = smoothstep(thresh, thresh + 0.045, basin) * wetActive;
    damp   = smoothstep(thresh - 0.11, thresh + 0.01, basin) * wetActive;
}

// 3) 深邃干净炭灰玄武岩基底（湿区深厚多孔变暗，干区颗粒锐利对比强）
float3 baseCol = DryBase * lerp(0.86, 1.12, macroTone) * lerp(1.0, 0.92, tirePolish * 0.55);
float porosity = lerp(1.0, 0.78, damp);
porosity = lerp(porosity, 0.64, puddle);
baseCol *= porosity;

// 4) 玩家车底扎实接触阴影 + 刹车红尾灯湿地倒影
float2 relXY = WorldPosCm.xy - PlayerPos.xy;
float dz = abs(WorldPosCm.z - PlayerPos.z);
float nearCarZ = 1.0 - smoothstep(45.0, 145.0, dz);
float shadowMask = 0.0;
float3 emiss = float3(0.0, 0.0, 0.0);
[branch] if (nearCarZ > 0.001 && abs(relXY.x) < 700.0 && abs(relXY.y) < 700.0)
{
    float2 fwd2 = normalize(PlayerFwd.xy + float2(1e-5, 0.0));
    float2 rgt2 = normalize(PlayerRight.xy + float2(0.0, 1e-5));
    float along = dot(relXY, fwd2);
    float side = dot(relXY, rgt2);

    float shadowBody = exp(-(along * along) / (215.0 * 215.0) - (side * side) / (104.0 * 104.0));
    shadowMask = saturate(shadowBody * 1.12) * nearCarZ;
    baseCol *= lerp(1.0, 0.42, shadowMask * 0.82);

    float rearZone = smoothstep(-600.0, -340.0, along) * (1.0 - smoothstep(-215.0, -135.0, along));
    float lampHalfWidth = clamp(PlayerRight.z, 34.0, 90.0);
    float leftLamp = exp(-((side + lampHalfWidth) * (side + lampHalfWidth)) / (34.0 * 34.0));
    float rightLamp = exp(-((side - lampHalfWidth) * (side - lampHalfWidth)) / (34.0 * 34.0));
    float lampBand = (leftLamp + rightLamp) * rearZone * nearCarZ;
    float wetReflect = saturate(puddle * 0.96 + damp * 0.25 + 0.08);
    float brakeBoost = 0.45 + 52.0 * saturate(BrakeGlow);
    float rippleShimmer = 0.88 + 0.12 * sin(along * 0.08 + TimeSec * 3.0);
    emiss = float3(1.0, 0.055, 0.022) * (lampBand * wetReflect * brakeBoost * rippleShimmer * 0.88);
}

// 5) 粗糙度：干区扎实哑光颗粒 (0.62-0.86)，局部水洼锐利镜面反光 (0.045-0.12)
float farRelax = smoothstep(42.0, 145.0, camDistM);
float dryR = clamp(DryRough, 0.62, 0.86) * lerp(1.0, 0.90, tirePolish);
float puddleRough = lerp(0.045, 0.13, farRelax);
float r = lerp(dryR, min(dryR, 0.34), damp);
OutRoughness = lerp(r, puddleRough, puddle);
OutSpecular = lerp(0.46, 0.72, puddle);

// 6) 近中景强保留沥青颗粒法线（1.0 -> 0.35 直至 95m，干爽咬合不油糊）
float dryNormFade = lerp(1.00, 0.35, smoothstep(18.0, 95.0, camDistM));
float3 cleanDryN = normalize(float3(DryNormal.xy * dryNormFade, max(DryNormal.z, 0.26)));

float3 waterN = float3(0.0, 0.0, 1.0);
[branch] if (puddle > 0.03 && farRelax < 0.85 && camDistM < 110.0)
{
    float2 rippleUV = pM * 0.85 + float2(TimeSec * 0.14, -TimeSec * 0.10);
    float h0 = WetNoise::ValueNoise(rippleUV);
    float hx = WetNoise::ValueNoise(rippleUV + float2(0.18, 0.0));
    float hy = WetNoise::ValueNoise(rippleUV + float2(0.0, 0.18));
    float rippleAmp = 0.011 * (1.0 - farRelax * 0.75) * smoothstep(0.03, 0.10, puddle);
    waterN = normalize(float3((h0 - hx) * rippleAmp, (h0 - hy) * rippleAmp, 1.0));
}
float flatMix = saturate(puddle * 0.92 + damp * 0.18);
OutNormal = normalize(lerp(cleanDryN, waterN, flatMix));

OutEmissive = emiss;
return baseCol;
""".strip()


def upgrade_asphalt_material(
    mpc,
    mat_path: str,
    diff_path: str,
    tint: tuple[float, float, float],
    roughness_override: float | None,
    use_vertex_color: bool,
) -> None:
    """强制使用最新 2048x2048 幂次高清沥青贴图与晴雨分治 HLSL 重建 8 张地图的沥青材质。"""
    mat = ASSETS.load_asset(mat_path)
    if mat is None:
        raise RuntimeError(f"[Atmosphere] 缺少沥青材质: {mat_path}")

    tex_diff = ASSETS.load_asset(diff_path) if ASSETS.does_asset_exist(diff_path) else ASSETS.load_asset(f"{COAST_ROOT}/Textures/asphalt_diff")
    tex_nor = ASSETS.load_asset(f"{COAST_ROOT}/Textures/asphalt_nor")
    tex_rough = ASSETS.load_asset(f"{COAST_ROOT}/Textures/asphalt_rough")

    if tex_diff is None or tex_nor is None:
        raise RuntimeError(f"[Atmosphere] 缺少沥青贴图: {mat_path} diff={tex_diff} nor={tex_nor}")

    mat.set_editor_property("material_domain", ue.MaterialDomain.MD_SURFACE)
    mat.set_editor_property("shading_model", ue.MaterialShadingModel.MSM_DEFAULT_LIT)

    def make_sampler(tex, x: int, y: int, uv_scale: float = 3.2):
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
        tc = LIB.create_material_expression(mat, ue.MaterialExpressionTextureCoordinate, x - 220, y)
        tc.set_editor_property("u_tiling", float(uv_scale))
        tc.set_editor_property("v_tiling", float(uv_scale))
        _connect_checked(tc, "", n, "UVs", f"{mat_path}:UV")
        return n

    s_diff = make_sampler(tex_diff, -980, -340, uv_scale=3.2)
    c_tint = LIB.create_material_expression(mat, ue.MaterialExpressionConstant3Vector, -980, -140)
    c_tint.set_editor_property("constant", _lin(tint))
    mul_t = LIB.create_material_expression(mat, ue.MaterialExpressionMultiply, -700, -280)
    _connect_checked(s_diff, "RGB", mul_t, "A", f"{mat_path}:DiffTintA")
    _connect_checked(c_tint, "", mul_t, "B", f"{mat_path}:DiffTintB")

    dry_base_node = mul_t
    if use_vertex_color:
        vc = LIB.create_material_expression(mat, ue.MaterialExpressionVertexColor, -700, -460)
        mul_vc = LIB.create_material_expression(mat, ue.MaterialExpressionMultiply, -480, -280)
        _connect_checked(mul_t, "", mul_vc, "A", f"{mat_path}:VcA")
        _connect_checked(vc, "", mul_vc, "B", f"{mat_path}:VcB")
        dry_base_node = mul_vc

    s_nor = make_sampler(tex_nor, -980, 60, uv_scale=3.2)
    if roughness_override is not None:
        dry_rough_node = LIB.create_material_expression(mat, ue.MaterialExpressionConstant, -700, 260)
        dry_rough_node.set_editor_property("r", float(roughness_override))
        dry_rough_pin = ""
    elif tex_rough is not None:
        dry_rough_node = make_sampler(tex_rough, -980, 260, uv_scale=3.2)
        dry_rough_pin = "R"
    else:
        dry_rough_node = LIB.create_material_expression(mat, ue.MaterialExpressionConstant, -700, 260)
        dry_rough_node.set_editor_property("r", 0.78)
        dry_rough_pin = ""

    n_wpos = LIB.create_material_expression(mat, ue.MaterialExpressionWorldPosition, -700, 420)
    n_cpos = LIB.create_material_expression(mat, ue.MaterialExpressionCameraPositionWS, -700, 520)
    n_time = LIB.create_material_expression(mat, ue.MaterialExpressionTime, -700, 620)
    p_wet = _make_mpc_param(mat, mpc, "RoadWetness", -700, 720)
    p_ppos = _make_mpc_param(mat, mpc, "PlayerWorldPos", -700, 820)
    p_pfwd = _make_mpc_param(mat, mpc, "PlayerForward", -700, 920)
    p_prgt = _make_mpc_param(mat, mpc, "PlayerRight", -700, 1020)
    p_brk = _make_mpc_param(mat, mpc, "BrakeGlow", -700, 1120)
    p_sky = _make_mpc_param(mat, mpc, "PuddleSkyTint", -700, 1220)

    custom = LIB.create_material_expression(mat, ue.MaterialExpressionCustom, -180, 180)
    custom.set_editor_property("description", "WetAsphaltPuddlesAndReflections")
    custom.set_editor_property("output_type", ue.CustomMaterialOutputType.CMOT_FLOAT3)
    _set_custom_inputs(
        custom,
        (
            "DryBase",
            "DryNormal",
            "DryRough",
            "WorldPosCm",
            "CamPosCm",
            "TimeSec",
            "Wetness",
            "PlayerPos",
            "PlayerFwd",
            "PlayerRight",
            "BrakeGlow",
            "SkyTint",
        ),
    )
    _set_custom_additional_outputs(
        custom,
        (
            ("OutNormal", ue.CustomMaterialOutputType.CMOT_FLOAT3),
            ("OutRoughness", ue.CustomMaterialOutputType.CMOT_FLOAT1),
            ("OutSpecular", ue.CustomMaterialOutputType.CMOT_FLOAT1),
            ("OutEmissive", ue.CustomMaterialOutputType.CMOT_FLOAT3),
        ),
    )
    custom.set_editor_property("code", WET_ASPHALT_HLSL)

    _connect_checked(dry_base_node, "", custom, "DryBase", f"{mat_path}:DryBase")
    _connect_checked(s_nor, "RGB", custom, "DryNormal", f"{mat_path}:DryNormal")
    _connect_checked(dry_rough_node, dry_rough_pin, custom, "DryRough", f"{mat_path}:DryRough")
    _connect_checked(n_wpos, "", custom, "WorldPosCm", f"{mat_path}:WorldPosCm")
    _connect_checked(n_cpos, "", custom, "CamPosCm", f"{mat_path}:CamPosCm")
    _connect_checked(n_time, "", custom, "TimeSec", f"{mat_path}:TimeSec")
    _connect_checked(p_wet, "", custom, "Wetness", f"{mat_path}:Wetness")
    _connect_checked(p_ppos, "", custom, "PlayerPos", f"{mat_path}:PlayerPos")
    _connect_checked(p_pfwd, "", custom, "PlayerFwd", f"{mat_path}:PlayerFwd")
    _connect_checked(p_prgt, "", custom, "PlayerRight", f"{mat_path}:PlayerRight")
    _connect_checked(p_brk, "", custom, "BrakeGlow", f"{mat_path}:BrakeGlow")
    _connect_checked(p_sky, "", custom, "SkyTint", f"{mat_path}:SkyTint")

    c_met = LIB.create_material_expression(mat, ue.MaterialExpressionConstant, -180, -60)
    c_met.set_editor_property("r", 0.0)

    for src_node, pin, prop, label in (
        (custom, "return", MP.MP_BASE_COLOR, "BaseColor"),
        (custom, "OutNormal", MP.MP_NORMAL, "Normal"),
        (custom, "OutRoughness", MP.MP_ROUGHNESS, "Roughness"),
        (custom, "OutSpecular", MP.MP_SPECULAR, "Specular"),
        (custom, "OutEmissive", MP.MP_EMISSIVE_COLOR, "Emissive"),
        (c_met, "", MP.MP_METALLIC, "Metallic"),
    ):
        ok = LIB.connect_material_property(src_node, pin, prop)
        if not ok and pin == "return":
            ok = LIB.connect_material_property(src_node, "", prop)
        if not ok:
            raise RuntimeError(f"[Atmosphere] 连接属性失败: {mat_path}.{label} (pin={pin})")

    LIB.recompile_material(mat)
    if not ASSETS.save_asset(mat_path, only_if_is_dirty=False):
        raise RuntimeError(f"[Atmosphere] 无法保存沥青材质: {mat_path}")
    ue.log(f"[Atmosphere] Upgraded dry/wet asphalt material: {mat_path}")


def main() -> None:
    mpc = build_mpc()
    if "-wetasphaltonly" not in ue.SystemLibrary.get_command_line().lower().split():
        build_post_process_material(mpc)
    for mat_path, diff_path, tint, rough_ov, use_vc in ASPHALT_SPECS:
        upgrade_asphalt_material(mpc, mat_path, diff_path, tint, rough_ov, use_vc)
    ue.log(f"[Atmosphere] Saved all {len(ASPHALT_SPECS)} dry/wet asphalt materials")


if __name__ == "__main__":
    main()
