# `fast_solver` — CarSim 级纯 C++20 高速车辆动力学求解引擎

本目录提供一套完全脱离 Python / Panda3D / Bullet 步进开销的 **纯 C++20 双精度（`float64`）车辆动力学求解引擎**，完整保留 34 状态独立簧下四轮非线性隐式求解器、Pacejka 5.2 / 各向同性刷子轮胎模型、有限三维径向胎面接触（含 ISO 8608 C/D 级粗糙路面）、原生 ABS/TCS/ESC 及 7-DOF Course M2 求解器，并内置面向多核 CPU 的动态窃取并行批处理引擎与 120 Hz 外部控制器步进接口。

## 1. 核心架构与加速原理

1. **彻底剥离 Python / Panda3D / Bullet 步进循环（`fast_engine.cpp`、`fast_rigid_body.hpp`、`fast_subsystems.hpp`）**：原参照平台超过 86% 的墙钟耗时用于 Python 封装、数据类拷贝与 Bullet 刚体同步；新引擎在 C++20 中直接以纯双精度推进 6-DOF 簧上刚体、四轮导向点质量、转向/制动液压、动力总成、气动与 ABS/TCS/ESC，并在无 Panda3D 环境下可直接运行。
2. **去 OpenBLAS 调度 + 稀疏跳过 34×34 栈上 LU（`fast_linalg.hpp`、`fast_joint_solver.hpp`）**：用 AVX2/FMA 友好的定长内联矩阵运算与栈上主元 LU 替代小矩阵 OpenBLAS DLL 指针分发；雅可比刷新对第 6–9 列采用单轮局部刷新（4× 减少接触查询），对第 10–33 列采用稀疏代数雅可比（`physics/algebraic_jacobian.hpp`）。
3. **O(1) 空间网格路面索引 + 直接牛顿求根（`fast_spatial_road.hpp`、`physics/road_physics.hpp`、`physics/box_analytic_root.hpp`）**：为 ISO 粗糙路面建立均匀 Y 向 CSR 空间桶索引，替换原有 `math.fsum` Shewchuk 求和、`libm pow` 整数幂与冗余 52 步二分，利用解析导数牛顿求根（实测 D0 全部 119,564 个根 100% 牛顿收敛、0 次回退二分）并直接复用四分之一圈轴向端点（误差 `0.0 m`），将 ISO D0 单拍接触耗时从 `1,911 µs` 压至 `149 µs`（约 12.8× 接触提速）。
4. **逐字节等价的稳态初始化缓存（`reuse_settle`）**：按车辆参数与基础路面附着系数线程安全缓存平地落地稳态，跳过重复的 195 拍初始化（`~12 ms → 0.01 ms`），输出与冷启动逐字节完全一致。
5. **LPT 长作业优先 + 无锁动态窃取 24 核并行批处理（`fast_run_batch`、`fast_run_m2_batch`）**：按工况预计耗时降序派发至原子队列，自动适配 Intel 异构大小核（i9-13900HX 8P+16E / 32 逻辑线程），无 GIL、无子进程冷启动开销。

## 2. 实测性能与精度总览（i9-13900HX，MSVC `/O2 /arch:AVX2 /GL /LTCG /fp:precise`）

