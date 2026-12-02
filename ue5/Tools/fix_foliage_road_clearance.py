"""检查并清理全 8 张 UE5 地图中侵入沥青路面/路肩/护栏内侧的草、野花与灌木 HISM 实例。

用法（UE 5.8 Editor 无头模式）：
  审计模式（只读不保存，设环境变量 FOLIAGE_AUDIT_ONLY=1）：
    set FOLIAGE_AUDIT_ONLY=1 && D:\\UE_5.8\\Engine\\Binaries\\Win64\\UnrealEditor-Cmd.exe ^
      "B:\\AI agent\\CoastalDriveUE5\\CoastalCareerUE.uproject" ^
      -ExecutePythonScript="B:\\AI agent\\CoastalDriveUE5\\Tools\\fix_foliage_road_clearance.py" ^
      -unattended -nop4 -nosplash -NullRHI
  修复模式（默认，原地剔除越界实例并保存关卡）：
    D:\\UE_5.8\\Engine\\Binaries\\Win64\\UnrealEditor-Cmd.exe ^
      "B:\\AI agent\\CoastalDriveUE5\\CoastalCareerUE.uproject" ^
      -ExecutePythonScript="B:\\AI agent\\CoastalDriveUE5\\Tools\\fix_foliage_road_clearance.py" ^
      -unattended -nop4 -nosplash -NullRHI
"""

from __future__ import annotations

import csv
import math
import os
from pathlib import Path

import unreal as ue

PROJECT_DIR = Path(ue.Paths.convert_relative_path_to_full(ue.Paths.project_dir()))
SPLINES_DIR = PROJECT_DIR / "Content" / "Data" / "splines"

LEVELS = ue.get_editor_subsystem(ue.LevelEditorSubsystem)
ACTORS = ue.get_editor_subsystem(ue.EditorActorSubsystem)

# 8 张地图及其道路半宽与安全净空参数（单位：cm）
# 标准 3 车道：沥青 ±675 cm，护栏 ±795 cm，路缘外沿 ±850 cm
# 碧海白崖环岛：沥青 ±430 cm，护栏 ±600 cm，路缘外沿 ±630 cm
MAP_SPECS = (
    ("CoastSprint", "/Game/CoastSprint/CoastSprint", "CoastSprint.csv", 675.0, 865.0),
    ("RidgeClub", "/Game/Maps/RidgeClub/RidgeClub", "RidgeClub.csv", 675.0, 865.0),
    ("CoastFinal", "/Game/Maps/CoastFinal/CoastFinal", "CoastFinal.csv", 675.0, 865.0),
    ("EmeraldValley", "/Game/Maps/EmeraldValley/EmeraldValley", "EmeraldValley.csv", 675.0, 865.0),
    ("TuscanBend", "/Game/Maps/TuscanBend/TuscanBend", "TuscanBend.csv", 675.0, 865.0),
    ("CoastalLoop", "/Game/Maps/CoastalLoop/CoastalLoop", "CoastalLoop.csv", 430.0, 640.0),
    ("ExpresswayMorning", "/Game/Maps/ExpresswayMorning/ExpresswayMorning", None, 675.0, 865.0),
    ("ExpresswayAmber", "/Game/Maps/ExpresswayAmber/ExpresswayAmber", None, 675.0, 865.0),
)

CELL_LENGTH = 1000


def _bump(t: float) -> float:
    return 64.0 * (t**3) * ((1.0 - t) ** 3)


def _slope(t: float) -> float:
    return 192.0 * (t**2) * ((1.0 - t) ** 2) * (1.0 - 2.0 * t) / float(CELL_LENGTH)


def _build_amber_y_table() -> list[float]:
    height = 12.0
    table = [0.0]

    def fwd(t: float) -> float:
        d = _slope(t)
        return math.sqrt(max(1e-12, 1.0 - (60.0 * d) ** 2 - (height * d) ** 2))

    prev = fwd(0.0)
    for s in range(1, CELL_LENGTH + 1):
        cur = fwd(s / float(CELL_LENGTH))
        table.append(table[-1] + 0.5 * (prev + cur))
        prev = cur
    return table


AMBER_Y_TABLE = _build_amber_y_table()


def _build_amber_tile_polyline(side: int, hill: int) -> list[tuple[float, float, float]]:
    """返回单块 AmberTile 在瓦片局部 UE 坐标（cm）下的中心线折线点。"""
    pts: list[tuple[float, float, float]] = []
    for s in range(0, CELL_LENGTH + 1, 2):
        t = s / float(CELL_LENGTH)
        b = _bump(t)
        x_cd = float(side) * 60.0 * b
        y_cd = AMBER_Y_TABLE[s]
        z_cd = 16.0 + float(hill) * 12.0 * b
        pts.append((y_cd * 100.0, x_cd * 100.0, z_cd * 100.0))
    return pts


