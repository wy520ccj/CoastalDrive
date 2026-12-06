"""在 RTX 4060 CUDA 上训练 UE5 640x360 前视视觉端到端驾驶模型（RGB + 车速 -> 转向与油门/刹车）。"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

if __name__ == "__main__":
    try:
        import torch as _preload_torch  # noqa: F401
    except ImportError:
        pass

import numpy as np

REPO_ROOT = Path(__file__).resolve().parents[2]
SRC_DIR = REPO_ROOT / "src"
for _p in (REPO_ROOT, SRC_DIR):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from ads.vision_e2e import build_vision_e2e_net, load_rgb_array, normalize_steer_deg


def main() -> None:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import torch
    from torch import nn
    from torch.utils.data import DataLoader, TensorDataset

    parser = argparse.ArgumentParser(description="RTX 4060 CUDA 前视视觉端到端驾驶模型训练")
    parser.add_argument("--dataset", default="logs/ads-vision-dataset", help="collect_ue5_vision_dataset.py 生成的数据集目录")
    parser.add_argument("--epochs", type=int, default=28)
    parser.add_argument("--batch-size", type=int, default=32)
    parser.add_argument("--lr", type=float, default=1.2e-3)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--output", default="logs/ads-train/stage3-vision-e2e", help="模型与曲线输出目录")
    args = parser.parse_args()

    ds_root = Path(args.dataset).resolve()
    index = json.loads((ds_root / "dataset_index.json").read_text(encoding="utf-8"))
    frames = index["frames"]
    if len(frames) < 16:
        raise RuntimeError(f"视觉数据集样本数过少 ({len(frames)})，请先采集更多帧")

    rng = np.random.default_rng(args.seed)
    rgb_list: list[np.ndarray] = []
    spd_list: list[float] = []
    tgt_list: list[list[float]] = []
    sc_list: list[str] = []

    for item in frames:
        png_path = ds_root / item["png"]
        if not png_path.is_file():
            continue
        meta = item["meta"]
        speed_mps = float(meta["speed_kph"]) / 3.6
        steer_norm = normalize_steer_deg(float(meta["steer_deg"]), speed_mps)
        accel_cmd = float(np.clip(float(meta["throttle"]) - float(meta["brake"]), -1.0, 1.0))
        arr = load_rgb_array(png_path)
        rgb_list.append(arr)
        spd_list.append(speed_mps / 35.0)
        tgt_list.append([steer_norm, accel_cmd])
        sc_list.append(str(item.get("scenario", "default")))

    x_rgb = np.asarray(rgb_list, dtype=np.float32)
    x_spd = np.asarray(spd_list, dtype=np.float32)
    y_tgt = np.asarray(tgt_list, dtype=np.float32)

    # 按场景末尾 15% 连续时间块划留出验证集，杜绝相邻 0.1s 视频帧随机打散导致的时序数据泄露
    by_sc: dict[str, list[int]] = {}
    for idx_f, sc_name in enumerate(sc_list):
        by_sc.setdefault(sc_name, []).append(idx_f)
    tr_idx_list: list[int] = []
    val_idx_list: list[int] = []
    for idxs in by_sc.values():
        n_sc_val = max(2, int(len(idxs) * 0.15))
        if len(idxs) <= n_sc_val + 2:
            tr_idx_list.extend(idxs)
        else:
            tr_idx_list.extend(idxs[:-n_sc_val])
            val_idx_list.extend(idxs[-n_sc_val:])
    if not val_idx_list:
        perm = rng.permutation(len(x_rgb))
        n_val = max(8, int(len(x_rgb) * 0.15))
        val_idx = perm[:n_val]
        tr_idx = perm[n_val:]
    else:
        tr_idx = np.asarray(tr_idx_list, dtype=np.int64)
        val_idx = np.asarray(val_idx_list, dtype=np.int64)

    # 训练集左右镜像数据增强（水平翻转图像并同步反号转向角，消除单向弯道/换道偏差）
    tr_rgb_aug = np.concatenate([x_rgb[tr_idx], x_rgb[tr_idx, :, :, ::-1].copy()], axis=0)
    tr_spd_aug = np.concatenate([x_spd[tr_idx], x_spd[tr_idx]], axis=0)
    y_flip = y_tgt[tr_idx].copy()
    y_flip[:, 0] *= -1.0
    tr_y_aug = np.concatenate([y_tgt[tr_idx], y_flip], axis=0)

    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    torch.manual_seed(args.seed)
    net = build_vision_e2e_net().to(device)
    opt = torch.optim.AdamW(net.parameters(), lr=args.lr, weight_decay=1e-4)
    sched = torch.optim.lr_scheduler.CosineAnnealingLR(opt, T_max=args.epochs)

    train_loader = DataLoader(
        TensorDataset(torch.from_numpy(tr_rgb_aug), torch.from_numpy(tr_spd_aug), torch.from_numpy(tr_y_aug)),
        batch_size=args.batch_size,
        shuffle=True,
    )
    val_rgb_t = torch.from_numpy(x_rgb[val_idx]).to(device)
    val_spd_t = torch.from_numpy(x_spd[val_idx]).to(device)
    val_y_t = torch.from_numpy(y_tgt[val_idx]).to(device)

    out_dir = Path(args.output)
    out_dir.mkdir(parents=True, exist_ok=True)
    best_val = float("inf")
    best_path = out_dir / "best_vision_e2e.pt"
    history: list[dict] = []
    t0 = time.perf_counter()

    for epoch in range(1, args.epochs + 1):
        net.train()
        tr_losses = []
        for brgb, bspd, by in train_loader:
            brgb = brgb.to(device)
            bspd = bspd.to(device)
            by = by.to(device)
            # 轻量亮度与对比度抖动增强泛化
            gain = 1.0 + (torch.rand((brgb.size(0), 1, 1, 1), device=device) - 0.5) * 0.24
            brgb = torch.clamp(brgb * gain, 0.0, 1.0)
            pred = net(brgb, bspd)
            # 对转向动作与非零转向样本施加更高权重，提升变道与弯道跟踪精度
            w_steer = 2.5 + 3.0 * torch.abs(by[:, 0])
            loss_steer = (w_steer * nn.functional.smooth_l1_loss(pred[:, 0], by[:, 0], reduction="none")).mean()
            loss_accel = nn.functional.smooth_l1_loss(pred[:, 1], by[:, 1])
            loss = loss_steer + loss_accel
            opt.zero_grad()
            loss.backward()
            nn.utils.clip_grad_norm_(net.parameters(), 2.0)
            opt.step()
            tr_losses.append(float(loss.item()))
        sched.step()

        net.eval()
        with torch.no_grad():
            vpred = net(val_rgb_t, val_spd_t)
            val_steer_mae = float(torch.abs(vpred[:, 0] - val_y_t[:, 0]).mean().item())
            val_accel_mae = float(torch.abs(vpred[:, 1] - val_y_t[:, 1]).mean().item())
            val_loss = float(nn.functional.smooth_l1_loss(vpred, val_y_t).item())

        row = {
            "epoch": epoch,
            "train_loss": round(float(np.mean(tr_losses)), 5),
            "val_loss": round(val_loss, 5),
            "val_steer_mae": round(val_steer_mae, 4),
            "val_accel_mae": round(val_accel_mae, 4),
        }
        history.append(row)
        if val_loss < best_val:
            best_val = val_loss
            torch.save(
                {
                    "model_state_dict": net.state_dict(),
                    "meta": {
                        "device": str(device),
                        "cuda_name": torch.cuda.get_device_name(0) if torch.cuda.is_available() else "cpu",
                        "train_frames": len(tr_idx),
                        "val_frames": len(val_idx),
                        "best_epoch": epoch,
                        "best_val_loss": round(best_val, 5),
                        "val_steer_mae": round(val_steer_mae, 4),
                        "val_accel_mae": round(val_accel_mae, 4),
                    },
                },
                str(best_path),
            )

    elapsed = time.perf_counter() - t0
    summary = {
        "device": str(device),
        "cuda_name": torch.cuda.get_device_name(0) if torch.cuda.is_available() else "cpu",
        "total_raw_frames": len(x_rgb),
        "train_augmented_frames": len(tr_rgb_aug),
        "val_frames": len(val_idx),
        "epochs": args.epochs,
        "elapsed_s": round(elapsed, 2),
        "best_val_loss": round(best_val, 5),
        "best_checkpoint": str(best_path),
        "history": history,
    }
    (out_dir / "vision_train_metrics.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    fig, ax = plt.subplots(figsize=(7.2, 4.0), dpi=130)
    epochs_x = [h["epoch"] for h in history]
    ax.plot(epochs_x, [h["train_loss"] for h in history], label="Train Weighted Loss", linewidth=2.0)
    ax.plot(epochs_x, [h["val_loss"] for h in history], label="Val Smooth-L1 Loss", linewidth=2.0)
    ax.plot(epochs_x, [h["val_steer_mae"] for h in history], linestyle="--", label="Val Steer MAE", linewidth=1.8)
    ax.set_xlabel("Epoch")
    ax.set_ylabel("Loss / MAE")
    ax.set_title("CoastalDrive UE5 640x360 Vision End-to-End Training (RTX 4060 CUDA)")
    ax.grid(True, alpha=0.25)
    ax.legend()
    fig.tight_layout()
    fig.savefig(out_dir / "vision_loss_curve.png")
    plt.close(fig)

    print(f"[VisionE2E] Training complete in {elapsed:.1f}s -> {best_path} (best_val_loss={best_val:.5f})")


if __name__ == "__main__":
    main()
