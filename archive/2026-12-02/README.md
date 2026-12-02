# 2026-12-02 工作库整理归档

整理前基线：`main/6221491c`（含 2026-12-01 旧版 Panda3D 游戏壳体清理及纯 C++20 求解器接入 UE5 独立版后的未提交变更）。本批次将已废弃的离线原型目录、旧版 Panda3D 环境/界面美术源文件、旧发行打包脚本、已失效的旧游戏验证工具与测试、已替代任务包以及历史/阶段性开发日志统一移入本目录，保持主干清晰轻量，同时完整保留本地文件以便随时追溯恢复。

## 归档内容索引

| 原位置 | 归档位置 | 说明 |
|---|---|---|
| `prototypes/*` | `prototypes/` | 4 个已废弃离线原型目录（`photoreal-slice`、`realistic_env_study`、`realistic_tree_study`、`ue5-slice`，约 4.37 GB） |
| `art/expressway`、`art/coastal`、`art/ui`、`art/vehicles/*.blend1` | `art/` | 已删除 Panda3D 环境/界面美术源文件与 Blender 自动备份（约 725 MB）；现行车辆源文件 `art/vehicles/` 保留原位 |
| `assets/game/Textures`、`assets/game/player-car.bam/.glb` | `assets/game/` | 零引用的旧版遗留资产（约 1.35 MB）；音频、车辆配置、规则、着色器与实验台/测试依赖资产保留原位 |
| `packaging/` | `packaging/` | 旧版 Panda3D Windows Inno Setup 安装器脚本 |
| `build/lib.win-amd64-cpython-314` | `build/` | setuptools 原生扩展构建临时目录；运行时 SDK（`build/road-edge-sdk`、`build/sim-double-runtime`）保留原位 |
| `tools/`（16 项旧发行/旧游戏/一次性原型脚本与 `bcdec`） | `tools/` | `build_release.py`、`release_assets.py`、`check_release_install.py`、`release_check.py`、`workspace_transition_check.py`、`build_atelier_assets.py`、`h3_feedback_check.py`、`road_review_check.py`、`scheme_slalom_check.py`、`slalom_driver.py`、`third_party/bcdec`、`blender/export_career_prototype_assets.py` 及 4 个早期一次性 UE5 原型导出脚本 |
| `tests/`（5 份失效的旧 Panda3D 游戏/环境测试） | `tests/` | `test_hd2_local_rocks.py`、`test_road_refinement.py`、`test_rock_runtime.py`、`test_road_review.py`、`test_virtual_driver_ui.py` |
| `docs/tasks/`（7 份旧 Panda3D / 已收口任务包） | `docs/tasks/` | `CAREER-SEASON-01.md`、`CHALLENGE-REBUILD-01.md`、`LAB-M3.md`、`PERF-SMOOTH-01.md`、`SIM-FIDELITY-02.md`、`VISUAL-ATMOSPHERE-01.md`、`VISUAL-EXTEND-01.md` |
| `logs/*`（27 个历史/阶段性开发与 UE5 调试日志目录 + 1 个失效目录联接） | `logs/` | 旧 Panda3D KCD2/视觉缓存、研究 PDF 下载与各轮 UE5 调试截图/着色器缓存（约 7.38 GB）；课程研究报告引用的 `logs/course-*`（约 13.6 MB）保留原位 |

完整精确原路径与目标路径映射记录在本目录 `moves.json`（本地保存，不随普通代码提交推送）。本目录默认由 `.gitignore` 忽略，仅本说明文档显式纳入 Git 索引。
