#pragma once

#include "fast_game_road.hpp"
#include "fast_subsystems.hpp"

namespace fast_solver {

static constexpr int kMaxGameTraffic = 24;
static constexpr int kMaxGameImpacts = 4;
static constexpr int kMaxStaticObstacles = 64;
static constexpr int kMaxSurfaceZones = 16;
static constexpr int kMaxActorTriggers = 16;
static constexpr int kMaxCrossingActors = 8;
static constexpr int kMaxAiRacers = 6;
static constexpr int kRlObsDim = 44;

struct GameAiRacerSpawn {
    double s;
    double lateral;
    double speed;
    int active;
};

struct GameAiRacerControl {
    double steering; // -1..+1 (向右为正)
    double throttle; // 0..1
    double brake;    // 0..1
};

struct GameAiRacerState {
    int active;
    int braking;
    int on_asphalt;
    int collisions;
    double x, y, z;
    double heading, pitch, roll;
    double speed, accel, lateral_accel, yaw_rate, sideslip;
    double steering, throttle, brake;
    double s, lateral, grade;
};

struct GameStaticObstacle {
    double x, y;
    double heading_deg;
    double half_width;
    double half_length;
    double height;
    int kind;       // 0=cone, 1=barrier, 2=parked_car, 3=workzone_block
    int collidable; // 1=参与真实 2D SAT 刚体碰撞
};

struct GameSurfaceZone {
    double s_start, s_end;
    double lat_min, lat_max;
    double mu;
    int kind;     // 0=grip_patch, 1=closed_lane, 2=speed_limit
    double value; // 附加参数（如限速 m/s）
};

struct GameActorTrigger {
    int actor_slot;    // -1 自动匹配前方最合适 NPC
    int trigger_kind;  // 0=ego_s_reach, 1=ttc_below, 2=time_reach
    double trigger_value;
    int action_kind;   // 0=hard_brake, 1=cut_in_ego_lane, 2=stall_hazard, 3=merge_center
    double action_param;
    double duration_s;
};

struct GameCrossingActor {
    double s_station;       // 横穿道路弧长断面（m）
    double d_start;         // 起始横向位置（m）
    double d_end;           // 终点横向位置（m）
    double trigger_ego_s;   // 自车到达该弧长时触发横穿
    double cross_speed_mps; // 横穿速度（m/s）
    double half_width;
    double half_length;
    double height;
    int kind;               // 0=pedestrian, 1=cyclist, 2=cross_vehicle
    int collidable;         // 1=参与真实 2D SAT 刚体碰撞
};

struct GameCrossingState {
    int active;
    int triggered;
    int kind;
    double x, y, z;
    double vx, vy;
    double heading_deg;
    double s, d;
    double half_width, half_length, height;
};

struct GameWorldConfig {
    double spawn_x, spawn_y, spawn_z;
    double spawn_heading_deg, spawn_pitch_deg;
    double asphalt_mu, grass_mu;
    double grass_rolling_scale;
    double body_half_width, body_half_length, body_height;
    int abs_enabled, tcs_enabled, esc_enabled;
    int traffic_count;
    double traffic_span;
    int traffic_seed;
    int settle_on_create; // 1 = settle suspension on road at spawn
};

struct GameImpactInfo {
    int material;      // 0 = none, 1 = metal_barrier, 2 = vehicle
    int side;          // -1 = left, 0 = none, 1 = right
    int source_id;
    double speed;
    double normal_impulse;
    double tangent_speed;
};

struct GameTrafficSnapshot {
    int active;
    int generation;
    int signal;        // -1 = left, 0 = none, 1 = right
    int hazards;       // 0/1
    int lane;
    int braking;       // 复用双精度坐标之前的对齐空间
    double x, y, z;
    double heading, pitch, roll;
    double speed;
    double s, lateral;
};

struct GameSnapshot {
    int tick;
    int collisions;
    int impact_count;
    int traffic_count;
    double time;
    double origin_y;

    // Player pose & kinematics
    double ref_position[3];
    double ref_quaternion[4];
    double velocity[3];
    double angular_velocity[3];
    double heading, pitch, roll;
    double speed, acceleration, lateral_acceleration;
    double yaw_rate, sideslip;
    double steering, throttle, brake;
    double rpm, engine_throttle, clutch, engine_omega, shaft_omega;
    int gear;
    int on_asphalt;
    int abs_active, tcs_active, esc_active, traction_limited;
    double aero_drag, rolling_drag, front_load, rear_load;
    double road_s, road_lateral, road_grade;

    // 4 wheels
    double wheel_pos[4][3];
    double wheel_steering[4];
    double wheel_rotation[4];
    double wheel_omega[4];
    double wheel_vx[4], wheel_vy[4];
    double wheel_fx[4], wheel_fy[4];
    double wheel_normal_load[4];
    double wheel_compression[4];
    double wheel_kappa[4], wheel_alpha[4];
    double wheel_in_contact[4];
    double wheel_asphalt[4];
    double wheel_brake_pressure[4];
    double wheel_abs_active[4];

