# 当前进度

更新：2026-12-06。开发路线已升级至 V3（[development-plan.md](development-plan.md)，旧 V2 归档于 [development-plan-v2-2026-10.md](archive/development-plan-v2-2026-10.md)）；历史流水账（2026-09 至 2026-11-23 原全文）完整归档于 [current-progress-2026-11-23.md](archive/current-progress-2026-11-23.md)，不再堆积在本文。

## AI 训练玩法重构与可见成长体系：3D 同屏群车演化、6 关课题、赛道实时带教与 6 车锦标赛（2026-12-06，本地未提交，[AI-FUN-REWORK-2026](tasks/AI-FUN-REWORK-2026.md)）

1. **Phase 1（3D 同屏群车演化训练场）**：新增 `src/ai/live_evolution.py`（`LiveEvolutionSession`），多线程并行驱动 12 辆候选 AI 车 + 1 辆上代冠军银色参考车运行在权威 120 Hz C++20 物理核中（支持 `1x/2x/4x` 倍速与暂停，扇入缩放扰动 + 分层 RMS 归一化精英锚定 ES 持续爬坡，零关闭碰撞、显式暴露 `solver_issues`）；在 `tools/ue5/ue5_game_host.py` 与 UE5 C++ 实装 `AIFLEET` 16 槽渲染池、`AIMARK` 3D 发光历史纪录光门与课题终点龙门、`AIEVO` 实时战报及高广航拍观战视角。
2. **Phase 2（6 大短平快闯关课题、可见性格与学院首页）**：在 `src/ai/scenarios.py` 新增 6 阶 10~25 秒明确定级课题与统一通关裁决；在 `src/ai/policy_runtime.py` 新增 `modulate_driving_action()` 将 4 大风格显式映射为曲率限速/油门/抽头超车意图；在 `src/ai/roster.py` 无损扩展课题通关、驾驶指纹标签与锦标赛战绩；在 `CoastalAtelierUI.cpp` 重构「AI 车手学院」默认玩家界面并将全部原科研超参/4 指标曲线/驾照/试验台导出收拢至右上角「实验室参数」一键切换视图。
3. **Phase 3–4（零切图赛道带教与 6 车 AI 锦标赛 / 1v1 宿敌）**：在 `src/ai/game_training.py` 新增 1 秒原地 L2 锚定 DAgger 拟合 `quick_inplace_dagger_fit()`，实装 `[1~4]` 现场 B-Spec 教练指令、`[G/B]` 即时夸奖/纠错、`[F]` 原地绘制青色发光教学走线 `ADREF` 与 `[Space]` 当场学会复现；新增 `src/ai/grand_prix.py`（`GrandPrixSession` 与 `RivalDueller`），支持 2~6 车错位发车真实互相感知竞速、`[Tab]` 自动/手动导播切机位、右上 F1 排名榜 `AIRACE`、战绩落盘与玩家亲自迎战自训 AI 的 1v1 实体宿敌对决。
4. **前端视觉重构与验证打包**：将「AI 车手学院」与 3D 赛场 HUD 全面重构为 Coastal Atelier 全幅摄影视觉体系（透视 3D 展台实车底衬、6 张满幅 1280×720 实景闯关卡片、右栏电影级主视觉大图 + 大字数值 KPI + 6 格视觉通关条、图标化性格块、图文竞技舞台卡、F1 涂装色条榜单与原生键帽控制栏，正文文字压减约 70%）。
5. **全链路性能优化、卡顿与训练原地撞墙根治（2026-12-06）**：（1）在 C++20 `fast_game_engine` 零 ABI 破坏新增 128 项精确落车稳态重置缓存、单次释放 GIL 批量步进 `fast_game_step_batch` 与原生 48 维观测 `fast_game_extract_obs`（全 6 图与 Python 误差 `0.00e+00`，`reset` `7.71–15.64 ms → 0.023–0.037 ms`）；向量化 PPO Critic 批量前向与 ES 动态环境队列认领及均值/精英并发评估，实测 8 线程 PPO `3,366 → 7,753 steps/s`（**2.30×**）、ES `3,792 → 8,684 steps/s`（**2.29×**）；将 3D 群车演化与 6 车锦标赛升级为并发初始化 + **60 Hz 视觉子步**（单帧 `0.43–0.82 ms`），修复 `ue5_game_host.py` 中 `SNAP` `sim_t` 恒为 `0` 导致 UE5 `PoseRing` 插值失效与 1000 Hz 空转 Bug，并在 `CareerBridgeGameMode.cpp` 按固定 `SlotId` 映射车队渲染池 + 倍速速度前馈平滑消除错位飞车。（2）根治「上一轮怎么撞这一轮还怎么撞」：将弯道奖励限速预算与 `modulate_driving_action("racer")` 对齐至 `DriverAssist` 真实 `4.5 m/s²` 侧向限幅并禁止急弯强推油门；校准 6 关物理限时；将 3D 群车演化升级为「解耦 AWR 策略梯度 + 陪练探索（不参评冠军）+ OU 动作探索 + 子空间/对称 ES」并消除龟爬排名死锁；为后台 PPO 增加 AR(1) 时间相关探索噪声、12-epoch Critic 预热与 `continue` 防退步软回锚。纯神经网络实测：`ch_first_curve` 第 2 代即 `159 m → 341 m`、`ch_coast_apex` 第 5 代 `601 m` 零碰通关、`ch_ridge_hairpin` 突破 `381 m` 死锁达 `734 m` 零碰、`ch_loop_duel` 第 3 代冲至 `806 m`，后台高速 PPO 由暴跌 `372 m` 转为 `720.8 m → 749.7 m` 零碰突破。Ruff 0 错、全仓 `pytest --collect-only` **3,508 项零错**、5 套核心回归 **180 passed**；UE5 5.8 Shipping 独立版与热植入 `SimBundle`（`302.9 MB`，零 PyTorch 污染，9/9 地图 `0.107–0.210 ms/tick`，`emerg=0`）全通。待用户运行 `launchers/game-ue5-standalone.cmd` 上机体验签收。

## 高级动态地图「四季山海长廊」（four-seasons）：四季流转、飘零落叶、烈日夕阳与雷暴大雨（2026-12-06，本地未提交）

1. **动态天时气象导演、真实物理耦合与程序化气象音效**：新增 `src/dynamic_weather.py`（6 章节 C¹ 平滑循环状态机：春樱初晴 -> 夏烈日艳阳 -> 夏末烈日夕阳 -> 骤雨电闪雷鸣 -> 秋落叶金风 -> 冬霜雪山海，随里程与时间自然无缝演进，并支持驾驶期按 `K` 手动平滑切换天时章节）、`tools/audio/generate_weather_audio.py` 与 `src/audio/weather.py`（5 份 44.1 kHz 程序化无版权 WAV：倾盆大雨循环、山风落叶循环与 3 段滚雷，已接入 `Soundscape` 并登记至 `docs/asset-register.csv`）；在 `tools/ue5/ue5_game_host.py` 注册第 9 张地图 `four-seasons`（`seed=53`、`road_shape="hills"`、无限滑窗弯坡高速），通过 C++20 `set_surface_zones(kind=0)` 实时联动干/湿/霜雪轮胎附着系数（`μ 1.00 -> 0.74 -> 0.82`），并广播 `WEATHER` UDP 遥测包。
2. **UE 5.8 写实 `-4 EV` 四季材质库、4 套 3D 气象 FX 与 `/Game/Maps/FourSeasons/FourSeasons.umap`**：新增 `ue5/Tools/build_four_seasons_map.py`，增量扩展全局 `MPC_CoastalAtmosphere`（保留既有 GUID，对既有 8 图零影响）并构建四季专属后处理 `M_PP_FourSeasons`（边缘镜头雨珠滑落与闪电天空辉光）、4 套 3D 气象 FX 网格与着色器（`SM_FS_Leaf` 春樱瓣/夏翠叶/秋五裂枫叶/冬六角雪花、`SM_FS_RainStreak` 十字雨丝、`SM_FS_LightningBolt` HDR 蓝白闪电、`SM_FS_Spray` 暴雨湿地后轮高速水雾喷溅）以及精确对齐 CoastalDrive `-4 EV` 线性 PBR 色板的四季山林/草坡/海面/覆雪/暴雨涟漪沥青材质（中和源瓦片暖偏顶点色、根除冬白底色串入秋枫、清理 3 项未引用冗余材质使 `shader_prewarm_manifest.json` 283 项零缺失，304 处 HISM/网格重绑、16 块弯坡滑窗瓦片池）。
3. **UE5 C++ 运行时大气/积雨云/粒子/闪电与驾驶舱保护**：在 `CareerBridgeGameMode.h/.cpp` 实装动态太阳轨/色温、`SkyAtmosphere` 实时瑞利散射（恢复晴空深钴蓝、夕阳海平线熔金落日圆盘与水面/沥青金色光带、暗青雷暴天空）、`VolumetricCloud` 雷暴压低增厚积雨云、高度雾、低频天光重捕、自动车灯，以及同帧批更新 360 枚带尾流卷扬的 3D 飘零落叶/樱瓣/雪花、720 条相对车速斜雨丝、42 段多分支锯齿闪电与 64 枚主车/社会车湿地后轮水雾喷溅，并为 3D 驾驶舱视角（`CameraModeIdx == 3`）加装车厢内排除气泡杜绝雨叶穿模；在 `CoastalAtelierUI.cpp` 完整更新主页卡片（`三主题高速`、`9 条山海路线`、`9 图`）、「无限高速」置顶卡、「自由探索」9 地图网格及驾驶顶部天时 HUD 胶囊，配套刷新零 HUD `1280×720` v4 全景封面 `ue5/Content/UI/maps/four-seasons.png`。
4. **验证与打包状态**：Ruff 0 错（全部新增与改动文件）；`test_four_seasons.py` + `test_ue5_game_host.py` + `test_game_fast_backend.py` 共 **129 passed in 28.24s**；UE5 5.8 Shipping 独立版 0 错编译、Cook 并打包完成（`4m 24s`，`SimBundle` `302.9 MB`，9/9 地图隔离校验全通，`four-seasons` `0.268 ms/tick`、`emerg=0`）；冷启动着色器预编译实测 `SHADER_PREWARM_DONE elapsed_s=3.332 assets_warmed=283 missing_assets=0`，后续启动 `SHADER_PREWARM_SKIPPED_CACHED elapsed_s=0.001`；已完成 v4 全部 6 天时章节、`-CamMode=3` 暴雨 3D 驾驶舱视角以及 `Home` / `EndlessHighway` / `MapSelect` 共 10 组 `1600×900` Shipping 实机截屏逐张审验（`logs/four-seasons-verify/`）。
5. **实机体验反馈专项修复与性能/车灯升级（2026-12-06，本地未提交）**：
   1. **修复无限高速进入四季地图错跳旧高速**：修正 `CareerBridgeGameMode.cpp` 中 `StartEndlessHighway()` 仅二选一判断 `expressway-amber / expressway-morning` 导致选中 `four-seasons` 时回退到晴晨高速的缺陷，同步补齐 `ActivateHomeCard()` 的 `four-seasons` 状态保留。
   2. **升级雷暴/黄昏双远近自动车灯与 `L` 键手控**：将单灯近地弱光升级为按 `-4 EV` 标定的左右双主远近光（雷暴 `780,000 cd × 2`、射程 `115 m`）+ 中置近景广角铺路补光（`48,000 cd`，零投影开销）与前灯罩增亮；默认 `自动` 模式在雷暴/降雨/夕阳/冬雪/黄昏图自动开启，驾驶期按 `L` 可在 `自动 / 常亮 / 关闭` 间循环切换并在顶部天时胶囊与快捷键栏显式提示。
   3. **延长各天时章节停留时长**：在 `src/dynamic_weather.py` 将四季轮回跨度从 `3600 m / 220 s` 提升至 `10800 m / 540 s`（菜单 `300 s`）并加入 `58%` 稳定停留平台 + `42%` C¹ 平滑过渡，单章节高速巡航沉浸时长由约 10 秒提升至约 40–50 秒。
   4. **根治周期卡顿与全面性能优化**：在 `FourSeasons` 启用 UE5 分帧实时天光捕获（`bRealTimeCapture=true`、`CubemapResolution=128`、`r.SkyLight.RealTimeReflectionCapture.TimeSlice=1`）彻底移除 `UpdateDynamicWeatherVisuals()` 内每 0.75 s 触发 34 ms 渲染线程冻结的 `RecaptureSky()` 与每帧冗余 `MarkRenderStateDirty()`；增加太阳/大气/雾/MPC 变化阈值防抖与 3D 气象粒子零分配复用+空态隐藏跳过 GPU 提交；在 `OptimizeSceneActors()` 为植被 HISM 设置 `WorldPositionOffsetDisableDistance`（草花 `65 m`、灌木 `95 m`、乔木 `110 m`）并收敛无限高速草花/小灌木剔除距离；优化三档画质预设与 `DefaultEngine.ini`（默认均衡档采用 3 级联阴影、半分辨率时域 SSR、28 步体积云与 `NaniteMaxPixelsPerEdge=1.0`）。
   5. **实测验证**：Ruff 0 错、`tests/test_four_seasons.py` **7/7 passed**（含新增 20 秒雷暴章节停留回归）；UE5 5.8 Shipping 独立版 0 错重编打包（`2m 4s`，9/9 地图隔离校验 `0.110–0.239 ms/tick`、`emerg=0`）；同机 `1600×900` Shipping `-PerfBench` 对比：`FourSeasons` 雷暴均帧 `104.3 → 117.5 FPS`，最高帧耗时 `50.32 → 14.03 ms`（渲染线程峰值 `34.02 → 6.30 ms`，`>16.67 ms` 与 `>33.33 ms` 卡顿帧均由 `8 → 0`）；18 车繁忙无限高速 `-PerfEndless -MapId=four-seasons` 确认进入 `level=FourSeasons run_mode=endless`，连续 2,264 帧平均 `102.9 FPS`、最高仅 `11.63 ms`（`>16.67 ms` **0 帧**，跨瓦片帧 `9.88 ms`）；终轮追车与 3D 驾驶舱雷暴车灯截屏（`logs/four-seasons-verify/CareerUE-fs_v5_storm_chase-live.png` 与 `CareerUE-fs_v5_storm_cockpit-live.png`）肉眼审验通过。待用户运行 `launchers/game-ue5-standalone.cmd` 上机体验签收。

## 开源免版税音乐库扩充、全维度音效升级与多电台/场景歌单系统（2026-12-06，本地未提交）

1. **曲库扩充（3 首 → 25 首，9.5 min → 81.6 min）**：新增可复现管线 `tools/audio/prepare_music.py`，在保留原 3 首 WAV（含 `home-coast.wav` 逐字节不变）基础上，新增来自 5 位作者（Kevin MacLeod / section31 / cynicmusic / Eric Matyas / omfgdude）的 22 首 **CC0 1.0 / CC BY 4.0** 完整开源曲目，统一两遍 `-18 LUFS / -4.5 dBTP` 响度标准化、40 ms 淡入并编码为 44.1 kHz 立体声 OGG Vorbis（`-q:a 6`，零新增 DLL，SimBundle 原生 OpenAL 流式解码）；完整登记 `assets/game/audio/music-sources.json`、`upgrade-manifest.json`、`License.txt` 与 `docs/asset-register.csv`。
2. **多电台、场景专属 BGM 与赛道随行**：升级 `src/audio/music.py`、`src/settings.py`、`src/soundscape.py`、`tools/ue5/ue5_game_host.py` 与 UE5 前端（`CareerBridgeGameMode.h/.cpp`、`CoastalAtelierUI.cpp`），提供 **关闭 + 6 大主题电台**（海岸 FM / 夜驰 FM / 疾速 FM / 晴野 FM / 黑胶爵士 FM / 场景随行 FM，向后兼容旧 `audio.json` 索引 0–2），支持歌单自然连播、暂停续播、**4 类非驾驶场景专属 BGM**（主页 / 海岸车库 / AI 训练工坊 / 赛事简报）、**全 9 张赛道地图专属「场景随行」歌单**（含 `four-seasons` 四季山海长廊）以及 **`B` / `]` 键与设置页步进器手切上一首/下一首**。
3. **24 项物理驱动音效与自然生态氛围（SFX-01，`1.85 MB`）**：新增可复现管线 `tools/audio/prepare_sfx.py` 与 `assets/game/audio/sfx-manifest.json`，采集加工 17 项 **CC0 1.0** 真实物理实录（OpenGameArt / Freesound）+ 7 项项目原创机械/和声合成，并落地 `src/audio/vehicle_fx.py`、`src/audio/ambient.py` 与扩展 `src/audio/cues.py`：
   1. 车辆机械与 3D 车流层：换挡拨叉声、高转升挡/急松油排气回火与涡轮泄压嘶声、ABS 液压脉动循环、直齿倒挡齿轮轻啸、发车启动点火、车载鸣笛（`J` / 手柄左摇杆）、原地安全复位反馈音，以及基于相对位置与速度的 **3D 立体声高速错车/超车呼啸（3 变体）**；
   2. 全 9 图自然生态与雨天湿路层：海浪拍岸、山林风与鸟鸣、南欧田园微风蝉鸣、山谷清溪水声（按车速与降雨自动让位）以及雨天高速行驶轮胎水花溅射循环；
   3. 车库与交互层：选车试轰油门（`car_rev`）、换漆喷涂雾化（`paint_spray`）、改装棘轮扳手（`garage_wrench`）、AI 接入/接管提示音、绕桩过门清脆通过音及切视角相机快门声（`camera`）。
