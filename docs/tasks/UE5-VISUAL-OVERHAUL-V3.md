# UE5-VISUAL-OVERHAUL-V3 全 8 图次世代清新鲜丽锐利画面大重塑

1. 状态：`in_progress`（全 8 图 5 套 2K 洁净 PBR 贴图库、89 份线性 PBR 鲜活植被材质、深度感知 5-tap CAS 后处理、晴雨分治沥青、蓝天体积云与 80,974 花草安全增密、零灰膜电影色彩分级、海湾蓝默认车漆、全 8 图 `.spc` 稳定 PSO 烘焙、Shipping 终包构建、冷/热启着色器缓存实证、10 组 1600×900 实拍与 157.6 FPS `PerfBench` 已全部自动通过；待用户运行 `launchers/game-ue5-standalone.cmd` 实机体验确认）。
2. 严守边界：零改动 120 Hz 物理求解器、车辆动力学参数、3.2 m 默认追车镜位与 Lab 线代码；全部构建产物、日志与截图留存 B 盘。

## 一、核心视觉变革（借鉴 `Hillpasstrail` 洁净色彩经济学 × 《极限竞速：地平线 5》清透光影）

1. **5 套全新 2048×2048 幂次高清洁净 PBR 核心贴图库（`B:\AI agent\CoastalDriveUE5\Tools\generate_art_textures.py`）**：
   1. 全新生成干爽微骨料玄武岩沥青（`asphalt_diff/nor/rough_2k.png`）、高明度笔触感清新草甸（`meadow_diff/nor/rough_2k.png`）、高明度层理石灰岩/崖岩（`rock_diff/nor/rough_2k.png`）、浅暖灰白洁净碎石路肩（`gravel_diff/nor_2k.png`）与三频非正交海洋涌浪法线（`water_nor_2k.png`），全部导入 `/Game/CoastSprint/Textures/`，彻底告别旧版暗褐脏噪底图。
2. **全 8 图线性 PBR 鲜活材质体系与近似球面植被（`B:\AI agent\CoastalDriveUE5\Tools\upgrade_ue5_art_quality.py`）**：
   1. 彻底重塑全 8 图全部 89 份植被材质（64 份树冠/灌木/丝柏/暖棕灌木枝 + 16 份根暗尖亮 3D 草簇 + 9 份多色野花簇）：接入近似球面 4 档清新明暗（底部冷青暗影 → 中调鲜纯 → 顶冠阳光暖亮）与克制通透次表面散射 SSS，按真 UE5 线性 PBR 量级逐图定色，根治石灰粉树冠与黑焦枯枝灌木；
   2. 升级保明度 `TRIPLANAR_TERRAIN_HLSL` 与全 8 图地形/崖壁/远山/苔藓巨岩色板，加入远山海拔林线草岩分层与高频岩脊法线；
   3. 升级 `OCEAN_WATER_HLSL` 呈清透地中海翡翠浅海 → 宝石湛蓝深海渐变与阳光微波闪光；
   4. 升级亮银洁净镀锌护栏、高对比热熔白/黄标线与 `ClearCoatRoughness=0.028` 双层金属清漆车漆及深黑轮胎。
3. **深度感知 CAS 去糊与晴雨分治沥青（`B:\AI agent\CoastalDriveUE5\Tools\upgrade_ue5_atmosphere.py`）**：
   1. 在常驻后处理材质 `M_PP_CoastalAtmosphere` 中集成 AMD FidelityFX 风格 5-tap 深度感知 CAS 锐化（0–160 m 近中景刀切级锐利，严格按深度跳过天空与极远山体零噪点零白边）与温和局部增鲜（`0.09`）；
   2. 沥青着色器实行晴雨分治：5 张晴朗赛道（`coast-club`、`coastal-loop`、`expressway-morning`、`budget-bend`、`ridge-club`）关闭大面积模糊蜡膜水洼，呈现干爽深邃炭灰微骨料颗粒；3 张雨后/夕阳赛道（`budget-valley`、`coast-final`、`expressway-amber`）保留边界清晰、镜面高反光的局部分散排水水洼。
