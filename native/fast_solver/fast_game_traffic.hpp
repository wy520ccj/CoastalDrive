#pragma once

// 完整移植原版 Python/Bullet 交通系统到 C++20 游戏世界引擎：
//   1. 真实 NPC 车辆动力学（四轮摩擦圆轮胎力 + 临界阻尼转向齿条 + 动力/制动/坡度/风阻 + 真实刚体碰撞偏摆甩尾 + 护栏碰撞反弹）
//   2. 原版 TrafficRecovery（撞偏/失控 -> 制动停稳 -> 11 步扫掠路径安全检测 -> 低速纯追踪回正车道）
//   3. 原版 HighwayDriver（三类驾驶风格、IDM 跟驰、MOBIL 收益与礼让、变道预留防抢道、后车逼近让道、车道内横向微避让、弯道曲率前瞻降速、1s 提前打灯 + 五次多项式变道）
//   4. 原版闭环/海岛 Driver（纯追踪转向 + 弯道限速 + 跟车安全距）

#include "fast_game_engine.hpp"
#include "fast_game_road.hpp"
#include <algorithm>
#include <array>
#include <cmath>
#include <cstdint>
#include <limits>
#include <vector>

namespace fast_solver {
namespace traffic_sim {

inline constexpr double kPi = 3.14159265358979323846;
inline constexpr double kDegToRad = kPi / 180.0;
inline constexpr double kRadToDeg = 180.0 / kPi;
inline constexpr double kGravity = 9.81;
inline constexpr double kDecisionDt = 0.05; // 20 Hz 规划节拍（每 6 个 120 Hz 物理步）

inline double wrap_angle_deg(double a) {
    a = std::fmod(a + 180.0, 360.0);
    if (a < 0.0) a += 360.0;
    return a - 180.0;
}

inline std::uint64_t next_rng(std::uint64_t& state) {
    state += 0x9E3779B97F4A7C15ULL;
    std::uint64_t z = state;
    z = (z ^ (z >> 30)) * 0xBF58476D1CE4E5B9ULL;
    z = (z ^ (z >> 27)) * 0x94D049BB133111EBULL;
    return z ^ (z >> 31);
}

inline double rng_unit(std::uint64_t& state) {
    return static_cast<double>(next_rng(state) >> 11) * (1.0 / 9007199254740992.0);
}

inline double rng_uniform(std::uint64_t& state, double lo, double hi) {
    return lo + (hi - lo) * rng_unit(state);
}

// 速度敏感最大前轮转向角（对齐 src/driver_assist.py::steering_limit）
inline double steering_limit_deg(double speed, double wheelbase, double max_steer_deg, double lat_accel_limit = 7.5) {
    const double safe = std::atan(wheelbase * lat_accel_limit / (speed * speed + 16.0)) * kRadToDeg;
    return std::min(max_steer_deg, safe);
}

// 车体朝向在道路坐标系中的投影半宽/半长（对齐 src/traffic.py::extents）
inline void projected_extents(double rel_heading_deg, double half_w, double half_l, double& out_w, double& out_l) {
    const double r = rel_heading_deg * kDegToRad;
    const double s = std::fabs(std::sin(r));
    const double c = std::fabs(std::cos(r));
    out_w = half_w * c + half_l * s;
    out_l = half_l * c + half_w * s;
}

// 完整 IDM 跟驰加速度（对齐 src/highway_driver.py::acceleration）
inline double idm_acceleration(double speed, double desired, double gap, double lead_speed,
                               double headway = 1.6, double comfort = 2.0) {
    const double v = std::max(0.0, speed);
    const double v_des = std::max(desired, 0.1);
    const double free_term = std::pow(v / v_des, 4.0);
    double interact_term = 0.0;
    if (std::isfinite(gap)) {
        const double s_star = 3.0 + std::max(
            0.0, v * headway + v * (v - lead_speed) / (2.0 * std::sqrt(2.0 * comfort)));
        const double g = std::max(gap, 0.1);
        interact_term = (s_star / g) * (s_star / g);
    }
    return std::clamp(2.0 * (1.0 - free_term - interact_term), -8.0, 2.0);
}

struct NpcControl {
    double steering = 0.0; // -1..+1
    double throttle = 0.0; // 0..1
    double brake = 0.0;    // 0..1
};

struct Obb2D {
    double cx, cy;
    double ax[2], ay[2]; // right, forward unit vectors in XY
    double hx, hy;       // half width, half length
};

// 2D 分离轴碰撞检测：返回穿透法线 (nx, ny)（将 A 推离 B）和穿透深度
inline bool obb_overlap_2d(const Obb2D& a, const Obb2D& b, double& nx, double& ny, double& depth) {
    const double dx = a.cx - b.cx;
    const double dy = a.cy - b.cy;
    const double axes[4][2] = {
        {a.ax[0], a.ax[1]},
        {a.ay[0], a.ay[1]},
        {b.ax[0], b.ax[1]},
        {b.ay[0], b.ay[1]},
    };
    double min_overlap = std::numeric_limits<double>::infinity();
    double best_nx = 0.0, best_ny = 0.0;
    for (int i = 0; i < 4; ++i) {
        const double ux = axes[i][0], uy = axes[i][1];
        const double ra = a.hx * std::fabs(a.ax[0] * ux + a.ax[1] * uy) +
                          a.hy * std::fabs(a.ay[0] * ux + a.ay[1] * uy);
        const double rb = b.hx * std::fabs(b.ax[0] * ux + b.ax[1] * uy) +
                          b.hy * std::fabs(b.ay[0] * ux + b.ay[1] * uy);
        const double dist = dx * ux + dy * uy;
        const double overlap = (ra + rb) - std::fabs(dist);
        if (overlap <= 0.0) return false;
        if (overlap < min_overlap) {
            min_overlap = overlap;
            const double sign = dist >= 0.0 ? 1.0 : -1.0;
            best_nx = ux * sign;
            best_ny = uy * sign;
        }
    }
    nx = best_nx;
    ny = best_ny;
    depth = min_overlap;
    return true;
}

// 车辆在道路局部坐标系下的感知状态（对应 Python road.lane_frame(car)）
struct SensedCar {
    bool active = true;
    // 世界坐标与速度
    double wx = 0.0, wy = 0.0, wz = 0.0;
    double wvx = 0.0, wvy = 0.0;
    double wheadding = 0.0;
    // 道路局部坐标（x = lateral, y = s）与局部速度（vx = 横向, vy = 沿道）
    double lx = 0.0, ly = 0.0;
    double lvx = 0.0, lvy = 0.0;
    double lheading = 0.0; // 相对道路切向偏航角 (deg)
    double speed = 0.0;    // 沿车头有符号车速
    double accel = 0.0;    // 纵向加速度
    double yaw_rate = 0.0; // rad/s
    double steering = 0.0; // 当前前轮转角 (deg)
    double pitch = 0.0;
    double roll = 0.0;
    double half_w = 0.95;
    double half_l = 2.15;
    double road_half_w = 0.95;
    double road_half_l = 2.15;
};

struct LaneReservation {
    int owner = -1;
    int target_lane = 0;
    double s = 0.0;
    double speed = 0.0;
};

// 真实 NPC 车辆参数（取自 CAR 标准乘用车物理参数）
struct NpcVehicleSpec {
    double mass = 1420.0;
    double izz = 2450.0;
    double wheelbase = 2.68;
    double lf = 1.24;
    double lr = 1.44;
    double half_width = 0.95;
    double half_length = 2.15;
    double max_steer_deg = 32.0;
    double steering_response = 18.0; // 临界阻尼转向角频率 (rad/s)
    double max_drive_force = 5800.0;
    double max_brake_force = 12800.0;
    double aero_factor = 0.36;
    double rolling_coeff = 0.015;
    double cf = 72000.0; // 前轴侧偏刚度 (N/rad)
    double cr = 78000.0; // 后轴侧偏刚度 (N/rad)
};

// 原版 TrafficRecovery 状态机（逐行对齐 src/traffic_recovery.py）
struct TrafficRecoveryState {
    enum class Phase : int { None = 0, Braking = 1, Blocked = 2, Waiting = 3, Returning = 4 };
    Phase phase = Phase::None;
    int lane = 0;
    double settled = 0.0;
    double clear = 0.0;
    double aligned = 0.0;

    void reset() {
        phase = Phase::None;
        settled = clear = aligned = 0.0;
    }

    bool active() const { return phase != Phase::None; }

    static bool path_clear(const SensedCar& car, const std::vector<SensedCar>& others,
                           double steering_cmd, double desired_speed, const NpcVehicleSpec& spec,
                           double rail_half_width) {
        double x = car.lx;
        double y = car.ly;
        double heading = car.lheading * kDegToRad;
        double speed = std::max(0.0, car.speed);
        const double rail_lim = std::max(4.5, rail_half_width - 0.23);
        for (int step = 0; step < 11; ++step) {
            const double t = step * 0.25;
            double w = 0.0, l = 0.0;
            projected_extents(heading * kRadToDeg, car.half_w, car.half_l, w, l);
            if (std::fabs(x) + w > rail_lim) return false;
            for (const auto& other : others) {
                if (!other.active) continue;
                const double ox = other.lx + other.lvx * t;
                const double oy = other.ly + other.lvy * t;
                if (std::fabs(ox - x) < w + other.road_half_w + 0.35 &&
                    std::fabs(oy - y) < l + other.road_half_l + 1.0) {
                    return false;
                }
            }
            speed += std::clamp(desired_speed - speed, -0.5, 0.25);
            const double rack = (step == 0)
                ? car.steering
                : steering_cmd * steering_limit_deg(speed, spec.wheelbase, spec.max_steer_deg);
            heading -= (speed / spec.wheelbase) * std::tan(rack * kDegToRad) * 0.25;
            x -= std::sin(heading) * speed * 0.25;
            y += std::cos(heading) * speed * 0.25;
        }
        return true;
    }

