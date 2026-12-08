# FLAGSHIP-WORLDS-2026：全局动态天时气象与三大高差异旗舰地图重构

基线提交：`d79210c8`（本地工作区未提交，待用户人工实机驾驶验收后再按需整理提交与物理清理旧 `.umap` 目录）。

## 1. 目标与核心交付

将地图体系从“9 张以换光照为主的同质化地图”重构为 **「全局动态天时气象（7 章节 × 自动流转 / 锁定单章）」 × 「3 张高差异度旗舰地图」**，同步升级 C++20 3D 立体路网与弯道超高物理，并围绕三大旗舰世界重构生涯 v3、AI 学院、场景音频、前端 UI 与 UE5 5.8 Shipping 独立版打包：

1. **旗舰图 #1：`coastal-corridor`（海滨山海长廊）**：`/Game/Maps/FourSeasons/FourSeasons`，无限滑窗三车道山海高速（`road_shape="hills"`、`seed=53`、`tile_advance_m=1000m`），碧海悬崖、海岬灯塔与全景视野。
2. **旗舰图 #2：`mountain-touge`（云岭盘山绝壁）**：`/Game/Maps/MountainTouge/MountainTouge`，**4.14 km** 闭合立体环山双车道山道（`road_shape="mountain-touge"`，`asphalt_half_width=4.6 m`，约 `140.5 m` 海拔落差、`8%–12.5%` 陡坡、最高 `±6.4°` 弯道超高、2 段钢筋混凝土防落石明洞、急弯黄黑反光导向牌、529 株四季高山树、176 处绝壁巨岩与深谷云海）。
3. **旗舰图 #3：`metro-interchange`（繁华都会立交）**：`/Game/Maps/MetroInterchange/MetroInterchange`，**5.90 km** 东京首都高 C1 风格立体三车道都会大环线（`road_shape="metro-interchange"`，`asphalt_half_width=6.75 m`，串联 `z=0 m` 霓虹商业大道、`z=-8.5 m` 都市下穿隧道、`z=+11.8 m` 正交跨线双层立体立交、`z=+21.6 m` 双塔斜拉跨海大桥与 304 座多色系玻璃幕墙摩天楼 + 221 块霓虹招牌 + 48 株商业行道树）。
4. **全局动态天时气象（7 章节 × 自动 / 锁定）**：升级 `src/dynamic_weather.py`、`src/settings.py` 与 UE5 `CareerBridgeGameMode` / `MPC_CoastalAtmosphere`（18 标量，新增 `NightFactor` 与 `UrbanEmissiveBoost`），新增第 7 章节 **「夜 · 璀璨夜幕」** 与全局 `auto / locked` 模式（行车期 `K` 切下一章、`Shift+K` 切换自动流转/锁定单章、`L` 控车灯；自由探索页提供一键天时切换条）。
5. **C++20 3D 立体路网与超高物理升级**：在 `native/fast_solver/fast_game_road.hpp`、`fast_game_engine.hpp/.cpp` 与 `fast_game_traffic.hpp` 实现 `project_3d(x, y, z, s_hint)`（局部 `±48` 段弧长追踪 + `dx² + dy² + 6.0*dz²` 高度加权，彻底杜绝上下层立体交叉吸附）、零 ABI 破坏新增 `fast_game_set_road_profile(...)` 逐点弯道超高/路面宽度，以及三车道闭合环线多车 IDM/MOBIL 智能车流；新增纯标准库权威 3D 样条模块 `src/flagship_roads.py`。
6. **生涯 v3、AI 学院、音频与瘦身打包**：新增 `src/ue5_career.py`（3 章 × 3 赛 = 9 场赛事、27 星总进度：滨海起航 / 云岭试炼 / 都会巅峰，无损迁移旧 `career.json` 积分与已购改装件，保留 `src/career.py` 确保车辆动力学试验台零回归）；更新 `src/ai/scenarios.py`、`src/audio/ambient.py`、`assets/game/audio/music-sources.json` 与 `tools/ue5/ue5_game_host.py`（保留 `LEGACY_MAP_ALIASES` 旧 ID 兼容）；将 `ue5/Config/DefaultGame.ini` `+MapsToCook` 精简为 3 张旗舰图（旧 6 张 `.umap` 暂留源码目录待用户签收后再物理删除）。

## 2. 验证命令与实测证据

