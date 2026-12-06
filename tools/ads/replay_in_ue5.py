"""在 UE5 5.8 实景中实时回放任意 CoastalDrive 智驾场景与算法栈（含 3D 规划轨迹带、障碍物与感知框）。

用法示例：
  .venv\\Scripts\\python.exe tools/ads/replay_in_ue5.py --scenario workzone_lane_drop --agent frenet_mpc
  .venv\\Scripts\\python.exe tools/ads/replay_in_ue5.py --scenario split_mu_emergency_avoid --agent frenet_mpc --drive-shot 7.5 --shot-tag ads_overlay
  .venv\\Scripts\\python.exe tools/ads/replay_in_ue5.py --scenario workzone_lane_drop --agent frenet_mpc --capture-dir logs/ads-cam-capture --capture-fps 5
"""

from __future__ import annotations

import argparse
import json
import socket
import subprocess
import sys
import time
from pathlib import Path

# Windows 下若启用 SB3 或视觉模型，需先加载 PyTorch 再加载 C++20 DLL
if "--sb3-model" in sys.argv or "--vision-model" in sys.argv:
    try:
        import torch as _preload_torch  # noqa: F401
    except ImportError:
        pass

REPO_ROOT = Path(__file__).resolve().parents[2]
SRC_DIR = REPO_ROOT / "src"
for p in (REPO_ROOT, SRC_DIR):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from ads.controllers.mpc import LateralMPCController
from ads.controllers.pure_pursuit import PurePursuitTracker
from ads.evaluator import _min_ttc_and_clearance
from ads.gym_env import LearnedPolicyADAgent
from ads.perception import SensorConfig, SensorModel
from ads.scenario import OBSTACLE_KIND_TO_INT, ADSWorld, load_scenario_catalog
from ads.stack import DomainAdaptiveModularAgent, RuleBaselineAdapter
from ads.types import ObstacleObject, PlannedTrajectory
from vehicle_state import Control

DEFAULT_UE_EXE = REPO_ROOT / "ue5" / "Packaged" / "Windows" / "CoastalCareerUE" / "Binaries" / "Win64" / "CoastalCareerUE-Win64-Shipping.exe"
LEGACY_UE_PORT = 28461


