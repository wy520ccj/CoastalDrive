# CoastalDrive · 滨海驾驶

> **🚧 开发中 · 持续迭代版本**
>
> 当前仓库已统一整合 **UE5 独立版驾驶游戏**、**纯 C++20 120 Hz 权威物理求解器** 与 **车辆动力学实验台**。工程仍在持续打磨，欢迎试玩与反馈问题。

## 项目现状与双线架构

**CoastalDrive** 是一个将滨海驾驶游戏与车辆动力学实验台合二为一的桌面工程项目，现行架构由两条共享同一套车辆参数与物理内核的主线组成：

1. **UE5 独立版驾驶游戏（主线前端）**：
   1. 渲染与界面：Unreal Engine 5.8（[ue5/](ue5/)），包含 8 张风格化实景地图、8 款可调校车型（含独立 3D 驾驶舱坐姿）、生涯赛事、无限高速与自由探索三种模式。
   2. 物理与玩法内核：[native/fast_solver/](native/fast_solver/) 纯 C++20 120 Hz 权威求解器（独立簧下四轮隐式积分、Pacejka 5.2 / 刷子胎、ABS/TCS/ESC、动力总成与纯 C++20 多车道交通车流）+ [tools/ue5/ue5_game_host.py](tools/ue5/ue5_game_host.py) 玩法与音频宿主。
2. **车辆动力学实验台（工程验证线）**：
   1. 入口：[launchers/vehicle-lab.cmd](launchers/vehicle-lab.cmd)（源码入口 `src/main.py`）。
   2. 能力：覆盖 16 种工程与国际标准试验工况（含直线加速、自由滑行、FMVSS 126 正弦停滞、ISO 3888-2 麋鹿测试、ISO 7401 扫频与 NHTSA 鱼钩）、A/B 曲线与 V&V 客观评分对比、声明式批处理 CLI 与诊断图谱、C++20 快速求解器与参考求解器对照、ISO 路面激励及 HTML/CSV 报告导出。

## 下载与运行方式

### 1. 当前 UE5 新版（从本仓库构建与运行）

UE5 新版源码与场景资产已完整纳入本仓库 `ue5/` 目录，目前尚未在 GitHub Releases 上传预编译独立安装包；本地已打包完成后可直接运行：

1. 双击 [launchers/game-ue5-standalone.cmd](launchers/game-ue5-standalone.cmd) 启动 UE5 独立版游戏（读取 `ue5/Packaged/Windows/CoastalCareerUE.exe`）。
2. 如需从源码重新打包 UE5 独立版，见下方「从源码开发与打包」章节。

### 2. 历史 Panda3D 归档试玩版（2026-10-17）

旧版 Panda3D 桌面游戏外壳已于 2026-12-02 正式退役并归档至 `archive/2026-12-02/`；如需直接体验历史冻结包，可前往 Releases 下载历史存档版：

