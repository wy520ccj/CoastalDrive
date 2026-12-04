"""从已完成试验记录计算工程指标；未满足工况条件时保留原因。"""

import math
from dataclasses import replace
from itertools import pairwise
from statistics import mean

from iso_ride import rough_road_ride_analysis
from lab_maneuvers import CIRCLE_BRAKING_MANEUVERS, evaluate_iso_3888_2_cones, fishhook_completed
from theory_baselines import (
    braking_curves,
    constant_speed_fuel_curve,
    fit_quasi_steady_understeer,
    linear_handling_baseline,
    power_balance_curves,
    theoretical_stop_distance,
)
from vehicle_designs import vehicle_design

VERSION = "coastal-engineering-metrics-v3"
WHEELS = ("fl", "fr", "rl", "rr")
NEW_BRAKING_MANEUVERS = (*CIRCLE_BRAKING_MANEUVERS, "step_steer_braking")
DELAYED_BRAKING_MANEUVERS = ("ride_braking", *NEW_BRAKING_MANEUVERS)
BRAKING_MANEUVERS = ("braking", "split_braking", *DELAYED_BRAKING_MANEUVERS)


def metric(key, label, unit, value, note, window=None):
    return {"key": key, "label": label, "unit": unit, "value": value,
            "status": "available" if value is not None else "unavailable",
            "note": note, "window": window}


def brake_start_index(rows, maneuver):
    """延迟制动取首次进入正式制动前的真实样本；原立即制动协议保留初样本。"""
    if maneuver not in DELAYED_BRAKING_MANEUVERS:
        return 0
    if maneuver == "steady_cornering_braking":
        latch = next((i for i, row in enumerate(rows) if row.get("phase") == "brake_latch"), None)
        if latch is not None:
            return latch
        first_brake = next((i - 1 for i, row in enumerate(rows[1:], 1) if row.get("phase") == "braking"), None)
        return first_brake
    return next((index-1 for index, row in enumerate(rows[1:], 1) if row["brake_request"] > 0.), None)


def mfdd(rows, positions, maneuver, reason):
    """速度/路径交点线性插值，80%→10%区间内不能反向增速。"""
    invalid = lambda note: metric("mfdd", "充分发出平均减速度", "m/s²", None, note)
    if maneuver not in BRAKING_MANEUVERS:
        return invalid("仅适用于制动工况")
    if reason in ("failed", "collision", "reset"):
        return invalid("试验异常终止，无有效统计指标")
    reference = brake_start_index(rows,maneuver)
    if reference is None:
        return invalid("尚未施加制动请求")
    reference_time = rows[reference]["time"]
    rows,positions = rows[reference:],positions[reference:]
    initial = rows[0]["horizontal_speed"]
    if initial <= 1:
        return invalid("初速不足 1 m/s")
    distances = [0.]
    for previous, current in pairwise(positions):
        distances.append(distances[-1]+math.dist(previous[:2], current[:2]))
    crossings = []
    for ratio in (.8, .1):
        target = ratio*initial
        for index in range(1, len(rows)):
            before, after = rows[index-1]["horizontal_speed"], rows[index]["horizontal_speed"]
            if before > target >= after:
                fraction = (before-target)/(before-after)
                crossings.append((index, rows[index-1]["time"]+fraction*(rows[index]["time"]-rows[index-1]["time"]),
                                  distances[index-1]+fraction*(distances[index]-distances[index-1])))
                break
        else:
            return invalid(f"未达到 {ratio:.0%} 初速")
    start, end = crossings
    if end[0] <= start[0] or end[2] <= start[2]:
        return invalid("区间路径或采样点不足")
    if any(rows[i]["horizontal_speed"] > rows[i-1]["horizontal_speed"]+1e-6
           for i in range(start[0]+1, end[0]+1)):
        return invalid("80%–10% 初速区间内存在增速，未构成连续制动过程")
    value = ((.8*initial)**2-(.1*initial)**2)/(2*(end[2]-start[2]))
    return metric("mfdd", "充分发出平均减速度", "m/s²", value,
                  "按水平路径距离计算的 80%–10% 初速区间平均减速度"
                  + ("（对开附着弯道路径）" if maneuver == "split_braking" else "")
                  + ("（凸起路面工况，以制动请求前瞬时速度为基准）" if maneuver=="ride_braking" else ""),
                  {"start_s": start[1], "end_s": end[1], "start_m": start[2], "end_m": end[2],
                   "start_speed_mps": .8*initial, "end_speed_mps": .1*initial,
                   "reference_time_s":reference_time,"reference_speed_mps":initial})


def yaw_gain(rows, maneuver, onset, reason):
    invalid = lambda note, window=None: metric("yaw_gain", "稳态横摆增益", "1/s", None, note, window)
    if maneuver not in ("step_steer", "circle", "constant_radius"):
        return invalid("需要固定转角或定圆稳态工况")
    if reason in ("failed", "collision", "reset"):
        return invalid("试验异常终止")
    end = rows[-1]["time"]
    if end < onset+2:
        return invalid("需要转向开始至少2s，尾窗至少1s")
    tail = [row for row in rows if row["time"] >= end-1-1e-9]
    speed = mean(row["horizontal_speed"] for row in tail)
    delta = mean(math.radians(row["steering"]) for row in tail)
    right_yaw = mean(-row["yaw"] for row in tail)
    speed_span = max(row["horizontal_speed"] for row in tail)-min(row["horizontal_speed"] for row in tail)
    delta_span = math.radians(max(row["steering"] for row in tail)-min(row["steering"] for row in tail))
    yaw_span = max(row["yaw"] for row in tail)-min(row["yaw"] for row in tail)
    window = {"start_s": tail[0]["time"], "end_s": end, "mean_speed_mps": speed,
              "speed_span_mps": speed_span, "mean_roadwheel_angle_rad": delta,
              "angle_span_rad": delta_span, "mean_right_yaw_radps": right_yaw, "yaw_span_radps": yaw_span}
    if speed <= 1 or abs(delta) < math.radians(.1) or abs(right_yaw) < .005:
        return invalid("速度/实际转角/横摆响应不足", window)
    # 这些为本工作台的公开分析条件，不冒用法规或商业软件合格阈值。
    if speed_span > .02*speed or delta_span > max(math.radians(.02), .02*abs(delta)) or yaw_span > .05*abs(right_yaw):
        return invalid("末 1 s 窗口未达稳态：车速与转角峰峰波动须 ≤ 2%，横摆角速度 ≤ 5%（转角绝对容差 0.02°）", window)
    return metric("yaw_gain", "稳态横摆增益", "1/s", right_yaw/delta,
                  "右转为正：世界 Z 轴横摆角速度与实际中心前轮转角之比（rad/s / rad）", window)


def cg_motion(player):
    """取整车质心位置与速度，兼容刚体和独立轮心模型。"""
    state = player.unsprung_state
    if state is None:
        return player.position, player.velocity
    return state.total_center_position, state.total_center_velocity


def _finite(value):
    return float(value) if value is not None and math.isfinite(value) else None


def _resolve_config(options, config):
    if config is not None:
        return config
    resolved = vehicle_design(options.get("vehicle_id", "reference-rwd")).config
    if options.get("friction") is not None:
        resolved = replace(resolved, road_friction=float(options["friction"]))
    if options.get("cg_height") is not None:
        resolved = replace(resolved, center_of_mass_height=float(options["cg_height"]))
    if options.get("tire_reference_load") is not None:
        resolved = replace(resolved, tire_reference_load=float(options["tire_reference_load"]))
    return resolved


