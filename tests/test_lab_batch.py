"""标准工况工程评价、A/B 波形 V&V 导出与无头批处理 CLI 集成测试。"""

from __future__ import annotations

import json
import math
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
TOOLS_PHYSICS = ROOT / "tools" / "physics"
if str(TOOLS_PHYSICS) not in sys.path:
    sys.path.insert(0, str(TOOLS_PHYSICS))

import lab_batch

from lab_experiment import ENGINEERING_PRESETS, LabExperiment, LabOptions
from lab_fast_backend import fast_backend_available
from lab_game_comparison import reference_vehicle
from lab_metrics import engineering_analysis, standard_maneuver_analysis
from lab_records import LabRecord, export_record

pytestmark = pytest.mark.skipif(not fast_backend_available(), reason="fast_engine.dll not built")


def _run_analysis(maneuver: str, **overrides):
    opts = LabOptions(maneuver=maneuver, **(ENGINEERING_PRESETS[maneuver] | overrides))
    run = LabExperiment(opts, backend="fast_cpp")
    try:
        while not run.done:
            run.step()
        summary = run.summary()
        analysis = engineering_analysis(
            run.samples, run.snapshots, summary["options"], summary["reason"], config=run.config
        )
        return LabRecord.from_run(run), analysis
    finally:
        run.close()


def _metric_map(analysis: dict) -> dict[str, float | None]:
    return {item["key"]: item["value"] for item in analysis["standard"]["metrics"]}


def test_standard_metrics_accel_and_coastdown_accuracy():
    _, accel_an = _run_analysis("full_throttle_accel")
    m_acc = _metric_map(accel_an)
    assert accel_an["standard"]["verdict"] == "DONE"
    assert 3.0 < m_acc["std.accel_0_60"] < 7.0
    assert 7.0 < m_acc["std.accel_0_100"] < 14.0
    assert m_acc["std.accel_peak_ax"] > 3.5
    assert m_acc["std.accel_theory_delta"] is not None

    _, coast_an = _run_analysis("coastdown", duration=20.0)
    m_cst = _metric_map(coast_an)
    assert coast_an["standard"]["verdict"] == "DONE"
    assert m_cst["std.coast_fit_r2"] > 0.98
    assert abs(m_cst["std.coast_crr_err_pct"]) < 15.0
    assert abs(m_cst["std.coast_cda_err_pct"]) < 15.0


def test_standard_metrics_swd_moose_chirp_fishhook():
    _, swd_an = _run_analysis("sine_with_dwell", steering_deg=5.0, esc_enabled=True)
    m_swd = _metric_map(swd_an)
    assert swd_an["standard"]["verdict"] in ("PASS", "FAIL")
    assert m_swd["std.swd_peak_yaw"] > 0.2
    assert m_swd["std.swd_yaw_ratio_100"] is not None
    assert m_swd["std.swd_yaw_ratio_175"] is not None
    assert m_swd["std.swd_lat_disp_107"] is not None

    moose, moose_an = _run_analysis("iso_3888_2", speed_kph=60.0)
    m_moose = _metric_map(moose_an)
    assert moose_an["standard"]["verdict"] == "PASS"
    assert m_moose["std.moose_hit_count"] == 0.0
    assert m_moose["std.moose_min_clearance"] > 0.0
    assert moose.metadata["summary"]["reason"] == "corridor_finished"
    assert reference_vehicle(moose).design_id == "reference-rwd"

    _, chirp_an = _run_analysis("chirp_steer", duration=10.0)
    m_ch = _metric_map(chirp_an)
    assert m_ch["std.chirp_dc_yaw_gain"] > 1.0
    assert m_ch["std.chirp_peak_yaw_gain"] >= m_ch["std.chirp_dc_yaw_gain"]
    assert m_ch["std.chirp_mean_coherence"] > 0.75
    assert len(chirp_an["standard"]["bode"]["freq_hz"]) >= 10

    _, fh_an = _run_analysis("fishhook")
    m_fh = _metric_map(fh_an)
    assert fh_an["standard"]["verdict"] == "PASS"
    assert m_fh["std.fishhook_counter_time"] is not None
    assert m_fh["std.fishhook_peak_roll"] > 1.0
    assert 0.0 < m_fh["std.fishhook_peak_ltr"] <= 1.0
    assert m_fh["std.fishhook_wheel_lift"] == 0.0


def test_chirp_above_cutoff_throughout_band_has_no_measured_bandwidth():
    f0, f1, duration = .1, 3.5, 14
    rows = []
    for tick in range(120 * duration + 1):
        time = tick / 120
        phase = math.tau * (f0 * time + .5 * (f1 - f0) * time**2 / duration)
        steer_deg = 3. * math.sin(phase)
        rows.append({"time": time, "steering": steer_deg, "yaw": -2. * math.radians(steer_deg)})
    analysis = standard_maneuver_analysis(
        rows, (), {"maneuver": "chirp_steer", "onset": 0., "sine_freq_hz": f0, "chirp_end_hz": f1},
        "time_limit", None,
    )
    metrics = _metric_map({"standard": analysis})
    assert metrics["std.chirp_dc_yaw_gain"] == pytest.approx(2.)
    assert metrics["std.chirp_bw_3db_hz"] is None
    assert "未测得 −3 dB 截止频率" in analysis["notes"]


def test_export_record_writes_waveform_vv_and_standard_report(tmp_path):
    rec_a, _ = _run_analysis("sine_with_dwell", steering_deg=6.0, esc_enabled=False)
    rec_b, _ = _run_analysis("sine_with_dwell", steering_deg=6.0, esc_enabled=True)
    report_path = export_record(rec_b, tmp_path / "ab_swd", baseline=rec_a)
    html_text = report_path.read_text(encoding="utf-8")
    assert "标准工况 / 动力性评价" in html_text
    assert "A/B 波形客观 V&amp;V 评分" in html_text
    comparison = json.loads((tmp_path / "ab_swd" / "comparison.json").read_text(encoding="utf-8"))
    vv = comparison["waveform_vv"]
    assert vv["available"] is True
    assert "yaw" in vv["channels"]
    assert 0.0 <= vv["mean_iso_18571"] <= 1.0


def test_lab_batch_cli_runs_manifest_and_generates_plots(tmp_path):
    manifest = {
        "title": "微型批量回归矩阵",
        "cases": [
            {"id": "rwd_moose_60", "vehicle_id": "reference-rwd", "maneuver": "iso_3888_2", "speed_kph": 60.0, "duration": 7.0},
            {"id": "rwd_chirp", "vehicle_id": "reference-rwd", "maneuver": "chirp_steer", "speed_kph": 80.0, "duration": 8.0},
            {"id": "rwd_swd", "vehicle_id": "reference-rwd", "maneuver": "sine_with_dwell", "speed_kph": 80.0, "steering_deg": 6.0, "duration": 4.5},
        ],
    }
    manifest_path = tmp_path / "manifest.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    out_dir = tmp_path / "out"
    rc = lab_batch.main(["--manifest", str(manifest_path), "--output", str(out_dir), "--plots"])
    assert rc == 0
    assert (out_dir / "summary.csv").is_file()
    assert (out_dir / "summary.json").is_file()
    assert (out_dir / "report.md").is_file()
    assert (out_dir / "diagnostics_gg_beta_r.png").is_file()
    assert (out_dir / "diagnostics_chirp_bode.png").is_file()
    md_text = (out_dir / "report.md").read_text(encoding="utf-8")
    assert "•" not in md_text
    assert "rwd_moose_60" in md_text
    assert "PASS" in md_text
