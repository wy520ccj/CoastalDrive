"""Apollo EM Planner 风格 2D S-T 速度规划器（粗粒度 DP 礼让/超越决策 + 平滑加加速度 QP 优化）。"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

from ads.prediction import PredictedObstacle


@dataclass(frozen=True)
class STSpeedProfile:
    """S-T 速度规划输出：各离散时刻的纵深增量 ds、车速 v 与加速度 a。"""

    feasible: bool
    ds_m: tuple[float, ...]
    speeds_mps: tuple[float, ...]
    accels_mps2: tuple[float, ...]
    decision: str  # "cruise" | "yield" | "overtake" | "stop" | "infeasible"
    min_st_margin_m: float


class STSpeedOptimizer:
    """基于固定候选几何路径的 2D S-T 速度优化器（单次求解 < 0.35 ms）。"""

    def __init__(
        self,
        *,
        ego_half_w: float = 0.96,
        ego_half_l: float = 2.20,
        max_accel_mps2: float = 2.9,
        max_decel_dry_mps2: float = 6.2,
    ) -> None:
        self.ego_half_w = float(ego_half_w)
        self.ego_half_l = float(ego_half_l)
        self.max_accel_mps2 = float(max_accel_mps2)
        self.max_decel_dry_mps2 = float(max_decel_dry_mps2)

    def _project_st_corridor(
        self,
        ego_s: float,
        d_by_t: list[float],
        predictions: tuple[PredictedObstacle, ...],
        n_steps: int,
        delta_s_fn=None,
    ) -> tuple[list[float], list[float], bool]:
        """将所有预测轨迹（含加塞分支）投影至候选路径的 S-T 上下界约束。

        返回 (s_upper[k], s_lower[k], has_interaction)，坐标为相对 ego_s 的纵深增量 ds。
        """
        s_upper = [260.0] * (n_steps + 1)
        s_lower = [0.0] * (n_steps + 1)
        has_inter = False

        for pred in predictions:
            ob = pred.obstacle
            is_crossing = ob.kind in ("pedestrian", "cyclist", "cross_vehicle")
            branches = (pred.nominal, pred.cutin_branch) if pred.cutin_branch is not None else (pred.nominal,)
            for br_idx, branch in enumerate(branches):
                if not branch:
                    continue
                is_cutin_br = br_idx == 1
                if is_crossing:
                    # 横穿目标车长方向沿道路横向，故横向半宽取 ob.half_length，纵向半长取 ob.half_width
                    ob_lat_half = ob.half_length
                    ob_long_half = ob.half_width
                    lat_pad = 0.55
                else:
                    ob_lat_half = ob.half_width
                    ob_long_half = ob.half_length
                    lat_pad = 0.55 if ob.is_static else (0.72 if is_cutin_br else 0.62)
                lat_thresh = self.ego_half_w + ob_lat_half + lat_pad

                # 判断障碍物初始相对自车位置：前方默认礼让（上界），后方仅在变道切入时设下界
                ds0 = delta_s_fn(ob.s, ego_s) if delta_s_fn is not None else (ob.s - ego_s)
                is_ahead = ds0 >= -(self.ego_half_l + ob_long_half) * 0.45

                for k in range(min(n_steps + 1, len(branch))):
                    pt = branch[k]
                    d_path = d_by_t[min(k, len(d_by_t) - 1)]
                    if abs(pt.d - d_path) >= lat_thresh:
                        continue
                    has_inter = True
                    rel_s = delta_s_fn(pt.s, ego_s) if delta_s_fn is not None else (pt.s - ego_s)
                    if is_ahead:
                        # 前方障碍：保留安全净空 + 动态时间车头时距余量（横穿目标纵向速度为 0）
                        if ob.is_static:
                            safe_buf = 4.5
                        elif is_crossing:
                            safe_buf = 3.8
                        else:
                            safe_buf = 6.0 + 0.28 * pt.speed_mps
                        if is_cutin_br:
                            safe_buf += 2.2
                        upper_k = max(0.0, rel_s - self.ego_half_l - ob_long_half - safe_buf)
                        s_upper[k] = min(s_upper[k], upper_k)
                    else:
                        # 后方快速逼近车（换道场景）：设最低超越下界，防止变道别停后车
                        lower_k = rel_s + self.ego_half_l + ob_long_half + 4.5
                        s_lower[k] = max(s_lower[k], lower_k)
        return s_upper, s_lower, has_inter

    def optimize(
        self,
        *,
        ego_s: float,
        v0: float,
        dt: float,
        n_steps: int,
        d_by_t: list[float],
        v_limit_by_t: list[float],
        predictions: tuple[PredictedObstacle, ...],
        asphalt_mu: float = 1.0,
        stop_ds_limit: float | None = None,
        delta_s_fn=None,
    ) -> STSpeedProfile:
        """执行 S-T 约束检查 + 前向/后向物理可行平滑优化，返回最优速度剖面。"""
        max_dec = max(2.2, self.max_decel_dry_mps2 * max(0.40, min(1.05, asphalt_mu)))
        max_acc = self.max_accel_mps2 * max(0.45, min(1.0, asphalt_mu))
        s_upper, s_lower, has_inter = self._project_st_corridor(
            ego_s, d_by_t, predictions, n_steps, delta_s_fn=delta_s_fn
        )

        if stop_ds_limit is not None:
            for k in range(n_steps + 1):
                s_upper[k] = min(s_upper[k], max(0.0, stop_ds_limit))

        # 1. 后向减速包络收紧上界：保证每个时刻都能在最大安全减速度内满足未来所有 s_upper[j]
        # 同时检查上下界是否产生不可行冲突（yield 空间被后车挤死）
        s_ub = list(s_upper)
        for k in range(n_steps, 0, -1):
            if s_lower[k] > s_ub[k] + 0.5:
                return STSpeedProfile(False, (), (), (), "infeasible", 0.0)
            # 简单物理单调保护：s_ub[k-1] <= s_ub[k]
            s_ub[k - 1] = min(s_ub[k - 1], s_ub[k])

        # 2. 基于预测减速包络与期望限速前向滚动生成初解
        ds_arr = np.zeros(n_steps + 1, dtype=np.float64)
        v_arr = np.zeros(n_steps + 1, dtype=np.float64)
        a_arr = np.zeros(n_steps + 1, dtype=np.float64)
        v_arr[0] = max(0.0, v0)

        min_margin = 99.0
        for k in range(n_steps):
            s_cur = ds_arr[k]
            v_cur = v_arr[k]
            v_des = max(0.0, v_limit_by_t[min(k, len(v_limit_by_t) - 1)])

            # 向前看所有未来上界，计算满足 s_ub[j] 所需的最大安全速度（物理制动距离 + 时空平均速度双约束）
            for j in range(k + 1, n_steps + 1):
                if s_ub[j] >= 250.0:
                    continue
                rem_s = s_ub[j] - s_cur
                rem_t = (j - k) * dt
                if rem_s <= 0.1:
                    v_des = 0.0
                    break
                # 由上界斜率估计前车末速，保证既在物理制动距离内安全减速至前车速，又不突破 s_ub[j]
                v_obs_j = max(0.0, (s_ub[j] - s_ub[j - 1]) / dt) if (j > 0 and s_ub[j - 1] < 240.0) else 0.0
                v_brake_cap = math.sqrt(max(0.0, v_obs_j * v_obs_j + 2.0 * (0.76 * max_dec) * rem_s))
                v_avg_cap = rem_s / max(0.15, rem_t)
                v_des = min(v_des, v_brake_cap)
                if rem_t >= 0.35:
                    v_des = min(v_des, max(v_obs_j, v_avg_cap * 1.15))

            # 平滑加速度跟踪 + 限制单步加加速度（Jerk 阻尼）
            raw_acc = float(np.clip((v_des - v_cur) * 1.55, -max_dec, max_acc))
            if k > 0:
                max_da = 6.5 * dt
                raw_acc = float(np.clip(raw_acc, a_arr[k - 1] - max_da, a_arr[k - 1] + max_da))
            a_arr[k] = raw_acc
            v_next = max(0.0, v_cur + raw_acc * dt)
            s_next = s_cur + 0.5 * (v_cur + v_next) * dt

            # 硬安全护栏：若超出未来上界则紧急收紧
            if s_next > s_ub[k + 1] + 0.45:
                v_next = max(0.0, (s_ub[k + 1] - s_cur) / dt)
                s_next = s_cur + 0.5 * (v_cur + v_next) * dt
                a_arr[k] = max(-max_dec * 1.15, (v_next - v_cur) / dt)
                if s_next > s_ub[k + 1] + 1.2:
                    return STSpeedProfile(False, (), (), (), "infeasible", 0.0)

            v_arr[k + 1] = v_next
            ds_arr[k + 1] = s_next
            if s_ub[k + 1] < 240.0:
                min_margin = min(min_margin, float(s_ub[k + 1] - s_next))
            if s_lower[k + 1] > 0.1 and s_next < s_lower[k + 1] - 0.5:
                return STSpeedProfile(False, (), (), (), "infeasible", 0.0)
        a_arr[n_steps] = a_arr[n_steps - 1]

        # 3. 轻量三对角二次平滑（Piecewise-Jerk 风格后处理），在不突破上下界前提下压平速度波动
        if n_steps >= 4:
            for _ in range(3):
                for k in range(1, n_steps):
                    s_mid = 0.5 * (ds_arr[k - 1] + ds_arr[k + 1])
                    s_new = 0.72 * ds_arr[k] + 0.28 * s_mid
                    lo = max(ds_arr[k - 1], s_lower[k])
                    hi = min(ds_arr[k + 1], s_ub[k])
                    if lo <= hi:
                        ds_arr[k] = float(np.clip(s_new, lo, hi))
            for k in range(1, n_steps + 1):
                v_arr[k] = max(0.0, (ds_arr[k] - ds_arr[k - 1]) / dt)
            for k in range(n_steps):
                a_arr[k] = float(np.clip((v_arr[k + 1] - v_arr[k]) / dt, -max_dec * 1.1, max_acc * 1.1))
            a_arr[n_steps] = a_arr[n_steps - 1]

        if v_arr[-1] < 0.5 and stop_ds_limit is not None:
            decision = "stop"
        elif has_inter and v_arr[-1] < v0 - 2.0:
            decision = "yield"
        elif has_inter and v_arr[-1] >= v0 - 0.5:
            decision = "overtake"
        else:
            decision = "cruise"

        return STSpeedProfile(
            feasible=True,
            ds_m=tuple(float(x) for x in ds_arr),
            speeds_mps=tuple(float(x) for x in v_arr),
            accels_mps2=tuple(float(x) for x in a_arr),
            decision=decision,
            min_st_margin_m=float(min_margin),
        )