def iso_ride_analysis(snapshots, options, reason, config):
    """ISO 8608 随机路面下的 ISO 2631-1 Wk 加权平顺性与频谱分析。"""
    definitions = (
        ("iso.awz_rms", "Wk 加权垂向加速度 RMS", "m/s²"),
        ("iso.unweighted_rms", "未加权垂向加速度 RMS", "m/s²"),
        ("iso.sprung_peak_hz", "车身偏频主峰", "Hz"),
        ("iso.unsprung_peak_hz", "车轮跳动频峰", "Hz"),
        ("iso.dynamic_load_fl", "FL 相对动载", "1"),
        ("iso.travel_rms_mm", "悬架动挠度 RMS", "mm"),
    )
    issue = (
        "需要标准等级随机路面工况（iso_rough_road）"
        if options.get("maneuver") != "iso_rough_road"
        else "试验异常终止" if reason in ("failed", "collision", "reset")
        else None
    )
    if issue is not None:
        return {
            "metrics": [metric(key, label, unit, None, issue) for key, label, unit in definitions],
            "discomfort_level": None,
            "notes": issue,
        }
    result = rough_road_ride_analysis(snapshots, config)
    if result["status"] != "available":
        return {
            "metrics": [metric(key, label, unit, None, result["note"]) for key, label, unit in definitions],
            "discomfort_level": None,
            "notes": result["note"],
        }
    level = result["discomfort_level"]
    values = (
        _finite(result["awz_rms_mps2"]),
        _finite(result["unweighted_az_rms_mps2"]),
        _finite(result["sprung_peak_hz"]),
        _finite(result["unsprung_peak_hz"]),
        _finite(result["dynamic_load_ratio_fl"]),
        _finite(result["suspension_travel_rms_mm"]),
    )
    notes_list = (
        f"ISO 2631-1 Wk 加权均方根，主观舒适度：{level}",
        "跳过起步瞬态后的簧上垂向加速度标准差，未加权",
        "Welch PSD 在 0.5–4.0 Hz 簧载频段主峰值频率",
        "6.0–25.0 Hz 非簧载轮跳主峰（未启用独立轮心时无轮心加速度）"
        if result["unsprung_peak_hz"] is None
        else "Welch PSD 在 6.0–25.0 Hz 非簧载频段轮跳主峰",
        "左前轮法向力标准差 σ_Fd 与初始静载 G0 之比",
        "左前轮悬架压缩行程波动均方根（mm）",
    )
    extra = "；当前为刚体悬架，未输出非簧载轮跳频峰" if result["unsprung_peak_hz"] is None else ""
    return {
        "metrics": [
            metric(key, label, unit, value, note)
            for (key, label, unit), value, note in zip(definitions, values, notes_list, strict=True)
        ],
        "discomfort_level": level,
        "notes": f"{result['note']}；主观舒适度分级：{level}{extra}。",
    }


def theory_analysis(motion_rows, options, reason, config):
    """汇总《汽车理论》动力/经济/制动/二自由度操稳解析基线及准稳态扫点对账。"""
    pb = power_balance_curves(config)
    fuel = constant_speed_fuel_curve(config)
    mu = float(options.get("friction", config.road_friction))
    cfg_mu = replace(config, road_friction=mu) if mu != config.road_friction else config
    bc = braking_curves(cfg_mu)
    eff_at_mu = braking_curves(cfg_mu, phi_grid=(mu,))["efficiency"][0]
    hb = linear_handling_baseline(config)

    maneuver = options.get("maneuver")
    abs_flag = bool(options.get("abs_enabled", config.braking.abs_enabled)) or (
        options.get("controller_mode") == "coord_abs_dyc"
    )
    stop_speed_kph = (
        float(options["speed_kph"])
        if maneuver in BRAKING_MANEUVERS and float(options.get("speed_kph", 0.0)) > 0.0
        else 100.0
    )
    stop_dist = theoretical_stop_distance(stop_speed_kph, mu, cfg_mu, abs_enabled=abs_flag)
    us = (
        fit_quasi_steady_understeer(motion_rows, config, radius_m=options.get("radius_m"))
        if maneuver == "quasi_steady_circle" and reason not in ("failed", "collision", "reset")
        else None
    )

    max_grade_drive = pb["max_grade_1st_drive"]
    max_grade_adhesion = pb["max_grade_1st_adhesion"]
    max_grade_pct = _finite(min(max_grade_drive, max_grade_adhesion) * 100.0)
    k_sim = _finite(us["K_sim_deg_per_g"]) if us is not None else None
    k_delta = _finite(us["K_delta_deg_per_g"]) if us is not None else None
    qs_note = (
        us["note"] if us is not None
        else "需准稳态定圆扫点工况（quasi_steady_circle）且无异常终止"
    )

    items = (
        ("theory.vmax", "理论最高车速", "km/h", _finite(pb["v_max_kph"]),
         "最高挡驱动力与滚动/空气阻力平衡车速（超红线则截断到红线车速）"),
        ("theory.time_0_100", "理论 0–100 加速", "s", _finite(pb["time_0_100_s"]),
         "平路全油门理想换挡数值积分，含旋转质量换算系数 δ"),
        ("theory.max_grade", "1 挡最大爬坡度", "%", max_grade_pct,
         f"取 1 挡动力极限({max_grade_drive * 100:.1f}%)与附着极限({max_grade_adhesion * 100:.1f}%)较小值"),
        ("theory.phi0", "同步附着系数 φ0", "1", _finite(bc["phi_0"]),
         f"φ0=(Lβ−b)/hg；当前 μ={mu:.2f} 先抱死轴：{bc['first_lock_axle']}"),
        ("theory.brake_eff", "当前 μ 制动效率", "1", _finite(eff_at_mu),
         f"按固定制动力分配 β={bc['beta']:.2f} 在 μ={mu:.2f} 下的理论效率"),
        ("theory.stop_dist", "理论制动距离", "m", _finite(stop_dist),
         f"初速 {stop_speed_kph:g} km/h、μ={mu:.2f}、{'开启' if abs_flag else '关闭'}ABS 且计入滞后 τb"),
        ("theory.k_lin", "理论不足转向度 K_lin", "deg/g", _finite(hb["K_deg_per_g"]),
         "二自由度线性单轨理论（含已启用的悬架 K&C 跳动前束与外倾增量）"),
        ("theory.u_ch", "特征车速 u_ch", "km/h", _finite(hb["u_ch_kph"]),
         "仅 K_lin>0 时存在；对应横摆角速度增益最大值车速"),
        ("theory.k_sim", "扫点实算 K_sim", "deg/g", k_sim, qs_note),
        ("theory.k_delta", "实算与理论差 ΔK", "deg/g", k_delta,
         f"K_sim − K_lin；R²={us['r2']:.4f}" if us is not None and us["r2"] is not None else qs_note),
    )
    metrics_list = [metric(key, label, unit, val, note) for key, label, unit, val, note in items]

    pb_clean = {**pb, "max_grade_1st_drive": _finite(max_grade_drive)}
    bc_clean = {**bc, "stop_distance_100kph_m": _finite(bc["stop_distance_100kph_m"])}
    lock_label = {"front": "前轴先抱死", "rear": "后轴先抱死", "simultaneous": "前后同时抱死"}.get(
        bc["first_lock_axle"], bc["first_lock_axle"]
    )
    notes = (
        f"I–β 线在 μ={mu:.2f} 下判定：{lock_label}"
        + (f"（φ0={bc['phi_0']:.3f}）" if bc["phi_0"] is not None else "")
        + f"；理论制动按 {stop_speed_kph:g} km/h（{'ABS' if abs_flag else '无ABS'}）计算。"
        + (f" 准稳态拟合：{qs_note}。" if us is not None else "")
    )
    return {
        "metrics": metrics_list,
        "curves": {
            "power_balance": pb_clean,
            "fuel_economy": fuel,
            "braking": bc_clean,
            "handling": hb,
            "quasi_steady": us,
        },
        "notes": notes,
    }


