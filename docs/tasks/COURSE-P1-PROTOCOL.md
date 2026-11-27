# COURSE-P1-PROTOCOL 弯道制动显式状态机、稳态入弯、分级制动与 ISO 遥测口径

- 状态：done（全部 P1 自动化单测、既有试验台 107 项回归、游戏 0/17/23 无头基线与双车复测通过，待用户审阅确认后进入 P2）
- 基线 commit：`3d133fe3`（P0 收口提交）
- 所属阶段/前置：Lab 线课程主线 P1（前置 P0 [COURSE-P0-VALIDATION.md](COURSE-P0-VALIDATION.md)）
- 车型方案：一主一辅（主车 `reference-rwd`，辅车 `gr86-2022-kc-calibrated`）

## 一、修改原因与逐文件改动说明

针对 P0 暴露的 4 项试验台协议短板（空挡高速自动挂 1 挡反拖甩尾、高速纯追踪圆周外漂、制动前无稳态判据且制动写死 100%、缺 ISO 坐标/平面轨迹/控制器遥测导出与制动段独立指标），本阶段在不改动物理引擎核心力学方程、不涉足游戏线的前提下，完成最小必要改造：

| 文件 | 操作 | 改动说明与边界 |
|---|---|---|
| [src/course_coordinates.py](../../src/course_coordinates.py) | 新增 | 唯一 ISO 8855 /《汽车理论》坐标转换出口（`+X` 前、`+Y` 左、`+Z` 上，左转 $\delta, r, a_y, \psi > 0$），提供位置、车身速度/加速度、转向角、轮胎力/侧偏角双向转换与 `samples_to_iso` 批量只读导出 |
| [src/powertrain.py](../../src/powertrain.py) | 最小扩展 | `initialize_rolling(speed, *, gear=None)` 支持可选巡航挡位同步初始化（设置 `gear/clutch/engine_omega/shaft_omega` 同步初速）；默认 `gear=None` 保持所有既有调用逐位兼容 |
| [src/vehicle.py](../../src/vehicle.py) | 最小扩展 | `initialize_rolling(speed, *, gear=None)` 透传 `gear` 至 `powertrain.initialize_rolling`；默认行为零改动 |
| [src/lab_inputs.py](../../src/lab_inputs.py) | 增量扩展 | 新增 `brake_demand`（0.05–1.0）校验边界与新工况 `steady_cornering_braking` 字段定义 |
| [src/lab_maneuvers.py](../../src/lab_maneuvers.py) | 增量扩展 | 新增 `SteadyStateCriteria`（覆盖车速、半径、横摆率、纵加速度、横摆角加速度、侧偏角变化率、滑移率及连续窗口时长共 9 项可配置阈值）、`cruise_gear_for_speed`、`steady_circle_step`（基于 $\omega_n=0.75\,\text{rad/s}, \zeta=0.90$ 二阶运动学极点配置 + 径向误差积分补偿）与 `evaluate_steady_circle_window` |
| [src/lab_signals.py](../../src/lab_signals.py) | 增量扩展 | 保留 `PRE_COURSE_SIGNAL_KEYS` 兼容旧记录；新增 `pos_x`、`pos_y`、`heading`（直读 `Snapshot.player`）与 `phase`（状态机阶段） |
| [src/lab_experiment.py](../../src/lab_experiment.py) | 增量扩展 | ① `LabOptions` 新增默认向后兼容字段 `brake_demand: float = 1.0`；② `LabExperiment` 预留 `nominal_config=None`（供 P2/P3 参数失配）与 `steady_criteria` / `precheck_feasibility`；③ 新增显式状态机工况 `steady_cornering_braking`（`precheck → approach_circle → steady_verify → brake_latch → braking → terminate`），达成稳态后锁转角、脱开驱动（`gear=0, clutch=0, throttle=0`）、停止路径控制器、生成 `brake_onset_state_sha256` 并在触发拍重置外部控制器；④ 启用外部控制器时显式关闭内部原生 `ABS/ESC/TCS` |
| [src/lab_metrics.py](../../src/lab_metrics.py) | 增量扩展 | 新增 `braking_phase_metrics(...)` 严格切片 `rows[onset:]`（绝不混入入弯段），区分 `brake_demand_ratio` 与实际 `mean_decel_mps2 / mfdd_mps2`，显式备注几何径向偏离不等同于横向失稳，计算四轮滑移/附着利用率/压力总变差与 `instability_flag` |
| [src/lab_records.py](../../src/lab_records.py) | 增量扩展 | 兼容旧信号目录与 `phase` 字段；`export_record` 同步导出 `signals_iso.csv` 与 `controller_trace.csv`（若存在控制器遥测）；`LabRecord` 保留 `steady_criteria`、`nominal_config` 与 `controller_trace` |
| [tests/test_course_p1_protocol.py](../../tests/test_course_p1_protocol.py) | 新增 | 6 组独立验收测试：ISO 符号双向自反、不可行预筛拦截、未达稳态拒绝入制动、80 km/h 稳态入弯+分级制动+锁角脱驱、跨控制器 `brake_onset_state_sha256` 一致与 `signals_iso.csv`/`controller_trace.csv` 落盘、GR86 零物理修改 80 km/h 稳态弯道制动 |
| [tools/physics/course_p1_recheck.py](../../tools/physics/course_p1_recheck.py) | 新增 | P1 双车复测与 GR86 300 ft 定圆归因脚本，产出 `logs/course-p1/p1_recheck_summary.json` 及 2 组时序/对比图 |