    bool update(const SensedCar& car, const std::vector<SensedCar>& others,
                const std::vector<double>& lanes, int cur_lane, bool has_target_lat, double target_lat,
                const NpcVehicleSpec& spec, double rail_half_width, NpcControl& out_ctrl) {
        const double target = has_target_lat ? target_lat : lanes[std::clamp(cur_lane, 0, static_cast<int>(lanes.size()) - 1)];
        const bool disturbed = std::fabs(car.lheading) > 45.0 ||
                               std::fabs(car.lx - target) > 2.8 ||
                               std::fabs(car.roll) > 35.0;
        if (phase == Phase::None) {
            if (!disturbed) return false;
            phase = Phase::Braking;
            settled = clear = aligned = 0.0;
            int best_lane = 0;
            double best_d = std::numeric_limits<double>::infinity();
            for (int i = 0; i < static_cast<int>(lanes.size()); ++i) {
                const double d = std::fabs(car.lx - lanes[i]);
                if (d < best_d) { best_d = d; best_lane = i; }
            }
            lane = best_lane;
        }

        const double speed = std::hypot(car.lvx, car.lvy);
        const bool upright = std::fabs(car.roll) < 20.0 && std::fabs(car.pitch) < 20.0 && std::fabs(car.lheading) < 105.0;
        if (!upright) {
            phase = Phase::Blocked;
            settled = clear = aligned = 0.0;
            out_ctrl = {0.0, 0.0, 1.0};
            return true;
        }
        if (phase == Phase::Braking || phase == Phase::Blocked) {
            settled = (speed < 0.7) ? (settled + kDecisionDt) : 0.0;
            if (settled < 0.6) {
                out_ctrl = {0.0, 0.0, 1.0};
                return true;
            }
            phase = Phase::Waiting;
        }

        const double lat_err = lanes[lane] - car.lx;
        const double lookahead = 5.0 + speed * 0.65;
        const double err = std::atan2(-lat_err, lookahead) - car.lheading * kDegToRad;
        const double angle = std::atan2(2.0 * spec.wheelbase * std::sin(err), std::hypot(lat_err, lookahead)) * kRadToDeg;
        const double slim = std::max(1.0, steering_limit_deg(car.speed, spec.wheelbase, spec.max_steer_deg));
        const double steering = std::clamp(-angle / slim, -1.0, 1.0);
        const double desired_speed = std::fabs(car.lheading) > 35.0 ? 2.0 : 3.0;

        if (!path_clear(car, others, steering, desired_speed, spec, rail_half_width)) {
            phase = Phase::Waiting;
            clear = aligned = 0.0;
            out_ctrl = {steering, 0.0, 1.0};
            return true;
        }

        clear += kDecisionDt;
        if (clear < 0.8) {
            out_ctrl = {steering, 0.0, 1.0};
            return true;
        }

        phase = Phase::Returning;
        const bool is_aligned = std::fabs(lat_err) < 0.45 && std::fabs(car.lheading) < 6.0 && std::fabs(car.roll) < 10.0;
        aligned = is_aligned ? (aligned + kDecisionDt) : 0.0;
        if (aligned >= 0.8) {
            phase = Phase::None;
            return false;
        }
        const double spd_err = desired_speed - car.speed;
        const double brake = spd_err < -0.3 ? std::min(1.0, -spd_err * 0.4) : 0.0;
        const double throttle = (brake <= 0.0) ? std::clamp(0.18 + spd_err * 0.2, 0.0, 0.4) : 0.0;
        out_ctrl = {steering, throttle, brake};
        return true;
    }
};

// 单个 NPC 车辆实体（物理状态 + 完整 HighwayDriver/Driver 状态 + TrafficRecovery）
struct NpcAgent {
    // --- 物理刚体状态 ---
    bool active = false;
    int generation = 0;
    double x = 0.0, y = 0.0, z = 0.0;
    double vx = 0.0, vy = 0.0;
    double heading = 0.0;      // deg (Panda3D 航向：+Y 为 0°，左转为正)
    double pitch = 0.0;        // deg (道路坡度)
    double roll = 0.0;         // deg (真实侧向加速度侧倾)
    double yaw_rate = 0.0;     // rad/s
    double steer_angle = 0.0;  // deg (实际前轮转角)
    double steer_vel = 0.0;    // deg/s (临界阻尼二阶齿条速度)
    double speed = 0.0;        // 沿车头有符号速度 (m/s)
    double accel = 0.0;        // 沿车头纵向加速度 (m/s^2)
    double last_ay = 0.0;      // 沿车右横向加速度 (m/s^2)
    double last_sideslip = 0.0;// 车体质心侧偏角 (rad)
    bool on_asphalt = true;
    double road_s = 0.0;
    double road_lat = 0.0;
    double road_heading = 0.0; // 缓存当前所在路面切向航向，避免 sense_npc 重复 project()
    double road_grade = 0.0;   // 当前路面坡度 (deg)
    bool is_racer = false;     // true=外部 AI 策略控制的同世界参赛车（不走 HighwayDriver 且不回收）
    int collisions = 0;        // 累计真实刚体碰撞次数（含护栏/玩家/宿敌/车流）
    int last_collision_tick = -120;
    double hazard_timer = 0.0; // 被撞后的短暂双闪计时
    double adv_brake_timer = 0.0; // 对抗场景突发急刹计时
    double adv_stall_timer = 0.0; // 对抗场景故障占道计时
    double adv_cooldown = 0.0; // 同一 NPC 再次触发对抗事件冷却
    double cached_curve_limit = 50.0; // 20 Hz 刷新的弯道曲率前瞻限速

    // --- 驾驶 AI 状态（原版 HighwayDriver / Driver） ---
    bool is_highway_driver = true;
    std::uint64_t rng = 1;
    int style = 1; // 0=relaxed, 1=regular, 2=brisk
    int lane = 0;
    int target_lane = 0;
    enum class Phase : int { Cruise = 0, Signal = 1, Changing = 2, Recovering = 3 };
    Phase phase = Phase::Cruise;
    int signal = 0; // -1=左转灯, 0=关, +1=右转灯

    double preferred_speed = 26.0;
    double cruise = 26.0;
    double target_speed = 26.0;
    double headway = 1.7;
    double politeness = 0.35;
    double reaction_time = 0.45;
    double gain_threshold = 0.25;
    double speed_clock = 8.0;
    double decision_clock = 3.0;
    double cooldown = 0.0;
    double waiting = 0.0;
    double clear_time = 0.0;
    double threat_time = 0.0;
    double rear_time = 0.0;
    bool rear_pressure = false;
    double avoid_offset = 0.0;
    double hazard_brake = 0.0;
    double elapsed = 0.0;
    double start_s = 0.0;
    double change_length = 60.0;
    double pedal = 0.0;
    int lane_changes = 0;

    bool recovering = false;
    bool has_target_lateral = false;
    double target_lateral = 0.0;
    bool has_preview_lateral = false;
    double preview_lateral = 0.0;

    TrafficRecoveryState recovery;
    bool has_recovery_action = false;
    NpcControl recovery_action;
    NpcControl last_control;

    void init_driver(int init_lane, std::uint64_t seed_val, bool highway_mode, double closed_speed = 15.0) {
        is_highway_driver = highway_mode;
        rng = seed_val * 6364136223846793005ULL + 1442695040888963407ULL;
        lane = target_lane = init_lane;
        phase = Phase::Cruise;
        signal = 0;
        recovering = false;
        has_target_lateral = has_preview_lateral = false;
        recovery.reset();
        has_recovery_action = false;
        last_control = {};
        hazard_timer = 0.0;
        pedal = 0.0;
        avoid_offset = 0.0;
        hazard_brake = 0.0;
        waiting = clear_time = threat_time = rear_time = 0.0;
        rear_pressure = false;
        cooldown = 0.0;
        lane_changes = 0;

        if (highway_mode) {
            // 三类驾驶性格（权重 2:5:3，逐项对齐 src/highway_driver.py）
            const double u = rng_unit(rng);
            if (u < 0.2) {
                style = 0; // relaxed
                preferred_speed = rng_uniform(rng, 19.0, 24.0);
                headway = 2.1 + rng_uniform(rng, -0.1, 0.2);
            } else if (u < 0.7) {
                style = 1; // regular
                preferred_speed = rng_uniform(rng, 24.0, 30.0);
                headway = 1.7 + rng_uniform(rng, -0.1, 0.2);
            } else {
                style = 2; // brisk
                preferred_speed = rng_uniform(rng, 29.0, 35.0);
                headway = 1.4 + rng_uniform(rng, -0.1, 0.2);
            }
            cruise = target_speed = preferred_speed;
            politeness = rng_uniform(rng, 0.2, 0.5);
            reaction_time = rng_uniform(rng, 0.3, 0.6);
            gain_threshold = rng_uniform(rng, 0.15, 0.35);
            speed_clock = rng_uniform(rng, 5.0, 12.0);
            decision_clock = rng_uniform(rng, 2.0, 6.0);
        } else {
            style = 1;
            preferred_speed = cruise = target_speed = closed_speed;
            headway = 1.6;
            politeness = 0.35;
            reaction_time = 0.4;
            gain_threshold = 0.25;
            speed_clock = 10.0;
            decision_clock = 3.0;
        }
    }

    void cancel_lane_change() {
        phase = Phase::Cruise;
        signal = 0;
        target_lane = lane;
        has_target_lateral = false;
        has_preview_lateral = false;
        cooldown = rng_uniform(rng, 5.0, 9.0);
        decision_clock = rng_uniform(rng, 0.6, 1.2);
        clear_time = waiting = 0.0;
    }

    double change_lateral_at(const std::vector<double>& lanes, double dist) const {
        const double t = std::clamp((dist - start_s) / std::max(1.0, change_length), 0.0, 1.0);
        const double smooth = t * t * t * (10.0 - 15.0 * t + 6.0 * t * t);
        return lanes[lane] + (lanes[target_lane] - lanes[lane]) * smooth;
    }

    void place_on_road(const GameRoad& road, double s, double lat, double init_speed) {
        const auto sample = road.sample_at(s, lat);
        x = sample.x;
        y = sample.y;
        z = sample.z;
        heading = sample.heading;
        pitch = sample.grade;
        roll = 0.0;
        const double hr = heading * kDegToRad;
        vx = -std::sin(hr) * init_speed;
        vy = std::cos(hr) * init_speed;
        speed = init_speed;
        accel = 0.0;
        last_ay = 0.0;
        last_sideslip = 0.0;
        on_asphalt = sample.on_asphalt;
        yaw_rate = 0.0;
        steer_angle = 0.0;
        steer_vel = 0.0;
        road_s = s;
        road_lat = lat;
        road_heading = sample.heading;
        road_grade = sample.grade;
        cached_curve_limit = cruise;
        hazard_timer = 0.0;
        pedal = std::clamp(init_speed / 55.0, 0.05, 0.55);
    }

    // 120 Hz 真实 NPC 车辆动力学单步积分（仅接受 Control，不再轨道硬改位置）
    void step_physics(const GameRoad& road, const NpcControl& ctrl, const NpcVehicleSpec& spec,
                      double asphalt_mu, double grass_mu, double dt, int cur_tick = 0,
                      double lat_accel_limit = 7.5) {
        const double hr = heading * kDegToRad;
        const double fx = -std::sin(hr), fy = std::cos(hr);
        const double rx = std::cos(hr), ry = std::sin(hr);

        // 车身局部速度：v_long 沿车头，v_lat 沿车右
        const double v_long = vx * fx + vy * fy;
        const double v_lat = vx * rx + vy * ry;

        // 1) 临界阻尼二阶转向齿条（与原 Driver 2/ω 迟滞模型一致！）
        const double slim = steering_limit_deg(std::fabs(v_long), spec.wheelbase, spec.max_steer_deg, lat_accel_limit);
        const double target_steer = std::clamp(ctrl.steering, -1.0, 1.0) * slim;
        const double wn = spec.steering_response;
        const double steer_acc = wn * wn * (target_steer - steer_angle) - 2.0 * wn * steer_vel;
        steer_vel += steer_acc * dt;
        steer_angle = std::clamp(steer_angle + steer_vel * dt, -spec.max_steer_deg, spec.max_steer_deg);

        // 复用品上一拍路面投影结果判断路面附着与坡度（减少重复投影开销，积分后统一做一次精确投影）
        const bool cur_on_asphalt = on_asphalt;
        const double mu = cur_on_asphalt ? (asphalt_mu > 0.0 ? asphalt_mu : 1.0)
                                         : (grass_mu > 0.0 ? grass_mu : 0.65);

        // 2) 前后轴垂向载荷
        const double grade_rad = pitch * kDegToRad;
        const double fz_total = spec.mass * kGravity * std::cos(grade_rad);
        const double fz_front = fz_total * (spec.lr / spec.wheelbase);
        const double fz_rear = fz_total * (spec.lf / spec.wheelbase);

        // 3) 车头方向需求驱动/制动力（带真实低速阻尼防倒滑）
        const double throttle = ctrl.brake > 0.02 ? 0.0 : std::clamp(ctrl.throttle, 0.0, 1.0);
        const double brake = std::clamp(ctrl.brake, 0.0, 1.0);
        const double power_taper = 1.0 / (1.0 + std::max(0.0, v_long) * 0.032);
        const double f_drive = throttle * spec.max_drive_force * power_taper;

        double f_brake = 0.0;
        if (brake > 0.0) {
            if (std::fabs(v_long) > 0.25) {
                f_brake = -std::copysign(brake * spec.max_brake_force, v_long);
            } else {
                // 驻车/低速停稳阻尼，防止斜坡蠕动
                f_brake = -v_long * spec.mass / std::max(dt, 0.02) * brake;
            }
        }
        const double f_roll = std::fabs(v_long) > 0.08
            ? -std::copysign(spec.rolling_coeff * (cur_on_asphalt ? 1.0 : 2.8) * fz_total, v_long)
            : 0.0;
        const double f_aero = -spec.aero_factor * v_long * std::fabs(v_long);
        const double f_grade = -spec.mass * kGravity * std::sin(grade_rad);

        double fx_front = 0.62 * f_brake + 0.30 * f_drive;
        double fx_rear = 0.38 * f_brake + 0.70 * f_drive;

        // 4) 前后轴非线性饱和轮胎侧偏力（低速运动学平滑混合，高速真实侧滑与甩尾）
        // 注意 Panda3D 航向：左转为正 (yaw_rate > 0 使车头朝 -X/左偏)，
        // 右转为负 (delta > 0 对应向右转 -> 前轮指向 +right -> 产生负 yaw_rate)
        const double delta = steer_angle * kDegToRad; // >0 右转
        const double v_eff = std::max(std::fabs(v_long), 1.8);
        // 前轮轮心横向速度（向车右为正）：v_lat - lf * yaw_rate（因 yaw_rate > 0 左转使车头向 -right 摆）
        const double vy_front = v_lat - spec.lf * yaw_rate;
        const double vy_rear = v_lat + spec.lr * yaw_rate;
        const double alpha_f = std::atan2(vy_front, v_eff) - delta;
        const double alpha_r = std::atan2(vy_rear, v_eff);

        const double fy_max_f = mu * fz_front * 1.02;
        const double fy_max_r = mu * fz_rear * 1.02;
        double fy_front = -fy_max_f * std::tanh((spec.cf * alpha_f) / std::max(1.0, fy_max_f));
        double fy_rear = -fy_max_r * std::tanh((spec.cr * alpha_r) / std::max(1.0, fy_max_r));

        // 摩擦圆联合滑移截断：急刹或被撞横滑时真实丧失部分侧向抓地力
        auto clamp_circle = [](double& fl, double& ft, double fmax) {
            const double mag = std::hypot(fl, ft);
            if (mag > fmax && mag > 1e-6) {
                const double s = fmax / mag;
                fl *= s;
                ft *= s;
            }
        };
        clamp_circle(fx_front, fy_front, fy_max_f);
        clamp_circle(fx_rear, fy_rear, fy_max_r);

        // 低速防抖阻尼（< 1.5 m/s 避免隐式侧偏刚度发散）
        if (std::fabs(v_long) < 1.5) {
            const double damp = 1.0 - std::fabs(v_long) / 1.5;
            fy_front = fy_front * (1.0 - damp) - vy_front * spec.mass * 3.5 * damp;
            fy_rear = fy_rear * (1.0 - damp) - vy_rear * spec.mass * 3.5 * damp;
        }

        // 5) 合力与偏摆力矩（+right 方向的前轮侧向力产生负/右转偏摆力矩）
        const double f_long_total = fx_front + fx_rear + f_roll + f_aero + f_grade;
        const double f_lat_total = fy_front + fy_rear;
        const double mz = -spec.lf * fy_front + spec.lr * fy_rear - yaw_rate * 420.0;

        const double ax_body = f_long_total / spec.mass;
        const double ay_body = f_lat_total / spec.mass;
        const double yaw_acc = mz / spec.izz;

        // 积分局部速度 -> 写回世界速度
        double new_v_long = v_long + ax_body * dt;
        double new_v_lat = v_lat + ay_body * dt;
        if (brake > 0.5 && std::fabs(v_long) < 0.35 && std::fabs(new_v_long) < 0.35) {
            new_v_long = 0.0;
        }
        // 横向静摩擦防蠕动
        if (std::hypot(new_v_long, new_v_lat) < 0.12 && throttle <= 0.01) {
            new_v_long = 0.0;
            new_v_lat = 0.0;
            yaw_rate *= 0.8;
        } else {
            yaw_rate = std::clamp(yaw_rate + yaw_acc * dt, -4.5, 4.5);
        }

        // 仅由正向/倒向运动引起车头更新
        heading = wrap_angle_deg(heading + yaw_rate * dt * kRadToDeg);
        const double nhr = heading * kDegToRad;
        const double nfx = -std::sin(nhr), nfy = std::cos(nhr);
        const double nrx = std::cos(nhr), nry = std::sin(nhr);
        vx = new_v_long * nfx + new_v_lat * nrx;
        vy = new_v_long * nfy + new_v_lat * nry;
        x += vx * dt;
        y += vy * dt;

        // 贴合 3D 路面高程、坡度与自然侧倾角（使用上拍 road_s 与 z 热启动 3D 投影，立体立交零串层）
        const auto post = road.project_near(x, y, road_s + std::max(0.0, new_v_long) * dt, z, true);
        z = post.z;
        const double rel_rad = wrap_angle_deg(heading - post.heading) * kDegToRad;
        pitch = post.grade * std::cos(rel_rad);
        const double target_roll = std::clamp(-post.bank_deg * std::cos(rel_rad) - ay_body * 0.55, -18.0, 18.0);
        roll += (target_roll - roll) * std::min(1.0, 10.0 * dt);
        speed = new_v_long;
        accel = ax_body;
        last_ay = ay_body;
        last_sideslip = std::atan2(new_v_lat, std::max(std::fabs(new_v_long), 2.0));
        on_asphalt = post.on_asphalt;
        road_s = post.s;
        road_lat = post.lateral;
        road_heading = post.heading;
        road_grade = post.grade;

        // 6) NPC 与左右护栏的真实 4 角点刚体碰撞与反弹（撞偏的 NPC 不会穿出护栏！）
        resolve_npc_guardrails(road, spec, post, cur_tick);
    }

