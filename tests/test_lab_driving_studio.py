"""试验台内嵌智驾研发工作台与统一服务层回归测试。"""

from __future__ import annotations

import json
import time
from pathlib import Path

import numpy as np

from ads import lab_registry, lab_service
from ads.stack import NumpyMLPModel
from game_fast_backend import FastGameSimulation
from ue5_telemetry import UE5TelemetryRecorder
from vehicle_designs import vehicle_design
from vehicle_state import FIXED_DT, Control

CAR = "gr86-2022-premium-6mt"


def _make_live_telemetry(root: Path, *, map_id: str = "coastal-corridor") -> Path:
    cfg = vehicle_design(CAR).config
    sim = FastGameSimulation(
        config=cfg, track="endless", road_shape="hills", road_seed=53, traffic_count=0,
    )
    try:
        recorder = UE5TelemetryRecorder(
            vehicle_design_id=CAR,
            vehicle_name=vehicle_design(CAR).name,
            vehicle_config=cfg,
            map_id=map_id,
            run_mode="free_drive",
            control_source="human",
            controller_profile={"mode": "stock_esc"},
            road={"track": "endless", "shape": "hills", "seed": 53},
        )
        for idx in range(6):
            ctrl = Control(steering=0.05 if idx > 1 else 0.0, throttle=0.5)
            sim.step(ctrl, FIXED_DT)
            recorder.append(
                sim.snapshot(),
                sim.last_vehicle_command,
                policy_control=ctrl,
                asphalt_mu=sim.asphalt_mu,
            )
        return recorder.export(root)
    finally:
        sim.close()


def _seed_sample_lab(lab_root: Path, published_dir: Path) -> tuple[Path, Path]:
    rng = np.random.default_rng(7)
    obs = rng.normal(0.0, 0.3, size=(24, 44)).astype(np.float32)
    act = np.clip(rng.normal(0.0, 0.2, size=(24, 2)), -1.0, 1.0).astype(np.float32)
    lab_registry.save_dataset(
        "demo-44d", obs, act,
        source="human_telemetry", obs_contract="obs-44d-v2", action_contract="direct-2d-v1",
        scenarios=["coastal-corridor"], vehicle_id=CAR, root=lab_root, seeds=[53],
    )
    exp_dir = lab_registry.create_experiment(
        "ppo-demo-exp",
        algorithm="PPO",
        preset="fast",
        hyperparams={"timesteps": 256, "seed": 42},
        obs_contract="obs-44d-v2",
        action_contract="direct-2d-v1",
        scenarios=["highway_cutin_dry"],
        seed=42,
        git_commit="testcommit",
        lineage={"dataset_id": "demo-44d"},
        root=lab_root,
    )
    model = NumpyMLPModel.random_init(44, act_dim=2, hidden=16, seed=11)
    model.obs_mean = np.zeros(44, dtype=np.float32)
    model.obs_std = np.ones(44, dtype=np.float32)
    for steps, score in ((128, 71.5), (256, 86.2)):
        lab_registry.save_checkpoint(
            "ppo-demo-exp",
            steps,
            backend="numpy",
            save_artifacts=lambda pending, m=model: m.save_npz(
                pending / "weights.npz", {"obs_dim": 44, "observation_contract": "obs-44d-v2"},
            ),
            rng_state={"seed": 42},
            metrics={"mean_score": score},
            root=lab_root,
        )
    # 写入一个合法用户策略到 published_dir
    strat_dir = published_dir / "user_demo_v1"
    strat_dir.mkdir(parents=True, exist_ok=True)
    weights = strat_dir / "weights.npz"
    model.save_npz(weights, {"obs_dim": 44, "observation_contract": "obs-44d-v2"})
    manifest = {
        "schema": "coastal-driving-strategy-v1",
        "id": "user_demo_v1",
        "display_name": "用户试作策略 v1",
        "version": "1.0",
        "algorithm": "PPO",
        "runtime_format": "numpy_mlp_v1",
        "observation_contract": "obs-44d-v2",
        "action_contract": "direct-2d-v1",
        "obs_dim": 44,
        "action_dim": 2,
        "hidden_sizes": [16, 16],
        "weights_file": "weights.npz",
        "weights_sha256": lab_registry.digest(weights),
        "supported_vehicles": ["*"],
        "supported_maps": ["*"],
        "eval_summary": "validated / 94.5/100",
    }
    (strat_dir / "strategy.json").write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    (strat_dir / "eval_summary.json").write_text(json.dumps({
        "status": "validated", "suite": "flagship_3maps", "mean_score": 94.5,
        "completion_rate_pct": 100.0, "collision_rate_pct": 0.0, "min_ttc_s": 14.2, "solver_emerg_count": 0,
    }), encoding="utf-8")
    (strat_dir / "report.html").write_text("<html><body>ok</body></html>", encoding="utf-8")
    return exp_dir, strat_dir


