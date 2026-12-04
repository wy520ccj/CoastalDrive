"""保存真实实验、模型摘要、120Hz曲线、动画快照与复算输入。"""

import csv
import hashlib
import html
import json
import math
import platform
from dataclasses import asdict, dataclass, replace
from pathlib import Path

from course_coordinates import samples_to_iso
from lab_maneuvers import (
    CIRCLE_BRAKING_MANEUVERS,
    ISO_3888_2_ENTRY_LEAD_M,
    PATH_MANEUVERS,
    path_error,
    reference_path,
)
from lab_metrics import engineering_analysis
from lab_runtime import runtime_fingerprint, validate_runtime_document
from lab_signals import (
    ESTIMATE_SIGNAL_KEYS,
    LEGACY_SIGNAL_KEYS,
    PHASE_SIGNAL_KEYS,
    PRE_ALIGN_SIGNAL_KEYS,
    PRE_COURSE_SIGNAL_KEYS,
    PRE_FIDELITY02_SIGNAL_KEYS,
    PRE_UNSPRUNG_SIGNAL_KEYS,
    SIGNAL_BY_KEY,
    SIGNALS,
    sample_signals,
)
from paths import resource_root
from snapshot_wire import decode_snapshots, encode_snapshots
from suspension_bench import record_coverage
from suspension_bench import validate_metadata as validate_suspension_metadata
from tire_calibration import validate_fit_metadata
from vehicle_designs import vehicle_design
from vehicle_parameters import config_from_document
from vehicle_state import VehicleCommand
from vv_metrics import compare_record_waveforms

SCHEMA = "coastal-vehicle-lab-v1"


def model_fingerprint():
    """源码与实际原生模块内容共同标识版本，覆盖未提交构建。"""
    root = resource_root()
    files = [path for path in (root/"src").glob("*") if path.suffix in (".py", ".c", ".cpp", ".h", ".pyd")]
    files += list((root/"assets/game/vehicle-configs").glob("*.json"))
    # 独立包源码位于冻结资源中；实际包的exe/pyd也必须进入版本证据。
    if not files:
        files = list(root.glob("*.exe")) + list(root.glob("*.pyd"))
    return {str(path.relative_to(root)): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in sorted(files)}


