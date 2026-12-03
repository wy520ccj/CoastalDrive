"""车辆动力学波形客观验证评分（ISO/TS 18571 风格、Sprague & Geers、Theil U1）。

纯 NumPy 实现，零额外重依赖，用于试验台 A/B 波形对比、双后端对齐核查及批量研究报告导出。
"""

from __future__ import annotations

import math

import numpy as np

DEFAULT_VV_CHANNELS = ("speed", "ax", "ay", "yaw", "beta", "steering")


def _as_1d_pair(reference, candidate) -> tuple[np.ndarray, np.ndarray]:
    ref = np.asarray(reference, dtype=np.float64).ravel()
    cand = np.asarray(candidate, dtype=np.float64).ravel()
    n = min(ref.size, cand.size)
    if n < 2:
        raise ValueError("波形对比至少需要 2 个有效采样点")
    ref = ref[:n]
    cand = cand[:n]
    mask = np.isfinite(ref) & np.isfinite(cand)
    ref = ref[mask]
    cand = cand[mask]
    if ref.size < 2:
        raise ValueError("去除非有限值后有效采样点不足 2 个")
    return ref, cand


def _iso_grade(score: float) -> str:
    if score >= 0.94:
        return "excellent"
    if score >= 0.80:
        return "good"
    if score >= 0.58:
        return "fair"
    return "poor"


def iso_ts_18571_score(
    reference,
    candidate,
    *,
    inner_corridor: float = 0.05,
    outer_corridor: float = 0.50,
    max_phase_fraction: float = 0.20,
    k_corridor: float = 2.0,
    k_phase: float = 1.0,
    k_magnitude: float = 1.0,
    k_slope: float = 1.0,
) -> dict:
    """计算 ISO/TS 18571 风格四分量加权波形相似度（0.4C + 0.2P + 0.2M + 0.2S）。

    说明：
    - 当参考曲线近似恒零（max|ref| < 1e-9）时，按绝对误差容限判定，避免除零。
    - 幅值分 M 与斜率分 S 在经互相关对齐最优滞后后的公共区间上计算。
    """
    ref, cand = _as_1d_pair(reference, candidate)
    n = ref.size
    peak_ref = float(np.max(np.abs(ref)))
    peak_cand = float(np.max(np.abs(cand)))
    diff_abs = np.abs(cand - ref)

    if peak_ref < 1e-9:
        if peak_cand < 1e-9:
            return {
                "score": 1.0,
                "grade": "excellent",
                "corridor": 1.0,
                "phase": 1.0,
                "magnitude": 1.0,
                "slope": 1.0,
                "shift_samples": 0,
                "samples": int(n),
            }
        # 参考恒零但候选非零，退化为保守低分
        err = min(1.0, peak_cand / max(peak_cand + 1.0, 1.0))
        val = max(0.0, 1.0 - err)
        return {
            "score": float(val),
            "grade": _iso_grade(val),
            "corridor": float(val),
            "phase": 1.0,
            "magnitude": float(val),
            "slope": float(val),
            "shift_samples": 0,
            "samples": int(n),
        }

    # 1. 走廊评分 C
    a0 = inner_corridor * peak_ref
    b0 = outer_corridor * peak_ref
    c_arr = np.zeros(n, dtype=np.float64)
    inside = diff_abs <= a0
    c_arr[inside] = 1.0
    mid = (~inside) & (diff_abs < b0)
    if np.any(mid):
        c_arr[mid] = ((b0 - diff_abs[mid]) / (b0 - a0)) ** k_corridor
    corridor = float(np.mean(c_arr))

    # 2. 相位评分 P（在 ±max_shift 范围内搜寻最大归一化互相关）
    max_shift = max(1, math.floor(max_phase_fraction * n))
    max_shift = min(max_shift, n - 2)
    best_shift = 0
    best_corr = -math.inf
    for shift in range(-max_shift, max_shift + 1):
        if shift >= 0:
            r_seg = ref[: n - shift]
            c_seg = cand[shift:]
        else:
            r_seg = ref[-shift:]
            c_seg = cand[: n + shift]
        denom = math.sqrt(float(np.dot(r_seg, r_seg) * np.dot(c_seg, c_seg)))
        if denom > 1e-18:
            corr = float(np.dot(r_seg, c_seg)) / denom
        else:
            corr = 1.0 if float(np.max(np.abs(r_seg - c_seg))) < 1e-12 else 0.0
        # 相同相关性优先更小滞后量
        if corr > best_corr + 1e-12 or (abs(corr - best_corr) <= 1e-12 and abs(shift) < abs(best_shift)):
            best_corr = corr
            best_shift = shift

    if best_shift >= 0:
        r_al = ref[: n - best_shift]
        c_al = cand[best_shift:]
    else:
        r_al = ref[-best_shift:]
        c_al = cand[: n + best_shift]

    phase = float(max(0.0, 1.0 - abs(best_shift) / max(1, max_shift)) ** k_phase)
    if best_corr < 0.0:
        phase = 0.0

    # 3. 幅值评分 M（对齐后归一化 L1 幅值误差）
    ref_l1 = float(np.sum(np.abs(r_al)))
    if ref_l1 > 1e-12:
        mag_err = float(np.sum(np.abs(c_al - r_al))) / ref_l1
    else:
        mag_err = 0.0
    magnitude = float(max(0.0, 1.0 - mag_err) ** k_magnitude) if mag_err < 1.0 else 0.0

    # 4. 斜率评分 S（对齐后中心差分导数归一化误差）
    if r_al.size >= 3:
        dr = np.gradient(r_al)
        dc = np.gradient(c_al)
        dr_l1 = float(np.sum(np.abs(dr)))
        if dr_l1 > 1e-12:
            slope_err = float(np.sum(np.abs(dc - dr))) / dr_l1
            slope = float(max(0.0, 1.0 - slope_err) ** k_slope) if slope_err < 1.0 else 0.0
        else:
            slope = 1.0 if float(np.sum(np.abs(dc))) < 1e-12 else 0.0
    else:
        slope = magnitude

    total = float(0.4 * corridor + 0.2 * phase + 0.2 * magnitude + 0.2 * slope)
    return {
        "score": total,
        "grade": _iso_grade(total),
        "corridor": corridor,
        "phase": phase,
        "magnitude": magnitude,
        "slope": slope,
        "shift_samples": int(best_shift),
        "samples": int(n),
    }


