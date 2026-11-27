"""CoastalDrive 内部 Panda3D 坐标系与 ISO 8855 /《汽车理论》坐标系唯一转换出口。

符号约定对照表（全部以右手坐标系定义）：
- CoastalDrive 内部（Panda3D Z-Up）：
  - 世界/车身轴：+Y 向前，+X 向右，+Z 向上
  - 航向角 heading (deg)：绕 +Z 逆时针为正（左转为正，0° 指向 +Y）
  - 前轮转角 steering (deg)：右转为正，左转为负
  - 纵向速度 u / 加速度 ax：向前为正
  - 横向速度 v_right / 加速度 ay：向右为正
  - 横摆角速度 yaw_rate (rad/s)：绕 +Z 逆时针（左转）为正
  - 质心侧偏角 beta (deg)：atan2(v_right, |u|)，向右滑为正
  - 车身侧倾角 roll (deg)：绕 +Y 右倾（右侧下沉）为正
  - 轮胎纵/侧向力 (fx, fy)：fx 向前为正，fy 向右为正；侧偏角 alpha = atan2(vy_right, max(|vx|, v_min))
- ISO 8855 /《汽车理论》车辆坐标系（Z-Up）：
  - 世界/车身轴：+X 向前，+Y 向左，+Z 向上
  - 航向角 psi (deg / rad)：绕 +Z 逆时针（左转）为正，0° 指向 +X_iso（即初始前进方向 +Y_cd）
  - 平面坐标：(X_iso, Y_iso) = (y_cd - y0, -(x_cd - x0))
  - 前轮转角 delta (deg / rad)：左转为正，右转为负（delta_iso = -steering_cd）
  - 纵向速度 u / 加速度 ax：向前为正（同号）
  - 横向速度 v / 加速度 ay：向左为正（v_iso = -v_right_cd, ay_iso = -ay_cd）
  - 横摆角速度 r (rad/s)：左转为正（r_iso = yaw_cd）
  - 质心侧偏角 beta (deg / rad)：atan2(v_iso, |u|)，向左滑为正（beta_iso = -beta_cd）
  - 车身侧倾角 phi (deg)：绕 +X 右倾（右侧下沉）为正（roll_iso = roll_cd）
  - 轮胎纵/侧向力与侧偏角：Fx_iso = fx_cd，Fy_iso = -fy_cd，alpha_iso = -alpha_cd，kappa_iso = kappa_cd，Fz_iso = fz_cd
"""

from __future__ import annotations

import math

WHEELS = ("fl", "fr", "rl", "rr")


def cd_pos_to_iso(pos_xy: tuple[float, float],
                  origin_xy: tuple[float, float] = (0.0, 0.0)) -> tuple[float, float]:
    """将 CoastalDrive 平面位置 (x_cd, y_cd) 转为以 origin 为原点的 ISO (X_iso, Y_iso)。"""
    dx = float(pos_xy[0]) - float(origin_xy[0])
    dy = float(pos_xy[1]) - float(origin_xy[1])
    return dy, -dx


def iso_pos_to_cd(pos_iso: tuple[float, float],
                  origin_xy: tuple[float, float] = (0.0, 0.0)) -> tuple[float, float]:
    """将 ISO 平面位置 (X_iso, Y_iso) 还原为 CoastalDrive (x_cd, y_cd)。"""
    x_iso, y_iso = float(pos_iso[0]), float(pos_iso[1])
    return float(origin_xy[0]) - y_iso, float(origin_xy[1]) + x_iso


def cd_steer_deg_to_iso(steering_cd_deg: float) -> float:
    return -float(steering_cd_deg)


def iso_steer_deg_to_cd(delta_iso_deg: float) -> float:
    return -float(delta_iso_deg)


def cd_body_vec_to_iso(vx_forward: float, vy_right: float) -> tuple[float, float]:
    """将车身系 (前向, 右向) 转为 ISO 车身系 (前向 +X, 左向 +Y)。"""
    return float(vx_forward), -float(vy_right)


def iso_body_vec_to_cd(vx_iso: float, vy_iso: float) -> tuple[float, float]:
    """将 ISO 车身系 (前向 +X, 左向 +Y) 还原为 (前向, 右向)。"""
    return float(vx_iso), -float(vy_iso)


