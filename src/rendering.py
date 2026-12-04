"""渲染管线：分档相机输入、1/4 分辨率泛光、语义 Alpha 湿地 SSR、主体保护径向模糊与电影调色。"""

from types import SimpleNamespace

from panda3d.core import (
    ClockObject,
    FrameBufferProperties,
    GraphicsEngine,
    LVecBase3f,
    PTALVecBase3f,
    SamplerState,
    Shader,
    ShaderInput,
    Texture,
    Vec3,
    Vec4,
)
from simplepbr import Pipeline

_SYNC_TASK = SimpleNamespace(DS_cont=1)

_POST_VERT = """#version 330
uniform mat4 p3d_ModelViewProjectionMatrix;
in vec4 p3d_Vertex;
in vec2 p3d_MultiTexCoord0;
out vec2 v_texcoord;
void main() {
    v_texcoord = p3d_MultiTexCoord0;
    gl_Position = p3d_ModelViewProjectionMatrix * p3d_Vertex;
}
"""

# 1/4 分辨率柔膝高亮提取 + 水平高斯平滑（单遍省带宽）
_BLOOM_PREFILTER_H_FRAG = """#version 330
uniform sampler2D tex;
uniform float exposure;
in vec2 v_texcoord;
out vec4 o_color;

vec3 extract_bright(vec2 uv) {
    vec3 c = texture(tex, clamp(uv, vec2(0.001), vec2(0.999))).rgb;
    if (any(isnan(c)) || any(isinf(c))) return vec3(0.0);
    c = clamp(c * exposure, vec3(0.0), vec3(24.0));
    float br = max(c.r, max(c.g, c.b));
    float threshold = 1.05;
    float knee = 0.55;
    float soft = clamp(br - threshold + knee, 0.0, 2.0 * knee);
    soft = (soft * soft) / (4.0 * knee + 1e-4);
    float contrib = max(soft, br - threshold) / max(br, 1e-4);
    return c * max(contrib, 0.0);
}

void main() {
    vec2 texel = 1.0 / max(vec2(textureSize(tex, 0)), vec2(1.0));
    // 1/4 目标分辨率下按 2.5 倍源纹素步距展开宽范围柔光
    vec2 step_x = vec2(texel.x * 2.5, 0.0);
    vec3 acc = extract_bright(v_texcoord) * 0.28
             + (extract_bright(v_texcoord + step_x) + extract_bright(v_texcoord - step_x)) * 0.22
             + (extract_bright(v_texcoord + step_x * 2.2) + extract_bright(v_texcoord - step_x * 2.2)) * 0.14;
    o_color = vec4(acc, 1.0);
}
"""

# 1/4 分辨率垂直高斯平滑
_BLOOM_V_FRAG = """#version 330
uniform sampler2D tex;
in vec2 v_texcoord;
out vec4 o_color;

void main() {
    vec2 texel = 1.0 / max(vec2(textureSize(tex, 0)), vec2(1.0));
    vec2 step_y = vec2(0.0, texel.y * 1.65);
    vec3 acc = texture(tex, v_texcoord).rgb * 0.28
             + (texture(tex, clamp(v_texcoord + step_y, vec2(0.001), vec2(0.999))).rgb
                + texture(tex, clamp(v_texcoord - step_y, vec2(0.001), vec2(0.999))).rgb) * 0.22
             + (texture(tex, clamp(v_texcoord + step_y * 2.2, vec2(0.001), vec2(0.999))).rgb
                + texture(tex, clamp(v_texcoord - step_y * 2.2, vec2(0.001), vec2(0.999))).rgb) * 0.14;
    o_color = vec4(acc, 1.0);
}
"""