def sprague_geers(reference, candidate) -> dict:
    """计算 Sprague & Geers (2004) 幅值误差 M、相位误差 P 与综合误差 C（越接近 0 越一致）。"""
    ref, cand = _as_1d_pair(reference, candidate)
    v_rr = float(np.mean(ref * ref))
    v_cc = float(np.mean(cand * cand))
    v_rc = float(np.mean(ref * cand))
    if v_rr <= 1e-18 and v_cc <= 1e-18:
        return {"magnitude_error": 0.0, "phase_error": 0.0, "combined_error": 0.0}
    if v_rr <= 1e-18 or v_cc <= 1e-18:
        return {"magnitude_error": 1.0, "phase_error": 0.5, "combined_error": math.hypot(1.0, 0.5)}
    mag_err = math.sqrt(v_cc / v_rr) - 1.0
    cos_val = max(-1.0, min(1.0, v_rc / math.sqrt(v_rr * v_cc)))
    phase_err = math.acos(cos_val) / math.pi
    combined = math.hypot(mag_err, phase_err)
    return {
        "magnitude_error": float(mag_err),
        "phase_error": float(phase_err),
        "combined_error": float(combined),
    }


def theil_u1(reference, candidate) -> dict:
    """计算 Theil 不等系数 U1 及误差归因分解（U^M 均值偏置、U^S 方差缩放、U^C 协方差/相位）。"""
    ref, cand = _as_1d_pair(reference, candidate)
    diff = cand - ref
    mse = float(np.mean(diff * diff))
    rmse = math.sqrt(mse)
    denom = math.sqrt(float(np.mean(ref * ref))) + math.sqrt(float(np.mean(cand * cand)))
    u1 = 0.0 if denom <= 1e-18 else rmse / denom

    if mse <= 1e-18:
        return {
            "u1": 0.0,
            "bias_proportion": 0.0,
            "variance_proportion": 0.0,
            "covariance_proportion": 0.0,
        }
    mean_r = float(np.mean(ref))
    mean_c = float(np.mean(cand))
    std_r = float(np.std(ref))
    std_c = float(np.std(cand))
    bias_prop = ((mean_c - mean_r) ** 2) / mse
    var_prop = ((std_c - std_r) ** 2) / mse
    cov_prop = max(0.0, 1.0 - bias_prop - var_prop)
    return {
        "u1": float(u1),
        "bias_proportion": float(bias_prop),
        "variance_proportion": float(var_prop),
        "covariance_proportion": float(cov_prop),
    }


def waveform_vv_summary(reference, candidate) -> dict:
    """汇总单通道完整波形客观验证指标（ISO/TS 18571 + Sprague & Geers + Theil U1 + 经典误差）。"""
    ref, cand = _as_1d_pair(reference, candidate)
    diff = cand - ref
    return {
        "samples": int(ref.size),
        "rmse": float(math.sqrt(float(np.mean(diff * diff)))),
        "mae": float(np.mean(np.abs(diff))),
        "max_abs_error": float(np.max(np.abs(diff))),
        "iso_18571": iso_ts_18571_score(ref, cand),
        "sprague_geers": sprague_geers(ref, cand),
        "theil_u1": theil_u1(ref, cand),
    }


def compare_record_waveforms(
    baseline_samples,
    candidate_samples,
    *,
    channels: tuple[str, ...] = DEFAULT_VV_CHANNELS,
) -> dict:
    """对两条 120 Hz 试验采样序列按重叠时长执行多通道波形 V&V 评估。"""
    n = min(len(baseline_samples), len(candidate_samples))
    if n < 2:
        return {"available": False, "reason": "重叠采样点不足", "channels": {}, "mean_iso_18571": None}
    per_channel = {}
    scores = []
    for key in channels:
        if key not in baseline_samples[0] or key not in candidate_samples[0]:
            continue
        pairs = [
            (float(baseline_samples[i][key]), float(candidate_samples[i][key]))
            for i in range(n)
            if baseline_samples[i].get(key) is not None and candidate_samples[i].get(key) is not None
        ]
        if len(pairs) < 2:
            continue
        ref_arr = np.array([p[0] for p in pairs], dtype=np.float64)
        cand_arr = np.array([p[1] for p in pairs], dtype=np.float64)
        # 跳过双方均恒零的无激励通道，避免拉高/稀释平均分
        if float(np.max(np.abs(ref_arr))) < 1e-6 and float(np.max(np.abs(cand_arr))) < 1e-6:
            continue
        summary = waveform_vv_summary(ref_arr, cand_arr)
        per_channel[key] = summary
        scores.append(summary["iso_18571"]["score"])
    mean_score = float(sum(scores) / len(scores)) if scores else None
    return {
        "available": bool(per_channel),
        "overlap_samples": int(n),
        "mean_iso_18571": mean_score,
        "mean_grade": None if mean_score is None else _iso_grade(mean_score),
        "channels": per_channel,
    }