AMBER_TILE_POLYLINES = {
    "LU": _build_amber_tile_polyline(-1, +1),
    "LD": _build_amber_tile_polyline(-1, -1),
    "RU": _build_amber_tile_polyline(+1, +1),
    "RD": _build_amber_tile_polyline(+1, -1),
}


def _load_spline_polyline(csv_name: str) -> list[tuple[float, float, float]]:
    path = SPLINES_DIR / csv_name
    pts: list[tuple[float, float, float]] = []
    with path.open("r", encoding="utf-8") as f:
        reader = csv.reader(f)
        for row in reader:
            if len(row) < 4 or row[0].strip().lower() == "s":
                continue
            x_cd = float(row[1])
            y_cd = float(row[2])
            z_cd = float(row[3])
            pts.append((y_cd * 100.0, x_cd * 100.0, z_cd * 100.0))
    return pts


def _build_spatial_grid(pts: list[tuple[float, float, float]], cell_cm: float = 2500.0):
    """按 25 m 网格索引折线段，快速求任意 2D 点到道路中心线的精确最短水平距离。"""
    segs = []
    grid: dict[tuple[int, int], list[int]] = {}
    for i in range(len(pts) - 1):
        ax, ay, az = pts[i]
        bx, by, bz = pts[i + 1]
        dx = bx - ax
        dy = by - ay
        l2 = dx * dx + dy * dy
        segs.append((ax, ay, az, dx, dy, bz - az, l2))
        gx0 = int(math.floor(min(ax, bx) / cell_cm)) - 1
        gx1 = int(math.floor(max(ax, bx) / cell_cm)) + 1
        gy0 = int(math.floor(min(ay, by) / cell_cm)) - 1
        gy1 = int(math.floor(max(ay, by) / cell_cm)) + 1
        for gx in range(gx0, gx1 + 1):
            for gy in range(gy0, gy1 + 1):
                grid.setdefault((gx, gy), []).append(i)
    return segs, grid, cell_cm


def _min_dist_to_road_cm(px: float, py: float, pz: float, segs, grid, cell_cm: float) -> tuple[float, float]:
    """返回 (最小水平距离 cm, 与该路段路面高差 |pz - z_road| cm)。"""
    gx = int(math.floor(px / cell_cm))
    gy = int(math.floor(py / cell_cm))
    cands = grid.get((gx, gy))
    if not cands:
        return 1e9, 1e9
    best_d2 = 1e18
    best_dz = 1e9
    for idx in cands:
        ax, ay, az, dx, dy, dz, l2 = segs[idx]
        if l2 > 1e-6:
            t = ((px - ax) * dx + (py - ay) * dy) / l2
            if t < 0.0:
                t = 0.0
            elif t > 1.0:
                t = 1.0
        else:
            t = 0.0
        cx = ax + dx * t
        cy = ay + dy * t
        cz = az + dz * t
        d2 = (px - cx) ** 2 + (py - cy) ** 2
        if d2 < best_d2:
            best_d2 = d2
            best_dz = abs(pz - cz)
    return math.sqrt(best_d2), best_dz


def _tile_variant_from_root(root) -> str | None:
    if root is None:
        return None
    tags_str = " ".join(str(t) for t in root.tags) + " " + root.get_actor_label() + " " + root.get_name()
    for code in ("LU", "LD", "RU", "RD"):
        if f"Amber_{code}" in tags_str or f"AmberTile_{code}" in tags_str:
            return code
    if "Morning" in tags_str:
        return "MORNING"
    return None