@dataclass(frozen=True)
class LabRecord:
    metadata: dict
    samples: tuple
    snapshots: tuple
    commands: tuple

    @classmethod
    def from_run(cls, run):
        maneuver = run.options.maneuver
        driver = None
        if maneuver in PATH_MANEUVERS:
            driver = {"kind": "pure_pursuit_speed_pi", "preview_seconds": 1.2, "minimum_preview_m": 6.,
                      "speed_p": .2, "speed_i": .08, "lane_change_m": [20, 30, 20, 30], "lane_offset_m": 3.5}
        if maneuver == "steady_cornering_braking":
            driver = {
                "kind": "steady_circle_pi_state_machine",
                "cruise_gear": run.cruise_gear,
                "steering_hold": "actual_center_angle_after_steady_verify",
                "brake_demand": run.options.brake_demand,
                "steady_criteria": asdict(run.steady_criteria),
                "note": "参考 ISO 7975 开环弯道制动思路，不表述为标准完全合规认证",
            }
        elif maneuver in CIRCLE_BRAKING_MANEUVERS:
            driver.update(steering_hold="actual_center_angle", onset_s=run.options.onset)
        elif maneuver == "full_throttle_accel":
            driver = {"kind": "full_throttle_auto_shift"}
        elif maneuver == "coastdown":
            driver = {"kind": "neutral_coastdown"}
        elif maneuver == "sine_with_dwell":
            driver = {"kind": "neutral_sine_with_dwell", "onset_s": run.options.onset,
                      "frequency_hz": run.options.sine_freq_hz, "dwell_s": run.options.dwell_s}
        elif maneuver == "iso_3888_2":
            driver = {"kind": "corridor_multi_preview", "entry_lead_m": ISO_3888_2_ENTRY_LEAD_M,
                      "cruise_gear": run.cruise_gear, "in_corridor": "in_gear_coast"}
        elif maneuver == "chirp_steer":
            driver = {"kind": "linear_chirp_speed_pi", "cruise_gear": run.cruise_gear, "onset_s": run.options.onset,
                      "start_hz": run.options.sine_freq_hz, "end_hz": run.options.chirp_end_hz}
        elif maneuver == "fishhook":
            driver = {"kind": "roll_rate_triggered_fishhook", "onset_s": run.options.onset}
        controller_trace = (
            list(run.controller_trace)
            if any(entry is not None for entry in run.controller_trace)
            else None
        )
        return cls({"schema": SCHEMA, "physics_hz": 120, "mode": "offline_fixed_step",
                    "vehicle_name": run.design.name, "runtime_profile": run.runtime_profile,
                    "model_basis": (run.parameter_metadata["basis"] if run.parameter_metadata is not None
                                    and "basis" in run.parameter_metadata else run.design.basis),
                    "parameter_metadata": json.loads(json.dumps(run.parameter_metadata, allow_nan=False)),
                    "vehicle_config": json.loads(json.dumps(asdict(run.config), allow_nan=False)),
                    "nominal_config": (
                        json.loads(json.dumps(asdict(run.nominal_config), allow_nan=False))
                        if run.nominal_config is not run.config else None
                    ),
                    "summary": run.summary(),
                    "reference_path": reference_path(run.options, run.snapshots[0].player, run.config),
                    "driver": driver,
                    "controller_trace": controller_trace,
                    "source_start": run.source_start, "source_end": model_fingerprint(),
                    "runtime_start": run.runtime_start, "runtime_end": runtime_fingerprint(),
                    "python": platform.python_version(), "hardware": platform.machine()},
                   tuple(dict(row) for row in run.samples), tuple(run.snapshots), tuple(run.commands))


def changed_conditions(baseline, candidate):
    """递归列出实际改动条件；多变量变化也完整呈现，不伪称单变量A/B。"""
    changes = {}

    def compare(prefix, old, new):
        if isinstance(old, dict) and isinstance(new, dict):
            for key in sorted(old.keys() | new.keys()):
                compare(f"{prefix}.{key}" if prefix else key, old.get(key), new.get(key))
        elif old != new:
            changes[prefix] = {"A": old, "B": new}

    for key in ("options",):
        compare(key, baseline.metadata["summary"][key], candidate.metadata["summary"][key])
    compare("vehicle", baseline.metadata["vehicle_config"], candidate.metadata["vehicle_config"])
    if baseline.metadata["source_start"] != candidate.metadata["source_start"]:
        changes["model_version"] = {"A": "基线源码摘要", "B": "不同源码摘要"}
    if baseline.metadata.get("runtime_start") != candidate.metadata.get("runtime_start"):
        changes["runtime_version"] = {"A": baseline.metadata.get("runtime_start"),"B":candidate.metadata.get("runtime_start")}
    return changes


def plot_svg(records, key, width=760, height=220):
    signal = SIGNAL_BY_KEY[key]
    rows = [record.samples for record in records]
    values = [row[key] for series in rows for row in series if row[key] is not None]
    low, high = (min(values), max(values)) if values else (0., 1.)
    span = max(high-low, .1)
    low, high = low-.08*span, high+.08*span
    maximum_time = max((series[-1]["time"] for series in rows if series), default=1.) or 1.
    output = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}">',
              '<rect width="100%" height="100%" fill="#fefcf5"/>',
              f'<text x="16" y="22" fill="#102b3a" font-size="14">{html.escape(signal.label)} / {signal.unit}</text>']
    for index in range(5):
        value = low+(high-low)*index/4
        y = height-32-index*(height-68)/4
        output += [f'<path d="M58 {y}H{width-16}" stroke="#c9d3cc"/>',
                   f'<text x="5" y="{y+4}" fill="#455c63" font-size="11">{value:.4g}</text>']
    colors = ("#247e96", "#f47c24") if len(records) == 2 else ("#f47c24",)
    for series, color in zip(rows, colors):
        path = []
        connected = False
        for row in series:
            value = row[key]
            if value is None:
                connected = False
                continue
            x = 58+row["time"]/maximum_time*(width-74)
            y = height-32-(value-low)/(high-low)*(height-68)
            path.append(f'{"L" if connected else "M"}{x:.2f},{y:.2f}')
            connected = True
        output.append(f'<path d="{" ".join(path)}" fill="none" stroke="{color}" stroke-width="1.7"/>')
    output += [f'<text x="58" y="{height-8}" fill="#455c63" font-size="11">0</text>',
               f'<text x="{width-75}" y="{height-8}" fill="#455c63" font-size="11">{maximum_time:.2f} s</text>', '</svg>']
    return "\n".join(output)