> **未触碰范围**：物理求解器核心与 C 内核、游戏场景/渲染/高速环境未提交素材、`prototypes/` 及任何 ABS–DYC 新控制算法。

## 二、理论依据与口径声明

1. **弯道制动状态机口径**：参考 ISO 7975:2019 开环弯道制动试验思路（稳定圆周入弯 → 锁转角施加制动），**不表述为完全符合该标准**。
2. **准入双保险**：先按简化必要条件 $v^2/R < \mu g$ 初筛（不满足直接终止为 `infeasible_precheck`），再以实际闭环入弯末窗 `SteadyStateCriteria` 全部 9 项连续满足 `1.0 s` 作为最终准入依据（超时终止为 `steady_state_not_reached`，严禁进入制动）。
3. **评价口径分离**：制动段统计严格从 `brake_onset_tick` 起算；明确区分**制动请求比例 `brake_demand`** 与**实际减速度 `mean_decel / MFDD`**；明确区分**相对原定圆半径 $R$ 的几何径向偏离**与**横向失稳（$|\beta|$ / 甩尾）**。

## 三、P1 实测结果与 P0 问题复测（`logs/course-p1/p1_recheck_summary.json`）

运行环境：`Panda3D 1.10.16` / `Bullet 284` / `32-bit` 原生数学运行库，固定 `120 Hz` 外步长（`tire_substeps=2`）。
实测时序图：[01_state_machine_80kph.png](../../logs/course-p1/01_state_machine_80kph.png)、[02_graded_brake_and_gr86_skidpad.png](../../logs/course-p1/02_graded_brake_and_gr86_skidpad.png)（均已读图核验）。

### 3.1 双车 80 km/h 高速定圆稳态入弯复测（$R=80\,\text{m}, \mu=0.9, \text{brake\_demand}=0.65$，无 ABS/ESC）

| 指标 | `reference-rwd`（主车） | `gr86-2022-kc-calibrated`（辅车） | 对比 P0 改善与机理意义 |
|---|---|---|---|
| 巡航挡位与传动初始化 | 3 挡同步起步（零 1 挡反拖） | 4 挡同步起步（零 1 挡反拖） | 彻底消除 P0 80 km/h 起步 $|\beta|\approx 90^\circ$ 失稳 |
| 达成稳态时刻 / 稳态最大半径误差 | `8.725 s` / **`0.308 m`** | `13.000 s` / **`0.500 m`** | 较 P0 纯追踪 `1.66–2.55 m` 外漂收敛至 `≤ 0.50 m` |
| 稳态窗车速误差 / 横摆角加速度 / 侧偏变化率 | `0.067 m/s` / `0.0043 rad/s²` / `0.030 °/s` | `0.027 m/s` / `0.0050 rad/s²` / `0.045 °/s` | 全部 9 项稳态判据干净达标 |
| 制动段终止状态与耗时 | **`failed`**（临停 `v=0.180 m/s` 求解未收敛，见第四节） | **`stopped`**（停距 `33.67 m`，`3.025 s`） | 如实保留数值失败，绝不隐藏 |
| 制动段峰值 $|\beta|$ vs 制动段最大径向偏离 | **`89.82°`**（剧烈甩尾）vs `1.50 m` | **`1.71°`**（无甩尾推头）vs **`4.77 m`** | **实证区分轨迹偏离与失稳**：推头径向偏离更大但稳定，甩尾径向偏离小却严重失稳 |

### 3.2 分级 `brake_demand` 与制动初始状态一致性（主车 `reference-rwd`, 60 km/h, $R=80\,\text{m}, \mu=0.9$，无 ABS）

