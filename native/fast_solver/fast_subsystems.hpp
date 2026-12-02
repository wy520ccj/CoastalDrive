#pragma once

#include "fast_rigid_body.hpp"
#include <numbers>

namespace fast_solver {

constexpr double radians=std::numbers::pi/180.;
constexpr double rpm_scale=60./(2.*std::numbers::pi);
using Wheels=std::array<double,4>;

struct SteeringParams {
    double steering_degrees, steering_response, steering_return, steering_rate;
    double wheelbase, front_track, suspension_kc_enabled;
    double static_toe_deg[2], bump_steer_gains[2], static_camber_deg[2], camber_jounce_gains[2];
    double camber_jounce_quad[2], camber_steer_gain;
};
struct BrakeParams {
    double response_time, target_slip, hysteresis, minimum_speed, release_rate, apply_rate, rate_gain;
    double brake_torque, front_brake_share;
};
struct TractionParams {
    double tcs_enabled, target_slip, hysteresis, slip_speed, prediction_time, release_rate, apply_rate;
    double rate_gain, brake_gain, maximum_brake;
};
struct StabilityParams {
    double minimum_speed, reference_response, yaw_gain, sideslip_gain, yaw_threshold, sideslip_threshold;
    double moment_threshold, engine_cut_gain, continuous_reference, front_weight_share, rear_lateral_stiffness;
};
struct PowertrainParams {
    double engine_axis[3], input_shaft_axis[3], downstream_axes[3][3];
    double downstream_inertias[3], drive_weights[4], differential_capacity[3], axle_torque_bias_ratios[2];
    double differential_damping[3], front_drive_share, final_drive, drivetrain_efficiency;
    double engine_inertia, input_shaft_inertia, wheel_inertia, reverse_gear_ratio;
    double gear_count, gear_ratios[12], torque_count, torque_curve[32][2];
    double idle_rpm, engine_redline_rpm, engine_braking, torque_response, engine_idle_torque_limit, engine_idle_response;
    double clutch_capacity, clutch_launch_response, clutch_release_time, clutch_engage_time, synchronizer_capacity;
    double game_speed_limits, reverse_force, reverse_speed, max_speed;
};
struct TireParams {
    Tire geometry;
    double tire_radial_stiffness[4], tire_radial_damping[4];
    double rolling_coefficient, tire_reference_load, tire_peak_load_exponent, longitudinal_load_exponent;
    double lateral_load_exponent, camber_load_exponent, longitudinal_stiffness;
    double lateral_stiffness[2], camber_stiffness[2], pacejka, p52[11];
    double tire_aligning_enabled, tire_contact_half_length, static_contact_speed, slip_speed;
    double rolling_transition_speed, tire_contact_stiffness, tire_contact_damping, tire_shape, tire_curvature;
};
struct VehicleParams {
    BodyParams body;
    SteeringParams steering;
    BrakeParams braking;
    TractionParams traction;
    StabilityParams stability;
    PowertrainParams powertrain;
    TireParams tire;
    LabNormalParameters suspension;
    double aerodynamic_factor, wind[3], tire_substeps;
};

struct Command {
    double steering=0., throttle=0., brake=0.;
    int gear=0, direction=1;
    double clutch=0.;
    int has_wheel_brakes=0;
    Wheels wheel_brakes{};
};
struct WheelState {
    double omega=0., feedback_omega=0., radius=0., longitudinal_speed=0., lateral_speed=0., steering=0.;
    double load=0., fx=0., fy=0., patch_kappa=0., patch_alpha=0., trail=0.;
    double kappa=0., alpha=0., grip=0., force_grip=0., brake_torque=0., force_radial=0.;
    double rotation=0., relative_omega=0., suspension_force=0.;
    double aligning_moment=0., contact_steering_work=0., force_residual=0., drive_torque=0., brake_capacity=0.;
    int force_contact_tick=0, sample_tick=0;
    Vec3 deformation{}, steering_angular{};
    bool road_support=false, sample_support=false;
    Hit contact{};
};

inline Wheels wheel_angles(double steering, const SteeringParams& p) {
    const double tangent=tan(steering*radians);
    if(tangent==0.) return {};
    const double radius=p.wheelbase/tangent, half_track=p.front_track/2.;
    return {atan(p.wheelbase/(radius+half_track))/radians,atan(p.wheelbase/(radius-half_track))/radians,0.,0.};
}

struct SteeringRack {
    double angle=0., velocity=0.;

