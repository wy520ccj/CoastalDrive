# 车辆动力学试验台功能完善与工况拓展（LAB-ENHANCEMENT-2026）

日期：2026-12-03
基线提交：`2acf7457`（保留工作区既有 `BACKEND-HARDENING-2026` 未提交改动，本任务全部聚焦试验台线，未改动 UE5/Game 后端与 C++20 DLL）
协同方式：由 Antigravity（Gemini 4 Neon High）负责全栈审计、4 阶段架构设计与代码复核验收；Stage 1 指挥本机 Codex（`gpt-6.2-sol` / `high`，`unelevated` + `workspace-write`）完成全部代码与测试实现（196 passed）后触达本周期额度上限（17:20 恢复），由主控逐文件审查合入主仓库并接手完成 Stage 2–4 的全部开发、批处理实跑与全量回归验收。

## 1. Stage 1：试验台核心解耦与 6 大工程/国际标准工况拓展

1. **彻底解除 `coord_abs_dyc` 外部硬编码路径依赖**：`src/lab_experiment.py` 中 `controller_mode="coord_abs_dyc"` 默认接入仓库内置 `make_course_controller("D", version=options.controller_version, feedback_source=options.feedback_source)`，不再因外部课程目录缺失报错；保留 `truth`、`sensor_ekf` 与 `observer` 三类反馈源兼容。
2. **扩展 `LabOptions` 与输入边界（100% 向后兼容旧记录）**：新增可选标量 `sine_freq_hz=0.5`、`chirp_end_hz=3.5`、`dwell_s=0.5`，并在 `src/lab_inputs.py`、`src/ui/lab_workbench.py` 与 `src/lab_application.py` 通过与凸起参数互斥的对称网格布局无缝露出，保留原有 10 个基础工况字段契约零回归。
3. **新增 6 大工程与国际标准工况（`src/lab_maneuvers.py` + `src/lab_experiment.py` + `src/lab_fast_backend.py` + `src/lab_records.py`）**：
   1. `full_throttle_accel`（直线全油门加速）：0 km/h 自动换挡全油门加速，实测参考车 RWD 0–100 km/h 为 **10.34 s**，GR86 为 **8.06 s**（0–400 m **15.86 s @ 146.2 km/h**）。
   2. `coastdown`（空挡自由滑行）：100 km/h 空挡纯滑行，供滚阻与风阻二次阻力模型反演。
   3. `sine_with_dwell`（FMVSS 126 / UN R140 正弦停滞 ESC 试验）：0.7 Hz 单周期正弦 + 0.5 s 第二峰值停滞，并在该工况与鱼钩工况显式启用防削波转向机器人速率（`steering_rate >= 160 deg/s`、`steering_response/return >= 25`）并记录于 `summary["steering_robot"]`。
   4. `iso_3888_2`（ISO 3888-2 紧急双移线 / 麋鹿测试）：按车宽 $b_v = 2 \cdot \text{collision\_half\_width}$ 动态生成 5 段 61 m 标准锥桶走廊，入口松油带挡滑行，配备走廊约束多点前视驾驶员与 2D 车体 OBB 逐拍精确碰桩检测；RWD 与 GR86 在 60 km/h 下双后端均 **0 碰桩通过**（最小净空 `0.064 / 0.072 m`），超速至 65–95 km/h 真实暴露碰桩。
   5. `chirp_steer`（ISO 7401 正弦扫频频响）：定挡定速维持 80 km/h、施加 0.1–3.5 Hz 线性扫频前轮转角。
   6. `fishhook`（NHTSA 鱼钩抗侧翻）：首峰转向后实时监测侧倾角速度过零自动触发 `-2×` 反打保持 3.0 s 后回正，显式记录 `fishhook_report`（反打触发时刻、同侧双轮最小轮荷与双轮离地判定）。
4. **零 DLL 重编全通 C++20 `fast_cpp` 极速引擎**：`FastLabSimulation` 对新工况映射为外部逐拍控制模式，实现 6 大新工况在 `fast_cpp` 与 `reference` 双后端下全部跑通，并全部通过导出/载入/确定性逐拍复算往返校验（`tests/test_lab_new_maneuvers.py`）。

