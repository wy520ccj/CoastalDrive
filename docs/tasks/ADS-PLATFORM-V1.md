# ADS-PLATFORM-V1：CoastalDrive 智能驾驶仿真与训练平台主干架构

日期：2026-12-04  
状态：代码实现、CUDA GPU 训练、SIL 基准评测与 UE5 Shipping 打包已验收（本地未提交，待用户上机实驾签收）

## 1. 目标与边界

围绕既有纯 C++20 120 Hz 权威物理内核（`native/fast_solver/fast_game_engine.cpp`）与 UE5 5.8 渲染前端，分四阶段（P1 至 P4）搭建具备高扩展性的工业/学术级智能驾驶仿真与训练平台主干：

1. **零污染分层隔离**：在 `.venv`（Python 3.14.2）配齐 RTX 4060 CUDA PyTorch (`2.11.0+cu128`)、Stable-Baselines3 (`2.9.2`) 与 SciPy (`1.18.1`)，而独立游戏 `SimBundle` 保持纯 C++20 + NumPy（`211.7 MB`，零 PyTorch/SB3 依赖）。
2. **唯一物理权威**：严格保持 `Controller -> Control -> Simulation (120 Hz) -> Snapshot -> Perception / AD Stack / RL / UE5` 单向数据流，全部求解器诊断（`solver_fail_count` / `solver_emergency_count`）显式透出，绝不静默掩盖。
3. **热插拔标准契约**：采用扁平清晰的 `ADAgent` / `TrajectoryPlanner` / `TrajectoryController` / `SensorModel` 协议，无 ECS、无事件总线、无 DI 容器堆叠。

## 2. 四阶段落地清单

### P1：C++20 物理世界原语、声明式场景与多模态感知层

1. **C++20 物理引擎原语（零 ABI 破坏）**：
   1. `native/fast_solver/fast_game_engine.hpp` / `fast_game_engine.cpp` / `fast_game_traffic.hpp` 与 `src/game_fast_backend.py` 新增 3 个 C 导出：`fast_game_set_obstacles`（最多 64 个静态 OBB 障碍物，2D SAT 刚体碰撞响应与 `push_impact(3, ...)`）、`fast_game_set_surface_zones`（最多 16 个空间区域，支持单轮对开路面附着查表 `current_wheel_material()`、施工区封道与限速，并联动 NPC 避让封闭车道）、`fast_game_set_actor_triggers`（最多 16 个确定性脚本触发器：急刹、加塞、故障车占道、匝道汇入）。
2. **高精地图语义与 10 个声明式智驾基准场景（`scenarios/ads/*.json`）**：
   1. 新增 `src/ads/types.py`、`src/ads/world_map.py`（`RoadSemantics`）、`src/ads/scenario.py`（`ScenarioSpec` 与 `ADSWorld`）。
   2. 落地 10 个标准化场景：`highway_cutin_dry`、`highway_cutin_wet`、`workzone_lane_drop`、`ramp_merge_dense`、`split_mu_emergency_avoid`、`signalized_stop_go`、`mountain_hairpin_wet`、`stalled_double_block`、`apa_parallel_park`、`procedural_highway_mix`。
3. **可插拔传感器与多模态感知层（`src/ads/perception.py`）**：
   1. 支持 `ideal` 真值与 `realistic` 统计感知（前车扇区遮挡剔除、高斯测距/测速噪声、50–150 ms 可配环形延迟队列、漏检概率）；
   2. 支持 72 线 2D LiDAR 射线距离向量（`shape=(72,)`）与 6 通道 64×64 自车中心鸟瞰栅格 BEV（`shape=(6, 64, 64)`：道路边界、动态车、静态障碍、车道中心、附着系数、目标引导）。

### P2：工业标准分层算法栈与多核 SIL 基准评测引擎

