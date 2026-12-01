"""标称轮荷下的峰值与刚度；相同特性供轮胎、静摩擦和电子预测使用。"""

from tire_pacejka52 import pacejka52_peak_limits, pacejka52_stiffness


def tire_grip_xy(normal_load, mu, config) -> tuple[float, float]:
    """返回纵/横向峰值附着力 (Dx, Dy) [N]；正圆模型两者相等，Pacejka 5.2 按非圆各向异性返回。"""
    if normal_load <= 0.0:
        return 0.0, 0.0
    if config.tire_model == "pacejka52":
        return pacejka52_peak_limits(normal_load, mu)
    ratio = normal_load / config.tire_reference_load
    g = mu * normal_load * ratio ** (config.tire_peak_load_exponent - 1)
    return g, g


def tire_grip(normal_load, mu, config):
    if normal_load == 0:
        return 0.0
    if config.tire_model == "pacejka52":
        dx, dy = pacejka52_peak_limits(normal_load, mu)
        return 0.5 * (dx + dy)
    ratio = normal_load / config.tire_reference_load
    return mu * normal_load * ratio ** (config.tire_peak_load_exponent - 1)


def tire_stiffness(normal_load, config, *, rear=False):
    if config.tire_model == "pacejka52":
        return pacejka52_stiffness(normal_load)
    ratio = normal_load / config.tire_reference_load
    lateral_stiffness = config.rear_lateral_stiffness if rear else config.lateral_stiffness
    return (config.longitudinal_stiffness * ratio ** config.longitudinal_load_exponent,
            lateral_stiffness * ratio ** config.lateral_load_exponent)


def tire_camber_stiffness(normal_load, config) -> float:
    """按轮荷缩放外倾刚度，离地时刚度为零。"""
    if normal_load == 0.0 or config.camber_stiffness == 0.0:
        return 0.0
    return config.camber_stiffness * (normal_load / config.tire_reference_load) ** config.camber_load_exponent