_COMPOSITE_FRAG = """#version 330
uniform sampler2D tex;
uniform sampler2D depth_tex;
uniform sampler2D bloom_tex;
uniform float exposure;
#ifdef USE_SDR_LUT
uniform sampler3D sdr_lut;
uniform float sdr_lut_factor;
#endif
// post_params: x=grade_strength, y=bloom_strength, z=ssr_strength, w=motion_blur_strength
uniform vec4 post_params;
// post_color_params: x=saturation, y=contrast, z=vignette, w=sun_glow_strength
uniform vec4 post_color_params;
uniform vec3 post_shadow_tint;
uniform vec3 post_highlight_tint;
uniform vec3 post_sun_glow_color;
// post_frame: x=speed_norm, y=time, z=near_plane, w=far_plane
uniform vec4 post_frame;
// post_sun_screen: x=sun_u, y=sun_v, z=sun_visibility, w=aspect
uniform vec4 post_sun_screen;

in vec2 v_texcoord;
out vec4 o_color;

float linear_depth(float d, float near_p, float far_p) {
    float z = d * 2.0 - 1.0;
    return (2.0 * near_p * far_p) / max(far_p + near_p - z * (far_p - near_p), 1e-4);
}

float ign_noise(vec2 p) {
    return fract(52.9829189 * fract(dot(p, vec2(0.06711056, 0.00583715))));
}

vec3 hejl_srgb(vec3 x) {
    vec3 c = max(vec3(0.0), x - vec3(0.004));
    return (c * (6.2 * c + 0.5)) / (c * (6.2 * c + 1.7) + 0.06);
}

vec3 aces_linear(vec3 x) {
    const float a = 2.51, b = 0.03, c = 2.43, d = 0.59, e = 0.14;
    return clamp((x * (a * x + b)) / (x * (c * x + d) + e), 0.0, 1.0);
}

void main() {
    vec2 uv = v_texcoord;
    vec4 center_s = texture(tex, uv);
    vec3 col = center_s.rgb;
    if (any(isnan(col)) || any(isinf(col))) col = vec3(0.0);
    col = max(col, vec3(0.0));

    float depth_raw = texture(depth_tex, uv).r;
    float near_p = max(post_frame.z, 0.05);
    float far_p = max(post_frame.w, near_p + 10.0);
    float lin_z = linear_depth(depth_raw, near_p, far_p);
    bool is_sky = (depth_raw >= 0.9994);

    vec2 texel = 1.0 / max(vec2(textureSize(tex, 0)), vec2(1.0));
    float grade_str = clamp(post_params.x, 0.0, 1.0);
    float bloom_str = max(post_params.y, 0.0);
    float ssr_str = clamp(post_params.z, 0.0, 1.0);
    float blur_str = clamp(post_params.w, 0.0, 1.0);
    float speed_norm = clamp(post_frame.x, 0.0, 1.4);
    float t = post_frame.y;

    // 1. 语义 Alpha 湿路水洼平面 SSR（仅在水洼像素 0.618 < a < 0.722 上触发，零全局开销）
    if (ssr_str > 0.01 && center_s.a > 0.618 && center_s.a < 0.722 && lin_z < 85.0) {
        float puddle = clamp((center_s.a - 0.62) / 0.092, 0.0, 1.0);
        float dist_fade = smoothstep(85.0, 10.0, lin_z);
        // 极柔和静水微颤（振幅受控在 0.0005 以内，杜绝斑马状波浪条纹）
        float rip1 = sin(uv.x * 62.0 + uv.y * 41.0 + t * 2.2) * cos(uv.x * 29.0 - uv.y * 53.0 - t * 1.7);
        float rip2 = sin(uv.x * 95.0 - uv.y * 67.0 + t * 2.8);
        vec2 rip_off = vec2(rip1 * 0.00055 + rip2 * 0.00022, rip2 * 0.00020) * smoothstep(52.0, 6.0, lin_z);

        float jitter = ign_noise(gl_FragCoord.xy + fract(t * 0.7) * 53.0);
        vec2 march_uv = uv;
        vec2 prev_uv = uv;
        vec3 ssr_col = vec3(0.0);
        float ssr_hit = 0.0;
        float base_step = 0.0085;
        for (int si = 0; si < 24; ++si) {
            float t_step = base_step * (1.0 + float(si) * 0.10);
            float dir_x = (0.50 - march_uv.x) * 0.045 + rip_off.x * 1.2;
            march_uv += vec2(dir_x * t_step, t_step);
            if (march_uv.y > 0.985 || march_uv.x < 0.004 || march_uv.x > 0.996) break;
            vec2 sample_uv = clamp(march_uv + rip_off * (0.35 + 0.65 * float(si) / 24.0), vec2(0.003), vec2(0.997));
            float sd = texture(depth_tex, sample_uv).r;
            float sz = linear_depth(sd, near_p, far_p);
            vec4 sc = texture(tex, sample_uv);
            bool not_puddle = !(sc.a > 0.615 && sc.a < 0.725);
            bool hit_sky = (sd >= 0.9994);
            bool hit_env = (sz >= lin_z * 0.84 || hit_sky) && (sample_uv.y > uv.y + 0.016 + jitter * 0.004);
            bool hit_near_car = (lin_z < 16.0) && (sz < lin_z * 0.95) && (sz > 1.8)
                                && (abs(sample_uv.x - 0.50) < 0.16) && (sample_uv.y > uv.y + 0.010);
            if (not_puddle && (hit_env || hit_near_car)) {
                vec2 lo = prev_uv, hi = sample_uv;
                for (int bi = 0; bi < 4; ++bi) {
                    vec2 mid = 0.5 * (lo + hi);
                    float md = texture(depth_tex, mid).r;
                    float mz = linear_depth(md, near_p, far_p);
                    float ma = texture(tex, mid).a;
                    bool m_ok = !(ma > 0.615 && ma < 0.725) && (md >= 0.9994 || mz >= lin_z * 0.84
                                || (lin_z < 16.0 && mz < lin_z * 0.95 && mz > 1.8 && abs(mid.x - 0.50) < 0.16));
                    if (m_ok) hi = mid; else lo = mid;
                }
                vec2 huv = clamp(hi + rip_off * 0.4, vec2(0.003), vec2(0.997));
                // 5 点十字湿面光泽滤波（微拉宽横向滤除细竖条）+ 泛光高光拾取，倒影丝滑无锯齿
                vec3 s0 = texture(tex, huv).rgb;
                vec3 s1 = texture(tex, clamp(huv + vec2(texel.x * 3.2, 0.0), vec2(0.003), vec2(0.997))).rgb;
                vec3 s2 = texture(tex, clamp(huv - vec2(texel.x * 3.2, 0.0), vec2(0.003), vec2(0.997))).rgb;
                vec3 s3 = texture(tex, clamp(huv + vec2(0.0, texel.y * 2.8), vec2(0.003), vec2(0.997))).rgb;
                vec3 s4 = texture(tex, clamp(huv - vec2(0.0, texel.y * 2.8), vec2(0.003), vec2(0.997))).rgb;
                ssr_col = s0 * 0.36 + (s1 + s2) * 0.18 + (s3 + s4) * 0.14 + texture(bloom_tex, huv).rgb * (0.18 / max(exposure, 0.1));
                float edge_fade = smoothstep(0.985, 0.80, huv.y)
                                * smoothstep(0.00, 0.06, huv.x) * smoothstep(1.00, 0.94, huv.x)
                                * smoothstep(0.0, 0.09, uv.y);
                ssr_hit = edge_fade * smoothstep(0.68, 0.08, uv.y);
                break;
            }
            prev_uv = sample_uv;
        }
        if (ssr_hit > 0.01) {
            float fresnel_puddle = mix(0.24, 0.72, smoothstep(4.0, 42.0, lin_z)) * puddle * dist_fade * ssr_hit * ssr_str;
            col = mix(col, max(ssr_col, vec3(0.0)) * 0.95, clamp(fresnel_puddle, 0.0, 0.72));
        }
    }

    // 2. 主体保护的边缘径向速度模糊 + 极轻外围色散（保持 3.2m 追车主体绝对锐利）
    vec2 center_pt = vec2(0.50, 0.47);
    vec2 delta = uv - center_pt;
    float rad = length(delta);
    // 玩家车辆位于屏幕下方中央椭圆 (0.50, 0.32)，结合深度双保险保护车体与近车尾
    float car_ellipse = length((uv - vec2(0.50, 0.31)) * vec2(1.28, 1.55));
    bool near_hero_pixel = (lin_z < 8.8) && (car_ellipse < 0.34);
    float car_protect = near_hero_pixel ? 0.0 : smoothstep(0.22, 0.38, car_ellipse);
    float edge_mask = smoothstep(0.24, 0.74, rad) * car_protect * (is_sky ? 0.16 : 1.0);
    float blur_amt = edge_mask * speed_norm * 0.0165 * blur_str;
    if (blur_amt > 0.0006 && speed_norm > 0.04) {
        vec2 step_dir = delta * blur_amt;
        vec3 acc = col * 0.34;
        float w_tot = 0.34;
        for (int ti = 1; ti <= 8; ++ti) {
            float f = float(ti) / 8.0;
            vec2 suv = clamp(uv - step_dir * f, vec2(0.002), vec2(0.998));
            float sz = linear_depth(texture(depth_tex, suv).r, near_p, far_p);
            float s_car = length((suv - vec2(0.50, 0.31)) * vec2(1.28, 1.55));
            if (sz < 8.8 && s_car < 0.34) continue;
            float dw = smoothstep(0.48, 0.08, abs(sz - lin_z) / max(lin_z, 1.5));
            float w = (1.0 - f * 0.65) * 0.14 * dw;
            acc += max(texture(tex, suv).rgb, vec3(0.0)) * w;
            w_tot += w;
        }
        col = acc / max(w_tot, 0.01);
    }

    float ca_amt = smoothstep(0.42, 0.96, rad) * speed_norm * 0.0018 * blur_str * car_protect;
    if (ca_amt > 0.00025) {
        vec2 ca_dir = normalize(delta + vec2(1e-5)) * ca_amt;
        col.r = mix(col.r, max(texture(tex, clamp(uv + ca_dir, vec2(0.002), vec2(0.998))).r, 0.0), 0.36);
        col.b = mix(col.b, max(texture(tex, clamp(uv - ca_dir, vec2(0.002), vec2(0.998))).b, 0.0), 0.36);
    }

    // 3. 轻量 12 步 IGN 抖动丁达尔太阳光雾（逆光/斜阳时将树冠缝隙、天空与海面粘合）
    float sun_glow_str = max(post_color_params.w, 0.0);
    float sun_vis = clamp(post_sun_screen.z, 0.0, 1.0);
    if (sun_glow_str > 0.005 && sun_vis > 0.01) {
        vec2 sun_uv = post_sun_screen.xy;
        vec2 ray_delta = (sun_uv - uv) * (1.0 / 12.0) * 0.72;
        vec2 ray_uv = uv + ray_delta * ign_noise(gl_FragCoord.xy);
        float ray_acc = 0.0;
        float decay = 1.0;
        for (int rs = 0; rs < 12; ++rs) {
            ray_uv += ray_delta;
            vec2 cuv = clamp(ray_uv, vec2(0.002), vec2(0.998));
            float sd = texture(depth_tex, cuv).r;
            float sky_open = smoothstep(0.992, 0.9992, sd);
            vec3 sc = max(texture(tex, cuv).rgb, vec3(0.0));
            float lum_s = dot(sc, vec3(0.25, 0.55, 0.20));
            ray_acc += smoothstep(0.22, 1.10, lum_s) * sky_open * decay;
            decay *= 0.92;
        }
        ray_acc /= 12.0;
        float aspect = max(post_sun_screen.w, 0.5);
        float dist_sun = length((uv - sun_uv) * vec2(aspect, 1.0));
        float falloff = smoothstep(1.35, 0.02, dist_sun) * smoothstep(0.08, 0.55, uv.y);
        float depth_scat = mix(0.14, 1.0, smoothstep(12.0, 65.0, lin_z));
        col += post_sun_glow_color * ray_acc * falloff * depth_scat * sun_glow_str * sun_vis * 0.85;
    }

    // 4. 叠加曝光后 1/4 分辨率柔和泛光
    vec3 hdr = col * exposure;
    if (bloom_str > 0.001) {
        hdr += max(texture(bloom_tex, uv).rgb, vec3(0.0)) * bloom_str;
    }

    // 5. 色调映射与电影色温分离调色（grade_str=0 时严格保持原 simplepbr Hejl 曲线）
    vec3 sdr;
    if (grade_str <= 0.001) {
        sdr = hejl_srgb(hdr);
    } else {
        vec3 hejl = hejl_srgb(hdr);
        // 0.88 曝光对齐中灰亮度，保留高光细节与色彩饱和，转至 sRGB 空间
        vec3 aces = pow(aces_linear(hdr * 0.88 + vec3(0.0015)), vec3(1.0 / 2.2));
        sdr = mix(hejl, aces, grade_str);

        float contrast = clamp(post_color_params.y, 0.0, 0.5);
        float sat = max(post_color_params.x, 0.0);
        float lum = dot(sdr, vec3(0.2126, 0.7152, 0.0722));
        vec3 graded = mix(sdr, sdr * sdr * (3.0 - 2.0 * sdr), contrast);
        graded *= mix(post_shadow_tint, post_highlight_tint, smoothstep(0.12, 0.78, lum));
        float lum_g = dot(graded, vec3(0.2126, 0.7152, 0.0722));
        graded = mix(vec3(lum_g), graded, sat);
        sdr = mix(sdr, clamp(graded, 0.0, 1.0), grade_str);

        float vig_str = clamp(post_color_params.z, 0.0, 0.5);
        if (vig_str > 0.001) {
            float vig = 1.0 - pow(clamp(rad * 1.15, 0.0, 1.0), 2.4) * vig_str;
            sdr *= vig;
        }
        // 细微蓝噪声抖动消除天空色带
        float dither = (ign_noise(gl_FragCoord.xy + fract(t) * 37.0) - 0.5) / 255.0;
        sdr = clamp(sdr + vec3(dither), 0.0, 1.0);
    }

#ifdef USE_SDR_LUT
    vec3 lut_size = vec3(textureSize(sdr_lut, 0));
    vec3 lut_uvw = (sdr.rgb * (lut_size - 1.0) + 0.5) / lut_size;
    vec3 lut_color = texture(sdr_lut, lut_uvw).rgb;
    sdr = mix(sdr, lut_color, sdr_lut_factor);
#endif
    o_color = vec4(sdr, 1.0);
}
"""


