"""为车辆静态网格体与草丛生成保守高画质多级 LOD（零近景画质损失）。

原则：
1. LOD0 保留 100% 原始三角面与法线，玩家自车与近距离车流（<22m）永远处于 LOD0；
2. 中远景车流与远距车轮按保守 ScreenSize 平滑降面，消除 18 辆车同屏 240 万面 PrePass/BasePass 瓶颈；
3. 草丛（HeroGrassFescue / HeroGrassRye / HeroWildflower）生成 3 级 LOD，降低中景过度绘制。
"""

from __future__ import annotations

import unreal as ue

sm_sub = ue.get_editor_subsystem(ue.StaticMeshEditorSubsystem)
reg = ue.AssetRegistryHelpers.get_asset_registry()
assets_lib = ue.EditorAssetLibrary


def _apply_lods(mesh: ue.StaticMesh, lod_specs: list[tuple[float, float]]) -> tuple[int, list[int]]:
    """为指定 StaticMesh 构建多级 LOD；lod_specs 为 [(percent_triangles, screen_size), ...]。"""
    opts = ue.StaticMeshReductionOptions()
    opts.auto_compute_lod_screen_size = False
    settings = []
    for pct, screen_sz in lod_specs:
        s = ue.StaticMeshReductionSettings()
        s.percent_triangles = float(pct)
        s.screen_size = float(screen_sz)
        settings.append(s)
    opts.reduction_settings = settings

    sm_sub.set_lods_with_notification(mesh, opts, apply_changes=True)
    # 明确写回每级 ScreenSize，避免引擎回退默认值
    for idx, (_pct, screen_sz) in enumerate(lod_specs):
        try:
            sm_sub.set_lod_screen_size(mesh, idx, float(screen_sz))
        except Exception:
            pass

    lod_count = sm_sub.get_lod_count(mesh)
    verts = [sm_sub.get_number_verts(mesh, i) for i in range(lod_count)]
    return lod_count, verts


def main() -> None:
    body_lods = [
        (1.00, 1.00),
        (0.45, 0.22),
        (0.18, 0.09),
        (0.06, 0.04),
    ]
    wheel_lods = [
        (1.00, 1.00),
        (0.35, 0.14),
        (0.12, 0.06),
        (0.04, 0.025),
    ]
    grass_lods = [
        (1.00, 1.00),
        (0.45, 0.12),
        (0.20, 0.05),
    ]

    updated = 0

    # 1. 车辆车身与车轮
    veh_assets = reg.get_assets_by_path("/Game/CoastSprint/Vehicles", recursive=True)
    for a in veh_assets:
        if str(a.asset_class_path.asset_name) != "StaticMesh":
            continue
        pkg = str(a.package_name)
        name = str(a.asset_name)
        if not name.startswith("SM_Car_"):
            continue
        mesh = assets_lib.load_asset(pkg)
        if mesh is None:
            continue
        if "_Body" in name:
            specs = body_lods
        elif "_Wheel" in name:
            specs = wheel_lods
        else:
            continue
        lods, verts = _apply_lods(mesh, specs)
        assets_lib.save_asset(pkg, only_if_is_dirty=False)
        ue.log(f"[PerfLOD] {name:34s} | lods={lods} verts={verts}")
        updated += 1

    # 2. 草丛与野花网格（仅非 Nanite 网格）
    for root in ("/Game/CoastSprint", "/Game/Maps/FourSeasons", "/Game/Maps/FlagshipShared"):
        for a in reg.get_assets_by_path(root, recursive=True):
            if str(a.asset_class_path.asset_name) != "StaticMesh":
                continue
            name = str(a.asset_name)
            if name not in ("HeroGrassFescue", "HeroGrassRye", "HeroWildflower"):
                continue
            pkg = str(a.package_name)
            mesh = assets_lib.load_asset(pkg)
            if mesh is None:
                continue
            try:
                if bool(mesh.get_editor_property("nanite_settings").get_editor_property("enabled")):
                    continue
            except Exception:
                pass
            lods, verts = _apply_lods(mesh, grass_lods)
            assets_lib.save_asset(pkg, only_if_is_dirty=False)
            ue.log(f"[PerfLOD] {name:34s} | lods={lods} verts={verts} ({pkg})")
            updated += 1

    ue.log(f"[PerfLOD] DONE updated={updated}")


if __name__ == "__main__":
    main()
