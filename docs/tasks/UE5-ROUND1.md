# UE5-ROUND1 原生游戏求解器提速与动态遥测

- 状态：`done`（本轮自动验收已通过）
- 基线：`6221491c605d97b2045f20207c4e60fb12a93d17` 叠加既有未提交的 UE5 原生后端。优化前 DLL 与日志存于 `logs/ue5-round1/`。
- 范围：游戏轮胎接触、道路与交通感知、快照和 UDP 发包。只读核对 UE5 `CareerBridgeGameMode.cpp` 的 SNAP / TRAF 解析。

## 实现

- 弯坡主车轮胎接触直接调用同一套平面求交公式，消除每次查询清零 256 项箱体接触缓存。原生分段计时显示基线 `hills +12` 的约 0.706 ms/tick 花在接触查询，交通约 0.008 ms/tick。
- 道路投影复用样本的横向标架，弯坡曲率前瞻只计算航向。NPC 在 20 Hz 感知拍缓存每辆车的投影半宽和半长，供跟驰、变道、让行及恢复扫掠复用。继续以 120 Hz 积分和求解碰撞，沿用原有距离宽相与 SAT。
- NPC 制动标志来自实际下达的制动指令。宿主逐物理步读取主车冲击，在同一发包批次取峰值。各地图行驶提示随当前模式返回，赛事目录仍保有原赛事提示。

## UDP 末尾字段

`SNAP` 是发往 UE5 的高频位姿包。按空格拆分、包头索引为 0，原有最后一项 `front_steer_deg` 位于索引 29。追加索引 30–35，均为 ASCII 四位小数，整包以 LF 结束。

| 索引 | 字段 | 含义 |
|---|---|---|
| 30 | `impact_intensity` | `0–1`，一个发送批次内的最大 `excess_impulse / (vehicle_mass * 8 m/s)`，上限 1。按实时时间以 45 ms 半衰期递减。回菜单、开新局和车辆复位时清零。 |
| 31 | `tire_slip` | `0–1`，取有效触地轮中最大的 `hypot(kappa, sin(alpha))`，上限 1。 |
| 32 | `lat_g` | 车身横向加速度除以 9.80665，向右为正。 |
| 33 | `long_g` | 车身纵向加速度除以 9.80665，向前为正。 |
| 34 | `throttle` | 快照油门指令，`0–1`。 |
| 35 | `brake` | 快照刹车指令，`0–1`。 |

索引 31–35 在驾驶阶段读取快照，其余阶段发送零。`TRAF <count>|<car>;<car>…\n` 中每辆车的 12 项依次为 `x,y,z,heading,pitch,roll,speed,model_idx,skin_idx,sig_l,sig_r,braking`。恢复双闪仍用 `sig_l=1,sig_r=1`。第 12 项为 `0` 或 `1`，由制动指令大于 0.12 或恢复中有制动指令时置 1。现有 UE5 接收器读取 SNAP 的前 30 个 token 和每辆 TRAF 的前 11 项。

## 验收记录

| 项目 | 结果 |
|---|---|
| `native/fast_solver/build.py` | MSVC x64 C++20，`/O2 /GL /LTCG /arch:AVX2`，三个 DLL 构建通过。 |
| `pytest -s tests/test_game_fast_backend.py` | 同机 12/13 → 13/13。240 步 `hills +12` 由 0.901 降到 0.221 ms/tick，Bullet 分别为 3.230 和 3.209 ms/tick，加速比 3.6× → 14.5×。斜撞偏航 32.77°，双闪成立。测试文件 SHA-256 前后一致。 |
| 240 步五次采样中位数 | `hills +12` 0.919 → 0.216 ms/tick，`hills +18` 0.943 → 0.231 ms/tick。种子 23，GR86，油门 0.75。直路 +18、弯坡 +12 和 +18 各 3600 步的主车与既有 NPC 字段输出前后逐位一致。 |
| T1 无头补测 | `hills +18` 种子 0/23 各 3600 步、17 跑 1200 步，通过。共享接触代码回归 65 项通过。 |
| UDP 回环 | 校验 36 token SNAP、每车 12 项 TRAF、真实碰撞恢复双闪与刹车同亮。四步合批时保留批次前部撞击，衰减和回菜单清零通过。8 图提示和生涯提示通过。 |
| Ruff | 指定三个文件 0 错，新增字段所在 `src/vehicle_state.py` 一并通过。 |
| `build_standalone_ue5_game.py --embed-only` | 隔离 Sim 8/8 图通过，0.119–0.224 ms/tick。已植入 `B:/AI agent/CoastalDriveUE5/Packaged/Windows`，UE5 EXE 校验和一致。 |
| 既有 Shipping 接收端 | `-NullRHI` 附加尝试在 48 秒超时且未产报告。改用 `-RenderOffScreen -PerfBench -PerfEndless` 后正常退出，暮金高速采样 22 秒，收到 18 辆 NPC，Sim 119.99 Hz。报告为 `shipping-wire-report.txt`。 |

证据见 `logs/ue5-round1/`。工作区未提交。UE5 新效果由下一轮接入，人工驾驶体验未在本轮执行。
