"""车辆动力学试验台最小材质与照明辅助（独立于已移除的旧 Panda3D 游戏环境）。"""

import json
from functools import lru_cache
from pathlib import Path

from panda3d.core import Filename, Shader, Texture

from paths import resource_root


def photographed_surface(name, *, color=False):
    """实拍道路材质；底色用 sRGB，法线/粗糙度保持线性数据。"""
    path = resource_root() / "assets/game/materials" / name
    result = Texture(path.stem)
    if not result.read(Filename.fromOsSpecific(str(path))):
        raise OSError(f"无法读取道路实拍材质：{path}")
    if color:
        result.setFormat(Texture.FSrgb)
    result.setWrapU(Texture.WMRepeat)
    result.setWrapV(Texture.WMRepeat)
    result.setMinfilter(Texture.FTLinearMipmapLinear)
    result.setAnisotropicDegree(8)
    return result


@lru_cache(maxsize=1)
def lab_asphalt_shader():
    """试验台地面沿用米制实拍沥青法线/粗糙度着色器。"""
    from simplepbr._shaderutils import _load_shader_str

    shader_file = resource_root() / "assets/game/shaders/lab-asphalt-material.glsl"
    if not shader_file.is_file():
        raise FileNotFoundError(f"缺少试验台沥青着色器：{shader_file}")
    defines = {"MAX_LIGHTS": 1, "ENABLE_SHADOWS": True, "USE_330": True}
    vertex = _load_shader_str("simplepbr.vert", defines.copy())
    fragment = _load_shader_str("simplepbr.frag", defines.copy())
    detail = Path(shader_file).read_text(encoding="utf-8")
    fragment = fragment.replace("void main() {", detail + "\nvoid main() {")
    fragment = fragment.replace(
        "(texture2D(p3d_TextureBaseColor, v_texcoord) + p3d_TexAlphaOnly)",
        "asphalt_color()",
    )
    fragment = fragment.replace(
        "p3d_Material.roughness * metal_rough.g",
        "asphalt_roughness_value()",
    )
    fragment = fragment.replace(
        "normalize(v_view_tbn * normalmap)",
        "asphalt_normal(v_view_tbn[2], v_view_position)",
    )
    fragment = fragment.replace(
        "normalize(v_world_tbn * normalmap)",
        "asphalt_normal(v_world_tbn[2], v_world_position)",
    )
    return Shader.make(Shader.SLGLSL, vertex, fragment)


@lru_cache(maxsize=2)
def daylight_environment(folder):
    """读取离线过滤晴天环境贴图，供试验台车辆照明与反射使用。"""
    from simplepbr.envmap import EnvMap

    for name in ("daylight.env", "daylight-manifest.json"):
        if not (folder / name).is_file():
            raise FileNotFoundError(f"缺少晴天照明资源：{folder / name}")
    environment = EnvMap.from_file_path(Filename.fromOsSpecific(str(folder / "daylight.env")))
    metadata = json.loads((folder / "daylight-manifest.json").read_text(encoding="utf-8"))
    return environment, metadata