def engineering_analysis(rows, snapshots, options, reason, *, config=None):
    # 原记录的刚体通道保持；新模型的制动距离/稳态速度取整车质量加权CG。
    resolved_config = _resolve_config(options, config)
    motion_rows, positions = [], []
    for row, snapshot in zip(rows, snapshots, strict=True):
        position, velocity = cg_motion(snapshot.player)
        motion_rows.append({**row, "horizontal_speed": math.hypot(*velocity[:2])}
                           if snapshot.player.unsprung_state is not None else row)
        positions.append(position)
    results = [mfdd(motion_rows, positions, options["maneuver"], reason),
               yaw_gain(motion_rows, options["maneuver"], options["onset"], reason)]
    for key, label, unit in (("beta", "峰值车身侧偏", "deg"), ("roll", "峰值车身侧倾", "deg"),
                             ("ltr_front", "峰值前轴左右轮荷差比", "1"), ("ltr_rear", "峰值后轴左右轮荷差比", "1")):
        values = [abs(row[key]) for row in rows if row[key] is not None]
        results.append(metric(key, label, unit, max(values) if values else None,
                              "全程仿真步绝对峰值；轮荷转移率定义为 (Fz,R − Fz,L)/(Fz,R + Fz,L)"))
    for wheel in WHEELS:
        values = [row[f"utilization_{wheel}"] for row in rows[1:] if row[f"utilization_{wheel}"] is not None]
        results.append(metric(f"utilization_{wheel}", f"峰值附着利用率 {wheel.upper()}", "1",
                              max(values) if values else None,
                              "末机械子步轮胎平面合力与当步附着上限之比 √(Fx²+Fy²)/D"))
    return {
        "version": VERSION,
        "metrics": results,
        "ride": ride_analysis(rows, snapshots, options, reason),
        "iso_ride": iso_ride_analysis(snapshots, options, reason, resolved_config),
        "theory": theory_analysis(motion_rows, options, reason, resolved_config),
        "standard": standard_maneuver_analysis(motion_rows, snapshots, options, reason, resolved_config),
        "braking_phase": braking_phase_metrics(motion_rows, snapshots, options, reason),
    }


def classify_outcome(reason: str | None) -> str:
    """将仿真终止原因显式归类为四类互不混淆的实验结果分类。"""
    if reason in ("infeasible_precheck", "steady_state_not_reached"):
        return "not_admitted"
    if reason == "failed":
        return "numerical_failure"
    if reason in ("collision", "reset"):
        return "collision_or_reset"
    return "normal_completed"


def braking_phase_metrics(rows, snapshots, options, reason, *, brake_onset_tick=None,
                          controller_trace=None, instability_beta_deg=15.0,
                          valid_beta_min_speed_mps=2.0):
    """仅统计正式制动段（>= onset）的减速、稳定、轨迹与执行器指标，严禁混入入弯段数据。

    明确分离实验结果分类（normal_completed / numerical_failure / not_admitted / collision_or_reset）
    与物理失稳判定（physical_instability，默认在有效车速 >= 2.0 m/s 区间判定以排除极低速 atan2 放大）。
    """
    maneuver = options["maneuver"]
    brake_demand = float(options.get("brake_demand", 1.0))
    outcome_category = classify_outcome(reason)
    if maneuver not in BRAKING_MANEUVERS:
        return {"available": False, "outcome_category": outcome_category, "note": "仅适用于制动工况"}
    if outcome_category == "not_admitted":
        return {
            "available": False,
            "reason": reason,
            "outcome_category": outcome_category,
            "physical_instability": False,
            "note": "未通过可行域预筛或入弯稳态判据，未进入正式制动阶段",
        }
    onset = brake_start_index(rows, maneuver) if brake_onset_tick is None else int(brake_onset_tick)
    if onset is None or onset >= len(rows) - 1:
        return {
            "available": False,
            "reason": reason,
            "outcome_category": outcome_category,
            "physical_instability": False,
            "note": "记录中未包含正式制动阶段样本",
        }

    b_rows = rows[onset:]
    b_snaps = snapshots[onset:]
    positions = [cg_motion(s.player)[0] for s in b_snaps]
    braking_dist = sum(math.dist(a[:2], b[:2]) for a, b in pairwise(positions))
    braking_time = float(b_rows[-1]["time"]) - float(b_rows[0]["time"])
    onset_speed = float(b_rows[0]["horizontal_speed"])
    end_speed = float(b_rows[-1]["horizontal_speed"])
    mean_decel = ((onset_speed ** 2 - end_speed ** 2) / (2.0 * braking_dist)) if braking_dist > 1e-6 else None
    mfdd_res = mfdd(rows, [cg_motion(s.player)[0] for s in snapshots], maneuver, reason)

    # 1. 全制动段峰值侧偏角（保留完整原始信息）及发生时刻/车速
    full_beta_pts = [
        (abs(float(r["beta"])), float(r["time"]) - float(b_rows[0]["time"]), float(r["horizontal_speed"]))
        for r in b_rows if r.get("beta") is not None
    ]
    if full_beta_pts:
        peak_beta, peak_beta_time, peak_beta_speed = max(full_beta_pts, key=lambda item: item[0])
    else:
        peak_beta = peak_beta_time = peak_beta_speed = None

    # 2. 有效车速区间（v >= valid_beta_min_speed_mps）峰值侧偏角及失稳过程指标
    valid_beta_pts = [
        (abs(float(r["beta"])), float(r["time"]) - float(b_rows[0]["time"]), float(r["horizontal_speed"]))
        for r in b_rows
        if r.get("beta") is not None and float(r["horizontal_speed"]) >= valid_beta_min_speed_mps
    ]
    if valid_beta_pts:
        valid_peak_beta, valid_peak_beta_time, valid_peak_beta_speed = max(
            valid_beta_pts, key=lambda item: item[0]
        )
    else:
        valid_peak_beta = valid_peak_beta_time = valid_peak_beta_speed = None

    instab_pts = [item for item in valid_beta_pts if item[0] >= instability_beta_deg]
    instability_onset_time = instab_pts[0][1] if instab_pts else None
    instability_onset_speed = instab_pts[0][2] if instab_pts else None
    dt_step = (
        (float(b_rows[1]["time"]) - float(b_rows[0]["time"])) if len(b_rows) > 1 else 1.0 / 120.0
    )
    instability_duration = len(instab_pts) * dt_step

    # 3. 累计航向变化（由制动段横摆角速度积分，直接识别车身旋转幅度，避免 ±180° 跳变）
    cumulative_heading_rad = 0.0
    for prev_r, cur_r in pairwise(b_rows):
        dt_i = float(cur_r["time"]) - float(prev_r["time"])
        cumulative_heading_rad += 0.5 * (float(prev_r["yaw"]) + float(cur_r["yaw"])) * dt_i
    cumulative_heading_deg = math.degrees(cumulative_heading_rad)

    yaws = [abs(float(r["yaw"])) for r in b_rows]
    rolls = [abs(float(r["roll"])) for r in b_rows]
    p_errs = [abs(float(r["path_error"])) for r in b_rows if r.get("path_error") is not None]

    wheel_stats = {}
    for w in WHEELS:
        kappas = [float(r[f"kappa_{w}"]) for r in b_rows[1:] if r.get(f"kappa_{w}") is not None]
        utils = [float(r[f"utilization_{w}"]) for r in b_rows[1:] if r.get(f"utilization_{w}") is not None]
        pressures = [float(r[f"pressure_{w}"]) for r in b_rows]
        tv = sum(abs(b - a) for a, b in pairwise(pressures))
        wheel_stats[w] = {
            "min_kappa": min(kappas) if kappas else None,
            "peak_utilization": max(utils) if utils else None,
            "pressure_tv": tv,
        }

    yaw_err_rmse = yaw_err_max = None
    if controller_trace is not None and len(controller_trace) >= len(rows):
        b_trace = controller_trace[onset:]
        errs = []
        for r, t in zip(b_rows, b_trace, strict=True):
            if isinstance(t, dict):
                ref = t.get("r_ref_radps", t.get("ref_yaw_rate_radps"))
                if ref is not None:
                    errs.append(abs(float(r["yaw"]) - float(ref)))
        if errs:
            yaw_err_rmse = math.sqrt(sum(e * e for e in errs) / len(errs))
            yaw_err_max = max(errs)

    physical_instability = valid_peak_beta is not None and valid_peak_beta >= instability_beta_deg
    return {
        "available": True,
        "reason": reason,
        "outcome_category": outcome_category,
        "physical_instability": physical_instability,
        "onset_tick": onset,
        "onset_time_s": float(b_rows[0]["time"]),
        "onset_speed_mps": onset_speed,
        "onset_speed_kph": onset_speed * 3.6,
        "end_speed_mps": end_speed,
        "brake_demand_ratio": brake_demand,
        "braking_duration_s": braking_time,
        "braking_distance_m": braking_dist,
        "stopping_distance_m": braking_dist if reason == "stopped" else None,
        "stopping_time_s": braking_time if reason == "stopped" else None,
        "mean_decel_mps2": mean_decel,
        "mfdd_mps2": mfdd_res["value"],
        "peak_abs_beta_deg": peak_beta,
        "peak_beta_time_s": peak_beta_time,
        "peak_beta_speed_mps": peak_beta_speed,
        "valid_beta_min_speed_mps": valid_beta_min_speed_mps,
        "valid_speed_peak_abs_beta_deg": valid_peak_beta,
        "valid_peak_beta_time_s": valid_peak_beta_time,
        "valid_peak_beta_speed_mps": valid_peak_beta_speed,
        "instability_onset_time_s": instability_onset_time,
        "instability_onset_speed_mps": instability_onset_speed,
        "instability_duration_s": instability_duration,
        "cumulative_heading_change_deg": cumulative_heading_deg,
        "peak_abs_yaw_rate_radps": max(yaws) if yaws else None,
        "peak_abs_roll_deg": max(rolls) if rolls else None,
        "braking_mean_path_error_m": (sum(p_errs) / len(p_errs)) if p_errs else None,
        "braking_max_path_error_m": max(p_errs) if p_errs else None,
        "path_error_note": "相对原定圆半径 R 的几何径向偏离；定转角减速自然会改变转弯半径，不能直接等同于横向失稳。",
        "yaw_rate_rmse_radps": yaw_err_rmse,
        "yaw_rate_max_err_radps": yaw_err_max,
        "wheels": wheel_stats,
        "instability_flag": physical_instability,
        "instability_threshold_beta_deg": instability_beta_deg,
    }


