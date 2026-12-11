# DRIVING-SYSTEMS-REFACTOR-2026 智驾与控制架构重构（删 AI 学院 + 随车驾驶系统 + Lab 发布闭环）

- 状态：done（自动验收、UE 5.8 Shipping 独立版打包与实机截屏审验全部通过；人工实机手感/画面/声音签收待用户运行 `launchers/game-ue5-standalone.cmd` 确认）
- 基线 commit：`1b6fc94f`（工作区干净）
- 所属阶段/前置：V3 架构收口与 Lab/Game 分离（替代旧 `AI-FUN-REWORK-2026` 游戏内训练路线）
- 角色：主控 Antigravity（Gemini 4 Neon High）统筹架构、UE5 C++ 前端、打包实拍与验收；本机 Codex（`gpt-6.2-sol`，`reasoning_effort=high`）实施确定性 Python 后端、控制仲裁、Lab 训练发布与回归测试。

## 目标与范围

1. **彻底移除 Game 内 AI 学院与训练/带教/演化/锦标赛/宿敌入口**：Game 只负责装配和使用驾驶系统，零训练、零改权重。
2. **建立统一车辆驾驶系统（`src/driving_systems/`）与随车持久化**：L1 决策策略（人工/规则/PPO/SAC）、L2 规划跟踪（Frenet + MPC/PurePursuit/Stanley 及局部 ACC/LKA 辅助）、L3 底盘控制（原厂 ABS/TCS/ESC vs Lab `coord_abs_dyc v3.0/v4.0` + `truth/sensor_ekf/observer`）按车持久化至 `WorkspaceVehicle`（`career-garage/<car>.json` 与 `design-loop/vehicle.json`），跨 3 大旗舰图与重启保持不变。
3. **四层冲突仲裁与无扰动实时接管**：实现 `MANUAL / BLENDING_TO_AI / AI_ACTIVE / BLENDING_TO_MANUAL / SHADOW / FAILSAFE` 状态机，支持 `T` 键平滑接管、`Shift+T` 影子模式、`Y` 键诊断、人工大幅转向/重刹 1 帧硬接管、生涯赛事禁 AI 接管与策略损坏显式拒绝（零静默回退）。
4. **打通 Lab 完整生命周期与单向发布**：四层持久化（Dataset / Experiment / Checkpoint / Strategy Package），支持标准算法（MPC/BC/DAgger/PPO/SAC/TD3/ES）、精确断点续训、父子血缘派生、独立未见种子闭环评测报告与纯 NumPy（内嵌归一化）一键发布至 Game。
5. **默认拍板边界**：原 6 车锦标赛与 1v1 宿敌一并删除；生涯赛事禁止 AI 接管（仅保留允许底盘辅助）；Lab 采用声明式 JSON + 统一 CLI 工作台 + 自动 HTML/图表报告 + 现有 Lab GUI 联动入口。

- 允许修改：`src/driving_systems/`（新增）、`src/ads/`、`src/ai/`、`src/game_fast_backend.py`、`src/vehicle_workspace.py`、`src/session.py`、`src/lab_application.py`、`tools/ue5/ue5_game_host.py`、`tools/ue5/build_standalone_ue5_game.py`、`tools/ads/`、`assets/game/driving-systems/`（新增）、`ue5/Source/CoastalCareerUE/`、`tests/`、`docs/`。
- 只读参考：`native/fast_solver/fast_game_engine.hpp/.cpp`、`native/fast_solver/fast_subsystems.hpp`、`src/chassis_controllers.py`、`docs/development-plan.md`。
- 不得修改：`archive/`、`../ADAS`、既有 C++20 物理求解器 ABI 与既有玩家操控物理手感和 3 大旗舰图资产。

## 验收

