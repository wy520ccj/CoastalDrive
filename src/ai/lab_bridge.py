"""AI 车手 vs 规则基线 120 Hz 试验台定量复盘导出（兼容 Vehicle Lab 遥测加载）。"""

from __future__ import annotations

import html
import json
import math
import shutil
from datetime import UTC, datetime
from pathlib import Path

import numpy as np

from ai.highway_env import action_to_control
from ai.observation import extract_observation_from_raw
from ai.policy_runtime import MLPPolicyRuntime
from ai.rule_policy import RuleBaselinePolicy
from ai.scenarios import SCENARIO_BY_ID, SURFACE_BY_ID
from game_fast_backend import FastGameSimulation
from ue5_telemetry import UE5TelemetryRecorder
from vehicle_designs import vehicle_design
from vehicle_state import FIXED_DT

G_ACCEL = 9.80665


def _rollout_120hz(
    *,
    policy: MLPPolicyRuntime | RuleBaselinePolicy,
    control_source: str,
    scenario_id: str,
    surface_id: str,
    traffic: int,
    seed: int,
    duration_s: float,
    vehicle_design_id: str,
    vehicle_config,
    input_config,
    controller_profile,
    should_stop=lambda: False,
) -> tuple[UE5TelemetryRecorder, dict] | None:
    sc = SCENARIO_BY_ID[scenario_id]
    surf = SURFACE_BY_ID[surface_id]
    design = vehicle_design(vehicle_design_id)
    sim = FastGameSimulation(
        seed=seed,
        track=sc.track,
        wind=surf.wind,
        road_shape=sc.road_shape,
        traffic_count=traffic if sc.supports_traffic else 0,
        config=vehicle_config,
        input_config=input_config,
        controller_profile=controller_profile,
        asphalt_mu=surf.asphalt_mu,
        traffic_scenario=sc.traffic_scenario,
        traffic_intensity=sc.traffic_intensity,
    )
    if isinstance(policy, RuleBaselinePolicy):
        policy.reset()
    recorder = UE5TelemetryRecorder(
        vehicle_design_id=vehicle_design_id,
        vehicle_name=design.name,
        vehicle_config=vehicle_config,
        map_id=sc.map_id,
        run_mode="ai_lab_compare",
        control_source=control_source,
        controller_profile=controller_profile,
    )
    total_ticks = max(120, round(duration_s / FIXED_DT))
    speeds: list[float] = []
    lat_gs: list[float] = []
    comb_gs: list[float] = []
    betas_deg: list[float] = []
    steer_deltas: list[float] = []
    prev_steer = 0.0
    prev_s = float(sim._raw.road_s)
    progress = 0.0
    last_ctrl = action_to_control(np.zeros(2, dtype=np.float32))
    term_reason = "completed"
    try:
        for tick in range(total_ticks):
            if tick % 12 == 0 and should_stop():
                return None
            if tick % 6 == 0:
                obs = extract_observation_from_raw(sim._raw, sim.road)
                act, _ = policy.predict(obs, dt=0.05)
                last_ctrl = action_to_control(act)
                steer_deltas.append(last_ctrl.steering - prev_steer)
                prev_steer = last_ctrl.steering
            sim.step(last_ctrl, FIXED_DT)
            snap = sim.snapshot()
            recorder.append(snap, sim.last_vehicle_command, control_source=control_source)
            cur_s = float(sim._raw.road_s)
            if sc.track == "coastal":
                progress += float(sim.road.delta(cur_s, prev_s))
            else:
                progress += cur_s - prev_s
            prev_s = cur_s
            speeds.append(abs(float(sim._raw.speed)) * 3.6)
            ax_g = float(sim._raw.acceleration) / G_ACCEL
            ay_g = float(sim._raw.lateral_acceleration) / G_ACCEL
            lat_gs.append(abs(ay_g))
            comb_gs.append(math.hypot(ax_g, ay_g))
            # C++20 fast_game_engine.cpp 中 raw.sideslip 已为角度制（度），直接取绝对值
            betas_deg.append(abs(float(sim._raw.sideslip)))
            if int(sim._raw.collisions) > 0:
                term_reason = "collision"
                break
        diag = sim.solver_diagnostics
        peak_mu = max(0.25, float(surf.asphalt_mu))
        p95_comb = float(np.percentile(comb_gs, 95)) if comb_gs else 0.0
        summary = {
            "distance_m": round(max(0.0, progress), 1),
            "avg_speed_kmh": round(float(np.mean(speeds)) if speeds else 0.0, 1),
            "peak_speed_kmh": round(float(np.max(speeds)) if speeds else 0.0, 1),
            "peak_lat_g": round(float(np.max(lat_gs)) if lat_gs else 0.0, 3),
            "gg_utilization_pct": round(min(150.0, (p95_comb / peak_mu) * 100.0), 1),
            "peak_sideslip_deg": round(float(np.max(betas_deg)) if betas_deg else 0.0, 2),
            "steer_rms": round(math.sqrt(float(np.mean(np.square(steer_deltas)))) if steer_deltas else 0.0, 4),
            "collisions": int(sim._raw.collisions),
            "solver_issues": int(diag.fail_count + diag.emergency_damped_count),
            "termination_reason": term_reason,
            "ticks": recorder.frames,
        }
        return recorder, summary
    finally:
        sim.close()