    // Impacts & traffic
    GameImpactInfo impacts[kMaxGameImpacts];
    GameTrafficSnapshot traffic[kMaxGameTraffic];

    // Solver fallback diagnostics (cumulative since reset)
    int solver_substep_count;
    int solver_fail_count;
    int half_step_retry_count;
    int emergency_damped_count;
    int last_solver_status;

    double wheel_contact_point[4][3];
    double wheel_contact_normal[4][3];
    double wheel_suspension_force[4];
    double grade_force;
    double engine_torque, clutch_torque, drive_torque;
    int shift_phase;
};

}  // namespace fast_solver

#ifdef FAST_GAME_ENGINE_BUILD
#define FAST_GAME_API extern "C" __declspec(dllexport)
#else
#define FAST_GAME_API extern "C" __declspec(dllimport)
#endif

// 既有入口只写入旧版快照大小。
FAST_GAME_API int fast_game_create(
    const fast_solver::VehicleParams* vehicle,
    const fast_solver::GameRoadDesc* road,
    const fast_solver::GameWorldConfig* world_cfg,
    void** out_handle,
    fast_solver::GameSnapshot* out_snapshot);

FAST_GAME_API int fast_game_step(
    void* handle,
    const fast_solver::Command* command,
    fast_solver::GameSnapshot* out_snapshot);

FAST_GAME_API int fast_game_snapshot(
    void* handle,
    fast_solver::GameSnapshot* out_snapshot);

FAST_GAME_API int fast_game_reset(
    void* handle,
    const fast_solver::GameWorldConfig* world_cfg,
    fast_solver::GameSnapshot* out_snapshot);

// 成功时写入完整 v2 快照；车位被占用时返回 1。
FAST_GAME_API int fast_game_recover_player(
    void* handle,
    const fast_solver::GameWorldConfig* pose_cfg,
    int check_traffic,
    fast_solver::GameSnapshot* out_snapshot);

FAST_GAME_API int fast_game_snapshot_v2(
    void* handle,
    fast_solver::GameSnapshot* out_snapshot);

// 设置对抗交通场景（0=常规礼让车流，1=急刹/加塞/故障占道混合险情），不影响既有 ABI。
FAST_GAME_API int fast_game_set_traffic_scenario(
    void* handle,
    int mode,
    double intensity);

// 智驾仿真世界原语扩展（零既有 ABI 破坏）：静态 OBB 障碍物、分轮空间摩擦/封道区、确定性脚本触发器。
FAST_GAME_API int fast_game_set_obstacles(
    void* handle,
    const fast_solver::GameStaticObstacle* items,
    int count);

FAST_GAME_API int fast_game_set_surface_zones(
    void* handle,
    const fast_solver::GameSurfaceZone* items,
    int count);

FAST_GAME_API int fast_game_set_actor_triggers(
    void* handle,
    const fast_solver::GameActorTrigger* items,
    int count);

FAST_GAME_API int fast_game_set_crossing_actors(
    void* handle,
    const fast_solver::GameCrossingActor* items,
    int count);

FAST_GAME_API int fast_game_get_crossing_actors(
    void* handle,
    fast_solver::GameCrossingState* out_states,
    int max_count);

// 高性能批量步进与原生 44 维自适应路宽 RL 观测扩展（零既有 ABI 破坏）
FAST_GAME_API int fast_game_step_batch(
    void* handle,
    const fast_solver::Command* commands,
    int count,
    fast_solver::GameSnapshot* out_snapshot,
    float* out_obs);

FAST_GAME_API int fast_game_extract_obs(
    void* handle,
    const fast_solver::GameSnapshot* snapshot_or_null,
    float* out_obs);

FAST_GAME_API int fast_game_reset_seed(
    void* handle,
    int road_seed,
    const fast_solver::GameWorldConfig* world_cfg,
    fast_solver::GameSnapshot* out_snapshot,
    float* out_obs);

// 零 ABI 破坏扩展：逐点设置弯道超高（bank_deg）与局部沥青半宽（asphalt_half_widths）
FAST_GAME_API int fast_game_set_road_profile(
    void* handle,
    const double* bank_deg,
    const double* asphalt_half_widths,
    int count);

// 零 ABI 破坏扩展：同物理世界 AI 参赛车（1v1 宿敌 / 6 车锦标赛共享车流与真实车对车刚体碰撞）
FAST_GAME_API int fast_game_set_ai_racers(
    void* handle,
    const fast_solver::GameAiRacerSpawn* spawns,
    int count);

FAST_GAME_API int fast_game_set_ai_racer_controls(
    void* handle,
    const fast_solver::GameAiRacerControl* controls,
    int count);

FAST_GAME_API int fast_game_get_ai_racers(
    void* handle,
    fast_solver::GameAiRacerState* out_states,
    int max_count);

FAST_GAME_API int fast_game_extract_racer_obs(
    void* handle,
    int racer_index,
    float* out_obs);

FAST_GAME_API void fast_game_destroy(void* handle);
