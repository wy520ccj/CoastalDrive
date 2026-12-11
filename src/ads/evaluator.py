"""智驾软件在环（SIL）标准评测引擎：安全 / TTC / 舒适度 Jerk / 交通合规 / 效率评分与 HTML/Lab 报告。"""

from __future__ import annotations

import html
import json
import math
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path

import numpy as np

from ads.perception import SensorConfig, SensorModel
from ads.scenario import ADSWorld, ScenarioSpec, read_game_ego_and_traffic
from ads.stack import ADAgent, RuleBaselineAdapter
from ads.types import EgoState, ObstacleObject
from ue5_telemetry import UE5TelemetryRecorder
from vehicle_designs import vehicle_design
from vehicle_state import FIXED_DT


@dataclass
class EpisodeMetrics:
    scenario_id: str
    scenario_name: str
    domain: str
    agent_name: str
    sensor_mode: str
    seed: int
    passed: bool
    goal_reached: bool
    ads_score: float
    progress_m: float
    sim_duration_s: float
    avg_speed_kmh: float
    collisions: int
    offroad_seconds: float
    min_ttc_s: float
    min_clearance_m: float
    long_jerk_p95: float
    lat_jerk_p95: float
    lat_accel_p95: float
    steer_rate_rms: float
    solid_line_crossings: int
    speed_limit_violations_s: float
    red_light_violation: bool
    parking_err_m: float | None
    mean_infer_ms: float
    p99_infer_ms: float
    solver_fail_count: int
    solver_emergency_count: int
    termination_reason: str
    ego_trace_xy: list[list[float]]
    static_obs_xy: list[list[float]]

    def to_summary_dict(self) -> dict:
        d = asdict(self)
        d.pop("ego_trace_xy", None)
        d.pop("static_obs_xy", None)
        return d


def _min_ttc_and_clearance(
    ego: EgoState,
    obstacles: tuple[ObstacleObject, ...],
    semantics=None,
) -> tuple[float, float]:
    min_ttc = 99.0
    min_clear = 99.0
    for ob in obstacles:
        ds = semantics.delta_s(ob.s, ego.s) if semantics is not None else (ob.s - ego.s)
        dd = abs(ob.d - ego.d)
        is_crossing = ob.kind in ("pedestrian", "cyclist", "cross_vehicle")
        ob_hw = ob.half_length if is_crossing else ob.half_width
        ob_hl = ob.half_width if is_crossing else ob.half_length
        clear = math.hypot(max(0.0, abs(ds) - 2.15 - ob_hl), max(0.0, dd - 0.94 - ob_hw))
        min_clear = min(min_clear, clear)
        if 0.0 < ds <= 120.0 and dd < (0.94 + ob_hw + 0.5):
            # 横穿目标沿道路纵向速度为 0，不能误用其横向速度抵消接近速度
            ob_vs = 0.0 if (ob.is_static or is_crossing) else ob.speed_mps
            closing = ego.speed_mps - ob_vs
            if closing > 0.4:
                ttc = max(0.05, (ds - 2.15 - ob_hl) / closing)
                min_ttc = min(min_ttc, ttc)
    return min_ttc, min_clear