1. **C++20 原生构建与 3D 道路物理回归**：
   1. 命令：`.venv\Scripts\python.exe native/fast_solver/build.py`（3 个 DLL 0 错构建）
   2. 命令：`.venv\Scripts\python.exe -m pytest tests/test_flagship_roads.py tests/test_game_fast_backend.py -q` -> **34 passed in 7.69s**（验证 `metro-interchange` 正交跨线上下两层 `z=0 m` / `z=11.8 m` 行驶零跨层吸附、`emerg=0`）
2. **代码质量与核心 Python 回归**：
   1. 命令：`.venv\Scripts\python.exe -m ruff check src/dynamic_weather.py src/settings.py src/flagship_roads.py src/ue5_career.py src/career_run.py src/highway_run.py src/session.py src/traffic.py src/game_fast_backend.py src/ai/scenarios.py src/audio/ambient.py tools/ue5/ue5_game_host.py tools/ue5/build_standalone_ue5_game.py tests/test_flagship_roads.py tests/test_four_seasons.py tests/test_ue5_game_host.py tests/test_audio_upgrade.py` -> **All checks passed! (0 errors)**
   2. 命令：`.venv\Scripts\python.exe -m pytest tests/test_flagship_roads.py tests/test_four_seasons.py tests/test_game_fast_backend.py tests/test_ue5_game_host.py tests/test_ai_studio_expansion.py tests/test_ai_fun_rework.py tests/test_audio_upgrade.py tests/test_soundscape.py tests/test_career.py -q` -> **193 passed in 34.35s**
   3. 命令：`.venv\Scripts\python.exe -m pytest --collect-only -q` -> **3,488 tests collected in 1.98s**
3. **UE 5.8 关卡建造、2K 都会/盘山 PBR 材质重制、隐形车流根治与 Shipping 独立版打包**：
   1. 命令：`.venv\Scripts\python.exe tools/ue5/generate_city_textures.py` -> **`CITY_TEXTURES_OK count=28`**（2K 都会玻璃幕墙/银座石材/双层商业橱窗/首都高 `C1/B` 双语龙门/16 款东亚商业灯箱/东京白瓷砖+安全出口隧道/盲道人行道/山道急弯导向牌 + 2K 盘山风化花岗岩块石挡土墙 `T_Touge_StoneWall_{D,N,R}`）。
   2. 根治 `CareerBridgeGameMode.cpp` 中独立版在 `MountainTouge`/`MetroInterchange` 跳过 `PrewarmTrafficPool()` 导致全部 12/18 辆 AI 社会车隐形（成为“路面隐形刚体”）的缺陷，并在 `UpdateTrafficVisuals` 追加懒加载兜底；在 `MountainTouge` 启用深谷底部双层 `ExponentialHeightFog`（`Z=-1800 cm` + `SecondFogData`）取代假白雾平面。
   3. 命令：`UnrealEditor-Cmd.exe CoastalCareerUE.uproject -ExecutePythonScript="b:/AI agent/CoastalDrive/ue5/Tools/build_flagship_worlds.py" -unattended -nop4 -nosplash -NullRHI` -> `ALL_FLAGSHIP_WORLDS_BUILT_OK`（`MetroInterchange` 采用严格沿街红线 + 58 m 正交棋盘街区 + 13 点 3D 道路净空防穿模与多部件精雕楼体/桁架龙门/白瓷砖隧道/A 形斜拉桥；`MountainTouge` 修复全部 `ue.Rotator(roll=0, pitch=0, yaw=...)` 根治树木倒立横插，移除假云海平面，重做 `176×192` 非均匀半挖半填山体 + 360° 1.7 km 远山、`11.4/12.8 m` 零侵占护廊、内侧排水侧沟与平滑收坡 2K 石砌挡土墙、外侧 18 m 临崖重力石墙与橙白雪杆、真正背靠绝壁的 1.15 m 斜顶防落石明洞、发卡弯广角凸面镜与 2 处临崖观景台）。
   4. 命令：`.venv\Scripts\python.exe tools/ue5/build_standalone_ue5_game.py --config Shipping --ue-root D:\UE_5.8` -> **ExitCode=0**（`BuildCookRun` 2m 22s，主包体 `355.39 MiB` / 915 packages 含 28 张 2K 贴图；`SimBundle` `309.7 MB` 隔离验证 `ISOLATED_SIM_OK`：3/3 旗舰图 `0.155–0.283 ms/tick`，全 `emerg=0`）。
