# UE5-PLAY-01-GAMEPAD-RECOVER-GHOST UE5 模拟量手柄输入、原生原地安全复位与只读幽灵车

1. **状态**：`ready`
2. **基线 commit**：`2acf7457250511780d78b1e440e1e92ba6ceb3b6`（启动前以 `PLAN-M0-BASELINE-SYNC` 收口后的最新 HEAD 为准）
3. **所属阶段 / 前置**：V3 阶段 M1-A；前置任务为 [PLAN-M0-BASELINE-SYNC](PLAN-M0-BASELINE-SYNC.md)
4. **角色与协同分工**：主控负责协议与架构审查、UE5 C++ 手柄输入/HUD 联调、Shipping 独立包编译实拍与验收；**本机 Codex 优先承接后端确定性子块**——`tools/ue5/ue5_game_host.py` 的 `CTRLA` 模拟量协议解析与 NaN/Inf 防护、幽灵车原子存储与插值下发模块及 `tests/test_ue5_game_host.py` 扩展回归测试。

## 目标与范围

补齐 UE5 独立版驾驶游戏的三大核心游玩体验短板：
1. 新增向后兼容的模拟量控制协议 `CTRLA <throttle> <brake> <steer> <action_flag> <seq>`，在 UE5 端接入标准 Xbox/PlayStation 手柄线性输入（归一化浮点接口天然兼容后续 PC 方向盘轴映射扩展），同时保持键盘渐进转向零冲突。
2. 将驾驶期 `R` 键接通后端已就绪的 `ActionFlag=3` 原地安全复位（保留里程、车流与诊断，整局重开保留在暂停菜单与 `Shift+R`），并在车位被 NPC 占用时显示 2 秒 `reset_blocked` HUD 提示。
3. 新增只读最佳圈幽灵车回放：按权威仿真时间记录位姿与车轮状态，按 `(map_id, physics_version)` 原子落盘至 `%LOCALAPPDATA%\CoastalDrive\ghosts\`，UE5 以半透明车模插值渲染，绝不参与碰撞或判圈。

1. **允许修改**：`tools/ue5/ue5_game_host.py`、`src/ghost.py`（或新增轻量幽灵记录读写模块）、`ue5/Source/CoastalCareerUE/CareerBridgeGameMode.h`、`ue5/Source/CoastalCareerUE/CareerBridgeGameMode.cpp`、`ue5/Source/CoastalCareerUE/CoastalAtelierUI.h`、`ue5/Source/CoastalCareerUE/CoastalAtelierUI.cpp`、`tests/test_ue5_game_host.py`、`docs/current-progress.md`、本任务包。
2. **只读参考**：`native/fast_solver/fast_game_engine.hpp`、`src/game_fast_backend.py`、`src/session.py`、`docs/tasks/BACKEND-HARDENING-2026.md`。
3. **不得修改**：120 Hz C++20 物理求解核心参数与既有 `CTRL <keys_mask> <action_flag> <seq>` 协议兼容性、既有 8 张地图的地形/植被资产、车库默认物理参数。

## 验收

- [ ] 既有 `CTRL` 键盘协议 62 项测试零回归；新增 `CTRLA` 协议测试覆盖合法模拟量、越界限幅、`NaN/Inf` 拦截及与键盘切换无残留输入。
- [ ] UE5 驾驶期按 `R` 键触发原生原地安全复位（不清空车流与局内统计），在来车占位时清晰弹出 `reset_blocked` HUD 提示；暂停菜单与 `Shift+R` 可正常重开整局。
- [ ] 有效最佳圈自动原子落盘幽灵记录，损坏文件或跨 `physics_version` 记录安全忽略不崩溃；重跑同图时可见半透明幽灵车平滑回放且零物理碰撞参与。
- [ ] T0 与 T1 通过；UE5 Shipping 独立包编译 0 错 0 警告，8/8 地图隔离 Sim 校验全通（`emerg=0`），实拍截图与人工手柄/复位/幽灵体验分别记账。

## 验证命令与边界

1. **T0**：
   `.\.venv\Scripts\python.exe -m ruff check tools/ue5/ue5_game_host.py tests/test_ue5_game_host.py`
   `.\.venv\Scripts\python.exe -m pytest tests/test_ue5_game_host.py -v`
2. **T1**：
   `.\.venv\Scripts\python.exe -m pytest tests/test_ue5_game_host.py tests/test_game_fast_backend.py tests/test_race*.py -v`
   `.\.venv\Scripts\python.exe tools\ue5\build_standalone_ue5_game.py --config Shipping`（或按需 `--embed-only` 验证 SimBundle）
3. **T2 / T3**：本包为 M1-A 功能块，收口跑 T1 与 UE5 隔离 Sim 校验；待 M1-B 共同收口时按需跑一次 T2。
4. **实际渲染 / 性能 / 人工 Gate**：实机连接 Xbox/PlayStation 手柄运行 `launchers/game-ue5-standalone.cmd`，验证摇杆线性转向、扳机线性油门/刹车、`R` 键原地扶正与受阻提示、以及最佳圈幽灵车视觉与帧率平稳度。
5. **失败升级**：UE5 C++ 手柄输入路由或半透明幽灵材质引发 PSO/渲染异常且两轮修复未果时，保留构建日志与实拍截图交规划模型决策。

## 交接（完成或阻塞时更新这里）

1. **实现结果**：待执行。
2. **验证**：待执行。
3. **提交范围**：待执行。
4. **人工结论**：待确认（不得由自动测试代填）。
5. **下一步**：完成后顺次推进 [BRIDGE-UE5-01-LAB-LOOP](BRIDGE-UE5-01-LAB-LOOP.md)。
