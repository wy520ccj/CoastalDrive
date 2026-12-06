# AI-FUN-REWORK-2026：AI 训练玩法重构与可见成长体系

> 状态：全部四阶段代码落地、自动化回归全通、UE5 5.8 Shipping 独立版打包与两轮 `1600×900` 实机截屏审验通过，待用户运行 `launchers/game-ue5-standalone.cmd` 上机体验签收（本地未提交）  
> 日期：2026-12-06  
> 基线提交：`b1919209`（叠加本地未提交工作区，未覆盖或重置任何已有成果）

---

## 1. 目标与核心交付

针对既有「AI 训练工坊」偏向后台黑盒读条、折线图调参与工程师术语、训练前后肉眼差异不明显及缺乏终局舞台的痛点，在**完整保留** PPO/ES/BC/DAgger/驾照考评/120 Hz 试验台导出底座的基础上，完成四阶段游戏化重构：

1. **Phase 1：3D 同屏群车演化训练场（Live Evolution Arena）**
   1. 新增 `src/ai/live_evolution.py`（`LiveEvolutionSession`），基于纯 C++20 `CoastalHighwayEnv` 多线程并行同步推进 12 辆候选 AI 车（120 Hz 权威物理，零关闭碰撞、显式暴露 `solver_issues`）与 1 辆上代冠军银色参考车，支持 `1x / 2x / 4x` 实时倍速与暂停。
   2. 采用输出层扇入缩放扰动与分层 RMS 归一化精英锚定 ES 更新，确保短世代内连续爬坡突破，实时维护历史最远推进 3D 光门与课题终点龙门。
   3. 扩展 `tools/ue5/ue5_game_host.py`、`ue5/Source/CoastalCareerUE/CareerBridgeGameMode.h/.cpp` 与 `CoastalAtelierUI.cpp`，实装 `AIFLEET` 16 槽渲染池（耀金领跑、电光青探索、珊瑚红淘汰、银白上代参考）、`AIMARK` 3D 发光光门、高广航拍观战机位与顶部/底部精简战报控制条。

2. **Phase 2：6 大短平快闯关技能课题、立竿见影的驾驶风格与去工程师化学院首页**
   1. 在 `src/ai/scenarios.py` 新增 6 阶 10~25 秒明确定级课题（`ch_first_curve`、`ch_coast_apex`、`ch_traffic_weave`、`ch_rain_hazard`、`ch_ridge_hairpin`、`ch_loop_duel`）与统一裁决函数 `evaluate_challenge_outcome()`。
   2. 在 `src/ai/policy_runtime.py` 新增 `modulate_driving_action()`，将 4 大驾驶性格（均衡/稳健/刷圈/穿插）显式映射为曲率限速、油门倾向、车道居中与主动寻缝超车意图，第一圈即可肉眼分辨风格差异。
   3. 在 `src/ai/roster.py` 扩展 `DriverRecord` 持久化字段（`challenge_cleared`、`style_tags`、`gp_races`、`gp_wins`、`gp_podiums`，无损兼容旧档）并新增 `derive_driving_tags()` 自动提炼驾驶指纹标签。
   4. 在 `CoastalAtelierUI.cpp` 重构「AI 车手学院」玩家优先首页（车手指纹卡 + 4 大性格 + 6 大闯关卡片网格 + 竞技舞台卡），并将全部原专业超参、4 指标曲线、驾照与试验台导出收拢至右上角一键切换的「实验室参数」视图。

3. **Phase 3：赛道内零切图实时带教与 B-Spec 教练指令**
   1. 在 `src/ai/game_training.py` 新增 `quick_inplace_dagger_fit()`（L2 锚定轻量在线 DAgger，1 秒内原地拟合吸收并自动记账升级世代）。
   2. 在 `tools/ue5/ue5_game_host.py` 与 UE5 前端实装 `[1~4]` 现场 B-Spec 教练指令（稳健保胎/正常节奏/全力提速/伺机超车）、`[G]/[B]` 即时夸奖/纠错环形缓冲、`[F]` 原地亲自示范（路面实时绘制发光青色参考走线 `ADREF`）与 `[Space]` 原地学会并立即交还 AI 复现。