    void advance(double target, double dt, const SteeringParams& p) {
        target=std::clamp(target,-p.steering_degrees,p.steering_degrees);
        const double omega=fabs(target)<fabs(angle) ? p.steering_return : p.steering_response;
        const double error=angle-target, transient=velocity+omega*error, decay=exp(-omega*dt);
        const double next=target+(error+transient*dt)*decay;
        velocity=std::clamp((velocity-omega*transient*dt)*decay,-p.steering_rate,p.steering_rate);
        angle+=std::clamp(next-angle,-p.steering_rate*dt,p.steering_rate*dt);
    }
};

inline void wheel_kinematics(const SteeringParams& p, double center, const double* q,
                             Wheels& applied, Wheels& inclination) {
    if(!p.suspension_kc_enabled) return;
    const auto base=wheel_angles(center,p);
    for(int i=0;i<4;++i) {
        const int axle=i/2, side=i%2 ? -1 : 1;
        const double toe=p.static_toe_deg[axle]+p.bump_steer_gains[axle]*q[i];
        const double camber=p.static_camber_deg[axle]+p.camber_jounce_gains[axle]*q[i]
                           +p.camber_jounce_quad[axle]*(q[i]*q[i]);
        applied[i]=base[i]+side*toe;
        inclination[i]=(-side*camber+(i<2 ? p.camber_steer_gain*applied[i] : 0.))*radians;
    }
}

inline Vec3 mechanical_axis(const Kinematics& k,double angle) {
    Vec3 axis;
    const double c=cos(angle*radians), s=sin(angle*radians);
    for(int j=0;j<3;++j) axis[j]=c*k.rotation[j][0]-s*k.rotation[j][1];
    return unit3(axis);
}

struct Brakes {
    Wheels requested{}, command{}, pressure{}, previous_slip{};
    std::array<bool,4> active{}, previous_valid{};

    void advance(const BrakeParams& p, bool enabled, const Wheels& requests, const WheelState (&wheels)[4], double dt) {
        const double gain=p.response_time==0. ? 1. : 1.-exp(-dt/p.response_time);
        for(int i=0;i<4;++i) {
            const auto& w=wheels[i];
            const double request=requests[i], speed=fabs(w.longitudinal_speed);
            requested[i]=request;
            const bool valid=w.sample_support && speed>=p.minimum_speed;
            const double slip=valid ? (speed-copysign(1.,w.longitudinal_speed)*w.radius*w.feedback_omega)/speed : 0.;
            const double predicted=slip+(valid&&previous_valid[i] ? p.response_time*(slip-previous_slip[i])/dt : 0.);
            active[i]=enabled && request>0. && valid && (active[i] || predicted>p.target_slip+p.hysteresis);
            const double prev=command[i];
            command[i]=request;
            if(active[i]) {
                command[i]=std::min(prev,request);
                const double error=p.target_slip-predicted;
                if(error < -p.hysteresis)
                    command[i]=fmax(0.,command[i]+fmax(-p.release_rate,p.rate_gain*error)*dt);
                else if(error > p.hysteresis)
                    command[i]=fmin(request,command[i]+fmin(p.apply_rate,p.rate_gain*error)*dt);
            }
            pressure[i]=p.response_time==0. ? command[i] : pressure[i]+(command[i]-pressure[i])*gain;
            previous_slip[i]=slip;
            previous_valid[i]=valid;
        }
    }
};

struct Traction {
    Wheels previous_slip{};
    std::array<bool,4> previous_valid{};
    double scale=1.;
    bool active=false;