1. **热插拔规控模块**：
   1. `src/ads/stack.py`：`TrajectoryPlanner`、`TrajectoryController`、`ADAgent`、`ModularADAgent`、`DomainAdaptiveModularAgent` 与 `RuleBaselineAdapter`；
   2. `src/ads/planners/frenet_lattice.py`：Frenet 五次/四次多项式采样规划器（附着自适应弯道/下坡限速、红绿灯停止线刹停、动态 ST 时空防撞、静障提前换道与 Residual RL 残差偏置接口）；
   3. `src/ads/planners/hybrid_astar.py`：双向运动学 Hybrid A\* + 三阶段侧方自动泊车规划器（前进就位 + 倒挡 S 弧入库 + 库内回正，适配 CoastalDrive 真实单踏板倒挡与倒车调姿规则）；
   4. `src/ads/controllers/mpc.py`：纯 NumPy 双线性（Tustin）离散化有限时域 Riccati 横向动力学 MPC（无条件数值稳定）+ 坡度前馈纵向跟踪；
   5. `src/ads/controllers/pure_pursuit.py`：Pure-Pursuit 对照控制器。
2. **多核并行 SIL 评测与可视化报告**：
   1. `src/ads/evaluator.py` 与 `tools/ads/run_benchmark.py` 支持多核并行批测任意内置栈、SB3 `.zip` 模型与纯 NumPy `.npz` 模型，输出 `summary.json`、`leaderboard.md`、自包含 SVG 鸟瞰轨迹 `report.html` 与 120 Hz 试验台可载入 `LabRecord`。

### P3：通用多范式 Gymnasium 与 RTX 4060 CUDA / 纯 NumPy 双后端训练框架

1. **多范式 Gym 环境（`src/ads/gym_env.py`）**：`ADSUniversalGymEnv` 支持 3 种观测范式（`vector` 72 维 / `lidar` 88 维 / `bev` 6×64×64 字典）× 3 种动作范式（`direct` / `residual_frenet` / `high_level`），全部 9 种组合通过 Gymnasium 官方 `check_env`；配套 `LearnedPolicyADAgent` 直接回接入 SIL 评测与 UE5 回放。
2. **双后端训练与示范采集（`tools/ads/train_ads_rl.py` + `experiments/ads/*.json`）**：
   1. `--backend sb3`：支持 RTX 4060 CUDA 上运行 PPO / SAC / TD3，内置 `BEVCnnExtractor`（3 层 Conv2d + Ego MLP 融合），自动保存 `.zip` 并将 Vector/LiDAR PPO Actor 无损导出为零 PyTorch `policy_numpy.npz`；
   2. `--backend numpy`：纯 NumPy 多线程自然进化策略（ES）；
   3. `--collect-demos`：基于 `Frenet+MPC` 专家栈自动采集专家示范集供行为克隆预训练。

### P4：UE5 5.8 3D 规划轨迹带、障碍物渲染与可选离线相机采集

1. **UE5 C++ 渲染与采集钩子（`CareerBridgeGameMode.h/.cpp`）**：
   1. 新增 `ADTRAJ`（3D 贴地发光规划轨迹带：翡翠绿巡航 / 琥珀换道 / 珊瑚红紧急制动）、`ADOBS`（3D 锥桶/水马/停放车实体标）与 `ADPERC`（青色感知追踪框）UDP 协议解析与零每帧分配渲染池；
   2. 新增可选命令行 `-CaptureCameraDir=<dir> -CaptureFps=<fps>`，在默认关闭零开销的前提下通过 `USceneCaptureComponent2D` + `FImageUtils::PNGCompressImageArray` 导出 640×360 前视 RGB PNG 与逐帧 JSON 真值标注；
   3. `tools/ue5/ue5_game_host.py` 在开启 AI 脑内透视时同步下发 `ADTRAJ`，`tools/ads/replay_in_ue5.py` 支持将任意声明式场景与算法栈/训练模型实时推流进 UE5 5.8 渲染。

## 3. 三账本验证记录

### 账本 A：自动化测试、GPU 训练与 SIL 基准（全部通过）

