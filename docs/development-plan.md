# CoastalDrive 开发计划（V3 · 2026-12）

> 更新日期：2026-12-04  
> 基线提交：`2acf7457250511780d78b1e440e1e92ba6ceb3b6`（含本地已验收待提交的 `BACKEND-HARDENING-2026` 与 `LAB-ENHANCEMENT-2026`）  
> 历史归档：早期 Panda3D 时代路线原件存档于 [development-plan-v2-2026-10.md](archive/development-plan-v2-2026-10.md)；旧试验台长期调研参考存档于 [lab-long-term-roadmap.md](lab-long-term-roadmap.md)。  
> 协作入口：当前实施事实以 [current-progress.md](current-progress.md) 为准，工作规则见 [AGENTS.md](../AGENTS.md)，分级验证与单条施工线规范见 [tasks/README.md](tasks/README.md)。

---

## 1. 项目定位与三线闭环架构

CoastalDrive 已完成从早期 Panda3D 原型向 **Unreal Engine 5.8 渲染前端 + 纯 C++20 120 Hz 权威物理求解器 + 白盒车辆动力学试验台** 的架构跃迁，并积累了 16 种标准试验工况、812 次 CarSim 27-DOF 独立验证与全 8 图高速/赛道实时交通仿真能力。

未来 3 至 6 个月的总体目标定为**三线均衡、同源闭环**：

1. **硬核工程作品集**：围绕“统一 C++20 物理内核 -> 试验台标定与底盘控制 -> UE5 实景驾驶验证 -> 极速强化学习自动驾驶 -> 实驾遥测回灌试验台定量复盘”构建全白盒、可复现的端到端工程证据链。
2. **完整可玩的 UE5 独立版驾驶游戏**：补齐模拟量手柄输入、原生原地安全复位、只读幽灵车回放与精选玩法打磨，完成实机体验签收并产出可分发的干净独立 Release。
3. **回归项目初心（AI 强化学习驾驶）**：发挥纯 C++20 游戏求解器 `0.12–0.19 ms/tick` 的算力红利，构建零渲染开销的 Gymnasium 极速训练底座，完成规则基线与 PPO/SAC 策略对照，并落地 UE5 实车“一键 AI 驾驶 / 人工无缝安全接管”。

```mermaid
flowchart LR
    subgraph Core["唯一权威内核 (native/fast_solver, 120 Hz C++20)"]
        CFG["VehicleConfig JSON\n(8 车型与参数元数据)"]
        SOLV_G["fast_game_engine.dll\n(全 8 图道路 + 多车道交通 + 6-DOF 碰撞)"]
        SOLV_L["fast_engine.dll / reference\n(16 标准工况 + K&C + Pacejka 5.2 + 观测器)"]
    end

    subgraph Lab["车辆动力学试验台 (Lab)"]
        EXP["标准工况 / ABS-DYC v4.0 / 批处理 DOE"]
        VV["V&V 客观评分 / Bode / g-g / β-r 复盘"]
    end

    subgraph Game["UE5 5.8 独立版游戏 (ue5/)"]
        PLAY["键盘与手柄模拟量 / 原地安全复位 / 幽灵车"]
        HOST["ue5_game_host.py\n(UDP + Session + OpenAL + 遥测录制)"]
    end

    subgraph AI["强化学习与自动驾驶 (CoastalDrive AI)"]
        GYM["CoastalHighwayEnv\n(Gymnasium 20 Hz, >1000 steps/s)"]
        POL["Rule 基线 vs PPO / SAC 策略"]
    end

    CFG --> SOLV_G
    CFG --> SOLV_L
    EXP -->|"M1 正向: WorkspaceVehicle + 底盘控制器"| HOST
    HOST --> PLAY
    HOST -->|"M1 反向: 120 Hz 实驾遥测 LabRecord"| VV
    SOLV_G -->|"M2 零渲染直连"| GYM
    GYM --> POL
    POL -->|"M3 一键 AI 驾驶 / 人工安全接管"| HOST
```

---

## 2. 固定架构约束与战略克制清单

### 2.1 必须长期守住的架构红线