    void advance(const VehicleParams& p, const WheelState (&wheels)[4], double pedal, int gear, Wheels& requests, bool use_feedback=true) {
        const auto& t=p.traction;
        const int dir=(gear>0)-(gear<0);
        const bool eligible=t.tcs_enabled && pedal>0. && dir && std::ranges::none_of(requests,[](double v){return v>0.;});
        double worst=-INFINITY;
        Wheels commands{};
        for(int i=0;i<4;++i) {
            const auto& w=wheels[i];
            const double omega=use_feedback ? w.feedback_omega : w.omega;
            const double slip=dir*(w.radius*omega-w.longitudinal_speed)/fmax(fabs(w.longitudinal_speed),t.slip_speed);
            if(eligible && w.sample_support && p.powertrain.drive_weights[i]>0.) {
                const double trend=previous_valid[i] ? (slip-previous_slip[i])/tick_dt : 0.;
                worst=fmax(worst,slip+t.prediction_time*trend);
                commands[i]=fmin(t.maximum_brake,t.brake_gain*fmax(0.,slip-t.target_slip));
            }
            previous_valid[i]=w.sample_support;
            previous_slip[i]=slip;
        }
        active=std::isfinite(worst) && (active || worst>t.target_slip+t.hysteresis);
        if(active) {
            const double rate=std::clamp(t.rate_gain*(t.target_slip-worst),-t.release_rate,t.apply_rate);
            scale=std::clamp(scale+rate*tick_dt,0.,1.);
            for(int i=0;i<4;++i) requests[i]=fmax(requests[i],commands[i]);
            active=scale<1. || std::ranges::any_of(commands,[](double v){return v!=0.;});
        } else scale=1.;
    }
};

struct Stability {
    double reference=0., scale=1.;

    void advance(const VehicleParams& p, bool enabled, const RigidBody& body, const Kinematics& k,
                 const WheelState (&wheels)[4], double steer, Wheels& requests) {
        const auto& s=p.stability;
        double v[3];
        matvec<3,3,true>(&k.rotation[0][0],body.linear_vel.data(),v);
        const double speed=v[1], yaw=lab_dot(body.angular_vel.data(),k.up), beta=atan2(v[0],fabs(speed));
        bool supported=false;
        double grip=0.;
        Wheels limits{}, arms{}, capacity{}, forces{}, terms{};
        const Vec3 origin=body.reference_position(k);
        for(int i=0;i<4;++i) {
            const auto& w=wheels[i];
            const double share=i<2 ? p.braking.front_brake_share : 1.-p.braking.front_brake_share;
            capacity[i]=p.braking.brake_torque*share/(2.*p.tire.geometry.radius);
            if(!w.sample_support) continue;
            supported=true;
            grip+=w.grip;
            limits[i]=fmin(capacity[i],w.grip);
            Vec3 tangent, point;
            for(int j=0;j<3;++j) {
                tangent[j]=sin(w.steering*radians)*k.rotation[j][0]+cos(w.steering*radians)*k.rotation[j][1];
                point[j]=w.contact.point[j]-origin[j];
            }
            const double normal=lab_dot(tangent.data(),w.contact.normal);
            for(int j=0;j<3;++j) tangent[j]-=normal*w.contact.normal[j];
            tangent=unit3(tangent);
            arms[i]=-copysign(1.,w.longitudinal_speed)*lab_dot(cross3(point.data(),tangent.data()).data(),k.up);
            forces[i]=fmin(requests[i]*capacity[i],limits[i]);
            terms[i]=forces[i]*arms[i];
        }
        const bool eligible=fabs(speed)>=s.minimum_speed && supported;
        double reference_beta=0.;
        if(eligible || (s.continuous_reference && supported && speed!=0.)) {
            const double limit=grip/(p.body.mass*fabs(speed));
            const double target=std::clamp(-speed*tan(steer*radians)/p.steering.wheelbase,-limit,limit);
            reference+=(target-reference)*(1.-exp(-tick_dt/s.reference_response));
            reference_beta=atan(-p.steering.wheelbase*s.front_weight_share*reference/fabs(speed)
                                 +p.body.mass*s.front_weight_share*speed*reference/(2.*s.rear_lateral_stiffness));
        } else reference=0.;
        scale=1.;
        if(!eligible || !enabled) return;
        const auto excess=[](double v,double t){ return copysign(fmax(0.,fabs(v)-t),v); };
        const double yaw_error=excess(reference-yaw,s.yaw_threshold), beta_error=excess(beta-reference_beta,s.sideslip_threshold);
        const double target=p.body.yaw_inertia*(s.yaw_gain*yaw_error-copysign(1.,speed)*s.sideslip_gain*beta_error);
        double remaining=target-compensated(terms.data(),4);
        if(fabs(remaining)<=s.moment_threshold) return;
        const double sign=copysign(1.,remaining);
        const auto base=forces;
        for(int i=0;i<4;++i) if(arms[i]*sign<0.) {
            const double release=fmin(forces[i],fabs(remaining/arms[i]));
            forces[i]-=release;
            remaining+=release*arms[i];
        }
        const bool rear=fabs(yaw)<fabs(reference) && yaw*reference>=0.;
        for(int j=0;j<4;++j) {
            const int i=(j+2*rear)%4;
            if(arms[i]*sign<=0.) continue;
            const double apply=fmin(limits[i]-forces[i],fabs(remaining/arms[i]));
            forces[i]+=apply;
            remaining-=apply*arms[i];
        }
        for(int i=0;i<4;++i) if(forces[i]!=base[i]) requests[i]=forces[i]/capacity[i];
        scale=fmax(0.,1.-s.engine_cut_gain*(fabs(yaw_error)/s.yaw_threshold+fabs(beta_error)/s.sideslip_threshold));
    }
};

struct Powertrain {
    enum Phase { engaged, releasing, synchronizing, engaging };
    explicit Powertrain(const PowertrainParams& params) : p(params), engine_omega(p.idle_rpm/rpm_scale),
                                                          rpm(p.idle_rpm), relative_omega(engine_omega) {}
    PowertrainParams p;
    int gear=1, pending_gear=1;
    Phase phase=engaged;
    double engine_omega, rpm, relative_omega;
    double shaft_omega=0., shaft_relative_omega=0., downstream_omega[3]{}, downstream_relative_omega[3]{};
    double cooldown=0., throttle=0., clutch=0., clutch_slip=0., engine_torque_request=0., engine_drag_coefficient=0.;

