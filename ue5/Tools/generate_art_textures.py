"""使用 .venv Python (NumPy + Pillow) 生成 5 套 2048x2048 幂次无缝高清洁净 PBR 贴图：
1. 干爽锐利微骨料公路沥青 (asphalt_diff/nor/rough_2k.png)
2. 清新笔触感多层次草甸 (meadow_diff/nor/rough_2k.png)
3. 清亮层理石灰岩/海岸崖岩 (rock_diff/nor/rough_2k.png)
4. 洁净浅色碎石路肩 (gravel_diff/nor_2k.png)
5. 清澈多频海洋涌浪法线 (water_nor_2k.png)
"""

from __future__ import annotations

import math
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

OUT_DIR = Path(__file__).resolve().parents[1] / "Import" / "ArtUpgrade"
SIZE = 2048


def _tileable_fbm(size: int, octaves: tuple[tuple[int, float], ...], seed: int) -> np.ndarray:
    rng = np.random.default_rng(seed)
    acc = np.zeros((size, size), dtype=np.float32)
    w_sum = 0.0
    coords_cache: dict[int, tuple[np.ndarray, np.ndarray, np.ndarray]] = {}
    for freq, amp in octaves:
        grid = rng.random((freq, freq), dtype=np.float32)
        if freq not in coords_cache:
            c = np.linspace(0, freq, size, endpoint=False, dtype=np.float32)
            i0 = np.floor(c).astype(np.int32) % freq
            i1 = (i0 + 1) % freq
            f = c - np.floor(c)
            u = f * f * (3.0 - 2.0 * f)
            coords_cache[freq] = (i0, i1, u)
        i0, i1, u = coords_cache[freq]
        row = grid[i0, :] * (1.0 - u[:, None]) + grid[i1, :] * u[:, None]
        val = row[:, i0] * (1.0 - u[None, :]) + row[:, i1] * u[None, :]
        acc += val * amp
        w_sum += amp
    acc /= max(w_sum, 1e-6)
    return (acc - acc.min()) / max(float(acc.max() - acc.min()), 1e-6)


def _save_normal_from_height(h: np.ndarray, strength: float, path: Path) -> None:
    dx = (np.roll(h, -1, axis=1) - np.roll(h, 1, axis=1)) * 0.5 * strength
    dy = (np.roll(h, -1, axis=0) - np.roll(h, 1, axis=0)) * 0.5 * strength
    nx = -dx
    ny = -dy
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
    Image.fromarray(rgb, mode="RGB").save(path)


def generate_asphalt() -> None:
    """1. 干爽锐利微骨料公路沥青：深邃干净炭灰玄武岩 + 中高频清晰碎石骨料 + 微量石英晶粒。"""
    N = SIZE
    macro = _tileable_fbm(N, ((8, 0.45), (24, 0.35), (64, 0.20)), seed=701)
    mid = _tileable_fbm(N, ((128, 0.52), (256, 0.48)), seed=702)
    fine = _tileable_fbm(N, ((512, 1.0),), seed=704)

    rng = np.random.default_rng(703)
    grain = rng.normal(0.5, 0.16, (N, N)).astype(np.float32)
    grain = (
        0.54 * grain
        + 0.115 * (
            np.roll(grain, 1, 0)
            + np.roll(grain, -1, 0)
            + np.roll(grain, 1, 1)
            + np.roll(grain, -1, 1)
        )
    )
    grain = np.clip(grain, 0.0, 1.0)

    # 极细微亮石英晶粒与玄武岩颗粒对比（不闪烁、提升近景颗粒咬合感）
    speck_rng = rng.random((N, N), dtype=np.float32)
    quartz = np.where(speck_rng > 0.982, 0.14, 0.0).astype(np.float32)
    pores = np.where(speck_rng < 0.035, -0.055, 0.0).astype(np.float32)

    val = 0.155 + 0.065 * macro + 0.075 * mid + 0.055 * (fine - 0.5) + 0.065 * (grain - 0.5) + quartz + pores
    diff_rgb = (
        np.stack(
            [
                np.clip(val * 0.98, 0.04, 0.62),
                np.clip(val * 1.00, 0.04, 0.63),
                np.clip(val * 1.04, 0.05, 0.66),
            ],
            axis=-1,
        )
        * 255.0
    ).astype(np.uint8)
    Image.fromarray(diff_rgb, mode="RGB").save(OUT_DIR / "asphalt_diff_2k.png")

    h = 0.20 * macro + 0.36 * mid + 0.24 * fine + 0.20 * grain + quartz * 0.35 + pores * 0.5
    _save_normal_from_height(h, strength=3.35, path=OUT_DIR / "asphalt_nor_2k.png")

    rough = np.clip(0.60 + 0.16 * (1.0 - macro) + 0.10 * (1.0 - mid) - quartz * 0.6, 0.56, 0.84)
    Image.fromarray((rough * 255.0).astype(np.uint8), mode="L").save(OUT_DIR / "asphalt_rough_2k.png")
    print("  [1/5] asphalt_*_2k.png ready", flush=True)


