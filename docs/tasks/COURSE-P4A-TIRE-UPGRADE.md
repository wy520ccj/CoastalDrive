# COURSE-P4A-TIRE-UPGRADE M1 Lab 标准 Pacejka 5.2 非圆轮胎升级与基础校核

- 状态：done（已实现 M1 双轮胎物理开关 `isotropic_circle` / `pacejka52`，Game 线默认物理 100% 零侵入，全部六项基础校核、CarSim 六类曲线叠加核对、`tire_substeps=1/2/4` 步长一致性、既有 27 项课程回归及 P3 存档逐位零偏差核验全部通过）
- 基线 commit：`442f74a3`（`P3-EXT` 归档）
- 核心源码变更：
  - 新增 [src/tire_pacejka52.py](../../src/tire_pacejka52.py)：标准 Pacejka Magic Formula 5.2 联合滑移公式（$G_{x\alpha}/G_{y\kappa}$ 加权函数 + 柔性胎体串联接触模型与链式雅可比），参数完整溯源至 CarSim 8.02 `Pac52_101.par`（175/70 R13，声明为工程仿真参照而非实车台架真值）；
  - 修改 [src/vehicle_config.py](../../src/vehicle_config.py)、[src/vehicle_parameters.py](../../src/vehicle_parameters.py)、[src/tire_properties.py](../../src/tire_properties.py)、[src/tire_forces.py](../../src/tire_forces.py)、[src/tire_drivetrain.py](../../src/tire_drivetrain.py)、[src/wheel_dynamics.py](../../src/wheel_dynamics.py)、[src/lab_experiment.py](../../src/lab_experiment.py)：增加 `tire_model` 显式正交开关（`VehicleConfig.tire_model` 永久默认 `"isotropic_circle"` 保护 Game 线与历史配置；提供 `LAB_DEFAULT_TIRE_MODEL = "pacejka52"` 及 `LabOptions.tire_model` 供 Lab 一键切换）。
- 验证脚本与测试：[course_p4a_tire_validation.py](../../tools/physics/course_p4a_tire_validation.py)、[test_course_p4a_tire.py](../../tests/test_course_p4a_tire.py)
- 原始证据与实图（冻结落盘于 `logs/course-p4-tire/`）：
  - [p4a_tire_validation.json](../../logs/course-p4-tire/p4a_tire_validation.json)
  - [01_pac52_six_curves_parity.png](../../logs/course-p4-tire/01_pac52_six_curves_parity.png)
  - [02_vehicle_checks_and_substeps.png](../../logs/course-p4-tire/02_vehicle_checks_and_substeps.png)

---

## 一、六类轮胎曲线与 CarSim `Pac52_101.par` 逐位核对结果

在标称载荷 $F_{z0} = 4100\,\text{N}$、标称平均附着 $\mu_{\text{nom}} = 0.9675$（对应 $LMUX = LMUY = 1.0$）下核对：

| 校核项目 | 实测指标 | 结论 |
|---|---|---|
| 纯纵滑 $F_x(\kappa)$ 与 CarSim `Pac52_101.par` 最大误差 | **`0.0 N`**（奇对称误差 `3.64e-12 N`） | 逐位重合 |
| 纯侧偏 $F_y(\alpha)$ 与 CarSim `Pac52_101.par` 最大误差 | **`0.0 N`**（奇对称误差 `2.90e-12 N`） | 逐位重合 |
| 联合滑移 $F_x(\kappa|\alpha), F_y(\alpha|\kappa)$ 最大误差 | **`0.0 N`** | 逐位重合 |
| 零滑移刚度相对误差（$K_x / K_y$） | `1.25e-6` / `2.35e-7` | 解析一致 |
| 纵横向各向异性比 $\mu_x/\mu_y$ | 实测 **`1.1500`**（标称 `1.15`，$F_{x,\text{peak}}=4243.5\,\text{N}$, $F_{y,\text{peak}}=3690.0\,\text{N}$） | 真实非圆椭圆 |
| 抱死掉力特性（$\kappa=-1$ 相对峰值） | **`-25.32%`**（原各向同性正圆仅 `-9.36%`） | 显著补齐物理真实度 |
| $\alpha=6^\circ$ 侧向力保持率（$\kappa=-0.08 \to -1.0$） | `94.76%` → `16.78%` | 抱死侧偏失稳机理清晰 |
| 轮荷次线性敏感度（$F_z: 1200 \to 7000\,\text{N}$） | $\mu_x(F_z)$ 与 $\mu_y(F_z)$ 均严格单调递减 | 符合真实橡胶特性 |

---

## 二、M1 三维整车校核与 `tire_substeps` 步长一致性

1. **纵/横向载荷转移与运动学一致性（`reference-rwd`, `pacejka52`）**：
   - 直线制动（`80 km/h, μ=0.6, ABS`）：总轮荷守恒 `1.0009 mg`，前轴载荷转移相对解析理论误差 **`0.33%`**；
   - 稳态定圆（`R=80 m, μ=0.9`, `40 / 60 km/h`）：总轮荷守恒 `1.0000 mg`，横摆率与侧向加速度运动学误差 **`0.20%–2.62%`**，内外侧载荷转移差相对误差 **`3.04%–3.09%`**。
2. **80-0 km/h 直线制动对照（原正圆 vs 新 Pacejka 5.2）**：
   - `μ=0.3`：正圆 无ABS `105.93 m` / ABS `85.87 m`；Pac52 无ABS **`116.05 m`** / ABS **`87.65 m`**（ABS 缩短 `-24.5%`）；
   - `μ=0.6`：正圆 无ABS `47.81 m` / ABS `43.01 m`；Pac52 无ABS **`53.45 m`** / ABS **`40.56 m`**（ABS 缩短 `-24.1%`）；
   - `μ=0.9`：正圆 无ABS `30.39 m` / ABS `29.99 m`；Pac52 无ABS `30.99 m` / ABS **`29.71 m`**。
3. **120 Hz 步长收敛性检查（`tire_substeps = 1 / 2 / 4`）**：
   - 直线制动 `80/μ0.6/ABS`：`40.489 / 40.560 / 40.593 m`（`sub=2` vs `sub=4` 偏差 `0.08%`）；
   - 弯道制动 `70/R80/μ0.6/D`：停距 `40.273 / 40.303 / 40.316 m`（偏差 `0.03%`），峰值 $|\beta|$ `1.929° / 1.873° / 1.844°`，横摆 RMSE `0.02729 / 0.02721 / 0.02716 rad/s`，默认 `tire_substeps=2` 无数值振荡。

---

## 三、历史基线零偏差回归与自动化验证

- **切回 `isotropic_circle` 逐位复现 P3 存档**：`ref_60_R80_mu06_d100 / D` 实测 `onset_sha256_exact_match = True`，停距差 **`0.0 m`**、峰值 $|\beta|$ 差 **`0.0°`**、横摆 RMSE 差 **`0.0 rad/s`**。
- **自动化验证**：
  - `ruff check` 全部 10 份 P4-A 文件：`0` 错误；
  - 新增单测 `pytest -q tests/test_course_p4a_tire.py`：**4 passed**；
  - 既有基线回归 `pytest -q tests/test_course_model_validation.py tests/test_course_p1_protocol.py tests/test_course_p2_controllers.py tests/test_course_p3_batch.py tests/test_vehicle_parameters.py`：**27 passed**。
