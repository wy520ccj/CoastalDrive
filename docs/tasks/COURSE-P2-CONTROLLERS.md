# COURSE-P2-CONTROLLERS 统一控制器接口、A/B/C/D 公平对照架构与控制周期验收

- 状态：done（P2 专项单测、P1+P2 回归、6 组四策略公平对照、控制周期敏感性与真值/EKF 对比全部通过，待用户审阅后进入 P3）
- 基线 commit：`83512dfe`（P1 收口提交）
- 所属阶段/前置：Lab 线课程主线 P2（前置 P0 `3d133fe3`、P1 `83512dfe`）
- 车型方案：一主一辅（主车 `reference-rwd` 4 组工况 + 同车 $\beta_{\text{brake}}$ 控制变量对照；辅车 `gr86-2022-kc-calibrated` 跨车型验证）

## 一、修改原因与逐文件改动说明

依据规划第 5.4 / 6.3 节与 P0/P1 审阅要求，建立一套**无底层隐藏控制干扰、上层完全同源、仅底层分配策略存在有意差异**的 A/B/C/D 四组公平对照架构，严格区分理想仿真真值反馈与传感器 EKF 估计反馈，并完成 P0 遗留的“控制周期敏感性”验收项：

| 文件 | 操作 | 改动说明与边界 |
|---|---|---|
| [src/chassis_controllers.py](../../src/chassis_controllers.py) | 新增 | 统一 ISO 8855 口径底盘控制模块：<br>1. `extract_controller_input`：严格分离 `truth`（标注 `uses_ideal_tire_force_truth=True`）与 `sensor_ekf`（仅读 EKF 运动量、轮速编码器与标称参数，按准静态载荷转移估算 $\hat{F}_z$、按 IMU 横向加速度载荷比估算 $\hat{F}_y$，严禁偷读真值轮荷/侧向力/路面 $\mu$）；<br>2. `compute_2dof_reference`：带附着极限的 2-DOF 参考横摆角速度模型（A/B/C/D 全记录，统一计算横摆率 RMSE）；<br>3. `compute_dyc_desired_moment`：C 与 D 完全共享的上层横摆角速度 + 质心侧偏角 DYC 期望力矩计算；<br>4. `ABSSlipLimiter`：B、C、D 完全共享的滑移率限幅模块（目标滑移率随估计 $\mu$ 适度自适应，呼应 P0 发现的低附着小峰值滑移率）；<br>5. `allocate_non_coordinated_c`（最小范数对称力臂叠加 + 独立 ABS 限压，非故意削弱）与 `allocate_coordinated_d`（基于各轮剩余摩擦圆能力 $|F_{x,i}|_{\max}$ 与共享 ABS 上限的 4 维箱式约束二次规划 `solve_box_qp_4`）；<br>6. `CourseBrakingController` 支持可配置 `control_step_multiple`（120/60/40/20 Hz 零阶保持）与完整内部遥测输出 |
| [src/lab_experiment.py](../../src/lab_experiment.py) | 最小接线 | ① 支持 `controller_mode="course_A/B/C/D"` 便捷构造；② 在 `sensor_ekf` 模式下向 `CourseBrakingController` 显式传递 `ChassisEstimate`（包括 `brake_latch` 重置拍），确保无真值泄漏 |
| [tests/test_course_p2_controllers.py](../../tests/test_course_p2_controllers.py) | 新增 | 5 组核心公平性与隔离单测：4 维箱式 QP KKT 精度、A 组与原常规制动一致且底层原生 ABS/ESC/TCS 零介入、C 与 D 同快照上层 `r_ref/mz_des/u_abs` 逐位一致、污染真值后 `sensor_ekf` 零泄漏断言、四组同初始态 SHA-256 与 40 Hz ZOH 控制周期验证 |
| [tools/physics/course_p2_eval.py](../../tools/physics/course_p2_eval.py) | 新增 | P2 无头公平对照评估脚本：运行 6 组场景 × A/B/C/D、120/60/40/20 Hz 控制周期敏感性与 `truth` vs `sensor_ekf` 对比，输出 `logs/course-p2/p2_eval_summary.json`、`p2_comparison.csv` 及 2 组实测图 |
| [docs/tasks/COURSE-P2-CONTROLLERS.md](COURSE-P2-CONTROLLERS.md) | 新增 | 本验收报告 |

