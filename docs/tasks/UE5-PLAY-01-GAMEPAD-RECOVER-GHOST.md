# UE5-PLAY-01-GAMEPAD-RECOVER-GHOST UE5 模拟量手柄输入、原生原地安全复位与只读幽灵车

1. **状态**：`in_progress`（自动化回归与 UE5 Shipping 独立版打包已全部完成验收；待用户连接手柄实机体验并签收）
2. **基线 commit**：`b986c1c3`（M0 收口基线）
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

- [x] 既有 `CTRL` 键盘协议 62 项测试零回归；新增 `CTRLA` 协议测试覆盖合法模拟量、越界限幅、`NaN/Inf` 拦截及与键盘切换无残留输入。
- [x] UE5 驾驶期按 `R` 键触发原生原地安全复位（不清空车流与局内统计），在来车占位时通过 `toast_seq` / `toast_text` 清晰弹出受阻提示；暂停菜单与 `Shift+R` 可正常重开整局。
- [x] 有效最佳圈自动原子落盘幽灵记录，损坏文件或跨 `physics_version` 记录安全忽略不崩溃；重跑同图时经 `GHOST 1` 下发位姿并在 UE5 渲染半透明无碰撞幽灵车（复位局自动失效不覆写最佳）。
- [ ] T0 与 T1 已全部通过（Ruff 0 错，98 passed），UE5 Shipping 独立包编译 0 错、8/8 地图隔离 Sim 校验全通（`0.100–0.193 ms/tick`，`emerg=0`）；人工手柄/复位/幽灵实机体验待用户上机签收（不代填）。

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

1. **实现结果**：
   1. `src/controls.py` 新增 `AnalogController`（归一化模拟量直通 `Control`，零键盘速率裁剪）；`tools/ue5/ue5_game_host.py` 新增向后兼容 `CTRLA <throttle> <brake> <steer> <action_flag> <seq> [keys_mask]` 解析、越界限幅、`NaN/Inf` 拦截及与键盘 `CTRL` 零残留互切。
   2. `ue5_game_host.py` 新增 `toast_seq` / `toast_text` 即时提示状态，`_recover()` 精准区分成功与 `reset_blocked`；UE5 端 `CareerBridgeGameMode.h/.cpp` 与 `CoastalAtelierUI.cpp` 接入标准手柄轴（左摇杆 + RT/LT + 死区/线性度持久化设置页）与功能键、驾驶期短按 `R` 发 `ActionFlag=3`（`Shift+R` 发 `ActionFlag=2`）并在顶部居中胶囊统一显示视角切换与复位/受阻提示。
   3. 新增零 Panda3D 依赖的只读幽灵模块 `src/ue5_ghost.py`（120 Hz 位姿录制、SHA-256 + `physics_version` 隔离原子落盘、损坏安全忽略与最短角插值），`ue5_game_host.py` 经 `GHOST 1/0` 下发位姿，UE5 端复用已 Cook 材质 `M_CarGlass_Clear` 渲染半透明无碰撞幽灵车与动态车轮。
2. **验证**：
   1. `ruff check src/controls.py src/ue5_ghost.py tools/ue5/ue5_game_host.py tests/test_ue5_game_host.py`：0 错。
   2. `pytest tests/test_ue5_game_host.py tests/test_game_fast_backend.py -v`：**98 passed in 13.52s**（含新增 6 项 `CTRLA` / 复位 `toast_seq` / `UE5GhostStore` / UDP `GHOST` 端到端测试）。
   3. `tools/ue5/build_standalone_ue5_game.py --config Shipping --ue-root D:\UE_5.8`：UE5 Shipping 编过打包成功（`3m30s`），自包含 `SimBundle`（`211.3 MB`）8/8 地图隔离校验全通（`0.100–0.193 ms/tick`，`emerg=0`），UDP 宿主冒烟通过。
3. **提交范围**：`b986c1c3..HEAD`（本地提交，未推送远端）。
4. **人工结论**：待用户连接标准手柄运行 `launchers/game-ue5-standalone.cmd` 实机体验手柄转向/踏板、`R` 原地复位提示与最佳圈幽灵车回放后签收。
5. **下一步**：可顺次推进 [BRIDGE-UE5-01-LAB-LOOP](BRIDGE-UE5-01-LAB-LOOP.md)。

## 2026-12-04 游戏缺陷修复

- 250 ms 未收到 `CTRL` 或 `CTRLA` 即释放人工控制，正在运行的 AI 退出。新独立版用实际 UDP 发包复测，断包后油门归零，新输入可正常恢复。实时车轮与幽灵记录使用同一物理角度单位，旧格式幽灵文件保留，重跑后生成新格式。
- `test_ue5_game_host.py`、`test_game_fast_backend.py`、`test_ai_highway_env.py` 及赛道、生涯、圈速与会话相关用例共 202 项通过。改动 Python 文件 Ruff 通过，0/17/23 三种子各 1,200 步无头通过。Shipping 编译打包与内嵌 Sim 的 8 图隔离校验通过。窗口验收覆盖车库重载、车辆试跑和生涯道路开启 AI，标准手柄与长时间驾驶待用户体验。
- 当前基线 `60c0c6d0`，源码未提交。录制跨局和车库重载见 [BRIDGE-UE5-01](BRIDGE-UE5-01-LAB-LOOP.md#2026-12-04-遥测修复)，计时圈隔离见 [AI-ENV-01](AI-ENV-01-CPP-GYM-RL.md)。
