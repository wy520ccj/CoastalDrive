"""将 CoastalDrive 车库全部 8 款高精度车辆（Body + 4 独立车轮）批量导出至 UE5 导入目录。

职责：
1. 统一坐标系：车头精确朝 Blender +X (= UE5 +X)，左轮 +Y (= UE5 -Y)，轮胎最低点精确接地 Z = 0；
2. 按真车物理规格校准比例（修复 BMW 1M 原模型 1.38x 放大、远航 GT 朝向与前轮 30° 展示舵角）；
3. 严格执行许可合规清理（CarConcept 移除 License Plate 与 InteriorSteeringEmblem）；
4. 拆分为车身 Body 与四轮 WheelFL/FR/RL/RR（刹车卡钳留在车身不随轮滚转），轮心归零便于 UE5 动态转向与滚转；
5. 自动展开 Blender Mix 节点中的 sRGB 贴图、提取车身 AO 贴图，统一车漆槽名为 Car_BodyPaint；
6. 生成 `B:\\AI agent\\CoastalDriveUE5\\Content\\Data\\vehicles_manifest.json` 供 UE5 导入脚本与 C++ 运行时共用。
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from pathlib import Path

import bpy
import numpy as np
from mathutils import Matrix, Vector

REPO_ROOT = Path(__file__).resolve().parents[2]
UE5_PROJECT_DIR = Path(r"B:\AI agent\CoastalDriveUE5")
IMPORT_ROOT = UE5_PROJECT_DIR / "Import" / "Vehicles"
CONTENT_DATA_DIR = UE5_PROJECT_DIR / "Content" / "Data"
MANIFEST_PATH = CONTENT_DATA_DIR / "vehicles_manifest.json"
MANIFEST_BACKUP_PATH = IMPORT_ROOT / "vehicles_manifest.json"

WHEEL_KEYS = ("FL", "FR", "RL", "RR")


@dataclass(frozen=True)
class VehicleExportSpec:
    design_id: str
    asset_name: str
    display_name: str
    glb_rel: str
    yaw_deg: float = -90.0  # +Y 车头转至 +X 为 -90°；-Y 车头转至 +X 为 +90°
    scale: float = 1.0
    paint_slots: tuple[str, ...] = ("body paint", "bodypaint", "paint", "paint1mtl")
    wheel_roots: tuple[str, str, str, str] = (
        "wheel-front-left",
        "wheel-front-right",
        "wheel-back-left",
        "wheel-back-right",
    )
    remove_objects: tuple[str, ...] = ()
    keep_on_body_keywords: tuple[str, ...] = ()
    reset_wheel_quats: bool = False
    paint_ao_image: str | None = None
    paint_ao_convert_grayscale: bool = False


VEHICLE_SPECS: tuple[VehicleExportSpec, ...] = (
    VehicleExportSpec(
        design_id="gr86-2022-premium-6mt",
        asset_name="Car_GR86",
        display_name="GR86 Premium",
        glb_rel="art/vehicles/gr86_community.glb",
        yaw_deg=-90.0,
        scale=1.0,
    ),
    VehicleExportSpec(
        design_id="game-tuned",
        asset_name="Car_SubaruBRZ",
        display_name="Subaru BRZ",
        glb_rel="art/vehicles/subaru_brz.glb",
        yaw_deg=-90.0,
        scale=1.0,
        paint_ao_image="brz-body-ao",
    ),
    VehicleExportSpec(
        design_id="coastal-hatch",
        asset_name="Car_HyundaiI20",
        display_name="Hyundai i20",
        glb_rel="art/vehicles/racing_hatch.glb",
        yaw_deg=-90.0,
        scale=1.0,
        paint_ao_image="HI_body_red",
        paint_ao_convert_grayscale=True,
    ),
    VehicleExportSpec(
        design_id="coastal-roadster",
        asset_name="Car_LotusElise",
        display_name="Lotus Elise",
        glb_rel="art/vehicles/lotus_elise.glb",
        yaw_deg=-90.0,
        scale=1.0,
    ),
    VehicleExportSpec(
        design_id="coastal-gt",
        asset_name="Car_CoastalGT",
        display_name="远航 GT",
        glb_rel="art/vehicles/sources/car-concept/CarConcept.glb",
        yaw_deg=90.0,  # CarConcept 源模型车头在 -Y，逆时针转 +90° 精确朝 +X
        scale=0.90,    # 轮径 0.768m -> 0.691m，车宽 2.24m -> 2.02m，轴距 2.80m -> 2.52m
        paint_slots=("paint 1 carmine", "paint1carmine"),
        wheel_roots=("WheelFrontL", "WheelFrontR", "WheelRearL", "WheelRearR"),
        remove_objects=("License Plate", "InteriorSteeringEmblem"),
        keep_on_body_keywords=("brakepad",),
        reset_wheel_quats=True,
    ),
    VehicleExportSpec(
        design_id="club-coupe",
        asset_name="Car_BMW1M",
        display_name="BMW 1M Coupé",
        glb_rel="art/vehicles/club_coupe.glb",
        yaw_deg=-90.0,
        scale=0.735,   # 源模型 5.94m -> 实车 4.37m，轴距 3.62m -> 2.66m，轮径 0.938m -> 0.689m
        keep_on_body_keywords=("brakeassembly",),
    ),
    VehicleExportSpec(
        design_id="subaru-wrx-sti",
        asset_name="Car_SubaruWRX",
        display_name="Subaru WRX STI",
        glb_rel="art/vehicles/subaru_wrx_sti.glb",
        yaw_deg=-90.0,
        scale=1.0,
        paint_ao_image="subaru-body-ao",
    ),
    VehicleExportSpec(
        design_id="porsche-930",
        asset_name="Car_Porsche930",
        display_name="Porsche 911 Turbo",
        glb_rel="art/vehicles/porsche_930.glb",
        yaw_deg=-90.0,
        scale=1.0,
    ),
)


def _find_upstream_tex_image(node, depth: int = 0):
    """递归查找材质节点树上游关联的第一张 sRGB/颜色贴图。"""
    if node is None or depth > 6:
        return None
    if node.type == "TEX_IMAGE" and node.image is not None:
        return node
    for inp in node.inputs:
        if inp.is_linked:
            found = _find_upstream_tex_image(inp.links[0].from_node, depth + 1)
            if found is not None:
                return found
    return None


def _simplify_materials_for_fbx(spec: VehicleExportSpec, tex_dir: Path) -> str | None:
    """将车漆槽统一命名为 Car_BodyPaint，展开 Mix 节点贴图，并解包所有贴图供 FBX 嵌入。"""
    tex_dir.mkdir(parents=True, exist_ok=True)
    paint_ao_rel: str | None = None

    # 1. 保存/转换车身 AO 贴图（若存在）
    if spec.paint_ao_image:
        target_img = None
        for img in bpy.data.images:
            if img.name == spec.paint_ao_image or img.name.startswith(spec.paint_ao_image + "."):
                target_img = img
                break
        if target_img is not None and (target_img.packed_file is not None or target_img.has_data):
            out_ao = tex_dir / f"{spec.asset_name}_BodyAO.png"
            if spec.paint_ao_convert_grayscale:
                w, h = target_img.size[0], target_img.size[1]
                px = np.empty(w * h * 4, dtype=np.float32)
                target_img.pixels.foreach_get(px)
                arr = px.reshape(h, w, 4)
                # 将彩色底图转为归一化光照阴影遮罩（高光处趋近 1.0，缝隙阴影处压暗，保留车漆纯正发色）
                lum = 0.299 * arr[:, :, 0] + 0.587 * arr[:, :, 1] + 0.114 * arr[:, :, 2]
                p95 = float(np.percentile(lum, 95))
                if p95 > 0.05:
                    ao = np.clip(lum / p95, 0.28, 1.0)
                else:
                    ao = np.ones_like(lum)
                rgba = np.ones((h, w, 4), dtype=np.float32)
                rgba[:, :, 0] = ao
                rgba[:, :, 1] = ao
                rgba[:, :, 2] = ao
                ao_img = bpy.data.images.new(name=f"{spec.asset_name}_AO_TMP", width=w, height=h, alpha=False)
                ao_img.pixels.foreach_set(rgba.ravel())
                ao_img.filepath_raw = str(out_ao)
                ao_img.file_format = "PNG"
                ao_img.save()
                bpy.data.images.remove(ao_img)
            else:
                target_img.filepath_raw = str(out_ao)
                target_img.file_format = "PNG"
                target_img.save()
            paint_ao_rel = f"{spec.asset_name}/textures/{out_ao.name}"

    # 2. 解包所有内嵌贴图到纯 ASCII 路径，防止不同车之间贴图重名冲突
    for idx, img in enumerate(bpy.data.images):
        if img.packed_file is not None or img.has_data:
            safe = "".join(c if c.isalnum() or c in "_-" else "_" for c in img.name)
            if not safe:
                safe = f"tex_{idx:02d}"
            if not safe.lower().endswith(".png"):
                safe += ".png"
            out_path = tex_dir / f"{spec.asset_name}_{safe}"
            img.filepath_raw = str(out_path)
            img.file_format = "PNG"
            try:
                img.save()
            except RuntimeError:
                pass

    # 3. 统一车漆槽名 + 修复 Mix 节点导致的 FBX 丢贴图
    paint_keys = {k.lower().replace(" ", "") for k in spec.paint_slots}
    for mat in bpy.data.materials:
        if mat is None:
            continue
        norm_name = mat.name.lower().replace(" ", "")
        if norm_name in paint_keys:
            mat.name = "Car_BodyPaint"
            continue
        if not mat.use_nodes or mat.node_tree is None:
            continue
        nt = mat.node_tree
        bsdf = next((n for n in nt.nodes if n.type == "BSDF_PRINCIPLED"), None)
        if bsdf is None:
            continue
        bc = bsdf.inputs.get("Base Color")
        if bc is not None and bc.is_linked:
            src_node = bc.links[0].from_node
            if src_node.type != "TEX_IMAGE":
                tex_node = _find_upstream_tex_image(src_node)
                if tex_node is not None:
                    for link in list(bc.links):
                        nt.links.remove(link)
                    nt.links.new(tex_node.outputs["Color"], bc)

    return paint_ao_rel


def _collect_subtree_meshes(root_obj: bpy.types.Object) -> list[bpy.types.Object]:
    out: list[bpy.types.Object] = []
    stack = [root_obj]
    while stack:
        cur = stack.pop()
        if cur.type == "MESH":
            out.append(cur)
        stack.extend(cur.children)
    return out


def _delete_subtree(root_obj: bpy.types.Object) -> None:
    stack = [root_obj]
    to_del: list[bpy.types.Object] = []
    while stack:
        cur = stack.pop()
        to_del.append(cur)
        stack.extend(cur.children)
    for obj in to_del:
        if obj.name in bpy.data.objects:
            bpy.data.objects.remove(obj, do_unlink=True)


def _join_mesh_group(objs: list[bpy.types.Object], name: str) -> bpy.types.Object:
    if not objs:
        raise RuntimeError(f"网格组 {name} 为空")
    bpy.ops.object.select_all(action="DESELECT")
    for obj in objs:
        obj.select_set(True)
    bpy.context.view_layer.objects.active = objs[0]
    bpy.ops.object.parent_clear(type="CLEAR_KEEP_TRANSFORM")
    bpy.ops.object.transform_apply(location=True, rotation=True, scale=True)
    if len(objs) > 1:
        bpy.ops.object.join()
    merged = bpy.context.view_layer.objects.active
    merged.name = name
    return merged


def _transform_mesh_vertices(obj: bpy.types.Object, rot_mat: Matrix, scale: float) -> tuple[Vector, Vector]:
    mn = Vector((1e9, 1e9, 1e9))
    mx = Vector((-1e9, -1e9, -1e9))
    for v in obj.data.vertices:
        p = (rot_mat @ v.co) * scale
        v.co = p
        mn.x = min(mn.x, p.x)
        mn.y = min(mn.y, p.y)
        mn.z = min(mn.z, p.z)
        mx.x = max(mx.x, p.x)
        mx.y = max(mx.y, p.y)
        mx.z = max(mx.z, p.z)
    obj.data.update()
    return mn, mx


def _translate_mesh_vertices(obj: bpy.types.Object, delta: Vector) -> tuple[Vector, Vector]:
    mn = Vector((1e9, 1e9, 1e9))
    mx = Vector((-1e9, -1e9, -1e9))
    for v in obj.data.vertices:
        p = v.co + delta
        v.co = p
        mn.x = min(mn.x, p.x)
        mn.y = min(mn.y, p.y)
        mn.z = min(mn.z, p.z)
        mx.x = max(mx.x, p.x)
        mx.y = max(mx.y, p.y)
        mx.z = max(mx.z, p.z)
    obj.data.polygons.foreach_set("use_smooth", [True] * len(obj.data.polygons))
    obj.data.update()
    return mn, mx


def _export_fbx(obj: bpy.types.Object, out_path: Path, *, embed_textures: bool = True) -> None:
    bpy.ops.object.select_all(action="DESELECT")
    obj.select_set(True)
    bpy.context.view_layer.objects.active = obj
    bpy.ops.export_scene.fbx(
        filepath=str(out_path),
        use_selection=True,
        global_scale=1.0,
        apply_unit_scale=True,
        apply_scale_options="FBX_SCALE_ALL",
        axis_forward="-Y",
        axis_up="Z",
        use_mesh_modifiers=True,
        mesh_smooth_type="FACE",
        use_tspace=True,
        bake_space_transform=True,
        path_mode="COPY" if embed_textures else "AUTO",
        embed_textures=embed_textures,
    )


def export_one_vehicle(spec: VehicleExportSpec) -> dict:
    glb_path = REPO_ROOT / spec.glb_rel
    if not glb_path.is_file():
        raise FileNotFoundError(f"缺少源车辆 GLB: {glb_path}")

    print(f"\n[Export] {spec.design_id} ({spec.display_name}) <- {glb_path.name}")
    bpy.ops.wm.read_factory_settings(use_empty=True)
    bpy.ops.import_scene.gltf(filepath=str(glb_path))

    # 1. 许可合规清理（如 CarConcept 车牌与方向盘标）
    for rem_name in spec.remove_objects:
        rem_obj = bpy.data.objects.get(rem_name)
        if rem_obj is not None:
            _delete_subtree(rem_obj)
            print(f"  Removed license-excluded object: {rem_name}")

    # 2. 归零展示用前轮舵角（CarConcept）
    if spec.reset_wheel_quats:
        for wroot in spec.wheel_roots:
            wo = bpy.data.objects.get(wroot)
            if wo is not None:
                wo.rotation_mode = "QUATERNION"
                wo.rotation_quaternion = (1.0, 0.0, 0.0, 0.0)
        bpy.context.view_layer.update()

    # 3. 材质标准化与贴图解包
    car_dir = IMPORT_ROOT / spec.asset_name
    tex_dir = car_dir / "textures"
    paint_ao_rel = _simplify_materials_for_fbx(spec, tex_dir)

    # 4. 划分 4 个车轮网格组与车身网格组
    keep_body_kw = tuple(k.lower() for k in spec.keep_on_body_keywords)
    wheel_mesh_sets: dict[str, list[bpy.types.Object]] = {}
    all_wheel_mesh_names: set[str] = set()
    for key, wroot in zip(WHEEL_KEYS, spec.wheel_roots):
        root_obj = bpy.data.objects.get(wroot)
        if root_obj is None:
            raise RuntimeError(f"{spec.design_id} 缺少车轮节点: {wroot}")
        meshes = [
            o for o in _collect_subtree_meshes(root_obj)
            if not any(kw in o.name.lower() for kw in keep_body_kw)
        ]
        wheel_mesh_sets[key] = meshes
        all_wheel_mesh_names.update(o.name for o in meshes)

    body_meshes = [
        o for o in bpy.data.objects
        if o.type == "MESH" and o.name not in all_wheel_mesh_names
    ]

    # 5. 分别合并 Body 与 4 个 Wheel（应用全部世界变换）
    body_obj = _join_mesh_group(body_meshes, f"SM_{spec.asset_name}_Body")
    wheel_objs: dict[str, bpy.types.Object] = {}
    for key in WHEEL_KEYS:
        wheel_objs[key] = _join_mesh_group(wheel_mesh_sets[key], f"SM_{spec.asset_name}_Wheel{key}")

    # 6. 统一绕 Z 旋转使车头精确朝 Blender +X，并应用比例校准
    rot_m = Matrix.Rotation(math.radians(spec.yaw_deg), 4, "Z")
    _transform_mesh_vertices(body_obj, rot_m, spec.scale)
    w_bounds: dict[str, tuple[Vector, Vector]] = {}
    for key in WHEEL_KEYS:
        w_bounds[key] = _transform_mesh_vertices(wheel_objs[key], rot_m, spec.scale)

    # 7. 以四轮几何中心对齐 XY，以四轮最低接地点对齐 Z = 0
    hubs_raw = {key: (w_bounds[key][0] + w_bounds[key][1]) * 0.5 for key in WHEEL_KEYS}
    mid_x = sum(h.x for h in hubs_raw.values()) * 0.25
    mid_y = sum(h.y for h in hubs_raw.values()) * 0.25
    ground_z = min(w_bounds[key][0].z for key in WHEEL_KEYS)
    body_shift = Vector((-mid_x, -mid_y, -ground_z))

    b_mn2, b_mx2 = _translate_mesh_vertices(body_obj, body_shift)
    hubs_blender: dict[str, Vector] = {}
    radii: list[float] = []
    for key in WHEEL_KEYS:
        hub_pos = hubs_raw[key] + body_shift
        hubs_blender[key] = hub_pos
        # 车轮网格以自身轮心归零，便于 UE5 直接在轮心位置旋转/转向
        w_mn2, w_mx2 = _translate_mesh_vertices(wheel_objs[key], body_shift - hub_pos)
        radii.append(0.5 * (w_mx2.z - w_mn2.z))

    # 8. 健全性断言（防止任何车倒着开、左右反或比例离谱）
    fl, fr, rl, rr = hubs_blender["FL"], hubs_blender["FR"], hubs_blender["RL"], hubs_blender["RR"]
    assert fl.x > rl.x and fr.x > rr.x, f"{spec.design_id} 前后轮方向错误: FL={fl}, RL={rl}"
    assert fl.y > fr.y and rl.y > rr.y, f"{spec.design_id} 左右轮方向错误: FL={fl}, FR={fr}"
    wheel_radius_m = float(sum(radii) / len(radii))
    assert abs(fl.z - wheel_radius_m) < 0.035, f"{spec.design_id} 接地高度异常: fl.z={fl.z:.3f}, R={wheel_radius_m:.3f}"

    total_mn = Vector((
        min(b_mn2.x, *(hubs_blender[k].x - wheel_radius_m for k in WHEEL_KEYS)),
        min(b_mn2.y, *(hubs_blender[k].y - 0.16 for k in WHEEL_KEYS)),
        0.0,
    ))
    total_mx = Vector((
        max(b_mx2.x, *(hubs_blender[k].x + wheel_radius_m for k in WHEEL_KEYS)),
        max(b_mx2.y, *(hubs_blender[k].y + 0.16 for k in WHEEL_KEYS)),
        b_mx2.z,
    ))
    dims = total_mx - total_mn
    assert 3.4 <= dims.x <= 4.9, f"{spec.design_id} 车长异常: {dims.x:.2f}m"
    assert 1.6 <= dims.y <= 2.25, f"{spec.design_id} 车宽异常: {dims.y:.2f}m"
    assert 0.90 <= dims.z <= 1.85, f"{spec.design_id} 车高异常: {dims.z:.2f}m"

    # 9. 导出 5 个 FBX（Body + 4 Wheels）
    car_dir.mkdir(parents=True, exist_ok=True)
    _export_fbx(body_obj, car_dir / f"{spec.asset_name}_Body.fbx", embed_textures=True)
    for key in WHEEL_KEYS:
        _export_fbx(wheel_objs[key], car_dir / f"{spec.asset_name}_Wheel{key}.fbx", embed_textures=True)

    # Blender (+X前, +Y左, +Z上) -> UE5 (+X前, +Y右, +Z上, 厘米)
    ue_hubs_cm = [
        [round(hubs_blender[k].x * 100.0, 3), round(-hubs_blender[k].y * 100.0, 3), round(hubs_blender[k].z * 100.0, 3)]
        for k in WHEEL_KEYS
    ]

    body_tris = sum(len(p.vertices) - 2 for p in body_obj.data.polygons)
    wheel_tris = sum(sum(len(p.vertices) - 2 for p in wheel_objs[k].data.polygons) for k in WHEEL_KEYS)
    print(
        f"  [OK] {spec.asset_name}: body={body_tris:,} tris, wheels={wheel_tris:,} tris | "
        f"L={dims.x:.2f}m W={dims.y:.2f}m H={dims.z:.2f}m | R={wheel_radius_m:.3f}m | "
        f"FL_ue_cm={ue_hubs_cm[0]} FR_ue_cm={ue_hubs_cm[1]}"
    )

    ue_dir = f"/Game/CoastSprint/Vehicles/{spec.asset_name}"
    return {
        "design_id": spec.design_id,
        "asset_name": spec.asset_name,
        "display_name": spec.display_name,
        "body_mesh": f"{ue_dir}/SM_{spec.asset_name}_Body.SM_{spec.asset_name}_Body",
        "wheel_meshes": [
            f"{ue_dir}/SM_{spec.asset_name}_Wheel{k}.SM_{spec.asset_name}_Wheel{k}"
            for k in WHEEL_KEYS
        ],
        "wheel_hubs_cm": ue_hubs_cm,
        "wheel_radius_m": round(wheel_radius_m, 4),
        "dimensions_m": [round(dims.x, 3), round(dims.y, 3), round(dims.z, 3)],
        "paint_ao_rel": paint_ao_rel,
        "body_tris": int(body_tris),
        "wheel_tris": int(wheel_tris),
    }


def main() -> None:
    IMPORT_ROOT.mkdir(parents=True, exist_ok=True)
    CONTENT_DATA_DIR.mkdir(parents=True, exist_ok=True)

    entries = [export_one_vehicle(spec) for spec in VEHICLE_SPECS]
    payload = {
        "schema_version": 1,
        "vehicles": entries,
    }
    text = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    MANIFEST_PATH.write_text(text, encoding="utf-8")
    MANIFEST_BACKUP_PATH.write_text(text, encoding="utf-8")
    print(f"\n[Done] Exported {len(entries)} vehicles (Body + 4 Wheels each) -> {IMPORT_ROOT}")
    print(f"       Manifest saved -> {MANIFEST_PATH}")


if __name__ == "__main__":
    main()