def _default_post_state() -> dict:
    """默认中性后处理状态（实验台、菜单与车库保持干净无干扰）。"""
    return {
        "grade_strength": 0.0,
        "bloom_strength": 0.0,
        "ssr_strength": 0.0,
        "motion_blur": 0.0,
        "saturation": 1.0,
        "contrast": 0.0,
        "vignette": 0.0,
        "sun_glow_strength": 0.0,
        "shadow_tint": (1.0, 1.0, 1.0),
        "highlight_tint": (1.0, 1.0, 1.0),
        "sun_glow_color": (1.0, 0.92, 0.76),
        "speed_norm": 0.0,
        "time": 0.0,
        "near_far": (0.35, 1800.0),
        "sun_screen": (0.5, 0.72),
        "sun_visibility": 0.0,
        "aspect": 16.0 / 9.0,
    }


class ScenePipeline(Pipeline):
    def __init__(self, **kwargs):
        self._post_state = _default_post_state()
        self._bloom_h_quad = None
        self._bloom_v_quad = None
        super().__init__(**kwargs)
        # 每个在途帧持有独立存储；Draw 完成前不覆盖它正在读取的位置。
        count = GraphicsEngine.getGlobalPtr().getThreadingModel().getDrawStage() + 1
        self._camera_positions = tuple(PTALVecBase3f.emptyArray(1) for _ in range(count))
        self._camera_inputs = tuple(ShaderInput("camera_world_position", value) for value in self._camera_positions)

    def _setup_tonemapping(self) -> None:
        if self._shader_ready:
            self._filtermgr.cleanup()
            for caster in self.get_all_casters():
                sbuff_size = caster.get_shadow_buffer_size()
                caster.set_shadow_buffer_size((0, 0))
                caster.set_shadow_buffer_size(sbuff_size)

        fbprops = FrameBufferProperties()
        fbprops.float_color = True
        fbprops.srgb_color = False
        fbprops.set_rgba_bits(16, 16, 16, 16)
        fbprops.set_depth_bits(24)
        fbprops.set_multisamples(self.msaa_samples)

        scene_tex = Texture("scene-hdr-color")
        scene_tex.set_format(Texture.F_rgba16)
        scene_tex.set_component_type(Texture.T_float)
        scene_tex.set_wrap_u(SamplerState.WM_clamp)
        scene_tex.set_wrap_v(SamplerState.WM_clamp)
        scene_tex.set_minfilter(SamplerState.FT_linear)
        scene_tex.set_magfilter(SamplerState.FT_linear)

        depth_tex = Texture("scene-depth")
        depth_tex.set_wrap_u(SamplerState.WM_clamp)
        depth_tex.set_wrap_v(SamplerState.WM_clamp)
        depth_tex.set_minfilter(SamplerState.FT_nearest)
        depth_tex.set_magfilter(SamplerState.FT_nearest)

        postquad = self._filtermgr.render_scene_into(colortex=scene_tex, depthtex=depth_tex, fbprops=fbprops)
        if postquad is None:
            raise RuntimeError("Failed to setup FilterManager")

        # 2 遍 1/4 分辨率泛光缓冲（极低带宽开销）
        bloom_a = Texture("scene-bloom-h")
        bloom_a.set_format(Texture.F_rgba16)
        bloom_a.set_component_type(Texture.T_float)
        bloom_a.set_wrap_u(SamplerState.WM_clamp)
        bloom_a.set_wrap_v(SamplerState.WM_clamp)
        bloom_a.set_minfilter(SamplerState.FT_linear)
        bloom_a.set_magfilter(SamplerState.FT_linear)

        bloom_b = Texture("scene-bloom-v")
        bloom_b.set_format(Texture.F_rgba16)
        bloom_b.set_component_type(Texture.T_float)
        bloom_b.set_wrap_u(SamplerState.WM_clamp)
        bloom_b.set_wrap_v(SamplerState.WM_clamp)
        bloom_b.set_minfilter(SamplerState.FT_linear)
        bloom_b.set_magfilter(SamplerState.FT_linear)

        bloom_h_quad = self._filtermgr.render_quad_into(colortex=bloom_a, div=4, align=1)
        bloom_v_quad = self._filtermgr.render_quad_into(colortex=bloom_b, div=4, align=1)
        if bloom_h_quad is None or bloom_v_quad is None:
            raise RuntimeError("Failed to setup Bloom FilterManager quads")

        bloom_h_quad.set_shader(Shader.make(Shader.SLGLSL, _POST_VERT, _BLOOM_PREFILTER_H_FRAG))
        bloom_h_quad.set_shader_input("tex", scene_tex)
        bloom_h_quad.set_shader_input("exposure", 2**self.exposure)

        bloom_v_quad.set_shader(Shader.make(Shader.SLGLSL, _POST_VERT, _BLOOM_V_FRAG))
        bloom_v_quad.set_shader_input("tex", bloom_a)

        frag = _COMPOSITE_FRAG
        if self.sdr_lut:
            frag = frag.replace("#version 330\n", "#version 330\n#define USE_SDR_LUT 1\n", 1)
        postquad.set_shader(Shader.make(Shader.SLGLSL, _POST_VERT, frag))
        postquad.set_shader_input("tex", scene_tex)
        postquad.set_shader_input("depth_tex", depth_tex)
        postquad.set_shader_input("bloom_tex", bloom_b)
        postquad.set_shader_input("exposure", 2**self.exposure)
        if self.sdr_lut:
            postquad.set_shader_input("sdr_lut", self.sdr_lut)
            postquad.set_shader_input("sdr_lut_factor", self.sdr_lut_factor)

        self._bloom_h_quad = bloom_h_quad
        self._bloom_v_quad = bloom_v_quad
        self._post_process_quad = postquad
        self._guard_filtermgr_resize()
        self._apply_post_uniforms()

    def _guard_filtermgr_resize(self) -> None:
        """忽略同尺寸 window-event（如 closeIme/失焦/移动），避免无意义重建 FBO 引起视窗闪烁。"""
        fm = self._filtermgr

        def _resize_if_changed() -> None:
            for index, buf in enumerate(fm.buffers):
                mul, div, align = fm.sizes[index]
                xsize, ysize = fm.getScaledSize(mul, div, align)
                if buf.getXSize() != xsize or buf.getYSize() != ysize:
                    buf.setSize(xsize, ysize)

        fm.resizeBuffers = _resize_if_changed

    def __setattr__(self, name, value) -> None:
        super().__setattr__(name, value)
        if name == "exposure" and getattr(self, "_shader_ready", False):
            bloom_h = getattr(self, "_bloom_h_quad", None)
            if bloom_h is not None and not bloom_h.is_empty():
                bloom_h.set_shader_input("exposure", 2**self.exposure)

    def _apply_post_uniforms(self) -> None:
        quad = getattr(self, "_post_process_quad", None)
        if quad is None or quad.is_empty():
            return
        st = self._post_state
        quad.set_shader_input(
            "post_params",
            Vec4(st["grade_strength"], st["bloom_strength"], st["ssr_strength"], st["motion_blur"]),
        )
        quad.set_shader_input(
            "post_color_params",
            Vec4(st["saturation"], st["contrast"], st["vignette"], st["sun_glow_strength"]),
        )
        quad.set_shader_input("post_shadow_tint", Vec3(*st["shadow_tint"]))
        quad.set_shader_input("post_highlight_tint", Vec3(*st["highlight_tint"]))
        quad.set_shader_input("post_sun_glow_color", Vec3(*st["sun_glow_color"]))
        near_p, far_p = st["near_far"]
        quad.set_shader_input("post_frame", Vec4(st["speed_norm"], st["time"], near_p, far_p))
        su, sv = st["sun_screen"]
        quad.set_shader_input("post_sun_screen", Vec4(su, sv, st["sun_visibility"], st["aspect"]))

    def configure_post_fx(
        self,
        *,
        grade_strength: float = 1.0,
        bloom_strength: float = 0.24,
        ssr_strength: float = 0.82,
        motion_blur: float = 0.85,
        saturation: float = 1.12,
        contrast: float = 0.16,
        vignette: float = 0.18,
        shadow_tint: tuple[float, float, float] = (0.93, 0.98, 1.05),
        highlight_tint: tuple[float, float, float] = (1.07, 1.03, 0.96),
        sun_glow_strength: float = 0.28,
        sun_glow_color: tuple[float, float, float] = (1.10, 0.96, 0.78),
    ) -> None:
        """按当前赛道主题配置电影调色、泛光、湿路 SSR 与动态速度效果。"""
        st = self._post_state
        st["grade_strength"] = float(grade_strength)
        st["bloom_strength"] = float(bloom_strength)
        st["ssr_strength"] = float(ssr_strength)
        st["motion_blur"] = float(motion_blur)
        st["saturation"] = float(saturation)
        st["contrast"] = float(contrast)
        st["vignette"] = float(vignette)
        st["shadow_tint"] = tuple(float(c) for c in shadow_tint)
        st["highlight_tint"] = tuple(float(c) for c in highlight_tint)
        st["sun_glow_strength"] = float(sun_glow_strength)
        st["sun_glow_color"] = tuple(float(c) for c in sun_glow_color)
        self._apply_post_uniforms()

    def update_post_frame(
        self,
        *,
        speed_norm: float = 0.0,
        time: float = 0.0,
        sun_screen: tuple[float, float] = (0.5, 0.72),
        sun_visibility: float = 0.0,
        near_far: tuple[float, float] = (0.35, 1800.0),
        aspect: float = 16.0 / 9.0,
    ) -> None:
        """逐帧更新速度模糊、太阳屏幕投影与水洼涟漪时间（只写单张全屏四边，不触发场景状态失效）。"""
        st = self._post_state
        st["speed_norm"] = float(speed_norm)
        st["time"] = float(time)
        st["sun_screen"] = (float(sun_screen[0]), float(sun_screen[1]))
        st["sun_visibility"] = float(sun_visibility)
        st["near_far"] = (float(near_far[0]), float(near_far[1]))
        st["aspect"] = float(aspect)
        quad = getattr(self, "_post_process_quad", None)
        if quad is None or quad.is_empty():
            return
        quad.set_shader_input("post_frame", Vec4(st["speed_norm"], st["time"], st["near_far"][0], st["near_far"][1]))
        quad.set_shader_input(
            "post_sun_screen",
            Vec4(st["sun_screen"][0], st["sun_screen"][1], st["sun_visibility"], st["aspect"]),
        )

    def reset_post_fx(self) -> None:
        """退出驾驶场景时恢复中性后处理，保障菜单、车库与专家试验台洁净无污染。"""
        self._post_state = _default_post_state()
        self._apply_post_uniforms()

    def sync_frame(self):
        """在主循环外部主动出帧前刷新相机与光照输入，避免着色器缺少 uniform。"""
        self._update(_SYNC_TASK)

    def _update(self, task):
        result = super()._update(task)
        index = ClockObject.getGlobalClock().getFrameCount() % len(self._camera_positions)
        pos = self.camera_node.getPos(self.render_node)
        # 双精度运行库返回 LPoint3d；着色器输入为单精度 vec3，显式转换以兼容全精度 SDK。
        self._camera_positions[index][0] = LVecBase3f(pos.x, pos.y, pos.z)
        # 仍保留原库的灯光/背景更新，只替换本帧相机输入的存储身份。
        self.render_node.setShaderInput(self._camera_inputs[index])
        return result