def braking_control_diagnostics(iso_samples, controller_trace, nominal_config, *,
                                onset_tick: int | None, valid_min_speed_mps: float = 2.0) -> dict:
    """统计正式制动段对称物理与控制跟踪指标（同时面向 A/B/C/D 及消融组，区分指令解与实际轮胎输出）。

    说明：不同策略制动时长不同，本函数同时输出累计时长（s）与时长归一化占比/均方根（ratio/RMSE），
    并在口径上将“后级独立限压冲突”与“摩擦圆约束饱和 / ABS 滑移干预 / 实际力跟踪误差”分开记账。
    """
    from chassis_controllers import wheel_yaw_lever_arms_iso
    from vehicle_steering import wheel_angles

    if onset_tick is None or onset_tick >= len(iso_samples) - 1:
        return {"available": False}

    b_iso = iso_samples[onset_tick + 1 :]
    b_tr = controller_trace[onset_tick + 1 :] if controller_trace is not None else [None] * len(b_iso)
    n_total = min(len(b_iso), len(b_tr))
    if n_total == 0:
        return {"available": False}

    dt_step = (
        float(iso_samples[onset_tick + 1]["time_s"]) - float(iso_samples[onset_tick]["time_s"])
        if onset_tick + 1 < len(iso_samples) else 1.0 / 120.0
    )
    t_tot = float(nominal_config.brake_torque)
    front_s = float(nominal_config.front_brake_share)
    rear_s = 1.0 - front_s
    wheel_t_max = (0.5 * t_tot * front_s, 0.5 * t_tot * front_s, 0.5 * t_tot * rear_s, 0.5 * t_tot * rear_s)

    conflict_ticks = 0
    fx_rem_sat_ticks = 0
    abs_active_ticks = 0
    any_sat_ticks = 0
    slip_exceed_target_ticks = 0
    slip_over_20_ticks = 0
    valid_ticks = 0

    fb_des_list = []
    fb_alloc_list = []
    fx_act_list = []
    fb_cmd_err_sq = []
    fx_act_vs_des_sq = []
    fx_act_vs_cmd_sq = []
    mz_des_sq = []
    mz_alloc_err_sq = []
    mz_act_err_sq = []
    mz_gap_sq = []
    util_vals = []
    max_brake_slip = 0.0
    clipped_nm_vals = []
    fy_est_err_f_sq = []
    fy_est_err_r_sq = []

    act_torques_seq = []
    cmd_pressures_seq = []

    for i in range(n_total):
        s = b_iso[i]
        tr = b_tr[i]
        if not isinstance(tr, dict):
            continue
        v_h = float(s["horizontal_speed_mps"])
        # 实际制动执行器力矩与指令压力序列（全制动段用于转矩变化率统计）
        cur_t = tuple(float(s[f"pressure_{w}"]) * wheel_t_max[idx] for idx, w in enumerate(WHEELS))
        cur_p_cmd = tuple(float(tr.get(f"p_cmd_{w}", s[f"pressure_{w}"])) for w in WHEELS)
        act_torques_seq.append(cur_t)
        cmd_pressures_seq.append(cur_p_cmd)

        if tr.get("abs_dyc_conflict_wheels", 0) > 0:
            conflict_ticks += 1
        if tr.get("fx_rem_sat_wheels", 0) > 0:
            fx_rem_sat_ticks += 1
        if any(bool(tr.get(f"abs_act_{w}", False)) for w in WHEELS):
            abs_active_ticks += 1
        if tr.get("abs_dyc_conflict_wheels", 0) > 0 or tr.get("fx_rem_sat_wheels", 0) > 0:
            any_sat_ticks += 1
        clipped_nm_vals.append(float(tr.get("abs_dyc_clipped_nm", 0.0)))

        if v_h < valid_min_speed_mps:
            continue
        valid_ticks += 1

        # 由 ISO 中心前轮转角还原四轮 ISO 转角并计算实际轮胎纵向力与实际差动横摆力矩
        ack_cd = wheel_angles(-float(s["delta_deg"]), nominal_config)
        steer_iso = (math.radians(-ack_cd[0]), math.radians(-ack_cd[1]), 0.0, 0.0)
        lever_arms = wheel_yaw_lever_arms_iso(nominal_config, steer_iso)

        fx_act_w = tuple(-float(s[f"fx_{w}_N"]) for w in WHEELS)
        fx_act_tot = sum(fx_act_w[idx] * math.cos(steer_iso[idx]) for idx in range(4))
        mz_fx_act = sum(lever_arms[idx] * fx_act_w[idx] for idx in range(4))

        fb_des = float(tr.get("fb_des_N", 0.0))
        fb_alloc = float(tr.get("fb_alloc_N", 0.0))
        mz_des = float(tr.get("mz_des_nm", 0.0))
        mz_alloc = float(tr.get("mz_alloc_nm", 0.0))

        fb_des_list.append(fb_des)
        fb_alloc_list.append(fb_alloc)
        fx_act_list.append(fx_act_tot)
        fb_cmd_err_sq.append((fb_alloc - fb_des) ** 2)
        fx_act_vs_des_sq.append((fx_act_tot - fb_des) ** 2)
        fx_act_vs_cmd_sq.append((fx_act_tot - fb_alloc) ** 2)

        mz_des_sq.append(mz_des ** 2)
        mz_alloc_err_sq.append((mz_alloc - mz_des) ** 2)
        mz_act_err_sq.append((mz_fx_act - mz_des) ** 2)
        mz_gap_sq.append((mz_fx_act - mz_alloc) ** 2)

        lam_ref = float(tr.get("abs_target_slip", 0.12))
        kappas = [s.get(f"kappa_{w}") for w in WHEELS]
        slips = [max(0.0, -float(k)) for k in kappas if k is not None]
        if slips:
            step_max_slip = max(slips)
            max_brake_slip = max(max_brake_slip, step_max_slip)
            if step_max_slip > lam_ref + 0.015:
                slip_exceed_target_ticks += 1
            if step_max_slip > 0.20:
                slip_over_20_ticks += 1

        for idx, w in enumerate(WHEELS):
            u_val = s.get(f"utilization_{w}")
            if u_val is not None:
                util_vals.append(float(u_val))
            fy_ctrl = tr.get(f"fy_ctrl_{w}_N")
            if fy_ctrl is not None:
                # controller_trace[k] 由 tick k-1 快照输入计算，故与前一拍真实 Fy 严格同拍对齐
                prev_s = iso_samples[onset_tick + i]
                err_sq = (float(fy_ctrl) - float(prev_s[f"fy_{w}_N"])) ** 2
                if idx < 2:
                    fy_est_err_f_sq.append(err_sq)
                else:
                    fy_est_err_r_sq.append(err_sq)

    # 制动转矩与指令压力变化量（同时给总变差与时长归一化变化率 RMS）
    torque_tv = 0.0
    torque_rate_sq = []
    cmd_rate_sq = []
    for prev_t, cur_t in pairwise(act_torques_seq):
        for a, b in zip(prev_t, cur_t, strict=True):
            torque_tv += abs(b - a)
            torque_rate_sq.append(((b - a) / dt_step) ** 2)
    for prev_p, cur_p in pairwise(cmd_pressures_seq):
        for a, b in zip(prev_p, cur_p, strict=True):
            cmd_rate_sq.append(((b - a) / dt_step) ** 2)

    def _rmse(sq_list):
        return math.sqrt(sum(sq_list) / len(sq_list)) if sq_list else None

    total_dur = len(act_torques_seq) * dt_step
    valid_dur = valid_ticks * dt_step
    n_counted = max(len(act_torques_seq), 1)
    n_valid = max(valid_ticks, 1)

    return {
        "available": True,
        "braking_ticks": len(act_torques_seq),
        "braking_duration_s": total_dur,
        "valid_speed_ticks": valid_ticks,
        "valid_speed_duration_s": valid_dur,
        "valid_min_speed_mps": valid_min_speed_mps,
        # 冲突与饱和指标（区分独立限压裁剪与摩擦圆上限饱和）
        "abs_dyc_conflict_ticks": conflict_ticks,
        "abs_dyc_conflict_duration_s": conflict_ticks * dt_step,
        "abs_dyc_conflict_ratio": conflict_ticks / n_counted,
        "mean_abs_dyc_clipped_nm": (sum(clipped_nm_vals) / len(clipped_nm_vals)) if clipped_nm_vals else 0.0,
        "fx_rem_sat_ticks": fx_rem_sat_ticks,
        "fx_rem_sat_duration_s": fx_rem_sat_ticks * dt_step,
        "fx_rem_sat_ratio": fx_rem_sat_ticks / n_counted,
        "abs_active_ticks": abs_active_ticks,
        "abs_active_duration_s": abs_active_ticks * dt_step,
        "abs_active_ratio": abs_active_ticks / n_counted,
        "any_constraint_sat_ratio": any_sat_ticks / n_counted,
        # 总制动力跟踪（指令解 vs 实际轮胎输出，v >= valid_min_speed_mps）
        "fb_des_mean_N": (sum(fb_des_list) / len(fb_des_list)) if fb_des_list else None,
        "fb_alloc_mean_N": (sum(fb_alloc_list) / len(fb_alloc_list)) if fb_alloc_list else None,
        "fx_actual_mean_N": (sum(fx_act_list) / len(fx_act_list)) if fx_act_list else None,
        "fb_cmd_deficit_mean_N": (
            (sum(fb_des_list) - sum(fb_alloc_list)) / len(fb_des_list) if fb_des_list else None
        ),
        "fx_actual_deficit_mean_N": (
            (sum(fb_des_list) - sum(fx_act_list)) / len(fb_des_list) if fb_des_list else None
        ),
        "fb_cmd_rmse_N": _rmse(fb_cmd_err_sq),
        "fx_actual_vs_des_rmse_N": _rmse(fx_act_vs_des_sq),
        "fx_actual_vs_cmd_rmse_N": _rmse(fx_act_vs_cmd_sq),
        # 横摆力矩跟踪（期望 vs QP/分配指令 vs 实际轮胎差动纵向力矩）
        "mz_des_rms_nm": _rmse(mz_des_sq),
        "mz_alloc_err_rmse_nm": _rmse(mz_alloc_err_sq),
        "mz_fx_actual_err_rmse_nm": _rmse(mz_act_err_sq),
        "mz_alloc_vs_actual_rmse_nm": _rmse(mz_gap_sq),
        # 滑移率超限与实际摩擦圆利用率
        "slip_exceed_target_duration_s": slip_exceed_target_ticks * dt_step,
        "slip_exceed_target_ratio": slip_exceed_target_ticks / n_valid,
        "slip_over_20pct_duration_s": slip_over_20_ticks * dt_step,
        "slip_over_20pct_ratio": slip_over_20_ticks / n_valid,
        "max_brake_slip_valid": max_brake_slip,
        "mean_actual_utilization": (sum(util_vals) / len(util_vals)) if util_vals else None,
        "peak_actual_utilization": max(util_vals) if util_vals else None,
        # 制动转矩/指令波动（总变差与时长归一化变化率 RMS）
        "brake_torque_tv_total_nm": torque_tv,
        "brake_torque_rate_rms_nmps": _rmse(torque_rate_sq),
        "cmd_pressure_rate_rms_per_s": _rmse(cmd_rate_sq),
        # 侧向力输入误差（truth 模式约 0，sensor_ekf 量化轮荷比例估算假设的前/后轴误差）
        "fy_input_front_rmse_N": _rmse(fy_est_err_f_sq),
        "fy_input_rear_rmse_N": _rmse(fy_est_err_r_sq),
    }


