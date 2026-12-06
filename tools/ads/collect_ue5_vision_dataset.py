"""使用 UE5 5.8 Shipping 离线前视相机批量录制带专家真值标注的视觉驾驶数据集。

用法：
  .venv\\Scripts\\python.exe tools/ads/collect_ue5_vision_dataset.py --output logs/ads-vision-dataset --fps 10 --duration-per-scenario 18
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_SCENARIOS = [
    "workzone_lane_drop",
    "ramp_merge_dense",
    "split_mu_emergency_avoid",
    "highway_cutin_wet",
]


def main() -> None:
    parser = argparse.ArgumentParser(description="批量调用 UE5 5.8 Shipping 采集 640x360 前视 RGB + 控制真值数据集")
    parser.add_argument("--scenarios", default=",".join(DEFAULT_SCENARIOS), help="逗号分隔场景 ID")
    parser.add_argument("--agent", choices=("frenet_mpc", "frenet_pp"), default="frenet_mpc")
    parser.add_argument("--fps", type=float, default=10.0, help="离线前视采集帧率")
    parser.add_argument("--duration-per-scenario", type=float, default=16.0, help="每个场景录制秒数")
    parser.add_argument("--output", default="logs/ads-vision-dataset", help="数据集根目录")
    args = parser.parse_args()

    out_root = Path(args.output).resolve()
    out_root.mkdir(parents=True, exist_ok=True)
    scenario_ids = [s.strip() for s in args.scenarios.split(",") if s.strip()]

    all_entries: list[dict] = []
    for sid in scenario_ids:
        clip_dir = out_root / sid
        clip_dir.mkdir(parents=True, exist_ok=True)
        for old in clip_dir.glob("frame_*.*"):
            old.unlink()
        print(f"[VisionDataset] Recording scenario={sid} agent={args.agent} fps={args.fps} dur={args.duration_per_scenario}s ...")
        cmd = [
            sys.executable,
            str(REPO_ROOT / "tools" / "ads" / "replay_in_ue5.py"),
            "--scenario",
            sid,
            "--agent",
            args.agent,
            "--capture-dir",
            str(clip_dir),
            "--capture-fps",
            f"{args.fps:.1f}",
            "--no-overlay",
            "--duration",
            f"{args.duration_per_scenario:.1f}",
            "--drive-shot",
            f"{max(3.0, args.duration_per_scenario - 1.5):.1f}",
            "--shot-tag",
            f"visdata_{sid}",
        ]
        subprocess.run(cmd, check=False)

        pngs = sorted(clip_dir.glob("frame_*.png"))
        kept = 0
        for png in pngs:
            jpath = png.with_suffix(".json")
            if not jpath.is_file():
                continue
            meta = json.loads(jpath.read_text(encoding="utf-8"))
            if float(meta.get("speed_kph", 0.0)) < 2.0:
                continue
            all_entries.append({
                "scenario": sid,
                "png": str(png.relative_to(out_root)).replace("\\", "/"),
                "meta": meta,
            })
            kept += 1
        print(f"[VisionDataset]   -> {sid}: collected {kept} moving frames (total PNGs={len(pngs)})")

    index_path = out_root / "dataset_index.json"
    index_path.write_text(
        json.dumps({"total_frames": len(all_entries), "scenarios": scenario_ids, "frames": all_entries}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    print(f"[VisionDataset] Done: {len(all_entries)} labeled 640x360 frames -> {index_path}")


if __name__ == "__main__":
    main()