4. **验证与打包状态**：Ruff 0 错；5 套音频与宿主回归（`test_audio_settings.py` + `test_audio_upgrade.py` + `test_soundscape.py` + `test_impact_audio.py` + `test_ue5_game_host.py`）**136 passed in 26.69s**；首次 `--config Shipping` 打包通过（`2m 35s`，含 25 首音乐与电台 UI 全部编入 `CoastalCareerUE.exe`）；音效阶段重跑 `--config Shipping` 时，`CareerBridgeGameMode.cpp` 0 错通过，但因工作区并行未提交的「3D 群车演化」改动在 `CoastalAtelierUI.cpp:1746` 引用未声明标识符 `FBold16` 阻断 UBT（退出码 6，保留他人改动未覆盖），遂执行 `--embed-only` 完成自包含 `SimBundle`（`302.9 MB`）隔离校验（**25/25 曲目 + 5/5 生态氛围 + 19/19 SFX OpenAL 解码全通、9/9 地图 `0.140–0.254 ms/tick`、`emerg=0`** + UDP 握手）并热植入 `ue5/Packaged/Windows`（除需重编 EXE 的 `J` 键鸣笛与 `C` 键相机快门外，全部音乐、电台与 22 项新音效已即时生效）。待用户运行 `launchers/game-ue5-standalone.cmd` 上机实听签收。

## AI 训练玩法深度打磨与 Codex 双轮交叉审计（2026-12-05，本地未提交，[ADS-PLATFORM-V2](tasks/ADS-PLATFORM-V2.md)）

联合本机 Codex（`gpt-6.2-sol` / `high`）完成首轮玩法与缺陷只读审计及次轮全量 Diff 独立审查（含 MSVC `/Zs` 双翻译单元校验），根治 6 项 P0 完整性缺陷并落地高价值玩法升级：统一策略/BC 预热/跨宽度蒸馏/课程晋级权重来源（缺失权重显式报错不静默回退）；按场景/路面/车流/车辆配置严格隔离曲线与 `best_m` 并按 `_rank()` 择优；`Session.start()` 新增 `traffic_span=540.0` 实现训练、试跑与幽灵 100% 同车流起跑并修复环岛跨圈里程与幽灵撞毁早停时长；`DemoBufferStore` 扩展按车手/路面隔离 DAgger 救车样本、区分主动滑行与空转、逐验证种子安全非退步校验与写盘失败独立待重试队列；驾照盲测升级零碰撞/过科硬门槛（旧档自动复核、验证种子全移出 `0..99`、固定赛段注入独立风/附着工况）并开放五维雷达一键「补练」弱项；新增 30 秒高响应训练预算、PPO 晋级 Critic 重校准、实时阶段标签/曲线入选分层/最近失误路桩热点、名册 3 种子车手 PK 与可选 3D 对比幽灵（含「战规则」与名册行「PK/对手」及长名省略）、神经网络真实运动学 3D 预测轨迹带 `ADTRAJ` 以及 20 Hz `AIGHOST` 实时幽灵差值胶囊与 `1.5 s` X-Ray 帧龄保护。

验证：Ruff 0 错、全仓 `pytest --collect-only` **3,489 项零错**、4 套核心回归 **171 passed in 60.34s**（含辅助任务计时还原断言与 `test_ai_studio_expansion.py` 40/40）；30 秒实训实测 ES 沿海 S 弯 `21 轮 / 41.8k 步`、PPO 暮金 6 车 `23 轮 / 47.8k 步 (140.6→401.1 m)`、驾照盲测 `solver=0` 且准确标出弱项、3 种子 PK 与 `AIXRAY/AIGHOST/ADTRAJ/GHOST` 36/36 回环包全通；并追加根治 `CoastalAtelierUI.cpp` 名册构建与偏好同步误留在 `RebuildSettingsRows()` 导致「进阶」页车手名册为空的 Bug（拆出 `RebuildAiStudioWidgets()` 随 `StateRevision` 刷新、补齐内联「改名」与「试跑幽灵 / 切回自动」条、放宽「性格」页权重数值框至 `56px` 消除 `1.00x` 裁切、修复学习示范/PK/考评覆盖训练计时为 `00:02`）；UE5 5.8 Shipping 独立版 0 错重打包（`1m 59s`，`SimBundle` `211.9 MB`，8/8 地图隔离校验全通 `0.100–0.198 ms/tick`，`emerg=0`），隔离副本全三页签 `1600×900` 实机截屏（`logs/ai-studio-polish-v3/AtelierUI-AiTraining-polish_v3.png`、`tab1_style_v5.png`、`tab2_roster_v4.png`）逐张肉眼审验零重叠零裁切。待用户运行 `launchers/game-ue5-standalone.cmd` 上机体验签收。

## AI 工坊独立存档与纠偏修复（2026-12-05，本地未提交，[ADS-PLATFORM-V2](tasks/ADS-PLATFORM-V2.md)）

车手独立保存最近 64 个曲线点、按场景分列最佳成绩、累计步数、归因统计、试跑快照与执照报告（`roster/<driver_id>.state.json`），兼容并自动迁移旧全局 `studio_state.json`。切换与克隆车手完整保留历史，同场景同路面续训保留并追加曲线与步数，提前停止也结算已采样步数，新车手自动去重编号。纠偏按场景优先选样，过滤断连与无输入空转帧，结合安全自回放锚点与权重 L2 锚定正则做 3 档信赖域择优，纠偏与盲测结果直显工坊横幅与 Toast；退出前自动提交示教缓冲与工坊偏好，UE5 等待后端正常退出超时放宽至 `2500 ms`。

验证：Ruff 0 错、全仓 `pytest --collect-only` **3,482 项零错**、4 套核心回归 **164 passed in 42.20s**；6 赛道实跑 + 幽灵录制 + X-Ray 透视全通（6/6 `drive_emerg=0`）、5 项未见种子盲测驾照考评（修复 `ridge-club` 坡道出生 `settle_on_road` 误扣 30 分，达成 `solver_issues=0`）、120 Hz 试验台对比导出可加载复验通过；在用户真实存档只读副本上端到端复测（1,789 帧完整读取，旧档 4 个同名车手自动编号消歧为 `#2/#3/#4`，往返切车手 18 点曲线零丢失，`drv-cbd313c6` 纠偏 `684.1→735.2 m` / 事故 `1→0` / MSE `0.146→0.135` / 升至 `Gen 3`，开启 `BC 预热`续训零退步并记账 `48,516` 步重载完整）；同步根治 `continue` 模式 `BC 预热`灾难性遗忘、课程晋级探索/动量未刷新、接管后 3D 轨迹带 `ADTRAJ` 滞留、6 秒救车 0 有效帧 HUD 胶囊卡死、按 `T` 交还 AI 吞掉保存 Toast、示范录制期误按 `T` 激活 AI、`baseline==model` 幽灵重合，以及多轮 UI/HUD 精修（多赛道存档纪录与曲线来源标注、分赛道定向清样、名册悬浮档案卡、常驻教练建议、实机截屏定位并修复成绩摘要与五维雷达重叠）；UE5 5.8 Shipping 独立版 0 错打包（`2m 11s`，`SimBundle` `211.8 MB`，8/8 地图隔离校验全通 `0.110–0.205 ms/tick`，`emerg=0`），隔离副本实机 `1600×900` 截屏审验零重叠零裁切。待用户运行 `launchers/game-ue5-standalone.cmd` 上机体验签收。

## AI 训练工坊 21 项缺陷排查与修复（2026-12-05，本地未提交，[ADS-PLATFORM-V2](tasks/ADS-PLATFORM-V2.md)）

联合本机 Codex（`gpt-6.2-sol` / `high`）与主控交叉审计并根治 AI 训练模式全链路 **21 项真实缺陷**（含存档损坏启动崩溃、原子检查点提交、DAgger 退步拒收、示范采样步前对齐与过滤倒车、课程开课与晋级状态同步、盲测取消与未见种子隔离、试跑车流透传、环岛幽灵计时、重开/有限赛段回绕保持试跑与湿地物理、跨图与早停试跑恢复、表单偏好与任务时长分离、PPO 首轮预热重算与多轮探索脉冲、ES 同分平均秩与非超时区分、旧代执照清理、UDP `STATE` 裁剪与失败重试、X-Ray 与训练奖励对齐、异步试验台对比报告导出及 UE5 表单即时同步与切车手回填）。已完成补丁合入与 3 处边界加固：Ruff 0 错、全仓 `pytest --collect-only` **3,467 项零错**、4 套核心回归 **149 passed in 30.17s**；UE5 5.8 Shipping 独立版 0 错编译打包（`2m 10s`，`SimBundle` `211.8 MB`，8/8 地图隔离校验全通 `0.104–0.215 ms/tick`，`emerg=0`）。待用户运行 `launchers/game-ue5-standalone.cmd` 上机体验签收。

## 智能驾驶仿真平台二期：工业规控、18 场景、CUDA 全范式训练与 UE5 视觉闭环（2026-12-04，本地未提交，[ADS-PLATFORM-V2](tasks/ADS-PLATFORM-V2.md)）

1. **Stage 0 基线提交整理**：已将既有 V1/试验台/AI 工坊 70 项成果拆分为 3 笔纯本地提交（`2205afb9`、`7ade4843`、`b1919209`），未推送远端。
2. **Stage 1 工业级规控 PNC 升级与 90° 垂直 APA**：新增 `src/ads/perception_tracker.py`（Kalman MOT 遮挡航迹保持）、`src/ads/prediction.py`（转向灯/横向速度加塞意图预测与急刹/横穿外推）与 `src/ads/planners/st_optimizer.py`（2D S-T 速度规划优化），扩展 `HybridAStarPlanner` 支持 90° 垂直窄车位自动泊车（`apa_perpendicular_park.json`）。11 场景 SIL 中 `Frenet+HybridA*+MPC` 在理想感知与 100 ms 真实遮挡噪声感知下均达 **90.9%（10/11，79.8/80.7 分，0 求解器应急）**，侧方与垂直 APA 均 0 碰撞入库。
3. **Stage 2 C++20 横穿原语、18 场景与自动化对抗挖坑器**：在 `fast_game_engine.hpp/.cpp` 零 ABI 破坏新增 `fast_game_set_crossing_actors` 与 2D SAT 碰撞（重编 3 个 DLL 后 `test_game_fast_backend.py` 30/30 通过）；场景库扩至 **18 场**（新增遮挡鬼探头、无保护路口、车队连环急刹、暴雨对开弯道、双侧汇流、双车道慢车超车、传感延迟降级与垂直 APA）；落地 `tools/ads/find_corner_cases.py`，在 `highway_cutin_dry` 上自动挖出 2 例高危碰撞边界场景（最高 `severity=221.8`）并导出标准 JSON。
4. **Stage 3 RTX 4060 CUDA 多核训练与 UE5 640×360 纯视觉端到端闭环**：
   1. 升级 `tools/ads/train_ads_rl.py` 支持 Windows `SubprocVecEnv` 与留出评估最优保存，在 RTX 4060 CUDA 上完成 49k Residual-Frenet PPO（`178.8 steps/s`，留出峰值 `86.3`、0 碰撞）、24k Off-Policy SAC（`134.6 steps/s`，留出单调升至 `90.0`、`100%` 通过、0 碰撞）与 24k `6x64x64` BEV-CNN PPO（`108.4 steps/s`，留出峰值 `78.1`、0 碰撞）；
   2. 落地 `src/ads/vision_e2e.py`、`tools/ads/collect_ue5_vision_dataset.py`（`--no-overlay` 零调试带泄露采集）与 `tools/ads/train_vision_e2e.py`，采集 853 帧纯净 640×360 RGB + 控制真值，55.3 s 训练出 `best_vision_e2e.pt`（`best_val_loss = 0.00219`，`val_steer_mae ~ 0.022`），并接入 UE5 实时像素闭环实跑 `ramp_merge_dense` 连续推理 86 帧、`105.6 km/h` 无碰撞行驶 `355.8 m`。
5. **Stage 4 UE5 5.8 `ADPRED`/`ADSHUD`、Shipping 独立包与 18 场景 6 算法大比武**：在 UE5 C++ 实装 3D 预测轨迹带 `ADPRED` 与顶部遥测胶囊 `ADSHUD`，`build_standalone_ue5_game.py --config Shipping` 0 错打包（`SimBundle` `211.7 MB`，零 PyTorch，8/8 隔离校验全通 `0.158–0.287 ms/tick`，`emerg=0`）；实景截屏落盘 `logs/ads-ue5-verify/ads_v2_ghost_pred_hud.png` 与 `ads_v2_vision_e2e_live.png` 并审验通过。
6. **2026-12-05 AI/ADS 全链路缺陷排查与至臻打磨**：根治 16 项真实工程缺陷——将横向 MPC 升级为基于 `VehicleConfig` 真实侧偏刚度与齿条群延迟的 5 状态增广 Riccati MPC + 连续折线投影与防微刹死区，修复 `FrenetLatticePlanner` 曲率缓存符号与横穿行人旋转包络（消除路边行人假阻塞与 188 次求解器异常）、`KalmanMOTTracker` 横穿航向畸变、`STSpeedOptimizer` 制动速度上界反向逻辑、`HybridAStarPlanner` 末段早停、`LearnedPolicyADAgent` 缺失 MOT/APA 泊车/高层动作、`NumpyMLPModel` 多余 `tanh` 失真（实现 SB3 PPO `1.86e-09` 与 SAC `5.96e-08` 逐位无损纯 NumPy 加速）、`train_vision_e2e.py` 随机切分时序泄露（升级连续时间块留出 `val_loss=0.02115`），以及 AI 工坊 `lab_bridge.py` 侧偏角 57.3× 单位错误、`observation.py` 坡道特征失配、`game_training.py` 切车手无法试跑与 `ue5_game_host.py` AI 轨迹带跟车道问题。最终 18 场景 × 6 算法双套件总榜（`logs/ads-bench/v2-final-18sc-realistic` / `v2-final-18sc-ideal`）：100 ms 真实噪声感知下 5 大智驾算法 **0/90 回合零碰撞**，`Frenet+HybridA*+MPC` **100.0%（18/18，89.2 分，Jerk 1.86，3.53 ms/步，0 应急）** 居首，`SB3-PPO-49k` **94.4%（89.1 分，0 碰撞，3.51 ms/步提速 10.1×，solver 188→2）**，`Frenet+HybridA*+PurePursuit` **100.0%（88.2 分，0 碰撞）**，`SB3-SAC-24k` **94.4%（87.9 分，0 碰撞，3.50 ms/步提速 17.6×）**，`SB3-BEV-CNN-24k` **100.0%（87.3 分 +22.0，0 碰撞，Jerk 1.72）**；理想感知下 `Frenet+HybridA*+MPC` **100.0%（89.9 分）**、`SB3-SAC-24k` **100.0%（89.3 分）**。
7. **2026-12-05 游戏内 AI 训练工坊「试驾中断 / 返回清空 / 长训停滞」全链路根治与新手引导重构**：定位并根治三大实机痛点——（1）**消除试驾突然中断**：移除 `ue5_game_host.py` 中 5 秒 DAgger 接管自动踢回菜单、30 秒硬截断与单次擦碰即中断的逻辑，改为持续试跑 + 6 秒自动后台入库救车样本 + 按 `T` 无缝交还当前训练 AI + 仅玩家按 `Esc` 点「返回 AI 训练工坊」时退出；（2）**工坊全状态持久化防刷新丢失**：在 `game_training.py` 落地 `studio_state.json` 原子持久化并在 `CareerBridgeGameMode.h/.cpp` 与 `CoastalAtelierUI.cpp` 实装首次同步回填与跨图前 `save_ai_prefs`，确保试跑切图或重启后训练曲线、评估点、失败归因与全部参数（场景/路面/算法/隐藏层/奖励滑块）完整保留；（3）**根治长时训练停滞**：修复默认隐藏层失配静默清零（支持 `32/64/96/128` 与真实 BC 蒸馏）、修复原地停滞奖励漏洞与碰撞瞬态加速度尖峰、移除短周期强拉回锚导致的 20 秒冻结、放开 ES 动态视野并加入周期性探索脉冲。45 秒实测持续爬升：`续训 ES 沿海 S 弯` **`182m → 421m`（100% 零碰撞）**、`从零 PPO 暮金高速 6 车` **`104m → 633m`（25%/50%/75%/100% 四分位 `173→531→595→633m`）**、`128 维实存车手 ES 续训` **`499m → 547m`**。Ruff 0 错、6 套核心回归 **154 passed in 59.29s**；UE5 5.8 Shipping 重编通过（`SimBundle` `211.8 MB`，零 PyTorch，8/8 隔离校验 `0.097–0.203 ms/tick`，`emerg=0`），1600×900 实机截屏审验零裁切。待用户上机体验签收。

## 智能驾驶仿真与训练平台主干构建（2026-12-04，已本地提交 `b1919209`，[ADS-PLATFORM-V1](tasks/ADS-PLATFORM-V1.md)）

