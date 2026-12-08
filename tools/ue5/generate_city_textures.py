"""生成繁华都会立交（MetroInterchange）与云岭盘山（MountainTouge）专用 2K 写实 PBR 贴图集。

输出至 `ue5/Content/Maps/FlagshipShared/SourceTextures/`，包含：
1. `T_Metro_GlassFacade_{D,N,R,E}.png` (2048x2048)：现代玻璃幕墙写字楼（铝框、层间暗玻、百叶窗与室内纵深灯光）
2. `T_Metro_StoneFacade_{D,N,R,E}.png` (2048x2048)：东京银座风格预制石材与内凹青铜窗格建筑（窗框阴影 AO 与凹凸法线）
3. `T_Metro_RetailPodium_{D,N,R,E}.png` (2048x1024)：临街双层商业裙楼橱窗、钢框柱廊与暖光展厅
4. `T_Metro_GantrySign_{D,E}.png` (2048x1024)：首都高 C1 风格高清中英双语绿色反光高速龙门指路牌
5. `T_Metro_BillboardAtlas_{D,E}.png` (2048x2048)：4x4 共 16 款精心排版的东亚都会高清商业灯箱/LED 招牌图集
6. `T_Metro_TunnelWall_{D,N,R,E}.png` (2048x1024)：日本高速隧道经典洁白瓷砖下墙 + 灰暗吸音上墙 + 绿色安全出口标志
7. `T_Metro_Sidewalk_{D,N,R}.png` (1024x1024)：花岗岩人行道砖格 + 路缘黄色盲道条 + 雨水箅子
8. `T_Touge_WarningSign_{D,E}.png` (1024x512)：云岭盘山高清黄黑反光导向与急弯/明洞警示标牌
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont

REPO_ROOT = Path(__file__).resolve().parents[2]
OUT_DIR = REPO_ROOT / "ue5" / "Content" / "Maps" / "FlagshipShared" / "SourceTextures"


def _load_font(size: int, *, bold: bool = True) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates = (
        [
            r"C:\Windows\Fonts\msyhbd.ttc",
            r"C:\Windows\Fonts\simhei.ttf",
            r"C:\Windows\Fonts\msyh.ttc",
            r"C:\Windows\Fonts\segoeuib.ttf",
        ]
        if bold
        else [
            r"C:\Windows\Fonts\msyh.ttc",
            r"C:\Windows\Fonts\segoeui.ttf",
            r"C:\Windows\Fonts\arial.ttf",
        ]
    )
    for fp in candidates:
        p = Path(fp)
        if p.is_file():
            try:
                return ImageFont.truetype(str(p), size=size)
            except OSError:
                continue
    return ImageFont.load_default()


def _height_to_normal(height: np.ndarray, strength: float = 3.2) -> Image.Image:
    """将 2D 浮点高度场（0..1）转换为 UE5 切线空间法线贴图（DirectX -Y 约定）。"""
    h = height.astype(np.float32)
    dx = (np.roll(h, -1, axis=1) - np.roll(h, 1, axis=1)) * 0.5 * strength
    dy = (np.roll(h, -1, axis=0) - np.roll(h, 1, axis=0)) * 0.5 * strength
    nx = -dx
    ny = dy  # DirectX / UE5 绿通道朝下
    nz = np.ones_like(h)
    inv_len = 1.0 / np.sqrt(nx * nx + ny * ny + nz * nz + 1e-8)
    rgb = np.stack(
        [
            np.clip((nx * inv_len * 0.5 + 0.5) * 255.0, 0, 255),
            np.clip((ny * inv_len * 0.5 + 0.5) * 255.0, 0, 255),
            np.clip((nz * inv_len * 0.5 + 0.5) * 255.0, 0, 255),
        ],
        axis=-1,
    ).astype(np.uint8)
    return Image.fromarray(rgb, mode="RGB")


def _add_micro_noise(arr: np.ndarray, rng: np.random.Generator, amp: float) -> np.ndarray:
    noise = rng.normal(0.0, amp, size=arr.shape[:2]).astype(np.float32)
    if arr.ndim == 3:
        return np.clip(arr.astype(np.float32) + noise[..., None], 0.0, 255.0).astype(np.uint8)
    return np.clip(arr.astype(np.float32) + noise, 0.0, 255.0).astype(np.uint8)


def generate_glass_facade() -> None:
    """2048x2048 现代东京玻璃幕墙写字楼（8 列 × 8 层无缝平铺，带内凹窗框、室内办公层与百叶明暗）。"""
    w, h = 2048, 2048
    rng = np.random.default_rng(101)
    diff = np.zeros((h, w, 3), dtype=np.float32)
    emiss = np.zeros((h, w, 3), dtype=np.float32)
    rough = np.full((h, w), 0.42, dtype=np.float32)
    elev = np.full((h, w), 0.85, dtype=np.float32)

    # 底色：阳极氧化深钛灰铝型材框架
    diff[:, :] = (46, 52, 60)

    cols, rows = 8, 8
    cw, ch = w // cols, h // rows

    for r in range(rows):
        y0, y1 = r * ch, (r + 1) * ch
        # 层间暗色钢化玻璃裙板（spandrel，每层底部 26% 高度）
        sp_h = int(ch * 0.27)
        diff[y0 : y0 + sp_h, :] = (28, 36, 48)
        rough[y0 : y0 + sp_h, :] = 0.24
        elev[y0 : y0 + sp_h, :] = 0.72
        # 水平挑檐金属装饰线
        diff[y0 + sp_h - 6 : y0 + sp_h + 6, :] = (72, 80, 90)
        rough[y0 + sp_h - 6 : y0 + sp_h + 6, :] = 0.32
        elev[y0 + sp_h - 6 : y0 + sp_h + 6, :] = 1.0

        # 整层亮灯趋势（模拟同一公司占据连续几格办公室）
        floor_busy = rng.uniform(0.30, 0.80)
        for c in range(cols):
            x0, x1 = c * cw, (c + 1) * cw
            # 竖向立柱铝框（宽 18 px）
            mull = 14
            wx0, wx1 = x0 + mull, x1 - mull
            wy0, wy1 = y0 + sp_h + 10, y1 - 10
            elev[wy0:wy1, wx0:wx1] = 0.22  # 玻璃内凹
            rough[wy0:wy1, wx0:wx1] = 0.08  # 高光镜面幕墙玻璃

            # 玻璃底色（冷灰蓝微变化）
            tint_shift = rng.uniform(-4.0, 6.0)
            glass_col = np.array([22 + tint_shift, 34 + tint_shift * 1.1, 52 + tint_shift * 1.3], dtype=np.float32)
            # 模拟窗内顶部微阴影与微弱室内桌面/隔断层次
            yy = np.linspace(0.0, 1.0, wy1 - wy0, dtype=np.float32)[:, None]
            xx = np.linspace(0.0, 1.0, wx1 - wx0, dtype=np.float32)[None, :]
            interior_grad = 0.78 + 0.34 * (1.0 - yy)
            diff[wy0:wy1, wx0:wx1] = np.clip(glass_col[None, None, :] * interior_grad[..., None], 0, 255)

            # 百叶窗（约 35% 窗户半降百叶）
            blind_frac = rng.uniform(0.18, 0.52) if rng.random() < 0.38 else 0.0
            blind_y = wy0 + int((wy1 - wy0) * blind_frac)
            if blind_frac > 0.05:
                slats = 0.85 + 0.15 * np.sin(np.arange(blind_y - wy0, dtype=np.float32) * 1.1)[:, None]
                diff[wy0:blind_y, wx0:wx1] = np.clip(diff[wy0:blind_y, wx0:wx1] * 0.75 + 26.0 * slats[..., None], 0, 255)

            # 夜间办公室内灯光（非均质：天花板冷/暖灯带 + 向下渐暗 + 隔断剪影 + 百叶遮挡）
            if rng.random() < floor_busy:
                mode = rng.random()
                if mode < 0.45:
                    lamp_col = np.array([255, 206, 138], dtype=np.float32)  # 暖白办公/酒店
                elif mode < 0.80:
                    lamp_col = np.array([235, 240, 245], dtype=np.float32)  # 中性写字楼日光灯
                else:
                    lamp_col = np.array([170, 218, 255], dtype=np.float32)  # 冷蓝科技公司

                lum = rng.uniform(0.45, 1.0)
                # 天花板高亮灯带 + 室内地板与办公桌剪影压暗
                ceil_band = np.exp(-((yy - 0.16) / 0.18) ** 2) * 0.55 + 0.45 * (1.0 - 0.48 * yy)
                desk_silhouette = 1.0 - 0.52 * np.clip((yy - 0.72) / 0.12, 0.0, 1.0)
                # 偶尔加一道室内竖向立柱/书架剪影
                if rng.random() < 0.4:
                    p_pos = rng.uniform(0.25, 0.75)
                    pillar = 1.0 - 0.55 * ((np.abs(xx - p_pos) < 0.06).astype(np.float32))
                else:
                    pillar = 1.0
                win_e = lamp_col[None, None, :] * (ceil_band * desk_silhouette * pillar * lum)[..., None]
                if blind_frac > 0.05:
                    slat_e = 0.24 + 0.12 * np.sin(np.arange(blind_y - wy0, dtype=np.float32) * 1.1)[:, None, None]
                    win_e[: blind_y - wy0] *= slat_e
                emiss[wy0:wy1, wx0:wx1] = np.clip(win_e, 0, 255)
                # 白天玻璃里也隐约透出一点室内顶灯质感
                diff[wy0:wy1, wx0:wx1] = np.clip(diff[wy0:wy1, wx0:wx1] + win_e * 0.08, 0, 255)

            # 细横档（将大窗分成上下两扇）
            mid_y = wy0 + int((wy1 - wy0) * 0.68)
            diff[mid_y - 3 : mid_y + 3, wx0:wx1] = (54, 62, 72)
            emiss[mid_y - 3 : mid_y + 3, wx0:wx1] *= 0.15
            rough[mid_y - 3 : mid_y + 3, wx0:wx1] = 0.36
            elev[mid_y - 3 : mid_y + 3, wx0:wx1] = 0.72

    diff_u8 = _add_micro_noise(diff, rng, 2.2)
    Image.fromarray(diff_u8, "RGB").save(OUT_DIR / "T_Metro_GlassFacade_D.png", optimize=True)
    _height_to_normal(elev, strength=4.2).save(OUT_DIR / "T_Metro_GlassFacade_N.png", optimize=True)
    Image.fromarray(np.clip(rough * 255.0, 0, 255).astype(np.uint8), "L").save(OUT_DIR / "T_Metro_GlassFacade_R.png", optimize=True)
    Image.fromarray(np.clip(emiss, 0, 255).astype(np.uint8), "RGB").save(OUT_DIR / "T_Metro_GlassFacade_E.png", optimize=True)


def generate_stone_facade() -> None:
    """2048x2048 银座/新宿风格预制石材与内凹青铜窗格建筑（带石材板块接缝、窗沿 AO 与温暖室内光）。"""
    w, h = 2048, 2048
    rng = np.random.default_rng(202)
    diff = np.zeros((h, w, 3), dtype=np.float32)
    emiss = np.zeros((h, w, 3), dtype=np.float32)
    rough = np.full((h, w), 0.72, dtype=np.float32)
    elev = np.full((h, w), 0.88, dtype=np.float32)

    # 暖米灰/高级灰石材挂板底色（带板块微色差与拼接灰缝）
    panel_w, panel_h = 128, 64
    for py in range(0, h, panel_h):
        for px in range(0, w, panel_w):
            v = rng.uniform(-7.0, 7.0)
            diff[py : py + panel_h, px : px + panel_w] = (118 + v, 114 + v, 108 + v)
            rough[py : py + panel_h, px : px + panel_w] = rng.uniform(0.66, 0.78)
        # 水平拼缝
        diff[py : py + 3, :] *= 0.74
        elev[py : py + 3, :] = 0.65
    for px in range(0, w, panel_w):
        diff[:, px : px + 3] *= 0.78
        elev[:, px : px + 3] = 0.68

    cols, rows = 6, 8
    cw, ch = w // cols, h // rows
    for r in range(rows):
        y0, y1 = r * ch, (r + 1) * ch
        # 每层石材腰线
        diff[y0 : y0 + 18, :] = (92, 90, 86)
        elev[y0 : y0 + 18, :] = 1.0
        for c in range(cols):
            x0, x1 = c * cw, (c + 1) * cw
            wx0, wx1 = x0 + 36, x1 - 36
            wy0, wy1 = y0 + 44, y1 - 32
            # 深窗框投影 AO + 青铜金属框
            diff[wy0 - 8 : wy1 + 8, wx0 - 8 : wx1 + 8] *= 0.45
            diff[wy0 - 4 : wy1 + 4, wx0 - 4 : wx1 + 4] = (38, 36, 34)
            elev[wy0 - 4 : wy1 + 4, wx0 - 4 : wx1 + 4] = 0.55
            elev[wy0:wy1, wx0:wx1] = 0.14
            rough[wy0:wy1, wx0:wx1] = 0.10
            # 石材凸出窗台板
            diff[wy1 + 4 : wy1 + 14, wx0 - 12 : wx1 + 12] = (132, 128, 122)
            elev[wy1 + 4 : wy1 + 14, wx0 - 12 : wx1 + 12] = 1.0

            # 玻璃与室内窗帘/暖光
            diff[wy0:wy1, wx0:wx1] = (24, 30, 38)
            if rng.random() < 0.52:
                yy = np.linspace(0.0, 1.0, wy1 - wy0, dtype=np.float32)[:, None]
                xx = np.linspace(0.0, 1.0, wx1 - wx0, dtype=np.float32)[None, :]
                curtain = 0.55 + 0.45 * np.clip(1.0 - np.abs(xx - 0.5) * 1.4, 0.0, 1.0)
                vert_g = 0.65 + 0.35 * (1.0 - yy * 0.65)
                col_e = np.array([255, 198, 124], dtype=np.float32) if rng.random() < 0.72 else np.array([232, 236, 240], dtype=np.float32)
                lum = rng.uniform(0.38, 0.92)
                emiss[wy0:wy1, wx0:wx1] = np.clip(col_e[None, None, :] * (curtain * vert_g * lum)[..., None], 0, 255)
            # 中竖框
            mx = (wx0 + wx1) // 2
            diff[wy0:wy1, mx - 4 : mx + 4] = (44, 42, 40)
            emiss[wy0:wy1, mx - 4 : mx + 4] *= 0.1
            elev[wy0:wy1, mx - 4 : mx + 4] = 0.60

    diff_u8 = _add_micro_noise(diff, rng, 3.2)
    Image.fromarray(diff_u8, "RGB").save(OUT_DIR / "T_Metro_StoneFacade_D.png", optimize=True)
    _height_to_normal(elev, strength=4.8).save(OUT_DIR / "T_Metro_StoneFacade_N.png", optimize=True)
    Image.fromarray(np.clip(rough * 255.0, 0, 255).astype(np.uint8), "L").save(OUT_DIR / "T_Metro_StoneFacade_R.png", optimize=True)
    Image.fromarray(np.clip(emiss, 0, 255).astype(np.uint8), "RGB").save(OUT_DIR / "T_Metro_StoneFacade_E.png", optimize=True)


def generate_retail_podium() -> None:
    """2048x1024 临街双层商业裙楼（一楼落地明亮精品店橱窗、二楼餐厅窗景与深灰花岗岩柱廊）。"""
    w, h = 2048, 1024
    rng = np.random.default_rng(303)
    diff = np.full((h, w, 3), (58, 60, 64), dtype=np.float32)
    emiss = np.zeros((h, w, 3), dtype=np.float32)
    rough = np.full((h, w), 0.62, dtype=np.float32)
    elev = np.full((h, w), 0.88, dtype=np.float32)

    # 顶层与层间花岗岩横梁
    diff[0:95, :] = (44, 47, 52)
    diff[455:545, :] = (40, 44, 50)
    elev[455:545, :] = 1.0
    # 底层踢脚石台
    diff[960:1024, :] = (48, 50, 54)
    elev[960:1024, :] = 0.96

    bays = 4
    bw = w // bays
    shop_palettes = [
        ((255, 208, 140), (195, 130, 68)),
        ((242, 234, 214), (110, 165, 200)),
        ((255, 192, 128), (190, 92, 74)),
        ((220, 238, 255), (86, 155, 195)),
    ]
    for b in range(bays):
        x0, x1 = b * bw, (b + 1) * bw
        # 粗壮石材柱廊（左右各 42 px）
        wx0, wx1 = x0 + 44, x1 - 44
        warm, accent = shop_palettes[b % len(shop_palettes)]

        # 一楼精品橱窗 (y=560..955)
        wy0, wy1 = 560, 955
        elev[wy0:wy1, wx0:wx1] = 0.16
        rough[wy0:wy1, wx0:wx1] = 0.08
        yy = np.linspace(0.0, 1.0, wy1 - wy0, dtype=np.float32)[:, None]
        xx = np.linspace(0.0, 1.0, wx1 - wx0, dtype=np.float32)[None, :]
        # 温暖展厅梯度 + 射灯高亮锥光 + 陈列展台剪影
        spots = (
            np.exp(-(((xx - 0.25) / 0.16) ** 2 + ((yy - 0.18) / 0.28) ** 2))
            + np.exp(-(((xx - 0.50) / 0.18) ** 2 + ((yy - 0.18) / 0.28) ** 2))
            + np.exp(-(((xx - 0.75) / 0.16) ** 2 + ((yy - 0.18) / 0.28) ** 2))
        )
        bg = np.array(warm, dtype=np.float32)[None, None, :] * (0.48 + 0.52 * np.clip(spots, 0, 1.2))[..., None]
        # 展台与人物/商品暗影层次
        shelf = ((yy > 0.68) & (yy < 0.88) & ((xx > 0.14) & (xx < 0.86))).astype(np.float32)
        bg = bg * (1.0 - 0.35 * shelf[..., None]) + np.array(accent, dtype=np.float32)[None, None, :] * (0.28 * shelf[..., None])
        diff[wy0:wy1, wx0:wx1] = np.clip(bg * 0.62, 0, 255)
        emiss[wy0:wy1, wx0:wx1] = np.clip(bg * 0.95, 0, 255)

        # 橱窗细金属竖框
        for frac_x in (0.33, 0.67):
            mx = int(wx0 + (wx1 - wx0) * frac_x)
            diff[wy0:wy1, mx - 5 : mx + 5] = (32, 34, 38)
            emiss[wy0:wy1, mx - 5 : mx + 5] = 0
            elev[wy0:wy1, mx - 5 : mx + 5] = 0.65

        # 一楼楣板背光招牌槽 (y=476..524)
        diff[476:524, wx0 + 24 : wx1 - 24] = accent
        emiss[476:524, wx0 + 24 : wx1 - 24] = np.clip(np.array(accent) * 1.15, 0, 255)

        # 二楼玻璃窗廊 (y=115..438)
        uy0, uy1 = 115, 438
        elev[uy0:uy1, wx0:wx1] = 0.20
        rough[uy0:uy1, wx0:wx1] = 0.09
        uy = np.linspace(0.0, 1.0, uy1 - uy0, dtype=np.float32)[:, None]
        up_lum = rng.uniform(0.45, 0.85) * (1.0 - 0.42 * uy)
        up_col = np.array(warm, dtype=np.float32)[None, None, :] * up_lum[..., None]
        diff[uy0:uy1, wx0:wx1] = np.clip(up_col * 0.42 + 18.0, 0, 255)
        emiss[uy0:uy1, wx0:wx1] = np.clip(up_col * 0.72, 0, 255)
        for frac_x in (0.25, 0.50, 0.75):
            mx = int(wx0 + (wx1 - wx0) * frac_x)
            diff[uy0:uy1, mx - 4 : mx + 4] = (38, 42, 48)
            emiss[uy0:uy1, mx - 4 : mx + 4] = 0
            elev[uy0:uy1, mx - 4 : mx + 4] = 0.68

    diff_u8 = _add_micro_noise(diff, rng, 2.5)
    Image.fromarray(diff_u8, "RGB").save(OUT_DIR / "T_Metro_RetailPodium_D.png", optimize=True)
    _height_to_normal(elev, strength=4.5).save(OUT_DIR / "T_Metro_RetailPodium_N.png", optimize=True)
    Image.fromarray(np.clip(rough * 255.0, 0, 255).astype(np.uint8), "L").save(OUT_DIR / "T_Metro_RetailPodium_R.png", optimize=True)
    Image.fromarray(np.clip(emiss, 0, 255).astype(np.uint8), "RGB").save(OUT_DIR / "T_Metro_RetailPodium_E.png", optimize=True)


def generate_gantry_sign() -> None:
    """2048x1024 首都高 C1 风格高清中英双语绿色反光龙门指路牌（左右双面板）。"""
    w, h = 2048, 1024
    img = Image.new("RGB", (w, h), (10, 96, 54))
    draw = ImageDraw.Draw(img)

    f_big = _load_font(96, bold=True)
    f_med = _load_font(62, bold=True)
    f_en = _load_font(44, bold=False)
    f_badge = _load_font(64, bold=True)

    # 双外白反光圆角边框 + 中央分隔线
    draw.rounded_rectangle((28, 28, w - 28, h - 28), radius=34, outline=(242, 246, 248), width=18)
    draw.line((w // 2, 48, w // 2, h - 48), fill=(228, 236, 238), width=10)

    def draw_arrow_down(cx: int, cy: int, scale: float = 1.0) -> None:
        s = scale
        pts = [
            (cx - 22 * s, cy - 75 * s),
            (cx + 22 * s, cy - 75 * s),
            (cx + 22 * s, cy + 5 * s),
            (cx + 58 * s, cy + 5 * s),
            (cx, cy + 78 * s),
            (cx - 58 * s, cy + 5 * s),
            (cx - 22 * s, cy + 5 * s),
        ]
        draw.polygon(pts, fill=(246, 248, 250))

    # 左侧面板：[C1] 都心环状线 / 中央隧道
    draw.rounded_rectangle((88, 96, 234, 212), radius=18, fill=(236, 158, 24), outline=(255, 255, 255), width=6)
    draw.text((120, 112), "C1", font=f_badge, fill=(20, 24, 30))
    draw.text((266, 98), "都心环状线", font=f_big, fill=(248, 250, 252))
    draw.text((268, 216), "INNER CIRCULAR ROUTE", font=f_en, fill=(214, 236, 224))
    draw.line((88, 312, w // 2 - 64, 312), fill=(180, 224, 200), width=4)
    draw.text((104, 360), "中央下穿隧道   霓虹商业区", font=f_med, fill=(248, 250, 252))
    draw.text((108, 452), "Central Tunnel  /  Neon District", font=f_en, fill=(208, 234, 220))
    draw_arrow_down(330, 745, 1.35)
    draw_arrow_down(690, 745, 1.35)

    # 右侧面板：[B] 湾岸港湾线 / 跨海斜拉大桥
    rx = w // 2 + 64
    draw.rounded_rectangle((rx, 96, rx + 146, 212), radius=18, fill=(24, 152, 224), outline=(255, 255, 255), width=6)
    draw.text((rx + 46, 112), "B", font=f_badge, fill=(252, 254, 255))
    draw.text((rx + 178, 98), "湾岸港湾线", font=f_big, fill=(248, 250, 252))
    draw.text((rx + 180, 216), "BAYSHORE EXPRESSWAY", font=f_en, fill=(214, 236, 224))
    draw.line((rx, 312, w - 88, 312), fill=(180, 224, 200), width=4)
    draw.text((rx + 16, 360), "港湾斜拉大桥   2.2 km", font=f_med, fill=(248, 250, 252))
    draw.text((rx + 20, 452), "Harbor Cable-Stayed Bridge", font=f_en, fill=(208, 234, 220))
    draw_arrow_down(rx + 420, 745, 1.35)

    img.save(OUT_DIR / "T_Metro_GantrySign_D.png", optimize=True)
    # 夜间反光贴图（绿底适度微亮、白色文字与路线盾牌醒目回射）
    arr = np.array(img, dtype=np.float32)
    luma = (0.299 * arr[..., 0] + 0.587 * arr[..., 1] + 0.114 * arr[..., 2]) / 255.0
    emiss = arr * (0.28 + 0.82 * np.clip((luma - 0.35) / 0.45, 0.0, 1.0))[..., None]
    Image.fromarray(np.clip(emiss, 0, 255).astype(np.uint8), "RGB").save(OUT_DIR / "T_Metro_GantrySign_E.png", optimize=True)


def generate_billboard_atlas() -> None:
    """2048x2048（4x4 共 16 款）精美东亚都会商业霓虹灯箱与 LED 大屏图集。"""
    w, h = 2048, 2048
    img = Image.new("RGB", (w, h), (14, 18, 26))
    emiss = Image.new("RGB", (w, h), (0, 0, 0))
    d_diff = ImageDraw.Draw(img)
    d_em = ImageDraw.Draw(emiss)

    f_title = _load_font(62, bold=True)
    f_sub = _load_font(34, bold=True)
    f_tag = _load_font(28, bold=False)

    specs = [
        # (背景深色, 主发光色, 辅发光色, 中文大字, 英文副标, 装饰标)
        ((14, 24, 42), (42, 214, 255), (255, 255, 255), "湾岸汽车馆", "BAYSHORE MOTORS", "SHOWROOM  1F-3F"),
        ((38, 12, 28), (255, 58, 148), (255, 212, 120), "星夜珈琲", "MIDNIGHT ROAST", "OPEN 24H / GINZA"),
        ((16, 28, 26), (52, 242, 178), (235, 252, 246), "光影科技", "LUMEN LABS", "AI & OPTICS TOWER"),
        ((34, 22, 10), (255, 178, 42), (255, 244, 210), "港湾大酒店", "HARBOR GRAND", "SKY LOUNGE  42F"),
        ((18, 16, 38), (156, 118, 255), (86, 228, 255), "夜驰电台", "NIGHTDRIVE FM", "98.6 MHz  LIVE"),
        ((38, 16, 16), (255, 82, 68), (255, 224, 180), "极速工坊", "APEX TUNING", "GT SPEC  PARTS"),
        ((14, 30, 44), (72, 198, 255), (255, 186, 62), "都心大厦", "METRO PLAZA", "CENTRAL TOWER"),
        ((24, 24, 30), (244, 246, 252), (255, 174, 48), "银座画廊", "ATELIER GALLERY", "DESIGN & ART"),
        ((12, 32, 36), (36, 232, 216), (255, 255, 255), "海风书店", "COASTAL BOOKS", "MUSIC & CAFE"),
        ((36, 14, 34), (255, 92, 196), (138, 226, 255), "天空观景", "SKY DECK 360", "OBSERVATORY"),
        ((28, 20, 12), (255, 164, 54), (255, 236, 198), "新干线广场", "EXPRESS PLAZA", "WEST GATE  200m"),
        ((16, 22, 36), (92, 182, 255), (255, 94, 128), "都会影城", "METRO CINEMA", "IMAX  LASER"),
        ((14, 34, 24), (76, 236, 142), (242, 255, 246), "森屿生活", "VERDANT LIVING", "ORGANIC MARKET"),
        ((34, 18, 24), (255, 112, 92), (255, 216, 132), "赤坂拉面", "AKASAKA RAMEN", "LATE NIGHT DINING"),
        ((14, 20, 38), (88, 164, 255), (255, 255, 255), "蓝海金融", "PACIFIC BANK", "GLOBAL HQ"),
        ((26, 16, 36), (218, 118, 255), (92, 238, 214), "赛博街区", "NEON ARCADE", "SHUTO C1 DISTRICT"),
    ]

    cell = w // 4
    for idx, (bg, c1, c2, cn, en, tag) in enumerate(specs):
        r, c = divmod(idx, 4)
        x0, y0 = c * cell, r * cell
        x1, y1 = x0 + cell, y0 + cell
        # 金属暗底外框（16 px）
        for dr, is_em in ((d_diff, False), (d_em, True)):
            dr.rectangle((x0, y0, x1 - 1, y1 - 1), fill=(18, 20, 26) if not is_em else (0, 0, 0))
            inner = (x0 + 18, y0 + 18, x1 - 19, y1 - 19)
            bg_fill = bg if not is_em else tuple(max(0, v // 3) for v in bg)
            dr.rounded_rectangle(inner, radius=20, fill=bg_fill, outline=c1, width=10)
            # 顶部/底部装饰细灯带
            dr.rectangle((x0 + 42, y0 + 44, x1 - 42, y0 + 54), fill=c1)
            dr.rectangle((x0 + 42, y1 - 54, x1 - 42, y1 - 44), fill=c2)
            # 左侧几何徽标
            dr.rounded_rectangle((x0 + 44, y0 + 86, x0 + 96, y0 + 138), radius=10, fill=c1)
            dr.text((x0 + 46, y0 + 168), cn, font=f_title, fill=(250, 252, 255))
            dr.text((x0 + 48, y0 + 258), en, font=f_sub, fill=c1)
            dr.line((x0 + 46, y0 + 314, x1 - 46, y0 + 314), fill=c2, width=3)
            dr.text((x0 + 48, y0 + 340), tag, font=f_tag, fill=c2)

    # 叠加极细腻 LED 扫描微网格（提升近看屏幕写实感）
    em_arr = np.array(emiss, dtype=np.float32)
    scan = (0.86 + 0.14 * ((np.arange(h) % 4) < 2).astype(np.float32))[:, None, None]
    em_arr *= scan
    img.save(OUT_DIR / "T_Metro_BillboardAtlas_D.png", optimize=True)
    Image.fromarray(np.clip(em_arr, 0, 255).astype(np.uint8), "RGB").save(OUT_DIR / "T_Metro_BillboardAtlas_E.png", optimize=True)


def generate_tunnel_wall() -> None:
    """2048x1024 日本高速隧道经典洁白瓷砖下墙 + 深灰吸音混凝土上墙 + 发光应急出口标志。"""
    w, h = 2048, 1024
    rng = np.random.default_rng(404)
    diff = np.zeros((h, w, 3), dtype=np.float32)
    emiss = np.zeros((h, w, 3), dtype=np.float32)
    rough = np.full((h, w), 0.78, dtype=np.float32)
    elev = np.full((h, w), 0.72, dtype=np.float32)

    # 上半段（y=0..460）：深灰声学吸音混凝土隧道壁
    diff[0:460, :] = (66, 70, 76)
    for x in range(0, w, 256):
        diff[0:460, x : x + 6] *= 0.68
        elev[0:460, x : x + 6] = 0.48
    # 中部反光警示腰带（y=452..476）
    diff[452:476, :] = (32, 36, 40)
    for x in range(0, w, 128):
        diff[458:470, x + 20 : x + 76] = (232, 168, 28)
        emiss[458:470, x + 20 : x + 76] = (232, 168, 28)

    # 下半段（y=476..945）：经典首都高洁白亮面瓷砖墙（带真实砖缝法线与底部微烟尘）
    tw, th = 64, 32
    for ty in range(476, 945, th):
        soot = 1.0 - 0.24 * max(0.0, (ty - 760) / 185.0)
        for tx in range(0, w, tw):
            v = rng.uniform(-5.0, 5.0)
            c = np.clip((206 + v) * soot, 110, 228)
            diff[ty : min(945, ty + th), tx : tx + tw] = (c, c * 1.01, c * 1.02)
            rough[ty : min(945, ty + th), tx : tx + tw] = 0.24
            elev[ty : min(945, ty + th), tx : tx + tw] = 0.85
        diff[ty : ty + 2, :] *= 0.76
        elev[ty : ty + 2, :] = 0.55
    for tx in range(0, w, tw):
        diff[476:945, tx : tx + 2] *= 0.78
        elev[476:945, tx : tx + 2] = 0.58

    # 底部防撞混凝土检修台裙边（y=945..1024）
    diff[945:1024, :] = (92, 95, 98)
    rough[945:1024, :] = 0.82
    elev[945:1024, :] = 0.96

    # 绿色发光紧急安全出口灯箱（每图块 1 处）
    im_d = Image.fromarray(_add_micro_noise(diff, rng, 2.4), "RGB")
    im_e = Image.fromarray(np.clip(emiss, 0, 255).astype(np.uint8), "RGB")
    f_exit = _load_font(42, bold=True)
    for im in (im_d, im_e):
        dr = ImageDraw.Draw(im)
        dr.rounded_rectangle((832, 558, 1224, 670), radius=12, fill=(14, 152, 74), outline=(240, 250, 244), width=6)
        dr.text((878, 588), "安全出口  EXIT", font=f_exit, fill=(248, 255, 250))

    im_d.save(OUT_DIR / "T_Metro_TunnelWall_D.png", optimize=True)
    _height_to_normal(elev, strength=4.2).save(OUT_DIR / "T_Metro_TunnelWall_N.png", optimize=True)
    Image.fromarray(np.clip(rough * 255.0, 0, 255).astype(np.uint8), "L").save(OUT_DIR / "T_Metro_TunnelWall_R.png", optimize=True)
    im_e.save(OUT_DIR / "T_Metro_TunnelWall_E.png", optimize=True)


def generate_sidewalk() -> None:
    """1024x1024 东京都市花岗岩人行道砖格 + 路缘黄色盲道条。"""
    w, h = 1024, 1024
    rng = np.random.default_rng(505)
    diff = np.zeros((h, w, 3), dtype=np.float32)
    rough = np.full((h, w), 0.70, dtype=np.float32)
    elev = np.full((h, w), 0.85, dtype=np.float32)

    pw, ph = 128, 64
    for r, y in enumerate(range(0, h, ph)):
        offset = (pw // 2) if (r % 2 == 1) else 0
        for x in range(-pw, w + pw, pw):
            x0, x1 = max(0, x + offset), min(w, x + offset + pw)
            if x1 <= x0:
                continue
            v = rng.uniform(-9.0, 9.0)
            diff[y : y + ph, x0:x1] = (124 + v, 126 + v, 130 + v)
            rough[y : y + ph, x0:x1] = rng.uniform(0.62, 0.78)
            diff[y : y + ph, x0 : min(w, x0 + 3)] *= 0.72
            elev[y : y + ph, x0 : min(w, x0 + 3)] = 0.52
        diff[y : y + 3, :] *= 0.70
        elev[y : y + 3, :] = 0.50

    # 靠近车道侧的黄色凹凸盲道砖（u=0.14..0.24）
    bx0, bx1 = int(w * 0.14), int(w * 0.24)
    diff[:, bx0:bx1] = (206, 166, 38)
    rough[:, bx0:bx1] = 0.58
    for sx in range(bx0 + 8, bx1 - 6, 14):
        elev[:, sx : sx + 6] = 1.0
        diff[:, sx : sx + 6] = (224, 184, 48)

    diff_u8 = _add_micro_noise(diff, rng, 3.8)
    Image.fromarray(diff_u8, "RGB").save(OUT_DIR / "T_Metro_Sidewalk_D.png", optimize=True)
    _height_to_normal(elev, strength=4.0).save(OUT_DIR / "T_Metro_Sidewalk_N.png", optimize=True)
    Image.fromarray(np.clip(rough * 255.0, 0, 255).astype(np.uint8), "L").save(OUT_DIR / "T_Metro_Sidewalk_R.png", optimize=True)


def generate_touge_warning_sign() -> None:
    """1024x512 云岭盘山高清黄黑反光急弯导向牌（带铆钉金属边缘与微珠反光质感）。"""
    w, h = 1024, 512
    img = Image.new("RGB", (w, h), (22, 24, 28))
    dr = ImageDraw.Draw(img)
    dr.rounded_rectangle((14, 14, w - 14, h - 14), radius=24, fill=(238, 174, 18), outline=(28, 30, 34), width=14)
    # 三连锐利右指黑色急弯箭头
    for k in range(3):
        ox = 110 + k * 285
        pts = [
            (ox, 70),
            (ox + 125, 70),
            (ox + 235, h // 2),
            (ox + 125, h - 70),
            (ox, h - 70),
            (ox + 110, h // 2),
        ]
        dr.polygon(pts, fill=(18, 20, 24))
    img.save(OUT_DIR / "T_Touge_Chevron_D.png", optimize=True)
    # 黄色部分夜间强回射反光
    arr = np.array(img, dtype=np.float32)
    mask = (arr[..., 0] > 140).astype(np.float32)[..., None]
    Image.fromarray(np.clip(arr * mask, 0, 255).astype(np.uint8), "RGB").save(OUT_DIR / "T_Touge_Chevron_E.png", optimize=True)


def generate_touge_stone_wall() -> None:
    """1024x1024 盘山公路风化花岗岩块石挡土墙（灰岩砌块、灰缝法线、泄水孔与墙脚青苔水渍）。"""
    w, h = 1024, 1024
    rng = np.random.default_rng(606)
    diff = np.full((h, w, 3), (62.0, 60.0, 56.0), dtype=np.float32)
    rough = np.full((h, w), 0.88, dtype=np.float32)
    elev = np.full((h, w), 0.28, dtype=np.float32)

    rows = 8
    rh = h // rows
    for r in range(rows):
        y0 = r * rh
        y1 = h if r == rows - 1 else (r + 1) * rh
        x = -(int(rng.integers(24, 96)) if (r % 2 == 1) else 0)
        while x < w:
            bw = int(rng.integers(128, 224))
            bx0 = max(0, x + 5)
            bx1 = min(w, x + bw - 5)
            by0 = y0 + 5
            by1 = y1 - 5
            if bx1 > bx0 + 8 and by1 > by0 + 8:
                tone = rng.uniform(96.0, 142.0)
                warm = rng.uniform(-7.0, 9.0)
                col = np.array([tone + warm, tone + warm * 0.65, tone - warm * 0.45], dtype=np.float32)
                yy, xx = np.mgrid[by0:by1, bx0:bx1]
                edge_x = np.minimum(xx - bx0, bx1 - 1 - xx) / 14.0
                edge_y = np.minimum(yy - by0, by1 - 1 - yy) / 14.0
                bevel = np.clip(np.minimum(edge_x, edge_y), 0.0, 1.0)
                chisel = (np.sin(xx * 0.09 + r * 1.7) * np.cos(yy * 0.11 - x * 0.03) * 0.5 + 0.5) * 0.14
                elev[by0:by1, bx0:bx1] = 0.52 + 0.36 * bevel + chisel
                diff[by0:by1, bx0:bx1] = col * (0.82 + 0.22 * bevel + chisel * 0.5)[..., None]
                rough[by0:by1, bx0:bx1] = rng.uniform(0.76, 0.90)
            x += bw

    yy_all = np.linspace(0.0, 1.0, h, dtype=np.float32)[:, None]
    moss = np.clip((yy_all - 0.62) / 0.38, 0.0, 1.0)
    diff[..., 0] *= 1.0 - 0.24 * moss
    diff[..., 1] *= 1.0 - 0.06 * moss
    diff[..., 2] *= 1.0 - 0.30 * moss

    for wx in (256, 768):
        wy = int(h * 0.66)
        yy, xx = np.mgrid[0:h, 0:w]
        dist = np.hypot(xx - wx, yy - wy)
        hole = dist < 16.0
        diff[hole] = (20.0, 22.0, 22.0)
        elev[hole] = 0.05
        stain = (yy > wy) & (np.abs(xx - wx) < 22.0)
        fade = np.clip(1.0 - (yy - wy) / 280.0, 0.0, 1.0) * np.clip(1.0 - np.abs(xx - wx) / 22.0, 0.0, 1.0)
        diff[stain] *= 1.0 - 0.34 * fade[stain, None]
        rough[stain] = np.minimum(rough[stain], 0.55)

    diff_u8 = _add_micro_noise(diff, rng, 5.2)
    Image.fromarray(diff_u8, "RGB").save(OUT_DIR / "T_Touge_StoneWall_D.png", optimize=True)
    _height_to_normal(elev, strength=5.0).save(OUT_DIR / "T_Touge_StoneWall_N.png", optimize=True)
    Image.fromarray(np.clip(rough * 255.0, 0, 255).astype(np.uint8), "L").save(OUT_DIR / "T_Touge_StoneWall_R.png", optimize=True)


def _tileable_fbm(n: int, octaves: tuple[tuple[int, float], ...], seed: int) -> np.ndarray:
    """生成 100% 四边无缝平铺的多频 FBM 浮点场（值域约 0..1）。"""
    rng = np.random.default_rng(seed)
    acc = np.zeros((n, n), dtype=np.float32)
    w_sum = 0.0
    for freq, weight in octaves:
        grid = rng.uniform(0.0, 1.0, (freq, freq)).astype(np.float32)
        # 用周期双三次/双线性上采样确保边界无缝平滑
        ys = np.linspace(0.0, float(freq), n, endpoint=False, dtype=np.float32)
        xs = np.linspace(0.0, float(freq), n, endpoint=False, dtype=np.float32)
        y0 = np.floor(ys).astype(np.int32) % freq
        x0 = np.floor(xs).astype(np.int32) % freq
        y1 = (y0 + 1) % freq
        x1 = (x0 + 1) % freq
        ty = ys - np.floor(ys)
        tx = xs - np.floor(xs)
        ty = ty * ty * (3.0 - 2.0 * ty)
        tx = tx * tx * (3.0 - 2.0 * tx)
        v00 = grid[np.ix_(y0, x0)]
        v10 = grid[np.ix_(y0, x1)]
        v01 = grid[np.ix_(y1, x0)]
        v11 = grid[np.ix_(y1, x1)]
        top = v00 * (1.0 - tx[None, :]) + v10 * tx[None, :]
        bot = v01 * (1.0 - tx[None, :]) + v11 * tx[None, :]
        acc += (top * (1.0 - ty[:, None]) + bot * ty[:, None]) * weight
        w_sum += weight
    return np.clip(acc / max(w_sum, 1e-6), 0.0, 1.0)


def generate_alpine_cliff() -> None:
    """2048x2048 云岭盘山风化安山岩/花岗岩绝壁贴图（水平层理断崖、棱角裂隙、岩缝微苔与矿物颗粒，100% 无缝）。"""
    n = 2048
    macro = _tileable_fbm(n, ((4, 0.44), (8, 0.30), (16, 0.16), (32, 0.10)), seed=711)
    mid = _tileable_fbm(n, ((32, 0.42), (64, 0.34), (128, 0.24)), seed=712)
    fine = _tileable_fbm(n, ((192, 0.55), (384, 0.45)), seed=713)
    crag = _tileable_fbm(n, ((12, 0.48), (28, 0.32), (64, 0.20)), seed=714)

    y_norm = np.linspace(0.0, 1.0, n, endpoint=False, dtype=np.float32)[:, None]
    x_norm = np.linspace(0.0, 1.0, n, endpoint=False, dtype=np.float32)[None, :]
    warp = (macro - 0.5) * 0.22 + (mid - 0.5) * 0.06
    strata = (
        0.50 * np.sin((y_norm * 7.0 + x_norm * 1.0 + warp * 3.8) * 2.0 * np.pi)
        + 0.32 * np.sin((y_norm * 17.0 - x_norm * 2.0 + warp * 6.5) * 2.0 * np.pi)
        + 0.18 * np.cos((y_norm * 37.0 + warp * 10.5) * 2.0 * np.pi)
    )
    ledge = np.clip(0.5 + 0.5 * np.tanh(strata * 1.85), 0.0, 1.0)

    # 陡岩风化折缝（尖锐但不规则，绝无几何砖格）
    ridge_a = 1.0 - np.abs(crag * 2.0 - 1.0)
    ridge_b = 1.0 - np.abs(mid * 2.0 - 1.0)
    crevice = np.clip(np.power(ridge_a, 4.5) * 0.65 + np.power(ridge_b, 5.5) * 0.55, 0.0, 1.0)

    # 自然风化灰褐火山岩与微暖砂岩层理色调（适中明度，不发白也不黑成一团）
    base_v = 0.42 + 0.22 * ledge + 0.12 * (macro - 0.5) + 0.08 * (mid - 0.5) + 0.05 * (fine - 0.5) - 0.22 * crevice
    warm_shift = (crag - 0.5) * 0.08
    r = np.clip(base_v * 1.04 + warm_shift, 0.14, 0.86)
    g = np.clip(base_v * 1.00 + warm_shift * 0.45, 0.14, 0.84)
    b = np.clip(base_v * 0.94 - warm_shift * 0.55, 0.13, 0.80)

    # 岩缝内微量深橄榄青苔点缀（高自然质感）
    moss = np.clip((ledge - 0.58) * 2.6, 0.0, 1.0) * np.clip((macro - 0.48) * 2.8, 0.0, 1.0) * (1.0 - crevice * 0.7)
    r = r * (1.0 - 0.34 * moss) + 0.18 * moss
    g = g * (1.0 - 0.22 * moss) + 0.26 * moss
    b = b * (1.0 - 0.42 * moss) + 0.12 * moss

    diff = np.stack([r, g, b], axis=-1) * 255.0
    rng = np.random.default_rng(715)
    Image.fromarray(_add_micro_noise(diff, rng, 3.8), "RGB").save(OUT_DIR / "T_Alpine_Cliff_D.png", optimize=True)

    elev = np.clip(0.38 * ledge + 0.26 * macro + 0.20 * mid + 0.10 * fine - 0.28 * crevice, 0.0, 1.0)
    _height_to_normal(elev, strength=4.2).save(OUT_DIR / "T_Alpine_Cliff_N.png", optimize=True)

    rough = np.clip(0.76 + 0.12 * (1.0 - ledge) + 0.09 * crevice - 0.05 * moss, 0.68, 0.95)
    Image.fromarray((rough * 255.0).astype(np.uint8), "L").save(OUT_DIR / "T_Alpine_Cliff_R.png", optimize=True)


def generate_alpine_forest_floor() -> None:
    """2048x2048 有机高山苔草林坡地表（自然青苔团簇、蕨类植被暗影、森林腐殖土与细碎砂砾，零矩形线条伪影）。"""
    n = 2048
    macro = _tileable_fbm(n, ((4, 0.45), (8, 0.30), (16, 0.15), (32, 0.10)), seed=821)
    clump = _tileable_fbm(n, ((24, 0.42), (56, 0.34), (112, 0.24)), seed=822)
    fine = _tileable_fbm(n, ((192, 0.52), (384, 0.48)), seed=823)
    soil_n = _tileable_fbm(n, ((10, 0.55), (24, 0.45)), seed=824)

    # 柔和多色调中性灰度偏绿底图（主色相由材质按四季动态着色，此处提供丰富的有机植被明暗与微土色差）
    tuft = np.clip((clump - 0.32) / 0.52, 0.0, 1.0)
    soil_mask = np.clip((0.40 - soil_n) / 0.24, 0.0, 1.0) * (1.0 - tuft * 0.65)
    pebble = np.clip((fine - 0.72) / 0.24, 0.0, 1.0) * (0.35 + 0.65 * soil_mask)

    # 植被簇区：高明度中性微暖灰绿；阴坡缝隙：深邃层次；土块：暖褐腐殖土
    veg_lum = 0.52 + 0.26 * tuft + 0.14 * (macro - 0.5) + 0.10 * (fine - 0.5)
    r = veg_lum * (0.92 + 0.10 * macro)
    g = veg_lum * (1.04 + 0.05 * tuft)
    b = veg_lum * (0.86 - 0.04 * macro)

    # 混入细腻森林腐殖土与枯枝色斑（打破死板纯绿的关键！）
    r = r * (1.0 - soil_mask * 0.55) + (0.46 + 0.14 * fine) * (soil_mask * 0.55)
    g = g * (1.0 - soil_mask * 0.55) + (0.38 + 0.12 * fine) * (soil_mask * 0.55)
    b = b * (1.0 - soil_mask * 0.55) + (0.28 + 0.10 * fine) * (soil_mask * 0.55)

    # 细碎风化岩粒
    r = r * (1.0 - pebble * 0.45) + 0.64 * (pebble * 0.45)
    g = g * (1.0 - pebble * 0.45) + 0.62 * (pebble * 0.45)
    b = b * (1.0 - pebble * 0.45) + 0.58 * (pebble * 0.45)

    diff = np.clip(np.stack([r, g, b], axis=-1), 0.12, 0.94) * 255.0
    rng = np.random.default_rng(825)
    Image.fromarray(_add_micro_noise(diff, rng, 3.2), "RGB").save(OUT_DIR / "T_Alpine_ForestFloor_D.png", optimize=True)

    # 平滑有机草甸/苔藓起伏法线（严禁任何线条笔触，近看远看都干净细腻！）
    elev = np.clip(0.34 * macro + 0.36 * clump + 0.22 * fine - 0.18 * soil_mask + 0.12 * pebble, 0.0, 1.0)
    _height_to_normal(elev, strength=2.6).save(OUT_DIR / "T_Alpine_ForestFloor_N.png", optimize=True)

    rough = np.clip(0.82 + 0.10 * (1.0 - tuft) - 0.08 * pebble, 0.72, 0.96)
    Image.fromarray((rough * 255.0).astype(np.uint8), "L").save(OUT_DIR / "T_Alpine_ForestFloor_R.png", optimize=True)


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    generate_glass_facade()
    generate_stone_facade()
    generate_retail_podium()
    generate_gantry_sign()
    generate_billboard_atlas()
    generate_tunnel_wall()
    generate_sidewalk()
    generate_touge_warning_sign()
    generate_touge_stone_wall()
    generate_alpine_cliff()
    generate_alpine_forest_floor()
    files = sorted(OUT_DIR.glob("*.png"))
    print(f"CITY_TEXTURES_OK count={len(files)} dir={OUT_DIR}")
    for f in files:
        print(f"  {f.name:34s} {f.stat().st_size // 1024:5d} KB")


if __name__ == "__main__":
    main()