4. **Phase 4：6 车 AI 锦标赛（电子斗蛐蛐）与 1v1 实体宿敌对决**
   1. 新增 `src/ai/grand_prix.py`（`GrandPrixSession`、`RivalDueller`、`inject_rivals_into_obs`），支持 2~6 车同场并行真实物理竞速（自动补齐规则大师与风格对手至 6 车、3 车道错位发车格、互相感知邻车槽位注入实现真实攻防超车、`[Tab]` 导播切机位、右上 F1 实时排名榜 `AIRACE` 与完赛战绩落盘）以及玩家亲自迎战自训 AI 的 1v1 实体宿敌模式。

---

## 2. 变更文件清单

| 模块 | 文件路径 | 核心变更 |
| :--- | :--- | :--- |
| 课题与风格定义 | `src/ai/scenarios.py` | 6 大闯关课题 `AI_CHALLENGES`、统一通关裁决、`StyleBehaviorSpec` 与 B-Spec 指令表 |
| 风格调制与控制器 | `src/ai/policy_runtime.py` | `modulate_driving_action()` 与 `AIController` 风格/实时指令偏置与中文意图输出 |
| 名册与驾驶指纹 | `src/ai/roster.py` | `DriverRecord` 扩展课题/指纹/锦标赛战绩字段（向后兼容）与 `derive_driving_tags()` |
| 3D 群车演化引擎 | `src/ai/live_evolution.py` | 12+1 车并行实时演化、扇入缩放精英锚定 ES、`fleet_entries()`、`gate_markers()`、`hud_state()` |
| AI 锦标赛与 1v1 | `src/ai/grand_prix.py` | 2~6 车 `GrandPrixSession`、相互感知注入、自动导播与 `RivalDueller` |
| 训练会话扩展 | `src/ai/game_training.py` | `commit_live_evolution_result()`、`quick_inplace_dagger_fit()`、`record_gp_standings()` 与 `view()` 课题/战绩透传 |
| UE5 后台宿主 | `tools/ue5/ue5_game_host.py` | 全 4 阶段命令、动作标志 `10~18`、`AIFLEET/AIMARK/AIEVO/AIRACE/AICOACH/ADREF` 协议与退出清理 |
| UE5 C++ 前端 | `ue5/Source/CoastalCareerUE/CareerBridgeGameMode.h`, `CareerBridgeGameMode.cpp`, `CoastalAtelierUI.cpp` | 16 槽车队渲染池、3D 光门与青色参考线、航拍观战相机、AI 车手学院默认界面、实验室参数抽屉与 3 套新 HUD |
| 自动化回归 | `tests/test_ai_fun_rework.py` | 6 项端到端回归（6 关裁决、风格分歧、旧档兼容、群车演化与原地 DAgger、锦标赛与 1v1、UDP 全回环） |

---

## 3. 验证三账本（如实记账）

1. **短测、静态检查与回环回归（PASS）**
   1. `.venv/Scripts/ruff.exe check src/ai tools/ue5/ue5_game_host.py tests/test_ai_fun_rework.py`：**All checks passed!（0 错）**。
   2. `.venv/Scripts/python.exe -m pytest --collect-only -q`：**3,505 tests collected（0 报错）**。
   3. `.venv/Scripts/python.exe -m pytest tests/test_ai_fun_rework.py tests/test_ai_studio_expansion.py tests/test_ai_highway_env.py tests/test_ue5_game_host.py tests/test_game_fast_backend.py -q`：**178 passed**（含新增 `test_ai_fun_rework.py` 6/6）。
   4. `ue5/SimBundle/python/Lib/site-packages` 独立包零污染检查：`torch` / `stable_baselines3` / `gymnasium` 数量为 **0**。