    void resolve_npc_guardrails(const GameRoad& road, const NpcVehicleSpec& spec, const GameRoadSample& cs, int cur_tick = 0) {
        const double rail_limit = road.rail_half_width();
        const double hr = heading * kDegToRad;
        const double fx = -std::sin(hr), fy = std::cos(hr);
        const double rx = std::cos(hr), ry = std::sin(hr);
        double worst_pen = 0.0;
        double best_nx = 0.0, best_ny = 0.0;
        double best_px = x, best_py = y;
        for (int sx : {-1, 1}) {
            for (int sy : {-1, 1}) {
                const double ox = sx * spec.half_width * rx + sy * spec.half_length * fx;
                const double oy = sx * spec.half_width * ry + sy * spec.half_length * fy;
                const double lat = cs.lateral + ox * cs.right[0] + oy * cs.right[1];
                const double over = std::fabs(lat) - rail_limit;
                if (over > worst_pen) {
                    worst_pen = over;
                    const double sign = lat >= 0.0 ? -1.0 : 1.0;
                    best_nx = sign * cs.right[0];
                    best_ny = sign * cs.right[1];
                    best_px = x + ox;
                    best_py = y + oy;
                }
            }
        }
        if (worst_pen > 0.0) {
            x += best_nx * (worst_pen + 0.01);
            y += best_ny * (worst_pen + 0.01);
            const double arm_x = best_px - x;
            const double arm_y = best_py - y;
            // 2D 刚体接触点速度（yaw_rate > 0 逆时针）
            const double vpx = vx - yaw_rate * arm_y;
            const double vpy = vy + yaw_rate * arm_x;
            const double vn = vpx * best_nx + vpy * best_ny;
            if (vn < 0.0) {
                const double r_cross_n = arm_x * best_ny - arm_y * best_nx;
                const double inv_eff = 1.0 / spec.mass + (r_cross_n * r_cross_n) / spec.izz;
                const double jn = -(1.0 + 0.25) * vn / std::max(1e-9, inv_eff);
                vx += (jn / spec.mass) * best_nx;
                vy += (jn / spec.mass) * best_ny;
                yaw_rate = std::clamp(yaw_rate + (r_cross_n * jn) / spec.izz, -4.5, 4.5);
                // 护栏切向刮擦阻尼
                vx *= 0.94;
                vy *= 0.94;
                if (-vn > 1.5) hazard_timer = std::max(hazard_timer, 3.0);
                if (is_racer && -vn >= 1.0 && (cur_tick - last_collision_tick) >= 30) {
                    ++collisions;
                    last_collision_tick = cur_tick;
                }
            }
            const auto updated = road.project_near(x, y, cs.s, z, true);
            on_asphalt = updated.on_asphalt;
            road_s = updated.s;
            road_lat = updated.lateral;
            road_heading = updated.heading;
            road_grade = updated.grade;
            z = updated.z;
        }
    }

    void apply_impulse_2d(double px, double py, double jx, double jy, const NpcVehicleSpec& spec) {
        vx += jx / spec.mass;
        vy += jy / spec.mass;
        const double arm_x = px - x;
        const double arm_y = py - y;
        const double torque_z = arm_x * jy - arm_y * jx;
        yaw_rate = std::clamp(yaw_rate + torque_z / spec.izz, -5.0, 5.0);
        const double hr = heading * kDegToRad;
        speed = vx * (-std::sin(hr)) + vy * std::cos(hr);
    }

    double effective_inv_mass_2d(double px, double py, double nx, double ny, const NpcVehicleSpec& spec) const {
        const double arm_x = px - x;
        const double arm_y = py - y;
        const double r_cross_n = arm_x * ny - arm_y * nx;
        return 1.0 / spec.mass + (r_cross_n * r_cross_n) / spec.izz;
    }
};

// 交通系统管理器：封装完整 20 Hz 决策（HighwayDriver/TrafficRecovery）+ 120 Hz 物理 + 碰撞 + 安全回收
class TrafficSystem {
public:
    void setup_lanes(const GameRoad& road) {
        lanes_.clear();
        if (road.asphalt_half_width() >= 5.5) {
            // 恢复原版 highway_map.py 三车道中心 (-4.5, 0.0, +4.5)
            lanes_ = {-4.5, 0.0, 4.5};
        } else {
            lanes_ = {-2.15, 2.15};
        }
    }

    static bool vertical_overlaps(double z_a, double z_b, double max_gap = 2.6) {
        return std::abs(z_a - z_b) <= max_gap;
    }

    bool is_recovery_clear(double x, double y, double z, double heading_deg, double half_w, double half_l) const {
        const double h = heading_deg * kDegToRad;
        const double ch = std::cos(h), sh = std::sin(h);
        const Obb2D target{x, y, {ch, sh}, {-sh, ch},
                          (half_w > 0. ? half_w : spec_.half_width) + 0.6,
                          (half_l > 0. ? half_l : spec_.half_length) + 2.5};
        for (const auto& agent : agents_) {
            if (!agent.active) continue;
            if (!vertical_overlaps(z, agent.z)) continue;
            const double npc_h = agent.heading * kDegToRad;
            const double npc_ch = std::cos(npc_h), npc_sh = std::sin(npc_h);
            const Obb2D npc{agent.x, agent.y, {npc_ch, npc_sh}, {-npc_sh, npc_ch},
                            spec_.half_width, spec_.half_length};
            double nx, ny, depth;
            if (obb_overlap_2d(target, npc, nx, ny, depth)) return false;
        }
        for (const auto& racer : racers_) {
            if (!racer.active) continue;
            if (!vertical_overlaps(z, racer.z)) continue;
            const double rh = racer.heading * kDegToRad;
            const double rch = std::cos(rh), rsh = std::sin(rh);
            const Obb2D robb{racer.x, racer.y, {rch, rsh}, {-rsh, rch},
                             racer_spec_.half_width, racer_spec_.half_length};
            double nx, ny, depth;
            if (obb_overlap_2d(target, robb, nx, ny, depth)) return false;
        }
        return true;
    }

    void reset(const GameRoad& road, int count, int seed, double span_in, double player_s) {
        setup_lanes(road);
        agents_.clear();
        racers_.clear();
        decision_tick_ = 0;
        const int n = std::clamp(count, 0, kMaxGameTraffic);
        if (n <= 0) return;

        const bool is_closed = road.kind() == GameRoadKind::PolylineClosed;
        const bool highway_mode = lanes_.size() >= 3;
        const double span = span_in > 60.0 ? span_in : 540.0;
        const int n_lanes = static_cast<int>(lanes_.size());
        std::uint64_t spawn_rng = static_cast<std::uint64_t>(seed) * 6364136223846793005ULL + 1442695040888963407ULL;

        agents_.resize(n);
        for (int i = 0; i < n; ++i) {
            auto& a = agents_[i];
            a.active = true;
            a.generation = 0;
            const int lane = i % n_lanes;
            const std::uint64_t drv_seed = static_cast<std::uint64_t>(seed) * 1009ULL + static_cast<std::uint64_t>(i) * 9176ULL + 41ULL;
            const double closed_spd = rng_uniform(spawn_rng, 12.0, 17.0);
            a.init_driver(lane, drv_seed, highway_mode, closed_spd);

            double s_init = 0.0;
            if (is_closed && road.total_length() > 100.0) {
                if (highway_mode && road.total_length() > 1800.0) {
                    // 大型三车道都会闭合环线（如 5.9 km 繁华都会立交）：将车流集中排布在玩家前方视野窗内，避免每半公里才见一辆车
                    const double metro_span = std::min(road.total_length() * 0.45, std::max(span, 620.0));
                    s_init = std::fmod(player_s + 55.0 + static_cast<double>(i) * metro_span / static_cast<double>(n), road.total_length());
                } else {
                    const double step_s = road.total_length() / static_cast<double>(n + 1);
                    s_init = std::fmod(player_s + 45.0 + i * step_s, road.total_length());
                }
            } else {
                // 对齐原版 simulation.py：高速开局所有 NPC 严格分布在玩家前方（起点 +90 m 起），避免刷在玩家后方追尾静止发车的玩家
                s_init = player_s + 90.0 + static_cast<double>(i) * span / static_cast<double>(n);
            }
            a.place_on_road(road, s_init, lanes_[lane], a.cruise);
        }
    }

