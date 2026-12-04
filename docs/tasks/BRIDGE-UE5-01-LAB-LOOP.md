# BRIDGE-UE5-01-LAB-LOOP 试验台与 UE5 实驾双向闭环打通

1. **状态**：`in_progress`（自动化双向闭环回归与 UE5 Shipping 独立版打包已全部完结；待用户端到端实机走查签收）
2. **基线 commit**：`09bc41e9`（`UE5-PLAY-01` 收口基线）
3. **所属阶段 / 前置**：V3 阶段 M1-B；前置任务为 [PLAN-M0-BASELINE-SYNC](PLAN-M0-BASELINE-SYNC.md)（建议在 [UE5-PLAY-01-GAMEPAD-RECOVER-GHOST](UE5-PLAY-01-GAMEPAD-RECOVER-GHOST.md) 后顺次推进）
4. **角色与协同分工**：主控负责双向数据契约冻结、试验台 UI 与 UE5 界面联调及双端实机验收；**本机 Codex 优先承接后端确定性子块**——`src/vehicle_workspace.py` 向后兼容扩展 `controller_profile`、`src/game_fast_backend.py` 底盘控制器切换、`tools/ue5/ue5_game_host.py` 120 Hz 实驾遥测导出器、`src/lab_records.py` 实驾遥测载入往返校验及对应单元测试。

## 目标与范围

打通“试验台（Lab）<-> UE5 独立版实驾”双向数据与体验闭环：
1. **正向（Lab -> UE5 实驾验证）**：向后兼容扩展 `WorkspaceVehicle`（`%LOCALAPPDATA%\CoastalDrive\design-loop\vehicle.json`）可选字段 `controller_profile`（支持 `stock_esc` 与已冻结的 `coord_abs_dyc` v4.0）；升级试验台「保存与试驾」面板支持一键保存当前工程车与底盘控制器方案并唤起/热更新 UE5 独立版试驾；`ue5_game_host.py` 与 `FastGameSimulation` 按配置加载底盘策略，并在 UE5 车库/暂停页明确展示当前工程来源与控制器类型。
2. **反向（UE5 实驾 -> Lab 复盘分析）**：在 `ue5_game_host.py` 新增默认关闭、按需开关的 120 Hz 实驾遥测录制器，落盘兼容 `LabRecord` schema 的目录/文件（标注 `mode="ue5_live_drive"`、地图 ID、控制来源 `human / rule / rl`、完整 `vehicle_config` 与逐拍快照）；在试验台新增“载入实驾遥测”入口，直接复用现有 3D 视窗、8 组遥测曲线、V&V 客观对比与 g-g / $\beta\text{-}r$ 诊断图谱复盘实车表现。

1. **允许修改**：`src/vehicle_workspace.py`、`src/game_fast_backend.py`、`src/lab_records.py`、`src/lab_application.py`、`src/ui/lab_workbench.py`、`tools/ue5/ue5_game_host.py`、`ue5/Source/CoastalCareerUE/CareerBridgeGameMode.cpp`、`ue5/Source/CoastalCareerUE/CoastalAtelierUI.cpp`、`tests/test_ue5_game_host.py`、`tests/test_lab_new_maneuvers.py`、`tests/test_lab_ui.py`、`tests/test_game_fast_backend.py`、`docs/current-progress.md`、本任务包。
2. **只读参考**：`src/chassis_controllers.py`、`src/lab_signals.py`、`src/vv_metrics.py`、`docs/vehicle-design-loop.md`。
3. **不得修改**：既有 `WorkspaceVehicle` 旧格式文件读取兼容性（缺 `controller_profile` 时安全默认 `stock_esc`）、既有 16 种 Lab 标准工况数值结果与 `SimBundle` 外部重依赖白名单。

## 验收

- [x] `WorkspaceVehicle` 读写向后兼容：旧 `vehicle.json` 正常加载；含 `controller_profile`（`coord_abs_dyc` v4.0）的新文件可被 `ue5_game_host.py` 与 `FastGameSimulation` 正确加载并复用原生 `wheel_brakes[4]` 生效（0 紧急阻尼）。
- [x] 试验台「保存与试驾」自动带入 `controller_profile` 落盘并支持非离屏安全唤起 UE5 独立版（缺失可执行文件时给出清晰中文指引不崩溃）；既有 `test_lab_ui.py` 40 项离屏 UI 测试零回归。
- [x] UE5 实驾按需开启 120 Hz 遥测录制（默认关闭），停录/局末自动原子导出标准 `LabRecord`（`mode="ue5_live_drive"`），原生通过 `lab_records.load_record()` 严格校验与 `compare_record_waveforms()` V&V 对比，`recalculate()` 按预期拒绝平地复算；试验台记录菜单新增“载入 UE5 实驾遥测”入口。
- [ ] T0 与 T1 已全部通过（Ruff 0 错，179 项全绿 + UE5 Shipping 8/8 隔离 Sim 全通）；一次完整人工端到端实机走查待用户上机签收（不代填）。

## 验证命令与边界

