"""在 Unreal Engine 5.8 Editor 中一键构建全局动态天时扩展与两大全新旗舰世界：
  1. 增量扩展全局 /Game/CoastSprint/Materials/MPC_CoastalAtmosphere（追加 NightFactor / UrbanEmissiveBoost，保留旧 GUID）；
  2. 生成旗舰图 #2 `/Game/Maps/MountainTouge/MountainTouge`（云岭盘山绝壁：4.14 km 陡坡超高、明洞、五连发卡弯、云海与四季高山林）；
  3. 生成旗舰图 #3 `/Game/Maps/MetroInterchange/MetroInterchange`（繁华都会立交：5.90 km 立体三车道、正交双层立交、隧道、斜拉大桥、摩天楼群与雨夜霓虹）；
  4. 导出配套样条 CSV（MountainTouge.csv / MetroInterchange.csv）并刷新 shader_prewarm_manifest.json。

运行方式：
  <UE5_ROOT>/Engine/Binaries/Win64/UnrealEditor-Cmd.exe ^
    "<REPO>/ue5/CoastalCareerUE.uproject" ^
    -ExecutePythonScript="<REPO>/ue5/Tools/build_flagship_worlds.py" ^
    -unattended -nop4 -nosplash -NullRHI
"""

from __future__ import annotations

import csv
import json
import math
import random
import sys
import tempfile
from pathlib import Path
from typing import Any

import unreal as ue

PROJECT_DIR = Path(ue.Paths.convert_relative_path_to_full(ue.Paths.project_dir()))
REPO_ROOT = PROJECT_DIR.parent
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from flagship_roads import FlagshipRoadData, build_metro_interchange_road, build_mountain_touge_road

ASSETS = ue.get_editor_subsystem(ue.EditorAssetSubsystem)
ACTORS = ue.get_editor_subsystem(ue.EditorActorSubsystem)
LEVELS = ue.get_editor_subsystem(ue.LevelEditorSubsystem)
ASSET_TOOLS = ue.AssetToolsHelpers.get_asset_tools()
LIB = ue.MaterialEditingLibrary
MP = ue.MaterialProperty

COAST_ROOT = "/Game/CoastSprint"
MPC_PATH = f"{COAST_ROOT}/Materials/MPC_CoastalAtmosphere"
FS_ROOT = "/Game/Maps/FourSeasons"
FS_MAT_DIR = f"{FS_ROOT}/Materials"
FS_PP_MAT_PATH = f"{FS_MAT_DIR}/M_PP_FourSeasons"

TOUGE_ROOT = "/Game/Maps/MountainTouge"
METRO_ROOT = "/Game/Maps/MetroInterchange"
SOURCE_TEX_DIR = PROJECT_DIR / "Content" / "Maps" / "FlagshipShared" / "SourceTextures"
SHARED_TEX_DIR = "/Game/Maps/FlagshipShared/Textures"
SPLINES_DIR = PROJECT_DIR / "Content" / "Data" / "splines"
MANIFEST_OUT = PROJECT_DIR / "Content" / "Data" / "shader_prewarm_manifest.json"


# ---------------------------------------------------------------------------
# 通用 UE5 材质与 OBJ 网格工具（严格对齐 CareerBridgeGameMode::CdToUeLocation）
# ---------------------------------------------------------------------------


def cd_to_ue(x_m: float, y_m: float, z_m: float) -> tuple[float, float, float]:
    """物理坐标 (x_m, y_m, z_m) -> UE5 世界厘米坐标 (X=y*100, Y=x*100, Z=z*100)。"""
    return (y_m * 100.0, x_m * 100.0, z_m * 100.0)


def road_frame_ue(pt) -> tuple[tuple[float, float, float], tuple[float, float, float], tuple[float, float, float], tuple[float, float, float]]:
    """返回单个旗舰样条点在 UE5 厘米空间中的 (Center, Forward, Right, Up) 正交标架（含坡度与弯道超高）。"""
    h = math.radians(pt.heading)
    g = math.radians(pt.grade)
    b = math.radians(pt.bank_deg)
    sh, ch = math.sin(h), math.cos(h)
    sg, cg = math.sin(g), math.cos(g)
    sb, cb = math.sin(b), math.cos(b)

    # 物理系基向量 (x_cd, y_cd, z_cd)
    t_cd = (-sh * cg, ch * cg, sg)
    n0_cd = (sh * sg, -ch * sg, cg)
    r_cd = (ch * cb + n0_cd[0] * sb, sh * cb + n0_cd[1] * sb, n0_cd[2] * sb)
    n_cd = (-ch * sb + n0_cd[0] * cb, -sh * sb + n0_cd[1] * cb, n0_cd[2] * cb)

    # 转 UE5 坐标系：(X=y_cd, Y=x_cd, Z=z_cd)
    ctr = (pt.y * 100.0, pt.x * 100.0, pt.z * 100.0)
    fwd = (t_cd[1], t_cd[0], t_cd[2])
    right = (r_cd[1], r_cd[0], r_cd[2])
    up = (n_cd[1], n_cd[0], n_cd[2])
    return ctr, fwd, right, up


def _v_add(a, b):
    return (a[0] + b[0], a[1] + b[1], a[2] + b[2])


def _v_sub(a, b):
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def _v_scale(a, s: float):
    return (a[0] * s, a[1] * s, a[2] * s)


def _v_cross(a, b):
    return (
        a[1] * b[2] - a[2] * b[1],
        a[2] * b[0] - a[0] * b[2],
        a[0] * b[1] - a[1] * b[0],
    )


def _v_norm(a):
    ln = math.sqrt(a[0] * a[0] + a[1] * a[1] + a[2] * a[2])
    return (a[0] / ln, a[1] / ln, a[2] / ln) if ln > 1e-8 else (0.0, 0.0, 1.0)


class UeObjBuilder:
    """面向 UE5 的轻量纯 Python 多材质槽 OBJ 构建器（写出前预取反 Y 并反转绕序，1:1 对齐 UE5 左手系）。"""

    def __init__(self) -> None:
        self.verts: list[tuple[float, float, float]] = []
        self.uvs: list[tuple[float, float]] = []
        self.norms: list[tuple[float, float, float]] = []
        self.groups: dict[str, list[tuple[tuple[int, int, int], tuple[int, int, int], tuple[int, int, int]]]] = {}

    def add_tri(self, mat: str, p0, p1, p2, uv0=(0.0, 0.0), uv1=(1.0, 0.0), uv2=(0.0, 1.0), n0=None, n1=None, n2=None) -> None:
        g = _v_cross(_v_sub(p1, p0), _v_sub(p2, p0))
        if n0 is None or n1 is None or n2 is None:
            fn = _v_norm(g)
            n0 = fn if n0 is None else n0
            n1 = fn if n1 is None else n1
            n2 = fn if n2 is None else n2
        else:
            # 强制使几何绕序与目标外法线一致（经 write() 预取反 Y + 反转绕序后在 UE5 左手系 100% 朝外！）
            dot = g[0] * n0[0] + g[1] * n0[1] + g[2] * n0[2]
            if dot < 0.0:
                p1, p2 = p2, p1
                uv1, uv2 = uv2, uv1
                n1, n2 = n2, n1
        self.verts.extend((p0, p1, p2))
        v2 = len(self.verts)
        v0, v1 = v2 - 2, v2 - 1
        self.uvs.extend((uv0, uv1, uv2))
        t2 = len(self.uvs)
        t0, t1 = t2 - 2, t2 - 1
        self.norms.extend((n0, n1, n2))
        k2 = len(self.norms)
        k0, k1 = k2 - 2, k2 - 1
        self.groups.setdefault(mat, []).append(((v0, t0, k0), (v1, t1, k1), (v2, t2, k2)))

    def add_quad(self, mat: str, p0, p1, p2, p3, uv0=(0.0, 0.0), uv1=(1.0, 0.0), uv2=(1.0, 1.0), uv3=(0.0, 1.0), n0=None, n1=None, n2=None, n3=None) -> None:
        self.add_tri(mat, p0, p1, p2, uv0, uv1, uv2, n0, n1, n2)
        self.add_tri(mat, p0, p2, p3, uv0, uv2, uv3, n0, n2, n3)

    def add_box_oriented(self, mat: str, center, fwd, right, up, len_f: float, len_r: float, len_u: float, uv_tile_cm: float = 400.0) -> None:
        """沿自定义正交标架 (fwd, right, up) 添加 6 面封闭盒体（单位 cm）。"""
        hf, hr, hu = len_f * 0.5, len_r * 0.5, len_u * 0.5
        def pt(sf, sr, su):
            return _v_add(center, _v_add(_v_scale(fwd, sf * hf), _v_add(_v_scale(right, sr * hr), _v_scale(up, su * hu))))

        p = [
            pt(-1, -1, -1), pt(1, -1, -1), pt(1, 1, -1), pt(-1, 1, -1),
            pt(-1, -1,  1), pt(1, -1,  1), pt(1, 1,  1), pt(-1, 1,  1),
        ]
        uf = max(1.0, len_f / uv_tile_cm)
        ur = max(1.0, len_r / uv_tile_cm)
        uu = max(1.0, len_u / uv_tile_cm)
        # 6 个朝外法线面（UE5 左手系中，预取反 Y + 反转绕序后的外法线与 cross(p1-p0, p2-p0) 一致）
        nf = _v_scale(fwd, -1.0)
        nr = _v_scale(right, -1.0)
        nu = _v_scale(up, -1.0)
        faces = (
            (p[4], p[7], p[6], p[5], up, (0, 0), (ur, 0), (ur, uf), (0, uf)),     # +U 顶面
            (p[0], p[1], p[2], p[3], nu, (0, 0), (uf, 0), (uf, ur), (0, ur)),     # -U 底面
            (p[1], p[5], p[6], p[2], fwd, (0, 0), (0, uu), (ur, uu), (ur, 0)),    # +F 前面
            (p[0], p[3], p[7], p[4], nf, (0, 0), (ur, 0), (ur, uu), (0, uu)),     # -F 后面
            (p[2], p[6], p[7], p[3], right, (0, 0), (0, uu), (uf, uu), (uf, 0)),  # +R 右面
            (p[0], p[4], p[5], p[1], nr, (0, 0), (0, uu), (uf, uu), (uf, 0)),     # -R 左面
        )
        for a, b, c, d, n, uv0, uv1, uv2, uv3 in faces:
            self.add_quad(mat, a, b, c, d, uv0, uv1, uv2, uv3, n, n, n, n)

    def add_sign_quad(
        self,
        mat: str,
        center,
        normal,
        up,
        width_cm: float,
        height_cm: float,
        uv_rect: tuple[float, float, float, float] = (0.0, 0.0, 1.0, 1.0),
    ) -> None:
        """添加单面 1:1 UV 精确朝向招牌/指示牌面片（UE5 左手系中保证中英文正立且从左至右可读）。"""
        n = _v_norm(normal)
        u_right = _v_norm(_v_cross(n, up))
        u_up = _v_norm(_v_cross(u_right, n))
        if u_up[0] * up[0] + u_up[1] * up[1] + u_up[2] * up[2] < 0.0:
            u_up = _v_scale(u_up, -1.0)
        hw, hh = width_cm * 0.5, height_cm * 0.5
        p_bl = _v_add(center, _v_add(_v_scale(u_right, -hw), _v_scale(u_up, -hh)))
        p_br = _v_add(center, _v_add(_v_scale(u_right, +hw), _v_scale(u_up, -hh)))
        p_tr = _v_add(center, _v_add(_v_scale(u_right, +hw), _v_scale(u_up, +hh)))
        p_tl = _v_add(center, _v_add(_v_scale(u_right, -hw), _v_scale(u_up, +hh)))
        u0, v0, u1, v1 = uv_rect
        self.add_quad(mat, p_bl, p_br, p_tr, p_tl, (u0, v0), (u1, v0), (u1, v1), (u0, v1), n, n, n, n)

    def add_cylinder_prism(
        self,
        mat: str,
        p0,
        p1,
        r0: float,
        r1: float,
        sides: int = 8,
        uv_v_scale: float = 0.004,
    ) -> None:
        """添加平滑法线渐变圆柱/棱柱（用于弧形路灯杆、桁架杆件、斜拉索、桥塔立柱与屋顶天线塔）。"""
        axis = _v_sub(p1, p0)
        length = math.sqrt(axis[0] ** 2 + axis[1] ** 2 + axis[2] ** 2)
        if length < 1.0:
            return
        d = _v_scale(axis, 1.0 / length)
        ref = (0.0, 0.0, 1.0) if abs(d[2]) < 0.92 else (1.0, 0.0, 0.0)
        b1 = _v_norm(_v_cross(d, ref))
        b2 = _v_norm(_v_cross(d, b1))
        ring0 = []
        ring1 = []
        norms = []
        for k in range(sides):
            ang = 2.0 * math.pi * k / sides
            ca, sa = math.cos(ang), math.sin(ang)
            rn = _v_add(_v_scale(b1, ca), _v_scale(b2, sa))
            norms.append(rn)
            ring0.append(_v_add(p0, _v_scale(rn, r0)))
            ring1.append(_v_add(p1, _v_scale(rn, r1)))
        v_top = length * uv_v_scale
        for k in range(sides):
            kn = (k + 1) % sides
            u0 = k / sides
            u1 = (k + 1) / sides
            self.add_quad(
                mat,
                ring0[k], ring0[kn], ring1[kn], ring1[k],
                (u0, 0.0), (u1, 0.0), (u1, v_top), (u0, v_top),
                norms[k], norms[kn], norms[kn], norms[k],
            )

    def add_curved_streetlamp(self, base, fwd, right, up, inward_sign: float, cone_builder: "UeObjBuilder | None" = None) -> None:
        """添加东京首都高风格 8 棱渐细弧形鹅颈路灯（带基座法兰、4 段平滑弯臂、立体 LED 发光灯罩与柔和空气散射光锥）。"""
        in_dir = _v_scale(right, inward_sign)
        # 法兰基座 + 主柱
        p_foot = _v_add(base, _v_scale(up, 28.0))
        self.add_cylinder_prism("steel", base, p_foot, 22.0, 18.0, sides=8)
        p_neck = _v_add(base, _v_scale(up, 760.0))
        self.add_cylinder_prism("steel", p_foot, p_neck, 14.5, 9.5, sides=8)
        # 4 段平滑鹅颈弧臂（平滑向车道内侧伸出 265 cm 并抬升至 915 cm）
        arc_pts = [
            p_neck,
            _v_add(_v_add(base, _v_scale(in_dir, 42.0)), _v_scale(up, 845.0)),
            _v_add(_v_add(base, _v_scale(in_dir, 118.0)), _v_scale(up, 902.0)),
            _v_add(_v_add(base, _v_scale(in_dir, 205.0)), _v_scale(up, 922.0)),
            _v_add(_v_add(base, _v_scale(in_dir, 278.0)), _v_scale(up, 916.0)),
        ]
        radii = (9.5, 8.2, 7.2, 6.4, 5.8)
        for k in range(len(arc_pts) - 1):
            self.add_cylinder_prism("steel", arc_pts[k], arc_pts[k + 1], radii[k], radii[k + 1], sides=8)
        # 流线型铝壳 LED 灯头 + 立体下凸发光灯罩（平视与仰视均清晰可见灯头点亮！）
        head_ctr = _v_add(arc_pts[-1], _v_scale(in_dir, 36.0))
        self.add_box_oriented("steel", head_ctr, fwd, in_dir, up, 50.0, 116.0, 14.0)
        lens_ctr = _v_add(head_ctr, _v_scale(up, -10.5))
        self.add_box_oriented("lightstrip", lens_ctr, fwd, in_dir, up, 42.0, 102.0, 10.0)
        # 柔和 Fresnel 体积空气散射光锥（从灯头向下自然散落，彻底告别“只有地板发亮”）
        if cone_builder is not None:
            cone_top = _v_add(lens_ctr, _v_scale(up, -6.0))
            cone_bot = _v_add(_v_add(cone_top, _v_scale(up, -740.0)), _v_scale(in_dir, 145.0))
            cone_builder.add_cylinder_prism("lamp_cone", cone_top, cone_bot, 46.0, 360.0, sides=10, uv_v_scale=1.0 / 740.0)

    def add_truss_gantry(self, center, fwd, right, up, half_span: float) -> None:
        """添加首都高风格开放式 X 形钢桁架高速龙门架 + 1:1 2K 中英双语反光指示牌。"""
        col_x = half_span + 95.0
        h_lo, h_hi = 685.0, 825.0
        for side in (-1.0, 1.0):
            base = _v_add(center, _v_scale(right, side * col_x))
            # 混凝土防撞基座 + 双圆柱门腿
            self.add_box_oriented("concrete", _v_add(base, _v_scale(up, 45.0)), fwd, right, up, 110.0, 85.0, 90.0)
            for df in (-34.0, 34.0):
                p0 = _v_add(_v_add(base, _v_scale(fwd, df)), _v_scale(up, 85.0))
                p1 = _v_add(_v_add(base, _v_scale(fwd, df)), _v_scale(up, h_hi + 20.0))
                self.add_cylinder_prism("steel", p0, p1, 16.0, 14.0, sides=8)
            for hz in (260.0, 460.0, 660.0):
                a = _v_add(_v_add(base, _v_scale(fwd, -34.0)), _v_scale(up, hz))
                b = _v_add(_v_add(base, _v_scale(fwd, +34.0)), _v_scale(up, hz))
                self.add_cylinder_prism("steel", a, b, 7.5, 7.5, sides=6)
        # 四根主水平桁架弦杆（前/后 × 上/下）
        for df in (-34.0, 34.0):
            for hz in (h_lo, h_hi):
                pL = _v_add(_v_add(center, _v_scale(right, -col_x)), _v_add(_v_scale(fwd, df), _v_scale(up, hz)))
                pR = _v_add(_v_add(center, _v_scale(right, +col_x)), _v_add(_v_scale(fwd, df), _v_scale(up, hz)))
                self.add_cylinder_prism("steel", pL, pR, 11.0, 11.0, sides=8)
        # X 形斜腹杆与竖腹杆（清晰展现工程钢桁架剪影）
        bays = 8
        for k in range(bays):
            x0 = -col_x + (2.0 * col_x) * (k / bays)
            x1 = -col_x + (2.0 * col_x) * ((k + 1) / bays)
            for df in (-34.0, 34.0):
                bl = _v_add(_v_add(center, _v_scale(right, x0)), _v_add(_v_scale(fwd, df), _v_scale(up, h_lo)))
                tl = _v_add(_v_add(center, _v_scale(right, x0)), _v_add(_v_scale(fwd, df), _v_scale(up, h_hi)))
                br = _v_add(_v_add(center, _v_scale(right, x1)), _v_add(_v_scale(fwd, df), _v_scale(up, h_lo)))
                tr = _v_add(_v_add(center, _v_scale(right, x1)), _v_add(_v_scale(fwd, df), _v_scale(up, h_hi)))
                if k > 0:
                    self.add_cylinder_prism("steel", bl, tl, 6.0, 6.0, sides=6)
                self.add_cylinder_prism("steel", bl, tr, 5.5, 5.5, sides=6)
                self.add_cylinder_prism("steel", tl, br, 5.5, 5.5, sides=6)
        # 钢制背板边框 + 朝向驶来车流（-fwd）的 1:1 高清 2K 首都高双语龙门指路牌
        sign_w, sign_h = 980.0, 290.0
        sign_ctr = _v_add(_v_add(center, _v_scale(fwd, -48.0)), _v_scale(up, 745.0))
        self.add_box_oriented("steel", sign_ctr, fwd, right, up, 18.0, sign_w + 26.0, sign_h + 24.0)
        face_ctr = _v_add(sign_ctr, _v_scale(fwd, -11.0))
        self.add_sign_quad("roadsign", face_ctr, _v_scale(fwd, -1.0), up, sign_w, sign_h, (0.0, 0.0, 1.0, 1.0))

    def write(self, path: Path) -> list[str]:
        path.parent.mkdir(parents=True, exist_ok=True)
        mtl_name = path.stem + ".mtl"
        lines = [f"mtllib {mtl_name}\n"]
        # 预取反 Y 并反转绕序，使 UE5 OBJ 导入器（convert_scene=False）实现 1:1 厘米精确对齐
        for x, y, z in self.verts:
            lines.append(f"v {x:.2f} {-y:.2f} {z:.2f}\n")
        for u, v in self.uvs:
            lines.append(f"vt {u:.4f} {v:.4f}\n")
        for nx, ny, nz in self.norms:
            lines.append(f"vn {nx:.4f} {-ny:.4f} {nz:.4f}\n")
        slots = list(self.groups.keys())
        for mat in slots:
            lines.append(f"g {mat}\n")
            lines.append(f"usemtl {mat}\n")
            for (v0, t0, k0), (v1, t1, k1), (v2, t2, k2) in self.groups[mat]:
                lines.append(f"f {v0}/{t0}/{k0} {v2}/{t2}/{k2} {v1}/{t1}/{k1}\n")
        path.write_text("".join(lines), encoding="utf-8")
        mtl_lines = [f"newmtl {mat}\nKd 0.5 0.5 0.5\n\n" for mat in slots]
        path.with_suffix(".mtl").write_text("".join(mtl_lines), encoding="utf-8")
        return slots


def _set(obj, prop: str, val) -> None:
    obj.set_editor_property(prop, val)


def _connect(src, src_pin: str, dst, dst_pin: str, ctx: str) -> None:
    if not LIB.connect_material_expressions(src, src_pin, dst, dst_pin):
        raise RuntimeError(f"[Flagship] 连线失败 ({ctx})")


def _connect_prop(src, pin: str, prop, ctx: str) -> None:
    ok = LIB.connect_material_property(src, pin, prop)
    if not ok and pin == "return":
        ok = LIB.connect_material_property(src, "", prop)
    if not ok:
        raise RuntimeError(f"[Flagship] 主输出连线失败 ({ctx})")


def _const1(mat, val: float, x: int, y: int):
    c = LIB.create_material_expression(mat, ue.MaterialExpressionConstant, x, y)
    c.set_editor_property("r", float(val))
    return c


def _tex_obj(mat, tex, x: int, y: int):
    n = LIB.create_material_expression(mat, ue.MaterialExpressionTextureObject, x, y)
    n.set_editor_property("texture", tex)
    return n


def _mpc_param(mat, mpc, name: str, x: int, y: int):
    n = LIB.create_material_expression(mat, ue.MaterialExpressionCollectionParameter, x, y)
    n.set_editor_property("collection", mpc)
    n.set_editor_property("parameter_name", name)
    return n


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
    return mat, path


def _build_hlsl_material(
    folder: str,
    name: str,
    mpc,
    hlsl: str,
    *,
    mpc_inputs: tuple[str, ...] = ("RainIntensity", "SnowCoverage", "NightFactor", "StormIntensity", "RoadWetness"),
    tex_inputs: tuple[tuple[str, Any, Any, tuple[float, float]], ...] = (),
    use_uv: bool = True,
    use_wp: bool = True,
    use_wn: bool = True,
    use_time: bool = False,
    use_cam_vec: bool = False,
    metallic: float = 0.0,
    two_sided: bool = False,
    blend_mode=None,
    shading_model=None,
    unlit: bool = False,
    has_emissive: bool = False,
    has_metallic_out: bool = False,
    has_opacity_out: bool = False,
    has_normal_out: bool = False,
):
    mat, path = _create_or_load_material(folder, name)
    LIB.delete_all_material_expressions(mat)
    if blend_mode is not None:
        _set(mat, "blend_mode", blend_mode)
    if shading_model is not None:
        _set(mat, "shading_model", shading_model)
    _set(mat, "two_sided", bool(two_sided))
    try:
        LIB.set_base_material_usage(mat, ue.MaterialUsage.MATUSAGE_INSTANCED_STATIC_MESHES)
    except Exception:
        pass

    inputs: list[tuple[str, Any]] = []
    y = -320
    if use_uv:
        inputs.append(("UV", LIB.create_material_expression(mat, ue.MaterialExpressionTextureCoordinate, -780, y)))
        y += 85
    if use_wp:
        inputs.append(("WorldPosCm", LIB.create_material_expression(mat, ue.MaterialExpressionWorldPosition, -780, y)))
        y += 85
    if use_wn:
        inputs.append(("NormalWS", LIB.create_material_expression(mat, ue.MaterialExpressionVertexNormalWS, -780, y)))
        y += 85
    if use_time:
        inputs.append(("TimeSec", LIB.create_material_expression(mat, ue.MaterialExpressionTime, -780, y)))
        y += 85
    if use_cam_vec:
        inputs.append(("CamVec", LIB.create_material_expression(mat, ue.MaterialExpressionCameraVectorWS, -780, y)))
        y += 85
    for pname in mpc_inputs:
        inputs.append((pname, _mpc_param(mat, mpc, pname, -780, y)))
        y += 80
    for tname, t_asset, sampler_type, (tu, tv) in tex_inputs:
        if t_asset is None:
            continue
        tc = LIB.create_material_expression(mat, ue.MaterialExpressionTextureCoordinate, -1120, y)
        tc.set_editor_property("u_tiling", float(tu))
        tc.set_editor_property("v_tiling", float(tv))
        ts = LIB.create_material_expression(mat, ue.MaterialExpressionTextureSample, -840, y)
        _set(ts, "texture", t_asset)
        _set(ts, "sampler_type", sampler_type)
        _connect(tc, "", ts, "UVs", f"{name}:{tname}:UV")
        inputs.append((tname, ts))
        y += 130

    extra_outs: list[tuple[str, object]] = [] if unlit else [("OutRoughness", ue.CustomMaterialOutputType.CMOT_FLOAT1)]
    if has_emissive and not unlit:
        extra_outs.append(("OutEmissive", ue.CustomMaterialOutputType.CMOT_FLOAT3))
    if has_metallic_out and not unlit:
        extra_outs.append(("OutMetallic", ue.CustomMaterialOutputType.CMOT_FLOAT1))
    if has_opacity_out:
        extra_outs.append(("OutOpacity", ue.CustomMaterialOutputType.CMOT_FLOAT1))
    if has_normal_out and not unlit:
        extra_outs.append(("OutNormal", ue.CustomMaterialOutputType.CMOT_FLOAT3))

    custom = LIB.create_material_expression(mat, ue.MaterialExpressionCustom, -220, 0)
    custom.set_editor_property("description", name)
    custom.set_editor_property("output_type", ue.CustomMaterialOutputType.CMOT_FLOAT3)
    _set_custom_io(custom, tuple(k for k, _ in inputs), tuple(extra_outs))
    custom.set_editor_property("code", hlsl.strip())

    for k, node in inputs:
        _connect(node, "", custom, k, f"{name}:{k}")

    if unlit:
        _connect_prop(custom, "return", MP.MP_EMISSIVE_COLOR, f"{name}:EmissUnlit")
        if has_opacity_out:
            _connect_prop(custom, "OutOpacity", MP.MP_OPACITY, f"{name}:Opac")
    else:
        _connect_prop(custom, "return", MP.MP_BASE_COLOR, f"{name}:Base")
        _connect_prop(custom, "OutRoughness", MP.MP_ROUGHNESS, f"{name}:Rough")
        if has_emissive:
            _connect_prop(custom, "OutEmissive", MP.MP_EMISSIVE_COLOR, f"{name}:Emiss")
        if has_metallic_out:
            _connect_prop(custom, "OutMetallic", MP.MP_METALLIC, f"{name}:Met")
        else:
            _connect_prop(_const1(mat, metallic, -220, 260), "", MP.MP_METALLIC, f"{name}:MetC")
        if has_opacity_out:
            _connect_prop(custom, "OutOpacity", MP.MP_OPACITY, f"{name}:Opac")
        if has_normal_out:
            _connect_prop(custom, "OutNormal", MP.MP_NORMAL, f"{name}:Nor")

    LIB.recompile_material(mat)
    ASSETS.save_asset(path, only_if_is_dirty=False)
    ue.log(f"[Flagship] Built material {path}")
    return mat


def _import_obj_mesh(obj_path: Path, dest_folder: str, asset_name: str, mat_map: dict[str, Any]):
    full_path = f"{dest_folder}/{asset_name}"
    opts = ue.FbxImportUI()
    opts.set_editor_property("automated_import_should_detect_type", False)
    opts.set_editor_property("mesh_type_to_import", ue.FBXImportType.FBXIT_STATIC_MESH)
    opts.set_editor_property("import_mesh", True)
    opts.set_editor_property("import_materials", True)
    opts.set_editor_property("import_textures", False)
    sdata = opts.static_mesh_import_data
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
        except Exception:
            pass

    task = ue.AssetImportTask()
    for k, v in {
        "filename": str(obj_path),
        "destination_path": dest_folder,
        "destination_name": asset_name,
        "automated": True,
        "replace_existing": True,
        "save": False,
        "options": opts,
    }.items():
        task.set_editor_property(k, v)
    ASSET_TOOLS.import_asset_tasks([task])

    mesh = ASSETS.load_asset(full_path)
    if mesh is None:
        raise RuntimeError(f"[Flagship] 导入静态网格失败: {full_path}")

    # 按材质槽名称精确绑定自定义动态 PBR 材质，并用 StaticMeshEditorSubsystem 真正启用全精度 UV 防止长路线 FP16 拉丝
    try:
        sm_sub = ue.get_editor_subsystem(ue.StaticMeshEditorSubsystem)
        if sm_sub is not None:
            bs = sm_sub.get_lod_build_settings(mesh, 0)
            bs.set_editor_property("use_full_precision_u_vs", True)
            sm_sub.set_lod_build_settings(mesh, 0, bs)
    except Exception as exc:
        ue.log_warning(f"[Flagship] StaticMeshEditorSubsystem full-precision UV skipped for {asset_name}: {exc}")
    sm_mats = list(mesh.get_editor_property("static_materials"))
    for idx, slot in enumerate(sm_mats):
        sname = str(slot.get_editor_property("material_slot_name"))
        chosen = mat_map.get(sname)
        if chosen is None:
            for k, m in mat_map.items():
                if k in sname:
                    chosen = m
                    break
        if chosen is not None:
            mesh.set_material(idx, chosen)
    ASSETS.save_asset(full_path, only_if_is_dirty=False)

    # 清理导入产生的临时空占位材质，保持包体洁净
    for sname in mat_map:
        stub = f"{dest_folder}/{sname}"
        if ASSETS.does_asset_exist(stub) and not stub.startswith(f"{dest_folder}/M_"):
            try:
                ASSETS.delete_asset(stub)
            except Exception:
                pass
    return mesh


def _wrap_uv_seg(s0: float, s1: float, period_m: float, scale: float) -> tuple[float, float]:
    """将弧长区间 [s0, s1] 折返至 [0, period_m] 再缩放，彻底避免 6 km 路线 UV 数值过大引发 FP16 拉丝。"""
    ds = s1 - s0
    a = s0 % period_m
    return a * scale, (a + ds) * scale


