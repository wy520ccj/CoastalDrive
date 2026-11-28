"""课程 P3：无头双模型批量评价配置、不可行保留、配对控制调用与参数失配/EKF 隔离端到端单测。"""

from pathlib import Path

from chassis_controllers import CONTROLLER_VERSION
from tools.physics.course_batch_eval import (
    build_m1_primary_scenarios,
    frozen_params_from_manifest,
    load_manifest,
    run_m1_single,
    run_m2_7dof_pac52,
)


def test_p3_manifest_schema_and_held_out_exclusion():
    manifest = load_manifest()
    assert manifest["frozen_controller_version"] == CONTROLLER_VERSION
    assert manifest["strategies"] == ["A", "B", "C", "C_cap", "D"]
    pri = build_m1_primary_scenarios(manifest)
    assert len(pri) == 81
    assert sum(1 for x in pri if x["split"] == "seen_prior") == 5
    assert sum(1 for x in pri if x["split"] == "held_out") == 76
    assert len(manifest["m1_gr86_held_out"]) == 9
    assert len(manifest["m2_paired_held_out_7dof_pac52"]) == 16
    # M2 全部 16 组均须与 M1 主车留出集一一配对且不在已见工况中
    pri_held = {x["id"] for x in pri if x["split"] == "held_out"}
    for item in manifest["m2_paired_held_out_7dof_pac52"]:
        assert item["id"] in pri_held


def test_p3_admitted_infeasible_paired_m2_mismatch_and_ekf_override():
    manifest = load_manifest()
    p_dict = frozen_params_from_manifest(manifest).__dict__

    # 1. 不可行工况必须如实归类 not_admitted，不伪造停距
    infeas = run_m1_single({
        "group": "test", "scenario_id": "infeas_80_R50_mu03", "vehicle_id": "reference-rwd",
        "speed_kph": 80.0, "radius_m": 50.0, "friction": 0.3, "brake_demand": 1.0,
        "duration_s": 6.0, "strategy": "D", "params": p_dict,
    })
    assert infeas["outcome_category"] == "not_admitted"
    assert infeas["stopping_m"] is None

    # 2. 准入留出工况：C_cap 与 D 共享逐位一致初始态并记录控制计算耗时
    base_task = {
        "group": "test", "scenario_id": "ref_40_R120_mu09_d100", "vehicle_id": "reference-rwd",
        "speed_kph": 40.0, "radius_m": 120.0, "friction": 0.9, "brake_demand": 1.0,
        "duration_s": 8.0, "params": p_dict,
    }
    r_cc = run_m1_single({**base_task, "strategy": "C_cap"})
    r_d = run_m1_single({**base_task, "strategy": "D"})
    assert r_cc["reason"] == "stopped" and r_d["reason"] == "stopped"
    assert r_cc["onset_sha256"] == r_d["onset_sha256"]
    assert r_cc["ctrl_step_mean_us"] > 0.0 and r_d["ctrl_step_mean_us"] > 0.0
    assert r_d["beta_v1_deg"] is not None and r_d["beta_v3_deg"] is not None

    # 3. 同工况配对 M2 独立 7-DOF Pac5.2（当本地 CarSim 轮胎表存在时验证）
    if Path(r"C:\Users\Public\Documents\CarSim_Data\Tires\Pacejka52\Pac52_101.par").exists():
        r_m2 = run_m2_7dof_pac52({**base_task, "strategy": "D"})
        assert r_m2["model"] == "M2_Indep7DOF_Pac52"
        assert r_m2["reason"] == "stopped" and r_m2["stopping_m"] > 0.0

    # 4. 参数失配（plant_mass +15%）与 EKF fixed_mu_override 隔离校验
    r_mm = run_m1_single({**base_task, "strategy": "D", "plant_mass_scale": 1.15})
    assert r_mm["reason"] == "stopped" and r_mm["stopping_m"] != r_d["stopping_m"]
    r_ekf = run_m1_single({
        **base_task, "strategy": "D", "feedback_source": "sensor_ekf",
        "fixed_mu_override": 0.72, "sensor_seed": 0,
    })
    assert r_ekf["reason"] == "stopped" and r_ekf["fixed_mu_override"] == 0.72
    assert r_ekf["uses_ideal_tire_force_truth"] is False
    assert abs(r_ekf["mu_used_mean"] - 0.72) < 1e-6
