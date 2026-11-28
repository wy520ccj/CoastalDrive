"""标准 Pacejka Magic Formula 5.2 联合滑移非圆轮胎（与 CarSim Pac52_101.par 同源）。

设计说明与学术边界：
1. 参数集 CARSIM_PAC52_101 完整溯源至 CarSim 8.02 官方数据集 `Pac52_101.par`
   （175/70 R13 非对称轿车轮胎），在本项目中作为高保真工程仿真参照，不冒充特定实车台架真值。
2. 符号约定与 CoastalDrive 轮系（以及 ISO 8855）完全一致：
   - 纵向滑移率 kappa = (R*omega - vx) / max(|vx|, v_min)：驱动 kappa > 0 -> Fx > 0，制动 kappa < 0 -> Fx < 0；
   - 侧偏角 alpha = atan2(vy, max(|vx|, v_min))：vy > 0（轮心向 +axle 侧滑）时产生反向恢复力 Fy < 0。
3. 附着系数缩放遵循 CarSim LMUX = LMUY = mu / PAC52_NOMINAL_MU 口径：
   - Pac52_101.par 在标称载荷 FZ0 = 4100 N 下，纵向峰值系数 PDX1 = 1.035、侧向峰值系数 |PDY1| = 0.900，
     固有纵横向各向异性比 μx/μy = 1.15，等效平均附着系数 PAC52_NOMINAL_MU = 0.9675；
   - 当路面设定标称附着系数 mu 时，按 mu_scale = mu / 0.9675 等比缩放纵横向附着，严格保持非圆包络、
     载荷敏感度（PDX2 / PDY2）及高滑移抱死掉力特性（-25.2%），并与 M2 独立 7-DOF 模型完全同源。
"""

from __future__ import annotations

import math

# 溯源：CarSim 8.02 `Tires/Pacejka52/Pac52_101.par`（175/70 R13，对称零偏移取核心力参数）
CARSIM_PAC52_101: dict[str, float] = {
    "FZ0": 4100.0,
    "LCX": 1.0,
    "PCX1": 1.62,
    "PDX1": 1.035,
    "PDX2": -0.0487,
    "PEX1": 0.5,
    "PEX2": -0.122,
    "PEX3": -0.063,
    "PEX4": 0.0,
    "PKX1": 19.4,
    "PKX2": -0.13,
    "PKX3": 0.171,
    "RBX1": 9.0,
    "RBX2": -8.75,
    "RCX1": 1.125,
    "REX1": 0.078,
    "REX2": -0.16,
    "RHX1": -0.03,
    "LCY": 1.0,
    "PCY1": 1.29,
    "PDY1": -0.9,
    "PDY2": 0.18,
    "PEY1": -1.07,
    "PEY2": 0.68,
    "PKY1": -12.95,
    "PKY2": 1.72,
    "RBY1": 6.38,
    "RBY2": 7.95,
    "RBY3": -0.06,
    "RCY1": 1.10,
    "REY1": 0.23,
    "REY2": 0.41,
    "RHY1": 0.0007,
    "RHY2": 0.024,
}

PAC52_NOMINAL_MU: float = 0.5 * (CARSIM_PAC52_101["PDX1"] + abs(CARSIM_PAC52_101["PDY1"]))  # 0.9675
PAC52_ANISOTROPY_RATIO: float = CARSIM_PAC52_101["PDX1"] / abs(CARSIM_PAC52_101["PDY1"])  # 1.15
VALID_TIRE_MODELS: tuple[str, ...] = ("isotropic_circle", "pacejka52")


def pacejka52_mu_scale(mu: float) -> float:
    """将路面标称附着系数 mu 映射为 Pacejka 5.2 的 LMUX/LMUY 缩放因子。"""
    return max(0.0, float(mu)) / PAC52_NOMINAL_MU


