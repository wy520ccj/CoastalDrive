#define FAST_GAME_ENGINE_BUILD
#include "fast_game_engine.hpp"
#include "fast_game_traffic.hpp"
#include "fast_roads.hpp"
#include <algorithm>
#include <cmath>
#include <cstddef>
#include <cstring>
#include <memory>
#include <numeric>
#include <vector>

namespace fast_solver {
namespace {

inline Quat quat_mul(const Quat& a, const Quat& b) {
    return {
        a[0]*b[0] - a[1]*b[1] - a[2]*b[2] - a[3]*b[3],
        a[0]*b[1] + a[1]*b[0] + a[2]*b[3] - a[3]*b[2],
        a[0]*b[2] - a[1]*b[3] + a[2]*b[0] + a[3]*b[1],
        a[0]*b[3] + a[1]*b[2] - a[2]*b[1] + a[3]*b[0],
    };
}

inline Quat quat_from_heading_pitch(double heading_deg, double pitch_deg) {
    const double hz = 0.5 * heading_deg * radians;
    const double hx = 0.5 * pitch_deg * radians;
    const Quat qz{std::cos(hz), 0., 0., std::sin(hz)};
    const Quat qx{std::cos(hx), std::sin(hx), 0., 0.};
    Quat q = quat_mul(qz, qx);
    const double n = std::sqrt(q[0]*q[0] + q[1]*q[1] + q[2]*q[2] + q[3]*q[3]);
    if (n > 0.) for (double& v : q) v /= n;
    return q;
}

inline void prepare_material(Material& material, const TireParams& p) {
    material.reference_load = p.tire_reference_load;
    material.peak_exponent = p.tire_peak_load_exponent;
    material.long_exponent = p.longitudinal_load_exponent;
    material.lateral_exponent = p.lateral_load_exponent;
    material.camber_exponent = p.camber_load_exponent;
    material.long_stiffness = p.longitudinal_stiffness;
    material.pacejka = p.pacejka;
    std::copy_n(p.lateral_stiffness, 2, material.lateral_stiffness);
    std::copy_n(p.camber_stiffness, 2, material.camber_stiffness);
    std::copy_n(p.tire_radial_stiffness, 4, material.radial_k);
    std::copy_n(p.tire_radial_damping, 4, material.radial_d);
    std::copy_n(p.p52, 11, material.p52);
}

inline void make_drivetrain(const Powertrain& drive, const Kinematics& k, UnsprungFixed& f) {
    const auto& p = drive.p;
    matvec<3, 3>(&k.rotation[0][0], p.engine_axis, f.engine_axis);
    matvec<3, 3>(&k.rotation[0][0], p.input_shaft_axis, f.shaft_axis);
    for (int j = 0; j < 3; ++j) {
        f.engine[3 + j] = -f.engine_axis[j];
        f.ports[0][3 + j] = f.shaft_axis[j] - f.engine_axis[j];
    }
    f.engine[10] = f.ports[0][10] = 1.;
    f.ports[0][11] = -1.;
    const double weights[3][4] = {
        {p.drive_weights[0], p.drive_weights[1], p.drive_weights[2], p.drive_weights[3]},
        {.5, .5, 0., 0.},
        {0., 0., .5, .5},
    };
    for (int i = 0; i < 4; ++i) {
        std::copy_n(f.axes[i], 3, f.ports[3 + i] + 3);
        f.ports[3 + i][12 + i] = 1.;
    }
    for (int i = 0; i < 3; ++i) {
        matvec<3, 3>(&k.rotation[0][0], p.downstream_axes[i], f.downstream_axes[i]);
        f.old_down[i] = drive.downstream_omega[i];
        f.downstream_inertias[i] = p.downstream_inertias[i];
    }
    for (int j = 0; j < 16; ++j) {
        for (int i = 0; i < 4; ++i) f.ports[2][j] += f.ratio * p.drive_weights[i] * f.ports[3 + i][j];
        f.ports[1][j] = (j == 11 ? 1. : j >= 3 && j < 6 ? -f.shaft_axis[j - 3] : 0.) - f.ports[2][j];
        f.ports[7][j] = f.ports[3][j] - f.ports[4][j];
        f.ports[8][j] = f.ports[5][j] - f.ports[6][j];
        f.ports[9][j] = .5 * (f.ports[3][j] + f.ports[4][j] - f.ports[5][j] - f.ports[6][j]);
        for (int i = 0; i < 3; ++i) {
            for (int wheel = 0; wheel < 4; ++wheel)
                f.downstream[i][j] += p.final_drive * weights[i][wheel] * f.ports[3 + wheel][j];
            if (j >= 3 && j < 6) f.downstream[i][j] += f.downstream_axes[i][j - 3];
        }
    }
}

inline bool port_response(UnsprungFixed& f) {
    double lower[16][16]{};
    for (int i = 0; i < 16; ++i) {
        for (int j = 0; j <= i; ++j) {
            double term = f.inertia[i][j];
            for (int k = 0; k < j; ++k) term -= lower[i][k] * lower[j][k];
            if (i == j && !(term > 0.)) return false;
            lower[i][j] = i == j ? std::sqrt(term) : term / lower[j][j];
        }
    }
    for (int port = 0; port < 10; ++port) {
        double projected[16];
        for (int i = 0; i < 16; ++i) {
            double term = f.ports[port][i];
            for (int j = 0; j < i; ++j) term -= lower[i][j] * projected[j];
            projected[i] = term / lower[i][i];
        }
        f.response[port] = dot_product<16>(projected, projected);
    }
    return true;
}

inline bool invert3x3(const double m[3][3], double inv[3][3]) {
    const double c00 = m[1][1]*m[2][2] - m[1][2]*m[2][1];
    const double c01 = -(m[1][0]*m[2][2] - m[1][2]*m[2][0]);
    const double c02 = m[1][0]*m[2][1] - m[1][1]*m[2][0];
    const double det = m[0][0]*c00 + m[0][1]*c01 + m[0][2]*c02;
    if (!(std::fabs(det) > 1e-12)) return false;
    const double idet = 1. / det;
    inv[0][0] = c00 * idet;
    inv[0][1] = -(m[0][1]*m[2][2] - m[0][2]*m[2][1]) * idet;
    inv[0][2] = (m[0][1]*m[1][2] - m[0][2]*m[1][1]) * idet;
    inv[1][0] = c01 * idet;
    inv[1][1] = (m[0][0]*m[2][2] - m[0][2]*m[2][0]) * idet;
    inv[1][2] = -(m[0][0]*m[1][2] - m[0][2]*m[1][0]) * idet;
    inv[2][0] = c02 * idet;
    inv[2][1] = -(m[0][0]*m[2][1] - m[0][1]*m[2][0]) * idet;
    inv[2][2] = (m[0][0]*m[1][1] - m[0][1]*m[1][0]) * idet;
    return true;
}

inline std::uint64_t next_rng(std::uint64_t& state) {
    state += 0x9E3779B97F4A7C15ULL;
    std::uint64_t z = state;
    z = (z ^ (z >> 30)) * 0xBF58476D1CE4E5B9ULL;
    z = (z ^ (z >> 27)) * 0x94D049BB133111EBULL;
    return z ^ (z >> 31);
}

inline double rng_uniform(std::uint64_t& state, double lo, double hi) {
    const double u = static_cast<double>(next_rng(state) >> 11) * (1.0 / 9007199254740992.0);
    return lo + (hi - lo) * u;
}

class FastGameWorld {
public:
    FastGameWorld(const VehicleParams& vehicle, const GameRoadDesc& road_desc, const GameWorldConfig& cfg)
        : v_(vehicle),
          road_(road_desc),
          cfg_(cfg),
          body_(vehicle.body),
          drive_(vehicle.powertrain),
          solver_(&GameRoad::contact_trampoline, &road_, vehicle.tire.geometry) {
        // Deep-copy suspension curves so they remain valid even if caller releases its buffers.
        for (int i = 0; i < 4; ++i) {
            copy_curve(vehicle.suspension.spring[i], v_.suspension.spring[i], curve_bufs_[i]);
            copy_curve(vehicle.suspension.damper[i], v_.suspension.damper[i], curve_bufs_[4 + i]);
            copy_curve(vehicle.suspension.force[i], v_.suspension.force[i], curve_bufs_[8 + i]);
        }
        prepare_material(material_, v_.tire);
        traffic_.setup_lanes(road_);
        reset(cfg);
    }

    void reset(const GameWorldConfig& cfg) {
        cfg_ = cfg;
        tick_ = 0;
        collisions_ = 0;
        last_rail_collision_tick_ = -120;
        last_car_collision_tick_ = -120;
        last_obstacle_collision_tick_ = -120;
        solver_substep_count_ = 0;
        solver_fail_count_ = 0;
        half_step_retry_count_ = 0;
        emergency_damped_count_ = 0;
        last_solver_status_ = 0;

        if (surface_zones_.empty() && try_restore_settled(cfg_)) {
            road_.reset_hints();
        } else {
            reset_player_pose(cfg_);
            if (surface_zones_.empty()) {
                store_settled(cfg_);
            }
        }
        init_traffic();
        observe();
    }

    void reset_with_seed(int road_seed, const GameWorldConfig& cfg, GameSnapshot* out_snap, float* out_obs) {
        if (road_.kind() == GameRoadKind::HighwayCurve) {
            road_.set_seed(road_seed);
        }
        reset(cfg);
        if (out_snap || out_obs) {
            GameSnapshot local_snap;
            GameSnapshot& target = out_snap ? *out_snap : local_snap;
            snapshot(target);
            if (out_obs) extract_rl_obs(target, out_obs);
        }
    }

    int step_batch(const Command* cmds, int count, GameSnapshot* out_snap, float* out_obs) {
        if (!cmds || count <= 0) return -1;
        for (int i = 0; i < count; ++i) {
            const int rc = step(cmds[i]);
            if (rc != 0) return rc;
        }
        if (out_snap || out_obs) {
            GameSnapshot local_snap;
            GameSnapshot& target = out_snap ? *out_snap : local_snap;
            snapshot(target);
            if (out_obs) extract_rl_obs(target, out_obs);
        }
        return 0;
    }

    double effective_asphalt_mu(double s, double lat) const {
        double mu = cfg_.asphalt_mu > 0. ? cfg_.asphalt_mu : 1.0;
        for (const auto& z : surface_zones_) {
            if (z.kind == 0 && s >= z.s_start && s <= z.s_end && lat >= z.lat_min && lat <= z.lat_max) {
                mu = z.mu;
            }
        }
        return mu;
    }