def run_episode(
    scenario: ScenarioSpec,
    agent: ADAgent,
    *,
    sensor_config: SensorConfig | None = None,
    seed: int | None = None,
    export_lab_dir: Path | None = None,
) -> EpisodeMetrics:
    """运行单场完整 120 Hz C++20 闭环 SIL 评测并计算全部智驾量化指标。"""
    eff_seed = scenario.seed if seed is None else int(seed)
    s_cfg = sensor_config or SensorConfig(mode="ideal")
    world = ADSWorld(scenario, seed=eff_seed, substeps=6)
    sensor = SensorModel(s_cfg, seed=eff_seed)
    assert world.sim is not None and world.semantics is not None

    if isinstance(agent, RuleBaselineAdapter):
        agent.bind_sim(world.sim)
    agent.reset(scenario, world.semantics, world.vehicle_config)
    sensor.reset(eff_seed)

    telemetry_rec: UE5TelemetryRecorder | None = None
    if export_lab_dir is not None:
        design = vehicle_design(scenario.vehicle_id)
        telemetry_rec = UE5TelemetryRecorder(
            vehicle_design_id=scenario.vehicle_id,
            vehicle_name=design.name,
            vehicle_config=world.vehicle_config,
            map_id=scenario.map_id,
            run_mode=f"ads_{scenario.id}",
            control_source=agent.name,
            controller_profile=world.controller_profile,
        )

    dt_ctrl = 0.05
    max_steps = max(20, round(scenario.max_duration_s / dt_ctrl))
    truth = world.read_truth()

    speeds_kmh: list[float] = []
    lat_accels: list[float] = []
    long_jerks: list[float] = []
    lat_jerks: list[float] = []
    steer_rates: list[float] = []
    infer_ms: list[float] = []
    ego_trace: list[list[float]] = []

    prev_ax = truth.ego.accel_mps2
    prev_ay = truth.ego.lat_accel_mps2
    prev_steer = truth.ego.steering_deg
    prev_d = truth.ego.d
    prev_s = truth.ego.s
    offroad_s = 0.0
    speed_viol_s = 0.0
    solid_crossings = 0
    red_light_viol = False
    min_ttc = 99.0
    min_clear = 99.0
    goal_reached = False
    reason = "time_limit"

    try:
        for step_idx in range(max_steps):
            frame = sensor.sense(truth, world.semantics)
            t0 = time.perf_counter()
            out = agent.step(frame, world.semantics, dt_ctrl)
            infer_ms.append((time.perf_counter() - t0) * 1000.0)

            if telemetry_rec is not None:
                for _ in range(world.substeps):
                    world.sim.step(out.control, FIXED_DT)
                    telemetry_rec.append(world.sim.snapshot(), world.sim.last_vehicle_command, control_source=agent.name)
                raw = world.sim._raw
                cur_s = float(raw.road_s)
                world.progress_m += world.semantics.delta_s(cur_s, world._prev_s)
                world._prev_s = cur_s
                world.sim_time_s = float(raw.time)
                truth = world.read_truth()
            else:
                truth = world.step(out.control)

            ego = truth.ego
            speeds_kmh.append(abs(ego.speed_mps) * 3.6)
            lat_accels.append(abs(ego.lat_accel_mps2))
            long_jerks.append(abs((ego.accel_mps2 - prev_ax) / dt_ctrl))
            lat_jerks.append(abs((ego.lat_accel_mps2 - prev_ay) / dt_ctrl))
            steer_rates.append((ego.steering_deg - prev_steer) / dt_ctrl)
            prev_ax, prev_ay, prev_steer = ego.accel_mps2, ego.lat_accel_mps2, ego.steering_deg

            if step_idx % 2 == 0:
                ego_trace.append([round(ego.x, 2), round(ego.y, 2)])

            if not ego.on_asphalt:
                offroad_s += dt_ctrl
            if abs(ego.speed_mps) > truth.speed_limit_mps + 1.5:
                speed_viol_s += dt_ctrl
            if world.semantics.is_solid_line_crossing(ego.s, prev_d, ego.d):
                solid_crossings += 1
            if truth.traffic_light is not None and truth.traffic_light.phase == "red":
                stop_s = truth.traffic_light.s_stop_line
                if prev_s <= stop_s < ego.s:
                    red_light_viol = True
            prev_d = ego.d
            prev_s = ego.s

            ttc_now, clear_now = _min_ttc_and_clearance(ego, truth.obstacles, world.semantics)
            min_ttc = min(min_ttc, ttc_now)
            min_clear = min(min_clear, clear_now)

            if ego.collisions > 0:
                reason = "collision"
                break
            if abs(ego.d) > world.semantics.asphalt_half_width + 1.2:
                reason = "offroad"
                break
            reached, _ = world.check_goal_reached(ego)
            if reached:
                goal_reached = True
                reason = "goal_reached"
                break

        ego_end = truth.ego
        if telemetry_rec is not None and telemetry_rec.frames >= 2:
            telemetry_rec.export(export_lab_dir)

        park_err = None
        if scenario.goal.kind == "parking_slot":
            park_err = round(math.hypot(ego_end.s - scenario.goal.target_s, ego_end.d - scenario.goal.target_d), 3)

        # 计算综合智驾评分（0..100，安全硬门控）
        lj_p95 = float(np.percentile(long_jerks, 95)) if long_jerks else 0.0
        ayj_p95 = float(np.percentile(lat_jerks, 95)) if lat_jerks else 0.0
        ay_p95 = float(np.percentile(lat_accels, 95)) if lat_accels else 0.0
        sr_rms = math.sqrt(float(np.mean(np.square(steer_rates)))) if steer_rates else 0.0

        if scenario.goal.kind == "parking_slot":
            eff_ratio = 1.0 if goal_reached else max(0.0, 1.0 - (park_err or 10.0) / 10.0)
        else:
            eff_ratio = min(1.0, max(0.0, world.progress_m / max(1.0, scenario.goal.target_s)))

        safety_score = 45.0
        if ego_end.collisions > 0:
            safety_score = 0.0
        else:
            if min_ttc < 1.5:
                safety_score -= (1.5 - min_ttc) * 10.0
            safety_score -= min(20.0, offroad_s * 8.0)
            safety_score -= (ego_end.solver_fail_count + ego_end.solver_emergency_count) * 10.0
        safety_score = max(0.0, safety_score)

        comfort_score = max(
            0.0,
            20.0
            - max(0.0, lj_p95 - 5.0) * 1.2
            - max(0.0, ayj_p95 - 4.0) * 1.4
            - max(0.0, ay_p95 - 5.5) * 1.5,
        )
        compliance_score = max(
            0.0,
            15.0
            - (15.0 if red_light_viol else 0.0)
            - solid_crossings * 4.0
            - min(8.0, speed_viol_s * 1.5),
        )
        efficiency_score = 20.0 * eff_ratio

        raw_total = safety_score + comfort_score + compliance_score + efficiency_score
        if ego_end.collisions > 0 or red_light_viol:
            raw_total = min(raw_total, 35.0)
        ads_score = round(max(0.0, min(100.0, raw_total)), 1)
        passed = (
            ego_end.collisions == 0
            and not red_light_viol
            and goal_reached
            and ego_end.solver_emergency_count == 0
        )
        static_xy = [[round(o.x, 2), round(o.y, 2), round(o.half_width, 2), round(o.half_length, 2)] for o in world.static_objects]
        return EpisodeMetrics(
            scenario_id=scenario.id,
            scenario_name=scenario.name,
            domain=scenario.domain,
            agent_name=agent.name,
            sensor_mode=s_cfg.mode,
            seed=eff_seed,
            passed=passed,
            goal_reached=goal_reached,
            ads_score=ads_score,
            progress_m=round(world.progress_m, 1),
            sim_duration_s=round(world.sim_time_s, 2),
            avg_speed_kmh=round(float(np.mean(speeds_kmh)) if speeds_kmh else 0.0, 1),
            collisions=ego_end.collisions,
            offroad_seconds=round(offroad_s, 2),
            min_ttc_s=round(min_ttc, 2),
            min_clearance_m=round(min_clear, 2),
            long_jerk_p95=round(lj_p95, 2),
            lat_jerk_p95=round(ayj_p95, 2),
            lat_accel_p95=round(ay_p95, 2),
            steer_rate_rms=round(sr_rms, 2),
            solid_line_crossings=solid_crossings,
            speed_limit_violations_s=round(speed_viol_s, 2),
            red_light_violation=red_light_viol,
            parking_err_m=park_err,
            mean_infer_ms=round(float(np.mean(infer_ms)) if infer_ms else 0.0, 3),
            p99_infer_ms=round(float(np.percentile(infer_ms, 99)) if infer_ms else 0.0, 3),
            solver_fail_count=ego_end.solver_fail_count,
            solver_emergency_count=ego_end.solver_emergency_count,
            termination_reason=reason,
            ego_trace_xy=ego_trace,
            static_obs_xy=static_xy,
        )
    finally:
        world.close()