def cd_tire_to_iso(fx_cd: float, fy_cd: float, alpha_cd_rad: float | None,
                   kappa_cd: float | None, fz_cd: float) -> dict:
    """将单轮轮胎力与滑移量由 CoastalDrive 转为 ISO 8855 口径。"""
    return {
        "fx_N": float(fx_cd),
        "fy_N": -float(fy_cd),
        "fz_N": float(fz_cd),
        "alpha_rad": None if alpha_cd_rad is None else -float(alpha_cd_rad),
        "kappa": None if kappa_cd is None else float(kappa_cd),
    }


def iso_tire_to_cd(fx_iso: float, fy_iso: float, alpha_iso_rad: float | None,
                   kappa_iso: float | None, fz_iso: float) -> dict:
    """将单轮轮胎力与滑移量由 ISO 8855 还原为 CoastalDrive 口径。"""
    return {
        "fx_N": float(fx_iso),
        "fy_N": -float(fy_iso),
        "fz_N": float(fz_iso),
        "alpha_rad": None if alpha_iso_rad is None else -float(alpha_iso_rad),
        "kappa": None if kappa_iso is None else float(kappa_iso),
    }


def sample_row_to_iso(row: dict, origin_xy: tuple[float, float] = (0.0, 0.0)) -> dict:
    """将 lab_signals 单拍采样字典转换为完整 ISO 8855 /《汽车理论》口径字典（只读导出）。"""
    x_iso, y_iso = cd_pos_to_iso((row["pos_x"], row["pos_y"]), origin_xy)
    u_mps = float(row["speed"]) / 3.6
    beta_cd = row.get("beta")
    beta_iso_deg = None if beta_cd is None else -float(beta_cd)
    v_iso_mps = None if beta_iso_deg is None else abs(u_mps) * math.tan(math.radians(beta_iso_deg))
    out = {
        "coordinate_frame": "ISO-8855",
        "time_s": float(row["time"]),
        "tick": int(row["tick"]),
        "phase": row.get("phase"),
        "X_m": x_iso,
        "Y_m": y_iso,
        "psi_deg": float(row["heading"]),
        "u_mps": u_mps,
        "v_mps": v_iso_mps,
        "speed_kph": float(row["speed"]),
        "horizontal_speed_mps": float(row["horizontal_speed"]),
        "ax_mps2": float(row["ax"]),
        "ay_mps2": -float(row["ay"]),
        "r_radps": float(row["yaw"]),
        "beta_deg": beta_iso_deg,
        "roll_deg": float(row["roll"]),
        "delta_deg": -float(row["steering"]),
        "delta_request_deg": -float(row["steering_request"]),
        "brake_request": float(row["brake_request"]),
        "throttle_request": float(row["throttle_request"]),
        "path_error_m": None if row.get("path_error") is None else float(row["path_error"]),
    }
    for wheel in WHEELS:
        alpha = row.get(f"alpha_{wheel}")
        out[f"fx_{wheel}_N"] = float(row[f"fx_{wheel}"])
        out[f"fy_{wheel}_N"] = -float(row[f"fy_{wheel}"])
        out[f"fz_{wheel}_N"] = float(row[f"sample_load_{wheel}"])
        out[f"kappa_{wheel}"] = None if row.get(f"kappa_{wheel}") is None else float(row[f"kappa_{wheel}"])
        out[f"alpha_{wheel}_rad"] = None if alpha is None else -float(alpha)
        out[f"omega_{wheel}_radps"] = float(row[f"omega_{wheel}"])
        out[f"pressure_{wheel}"] = float(row[f"pressure_{wheel}"])
        util = row.get(f"utilization_{wheel}")
        out[f"utilization_{wheel}"] = None if util is None else float(util)
    return out


def samples_to_iso(rows, origin_xy: tuple[float, float] | None = None) -> list[dict]:
    """将整条 120 Hz 采样序列批量转为 ISO 8855 口径。"""
    if not rows:
        return []
    if origin_xy is None:
        origin_xy = (float(rows[0]["pos_x"]), float(rows[0]["pos_y"]))
    return [sample_row_to_iso(row, origin_xy) for row in rows]