    void extract_rl_obs_ego(
        double ego_speed, double ego_ax, double ego_ay, double ego_yaw_rate, double ego_sideslip,
        double ego_steer, double ego_throttle, double ego_brake,
        bool ego_on_asphalt, bool ego_abs, bool ego_tcs, bool ego_esc,
        double ego_s, double ego_lat, double ego_hdg, double ego_grade_deg,
        int exclude_racer_index, bool include_player_as_neighbor,
        const GameSnapshot* player_snap,
        float out_obs[kRlObsDim]) const {
        static constexpr double kFrontRangeM = 180.0;
        static constexpr double kRearRangeM = 100.0;
        static constexpr double kLookahead[5] = {15.0, 35.0, 65.0, 100.0, 150.0};
        static constexpr double kCurvature[3] = {25.0, 70.0, 130.0};

        auto wrap_deg = [](double a) -> double {
            double x = std::fmod(a + 180.0, 360.0);
            if (x < 0.0) x += 360.0;
            return x - 180.0;
        };
        auto clip_f = [](double value, double limit = 5.0) -> float {
            if (!std::isfinite(value)) return 0.0f;
            if (value > limit) return static_cast<float>(limit);
            if (value < -limit) return static_cast<float>(-limit);
            return static_cast<float>(value);
        };

        std::memset(out_obs, 0, sizeof(float) * kRlObsDim);

        // [0..11] 自车运动学与电控
        out_obs[0] = clip_f(ego_speed / 50.0);
        out_obs[1] = clip_f(ego_ax / 10.0);
        out_obs[2] = clip_f(ego_ay / 12.0);
        out_obs[3] = clip_f(ego_yaw_rate / 1.5);
        out_obs[4] = clip_f(ego_sideslip / 0.35);
        out_obs[5] = clip_f(ego_steer, 1.0);
        out_obs[6] = clip_f(ego_throttle, 1.0);
        out_obs[7] = clip_f(ego_brake, 1.0);
        out_obs[8] = ego_on_asphalt ? 1.0f : 0.0f;
        out_obs[9] = ego_abs ? 1.0f : 0.0f;
        out_obs[10] = ego_tcs ? 1.0f : 0.0f;
        out_obs[11] = ego_esc ? 1.0f : 0.0f;

        // [12..27] 真实自适应路宽（兼容 2 车道盘山与 3 车道高速/都会）+ 几何前瞻 + 实时抓地系数
        const auto cur_sample = road_.sample_at(ego_s, 0.0);
        const double half_w = cur_sample.local_asphalt_half > 0.5
            ? cur_sample.local_asphalt_half
            : (road_.asphalt_half_width() > 0.5 ? road_.asphalt_half_width() : 6.75);
        const double road_hdg = cur_sample.heading;
        const double heading_err_rad = wrap_deg(ego_hdg - road_hdg) * radians;
        const double raw_grade_tan = std::tan(ego_grade_deg * radians);

        out_obs[12] = clip_f(ego_lat / half_w);
        out_obs[13] = clip_f((ego_lat + half_w) / 10.0);
        out_obs[14] = clip_f((half_w - ego_lat) / 10.0);
        out_obs[15] = clip_f(half_w / 7.0, 2.0);
        out_obs[16] = clip_f(heading_err_rad / 0.5);
        out_obs[17] = clip_f(raw_grade_tan / 0.15);

        for (int idx = 0; idx < 5; ++idx) {
            const double ahead_hdg = road_.heading_at(ego_s + kLookahead[idx]);
            const double delta_rad = wrap_deg(ahead_hdg - road_hdg) * radians;
            out_obs[18 + idx] = clip_f(delta_rad / 0.5);
        }
        for (int idx = 0; idx < 3; ++idx) {
            const double h_lo = road_.heading_at(ego_s + kCurvature[idx] - 10.0);
            const double h_hi = road_.heading_at(ego_s + kCurvature[idx] + 10.0);
            const double curvature = (wrap_deg(h_hi - h_lo) * radians) / 20.0;
            out_obs[23 + idx] = clip_f(curvature * 50.0);
        }
        const double ahead_grade_tan = std::tan(road_.sample_at(ego_s + 50.0, 0.0).grade * radians);
        out_obs[26] = clip_f(ahead_grade_tan / 0.15);
        out_obs[27] = clip_f(effective_asphalt_mu(ego_s, ego_lat), 2.0);

        // [28..43] 自车中心 4 方位邻车雷达：0=正前, 1=左前/左并排, 2=右前/右并排, 3=正后
        for (int slot = 0; slot < 4; ++slot) {
            out_obs[28 + slot * 4] = 1.0f;
        }
        double best_dist[4] = {kFrontRangeM + 1.0, kFrontRangeM + 1.0, kFrontRangeM + 1.0, kRearRangeM + 1.0};
        const bool is_closed = (road_.kind() == GameRoadKind::PolylineClosed) && (road_.total_length() > 1.0);
        const double road_len = road_.total_length();
        const double half_len = 0.5 * road_len;

        auto consider_neighbor = [&](double other_s, double other_lat, double other_speed, bool flag) {
            double ds = other_s - ego_s;
            if (is_closed) {
                if (ds > half_len) ds -= road_len;
                else if (ds < -half_len) ds += road_len;
            }
            const double d_lat = other_lat - ego_lat;
            const double rel_v = (other_speed - ego_speed) / 40.0;
            if (ds > 0.0 && ds <= kFrontRangeM && std::fabs(d_lat) < 2.2) {
                if (ds < best_dist[0]) {
                    best_dist[0] = ds;
                    out_obs[28] = clip_f(ds / kFrontRangeM, 1.0);
                    out_obs[29] = clip_f(rel_v);
                    out_obs[30] = clip_f(d_lat / 6.0);
                    out_obs[31] = flag ? 1.0f : 0.0f;
                }
            } else if (ds > -6.0 && ds <= kFrontRangeM && d_lat <= -2.2 && d_lat >= -6.5) {
                const double metric = std::max(0.0, ds);
                if (metric < best_dist[1]) {
                    best_dist[1] = metric;
                    out_obs[32] = clip_f(metric / kFrontRangeM, 1.0);
                    out_obs[33] = clip_f(rel_v);
                    out_obs[34] = clip_f(d_lat / 6.0);
                    out_obs[35] = flag ? 1.0f : 0.0f;
                }
            } else if (ds > -6.0 && ds <= kFrontRangeM && d_lat >= 2.2 && d_lat <= 6.5) {
                const double metric = std::max(0.0, ds);
                if (metric < best_dist[2]) {
                    best_dist[2] = metric;
                    out_obs[36] = clip_f(metric / kFrontRangeM, 1.0);
                    out_obs[37] = clip_f(rel_v);
                    out_obs[38] = clip_f(d_lat / 6.0);
                    out_obs[39] = flag ? 1.0f : 0.0f;
                }
            } else if (ds >= -kRearRangeM && ds <= 0.0 && std::fabs(d_lat) < 2.5) {
                const double gap = -ds;
                if (gap < best_dist[3]) {
                    best_dist[3] = gap;
                    out_obs[40] = clip_f(gap / kRearRangeM, 1.0);
                    out_obs[41] = clip_f(rel_v);
                    out_obs[42] = clip_f(d_lat / 6.0);
                    out_obs[43] = flag ? 1.0f : 0.0f;
                }
            }
        };

        // 1) 社会车流
        for (const auto& car : traffic_.agents()) {
            if (!car.active) continue;
            const bool braking = car.last_control.brake > 0.12 || car.hazard_timer > 0.0 || car.recovering;
            consider_neighbor(car.road_s, car.road_lat, car.speed, braking);
        }
        // 2) 同世界 AI 参赛车
        const auto& racers = traffic_.racers();
        for (int i = 0; i < static_cast<int>(racers.size()); ++i) {
            if (i == exclude_racer_index || !racers[static_cast<std::size_t>(i)].active) continue;
            const auto& r = racers[static_cast<std::size_t>(i)];
            consider_neighbor(r.road_s, r.road_lat, r.speed, r.last_control.brake > 0.12);
        }
        // 3) 玩家自车（当为 AI 参赛车提取观测时）
        if (include_player_as_neighbor && player_snap != nullptr) {
            consider_neighbor(player_snap->road_s, player_snap->road_lateral, player_snap->speed, player_snap->brake > 0.12);
        }
    }

    void extract_rl_obs(const GameSnapshot& snap, float out_obs[kRlObsDim]) const {
        extract_rl_obs_ego(
            snap.speed, snap.acceleration, snap.lateral_acceleration, snap.yaw_rate, snap.sideslip,
            snap.steering, snap.throttle, snap.brake,
            snap.on_asphalt != 0, snap.abs_active != 0, snap.tcs_active != 0, snap.esc_active != 0,
            snap.road_s, snap.road_lateral, snap.heading, snap.road_grade,
            -1, false, &snap, out_obs);
    }

    int extract_racer_obs(int racer_index, float out_obs[kRlObsDim]) const {
        GameSnapshot psnap;
        snapshot(psnap);
        if (racer_index < 0) {
            extract_rl_obs(psnap, out_obs);
            return 0;
        }
        const auto& racers = traffic_.racers();
        if (racer_index >= static_cast<int>(racers.size())) return -1;
        const auto& r = racers[static_cast<std::size_t>(racer_index)];
        extract_rl_obs_ego(
            r.speed, r.accel, r.last_ay, r.yaw_rate, r.last_sideslip,
            r.last_control.steering, r.last_control.throttle, r.last_control.brake,
            r.on_asphalt, false, false, false,
            r.road_s, r.road_lat, r.heading, r.road_grade,
            racer_index, true, &psnap, out_obs);
        return 0;
    }

    void set_ai_racers(const GameAiRacerSpawn* spawns, int count) {
        traffic_.set_racers(road_, spawns, count);
    }

    void set_ai_racer_controls(const GameAiRacerControl* controls, int count) {
        traffic_.set_racer_controls(controls, count);
    }

    int get_ai_racers(GameAiRacerState* out_states, int max_count) const {
        return traffic_.get_racer_states(out_states, max_count);
    }

    int recover_player(const GameWorldConfig& pose, bool check_traffic) {
        if (check_traffic && !traffic_.is_recovery_clear(
                pose.spawn_x, pose.spawn_y, pose.spawn_z, pose.spawn_heading_deg,
                cfg_.body_half_width, cfg_.body_half_length)) {
            return 1;
        }
        reset_player_pose(pose);
        observe();
        return 0;
    }

    int step(const Command& cmd) {
        impact_count_ = 0;
        step_player(cmd, true);

        const auto k_after = body_.read_kinematics();
        const Vec3 ref_pos = body_.reference_position(k_after);
        const GameRoadSample player_road = road_.project_3d(ref_pos[0], ref_pos[1], ref_pos[2], last_player_s_, has_player_s_);
        last_player_s_ = player_road.s;
        has_player_s_ = true;
        if (!crossing_actors_.empty()) {
            step_crossing_actors(player_road.s, ref_pos, k_after);
        }
        if (!static_obstacles_.empty()) {
            resolve_static_obstacles(ref_pos, k_after);
        }
        step_traffic(player_road, ref_pos, k_after);

        // Compute longitudinal/lateral accelerations in body frame.
        Vec3 dv;
        for (int j = 0; j < 3; ++j) dv[j] = (body_.linear_vel[j] - previous_velocity_[j]) / tick_dt;
        double local_a[3];
        matvec<3, 3, true>(&k_after.rotation[0][0], dv.data(), local_a);
        last_ax_ = local_a[1];
        last_ay_ = local_a[0];
        previous_velocity_ = body_.linear_vel;
        last_throttle_ = cmd.throttle;
        last_brake_ = cmd.brake;

        ++tick_;
        observe();
        return 0;
    }

    void snapshot_v1(GameSnapshot* out) const {
        GameSnapshot current;
        snapshot(current);
        std::memcpy(out, &current, offsetof(GameSnapshot, wheel_contact_point));
    }

