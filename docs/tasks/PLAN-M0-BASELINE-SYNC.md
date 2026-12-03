# PLAN-M0-BASELINE-SYNC 基线收口、Lab 零速收敛对齐与双端实机签收

1. **状态**：`ready`
2. **基线 commit**：`2acf7457250511780d78b1e440e1e92ba6ceb3b6`（工作区当前保留已验收待提交的 `BACKEND-HARDENING-2026`、`LAB-ENHANCEMENT-2026` 与本次 V3 规划文档）
3. **所属阶段 / 前置**：V3 阶段 M0；无前置任务
4. **角色与协同分工**：主控负责按职责安全拆分本地提交、代码逐文件审查、双端实机验收记录与最终收口；**本机 Codex 优先承接后端确定性子块**——在 `native/fast_solver/fast_engine.cpp` 对齐零速/低速连续过渡（根治 GR86 两例 `-3` 收敛中止）、重编 `fast_engine.dll` 并跑通定向回归。

## 目标与范围

完成 V3 路线启动前的基线收口：将工作区两大已验收功能块与本次 V3 文档拆分为干净的本地提交；修复试验台 `fast_engine.dll` 在 GR86 两个工况（`braking` 静置落车与 `iso_3888_2 @ 50 km/h` 尾段）残留的求解器 `-3` 收敛中止；记录用户对 UE5 独立版与车辆动力学试验台的实机主观体验结论；待用户确认开源协议偏好（MIT 或 Apache-2.0）后按需补充仓库根路径 `LICENSE`。

1. **允许修改**：`native/fast_solver/fast_engine.cpp`、`native/fast_solver/fast_engine.hpp`、`native/fast_solver/fast_engine.dll`、`src/lab_fast_backend.py`、`tests/test_lab_new_maneuvers.py`、`tests/test_lab_fast_backend.py`、`docs/current-progress.md`、本任务包及经用户确认后的根路径 `LICENSE`。
2. **只读参考**：`native/fast_solver/fast_game_engine.cpp`（已验证通过的 `gear_loss_transition` 与零速稳态方案）、`native/fast_solver/fast_joint_solver.hpp`、`docs/tasks/BACKEND-HARDENING-2026.md`、`docs/tasks/LAB-ENHANCEMENT-2026.md`。
3. **不得修改**：UE5 关卡/材质/C++ 前端资产、既有 P3/P4 课程研究默认回归参数（必须保持历史 `course_p4` 逐位一致或明确通过可配置默认 0 隔离）、`archive/` 只读归档目录。

## 验收

- [ ] 工作区既有改动按职责拆分为独立干净的本地提交（`BACKEND-HARDENING-2026`、`LAB-ENHANCEMENT-2026`、V3 规划文档），不私自推送远端。
- [ ] `native/fast_solver/build.py` 零错重编通过；`tools/physics/lab_batch.py --preset standard-suite` 与 `--preset moose-sweep` 全量运行 **0 求解器 `-3` 中止**。
- [ ] 既有课程 P4A 轮胎回归与试验台新工况/双后端往返测试全部通过，不破坏既有 P3/P4 数值基线。
- [ ] T0 与 T1 通过；双端人工实机体验（`launchers/game-ue5-standalone.cmd` 与 `launchers/vehicle-lab.cmd`）已由用户实际运行并如实记录结论（未测时保留待确认）。

## 验证命令与边界

1. **T0**：
   `.\.venv\Scripts\python.exe native\fast_solver\build.py`
   `.\.venv\Scripts\python.exe -m ruff check src/lab_fast_backend.py tests/test_lab_new_maneuvers.py tests/test_lab_fast_backend.py`
   `.\.venv\Scripts\python.exe -m pytest tests/test_lab_new_maneuvers.py tests/test_lab_fast_backend.py -v`
2. **T1**：
   `.\.venv\Scripts\python.exe tools\physics\lab_batch.py --preset standard-suite --output logs/plan-m0/standard-suite`
   `.\.venv\Scripts\python.exe tools\physics\lab_batch.py --preset moose-sweep --output logs/plan-m0/moose-sweep`
   `.\.venv\Scripts\python.exe -m pytest tests/test_course_p4a_tire.py tests/test_lab_new_maneuvers.py tests/test_lab_fast_backend.py -v`
3. **T2 / T3**：本包仅涉基线收口与 Lab 零速收敛修复，不涉及全游戏大阶段 Gate，无需跑 T2/T3。
4. **实际渲染 / 性能 / 人工 Gate**：由用户双击 `launchers/game-ue5-standalone.cmd`（核验 8 图亮度/水体/驾驶舱坐姿/车流/音效与 5 km 挑战）与 `launchers/vehicle-lab.cmd`（核验 6 大新工况、倍速回放、锥桶 3D 视窗与 5 组工程面板）。
5. **失败升级**：先保留复现脚本与日志；若修复 `fast_engine.cpp` 两轮后仍触发 `-3` 或影响 `test_course_p4a_tire.py` 既有基线，立即停手交由规划模型决策。

## 交接（完成或阻塞时更新这里）

1. **实现结果**：待执行。
2. **验证**：待执行。
3. **提交范围**：待执行。
4. **人工结论**：待确认（不得由自动测试代填）。
5. **下一步**：完成后按 V3 顺序启动 [UE5-PLAY-01-GAMEPAD-RECOVER-GHOST](UE5-PLAY-01-GAMEPAD-RECOVER-GHOST.md)。
