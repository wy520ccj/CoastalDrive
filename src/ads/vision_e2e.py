"""轻量前视视觉端到端驾驶网络（640x360 UE5 RGB -> 转向/油门控制，RTX 4060 < 2 ms 推理）。"""

from __future__ import annotations

import math
from pathlib import Path

import numpy as np
from PIL import Image

from driver_assist import GAME_INPUT, steering_limit
from vehicle_config import CAR
from vehicle_state import Control

VISION_INPUT_W = 320
VISION_INPUT_H = 180


def load_rgb_array(png_path: Path | str, *, width: int = VISION_INPUT_W, height: int = VISION_INPUT_H) -> np.ndarray:
    """将 UE5 导出的 640x360 PNG 缩放为 (3, H, W) float32 [0, 1] 张量。"""
    with Image.open(png_path) as img:
        rgb = img.convert("RGB").resize((width, height), Image.Resampling.BILINEAR)
        arr = np.asarray(rgb, dtype=np.float32) / 255.0
    return np.transpose(arr, (2, 0, 1))


def normalize_steer_deg(steer_deg: float, speed_mps: float, vehicle_config=CAR) -> float:
    max_lim = max(1.0, float(steering_limit(abs(speed_mps), vehicle_config, GAME_INPUT)))
    return float(np.clip(steer_deg / max_lim, -1.0, 1.0))


def build_vision_e2e_net():
    """构建零外部权重下载依赖的 4 级残差卷积 + 车速融合前视驾驶网络（约 0.9M 参数）。"""
    import torch
    from torch import nn

    class _ConvBlock(nn.Module):
        def __init__(self, c_in: int, c_out: int, stride: int = 2) -> None:
            super().__init__()
            self.conv = nn.Sequential(
                nn.Conv2d(c_in, c_out, kernel_size=3, stride=stride, padding=1, bias=False),
                nn.BatchNorm2d(c_out),
                nn.SiLU(inplace=True),
                nn.Conv2d(c_out, c_out, kernel_size=3, stride=1, padding=1, bias=False),
                nn.BatchNorm2d(c_out),
                nn.SiLU(inplace=True),
            )
            self.skip = (
                nn.Sequential(
                    nn.Conv2d(c_in, c_out, kernel_size=1, stride=stride, bias=False),
                    nn.BatchNorm2d(c_out),
                )
                if (stride != 1 or c_in != c_out)
                else nn.Identity()
            )

        def forward(self, x: torch.Tensor) -> torch.Tensor:
            return self.conv(x) + self.skip(x)

    class CoastalVisionE2ENet(nn.Module):
        def __init__(self) -> None:
            super().__init__()
            self.stem = nn.Sequential(
                nn.Conv2d(3, 24, kernel_size=5, stride=2, padding=2, bias=False),
                nn.BatchNorm2d(24),
                nn.SiLU(inplace=True),
            )
            self.stage1 = _ConvBlock(24, 48, stride=2)
            self.stage2 = _ConvBlock(48, 96, stride=2)
            self.stage3 = _ConvBlock(96, 160, stride=2)
            self.pool = nn.AdaptiveAvgPool2d((3, 5))
            self.head = nn.Sequential(
                nn.Linear(160 * 3 * 5 + 1, 256),
                nn.SiLU(inplace=True),
                nn.Dropout(0.15),
                nn.Linear(256, 96),
                nn.SiLU(inplace=True),
                nn.Linear(96, 2),
                nn.Tanh(),
            )

        def forward(self, rgb: torch.Tensor, speed_norm: torch.Tensor) -> torch.Tensor:
            feat = self.pool(self.stage3(self.stage2(self.stage1(self.stem(rgb))))).flatten(1)
            fused = torch.cat([feat, speed_norm.view(-1, 1)], dim=1)
            return self.head(fused)

    return CoastalVisionE2ENet()


class VisionE2ERuntime:
    """加载已训练的前视视觉驾驶权重并在 RTX 4060 CUDA 上以 < 2 ms/帧实时推理输出 Control。"""

    def __init__(self, checkpoint_path: Path | str, *, device: str = "cuda") -> None:
        import torch

        self.torch = torch
        self.device = torch.device(device if (device == "cuda" and torch.cuda.is_available()) else "cpu")
        self.net = build_vision_e2e_net().to(self.device)
        ckpt = torch.load(str(checkpoint_path), map_location=self.device, weights_only=True)
        state = ckpt["model_state_dict"] if isinstance(ckpt, dict) and "model_state_dict" in ckpt else ckpt
        self.net.load_state_dict(state)
        self.net.eval()
        self.meta = ckpt.get("meta", {}) if isinstance(ckpt, dict) else {}

    def predict_from_png(self, png_path: Path | str, speed_mps: float) -> tuple[Control, tuple[float, float]]:
        arr = load_rgb_array(png_path)
        torch = self.torch
        with torch.no_grad():
            rgb_t = torch.from_numpy(arr).unsqueeze(0).to(self.device)
            spd_t = torch.tensor([[float(speed_mps) / 35.0]], dtype=torch.float32, device=self.device)
            pred = self.net(rgb_t, spd_t)[0].detach().cpu().numpy()
        steer = float(np.clip(pred[0], -1.0, 1.0))
        accel = float(np.clip(pred[1], -1.0, 1.0))
        if not math.isfinite(steer):
            steer = 0.0
        if not math.isfinite(accel):
            accel = 0.0
        throttle = max(0.0, accel)
        brake = max(0.0, -accel) if speed_mps > 0.35 else 0.0
        return Control(steering=steer, throttle=throttle, brake=brake, direction=1), (steer, accel)