def _svg_trajectory_plot(ep: EpisodeMetrics) -> str:
    if len(ep.ego_trace_xy) < 2:
        return ""
    xs = [p[0] for p in ep.ego_trace_xy] + [o[0] for o in ep.static_obs_xy]
    ys = [p[1] for p in ep.ego_trace_xy] + [o[1] for o in ep.static_obs_xy]
    min_x, max_x = min(xs) - 8.0, max(xs) + 8.0
    min_y, max_y = min(ys) - 8.0, max(ys) + 8.0
    span_x = max(16.0, max_x - min_x)
    span_y = max(16.0, max_y - min_y)
    w, h = 420.0, 140.0

    def map_pt(wx: float, wy: float) -> tuple[float, float]:
        # 横轴沿行驶纵深 Y，纵轴沿横向 X，直观呈现高速与泊车鸟瞰轨迹
        px = 12.0 + (wy - min_y) / span_y * (w - 24.0)
        py = 12.0 + (wx - min_x) / span_x * (h - 24.0)
        return px, py

    poly = " ".join(f"{map_pt(p[0], p[1])[0]:.1f},{map_pt(p[0], p[1])[1]:.1f}" for p in ep.ego_trace_xy)
    obs_rects = []
    for ox, oy, _hw, _hl in ep.static_obs_xy:
        px, py = map_pt(ox, oy)
        obs_rects.append(f'<rect x="{px-4:.1f}" y="{py-3:.1f}" width="8" height="6" fill="#ff6b6b" rx="1"/>')
    color = "#4ee3c1" if ep.passed else "#f5b041"
    return (
        f'<svg viewBox="0 0 {w:.0f} {h:.0f}" style="width:100%;height:110px;background:#131820;border-radius:6px">'
        f'<polyline fill="none" stroke="{color}" stroke-width="2.2" points="{poly}"/>'
        f'{"".join(obs_rects)}</svg>'
    )