4. **Shipping 终版全地标视觉审验与 `-PerfBench` 性能基准（1600×900 100%，18 辆实体可见繁忙车流）**：
   1. `MetroInterchange`（璀璨夜幕 Chapter 6，`-PerfBench -PerfEndless -PerfTag=v7-metro`）：**平均 169.8 FPS**（3,736 帧），`FRAME_MS` mean `5.89 ms` / p99 `6.67 ms` / max `7.36 ms`，**`over16.67=0` / `over33.33=0`**，`step_hz=120.21 Hz`，`collisions=0`。
   2. `MountainTouge`（金秋 Chapter 4 + 18 辆实体可见车流，`-PerfBench -PerfEndless -PerfTag=v10-touge`）：**平均 112.0 FPS**（2,464 帧），`FRAME_MS` mean `8.93 ms` / p99 `11.36 ms` / max `13.56 ms`，**`over16.67=0` / `over33.33=0`**，`traffic_spawns_warmup=18`，`step_hz=120.03 Hz`。
   3. 终版实机逐张审验（`v6/v7/v9/v10`）全面覆盖都会双语龙门/盲道大道/白瓷砖隧道/天际线高架/斜拉桥/璀璨夜幕以及盘山爬坡挡墙/半山与山顶观景台/靠山斜顶明洞洞口与洞内/发卡弯凸面镜/冬雪直立林海与 12 车实体可见车流，确认零穿模、零隐形车流、零假雾平面与零倒立树，并刷新 `1280×720` 实景封面至源码与独立版。
5. **繁华都会立交（`MetroInterchange`）5 大实驾缺陷根治与都市道路场景布置重构（2026-12-06）**：
   1. 修复护栏间隙（高架/桥梁/引道补齐 `675..718 cm` 实心硬路肩）、物理护栏收紧至 `rail_half_width=7.15 m` 对齐视觉护栏内脚 `7.18 m`/人行栏杆 `7.22 m` 杜绝穿模，并在 `fast_game_engine.cpp` 分离法向角点导正冲量与质心低摩擦滑行（`mu_rail=0.08`）+ 贴墙导离脉冲彻底根治粘墙；
   2. 通过 `StaticMeshEditorSubsystem` 启用 `use_full_precision_u_vs=True` 并将全线 5.9 km 沥青（`50 m` 周期）与护栏/箱梁/隧道墙/人行道（`16..25 m` 短周期）实施 UV 折返，彻底根治远端路面条纹与护栏拉丝；
   3. 参照 UE5 City Sample Cut-and-Cover 与首都高 C1 规范，改造 `MetroCityGround` 为 `12 m` 网格自动避让下穿引道并令 `MetroHarborOcean` 退回海堤外侧港湾，补建下坡/上坡 U 型明挖混凝土挡土墙、顶冠台肩与首都高门式混凝土隧道洞口；
   4. 加宽商业大道人行道至 `7.6 m`（建筑红线 `±14.8 m`），行道树严格直立缩紧移至 `±11.65 m` 铸铁树池避开护栏/建筑/路口，并增设 3 处实体白色斑马线、悬臂红绿灯柱与高架急弯 2K 黄黑反光导向牌；
   5. 自由驾驶都会默认启用社会车流 + 闭合三车道视野窗排布/视野外滑窗回收；彻底移除路面与人行道假自发光地板，为弧形路灯升级立体发光灯罩与 `M_Metro_LampCone` 柔和 Fresnel 空气散射光锥（白天自动隐形、夜幕/雨夜从灯头自然向下散落）；废除随车跳动的 8 盏聚光灯池，改为全线 5.9 km 永久固定世界坐标的物理平方反比路灯与常亮隧道顶灯阵列（关闭 `AffectTranslucentLighting` 与阴影，启用 `220..340 m` 120 m 超长 SmoothStep 平滑距离渐隐与背向剔除，340 m 视距内与隧道远端始终自然常亮且 GPU 激活数恒定 `<= 10` 盏）；独立 NPC 自动车灯材质与近距 4 辆 NPC 真实前照光束、玩家隧道自动大灯；
   6. 验证：C++20 3 DLL 重编 0 错；Ruff 0 错；`pytest tests/test_flagship_roads.py tests/test_game_fast_backend.py tests/test_ue5_game_host.py -q` **103 passed in 32.03s**；UE 5.8 Editor `ALL_FLAGSHIP_WORLDS_BUILT_OK`（新增 `M_Metro_LampCone`）；UE 5.8 Shipping 独立版 `BUILD SUCCESSFUL`（916 packages，`ISOLATED_SIM_OK`）；已完成全部 12 组 `1600×900` 实机截屏逐张审验（全纵深常亮商业大道夜景、灯头空气光锥与四周树冠/建筑/挡墙自然受光、隧道远眺通亮与内部顶灯；注：本轮 `-PerfBench` 运行时因第三方大型游戏并发占满显卡 100% 与 30 W 功耗墙，帧率数字未作有效基线记账）。