1. **唯一物理权威与单向数据流**：保持 `Controller -> Control -> Simulation (120 Hz 固定步) -> Snapshot -> 玩法 / 表现 / UI / AI` 单向数据流；物理不得依赖 UI、渲染场景或音频；UI 不维护第二套车辆状态；AI 严格通过统一 `Control` 注入连续控制量，不得模拟键盘按键。
2. **代码克制与可维护性**：按业务职责直白组织，拒绝引入泛用 ECS、事件总线、依赖注入容器、Service Locator、多层 Manager 或 Factory/Repository 堆叠；仅在文件、设备、网络、外部进程边界正常处理错误，不以宽泛异常或静默兜底掩盖内部契约缺陷。
3. **数值兜底显式可审计**：任何求解器半步重试或紧急阻尼兜底必须通过 `GameSnapshot` / `SolverDiagnostics` 显式暴露计数；不得靠瞬移、关闭碰撞或放宽阈值掩盖交通与求解问题。
4. **参数边界与路径解耦**：保留用户认可的驾驶参数、倒车调姿规则、镜头与操控体验；外观涂装不得暗改物理性能；UE5 根目录等外部路径统一通过命令行参数或环境变量解析，不得硬编码个人盘符。

### 2.2 本期战略克制清单（明确不做，防止范围失控）

1. **不扩张工业重格式互操作**：本期暂不做 FMI/FMU 联合仿真导出、ASAM OpenCRG/OpenSCENARIO 编辑器、MDF4 导出或 PyPI 独立拆分，集中精力把 **Lab <-> UE5 双向闭环** 与 **C++20 AI 驾驶** 做深做透。
2. **不做试验台 GUI 重写与 34-DOF 独立簧下实时化极限冲刺**：现有试验台 3D 视窗、8 组遥测曲线与 5 组工程面板已满足闭环复盘；Lab 求解器仅针对已记录的 GR86 两例 `-3` 收敛中止做定向根治。
3. **AI 训练依赖与独立游戏零污染隔离**：`gymnasium`、`stable-baselines3`、`torch` 仅放入 `pyproject.toml` 的 `[ai]` 可选依赖，严禁进入 UE5 独立游戏 `SimBundle` 或核心仿真运行时；UE5 实机 AI 推理采用纯 NumPy 轻量权重运行时（零 PyTorch 膨胀）。
4. **课程研究 P5 终版报告合稿列为按需支线**：`COURSE-P4D`（324 项双模型）与 `COURSE-P4V`（812 次 CarSim 27-DOF 独立验证）数据与出版级图表已冻结就绪；终版课程报告合稿按课程提交节点随时单开独立会话收口，不阻塞主线开发节奏。

---

## 3. 五阶段总体路线（M0 至 M4）