> **未触碰范围**：物理求解器与 C 内核、游戏线与未提交高速环境素材、`prototypes/`。

## 二、公平对照协议核验

- **零隐藏干预**：全部 4 组策略运行时均强制 `plant.abs_enabled = False, esc_enabled = False, tcs_enabled = False`，所有指令统一经过同一 `Brakes(response_time=0.025 s)` 执行器滞后；单测断言 `strategy="A"` 与原生无控踏板制动停距误差 `< 1e-9`。
- **制动初态逐位一致**：6 组工况的 A/B/C/D 四组运行全部通过 `brake_onset_state_sha256` 逐位一致核验（`all_onset_identical = true`）。
- **C 与 D 上层完全同源**：单测断言同一快照输入下 C 与 D 算出的 `r_ref_radps`、`yaw_err_radps`、`mz_des_nm` 与四轮 `u_abs` 逐位相等，唯一差异在底层分配算法。
- **不预设 D 组全面最优**：下文如实保留 D 组为换取横向稳定与零 ABS–DYC 冲突而付出制动距离延长的全部权衡数据。

## 三、实测结果（`logs/course-p2/p2_comparison.csv` & `p2_eval_summary.json`）

时序与对比图：[01_abcd_mu06_60kph.png](../../logs/course-p2/01_abcd_mu06_60kph.png)、[02_control_period_and_ekf.png](../../logs/course-p2/02_control_period_and_ekf.png)（均已读图核验）。

### 3.1 六组场景 A/B/C/D 四组公平对照（120 Hz，理想真值反馈 `truth`）

| 场景 | 策略 | 结果分类 / 物理失稳 | 停距 (m) | MFDD (m/s²) | 有效区间($\ge 2\text{ m/s}$)峰值 $\|\beta\|$ | 横摆 RMSE (rad/s) | 累计航向变化 | ABS–DYC 冲突拍数 |
|---|---|---|---|---|---|---|---|---|
| **主车 60 km/h, R80, μ0.6** (`d=1.0`) | A | `normal_completed` / **`True`** | `27.48` | `5.08` | **`22.23°`** | `0.0287` | `-17.6°` | `0` |
| | B | `normal_completed` / `False` | `31.55` | `4.49` | `1.44°` | `0.0154` | `-22.9°` | `0` |
| | C | `normal_completed` / `False` | `31.67` | `4.47` | `1.47°` | **`0.0146`** | `-22.8°` | **`401`** |
| | D | `normal_completed` / `False` | `32.73` | `4.70` | **`1.43°`** | `0.0291` | `-29.1°` | **`0`** |
| **主车 60 km/h, R80, μ0.9** (`d=1.0`) | A | `normal_completed` / **`True`** | `17.70` | `8.08` | **`45.36°`** | `0.3302` | `-47.7°` | `0` |
| | B | `normal_completed` / `False` | `17.95` | `8.16` | `1.09°` | `0.0107` | `-13.1°` | `0` |
| | C | `normal_completed` / `False` | `17.91` | `8.14` | `1.15°` | **`0.0110`** | `-13.4°` | **`197`** |
| | D | `normal_completed` / `False` | `21.27` | `6.96` | `1.36°` | `0.0478` | `-20.6°` | **`0`** |
| **主车 40 km/h, R50, μ0.3** (`d=1.0`) | A | `normal_completed` / **`True`** | `27.69` | `2.21` | **`37.09°`** | `0.0255` | `-33.5°` | `0` |
| | B | `normal_completed` / `False` | `28.47` | `2.21` | `1.79°` | `0.0078` | `-34.3°` | `0` |
| | C | `normal_completed` / `False` | `28.49` | `2.21` | `1.74°` | `0.0086` | `-34.8°` | **`522`** |
| | D | `normal_completed` / `False` | `31.66` | `2.40` | **`1.32°`** | **`0.0043`** | `-39.6°` | **`0`** |
| **主车 80 km/h, R80, μ0.9** (`d=0.65`) | A | `numerical_failure` / **`True`** | —（临停失败） | — | **`89.82°`** | `0.7022` | `-138.8°` | `0` |
| | B | `normal_completed` / `False` | `42.06` | `5.91` | `9.48°` | `0.1834` | `-64.9°` | `0` |
| | C | `normal_completed` / `False` | **`39.15`** | `6.53` | `8.52°` | `0.1504` | `-54.8°` | `0` |
| | D | `normal_completed` / `False` | `54.10` | `5.32` | **`3.89°`** | **`0.0623`** | `-55.9°` | `0` |
| **辅车 GR86 60 km/h, R80, μ0.6** | A | `normal_completed` / **`True`** | `27.59` | `5.05` | **`16.40°`** | `0.0529` | `-12.2°` | `0` |
| | B | `normal_completed` / `False` | `31.46` | `4.46` | `1.18°` | `0.0200` | `-22.6°` | `0` |
| | C | `normal_completed` / `False` | `31.43` | `4.47` | **`1.08°`** | `0.0200` | `-22.4°` | **`402`** |
| | D | `normal_completed` / `False` | **`30.55`** | **`4.90`** | `1.09°` | **`0.0122`** | `-25.5°` | **`0`** |
| **同车控制变量：主车 $\beta=0.70$** (`60, R80, μ0.6`) | A | `normal_completed` / `False` | `27.38` | `5.09` | `12.96°`（对比 $\beta=0.60$ 的 `22.23°`） | `0.0649` | `-10.2°` | `0` |
| | B | `normal_completed` / `False` | `29.43` | `4.85` | `1.44°` | `0.0164` | `-21.6°` | `0` |
| | C | `normal_completed` / `False` | `29.47` | `4.84` | `1.49°` | `0.0171` | `-21.6°` | **`376`** |
| | D | `normal_completed` / `False` | `32.72` | `4.70` | `1.43°` | `0.0291` | `-29.0°` | **`0`** |