def ride_analysis(rows, snapshots, options, reason):
    """单侧凸起的未加权运动与接地描述，不用ISO座椅舒适等级解释质心RMS。"""
    definitions = (("ride.body_rms","簧上垂向RMS","m/s²"),
                   ("ride.body_peak","簧上垂向峰值","m/s²"),
                   ("ride.hub_peak","轮心垂向峰值","m/s²"),
                   ("ride.max_travel","最大压缩行程","m"),
                   ("ride.unload_fraction","零轮荷采样比例","1"),
                   *((f"ride.min_load_{w}",f"最小施力轮荷 {w.upper()}","N") for w in WHEELS),
                   ("ride.load_cv_fl","FL动态轮荷比","1"))
    issue = ("需要实体凸起工况" if options["maneuver"] not in ("ride_bump","ride_braking") else
             "试验异常终止" if reason in ("failed","collision","reset") else
             "记录没有独立轮心观测" if any(s.player.unsprung_state is None for s in snapshots) else None)
    if issue is None:
        reached = [any(s.player.wheel_contacts[i].in_contact and s.player.wheel_contacts[i].contact_point[2]>0.
                       for s in snapshots) for i in (0,2)]
        if not all(reached):
            issue = "左前与左后轮尚未完整通过凸起段，请延长试验时长或调整初速与凸起距离"
    window = {"start_s":rows[0]["time"],"end_s":rows[-1]["time"],
              "basis":"覆盖全部仿真步；世界 Z 轴惯性加速度（未加权）"}
    if issue is not None:
        return {"metrics":[metric(key,label,unit,None,issue,window) for key,label,unit in definitions]}
    complete = rows[1:]
    body = [float(r["sprung_az"]) for r in complete if r["sprung_az"] is not None]
    hubs = [abs(float(r[f"hub_az_{w}"])) for r in complete for w in WHEELS if r[f"hub_az_{w}"] is not None]
    if not body or not hubs:
        return {"metrics":[metric(key,label,unit,None,"记录未包含垂向加速度通道",window) for key,label,unit in definitions]}
    static = float(rows[0]["load_fl"])
    values = (math.sqrt(mean(v*v for v in body)),max(map(abs,body)),max(hubs),
              max(r[f"travel_{w}"] for r in complete for w in WHEELS),
              sum(r[f"load_{w}"]<=0. for r in complete for w in WHEELS)/(4*len(complete)),
              *(min(r[f"load_{w}"] for r in complete) for w in WHEELS),
              math.sqrt(mean((float(r["load_fl"])-static)**2 for r in complete))/static if static>0. else None)
    notes = ("簧上质心世界 Z 轴惯性加速度未加权均方根值",
             "簧上质心世界 Z 轴惯性加速度绝对峰值", "四轮轮心世界 Z 轴惯性加速度绝对峰值",
             "轮心相对车身导向机构的最大压缩行程", "四轮法向载荷为零的离散采样步占比",
             *("末机械子步轮胎法向接触载荷最小值" for _ in WHEELS),
             "左前轮法向载荷相对初始静载的均方根波动比")
    return {"metrics":[metric(key,label,unit,float(value) if value is not None else None,note,window)
                       for (key,label,unit),value,note in zip(definitions,values,notes,strict=True)]}