| 阶段 | 代号与周期 | 核心交付目标 | 关键验收门槛 | 对应任务包 |
|---|---|---|---|---|
| **M0 基线收口与路线换代** | `PLAN-M0`（约 1 周） | 拆分提交当前两批成果；对齐 `fast_engine.cpp` 零速过渡根治 Lab GR86 两例 `-3`；完成双端实机体验签收；完成 V3 规划与文档同步 | 工作区清零；`lab_batch.py` 三预设 0 求解器失败；文档与现状 100% 一致；记录用户双端实机体验结论 | [PLAN-M0-BASELINE-SYNC](tasks/PLAN-M0-BASELINE-SYNC.md) |
| **M1-A UE5 交互体验补完** | `UE5-PLAY-01`（约 1–2 周） | 接入模拟量手柄协议 `CTRLA` 与标准手柄输入；`R` 键接通原生原地安全复位与受阻提示；实现只读最佳圈幽灵车回放 | 手柄线性转向/踏板实测平滑；`R` 键原地扶正与受阻提示生效；幽灵车零碰撞参与且跨版本隔离；8/8 隔离 Sim 通过 | [UE5-PLAY-01-GAMEPAD-RECOVER-GHOST](tasks/UE5-PLAY-01-GAMEPAD-RECOVER-GHOST.md) |
| **M1-B Lab <-> UE5 双向闭环** | `BRIDGE-UE5-01`（约 1–2 周） | 正向：试验台调校与底盘控制器一键送往 UE5 实驾；反向：UE5 120 Hz 实驾遥测导出并回灌试验台复盘 | Lab 一键送车进 UE5 试驾并正确加载 `controller_profile`；实驾遥测导入 Lab 后完整呈现曲线、3D 轨迹、g-g 与 V&V 对比 | [BRIDGE-UE5-01-LAB-LOOP](tasks/BRIDGE-UE5-01-LAB-LOOP.md) |
| **M2–M3 C++20 极速 AI 与实车接管** | `AI-ENV-01`（约 4–5 周） | 搭建零渲染 C++20 Gymnasium 环境与规则基线；完成 PPO/SAC 训练与纯 NumPy 导出；UE5 实装 `T` 键一键 AI/人工切换与手动安全接管；在 Lab 输出三方对比报告 | 单核吞吐 >= 800 steps/s（16 核 >= 8,000 steps/s）；未见高速车流种子跑出 Rule vs PPO vs SAC 评估表；手动转向/刹车 1 帧接管且零油门残留；Lab 输出人机三方复盘 | [AI-ENV-01-CPP-GYM-RL](tasks/AI-ENV-01-CPP-GYM-RL.md) |
| **M4 封箱发布与作品集呈现** | `RELEASE-V1`（约 1–2 周） | 结合实机体验补齐第二季精选挑战；执行 T3 自动长测与 30 分钟可见窗口压测；产出干净目录 Win64 独立 Release 与求职展示文档/演示剧本 | T3 与 30 分钟实机压测无崩溃、内存平稳；干净目录免配置可启动；素材许可与首页/白皮书/演示链路完备 | 待 M3 收口后立项 |

---

## 4. 各阶段详细技术契约与实施边界

### 4.1 M0：基线收口、Lab 零速收敛对齐与文档换代（`PLAN-M0`）

1. **安全拆分本地提交**：将工作区已验收的两批改动按职责拆分为两笔独立本地提交（`BACKEND-HARDENING-2026` 游戏后端硬化与 `LAB-ENHANCEMENT-2026` 试验台工况/V&V/批处理），不私自推送远端。
2. **根治 Lab `fast_engine.dll` 两例 GR86 `-3` 中止**：参照 `BACKEND-HARDENING-2026` 在 `fast_game_engine.cpp` 中验证通过的 `gear_loss_transition` 思路，精准定位 GR86 在 `braking` 静置落车与 `iso_3888_2`（50 km/h）尾段触发 `-3` 的状态点；在不破坏历史 P3/P4 逐位回归基线（默认关闭或零速边界保护）的前提下消除异常中止，复跑 `tools/physics/lab_batch.py` 全部 3 套预设达成 0 求解器失败。
3. **双端人工体验签收与开源许可确认**：由用户实机运行 `launchers/game-ue5-standalone.cmd` 与 `launchers/vehicle-lab.cmd` 给出主观体验反馈；待用户明确开源协议偏好（MIT 或 Apache-2.0）后按需补充仓库根路径 `LICENSE`。

### 4.2 M1-A：UE5 模拟量输入、原生安全复位与幽灵车（`UE5-PLAY-01`）