| `brake_demand` | 制动触发拍与初始态 SHA-256（前 12 位） | 终止状态 | 实际平均减速度 / MFDD | 停距 / 制动时长 | 峰值 $|\beta|$ / 失稳标志 |
|---|---|---|---|---|---|
| `0.35`（轻度） | tick `620` / `ee7344cc813c` | `stopped` | `3.21 / 3.21 m/s²` | `43.45 m` / `5.20 s` | `0.84°` / `False` |
| `0.65`（中度） | tick `620` / `ee7344cc813c`（**逐位一致**） | `stopped` | `5.75 / 5.86 m/s²` | `24.24 m` / `2.88 s` | `1.17°` / `False` |
| `1.00`（紧急） | tick `620` / `ee7344cc813c`（**逐位一致**） | `stopped` | `7.88 / 8.08 m/s²` | `17.70 m` / `2.13 s` | **`53.54°`** / **`True`**（四轮抱死甩尾） |

### 3.3 GR86 300 ft（$R=45.72\,\text{m}$）极限定圆差异归因（零物理参数修改）

| 试验方式 | 条件 | 实测稳态侧向加速度 | 相对 Car & Driver `0.98 g` | 归因结论 |
|---|---|---|---|---|
| P0 纯追踪 `quasi_steady_circle` | 路径误差 `<2 m` 窗口 | `0.721 g` | `-26.5%` | 纯追踪无积分/前馈，高 $a_y$ 严重外漂 |
| P1 闭环直切入弯 `steady_circle_step` | 从直线切线瞬时入 $R=45.72\,\text{m}$，误差 `<1 m` | `0.790 g`（68 km/h，`max_pe=0.54 m`） | `-19.4%` | 72–79 km/h（0.87–0.91 g）从直线切线直接入紧圆时初瞬外冲触发积分抗饱和 |
| **开环定转角稳态圆周**（$\delta=7.0^\circ, v=76.1\,\text{km/h}$） | **完全相同车辆物理参数**，无外部路径干扰 | **`0.984 g`**（实际圆半径 $R_{\text{eff}}=46.2\,\text{m}$，$\beta=3.12^\circ$） | **`+0.39%`** | **确证为试验入弯协议限制，而非车辆模型抓地力不足** |

## 四、低速侧偏角放大核查、失败/拦截案例与遗留问题（如实记录）

### 4.1 有效车速区间（$v \ge 2.0\,\text{m/s}$）侧偏角与四类正交结果复核
依据 P1 复审意见，在 `braking_phase_metrics` 中新增了 7 项失稳过程指标与四类正交结果分类（`normal_completed / numerical_failure / not_admitted / collision_or_reset` + 独立 `physical_instability`），对重点工况复查如下：

| 工况 | 结果分类 / 物理失稳 | 全段峰值 $\|\beta\|$（对应车速） | 有效区间（$\ge 2\,\text{m/s}$）峰值 $\|\beta\|$ | 失稳首次发生车速 / 持续时长 | 制动段累计航向变化 |
|---|---|---|---|---|---|
| `reference-rwd` 80 km/h (`0.65`, 无 ABS) | `numerical_failure` / **`True`** | `89.82°` (`5.09 m/s`) | **`89.82°`** (`5.09 m/s`) | `15.50 m/s` / `1.858 s` | **`-138.8°`**（真实中高速大甩尾，后于临停 `0.18 m/s` 数值失败） |
| `gr86-kc` 80 km/h (`0.65`, 无 ABS) | `normal_completed` / `False` | `1.71°` (`20.47 m/s`) | `1.71°` (`20.47 m/s`) | 无 / `0.000 s` | `-3.3°`（推头外偏但稳定） |
| `reference-rwd` 60 km/h (`1.00`, 无 ABS) | `normal_completed` / **`True`** | `53.54°` (`1.05 m/s`，含低速放大) | **`45.36°`** (`2.05 m/s`) | `8.43 m/s` / `0.825 s` | **`-47.7°`**（真实旋转甩尾） |
| `reference-rwd` 40 km/h, $R=50$, $\mu=0.3$ | `normal_completed` / **`True`** | `42.21°` (`1.01 m/s`，含低速放大) | **`37.09°`** (`2.01 m/s`) | `7.62 m/s` / `2.575 s` | **`-33.5°`**（真实低附着失稳） |