**关键物理与控制权衡分析（客观呈现优势与代价）**：
1. **ABS–DYC 冲突实证**：在全部紧急制动工况下，C 组均出现大量 ABS–DYC 冲突（`197–522` 拍，占制动全程大部分时间，横摆率呈现明显高频切换抖动），而 D 组因在分配前已将联合附着约束与 ABS 上限纳入统一约束箱，冲突拍数降至 **`0`**，横摆率曲线平滑无抖动。
2. **制动距离与稳定性的真实权衡**：
   - 在高强弯道制动（`80 km/h, μ=0.9, d=0.65`）中，D 组相对 C 组将有效区间峰值 $|\beta|$ 从 `8.52°` 压低至 **`3.89°`（-54%）**、横摆 RMSE 从 `0.150` 压低至 **`0.062 rad/s`（-59%）**，代价是停距由 `39.15 m` 增至 `54.10 m`（保守的 `0.92` 摩擦圆裕度主动放弃部分纵向制动力以换取横向稳定）；
   - 在 `60 km/h, μ=0.9` 中，由于 B/C 已能维持 $|\beta|\approx 1.1^\circ$，D 组 `0.92` 裕度反而带来 `+3.37 m` 停距代价与略高的稳态横摆偏移；而在辅车 `GR86`（`60 km/h, μ=0.6`）上，D 组同时实现了更短停距（`30.55 vs 31.43 m`）、更低横摆 RMSE（`0.0122 vs 0.0200`）与零冲突。
3. **同车型制动力分配控制变量**：仅将主车 `front_brake_share` 由 `0.60` 改为 `0.70`（其余参数完全不变），A 组有效区间峰值 $|\beta|$ 即由 `22.23°` 降至 `12.96°`（由失稳转为未失稳），独立证实了前后轴先抱死顺序对弯道制动稳定性的决定性作用。

### 3.2 控制周期敏感性验收（P0 遗留第 4 项：主车 60 km/h, $R=80\,\text{m}, \mu=0.6$）

| 控制频率（周期） | C 停距 (m) | C 有效 $\|\beta\|$ | C 横摆 RMSE | C 冲突拍数 | D 停距 (m) | D 有效 $\|\beta\|$ | D 横摆 RMSE |
|---|---|---|---|---|---|---|---|
| `120 Hz` (`8.33 ms`) | `31.672` | `1.47°` | `0.0146` | `401` | `32.726` | `1.43°` | `0.0291` |
| `60 Hz` (`16.67 ms`) | `31.302` | `1.58°` | `0.0161` | `398` | `32.760` | `1.45°` | `0.0291` |
| `40 Hz` (`25.00 ms`) | `31.584` | `1.45°` | **`0.0211`** | `405` | `32.796` | `1.48°` | `0.0291` |
| `20 Hz` (`50.00 ms`) | **`32.866`** | **`1.84°`** | `0.0168` | **`432`** | `32.902` | `1.55°` | `0.0293` |

