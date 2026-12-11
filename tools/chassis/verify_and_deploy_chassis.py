"""L3 底盘稳定控制策略标准化研发、自动评测与免编译一键部署工具。

完整闭环：
  1. 脚手架生成（--init）：生成符合插件契约的可运行底盘控制器源码模板；
  2. 契约校验 + 试验台 5 工况基准对标（对比 stock_esc / coord_abs_dyc v4.0）+ 三旗舰图 120 Hz C++20 门禁；
  3. 导出 JSON + HTML 评测报告；
  4. --deploy：原子部署至 user_data()/chassis-controllers/<id>.py 并写入 .eval.json 摘要，
     试验台与已打包的 UE5 Shipping 独立版均零改代码、零重编自动发现加载；
  5. --activate：可选同步装配至当前 UE5 座驾工作区（design-loop/vehicle.json），保留 L1/L2 智驾配置。
"""

from __future__ import annotations

import argparse
import html
import json
import math
import os
import shutil
import sys
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from tempfile import mkstemp
from types import SimpleNamespace

REPO_ROOT = Path(__file__).resolve().parents[2]
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from career_garage import saved_vehicle
from chassis_registry import (
    ChassisControllerSpec,
    build_chassis_controller,
    chassis_plugins_dir,
    get_chassis_spec,
    load_chassis_plugin,
    refresh_chassis_registry,
)
from driving_systems.profile import ChassisConfig
from game_fast_backend import FastGameSimulation
from lab_experiment import LabExperiment, LabOptions
from vehicle_designs import vehicle_design
from vehicle_state import FIXED_DT, Control, VehicleCommand
from vehicle_workspace import WorkspaceVehicle, workspace_vehicle_path

FLAGSHIP_MAPS = ("coastal-corridor", "mountain-touge", "metro-interchange")

BENCHMARK_SUITES: dict[str, tuple[tuple[str, str, dict], ...]] = {
    "quick": (
        (
            "cornering_braking",
            "定圆弯道制动 (85 km/h)",
            {"maneuver": "cornering_braking", "speed_kph": 85.0, "friction": 0.85, "radius_m": 80.0, "onset": 2.0, "duration": 9.0},
        ),
        (
            "sine_with_dwell",
            "FMVSS 126 正弦停滞",
            {"maneuver": "sine_with_dwell", "speed_kph": 80.0, "friction": 0.90, "steering_deg": 8.0, "sine_freq_hz": 0.7, "duration": 4.5},
        ),
    ),
    "standard": (
        (
            "cornering_braking",
            "定圆弯道制动 (85 km/h)",
            {"maneuver": "cornering_braking", "speed_kph": 85.0, "friction": 0.85, "radius_m": 80.0, "onset": 2.0, "duration": 9.0},
        ),
        (
            "mu_jump_cornering_braking",
            "对接附着弯道制动 (0.85→0.35)",
            {"maneuver": "mu_jump_cornering_braking", "speed_kph": 80.0, "friction": 0.85, "right_friction": 0.35, "radius_m": 80.0, "onset": 2.0, "duration": 11.0},
        ),
        (
            "split_braking",
            "对开附着制动 (0.85 / 0.30)",
            {"maneuver": "split_braking", "speed_kph": 90.0, "friction": 0.85, "right_friction": 0.30, "onset": 0.5, "duration": 11.0},
        ),
        (
            "sine_with_dwell",
            "FMVSS 126 正弦停滞",
            {"maneuver": "sine_with_dwell", "speed_kph": 80.0, "friction": 0.90, "steering_deg": 8.0, "sine_freq_hz": 0.7, "duration": 4.5},
        ),
        (
            "fishhook",
            "NHTSA 鱼钩抗侧翻",
            {"maneuver": "fishhook", "speed_kph": 80.0, "friction": 0.90, "steering_deg": 8.0, "duration": 5.0},
        ),
    ),
}

