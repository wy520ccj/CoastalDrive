# AI-STUDIO-EXPANSION-2026：AI 训练工坊与演化实验室大规模拓展

更新日期：2026-12-04  
基线：`60c0c6d0` + 本地 `AI-TRAIN-PLAYER-01` 工作区改动（本地未提交状态）

## 1. 目标与范围

将原有单场景、三按钮的“毛胚”游戏内 AI 训练页升级为兼具**持续可玩性**与**真实自动驾驶/车辆动力学工程意义**的 **「AI 训练工坊」**，完整落地三阶段能力：

1. **阶段 A（场景升维与显性调参）**：打通 C++20 引擎全 6 大训练场景（暮金高速、晴晨高速、沿海 S 弯、山脊双回头弯、碧海环岛赛道、突发险情高速）、3 档路面附着与横风（干爽 `μ=1.0` / 雨后湿滑 `μ=0.68` / 暴雨横风 `μ=0.45`）、4 档车流密度（0/6/12/18 辆）、5 项可视化奖励函数塑形权重（速度渴望 / 安全洁癖 / 车道纪律 / 舒适平顺 / 超车激励）与 4 套风格预设、从零进化 / 续训 / 预训练起点、PPO 与 ES 演化策略双算法、32/64/128 网络规模、C++20 释放 GIL 多线程并行采样、自动科目晋级（科目一至科目五）与多车手名册持久化（切换、克隆分支、删除、导出 `.npz`）。
2. **阶段 B（对抗险情、人机共训与脑内透视）**：在 C++20 `fast_game_traffic.hpp` 新增 ABI 兼容对抗交通模式（前车突发重刹、临道激进加塞、双闪故障车占道）；支持人工示范录制（BC 行为克隆预热）与试跑期间人工转向/刹车接管自动录制 5 秒救车纠错（Human-in-the-Loop DAgger）及一键消化微调；试跑自动生成同种子规则基线对比幽灵车并流式推送 20 Hz `AIXRAY` 包，在 UE5 驾驶 HUD 实时展示 AI 感知距离、TTC、神经出力与 5 项单步奖励拆分（按 `Y` 键开关）。
3. **阶段 C（盲测执照与试验台定量复盘）**：新增 5 项未见种子盲测 AI 驾照考试（干地 12 车 / 湿滑 6 车 / 沿海 S 弯 / 山脊回头弯 / 突发险情）并评定综合分、执照等级与五维能力雷达；支持一键导出 AI 车手 vs 规则基线 120 Hz 动力学对比包（`LabRecord` + `comparison.json` + `report.html`，可直接载入车辆动力学试验台复盘 g-g 摩擦圆与侧偏相平面）。

## 2. 关键变更清单

1. **C++20 物理与对抗交通**：`native/fast_solver/fast_game_traffic.hpp`、`fast_game_engine.hpp/.cpp`（新增 `fast_game_set_traffic_scenario`，`mode=0` 与基线逐位一致），`src/game_fast_backend.py`、`src/session.py` 暴露 `asphalt_mu` / `wind` / `traffic_scenario` / `traffic_intensity`。
2. **AI 环境、算法、名册与试验台桥接**：新增 `src/ai/scenarios.py`、`src/ai/roster.py`、`src/ai/xray.py`、`src/ai/lab_bridge.py`；升级 `src/ai/highway_env.py`、`src/ai/ppo_training.py`、`src/ai/game_training.py`、`src/ai/__init__.py`。
3. **UE5 宿主与 5.8 前端**：升级 `tools/ue5/ue5_game_host.py`、`ue5/Source/CoastalCareerUE/CareerBridgeGameMode.h/.cpp`、`ue5/Source/CoastalCareerUE/CoastalAtelierUI.cpp`（3 页签 AI 训练工坊、4 指标动态折线图、失败归因与中文诊断建议、五维能力条、多地图试跑与示范切换、驾驶期 `AI 脑内透视` HUD）。

## 3. 验证记录（三本账分离）

1. **自动化回归与静态检查（已通过）**：
   1. `native/fast_solver/build.py` 零错重编全部 3 个 C++20 DLL，`tests/test_game_fast_backend.py` **30 passed**；
   2. `ruff check src/ai src/game_fast_backend.py src/session.py tools/ue5/ue5_game_host.py tests/test_ai_studio_expansion.py` **0 错**；
   3. `pytest tests/test_ai_studio_expansion.py tests/test_ai_highway_env.py tests/test_game_fast_backend.py tests/test_ue5_game_host.py` 共 **125 passed**（含新增 5 项全链路端到端测试）；
   4. `tools/ue5/build_standalone_ue5_game.py --config Shipping` 编译打包 0 错 0 警告，`SimBundle`（`211.5 MB`，零 PyTorch）8/8 地图隔离校验通过（`0.134–0.230 ms/tick`，`emerg=0`）；独立包 `SimBundle\python\python.exe -I` 实测并行 PPO（`1,440 步/秒`）、5 项执照盲测与 120 Hz 试验台报告导出全通。
2. **实机窗口渲染截图核验（已通过）**：
   1. `logs/ai-studio-expansion/shots/AtelierUI-AiTraining-studio_v2.png`（1600×900 Shipping 实拍）：AI 训练工坊三页签、6 场景、3 档附着、4 档车流、奖励/算法入口、4 指标图、失败归因、五维能力与 5 大实战按钮布局清晰无遮挡、无错字/豆腐块；
   2. 同步核验驾驶期实机渲染截图。
3. **人工实机驾驶与交互体验（待用户签收）**：
   1. 请运行 `launchers/game-ue5-standalone.cmd` 进入「AI 训练」，实测不同场景/湿滑路面/奖励滑块/从零进化、试跑对比幽灵车、`Y` 键 AI 透视、手动接管 DAgger 纠错与执照盲测手感。