    double forward_delta(const GameRoad& road, double s_other, double s_self) const {
        if (road.kind() == GameRoadKind::PolylineClosed && road.total_length() > 1.0) {
            const double len = road.total_length();
            double d = std::fmod(s_other - s_self + 0.5 * len, len);
            if (d < 0.0) d += len;
            return d - 0.5 * len;
        }
        return s_other - s_self;
    }

    SensedCar sense_player(const GameRoad& road, const GameRoadSample& pr,
                           const Vec3& pref, const Vec3& pvel, double p_heading,
                           double p_pitch, double p_roll, double p_speed, double p_accel,
                           double p_yaw_rate, double p_steer, double p_hw, double p_hl) const {
        SensedCar sc{};
        sc.active = true;
        sc.wx = pref[0]; sc.wy = pref[1]; sc.wz = pref[2];
        sc.wvx = pvel[0]; sc.wvy = pvel[1];
        sc.wheadding = p_heading;
        sc.lx = pr.lateral;
        sc.ly = pr.s;
        const double rhr = pr.heading * kDegToRad;
        sc.lvx = pvel[0] * std::cos(rhr) + pvel[1] * std::sin(rhr);
        sc.lvy = -pvel[0] * std::sin(rhr) + pvel[1] * std::cos(rhr);
        sc.lheading = wrap_angle_deg(p_heading - pr.heading);
        sc.speed = p_speed;
        sc.accel = p_accel;
        sc.yaw_rate = p_yaw_rate;
        sc.steering = p_steer;
        sc.pitch = p_pitch;
        sc.roll = p_roll;
        sc.half_w = p_hw > 0.0 ? p_hw : spec_.half_width;
        sc.half_l = p_hl > 0.0 ? p_hl : spec_.half_length;
        projected_extents(sc.lheading, sc.half_w, sc.half_l, sc.road_half_w, sc.road_half_l);
        return sc;
    }

    SensedCar sense_npc(const NpcAgent& a) const {
        SensedCar sc{};
        sc.active = a.active;
        sc.wx = a.x; sc.wy = a.y; sc.wz = a.z;
        sc.wvx = a.vx; sc.wvy = a.vy;
        sc.wheadding = a.heading;
        sc.lx = a.road_lat;
        sc.ly = a.road_s;
        const double rhr = a.road_heading * kDegToRad;
        sc.lvx = a.vx * std::cos(rhr) + a.vy * std::sin(rhr);
        sc.lvy = -a.vx * std::sin(rhr) + a.vy * std::cos(rhr);
        sc.lheading = wrap_angle_deg(a.heading - a.road_heading);
        sc.speed = a.speed;
        sc.accel = a.accel;
        sc.yaw_rate = a.yaw_rate;
        sc.steering = a.steer_angle;
        sc.pitch = a.pitch;
        sc.roll = a.roll;
        sc.half_w = spec_.half_width;
        sc.half_l = spec_.half_length;
        projected_extents(sc.lheading, sc.half_w, sc.half_l, sc.road_half_w, sc.road_half_l);
        return sc;
    }

    // 查找指定车道上的最近前车与最近后车（对齐 HighwayDriver::neighbors）
    void find_lane_neighbors(const GameRoad& road, const SensedCar& self,
                             const std::vector<SensedCar>& others, int lane_idx,
                             double& out_front_gap, const SensedCar*& out_leader,
                             double& out_rear_gap, const SensedCar*& out_follower) const {
        out_front_gap = std::numeric_limits<double>::infinity();
        out_rear_gap = std::numeric_limits<double>::infinity();
        out_leader = nullptr;
        out_follower = nullptr;
        const double lat = lanes_[lane_idx];
        for (const auto& o : others) {
            if (!o.active) continue;
            if (std::fabs(o.lx - lat) > o.road_half_w + self.half_w + 0.25) continue;
            const double delta = forward_delta(road, o.ly, self.ly);
            const double gap = std::fabs(delta) - o.road_half_l - self.road_half_l;
            if (delta >= 0.0 && gap < out_front_gap) {
                out_front_gap = gap;
                out_leader = &o;
            } else if (delta < 0.0 && gap < out_rear_gap) {
                out_rear_gap = gap;
                out_follower = &o;
            }
        }
    }

    // MOBIL 变道安全性与收益评估（逐行对齐 HighwayDriver::opportunity）
    bool eval_lane_opportunity(const GameRoad& road, const NpcAgent& a, const SensedCar& self,
                               const std::vector<SensedCar>& others,
                               const std::vector<LaneReservation>& reservations,
                               int cand_lane, int self_idx, double& out_score) const {
        for (const auto& r : reservations) {
            if (r.owner == self_idx) continue;
            if (r.target_lane == cand_lane &&
                std::fabs(forward_delta(road, r.s, self.ly)) < 12.0 + std::max(r.speed, self.speed) * 3.0) {
                return false;
            }
        }
        double fgap = 0.0, rgap = 0.0;
        const SensedCar* leader = nullptr;
        const SensedCar* follower = nullptr;
        find_lane_neighbors(road, self, others, cand_lane, fgap, leader, rgap, follower);
        if (leader && fgap < std::max(8.0, self.speed * a.headway)) return false;

        double penalty = 0.0;
        if (follower) {
            const double closing = std::max(0.0, follower->lvy - self.lvy);
            if (rgap < 8.0 + closing * 5.0 + (closing * closing) / 4.0) return false;
            const double imposed = idm_acceleration(
                follower->speed, std::max(follower->speed, a.cruise), rgap, self.speed, 1.8);
            if (imposed < -2.0) return false;
            penalty = std::min(0.0, imposed);
        }
        // 5 秒全穿越时域冲突复核（含后方高速逼近车）
        const double cand_lat = lanes_[cand_lane];
        for (const auto& o : others) {
            if (!o.active || std::fabs(o.lx - cand_lat) > 2.3) continue;
            const double now = forward_delta(road, o.ly, self.ly);
            const double later = now + (o.lvy - self.lvy) * 5.0;
            if (now * later <= 0.0 || std::min(std::fabs(now), std::fabs(later)) < 9.0) {
                return false;
            }
        }
        const double lead_spd = leader ? leader->lvy : a.cruise;
        const double gain = idm_acceleration(self.speed, a.cruise, fgap, lead_spd, a.headway);
        out_score = gain + a.politeness * penalty;
        return true;
    }

    // 侵线/甩尾前瞻感知 + 车道内横向微避让 + 后车高速逼近识别（逐行对齐 HighwayDriver::anticipate）
    void anticipate_hazards(const GameRoad& road, NpcAgent& a, const SensedCar& self,
                            const std::vector<SensedCar>& others) const {
        const double own_w = self.road_half_w, own_l = self.road_half_l;
        double offset = 0.0;
        double braking = 0.0;
        bool danger = false;
        bool approaching = false;

        for (const auto& o : others) {
            if (!o.active) continue;
            const double dx = o.lx - self.lx;
            const double dy = forward_delta(road, o.ly, self.ly);
            if (std::fabs(dy) > 12.0 + std::fabs(self.lvy) * 2.0) continue;
            const double ow = o.road_half_w, ol = o.road_half_l;

            if (dy < -own_l - ol && std::fabs(dx) < own_w + ow + 0.5 &&
                (o.lvy - self.lvy) > 2.0 && (-dy - own_l - ol) < std::max(20.0, (o.lvy - self.lvy) * 5.0)) {
                approaching = true;
            }
            bool near = false;
            for (double t : {0.0, 0.5, 1.0, 1.5}) {
                if (std::fabs(dx + (o.lvx - self.lvx) * t) < own_w + ow + 0.45 &&
                    std::fabs(dy + (o.lvy - self.lvy) * t) < own_l + ol + 3.0) {
                    near = true;
                    break;
                }
            }
            if (!near) continue;
            danger = true;
            if (dy > -own_l) {
                const double closing = std::max(0.0, self.lvy - o.lvy);
                const double gap = std::max(1.0, dy - own_l - ol - 2.0);
                braking = std::max(braking, std::min(7.0, 1.5 + (closing * closing) / (2.0 * gap)));
                if (std::fabs(dx) > 0.4 && std::fabs(dy) < 12.0) {
                    offset += (dx > 0.0 ? -0.65 : 0.65);
                }
            }
        }

        a.threat_time = danger ? (a.threat_time + kDecisionDt) : 0.0;
        a.rear_time = approaching ? (a.rear_time + kDecisionDt) : 0.0;
        a.rear_pressure = a.rear_time >= a.reaction_time;
        if (a.threat_time < a.reaction_time) {
            offset = 0.0;
            braking = 0.0;
        }
        offset = std::clamp(offset, -0.65, 0.65);
        const double target_lat = lanes_[a.lane] + offset;
        for (const auto& o : others) {
            if (!o.active) continue;
            const double ow = o.road_half_w, ol = o.road_half_l;
            if (std::fabs(forward_delta(road, o.ly, self.ly)) < own_l + ol + 5.0 &&
                std::fabs(o.lx - target_lat) < own_w + ow + 0.3 &&
                std::fabs(o.lx - target_lat) < std::fabs(o.lx - self.lx)) {
                offset = 0.0;
            }
        }
        a.avoid_offset += std::clamp(offset - a.avoid_offset, -0.03, 0.03);
        a.hazard_brake = braking;
    }

    // 20 Hz 战术规划（逐行对齐 HighwayDriver::plan）
    void plan_highway_agent(const GameRoad& road, int idx, NpcAgent& a, const SensedCar& self,
                            const std::vector<SensedCar>& others,
                            std::vector<LaneReservation>& reservations) const {
        const bool was_recovering = a.recovering;
        NpcControl rec_ctrl{};
        a.has_recovery_action = a.recovery.update(
            self, others, lanes_, a.lane, a.has_target_lateral, a.target_lateral,
            spec_, road.rail_half_width(), rec_ctrl);
        if (a.has_recovery_action) a.recovery_action = rec_ctrl;
        a.recovering = a.recovery.active();
        if (a.recovering) {
            if (!was_recovering) {
                a.cancel_lane_change();
                a.pedal = 0.0;
                a.avoid_offset = 0.0;
            }
            a.phase = NpcAgent::Phase::Recovering;
            a.signal = 0;
            return;
        }
        if (was_recovering) {
            a.lane = a.recovery.lane;
            a.cancel_lane_change();
        }

        a.speed_clock -= kDecisionDt;
        a.decision_clock -= kDecisionDt;
        a.cooldown = std::max(0.0, a.cooldown - kDecisionDt);
        if (a.speed_clock <= 0.0) {
            const double pu = rng_unit(a.rng);
            double lo = -1.0, hi = 1.0;
            if (pu < 0.4) { lo = -1.0; hi = 1.0; }         // cruise
            else if (pu < 0.7) { lo = -5.0; hi = -2.5; }   // ease
            else { lo = 2.0; hi = 4.0; }                   // hurry
            a.target_speed = std::clamp(a.preferred_speed + rng_uniform(a.rng, lo, hi), 17.0, 36.0);
            a.speed_clock = rng_uniform(a.rng, 10.0, 22.0);
        }
        a.cruise += std::clamp(a.target_speed - a.cruise, -0.03, 0.03);

        anticipate_hazards(road, a, self, others);
        if (a.rear_pressure && a.phase == NpcAgent::Phase::Cruise) {
            a.decision_clock = 0.0;
        }

        double fgap = 0.0, rgap = 0.0;
        const SensedCar* leader = nullptr;
        const SensedCar* follower = nullptr;
        find_lane_neighbors(road, self, others, a.lane, fgap, leader, rgap, follower);
        const bool blocked = leader != nullptr && fgap < a.cruise * 4.0 && self.speed < a.cruise - 2.0;
        a.waiting = blocked ? std::min(12.0, a.waiting + kDecisionDt) : std::max(0.0, a.waiting - kDecisionDt);
        a.clear_time = (fgap > std::max(45.0, self.speed * 3.0)) ? (a.clear_time + kDecisionDt) : 0.0;

        if (a.phase == NpcAgent::Phase::Signal) {
            a.elapsed += kDecisionDt;
            double sc = 0.0;
            if (!eval_lane_opportunity(road, a, self, others, reservations, a.target_lane, idx, sc)) {
                a.cancel_lane_change();
            } else if (a.elapsed >= 1.0) {
                a.phase = NpcAgent::Phase::Changing;
                a.start_s = self.ly;
                a.change_length = std::max(45.0, self.speed * 4.0);
            }
        } else if (a.phase == NpcAgent::Phase::Changing) {
            double sc = 0.0;
            if (std::fabs(self.lx - lanes_[a.lane]) < 0.8 &&
                !eval_lane_opportunity(road, a, self, others, reservations, a.target_lane, idx, sc)) {
                a.cancel_lane_change();
                return;
            }
            if (std::fabs(self.lx - lanes_[a.target_lane]) < 0.25 && std::fabs(self.lheading) < 3.0) {
                a.lane = a.target_lane;
                ++a.lane_changes;
                a.cancel_lane_change();
            }
        } else if (a.decision_clock <= 0.0 && self.speed > 6.0 && !a.recovering &&
                   (a.cooldown <= 0.0 || a.hazard_brake > 2.0 || a.rear_pressure)) {
            const double lead_spd = leader ? leader->lvy : a.cruise;
            const double current_acc = idm_acceleration(self.speed, a.cruise, fgap, lead_spd, a.headway);
            const bool yielding = a.rear_pressure;
            int best_lane = -1;
            double best_benefit = -1e9;
            for (int dl : {-1, 1}) {
                const int cand = a.lane + dl;
                if (cand < 0 || cand >= static_cast<int>(lanes_.size())) continue;
                double gain = 0.0;
                if (!eval_lane_opportunity(road, a, self, others, reservations, cand, idx, gain)) continue;
                double benefit = gain - current_acc;
                if (gain > current_acc - 0.1) {
                    if (yielding) {
                        benefit += (cand > a.lane) ? 0.8 : 0.55;
                    } else if (cand > a.lane && a.clear_time > 5.0) {
                        benefit += 0.4;
                    }
                }
                const double thresh = std::max(0.08, a.gain_threshold - a.waiting * 0.02);
                if (benefit > thresh && benefit > best_benefit) {
                    best_benefit = benefit;
                    best_lane = cand;
                }
            }
            if (best_lane >= 0) {
                a.target_lane = best_lane;
                a.phase = NpcAgent::Phase::Signal;
                a.elapsed = 0.0;
                a.signal = (a.target_lane > a.lane) ? 1 : -1;
            }
            a.decision_clock = rng_uniform(a.rng, 0.6, 1.2);
        }

        if (a.phase == NpcAgent::Phase::Signal || a.phase == NpcAgent::Phase::Changing) {
            reservations.push_back({idx, a.target_lane, self.ly, self.speed});
        }
    }