    void snapshot(GameSnapshot& out) const {
        std::memset(&out, 0, sizeof(out));
        const auto k = body_.read_kinematics();
        const Vec3 ref_pos = body_.reference_position(k);
        const GameRoadSample road_s = road_.project_3d(ref_pos[0], ref_pos[1], ref_pos[2], last_player_s_, has_player_s_);

        out.tick = tick_;
        out.collisions = collisions_;
        out.impact_count = impact_count_;
        out.time = tick_ * tick_dt;
        out.origin_y = 0.;

        for (int j = 0; j < 3; ++j) {
            out.ref_position[j] = ref_pos[j];
            out.velocity[j] = body_.linear_vel[j];
            out.angular_velocity[j] = body_.angular_vel[j];
        }
        for (int j = 0; j < 4; ++j) out.ref_quaternion[j] = body_.quaternion[j];

        // Heading, pitch, roll matching Panda3D HPR convention.
        const double fx = k.rotation[0][1], fy = k.rotation[1][1], fz = k.rotation[2][1];
        const double rx = k.rotation[0][0], ry = k.rotation[1][0], rz = k.rotation[2][0];
        const double uz = k.rotation[2][2];
        out.heading = std::atan2(-fx, fy) / radians;
        out.pitch = std::asin(std::clamp(fz, -1., 1.)) / radians;
        out.roll = std::atan2(-rz, std::max(1e-9, std::hypot(rx, ry)) * (uz >= 0. ? 1. : -1.)) / radians;

        double local_v[3];
        matvec<3, 3, true>(&k.rotation[0][0], body_.linear_vel.data(), local_v);
        out.speed = local_v[1];
        out.acceleration = last_ax_;
        out.lateral_acceleration = last_ay_;
        out.yaw_rate = lab_dot(body_.angular_vel.data(), k.up);
        out.sideslip = std::fabs(local_v[1]) > 1. ? std::atan2(local_v[0], std::fabs(local_v[1])) / radians : 0.;
        out.steering = steering_.angle;
        out.throttle = last_throttle_;
        out.brake = last_brake_;
        out.rpm = drive_.rpm;
        out.gear = drive_.gear;
        out.engine_throttle = drive_.throttle;
        out.clutch = drive_.clutch;
        out.engine_omega = drive_.engine_omega;
        out.shaft_omega = drive_.shaft_omega;
        out.aero_drag = last_aero_drag_;
        out.rolling_drag = last_rolling_drag_;
        out.front_load = wheels_[0].load + wheels_[1].load;
        out.rear_load = wheels_[2].load + wheels_[3].load;
        out.road_s = road_s.s;
        out.road_lateral = road_s.lateral;
        out.road_grade = road_s.grade;
        out.grade_force = -v_.body.mass * gravity * std::sin(road_s.grade * radians);
        out.engine_torque = engine_torque_;
        out.clutch_torque = port_torques_[0];
        out.drive_torque = drive_torque_;
        out.shift_phase = drive_.phase;

        bool all_asphalt = true;
        bool any_abs = false;
        for (int i = 0; i < 4; ++i) {
            const auto& w = wheels_[i];
            for (int j = 0; j < 3; ++j) out.wheel_pos[i][j] = body_.centers[i][j];
            out.wheel_steering[i] = w.steering;
            out.wheel_rotation[i] = w.rotation;
            out.wheel_omega[i] = w.omega;
            out.wheel_vx[i] = w.longitudinal_speed;
            out.wheel_vy[i] = w.lateral_speed;
            out.wheel_fx[i] = w.fx;
            out.wheel_fy[i] = w.fy;
            out.wheel_normal_load[i] = w.load;
            out.wheel_compression[i] = k.q[i] + v_.body.unsprung_reference[i];
            out.wheel_kappa[i] = std::isfinite(w.kappa) ? w.kappa : 0.;
            out.wheel_alpha[i] = std::isfinite(w.alpha) ? w.alpha : 0.;
            out.wheel_in_contact[i] = w.contact.surface >= 0. ? 1. : 0.;
            if (w.contact.surface >= 0.) {
                std::copy_n(w.contact.point, 3, out.wheel_contact_point[i]);
                std::copy_n(w.contact.normal, 3, out.wheel_contact_normal[i]);
            } else {
                std::fill_n(out.wheel_contact_point[i], 3, NAN);
                std::fill_n(out.wheel_contact_normal[i], 3, NAN);
            }
            out.wheel_suspension_force[i] = w.suspension_force;
            out.wheel_asphalt[i] = wheel_asphalt_[i] ? 1. : 0.;
            if (!wheel_asphalt_[i]) all_asphalt = false;
            out.wheel_brake_pressure[i] = brakes_.pressure[i];
            out.wheel_abs_active[i] = brakes_.active[i] ? 1. : 0.;
            if (brakes_.active[i]) any_abs = true;
        }
        out.on_asphalt = all_asphalt ? 1 : 0;
        out.abs_active = any_abs ? 1 : 0;
        out.tcs_active = traction_.active ? 1 : 0;
        out.esc_active = esc_active_ ? 1 : 0;
        out.traction_limited = (traction_.active || any_abs) ? 1 : 0;

        for (int i = 0; i < impact_count_; ++i) out.impacts[i] = impacts_[i];

        traffic_.write_snapshot(out.traffic, out.traffic_count);
        out.solver_substep_count = solver_substep_count_;
        out.solver_fail_count = solver_fail_count_;
        out.half_step_retry_count = half_step_retry_count_;
        out.emergency_damped_count = emergency_damped_count_;
        out.last_solver_status = last_solver_status_;
    }

    void set_traffic_scenario(int mode, double intensity) {
        traffic_.set_scenario(mode, intensity, cfg_.traffic_seed);
    }

    void set_obstacles(const GameStaticObstacle* items, int count) {
        static_obstacles_.clear();
        if (!items || count <= 0) return;
        const int n = std::min(count, kMaxStaticObstacles);
        static_obstacles_.assign(items, items + n);
    }

    void set_surface_zones(const GameSurfaceZone* items, int count) {
        surface_zones_.clear();
        settled_cache_.clear();
        if (items && count > 0) {
            const int n = std::min(count, kMaxSurfaceZones);
            surface_zones_.assign(items, items + n);
        }
        traffic_.set_closed_zones(surface_zones_);
    }

    void set_actor_triggers(const GameActorTrigger* items, int count) {
        traffic_.set_actor_triggers(items, count);
    }

    void set_crossing_actors(const GameCrossingActor* items, int count) {
        crossing_actors_.clear();
        crossing_states_.clear();
        if (!items || count <= 0) return;
        const int n = std::min(count, kMaxCrossingActors);
        crossing_actors_.assign(items, items + n);
        crossing_states_.resize(n);
        for (int i = 0; i < n; ++i) {
            const auto& ca = crossing_actors_[i];
            auto& st = crossing_states_[i];
            const auto sp = road_.sample_at(ca.s_station, ca.d_start);
            st.active = 1;
            st.triggered = 0;
            st.kind = ca.kind;
            st.x = sp.x;
            st.y = sp.y;
            st.z = sp.z;
            st.vx = 0.;
            st.vy = 0.;
            const double dir_sign = (ca.d_end >= ca.d_start) ? 1. : -1.;
            st.heading_deg = sp.heading - dir_sign * 90.;
            st.s = ca.s_station;
            st.d = ca.d_start;
            st.half_width = ca.half_width;
            st.half_length = ca.half_length;
            st.height = ca.height;
        }
    }

    int get_crossing_actors(GameCrossingState* out_states, int max_count) const {
        if (!out_states || max_count <= 0) return 0;
        const int n = std::min(max_count, static_cast<int>(crossing_states_.size()));
        for (int i = 0; i < n; ++i) out_states[i] = crossing_states_[i];
        return n;
    }

    void set_road_profile(const double* bank_deg, const double* asphalt_half_widths, int count) {
        road_.set_profile(bank_deg, asphalt_half_widths, count);
        has_player_s_ = false;
    }

private:
    struct CurveBuffer {
        std::vector<double> q, x, m, sq, cb;
    };

    struct SettledKey {
        int road_seed = 0;
        double spawn_x = 0., spawn_y = 0., spawn_z = 0.;
        double spawn_heading_deg = 0., spawn_pitch_deg = 0.;
        double asphalt_mu = 1., grass_mu = 0.65, grass_rolling_scale = 3.0;
        int abs_enabled = 0, tcs_enabled = 0, esc_enabled = 0, settle_on_create = 0;
        bool operator==(const SettledKey& o) const {
            return road_seed == o.road_seed &&
                   spawn_x == o.spawn_x && spawn_y == o.spawn_y && spawn_z == o.spawn_z &&
                   spawn_heading_deg == o.spawn_heading_deg && spawn_pitch_deg == o.spawn_pitch_deg &&
                   asphalt_mu == o.asphalt_mu && grass_mu == o.grass_mu &&
                   grass_rolling_scale == o.grass_rolling_scale &&
                   abs_enabled == o.abs_enabled && tcs_enabled == o.tcs_enabled &&
                   esc_enabled == o.esc_enabled && settle_on_create == o.settle_on_create;
        }
    };

    struct SettledEntry {
        SettledKey key;
        RigidBody body;
        Powertrain drive;
        SteeringRack steering;
        Brakes brakes;
        Traction traction;
        Stability stability;
        WheelState wheels[4];
        std::array<double, 10> port_torques;
        double engine_torque = 0., drive_torque = 0.;
        bool wheel_asphalt[4]{true, true, true, true};
        bool pending = false, esc_active = false;
        Vec3 previous_velocity{};
        double last_throttle = 0., last_brake = 0., last_aero_drag = 0., last_rolling_drag = 0.;
        double last_ax = 0., last_ay = 0., observed_yaw = 0., observed_beta = 0.;
        int solver_fail_count = 0, half_step_retry_count = 0, emergency_damped_count = 0, last_solver_status = 0;
    };

    SettledKey make_settled_key(const GameWorldConfig& c) const {
        return {
            road_.seed(),
            c.spawn_x, c.spawn_y, c.spawn_z,
            c.spawn_heading_deg, c.spawn_pitch_deg,
            c.asphalt_mu, c.grass_mu, c.grass_rolling_scale,
            c.abs_enabled, c.tcs_enabled, c.esc_enabled, c.settle_on_create,
        };
    }

    bool try_restore_settled(const GameWorldConfig& c) {
        const SettledKey key = make_settled_key(c);
        for (const auto& e : settled_cache_) {
            if (e.key == key) {
                body_ = e.body;
                drive_ = e.drive;
                steering_ = e.steering;
                brakes_ = e.brakes;
                traction_ = e.traction;
                stability_ = e.stability;
                std::copy_n(e.wheels, 4, wheels_);
                port_torques_ = e.port_torques;
                engine_torque_ = e.engine_torque;
                drive_torque_ = e.drive_torque;
                std::copy_n(e.wheel_asphalt, 4, wheel_asphalt_);
                pending_ = e.pending;
                esc_active_ = e.esc_active;
                previous_velocity_ = e.previous_velocity;
                last_throttle_ = e.last_throttle;
                last_brake_ = e.last_brake;
                last_aero_drag_ = e.last_aero_drag;
                last_rolling_drag_ = e.last_rolling_drag;
                last_ax_ = e.last_ax;
                last_ay_ = e.last_ay;
                observed_yaw_ = e.observed_yaw;
                observed_beta_ = e.observed_beta;
                solver_fail_count_ = e.solver_fail_count;
                half_step_retry_count_ = e.half_step_retry_count;
                emergency_damped_count_ = e.emergency_damped_count;
                last_solver_status_ = e.last_solver_status;
                impact_count_ = 0;
                seed_valid_ = inv_valid_ = false;
                return true;
            }
        }
        return false;
    }