    double gear_ratio(int g) const { return g==0 ? 0. : (g<0 ? -p.reverse_gear_ratio : p.gear_ratios[g-1])*p.final_drive; }
    double ratio() const { return gear_ratio(gear); }
    double mechanical_ratio() const { return phase==synchronizing ? gear_ratio(pending_gear) : ratio(); }
    double capacity() const { return p.clutch_capacity*clutch; }

    double torque(double at_rpm) const {
        if(at_rpm<=p.torque_curve[0][0]) return p.torque_curve[0][1];
        for(int i=1;i<static_cast<int>(p.torque_count);++i) {
            const auto& lo=p.torque_curve[i-1];
            const auto& hi=p.torque_curve[i];
            if(at_rpm<=hi[0]) return lo[1]+(hi[1]-lo[1])*((at_rpm-lo[0])/(hi[0]-lo[0]));
        }
        return 0.;
    }

    void observe(const RigidBody& body,const Kinematics& k) {
        double angular[3];
        matvec<3,3,true>(&k.rotation[0][0],body.angular_vel.data(),angular);
        relative_omega=engine_omega-lab_dot(angular,p.engine_axis);
        shaft_relative_omega=shaft_omega-lab_dot(angular,p.input_shaft_axis);
        rpm=relative_omega*rpm_scale;
        for(int i=0;i<3;++i)
            downstream_relative_omega[i]=p.downstream_inertias[i] ? downstream_omega[i]-lab_dot(angular,p.downstream_axes[i]) : 0.;
    }