### 4.2 失败/拦截案例与遗留问题
1. **真实数值求解边界（暂不改求解器、严格隔离记录）**：`reference-rwd` 在 80 km/h, $R=80\,\text{m}, \mu=0.9$ 无 ABS `brake_demand=0.65` 下发生剧烈甩尾后，减速至临停 `v = 0.180 m/s` 时因车身仍带 `-0.25 rad/s` 偏航旋转导致内后轮反转跨越 `0.25 m/s` 静/滚接触边界，底层严格求解器报 `ArithmeticError（残差 1711.98 N）`。结果已按四类口径归为 `numerical_failure`，**绝不将未完成停距作为完整结果，也不与物理失稳混为一谈**；若后续 P2/P3 在正常行驶速度下频发再升级为内核缺陷。
2. **不可行工况初筛拦截（案例 2）**：`80 km/h, R=50 m, μ=0.3`（$v^2/R = 9.88 \ge \mu g = 2.94\,\text{m/s}^2$）在 0 拍直接终止为 `infeasible_precheck`，零制动拍。
3. **无初筛下稳态判据独立拦截（案例 3）**：对 `60 km/h, R=80 m, μ=0.3` 刻意关闭初筛，车辆在 $\mu=0.3$ 路面物理抓地不足而外偏 `41.1 m`，15 s 超时后由稳态判据（`failed_checks=["radius_err", "yaw_rate_err"]`）独立拦截终止为 `steady_state_not_reached`，未进入制动。
4. **低附着近极限可行工况（案例 4）**：`40 km/h, R=50 m, μ=0.3`（$a_y=2.46$ vs $\mu g=2.94\,\text{m/s}^2$）在 `9.45 s` 稳态达标进入紧急制动，停距 `27.69 m`、峰值 $|\beta|=42.21^\circ$（`instability_flag=True`），证明 P1 协议可在低附着极限弯道稳定建立初态。
5. **遗留局限**：
   - `steady_circle_step` 从直线切线瞬时切入极紧高 $g$ 圆周（$>0.80\,g$ 且 $R<50\,\text{m}$）时初瞬外冲较大，若后续有极高侧向加速度紧弯需求需采用“低速入圆再缓增速”模式（本课题候选矩阵 `v∈{40,60,80}, R∈{50,80,120}` 的可行点均在合理范围内，且由稳态判据兜底）；
   - 既有回归 `tests/test_driving_experiment.py::test_direct_commands_share_hardware_in_both_input_modes_and_timeout_is_explicit` 存在 1 项与 `b5a68cb2` 基线相关的失败（`GAME` 与 `SIMULATION` 求解容差有意解耦所致），与 P1 无关，未越权修改。

## 五、验证记账（分别记账）

| 检查项 | 命令 | 结果与证据 |
|---|---|---|
| P1 全部 11 文件 `ruff` | `.\.venv\Scripts\python.exe -m ruff check src/course_coordinates.py ... tools/physics/course_p1_recheck.py` | **通过**（0 错误） |
| P1 专项单测 + 既有试验台全套回归 | `.\.venv\Scripts\python.exe -m pytest -q tests/test_course_p1_protocol.py tests/test_lab_experiment.py tests/test_lab_maneuvers.py tests/test_lab_records.py tests/test_lab_metrics.py tests/test_lab_inputs.py` | **113 passed in 69.97s**（0 failed） |
| 扩展回归（`SIM-FIDELITY-02` + `driving_experiment`） | `.\.venv\Scripts\python.exe -m pytest -q tests/test_driving_experiment.py tests/test_sim_fidelity_02.py` | **9 passed, 1 pre-existing failed**（`SIM-FIDELITY-02` 全通；1 项为 `b5a68cb2` 既有 `GAME/SIMULATION` 容差解耦差异，非 P1 引入） |
| 游戏无头运行时 0/17/23 回归 | `.\.venv\Scripts\python.exe src/main.py --headless --track test --steps 1200 --seed 0/17/23` | **3/3 通过**（游戏运行时零影响） |
| 双车 P1 复测与 GR86 300 ft 归因 | `.\.venv\Scripts\python.exe tools/physics/course_p1_recheck.py` | **通过**；产出 `logs/course-p1/p1_recheck_summary.json` 及 2 张实测图（已人工核图） |

## 六、交接

- 提交状态：P1 改动尚未提交（工作区仍保留未触碰的高速环境素材改动）。
- 下一步：请用户审阅 P1 实验协议、真实时序曲线、失败案例与 GR86 300 ft 归因；确认后按需本地提交 P1 并启动 **P2（统一控制器接口、A/B/C/D 四组公平对照架构及控制周期敏感性验收）**。