def pacejka52_peak_limits(
    normal_load: float,
    mu: float,
    params: dict[str, float] = CARSIM_PAC52_101,
) -> tuple[float, float]:
    """返回给定法向载荷与标称路面附着下的纵向/侧向峰值附着力 (Dx, Dy) [N]。"""
    if normal_load <= 1.0 or mu <= 0.0:
        return 0.0, 0.0
    fz = float(normal_load)
    fz0 = params["FZ0"]
    dfz = (fz - fz0) / fz0
    mu_scale = pacejka52_mu_scale(mu)
    mux = max(0.05, (params["PDX1"] + params["PDX2"] * dfz) * mu_scale)
    muy = max(0.05, (abs(params["PDY1"]) - params["PDY2"] * dfz) * mu_scale)
    return mux * fz, muy * fz


def pacejka52_stiffness(
    normal_load: float,
    params: dict[str, float] = CARSIM_PAC52_101,
) -> tuple[float, float]:
    """返回给定法向载荷下的零滑移纵向滑移刚度 Kx [N] 与侧偏刚度 Ky [N/rad]。"""
    if normal_load <= 1.0:
        return 0.0, 0.0
    fz = float(normal_load)
    fz0 = params["FZ0"]
    dfz = (fz - fz0) / fz0
    kx = fz * (params["PKX1"] + params["PKX2"] * dfz) * math.exp(params["PKX3"] * dfz)
    ky = abs(params["PKY1"]) * fz0 * math.sin(2.0 * math.atan(fz / max(params["PKY2"] * fz0, 1.0)))
    return max(0.0, kx), max(0.0, ky)


def pacejka52_combined(
    kappa: float,
    alpha_rad: float,
    normal_load: float,
    mu: float,
    params: dict[str, float] = CARSIM_PAC52_101,
    *,
    camber_offset: float = 0.0,
) -> tuple[float, float]:
    """标准 Pacejka Magic Formula 5.2 联合滑移轮胎力（Gxa / Gyk 加权函数）。"""
    if normal_load <= 1.0 or mu <= 0.0:
        return 0.0, 0.0

    fz = float(normal_load)
    fz0 = params["FZ0"]
    dfz = (fz - fz0) / fz0
    mu_scale = pacejka52_mu_scale(mu)

    # 1. 纯纵滑 Fx0
    cx = params["PCX1"] * params.get("LCX", 1.0)
    mux = max(0.05, (params["PDX1"] + params["PDX2"] * dfz) * mu_scale)
    dx = mux * fz
    kx = fz * (params["PKX1"] + params["PKX2"] * dfz) * math.exp(params["PKX3"] * dfz)
    bx = kx / max(cx * dx, 1e-6)
    sign_k = 1.0 if kappa >= 0.0 else -1.0
    ex = min(
        0.99,
        (params["PEX1"] + params["PEX2"] * dfz + params["PEX3"] * dfz * dfz)
        * (1.0 - params["PEX4"] * sign_k),
    )
    bxk = bx * kappa
    fx0 = dx * math.sin(cx * math.atan(bxk - ex * (bxk - math.atan(bxk))))

    # 2. 纯侧偏 Fy0（对称零偏移，保留 Pac52 实测刚度/曲率/载荷敏感度）
    cy = params["PCY1"] * params.get("LCY", 1.0)
    muy = max(0.05, (abs(params["PDY1"]) - params["PDY2"] * dfz) * mu_scale)
    dy = muy * fz
    ky_mag = abs(params["PKY1"]) * fz0 * math.sin(2.0 * math.atan(fz / max(params["PKY2"] * fz0, 1.0)))
    by = ky_mag / max(cy * dy, 1e-6)
    ey = min(0.99, params["PEY1"] + params["PEY2"] * dfz)
    tan_a = math.tan(max(-1.4, min(1.4, float(alpha_rad))))
    # 外倾推力（仅在开启悬架 K&C 且非零外倾刚度时生效，默认 camber_offset=0 与 Pac52 逐位一致）
    tan_a_eff = tan_a - (camber_offset / max(ky_mag, 1e-6) if camber_offset != 0.0 else 0.0)
    bya = by * tan_a_eff
    fy0 = -dy * math.sin(cy * math.atan(bya - ey * (bya - math.atan(bya))))

    # 3. 联合滑移加权函数 Gxa(alpha, kappa) 与 Gyk(kappa, alpha)
    bxa = params["RBX1"] * math.cos(math.atan(params["RBX2"] * kappa))
    cxa = params["RCX1"]
    exa = min(0.99, params["REX1"] + params["REX2"] * dfz)
    shxa = params["RHX1"]
    a_s = tan_a + shxa
    gxa_0 = math.cos(cxa * math.atan(bxa * shxa - exa * (bxa * shxa - math.atan(bxa * shxa))))
    gxa = math.cos(cxa * math.atan(bxa * a_s - exa * (bxa * a_s - math.atan(bxa * a_s)))) / max(gxa_0, 1e-6)
    gxa = max(0.0, min(1.0, gxa))

    byk = params["RBY1"] * math.cos(math.atan(params["RBY2"] * (tan_a - params["RBY3"])))
    cyk = params["RCY1"]
    eyk = min(0.99, params["REY1"] + params["REY2"] * dfz)
    shyk = params["RHY1"] + params["RHY2"] * dfz
    k_s = kappa + shyk
    gyk_0 = math.cos(cyk * math.atan(byk * shyk - eyk * (byk * shyk - math.atan(byk * shyk))))
    gyk = math.cos(cyk * math.atan(byk * k_s - eyk * (byk * k_s - math.atan(byk * k_s)))) / max(gyk_0, 1e-6)
    gyk = max(0.0, min(1.0, gyk))

    return fx0 * gxa, fy0 * gyk


