"""实验车辆视窗；姿态和轮姿只读取完成步快照。"""

import math

from panda3d.core import (
    AmbientLight,
    CardMaker,
    DirectionalLight,
    LineSegs,
    Material,
    Quat,
    TextureStage,
    Vec3,
)

from lab_maneuvers import (
    ISO_3888_2_ENTRY_LEAD_M,
    bump_geometry,
    iso_3888_2_corridor,
    reference_path,
)
from lab_materials import (
    daylight_environment,
    lab_asphalt_shader,
    photographed_surface,
)
from paths import resource_root
from skins import apply_skin, vehicle_for_design
from vehicle_visual import load_vehicle, set_vehicle_reflection


class LabScene:
    def __init__(self, base):
        self.base = base
        self.root = base.render.attachNewNode("vehicle-lab-scene")
        self.environment, daylight = daylight_environment(resource_root()/'assets/game/environment/daylight')
        # 输入仅属于当前视窗；关闭实验台即移除，不能覆盖返回驾驶后的环境。
        self.root.setShaderInput('sh_coeffs', self.environment.sh_coefficients)
        set_vehicle_reflection(self.root, self.environment)
        self.sun_offset = Vec3(*daylight['directional_sun'])*30
        self.vehicle = None
        self.wheels = ()
        self.camera_mode = 0
        self.path_bounds = None
        self.path_node = self.root.attachNewNode("trajectory")
        self.baseline_path_node = self.root.attachNewNode("baseline-trajectory")
        self.reference_node = self.root.attachNewNode("reference-path")
        self.surface_node = self.root.attachNewNode("surface-markings")
        floor = CardMaker("lab-ground")
        floor.setFrame(-1000, 1000, -1000, 1000)
        self.floor = self.root.attachNewNode(floor.generate())
        self.floor.setP(-90)
        self.floor.setZ(-.015)
        self.floor.setTexture(photographed_surface('asphalt_03_diff_2k.jpg', color=True))
        self.floor.setTexScale(TextureStage.getDefault(), 1000, 1000)
        self.floor.setShader(lab_asphalt_shader())
        self.floor.setShaderInput('asphalt_normals', photographed_surface('asphalt_03_nor_gl_2k.jpg'))
        self.floor.setShaderInput('asphalt_roughness', photographed_surface('asphalt_03_rough_2k.jpg'))
        material = Material('lab-asphalt')
        material.setBaseColor((1, 1, 1, 1))
        material.setRoughness(.85)
        material.setMetallic(0)
        self.floor.setMaterial(material)
        grid = LineSegs()
        grid.setColor(.38, .40, .40, 1)
        for offset in range(-400, 800, 10):
            grid.moveTo(offset, -400, .001)
            grid.drawTo(offset, 800, .001)
            grid.moveTo(-400, offset, .001)
            grid.drawTo(800, offset, .001)
        grid_node = self.root.attachNewNode(grid.create())
        grid_node.setShaderOff()
        grid_node.setLightOff()
        grid_node.setDepthOffset(2)
        ambient = AmbientLight("lab-ambient")
        ambient.setColor((.015, .02, .025, 1))
        self.root.setLight(self.root.attachNewNode(ambient))
        key = DirectionalLight("lab-key")
        key.setColor((2.6, 2.35, 1.9, 1))
        key.setShadowCaster(True, 2048, 2048)
        key.getLens().setFilmSize(22, 22)
        key.getLens().setNearFar(1, 60)
        self.light = self.root.attachNewNode(key)
        self.light.setPos(105, -12, 20)
        self.light.lookAt(95, 0, .4)
        self.root.setLight(self.light)

    def set_vehicle(self, design, config=None):
        config = design.config if config is None else config
        self.config = config
        if self.vehicle is not None:
            self.vehicle.removeNode()
            for wheel in self.wheels:
                wheel.removeNode()
        definition = vehicle_for_design(design.id, "sports")
        self.vehicle, self.wheels = load_vehicle(self.root, definition, config=config)
        for node in (self.vehicle, *self.wheels):
            set_vehicle_reflection(node, self.environment)
        apply_skin(self.vehicle.getChild(0), 0)
        position = Vec3(95, 0, config.center_of_mass_height)
        self.vehicle.setPos(position)
        for wheel in self.wheels:
            wheel.setPos(wheel.getPos()+position)

    def apply(self, snapshot):
        state = snapshot.player
        self.vehicle.setPos(*state.position)
        self.vehicle.setQuat(Quat(*state.orientation))
        for visual, wheel in zip(self.wheels, state.wheels):
            visual.setPos(*wheel.position)
            visual.setQuat(Quat(*wheel.orientation))
        self.frame_vehicle()

    def frame_vehicle(self):
        """预览和回放共用镜头摆位，只读取显示节点，不产生物理状态。"""
        position = self.vehicle.getPos()
        offsets = (Vec3(4, -6, 2.6), Vec3(0, 0, 24), Vec3(10, 0, 2.5))
        # 预览和载入回放统一竖向视野；宽视窗不再把车辆下半部裁掉。
        lens = self.base.camLens
        horizontal = math.degrees(2*math.atan(lens.getAspectRatio()*math.tan(math.radians(15))))
        lens.setFov(horizontal, 30)
        if self.camera_mode == 1 and self.path_bounds is not None:
            left, right, bottom, top = self.path_bounds
            center = Vec3((left+right)/2, (bottom+top)/2, 0)
            lens = self.base.camLens
            altitude = max(24., (top-bottom)/(2*math.tan(math.radians(lens.getHfov()/2))),
                           (right-left)/(2*math.tan(math.radians(lens.getVfov()/2))))*1.15
            self.base.camera.setPos(center+Vec3(0, 0, altitude))
            self.base.camera.setHpr(90, -90, 0)
        else:
            self.base.camera.setPos(position+offsets[self.camera_mode])
            self.base.camera.lookAt(position+Vec3(0, 0, .35))
        self.light.setPos(self.sun_offset)
        self.light.lookAt(0, 0, 0)
        inverse = self.light.getQuat().conjugate()
        light_position = inverse.xform(position+self.sun_offset)
        lens = self.light.node().getLens()
        size = self.light.node().getShadowBufferSize()
        # 沿投影像素格移动，避免回放中的亚像素投影游动；方向和镜头保持固定。
        for axis, step in ((0, lens.getFilmSize().x/size.x), (2, lens.getFilmSize().y/size.y)):
            light_position[axis] = round(light_position[axis]/step)*step
        self.light.setPos(self.light.getQuat().xform(light_position))

    def trajectory(self, snapshots, baseline_snapshots=None):
        self.path_node.removeNode()
        self.baseline_path_node.removeNode()
        all_snaps = list(snapshots)
        if baseline_snapshots:
            base_line = LineSegs()
            base_line.setColor(.10, .44, .65, .75)
            base_line.setThickness(2)
            for index, snapshot in enumerate(baseline_snapshots):
                x, y, _ = snapshot.player.position
                base_line.drawTo(x, y, .022) if index else base_line.moveTo(x, y, .022)
            self.baseline_path_node = self.root.attachNewNode(base_line.create())
            self.baseline_path_node.setShaderOff()
            self.baseline_path_node.setLightOff()
            self.baseline_path_node.setDepthTest(False)
            self.baseline_path_node.setDepthWrite(False)
            self.baseline_path_node.setBin("fixed", 9)
            all_snaps.extend(baseline_snapshots)
        else:
            self.baseline_path_node = self.root.attachNewNode("baseline-trajectory")

        line = LineSegs()
        line.setColor(.90, .40, .12, 1) if baseline_snapshots else line.setColor(.14, .49, .59, 1)
        line.setThickness(2.2)
        for index, snapshot in enumerate(snapshots):
            x, y, _ = snapshot.player.position
            line.drawTo(x, y, .025) if index else line.moveTo(x, y, .025)
        self.path_node = self.root.attachNewNode(line.create())
        self.path_node.setShaderOff()
        self.path_node.setLightOff()
        self.path_node.setDepthTest(False)
        self.path_node.setDepthWrite(False)
        self.path_node.setBin("fixed", 10)
        self.path_bounds = (min(state.player.position[0] for state in all_snaps)-5,
                            max(state.player.position[0] for state in all_snaps)+5,
                            min(state.player.position[1] for state in all_snaps)-5,
                            max(state.player.position[1] for state in all_snaps)+5)

    def clear_trial(self):
        """初始化前清除上一试验的轨迹和路面标记。"""
        self.path_node.removeNode()
        self.baseline_path_node.removeNode()
        self.reference_node.removeNode()
        self.surface_node.removeNode()
        self.path_node = self.root.attachNewNode("trajectory")
        self.baseline_path_node = self.root.attachNewNode("baseline-trajectory")
        self.reference_node = self.root.attachNewNode("reference-path")
        self.surface_node = self.root.attachNewNode("surface-markings")
        self.path_bounds = None

    def set_trial(self, options, initial):
        """目标路径和对开附着分界与记录使用同一工况坐标。"""
        self.reference_node.removeNode()
        self.surface_node.removeNode()
        line = LineSegs()
        line.setColor(.95, .94, .86, 1)
        line.setThickness(2)
        for index, (x, y) in enumerate(reference_path(options, initial, self.config)):
            line.drawTo(x, y, .018) if index else line.moveTo(x, y, .018)
        self.reference_node = self.root.attachNewNode(line.create())
        self.reference_node.setShaderOff()
        self.reference_node.setLightOff()
        self.reference_node.setDepthTest(False)
        self.reference_node.setDepthWrite(False)
        self.reference_node.setBin("fixed", 5)
        self.surface_node = self.root.attachNewNode("surface-markings")
        if options.maneuver in ("ride_bump","ride_braking"):
            center, half = bump_geometry(options, initial.position, self.config)
            card = CardMaker("left-bump-top")
            card.setFrame(-half[0], half[0], -half[1], half[1])
            top = self.surface_node.attachNewNode(card.generate())
            top.setP(-90)
            top.setPos(center[0], center[1], options.bump_height_m)
            top.setColor(.98, .43, .10, 1)
        if options.maneuver == "split_braking":
            boundary = initial.position[0]
            for name, low, high, color in (("mu-left", boundary-500, boundary, (.43, .48, .47, 1)),
                                          ("mu-right", boundary, boundary+500, (.58, .60, .54, 1))):
                card = CardMaker(name)
                card.setFrame(low, high, -500, 1000)
                side = self.surface_node.attachNewNode(card.generate())
                side.setP(-90)
                side.setZ(-.008)
                side.setColor(*color)
                side.setShaderOff()
                side.setLightOff()
                side.setDepthOffset(1)
        if options.maneuver == "iso_3888_2":
            self._build_iso_3888_2_cones(initial.position)
        elif options.maneuver in ("full_throttle_accel", "coastdown"):
            self._build_straight_markers(initial.position, options.maneuver)

    def _build_iso_3888_2_cones(self, origin):
        """按同源 ISO 3888-2 走廊几何绘制 3D 橙白锥桶与走廊边线。"""
        sections, cones = iso_3888_2_corridor(self.config, origin)
        border = LineSegs()
        border.setColor(.96, .52, .12, 1)
        border.setThickness(2.2)
        for sec_id, left_seg, right_seg in sections:
            if sec_id not in (1, 3, 5):
                continue
            for (x0, y0), (x1, y1) in (left_seg, right_seg):
                border.moveTo(x0, y0, .016)
                border.drawTo(x1, y1, .016)
        border_node = self.surface_node.attachNewNode(border.create())
        border_node.setShaderOff()
        border_node.setLightOff()
        border_node.setDepthOffset(3)

        # 用紧凑十字立牌与底部方座渲染全部橙白锥桶，零外部资产依赖。
        base_card = CardMaker("cone-base")
        base_card.setFrame(-.15, .15, -.15, .15)
        body_card = CardMaker("cone-body")
        body_card.setFrame(-.11, .11, 0., .50)
        stripe_card = CardMaker("cone-stripe")
        stripe_card.setFrame(-.08, .08, .22, .36)
        for cone_id, _sec, _side, cx, cy in cones:
            holder = self.surface_node.attachNewNode(f"cone-{cone_id}")
            holder.setPos(cx, cy, 0.)
            base = holder.attachNewNode(base_card.generate())
            base.setP(-90)
            base.setZ(.008)
            base.setColor(.16, .18, .20, 1)
            for heading in (0., 90.):
                fin = holder.attachNewNode(body_card.generate())
                fin.setH(heading)
                fin.setTwoSided(True)
                fin.setColor(.96, .38, .08, 1)
                band = holder.attachNewNode(stripe_card.generate())
                band.setH(heading)
                band.setTwoSided(True)
                band.setDepthOffset(2)
                band.setColor(.98, .98, .98, 1)
            holder.setShaderOff()
            holder.setLightOff()
        # 走廊入口提示横线
        x0, y0 = origin[0], origin[1]
        gate = LineSegs()
        gate.setColor(.20, .78, .62, 1)
        gate.setThickness(2.5)
        gate.moveTo(x0 - 3.5, y0 + ISO_3888_2_ENTRY_LEAD_M, .02)
        gate.drawTo(x0 + 3.5, y0 + ISO_3888_2_ENTRY_LEAD_M, .02)
        gate_node = self.surface_node.attachNewNode(gate.create())
        gate_node.setShaderOff()
        gate_node.setLightOff()
        gate_node.setDepthOffset(3)

    def _build_straight_markers(self, origin, maneuver):
        """直线加速 / 滑行工况的百米与 400 m 终点横线标尺。"""
        x0, y0 = origin[0], origin[1]
        marks = (100., 200., 300., 400.) if maneuver == "full_throttle_accel" else (50., 100., 200., 400.)
        lines = LineSegs()
        for dist in marks:
            is_finish = maneuver == "full_throttle_accel" and dist == 400.
            lines.setColor((.96, .42, .10, 1) if is_finish else (.75, .78, .76, 1))
            lines.setThickness(3.0 if is_finish else 1.6)
            lines.moveTo(x0 - 4.5, y0 + dist, .018)
            lines.drawTo(x0 + 4.5, y0 + dist, .018)
        node = self.surface_node.attachNewNode(lines.create())
        node.setShaderOff()
        node.setLightOff()
        node.setDepthOffset(3)

    def close(self):
        # 共享窗口继续存在，随实验视图一并释放独立阴影缓冲。
        self.light.node().setShadowCaster(False)
        self.root.removeNode()
