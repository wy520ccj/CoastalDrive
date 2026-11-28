# COURSE-P4C-SOFT-ELLIPSE-CTRL 控制器 `v4.0` 升级：各向异性软约束协调分配与全量对照

- 状态：done（已实现并冻结 `course-ctrl-v4.0 (ellipse_soft)`，完整保留冻结 `course-ctrl-v3.0 (circle_hard)` 零改动；在 M1 原正圆、M1 新 Pacejka 5.2 非圆、M2 CarSim `Pac52_101.par` 三套物理对象上完成 12 组常规留出/低速弱激励 + 10 组 `P3-EXT` 极端工况 + 首次 P4-B 观测器真闭环联调对比）
- 基线 commit：`b4d787d7`（P4-B 文献级在线状态与分轮 $\hat{\mu}_i$ 观测器）
- 核心源码与测试：
  - 修改 [src/chassis_controllers.py](../../src/chassis_controllers.py)：新增 `constraint_form="ellipse_soft"`、`V4_CONTROLLER_PARAMS`、`solve_soft_box_qp_4`、`compute_anisotropic_soft_ellipse_limits`、低激励温和死区、对开路面不对称基准平滑抑制、分轮 $\hat{\mu}_i$ 原生 ABS/椭圆输入及 `feedback_source="observer"` 直连；
  - 修改 [src/tire_drivetrain.py](../../src/tire_drivetrain.py)：针对 `use_pacejka52` 临停强耦合点放宽迭代次数上限（`20 → 35` 轮）并在 `brake_error >= brake_tol` 时触发联合接触修正，**不放宽任何力学/制动残差容差门槛且零触碰 `isotropic_circle` 原路**；
  - 新增单测 [tests/test_course_p4c_v4.py](../../tests/test_course_p4c_v4.py) 与评测脚本 [tools/physics/course_p4c_v4_eval.py](../../tools/physics/course_p4c_v4_eval.py)。
- 原始证据与实图（冻结落盘于 `logs/course-p4-ctrl/`）：
  - [p4c_v4_summary.json](../../logs/course-p4-ctrl/p4c_v4_summary.json)、[p4c_regular.csv](../../logs/course-p4-ctrl/p4c_regular.csv)、[p4c_extreme.csv](../../logs/course-p4-ctrl/p4c_extreme.csv)
  - [01_v3_vs_v4_regular_and_low_exc.png](../../logs/course-p4-ctrl/01_v3_vs_v4_regular_and_low_exc.png)
  - [02_v3_vs_v4_extreme_p3ext.png](../../logs/course-p4-ctrl/02_v3_vs_v4_extreme_p3ext.png)

---

## 一、`v3.0 (circle_hard)` → `v4.0 (ellipse_soft)` 四项定向算法升级

| 针对 P3 / P3-EXT 暴露短板 | `v4.0 (ellipse_soft)` 冻结方案（`V4_CONTROLLER_PARAMS`） |
|---|---|
| 1. 正圆摩擦上限低估非圆胎纵向峰值 | 由 `tire_grip_xy` / 各向异性比精确给出各轮独立 $(D_{x,i}, D_{y,i})$ 构成各向异性摩擦椭圆 |
| 2. `E4` 急打避险硬零底截断致停距翻倍 | 引入失稳风险因子 $\rho_{\text{stab}}(\beta, r-r_{\text{ref}})\in[0,1]$：低风险保留应急保底走廊 $0.78\,\eta D_{x,i}$ 与轻度软松弛惩罚（`w_s_base=0.03`，与制动追踪同尺度归一），高风险 $\rho_{\text{stab}}\to 1$ 平滑收紧至硬保险下限 `soft_floor_min_ratio=0.25`（P4-C.6 修复，配合 `w_s_high=8.0` 严格约束并彻底杜绝全零制动死锁）；同时在 `feedback_source="observer"` 下按 $D_y / \bar{D}$ 将观测器各向同性 Dugoff $\hat{F}_y$ 对齐至非圆胎横向半轴口径；通过 4 维严格凸分段二次求解器 `solve_soft_box_qp_4` 求全局唯一最优（KKT $< 10^{-8}$） |
| 3. 低速弱激励区微弱横摆过调 | 在 $|\beta| < 1.5^\circ$ 时施加 $0.0015\,\text{rad/s}$ 温和横摆死区 |
| 4. 分轮 $\hat{\mu}_i$ 与对开基准冲突 | `ControllerInput.wheel_mu` + 分轮 `ABSSlipLimiter`；仅当 `speed >= abs_min_speed_mps (1.5 m/s)` 且同轴左右附着差 $>0.15$ 时平滑抑制由对开不对称附着引入的有害偏航 `mz_base`（均质弯道 100% 保留外侧增载稳定力矩；低速 `< 1.5 m/s` 临停段直通 `mz_base = mz_raw`，P4-C.6 修复消除对开临停卡滞） |

