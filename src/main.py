"""车辆动力学试验台与无头物理校验入口（驾驶游戏已全面迁移至 UE5 独立版）。"""

import argparse
import json
import logging
import multiprocessing
import traceback
from dataclasses import asdict
from pathlib import Path

from paths import user_data


def main():
    from vehicle_designs import DESIGN_VEHICLES, vehicle_design

    parser = argparse.ArgumentParser(
        description="CoastalDrive 车辆动力学试验台与无头物理仿真入口"
    )
    parser.add_argument("--headless", action="store_true", help="无窗口固定步物理仿真")
    parser.add_argument("--lab", action="store_true", help="打开车辆动力学实验室（默认）")
    parser.add_argument("--steps", type=int, default=10000)
    parser.add_argument("--traffic-count", type=int, help="无窗口实验的交通车数；省略时按赛道默认值")
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--physics-workers", type=int, help="数值进程数")
    parser.add_argument("--driving-mode", choices=("game", "simulation"))
    parser.add_argument(
        "--vehicle-design",
        choices=tuple(v.id for v in DESIGN_VEHICLES),
        help="明确选择工程硬件；输入模式只改变辅助",
    )
    parser.add_argument("--vehicle-config", type=Path, help="无窗口入口：重建前加载工程 JSON")
    parser.add_argument("--abs", dest="abs_selection", choices=("on", "off"))
    parser.add_argument("--tcs", dest="tcs_selection", choices=("on", "off"))
    parser.add_argument("--esc", dest="esc_selection", choices=("on", "off"))
    parser.add_argument("--road-shape", choices=("straight", "curves", "hills"), default="straight")
    parser.add_argument("--offscreen", action="store_true", help="离屏启动试验台用于截图或自动校验")
    parser.add_argument("--output", type=Path)
    parser.add_argument(
        "--track", choices=("coastal", "highway", "endless", "test"), default="coastal"
    )
    args = parser.parse_args()
    from driving_modes import DrivingMode

    driving_mode = DrivingMode(args.driving_mode) if args.driving_mode else None
    abs_enabled = None if args.abs_selection is None else args.abs_selection == "on"
    tcs_enabled = None if args.tcs_selection is None else args.tcs_selection == "on"
    esc_enabled = None if args.esc_selection is None else args.esc_selection == "on"
    if args.steps <= 0:
        parser.error("--steps must be positive")
    if args.traffic_count is not None and (args.traffic_count < 0 or not args.headless):
        parser.error("--traffic-count 须非负且只用于 --headless")
    if args.physics_workers is not None and not 0 <= args.physics_workers <= 32:
        parser.error("--physics-workers must be between 0 and 32")
    if args.vehicle_config is not None and not args.headless:
        parser.error("--vehicle-config 仅用于无窗口工程实验，请同时指定 --headless")

    if args.headless:
        from controls import ConstantController
        from simulation import FIXED_DT, Control, Simulation

        selected = driving_mode or DrivingMode.GAME
        base_config = vehicle_design(args.vehicle_design or "game-tuned").config
        if args.vehicle_config is not None:
            from vehicle_parameters import load_vehicle_config

            base_config = load_vehicle_config(args.vehicle_config, base_config)
        config = selected.configured_vehicle(
            abs_enabled, tcs_enabled, esc_enabled, base_config=base_config
        )
        simulation = Simulation(
            args.seed,
            track=args.track,
            road_shape=args.road_shape,
            traffic_count=args.traffic_count,
            config=config,
            input_config=selected.input_config,
            physics_workers=args.physics_workers or 0,
        )
        controller = ConstantController(Control(throttle=0.5))
        try:
            for _ in range(args.steps):
                simulation.step(controller.sample(simulation.snapshot(), FIXED_DT))
            report = asdict(simulation.snapshot())
            report["driving_mode"] = selected.value
            report["vehicle_config"] = asdict(config)
            report["physics_workers"] = (
                simulation._physics_workers.diagnostics()
                if simulation._physics_workers is not None
                else None
            )
            print(json.dumps(report, indent=2))
        finally:
            simulation.close()
        return 0

    logging.basicConfig(
        filename=user_data() / "runtime.log", level=logging.INFO, encoding="utf-8"
    )
    from lab_application import VehicleLab
    from vehicle_workspace import WorkspaceVehicle

    workspace_vehicle = WorkspaceVehicle.load()
    if args.vehicle_design:
        workspace_vehicle = WorkspaceVehicle(
            args.vehicle_design, vehicle_design(args.vehicle_design).config
        )
    elif workspace_vehicle is None:
        workspace_vehicle = WorkspaceVehicle(
            "reference-rwd", vehicle_design("reference-rwd").config
        )
    lab = VehicleLab(
        offscreen=args.offscreen,
        output=args.output,
        workspace_vehicle=workspace_vehicle,
    )
    try:
        lab.engine.run()
        return 0
    finally:
        lab.close()


if __name__ == "__main__":
    multiprocessing.freeze_support()
    try:
        result = main()
    except Exception:
        user_data().joinpath("crash.log").write_text(
            traceback.format_exc(), encoding="utf-8"
        )
        raise
    raise SystemExit(result)