def generate_meadow() -> None:
    """2. 清新笔触感多层次草甸：高明度洁净中性浅绿基调 + 有机草斑 + 锐利无缝草簇笔触。"""
    N = SIZE
    macro = _tileable_fbm(N, ((6, 0.45), (16, 0.35), (48, 0.20)), seed=801)
    mid = _tileable_fbm(N, ((96, 0.55), (256, 0.45)), seed=802)

    # 高明度洁净中性浅绿基底（R≈0.58, G≈0.74, B≈0.52），乘以各图 meadow_tint 后清亮鲜活不发泥
    r_ch = np.clip(0.50 + 0.16 * macro + 0.06 * (mid - 0.5), 0.32, 0.88)
    g_ch = np.clip(0.66 + 0.16 * macro + 0.07 * (mid - 0.5), 0.44, 0.94)
    b_ch = np.clip(0.44 + 0.14 * macro + 0.05 * (mid - 0.5), 0.28, 0.82)
    alb_arr = (np.stack([r_ch, g_ch, b_ch], axis=-1) * 255.0).astype(np.uint8)
    hgt_arr = (np.clip(0.45 + 0.25 * macro + 0.20 * (mid - 0.5), 0.10, 0.90) * 255.0).astype(np.uint8)

    alb_img = Image.fromarray(alb_arr, mode="RGB")
    hgt_img = Image.fromarray(hgt_arr, mode="L")
    adraw = ImageDraw.Draw(alb_img)
    hdraw = ImageDraw.Draw(hgt_img)

    rng = np.random.default_rng(803)
    # 1) 柔和无缝草甸与青苔色块（洁净明亮，绝无黑褐泥巴块）
    patch_cols = (
        (166, 206, 138),
        (146, 192, 126),
        (182, 214, 146),
        (128, 178, 118),
        (158, 198, 134),
        (194, 218, 152),
    )
    for _ in range(380):
        cx = float(rng.uniform(0, N))
        cy = float(rng.uniform(0, N))
        rx = float(rng.uniform(28, 96))
        ry = float(rng.uniform(22, 76))
        col = patch_cols[int(rng.integers(0, len(patch_cols)))]
        hv = int(rng.integers(105, 185))
        for ox in (-N, 0, N):
            if cx + ox + rx < 0 or cx + ox - rx > N:
                continue
            for oy in (-N, 0, N):
                if cy + oy + ry < 0 or cy + oy - ry > N:
                    continue
                box = (cx + ox - rx, cy + oy - ry, cx + ox + rx, cy + oy + ry)
                adraw.ellipse(box, fill=col)
                hdraw.ellipse(box, fill=hv)

    # 2) 5600 笔锐利无缝草簇笔触（近景清脆笔触感，完全消除模糊泥巴）
    blade_cols = (
        (198, 228, 154),
        (174, 214, 138),
        (142, 192, 118),
        (114, 166, 102),
        (212, 232, 164),
    )
    for i in range(5600):
        x = float(rng.uniform(0, N))
        y = float(rng.uniform(0, N))
        length = float(rng.uniform(14.0, 38.0))
        ang = -math.pi * 0.5 + float(rng.uniform(-0.85, 0.85))
        ex = x + math.cos(ang) * length
        ey = y + math.sin(ang) * length
        col = blade_cols[i % len(blade_cols)]
        w = int(rng.integers(2, 5))
        hv = int(rng.integers(140, 240))
        for ox in (-N, 0, N):
            if max(x + ox, ex + ox) < 0 or min(x + ox, ex + ox) > N:
                continue
            for oy in (-N, 0, N):
                if max(y + oy, ey + oy) < 0 or min(y + oy, ey + oy) > N:
                    continue
                adraw.line((x + ox, y + oy, ex + ox, ey + oy), fill=col, width=w)
                hdraw.line((x + ox, y + oy, ex + ox, ey + oy), fill=hv, width=w)

    # 轻度与底层 FBM 融合，保持高明度通透且笔触锐利
    final_alb = (0.58 * np.asarray(alb_img, dtype=np.float32) + 0.42 * alb_arr.astype(np.float32)).clip(0, 255).astype(np.uint8)
    Image.fromarray(final_alb, mode="RGB").save(OUT_DIR / "meadow_diff_2k.png")

    final_h = (0.62 * (np.asarray(hgt_img, dtype=np.float32) / 255.0) + 0.38 * (hgt_arr.astype(np.float32) / 255.0))
    _save_normal_from_height(final_h, strength=2.80, path=OUT_DIR / "meadow_nor_2k.png")

    rough = np.clip(0.76 + 0.14 * (1.0 - final_h) + 0.04 * (1.0 - mid), 0.74, 0.92)
    Image.fromarray((rough * 255.0).astype(np.uint8), mode="L").save(OUT_DIR / "meadow_rough_2k.png")
    print("  [2/5] meadow_*_2k.png ready", flush=True)


