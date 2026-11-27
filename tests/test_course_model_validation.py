"""课程 P0：六项基础模型校核与步长敏感性脚本测试。"""

import math
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "tools/physics") not in sys.path:
    sys.path.insert(0, str(ROOT / "tools/physics"))

import course_model_validation as cmv


def test_independent_analytical_formulas_satisfy_textbook_identities():
    _, cfg, _ = cmv.resolve_course_vehicle("reference-rwd")
    # 独立载荷转移守恒：前轴 + 后轴 = mg
    fz_f, fz_r = cmv.independent_longitudinal_load_transfer(
        cfg.mass, cfg.wheelbase, cfg.front_weight_share, cfg.center_of_mass_height, 5.0
    )
    assert fz_f + fz_r == pytest.approx(cfg.mass * cmv.G, rel=1e-12)
    assert fz_f > fz_r

    # 静态侧翻阈值 ay = g * B / (2*hg) 时，外侧减内侧轮荷恰好等于 mg
    mean_track = 0.5 * sum(cfg.wheel_track_widths)
    ay_rollover = cmv.G * mean_track / (2.0 * cfg.center_of_mass_height)
    diff = cmv.independent_lateral_load_transfer_diff(
        cfg.mass, cfg.center_of_mass_height, mean_track, ay_rollover
    )
    assert diff == pytest.approx(cfg.mass * cmv.G, rel=1e-12)

    # 独立 2-DOF 对称前后刚度与 50/50 质心应给出中性转向 K=0
    th = cmv.independent_2dof_steady_circle(20.0, 80.0, cfg)
    assert math.isfinite(th["K_2dof_deg_per_g"])
    assert th["yaw_rate_kin_radps"] == pytest.approx(20.0 / 80.0)


@pytest.mark.parametrize("vehicle_id", ("reference-rwd", "gr86-2022-kc-calibrated"))
def test_tire_checks_satisfy_symmetry_theory_and_friction_circle(vehicle_id):
    _, cfg, _ = cmv.resolve_course_vehicle(vehicle_id)
    c1 = cmv.check_pure_longitudinal(cfg)
    assert c1["internal_consistency"]["max_odd_symmetry_err_N"] < 1e-9
    assert c1["internal_consistency"]["max_envelope_ratio"] <= 1.0 + 1e-12
    assert c1["internal_consistency"]["sublinear_load_sensitivity_holds"]
    assert c1["independent_theory"]["max_curve_abs_err_N"] < 1e-8
    for row in c1["independent_theory"]["small_slip_stiffness_checks"]:
        assert row["rel_err"] < 1e-4

    c2 = cmv.check_pure_lateral(cfg)
    assert c2["internal_consistency"]["max_odd_symmetry_err_N"] < 1e-9
    assert c2["internal_consistency"]["max_envelope_ratio"] <= 1.0 + 1e-12
    assert c2["independent_theory"]["max_curve_abs_err_N"] < 1e-8
    for row in c2["independent_theory"]["small_angle_stiffness_checks"]:
        assert row["rel_err"] < 1e-4

    c3 = cmv.check_combined_slip(cfg)
    assert c3["internal_consistency"]["within_friction_circle"]
    # 车轮抱死（κ=-1）相对自由滚动（κ=0）在 6° 侧偏角下侧向力应大幅丧失
    mech = c3["mechanism_alpha6deg_lateral_collapse"]
    assert mech["kappa_-1.00"]["fy_retention_ratio"] < 0.25
    assert mech["kappa_-0.08"]["fy_retention_ratio"] > mech["kappa_-1.00"]["fy_retention_ratio"]


def test_vehicle_validation_and_step_sensitivity_end_to_end(tmp_path):
    summary = cmv.run_validation(
        vehicles=("reference-rwd",),
        out_dir=tmp_path,
        substeps_list=(1, 2, 4),
        save_plots=True,
    )
    assert (tmp_path / "validation_summary.json").is_file()
    assert (tmp_path / "step_sensitivity.csv").is_file()
    assert (tmp_path / "reference-rwd/01_tire_checks.png").is_file()
    assert (tmp_path / "reference-rwd/02_vehicle_checks.png").is_file()
    assert (tmp_path / "reference-rwd/03_step_sensitivity.png").is_file()

    rep = summary["vehicles"]["reference-rwd"]
    # 纵横向载荷转移与独立解析公式误差处于合理准静态范围，且总轮荷守恒
    lb = rep["check4_load_transfer"]["longitudinal_braking"]
    lc = rep["check4_load_transfer"]["lateral_steady_circle"]
    assert 0.98 <= lb["total_load_over_mg"] <= 1.02
    assert lb["fz_front_rel_err"] < 0.05
    assert 0.98 <= lc["total_load_over_mg"] <= 1.02
    assert lc["rel_err"] < 0.08

    # 直线制动：附着越低距离越长，且所有工况正常停稳
    sb = rep["check5_straight_braking"]["matrix_80kph"]
    assert all(row["reason"] == "stopped" for row in sb)
    d_mu03 = next(r["stopping_distance_m"] for r in sb if r["mu"] == 0.3 and r["abs_enabled"])
    d_mu09 = next(r["stopping_distance_m"] for r in sb if r["mu"] == 0.9 and r["abs_enabled"])
    assert d_mu03 > d_mu09 * 2.2

    # 稳态圆周运动学一致（r ≈ v/R, ay ≈ v²/R）
    for row in rep["check6_steady_circle"]["cases_R80_mu09"]:
        assert row["yaw_rate_kin_rel_err"] < 0.05
        assert row["ay_kin_rel_err"] < 0.05

    # 步长敏感性表完整记录所有子步
    for sc in rep["check7_step_sensitivity"]["scenarios"].values():
        assert [r["tire_substeps"] for r in sc["rows"]] == [1, 2, 4]