---

## 二、冻结零调参对照实测结果（三物理对象 × 常规留出 + 10 组极端工况）

### 2.1 常规留出与低速弱激励对照集（12 组）

| 物理对象 | 策略 | 正常停车 | 失稳数 | 均值停距 (m) | 均值有效 $\|\beta\|_{\max}$ (deg) | 均值横摆 RMSE (rad/s) |
|---|---|---:|---:|---:|---:|---:|
| **M1 原正圆（低速弱激励 4 例）** | C 传统 | 4/4 | 0 | 17.59 | 0.69 | 0.01357 |
| | D_v3.0 | 4/4 | 0 | 17.62 | 0.57 | 0.00373 |
| | **D_v4.0** | **4/4** | **0** | **17.62** | **0.57** | **0.00370** |
| **M1 新 Pacejka 5.2（12 留出）** | C 传统 | 11/12（1 临停数值失败） | 0 | 28.53 | 1.72 | 0.02426 |
| | D_v3.0 | 12/12 | 0 | 28.82 | 1.09 | 0.01262 |
| | **D_v4.0** | **12/12** | **0** | **27.71 (-1.11 m)** | **1.11** | **0.01282** |
| **M2 CarSim Pac5.2（12 留出）** | C 传统 | 12/12 | 0 | 26.81 | 1.51 | 0.02695 |
| | D_v3.0 | 12/12 | 0 | 29.58 | 1.07 | 0.00933 |
| | **D_v4.0** | **12/12** | **0** | **28.22 (-1.36 m)** | **1.09** | **0.00957** |

### 2.2 `P3-EXT` 10 组极端弯道制动工况汇总与重点案例

| 物理对象 | 策略 | 失稳数 | 均值停距 (m) | 均值 $\|\beta\|_{\max}$ (deg) | 均值横摆 RMSE (rad/s) |
|---|---|---:|---:|---:|---:|
| **M1 新 Pacejka 5.2（10 组）** | C 传统 | **5/10** | 60.81 | 24.84 | 0.2652 |
| | D_v3.0 | **0/10** | 62.10 | 4.63 | 0.0507 |
| | **D_v4.0** | **0/10** | **56.52 (-5.58 m / -9.0%)** | 5.36 | 0.0568 |
| **M2 CarSim Pac5.2（10 组）** | C 传统 | **6/10** | 59.98 | 37.89 | 0.3239 |
| | D_v3.0 | **1/10** | 69.67 | 4.91 | 0.0587 |
| | **D_v4.0** | **1/10** | **62.86 (-6.81 m / -9.8%)** | 5.86 | 0.0661 |

- **定向攻克 `E4` 弯中急打避险停距翻倍**：
  - `E4_evade_tighten`：M1 `D_v3` `43.32 m` → **`D_v4` `34.35 m`（`-8.97 m / -20.7%`，`|\beta|=3.39°`）**；M2 `D_v3` `48.41 m` → **`D_v4` `32.85 m`（`-15.56 m / -32.1%`，`|\beta|=3.06°`）**；
  - `E4_evade_counter`：M1 `47.24 → 39.87 m (-7.37 m)`；M2 `55.55 → 41.74 m (-13.81 m)`。
- **陡坡下坡与附着骤降同步提效**：
  - `E1_downhill_10_wet`：M1 `50.31 → 44.68 m (-5.63 m)` 且横摆 RMSE 降 `0.0272 → 0.0239`；M2 `49.17 → 44.14 m (-5.03 m)` 且横摆 RMSE 降 `0.0180 → 0.0126`；
  - `E2_mudrop_80_aware`：M1 `107.93 → 81.48 m (-26.45 m)`；M2 `146.69 → 96.07 m (-50.62 m)`（`|\beta|=4.06°`）。

---

## 三、P4-B 观测器 + P4-C `v4.0` 首次真闭环联调预览与诚实权衡（含 P4-C.5 审计精修）

1. **三正交开关收口与公平口径对账（P4-C.5 精修）**：
   - `LabExperiment`（`src/lab_experiment.py`）已原生收口 `feedback_source ∈ ("truth", "blind", "observer", "sensor_ekf")`、`controller_version ∈ ("v3.0", "v4.0")` 与 `tire_model ∈ ("pacejka52", "isotropic_circle")`，外部脚本不再手写观测器 `while` 胶水；
   - `E3_split_outer_wet_aware` 明确区分“标量均 $\mu$（与 `D_v3` 完全同信息）”与“分轮 $\mu_i$”双口径：**同信息标量均 $\mu$ 下，`D_v4_scalar_mu` 停距显著短于 `D_v3`**（M1 `62.66 m` vs `D_v3` `88.2 m`；M2 `69.73 m` vs `D_v3` `74.41 m`，缩短 `-4.68 m`）；
   - `v4.0` 对开路面 `mz_base` 改为转向方向物理区分（外侧踩水诱发过转方向衰减 `75%` 防甩尾、内侧踩水良性稳定方向仅限幅 `25%` 保留外侧干路减速能力），彻底消除 M2 闭环 `time_limit`。