def generate_rock() -> None:
    """3. 清亮层理石灰岩/海岸崖岩：高明度浅暖灰白基色 + 清晰地质层理 + 棱角断裂裂隙。"""
    N = SIZE
    macro = _tileable_fbm(N, ((6, 0.48), (16, 0.34), (48, 0.18)), seed=901)
    mid = _tileable_fbm(N, ((96, 0.55), (256, 0.45)), seed=902)
    fine = _tileable_fbm(N, ((512, 1.0),), seed=903)

    # 水平/微倾地质层理 + 棱角阶梯切面（完全无缝周期）
    y_norm = np.linspace(0.0, 1.0, N, endpoint=False, dtype=np.float32)[:, None]
    x_norm = np.linspace(0.0, 1.0, N, endpoint=False, dtype=np.float32)[None, :]
    warp = (macro - 0.5) * 0.14 + (mid - 0.5) * 0.04
    strata_raw = (
        0.52 * np.sin((y_norm * 10.0 + x_norm * 1.0 + warp * 4.5) * 2.0 * math.pi)
        + 0.30 * np.sin((y_norm * 24.0 - x_norm * 2.0 + warp * 8.0) * 2.0 * math.pi)
        + 0.18 * np.cos((y_norm * 52.0 + warp * 12.0) * 2.0 * math.pi)
    )
    # 锐利岩脊与清晰暗缝
    ledge = np.clip(0.5 + 0.5 * np.tanh(strata_raw * 1.65), 0.0, 1.0)
    # 垂直风化裂隙（Ridged 风格）
    ridge_v = 1.0 - np.abs(mid * 2.0 - 1.0)
    crevice = np.power(np.clip(ridge_v, 0.0, 1.0), 4.0)

    # 高明度浅暖灰白基色 0.64-0.88，绝不发黑发泥
    val = 0.66 + 0.18 * ledge + 0.07 * (macro - 0.5) + 0.04 * (fine - 0.5) - 0.14 * crevice
    diff_rgb = (
        np.stack(
            [
                np.clip(val * 1.02, 0.38, 0.94),
                np.clip(val * 1.00, 0.37, 0.92),
                np.clip(val * 0.96, 0.35, 0.89),
            ],
            axis=-1,
        )
        * 255.0
    ).astype(np.uint8)
    Image.fromarray(diff_rgb, mode="RGB").save(OUT_DIR / "rock_diff_2k.png")

    h = 0.42 * ledge + 0.28 * macro + 0.18 * mid + 0.12 * fine - 0.24 * crevice
    _save_normal_from_height(h, strength=3.60, path=OUT_DIR / "rock_nor_2k.png")

    rough = np.clip(0.74 + 0.12 * (1.0 - ledge) + 0.08 * crevice, 0.72, 0.92)
    Image.fromarray((rough * 255.0).astype(np.uint8), mode="L").save(OUT_DIR / "rock_rough_2k.png")
    print("  [3/5] rock_*_2k.png ready", flush=True)


