# AI-ENV-01-CPP-GYM-RL 纯 C++20 极速 Gymnasium 环境、RL 训练与 UE5 一键 AI 安全接管

1. **状态**：`ready`
2. **基线 commit**：`2acf7457250511780d78b1e440e1e92ba6ceb3b6`（启动前以 `BRIDGE-UE5-01-LAB-LOOP` 收口后的最新 HEAD 为准）
3. **所属阶段 / 前置**：V3 阶段 M2–M3；前置任务为 [BRIDGE-UE5-01-LAB-LOOP](BRIDGE-UE5-01-LAB-LOOP.md)（以便复用 M1 遥测回灌完成三方复盘）
4. **角色与协同分工**：主控负责观测/动作/奖励契约冻结、防钻漏洞审查、UE5 `T` 键一键切换与安全接管前端联调及三方复盘验收；**本机 Codex 优先承接后端确定性子块**——`src/ai/highway_env.py`（直连 `fast_game_engine.dll` 的 Gymnasium 环境）、`src/ai/rule_policy.py`（封装内置 `HighwayDriver` 的同接口规则基线）、`tools/ai/train_highway_rl.py`、`tools/ai/eval_highway_ai.py`、`src/ai/policy_runtime.py`（纯 NumPy 零 Torch 推理运行时）及 `tests/test_ai_highway_env.py` 确定性与吞吐测试。

## 目标与范围

回归 CoastalDrive 最初的强化学习驾驶初心，基于纯 C++20 游戏求解器构建极速无头 RL 训练与评估底座，并将训练成果接入 UE5 实车“一键 AI 驾驶 / 人工安全接管”，最后通过 M1 遥测回灌在试验台完成“人类 vs 规则 vs RL”三方定量对比：
1. **依赖严格隔离**：在 `pyproject.toml` 新增可选分组 `[ai]`（`gymnasium>=1.0`、`stable-baselines3`、`torch`），严禁将任何训练依赖打入 UE5 独立版 `SimBundle` 或核心仿真运行时。
2. **极速 Gymnasium 环境（M2）**：新建 `src/ai/highway_env.py` 直连 `fast_game_engine.dll`（20 Hz 控制 / 120 Hz 物理，零 Panda3D/UE5/OpenAL 开销）；输出约 48 维归一化只读物理观测与连续 2 维动作 `(steer, accel_or_brake)`；支持 Level 1（无车流弯坡道）与 Level 2（三车道 6/12/18 车无限高速）；持续暴露 `SolverDiagnostics`，严禁以瞬移或关闭碰撞刷分。
3. **规则基线与 PPO/SAC 公平对照（M2–M3）**：固定划分训练种子（`0–99`）、验证种子（`100–119`）与未见测试种子（`200–249`），封装 `RuleBaselinePolicy` 先出基准报表，再完成 PPO 与 SAC 训练、跨车型零微调泛化测试及纯 NumPy 权重导出（`src/ai/policy_runtime.py`，单步 `< 0.1 ms`）。
4. **UE5 实车一键 AI 接管与 Lab 三方复盘（M3）**：在 `ue5_game_host.py` 与 UE5 驾驶界面接入 `T` 键一键切换 `人工 / AI`（AI 经统一 `Control` 注入连续控制量，不模拟键盘）；任意人工转向 `> 0.25` 或刹车 `> 0.20` 立即 1 帧夺回控制并清空旧 AI 动作；模型缺失/损坏安全拒绝且零残留油门；AI 局成绩与人工最佳严格隔离；在试验台导入同路段三方 120 Hz 实驾遥测生成对比报告。