1. **RTX 4060 CUDA 训练环境配齐与独立包零污染隔离**：在 `.venv`（Python 3.14.2）完成 PyTorch `2.11.0+cu128`、Stable-Baselines3 `2.9.2` 与 SciPy `1.18.1` 安装与 GPU 实算验证，同时保持独立游戏 `SimBundle` 零 PyTorch 污染（`211.7 MB`）。
2. **P1 物理世界原语、10 场景与多模态感知**：在 C++20 `fast_game_engine` 新增 ABI 零破坏的静态 OBB 碰撞（最多 64 项）、空间区域与单轮对开路面附着区（最多 16 项，联动 NPC 施工封道避让）及确定性脚本事件触发器（最多 16 项）；新增 `src/ads/`（`types.py`、`world_map.py`、`scenario.py`、`perception.py`）与 `scenarios/ads/*.json` 全部 10 个标准化智驾场景，支持理想真值、遮挡/噪声/延迟统计感知、72 线 2D LiDAR 与 `6x64x64` BEV 鸟瞰栅格。
3. **P2–P3 标准分层规控栈、多核 SIL 评测与双后端多范式训练**：实现可热插拔 `ADAgent` / `TrajectoryPlanner` / `TrajectoryController` 协议、`FrenetLatticePlanner`、三阶段 `HybridAStarPlanner`（侧方自动泊车 APA 零碰撞入库）、双线性 Tustin 离散化 `LateralMPCController` 与 `PurePursuitTracker`；落地 `src/ads/evaluator.py` + `tools/ads/run_benchmark.py`（JSON/Markdown/SVG-HTML/120 Hz `LabRecord` 导出）及 `ADSUniversalGymEnv`（`vector`/`lidar`/`bev` × `direct`/`residual_frenet`/`high_level` 全部 9 组合通过 `check_env`）+ `tools/ads/train_ads_rl.py`（RTX 4060 CUDA PPO/SAC/TD3 + BEV CNN + 纯 NumPy ES + 专家示范 BC 采集）。4 方 10 场景理想感知对比：`Frenet+HybridA*+PurePursuit` 70%（73.2 分）、CUDA 训练 `SB3-ppo_vector_residual_frenet` 70%（71.7 分，总碰撞最低仅 1 次）、`RuleBaseline-48D` 60%（70.1 分，3 碰撞）、`Frenet+HybridA*+MPC` 60%（63.4 分，含 APA 0 碰撞完赛）；4 场景真实噪声感知（遮挡+噪声+100 ms 延迟）+ `LabRecord` 导出：`Frenet+HybridA*+MPC` **100% (4/4, 88.4 分, 0 碰撞, 0 求解器异常)** 居首。
4. **P4 UE5 5.8 3D 调试叠加与离线相机采集**：在 `CareerBridgeGameMode.h/.cpp` 实装 `ADTRAJ`（3D 发光规划轨迹带）、`ADOBS`（3D 障碍物实体标）、`ADPERC`（青色感知追踪框）与可选 `-CaptureCameraDir=<dir> -CaptureFps=<fps>` 640×360 前视 RGB+JSON 采集钩子，新增 `tools/ads/replay_in_ue5.py`；Ruff 0 错、全仓 `pytest --collect-only` 3,431 项零错收集、139 项回归全通；UE5 Shipping 独立版 0 错编译打包并通过 8/8 地图隔离校验（`0.173–0.284 ms/tick`，`emerg=0`），实景截图与离线前视相机帧已落盘 `logs/ads-ue5-verify/` 审验。待用户上机体验签收。

## AI 训练工坊与演化实验室大规模拓展（2026-12-04，本地未提交，[AI-STUDIO-EXPANSION-2026](tasks/AI-STUDIO-EXPANSION-2026.md)）

1. **C++20 对抗交通与物理工况升维**：在 `native/fast_solver/fast_game_traffic.hpp` 与 `fast_game_engine.hpp/.cpp` 新增 ABI 兼容对抗交通接口（前车急刹、临道加塞、双闪故障占道，`mode=0` 与既有基线逐位一致），在 `src/game_fast_backend.py` 与 `src/session.py` 暴露路面附着系数 `asphalt_mu`、横风与对抗交通强度；重编 3 个 C++20 DLL 后 `test_game_fast_backend.py` 30/30 通过。
2. **多场景、多算法、人机共训与盲测执照**：新增 `src/ai/scenarios.py`、`src/ai/roster.py`、`src/ai/xray.py`、`src/ai/lab_bridge.py`，全面升级 `highway_env.py`、`ppo_training.py` 与 `game_training.py`，支持 6 大训练场景（暮金高速、晴晨高速、沿海 S 弯、山脊双回头弯、碧海环岛赛道、突发险情高速）、3 档路面附着（干/湿/暴雨横风）、5 项可调奖励函数权重与 4 套风格预设、多线程 PPO / ES 演化双算法（32/64/128 网络规模）、从零进化与科目一至科目五自动晋级、多车手名册持久化（切换/克隆/删除/导出 `.npz`）、人工示范 BC 与试跑接管自动 DAgger 纠错、5 项未见种子 AI 驾照盲测（含五维雷达分）、试跑规则对比幽灵车及 120 Hz 试验台定量复盘导出。
3. **UE5 5.8 前端与验证**：升级 `ue5_game_host.py`、`CareerBridgeGameMode.h/.cpp` 与 `CoastalAtelierUI.cpp` 为三页签「AI 训练工坊」、4 指标动态图、失败归因诊断与驾驶期 `AI 脑内透视` HUD（`Y` 键开关）；Ruff 0 错，125 项 AI/宿主/物理回归通过（含新增 `tests/test_ai_studio_expansion.py`）；UE5 Shipping 独立版 0 错打包，`SimBundle`（211.5 MB，零 PyTorch）8/8 地图隔离校验通过（`0.134–0.230 ms/tick`，`emerg=0`），独立包实测并行 PPO（`1,440 步/秒`）、盲测与试验台导出全通，1600×900 实机界面截图落盘 `logs/ai-studio-expansion/shots/AtelierUI-AiTraining-studio_v2.png` 并肉眼审验通过。待用户运行 `launchers/game-ue5-standalone.cmd` 上机体验签收。

## 玩家可操作的 AI 训练（2026-12-04，本地未提交）

主页新增「AI 训练」。可设 30 秒、1 分钟或 3 分钟，控制车流和学习率，随时停止。PPO 每轮更新后用固定留出种子测量 30 秒行驶距离，界面同时显示曲线、起始和最佳评估。最佳检查点可在暮金红岩高速试跑，回到训练面板查看里程与碰撞。120 项相关回归通过，独立版窗口已实测训练和试跑。见 [AI-TRAIN-PLAYER-01](tasks/AI-TRAIN-PLAYER-01.md)。

## AI 驾驶与训练课程（2026-12-04，本地未提交）

