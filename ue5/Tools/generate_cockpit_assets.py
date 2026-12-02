"""生成高质感 GT 跑车 3D 驾驶舱静态网格（.obj）、2K 超清仪表盘/中控屏贴图与 4 套室内 PBR 纹理（.png）。

坐标系完全对齐 UE5 车辆局部坐标系（厘米单位）：
  +X 向前（车头方向）
  +Y 向右（副驾方向，左舵主驾在 Y = -34 cm）
  +Z 向上（车顶方向，地面 Z = 0）

输出目录：B:\\AI agent\\CoastalDriveUE5\\Import\\Cockpit\\
  - SM_Cockpit_Shell.obj          一体化流线皮革仪表罩、层次中控台、空调出风口、内嵌圆角中控屏、织物 A 柱、无框后视镜、随车漆联动引擎盖
  - SM_Cockpit_SteeringWheel.obj  高精度 D 型人体工学运动方向盘 + 金属换挡拨片
  - SM_Cockpit_Needle.obj         独立 3D 发光红色锥形仪表指针 + 拉丝金属针帽
  - T_Cockpit_GaugeFace.png       2048x1024 超清抗锯齿运动双圆仪表盘底图
  - T_Cockpit_Infotainment.png    1024x512 超清暗夜海岸导航与车况中控屏贴图
  - T_Cockpit_Leather_Nor/Rough.png      1024x1024 Nappa 细粒皮革法线与粗糙度
  - T_Cockpit_Alcantara_Nor/Rough.png    1024x1024 Alcantara 翻毛微绒法线与粗糙度
  - T_Cockpit_Carbon_Diff/Nor/Rough.png  1024x1024 2x2 斜纹碳纤维 PBR 贴图
  - T_Cockpit_Brushed_Nor/Rough.png      1024x1024 拉丝铝合金法线与粗糙度
"""

from __future__ import annotations

import math
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont

OUT_DIR = Path(__file__).resolve().parents[1] / "Import" / "Cockpit"

# 关键人体工程学基准常量（与 CareerBridgeGameMode.cpp 1:1 严格对齐！）
# 主驾眼点: X = -16, Y = -34, Z = 114.5 cm, 下俯 -5.2°
# 转向柱中心: X = 25, Y = -34, Z = 81.5 cm, 倾角 Pitch = -18°
# 仪表盘平面中心: X = 49.5, Y = -34, Z = 96.5 cm, 倾角 Pitch = -14°
DRIVER_Y = -34.0
GAUGE_CENTER = (49.5, DRIVER_Y, 96.5)
GAUGE_PITCH_DEG = 14.0
GAUGE_WIDTH = 31.0   # 左右跨度 (cm)
GAUGE_HEIGHT = 15.5  # 上下高度 (cm)
SPEED_DIAL_LOCAL_U = -7.85
RPM_DIAL_LOCAL_U = +7.85
DIAL_LOCAL_V = 0.0