def test_lab_service_datasets_experiments_telemetry_and_catalog(tmp_path):
    lab_root = tmp_path / "lab"
    pub_dir = tmp_path / "published"
    tel_root = tmp_path / "telemetry"
    _seed_sample_lab(lab_root, pub_dir)
    # 放入一个损坏数据集目录，服务层须隔离报错而不崩溃
    bad_ds = lab_root / "datasets" / "broken-ds"
    bad_ds.mkdir(parents=True, exist_ok=True)
    (bad_ds / "dataset.json").write_text("{broken", encoding="utf-8")

    datasets, ds_errors = lab_service.list_datasets(lab_root=lab_root)
    assert [d["dataset_id"] for d in datasets] == ["demo-44d"]
    assert len(ds_errors) == 1 and "broken-ds" in ds_errors[0]

    tel_folder = _make_live_telemetry(tel_root)
    tel_rows = lab_service.list_telemetry_records(telemetry_root=tel_root)
    assert len(tel_rows) == 1 and tel_rows[0]["map_id"] == "coastal-corridor"

    imported = lab_service.import_telemetry_dataset(tel_folder, "human-f9-01", lab_root=lab_root)
    assert (imported / "dataset.json").is_file()
    datasets2, _ = lab_service.list_datasets(lab_root=lab_root)
    assert {d["dataset_id"] for d in datasets2} == {"demo-44d", "human-f9-01"}

    exps, exp_errors = lab_service.list_experiments(lab_root=lab_root)
    assert not exp_errors and len(exps) == 1
    assert exps[0]["curve_label"] == "评测均分"
    assert exps[0]["curve_points"] == [(128, 71.5), (256, 86.2)]
    assert len(exps[0]["checkpoints"]) == 2 and all(c["valid"] for c in exps[0]["checkpoints"])

    strategies = lab_service.list_game_strategies(published_dir=pub_dir, lab_root=lab_root)
    user_row = next(row for row in strategies if row["id"] == "user_demo_v1")
    assert user_row["compatible"] is True
    assert user_row["source"] == "published"
    assert user_row["evaluation"]["mean_score"] == 94.5
    assert Path(user_row["report_path"]).is_file()

    lab_service.remove_published_strategy("user_demo_v1", published_dir=pub_dir)
    remaining = lab_service.list_game_strategies(published_dir=pub_dir, lab_root=lab_root)
    assert all(row["id"] != "user_demo_v1" for row in remaining)


def test_lab_job_runner_isolated_bc_subprocess(tmp_path):
    lab_root = tmp_path / "lab"
    pub_dir = tmp_path / "published"
    _seed_sample_lab(lab_root, pub_dir)
    runner = lab_service.LabJobRunner(lab_root=lab_root, published_dir=pub_dir)
    job = runner.start_train(
        algo="bc",
        preset="fast",
        obs_mode="highway44",
        action_mode="direct",
        scenarios="highway_cutin_dry",
        exp_id="bc-subproc-01",
        dataset_id="demo-44d",
        seed=9,
    )
    assert job.status == "running"
    deadline = time.monotonic() + 30.0
    while runner.busy and time.monotonic() < deadline:
        time.sleep(0.1)
    status = runner.poll()
    assert status is not None
    assert status.status == "completed", "\n".join(status.tail_lines)
    assert status.returncode == 0
    exps, errors = lab_service.list_experiments(lab_root=lab_root)
    assert not errors
    bc_exp = next(e for e in exps if e["exp_id"] == "bc-subproc-01")
    assert bc_exp["algorithm"] == "BC"
    assert len(bc_exp["checkpoints"]) == 1 and bc_exp["checkpoints"][0]["valid"]


def test_embedded_driving_studio_panel_offscreen(tmp_path):
    from lab_application import VehicleLab

    lab_root = tmp_path / "lab"
    pub_dir = tmp_path / "published"
    tel_root = tmp_path / "telemetry"
    _seed_sample_lab(lab_root, pub_dir)
    _make_live_telemetry(tel_root)

    lab = VehicleLab(offscreen=True, output=tmp_path / "out", scheme_root=tmp_path / "schemes",
                     workspace_path=tmp_path / "vehicle.json")
    try:
        studio = lab.driving_studio
        studio.lab_root = lab_root
        studio.published_dir = pub_dir
        studio.telemetry_root = tel_root
        studio.runner = lab_service.LabJobRunner(lab_root=lab_root, published_dir=pub_dir)

        studio.show(tab="datasets")
        assert not studio.root.isHidden()
        assert len(studio.datasets) == 1
        assert len(studio.telemetry_records) == 1

        # 一键导入 F9 实驾遥测
        studio.tel_ds_id_entry.enterText("ui-human-01")
        studio.import_selected_telemetry()
        assert any(d["dataset_id"] == "ui-human-01" for d in studio.datasets)

        # 切到实验训练页并触发血缘派生预填
        studio.switch_tab("experiments")
        assert studio.active_tab == "experiments"
        studio.fork_selected_experiment()
        assert studio.fork_source is not None
        assert "ppo-demo-exp" in studio.fork_source_label

        # 切到评测发布页
        studio.goto_publish_selected()
        assert studio.active_tab == "publish"
        assert studio._selected_publish_checkpoint() is not None

        # 切到游戏策略库页，确认用户策略可见并支持派生和下架
        studio.switch_tab("catalog")
        assert any(s["id"] == "user_demo_v1" for s in studio.strategies)
        studio.strategy_index = next(i for i, s in enumerate(studio.strategies) if s["id"] == "user_demo_v1")
        studio._present_catalog()
        studio.remove_selected_strategy()
        assert all(s["id"] != "user_demo_v1" for s in studio.strategies)

        # 日志抽屉与 Esc 逐级收起
        studio.toggle_log_panel()
        assert not studio.log_panel.isHidden()
        lab.escape()
        assert studio.log_panel.isHidden() and not studio.root.isHidden()
        lab.escape()
        assert studio.root.isHidden()
    finally:
        lab.close()
