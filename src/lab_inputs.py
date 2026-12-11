"""试验台数值输入边界；错误携带字段，供界面定位而不猜测异常文本。"""

import math

from vehicle_state import FIXED_DT

FIELDS = {
    "speed": ("初速", "km/h", 0., 200.),
    "mu": ("路面附着系数", "", .1, 2.),
    "duration": ("时长", "s", FIXED_DT, 60.),
    "steer": ("目标转角", "°", -90., 90.),
    "onset": ("输入起始", "s", 0., 60.),
    "sine_freq": ("正弦频率", "Hz", .05, 5.),
    "chirp_end": ("扫频终频", "Hz", .3, 8.),
    "dwell": ("停滞时长", "s", 0., 3.),
    "radius": ("定圆半径", "m", 15., 150.),
    "right_mu": ("右侧附着系数", "", .1, 2.),
    "bump_height": ("凸起高度", "m", .001, .05),
    "bump_length": ("凸起长度", "m", .1, 5.),
    "bump_distance": ("凸起距离", "m", 2., 100.),
    "sweep_end": ("扫点末速", "km/h", 20., 180.),
    "brake_demand": ("制动需求比例", "", .05, 1.),
    "cg": ("质心高度", "m", .2, 1.),
    "tire_load": ("轮胎基准轮荷", "N", 0., math.inf),
    "manual.throttle": ("油门", "%", 0., 100.),
    "manual.brake": ("制动", "%", 0., 100.),
    "manual.clutch": ("离合", "%", 0., 100.),
    "manual.gear": ("挡位", "", -1., 20.),
}

COMMON_FIELDS = frozenset(("speed", "mu", "duration", "cg", "tire_load"))
STEERING_FIELDS = frozenset(("steer", "onset"))
BUMP_FIELDS = frozenset(("bump_height", "bump_length", "bump_distance"))
MANUAL_FIELDS = frozenset(("manual.throttle", "manual.brake", "manual.gear", "manual.clutch"))
MANEUVER_FIELDS = {
    "braking": COMMON_FIELDS,
    "split_braking": COMMON_FIELDS | {"right_mu"},
    "step_steer": COMMON_FIELDS | STEERING_FIELDS,
    "circle": COMMON_FIELDS | STEERING_FIELDS,
    "sine_steer": COMMON_FIELDS | STEERING_FIELDS | {"sine_freq"},
    "manual": COMMON_FIELDS | {"steer"} | MANUAL_FIELDS,
    "constant_radius": COMMON_FIELDS | {"radius"},
    "double_lane_change": COMMON_FIELDS,
    "ride_bump": COMMON_FIELDS | BUMP_FIELDS,
    "ride_braking": COMMON_FIELDS | BUMP_FIELDS | {"onset"},
    "cornering_braking": COMMON_FIELDS | {"radius", "onset"},
    "steady_cornering_braking": COMMON_FIELDS | {"radius", "brake_demand"},
    "step_steer_braking": COMMON_FIELDS | STEERING_FIELDS,
    "mu_jump_cornering_braking": COMMON_FIELDS | {"radius", "onset", "right_mu"},
    "quasi_steady_circle": COMMON_FIELDS | {"radius", "sweep_end"},
    "iso_rough_road": COMMON_FIELDS,
    "full_throttle_accel": COMMON_FIELDS,
    "coastdown": COMMON_FIELDS,
    "sine_with_dwell": COMMON_FIELDS | STEERING_FIELDS | {"sine_freq", "dwell"},
    "iso_3888_2": COMMON_FIELDS,
    "chirp_steer": COMMON_FIELDS | STEERING_FIELDS | {"sine_freq", "chirp_end"},
    "fishhook": COMMON_FIELDS | STEERING_FIELDS,
}
MANEUVER_HINTS = {
    "braking": "直线制动：起点即全制动，转向和输入起始不参与。",
    "split_braking": "对开附着制动：起点即全制动，右侧附着单独设定。",
    "step_steer": "阶跃转向：到输入起始时刻后施加目标转角。",
    "circle": "固定转角：到输入起始时刻后保持目标转角。",
    "sine_steer": "正弦转向：目标转角为振幅，频率由正弦频率参数设定。",
    "manual": "执行器输入：起点即施加输入，可在开始前配置执行器。",
    "constant_radius": "定圆试验：自动控制转向和车速，使用定圆半径。",
    "double_lane_change": "参考双移线：路径固定，自动控制转向和车速。",
    "ride_bump": "单侧凸起/轮跳：空挡自由滚动，不施加转向或制动。",
    "ride_braking": "单侧凸起/制动：到输入起始时刻后全制动。",
    "cornering_braking": "沿定圆入弯，到输入起始时刻锁定转角并全制动。",
    "steady_cornering_braking": "闭环维持车速与定圆至满足稳态判据后，锁角并施加分级制动（参考 ISO 7975 开环思路）。",
    "step_steer_braking": "直线滚动，到输入起始时刻同时施加转向和全制动。",
    "mu_jump_cornering_braking": "沿定圆入弯并锁角制动，制动后行驶10 m切换附着系数。",
    "quasi_steady_circle": "准稳态定圆扫点：沿定圆路径从初速线性缓增至扫点末速，拟合实算不足转向梯度。",
    "iso_rough_road": "标准等级随机路面：直行维持目标车速，测量 ISO 2631-1 加权平顺性与频谱。",
    "full_throttle_accel": "直线全油门，按发动机转速自动换挡。",
    "coastdown": "空挡直线滑行，用于测量滚阻与风阻造成的减速。",
    "sine_with_dwell": "空挡滑行，按设定频率转向，在第二个峰值保持后回正。",
    "iso_3888_2": "维持初速进入走廊，入段松油门并带挡通过。记录碰桩与最小净空。",
    "chirp_steer": "定挡维持目标车速，从起始频率线性扫至终频。",
    "fishhook": "空挡滑行，首次转向后根据侧倾角速度触发反打，保持 3 s 再回正。",
}


def active_fields(maneuver, *, finite_drivetrain=True):
    fields = MANEUVER_FIELDS[maneuver]
    if not finite_drivetrain:
        fields = fields - {"manual.gear", "manual.clutch"}
    return fields


class LabInputError(ValueError):
    def __init__(self, key, message):
        super().__init__(message)
        self.key = key


def validate_number(key, value, *, bounds=None):
    name, unit, low, high = FIELDS[key]
    if bounds is not None:
        low, high = bounds
    if not isinstance(value, (int, float)) or not math.isfinite(value):
        raise LabInputError(key, f"{name}须为有限数字，不能填写空值、无穷大或非数字。")
    if key == "tire_load" and value <= 0:
        raise LabInputError(key, "轮胎基准轮荷须大于0 N；留空采用车型值。")
    if not low <= value <= high:
        raise LabInputError(key, f"{name}须在 {low:.8g}～{high:.8g} {unit} 范围内。")
    if key == "manual.gear" and value != int(value):
        raise LabInputError(key, "挡位须填写整数：倒挡=-1，空挡=0，前进挡=1、2……")
    return value


def read_number(text, key, *, bounds=None, optional=False):
    text = text.strip()
    if not text:
        if optional:
            return None
        raise LabInputError(key, f"{FIELDS[key][0]}不能为空，请填写数字。")
    try:
        value = float(text)
    except ValueError as error:
        raise LabInputError(key, f"{FIELDS[key][0]}须填写数字，不能包含字母或其他字符。") from error
    return validate_number(key, value, bounds=bounds)
