# 游戏后端全面完善与硬化（BACKEND-HARDENING-2026）

日期：2026-12-03
基线提交：`2acf7457`（本地未提交，待用户复核后按需提交）
协同方式：由 Antigravity（Gemini 4 Neon High）负责全栈后端审计、分阶段架构设计与代码复核验收，逐阶段指挥本机 Codex（`gpt-6.2-sol` / `high`，`unelevated` + `workspace-write`）实施 Stage 1–3，最后完成 Stage 4 打包植入与全量回归。

## 1. Stage 1：C++20 游戏物理求解器精度对齐与零速/起步兜底根治

1. **求解器与 `fast_engine.cpp` 核心对齐**：
   1. 修复 `native/fast_solver/fast_game_engine.cpp` 中 `read_state()` 遗漏轮胎力 `fx/fy` 与传动端口扭矩热启动、`reset()` 未初始化 `wheels_[i].radius`、`observe()` 横向力臂偏移误加 `w.deformation`（改为 `-w.trail * frame.tangent` 并追踪 `pending_`）、`step()` 子系统顺序与多子步前轮转角线性插值，以及 `esc_active` 仅检查 `stability_.scale` 而遗漏单轮制动介入的缺陷。
   2. 定位并根治零速起步离合接合瞬态（`tick≈10`）失败根因：齿轮损耗扭矩在输出轴过零时发生阶跃跳变。在 `fast_joint_solver.hpp` / `physics/joint_physics.hpp` / `physics/algebraic_jacobian.hpp` 引入默认 `0.0`（Lab 零影响）的 `gear_loss_transition` 参数，由 `fast_game_engine.cpp` 启用连续低速过渡；并在 `settle_on_road()` 补齐半步重试与松刹稳态阶段。
   3. 实测 8 图 × 3 工况（24 组）求解器诊断对比：

| 24 组累计指标 | 基线（`2acf7457`） | Stage 1 后 |
|---|---:|---:|
| 落车首次子步失败 `settle_f` | 21 | 9（仅陡坡图，均由半步重试通过） |
| 落车紧急阻尼 `settle_emerg` | 21 | **0** |
| 驾驶起步/行进首次失败 `drive_f` | 30 | **0** |
| 驾驶紧急阻尼 `drive_emerg` | 22 | **0** |
| 移动中紧急阻尼 `moving_emerg` | 0 | **0** |

2. **`GameRoad` 缓存复位与折线热启动投影**：在 `native/fast_solver/fast_game_road.hpp` 新增 `reset_hints()`（复位/重置时清空陈旧车轮投影提示），并为 `PolylineOpen` / `PolylineClosed` 实现 O(1) 局部窗口 `project_near()`（超距自动回退精确投影；开放/闭合各 50,000 点逐字段一致）。
3. **向后兼容扩展 `GameSnapshot` 权威遥测**：在 `fast_game_engine.hpp/.cpp` 与 `src/game_fast_backend.py` 新增 `fast_game_snapshot_v2`，补齐真实轮-路接触点、接触法线、悬架力、坡度阻力 `grade_force` 以及发动机/离合/驱动扭矩与 `shift_phase`，同时保持既有旧版 C 快照缓冲区 ABI 零越界兼容。

## 2. Stage 2：原生原地安全复位、风载透传、单次初始化、传输层修复与全 8 车型矩阵

1. **原生安全复位 `fast_game_recover_player`**：
   1. 在 `native/fast_solver/fast_game_traffic.hpp` 新增 `TrafficSystem::is_recovery_clear()`，基于 OBB 分离轴检测目标车位（含横向 `+0.6 m`、纵向 `+2.5 m` 安全余量）是否被活动 NPC 占用。
   2. 在 `fast_game_engine.hpp/.cpp` 新增并导出 `fast_game_recover_player()`：受阻返回 `1` 且零改动世界状态；安全时仅重置玩家位姿、速度与传动系，**完整保留 `tick`、`time`、`collisions`、全部活动 `traffic` 与累计求解诊断**。
   3. 在 `src/game_fast_backend.py` 接入 `fast_game_recover_player`，发布一次性 `"player_reset"` / `"reset_blocked"` 快照事件，成功时递增 `contact_epoch` 刷新音频状态，并补齐此前遗漏的 `self.wind` 风载透传。
2. **`Session` 与 `snapshot_wire` 修复**：
   1. `src/session.py::Session.start()` 新增可选 `traffic_count=None` 参数，消除自由探索模式先建 12 车再重置清零的双次初始化开销。
   2. 修复基线遗留的 `src/snapshot_wire.py` 缺少 `SolverDiagnostics` 注册导致实验台快照导出失败的回归，并保留全部历史版本解码布局向后兼容。