- Shipping 独立版默认使用规则驾驶。高速接管继承当前车道，滨海 S 弯按近端曲率限速。人工刹车即时接管，实驾遥测按物理帧标出人工和 AI 控制区间。
- 完成四级 BC／DAgger／PPO 课程、候选权重检查点、已有权重微调和未见种子评估。规则策略在 40 组 5 km 测试中全部完赛、0 碰撞。微调候选在 12 车关完成 8/10，在 18 车坡道关完成 3/10，继续作为实验权重。命令、对照与验收见 [AI-ENV-01](tasks/AI-ENV-01-CPP-GYM-RL.md#2026-12-04-驾驶策略与训练课程)。

## 车辆动力学试验台交互 Bug 全面排查与修复（2026-12-04，本地未提交状态，基线 `60c0c6d0`）

1. **修复 7 类独立试验台运行时崩溃**：
   1. 补齐 `VehicleLab.close()` 别名（修复 `src/main.py` 退出调用 `lab.close()` 触发 `AttributeError`）与 `self.offscreen` 属性（修复「保存车辆并试驾」`DesignLoopPanel.drive()` 崩溃）；
   2. 新增 `_LabShowBase(ShowBase)` 显式宿主接口（`skin_index`/`budget_origin`/`challenge_presets`）并令 `WorkshopPanel.begin_trial()` 使用 `backend="reference"`，根治独立试验台打开「新手工坊」崩溃与 A/B 评分因 `unsprung_enabled` 覆写全部失败的问题；
   3. 修复 `SchemesPanel.build_menu()` 销毁旧 `LabOptionMenu` 未从 `app._option_menus` 注销导致后续操作触发 Panda3D `AssertionError: !is_empty()`，同步禁用 `popupMarker_state` 并在 `VirtualDriverPanel.drive_slalom()` 透传 `workspace_path`；
   4. 修复 `ParameterHelp` 中 `tire_model` 触发 `KeyError` 与全部 39 项 `metric.std.*` 触发 `StopIteration`，补全 `sine_freq`/`chirp_end`/`dwell` 读数与协调控制下 `abs` 状态文案；
   5. 修复 `UE5TelemetryRecorder.build_record()` 缺少 `stopping_distance_m` 导致「载入 UE5 实驾遥测」在 `present_summary()` 触发 `KeyError`，同时对旧记录做兼容读取；
   6. 为 `steady_cornering_braking` 补齐可行默认预设，并在 `VehicleLab.update()` 补齐 `infeasible_precheck` / `steady_state_not_reached` 状态标签防止 `KeyError`。
2. **修复菜单、回放、时间轴、曲线、模态面板、焦点与 3D 视窗闪烁问题**：
   1. `LabOptionMenu` 禁止禁用态弹出、关闭时清除残留悬停高亮；修复长列表（22 项工况、21 项曲线组）弹出重叠触发按钮导致松开鼠标即误选闪闭的问题（改为上下空间不足时自动紧贴右侧展开，并解除裸 `B1RELEASE` 误关窗）；`VehicleLab.escape()` 在关闭已展开下拉菜单后立即返回，不再误关底层面板或退出程序；
   2. 根治实验完成后 3D 视窗概率闪烁：独立试验台切换为单线程同步渲染（移除 Windows WGL `threading-model /Draw` 并发管线）、在 `ScenePipeline` 屏蔽同尺寸 `window-event` 触发的 `FilterManager` 无意义 FBO 重建、消除试验完成后每帧 60 Hz 冗余摘要重绘与 `infeasible_precheck` 下 10 Hz 空转重建轨迹，并收紧视锥近平面（`0.4..1200`）与补齐路面/锥桶分层 `setDepthOffset` 防 Z-fighting；
   3. 修复试验完成后「单步」无响应、暂停/回放按钮文案不随状态更新、回放首帧/弹窗返回后 `dt` 跳帧、空时间轴拖动偏移与轨道点击 `pageSize` 整段跳变（改为点击直达对应时刻）；
   4. 修复 `CareerPanel` 鼠标聚焦输入框不响应方向键/`Enter`/`Esc`（检查 `PGEntry.getFocus()`）、`manual_panel` 关闭未释放焦点、模态面板互斥与残留 `hovered_parameter`、空试验切车不更新 3D 预览、`LabPlot` 双通道标题错标/缺读数及 `NaN` 容错，以及 `LabWorkspace` 漏保存 `tire_model` 与倍速按钮文案。
3. **验证（离线与真机窗口探针通过，待用户人工复测确认）**：
   1. `ruff check` 全部改动文件 0 错；`pytest --collect-only` 3,396 项零报错收集；
   2. `tests/test_lab_ui.py`（新增 12 项交互与稳定性回归，共 52 项）+ `test_parameter_help.py` + `test_ui_clarity.py` + `test_ui_theme.py` 共 **63 passed**；`test_lab_new_maneuvers.py` + 工坊/方案库/输入记录回归全通。待用户双击 `launchers/vehicle-lab.cmd` 上机实测工况下拉与试验后视窗稳定性。

4. **追加修复六处已复现问题**。实驾遥测完整保存约 5 分钟，写盘失败可重试。鱼钩、麋鹿、扫频与损坏记录的结果和错误提示已修正，正常结束的麋鹿记录可送往试驾与对照。相关回归共 207 项通过，已更新独立版 Sim，包内实测 36,000 帧出入库完整。全仓 Ruff 的 8 项既有问题和人工验收状态见 [LAB-ENHANCEMENT-2026](tasks/LAB-ENHANCEMENT-2026.md#2026-12-04-试验台缺陷修复)。

## V3 阶段 M2–M3：纯 C++20 极速 Gymnasium 环境、Rule/PPO 自动驾驶与 UE5 一键 AI 接管（2026-12-04，[AI-ENV-01-CPP-GYM-RL](tasks/AI-ENV-01-CPP-GYM-RL.md)）

1. **极速无头 RL 底座与 48 维同源观测**：在 `pyproject.toml` 隔离可选训练依赖 `[ai]`；在 `src/game_fast_backend.py` 新增 `step_fast_control(control, substeps=6)`；新建 `src/ai/observation.py`（`_raw` 与 `Snapshot` 48 维逐位一致）、`src/ai/highway_env.py`（`CoastalHighwayEnv`，20 Hz/120 Hz，单核吞吐 `3,140 env-steps/s`，零求解器异常）、`src/ai/rule_policy.py`（齿条滞后补偿 Pure-Pursuit + IDM/MOBIL）与零 PyTorch `src/ai/policy_runtime.py`（`MLPPolicyRuntime` + `AIController`）。
2. **纯 NumPy 训练与未见种子公平评估**：新增 `tools/ai/train_highway_rl.py` 与 `tools/ai/eval_highway_ai.py`，训练并冻结 `assets/game/ai/highway-ppo-v1.npz`（`54.4 KB`）。未见测试种子（`200–209`，12 车弯道高速 5 km）：Rule 基线完赛率 `100% (10/10)`、碰撞 `0.000/km`、均速 `98.8 km/h`、`0.0086 ms/step`；Neural PPO 完赛率 `70% (7/10)`、碰撞 `0.022/km`、均速 `94.2 km/h`、`0.0160 ms/step`、求解器异常 `0`；跨车型零微调泛化（`gr86-2022-premium-6mt` `60%` 0 碰撞、`subaru-wrx-sti` `80%` 0 碰撞）与 `seed=200` 120 Hz 遥测回灌 V&V 对比（`mean_iso_18571 = 0.6197`）均落盘 `logs/ai-env-01/`。
3. **UE5 一键 `T` 键 AI 驾驶与 1 帧人工安全接管**：在 `ue5_game_host.py` 与 UE5 C++ 前端接入 `T` / 手柄 `X/□` 一键切换、左上角青色 AI 状态胶囊、手动转向（`> 0.25` 或 `A/D`）或刹车（`> 0.20` 或 `S`）1 帧接管且零残留油门、缺失/损坏模型安全拒绝及 AI 辅助局榜单/幽灵严格隔离；`build_standalone_ue5_game.py` 纳入 `assets/game/ai`。
4. **验证**：Ruff 0 错、`test_ai_highway_env.py` + `test_ue5_game_host.py` + `test_game_fast_backend.py` 共 **109 passed in 14.22s**；UE5 5.8 Shipping 独立版编译打包通过（`3m19s`），`SimBundle`（`211.4 MB`）8/8 地图隔离校验全通（`0.099–0.223 ms/tick`，`emerg=0`），零 `torch` 依赖且纯 NumPy 权重加载推理通过。待用户实机体验签收。
5. **游戏缺陷修复已进入独立版**。控制中断 250 ms 释放油门、刹车与方向输入并退出 AI。AI 辅助计时圈与人工最佳隔离，修复生涯道路启用 AI 时的崩溃。重开时分段保存遥测，实时车轮和幽灵车使用物理转角，车库可重载试验台车辆。202 项回归、三种子无头、8 图隔离校验及 Shipping 重打包通过，车库实测重载 WRX STI 并进入试跑。详见 [UE5-PLAY-01](tasks/UE5-PLAY-01-GAMEPAD-RECOVER-GHOST.md#2026-12-04-游戏缺陷修复)。

## V3 阶段 M0–M1 自动化里程碑汇总（2026-12-04，本地已提交）

1. **M0 基线收口与 GR86 `-3` 求解器根治（`712b8000`、`66165e98`、`a70a7b9e`、`b986c1c3`，[PLAN-M0](tasks/PLAN-M0-BASELINE-SYNC.md)）**：完成 47 项既有改动按职责拆分提交与 V3 路线升级；在 `fast_engine.cpp` 与 `fast_joint_solver.hpp` 仅在失败路径补齐零速过渡与 `1e-8` 细步长切线微分，32/32 组 `lab_batch.py` 预设 0 中止，T1 回归 78 passed。
2. **M1-A 手柄模拟量、原生原地复位与只读幽灵车（`09bc41e9`，[UE5-PLAY-01](tasks/UE5-PLAY-01-GAMEPAD-RECOVER-GHOST.md)）**：新增 `AnalogController`、`CTRLA` 协议、驾驶期 `R` 原地复位提示与零 Panda3D 依赖的 `src/ue5_ghost.py` 半透明幽灵车，98 passed + UE5 Shipping 8/8 隔离校验全通。
3. **M1-B 试验台与 UE5 双向闭环（`9ce29d5c`，[BRIDGE-UE5-01](tasks/BRIDGE-UE5-01-LAB-LOOP.md)）**：扩展 `WorkspaceVehicle.controller_profile` 正向送车至 UE5（支持 `coord_abs_dyc` v4.0 与热重载），新增 `src/ue5_telemetry.py` 120 Hz 实驾遥测导出与试验台「载入 UE5 实驾遥测」往返回灌，179 passed + UE5 Shipping 8/8 隔离校验全通。

## 车辆动力学试验台功能完善与国际标准工况拓展（2026-12-03，Stage 1 指挥本机 Codex `gpt-6.2-sol` / `high` 实现并审查合入，Codex 触达周期额度后由主控接手完成 Stage 2–4 并全量验收，[LAB-ENHANCEMENT-2026](tasks/LAB-ENHANCEMENT-2026.md)）

1. **核心解耦与 6 大工程/国际标准工况落地（Stage 1）**：彻底解除 `coord_abs_dyc` 外部目录硬编码依赖并接入内置 `make_course_controller("D", ...)`；向后兼容扩展 `LabOptions`（`sine_freq_hz`/`chirp_end_hz`/`dwell_s`）与防削波转向机器人机制；零 DLL 重编打通 C++20 `fast_cpp` 与 `reference` 双后端，新增 `full_throttle_accel`（直线全油门加速，GR86 0–100 km/h `8.06 s` / 400 m `15.86 s`）、`coastdown`（空挡自由滑行）、`sine_with_dwell`（FMVSS 126 / UN R140 正弦停滞）、`iso_3888_2`（ISO 3888-2 紧急双移线/麋鹿测试，同源 61 m 走廊与 2D OBB 碰桩判定，RWD/GR86 60 km/h 0 碰桩通过）、`chirp_steer`（ISO 7401 正弦扫频频响）与 `fishhook`（NHTSA 鱼钩抗侧翻），全部通过导出/加载/逐拍复算往返校验（`tests/test_lab_new_maneuvers.py`）。
2. **波形客观 V&V 评分器、标准工况自动裁决与声明式批处理 CLI（Stage 2）**：新增纯 NumPy `src/vv_metrics.py`（ISO/TS 18571 风格 + Sprague & Geers + Theil $U_1$）并接入 A/B 报告导出；在 `src/lab_metrics.py` 新增 `standard_maneuver_analysis()` 实现 6 大新工况自动裁决与动力性/滑行阻力反演/扫频 Bode 频响辨识；新增无头批处理 CLI `tools/physics/lab_batch.py`（支持 `standard-suite` / `esc-swd` / `moose-sweep` 预设、单案例异常隔离如实记账与 g-g / $\beta\text{-}r$ / Bode 诊断图谱生成）。
3. **桌面 GUI、3D 视窗、曲线组与 F1 说明全面升级（Stage 3）**：在 `src/lab_scene.py` 补齐 ISO 3888-2 同源 3D 橙白锥桶走廊、400 m 终点标尺与 A/B 双色 3D 轨迹叠加；在 `src/ui/lab_workbench.py` 与 `src/lab_application.py` 接入回放倍速循环（`0.25×/0.5×/1×/2×`）、轮胎模型选择（车型默认/Pacejka 5.2/各向同性正圆）、分轮附着观测器（`observer`）与 3 组新遥测曲线组；在 `src/ui/lab_engineering.py` 新增第 5 组“标准工况 / 动力性”并补全 `src/parameter_help.py` 39 项新指标 F1 公式说明。
4. **批量实跑证据与全量验收（Stage 4，本地未提交状态）**：实跑 3 套预设矩阵落盘 `logs/lab-enhancement-2026/`（`esc-swd` 清晰验证 `ESC OFF` 6°–10° 全部 `FAIL` vs `ESC ON` 4°–10° 全 `PASS`，`chirp_steer` 辨识 GR86 横摆 −3 dB 带宽 `1.16 Hz` vs RWD `0.84 Hz`，并如实记账 GR86 两例求解器 `-3`）；Ruff 0 错、全仓 **3,364 项用例**零报错收集、17 份试验台与课程回归测试 **255 passed**（含离屏 GUI 40 passed）。待用户双击 `launchers/vehicle-lab.cmd` 上机实测交互体验。

## 游戏后端全面完善与硬化（2026-12-03，指挥本机 Codex `gpt-6.2-sol` / `high` 分阶段实施并全量验收，[BACKEND-HARDENING-2026](tasks/BACKEND-HARDENING-2026.md)）

1. **C++20 游戏物理引擎对齐与零速/起步兜底根治（Stage 1）**：对齐 `fast_game_engine.cpp` 与 `fast_engine.cpp` 的轮胎力/端口扭矩热启动、子系统顺序、多子步转向插值、横向力臂及 `esc_active` 判定；为游戏求解器引入默认 `0`（Lab 零影响）的齿轮损耗零速连续过渡与落车松刹稳态阶段，8 图 × 3 工况（24 组）的落车紧急阻尼由 21 降至 **0**、驾驶起步首次失败由 30 降至 **0**、驾驶紧急阻尼由 22 降至 **0**（`hills + 12 车` 达 `0.060 ms/tick`，相对 Bullet 提速 `49.5×`）；补齐 `GameRoad::reset_hints()` 与折线 O(1) 热启动投影，并通过向后兼容的 `fast_game_snapshot_v2` 补齐轮-路接触点/法线、悬架力、坡度力与传动系扭矩/换挡阶段遥测。
2. **原生原地安全复位、风载透传、传输层修复与全 8 车型硬化（Stage 2）**：新增 `fast_game_recover_player`（结合 `TrafficSystem::is_recovery_clear()` OBB 占位安全检测，保留 `tick`/`collisions`/`traffic`/诊断并发布一次性 `"player_reset"`/`"reset_blocked"` 事件与 `contact_epoch` 更新）；补齐 `FastGameSimulation` 风载透传；`Session.start()` 支持可选 `traffic_count` 消除自由探索双次建世界；修复基线遗留的 `snapshot_wire.py` 缺少 `SolverDiagnostics` 导致快照导出失败的回归；全部 8 款车库车型实测落车/起步/行驶 **0 紧急阻尼**。
3. **`UE5GameHost` 后端加固与真实 UDP 端到端回归测试（Stage 3）**：在 `tools/ue5/ue5_game_host.py` 实现多物理步碰撞音频冲击聚合（修复追帧丢撞击音）、暂停菜单设置与持久化 `mode_store` 一致性、`NaN`/`Inf`/非回环包输入防护、`op="recover"`/`action_flag=3` 原地安全复位与原子落盘的五公里无碰撞挑战最佳成绩 `DistanceChallengeStore`（直连现有 UE5 结算界面）；新增 62 项真实回环 UDP 端到端测试 `tests/test_ue5_game_host.py`。
4. **独立版植入、CI 对齐与全量验证（Stage 4，本地未提交状态）**：升级 `build_standalone_ue5_game.py` 隔离校验（`emerg=0` + 安全复位 + UDP 宿主握手冒烟）与 `.github/workflows/ci.yml`；3 个 C++20 DLL 零错重编，自包含 `SimBundle`（211.2 MB）8/8 地图隔离校验全通（`0.117–0.191 ms/tick`，`emerg=0`）并热植入 `ue5/Packaged/Windows`；Ruff 0 错、全仓 3,311 项用例零报错收集、18 份核心后端/玩法/传输/Lab 回归测试 **258 passed**。待用户启动 `launchers/game-ue5-standalone.cmd` 上机体验复测。

## 工程质量收口：求解器兜底诊断、文档/规则对齐、UE5 路径解耦与 CI（2026-12-03）

1. **C++20 求解器兜底显式诊断（消除静默数值退化）**：
   1. 在 `native/fast_solver/fast_game_engine.hpp/.cpp` 的 `GameSnapshot` 新增 `solver_substep_count`、`solver_fail_count`、`half_step_retry_count`、`emergency_damped_count`、`last_solver_status` 五项诊断字段，并同步接入 `src/simulation.py::SolverDiagnostics`、`src/game_fast_backend.py`、`tools/ue5/ue5_game_host.py` 运行时异常告警与 `tools/ue5/build_standalone_ue5_game.py` 隔离校验，重新编译全部 C++20 DLL（`fast_kernel.dll`、`fast_engine.dll`、`fast_game_engine.dll`）。
   2. 在 `tests/test_game_fast_backend.py` 新增全 8 图 × 3 工况（`accel_brake` / `sine_steer` / `rail_scrape`）兜底诊断矩阵断言：实测全部 8 图在行进中（`|v| > 0.5 m/s`）**0 次紧急阻尼兜底**；同时首次暴露了 5 张地图在零速落车静置（`settle_on_road`）和 6 张地图在 `tick=10` 零速起步离合接合瞬态存在 1–3 次 `status=-3/-4` 兜底（已锁定当前基线上限并作为后续零速数值优化专项依据，不静默掩盖）。
2. **文档与开发规则同步当前架构**：重写 `README.md` 与 `AGENTS.md`，对齐 **UE5 (`ue5/`) + 纯 C++20 `fast_solver` + 车辆动力学实验台** 双线现状，移除已归档的旧 Panda3D 启动与源码入口并将 2026-10-17 Release 明确标为历史归档版。
3. **解除 UE5 安装路径硬编码**：更新 `tools/ue5/build_standalone_ue5_game.py` 支持 `--ue-root` 与 `COASTAL_UE5_ROOT` / `UE5_ROOT` / `UNREAL_ENGINE_ROOT` 环境变量解析并补齐缺失提示，同步清理 `tools/ue5/export_ue5_all_vehicles.py` 过时路径注释。
4. **补齐 GitHub Actions 自动化 CI**：新增 `.github/workflows/ci.yml`（Windows Runner），覆盖 Ruff 静态检查、MSVC 编译 C++20 `fast_solver` DLL、Python 原生扩展编译、全量 `pytest --collect-only` 零报错校验与 C++20 求解器/核心回归测试。

## 工作库整理与历史产物归档（2026-12-02）

1. **迁出中文路径并整合 UE5 前端进统一单仓（`B:\AI agent\CoastalDrive` + `ue5/`）**：将主仓库由 `B:\AI agent\暑期计算机程序设计\CoastalDrive` 迁至纯英文路径 `B:\AI agent\CoastalDrive`，并将原独立 UE5 工程 `B:\AI agent\CoastalDriveUE5` 整体迁入 `ue5/`；`.gitignore` 排除 `ue5/Binaries/`、`ue5/Intermediate/`、`ue5/Saved/`、`ue5/Packaged/`、`ue5/SimBundle/`、`ue5/DerivedDataCache/`、`ue5/Import/` 及日志，将 `ue5/CoastalCareerUE.uproject`、`Source/`、`Tools/`、`Config/`、`Build/*/PipelineCaches/` 与全部 `Content/`（772 文件，372 MB）正式纳入主仓库 Git 管理并推送至 `origin/main`；`tools/ue5/build_standalone_ue5_game.py`、`tools/ue5/export_ue5_all_vehicles.py`、`launchers/game-ue5-standalone.cmd` 与 `ue5/Source/CoastalCareerUE/CareerBridgeGameMode.cpp` 全部切换为相对路径。
2. **归档过时与冗余产物至 `archive/2026-12-02/`（共 78 项，约 12.4 GB）**：将废弃离线原型 `prototypes/`（4.37 GB）、已移除 Panda3D 环境/界面美术源（`art/expressway`、`art/coastal`、`art/ui` 及 `art/vehicles/*.blend1`）、零引用旧资产（`assets/game/Textures`、`player-car.bam/.glb`）、旧 Inno Setup `packaging/`、`build/lib.win-amd64-cpython-314`、16 项失效旧游戏/发行/一次性原型脚本、5 份失效旧 Panda3D 测试、7 份已收口/旧游戏任务包及 27 个历史与 UE5 调试日志目录（含清理 1 处失效目录联接）统一归入 `archive/2026-12-02/`（详见 [archive/2026-12-02/README.md](../archive/2026-12-02/README.md) 与本地 `moves.json`）；保留全部 `logs/course-*` 课程研究证据、现行 `art/vehicles/`、`build/road-edge-sdk` 与 `build/sim-double-runtime`。
3. **修复旧游戏清理后的遗留引用**：将 `tools/endurance_check.py` 的 `application` 导入改为延迟加载以恢复无头工具链（`curve_drive_check.py`、`traffic_gap_diagnostic.py`、`validate.py`），同步更新 `tests/test_ui_theme.py`、`setup.py`、`archive/README.md` 与 `launchers/README.md`。
4. **验证与推送**：执行 `ruff check`、全量 `pytest --collect-only` 零报错检查与定向回归测试通过后，按职责分批提交并推送至 `origin/main`。

## UE5 赛季挑战地图路标提示补齐与全 8 图草花侵占沥青路面修复（2026-12-02）

1. **根治全 8 图草/野花/灌木长到沥青路面与护栏内侧**：
   1. 定位根因为 `UE5-VISUAL-OVERHAUL-V3` 中 `upgrade_ue5_world_overhaul.py` 随机 360° 偏移 95–290 cm 增密 HISM 植被时未校验距路面边缘的水平净空，导致全 8 张地图共有 **1,398 处草花直接落在沥青面上、21,675 处侵入护栏/路缘净空**；
   2. 新增 `B:\AI agent\CoastalDriveUE5\Tools\fix_foliage_road_clearance.py`（支持 6 张静态赛道样条与 2 张无限高速全瓦片局部解析中心线，计入网格包围盒半径与缩放），原地剔除全部 21,675 处越界实例（保留 199,513 处护栏外健康植被），二次只读复查确认全 8 图 **`on_asphalt = 0 / in_clear_zone = 0`**，并在 `upgrade_ue5_world_overhaul.py` 末尾接入自动净空校验防回归。
2. **补齐全部 6 场赛季挑战权威 3D 地图提示、3D 锚定中文浮牌与 HUD/小地图导引**：
   1. 扩展 `tools/ue5/ue5_game_host.py`：`STATE` 透传权威 `gates`、`gate_half_width`、`start_progress`，`SNAP` 向后兼容追加字段 36–39（`career_start_progress`、`career_gate_mask`、带符号停车误差、停稳进度）；
   2. 在 `B:\AI agent\CoastalDriveUE5\Source\CoastalCareerUE\CareerBridgeGameMode.h/.cpp` 新增无碰撞、曝光不变（复用 `M_Veh_DynLens`）的 3D 赛季路标系统：
      1. `稳稳停下`（`parking` 200 m）：100 m / 50 m 提前减速路边提示 + 外圈青色一星区（±20 m）/ 中圈银色二星区（±10 m）/ 核心金色三星区（±3 m）地面框线 + 精确 200 m 白色停止线与跨路龙门，进区实时变绿提示停稳；
      2. `穿过海风`（`slalom` 5 道宽门）：按权威 `(140/-3.2, 210/+3.2, 280/-3.2, 350/+3.2, 420/0.0)` 与净空 `±2.6 m` 绘制 5 座带地面门线、边轨与高门梁的宽门，实时按过门状态变色（当前琥珀 / 后续青色 / 已过翡翠绿 / 漏门珊瑚红）；
      3. `海岸初驶`（400 m）与 `山脊穿行`（1000 m）补齐精确权威终点棋盘线、跨路终点门架与 100 m 预告柱；`沿海冲刺`（900 m）与 `海岸杯决赛`（1800 m）在权威终点位置补齐精确棋盘线与双侧发光标柱；
   3. 在 `CoastalAtelierUI.cpp` 新增全屏 3D 投影中文浮牌层 `SCareerWorldCallouts`（显示停车区中心/减速距离、下一门与再下一门编号方向、终点线距离），升级左上角 HUD（停车区实时误差与停稳进度、绕桩 5 门状态徽章）及右上角小地图（`停车区导引` 三层色带与 `绕桩门位` 实位门线）。
3. **构建与实拍验收（工作区保留本地未提交状态）**：
   1. `ruff check tools/ue5/ue5_game_host.py` 0 错；UE5 Shipping 独立版（`B:\AI agent\CoastalDriveUE5\Packaged\Windows`）C++ 0 错 0 警告、全 8 图重 Cook 打包通过，**8/8 地图隔离 Sim 全通（`0.126–0.280 ms/tick`）**；
   2. 全部 7 组 1600×900 实机截图落盘 `logs/ue5-career-cues-grass-fix/shots/`（`parking_approach`、`parking_inside`、`slalom_gates`、`first_drive_finish`、`ridge_run_finish`、`coast_sprint_road`、`amber_road_clear`）逐张肉眼审验通过。待用户运行 `launchers/game-ue5-standalone.cmd` 上机实测确认。

## UE5 全图水体/云海泛白专项修复与全 8 图高清封面更新替换（2026-12-02）

1. **根治全图海面、溪流与山谷云海异常泛白**：
   1. 重写 `B:\AI agent\CoastalDriveUE5\Tools\upgrade_ue5_art_quality.py` 中 `OCEAN_WATER_HLSL` 与 `upgrade_ocean_material`（支持 `-wateronly` 快速重编）：恢复电介质真水 PBR（`Metallic=0.0`、`Specular=0.18–0.26` 对应 `IOR=1.333`）、接入 `MP_AMBIENT_OCCLUSION`（分图 `sky_refl_ao=0.24–0.44`）精准平衡高倍 `SkyLight` 下的水面天光镜面过曝并保留直射阳光波光、移除漫反射 `HorizonTint * 0.36` 泛白叠加与过高浅海线性反照率、保留掠射角涌浪法线，彻底消除暮金红岩高速、晴晨滨海高速、碧海白崖环岛、熔金晚霞海岬、沿海冲刺与翡翠晨雾幽谷水面发白/荧光白问题；
   2. 新增 `CLOUD_SEA_HLSL` 与 `upgrade_cloud_sea_material` 升级 `M_RidgeClub_CloudSea` 与 `M_EmeraldValley_CloudSea`，替代原先纯色高自发光平板，呈现自然柔和的暖秋云海与晨雾谷底，消除山谷刺眼纯白切面。
2. **全 8 张地图高清封面更新替换与默认涂装对齐**：
   1. 将 `B:\AI agent\CoastalDriveUE5\Source\CoastalCareerUE\CareerBridgeGameMode.h` 中 `CurrentPaintColor` 启动默认对齐为海湾蓝 `(0.04, 0.36, 0.90)`，与车库默认 GR86 一致；
   2. 基于修复水体后的 UE5 Shipping 实机渲染，在 8 张地图标志性机位拍摄 1280×720 无 HUD 实景图并替换 `B:\AI agent\CoastalDriveUE5\Content\UI\maps\` 全部 8 张地图封面（由旧版 480×270 Panda3D 截图升级为 1280×720 UE5 高清实拍），同步替换 `Content\UI\career\` 全部 9 张回退封面，彻底清理旧版 Panda3D 封面残留。
3. **打包与实拍验收（工作区保留本地未提交状态）**：
   1. `tools/ue5/build_standalone_ue5_game.py --config Shipping` C++ 0 错 0 警告打包通过，**8/8 地图隔离 Sim 全通（`0.103–0.267 ms/tick`）**；
   2. 着色器冷/热启校验通过（冷启 `2.692 s`，`bundled_compiled=379 / assets_warmed=262 / remaining=0`；热启 `0.001 s` 秒跳）；
   3. 实拍验收落盘 `logs/ue5-water-covers/`（`final_covers/` 全 8 张 1280×720 封面、`shots_r1/` 与 `shots_scout/` 共 19 组水体/地标实景、`shots_final_verify/` 共 7 组 1600×900 自由探索/生涯/无限高速界面与暮金/晴晨/环岛/山脊实机驾驶 HUD 截图）逐张肉眼审验通过。待用户运行 `launchers/game-ue5-standalone.cmd` 上机体验确认。

## UE5 游戏界面文案清理、去重与 UI 控件逻辑/交互 Bug 专项修复（2026-12-02）

1. **全面清理防御性 / 加工期 / 开发技术期文案**：移除 `CoastalAtelierUI.cpp`、`CareerBridgeGameMode.cpp`、`tools/ue5/ue5_game_host.py` 中全部 `当前场景 · 立即出赛` / `跨图出赛 · 自动切图` / `赛段制作中` / `敬请期待` / `点击切换关卡` / `切换场景并发车` / `切换地图并自由驾驶` / `120 Hz 物理车流` / `990 m C² 无缝拼接` / `120 Hz 权威物理引擎` / `非线性减振器力速曲线` / `前往工坊` / `永不重置` / `第0章赛事` / `出厂原厂` 等文案，改为自然简洁的玩家文案；同步将首次启动着色器预编译界面改为玩家友好提示，并修正设置页 `帧率上限` 默认值标注（`120 FPS`）、`快速静音` 状态文案（`开启`/`关闭`）与暂停页标题按模式区分。
2. **去除重复选项与冗余入口**：主页顶栏精简为唯一一级功能页（`主页 | 海岸车库 | 系统设置`），移除与右侧卡片重复的顶栏入口及左缘孤立悬浮设置按钮；主页右侧精简为 3 张互斥游玩模式卡（`生涯赛事` / `无限高速` / `自由探索`），移除重复的第 4 张 `沿海冲刺` 卡片与重复场景摘要，底部 CTA 明确显示 `快速出赛 · <推荐赛事>`；移除自由探索页冗余的 `预览此场景` 按钮、车库左侧冗余的 `←/→ 按住转向` 大条以及从简报/高速进车库时右上角重复的返回按钮；设置中心 4 分类重整为 `画面设置`（5 项）、`声音设置`（7 项）、`驾驶辅助`（4 项）、`镜头与界面`（4 项，归并默认视角与 FOV）。
3. **根治 UI 控件逻辑与交互 Bug**：
   1. 修复主页模式卡右侧误导性单选圆点改为 `›` 跳转箭头，键盘上下切换同步为 3 项；
   2. 修复无限高速页修改车流密度或静音后 `STATE` 回包静默把 `5 公里无碰撞挑战` 覆写回 `无限自由巡航` 的竞态 Bug；
   3. 修复 `parking`（稳稳停下）赛事在生涯板与 HUD 被错标为 `金牌 3 s` / `三星目标 3 秒 [余 2.9 秒]` 的单位逻辑 Bug（接入 `EventKind` 准确显示 `距中心 ≤ 3 米` 并隐藏无效倒计时胶囊）；
   4. 修复生涯板破纪录后列表不刷新、进出赛事/结算章节与所选赛事失配、以及自由探索页左侧地图网格缓存键未包含图名/主题导致与右侧预览不一致的刷新 Bug；
   5. 修复车库切车时不重建 `SetupFields` 锁定态、切换子页签共享滚动条不回顶、锁定减振器/已装配套件/边界步进箭头仍可点击及 `SProgressBar` 宽度对齐问题；从自由探索进车库点击试跑改为启动所选地图 `SelectedMapId`；
   6. 修复设置页无边框全屏下分辨率箭头假可点、切换分类/重进设置时右侧说明不重置、暂停菜单进设置 `Q/E` 切分类失效、`默认驾驶视角` 跨关卡与重启丢失（持久化至 `GGameUserSettingsIni`），以及暂停/车库折叠项双倍留白与结算页非生涯模式误显 `+0 积分`/赛季进度条问题。
4. **构建与实拍验收（工作区保留本地未提交状态）**：`ruff check tools/ue5/ue5_game_host.py` 0 错；UE5 Shipping 独立版（`B:\AI agent\CoastalDriveUE5\Packaged\Windows`）C++ 0 错 0 警告增量打包，**8/8 地图隔离 Sim 全通（`0.105–0.212 ms/tick`）**；全部 8 组 1600×900 实机页面截图（`logs/ue5-ui-cleanup/shots/`：主页、生涯板、简报、自由探索、无限高速、车库车辆/调校、系统设置）逐张肉眼审验通过。待用户运行 `launchers/game-ue5-standalone.cmd` 上机实测交互体验。

## UE5 第一人称（3D 驾驶舱）视角高度升级与 8 车型独立坐姿高度适配（2026-12-02）

1. **8 车型独立坐姿高度与 `CockpitRoot` 一体联动**：在 `B:\AI agent\CoastalDriveUE5\Source\CoastalCareerUE\CareerBridgeGameMode.h/.cpp` 新增统一驾驶舱根节点 `CockpitRoot`（挂载壳体、方向盘、双圆仪表指针、换挡灯与室内补光灯，换车时同步垂直偏移零错位），并将原先全车固定 `114.5 cm` 偏低眼位升级为按真实车高与坐姿风格分级的 `FCockpitViewProfile`（总眼高 `117.5–142.0 cm`：远航 GT `117.5`、Lotus Elise `118.5`、Porsche 911 Turbo `125.0`、GR86 `126.0`、Subaru BRZ `127.0`、BMW 1M Coupé `134.0`、Hyundai i20 `137.0`、Subaru WRX STI `142.0 cm`），零改动 120 Hz 物理与追车三档镜位。
2. **高风挡净空与右上角零遮挡精修**：在 `B:\AI agent\CoastalDriveUE5\Tools\generate_cockpit_assets.py` 上移车顶前缘横梁与无框后视镜至 `Z = 139.8–147.8 cm`，并通过 `import_cockpit_assets.py`（`COASTAL_COCKPIT_SHELL_ONLY=1`）仅重导 `SM_Cockpit_Shell` 网格、完整保留既有材质与 PSO，彻底消除抬高眼位后右上角后视镜黑块与暂停/雷达 HUD 重叠。
3. **构建与实拍验收（工作区保留本地未提交状态）**：UE5 Shipping 独立版（`B:\AI agent\CoastalDriveUE5\Packaged\Windows`）零错增量打包，**8/8 地图隔离 Sim 通过（`0.105–0.244 ms/tick`）**；全部 **5 组 1600×900 多车型第一人称实拍**（`logs/ue5-cockpit-height/shots/`：暮金 GR86 对比 + 晴晨高速 Elise / GR86 / i20 / WRX STI 同路段高度梯度）逐张肉眼审验通过（双圆仪表与方向盘 12 点回正标完整无遮挡、右上角零黑块、4 车视野高度梯度清晰可辨）。待用户运行 `launchers/game-ue5-standalone.cmd` 实机体验确认。

## UE5 场景防视野内弹出与视距/阴影全面推远（2026-12-02）

1. **根治 Shipping 下 HISM 硬剔除失效与超短视野弹出**：
   1. 修复 `CareerBridgeGameMode.cpp` 中 `OptimizeSceneActors()` 与 `ConfigureTileActor()` 仅匹配 `Act->GetName()`（Shipping 下实为 `CareerInstances_N`）导致全部 HISM 剔除覆写漏网、实际退回关卡原始超短距离 × `ViewDistanceQuality@2` (`0.8×`)（草 `68 m`、灌木 `168 m`、角岩 `240 m`、整树 `464 m` 在视野正中硬弹出）的缺陷，改为结合 `Comp->GetStaticMesh()->GetName()` 精确识别；
   2. 对全部 Nanite 乔木、灌木、巨岩、角岩及全部 `AStaticMeshActor` 彻底关闭硬距离剔除（`SetCullDistances(0, 0)` + `bNeverDistanceCull = true`）；固定赛道草花同步关闭硬剔除，无限高速低矮草花推远至 `450–620 m`（人眼亚像素不可见区）。
2. **消除视野内 LOD / Nanite 轮廓变化与阴影刷出**：
   1. `DefaultEngine.ini` 与 `ApplyGraphicsSettings()` 强制开启远视距与高 LOD 保持（`r.ViewDistanceScale=2.0`、`foliage.LODDistanceScale=3.0`、`foliage.DensityScale=1.0`、`grass.DensityScale=1.0`、`r.StaticMeshLODDistanceScale=0.35`、`r.Nanite.MaxPixelsPerEdge=0.75`（均衡）/ `0.50`（极致））；
   2. 均衡档阴影升级为 4 级联 CSM、`340 m` 距离、`ShadowDistanceScale=1.35`、`ShadowRadiusThreshold=0.008`、`CascadeDistributionExponent=3.0`；NPC 制动/转向灯与轮转判定推远至 `450 m / 300 m`。
3. **拓展无限高速瓦片地平线**：
   1. 暮金高速窗口由 `Slot -1..+2` 拓展至 `Slot -1..+3`（前向 3–4 km，藏于远山弯后）；
   2. 通过 `B:\AI agent\CoastalDriveUE5\Tools\expand_morning_tile_pool.py` 将 `ExpresswayMorning.umap` 瓦片池由 4 块扩充至 6 块（`Slot -1..+4` = 前向 4–5 km 直道视野贯通至地平线）。
4. **打包、性能与实拍验收（工作区保留本地未提交状态）**：
   1. UE5 Shipping 独立版（`B:\AI agent\CoastalDriveUE5\Packaged\Windows`）C++ 0 错 0 警告，**8/8 地图隔离 Sim 校验全通（`0.141–0.258 ms/tick`）**；
   2. 1600×900 均衡档 18 车 HighDPI 150% `PerfBench`：暮金高速实测 **94.3 FPS**（`FRAME_MS mean=10.60 / p95=11.88 / p99=12.46 ms`，`over33.33=0`，Sim `119.82 Hz`，[日志](logs/ue5-anti-popin/PerfBench-AntiPopinAmber1600.txt)）；晴晨 6 瓦片直道高速实测 **82.4 FPS**（`FRAME_MS mean=12.13 / p95=13.03 / p99=14.04 ms`，换格帧 `13.02 ms`，`over33.33=0`，Sim `120.01 Hz`，[日志](logs/ue5-anti-popin/PerfBench-AntiPopinMorning1600.txt)）；
   3. 4 组实机远景截图（`logs/ue5-anti-popin/shots/`：`morning_horizon_1600`、`amber_horizon_1600`、`coastsprint_full_1600`、`ridgeclub_full_1600`）逐张肉眼审验通过，远景植被、岩石、阴影与道路无缝贯通至地平线或弯后。待用户运行 `launchers/game-ue5-standalone.cmd` 上机体验确认。

## UE5 UI 精修：去除惊险擦车提示、圆润粗厚游戏字体与 HighDPI 去糊去昏（2026-12-02，指挥本机 Codex `gpt-6.2-sol` / `high` 实施并实拍验收）

1. **彻底去除惊险擦车及同类自动提示**：清理 `CareerBridgeGameMode.h/.cpp` 全部 `NearMiss*` 追踪/状态/日志及 `CoastalAtelierUI.cpp` 左上角“擦车 N 次”与顶部“惊险擦车 ×N”提示（源码与配置检索 `NearMiss` 为 0）；顶部提示条仅保留玩家主动按 `C` 切换视角时的短提示，左下角操作说明保持行驶 8 秒后渐隐与 `H` 键手动开关。
2. **圆润粗厚游戏字体升级**：引入开源 SIL OFL 1.1 **寒蝉圆黑体（ChillRoundGothic v3.750）**，在 `CoastalAtelierAssets.h/.cpp` 改用持久化 `FCompositeFont` + `EFontHinting::AutoLight`（`ChillRoundGothic_Bold.otf` 作主文案、`ChillRoundGothic_Heavy.otf` 作标题/按钮/页签、`SourceHanSansSC-Bold.otf` 作缺字回退确保 100% 零豆腐块，`ChakraPetch-BoldItalic.ttf` 保留用于仪表数字），并为 HUD 悬浮文字补充 1 px 深色描边，同步登记于 `docs/asset-register.csv`。
3. **根治 UI 发昏发糊**：在 `DefaultEngine.ini` 开启 `[/Script/Engine.UserInterfaceSettings] bAllowHighDPIInGameMode=True` 并锁定 `r.SecondaryScreenPercentage.GameViewport=100`（消除 2560×1600 @ 150% Windows 缩放下的 DWM 1.5× 双线性拉伸模糊），同步升级 `AtelierTheme` 为高对比度清亮 `FromSRGBColor` 色板，并用原生矢量 `FSlateRoundedBoxBrush` 替换模糊拉伸的容器 PNG 底图。
4. **构建、实拍与性能验收（工作区保留本地未提交状态）**：UE5 Shipping 独立版（`B:\AI agent\CoastalDriveUE5\Packaged\Windows`）C++ 0 错 0 警告，**8/8 地图隔离 Sim 通过（`0.166–0.434 ms/tick`）**；全部 **7 组实机截图**（`logs/ue5-ui-polish/shots/`：`1600×900` 首页/车库/生涯/设置/暮金 HUD/晴晨 HUD 及 `2560×1600` 无边框首页）逐张肉眼审验通过；1600×900 暮金 18 车 HighDPI 150% `PerfBench`（`logs/ue5-ui-polish/PerfBench-UiPolish1600.txt`）实测 **120.0 FPS**、`FRAME_MS mean=8.33 / p95=8.35 / p99=8.38 / max=8.75 ms`、`over16.67=0 / 2639 帧`、Sim `119.99 Hz`。待用户运行 `launchers/game-ue5-standalone.cmd` 实机体验确认。

## UE5 次世代清新鲜丽锐利画面大重塑（2026-12-02，[UE5-VISUAL-OVERHAUL-V3](tasks/UE5-VISUAL-OVERHAUL-V3.md)）

1. **5 套全新 2048×2048 幂次洁净 PBR 贴图库与全 8 图线性 PBR 鲜活材质重塑**：重写 `generate_art_textures.py` 生成干爽玄武岩沥青、笔触感清新草甸、亮层理石灰岩、洁净碎石与三频海浪法线；重写 `upgrade_ue5_art_quality.py` 按真实 UE5 线性 PBR 量级重定全 8 图 89 份植被材质（树冠/灌木/丝柏/暖棕灌木枝/根暗尖亮 3D 草簇/多色野花，近似球面 4 档清新明暗 + 通透 SSS）、保明度远山林线 Triplanar 地形、地中海翡翠清透海面、亮银护栏、高对比标线与 `ClearCoatRoughness=0.028` 金属清漆。
2. **深度感知 5-tap CAS 去糊、晴雨分治沥青与零灰膜电影分级**：在 `M_PP_CoastalAtmosphere` 集成 0–160 m 深度感知 CAS 锐化（跳过天空与远山零噪点）；5 张晴朗赛道改为干爽锐利炭灰沥青（消除模糊灰蜡膜），3 张雨后/夕阳赛道保留清晰局部分散水洼；全 8 图 `ColorOffset` 归零，恢复 `FilmSlope=0.90 / FilmToe=0.46 / FilmShoulder=0.26` 高反差与暖阳冷影色相分离，TSR 历史采样调优至 `8` 消除高速运动拖影；GR86 默认涂装切换为海湾蓝。
3. **全 8 图钴蓝天穹、干净体积云、80,974 花草增密与终版 PSO 封箱验收**：新建 `upgrade_ue5_world_overhaul.py` 原地升级全 8 张 `.umap` 关卡天穹/体积云/雾距（`120–155 m` 零近雾）并安全幂等增密 80,974 个护栏外 3D 花草实例；重录烘焙内置 `.spc` 打入终版 Shipping 包（`B:\AI agent\CoastalDriveUE5\Packaged\Windows`）；实测 8/8 隔离 Sim 全通（`0.098–0.199 ms/tick`）、冷启 `2.157 s`（`bundled_compiled=379 / assets_warmed=262 / remaining=0`）与热启 `0.000 s` 秒跳、1600×900 暮金 18 车 `PerfBench` 达 **157.6 FPS**（`FRAME_MS mean=6.35 / p99=7.22 / max=8.62 ms`、`over16.67=0 / 3466 帧`、换格帧 `5.92 ms`、Sim `119.99 Hz`），`ruff` 0 错、`pytest` 36/36 全绿，全 10 组 1600×900 实拍落盘 `logs/ue5-visual-overhaul-v3/shots/v5_*.png`。工作区保留本地未提交状态；待用户运行 `launchers/game-ue5-standalone.cmd` 实机体验确认。

## UE5 画面精修、防抽搐闪烁与首次启动着色器全量预编译缓存（2026-12-02，Neon中 + 本机 Codex `gpt-6.2-sol` / `high` 协同收口）

1. **Phase 1 — 根治画面抽搐闪烁与首次启动全量着色器预编译缓存（[UE5-VISUAL-POLISH-V2](tasks/UE5-VISUAL-POLISH-V2.md)，Codex `gpt-6.2-sol` / `high` 实施并零错编译）**：
   1. 修复 6 大抽搐闪烁根因：恢复 `r.TSR.ShadingRejection.Flickering=1` / FP16 历史 / `Resurrection=1` / `ReprojectionField=1` / 16 采样、关闭 `r.HZBOcclusion=0`、默认均衡档升至 3 级联 2048 阴影 + 全分辨 SSR + `MaxAnisotropy=16` + `MipMapLODBias=-0.50` + `PoolSize=3072` + 原生 100% 渲染比例；NPC 连续运动改用 `ETeleportType::None` + 速度预测，1 km 无限高速换格同帧触发 `SetGameCameraCutThisFrame()`（实测换格当帧 `8.37 ms`）；主车位姿 26 ms 缓冲 + 35 ms 衰减外推 + Hermite 限幅 + 追车高度/驾驶舱微阻尼；后处理材质常驻 `Weight=1.0`。
   2. 实现两层首次启动着色器预编译缓存系统：8 图 × 8 车 × 追车/驾驶舱自动录制并烘焙 **940 条稳定 PSO** 的内置 `CoastalCareerUE_PCD3D_SM6.spc` 打入 `.pak`，配合落日工坊全屏进度遮罩在首次启动完整编译 413 条内置 PSO 与 262 项已 Cook 网格/材质（冷启 `2.342 s`，`remaining_bundled=0 / remaining_async=0`），落盘 `ShaderCacheState.json` 与本地管线缓存并暂停游戏期编译，二次启动实测 **`0.001 s` 跳过**。
2. **Phase 2–4 — 美术资产重塑、2K 幂次沥青与 Round 2 实拍精修（Neon中完成并打包至 `B:\AI agent\CoastalDriveUE5\Packaged\Windows`）**：
   1. 根治原 `1310×2048` 非 2 次幂沥青禁用 Mipmap 导致的路面爆米花噪点闪烁，替换为 `2048×2048` 幂次细腻公路沥青 + 距离法线衰减 + 柔和自然水洼；全 8 图地形/远山/崖壁/草坡升级为 World-Space Triplanar 三向超宏观地质层理材质，全 8 图海面升级为三层非正交涌浪+距离/掠射衰减材质，彻底消除横条纹与塑料包山；
   2. 彻底重做 3D GT 驾驶舱（一体化流线皮革仪表罩、内嵌金属边框中控屏、空调出风口、流线织物 A 柱、64 段 D 型方向盘、`2048×1024` 双圆仪表盘、`1024×512` 中控屏与 4 套 `1024×1024` 内饰 PBR 贴图）并精修消除顶部橙线穿模；全 8 车车漆升级 `MSM_ClearCoat` 双层金属清漆、车窗升级高反光汽车玻璃；
   3. **Round 3 深度跃升（Codex `gpt-6.2-sol` / `high` + Neon中）**：开启 `VolumetricCloud` 大气透视采样（`32/48/64` 采样）并修正沿海冲刺大气地表切线，彻底消除车库海平线黑带；升级 `SkyLight 512` 反射立方体、太阳 `0.08` 屏幕接触阴影、`r.AmbientOcclusionLevels=2` 与驾驶舱 5 颗实时 3D RPM 换挡灯；全 8 图 49 份树冠/灌木注入个体自然色差与垂直自遮蔽，全面升级雨后车辙薄水膜（消除泛白圆斑）、实漆道路标线与苔藓巨岩，重录烘焙 **946 条稳定 PSO**；终版 Shipping 实测冷启 `3.609 s`（417 内置 PSO + 262 已 Cook 资产，`remaining=0`）、热启 `0.001 s`，8/8 隔离 Sim 全通（`0.105–0.223 ms/tick`），全 8 图 + 驾驶舱 + 车库 + 预编译界面共 11 组 1600×900 实拍（`logs/ue5-visual-polish-v2/shots/v3_*.png`）逐张肉眼审验通过，1600×900 暮金 18 车 `PerfBench` 实测 **123.6 FPS**、`FRAME_MS mean=8.09 / p99=10.58 / max=16.31 ms`、`over16.67=0 / 2718 帧`、Sim `120.01 Hz`。工作区保留本地未提交状态；待用户运行 `launchers/game-ue5-standalone.cmd` 实机体验确认。

## UE5 独立版持续打磨战役（2026-12-02，Codex `gpt-6.2-sol` / `high` 执行至额度耗尽，共收口 3 轮）

1. **Round 1（[UE5-ROUND1](tasks/UE5-ROUND1.md) — 纯 C++20 求解器提速与动态遥测）**：优化 `contact_surface.hpp`、`fast_game_road.hpp`、`fast_game_traffic.hpp` 热路径并保持 3600 步轨迹逐位一致，`hills +12` 由 `0.901` 降至 **`0.221 ms/tick`**（同轮 Bullet `14.5×`），`hills +18` 中位数降至 **`0.231 ms/tick`**，`tests/test_game_fast_backend.py` 原样 **13/13 全绿**；向后兼容扩展 `SNAP[30..35]`（碰撞冲击、轮胎滑移、纵/横向 G、油门/刹车）与 `TRAF[11]`（NPC 制动灯）并修复各模式驾驶提示残留。
2. **Round 2（[UE5-ROUND2](tasks/UE5-ROUND2.md) — 实车动态灯组与驾驶动态相机）**：逐车贴合全部 8 款主车前大灯/尾灯/高位刹车灯/倒车灯与刹车湿路红光反射（落日图增设柔和前照映路光锥），为 18 辆池化 NPC 预建示宽尾灯、制动灯及 1.65 Hz 左右转向/事故双闪（零运行 Spawn）；新增碰撞衰减震动、追车弯道微前瞻与重心微感、驾驶舱 G 力微倾/换挡顿挫及 `V` 键一键后视；实拍 3 场景 + 八车前后灯对照表落盘 `logs/ue5-round2/`，1600×900 暮金 18 车 `PerfBench` 实测 **120.0 FPS**、`over16.67=0 / 2639 帧`。
3. **Round 3（`logs/ue5-round3/` — 矢量路网小地图 / 车流雷达与智能 HUD，Codex 于 Shipping 终包阶段触达 OpenAI 额度上限后由主控接手收口并完成全量打包与实拍验收）**：
   1. 右上角新增 176×176 车头朝上矢量 **`路网导航`**（赛道真实样条与终点标）与 **`车流雷达`**（三车道高速带 + 实时白/红制动/闪烁琥珀 NPC 车点）；
   2. 左下角操作提示改为行驶 8 秒后智能渐隐 + `H` 键手动开关，补齐 `V 后视 / R 复位 / H 提示` 准确文案；右下角新增红线换挡脉动、3 px 油门/刹车实时踏板轨，并接入生涯三星余量胶囊与高速惊险擦车连击微反馈，默认速度单位与 `km` / 驾驶舱 `km/h` 表盘对齐；
   3. 最终 UE5 Shipping 独立包（`B:\AI agent\CoastalDriveUE5\Packaged\Windows`）编译零错、8/8 隔离 Sim 校验全通（`0.127–0.225 ms/tick`）、5 组 Shipping 实拍全部肉眼审验通过，1600×900 暮金 18 车 `PerfBench`（`PerfBench-Round3Final1600.txt`）维持 **120.0 FPS**、`FRAME_MS mean=8.34 / p99=8.52 / max=14.81`、`over16.67=0 / 2638 帧`、Sim `120.00 Hz`。
4. **实机体验即时热修（2026-12-02 下午）**：① 彻底移除 Round 2 加入的动态镜头晃动（碰撞震动、弯道前瞻偏航、加减速重心高低/俯仰偏移、驾驶舱 G 力倾斜与升挡顿挫），恢复稳固追车与水平驾驶舱镜位（仅保留手动按住 `V` 键的后视）；② 根治 `fast_game_traffic.hpp` 高速开局刷车在玩家正后方 `-44 m` 导致静止追尾的缺陷，对齐原版 `simulation.py` 令高速开局全部 NPC 严格生成在玩家前方 `+90 m` 起并同步放宽前向回收阈值；重编 `fast_game_engine.dll`、`tests/test_game_fast_backend.py` **15/15 全绿**（含新增晴晨/暮金 18 车开局静止 10 秒零追尾测试），已重打 UE5 Shipping 独立包并全通 8/8 隔离 Sim 校验（`0.101–0.271 ms/tick`）。工作区保留本地未提交状态；人工实机驾驶手感/画面/声音待用户启动 `launchers/game-ue5-standalone.cmd` 复测确认。

## 最新重大架构里程碑（2026-12-01：彻底移除旧版 Panda3D 游戏 + 纯 C++20 求解器全面接管 UE5 独立版）

1. **彻底移除旧版 Panda3D 游戏外壳与 3D 场景**：清理 43 个旧游戏源码文件（`application.py`、`scene.py`、`garage.py`、`sky_dome.py`、`chase_camera.py`、`ui/main_menu.py`、`ui/hud.py` 等）、`src/environment/`（26 文件）、`tools/environment/`（32 脚本）、`launchers/game-current.cmd`、约 1.2 GB 旧 Panda3D 地图/环境资产（`assets/game/expressway/`、`assets/game/maps/`、`assets/game/sky/`、`assets/game/nature/`）及 81 项废弃旧游戏测试；将试验台材质辅助抽离至 `src/lab_materials.py` 与 `assets/game/shaders/lab-asphalt-material.glsl`，重构 `src/main.py` 为纯净试验台与无头物理入口；试验台 GUI（`test_lab_ui.py` 39 passed）与 `backend="reference"` 精度参照完整保留。
2. **纯 C++20 游戏世界引擎落地（`native/fast_solver/fast_game_road.hpp` + `fast_game_traffic.hpp` + `fast_game_engine.hpp/.cpp` → `fast_game_engine.dll`）**：复用 34 状态独立簧下四轮隐式求解器、Pacejka 5.2 / 刷子胎、ABS/TCS/ESC、动力总成与自动换挡，新增全 8 张 UE5 地图的解析 3D 样条道路及每轮热启动 O(1) 切平面缓存、8 角点 6-DOF 解析护栏连续碰撞与刮擦脉冲；并在 **2026-12-02 完整还原原版 NPC 交通逻辑（`fast_game_traffic.hpp`）**——三车道 `-4.5/0/+4.5 m`、三类驾驶性格（`relaxed/regular/brisk`）、完整 IDM 跟驰、MOBIL 收益与礼让系数、跨车变道预留防抢道、后车高速逼近主动让行（`rear_pressure`）、车道内横向微避让（`avoid_offset`）、1 s 提前打灯 + 五次多项式变道、弯道曲率前瞻减速、真实四轮摩擦圆 NPC 车辆动力学（玩家/NPC/护栏全刚体碰撞偏摆甩尾，非轨道滑块）以及完整 `TrafficRecovery`（撞后重刹停稳 → 11 步扫掠路径安全检测 → 低速回正车道）。
3. **接入 UE5 独立版并热植入 `B:\AI agent\CoastalDriveUE5\Packaged\Windows`**：通过 `src/game_fast_backend.py`（`FastGameSimulation`）与 `Session(..., physics_backend="fast_cpp")` 无缝替换 `tools/ue5/ue5_game_host.py` 后台的旧 Bullet 物理，同步修正 `B:\AI agent\CoastalDriveUE5` 路径并更新 `tools/ue5/build_standalone_ue5_game.py` 与 `launchers/game-ue5-standalone.cmd`。
4. **实测性能与验证证据（工作区当前未提交）**：
   1. 隔离无宿主环境 `build_standalone_ue5_game.py --embed-only`（含完整原版 NPC 逻辑）全部 8 张 UE5 地图一次性通过并热植入：`coast-club 0.200 ms/tick`、`ridge-club 0.245 ms/tick`、`coast-final 0.208 ms/tick`、`budget-valley 0.213 ms/tick`、`budget-bend 0.215 ms/tick`、`coastal-loop 0.219 ms/tick`、`expressway-morning(+12车) 0.165 ms/tick`、`expressway-amber(+12车) 0.410 ms/tick`（相对 120 Hz 预算 `8.33 ms` 具备 20×–50× 余量）；
   2. 定向回归：`pytest -s tests/test_game_fast_backend.py` 12/13 passed（含新增的 18 车 `HighwayDriver` 打灯/MOBIL 换道测试与玩家斜撞 NPC 产生 `32.77°` 真实甩尾偏航+双闪恢复测试全通；仅 `test_fast_cpp_dramatically_faster_than_bullet_reference` 冷启 240 步 `Bullet 3.889 ms` vs `fast_cpp 1.083 ms` 提速 `3.6×` 略低于旧轨道车时代 `4.0×` 阈值，如实记账未放宽断言）；`ruff check` 0 错；
   3. 人工实机体验：待用户双击 `launchers/game-ue5-standalone.cmd`（或 `B:\AI agent\CoastalDriveUE5\Packaged\Windows\启动 CoastalDrive (UE5独立版).cmd`）复测 8 张地图流畅度、撞护栏手感与高速车流交互。

## 当前项目定位与双线并行边界（2026-11-27 拍板重整）

- **双线并行发展**：**Game 线**负责游戏引擎迁移、美术资产与驾驶体验（**2026-11-28 用户明确后续游戏画面与表现升级默认直接做到 UE5 独立版 `B:\CoastalDriveUE5` / `launchers/game-ue5-standalone.cmd`**）；**Lab 线**以当前课程研究为优先目标。两条线独立并行推进、互不侵入、不得扩大单线改动范围。
- **Lab 线唯一执行基线**：[course-research-plan.md](course-research-plan.md)（首要目标：完成《汽车理论》课程课题 **《考虑轮胎联合附着约束的汽车弯道制动稳定性分析与 ABS–DYC 协调控制》**；采用一主一辅双车型方案：`reference-rwd` 为主车型，`gr86-2022-kc-calibrated` 为补充验证车型）。
- **旧路线图归档**：原 [lab-long-term-roadmap.md](lab-long-term-roadmap.md) 已标记为**历史归档及非当前执行计划**（完整保留正文及 `docs/research/lab-roadmap-2026/` 调研资料不删）。
- **Lab 线课程实施顺序**：
  - **P0（已完成并锁入本地提交 `3d133fe3`）**：项目定位收口、双车六项基础模型校核（区分内部一致性 / 独立解析理论 / 外部干地参照）与 `tire_substeps=1/2/4/8` 步长敏感性分析，详见 [COURSE-P0-VALIDATION.md](tasks/COURSE-P0-VALIDATION.md)。
  - **P1（已完成并锁入本地提交 `83512dfe`）**：弯道制动显式状态机（巡航挡位匹配、二阶极点配置闭环入弯、9 项可配置稳态判据、确定性初始态 SHA-256 校验、分级 `brake_demand`）、ISO 8855 坐标出口（含左/右转/制动真实物理方向测试）、有效车速区间($\ge 2\,\text{m/s}$)失稳指标与四类正交结果分类、双车及 GR86 300 ft 归因复测，详见 [COURSE-P1-PROTOCOL.md](tasks/COURSE-P1-PROTOCOL.md)。
  - **P2（已完成并锁入本地提交 `b43018cc`）**：统一底盘控制器接口与 A/B/C/D 四组公平对照架构（共享 2-DOF 参考、DYC 与 ABS 上层，零隐藏底层干扰；严格隔离 `truth` vs `sensor_ekf` 反馈；6 组场景含同车 $\beta_{\text{brake}}$ 控制变量、120/60/40/20 Hz 控制周期敏感性与 EKF 对照全部跑通），详见 [COURSE-P2-CONTROLLERS.md](tasks/COURSE-P2-CONTROLLERS.md)。
  - **P2.5（已完成并锁入本地提交 `371efa8b`）**：针对 4 组代表性标定工况完成 124 组单变量敏感性（$\eta$ 与 $w_M$）、五策略消融（`C / C_cap / D_no_ellipse / D_mu_only / D`）、Pareto 权衡散点、对称物理指标、指令-实际轮胎力解耦诊断与独立 `truth` vs `sensor_ekf` 对比，详见 [COURSE-P25-ABLATION.md](tasks/COURSE-P25-ABLATION.md)。
  - **P2-V（已完成并锁入本地提交 `0daf246d`）**：完成 7 篇外部实车/台架/HIL 文献分级核查、6 项源码审计、CarSim 8.02 状态核查与官方 Delft-Tyre/Pacejka 5.2 轮胎 6 类曲线定量对照、两项 P0 因果诊断及基于 CarSim 轮胎参数集的独立 7-DOF 跨模型排序对比，详见 [COURSE-P2V-EXTERNAL-VALIDATION.md](tasks/COURSE-P2V-EXTERNAL-VALIDATION.md)。
  - **P2F（已完成并锁入本地提交 `3d1ca76c`）**：完成共享改进三态预测比例 ABS 与 D 组增量横摆力矩目标 QP 修复、高/中/低附着直线 ABS 验收、2×2 联合修复验收及同一 7-DOF 换胎控制变量实验，冻结 `course-ctrl-v3.0`，详见 [COURSE-P2F-FIXES.md](tasks/COURSE-P2F-FIXES.md)。
  - **P3（已完成并通过验收，已锁入本地提交 `c0c09a2d`；课程研究报告与答辩学习手册已定稿）**：零调参冻结 `course-ctrl-v3.0` 完成全量 590 条候选记录（启动仿真 465、进入制动 450、正常停车 449、数值失败 1、超时 0）的双模型正式评价与 8 项口径核查，详见 [COURSE-P3-BENCHMARK.md](tasks/COURSE-P3-BENCHMARK.md)；按车辆工程逻辑编排的正式课程研究报告与自主学习答辩手册已落盘于 [汽车理论课程研究报告](reports/汽车理论课程研究报告_考虑轮胎联合附着约束的汽车弯道制动稳定性分析与ABS-DYC协调控制.md) 与 [答辩与自主学习手册](reports/汽车理论课程答辩与自主学习手册.md)。
  - **P3-EXT（已完成并归档锁入本地提交 `442f74a3`）**：10 组真实极端工况（E1 陡坡下坡弯 / E2 弯中附着骤降 / E3 弯道对开路面 / E4 弯中急打避险）× 双模型共 112/112 条正常停车实测，验证 `D` 在极端工况的救车价值（M1 `0/10` 失稳 vs `C` `4/10`、M2 `1/10` vs `C` `6/10`），并诚实暴露硬截断零底（`E4` 停距翻倍）、M1 正圆轮胎简化与分轮 $\hat{\mu}_i$ 观测缺口三大短板，直接立项 **P4 方案 B**（先执行 P4-A/B/C），详见 [COURSE-P3-EXT-STRESS.md](tasks/COURSE-P3-EXT-STRESS.md)。
  - **P4-A（已完成并锁入本地提交 `e9248cfc`）**：M1 Lab 新增标准 Pacejka 5.2 非圆联合滑移轮胎开关（`src/tire_pacejka52.py`，参数与 CarSim `Pac52_101.par` 逐位同源、`0.0 N` 误差、$\mu_x/\mu_y=1.15$、抱死掉力 `-25.32%`），保留 `isotropic_circle` 为 Game 线永久默认且 P3 历史算例逐位 `0.0` 零偏差回归；六项基础校核与 `tire_substeps=1/2/4` 步长收敛全通（`test_course_p4a_tire.py` 4 passed + 既有回归 27 passed），详见 [COURSE-P4A-TIRE-UPGRADE.md](tasks/COURSE-P4A-TIRE-UPGRADE.md)。
  - **P4-B（已完成并锁入本地提交 `b4d787d7`）**：基于 Ray (1995/1997)、Wang et al. (2004)、Wenzel et al. (2006)、Rajamani (2012)、Ahn et al. (2013)、Jin & Yin (2015/2019) 实现文献级 DEKF + 单轮旋转动力学反演与刚度折减门控分轮 $\hat{\mu}_i$ 观测器（`src/lab_state_estimator.py`，含车规级传感器噪声与 $\pm 10\%$ 制动压力误差，刻意使用 Dugoff $\neq$ Pac5.2 失配模型）；在 M1 新非圆胎与 M2 CarSim 双模型开环验准中根治干路中踩错估（`0.888` vs 旧 `0.631`），`E2` 骤降收敛 `83–92 ms`（稳态 RMSE `0.046–0.052`），`E3` 左右对开精准分离（M1 `0.240/0.842` 分离度 `0.602`、$\hat{F}_y$ 误差 `-70.3%`，M2 `0.245/0.894`），并诚实记录弱激励不可观区与压力误差敏感度，详见 [COURSE-P4B-OBSERVER.md](tasks/COURSE-P4B-OBSERVER.md)。
  - **P4-C & P4-C.5（已完成并锁入本地提交 `051c8dc8` + `745938a4`）**：实现并冻结 `course-ctrl-v4.0 (ellipse_soft)`（各向异性摩擦椭圆 + 风险自适应软约束松弛 QP + 应急保底制动 + 低激励死区 + 原生分轮 $\hat{\mu}_i$），并将三正交开关（`truth/blind/observer` × `v3.0/v4.0` × `pacejka52/isotropic_circle`）原生收口进 `LabExperiment`；精修观测器消除 O1 尾段掉坑与 O2/O3 `0.12` 触底下冲，按转向方向物理区分对开路面 `mz_base` 消除 M2 闭环 `time_limit`；M1 `E2_mudrop_80_blind + observer` 由 `37.7°` 改善至 `6.82°` 稳态刹停，`E3` 外湿/内湿双模型全通，Lab 回归 60 passed，详见 [COURSE-P4C-SOFT-ELLIPSE-CTRL.md](tasks/COURSE-P4C-SOFT-ELLIPSE-CTRL.md)。
  - **P4-D（已完成并锁入本地提交；等待复核后决定进入 P5 终版报告改写）**：基于 P4-C.5 冻结版本 `745938a4` 零调参跑通全量 324 项双模型对照（`max_workers=16`，`274.5 s`，产出与 4 张出版级高清实图落盘 `logs/course-p4-final/`）：① 矩阵 1 五策略代际对照（12 常规 + 10 极端 × 双模型，M1 `onset_sha256` 22/22 逐位一致），极端失稳率由 `A/B/C` 的 `100%/50%/50%`（M1）与 `70%/60%/60%`（M2）降至 `D_v4.0` 的 **`0%/10%`**，且停距相对 `D_v3.0` 收回 `-5.57 / -6.77 m`；② 矩阵 2 三档闭环（`blind / observer / truth`，含车规噪声/$\pm 10\%$压力误差/Dugoff 失配），`observer` 在双模型上捕获 `41.7% / 50.0%` 横摆 RMSE 天花板（M1 7/7 零失稳，同时如实记录 M2 `E2` 骤降滞后与 `F7` 低速超时边界）；③ 矩阵 3 执行器四档时滞扫参（`EMB 15/0 ms` → `恶劣液压 150/50 ms`），`D_v4.0` 全四档 `0/3` 失稳、`0.00 s` 冲突、横摆仅退化 `+1.5% / +6.4%`（对比 `C` 组冲突 `3.76→5.91 s`、`L2` 停距恶化 `+51%–63%`），详见 [COURSE-P4D-DEEP-EVAL.md](tasks/COURSE-P4D-DEEP-EVAL.md)。

## 历史恢复路线与已合入基线（至 `f0cda33f`）

项目于 2026-11-23 重启正轨，按单条施工线顺序推进（每阶段独立验收并本地提交）：
1. **阶段 0（已完成）**：拆分本地安全提交、归档瘦身进度页、修正过期 T2 状态。
2. **阶段 1（已完成）**：`LAB-M3` 试验台宿主闭环验收。
3. **阶段 2（已完成）**：定位并修复 `test_continuous_solver.py` 在 `road-edge-sdk` 下的 ULP 校验，T2 全部 14 项物理/道路/交通场景检查 `passed=True`，并完成测试体系整顿与按需分层。
4. **阶段 3（已完成并经用户口头验收通过，已锁入本地基线 `28feaa73`）**：
   - 修复双击 `game-current.cmd` / `vehicle-lab.cmd` 与游戏内进入专家试验台闪退（`ScenePipeline.sync_frame()` 事件泵、`LPoint3d`→`LVecBase3f` 双精度兼容、`vehicle_menu` 11 车型动态填充）。
   - 全站 6 站界面统一至落日工坊（Sunset Atelier）视觉语言并回归浅瓷专家试验台与轻透无盒悬浮 HUD，修复 `application.py` 预算生涯开局右上角按钮重叠与 `test_driving_mode_ui.py` 文案断言；全部 93 份改动已锁入本地提交 `28feaa73`。
5. **阶段 4（`PERF-SMOOTH-01` 常态渲染 + 物理/撞后积压专项优化已落地并完成 ABBA 对照，待人工桌面流畅度复核）**：
   - 渲染热路径（`src/scene.py`、`tools/environment/local_kcd_drive.py`、`tools/environment/kcd_local_environment.py`、`tools/environment/kcd_tree_batches.py`）：`self.render` 根级 `sea_time` / `career_origin_y` 改为按 Draw 阶段复用的 `PTAFloat` `ShaderInput`（单节点 `self.ocean` 保持原接口以兼容全部水面测试），消除每帧令全场景 1.4 万+ GeomNode 组合 `RenderState` 失效的根因；`local_origin_y` 与路段 `setPos` 仅在原点/位置实际变化时写入；交通车与转向灯仅在显隐状态变化时调用 `show()`/`hide()`；远树合批索引保持 32 位运算。
   - 物理与交通热路径（`src/suspension_contacts.py`、`src/tire_drivetrain.py`、`src/static_support_read.h` 重编 `src/wheel_contact_kernels.cp314-win_amd64.pyd`、`src/highway_curve.py`、`src/highway_driver.py`、`src/traffic.py`、`src/npc_physics.py`、`src/vehicle_dynamics.py`、`src/vehicle_suspension.py`、`src/vehicle_tires.py`、`src/world_step.py`、`src/simulation.py`、`src/physics_workers.py`）：
     - 滨海/含凸体护栏赛道在保守四轮子步包络内无未接管刚体时直走已支持表面的原生 C 路径（靠近护栏自动无缝回退原世界查询），消除常态每帧大量 Python 回调；
     - 原生 `static_support_read` 静态驻留方法名、无父节点直接复用 `body.getTransform()`、单形状直读 `getShape(0)` 且先比对 `TransformState` 再按需算矩阵（滨海 `0.878→0.467 ms/次`、高速 `0.779→0.325 ms/次`）；
     - 消除 `HighwayCurve.signs` 重复哈希与 `on_asphalt` 远距离无效 `project()`、`HighwayDriver` 弯道重复曲率/邻车计算、`Suspension` 同子步重复 `on_asphalt` 及单子步空 `dataclasses.replace`、`native_*_workspace` 重复哈希百字段 `VehicleConfig`、`observe` 远距交通车无谓 `contactTestPair` 与空流形矩阵求逆、`TrafficVehicle` 重复 `getWheels()`。
   - **第 2 轮定向修复（2026-11-25，基于用户实机反馈，基线 `eeefec54`）**：针对实机反馈“海岸自由驾驶撞栏后仍严重卡顿/操作延迟；无尽高速高速行驶间歇掉帧且进入城市段尤为严重”定位并修复三大根因：
     - **海岸撞栏物理与锁阻塞**：① `src/coastal_collision.py` + `src/simulation.py` 将海岸 `inner-rail` / `outer-rail`（各 256 凸体）拆分为沿线 8 凸体小刚体（保留原命名、原凸体顶点与碰撞掩码），消除全岛大包围盒令 9 车 `BulletWorld.doPhysics` 慢 4× 的根因（`0.545→0.233 ms/substep`，`-57.2%`），并避免远离护栏时误触发 Python 慢查询；② `src/wheel_contact_kernels.c`（重编 `wheel_contact_kernels.cp314-win_amd64.pyd`）+ `src/vehicle_suspension.py` / `src/suspension_contacts.py` / `src/physics_workers.py` 在 `surface_packet_entry` / `joint_surface_values` 接入懒加载跨网格解析面预检（常规拍 0 开销、仅进边 GJK 时提前取后续网格面界跳过冗余 GJK）并将 `cached_surface_entry` / `surface_initial_hits` 切至原生 C Jacobi SVD 消除 Python `numpy.linalg.lstsq` 回调；③ `src/tire_drivetrain.py` 在全部未接管静态体均为已注册纯数值凸体且轮冠启用时交出 `world_lock`，避免海岸撞栏阻塞相机与快照线程；④ `src/simulation.py:_player_manifolds` 跳过空接触流形。
     - **无尽高速城市段渲染**：`tools/environment/local_kcd_drive.py` + `tools/environment/kcd_tree_batches.py` 在城市段接入 `city_static_candidate.batch_static_steps` 静态表面合批（街道/人行道/路缘/标线/路灯/地基/庭院围墙）、将城市 `mainland-city` 橡树（过滤隐藏父节点）纳入远树合批、为中庭/绿带低灌木补齐 190 m `FadeLODNode` 距离裁剪并关闭 1 m 灌木与远离高速的内外街/庭院树 4K 太阳阴影（保留近高速绿带乔木与建筑完整太阳阴影）。
     - **高速流式加载尖峰**：`tools/environment/local_kcd_drive.py` 将 `surface_weights` / `woodland_texture` 覆盖盒从包含 650 m 海面与 480 m 远山的整段球包围盒（`774×774` 像素）收紧为实际采样地表与树冠影响紧包围盒（按 GLSL 越界恒返 0 保持逐像素等价，重算重叠段由 7 段减至 1–2 段）并补齐 `yield` 边界，同时为草格角点增加段内 `floor_point` 缓存；`src/environment/expressway_route.py` 拆分 `surface-prepare` 并将 `surface-coordinates` 每 8 顶点交还预算；`src/environment/surface_mesh.py` 改为 NumPy 向量化顶点/索引打包。
     - **第 2 轮验证证据（分别记账）**：① 同机交叉 ABBA 对照（相对 `eeefec54`）：海岸 8 NPC 撞栏三场景积压分别减少 **`-50.5% / -63.7% / -49.0%`**（`RailScrape` P95 `13.38→11.10 ms`、max `24.24→16.19 ms`；`HighSpdOuterRail` P95 `14.99→11.11 ms`、max `29.78→17.75 ms`；`HardWallGrind` P95 `12.15→10.89 ms`）；无尽高速 KCD2 城市段 `seg 18` 1280×720 离屏渲染静态中位 `21.78→17.79 ms`（`-18.3%`）、P95 `26.43→22.03 ms`（`-16.6%`），**50 m/s 真实穿越城市段中位 `22.79→18.25 ms`（`-19.9%`）、P95 `27.81→22.00 ms`（`-20.9%`）**；流式单帧 `sync_segments(3 ms)` 峰值 `23.51→14.76 ms`（`>16.67 ms` 帧 `1→0`）；城市段优化前后截图人工核对无回归。② 自动化回归：全部修改文件 `ruff check` 0 错；12 份定向物理/环境测试 **145 passed**（另有 `test_h2_map.py::test_oblique_guardrail_impact_does_not_tunnel[120]` 经核实为 `28feaa73` 基线既有失败，原样保留未掩盖）；0/17/23 三种子无头校验 3/3 通过。③ 人工桌面实机体验：待用户通过 `launchers/game-current.cmd` 复测海岸撞栏与无尽高速城市段流畅度。
   - **第 3 轮体验精修与回退修正（2026-11-25，基于两轮实机复测反馈，基线 `5f06043c`→`e37555d0`→`48a3f2ac`）**：
     - 护栏分块调至 `chunk_size=16`、高速左侧树冠净空 0 侵界、消除随相机移动的草地刷漆波纹、近组橡树直用 `LOD1`。
   - **第 5 轮四大实机顽疾综合根治与深度审查收口（2026-11-26，已锁入本地基线 `b1980b53`）**：
     - 全站 UI 极简清扫与微缩公路小车动态加载条；游戏驾驶（`GAME_INPUT` 有界工程容差）与专家试验台（`SIMULATION_INPUT` 严格容差）求解双轨解耦（200 km/h 斜撞护栏与 8 NPC 连撞 `ArithmeticError = 0`）；短窗撞击细分与 `session_clock` 120 Hz 全步无丢时恢复；无限高速流送 3–4× 提速、LOD 外推、`fwidth` 法线粗糙度滤波与太阳阴影扩展；全量审查 P0–P2 修复与 156 项定向回归全通。
6. **阶段 5（`SIM-FIDELITY-02` 汽车理论与高保真实验台 M1–M5 全链路深化已完成自动化 T1 验收，基线 `b1980b53`，当前工作区未提交，待人工桌面体验复核）**：
   - **M1《汽车理论》解析基线与稳态对账**：新增 `src/theory_baselines.py`（旋转质量换算系数 $\delta_k$、功率/坡度平衡、等速百公里油耗包络、制动 `I/β/f/r` 曲线与同步附着系数 $\varphi_0$、二自由度线性不足转向梯度 $K_{\text{lin}}$ 与特征车速 $u_{\text{ch}}$）及 `quasi_steady_circle` 定半径缓增车速扫点实算 $K_{\text{sim}}$ 对账。
   - **M2 悬架 K&C 与外倾推力**：新增 `src/suspension_kc.py`（默认 `suspension_kc_enabled=False`，旧配置逐拍字节兼容）、`mechanical_kernels.c` 摩擦圆受限联合滑移外倾推力重编及支持变外倾与 $M_z$ 独立留出校验的 `coastal-tire-fit-v2`（满秩 8，留出 $M_z$ 最大归一化误差 `2.13e-12`）。
   - **M3 独立簧下 C 内核 18× 提速与 ISO 平顺性**：将 34 维 `solve_unsprung_joint` 固定构型评估与第 10–33 列雅可比下沉至 C 内核（`ride_bump` 单拍由 `~230 ms` 降至 **`13.02 ms/step`**，保持 `1e-9 / 1e-5 / 1e-9` 严格门槛，单子步最大能量误差 `2.10e-10 J`），新增 `unsprung_energy_ledger` 与 `src/iso_ride.py`（ISO 8608 A–D 级随机路面、独立轮心 64 位双精度解析板元空间裁剪、ISO 2631-1 $W_k$ 加权 $a_{wz}$、双峰 PSD 与车轮相对动载）。
   - **M4 2022 GR86 多源留出标定**：新增 `tools/physics/calibrate_gr86_holistic.py`，在保持 `gr86-2022-premium-6mt.json` 原参数零改动前提下生成 `assets/game/vehicle-configs/gr86-2022-kc-calibrated.json` 与盲测报告（二维 Gauss-Newton 2 步收敛，`rank=2, cond=6.69`；训练误差 `+0.06% / +0.15%`；零调参留出盲测 `100–0 mph` 误差 `-3.69%`、`1/4 mile` 尾速 `101.19 mph` vs 实测 `101.0 mph`）。
   - **M5 传感器 EKF 观测闭环与试验台接线**：新增 `src/chassis_observer.py`（带噪 IMU + 轮速滑移 NIS 门控 + GNSS 融合 $\hat{v}_x, \hat{\beta}, \hat{r}, \hat{\mu}$），支持实验台一键切换 `truth` vs `sensor_ekf` 驱动 `ABS+ESC` 与 `LAB-M3` `CoordinatedABSDYCController`，补齐 4 组工程指标面板、65 项（97 行）STIX 公式贴图、5 张离屏实图核对与官方 `T1` 全绿报告（`logs/sim-fidelity-02/t1-validation/summary.json`）。

## 持续生效的用户人工红线

- **存储边界**：所有新增工作、临时文件、日志与构建输出均留 **B 盘**；外部游戏原件、`archive/2026-10-17/legacy/` 与 `../ADAS` 只读。
- **物理与验证**：保持 120 Hz 固定步、唯一权威 Simulation 与既有认可驾驶参数；不丢弃模拟时间、不靠瞬移/放宽断言掩盖问题；外观不暗改物理性能；试验台不将装饰环境混入试验物理。
- **视觉与镜位**：保留用户认可的 **3.2 m 默认追车镜位**与山地认可天空；**建筑大致完成即可，停止立面精细化，优先房子周边景物融洽度与性能**；“自然不等于真实”，新视觉遵循研究 → 设计图 → 实现 → 实机对照。
- **性能优先级**：驾驶中卡顿与**撞击后持续卡顿（物理积压）**优先；进入游戏加载速度低优先级，但加载期间短暂“无响应”需妥善处理。
- **测试与防卡顿纪律（2026-11-23 确立）**：实行“**只测修改部分**”的按需精准测试，不再惯性全量重跑所有历史测试；21 个历史 C 内核逐位微步测试（759 项）已归档至 `tests/deep_native/`，`tests/conftest.py` 自动区分 `@pytest.mark.ui` 与纯 CPU 逻辑测试，菜单 UI 测试支持 `load_initial_scene=False` 跳过无用 3D 场景冷启。
- **实事求是**：自动测试、离屏渲染与人工驾驶/画面/声音体验分开记账；失败、超时、中断、未跑如实记录；本地提交不推远端。

## 活跃任务状态

| 任务包 | 状态 | 最新核实事实 | 当前待办 / 阻断 |
| --- | --- | --- | --- |
| [PLAN-M0-BASELINE-SYNC](tasks/PLAN-M0-BASELINE-SYNC.md) | `in_progress`（自动部分已完结，待人工双端签收） | 2026-12-04 已完成 3 笔历史拆分提交（`712b8000` / `66165e98` / `a70a7b9e`），并根治 `fast_engine.cpp` 与 `fast_joint_solver.hpp` 在 GR86 零速落车及 Torsen 限滑差速器拐点（`argmax=32`）触发的 2 例 `status=-3` 中止；3 套 `lab_batch.py` 预设（32/32）**0 失败**、T1 回归 **78 passed**（注：本机 Codex 沙箱缺 `codex-code-mode-host.exe`，已按预案接手完成） | 待用户实机运行 `launchers/game-ue5-standalone.cmd` 与 `launchers/vehicle-lab.cmd` 签收，并确认是否补充 `LICENSE` |
| [UE5-PLAY-01-GAMEPAD-RECOVER-GHOST](tasks/UE5-PLAY-01-GAMEPAD-RECOVER-GHOST.md) | `in_progress`（自动回归与 Shipping 打包已完结，待实机签收） | 2026-12-04 已落地模拟量协议 `CTRLA` + UE5 标准手柄（含死区/线性度设置）、驾驶期 `R` 原地安全复位与顶部 `toast_seq` 提示、零 Panda3D 只读幽灵车 `src/ue5_ghost.py` 与 UE5 半透明渲染；Ruff 0 错、98 passed、UE5 Shipping 独立版 8/8 隔离 Sim 全通（`0.100–0.193 ms/tick`，`emerg=0`） | 待用户运行 `launchers/game-ue5-standalone.cmd` 实机签收手柄、复位提示与幽灵车回放；下一包可推进 `BRIDGE-UE5-01-LAB-LOOP` |
| [BRIDGE-UE5-01-LAB-LOOP](tasks/BRIDGE-UE5-01-LAB-LOOP.md) | `in_progress`（自动回归与 Shipping 打包已完结，待实机走查） | 2026-12-04 已打通 Lab <-> UE5 双向闭环：`WorkspaceVehicle.controller_profile` + `FastGameSimulation` 接入 `ABS-DYC v4.0` 与一键唤起 UE5、`src/ue5_telemetry.py` 120 Hz 实驾遥测导出（通过 `load_record` 严格校验与 V&V 对比）及 UE5 `F9`/暂停页录制；Ruff 0 错、179 passed、UE5 Shipping 8/8 隔离 Sim 全通（`0.097–0.198 ms/tick`） | 待用户端到端实机走查签收；下一棒进入 `AI-ENV-01-CPP-GYM-RL` |
| [AI-ENV-01-CPP-GYM-RL](tasks/AI-ENV-01-CPP-GYM-RL.md) | `ready`（V3 阶段 M2–M3，后端子块可委派 Codex） | 2026-12-04 已立项：纯 C++20 极速 Gymnasium 环境、规则基线、PPO/SAC 训练与纯 NumPy 运行时、UE5 `T` 键一键 AI 驾驶与安全接管 | 待 `BRIDGE-UE5-01-LAB-LOOP` 完成后启动；Gymnasium 环境/基线/训练与 NumPy 推理子块可委派本机 Codex |
| [LAB-PERF-NATIVE](tasks/LAB-PERF-NATIVE.md) | in_progress | M1 四轮与悬架联合求解、原生 QP 和 M2 独立积分已合入，16 路 324 项为 102.82 s，业务字段对齐存档。ISO C 粗糙路面经过候选筛选、Box 证明及步后目录复用，平均步耗累计约从 69 降至 29 ms，轨迹及能量逐位一致 | 继续降低独立簧下长尾和推进实时性，获取同口径 CarSim 单工况计时 |
| [COURSE-P4D-DEEP-EVAL](tasks/COURSE-P4D-DEEP-EVAL.md) | `done`（已本地提交，待复核后进 P5） | 2026-11-29 基于 `745938a4` 零调参完成全量 324 项双模型对照（`max_workers=16`）：五策略代际矩阵（`onset_sha256` 22/22 一致、`D_v4.0` 极端停距较 `v3.0` `-5.57/-6.77 m`）、三档闭环（`observer` 捕获 `41.7%/50.0%` 横摆天花板并如实记账 M2 残留边界）、四档执行器时滞扫参（`D_v4.0` 全四档 `0/3` 失稳/`0.00 s` 冲突）；4 张高清实图逐张核验无压字，Lab 60 passed | 停在 P4-D 收口节点，等待用户复核结果与实图后再推进 P5 终版课程报告改写 |
| [COURSE-P4C-SOFT-ELLIPSE-CTRL](tasks/COURSE-P4C-SOFT-ELLIPSE-CTRL.md) | `done`（已锁入 `051c8dc8` / `745938a4`） | 2026-11-28 冻结 `course-ctrl-v4.0 (ellipse_soft)` 并完成 P4-C.5 四处审计精修：`LabExperiment` 原生收口三正交开关、观测器消除 O1 掉坑与 O2/O3 下冲、对开路面 `mz_base` 转向方向物理区分消除 M2 闭环 `time_limit`、补充 `E3` 标量均 $\mu$ 同口径对照（M2 `69.73 m` vs `v3.0` `74.41 m`）；M1 `E2/E3` 观测器闭环 3/3 零失稳刹停，Lab 60 passed | 已收口提交 `745938a4` |
| [COURSE-P4B-OBSERVER](tasks/COURSE-P4B-OBSERVER.md) | `done`（已锁入 `b4d787d7`） | 2026-11-28 完成 6 篇经典文献选型、`src/lab_state_estimator.py`（DEKF + Dugoff + 轮动力学反演分轮 $\hat{\mu}_i$ + 车规传感器失真）及双模型反作弊开环验准：干路中踩 `0.888`（旧错估 `0.631`）、`E2` 收敛 `83–92 ms`、`E3` 对开分离度 `0.602/0.649`、弱激励诚实冻结 `100%`，单测 3 passed | 已收口提交 |
| [COURSE-P4A-TIRE-UPGRADE](tasks/COURSE-P4A-TIRE-UPGRADE.md) | `done`（已锁入 `e9248cfc`） | 2026-11-28 完成 M1 标准 Pacejka 5.2 非圆轮胎开关（与 CarSim `Pac52_101.par` 误差 `0.0 N`，$\mu_x/\mu_y=1.15$，抱死掉力 `-25.32%`）、六项整车校核与 `tire_substeps=1/2/4` 步长收敛；切回 `isotropic_circle` 逐位 `0.0` 复现 P3 存档，4+27 passed | 已收口提交 |
| [COURSE-P3-EXT-STRESS](tasks/COURSE-P3-EXT-STRESS.md) | `done`（已锁入 `442f74a3`） | 2026-11-28 完成 10 组极端弯道制动工况 × 双模型 112/112 条压力测试（落盘 `logs/course-p3-ext/`），验证 `D` 在下坡/附着骤降/对开路面的显著救车优势，并诚实暴露 E4 硬截断停距翻倍、M1 正圆轮胎简化与分轮附着观测缺口三大短板 | 已独立锁定成果 |
| [COURSE-P3-BENCHMARK](tasks/COURSE-P3-BENCHMARK.md) | `done`（已锁入 `c0c09a2d`，课程线收口） | 2026-11-28 完成 `course-ctrl-v3.0` 零调参双模型 590 条候选记录（450 制动/449 停车/1 数值失败）正式评价与 8 项口径核查，Lab 18 passed + Game 0/17/23 3/3 通过；正式 7 章《汽车理论》课程研究报告与答辩自主学习手册已落盘于 `docs/reports/` | Lab 课程研究主线正式收口；Game 线可独立按原计划推进 |
| [COURSE-P2F-FIXES](tasks/COURSE-P2F-FIXES.md) | `done`（已锁入 `3d1ca76c`） | 2026-11-28 完成预测三态比例 ABS 与增量横摆力矩目标 QP 修复、直线 ABS 验收、2×2 联合验证及同 7-DOF 换胎控制变量，P1+P2/P2F 16 passed，冻结 `course-ctrl-v3.0` | 已收口提交 `3d1ca76c` |
| [COURSE-P2-CONTROLLERS](tasks/COURSE-P2-CONTROLLERS.md) | `done`（已锁入 `b43018cc`） | 2026-11-27 完成统一 ISO 口径 A/B/C/D 公平对照架构（`src/chassis_controllers.py`）、零隐藏干扰与真值/EKF 严格隔离；随后于 `371efa8b`（P2.5）与 `0daf246d`（P2-V）完成消融与外部轮胎/跨模型验证 | 已收口提交 `b43018cc` / `371efa8b` / `0daf246d` |
| [COURSE-P1-PROTOCOL](tasks/COURSE-P1-PROTOCOL.md) | `done`（已锁入 `83512dfe`） | 2026-11-27 完成弯道制动显式状态机、`SteadyStateCriteria` 9 项判据、巡航挡位同步初始化、分级 `brake_demand`、ISO 8855 坐标出口与真实物理方向测试、有效车速区间失稳指标与四类正交结果分类；113 passed + 12 passed、游戏 0/17/23 无头 3/3 通过 | 已收口提交 `83512dfe` |
| [COURSE-P0-VALIDATION](tasks/COURSE-P0-VALIDATION.md) | `done`（已锁入 `3d133fe3`） | 2026-11-27 完成项目定位收口、旧路线图归档标注，及 `reference-rwd` 与 `gr86-2022-kc-calibrated` 双车六项基础模型校核与 `substeps=1/2/4/8` 步长敏感性扫描（`ruff` 本阶段文件 0 错、`test_course_model_validation.py` 4 passed、产出于 `logs/course-p0/`） | 已收口提交 `3d133fe3` |
| [SIM-FIDELITY-02](tasks/SIM-FIDELITY-02.md) | `in_progress`（待人工桌面复核） | 2026-11-26 完成方向 4（M1–M5）全链路深化：余志生《汽车理论》解析基线与准稳态定圆扫点对账、悬架 K&C 运动学与外倾推力 + `coastal-tire-fit-v2`、34 维簧下算子 C 化提速 ~18×（`13.02 ms/step`）+ 能量账闭合 + ISO 8608/2631-1 随机路面平顺性、2022 GR86 二维满秩留出标定（`cond=6.69`，`100–0 mph` 盲测 `-3.69%`、`1/4 mile` 尾速 `101.19 mph`）、15 维传感器 EKF 观测闭环驱动 `ABS+ESC` / `ABS–DYC`；官方 `T1`（全仓 Ruff + 定向 Pytest + 0/17/23 无头）与 5 张离屏实图核对全通 | 待用户通过 `launchers/vehicle-lab.cmd` 桌面体验新工况、四组工程指标与 `sensor_ekf` 闭环对比 |
| [LAB-M3](tasks/LAB-M3.md) | `done`（人工桌面随时复核） | 2026-11-23 宿主闭环与前端精修全部通过：课程单测 12 passed、五工况闭环及 S2 A/B 读回通过（S2 停距 38.30→32.70 m、侧偏 10.53°→3.64°）、试验台 UI 43 passed、Ruff 与 0/17/23 三种子通过，已修复结果卡压字并补齐 A/B 控制策略标识（16:9/4:3 实图核对） | 无自动阻塞；可随时经 `launchers/vehicle-lab.cmd` 桌面复核 |
| [CAREER-SEASON-01](tasks/CAREER-SEASON-01.md) | 已归档（旧 Panda3D 游戏线退役，见 archive/2026-12-02） | 2026-11-23–24 已完成旧版 Panda3D 阶段 2–3；旧游戏外壳已于 2026-12-02 退役归档，后续游戏体验与生涯迭代全面转入 UE5 独立版 | 历史记录留档，不再沿旧入口推进 |
| [PERF-SMOOTH-01](tasks/PERF-SMOOTH-01.md) | 已归档（旧 Panda3D 游戏线退役，见 archive/2026-12-02） | 2026-11-26 完成旧 Panda3D 渲染与碰撞性能优化并锁入基线；现行游戏已切换至 UE5 5.8 + 纯 C++20 `fast_game_engine.dll` | 历史记录留档，不再沿旧入口推进 |
| [UE5-ROUND2](tasks/UE5-ROUND2.md) | `in_progress`（待用户驾驶手感复核） | UE5 Shipping 接入 36/12 字段快照和主车、18 NPC 动态灯组，完成三图实拍及八车型灯位复核。暮金 busy 1600×900 采样 2639 帧，120.0 FPS、p99 8.40 ms、`over16.67=0`，Sim 120.00 Hz，采样内 0 Spawn | 随 `PLAN-M0-BASELINE-SYNC` 统一由用户实机体验签收 |
| [VISUAL-ATMOSPHERE-01](tasks/VISUAL-ATMOSPHERE-01.md) | `in_progress`（R5 Shipping 实拍 6 图全部肉眼核验通过，待人工桌面体验） | 2026-12-02 响应实机反馈完成 **R5 光照暗部救活 + 全图去糊锐化 + 四档视角与 3D 驾驶舱重构** 并重打 UE 5.8 Shipping 独立包（`ue5/Packaged/Windows`） | 随 `PLAN-M0-BASELINE-SYNC` 统一由用户实机体验签收 |
| [VISUAL-EXTEND-01](tasks/VISUAL-EXTEND-01.md) | 已归档（旧 Panda3D 游戏线退役，见 archive/2026-12-02） | 试验台光照（设计 36）已保留；旧 Panda3D 滨海/高速环境项已随旧游戏外壳退役归档 | 历史记录留档，不再沿旧入口推进 |
| [CHALLENGE-REBUILD-01](tasks/CHALLENGE-REBUILD-01.md) | 已归档（旧 Panda3D 游戏线退役，见 archive/2026-12-02） | 统一预算报价、子步燃油计量与联合奖牌核心规则已并入主线，旧 Panda3D 前端已退役归档 | 历史记录留档，不再沿旧入口推进 |

## 近期基线与验证索引

- 阶段 0 本地拆分基线：在原 `15c321f5` 上按性能核心、视觉环境、预算挑战与第一季玩法、`LAB-M3` 试验台接入及文档归档整理为清晰本地提交（详见 `git log -n 6 --oneline`）。
- 2026-11-26 工作区架构整理（基线 `b5a68cb2`）：将 12,517 份历史验收证据（`docs/evidence/`，~5.68 GB）、旧设计草图目录、~180 份已完成任务包、过时阶段评审文档、345 个零引用历史脚本、`src/phase0_app.py` 及本地旧构建/历史日志（`builds/*`、`logs/*` 非缓存项、过期 `build/` 子目录，合计 ~83 GB）统一归档至 `archive/2026-11-26/`（完整映射见本地 `moves.json`）；测试依赖的 21.8 MB 最小夹具沉淀至 `tests/data/fixtures/`，README 展示图移至 `docs/screenshots/`，本机运行缓存与活跃 SDK 原位保留。验证：`ruff check src tests tools` 0 错、0/17/23 三种子 headless 1200 步全通、夹具重定位非 UI 176 项与 UI 22 项均零路径错误通过（既有非路径失败如实留存：`test_local_kcd_drive.py` 2 项 GPU 脚本与异步加载假设、`test_virtual_driver_ui.py`/`test_workshop_journey_ui.py` 13 项历史接口差异）。
- 下一步执行：按 V3 路线单条施工线启动 [PLAN-M0-BASELINE-SYNC](tasks/PLAN-M0-BASELINE-SYNC.md)——先拆分本地提交 `BACKEND-HARDENING-2026` 与 `LAB-ENHANCEMENT-2026`，委派本机 Codex 协助对齐 `fast_engine.cpp` 零速过渡并根治 GR86 两例 `-3` 收敛中止，同时由用户实机运行 `launchers/game-ue5-standalone.cmd` 与 `launchers/vehicle-lab.cmd` 完成双端体验签收；随后顺次推进 [UE5-PLAY-01](tasks/UE5-PLAY-01-GAMEPAD-RECOVER-GHOST.md) -> [BRIDGE-UE5-01](tasks/BRIDGE-UE5-01-LAB-LOOP.md) -> [AI-ENV-01](tasks/AI-ENV-01-CPP-GYM-RL.md)。