1. **向后兼容模拟量 UDP 协议 `CTRLA`**：保留既有 `CTRL <keys_mask> <action_flag> <seq>` 兼容全部 62 项既有主机测试；新增 `CTRLA <throttle> <brake> <steer> <action_flag> <seq>`（`throttle/brake` 范围 `[0, 1]`，`steer` 范围 `[-1, 1]`，过滤 `NaN/Inf` 并限幅）。UE5 `CareerBridgeGameMode.cpp` 接入标准 Xbox/PlayStation 手柄轴（左摇杆、RT/LT、功能键与死区/非线性设置），归一化浮点接口天然兼容后续 PC 方向盘轴映射扩展，键盘输入沿用原有渐进转向零冲突。
2. **接通原生原地安全复位（`ActionFlag = 3`）**：将驾驶期 `R` 键改发后端已就绪的 `ActionFlag = 3`（带 NPC OBB 净空检测的原地扶正，保留当前局里程、时间、车流与诊断；整局重开保留在暂停菜单与 `Shift+R`），并在收到 `reset_blocked` 时弹出 2 秒清晰 HUD 提示。
3. **只读最佳圈幽灵车回放**：按权威仿真时间记录 `(sim_time, x, y, z, heading, pitch, roll, wheel_steer, wheel_spin)`，按 `(map_id, physics_version)` 原子落盘至 `%LOCALAPPDATA%\CoastalDrive\ghosts\`；`ue5_game_host.py` 下发插值位姿，UE5 以半透明车模渲染，绝不参与物理碰撞、感知或判圈。

### 4.3 M1-B：Lab <-> UE5 双向闭环打通（`BRIDGE-UE5-01`）

1. **正向（Lab -> UE5 实驾验证）**：沿用 `src/vehicle_workspace.py`（`%LOCALAPPDATA%\CoastalDrive\design-loop\vehicle.json`），向后兼容新增可选字段 `controller_profile`（如 `stock_esc` 或 `coord_abs_dyc` v4.0）；试验台「保存与试驾」支持一键落盘并唤起/热更新 UE5 独立版试驾，`ue5_game_host.py` 与 `FastGameSimulation` 按配置加载底盘控制策略，并在 UE5 车库与暂停页明示当前工程来源与控制器类型。
2. **反向（UE5 实驾 -> Lab 复盘分析）**：在 `ue5_game_host.py` 增加默认关闭、按需开关的 120 Hz 实驾遥测录制器，导出兼容 `src/lab_records.py` 结构的记录（标注 `mode="ue5_live_drive"`、地图名、控制来源 `human / rule / rl`、完整 `vehicle_config` 与逐拍快照）；试验台新增“载入实驾遥测”入口，直接复用现有 3D 视窗、8 组遥测曲线、V&V 客观评分与 g-g / $\beta\text{-}r$ 诊断图谱进行定量复盘。

### 4.4 M2–M3：C++20 极速 AI 强化学习与 UE5 一键安全接管（`AI-ENV-01`）

1. **依赖隔离与极速 Gymnasium 环境**：在 `pyproject.toml` 新增 `[ai]` extra（`gymnasium>=1.0`、`stable-baselines3`、`torch`），独立游戏包零引入。新建 `src/ai/highway_env.py` 直连 `fast_game_engine.dll`（20 Hz 控制 / 120 Hz 物理，每步 6 个 C++20 子步，零渲染/零音频），暴露约 48 维归一化只读物理观测（自车运动学、车道偏差、前方 5 点道路曲率/坡度、三车道前后 6 邻车相对状态与灯光）及连续 2 维动作 `(steer, accel_or_brake)`；奖励函数严防钻漏洞，并持续暴露 `SolverDiagnostics`。
2. **分层课程、规则基线与训练对比**：先攻克 Level 1（无车流弯坡赛道循迹与弯前减速），再推进 Level 2（三车道 6/12/18 车无限高速安全巡航与超车）。固定划分训练种子（`0–99`）、验证种子（`100–119`）与未见测试种子（`200–249`），先将内置 `HighwayDriver` 封装为同接口 `RuleBaselinePolicy` 跑出基准指标，再通过 `tools/ai/train_highway_rl.py` 与 `eval_highway_ai.py` 完成 **Rule vs PPO vs SAC** 公平对比及跨车型泛化测试。
3. **纯 NumPy 运行时与 UE5 一键安全接管**：将策略权重导出为纯 NumPy 前向推理格式（`src/ai/policy_runtime.py`，单步 `< 0.1 ms`、零 PyTorch 依赖）。在 `ue5_game_host.py` 与 UE5 驾驶界面接入 `T` 键一键切换 `人工 / AI`，HUD 明示当前控制来源与决策状态；任意人工大幅转向（`> 0.25`）或重刹（`> 0.20`）立即 1 帧接管并清空旧 AI 动作；模型缺失或损坏安全拒绝且绝不残留油门；AI 参与过的单局成绩与人工最佳榜单严格隔离。最终通过 M1 遥测回灌在试验台生成“人类 vs 规则 vs RL”三方同路段定量复盘报告。

### 4.5 M4：封箱发布与作品集交付（`RELEASE-V1`）

1. **玩法内容与 T3 长测收口**：结合用户实机体验补齐第二季精选高阶挑战（如湿滑弯道、强风山脊、繁忙夜航等 3–4 场），完成 `tools/validate.py T2/T3` 自动长测与 30 分钟可见窗口帧率/内存监控。
2. **独立包 Release 与求职资料包**：完成 UE5 Shipping 完整构建、`SimBundle` 隔离校验、干净 Windows 目录免配置启动验证与全量素材许可核对（`docs/asset-register.csv`）；整理项目首页、架构导览与端到端演示剧本（Lab 标定与 CarSim 对标 -> UE5 实驾与一键 AI 接管 -> 实驾遥测回灌 Lab 三方复盘）。

---

## 5. 分级验证、人工体验 Gate 与协同分工

### 5.1 分级验证与人工体验 Gate 纪律

1. **三本账严格分离**：自动化回归（T0/T1/T2/T3）、离屏渲染/实拍核验与人工实机驾驶体验（手感、画面、声音、手柄交互）必须分别记账，自动测试全绿绝不替代人工体验验收。
2. **按需精准测试**：日常代码修改只跑相关 T0 节点或单文件；功能块收口跑 T1；小阶段收口跑 T2；大阶段发布 Gate 安排 T3 与 30 分钟可见窗口压测。
3. **如实记录原则**：任何失败、超时、中断或未执行项均如实写入任务包交接区与进度页，不通过放宽断言或跳过异常来制造通过假象。

### 5.2 主控与本机 Codex 后端协同分工

1. **协同原则**：坚持单条施工线与既有治理边界（不创建任何自定义 Agent），由主控负责架构设计、核心接口冻结、UE5 前端联调/实拍与逐文件代码审查验收；将边界明确、具备可自动验证指标的**确定性后端、求解器、协议、Gymnasium 环境与回归测试子块**优先委派给本机 Codex 执行，完成后由主控审查合入并跑 T0/T1 验收（若遇 Codex 周期额度上限则由主控无缝接手收口）。
2. **各阶段后端委派对照表**：

| 任务包 | 优先委派本机 Codex 的后端子块 | 主控统筹与把关职责 |
|---|---|---|
| [PLAN-M0-BASELINE-SYNC](tasks/PLAN-M0-BASELINE-SYNC.md) | `native/fast_solver/fast_engine.cpp` 零速/低速连续过渡修复、DLL 重编与 GR86 `-3` 回归验证 | 拆分本地提交把关、代码审查与双端实机体验签收 |
| [UE5-PLAY-01-GAMEPAD-RECOVER-GHOST](tasks/UE5-PLAY-01-GAMEPAD-RECOVER-GHOST.md) | `tools/ue5/ue5_game_host.py` 侧 `CTRLA` 模拟量协议解析、幽灵车原子存储与插值下发及 `tests/test_ue5_game_host.py` 扩展测试 | UE5 C++ 手柄输入/HUD 联调、Shipping 打包实拍与验收 |
| [BRIDGE-UE5-01-LAB-LOOP](tasks/BRIDGE-UE5-01-LAB-LOOP.md) | `src/vehicle_workspace.py`（`controller_profile`）、`src/game_fast_backend.py` 控制器接入、`ue5_game_host.py` 120 Hz 遥测导出与 `src/lab_records.py` 往返校验及测试 | 试验台 UI 接线与 Lab <-> UE5 双端实机联调 |
| [AI-ENV-01-CPP-GYM-RL](tasks/AI-ENV-01-CPP-GYM-RL.md) | `src/ai/highway_env.py`（C++20 Gymnasium 环境）、`RuleBaselinePolicy`、训练/评估脚本、`src/ai/policy_runtime.py` 纯 NumPy 推理运行时及单测/吞吐基准 | 奖励/接口把关、UE5 一键 `T` 键切换与安全接管联调及三方复盘收口 |