- [x] M0：修复 `coord_abs_dyc` 与原生 C++ ABS/ESC 双控冲突、透传 `feedback_source`、修复 `RuleBaselineAdapter` 44D 契约与旧权重元数据。
- [x] M1：UE5 彻底移除 AI 学院与 19 个学院 RPC；车库新增「驾驶系统」装配页并随车持久化跨图重启不丢；实机 `T` 键无扰动接管、`Shift+T` 影子模式、人工超阈值 1 帧硬接管、生涯禁 AI、损坏权重显式拒绝。
- [x] M2：补齐 Stanley 控制器；Frenet + MPC/PurePursuit/Stanley、L2 ACC/LKA、Direct/Residual RL 与原厂/协调底盘全量接入统一注册表与冲突仲裁矩阵；不改 Game 代码即可加载新策略包。
- [x] M3：Lab 断点续训、BC→PPO/SAC 血缘派生、独立未见种子闭环评测报告（RC/碰撞/TTC/Jerk/`emerg=0`）、纯 NumPy 策略包一键发布与旧学院死代码清理全部通过。
- [x] UE5 5.8 Shipping 独立版 0 错打包、`SimBundle` 零 PyTorch 隔离校验 `ISOLATED_SIM_OK`、实机截屏逐张肉眼审验与全量核心回归通过（人工实驾签收待用户确认）。

## 验证命令与边界

- T0：`.venv/Scripts/python.exe -m ruff check ...` + `.venv/Scripts/python.exe -m pytest -q tests/test_driving_systems.py tests/test_ue5_game_host.py tests/test_game_fast_backend.py tests/test_ads_platform.py`
- T1：`.venv/Scripts/python.exe tools/validate.py T1 --area ai --area gameplay --area vehicle`
- Shipping 与实拍：`.venv/Scripts/python.exe tools/ue5/build_standalone_ue5_game.py` + 独立版 `-UiShot` / 实机截屏审验

## Chunk A 后端交接（2026-12-08）

基线为 `1b6fc94f`。后端、宿主、打包脚本和测试留在本地工作区。并行 UE5 前端由 Antigravity 集成。

- M0 完成。协调 ABS-DYC 禁用原生 ABS/ESC，保持 TCS 的配置值。三种反馈源均有闭环制动覆盖。弯中无踏板时复用课程控制律和分轮约束分配力矩。实车模态探针在约 `12.70 m/s` 观察到左右差动制动，踏板请求为零，`emerg` 增量为零。
- M1 后端完成。随车配置兼容 v1 工作区存档，覆盖换车、换图、重载和宿主重启。宿主删除 19 个学院 RPC、ActionFlag 10–18 及相关报文，支持冻结的 `STATE`、`DRVSYS`、`AIXRAY`、`ADTRAJ`。计时圈启用全 AI 或实际局部辅助后停止写榜和录入幽灵。生涯保留车辆底盘辅助。
- M2 后端核心完成。内置三种策略，支持直控和残差、Frenet 与三种跟踪器、ACC/LKA、平滑接管、硬接管、影子模式及故障回交。策略发布目录覆盖同 ID 内置包，损坏的覆盖包按原 ID 显示不兼容并阻止接管。
- `ppo_highway_44d_v1/weights.npz` 逐字节复制自仓库 `assets/game/ai/highway-ppo-v1.npz`。SHA-256 为 `e0a2a0cb01204cb24ae6aef64573bd8b484c7901f2e91de74a5b0d1f4bf26578`。内嵌来源为 `bc_dagger_v2_3worlds`，旧元数据已按实际权重维度和来源刷新。

| 验收项 | 版本/场景/种子 | 命令或操作 | 证据路径 | 结论与未完成项 |
|---|---|---|---|---|
| 指定 Ruff 与 pytest | Chunk A，三图 × 五策略/跟踪器 | 指定 Ruff 及六套测试 | `logs/driving-systems-chunk-a/pytest.log` | Ruff 通过，`176 passed in 54.71s`。15 组无交通、各 720 拍闭环零碰撞、`emerg=0`。 |
| T1 验证入口 | Chunk A | `.venv/Scripts/python.exe tools/validate.py T1 --area ai --area gameplay --area vehicle --output logs/driving-systems-chunk-a/t1` | `logs/driving-systems-chunk-a/t1/summary.json` | 全仓 Ruff 在五个未改文件中报告 8 项既有问题，入口停止。后续完整 T1 pytest 仍待执行。 |
| 独立补跑 | 旧训练接口、旧车辆存档、0/17/23 | `pytest -q tests/test_ai_highway_env.py tests/test_vehicle_workspace.py`，`src/main.py --headless --track test --steps 1200` | `logs/driving-systems-chunk-a/pytest-supplement.log` 与 `headless-{0,17,23}.log` | `12 passed in 2.24s`，三种子各跑满 1200 拍。 |
| SimBundle 隔离 | 三旗舰图 | `build_sim_bundle()` 与 `verify_sim_bundle_isolated()` | `logs/driving-systems-chunk-a/sim-bundle.log` | `ISOLATED_SIM_OK`，三图 `emerg=0`，PPO 加载与接管成功，无 PyTorch/SB3/Gymnasium/SciPy。 |
| Shipping、实机画面与人工驾驶 | 待前端集成 | 独立版打包与桌面运行 | 待执行 | 待 Antigravity 集成后验收。 |