1. **C++20 编译与基础回归**：`.venv\Scripts\python.exe native/fast_solver/build.py` 零错重编 3 个 DLL；`pytest tests/test_game_fast_backend.py -q` **30 passed**。
2. **Ruff 与全仓收集**：`ruff check src/ads tools/ads tests/test_ads_platform.py src/game_fast_backend.py tools/ue5/ue5_game_host.py` **All checks passed (0 错)**；`pytest --collect-only -q` **3,431 tests collected in 2.80s (0 错)**。
3. **端到端回归测试**：`pytest tests/test_ads_platform.py tests/test_ai_studio_expansion.py tests/test_ai_highway_env.py tests/test_game_fast_backend.py tests/test_ue5_game_host.py -q` **139 passed in 58.97s**（含新增 `tests/test_ads_platform.py` 14 项，覆盖 C++20 静障碰撞、对开路面横摆、10 场景、遮挡/延迟/LiDAR/BEV、Frenet+MPC 与 APA 泊车闭环、check_env、NumPy 与 SB3 导出闭环及 UE5 报文契约）。
4. **RTX 4060 CUDA 训练实证**：
   1. Vector + Residual-Frenet PPO（CUDA, `2048 steps`, `4 envs`）：`29.88 s`，`68.5 steps/s`，产出 `logs/ads-train/gpu-ppo-vector-smoke/ppo_vector_residual_frenet.zip` 与 `policy_numpy.npz`；
   2. BEV 6×64×64 CNN + Residual-Frenet PPO（CUDA, `512 steps`, `2 envs`）：`7.88 s`，`64.9 steps/s`，产出 `logs/ads-train/gpu-ppo-bev-cnn-smoke/ppo_bev_residual_frenet.zip`；
   3. 专家示范采集与纯 NumPy ES：`Collected 1018 expert transitions -> logs/ads-train/expert_demos_smoke.npz`；ES 6 代 `best_reward=27.85`，产出 `logs/ads-train/numpy-es-smoke/policy_numpy.npz`。
5. **SIL 多算法基准对比**：
   1. 全 10 场景理想感知 4 方对比（`logs/ads-bench/final-ideal-4way/leaderboard.md`）：`Frenet+HybridA*+PurePursuit` **70.0% (7/10, 73.2 分)**、`SB3-ppo_vector_residual_frenet` **70.0% (7/10, 71.7 分, 总碰撞最低仅 1 次)**、`RuleBaseline-48D` **60.0% (6/10, 70.1 分, 3 碰撞)**、`Frenet+HybridA*+MPC` **60.0% (6/10, 63.4 分, 含 APA 0 碰撞完赛)**；
   2. 4 场景真实噪声感知（遮挡 + 噪声 + 100 ms 延迟）+ 120 Hz `LabRecord` 导出（`logs/ads-bench/final-realistic-lab/leaderboard.md`）：`Frenet+HybridA*+MPC` **100.0% (4/4, 88.4 分, 0 碰撞, 0 求解器异常)**、`Frenet+HybridA*+PurePursuit` **100.0% (4/4, 86.5 分, 0 碰撞)**、`RuleBaseline-48D` **50.0% (2/4, 60.8 分, 2 碰撞)**。

### 账本 B：UE5 5.8 Shipping 打包与实景渲染验收

1. **Shipping 打包与 8 图隔离校验**：`tools/ue5/build_standalone_ue5_game.py --config Shipping` C++ 零错零警告通过，`SimBundle` 体积 `211.7 MB`（零 PyTorch 污染），**8/8 地图隔离校验全通（`0.173–0.284 ms/tick`，`emerg=0`）**。
2. **实景 3D 叠加与离线相机采集**：运行 `tools/ads/replay_in_ue5.py` 实测结果见下方补充记录与 `walkthrough.md`。

### 账本 C：人工体验签收

待用户上机执行 `tools/ads/replay_in_ue5.py --scenario workzone_lane_drop --agent frenet_mpc` 或双击 `launchers/game-ue5-standalone.cmd` 体验 3D 轨迹带可视化、SIL 报告与自定义训练实验并签收。
