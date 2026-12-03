"""波形客观 V&V 评分器测试（ISO/TS 18571 风格、Sprague & Geers、Theil U1）。"""

from __future__ import annotations

import math

import numpy as np
import pytest

from vv_metrics import (
    compare_record_waveforms,
    iso_ts_18571_score,
    sprague_geers,
    theil_u1,
    waveform_vv_summary,
)


def test_identical_waveforms_achieve_perfect_scores():
    t = np.linspace(0.0, 4.0, 481)
    ref = 2.5 * np.sin(2.0 * math.pi * 0.7 * t) * np.exp(-0.25 * t)
    summary = waveform_vv_summary(ref, ref)
    assert summary["rmse"] == pytest.approx(0.0, abs=1e-12)
    assert summary["iso_18571"]["score"] == pytest.approx(1.0, abs=1e-12)
    assert summary["iso_18571"]["grade"] == "excellent"
    assert summary["iso_18571"]["shift_samples"] == 0
    assert summary["sprague_geers"]["combined_error"] == pytest.approx(0.0, abs=1e-12)
    assert summary["theil_u1"]["u1"] == pytest.approx(0.0, abs=1e-12)


def test_amplitude_scaling_and_phase_lag_degrade_expected_components():
    t = np.linspace(0.0, 5.0, 601)
    ref = np.sin(2.0 * math.pi * 0.5 * t)
    scaled = 1.25 * ref
    sg_scale = sprague_geers(ref, scaled)
    assert sg_scale["magnitude_error"] == pytest.approx(0.25, abs=1e-3)
    assert sg_scale["phase_error"] == pytest.approx(0.0, abs=1e-3)

    # 引入 12 拍（0.1 s）纯滞后
    lagged = np.concatenate([np.zeros(12), ref[:-12]])
    iso_lag = iso_ts_18571_score(ref, lagged)
    assert iso_lag["shift_samples"] == 12
    assert iso_lag["phase"] < 0.95
    assert iso_lag["score"] < 0.95


def test_theil_u1_decomposition_sums_to_one_and_identifies_bias():
    t = np.linspace(0.0, 2.0, 241)
    ref = np.sin(2.0 * math.pi * t)
    biased = ref + 0.5
    res = theil_u1(ref, biased)
    assert res["u1"] > 0.1
    assert res["bias_proportion"] == pytest.approx(1.0, abs=1e-9)
    assert res["variance_proportion"] == pytest.approx(0.0, abs=1e-9)
    assert res["covariance_proportion"] == pytest.approx(0.0, abs=1e-9)

    mixed = 1.3 * np.sin(2.0 * math.pi * t + 0.25) + 0.2
    res2 = theil_u1(ref, mixed)
    total = res2["bias_proportion"] + res2["variance_proportion"] + res2["covariance_proportion"]
    assert total == pytest.approx(1.0, abs=1e-9)
    assert 0.0 < res2["u1"] < 1.0


def test_compare_record_waveforms_skips_flat_zero_channels():
    rows_a = [{"speed": 80.0 - 0.1 * i, "ax": -3.0, "ay": 0.0, "yaw": 0.0} for i in range(60)]
    rows_b = [{"speed": 80.0 - 0.105 * i, "ax": -3.15, "ay": 0.0, "yaw": 0.0} for i in range(60)]
    result = compare_record_waveforms(rows_a, rows_b)
    assert result["available"] is True
    assert set(result["channels"]) == {"speed", "ax"}
    assert result["mean_iso_18571"] > 0.85
    assert result["mean_grade"] in ("good", "excellent")


def test_zero_signals_and_short_inputs_handled_cleanly():
    zeros = np.zeros(20)
    assert iso_ts_18571_score(zeros, zeros)["score"] == 1.0
    assert sprague_geers(zeros, zeros)["combined_error"] == 0.0
    assert theil_u1(zeros, zeros)["u1"] == 0.0
    with pytest.raises(ValueError, match="有效采样点"):
        iso_ts_18571_score([1.0], [1.0])