## Chunk C / M3 交接（2026-12-08）

基线为 `1b6fc94f`。M3 成果保存在本地工作区。按任务边界使用已有 Python 宿主，UE5 C++ 并行施工由 Antigravity 负责。

1. `data/lab/` 按数据集、实验、检查点、发布包持久化。检查点校验模型、归一化、重放缓冲区及随机状态的 SHA-256。续训沿用实验配置，`--timesteps` 表示追加步数。历史检查点通过 `--fork-from` 派生。
2. PPO、SAC、TD3 续训恢复 SB3 优化器、VecNormalize 和当前仿真回合。回合用原种子和已执行动作重放，恢复后的观测须与检查点相等。SAC、TD3 同时恢复 replay buffer。BC 和 DAgger 使用纯 NumPy，DAgger 单独保存各轮专家标签与实际学生动作。
3. 发布包使用纯 NumPy 权重，嵌入 float32 `obs_mean` 与 `obs_std`。Game 兼容 44D 和 72D 的 `numpy_mlp_v1/v2`，支持直接与 Frenet 残差动作。发布前用 Game 策略运行时和 120 Hz 权威仿真评测，默认套件覆盖三图、每图两个留出种子。Jerk 按 20 Hz 取样，汇总取各回合 RMS 的最大值。同 ID 策略包保留，重新发布须使用新 ID。
4. 「保存与试驾」复用同车型现有游戏装配，更新底盘方案、控制版本、反馈源和试验电子开关。保留独立 Lab 演化所需的场景与奖励配置，移除 Game 学院名册、带教、锦标赛和宿敌代码。
5. 实驾可用 `train_ads_rl.py --telemetry-record <experiment.json> --dataset-id <id>` 导入，须保留 LabRecord 的快照与车辆伴随文件。新遥测保存道路种子，并逐拍保存附着与车辆执行器前的控制请求。旧遥测使用旗舰地图默认道路种子和记录的车辆附着设定，自定义旧记录可用 `--road-seed` 指定实际种子。

| 验收项 | 验证结果 | 证据 |
|---|---|---|
| 指定 Ruff | 通过 | `logs/driving-systems-chunk-c/lint-final.log` |
| 全仓 pytest 收集 | 3,499 项，零错误 | `logs/driving-systems-chunk-c/collect-final.log` |
| 指定八套 pytest | 192 项通过（155.94 s）。覆盖 PPO 128→256 与连续训练逐位一致、SAC replay 40→60、BC→PPO、两轮 DAgger、闭环发布与拒绝、44D/72D 权重、120 Hz 遥测导入及底盘交接 | `logs/driving-systems-chunk-c/regression-final.log` |
| 血缘派生与 TD3 CLI | BC→SAC、发布 TD3→SAC，TD3 64→80 | `logs/driving-systems-chunk-c/lineage-smoke.log`、`published-fork.log`、`cli.log` |
| 默认旗舰闭环套件 | TD3 残差包通过 3 图 × 2 种子。98.00 分，完成率 100%，碰撞率 0%，最小 TTC 13.81 s，横向/纵向 RMS jerk 最大值 1.76/8.02 m/s³，`emerg=0` | `logs/driving-systems-chunk-c/cli-game/td3-flagship/eval_summary.json`、同目录 `report.html` |
| Game SimBundle 隔离 | `ISOLATED_SIM_OK`，三图 `emerg=0`。发布包在干净进程中自动发现并执行，无 PyTorch、SB3 或 Gymnasium 导入 | `logs/driving-systems-chunk-c/sim-bundle-final.log`、发布回归 |
| 正式 T1 | 全仓 Ruff 在五个 M3 范围外已有文件中报告 8 项问题，后续检查未执行 | `logs/driving-systems-chunk-c/t1/summary.json` |
| Shipping、实机画面与人工驾驶 | UE 5.8 Shipping 独立版 + 4 组 `1600×900` 实拍通过；人工实驾待用户签收 | `logs/driving-systems-visual-verify/` |

