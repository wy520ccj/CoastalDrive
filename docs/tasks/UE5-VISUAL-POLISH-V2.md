# UE5-VISUAL-POLISH-V2 画面防抽搐闪烁、美术资产全面重塑与首次启动着色器预编译缓存

1. 状态：`in_progress`（全量代码修改、美术与材质重建、940 条内置 `.spc` 烘焙、Shipping 终包构建、冷/热启着色器缓存实证、9 组 1600×900 实拍逐张肉眼审验与 157.2 FPS `PerfBench` 全部通过；待用户双击 `launchers/game-ue5-standalone.cmd` 实机驾驶验收手感与动态观感）。
2. 协同方式：规划与终审由 Gemini 4 Neon (High) 负责；Phase 1（C++ 渲染稳态、防抽搐闪烁与首次启动着色器预编译缓存系统）派发本机 Codex `gpt-6.2-sol`（`high`）独立完成并零错通过 `Shipping` 编译；Phase 2–4（3D 驾驶舱重塑、2048×2048 幂次沥青、全 8 图 Triplanar 地形/远山/海面、ClearCoat 车漆、PSO 录制烘焙与 Round 2 精修闭环）由 Neon中完成并整合打包。
3. 严守边界：零改动 120 Hz 物理内核、车辆动力学参数与 Lab 线代码；全部构建产物与日志留存 B 盘。

## 一、画面抽搐与闪烁 6 大根因修复（Phase 1，Codex `gpt-6.2-sol` `high`）

修改文件：`B:\AI agent\CoastalDriveUE5\Config\DefaultEngine.ini`、`DefaultGame.ini`、`Source\CoastalCareerUE\CoastalCareerUE.Build.cs`、`CareerBridgeGameMode.h/.cpp`、`CoastalAtelierUI.h/.cpp`。

1. **恢复 TSR 时域抗闪烁与高清纹理采样**：重新启用 `r.TSR.ShadingRejection.Flickering=1`、`r.TSR.Resurrection=1`、`r.TSR.ReprojectionField=1`、高精度 FP16 历史缓冲（`r.TSR.History.R11G11B10=0`）与 16 历史样本；关闭造成快速转向与高速切格 1 帧物体闪烁的 `r.HZBOcclusion=0`；均衡档（默认）升级至 3 级联 2048 阴影、全分辨率 SSR（`r.SSR.HalfResSceneColor=0`）、`r.MaxAnisotropy=16`、`r.MipMapLODBias=-0.50`、`r.Streaming.PoolSize=3072`、`r.Streaming.FullyLoadUsedTextures=1`，取消 2K+ 屏自动降为 85% 渲染比例。
2. **修复移动交通车与无限高速 1 km 切格的 TSR 运动矢量错乱**：`UpdateTrafficVisuals` 正常连续行驶改用 `ETeleportType::None`（仅在跳变回收或换格当帧传 `TeleportPhysics`）；无限高速跨越 1 km 格线重锚定时同帧平移主车、可见 NPC、瓦片与相机并触发 `SetGameCameraCutThisFrame()`，彻底杜绝切格 1 帧全屏拖影闪烁（实测切格当帧 `8.37 ms`）。
3. **消除主车、镜头与 NPC 高频抖动抽搐**：`UpdateSmoothedCarPose` 缓冲延至 26 ms、受限 PLL（`0.88–1.12×`）、断包 35 ms 衰减外推与 Hermite 切线限幅；追车镜头加入垂直高度 Z 阻尼过滤 120 Hz 悬架微颤；驾驶舱视角加入柔和 Pitch/Roll 微阻尼；NPC 加入速度前向预测。
4. **消除后处理开关闪烁**：`M_PP_CoastalAtmosphere` 保持 `Weight=1.0` 常驻，无效果时着色器内直出原色，消除太阳进出视锥时的通道硬切换闪动。

## 二、首次启动着色器/PSO 全量预编译与持久化缓存（禁止游戏时着色）

1. **内置 8 图全量 `.spc` 管线缓存**：使用 `-logPSO -RecordPSOTour` 自动遍历全部 8 张地图 × 8 款车型 × 追车/3D 驾驶舱 × 18 辆 NPC 车流与动态灯组，经 `ShaderPipelineCacheTools Expand` 生成 **940 条稳定 PSO**（`B:\AI agent\CoastalDriveUE5\Build\Windows\PipelineCaches\CoastalCareerUE_PCD3D_SM6.spc`，`55,901` 字节）并直接打入 Shipping `.pak`。
2. **首次启动全屏预热与二次秒进**：新增落日工坊全屏预编译进度界面（`COASTAL DRIVE / 正在编译着色器缓存`），首次启动自动消耗全部内置 `.spc` 队列并加载预热 `Content/Data/shader_prewarm_manifest.json` 中全部 **262 项已 Cook 资产**（43 个车辆/驾驶舱网格 + 219 份全 8 图材质），完成后增量写入本地缓存与 `Saved/ShaderCacheState.json`（绑定构建戳、显卡与驱动版本）并暂停游戏期批处理编译；二次及后续启动命中缓存直接 1 毫秒跳过。