def run_benchmark_suite(
    scenarios: list[ScenarioSpec],
    agent_factories: dict[str, callable],
    *,
    sensor_config: SensorConfig | None = None,
    output_dir: Path | None = None,
    workers: int = 6,
    export_lab: bool = False,
) -> dict:
    """多线程并行运行多算法 × 多场景 SIL 基准矩阵，并输出 JSON、Markdown 与交互式 HTML 报告。"""
    s_cfg = sensor_config or SensorConfig(mode="ideal")
    jobs: list[tuple[ScenarioSpec, str, callable]] = [
        (sc, name, factory) for name, factory in agent_factories.items() for sc in scenarios
    ]

    def _run_job(job: tuple[ScenarioSpec, str, callable]) -> EpisodeMetrics:
        sc, name, factory = job
        ag = factory()
        # 仅在算法真正需要 LiDAR/BEV 栅格时才开启对应传感器渲染，避免拖慢纯向量/规控算法评测
        ag_obs = getattr(ag, "obs_mode", "vector")
        eff_scfg = SensorConfig(
            mode=s_cfg.mode,
            max_range_m=s_cfg.max_range_m,
            pos_noise_std_m=s_cfg.pos_noise_std_m,
            vel_noise_std_mps=s_cfg.vel_noise_std_mps,
            latency_steps=s_cfg.latency_steps,
            dropout_prob=s_cfg.dropout_prob,
            enable_occlusion=s_cfg.enable_occlusion,
            enable_lidar=(s_cfg.enable_lidar and ag_obs == "lidar"),
            enable_bev=(s_cfg.enable_bev and ag_obs == "bev"),
            prediction_horizon_s=s_cfg.prediction_horizon_s,
            prediction_dt_s=s_cfg.prediction_dt_s,
        )
        lab_dir = (output_dir / "lab_records" / f"{name}-{sc.id}") if (export_lab and output_dir) else None
        return run_episode(sc, ag, sensor_config=eff_scfg, export_lab_dir=lab_dir)

    max_w = max(1, min(len(jobs), int(workers)))
    if max_w > 1:
        with ThreadPoolExecutor(max_workers=max_w) as pool:
            results = list(pool.map(_run_job, jobs))
    else:
        results = [_run_job(j) for j in jobs]

    by_agent: dict[str, list[EpisodeMetrics]] = {}
    for ep in results:
        by_agent.setdefault(ep.agent_name, []).append(ep)

    leaderboard: list[dict] = []
    for agent_name, eps in by_agent.items():
        pass_cnt = sum(1 for e in eps if e.passed)
        leaderboard.append({
            "agent": agent_name,
            "pass_rate_pct": round(100.0 * pass_cnt / max(1, len(eps)), 1),
            "passed": pass_cnt,
            "total": len(eps),
            "mean_score": round(float(np.mean([e.ads_score for e in eps])), 1),
            "total_collisions": sum(e.collisions for e in eps),
            "mean_speed_kmh": round(float(np.mean([e.avg_speed_kmh for e in eps])), 1),
            "mean_lat_jerk_p95": round(float(np.mean([e.lat_jerk_p95 for e in eps])), 2),
            "mean_infer_ms": round(float(np.mean([e.mean_infer_ms for e in eps])), 3),
            "solver_issues": sum(e.solver_fail_count + e.solver_emergency_count for e in eps),
        })
    leaderboard.sort(key=lambda r: (-r["mean_score"], r["total_collisions"]))

    summary = {
        "schema": "coastal-ads-sil-benchmark-v1",
        "created_utc": datetime.now(tz=UTC).isoformat(),
        "sensor_config": asdict(s_cfg),
        "leaderboard": leaderboard,
        "episodes": [ep.to_summary_dict() for ep in results],
    }

    if output_dir is not None:
        output_dir.mkdir(parents=True, exist_ok=True)
        (output_dir / "summary.json").write_text(
            json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        # Markdown 排行榜
        md_lines = [
            "# CoastalDrive 智驾 SIL 基准评测报告",
            "",
            f"传感器模式：`{s_cfg.mode}` | 延迟：`{s_cfg.latency_steps * 50} ms` | 场景数：`{len(scenarios)}`",
            "",
            "## 1. 算法总榜",
            "",
            "| 算法 | 通过率 | 综合分 | 总碰撞 | 均速 (km/h) | 横向 Jerk P95 | 推理耗时 (ms) | 求解器异常 |",
            "|---|---:|---:|---:|---:|---:|---:|---:|",
        ]
        for row in leaderboard:
            md_lines.append(
                f"| {row['agent']} | {row['pass_rate_pct']:.1f}% ({row['passed']}/{row['total']}) | "
                f"{row['mean_score']:.1f} | {row['total_collisions']} | {row['mean_speed_kmh']:.1f} | "
                f"{row['mean_lat_jerk_p95']:.2f} | {row['mean_infer_ms']:.3f} | {row['solver_issues']} |"
            )
        md_lines.extend(["", "## 2. 分场景详细结果", "", "| 场景 | 算法 | 结论 | 评分 | 里程 (m) | 碰撞 | 最小 TTC (s) | 终止原因 |", "|---|---|---|---:|---:|---:|---:|---|"])
        for ep in results:
            verdict = "PASS" if ep.passed else "FAIL"
            md_lines.append(
                f"| {ep.scenario_name} | {ep.agent_name} | {verdict} | {ep.ads_score:.1f} | "
                f"{ep.progress_m:.1f} | {ep.collisions} | {ep.min_ttc_s:.2f} | {ep.termination_reason} |"
            )
        (output_dir / "leaderboard.md").write_text("\n".join(md_lines) + "\n", encoding="utf-8")

        # 交互式自包含 HTML 报告（零段首圆点符号）
        lb_rows = "".join(
            f"<tr><td><strong>{html.escape(r['agent'])}</strong></td><td>{r['pass_rate_pct']:.1f}% ({r['passed']}/{r['total']})</td>"
            f"<td><strong>{r['mean_score']:.1f}</strong></td><td>{r['total_collisions']}</td><td>{r['mean_speed_kmh']:.1f}</td>"
            f"<td>{r['mean_lat_jerk_p95']:.2f}</td><td>{r['mean_infer_ms']:.3f}</td><td>{r['solver_issues']}</td></tr>"
            for r in leaderboard
        )
        ep_cards = []
        for ep in results:
            badge_bg = "#1e7e56" if ep.passed else "#963838"
            badge_txt = "PASS" if ep.passed else "FAIL"
            svg = _svg_trajectory_plot(ep)
            park_line = f" | 泊车误差 {ep.parking_err_m:.2f} m" if ep.parking_err_m is not None else ""
            ep_cards.append(
                f'<div class="card"><div class="card-head"><span><strong>{html.escape(ep.scenario_name)}</strong> / {html.escape(ep.agent_name)}</span>'
                f'<span class="badge" style="background:{badge_bg}">{badge_txt} {ep.ads_score:.1f}</span></div>'
                f'<div class="meta">里程 {ep.progress_m:.1f}m | 均速 {ep.avg_speed_kmh:.1f}km/h | 碰撞 {ep.collisions} | 最小TTC {ep.min_ttc_s:.2f}s | 横向Jerk {ep.lat_jerk_p95:.1f}{park_line} | {html.escape(ep.termination_reason)}</div>'
                f'{svg}</div>'
            )
        html_doc = f"""<!doctype html>
<html lang="zh-CN">
<meta charset="utf-8">
<title>CoastalDrive 智驾 SIL 基准评测报告</title>
<style>
body{{font:14px/1.55 'Segoe UI',system-ui,sans-serif;background:#12161c;color:#edf2f7;max-width:1180px;margin:24px auto;padding:20px}}
h1,h2{{color:#f5b041}}
table{{width:100%;border-collapse:collapse;background:#1a2029;border-radius:8px;overflow:hidden;margin-bottom:24px}}
th,td{{padding:9px 12px;border-bottom:1px solid #2a3441;text-align:left}}
th{{background:#232b36;color:#f5b041}}
.grid{{display:grid;grid-template-columns:repeat(auto-fill,minmax(360px,1fr));gap:14px}}
.card{{background:#1a2029;border:1px solid #2b3544;border-radius:8px;padding:12px}}
.card-head{{display:flex;justify-content:space-between;align-items:center;margin-bottom:6px}}
.badge{{padding:2px 8px;border-radius:4px;font-weight:700;font-size:12px;color:#fff}}
.meta{{font-size:12px;color:#9eb0c4;margin-bottom:8px}}
</style>
<h1>CoastalDrive 智能驾驶 SIL 自动化基准报告</h1>
<p>传感器模式：<strong>{html.escape(s_cfg.mode)}</strong> | 感知延迟：{s_cfg.latency_steps * 50} ms | 场景数：{len(scenarios)} | 权威物理：C++20 120 Hz</p>
<h2>1. 多算法总榜</h2>
<table><tr><th>算法</th><th>通过率</th><th>综合评分</th><th>总碰撞</th><th>均速 (km/h)</th><th>横向 Jerk P95</th><th>推理耗时 (ms)</th><th>求解器异常</th></tr>{lb_rows}</table>
<h2>2. 分场景鸟瞰轨迹与指标详情</h2>
<div class="grid">{"".join(ep_cards)}</div>
</html>
"""
        (output_dir / "report.html").write_text(html_doc, encoding="utf-8")

    return summary


FLAGSHIP_EVAL_SUITE = "flagship-unseen-v1"
_FLAGSHIP_ROADS = {
    "coastal-corridor": ("endless", "hills"),
    "mountain-touge": ("coastal", "mountain-touge"),
    "metro-interchange": ("coastal", "metro-interchange"),
}
PUBLISH_EVAL_THRESHOLDS = {
    "mean_score": 75.0, "route_completion_pct": 95.0, "collision_rate_pct": 0.0,
    "min_ttc_s": 1.5, "rms_lat_jerk_mps3": 10.0, "rms_lon_jerk_mps3": 10.0, "solver_emerg_count": 0,
}
PUBLISH_MIN_ROUTE_M = 200.0
PUBLISH_MIN_DURATION_S = 10.0
PUBLISH_MIN_TRAFFIC = 2
PUBLISH_MAX_WET_MU = 0.80


def publish_coverage_failures(cases: list[dict]) -> list[str]:
    """按地图与工况组合校验最低发布门槛，防止用极短回合拼凑车流与湿地覆盖。"""
    failures: list[str] = []
    maps_present = {case["map_id"] for case in cases}
    missing_maps = sorted(set(_FLAGSHIP_ROADS) - maps_present)
    if missing_maps:
        failures.append(f"缺少旗舰地图覆盖：{', '.join(missing_maps)}")
    for map_id in sorted(maps_present):
        map_cases = [case for case in cases if case["map_id"] == map_id]
        qualified_traffic = [
            case for case in map_cases
            if float(case["route_m"]) >= PUBLISH_MIN_ROUTE_M
            and float(case["duration_s"]) >= PUBLISH_MIN_DURATION_S
            and int(case["traffic_count"]) >= PUBLISH_MIN_TRAFFIC
        ]
        if not qualified_traffic:
            failures.append(
                f"{map_id} 缺少完整达标车流工况（须同回合满足里程 >= {PUBLISH_MIN_ROUTE_M:g} m、"
                f"时长 >= {PUBLISH_MIN_DURATION_S:g} s 且车流 >= {PUBLISH_MIN_TRAFFIC}）"
            )
        qualified_wet = [
            case for case in qualified_traffic
            if float(case["asphalt_mu"]) <= PUBLISH_MAX_WET_MU
        ]
        if not qualified_wet:
            failures.append(
                f"{map_id} 缺少完整达标湿滑车流工况（须同回合满足里程 >= {PUBLISH_MIN_ROUTE_M:g} m、"
                f"车流 >= {PUBLISH_MIN_TRAFFIC} 且 μ <= {PUBLISH_MAX_WET_MU:g}）"
            )
    return failures


def load_publish_suite(suite) -> tuple[str, list[dict]]:
    if str(suite) == FLAGSHIP_EVAL_SUITE:
        return FLAGSHIP_EVAL_SUITE, [
            {"map_id": map_id, "seed": seed, "traffic_count": count, "asphalt_mu": mu,
             "route_m": 250.0, "duration_s": 36.0}
            for map_id in _FLAGSHIP_ROADS
            for seed, count, mu in ((47321, 4, 1.0), (61193, 6, 0.72))
        ]
    path = Path(suite)
    data = json.loads(path.read_text(encoding="utf-8"))
    return data["id"], data["episodes"]


def _evaluate_runtime_episode(catalog, profile, vehicle_id: str, case: dict) -> dict:
    from driving_systems.runtime import DrivingSystemRuntime
    from game_fast_backend import FastGameSimulation
    from vehicle_state import Control

    map_id, seed = case["map_id"], case["seed"]
    track, shape = _FLAGSHIP_ROADS[map_id]
    route_m, duration_s = case["route_m"], case["duration_s"]
    count, mu = case["traffic_count"], case["asphalt_mu"]
    if not (type(count) is int and 0 <= count <= 30 and 0.25 <= mu <= 1.3
            and math.isfinite(route_m) and route_m >= 5.0 and math.isfinite(duration_s) and duration_s >= 0.05):
        raise ValueError(f"发布评测工况参数无效：{case}")
    sim = FastGameSimulation(
        seed, track=track, road_shape=shape, traffic_count=count, asphalt_mu=mu,
        config=vehicle_design(vehicle_id).config, build_initial_snapshot=False,
    )
    try:
        runtime = DrivingSystemRuntime(profile, catalog)
        runtime.bind(sim, vehicle_id=vehicle_id, map_id=map_id, ai_allowed=True)
        if not runtime.toggle_ai():
            raise ValueError(f"评测无法装配策略：{runtime.blocked_reason}")

        last_s = float(sim._raw.road_s)
        start_collisions = int(sim._raw.collisions)
        progress, min_ttc = 0.0, 99.0
        accel_samples = []
        reason = "time_limit"
        human = Control()
        for tick in range(1, round(duration_s / FIXED_DT) + 1):
            control = runtime.step(human, FIXED_DT)
            if runtime.takeover.state == "FAILSAFE":
                reason = runtime.takeover.notice
                break
            sim.step(control, FIXED_DT)
            raw = sim._raw
            s = float(raw.road_s)
            if not all(math.isfinite(v) for v in (
                s, raw.speed, raw.acceleration, raw.lateral_acceleration, raw.road_lateral, raw.heading,
            )):
                reason = "nonfinite"
                break
            progress += sim.road.delta(s, last_s)
            last_s = s
            if tick % 6 == 0:
                ego, traffic = read_game_ego_and_traffic(sim, runtime.semantics)
                ttc, _ = _min_ttc_and_clearance(ego, traffic, runtime.semantics)
                min_ttc = min(ttc, min_ttc)
                accel_samples.append((ego.lat_accel_mps2, ego.accel_mps2))
            if raw.collisions > start_collisions or not raw.on_asphalt:
                reason = "collision" if raw.collisions > start_collisions else "offroad"
                break
            if progress >= route_m:
                reason = "route_complete"
                break

        collisions = int(sim._raw.collisions) - start_collisions
        emerg = sim.solver_diagnostics.emergency_damped_count
        rc = float(np.clip(progress / route_m, 0, 1))
        jerk = np.diff(np.asarray(accel_samples), axis=0) / 0.05 if len(accel_samples) > 1 else np.zeros((1, 2))
        lat, lon = np.sqrt(np.mean(jerk**2, axis=0))
        safety = 45.0 - min(45.0, 45 * bool(collisions or emerg) + max(0., 1.5 - min_ttc) * 10)
        comfort = max(0., 20.0 - 1.4 * max(0., lat - 4.0) - 1.2 * max(0., lon - 5.0))
        score = min(35.0 if collisions else 100.0, safety + comfort + 15.0 + 20.0 * rc)
        return {
            "map_id": map_id, "seed": seed, "traffic_count": count, "asphalt_mu": mu,
            "route_m": route_m, "duration_s": duration_s, "score": float(score),
            "route_completion_pct": 100 * rc, "collision": bool(collisions), "min_ttc_s": min_ttc,
            "rms_lat_jerk_mps3": float(lat), "rms_lon_jerk_mps3": float(lon), "solver_emerg_count": emerg,
            "termination_reason": reason,
        }
    finally:
        sim.close()


def evaluate_published_strategy(catalog, strategy_id: str, *, suite=FLAGSHIP_EVAL_SUITE,
                                excluded_seeds=(), vehicle_id="gr86-2022-premium-6mt",
                                require_full_coverage: bool = False) -> dict:
    """对实际 Game 推理包按 120 Hz 物理步进闭环评测。"""
    from driving_systems.profile import VehicleDrivingSystemProfile

    entry = catalog.strategies[strategy_id]
    if not entry.compatible:
        raise ValueError(f"评测策略包无效：{entry.incompatible_reason}")
    residual = entry.manifest["action_contract"] == "residual-frenet-2d-v1"
    profile = VehicleDrivingSystemProfile(
        driver_policy_id=strategy_id, planner_id="frenet_lattice" if residual else "none",
        tracker_id="mpc" if residual else "none",
    )
    name, cases = load_publish_suite(suite)
    excluded = set(excluded_seeds)
    if not cases or any(type(case["seed"]) is not int or case["seed"] < 10000 or case["seed"] in excluded
                        for case in cases):
        raise ValueError("发布评测须使用独立的留出种子（至少 10000，且未用于训练）")
    if len({(case["map_id"], case["seed"]) for case in cases}) != len(cases):
        raise ValueError("评测套件含重复场景与种子")
    coverage_failures = publish_coverage_failures(cases)
    if require_full_coverage and coverage_failures:
        raise ValueError("发布评测套件未满足最低发布覆盖门槛：" + "；".join(coverage_failures))
    episodes = [_evaluate_runtime_episode(catalog, profile, vehicle_id, case) for case in cases]
    metrics = {
        "mean_score": float(np.mean([e["score"] for e in episodes])),
        "route_completion_pct": float(np.mean([e["route_completion_pct"] for e in episodes])),
        "collision_rate_pct": float(100 * np.mean([e["collision"] for e in episodes])),
        "min_ttc_s": min(e["min_ttc_s"] for e in episodes),
        "rms_lat_jerk_mps3": max(e["rms_lat_jerk_mps3"] for e in episodes),
        "rms_lon_jerk_mps3": max(e["rms_lon_jerk_mps3"] for e in episodes),
        "solver_emerg_count": sum(e["solver_emerg_count"] for e in episodes),
    }
    failures = []
    for key, limit in PUBLISH_EVAL_THRESHOLDS.items():
        value = metrics[key]
        too_low = key in ("mean_score", "route_completion_pct", "min_ttc_s")
        if not math.isfinite(value) or (value < limit if too_low else value > limit):
            failures.append(f"{key}={value:.3g}，阈值 {limit:g}")
    failures.extend(
        f'{ep["map_id"]}/{ep["seed"]} {ep["termination_reason"]}' for ep in episodes
        if ep["termination_reason"] != "route_complete"
    )
    validated_maps = sorted({
        map_id for map_id in {ep["map_id"] for ep in episodes}
        if all(
            ep["termination_reason"] == "route_complete" and not ep["collision"]
            for ep in episodes if ep["map_id"] == map_id
        )
    })
    return {
        "schema": "coastal-lab-publish-eval-v1", "suite": name, "vehicle_id": vehicle_id,
        "status": "unvalidated" if failures else "validated", **metrics,
        "full_publish_coverage": not coverage_failures, "coverage_failures": coverage_failures,
        "validated_maps": validated_maps,
        "thresholds": PUBLISH_EVAL_THRESHOLDS, "episodes": episodes, "failures": failures,
        "created_utc": datetime.now(UTC).isoformat(),
    }
