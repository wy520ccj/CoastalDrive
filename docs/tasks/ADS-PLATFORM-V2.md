# ADS-PLATFORM-V2：CoastalDrive 智驾仿真平台二期工业级规控、18 场景与全范式 CUDA/视觉闭环

> 状态：自动化端到端验收通过，待用户人工体验签收（本地未提交，Stage 0 已将 V1/Lab/AI-Studio 既有 70 项成果拆分入 3 笔本地提交）  
> 日期：2026-12-04  
> 基线提交：`b1919209`（`feat(ads): land ADS-PLATFORM-V1 backbone with C++20 primitives, Frenet/MPC/APA, CUDA RL, and UE5 3D overlay`）  
> 完整图文验收记录：[walkthrough.md](file:///C:/Users/15120/.gemini/antigravity/brain/40781bad-3943-4267-9280-21f5e4a9bef6/walkthrough.md)

---

## 1. 目标与五阶段范围

1. **Stage 0（基线本地提交整理）**：将 V1 / 试验台修复 / AI 工坊累积的 70 项已验收改动按职责拆分为 3 笔纯本地提交（`2205afb9`、`7ade4843`、`b1919209`），不推送远端。
2. **Stage 1（工业级规控 PNC 升级与垂直 APA）**：新增 Kalman MOT 多目标追踪、交互式意图预测器、2D S-T 速度规划优化与 90° 垂直车位 Hybrid A* 自动泊车，将 11 场景 SIL 通过率拉升至理想感知 `>= 90%`、100 ms 真实遮挡噪声感知 `>= 85%`。
3. **Stage 2（C++20 横穿原语、18 场景与自动对抗挖坑器）**：在 C++20 `fast_game_engine` 零 ABI 破坏新增横穿动态目标（行人/骑行者/路口横穿车）与 2D SAT 刚体碰撞；将标准场景库从 10 场扩至 **18 场**；落地 `tools/ads/find_corner_cases.py` 自动化参数扰动对抗寻优器。
4. **Stage 3（RTX 4060 CUDA 多核深度训练 + UE5 640×360 纯视觉端到端闭环）**：
   1. 升级 `tools/ads/train_ads_rl.py` 支持 Windows `SubprocVecEnv` 多进程采样与留出 SIL 周期评估回调，在 RTX 4060 CUDA 上完成 49k Residual-Frenet PPO、24k Off-Policy SAC 与 24k `6x64x64` BEV-CNN PPO 三范式训练并保存最优检查点与实测学习曲线；
   2. 落地 `src/ads/vision_e2e.py`、`tools/ads/collect_ue5_vision_dataset.py` 与 `tools/ads/train_vision_e2e.py`，使用 UE5 5.8 Shipping `--no-overlay` 纯净物理视角采集 853 帧 640×360 RGB + 控制真值（防调试轨迹泄露），在 RTX 4060 训练 0.9M 参数残差视觉网络并接入 UE5 实时像素闭环实跑。
5. **Stage 4（UE5 5.8 `ADPRED`/`ADSHUD`、Shipping 重编与 18 场景 6 算法大比武）**：在 `CareerBridgeGameMode.h/.cpp` 与 `CoastalAtelierUI.cpp` 实装 3D 预测轨迹带 `ADPRED` 与顶部智驾遥测胶囊 `ADSHUD`，重编 UE5 5.8 Shipping 独立版并通过 8/8 隔离校验，完成 18 场景 × 6 算法双感知套件总评测。

---

## 2. 核心代码变更清单

| 模块 | 文件路径 | 核心职责 |
|---|---|---|
| Kalman MOT 追踪 | `src/ads/perception_tracker.py` | 4 状态 Frenet 恒速卡尔曼滤波、噪声抑制、横向速度估计与 10 步遮挡外推 |
| 交互式意图预测 | `src/ads/prediction.py` | 转向灯/横向速度加塞识别、前车急刹外推、横穿目标恒速冲突预测 |
| 2D S-T 速度规划 | `src/ads/planners/st_optimizer.py` | 障碍物 S-T 投影、礼让/抢行可行性判定与三阶平滑速度剖面 |
| Frenet + 垂直 APA | `src/ads/planners/frenet_lattice.py`, `src/ads/planners/hybrid_astar.py`, `src/ads/stack.py`, `src/ads/controllers/mpc.py` | 护栏回收恢复修正、接入 MOT/预测/S-T 优化、90° 垂直车位 Ackermann 四分之一圆弧倒车与换挡稳停 |
| C++20 横穿原语 | `native/fast_solver/fast_game_engine.hpp`, `fast_game_engine.cpp`, `src/game_fast_backend.py`, `src/ads/scenario.py` | 零 ABI 破坏新增 `GameCrossingActor`/`fast_game_set_crossing_actors`/`fast_game_get_crossing_actors` 与 2D SAT 碰撞 |
| 18 场景库与对抗挖坑 | `scenarios/ads/*.json`（新增 8 场共 18 场）, `tools/ads/find_corner_cases.py` | 垂直 APA、遮挡鬼探头、无保护路口、车队连环急刹、暴雨对开弯道、双侧汇流、双车道慢车超车、传感延迟降级及自动对抗寻优 |
| 多核 CUDA RL 与视觉 E2E | `tools/ads/train_ads_rl.py`, `tools/ads/run_benchmark.py`, `experiments/ads/stage3_*.json`, `src/ads/vision_e2e.py`, `tools/ads/collect_ue5_vision_dataset.py`, `tools/ads/train_vision_e2e.py` | Windows `SubprocVecEnv`、留出 SIL 评估与最优保存、`--extra-sb3` 多模型对比、0.9M 前视视觉网络与零泄露采训管线 |
| UE5 5.8 前端与联调 | `ue5/Source/CoastalCareerUE/CareerBridgeGameMode.h`, `CareerBridgeGameMode.cpp`, `CoastalAtelierUI.cpp`, `tools/ads/replay_in_ue5.py` | `ADPRED` 3D 预测带、`ADSHUD` 顶部遥测胶囊、`--no-overlay` 零泄露采集与 `--vision-model` 实时像素闭环 |
| 二期端到端回归测试 | `tests/test_ads_v2_pnc_adv.py` | 9 项专项单测与闭环回归（MOT、预测、S-T、C++20 横穿、18 场景、APA/鬼探头闭环、挖坑器、视觉网络与 UDP 协议） |

---

## 3. 实测量化结果

### 3.1 Stage 1 11 场景 SIL 达标验收

1. **理想感知**（`logs/ads-bench/v2-stage1-ideal3`）：`Frenet+HybridA*+MPC` **90.9%（10/11，79.8 分，0 求解器应急）**、`PurePursuit` 72.7%（8/11）、`RuleBaseline-48D` 54.5%（6/11）。
2. **100 ms 真实遮挡噪声 + Kalman MOT**（`logs/ads-bench/v2-stage1-realistic3`）：`Frenet+HybridA*+MPC` **90.9%（10/11，80.7 分，0 求解器应急）**、`PurePursuit` 81.8%（9/11，76.8 分）、`RuleBaseline-48D` 54.5%（6/11）。侧方与 90° 垂直 APA 均 0 碰撞入库。

### 3.2 Stage 2 对抗寻优实证

运行 `.venv\Scripts\python.exe tools/ads/find_corner_cases.py --base-scenario highway_cutin_dry --agent frenet_mpc --budget 18 --output logs/ads-adversarial/stage2-cutin`：自动探索并发现 2 个真实碰撞高危边界场景（最高 `severity=221.8`，`min_ttc=0.30 s`，`mu=0.89`，横风 `-5.8 m/s`，传感延迟 `100 ms`），已自动导出为标准可复现 JSON 场景。

### 3.3 Stage 3 RTX 4060 CUDA 多范式训练与视觉端到端实证

| 训练任务 | 硬件与步数 | 耗时 / 吞吐 | 最优留出指标 | 产物路径 |
|---|---|---|---|---|
| Residual-Frenet PPO（8 进程 `SubprocVecEnv`） | RTX 4060 CUDA / 49,152 步 | `274.96 s` / `178.8 steps/s` | `best_eval_score = 86.3`（全 5 个评估点 0 碰撞） | `logs/ads-train/stage3-residual-ppo-49k/` |
| Off-Policy SAC（`SubprocVecEnv`） | RTX 4060 CUDA / 24,576 步 | `182.59 s` / `134.6 steps/s` | `best_eval_score = 90.0`（`100%` 通过、0 碰撞） | `logs/ads-train/stage3-residual-sac-24k/` |
| `6x64x64` BEV-CNN PPO（`SubprocVecEnv`） | RTX 4060 CUDA / 24,576 步 | `226.62 s` / `108.4 steps/s` | `best_eval_score = 78.1`（16k 峰值 0 碰撞） | `logs/ads-train/stage3-bev-cnn-ppo-24k/` |
| UE5 640×360 纯视觉端到端（零泄露 `--no-overlay`） | RTX 4060 CUDA / 853 原始帧（增强 1,452 帧）× 36 轮 | `55.33 s` | `best_val_loss = 0.00219`，`val_steer_mae ~ 0.022` | `logs/ads-train/stage3-vision-e2e/` |

### 3.4 Stage 4 全 18 场景 × 6 算法双感知套件总榜单

1. **100 ms 真实遮挡噪声 + Kalman MOT 套件（`logs/ads-bench/v2-grand-18sc-realistic`）**：

| 排名 | 算法 | 18 场景通过率 | 综合分 | 总碰撞 | 均速 (km/h) | 横向 Jerk P95 | 推理耗时 (ms) | 求解器异常 |
|---:|---|---:|---:|---:|---:|---:|---:|---:|
| 1 | `SB3-PPO-49k`（RTX 4060 残差 PPO） | 72.2% (13/18) | **80.4** | **0** | 60.6 | 3.06 | 35.277 | 188 |
| 2 | `Frenet+HybridA*+MPC`（V2 工业规控） | **88.9% (16/18)** | 80.1 | 2 | 64.0 | 4.19 | 5.841 | 1 |
| 3 | `Frenet+HybridA*+PurePursuit` | 83.3% (15/18) | 78.5 | 2 | 65.4 | 2.13 | 5.505 | 4 |
| 4 | `SB3-SAC-24k`（RTX 4060 离线 SAC） | 77.8% (14/18) | 75.1 | 1 | 63.9 | 3.98 | 61.359 | 8 |
| 5 | `RuleBaseline-48D`（旧规则基线） | 61.1% (11/18) | 72.2 | 5 | 62.5 | 0.73 | 0.067 | 1 |
| 6 | `SB3-BEV-CNN-24k`（6×64×64 BEV CNN） | 61.1% (11/18) | 65.3 | 4 | 62.4 | 5.02 | 98.657 | 12 |

2. **理想真值感知套件（`logs/ads-bench/v2-grand-18sc-ideal`，启用 `torch.set_num_threads(1)` 后推理提速 2×）**：`SB3-PPO-49k` **84.2 分（72.2%，0 碰撞，solver=6）**、`Frenet+HybridA*+MPC` **79.4 分（88.9% 16/18，2 碰撞）**、`Frenet+HybridA*+PurePursuit` 77.6 分（77.8%）、`SB3-SAC-24k` 77.2 分（77.8%，仅 1 碰撞）、`RuleBaseline-48D` 72.2 分（61.1%，5 碰撞）、`SB3-BEV-CNN-24k` 67.0 分（66.7%，3 碰撞）。

---

## 4. 验证三账本（如实记账）

1. **短测与静态检查（PASS）**：
   1. C++20 3 个 DLL（`fast_kernel.dll`、`fast_engine.dll`、`fast_game_engine.dll`）零错零警告编译通过；
   2. `.venv\Scripts\ruff.exe check src/ads tools/ads tests/test_ads_platform.py tests/test_ads_v2_pnc_adv.py src/game_fast_backend.py tools/ue5/ue5_game_host.py`：**All checks passed! (0 errors)**；
   3. `.venv\Scripts\python.exe -m pytest --collect-only -q`：**3,440 tests collected in 6.46s**（0 报错）；
   4. `.venv\Scripts\python.exe -m pytest tests/test_ads_platform.py tests/test_ads_v2_pnc_adv.py tests/test_ai_studio_expansion.py tests/test_ai_highway_env.py tests/test_game_fast_backend.py tests/test_ue5_game_host.py -q`：**148 passed in 55.51s**；
   5. 独立包依赖检查：`ue5/SimBundle/python/Lib/site-packages` 中 `torch` / `stable_baselines3` / `gymnasium` 数量为 **0**。
2. **UE5 5.8 Shipping 编译打包、隔离校验与实景联调（PASS）**：
   1. `.venv\Scripts\python.exe tools/ue5/build_standalone_ue5_game.py --config Shipping`：`4m 2s` 0 错打包，`SimBundle` `211.7 MB`，**8/8 地图隔离校验全通（`0.158–0.287 ms/tick`，`emerg=0`）**；
   2. 纯视觉端到端实时像素闭环实跑（`ramp_merge_dense`，`--vision-model best_vision_e2e.pt`）：连续推理 **86 帧** 640×360 实景画面，无碰撞行驶 **355.8 m**（`105.6 km/h`，`col=0`），实景截屏落盘 `logs/ads-ue5-verify/ads_v2_vision_e2e_live.png` 并肉眼审验通过；
   3. 遮挡鬼探头 `ADPRED` + `ADSHUD` 实时联调（`ghost_pedestrian_occluded`，`--sensor realistic`）：完整显示顶部青色 `ADSHUD` 胶囊、珊瑚橙 `ADPRED` 横穿威胁预测带与金色 `ADTRAJ` 换道避障带（`col=0`），实景截屏落盘 `logs/ads-ue5-verify/ads_v2_ghost_pred_hud.png` 并肉眼审验通过。
3. **人工驾驶与主观体验（待用户签收）**：本轮尚未由用户亲自打开交互报告与 UE5 窗口复测，需用户体验后签收；所有二期改动安全保留在本地工作区，未推送远端。

---

## 5. 二期 AI/ADS 专项缺陷排查与至臻打磨（2026-12-05，本地未提交状态）

围绕新落地的 `src/ads/*`、`src/ai/*`、`tools/ads/*` 与 `tools/ue5/ue5_game_host.py` 执行端到端源码审计、逐帧轨迹诊断与定量复测，根治 16 项真实工程缺陷：

1. **规控 PNC、追踪与预测根因修复**：
   1. **5 状态齿条滞后增广 Riccati MPC + 连续折线投影**（`src/ads/controllers/mpc.py`）：修复原先以 11 m 前瞻点计算 `e_y/e_psi` 诱发的弯道假误差与 20 Hz 锯齿高频抖动，改用 `VehicleConfig` 真实侧偏刚度（`lateral_stiffness`/`rear_lateral_stiffness`）、轴荷分配（`front_weight_share`）与二阶转向齿条群延迟 `tau = 2 / steering_response` 构建 5 状态 Tustin 离散 Riccati MPC（带车速自适应权重、抗饱和横风积分、纵向抗饱和与滑行防微刹死区）；同步为 `PurePursuitTracker` 补齐真实齿条滞后补偿与转向率限幅；
   2. **横穿目标旋转包络与航向角畸变根治**（`src/ads/planners/frenet_lattice.py`、`src/ads/perception_tracker.py`、`src/ads/prediction.py`、`src/ads/planners/st_optimizer.py`）：修复 `_check_st_clearance` 将纵向制动余量误加到横穿行人横向轴（把停在 `-6.2 m` 路边的行人放大成 7 m 路障导致全部 RL 模型永久停滞）的致命缺陷；修复 `KalmanMOTTracker` 观测 `vd` 并移除 `max(1.5, vs)` 导致的横穿目标 27°–45° 航向畸变及闭环赛道 `delta_s` 折返；修复 `STSpeedOptimizer` 制动速度上界 `max/min` 反向逻辑与 `FrenetLatticePlanner` 曲率缓存符号/性能（单步耗时 `-40%`）及低附着主动规避积水带；修复 `HybridAStarPlanner` 末段提前锁死导致 `PurePursuit` 侧方泊车超时；
   3. **感知延迟对齐与矢量化 BEV**（`src/ads/perception.py`、`src/ads/evaluator.py`）：延迟队列返回帧改为在当前自车位姿下对齐高精地图先验并计算 LiDAR/BEV，同步矢量化 `compute_bev_grid` 并修正横穿目标 TTC 计算。
2. **强化学习、无损导出、视觉 E2E 与 AI 工坊修复**：
   1. **补齐 `LearnedPolicyADAgent` 与 `ADSUniversalGymEnv` 契约**（`src/ads/gym_env.py`）：接入 `KalmanMOTTracker`、`HybridAStarPlanner` 泊车域自动切换与 `high_level` 动作执行，并在训练奖励中加入底层求解器异常惩罚；
   2. **SB3 PPO/SAC 逐位无损纯 NumPy 导出与推理提速 10–17×**（`tools/ads/train_ads_rl.py`、`tools/ads/run_benchmark.py`、`src/ads/evaluator.py`）：修复原先 `NumpyMLPModel` 对 PPO 线性输出头多加一层 `tanh` 的失真（新增 `squash_output` 与 `hidden_act`），实现 PPO（`max_abs_diff = 1.86e-09`）与 SAC（`5.96e-08`）逐位无损 NumPy 推理，评测中按算法按需开启 LiDAR/BEV；修复 BC 预训练与动作空间不匹配；
   3. **视觉 E2E 时序防泄露与 UE5 回放修复**（`tools/ads/train_vision_e2e.py`、`tools/ads/replay_in_ue5.py`）：将随机帧切分升级为按场景末尾 15% 连续时间块留出验证（零相邻帧泄露，实测 honest `best_val_loss = 0.02115`），修复回放握手前 2 s 控制器积分风 up 并补齐 `--no-overlay` 下的横穿实体渲染；
   4. **AI 训练工坊 4 项精度与交互修复**：修复 `src/ai/lab_bridge.py` 对角度制 `raw.sideslip` 重复 `math.degrees` 放大 57.3× 的指标 bug、修复 `src/ai/observation.py` 坡道上 `_raw` 与 `Snapshot` 坡度特征单位失配、修复 `src/ai/game_training.py` 切换/克隆车手后无法试跑的问题，升级 `tools/ue5/ue5_game_host.py` AI 脑内透视 `ADTRAJ` 3D 轨迹带以跟随真实目标车道与变道/制动配色。
3. **打磨后 18 场景 × 6 算法最终总榜（`logs/ads-bench/v2-final-18sc-realistic` / `v2-final-18sc-ideal`）**：
   1. **100 ms 真实噪声遮挡 + MOT 套件**：5 大现代智驾算法实现 **0/90 回合零碰撞**，`Frenet+HybridA*+MPC` 以 **100.0%（18/18）、89.2 分（+9.1）、0 碰撞、横向 Jerk 1.86（-56%）、3.53 ms/步、solver=1（0 应急）** 跃居总榜第一；`SB3-PPO-49k` 升至 **94.4%（17/18）、89.1 分、0 碰撞、Jerk 1.67、3.51 ms/步（提速 10.1×）、solver 由 188 降至 2（-99%）**；`Frenet+HybridA*+PurePursuit` **100.0%（18/18）、88.2 分、0 碰撞**；`SB3-SAC-24k` **94.4%（17/18）、87.9 分、0 碰撞、3.50 ms/步（提速 17.6×）**；`SB3-BEV-CNN-24k` 飙升至 **100.0%（18/18）、87.3 分（+22.0）、0 碰撞、Jerk 1.72（-66%）**；
   2. **理想真值感知套件**：`Frenet+HybridA*+MPC` **100.0%（18/18）、89.9 分、0 碰撞、Jerk 1.88**，`SB3-SAC-24k` **100.0%（18/18）、89.3 分、0 碰撞**，`Frenet+HybridA*+PurePursuit` **100.0%（18/18）、88.4 分、0 碰撞**；
   3. **回归与独立包验证**：Ruff **0 错**、全仓 `pytest --collect-only` **3,444 项零错**、6 套核心回归 **152 passed in 56.40s**（新增 4 项专项回归测试）；`build_standalone_ue5_game.py --config Shipping --embed-only` 刷新并热植入 `SimBundle`（`211.7 MB`，零 PyTorch，**8/8 地图隔离校验全通 `0.104–0.201 ms/tick`，`emerg=0`**）。


## 6. AI 训练工坊 21 项缺陷排查与修复（2026-12-05，本地未提交状态）

基于 `b1919209` 及当前未提交工作区，由主控与本机 Codex（`gpt-6.2-sol` / `high`）联合完成只读深度审计（Codex 定位 18 项 + 主控补充 3 项，共 21 项）并合入全部修复与回归测试，涵盖名册逐条恢复与存档容错、权重与索引原子提交、跨图/早停试跑快照恢复、DAgger 退步拒收、盲测中途取消与未见湿滑弯道种子隔离、PPO 首轮 critic 预热重算与探索脉冲保持、ES 同分平均秩、示范步前采样与倒车过滤、试跑车流透传与环岛幽灵计时、重开/有限赛段回绕保持试跑与湿地物理、UDP `STATE` 裁剪与失败重试、X-Ray 奖励对齐、异步试验台导出以及 UE5 表单偏好即时同步与切车手回填；合入后主控补齐 `clone_driver` 快照清理、`reference` 后端保护与时长偏好校验。

1. **静态检查与回归（PASS）**：
   1. `.venv/Scripts/ruff.exe check src/ai tools/ue5/ue5_game_host.py tests/test_ai_studio_expansion.py tests/test_ai_highway_env.py tests/test_ue5_game_host.py`：`All checks passed!`（0 错）；
   2. `.venv/Scripts/python.exe -m pytest --collect-only -q`：**3,467 tests collected in 1.80s**（0 报错）；
   3. `.venv/Scripts/python.exe -m pytest tests/test_ai_studio_expansion.py tests/test_ai_highway_env.py tests/test_ue5_game_host.py tests/test_game_fast_backend.py -q`：**149 passed in 30.17s**；
   4. 海岸一号 5 项新盲测均正常出分（干地高速 91.0、湿滑高速 90.8、湿滑沿海 3.8、湿滑山脊 0.0、突发险情 91.8，综合 55.5 分铜牌）。
2. **UE5 5.8 Shipping 独立版编译打包与隔离校验（PASS）**：
   1. `.venv/Scripts/python.exe tools/ue5/build_standalone_ue5_game.py --config Shipping`：`2m 10s` 0 错打包（`CoastalCareerUEEditor` + `CoastalCareerUE-Win64-Shipping.exe`）；
   2. `SimBundle`（`211.8 MB`）清洁环境 **8/8 地图隔离校验全通（`0.104–0.215 ms/tick`，`emerg=0`）** 与 UDP 宿主握手通过。
3. **人工实机体验（待签收）**：实际 UE5 窗口跨图试跑、表单回填与手操体验待用户运行 `launchers/game-ue5-standalone.cmd` 上机签收。

## 7. AI 工坊存档与纠偏实机反馈修复（2026-12-05，本地未提交状态）

1. **每位车手独立存档与零清空续训**：按车手原子保存训练档案（`roster/<driver_id>.state.json`）与试跑快照，自动迁移旧全局 `studio_state.json`；切换与克隆车手完整保留历史，同场景同路面续训追加曲线与累计步数，早停同样结算已跑步数；新车手自动编号，名册满时拒绝静默覆盖并给出提示。
2. **抗遗忘锚定自回放 DAgger 与可见反馈**：示教样本向后兼容记录场景标签与时间戳，选样自动跳过旧版无标签全零空转帧并保留原始文件；安全自回放与人类纠偏样本同批做权重 L2 锚定 3 档信赖域择优，纠偏与盲测结果直显工坊底部横幅与右上角 Toast。
3. **采样去噪与退出保底落盘**：控制超时断连不再误启 DAgger 采样，救车接管过滤无输入与倒车帧；关闭宿主前自动提交未落盘示教缓冲，UE5 退场等待后台超时由 `400 ms` 放宽至 `2500 ms`，车手名册条目同步展示代数、最佳里程与累计步数。
4. **实测验证（PASS）**：
   1. `.venv/Scripts/ruff.exe check src/ai tools/ue5/ue5_game_host.py tests/test_ai_studio_expansion.py tests/test_ai_highway_env.py tests/test_ue5_game_host.py`：`All checks passed!`；
   2. `.venv/Scripts/python.exe -m pytest --collect-only -q`：**3,477 tests collected in 1.59s**；
   3. `.venv/Scripts/python.exe -m pytest tests/test_ai_studio_expansion.py tests/test_ai_highway_env.py tests/test_ue5_game_host.py tests/test_game_fast_backend.py -q`：**159 passed in 31.67s**；
   4. 用户真实存档只读副本端到端复测（未改动原始文件）：读取全部 1,789 帧，往返切车手 18 点曲线零丢失；`drv-cbd313c6` 纠偏 `684.1→735.2 m`（事故 `1→0`，MSE `0.146→0.135`，升至 `Gen 3` 并输出横幅/Toast，重载后完整保留）；`drv-4a209795` 纠偏 `407.3→444.9 m`（MSE `0.147→0.129`）；
   5. `.venv/Scripts/python.exe tools/ue5/build_standalone_ue5_game.py --config Shipping`：`2m 5s` 0 错打包完成，`SimBundle`（`211.8 MB`）**8/8 地图隔离校验全通（`0.108–0.219 ms/tick`，`emerg=0`）**。待用户运行 `launchers/game-ue5-standalone.cmd` 上机签收。

## 8. AI 训练工坊深度全栈打磨与实机截屏验收（2026-12-05，本地未提交状态）

1. **训练与评测核心缺陷根治**：
   1. `src/ai/game_training.py`：`continue` / `pretrained` 模式开启 `BC 预热`（`use_demos=True`）升级为安全自回放 + 权重 L2 锚定 + 非退步门禁，根治原 8 轮无锚点 BC 破坏已有权重及污染 `best_params` 问题；课程晋级时同步重置探索幅度并衰减旧阶段动量；`_eval_one_seed` 与 `src/ai/roster.py:_eval_license_item` 改为计量驾驶期求解器增量，消除 `ridge-club` 湿滑坡道出生 `settle_on_road` 误扣驾照盲测 30 分（不隐藏底层 `SolverDiagnostics`）。
   2. `src/ai/roster.py`：`DemoBufferStore.usable_counts_by_scenario()` 与 `clear(scenario_id=...)` 支持按赛道精确统计有效帧与定向清空；`DriverRoster._load()` 自动按时间顺序为旧档重名车手消歧编号（`#2/#3/#4`）。
2. **宿主试跑与示教闭环打磨（`tools/ue5/ue5_game_host.py`）**：
   1. 接管救车瞬间立即发送 `ADTRAJ 0 0|\n` 清除 3D 预测轨迹带，杜绝滞留路面；
   2. 6 秒救车结束且 0 有效帧时仍置 `_state_dirty = True` 并弹提示，杜绝 HUD 胶囊卡死；
   3. 救车期间按 `T` 交还 AI 保留「已保存 N 帧救车样本」Toast，不再被通用提示覆盖；
   4. 人工示范录制期间按 `T` 拦截开启 AI，防止把 AI 操作误录为人类示范；
   5. `baseline_model` 与当前 `model` 权重一致时自动退回规则基线幽灵并在 Toast 明示对比对象，避免幽灵车与自车重合。
3. **UE5 前端可视化与实机截屏精修（`CareerBridgeGameMode.h/.cpp`、`CoastalAtelierUI.cpp`）**：
   1. 透传并展示 `scenario_records`、`history_scenario_id/surface_id`、`scenario_demo_counts` 与 5 项盲测明细；同步「学习示范」按钮计数/禁用态、拆分「清本图样本 / 清空全部」、补齐名册维度/紧凑步数与悬浮档案卡、补全均速 `km/h` 坐标轴与曲线左右内边距、闲时状态条去掉 `0 步/秒`、常驻教练建议与操作回执智能切换、修正试跑/示范/暂停页/接管胶囊标签并在隐藏 X-Ray 时避免显示过期帧数；
   2. 通过实机 `1600×900` Shipping 截屏发现并根治右栏成绩摘要与五维雷达 `0.50/0.50` 紧贴裁切问题（调整为 `0.55/0.45` + 紧凑排版 + 裁剪保护），二次实机截屏肉眼确认零重叠零裁切。
4. **全链路验证结果（PASS）**：
   1. Ruff **0 错**；全仓 `pytest --collect-only` **3,482 tests collected in 1.30s**；4 套核心回归 **164 passed in 42.20s**；
   2. 6 赛道端到端实跑（`expressway-amber`/`morning`/`coast-club`/`ridge-club`/`coastal-loop`/`adversarial-amber`，6/6 `drive_emerg=0`）、5 项盲测驾照（`solver_issues=0`）、120 Hz 试验台对比导出及用户真实存档只读副本全链路复验（自动消歧 + 往返切车手 + DAgger `684.1→735.2 m` + `BC 预热`续训 `48,516` 步零退步）全通；
   3. `.venv/Scripts/python.exe tools/ue5/build_standalone_ue5_game.py --config Shipping`：**BUILD SUCCESSFUL（`2m 11s`）**，`SimBundle`（`211.8 MB`）**8/8 地图隔离校验全通（`0.110–0.205 ms/tick`，`emerg=0`）**，实机 `1600×900` 截屏验收通过。待用户运行 `launchers/game-ue5-standalone.cmd` 上机体验签收。

## 9. AI 训练玩法持续打磨与 Codex 双轮交叉审计收口（2026-12-05，本地未提交状态）

联合本机 Codex（`gpt-6.2-sol` / `high`）执行首轮深度只读审计（定位 6 项 P0 根因与 6 项 P1 玩法打磨机会）与次轮全量 Diff 独立代码审查（含 MSVC `/Zs` 双翻译单元语法校验与 6 项 P1 + 3 项 P2 边界收口），全链路打磨游戏内 AI 训练玩法的公平性、可玩性与视觉反馈：

1. **6 项核心完整性与公平性缺陷根治（P0-1 至 P0-6）**：
   1. **策略/曲线/试跑/晋级单一权重来源**（`src/ai/game_training.py`、`src/ai/roster.py`）：BC 预热突破基线立即提交检查点并同步发布；跨宽度续训独立维护目标宽度训练最优、回锚与课程晋级权重；缺失权重显式抛出 `FileNotFoundError` 拒绝静默回退至出厂权重；
   2. **工况严格隔离与按秩择优**（`src/ai/game_training.py`）：`same_history` 与 `best_m` 恢复绑定 `(scenario_id, surface_id, traffic, vehicle/assist context_tag)`，切换 0→18 车或换车/辅助不再拼接旧曲线或误显旧工况最佳；`_best_metrics()` 改按 `_rank()` 排序使零碰撞策略正确胜过碰撞长里程旧策略；跨赛道 DAgger 纠偏重置曲线避免双赛道折线混画；
   3. **训练/试跑/幽灵 540 m 车流与环岛跨圈对账**（`src/session.py`、`src/ai/xray.py`、`tools/ue5/ue5_game_host.py`）：`Session.start()` 新增 `traffic_span` 参数并在 AI 试跑/示范强制使用 `540.0 m`，消除自由驾驶车流密度污染；环岛试跑改用 `road.delta()` 逐拍累计真实里程；幽灵提前碰撞时记录精确 `ended_s`、`ended_reason` 与里程曲线，消除幽灵长时停驻占位；
   4. **DAgger 按车手/路面隔离与逐种子安全非退步**（`src/ai/roster.py`、`src/ai/game_training.py`、`tools/ue5/ue5_game_host.py`）：`DemoBufferStore` 兼容扩展 `surface_ids`/`driver_ids`，救车样本默认隔离到原车手与原路面（新建车手 `driver_id=""` 不读取其他车手专属救车样本），共享 BC 示范同场景同路面复用；DAgger 与 BC 预热新增逐验证种子安全非退步校验 `_no_safety_regression()`；救车期区分主动松油滑行（1.2 s 内手操且车速 `> 3 m/s`）与断连空转；
   5. **驾照盲测安全门槛与未见考场隔离**（`src/ai/roster.py`、`src/ai/scenarios.py`、`src/ai/game_training.py`）：金牌/传奇驾照强制要求关键科目达标、零碰撞与零求解器异常并输出 `tier_note` 与 `weakest_item`，旧档重启自动按新门槛复核；6 赛道验证种子全部移出 `0..99` 训练采样区间；固定赛道盲测注入独立侧风/附着组合；
   6. **写盘容错待重试队列与取消清理**（`tools/ue5/ue5_game_host.py`、`src/ai/roster.py`、`src/ai/lab_bridge.py`）：示教写盘 `OSError` 时样本移入独立 `_pending_demo_commits` 待重试队列（不崩溃宿主且不被下次接管清空），旧名册重名迁移写盘失败保留内存状态延后落盘，试验台对比导出支持 `should_stop` 实时取消并零残留。
2. **玩法循环、车手对决 PK 与实机 HUD 升级（P1 + UE5 C++）**：
   1. **30 秒高响应节奏与持久化课程**：短时训练（30s）自动匹配响应式批次/种群预算，续训开启课程自动承接当前科目阶段，PPO 跨科目晋级通过 `reset_critic_warmup()` 重新校准价值网络；提升「高速穿插」净超车权重使其养出可辨认风格；
   2. **训练过程可视诊断与一键补练弱项**（`src/ai/game_training.py`、`CareerBridgeGameMode.h/.cpp`、`CoastalAtelierUI.cpp`）：新增实时阶段标签 `phase_label`、曲线入选/拒绝点分层着色 `point_accepted`、最近失误路桩热点 `last_failure_spot`，并在五维雷达旁新增一键「补练」按钮直达驾照最低分弱项赛道与工况；
   3. **名册车手 3 种子 PK 对决与可选 3D 对比幽灵**：新增 `run_driver_pk`、`start_driver_pk`、`set_ghost_opponent` 与 `rename_driver`，名册页新增「战规则」与各车手行「PK / 对手」按钮，一键 3 种子同场 PK 并将对手设为上路试跑 3D 对比幽灵；车手长名支持 `Ellipsis` 单行省略防挤压；
   4. **真实运动学 3D 神经轨迹带与 20 Hz 幽灵差值胶囊**：升级神经网络 `ADTRAJ` 为基于实时 `(steer, accel)` 与车速/轴距的自行车运动学短时积分 3D 路径带；X-Ray 绑定 `AIController` 同决策帧观测与动作并新增 `1.5 s` 帧龄过期保护；新增 `AIGHOST` 20 Hz 实时差值包，在试跑左上胶囊直显领先/落后米数与对手碰撞状态，关闭 X-Ray 时仍节流刷新示范采集帧数。
3. **验证三账本（PASS）**：
   1. **静态检查与回归（PASS）**：Ruff 全部改动文件 **0 错**；全仓 `pytest --collect-only` **3,489 tests collected in 2.04s**；4 套核心回归（含新增 7 项 P0/P1 专项回归）**171 passed in 60.34s**；
   2. **实训基准与协议验证（PASS）**：30 秒实训实测 ES 沿海 S 弯从零 `30.1 s` 产出 **21 轮更新 / 41,831 步（`164.8 → 207.0 m`，定位 `199m 处碰撞`）**、PPO 暮金高速 6 车从零 `30.0 s` 产出 **23 轮更新 / 47,789 步（`140.6 → 401.1 m`）**；海岸一号新驾照考评 `56.2 分 铜牌 (3/5, solver=0)` 并准确标出弱项 `湿滑侧风沿海 S 弯 (3.7 分)`；3 种子湿滑高速 PK 海岸一号 `721.8 m` vs 规则 `728.8 m`（零碰撞零异常）；实驾回环 `AIXRAY`/`AIGHOST`/`ADTRAJ`/`GHOST` 36/36 包全通；
   3. **UE5 5.8 Shipping 编译打包与三页签 1600×900 实机截屏审验（PASS）**：`.venv/Scripts/python.exe tools/ue5/build_standalone_ue5_game.py --config Shipping` **BUILD SUCCESSFUL（`1m 59s`）**，`SimBundle`（`211.9 MB`，零 PyTorch）**8/8 地图隔离校验全通（`0.100–0.198 ms/tick`，`emerg=0`）**；隔离存档副本实机 `1600×900` 全三页签截屏落盘 `logs/ai-studio-polish-v3/AtelierUI-AiTraining-polish_v3.png`（赛道页）、`AtelierUI-AiTraining-tab1_style_v5.png`（性格页）、`AtelierUI-AiTraining-tab2_roster_v4.png`（进阶/车手名册页）逐张肉眼审验确认零重叠零裁切。待用户运行 `launchers/game-ue5-standalone.cmd` 上机体验签收。
4. **用户实机反馈追查与 UI/计时根因收口（2026-12-05 同日追加）**：
   1. **根治「进阶」页车手名册一直为空与偏好同步失灵**（`ue5/Source/CoastalCareerUE/CoastalAtelierUI.cpp`）：定位到 AI 训练工坊的状态回填（`bAiPrefsHydrated` / `CachedSyncedDriverId`）、偏好同步（`PushAiStudioPrefsToHost()`）与 `AiRosterBox` 名册行构建块误留在 `RebuildSettingsRows()` 内（仅打开设置页切分类时执行）；现独立拆出 `RebuildAiStudioWidgets()` 挂入 `RebuildDynamicWidgets()` 随每次 `StateRevision` 实时刷新；
   2. **补齐界面可见入口与布局修复**（`CoastalAtelierUI.cpp`、`CareerBridgeGameMode.h/.cpp`）：「进阶」页名册区补齐内联「改名」输入框（`SEditableTextBox` + 保存/取消）与「试跑幽灵：… / 切回自动」状态条；「性格」页奖励权重数值框宽度由 `44px` 放宽至 `56px` 消除 `1.00x` 右端裁切；新增 `-UiShotTab=` 参数支持自动化直拍 3 个页签；
   3. **修复辅助任务覆盖原训练计时**（`src/ai/game_training.py`、`tests/test_ai_studio_expansion.py`）：点击「学习示范 / PK / 驾照考评 / 对比报告」前保存原训练已用时长 `_saved_train_elapsed`，辅助任务结束自动还原，消除点击 `学习(800)` 后主标题计时被覆盖为 `训练结束 00:02 / 01:00` 的问题；新增回归断言并通过 `tests/test_ai_studio_expansion.py` 40/40（`14.65s`）。