STANDARD_MANEUVERS = (
    "full_throttle_accel",
    "coastdown",
    "sine_with_dwell",
    "iso_3888_2",
    "chirp_steer",
    "fishhook",
)


def _interp_at_time(rows, target_time: float, key: str) -> float | None:
    if not rows or target_time < float(rows[0]["time"]) - 1e-9 or target_time > float(rows[-1]["time"]) + 1e-9:
        return None
    for idx in range(len(rows) - 1):
        t0, t1 = float(rows[idx]["time"]), float(rows[idx + 1]["time"])
        if t0 - 1e-12 <= target_time <= t1 + 1e-12:
            v0, v1 = rows[idx].get(key), rows[idx + 1].get(key)
            if v0 is None or v1 is None:
                return None
            if abs(t1 - t0) <= 1e-12:
                return float(v0)
            frac = max(0.0, min(1.0, (target_time - t0) / (t1 - t0)))
            return float(v0) + frac * (float(v1) - float(v0))
    val = rows[-1].get(key)
    return None if val is None else float(val)


def _crossing_time(times: list[float], values: list[float], threshold: float) -> float | None:
    if not values or values[0] >= threshold:
        return None
    for idx in range(1, len(values)):
        if values[idx] >= threshold > values[idx - 1]:
            span = values[idx] - values[idx - 1]
            frac = 0.0 if span <= 1e-12 else (threshold - values[idx - 1]) / span
            return times[idx - 1] + frac * (times[idx] - times[idx - 1])
    return None


def _analyze_accel(rows, snapshots, config):
    times = [float(r["time"]) for r in rows]
    speeds_kph = [float(r["horizontal_speed"]) * 3.6 for r in rows]
    positions = [cg_motion(s.player)[0] for s in snapshots]
    dists = [0.0]
    for a, b in pairwise(positions):
        dists.append(dists[-1] + math.dist(a[:2], b[:2]))

    t0 = times[0]
    t60 = _crossing_time(times, speeds_kph, 60.0)
    t100 = _crossing_time(times, speeds_kph, 100.0)
    t400 = _crossing_time(times, dists, 400.0)
    v400 = _interp_at_time(rows, t400, "horizontal_speed") * 3.6 if t400 is not None else None
    peak_ax = max((float(r["ax"]) for r in rows[1:]), default=None)
    final_kph = speeds_kph[-1] if speeds_kph else None

    pb = power_balance_curves(config)
    theo_100 = _finite(pb.get("time_0_100_s"))
    delta_100 = (t100 - t0) - theo_100 if (t100 is not None and theo_100 is not None) else None

    items = [
        metric("std.accel_0_60", "0–60 km/h 加速时间", "s", None if t60 is None else t60 - t0,
               "水平车速由初态线性插值达到 60 km/h 的实算用时"),
        metric("std.accel_0_100", "0–100 km/h 加速时间", "s", None if t100 is None else t100 - t0,
               "水平车速由初态线性插值达到 100 km/h 的实算用时"),
        metric("std.accel_400m_time", "0–400 m 冲刺时间", "s", None if t400 is None else t400 - t0,
               "水平行驶路径累计达到 400 m 的实算用时"),
        metric("std.accel_400m_speed", "400 m 冲线车速", "km/h", v400,
               "通过 400 m 终点瞬间的水平车速"),
        metric("std.accel_peak_ax", "峰值纵向加速度", "m/s²", _finite(peak_ax),
               "加速全程纵向加速度最大值"),
        metric("std.accel_final_speed", "试验末速", "km/h", _finite(final_kph),
               "仿真结束瞬间的水平车速"),
        metric("std.accel_theory_delta", "实算−理论 0–100 偏差", "s", _finite(delta_100),
               f"相对《汽车理论》理想换挡解析值（{theo_100:.2f} s）的差值" if theo_100 is not None else "缺少理论 0–100 基准"),
    ]
    verdict = "DONE" if t100 is not None else "PARTIAL"
    notes = (
        f"直线全油门加速完成：0–100 km/h={t100 - t0:.2f} s" if t100 is not None
        else f"未在当前时长内达到 100 km/h（末速 {final_kph:.1f} km/h）"
    )
    return {"metrics": items, "verdict": verdict, "notes": notes}


def _analyze_coastdown(rows, config):
    import numpy as np

    times = np.array([float(r["time"]) for r in rows], dtype=np.float64)
    speeds = np.array([float(r["horizontal_speed"]) for r in rows], dtype=np.float64)
    start_kph = float(speeds[0] * 3.6) if speeds.size else None
    end_kph = float(speeds[-1] * 3.6) if speeds.size else None

    crr_est = cda_est = fit_r2 = crr_err = cda_err = None
    if speeds.size >= 40:
        decel = -np.gradient(speeds, times)
        mask = (times >= times[0] + 0.35) & (speeds >= 3.0) & np.isfinite(decel)
        v_fit = speeds[mask]
        d_fit = decel[mask]
        if v_fit.size >= 20 and float(np.ptp(v_fit)) > 0.8:
            design = np.column_stack([np.ones_like(v_fit), v_fit * v_fit])
            coeffs, *_ = np.linalg.lstsq(design, d_fit, rcond=None)
            c0, c2 = float(coeffs[0]), float(coeffs[1])
            pred = design @ coeffs
            ss_res = float(np.sum((d_fit - pred) ** 2))
            ss_tot = float(np.sum((d_fit - np.mean(d_fit)) ** 2))
            fit_r2 = 1.0 - ss_res / ss_tot if ss_tot > 1e-12 else None
            crr_est = c0 / 9.81
            cda_est = c2 * 2.0 * float(config.mass) / max(float(config.air_density), 1e-6)
            if float(config.rolling_coefficient) > 1e-9:
                crr_err = (crr_est - float(config.rolling_coefficient)) / float(config.rolling_coefficient) * 100.0
            cfg_cda = float(config.drag_coefficient) * float(config.frontal_area)
            if cfg_cda > 1e-9:
                cda_err = (cda_est - cfg_cda) / cfg_cda * 100.0

    items = [
        metric("std.coast_start_speed", "滑行初速", "km/h", _finite(start_kph), "空挡滑行起始瞬时车速"),
        metric("std.coast_end_speed", "滑行末速", "km/h", _finite(end_kph), "空挡滑行结束瞬时车速"),
        metric("std.coast_crr_est", "辨识等效滚阻系数 f̂", "1", _finite(crr_est),
               "由 −dv/dt = g·f̂ + (ρ·CdA/(2m))·v² 最小二乘反演（跳过前 0.35 s 脱挡瞬态）"),
        metric("std.coast_cda_est", "辨识等效风阻面积 CdA", "m²", _finite(cda_est),
               "滑行阻力二次项系数反演的等效空气阻力面积"),
        metric("std.coast_fit_r2", "滑行阻力拟合优度 R²", "1", _finite(fit_r2), "实算滑行减速度与二次阻力模型拟合优度"),
        metric("std.coast_crr_err_pct", "滚阻辨识相对误差", "%", _finite(crr_err),
               f"相对配置 rolling_coefficient={config.rolling_coefficient:.5f} 的偏差"),
        metric("std.coast_cda_err_pct", "风阻辨识相对误差", "%", _finite(cda_err),
               f"相对配置 Cd·A={config.drag_coefficient * config.frontal_area:.4f} m² 的偏差"),
    ]
    verdict = "DONE" if (fit_r2 is not None and fit_r2 >= 0.90) else "PARTIAL"
    notes = (
        f"滑行阻力反演完成：f̂={crr_est:.5f}，CdA={cda_est:.3f} m²，R²={fit_r2:.4f}。"
        if crr_est is not None and cda_est is not None and fit_r2 is not None
        else "滑行车速跨度或有效样本不足，未能完成二次阻力反演。"
    )
    return {"metrics": items, "verdict": verdict, "notes": notes}