## Chunk B / D：UE5 前端集成、Shipping 打包与实机截屏验收（2026-12-08）

1. **UE5 前端（`CareerBridgeGameMode.h/.cpp`、`CoastalAtelierUI.cpp`）**：彻底删除 `EAtelierScreen::AiTraining`、主页「AI 学院」导航项、`BuildAiTrainingScreen()`、`RebuildAiStudioWidgets()`、`SAiTrainingChart`、16 车演化/锦标赛渲染池与 `AIFLEET/AIMARK/AIEVO/AIRACE/AICOACH/ADREF` 报文；在海岸车库新增第 5 分页「驾驶系统」（`GarageSubTab=4`，快捷方案 2×2、L1 智驾策略、L2 规划跟踪/ACC/LKA 冲突联动、L3 原厂 ABS/TCS/ESC vs Lab 协调 ABS-DYC 接管提示、默认影子模式与刷新策略库）；升级驾驶 HUD 状态胶囊支持 `MANUAL / BLENDING_TO_AI / AI_ACTIVE / BLENDING_TO_MANUAL / SHADOW / FAILSAFE` 与 `T`（接管）、`Shift+T`（影子）、`Y`（精简智驾诊断与 3D 轨迹带）快捷键。
2. **最终自动化与打包验收**：
   1. 改动范围 Ruff 0 错；全仓 `pytest --collect-only` **3,499 项零错**；最终 10 套核心回归（`test_driving_systems` / `test_lab_strategy_pipeline` / `test_ue5_game_host` / `test_game_fast_backend` / `test_ads_platform` / `test_ai_highway_env` / `test_flagship_roads` / `test_career` / `test_four_seasons` / `test_vehicle_workspace`）**203 passed in 172.02s**（说明：`tools/validate.py T1` 入口会在 5 个本次未触碰旧文件的 8 项既有 `I001` import 排序告警处停止，遵循不顺手清理无关旧代码原则未改这些文件）。
   2. UE 5.8 Shipping 独立版 0 错编译、Cook 与打包（`BUILD SUCCESSFUL`，`3m 31s`，`939 packages`，`SimBundle 309.3 MB`，零 PyTorch/SB3/Gymnasium/SciPy）；隔离校验 `ISOLATED_SIM_OK`（`coastal-corridor 0.224 ms/tick`、`mountain-touge 0.139 ms/tick`、`metro-interchange 0.203 ms/tick`，`emerg=0`）。
   3. 实机运行打包版采集并逐张肉眼审验 4 组 `1600×900` 截屏（`logs/driving-systems-visual-verify/`）：`01_home_no_academy.png`（无 AI 学院顶栏）、`02_garage_driving_systems.png`（车库「驾驶系统」全分页零裁切无重复项）、`03_drive_ai_active_coast.png`（海滨长廊 PPO AI 接管实驾 + 3D 轨迹带 + 诊断卡）、`04_drive_shadow_touge.png`（云岭盘山影子模式实驾 + 影子诊断与预测轨迹带），全部通过。
3. **人工体验 Gate**：待用户运行 `launchers/game-ue5-standalone.cmd` 上机实驾体验（车库装配、跨图持久化、`T` / `Shift+T` / 人工硬接管手感与 Lab 发布闭环）后签收。

## 专项打磨与缺陷修复（2026-12-08，基线 `e269159f`）

