# AI-ENV-01-CPP-GYM-RL 纯 C++20 极速 Gymnasium 环境、RL 训练与 UE5 一键 AI 安全接管

## 2026-12-04 驾驶策略与训练课程

- 基线 `60c0c6d0`。本轮修改集中在规则驾驶、NumPy 训练与评估、UE5 宿主和遥测控制来源。当前为本地工作区改动，宿主已更新到 Shipping 独立版的 `Sim` 目录。
- 游戏默认 `T` / 手柄 `X/□` 使用规则驾驶，按实际车型与辅助／直接输入配置换算转向。高速接管时继承当前车道，完成一轮变道后再判定下一次。滨海计时圈沿中线行驶，通过近端曲率限速为 S 弯留出转向余量。实验 PPO 可由宿主命令 `set_ai` 显式启用。
- 遥测导出按 120 Hz 帧记录 `driver.control_segments`，每段包含起始 tick、结束 tick（开区间）及控制来源。混合驾驶记录标为 `mixed`，便于从实驾数据提取纯人工或纯 AI 片段。
- 训练依次覆盖空路弯道、6 车跟车、12 车超车和 18 车坡道。规则示范、DAgger 在线纠偏和 PPO 共用同一物理底座。PPO 以原始采样动作计算概率，经环境执行动作裁剪。时间上限和采样批次结尾保留后继价值估计，优势递推在回合边界停止。[PPO 原论文](https://arxiv.org/abs/1707.06347) · [Gymnasium 时间上限说明](https://gymnasium.farama.org/tutorials/gymnasium_basics/handling_time_limits/)
- 训练种子 0–99、留出验证 100–119、未见测试 200–249。训练中原子保存当前最佳验证权重，默认输出至日志目录。评估按场景给出完赛、碰撞、驶离路面与求解诊断，包含异车型测试和权重 SHA-256。 `--require-gate` 在任一测试关卡或车型未达到规则基线时返回状态码 2。

### 运行

```powershell
.\.venv\Scripts\python.exe tools/ai/train_highway_rl.py --out logs/ai-training/new-run/policy.npz
.\.venv\Scripts\python.exe tools/ai/eval_highway_ai.py --split unseen --count 10 --weights logs/ai-training/new-run/policy.npz --reference assets/game/ai/highway-ppo-v1.npz --require-gate --output logs/ai-training/new-run/unseen
```

已有权重可以用 `--warm-start` 开始下一轮训练。该入口读取策略与归一化参数，并重新初始化优化器。只做 PPO 微调可另加 `--bc-epochs 0 --dagger-rounds 0`。本轮使用纯 NumPy 训练，已移除原先没有实际调用 SB3 的命令行选项，SAC 待实现。

### 证据

- 未见种子 200–209，每关 5 km。规则策略四关均 10/10 完赛、各 0 碰撞。课程训练候选依次完成 10/10、6/10、7/10、2/10。旧权重继续微调的候选依次完成 10/10、8/10、8/10、3/10，12 车关比旧 PPO 多完赛 1 次，18 车关仍发生 3 次碰撞。两套候选均未达到规则基线门槛。权重与报告分别位于 `logs/ai-training/curriculum-2026-12-04/` 和 `logs/ai-training/warm-start-2026-12-04/`，游戏默认使用规则策略。
- 滨海同一 S 弯复现 4 次护栏碰撞。修复后，Game Tuned、GR86 和 WRX STI 在两种输入模式共 6 次 C++20 完整圈均为 0 碰撞、0 紧急阻尼。Shipping 的 8 图隔离校验通过，包内在滨海计时圈及高速 18 车两种输入模式下回归了 42–45 秒连续驾驶与刹车接管，均为 0 碰撞、0 紧急阻尼，见 `logs/ai-training/packaged-runtime-2026-12-04/ai-final-smoke.json`。
- 相关文件通过 Ruff。官方 T0 的全库 Ruff 有 8 项既有问题，按原入口停止。独立定向执行 AI、UE5 宿主与 C++ 游戏后端回归共 119 项通过，试验台遥测读回 2 项通过，0/17/23 三种子各 1,200 步启动通过。Windows 受限环境的 UDP 回环失败已在本机回环授权下复检通过。驾驶体验仍待用户在独立版确认。

## 初版底座与验收记录

2026-12-04 补充修复。滨海计时圈第一次启用 AI 时即关闭当局成绩写入，人工接管后继续保持该限制。新一局恢复人工成绩记录。生涯道路提供航向查询，Shipping 窗口已验证「沿海冲刺」可以开启 AI 并推进。历史人工成绩及分段文件保留原样，旧版本已混入的记录缺少可用于区分来源的标记。

1. **状态**：`in_progress`（自动化环境、Rule/PPO 训练与未见评估、UE5 一键 AI 接管与独立版打包已全部通过验收；待用户实机体验签收）
2. **基线 commit**：`9ce29d5c`（`BRIDGE-UE5-01` 收口基线）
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

- [x] `CoastalHighwayEnv` 通过 Gymnasium `check_env` 合规检查与固定种子确定性复现测试；单核无头吞吐实测 `3,140 env-steps/s`（远超 `>= 800 env-steps/s` 门槛），`SolverDiagnostics` 异常数为 `0`。
- [x] 在未见测试种子集（`200–209`，12 车弯道高速 5 km）上产出 **Rule 基线 vs Neural PPO（纯 NumPy）** 公平对比表及 3 款车型（`game-tuned`、`gr86-2022-premium-6mt`、`subaru-wrx-sti`）跨车型零微调泛化报表（`logs/ai-env-01/eval/report.md`）；可选 `--backend sb3` 预留给 `[ai]` 扩展安装后追加 PyTorch/SAC 对比。
- [x] 纯 NumPy 策略运行时 `src/ai/policy_runtime.py` 单步推理均值 `0.0160 ms`（`< 0.1 ms`）、权重 `54.4 KB`（`< 100 KB`），缺失/损坏 `.npz` 安全拒绝，且在零 PyTorch 的独立 `SimBundle` 中正常加载推理。
- [x] UE5 实车 `T` 键（及手柄 `X/□`）一键切换 AI/人工、左上角青色 AI 状态胶囊、手动转向（`> 0.25` 或 `A/D`）与刹车（`> 0.20` 或 `S`）1 帧接管且零残留油门、AI 局成绩与幽灵车严格隔离均通过自动化回归，并在 `seed=200` 完成 Rule vs PPO 同路段 120 Hz 遥测回灌试验台 V&V 对比（`mean_iso_18571 = 0.6197`）。
- [ ] T0 与 T1 自动回归已全部通过；人工实机完成 UE5 一键 AI 驾驶与突发接管体验签收（待用户实测）。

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

1. **实现结果**：
   1. **依赖隔离与极速子步**：`pyproject.toml` 新增可选分组 `[ai]`（`gymnasium>=1.0`、`stable-baselines3>=2.4`、`torch>=2.5`）；`src/game_fast_backend.py` 新增 `FastGameSimulation.step_fast_control(control, substeps=6)` 跳过逐拍 Python Snapshot 构造。
   2. **48 维观测、Gymnasium 环境、规则基线与纯 NumPy 运行时**：新建 `src/ai/observation.py`（`extract_observation_from_raw` 与 `extract_observation_from_snapshot` 48 维逐位一致）、`src/ai/highway_env.py`（`CoastalHighwayEnv`，20 Hz / 120 Hz、单核 `3,140 env-steps/s`、持续暴露 `SolverDiagnostics`）、`src/ai/rule_policy.py`（与 `traffic.py` 同源的齿条滞后补偿 Pure-Pursuit + IDM/MOBIL 规则基线）、`src/ai/policy_runtime.py`（零 PyTorch `MLPPolicyRuntime` 与 `AIController`）。
   3. **训练、权重导出与未见种子评估**：新建 `tools/ai/train_highway_rl.py`（纯 NumPy 无状态 DAgger + Clipped PPO，导出 `assets/game/ai/highway-ppo-v1.npz` `54.4 KB` 与 `.json`）与 `tools/ai/eval_highway_ai.py`（落盘 `logs/ai-env-01/eval/summary.json`、`report.md` 及 `logs/ai-env-01/telemetry/` 120 Hz 遥测）。未见种子（`200–209`，12 车弯道高速 5 km）：Rule 完赛率 `100% (10/10)`、碰撞 `0.000/km`、均速 `98.8 km/h`、`0.0086 ms/step`；Neural PPO 完赛率 `70% (7/10)`、碰撞 `0.022/km`、均速 `94.2 km/h`、`0.0160 ms/step`、求解器异常 `0`。跨车型零微调泛化（`200–204`）：`gr86-2022-premium-6mt` PPO `60%`（`0.000` 碰撞/km）、`subaru-wrx-sti` PPO `80%`（`0.000` 碰撞/km，追平 Rule）。
   4. **UE5 一键 `T` 键 AI 驾驶与 1 帧人工接管**：在 `tools/ue5/ue5_game_host.py` 接入 `toggle_ai`/`set_ai`、键盘 `A/D/S` 与手柄 `|steer| > 0.25` / `brake > 0.20` 1 帧接管、模型缺失安全拒绝与 AI 辅助局榜单/幽灵隔离；在 `CareerBridgeGameMode.h/.cpp` 与 `CoastalAtelierUI.cpp` 接入 `T` / `Gamepad_FaceButton_Left` 绑定与左上角青色 AI 状态胶囊；在 `tools/ue5/build_standalone_ue5_game.py` 将 `assets/game/ai` 纳入 `SimBundle` 白名单。
2. **验证**：
   1. Ruff 静态检查（`src/ai`、`tools/ai`、`src/game_fast_backend.py`、`tools/ue5/ue5_game_host.py`、`tests/test_ai_highway_env.py`、`tests/test_ue5_game_host.py`）：`All checks passed!`（0 错）。
   2. `pytest tests/test_ai_highway_env.py tests/test_ue5_game_host.py tests/test_game_fast_backend.py -v`：**109 passed in 14.22s**。
   3. UE5 5.8 Shipping 独立版构建（`--config Shipping --ue-root D:\UE_5.8`）成功（`3m19s`）；`SimBundle`（`211.4 MB`）隔离校验 **8/8 地图全通**（`0.099–0.223 ms/tick`，`emerg=0`），`torch_present=False`、`weights_exists=True`、`simbundle_infer` 纯 NumPy 推理通过。
   4. 注：本机 Codex CLI 仍因缺失 `codex-code-mode-host.exe` 无法执行外部命令，按 V3 回退策略由主控完成。
3. **提交范围**：本地提交 `feat(ai): add C++20 CoastalHighwayEnv, Rule/PPO policies and UE5 AI takeover`（未推送远端）。
4. **人工结论**：待用户运行 `launchers/game-ue5-standalone.cmd` 按 `T` 键实测 AI 巡航、超车与突发转向/重刹 1 帧接管手感后签收（不得由自动测试代填）。
5. **下一步**：进入 V3 阶段 M4 自动化总验收与作品集交付收口。