def _write_ue_spline_csv(road: FlagshipRoadData, out_path: Path) -> None:
    """写出 CareerBridgeGameMode::LoadSplineCsv 兼容格式（s,x_cd,y_cd,z_cd,heading_cd）。"""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open("w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(["s", "x_cd", "y_cd", "z_cd", "heading_cd"])
        for p in road.points:
            w.writerow([f"{p.s:.3f}", f"{p.x:.4f}", f"{p.y:.4f}", f"{p.z:.4f}", f"{p.heading:.4f}"])


# ---------------------------------------------------------------------------
# 1. 增量扩展全局 MPC_CoastalAtmosphere
# ---------------------------------------------------------------------------


def extend_global_mpc():
    mpc = ASSETS.load_asset(MPC_PATH)
    if mpc is None:
        raise RuntimeError(f"[Flagship] 缺少全局 MPC: {MPC_PATH}")
    needed = (
        ("SeasonPhase", 0.0),
        ("RainIntensity", 0.0),
        ("SnowCoverage", 0.0),
        ("WindStrength", 0.15),
        ("LightningFlash", 0.0),
        ("StormIntensity", 0.0),
        ("NightFactor", 0.0),
        ("UrbanEmissiveBoost", 0.0),
        ("WindPhase", 0.0),
        ("WorldOriginShiftM", 0.0),
        ("WorldSkyTheme", 0.0),
        ("CloudCoverage", 0.36),
        ("SunsetFactor", 0.0),
    )
    existing = list(mpc.get_editor_property("scalar_parameters"))
    have = {str(p.get_editor_property("parameter_name")) for p in existing}
    changed = False
    for pname, default_val in needed:
        if pname not in have:
            p = ue.CollectionScalarParameter()
            p.set_editor_property("parameter_name", pname)
            p.set_editor_property("default_value", float(default_val))
            existing.append(p)
            changed = True
    if changed:
        mpc.set_editor_property("scalar_parameters", existing)
        ASSETS.save_asset(MPC_PATH, only_if_is_dirty=False)
        ue.log(f"[Flagship] Extended global MPC -> {len(existing)} scalars")
    return mpc


# ---------------------------------------------------------------------------
# 2. 导入 2K 写实都会/山道 PBR 贴图集 + 构建共享动态 PBR 材质
# ---------------------------------------------------------------------------


def import_authored_city_textures() -> dict[str, Any]:
    """批量导入 `tools/ue5/generate_city_textures.py` 生成的 25 张 2K 都会/山道 PBR 贴图并配置正确压缩格式。"""
    if not SOURCE_TEX_DIR.is_dir():
        raise RuntimeError(f"[Flagship] 缺少 2K 都会贴图源目录，请先运行 tools/ue5/generate_city_textures.py: {SOURCE_TEX_DIR}")
    pngs = sorted(SOURCE_TEX_DIR.glob("*.png"))
    if not pngs:
        raise RuntimeError(f"[Flagship] 源目录中无 PNG 贴图: {SOURCE_TEX_DIR}")

    tasks = []
    for png in pngs:
        t = ue.AssetImportTask()
        t.set_editor_property("filename", str(png))
        t.set_editor_property("destination_path", SHARED_TEX_DIR)
        t.set_editor_property("destination_name", png.stem)
        t.set_editor_property("automated", True)
        t.set_editor_property("replace_existing", True)
        t.set_editor_property("save", False)
        tasks.append(t)
    ASSET_TOOLS.import_asset_tasks(tasks)

    loaded: dict[str, Any] = {}
    for png in pngs:
        stem = png.stem
        asset_path = f"{SHARED_TEX_DIR}/{stem}"
        tex = ASSETS.load_asset(asset_path)
        if tex is None:
            raise RuntimeError(f"[Flagship] 贴图导入失败: {asset_path}")
        if stem.endswith("_N"):
            tex.set_editor_property("srgb", False)
            tex.set_editor_property("compression_settings", ue.TextureCompressionSettings.TC_NORMALMAP)
        elif stem.endswith("_R"):
            tex.set_editor_property("srgb", False)
            tex.set_editor_property("compression_settings", ue.TextureCompressionSettings.TC_DEFAULT)
        else:
            tex.set_editor_property("srgb", True)
            tex.set_editor_property("compression_settings", ue.TextureCompressionSettings.TC_DEFAULT)
        ASSETS.save_asset(asset_path, only_if_is_dirty=False)
        loaded[stem] = tex
    ue.log(f"[Flagship] Imported & configured {len(loaded)} authored 2K PBR textures -> {SHARED_TEX_DIR}")
    return loaded


def build_shared_flagship_materials(mpc, city_tex: dict[str, Any]) -> dict[str, Any]:
    mat_dir = "/Game/Maps/FlagshipShared/Materials"
    mats: dict[str, Any] = {}

    st_col = ue.MaterialSamplerType.SAMPLERTYPE_COLOR
    st_nor = ue.MaterialSamplerType.SAMPLERTYPE_NORMAL
    st_lin = ue.MaterialSamplerType.SAMPLERTYPE_LINEAR_COLOR

    t_asp_d = ASSETS.load_asset(f"{COAST_ROOT}/Textures/asphalt_diff")
    t_asp_n = ASSETS.load_asset(f"{COAST_ROOT}/Textures/asphalt_nor")
    t_asp_r = ASSETS.load_asset(f"{COAST_ROOT}/Textures/asphalt_rough")
    t_curb_d = ASSETS.load_asset(f"{COAST_ROOT}/Textures/curb_diff")
    t_curb_n = ASSETS.load_asset(f"{COAST_ROOT}/Textures/curb_nor")
    t_curb_r = ASSETS.load_asset(f"{COAST_ROOT}/Textures/curb_rough")
    t_rail_d = ASSETS.load_asset(f"{COAST_ROOT}/Textures/guardrail_diff")
    t_rail_n = ASSETS.load_asset(f"{COAST_ROOT}/Textures/guardrail_nor")
    t_rail_r = ASSETS.load_asset(f"{COAST_ROOT}/Textures/guardrail_rough")

    # A) 4K 实拍沥青 PBR（2 车道山道双黄线 + 车辙压暗 + 雨水涟漪法线 + 夜间猫眼道钉）
    asphalt_touge_hlsl = r"""
float u = UV.x;           // 0..1 横跨路面（0=左肩, 0.5=中心, 1=右肩）
float sM = UV.y * 10.0;   // 纵向弧长（米）
float3 wpM = WorldPosCm * 0.01;
float macro = sin(wpM.x * 0.24 + wpM.y * 0.21) * cos(wpM.x * 0.11 - wpM.y * 0.14) * 0.5 + 0.5;
float3 col = TexDiff.rgb * lerp(0.42, 0.58, macro);
float baseRough = clamp(TexRough.r * 0.92 + 0.12, 0.48, 0.92);

// 双车道自然轮胎轨迹压暗（真实山道行驶磨损质感）
float tireWear = smoothstep(0.16, 0.0, abs(u - 0.27)) + smoothstep(0.16, 0.0, abs(u - 0.73));
col *= lerp(1.0, 0.78, saturate(tireWear) * 0.62);

// 中心双黄实线 + 两侧洁白边线（带微磨损边缘）
float dCenter = abs(u - 0.5);
float wearNoise = 0.88 + 0.12 * TexRough.r;
float yellowMask = smoothstep(0.006, 0.009, dCenter) * (1.0 - smoothstep(0.022, 0.025, dCenter));
float edgeMask = (1.0 - smoothstep(0.013, 0.016, abs(u - 0.058))) + (1.0 - smoothstep(0.013, 0.016, abs(u - 0.942)));
col = lerp(col, float3(0.66, 0.41, 0.035) * wearNoise, saturate(yellowMask) * 0.94);
col = lerp(col, float3(0.64, 0.66, 0.70) * wearNoise, saturate(edgeMask) * 0.90);

// 中心线与路缘夜间玻璃微珠反光猫眼道钉（每 12 m 一组）
float studS = abs(frac(abs(sM) / 12.0) - 0.5);
float studCenter = (1.0 - smoothstep(0.014, 0.022, studS)) * (1.0 - smoothstep(0.005, 0.010, dCenter));
float studEdge = (1.0 - smoothstep(0.014, 0.022, studS)) * (
    (1.0 - smoothstep(0.006, 0.012, abs(u - 0.058))) + (1.0 - smoothstep(0.006, 0.012, abs(u - 0.942)))
);

// 弯道外缘冬季薄霜积雪
float edgeBand = smoothstep(0.33, 0.49, abs(u - 0.5));
float frost = saturate(SnowCoverage * 1.15) * edgeBand * (0.62 + 0.38 * macro);
col = lerp(col, float3(0.48, 0.54, 0.64), frost * 0.74);

// 雨天湿滑压暗 + 水洼镜面法线平滑 + 雨滴涟漪
float wet = saturate(max(RainIntensity * 0.95, RoadWetness));
float puddle = smoothstep(0.38, 0.78, sin(wpM.x * 0.24 + wpM.y * 0.27) * 0.5 + 0.5) * wet;
float ripple = sin(length(frac(wpM.xy * 2.2) - 0.5) * 34.0 - TimeSec * 12.0) * 0.032 * RainIntensity;
col *= lerp(1.0, 0.46, wet * 0.78);
OutRoughness = clamp(lerp(baseRough, 0.11, wet * 0.68 + puddle * 0.32) + ripple, 0.07, 0.92);

float3 dryNor = normalize(float3(TexNor.xy * 1.05, max(0.35, TexNor.z)));
float3 wetNor = normalize(float3(ripple * 1.6, ripple * 1.2, 1.0));
OutNormal = normalize(lerp(dryNor, wetNor, saturate(puddle * 0.85 + wet * 0.35)));

float nightReflect = saturate(NightFactor * 0.95 + StormIntensity * 0.45);
OutEmissive = (
    float3(0.58, 0.36, 0.03) * saturate(yellowMask) * 4.5
    + float3(0.36, 0.38, 0.44) * saturate(edgeMask) * 4.0
    + float3(1.80, 1.15, 0.18) * saturate(studCenter) * 38.0
    + float3(1.35, 1.45, 1.65) * saturate(studEdge) * 28.0
) * nightReflect;
return col;
"""
    mats["touge_asphalt"] = _build_hlsl_material(
        mat_dir, "M_Touge_Asphalt", mpc, asphalt_touge_hlsl,
        tex_inputs=(
            ("TexDiff", t_asp_d, st_col, (2.6, 2.0)),
            ("TexNor", t_asp_n, st_nor, (2.6, 2.0)),
            ("TexRough", t_asp_r, st_lin, (2.6, 2.0)),
        ),
        use_time=True, has_emissive=True, has_normal_out=True,
    )

    asphalt_metro_hlsl = r"""
float u = UV.x;
float sM = UV.y * 10.0;   // 50 m 整数周期折返弧长（0..50 m，彻底杜绝 FP16 量化拉伸）
float3 wpM = WorldPosCm * 0.01;
float macro = sin(wpM.x * 0.18 + wpM.y * 0.16) * cos(wpM.x * 0.09 - wpM.y * 0.12) * 0.5 + 0.5;
float3 col = TexDiff.rgb * lerp(0.36, 0.50, macro);
float baseRough = clamp(TexRough.r * 0.88 + 0.10, 0.44, 0.88);

// 3 车道轮胎行驶暗辙
float tireWear = smoothstep(0.11, 0.0, abs(u - 0.17)) + smoothstep(0.11, 0.0, abs(u - 0.50)) + smoothstep(0.11, 0.0, abs(u - 0.83));
col *= lerp(1.0, 0.80, saturate(tireWear) * 0.58);

// 3 车道白色虚线分隔（u=1/3, u=2/3，10 m 周期）+ 两侧黄/白边线
float wearNoise = 0.88 + 0.12 * TexRough.r;
float dash = smoothstep(0.43, 0.45, frac(abs(sM) / 10.0));
float laneDiv = ((1.0 - smoothstep(0.009, 0.012, abs(u - 0.333))) + (1.0 - smoothstep(0.009, 0.012, abs(u - 0.667)))) * dash;
float edgeYellow = 1.0 - smoothstep(0.011, 0.014, abs(u - 0.044));
float edgeWhite = 1.0 - smoothstep(0.011, 0.014, abs(u - 0.956));
float whiteMark = saturate(laneDiv + edgeWhite);
col = lerp(col, float3(0.70, 0.72, 0.76) * wearNoise, whiteMark * 0.94);
col = lerp(col, float3(0.72, 0.48, 0.04) * wearNoise, edgeYellow * 0.92);

// 都会高架发光猫眼道钉（每 12.5 m 镶嵌于分道虚线之间，50 m 精确 4 倍周期）
float studS = abs(frac(abs(sM) / 12.5) - 0.5);
float studMask = (1.0 - smoothstep(0.012, 0.020, studS)) * (
    (1.0 - smoothstep(0.005, 0.009, abs(u - 0.333))) + (1.0 - smoothstep(0.005, 0.009, abs(u - 0.667)))
);

// 冬日路肩薄雪
float frost = saturate(SnowCoverage) * smoothstep(0.41, 0.50, abs(u - 0.5)) * 0.65;
col = lerp(col, float3(0.48, 0.54, 0.64), frost);

// 都会雨夜镜面湿地反光（强力倒映霓虹、路灯与车灯！）
float wet = saturate(max(RainIntensity * 0.98, max(RoadWetness, NightFactor * 0.42)));
float puddle = smoothstep(0.28, 0.74, sin(wpM.x * 0.22 - wpM.y * 0.25) * 0.5 + 0.5) * wet;
float ripple = sin(length(frac(wpM.xy * 2.1) - 0.5) * 32.0 - TimeSec * 12.5) * 0.028 * RainIntensity;
col *= lerp(1.0, 0.44, wet * 0.76);
OutRoughness = clamp(lerp(baseRough, 0.07, wet * 0.70 + puddle * 0.30) + ripple, 0.05, 0.88);

float3 dryNor = normalize(float3(TexNor.xy * 1.0, max(0.35, TexNor.z)));
float3 wetNor = normalize(float3(ripple * 1.4, ripple * 1.1, 1.0));
OutNormal = normalize(lerp(dryNor, wetNor, saturate(puddle * 0.85 + wet * 0.40)));

// 路面纯物理受光（由固定在每盏灯头处的真实物理光源洒下光线与湿地倒影，彻底移除假发光地板！）
float inTunnel = smoothstep(-4.4, -5.2, wpM.z);
float nightReflect = saturate(NightFactor * 0.95 + StormIntensity * 0.50 + inTunnel * 0.65);
OutEmissive = (
    float3(0.32, 0.36, 0.44) * whiteMark * 3.2
    + float3(0.58, 0.36, 0.03) * edgeYellow * 3.2
    + float3(0.65, 1.45, 1.85) * saturate(studMask) * 28.0
) * nightReflect;
return col;
"""
    mats["metro_asphalt"] = _build_hlsl_material(
        mat_dir, "M_Metro_Asphalt", mpc, asphalt_metro_hlsl,
        tex_inputs=(
            ("TexDiff", t_asp_d, st_col, (3.0, 2.0)),
            ("TexNor", t_asp_n, st_nor, (3.0, 2.0)),
            ("TexRough", t_asp_r, st_lin, (3.0, 2.0)),
        ),
        use_time=True, has_emissive=True, has_normal_out=True,
    )

    # B) 4K 实拍钢筋混凝土（明洞、桥墩、高架箱梁、隧道拱壳、建筑裙楼）
    concrete_hlsl = r"""
float3 wpM = WorldPosCm * 0.01;
float seam = smoothstep(0.95, 0.995, frac(wpM.x * 0.25)) + smoothstep(0.95, 0.995, frac(wpM.z * 0.35));
float weather = sin(wpM.x * 0.35 + wpM.y * 0.31) * 0.5 + 0.5;
float3 col = TexDiff.rgb * lerp(0.52, 0.68, weather);
col *= (1.0 - saturate(seam) * 0.18);
float snow = saturate(SnowCoverage) * smoothstep(0.55, 0.88, NormalWS.z);
col = lerp(col, float3(0.56, 0.62, 0.72), snow * 0.82);
float wet = saturate(max(RainIntensity * 0.85, NightFactor * 0.18));
col *= lerp(1.0, 0.68, wet);
OutRoughness = clamp(lerp(TexRough.r * 0.78 + 0.20, 0.28, wet), 0.18, 0.92);
OutNormal = normalize(float3(TexNor.xy * 0.85, max(0.35, TexNor.z)));
return col;
"""
    mats["concrete"] = _build_hlsl_material(
        mat_dir, "M_Flagship_Concrete", mpc, concrete_hlsl,
        tex_inputs=(
            ("TexDiff", t_curb_d, st_col, (1.0, 1.0)),
            ("TexNor", t_curb_n, st_nor, (1.0, 1.0)),
            ("TexRough", t_curb_r, st_lin, (1.0, 1.0)),
        ),
        has_normal_out=True,
    )

    # B2) 都会商业大道 2K 实绘花岗岩砖格人行道（纯物理受光，仅保留极柔和临街橱窗漏光）
    sidewalk_hlsl = r"""
float3 wpM = WorldPosCm * 0.01;
float3 col = TexDiff.rgb * 0.72;
float snow = saturate(SnowCoverage) * 0.68;
col = lerp(col, float3(0.56, 0.62, 0.72), snow);
float wet = saturate(max(RainIntensity * 0.90, NightFactor * 0.36));
col *= lerp(1.0, 0.56, wet);
OutRoughness = clamp(lerp(TexRough.r * 0.85 + 0.08, 0.14, wet), 0.10, 0.92);
OutNormal = normalize(float3(TexNor.xy * 1.15, max(0.35, TexNor.z)));
float nightGlow = saturate(NightFactor * 1.05 + StormIntensity * 0.45);
float shopWarm = smoothstep(0.62, 0.98, UV.x) * (0.65 + 0.35 * sin(wpM.y * 0.42));
OutEmissive = float3(0.95, 0.76, 0.52) * shopWarm * 0.18 * nightGlow;
return col;
"""
    mats["sidewalk"] = _build_hlsl_material(
        mat_dir, "M_Metro_Sidewalk", mpc, sidewalk_hlsl,
        tex_inputs=(
            ("TexDiff", city_tex["T_Metro_Sidewalk_D"], st_col, (1.0, 1.0)),
            ("TexNor", city_tex["T_Metro_Sidewalk_N"], st_nor, (1.0, 1.0)),
            ("TexRough", city_tex["T_Metro_Sidewalk_R"], st_lin, (1.0, 1.0)),
        ),
        has_emissive=True, has_normal_out=True,
    )

    # B3) 都会城市片区深灰花岗岩街区基底（无重复盲道条，用于街区小巷与高架桥下地面）
    urban_ground_hlsl = r"""
float3 wpM = WorldPosCm * 0.01;
float tileX = abs(frac(wpM.x * 0.45) - 0.5);
float tileY = abs(frac(wpM.y * 0.45) - 0.5);
float grout = smoothstep(0.46, 0.495, max(tileX, tileY));
float tileHash = frac(sin(dot(floor(wpM.xy * 0.45), float2(12.9898, 78.233))) * 43758.5453);
float3 col = TexDiff.rgb * lerp(0.28, 0.38, tileHash) * float3(0.92, 0.95, 1.00);
col *= (1.0 - grout * 0.28);
float snow = saturate(SnowCoverage) * 0.72;
col = lerp(col, float3(0.54, 0.60, 0.70), snow);
float wet = saturate(max(RainIntensity * 0.90, NightFactor * 0.38));
col *= lerp(1.0, 0.54, wet);
OutRoughness = clamp(lerp(TexRough.r * 0.72 + 0.18, 0.16, wet), 0.12, 0.90);
OutNormal = normalize(float3(TexNor.xy * 0.70, max(0.40, TexNor.z)));
return col;
"""
    mats["urban_ground"] = _build_hlsl_material(
        mat_dir, "M_Metro_UrbanGround", mpc, urban_ground_hlsl,
        tex_inputs=(
            ("TexDiff", t_curb_d, st_col, (8.0, 8.0)),
            ("TexNor", t_curb_n, st_nor, (8.0, 8.0)),
            ("TexRough", t_curb_r, st_lin, (8.0, 8.0)),
        ),
        has_normal_out=True,
    )

    # C) 4K 实拍镀锌钢护栏与斜拉桥钢塔/缆索
    steel_hlsl = r"""
float3 col = TexDiff.rgb * 0.78;
float snow = saturate(SnowCoverage) * smoothstep(0.65, 0.92, NormalWS.z);
col = lerp(col, float3(0.58, 0.64, 0.74), snow * 0.78);
OutRoughness = clamp(lerp(TexRough.r * 0.55 + 0.18, 0.16, saturate(RainIntensity)), 0.12, 0.75);
OutMetallic = lerp(0.76, 0.10, snow);
OutNormal = normalize(float3(TexNor.xy * 0.90, max(0.35, TexNor.z)));
return col;
"""
    mats["steel"] = _build_hlsl_material(
        mat_dir, "M_Flagship_Steel", mpc, steel_hlsl,
        tex_inputs=(
            ("TexDiff", t_rail_d, st_col, (1.0, 1.0)),
            ("TexNor", t_rail_n, st_nor, (1.0, 1.0)),
            ("TexRough", t_rail_r, st_lin, (1.0, 1.0)),
        ),
        has_metallic_out=True, has_normal_out=True,
    )

    # D) 山道急弯 2K 高清黄黑反光导向牌（微珠反光质感，夜间/暴雨强反光）
    chevron_hlsl = r"""
float3 col = TexDiff.rgb * 0.86;
float glow = saturate(NightFactor * 0.95 + StormIntensity * 0.55);
OutRoughness = 0.26;
OutEmissive = TexEmiss.rgb * (0.28 + 18.0 * glow);
return col;
"""
    mats["chevron"] = _build_hlsl_material(
        mat_dir, "M_Touge_Chevron", mpc, chevron_hlsl,
        tex_inputs=(
            ("TexDiff", city_tex["T_Touge_Chevron_D"], st_col, (1.0, 1.0)),
            ("TexEmiss", city_tex["T_Touge_Chevron_E"], st_col, (1.0, 1.0)),
        ),
        use_wp=False, use_wn=False, has_emissive=True,
    )

    # E) 隧道/明洞 LED 顶棚灯带 & 都会路灯发光头（昏暗/夜景/隧道内高可见度 HDR 自发光）
    lightstrip_hlsl = r"""
float inTunnel = smoothstep(-4.2, -5.2, WorldPosCm.z * 0.01);
float darkBoost = saturate(NightFactor * 1.15 + StormIntensity * 0.68 + inTunnel * 0.95);
float boost = 2.4 + 130.0 * darkBoost;
float3 lampCol = lerp(float3(1.00, 0.84, 0.58), float3(0.92, 0.96, 1.00), inTunnel);
OutRoughness = 0.12;
OutEmissive = lampCol * boost;
return float3(0.98, 0.94, 0.86);
"""
    mats["lightstrip"] = _build_hlsl_material(mat_dir, "M_Flagship_LightStrip", mpc, lightstrip_hlsl, has_emissive=True)

    # E1) 商业大道斑马线与停车线白色反光标线材质
    road_marking_hlsl = r"""
float wet = saturate(max(RainIntensity * 0.85, NightFactor * 0.35));
float nightGlow = saturate(NightFactor * 1.05 + StormIntensity * 0.55);
OutRoughness = lerp(0.38, 0.14, wet);
OutEmissive = float3(0.55, 0.58, 0.64) * (0.15 + 6.5 * nightGlow);
return float3(0.76, 0.78, 0.82);
"""
    mats["road_marking"] = _build_hlsl_material(
        mat_dir, "M_Metro_RoadMarking", mpc, road_marking_hlsl,
        mpc_inputs=("RainIntensity", "NightFactor", "StormIntensity"),
        use_uv=False, use_wp=False, use_wn=False, has_emissive=True,
    )

    # E2) 摩天楼顶与跨海斜拉桥航空障碍红灯
    beacon_hlsl = r"""
float pulse = 0.55 + 0.45 * sin(TimeSec * 2.8 + WorldPosCm.x * 0.002 + WorldPosCm.y * 0.002);
float boost = (4.0 + 95.0 * saturate(NightFactor + StormIntensity * 0.65)) * pulse;
OutRoughness = 0.18;
OutEmissive = float3(1.0, 0.10, 0.06) * boost;
return float3(0.85, 0.08, 0.05);
"""
    mats["beacon_red"] = _build_hlsl_material(
        mat_dir, "M_Metro_BeaconRed", mpc, beacon_hlsl,
        mpc_inputs=("NightFactor", "StormIntensity"),
        use_uv=False, use_wn=False, use_time=True, has_emissive=True,
    )

    # F) 首都高 C1 风格 2K 高清中英双语绿色反光高速龙门指路牌（1:1 UV 精确贴图！）
    roadsign_hlsl = r"""
float3 col = TexDiff.rgb * 0.88;
float glow = 0.25 + 15.0 * saturate(NightFactor * 1.05 + StormIntensity * 0.55);
OutRoughness = 0.24;
OutEmissive = TexEmiss.rgb * glow;
return col;
"""
    mats["roadsign"] = _build_hlsl_material(
        mat_dir, "M_Metro_RoadSign", mpc, roadsign_hlsl,
        tex_inputs=(
            ("TexDiff", city_tex["T_Metro_GantrySign_D"], st_col, (1.0, 1.0)),
            ("TexEmiss", city_tex["T_Metro_GantrySign_E"], st_col, (1.0, 1.0)),
        ),
        use_wp=False, use_wn=False, has_emissive=True,
    )

    # G1) 现代东京 2K 玻璃幕墙写字楼（4 大写实色系变化 + 2K 法线/粗糙度/百叶室内纵深灯光）
    glass_facade_hlsl = r"""
float3 wpM = WorldPosCm * 0.01;
float3 bCell = floor(wpM / float3(32.0, 32.0, 120.0));
float bHash = frac(sin(dot(bCell, float3(12.9898, 78.233, 37.719))) * 43758.5453);
float3 glassTint = (bHash < 0.26)
    ? float3(0.76, 0.88, 1.06)
    : ((bHash < 0.54) ? float3(0.92, 0.95, 1.00) : ((bHash < 0.80) ? float3(1.06, 0.96, 0.84) : float3(0.78, 0.96, 0.94)));
float roofMask = smoothstep(0.70, 0.92, NormalWS.z);
float roofSnow = saturate(SnowCoverage) * roofMask;
float3 col = TexDiff.rgb * glassTint * 0.82;
col = lerp(col, float3(0.14, 0.15, 0.17), roofMask);
col = lerp(col, float3(0.56, 0.62, 0.72), roofSnow * 0.85);
float wet = saturate(RainIntensity * 0.85);
col *= lerp(1.0, 0.78, wet * 0.45);

// 按楼栋与层段微调亮灯强弱，打破相邻建筑的贴图重复感
float floorMod = 0.62 + 0.58 * frac(sin(dot(floor(wpM.xy * 0.08) + floor(wpM.z / 7.5), float2(127.1, 311.7))) * 43758.5453);
float nightGlow = saturate(NightFactor * 1.15 + StormIntensity * 0.55 + UrbanEmissiveBoost);
OutEmissive = TexEmiss.rgb * (1.0 - roofMask) * floorMod * (0.14 + 38.0 * nightGlow);
float rVal = clamp(TexRough.r, 0.06, 0.85);
OutRoughness = lerp(lerp(rVal, 0.08, wet * 0.45), lerp(0.76, 0.72, roofSnow), roofMask);
OutMetallic = lerp(lerp(0.76, 0.24, smoothstep(0.18, 0.52, rVal)), 0.06, roofMask);
OutNormal = normalize(float3(TexNor.xy * 1.25, max(0.35, TexNor.z)));
return col;
"""
    mats["glass_facade"] = _build_hlsl_material(
        mat_dir, "M_Metro_GlassFacade", mpc, glass_facade_hlsl,
        mpc_inputs=("RainIntensity", "SnowCoverage", "NightFactor", "StormIntensity", "UrbanEmissiveBoost"),
        tex_inputs=(
            ("TexDiff", city_tex["T_Metro_GlassFacade_D"], st_col, (1.0, 1.0)),
            ("TexNor", city_tex["T_Metro_GlassFacade_N"], st_nor, (1.0, 1.0)),
            ("TexRough", city_tex["T_Metro_GlassFacade_R"], st_lin, (1.0, 1.0)),
            ("TexEmiss", city_tex["T_Metro_GlassFacade_E"], st_col, (1.0, 1.0)),
        ),
        has_emissive=True, has_metallic_out=True, has_normal_out=True,
    )

    # G2) 东京银座风格 2K 预制石材挂板与深凹青铜窗写字楼/酒店
    stone_facade_hlsl = r"""
float3 wpM = WorldPosCm * 0.01;
float3 bCell = floor(wpM / float3(30.0, 30.0, 120.0));
float bHash = frac(sin(dot(bCell, float3(29.13, 63.71, 41.29))) * 43758.5453);
float3 stoneTint = (bHash < 0.34)
    ? float3(0.96, 0.92, 0.86)
    : ((bHash < 0.68) ? float3(0.82, 0.84, 0.88) : float3(0.90, 0.80, 0.72));
float roofMask = smoothstep(0.70, 0.92, NormalWS.z);
float roofSnow = saturate(SnowCoverage) * roofMask;
float3 col = TexDiff.rgb * stoneTint * 0.78;
col = lerp(col, float3(0.16, 0.16, 0.18), roofMask);
col = lerp(col, float3(0.56, 0.62, 0.72), roofSnow * 0.85);
float wet = saturate(RainIntensity * 0.85);
col *= lerp(1.0, 0.74, wet * 0.55);

float floorMod = 0.65 + 0.55 * frac(sin(dot(floor(wpM.xy * 0.07) + floor(wpM.z / 7.0), float2(269.5, 183.3))) * 43758.5453);
float nightGlow = saturate(NightFactor * 1.15 + StormIntensity * 0.55 + UrbanEmissiveBoost);
OutEmissive = TexEmiss.rgb * (1.0 - roofMask) * floorMod * (0.16 + 40.0 * nightGlow);
float rVal = clamp(TexRough.r, 0.08, 0.90);
OutRoughness = lerp(lerp(rVal, 0.24, wet * 0.45), 0.76, roofMask);
OutMetallic = lerp(lerp(0.55, 0.06, smoothstep(0.18, 0.45, rVal)), 0.04, roofMask);
OutNormal = normalize(float3(TexNor.xy * 1.35, max(0.35, TexNor.z)));
return col;
"""
    mats["stone_facade"] = _build_hlsl_material(
        mat_dir, "M_Metro_StoneFacade", mpc, stone_facade_hlsl,
        mpc_inputs=("RainIntensity", "SnowCoverage", "NightFactor", "StormIntensity", "UrbanEmissiveBoost"),
        tex_inputs=(
            ("TexDiff", city_tex["T_Metro_StoneFacade_D"], st_col, (1.0, 1.0)),
            ("TexNor", city_tex["T_Metro_StoneFacade_N"], st_nor, (1.0, 1.0)),
            ("TexRough", city_tex["T_Metro_StoneFacade_R"], st_lin, (1.0, 1.0)),
            ("TexEmiss", city_tex["T_Metro_StoneFacade_E"], st_col, (1.0, 1.0)),
        ),
        has_emissive=True, has_metallic_out=True, has_normal_out=True,
    )

    # G3) 临街双层商业裙楼 2K 写实橱窗与暖光柱廊
    retail_podium_hlsl = r"""
float roofMask = smoothstep(0.70, 0.92, NormalWS.z);
float3 col = lerp(TexDiff.rgb * 0.80, float3(0.16, 0.17, 0.19), roofMask);
float wet = saturate(RainIntensity * 0.85);
col *= lerp(1.0, 0.76, wet * 0.45);
float nightGlow = saturate(NightFactor * 1.12 + StormIntensity * 0.55 + UrbanEmissiveBoost);
OutEmissive = TexEmiss.rgb * (1.0 - roofMask) * (0.28 + 26.0 * nightGlow);
float rVal = clamp(TexRough.r, 0.06, 0.86);
OutRoughness = lerp(lerp(rVal, 0.14, wet * 0.45), 0.72, roofMask);
OutMetallic = lerp(lerp(0.65, 0.12, smoothstep(0.18, 0.45, rVal)), 0.06, roofMask);
OutNormal = normalize(float3(TexNor.xy * 1.25, max(0.35, TexNor.z)));
return col;
"""
    mats["retail_podium"] = _build_hlsl_material(
        mat_dir, "M_Metro_RetailPodium", mpc, retail_podium_hlsl,
        mpc_inputs=("RainIntensity", "NightFactor", "StormIntensity", "UrbanEmissiveBoost"),
        tex_inputs=(
            ("TexDiff", city_tex["T_Metro_RetailPodium_D"], st_col, (1.0, 1.0)),
            ("TexNor", city_tex["T_Metro_RetailPodium_N"], st_nor, (1.0, 1.0)),
            ("TexRough", city_tex["T_Metro_RetailPodium_R"], st_lin, (1.0, 1.0)),
            ("TexEmiss", city_tex["T_Metro_RetailPodium_E"], st_col, (1.0, 1.0)),
        ),
        use_wp=False, has_emissive=True, has_metallic_out=True, has_normal_out=True,
    )

    # G4) 2K 日本首都高隧道洁白光面瓷砖墙 + 绿色安全出口 + 琥珀反光带
    tunnel_wall_hlsl = r"""
float3 col = TexDiff.rgb * 0.86;
float wet = saturate(RainIntensity * 0.45);
OutRoughness = clamp(lerp(TexRough.r, 0.12, wet), 0.10, 0.90);
OutNormal = normalize(float3(TexNor.xy * 1.35, max(0.35, TexNor.z)));
OutEmissive = TexEmiss.rgb * (2.6 + 18.0 * saturate(NightFactor + 0.35));
return col;
"""
    mats["tunnel_wall"] = _build_hlsl_material(
        mat_dir, "M_Metro_TunnelWall", mpc, tunnel_wall_hlsl,
        mpc_inputs=("RainIntensity", "NightFactor"),
        tex_inputs=(
            ("TexDiff", city_tex["T_Metro_TunnelWall_D"], st_col, (1.0, 1.0)),
            ("TexNor", city_tex["T_Metro_TunnelWall_N"], st_nor, (1.0, 1.0)),
            ("TexRough", city_tex["T_Metro_TunnelWall_R"], st_lin, (1.0, 1.0)),
            ("TexEmiss", city_tex["T_Metro_TunnelWall_E"], st_col, (1.0, 1.0)),
        ),
        use_wp=False, use_wn=False, has_emissive=True, has_normal_out=True,
    )

    # H) 2K 东亚都会 4x4=16 款实绘高清商业灯箱/LED 招牌图集（1:1 单元格 UV，昼夜锐利不糊白！）
    billboard_hlsl = r"""
float3 col = TexDiff.rgb * 0.90;
float nightBoost = saturate(NightFactor * 1.15 + StormIntensity * 0.62 + UrbanEmissiveBoost);
OutRoughness = 0.18;
OutEmissive = TexEmiss.rgb * (0.50 + 44.0 * nightBoost);
return col;
"""
    mats["billboard"] = _build_hlsl_material(
        mat_dir, "M_Metro_Billboard", mpc, billboard_hlsl,
        mpc_inputs=("NightFactor", "StormIntensity", "UrbanEmissiveBoost"),
        tex_inputs=(
            ("TexDiff", city_tex["T_Metro_BillboardAtlas_D"], st_col, (1.0, 1.0)),
            ("TexEmiss", city_tex["T_Metro_BillboardAtlas_E"], st_col, (1.0, 1.0)),
        ),
        use_wp=False, use_wn=False, has_emissive=True,
    )

    # H2) 斜拉桥塔与现代建筑极细景观建筑光带（干净青白光条，不再做廉价方格招牌）
    accent_cyan_hlsl = r"""
float glow = 1.4 + 42.0 * saturate(NightFactor * 1.08 + StormIntensity * 0.62);
OutRoughness = 0.16;
OutEmissive = float3(0.24, 0.88, 1.00) * glow;
return float3(0.45, 0.90, 1.00);
"""
    mats["neon_cyan"] = _build_hlsl_material(
        mat_dir, "M_Metro_neon_cyan", mpc, accent_cyan_hlsl,
        mpc_inputs=("NightFactor", "StormIntensity"),
        use_uv=False, use_wp=False, use_wn=False, has_emissive=True,
    )

    # I) 2K 盘山浆砌块石挡土墙（风化花岗岩砌块 + 灰缝深法线 + 泄水孔青苔 + 雨雪交互）
    stone_wall_hlsl = r"""
float3 col = TexDiff.rgb * 0.74;
float snow = saturate(SnowCoverage) * smoothstep(0.55, 0.88, NormalWS.z);
col = lerp(col, float3(0.56, 0.62, 0.72), snow * 0.82);
float wet = saturate(max(RainIntensity * 0.88, NightFactor * 0.16));
col *= lerp(1.0, 0.62, wet);
OutRoughness = clamp(lerp(TexRough.r * 0.90 + 0.08, 0.24, wet), 0.16, 0.94);
OutNormal = normalize(float3(TexNor.xy * 1.35, max(0.32, TexNor.z)));
return col;
"""
    mats["stone_wall"] = _build_hlsl_material(
        mat_dir, "M_Touge_StoneWall", mpc, stone_wall_hlsl,
        tex_inputs=(
            ("TexDiff", city_tex["T_Touge_StoneWall_D"], st_col, (1.0, 1.0)),
            ("TexNor", city_tex["T_Touge_StoneWall_N"], st_nor, (1.0, 1.0)),
            ("TexRough", city_tex["T_Touge_StoneWall_R"], st_lin, (1.0, 1.0)),
        ),
        use_wp=False, has_normal_out=True,
    )

    # I2) 盘山急弯广角凸面镜橙色遮阳罩与路缘雪杆警示柱
    mirror_orange_hlsl = r"""
float3 col = float3(0.86, 0.30, 0.035);
float glow = saturate(NightFactor * 0.85 + StormIntensity * 0.50);
OutRoughness = 0.30;
OutEmissive = float3(1.15, 0.36, 0.05) * (0.12 + 7.5 * glow);
return col;
"""
    mats["mirror_orange"] = _build_hlsl_material(
        mat_dir, "M_Touge_MirrorOrange", mpc, mirror_orange_hlsl,
        mpc_inputs=("NightFactor", "StormIntensity"),
        use_uv=False, use_wp=False, use_wn=False, has_emissive=True,
    )

    # I3) 盘山广角凸面镜高光镀铬镜面
    mirror_glass_hlsl = r"""
OutRoughness = 0.05;
OutMetallic = 0.96;
return float3(0.76, 0.82, 0.88);
"""
    mats["mirror_glass"] = _build_hlsl_material(
        mat_dir, "M_Touge_MirrorGlass", mpc, mirror_glass_hlsl,
        mpc_inputs=(),
        use_uv=False, use_wp=False, use_wn=False, has_metallic_out=True,
    )

    # J) 港湾斜拉桥玻璃隔音屏（半透明蓝灰夹胶玻璃 + 铝竖框）
    glass_barrier_hlsl = r"""
float post = step(frac(UV.x * 0.25), 0.075);
float rail = step(0.92, UV.y) + step(UV.y, 0.06);
float frame = saturate(post + rail);
float3 col = lerp(float3(0.14, 0.24, 0.34), float3(0.26, 0.29, 0.33), frame);
OutRoughness = lerp(0.10, 0.42, frame);
OutOpacity = lerp(0.38, 0.96, frame);
return col;
"""
    mats["glass_barrier"] = _build_hlsl_material(
        mat_dir, "M_Metro_GlassBarrier", mpc, glass_barrier_hlsl,
        mpc_inputs=("RainIntensity",),
        use_wp=False, use_wn=False, two_sided=True,
        blend_mode=ue.BlendMode.BLEND_TRANSLUCENT,
        has_opacity_out=True,
    )

    # K) 都会路灯 & 隧道顶灯柔和 Fresnel 体积空气散射光锥（Additive Unlit，从灯头自然向下散落，白天自动隐形！）
    lamp_cone_hlsl = r"""
float v = saturate(UV.y); // 0=紧贴灯头, 1=锥底消散
float3 n = normalize(NormalWS);
float3 camV = normalize(CamVec);
float fresnelSoft = pow(saturate(abs(dot(n, camV))), 2.15);
float topHalo = exp(-v * 11.0) * 1.85;
float shaftFade = smoothstep(0.0, 0.06, v) * pow(1.0 - v, 2.35) * 0.72;
float inTunnel = smoothstep(-4.4, -5.2, WorldPosCm.z * 0.01);
float darkActive = saturate(NightFactor * 1.15 + StormIntensity * 0.68 + RainIntensity * 0.30);
float mistyBoost = 1.0 + saturate(RainIntensity * 0.75 + StormIntensity * 0.55) * 0.65;
float activeGain = max(darkActive * (1.0 - inTunnel), inTunnel * 0.72);
float3 warmLamp = float3(1.00, 0.76, 0.42);
float3 coolTunnel = float3(0.84, 0.92, 1.00);
float3 col = lerp(warmLamp, coolTunnel, inTunnel);
float alpha = fresnelSoft * (topHalo + shaftFade) * activeGain * mistyBoost;
return col * (alpha * 2.4);
"""
    mats["lamp_cone"] = _build_hlsl_material(
        mat_dir, "M_Metro_LampCone", mpc, lamp_cone_hlsl,
        mpc_inputs=("NightFactor", "StormIntensity", "RainIntensity"),
        use_uv=True, use_wp=True, use_wn=True, use_cam_vec=True,
        two_sided=True,
        blend_mode=ue.BlendMode.BLEND_ADDITIVE,
        shading_model=ue.MaterialShadingModel.MSM_UNLIT,
        unlit=True,
    )

    # L) 云岭盘山专用 AAA 三向抗平铺地质岩壁/苔草林坡材质（彻底根治巨型草棒法线伪影与呆板纯绿坡面！）
    mats["touge_mountain"] = _build_touge_mountain_mat(mat_dir, mpc, city_tex)

    # M) 全局高精程序化天空穹顶材质（仅使用成熟验证 MPC 参数 + 分世界 MaterialInstance，彻底杜绝 Python 新建 MPC GUID 失效！）
    mats["sky_dome"] = _build_coastal_skydome_mat(mat_dir, mpc)
    mats["sky_dome_coast"] = _create_world_mi(mat_dir, "MI_Coastal_SkyDome_Coast", mats["sky_dome"], 0.0)
    mats["sky_dome_touge"] = _create_world_mi(mat_dir, "MI_Coastal_SkyDome_Touge", mats["sky_dome"], 1.0)
    mats["sky_dome_metro"] = _create_world_mi(mat_dir, "MI_Coastal_SkyDome_Metro", mats["sky_dome"], 2.0)

    # N) 复用 UE 5.8 Epic 官方 Nubis 生产级 3D 体积云管线（VT_PerlinWorley_Balanced 13.6MB 3D 噪声 + T_CloudPattern/Mask + T_Profile_08 + 内置雷暴云闪）
    # 按三大世界生成独立 MaterialInstanceConstant（各具独特云图坐标、旋转与大气尺度），运行时再由 C++ MID 动态驱动 7 章天时！
    epic_clouds = _build_epic_volumetric_cloud_instances(mat_dir)
    mats["volumetric_cloud"] = epic_clouds["coast"]
    mats["volumetric_cloud_coast"] = epic_clouds["coast"]
    mats["volumetric_cloud_touge"] = epic_clouds["touge"]
    mats["volumetric_cloud_metro"] = epic_clouds["metro"]

    return mats


def _create_world_mi(mat_dir: str, name: str, parent_mat, world_theme: float):
    """创建并保存分世界材质实例，稳定注入 WorldSkyTheme（0=海滨长廊, 1=云岭盘山, 2=繁华都会）。"""
    path = f"{mat_dir}/{name}"
    if ASSETS.does_asset_exist(path):
        mi = ASSETS.load_asset(path)
    else:
        mi = ASSET_TOOLS.create_asset(name, mat_dir, ue.MaterialInstanceConstant, ue.MaterialInstanceConstantFactoryNew())
    LIB.set_material_instance_parent(mi, parent_mat)
    LIB.set_material_instance_scalar_parameter_value(mi, "WorldSkyTheme", float(world_theme))
    LIB.update_material_instance(mi)
    ASSETS.save_asset(path, only_if_is_dirty=False)
    return mi


def _build_touge_mountain_mat(mat_dir: str, mpc, city_tex: dict[str, Any]):
    """构建云岭盘山专用 AAA 山体材质：2K 层理绝壁岩 + 有机苔草腐殖土 + 37° 旋转抗平铺三向映射 + BC5 UnpackNormalMap。"""
    mat, path = _create_or_load_material(mat_dir, "M_Touge_Mountain")
    t_cliff_d = city_tex["T_Alpine_Cliff_D"]
    t_cliff_n = city_tex["T_Alpine_Cliff_N"]
    t_floor_d = city_tex["T_Alpine_ForestFloor_D"]
    t_floor_n = city_tex["T_Alpine_ForestFloor_N"]

    LIB.delete_all_material_expressions(mat)
    _set(mat, "material_domain", ue.MaterialDomain.MD_SURFACE)
    _set(mat, "shading_model", ue.MaterialShadingModel.MSM_DEFAULT_LIT)
    try:
        LIB.set_base_material_usage(mat, ue.MaterialUsage.MATUSAGE_INSTANCED_STATIC_MESHES)
        LIB.set_base_material_usage(mat, ue.MaterialUsage.MATUSAGE_NANITE)
    except Exception:
        pass

    n_cd = _tex_obj(mat, t_cliff_d, -960, -320)
    n_cn = _tex_obj(mat, t_cliff_n, -960, -210)
    n_fd = _tex_obj(mat, t_floor_d, -960, -100)
    n_fn = _tex_obj(mat, t_floor_n, -960, 10)
    n_wp = LIB.create_material_expression(mat, ue.MaterialExpressionWorldPosition, -960, 130)
    n_cp = LIB.create_material_expression(mat, ue.MaterialExpressionCameraPositionWS, -960, 220)
    n_vn = LIB.create_material_expression(mat, ue.MaterialExpressionVertexNormalWS, -960, 310)
    n_sp = _mpc_param(mat, mpc, "SeasonPhase", -960, 410)
    n_sn = _mpc_param(mat, mpc, "SnowCoverage", -960, 490)
    n_rn = _mpc_param(mat, mpc, "RainIntensity", -960, 570)
    n_rw = _mpc_param(mat, mpc, "RoadWetness", -960, 650)
    n_nf = _mpc_param(mat, mpc, "NightFactor", -960, 730)

    hlsl = r"""
struct AlpineUtil
{
    static float Hash21(float2 p)
    {
        float3 p3 = frac(float3(p.x, p.y, p.x) * 0.1031);
        p3 += dot(p3, p3.yzx + 33.33);
        return frac((p3.x + p3.y) * p3.z);
    }

    static float Noise2(float2 p)
    {
        float2 i = floor(p);
        float2 f = frac(p);
        float2 u = f * f * (3.0 - 2.0 * f);
        float a = Hash21(i);
        float b = Hash21(i + float2(1.0, 0.0));
        float c = Hash21(i + float2(0.0, 1.0));
        float d = Hash21(i + float2(1.0, 1.0));
        return lerp(lerp(a, b, u.x), lerp(c, d, u.x), u.y);
    }

    static float2 Rot37(float2 p)
    {
        return float2(p.x * 0.7986 - p.y * 0.6018, p.x * 0.6018 + p.y * 0.7986);
    }
};

float3 wpM = WorldPosCm * 0.01;
float3 wn = normalize(VertexNormalWS);
float3 an = abs(wn);
float3 an2 = an * an;
float3 tw = an2 * an2;
tw /= max(tw.x + tw.y + tw.z, 1e-4);

// 提前计算世界坐标屏幕空间导数，供 [branch] 内 Texture2DSampleGrad 真正硬件跳采且各向异性/Mipmap 100% 精确！
float2 ddxXY = ddx(wpM.xy); float2 ddyXY = ddy(wpM.xy);
float2 ddxXZ = ddx(wpM.xz); float2 ddyXZ = ddy(wpM.xz);
float2 ddxYZ = ddx(wpM.yz); float2 ddyYZ = ddy(wpM.yz);

float camDistM = length(WorldPosCm - CamPosCm) * 0.01;
float nearFade = 1.0 - smoothstep(28.0, 155.0, camDistM);
float midFade  = 1.0 - smoothstep(95.0, 420.0, camDistM);
float farMask  = smoothstep(130.0, 520.0, camDistM);

// 四季权重（春=0, 夏=1, 秋=2, 冬=3）
float localS = fmod(SeasonPhase + 8.0, 4.0);
float wSpr = saturate(1.0 - min(localS, 4.0 - localS));
float wSum = saturate(1.0 - abs(localS - 1.0));
float wAut = saturate(1.0 - abs(localS - 2.0));
float wWin = saturate(1.0 - abs(localS - 3.0));
float wTot = max(wSpr + wSum + wAut + wWin, 1e-4);
wSpr /= wTot; wSum /= wTot; wAut /= wTot; wWin /= wTot;

// 多频有机宏观噪声（驱动植被斑块、山谷深荫、裸岩脊线与远山林冠质感，彻底杜绝单调纯绿！）
float nMacroA = AlpineUtil::Noise2(wpM.xy * 0.0085 + float2(3.7, -5.1));
float nMacroB = AlpineUtil::Noise2(wpM.xy * 0.026 + float2(-11.4, 7.2));
float nPatch  = AlpineUtil::Noise2(wpM.xy * 0.075 + float2(19.2, -14.8));
float nCanopy = AlpineUtil::Noise2(wpM.xy * 0.19 + float2(-7.8, 21.3));
float macroVal = saturate(nMacroA * 0.52 + nMacroB * 0.34 + nPatch * 0.14);
float2 uvWarp = float2(nMacroB - 0.5, nPatch - 0.5) * 0.38;

// 3) 提前计算坡度与植被遮罩，避免纯草坡浪费岩壁采样、纯绝壁浪费地表采样
float strataBreak = AlpineUtil::Noise2(float2(wpM.x * 0.032 + wpM.y * 0.028, wpM.z * 0.085) + uvWarp * 1.4);
float rockVar = saturate(strataBreak * 0.58 + macroVal * 0.42);
float altFactor = saturate((wpM.z - 105.0) / 180.0);
float slopeMod = wn.z + (strataBreak - 0.5) * 0.14 + (nMacroB - 0.5) * 0.12 - altFactor * 0.08;
float vegMask = smoothstep(0.28, 0.48, slopeMod);
float screeBand = saturate(1.0 - abs(slopeMod - 0.38) * 10.5) * 0.22;
float needCliff = (1.0 - vegMask) + screeBand;

// 1) 三向抗平铺风化安山岩/花岗岩绝壁采样（显式导数 + [branch] 真正硬件剪枝，像素画质零损失！）
float sRockA = 0.068;
float sRockB = 0.205;
float2 rXY_A = wpM.xy * sRockA + uvWarp * 0.18;
float2 rXZ_A = wpM.xz * sRockA + uvWarp * 0.18;
float2 rYZ_A = wpM.yz * sRockA + uvWarp * 0.18;
float2 rXY_B = AlpineUtil::Rot37(wpM.xy * sRockB);
float2 rXZ_B = AlpineUtil::Rot37(wpM.xz * sRockB);
float2 rYZ_B = AlpineUtil::Rot37(wpM.yz * sRockB);

float3 cliffCol = float3(0.08, 0.08, 0.08);
[branch] if (needCliff > 0.005)
{
    float3 cliffA = float3(0.0, 0.0, 0.0);
    [branch] if (tw.z > 0.025) cliffA += Texture2DSampleGrad(CliffDiff, CliffDiffSampler, rXY_A, ddxXY * sRockA, ddyXY * sRockA).rgb * tw.z;
    [branch] if (tw.y > 0.025) cliffA += Texture2DSampleGrad(CliffDiff, CliffDiffSampler, rXZ_A, ddxXZ * sRockA, ddyXZ * sRockA).rgb * tw.y;
    [branch] if (tw.x > 0.025) cliffA += Texture2DSampleGrad(CliffDiff, CliffDiffSampler, rYZ_A, ddxYZ * sRockA, ddyYZ * sRockA).rgb * tw.x;
    float3 cliffTex = cliffA;
    [branch] if (midFade > 0.01)
    {
        float3 cliffB = float3(0.0, 0.0, 0.0);
        [branch] if (tw.z > 0.025) cliffB += Texture2DSampleGrad(CliffDiff, CliffDiffSampler, rXY_B, AlpineUtil::Rot37(ddxXY * sRockB), AlpineUtil::Rot37(ddyXY * sRockB)).rgb * tw.z;
        [branch] if (tw.y > 0.025) cliffB += Texture2DSampleGrad(CliffDiff, CliffDiffSampler, rXZ_B, AlpineUtil::Rot37(ddxXZ * sRockB), AlpineUtil::Rot37(ddyXZ * sRockB)).rgb * tw.y;
        [branch] if (tw.x > 0.025) cliffB += Texture2DSampleGrad(CliffDiff, CliffDiffSampler, rYZ_B, AlpineUtil::Rot37(ddxYZ * sRockB), AlpineUtil::Rot37(ddyYZ * sRockB)).rgb * tw.x;
        cliffTex = lerp(cliffA, cliffA * 0.60 + cliffB * 0.45, midFade * 0.85);
    }

    float3 rockSeasonTint =
        float3(0.155, 0.148, 0.138) * wSpr +
        float3(0.165, 0.156, 0.144) * wSum +
        float3(0.195, 0.148, 0.116) * wAut +
        float3(0.135, 0.148, 0.180) * wWin;
    cliffCol = pow(max(cliffTex, 0.005), 1.38) * rockSeasonTint * lerp(0.68, 1.48, rockVar);
    float cliffMoss = smoothstep(0.56, 0.86, nMacroB * 0.65 + nPatch * 0.35) * smoothstep(0.18, 0.58, wn.z) * (1.0 - wWin * 0.75);
    cliffCol = lerp(cliffCol, float3(0.032, 0.088, 0.022), cliffMoss * 0.52);
}

// 2) 三向抗平铺高山苔草/蕨类/森林腐殖土地表采样（纯陡崖跳过）
float sVegA = 0.082;
float sVegB = 0.255;
float2 fXY_A = wpM.xy * sVegA + uvWarp * 0.22;
float2 fXZ_A = wpM.xz * sVegA + uvWarp * 0.22;
float2 fYZ_A = wpM.yz * sVegA + uvWarp * 0.22;
float2 fXY_B = AlpineUtil::Rot37(wpM.xy * sVegB);
float2 fXZ_B = AlpineUtil::Rot37(wpM.xz * sVegB);
float2 fYZ_B = AlpineUtil::Rot37(wpM.yz * sVegB);

float3 humusCol = float3(0.078, 0.056, 0.036) * lerp(0.82, 1.18, nPatch);
float3 vegCol = humusCol;
[branch] if (vegMask > 0.005)
{
    float3 floorA = float3(0.0, 0.0, 0.0);
    [branch] if (tw.z > 0.025) floorA += Texture2DSampleGrad(FloorDiff, FloorDiffSampler, fXY_A, ddxXY * sVegA, ddyXY * sVegA).rgb * tw.z;
    [branch] if (tw.y > 0.025) floorA += Texture2DSampleGrad(FloorDiff, FloorDiffSampler, fXZ_A, ddxXZ * sVegA, ddyXZ * sVegA).rgb * tw.y;
    [branch] if (tw.x > 0.025) floorA += Texture2DSampleGrad(FloorDiff, FloorDiffSampler, fYZ_A, ddxYZ * sVegA, ddyYZ * sVegA).rgb * tw.x;
    float3 floorTex = floorA;
    [branch] if (midFade > 0.01)
    {
        float3 floorB = float3(0.0, 0.0, 0.0);
        [branch] if (tw.z > 0.025) floorB += Texture2DSampleGrad(FloorDiff, FloorDiffSampler, fXY_B, AlpineUtil::Rot37(ddxXY * sVegB), AlpineUtil::Rot37(ddyXY * sVegB)).rgb * tw.z;
        [branch] if (tw.y > 0.025) floorB += Texture2DSampleGrad(FloorDiff, FloorDiffSampler, fXZ_B, AlpineUtil::Rot37(ddxXZ * sVegB), AlpineUtil::Rot37(ddyXZ * sVegB)).rgb * tw.y;
        [branch] if (tw.x > 0.025) floorB += Texture2DSampleGrad(FloorDiff, FloorDiffSampler, fYZ_B, AlpineUtil::Rot37(ddxYZ * sVegB), AlpineUtil::Rot37(ddyYZ * sVegB)).rgb * tw.x;
        floorTex = lerp(floorA, floorA * 0.58 + floorB * 0.46, midFade * 0.85);
    }

    float3 sprDeep = float3(0.024, 0.096, 0.022);
    float3 sprMid  = float3(0.048, 0.156, 0.028);
    float3 sprSun  = float3(0.084, 0.204, 0.038);
    float3 sprVeg  = lerp(lerp(sprDeep, sprMid, smoothstep(0.22, 0.62, macroVal)), sprSun, smoothstep(0.58, 0.88, nMacroB));

    float3 sumDeep = float3(0.018, 0.084, 0.020);
    float3 sumMid  = float3(0.038, 0.138, 0.025);
    float3 sumSun  = float3(0.068, 0.178, 0.032);
    float3 sumVeg  = lerp(lerp(sumDeep, sumMid, smoothstep(0.24, 0.64, macroVal)), sumSun, smoothstep(0.60, 0.90, nMacroB));

    float3 autPine = float3(0.032, 0.084, 0.024);
    float3 autGold = float3(0.260, 0.132, 0.022);
    float3 autRed  = float3(0.245, 0.040, 0.014);
    float3 autVeg  = lerp(lerp(autPine, autGold, smoothstep(0.24, 0.62, nMacroA)), autRed, smoothstep(0.52, 0.84, nMacroB));

    float3 winVeg  = lerp(float3(0.052, 0.078, 0.068), float3(0.140, 0.162, 0.192), smoothstep(0.30, 0.78, macroVal));

    float3 vegPalette = sprVeg * wSpr + sumVeg * wSum + autVeg * wAut + winVeg * wWin;
    float soilPocket = smoothstep(0.72, 0.94, 1.0 - nPatch) * (1.0 - wWin * 0.65) * 0.34;
    vegCol = lerp(floorTex * vegPalette * 1.52, humusCol, soilPocket);

    float canopyDapple = lerp(0.60, 1.26, smoothstep(0.20, 0.82, nCanopy * 0.58 + nPatch * 0.42));
    float sunAspect = saturate(dot(wn.xy, normalize(float2(0.65, -0.76))) * 0.5 + 0.5);
    vegCol *= lerp(1.0, canopyDapple * lerp(0.80, 1.18, sunAspect), farMask * 0.80);
}

float3 screeCol = lerp(cliffCol * 0.92, humusCol * 1.08, 0.45);
float3 finalCol = lerp(cliffCol, vegCol, vegMask);
finalCol = lerp(finalCol, screeCol, screeBand * (1.0 - farMask * 0.55));

// 4) 凛冬积雪覆脊（陡崖裸露深灰绝壁岩，缓坡与山脊覆盖冷白细雪）
float snowLevel = saturate(SnowCoverage * 1.15 + altFactor * SnowCoverage * 0.34 - (1.0 - wWin) * 0.22);
float snowSlope = smoothstep(0.54, 0.82, wn.z + (macroVal - 0.5) * 0.24 + altFactor * 0.16);
float snowMask = saturate(snowSlope * snowLevel);
float3 snowAlbedo = float3(0.52, 0.58, 0.68) * lerp(0.86, 1.08, macroVal);
finalCol = lerp(finalCol, snowAlbedo, snowMask * 0.90);

// 5) 暴雨湿润岩壁压暗与水膜反光
float rainWet = saturate(RainIntensity * 0.95 + RoadWetness * 0.22) * (1.0 - snowMask * 0.85);
finalCol *= lerp(1.0, 0.58, rainWet);

// 6) BC5-Safe UnpackNormalMap 三向法线融合（显式导数 + [branch] 真正硬件剪枝）
float2 cnAxy = float2(0.0, 0.0);
float2 cnBxy = float2(0.0, 0.0);
[branch] if (vegMask < 0.995 || farMask > 0.02)
{
    [branch] if (tw.z > 0.025) cnAxy += UnpackNormalMap(Texture2DSampleGrad(CliffNor, CliffNorSampler, rXY_A, ddxXY * sRockA, ddyXY * sRockA)).xy * tw.z;
    [branch] if (tw.y > 0.025) cnAxy += UnpackNormalMap(Texture2DSampleGrad(CliffNor, CliffNorSampler, rXZ_A, ddxXZ * sRockA, ddyXZ * sRockA)).xy * tw.y;
    [branch] if (tw.x > 0.025) cnAxy += UnpackNormalMap(Texture2DSampleGrad(CliffNor, CliffNorSampler, rYZ_A, ddxYZ * sRockA, ddyYZ * sRockA)).xy * tw.x;
    [branch] if (vegMask < 0.995 && (nearFade > 0.01 || midFade > 0.01))
    {
        [branch] if (tw.z > 0.025) cnBxy += UnpackNormalMap(Texture2DSampleGrad(CliffNor, CliffNorSampler, rXY_B, AlpineUtil::Rot37(ddxXY * sRockB), AlpineUtil::Rot37(ddyXY * sRockB))).xy * tw.z;
        [branch] if (tw.y > 0.025) cnBxy += UnpackNormalMap(Texture2DSampleGrad(CliffNor, CliffNorSampler, rXZ_B, AlpineUtil::Rot37(ddxXZ * sRockB), AlpineUtil::Rot37(ddyXZ * sRockB))).xy * tw.y;
        [branch] if (tw.x > 0.025) cnBxy += UnpackNormalMap(Texture2DSampleGrad(CliffNor, CliffNorSampler, rYZ_B, AlpineUtil::Rot37(ddxYZ * sRockB), AlpineUtil::Rot37(ddyYZ * sRockB))).xy * tw.x;
    }
}
float2 fnAxy = float2(0.0, 0.0);
float2 fnBxy = float2(0.0, 0.0);
[branch] if (vegMask > 0.005)
{
    [branch] if (tw.z > 0.025) fnAxy += UnpackNormalMap(Texture2DSampleGrad(FloorNor, FloorNorSampler, fXY_A, ddxXY * sVegA, ddyXY * sVegA)).xy * tw.z;
    [branch] if (tw.y > 0.025) fnAxy += UnpackNormalMap(Texture2DSampleGrad(FloorNor, FloorNorSampler, fXZ_A, ddxXZ * sVegA, ddyXZ * sVegA)).xy * tw.y;
    [branch] if (tw.x > 0.025) fnAxy += UnpackNormalMap(Texture2DSampleGrad(FloorNor, FloorNorSampler, fYZ_A, ddxYZ * sVegA, ddyYZ * sVegA)).xy * tw.x;
    [branch] if (nearFade > 0.01)
    {
        [branch] if (tw.z > 0.025) fnBxy += UnpackNormalMap(Texture2DSampleGrad(FloorNor, FloorNorSampler, fXY_B, AlpineUtil::Rot37(ddxXY * sVegB), AlpineUtil::Rot37(ddyXY * sVegB))).xy * tw.z;
        [branch] if (tw.y > 0.025) fnBxy += UnpackNormalMap(Texture2DSampleGrad(FloorNor, FloorNorSampler, fXZ_B, AlpineUtil::Rot37(ddxXZ * sVegB), AlpineUtil::Rot37(ddyXZ * sVegB))).xy * tw.y;
        [branch] if (tw.x > 0.025) fnBxy += UnpackNormalMap(Texture2DSampleGrad(FloorNor, FloorNorSampler, fYZ_B, AlpineUtil::Rot37(ddxYZ * sVegB), AlpineUtil::Rot37(ddyYZ * sVegB))).xy * tw.x;
    }
}

float2 rockNxy = cnAxy * (0.72 + 0.18 * farMask) + cnBxy * (0.62 * nearFade + 0.24 * midFade);
float2 vegNxy  = fnAxy * (0.48 * midFade + 0.22) + fnBxy * (0.42 * nearFade) + cnAxy * (0.18 * farMask);
float2 outNxy  = lerp(rockNxy, vegNxy, vegMask);
outNxy = lerp(outNxy, float2(0.0, 0.0), snowMask * 0.55);
OutNormal = normalize(float3(outNxy, 1.0));

float baseR = lerp(0.76 + 0.12 * (1.0 - rockVar), 0.90, vegMask);
baseR = lerp(baseR, 0.60, snowMask);
OutRoughness = clamp(lerp(baseR, lerp(0.24, 0.42, vegMask), rainWet * 0.80), 0.18, 0.96);
return finalCol;
""".strip()

    custom = LIB.create_material_expression(mat, ue.MaterialExpressionCustom, -220, 140)
    custom.set_editor_property("description", "TougeAlpineMountain")
    custom.set_editor_property("output_type", ue.CustomMaterialOutputType.CMOT_FLOAT3)
    _set_custom_io(
        custom,
        (
            "CliffDiff", "CliffNor", "FloorDiff", "FloorNor",
            "WorldPosCm", "CamPosCm", "VertexNormalWS",
            "SeasonPhase", "SnowCoverage", "RainIntensity", "RoadWetness", "NightFactor",
        ),
        (
            ("OutNormal", ue.CustomMaterialOutputType.CMOT_FLOAT3),
            ("OutRoughness", ue.CustomMaterialOutputType.CMOT_FLOAT1),
        ),
    )
    custom.set_editor_property("code", hlsl)

    for src, dst in (
        (n_cd, "CliffDiff"), (n_cn, "CliffNor"), (n_fd, "FloorDiff"), (n_fn, "FloorNor"),
        (n_wp, "WorldPosCm"), (n_cp, "CamPosCm"), (n_vn, "VertexNormalWS"),
        (n_sp, "SeasonPhase"), (n_sn, "SnowCoverage"), (n_rn, "RainIntensity"),
        (n_rw, "RoadWetness"), (n_nf, "NightFactor"),
    ):
        _connect(src, "", custom, dst, f"TougeMtn:{dst}")

    _connect_prop(custom, "return", MP.MP_BASE_COLOR, "TougeMtn:Base")
    _connect_prop(custom, "OutNormal", MP.MP_NORMAL, "TougeMtn:Nor")
    _connect_prop(custom, "OutRoughness", MP.MP_ROUGHNESS, "TougeMtn:Rough")
    _connect_prop(_const1(mat, 0.0, -220, 420), "", MP.MP_METALLIC, "TougeMtn:Met")
    LIB.recompile_material(mat)
    ASSETS.save_asset(path, only_if_is_dirty=False)
    ue.log(f"[Flagship] Built AAA alpine mountain material {path}")
    return mat


def _build_coastal_skydome_mat(mat_dir: str, mpc):
    """构建全局高精程序化天空穹顶材质（is_sky=True）：物理大气 + 高空喷流卷云 + 自阴影立体积云海 + 璀璨星空/银河/明月 + 三世界天际特征。"""
    mat, path = _create_or_load_material(mat_dir, "M_Coastal_SkyDome")
    LIB.delete_all_material_expressions(mat)
    _set(mat, "material_domain", ue.MaterialDomain.MD_SURFACE)
    _set(mat, "shading_model", ue.MaterialShadingModel.MSM_UNLIT)
    _set(mat, "two_sided", True)
    _set(mat, "is_sky", True)

    n_atmo = LIB.create_material_expression(mat, ue.MaterialExpressionSkyAtmosphereViewLuminance, -960, -340)
    n_disk = LIB.create_material_expression(mat, ue.MaterialExpressionSkyAtmosphereLightDiskLuminance, -960, -230)
    try:
        n_disk.set_editor_property("light_index", 0)
    except Exception:
        pass
    n_ldir = LIB.create_material_expression(mat, ue.MaterialExpressionSkyAtmosphereLightDirection, -960, -120)
    try:
        n_ldir.set_editor_property("light_index", 0)
    except Exception:
        pass
    n_cam = LIB.create_material_expression(mat, ue.MaterialExpressionCameraVectorWS, -960, -10)
    n_time = LIB.create_material_expression(mat, ue.MaterialExpressionTime, -960, 45)
    # 仅使用经验证拥有合法 GUID 的基础 MPC 参数（彻底避免新增 MPC 参数零 GUID 导致静默回退默认材质！）
    n_sp = _mpc_param(mat, mpc, "SeasonPhase", -960, 100)
    n_st = _mpc_param(mat, mpc, "StormIntensity", -960, 175)
    n_sn = _mpc_param(mat, mpc, "SnowCoverage", -960, 250)
    n_nf = _mpc_param(mat, mpc, "NightFactor", -960, 325)
    n_fl = _mpc_param(mat, mpc, "LightningFlash", -960, 400)
    n_wt = LIB.create_material_expression(mat, ue.MaterialExpressionScalarParameter, -960, 480)
    n_wt.set_editor_property("parameter_name", "WorldSkyTheme")
    n_wt.set_editor_property("default_value", 0.0)

    hlsl = r"""
struct SkyUtil
{
    static float Hash21(float2 p)
    {
        float3 p3 = frac(float3(p.x, p.y, p.x) * 0.1031);
        p3 += dot(p3, p3.yzx + 33.33);
        return frac((p3.x + p3.y) * p3.z);
    }

    static float Noise2(float2 p)
    {
        float2 i = floor(p);
        float2 f = frac(p);
        float2 u = f * f * (3.0 - 2.0 * f);
        return lerp(
            lerp(Hash21(i), Hash21(i + float2(1.0, 0.0)), u.x),
            lerp(Hash21(i + float2(0.0, 1.0)), Hash21(i + float2(1.0, 1.0)), u.x),
            u.y);
    }

    static float Fbm5(float2 p)
    {
        float v = 0.0;
        float a = 0.50;
        for (int k = 0; k < 5; ++k)
        {
            v += a * Noise2(p);
            p = float2(p.x * 1.62 - p.y * 1.24, p.x * 1.24 + p.y * 1.62) + float2(7.3, -4.1);
            a *= 0.50;
        }
        return v;
    }

    static float StarLayer(float2 uv, float scale, float thr, float t)
    {
        float2 p = uv * scale;
        float2 cell = floor(p);
        float2 f = frac(p) - 0.5;
        float h = Hash21(cell + float2(scale * 0.17, scale * 0.31));
        if (h < thr) return 0.0;
        float2 off = float2(Hash21(cell + float2(13.7, 41.3)), Hash21(cell + float2(29.1, 73.9))) - 0.5;
        float d = length(f - off * 0.58);
        // 锐利针尖星核 + 微柔星芒，还原真实星空摄影质感
        float core = smoothstep(0.115, 0.018, d);
        float halo = smoothstep(0.28, 0.04, d) * 0.22;
        float mag = pow(saturate((h - thr) / max(1.0 - thr, 1e-4)), 1.35);
        float tw = 0.82 + 0.18 * sin(t * (1.4 + h * 3.6) + h * 62.8);
        return (core + halo) * (0.30 + 0.70 * mag) * tw;
    }
};

float3 vDir = normalize(-CamVec);
float3 sDir = normalize(SunDir + float3(0.0, 0.0, 1e-5));
float elev = vDir.z;
float upMask = smoothstep(0.005, 0.072, elev);
float horizonBand = exp(-abs(elev) * 6.4);
float sunDot = saturate(dot(vDir, sDir));
float zenithW = smoothstep(0.04, 0.38, elev);

float storm = saturate(StormIntensity);
float snow  = saturate(SnowCoverage);
float night = saturate(NightFactor);
float flash = saturate(LightningFlash);
// 直接由物理太阳仰角实时推导夕阳权重（sDir.z ∈ 0.04..0.38 对应低空红日，精准无误差！）
float sunset = smoothstep(0.38, 0.08, sDir.z) * smoothstep(-0.10, 0.04, sDir.z) * (1.0 - night * 0.78) * (1.0 - storm * 0.85);

float localS = fmod(SeasonPhase + 8.0, 4.0);
float wSpr = saturate(1.0 - min(localS, 4.0 - localS));
float wSum = saturate(1.0 - abs(localS - 1.0)) * (1.0 - sunset) * (1.0 - storm);
float wAut = saturate(1.0 - abs(localS - 2.0)) * (1.0 - storm);

// 世界主题标识：0=滨海长廊, 1=云岭盘山, 2=繁华都会
float isTouge = 1.0 - saturate(abs(WorldSkyTheme - 1.0));
float isMetro = saturate(WorldSkyTheme - 1.0);
float isCoast = saturate(1.0 - WorldSkyTheme);

// 1) UE5 物理 SkyAtmosphere 基础天空 + 真实太阳圆盘
float3 sky = AtmoViewLum + AtmoSunDisk * (1.0 - night * 0.98) * (1.0 - storm * 0.95);
float lum = max(dot(AtmoViewLum, float3(0.25, 0.55, 0.20)), 65.0);

// 三大世界差异化大气底色（海滨清朗碧青 / 云岭高海拔深邃钴蓝 / 都会微暖暮色天际）
sky *= lerp(float3(1.0, 1.0, 1.0), float3(0.74, 0.90, 1.26), isTouge * zenithW * (1.0 - storm) * (1.0 - night));
sky += float3(0.10, 0.34, 0.54) * (lum * 0.36 * isCoast * horizonBand * (1.0 - night) * (1.0 - storm) * (1.0 - sunset * 0.75));

// 烈日夕阳：深紫罗兰天顶 -> 绯红珊瑚晚霞 -> 熔金地平线，层次分明绝不浑黄一片！
[branch] if (sunset > 0.01)
{
    float3 warmArc = lerp(float3(1.55, 0.30, 0.34), float3(2.25, 0.80, 0.20), pow(sunDot, 1.25));
    sky = lerp(sky, sky * float3(0.42, 0.34, 0.86), zenithW * sunset * 0.68);
    sky += warmArc * (lum * (horizonBand * 0.92 + pow(sunDot, 3.2) * 0.62) * sunset);
}

// 2) 璀璨夜幕：深靛夜空基底 + 三层锐利针尖繁星 + 银河流沙星带 + 精致明月圆盘 + 都会光污染天际晕（仅真夜幕淡入，绝不乱入黄昏夕阳！）
[branch] if (night > 0.42 && elev > -0.02)
{
    float cn = saturate((night - 0.48) / 0.44) * (1.0 - storm * 0.88) * upMask;
    float clarity = lerp(1.15, 1.48, isTouge) * lerp(1.0, 0.72, isMetro);

    float3 nVault = lerp(float3(5.8, 11.2, 27.0), float3(1.5, 3.5, 12.2), zenithW);
    sky = lerp(sky, nVault, saturate((night - 0.42) / 0.50 * 0.88));

    float2 sUV = vDir.xy / (max(elev, 0.02) + 0.26);
    float st1 = SkyUtil::StarLayer(sUV, 32.0, 0.935, TimeSec);
    float st2 = SkyUtil::StarLayer(sUV + float2(0.37, -0.21), 68.0, 0.922, TimeSec * 1.2 + 2.1);
    float st3 = SkyUtil::StarLayer(sUV + float2(-0.61, 0.44), 124.0, 0.912, TimeSec * 0.8 + 5.4);
    float hcol = SkyUtil::Hash21(floor(sUV * 32.0) + float2(7.1, 3.3));
    float3 stTint = lerp(float3(0.74, 0.90, 1.28), float3(1.28, 0.95, 0.66), hcol);
    float3 stars = stTint * (st1 * 760.0 + st2 * 310.0 + st3 * 130.0) * cn * clarity;

    // 淡雅银河星带（带暗尘裂隙与星云辉光，云岭与海滨夜空清晰壮丽）
    float3 mwAxis = normalize(float3(0.42, -0.45, 0.78));
    float mwBand = exp(-pow(dot(vDir, mwAxis) * 2.5, 2.0));
    float mwDust = SkyUtil::Fbm5(sUV * 2.4 + float2(2.3, -1.9));
    float mwRift = 1.0 - smoothstep(0.48, 0.62, SkyUtil::Fbm5(sUV * 5.2 - float2(1.4, 3.1))) * 0.45;
    float mwMask = smoothstep(0.38, 0.68, mwDust) * mwRift * mwBand * smoothstep(0.03, 0.16, elev) * (1.0 - isMetro * 0.75);
    float3 milky = float3(20.0, 32.0, 64.0) * (mwMask * cn * clarity);

    // 真实长焦比例明月圆盘（月海纹理 + 清晰月缘 + 柔和冷银月晕）
    float3 moonDir = normalize(float3(0.92 - isMetro * 0.10, -0.18 + isCoast * 0.34, 0.25 + isMetro * 0.04));
    float mAng = acos(clamp(dot(vDir, moonDir), -1.0, 1.0));
    float mRad = 0.019;
    float mDisk = 1.0 - smoothstep(mRad * 0.88, mRad * 1.04, mAng);
    float mHalo = (exp(-mAng * 12.0) * 55.0 + exp(-mAng * 3.4) * 14.0) * cn;
    float maria = SkyUtil::Fbm5((vDir.yz - moonDir.yz) / max(mRad, 1e-4) * 2.4 + float2(2.3, -1.4));
    float3 mCol = float3(0.95, 0.97, 1.06) * lerp(0.50, 1.16, smoothstep(0.38, 0.64, maria)) * 660.0;

    sky += stars * (1.0 - mDisk) + milky + mCol * (mDisk * cn) + float3(0.48, 0.68, 1.0) * mHalo;

    // 繁华都会低空暖琥珀/霓虹洋红城市光污染天际晕
    if (isMetro > 0.1)
    {
        float cityGlow = exp(-max(elev, 0.0) * 4.8) * smoothstep(-0.04, 0.04, elev);
        sky += float3(46.0, 22.0, 30.0) * (cityGlow * night * isMetro * (1.0 - storm * 0.45));
    }
}

// 3) 雷暴云顶闪电高空散射（云层全权交由 UE5 Epic 官方 3D Nubis VolumetricCloud 渲染，天穹不再叠加任何手绘噪声糊云！）
[branch] if (flash > 0.01)
{
    sky += float3(120.0, 165.0, 260.0) * (flash * (0.35 + 0.65 * zenithW) * upMask);
}

return max(sky, float3(0.0, 0.0, 0.0));
""".strip()

    custom = LIB.create_material_expression(mat, ue.MaterialExpressionCustom, -220, 100)
    custom.set_editor_property("description", "CoastalSkyDome")
    custom.set_editor_property("output_type", ue.CustomMaterialOutputType.CMOT_FLOAT3)
    _set_custom_io(
        custom,
        (
            "AtmoViewLum", "AtmoSunDisk", "SunDir", "CamVec", "TimeSec",
            "SeasonPhase", "StormIntensity", "SnowCoverage", "NightFactor",
            "LightningFlash", "WorldSkyTheme",
        ),
        (),
    )
    custom.set_editor_property("code", hlsl)

    for src, dst in (
        (n_atmo, "AtmoViewLum"), (n_disk, "AtmoSunDisk"), (n_ldir, "SunDir"), (n_cam, "CamVec"), (n_time, "TimeSec"),
        (n_sp, "SeasonPhase"), (n_st, "StormIntensity"), (n_sn, "SnowCoverage"), (n_nf, "NightFactor"),
        (n_fl, "LightningFlash"), (n_wt, "WorldSkyTheme"),
    ):
        _connect(src, "", custom, dst, f"SkyDome:{dst}")

    _connect_prop(custom, "", MP.MP_EMISSIVE_COLOR, "SkyDome:Emiss")
    LIB.recompile_material(mat)
    ASSETS.save_asset(path, only_if_is_dirty=False)
    ue.log(f"[Flagship] Built procedural high-detail sky dome material {path}")
    return mat


def _build_coastal_skydome_mesh(sky_dome_mat):
    """生成高细分数（64×32 段）光滑倒扣天空穹顶网格 SM_Coastal_SkyDome（彻底告别低模天空多边形感）。"""
    mesh_dir = "/Game/Maps/FlagshipShared/Meshes"
    b = UeObjBuilder()
    n_lon = 64
    n_lat = 32
    radius = 100000.0  # 1 km 基准半径，关卡中缩放 220x -> 220 km 无穷天穹
    rings: list[list[tuple[tuple[float, float, float], tuple[float, float], tuple[float, float, float]]]] = []
    for ilat in range(n_lat + 1):
        # 从天顶 (+Z) 覆盖至地平线下 (-15°)，确保任何高山俯视海平线绝无漏底！
        phi = (ilat / float(n_lat)) * (math.pi * 0.585)
        sp = math.sin(phi)
        cp = math.cos(phi)
        row = []
        for ilon in range(n_lon + 1):
            theta = (ilon / float(n_lon)) * (2.0 * math.pi)
            ct = math.cos(theta)
            st = math.sin(theta)
            nx, ny, nz = sp * ct, sp * st, cp
            pos = (nx * radius, ny * radius, nz * radius)
            uv = (ilon / float(n_lon), ilat / float(n_lat))
            # 朝内法线
            row.append((pos, uv, (-nx, -ny, -nz)))
        rings.append(row)

    for ilat in range(n_lat):
        for ilon in range(n_lon):
            p00, u00, n00 = rings[ilat][ilon]
            p10, u10, n10 = rings[ilat + 1][ilon]
            p11, u11, n11 = rings[ilat + 1][ilon + 1]
            p01, u01, n01 = rings[ilat][ilon + 1]
            b.add_quad("sky_dome", p00, p01, p11, p10, u00, u01, u11, u10, n00, n01, n11, n10)

    with tempfile.TemporaryDirectory(prefix="skydome_obj_") as tmp:
        f_sky = Path(tmp) / "SM_Coastal_SkyDome.obj"
        b.write(f_sky)
        sm = _import_obj_mesh(f_sky, mesh_dir, "SM_Coastal_SkyDome", {"sky_dome": sky_dome_mat})
    ue.log(f"[Flagship] Built smooth high-poly sky dome mesh {mesh_dir}/SM_Coastal_SkyDome")
    return sm


def _build_epic_volumetric_cloud_instances(mat_dir: str) -> dict[str, Any]:
    """基于 UE 5.8 Epic 官方 Nubis 生产级体积云（m_SimpleVolumetricCloud_Inst）为三大世界生成独立材质实例。

    直接复用引擎内置 13.6 MB 3D Perlin-Worley 体积噪声（VT_PerlinWorley_Balanced）、10 MB 气象格局图
    （T_CloudPattern）、8.3 MB 有机云团遮罩（T_CloudMask）、垂直云型剖面（T_Profile_08）与内置雷暴云闪，
    每个世界拥有独立的大气尺度与气象图偏移旋转，并由 C++ 运行时 MID 驱动 7 章天时平滑演化。
    """
    epic_parent = ue.load_asset("/Engine/EngineSky/VolumetricClouds/m_SimpleVolumetricCloud_Inst")
    if epic_parent is None:
        raise RuntimeError("[Flagship] 缺少 UE 5.8 官方体积云母实例 /Engine/EngineSky/VolumetricClouds/m_SimpleVolumetricCloud_Inst")

    world_specs = {
        # 海滨山海长廊：开阔信风海洋积云带
        "coast": ("MI_Coastal_VolCloud_Coast", 195.0, ue.LinearColor(0.12, 0.18, 0.05, 0.0)),
        # 云岭盘山绝壁：紧凑立体高山雕塑积云
        "touge": ("MI_Coastal_VolCloud_Touge", 148.0, ue.LinearColor(0.38, 0.62, 0.28, 0.0)),
        # 繁华都会立交：高空舒展都市天际云幕
        "metro": ("MI_Coastal_VolCloud_Metro", 220.0, ue.LinearColor(0.71, 0.24, 0.64, 0.0)),
    }
    out: dict[str, Any] = {}
    for key, (name, scale_km, placement) in world_specs.items():
        path = f"{mat_dir}/{name}"
        if ASSETS.does_asset_exist(path):
            mi = ASSETS.load_asset(path)
        else:
            mi = ASSET_TOOLS.create_asset(name, mat_dir, ue.MaterialInstanceConstant, ue.MaterialInstanceConstantFactoryNew())
        LIB.set_material_instance_parent(mi, epic_parent)
        LIB.set_material_instance_scalar_parameter_value(mi, "Layout_CloudGlobalScale", float(scale_km))
        LIB.set_material_instance_scalar_parameter_value(mi, "Cloud_GlobalCoverage", -0.07)
        LIB.set_material_instance_scalar_parameter_value(mi, "Cloud_GlobalDensity", 0.022)
        LIB.set_material_instance_scalar_parameter_value(mi, "StormClouds", 0.0)
        LIB.set_material_instance_vector_parameter_value(mi, "Layout_GlobalTexturePlacement", placement)
        LIB.set_material_instance_vector_parameter_value(mi, "Cloud_AlbedoColor", ue.LinearColor(0.98, 0.99, 1.00, 0.50))
        LIB.set_material_instance_vector_parameter_value(mi, "Layout_CloudType", ue.LinearColor(1.00, 0.22, 0.82, 2.00))
        LIB.update_material_instance(mi)
        ASSETS.save_asset(path, only_if_is_dirty=False)
        out[key] = mi
        ue.log(f"[Flagship] Built Epic Nubis VolumetricCloud MI {path} (scale={scale_km} km)")
    return out


# ---------------------------------------------------------------------------
# 3. 通用基础大气光照套件（与 FourSeasons -4 EV 写实光照 100% 同步）
# ---------------------------------------------------------------------------


def spawn_dynamic_atmosphere_rig(
    pp_mat,
    *,
    sky_dome_mesh=None,
    sky_dome_mat=None,
    cloud_mat=None,
    fog_z_cm: float = 0.0,
) -> None:
    """在当前新建空关卡中生成标准动态天时光照、高精天空穹顶、3D 动态体积云与分帧实时天光系统（零卡顿）。"""
    # 1) DirectionalLight（Sun）— 显式关键字参数防 UE5 Python (roll, pitch, yaw) 顺序误填
    sun = ACTORS.spawn_actor_from_class(ue.DirectionalLight, ue.Vector(0, 0, 5000), ue.Rotator(roll=0.0, pitch=-32.0, yaw=-126.0))
    sun.set_actor_label("SunLight")
    lc = sun.light_component
    lc.set_editor_property("mobility", ue.ComponentMobility.MOVABLE)
    lc.set_editor_property("intensity", 4400.0)
    lc.set_editor_property("use_temperature", True)
    lc.set_editor_property("temperature", 6100.0)
    lc.set_editor_property("atmosphere_sun_light", True)
    lc.set_editor_property("cast_shadows", True)
    lc.set_editor_property("dynamic_shadow_distance_movable_light", 18000.0)
    lc.set_editor_property("dynamic_shadow_cascades", 3)

    # 2) SkyAtmosphere
    sky_atmo = ACTORS.spawn_actor_from_class(ue.SkyAtmosphere, ue.Vector(0, 0, 0), ue.Rotator(0, 0, 0))
    sky_atmo.set_actor_label("SkyAtmosphere")

    # 2b) 高精程序化天空穹顶（优先采用 UE5 官方全封闭光滑球体 /Engine/EngineSky/SM_SkySphere 1000x = 40.96 km 完美包围视野！）
    engine_sky_sphere = ue.load_asset("/Engine/EngineSky/SM_SkySphere")
    use_sky_mesh = engine_sky_sphere if engine_sky_sphere is not None else sky_dome_mesh
    use_sky_scale = (1000.0, 1000.0, 1000.0) if engine_sky_sphere is not None else (42.0, 42.0, 42.0)
    if use_sky_mesh is not None:
        dome_act = _spawn_static_mesh_actor(
            use_sky_mesh,
            "CoastalSkyDome",
            loc=(0.0, 0.0, 0.0),
            scale=use_sky_scale,
            cast_shadow=False,
        )
        if sky_dome_mat is not None:
            dome_act.static_mesh_component.set_material(0, sky_dome_mat)

    # 3) SkyLight（启用分帧实时天光捕获，根治 RecaptureSky 卡顿！）
    sky_light = ACTORS.spawn_actor_from_class(ue.SkyLight, ue.Vector(0, 0, 4000), ue.Rotator(0, 0, 0))
    sky_light.set_actor_label("SkyLight")
    slc = sky_light.light_component
    slc.set_editor_property("mobility", ue.ComponentMobility.MOVABLE)
    slc.set_editor_property("source_type", ue.SkyLightSourceType.SLS_CAPTURED_SCENE)
    slc.set_editor_property("real_time_capture", True)
    slc.set_editor_property("cubemap_resolution", 128)
    slc.set_editor_property("intensity", 2.2)

    # 4) VolumetricCloud（Epic Nubis 生产级 3D 体积云：真实大气 2.6 km 云底 / 6.2 km 云厚 / 120 km 视距 + 逐采样大气透射）
    vcloud = ACTORS.spawn_actor_from_class(ue.VolumetricCloud, ue.Vector(0, 0, 0), ue.Rotator(0, 0, 0))
    vcloud.set_actor_label("VolumetricCloud")
    vcc = vcloud.get_component_by_class(ue.VolumetricCloudComponent)
    if vcc is not None:
        if cloud_mat is not None:
            vcc.set_editor_property("material", cloud_mat)
        vcc.set_editor_property("layer_bottom_altitude", 2.65)
        vcc.set_editor_property("layer_height", 5.8)
        vcc.set_editor_property("tracing_max_distance", 85.0)
        vcc.set_editor_property("view_sample_count_scale", 1.0)
        try:
            vcc.set_editor_property("use_per_sample_atmospheric_light_transmittance", True)
        except Exception:
            pass

    # 5) ExponentialHeightFog（盘山地图部署于深谷底部 Z=-1800 cm，自然凝聚山谷雾气、绝不切穿路面！）
    fog = ACTORS.spawn_actor_from_class(ue.ExponentialHeightFog, ue.Vector(0, 0, fog_z_cm), ue.Rotator(0, 0, 0))
    fog.set_actor_label("HeightFog")
    fc = fog.component
    fc.set_editor_property("fog_density", 0.013 if fog_z_cm < -100.0 else 0.012)
    fc.set_editor_property("fog_height_falloff", 0.095 if fog_z_cm < -100.0 else 0.18)
    fc.set_editor_property("start_distance", 8500.0 if fog_z_cm < -100.0 else 16000.0)
    fc.set_editor_property("fog_max_opacity", 0.56 if fog_z_cm < -100.0 else 0.42)

    # 6) PostProcessVolume（不覆盖曝光，统一由 CareerBridgeGameMode 物理相机 ISO100/125/f2.75 标定）
    ppv = ACTORS.spawn_actor_from_class(ue.PostProcessVolume, ue.Vector(0, 0, 0), ue.Rotator(0, 0, 0))
    ppv.set_actor_label("GlobalPostProcess")
    ppv.set_editor_property("unbound", True)
    settings = ppv.get_editor_property("settings")
    settings.set_editor_property("override_bloom_intensity", True)
    settings.set_editor_property("bloom_intensity", 0.28)
    if pp_mat is not None:
        wb = ue.WeightedBlendable(weight=1.0, object=pp_mat)
        settings.set_editor_property("weighted_blendables", ue.WeightedBlendables(array=[wb]))
    ppv.set_editor_property("settings", settings)


def _open_clean_level(map_path: str) -> None:
    """安全新建或清空重写目标关卡，避免 new_level 在已有空关卡时静默失败。"""
    if ASSETS.does_asset_exist(map_path):
        ok = LEVELS.load_level(map_path)
        if not ok:
            raise RuntimeError(f"[Flagship] 加载已有滞留关卡失败: {map_path}")
        for a in list(ACTORS.get_all_level_actors()):
            cls = a.get_class().get_name()
            if cls not in ("WorldSettings", "Brush", "DefaultPhysicsVolume"):
                try:
                    ACTORS.destroy_actor(a)
                except Exception:
                    pass
    else:
        ok = LEVELS.new_level(map_path)
        if not ok:
            raise RuntimeError(f"[Flagship] 新建关卡失败: {map_path}")


def _spawn_static_mesh_actor(mesh, label: str, loc=(0.0, 0.0, 0.0), rot=(0.0, 0.0, 0.0), scale=(1.0, 1.0, 1.0), cast_shadow: bool = True):
    act = ACTORS.spawn_actor_from_class(
        ue.StaticMeshActor,
        ue.Vector(loc[0], loc[1], loc[2]),
        ue.Rotator(rot[0], rot[1], rot[2]),
    )
    act.set_actor_label(label)
    smc = act.static_mesh_component
    smc.set_static_mesh(mesh)
    smc.set_editor_property("cast_shadow", bool(cast_shadow))
    smc.set_collision_enabled(ue.CollisionEnabled.NO_COLLISION)
    act.set_actor_scale3d(ue.Vector(scale[0], scale[1], scale[2]))
    return act


def _spawn_hism_actor(
    label: str,
    mesh,
    materials: list[Any],
    transforms: list[ue.Transform],
    cull_end_cm: int = 38000,
    wpo_disable_cm: int = 10500,
    cast_shadow: bool = True,
):
    if not transforms or mesh is None:
        return None
    act = ACTORS.spawn_actor_from_class(ue.Actor, ue.Vector(0, 0, 0), ue.Rotator(0, 0, 0))
    act.set_actor_label(label)
    comp = None
    try:
        subobj = ue.get_engine_subsystem(ue.SubobjectDataSubsystem)
        handles = subobj.k2_gather_subobject_data_for_instance(act)
        if handles:
            params = ue.AddNewSubobjectParams(
                parent_handle=handles[0],
                new_class=ue.HierarchicalInstancedStaticMeshComponent,
                blueprint_context=None,
            )
            subobj.add_new_subobject(params)
            comps = act.get_components_by_class(ue.HierarchicalInstancedStaticMeshComponent)
            if comps:
                comp = comps[0]
    except Exception:
        comp = None
    if comp is not None:
        comp.set_static_mesh(mesh)
        for idx, m in enumerate(materials):
            if m is not None:
                comp.set_material(idx, m)
        comp.set_collision_enabled(ue.CollisionEnabled.NO_COLLISION)
        comp.set_editor_property("cast_shadow", bool(cast_shadow))
        comp.set_editor_property("instance_start_cull_distance", int(cull_end_cm * 0.72))
        comp.set_editor_property("instance_end_cull_distance", int(cull_end_cm))
        try:
            comp.set_editor_property("world_position_offset_disable_distance", int(wpo_disable_cm))
        except Exception:
            pass
        try:
            comp.set_editor_property("affect_distance_field_lighting", False)
            if not cast_shadow:
                comp.set_editor_property("affect_dynamic_indirect_lighting", False)
        except Exception:
            pass
        comp.add_instances(transforms, False)
        return act

    # 兜底：若当前 UE 版本未暴露 SubobjectDataSubsystem，则抽稀生成 StaticMeshActor 并严格保留阴影/WPO/剔除设置
    ACTORS.destroy_actor(act)
    stride = max(1, len(transforms) // 260)
    for k, tf in enumerate(transforms[::stride]):
        sa = ACTORS.spawn_actor_from_class(ue.StaticMeshActor, tf.translation, tf.rotation.rotator())
        sa.set_actor_label(f"{label}_{k:03d}")
        sa.set_actor_scale3d(tf.scale3d)
        smc = sa.static_mesh_component
        smc.set_static_mesh(mesh)
        for idx, m in enumerate(materials):
            if m is not None:
                smc.set_material(idx, m)
        smc.set_collision_enabled(ue.CollisionEnabled.NO_COLLISION)
        smc.set_editor_property("cast_shadow", bool(cast_shadow))
        smc.set_editor_property("ld_max_draw_distance", float(cull_end_cm))
        try:
            smc.set_editor_property("world_position_offset_disable_distance", int(wpo_disable_cm))
        except Exception:
            pass
    return None


# ---------------------------------------------------------------------------
# 4. 建造旗舰图 #2：云岭盘山绝壁 (/Game/Maps/MountainTouge/MountainTouge)
#    采用与《神力科莎 / GT7》同级的「沿道路样条挤压 7 环连续带状山崖（Ribbon）+ 外环 360° 群峰」架构：
#    1. 彻底抛弃粗粒度直角网格强套弯道（零 5 m 假灰平切台、零三角面冒入车道、零明洞墙脚漏绿草）；
#    2. 双侧 2 m 步长连续 7 环带状山体（d = 6.02..29.2 m < R_min 38.2 m，数学零自交）+ 3D 真实弧长 UV（零竖直拉伸条纹）；
#    3. 内侧混凝土 U 形排水侧沟 + 紧凑 1.50 m 2K 花岗岩护脚挡土墙，无缝直连带状山崖与明洞顶棚；
#    4. 全线两段靠山斜顶防落石明洞均采用 0 cm 紧贴水沟内墙 + 1.15 m 斜顶 + 洞门端墙与翼墙 + 宽阔通透山谷视野；
#    5. 100% 竖直分层高山樱花林海、灌木草花与嵌壁岩块，急弯导向牌精准锚于挡墙顶面或临谷护栏外侧，彻底零穿模。
# ---------------------------------------------------------------------------


def _smoothstep01(x: float) -> float:
    t = max(0.0, min(1.0, x))
    return t * t * (3.0 - 2.0 * t)


def _ridged_alpine_noise(xm: float, ym: float) -> float:
    """4 阶山脊多频分形噪声（尖锐岩脊与冲沟质感，取代光滑圆馒头山包）。"""
    r1 = 1.0 - abs(math.sin(xm * 0.0085 + ym * 0.0062) * math.cos(xm * 0.0054 - ym * 0.0091))
    r2 = 1.0 - abs(math.sin((xm * 1.18 - ym * 0.72) * 0.019 + 0.7))
    r3 = 1.0 - abs(math.cos((xm * 0.84 + ym * 1.24) * 0.041 - 1.3))
    r4 = 1.0 - abs(math.sin((xm * 1.45 + ym * 0.96) * 0.082 + 2.1))
    return 22.0 * (r1 * r1 - 0.45) + 10.5 * (r2 * r2 - 0.45) + 4.8 * (r3 * r3 - 0.45) + 2.0 * (r4 - 0.5)


def _alpine_massif_z(xm: float, ym: float) -> float:
    """贴合云岭环山路真实走向的主峰群 + 开阔观景山谷 + 360° 远景雪岭高程场（米）。"""
    # 1) 北部主峰正居两段防落石明洞内侧 (330, 975)，令两段明洞右侧(+right)天然紧靠 268 m 巍峨岩峰
    p_main = 268.0 * math.exp(-(((xm - 330.0) / 210.0) ** 2 + ((ym - 975.0) / 165.0) ** 2))
    # 东中林海副峰位于下山发卡弯内侧，南西保留宽阔阳光山谷（告别明洞左侧窄灰沟！）
    p_east = 148.0 * math.exp(-(((xm - 455.0) / 185.0) ** 2 + ((ym - 445.0) / 195.0) ** 2))
    p_ne = 195.0 * math.exp(-(((xm - 500.0) / 205.0) ** 2 + ((ym - 1010.0) / 185.0) ** 2))
    massif = max(p_main, p_ne, p_east) + 0.18 * (p_main + p_east) * 0.5

    # 2) 明洞 #1 南西外侧开阔观景谷地（半径 260x195 m 舒展缓谷，视野贯通下层山道与远山！）
    south_basin = -34.0 * math.exp(-(((xm - 215.0) / 255.0) ** 2 + ((ym - 635.0) / 195.0) ** 2))

    # 3) 外环自然下切深谷（令外侧发卡弯与山脊线拥有 80–150 m 俯瞰深谷视野）
    rc = math.hypot((xm - 365.0) / 560.0, (ym - 535.0) / 680.0)
    gorge_drop = -58.0 * math.exp(-((rc - 1.22) / 0.45) ** 2)

    # 4) 1.0..1.7 km 远景 360° 连绵高山峻岭天际线
    far_t = max(0.0, min(1.0, (rc - 1.40) / 0.72))
    ang = math.atan2(ym - 535.0, xm - 365.0)
    far_ridge_profile = (
        185.0
        + 95.0 * (1.0 - abs(math.sin(ang * 3.5 + 0.6)))
        + 55.0 * (1.0 - abs(math.cos(ang * 7.0 - 1.1)))
    )
    far_peaks = far_t * far_t * (3.0 - 2.0 * far_t) * far_ridge_profile

    return -10.0 + massif + south_basin + gorge_drop + far_peaks + _ridged_alpine_noise(xm, ym)


def _build_warped_axis(core_lo: float, core_hi: float, far_lo: float, far_hi: float, n_core: int, n_wing: int) -> list[float]:
    """生成路网核心区均匀加密、外围远山平滑展开至 ~1.7 km 的非均匀坐标轴。"""
    left = []
    for k in range(n_wing):
        t = 1.0 - (k / float(n_wing))
        left.append(core_lo - (core_lo - far_lo) * (t ** 1.85))
    core = [core_lo + (core_hi - core_lo) * (k / float(n_core - 1)) for k in range(n_core)]
    right = []
    for k in range(1, n_wing + 1):
        t = k / float(n_wing)
        right.append(core_hi + (far_hi - core_hi) * (t ** 1.85))
    return left + core + right


def _bisect_bracket(axis: list[float], val: float) -> tuple[int, float]:
    n = len(axis)
    if val <= axis[0]:
        return 0, 0.0
    if val >= axis[-1]:
        return n - 2, 1.0
    lo, hi = 0, n - 1
    while lo + 1 < hi:
        mid = (lo + hi) // 2
        if axis[mid] <= val:
            lo = mid
        else:
            hi = mid
    span = max(1e-6, axis[lo + 1] - axis[lo])
    return lo, (val - axis[lo]) / span


def build_mountain_touge_world(shared_mats: dict[str, Any], sky_dome_mesh=None) -> None:
    ue.log("[Flagship] Building Flagship #2: MountainTouge (AAA 样条带状绝壁山崖 × 水密靠山明洞 × 樱花林海)...")
    road = build_mountain_touge_road()
    _write_ue_spline_csv(road, SPLINES_DIR / "MountainTouge.csv")

    pts = road.points
    n = len(pts)
    frames = [road_frame_ue(p) for p in pts]
    hw_cm = road.asphalt_half_width * 100.0      # 460 cm
    rail_cm = road.rail_half_width * 100.0       # 545 cm

    # 识别全部连续 rock_gallery 区段（本图共 2 段：idx 499..639 与 812..889）
    gallery_runs: list[tuple[int, int]] = []
    g_open = -1
    for i, p in enumerate(pts):
        if p.zone == "rock_gallery" and g_open < 0:
            g_open = i
        elif p.zone != "rock_gallery" and g_open >= 0:
            gallery_runs.append((g_open, i - 1))
            g_open = -1
    if g_open >= 0:
        gallery_runs.append((g_open, n - 1))
    gallery_starts = {a for a, _ in gallery_runs}
    gallery_ends = {b for _, b in gallery_runs}

    # 计算平滑的 gallery_blend[i] ∈ [0, 1]（洞内 1.0，洞口前后 14 桩号=28 m 平滑过渡，令山崖自然包覆洞门！）
    gallery_blend = [0.0] * n
    gallery_dist_stations = [999] * n
    for i in range(n):
        if pts[i].zone == "rock_gallery":
            gallery_blend[i] = 1.0
            gallery_dist_stations[i] = 0
        else:
            best = 999
            for a, b in gallery_runs:
                d_a = min((a - i) % n, (i - a) % n)
                d_b = min((b - i) % n, (i - b) % n)
                best = min(best, d_a, d_b)
            gallery_dist_stations[i] = best
            if best <= 14:
                gallery_blend[i] = _smoothstep01(1.0 - best / 14.0)

    # 预计算全线连续切坡倾向 cut_bias[i] ∈ [-1, +1]（+1=右侧靠山/左侧临谷；-1=左侧靠山/右侧临谷）
    raw_cut: list[float] = []
    for i, p in enumerate(pts):
        if gallery_blend[i] > 0.0:
            raw_cut.append(1.0)
        else:
            hr = math.radians(p.heading)
            rx, ry = math.cos(hr), math.sin(hr)
            z_pos = _alpine_massif_z(p.x + rx * 38.0, p.y + ry * 38.0)
            z_neg = _alpine_massif_z(p.x - rx * 38.0, p.y - ry * 38.0)
            raw_cut.append(max(-1.0, min(1.0, (z_pos - z_neg) / 26.0)))
    cut_bias = list(raw_cut)
    for _ in range(10):
        nxt = [0.0] * n
        for i in range(n):
            acc = 0.0
            for d in range(-6, 7):
                acc += cut_bias[(i + d) % n]
            nxt[i] = acc / 13.0
        cut_bias = nxt
    for i in range(n):
        if gallery_blend[i] > 0.0:
            cut_bias[i] = max(cut_bias[i], gallery_blend[i])
    cut_side = [1.0 if cb >= 0.0 else -1.0 for cb in cut_bias]

    def _side_cut_weight(idx: int, side: float) -> float:
        """某桩号某侧的连续靠山切坡权重 cw ∈ [0, 1]（彻底消除左右换坡时的硬断头）。"""
        cw = max(0.0, min(1.0, side * cut_bias[idx] * 1.45))
        if side > 0.0:
            cw = max(cw, gallery_blend[idx])
        return cw

    def _toe_wall_height_cm(cw: float) -> float:
        """紧凑真实的 1.48 m 高山石砌坡脚挡土墙高度（厘米），随 cw 平滑起落，绝不拉 5 m 灰平台！"""
        return 132.0 * _smoothstep01((cw - 0.14) / 0.42)

    # A) 精确道路工程横断面：4K 沥青 + 连续双侧边沟/碎石肩/紧凑 2K 石砌护脚挡墙/临崖重力石墙 + 零漏缝斜顶防落石明洞 + 零穿模导向牌与凸面镜
    b_road = UeObjBuilder()
    b_struct = UeObjBuilder()

    for i in range(n):
        j = (i + 1) % n
        c0, f0, r0, u0 = frames[i]
        c1, f1, r1, u1 = frames[j]
        s0 = pts[i].s
        s1 = pts[j].s if j > i else road.total_length
        in_gallery = pts[i].zone == "rock_gallery"
        in_gallery_next = pts[j].zone == "rock_gallery"

        v_asp0, v_asp1 = _wrap_uv_seg(s0, s1, 60.0, 0.1)
        v_con0, v_con1 = _wrap_uv_seg(s0, s1, 16.0, 0.25)
        u_sw0, u_sw1 = _wrap_uv_seg(s0, s1, 16.8, 1.0 / 4.2)
        u_fw0, u_fw1 = _wrap_uv_seg(s0, s1, 19.2, 1.0 / 4.8)

        # 1) 双车道 4K 实拍磨损山道沥青路面（±4.60 m）
        pL0 = _v_add(c0, _v_scale(r0, -hw_cm))
        pR0 = _v_add(c0, _v_scale(r0, +hw_cm))
        pL1 = _v_add(c1, _v_scale(r1, -hw_cm))
        pR1 = _v_add(c1, _v_scale(r1, +hw_cm))
        b_road.add_quad("touge_asphalt", pL0, pR0, pR1, pL1, (0.0, v_asp0), (1.0, v_asp0), (1.0, v_asp1), (0.0, v_asp1), u0, u0, u1, u1)

        # 2) 双侧连续路缘工程（每侧均由连续 cw 驱动，零换坡断缝、零 5.6 m 假灰平台、零护栏穿石墙！）
        for side in (-1.0, 1.0):
            cw0 = _side_cut_weight(i, side)
            cw1 = _side_cut_weight(j, side)
            wh0 = _toe_wall_height_cm(cw0)
            wh1 = _toe_wall_height_cm(cw1)
            gb0 = gallery_blend[i] if side > 0.0 else 0.0
            gb1 = gallery_blend[j] if side > 0.0 else 0.0
            is_gal_cliff = (in_gallery and side > 0.0)
            is_gal_valley = (in_gallery and side < 0.0)

            # 2a) 460..532 cm：靠山侧自动下凹成真实混凝土 U 形排水侧沟，临谷侧自动平滑过渡为平顺路缘带
            dip0 = -13.0 * cw0
            dip1 = -13.0 * cw1
            lip0 = 16.0 * cw0
            lip1 = 16.0 * cw1
            g0_a = _v_add(c0, _v_scale(r0, side * hw_cm))
            g1_a = _v_add(c1, _v_scale(r1, side * hw_cm))
            g0_b = _v_add(_v_add(c0, _v_scale(r0, side * (hw_cm + 16.0))), _v_scale(u0, dip0))
            g1_b = _v_add(_v_add(c1, _v_scale(r1, side * (hw_cm + 16.0))), _v_scale(u1, dip1))
            g0_c = _v_add(_v_add(c0, _v_scale(r0, side * (hw_cm + 56.0))), _v_scale(u0, dip0))
            g1_c = _v_add(_v_add(c1, _v_scale(r1, side * (hw_cm + 56.0))), _v_scale(u1, dip1))
            g0_d = _v_add(_v_add(c0, _v_scale(r0, side * (hw_cm + 72.0))), _v_scale(u0, lip0))
            g1_d = _v_add(_v_add(c1, _v_scale(r1, side * (hw_cm + 72.0))), _v_scale(u1, lip1))
            b_road.add_quad("concrete", g0_a, g0_b, g1_b, g1_a, (0.0, v_con0), (0.25, v_con0), (0.25, v_con1), (0.0, v_con1), u0, u0, u1, u1)
            b_road.add_quad("concrete", g0_b, g0_c, g1_c, g1_b, (0.25, v_con0), (0.75, v_con0), (0.75, v_con1), (0.25, v_con1), u0, u0, u1, u1)
            n_lip = _v_norm(_v_add(_v_scale(r0, -side * cw0), u0))
            b_road.add_quad("concrete", g0_c, g0_d, g1_d, g1_c, (0.75, v_con0), (1.0, v_con0), (1.0, v_con1), (0.75, v_con1), n_lip, n_lip, n_lip, n_lip)

            # 2b) 532..610 cm：明洞靠山侧由水密混凝土内墙直立 532 cm 封死；洞外靠山侧为紧凑 1.48 m 2K 花岗岩护脚挡墙+34 cm 压顶；临谷侧为 4K 碎石肩+18 m 深临崖重力石墙！
            if not is_gal_cliff:
                # 连续路肩基带（532..608 cm），挡墙拔起时位于挡墙后方作为基底，临谷侧直接成为真实碎石路肩
                sh0 = _v_add(_v_add(c0, _v_scale(r0, side * 608.0)), _v_scale(u0, -4.0 * (1.0 - cw0) + lip0))
                sh1 = _v_add(_v_add(c1, _v_scale(r1, side * 608.0)), _v_scale(u1, -4.0 * (1.0 - cw1) + lip1))
                b_road.add_quad("gravel", g0_d, sh0, sh1, g1_d, (0.0, v_con0), (1.0, v_con0), (1.0, v_con1), (0.0, v_con1), u0, u0, u1, u1)

                # 临谷侧（或非高切坡侧）：18 m 深 2K 浆砌块石临崖重力挡土墙，深扎山谷杜绝路基悬空
                if min(cw0, cw1) < 0.65:
                    vb0 = _v_add((sh0[0], sh0[1], sh0[2] - 1800.0), _v_scale(r0, side * 290.0))
                    vb1 = _v_add((sh1[0], sh1[1], sh1[2] - 1800.0), _v_scale(r1, side * 290.0))
                    n_fill = _v_norm(_v_add(_v_scale(r0, side), _v_scale(u0, 0.16)))
                    b_road.add_quad("stone_wall", sh0, vb0, vb1, sh1, (u_fw0, 0.0), (u_fw0, 3.8), (u_fw1, 3.8), (u_fw1, 0.0), n_fill, n_fill, n_fill, n_fill)

                # 靠山侧紧凑 2K 花岗岩坡脚挡土墙（最高 1.48 m，顶宽仅 34 cm 压顶，后缘 608 cm 直接 0 cm 咬合带状山崖！）
                if max(wh0, wh1) > 4.0:
                    # 临近明洞洞口 10 桩号(20 m)时，随 gallery_blend 平滑抬升成建筑级混凝土洞口翼墙直连 7.40 m 洞门！
                    wing0 = _smoothstep01((gb0 - 0.15) / 0.85)
                    wing1 = _smoothstep01((gb1 - 0.15) / 0.85)
                    h_top0 = lip0 + wh0 * (1.0 - wing0) + (725.0 - lip0) * wing0
                    h_top1 = lip1 + wh1 * (1.0 - wing1) + (725.0 - lip1) * wing1
                    mat_w = "concrete" if max(wing0, wing1) > 0.35 else "stone_wall"
                    b_in0 = _v_add(_v_add(c0, _v_scale(r0, side * 552.0)), _v_scale(u0, lip0))
                    b_in1 = _v_add(_v_add(c1, _v_scale(r1, side * 552.0)), _v_scale(u1, lip1))
                    t_in0 = _v_add(_v_add(c0, _v_scale(r0, side * (552.0 + 22.0 * (1.0 - wing0)))), _v_scale(u0, h_top0))
                    t_in1 = _v_add(_v_add(c1, _v_scale(r1, side * (552.0 + 22.0 * (1.0 - wing1)))), _v_scale(u1, h_top1))
                    t_out0 = _v_add(_v_add(c0, _v_scale(r0, side * 612.0)), _v_scale(u0, h_top0))
                    t_out1 = _v_add(_v_add(c1, _v_scale(r1, side * 612.0)), _v_scale(u1, h_top1))
                    n_wall = _v_norm(_v_add(_v_scale(r0, -side), _v_scale(u0, 0.16)))
                    b_road.add_quad("concrete", g0_d, b_in0, b_in1, g1_d, (0.0, v_con0), (0.3, v_con0), (0.3, v_con1), (0.0, v_con1), u0, u0, u1, u1)
                    b_road.add_quad(mat_w, b_in0, t_in0, t_in1, b_in1, (u_sw0, 0.0), (u_sw0, max(0.25, h_top0 / 260.0)), (u_sw1, max(0.25, h_top1 / 260.0)), (u_sw1, 0.0), n_wall, n_wall, n_wall, n_wall)
                    b_road.add_quad("concrete", t_in0, t_out0, t_out1, t_in1, (0.0, v_con0), (0.45, v_con0), (0.45, v_con1), (0.0, v_con1), u0, u0, u1, u1)

            # 2c) 4K 镀锌双波钢护栏：仅布置于临谷与缓坡侧（cw < 0.28 且非明洞临谷矮墙段），杜绝护栏插进靠山石墙！
            if not is_gal_cliff and not is_gal_valley and cw0 < 0.28 and cw1 < 0.28:
                g_lo0 = _v_add(_v_add(c0, _v_scale(r0, side * rail_cm)), _v_scale(u0, 44.0))
                g_hi0 = _v_add(_v_add(c0, _v_scale(r0, side * rail_cm)), _v_scale(u0, 86.0))
                g_lo1 = _v_add(_v_add(c1, _v_scale(r1, side * rail_cm)), _v_scale(u1, 44.0))
                g_hi1 = _v_add(_v_add(c1, _v_scale(r1, side * rail_cm)), _v_scale(u1, 86.0))
                n_in = _v_scale(r0, -side)
                n_out = _v_scale(r0, side)
                b_road.add_quad("steel", g_lo0, g_hi0, g_hi1, g_lo1, (0, s0 * 0.25), (1, s0 * 0.25), (1, s1 * 0.25), (0, s1 * 0.25), n_in, n_in, n_in, n_in)
                b_road.add_quad("steel", g_hi0, g_lo0, g_lo1, g_hi1, (0, s0 * 0.25), (1, s0 * 0.25), (1, s1 * 0.25), (0, s1 * 0.25), n_out, n_out, n_out, n_out)
                if i % 2 == 0:
                    post_ctr = _v_add(_v_add(c0, _v_scale(r0, side * (rail_cm + 10.0))), _v_scale(u0, 40.0))
                    b_road.add_box_oriented("steel", post_ctr, f0, r0, u0, 12.0, 14.0, 92.0)
                if i % 12 == 0 and abs(pts[i].bank_deg) < 3.0 and cw0 < 0.10:
                    pole_b = _v_add(c0, _v_scale(r0, side * (rail_cm + 18.0)))
                    b_struct.add_cylinder_prism("steel", pole_b, _v_add(pole_b, _v_scale(u0, 118.0)), 3.2, 3.0, sides=6)
                    b_struct.add_cylinder_prism("mirror_orange", _v_add(pole_b, _v_scale(u0, 118.0)), _v_add(pole_b, _v_scale(u0, 152.0)), 3.4, 3.4, sides=6)

        # 3) 两段水密零漏缝斜顶钢筋混凝土防落石明洞（右侧内墙紧贴 532 cm 排水沟外沿并深扎至 -150 cm，彻底杜绝绿草条！）
        if in_gallery:
            cs_g = 1.0
            vs_g = -1.0
            h_cliff = 625.0     # 靠山侧净高 6.25 m
            h_valley = 535.0    # 临谷侧净高 5.35 m
            slab_t = 115.0      # 1.15 m 厚抗冲击钢筋混凝土斜顶
            off_c = hw_cm + 72.0          # 532.0 cm —— 与混凝土 U 形排水沟外沿 0.00 cm 严密齐平！
            off_v = -(rail_cm + 50.0)     # -595.0 cm —— 临谷防撞矮墙与观景列柱线

            bc0 = _v_add(_v_add(c0, _v_scale(r0, off_c)), _v_scale(u0, h_cliff))
            bv0 = _v_add(_v_add(c0, _v_scale(r0, off_v)), _v_scale(u0, h_valley))
            bc1 = _v_add(_v_add(c1, _v_scale(r1, off_c)), _v_scale(u1, h_cliff))
            bv1 = _v_add(_v_add(c1, _v_scale(r1, off_v)), _v_scale(u1, h_valley))
            tc0, tv0 = _v_add(bc0, _v_scale(u0, slab_t)), _v_add(bv0, _v_scale(u0, slab_t))
            tc1, tv1 = _v_add(bc1, _v_scale(u1, slab_t)), _v_add(bv1, _v_scale(u1, slab_t))
            nu0 = _v_scale(u0, -1.0)
            if in_gallery_next:
                b_struct.add_quad("concrete", bc0, bv0, bv1, bc1, (0, v_con0), (1, v_con0), (1, v_con1), (0, v_con1), nu0, nu0, nu0, nu0)
                b_struct.add_quad("concrete", tc0, tv0, tv1, tc1, (0, v_con0), (1, v_con0), (1, v_con1), (0, v_con1), u0, u0, u1, u1)
                b_struct.add_quad("concrete", bv0, tv0, tv1, bv1, (0, v_con0), (1, v_con0), (1, v_con1), (0, v_con1), _v_scale(r0, vs_g), _v_scale(r0, vs_g), _v_scale(r1, vs_g), _v_scale(r1, vs_g))

                # 靠山侧整墙从 -150 cm 深扎直达 +625 cm 顶板底，0.00 cm 接缝彻底封死漏绿！
                wb0 = _v_add(_v_add(c0, _v_scale(r0, off_c)), _v_scale(u0, -150.0))
                wb1 = _v_add(_v_add(c1, _v_scale(r1, off_c)), _v_scale(u1, -150.0))
                b_struct.add_quad("concrete", wb0, bc0, bc1, wb1, (v_con0, 0.0), (v_con0, 1.4), (v_con1, 1.4), (v_con1, 0.0), _v_scale(r0, -cs_g), _v_scale(r0, -cs_g), _v_scale(r1, -cs_g), _v_scale(r1, -cs_g))
                # 顶板后缘向山体侧延展 90 cm 与带状山崖内环 k=0 (d=5.85 m, z=+7.30 m) 严丝合缝
                tc_back0 = _v_add(_v_add(tc0, _v_scale(r0, 95.0)), _v_scale(u0, 14.0))
                tc_back1 = _v_add(_v_add(tc1, _v_scale(r1, 95.0)), _v_scale(u1, 14.0))
                b_struct.add_quad("concrete", tc0, tc_back0, tc_back1, tc1, (0, v_con0), (0.6, v_con0), (0.6, v_con1), (0, v_con1), u0, u0, u1, u1)

                # 临谷侧 1.08 m 厚重混凝土防撞矮墙（向下延伸至 -80 cm 紧锁路基）
                pw_lo0 = _v_add(_v_add(c0, _v_scale(r0, off_v)), _v_scale(u0, -80.0))
                pw_lo1 = _v_add(_v_add(c1, _v_scale(r1, off_v)), _v_scale(u1, -80.0))
                pw_hi0 = _v_add(_v_add(c0, _v_scale(r0, off_v)), _v_scale(u0, 108.0))
                pw_hi1 = _v_add(_v_add(c1, _v_scale(r1, off_v)), _v_scale(u1, 108.0))
                pw_out_hi0 = _v_add(pw_hi0, _v_scale(r0, vs_g * 48.0))
                pw_out_hi1 = _v_add(pw_hi1, _v_scale(r1, vs_g * 48.0))
                pw_out_lo0 = _v_add(pw_lo0, _v_scale(r0, vs_g * 48.0))
                pw_out_lo1 = _v_add(pw_lo1, _v_scale(r1, vs_g * 48.0))
                b_struct.add_quad("concrete", pw_lo0, pw_hi0, pw_hi1, pw_lo1, (0, v_con0), (1, v_con0), (1, v_con1), (0, v_con1), _v_scale(r0, -vs_g), _v_scale(r0, -vs_g), _v_scale(r1, -vs_g), _v_scale(r1, -vs_g))
                b_struct.add_quad("concrete", pw_hi0, pw_out_hi0, pw_out_hi1, pw_hi1, (0, v_con0), (1, v_con0), (1, v_con1), (0, v_con1), u0, u0, u1, u1)
                b_struct.add_quad("concrete", pw_out_hi0, pw_out_lo0, pw_out_lo1, pw_out_hi1, (0, v_con0), (1, v_con0), (1, v_con1), (0, v_con1), _v_scale(r0, vs_g), _v_scale(r0, vs_g), _v_scale(r1, vs_g), _v_scale(r1, vs_g))

            # 每 10 m 一根粗壮临谷混凝土立柱 + 承重横梁 + 靠山内壁暖白壁灯
            if i % 5 == 0:
                col_ctr = _v_add(_v_add(c0, _v_scale(r0, off_v + vs_g * 16.0)), _v_scale(u0, h_valley * 0.5))
                b_struct.add_box_oriented("concrete", col_ctr, f0, r0, u0, 95.0, 105.0, h_valley + 40.0)
                beam_ctr = _v_add(_v_add(c0, _v_scale(r0, 0.5 * (off_c + off_v))), _v_scale(u0, 0.5 * (h_cliff + h_valley) - 24.0))
                b_struct.add_box_oriented("concrete", beam_ctr, f0, r0, u0, 62.0, abs(off_c - off_v) + 45.0, 58.0)
                lamp_ctr = _v_add(_v_add(c0, _v_scale(r0, off_c - cs_g * 14.0)), _v_scale(u0, 445.0))
                b_struct.add_box_oriented("steel", lamp_ctr, f0, r0, u0, 145.0, 22.0, 28.0)
                b_struct.add_sign_quad("lightstrip", _v_add(lamp_ctr, _v_scale(r0, -cs_g * 13.0)), _v_scale(r0, -cs_g), u0, 130.0, 18.0)

            # 两段明洞全部 4 个出入口均加筑厚重洞门端墙与 2K 反光限高带
            if i in gallery_starts or i in gallery_ends:
                head_ctr = _v_add(_v_add(c0, _v_scale(r0, 0.5 * (off_c + off_v))), _v_scale(u0, 0.5 * (h_cliff + h_valley) + 65.0))
                b_struct.add_box_oriented("concrete", head_ctr, f0, r0, u0, 130.0, abs(off_c - off_v) + 120.0, 155.0)
                face_dir = _v_scale(f0, -1.0) if i in gallery_starts else f0
                b_struct.add_sign_quad("chevron", _v_add(_v_add(head_ctr, _v_scale(face_dir, 68.0)), _v_scale(u0, -28.0)), face_dir, u0, 500.0, 62.0, (0.0, 0.0, 1.0, 1.0))

        # 4) 急弯外侧 2K 黄黑导向牌与盲弯广角凸面镜（严守：距明洞洞口 >= 20 m，靠山侧直接锚于挡土墙压顶之上，100% 零穿模！）
        if gallery_dist_stations[i] > 10 and abs(pts[i].bank_deg) >= 3.0 and i % 8 == 0:
            outer_side = 1.0 if pts[i].bank_deg > 0 else -1.0
            outer_cw = _side_cut_weight(i, outer_side)
            wall_h = _toe_wall_height_cm(outer_cw)
            if wall_h > 10.0:
                # 锚固在紧凑石砌挡墙 34 cm 混凝土压顶正上方，标牌 100% 清晰立于挡墙上方、绝不穿墙！
                base_z = 16.0 * outer_cw + wall_h - 6.0
                lat_off = outer_side * 586.0
                pole_h = 98.0
                sign_z = 112.0
            else:
                base_z = -12.0
                lat_off = outer_side * (rail_cm + 34.0)
                pole_h = 152.0
                sign_z = 168.0
            sign_base = _v_add(_v_add(c0, _v_scale(r0, lat_off)), _v_scale(u0, base_z))
            sign_ctr = _v_add(sign_base, _v_scale(u0, sign_z))
            b_struct.add_cylinder_prism("steel", sign_base, _v_add(sign_base, _v_scale(u0, pole_h)), 6.0, 5.5, sides=8)
            b_struct.add_box_oriented("steel", sign_ctr, f0, r0, u0, 10.0, 160.0, 90.0)
            uv_r = (0.0, 0.0, 1.0, 1.0) if outer_side < 0 else (1.0, 0.0, 0.0, 1.0)
            b_struct.add_sign_quad("chevron", _v_add(sign_ctr, _v_scale(f0, -6.5)), _v_scale(f0, -1.0), u0, 154.0, 82.0, uv_r)

        if gallery_dist_stations[i] > 12 and abs(pts[i].bank_deg) >= 3.6 and i % 32 == 12:
            outer_side = 1.0 if pts[i].bank_deg > 0 else -1.0
            outer_cw = _side_cut_weight(i, outer_side)
            wall_h = _toe_wall_height_cm(outer_cw)
            base_z = (16.0 * outer_cw + wall_h - 6.0) if wall_h > 10.0 else -12.0
            lat_off = outer_side * (588.0 if wall_h > 10.0 else (rail_cm + 40.0))
            m_base = _v_add(_v_add(c0, _v_scale(r0, lat_off)), _v_scale(u0, base_z))
            m_top = _v_add(m_base, _v_scale(u0, 215.0 if wall_h > 10.0 else 285.0))
            b_struct.add_cylinder_prism("steel", m_base, m_top, 5.5, 4.8, sides=8)
            b_struct.add_cylinder_prism("mirror_orange", _v_add(m_top, _v_scale(f0, -14.0)), _v_add(m_top, _v_scale(f0, +10.0)), 45.0, 43.0, sides=12)
            b_struct.add_sign_quad("mirror_glass", _v_add(m_top, _v_scale(f0, -11.0)), _v_scale(f0, -1.0), u0, 72.0, 72.0)

    # 5) 两处临崖观景停车港湾（半山观景台 s≈740 m & 山顶云岭垭口观景台 s≈1940 m）
    for look_s in (740.0, 1940.0):
        li = min(range(n), key=lambda k: abs(pts[k].s - look_s))
        lc, lf, lr, lu = frames[li]
        vs = -cut_side[li]
        deck_ctr = _v_add(_v_add(lc, _v_scale(lr, vs * (rail_cm + 275.0))), _v_scale(lu, -12.0))
        b_struct.add_box_oriented("stone_wall", _v_add(deck_ctr, _v_scale((0, 0, 1), -700.0)), lf, lr, (0, 0, 1), 1850.0, 440.0, 1400.0)
        b_struct.add_box_oriented("concrete", deck_ctr, lf, lr, (0, 0, 1), 1860.0, 450.0, 32.0)
        rail_out = _v_add(deck_ctr, _v_scale(lr, vs * 205.0))
        for rz in (55.0, 102.0):
            ra = _v_add(_v_add(rail_out, _v_scale(lf, -890.0)), _v_scale((0, 0, 1), rz))
            rb = _v_add(_v_add(rail_out, _v_scale(lf, +890.0)), _v_scale((0, 0, 1), rz))
            b_struct.add_cylinder_prism("steel", ra, rb, 3.8, 3.8, sides=6)
        for pk in range(-4, 5):
            pp0 = _v_add(rail_out, _v_scale(lf, pk * 220.0))
            b_struct.add_cylinder_prism("steel", pp0, _v_add(pp0, (0, 0, 108.0)), 4.5, 4.5, sides=6)

    # 6) 山道起终点双柱钢桁架拱门（s = 0）
    c0, f0, r0, u0 = frames[0]
    for side in (-1.0, 1.0):
        base = _v_add(c0, _v_scale(r0, side * (rail_cm + 85.0)))
        b_struct.add_cylinder_prism("steel", base, _v_add(base, _v_scale(u0, 680.0)), 22.0, 18.0, sides=8)
    b_struct.add_box_oriented("steel", _v_add(c0, _v_scale(u0, 650.0)), f0, r0, u0, 48.0, (rail_cm + 100.0) * 2.0, 95.0)

    # B) 核心架构升级：
    #    1) 背景宏大地貌网 SM_Touge_Terrain（152×164）：在距路 <= 19.5 m 走廊内严锁于路基下 -10.5 m（绝不可能冒入路面或明洞），
    #       在 19.5..27.5 m 区间平滑过渡至 100% 真实 _alpine_massif_z，形成 360° 1.7 km 高山峡谷与远山天际线；
    #    2) 沿道路样条每 2 m 挤压的 7 环高密度连续带状山崖/山谷地形 SM_Touge_VergeCliffs（d = 6.02..29.2 m）：
    #       内环 0.00 cm 严密咬合石砌挡土墙压顶、明洞斜顶后沿与临崖石墙，外环 23.8..29.2 m 无缝焊入背景山体，
    #       并采用 3D 真实坡面弧长 UV，100% 根除假灰平切平台、明洞绿条与陡壁竖直拉伸！
    b_terrain = UeObjBuilder()
    xs_cd = [p.x for p in pts]
    ys_cd = [p.y for p in pts]
    core_min_x, core_max_x = min(xs_cd) - 90.0, max(xs_cd) + 90.0
    core_min_y, core_max_y = min(ys_cd) - 90.0, max(ys_cd) + 90.0
    xs_grid = _build_warped_axis(core_min_x, core_max_x, core_min_x - 860.0, core_max_x + 860.0, n_core=112, n_wing=20)
    ys_grid = _build_warped_axis(core_min_y, core_max_y, core_min_y - 860.0, core_max_y + 860.0, n_core=124, n_wing=20)
    gx_n, gy_n = len(xs_grid), len(ys_grid)

    sparse_info: list[tuple[float, float, float, float, float, float, str]] = []
    for idx in range(0, n, 2):
        p = pts[idx]
        hr = math.radians(p.heading)
        sparse_info.append((p.x, p.y, p.z, math.cos(hr), math.sin(hr), cut_bias[idx], p.zone))

    grid_z: list[list[float]] = []
    for iy, ym in enumerate(ys_grid):
        row: list[float] = []
        for ix, xm in enumerate(xs_grid):
            best_d2 = 1e18
            near_pz = 0.0
            for rec in sparse_info:
                dx = xm - rec[0]
                dy = ym - rec[1]
                d2 = dx * dx + dy * dy
                if d2 < best_d2:
                    best_d2 = d2
                    near_pz = rec[2]
            dist = math.sqrt(best_d2)
            nat_z = _alpine_massif_z(xm, ym)
            if dist <= 16.5:
                # 路网 16.5 m 走廊内严锁 -9.5 m，彻底交给沿路样条带状山崖接管，数学保证零穿模！
                z_m = min(nat_z, near_pz - 9.5)
            elif dist < 24.5:
                sm = _smoothstep01((dist - 16.5) / 8.0)
                z_lo = min(nat_z, near_pz - 9.5)
                z_m = z_lo * (1.0 - sm) + nat_z * sm
            else:
                z_m = nat_z
            row.append(z_m)
        grid_z.append(row)

    grid_n: list[list[tuple[float, float, float]]] = []
    for iy in range(gy_n):
        row_n: list[tuple[float, float, float]] = []
        iy0 = max(0, iy - 1)
        iy1 = min(gy_n - 1, iy + 1)
        span_y = max(1e-3, ys_grid[iy1] - ys_grid[iy0])
        for ix in range(gx_n):
            ix0 = max(0, ix - 1)
            ix1 = min(gx_n - 1, ix + 1)
            span_x = max(1e-3, xs_grid[ix1] - xs_grid[ix0])
            dz_dx_cd = (grid_z[iy][ix1] - grid_z[iy][ix0]) / span_x
            dz_dy_cd = (grid_z[iy1][ix] - grid_z[iy0][ix]) / span_y
            row_n.append(_v_norm((-dz_dy_cd, -dz_dx_cd, 1.0)))
        grid_n.append(row_n)

    def sample_terrain_z_and_slope(xm: float, ym: float) -> tuple[float, float]:
        ix, tx = _bisect_bracket(xs_grid, xm)
        iy, ty = _bisect_bracket(ys_grid, ym)
        z00, z10 = grid_z[iy][ix], grid_z[iy][ix + 1]
        z01, z11 = grid_z[iy + 1][ix], grid_z[iy + 1][ix + 1]
        zm = (z00 * (1.0 - tx) + z10 * tx) * (1.0 - ty) + (z01 * (1.0 - tx) + z11 * tx) * ty
        nz = (
            (grid_n[iy][ix][2] * (1.0 - tx) + grid_n[iy][ix + 1][2] * tx) * (1.0 - ty)
            + (grid_n[iy + 1][ix][2] * (1.0 - tx) + grid_n[iy + 1][ix + 1][2] * tx) * ty
        )
        return zm, nz

    for iy in range(gy_n - 1):
        ym0, ym1 = ys_grid[iy], ys_grid[iy + 1]
        v0, v1 = ym0 * 0.045, ym1 * 0.045
        for ix in range(gx_n - 1):
            xm0, xm1 = xs_grid[ix], xs_grid[ix + 1]
            u0_t, u1_t = xm0 * 0.045, xm1 * 0.045
            p00 = cd_to_ue(xm0, ym0, grid_z[iy][ix])
            p10 = cd_to_ue(xm1, ym0, grid_z[iy][ix + 1])
            p11 = cd_to_ue(xm1, ym1, grid_z[iy + 1][ix + 1])
            p01 = cd_to_ue(xm0, ym1, grid_z[iy + 1][ix])
            n00, n10 = grid_n[iy][ix], grid_n[iy][ix + 1]
            n11, n01 = grid_n[iy + 1][ix + 1], grid_n[iy + 1][ix]
            b_terrain.add_quad(
                "mountain", p00, p01, p11, p10,
                (u0_t, v0), (u0_t, v1), (u1_t, v1), (u1_t, v0),
                n00, n01, n11, n10,
            )

    # 2) 构建双侧沿路样条挤压的 7 环带状山崖/山谷网 SM_Touge_VergeCliffs（数学保证 R_min=38.2 m > 29.2 m 零自交！）
    b_ribbon = UeObjBuilder()
    ribbon_d_base = (6.04, 8.2, 11.1, 14.7, 19.0, 24.0, 29.2)
    n_rings = len(ribbon_d_base)
    # 缓存全部 (xm, ym, zm, nz, side, cw) 供后续植被/岩块 100% 精准贴地摆放！
    ribbon_samples: list[tuple[float, float, float, float, float, float, int]] = []

    for side in (-1.0, 1.0):
        # 生成 (n × n_rings) 物理坐标 (xm, ym, zm) 与 UE5 厘米坐标
        rib_cd: list[list[tuple[float, float, float]]] = []
        rib_ue: list[list[tuple[float, float, float]]] = []
        rib_v_arc: list[list[float]] = []

        for i in range(n):
            p = pts[i]
            hr = math.radians(p.heading)
            rx, ry = math.cos(hr), math.sin(hr)
            cw = _side_cut_weight(i, side)
            vw = 1.0 - cw
            wh_m = _toe_wall_height_cm(cw) * 0.01
            gb = gallery_blend[i] if side > 0.0 else 0.0
            wing = _smoothstep01((gb - 0.15) / 0.85)
            # 靠山侧内缘精准锚在紧凑石墙压顶(z=lip+wh)或明洞斜顶后缘(z=7.34 m)；临谷侧埋在 604 cm 路肩下方 -0.35 m
            z_cut_anchor = p.z + 0.16 * cw + wh_m * (1.0 - wing) + (7.30 - 0.16 * cw) * wing - 0.05
            z_val_anchor = p.z - 0.35
            z0 = z_val_anchor * vw + z_cut_anchor * cw

            row_cd: list[tuple[float, float, float]] = []
            row_ue: list[tuple[float, float, float]] = []
            row_v: list[float] = []
            acc_v = 0.0
            for k, d_nom in enumerate(ribbon_d_base):
                # 明洞顶棚处 k=0 稍向内收至 5.88 m，严密压在 627 cm 顶板延展翼之上
                d = (5.88 if (k == 0 and wing > 0.5) else d_nom)
                xm = p.x + side * rx * d
                ym = p.y + side * ry * d
                nat_z = _alpine_massif_z(xm, ym)
                bg_z, _ = sample_terrain_z_and_slope(xm, ym)

                if k == 0:
                    zm = z0
                else:
                    dd = d - ribbon_d_base[0]
                    # 靠山侧：自然 42°–54° 绝壁岩坡平滑接往主峰，叠加多频岩脊微起伏（彻底告别光板斜坡！）
                    cut_slope = 0.96 + 0.34 * wing
                    crag_hi = _ridged_alpine_noise(xm, ym) * 0.36
                    crag_rib = (math.sin(xm * 0.19 + ym * 0.14) * math.cos(xm * 0.11 - ym * 0.21)) * 0.55
                    crag = (crag_hi + crag_rib) * _smoothstep01(dd / 8.5)
                    z_cut_target = max(nat_z, z0 + dd * cut_slope)
                    z_cut_k = min(z_cut_target, z0 + dd * (cut_slope + 0.28)) + crag
                    # 临谷侧：舒展 26°–34° 森林山谷斜坡自然汇入深谷
                    z_val_target = min(nat_z, p.z - 12.0) if p.z > 24.0 else nat_z
                    z_val_k = max(z_val_target, z0 - dd * 0.58)
                    z_local = z_val_k * vw + z_cut_k * cw
                    # 外三环 (k=4,5,6 -> d=19..29.2 m) 平滑焊入精确背景山体高程 bg_z（最外环贴合 -0.08 m 杜绝阶梯阴影）
                    outer_t = _smoothstep01((d - 14.5) / 14.7)
                    zm = z_local * (1.0 - outer_t) + bg_z * outer_t
                    if k == n_rings - 1:
                        zm = bg_z - 0.08
                row_cd.append((xm, ym, zm))
                row_ue.append(cd_to_ue(xm, ym, zm))
                if k > 0:
                    px_c, py_c, pz_c = row_cd[k - 1]
                    acc_v += math.sqrt((xm - px_c) ** 2 + (ym - py_c) ** 2 + (zm - pz_c) ** 2) * 0.055
                row_v.append(acc_v)
            rib_cd.append(row_cd)
            rib_ue.append(row_ue)
            rib_v_arc.append(row_v)

        # 沿样条循环轻微平滑 k=1..4 高程，消除弯道内侧微折痕
        for _ in range(2):
            sm_cd = [list(r) for r in rib_cd]
            for i in range(n):
                ip = (i - 1) % n
                inxt = (i + 1) % n
                for k in range(1, n_rings - 1):
                    xm, ym, zm = rib_cd[i][k]
                    zm_avg = 0.25 * rib_cd[ip][k][2] + 0.50 * zm + 0.25 * rib_cd[inxt][k][2]
                    sm_cd[i][k] = (xm, ym, zm_avg)
            rib_cd = sm_cd
        for i in range(n):
            for k in range(n_rings):
                rib_ue[i][k] = cd_to_ue(*rib_cd[i][k])

        # 计算精确 3D 叉积顶点法线（全部朝上 +Z，平滑驱动草地/苔岩/悬崖/积雪材质过渡）
        rib_n: list[list[tuple[float, float, float]]] = []
        for i in range(n):
            ip = (i - 1) % n
            inxt = (i + 1) % n
            row_n: list[tuple[float, float, float]] = []
            for k in range(n_rings):
                k0 = max(0, k - 1)
                k1 = min(n_rings - 1, k + 1)
                ps0, ps1 = rib_ue[ip][k], rib_ue[inxt][k]
                pr0, pr1 = rib_ue[i][k0], rib_ue[i][k1]
                ts = (ps1[0] - ps0[0], ps1[1] - ps0[1], ps1[2] - ps0[2])
                tr = (pr1[0] - pr0[0], pr1[1] - pr0[1], pr1[2] - pr0[2])
                # 叉积并确保指向天空 (+Z)
                nx = ts[1] * tr[2] - ts[2] * tr[1]
                ny = ts[2] * tr[0] - ts[0] * tr[2]
                nz = ts[0] * tr[1] - ts[1] * tr[0]
                if nz < 0.0:
                    nx, ny, nz = -nx, -ny, -nz
                nv = _v_norm((nx, ny, nz))
                row_n.append(nv)
                if k in (1, 2, 3, 4, 5):
                    xm, ym, zm = rib_cd[i][k]
                    ribbon_samples.append((xm, ym, zm, nv[2], side, _side_cut_weight(i, side), i))
            rib_n.append(row_n)

        # 输出双侧带状山崖三角面（真实 3D 弧长 UV，周期 180 m 折返，永不拉花！）
        for i in range(n):
            j = (i + 1) % n
            s0 = pts[i].s
            s1 = pts[j].s if j > i else road.total_length
            u_r0, u_r1 = _wrap_uv_seg(s0, s1, 180.0, 0.055)
            for k in range(n_rings - 1):
                p00 = rib_ue[i][k]
                p01 = rib_ue[i][k + 1]
                p11 = rib_ue[j][k + 1]
                p10 = rib_ue[j][k]
                n00, n01 = rib_n[i][k], rib_n[i][k + 1]
                n11, n10 = rib_n[j][k + 1], rib_n[j][k]
                v00, v01 = rib_v_arc[i][k], rib_v_arc[i][k + 1]
                v11, v10 = rib_v_arc[j][k + 1], rib_v_arc[j][k]
                if side > 0.0:
                    b_ribbon.add_quad("mountain", p00, p01, p11, p10, (u_r0, v00), (u_r0, v01), (u_r1, v11), (u_r1, v10), n00, n01, n11, n10)
                else:
                    b_ribbon.add_quad("mountain", p00, p10, p11, p01, (u_r0, v00), (u_r1, v10), (u_r1, v11), (u_r0, v01), n00, n10, n11, n01)

    # 加载共享四季地形/4K 碎石/植被与真实树皮材质
    m_mtn = ASSETS.load_asset(f"{FS_MAT_DIR}/M_FourSeasons_Mountain")
    m_gravel = ASSETS.load_asset(f"{FS_MAT_DIR}/M_FourSeasons_Gravel")
    m_rock = ASSETS.load_asset(f"{FS_MAT_DIR}/M_FourSeasons_HeroRock")
    m_oak_bark = ASSETS.load_asset(f"{COAST_ROOT}/Materials/M_HeroOakBark")
    m_shrub_bark = ASSETS.load_asset(f"{COAST_ROOT}/Materials/M_ShrubBark")
    m_shrub_leaf = ASSETS.load_asset(f"{COAST_ROOT}/Materials/M_ShrubLeaf")
    m_grass_f = ASSETS.load_asset(f"{FS_MAT_DIR}/M_FourSeasons_GrassFescue")
    m_grass_r = ASSETS.load_asset(f"{FS_MAT_DIR}/M_FourSeasons_GrassRye")
    m_flower = ASSETS.load_asset(f"{FS_MAT_DIR}/M_FourSeasons_Wildflower")
    m_oak0 = ASSETS.load_asset(f"{FS_MAT_DIR}/M_FourSeasons_OakLeaf0")
    m_oak1 = ASSETS.load_asset(f"{FS_MAT_DIR}/M_FourSeasons_OakLeaf1")
    m_oak2 = ASSETS.load_asset(f"{FS_MAT_DIR}/M_FourSeasons_OakLeaf2")
    m_pp = ASSETS.load_asset(FS_PP_MAT_PATH)

    mesh_dir = f"{TOUGE_ROOT}/Meshes"
    with tempfile.TemporaryDirectory(prefix="touge_obj_") as tmp:
        tdir = Path(tmp)
        f_road = tdir / "SM_Touge_Road.obj"
        f_struct = tdir / "SM_Touge_Structures.obj"
        f_terr = tdir / "SM_Touge_Terrain.obj"
        f_rib = tdir / "SM_Touge_VergeCliffs.obj"
        b_road.write(f_road)
        b_struct.write(f_struct)
        b_terrain.write(f_terr)
        b_ribbon.write(f_rib)

        sm_road = _import_obj_mesh(f_road, mesh_dir, "SM_Touge_Road", {
            "touge_asphalt": shared_mats["touge_asphalt"],
            "gravel": m_gravel or shared_mats["concrete"],
            "concrete": shared_mats["concrete"],
            "stone_wall": shared_mats["stone_wall"],
            "steel": shared_mats["steel"],
        })
        sm_struct = _import_obj_mesh(f_struct, mesh_dir, "SM_Touge_Structures", {
            "concrete": shared_mats["concrete"],
            "stone_wall": shared_mats["stone_wall"],
            "steel": shared_mats["steel"],
            "chevron": shared_mats["chevron"],
            "lightstrip": shared_mats["lightstrip"],
            "mirror_orange": shared_mats["mirror_orange"],
            "mirror_glass": shared_mats["mirror_glass"],
        })
        m_touge_mtn = shared_mats.get("touge_mountain") or m_mtn or shared_mats["concrete"]
        sm_terr = _import_obj_mesh(f_terr, mesh_dir, "SM_Touge_Terrain", {
            "mountain": m_touge_mtn,
        })
        sm_rib = _import_obj_mesh(f_rib, mesh_dir, "SM_Touge_VergeCliffs", {
            "mountain": m_touge_mtn,
        })

    # 新建或清空重写 MountainTouge.umap（真实深谷 ExponentialHeightFog + 高精天空穹顶 + 动态 3D 体积云）
    map_path = f"{TOUGE_ROOT}/MountainTouge"
    _open_clean_level(map_path)
    spawn_dynamic_atmosphere_rig(
        m_pp,
        sky_dome_mesh=sky_dome_mesh,
        sky_dome_mat=shared_mats.get("sky_dome_touge") or shared_mats.get("sky_dome"),
        cloud_mat=shared_mats.get("volumetric_cloud_touge") or shared_mats.get("volumetric_cloud"),
        fog_z_cm=-1800.0,
    )
    _spawn_static_mesh_actor(sm_road, "TougeRoadMesh")
    _spawn_static_mesh_actor(sm_struct, "TougeStructuresMesh")
    _spawn_static_mesh_actor(sm_terr, "TougeAlpineTerrain")
    _spawn_static_mesh_actor(sm_rib, "TougeVergeCliffs")

    # C) 100% 竖直、严密贴合带状山崖与全景山谷的高密生态林海（箱根樱花与高山森林群落）！
    rng = random.Random(202609)
    oak_mesh = ASSETS.load_asset(f"{COAST_ROOT}/Meshes/HeroOak")
    shrub_a_mesh = ASSETS.load_asset(f"{COAST_ROOT}/Meshes/HeroShrubA")
    shrub_b_mesh = ASSETS.load_asset(f"{COAST_ROOT}/Meshes/HeroShrubB")
    grass_f_mesh = ASSETS.load_asset(f"{COAST_ROOT}/Meshes/HeroGrassFescue")
    grass_r_mesh = ASSETS.load_asset(f"{COAST_ROOT}/Meshes/HeroGrassRye")
    flower_mesh = ASSETS.load_asset(f"{COAST_ROOT}/Meshes/HeroWildflower")
    boulder_mesh = ASSETS.load_asset(f"{COAST_ROOT}/Meshes/HeroBoulderCliff")
    boulder_ang_mesh = ASSETS.load_asset(f"{COAST_ROOT}/Meshes/HeroBoulderAng")

    oak_tf: list[ue.Transform] = []
    far_oak_tf: list[ue.Transform] = []
    shrub_a_tf: list[ue.Transform] = []
    shrub_b_tf: list[ue.Transform] = []
    grass_f_tf: list[ue.Transform] = []
    grass_r_tf: list[ue.Transform] = []
    flower_tf: list[ue.Transform] = []
    rock_tf: list[ue.Transform] = []
    rock_ang_tf: list[ue.Transform] = []

    def _road_clearance_and_zone(xm: float, ym: float) -> tuple[float, str]:
        best_d2 = 1e18
        z_str = ""
        for rec in sparse_info:
            d2 = (xm - rec[0]) ** 2 + (ym - rec[1]) ** 2
            if d2 < best_d2:
                best_d2 = d2
                z_str = rec[6]
        return math.sqrt(best_d2), z_str

    def _forest_grove_weight(xm: float, ym: float) -> float:
        w = 0.62 + 0.28 * math.sin(xm * 0.011 + ym * 0.008) + 0.20 * math.cos(xm * 0.017 - ym * 0.014)
        return max(0.0, min(1.0, w))

    # 1) 双层高山林海空间网格去重：近中景主林（16 m 去重、投射阴影）+ 远山群峰林海（15 m 去重、零阴影开销）
    tree_cells: set[tuple[int, int]] = set()
    max_near_trees = 440
    max_far_trees = 620

    def _try_add_tree(
        xm: float, ym: float, zm: float, nz: float, sc_lo: float, sc_hi: float, *, far: bool = False
    ) -> bool:
        target_list = far_oak_tf if far else oak_tf
        cap = max_far_trees if far else max_near_trees
        if len(target_list) >= cap:
            return False
        cell_size = 15.0 if far else 16.0
        cx, cy = int(math.floor(xm / cell_size)), int(math.floor(ym / cell_size))
        if (cx, cy) in tree_cells:
            return False
        tree_cells.add((cx, cy))
        sc = rng.uniform(sc_lo, sc_hi)
        sink = 0.90 + (1.0 - nz) * 2.8
        target_list.append(ue.Transform(
            location=ue.Vector(*cd_to_ue(xm, ym, zm - sink)),
            rotation=ue.Rotator(roll=0.0, pitch=0.0, yaw=rng.uniform(0.0, 360.0)),
            scale=ue.Vector(sc, sc, sc * rng.uniform(0.95, 1.28)),
        ))
        return True

    # 1) 直接基于精确带状山崖/山谷采样点摆放近中景植被与嵌壁岩块（柔化挡墙与山坡衔接并保持 100+ FPS）
    for xm, ym, zm, nz, side, cw, idx in ribbon_samples:
        in_gal_right = (pts[idx].zone == "rock_gallery" and side > 0.0)
        clr, _ = _road_clearance_and_zone(xm, ym)
        if clr < 6.6:
            continue

        # 1a) 挡墙顶缘与路侧草蕨/野花裙边（d = 6.6..17 m，关闭动态阴影，上限 2200 簇，彻底柔化石墙上沿硬边！）
        if clr < 17.5 and not in_gal_right and nz >= 0.48 and idx % 2 == 0 and (len(grass_f_tf) + len(grass_r_tf) + len(flower_tf)) < 2200 and rng.random() < 0.56:
            loc = ue.Vector(*cd_to_ue(xm, ym, zm - 0.14))
            rot = ue.Rotator(roll=0.0, pitch=0.0, yaw=rng.uniform(0.0, 360.0))
            rpick = rng.random()
            if rpick < 0.44:
                sc = rng.uniform(1.05, 1.85)
                grass_f_tf.append(ue.Transform(location=loc, rotation=rot, scale=ue.Vector(sc, sc, sc * rng.uniform(0.90, 1.25))))
            elif rpick < 0.78:
                sc = rng.uniform(1.00, 1.75)
                grass_r_tf.append(ue.Transform(location=loc, rotation=rot, scale=ue.Vector(sc, sc, sc * rng.uniform(0.90, 1.25))))
            else:
                sc = rng.uniform(0.90, 1.50)
                flower_tf.append(ue.Transform(location=loc, rotation=rot, scale=ue.Vector(sc, sc, sc)))

        # 1b) 坡脚与陡坡冠缘灌木丛（d = 7.4..25 m，关闭动态阴影，上限 780 株，丰富山坡层次！）
        if 7.4 <= clr <= 25.5 and not in_gal_right and nz >= 0.50 and idx % 3 == 0 and (len(shrub_a_tf) + len(shrub_b_tf)) < 780 and rng.random() < 0.44:
            loc = ue.Vector(*cd_to_ue(xm, ym, zm - 0.34))
            rot = ue.Rotator(roll=0.0, pitch=0.0, yaw=rng.uniform(0.0, 360.0))
            sc = rng.uniform(1.05, 1.90)
            if rng.random() < 0.55:
                shrub_a_tf.append(ue.Transform(location=loc, rotation=rot, scale=ue.Vector(sc, sc, sc)))
            else:
                shrub_b_tf.append(ue.Transform(location=loc, rotation=rot, scale=ue.Vector(sc, sc, sc)))

        # 1c) 靠山切坡陡壁嵌壁悬崖岩块（自然露岩断层，打破光板山坡）
        if cw > 0.30 and 7.8 <= clr <= 24.5 and nz < 0.80 and idx % 5 == 0 and (len(rock_tf) + len(rock_ang_tf)) < 240 and rng.random() < 0.54:
            sc = rng.uniform(1.05, 2.35)
            sink = 1.25 * sc + (1.0 - nz) * 3.0
            rot = ue.Rotator(roll=rng.uniform(-10.0, 10.0), pitch=rng.uniform(-10.0, 10.0), yaw=rng.uniform(0.0, 360.0))
            tf_r = ue.Transform(location=ue.Vector(*cd_to_ue(xm, ym, zm - sink)), rotation=rot, scale=ue.Vector(sc, sc, sc * rng.uniform(0.68, 1.15)))
            if rng.random() < 0.58:
                rock_tf.append(tf_r)
            else:
                rock_ang_tf.append(tf_r)

        # 1d) 沿路两翼精选樱花与高山林荫树（近坡冠缘与山谷优先成林，退让道路 >= 12.5 m）
        min_tree_clr = 12.5 if cw < 0.4 else 14.0
        if clr >= min_tree_clr and not in_gal_right and nz >= 0.52 and idx % 5 == 0 and len(oak_tf) < 300:
            grove_p = _forest_grove_weight(xm, ym) * (0.82 if pts[idx].zone == "rock_gallery" else 0.58)
            if rng.random() < grove_p:
                _try_add_tree(xm, ym, zm, nz, 1.00, 1.82, far=False)

    # 2) 中远景成片高山林海（近中景补齐至 440 株 + 远山脊谷 620 株无阴影高密群落，彻底告别光秃绿山！）
    for _ in range(5200):
        xm = rng.uniform(core_min_x - 240.0, core_max_x + 240.0)
        ym = rng.uniform(core_min_y - 240.0, core_max_y + 240.0)
        clr, _ = _road_clearance_and_zone(xm, ym)
        if clr < 22.0 or clr > 480.0:
            continue
        zm, nz = sample_terrain_z_and_slope(xm, ym)
        yaw = rng.uniform(0.0, 360.0)
        if nz >= 0.56 and zm < 245.0:
            if clr <= 125.0 and len(oak_tf) < max_near_trees:
                if rng.random() < _forest_grove_weight(xm, ym) * 0.84:
                    _try_add_tree(xm, ym, zm, nz, 1.00, 1.98, far=False)
            elif len(far_oak_tf) < max_far_trees:
                if rng.random() < _forest_grove_weight(xm, ym) * 0.88:
                    _try_add_tree(xm, ym, zm, nz, 1.15, 2.35, far=True)
        elif nz < 0.70 and (len(rock_tf) + len(rock_ang_tf)) < 340 and rng.random() < 0.30:
            sc = rng.uniform(1.40, 3.10)
            sink = 1.55 * sc + (1.0 - nz) * 4.2
            rot = ue.Rotator(roll=rng.uniform(-9.0, 9.0), pitch=rng.uniform(-9.0, 9.0), yaw=yaw)
            tf_b = ue.Transform(location=ue.Vector(*cd_to_ue(xm, ym, zm - sink)), rotation=rot, scale=ue.Vector(sc, sc, sc * rng.uniform(0.72, 1.18)))
            if rng.random() < 0.62:
                rock_tf.append(tf_b)
            else:
                rock_ang_tf.append(tf_b)

    if oak_mesh and m_oak0:
        _spawn_hism_actor("TougeAlpineTrees", oak_mesh, [m_oak_bark or m_rock, m_oak0, m_oak1, m_oak2], oak_tf, cull_end_cm=42000, wpo_disable_cm=9000, cast_shadow=True)
        _spawn_hism_actor("TougeFarForestTrees", oak_mesh, [m_oak_bark or m_rock, m_oak2, m_oak1, m_oak0], far_oak_tf, cull_end_cm=58000, wpo_disable_cm=5500, cast_shadow=False)
    if shrub_a_mesh and m_shrub_leaf:
        _spawn_hism_actor("TougeShrubsA", shrub_a_mesh, [m_shrub_bark or m_oak_bark, m_oak0], shrub_a_tf, cull_end_cm=16000, wpo_disable_cm=7500, cast_shadow=False)
    if shrub_b_mesh and m_shrub_leaf:
        _spawn_hism_actor("TougeShrubsB", shrub_b_mesh, [m_shrub_bark or m_oak_bark, m_oak1], shrub_b_tf, cull_end_cm=16000, wpo_disable_cm=7500, cast_shadow=False)
    if grass_f_mesh and m_grass_f:
        _spawn_hism_actor("TougeGrassFescue", grass_f_mesh, [m_grass_f], grass_f_tf, cull_end_cm=8800, wpo_disable_cm=5000, cast_shadow=False)
    if grass_r_mesh and m_grass_r:
        _spawn_hism_actor("TougeGrassRye", grass_r_mesh, [m_grass_r], grass_r_tf, cull_end_cm=8800, wpo_disable_cm=5000, cast_shadow=False)
    if flower_mesh and m_flower:
        _spawn_hism_actor("TougeWildflowers", flower_mesh, [m_flower], flower_tf, cull_end_cm=8500, wpo_disable_cm=4800, cast_shadow=False)
    if boulder_mesh and m_rock:
        _spawn_hism_actor("TougeCliffBoulders", boulder_mesh, [m_rock], rock_tf, cull_end_cm=52000, wpo_disable_cm=0, cast_shadow=True)
    if boulder_ang_mesh and m_rock:
        _spawn_hism_actor("TougeAngBoulders", boulder_ang_mesh, [m_rock], rock_ang_tf, cull_end_cm=46000, wpo_disable_cm=0, cast_shadow=False)

    if not LEVELS.save_current_level():
        raise RuntimeError(f"[Flagship] 保存关卡失败: {map_path}")
    ue.log(
        f"[Flagship] Saved {map_path} (trees={len(oak_tf)}+{len(far_oak_tf)}, shrubs={len(shrub_a_tf)+len(shrub_b_tf)}, "
        f"grass={len(grass_f_tf)+len(grass_r_tf)+len(flower_tf)}, boulders={len(rock_tf)+len(rock_ang_tf)})"
    )


# ---------------------------------------------------------------------------
# 5. 建造旗舰图 #3：繁华都会立交 (/Game/Maps/MetroInterchange/MetroInterchange)
#    按东京首都高 C1 + 银座/新宿写实都市标准重建：
#    2K 实绘 PBR 幕墙/石材/商业裙楼/16 款东亚商业灯箱/首都高双语龙门牌/白瓷砖隧道，
#    严格沿街红线齐整排布 + 13 点 3D 道路净空与 AABB 占位校验（数学级零穿模！）
# ---------------------------------------------------------------------------


def _billboard_uv_cell(cell_idx: int) -> tuple[float, float, float, float]:
    """返回 4x4 2K 商业灯箱图集 `T_Metro_BillboardAtlas` 第 `cell_idx % 16` 格的精确 1:1 UV。"""
    idx = cell_idx % 16
    row = idx // 4  # 0=顶行 .. 3=底行
    col = idx % 4   # 0=左列 .. 3=右列
    pad = 0.004
    u0 = col * 0.25 + pad
    u1 = (col + 1) * 0.25 - pad
    v1 = 1.0 - row * 0.25 - pad
    v0 = 1.0 - (row + 1) * 0.25 + pad
    return (u0, v0, u1, v1)


def _add_facade_box(
    builder: UeObjBuilder,
    mat: str,
    center,
    len_x_cm: float,
    len_y_cm: float,
    len_z_cm: float,
    u_tile_cm: float,
    v_tile_cm: float,
    *,
    exact_v_one: bool = False,
) -> None:
    """添加严格保持 v=0 在底、v 向上延伸、独立横向/纵向米制贴图比例的建筑体量（UE X=len_x, Y=len_y, Z=len_z）。"""
    hx, hy, hz = len_x_cm * 0.5, len_y_cm * 0.5, len_z_cm * 0.5
    cx, cy, cz = center
    p = [
        (cx - hx, cy - hy, cz - hz), (cx + hx, cy - hy, cz - hz),
        (cx + hx, cy + hy, cz - hz), (cx - hx, cy + hy, cz - hz),
        (cx - hx, cy - hy, cz + hz), (cx + hx, cy - hy, cz + hz),
        (cx + hx, cy + hy, cz + hz), (cx - hx, cy + hy, cz + hz),
    ]
    ux = max(0.5, len_x_cm / u_tile_cm)
    uy = max(0.5, len_y_cm / u_tile_cm)
    uz = 1.0 if exact_v_one else max(0.5, len_z_cm / v_tile_cm)
    faces = (
        (p[4], p[7], p[6], p[5], (0, 0, 1), (0, 0), (uy, 0), (uy, ux), (0, ux)),       # +Z 屋顶
        (p[1], p[2], p[6], p[5], (1, 0, 0), (0, 0), (uy, 0), (uy, uz), (0, uz)),       # +X 墙面
        (p[0], p[3], p[7], p[4], (-1, 0, 0), (0, 0), (uy, 0), (uy, uz), (0, uz)),      # -X 墙面
        (p[2], p[3], p[7], p[6], (0, 1, 0), (0, 0), (ux, 0), (ux, uz), (0, uz)),       # +Y 墙面
        (p[0], p[1], p[5], p[4], (0, -1, 0), (0, 0), (ux, 0), (ux, uz), (0, uz)),      # -Y 墙面
    )
    for a, b, c, d, n, uv0, uv1, uv2, uv3 in faces:
        builder.add_quad(mat, a, b, c, d, uv0, uv1, uv2, uv3, n, n, n, n)


def _add_detailed_building(
    b_city: UeObjBuilder,
    bx_m: float,
    by_m: float,
    bw_m: float,
    bd_m: float,
    bh_m: float,
    style: str,
    street_face: str | None,
    rng: random.Random,
    bb_seed: int,
    base_z: float = -1.35,
) -> int:
    """构建多部件精雕东京建筑（2 层商业裙楼 + 悬挑雨棚 + 3D 竖向结构肋与层间挑檐 + 退台顶冠 + 女儿墙/屋顶空调机组/天线塔 + 钢支架 1:1 商业灯箱）。

    坐标约定：cd (bx_m, by_m) -> UE (X=by_m*100, Y=bx_m*100)，即 bd_m 沿 UE-X、bw_m 沿 UE-Y。
    返回放置的商业灯箱数量。
    """
    ground_z = base_z
    podium_h = 8.6
    podium_top = ground_z + podium_h
    lx_cm = bd_m * 100.0
    ly_cm = bw_m * 100.0
    billboards_added = 0

    # 若首层商业基准高于后街广场（例如沿街人行道 z=+0.16 m），先落一道深灰石材基座直抵 -1.45 m 实接地零悬空
    if ground_z > -1.25:
        plinth_h = ground_z - (-1.45)
        b_city.add_box_oriented(
            "concrete",
            cd_to_ue(bx_m, by_m, -1.45 + plinth_h * 0.5),
            (1, 0, 0), (0, 1, 0), (0, 0, 1),
            lx_cm + 20.0, ly_cm + 20.0, plinth_h * 100.0,
        )

    # 1) 双层临街商业裙楼（精确 v=0..1 映射 2K T_Metro_RetailPodium，门窗柱廊零裁切！）
    _add_facade_box(
        b_city,
        "retail_podium",
        cd_to_ue(bx_m, by_m, ground_z + podium_h * 0.5),
        lx_cm,
        ly_cm,
        podium_h * 100.0,
        u_tile_cm=1750.0,
        v_tile_cm=podium_h * 100.0,
        exact_v_one=True,
    )
    # 裙楼顶部 3D 石材挑檐腰线
    b_city.add_box_oriented(
        "concrete",
        cd_to_ue(bx_m, by_m, podium_top + 0.30),
        (1, 0, 0), (0, 1, 0), (0, 0, 1),
        lx_cm + 90.0, ly_cm + 90.0, 62.0,
    )
    # 四角 3D 凸出石材角柱（打破平整火柴盒边缘）
    for sx in (-1.0, 1.0):
        for sy in (-1.0, 1.0):
            b_city.add_box_oriented(
                "concrete",
                cd_to_ue(bx_m + sx * (bw_m * 0.5 - 0.12), by_m + sy * (bd_m * 0.5 - 0.12), ground_z + podium_h * 0.5),
                (1, 0, 0), (0, 1, 0), (0, 0, 1),
                95.0, 95.0, podium_h * 100.0 + 10.0,
            )

    # 2) 主塔楼（相对裙楼优雅内退 0.75 m，交替采用 2K 玻璃幕墙与银座石材挂板）
    tower_h = max(14.0, bh_m - podium_h)
    tw_m = max(12.0, bw_m - 1.5)
    td_m = max(12.0, bd_m - 1.5)
    tlx_cm = td_m * 100.0
    tly_cm = tw_m * 100.0
    tower_mat = "glass_facade" if style == "glass" else "stone_facade"
    u_tile = 3000.0 if style == "glass" else 2600.0
    v_tile = 3040.0 if style == "glass" else 2800.0
    _add_facade_box(
        b_city,
        tower_mat,
        cd_to_ue(bx_m, by_m, podium_top + 0.55 + tower_h * 0.5),
        tlx_cm,
        tly_cm,
        tower_h * 100.0,
        u_tile_cm=u_tile,
        v_tile_cm=v_tile,
    )
    tower_top = podium_top + 0.55 + tower_h

    # 3D 竖向结构装饰肋（四角 + 长边中段，真实捕捉太阳高光与阴影纵深）
    fin_mat = "steel" if style == "glass" else "concrete"
    for sx in (-1.0, 1.0):
        for sy in (-1.0, 1.0):
            b_city.add_box_oriented(
                fin_mat,
                cd_to_ue(bx_m + sx * (tw_m * 0.5 + 0.10), by_m + sy * (td_m * 0.5 + 0.10), podium_top + 0.55 + tower_h * 0.5),
                (1, 0, 0), (0, 1, 0), (0, 0, 1),
                68.0, 68.0, tower_h * 100.0,
            )
    if td_m >= 22.0:
        for sx in (-1.0, 1.0):
            for fy_off in (-td_m * 0.22, +td_m * 0.22):
                b_city.add_box_oriented(
                    fin_mat,
                    cd_to_ue(bx_m + sx * (tw_m * 0.5 + 0.16), by_m + fy_off, podium_top + 0.55 + tower_h * 0.5),
                    (1, 0, 0), (0, 1, 0), (0, 0, 1),
                    48.0, 44.0, tower_h * 100.0,
                )
    # 3D 设备层横向腰线（每 28 m 一道）
    band_z = podium_top + 28.0
    while band_z < tower_top - 8.0:
        b_city.add_box_oriented(
            fin_mat,
            cd_to_ue(bx_m, by_m, band_z),
            (1, 0, 0), (0, 1, 0), (0, 0, 1),
            tlx_cm + 70.0, tly_cm + 70.0, 75.0,
        )
        band_z += 28.0

    # 3) 屋顶女儿墙 + 阶梯退台顶冠 + 屋顶空调/机电房 + 纤细 8 棱通信尖塔与航空红灯
    roof_top = tower_top
    if bh_m > 50.0:
        crown_h = rng.uniform(9.0, 17.0)
        cw_m = tw_m * 0.72
        cd_m = td_m * 0.72
        _add_facade_box(
            b_city,
            tower_mat,
            cd_to_ue(bx_m, by_m, tower_top + crown_h * 0.5),
            cd_m * 100.0,
            cw_m * 100.0,
            crown_h * 100.0,
            u_tile_cm=u_tile,
            v_tile_cm=v_tile,
        )
        # 顶冠檐口铝板收边
        b_city.add_box_oriented(
            "steel",
            cd_to_ue(bx_m, by_m, tower_top + crown_h + 0.45),
            (1, 0, 0), (0, 1, 0), (0, 0, 1),
            cd_m * 100.0 + 70.0, cw_m * 100.0 + 70.0, 95.0,
        )
        roof_top = tower_top + crown_h + 0.9
        # 屋顶机电间（HVAC）
        b_city.add_box_oriented(
            "concrete",
            cd_to_ue(bx_m + cw_m * 0.14, by_m - cd_m * 0.12, roof_top + 1.8),
            (1, 0, 0), (0, 1, 0), (0, 0, 1),
            cd_m * 36.0, cw_m * 38.0, 360.0,
        )
        if bh_m > 74.0:
            spire_h = rng.uniform(1400.0, 2200.0)
            p_sp0 = cd_to_ue(bx_m, by_m, roof_top)
            p_sp1 = (p_sp0[0], p_sp0[1], p_sp0[2] + spire_h)
            b_city.add_cylinder_prism("steel", p_sp0, p_sp1, 46.0, 10.0, sides=8)
            b_city.add_box_oriented("beacon_red", (p_sp1[0], p_sp1[1], p_sp1[2] + 55.0), (1, 0, 0), (0, 1, 0), (0, 0, 1), 95.0, 95.0, 110.0)
    else:
        # 低/中层商业楼屋顶女儿墙与机电箱
        b_city.add_box_oriented(
            "concrete",
            cd_to_ue(bx_m, by_m, tower_top + 0.55),
            (1, 0, 0), (0, 1, 0), (0, 0, 1),
            tlx_cm + 40.0, tly_cm + 40.0, 115.0,
        )
        b_city.add_box_oriented(
            "steel",
            cd_to_ue(bx_m, by_m, tower_top + 2.1),
            (1, 0, 0), (0, 1, 0), (0, 0, 1),
            tlx_cm * 0.34, tly_cm * 0.38, 220.0,
        )

    # 4) 朝向街道侧的商业入口悬挑雨棚 + 3D 钢支架 1:1 高清 2K 东亚商业灯箱
    if street_face is not None:
        # 将 cd 平面朝向映射为 UE 法线、面宽与面外偏移
        if street_face == "-x":     # 建筑在大道右侧 (+x)，正面朝向 -x（UE -Y）
            n_ue = (0.0, -1.0, 0.0)
            face_span_m = td_m
            pod_out_x, pod_out_y = bx_m - bw_m * 0.5, by_m
            tw_out_x, tw_out_y = bx_m - tw_m * 0.5, by_m
            step_x, step_y = -1.0, 0.0
            tan_x, tan_y = 0.0, 1.0
        elif street_face == "+x":   # 建筑在大道左侧 (-x)，正面朝向 +x（UE +Y）
            n_ue = (0.0, 1.0, 0.0)
            face_span_m = td_m
            pod_out_x, pod_out_y = bx_m + bw_m * 0.5, by_m
            tw_out_x, tw_out_y = bx_m + tw_m * 0.5, by_m
            step_x, step_y = 1.0, 0.0
            tan_x, tan_y = 0.0, 1.0
        elif street_face == "-y":   # 朝向 cd -y（UE -X）
            n_ue = (-1.0, 0.0, 0.0)
            face_span_m = tw_m
            pod_out_x, pod_out_y = bx_m, by_m - bd_m * 0.5
            tw_out_x, tw_out_y = bx_m, by_m - td_m * 0.5
            step_x, step_y = 0.0, -1.0
            tan_x, tan_y = 1.0, 0.0
        else:                       # "+y"，朝向 cd +y（UE +X）
            n_ue = (1.0, 0.0, 0.0)
            face_span_m = tw_m
            pod_out_x, pod_out_y = bx_m, by_m + bd_m * 0.5
            tw_out_x, tw_out_y = bx_m, by_m + td_m * 0.5
            step_x, step_y = 0.0, 1.0
            tan_x, tan_y = 1.0, 0.0

        # 4a) 商业裙楼一层相对入口 +4.3 m 高度悬挑钢玻入口雨棚（干净金属收边，零侧视漏光亮条）
        can_z = ground_z + 4.35
        can_len_cm = min(face_span_m * 0.62, 16.0) * 100.0
        can_cx = pod_out_x + step_x * 0.95
        can_cy = pod_out_y + step_y * 0.95
        if abs(step_x) > 0.5:
            b_city.add_box_oriented("steel", cd_to_ue(can_cx, can_cy, can_z), (1, 0, 0), (0, 1, 0), (0, 0, 1), can_len_cm, 195.0, 26.0)
        else:
            b_city.add_box_oriented("steel", cd_to_ue(can_cx, can_cy, can_z), (1, 0, 0), (0, 1, 0), (0, 0, 1), 195.0, can_len_cm, 26.0)

        # 4b) 商业裙楼上方 1:1 方形高清灯箱（严格保持 1.15:1 接近原图 512x512 比例，字体零拉伸！）
        def _mount_billboard(anchor_x: float, anchor_y: float, z_m: float, w_cm: float, h_cm: float, cell_id: int) -> None:
            nonlocal billboards_added
            frame_x = anchor_x + step_x * 0.52
            frame_y = anchor_y + step_y * 0.52
            # 钢制安装撑杆（与建筑外墙实连接，绝不浮空）
            for s_tan in (-0.34, 0.34):
                st_x = anchor_x + step_x * 0.25 + tan_x * (s_tan * w_cm * 0.01)
                st_y = anchor_y + step_y * 0.25 + tan_y * (s_tan * w_cm * 0.01)
                if abs(step_x) > 0.5:
                    b_city.add_box_oriented("steel", cd_to_ue(st_x, st_y, z_m), (1, 0, 0), (0, 1, 0), (0, 0, 1), 22.0, 56.0, h_cm * 0.72)
                else:
                    b_city.add_box_oriented("steel", cd_to_ue(st_x, st_y, z_m), (1, 0, 0), (0, 1, 0), (0, 0, 1), 56.0, 22.0, h_cm * 0.72)
            # 深灰金属灯箱外框
            if abs(step_x) > 0.5:
                b_city.add_box_oriented("steel", cd_to_ue(frame_x, frame_y, z_m), (1, 0, 0), (0, 1, 0), (0, 0, 1), w_cm + 34.0, 34.0, h_cm + 34.0)
            else:
                b_city.add_box_oriented("steel", cd_to_ue(frame_x, frame_y, z_m), (1, 0, 0), (0, 1, 0), (0, 0, 1), 34.0, w_cm + 34.0, h_cm + 34.0)
            # 朝向车流的 1:1 清晰商业灯箱画面
            q_ctr = cd_to_ue(frame_x + step_x * 0.19, frame_y + step_y * 0.19, z_m)
            b_city.add_sign_quad("billboard", q_ctr, n_ue, (0, 0, 1), w_cm, h_cm, _billboard_uv_cell(cell_id))
            billboards_added += 1

        # 低层商业招牌（z = 11.2 m，每栋挂 1–2 块方正精致商业灯箱）
        if face_span_m >= 18.0:
            _mount_billboard(tw_out_x + tan_x * (-face_span_m * 0.23), tw_out_y + tan_y * (-face_span_m * 0.23), 11.4, 520.0, 460.0, bb_seed)
            _mount_billboard(tw_out_x + tan_x * (+face_span_m * 0.23), tw_out_y + tan_y * (+face_span_m * 0.23), 11.4, 520.0, 460.0, bb_seed + 5)
        else:
            _mount_billboard(tw_out_x, tw_out_y, 11.4, 500.0, 450.0, bb_seed)

        # 中高层地标大屏幕 LED 广告牌（z = 22..34 m，1:1 方屏比例）
        if bh_m >= 36.0:
            hi_z = min(bh_m - 12.0, rng.uniform(22.0, 32.0))
            _mount_billboard(tw_out_x, tw_out_y, hi_z, 760.0, 680.0, bb_seed + 11)

    return billboards_added


def build_metro_interchange_world(shared_mats: dict[str, Any], sky_dome_mesh=None) -> None:
    ue.log("[Flagship] Building Flagship #3: MetroInterchange (AAA 繁华都会立交)...")
    road = build_metro_interchange_road()
    _write_ue_spline_csv(road, SPLINES_DIR / "MetroInterchange.csv")

    pts = road.points
    n = len(pts)
    frames = [road_frame_ue(p) for p in pts]
    hw_cm = road.asphalt_half_width * 100.0      # 675 cm（3 车道标准沥青半宽）
    rail_cm = road.rail_half_width * 100.0       # 715 cm（与物理护栏墙严格齐平）
    rail_face_cm = rail_cm + 3.0                 # 718 cm（护栏内表面比物理墙外扩 3 cm，彻底杜绝车身穿模！）

    b_road = UeObjBuilder()
    b_struct = UeObjBuilder()
    b_glass = UeObjBuilder()
    # 按 2x2 空间象限拆分都市建筑群（不改变任何一栋楼几何，大幅提升隧道内与单向视野的视锥/遮挡剔除率）
    b_city_quads = [UeObjBuilder() for _ in range(4)]

    def _city_quad_for(bx: float, by: float) -> UeObjBuilder:
        return b_city_quads[(1 if bx >= 160.0 else 0) + (2 if by >= 340.0 else 0)]

    # 新泽西斜坡混凝土防撞护栏截面（从护栏内脚 718 cm 向外延伸 56 cm 至 774 cm，高 102 cm）
    nj_profile = (
        (0.0, 0.0),
        (0.0, 14.0),
        (16.0, 36.0),
        (26.0, 102.0),
        (48.0, 102.0),
        (56.0, 0.0),
    )

    # 商业大道人行横道交叉口位置（严格避开 y=340 正交跨线立交桥与隧道引道）
    crosswalk_ys = (85.0, 225.0, 455.0)
    crosswalk_built: set[int] = set()

    # 预判全线高程段落：地面商业大道 / 敞口 U 型明挖隧道引道 / 封闭 5 折面都市隧道
    is_boulevard_arr = [
        (p.zone == "neon_boulevard" and abs(p.z) < 0.45 and abs(p.x) < 10.0 and -125.0 <= p.y <= 535.0)
        for p in pts
    ]
    is_tunnel_arr = [p.z <= -5.1 for p in pts]
    is_trench_arr = [(not is_boulevard_arr[i]) and (-5.1 < pts[i].z < -0.18) for i in range(n)]

    # 识别隧道洞口起止索引，自动构筑首都高风格钢筋混凝土门式洞门（Portal）
    tunnel_portals: list[tuple[int, float]] = []  # (idx, outward_dir_sign: -1 入口朝-f, +1 出口朝+f)
    for i in range(n):
        prev_t = is_tunnel_arr[(i - 1) % n]
        cur_t = is_tunnel_arr[i]
        next_t = is_tunnel_arr[(i + 1) % n]
        if cur_t and not prev_t:
            tunnel_portals.append((i, -1.0))
        elif cur_t and not next_t:
            tunnel_portals.append((i, +1.0))

    for i in range(n):
        j = (i + 1) % n
        c0, f0, r0, u0 = frames[i]
        c1, f1, r1, u1 = frames[j]
        s0 = pts[i].s
        s1 = pts[j].s if j > i else road.total_length
        z0 = pts[i].z
        zone = pts[i].zone
        is_boulevard_surface = is_boulevard_arr[i]
        is_cut_trench = is_trench_arr[i]
        is_tunnel_tube = is_tunnel_arr[i]

        # 全线短周期折返 UV（彻底根治 5.9 km 路线 FP16 UV 精度崩塌与块状拉丝！）
        v_asp0, v_asp1 = _wrap_uv_seg(s0, s1, 50.0, 0.1)           # 50 m 周期（10 m 虚线、12.5 m 道钉、50 m 路灯光池与 2.0 贴图平铺公倍数）
        v_con0, v_con1 = _wrap_uv_seg(s0, s1, 16.0, 0.25)          # 16 m 周期 -> [0, 4.5]
        v_box0, v_box1 = _wrap_uv_seg(s0, s1, 40.0, 0.1)           # 40 m 周期 -> [0, 4.2]
        v_sw0, v_sw1 = _wrap_uv_seg(s0, s1, 25.0, 1.0 / 6.25)      # 25 m 周期（4 块 6.25 m 人行道砖格）
        u_tun0, u_tun1 = _wrap_uv_seg(s0, s1, 20.8, 1.0 / 10.4)    # 20.8 m 周期（2 块 10.4 m 白瓷砖隧道板）
        u_gb0, u_gb1 = _wrap_uv_seg(s0, s1, 16.0, 0.25)            # 16 m 周期 -> [0, 4.5]

        # 1) 三车道都会高反光 4K 沥青路面（±6.75 m）
        pL0 = _v_add(c0, _v_scale(r0, -hw_cm))
        pR0 = _v_add(c0, _v_scale(r0, +hw_cm))
        pL1 = _v_add(c1, _v_scale(r1, -hw_cm))
        pR1 = _v_add(c1, _v_scale(r1, +hw_cm))
        b_road.add_quad("metro_asphalt", pL0, pR0, pR1, pL1, (0.0, v_asp0), (1.0, v_asp0), (1.0, v_asp1), (0.0, v_asp1), u0, u0, u1, u1)

        # 2) 按区段精细分化道路边缘工程（零间隙无缝衔接 + 物理墙 715 cm 严格护体零穿模）：
        if is_boulevard_surface:
            in_zebra = any(abs(pts[i].y - cy) < 6.5 for cy in crosswalk_ys)
            for side in (-1.0, 1.0):
                # 倒角花岗岩路缘石（675..705 cm, 高 16 cm，与沥青严丝合缝）
                c_in0 = _v_add(c0, _v_scale(r0, side * hw_cm))
                c_in1 = _v_add(c1, _v_scale(r1, side * hw_cm))
                c_hi0 = _v_add(_v_add(c0, _v_scale(r0, side * (hw_cm + 8.0))), _v_scale(u0, 16.0))
                c_hi1 = _v_add(_v_add(c1, _v_scale(r1, side * (hw_cm + 8.0))), _v_scale(u1, 16.0))
                c_sw0 = _v_add(_v_add(c0, _v_scale(r0, side * (hw_cm + 30.0))), _v_scale(u0, 16.0))
                c_sw1 = _v_add(_v_add(c1, _v_scale(r1, side * (hw_cm + 30.0))), _v_scale(u1, 16.0))
                # 7.6 m 宽银座花岗岩盲道人行道（705..1465 cm，给行道树、盲道与商业橱窗充足呼吸空间）
                sw_out0 = _v_add(_v_add(c0, _v_scale(r0, side * 1465.0)), _v_scale(u0, 16.0))
                sw_out1 = _v_add(_v_add(c1, _v_scale(r1, side * 1465.0)), _v_scale(u1, 16.0))
                sw_drop0 = (sw_out0[0], sw_out0[1], -150.0)
                sw_drop1 = (sw_out1[0], sw_out1[1], -150.0)
                n_in = _v_scale(r0, -side)
                n_out = _v_scale(r0, side)
                b_road.add_quad("concrete", c_in0, c_hi0, c_hi1, c_in1, (0.0, v_con0), (0.3, v_con0), (0.3, v_con1), (0.0, v_con1), n_in, n_in, n_in, n_in)
                b_road.add_quad("concrete", c_hi0, c_sw0, c_sw1, c_hi1, (0.0, v_con0), (0.3, v_con0), (0.3, v_con1), (0.0, v_con1), u0, u0, u1, u1)
                b_road.add_quad("sidewalk", c_sw0, sw_out0, sw_out1, c_sw1, (0.0, v_sw0), (1.0, v_sw0), (1.0, v_sw1), (0.0, v_sw1), u0, u0, u1, u1)
                b_road.add_quad("concrete", sw_out0, sw_drop0, sw_drop1, sw_out1, (0.0, v_con0), (1.0, v_con0), (1.0, v_con1), (0.0, v_con1), n_out, n_out, n_out, n_out)

                # 银座风格拉丝不锈钢人行道护栏（立在 722 cm，位于物理碰撞墙 715 cm 外侧 7 cm，零穿模！）
                if not in_zebra:
                    rail_off = side * 722.0
                    for rz in (60.0, 100.0):
                        rp0 = _v_add(_v_add(c0, _v_scale(r0, rail_off)), _v_scale(u0, rz))
                        rp1 = _v_add(_v_add(c1, _v_scale(r1, rail_off)), _v_scale(u1, rz))
                        b_struct.add_cylinder_prism("steel", rp0, rp1, 3.2, 3.2, sides=6)
                    if i % 2 == 0:
                        pb = _v_add(_v_add(c0, _v_scale(r0, rail_off)), _v_scale(u0, 16.0))
                        pt = _v_add(_v_add(c0, _v_scale(r0, rail_off)), _v_scale(u0, 104.0))
                        b_struct.add_cylinder_prism("steel", pb, pt, 3.6, 3.6, sides=6)

            # 商业大道十字路口实体白色斑马线、停止线与悬臂交通信号灯柱
            for cw_idx, cy in enumerate(crosswalk_ys):
                if cw_idx not in crosswalk_built and abs(pts[i].y - cy) < 1.3:
                    crosswalk_built.add(cw_idx)
                    # 11 条 4.6 m 长高亮斑马线 + 上游 3.2 m 处三车道停车线（抬高 1.5 cm 防 Z-fighting）
                    for k_bar in range(-5, 6):
                        lat_cm = k_bar * 112.0
                        bar_ctr = _v_add(_v_add(c0, _v_scale(r0, lat_cm)), _v_scale(u0, 1.5))
                        b_road.add_box_oriented("road_marking", bar_ctr, f0, r0, u0, 460.0, 52.0, 1.2)
                    stop_ctr = _v_add(_v_add(c0, _v_scale(f0, -390.0)), _v_scale(u0, 1.5))
                    b_road.add_box_oriented("road_marking", stop_ctr, f0, r0, u0, 58.0, hw_cm * 1.84, 1.2)
                    # 路口右侧悬臂式东京交通信号灯架（钢立柱 + 横臂 + 3 灯箱）
                    sig_base = _v_add(_v_add(c0, _v_scale(r0, +790.0)), _v_scale(f0, +340.0))
                    sig_base = _v_add(sig_base, _v_scale(u0, 16.0))
                    sig_top = _v_add(sig_base, _v_scale(u0, 620.0))
                    sig_arm = _v_add(sig_top, _v_scale(r0, -540.0))
                    b_struct.add_cylinder_prism("steel", sig_base, sig_top, 14.0, 11.0, sides=8)
                    b_struct.add_cylinder_prism("steel", _v_add(sig_top, _v_scale(u0, -25.0)), _v_add(sig_arm, _v_scale(u0, -25.0)), 9.5, 8.0, sides=8)
                    for lamp_lat in (-180.0, -420.0):
                        box_c = _v_add(_v_add(sig_top, _v_scale(r0, lamp_lat)), _v_scale(u0, -42.0))
                        b_struct.add_box_oriented("steel", box_c, f0, r0, u0, 32.0, 136.0, 46.0)
                        # 朝向来车（-f0）亮起清晰绿灯通行信号与红灯边框轮廓
                        green_c = _v_add(_v_add(box_c, _v_scale(f0, -18.0)), _v_scale(r0, +38.0))
                        b_struct.add_box_oriented("neon_cyan", green_c, f0, r0, u0, 8.0, 26.0, 26.0)
                        red_c = _v_add(_v_add(box_c, _v_scale(f0, -18.0)), _v_scale(r0, -38.0))
                        b_struct.add_box_oriented("beacon_red", red_c, f0, r0, u0, 6.0, 14.0, 14.0)
        else:
            for side in (-1.0, 1.0):
                base_off = rail_face_cm  # 718 cm（紧贴物理墙 715 cm 外侧 3 cm）
                # 2a) 严丝合缝的 43 cm 实心混凝土硬路肩连接带（675..718 cm），彻底消除路面与护栏之间的缝隙！
                sh_in0 = _v_add(c0, _v_scale(r0, side * hw_cm))
                sh_in1 = _v_add(c1, _v_scale(r1, side * hw_cm))
                sh_out0 = _v_add(c0, _v_scale(r0, side * base_off))
                sh_out1 = _v_add(c1, _v_scale(r1, side * base_off))
                b_road.add_quad("concrete", sh_in0, sh_out0, sh_out1, sh_in1, (0.0, v_con0), (0.4, v_con0), (0.4, v_con1), (0.0, v_con1), u0, u0, u1, u1)

                # 2b) 5 段斜坡新泽西混凝土防撞护栏（718..774 cm, 高 102 cm，短周期 UV 零拉丝！）
                ring0 = [
                    _v_add(_v_add(c0, _v_scale(r0, side * (base_off + dx))), _v_scale(u0, dz))
                    for dx, dz in nj_profile
                ]
                ring1 = [
                    _v_add(_v_add(c1, _v_scale(r1, side * (base_off + dx))), _v_scale(u1, dz))
                    for dx, dz in nj_profile
                ]
                for k in range(len(nj_profile) - 1):
                    ddx = nj_profile[k + 1][0] - nj_profile[k][0]
                    ddz = nj_profile[k + 1][1] - nj_profile[k][1]
                    n_seg = _v_norm(_v_add(_v_scale(r0, -ddz * side), _v_scale(u0, ddx)))
                    u_a = k / (len(nj_profile) - 1)
                    u_b = (k + 1) / (len(nj_profile) - 1)
                    b_road.add_quad("concrete", ring0[k], ring0[k + 1], ring1[k + 1], ring1[k], (u_a, v_con0), (u_b, v_con0), (u_b, v_con1), (u_a, v_con1), n_seg, n_seg, n_seg, n_seg)

                # 2c) 敞口 U 型明挖隧道引道挡土墙（-5.1 m < z < -0.18 m）：直抵地表 +0.20 m 并宽台肩封接周边城市地面！
                if is_cut_trench:
                    outer_wall_off = base_off + 56.0  # 774 cm
                    cap_z_cm = 20.0
                    wb0 = _v_add(c0, _v_scale(r0, side * outer_wall_off))
                    wb1 = _v_add(c1, _v_scale(r1, side * outer_wall_off))
                    wt0 = (wb0[0], wb0[1], max(wb0[2] + 108.0, cap_z_cm))
                    wt1 = (wb1[0], wb1[1], max(wb1[2] + 108.0, cap_z_cm))
                    # 外扩 5.8 m 混凝土明挖台肩（直达距路中 13.54 m，与挖洞后的城市地面严密搭接零缝隙！）
                    wc0 = _v_add(wt0, _v_scale(r0, side * 580.0))
                    wc1 = _v_add(wt1, _v_scale(r1, side * 580.0))
                    wd0 = (wc0[0], wc0[1], -155.0)
                    wd1 = (wc1[0], wc1[1], -155.0)
                    n_in = _v_scale(r0, -side)
                    n_out = _v_scale(r0, side)
                    b_struct.add_quad("concrete", wb0, wt0, wt1, wb1, (0.0, v_con0), (1.0, v_con0), (1.0, v_con1), (0.0, v_con1), n_in, n_in, n_in, n_in)
                    b_struct.add_quad("concrete", wt0, wc0, wc1, wt1, (0.0, v_con0), (1.0, v_con0), (1.0, v_con1), (0.0, v_con1), (0, 0, 1), (0, 0, 1), (0, 0, 1), (0, 0, 1))
                    b_struct.add_quad("concrete", wc0, wd0, wd1, wc1, (0.0, v_con0), (1.0, v_con0), (1.0, v_con1), (0.0, v_con1), n_out, n_out, n_out, n_out)
                    # 地表 U 型槽顶缘不锈钢防坠栏杆
                    fg0 = _v_add((wt0[0], wt0[1], wt0[2] + 95.0), _v_scale(r0, side * 28.0))
                    fg1 = _v_add((wt1[0], wt1[1], wt1[2] + 95.0), _v_scale(r1, side * 28.0))
                    b_struct.add_cylinder_prism("steel", fg0, fg1, 3.8, 3.8, sides=6)
                    if i % 3 == 0:
                        fb0 = _v_add((wt0[0], wt0[1], wt0[2]), _v_scale(r0, side * 28.0))
                        b_struct.add_cylinder_prism("steel", fb0, fg0, 3.8, 3.8, sides=6)

                # 2d) 高架与斜拉桥顶部镀锌圆管防撞横梁 + 每 6 m 竖向立柱
                if z0 > 0.6 and not is_tunnel_tube and not is_cut_trench:
                    tr0 = _v_add(_v_add(c0, _v_scale(r0, side * (base_off + 36.0))), _v_scale(u0, 126.0))
                    tr1 = _v_add(_v_add(c1, _v_scale(r1, side * (base_off + 36.0))), _v_scale(u1, 126.0))
                    b_struct.add_cylinder_prism("steel", tr0, tr1, 4.8, 4.8, sides=6)
                    if i % 3 == 0:
                        tp_b = _v_add(_v_add(c0, _v_scale(r0, side * (base_off + 36.0))), _v_scale(u0, 100.0))
                        b_struct.add_cylinder_prism("steel", tp_b, tr0, 4.5, 4.5, sides=6)

                # 2e) 高架声屏障玻璃（仅 skyline_viaduct & spiral_interchange 高架段）
                if z0 > 4.0 and zone in ("spiral_interchange", "skyline_viaduct"):
                    gb_lo0 = _v_add(_v_add(c0, _v_scale(r0, side * (base_off + 46.0))), _v_scale(u0, 102.0))
                    gb_hi0 = _v_add(gb_lo0, _v_scale(u0, 175.0))
                    gb_lo1 = _v_add(_v_add(c1, _v_scale(r1, side * (base_off + 46.0))), _v_scale(u1, 102.0))
                    gb_hi1 = _v_add(gb_lo1, _v_scale(u1, 175.0))
                    n_in = _v_scale(r0, -side)
                    b_glass.add_quad("glass_barrier", gb_lo0, gb_hi0, gb_hi1, gb_lo1, (u_gb0, 0), (u_gb0, 1), (u_gb1, 1), (u_gb1, 0), n_in, n_in, n_in, n_in)

        # 2f) 首都高急弯外侧 2K 黄黑反光急弯导向牌（高架/立交弯道显著提升夜间过弯引导）
        if i % 12 == 0 and abs(pts[i].bank_deg) >= 2.2 and not is_boulevard_surface and not is_tunnel_tube:
            outer_side = 1.0 if pts[i].bank_deg > 0 else -1.0
            chev_base = _v_add(_v_add(c0, _v_scale(r0, outer_side * (rail_face_cm + 38.0))), _v_scale(u0, 100.0))
            chev_ctr = _v_add(chev_base, _v_scale(u0, 72.0))
            b_struct.add_box_oriented("steel", chev_ctr, f0, r0, u0, 10.0, 136.0, 74.0)
            uv_r = (0.0, 0.0, 1.0, 1.0) if outer_side < 0 else (1.0, 0.0, 0.0, 1.0)
            b_struct.add_sign_quad("chevron", _v_add(chev_ctr, _v_scale(f0, -6.5)), _v_scale(f0, -1.0), u0, 130.0, 68.0, uv_r)

        # 3) 倒梯形预应力混凝土高架箱梁与跨街门式/T 形桥墩（z > 0.6 m 全部实底承托，零底部悬空！）
        if z0 > 0.6:
            top_w = rail_face_cm + 58.0   # 776 cm（严密承托整条硬路肩+新泽西护栏）
            bot_w = rail_face_cm - 68.0
            tL0 = _v_add(c0, _v_scale(r0, -top_w))
            tR0 = _v_add(c0, _v_scale(r0, +top_w))
            tL1 = _v_add(c1, _v_scale(r1, -top_w))
            tR1 = _v_add(c1, _v_scale(r1, +top_w))
            bL0 = _v_add(_v_add(c0, _v_scale(r0, -bot_w)), _v_scale(u0, -155.0))
            bR0 = _v_add(_v_add(c0, _v_scale(r0, +bot_w)), _v_scale(u0, -155.0))
            bL1 = _v_add(_v_add(c1, _v_scale(r1, -bot_w)), _v_scale(u1, -155.0))
            bR1 = _v_add(_v_add(c1, _v_scale(r1, +bot_w)), _v_scale(u1, -155.0))
            nu0 = _v_scale(u0, -1.0)
            b_road.add_quad("concrete", bR0, bL0, bL1, bR1, (0, v_box0), (1, v_box0), (1, v_box1), (0, v_box1), nu0, nu0, nu0, nu0)
            n_sl = _v_norm(_v_add(_v_scale(r0, -1.0), _v_scale(u0, -0.55)))
            n_sr = _v_norm(_v_add(_v_scale(r0, +1.0), _v_scale(u0, -0.55)))
            b_road.add_quad("concrete", bL0, tL0, tL1, bL1, (0, v_box0), (1, v_box0), (1, v_box1), (0, v_box1), n_sl, n_sl, n_sl, n_sl)
            b_road.add_quad("concrete", tR0, bR0, bR1, tR1, (0, v_box0), (1, v_box0), (1, v_box1), (0, v_box1), n_sr, n_sr, n_sr, n_sr)

            # 每 44 m 立一座桥墩（严格 3D 避让全线任何下层道路，绝无立柱挡道！）
            if z0 > 2.2 and i % 22 == 0:
                pier_h = max(250.0, (z0 + 4.5) * 100.0)
                px_m, py_m = pts[i].x, pts[i].y
                near_lower = False
                for lp in pts[::4]:
                    if lp.z < z0 - 2.5 and ((px_m - lp.x) ** 2 + (py_m - lp.y) ** 2) < 16.5 ** 2:
                        near_lower = True
                        break
                if near_lower:
                    for ps in (-1.0, 1.0):
                        p_pos = _v_add(c0, _v_scale(f0, ps * 1550.0))
                        p_cd_x = p_pos[1] * 0.01
                        p_cd_y = p_pos[0] * 0.01
                        col_blocked = False
                        for lp in pts[::4]:
                            if lp.z < z0 - 2.5 and ((p_cd_x - lp.x) ** 2 + (p_cd_y - lp.y) ** 2) < 12.5 ** 2:
                                col_blocked = True
                                break
                        if not col_blocked:
                            p_top = (p_pos[0], p_pos[1], c0[2] - 150.0)
                            p_bot = (p_pos[0], p_pos[1], c0[2] - 150.0 - pier_h)
                            b_struct.add_cylinder_prism("concrete", p_bot, p_top, 115.0, 102.0, sides=8)
                else:
                    p_top = (c0[0], c0[1], c0[2] - 210.0)
                    p_bot = (c0[0], c0[1], c0[2] - 150.0 - pier_h)
                    b_struct.add_cylinder_prism("concrete", p_bot, p_top, 155.0, 132.0, sides=8)
                    cap_pos = (c0[0], c0[1], c0[2] - 195.0)
                    b_struct.add_box_oriented("concrete", cap_pos, f0, r0, (0, 0, 1), 240.0, rail_cm * 1.86, 125.0)

        # 4) 日本首都高风格 5 折面倒角封闭隧道（z <= -5.1 m：2K 洁白瓷砖下墙 + 安全出口 + 吸音暗顶 + 双排 LED 灯槽 + 外覆顶板）
        if is_tunnel_tube:
            tw = rail_face_cm + 56.0  # 774 cm（紧贴新泽西护栏外缘，零缝隙！）
            wall_h = 460.0            # 垂直白瓷砖墙高 4.6 m
            vault_h = 610.0           # 顶部净高 6.1 m
            chamfer_in = 145.0
            bl0 = _v_add(c0, _v_scale(r0, -tw))
            br0 = _v_add(c0, _v_scale(r0, +tw))
            bl1 = _v_add(c1, _v_scale(r1, -tw))
            br1 = _v_add(c1, _v_scale(r1, +tw))
            ml0 = _v_add(bl0, _v_scale(u0, wall_h))
            mr0 = _v_add(br0, _v_scale(u0, wall_h))
            ml1 = _v_add(bl1, _v_scale(u1, wall_h))
            mr1 = _v_add(br1, _v_scale(u1, wall_h))
            cl0 = _v_add(_v_add(c0, _v_scale(r0, -(tw - chamfer_in))), _v_scale(u0, vault_h))
            cr0 = _v_add(_v_add(c0, _v_scale(r0, +(tw - chamfer_in))), _v_scale(u0, vault_h))
            cl1 = _v_add(_v_add(c1, _v_scale(r1, -(tw - chamfer_in))), _v_scale(u1, vault_h))
            cr1 = _v_add(_v_add(c1, _v_scale(r1, +(tw - chamfer_in))), _v_scale(u1, vault_h))
            nu0 = _v_scale(u0, -1.0)
            # 左右 2K 白瓷砖+安全出口立墙（短周期折返 UV，两侧均从左至右正立可读且绝不拉丝！）
            b_struct.add_quad("tunnel_wall", bl0, bl1, ml1, ml0, (u_tun0, 0.0), (u_tun1, 0.0), (u_tun1, 1.0), (u_tun0, 1.0), r0, r1, r1, r0)
            b_struct.add_quad("tunnel_wall", br1, br0, mr0, mr1, (2.0 - u_tun1, 0.0), (2.0 - u_tun0, 0.0), (2.0 - u_tun0, 1.0), (2.0 - u_tun1, 1.0), _v_scale(r1, -1.0), _v_scale(r0, -1.0), _v_scale(r0, -1.0), _v_scale(r1, -1.0))
            # 两侧 45° 倒角混凝土拱肩 + 暗色吸音顶棚 + 外壳顶板（防止从外部看透隧道顶部）
            n_cl = _v_norm(_v_add(r0, _v_scale(u0, -1.0)))
            n_cr = _v_norm(_v_add(_v_scale(r0, -1.0), _v_scale(u0, -1.0)))
            b_struct.add_quad("concrete", ml0, cl0, cl1, ml1, (0, v_con0), (1, v_con0), (1, v_con1), (0, v_con1), n_cl, n_cl, n_cl, n_cl)
            b_struct.add_quad("concrete", cr0, mr0, mr1, cr1, (0, v_con0), (1, v_con0), (1, v_con1), (0, v_con1), n_cr, n_cr, n_cr, n_cr)
            b_struct.add_quad("concrete", cr0, cl0, cl1, cr1, (0, v_con0), (1, v_con0), (1, v_con1), (0, v_con1), nu0, nu0, nu0, nu0)
            # 外部覆顶板（封严隧道顶部与地面接缝）
            roof_z0 = max(c0[2] + vault_h + 45.0, -135.0)
            roof_z1 = max(c1[2] + vault_h + 45.0, -135.0)
            rtL0 = (bl0[0] - r0[0] * 380.0, bl0[1] - r0[1] * 380.0, roof_z0)
            rtR0 = (br0[0] + r0[0] * 380.0, br0[1] + r0[1] * 380.0, roof_z0)
            rtL1 = (bl1[0] - r1[0] * 380.0, bl1[1] - r1[1] * 380.0, roof_z1)
            rtR1 = (br1[0] + r1[0] * 380.0, br1[1] + r1[1] * 380.0, roof_z1)
            b_struct.add_quad("concrete", rtL0, rtR0, rtR1, rtL1, (0, v_con0), (1, v_con0), (1, v_con1), (0, v_con1), (0, 0, 1), (0, 0, 1), (0, 0, 1), (0, 0, 1))
            # 顶部双排嵌入式 HDR LED 灯槽 + 每 28 m 柔和冷白空气散射光幕
            for ls_off in (-330.0, 330.0):
                a0 = _v_add(_v_add(c0, _v_scale(r0, ls_off - 45.0)), _v_scale(u0, vault_h - 8.0))
                b0 = _v_add(_v_add(c0, _v_scale(r0, ls_off + 45.0)), _v_scale(u0, vault_h - 8.0))
                a1 = _v_add(_v_add(c1, _v_scale(r1, ls_off - 45.0)), _v_scale(u1, vault_h - 8.0))
                b1 = _v_add(_v_add(c1, _v_scale(r1, ls_off + 45.0)), _v_scale(u1, vault_h - 8.0))
                b_struct.add_quad("lightstrip", b0, a0, a1, b1, (0, 0), (1, 0), (1, 1), (0, 1), nu0, nu0, nu0, nu0)
            if i % 14 == 0:
                for ls_off in (-330.0, 330.0):
                    tc_top = _v_add(_v_add(c0, _v_scale(r0, ls_off)), _v_scale(u0, vault_h - 14.0))
                    tc_bot = _v_add(tc_top, _v_scale(u0, -420.0))
                    b_glass.add_cylinder_prism("lamp_cone", tc_top, tc_bot, 55.0, 290.0, sides=10, uv_v_scale=1.0 / 420.0)

        # 5) 8 棱渐细弧形鹅颈路灯矩阵（每 50 m 一对，自带灯头立体发光罩与柔和体积光锥，避开封闭隧道与跨线桥下）
        if i % 25 == 0 and not is_tunnel_tube:
            under_overpass = (is_boulevard_surface and 315.0 <= pts[i].y <= 365.0)
            if not under_overpass:
                lamp_off = 765.0 if is_boulevard_surface else (rail_face_cm + 36.0)
                lamp_z = 16.0 if is_boulevard_surface else 92.0
                for side in (-1.0, 1.0):
                    pole_base = _v_add(_v_add(c0, _v_scale(r0, side * lamp_off)), _v_scale(u0, lamp_z))
                    b_struct.add_curved_streetlamp(pole_base, f0, r0, u0, -side, cone_builder=b_glass)

        # 6) 首都高风格 X 形开放钢桁架龙门架 + 1:1 2K 中英双语指路牌（每 320 m 一座，避开跨线桥下、封闭隧道与敞口槽口）
        if i % 160 == 24 and not is_tunnel_tube and not is_cut_trench:
            under_overpass = (is_boulevard_surface and 295.0 <= pts[i].y <= 385.0)
            if not under_overpass:
                b_struct.add_truss_gantry(c0, f0, r0, u0, rail_face_cm + 42.0)

    # 6b) 首都高标准钢筋混凝土门式隧道洞口（入口与出口）：厚实门框 + 上方胸墙封土 + 黄黑反光限高警示梁 + 绿色发光隧道标牌
    for p_idx, out_sign in tunnel_portals:
        pc, pf, pr, pu = frames[p_idx]
        p_tw = rail_face_cm + 56.0  # 774 cm
        p_wall_w = 185.0
        p_depth = 340.0
        portal_top_z = max(pc[2] + 685.0, 65.0)
        head_bot_z = pc[2] + 585.0
        head_h = max(120.0, portal_top_z - head_bot_z)
        # 左右厚重门墩
        for side in (-1.0, 1.0):
            pier_h = portal_top_z - (pc[2] - 60.0)
            pier_ctr = _v_add((pc[0], pc[1], (pc[2] - 60.0) + pier_h * 0.5), _v_scale(pr, side * (p_tw + p_wall_w * 0.5)))
            b_struct.add_box_oriented("concrete", pier_ctr, pf, pr, (0, 0, 1), p_depth, p_wall_w, pier_h)
        # 洞门上部厚实混凝土胸墙（直抵地表 +0.65 m 彻底封严洞顶！）
        lintel_w = (p_tw + p_wall_w) * 2.0 + 420.0
        lintel_ctr = (pc[0], pc[1], head_bot_z + head_h * 0.5)
        b_struct.add_box_oriented("concrete", lintel_ctr, pf, pr, (0, 0, 1), p_depth + 40.0, lintel_w, head_h)
        # 洞门正面（朝向驶入/驶出车流）黄黑反光限高警示带 + 双语绿色隧道指示牌
        face_n = _v_scale(pf, out_sign)
        warn_ctr = _v_add((pc[0], pc[1], head_bot_z + 44.0), _v_scale(face_n, p_depth * 0.5 + 24.0))
        b_struct.add_sign_quad("chevron", warn_ctr, face_n, (0, 0, 1), p_tw * 1.92, 68.0, (0.0, 0.0, 1.0, 1.0))
        if out_sign < 0.0:
            sign_ctr = _v_add((pc[0], pc[1], head_bot_z + 185.0), _v_scale(face_n, p_depth * 0.5 + 26.0))
            b_struct.add_sign_quad("roadsign", sign_ctr, face_n, (0, 0, 1), 760.0, 220.0, (0.0, 0.0, 1.0, 1.0))

    # 7) 港湾双塔斜拉跨海大桥：82 m 倾斜渐细 A 形主塔 + 八棱水中承台 + 双面扇形 8 棱钢索
    bridge_indices = [i for i, p in enumerate(pts) if p.zone == "harbor_bridge"]
    if len(bridge_indices) > 80:
        for t_frac in (0.30, 0.70):
            ti = bridge_indices[int(len(bridge_indices) * t_frac)]
            tc, tf, tr, tu = frames[ti]
            foot_off = rail_face_cm + 275.0
            top_off = rail_face_cm + 90.0
            water_z = -450.0
            deck_z = tc[2]
            top_z = deck_z + 7800.0
            for side in (-1.0, 1.0):
                p_water = _v_add((tc[0], tc[1], water_z), _v_scale(tr, side * (foot_off + 70.0)))
                p_deck = _v_add((tc[0], tc[1], deck_z), _v_scale(tr, side * foot_off))
                p_top = _v_add((tc[0], tc[1], top_z), _v_scale(tr, side * top_off))
                # 巨型八棱水中承台基础 + 下塔柱 + 向内微倾的渐细上塔柱
                b_struct.add_cylinder_prism("concrete", p_water, (p_water[0], p_water[1], water_z + 700.0), 310.0, 270.0, sides=8)
                b_struct.add_cylinder_prism("concrete", p_water, p_deck, 240.0, 210.0, sides=8)
                b_struct.add_cylinder_prism("concrete", p_deck, p_top, 205.0, 118.0, sides=8)
                # 塔顶红色航空障碍警示灯
                b_struct.add_box_oriented("beacon_red", (p_top[0], p_top[1], p_top[2] + 95.0), tf, tr, (0, 0, 1), 115.0, 115.0, 135.0)
            # 3 道高低门式横梁 + 顶横梁建筑景观蓝青光带
            for bz, bh_beam, frac in ((1750.0, 320.0, 0.22), (4600.0, 290.0, 0.59), (6950.0, 340.0, 0.89)):
                span = foot_off * (1.0 - frac) + top_off * frac
                b_struct.add_box_oriented("concrete", _v_add(tc, (0.0, 0.0, bz)), tf, tr, (0, 0, 1), 260.0, span * 2.0 + 180.0, bh_beam)
            span_top = foot_off * 0.11 + top_off * 0.89
            b_struct.add_box_oriented("neon_cyan", _v_add(tc, (0.0, 0.0, 7180.0)), tf, tr, (0, 0, 1), 75.0, span_top * 2.0 + 140.0, 68.0)
            # 双面扇形 8 棱斜拉钢索（前后各 8 根，精准锚固于微倾塔柱）
            for k in range(1, 9):
                t_cable = 0.34 + 0.070 * k
                z_anchor = deck_z + 7800.0 * t_cable
                off_anchor = foot_off * (1.0 - t_cable) + top_off * t_cable
                for dsign in (-1, 1):
                    ai = (ti + dsign * k * 11) % n
                    ac, af, ar, au = frames[ai]
                    for side in (-1.0, 1.0):
                        p_t = _v_add((tc[0], tc[1], z_anchor), _v_scale(tr, side * (off_anchor - 50.0)))
                        p_b = _v_add(_v_add(ac, _v_scale(ar, side * (rail_face_cm + 36.0))), _v_scale(au, 95.0))
                        b_struct.add_cylinder_prism("steel", p_t, p_b, 13.0, 13.0, sides=8)

    # 8) 严格街区红线 + 13 点 3D 道路净空校验的有序东京都市建筑群（彻底告别随机乱摆与穿模！）
    rng = random.Random(202604)
    dense_pts = pts[::2]
    placed_aabbs: list[tuple[float, float, float, float]] = []
    buildings_placed = 0
    billboards_placed = 0
    bb_counter = 0

    def _can_place_building(bx: float, by: float, bw: float, bd: float, road_margin: float, bldg_gap: float) -> bool:
        # 1) 保持西北港湾海面开阔
        if (bx - bw * 0.5) < -68.0 and (by + bd * 0.5) > 575.0:
            return False
        # 2) 13 点足迹校验（4 角 + 4 边中点 + 4 四分点 + 中心），下穿隧道/敞口槽段额外加严净空至 17.5 m！
        hx, hy = bw * 0.5, bd * 0.5
        samples = (
            (bx, by),
            (bx - hx, by - hy), (bx + hx, by - hy), (bx + hx, by + hy), (bx - hx, by + hy),
            (bx, by - hy), (bx, by + hy), (bx - hx, by), (bx + hx, by),
            (bx - hx * 0.5, by - hy), (bx + hx * 0.5, by - hy),
            (bx - hx * 0.5, by + hy), (bx + hx * 0.5, by + hy),
        )
        m2 = road_margin * road_margin
        sub_m2 = max(road_margin, 17.5) ** 2
        for sx, sy in samples:
            for p in dense_pts:
                d2 = (sx - p.x) ** 2 + (sy - p.y) ** 2
                if d2 < (sub_m2 if p.z < -0.25 else m2):
                    return False
        # 3) AABB 建筑间安全巷道净距校验（零楼体互穿！）
        for ox, oy, ow, od in placed_aabbs:
            if abs(bx - ox) < 0.5 * (bw + ow) + bldg_gap and abs(by - oy) < 0.5 * (bd + od) + bldg_gap:
                return False
        return True

    # 8A) 银座/新宿风格连续沿街建筑红线街区（紧贴 7.6 m 宽人行道外沿 x = ±14.80 m，严格止于隧道引道前 y = 525 m！）
    for side in (-1.0, 1.0):
        street_face = "-x" if side > 0 else "+x"
        y_cursor = -148.0
        block_accum = 0.0
        idx_in_side = 0
        while y_cursor < 525.0:
            # 避让 y ≈ 340 m 正交跨线立交桥下通道（自然形成开阔立交十字广场）
            if 302.0 <= y_cursor <= 376.0:
                y_cursor = 378.0
                block_accum = 0.0
                continue
            bd = rng.choice((22.0, 26.0, 30.0, 34.0))
            bw = rng.choice((24.0, 28.0, 32.0))
            by = y_cursor + bd * 0.5
            bx = side * (14.80 + bw * 0.5)
            # 高度形成富有节奏感的银座-新宿天际线（中层商业楼与高耸写字楼错落呼应）
            if idx_in_side % 3 == 0:
                bh = rng.uniform(76.0, 128.0)
                style = "glass"
            elif idx_in_side % 3 == 1:
                bh = rng.uniform(42.0, 74.0)
                style = "stone"
            else:
                bh = rng.uniform(28.0, 56.0)
                style = "glass" if (idx_in_side % 2 == 0) else "stone"

            if _can_place_building(bx, by, bw, bd, road_margin=14.0, bldg_gap=2.2):
                placed_aabbs.append((bx, by, bw, bd))
                billboards_placed += _add_detailed_building(
                    _city_quad_for(bx, by), bx, by, bw, bd, bh, style, street_face, rng, bb_counter, base_z=0.16
                )
                bb_counter += 3
                buildings_placed += 1
            idx_in_side += 1
            y_cursor += bd + 2.6
            block_accum += bd + 2.6
            # 每 78 m 留出 14 m 宽标准交叉支路，形成真实城市街廓呼吸感！
            if block_accum >= 76.0:
                y_cursor += 14.0
                block_accum = 0.0

    # 8B) 正交棋盘都市中心街区网格（58 m × 58 m 标准街块 + 14 m 纵横城市干道，覆盖至东侧高架双侧！）
    for col in range(-4, 18):
        gx = -230.0 + col * 58.0
        for row in range(-4, 21):
            gy = -220.0 + row * 58.0
            # 避开已精雕的 neon_boulevard 沿街首排红线带
            if abs(gx) < 48.0 and -195.0 < gy < 575.0:
                continue
            bw = rng.choice((34.0, 38.0, 42.0))
            bd = rng.choice((34.0, 38.0, 42.0))
            if not _can_place_building(gx, gy, bw, bd, road_margin=14.6, bldg_gap=6.0):
                continue

            # 找到最近高架/大道，判断是否为临路地标楼（若是则朝向道路悬挂 1:1 商业灯箱）
            near_p = dense_pts[0]
            near_d2 = 1e18
            for p in dense_pts:
                d2 = (gx - p.x) ** 2 + (gy - p.y) ** 2
                if d2 < near_d2:
                    near_d2 = d2
                    near_p = p
            s_face: str | None = None
            if near_d2 < 62.0 * 62.0:
                dx_r = near_p.x - gx
                dy_r = near_p.y - gy
                if abs(dx_r) >= abs(dy_r):
                    s_face = "+x" if dx_r > 0 else "-x"
                else:
                    s_face = "+y" if dy_r > 0 else "-y"

            # 真实 CBD 中心高、近海低的天际线金字塔高度分布
            dist_cbd = math.hypot(gx - 190.0, gy - 340.0)
            cbd_factor = max(0.0, 1.0 - dist_cbd / 760.0)
            bh = rng.uniform(38.0, 72.0) + cbd_factor * rng.uniform(45.0, 125.0)
            style = "glass" if ((col + row) % 2 == 0 or bh > 95.0) else "stone"

            placed_aabbs.append((gx, gy, bw, bd))
            billboards_placed += _add_detailed_building(
                _city_quad_for(gx, gy), gx, gy, bw, bd, bh, style, s_face, rng, bb_counter
            )
            bb_counter += 2
            buildings_placed += 1

    # 9) 精确开槽城市基底地面（12 m 网格化，自动避让全部敞口 U 型槽与浅埋隧道口，彻底根治地面斜切淹没隧道！）
    b_ground = UeObjBuilder()
    sub_cut_pts = [(p.x, p.y) for p in pts if -7.65 < p.z < -0.15]
    cell_m = 12.0
    gx_min, gx_max = -264.0, 984.0
    gy_min, gy_max = -480.0, 1164.0
    nx_g = int(round((gx_max - gx_min) / cell_m))
    ny_g = int(round((gy_max - gy_min) / cell_m))
    cut_r2 = 11.4 * 11.4  # 敞口槽顶冠台肩外延至 13.5 m，此处 11.4 m 镂空保证 100% 净空 + 2.1 m 严密搭接零缝隙
    for iy in range(ny_g):
        y0_m = gy_min + iy * cell_m
        y1_m = y0_m + cell_m
        cy_m = 0.5 * (y0_m + y1_m)
        for ix in range(nx_g):
            x0_m = gx_min + ix * cell_m
            x1_m = x0_m + cell_m
            cx_m = 0.5 * (x0_m + x1_m)
            # 西北港湾水域留空给海面
            if cx_m < -72.0 and cy_m > 575.0:
                continue
            # 检查单元中心及 4 角是否侵入敞口隧道引道/浅埋隧道区，若是则自动开槽跳过！
            hit_cut = False
            for sx, sy in ((cx_m, cy_m), (x0_m + 1.0, y0_m + 1.0), (x1_m - 1.0, y0_m + 1.0), (x1_m - 1.0, y1_m - 1.0), (x0_m + 1.0, y1_m - 1.0)):
                for px, py in sub_cut_pts:
                    if (sx - px) ** 2 + (sy - py) ** 2 < cut_r2:
                        hit_cut = True
                        break
                if hit_cut:
                    break
            if hit_cut:
                continue
            # 短周期 UV [0..1] 杜绝大网格 FP16 拉伸
            b_ground.add_quad(
                "urban_ground",
                cd_to_ue(x0_m, y0_m, -1.35),
                cd_to_ue(x0_m, y1_m, -1.35),
                cd_to_ue(x1_m, y1_m, -1.35),
                cd_to_ue(x1_m, y0_m, -1.35),
                (0.0, 0.0), (0.0, 0.5), (0.5, 0.5), (0.5, 0.0),
                (0, 0, 1), (0, 0, 1), (0, 0, 1), (0, 0, 1),
            )

    # 港湾混凝土亲水防波海堤（清晰勾勒陆地与西北/北侧海湾边界）
    b_struct.add_box_oriented("concrete", cd_to_ue(-72.0, 870.0, -2.5), (1, 0, 0), (0, 1, 0), (0, 0, 1), 59000.0, 260.0, 280.0)
    b_struct.add_box_oriented("concrete", cd_to_ue(-166.0, 575.0, -2.5), (1, 0, 0), (0, 1, 0), (0, 0, 1), 260.0, 19000.0, 280.0)
    b_struct.add_box_oriented("concrete", cd_to_ue(456.0, 1164.0, -2.5), (1, 0, 0), (0, 1, 0), (0, 0, 1), 260.0, 105600.0, 280.0)

    # 港湾海面严格限定在海堤外侧水域（绝不侵入陆地与地下隧道！）
    b_ocean = UeObjBuilder()
    b_ocean.add_quad(
        "ocean",
        cd_to_ue(-1800.0, -600.0, -2.55),
        cd_to_ue(-1800.0, 2200.0, -2.55),
        cd_to_ue(-72.0, 2200.0, -2.55),
        cd_to_ue(-72.0, -600.0, -2.55),
        (0, 0), (0, 16), (12, 16), (12, 0),
        (0, 0, 1), (0, 0, 1), (0, 0, 1), (0, 0, 1),
    )
    b_ocean.add_quad(
        "ocean",
        cd_to_ue(-72.0, 1164.0, -2.55),
        cd_to_ue(-72.0, 2200.0, -2.55),
        cd_to_ue(1100.0, 2200.0, -2.55),
        cd_to_ue(1100.0, 1164.0, -2.55),
        (0, 0), (0, 8), (10, 8), (10, 0),
        (0, 0, 1), (0, 0, 1), (0, 0, 1), (0, 0, 1),
    )

    m_ocean = ASSETS.load_asset(f"{FS_MAT_DIR}/M_FourSeasons_Ocean")
    m_rock = ASSETS.load_asset(f"{FS_MAT_DIR}/M_FourSeasons_HeroRock")
    m_oak_bark = ASSETS.load_asset(f"{COAST_ROOT}/Materials/M_HeroOakBark")
    m_oak0 = ASSETS.load_asset(f"{FS_MAT_DIR}/M_FourSeasons_OakLeaf0")
    m_oak1 = ASSETS.load_asset(f"{FS_MAT_DIR}/M_FourSeasons_OakLeaf1")
    m_oak2 = ASSETS.load_asset(f"{FS_MAT_DIR}/M_FourSeasons_OakLeaf2")
    m_pp = ASSETS.load_asset(FS_PP_MAT_PATH)

    # 商业大道嵌入式铸铁树池篦子 + 严格竖直紧凑修剪行道树（移至 11.65 m 远离护栏与建筑，避开交叉口/斑马线/跨线桥/隧道！）
    street_trees: list[ue.Transform] = []
    for idx in range(0, n, 18):
        p = pts[idx]
        if not is_boulevard_arr[idx]:
            continue
        if p.y < -70.0 or p.y > 495.0:
            continue
        if 295.0 <= p.y <= 385.0:
            continue
        if any(abs(p.y - cy) < 18.0 for cy in crosswalk_ys):
            continue
        hr = math.radians(p.heading)
        rx, ry = math.cos(hr), math.sin(hr)
        c0, f0, r0, u0 = frames[idx]
        for side in (-1.0, 1.0):
            tx = p.x + side * rx * 11.65
            ty = p.y + side * ry * 11.65
            # 与花岗岩人行道齐平的深色铸铁树池边框（树干居中直立，冠幅严控在 4 m 内不穿护栏不撞墙！）
            b_struct.add_box_oriented("steel", cd_to_ue(tx, ty, p.z + 0.17), f0, r0, (0, 0, 1), 210.0, 210.0, 6.0)
            street_trees.append(ue.Transform(
                location=ue.Vector(*cd_to_ue(tx, ty, p.z + 0.10)),
                rotation=ue.Rotator(roll=0.0, pitch=0.0, yaw=rng.uniform(0.0, 360.0)),
                scale=ue.Vector(0.28, 0.28, 0.38),
            ))

    mesh_dir = f"{METRO_ROOT}/Meshes"
    city_mats = {
        "glass_facade": shared_mats["glass_facade"],
        "stone_facade": shared_mats["stone_facade"],
        "retail_podium": shared_mats["retail_podium"],
        "concrete": shared_mats["concrete"],
        "steel": shared_mats["steel"],
        "lightstrip": shared_mats["lightstrip"],
        "billboard": shared_mats["billboard"],
        "beacon_red": shared_mats["beacon_red"],
    }
    sm_city_quads = []
    with tempfile.TemporaryDirectory(prefix="metro_obj_") as tmp:
        tdir = Path(tmp)
        f_road = tdir / "SM_Metro_Road.obj"
        f_struct = tdir / "SM_Metro_Structures.obj"
        f_glass = tdir / "SM_Metro_GlassBarriers.obj"
        f_gnd = tdir / "SM_Metro_Ground.obj"
        f_sea = tdir / "SM_Metro_HarborOcean.obj"
        b_road.write(f_road)
        b_struct.write(f_struct)
        b_glass.write(f_glass)
        b_ground.write(f_gnd)
        b_ocean.write(f_sea)

        sm_road = _import_obj_mesh(f_road, mesh_dir, "SM_Metro_Road", {
            "metro_asphalt": shared_mats["metro_asphalt"],
            "concrete": shared_mats["concrete"],
            "sidewalk": shared_mats["sidewalk"],
            "road_marking": shared_mats["road_marking"],
        })
        sm_struct = _import_obj_mesh(f_struct, mesh_dir, "SM_Metro_Structures", {
            "concrete": shared_mats["concrete"],
            "steel": shared_mats["steel"],
            "lightstrip": shared_mats["lightstrip"],
            "roadsign": shared_mats["roadsign"],
            "chevron": shared_mats["chevron"],
            "tunnel_wall": shared_mats["tunnel_wall"],
            "neon_cyan": shared_mats["neon_cyan"],
            "beacon_red": shared_mats["beacon_red"],
        })
        sm_glass = _import_obj_mesh(f_glass, mesh_dir, "SM_Metro_GlassBarriers", {
            "glass_barrier": shared_mats["glass_barrier"],
            "lamp_cone": shared_mats["lamp_cone"],
        })
        for qi, bq in enumerate(b_city_quads):
            if not bq.verts:
                continue
            fq = tdir / f"SM_Metro_City_Q{qi}.obj"
            bq.write(fq)
            sm_city_quads.append((qi, _import_obj_mesh(fq, mesh_dir, f"SM_Metro_City_Q{qi}", city_mats)))
        sm_gnd = _import_obj_mesh(f_gnd, mesh_dir, "SM_Metro_Ground", {
            "urban_ground": shared_mats["urban_ground"],
        })
        sm_sea = _import_obj_mesh(f_sea, mesh_dir, "SM_Metro_HarborOcean", {
            "ocean": m_ocean or shared_mats["concrete"],
        })

    old_city_asset = f"{mesh_dir}/SM_Metro_Skyscrapers"
    if ASSETS.does_asset_exist(old_city_asset):
        ASSETS.delete_asset(old_city_asset)

    map_path = f"{METRO_ROOT}/MetroInterchange"
    _open_clean_level(map_path)
    spawn_dynamic_atmosphere_rig(
        m_pp,
        sky_dome_mesh=sky_dome_mesh,
        sky_dome_mat=shared_mats.get("sky_dome_metro") or shared_mats.get("sky_dome"),
        cloud_mat=shared_mats.get("volumetric_cloud_metro") or shared_mats.get("volumetric_cloud"),
    )
    _spawn_static_mesh_actor(sm_road, "MetroRoadMesh")
    _spawn_static_mesh_actor(sm_struct, "MetroStructuresMesh")
    _spawn_static_mesh_actor(sm_glass, "MetroGlassBarriers", cast_shadow=False)
    for qi, sm_q in sm_city_quads:
        _spawn_static_mesh_actor(sm_q, f"MetroSkyscrapersQ{qi}")
    _spawn_static_mesh_actor(sm_gnd, "MetroCityGround", cast_shadow=False)
    _spawn_static_mesh_actor(sm_sea, "MetroHarborOcean", cast_shadow=False)

    oak_mesh = ASSETS.load_asset(f"{COAST_ROOT}/Meshes/HeroOak")
    if oak_mesh and m_oak0 and street_trees:
        _spawn_hism_actor("MetroBoulevardTrees", oak_mesh, [m_oak_bark or m_rock, m_oak0, m_oak1, m_oak2], street_trees, cull_end_cm=32000, wpo_disable_cm=9500)

    if not LEVELS.save_current_level():
        raise RuntimeError(f"[Flagship] 保存关卡失败: {map_path}")
    ue.log(f"[Flagship] Saved {map_path} (buildings={buildings_placed}, billboards={billboards_placed}, street_trees={len(street_trees)})")


# ---------------------------------------------------------------------------
# 6. 刷新 shader_prewarm_manifest.json（精准覆盖 3 张旗舰图 + 车辆 + 驾驶舱 + 共享 FX）
# ---------------------------------------------------------------------------


def upgrade_four_seasons_sky(shared_mats: dict[str, Any], sky_dome_mesh) -> None:
    """原地升级 FourSeasons（海滨山海长廊）关卡的天空穹顶与动态 3D 体积云，使其与另两大旗舰世界同步高精表现。"""
    fs_map = "/Game/Maps/FourSeasons/FourSeasons"
    if not ASSETS.does_asset_exist(fs_map):
        ue.log_warning(f"[Flagship] FourSeasons level missing, skipping sky patch: {fs_map}")
        return
    if not LEVELS.load_level(fs_map):
        raise RuntimeError(f"[Flagship] 加载 FourSeasons 关卡失败: {fs_map}")

    for act in list(ACTORS.get_all_level_actors()):
        lbl = act.get_actor_label()
        if lbl == "CoastalSkyDome":
            ACTORS.destroy_actor(act)
            continue
        if isinstance(act, ue.VolumetricCloud):
            vc = act.get_component_by_class(ue.VolumetricCloudComponent)
            if vc is not None:
                coast_vc = shared_mats.get("volumetric_cloud_coast") or shared_mats.get("volumetric_cloud")
                if coast_vc is not None:
                    vc.set_editor_property("material", coast_vc)
                vc.set_editor_property("layer_bottom_altitude", 2.65)
                vc.set_editor_property("layer_height", 5.8)
                vc.set_editor_property("tracing_max_distance", 85.0)
                vc.set_editor_property("view_sample_count_scale", 1.0)
                try:
                    vc.set_editor_property("use_per_sample_atmospheric_light_transmittance", True)
                except Exception:
                    pass

    engine_sky_sphere = ue.load_asset("/Engine/EngineSky/SM_SkySphere")
    use_sky_mesh = engine_sky_sphere if engine_sky_sphere is not None else sky_dome_mesh
    use_sky_scale = (1000.0, 1000.0, 1000.0) if engine_sky_sphere is not None else (42.0, 42.0, 42.0)
    if use_sky_mesh is not None:
        dome_act = _spawn_static_mesh_actor(
            use_sky_mesh,
            "CoastalSkyDome",
            loc=(0.0, 0.0, 0.0),
            scale=use_sky_scale,
            cast_shadow=False,
        )
        coast_sky = shared_mats.get("sky_dome_coast") or shared_mats.get("sky_dome")
        if coast_sky is not None:
            dome_act.static_mesh_component.set_material(0, coast_sky)

    if not LEVELS.save_current_level():
        raise RuntimeError(f"[Flagship] 保存 FourSeasons 天空升级失败: {fs_map}")
    ue.log(f"[Flagship] Upgraded FourSeasons sky dome & volumetric clouds: {fs_map}")


def refresh_shader_prewarm_manifest() -> None:
    scan_roots = (
        "/Game/CoastSprint/Vehicles",
        "/Game/CoastSprint/Cockpit",
        "/Game/Maps/FourSeasons/Materials",
        "/Game/Maps/FourSeasons/FX",
        "/Game/Maps/FlagshipShared/Materials",
        "/Game/Maps/FlagshipShared/Meshes",
        "/Game/Maps/MountainTouge/Meshes",
        "/Game/Maps/MetroInterchange/Meshes",
    )
    materials: list[str] = []
    meshes: list[str] = []
    seen_mat: set[str] = set()
    seen_mesh: set[str] = set()

    for root in scan_roots:
        if not ASSETS.does_directory_exist(root):
            continue
        for asset_path in ASSETS.list_assets(root, recursive=True, include_folder=False):
            clean = asset_path.split(".")[0]
            data = ASSETS.find_asset_data(clean)
            if not data or not data.is_valid():
                continue
            cls_name = str(data.asset_class_path.asset_name)
            obj_path = f"{clean}.{clean.rsplit('/', 1)[-1]}"
            if cls_name in ("Material", "MaterialInstanceConstant"):
                if obj_path not in seen_mat:
                    seen_mat.add(obj_path)
                    materials.append(obj_path)
            elif cls_name == "StaticMesh":
                if obj_path not in seen_mesh:
                    seen_mesh.add(obj_path)
                    meshes.append(obj_path)

    materials.sort()
    meshes.sort()
    payload = {
        "schema_version": 2,
        "generated_by": "ue5/Tools/build_flagship_worlds.py",
        "materials": materials,
        "meshes": meshes,
    }
    MANIFEST_OUT.parent.mkdir(parents=True, exist_ok=True)
    MANIFEST_OUT.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    ue.log(f"[Flagship] Refreshed {MANIFEST_OUT}: {len(materials)} materials, {len(meshes)} meshes")


def main() -> None:
    mpc = extend_global_mpc()
    city_tex = import_authored_city_textures()
    shared_mats = build_shared_flagship_materials(mpc, city_tex)
    sky_dome_mesh = _build_coastal_skydome_mesh(shared_mats["sky_dome"])
    build_mountain_touge_world(shared_mats, sky_dome_mesh)
    build_metro_interchange_world(shared_mats, sky_dome_mesh)
    upgrade_four_seasons_sky(shared_mats, sky_dome_mesh)
    refresh_shader_prewarm_manifest()
    ue.log("[Flagship] ALL_FLAGSHIP_WORLDS_BUILT_OK")


if __name__ == "__main__":
    main()