## 2. Stage 2：波形客观 V&V 评分器、标准工况自动裁决与声明式批处理 CLI

1. **新增 `src/vv_metrics.py`（纯 NumPy 波形客观 V&V 评分器）**：实现 ISO/TS 18571 风格四分量加权评分（$0.4C + 0.2P + 0.2M + 0.2S$）、Sprague & Geers 幅值/相位/综合误差、Theil $U_1$（含 $U^M / U^S / U^C$ 归因分解）及多通道重叠对齐评估 `compare_record_waveforms()`；已接入 `lab_records.export_record()`，存在基线 A 时自动写入 `comparison.json["waveform_vv"]` 并在 HTML 报告输出 A/B 波形 V&V 评分表。
2. **扩充 `src/lab_metrics.py` 新增 `standard_maneuver_analysis()`**：
   1. 直线加速：线性插值 0–60 / 0–100 km/h、0–400 m 用时与末速、峰值加速度及与《汽车理论》理想换挡解析值偏差；
   2. 自由滑行：跳过前 0.35 s 脱挡瞬态做 $-dv/dt = g\hat{f} + \frac{\rho \widehat{C_d A}}{2m} v^2$ 最小二乘反演，输出 $\hat{f}$、$\widehat{C_d A}$、$R^2$ 与配置偏差百分比；
   3. 正弦停滞：自动计算转向结束时刻 $T_0$、峰值横摆角速度、$T_0 + 1.00\text{ s}$（$\le 35\%$）与 $T_0 + 1.75\text{ s}$（$\le 20\%$）横摆衰减比及 $1.07\text{ s}$ 侧向位移（$\ge 1.83\text{ m}$）三判据自动裁决；
   4. ISO 3888-2：输出入口/出口车速、碰桩数、最小净空、峰值 $a_y$/$\beta$ 与通过裁决；
   5. 正弦扫频：基于 Hann 窗平滑互谱估计输出低频横摆增益、峰值增益/谐振频率、$-3\text{ dB}$ 带宽、$1\text{ Hz}$ 相位滞后角、平均相干度 $\bar{\gamma}^2$ 与完整 Bode 频点数组；
   6. 鱼钩抗侧翻：输出反打时刻、峰值侧倾角、峰值轴 LTR、同侧双轮最小总轮荷与双轮离地裁决。
3. **新增无头批处理 DOE / 基准 CLI（`tools/physics/lab_batch.py`）**：支持 `--preset standard-suite / esc-swd / moose-sweep` 与自定义 JSON 矩阵、多进程并发、单案例异常隔离如实记账，输出 `summary.csv`、`summary.json`、`report.md` 及 `--plots` 无头 `matplotlib` 诊断图谱（g-g 加速度包络图、$\beta\text{-}r$ 横摆稳定相平面、ISO 7401 扫频 Bode 图）。

## 3. Stage 3：试验台桌面 GUI、3D 视窗、曲线组、工程指标面板与 F1 帮助打通

1. **3D 视窗 `src/lab_scene.py` 升级**：为 `iso_3888_2` 按同源走廊几何渲染全套 3D 橙白条纹锥桶与入口/走廊边线；为 `full_throttle_accel` / `coastdown` 绘制百米与 400 m 终点横线标尺；支持 A/B 双色 3D 轨迹叠加渲染并共同纳入俯视相机包围盒。
2. **试验台控制面板与遥测升级（`src/ui/lab_workbench.py` + `src/lab_application.py`）**：
   1. 在时间轴控制区接入隐藏已久的回放倍速循环按钮（`0.25× / 0.5× / 1× / 2×`）；
   2. 高级参数面板补齐 `feedback_menu` 第 3 项（`分轮附着观测器` / `observer`）与 `tire_model_menu`（`车型默认 / Pacejka 5.2 / 各向同性正圆`）；
   3. 新增 3 组遥测曲线组（`动力传动`、`四轮制动压力`、`横摆 / 侧向响应`）并按 6 大新工况自动匹配默认显示曲线组；在走廊/鱼钩结束态直接展示裁决状态短标。
