# COURSE-P4V-CARSIM-LARGE-SCALE-VERIFY CarSim 8.02 27-DOF 大规模独立验证任务记录

- 状态：`done`（累计完成 **812 次真实 CarSim 8.02 64-bit 27-DOF 多体联合仿真**，覆盖自研平台保真度对标 V1、M3A 孪生车全量 P4-D 复现与 5 种子观测器蒙特卡洛 V2、260 次 4D 全工况网格压测 V3、以及 324 次零调参原厂实车 B-Class Sports RWD / D-Class Sedan FWD 跨车型跨经验胎泛化 V4）
- 联合仿真核心脚本：
  - [carsim_cosim_bridge.py](../../tools/physics/carsim_cosim_bridge.py)
  - [course_carsim_v1_platform_fidelity.py](../../tools/physics/course_carsim_v1_platform_fidelity.py)
  - [course_carsim_large_scale_verify.py](../../tools/physics/course_carsim_large_scale_verify.py)
  - [course_carsim_plot_and_analyze.py](../../tools/physics/course_carsim_plot_and_analyze.py)
- 原始数据与汇总：`logs/course-carsim-verify/`（`v1_platform_fidelity.json`、`carsim_large_scale_summary.json`、`v2_m3a_*.csv`、`v3_m3a_full_grid.csv`、`v4_m3b_*.csv`、`v4_m3c_*.csv`）
- 6 张出版级高清对比图（逐张人工目视核验无压字）：
  - [01_platform_fidelity_parity.png](../../logs/course-carsim-verify/figures/01_platform_fidelity_parity.png)
  - [02_carsim_m3a_generational_matrix.png](../../logs/course-carsim-verify/figures/02_carsim_m3a_generational_matrix.png)
  - [03_carsim_feedback_mc_and_waveforms.png](../../logs/course-carsim-verify/figures/03_carsim_feedback_mc_and_waveforms.png)
  - [04_carsim_actuator_lag_robustness.png](../../logs/course-carsim-verify/figures/04_carsim_actuator_lag_robustness.png)
  - [05_carsim_full_domain_envelope.png](../../logs/course-carsim-verify/figures/05_carsim_full_domain_envelope.png)
  - [06_carsim_cross_vehicle_generalization.png](../../logs/course-carsim-verify/figures/06_carsim_cross_vehicle_generalization.png)
- 完整中文验证报告同步归档于：`../汽车理论/课程作业/01_研究报告与答辩手册/CarSim27DOF大规模独立验证报告_自研平台保真度与算法可靠性.md`

## 核心定量验收摘要

1. **平台保真度（V1 + V2 跨平台配对）**：
   - 直线制动（18 组）：M1 vs CarSim 27-DOF $r = 0.99948$, MAPE `3.27%`, MAE `1.39 m`；M2 vs CarSim 27-DOF $r = 0.99934$, MAPE `3.70%`, MAE `2.05 m`。
   - 定半径稳态回转（6 速）：$a_y$ $r = 0.9911$ (M1) / `0.9998` (M2)，$\Delta F_{z,\text{lat}}$ MAPE `6.71%` / `4.81%`。
   - 阶跃转向瞬态（4 组）：横摆波形 $r = 0.9950\text{–}0.9984$。
   - 110 组弯道制动配对：失稳二分类一致率 `85.45%` (M1) / `93.64%` (M2)，策略排序 Spearman $\rho = 0.90$；`D_v3` / `D_v4` 均值峰值 $|\beta|$ 在三套独立引擎间偏差 $\le 0.2^\circ$。
2. **算法可靠性（V2 + V3，CarSim 27-DOF M3A 共 460 次仿真）**：
   - 极端工况（10 组 E1–E4）：失稳率由 `A/B/C` 的 `50%` 降至 `D_v3` `0%` / `D_v4` `10%`，`D_v4` 均值峰值 $|\beta| = 5.78^\circ$（较 C `-84.6%`）、停距较 `D_v3` 收回 **`-8.29 m`**（`E4_evade_tighten` 收回 `-14.2 m`），ABS–DYC 冲突归零（`0.000 s`）。
   - 三档闭环与 5 种子车规噪声蒙特卡洛（35 次 `observer` 压测）：**`0/35 (0.0%)` 失稳**，均值峰值 $|\beta| = 3.14^\circ$，横摆 RMSE `0.0571` 几乎 100% 追平 `truth` (`0.0580`)；诚实记录 12/35 次低速蠕行触发 22 s 超时的零偏工程边界。
   - 四档执行器时滞（15/0 ms → 150/50 ms）：`D_v4` 全四档 `0/3` 失稳、`0.000 s` 冲突、横摆退化仅 `+4.8%`。
   - 4D 全可行域压测（260/260 停稳）：`D_v4` `0/52 (0.0%)` 失稳、最低横摆 RMSE (`0.0211`)、高侧向层较 `D_v3` 停距缩短 `-2.63 m`。
3. **零调参跨原厂实车/跨经验胎泛化（V4，324 次仿真）**：
   - `M3B` 原厂 B-Class Sports RWD（1140 kg，经验查表胎）：常规 `0%` 失稳（RMSE `-73.7%` vs C），极端较 `D_v3` 停距缩短 `-12.8 m`，恶劣液压下避免 `C` 组 `3/3` 崩溃。
   - `M3C` 原厂 D-Class Sedan FWD（1530 kg 60:40，经验查表胎）：162/162 全停稳，常规 `0%` 失稳（RMSE `-61.2%` vs C），极端停距较 `D_v3` 缩短 `-6.1 m`，观测器闭环 7/7 停稳且均值 `13.19°` 紧贴 `truth (13.15°)`，四档执行器时滞横摆退化仅 `+0.19%`。
   - 诚实记录极端对开路面 `E3` 在未针对不同整车质量/轮距归一化缩放 `soft_floor_ratio` 与 `max_yaw_moment_nm` 时的零调参泛化边界。
