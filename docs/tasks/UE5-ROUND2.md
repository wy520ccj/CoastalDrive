# UE5-ROUND2 动态车灯与驾驶相机

## 范围与基线

- 施工在 `B:/AI agent/CoastalDriveUE5`，基线为 Round 1 SimBundle 搭配 R5 Shipping。UE5 目录无 Git 元数据，基线与交付 EXE 的 SHA-256 记在 `logs/ue5-round2/delivery-hashes.txt`。
- 继续使用同一个 120 Hz SimBundle。UE5 消费 SNAP 30–35 和 TRAF 11，保留旧包的后缀兼容。制动超过 0.08 同时驱动车尾、高位制动灯和湿路材质参数。
- 保留 UE5 追车 6.45、8.85、11.50 m 基线。弯道前瞻限幅 2.6°，叠加有界的纵向载荷感、0.28 s 冲击反馈及驾驶舱升挡脉冲。驾驶阶段按住 V 后视，设置页已列出键位。

## 灯组制作

- 对照 Toyota GR86 官图研究分离的尾灯、第三制动灯和倒车灯位置，对照 Porsche 930 原厂街景研究琥珀与制动红的亮度层级。参考照片只存于证据目录。 [Toyota 图库](https://pressroom.toyota.com/album/2022-toyota-gr86/) · [Porsche 930 实拍](https://newsroom.porsche.com/en_PME/2024/scene-passion/porsche-911-turbo-paris-christophorus-411-36667.html)
- 先生成 `lamp-design.png`。按原车灯罩使用薄窄发光面，车尾倒影只出现在湿润区域，黄昏的暖白锥光压低到路面。
- 编辑器导出八款实际静态网格与材质槽。离线沿 ±X 采样灯附近表面，以包围盒比例记入 `Content/Data/vehicle_lamps.json`。灯片尺寸以厘米保存。轮网格轴心与轮高已核对，采样报告在 `vehicle-bounds-slots.json`、`vehicle-lamp-fit.json`、`vehicle-fit-check.txt`。
- 18 个 NPC 池位轮换使用六款网格。每个位初始化六片灯，共享材质实例，按状态边沿更新。左右转向同源闪烁 1.65 Hz，超过 140 m 保留示宽状态。主车制动点光和黄昏前照锥光均无实时阴影。
- `Tools/build_dynamic_lamp_materials.py` 重建灯片和灯罩材质。湿路反光强化保留原 R5 MPC 参数 GUID，按当前车型尾灯间距分布。两类编辑器脚本均 0 错误，灯组资产由 IoStore 实际索引核对。

## 构建与验收

- 构建命令为 `.venv/Scripts/python.exe tools/ue5/build_standalone_ue5_game.py --config Shipping`。旧构建命令在 NullRHI Cook 阶段尝试创建 WorkGraph 全局着色器并崩溃。对 Cook 子进程传入 `r.CreateShadersOnLoad=0` 恢复构建，Shipping 预热设置沿用原值。
- 已运行 Windows Shipping 包、保留最新 SimBundle。验收记录、画面和复现脚本集中在 `logs/ue5-round2/`。

| 1600×900 原生分辨率，暮金高速 busy，22 s | Round 1 基线 | Round 2 交付包 |
| --- | ---: | ---: |
| AVG_FPS | 119.9 | 120.0 |
| FRAME_MS mean / p99 / max | 8.34 / 8.49 / 13.51 | 8.33 / 8.40 / 8.51 |
| over16.67 | 0 | 0 |
| Sim step Hz | 119.98 | 120.00 |
| 帧数 | 2638 | 2639 |

- PerfBench 使用 `-RenderOffScreen -PerfBench -PerfEndless -MapId=expressway-amber -TrafficDensity=busy -ResX=1600 -ResY=900`。最终录得 18 辆 NPC，18 次加载期建池，采样内 0 次 Spawn。原始报告为 `PerfBench-Round2Baseline1600.txt` 和 `PerfBench-Round2Final1600.txt`。隔离 Sim 8/8 图通过。
- 三张最终实拍为 `CareerUE-round2-morning-shipping-live.png`、`CareerUE-round2-amber-shipping-live.png`、`CareerUE-round2-coast-shipping-live.png`，同名文本记录 SNAP / TRAF 与灯光状态。晴晨图包含真实制动和转向。暮金图踏板和湿路参数均为 1.000。
- 八款车的前视和制动近照见 `vehicle-front-shipping.jpg`、`vehicle-rear-shipping.jpg`。实拍发现远航 GT 的前灯片与 i20 的高位制动灯偏离可见灯位，两处复采网格并复拍。远航 GT 的转向与倒车分区一起移入原灯罩轮廓。
- Shipping 键盘取证观察到追车和驾驶舱后视，驾驶舱释放回正后前照锥光仍开启。倒车实拍记录 `gear=-1`。驾驶手感等待用户实际驾驶复核。
- 软件检查中，新灯材质脚本和打包脚本 Ruff 通过。原有大气脚本的异常处理仍有两条既有 Ruff 提示。本轮文件留在本地未提交。

## 改动位置

| 项目 | 路径 |
| --- | --- |
| 遥测、灯具、相机与拍照取证 | `Source/CoastalCareerUE/CareerBridgeGameMode.h`、`CareerBridgeGameMode.cpp` |
| 设置快捷键 | `Source/CoastalCareerUE/CoastalAtelierUI.cpp` |
| 车型灯位 | `Content/Data/vehicle_lamps.json` |
| 灯片与灯罩 | `Tools/build_dynamic_lamp_materials.py`、`Content/CoastSprint/Vehicles/Materials/M_Veh_DynLamp.uasset`、`M_Veh_DynLens.uasset` |
| 湿路制动倒影 | `Tools/upgrade_ue5_atmosphere.py` 与其中列出的 8 个沥青材质 |
| Cook 选项 | CoastalDrive 的 `tools/ue5/build_standalone_ue5_game.py` |
