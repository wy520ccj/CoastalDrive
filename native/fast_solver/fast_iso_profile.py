"""Numerical ISO profile generator from CoastalDrive iso_ride, usable without Panda3D."""
import math

import numpy as np

ISO_ROAD_CLASSES = {
    "A": 16e-6,
    "B": 64e-6,
    "C": 256e-6,
    "D": 1024e-6,
}
_N0 = 0.1
_WAVINESS = 2.0
_N_MIN = 0.011
_N_MAX = 2.83
_HARMONIC_BANDS = 256


def generate_iso_road_profile(
    *,
    road_class: str = "C",
    length_m: float = 260.0,
    dx_m: float = 0.08,
    seed: int = 0,
    flat_lead_m: float = 10.0,
    track_coherence: float = 0.85,
) -> dict:
    """合成满足 ISO 8608 空间功率谱 Gq(n)=Gq(n0)*(n/n0)^(-2) 的左右轮迹高程剖面。"""
    key = str(road_class).upper()
    if key not in ISO_ROAD_CLASSES:
        raise ValueError(f"未知 ISO 路面等级：{road_class}，须为 A/B/C/D")
    if length_m <= flat_lead_m or dx_m <= 0.0:
        raise ValueError("路面长度须大于平直引导段且采样步距须为正")

    gq_n0 = ISO_ROAD_CLASSES[key]
    rho = float(np.clip(track_coherence, 0.0, 1.0))

    # 对数等比划分频率带，使低频陡峭段 1/n² 积分与理论方差高度一致。
    edges = np.geomspace(_N_MIN, _N_MAX, _HARMONIC_BANDS + 1)
    dn = np.diff(edges)
    nk = np.sqrt(edges[:-1] * edges[1:])
    gq = gq_n0 * (nk / _N0) ** (-_WAVINESS)
    amps = np.sqrt(2.0 * gq * dn)
    theoretical_rms = float(np.sqrt(np.sum(gq * dn)))

    rng = np.random.default_rng(int(seed))
    phase1 = rng.uniform(0.0, 2.0 * math.pi, size=_HARMONIC_BANDS)
    phase2 = rng.uniform(0.0, 2.0 * math.pi, size=_HARMONIC_BANDS)

    count = math.floor(length_m / dx_m) + 1
    y_m = np.arange(count, dtype=float) * dx_m
    arg = 2.0 * math.pi * nk[:, None] * y_m[None, :]
    q1 = np.sum(amps[:, None] * np.cos(arg + phase1[:, None]), axis=0)
    q2 = np.sum(amps[:, None] * np.cos(arg + phase2[:, None]), axis=0)

    q_left = q1
    q_right = rho * q1 + math.sqrt(max(0.0, 1.0 - rho * rho)) * q2

    # 起点前 4 m 严格为 0.0，保证 settle_initial 与初速赋予处于完美水平面。
    lead_end = max(4.0, float(flat_lead_m))
    ramp = np.ones_like(y_m)
    ramp[y_m <= 4.0] = 0.0
    trans = (y_m > 4.0) & (y_m < lead_end)
    if lead_end > 4.0 and np.any(trans):
        ramp[trans] = 0.5 * (1.0 - np.cos(math.pi * (y_m[trans] - 4.0) / (lead_end - 4.0)))

    z_left = q_left * ramp
    z_right = q_right * ramp
    eval_mask = y_m >= lead_end
    measured_left_rms = float(np.sqrt(np.mean((z_left[eval_mask] - np.mean(z_left[eval_mask])) ** 2)))
    measured_right_rms = float(np.sqrt(np.mean((z_right[eval_mask] - np.mean(z_right[eval_mask])) ** 2)))

    return {
        "road_class": key,
        "gq_n0": gq_n0,
        "length_m": float(y_m[-1]),
        "dx_m": float(dx_m),
        "flat_lead_m": lead_end,
        "track_coherence": rho,
        "seed": int(seed),
        "y_m": y_m,
        "z_left_m": z_left,
        "z_right_m": z_right,
        "ramp": ramp,
        "theoretical_rms_m": theoretical_rms,
        "measured_left_rms_m": measured_left_rms,
        "measured_right_rms_m": measured_right_rms,
    }