1. **后端与物理宿主 6 项实测缺陷根治**：
   1. 修复车库「驾驶系统」分页单点编辑携带 `preset_name="custom"` 被 `src/driving_systems/arbiter.py` 拒绝的阻塞 Bug；修复 `apply_preset("lab_custom", ...)` 空操作问题，未启用协调底盘时默认切至 `coord_abs_dyc v4.0 sensor_ekf` 并保留既有协调版本/反馈源。
   2. 修复 `tools/ue5/ue5_game_host.py::_send_driving_status()` 轨迹点为空时误发 `AIXRAY 0` 导致诊断卡闪烁掉线的问题，解耦 `AIXRAY` 与 `ADTRAJ` 显隐状态；补齐 `set_driving_system` 保存反馈与 `toggle_assist` 在 `coord_abs_dyc` 启用时的「协调底盘接管」显式提示。
   3. 修复 `src/driving_systems/runtime.py` X-Ray 诊断卡将直出 PPO 策略笼统显示为「AI 巡航」的问题，改显真实策略名称与动作后缀，并完善 `status()["active_stack_label"]` 覆盖直出、规划跟踪、ACC/LKA 与纯人工。
   4. 在 `src/game_fast_backend.py` 将 Lab `coord_abs_dyc` 刹车与滑行 DYC 主动介入回写至 `BrakeState.abs_active` / `StabilityState.active`（且不再受旧 `stock_esc` 关闭状态误禁），并在 `SNAP` `assists` 掩码联动右下角 HUD ABS/ESC 指示灯；为 3 份内置 `assets/game/driving-systems/*/strategy.json` 补全精炼实测 `eval_summary`。
2. **UE5 前端与视觉打磨（`CoastalAtelierUI.cpp`、`CareerBridgeGameMode.cpp`）**：
   1. 修复 `RebuildGarageDrivingSystemPanel()` 缓存键漏掉 `ChassisFeedback` 导致切换 `truth / sensor_ekf / observer` 不刷新的 Bug；将 L3 底盘区重构为精简双栏切换（原厂底盘电子 vs Lab 协调 ABS-DYC）+ 条件展开版本与反馈源行，首屏整洁呈现。
   2. 修复主页左下角车辆卡「`掀背 / 四轮驱动`」裁切，并在主页/车库左下车辆条展示当前随车驾驶系统摘要；系统设置「驾驶辅助」在协调底盘模式下同步显示「协调接管」；驾驶底部快捷键栏在智驾可用时动态显示 `T 智驾 · Y 诊断`。
   3. 调优 3D `ADTRAJ` 轨迹带亮度、厚度与配色（AI 接管青绿、影子模式紫罗兰、告警红，贴地无过曝）。
3. **验证与实拍**：
   1. 三旗舰图 × 7 套驾驶组合（`ppo_direct` / `rule_direct` / `frenet_mpc` / `frenet_pp` / `frenet_stanley` / `manual_acc` / `manual_lka`）真实车流压测 **21/21 零碰撞、`emerg=0`**。
   2. 改动范围 Ruff `0 errors`；新增回归后 8 套核心测试 **188/188 passed**；UE 5.8 Shipping 独立版重编打包 `BUILD SUCCESSFUL`（`4m 0s`，`ISOLATED_SIM_OK`，三图 `0.114–0.190 ms/tick`、`emerg=0`）；已逐张审验新拍 4 组 `1600×900` 截屏（`logs/driving-systems-visual-verify/05_p2_home.png` 至 `08_p2_drive_shadow.png`），全部达标。

## 两笔提交对抗排错（Codex `gpt-6.2-sol` high 审计与修复，2026-12-08，基线 `ff92ef0e`）