    void store_settled(const GameWorldConfig& c) {
        static constexpr std::size_t kMaxSettledEntries = 128;
        if (settled_cache_.size() >= kMaxSettledEntries) {
            settled_cache_.erase(settled_cache_.begin());
        }
        SettledEntry e{
            make_settled_key(c),
            body_, drive_, steering_, brakes_, traction_, stability_,
            {wheels_[0], wheels_[1], wheels_[2], wheels_[3]},
            port_torques_,
            engine_torque_, drive_torque_,
            {wheel_asphalt_[0], wheel_asphalt_[1], wheel_asphalt_[2], wheel_asphalt_[3]},
            pending_, esc_active_,
            previous_velocity_,
            last_throttle_, last_brake_, last_aero_drag_, last_rolling_drag_,
            last_ax_, last_ay_, observed_yaw_, observed_beta_,
            solver_fail_count_, half_step_retry_count_, emergency_damped_count_, last_solver_status_,
        };
        settled_cache_.push_back(std::move(e));
    }

    static void copy_curve(const LabNormalCurve& src, LabNormalCurve& dst, CurveBuffer& buf) {
        dst = src;
        if (src.count <= 0) return;
        const int n = src.count;
        buf.q.assign(src.q, src.q + n);
        buf.x.assign(src.x, src.x + n);
        buf.m.assign(src.m, src.m + n);
        buf.sq.assign(src.square, src.square + std::max(0, n - 1));
        buf.cb.assign(src.cubic, src.cubic + std::max(0, n - 1));
        dst.q = buf.q.data();
        dst.x = buf.x.data();
        dst.m = buf.m.data();
        dst.square = buf.sq.data();
        dst.cubic = buf.cb.data();
    }

    void reset_player_pose(const GameWorldConfig& pose) {
        body_ = RigidBody(v_.body);
        drive_ = Powertrain(v_.powertrain);
        steering_ = SteeringRack{};
        brakes_ = Brakes{};
        traction_ = Traction{};
        stability_ = Stability{};
        for (auto& w : wheels_) {
            w = WheelState{};
            w.radius = v_.tire.geometry.radius;
        }
        pending_ = esc_active_ = false;
        port_torques_.fill(0.);
        engine_torque_ = drive_torque_ = 0.;
        seed_valid_ = inv_valid_ = false;
        impact_count_ = 0;
        last_throttle_ = last_brake_ = last_aero_drag_ = last_rolling_drag_ = 0.;
        last_ax_ = last_ay_ = 0.;
        observed_yaw_ = observed_beta_ = 0.;

        place_body(pose.spawn_x, pose.spawn_y, pose.spawn_z, pose.spawn_heading_deg, pose.spawn_pitch_deg);
        observe();
        if (pose.settle_on_create) settle_on_road();
        previous_velocity_ = body_.linear_vel;
    }

    void place_body(double ref_x, double ref_y, double ref_z, double heading_deg, double pitch_deg) {
        road_.reset_hints();
        has_player_s_ = false;
        body_.quaternion = quat_from_heading_pitch(heading_deg, pitch_deg);
        double R[3][3];
        body_.rotation(R);
        double part_world[3];
        matvec<3, 3>(&R[0][0], v_.body.partition_center, part_world);
        body_.position = {ref_x + part_world[0], ref_y + part_world[1], ref_z + part_world[2]};
        body_.linear_vel = {0., 0., 0.};
        body_.angular_vel = {0., 0., 0.};
        for (int i = 0; i < 4; ++i) {
            double local_hub[3] = {
                v_.body.wheel_arms[i][0],
                v_.body.wheel_arms[i][1],
                v_.body.wheel_arms[i][2] - v_.body.unsprung_reference[i],
            };
            double world_off[3];
            matvec<3, 3>(&R[0][0], local_hub, world_off);
            for (int j = 0; j < 3; ++j) {
                body_.centers[i][j] = body_.position[j] + world_off[j];
                body_.speeds[i][j] = 0.;
            }
        }
    }

    void settle_on_road() {
        Command hold{};
        hold.brake = 1.;
        hold.gear = 1;
        hold.clutch = 0.;
        hold.direction = 1;
        int quiet = 0;
        for (int i = 0; i < 180; ++i) {
            step_player_only(hold);
            if (body_.settled()) {
                if (++quiet >= 12) break;
            } else {
                quiet = 0;
            }
        }
        hold.brake = 0.;
        const int release = std::max(1, static_cast<int>(std::ceil(8. * v_.braking.response_time / tick_dt)));
        for (int i = 0; i < release; ++i) step_player_only(hold);
        brakes_.pressure.fill(0.);

        // 松刹后清除残余爬行速度。
        pending_ = false;
        body_.linear_vel = {0., 0., 0.};
        body_.angular_vel = {0., 0., 0.};
        for (int i = 0; i < 4; ++i) {
            for (int j = 0; j < 3; ++j) body_.speeds[i][j] = 0.;
            wheels_[i].omega = 0.;
            wheels_[i].feedback_omega = 0.;
            wheels_[i].rotation = 0.;
        }
        drive_.shaft_omega = 0.;
        for (double& d : drive_.downstream_omega) d = 0.;
        seed_valid_ = inv_valid_ = false;
    }

    void step_player_only(const Command& cmd) {
        step_player(cmd, false);
        observe();
    }

    void step_player(const Command& cmd, bool driving) {
        const auto k = body_.read_kinematics();
        steering_.advance(cmd.steering, tick_dt, v_.steering);
        Wheels target = wheel_angles(steering_.angle, v_.steering);
        Wheels requests = cmd.has_wheel_brakes ? cmd.wheel_brakes
                                              : Wheels{cmd.brake, cmd.brake, cmd.brake, cmd.brake};
        if (driving && cfg_.tcs_enabled) {
            traction_.advance(v_, wheels_, cmd.throttle, drive_.gear, requests, pending_);
        }
        const Wheels before_esc = requests;
        stability_.advance(v_, driving && cfg_.esc_enabled != 0, body_, k, wheels_, steering_.angle, requests);
        esc_active_ = stability_.scale < 0.999 || requests != before_esc;

        double compression[4], local_v[3];
        for (int i = 0; i < 4; ++i) compression[i] = k.q[i] + v_.body.unsprung_reference[i];
        Wheels inclination{};
        wheel_kinematics(v_.steering, steering_.angle, compression, target, inclination);
        double driven = 0.;
        for (int i = 0; i < 4; ++i) {
            const auto axis = mechanical_axis(k, target[i]);
            driven += v_.powertrain.drive_weights[i] * (wheels_[i].omega + lab_dot(body_.angular_vel.data(), axis.data()));
        }
        drive_.observe(body_, k);
        matvec<3, 3, true>(&k.rotation[0][0], body_.linear_vel.data(), local_v);
        drive_.prepare(local_v[1], driven, cmd, std::fmin(traction_.scale, stability_.scale));
        brakes_.advance(v_.braking, driving && cfg_.abs_enabled != 0, requests, wheels_, tick_dt);

        const int nsub = std::max(1, static_cast<int>(std::llround(v_.tire_substeps)));
        const double sub_dt = tick_dt / nsub;
        const Wheels start{wheels_[0].steering, wheels_[1].steering, wheels_[2].steering, wheels_[3].steering};
        for (int s = 0; s < nsub; ++s) {
            Wheels angles = target;
            if (nsub > 1) {
                for (int j = 0; j < 2; ++j) angles[j] = start[j] + (target[j] - start[j]) * (s + 1) / nsub;
            }
            if (driving) ++solver_substep_count_;
            advance_substep(angles, sub_dt);
            if (driving) resolve_guardrails_and_ground();
        }
    }

    void advance_substep(const Wheels& angles, double dt) {
        const RigidBody saved_body = body_;
        const Powertrain saved_drive = drive_;
        WheelState saved_wheels[4];
        std::copy_n(wheels_, 4, saved_wheels);
        const auto saved_ports = port_torques_;
        const double saved_engine_torque = engine_torque_, saved_drive_torque = drive_torque_;
        const bool saved_pending = pending_;
        const double saved_aero = last_aero_drag_, saved_rolling = last_rolling_drag_;
        const auto restore = [&] {
            body_ = saved_body;
            drive_ = saved_drive;
            std::copy_n(saved_wheels, 4, wheels_);
            port_torques_ = saved_ports;
            engine_torque_ = saved_engine_torque;
            drive_torque_ = saved_drive_torque;
            pending_ = saved_pending;
            last_aero_drag_ = saved_aero;
            last_rolling_drag_ = saved_rolling;
            seed_valid_ = inv_valid_ = false;
        };

        const int status = substep(angles, dt);
        if (status == 0) return;
        ++solver_fail_count_;
        last_solver_status_ = status;
        ++half_step_retry_count_;
        restore();
        Wheels midpoint;
        for (int i = 0; i < 4; ++i) midpoint[i] = std::midpoint(wheels_[i].steering, angles[i]);
        int half_status = substep(midpoint, 0.5 * dt);
        if (half_status == 0) {
            seed_valid_ = inv_valid_ = false;
            half_status = substep(angles, 0.5 * dt);
        }
        if (half_status == 0) return;
        last_solver_status_ = half_status;
        ++emergency_damped_count_;
        restore();
        emergency_damped_step(dt);
    }

    void read_state(const Kinematics& k, State& state) const {
        for (int j = 0; j < 3; ++j) {
            state[j] = body_.linear_vel[j];
            state[3 + j] = body_.angular_vel[j];
        }
        for (int i = 0; i < 4; ++i) state[6 + i] = k.relative[i];
        state[10] = drive_.engine_omega;
        state[11] = drive_.shaft_omega;
        std::copy(port_torques_.begin(), port_torques_.end(), state.begin() + 24);
        for (int i = 0; i < 4; ++i) {
            state[12 + i] = wheels_[i].omega;
            state[16 + 2 * i] = wheels_[i].fx;
            state[17 + 2 * i] = wheels_[i].fy;
        }
    }

    WheelMaterial current_wheel_material() {
        road_.update_wheel_planes(body_.centers, wheel_asphalt_);
        WheelMaterial wm{};
        const double mu_asphalt = cfg_.asphalt_mu > 0. ? cfg_.asphalt_mu : 1.0;
        const double mu_grass = cfg_.grass_mu > 0. ? cfg_.grass_mu : 0.65;
        const double grass_roll = cfg_.grass_rolling_scale > 0. ? cfg_.grass_rolling_scale : 3.0;
        for (int i = 0; i < 4; ++i) {
            const bool on_a = wheel_asphalt_[i];
            double wheel_mu = on_a ? mu_asphalt : mu_grass;
            if (!surface_zones_.empty()) {
                const auto ws = road_.project_3d(body_.centers[i][0], body_.centers[i][1], body_.centers[i][2], last_player_s_, has_player_s_);
                for (const auto& z : surface_zones_) {
                    if (z.kind == 0 && ws.s >= z.s_start && ws.s <= z.s_end &&
                        ws.lateral >= z.lat_min && ws.lateral <= z.lat_max) {
                        wheel_mu = std::clamp(z.mu, 0.12, 1.4);
                        break;
                    }
                }
            }
            wm.mu[i] = wheel_mu;
            wm.rolling[i] = v_.tire.rolling_coefficient * (on_a ? 1.0 : grass_roll);
        }
        wm.split = false;
        wm.boundary = 0.;
        wm.right_mu = mu_asphalt;
        return wm;
    }