4. **全 8 图钴蓝天穹、干净体积云与 80,974 近景花草增密（`B:\AI agent\CoastalDriveUE5\Tools\upgrade_ue5_world_overhaul.py`）**：
   1. 原地校准全部 8 张 `.umap` 关卡的 `SkyAtmosphere`（日间深邃纯净钴蓝瑞利散射 + 低 Mie 浊度 + 柔和 `sky_lum` 绝不裁切纯白）、恢复引擎原版干净 `m_SimpleVolumetricCloud_Inst` 体积云（零白点噪点）、将 `ExponentialHeightFog` 起雾距推至 `120–155 m`；
   2. 对全 8 图护栏外既有草簇、野花与灌木 HISM 实例按局部坐标系安全幂等增密共 **80,974** 个实例（全部打上 `VisualOverhaulV3Densified` 标签，兼容 6 张静态图与 2 张无限瓦片高速）。
5. **彻底撕掉灰膜、终结 TSR 拖影与海湾蓝主角车（`CareerBridgeGameMode.cpp`、`DefaultEngine.ini`、`src/career_garage.py`、`src/skins.py`）**：
   1. 全 8 图 `ColorOffset` 彻底归零，恢复通透胶片反差（`FilmSlope=0.90`、`FilmToe=0.46`、`FilmShoulder=0.26`、`AO=0.68`），取消 `SkyColorNeutralize` 灰化，将 `MinLowerHemiColor` 压回 `0.07–0.15`，重塑阳光明媚 × 清冷阴影的高光比与鲜活色彩分级；
   2. 将 TSR 历史采样从 `16` 调优至 `8`（大幅降低高速行驶运动模糊，仍保留防闪烁三开关与 FP16 历史）、`r.MipMapLODBias=-0.65`、`r.Tonemapper.Sharpen=0.35`（由后处理深度感知 CAS 主导锐化），草花剔除距离放宽至 `115–155 m`；
   3. 将 GR86 默认展示车漆切换为高辨识度**海湾蓝**并提纯 5 款车漆线性色彩。

## 二、分类验收记账

| 验收项 | 版本 / 场景 | 命令或脚本 | 证据路径 | 实测结果 |
|---|---|---|---|---|
| Python 单测与代码检查 | `career_garage.py` / `skins.py` + 物理后端 | `ruff check` + `pytest -q tests/test_career_garage.py tests/test_game_fast_backend.py` | 本轮终端日志 | `ruff` 0 错；**36 passed**（`6.76 s`） |
| 全 8 图隔离 Sim 校验 & Shipping 终包 | `B:\AI agent\CoastalDriveUE5\Packaged\Windows` | `tools\ue5\build_standalone_ue5_game.py --config Shipping` | 终版打包日志 | 编译、Cook、打包零错；8/8 地图隔离 Sim 全通（`0.098–0.199 ms/tick`），最新 `.spc` 已打入 `.pak` |
| 首次冷启 vs 二次热启着色器缓存 | 全新空 `UserDir` 连续冷/热启 | `verify_final_overhaul.py`（`-PrewarmOnly`） | `logs/ue5-visual-overhaul-v3/run-final-cache-clean/Saved/Logs/ShaderPrewarm.log` | 冷启：`SHADER_PREWARM_DONE first_run=1 elapsed_s=2.157 bundled_compiled=379 assets_warmed=262 remaining_bundled=0 remaining_async=0`；热启：`SHADER_PREWARM_SKIPPED_CACHED elapsed_s=0.000` |
| 性能与帧时稳态（`PerfBench`） | `expressway-amber` 1600×900 100% 均衡档 18 车 `busy` | `-PerfBench -PerfEndless -MapId=expressway-amber` | `logs/ue5-visual-overhaul-v3/PerfBench-VisualOverhaulV3_Final_1600.txt` | **AVG_FPS = 157.6**，`FRAME_MS mean=6.35 / p95=6.89 / p99=7.22 / max=8.62 ms`，`over16.67=0 / 3466 帧`，换格帧 `5.92 ms`，Sim `119.99 Hz`，`traffic_spawns=0` |
| 全 10 组 1600×900 Shipping 实拍 | 全 8 图追车 + 3D 驾驶舱 + 车库 ClearCoat（两轮迭代 + 终版阴影微调） | `verify_v4_visuals.py --prefix v5` + `verify_final_overhaul.py` | `logs/ue5-visual-overhaul-v3/shots/v5_*.png` | 全 10 组清晰锐利、钴蓝天穹、鲜活植被与干爽沥青全部落盘待终审 |
| 人工实机桌面驾驶体验 | 桌面可见窗口实测动态画面、切格、手感与声音 | 运行 `launchers/game-ue5-standalone.cmd` | 待用户实机反馈 | **待用户实际体验确认** |