6. **云岭盘山绝壁（`MountainTouge`）底层样条带状山崖重构与车库展台落地修复（`v11b`，2026-12-06）**：
   1. 修复 `tools/ue5/ue5_game_host.py` 的 `_menu_spawn_pose()` 与 `_project_progress()`：对 `FLAGSHIP_ROAD_BUILDERS` 旗舰地图改为采样 `get_flagship_road(road_shape).sample(22.0, 0.0)`，根治盘山/都会车库与主菜单展车悬空在旧海滩/荒坡岩壁上的缺陷（`pytest tests/test_ue5_game_host.py -q` 68 passed，实拍 `AtelierUI-garage.png` 验证展车稳稳落于双黄线沥青）。
   2. 在 `ue5/Tools/build_flagship_worlds.py` 彻底重构 `MountainTouge` 地形与道路架构：废弃粗粒度直角网格强套弯道与 `5.6 m` 假灰平切台，新增沿道路样条每 2 m 挤压的双侧 7 环连续带状山崖/山谷网格 `SM_Touge_VergeCliffs`（`d = 6.04..29.2 m < R_min 38.2 m` 零自交、3D 真实坡面弧长 UV 消除陡壁竖直拉丝、外环平滑焊入 152×164 背景山体网，路网走廊内背景地形深锁 `-9.5 m`）；双侧由连续 `cut_bias` 驱动紧凑 1.48 m 2K 花岗岩坡脚挡土墙与 34 cm 压顶，急弯导向牌在靠山侧锚立于挡墙顶面实现零穿墙。
   3. 全部两段 `rock_gallery`（`idx 499..639` 与 `812..889`）均补齐 4 个洞门端墙与 20 m 渐升混凝土翼墙，靠山混凝土内墙紧贴 532 cm 排水沟外沿深扎至 `-150 cm` 彻底清零墙脚绿草条；重塑主峰定位与明洞南西宽阔阳光山谷消除窄灰沟；引入 20 m 空间去重将 `HeroOak` 精控为 500 株精选直立林海并为草丛/野花/灌木关闭动态阴影（`trees=500, shrubs=334, grass=1000, boulders=190`）。
   4. 验证：UE 5.8 Editor `ALL_FLAGSHIP_WORLDS_BUILT_OK` -> `build_standalone_ue5_game.py --config Shipping --ue-root D:\UE_5.8` **ExitCode=0**（1m 39s，917 packages 含 `SM_Touge_VergeCliffs`，`357.07 MiB`，`ISOLATED_SIM_OK`）；实拍逐张审验 `AtelierUI-garage.png`、`v11-gallery-in-955`、`v11-gallery-mid-1110`、`v11-gallery2-1600`、`v11-climb-220`、`v11-hairpin-1450`、`v11-summit-1920`、`v11-traffic-live`、`v11-winter-live`、`PerfBench-v11b-touge.png` 全部通过并同步刷新 `mountain-touge.png` 实景封面；注：`v11b-touge` `-PerfBench` 执行期间第三方游戏（`helldivers2.exe`）并发占用 RTX 4060 Laptop 6.2/8 GiB 显存与 90% GPU 算力（30 W 功耗墙），因此本次仅记录 `traffic_peak=18 / traffic_spawns_warmup=18 / collisions=1` 实体车流与画面验真，干净空闲 GPU 帧率基线沿用同 500 株植被预算的 `v10-touge`（112.0 FPS / 0 卡顿）。