3. **测试扩展**：`tests/test_game_fast_backend.py` 扩充至 **30 项**，覆盖全部 8 款车库车型（RWD/FWD/AWD 及非线性减振器）零紧急阻尼、原地安全复位（成功与受阻）、风载效应、单次初始化及快照遥测/旧缓冲边界。

## 3. Stage 3：`UE5GameHost` 后端加固与真实 UDP 端到端测试

1. **加固 `tools/ue5/ue5_game_host.py`**（保持 UE5 C++ `CareerBridgeGameMode.cpp` 协议 100% 向后兼容）：
   1. 抽取 `_step_driving_ticks()`，在单帧追步（1–4 物理步）时跨步聚合全部 `impacts`（追踪 `contact_epoch` 切换），修复多物理步下碰撞音效被后一步覆盖丢失的缺陷。
   2. `STATE.settings` 的 `abs`/`tcs`/`esc` 与 `driving_mode` 对齐读取持久化 `mode_store`，暂停态修改时返回明确提示“已保存，下一场驾驶生效”，同时 `SNAP` 实时辅助位继续如实反映当前运行物理。
   3. `start_free_drive` 改传 `traffic_count=0` 单次建世界；加固 `set_setup` / `select_paint` / `set_gameplay` / `set_audio` / `cycle_radio` 对 `NaN` / `Inf` / `bool` / 非法类型的输入防护，仅接受 `127.0.0.1` 回环数据包。
   4. 新增 `op="recover"` 与 `CTRL` `action_flag=3` 原地安全复位支持；新增原子落盘、坏文件容错的 `DistanceChallengeStore`（`distance-challenge-best.json`），按 `(map_id, traffic_density)` 真实保存并回传 `best_seconds` / `best_stars`。
2. **新增 `tests/test_ue5_game_host.py`（62 项测试）**：基于真实本机回环 UDP 套接字与隔离临时存档目录，全面覆盖 `HELLO`/`CTRL`/`STATE`/`SNAP`/`TRAF` 协议线格式、`STATE` 体积安全裕量、命令幂等与畸形包容错、全 8 图 × 5 模式（40 组合）、全 8 车型与调校/套件/涂装链路、暂停设置一致性、原地复位、多步碰撞音频聚合、五公里挑战与生涯存档持久化及 `quit` 干净退出。

## 4. Stage 4：隔离校验升级、独立版植入、CI 对齐与全量验证

1. 升级 `tools/ue5/build_standalone_ue5_game.py` 无宿主隔离校验：收紧为 `emerg == 0`，增加非高速图单次 0 车流初始化、原地安全复位校验，以及隔离环境内真实 UDP `UE5GameHost` 握手/`STATE`/`SNAP`/`quit` 冒烟校验。
2. 更新 `.github/workflows/ci.yml`：将 `src/snapshot_wire.py`、`tests/test_ue5_game_host.py` 与 `tests/test_physics_wire.py` 纳入 Windows CI 的 Ruff 与 pytest 回归。
3. 执行与实测结果：
   1. `.venv\Scripts\python.exe native\fast_solver\build.py`：3 个 C++20 DLL（`fast_kernel.dll`、`fast_engine.dll`、`fast_game_engine.dll`）零警告零错编过。
   2. `.venv\Scripts\python.exe tools\ue5\build_standalone_ue5_game.py --embed-only`：自包含 `SimBundle`（211.2 MB）8/8 地图隔离校验全通（`0.117–0.191 ms/tick`，`emerg=0`），UDP 宿主冒烟通过，已热植入 `ue5/Packaged/Windows`。
   3. Ruff 静态检查（全仓语法/未定义 + 活跃后端模块全规则）：全部通过（0 错）。
   4. `.venv\Scripts\python.exe -m pytest --collect-only -q`：全仓 **3,311 项用例零报错收集**。
   5. 定向全量后端回归（18 份测试文件：`test_game_fast_backend.py`、`test_ue5_game_host.py`、`test_lab_fast_backend.py`、`test_physics_wire.py`、`test_core.py`、`test_career*.py`、`test_highway*.py`、`test_race*.py`、`test_session_clock.py`、`test_soundscape.py`、`test_garage_setup.py`、`test_audio_settings.py`、`test_esc_settings.py`）：**258 passed in 133.67s**。
   6. 人工实机体验：尚未上机实测，待用户运行 `launchers/game-ue5-standalone.cmd` 体验确认手感、音效与五公里挑战成绩记录。