1. **允许修改**：`pyproject.toml`、`src/ai/`（新建模块）、`tools/ai/`（新建训练与评估脚本）、`tools/ue5/ue5_game_host.py`、`ue5/Source/CoastalCareerUE/CareerBridgeGameMode.h`、`ue5/Source/CoastalCareerUE/CareerBridgeGameMode.cpp`、`ue5/Source/CoastalCareerUE/CoastalAtelierUI.cpp`、`tests/test_ai_highway_env.py`、`tests/test_ue5_game_host.py`、`docs/current-progress.md`、本任务包。
2. **只读参考**：`native/fast_solver/fast_game_engine.hpp`、`native/fast_solver/fast_game_traffic.hpp`、`src/game_fast_backend.py`、`src/highway_driver.py`、`docs/course-research-plan.md`。
3. **不得修改**：C++20 核心物理参数与正常人类驾驶手感、独立游戏 `SimBundle` 依赖白名单（不得包含 `torch`）、人工生涯与五公里挑战排行榜数据格式。

## 验收

- [ ] `CoastalHighwayEnv` 通过 Gymnasium API 合规检查与固定种子确定性复现测试；单核无头吞吐 >= 800 env-steps/s（16 核向量化 >= 8,000 env-steps/s），连续长跑无内存泄漏且 `SolverDiagnostics` 异常数为 0。
- [ ] 在固定未见测试种子集（`200–249`）上产出 **Rule 基线 vs PPO vs SAC** 公平对比表（5 km 完赛率、每公里碰撞率、平均车速、横向加速度 P95、转向抖动 RMS）及至少 2 款车型的跨车型泛化结果。
- [ ] 纯 NumPy 策略运行时 `src/ai/policy_runtime.py` 与 PyTorch 模型前向输出误差 `< 1e-5`、单步耗时 `< 0.1 ms`，且在无 PyTorch 环境的独立 `SimBundle` 中正常加载运行。
- [ ] UE5 实车 `T` 键一键切换 AI/人工正常，HUD 清晰标注控制来源；手动大幅转向或刹车 1 帧接管且无残留油门；模型缺失安全降级；AI 成绩不污染人工榜单；在试验台完成同路段“人类 vs 规则 vs RL”三方 120 Hz 遥测对比复盘。
- [ ] T0 与 T1 通过；人工实机完成 AI 驾驶与紧急接管体验签收。

## 验证命令与边界

1. **T0**：
   `.\.venv\Scripts\python.exe -m ruff check src/ai tools/ai tests/test_ai_highway_env.py`
   `.\.venv\Scripts\python.exe -m pytest tests/test_ai_highway_env.py -v`
2. **T1**：
   `.\.venv\Scripts\python.exe -m pytest tests/test_ai_highway_env.py tests/test_ue5_game_host.py tests/test_game_fast_backend.py -v`
   `.\.venv\Scripts\python.exe tools\ai\eval_highway_ai.py --split unseen --output logs/ai-env-01/eval`
   `.\.venv\Scripts\python.exe tools\ue5\build_standalone_ue5_game.py --embed-only`（核验独立 `SimBundle` 零 Torch 依赖且纯 NumPy 策略可用）
3. **T2 / T3**：本包收口后进入 M4 封箱阶段，在 M4 统一执行 T2/T3 与 30 分钟可见窗口长测。
4. **实际渲染 / 性能 / 人工 Gate**：运行 `launchers/game-ue5-standalone.cmd` 进入无限高速（12 车/18 车），按 `T` 键实测 AI 巡航与超车表现、测试突发打方向/重刹 1 帧接管手感、录制三方遥测并在 `launchers/vehicle-lab.cmd` 审验对比曲线。
5. **失败升级**：若 RL 策略出现奖励钻漏洞（如原地停滞、擦墙滑行、恶意别车）或两轮调参后在未见种子上仍显著落后于规则基线，先保存评估报告与轨迹交规划模型调整观测/奖励或课程设计。

## 交接（完成或阻塞时更新这里）

1. **实现结果**：待执行。
2. **验证**：待执行。
3. **提交范围**：待执行。
4. **人工结论**：待确认（不得由自动测试代填）。
5. **下一步**：完成后立项并推进 V3 阶段 M4（`RELEASE-V1` 封箱发布与作品集交付）。