def _analyze_sine_with_dwell(rows, options):
    onset = float(options.get("onset", 0.5))
    freq = float(options.get("sine_freq_hz", 0.7))
    dwell = float(options.get("dwell_s", 0.5))
    cos_t0 = onset + 1.0 / max(freq, 1e-6) + dwell

    peak_window = [abs(float(r["yaw"])) for r in rows if onset <= float(r["time"]) <= cos_t0 + 0.25]
    peak_yaw = max(peak_window) if peak_window else None
    yaw_100 = _interp_at_time(rows, cos_t0 + 1.00, "yaw")
    yaw_175 = _interp_at_time(rows, cos_t0 + 1.75, "yaw")
    ratio_100 = (abs(yaw_100) / peak_yaw * 100.0) if (yaw_100 is not None and peak_yaw and peak_yaw > 1e-6) else None
    ratio_175 = (abs(yaw_175) / peak_yaw * 100.0) if (yaw_175 is not None and peak_yaw and peak_yaw > 1e-6) else None

    x_start = _interp_at_time(rows, onset, "pos_x")
    x_107 = _interp_at_time(rows, onset + 1.07, "pos_x")
    lat_disp_107 = abs(x_107 - x_start) if (x_start is not None and x_107 is not None) else None

    checks = []
    if ratio_100 is not None:
        checks.append(ratio_100 <= 35.0)
    if ratio_175 is not None:
        checks.append(ratio_175 <= 20.0)
    if lat_disp_107 is not None:
        checks.append(lat_disp_107 >= 1.83)
    if len(checks) == 3:
        verdict = "PASS" if all(checks) else "FAIL"
    else:
        verdict = "INCOMPLETE"

    items = [
        metric("std.swd_cos_time", "转向结束时刻 T0", "s", _finite(cos_t0),
               "T0 = onset + 1/f + dwell（Completion of Steer）"),
        metric("std.swd_peak_yaw", "峰值横摆角速度", "rad/s", _finite(peak_yaw),
               "转向激励窗内横摆角速度绝对峰值"),
        metric("std.swd_yaw_ratio_100", "T0+1.00 s 横摆衰减比", "%", _finite(ratio_100),
               "FMVSS 126 / UN R140 稳定判据 1：须 ≤ 35%"),
        metric("std.swd_yaw_ratio_175", "T0+1.75 s 横摆衰减比", "%", _finite(ratio_175),
               "FMVSS 126 / UN R140 稳定判据 2：须 ≤ 20%"),
        metric("std.swd_lat_disp_107", "1.07 s 侧向位移响应", "m", _finite(lat_disp_107),
               "FMVSS 126 / UN R140 响应判据 3：转向起始后 1.07 s 须 ≥ 1.83 m"),
        metric("std.swd_pass_flag", "FMVSS 126 三判据通过", "1", 1.0 if verdict == "PASS" else (0.0 if verdict == "FAIL" else None),
               f"综合裁决：{verdict}（1=三项全通，0=未通过）"),
    ]
    notes = (
        f"FMVSS 126 / UN R140 裁决：{verdict}（T0={cos_t0:.2f} s，"
        + (f"1.00 s={ratio_100:.1f}%、" if ratio_100 is not None else "1.00 s=缺失、")
        + (f"1.75 s={ratio_175:.1f}%、" if ratio_175 is not None else "1.75 s=缺失、")
        + (f"1.07 s 位移={lat_disp_107:.2f} m）。" if lat_disp_107 is not None else "1.07 s 位移=缺失）。")
    )
    return {"metrics": items, "verdict": verdict, "notes": notes}


def _analyze_iso_3888_2(rows, snapshots, config):
    report = evaluate_iso_3888_2_cones(snapshots, config)
    peak_ay = max((abs(float(r["ay"])) for r in rows), default=None)
    betas = [abs(float(r["beta"])) for r in rows if r.get("beta") is not None]
    peak_beta = max(betas) if betas else None
    verdict = "PASS" if report["passed"] else "FAIL"

    items = [
        metric("std.moose_entry_speed", "走廊入口车速", "km/h", _finite(report["entry_speed_kph"]),
               "进入 Section 1 起点瞬间的车速"),
        metric("std.moose_exit_speed", "走廊出口车速", "km/h", _finite(report["exit_speed_kph"]),
               "通过 61 m 走廊出口（或仿真末态）车速"),
        metric("std.moose_hit_count", "碰桩总数", "个", float(report["hit_count"]),
               "车体 2D 外廓与直径 0.30 m 桩桶发生干涉的唯一桩桶计数"),
        metric("std.moose_min_clearance", "最小桩桶净空", "m", _finite(report["min_clearance_m"]),
               "全程车体 OBB 与全部桩桶边缘最小净距（<0 表示侵入桩桶）"),
        metric("std.moose_peak_ay", "峰值侧向加速度", "m/s²", _finite(peak_ay), "走廊全程最大侧向加速度"),
        metric("std.moose_peak_beta", "峰值车身侧偏角", "deg", _finite(peak_beta), "走廊全程最大车身侧偏角"),
        metric("std.moose_pass_flag", "ISO 3888-2 通过判定", "1", 1.0 if report["passed"] else 0.0,
               f"综合裁决：{verdict}（须完整通过 61 m 走廊且 0 碰桩）"),
    ]
    notes = (
        f"ISO 3888-2 紧急双移线裁决：{verdict}；入口 {report['entry_speed_kph'] or 0:.1f} km/h，"
        f"碰桩 {report['hit_count']} 个，最小净空 {report['min_clearance_m']:.3f} m。"
    )
    return {"metrics": items, "verdict": verdict, "notes": notes, "corridor_report": report}