7. **生涯赛事 v3 全链路缺陷专项修复（2026-12-06）**：
   1. 修复 `src/session.py` 闭合环线未解卷里程导致的起点倒车 1.4 秒即获 3 星与整圈赛回绕清零缺陷；升级 `src/flagship_roads.py` 为 24 m 空间网格 + 连续线段 3D 投影与 `bisect_right` 精确弧长采样；对齐 `src/ue5_career.py` `coast-slalom` 终点距离至 `490 m`（第 5 门即终点门）。
   2. 修复 `tools/ue5/ue5_game_host.py` 第 2/3 章生涯（`mountain-touge` / `metro-interchange`）HUD 进度与倒计时错乱、3D 跨层 `_project_progress` 传入 `wz`、暴雨整圈 `μ=0.74` 泄漏至干地赛事、返回菜单未恢复玩家原天时偏好、固定天时生涯允许按 `K` 绕过雨夜并污染设置存档，以及越级完赛吞掉解锁提示。
   3. 修复 `CareerBridgeGameMode.h/.cpp` 与 `CoastalAtelierUI.cpp` 中生涯按 `R` 触发复位判负而非直接重赛、补齐 9 场旗舰生涯 `ApplyDefaultEventSpec()` 与跨图初始桩号、`SampleSpline()` 闭环接缝插值、`UpdateCareerMarkers()` 全旗舰终点龙门与盘山 9 m / 三车道 12.8 m 宽度自适应防穿墙、以及 `SCoastalMinimap` 在海滨高速与盘山/都会闭环上的路网/车流/终点线绘制错误。
   4. 验证：Ruff 0 错；`pytest --collect-only` **3,493 tests collected**；`pytest tests/test_flagship_roads.py tests/test_ue5_game_host.py tests/test_career.py tests/test_four_seasons.py -q` **93 passed in 15.54s**；UE 5.8 Shipping 独立版 0 错重编打包（`BUILD SUCCESSFUL`，929 packages，`362.43 MiB`，`ISOLATED_SIM_OK`：`0.127–0.215 ms/tick`，`emerg=0`）；已实拍并逐张审验 `CareerUE-career_touge_arch-1745.png`、`CareerUE-career_slalom-110.png`、`CareerUE-career_metro_arch-3695.png`、`CareerUE-career_hairpin_hud-2160.png`、`CareerUE-career_slalom_hud-110.png` 共 5 张 `1280×720` 截屏全部通过。

7. **全场景性能专项优化（2026-12-06，生涯赛事放最后优化）**：
   1. 剖析与落地：在独享 RTX 4060 Laptop GPU 采集 6 组洁净 `-PerfBench` 基线与 4 组 `ProfileGPU` 逐通道耗时后，依次优化 Python 物理宿主（60 Hz/25 Hz 节拍解耦 + `select.select` 零空转 + 复用 C++20 `_raw.road_s`）、三大世界着色器与体积云（`M_Touge_Mountain` 24 采样与 `M_FourSeasons_*` 25+ 采样按权重/坡度/距离剪枝、`M_Coastal_SkyDome` 降约 75% 噪声 ALU、`VolumetricCloud` 收敛追踪距）、UE5 渲染管线（`r.VelocityOutputPass=1` 合并速度写入、均衡档 TSR 历史/通道调优、1536/220 m 阴影图、深夜无闪电关闭月光投影、全 HISM 统一剔除/WPO、去除重复后处理绑定、路灯/车灯缓存）、菜单/车库/AI 竞速场，最后落地生涯赛事 3D 标志物槽位级缓存与幽灵车优化。
   2. 验证：Ruff 0 错、`pytest tests/test_ue5_game_host.py tests/test_four_seasons.py tests/test_flagship_roads.py -q` **84 passed in 37.61s**；`build_four_seasons_map.py` + `build_flagship_worlds.py` + `build_standalone_ue5_game.py --config Shipping --ue-root D:\UE_5.8` 全通（929 packages，`362.43 MiB`，`ISOLATED_SIM_OK`）；同机独享 GPU 1600×900 100% 18 车繁忙实测对比：海滨长廊春晴 `63.3 → 129.5 FPS`（GPU p50 `10.26 → 7.40 ms`、`>16.67ms` `613 → 0`）、雷暴 `99.0 → 131.4 FPS`；云岭盘山金秋 `115.6 → 172.9 FPS`（GPU p50 `7.80 → 5.48 ms`、`>16.67ms` `137 → 0`）、雷暴 `130.7 → 131.6 FPS`（GPU p50 `7.35 → 5.82 ms`）；繁华都会夜幕 `161.5 → 174.4 FPS`（GPU p50 `5.84 → 4.30 ms`）、雷暴 `160.3 → 191.9 FPS`（GPU p50 `5.92 → 4.88 ms`）；6 组全部 20,496 帧 `>16.67 ms` 均清零，`SIM_HOST` 单核 CPU 占用降至 `19.8–27.5%`（降 22%–61%），6 组实机截屏逐张审验通过。

## 3. 待人工体验验收与下一步

1. 请用户运行 `launchers/game-ue5-standalone.cmd` 实际试驾三大旗舰世界、体验全局 `K` / `Shift+K` / `L` 天时与夜幕灯光切换、以及生涯 v3 全部 3 个章节的节奏与手感。
2. 人工签收通过后，再按授权统一物理清理 6 个已移出打包清单的旧 `.umap` 目录（`CoastClub`、`RidgeClub`、`CoastFinal`、`BudgetValley`、`BudgetBend`、`CoastalLoop`、`ExpresswayMorning`、`ExpresswayAmber` 中不再使用的旧地图资产）并执行本地 commit。