1. **T0**：
   `.\.venv\Scripts\python.exe -m ruff check src/vehicle_workspace.py src/game_fast_backend.py src/lab_records.py src/lab_application.py src/ui/lab_workbench.py tools/ue5/ue5_game_host.py`
   `.\.venv\Scripts\python.exe -m pytest tests/test_ue5_game_host.py tests/test_lab_new_maneuvers.py tests/test_game_fast_backend.py -v`
2. **T1**：
   `.\.venv\Scripts\python.exe -m pytest tests/test_ue5_game_host.py tests/test_game_fast_backend.py tests/test_lab_new_maneuvers.py tests/test_lab_ui.py tests/test_vv_metrics.py -v`
   `.\.venv\Scripts\python.exe tools\ue5\build_standalone_ue5_game.py --embed-only`
3. **T2 / T3**：本包与 `UE5-PLAY-01` 共同构成 M1 里程碑，全部完成后按需运行一次 `tools/validate.py T2`。
4. **实际渲染 / 性能 / 人工 Gate**：实机在 `launchers/vehicle-lab.cmd` 中调整车型或选中 `ABS-DYC v4.0` 后点击送往 UE5 试驾，在 `launchers/game-ue5-standalone.cmd` 录制一段弯道实驾遥测并载回试验台查看曲线与 3D 轨迹。
5. **失败升级**：若 `coord_abs_dyc` 接入 `FastGameSimulation` 引起 120 Hz 步耗超预算或求解器兜底计数上升，两轮修复未果即保留剖析日志交规划模型决策。

## 交接（完成或阻塞时更新这里）

1. **实现结果**：
   1. 正向送车：`src/vehicle_workspace.py` 新增 `validate_controller_profile` 与向后兼容字段 `controller_profile`；`src/game_fast_backend.py` 与 `src/session.py` 接入 `make_course_controller("D", ...)`（复用 `fast_game_engine.cpp` 原生 `wheel_brakes[4]`，零 DLL 改动）并记录 `last_vehicle_command`；`src/ui/lab_design_loop.py` 写入 `controller_profile` 并支持非离屏唤起 UE5 独立版。
   2. 反向复盘：新建 `src/ue5_telemetry.py`（`UE5TelemetryRecorder` 录制连续 120 Hz `(Snapshot, VehicleCommand)` 并原子导出 100% 符合 `load_record()` 严格校验的标准 `LabRecord`，`mode="ue5_live_drive"`）；`src/lab_records.py::recalculate()` 增设实驾记录守卫；`src/lab_application.py` 与 `src/ui/lab_workbench.py` 新增“载入 UE5 实驾遥测”入口与实驾来源展示。
   3. 宿主与 UE5 前端：`tools/ue5/ue5_game_host.py` 新增 `toggle_telemetry` / `set_telemetry` / `reload_workspace_vehicle` 命令与 `controller_mode` / `telemetry_recording` / `telemetry_frames` 状态字段；UE5 前端 `CareerBridgeGameMode.h/.cpp` 与 `CoastalAtelierUI.cpp` 接入 `F9` 一键录制遥测与暂停页状态/按钮。
2. **验证**：
   1. `ruff check`（全部 11 份新增/修改文件）：0 错。
   2. T1 回归（`test_ue5_game_host.py`、`test_game_fast_backend.py`、`test_lab_new_maneuvers.py`、`test_lab_ui.py`、`test_vv_metrics.py`）：全部 **179 passed**（含新增 3 项正向/热重载/双向遥测往返与 V&V 测试及 40 项离屏 GUI）。
   3. `tools/ue5/build_standalone_ue5_game.py --config Shipping --ue-root D:\UE_5.8`：编译打包成功（`3m15s`），自包含 `SimBundle`（`211.3 MB`）8/8 地图隔离校验全通（`0.097–0.198 ms/tick`，`emerg=0`），UDP 宿主冒烟通过。
3. **提交范围**：`09bc41e9..HEAD`（本地提交，未推送远端）。
4. **人工结论**：待用户在 `launchers/vehicle-lab.cmd` 与 `launchers/game-ue5-standalone.cmd` 间完成一次端到端实机走查签收。
5. **下一步**：顺次推进 `/goal` 第二棒 [AI-ENV-01-CPP-GYM-RL](AI-ENV-01-CPP-GYM-RL.md)。

## 2026-12-04 遥测修复

- 实驾记录按 120 Hz 保存实际时长和全部信号，可编辑的试验参数沿用离线输入范围。完成写盘后原子发布记录目录。导出失败时保留录制缓存，游戏仍在运行时可按 F9 重试。
- 超过 60 秒的导出、读回及中途写盘失败重试通过。已校验并更新现有 UE5 独立版的 Sim，8/8 地图和 UDP 握手通过。包内 Python 实跑并读回 36,000 帧（299.992 s），正确标记了触及录制上限。人工驾驶往返待验收，本地源码未提交。
- 重开或进入新局先导出旧遥测段，随后按新局车型与地图开启下一段。回归用例导出并读回重开前 40 帧和重开后 6 帧。车库新增「重载工程车」，暂停时拒绝重载，文件无效时保留当前配置。Shipping 窗口实测从 GR86 重载为 WRX STI 并进入试跑。
