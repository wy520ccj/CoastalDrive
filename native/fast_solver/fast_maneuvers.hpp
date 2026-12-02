#pragma once

#include "fast_subsystems.hpp"

namespace fast_solver {

enum class Maneuver {
    braking, split_braking, step_steer, sine_steer, circle, step_steer_braking,
    ride_bump, ride_braking, iso_rough_road, constant_radius, double_lane_change,
    cornering_braking, mu_jump_cornering_braking,
    manual, quasi_steady_circle, steady_cornering_braking
};

struct ScenarioParams {
    double maneuver, speed_kph, duration, steering_deg, onset, radius_m, brake_demand;
    double friction, right_friction, abs_enabled, esc_enabled;
    double bump_height_m, bump_length_m, bump_distance_m, relative_road;
    int reuse_settle;
    double iso_steering_deg;
    double initial_gear;
    double unbounded_session;
};

inline bool corner_braking(Maneuver m) {
    return m==Maneuver::cornering_braking || m==Maneuver::mu_jump_cornering_braking;
}
inline bool delayed_braking(Maneuver m) {
    return corner_braking(m) || m==Maneuver::step_steer_braking || m==Maneuver::ride_braking;
}
inline bool straight_braking(Maneuver m) {
    return m==Maneuver::braking || m==Maneuver::split_braking;
}

inline double lane_offset(double distance) {
    if(distance<20. || distance>=100.) return 0.;
    if(distance>=50. && distance<70.) return 3.5;
    const double f=distance<50. ? (distance-20.)/30. : (distance-70.)/30.;
    const double smooth=f*f*(3.-2.*f);
    return 3.5*(distance<50. ? smooth : 1.-smooth);
}

struct ManeuverState {
    const ScenarioParams& p;
    Maneuver kind;
    Vec3 origin{};
    double integral=0., latched_angle=0., braking_distance=0.;
    bool latched=false;
    bool mu_jump_override=false, mu_jump_active=false;

    Command command(double time,double speed,const Vec3& xyz,double heading,double angle,const SteeringParams& steering) {
        Command c;
        const bool after_onset=time>=p.onset;
        if(straight_braking(kind)) {
            c.brake=p.brake_demand;
        } else if(kind==Maneuver::ride_braking) {
            c.brake=after_onset ? p.brake_demand : 0.;
        } else if(kind==Maneuver::iso_rough_road || kind==Maneuver::constant_radius ||
                  kind==Maneuver::double_lane_change || corner_braking(kind)) {
            if(corner_braking(kind) && after_onset) {
                if(!latched) latched_angle=angle;
                latched=true;
                c.steering=latched_angle;
                c.brake=p.brake_demand;
                return c;
            }
            if(kind==Maneuver::iso_rough_road) {
                if(after_onset) c.steering=p.iso_steering_deg;
            } else {
                const double preview=fmax(6.,fabs(speed)*1.2);
                double x,y;
                if(kind==Maneuver::double_lane_change) {
                    x=origin[0]+lane_offset(xyz[1]-origin[1]+preview);
                    y=xyz[1]+preview;
                } else {
                    const double cx=origin[0]+p.radius_m, cy=origin[1];
                    const double phase=atan2(xyz[1]-cy,cx-xyz[0])+preview/p.radius_m;
                    x=cx-p.radius_m*cos(phase);
                    y=cy+p.radius_m*sin(phase);
                }
                const double dx=x-xyz[0],dy=y-xyz[1];
                const double curvature=2.*(dx*cos(heading)+dy*sin(heading))/(dx*dx+dy*dy);
                c.steering=std::clamp(atan(steering.wheelbase*curvature)/radians,-steering.steering_degrees,steering.steering_degrees);
            }
            if(!corner_braking(kind)) {
                const double error=p.speed_kph/3.6-speed;
                integral=std::clamp(integral+.08*error*tick_dt,-.1,.4);
                c.throttle=std::clamp(.12+.20*error+integral,0.,1.);
                c.brake=error < -1. ? std::clamp(-.12*error,0.,1.) : 0.;
                c.gear=-2;
                c.clutch=-1.;
            }
        } else if(kind!=Maneuver::ride_bump && after_onset) {
            c.steering=p.steering_deg;
            if(kind==Maneuver::step_steer_braking) c.brake=p.brake_demand;
            if(kind==Maneuver::sine_steer) c.steering*=sin(std::numbers::pi*(time-p.onset));
        }
        return c;
    }

    double path_error(const Vec3& xyz) const {
        if(kind==Maneuver::double_lane_change) return fabs(xyz[0]-origin[0]-lane_offset(xyz[1]-origin[1]));
        if(kind==Maneuver::constant_radius || corner_braking(kind))
            return fabs(hypot_two(xyz[0]-origin[0]-p.radius_m,xyz[1]-origin[1])-p.radius_m);
        return 0.;
    }
};

}  // namespace fast_solver