    void prepare(double speed,double driven,const Command& command,double scale) {
        const double pedal=command.throttle, dt=tick_dt;
        cooldown=fmax(0.,cooldown-dt);
        int request=(phase==releasing || phase==synchronizing) ? pending_gear : gear;
        if(command.gear!=-2) request=command.gear;
        else if(command.direction<0) request=-1;
        else if(command.direction>0 && request<=0) request=1;
        else if(gear>0 && phase==engaged && cooldown==0.) {
            if(rpm>3000.+2300.*pedal && fabs(clutch_slip)<2. && gear<p.gear_count) ++request;
            else if(rpm<1500. && gear>1) --request;
        }
        if(request!=pending_gear || (request!=gear && (phase==engaged || phase==engaging))) {
            pending_gear=request;
            phase=releasing;
        }
        throttle+=(pedal-throttle)*(1.-exp(-dt/p.torque_response));
        const double idle_speed=p.idle_rpm/rpm_scale;
        engine_drag_coefficient=p.engine_braking/fmax(fabs(relative_omega),idle_speed)*(1.-throttle);
        const double available=torque(rpm);
        double combustion=available*throttle;
        if(phase!=engaged) combustion*=.15;
        if(p.game_speed_limits) {
            if(gear<0) {
                combustion=fmin(combustion,p.reverse_force/(p.reverse_gear_ratio*p.final_drive*p.drivetrain_efficiency));
                combustion*=std::clamp(p.reverse_speed-fabs(speed),0.,1.);
            } else if(gear>0) combustion*=std::clamp((p.max_speed-fabs(speed))/2.,0.,1.);
        }
        const double idle=std::clamp(engine_drag_coefficient*relative_omega+
            p.engine_inertia*(idle_speed-relative_omega)/p.engine_idle_response,0.,p.engine_idle_torque_limit);
        engine_torque_request=(rpm>=p.engine_redline_rpm ? 0. : fmin(available,combustion+idle))*scale;
        double target=0.;
        if(phase!=releasing && phase!=synchronizing) {
            if(command.clutch>=0.) target=command.clutch;
            else if(command.brake<=0. && gear!=0) {
                const double launch=(p.idle_rpm+700.*throttle*fmax(0.,1.-fabs(speed)/6.))/rpm_scale;
                if(pedal==0.) target=ratio()*driven>idle_speed ? 1. : 0.;
                else if(ratio()*driven>=launch) target=1.;
                else target=std::clamp((engine_torque_request-engine_drag_coefficient*relative_omega+
                      p.engine_inertia*(relative_omega-launch)/p.clutch_launch_response)/p.clutch_capacity,0.,1.);
            }
        }
        const double change=dt/(target<clutch ? p.clutch_release_time : p.clutch_engage_time);
        clutch+=std::clamp(target-clutch,-change,change);
        if(phase==releasing && clutch==0.) {
            gear=0;
            phase=pending_gear ? synchronizing : engaged;
        } else if(phase==engaging && clutch==target) phase=engaged;
    }

    void accept_step(const State& state, const UnsprungFixed& fixed, const UnsprungDetails& details) {
        engine_omega=state[10];
        relative_omega=unsprung_dot(fixed.engine,state.data(),16);
        rpm=relative_omega*rpm_scale;
        shaft_omega=state[11];
        shaft_relative_omega=shaft_omega-lab_dot(state.data()+3,fixed.shaft_axis);
        clutch_slip=details.speed[0];
        for(int i=0;i<3;++i) downstream_omega[i]=p.downstream_inertias[i] ? details.down[i] : 0.;
        if(phase==synchronizing && fabs(details.speed[1])<=1.e-11) {
            gear=pending_gear;
            phase=engaging;
            cooldown=.8;
        }
    }

    void initialize_rolling_gear(double speed_mps,double wheel_radius,int target_gear) {
        if(target_gear>0 && target_gear<=static_cast<int>(p.gear_count)) {
            gear=pending_gear=target_gear;
            phase=engaged;
            cooldown=0.;
            clutch=1.;
            const double idle_omega=p.idle_rpm/rpm_scale;
            const double sync_omega=fmax(idle_omega,ratio()*speed_mps/wheel_radius);
            engine_omega=relative_omega=sync_omega;
            rpm=sync_omega*rpm_scale;
        }
        shaft_omega=shaft_relative_omega=ratio()*speed_mps/wheel_radius;
        for(int i=0;i<3;++i) {
            const double w=p.downstream_inertias[i]>0. ? p.final_drive*speed_mps/wheel_radius : 0.;
            downstream_omega[i]=downstream_relative_omega[i]=w;
        }
    }
};

inline double brush_trail(const TireParams& p, const WheelState& old,double grip,double cx,double cy,double cg,double gamma) {
    if(!p.tire_aligning_enabled || grip<=0. || fabs(old.longitudinal_speed)<p.static_contact_speed) return 0.;
    const double trial=hypot_two(cx*old.patch_kappa,-cy*tan(old.patch_alpha)+cg*sin(gamma));
    const double adhesion=1./fmax(1.,2.*trial/grip);
    return copysign(p.tire_contact_half_length*adhesion*(3.-2.*adhesion)/(3.*(2.-adhesion)),old.longitudinal_speed);
}

}  // namespace fast_solver