## 三、美术资产与材质全面升级（Phase 2 + Round 2 精修）

改动脚本：`B:\AI agent\CoastalDriveUE5\Tools\generate_cockpit_assets.py`、`import_cockpit_assets.py`、`generate_art_textures.py`、`upgrade_ue5_art_quality.py`、`upgrade_ue5_atmosphere.py`。

1. **修复沥青非 2 次幂贴图发糊闪烁根因**：发现原 `asphalt_diff/nor/rough` 为 `1310×2048` 非 2 次幂（UE5 自动禁用 Mipmap 导致中远景路面呈现爆米花噪点闪烁）。全新生成并导入 `2048×2048` 幂次细腻公路沥青 PBR 贴图，配合近景清晰法线+远距平滑衰减（`14–75 m`）、`3.2×` 真实颗粒尺度及柔和自然水洼与克制 Fresnel 补光，根治爆米花噪点与 `CoastFinal` 黑洞油污坑。
2. **重塑全 8 图远山、崖壁与草坡**：原地升级全部 8 张地图的 `Mountain/Cliff/Meadow/Gravel` 材质为 **World-Space Triplanar 三向投影 + 超宏观/中景/微观三尺度防平铺 + 双频高度岩层层理 + 物理坡度岩草混层**，彻底告别 UV 拉伸与光滑灰棕包山。
3. **重做全 8 图海面与溪流**：采用三层非正交涌浪交叉法线 + 远距及掠射角法线衰减 + 物理 Fresnel 深浅海渐变，彻底消除重复横条纹与远海闪点。
4. **彻底重做 3D GT 驾驶舱**：以一体化流线皮革 GT 仪表遮光罩、嵌入式金属边框中控屏、金属叶片空调出风口、流线织物 A 柱与 64 段人体工学 D 型方向盘替代原积木矩形盒与浮空黑弧条；仪表盘升级至 `2048×1024`、中控屏升级至 `1024×512`，新增 4 套 `1024×1024` 无缝内饰 PBR 贴图（Nappa 皮革、Alcantara 翻毛、2×2 斜纹碳纤、拉丝铝）；Round 2 精修顶部橙色缝线彻底消除穿模。
5. **车辆清漆与玻璃升级**：全部 8 款主车与通用动态车漆升级为 UE5 **`MSM_ClearCoat` 双层金属清漆**，车窗升级为高反光深色汽车玻璃，轮毂与橡胶轮胎材质同步精调。

## 四、分类验收记账

| 验收项 | 版本 / 场景 | 命令或脚本 | 证据路径 | 实测结果 |
|---|---|---|---|---|
| 8 图隔离 Sim 校验 & Shipping 终包 | `B:\AI agent\CoastalDriveUE5\Packaged\Windows` | `tools\ue5\build_standalone_ue5_game.py --config Shipping` | `logs/ue5-visual-polish-v2/r2-package-final.log` | 编译与 Cook 零错；8/8 地图隔离 Sim 全通（`0.100–0.219 ms/tick`），940 条 PSO `.spc` 已打入 `.pak` |
| 首次冷启 vs 二次热启着色器缓存 | 全新空 `UserDir` 连续冷/热启 | `-PrewarmOnly` + `-UiShot=ShaderPrewarm -ForcePrewarm` | `logs/ue5-visual-polish-v2/run-shader-cache-final/Saved/Logs/ShaderPrewarm.log`、`shots/v2_shader_prewarm.png` | 冷启：`SHADER_PREWARM_DONE first_run=1 elapsed_s=2.342 bundled_compiled=413 assets_warmed=262 remaining_bundled=0 remaining_async=0`；热启：`SHADER_PREWARM_SKIPPED_CACHED elapsed_s=0.001` |
| 性能与帧时稳态（`PerfBench`） | `expressway-amber` 1600×900 100% 均衡档 18 车 `busy` | `-PerfBench -PerfEndless -MapId=expressway-amber` | `logs/ue5-visual-polish-v2/PerfBench-VisualPolishV2_1600.txt` | **157.2 FPS**，`FRAME_MS mean=6.36 / p95=6.92 / p99=7.25 / max=8.23 ms`，`over16.67=0 / 3457 帧`，Sim `119.99 Hz`，`traffic_spawns=0`，全分辨 SSR + FP16 16 采样 TSR + 3 级联 2048 阴影全部生效 |
| 9 组 1600×900 Shipping 实拍肉眼审验 | 6 地图追车 + 3D 驾驶舱 + 车库 ClearCoat + 预编译界面 | `logs/ue5-visual-polish-v2/verify_shipping_visuals.py` | `logs/ue5-visual-polish-v2/shots/v2_*.png` | 9/9 逐张肉眼审验通过：路面颗粒与水洼自然无黑坑无爆米花噪点、海面无横条纹、远山层理立体、驾驶舱一体化皮革罩与 2K 仪表盘零穿模且指针精准、车库 ClearCoat 金属漆锐利 |
| 人工实机桌面驾驶体验 | 桌面可见窗口实测动态画面、切格、视角与声音 | 运行 `launchers/game-ue5-standalone.cmd` | 待用户实机反馈 | **待用户实际体验确认** |