    void observe() {
        const auto k = body_.read_kinematics();
        drive_.observe(body_, k);
        const auto wm = current_wheel_material();
        for (int i = 0; i < 4; ++i) {
            auto& w = wheels_[i];
            const auto axis = mechanical_axis(k, w.steering);
            w.contact = solver_.road_contact(body_.centers[i], axis.data(), i);
            const auto frame = contact_frame(w.contact, body_.centers[i], axis.data(), k.up, v_.tire.geometry);
            const double rel = w.omega + lab_dot(body_.angular_vel.data(), axis.data());
            Vec3 offset = frame.offset, angular = body_.angular_vel;
            for (int j = 0; j < 3; ++j) {
                offset[j] -= w.trail * frame.tangent[j];
                if (pending_) angular[j] += w.steering_angular[j];
            }
            auto surface_speed = [&](const Vec3& arm, const Vec3& direction) {
                Vec3 velocity = cross3(angular.data(), arm.data());
                const auto spin = cross3(axis.data(), arm.data());
                for (int j = 0; j < 3; ++j) velocity[j] = (body_.speeds[i][j] + velocity[j]) - rel * spin[j];
                return lab_dot(velocity.data(), direction.data());
            };
            const double sx = surface_speed(frame.offset, frame.tangent);
            const double sy = surface_speed(offset, frame.lateral);
            w.radius = lab_dot(axis.data(), cross3(frame.offset.data(), frame.tangent.data()).data());
            w.longitudinal_speed = sx + w.radius * w.omega;
            w.lateral_speed = sy;
            w.sample_support = w.contact.surface >= 0. && w.load > 0.;
            const double denom = std::fmax(std::fabs(w.longitudinal_speed), v_.tire.slip_speed);
            w.relative_omega = rel;
            w.sample_tick = tick_;
            w.kappa = w.sample_support ? -sx / denom : NAN;
            w.alpha = w.sample_support ? std::atan2(sy, denom) : NAN;
            UnsprungConfiguration geom{};
            tire_material(material_, i, w.sample_support ? w.load : 0., geom, wm.mu[i]);
            w.grip = geom.parameters[i][0];
        }
    }

    int substep(Wheels angles, double dt) {
        const int ids[1] = {0};
        const auto k = body_.read_kinematics();
        const auto wm = current_wheel_material();
        State state{}, scale{}, rows{};
        read_state(k, state);
        MotionConfig motion{};
        motion.dt = dt;
        for (int i = 0; i < 4; ++i) motion.compression[i] = k.q[i] + v_.body.unsprung_reference[i];
        Wheels inclination{};
        Wheels turn = angles;
        wheel_kinematics(v_.steering, steering_.angle, motion.compression, turn, inclination);
        if (v_.steering.suspension_kc_enabled) {
            for (int i = 0; i < 2; ++i) {
                inclination[i] += v_.steering.camber_steer_gain * (angles[i] - turn[i]) * radians;
                angles[2 + i] = turn[2 + i];
            }
        }
        Mechanics mechanics;
        if (!fast_assemble_mechanics(v_.body.sprung_mass, v_.body.wheel_masses, v_.body.wheel_arms,
                                     &v_.body.inertia[0][0], &k.rotation[0][0], k.q, state.data(), &mechanics)) {
            return -2;
        }
        std::memcpy(motion.centers, body_.centers, sizeof(motion.centers));
        std::memcpy(motion.position, body_.position.data(), sizeof(motion.position));
        std::memcpy(motion.guide, k.up, sizeof(motion.guide));
        std::memcpy(motion.jacobians, mechanics.jacobians, sizeof(motion.jacobians));
        body_.velocity_bias(k, dt, motion.bias);

        UnsprungFixed f{};
        f.dt = dt;
        f.ratio = drive_.mechanical_ratio();
        f.synchronizing = drive_.phase == Powertrain::synchronizing;
        f.body_gyro = true;
        f.share = v_.powertrain.front_drive_share;
        f.final_drive = v_.powertrain.final_drive;
        f.efficiency = v_.powertrain.drivetrain_efficiency;
        f.clutch = drive_.capacity();
        f.sync_capacity = v_.powertrain.synchronizer_capacity;
        f.engine_torque = drive_.engine_torque_request;
        f.engine_drag = drive_.engine_drag_coefficient;
        f.engine_inertia = v_.powertrain.engine_inertia;
        f.shaft_inertia = v_.powertrain.input_shaft_inertia;
        f.wheel_inertia = v_.powertrain.wheel_inertia;
        f.rolling_speed = v_.tire.rolling_transition_speed;
        f.slip_speed = v_.tire.slip_speed;
        f.stiffness = v_.tire.tire_contact_stiffness;
        f.damping = v_.tire.tire_contact_damping;
        f.shape = v_.tire.tire_shape;
        f.curvature = v_.tire.tire_curvature;
        std::memcpy(f.arms, mechanics.arms, sizeof(f.arms));
        std::memcpy(f.guides, mechanics.guides, sizeof(f.guides));
        std::memcpy(f.world_inertia, mechanics.inertia, sizeof(f.world_inertia));
        std::memcpy(f.start_angular, body_.angular_vel.data(), sizeof(f.start_angular));
        std::memcpy(f.capacity, v_.powertrain.differential_capacity, sizeof(f.capacity));
        std::memcpy(f.bias, v_.powertrain.axle_torque_bias_ratios, sizeof(f.bias));
        std::memcpy(f.viscosity, v_.powertrain.differential_damping, sizeof(f.viscosity));
        for (int i = 0; i < 4; ++i) {
            const auto axis = mechanical_axis(k, angles[i]);
            std::copy_n(axis.data(), 3, f.axes[i]);
            const double share = i < 2 ? v_.braking.front_brake_share : 1. - v_.braking.front_brake_share;
            f.brakes[i] = v_.braking.brake_torque * share / 2. * brakes_.pressure[i];
        }
        make_drivetrain(drive_, k, f);

        for (int i = 0; i < 10; ++i) std::copy_n(mechanics.mass[i], 10, f.inertia[i]);
        f.inertia[10][10] = f.engine_inertia;
        f.inertia[11][11] = f.shaft_inertia;
        for (int i = 12; i < 16; ++i) f.inertia[i][i] = f.wheel_inertia;
        for (int i = 0; i < 16; ++i) {
            f.momentum[i] = unsprung_dot(f.inertia[i], state.data(), 16);
            for (int r = 0; r < 3; ++r)
                f.momentum[i] += f.downstream[r][i] * (f.downstream_inertias[r] * f.old_down[r]);
            for (int j = 0; j < 16; ++j)
                for (int r = 0; r < 3; ++r)
                    f.inertia[i][j] += f.downstream[r][i] * (f.downstream_inertias[r] * f.downstream[r][j]);
        }
        if (!port_response(f)) return -2;

        Vec3 relative_air;
        for (int j = 0; j < 3; ++j) relative_air[j] = body_.linear_vel[j] - v_.wind[j];
        const double drag = v_.aerodynamic_factor * norm3(relative_air.data());
        for (int j = 0; j < 3; ++j) f.known[j] = -drag * relative_air[j];
        last_aero_drag_ = norm3(f.known);
        f.known[2] -= v_.body.sprung_mass * gravity;
        std::memcpy(material_.arms, f.arms, sizeof(material_.arms));
        std::memcpy(material_.guides, f.guides, sizeof(material_.guides));
        std::memcpy(material_.brakes, f.ports + 3, sizeof(material_.brakes));
        std::memcpy(motion.axes, f.axes, sizeof(motion.axes));

        for (int i = 0; i < 4; ++i) {
            const auto& wheel = wheels_[i];
            const double mass = v_.body.wheel_masses[i];
            f.wheel_known[i][2] = -mass * gravity;
            for (int j = 0; j < 10; ++j) {
                double corr = 0.;
                for (int a = 0; a < 3; ++a)
                    corr += mechanics.jacobians[i][a][j] *
                            (mass * (body_.speeds[i][a] - mechanics.wheel_velocity[i][a] - motion.bias[i][a]));
                f.momentum[j] += corr;
                f.known[j] += mechanics.jacobians[i][2][j] * f.wheel_known[i][2];
            }
            const auto old_axis = mechanical_axis(k, wheel.steering);
            const auto hit = solver_.road_contact(body_.centers[i], f.axes[i], i);
            const auto initial = solver_.road_contact(body_.centers[i], old_axis.data(), i + 4);
            material_.target_deflection[i] = deflection(hit, v_.tire.geometry);
            material_.initial_deflection[i] = material_.previous_deflection[i] = deflection(initial, v_.tire.geometry);
            material_.target_body[i] = hit.plane && hit.surface >= 0. ? ids[0] : -1.;
            material_.target_offset[i] = hit.offset;
            std::copy_n(hit.normal, 3, material_.target_normal[i]);
            for (int j = 0; j < 3; ++j) material_.steering[i][j] = -(angles[i] - wheel.steering) * radians / dt * k.up[j];
            const auto steer_torque = cross3(material_.steering[i], f.axes[i]);
            for (int j = 0; j < 3; ++j) f.known[3 + j] += f.wheel_inertia * wheel.omega * steer_torque[j];
            std::copy_n(wheel.deformation.data(), 3, material_.deformation[i]);

            const double old_load = wheel.road_support && hit.surface >= 0. ? wheel.load : 0.;
            UnsprungConfiguration old{};
            tire_material(material_, i, old_load, old, wm.mu[i]);
            const double gamma = inclination[i];
            const double cg = old_load > 0. && gamma != 0.
                ? material_.camber_stiffness[i / 2] * std::pow(old_load / material_.reference_load, material_.camber_exponent) *
                  std::fmin(1., std::fabs(wheel.longitudinal_speed) / f.slip_speed)
                : 0.;
            const auto& p = old.parameters[i];
            material_.trails[i] = brush_trail(v_.tire, wheel, p[0], p[1], p[2], cg, gamma);

            const auto frame = contact_frame(hit, body_.centers[i], f.axes[i], k.up, v_.tire.geometry);
            double row[16]{}, steer_vel;
            const double radius = tangent_port(material_, i, f.axes[i], frame.tangent.data(), frame.offset.data(), row, steer_vel);
            const double wheel_speed = radius * wheel.omega;
            const double vx = unsprung_dot(row, state.data(), 16) + wheel_speed;
            f.rolling[i] = std::fmax(std::fabs(vx), std::fabs(wheel_speed)) >= v_.tire.static_contact_speed;
            material_.camber_factor[i] = f.rolling[i] && gamma != 0.
                ? std::sin(gamma) * std::fmin(1., std::fabs(vx + steer_vel + guide_component(motion.bias[i], frame.tangent.data())) / f.slip_speed)
                : 0.;
        }

        for (int i = 0; i < 34; ++i) {
            scale[i] = i < 10 ? 1. : i < 16 ? 100. : i < 24 ? 1000. : 100.;
            rows[i] = i < 16 ? std::fmax(f.inertia[i][i] * scale[i], 1.) : scale[i];
        }
        const bool seed_match = seed_valid_ && seed_dt_ == dt && seed_ratio_ == f.ratio &&
                                seed_sync_ == static_cast<bool>(f.synchronizing);
        const Matrix* seed = seed_match ? &jacobian_ : nullptr;
        bool use_inv = seed_match && inv_valid_;
        JointOutput output;
        SolveResult result{};
        const double loss_transition = std::fabs(f.ratio) * v_.tire.static_contact_speed / v_.tire.geometry.radius;
        const int status = solver_.solve(f, motion, ids, v_.suspension, material_, scale.data(), rows.data(),
                                         seed, state, jacobian_, result, {.gear_loss_transition = loss_transition}, &wm, &output,
                                         &inverse_jacobian_, &use_inv);
        if (status != 0) return status;

        seed_dt_ = dt;
        seed_ratio_ = f.ratio;
        seed_sync_ = f.synchronizing;
        seed_valid_ = result.has_jacobian;
        inv_valid_ = use_inv;
        drive_.accept_step(state, f, output.details);
        std::copy_n(state.begin() + 24, port_torques_.size(), port_torques_.begin());
        engine_torque_ = f.engine_torque;
        drive_torque_ = f.ratio * (port_torques_[1] - port_torques_[2]);
        last_rolling_drag_ = 0.;
        for (int i = 0; i < 4; ++i) {
            auto& w = wheels_[i];
            const auto& contact = output.details.contact[i];
            const auto& g = output.geometry;
            w.feedback_omega = w.omega = state[12 + i];
            w.relative_omega = state[12 + i] + lab_dot(state.data() + 3, f.axes[i]);
            w.rotation += w.relative_omega * dt;
            w.radius = g.radii[i];
            w.longitudinal_speed = output.details.surface[i][0] + w.radius * w.omega;
            w.lateral_speed = output.details.surface[i][1];
            w.steering = angles[i];
            w.load = g.normal[i];
            w.suspension_force = g.suspension[i];
            w.road_support = w.load > 0. && output.end[i].surface >= 0.;
            w.force_radial = deflection(output.end[i], v_.tire.geometry);
            w.fx = state[16 + 2 * i];
            w.fy = state[17 + 2 * i];
            w.brake_capacity = f.brakes[i];
            w.brake_torque = state[27 + i];
            w.force_grip = g.parameters[i][0];
            w.force_residual = result.errors[1];
            w.force_contact_tick = tick_ + 1;
            w.patch_kappa = w.road_support ? contact.kappa : 0.;
            w.patch_alpha = w.road_support
                ? std::atan2(-contact.patch[1], std::fmax(std::fabs(w.longitudinal_speed), v_.tire.slip_speed))
                : 0.;
            w.trail = material_.trails[i];
            w.aligning_moment = w.trail * w.fy;
            if (w.radius != 0.) last_rolling_drag_ += std::fabs(output.details.rolling[i]) / std::fabs(w.radius);
            for (int j = 0; j < 3; ++j) {
                w.deformation[j] = contact.elastic[0] * output.basis[i][0][j] + contact.elastic[1] * output.basis[i][1][j];
                w.steering_angular[j] = material_.steering[i][j];
            }
        }
        body_.integrate(state.data(), output.motion, dt);
        pending_ = true;
        return 0;
    }