**[v0.9.0-dev.20261017.1 历史归档说明与下载](https://github.com/wy520ccj/CoastalDrive/releases/tag/v0.9.0-dev.20261017.1)** · **[旧版安装说明](docs/download.md)**

## 驾驶游戏内容（UE5 现行版）

| 模块 | 当前能力 |
|---|---|
| 8 张地图 | 涵盖海岸环岛、山脊盘山、滨海冲刺、幽谷弯道及两条无限高速（晴晨/暮金），共享解析 3D 样条道路与净空校验植被 |
| 三种模式 | 生涯赛事（含 3D 路标/停车区/绕桩门权威判定）、无限高速（自由巡航与 5 公里无碰撞挑战）、自由探索 |
| 8 款车型与海岸车库 | 覆盖 GR86、BRZ、Elise、Porsche 911 Turbo、BMW 1M、WRX STI、i20 与远航 GT，支持涂装、参数调校与独立第一人称坐姿 |
| 交通与碰撞 | C++20 多车道跟驰/变道/避让车流、6-DOF 车身与护栏/车辆连续碰撞及双闪恢复 |
| 手柄、复位与幽灵车 | 标准手柄模拟量输入（`CTRLA` 与可持久化死区/线性度）、驾驶期 `R` 键原地安全复位与受阻提示、`Shift+R` 整局重开、只读最佳圈半透明幽灵车回放 |
| 双向闭环与 AI 自动驾驶 | 试验台工程车与底盘控制器（原厂 ESC / `coord_abs_dyc` v4.0）一键送入 UE5 试驾、`F9` 120 Hz 实驾遥测回灌试验台 V&V 复盘；`T` 键（手柄 `X/□`）一键切换纯 NumPy 零 Torch AI 自动驾驶（单步 `0.016 ms`），手动转向/刹车 1 帧强制接管且成绩隔离 |
| 求解器诊断 | `GameSnapshot` 持续暴露子步数、求解失败、半步重试与紧急阻尼兜底计数，避免静默物理退化 |

## 车辆动力学实验台

| 能力 | 说明 |
|---|---|
| 标准工况 | 覆盖 16 种工况：直线制动、阶跃转向、固定转角、正弦转向、执行器输入、定圆、参考双移线、对开附着制动、单侧凸起/轮跳、单侧凸起/制动，以及直线全油门加速、空挡自由滑行、FMVSS 126 正弦停滞、ISO 3888-2 麋鹿测试、ISO 7401 正弦扫频与 NHTSA 鱼钩抗侧翻 |
| 工程分析 | 速度/加速度、横摆/侧偏、轮胎力与载荷转移、悬架行程、动力传动与四轮制动压力曲线，以及 5 组制动/操稳/乘坐/接地/标准工况自动裁决指标 |
| 对比与证据 | A/B 叠加与 ISO/TS 18571 风格 V&V 客观评分、完整车辆配置、CSV 信号与 HTML 报告、`tools/physics/lab_batch.py` 声明式批处理 DOE 与 g-g/相平面/Bode 图谱，支持 C++20 快速求解器与参考求解器对照复算 |

[实验台说明](docs/vehicle-lab.md) · [车辆设计与试驾](docs/vehicle-design-loop.md) · [当前进度](docs/current-progress.md) · [问题反馈](https://github.com/wy520ccj/CoastalDrive/issues)

## 基本操作

| 操作 | 按键 |
|---|---|
| 油门 | W / ↑ |
| 刹车（停稳后长按进入倒车） | S / ↓ |
| 转向 | A / D / ← / → |
| 回到当前路段中心并扶正 / 整局重开 | R / Shift+R |
| 一键切换 AI 自动驾驶（转向/刹车 1 帧接管） | T（手柄 X / □） |
| 开关 120 Hz 实驾遥测录制（导出至试验台） | F9 |
| 切换视角（驾驶舱 / 追车镜头） | C |
| 切换 / 开关驾驶电台 | N / M |
| 暂停 / 返回 | Esc |

设置、成绩、日志与默认工程数据保存在 `%LOCALAPPDATA%\CoastalDrive`。

## 从源码开发与打包

当前统一开发分支为 `main`，环境要求 Windows 10/11 x64、Python 3.14 与 Visual Studio C++20 工具链（如需重新 Cook/打包 UE5，还需本机安装 Unreal Engine 5.8）：

```powershell
# 1. 创建并配置项目虚拟环境
py -3.14 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt

# 2. 编译 C++20 求解器（fast_kernel / fast_engine / fast_game_engine）与 Python 原生扩展
.\.venv\Scripts\python.exe native\fast_solver\build.py
.\.venv\Scripts\python.exe setup.py build_ext --inplace --build-temp builds/native-temp

# 3. 运行静态检查与核心物理回归（含全 8 图求解器兜底诊断矩阵）
.\.venv\Scripts\python.exe -m ruff check src tests tools
.\.venv\Scripts\python.exe -m pytest tests/test_game_fast_backend.py -v
```

启动与构建入口：

1. 启动车辆实验台：双击 `launchers\vehicle-lab.cmd` 或执行 `.\.venv\Scripts\python.exe src\main.py`。
2. 仅构建并隔离校验 UE5 内嵌 120 Hz Sim 运行时（无需 UE5 编辑器）：
   ```powershell
   .\.venv\Scripts\python.exe tools\ue5\build_standalone_ue5_game.py --sim-only
   ```
3. 完整打包 UE5 独立 Win64 游戏（通过 `--ue-root` 或环境变量 `UE5_ROOT` / `COASTAL_UE5_ROOT` 指定引擎目录）：
   ```powershell
   .\.venv\Scripts\python.exe tools\ue5\build_standalone_ue5_game.py --config Shipping --ue-root "C:\Program Files\Epic Games\UE_5.8"
   ```

[启动器说明](launchers/README.md) · [双精度 SDK](docs/sim-double-runtime.md) · [验证入口](docs/tasks/README.md)

## 仓库导航

| 路径 | 内容 |
|---|---|
| `native/fast_solver/` | 纯 C++20 120 Hz 游戏与实验台求解器源码、编译脚本及诊断接口 |
| `ue5/` | Unreal Engine 5.8 工程文件、C++ 游戏与 UI 源码、关卡/车辆资产与编辑器脚本 |
| `src/` | Python 物理适配层、赛事/生涯/高速逻辑、音频系统与车辆实验台 |
| `tools/ue5/` | UE5 实时玩法宿主 `ue5_game_host.py`、独立打包与车辆导出工具 |
| `tests/` | 物理核心、全 8 图 C++20 后端、求解器兜底诊断及业务回归测试 |
| `launchers/` | UE5 独立版与车辆实验台启动入口 |
| `assets/game/`、`art/` | 音频、车型配置与可编辑车辆 Blender 源文件 |
| `docs/` | 当前进度、物理/交通设计文档与任务记录；见[文档导航](docs/README.md) |
| `archive/` | 历史归档与旧版只读记录；见[历史索引](archive/README.md) |

## 架构约束与素材许可

项目遵循 **Controller → Control → Simulation → Snapshot → 玩法 / 表现 / UI / AI** 单向数据流，Simulation 为 120 Hz 固定步唯一物理权威。协作规则见 [AGENTS.md](AGENTS.md)，阶段路线见 [开发计划 (V3)](docs/development-plan.md)（涵盖基线收口、UE5 模拟量手柄/复位/幽灵补完、Lab <-> UE5 双向闭环与基于 C++20 求解器的强化学习自动驾驶路线）。

素材真实来源、许可与加工记录见 [素材表](docs/asset-register.csv)。驾驶电台包含 Kevin MacLeod 的《Bossa Antigua》《Future Gladiator》（CC BY 4.0），完整署名见 [音频许可](assets/game/audio/License.txt)。