## 五、Round 3 深度画面跃升（2026-12-02，Codex `gpt-6.2-sol` `high` + Neon中协同收口）

1. **Phase 3A（Codex `gpt-6.2-sol` `high` 实施并零错编译 Shipping）**：
   1. 根治 `CoastSprint` 车库远海地平线黑带：开启 `r.VolumetricCloud.EnableAerialPerspectiveSampling=1`、`StepSizeOnZeroConservativeDensity=1`、三档云采样升至 `32 / 48 / 64`，并针对沿海冲刺大气地表切线精准下移大气基准 500 m 与云高补偿，车库双角度复拍确认地平线黑带 100% 消失；
   2. 反射与贴地厚度升级：`SkyLight->CubemapResolution = 512`（校准后重捕获）、太阳开启屏幕空间接触阴影（`ContactShadowLength = 0.08`）、均衡/高画质档启用 `r.AmbientOcclusionLevels = 2`（强度 `0.56`、半径 `115`）；
   3. 3D 驾驶舱补光提至 `26 cd`，并在仪表罩上沿内檐预建 **5 颗微型 3D 实时 RPM 换挡提示灯**（`5200/5800` 绿、`6300/6750` 琥珀、`7150` 亮红、`7450+` 8 Hz 红闪，零运行 Spawn）。
2. **Phase 3B–3C（Neon中实施、946 条 `.spc` 重录烘焙与全 8 图 11 组实拍验收）**：
   1. 升级 `upgrade_ue5_atmosphere.py`：引入顺路向轮胎磨光压痕与自然拉长薄水膜（粗糙度 `0.072–0.22`、湿区多孔变暗 `0.82 / 0.70`、极克制掠射补光 `0.008`），彻底消除雨后水洼泛白圆斑；
   2. 升级 `upgrade_ue5_art_quality.py` 与 `import_cockpit_assets.py`：全 8 图 49 份树冠/灌木材质注入世界坐标低频个体自然色差（±14%）与垂直自遮蔽体积光影；道路白/黄标线混入微沥青肌理与车辙磨损；巨岩升级 Triplanar 朝天面苔藓/风化混层；弯道警示牌提升反光对比度；抬升驾驶舱皮革/Alcantara 质感与中控屏可读性（`2.35` 自发光）；
   3. 终版 Shipping 验收实测：
      1. 着色器冷/热启（`logs/ue5-visual-polish-v2/run-shader-cache-test/Saved/Logs/ShaderPrewarm.log`）：冷启 `SHADER_PREWARM_DONE first_run=1 elapsed_s=3.609 bundled_compiled=417 assets_warmed=262 remaining_bundled=0 remaining_async=0`；热启 `SHADER_PREWARM_SKIPPED_CACHED elapsed_s=0.001`；946 条稳定 PSO 已打入 `.pak`；
      2. 性能与稳态（`logs/ue5-visual-polish-v2/PerfBench-VisualPolishV2_1600.txt`，1600×900 100% 均衡档 18 车 `busy`，含 512 IBL + 接触阴影 + `ssao_levels=2` + 48 采样体积云 + 全分辨 SSR + FP16 TSR）：**AVG_FPS = 123.6**、`FRAME_MS mean=8.09 / p95=10.12 / p99=10.58 / max=16.31 ms`、`over16.67=0 / 2718 帧`、Sim `120.01 Hz`、`traffic_spawns=0`；8/8 隔离 Sim 全通（`0.105–0.223 ms/tick`）；
      3. 全 8 图 + 驾驶舱 + 车库 + 预编译界面共 **11 组 1600×900 实拍**（`logs/ue5-visual-polish-v2/shots/v3_*.png` + `v2_shader_prewarm.png`，补齐 `EmeraldValley` 翡翠晨雾幽谷与 `TuscanBend` 暖阳托斯卡纳花丘）全部逐张肉眼审验通过。