class ObjBuilder:
    """轻量多材质槽 OBJ 构建器，自动生成平滑法线与标准 UV（UE5 直接按槽赋材）。"""

    def __init__(self) -> None:
        self.verts: list[tuple[float, float, float]] = []
        self.uvs: list[tuple[float, float]] = []
        self.normals: list[tuple[float, float, float]] = []
        self.groups: dict[str, list[tuple[tuple[int, int, int], tuple[int, int, int], tuple[int, int, int]]]] = {}

    def _add_v(self, p: np.ndarray) -> int:
        self.verts.append((float(p[0]), float(p[1]), float(p[2])))
        return len(self.verts)

    def _add_uv(self, u: float, v: float) -> int:
        self.uvs.append((float(u), float(v)))
        return len(self.uvs)

    def _add_n(self, n: np.ndarray) -> int:
        ln = float(np.linalg.norm(n))
        n = (n / ln) if ln > 1e-8 else np.array([0.0, 0.0, 1.0])
        self.normals.append((float(n[0]), float(n[1]), float(n[2])))
        return len(self.normals)

    def add_tri(
        self,
        mat: str,
        p0: np.ndarray,
        p1: np.ndarray,
        p2: np.ndarray,
        uv0=(0.0, 0.0),
        uv1=(1.0, 0.0),
        uv2=(0.0, 1.0),
        n0: np.ndarray | None = None,
        n1: np.ndarray | None = None,
        n2: np.ndarray | None = None,
    ) -> None:
        if n0 is None or n1 is None or n2 is None:
            fn = np.cross(p1 - p0, p2 - p0)
            n0 = fn if n0 is None else n0
            n1 = fn if n1 is None else n1
            n2 = fn if n2 is None else n2
        v0, v1, v2 = self._add_v(p0), self._add_v(p1), self._add_v(p2)
        t0, t1, t2 = self._add_uv(*uv0), self._add_uv(*uv1), self._add_uv(*uv2)
        k0, k1, k2 = self._add_n(n0), self._add_n(n1), self._add_n(n2)
        self.groups.setdefault(mat, []).append(((v0, t0, k0), (v1, t1, k1), (v2, t2, k2)))

    def add_quad(
        self,
        mat: str,
        p0: np.ndarray,
        p1: np.ndarray,
        p2: np.ndarray,
        p3: np.ndarray,
        uv0=(0.0, 0.0),
        uv1=(1.0, 0.0),
        uv2=(1.0, 1.0),
        uv3=(0.0, 1.0),
        n0: np.ndarray | None = None,
        n1: np.ndarray | None = None,
        n2: np.ndarray | None = None,
        n3: np.ndarray | None = None,
    ) -> None:
        self.add_tri(mat, p0, p1, p2, uv0, uv1, uv2, n0, n1, n2)
        self.add_tri(mat, p0, p2, p3, uv0, uv2, uv3, n0, n2, n3)

    def add_box(
        self,
        mat: str,
        center: tuple[float, float, float],
        size: tuple[float, float, float],
        rot_xyz_deg: tuple[float, float, float] = (0.0, 0.0, 0.0),
    ) -> None:
        hx, hy, hz = size[0] * 0.5, size[1] * 0.5, size[2] * 0.5
        R = rot_matrix_xyz(*rot_xyz_deg)
        c = np.array(center, dtype=float)
        corners = np.array(
            [
                [-hx, -hy, -hz],
                [+hx, -hy, -hz],
                [+hx, +hy, -hz],
                [-hx, +hy, -hz],
                [-hx, -hy, +hz],
                [+hx, -hy, +hz],
                [+hx, +hy, +hz],
                [-hx, +hy, +hz],
            ],
            dtype=float,
        )
        pts = (corners @ R.T) + c
        faces = [
            (0, 3, 2, 1),
            (4, 5, 6, 7),
            (0, 1, 5, 4),
            (2, 3, 7, 6),
            (1, 2, 6, 5),
            (3, 0, 4, 7),
        ]
        for a, b, d, e in faces:
            self.add_quad(mat, pts[a], pts[b], pts[d], pts[e])

    def add_loft(
        self,
        mat: str,
        rings: list[np.ndarray],
        closed_u: bool = False,
        closed_v: bool = False,
        smooth: bool = True,
        cap_start: bool = False,
        cap_end: bool = False,
        uv_scale: tuple[float, float] = (1.0, 1.0),
    ) -> None:
        n_rings = len(rings)
        m = len(rings[0])
        grid = np.stack(rings, axis=0)

        v_norms = np.zeros_like(grid)
        if smooth:
            for i in range(n_rings):
                i_prev = (i - 1) % n_rings if closed_v else max(0, i - 1)
                i_next = (i + 1) % n_rings if closed_v else min(n_rings - 1, i + 1)
                tv = grid[i_next] - grid[i_prev]
                for j in range(m):
                    j_prev = (j - 1) % m if closed_u else max(0, j - 1)
                    j_next = (j + 1) % m if closed_u else min(m - 1, j + 1)
                    tu = grid[i, j_next] - grid[i, j_prev]
                    n = np.cross(tv[j], tu)
                    ln = float(np.linalg.norm(n))
                    v_norms[i, j] = n / ln if ln > 1e-8 else np.array([0.0, 0.0, 1.0])

        i_end = n_rings if closed_v else n_rings - 1
        j_end = m if closed_u else m - 1
        su, sv = uv_scale
        for i in range(i_end):
            i2 = (i + 1) % n_rings
            v0_uv = (i / max(1, i_end)) * sv
            v1_uv = ((i + 1) / max(1, i_end)) * sv
            for j in range(j_end):
                j2 = (j + 1) % m
                u0_uv = (j / max(1, j_end)) * su
                u1_uv = ((j + 1) / max(1, j_end)) * su
                p00, p10 = grid[i, j], grid[i2, j]
                p11, p01 = grid[i2, j2], grid[i, j2]
                if smooth:
                    self.add_quad(
                        mat, p00, p10, p11, p01,
                        (u0_uv, v0_uv), (u0_uv, v1_uv), (u1_uv, v1_uv), (u1_uv, v0_uv),
                        v_norms[i, j], v_norms[i2, j], v_norms[i2, j2], v_norms[i, j2],
                    )
                else:
                    self.add_quad(
                        mat, p00, p10, p11, p01,
                        (u0_uv, v0_uv), (u0_uv, v1_uv), (u1_uv, v1_uv), (u1_uv, v0_uv),
                    )

        if cap_start and closed_u:
            ctr = grid[0].mean(axis=0)
            for j in range(m):
                j2 = (j + 1) % m
                self.add_tri(mat, ctr, grid[0, j2], grid[0, j])
        if cap_end and closed_u:
            ctr = grid[-1].mean(axis=0)
            for j in range(m):
                j2 = (j + 1) % m
                self.add_tri(mat, ctr, grid[-1, j], grid[-1, j2])

    def add_tube(
        self,
        mat: str,
        path: list[np.ndarray],
        radii_y: list[float],
        radii_z: list[float] | None = None,
        sides: int = 16,
        cap_start: bool = True,
        cap_end: bool = True,
        uv_scale: tuple[float, float] = (1.0, 2.0),
    ) -> None:
        if radii_z is None:
            radii_z = radii_y
        rings: list[np.ndarray] = []
        n = len(path)
        prev_up = np.array([0.0, 0.0, 1.0])
        for i in range(n):
            if i == 0:
                t = path[1] - path[0]
            elif i == n - 1:
                t = path[-1] - path[-2]
            else:
                t = path[i + 1] - path[i - 1]
            t = t / max(1e-8, float(np.linalg.norm(t)))
            up_cand = prev_up
            if abs(float(np.dot(t, up_cand))) > 0.92:
                up_cand = np.array([1.0, 0.0, 0.0])
            side = np.cross(up_cand, t)
            side = side / max(1e-8, float(np.linalg.norm(side)))
            up = np.cross(t, side)
            prev_up = up
            ang = np.linspace(0.0, 2.0 * math.pi, sides, endpoint=False)
            ry, rz = radii_y[i], radii_z[i]
            ring = np.array([path[i] + side * (ry * math.cos(a)) + up * (rz * math.sin(a)) for a in ang])
            rings.append(ring)
        self.add_loft(
            mat, rings, closed_u=True, closed_v=False, smooth=True,
            cap_start=cap_start, cap_end=cap_end, uv_scale=uv_scale,
        )

    def add_cylinder_x(
        self,
        mat: str,
        x0: float,
        x1: float,
        cy: float,
        cz: float,
        r0: float,
        r1: float,
        sides: int = 32,
        cap_start: bool = True,
        cap_end: bool = True,
    ) -> None:
        ang = np.linspace(0.0, 2.0 * math.pi, sides, endpoint=False)
        ring0 = np.array([[x0, cy + r0 * math.cos(a), cz + r0 * math.sin(a)] for a in ang])
        ring1 = np.array([[x1, cy + r1 * math.cos(a), cz + r1 * math.sin(a)] for a in ang])
        self.add_loft(mat, [ring0, ring1], closed_u=True, closed_v=False, smooth=True, cap_start=cap_start, cap_end=cap_end)

    def write(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        mtl_name = path.stem + ".mtl"
        mtl_path = path.with_suffix(".mtl")
        lines = [f"mtllib {mtl_name}\n"]
        # UE5 OBJ 导入器会自动将右手系 Y 取反转为左手系；写出前预取反 Y 并反转三角绕序以实现 1:1 精确对齐
        for x, y, z in self.verts:
            lines.append(f"v {x:.4f} {-y:.4f} {z:.4f}\n")
        for u, v in self.uvs:
            lines.append(f"vt {u:.5f} {v:.5f}\n")
        for nx, ny, nz in self.normals:
            lines.append(f"vn {nx:.5f} {-ny:.5f} {nz:.5f}\n")
        for mat, tris in self.groups.items():
            lines.append(f"g {mat}\n")
            lines.append(f"usemtl {mat}\n")
            for (v0, t0, k0), (v1, t1, k1), (v2, t2, k2) in tris:
                lines.append(f"f {v0}/{t0}/{k0} {v2}/{t2}/{k2} {v1}/{t1}/{k1}\n")
        path.write_text("".join(lines), encoding="utf-8")

        mtl_lines = [f"newmtl {mat}\nKd 0.5 0.5 0.5\n\n" for mat in self.groups]
        mtl_path.write_text("".join(mtl_lines), encoding="utf-8")
        print(f"  [OBJ] {path.name}: {len(self.verts)} verts, {sum(len(t) for t in self.groups.values())} tris, slots={list(self.groups.keys())}")


def rot_matrix_xyz(rx_deg: float, ry_deg: float, rz_deg: float) -> np.ndarray:
    rx, ry, rz = math.radians(rx_deg), math.radians(ry_deg), math.radians(rz_deg)
    cx, sx = math.cos(rx), math.sin(rx)
    cy, sy = math.cos(ry), math.sin(ry)
    cz, sz = math.cos(rz), math.sin(rz)
    Rx = np.array([[1, 0, 0], [0, cx, -sx], [0, sx, cx]])
    Ry = np.array([[cy, 0, sy], [0, 1, 0], [-sy, 0, cy]])
    Rz = np.array([[cz, -sz, 0], [sz, cz, 0], [0, 0, 1]])
    return Rz @ Ry @ Rx


def gauge_plane_point(u: float, v: float, depth_offset: float = 0.0) -> np.ndarray:
    pitch = math.radians(GAUGE_PITCH_DEG)
    n_dir = np.array([-math.cos(pitch), 0.0, math.sin(pitch)])
    v_dir = np.array([math.sin(pitch), 0.0, math.cos(pitch)])
    u_dir = np.array([0.0, 1.0, 0.0])
    c = np.array(GAUGE_CENTER, dtype=float)
    return c + u_dir * u + v_dir * v + n_dir * depth_offset


def _rounded_rect_ring(
    w: float, h: float, r: float, n_corner: int = 6
) -> list[tuple[float, float]]:
    """生成顺时针封闭圆角矩形轮廓点 (u, v)。"""
    hw, hh = w * 0.5, h * 0.5
    r = min(r, hw * 0.9, hh * 0.9)
    centers = [
        (+hw - r, +hh - r, 0.0, math.pi * 0.5),
        (-hw + r, +hh - r, math.pi * 0.5, math.pi),
        (-hw + r, -hh + r, math.pi, math.pi * 1.5),
        (+hw - r, -hh + r, math.pi * 1.5, math.pi * 2.0),
    ]
    pts: list[tuple[float, float]] = []
    for cx, cy, a0, a1 in centers:
        for k in range(n_corner):
            a = a0 + (a1 - a0) * (k / n_corner)
            pts.append((cx + r * math.cos(a), cy + r * math.sin(a)))
    return pts


def build_cockpit_shell() -> ObjBuilder:
    b = ObjBuilder()

    # 1) 随玩家车漆联动的 GT 引擎盖前缘 + 双侧肌肉感翼子板
    nx_hood, ny_hood = 18, 32
    hood_rings: list[np.ndarray] = []
    for ix in range(nx_hood):
        tx = ix / (nx_hood - 1)
        x = 76.0 + tx * 124.0
        ring = []
        for iy in range(ny_hood):
            ty = iy / (ny_hood - 1) * 2.0 - 1.0
            half_w = 80.5 - 11.0 * (tx ** 1.55)
            y = ty * half_w
            fender_bulge = 4.4 * math.exp(-((abs(ty) - 0.72) ** 2) / 0.042) * (1.0 - 0.35 * tx)
            center_crease = 1.5 * math.exp(-(ty ** 2) / 0.075) * (1.0 - 0.5 * tx)
            crown = -3.8 * (ty ** 4)
            z = 90.5 - 17.5 * (tx ** 1.15) + fender_bulge + center_crease + crown
            ring.append(np.array([x, y, z]))
        hood_rings.append(np.array(ring))
    b.add_loft("Mat_CarPaint", hood_rings, closed_u=False, closed_v=False, smooth=True)

    # 前风挡底沿黑色集雨板 & 贴合雨刮片
    b.add_box("Mat_TrimDark", (73.5, 0.0, 89.2), (12.0, 152.0, 2.8), (0.0, -8.0, 0.0))
    b.add_box("Mat_TrimDark", (76.2, -24.0, 91.0), (1.8, 54.0, 1.1), (0.0, 0.0, 6.0))
    b.add_box("Mat_TrimDark", (77.6, 22.0, 90.6), (1.6, 48.0, 1.0), (0.0, 0.0, 8.0))

    # 2) 环抱式 Alcantara / 细粒皮革中控台上盖（在主驾仪表位置平滑隆起并完美衔接一体仪表罩！）
    ny_dash = 48
    dash_profile_x = [29.0, 35.0, 44.0, 56.0, 68.0, 75.0]
    dash_rings: list[np.ndarray] = []
    for k, x_base in enumerate(dash_profile_x):
        ring = []
        for iy in range(ny_dash):
            ty = iy / (ny_dash - 1) * 2.0 - 1.0
            y = ty * 74.5
            wrap_x = -9.0 * (ty ** 2)
            x = x_base + wrap_x
            # 主驾侧平滑下凹形成仪表座槽，绝不切穿或遮挡双圆表盘
            gauge_cut = math.exp(-(((y - DRIVER_Y) / 18.2) ** 4))
            # 副驾侧微弧形层次起伏
            pass_wave = 1.6 * math.exp(-(((y - 26.0) / 28.0) ** 2))
            if k == 0:
                z = 74.0 - 3.8 * gauge_cut
            elif k == 1:
                z = 85.2 - 7.8 * gauge_cut + 0.6 * pass_wave
            elif k == 2:
                z = 89.6 - 7.2 * gauge_cut + 1.1 * pass_wave
            elif k == 3:
                z = 92.2 - 1.2 * gauge_cut + 0.8 * pass_wave
            elif k == 4:
                z = 92.4 + 0.6 * gauge_cut
            else:
                z = 91.5
            ring.append(np.array([x, y, z]))
        dash_rings.append(np.array(ring))
    b.add_loft("Mat_Alcantara", dash_rings, closed_u=False, closed_v=False, smooth=True, uv_scale=(4.0, 2.0))

    # 中控台前缘真皮包覆立面 + 下护板
    front_top = dash_rings[1].copy()
    front_mid = dash_rings[0].copy()
    front_bot = front_mid.copy()
    front_bot[:, 2] -= 20.0
    front_bot[:, 0] += 7.0
    b.add_loft("Mat_Leather_Dark", [front_bot, front_mid, front_top], closed_u=False, closed_v=False, smooth=True, uv_scale=(4.0, 1.5))

    # 中控台拉丝铝贯通饰条 + 暖橙精细双缝线滚边
    trim_pts, stitch_pts = [], []
    for iy in range(28):
        ty = iy / 27.0
        y = -11.0 + ty * 82.0
        tn = y / 74.5
        x = 34.0 - 9.0 * (tn ** 2)
        z = 83.8 + 1.1 * math.sin(ty * math.pi)
        trim_pts.append(np.array([x, y, z]))
        stitch_pts.append(np.array([x + 0.8, y, z + 3.2]))
    b.add_tube("Mat_BrushedMetal", trim_pts, [0.78] * len(trim_pts), [0.95] * len(trim_pts), sides=12)
    b.add_tube("Mat_AccentOrange", stitch_pts, [0.22] * len(stitch_pts), [0.22] * len(stitch_pts), sides=8)

    # 3) 一体化封闭曲面 GT 仪表遮光罩（Binnacle Cowling）—— 彻底取代旧版矩形灰盒与悬浮薄黑弧条！
    # 采用圆角跑道形截面向前收拢并无缝融入中控台，外层 Nappa 皮革，内腔哑光碳纤消光
    inner_contour = _rounded_rect_ring(GAUGE_WIDTH + 1.4, GAUGE_HEIGHT + 1.2, 6.2, n_corner=8)
    outer_contour = _rounded_rect_ring(GAUGE_WIDTH + 5.2, GAUGE_HEIGHT + 4.4, 7.6, n_corner=8)
    n_c = len(inner_contour)

    # 构造闭合环形断面（内壁底 -> 内壁前唇 -> 外壁圆润翻边 -> 外壁后延无缝插入中控台）
    # (scale_contour: 0=inner, 1=outer, extra_u, extra_v, depth_cm)
    binnacle_slices = [
        (0.0,  0.0,  0.0, -1.6),   # 深邃内腔底边
        (0.0,  0.0,  0.0, +2.6),   # 内腔中段
        (0.0,  0.2,  0.4, +6.2),   # 内腔上唇前缘（向驾驶员方向遮光）
        (0.35, 0.5,  0.8, +7.2),   # 圆润前檐倒角 1
        (0.75, 0.6,  1.0, +6.7),   # 圆润前檐倒角 2
        (1.0,  0.4,  0.8, +4.4),   # 外壳肩线
        (1.0,  0.8, -0.2, -1.5),   # 外壳中段后收
        (1.0,  1.6, -2.8, -9.5),   # 外壳后裙深入中控台本体，零悬空缝隙！
    ]
    hood_rings: list[np.ndarray] = []
    for t_out, ex_u, ex_v, d_base in binnacle_slices:
        ring = []
        for idx in range(n_c):
            iu, iv = inner_contour[idx]
            ou, ov = outer_contour[idx]
            u = iu * (1.0 - t_out) + ou * t_out
            v = iv * (1.0 - t_out) + ov * t_out
            # 上檐略深（遮阳罩挑出）、下沿收短（不挡方向盘视线）
            top_factor = max(0.0, min(1.0, (v + 7.5) / 15.0))
            d_eff = d_base * (0.35 + 0.65 * top_factor) if d_base > 0 else d_base
            # 外壳底部向下延展融入中控台，不留底缝
            v_eff = v + ex_v
            if t_out > 0.6 and v < -4.0:
                v_eff -= 5.0 * t_out
            u_eff = u + math.copysign(ex_u, u) if abs(u) > 0.1 else u
            ring.append(gauge_plane_point(u_eff, v_eff, d_eff))
        hood_rings.append(np.array(ring))
    b.add_loft("Mat_Leather_Dark", hood_rings, closed_u=True, closed_v=False, smooth=True, uv_scale=(3.0, 2.0))

    # 仪表罩顶部细橙红对比缝线弧（精准贴合前檐圆润唇弧外缘，零穿模）
    brow_pts = []
    for k in range(29):
        ang = math.radians(18.0 + k / 28.0 * 144.0)
        u = (GAUGE_WIDTH * 0.5 + 1.55) * math.cos(ang)
        v = (GAUGE_HEIGHT * 0.5 + 1.45) * math.sin(ang) + 0.85
        top_f = max(0.0, min(1.0, (v + 7.5) / 15.0))
        d_lip = 7.28 * (0.35 + 0.65 * top_f)
        brow_pts.append(gauge_plane_point(u, v, d_lip))
    b.add_tube("Mat_AccentOrange", brow_pts, [0.18] * len(brow_pts), [0.18] * len(brow_pts), sides=10)

    # 碳纤维圆角背板（完全收容于仪表罩内腔，绝不漏出方角！）
    back_ring = [gauge_plane_point(u, v, -0.45) for u, v in inner_contour]
    back_ctr = gauge_plane_point(0.0, 0.0, -0.45)
    for idx in range(n_c):
        nxt = (idx + 1) % n_c
        b.add_tri("Mat_Carbon", back_ctr, back_ring[nxt], back_ring[idx])

    # 发光仪表盘面（严格按 31.0 x 15.5 cm 精确 UV 映射 2048x1024 贴图，置于内腔中）
    g_bl = gauge_plane_point(-GAUGE_WIDTH * 0.5, -GAUGE_HEIGHT * 0.5, 0.0)
    g_br = gauge_plane_point(+GAUGE_WIDTH * 0.5, -GAUGE_HEIGHT * 0.5, 0.0)
    g_tr = gauge_plane_point(+GAUGE_WIDTH * 0.5, +GAUGE_HEIGHT * 0.5, 0.0)
    g_tl = gauge_plane_point(-GAUGE_WIDTH * 0.5, +GAUGE_HEIGHT * 0.5, 0.0)
    n_face = gauge_plane_point(0, 0, 1.0) - gauge_plane_point(0, 0, 0.0)
    b.add_quad(
        "Mat_GaugeFace",
        g_bl, g_tl, g_tr, g_br,
        (0.0, 0.0), (0.0, 1.0), (1.0, 1.0), (1.0, 0.0),
        n_face, n_face, n_face, n_face,
    )

    # 左右双圆筒阶梯式拉丝金属表圈（48 段丝滑圆环 + 内侧深色反光斜坡）
    for u_ctr in (SPEED_DIAL_LOCAL_U, RPM_DIAL_LOCAL_U):
        bez_rings = []
        for depth, rad in ((0.0, 6.45), (0.8, 6.62), (1.9, 6.52), (2.05, 6.26), (1.3, 6.14), (0.05, 6.08)):
            ring = []
            for s in range(48):
                a = s / 48.0 * 2.0 * math.pi
                ring.append(gauge_plane_point(u_ctr + rad * math.cos(a), DIAL_LOCAL_V + rad * math.sin(a), depth))
            bez_rings.append(np.array(ring))
        b.add_loft("Mat_BrushedMetal", bez_rings, closed_u=True, closed_v=True, smooth=True)

    # 4) 嵌入式精致圆角中控多媒体屏（带底座无缝衔接中控台 + 金属斜切边框）
    scr_c = np.array([46.5, 5.5, 93.8])
    scr_w, scr_h = 22.4, 11.4
    R_scr = rot_matrix_xyz(0.0, 8.0, -14.0)

    def scr_pt(lx: float, ly: float, lz: float) -> np.ndarray:
        return scr_c + R_scr @ np.array([lx, ly, lz])

    # 圆角金属外框 + 深邃后壳
    scr_outer = _rounded_rect_ring(scr_w + 1.8, scr_h + 1.5, 1.2, n_corner=5)
    scr_inner = _rounded_rect_ring(scr_w + 0.1, scr_h + 0.1, 0.6, n_corner=5)
    n_sc = len(scr_outer)
    bezel_slices = [
        (scr_inner, -0.15),
        (scr_outer, -0.35),
        (scr_outer, +1.25),
        (scr_inner, +1.55),
    ]
    scr_rings = [np.array([scr_pt(dx, ly, lz) for ly, lz in cont]) for cont, dx in bezel_slices]
    b.add_loft("Mat_BrushedMetal", scr_rings, closed_u=True, closed_v=False, smooth=True)
    # 屏幕后背板与底座支架（稳固插入中控台，无悬空感）
    back_s = [scr_pt(1.55, ly, lz) for ly, lz in scr_inner]
    back_sc = scr_pt(1.55, 0.0, 0.0)
    for idx in range(n_sc):
        nxt = (idx + 1) % n_sc
        b.add_tri("Mat_TrimDark", back_sc, back_s[idx], back_s[nxt])
    b.add_box("Mat_TrimDark", tuple(scr_pt(1.2, 0.0, -scr_h * 0.5 - 2.6)), (4.2, 11.0, 5.8), (0.0, 8.0, -14.0))

    # 屏幕发光面（1024x512）
    s_bl = scr_pt(-0.08, -scr_w * 0.5, -scr_h * 0.5)
    s_br = scr_pt(-0.08, +scr_w * 0.5, -scr_h * 0.5)
    s_tr = scr_pt(-0.08, +scr_w * 0.5, +scr_h * 0.5)
    s_tl = scr_pt(-0.08, -scr_w * 0.5, +scr_h * 0.5)
    s_n = R_scr @ np.array([-1.0, 0.0, 0.0])
    b.add_quad(
        "Mat_Infotainment",
        s_bl, s_tl, s_tr, s_br,
        (0.0, 0.0), (0.0, 1.0), (1.0, 1.0), (1.0, 0.0),
        s_n, s_n, s_n, s_n,
    )

    # 嵌入式金属叶片空调出风口（左、中双出风口）
    for vy, vz, vw in ((-57.0, 83.5, 9.2), (1.5, 81.5, 8.6), (12.0, 81.5, 8.6)):
        b.add_box("Mat_TrimDark", (34.0, vy, vz), (2.4, vw, 4.6), (0.0, 6.0, -6.0 if vy > 0 else 8.0))
        b.add_box("Mat_BrushedMetal", (32.9, vy, vz + 2.2), (0.5, vw + 0.4, 0.42), (0.0, 6.0, -6.0 if vy > 0 else 8.0))
        b.add_box("Mat_BrushedMetal", (32.9, vy, vz - 2.2), (0.5, vw + 0.4, 0.42), (0.0, 6.0, -6.0 if vy > 0 else 8.0))
        for lz in (-0.9, 0.0, 0.9):
            b.add_box("Mat_BrushedMetal", (33.1, vy, vz + lz), (0.9, vw - 0.8, 0.22), (0.0, 6.0, -6.0 if vy > 0 else 8.0))

    # 转向柱外壳筒
    col_pts = [np.array([45.0, DRIVER_Y, 80.5]), np.array([29.0, DRIVER_Y, 84.8])]
    b.add_tube("Mat_TrimDark", col_pts, [4.6, 4.1], [4.2, 3.7], sides=18)

    # 5) 中央通道与换挡鞍座（碳纤中板 + 缝线真皮护翼）
    b.add_box("Mat_Carbon", (10.0, 0.0, 62.0), (62.0, 22.0, 18.0), (0.0, -6.0, 0.0))
    b.add_box("Mat_Leather_Dark", (10.0, -12.0, 63.0), (60.0, 3.6, 16.0), (0.0, -6.0, 0.0))
    b.add_box("Mat_Leather_Dark", (10.0, +12.0, 63.0), (60.0, 3.6, 16.0), (0.0, -6.0, 0.0))

    # 6) 纤细流线织物 A 柱（平滑收窄非圆柱截面，贴合前风挡斜率，消除生硬圆管感）
    for side in (-1.0, 1.0):
        a_path = [
            np.array([65.0, side * 73.5, 90.0]),
            np.array([53.0, side * 71.8, 102.0]),
            np.array([39.0, side * 69.2, 117.0]),
            np.array([24.0, side * 65.5, 132.0]),
            np.array([10.0, side * 62.0, 144.5]),
        ]
        # 使用扁平流线椭圆截面，越向上越纤细优雅
        b.add_tube("Mat_Alcantara", a_path, [2.4, 2.1, 1.9, 1.85, 2.1], [3.6, 3.1, 2.7, 2.5, 2.7], sides=18, uv_scale=(1.5, 4.0))
        # 车门上沿真皮护板
        door_path = [
            np.array([58.0, side * 74.0, 89.0]),
            np.array([18.0, side * 74.8, 88.8]),
            np.array([-26.0, side * 74.2, 89.2]),
        ]
        b.add_tube("Mat_Leather_Dark", door_path, [4.6, 5.0, 5.0], [5.4, 5.8, 5.8], sides=16, uv_scale=(2.0, 4.0))

    # 车顶前缘顶棚横梁（抬高至高风挡净空，避免高坐姿压头）
    roof_pts = [
        np.array([10.0, -62.5, 144.5]),
        np.array([13.0, -30.0, 147.0]),
        np.array([14.0, 0.0, 147.8]),
        np.array([13.0, 30.0, 147.0]),
        np.array([10.0, 62.5, 144.5]),
    ]
    b.add_tube("Mat_Alcantara", roof_pts, [4.4] * 5, [2.9] * 5, sides=16)

    # 7) 无框悬浮车内后视镜（随高风挡顶棚上移至 Z=139.8，彻底避让右上角暂停/雷达 HUD 区域）
    b.add_tube("Mat_TrimDark", [np.array([16.0, 0.0, 146.2]), np.array([21.0, 0.0, 141.5])], [1.0, 0.8], [1.0, 0.8], sides=12)
    b.add_box("Mat_TrimDark", (22.0, 0.0, 139.8), (2.0, 21.2, 5.2), (0.0, -4.0, -6.0))
    m_c = np.array([20.8, 0.0, 139.8])
    R_m = rot_matrix_xyz(0.0, -4.0, -6.0)
    mw, mh = 20.0, 4.3
    b.add_quad(
        "Mat_Mirror",
        m_c + R_m @ np.array([0.0, -mw * 0.5, -mh * 0.5]),
        m_c + R_m @ np.array([0.0, -mw * 0.5, +mh * 0.5]),
        m_c + R_m @ np.array([0.0, +mw * 0.5, +mh * 0.5]),
        m_c + R_m @ np.array([0.0, +mw * 0.5, -mh * 0.5]),
    )

    return b


def build_steering_wheel() -> ObjBuilder:
    """构建高精度 D 型平底运动方向盘（64 段丝滑握环 + 人体工学拇指凹槽 + 金属三辐与拨片）。"""
    b = ObjBuilder()
    R_wheel = 15.6
    n_tube = 18

    def rim_center(theta: float) -> tuple[float, float, float]:
        y = R_wheel * math.sin(theta)
        z = R_wheel * math.cos(theta)
        if z < -12.6:
            z = -12.6 + (z + 12.6) * 0.25
        x = -3.0
        return (x, y, z)

    def build_rim_arc(mat: str, a_start: float, a_end: float, steps: int, r_scale: float = 1.0) -> None:
        rings = []
        angles = np.linspace(a_start, a_end, steps)
        for th in angles:
            p = np.array(rim_center(th))
            p_prev = np.array(rim_center(th - 0.025))
            p_next = np.array(rim_center(th + 0.025))
            tang = p_next - p_prev
            tang = tang / max(1e-8, float(np.linalg.norm(tang)))
            fwd = np.array([1.0, 0.0, 0.0])
            rad_out = np.cross(fwd, tang)
            rad_out = rad_out / max(1e-8, float(np.linalg.norm(rad_out)))
            # 10 点/2 点拇指凸起 + 3 点/9 点饱满握持区
            thumb_bump = 0.10 * (
                math.exp(-((math.sin(th) - 0.78) ** 2 + (math.cos(th) - 0.62) ** 2) / 0.06)
                + math.exp(-((math.sin(th) + 0.78) ** 2 + (math.cos(th) - 0.62) ** 2) / 0.06)
            )
            grip_boost = 1.0 + 0.14 * (math.sin(th) ** 4) + thumb_bump
            rx = 1.62 * r_scale * grip_boost
            rr = 1.46 * r_scale * grip_boost
            ring = []
            for j in range(n_tube):
                phi = j / n_tube * 2.0 * math.pi
                ring.append(p + fwd * (rx * math.cos(phi)) + rad_out * (rr * math.sin(phi)))
            rings.append(np.array(ring))
        b.add_loft(mat, rings, closed_u=True, closed_v=False, smooth=True, uv_scale=(2.0, 3.0))

    mark_half = math.radians(4.5)
    build_rim_arc("Mat_AccentOrange", -mark_half, +mark_half, 8, r_scale=1.03)
    build_rim_arc("Mat_Alcantara", mark_half, math.radians(52.0), 14)
    build_rim_arc("Mat_Leather_Dark", math.radians(52.0), math.radians(128.0), 16, r_scale=1.02)
    build_rim_arc("Mat_Alcantara", math.radians(128.0), math.radians(232.0), 18)
    build_rim_arc("Mat_Leather_Dark", math.radians(232.0), math.radians(308.0), 16, r_scale=1.02)
    build_rim_arc("Mat_Alcantara", math.radians(308.0), 2.0 * math.pi - mark_half, 14)

    # 中心圆润皮革气囊盖 + 拉丝铝阶梯饰环 + 碳纤中心徽章
    b.add_cylinder_x("Mat_Leather_Dark", 0.6, -2.95, 0.0, -0.6, 6.2, 5.15, sides=36, cap_start=True, cap_end=True)
    b.add_cylinder_x("Mat_BrushedMetal", -2.75, -3.20, 0.0, -0.6, 5.32, 5.10, sides=36, cap_start=False, cap_end=False)
    b.add_cylinder_x("Mat_Carbon", -2.95, -3.18, 0.0, -0.6, 2.35, 2.15, sides=28, cap_start=False, cap_end=True)
    b.add_box("Mat_AccentOrange", (-3.24, 0.0, -0.6), (0.18, 2.6, 0.40))

    # 三辐拉丝铝+碳纤镂空运动辐条
    for side in (-1.0, 1.0):
        spoke_pts = [
            np.array([-1.6, side * 4.8, -0.8]),
            np.array([-2.3, side * 10.2, -1.6]),
            np.array([-3.0, side * 15.6, -2.0]),
        ]
        b.add_tube("Mat_BrushedMetal", spoke_pts, [1.45, 1.30, 1.12], [1.05, 0.96, 0.86], sides=14)
        b.add_box("Mat_TrimDark", (-2.6, side * 8.6, -1.4), (1.35, 3.4, 2.4))
        b.add_box("Mat_BrushedMetal", (-3.32, side * 8.6, -1.4), (0.28, 1.3, 1.5))

    for sub in (-1.0, 1.0):
        low_pts = [
            np.array([-1.5, sub * 2.2, -5.2]),
            np.array([-2.3, sub * 1.9, -9.8]),
            np.array([-3.0, sub * 1.6, -13.6]),
        ]
        b.add_tube("Mat_BrushedMetal", low_pts, [0.92, 0.82, 0.78], [0.82, 0.78, 0.72], sides=12)
    b.add_box("Mat_Carbon", (-2.4, 0.0, -9.6), (0.85, 3.4, 5.2))

    # 两侧拉丝金属换挡拨片
    for side in (-1.0, 1.0):
        b.add_box("Mat_BrushedMetal", (1.6, side * 11.4, 3.6), (0.50, 3.3, 9.2), (0.0, 0.0, side * -12.0))
        b.add_box("Mat_AccentOrange", (1.28, side * 11.6, 6.2), (0.14, 1.2, 0.42), (0.0, 0.0, side * -12.0))

    return b


def build_gauge_needle() -> ObjBuilder:
    """构建精致 3D 发光红色锥形仪表指针 + 金属中心针帽。"""
    b = ObjBuilder()
    b.add_cylinder_x("Mat_BrushedMetal", 0.0, -0.55, 0.0, 0.0, 1.05, 0.88, sides=28, cap_start=True, cap_end=True)
    b.add_cylinder_x("Mat_TrimDark", -0.50, -0.68, 0.0, 0.0, 0.66, 0.56, sides=24, cap_start=False, cap_end=True)

    rings = [
        np.array([[-0.30, -0.22, -1.0], [-0.48, 0.0, -1.0], [-0.30, +0.22, -1.0], [-0.16, 0.0, -1.0]]),
        np.array([[-0.30, -0.18, 0.0],  [-0.50, 0.0, 0.0],  [-0.30, +0.18, 0.0],  [-0.16, 0.0, 0.0]]),
        np.array([[-0.30, -0.05, 5.15], [-0.42, 0.0, 5.15], [-0.30, +0.05, 5.15], [-0.22, 0.0, 5.15]]),
    ]
    b.add_loft("Mat_NeedleRed", rings, closed_u=True, closed_v=False, smooth=False, cap_start=True, cap_end=True)
    return b


def _load_font(size: int, bold: bool = True) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates = [
        r"C:\Windows\Fonts\segoeuib.ttf" if bold else r"C:\Windows\Fonts\segoeui.ttf",
        r"C:\Windows\Fonts\bahnschrift.ttf",
        r"C:\Windows\Fonts\arialbd.ttf" if bold else r"C:\Windows\Fonts\arial.ttf",
    ]
    for p in candidates:
        if Path(p).is_file():
            try:
                return ImageFont.truetype(p, size)
            except OSError:
                pass
    return ImageFont.load_default()


def generate_gauge_face_texture(path: Path) -> None:
    """绘制 2048x1024 超清抗锯齿运动双圆仪表盘（4096x2048 2x 超采样降采样）。"""
    W, H = 4096, 2048
    img = Image.new("RGB", (W, H), (6, 8, 12))
    draw = ImageDraw.Draw(img)

    # 细腻斜向暗金属拉丝底纹
    for x in range(-H, W, 24):
        draw.line([(x, 0), (x + H, H)], fill=(10, 13, 18), width=6)

    u_to_px = lambda u: int((u / GAUGE_WIDTH + 0.5) * W)
    v_to_py = lambda v: int((0.5 - v / GAUGE_HEIGHT) * H)
    r_px = int((6.05 / GAUGE_WIDTH) * W)

    def draw_dial(cx: int, cy: int, max_val: float, major_step: float, minor_sub: int, unit: str, title: str, redline_from: float | None = None):
        # 多层次立体内阴影表盘
        for dr, col in (
            (r_px, (22, 27, 36)),
            (r_px - 18, (13, 17, 24)),
            (r_px - 44, (8, 11, 16)),
            (r_px - 180, (10, 13, 19)),
            (r_px - 220, (6, 8, 12)),
        ):
            draw.ellipse([cx - dr, cy - dr, cx + dr, cy + dr], fill=col)

        # 外圈冷青/金属光环
        draw.arc([cx - r_px + 22, cy - r_px + 22, cx + r_px - 22, cy + r_px - 22], start=135, end=405, fill=(68, 138, 192), width=10)
        # 细内环
        r_inner_ring = int(r_px * 0.56)
        draw.arc([cx - r_inner_ring, cy - r_inner_ring, cx + r_inner_ring, cy + r_inner_ring], start=135, end=405, fill=(32, 46, 62), width=4)

        if redline_from is not None:
            f0 = redline_from / max_val
            a0 = 135 + f0 * 270
            draw.arc(
                [cx - r_px + 42, cy - r_px + 42, cx + r_px - 42, cy + r_px - 42],
                start=a0,
                end=405,
                fill=(242, 62, 38),
                width=42,
            )

        font_num = _load_font(88, bold=True)
        font_lbl = _load_font(54, bold=False)
        font_title = _load_font(58, bold=True)

        total_majors = int(round(max_val / major_step))
        total_ticks = total_majors * minor_sub
        for k in range(total_ticks + 1):
            frac = k / total_ticks
            val = frac * max_val
            deg_top = -135.0 + frac * 270.0
            rad = math.radians(deg_top)
            dx, dy = math.sin(rad), -math.cos(rad)
            is_major = (k % minor_sub == 0)
            is_red = (redline_from is not None and val >= redline_from - 1e-6)

            r_out = r_px - 48
            r_in = r_out - (92 if is_major else 48)
            col = (255, 82, 52) if is_red else ((242, 247, 254) if is_major else (138, 156, 178))
            w_line = 15 if is_major else 7
            draw.line([(cx + dx * r_in, cy + dy * r_in), (cx + dx * r_out, cy + dy * r_out)], fill=col, width=w_line)

            if is_major:
                txt = str(int(round(val)))
                r_txt = r_out - 196
                tx, ty = cx + dx * r_txt, cy + dy * r_txt
                bbox = draw.textbbox((0, 0), txt, font=font_num)
                tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
                draw.text((tx - tw * 0.5, ty - th * 0.55), txt, fill=col, font=font_num)

        for txt, dy_off, fnt, col in (
            (title, -216, font_title, (156, 182, 210)),
            (unit, +276, font_lbl, (242, 182, 92)),
        ):
            bbox = draw.textbbox((0, 0), txt, font=fnt)
            tw = bbox[2] - bbox[0]
            draw.text((cx - tw * 0.5, cy + dy_off), txt, fill=col, font=fnt)

    draw_dial(u_to_px(SPEED_DIAL_LOCAL_U), v_to_py(DIAL_LOCAL_V), 240.0, 20.0, 2, "KM/H", "SPEED", redline_from=None)
    draw_dial(u_to_px(RPM_DIAL_LOCAL_U), v_to_py(DIAL_LOCAL_V), 8.0, 1.0, 4, "×1000 RPM", "TACHO", redline_from=6.5)

    # 中央行车电脑信息窗
    mcx, mcy = W // 2, H // 2
    draw.rounded_rectangle([mcx - 216, mcy - 360, mcx + 216, mcy + 360], radius=44, fill=(10, 15, 22), outline=(66, 108, 152), width=6)
    f_mid = _load_font(56, bold=True)
    f_small = _load_font(44, bold=False)
    for txt, y_pos, fnt, col in (
        ("COASTAL", mcy - 280, f_mid, (242, 182, 92)),
        ("GT TELEMETRY", mcy - 196, f_small, (128, 158, 188)),
        ("SPORT", mcy - 32, _load_font(72, True), (240, 246, 255)),
        ("ABS · TCS · ESC", mcy + 164, f_small, (98, 204, 172)),
        ("120 HZ", mcy + 248, f_small, (134, 154, 178)),
    ):
        bbox = draw.textbbox((0, 0), txt, font=fnt)
        tw = bbox[2] - bbox[0]
        draw.text((mcx - tw * 0.5, y_pos), txt, fill=col, font=fnt)

    out = img.resize((2048, 1024), Image.Resampling.LANCZOS)
    path.parent.mkdir(parents=True, exist_ok=True)
    out.save(path)
    print(f"  [TEX] {path.name}: {out.size}")


def generate_infotainment_texture(path: Path) -> None:
    """绘制 1024x512 超清暗夜海岸导航中控屏界面（2048x1024 超采样）。"""
    W, H = 2048, 1024
    img = Image.new("RGB", (W, H), (8, 12, 18))
    draw = ImageDraw.Draw(img)

    draw.rounded_rectangle([52, 52, 1260, H - 52], radius=36, fill=(12, 20, 32), outline=(48, 76, 108), width=5)
    coast = [(840, 60), (920, 280), (980, 540), (1080, 780), (1160, 964), (1252, 964), (1252, 60)]
    draw.polygon(coast, fill=(12, 34, 56))
    # 细网格线
    for gx in range(140, 1240, 140):
        draw.line([(gx, 64), (gx, H - 64)], fill=(20, 32, 46), width=2)
    for gy in range(160, H - 64, 140):
        draw.line([(64, gy), (1248, gy)], fill=(20, 32, 46), width=2)

    route = [(320, 930), (420, 740), (530, 580), (500, 400), (630, 230), (740, 104)]
    draw.line(route, fill=(246, 170, 70), width=22, joint="curve")
    draw.ellipse([492, 548, 568, 624], fill=(255, 230, 168), outline=(244, 142, 42), width=8)

    draw.rounded_rectangle([1312, 52, W - 52, 480], radius=36, fill=(14, 20, 30), outline=(52, 78, 108), width=5)
    draw.rounded_rectangle([1312, 532, W - 52, H - 52], radius=36, fill=(14, 20, 30), outline=(52, 78, 108), width=5)

    f_h = _load_font(68, True)
    f_b = _load_font(52, False)
    draw.text((1372, 110), "COASTAL FM", fill=(242, 182, 88), font=f_h)
    draw.text((1372, 204), "Sunset Drive Radio", fill=(224, 236, 248), font=f_b)
    bars = [68, 108, 84, 132, 96, 120, 76, 112, 88, 64]
    for i, bh in enumerate(bars):
        bx = 1380 + i * 56
        draw.rounded_rectangle([bx, 444 - bh, bx + 32, 444], radius=8, fill=(76, 184, 220))

    draw.text((1372, 588), "CHASSIS LIVE", fill=(144, 178, 212), font=f_h)
    draw.text((1372, 696), "TIRE TEMP   OK", fill=(104, 216, 166), font=f_b)
    draw.text((1372, 792), "TRACTION    DRY/WET", fill=(226, 236, 244), font=f_b)

    out = img.resize((1024, 512), Image.Resampling.LANCZOS)
    path.parent.mkdir(parents=True, exist_ok=True)
    out.save(path)
    print(f"  [TEX] {path.name}: {out.size}")


def _height_to_normal_png(h: np.ndarray, strength: float, path: Path) -> None:
    """将无缝高度场转为切线空间 RGB 法线贴图（DirectX/UE5 Y-down）。"""
    dx = (np.roll(h, -1, axis=1) - np.roll(h, 1, axis=1)) * 0.5 * strength
    dy = (np.roll(h, -1, axis=0) - np.roll(h, 1, axis=0)) * 0.5 * strength
    nx = -dx
    ny = -dy
    nz = np.ones_like(h)
    inv_len = 1.0 / np.sqrt(nx * nx + ny * ny + nz * nz + 1e-8)
    rgb = np.stack(
        [
            np.clip((nx * inv_len * 0.5 + 0.5) * 255.0, 0, 255),
            np.clip((ny * inv_len * 0.5 + 0.5) * 255.0, 0, 255),
            np.clip((nz * inv_len * 0.5 + 0.5) * 255.0, 0, 255),
        ],
        axis=-1,
    ).astype(np.uint8)
    Image.fromarray(rgb, mode="RGB").save(path)


def _save_gray_png(arr01: np.ndarray, path: Path) -> None:
    g = np.clip(arr01 * 255.0, 0, 255).astype(np.uint8)
    Image.fromarray(g, mode="L").save(path)


def _tileable_fbm(size: int, base_freqs: tuple[tuple[int, float], ...], seed: int) -> np.ndarray:
    """周期可无缝平铺的多频段频域 FBM 噪声，返回 [0, 1]。"""
    rng = np.random.default_rng(seed)
    acc = np.zeros((size, size), dtype=np.float32)
    w_sum = 0.0
    for freq, amp in base_freqs:
        grid = rng.random((freq, freq), dtype=np.float32)
        # 周期双线性上采样
        coords = np.linspace(0, freq, size, endpoint=False, dtype=np.float32)
        i0 = np.floor(coords).astype(np.int32) % freq
        i1 = (i0 + 1) % freq
        f = coords - np.floor(coords)
        u = f * f * (3.0 - 2.0 * f)
        row_lerp = grid[i0, :] * (1.0 - u[:, None]) + grid[i1, :] * u[:, None]
        val = row_lerp[:, i0] * (1.0 - u[None, :]) + row_lerp[:, i1] * u[None, :]
        acc += val * amp
        w_sum += amp
    acc /= max(w_sum, 1e-6)
    return (acc - acc.min()) / max(float(acc.max() - acc.min()), 1e-6)


def generate_interior_pbr_textures() -> None:
    """生成 4 套 1024x1024 无缝高质感内饰 PBR 贴图（Nappa 皮革 / Alcantara / 2x2 碳纤 / 拉丝铝）。"""
    N = 1024
    OUT_DIR.mkdir(parents=True, exist_ok=True)

    # 1) Nappa 细粒皮革（柔和卵石纹 + 微皱褶）
    h_leath = _tileable_fbm(N, ((16, 0.20), (48, 0.35), (128, 0.45), (256, 0.25)), seed=101)
    # 柔和卵石压花非线性成型
    h_leath = np.power(np.clip(h_leath, 0.0, 1.0), 0.72)
    _height_to_normal_png(h_leath, 3.2, OUT_DIR / "T_Cockpit_Leather_Nor.png")
    _save_gray_png(0.34 + 0.14 * (1.0 - h_leath), OUT_DIR / "T_Cockpit_Leather_Rough.png")

    # 2) Alcantara 翻毛微绒（高频细绒 + 极柔和顺毛方向起伏）
    h_alc = _tileable_fbm(N, ((12, 0.25), (64, 0.20), (256, 0.55)), seed=202)
    _height_to_normal_png(h_alc, 2.2, OUT_DIR / "T_Cockpit_Alcantara_Nor.png")
    _save_gray_png(0.76 + 0.14 * h_alc, OUT_DIR / "T_Cockpit_Alcantara_Rough.png")

    # 3) 2x2 斜纹碳纤维编织（精确周期 32 px 编织单元）
    y, x = np.mgrid[0:N, 0:N].astype(np.float32)
    cell = 16.0
    gx = (x % cell) / cell
    gy = (y % cell) / cell
    ix = np.floor(x / cell).astype(np.int32)
    iy = np.floor(y / cell).astype(np.int32)
    twill = ((ix + iy) % 4) < 2  # 2x2 斜纹
    warp_h = np.sin(gx * math.pi) * (0.85 + 0.15 * np.sin(gy * math.pi))
    weft_h = np.sin(gy * math.pi) * (0.85 + 0.15 * np.sin(gx * math.pi))
    h_carb = np.where(twill, warp_h, weft_h).astype(np.float32)
    diff_val = np.where(twill, 0.055 + 0.055 * warp_h, 0.032 + 0.040 * weft_h)
    diff_rgb = np.stack([diff_val * 0.96, diff_val * 0.99, diff_val * 1.05], axis=-1)
    Image.fromarray(np.clip(diff_rgb * 255.0, 0, 255).astype(np.uint8), mode="RGB").save(OUT_DIR / "T_Cockpit_Carbon_Diff.png")
    _height_to_normal_png(h_carb, 4.0, OUT_DIR / "T_Cockpit_Carbon_Nor.png")
    _save_gray_png(np.where(twill, 0.22 + 0.10 * (1.0 - warp_h), 0.30 + 0.10 * (1.0 - weft_h)), OUT_DIR / "T_Cockpit_Carbon_Rough.png")

    # 4) 拉丝铝合金（各向异性水平细拉丝）
    rng = np.random.default_rng(404)
    streaks = rng.normal(0.5, 0.18, (N, 64)).astype(np.float32)
    # 沿 X 拉伸形成细长金属拉丝
    streaks_full = np.repeat(streaks, N // 64, axis=1)
    # 沿 X 做轻微平滑
    for _ in range(3):
        streaks_full = 0.25 * np.roll(streaks_full, -1, axis=1) + 0.5 * streaks_full + 0.25 * np.roll(streaks_full, 1, axis=1)
    h_brush = np.clip(streaks_full, 0.0, 1.0)
    _height_to_normal_png(h_brush, 1.6, OUT_DIR / "T_Cockpit_Brushed_Nor.png")
    _save_gray_png(0.20 + 0.14 * h_brush, OUT_DIR / "T_Cockpit_Brushed_Rough.png")
    print("  [TEX] Generated 4 interior PBR texture sets (1024x1024) -> Leather / Alcantara / Carbon / BrushedMetal")


def main() -> None:
    print(f"Generating upgraded 3D GT Cockpit assets -> {OUT_DIR}")
    build_cockpit_shell().write(OUT_DIR / "SM_Cockpit_Shell.obj")
    build_steering_wheel().write(OUT_DIR / "SM_Cockpit_SteeringWheel.obj")
    build_gauge_needle().write(OUT_DIR / "SM_Cockpit_Needle.obj")
    generate_gauge_face_texture(OUT_DIR / "T_Cockpit_GaugeFace.png")
    generate_infotainment_texture(OUT_DIR / "T_Cockpit_Infotainment.png")
    generate_interior_pbr_textures()
    print("Done.")


if __name__ == "__main__":
    main()
