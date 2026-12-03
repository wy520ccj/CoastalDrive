# BRIDGE-UE5-01-LAB-LOOP 试验台与 UE5 实驾双向闭环打通

1. **状态**：`ready`
2. **基线 commit**：`2acf7457250511780d78b1e440e1e92ba6ceb3b6`（启动前以 `PLAN-M0-BASELINE-SYNC` 或 `UE5-PLAY-01` 收口后的最新 HEAD 为准）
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

- [ ] `WorkspaceVehicle` 读写向后兼容：旧 `vehicle.json` 正常加载；含 `controller_profile`（`coord_abs_dyc` v4.0）的新文件可被 `ue5_game_host.py` 与 `FastGameSimulation` 正确加载并生效。
- [ ] 试验台「保存与试驾」能一键落盘并安全唤起 UE5 独立版（若 `ue5/Packaged/Windows/CoastalCareerUE.exe` 缺失则给出清晰中文引导不崩溃）。
- [ ] UE5 实驾开启遥测录制时，120 Hz 物理帧耗时无明显退化（导出落盘在停录/局末执行），导出的 `ue5_live_drive` 记录可被试验台直接载入并正确显示 8 组曲线、g-g 图与 A/B V&V 对比。
- [ ] T0 与 T1 通过；完成一次完整的“Lab 调参 -> UE5 实驾 -> 遥测回灌 Lab 复盘”人工端到端走查。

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

1. **实现结果**：待执行。
2. **验证**：待执行。
3. **提交范围**：待执行。
4. **人工结论**：待确认（不得由自动测试代填）。
5. **下一步**：完成后启动 V3 核心 AI 主线 [AI-ENV-01-CPP-GYM-RL](AI-ENV-01-CPP-GYM-RL.md)。