def _process_level(map_name: str, level_path: str, spline_csv: str | None, asphalt_hw: float, clear_hw: float, audit_only: bool):
    if not LEVELS.load_level(level_path):
        raise RuntimeError(f"[FoliageClearance] 无法加载关卡: {level_path}")

    static_grid = None
    if spline_csv is not None:
        pts = _load_spline_polyline(spline_csv)
        static_grid = _build_spatial_grid(pts)

    amber_grids = {k: _build_spatial_grid(v) for k, v in AMBER_TILE_POLYLINES.items()}

    all_actors = ACTORS.get_all_level_actors()
    total_checked = 0
    total_on_asphalt = 0
    total_in_clear_zone = 0
    total_removed = 0
    mesh_radii_logged: set[str] = set()
    modified_any = False

    for act in all_actors:
        if act is None:
            continue
        comp = act.get_component_by_class(ue.HierarchicalInstancedStaticMeshComponent)
        if comp is None:
            continue
        mesh = comp.static_mesh
        mesh_name = mesh.get_name() if mesh is not None else ""
        label = f"{act.get_name()} {act.get_actor_label()} {mesh_name}"
        low = label.lower()
        is_grass = "grass" in low
        is_flower = ("wildflower" in low) or ("flower" in low)
        is_shrub = ("shrub" in low) or ("bush" in low)
        if not (is_grass or is_flower or is_shrub):
            continue

        count = comp.get_instance_count()
        if count <= 0:
            continue

        bounds = mesh.get_bounding_box()
        ext_x = max(abs(bounds.min.x), abs(bounds.max.x))
        ext_y = max(abs(bounds.min.y), abs(bounds.max.y))
        base_radius_cm = math.hypot(ext_x, ext_y) * 0.72
        if mesh_name not in mesh_radii_logged:
            mesh_radii_logged.add(mesh_name)
            ue.log(
                f"[FoliageClearance] Mesh {mesh_name}: bbox_xy=({ext_x:.1f}, {ext_y:.1f}) cm -> eff_r={base_radius_cm:.1f} cm"
            )

        # 查找无限高速瓦片根 Actor
        parent = act.get_attach_parent_actor()
        tile_root = parent
        while tile_root is not None and _tile_variant_from_root(tile_root) is None:
            tile_root = tile_root.get_attach_parent_actor()
        tile_var = _tile_variant_from_root(tile_root) if tile_root is not None else None
        tile_origin = tile_root.get_actor_location() if tile_root is not None else ue.Vector(0.0, 0.0, 0.0)

        keep_transforms: list[ue.Transform] = []
        act_asphalt = 0
        act_clear = 0

        for idx in range(count):
            tf_world = comp.get_instance_transform(idx, world_space=True)
            loc = tf_world.translation
            sc = tf_world.scale3d
            inst_r = base_radius_cm * max(abs(sc.x), abs(sc.y))

            if static_grid is not None:
                dist_cm, dz_cm = _min_dist_to_road_cm(loc.x, loc.y, loc.z, *static_grid)
            elif map_name == "ExpresswayMorning":
                lx = loc.x - tile_origin.x
                ly = loc.y - tile_origin.y
                lz = loc.z - tile_origin.z
                if -500.0 <= lx <= 100500.0:
                    dist_cm = abs(ly)
                    dz_cm = abs(lz)
                else:
                    dist_cm, dz_cm = 1e9, 1e9
            elif map_name == "ExpresswayAmber" and tile_var in amber_grids:
                lx = loc.x - tile_origin.x
                ly = loc.y - tile_origin.y
                lz = loc.z - tile_origin.z
                dist_cm, dz_cm = _min_dist_to_road_cm(lx, ly, lz, *amber_grids[tile_var])
            else:
                dist_cm, dz_cm = 1e9, 1e9

            # 只过滤与路面高差在 6.5 m 以内的近路植被（不误删悬崖深下方或高架桥下的远景草）
            near_road_z = dz_cm < 650.0
            inner_edge_cm = dist_cm - inst_r
            # 额外保留至少 20 cm 护栏外余量（灌木 35 cm），确保叶片/花穗绝不穿护栏伸到路面或路缘上
            extra_margin = 35.0 if is_shrub else 20.0
            in_asphalt = near_road_z and (inner_edge_cm < asphalt_hw + 10.0)
            in_clear = near_road_z and (inner_edge_cm < clear_hw + extra_margin)

            if in_asphalt:
                act_asphalt += 1
            if in_clear:
                act_clear += 1
            else:
                keep_transforms.append(comp.get_instance_transform(idx, world_space=False))

        total_checked += count
        total_on_asphalt += act_asphalt
        total_in_clear_zone += act_clear

        if act_clear > 0:
            ue.log(
                f"  [{map_name}] {act.get_actor_label()} ({mesh_name}): total={count}, "
                f"on_asphalt={act_asphalt}, in_clear_zone={act_clear}"
            )
            if not audit_only:
                comp.clear_instances()
                if keep_transforms:
                    try:
                        comp.add_instances(keep_transforms, False, False)
                    except Exception:
                        for ktf in keep_transforms:
                            comp.add_instance(ktf, False)
                comp.modify()
                total_removed += act_clear
                modified_any = True

    if (not audit_only) and modified_any:
        if not LEVELS.save_current_level():
            raise RuntimeError(f"[FoliageClearance] 关卡保存失败: {level_path}")

    ue.log(
        f"[FoliageClearance] SUMMARY {map_name:18s}: checked={total_checked:6d} "
        f"on_asphalt={total_on_asphalt:5d} in_clear_zone={total_in_clear_zone:5d} "
        f"removed={total_removed:5d} (audit_only={audit_only})"
    )


def main() -> None:
    audit_only = os.environ.get("FOLIAGE_AUDIT_ONLY", "0").strip() == "1"
    for map_name, level_path, spline_csv, asphalt_hw, clear_hw in MAP_SPECS:
        _process_level(map_name, level_path, spline_csv, asphalt_hw, clear_hw, audit_only)
    ue.log(f"[FoliageClearance] ALL 8 MAPS DONE (audit_only={audit_only})")


if __name__ == "__main__":
    main()