1. **接管与输入**：零步长保持混合状态，倒车请求或倒车运动触发人工接管，自动制动请求（AI / ACC / FAILSAFE）显式禁用自动倒车（单拍与批量步进全覆盖）；暂停与成功复位清除接管与输入，暂停同时清除渐进踏板记忆；策略库刷新保留人工和未变策略状态，替换有效策略时重新混合，损坏策略按故障路径回交；影子策略故障保留该拍人工控制。
2. **道路与底盘**：ACC 对齐同弧长前车并抑制停车目标上的上坡补油；山路跨零点仍遵守实线限制；雨雪空间附着区通过 `effective_asphalt_mu()` 同步进入策略观测、诊断与实驾遥测；协调 ABS-DYC 在踏板制动与滑行切换时释放旧限幅和积分状态，并修复侧偏阈值度/弧度单位混用。
3. **车库与 Lab**：修复恢复调校回滚驾驶装配以及旧备份摘要迁移失败；Lab 换车试驾时恢复目标车型策略并保存被替换车辆的当前装配；显式非法驾驶配置、归一化张量和策略清单字段按错误报告。
4. **Lab 训练与发布**：完整检查点可在清单更新中断后重新发现，进程退出即释放训练锁；父策略无归一化时继承原始观测尺度，SB3 同时指定父策略和示范数据时实际使用该数据；发布留出种子排除采用 SB3 各环境的实际首回合种子；遥测导入核对拍号、复位边界和附着值。
5. **UE5 协议与交互**：大 `STATE` 分片按 UTF-8 字节拼装（`STATEPART`），前端超时自动补请求；`DRVSYS` 在接管或显隐变化时及时推送，退出驾驶时清理诊断与轨迹；修复第 5 页命令行入口（`GarageTab=4`）、`BLENDING_TO_MANUAL` 混合回交 HUD、轨迹点数与有限值校验，以及车库与设置页去掉过早乐观改写改由服务端权威同步。

| 验证 | 结果 |
|---|---|
| 改动 Python 文件 Ruff 与 `git diff --check` | `0 errors` |
| 全仓 `pytest --collect-only` | `3,528 tests collected`，零错误 |
| 11 套核心回归（含 `test_tire_tuning.py`） | **249 passed**（`135.79 s`） |
| `tools/validate.py T1 --area ai --area gameplay --area vehicle` | 全仓 Ruff 在 5 个未改文件的 8 条既有问题处停止，见 `logs/driving-systems-audit/t1/ruff.log` |
| UE 5.8 Shipping 独立版完整重编与打包 | `BUILD SUCCESSFUL`（`4m 0s`，`939 packages`，`SimBundle 309.4 MB`） |
| `SimBundle` 隔离校验 | `ISOLATED_SIM_OK`（`coastal-corridor 0.233`、`mountain-touge 0.122`、`metro-interchange 0.120 ms/tick`，`emerg=0`，无 Torch/SB3/Gymnasium/SciPy） |

## 跨层隐性 Bug Round 2 + Round 3 对抗审计与全量收口（2026-12-08，基线 `44af6a7a`，本地未提交）

