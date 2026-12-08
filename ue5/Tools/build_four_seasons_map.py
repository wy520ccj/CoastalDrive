"""在 Unreal Engine 5.8 Editor 中一键构建高级动态地图 `/Game/Maps/FourSeasons/FourSeasons`。

特性一览：
1. 增量扩展 `/Game/CoastSprint/Materials/MPC_CoastalAtmosphere`（保留全部旧参数 GUID，对既有 8 张地图零影响），
   追加 `SeasonPhase`、`RainIntensity`、`SnowCoverage`、`WindStrength`、`LightningFlash`、`StormIntensity`；
2. 原地增强 `/Game/CoastSprint/Materials/M_PP_CoastalAtmosphere`（雨幕镜头微湿润质感 + 闪电微闪光，仅在雨/雷暴时生效）；
3. 程序化生成并导入 4 套轻量 3D 气象网格与专属着色器（`/Game/Maps/FourSeasons/FX/`）：
   - `SM_FS_Leaf` + `M_FS_FallingLeaf`（春樱花瓣 / 夏翠叶 / 秋五裂红金枫叶 / 冬六角雪花，随季节自动变形换色）
   - `SM_FS_RainStreak` + `M_FS_RainStreak`（3D 十字交叉雨丝，迎合车灯与闪电反光）
   - `SM_FS_LightningBolt` + `M_FS_Lightning`（高动态范围电弧蓝白锯齿闪电，触发自然 Bloom）
   - `SM_FS_Spray` + `M_FS_Spray`（暴雨湿地后轮高速水雾喷溅）
4. 基于 `ExpresswayAmber` 洁净无越界植被的 16 块弯坡高速滑窗瓦片，独立复制网格与关卡至
   `/Game/Maps/FourSeasons/FourSeasons`，并全部换装 MPC 驱动的四季流转 + 风摆 + 积雪 + 暴雨涟漪材质，
   使沿途山林、花海、远山、海面与沥青随里程和时间在春夏秋冬、烈日夕阳与雷暴大雨间自然融洽切换；
5. 自动更新 `Content/Data/shader_prewarm_manifest.json` 纳入新地图全部材质与 FX 资产。

运行方式：
  D:\\UE_5.8\\Engine\\Binaries\\Win64\\UnrealEditor-Cmd.exe ^
    "B:\\AI agent\\CoastalDrive\\ue5\\CoastalCareerUE.uproject" ^
    -ExecutePythonScript="B:\\AI agent\\CoastalDrive\\ue5\\Tools\\build_four_seasons_map.py" ^
    -unattended -nop4 -nosplash -NullRHI
"""

from __future__ import annotations

import json
import tempfile
from pathlib import Path
from typing import Any

import unreal as ue

ASSETS = ue.get_editor_subsystem(ue.EditorAssetSubsystem)
ACTORS = ue.get_editor_subsystem(ue.EditorActorSubsystem)
LEVELS = ue.get_editor_subsystem(ue.LevelEditorSubsystem)
ASSET_TOOLS = ue.AssetToolsHelpers.get_asset_tools()
LIB = ue.MaterialEditingLibrary
MP = ue.MaterialProperty

PROJECT_DIR = Path(ue.Paths.convert_relative_path_to_full(ue.Paths.project_dir()))
MANIFEST_OUT = PROJECT_DIR / "Content" / "Data" / "shader_prewarm_manifest.json"

COAST_ROOT = "/Game/CoastSprint"
COAST_MAT_DIR = f"{COAST_ROOT}/Materials"
MPC_PATH = f"{COAST_MAT_DIR}/MPC_CoastalAtmosphere"
PP_MAT_PATH = f"{COAST_MAT_DIR}/M_PP_CoastalAtmosphere"

SRC_MAP_DIR = "/Game/Maps/ExpresswayAmber"
SRC_MAP_PATH = f"{SRC_MAP_DIR}/ExpresswayAmber"

FS_ROOT = "/Game/Maps/FourSeasons"
FS_MAP_PATH = f"{FS_ROOT}/FourSeasons"
FS_MAT_DIR = f"{FS_ROOT}/Materials"
FS_MESH_DIR = f"{FS_ROOT}/Meshes"
FS_FX_DIR = f"{FS_ROOT}/FX"
FS_PP_MAT_PATH = f"{FS_MAT_DIR}/M_PP_FourSeasons"


def _set(obj, prop: str, val) -> None:
    obj.set_editor_property(prop, val)


def _connect(src, src_pin: str, dst, dst_pin: str, ctx: str) -> None:
    if not LIB.connect_material_expressions(src, src_pin, dst, dst_pin):
        raise RuntimeError(f"[FourSeasons] 连线失败 ({ctx}): {src.get_name()}.{src_pin} -> {dst.get_name()}.{dst_pin}")


def _connect_prop(src, pin: str, prop, ctx: str) -> None:
    ok = LIB.connect_material_property(src, pin, prop)
    if not ok and pin == "return":
        ok = LIB.connect_material_property(src, "", prop)
    if not ok:
        raise RuntimeError(f"[FourSeasons] 材质主输出连接失败 ({ctx}): {pin} -> {prop}")


def _const1(mat, val: float, x: int, y: int):
    c = LIB.create_material_expression(mat, ue.MaterialExpressionConstant, x, y)
    c.set_editor_property("r", float(val))
    return c


def _const3(mat, rgb: tuple[float, float, float], x: int, y: int):
    c = LIB.create_material_expression(mat, ue.MaterialExpressionConstant3Vector, x, y)
    c.set_editor_property("constant", ue.LinearColor(float(rgb[0]), float(rgb[1]), float(rgb[2]), 1.0))
    return c


def _mpc_param(mat, mpc, name: str, x: int, y: int):
    node = LIB.create_material_expression(mat, ue.MaterialExpressionCollectionParameter, x, y)
    node.set_editor_property("collection", mpc)
    node.set_editor_property("parameter_name", name)
    return node


def _tex_obj(mat, tex, x: int, y: int):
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


def _create_or_load_material(folder: str, name: str):
    path = f"{folder}/{name}"
    if ASSETS.does_asset_exist(path):
        mat = ASSETS.load_asset(path)
    else:
        mat = ASSET_TOOLS.create_asset(name, folder, ue.Material, ue.MaterialFactoryNew())
    if mat is None:
        raise RuntimeError(f"[FourSeasons] 无法创建或加载材质: {path}")
    return mat, path


# ---------------------------------------------------------------------------
# 1. 增量扩展全局 MPC_CoastalAtmosphere & 升级后处理雨闪质感
# ---------------------------------------------------------------------------


def extend_mpc():
    mpc = ASSETS.load_asset(MPC_PATH)
    if mpc is None:
        raise RuntimeError(f"[FourSeasons] 缺少 {MPC_PATH}")

    new_scalars = (
        ("SeasonPhase", 0.0),
        ("RainIntensity", 0.0),
        ("SnowCoverage", 0.0),
        ("WindStrength", 0.15),
        ("LightningFlash", 0.0),
        ("StormIntensity", 0.0),
        ("WindPhase", 0.0),
        ("WorldOriginShiftM", 0.0),
        ("WorldSkyTheme", 0.0),
        ("CloudCoverage", 0.36),
        ("SunsetFactor", 0.0),
    )
    existing_s = list(mpc.get_editor_property("scalar_parameters"))
    have_s = {str(p.get_editor_property("parameter_name")) for p in existing_s}
    changed = False
    for pname, default_val in new_scalars:
        if pname not in have_s:
            p = ue.CollectionScalarParameter()
            p.set_editor_property("parameter_name", pname)
            p.set_editor_property("default_value", float(default_val))
            existing_s.append(p)
            changed = True
    if changed:
        mpc.set_editor_property("scalar_parameters", existing_s)
        ASSETS.save_asset(MPC_PATH, only_if_is_dirty=False)
        ue.log(f"[FourSeasons] Extended MPC {MPC_PATH} -> {len(existing_s)} scalars")
    else:
        ue.log(f"[FourSeasons] MPC {MPC_PATH} already has FourSeasons scalars")
    return mpc


def upgrade_post_process_for_weather(mpc) -> None:
    """新建四季专属电影后处理材质 /Game/Maps/FourSeasons/Materials/M_PP_FourSeasons（已存在且被 CDO 根引用时跳过重建）。"""
    if ASSETS.does_asset_exist(FS_PP_MAT_PATH):
        ue.log(f"[FourSeasons] PostProcess material {FS_PP_MAT_PATH} already exists, preserving rooted expressions")
        return
    mat, _ = _create_or_load_material(FS_MAT_DIR, "M_PP_FourSeasons")

    hlsl = r"""
float3 col = BaseCol;
float2 uv = ViewUV;
float aspect = max(SunUV.z, 0.5);

// 1) AMD FidelityFX 风格深度感知 5-tap CAS 锐化（0-160m 近中景清脆锐利，跳过天空与极远山体）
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

// 2) 温和局部清透增鲜（Local Vibrance）
{
    float lum = dot(col, float3(0.2126, 0.7152, 0.0722));
    float maxC = max(col.r, max(col.g, col.b));
    float minC = min(col.r, min(col.g, col.b));
    float sat = maxC - minC;
    float vib = (1.0 - saturate(sat * 1.45)) * 0.09;
    col = saturate(lerp(float3(lum, lum, lum), col, 1.0 + vib));
}

// 3) 极速外围动感模糊（仅 165+ km/h）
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

// 4) 远景太阳前向大气光晕（烈日夕阳时尤为炽热柔和）
if (SunAmt > 0.001)
{
    float2 dSun = (uv - SunUV.xy) * float2(aspect, 1.0);
    float dist2 = dot(dSun, dSun);
    float halo = exp(-dist2 * 6.8) * 0.62 + exp(-dist2 * 1.9) * 0.38;
    float farMask = smoothstep(10000.0, 34000.0, BaseDepth);
    float3 glow = SunCol.rgb * (halo * farMask * SunAmt);
    col = col + glow * (1.0 - saturate(col) * 0.62);
}

// 5) 倾盆大雨外围镜头水珠滑落与细微折射高光（仅 RainAmt > 0.02 时激活，中心路面 100% 锐利）
if (RainAmt > 0.02)
{
    float2 ctr = (uv - float2(0.5, 0.5)) * float2(aspect, 1.0);
    float edgeMask = smoothstep(0.32, 0.88, length(ctr));
    float2 g = float2(uv.x * aspect * 15.0, uv.y * 9.5);
    float colId = floor(g.x);
    float colHash = frac(sin(colId * 127.1 + 31.7) * 43758.5453);
    float dropFlow = g.y - TimeSec * (1.35 + colHash * 1.15) - colHash * 11.0;
    float cellY = floor(dropFlow);
    float2 f = float2(frac(g.x) - 0.5, frac(dropFlow) - 0.5);
    float h = frac(sin(dot(float2(colId, cellY), float2(269.5, 183.3))) * 43758.5453);
    float dropOn = step(0.42, h);
    float2 dOff = float2((h - 0.5) * 0.38, (frac(h * 17.3) - 0.5) * 0.25);
    float2 dp = (f - dOff) * float2(1.0, 0.52);
    float dropMask = smoothstep(0.16, 0.04, length(dp)) * dropOn * edgeMask * RainAmt;
    float trailMask = smoothstep(0.06, 0.01, abs(f.x - dOff.x)) * smoothstep(0.0, 0.45, -(f.y - dOff.y))
        * (1.0 - smoothstep(0.25, 0.55, -(f.y - dOff.y))) * dropOn * edgeMask * RainAmt * 0.35;
    if (dropMask + trailMask > 0.002)
    {
        float2 refrUV = clamp(uv + dp * 0.022 * dropMask, float2(0.002, 0.002), float2(0.998, 0.998));
        float3 refrCol = SceneTextureLookup(ViewportUVToSceneTextureUV(refrUV, 14), 14, false).rgb;
        col = lerp(col, refrCol * 1.12 + float3(0.06, 0.08, 0.11), saturate(dropMask * 0.55 + trailMask * 0.25));
    }
}

// 6) 电闪雷鸣瞬时天空电弧辉光（仅 FlashAmt > 0.005 时触发）
if (FlashAmt > 0.005)
{
    float skyBias = lerp(0.18, 0.62, smoothstep(8000.0, 38000.0, BaseDepth));
    float topGrad = saturate(1.15 - uv.y * 1.15);
    float3 flashCol = float3(0.76, 0.88, 1.00) * (FlashAmt * (skyBias + topGrad * 0.24) * 0.46);
    col = col + flashCol * (1.0 - saturate(col) * 0.55);
}

return saturate(col);
""".strip()

    LIB.delete_all_material_expressions(mat)
    mat.set_editor_property("material_domain", ue.MaterialDomain.MD_POST_PROCESS)
    bl_enum = ue.BlendableLocation
    for cand in ("BL_SCENE_COLOR_AFTER_TONEMAPPING", "BL_AFTER_TONEMAPPING", "BL_BEFORE_TONEMAPPING"):
        if hasattr(bl_enum, cand):
            mat.set_editor_property("blendable_location", getattr(bl_enum, cand))
            break

    st_col = LIB.create_material_expression(mat, ue.MaterialExpressionSceneTexture, -820, -320)
    st_col.set_editor_property("scene_texture_id", ue.SceneTextureId.PPI_POST_PROCESS_INPUT0)
    st_col.set_editor_property("filtered", True)
    mask_rgb = LIB.create_material_expression(mat, ue.MaterialExpressionComponentMask, -560, -320)
    for ch, val in (("r", True), ("g", True), ("b", True), ("a", False)):
        _set(mask_rgb, ch, val)
    _connect(st_col, "Color", mask_rgb, "", "PP_ColMask")

    st_depth = LIB.create_material_expression(mat, ue.MaterialExpressionSceneTexture, -820, -120)
    st_depth.set_editor_property("scene_texture_id", ue.SceneTextureId.PPI_SCENE_DEPTH)
    st_depth.set_editor_property("filtered", False)
    mask_r = LIB.create_material_expression(mat, ue.MaterialExpressionComponentMask, -560, -120)
    for ch, val in (("r", True), ("g", False), ("b", False), ("a", False)):
        _set(mask_r, ch, val)
    _connect(st_depth, "Color", mask_r, "", "PP_DepthMask")

    screen_pos = LIB.create_material_expression(mat, ue.MaterialExpressionScreenPosition, -820, 60)
    n_time = LIB.create_material_expression(mat, ue.MaterialExpressionTime, -820, 170)

    p_blur = _mpc_param(mat, mpc, "RadialBlurStrength", -820, 270)
    p_ca = _mpc_param(mat, mpc, "CAShiftStrength", -820, 370)
    p_sun_uv = _mpc_param(mat, mpc, "SunScreenUV", -820, 470)
    p_sun_col = _mpc_param(mat, mpc, "SunGlowColor", -820, 570)
    p_sun_amt = _mpc_param(mat, mpc, "SunGlowStrength", -820, 670)
    p_rain = _mpc_param(mat, mpc, "RainIntensity", -820, 770)
    p_flash = _mpc_param(mat, mpc, "LightningFlash", -820, 870)

    custom = LIB.create_material_expression(mat, ue.MaterialExpressionCustom, -180, 140)
    custom.set_editor_property("description", "CoastalSpeedBlurAndSunGlow")
    custom.set_editor_property("output_type", ue.CustomMaterialOutputType.CMOT_FLOAT3)
    _set_custom_io(
        custom,
        (
            "BaseCol", "BaseDepth", "ViewUV", "RadialBlur", "CAShift",
            "SunUV", "SunCol", "SunAmt", "RainAmt", "FlashAmt", "TimeSec",
        ),
    )
    custom.set_editor_property("code", hlsl)

    for src, pin, dst_in in (
        (mask_rgb, "", "BaseCol"),
        (mask_r, "", "BaseDepth"),
        (screen_pos, "ViewportUV", "ViewUV"),
        (p_blur, "", "RadialBlur"),
        (p_ca, "", "CAShift"),
        (p_sun_uv, "", "SunUV"),
        (p_sun_col, "", "SunCol"),
        (p_sun_amt, "", "SunAmt"),
        (p_rain, "", "RainAmt"),
        (p_flash, "", "FlashAmt"),
        (n_time, "", "TimeSec"),
    ):
        _connect(src, pin, custom, dst_in, f"PP:{dst_in}")

    _connect_prop(custom, "", MP.MP_EMISSIVE_COLOR, "PP_Emissive")
    LIB.recompile_material(mat)
    ASSETS.save_asset(FS_PP_MAT_PATH, only_if_is_dirty=False)
    ue.log(f"[FourSeasons] Built FourSeasons PostProcess material {FS_PP_MAT_PATH}")