def format_adtraj_packet(traj: PlannedTrajectory | None, semantics) -> str:
    if traj is None or not traj.points:
        return "ADTRAJ 0 0|\n"
    mode = 2 if traj.is_emergency else (1 if "换道" in traj.behavior_label or "倒挡" in traj.behavior_label else 0)
    pts = traj.points
    step = max(1, len(pts) // 24)
    chosen = pts[::step][:24]
    entries = []
    for p in chosen:
        sp = semantics.sample(p.s, p.d)
        entries.append(f"{p.x:.3f},{p.y:.3f},{float(sp.z):.3f}")
    return f"ADTRAJ {mode} {len(entries)}|{';'.join(entries)}\n"


def format_adobs_packet(obstacles: tuple[ObstacleObject, ...], semantics, *, perception: bool = False) -> str:
    prefix = "ADPERC" if perception else "ADOBS"
    selected = [
        o
        for o in obstacles
        if (not perception and (o.is_static or o.kind in ("pedestrian", "cyclist", "cross_vehicle")))
        or (perception and not o.is_static)
    ][:28]
    if not selected:
        return f"{prefix} 0|\n"
    entries = []
    for o in selected:
        sp = semantics.sample(o.s, o.d)
        k = 3 if perception else (1 if o.kind in ("pedestrian", "cyclist", "cross_vehicle") else OBSTACLE_KIND_TO_INT.get(o.kind, 0))
        entries.append(
            f"{o.x:.3f},{o.y:.3f},{float(sp.z):.3f},{o.heading_deg:.2f},"
            f"{o.half_width:.2f},{o.half_length:.2f},{o.height:.2f},{k}"
        )
    return f"{prefix} {len(entries)}|{';'.join(entries)}\n"


def format_adpred_packet(predictions, semantics) -> str:
    if not predictions:
        return "ADPRED 0|\n"
    tracks: list[str] = []
    for pred in predictions:
        if pred.obstacle.is_static:
            continue
        is_threat = pred.is_cutin_threat or pred.is_hard_braking or pred.obstacle.kind in ("pedestrian", "cyclist", "cross_vehicle")
        pts = pred.cutin_branch if (pred.cutin_branch is not None) else pred.nominal
        if len(pts) < 2:
            continue
        chosen = pts[::2][:8]
        p_strs = []
        for pt in chosen:
            sp = semantics.sample(pt.s, pt.d)
            p_strs.append(f"{pt.x:.2f},{pt.y:.2f},{float(sp.z):.2f}")
        tracks.append(f"{1 if is_threat else 0}:{'/'.join(p_strs)}")
        if len(tracks) >= 6:
            break
    if not tracks:
        return "ADPRED 0|\n"
    return f"ADPRED {len(tracks)}|{';'.join(tracks)}\n"


def format_adshud_packet(agent_name: str, behavior: str, sensor_mode: str, min_ttc: float, lat_jerk: float) -> str:
    clean_ag = agent_name.replace("|", "/")
    clean_bh = behavior.replace("|", "/")
    return f"ADSHUD 1|{clean_ag}|{clean_bh}|{sensor_mode}|{min_ttc:.2f}|{lat_jerk:.2f}\n"


def _build_agent(args):
    if args.sb3_model:
        from stable_baselines3 import PPO, SAC, TD3

        mpath = Path(args.sb3_model)
        loader = SAC if "sac" in mpath.stem.lower() else (TD3 if "td3" in mpath.stem.lower() else PPO)
        model = loader.load(str(mpath), device="cpu")
        return LearnedPolicyADAgent(model, name=f"SB3-{mpath.stem}", obs_mode=args.obs_mode, action_mode=args.action_mode)
    if args.agent == "frenet_pp":
        return DomainAdaptiveModularAgent(PurePursuitTracker(), name="Frenet+HybridA*+PurePursuit")
    if args.agent == "rule":
        return RuleBaselineAdapter()
    return DomainAdaptiveModularAgent(LateralMPCController(), name="Frenet+HybridA*+MPC")


def main() -> None:
    parser = argparse.ArgumentParser(description="CoastalDrive 智驾场景 UE5 5.8 实景 3D 轨迹回放与相机采集")
    parser.add_argument("--scenario", default="workzone_lane_drop", help="scenarios/ads/*.json 中的场景 ID")
    parser.add_argument("--agent", choices=("frenet_mpc", "frenet_pp", "rule"), default="frenet_mpc")
    parser.add_argument("--sb3-model", default="", help="可选：使用训练好的 SB3 模型 .zip 在 UE5 中实景回放")
    parser.add_argument("--vision-model", default="", help="可选：使用训练好的 640x360 前视视觉端到端 .pt 模型跑 UE5 真像素闭环")
    parser.add_argument("--obs-mode", choices=("vector", "lidar", "bev"), default="vector")
    parser.add_argument("--action-mode", choices=("direct", "residual_frenet", "high_level"), default="residual_frenet")
    parser.add_argument("--sensor", choices=("ideal", "realistic"), default="ideal")
    parser.add_argument("--ue-exe", default=str(DEFAULT_UE_EXE), help="UE5 Shipping 可执行文件路径")
    parser.add_argument("--ue-port", type=int, default=LEGACY_UE_PORT, help="UE5 UDP 监听端口")
    parser.add_argument("--duration", type=float, default=18.0, help="最长回放时长（秒）")
    parser.add_argument("--drive-shot", type=float, default=-1.0, help="可选：自动在指定秒数截屏并退出 UE5")
    parser.add_argument("--shot-tag", default="ads_3d_overlay", help="截屏文件标签")
    parser.add_argument("--capture-dir", default="", help="可选：开启 UE5 640x360 前视 RGB+JSON 离线采集目录")
    parser.add_argument("--capture-fps", type=float, default=5.0, help="离线相机采集帧率")
    parser.add_argument("--no-overlay", action="store_true", help="隐藏 ADTRAJ/ADPERC/ADPRED 调试叠加，仅保留真实物理道路与障碍物（防视觉端到端训练泄露）")
    parser.add_argument("--no-launch", action="store_true", help="不自动启动 UE5，仅向已运行的 UE5 推流")
    args = parser.parse_args()

    catalog = load_scenario_catalog()
    spec = catalog[args.scenario]
    world = ADSWorld(spec, seed=spec.seed, substeps=6)
    sensor = SensorModel(
        SensorConfig(
            mode=args.sensor,
            enable_lidar=(args.obs_mode == "lidar"),
            enable_bev=(args.obs_mode == "bev"),
        ),
        seed=spec.seed,
    )
    agent = _build_agent(args)
    vision_rt = None
    live_vision_dir: Path | None = None
    if args.vision_model:
        from ads.vision_e2e import VisionE2ERuntime

        vision_rt = VisionE2ERuntime(args.vision_model, device="cuda")
        live_vision_dir = Path(args.capture_dir).resolve() if args.capture_dir else (REPO_ROOT / "logs" / "ads-vision-live-ring")
        live_vision_dir.mkdir(parents=True, exist_ok=True)
        for old in live_vision_dir.glob("frame_*.*"):
            old.unlink()
    assert world.sim is not None and world.semantics is not None
    if isinstance(agent, RuleBaselineAdapter):
        agent.bind_sim(world.sim)
    agent.reset(spec, world.semantics, world.vehicle_config)

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind(("127.0.0.1", 0))
    sock.setblocking(False)
    sim_port = sock.getsockname()[1]
    ue_addr = ("127.0.0.1", args.ue_port)

    ue_proc: subprocess.Popen | None = None
    if not args.no_launch:
        ue_exe = Path(args.ue_exe)
        if not ue_exe.is_file():
            raise FileNotFoundError(f"未找到 UE5 独立可执行文件：{ue_exe}")
        cmd = [
            str(ue_exe),
            "-LiveGameHost",
            f"-MapId={spec.map_id}",
            "-RunMode=free_drive",
            "-Windowed",
            "-ResX=1280",
            "-ResY=720",
        ]
        if args.drive_shot > 0.0:
            cmd.extend([f"-DriveShot={args.drive_shot:.2f}", f"-ShotTag={args.shot_tag}", "-ShowHud"])
        cap_dir = live_vision_dir if live_vision_dir is not None else (Path(args.capture_dir).resolve() if args.capture_dir else None)
        if cap_dir is not None:
            cap_fps = max(8.0, args.capture_fps) if live_vision_dir is not None else args.capture_fps
            cmd.extend([f"-CaptureCameraDir={cap_dir}", f"-CaptureFps={cap_fps:.1f}"])
        ue_proc = subprocess.Popen(cmd, cwd=str(ue_exe.parent))

    def send_text(msg: str) -> None:
        try:
            sock.sendto(msg.encode("utf-8"), ue_addr)
        except OSError:
            pass

    state_payload = json.dumps({
        "phase": "driving",
        "screen": "driving",
        "run_mode": "free_drive",
        "active_map_id": spec.map_id,
        "active_map_name": spec.name,
        "vehicle_id": spec.vehicle_id,
        "vehicle_name": spec.vehicle_id,
        "ai_enabled": True,
        "ai_xray_enabled": False,
        "road_seed": spec.seed,
    }, ensure_ascii=False)

    print(f"[ADS UE5 Replay] Streaming scenario={spec.id} agent={'Vision-E2E-CUDA' if vision_rt else agent.name} -> 127.0.0.1:{args.ue_port}")
    t_start = time.perf_counter()
    last_state_t = -10.0
    truth = world.read_truth()
    prev_ay = truth.ego.lat_accel_mps2
    last_vision_png: Path | None = None
    last_vision_ctrl = Control(steering=0.0, throttle=0.35, brake=0.0, direction=1)
    vision_frames_inferred = 0
    try:
        while True:
            loop_t0 = time.perf_counter()
            elapsed_wall = loop_t0 - t_start
            if elapsed_wall > args.duration + 10.0:
                break
            if ue_proc is not None and ue_proc.poll() is not None:
                break

            # 等待前 2.5 秒让 UE5 窗口初始化并握手
            if elapsed_wall - last_state_t >= 0.4:
                send_text(f"HELLO {sim_port}\n")
                send_text(f"STATE {state_payload}\n")
                last_state_t = elapsed_wall

            # 推进 6 个 120 Hz C++20 子步（前 2.0 秒等待 UE5 握手期间保持静止，防止感知队列与控制器积分提前风up）
            if elapsed_wall > 2.0:
                frame = sensor.sense(truth, world.semantics)
                if vision_rt is not None and live_vision_dir is not None:
                    pngs = sorted(live_vision_dir.glob("frame_*.png"))
                    if len(pngs) >= 2:
                        # 取倒数第二帧以确保 UE5 文件落盘完整
                        cand_png = pngs[-2]
                        if cand_png != last_vision_png:
                            try:
                                last_vision_ctrl, _ = vision_rt.predict_from_png(cand_png, truth.ego.speed_mps)
                                last_vision_png = cand_png
                                vision_frames_inferred += 1
                            except OSError:
                                pass
                    ctrl_to_apply = last_vision_ctrl
                    traj_vis = None
                    preds_vis = ()
                    behavior_lbl = f"视觉端到端闭环 ({vision_frames_inferred}帧)"
                    active_agent_name = "Vision-E2E-CUDA"
                    sensor_lbl = "UE5-RGB-640x360"
                else:
                    out = agent.step(frame, world.semantics, 0.05)
                    ctrl_to_apply = out.control
                    traj_vis = out.trajectory
                    preds_vis = out.debug.get("predictions", ())
                    behavior_lbl = str(out.debug.get("behavior", "ADS"))
                    active_agent_name = agent.name
                    sensor_lbl = f"{args.sensor}+MOT" if args.sensor == "realistic" else "ideal"
                truth = world.step(ctrl_to_apply)
            else:
                frame = None
                traj_vis = None
                preds_vis = ()
                behavior_lbl = "等待 UE5 握手"
                active_agent_name = "Vision-E2E-CUDA" if vision_rt is not None else agent.name
                sensor_lbl = "UE5-RGB-640x360" if vision_rt is not None else args.sensor

            lat_jerk = abs((truth.ego.lat_accel_mps2 - prev_ay) / 0.05)
            prev_ay = truth.ego.lat_accel_mps2
            min_ttc_now, _ = _min_ttc_and_clearance(truth.ego, truth.obstacles, world.semantics)

            snap = world.sim.snapshot()
            p = snap.player
            origin_y = float(snap.origin_y)
            wx, wy = float(p.position[0]), float(p.position[1]) + origin_y
            wz = (
                (sum(float(w.position[2]) for w in p.wheels) / len(p.wheels)) - float(world.vehicle_config.wheel_radius)
                if p.wheels
                else float(p.position[2]) - float(world.vehicle_config.center_of_mass_height)
            )
            vel = p.velocity
            speed_kph = abs(float(p.speed)) * 3.6
            steer_val = float(p.steering)
            signed_speed_mps = float(p.speed)
            lat_g = float(p.lateral_acceleration) / 9.80665
            long_g = float(p.acceleration) / 9.80665
            snap_msg = (
                f"SNAP {wx:.4f} {wy:.4f} {wz:.4f} "
                f"{float(p.heading):.3f} {float(p.pitch):.3f} {float(p.roll):.3f} "
                f"{speed_kph:.2f} {int(p.gear)} {float(p.rpm):.1f} "
                f"{world.progress_m:.2f} {float(spec.goal.target_s):.1f} {world.sim_time_s:.3f} "
                f"2 0 0.0 0.0 "
                f"0 7 0.0400 0.3600 0.9000 "
                f"{steer_val:.3f} {int(snap.collisions)} "
                f"{float(vel[0]):.3f} {float(vel[1]):.3f} {float(vel[2]):.3f} {float(snap.time):.4f} "
                f"{signed_speed_mps:.3f} {steer_val:.2f} "
                f"0.0000 0.0000 {lat_g:.4f} {long_g:.4f} "
                f"{float(p.throttle):.4f} {float(p.brake):.4f} "
                f"8.000 0 -9999.00 0.000\n"
            )
            send_text(snap_msg)

            # 交通车推流
            t_entries = []
            for idx, t in enumerate(snap.traffic):
                if not t.active:
                    continue
                twz = (
                    (sum(float(w.position[2]) for w in t.wheels) / len(t.wheels)) - float(world.vehicle_config.wheel_radius)
                    if t.wheels
                    else float(t.position[2]) - float(world.vehicle_config.center_of_mass_height)
                )
                t_entries.append(
                    f"{float(t.position[0]):.3f},{float(t.position[1])+origin_y:.3f},{twz:.3f},"
                    f"{float(t.heading):.2f},{float(t.pitch):.2f},{float(t.roll):.2f},"
                    f"{float(t.speed):.2f},{idx % 6},{(idx * 2 + 1) % 6},"
                    f"{1 if (t.hazards or t.signal < 0) else 0},{1 if (t.hazards or t.signal > 0) else 0},"
                    f"{int(t.braking)},{int(t.generation) * 32 + idx}"
                )
            send_text(f"TRAF {len(t_entries)}|{';'.join(t_entries)}\n" if t_entries else "TRAF 0|\n")
            # 静态障碍物与横穿目标均作为真实物理实体通过 ADOBS 渲染（--no-overlay 下仍可见）
            phys_obs = tuple(
                o for o in truth.obstacles if o.is_static or o.kind in ("pedestrian", "cyclist", "cross_vehicle")
            )
            send_text(format_adobs_packet(phys_obs, world.semantics, perception=False))
            if args.no_overlay:
                send_text("ADTRAJ 0 0|\n")
                send_text("ADPERC 0|\n")
                send_text("ADPRED 0|\n")
                send_text("ADSHUD 0|||||\n")
            elif vision_rt is not None:
                send_text("ADTRAJ 0 0|\n")
                send_text("ADPERC 0|\n")
                send_text("ADPRED 0|\n")
                send_text(format_adshud_packet(active_agent_name, behavior_lbl, sensor_lbl, min_ttc_now, lat_jerk))
            else:
                send_text(format_adtraj_packet(traj_vis, world.semantics))
                if frame is not None:
                    send_text(format_adobs_packet(frame.obstacles, world.semantics, perception=True))
                send_text(format_adpred_packet(preds_vis, world.semantics))
                send_text(format_adshud_packet(active_agent_name, behavior_lbl, sensor_lbl, min_ttc_now, lat_jerk))

            reached, _ = world.check_goal_reached(truth.ego)
            if (reached or truth.ego.collisions > 0) and args.drive_shot <= 0.0:
                print(
                    f"[ADS UE5 Replay] Finished: progress={world.progress_m:.1f}m col={truth.ego.collisions} "
                    f"reached={reached} vision_frames={vision_frames_inferred}"
                )
                break

            dt_sleep = 0.05 - (time.perf_counter() - loop_t0)
            if dt_sleep > 0.0:
                time.sleep(dt_sleep)
    finally:
        print(
            f"[ADS UE5 Replay] Summary: scenario={spec.id} progress={world.progress_m:.1f}m "
            f"speed={truth.ego.speed_mps * 3.6:.1f}km/h d={truth.ego.d:+.2f}m col={truth.ego.collisions} "
            f"vision_frames={vision_frames_inferred}"
        )
        world.close()
        sock.close()
        if ue_proc is not None and ue_proc.poll() is None and args.drive_shot > 0.0:
            try:
                ue_proc.wait(timeout=8.0)
            except subprocess.TimeoutExpired:
                ue_proc.terminate()


if __name__ == "__main__":
    main()