def generate_gravel() -> None:
    """4. 洁净浅色碎石路肩：浅暖灰白碎石颗粒，消除暗黑泥土路肩。"""
    N = SIZE
    macro = _tileable_fbm(N, ((12, 0.45), (32, 0.35), (96, 0.20)), seed=1001)
    mid = _tileable_fbm(N, ((192, 0.55), (384, 0.45)), seed=1002)
    rng = np.random.default_rng(1003)
    pebbles = rng.normal(0.5, 0.18, (N, N)).astype(np.float32)
    pebbles = 0.5 * pebbles + 0.125 * (
        np.roll(pebbles, 1, 0) + np.roll(pebbles, -1, 0) + np.roll(pebbles, 1, 1) + np.roll(pebbles, -1, 1)
    )
    pebbles = np.clip(pebbles, 0.0, 1.0)

    val = 0.62 + 0.14 * macro + 0.12 * (mid - 0.5) + 0.12 * (pebbles - 0.5)
    diff_rgb = (
        np.stack(
            [
                np.clip(val * 1.03, 0.36, 0.92),
                np.clip(val * 1.00, 0.35, 0.90),
                np.clip(val * 0.94, 0.32, 0.86),
            ],
            axis=-1,
        )
        * 255.0
    ).astype(np.uint8)
    Image.fromarray(diff_rgb, mode="RGB").save(OUT_DIR / "gravel_diff_2k.png")

    h = 0.25 * macro + 0.42 * mid + 0.33 * pebbles
    _save_normal_from_height(h, strength=3.00, path=OUT_DIR / "gravel_nor_2k.png")
    print("  [4/5] gravel_*_2k.png ready", flush=True)


def generate_water_normal() -> None:
    """5. 清澈多频海洋涌浪法线：3 组非正交风浪 + 细腻波光高频波纹，完全无缝。"""
    N = SIZE
    y_norm = np.linspace(0.0, 1.0, N, endpoint=False, dtype=np.float32)[:, None]
    x_norm = np.linspace(0.0, 1.0, N, endpoint=False, dtype=np.float32)[None, :]

    # 3 组非正交整数周期波（保证 100% 四边无缝平铺且无正交网格条纹）
    w1 = np.sin((x_norm * 4.0 + y_norm * 7.0) * 2.0 * math.pi) * 0.32
    w2 = np.sin((x_norm * 9.0 - y_norm * 5.0) * 2.0 * math.pi + 1.1) * 0.22
    w3 = np.sin((x_norm * 15.0 + y_norm * 11.0) * 2.0 * math.pi + 2.4) * 0.14
    w4 = np.sin((-x_norm * 23.0 + y_norm * 17.0) * 2.0 * math.pi + 0.7) * 0.08
    fbm_mid = _tileable_fbm(N, ((16, 0.40), (48, 0.35), (128, 0.25)), seed=1101)
    fbm_fine = _tileable_fbm(N, ((256, 0.60), (512, 0.40)), seed=1102)

    h = 0.42 * (0.5 + 0.5 * (w1 + w2 + w3 + w4)) + 0.38 * fbm_mid + 0.20 * fbm_fine
    _save_normal_from_height(h, strength=2.65, path=OUT_DIR / "water_nor_2k.png")
    print("  [5/5] water_nor_2k.png ready", flush=True)


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    print(f"[ArtTextures] Generating 5 crisp 2048x2048 POT PBR sets -> {OUT_DIR}", flush=True)
    generate_asphalt()
    generate_meadow()
    generate_rock()
    generate_gravel()
    generate_water_normal()
    print("[ArtTextures] All 5 2048x2048 PBR texture sets complete!", flush=True)


if __name__ == "__main__":
    main()