    // 底层纯追踪转向控制器（带 2/ω 齿条迟滞补偿，逐行对齐 Driver::control）
    bool compute_pure_pursuit_steering(const GameRoad& road, NpcAgent& a, const SensedCar& self,
                                       double& out_steer) const {
        const double off_lat = a.has_target_lateral
            ? std::fabs(self.lx - a.target_lateral)
            : std::fabs(self.lx - lanes_[a.lane]);
        if (std::fabs(self.lheading) > 55.0 || off_lat > 2.8 || std::fabs(self.roll) > 35.0) {
            a.recovering = true;
        }
        if (a.recovering) {
            if (std::fabs(self.speed) < 0.5 && std::fabs(self.lheading) < 25.0 &&
                off_lat < 1.8 && std::fabs(self.roll) < 15.0) {
                a.recovering = false;
            } else {
                out_steer = 0.0;
                return false; // 触发紧急制动
            }
        }
        const double lookahead = 5.0 + std::fabs(self.speed) * 0.65;
        const double prev_lat = a.has_preview_lateral
            ? a.preview_lateral
            : (a.has_target_lateral ? a.target_lateral : lanes_[a.lane]);
        const auto target_pt = road.sample_at(self.ly + lookahead, prev_lat);
        const double dx = target_pt.x - self.wx;
        const double dy = target_pt.y - self.wy;
        const double dist = std::max(0.5, std::hypot(dx, dy));
        const double err = wrap_angle_deg((std::atan2(-dx, dy) - self.wheadding * kDegToRad) * kRadToDeg) * kDegToRad;
        const double nominal_yaw = 2.0 * self.speed * std::sin(err) / dist;
        const double track_err = err + (2.0 / spec_.steering_response) * (nominal_yaw - self.yaw_rate);
        const double angle = std::atan2(2.0 * spec_.wheelbase * std::sin(track_err), dist) * kRadToDeg;
        const double slim = std::max(1.0, steering_limit_deg(std::fabs(self.speed), spec_.wheelbase, spec_.max_steer_deg));
        out_steer = std::clamp(-angle / slim, -1.0, 1.0);
        return true;
    }

    // 弯道曲率前瞻限速（逐行对齐 HighwayDriver::control & Driver::control）
    double curve_speed_limit(const GameRoad& road, double s_now, double speed, double base_cruise) const {
        if (road.kind() == GameRoadKind::Straight) return base_cruise;
        double limit = base_cruise;
        const int max_ahead = std::max(20, static_cast<int>(std::fabs(speed) * 2.0));
        for (int ahead = 0; ahead < max_ahead; ahead += 5) {
            const double ha = road.heading_at(s_now + ahead);
            const double hb = road.heading_at(s_now + ahead + 8.0);
            const double curv = std::fabs(wrap_angle_deg(hb - ha) * kDegToRad) / 8.0;
            const double bend = std::sqrt(2.5 / std::max(curv, 0.0001) + 5.0 * ahead);
            limit = std::min(limit, bend);
        }
        return limit;
    }

    NpcControl compute_control(const GameRoad& road, NpcAgent& a, const SensedCar& self,
                               const std::vector<SensedCar>& others) const {
        if (a.is_highway_driver) {
            if (a.has_recovery_action) return a.recovery_action;
            if (a.phase == NpcAgent::Phase::Changing) {
                const double lookahead = 5.0 + std::fabs(self.speed) * 0.65;
                a.has_target_lateral = true;
                a.target_lateral = a.change_lateral_at(lanes_, self.ly);
                a.has_preview_lateral = true;
                a.preview_lateral = a.change_lateral_at(lanes_, self.ly + lookahead);
            } else {
                a.has_target_lateral = true;
                a.target_lateral = lanes_[a.lane] + a.avoid_offset;
                a.has_preview_lateral = true;
                a.preview_lateral = a.target_lateral;
            }
            double steer = 0.0;
            if (!compute_pure_pursuit_steering(road, a, self, steer)) {
                a.cancel_lane_change();
                return {0.0, 0.0, 1.0};
            }
            // 双车道安全跟车：变道期间同时顾及原车道与目标车道前车
            double desired_acc = std::numeric_limits<double>::infinity();
            const int n_check = (a.phase == NpcAgent::Phase::Changing) ? 2 : 1;
            const int check_lanes[2] = {a.lane, a.target_lane};
            for (int k = 0; k < n_check; ++k) {
                double fgap = 0.0, rgap = 0.0;
                const SensedCar* leader = nullptr;
                const SensedCar* follower = nullptr;
                find_lane_neighbors(road, self, others, check_lanes[k], fgap, leader, rgap, follower);
                const double lspd = leader ? leader->lvy : a.cruise;
                desired_acc = std::min(desired_acc, idm_acceleration(self.speed, a.cruise, fgap, lspd, a.headway));
            }
            if (a.hazard_brake > 0.0) {
                desired_acc = std::min(desired_acc, -a.hazard_brake);
            }
            double brake = 0.0;
            if (desired_acc < -0.1) {
                a.pedal = 0.0;
                brake = std::min(1.0, -desired_acc / 7.5 + 0.06);
            } else {
                a.pedal = std::clamp(a.pedal + (desired_acc - self.accel) * 0.009, 0.0, 1.0);
                brake = 0.0;
            }
            if (self.speed < 0.3 && desired_acc < 0.0) brake = 1.0;

            // 弯道曲率前瞻减速（复用 20 Hz 刷新的 cached_curve_limit）
            const double slim_curve = std::min(a.cruise, a.cached_curve_limit);
            if (self.speed > slim_curve + 0.5) {
                return {steer, 0.0, std::max(brake, std::min(1.0, (self.speed - slim_curve) * 0.2))};
            }
            return {steer, a.pedal, brake};
        }

        // 闭环/海岸道路 Driver（对齐 src/traffic.py::Driver::control）
        a.has_target_lateral = false;
        a.has_preview_lateral = false;
        double steer = 0.0;
        if (!compute_pure_pursuit_steering(road, a, self, steer)) {
            return {0.0, 0.0, 1.0};
        }
        double desired = std::min(a.cruise, a.cached_curve_limit);
        const double own_w = self.road_half_w, own_l = self.road_half_l;
        double nearest_gap = std::numeric_limits<double>::infinity();
        double lead_spd = desired;
        for (const auto& o : others) {
            if (!o.active) continue;
            const double delta = forward_delta(road, o.ly, self.ly);
            if (delta <= 0.0) continue;
            const double ow = o.road_half_w, ol = o.road_half_l;
            if (std::fabs(o.lx - self.lx) > own_w + ow + 0.2) continue;
            const double gap = delta - own_l - ol;
            if (gap < nearest_gap) {
                nearest_gap = gap;
                lead_spd = std::max(0.0, o.lvy);
            }
        }
        if (std::isfinite(nearest_gap)) {
            desired = std::min(desired, std::max(0.0, (nearest_gap - 3.0) / 1.6));
            desired = std::min(desired, std::sqrt(std::max(0.0, lead_spd * lead_spd + 8.0 * (nearest_gap - 3.0))));
        }
        if (desired < 0.3 && self.speed < 0.5) return {steer, 0.0, 1.0};
        const double err = desired - self.speed;
        const double throttle = std::clamp(0.35 + err * 0.22, 0.0, 1.0);
        double brake = err < -0.5 ? std::clamp(-err * 0.3, 0.0, 1.0) : 0.0;
        const double closing = std::max(0.0, self.speed - lead_spd);
        if (std::isfinite(nearest_gap) && nearest_gap < 3.0 + closing * 0.35 + (closing * closing) / 12.0) {
            brake = 1.0;
        }
        return {steer, brake > 0.0 ? 0.0 : throttle, brake};
    }

    // 确认某回收位置前后是否安全（含来车制动距离，对齐 Simulation::_position_clear）
    bool position_clear(const GameRoad& road, double cand_s, double cand_lat, double cand_speed,
                        int ignore_idx, double player_s, double player_lat, double player_speed) const {
        auto check_one = [&](double os, double olat, double ospd) -> bool {
            if (std::fabs(olat - cand_lat) > spec_.half_width * 2.0 + 0.55) return true;
            const double delta = forward_delta(road, os, cand_s);
            const double gap = std::fabs(delta) - spec_.half_length * 2.0;
            const double closing = std::max(0.0, delta < 0.0 ? (ospd - cand_speed) : (cand_speed - ospd));
            return gap >= 4.0 + closing * 0.6 + (closing * closing) / 8.0;
        };
        if (!check_one(player_s, player_lat, player_speed)) return false;
        for (int j = 0; j < static_cast<int>(agents_.size()); ++j) {
            if (j == ignore_idx || !agents_[j].active) continue;
            if (!check_one(agents_[j].road_s, agents_[j].road_lat, agents_[j].speed)) return false;
        }
        return true;
    }

