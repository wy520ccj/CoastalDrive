# CoastalDrive 工作规则

- 新会话先读 `docs/current-progress.md` 和当前 `docs/tasks/<ID>.md`，再看 `git status` / 相关差异；只按任务需要补读文件。
- 源码、接口和测试定义实际行为；进度页记录当前事实，`docs/development-plan.md` 定义路线，旧 review 只是对应版本的证据。
- 默认单条施工线：规划模型定范围，实施模型完成一个可独立验收的功能块；不默认创建并行 agent 或新任务。
- 阶段规划、核心接口变更、同一问题两轮实质修复仍失败、阶段复核时使用高能力模型；普通测试失败先复现和修复。
- 当前架构：游戏主线为 **UE5 (`ue5/`) + 纯 C++20 权威物理引擎 (`native/fast_solver/fast_game_engine.cpp`) + Python 玩法宿主 (`tools/ue5/ue5_game_host.py`)**；车辆动力学实验台为 **Python + C++20 `fast_solver` + Panda3D/Bullet 参考核**。统一使用 `.venv/Scripts/python.exe`，不安装到全局环境。
- 保持 Controller → Control → Simulation → Snapshot → 游戏规则/表现/UI/后续 AI；Simulation 是唯一权威物理世界，120 Hz 固定步。物理不得依赖 UI、Scene 或 Audio；UI 不维护第二套车辆状态，AI 不模拟键盘。
- 代码简洁直白、按作用分块，可读性优先；注释和文档字符串用中文，只解释必要的意图与边界。
- 按业务职责组织，架构先确定、重构随功能发生；不按行数拆文件。禁止 ECS、事件总线、DI、Service Locator、多层 Manager、Factory/Repository 堆叠、BasePage/PageManager/页面注册器及预建抽象。
- 文件、字体、配置、资源、设备、外部进程边界正常处理错误；内部明确接口直接访问，不用 hasattr/getattr 默认值、宽泛异常或 silent fallback 掩盖错误，不顺手清理无关旧代码。
- 数值求解兜底（如半步重试、紧急阻尼步）必须通过 `GameSnapshot` / `SolverDiagnostics` 显式暴露计数，不得静默掩盖求解失败。
- 不靠瞬移、关闭碰撞或放宽阈值掩盖交通问题；先保留固定种子复现。
- 保留玩家认可的驾驶参数、倒车调姿规则、镜头与操控体验；外观不得暗改物理性能。
- 路径不得硬编码个人盘符或外部目录；UE5 安装根目录通过 `--ue-root` 或环境变量 `COASTAL_UE5_ROOT` / `UE5_ROOT` / `UNREAL_ENGINE_ROOT` 解析。
- `archive/`（含 `archive/2026-10-17/legacy/` 与 `archive/2026-12-02/`）、相邻 `../ADAS` 和原 ZIP 只读；保留已有未提交工作，不覆盖或重置他人成果。
- 本地开发为默认；远端推送/发布按用户当次授权执行。
- 验证优先相关短检查，节省额度；同一版本已有有效结果不重复跑。修改行为跑相关 T0，任务完成跑 T1；小阶段才跑 T2，阶段 Gate 才安排 T3。具体入口见 `docs/tasks/README.md`。
- 失败、超时、中断、未跑必须如实记录；短测、离屏渲染、人工驾驶分别记账，不能互相替代。
- 手感、画面、声音的阶段验收须有用户实际体验结论，自动测试通过不等于阶段通过。
- 收尾更新任务包和精简进度页，记录基线/提交范围、命令、证据和下一步；不把聊天记录或施工流水账加入长期规则。
- 本地提交只包含本任务成果；未提交时明确记录工作区状态，不虚构 commit。完成任务包保留存档，下一任务无需阅读。

## 按需入口

| 涉及内容 | 从这里开始 |
|---|---|
| C++20 游戏物理与求解器诊断 | `native/fast_solver/fast_game_engine.cpp`、`native/fast_solver/fast_game_engine.hpp`、`src/game_fast_backend.py`、`tests/test_game_fast_backend.py` |
| UE5 前端、宿主与打包 | `ue5/Source/CoastalCareerUE/CareerBridgeGameMode.cpp`、`CoastalAtelierUI.cpp`、`tools/ue5/ue5_game_host.py`、`tools/ue5/build_standalone_ue5_game.py`、`launchers/game-ue5-standalone.cmd` |
| 交通/恢复 | `native/fast_solver/fast_game_traffic.hpp`、`src/highway_driver.py`、`src/traffic_recovery.py`；设计依据 `docs/traffic-research.md`、`docs/traffic-recovery.md` |
| 车辆物理/实验台 | `native/fast_solver/fast_engine.cpp`、`src/vehicle.py`、`src/vehicle_dynamics.py`、`src/driver_assist.py`、`src/powertrain.py`、`src/lab_application.py`、`src/lab_fast_backend.py`；`docs/vehicle-physics.md`、`docs/vehicle-lab.md` |
| 无限道路/赛段 | `native/fast_solver/fast_game_road.hpp`、`src/highway_segments.py`、`src/highway_curve.py`、`src/streamed_road.py`、`src/career_courses.py`；`docs/H4B-curves-design.md` |
| 玩法/声音/配置 | `src/session.py`、`src/race.py`、`src/highway_run.py`、`src/soundscape.py`、`src/settings.py`、`src/career_garage.py` |
| 素材与归档 | `docs/asset-register.csv`、`archive/README.md`；新增资源记录真实来源、许可及加工过程 |