def export_ai_vs_rule_lab_report(
    out_root: Path,
    *,
    policy: MLPPolicyRuntime,
    driver_name: str,
    generation: int,
    scenario_id: str,
    surface_id: str,
    traffic: int,
    vehicle_design_id: str,
    vehicle_config,
    input_config,
    controller_profile=None,
    seed: int | None = None,
    duration_s: float = 20.0,
    should_stop=lambda: False,
) -> tuple[Path, dict] | None:
    """导出同车、同路、同工况下 AI 车手与规则基线的 120 Hz 试验台可载入记录及 HTML 复盘报告。"""
    if should_stop():
        return None
    sc = SCENARIO_BY_ID[scenario_id]
    surf = SURFACE_BY_ID[surface_id]
    eff_seed = sc.validation_seeds[0] if seed is None else int(seed)
    eff_traffic = int(traffic) if sc.supports_traffic else 0

    ai_out = _rollout_120hz(
        policy=policy,
        control_source="ai_trained",
        scenario_id=scenario_id,
        surface_id=surface_id,
        traffic=eff_traffic,
        seed=eff_seed,
        duration_s=duration_s,
        vehicle_design_id=vehicle_design_id,
        vehicle_config=vehicle_config,
        input_config=input_config,
        controller_profile=controller_profile,
        should_stop=should_stop,
    )
    if ai_out is None or should_stop():
        return None
    ai_rec, ai_sum = ai_out
    rule_policy = RuleBaselinePolicy(
        vehicle_config=vehicle_config,
        input_config=input_config,
        allow_lane_changes=bool(eff_traffic > 0),
    )
    rule_out = _rollout_120hz(
        policy=rule_policy,
        control_source="ai_rule",
        scenario_id=scenario_id,
        surface_id=surface_id,
        traffic=eff_traffic,
        seed=eff_seed,
        duration_s=duration_s,
        vehicle_design_id=vehicle_design_id,
        vehicle_config=vehicle_config,
        input_config=input_config,
        controller_profile=controller_profile,
        should_stop=should_stop,
    )
    if rule_out is None or should_stop():
        return None
    rule_rec, rule_sum = rule_out

    stamp = datetime.now(tz=UTC).strftime("%Y%m%d-%H%M%S")
    folder = Path(out_root) / f"ai-lab-compare-{scenario_id}-{surf.id}-{stamp}"
    folder.mkdir(parents=True, exist_ok=True)
    try:
        ai_dir = ai_rec.export(folder / "ai_driver")
        rule_dir = rule_rec.export(folder / "rule_baseline")
    except Exception:
        shutil.rmtree(folder, ignore_errors=True)
        raise

    ctrl_label = (
        f"ABS-DYC {controller_profile.get('version', 'v4.0')}"
        if controller_profile and controller_profile.get("mode") == "coord_abs_dyc"
        else "原厂 ESC"
    )
    report = {
        "schema": "coastal-ai-lab-compare-v1",
        "driver_name": driver_name,
        "generation": int(generation),
        "scenario_id": sc.id,
        "scenario_name": sc.name,
        "surface_id": surf.id,
        "surface_name": surf.name,
        "asphalt_mu": surf.asphalt_mu,
        "traffic": eff_traffic,
        "seed": eff_seed,
        "vehicle_design_id": vehicle_design_id,
        "controller_mode": ctrl_label,
        "ai_driver": ai_sum,
        "rule_baseline": rule_sum,
        "ai_telemetry_dir": str(ai_dir),
        "rule_telemetry_dir": str(rule_dir),
    }
    (folder / "comparison.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )

    metric_rows = (
        ("行驶距离", "distance_m", "m"),
        ("平均车速", "avg_speed_kmh", "km/h"),
        ("最高车速", "peak_speed_kmh", "km/h"),
        ("峰值横向 G", "peak_lat_g", "g"),
        ("g-g 摩擦圆 P95 利用率", "gg_utilization_pct", "%"),
        ("峰值质心侧偏角", "peak_sideslip_deg", "deg"),
        ("转向抖动 RMS", "steer_rms", ""),
        ("碰撞次数", "collisions", "次"),
        ("求解器兜底次数", "solver_issues", "次"),
    )
    tr_html = "".join(
        f"<tr><td>{html.escape(label)}</td><td>{ai_sum[key]}</td><td>{rule_sum[key]}</td>"
        f"<td>{round(float(ai_sum[key]) - float(rule_sum[key]), 3)}</td><td>{html.escape(unit)}</td></tr>"
        for label, key, unit in metric_rows
    )
    page = f"""<!doctype html>
<html lang="zh-CN">
<meta charset="utf-8">
<title>AI 车手 vs 规则基线 120 Hz 动力学复盘</title>
<style>
body{{font:15px/1.6 'Segoe UI',system-ui,sans-serif;background:#14181e;color:#eef2f7;max-width:960px;margin:32px auto;padding:24px}}
h1,h2{{color:#f5b041;margin-bottom:8px}}
.meta{{background:#1d232c;padding:14px 18px;border-radius:8px;margin-bottom:20px;border:1px solid #2e3846}}
table{{width:100%;border-collapse:collapse;background:#1a2029;border-radius:8px;overflow:hidden}}
th,td{{padding:10px 12px;border-bottom:1px solid #2b3441;text-align:left}}
th{{background:#242c37;color:#f5b041}}
</style>
<h1>AI 车手 vs 规则基线（120 Hz 同源物理复盘）</h1>
<div class="meta">
  <div><strong>AI 车手：</strong>{html.escape(driver_name)}（Gen {generation} · 结束状态：{html.escape(str(ai_sum['termination_reason']))}）</div>
  <div><strong>规则基线结束状态：</strong>{html.escape(str(rule_sum['termination_reason']))}（标准同条件 {duration_s:.0f} s 对照重跑）</div>
  <div><strong>场景与物理：</strong>{html.escape(sc.name)} / {html.escape(surf.name)}（mu={surf.asphalt_mu:.2f}） / 车流 {eff_traffic} 辆 / 种子 {eff_seed}</div>
  <div><strong>车辆与底盘控制：</strong>{html.escape(vehicle_design_id)} / {html.escape(ctrl_label)}</div>
</div>
<h2>定量动力学对比</h2>
<table>
  <tr><th>指标</th><th>AI 训练车手</th><th>规则基线</th><th>差值 (AI - Rule)</th><th>单位</th></tr>
  {tr_html}
</table>
<h2>试验台加载说明</h2>
<p>已在同目录导出两份标准 120 Hz LabRecord（ai_driver 与 rule_baseline），可在车辆动力学试验台点击「载入 UE5 实驾遥测」分别载入并查看 g-g 圆、侧偏相平面与 3D 轨迹。</p>
</html>
"""
    (folder / "report.html").write_text(page, encoding="utf-8")
    return folder, report