PLUGIN_TEMPLATE = '''"""自定义 L3 底盘稳定控制器插件：{name}（{id}）。

通过 CoastalDrive 标准化研发工具验证并部署：
    .venv/Scripts/python.exe tools/chassis/verify_and_deploy_chassis.py --controller <本文件路径> --deploy --activate
部署后无需修改任何游戏代码，也无需重编 UE5，试验台与 UE5 海岸车库均自动热加载。
"""

from __future__ import annotations

import math
from dataclasses import replace

from chassis_controllers import (
    DEFAULT_CONTROLLER_PARAMS,
    V4_CONTROLLER_PARAMS,
    ABSSlipLimiter,
    allocate_coordinated_d,
    compute_2dof_reference,
    extract_controller_input,
    wheel_brake_capacities,
    wheel_yaw_lever_arms_iso,
)
from vehicle_state import VehicleCommand

WHEELS = ("fl", "fr", "rl", "rr")

CHASSIS_SPEC = {{
    "id": "{id}",
    "name": "{name}",
    "short_name": "{short_name}",
    "subtitle": "{subtitle}",
    "hud_tag": "{hud_tag}",
    "lab_tag": "{hud_tag}",
    "takeover_tag": "外置接管",
    "versions": [],
    "feedbacks": ["truth", "sensor_ekf", "observer"],
    "default_feedback": "sensor_ekf",
    "handles_coasting": True,
}}


class CustomChassisController:
    """示例状态反馈 + 摩擦椭圆 QP 分配底盘稳定控制器（可直接在此替换你的控制律）。"""

    def __init__(self, *, feedback_source: str = "truth", allow_coasting_tv: bool = True) -> None:
        self.strategy = "{hud_tag}"
        self.feedback_source = feedback_source
        self.allow_coasting_tv = bool(allow_coasting_tv)
        self.params = V4_CONTROLLER_PARAMS
        self.abs_limiter = ABSSlipLimiter(DEFAULT_CONTROLLER_PARAMS)
        self.config = None
        self.options = None
        self._estimate = None
        self._last_telemetry: dict = {{}}

    def set_estimate(self, estimate) -> None:
        self._estimate = estimate

    def reset(self, config, options, initial_snapshot) -> None:
        del initial_snapshot
        self.config = config
        self.options = options
        self.abs_limiter.reset()
        self._last_telemetry = {{}}

    def compute(self, snapshot, command: VehicleCommand, time_s: float, dt: float) -> VehicleCommand:
        del time_s
        config = self.config
        if config is None:
            return command
        inp = extract_controller_input(
            snapshot, config, feedback_source=self.feedback_source, estimate=self._estimate,
        )
        speed = float(inp.speed_mps)
        braking = command.brake > 0.05 and speed > 1.5
        if not braking and (not self.allow_coasting_tv or speed < 6.0):
            self.abs_limiter.reset()
            self._last_telemetry = {{"coasting_tv_active": False, "mz_cmd_nm": 0.0}}
            return command

        r_ref, _, _ = compute_2dof_reference(inp, config, self.params)
        yaw_err = r_ref - inp.r_radps
        beta = inp.beta_rad
        beta_ex = math.copysign(max(0.0, abs(beta) - math.radians(2.0)), beta)

        # ISO 坐标系状态反馈控制律（可替换为你的 LQR / MPC / H∞ / 滑模控制律）
        mz_des = 4800.0 * yaw_err + 14000.0 * beta_ex
        mz_limit = 6400.0 if braking else 4600.0
        mz_des = max(-mz_limit, min(mz_limit, mz_des))

        if not braking:
            if abs(yaw_err) < 0.08 and abs(beta_ex) < 1e-4:
                self._last_telemetry = {{"coasting_tv_active": False, "mz_cmd_nm": 0.0}}
                return command
            demand_brake = 0.0
        else:
            demand_brake = float(command.brake)

        f_cap = wheel_brake_capacities(config)
        lever = wheel_yaw_lever_arms_iso(config, inp.wheel_steer_rad)
        abs_mu = inp.wheel_mu if inp.wheel_mu is not None else inp.mu_est
        u_abs, abs_act, _ = self.abs_limiter.step(inp.wheel_kappa, speed, abs_mu, dt)
        if not braking:
            u_abs = tuple(min(0.68, float(u)) for u in u_abs)
        alloc = allocate_coordinated_d(
            demand_brake, mz_des, inp, config, f_cap, lever, u_abs,
            self.params, constraint_mode="ellipse", yaw_err_radps=yaw_err,
        )
        pressures = alloc["pressures"]
        f_cmd = alloc["f_cmd"]
        mz_alloc = sum(lever[i] * f_cmd[i] for i in range(4))
        telem = {{
            "mz_cmd_nm": mz_des,
            "mz_alloc_delta_nm": float(alloc.get("mz_alloc_delta_nm", mz_alloc)),
            "coasting_tv_active": (not braking) and max(pressures) > 0.03,
            "dyc_active": abs(mz_des) > 80.0,
        }}
        for idx, w in enumerate(WHEELS):
            telem[f"abs_act_{{w}}"] = bool(abs_act[idx])
            telem[f"p_cmd_{{w}}"] = pressures[idx]
        self._last_telemetry = telem
        return replace(command, wheel_brakes=pressures)

    def telemetry(self) -> dict:
        return self._last_telemetry


def create_controller(*, version: str = "", feedback_source: str = "truth", allow_coasting_tv: bool = True):
    del version
    return CustomChassisController(feedback_source=feedback_source, allow_coasting_tv=allow_coasting_tv)
'''


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = mkstemp(dir=path.parent, prefix=f".{path.stem}-", suffix=".tmp")
    tmp = Path(name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def init_controller_scaffold(
    target: Path,
    *,
    controller_id: str,
    name: str,
    short_name: str = "",
    subtitle: str = "自定义 L3 策略",
    hud_tag: str = "",
    overwrite: bool = False,
) -> Path:
    """生成标准化可运行 L3 底盘控制器插件模板，并立即通过契约加载自检。"""
    if target.exists() and not overwrite:
        raise FileExistsError(f"目标文件已存在：{target}（加 --overwrite 可覆盖）")
    short = (short_name or name[:6]).strip()
    tag = (hud_tag or controller_id.upper().replace("_", "-")).strip()
    content = PLUGIN_TEMPLATE.format(
        id=controller_id,
        name=name.strip(),
        short_name=short,
        subtitle=subtitle.strip(),
        hud_tag=tag,
    )
    _atomic_write_text(target, content)
    # 立即自检生成的文件符合 CHASSIS_SPEC 契约
    load_chassis_plugin(target)
    return target


def verify_controller_contract(spec: ChassisControllerSpec) -> dict:
    """校验控制器接口契约：reset/set_estimate/compute/telemetry、输出边界 [0,1] 及确定性。"""
    design = vehicle_design("reference-rwd")
    sim = FastGameSimulation(
        track="coastal",
        road_shape="coastal-corridor",
        seed=0,
        traffic_count=0,
        config=design.config,
    )
    try:
        snap = sim.snapshot()
    finally:
        sim.close()

    options_stub = SimpleNamespace(
        friction=float(design.config.road_friction),
        right_friction=float(design.config.road_friction),
        abs_enabled=True,
        esc_enabled=True,
        maneuver="manual",
    )
    from chassis_observer import ChassisObserver
    from lab_state_estimator import (
        AutomotiveSensorModel,
        LabEstimatorParams,
        LabStateEstimator,
    )

    ekf_est = ChassisObserver(snap, design.config, seed=100).observe(snap)
    nominal = replace(design.config, tire_model="isotropic_circle")
    sensor = AutomotiveSensorModel(nominal, seed=42)
    estimator = LabStateEstimator(nominal, params=LabEstimatorParams(mu_init=nominal.road_friction))
    car = snap.player
    omegas = tuple(w.relative_omega for w in car.wheel_dynamics)
    sensor.reset(omegas)
    estimator.reset(
        u0_mps=car.speed,
        v0_mps=-abs(car.speed) * math.tan(math.radians(car.dynamics.sideslip)),
        r0_radps=car.dynamics.yaw_rate,
        initial_omegas=omegas,
    )
    obs_est = estimator.step(sensor.sample_snapshot(snap, (0.0,) * 4, FIXED_DT), FIXED_DT)
    est_by_fb = {"truth": None, "sensor_ekf": ekf_est, "observer": obs_est}

    versions = spec.versions or ("",)
    feedbacks = spec.feedbacks or ("truth",)
    checked_combos = 0
    for ver in versions:
        for fb in feedbacks:
            c1 = build_chassis_controller(spec.id, version=ver, feedback_source=fb, allow_coasting_tv=True, spec=spec)
            c2 = build_chassis_controller(spec.id, version=ver, feedback_source=fb, allow_coasting_tv=True, spec=spec)
            for method in ("reset", "set_estimate", "compute", "telemetry"):
                if not callable(getattr(c1, method, None)):
                    raise TypeError(f"控制器缺少必需方法：{method}()")
            c1.reset(design.config, options_stub, snap)
            c2.reset(design.config, options_stub, snap)
            est = est_by_fb.get(fb)
            c1.set_estimate(est)
            c2.set_estimate(est)
            cmd = VehicleCommand(steering=6.0, throttle=0.0, brake=0.95, direction=1)
            out1 = c1.compute(snap, cmd, 1.0, FIXED_DT)
            out2 = c2.compute(snap, cmd, 1.0, FIXED_DT)
            if not isinstance(out1, VehicleCommand):
                raise TypeError("compute() 须返回 VehicleCommand 实例")
            if out1.wheel_brakes is not None:
                if len(out1.wheel_brakes) != 4:
                    raise ValueError("wheel_brakes 须为 4 轮元组")
                for p in out1.wheel_brakes:
                    if not math.isfinite(float(p)) or not (0.0 <= float(p) <= 1.0):
                        raise ValueError(f"wheel_brakes 压力越界或非有限：{out1.wheel_brakes!r}")
            if out1.wheel_brakes != out2.wheel_brakes:
                raise ValueError(f"同输入下控制输出非确定性：{ver}/{fb}")
            telem = c1.telemetry()
            if not isinstance(telem, dict):
                raise TypeError("telemetry() 须返回字典")
            checked_combos += 1
    return {
        "ok": True,
        "id": spec.id,
        "name": spec.name,
        "versions": list(spec.versions),
        "feedbacks": list(spec.feedbacks),
        "checked_combos": checked_combos,
    }


def _run_lab_trial(
    maneuver_kwargs: dict,
    *,
    vehicle_id: str,
    mode: str,
    version: str,
    feedback: str,
    spec: ChassisControllerSpec | None = None,
) -> dict:
    is_stock = mode == "stock_esc"
    opts = LabOptions(
        vehicle_id=vehicle_id,
        abs_enabled=is_stock,
        esc_enabled=is_stock,
        controller_mode="native" if is_stock else mode,
        controller_version=version or "v4.0",
        feedback_source=feedback,
        **maneuver_kwargs,
    )
    ctrl = None if is_stock else build_chassis_controller(
        mode, version=version, feedback_source=feedback, allow_coasting_tv=True, spec=spec,
    )
    exp = LabExperiment(opts, controller=ctrl, backend="fast_cpp")
    try:
        while not exp.done:
            exp.step()
        summary = exp.summary()
        betas = [abs(float(r["beta"])) for r in exp.samples if r.get("beta") is not None]
        max_beta = max(betas) if betas else 0.0
        min_fz = min(
            (min(float(r.get(k, 1000.0)) for k in ("fz_fl", "fz_fr", "fz_rl", "fz_rr")) for r in exp.samples),
            default=0.0,
        )
        dist = summary.get("stopping_distance_m")
        return {
            "reason": exp.reason,
            "stopping_distance_m": None if dist is None else round(float(dist), 2),
            "max_beta_deg": round(max_beta, 2),
            "min_fz_n": round(min_fz, 1),
            "sine_passed": summary.get("sine_with_dwell_passed"),
            "active_steps": sum(
                1
                for t in exp.controller_trace
                if t and (t.get("coasting_tv_active") or t.get("dyc_active") or abs(float(t.get("mz_alloc_delta_nm", 0.0))) > 60.0)
            ),
        }
    finally:
        exp.close()


def run_lab_benchmarks(
    spec: ChassisControllerSpec,
    *,
    suite: str = "standard",
    vehicle_id: str = "reference-rwd",
    feedbacks: tuple[str, ...] | None = None,
    version: str = "",
) -> list[dict]:
    """在 120 Hz C++20 试验台跑候选控制器并与 stock_esc / coord_abs_dyc v4.0 对标。"""
    cases = BENCHMARK_SUITES[suite]
    cand_ver = version or spec.default_version
    fbs = feedbacks if feedbacks is not None else tuple(fb for fb in ("truth", "sensor_ekf") if fb in (spec.feedbacks or ("truth",)))
    if not fbs:
        fbs = (spec.default_feedback or "truth",)
    rows: list[dict] = []
    for case_id, title, kwargs in cases:
        stock_res = _run_lab_trial(kwargs, vehicle_id=vehicle_id, mode="stock_esc", version="v4.0", feedback="truth")
        coord_res = _run_lab_trial(kwargs, vehicle_id=vehicle_id, mode="coord_abs_dyc", version="v4.0", feedback="truth")
        cand_by_fb = {
            fb: _run_lab_trial(kwargs, vehicle_id=vehicle_id, mode=spec.id, version=cand_ver, feedback=fb, spec=spec)
            for fb in fbs
        }
        rows.append({
            "case_id": case_id,
            "title": title,
            "stock_esc": stock_res,
            "coord_abs_dyc": coord_res,
            "candidate": cand_by_fb,
        })
    return rows


def run_flagship_game_gate(
    spec: ChassisControllerSpec,
    *,
    vehicle_id: str = "gr86-2022-premium-6mt",
    feedback: str = "",
    version: str = "",
    maps: tuple[str, ...] = FLAGSHIP_MAPS,
) -> dict:
    """三旗舰图 120 Hz C++20 游戏实车门禁：零紧急阻尼、全有限状态、真实介入检验。"""
    design = vehicle_design(vehicle_id)
    fb = feedback or spec.default_feedback or "sensor_ekf"
    ver = version or spec.default_version
    profile = {"mode": spec.id, "feedback": fb}
    if spec.versions:
        profile["version"] = ver

    # 临时注册以供 FastGameSimulation 校验与构造（未部署到磁盘时也支持独立门禁测试）
    import chassis_registry as reg

    prev_entry = reg._REGISTRY.get(spec.id)
    prev_sig = reg._CACHE_SIGNATURE
    reg._REGISTRY[spec.id] = spec
    reg._CACHE_SIGNATURE = reg._dir_signature(chassis_plugins_dir())
    results: list[dict] = []
    ok = True
    try:
        for map_id in maps:
            sim = FastGameSimulation(
                track="coastal",
                road_shape=map_id,
                seed=0,
                traffic_count=0,
                config=design.config,
                controller_profile=profile,
            )
            try:
                intervened = 0
                max_speed = 0.0
                for step_idx in range(360):
                    if step_idx < 150:
                        ctrl = Control(steering=0.0, throttle=0.85, brake=0.0)
                    elif step_idx < 250:
                        ctrl = Control(steering=0.45, throttle=0.20, brake=0.0)
                    else:
                        ctrl = Control(steering=0.35, throttle=0.0, brake=0.85)
                    sim.step(ctrl, FIXED_DT)
                    snap = sim.snapshot()
                    p = snap.player
                    if not (math.isfinite(p.speed) and all(math.isfinite(v) for v in p.position)):
                        raise ValueError(f"{map_id} 出现非有限车辆状态")
                    max_speed = max(max_speed, abs(float(p.speed)))
                    if p.stability_state.active or any(b.abs_active for b in p.brake_states):
                        intervened += 1
                diag = sim.solver_diagnostics
                emerg = int(diag.emergency_damped_count)
                map_ok = emerg == 0 and intervened > 0
                ok = ok and map_ok
                results.append({
                    "map_id": map_id,
                    "ok": map_ok,
                    "emergency_damped_count": emerg,
                    "intervention_ticks": intervened,
                    "peak_speed_kph": round(max_speed * 3.6, 1),
                })
            finally:
                sim.close()
    finally:
        if prev_entry is None:
            reg._REGISTRY.pop(spec.id, None)
        else:
            reg._REGISTRY[spec.id] = prev_entry
        reg._CACHE_SIGNATURE = prev_sig
    return {"ok": ok, "vehicle_id": vehicle_id, "feedback": fb, "version": ver, "maps": results}


def build_eval_summary(spec: ChassisControllerSpec, benchmarks: list[dict], gate: dict) -> str:
    """生成用于 UE5 海岸车库与 sidecar 的一行精炼评测摘要。"""
    parts: list[str] = []
    cb = next((row for row in benchmarks if row["case_id"] == "cornering_braking"), None)
    if cb is not None:
        truth = cb["candidate"].get("truth") or next(iter(cb["candidate"].values()))
        dist = truth.get("stopping_distance_m")
        beta = truth.get("max_beta_deg")
        if dist is not None:
            parts.append(f"弯道制动 {dist:.1f} m / β {beta:.1f}°")
    swd = next((row for row in benchmarks if row["case_id"] == "sine_with_dwell"), None)
    if swd is not None:
        truth = swd["candidate"].get("truth") or next(iter(swd["candidate"].values()))
        if truth.get("sine_passed") is not None:
            parts.append("正弦停滞 PASS" if truth["sine_passed"] else "正弦停滞 FAIL")
    passed_maps = sum(1 for m in gate["maps"] if m["ok"])
    parts.append(f"旗舰图门禁 {passed_maps}/{len(gate['maps'])} · emerg=0")
    return " · ".join(parts) if parts else f"{spec.name} 已通过自动验收"


def render_html_report(report: dict) -> str:
    spec = report["spec"]
    rows_html = []
    for row in report["benchmarks"]:
        st = row["stock_esc"]
        cd = row["coord_abs_dyc"]
        cand_cells = []
        for fb, res in row["candidate"].items():
            dist = f"{res['stopping_distance_m']:.2f} m" if res["stopping_distance_m"] is not None else res["reason"]
            swd = "" if res["sine_passed"] is None else (" · PASS" if res["sine_passed"] else " · FAIL")
            cand_cells.append(f"<b>{html.escape(fb)}</b>: {dist} / |β|={res['max_beta_deg']:.2f}°{swd}")
        st_dist = f"{st['stopping_distance_m']:.2f} m" if st["stopping_distance_m"] is not None else st["reason"]
        cd_dist = f"{cd['stopping_distance_m']:.2f} m" if cd["stopping_distance_m"] is not None else cd["reason"]
        rows_html.append(
            f"<tr><td>{html.escape(row['title'])}</td>"
            f"<td>{st_dist} / |β|={st['max_beta_deg']:.2f}°</td>"
            f"<td>{cd_dist} / |β|={cd['max_beta_deg']:.2f}°</td>"
            f"<td>{'<br>'.join(cand_cells)}</td></tr>"
        )
    gate_rows = "".join(
        f"<tr><td>{html.escape(m['map_id'])}</td><td>{'PASS' if m['ok'] else 'FAIL'}</td>"
        f"<td>{m['emergency_damped_count']}</td><td>{m['intervention_ticks']}</td><td>{m['peak_speed_kph']} km/h</td></tr>"
        for m in report["game_gate"]["maps"]
    )
    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<title>L3 底盘策略验收报告 · {html.escape(spec['display_name'])}</title>
<style>
body {{ font-family: "Microsoft YaHei", system-ui, sans-serif; margin: 28px; color: #1a2330; background: #f6f8fb; }}
.card {{ background: #fff; border: 1px solid #d7e0ea; border-radius: 10px; padding: 18px 22px; margin-bottom: 18px; }}
table {{ width: 100%; border-collapse: collapse; margin-top: 10px; font-size: 14px; }}
th, td {{ border: 1px solid #e1e8f0; padding: 8px 10px; text-align: left; }}
th {{ background: #f0f4f9; }}
.ok {{ color: #0f7b4b; font-weight: 700; }}
.fail {{ color: #b91c1c; font-weight: 700; }}
</style>
</head>
<body>
<div class="card">
  <h2>{html.escape(spec['display_name'])}（<code>{html.escape(spec['id'])}</code>）</h2>
  <p>生成时间：{html.escape(report['generated_at'])} ｜ 综合摘要：<b>{html.escape(report['eval_summary'])}</b></p>
  <p>验收结论：<span class="{'ok' if report['passed'] else 'fail'}">{'PASS（允许部署）' if report['passed'] else 'FAIL（拦截部署）'}</span></p>
</div>
<div class="card">
  <h3>1. 试验台 120 Hz C++20 极限工况基准对比</h3>
  <table>
    <thead><tr><th>工况</th><th>原厂 ESC</th><th>协调 ABS-DYC v4.0</th><th>候选策略（{html.escape(spec['short_name'])}）</th></tr></thead>
    <tbody>{''.join(rows_html)}</tbody>
  </table>
</div>
<div class="card">
  <h3>2. 三旗舰图 120 Hz C++20 游戏实车门禁</h3>
  <table>
    <thead><tr><th>地图</th><th>结论</th><th>紧急阻尼步</th><th>真实介入拍数</th><th>峰值车速</th></tr></thead>
    <tbody>{gate_rows}</tbody>
  </table>
</div>
</body>
</html>
"""


def deploy_controller_plugin(
    source_path: Path,
    spec: ChassisControllerSpec,
    report: dict,
    *,
    plugins_dir: Path | None = None,
) -> Path:
    """将验收通过的插件原子部署到 chassis-controllers 目录并写入评测 sidecar。"""
    dest_dir = chassis_plugins_dir() if plugins_dir is None else Path(plugins_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest_py = dest_dir / f"{spec.id}.py"
    if source_path.resolve() != dest_py.resolve():
        fd, tmp_name = mkstemp(dir=dest_dir, prefix=f".{spec.id}-", suffix=".tmp")
        os.close(fd)
        tmp_path = Path(tmp_name)
        try:
            shutil.copy2(source_path, tmp_path)
            tmp_path.replace(dest_py)
        finally:
            tmp_path.unlink(missing_ok=True)
    _atomic_write_text(
        dest_py.with_suffix(".eval.json"),
        json.dumps(report, ensure_ascii=False, indent=2) + "\n",
    )
    _atomic_write_text(dest_py.with_suffix(".report.html"), render_html_report(report))
    refresh_chassis_registry()
    return dest_py


def activate_controller_on_workspace(
    spec: ChassisControllerSpec,
    *,
    feedback: str = "",
    version: str = "",
    workspace_path: Path | None = None,
) -> WorkspaceVehicle:
    """将已部署控制器装配到当前 UE5 座驾（保留 L1/L2 智驾配置与车辆硬件调校）。"""
    path = workspace_vehicle_path() if workspace_path is None else Path(workspace_path)
    vehicle = WorkspaceVehicle.load(path)
    if vehicle is None:
        vehicle = saved_vehicle(path)
    fb = feedback or spec.default_feedback or "sensor_ekf"
    ver = version or spec.default_version or "v4.0"
    profile = vehicle.driving_profile
    chassis = replace(
        ChassisConfig(
            mode=spec.id,
            version=ver,
            feedback=fb,
            abs_enabled=profile.chassis.abs_enabled,
            tcs_enabled=profile.chassis.tcs_enabled,
            esc_enabled=profile.chassis.esc_enabled,
        )
    )
    updated = vehicle.with_driving_system(replace(profile, preset_name="lab_custom", chassis=chassis))
    updated.save(path)
    return updated


def run_pipeline(
    *,
    controller_path: Path | None = None,
    mode_id: str | None = None,
    suite: str = "standard",
    vehicle_id: str = "reference-rwd",
    gate_vehicle_id: str = "gr86-2022-premium-6mt",
    feedbacks: tuple[str, ...] | None = None,
    report_dir: Path | None = None,
    deploy: bool = False,
    activate: bool = False,
    plugins_dir: Path | None = None,
    workspace_path: Path | None = None,
) -> dict:
    if controller_path is not None:
        spec = load_chassis_plugin(controller_path)
    elif mode_id is not None:
        spec = get_chassis_spec(mode_id)
        if spec is None or not spec.external_takeover:
            raise ValueError(f"未找到可用外置底盘控制器：{mode_id!r}")
    else:
        raise ValueError("须指定 --controller <插件路径> 或 --mode <内置ID>")

    contract = verify_controller_contract(spec)
    benchmarks = run_lab_benchmarks(spec, suite=suite, vehicle_id=vehicle_id, feedbacks=feedbacks)
    gate = run_flagship_game_gate(spec, vehicle_id=gate_vehicle_id)
    summary = build_eval_summary(spec, benchmarks, gate)

    # 门禁判定：契约通过 + 三图零紧急阻尼且有真实介入 + 正弦停滞（若在套件内）未失稳
    swd_ok = True
    for row in benchmarks:
        if row["case_id"] == "sine_with_dwell":
            truth = row["candidate"].get("truth") or next(iter(row["candidate"].values()))
            if truth.get("sine_passed") is False:
                swd_ok = False
    passed = bool(contract["ok"] and gate["ok"] and swd_ok)
    report = {
        "schema": "coastal-chassis-eval-v1",
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "passed": passed,
        "eval_summary": summary,
        "spec": spec.to_catalog_dict(),
        "contract": contract,
        "benchmarks": benchmarks,
        "game_gate": gate,
        "deployed_path": None,
        "activated_workspace": None,
    }

    out_dir = report_dir if report_dir is not None else (REPO_ROOT / "logs" / "chassis-eval" / spec.id)
    _atomic_write_text(out_dir / "summary.json", json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    _atomic_write_text(out_dir / "report.html", render_html_report(report))

    if deploy:
        if controller_path is None:
            raise ValueError("--deploy 仅适用于外部插件文件（--controller）")
        if not passed:
            raise RuntimeError(f"门禁未通过，已拦截部署：{summary}")
        deployed = deploy_controller_plugin(controller_path, spec, report, plugins_dir=plugins_dir)
        report["deployed_path"] = str(deployed)
        _atomic_write_text(out_dir / "summary.json", json.dumps(report, ensure_ascii=False, indent=2) + "\n")

    if activate:
        if not passed:
            raise RuntimeError(f"门禁未通过，已拦截装配：{summary}")
        if controller_path is not None and not deploy and get_chassis_spec(spec.id) is None:
            raise RuntimeError("请同时传入 --deploy 后再 --activate，以确保游戏可发现该插件")
        updated = activate_controller_on_workspace(spec, workspace_path=workspace_path)
        report["activated_workspace"] = str(workspace_path or workspace_vehicle_path())
        report["activated_design_id"] = updated.design_id
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="CoastalDrive L3 底盘控制策略研发、门禁验收与免编译部署工具")
    parser.add_argument("--init", type=Path, help="生成标准化底盘控制器插件源码模板到指定路径")
    parser.add_argument("--id", help="配合 --init 使用的控制器唯一 ID（小写字母/数字/下划线）")
    parser.add_argument("--name", help="配合 --init 使用的控制器显示名称")
    parser.add_argument("--short-name", default="", help="配合 --init 使用的 UE5 车库三栏短名（建议 <=6 汉字）")
    parser.add_argument("--subtitle", default="自定义 L3 策略", help="配合 --init 使用的 UE5 车库副标题")
    parser.add_argument("--hud-tag", default="", help="配合 --init 使用的 HUD/试验台短标")
    parser.add_argument("--overwrite", action="store_true", help="配合 --init 覆盖已存在的模板文件")
    parser.add_argument("--controller", type=Path, help="待验收/部署的外部底盘控制器 .py 插件路径")
    parser.add_argument("--mode", help="对已注册底盘控制器（内置或已部署插件）执行回归验收")
    parser.add_argument("--suite", choices=tuple(BENCHMARK_SUITES), default="standard", help="试验台基准套件（quick / standard）")
    parser.add_argument("--feedbacks", default="", help="逗号分隔的反馈源（默认 truth,sensor_ekf）")
    parser.add_argument("--report-dir", type=Path, help="报告输出目录（默认 logs/chassis-eval/<id>）")
    parser.add_argument("--deploy", action="store_true", help="门禁通过后自动部署到 user_data()/chassis-controllers/")
    parser.add_argument("--activate", action="store_true", help="同步装配至当前 UE5 座驾（保留 L1/L2 智驾配置）")
    args = parser.parse_args(argv)

    if args.init is not None:
        if not args.id or not args.name:
            parser.error("--init 须同时指定 --id 与 --name")
        created = init_controller_scaffold(
            args.init,
            controller_id=args.id,
            name=args.name,
            short_name=args.short_name,
            subtitle=args.subtitle,
            hud_tag=args.hud_tag,
            overwrite=args.overwrite,
        )
        print(f"已生成并自检 L3 底盘控制器模板：{created}")
        return 0

    fb_tuple = tuple(x.strip() for x in args.feedbacks.split(",") if x.strip()) if args.feedbacks else None
    report = run_pipeline(
        controller_path=args.controller,
        mode_id=args.mode,
        suite=args.suite,
        feedbacks=fb_tuple,
        report_dir=args.report_dir,
        deploy=args.deploy,
        activate=args.activate,
    )
    print(f"[{'PASS' if report['passed'] else 'FAIL'}] {report['spec']['display_name']} ({report['spec']['id']})")
    print(f"  摘要：{report['eval_summary']}")
    for row in report["benchmarks"]:
        parts = []
        for fb, r in row["candidate"].items():
            if r["stopping_distance_m"] is not None:
                metric = f"{r['stopping_distance_m']:.2f}m"
            elif r["sine_passed"] is not None:
                metric = "PASS" if r["sine_passed"] else "FAIL"
            else:
                metric = str(r["reason"])
            parts.append(f"{fb}: {metric} / β={r['max_beta_deg']:.2f}°")
        print(f"  - {row['title']}: {' | '.join(parts)}")
    for m in report["game_gate"]["maps"]:
        print(
            f"  - 旗舰图 {m['map_id']}: {'PASS' if m['ok'] else 'FAIL'} "
            f"(emerg={m['emergency_damped_count']}, 介入={m['intervention_ticks']} 拍, 峰速={m['peak_speed_kph']} km/h)"
        )
    if report["deployed_path"]:
        print(f"  已热部署至：{report['deployed_path']}（无需重编 UE5，车库点「刷新策略库」即可见）")
    if report["activated_workspace"]:
        print(f"  已装配至当前 UE5 座驾：{report['activated_workspace']}")
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