    // 玩家与 NPC、NPC 与 NPC 的真实 2D OBB 刚体碰撞求解
    template <typename PlayerImpulseFn, typename PlayerTranslateFn, typename PlayerEffInvMassFn, typename PushImpactFn>
    void resolve_collisions(const GameRoad& road, const Vec3& player_ref, const Vec3& player_vel,
                            const Kinematics& pk, double p_hw, double p_hl, int cur_tick,
                            int& collisions, int& last_car_collision_tick,
                            PlayerImpulseFn&& apply_player_impulse,
                            PlayerTranslateFn&& translate_player,
                            PlayerEffInvMassFn&& player_eff_inv_mass,
                            PushImpactFn&& push_impact) {
        const double p_rx = pk.rotation[0][0], p_ry = pk.rotation[1][0];
        const double p_fx = pk.rotation[0][1], p_fy = pk.rotation[1][1];
        const double p_rn = std::max(1e-9, std::hypot(p_rx, p_ry));
        const double p_fn = std::max(1e-9, std::hypot(p_fx, p_fy));
        Obb2D player_obb{
            player_ref[0], player_ref[1],
            {p_rx / p_rn, p_ry / p_rn},
            {p_fx / p_fn, p_fy / p_fn},
            p_hw > 0.0 ? p_hw : spec_.half_width,
            p_hl > 0.0 ? p_hl : spec_.half_length,
        };

        // 1) 玩家 vs NPC 完整刚体碰撞（双向冲量 + 真实横向/偏摆甩尾）
        for (std::size_t idx = 0; idx < agents_.size(); ++idx) {
            auto& a = agents_[idx];
            if (!a.active) continue;
            if (!vertical_overlaps(player_ref[2], a.z)) continue;
            const double dx = player_ref[0] - a.x;
            const double dy = player_ref[1] - a.y;
            if (dx * dx + dy * dy > 49.0) continue;

            const double h = a.heading * kDegToRad;
            const double ch = std::cos(h), sh = std::sin(h);
            Obb2D npc_obb{a.x, a.y, {ch, sh}, {-sh, ch}, spec_.half_width, spec_.half_length};
            double nx = 0.0, ny = 0.0, depth = 0.0;
            if (!obb_overlap_2d(player_obb, npc_obb, nx, ny, depth)) continue;

            const double push_p[3] = {nx * depth * 0.55, ny * depth * 0.55, 0.0};
            translate_player(push_p);
            a.x -= nx * depth * 0.45;
            a.y -= ny * depth * 0.45;

            const double pt_x = 0.5 * (player_ref[0] + a.x);
            const double pt_y = 0.5 * (player_ref[1] + a.y);
            const double pt3[3] = {pt_x, pt_y, player_ref[2]};
            const double n3[3] = {nx, ny, 0.0};

            // 计算 NPC 接触点瞬时速度（含自旋臂）
            const double npc_vpx = a.vx - a.yaw_rate * (pt_y - a.y);
            const double npc_vpy = a.vy + a.yaw_rate * (pt_x - a.x);
            const double rel_vx = player_vel[0] - npc_vpx;
            const double rel_vy = player_vel[1] - npc_vpy;
            const double vn = rel_vx * nx + rel_vy * ny;
            if (vn < 0.0) {
                constexpr double e = 0.32;
                constexpr double mu_car = 0.25;
                const double k_p = player_eff_inv_mass(pt3, n3);
                const double k_n = a.effective_inv_mass_2d(pt_x, pt_y, nx, ny, spec_);
                const double j_n = -(1.0 + e) * vn / std::max(1e-9, k_p + k_n);

                double vt_x = rel_vx - vn * nx;
                double vt_y = rel_vy - vn * ny;
                const double vt_mag = std::hypot(vt_x, vt_y);
                double jx = j_n * nx;
                double jy = j_n * ny;
                if (vt_mag > 1e-4) {
                    const double tx = vt_x / vt_mag, ty = vt_y / vt_mag;
                    const double t3[3] = {tx, ty, 0.0};
                    const double kt = player_eff_inv_mass(pt3, t3) + a.effective_inv_mass_2d(pt_x, pt_y, tx, ty, spec_);
                    const double j_t = std::min(mu_car * j_n, vt_mag / std::max(1e-9, kt));
                    jx -= j_t * tx;
                    jy -= j_t * ty;
                }

                const double imp_p[3] = {jx, jy, 0.0};
                apply_player_impulse(pt3, imp_p);
                // 真实相反三维/平面冲量作用到 NPC（含偏心力矩 -> 真实甩尾打转！）
                a.apply_impulse_2d(pt_x, pt_y, -jx, -jy, spec_);
                a.hazard_timer = std::max(a.hazard_timer, 3.0);

                const double impact_speed = -vn;
                push_impact(2, 0, 100 + static_cast<int>(idx), impact_speed, j_n, vt_mag);
                if (impact_speed >= 0.8 && (cur_tick - last_car_collision_tick) >= 30) {
                    ++collisions;
                    last_car_collision_tick = cur_tick;
                }
            }
            const auto proj = road.project_near(a.x, a.y, a.road_s, a.z, true);
            a.road_s = proj.s;
            a.road_lat = proj.lateral;
            a.road_heading = proj.heading;
            a.z = proj.z;
        }

        // 2) 玩家 vs 同世界 AI 参赛车真实刚体碰撞
        for (std::size_t idx = 0; idx < racers_.size(); ++idx) {
            auto& r = racers_[idx];
            if (!r.active) continue;
            if (!vertical_overlaps(player_ref[2], r.z)) continue;
            const double dx = player_ref[0] - r.x;
            const double dy = player_ref[1] - r.y;
            if (dx * dx + dy * dy > 49.0) continue;

            const double h = r.heading * kDegToRad;
            const double ch = std::cos(h), sh = std::sin(h);
            Obb2D r_obb{r.x, r.y, {ch, sh}, {-sh, ch}, racer_spec_.half_width, racer_spec_.half_length};
            double nx = 0.0, ny = 0.0, depth = 0.0;
            if (!obb_overlap_2d(player_obb, r_obb, nx, ny, depth)) continue;

            const double push_p[3] = {nx * depth * 0.5, ny * depth * 0.5, 0.0};
            translate_player(push_p);
            r.x -= nx * depth * 0.5;
            r.y -= ny * depth * 0.5;

            const double pt_x = 0.5 * (player_ref[0] + r.x);
            const double pt_y = 0.5 * (player_ref[1] + r.y);
            const double pt3[3] = {pt_x, pt_y, player_ref[2]};
            const double n3[3] = {nx, ny, 0.0};

            const double r_vpx = r.vx - r.yaw_rate * (pt_y - r.y);
            const double r_vpy = r.vy + r.yaw_rate * (pt_x - r.x);
            const double rel_vx = player_vel[0] - r_vpx;
            const double rel_vy = player_vel[1] - r_vpy;
            const double vn = rel_vx * nx + rel_vy * ny;
            if (vn < 0.0) {
                constexpr double e = 0.30;
                constexpr double mu_car = 0.22;
                const double k_p = player_eff_inv_mass(pt3, n3);
                const double k_r = r.effective_inv_mass_2d(pt_x, pt_y, nx, ny, racer_spec_);
                const double j_n = -(1.0 + e) * vn / std::max(1e-9, k_p + k_r);

                double vt_x = rel_vx - vn * nx;
                double vt_y = rel_vy - vn * ny;
                const double vt_mag = std::hypot(vt_x, vt_y);
                double jx = j_n * nx;
                double jy = j_n * ny;
                if (vt_mag > 1e-4) {
                    const double tx = vt_x / vt_mag, ty = vt_y / vt_mag;
                    const double t3[3] = {tx, ty, 0.0};
                    const double kt = player_eff_inv_mass(pt3, t3) + r.effective_inv_mass_2d(pt_x, pt_y, tx, ty, racer_spec_);
                    const double j_t = std::min(mu_car * j_n, vt_mag / std::max(1e-9, kt));
                    jx -= j_t * tx;
                    jy -= j_t * ty;
                }

                const double imp_p[3] = {jx, jy, 0.0};
                apply_player_impulse(pt3, imp_p);
                r.apply_impulse_2d(pt_x, pt_y, -jx, -jy, racer_spec_);

                const double impact_speed = -vn;
                push_impact(2, 0, 200 + static_cast<int>(idx), impact_speed, j_n, vt_mag);
                if (impact_speed >= 0.8 && (cur_tick - last_car_collision_tick) >= 30) {
                    ++collisions;
                    last_car_collision_tick = cur_tick;
                }
                if (impact_speed >= 0.8 && (cur_tick - r.last_collision_tick) >= 30) {
                    ++r.collisions;
                    r.last_collision_tick = cur_tick;
                }
            }
            const auto proj = road.project_near(r.x, r.y, r.road_s, r.z, true);
            r.on_asphalt = proj.on_asphalt;
            r.road_s = proj.s;
            r.road_lat = proj.lateral;
            r.road_heading = proj.heading;
            r.road_grade = proj.grade;
            r.z = proj.z;
        }

        // 3) AI 参赛车 vs AI 参赛车真实刚体碰撞
        const std::size_t rn = racers_.size();
        for (std::size_t i = 0; i < rn; ++i) {
            auto& a = racers_[i];
            if (!a.active) continue;
            const double ha = a.heading * kDegToRad;
            const double cha = std::cos(ha), sha = std::sin(ha);
            Obb2D obb_a{a.x, a.y, {cha, sha}, {-sha, cha}, racer_spec_.half_width, racer_spec_.half_length};
            for (std::size_t j = i + 1; j < rn; ++j) {
                auto& b = racers_[j];
                if (!b.active) continue;
                if (!vertical_overlaps(a.z, b.z)) continue;
                const double dx = a.x - b.x, dy = a.y - b.y;
                if (dx * dx + dy * dy > 36.0) continue;
                const double hb = b.heading * kDegToRad;
                const double chb = std::cos(hb), shb = std::sin(hb);
                Obb2D obb_b{b.x, b.y, {chb, shb}, {-shb, chb}, racer_spec_.half_width, racer_spec_.half_length};
                double nx = 0.0, ny = 0.0, depth = 0.0;
                if (!obb_overlap_2d(obb_a, obb_b, nx, ny, depth)) continue;

                a.x += nx * depth * 0.5; a.y += ny * depth * 0.5;
                b.x -= nx * depth * 0.5; b.y -= ny * depth * 0.5;
                const double px = 0.5 * (a.x + b.x), py = 0.5 * (a.y + b.y);
                const double vax = a.vx - a.yaw_rate * (py - a.y);
                const double vay = a.vy + a.yaw_rate * (px - a.x);
                const double vbx = b.vx - b.yaw_rate * (py - b.y);
                const double vby = b.vy + b.yaw_rate * (px - b.x);
                const double vn = (vax - vbx) * nx + (vay - vby) * ny;
                if (vn < 0.0) {
                    const double inv_eff = a.effective_inv_mass_2d(px, py, nx, ny, racer_spec_) +
                                           b.effective_inv_mass_2d(px, py, nx, ny, racer_spec_);
                    const double jn = -(1.0 + 0.28) * vn / std::max(1e-9, inv_eff);
                    a.apply_impulse_2d(px, py, jn * nx, jn * ny, racer_spec_);
                    b.apply_impulse_2d(px, py, -jn * nx, -jn * ny, racer_spec_);
                    if (-vn >= 0.8) {
                        if ((cur_tick - a.last_collision_tick) >= 30) { ++a.collisions; a.last_collision_tick = cur_tick; }
                        if ((cur_tick - b.last_collision_tick) >= 30) { ++b.collisions; b.last_collision_tick = cur_tick; }
                    }
                }
            }
        }

        // 4) AI 参赛车 vs 社会车流真实刚体碰撞
        const std::size_t n = agents_.size();
        for (std::size_t i = 0; i < rn; ++i) {
            auto& r = racers_[i];
            if (!r.active) continue;
            const double hr = r.heading * kDegToRad;
            const double chr = std::cos(hr), shr = std::sin(hr);
            Obb2D obb_r{r.x, r.y, {chr, shr}, {-shr, chr}, racer_spec_.half_width, racer_spec_.half_length};
            for (std::size_t j = 0; j < n; ++j) {
                auto& b = agents_[j];
                if (!b.active) continue;
                if (!vertical_overlaps(r.z, b.z)) continue;
                const double dx = r.x - b.x, dy = r.y - b.y;
                if (dx * dx + dy * dy > 36.0) continue;
                const double hb = b.heading * kDegToRad;
                const double chb = std::cos(hb), shb = std::sin(hb);
                Obb2D obb_b{b.x, b.y, {chb, shb}, {-shb, chb}, spec_.half_width, spec_.half_length};
                double nx = 0.0, ny = 0.0, depth = 0.0;
                if (!obb_overlap_2d(obb_r, obb_b, nx, ny, depth)) continue;

                r.x += nx * depth * 0.5; r.y += ny * depth * 0.5;
                b.x -= nx * depth * 0.5; b.y -= ny * depth * 0.5;
                const double px = 0.5 * (r.x + b.x), py = 0.5 * (r.y + b.y);
                const double vax = r.vx - r.yaw_rate * (py - r.y);
                const double vay = r.vy + r.yaw_rate * (px - r.x);
                const double vbx = b.vx - b.yaw_rate * (py - b.y);
                const double vby = b.vy + b.yaw_rate * (px - b.x);
                const double vn = (vax - vbx) * nx + (vay - vby) * ny;
                if (vn < 0.0) {
                    const double inv_eff = r.effective_inv_mass_2d(px, py, nx, ny, racer_spec_) +
                                           b.effective_inv_mass_2d(px, py, nx, ny, spec_);
                    const double jn = -(1.0 + 0.25) * vn / std::max(1e-9, inv_eff);
                    r.apply_impulse_2d(px, py, jn * nx, jn * ny, racer_spec_);
                    b.apply_impulse_2d(px, py, -jn * nx, -jn * ny, spec_);
                    if (-vn >= 0.8) {
                        if ((cur_tick - r.last_collision_tick) >= 30) { ++r.collisions; r.last_collision_tick = cur_tick; }
                        b.hazard_timer = std::max(b.hazard_timer, 2.5);
                    }
                }
            }
        }

        // 5) NPC vs NPC 相互刚体碰撞（防止社会车之间重叠穿模，支持真实连环反应）
        for (std::size_t i = 0; i < n; ++i) {
            auto& a = agents_[i];
            if (!a.active) continue;
            const double ha = a.heading * kDegToRad;
            const double cha = std::cos(ha), sha = std::sin(ha);
            Obb2D obb_a{a.x, a.y, {cha, sha}, {-sha, cha}, spec_.half_width, spec_.half_length};
            for (std::size_t j = i + 1; j < n; ++j) {
                auto& b = agents_[j];
                if (!b.active) continue;
                if (!vertical_overlaps(a.z, b.z)) continue;
                const double dx = a.x - b.x, dy = a.y - b.y;
                if (dx * dx + dy * dy > 36.0) continue;
                const double hb = b.heading * kDegToRad;
                const double chb = std::cos(hb), shb = std::sin(hb);
                Obb2D obb_b{b.x, b.y, {chb, shb}, {-shb, chb}, spec_.half_width, spec_.half_length};
                double nx = 0.0, ny = 0.0, depth = 0.0;
                if (!obb_overlap_2d(obb_a, obb_b, nx, ny, depth)) continue;

                a.x += nx * depth * 0.5; a.y += ny * depth * 0.5;
                b.x -= nx * depth * 0.5; b.y -= ny * depth * 0.5;
                const double px = 0.5 * (a.x + b.x), py = 0.5 * (a.y + b.y);
                const double vax = a.vx - a.yaw_rate * (py - a.y);
                const double vay = a.vy + a.yaw_rate * (px - a.x);
                const double vbx = b.vx - b.yaw_rate * (py - b.y);
                const double vby = b.vy + b.yaw_rate * (px - b.x);
                const double vn = (vax - vbx) * nx + (vay - vby) * ny;
                if (vn < 0.0) {
                    const double inv_eff = a.effective_inv_mass_2d(px, py, nx, ny, spec_) +
                                           b.effective_inv_mass_2d(px, py, nx, ny, spec_);
                    const double jn = -(1.0 + 0.25) * vn / std::max(1e-9, inv_eff);
                    a.apply_impulse_2d(px, py, jn * nx, jn * ny, spec_);
                    b.apply_impulse_2d(px, py, -jn * nx, -jn * ny, spec_);
                    if (-vn > 1.0) {
                        a.hazard_timer = std::max(a.hazard_timer, 2.5);
                        b.hazard_timer = std::max(b.hazard_timer, 2.5);
                    }
                }
            }
        }
    }