以下结果均由 [verify_task3.py](file:///B:/AI%20agent/暑期计算机程序设计/汽车理论/fast_solver/verify_task3.py) 在最新编译的 `fast_engine.dll` 上与原生 `CoastalDrive` `LabExperiment` 现场对照验证，全 10 组工况均无求解失败，所有残差严格满足动量 `< 1e-9 N·s`、轮胎力 `< 1e-5 N`、端口 `< 1e-9 N·m`。

### 2.1 单工况性能与精度对照

| 工况 | 原参照耗时 (s) | 原参照 (ms/tick) | `fast_engine` 冷启动 (s) | `fast_engine` 暖缓存 (s) | `fast_engine` (ms/tick) | 单核提速（冷 / 暖） | 最大车速差 (km/h) | 末位 Y / 制动距离差 (m) | 最大垂向荷载差 (N) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `braking-p52-abs` | 6.134 | 10.517 | 0.0426 | 0.0299 | 0.078 | **143.9× / 205.2×** | 0.00027 | 0.000058 | 0.036 |
| `braking-circle-noabs` | 5.567 | 10.758 | 0.0437 | 0.0300 | 0.083 | **127.4× / 185.3×** | 0.00061 | 0.000114 | 0.122 |
| `step-steer` | 6.629 | 10.423 | 0.0491 | 0.0362 | 0.075 | **135.0× / 183.1×** | 0.00038 | 0.000185 | 0.150 |
| `step-steer-brake` | 5.937 | 11.452 | 0.0505 | 0.0321 | 0.090 | **117.6× / 185.2×** | 0.00077 | 0.000156 | 0.263 |
| `split-braking` | 7.733 | 11.991 | 0.0643 | 0.0481 | 0.095 | **120.3× / 160.7×** | 0.00549 | 0.001337 | 2.757 |
| `ride-bump` | 5.015 | 9.413 | 0.0392 | 0.0206 | 0.057 | **128.1× / 243.2×** | 0.00017 | 0.000013 | 0.022 |
| `iso-C3`（6 s 粗糙路） | 18.421 | 23.409 | 0.1758 | 0.1636 | 0.227 | **104.8× / 112.6×** | 0.00039 | 0.000048 | 0.552 |
| `iso-D0`（6 s 粗糙路） | 19.844 | 25.357 | 0.1944 | 0.1811 | 0.251 | **102.1× / 109.6×** | 0.00042 | 0.000023 | 0.357 |
| `iso-D3`（6 s 粗糙路） | 20.430 | 26.167 | 0.1905 | 0.1797 | 0.249 | **107.3× / 113.7×** | 0.00036 | 0.000008 | 0.753 |
| `cornering-braking` | 5.040 | 11.616 | 0.0391 | 0.0263 | 0.087 | **129.1× / 191.5×** | 0.00121 | 0.000125 | 0.290 |

### 2.2 多核批量扫参吞吐量（24 线程）

| 批量任务 | 线程数 | 总墙钟 (s) | 吞吐（工况/秒） | 实时倍率（仿真秒/墙钟秒） | 相对原参照提速 |
|---|---:|---:|---:|---:|---:|
| 32 工况混合批处理（冷启动） | 24 | 0.356 | 89.95 | 362.1× | **911.0×** |
| 32 工况混合批处理（暖缓存） | 24 | 0.333 | 96.19 | 387.3× | **974.2×** |
| 128 工况 34 状态 ISO 粗糙路扫参 | 24 | 0.951 | 134.59 | 336.5× | **~1,209×** |
| 1,000 工况 7-DOF Course M2 扫参 | 24 | 0.179 | 5,577.29 | 22,309.2× | — |

## 3. 快速构建与验证

在 `B:\AI agent\暑期计算机程序设计\汽车理论` 目录下执行：

```powershell
$labPython = "..\CoastalDrive\.venv\Scripts\python.exe"

# 1. 编译 fast_kernel.dll 与 fast_engine.dll
& $labPython -B fast_solver\build.py

# 2. 运行全套精度对齐与性能验证（10 组工况 + 缓存逐字节检验 + FastSession + 32/128/1000 批量）
& $labPython -B -u fast_solver\verify_task3.py --sweep-reference fast_solver\task3_sweep_reference.json
```

## 4. Python 使用示例

### 4.1 单工况与 24 核并行批量扫参（无需启动 Panda3D/Bullet）

```python
import sys
sys.path.insert(0, r"B:\AI agent\暑期计算机程序设计\汽车理论\fast_solver")
import fast_solver as fs

# 单工况运行
opts = fs.FastOptions(maneuver="braking", speed_kph=100.0, friction=1.1, abs_enabled=True, duration=5.0)
samples, summary = fs.run_scenario(opts)
print(summary["stopping_distance_m"], summary["stepping_seconds"])

# 24 核并行批量扫参
batch_opts = [
    fs.FastOptions(maneuver="iso_rough_road", road_class=rc, seed=s, speed_kph=v, duration=4.0)
    for rc in ("C", "D") for s in range(4) for v in (35.0, 45.0, 60.0)
]
results = fs.run_batch(batch_opts, threads=24)
```

### 4.2 接入自定义外部控制器（120 Hz `FastSession` 步进会话）

适用于在 Python 中接入课程自研 ABS-DYC、MPC、滑模控制或观测器闭环，同时保持底层 34 状态物理求解与三维路面接触全速运行在 C++20：

```python
import fast_solver as fs

opts = fs.FastOptions(maneuver="step_steer_braking", speed_kph=80.0, steering_deg=3.0, duration=4.0)
with fs.FastSession(opts) as sim:
    while not sim.done:
        obs = sim.observation  # 读取当前速度、横摆角速度、质心侧偏角、四轮轮速与法向载荷等
        # 传入自定义四轮制动压力/转向角/油门（或传 None 使用内置工况指令）
        sim.step(steering=3.0, wheel_brakes=(0.8, 0.8, 0.6, 0.6), gear=0, clutch=0.0)
    print(sim.summary)
```

## 5. 目录文件说明

1. [build.py](file:///B:/AI%20agent/暑期计算机程序设计/汽车理论/fast_solver/build.py)：MSVC 编译脚本（生成 `fast_kernel.dll` 与 `fast_engine.dll`）。
2. [fast_engine.hpp](file:///B:/AI%20agent/暑期计算机程序设计/汽车理论/fast_solver/fast_engine.hpp) / [fast_engine.cpp](file:///B:/AI%20agent/暑期计算机程序设计/汽车理论/fast_solver/fast_engine.cpp)：纯 C++20 全闭环引擎、稳态缓存、`FastSession` 会话接口与 24 核 LPT 并行批处理实现。
3. [fast_joint_solver.hpp](file:///B:/AI%20agent/暑期计算机程序设计/汽车理论/fast_solver/fast_joint_solver.hpp)、[fast_linalg.hpp](file:///B:/AI%20agent/暑期计算机程序设计/汽车理论/fast_solver/fast_linalg.hpp)、[fast_spatial_road.hpp](file:///B:/AI%20agent/暑期计算机程序设计/汽车理论/fast_solver/fast_spatial_road.hpp)：34 状态隐式求解核心、定长栈上 LU 与 O(1) 空间网格路面索引。
4. [fast_rigid_body.hpp](file:///B:/AI%20agent/暑期计算机程序设计/汽车理论/fast_solver/fast_rigid_body.hpp)、[fast_subsystems.hpp](file:///B:/AI%20agent/暑期计算机程序设计/汽车理论/fast_solver/fast_subsystems.hpp)、[fast_roads.hpp](file:///B:/AI%20agent/暑期计算机程序设计/汽车理论/fast_solver/fast_roads.hpp)、[fast_maneuvers.hpp](file:///B:/AI%20agent/暑期计算机程序设计/汽车理论/fast_solver/fast_maneuvers.hpp)：6-DOF 刚体、四轮导向、转向/制动/ABS/TCS/ESC/动力总成、路面与工况模块。
5. [fast_solver.py](file:///B:/AI%20agent/暑期计算机程序设计/汽车理论/fast_solver/fast_solver.py)：Python ctypes 封装层（`run_scenario`、`run_batch`、`FastSession`、`run_m2_batch`）。
6. [verify_task3.py](file:///B:/AI%20agent/暑期计算机程序设计/汽车理论/fast_solver/verify_task3.py) / [task3_results.json](file:///B:/AI%20agent/暑期计算机程序设计/汽车理论/fast_solver/task3_results.json)：全量精度对齐与多核性能验证套件及实测结果归档。