    void emergency_damped_step(double dt) {
        body_.linear_vel[2] -= gravity * dt;
        for (int j = 0; j < 3; ++j) {
            body_.linear_vel[j] *= 0.96;
            body_.angular_vel[j] *= 0.85;
            body_.position[j] += body_.linear_vel[j] * dt;
        }
        const auto k = body_.read_kinematics();
        for (int i = 0; i < 4; ++i) {
            double local_hub[3] = {
                v_.body.wheel_arms[i][0],
                v_.body.wheel_arms[i][1],
                v_.body.wheel_arms[i][2] - v_.body.unsprung_reference[i],
            };
            double world_off[3];
            matvec<3, 3>(&k.rotation[0][0], local_hub, world_off);
            for (int j = 0; j < 3; ++j) {
                body_.centers[i][j] = body_.position[j] + world_off[j];
                body_.speeds[i][j] = body_.linear_vel[j];
            }
        }
        seed_valid_ = inv_valid_ = pending_ = false;
    }

    void push_impact(int material, int side, int source_id, double speed, double impulse, double tangent_speed) {
        if (impact_count_ >= kMaxGameImpacts) return;
        impacts_[impact_count_++] = {material, side, source_id, speed, impulse, tangent_speed};
    }

    void apply_body_impulse(const double point[3], const double impulse[3]) {
        const double inv_m = 1. / v_.body.mass;
        double R[3][3];
        body_.rotation(R);
        // World inertia tensor I_w = R * I_local * R^T
        double tmp[3][3]{}, iw[3][3]{}, iw_inv[3][3]{};
        for (int a = 0; a < 3; ++a)
            for (int b = 0; b < 3; ++b)
                for (int c = 0; c < 3; ++c) tmp[a][b] += R[a][c] * v_.body.inertia[c][b];
        for (int a = 0; a < 3; ++a)
            for (int b = 0; b < 3; ++b)
                for (int c = 0; c < 3; ++c) iw[a][b] += tmp[a][c] * R[b][c];
        if (!invert3x3(iw, iw_inv)) return;

        double r[3] = {point[0] - body_.position[0], point[1] - body_.position[1], point[2] - body_.position[2]};
        const auto torque = cross3(r, impulse);
        double dw[3];
        matvec<3, 3>(&iw_inv[0][0], torque.data(), dw);

        double dv[3] = {impulse[0] * inv_m, impulse[1] * inv_m, impulse[2] * inv_m};
        for (int j = 0; j < 3; ++j) {
            body_.linear_vel[j] += dv[j];
            body_.angular_vel[j] += dw[j];
        }
        // Keep unsprung wheel velocities kinematically consistent with rigid body impulse.
        for (int i = 0; i < 4; ++i) {
            double arm[3] = {
                body_.centers[i][0] - body_.position[0],
                body_.centers[i][1] - body_.position[1],
                body_.centers[i][2] - body_.position[2],
            };
            const auto dspin = cross3(dw, arm);
            for (int j = 0; j < 3; ++j) body_.speeds[i][j] += dv[j] + dspin[j];
        }
        seed_valid_ = inv_valid_ = false;
    }

    void translate_whole_vehicle(const double delta[3]) {
        for (int j = 0; j < 3; ++j) body_.position[j] += delta[j];
        for (int i = 0; i < 4; ++i)
            for (int j = 0; j < 3; ++j) body_.centers[i][j] += delta[j];
    }

    double effective_inv_mass(const double point[3], const double dir[3]) const {
        double R[3][3];
        body_.rotation(R);
        double tmp[3][3]{}, iw[3][3]{}, iw_inv[3][3]{};
        for (int a = 0; a < 3; ++a)
            for (int b = 0; b < 3; ++b)
                for (int c = 0; c < 3; ++c) tmp[a][b] += R[a][c] * v_.body.inertia[c][b];
        for (int a = 0; a < 3; ++a)
            for (int b = 0; b < 3; ++b)
                for (int c = 0; c < 3; ++c) iw[a][b] += tmp[a][c] * R[b][c];
        if (!invert3x3(iw, iw_inv)) return 1. / v_.body.mass;
        double r[3] = {point[0] - body_.position[0], point[1] - body_.position[1], point[2] - body_.position[2]};
        const auto rn = cross3(r, dir);
        double inv_rn[3];
        matvec<3, 3>(&iw_inv[0][0], rn.data(), inv_rn);
        return 1. / v_.body.mass + lab_dot(rn.data(), inv_rn);
    }

    void resolve_guardrails_and_ground() {
        const auto k = body_.read_kinematics();
        const Vec3 ref_pos = body_.reference_position(k);
        const double hw = cfg_.body_half_width > 0. ? cfg_.body_half_width : 0.92;
        const double hl = cfg_.body_half_length > 0. ? cfg_.body_half_length : 2.15;
        const double z_lo = -0.22;
        const double z_hi = (cfg_.body_height > 0. ? cfg_.body_height : 1.25) - 0.35;
        const double rail_limit = road_.rail_half_width();

        double worst_pen = 0.;
        double best_pt[3]{}, best_normal[3]{};
        int best_side = 0;

        double worst_ground_pen = 0.;
        double ground_pt[3]{}, ground_n[3]{0., 0., 1.};

        // Single center projection; compute all 8 corner lateral offsets & road elevations in O(1).
        const auto cs = road_.project_3d(ref_pos[0], ref_pos[1], ref_pos[2], last_player_s_, has_player_s_);
        const double slope_tan = std::tan(cs.grade * radians);
        const double hr = cs.heading * radians;
        const double fwd_x = -std::sin(hr), fwd_y = std::cos(hr);

        for (int sx : {-1, 1}) {
            for (int sy : {-1, 1}) {
                for (double lz : {z_lo, z_hi}) {
                    double local_pt[3] = {sx * hw, sy * hl, lz};
                    double off[3];
                    matvec<3, 3>(&k.rotation[0][0], local_pt, off);
                    double wp[3] = {ref_pos[0] + off[0], ref_pos[1] + off[1], ref_pos[2] + off[2]};
                    const double lat = cs.lateral + off[0] * cs.right[0] + off[1] * cs.right[1];
                    const double ds_fwd = off[0] * fwd_x + off[1] * fwd_y;
                    const double z_local = cs.z + ds_fwd * slope_tan + (lat - cs.lateral) * cs.right[2];
                    const double over = std::fabs(lat) - rail_limit;
                    // 仅在车身角点位于护栏真实垂向包络内时触发护栏接触，避免高空悬空或立交上层被误横推
                    const bool in_rail_z = (wp[2] <= z_local + 1.65) && (wp[2] >= z_local - 1.50);
                    if (in_rail_z && over > worst_pen) {
                        worst_pen = over;
                        best_side = lat >= 0. ? 1 : -1;
                        const double sign = lat >= 0. ? -1. : 1.;
                        best_normal[0] = sign * cs.right[0];
                        best_normal[1] = sign * cs.right[1];
                        best_normal[2] = 0.;
                        for (int j = 0; j < 3; ++j) best_pt[j] = wp[j];
                    }
                    if (lz == z_lo) {
                        const double gpen = (z_local + 0.05) - wp[2];
                        if (gpen > worst_ground_pen) {
                            worst_ground_pen = gpen;
                            for (int j = 0; j < 3; ++j) {
                                ground_pt[j] = wp[j];
                                ground_n[j] = cs.normal[j];
                            }
                        }
                    }
                }
            }
        }

        if (worst_pen > 0.) {
            // 立即位置投影防高速穿栏，并分离法向导正冲量与质心切向滑行摩擦，彻底消除“咬墙粘滞”。
            const double push = worst_pen + 0.008;
            const double delta[3] = {best_normal[0] * push, best_normal[1] * push, 0.};
            translate_whole_vehicle(delta);

            double r[3] = {best_pt[0] - body_.position[0], best_pt[1] - body_.position[1], best_pt[2] - body_.position[2]};
            const auto rot_v = cross3(body_.angular_vel.data(), r);
            double vp[3] = {body_.linear_vel[0] + rot_v[0], body_.linear_vel[1] + rot_v[1], body_.linear_vel[2] + rot_v[2]};
            const double vn = lab_dot(vp, best_normal);
            if (vn < 0.) {
                constexpr double restitution = 0.22;
                constexpr double mu_rail = 0.08;
                const double k_n = effective_inv_mass(best_pt, best_normal);
                const double j_n = -(1. + restitution) * vn / std::max(1e-9, k_n);

                // 法向冲量作用在触碰角点（前角擦墙自然将车头导正回顺路方向）
                const double imp_n[3] = {j_n * best_normal[0], j_n * best_normal[1], j_n * best_normal[2]};
                apply_body_impulse(best_pt, imp_n);

                // 切向滑动摩擦作用在质心，禁止对偏心角点产生“把车头继续拧进护栏”的粘墙力矩
                double vt[3] = {
                    vp[0] - vn * best_normal[0],
                    vp[1] - vn * best_normal[1],
                    vp[2] - vn * best_normal[2],
                };
                const double vt_mag = norm3(vt);
                if (vt_mag > 1e-4) {
                    const double tdir[3] = {vt[0] / vt_mag, vt[1] / vt_mag, vt[2] / vt_mag};
                    const double j_t = std::min(mu_rail * j_n, vt_mag * v_.body.mass * 0.25);
                    const double imp_t[3] = {-j_t * tdir[0], -j_t * tdir[1], -j_t * tdir[2]};
                    apply_body_impulse(body_.position.data(), imp_t);
                }

                const double impact_speed = -vn;
                if (impact_speed >= 0.8 || vt_mag >= 3.0) {
                    push_impact(1, best_side, best_side > 0 ? 1 : 2, impact_speed, j_n, vt_mag);
                }
                if (impact_speed >= 1.2 && (tick_ - last_rail_collision_tick_) >= 30) {
                    ++collisions_;
                    last_rail_collision_tick_ = tick_;
                }
            }
            // 持续贴墙时柔和抑制朝墙速度并轻微导离，防止低速擦栏粘死
            const double vn_cm = lab_dot(body_.linear_vel.data(), best_normal);
            if (vn_cm < 0.25) {
                const double boost_v = 0.25 - vn_cm;
                const double imp_sep[3] = {
                    best_normal[0] * boost_v * v_.body.mass,
                    best_normal[1] * boost_v * v_.body.mass,
                    0.,
                };
                apply_body_impulse(body_.position.data(), imp_sep);
            }
        }

        if (worst_ground_pen > 0.) {
            const double delta[3] = {
                ground_n[0] * worst_ground_pen,
                ground_n[1] * worst_ground_pen,
                ground_n[2] * worst_ground_pen,
            };
            translate_whole_vehicle(delta);
            const double vn = lab_dot(body_.linear_vel.data(), ground_n);
            if (vn < 0.) {
                const double k_n = effective_inv_mass(ground_pt, ground_n);
                const double j_n = -1.1 * vn / std::max(1e-9, k_n);
                const double imp[3] = {j_n * ground_n[0], j_n * ground_n[1], j_n * ground_n[2]};
                apply_body_impulse(ground_pt, imp);
            }
        }
    }

