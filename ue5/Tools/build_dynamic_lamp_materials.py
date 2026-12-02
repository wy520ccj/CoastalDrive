"""生成车辆灯片与原车尾灯罩的运行时调光材质。"""
import unreal as ue

FOLDER = "/Game/CoastSprint/Vehicles/Materials"
ASSETS = ue.get_editor_subsystem(ue.EditorAssetSubsystem)
EDIT = ue.MaterialEditingLibrary


def make(name, patch):
    path = f"{FOLDER}/{name}"
    mat = ASSETS.load_asset(path) if ASSETS.does_asset_exist(path) else (
        ue.AssetToolsHelpers.get_asset_tools().create_asset(name, FOLDER, ue.Material, ue.MaterialFactoryNew())
    )
    EDIT.delete_all_material_expressions(mat)
    mat.set_editor_property("two_sided", patch)
    mat.set_editor_property("blend_mode", ue.BlendMode.BLEND_MASKED if patch else ue.BlendMode.BLEND_OPAQUE)
    mat.set_editor_property("shading_model", ue.MaterialShadingModel.MSM_UNLIT if patch else ue.MaterialShadingModel.MSM_DEFAULT_LIT)

    def node(kind, x, y):
        return EDIT.create_material_expression(mat, kind, x, y)

    def vector(name, value, y):
        expr = node(ue.MaterialExpressionVectorParameter, -580, y)
        expr.set_editor_property("parameter_name", name)
        expr.set_editor_property("default_value", ue.LinearColor(*value))
        return expr

    def scalar(name, value, y):
        expr = node(ue.MaterialExpressionScalarParameter, -580, y)
        expr.set_editor_property("parameter_name", name)
        expr.set_editor_property("default_value", value)
        return expr

    color = vector("LampColor", (1.0, 0.035, 0.011, 1.0), -140)
    gain = scalar("LampGain", 0.0, 20)
    emission = node(ue.MaterialExpressionMultiply, -260, -70)
    EDIT.connect_material_expressions(color, "RGB", emission, "A")
    EDIT.connect_material_expressions(gain, "", emission, "B")
    # 让灯罩亮度适配赛道曝光，实际路面光照仍由物理单位的组件产生。
    exposure = node(ue.MaterialExpressionEyeAdaptationInverse, -50, -70)
    if not EDIT.connect_material_expressions(emission, "", exposure, "LightValueInput"):
        raise RuntimeError(f"无法连接 {name} 的曝光补偿节点")
    EDIT.connect_material_property(exposure, "", ue.MaterialProperty.MP_EMISSIVE_COLOR)

    if patch:
        uv = node(ue.MaterialExpressionTextureCoordinate, -580, 190)
        mask = node(ue.MaterialExpressionCustom, -260, 190)
        mask.set_editor_property("output_type", ue.CustomMaterialOutputType.CMOT_FLOAT1)
        uv_input = ue.CustomInput()
        uv_input.set_editor_property("input_name", "UV")
        mask.set_editor_property("inputs", [uv_input])
        mask.set_editor_property("code", """
            float2 q = abs(UV - 0.5) - float2(0.43, 0.25);
            return 1 - step(1, length(max(q, 0) / float2(0.07, 0.25)));
        """)
        EDIT.connect_material_expressions(uv, "", mask, "UV")
        EDIT.connect_material_property(mask, "", ue.MaterialProperty.MP_OPACITY_MASK)
    else:
        tint = vector("LensTint", (0.19, 0.009, 0.006, 1.0), 180)
        EDIT.connect_material_property(tint, "RGB", ue.MaterialProperty.MP_BASE_COLOR)
        roughness = node(ue.MaterialExpressionConstant, -270, 330)
        roughness.set_editor_property("r", 0.17)
        EDIT.connect_material_property(roughness, "", ue.MaterialProperty.MP_ROUGHNESS)

    EDIT.recompile_material(mat)
    if not ASSETS.save_loaded_asset(mat, only_if_is_dirty=False):
        raise RuntimeError(f"材质保存失败 {path}")
    ue.log(f"COASTAL_LAMP_MATERIAL {path}")


make("M_Veh_DynLamp", True)
make("M_Veh_DynLens", False)