3. **`EngineeringPanel` 与 F1 公式说明升级**：`src/ui/lab_engineering.py` 新增第 5 组 `"标准工况 / 动力性"`（按 `key` 安全对齐 A/B 对比，新工况自动选中）；`src/parameter_help.py` 补全 `tire_model` 及全部 39 项 `metric.std.*` 指标的 F1 中文公式说明。

## 4. Stage 4：批量实跑数据、回归验证与已知边界

1. **三套预设批处理实跑证据（落盘 `logs/lab-enhancement-2026/`）**：
   1. `esc-swd`（8 组 FMVSS 126 正弦停滞，每组计算 `0.14–0.15 s`）：`ESC OFF` 在 `4°` 通过、`6°/8°/10°` 全部失控 `FAIL`（1.75 s 横摆衰减比 `88.9%–94.1%`，峰值 $\beta$ 达 `82.4°`）；`ESC ON` 全四档 `4°–10°` 全部 `PASS`（1.75 s 横摆衰减比 `0.007%–0.021%`，峰值 $\beta \le 6.8°$）。
   2. `standard-suite`（14 组 RWD + GR86 标准套件 + g-g / $\beta\text{-}r$ / Bode 诊断图谱肉眼审验通过）：GR86 0–100 km/h `8.06 s`、扫频横摆 −3 dB 带宽 `1.16 Hz`（vs RWD `0.84 Hz`）、滑行辨识 `f̂=0.01305 / CdA=0.518 m²`、Fishhook 峰值侧倾 `3.01°` 无离地；同时如实记账了 `gr86-2022-premium-6mt` 在原 `braking`（现有 Lab `fast_engine.dll` 下 `tire_substeps=2` 静置落车返回 `-3`）的 1 例失败。
   3. `moose-sweep`（10 组 50–70 km/h 麋鹿扫点）：RWD 在 `55 / 60 km/h` 零碰桩 `PASS`，GR86 在 `60 km/h` 零碰桩 `PASS`（最小净空 `0.072 m`），`65–70 km/h` 真实暴露碰桩；如实记账 `gr86` 在 `50 km/h` 走廊尾段出现 1 例求解器 `-3` 中止（已由批处理隔离记录）。
2. **代码静态检查与自动化回归**：
   1. Ruff 静态检查（19 个新增/修改源码与测试文件）：`All checks passed!`（0 错）。
   2. 全仓用例收集：`.venv\Scripts\python.exe -m pytest --collect-only -q` 收集 **3,364 项用例**零报错。
   3. 全量试验台与课程回归测试（17 份测试套件，含离屏 GUI 40 项、新工况、V&V、批处理、参数帮助及课程 P1/P2/P4）：**255 passed in 195.58s**。
3. **人工桌面体验**：当前完成全部自动测试、离屏 GUI 验收与诊断图谱肉眼审验；真实桌面双击 `launchers/vehicle-lab.cmd` 交互操作体验待用户上机实测确认。

## 2026-12-04 试验台缺陷修复

- 鱼钩试验完成反打和回正后才可判为通过，提前结束显示未完成，已观察到的双轮离地继续保留。扫频未观察到 −3 dB 截止点时留空带宽。未完成的麋鹿试验显示走廊未完成，正常驶出走廊的记录可用于试驾与游戏对照。损坏记录在替换当前试验前拒绝导入。实驾遥测见 [双向闭环任务](BRIDGE-UE5-01-LAB-LOOP.md#2026-12-04-遥测修复)。
- T0 定向 6 项通过。T1 范围通过 134 项试验台、工坊与工程指标回归和 73 项 UE5 宿主回归。`src/main.py --headless --track test --steps 1200` 使用 0/17/23 三种子均通过。官方验证器的全仓 Ruff 遇到 8 项既有错误（`I001`、`F401`），分开执行的改动文件 Ruff 通过。涉及 UDP 的测试在允许本机回环后通过。
- 基于 `60c0c6d0` 的既有工作区，本次改动本地未提交。桌面人工操作待验收。