2. **UE5 5.8 Shipping 独立版编链、隔离校验与三轮 `1600×900` 实机截屏审验（PASS）**
   1. `.venv/Scripts/python.exe tools/ue5/build_standalone_ue5_game.py --config Shipping`：**0 错 0 警告编译打包成功**；9/9 地图独立无头物理隔离校验全通（`0.121–0.255 ms/tick`，`emerg=0`）。
   2. 首轮截屏定位并修复 4 项细节：左卡长车手名省略防裁切、群车演化首代实时推进读数与高广航拍取景、观战态自动隐藏手动键帽与小地图防重叠、锦标赛 3 车道错位发车格及开放 `规则大师` 变道超车权。
   3. 第三轮前端视觉大幅升级（Coastal Atelier 全幅摄影视觉系统）：将 `BuildAiTrainingScreen` 与 3D 赛道 HUD 从暗盒文字堆砌全面升级为半透明 3D 实车展台底衬、`MakeSubPageTopBar` + `MakeBottomFooter` 统一栏、6 张满幅 1280×720 实景摄影闯关卡片（`SScaleBox::ScaleToFill` 无拉伸满裁）、右栏电影级主视觉大图 + 3 列大字数值 KPI + 6 格视觉通关进度条、4 枚图标化驾驶性格块、2 张图文缩略图竞技舞台卡，以及 3D 赛道内 F1 涂装色条榜单、进度条战报条与原生 `MakeKeycap` 键帽栏；同时修复了实时带教页左上救车状态胶囊与遥测卡重叠及右侧 AI 透视面板展宽。
   4. 终轮 `1600×900` 实机截屏落盘 `logs/ai-fun-rework/` 并逐张肉眼审验通过：`AtelierUI-AiTraining-academy_v3.png`、`AtelierUI-AiTraining-lab_v3.png`、`CareerUE-live_evo_v3-live.png`、`CareerUE-grand_prix_v3-live.png`、`CareerUE-live_coach_v4-live.png`。

3. **人工体验签收（待用户实测）**
   1. 请运行 `launchers/game-ue5-standalone.cmd`，进入「AI 车手学院」实测新版全幅摄影学院界面、3D 群车演化、6 关课题、赛道实时带教与 6 车 AI 锦标赛并反馈主观手感与视觉体验。

---

## 4. AI 训练模式性能优化与卡顿根治（2026-12-06）

针对实测中 AI 训练模式的后台采样 GIL 瓶颈、环境重复落车重置卡顿、3D 群车演化/锦标赛 20 Hz 跳帧与换代冻结、以及领跑易主槽位错位问题，完成全链路零物理妥协优化：

1. **C++20 物理核批量步进、原生 48 维观测与稳态重置缓存（零 ABI 破坏）**：
   1. 在 `native/fast_solver/fast_game_road.hpp` 新增 `GameRoad::set_seed()` 原地切换弯道种子；在 `fast_game_engine.hpp/.cpp` 新增 `SettledEntry` 落车稳态缓存（按道路种子、起跑位姿、附着系数与电控开关精确匹配，最多 128 项，命中时 O(1) 恢复并跳过 180 拍重复落车，数值逐比特一致）及 `fast_game_step_batch`、`fast_game_extract_obs`、`fast_game_reset_seed` 三项导出接口，重编全部 3 个 C++20 DLL。
   2. 在 `src/game_fast_backend.py`、`src/highway_curve.py` 与 `src/ai/highway_env.py` 接入 C++ 批量步进与原生观测提取，预分配指令缓冲、移除热路径 `dataclasses.asdict` 与重复 `Snapshot` 构造；全 6 场景实测 C++ 观测与原 Python 基线最大绝对误差 `0.00e+00`，缓存重置确定性误差 `0.00e+00`，单次 `reset()` 由 `7.71–15.64 ms` 降至 `0.023–0.037 ms`（提速 `300×–600×`）。
2. **PPO / ES 训练引擎向量化与动态调度**：
   1. 在 `src/ai/ppo_training.py` 与 `src/ai/policy_runtime.py` 中，将 PPO 采样循环内每步 2 次 batch=1 Critic 前向移除并改为 rollout 末一次性批量矩阵乘向量化计算，一次性生成高斯噪声矩阵，原地 `_Adam.step` 减少分配，并将 ES 固定分批评估升级为 `SimpleQueue` 环境池动态认领（消除早撞早停导致的木桶等待）。
   2. 在 `src/ai/game_training.py` 将 ES 均值策略与精英个体的留出评估合并至同一线程池并发执行，并简化 `_eval_one_seed` 统计开销。
   3. 真实高速行驶实测：PPO 8 线程吞吐由 `3,366` 提升至 `7,753 steps/s`（**2.30×**，突破原 4 线程 GIL 上限）；ES 24 种群 8 线程吞吐由 `3,792` 提升至 `8,684 steps/s`（**2.29×**）。