    template <typename PlayerImpulseFn, typename PlayerTranslateFn, typename PlayerEffInvMassFn, typename PushImpactFn>
    void step(const GameRoad& road, const GameRoadSample& player_road,
              const Vec3& player_ref, const Vec3& player_vel, const Kinematics& pk,
              double p_heading, double p_pitch, double p_roll, double p_speed, double p_accel,
              double p_yaw_rate, double p_steer, double p_hw, double p_hl,
              double asphalt_mu, double grass_mu, double span_in, int cur_tick, double dt,
              int& collisions, int& last_car_collision_tick,
              PlayerImpulseFn&& apply_player_impulse,
              PlayerTranslateFn&& translate_player,
              PlayerEffInvMassFn&& player_eff_inv_mass,
              PushImpactFn&& push_impact) {
        if (agents_.empty() && racers_.empty()) return;

        const bool is_closed = road.kind() == GameRoadKind::PolylineClosed;
        const double span = span_in > 60.0 ? span_in : 540.0;
        const bool run_plan = (decision_tick_ % 6) == 0; // 对齐原版 Simulation：20 Hz 完整感知+决策+控制，120 Hz 连续真实车辆动力学积分
        ++decision_tick_;

        if (run_plan && !agents_.empty()) {
            // 1) 构建本 20 Hz 决策拍全部车辆道路局部感知快照（索引 0=玩家，1..N=社会车，N+1..=同世界 AI 参赛车）
            all_sensed_buf_.clear();
            all_sensed_buf_.push_back(sense_player(
                road, player_road, player_ref, player_vel, p_heading, p_pitch, p_roll,
                p_speed, p_accel, p_yaw_rate, p_steer, p_hw, p_hl));
            for (const auto& a : agents_) {
                all_sensed_buf_.push_back(sense_npc(a));
            }
            for (const auto& r : racers_) {
                all_sensed_buf_.push_back(sense_npc(r));
            }

            // 2) 维护跨车变道预留列表（防止两车同时抢同一车道空当）
            reservations_buf_.clear();
            for (int i = 0; i < static_cast<int>(agents_.size()); ++i) {
                const auto& a = agents_[i];
                if (a.active && a.is_highway_driver &&
                    (a.phase == NpcAgent::Phase::Signal || a.phase == NpcAgent::Phase::Changing)) {
                    reservations_buf_.push_back({i, a.target_lane, all_sensed_buf_[i + 1].ly, all_sensed_buf_[i + 1].speed});
                }
            }

            // 3) 20 Hz 战术规划 + 弯道曲率前瞻限速 + Control 指令输出
            for (int i = 0; i < static_cast<int>(agents_.size()); ++i) {
                auto& a = agents_[i];
                if (!a.active) continue;
                others_buf_.clear();
                for (int j = 0; j < static_cast<int>(all_sensed_buf_.size()); ++j) {
                    if (j == i + 1) continue;
                    others_buf_.push_back(all_sensed_buf_[j]);
                }
                const SensedCar& self = all_sensed_buf_[i + 1];
                a.cached_curve_limit = curve_speed_limit(road, self.ly, self.speed, a.cruise);
                if (a.is_highway_driver) {
                    reservations_buf_.erase(
                        std::remove_if(reservations_buf_.begin(), reservations_buf_.end(),
                                       [i](const LaneReservation& r) { return r.owner == i; }),
                        reservations_buf_.end());
                    plan_highway_agent(road, i, a, self, others_buf_, reservations_buf_);
                }
                a.last_control = compute_control(road, a, self, others_buf_);
                if ((scenario_mode_ != 0 || !triggers_.empty()) && a.is_highway_driver && !a.recovering) {
                    if (a.adv_brake_timer > 0.0) {
                        a.last_control.throttle = 0.0;
                        a.last_control.brake = std::max(a.last_control.brake, 0.80);
                    } else if (a.adv_stall_timer > 0.0) {
                        a.last_control.throttle = 0.0;
                        a.last_control.brake = (a.speed > 1.5) ? 0.58 : 0.28;
                        a.hazard_timer = std::max(a.hazard_timer, 0.5);
                    }
                }
            }
            if (!closed_zones_.empty()) {
                avoid_closed_zones(road);
            }
            if (!triggers_.empty()) {
                step_actor_triggers(player_road, p_speed, cur_tick * dt);
            }
            if (scenario_mode_ != 0 && scenario_intensity_ > 0.0) {
                step_adversarial_scenario(player_road, p_speed);
            }
        }

        // 4) 120 Hz 真实 NPC 车辆动力学单步积分 + 视野外安全回收
        for (int i = 0; i < static_cast<int>(agents_.size()); ++i) {
            auto& a = agents_[i];
            if (!a.active) continue;
            if (a.hazard_timer > 0.0) a.hazard_timer = std::max(0.0, a.hazard_timer - dt);
            a.step_physics(road, a.last_control, spec_, asphalt_mu, grass_mu, dt, cur_tick, 7.5);

            const bool recycle_window = (!is_closed) || (lanes_.size() >= 3 && road.total_length() > 1800.0);
            if (recycle_window) {
                const double eff_span = (is_closed && road.total_length() > 1800.0) ? std::max(span, 620.0) : span;
                const double rel_s = is_closed ? forward_delta(road, a.road_s, player_road.s) : (a.road_s - player_road.s);
                const double far_margin = is_closed ? 120.0 : 100.0;
                if (rel_s < -180.0 || rel_s > eff_span + far_margin) {
                    const int n_lanes = static_cast<int>(lanes_.size());
                    const int cand_lane = static_cast<int>(next_rng(a.rng) % static_cast<std::uint64_t>(n_lanes));
                    const double cand_lat = lanes_[cand_lane];
                    const double cand_spd = std::clamp(a.preferred_speed, 18.0, 32.0);
                    double base_s = player_road.s + rng_uniform(a.rng, eff_span * 0.48, eff_span * 0.86);
                    for (int tries = 0; tries < 6; ++tries) {
                        double try_s = base_s + tries * 32.0;
                        if (is_closed && road.total_length() > 1.0) {
                            try_s = std::fmod(try_s, road.total_length());
                            if (try_s < 0.0) try_s += road.total_length();
                        }
                        if (position_clear(road, try_s, cand_lat, cand_spd, i,
                                           player_road.s, player_road.lateral, p_speed)) {
                            a.lane = a.target_lane = cand_lane;
                            a.cancel_lane_change();
                            a.recovering = false;
                            a.recovery.reset();
                            a.has_recovery_action = false;
                            a.avoid_offset = 0.0;
                            a.hazard_brake = 0.0;
                            a.adv_brake_timer = 0.0;
                            a.adv_stall_timer = 0.0;
                            a.adv_cooldown = 0.0;
                            a.place_on_road(road, try_s, cand_lat, cand_spd);
                            ++a.generation;
                            break;
                        }
                    }
                }
            }
        }

        // 4b) 120 Hz 同世界 AI 参赛车真实动力学积分（直接执行外部 AI 策略控制，不回收）
        for (auto& r : racers_) {
            if (!r.active) continue;
            if (r.hazard_timer > 0.0) r.hazard_timer = std::max(0.0, r.hazard_timer - dt);
            r.step_physics(road, r.last_control, racer_spec_, asphalt_mu, grass_mu, dt, cur_tick, 5.5);
        }

        // 5) 玩家 vs NPC、玩家 vs AI 参赛车、AI 参赛车互相与车流、NPC vs NPC 真实 2D OBB 刚体碰撞求解
        resolve_collisions(
            road, player_ref, player_vel, pk, p_hw, p_hl, cur_tick,
            collisions, last_car_collision_tick,
            apply_player_impulse, translate_player, player_eff_inv_mass, push_impact);
    }

    void write_snapshot(GameTrafficSnapshot* dst_arr, int& out_count) const {
        int tc = 0;
        for (const auto& a : agents_) {
            if (tc >= kMaxGameTraffic) break;
            auto& dst = dst_arr[tc++];
            dst.active = a.active ? 1 : 0;
            dst.generation = a.generation;
            dst.signal = a.signal;
            dst.hazards = (a.hazard_timer > 0.0 || a.recovering) ? 1 : 0;
            dst.lane = a.lane;
            dst.braking = a.last_control.brake > 0.12 || (a.recovering && a.last_control.brake > 0.0);
            dst.x = a.x;
            dst.y = a.y;
            dst.z = a.z;
            dst.heading = a.heading;
            dst.pitch = a.pitch;
            dst.roll = a.roll;
            dst.speed = a.speed;
            dst.s = a.road_s;
            dst.lateral = a.road_lat;
        }
        out_count = tc;
    }

    void set_scenario(int mode, double intensity, int seed) {
        scenario_mode_ = mode;
        scenario_intensity_ = std::clamp(intensity, 0.0, 1.0);
        scenario_rng_ = static_cast<std::uint64_t>(seed) * 0x9E3779B97F4A7C15ULL + 0xA11CE5EEDULL;
        scenario_event_cd_ = 2.5;
        for (auto& a : agents_) {
            a.adv_brake_timer = 0.0;
            a.adv_stall_timer = 0.0;
            a.adv_cooldown = 0.0;
        }
    }

    void set_actor_triggers(const GameActorTrigger* items, int count) {
        triggers_.clear();
        trigger_fired_.clear();
        if (!items || count <= 0) return;
        const int n = std::min(count, kMaxActorTriggers);
        triggers_.assign(items, items + n);
        trigger_fired_.assign(static_cast<std::size_t>(n), false);
    }

    void set_closed_zones(const std::vector<GameSurfaceZone>& zones) {
        closed_zones_.clear();
        for (const auto& z : zones) {
            if (z.kind == 1) closed_zones_.push_back(z);
        }
    }

    const std::vector<NpcAgent>& agents() const { return agents_; }
    const std::vector<NpcAgent>& racers() const { return racers_; }

    void clear_racers() { racers_.clear(); }