def pacejka52_contact_force(
    force: tuple[float, float],
    previous: tuple[float, float],
    slip: tuple[float, float],
    denominator: float,
    rolling: bool,
    normal_load: float,
    mu: float,
    dt: float,
    stiffness: float,
    damping: float,
    params: dict[str, float] = CARSIM_PAC52_101,
    *,
    camber_offset: float = 0.0,
):
    """Pacejka 5.2 串联柔性接触区模型（与原生 tire_contact_force 同状态接口、同能量账）。"""
    impedance = stiffness * dt + damping
    rate_x = (force[0] - stiffness * previous[0]) / impedance
    rate_y = (force[1] - stiffness * previous[1]) / impedance
    deform_x = previous[0] + dt * rate_x
    deform_y = previous[1] + dt * rate_y
    patch_x = slip[0] - rate_x
    patch_y = slip[1] - rate_y
    kappa = patch_x / denominator
    alpha = math.atan2(-patch_y, denominator)

    if rolling:
        target = pacejka52_combined(
            kappa, alpha, normal_load, mu, params, camber_offset=camber_offset
        )
        mode = "compliant-rolling"
    else:
        dx, dy = pacejka52_peak_limits(normal_load, mu, params)
        if dx <= 0.0 or dy <= 0.0:
            target = (0.0, 0.0)
            mode = "compliant-sticking"
        else:
            trial_x = stiffness * previous[0] + impedance * slip[0]
            trial_y = stiffness * previous[1] + impedance * slip[1]
            ell_norm = math.hypot(trial_x / dx, trial_y / dy)
            if ell_norm <= 1.0:
                target = (trial_x, trial_y)
                mode = "compliant-sticking"
            else:
                target = (trial_x / ell_norm, trial_y / ell_norm)
                mode = "compliant-sliding"

    return (
        target,
        (deform_x, deform_y),
        (rate_x, rate_y),
        (patch_x, patch_y),
        kappa,
        alpha,
        mode,
    )