- **结论**：对于本课题代表性弯道制动工况，`120 Hz`（`8.33 ms`）控制周期满足 C 与 D 的稳定性与精度需求；D 组因无频繁切换冲突在 `120→20 Hz` 间变化平滑（停距仅 `+0.54%`），而 C 组在 `40 Hz` 以下开始出现横摆 RMSE 跃升（`+44%`）与 `20 Hz` 下停距延长（`+1.19 m`）及冲突加剧。

### 3.3 理想真值反馈 vs 传感器 EKF 估计反馈（主车 60 km/h, $R=80\,\text{m}, \mu=0.6$）

| 组合 | 结果分类 / 物理失稳 | 停距 (m) | 有效区间峰值 $\|\beta\|$ | 横摆 RMSE (rad/s) | 冲突拍数 |
|---|---|---|---|---|---|
| `C_truth`（理想真值假设） | `normal_completed` / `False` | `31.672` | `1.47°` | `0.0146` | `401` |
| `C_ekf`（IMU+轮速+GNSS EKF） | `normal_completed` / `False` | `31.230` | `1.36°` | `0.0157` | `399` |
| `D_truth`（理想真值假设） | `normal_completed` / `False` | `32.726` | `1.43°` | `0.0291` | `0` |
| `D_ekf`（IMU+轮速+GNSS EKF） | `normal_completed` / `False` | `33.725` | `0.97°` | `0.0082` | `0` |

- **关键工程发现**：初期尝试在 `sensor_ekf` 中以 $\hat{\beta}\to C_y\hat{\alpha}$ 估算单轮侧向力时，EKF 的微小侧偏角误差被侧偏刚度放大导致剩余附着塌陷（`D_ekf` 未能在 12 s 内刹停）；改为标准工程方案（由 IMU $a_y$ 按估算轮荷比例分配 $\hat{F}_{y,i}$）后，`D_ekf` 稳定停稳（停距较 `D_truth` 保守 `+1.00 m`，同时零真值泄漏经单测污染断言验证）。

## 四、验证记账与遗留观察

| 检查项 | 命令 | 结果 |
|---|---|---|
| P2 全部 4 份代码文件 `ruff` | `.\.venv\Scripts\python.exe -m ruff check src/chassis_controllers.py src/lab_experiment.py tests/test_course_p2_controllers.py tools/physics/course_p2_eval.py` | **通过**（0 错误） |
| P2 + P1 自动化单测 | `.\.venv\Scripts\python.exe -m pytest -q tests/test_course_p2_controllers.py tests/test_course_p1_protocol.py` | **13 passed in 50.94s** |
| P2 多工况 + 控制周期 + EKF 评估 | `.\.venv\Scripts\python.exe tools/physics/course_p2_eval.py` | **通过**；产出 `logs/course-p2/` 完整 JSON/CSV/图件，`all_onset_identical=true` |

- **遗留观察（供 P3 重点追踪）**：
  1. 全部 24 组 B/C/D 仿真与全部控制周期/EKF 试验均正常停稳（**未在任何 B/C/D 或正常车速区间出现数值求解失败**），仅 A 组 80 km/h 极端甩尾临停 `0.18 m/s` 维持已知 `numerical_failure`；
  2. D 组在 `coord_friction_margin = 0.92` 下于高附着（$\mu=0.9$）与高强弯道下呈现出清晰的“停距延长换取横向稳定”权衡，后续 P3 全工况矩阵应客观统计每组工况下的权衡区间与适用边界，不人为调参掩盖不利工况。

## 五、交接

- 提交状态：P2 改动尚未提交（工作区仍保留未触碰的高速环境素材改动）。
- 下一步：请用户审阅 P2 公平对照结果、控制周期敏感性与 EKF 反馈对比；确认后按需本地提交 P2，并启动 **P3（无头批量工况矩阵、综合统计表、对照图、全量失败/不利工况保留与最小参数失配实验）**。