def _record_config(vehicle_config, vehicle_id):
    return config_from_document(vehicle_config, vehicle_design(vehicle_id).config)


def _metrics_rows(analyses, extractor):
    latest = extractor(analyses[-1])
    return "".join(
        f'<tr><td>{html.escape(item["label"])}</td>'
        + "".join(
            f'<td>{extractor(analysis)[index]["value"]:.4g}</td>'
            if extractor(analysis)[index]["value"] is not None else '<td>不适用</td>'
            for analysis in analyses
        )
        + f'<td>{html.escape(item["unit"])}</td><td>{html.escape(item["note"])}</td></tr>'
        for index, item in enumerate(latest)
    )


def export_record(record, folder, baseline=None):
    """每次新建结果目录，避免覆盖原始试验。"""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=False)
    payload = encode_snapshots((record.snapshots, ()))
    (folder/"snapshots.bin").write_bytes(payload)
    document = {**record.metadata, "snapshot_sha256": hashlib.sha256(payload).hexdigest(),
                "signals": [asdict(signal) for signal in SIGNALS],
                "samples": record.samples, "commands": [asdict(command) for command in record.commands]}
    (folder/"vehicle.json").write_text(json.dumps(record.metadata["vehicle_config"], ensure_ascii=False,
        indent=2, allow_nan=False)+"\n", encoding="utf-8")
    (folder/"experiment.json").write_text(json.dumps(document, ensure_ascii=False, indent=2,
        allow_nan=False)+"\n", encoding="utf-8")
    with (folder/"signals.csv").open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=record.samples[0].keys())
        writer.writeheader()
        writer.writerows(record.samples)
    if "pos_x" in record.samples[0] and "pos_y" in record.samples[0]:
        iso_rows = samples_to_iso(record.samples)
        with (folder/"signals_iso.csv").open("w", encoding="utf-8-sig", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=iso_rows[0].keys())
            writer.writeheader()
            writer.writerows(iso_rows)
    trace = record.metadata.get("controller_trace")
    if trace:
        keys_order = []
        for entry in trace:
            if isinstance(entry, dict):
                for key in entry:
                    if key not in keys_order:
                        keys_order.append(key)
        if keys_order:
            with (folder/"controller_trace.csv").open("w", encoding="utf-8-sig", newline="") as stream:
                writer = csv.DictWriter(stream, fieldnames=["tick", "time", *keys_order])
                writer.writeheader()
                for row, entry in zip(record.samples, trace, strict=True):
                    out = {"tick": row["tick"], "time": row["time"]}
                    if isinstance(entry, dict):
                        out.update(entry)
                    writer.writerow(out)
    records = (baseline, record) if baseline else (record,)
    analyses = [
        engineering_analysis(
            item.samples,
            item.snapshots,
            item.metadata["summary"]["options"],
            item.metadata["summary"]["reason"],
            config=_record_config(
                item.metadata["vehicle_config"], item.metadata["summary"]["options"]["vehicle_id"]
            ),
        )
        for item in records
    ]
    (folder/"engineering.json").write_text(json.dumps({"definition_fingerprint": model_fingerprint(),
                                                      "A" if baseline else "current": analyses[0],
                                                      **({"B": analyses[1]} if baseline else {})},
                                                     ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
    coverage = {label: record_coverage(item.metadata.get("parameter_metadata"), item.metadata["vehicle_config"], item.samples)
                for label, item in zip(("A", "B") if baseline else ("current",), records, strict=True)}
    (folder/"suspension-bench-coverage.json").write_text(json.dumps(coverage, ensure_ascii=False, indent=2,
                                                                allow_nan=False), encoding="utf-8")
    metrics_table = _metrics_rows(analyses, lambda analysis: analysis["metrics"])
    ride_table = _metrics_rows(analyses, lambda analysis: analysis["ride"]["metrics"])
    iso_table = _metrics_rows(analyses, lambda analysis: analysis["iso_ride"]["metrics"])
    theory_table = _metrics_rows(analyses, lambda analysis: analysis["theory"]["metrics"])
    std_latest = analyses[-1]["standard"]["metrics"]
    std_maps = [{item["key"]: item for item in analysis["standard"]["metrics"]} for analysis in analyses]
    standard_table = "".join(
        f'<tr><td>{html.escape(item["label"])}</td>'
        + "".join(
            f'<td>{mapping[item["key"]]["value"]:.4g}</td>'
            if item["key"] in mapping and mapping[item["key"]]["value"] is not None
            else '<td>不适用</td>'
            for mapping in std_maps
        )
        + f'<td>{html.escape(item["unit"])}</td><td>{html.escape(item["note"])}</td></tr>'
        for item in std_latest
    )
    iso_note = html.escape(analyses[-1]["iso_ride"]["notes"])
    theory_note = html.escape(analyses[-1]["theory"]["notes"])
    standard_note = html.escape(analyses[-1]["standard"]["notes"])
    opts = record.metadata["summary"]["options"]
    maneuver = opts["maneuver"]
    keys = ("speed", "path_error", "ay", "yaw", "steering", "kappa_fl") if record.metadata["driver"] else (
        "speed", "ax", "yaw", "steering", "kappa_fl", "load_fl")
    if maneuver == "ride_bump":
        keys = ("sprung_az", "hub_az_fl", "travel_fl", "radial_fl", "load_fl", "cg_speed")
    elif maneuver == "ride_braking":
        keys = ("cg_speed", "cg_ax", "pressure_fl", "kappa_fl", "load_fl", "travel_fl")
    elif maneuver == "iso_rough_road":
        keys = ("sprung_az", "hub_az_fl", "travel_fl", "load_fl", "speed", "ax")
    elif maneuver == "quasi_steady_circle":
        keys = ("speed", "ay", "yaw", "steering", "roll", "camber_fl")
    elif maneuver == "full_throttle_accel":
        keys = ("speed", "ax", "rpm", "gear", "engine_throttle", "kappa_rl")
    elif maneuver == "coastdown":
        keys = ("speed", "ax", "kappa_fl", "load_fl")
    elif maneuver in ("sine_with_dwell", "chirp_steer"):
        keys = ("steering", "yaw", "ay", "beta", "roll", "speed")
    elif maneuver == "iso_3888_2":
        keys = ("path_error", "speed", "steering", "ay", "yaw", "beta")
    elif maneuver == "fishhook":
        keys = ("steering", "roll", "ay", "ltr_front", "ltr_rear", "sample_load_fl")
    if opts.get("feedback_source") == "sensor_ekf":
        if maneuver == "iso_rough_road":
            keys = ("sprung_az", "hub_az_fl", "travel_fl", "load_fl", "est_speed", "est_mu")
        else:
            keys = ("speed", "est_speed", "beta", "est_beta", "yaw", "est_yaw", "est_mu", "kappa_fl")
    plots = "\n".join(plot_svg(records, key) for key in keys)
    summary = html.escape(json.dumps(record.metadata["summary"], ensure_ascii=False, indent=2))
    runtime = record.metadata.get("runtime_start")
    precision = "未记录数值精度" if runtime is None else f"{runtime['math_scalar_bits']} 位原生数学"
    comparison = changed_conditions(baseline, record) if baseline else {}
    waveform_vv = compare_record_waveforms(baseline.samples, record.samples) if baseline else None
    if baseline:
        export_record(baseline, folder/"baseline-A")
        (folder/"comparison.json").write_text(json.dumps({"conditions": comparison,
            "A": baseline.metadata["summary"], "B": record.metadata["summary"],
            "waveform_vv": waveform_vv}, ensure_ascii=False,
            indent=2, allow_nan=False)+"\n", encoding="utf-8")
    vv_section = ""
    if waveform_vv and waveform_vv.get("available"):
        vv_rows = "".join(
            f'<tr><td>{html.escape(ch)}</td>'
            f'<td>{info["iso_18571"]["score"]:.4f} ({html.escape(info["iso_18571"]["grade"])})</td>'
            f'<td>{info["sprague_geers"]["combined_error"]:.4f}</td>'
            f'<td>{info["theil_u1"]["u1"]:.4f}</td>'
            f'<td>{info["rmse"]:.4g}</td>'
            f'<td>{info["max_abs_error"]:.4g}</td></tr>'
            for ch, info in waveform_vv["channels"].items()
        )
        vv_section = (
            f'<h2>A/B 波形客观 V&amp;V 评分</h2>'
            f'<p>重叠采样 {waveform_vv["overlap_samples"]} 拍；平均 ISO/TS 18571 评分 '
            f'<strong>{waveform_vv["mean_iso_18571"]:.4f}</strong>（{html.escape(waveform_vv["mean_grade"])}）。</p>'
            f'<table><tr><td>通道</td><td>ISO/TS 18571</td><td>Sprague-Geers C</td>'
            f'<td>Theil U1</td><td>RMSE</td><td>最大绝对差</td></tr>{vv_rows}</table>'
        )
    change_text = html.escape(json.dumps(comparison, ensure_ascii=False, indent=2))
    bench_text = html.escape(json.dumps(coverage, ensure_ascii=False, indent=2))
    catalog = "".join(f'<tr><td>{signal.key}</td><td>{html.escape(signal.label)}</td>'
                      f'<td>{signal.unit}</td><td>{html.escape(signal.source)}</td></tr>' for signal in SIGNALS)
    report = f'''<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>CoastalDrive 实验报告</title>
<style>body{{background:#f3efe3;color:#102b3a;font:15px system-ui;max-width:1000px;margin:40px auto;padding:0 24px}}svg{{width:100%;margin:10px 0}}pre{{white-space:pre-wrap;background:#fefcf5;padding:20px;border-radius:8px}}td{{border-bottom:1px solid #c9d3cc;padding:8px}}h1{{color:#247e96}}</style>
<h1>CoastalDrive · 车辆动力学实验</h1><p>{html.escape(record.metadata["vehicle_name"])} · 120 Hz · 离线固定步 · {html.escape(precision)}</p>
<p>{html.escape(record.metadata["model_basis"])}</p><p>曲线源自 120 Hz 固定步仿真记录（A 线海蓝，B 线橙色；单次试验为橙色）。立即制动工况以三维行驶距离统计停车距离，延迟制动工况以制动请求前瞬时位置至停稳的质心水平路径统计（停稳判据：水平速度 ≤ 0.1 m/s）。</p>
<h2>试验结果</h2><pre>{summary}</pre><h2>工程指标</h2><p>列顺序：{"A / B" if baseline else "本次"}；各指标统计窗口与适用状态详见 engineering.json。</p><table>{metrics_table}</table><h2>标准工况 / 动力性评价</h2><p>{standard_note}</p><table>{standard_table}</table>{vv_section}<h2>乘坐运动与接地</h2><p>垂向加速度采用世界 Z 轴簧上质心与轮心未加权惯性加速度；当工况未完整经过凸起段或未启用独立轮心时标记为不适用。</p><table>{ride_table}</table><h2>ISO 随机路面平顺性</h2><p>{iso_note}</p><table>{iso_table}</table><h2>《汽车理论》解析对账</h2><p>{theory_note}</p><table>{theory_table}</table>{plots}<h2>比较条件</h2><pre>{change_text}</pre>
<h2>悬架部件台架适用域</h2><p>基于 120 Hz 完成步采样的部件行程与活塞速度区间核对（固定台架温度；null 表示未载入对应台架标定）。</p><pre>{bench_text}</pre>
<h2>信号单位与字段来源</h2><table>{catalog}</table><p>完整参数配置、控制指令序列与版本指纹见 experiment.json；120 Hz 时域数据见 signals.csv，三维回放快照见 snapshots.bin。离线计算耗时不含初始化与文件导出。</p></html>'''
    (folder/"report.html").write_text(report, encoding="utf-8")
    return folder/"report.html"


def load_record(folder):
    from lab_experiment import LabOptions

    folder = Path(folder)
    document = json.loads((folder/"experiment.json").read_text(encoding="utf-8"))
    if not isinstance(document, dict):
        raise TypeError("试验记录须为JSON对象")
    if document["schema"] != SCHEMA or document["physics_hz"] != 120:
        raise ValueError("只支持当前120Hz实验记录")
    if ("runtime_start" in document)!=("runtime_end" in document):raise ValueError("运行时首末摘要不完整")
    if "runtime_start" in document:
        validate_runtime_document(document["runtime_start"])
        validate_runtime_document(document["runtime_end"])
    payload = (folder/"snapshots.bin").read_bytes()
    if hashlib.sha256(payload).hexdigest() != document["snapshot_sha256"]:
        raise ValueError("动画快照文件损坏或与记录不一致")
    snapshots, _ = decode_snapshots(payload)
    samples = tuple(document.pop("samples"))
    commands = []
    for command in document.pop("commands"):
        if command.get("wheel_brakes") is not None:
            command["wheel_brakes"] = tuple(command["wheel_brakes"])
        commands.append(VehicleCommand(**command))
    commands = tuple(commands)
    if not len(samples) == len(snapshots) == len(commands) or not samples:
        raise ValueError("信号、快照与输入记录长度不一致")
    summary = document["summary"]
    if not isinstance(document["vehicle_name"], str):
        raise TypeError("记录车型名称须为字符串")
    for key, value in (("distance_m", summary["distance_m"]), ("compute_seconds", summary["compute_seconds"]),
                       ("stopping_distance_m", summary.get("stopping_distance_m"))):
        if key == "stopping_distance_m" and value is None:
            continue
        if type(value) not in (int, float) or not math.isfinite(value) or value < 0.:
            raise ValueError(f"试验汇总的 {key} 须为非负有限数")
    if (summary["ticks"] != len(samples)-1
            or not math.isclose(summary["simulation_seconds"], (len(samples)-1)/120, abs_tol=1e-9)):
        raise ValueError("试验汇总的拍数或时长与实际记录不一致")
    declared = {item["key"] for item in document["signals"]}
    if (declared not in (LEGACY_SIGNAL_KEYS, PRE_ALIGN_SIGNAL_KEYS, PRE_UNSPRUNG_SIGNAL_KEYS,
                         PRE_FIDELITY02_SIGNAL_KEYS, PRE_COURSE_SIGNAL_KEYS, set(SIGNAL_BY_KEY))
        or any(set(row) != declared for row in samples)):
        raise ValueError("信号字段与当前或旧版完整目录不一致")
    options = LabOptions(**document["summary"]["options"])
    saved_config = json.loads((folder/"vehicle.json").read_text(encoding="utf-8"))
    if saved_config != document["vehicle_config"]:
        raise ValueError("车辆文件与实验中保存的完整配置不一致")
    config = _record_config(document["vehicle_config"], options.vehicle_id)
    if document.get("parameter_metadata") is not None:
        validate_fit_metadata(document["parameter_metadata"])
        validate_suspension_metadata(document["parameter_metadata"])
    for index, (row, state, command) in enumerate(zip(samples, snapshots, commands)):
        if (state.tick != snapshots[0].tick+index or row["tick"] != state.tick
            or not math.isclose(row["time"], index/120, abs_tol=1e-9)
            or not all(math.isfinite(value) for value in (*state.player.position, *state.player.orientation))):
            raise ValueError("信号与动画的120Hz时间或姿态不一致")
        expected = sample_signals(state, command, snapshots[0].time, config=config)
        expected["path_error"] = path_error(options, state.player, snapshots[0].player, config)
        # 旧记录严格验证原字段，再从其已有快照补新显示字段，不重算物理或覆盖原文件；
        # 若记录包含 sensor_ekf 导出的非空 est_* 估计字段，校验真值字段一致后予以保留。
        for key in row:
            if key not in expected:
                raise ValueError("信号数据与对应的真实动画快照不一致")
            if key in ESTIMATE_SIGNAL_KEYS and row[key] is not None:
                if (isinstance(row[key], bool) or not isinstance(row[key], (int, float))
                        or not math.isfinite(row[key])):
                    raise ValueError("信号数据与对应的真实动画快照不一致")
                continue
            if key in PHASE_SIGNAL_KEYS and row[key] is not None:
                if not isinstance(row[key], str):
                    raise ValueError("信号数据与对应的真实动画快照不一致")
                continue
            if expected[key] != row[key]:
                raise ValueError("信号数据与对应的真实动画快照不一致")
    if set(samples[0]) != set(expected):
        document["display_signal_upgrade"] = {"basis": "original snapshots", "analysis": "current lab_signals"}
        samples = tuple({**sample_signals(state, command, snapshots[0].time, config=config),
                         "path_error": path_error(options, state.player, snapshots[0].player, config)}
                        for state, command in zip(snapshots, commands, strict=True))
    return LabRecord(document, samples, snapshots, commands)


def recalculate(record):
    """同版本逐拍重算保存的精确命令；回放动画本身不计算物理。"""
    from lab_experiment import LabExperiment, LabOptions

    if record.metadata.get("mode") == "ue5_live_drive":
        raise ValueError("UE5 实驾遥测记录仅用于复盘与 A/B 对比，不支持试验台平地离线复算")
    if record.metadata["summary"]["reason"] in ("failed", "collision", "reset",
                                                "infeasible_precheck", "steady_state_not_reached"):
        raise ValueError("终止试验可分析已完成记录；自动复算仅接受暂停、停止或时长完成的试验")
    if not record.metadata["source_start"] == record.metadata["source_end"] == model_fingerprint():
        raise ValueError("当前模型版本与记录不一致，无法执行确定性复算")
    if "runtime_start" not in record.metadata or "runtime_end" not in record.metadata:
        raise ValueError("旧记录缺少运行时环境信息，无法执行确定性复算")
    if not record.metadata["runtime_start"]==record.metadata["runtime_end"]==runtime_fingerprint():
        raise ValueError("当前运行时精度或计算库与记录不一致，无法执行确定性复算")
    options = LabOptions(**record.metadata["summary"]["options"])
    config = _record_config(record.metadata["vehicle_config"], options.vehicle_id)
    parameter_metadata = record.metadata.get("parameter_metadata")
    # 自定义控制器的命令已保存，复算采用当时生效的车辆电子开关。
    effective = replace(options, controller_mode="native", feedback_source="truth",
                        abs_enabled=config.braking.abs_enabled,
                        esc_enabled=config.stability.esc_enabled)
    run = LabExperiment(effective, config=config, parameter_metadata=parameter_metadata,
                        runtime_profile=record.metadata.get("runtime_profile", "reference"),
                        backend=record.metadata["summary"].get("backend", "auto"))
    try:
        for command in record.commands[1:]:
            run.step(command)
        repeated = LabRecord.from_run(run)
        repeated.metadata["summary"]["options"] = asdict(options)
        return repeated
    finally:
        run.close()