def pacejka52_contact_jacobian(
    force: tuple[float, float],
    previous: tuple[float, float],
    slip: tuple[float, float],
    slip_jacobian: tuple[tuple[float, float], tuple[float, float]],
    denominator: float,
    denominator_gradient: tuple[float, float],
    rolling: bool,
    normal_load: float,
    mu: float,
    dt: float,
    stiffness: float,
    damping: float,
    params: dict[str, float] = CARSIM_PAC52_101,
    *,
    camber_offset: float = 0.0,
) -> tuple[tuple[float, float], tuple[float, float]]:
    """计算 Pacejka 5.2 柔性接触目标力对 (Fx, Fy) 的 2x2 雅可比 ∂target/∂force。"""
    impedance = stiffness * dt + damping
    rate_x = (force[0] - stiffness * previous[0]) / impedance
    rate_y = (force[1] - stiffness * previous[1]) / impedance
    patch_x = slip[0] - rate_x
    patch_y = slip[1] - rate_y

    if rolling:
        if normal_load <= 1.0 or mu <= 0.0:
            return ((0.0, 0.0), (0.0, 0.0))
        kappa = patch_x / denominator
        alpha = math.atan2(-patch_y, denominator)
        # 1. ∂(patch_x, patch_y) / ∂(Fx, Fy)
        dpx_dfx = slip_jacobian[0][0] - 1.0 / impedance
        dpx_dfy = slip_jacobian[0][1]
        dpy_dfx = slip_jacobian[1][0]
        dpy_dfy = slip_jacobian[1][1] - 1.0 / impedance
        # 2. ∂(kappa, alpha) / ∂(Fx, Fy)
        inv_den = 1.0 / denominator
        inv_den2 = inv_den * inv_den
        dk_dfx = (dpx_dfx * denominator - patch_x * denominator_gradient[0]) * inv_den2
        dk_dfy = (dpx_dfy * denominator - patch_x * denominator_gradient[1]) * inv_den2
        r2 = denominator * denominator + patch_y * patch_y
        da_dfx = (-dpy_dfx * denominator + patch_y * denominator_gradient[0]) / r2
        da_dfy = (-dpy_dfy * denominator + patch_y * denominator_gradient[1]) / r2
        # 3. ∂(Fx_mf, Fy_mf) / ∂(kappa, alpha) 采用高精度中心差分（步长 1e-6）
        hk = 1e-6
        ha = 1e-6
        fx_kp, fy_kp = pacejka52_combined(kappa + hk, alpha, normal_load, mu, params, camber_offset=camber_offset)
        fx_km, fy_km = pacejka52_combined(kappa - hk, alpha, normal_load, mu, params, camber_offset=camber_offset)
        fx_ap, fy_ap = pacejka52_combined(kappa, alpha + ha, normal_load, mu, params, camber_offset=camber_offset)
        fx_am, fy_am = pacejka52_combined(kappa, alpha - ha, normal_load, mu, params, camber_offset=camber_offset)
        dfx_dk = (fx_kp - fx_km) / (2.0 * hk)
        dfy_dk = (fy_kp - fy_km) / (2.0 * hk)
        dfx_da = (fx_ap - fx_am) / (2.0 * ha)
        dfy_da = (fy_ap - fy_am) / (2.0 * ha)
        return (
            (dfx_dk * dk_dfx + dfx_da * da_dfx, dfx_dk * dk_dfy + dfx_da * da_dfy),
            (dfy_dk * dk_dfx + dfy_da * da_dfx, dfy_dk * dk_dfy + dfy_da * da_dfy),
        )

    # 低速静止/椭圆滑动分支
    dx, dy = pacejka52_peak_limits(normal_load, mu, params)
    if dx <= 0.0 or dy <= 0.0:
        return ((0.0, 0.0), (0.0, 0.0))
    trial_x = stiffness * previous[0] + impedance * slip[0]
    trial_y = stiffness * previous[1] + impedance * slip[1]
    dtrial = (
        (impedance * slip_jacobian[0][0], impedance * slip_jacobian[0][1]),
        (impedance * slip_jacobian[1][0], impedance * slip_jacobian[1][1]),
    )
    ux = trial_x / dx
    uy = trial_y / dy
    ell_norm = math.hypot(ux, uy)
    if ell_norm <= 1.0:
        return dtrial
    # target = trial / ell_norm -> d(target)/d(trial)
    inv_n = 1.0 / ell_norm
    inv_n3 = inv_n * inv_n * inv_n
    # ∂target_x/∂trial_x = 1/n - (trial_x * ux / dx) / n^3 = 1/n - ux^2 / n^3 = uy^2 / n^3
    p00 = (uy * uy) * inv_n3
    p01 = -(trial_x * uy / dy) * inv_n3
    p10 = -(trial_y * ux / dx) * inv_n3
    p11 = (ux * ux) * inv_n3
    return (
        (p00 * dtrial[0][0] + p01 * dtrial[1][0], p00 * dtrial[0][1] + p01 * dtrial[1][1]),
        (p10 * dtrial[0][0] + p11 * dtrial[1][0], p10 * dtrial[0][1] + p11 * dtrial[1][1]),
    )