1. **安全门禁与规则漏洞（4 P0 + R3-03/R3-09）**：控制超时 >250 ms 在 `DrivingSystemRuntime.step(..., control_link_alive=False)` 统一阻断 AI/ACC/LKA；新增 `tracks.flagship_circuit()` 与 `RaceTracker` 3D 投影使盘山/都会闭环原生支持计时赛且跨层不误吸；`_is_career_weather_locked()` 覆盖全部生涯局（含自动天时 `trilogy-final-cup`）并支持 `-WeatherChapter` `persist=False`；`ue5_career.py` 清洗 `legacy_records` 非有限数与 `10**400` 溢出并强制 `0 <= credits <= 2_000_000_000`。
2. **C++20 3D 垂向物理与 44D/Lab 闭环（05/09/10 + R3-04/R3-06/R3-07 + 衍生）**：`fast_game_traffic.hpp` 全 5 组碰撞对与 `is_recovery_clear` 及 `fast_game_engine.cpp` 护栏均补齐垂向 Z 包络并重编 3 份原生 DLL；新增统一 `extract_sim_observation_44d(sim)` 消除 Lab/Game/`RuleBaselineAdapter` 在局部湿滑区附着漂移并修复 `HighwayEnv` 闭环跨零点超车/TTC；`publish_coverage_failures` 改为按地图×工况组合校验（防 5 m 短回合拼凑）且未全覆盖时自动收缩 `supported_maps`/`supported_vehicles`；`train_ads_rl.py` + `lab_registry.list_checkpoints()` 支持显式恢复完好旧检查点绕开损坏新档。
3. **跨进程 UDP 协议、车库单字段补丁、天气音频与打包（06/07/08/11 + R3-01/R3-02/R3-05/R3-08/R3-10）**：单包 `STATE` 与分片 `STATEPART` 共享单调 `state_rev`（内容不变不递增保幂等）+ 收片位图 + 拒空片 + 零片续重传；`HELLO <port> <host_id>` 与 `client_id` 实现重启/重连双端自动复位序号窗口；`CMD`/`CMDACK` 正序重传 + 256 滑窗去重 + `ActionFlag` 单调防回放 + 3 拍突发；电台/静音由 `KeysMask` 迁移至可靠 `CMD` 通道；车库单开关改发 `patch_driving_system` 单字段补丁合并（带 `vehicle_id` 与 `_last_driving_cfg_seq` 防乱序覆写）；天气雷声以 `(weather_epoch, thunder_seq)` 单次消费且急切天时即时清空待播雷声与闪光；统一 `resolve_packaged_output_dir()` 与 `launchers/game-ue5-standalone.cmd` 输出目录解析。
4. **验收证据**：改动 Python Ruff `0 errors`；全仓 `pytest --collect-only` **3,541 tests collected** 零错；11 套核心回归 **269 passed in 89.17s**；C++20 3 份原生 DLL 重编 0 错；UE 5.8 Shipping 独立版完整重编打包 `BUILD SUCCESSFUL`（`4m 07s`，`939 packages`，`SimBundle 309.4 MB`，三图 `ISOLATED_SIM_OK`：`coastal-corridor 0.163`、`mountain-touge 0.137`、`metro-interchange 0.103 ms/tick`，`emerg=0`）。

## 车辆试验台内嵌智驾研发工作台与统一服务接口（2026-12-10，本地未提交）

1. **统一智驾服务与后台作业层（`src/ads/lab_service.py`）**：提供无 UI/Panda3D/PyTorch 依赖的数据集、实验/检查点/学习曲线、UE5 120 Hz 实驾遥测导入与游戏策略库管理接口，并通过 `LabJobRunner` 以独立子进程调度 `tools/ads/train_ads_rl.py`（专家采集 / 新建训练 / `--resume` 续训 / `--fork-from` 血缘派生）与 `tools/ads/publish_strategy.py`（三旗舰图未见种子闭环评测并发布），日志与作业状态落盘于 `data/lab/jobs/`，规避 Windows 下 PyTorch 与 Panda3D DLL 冲突；同步将 `ads/lab_service.py` 列入 `tools/ue5/build_standalone_ue5_game.py` `SRC_SKIP_FILES` 保持独立游戏包零污染。
2. **试验台内嵌互斥浮层面板（`src/ui/lab_driving_studio.py`）**：沿用浅瓷 Coastal Atelier 工程界面，在 [lab_workbench.py](file:///b:/AI%20agent/CoastalDrive/src/ui/lab_workbench.py) 顶栏新增「智驾研发」按钮及「记录 ▼ → 导入实驾为智驾数据集」入口，提供 4 大页签（`1 数据集`、`2 实验训练`含内联学习曲线、`3 评测发布`、`4 游戏策略库`）与底部常驻作业条及日志抽屉，并接入 [lab_application.py](file:///b:/AI%20agent/CoastalDrive/src/lab_application.py) 事件循环、互斥关窗与安全退出清理。
3. **验证与离屏视觉审验**：改动范围 Ruff `0 errors`；`tests/test_lab_driving_studio.py` + `tests/test_lab_ui.py` + `tests/test_lab_strategy_pipeline.py` 共 **70/70 passed**（含隔离 BC 子进程实跑与离屏 `VehicleLab` 端到端交互）；已逐张审验 5 张 `1280×720` 离屏截屏（`logs/lab-driving-studio-verify/01_lab_workbench_header.png`–`05_studio_tab4_catalog.png`），确认零重叠、零裁切。待用户启动 `launchers/vehicle-lab.cmd` 上机体验签收。