    void set_racers(const GameRoad& road, const GameAiRacerSpawn* spawns, int count) {
        racers_.clear();
        racer_spec_ = spec_;
        racer_spec_.max_drive_force = 7800.0;
        racer_spec_.max_brake_force = 14800.0;
        racer_spec_.aero_factor = 0.30;
        if (!spawns || count <= 0) return;
        const int n = std::min(count, kMaxAiRacers);
        racers_.resize(static_cast<std::size_t>(n));
        for (int i = 0; i < n; ++i) {
            auto& r = racers_[static_cast<std::size_t>(i)];
            r = NpcAgent{};
            r.is_racer = true;
            r.active = spawns[i].active != 0;
            r.collisions = 0;
            r.last_collision_tick = -120;
            r.last_control = {};
            if (r.active) {
                r.place_on_road(road, spawns[i].s, spawns[i].lateral, spawns[i].speed);
            }
        }
    }

    void set_racer_controls(const GameAiRacerControl* controls, int count) {
        if (!controls || count <= 0) return;
        const int n = std::min(count, static_cast<int>(racers_.size()));
        for (int i = 0; i < n; ++i) {
            auto& c = racers_[static_cast<std::size_t>(i)].last_control;
            c.steering = std::clamp(controls[i].steering, -1.0, 1.0);
            c.throttle = std::clamp(controls[i].throttle, 0.0, 1.0);
            c.brake = std::clamp(controls[i].brake, 0.0, 1.0);
        }
    }

    int get_racer_states(GameAiRacerState* out_states, int max_count) const {
        if (!out_states || max_count <= 0) return 0;
        const int n = std::min(max_count, static_cast<int>(racers_.size()));
        for (int i = 0; i < n; ++i) {
            const auto& r = racers_[static_cast<std::size_t>(i)];
            auto& dst = out_states[i];
            dst.active = r.active ? 1 : 0;
            dst.braking = r.last_control.brake > 0.12 ? 1 : 0;
            dst.on_asphalt = r.on_asphalt ? 1 : 0;
            dst.collisions = r.collisions;
            dst.x = r.x;
            dst.y = r.y;
            dst.z = r.z;
            dst.heading = r.heading;
            dst.pitch = r.pitch;
            dst.roll = r.roll;
            dst.speed = r.speed;
            dst.accel = r.accel;
            dst.lateral_accel = r.last_ay;
            dst.yaw_rate = r.yaw_rate;
            dst.sideslip = r.last_sideslip;
            dst.steering = r.last_control.steering;
            dst.throttle = r.last_control.throttle;
            dst.brake = r.last_control.brake;
            dst.s = r.road_s;
            dst.lateral = r.road_lat;
            dst.grade = r.road_grade;
        }
        return n;
    }

private:
    void avoid_closed_zones(const GameRoad&) {
        if (lanes_.size() < 2) return;
        for (auto& a : agents_) {
            if (!a.active || !a.is_highway_driver || a.recovering || a.phase != NpcAgent::Phase::Cruise) continue;
            const double lane_lat = lanes_[std::clamp(a.lane, 0, static_cast<int>(lanes_.size()) - 1)];
            for (const auto& z : closed_zones_) {
                if (lane_lat >= z.lat_min && lane_lat <= z.lat_max &&
                    a.road_s >= z.s_start - 95.0 && a.road_s <= z.s_end) {
                    int best_lane = -1;
                    for (int cand = 0; cand < static_cast<int>(lanes_.size()); ++cand) {
                        if (cand == a.lane) continue;
                        if (lanes_[cand] < z.lat_min || lanes_[cand] > z.lat_max) {
                            if (best_lane < 0 || std::abs(cand - a.lane) < std::abs(best_lane - a.lane)) {
                                best_lane = cand;
                            }
                        }
                    }
                    if (best_lane >= 0) {
                        a.target_lane = best_lane;
                        a.phase = NpcAgent::Phase::Signal;
                        a.elapsed = 0.55;
                        a.signal = (best_lane > a.lane) ? 1 : -1;
                    }
                    break;
                }
            }
        }
    }

    void step_actor_triggers(const GameRoadSample& player_road, double p_speed, double sim_time) {
        for (auto& a : agents_) {
            if (a.adv_brake_timer > 0.0) a.adv_brake_timer = std::max(0.0, a.adv_brake_timer - kDecisionDt);
            if (a.adv_stall_timer > 0.0) a.adv_stall_timer = std::max(0.0, a.adv_stall_timer - kDecisionDt);
        }
        if (lanes_.empty()) return;
        int ego_lane = 0;
        double best_lat = std::numeric_limits<double>::infinity();
        for (int li = 0; li < static_cast<int>(lanes_.size()); ++li) {
            const double d = std::fabs(player_road.lateral - lanes_[li]);
            if (d < best_lat) { best_lat = d; ego_lane = li; }
        }

        for (std::size_t ti = 0; ti < triggers_.size(); ++ti) {
            if (trigger_fired_[ti]) continue;
            const auto& trig = triggers_[ti];
            bool cond = false;
            if (trig.trigger_kind == 0) {
                cond = player_road.s >= trig.trigger_value;
            } else if (trig.trigger_kind == 2) {
                cond = sim_time >= trig.trigger_value;
            } else if (trig.trigger_kind == 1 && p_speed > 5.0) {
                for (const auto& a : agents_) {
                    if (!a.active) continue;
                    const double ds = a.road_s - player_road.s;
                    const double closing = p_speed - a.speed;
                    if (ds > 5.0 && ds < 95.0 && closing > 0.5 && (ds - 4.3) / closing <= trig.trigger_value) {
                        cond = true;
                        break;
                    }
                }
            }
            if (!cond) continue;

            int target_idx = trig.actor_slot;
            if (target_idx < 0 || target_idx >= static_cast<int>(agents_.size()) || !agents_[target_idx].active) {
                target_idx = -1;
                double best_ds = 140.0;
                for (int i = 0; i < static_cast<int>(agents_.size()); ++i) {
                    const auto& a = agents_[i];
                    if (!a.active || !a.is_highway_driver || a.recovering) continue;
                    const double ds = a.road_s - player_road.s;
                    if (ds < 14.0 || ds > 130.0) continue;
                    const bool lane_ok = (trig.action_kind == 1)
                        ? (std::abs(a.lane - ego_lane) == 1)
                        : (trig.action_kind == 3 ? (a.lane != 1) : (a.lane == ego_lane));
                    if (lane_ok && ds < best_ds) {
                        best_ds = ds;
                        target_idx = i;
                    }
                }
                if (target_idx < 0) {
                    // 若严格车道未命中则放宽到前方最近任意活跃车辆
                    for (int i = 0; i < static_cast<int>(agents_.size()); ++i) {
                        const auto& a = agents_[i];
                        if (!a.active || !a.is_highway_driver || a.recovering) continue;
                        const double ds = a.road_s - player_road.s;
                        if (ds >= 14.0 && ds <= 130.0 && ds < best_ds) {
                            best_ds = ds;
                            target_idx = i;
                        }
                    }
                }
            }
            if (target_idx < 0) continue;

            auto& a = agents_[target_idx];
            const double dur = trig.duration_s > 0.2 ? trig.duration_s : 2.5;
            if (trig.action_kind == 0) {
                a.adv_brake_timer = dur;
            } else if (trig.action_kind == 1) {
                a.target_lane = ego_lane;
                a.phase = NpcAgent::Phase::Signal;
                a.elapsed = 0.72;
                a.signal = (ego_lane > a.lane) ? 1 : (ego_lane < a.lane ? -1 : 0);
            } else if (trig.action_kind == 2) {
                a.adv_stall_timer = dur;
                a.hazard_timer = std::max(a.hazard_timer, dur);
            } else if (trig.action_kind == 3) {
                const int mid = static_cast<int>(lanes_.size()) / 2;
                a.target_lane = mid;
                a.phase = NpcAgent::Phase::Signal;
                a.elapsed = 0.70;
                a.signal = (mid > a.lane) ? 1 : (mid < a.lane ? -1 : 0);
            }
            trigger_fired_[ti] = true;
        }
    }
    void step_adversarial_scenario(const GameRoadSample& player_road, double p_speed) {
        for (auto& a : agents_) {
            if (a.adv_brake_timer > 0.0) a.adv_brake_timer = std::max(0.0, a.adv_brake_timer - kDecisionDt);
            if (a.adv_stall_timer > 0.0) a.adv_stall_timer = std::max(0.0, a.adv_stall_timer - kDecisionDt);
            if (a.adv_cooldown > 0.0) a.adv_cooldown = std::max(0.0, a.adv_cooldown - kDecisionDt);
        }
        scenario_event_cd_ = std::max(0.0, scenario_event_cd_ - kDecisionDt);
        if (scenario_event_cd_ > 0.0 || p_speed < 10.0 || lanes_.size() < 2) return;

        int ego_lane = 0;
        double best_lat = std::numeric_limits<double>::infinity();
        for (int li = 0; li < static_cast<int>(lanes_.size()); ++li) {
            const double d = std::fabs(player_road.lateral - lanes_[li]);
            if (d < best_lat) { best_lat = d; ego_lane = li; }
        }

        const double roll = rng_unit(scenario_rng_);
        const double scale = scenario_intensity_;
        bool triggered = false;
        if (roll < 0.42) {
            // 同车道前车突发重刹
            int best_idx = -1;
            double best_ds = 90.0;
            for (int i = 0; i < static_cast<int>(agents_.size()); ++i) {
                const auto& a = agents_[i];
                if (!a.active || !a.is_highway_driver || a.recovering || a.adv_cooldown > 0.0) continue;
                if (a.lane != ego_lane) continue;
                const double ds = a.road_s - player_road.s;
                if (ds >= 26.0 && ds <= 78.0 && ds < best_ds) {
                    best_ds = ds;
                    best_idx = i;
                }
            }
            if (best_idx >= 0) {
                agents_[best_idx].adv_brake_timer = 1.6 + 0.7 * scale;
                agents_[best_idx].adv_cooldown = 14.0;
                triggered = true;
            }
        } else if (roll < 0.76) {
            // 相邻车道前车激进加塞切入自车车道
            int best_idx = -1;
            double best_ds = 70.0;
            for (int i = 0; i < static_cast<int>(agents_.size()); ++i) {
                const auto& a = agents_[i];
                if (!a.active || !a.is_highway_driver || a.recovering || a.adv_cooldown > 0.0) continue;
                if (a.phase != NpcAgent::Phase::Cruise || std::abs(a.lane - ego_lane) != 1) continue;
                const double ds = a.road_s - player_road.s;
                if (ds >= 24.0 && ds <= 64.0 && ds < best_ds) {
                    best_ds = ds;
                    best_idx = i;
                }
            }
            if (best_idx >= 0) {
                auto& a = agents_[best_idx];
                a.target_lane = ego_lane;
                a.phase = NpcAgent::Phase::Signal;
                a.elapsed = 0.65; // 短促打灯 0.35s 后切入
                a.signal = (ego_lane > a.lane) ? 1 : -1;
                a.adv_cooldown = 14.0;
                triggered = true;
            }
        } else {
            // 前方故障车开启双闪减速占道
            int best_idx = -1;
            double best_ds = 170.0;
            for (int i = 0; i < static_cast<int>(agents_.size()); ++i) {
                const auto& a = agents_[i];
                if (!a.active || !a.is_highway_driver || a.recovering || a.adv_cooldown > 0.0) continue;
                const double ds = a.road_s - player_road.s;
                if (ds >= 70.0 && ds <= 160.0 && ds < best_ds) {
                    best_ds = ds;
                    best_idx = i;
                }
            }
            if (best_idx >= 0) {
                auto& a = agents_[best_idx];
                a.adv_stall_timer = 8.0;
                a.hazard_timer = 8.0;
                a.adv_cooldown = 20.0;
                triggered = true;
            }
        }
        scenario_event_cd_ = triggered ? (5.8 - 2.6 * scale) : 1.0;
    }

    NpcVehicleSpec spec_{};
    NpcVehicleSpec racer_spec_{};
    std::vector<double> lanes_;
    std::vector<NpcAgent> agents_;
    std::vector<NpcAgent> racers_;
    std::vector<SensedCar> all_sensed_buf_;
    std::vector<SensedCar> others_buf_;
    std::vector<LaneReservation> reservations_buf_;
    int decision_tick_ = 0;
    int scenario_mode_ = 0;
    double scenario_intensity_ = 0.0;
    std::uint64_t scenario_rng_ = 0xA11CE5EEDULL;
    double scenario_event_cd_ = 2.5;
    std::vector<GameActorTrigger> triggers_;
    std::vector<bool> trigger_fired_;
    std::vector<GameSurfaceZone> closed_zones_;
};

} // namespace traffic_sim
} // namespace fast_solver