2. **P4-B 观测器 + `v4.0` 真闭环全部无超时完成（含真实车规噪声 + $\pm 10\%$ 压力误差 + Dugoff $\neq$ Pac5.2 失配）**：
   - **M1 新 Pacejka 5.2（3/3 全部稳态刹停、0 失稳）**：
     - `E2_mudrop_80_blind + OBS`：经观测器相位对齐与下冲抑制修复后，由原 `37.7°` 失控大幅改善为 **`95.42 m` 稳态刹停、$|\beta|=6.82^\circ$、横摆 RMSE `0.0462 rad/s`**；
     - `E3_split_outer_wet_blind + OBS`：**`95.52 m` 刹停、$|\beta|=5.33^\circ$、横摆 `0.0473 rad/s`**（传统 `C` 组 `90.0°` 甩尾失控）；
     - `E3_split_inner_wet_blind + OBS`：**`82.59 m` 刹停、$|\beta|=1.86^\circ$、横摆 `0.1091 rad/s`**。
   - **M2 CarSim Pac5.2（0 `time_limit`）**：
     - `E3_split_outer_wet_blind + OBS`：消除原 `22 s` 超时，稳稳刹停于 **`143.71 m`、$|\beta|=5.01^\circ$、横摆 `0.0630 rad/s`**；
     - `E3_split_inner_wet_blind + OBS`：**`87.57 m` 刹停、$|\beta|=2.06^\circ$、横摆 `0.0993 rad/s`**；
     - `E2_mudrop_80_blind + OBS`：峰值 $|\beta|$ 由原 `32.6°` 降至 **`22.38°`**、横摆 RMSE `0.0446 rad/s`（M2 80 km/h 干转冰 0.9→0.3 骤降受 `~167 ms` 收敛滞后与四轮同滑移纵速估计耦合影响，仍超过 `15°` 阈值，如实记录物理极限归因）。
3. **诚实权衡与残留边界**：
   - `v4.0` 收回 `5.6–6.8 m` 极端停距与 `1.1–1.4 m` 常规停距代价的同时，在高风险极端工况上均值峰值 $|\beta|$ 与横摆 RMSE 相对极保守硬截断的 `v3.0` 温和回调了 `+0.7°–0.9°` 与 `+0.006–0.008 rad/s`（仍保持 M1 `0/10` 失稳率与较 `C` 组 `-78%` 横摆降幅）；
   - `M1_pacejka52` 常规 `reg_low_40_R120_mu06_d100 / C` 在临停 `0.34 m/s` 处出现 1 次隐式制动容差 `1.9e-8 Nm > 1e-9 Nm` 数值失败（`D_v3` 与 `D_v4` 均为 `12/12` 零失败），按纪律未放宽精度门槛、如实留存。

---

## 四、自动化验证

- `ruff check src/lab_experiment.py src/lab_state_estimator.py src/chassis_controllers.py tests/test_course_p4b_observer.py tests/test_course_p4c_v4.py tools/physics/course_p4b_observer_eval.py tools/physics/course_p4c_v4_eval.py`：`0` 错误；
- P4-C.6 定点修复与回归核验（不触碰冻结 `v3.0 / circle_hard`）：
  1. `ControllerParams.soft_floor_min_ratio = 0.25` 为高风险区保留非零硬保险走廊下限，彻底消除 `fx_ell = 0` 与 `risk_stab = 1.0` 重叠时的全零制动死锁；
  2. `compute_anisotropic_soft_ellipse_limits` 在 `feedback_source == "observer"` 时按 $D_y / \bar{D}$ 对齐各向同性 Dugoff 侧向力至非圆胎横向半轴口径（各向同性胎自动退化为 `1.0`）；
  3. `allocate_coordinated_d` 对开 `mz_base` 抑制门控限定于 `speed_mps >= abs_min_speed_mps (1.5 m/s)`，消除低速临停卡滞；
  4. 新增 `tests/test_course_p4c_v4.py` 定向回归单测（`11 passed`），并在 P4-D 全量 324 项中复核 `v3.0` 结果逐位不变、M1/M2 三档闭环全部 `7/7` 正常停车且 `0` 失稳、`0` 超时（详见 [COURSE-P4D-DEEP-EVAL.md](./COURSE-P4D-DEEP-EVAL.md)）。