    void step_crossing_actors(double ego_s, const Vec3& ref_pos, const Kinematics& pk) {
        const double fx = pk.rotation[0][1], fy = pk.rotation[1][1];
        const double rx = pk.rotation[0][0], ry = pk.rotation[1][0];
        const double p_hw = cfg_.body_half_width > 0. ? cfg_.body_half_width : 0.92;
        const double p_hl = cfg_.body_half_length > 0. ? cfg_.body_half_length : 2.15;
        traffic_sim::Obb2D player_obb{ref_pos[0], ref_pos[1], {rx, ry}, {fx, fy}, p_hw, p_hl};

        for (int i = 0; i < static_cast<int>(crossing_actors_.size()); ++i) {
            const auto& ca = crossing_actors_[i];
            auto& st = crossing_states_[i];
            if (!st.active) continue;
            if (!st.triggered && ego_s >= ca.trigger_ego_s) {
                st.triggered = 1;
            }
            const double prev_x = st.x;
            const double prev_y = st.y;
            if (st.triggered) {
                const double diff = ca.d_end - st.d;
                const double step_d = std::max(0.0, ca.cross_speed_mps) * tick_dt;
                if (std::abs(diff) <= step_d) {
                    st.d = ca.d_end;
                } else {
                    st.d += (diff >= 0. ? 1. : -1.) * step_d;
                }
            }
            const auto sp = road_.sample_at(ca.s_station, st.d);
            st.x = sp.x;
            st.y = sp.y;
            st.z = sp.z;
            st.vx = (st.x - prev_x) / tick_dt;
            st.vy = (st.y - prev_y) / tick_dt;
            const double dir_sign = (ca.d_end >= ca.d_start) ? 1. : -1.;
            st.heading_deg = sp.heading - dir_sign * 90.;
            if (!ca.collidable || ca.half_width <= 0. || ca.half_length <= 0.) continue;

            const double rad = st.heading_deg * radians;
            const double orx = std::cos(rad), ory = std::sin(rad);
            const double ofx = -std::sin(rad), ofy = std::cos(rad);
            traffic_sim::Obb2D obs_obb{st.x, st.y, {orx, ory}, {ofx, ofy}, ca.half_width, ca.half_length};
            double nx = 0., ny = 0., depth = 0.;
            if (!traffic_sim::obb_overlap_2d(player_obb, obs_obb, nx, ny, depth)) continue;

            const double push = depth + 0.004;
            const double delta[3] = {nx * push, ny * push, 0.};
            translate_whole_vehicle(delta);
            player_obb.cx += nx * push;
            player_obb.cy += ny * push;
            const double pt[3] = {0.5 * (player_obb.cx + st.x), 0.5 * (player_obb.cy + st.y), ref_pos[2]};
            const double normal[3] = {nx, ny, 0.};
            const double vn = (body_.linear_vel[0] - st.vx) * nx + (body_.linear_vel[1] - st.vy) * ny;
            if (vn < 0.) {
                const double k_n = effective_inv_mass(pt, normal);
                const double j_n = -(1. + 0.2) * vn / std::max(1e-9, k_n);
                const double imp[3] = {j_n * nx, j_n * ny, 0.};
                apply_body_impulse(pt, imp);
                push_impact(4, 0, i, -vn, j_n, 0.);
            }
            if ((tick_ - last_obstacle_collision_tick_) >= 24) {
                ++collisions_;
                last_obstacle_collision_tick_ = tick_;
            }
        }
    }

    void resolve_static_obstacles(const Vec3& ref_pos, const Kinematics& pk) {
        const double p_hw = cfg_.body_half_width > 0. ? cfg_.body_half_width : 0.92;
        const double p_hl = cfg_.body_half_length > 0. ? cfg_.body_half_length : 2.15;
        double rx = pk.rotation[0][0], ry = pk.rotation[1][0];
        double rlen = std::hypot(rx, ry);
        if (rlen > 1e-6) { rx /= rlen; ry /= rlen; } else { rx = 1.0; ry = 0.0; }
        double fx = pk.rotation[0][1], fy = pk.rotation[1][1];
        double flen = std::hypot(fx, fy);
        if (flen > 1e-6) { fx /= flen; fy /= flen; } else { fx = 0.0; fy = 1.0; }
        traffic_sim::Obb2D player_obb{ref_pos[0], ref_pos[1], {rx, ry}, {fx, fy}, p_hw, p_hl};

        for (int idx = 0; idx < static_cast<int>(static_obstacles_.size()); ++idx) {
            const auto& ob = static_obstacles_[idx];
            if (!ob.collidable || ob.half_width <= 0. || ob.half_length <= 0.) continue;
            const double rad = ob.heading_deg * radians;
            const double orx = std::cos(rad), ory = std::sin(rad);
            const double ofx = -std::sin(rad), ofy = std::cos(rad);
            traffic_sim::Obb2D obs_obb{ob.x, ob.y, {orx, ory}, {ofx, ofy}, ob.half_width, ob.half_length};
            double nx = 0., ny = 0., depth = 0.;
            if (!traffic_sim::obb_overlap_2d(player_obb, obs_obb, nx, ny, depth)) continue;

            const double push = depth + 0.004;
            const double delta[3] = {nx * push, ny * push, 0.};
            translate_whole_vehicle(delta);
            player_obb.cx += nx * push;
            player_obb.cy += ny * push;

            const double pt[3] = {0.5 * (player_obb.cx + ob.x), 0.5 * (player_obb.cy + ob.y), ref_pos[2]};
            const double normal[3] = {nx, ny, 0.};
            double r[3] = {pt[0] - body_.position[0], pt[1] - body_.position[1], pt[2] - body_.position[2]};
            const auto rot_v = cross3(body_.angular_vel.data(), r);
            double vp[3] = {body_.linear_vel[0] + rot_v[0], body_.linear_vel[1] + rot_v[1], body_.linear_vel[2] + rot_v[2]};
            const double vn = vp[0] * nx + vp[1] * ny;
            if (vn < 0.) {
                const double k_n = effective_inv_mass(pt, normal);
                const double j_n = -(1. + 0.25) * vn / std::max(1e-9, k_n);
                const double imp[3] = {j_n * nx, j_n * ny, 0.};
                apply_body_impulse(pt, imp);
                const double impact_speed = -vn;
                const double side_dot = rx * (-nx) + ry * (-ny);
                const int side = side_dot >= 0. ? 1 : -1;
                push_impact(3, side, idx, impact_speed, j_n, 0.);
                if (impact_speed >= 0.45 && (tick_ - last_obstacle_collision_tick_) >= 24) {
                    ++collisions_;
                    last_obstacle_collision_tick_ = tick_;
                }
            } else if ((tick_ - last_obstacle_collision_tick_) >= 24) {
                ++collisions_;
                last_obstacle_collision_tick_ = tick_;
            }
        }
    }

    void init_traffic() {
        const auto k = body_.read_kinematics();
        const Vec3 ref_pos = body_.reference_position(k);
        has_player_s_ = false;
        const auto p_road = road_.project_3d(ref_pos[0], ref_pos[1], ref_pos[2]);
        last_player_s_ = p_road.s;
        has_player_s_ = true;
        traffic_.reset(road_, cfg_.traffic_count, cfg_.traffic_seed, cfg_.traffic_span, p_road.s);
    }

    void step_traffic(const GameRoadSample& player_road, const Vec3& player_ref, const Kinematics& pk) {
        const double fx = pk.rotation[0][1], fy = pk.rotation[1][1], fz = pk.rotation[2][1];
        const double rx = pk.rotation[0][0], ry = pk.rotation[1][0], rz = pk.rotation[2][0];
        const double uz = pk.rotation[2][2];
        const double p_heading = std::atan2(-fx, fy) / radians;
        const double p_pitch = std::asin(std::clamp(fz, -1., 1.)) / radians;
        const double p_roll = std::atan2(-rz, std::max(1e-9, std::hypot(rx, ry)) * (uz >= 0. ? 1. : -1.)) / radians;
        double local_v[3];
        matvec<3, 3, true>(&pk.rotation[0][0], body_.linear_vel.data(), local_v);
        const double p_speed = local_v[1];
        const double p_yaw_rate = lab_dot(body_.angular_vel.data(), pk.up);

        const double eff_asphalt_mu = effective_asphalt_mu(player_road.s, player_road.lateral);
        traffic_.step(
            road_, player_road, player_ref, body_.linear_vel, pk,
            p_heading, p_pitch, p_roll, p_speed, last_ax_, p_yaw_rate, steering_.angle,
            cfg_.body_half_width, cfg_.body_half_length,
            eff_asphalt_mu, cfg_.grass_mu, cfg_.traffic_span, tick_, tick_dt,
            collisions_, last_car_collision_tick_,
            [this](const double pt[3], const double imp[3]) { apply_body_impulse(pt, imp); },
            [this](const double delta[3]) { translate_whole_vehicle(delta); },
            [this](const double pt[3], const double dir[3]) { return effective_inv_mass(pt, dir); },
            [this](int mat, int side, int src, double spd, double imp, double tspd) {
                push_impact(mat, side, src, spd, imp, tspd);
            });
    }