# ---------------------------------------------------------------------------
# 2. 生成轻量 3D 气象网格（落叶/花瓣/雪花 + 交叉雨丝 + 闪电电弧）与 FX 材质
# ---------------------------------------------------------------------------


def _write_leaf_obj(path: Path) -> None:
    """微弯曲 3D 叶片/花瓣网格（约 22 cm × 22 cm，轻微拱曲让旋转翻飞更具立体光影）。"""
    # 3x3 栅格形成柔和碗状微拱叶片
    s = 11.0
    arch = 2.6
    verts = []
    uvs = []
    for iy in range(3):
        v = iy / 2.0
        y = (v - 0.5) * 2.0 * s
        for ix in range(3):
            u = ix / 2.0
            x = (u - 0.5) * 2.0 * s
            z = arch * (1.0 - (2.0 * u - 1.0) ** 2 * 0.65) - 1.4 * (2.0 * v - 1.0) ** 2
            verts.append((x, y, z))
            uvs.append((u, v))
    lines = ["# Curved 3D Leaf/Petal/Snowflake mesh (cm)"]
    for x, y, z in verts:
        lines.append(f"v {x:.3f} {y:.3f} {z:.3f}")
    for u, v in uvs:
        lines.append(f"vt {u:.3f} {v:.3f}")
    for iy in range(2):
        for ix in range(2):
            a = iy * 3 + ix + 1
            b = a + 1
            c = a + 3
            d = c + 1
            lines.append(f"f {a}/{a} {b}/{b} {d}/{d}")
            lines.append(f"f {a}/{a} {d}/{d} {c}/{c}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _write_crossed_strip_obj(path: Path, half_w: float, half_h: float) -> None:
    """双正交十字交叉竖条网格（从任意水平视角都能看清雨丝或闪电，无薄片消失问题）。"""
    lines = [f"# Crossed strip mesh hw={half_w} hh={half_h} cm"]
    # Plane A (XZ)
    pts = [
        (-half_w, 0.0, -half_h), (half_w, 0.0, -half_h),
        (half_w, 0.0, half_h), (-half_w, 0.0, half_h),
        # Plane B (YZ)
        (0.0, -half_w, -half_h), (0.0, half_w, -half_h),
        (0.0, half_w, half_h), (0.0, -half_w, half_h),
    ]
    uvs = [(0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0)] * 2
    for x, y, z in pts:
        lines.append(f"v {x:.3f} {y:.3f} {z:.3f}")
    for u, v in uvs:
        lines.append(f"vt {u:.3f} {v:.3f}")
    for base in (1, 5):
        lines.append(f"f {base}/{base} {base+1}/{base+1} {base+2}/{base+2}")
        lines.append(f"f {base}/{base} {base+2}/{base+2} {base+3}/{base+3}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _import_fx_mesh(obj_path: Path, asset_name: str, material) -> Any:
    full_path = f"{FS_FX_DIR}/{asset_name}"
    task = ue.AssetImportTask()
    task.set_editor_property("filename", str(obj_path))
    task.set_editor_property("destination_path", FS_FX_DIR)
    task.set_editor_property("destination_name", asset_name)
    task.set_editor_property("automated", True)
    task.set_editor_property("replace_existing", True)
    task.set_editor_property("save", False)
    opts = ue.FbxImportUI()
    opts.set_editor_property("import_materials", False)
    opts.set_editor_property("import_textures", False)
    opts.set_editor_property("import_mesh", True)
    opts.set_editor_property("mesh_type_to_import", ue.FBXImportType.FBXIT_STATIC_MESH)
    sm_data = opts.get_editor_property("static_mesh_import_data")
    sm_data.set_editor_property("combine_meshes", True)
    sm_data.set_editor_property("auto_generate_collision", False)
    task.set_editor_property("options", opts)
    ASSET_TOOLS.import_asset_tasks([task])

    mesh = ASSETS.load_asset(full_path)
    if mesh is None:
        raise RuntimeError(f"[FourSeasons] 导入 FX 网格失败: {full_path}")
    if material is not None:
        mesh.set_material(0, material)
    ASSETS.save_asset(full_path, only_if_is_dirty=False)
    ue.log(f"[FourSeasons] Built FX mesh: {full_path}")
    return mesh


FALLING_LEAF_HLSL = r"""
// 春樱花瓣 / 夏翠叶 / 秋五裂红金枫叶 / 冬六角雪花 程序化高精度剪影与色彩着色器
float2 p = (UV - 0.5) * 2.0;
float r = length(p);
float ang = atan2(p.y, p.x);

// 空间循环季节权重（0=春, 1=夏, 2=秋, 3=冬）
float s = fmod(SeasonPhase + 4.0, 4.0);
float wSpr = saturate(1.0 - min(s, 4.0 - s));
float wSum = saturate(1.0 - abs(s - 1.0));
float wAut = saturate(1.0 - abs(s - 2.0));
float wWin = saturate(1.0 - abs(s - 3.0));
float wTot = max(wSpr + wSum + wAut + wWin, 1e-4);
wSpr /= wTot; wSum /= wTot; wAut /= wTot; wWin /= wTot;

// 按实例世界网格分配个体色相与微变
float3 cell = floor(WorldPosCm * 0.025);
float h1 = frac(sin(dot(cell, float3(12.9898, 78.233, 37.719))) * 43758.5453);
float h2 = frac(sin(dot(cell + 19.1, float3(39.346, 11.135, 83.155))) * 24634.6345);

// 1) 春樱花瓣剪影（顶部微缺口心形樱瓣）
float2 ps = float2(p.x * 1.15, p.y * 0.92 + 0.08);
float notch = smoothstep(0.0, 0.35, ps.y) * exp(-ps.x * ps.x * 18.0) * 0.24;
float maskSpr = 1.0 - smoothstep(0.70, 0.78, length(ps) + notch);

// 2) 夏翠叶剪影（修长尖头椭圆叶）
float2 psum = float2(p.x * 1.55, p.y * 0.92);
float maskSum = 1.0 - smoothstep(0.76, 0.84, length(psum));

// 3) 秋枫叶剪影（经典五裂尖瓣枫叶 + 细叶柄）
float lobe = 0.60 + 0.30 * cos(5.0 * (ang - 1.5708)) + 0.10 * cos(10.0 * (ang - 1.5708));
float mapleR = r / max(lobe, 0.22);
float stem = step(abs(p.x), 0.055) * step(p.y, -0.35) * step(-0.92, p.y);
float maskAut = saturate(max(1.0 - smoothstep(0.84, 0.94, mapleR), stem));

// 4) 冬雪花剪影（六角星芒晶簇）
float star = 0.56 + 0.32 * cos(6.0 * ang) + 0.12 * cos(12.0 * ang);
float maskWin = 1.0 - smoothstep(0.78, 0.90, r / max(star, 0.25));

OutMask = saturate(maskSpr * wSpr + maskSum * wSum + maskAut * wAut + maskWin * wWin);

// 分季节线性 PBR 色彩（严格对齐 CoastalDrive -4 EV 写实电影质感，绝不泛白荧光）
float3 cSprA = float3(0.74, 0.28, 0.38); // 樱花粉
float3 cSprB = float3(0.86, 0.60, 0.68); // 柔白樱瓣
float3 cSprC = float3(0.10, 0.32, 0.06); // 春芽嫩绿
float3 colSpr = (h1 < 0.78) ? lerp(cSprA, cSprB, h2) : cSprC;

float3 colSum = lerp(float3(0.04, 0.18, 0.03), float3(0.10, 0.26, 0.045), h1);

float3 cAutA = float3(0.46, 0.036, 0.008); // 丹枫红
float3 cAutB = float3(0.64, 0.160, 0.014); // 橘橙叶
float3 cAutC = float3(0.72, 0.420, 0.024); // 银杏金
float3 colAut = (h1 < 0.38) ? cAutA : ((h1 < 0.72) ? cAutB : cAutC);
colAut *= lerp(0.86, 1.14, h2);

float3 colWin = lerp(float3(0.74, 0.82, 0.92), float3(0.88, 0.93, 0.99), h1);

float3 baseCol = colSpr * wSpr + colSum * wSum + colAut * wAut + colWin * wWin;
// 叶脉微明暗立体感
float vein = 0.90 + 0.14 * saturate(1.0 - abs(p.x) * 4.0) * (1.0 - wWin);
baseCol *= vein;

OutSSS = baseCol * lerp(0.58, 0.28, wWin);
OutEmissive = colWin * (wWin * 0.16) + colSpr * (wSpr * 0.04) + colAut * (wAut * 0.03);
OutRoughness = lerp(0.48, 0.34, wWin);
return baseCol;
""".strip()


RAIN_STREAK_HLSL = r"""
// 高速细密斜落雨丝（中间锐亮、两端柔羽化，受车灯与闪电动态增亮）
float u = abs(UV.x - 0.5) * 2.0;
float v = UV.y;
float widthFade = exp(-u * u * 8.2);
float lenFade = pow(saturate(sin(v * 3.14159265)), 1.38);
float streak = widthFade * lenFade;
float distM = length(WorldPosCm - CamPosCm) * 0.01;
float distFade = (1.0 - smoothstep(16.0, 58.0, distM)) * smoothstep(1.8, 4.2, distM);
float boost = (0.72 + 1.30 * saturate(RainIntensity) + 2.50 * saturate(LightningFlash));
float3 rainCol = lerp(float3(0.64, 0.74, 0.88), float3(0.95, 0.98, 1.00), saturate(LightningFlash));
return rainCol * (streak * distFade * boost);
""".strip()


LIGHTNING_BOLT_HLSL = r"""
// 高动态范围电弧蓝白锯齿闪电（HDR 自发光驱动真实 Bloom 辉光）
float u = abs(UV.x - 0.5) * 2.0;
float v = UV.y;
float core = exp(-u * u * 13.0);
float halo = exp(-u * u * 2.5) * 0.56;
float tipFade = smoothstep(0.0, 0.05, v) * smoothstep(1.0, 0.88, v);
float flash = saturate(LightningFlash);
float3 boltCore = float3(30.0, 42.0, 74.0) * core;
float3 boltHalo = float3(5.5, 11.0, 30.0) * halo;
return (boltCore + boltHalo) * tipFade * max(flash * 1.85, 0.0);
""".strip()


SPRAY_MIST_HLSL = r"""
// 暴雨高速后轮水雾喷溅（柔和湍流羽化边缘，自动融入雷暴天光与闪电瞬时辉光）
float2 p = (UV - 0.5) * 2.0;
float r = length(p);
float3 wpM = WorldPosCm * 0.01;
float n1 = sin(p.x * 4.3 + wpM.x * 1.15 + TimeSec * 5.2) * cos(p.y * 3.9 - wpM.y * 1.05 - TimeSec * 3.8);
float n2 = sin((p.x + p.y) * 6.8 - TimeSec * 6.4 + wpM.z * 2.1);
float turb = 0.76 + 0.16 * n1 + 0.08 * n2;
float radial = pow(saturate(1.0 - r * r * 1.06), 1.85);
float distM = length(WorldPosCm - CamPosCm) * 0.01;
float distFade = smoothstep(1.8, 4.6, distM) * (1.0 - smoothstep(26.0, 68.0, distM));
float alpha = saturate(radial * turb * distFade * saturate(RainIntensity) * 0.36);
float3 mistCol = lerp(float3(0.46, 0.54, 0.64), float3(0.84, 0.91, 1.00), saturate(LightningFlash) * 0.75);
OutOpacity = alpha;
return mistCol * (0.72 + 0.85 * saturate(LightningFlash));
""".strip()


def _update_custom_code_inplace(mat, path: str, expected_desc: str, code: str) -> bool:
    """若材质已被 CDO 根引用且已存在对应 Custom HLSL 节点，则原地热更新 HLSL 避免 delete_all_material_expressions 触发 !IsRooted。"""
    for idx in range(8):
        cand = ue.find_object(mat, f"MaterialExpressionCustom_{idx}")
        if cand is not None:
            try:
                if str(cand.get_editor_property("description")) == expected_desc:
                    cand.set_editor_property("code", code)
                    LIB.recompile_material(mat)
                    ASSETS.save_asset(path, only_if_is_dirty=False)
                    ue.log(f"[FourSeasons] In-place updated HLSL ({expected_desc}) in {path}")
                    return True
            except (RuntimeError, AttributeError):
                continue
    return False


def build_fx_assets(mpc) -> dict[str, Any]:
    # 1) M_FS_FallingLeaf
    m_leaf, p_leaf = _create_or_load_material(FS_FX_DIR, "M_FS_FallingLeaf")
    if not _update_custom_code_inplace(m_leaf, p_leaf, "FourSeasonsFallingLeaf", FALLING_LEAF_HLSL):
        LIB.delete_all_material_expressions(m_leaf)
        _set(m_leaf, "blend_mode", ue.BlendMode.BLEND_MASKED)
        _set(m_leaf, "shading_model", ue.MaterialShadingModel.MSM_TWO_SIDED_FOLIAGE)
        _set(m_leaf, "two_sided", True)
        _set(m_leaf, "opacity_mask_clip_value", 0.42)
        LIB.set_base_material_usage(m_leaf, ue.MaterialUsage.MATUSAGE_INSTANCED_STATIC_MESHES)

        n_uv = LIB.create_material_expression(m_leaf, ue.MaterialExpressionTextureCoordinate, -760, -160)
        n_wp = LIB.create_material_expression(m_leaf, ue.MaterialExpressionWorldPosition, -760, -40)
        n_sp = _mpc_param(m_leaf, mpc, "SeasonPhase", -760, 80)

        c_leaf = LIB.create_material_expression(m_leaf, ue.MaterialExpressionCustom, -240, 0)
        c_leaf.set_editor_property("description", "FourSeasonsFallingLeaf")
        c_leaf.set_editor_property("output_type", ue.CustomMaterialOutputType.CMOT_FLOAT3)
        _set_custom_io(
            c_leaf,
            ("UV", "WorldPosCm", "SeasonPhase"),
            (
                ("OutMask", ue.CustomMaterialOutputType.CMOT_FLOAT1),
                ("OutSSS", ue.CustomMaterialOutputType.CMOT_FLOAT3),
                ("OutEmissive", ue.CustomMaterialOutputType.CMOT_FLOAT3),
                ("OutRoughness", ue.CustomMaterialOutputType.CMOT_FLOAT1),
            ),
        )
        c_leaf.set_editor_property("code", FALLING_LEAF_HLSL)
        _connect(n_uv, "", c_leaf, "UV", "Leaf:UV")
        _connect(n_wp, "", c_leaf, "WorldPosCm", "Leaf:WP")
        _connect(n_sp, "", c_leaf, "SeasonPhase", "Leaf:SP")

        _connect_prop(c_leaf, "return", MP.MP_BASE_COLOR, "Leaf:Base")
        _connect_prop(c_leaf, "OutMask", MP.MP_OPACITY_MASK, "Leaf:Mask")
        _connect_prop(c_leaf, "OutSSS", MP.MP_SUBSURFACE_COLOR, "Leaf:SSS")
        _connect_prop(c_leaf, "OutEmissive", MP.MP_EMISSIVE_COLOR, "Leaf:Emiss")
        _connect_prop(c_leaf, "OutRoughness", MP.MP_ROUGHNESS, "Leaf:Rough")
        _connect_prop(_const1(m_leaf, 0.0, -240, 260), "", MP.MP_METALLIC, "Leaf:Met")
        LIB.recompile_material(m_leaf)
        ASSETS.save_asset(p_leaf, only_if_is_dirty=False)

    # 2) M_FS_RainStreak
    m_rain, p_rain = _create_or_load_material(FS_FX_DIR, "M_FS_RainStreak")
    if not _update_custom_code_inplace(m_rain, p_rain, "FourSeasonsRainStreak", RAIN_STREAK_HLSL):
        LIB.delete_all_material_expressions(m_rain)
        _set(m_rain, "blend_mode", ue.BlendMode.BLEND_ADDITIVE)
        _set(m_rain, "shading_model", ue.MaterialShadingModel.MSM_UNLIT)
        _set(m_rain, "two_sided", True)
        LIB.set_base_material_usage(m_rain, ue.MaterialUsage.MATUSAGE_INSTANCED_STATIC_MESHES)

        r_uv = LIB.create_material_expression(m_rain, ue.MaterialExpressionTextureCoordinate, -760, -160)
        r_wp = LIB.create_material_expression(m_rain, ue.MaterialExpressionWorldPosition, -760, -40)
        r_cp = LIB.create_material_expression(m_rain, ue.MaterialExpressionCameraPositionWS, -760, 80)
        r_ri = _mpc_param(m_rain, mpc, "RainIntensity", -760, 180)
        r_lf = _mpc_param(m_rain, mpc, "LightningFlash", -760, 280)

        c_rain = LIB.create_material_expression(m_rain, ue.MaterialExpressionCustom, -240, 20)
        c_rain.set_editor_property("description", "FourSeasonsRainStreak")
        c_rain.set_editor_property("output_type", ue.CustomMaterialOutputType.CMOT_FLOAT3)
        _set_custom_io(c_rain, ("UV", "WorldPosCm", "CamPosCm", "RainIntensity", "LightningFlash"))
        c_rain.set_editor_property("code", RAIN_STREAK_HLSL)
        for src, pin, dst in (
            (r_uv, "", "UV"),
            (r_wp, "", "WorldPosCm"),
            (r_cp, "", "CamPosCm"),
            (r_ri, "", "RainIntensity"),
            (r_lf, "", "LightningFlash"),
        ):
            _connect(src, pin, c_rain, dst, f"Rain:{dst}")
        _connect_prop(c_rain, "", MP.MP_EMISSIVE_COLOR, "Rain:Emiss")
        LIB.recompile_material(m_rain)
        ASSETS.save_asset(p_rain, only_if_is_dirty=False)

    # 3) M_FS_Lightning
    m_bolt, p_bolt = _create_or_load_material(FS_FX_DIR, "M_FS_Lightning")
    if not _update_custom_code_inplace(m_bolt, p_bolt, "FourSeasonsLightningBolt", LIGHTNING_BOLT_HLSL):
        LIB.delete_all_material_expressions(m_bolt)
        _set(m_bolt, "blend_mode", ue.BlendMode.BLEND_ADDITIVE)
        _set(m_bolt, "shading_model", ue.MaterialShadingModel.MSM_UNLIT)
        _set(m_bolt, "two_sided", True)
        LIB.set_base_material_usage(m_bolt, ue.MaterialUsage.MATUSAGE_INSTANCED_STATIC_MESHES)

        b_uv = LIB.create_material_expression(m_bolt, ue.MaterialExpressionTextureCoordinate, -760, -80)
        b_lf = _mpc_param(m_bolt, mpc, "LightningFlash", -760, 60)
        c_bolt = LIB.create_material_expression(m_bolt, ue.MaterialExpressionCustom, -240, 0)
        c_bolt.set_editor_property("description", "FourSeasonsLightningBolt")
        c_bolt.set_editor_property("output_type", ue.CustomMaterialOutputType.CMOT_FLOAT3)
        _set_custom_io(c_bolt, ("UV", "LightningFlash"))
        c_bolt.set_editor_property("code", LIGHTNING_BOLT_HLSL)
        _connect(b_uv, "", c_bolt, "UV", "Bolt:UV")
        _connect(b_lf, "", c_bolt, "LightningFlash", "Bolt:Flash")
        _connect_prop(c_bolt, "", MP.MP_EMISSIVE_COLOR, "Bolt:Emiss")
        LIB.recompile_material(m_bolt)
        ASSETS.save_asset(p_bolt, only_if_is_dirty=False)

    # 4) M_FS_Spray（湿地后轮高速水雾喷溅）
    m_spray, p_spray = _create_or_load_material(FS_FX_DIR, "M_FS_Spray")
    if not _update_custom_code_inplace(m_spray, p_spray, "FourSeasonsTireSpray", SPRAY_MIST_HLSL):
        LIB.delete_all_material_expressions(m_spray)
        _set(m_spray, "blend_mode", ue.BlendMode.BLEND_TRANSLUCENT)
        _set(m_spray, "shading_model", ue.MaterialShadingModel.MSM_UNLIT)
        _set(m_spray, "two_sided", True)
        LIB.set_base_material_usage(m_spray, ue.MaterialUsage.MATUSAGE_INSTANCED_STATIC_MESHES)

        s_uv = LIB.create_material_expression(m_spray, ue.MaterialExpressionTextureCoordinate, -760, -160)
        s_wp = LIB.create_material_expression(m_spray, ue.MaterialExpressionWorldPosition, -760, -40)
        s_cp = LIB.create_material_expression(m_spray, ue.MaterialExpressionCameraPositionWS, -760, 80)
        s_tm = LIB.create_material_expression(m_spray, ue.MaterialExpressionTime, -760, 180)
        s_ri = _mpc_param(m_spray, mpc, "RainIntensity", -760, 280)
        s_lf = _mpc_param(m_spray, mpc, "LightningFlash", -760, 380)

        c_spray = LIB.create_material_expression(m_spray, ue.MaterialExpressionCustom, -240, 40)
        c_spray.set_editor_property("description", "FourSeasonsTireSpray")
        c_spray.set_editor_property("output_type", ue.CustomMaterialOutputType.CMOT_FLOAT3)
        _set_custom_io(
            c_spray,
            ("UV", "WorldPosCm", "CamPosCm", "TimeSec", "RainIntensity", "LightningFlash"),
            (("OutOpacity", ue.CustomMaterialOutputType.CMOT_FLOAT1),),
        )
        c_spray.set_editor_property("code", SPRAY_MIST_HLSL)
        for src, pin, dst in (
            (s_uv, "", "UV"),
            (s_wp, "", "WorldPosCm"),
            (s_cp, "", "CamPosCm"),
            (s_tm, "", "TimeSec"),
            (s_ri, "", "RainIntensity"),
            (s_lf, "", "LightningFlash"),
        ):
            _connect(src, pin, c_spray, dst, f"Spray:{dst}")
        _connect_prop(c_spray, "return", MP.MP_EMISSIVE_COLOR, "Spray:Emiss")
        _connect_prop(c_spray, "OutOpacity", MP.MP_OPACITY, "Spray:Opacity")
        LIB.recompile_material(m_spray)
        ASSETS.save_asset(p_spray, only_if_is_dirty=False)

    # 5) 仅在 FX 网格尚不存在时导入 OBJ（已存在则直接复用，避免重导根引用网格）
    sm_leaf = ASSETS.load_asset(f"{FS_FX_DIR}/SM_FS_Leaf") if ASSETS.does_asset_exist(f"{FS_FX_DIR}/SM_FS_Leaf") else None
    sm_rain = ASSETS.load_asset(f"{FS_FX_DIR}/SM_FS_RainStreak") if ASSETS.does_asset_exist(f"{FS_FX_DIR}/SM_FS_RainStreak") else None
    sm_bolt = ASSETS.load_asset(f"{FS_FX_DIR}/SM_FS_LightningBolt") if ASSETS.does_asset_exist(f"{FS_FX_DIR}/SM_FS_LightningBolt") else None
    sm_spray = ASSETS.load_asset(f"{FS_FX_DIR}/SM_FS_Spray") if ASSETS.does_asset_exist(f"{FS_FX_DIR}/SM_FS_Spray") else None
    if not (sm_leaf and sm_rain and sm_bolt and sm_spray):
        with tempfile.TemporaryDirectory(prefix="fs_fx_meshes_") as tmp:
            tdir = Path(tmp)
            leaf_obj = tdir / "SM_FS_Leaf.obj"
            rain_obj = tdir / "SM_FS_RainStreak.obj"
            bolt_obj = tdir / "SM_FS_LightningBolt.obj"
            spray_obj = tdir / "SM_FS_Spray.obj"
            _write_leaf_obj(leaf_obj)
            _write_crossed_strip_obj(rain_obj, half_w=1.35, half_h=56.0)
            _write_crossed_strip_obj(bolt_obj, half_w=42.0, half_h=50.0)
            _write_crossed_strip_obj(spray_obj, half_w=46.0, half_h=46.0)
            if sm_leaf is None:
                sm_leaf = _import_fx_mesh(leaf_obj, "SM_FS_Leaf", m_leaf)
            if sm_rain is None:
                sm_rain = _import_fx_mesh(rain_obj, "SM_FS_RainStreak", m_rain)
            if sm_bolt is None:
                sm_bolt = _import_fx_mesh(bolt_obj, "SM_FS_LightningBolt", m_bolt)
            if sm_spray is None:
                sm_spray = _import_fx_mesh(spray_obj, "SM_FS_Spray", m_spray)

    return {
        "m_leaf": m_leaf,
        "m_rain": m_rain,
        "m_bolt": m_bolt,
        "m_spray": m_spray,
        "sm_leaf": sm_leaf,
        "sm_rain": sm_rain,
        "sm_bolt": sm_bolt,
        "sm_spray": sm_spray,
    }


# ---------------------------------------------------------------------------
# 3. 四季流转动态世界材质库（树冠 / 灌木 / 丝柏 / 草花 / 地形远山 / 沥青 / 海面）
# ---------------------------------------------------------------------------

SEASON_FOLIAGE_HLSL = r"""
// 四季自然融洽流转树冠着色器（稳定无抖动积分风相位 + 空间前向渐变 + 个体错峰变色 + 覆雪 + 雨湿）
float3 wpM = WorldPosCm * 0.01 + float3(WorldOriginShiftM, 0.0, 0.0);
float camDistM = length(WorldPosCm - CamPosCm) * 0.01;
float3 cellA = floor(wpM * 0.075);
float3 cellB = floor(wpM * 0.24);
float hA = frac(sin(dot(cellA, float3(12.9898, 78.233, 37.719))) * 43758.5453);
float hB = frac(sin(dot(cellB, float3(39.346, 11.135, 83.155))) * 24634.6345);
float macroShift = sin(wpM.x * 0.082 + wpM.y * 0.064) * 0.5 + 0.5;
float treeVar = macroShift * 0.50 + hA * 0.36 + hB * 0.14;

// 沿行车前方 (+X) 柔和提前过渡 0.14 个季节相位，让前方弯道自然先入下一季而绝不串季
float aheadShift = clamp((WorldPosCm.x - PlayerPos.x) * 0.000010, -0.10, 0.14);
float localS = fmod(SeasonPhase + aheadShift + (treeVar - 0.5) * 0.16 + 8.0, 4.0);
float wSpr = saturate(1.0 - min(localS, 4.0 - localS));
float wSum = saturate(1.0 - abs(localS - 1.0));
float wAut = saturate(1.0 - abs(localS - 2.0));
float wWin = saturate(1.0 - abs(localS - 3.0));
float wTot = max(wSpr + wSum + wAut + wWin, 1e-4);
wSpr /= wTot; wSum /= wTot; wAut /= wTot; wWin /= wTot;

float3 seasonBase = ColSpring * wSpr + ColSummer * wSum + ColAutumn * wAut + ColWinter * wWin;
float3 hueMod = lerp(float3(0.86, 1.02, 1.10), float3(1.16, 1.06, 0.86), treeVar);

// 近似球面 4 档树冠立体明暗 + 强透光 SSS
float hemiUp = saturate(VertexNormalWS.z * 0.46 + 0.54);
float tMid = smoothstep(0.18, 0.52, hemiUp);
float tLit = smoothstep(0.56, 0.90, hemiUp);

float3 shadCol = seasonBase * float3(0.42, 0.54, 0.68);
float3 midCol  = seasonBase * hueMod * 1.02;
float3 litCol  = seasonBase * hueMod * float3(1.18, 1.16, 0.96);
float3 canopyCol = lerp(lerp(shadCol, midCol, tMid), litCol, tLit);
canopyCol *= lerp(0.90, 1.12, macroShift * 0.60 + hA * 0.40);

// 冬日树冠顶面自然覆霜积雪（完全由 SnowCoverage 驱动，秋天 SnowCoverage=0 时绝不串色发粉！）
float snowLocal = saturate(SnowCoverage * 1.18 + aheadShift * 0.25 * SnowCoverage);
float snowMask = smoothstep(0.30, 0.78, VertexNormalWS.z + (hA - 0.5) * 0.24) * saturate(snowLocal);
float3 snowCol = float3(0.58, 0.64, 0.74);
canopyCol = lerp(canopyCol, snowCol, snowMask * 0.86);

// 雨中湿润加深与微高光
float rainWet = saturate(RainIntensity * 0.92 + RoadWetness * 0.28);
canopyCol *= lerp(1.0, 0.72, rainWet);

// 克制 SSS 强度，严格对齐 CoastalDrive 写实树冠立体光影（防止白昼/樱花发灰发粉）
OutSSS = canopyCol * lerp(0.48, 0.86, tLit * 0.68 + tMid * 0.32) * lerp(1.0, 0.35, snowMask) * lerp(1.0, 0.55, rainWet);
OutRoughness = lerp(lerp(0.58, 0.45, tLit), 0.26, rainWet * 0.72);
OutRoughness = lerp(OutRoughness, 0.74, snowMask);

// 平滑单调积分风相位 + 连续长波阵风（杜绝 Time*WindStrength 相位爆炸与跨网格撕裂，并在 110 m 停用前渐隐至 0）
float wpoFade = 1.0 - smoothstep(68.0, 102.0, camDistM);
float crownWeight = smoothstep(-0.15, 0.85, VertexNormalWS.z);
float windAmp = (1.6 + 6.2 * saturate(WindStrength)) * crownWeight * wpoFade;
float waveA = WindPhase + wpM.x * 0.075 + wpM.y * 0.055;
float waveB = WindPhase * 1.63 + wpM.x * 0.16 - wpM.y * 0.12;
float swayX = (sin(waveA) * 0.78 + sin(waveB) * 0.22) * windAmp * 0.65;
float swayY = (cos(waveA * 0.85 + 0.9) * 0.78 + cos(waveB * 0.92) * 0.22) * windAmp;
float swayZ = sin(waveA * 1.15) * windAmp * 0.14;
OutWPO = float3(swayX, swayY, swayZ);

return canopyCol;
""".strip()


SEASON_GRASS_HLSL = r"""
float3 wpM = WorldPosCm * 0.01 + float3(WorldOriginShiftM, 0.0, 0.0);
float camDistM = length(WorldPosCm - CamPosCm) * 0.01;
float hCell = frac(sin(dot(floor(wpM * 0.8), float2(127.1, 311.7))) * 43758.5453);
float patch = sin(wpM.x * 0.14 + wpM.y * 0.11) * 0.5 + 0.5;
float aheadShift = clamp((WorldPosCm.x - PlayerPos.x) * 0.000010, -0.10, 0.14);
float localS = fmod(SeasonPhase + aheadShift + (patch - 0.5) * 0.14 + 8.0, 4.0);
float wSpr = saturate(1.0 - min(localS, 4.0 - localS));
float wSum = saturate(1.0 - abs(localS - 1.0));
float wAut = saturate(1.0 - abs(localS - 2.0));
float wWin = saturate(1.0 - abs(localS - 3.0));
float wTot = max(wSpr + wSum + wAut + wWin, 1e-4);
wSpr /= wTot; wSum /= wTot; wAut /= wTot; wWin /= wTot;

float3 baseG = ColSpring * wSpr + ColSummer * wSum + ColAutumn * wAut + ColWinter * wWin;
float up = saturate(VertexNormalWS.z * 0.5 + 0.5);
float3 hueMod = lerp(float3(0.88, 1.04, 1.06), float3(1.14, 1.06, 0.84), patch * 0.6 + hCell * 0.4);
float3 col = lerp(baseG * float3(0.44, 0.54, 0.52), baseG * float3(1.36, 1.32, 1.04), smoothstep(0.15, 0.88, up)) * hueMod;

float snowMask = saturate(SnowCoverage * 1.08 - (1.0 - wWin) * 0.32) * smoothstep(0.24, 0.80, up);
col = lerp(col, float3(0.56, 0.62, 0.72), snowMask * 0.84);
col *= lerp(1.0, 0.72, saturate(RainIntensity * 0.85));

OutSSS = col * lerp(0.58, 0.96, up) * lerp(1.0, 0.35, snowMask);
OutRoughness = lerp(lerp(0.62, 0.48, up), 0.32, saturate(RainIntensity * 0.7));

float wpoFade = 1.0 - smoothstep(38.0, 58.0, camDistM);
float windAmp = (1.2 + 4.8 * saturate(WindStrength)) * smoothstep(0.15, 0.90, up) * wpoFade;
float ph = WindPhase * 1.35 + wpM.x * 0.32 + wpM.y * 0.24;
OutWPO = float3(sin(ph) * windAmp * 0.6, cos(ph * 0.88) * windAmp, 0.0);
return col;
""".strip()


SEASON_WILDFLOWER_HLSL = r"""
float3 wpM = WorldPosCm * 0.01 + float3(WorldOriginShiftM, 0.0, 0.0);
float camDistM = length(WorldPosCm - CamPosCm) * 0.01;
float2 cell = floor(wpM.xy * 0.8);
float h1 = frac(sin(dot(cell, float2(127.1, 311.7))) * 43758.5453);
float h2 = frac(sin(dot(cell + 17.3, float2(269.5, 183.3))) * 43758.5453);
float aheadShift = clamp((WorldPosCm.x - PlayerPos.x) * 0.000010, -0.10, 0.14);
float localS = fmod(SeasonPhase + aheadShift + (h1 - 0.5) * 0.16 + 8.0, 4.0);
float wSpr = saturate(1.0 - min(localS, 4.0 - localS));
float wSum = saturate(1.0 - abs(localS - 1.0));
float wAut = saturate(1.0 - abs(localS - 2.0));
float wWin = saturate(1.0 - abs(localS - 3.0));
float wTot = max(wSpr + wSum + wAut + wWin, 1e-4);
wSpr /= wTot; wSum /= wTot; wAut /= wTot; wWin /= wTot;

// 春：精致粉樱+浅紫；夏：明黄+绯红；秋：金菊+暖橙；冬：寒霜冰花（对齐 -4 EV 线性色板）
float3 cSpr = lerp(float3(0.68, 0.28, 0.42), float3(0.48, 0.26, 0.68), step(0.48, h1));
float3 cSum = lerp(float3(0.68, 0.48, 0.05), float3(0.64, 0.14, 0.16), step(0.46, h1));
float3 cAut = lerp(float3(0.64, 0.30, 0.04), float3(0.56, 0.12, 0.03), step(0.50, h1));
float3 cWin = lerp(float3(0.54, 0.60, 0.68), float3(0.44, 0.52, 0.62), step(0.50, h1));

float3 blossom = (cSpr * wSpr + cSum * wSum + cAut * wAut + cWin * wWin) * lerp(0.88, 1.14, h2);
float up = saturate(VertexNormalWS.z * 0.5 + 0.5);
blossom = lerp(blossom, float3(0.56, 0.62, 0.70), saturate(SnowCoverage) * 0.72);
blossom *= lerp(1.0, 0.74, saturate(RainIntensity * 0.8));

OutSSS = blossom * lerp(0.46, 0.82, up);
OutRoughness = lerp(0.46, 0.28, saturate(RainIntensity * 0.7));
float wpoFade = 1.0 - smoothstep(38.0, 58.0, camDistM);
float windAmp = (1.3 + 5.2 * saturate(WindStrength)) * smoothstep(0.15, 0.90, up) * wpoFade;
float ph = WindPhase * 1.42 + wpM.x * 0.36 + wpM.y * 0.28;
OutWPO = float3(sin(ph) * windAmp * 0.65, cos(ph * 0.85) * windAmp, 0.0);
return blossom * lerp(0.76, 1.16, up);
""".strip()


SEASON_TERRAIN_HLSL = r"""
// 四季动态三向地形/崖壁/远山着色器：春夏翠绿 -> 金秋暖赭 -> 凛冬雪山覆雪 + 暴雨湿岩反光（显式导数 + [branch] 硬件真剪枝，画质零损失）
float3 wpM = WorldPosCm * 0.01 + float3(WorldOriginShiftM, 0.0, 0.0);
float3 wn = normalize(VertexNormalWS);
float3 an = abs(wn);
float3 an2 = an * an;
float3 w = an2 * an2;
w /= max(w.x + w.y + w.z, 1e-4);

float2 ddxXY = ddx(wpM.xy); float2 ddyXY = ddy(wpM.xy);
float2 ddxXZ = ddx(wpM.xz); float2 ddyXZ = ddy(wpM.xz);
float2 ddxYZ = ddx(wpM.yz); float2 ddyYZ = ddy(wpM.yz);

float camDistM = length(WorldPosCm - CamPosCm) * 0.01;
float detailFade = 1.0 - smoothstep(55.0, 290.0, camDistM);
float farMtnMask = smoothstep(180.0, 650.0, camDistM);

// 四季权重（含前向空间渐进）
float aheadShift = clamp((WorldPosCm.x - PlayerPos.x) * 0.000009, -0.10, 0.14);
float localS = fmod(SeasonPhase + aheadShift + 8.0, 4.0);
float wSpr = saturate(1.0 - min(localS, 4.0 - localS));
float wSum = saturate(1.0 - abs(localS - 1.0));
float wAut = saturate(1.0 - abs(localS - 2.0));
float wWin = saturate(1.0 - abs(localS - 3.0));
float wTot = max(wSpr + wSum + wAut + wWin, 1e-4);
wSpr /= wTot; wSum /= wTot; wAut /= wTot; wWin /= wTot;

float3 macroSamp = float3(0.0, 0.0, 0.0);
[branch] if (w.z > 0.025) macroSamp += Texture2DSampleGrad(RockDiff, RockDiffSampler, wpM.xy * 0.012, ddxXY * 0.012, ddyXY * 0.012).rgb * w.z;
[branch] if (w.y > 0.025) macroSamp += Texture2DSampleGrad(RockDiff, RockDiffSampler, wpM.xz * 0.012, ddxXZ * 0.012, ddyXZ * 0.012).rgb * w.y;
[branch] if (w.x > 0.025) macroSamp += Texture2DSampleGrad(RockDiff, RockDiffSampler, wpM.yz * 0.012, ddxYZ * 0.012, ddyYZ * 0.012).rgb * w.x;
float3 ultraSamp = float3(0.0, 0.0, 0.0);
[branch] if (w.z > 0.025) ultraSamp += Texture2DSampleGrad(RockDiff, RockDiffSampler, wpM.xy * 0.0042, ddxXY * 0.0042, ddyXY * 0.0042).rgb * w.z;
[branch] if (w.y > 0.025) ultraSamp += Texture2DSampleGrad(RockDiff, RockDiffSampler, wpM.xz * 0.0042, ddxXZ * 0.0042, ddyXZ * 0.0042).rgb * w.y;
[branch] if (w.x > 0.025) ultraSamp += Texture2DSampleGrad(RockDiff, RockDiffSampler, wpM.yz * 0.0042, ddxYZ * 0.0042, ddyYZ * 0.0042).rgb * w.x;
float macroVal = saturate(dot(macroSamp, float3(0.33, 0.34, 0.33)) * 0.56 + dot(ultraSamp, float3(0.33, 0.34, 0.33)) * 0.44);
float macroMod = lerp(0.80, 1.24, macroVal);

// 提前计算草/岩坡度遮罩，纯草坡跳过昂贵岩石采样、纯陡崖跳过草甸采样
float altFactor = saturate((wpM.z - 25.0) / 145.0);
float effectiveThresh = SlopeThresh + farMtnMask * altFactor * 0.16;
float slopeSignal = wn.z + (macroVal - 0.5) * 0.24;
float grassMask = saturate((slopeSignal - effectiveThresh) * 5.6) * GrassWeight;

// 岩石色板随季节微调
float sMid = RockScale * 0.072;
float sDet = RockScale * 0.25;
float3 rockCol = float3(0.10, 0.10, 0.10);
[branch] if (grassMask < 0.995)
{
    float3 dynRockTint =
        RockTint * float3(0.98, 0.98, 0.96) * wSpr +
        RockTint * float3(1.04, 0.98, 0.90) * wSum +
        RockTint * float3(1.12, 0.80, 0.62) * wAut +
        RockTint * float3(0.72, 0.78, 0.90) * wWin;

    float3 rockMid = float3(0.0, 0.0, 0.0);
    [branch] if (w.z > 0.025) rockMid += Texture2DSampleGrad(RockDiff, RockDiffSampler, wpM.xy * sMid, ddxXY * sMid, ddyXY * sMid).rgb * w.z;
    [branch] if (w.y > 0.025) rockMid += Texture2DSampleGrad(RockDiff, RockDiffSampler, wpM.xz * sMid, ddxXZ * sMid, ddyXZ * sMid).rgb * w.y;
    [branch] if (w.x > 0.025) rockMid += Texture2DSampleGrad(RockDiff, RockDiffSampler, wpM.yz * sMid, ddxYZ * sMid, ddyYZ * sMid).rgb * w.x;
    float3 rockTex = rockMid * 0.68 + ultraSamp * 0.34;
    [branch] if (detailFade > 0.01)
    {
        float3 rockDet = float3(0.0, 0.0, 0.0);
        [branch] if (w.z > 0.025) rockDet += Texture2DSampleGrad(RockDiff, RockDiffSampler, wpM.xy * sDet, ddxXY * sDet, ddyXY * sDet).rgb * w.z;
        [branch] if (w.y > 0.025) rockDet += Texture2DSampleGrad(RockDiff, RockDiffSampler, wpM.xz * sDet, ddxXZ * sDet, ddyXZ * sDet).rgb * w.y;
        [branch] if (w.x > 0.025) rockDet += Texture2DSampleGrad(RockDiff, RockDiffSampler, wpM.yz * sDet, ddxYZ * sDet, ddyYZ * sDet).rgb * w.x;
        rockTex = lerp(rockTex, rockMid * 0.52 + rockDet * 0.52, detailFade * 0.85);
    }
    float strataWave = 0.5 + 0.5 * sin(wpM.z * 0.26 + ultraSamp.r * 5.0) * (0.65 + 0.35 * sin(wpM.z * 0.78 + macroSamp.r * 4.2));
    rockCol = rockTex * dynRockTint * (macroMod * lerp(0.88, 1.12, strataWave));
}

// 草甸/林坡色板（陡崖纯岩像素直接跳过）
float3 finalMeadow = float3(0.05, 0.14, 0.03);
[branch] if (grassMask > 0.005)
{
    float3 dynMeadowTint =
        float3(0.068, 0.228, 0.036) * wSpr +
        float3(0.054, 0.190, 0.032) * wSum +
        float3(0.265, 0.155, 0.040) * wAut +
        float3(0.180, 0.215, 0.260) * wWin;
    dynMeadowTint = lerp(MeadowTint, dynMeadowTint, 0.90);

    float mMacScale = MeadowScale * 0.042;
    float2 uvM2 = float2(wpM.x * 0.866 - wpM.y * 0.5, wpM.x * 0.5 + wpM.y * 0.866) * mMacScale;
    float2 ddxM2 = float2(ddxXY.x * 0.866 - ddxXY.y * 0.5, ddxXY.x * 0.5 + ddxXY.y * 0.866) * mMacScale;
    float2 ddyM2 = float2(ddyXY.x * 0.866 - ddyXY.y * 0.5, ddyXY.x * 0.5 + ddyXY.y * 0.866) * mMacScale;
    float3 meadMac = Texture2DSampleGrad(MeadowDiff, MeadowDiffSampler, uvM2, ddxM2, ddyM2).rgb;
    float3 meadTex = meadMac;
    [branch] if (detailFade > 0.01)
    {
        float mDetScale = MeadowScale * 0.16;
        float3 meadDet = Texture2DSampleGrad(MeadowDiff, MeadowDiffSampler, wpM.xy * mDetScale, ddxXY * mDetScale, ddyXY * mDetScale).rgb;
        meadTex = lerp(meadMac, meadDet * 0.62 + meadMac * 0.42, detailFade * 0.85);
    }
    float3 meadCol = meadTex * dynMeadowTint * lerp(0.84, 1.18, macroVal);

    float forestBand = farMtnMask * grassMask * (1.0 - altFactor * 0.72);
    finalMeadow = meadCol;
    [branch] if (forestBand > 0.01)
    {
        float treeDot = Texture2DSampleGrad(MeadowDiff, MeadowDiffSampler, wpM.xy * 0.032, ddxXY * 0.032, ddyXY * 0.032).g;
        float3 farForestCol = meadCol * lerp(0.72, 1.16, smoothstep(0.35, 0.78, treeDot));
        finalMeadow = lerp(meadCol, farForestCol, forestBand * 0.65);
    }
}

// 中和源瓦片顶点色中的暮金暖偏，同时保留环境光遮蔽明暗层次，使春夏草坡纯净青翠
float vcLum = dot(VertCol, float3(0.299, 0.587, 0.114));
float3 neutralVC = lerp(float3(vcLum, vcLum, vcLum), VertCol, 0.22);
float3 finalCol = lerp(rockCol, finalMeadow, grassMask) * neutralVC;

// 冬日覆雪（陡崖露冷花岗岩、缓坡与高山脊覆凛冽细雪，严控线性反照率 0.52-0.68 防过曝）
float snowLevel = saturate(SnowCoverage * 1.14 + altFactor * SnowCoverage * 0.35 - (1.0 - wWin) * 0.22);
float snowSlope = smoothstep(0.45, 0.78, wn.z + (macroVal - 0.5) * 0.28 + altFactor * 0.18);
float snowMask = saturate(snowSlope * snowLevel);
float3 snowAlbedo = float3(0.52, 0.58, 0.68) * lerp(0.86, 1.08, macroVal);
finalCol = lerp(finalCol, snowAlbedo, snowMask * 0.88);

// 暴雨湿润岩壁加深 + 微镜面泛光
float rainWet = saturate(RainIntensity * 0.95 + RoadWetness * 0.25) * (1.0 - snowMask * 0.85);
finalCol *= lerp(1.0, 0.62, rainWet);

// 三向法线（显式导数 + [branch] 硬件真剪枝，大幅降低纹理带宽且像素视觉完全一致）
float2 rNorUltraXY = float2(0.0, 0.0);
[branch] if (w.z > 0.025) rNorUltraXY += UnpackNormalMap(Texture2DSampleGrad(RockNor, RockNorSampler, wpM.xy * 0.014, ddxXY * 0.014, ddyXY * 0.014)).xy * w.z;
[branch] if (w.y > 0.025) rNorUltraXY += UnpackNormalMap(Texture2DSampleGrad(RockNor, RockNorSampler, wpM.xz * 0.014, ddxXZ * 0.014, ddyXZ * 0.014)).xy * w.y;
[branch] if (w.x > 0.025) rNorUltraXY += UnpackNormalMap(Texture2DSampleGrad(RockNor, RockNorSampler, wpM.yz * 0.014, ddxYZ * 0.014, ddyYZ * 0.014)).xy * w.x;

float2 rNorMidXY = float2(0.0, 0.0);
[branch] if (grassMask < 0.995 || detailFade > 0.01)
{
    [branch] if (w.z > 0.025) rNorMidXY += UnpackNormalMap(Texture2DSampleGrad(RockNor, RockNorSampler, wpM.xy * sMid, ddxXY * sMid, ddyXY * sMid)).xy * w.z;
    [branch] if (w.y > 0.025) rNorMidXY += UnpackNormalMap(Texture2DSampleGrad(RockNor, RockNorSampler, wpM.xz * sMid, ddxXZ * sMid, ddyXZ * sMid)).xy * w.y;
    [branch] if (w.x > 0.025) rNorMidXY += UnpackNormalMap(Texture2DSampleGrad(RockNor, RockNorSampler, wpM.yz * sMid, ddxYZ * sMid, ddyYZ * sMid)).xy * w.x;
}

float2 rNorDetXY = float2(0.0, 0.0);
[branch] if (grassMask < 0.995 && detailFade > 0.01)
{
    [branch] if (w.z > 0.025) rNorDetXY += UnpackNormalMap(Texture2DSampleGrad(RockNor, RockNorSampler, wpM.xy * sDet, ddxXY * sDet, ddyXY * sDet)).xy * w.z;
    [branch] if (w.y > 0.025) rNorDetXY += UnpackNormalMap(Texture2DSampleGrad(RockNor, RockNorSampler, wpM.xz * sDet, ddxXZ * sDet, ddyXZ * sDet)).xy * w.y;
    [branch] if (w.x > 0.025) rNorDetXY += UnpackNormalMap(Texture2DSampleGrad(RockNor, RockNorSampler, wpM.yz * sDet, ddxYZ * sDet, ddyYZ * sDet)).xy * w.x;
}

float nearGrassFade = 1.0 - smoothstep(16.0, 68.0, camDistM);
float2 mNorXY = float2(0.0, 0.0);
[branch] if (grassMask > 0.005 && nearGrassFade > 0.01)
{
    mNorXY = UnpackNormalMap(Texture2DSampleGrad(MeadowNor, MeadowNorSampler, wpM.xy * 0.42, ddxXY * 0.42, ddyXY * 0.42)).xy;
}
float3 rockNorMix = normalize(float3(
    rNorUltraXY * (0.48 + 0.18 * farMtnMask) + rNorMidXY * (0.46 + 0.24 * detailFade) + rNorDetXY * (0.34 * detailFade),
    1.0));
float3 grassNorMix = normalize(float3(
    mNorXY * (0.28 * nearGrassFade) + rNorUltraXY * (0.32 + 0.16 * farMtnMask) + rNorMidXY * (0.18 * detailFade),
    1.0));
float3 blendNor = lerp(rockNorMix, grassNorMix, grassMask);
blendNor = lerp(blendNor, float3(0.0, 0.0, 1.0), snowMask * 0.45);
float norAmp = lerp(0.82, 0.96, detailFade);
OutNormal = normalize(float3(blendNor.xy * norAmp, max(blendNor.z, 0.48)));

float baseR = lerp(0.78 + 0.10 * (1.0 - macroSamp.r), 0.88, grassMask);
baseR = lerp(baseR, 0.62, snowMask);
OutRoughness = lerp(baseR, 0.24, rainWet * 0.78);
return finalCol;
""".strip()


SEASON_ASPHALT_HLSL = r"""
// 四季动态晴雨雪沥青着色器：干爽颗粒 -> 暴雨积水同心雨滴涟漪 + 闪电镜面反光 -> 冬日路肩薄霜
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

float wet = saturate(max(Wetness, RainIntensity * 0.92));
float rain = saturate(RainIntensity);
float snow = saturate(SnowCoverage);
float2 pM = WorldPosCm.xy * 0.01 + float2(WorldOriginShiftM, 0.0);
float camDistM = length(WorldPosCm - CamPosCm) * 0.01;

float macroTone = WetNoise::ValueNoise(pM * 0.032 + float2(3.1, -7.4));
float rutWave = WetNoise::ValueNoise(pM * float2(0.06, 0.85) + float2(1.7, -4.2));
float tirePolish = smoothstep(0.36, 0.78, rutWave);

float puddle = 0.0;
float damp = 0.0;
if (wet > 0.14)
{
    float wetActive = saturate((wet - 0.14) / 0.55);
    float warpX = WetNoise::ValueNoise(pM * 0.048 + float2(13.7, 4.1)) - 0.5;
    float warpY = WetNoise::ValueNoise(pM * 0.048 + float2(-6.3, 19.2)) - 0.5;
    float2 pw = pM * float2(0.50, 1.30) + float2(warpX * 4.5, warpY * 2.2);
    float nMacro = WetNoise::ValueNoise(pw * 0.088);
    float nMid   = WetNoise::ValueNoise(pw * 0.24 + float2(5.2, -3.8));
    float nFine  = WetNoise::ValueNoise(pM * 0.68 + float2(-11.4, 8.6));
    float basin  = nMacro * 0.52 + nMid * 0.34 + nFine * 0.14;
    float thresh = lerp(0.75, 0.44, wetActive);
    puddle = smoothstep(thresh, thresh + 0.065, basin) * wetActive;
    damp   = smoothstep(thresh - 0.18, thresh + 0.02, basin) * wetActive;
}

float3 baseCol = DryBase * lerp(0.86, 1.12, macroTone) * lerp(1.0, 0.92, tirePolish * 0.55);
float porosity = lerp(1.0, 0.70, damp);
porosity = lerp(porosity, 0.50, puddle);
baseCol *= porosity;

// 冬日薄霜（主要集中在非车辙区域，强化深色行车轮迹对比确保高清路感）
if (snow > 0.10)
{
    float frostPatch = WetNoise::ValueNoise(pM * 0.19 + float2(8.1, -5.3));
    float frostMask = smoothstep(0.48, 0.80, frostPatch) * (1.0 - tirePolish * 0.88) * saturate((snow - 0.10) / 0.75);
    baseCol = lerp(baseCol, float3(0.48, 0.54, 0.64), frostMask * 0.46);
}

// 玩家车底阴影 + 尾灯湿地倒影 + 闪电湿地瞬时天光倒影
float2 relXY = WorldPosCm.xy - PlayerPos.xy;
float dz = abs(WorldPosCm.z - PlayerPos.z);
float nearCarZ = 1.0 - smoothstep(45.0, 145.0, dz);
float3 emiss = float3(0.0, 0.0, 0.0);
[branch] if (nearCarZ > 0.001 && abs(relXY.x) < 750.0 && abs(relXY.y) < 750.0)
{
    float2 fwd2 = normalize(PlayerFwd.xy + float2(1e-5, 0.0));
    float2 rgt2 = normalize(PlayerRight.xy + float2(0.0, 1e-5));
    float along = dot(relXY, fwd2);
    float side = dot(relXY, rgt2);

    float shadowBody = exp(-(along * along) / (215.0 * 215.0) - (side * side) / (104.0 * 104.0));
    baseCol *= lerp(1.0, 0.42, saturate(shadowBody * 1.12) * nearCarZ * 0.82);

    float rearZone = smoothstep(-620.0, -340.0, along) * (1.0 - smoothstep(-215.0, -135.0, along));
    float lampHalfWidth = clamp(PlayerRight.z, 34.0, 90.0);
    float leftLamp = exp(-((side + lampHalfWidth) * (side + lampHalfWidth)) / (36.0 * 36.0));
    float rightLamp = exp(-((side - lampHalfWidth) * (side - lampHalfWidth)) / (36.0 * 36.0));
    float lampBand = (leftLamp + rightLamp) * rearZone * nearCarZ;
    float wetReflect = saturate(puddle * 1.05 + damp * 0.35 + 0.08);
    float brakeBoost = 0.45 + 52.0 * saturate(BrakeGlow);
    float rippleShimmer = 0.88 + 0.12 * sin(along * 0.08 + TimeSec * 3.5);
    emiss += float3(1.0, 0.055, 0.022) * (lampBand * wetReflect * brakeBoost * rippleShimmer * 0.92);

    // 暴雨/黄昏前灯在湿路面投下柔和双光束反光
    float frontZone = smoothstep(180.0, 460.0, along) * (1.0 - smoothstep(560.0, 780.0, along));
    float headBand = (leftLamp + rightLamp) * frontZone * nearCarZ;
    emiss += float3(0.94, 0.96, 1.00) * (headBand * wetReflect * saturate(rain * 1.15 + snow * 0.45) * 0.72);
}

if (LightningFlash > 0.01 && puddle > 0.05)
{
    emiss += float3(0.32, 0.44, 0.68) * (puddle * saturate(LightningFlash) * 0.48);
}

float farRelax = smoothstep(42.0, 145.0, camDistM);
float dryR = clamp(DryRough, 0.62, 0.86) * lerp(1.0, 0.90, tirePolish);
float puddleRough = lerp(0.034, 0.11, farRelax);
float r = lerp(dryR, min(dryR, 0.28), damp);
OutRoughness = lerp(r, puddleRough, puddle);
OutSpecular = lerp(0.46, 0.84, puddle);

float dryNormFade = lerp(1.00, 0.35, smoothstep(18.0, 95.0, camDistM));
float3 cleanDryN = normalize(float3(DryNormal.xy * dryNormFade, max(DryNormal.z, 0.26)));

// 暴雨积水同心圆雨滴涟漪法线！
float3 waterN = float3(0.0, 0.0, 1.0);
[branch] if (puddle > 0.03 && camDistM < 95.0)
{
    float2 rippleN = float2(0.0, 0.0);
    if (rain > 0.05)
    {
        float2 cellG = pM * 2.2;
        float2 ci = floor(cellG);
        float2 cf = frac(cellG) - 0.5;
        float h = WetNoise::Hash21(ci);
        float tCycle = frac(TimeSec * (1.6 + h * 0.9) + h * 7.3);
        float2 dropPos = float2(frac(h * 13.7) - 0.5, frac(h * 29.1) - 0.5) * 0.55;
        float2 dVec = cf - dropPos;
        float dist = length(dVec) + 1e-4;
        float ring = sin((dist - tCycle * 0.48) * 34.0) * exp(-abs(dist - tCycle * 0.48) * 20.0) * (1.0 - tCycle);
        rippleN = (dVec / dist) * (ring * 0.095 * rain * (1.0 - farRelax * 0.8));
    }
    float2 driftUV = pM * 0.85 + float2(TimeSec * 0.18, -TimeSec * 0.14);
    float h0 = WetNoise::ValueNoise(driftUV);
    float hx = WetNoise::ValueNoise(driftUV + float2(0.18, 0.0));
    float hy = WetNoise::ValueNoise(driftUV + float2(0.0, 0.18));
    float amp = (0.012 + 0.025 * rain) * (1.0 - farRelax * 0.75);
    waterN = normalize(float3((h0 - hx) * amp + rippleN.x, (h0 - hy) * amp + rippleN.y, 1.0));
}
OutNormal = normalize(lerp(cleanDryN, waterN, saturate(puddle * 0.94 + damp * 0.20)));
OutEmissive = emiss;
return baseCol;
""".strip()


SEASON_OCEAN_HLSL = r"""
// 四季动态海面（春日碧蓝 -> 盛夏宝石蓝 -> 雷暴暗青狂涛 -> 冬日极地钢蓝；采用单调积分 WindPhase 防阵风回弹）
float2 wpM = WorldPosCm.xy * 0.01 + float2(WorldOriginShiftM, 0.0);
float camDistM = length(WorldPosCm - CamPosCm) * 0.01;

float localS = fmod(SeasonPhase + 8.0, 4.0);
float wSpr = saturate(1.0 - min(localS, 4.0 - localS));
float wSum = saturate(1.0 - abs(localS - 1.0));
float wAut = saturate(1.0 - abs(localS - 2.0));
float wWin = saturate(1.0 - abs(localS - 3.0));
float wTot = max(wSpr + wSum + wAut + wWin, 1e-4);
wSpr /= wTot; wSum /= wTot; wAut /= wTot; wWin /= wTot;

float storm = saturate(StormIntensity);
float waveT = WindPhase * 0.72;

float2 uv1 = wpM * 0.022 + float2(waveT * 0.012, -waveT * 0.008);
float2 uv2 = float2(wpM.x * 0.80 - wpM.y * 0.60, wpM.x * 0.60 + wpM.y * 0.80) * 0.068 + float2(-waveT * 0.019, waveT * 0.015);
float2 uv3 = float2(wpM.x * 0.50 + wpM.y * 0.866, -wpM.x * 0.866 + wpM.y * 0.50) * 0.22 + float2(waveT * 0.030, waveT * 0.020);

float3 n1 = Texture2DSample(WaterNor, WaterNorSampler, uv1).xyz * 2.0 - 1.0;
float3 n2 = Texture2DSample(WaterNor, WaterNorSampler, uv2).xyz * 2.0 - 1.0;
float3 n3 = Texture2DSample(WaterNor, WaterNorSampler, uv3).xyz * 2.0 - 1.0;

float3 viewDir = normalize(CamPosCm - WorldPosCm);
float ndotv = saturate(viewDir.z);
float grazingKeep = lerp(0.54, 1.0, smoothstep(0.02, 0.24, ndotv));
float fineFade = 1.0 - smoothstep(45.0, 220.0, camDistM);
float midFade  = lerp(0.36, 1.0, 1.0 - smoothstep(160.0, 900.0, camDistM));
float farFade  = lerp(0.48, 1.0, 1.0 - smoothstep(450.0, 2200.0, camDistM));
float chopAmp = 1.0 + 0.65 * storm;
float2 nXY = (n1.xy * (0.48 * farFade) + n2.xy * (0.34 * midFade) + n3.xy * (0.18 * fineFade)) * grazingKeep * chopAmp;
OutNormal = normalize(float3(nXY, 1.0));

float fresnel = pow(1.0 - ndotv, 5.0);
float waveCrest = saturate((n1.x * 0.60 + n2.y * 0.40) * 0.65 + 0.50);
float nearShoreBand = 1.0 - smoothstep(30.0, 260.0, camDistM);

float3 deepCol =
    float3(0.0022, 0.026, 0.068) * wSpr +
    float3(0.0020, 0.022, 0.064) * wSum +
    float3(0.0025, 0.013, 0.040) * wAut +
    float3(0.0022, 0.016, 0.044) * wWin;
float3 shallowCol =
    float3(0.0045, 0.068, 0.096) * wSpr +
    float3(0.0040, 0.056, 0.088) * wSum +
    float3(0.0050, 0.026, 0.056) * wAut +
    float3(0.0050, 0.036, 0.064) * wWin;
deepCol = lerp(deepCol, float3(0.0018, 0.0048, 0.0115), storm * 0.80);
shallowCol = lerp(shallowCol, float3(0.0038, 0.0095, 0.0185), storm * 0.74);

float3 baseCol = lerp(deepCol, shallowCol, saturate(nearShoreBand * 0.65 + (1.0 - fresnel) * 0.12)) * VertCol;
baseCol *= lerp(0.76, 1.24, waveCrest);
// 雷暴浪尖白沫微痕
float whitecap = smoothstep(0.76, 0.96, waveCrest) * storm * 0.24;
baseCol = lerp(baseCol, float3(0.36, 0.42, 0.50), whitecap);

OutRoughness = lerp(0.082, 0.18, smoothstep(180.0, 1400.0, camDistM));
OutRoughness = clamp(OutRoughness + storm * 0.05 + (0.5 - waveCrest) * 0.022, 0.070, 0.28);
OutSpecular = lerp(0.25, 0.18, fresnel);
float aoGrazing = lerp(0.84, 1.0, smoothstep(0.03, 0.22, ndotv));
OutAO = clamp(0.28 * aoGrazing * lerp(0.86, 1.12, waveCrest), 0.08, 0.58);
return baseCol;
""".strip()


def _world_pos_no_wpo(mat, x: int, y: int):
    """创建排除材质 WPO 位移的世界坐标节点，防止风摆或防 Z-fighting 下沉偏移引起像素采样抖动。"""
    node = LIB.create_material_expression(mat, ue.MaterialExpressionWorldPosition, x, y)
    enum_cls = getattr(ue, "WorldPositionIncludedOffsets", None)
    if enum_cls is not None and hasattr(enum_cls, "WPT_EXCLUDE_ALL_SHADER_OFFSETS"):
        node.set_editor_property("world_position_shader_offset", enum_cls.WPT_EXCLUDE_ALL_SHADER_OFFSETS)
    return node


def _build_season_foliage_mat(
    mpc,
    name: str,
    code: str,
    desc: str,
    c_spr: tuple[float, float, float],
    c_sum: tuple[float, float, float],
    c_aut: tuple[float, float, float],
    c_win: tuple[float, float, float],
    *,
    is_wildflower: bool = False,
):
    mat, path = _create_or_load_material(FS_MAT_DIR, name)
    LIB.delete_all_material_expressions(mat)
    _set(mat, "two_sided", True)
    _set(mat, "shading_model", ue.MaterialShadingModel.MSM_TWO_SIDED_FOLIAGE)
    LIB.set_base_material_usage(mat, ue.MaterialUsage.MATUSAGE_INSTANCED_STATIC_MESHES)
    LIB.set_base_material_usage(mat, ue.MaterialUsage.MATUSAGE_NANITE)

    n_wp = _world_pos_no_wpo(mat, -860, -240)
    n_cp = LIB.create_material_expression(mat, ue.MaterialExpressionCameraPositionWS, -860, -160)
    n_vn = LIB.create_material_expression(mat, ue.MaterialExpressionVertexNormalWS, -860, -80)
    n_wph = _mpc_param(mat, mpc, "WindPhase", -860, 0)
    n_wos = _mpc_param(mat, mpc, "WorldOriginShiftM", -860, 80)
    n_sp = _mpc_param(mat, mpc, "SeasonPhase", -860, 160)
    n_sn = _mpc_param(mat, mpc, "SnowCoverage", -860, 240)
    n_rn = _mpc_param(mat, mpc, "RainIntensity", -860, 320)
    n_rw = _mpc_param(mat, mpc, "RoadWetness", -860, 400)
    n_wd = _mpc_param(mat, mpc, "WindStrength", -860, 480)
    n_pp = _mpc_param(mat, mpc, "PlayerWorldPos", -860, 560)

    custom = LIB.create_material_expression(mat, ue.MaterialExpressionCustom, -220, 120)
    custom.set_editor_property("description", desc)
    custom.set_editor_property("output_type", ue.CustomMaterialOutputType.CMOT_FLOAT3)

    if is_wildflower:
        _set_custom_io(
            custom,
            (
                "WorldPosCm", "CamPosCm", "VertexNormalWS", "WindPhase", "WorldOriginShiftM",
                "SeasonPhase", "SnowCoverage", "RainIntensity", "WindStrength", "PlayerPos",
            ),
            (
                ("OutSSS", ue.CustomMaterialOutputType.CMOT_FLOAT3),
                ("OutRoughness", ue.CustomMaterialOutputType.CMOT_FLOAT1),
                ("OutWPO", ue.CustomMaterialOutputType.CMOT_FLOAT3),
            ),
        )
        custom.set_editor_property("code", code)
        for src, dst in (
            (n_wp, "WorldPosCm"), (n_cp, "CamPosCm"), (n_vn, "VertexNormalWS"),
            (n_wph, "WindPhase"), (n_wos, "WorldOriginShiftM"),
            (n_sp, "SeasonPhase"), (n_sn, "SnowCoverage"), (n_rn, "RainIntensity"),
            (n_wd, "WindStrength"), (n_pp, "PlayerPos"),
        ):
            _connect(src, "", custom, dst, f"{name}:{dst}")
    else:
        n_cspr = _const3(mat, c_spr, -860, 660)
        n_csum = _const3(mat, c_sum, -860, 760)
        n_caut = _const3(mat, c_aut, -860, 860)
        n_cwin = _const3(mat, c_win, -860, 960)
        inputs = (
            "WorldPosCm", "CamPosCm", "VertexNormalWS", "WindPhase", "WorldOriginShiftM",
            "SeasonPhase", "SnowCoverage", "RainIntensity", "RoadWetness", "WindStrength", "PlayerPos",
            "ColSpring", "ColSummer", "ColAutumn", "ColWinter",
        ) if code is SEASON_FOLIAGE_HLSL else (
            "WorldPosCm", "CamPosCm", "VertexNormalWS", "WindPhase", "WorldOriginShiftM",
            "SeasonPhase", "SnowCoverage", "RainIntensity", "WindStrength", "PlayerPos",
            "ColSpring", "ColSummer", "ColAutumn", "ColWinter",
        )
        _set_custom_io(
            custom,
            inputs,
            (
                ("OutSSS", ue.CustomMaterialOutputType.CMOT_FLOAT3),
                ("OutRoughness", ue.CustomMaterialOutputType.CMOT_FLOAT1),
                ("OutWPO", ue.CustomMaterialOutputType.CMOT_FLOAT3),
            ),
        )
        custom.set_editor_property("code", code)
        pairs = [
            (n_wp, "WorldPosCm"), (n_cp, "CamPosCm"), (n_vn, "VertexNormalWS"),
            (n_wph, "WindPhase"), (n_wos, "WorldOriginShiftM"),
            (n_sp, "SeasonPhase"), (n_sn, "SnowCoverage"), (n_rn, "RainIntensity"),
            (n_wd, "WindStrength"), (n_pp, "PlayerPos"),
            (n_cspr, "ColSpring"), (n_csum, "ColSummer"), (n_caut, "ColAutumn"), (n_cwin, "ColWinter"),
        ]
        if code is SEASON_FOLIAGE_HLSL:
            pairs.append((n_rw, "RoadWetness"))
        for src, dst in pairs:
            _connect(src, "", custom, dst, f"{name}:{dst}")

    _connect_prop(custom, "return", MP.MP_BASE_COLOR, f"{name}:Base")
    _connect_prop(custom, "OutSSS", MP.MP_SUBSURFACE_COLOR, f"{name}:SSS")
    _connect_prop(custom, "OutRoughness", MP.MP_ROUGHNESS, f"{name}:Rough")
    _connect_prop(custom, "OutWPO", MP.MP_WORLD_POSITION_OFFSET, f"{name}:WPO")
    _connect_prop(_const1(mat, 0.0, -220, 360), "", MP.MP_METALLIC, f"{name}:Met")

    LIB.recompile_material(mat)
    ASSETS.save_asset(path, only_if_is_dirty=False)
    return mat


def _build_season_terrain_mat(
    mpc,
    name: str,
    rock_tint: tuple[float, float, float],
    meadow_tint: tuple[float, float, float],
    *,
    slope_thresh: float,
    grass_weight: float,
    rock_scale: float,
    meadow_scale: float,
    nanite: bool = False,
    use_gravel_diff: bool = False,
    z_offset_cm: float = 0.0,
):
    mat, path = _create_or_load_material(FS_MAT_DIR, name)
    t_rock_d = ASSETS.load_asset(f"{COAST_ROOT}/Textures/{'gravel_diff' if use_gravel_diff else 'rock_diff'}")
    t_rock_n = ASSETS.load_asset(f"{COAST_ROOT}/Textures/{'gravel_nor' if use_gravel_diff else 'rock_nor'}")
    t_mead_d = ASSETS.load_asset(f"{COAST_ROOT}/Textures/meadow_diff")
    t_mead_n = ASSETS.load_asset(f"{COAST_ROOT}/Textures/meadow_nor")
    if not (t_rock_d and t_rock_n and t_mead_d and t_mead_n):
        raise RuntimeError("[FourSeasons] 缺少共享 2K 地形贴图")

    LIB.delete_all_material_expressions(mat)
    _set(mat, "material_domain", ue.MaterialDomain.MD_SURFACE)
    _set(mat, "shading_model", ue.MaterialShadingModel.MSM_DEFAULT_LIT)
    if nanite:
        LIB.set_base_material_usage(mat, ue.MaterialUsage.MATUSAGE_NANITE)
        LIB.set_base_material_usage(mat, ue.MaterialUsage.MATUSAGE_INSTANCED_STATIC_MESHES)

    n_rd = _tex_obj(mat, t_rock_d, -960, -360)
    n_rn = _tex_obj(mat, t_rock_n, -960, -240)
    n_md = _tex_obj(mat, t_mead_d, -960, -120)
    n_mn = _tex_obj(mat, t_mead_n, -960, 0)
    n_wp = _world_pos_no_wpo(mat, -960, 120)
    n_cp = LIB.create_material_expression(mat, ue.MaterialExpressionCameraPositionWS, -960, 220)
    n_vn = LIB.create_material_expression(mat, ue.MaterialExpressionVertexNormalWS, -960, 320)
    n_rt = _const3(mat, rock_tint, -960, 420)
    n_mt = _const3(mat, meadow_tint, -960, 520)
    n_st = _const1(mat, slope_thresh, -960, 620)
    n_gw = _const1(mat, grass_weight, -960, 700)
    n_rs = _const1(mat, rock_scale, -960, 780)
    n_ms = _const1(mat, meadow_scale, -960, 860)
    n_vc = LIB.create_material_expression(mat, ue.MaterialExpressionVertexColor, -960, 940)
    n_sp = _mpc_param(mat, mpc, "SeasonPhase", -960, 1040)
    n_sn = _mpc_param(mat, mpc, "SnowCoverage", -960, 1130)
    n_rn_i = _mpc_param(mat, mpc, "RainIntensity", -960, 1220)
    n_rw = _mpc_param(mat, mpc, "RoadWetness", -960, 1310)
    n_pp = _mpc_param(mat, mpc, "PlayerWorldPos", -960, 1400)
    n_wos = _mpc_param(mat, mpc, "WorldOriginShiftM", -960, 1490)

    custom = LIB.create_material_expression(mat, ue.MaterialExpressionCustom, -220, 260)
    custom.set_editor_property("description", "FourSeasonsTerrain")
    custom.set_editor_property("output_type", ue.CustomMaterialOutputType.CMOT_FLOAT3)
    _set_custom_io(
        custom,
        (
            "RockDiff", "RockNor", "MeadowDiff", "MeadowNor",
            "WorldPosCm", "CamPosCm", "VertexNormalWS",
            "RockTint", "MeadowTint", "SlopeThresh", "GrassWeight",
            "RockScale", "MeadowScale", "VertCol",
            "SeasonPhase", "SnowCoverage", "RainIntensity", "RoadWetness", "PlayerPos", "WorldOriginShiftM",
        ),
        (
            ("OutNormal", ue.CustomMaterialOutputType.CMOT_FLOAT3),
            ("OutRoughness", ue.CustomMaterialOutputType.CMOT_FLOAT1),
        ),
    )
    custom.set_editor_property("code", SEASON_TERRAIN_HLSL)

    for src, dst in (
        (n_rd, "RockDiff"), (n_rn, "RockNor"), (n_md, "MeadowDiff"), (n_mn, "MeadowNor"),
        (n_wp, "WorldPosCm"), (n_cp, "CamPosCm"), (n_vn, "VertexNormalWS"),
        (n_rt, "RockTint"), (n_mt, "MeadowTint"), (n_st, "SlopeThresh"), (n_gw, "GrassWeight"),
        (n_rs, "RockScale"), (n_ms, "MeadowScale"), (n_vc, "VertCol"),
        (n_sp, "SeasonPhase"), (n_sn, "SnowCoverage"), (n_rn_i, "RainIntensity"),
        (n_rw, "RoadWetness"), (n_pp, "PlayerPos"), (n_wos, "WorldOriginShiftM"),
    ):
        _connect(src, "", custom, dst, f"{name}:{dst}")

    _connect_prop(custom, "return", MP.MP_BASE_COLOR, f"{name}:Base")
    _connect_prop(custom, "OutNormal", MP.MP_NORMAL, f"{name}:Nor")
    _connect_prop(custom, "OutRoughness", MP.MP_ROUGHNESS, f"{name}:Rough")
    _connect_prop(_const1(mat, 0.0, -220, 520), "", MP.MP_METALLIC, f"{name}:Met")
    if abs(z_offset_cm) > 1e-4:
        # 消除路肩碎石（±7.8..±13.0 m）与山崖/草坡（±12.5..±235 m）在 0.5 m 搭接带上的共面 Z-fighting 闪烁
        _connect_prop(_const3(mat, (0.0, 0.0, float(z_offset_cm)), -220, 620), "", MP.MP_WORLD_POSITION_OFFSET, f"{name}:ZBias")
    LIB.recompile_material(mat)
    ASSETS.save_asset(path, only_if_is_dirty=False)
    return mat


def _build_season_asphalt_mat(mpc):
    mat, path = _create_or_load_material(FS_MAT_DIR, "M_FourSeasons_Asphalt")
    t_diff = ASSETS.load_asset(f"{COAST_ROOT}/Textures/asphalt_diff")
    t_nor = ASSETS.load_asset(f"{COAST_ROOT}/Textures/asphalt_nor")
    t_rgh = ASSETS.load_asset(f"{COAST_ROOT}/Textures/asphalt_rough")
    if not (t_diff and t_nor and t_rgh):
        raise RuntimeError("[FourSeasons] 缺少共享 2K 沥青贴图")

    LIB.delete_all_material_expressions(mat)
    _set(mat, "material_domain", ue.MaterialDomain.MD_SURFACE)
    _set(mat, "shading_model", ue.MaterialShadingModel.MSM_DEFAULT_LIT)

    n_wp = LIB.create_material_expression(mat, ue.MaterialExpressionWorldPosition, -1100, -340)
    n_cp = LIB.create_material_expression(mat, ue.MaterialExpressionCameraPositionWS, -1100, -220)
    n_tm = LIB.create_material_expression(mat, ue.MaterialExpressionTime, -1100, -100)
    n_tc = LIB.create_material_expression(mat, ue.MaterialExpressionTextureCoordinate, -1100, 40)
    _set(n_tc, "u_tiling", 1.8)
    _set(n_tc, "v_tiling", 1.8)

    s_diff = LIB.create_material_expression(mat, ue.MaterialExpressionTextureSample, -840, -180)
    _set(s_diff, "texture", t_diff)
    _set(s_diff, "sampler_type", ue.MaterialSamplerType.SAMPLERTYPE_COLOR)
    _connect(n_tc, "", s_diff, "UVs", "Asp:DiffUV")

    s_nor = LIB.create_material_expression(mat, ue.MaterialExpressionTextureSample, -840, 20)
    _set(s_nor, "texture", t_nor)
    _set(s_nor, "sampler_type", ue.MaterialSamplerType.SAMPLERTYPE_NORMAL)
    _connect(n_tc, "", s_nor, "UVs", "Asp:NorUV")

    s_rgh = LIB.create_material_expression(mat, ue.MaterialExpressionTextureSample, -840, 220)
    _set(s_rgh, "texture", t_rgh)
    _set(s_rgh, "sampler_type", ue.MaterialSamplerType.SAMPLERTYPE_LINEAR_COLOR)
    _connect(n_tc, "", s_rgh, "UVs", "Asp:RghUV")

    n_vc = LIB.create_material_expression(mat, ue.MaterialExpressionVertexColor, -840, -340)
    n_tint = _const3(mat, (0.52, 0.54, 0.58), -840, -440)
    mul_t = LIB.create_material_expression(mat, ue.MaterialExpressionMultiply, -600, -240)
    _connect(s_diff, "RGB", mul_t, "A", "Asp:TintA")
    _connect(n_tint, "", mul_t, "B", "Asp:TintB")
    mul_vc = LIB.create_material_expression(mat, ue.MaterialExpressionMultiply, -440, -240)
    _connect(mul_t, "", mul_vc, "A", "Asp:VCA")
    _connect(n_vc, "", mul_vc, "B", "Asp:VCB")

    p_wet = _mpc_param(mat, mpc, "RoadWetness", -640, 380)
    p_rain = _mpc_param(mat, mpc, "RainIntensity", -640, 470)
    p_snow = _mpc_param(mat, mpc, "SnowCoverage", -640, 560)
    p_flash = _mpc_param(mat, mpc, "LightningFlash", -640, 650)
    p_brk = _mpc_param(mat, mpc, "BrakeGlow", -640, 740)
    p_pos = _mpc_param(mat, mpc, "PlayerWorldPos", -640, 830)
    p_fwd = _mpc_param(mat, mpc, "PlayerForward", -640, 920)
    p_rgt = _mpc_param(mat, mpc, "PlayerRight", -640, 1010)
    p_wos = _mpc_param(mat, mpc, "WorldOriginShiftM", -640, 1100)

    custom = LIB.create_material_expression(mat, ue.MaterialExpressionCustom, -180, 160)
    custom.set_editor_property("description", "FourSeasonsWeatherAsphalt")
    custom.set_editor_property("output_type", ue.CustomMaterialOutputType.CMOT_FLOAT3)
    _set_custom_io(
        custom,
        (
            "DryBase", "DryNormal", "DryRough", "WorldPosCm", "CamPosCm", "TimeSec",
            "Wetness", "RainIntensity", "SnowCoverage", "LightningFlash",
            "BrakeGlow", "PlayerPos", "PlayerFwd", "PlayerRight", "WorldOriginShiftM",
        ),
        (
            ("OutNormal", ue.CustomMaterialOutputType.CMOT_FLOAT3),
            ("OutRoughness", ue.CustomMaterialOutputType.CMOT_FLOAT1),
            ("OutSpecular", ue.CustomMaterialOutputType.CMOT_FLOAT1),
            ("OutEmissive", ue.CustomMaterialOutputType.CMOT_FLOAT3),
        ),
    )
    custom.set_editor_property("code", SEASON_ASPHALT_HLSL)

    for src, pin, dst in (
        (mul_vc, "", "DryBase"), (s_nor, "RGB", "DryNormal"), (s_rgh, "R", "DryRough"),
        (n_wp, "", "WorldPosCm"), (n_cp, "", "CamPosCm"), (n_tm, "", "TimeSec"),
        (p_wet, "", "Wetness"), (p_rain, "", "RainIntensity"), (p_snow, "", "SnowCoverage"),
        (p_flash, "", "LightningFlash"), (p_brk, "", "BrakeGlow"),
        (p_pos, "", "PlayerPos"), (p_fwd, "", "PlayerFwd"), (p_rgt, "", "PlayerRight"),
        (p_wos, "", "WorldOriginShiftM"),
    ):
        _connect(src, pin, custom, dst, f"Asp:{dst}")

    _connect_prop(custom, "return", MP.MP_BASE_COLOR, "Asp:Base")
    _connect_prop(custom, "OutNormal", MP.MP_NORMAL, "Asp:Nor")
    _connect_prop(custom, "OutRoughness", MP.MP_ROUGHNESS, "Asp:Rough")
    _connect_prop(custom, "OutSpecular", MP.MP_SPECULAR, "Asp:Spec")
    _connect_prop(custom, "OutEmissive", MP.MP_EMISSIVE_COLOR, "Asp:Emiss")
    _connect_prop(_const1(mat, 0.0, -180, 440), "", MP.MP_METALLIC, "Asp:Met")
    LIB.recompile_material(mat)
    ASSETS.save_asset(path, only_if_is_dirty=False)
    return mat


def _build_season_ocean_mat(mpc):
    mat, path = _create_or_load_material(FS_MAT_DIR, "M_FourSeasons_Ocean")
    t_wnor = ASSETS.load_asset(f"{COAST_ROOT}/Textures/water_nor")
    if t_wnor is None:
        raise RuntimeError("[FourSeasons] 缺少共享水法线贴图 water_nor")
    LIB.delete_all_material_expressions(mat)
    _set(mat, "material_domain", ue.MaterialDomain.MD_SURFACE)
    _set(mat, "shading_model", ue.MaterialShadingModel.MSM_DEFAULT_LIT)

    n_wn = _tex_obj(mat, t_wnor, -860, -240)
    n_wp = _world_pos_no_wpo(mat, -860, -100)
    n_cp = LIB.create_material_expression(mat, ue.MaterialExpressionCameraPositionWS, -860, 0)
    n_wph = _mpc_param(mat, mpc, "WindPhase", -860, 100)
    n_wos = _mpc_param(mat, mpc, "WorldOriginShiftM", -860, 180)
    n_vc = LIB.create_material_expression(mat, ue.MaterialExpressionVertexColor, -860, 260)
    n_sp = _mpc_param(mat, mpc, "SeasonPhase", -860, 350)
    n_st = _mpc_param(mat, mpc, "StormIntensity", -860, 440)

    custom = LIB.create_material_expression(mat, ue.MaterialExpressionCustom, -220, 120)
    custom.set_editor_property("description", "FourSeasonsOcean")
    custom.set_editor_property("output_type", ue.CustomMaterialOutputType.CMOT_FLOAT3)
    _set_custom_io(
        custom,
        ("WaterNor", "WorldPosCm", "CamPosCm", "WindPhase", "WorldOriginShiftM", "VertCol", "SeasonPhase", "StormIntensity"),
        (
            ("OutNormal", ue.CustomMaterialOutputType.CMOT_FLOAT3),
            ("OutRoughness", ue.CustomMaterialOutputType.CMOT_FLOAT1),
            ("OutSpecular", ue.CustomMaterialOutputType.CMOT_FLOAT1),
            ("OutAO", ue.CustomMaterialOutputType.CMOT_FLOAT1),
        ),
    )
    custom.set_editor_property("code", SEASON_OCEAN_HLSL)
    for src, dst in (
        (n_wn, "WaterNor"), (n_wp, "WorldPosCm"), (n_cp, "CamPosCm"), (n_wph, "WindPhase"),
        (n_wos, "WorldOriginShiftM"), (n_vc, "VertCol"), (n_sp, "SeasonPhase"), (n_st, "StormIntensity"),
    ):
        _connect(src, "", custom, dst, f"Ocean:{dst}")

    _connect_prop(custom, "return", MP.MP_BASE_COLOR, "Ocean:Base")
    _connect_prop(custom, "OutNormal", MP.MP_NORMAL, "Ocean:Nor")
    _connect_prop(custom, "OutRoughness", MP.MP_ROUGHNESS, "Ocean:Rough")
    _connect_prop(custom, "OutSpecular", MP.MP_SPECULAR, "Ocean:Spec")
    _connect_prop(custom, "OutAO", MP.MP_AMBIENT_OCCLUSION, "Ocean:AO")
    _connect_prop(_const1(mat, 0.0, -220, 420), "", MP.MP_METALLIC, "Ocean:Met")
    LIB.recompile_material(mat)
    ASSETS.save_asset(path, only_if_is_dirty=False)
    return mat


def build_four_seasons_material_library(mpc) -> dict[str, Any]:
    mats: dict[str, Any] = {}
    mats["asphalt"] = _build_season_asphalt_mat(mpc)
    mats["ocean"] = _build_season_ocean_mat(mpc)

    # 地形/山体/崖壁/碎石/巨岩（线性色板精确对齐 CoastalDrive -4 EV 写实标准；仅构建关卡实际引用的材质确保 Cook 与预编译 0 缺失）
    mats["cliff"] = _build_season_terrain_mat(
        mpc, "M_FourSeasons_Cliff",
        rock_tint=(0.46, 0.44, 0.40), meadow_tint=(0.068, 0.215, 0.036),
        slope_thresh=0.46, grass_weight=0.92, rock_scale=0.88, meadow_scale=0.88,
    )
    mats["mountain"] = _build_season_terrain_mat(
        mpc, "M_FourSeasons_Mountain",
        rock_tint=(0.50, 0.48, 0.44), meadow_tint=(0.064, 0.188, 0.034),
        slope_thresh=0.44, grass_weight=0.92, rock_scale=0.30, meadow_scale=0.22,
        nanite=True,
    )
    mats["gravel"] = _build_season_terrain_mat(
        mpc, "M_FourSeasons_Gravel",
        rock_tint=(0.48, 0.46, 0.42), meadow_tint=(0.088, 0.195, 0.040),
        slope_thresh=0.88, grass_weight=0.14, rock_scale=1.30, meadow_scale=1.0,
        use_gravel_diff=True,
        z_offset_cm=-4.5,
    )
    mats["rock_nanite"] = _build_season_terrain_mat(
        mpc, "M_FourSeasons_HeroRock",
        rock_tint=(0.46, 0.44, 0.40), meadow_tint=(0.068, 0.190, 0.036),
        slope_thresh=0.72, grass_weight=0.30, rock_scale=1.35, meadow_scale=1.10,
        nanite=True,
    )

    # 三套错峰四季乔木叶（对齐 ExpresswayMorning/RidgeClub 写实 -4 EV 色板；冬色保持深枝松绿、由 SnowCoverage 独立覆雪，杜绝秋天串色发粉！）
    mats["oak_0"] = _build_season_foliage_mat(
        mpc, "M_FourSeasons_OakLeaf0", SEASON_FOLIAGE_HLSL, "FourSeasonsOakBlossomCrimson",
        c_spr=(0.58, 0.18, 0.26),    # 写实漫山粉樱
        c_sum=(0.034, 0.140, 0.020), # 盛夏翡翠浓绿（对齐 ExpresswayMorning）
        c_aut=(0.310, 0.030, 0.006), # 金秋烈焰丹枫红（对齐 RidgeClub）
        c_win=(0.090, 0.048, 0.024), # 寒冬深枝底色（顶冠由 SnowCoverage 独立覆白雪）
    )
    mats["oak_1"] = _build_season_foliage_mat(
        mpc, "M_FourSeasons_OakLeaf1", SEASON_FOLIAGE_HLSL, "FourSeasonsOakBlushGold",
        c_spr=(0.74, 0.42, 0.48),    # 柔和浅樱粉白
        c_sum=(0.054, 0.175, 0.026), # 阳光暖翠绿
        c_aut=(0.420, 0.125, 0.012), # 琥珀暖橙秋叶（对齐 RidgeClub）
        c_win=(0.115, 0.075, 0.034), # 寒冬深暖铜枝底色（顶冠独立覆雪）
    )
    mats["oak_2"] = _build_season_foliage_mat(
        mpc, "M_FourSeasons_OakLeaf2", SEASON_FOLIAGE_HLSL, "FourSeasonsOakSpringBronze",
        c_spr=(0.040, 0.172, 0.024), # 鲜活春芽嫩绿（与樱花自然交织）
        c_sum=(0.024, 0.105, 0.018), # 深邃夏荫松绿
        c_aut=(0.440, 0.245, 0.018), # 灿烂银杏金（对齐 RidgeClub）
        c_win=(0.022, 0.076, 0.058), # 深邃常青雪松（与雪白山坡构成高质感明暗对比）
    )
    # 清理未在 FourSeasons 关卡网格中被引用过的冗余材质，确保 Cook 与着色器预编译清单 0 缺失
    for unused_name in ("M_FourSeasons_PropCypress", "M_FourSeasons_Meadow", "M_FourSeasons_ShrubLeaf"):
        unused_path = f"{FS_MAT_DIR}/{unused_name}"
        if ASSETS.does_asset_exist(unused_path):
            ASSETS.delete_asset(unused_path)
            ue.log(f"[FourSeasons] Removed unreferenced material {unused_path}")
    mats["grass_fescue"] = _build_season_foliage_mat(
        mpc, "M_FourSeasons_GrassFescue", SEASON_GRASS_HLSL, "FourSeasonsGrassFescue",
        c_spr=(0.052, 0.175, 0.026),
        c_sum=(0.034, 0.132, 0.020),
        c_aut=(0.210, 0.125, 0.024),
        c_win=(0.220, 0.265, 0.320),
    )
    mats["grass_rye"] = _build_season_foliage_mat(
        mpc, "M_FourSeasons_GrassRye", SEASON_GRASS_HLSL, "FourSeasonsGrassRye",
        c_spr=(0.042, 0.158, 0.024),
        c_sum=(0.028, 0.120, 0.018),
        c_aut=(0.185, 0.105, 0.022),
        c_win=(0.195, 0.240, 0.295),
    )
    mats["wildflower"] = _build_season_foliage_mat(
        mpc, "M_FourSeasons_Wildflower", SEASON_WILDFLOWER_HLSL, "FourSeasonsWildflower",
        c_spr=(0.9, 0.5, 0.6), c_sum=(0.9, 0.7, 0.1), c_aut=(0.8, 0.4, 0.1), c_win=(0.8, 0.85, 0.9),
        is_wildflower=True,
    )

    # 其余非季节设施材质直接复用 ExpresswayAmber 高质感已升级材质（护栏/标线/树干/路缘/地标墙）
    for key, src_name in (
        ("white", "M_ExpresswayAmber_PaintWhite"),
        ("yellow", "M_ExpresswayAmber_PaintYellow"),
        ("black", "M_ExpresswayAmber_PaintBlack"),
        ("curb", "M_ExpresswayAmber_Curb"),
        ("guardrail", "M_ExpresswayAmber_Guardrail"),
        ("oak_bark", "M_ExpresswayAmber_OakBark"),
        ("shrub_bark", "M_ExpresswayAmber_ShrubBark"),
        ("prop_wall", "M_ExpresswayAmber_PropWall"),
        ("prop_roof", "M_ExpresswayAmber_PropRoof"),
        ("prop_lantern", "M_ExpresswayAmber_PropLantern"),
        ("prop_metal", "M_ExpresswayAmber_PropMetal"),
        ("prop_vc", "M_ExpresswayAmber_PropVertexColor"),
    ):
        loaded = ASSETS.load_asset(f"{SRC_MAP_DIR}/Materials/{src_name}")
        if loaded is not None:
            mats[key] = loaded

    ue.log(f"[FourSeasons] Built {len(mats)} materials in {FS_MAT_DIR}")
    return mats


# ---------------------------------------------------------------------------
# 4. 复制 ExpresswayAmber 瓦片网格与关卡 -> FourSeasons，全面换装四季动态材质
# ---------------------------------------------------------------------------


def _map_old_mat_to_seasons(old_mat, mats: dict[str, Any]):
    if old_mat is None:
        return None
    n = old_mat.get_name()
    if "Asphalt" in n:
        return mats["asphalt"]
    if "Ocean" in n or "Water" in n or "Stream" in n:
        return mats["ocean"]
    if "Meadow" in n and "meadow" in mats:
        return mats["meadow"]
    if "Cliff" in n:
        return mats["cliff"]
    if "Mountain" in n:
        return mats["mountain"]
    if "Gravel" in n:
        return mats["gravel"]
    if "HeroRock" in n:
        return mats["rock_nanite"]
    if "OakLeaf" in n:
        # 按原变体名稳定分散到三套四季乔木（确保樱花/浅樱/春绿、丹枫/银杏金/暖铜自然交织！）
        if "Orange" in n or "OakLeaf0" in n:
            return mats["oak_0"]
        if "Gold" in n or "OakLeaf1" in n:
            return mats["oak_1"]
        return mats["oak_2"]
    if ("ShrubLeaf" in n or "ShrubAltLeaf" in n) and "shrub_leaf" in mats:
        return mats["shrub_leaf"]
    if "PropCypress" in n and "prop_cypress" in mats:
        return mats["prop_cypress"]
    if "GrassFescue" in n:
        return mats["grass_fescue"]
    if "GrassRye" in n:
        return mats["grass_rye"]
    if "Wildflower" in n:
        return mats["wildflower"]
    return None


def _mix64(value: int) -> int:
    value &= (1 << 64) - 1
    value ^= value >> 30
    value = (value * 0xBF58476D1CE4E5B9) & ((1 << 64) - 1)
    value ^= value >> 27
    value = (value * 0x94D049BB133111EB) & ((1 << 64) - 1)
    return (value ^ (value >> 31)) & ((1 << 64) - 1)


def _tile_tag_for_cell(cell_index: int, seed: int = 53) -> str:
    bits = _mix64(int(seed) ^ _mix64(int(cell_index)))
    side = "L" if (bits & 1) else "R"
    hill = "D" if (bits & 2) else "U"
    return f"EndlessTile_Amber_{side}{hill}"


def duplicate_and_rebind_level(mats: dict[str, Any]) -> dict[str, Any]:
    # 1) 独立复制 12 块瓦片静态网格到 /Game/Maps/FourSeasons/Meshes/ 并替换其材质槽
    mesh_remap: dict[str, Any] = {}
    for variant in ("LU", "LD", "RU", "RD"):
        for part in ("Road", "Terrain", "Props"):
            src_path = f"{SRC_MAP_DIR}/Meshes/AmberTile_{variant}_{part}"
            dst_path = f"{FS_MESH_DIR}/SeasonsTile_{variant}_{part}"
            if not ASSETS.does_asset_exist(src_path):
                raise FileNotFoundError(f"[FourSeasons] 缺少源瓦片网格: {src_path}")
            if ASSETS.does_asset_exist(dst_path):
                ASSETS.delete_asset(dst_path)
            if not ASSETS.duplicate_asset(src_path, dst_path):
                raise RuntimeError(f"[FourSeasons] 复制瓦片网格失败: {src_path} -> {dst_path}")
            mesh = ASSETS.load_asset(dst_path)
            sm_mats = list(mesh.get_editor_property("static_materials"))
            replaced = 0
            for idx, sm in enumerate(sm_mats):
                old_m = sm.get_editor_property("material_interface")
                new_m = _map_old_mat_to_seasons(old_m, mats)
                if new_m is not None:
                    mesh.set_material(idx, new_m)
                    replaced += 1
            ASSETS.save_asset(dst_path, only_if_is_dirty=False)
            mesh_remap[f"AmberTile_{variant}_{part}"] = mesh
            ue.log(f"  [SeasonsMesh] {dst_path} (rebound {replaced}/{len(sm_mats)} slots)")

    # 2) 使用官方 LevelEditorSubsystem.new_level_from_template 从 ExpresswayAmber 克隆关卡，
    # 避免 duplicate_asset 对 UWorld 留下 RF_Standalone 触发 World Memory Leak 断言。
    if ASSETS.does_asset_exist(FS_MAP_PATH):
        if not LEVELS.load_level(FS_MAP_PATH):
            raise RuntimeError(f"[FourSeasons] 无法打开已有目标关卡: {FS_MAP_PATH}")
    else:
        if not LEVELS.new_level_from_template(FS_MAP_PATH, SRC_MAP_PATH):
            raise RuntimeError(f"[FourSeasons] 无法从模板创建关卡: {SRC_MAP_PATH} -> {FS_MAP_PATH}")

    swapped_meshes = 0
    swapped_overrides = 0
    oak_cycle = 0
    pools: dict[str, list[Any]] = {}

    for act in list(ACTORS.get_all_level_actors()):
        if act is None:
            continue
        for tag in ("EndlessTile_Amber_LU", "EndlessTile_Amber_LD", "EndlessTile_Amber_RU", "EndlessTile_Amber_RD"):
            if act.actor_has_tag(tag):
                pools.setdefault(tag, []).append(act)

        # StaticMeshActor：替换为独立的 FourSeasons 瓦片网格，并检查材质覆写
        if isinstance(act, ue.StaticMeshActor):
            comp = act.static_mesh_component
            if comp is not None:
                sm = comp.static_mesh
                if sm is not None and sm.get_name() in mesh_remap:
                    comp.set_static_mesh(mesh_remap[sm.get_name()])
                    swapped_meshes += 1
                num_m = comp.get_num_materials()
                for idx in range(num_m):
                    old_m = comp.get_material(idx)
                    new_m = _map_old_mat_to_seasons(old_m, mats)
                    if new_m is not None:
                        comp.set_material(idx, new_m)
                        swapped_overrides += 1

        # HISM（树冠/灌木/草甸/野花/巨岩/远山）
        hism_comps = act.get_components_by_class(ue.HierarchicalInstancedStaticMeshComponent)
        for hcomp in hism_comps:
            sm = hcomp.static_mesh
            is_oak = sm is not None and "Oak" in sm.get_name()
            num_m = hcomp.get_num_materials()
            for idx in range(num_m):
                old_m = hcomp.get_material(idx)
                if is_oak and old_m is not None and "OakLeaf" in old_m.get_name():
                    # 让不同乔木桶均衡分配 3 套四季主色（春樱粉 / 浅樱白 / 嫩绿；秋红 / 金 / 铜）
                    target = (mats["oak_0"], mats["oak_1"], mats["oak_2"])[(oak_cycle + idx) % 3]
                    hcomp.set_material(idx, target)
                    swapped_overrides += 1
                else:
                    new_m = _map_old_mat_to_seasons(old_m, mats)
                    if new_m is not None:
                        hcomp.set_material(idx, new_m)
                        swapped_overrides += 1
            if is_oak:
                oak_cycle += 1

        # 初始光照设定为明媚春晨（运行时由 CareerBridgeGameMode 实时平滑接管）
        if isinstance(act, ue.DirectionalLight):
            act.set_actor_rotation(ue.Rotator(pitch=-35.0, yaw=-124.0, roll=0.0), False)
            sc = act.get_component_by_class(ue.DirectionalLightComponent)
            if sc is not None:
                sc.set_mobility(ue.ComponentMobility.MOVABLE)
                _set(sc, "intensity", 4300.0)
                _set(sc, "use_temperature", True)
                _set(sc, "temperature", 5950.0)
                _set(sc, "light_color", ue.Color(255, 250, 244, 255))
        elif isinstance(act, ue.SkyLight):
            slc = act.get_component_by_class(ue.SkyLightComponent)
            if slc is not None:
                slc.set_mobility(ue.ComponentMobility.MOVABLE)
                _set(slc, "intensity", 3.10)
                _set(slc, "light_color", ue.Color(235, 244, 255, 255))
                _set(slc, "lower_hemisphere_is_black", False)
                _set(slc, "lower_hemisphere_color", ue.LinearColor(0.14, 0.15, 0.16, 1.0))
        elif isinstance(act, ue.ExponentialHeightFog):
            fc = act.get_component_by_class(ue.ExponentialHeightFogComponent)
            if fc is not None:
                _set(fc, "fog_density", 0.012)
                _set(fc, "fog_max_opacity", 0.36)
                _set(fc, "start_distance", 16000.0)
                _set(fc, "fog_inscattering_luminance", ue.LinearColor(0.48, 0.68, 0.90, 1.0))
                _set(fc, "directional_inscattering_luminance", ue.LinearColor(0.98, 0.82, 0.62, 1.0))
        elif isinstance(act, ue.VolumetricCloud):
            vc = act.get_component_by_class(ue.VolumetricCloudComponent)
            if vc is not None:
                _set(vc, "layer_bottom_altitude", 2.4)
                _set(vc, "layer_height", 1.15)
                _set(vc, "tracing_max_distance", 30.0)
                _set(vc, "view_sample_count_scale", 0.36)

    # 按 seed=53 排列初始槽位 -1, 0, +1, +2（确保编辑器预览与首帧开场即对准 seed=53）
    advance_cm = 989.958564072 * 100.0
    for arr in pools.values():
        arr.sort(key=lambda a: a.get_name())
    used: dict[str, int] = {t: 0 for t in pools}
    for slot in (-1, 0, 1, 2):
        tag = _tile_tag_for_cell(slot, seed=53)
        if tag in pools and used[tag] < len(pools[tag]):
            root = pools[tag][used[tag]]
            used[tag] += 1
            root.set_actor_location(ue.Vector(slot * advance_cm, 0.0, 0.0), False, True)
            root.set_actor_hidden_in_game(False)
            for ch in root.get_attached_actors(True, True):
                ch.set_actor_hidden_in_game(False)
    for tag, arr in pools.items():
        for idx in range(used[tag], len(arr)):
            root = arr[idx]
            root.set_actor_location(ue.Vector(0.0, 0.0, -50000.0), False, True)
            root.set_actor_hidden_in_game(True)
            for ch in root.get_attached_actors(True, True):
                ch.set_actor_hidden_in_game(True)

    ASSETS.save_directory(FS_ROOT)
    if not LEVELS.save_current_level():
        raise RuntimeError(f"[FourSeasons] 保存关卡失败: {FS_MAP_PATH}")

    summary = {
        "map": FS_MAP_PATH,
        "swapped_meshes": swapped_meshes,
        "swapped_overrides": swapped_overrides,
        "tile_pools": {k: len(v) for k, v in pools.items()},
    }
    ue.log(f"[FourSeasons] Saved level summary: {summary}")
    return summary


# ---------------------------------------------------------------------------
# 5. 更新着色器预编译清单 shader_prewarm_manifest.json
# ---------------------------------------------------------------------------


def refresh_shader_prewarm_manifest() -> None:
    """保留既有有效 .AssetName 清单并增量追加 FourSeasons 实际使用的材质与 FX 网格。"""
    existing: list[str] = []
    excluded = {"M_FourSeasons_PropCypress", "M_FourSeasons_Meadow", "M_FourSeasons_ShrubLeaf"}
    if MANIFEST_OUT.is_file():
        try:
            data = json.loads(MANIFEST_OUT.read_text(encoding="utf-8"))
            existing = [
                p for p in data.get("assets", [])
                if isinstance(p, str)
                and "." in p.rsplit("/", 1)[-1]
                and not any(ex in p for ex in excluded)
            ]
        except (OSError, ValueError):
            existing = []
    seen = set(existing)
    for sub in ("Materials", "FX"):
        for raw in sorted(ASSETS.list_assets(f"{FS_ROOT}/{sub}", recursive=False, include_folder=False)):
            clean = str(raw).split(".")[0]
            name = clean.rsplit("/", 1)[-1]
            if name in excluded:
                continue
            obj_path = f"{clean}.{name}"
            if obj_path not in seen:
                existing.append(obj_path)
                seen.add(obj_path)
    MANIFEST_OUT.parent.mkdir(parents=True, exist_ok=True)
    MANIFEST_OUT.write_text(
        json.dumps({"schema_version": 1, "assets": existing}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    ue.log(f"[FourSeasons] Updated {MANIFEST_OUT} ({len(existing)} assets)")


def patch_endless_gravel_z_offset() -> None:
    """为 ExpresswayAmber / ExpresswayMorning 无限高速路肩碎石材质补齐 -4.5 cm Z 偏移，根治 0.5 m 共面搭接带闪烁。"""
    for mat_path in (
        "/Game/Maps/ExpresswayAmber/Materials/M_ExpresswayAmber_Gravel",
        "/Game/Maps/ExpresswayMorning/Materials/M_ExpresswayMorning_Gravel",
    ):
        if not ASSETS.does_asset_exist(mat_path):
            continue
        mat = ASSETS.load_asset(mat_path)
        if mat is None:
            continue
        existing = LIB.get_material_property_input_node(mat, MP.MP_WORLD_POSITION_OFFSET)
        if existing is not None:
            ue.log(f"[FourSeasons] Gravel Z-bias already present on {mat_path}")
            continue
        # 将材质中已有的 WorldPosition 节点切换为排除 WPO，防止 -4.5 cm 下沉改变三向贴图坐标
        enum_cls = getattr(ue, "WorldPositionIncludedOffsets", None)
        if enum_cls is not None and hasattr(enum_cls, "WPT_EXCLUDE_ALL_SHADER_OFFSETS"):
            for idx in range(12):
                wp = ue.find_object(mat, f"MaterialExpressionWorldPosition_{idx}")
                if wp is not None:
                    wp.set_editor_property("world_position_shader_offset", enum_cls.WPT_EXCLUDE_ALL_SHADER_OFFSETS)
        bias = _const3(mat, (0.0, 0.0, -4.5), -220, 620)
        _connect_prop(bias, "", MP.MP_WORLD_POSITION_OFFSET, f"Patch:{mat_path}:ZBias")
        LIB.recompile_material(mat)
        ASSETS.save_asset(mat_path, only_if_is_dirty=False)
        ue.log(f"[FourSeasons] Patched -4.5 cm gravel Z-bias on {mat_path}")


def main() -> None:
    mpc = extend_mpc()
    upgrade_post_process_for_weather(mpc)
    build_fx_assets(mpc)
    mats = build_four_seasons_material_library(mpc)
    patch_endless_gravel_z_offset()
    duplicate_and_rebind_level(mats)
    refresh_shader_prewarm_manifest()
    ue.log("[FourSeasons] ALL DONE!")


if __name__ == "__main__":
    main()