def _analyze_chirp_steer(rows, options):
    import numpy as np

    onset = float(options.get("onset", 0.5))
    f0 = float(options.get("sine_freq_hz", 0.1))
    f1 = float(options.get("chirp_end_hz", 3.5))
    seg = [r for r in rows if float(r["time"]) >= onset - 1e-9]

    dc_gain = peak_gain = peak_freq = bw_3db = phase_1hz = mean_coh = None
    bode_data = {"freq_hz": [], "yaw_gain": [], "yaw_phase_deg": [], "coherence": []}

    if len(seg) >= 64:
        dt = float(seg[1]["time"]) - float(seg[0]["time"])
        fs = 1.0 / max(dt, 1e-6)
        # 右转为正统一符号：输入实际中心前轮转角 (rad)，输出右正横摆角速度 (-yaw)
        u = np.array([math.radians(float(r["steering"])) for r in seg], dtype=np.float64)
        y = np.array([-float(r["yaw"]) for r in seg], dtype=np.float64)
        u = u - np.mean(u)
        y = y - np.mean(y)
        n = u.size
        win = np.hanning(n)
        uf = np.fft.rfft(u * win)
        yf = np.fft.rfft(y * win)
        freqs = np.fft.rfftfreq(n, d=dt)

        # 使用 5 点局部频率平滑估计互功率谱与自功率谱，获得稳健 FRF 与相干度
        s_uu = np.abs(uf) ** 2
        s_yy = np.abs(yf) ** 2
        s_uy = np.conj(uf) * yf
        kernel = np.array([0.1, 0.2, 0.4, 0.2, 0.1], dtype=np.float64)
        s_uu_s = np.convolve(s_uu, kernel, mode="same")
        s_yy_s = np.convolve(s_yy, kernel, mode="same")
        s_uy_s = np.convolve(s_uy.real, kernel, mode="same") + 1j * np.convolve(s_uy.imag, kernel, mode="same")

        band = (freqs >= max(0.15, f0)) & (freqs <= min(f1, 0.4 * fs)) & (s_uu_s > 1e-12)
        if np.count_nonzero(band) >= 4:
            fb = freqs[band]
            h_f = s_uy_s[band] / s_uu_s[band]
            mag = np.abs(h_f)
            phase_deg = np.degrees(np.unwrap(np.angle(h_f)))
            denom = s_uu_s[band] * s_yy_s[band]
            coh = np.where(denom > 1e-18, np.clip((np.abs(s_uy_s[band]) ** 2) / denom, 0.0, 1.0), 0.0)

            low_mask = fb <= max(fb[0] + 0.25, 0.45)
            dc_gain = float(np.mean(mag[low_mask])) if np.any(low_mask) else float(mag[0])
            p_idx = int(np.argmax(mag))
            peak_gain = float(mag[p_idx])
            peak_freq = float(fb[p_idx])
            mean_coh = float(np.mean(coh))

            thresh = dc_gain * (10.0 ** (-3.0 / 20.0))
            below = np.flatnonzero((fb >= peak_freq) & (mag <= thresh))
            if below.size:
                bw_3db = float(fb[below[0]])

            if fb[0] <= 1.0 <= fb[-1]:
                phase_1hz = float(np.interp(1.0, fb, phase_deg))

            bode_data = {
                "freq_hz": [round(float(v), 4) for v in fb],
                "yaw_gain": [round(float(v), 4) for v in mag],
                "yaw_phase_deg": [round(float(v), 3) for v in phase_deg],
                "coherence": [round(float(v), 4) for v in coh],
            }

    items = [
        metric("std.chirp_dc_yaw_gain", "低频横摆增益 G_r(0)", "1/s", _finite(dc_gain),
               "扫频低频段（≤0.45 Hz）横摆角速度/前轮转角幅频增益"),
        metric("std.chirp_peak_yaw_gain", "谐振峰值横摆增益", "1/s", _finite(peak_gain),
               "扫频有效频带内横摆增益最大值"),
        metric("std.chirp_peak_freq_hz", "横摆谐振峰值频率", "Hz", _finite(peak_freq),
               "横摆幅频响应达到峰值对应的激励频率"),
        metric("std.chirp_bw_3db_hz", "横摆 −3 dB 响应带宽", "Hz", _finite(bw_3db),
               "横摆增益跌至低频增益 0.707 倍对应的截止频率"),
        metric("std.chirp_phase_1hz_deg", "1 Hz 横摆相位角", "deg", _finite(phase_1hz),
               "1.0 Hz 激励处横摆角速度相对前轮转角的相位滞后"),
        metric("std.chirp_mean_coherence", "频带平均相干度 γ²", "1", _finite(mean_coh),
               "有效扫频带内输入-输出互谱相干度均值（越近 1 线性度越高）"),
    ]
    verdict = "DONE" if (dc_gain is not None and mean_coh is not None and mean_coh >= 0.75) else "PARTIAL"
    notes = "扫频有效激励点不足，未能完整辨识频响曲线。"
    if dc_gain is not None:
        cutoff = (f"−3 dB 带宽={bw_3db:.2f} Hz" if bw_3db is not None
                  else f"截至 {bode_data['freq_hz'][-1]:.2f} Hz 未测得 −3 dB 截止频率")
        notes = (f"ISO 7401 扫频：低频增益={dc_gain:.2f} 1/s，峰值={peak_gain:.2f}@{peak_freq:.2f} Hz，"
                 f"{cutoff}，平均相干度 γ²={mean_coh:.3f}。")
    return {"metrics": items, "verdict": verdict, "notes": notes, "bode": bode_data}


def _analyze_fishhook(rows, snapshots):
    counter_time = next((float(r["time"]) for r in rows if r.get("phase") == "counter_ramp"), None)
    peak_roll = max((abs(float(r["roll"])) for r in rows), default=None)
    peak_ay = max((abs(float(r["ay"])) for r in rows), default=None)
    ltr_vals = [
        max(abs(float(r["ltr_front"])), abs(float(r["ltr_rear"])))
        for r in rows
        if r.get("ltr_front") is not None and r.get("ltr_rear") is not None
    ]
    peak_ltr = max(ltr_vals) if ltr_vals else None

    min_side_load = None
    two_wheel_lift = False
    for snap in snapshots[1:]:
        loads = [float(c.normal_load) for c in snap.player.wheel_contacts]
        left_sum = loads[0] + loads[2]
        right_sum = loads[1] + loads[3]
        step_min = min(left_sum, right_sum)
        if min_side_load is None or step_min < min_side_load:
            min_side_load = step_min
        if (loads[0] <= 1e-6 and loads[2] <= 1e-6) or (loads[1] <= 1e-6 and loads[3] <= 1e-6):
            two_wheel_lift = True

    verdict = "INCOMPLETE"
    if two_wheel_lift:
        verdict = "LIFT"
    elif fishhook_completed(rows):
        verdict = "PASS"
    items = [
        metric("std.fishhook_counter_time", "反打触发时刻", "s", _finite(counter_time),
               "首峰转向后监测侧倾角速度过零触发反打的时刻"),
        metric("std.fishhook_peak_roll", "峰值车身侧倾角", "deg", _finite(peak_roll), "鱼钩全程车身侧倾角绝对峰值"),
        metric("std.fishhook_peak_ltr", "峰值横向载荷转移率", "1", _finite(peak_ltr),
               "前后轴最大 |LTR|（1.0 表示单轴内侧车轮完全离地）"),
        metric("std.fishhook_min_side_load", "同侧双轮最小总轮荷", "N", _finite(min_side_load),
               "全程 min(Fz_FL+Fz_RL, Fz_FR+Fz_RR)，归零即发生双轮离地"),
        metric("std.fishhook_peak_ay", "峰值侧向加速度", "m/s²", _finite(peak_ay), "鱼钩全程侧向加速度绝对峰值"),
        metric("std.fishhook_wheel_lift", "双轮同时离地判定", "1",
               None if verdict == "INCOMPLETE" else float(two_wheel_lift),
               f"综合裁决：{verdict}（0=未双轮离地，1=发生双轮离地）"),
    ]
    notes = (
        f"NHTSA Fishhook 抗侧翻裁决：{verdict}；"
        + ("反打与回正流程尚未完成，" if verdict == "INCOMPLETE" else "")
        + (f"反打时刻 {counter_time:.3f} s，" if counter_time is not None else "")
        + f"峰值侧倾 {peak_roll or 0:.2f}°，峰值 LTR={peak_ltr or 0:.3f}，同侧最小轮荷 {min_side_load or 0:.0f} N。"
    )
    return {"metrics": items, "verdict": verdict, "notes": notes}


def standard_maneuver_analysis(rows, snapshots, options, reason, config):
    """六大工程与国际标准工况专属评价与自动裁决。"""
    maneuver = options.get("maneuver")
    if maneuver not in STANDARD_MANEUVERS:
        return {
            "metrics": [
                metric("std.unavailable", "标准工况专属指标", "1", None,
                       "仅适用于加速、滑行、正弦停滞、ISO 3888-2、扫频频响与鱼钩抗侧翻工况"),
            ],
            "verdict": None,
            "notes": "当前工况不属于六大新增标准评价工况，请查看“操稳 / 制动”或其他对应分组。",
        }
    if reason in ("failed", "collision", "reset"):
        return {
            "metrics": [metric("std.aborted", "标准工况评价", "1", None, "试验异常终止，无有效标准工况裁决")],
            "verdict": "ABORTED",
            "notes": "试验异常终止。",
        }
    if maneuver == "full_throttle_accel":
        return _analyze_accel(rows, snapshots, config)
    if maneuver == "coastdown":
        return _analyze_coastdown(rows, config)
    if maneuver == "sine_with_dwell":
        return _analyze_sine_with_dwell(rows, options)
    if maneuver == "iso_3888_2":
        return _analyze_iso_3888_2(rows, snapshots, config)
    if maneuver == "chirp_steer":
        return _analyze_chirp_steer(rows, options)
    return _analyze_fishhook(rows, snapshots)