3. **3D 群车演化、6 车锦标赛与 UE5 宿主/前端 60 Hz 丝滑化**：
   1. 在 `src/ai/live_evolution.py` 与 `src/ai/grand_prix.py` 实装并发初始化、按工作线程分块提交及 **60 Hz 视觉子步（2+2+2 拍 120 Hz C++ 物理，严格保持 20 Hz 决策不变）**；群车演化启动耗时由 `126.8–235.4 ms` 降至 `30.4–78.6 ms`，单视觉帧仅 `0.75–0.82 ms`（max `1.55 ms`），换代结算由 `26.0–76.5 ms` 降至 `1.79–3.11 ms`（最高提速 **42.7×**）；6 车锦标赛 60 Hz 视觉帧仅 `0.43 ms`。
   2. 在 `tools/ue5/ue5_game_host.py` 根治 `live_evo` / `grand_prix` 模式下 `SNAP` `sim_t` 恒为 `0.0` 导致 UE5 `PoseRing` Hermite 插值瘫痪的 Bug（改为按墙钟速率单调递增并按倍速缩放速度矢量），消除主循环 1000 Hz 空转，并将后台训练纯计时刷新节流至 `0.55 s`。
   3. 在 `ue5/Source/CoastalCareerUE/CareerBridgeGameMode.cpp` 重构 `UpdateAiFleetVisuals`：按固定 `SlotId` 绑定渲染池槽位杜绝领跑易主引发的车队槽位错位飞车，并加入支持倍速的速度前馈平滑插值。
4. **训练不进步与同一点反复撞墙根治（2026-12-06）**：
   1. **物理奖励与风格限速对齐**：修复 `src/ai/highway_env.py` 中弯道提示预算（`7.06 m/s²`）和 `src/ai/policy_runtime.py` 中 `modulate_driving_action("racer")`（`12.78 m/s²` + 弯道内强行叠加 `+0.20` 油门）远超 `DriverAssist` 真实 `4.5 m/s²` 侧向转向限幅导致 AI 超速推头撞墙的根因，并将护栏边缘惩罚提前至 `|lat| > 3.8 m`。
   2. **校准 6 关课题物理耗时**：在 `src/ai/scenarios.py` 将 6 关 `max_seconds` 与 `min_speed_kmh` 校准至物理可达区间。
   3. **3D 群车演化升级为「解耦 AWR 策略梯度 + 陪练探索 + 精英 ES」**：在 `src/ai/live_evolution.py` 为每代 12 车建立互补分工（0 号精英标杆、1 号纯网最新策略、2–3 号陪练试探车仅提供轨迹供梯度学习且严禁参与冠军/纪录/通关评选、4–5 号 OU 连贯动作探索、6–11 号子空间/对称 ES），剔除撞墙前 1.5 s 脏动作、对高曲率弯道帧加权采样、解耦 ES 随机噪声不再冲刷 AWR 梯度，并修复弯前刹停龟爬锁死 `tier=1` 的排名死锁及纯网结束后的 4.5 s 提前换代结算。
   4. **后台 PPO/ES 收敛升级**：在 `src/ai/ppo_training.py` 与 `src/ai/game_training.py` 为 PPO 加入方差归一化 AR(1) 时间相关探索噪声、12-epoch Critic 预热、`continue` 保守 KL 门控与退步快速软回锚、零碰撞距离优先 `_rank()` 及 ES 输出层扇入缩放。
   5. **前后实测对比（纯神经网络冠军）**：`ch_first_curve`（白板）第 2 代即由 `159 m → 341 m`（原 8 代死卡 `176 m`）；`ch_coast_apex` 第 5 代 `601 m` 零碰撞通关（原 8 代死卡 `334 m`）；`ch_rain_hazard` 首代 `521 m` 零碰通关；`ch_ridge_hairpin` 第 6 代达 `734 m` 零碰撞（原 8 代死卡 `381 m`）；`ch_loop_duel` 第 3 代跃升至 `806 m`（原 8 代死卡 `381 m`）；后台 `expressway-amber` 续训 PPO 15 秒由暴跌至 `372 m` 反转为 `720.8 m → 749.7 m` 零碰突破，`coast-club` 白板 PPO 15 秒由 `204.6 m` 升至 `333.3 m`。
5. **验证账本（PASS）**：
   1. Ruff 全改动文件 `0` 错；全仓 `pytest --collect-only` **3,508 项零错**；5 套核心回归共 **180 passed**（含 `tests/test_ai_fun_rework.py` 8/8 in `1.80s`）。
   2. UE5 5.8 Shipping 独立版与 `--embed-only` `SimBundle`（`302.9 MB`）9/9 地图隔离校验全通（`0.107–0.210 ms/tick`，`emerg=0`），已完整热植入 `ue5/Packaged/Windows`。待用户上机体验签收。