    VehicleParams v_;
    CurveBuffer curve_bufs_[12];
    GameRoad road_;
    GameWorldConfig cfg_;
    RigidBody body_;
    Powertrain drive_;
    SteeringRack steering_;
    Brakes brakes_;
    Traction traction_;
    Stability stability_;
    WheelState wheels_[4]{};
    std::array<double, 10> port_torques_{};
    double engine_torque_ = 0., drive_torque_ = 0.;
    bool wheel_asphalt_[4]{true, true, true, true};
    Material material_{};
    JointSolver solver_;
    Matrix jacobian_{}, inverse_jacobian_{};
    double seed_dt_ = 0., seed_ratio_ = 0.;
    bool seed_sync_ = false, seed_valid_ = false, inv_valid_ = false;
    bool pending_ = false, esc_active_ = false;
    int tick_ = 0;
    int collisions_ = 0;
    int last_rail_collision_tick_ = -120;
    int last_car_collision_tick_ = -120;
    int last_obstacle_collision_tick_ = -120;
    int impact_count_ = 0;
    int solver_substep_count_ = 0;
    int solver_fail_count_ = 0;
    int half_step_retry_count_ = 0;
    int emergency_damped_count_ = 0;
    int last_solver_status_ = 0;
    GameImpactInfo impacts_[kMaxGameImpacts]{};
    Vec3 previous_velocity_{};
    double last_throttle_ = 0., last_brake_ = 0., last_aero_drag_ = 0., last_rolling_drag_ = 0.;
    double last_ax_ = 0., last_ay_ = 0., observed_yaw_ = 0., observed_beta_ = 0.;
    std::vector<GameStaticObstacle> static_obstacles_;
    std::vector<GameSurfaceZone> surface_zones_;
    std::vector<GameCrossingActor> crossing_actors_;
    std::vector<GameCrossingState> crossing_states_;
    mutable double last_player_s_ = 0.;
    mutable bool has_player_s_ = false;
    std::vector<SettledEntry> settled_cache_;
    traffic_sim::TrafficSystem traffic_;
};

}  // namespace
}  // namespace fast_solver

extern "C" {

FAST_GAME_API int fast_game_create(
    const fast_solver::VehicleParams* vehicle,
    const fast_solver::GameRoadDesc* road,
    const fast_solver::GameWorldConfig* world_cfg,
    void** out_handle,
    fast_solver::GameSnapshot* out_snapshot) {
    if (!vehicle || !road || !world_cfg || !out_handle) return -1;
    try {
        auto world = std::make_unique<fast_solver::FastGameWorld>(*vehicle, *road, *world_cfg);
        if (out_snapshot) world->snapshot_v1(out_snapshot);
        *out_handle = world.release();
        return 0;
    } catch (...) {
        return -2;
    }
}

FAST_GAME_API int fast_game_step(
    void* handle,
    const fast_solver::Command* command,
    fast_solver::GameSnapshot* out_snapshot) {
    if (!handle || !command) return -1;
    try {
        auto* world = static_cast<fast_solver::FastGameWorld*>(handle);
        const int rc = world->step(*command);
        if (out_snapshot) world->snapshot_v1(out_snapshot);
        return rc;
    } catch (...) {
        return -2;
    }
}

FAST_GAME_API int fast_game_snapshot(
    void* handle,
    fast_solver::GameSnapshot* out_snapshot) {
    if (!handle || !out_snapshot) return -1;
    try {
        static_cast<const fast_solver::FastGameWorld*>(handle)->snapshot_v1(out_snapshot);
        return 0;
    } catch (...) {
        return -2;
    }
}

FAST_GAME_API int fast_game_snapshot_v2(
    void* handle,
    fast_solver::GameSnapshot* out_snapshot) {
    if (!handle || !out_snapshot) return -1;
    try {
        static_cast<const fast_solver::FastGameWorld*>(handle)->snapshot(*out_snapshot);
        return 0;
    } catch (...) {
        return -2;
    }
}

FAST_GAME_API int fast_game_reset(
    void* handle,
    const fast_solver::GameWorldConfig* world_cfg,
    fast_solver::GameSnapshot* out_snapshot) {
    if (!handle || !world_cfg) return -1;
    try {
        auto* world = static_cast<fast_solver::FastGameWorld*>(handle);
        world->reset(*world_cfg);
        if (out_snapshot) world->snapshot_v1(out_snapshot);
        return 0;
    } catch (...) {
        return -2;
    }
}

FAST_GAME_API int fast_game_recover_player(
    void* handle,
    const fast_solver::GameWorldConfig* pose_cfg,
    int check_traffic,
    fast_solver::GameSnapshot* out_snapshot) {
    if (!handle || !pose_cfg) return -1;
    try {
        auto* world = static_cast<fast_solver::FastGameWorld*>(handle);
        const int rc = world->recover_player(*pose_cfg, check_traffic != 0);
        if (rc == 0 && out_snapshot) world->snapshot(*out_snapshot);
        return rc;
    } catch (...) {
        return -2;
    }
}

FAST_GAME_API int fast_game_set_traffic_scenario(
    void* handle,
    int mode,
    double intensity) {
    if (!handle) return -1;
    try {
        static_cast<fast_solver::FastGameWorld*>(handle)->set_traffic_scenario(mode, intensity);
        return 0;
    } catch (...) {
        return -2;
    }
}

FAST_GAME_API int fast_game_set_obstacles(
    void* handle,
    const fast_solver::GameStaticObstacle* items,
    int count) {
    if (!handle) return -1;
    try {
        static_cast<fast_solver::FastGameWorld*>(handle)->set_obstacles(items, count);
        return 0;
    } catch (...) {
        return -2;
    }
}

FAST_GAME_API int fast_game_set_surface_zones(
    void* handle,
    const fast_solver::GameSurfaceZone* items,
    int count) {
    if (!handle) return -1;
    try {
        static_cast<fast_solver::FastGameWorld*>(handle)->set_surface_zones(items, count);
        return 0;
    } catch (...) {
        return -2;
    }
}

FAST_GAME_API int fast_game_set_actor_triggers(
    void* handle,
    const fast_solver::GameActorTrigger* items,
    int count) {
    if (!handle) return -1;
    try {
        static_cast<fast_solver::FastGameWorld*>(handle)->set_actor_triggers(items, count);
        return 0;
    } catch (...) {
        return -2;
    }
}

FAST_GAME_API int fast_game_set_crossing_actors(
    void* handle,
    const fast_solver::GameCrossingActor* items,
    int count) {
    if (!handle) return -1;
    try {
        static_cast<fast_solver::FastGameWorld*>(handle)->set_crossing_actors(items, count);
        return 0;
    } catch (...) {
        return -2;
    }
}

FAST_GAME_API int fast_game_get_crossing_actors(
    void* handle,
    fast_solver::GameCrossingState* out_states,
    int max_count) {
    if (!handle) return -1;
    try {
        return static_cast<fast_solver::FastGameWorld*>(handle)->get_crossing_actors(out_states, max_count);
    } catch (...) {
        return -2;
    }
}

FAST_GAME_API int fast_game_step_batch(
    void* handle,
    const fast_solver::Command* commands,
    int count,
    fast_solver::GameSnapshot* out_snapshot,
    float* out_obs) {
    if (!handle || !commands || count <= 0) return -1;
    try {
        return static_cast<fast_solver::FastGameWorld*>(handle)->step_batch(commands, count, out_snapshot, out_obs);
    } catch (...) {
        return -2;
    }
}

FAST_GAME_API int fast_game_extract_obs(
    void* handle,
    const fast_solver::GameSnapshot* snapshot_or_null,
    float* out_obs) {
    if (!handle || !out_obs) return -1;
    try {
        const auto* world = static_cast<const fast_solver::FastGameWorld*>(handle);
        if (snapshot_or_null) {
            world->extract_rl_obs(*snapshot_or_null, out_obs);
        } else {
            fast_solver::GameSnapshot snap;
            world->snapshot(snap);
            world->extract_rl_obs(snap, out_obs);
        }
        return 0;
    } catch (...) {
        return -2;
    }
}

FAST_GAME_API int fast_game_reset_seed(
    void* handle,
    int road_seed,
    const fast_solver::GameWorldConfig* world_cfg,
    fast_solver::GameSnapshot* out_snapshot,
    float* out_obs) {
    if (!handle || !world_cfg) return -1;
    try {
        static_cast<fast_solver::FastGameWorld*>(handle)->reset_with_seed(
            road_seed, *world_cfg, out_snapshot, out_obs);
        return 0;
    } catch (...) {
        return -2;
    }
}

FAST_GAME_API int fast_game_set_road_profile(
    void* handle,
    const double* bank_deg,
    const double* asphalt_half_widths,
    int count) {
    if (!handle || count < 0) return -1;
    try {
        static_cast<fast_solver::FastGameWorld*>(handle)->set_road_profile(bank_deg, asphalt_half_widths, count);
        return 0;
    } catch (...) {
        return -2;
    }
}

FAST_GAME_API int fast_game_set_ai_racers(
    void* handle,
    const fast_solver::GameAiRacerSpawn* spawns,
    int count) {
    if (!handle || count < 0) return -1;
    try {
        static_cast<fast_solver::FastGameWorld*>(handle)->set_ai_racers(spawns, count);
        return 0;
    } catch (...) {
        return -2;
    }
}

FAST_GAME_API int fast_game_set_ai_racer_controls(
    void* handle,
    const fast_solver::GameAiRacerControl* controls,
    int count) {
    if (!handle || count < 0) return -1;
    try {
        static_cast<fast_solver::FastGameWorld*>(handle)->set_ai_racer_controls(controls, count);
        return 0;
    } catch (...) {
        return -2;
    }
}

FAST_GAME_API int fast_game_get_ai_racers(
    void* handle,
    fast_solver::GameAiRacerState* out_states,
    int max_count) {
    if (!handle || !out_states || max_count <= 0) return -1;
    try {
        return static_cast<const fast_solver::FastGameWorld*>(handle)->get_ai_racers(out_states, max_count);
    } catch (...) {
        return -2;
    }
}

FAST_GAME_API int fast_game_extract_racer_obs(
    void* handle,
    int racer_index,
    float* out_obs) {
    if (!handle || !out_obs) return -1;
    try {
        return static_cast<const fast_solver::FastGameWorld*>(handle)->extract_racer_obs(racer_index, out_obs);
    } catch (...) {
        return -2;
    }
}

FAST_GAME_API void fast_game_destroy(void* handle) {
    delete static_cast<fast_solver::FastGameWorld*>(handle);
}

}  // extern "C"
