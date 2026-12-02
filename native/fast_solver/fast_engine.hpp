#pragma once

#include "fast_roads.hpp"
#include "physics/course_physics.hpp"

namespace fast_solver {

struct SampleRow {
    double time, tick, speed, pos_x, pos_y, pos_z, yaw, beta, horizontal_speed;
    double sprung_z, sprung_vz, sprung_az, cg_speed, cg_ax, cg_ay, cg_beta, ax, ay;
    double steering, steering_request, throttle, brake, engine_throttle, rpm, gear, clutch, path_error;
    double roll, heading, cg_pos_x, cg_pos_y;
    double load[4], pressure[4], abs[4], omega[4], fx[4], fy[4], kappa[4], alpha[4];
    double grip[4], force_grip[4], trail[4], hub_z[4], hub_vz[4], hub_az[4], travel[4], travel_rate[4];
    double radial[4], force_radial[4], brake_torque[4], residual[3];
};
struct RunSummary {
    double ticks, initialization_ticks, status, stopped, solver_failures, samples_written;
    double final_speed_kph, pos_y, distance_m, braking_distance_m, duration_s;
    double total_seconds, stepping_seconds, residual[3];
    double peak_deceleration_mps2, peak_lateral_acceleration_mps2, peak_yaw_rate_radps, abs_ticks;
    double settle_seconds, settle_reused;
};
struct ScenarioJob {
    const VehicleParams* vehicle;
    const ScenarioParams* scenario;
    const Surface* surfaces;
    int road_count;
    const int* road_bodies;
    SampleRow* samples;
    int max_samples;
    RunSummary* summary;
};

struct M2Sample {
    course::CourseM2State state;
    course::CourseM2Forces forces;
    double time, distance, steer;
};
struct M2Job {
    const course::CourseM2* vehicle;
    double speed_mps, radius_m, balance_mu;
    int ticks;
    const double* steering;
    const double (*friction)[4];
    const double (*brakes)[4];
    M2Sample* samples;
};

struct SessionSnapshot {
    double tick, time;
    double ref_position[3], ref_quaternion[4];
    double sprung_position[3], sprung_velocity[3], sprung_acceleration[3];
    double angular_velocity[3];
    double cg_position[3], cg_velocity[3], cg_acceleration[3];
    double speed, heading, pitch, roll, acceleration, lateral_acceleration;
    double yaw_rate, sideslip, steering, throttle, brake, rpm, gear;
    double engine_throttle, clutch, engine_omega, shaft_omega;
    double aero_drag, rolling_drag, front_load, rear_load, traction_limited;
    double air_velocity[3], air_force[3], aero_power;
    double wheel_pos[4][3], wheel_vel[4][3], wheel_acc[4][3];
    double wheel_q[4], wheel_u[4];
    double wheel_omega[4], wheel_rotation[4], wheel_relative_omega[4];
    double wheel_vx[4], wheel_vy[4], wheel_kappa[4], wheel_alpha[4];
    double wheel_fx[4], wheel_fy[4], wheel_drive_torque[4], wheel_brake_capacity[4], wheel_brake_torque[4];
    double wheel_normal_load[4], wheel_road_support[4], wheel_sample_support[4], wheel_steering[4];
    double wheel_force_tick[4], wheel_sample_tick[4], wheel_force_residual[4];
    double wheel_force_grip[4], wheel_sample_grip[4], wheel_trail[4];
    double wheel_aligning_moment[4], wheel_contact_steering_work[4];
    double wheel_radial[4], wheel_force_radial[4], wheel_rolling_radius[4];
    double contact_in_contact[4], contact_point[4][3], contact_normal[4][3];
    double contact_suspension_force[4], contact_compression[4], contact_asphalt[4];
    double brake_requested[4], brake_commanded[4], brake_pressure[4], brake_active[4], brake_slip[4];
    double residual[3];
    double has_stepped;
};

}  // namespace fast_solver

#ifdef FAST_ENGINE_BUILD
#define FAST_API extern "C" __declspec(dllexport)
#else
#define FAST_API extern "C" __declspec(dllimport)
#endif

FAST_API int fast_run_scenario(const fast_solver::VehicleParams*,const fast_solver::ScenarioParams*,
    const Surface*,int,const int*,fast_solver::SampleRow*,int,fast_solver::RunSummary*);
// The suspension curve arrays referenced by VehicleParams must outlive the session.
FAST_API int fast_session_create(const fast_solver::VehicleParams*,const fast_solver::ScenarioParams*,
    const Surface*,int,const int*,void**,fast_solver::SampleRow*,fast_solver::RunSummary*);
// A null command selects the built-in maneuver. Returns 1 if already finished.
FAST_API int fast_session_step(void*,const fast_solver::Command*,fast_solver::SampleRow*,fast_solver::RunSummary*);
FAST_API int fast_session_snapshot(void*,fast_solver::SessionSnapshot*);
FAST_API int fast_session_set_mu_jump(void*,int);
FAST_API void fast_session_destroy(void*);
FAST_API int fast_profile_scenario(const fast_solver::ScenarioJob*,fast_solver::PhaseProfile*);
FAST_API int fast_run_batch(const fast_solver::ScenarioJob*,int,int);
FAST_API int fast_run_m2_batch(const fast_solver::M2Job*,int,int);
