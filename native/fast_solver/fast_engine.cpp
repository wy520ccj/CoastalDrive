#define FAST_ENGINE_BUILD
#include "fast_engine.hpp"
#include <atomic>
#include <chrono>
#include <thread>
#include <memory>
#include <mutex>
#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#include <windows.h>
#include <numeric>
#include <string>
#include <unordered_map>

namespace fast_solver {
namespace {

using Clock=std::chrono::steady_clock;

double seconds(Clock::time_point start) {
    return std::chrono::duration<double>(Clock::now()-start).count();
}

void prepare_material(Material& material,const TireParams& p) {
    material.reference_load=p.tire_reference_load;
    material.peak_exponent=p.tire_peak_load_exponent;
    material.long_exponent=p.longitudinal_load_exponent;
    material.lateral_exponent=p.lateral_load_exponent;
    material.camber_exponent=p.camber_load_exponent;
    material.long_stiffness=p.longitudinal_stiffness;
    material.pacejka=p.pacejka;
    std::copy_n(p.lateral_stiffness,2,material.lateral_stiffness);
    std::copy_n(p.camber_stiffness,2,material.camber_stiffness);
    std::copy_n(p.tire_radial_stiffness,4,material.radial_k);
    std::copy_n(p.tire_radial_damping,4,material.radial_d);
    std::copy_n(p.p52,11,material.p52);
}

void make_drivetrain(const Powertrain& drive,const Kinematics& k,UnsprungFixed& f) {
    const auto& p=drive.p;
    matvec<3,3>(&k.rotation[0][0],p.engine_axis,f.engine_axis);
    matvec<3,3>(&k.rotation[0][0],p.input_shaft_axis,f.shaft_axis);
    for(int j=0;j<3;++j) {
        f.engine[3+j]=-f.engine_axis[j];
        f.ports[0][3+j]=f.shaft_axis[j]-f.engine_axis[j];
    }
    f.engine[10]=f.ports[0][10]=1.;
    f.ports[0][11]=-1.;
    const double weights[3][4]={{p.drive_weights[0],p.drive_weights[1],p.drive_weights[2],p.drive_weights[3]},
                                 {.5,.5,0.,0.},{0.,0.,.5,.5}};
    for(int i=0;i<4;++i) {
        std::copy_n(f.axes[i],3,f.ports[3+i]+3);
        f.ports[3+i][12+i]=1.;
    }
    for(int i=0;i<3;++i) {
        matvec<3,3>(&k.rotation[0][0],p.downstream_axes[i],f.downstream_axes[i]);
        f.old_down[i]=drive.downstream_omega[i];
        f.downstream_inertias[i]=p.downstream_inertias[i];
    }
    for(int j=0;j<16;++j) {
        for(int i=0;i<4;++i) f.ports[2][j]+=f.ratio*p.drive_weights[i]*f.ports[3+i][j];
        f.ports[1][j]=(j==11 ? 1. : j>=3 && j<6 ? -f.shaft_axis[j-3] : 0.)-f.ports[2][j];
        f.ports[7][j]=f.ports[3][j]-f.ports[4][j];
        f.ports[8][j]=f.ports[5][j]-f.ports[6][j];
        f.ports[9][j]=.5*(f.ports[3][j]+f.ports[4][j]-f.ports[5][j]-f.ports[6][j]);
        for(int i=0;i<3;++i) {
            for(int wheel=0;wheel<4;++wheel)
                f.downstream[i][j]+=p.final_drive*weights[i][wheel]*f.ports[3+wheel][j];
            if(j>=3 && j<6) f.downstream[i][j]+=f.downstream_axes[i][j-3];
        }
    }
}

bool port_response(UnsprungFixed& f) {
    // The mass matrix is symmetric positive definite. Factor it once for all ten ports.
    double lower[16][16]{};
    for(int i=0;i<16;++i) {
        for(int j=0;j<=i;++j) {
            double term=f.inertia[i][j];
            for(int k=0;k<j;++k) term-=lower[i][k]*lower[j][k];
            if(i==j && !(term>0.)) return false;
            lower[i][j]=i==j ? sqrt(term) : term/lower[j][j];
        }
    }
    for(int port=0;port<10;++port) {
        double projected[16];
        for(int i=0;i<16;++i) {
            double term=f.ports[port][i];
            for(int j=0;j<i;++j) term-=lower[i][j]*projected[j];
            projected[i]=term/lower[i][i];
        }
        f.response[port]=dot_product<16>(projected,projected);
    }
    return true;
}

struct SettledState {
    explicit SettledState(const VehicleParams& v) : body(v.body), drive(v.powertrain) {}
    RigidBody body;
    Powertrain drive;
    SteeringRack steering;
    Brakes brakes;
    Traction traction;
    Stability stability;
    WheelState wheels[4]{};
    Material material{};
    Matrix jacobian{}, inverse_jacobian{};
    SolveResult result{};
    double seed_dt=0.,seed_ratio=0.,last_errors[3]{};
    bool seed_sync=false,seed_valid=false,inv_valid=false,pending=false;
    int tick=0;
    double observed_yaw=0., observed_beta=0.;
    Vec3 previous_velocity{}, previous_cg_velocity{};
    double previous_wheel_speeds[4]{};
    Vec3 last_air_velocity{}, last_air_force{};
    double last_throttle=0., last_brake=0., last_aero_drag=0., last_rolling_drag=0.;

    double residual[3]{};
};

// The DLL can be loaded into Python processes with an older MSVC runtime.
// SRW locks keep cache locking independent of that runtime's mutex layout.
class SettleLock {
    SRWLOCK lock_ = SRWLOCK_INIT;
public:
    void lock() { AcquireSRWLockExclusive(&lock_); }
    void unlock() { ReleaseSRWLockExclusive(&lock_); }
};

struct SettleEntry {
    SettleLock mutex;
    std::unique_ptr<SettledState> state;
};

class SettleCache {
public:
    std::shared_ptr<SettleEntry> find(const VehicleParams& v,const ScenarioParams& s) {
        std::string key;
        const auto append=[&](const auto& value) {
            key.append(reinterpret_cast<const char*>(&value),sizeof(value));
        };
        append(v);
        append(s.friction);
        append(s.abs_enabled);
        append(s.esc_enabled);
        // Split-mu is installed before the reference settling phase.
        const bool split=s.maneuver==static_cast<double>(Maneuver::split_braking);
        append(split);
        if(split) append(s.right_friction);
        // Pointer bytes distinguish ABI configurations. Curve contents protect against
        // stale entries when an allocator reuses a released curve address.
        const auto curves=[&](const LabNormalCurve (&set)[4]) {
            for(const auto& curve:set) if(curve.count>0) {
                const auto knots=static_cast<std::size_t>(curve.count);
                for(const double* data:{curve.q,curve.x,curve.m}) if(data)
                    key.append(reinterpret_cast<const char*>(data),knots*sizeof(double));
                for(const double* data:{curve.square,curve.cubic}) if(data)
                    key.append(reinterpret_cast<const char*>(data),(knots-1)*sizeof(double));
            }
        };
        if(v.suspension.installation) {
            curves(v.suspension.spring);
            curves(v.suspension.damper);
        }
        if(v.suspension.nonlinear_damper) curves(v.suspension.force);
        std::lock_guard lock(mutex_);
        if(const auto found=entries_.find(key); found!=entries_.end()) return found->second;
        if(entries_.size()>=128) entries_.erase(entries_.begin());
        return entries_.emplace(std::move(key),std::make_shared<SettleEntry>()).first->second;
    }

private:
    SettleLock mutex_;
    std::unordered_map<std::string,std::shared_ptr<SettleEntry>> entries_;
};

SettleCache settle_cache;

class Engine : private SettledState {
public:
    Engine(const VehicleParams& vehicle,const ScenarioParams& scenario)
        : SettledState(vehicle), v(vehicle), s(scenario),
          maneuver{s,static_cast<Maneuver>(static_cast<int>(s.maneuver))} {
        prepare_material(material,v.tire);
        for(auto& w:wheels) w.radius=v.tire.geometry.radius;
    }

    int run(const Surface* road,int count,const int* ids,SampleRow* samples,int capacity,RunSummary& summary);
    int initialize(const Surface* road,int count,const int* ids);
    int advance(const Command* command,SampleRow& row);
    SessionSnapshot full_snapshot() const;
    void set_mu_jump(bool active_jump) {
        maneuver.mu_jump_override=true;
        maneuver.mu_jump_active=active_jump;
    }
    int gears() const { return static_cast<int>(v.powertrain.gear_count); }
    bool done() const {
        if(summary.status) return true;
        if(s.unbounded_session!=0.) return false;
        return summary.stopped || summary.ticks>=max_ticks;
    }
    RunSummary summary{};
    SampleRow previous{};

private:
    VehicleParams v;
    ScenarioParams s;
    ManeuverState maneuver;
    std::unique_ptr<JointSolver> active;
    std::vector<int> body_ids;
    int initial=0, max_ticks=0;

    int settle();
    void read_state(const Kinematics& k,State& state) const {
        std::copy_n(body.linear_vel.data(),3,state.data());
        std::copy_n(body.angular_vel.data(),3,state.data()+3);
        std::copy_n(k.relative,4,state.data()+6);
        state[10]=drive.engine_omega;
        state[11]=drive.shaft_omega;
        for(int i=0;i<4;++i) {
            state[12+i]=wheels[i].omega;
            state[16+2*i]=wheels[i].fx;
            state[17+2*i]=wheels[i].fy;
        }
    }

    double heading(const Kinematics& k) const { return atan2(-k.rotation[0][1],k.rotation[1][1]); }

    double speed(const Kinematics& k) const {
        const double h=heading(k);
        return -sin(h)*body.linear_vel[0]+cos(h)*body.linear_vel[1];
    }

    void observe(JointSolver& solver);
    void initialize_rolling(JointSolver& solver,double speed);
    int step(JointSolver& solver,const int* ids,const Command& c,RunSummary& summary);
    int substep(JointSolver& solver,const int* ids,Wheels angles,double dt,bool accumulate=false);
    SampleRow sample(const Command& cmd,int initial_tick) const;
};

void Engine::observe(JointSolver& solver) {
    PhaseTimer timer(Phase::subsystems_and_observe);
    const auto k=body.read_kinematics();
    const auto surface=wheel_material(s,maneuver,v.tire);
    drive.observe(body,k);
    for(int i=0;i<4;++i) {
        auto& w=wheels[i];
        const Vec3 axis=mechanical_axis(k,w.steering);
        w.contact=solver.road_contact(body.centers[i],axis.data(),i);
        const auto frame=contact_frame(w.contact,body.centers[i],axis.data(),k.up,v.tire.geometry);
        Vec3 offset=frame.offset, angular=body.angular_vel;
        const double rel=w.omega+lab_dot(body.angular_vel.data(),axis.data());
        for(int j=0;j<3;++j) {
            offset[j]-=w.trail*frame.tangent[j];
            if(pending) angular[j]+=w.steering_angular[j];
        }
        const auto surface_speed=[&](const Vec3& arm,const Vec3& direction) {
            Vec3 velocity=cross3(angular.data(),arm.data());
            const auto spin=cross3(axis.data(),arm.data());
            for(int j=0;j<3;++j) velocity[j]=(body.speeds[i][j]+velocity[j])-rel*spin[j];
            return lab_dot(velocity.data(),direction.data());
        };
        const double sx=surface_speed(frame.offset,frame.tangent),sy=surface_speed(offset,frame.lateral);
        w.radius=lab_dot(axis.data(),cross3(frame.offset.data(),frame.tangent.data()).data());
        w.longitudinal_speed=sx+w.radius*w.omega;
        w.lateral_speed=sy;
        w.sample_support=w.contact.surface>=0. && w.load>0.;
        const double denominator=fmax(fabs(w.longitudinal_speed),v.tire.slip_speed);
        w.relative_omega=rel;
        w.sample_tick=tick;
        w.kappa=w.sample_support ? -sx/denominator : NAN;
        w.alpha=w.sample_support ? atan2(sy,denominator) : NAN;
        UnsprungConfiguration geometry{};
        tire_material(material,i,w.sample_support ? w.load : 0.,geometry,contact_mu(surface,w.contact,i));
        w.grip=geometry.parameters[i][0];
    }
}

void Engine::initialize_rolling(JointSolver& solver,double speed_mps) {
    const auto k=body.read_kinematics();
    UnsprungFixed f{};
    f.ratio=drive.mechanical_ratio();
    for(int i=0;i<4;++i) {
        const auto axis=mechanical_axis(k,0.);
        std::copy_n(axis.data(),3,f.axes[i]);
    }
    make_drivetrain(drive,k,f);
    for(int j=0;j<3;++j) body.linear_vel[j]=k.rotation[j][1]*speed_mps;
    for(int i=0;i<4;++i) {
        Vec3 arm;
        for(int j=0;j<3;++j) arm[j]=body.centers[i][j]-body.position[j];
        const auto spin=cross3(body.angular_vel.data(),arm.data());
        for(int j=0;j<3;++j) body.speeds[i][j]=body.linear_vel[j]+spin[j]+k.relative[i]*k.up[j];
        const auto hit=solver.road_contact(body.centers[i],f.axes[i],i);
        const auto frame=contact_frame(hit,body.centers[i],f.axes[i],k.up,v.tire.geometry);
        const double radius=lab_dot(f.axes[i],cross3(frame.offset.data(),frame.tangent.data()).data());
        Vec3 surface=cross3(body.angular_vel.data(),frame.offset.data());
        for(int j=0;j<3;++j) surface[j]+=body.speeds[i][j];
        wheels[i].omega=lab_dot(surface.data(),frame.tangent.data())/radius-lab_dot(body.angular_vel.data(),f.axes[i]);
    }
    State state{};
    read_state(k,state);
    drive.shaft_omega=unsprung_dot(f.ports[2],state.data(),16)+lab_dot(f.shaft_axis,state.data()+3);
    for(int i=0;i<3;++i)
        drive.downstream_omega[i]=f.downstream_inertias[i] ? unsprung_dot(f.downstream[i],state.data(),16) : 0.;
    if(s.initial_gear>0.) {
        drive.initialize_rolling_gear(speed_mps,v.tire.geometry.radius,static_cast<int>(s.initial_gear));
    }
    seed_valid=inv_valid=pending=false;
    observe(solver);
}

int Engine::substep(JointSolver& solver,const int* ids,Wheels angles,double dt,bool accumulate) {
    PhaseTimer timer(Phase::mechanics);
    const auto k=body.read_kinematics();
    const auto surface=wheel_material(s,maneuver,v.tire);
    State state{}, scale{}, rows{};
    read_state(k,state);
    MotionConfig motion{};
    motion.dt=dt;
    for(int i=0;i<4;++i) motion.compression[i]=k.q[i]+v.body.unsprung_reference[i];
    Wheels inclination{};
    wheel_kinematics(v.steering,steering.angle,motion.compression,angles,inclination);
    Mechanics mechanics;
    if(!fast_assemble_mechanics(v.body.sprung_mass,v.body.wheel_masses,v.body.wheel_arms,&v.body.inertia[0][0],
                              &k.rotation[0][0],k.q,state.data(),&mechanics)) return -2;
    std::memcpy(motion.centers,body.centers,sizeof(motion.centers));
    std::memcpy(motion.position,body.position.data(),sizeof(motion.position));
    std::memcpy(motion.guide,k.up,sizeof(motion.guide));
    std::memcpy(motion.jacobians,mechanics.jacobians,sizeof(motion.jacobians));
    body.velocity_bias(k,dt,motion.bias);

    UnsprungFixed f{};
    f.dt=dt;
    f.ratio=drive.mechanical_ratio();
    f.synchronizing=drive.phase==Powertrain::synchronizing;
    f.body_gyro=true;
    f.share=v.powertrain.front_drive_share;
    f.final_drive=v.powertrain.final_drive;
    f.efficiency=v.powertrain.drivetrain_efficiency;
    f.clutch=drive.capacity();
    f.sync_capacity=v.powertrain.synchronizer_capacity;
    f.engine_torque=drive.engine_torque_request;
    f.engine_drag=drive.engine_drag_coefficient;
    f.engine_inertia=v.powertrain.engine_inertia;
    f.shaft_inertia=v.powertrain.input_shaft_inertia;
    f.wheel_inertia=v.powertrain.wheel_inertia;
    f.rolling_speed=v.tire.rolling_transition_speed;
    f.slip_speed=v.tire.slip_speed;
    f.stiffness=v.tire.tire_contact_stiffness;
    f.damping=v.tire.tire_contact_damping;
    f.shape=v.tire.tire_shape;
    f.curvature=v.tire.tire_curvature;
    std::memcpy(f.arms,mechanics.arms,sizeof(f.arms));
    std::memcpy(f.guides,mechanics.guides,sizeof(f.guides));
    std::memcpy(f.world_inertia,mechanics.inertia,sizeof(f.world_inertia));
    std::memcpy(f.start_angular,body.angular_vel.data(),sizeof(f.start_angular));
    std::memcpy(f.capacity,v.powertrain.differential_capacity,sizeof(f.capacity));
    std::memcpy(f.bias,v.powertrain.axle_torque_bias_ratios,sizeof(f.bias));
    std::memcpy(f.viscosity,v.powertrain.differential_damping,sizeof(f.viscosity));
    for(int i=0;i<4;++i) {
        const auto axis=mechanical_axis(k,angles[i]);
        std::copy_n(axis.data(),3,f.axes[i]);
        const double share=i<2 ? v.braking.front_brake_share : 1.-v.braking.front_brake_share;
        f.brakes[i]=v.braking.brake_torque*share/2.*brakes.pressure[i];
    }
    make_drivetrain(drive,k,f);

    for(int i=0;i<10;++i) std::copy_n(mechanics.mass[i],10,f.inertia[i]);
    f.inertia[10][10]=f.engine_inertia;
    f.inertia[11][11]=f.shaft_inertia;
    for(int i=12;i<16;++i) f.inertia[i][i]=f.wheel_inertia;
    for(int i=0;i<16;++i) {
        f.momentum[i]=unsprung_dot(f.inertia[i],state.data(),16);
        for(int rotor=0;rotor<3;++rotor) f.momentum[i]+=f.downstream[rotor][i]*(f.downstream_inertias[rotor]*f.old_down[rotor]);
        for(int j=0;j<16;++j)
            for(int rotor=0;rotor<3;++rotor)
                f.inertia[i][j]+=f.downstream[rotor][i]*(f.downstream_inertias[rotor]*f.downstream[rotor][j]);
    }
    if(!port_response(f)) return -2;

    Vec3 relative_air;
    for(int j=0;j<3;++j) relative_air[j]=body.linear_vel[j]-v.wind[j];
    const double drag=v.aerodynamic_factor*norm3(relative_air.data());
    for(int j=0;j<3;++j) {
        f.known[j]=-drag*relative_air[j];
        last_air_velocity[j]=relative_air[j];
        last_air_force[j]=f.known[j];
    }
    last_aero_drag=norm3(last_air_force.data());
    f.known[2]-=v.body.sprung_mass*gravity;
    std::memcpy(material.arms,f.arms,sizeof(material.arms));
    std::memcpy(material.guides,f.guides,sizeof(material.guides));
    std::memcpy(material.brakes,f.ports+3,sizeof(material.brakes));
    std::memcpy(motion.axes,f.axes,sizeof(motion.axes));
    for(int i=0;i<4;++i) {
        const auto& wheel=wheels[i];
        const double mass=v.body.wheel_masses[i];
        f.wheel_known[i][2]=-mass*gravity;
        for(int j=0;j<10;++j) {
            double correction=0.;
            for(int a=0;a<3;++a) correction+=mechanics.jacobians[i][a][j]*
                (mass*(body.speeds[i][a]-mechanics.wheel_velocity[i][a]-motion.bias[i][a]));
            f.momentum[j]+=correction;
            f.known[j]+=mechanics.jacobians[i][2][j]*f.wheel_known[i][2];
        }
        const auto old_axis=mechanical_axis(k,wheel.steering);
        const auto hit=solver.road_contact(body.centers[i],f.axes[i],i);
        const auto initial=solver.road_contact(body.centers[i],old_axis.data(),i+4);
        material.target_deflection[i]=deflection(hit,v.tire.geometry);
        material.initial_deflection[i]=material.previous_deflection[i]=deflection(initial,v.tire.geometry);
        material.target_body[i]=hit.plane && hit.surface>=0. ? ids[static_cast<int>(hit.surface)] : -1.;
        material.target_offset[i]=hit.offset;
        std::copy_n(hit.normal,3,material.target_normal[i]);
        for(int j=0;j<3;++j) material.steering[i][j]=-(angles[i]-wheel.steering)*radians/dt*k.up[j];
        const auto steer_torque=cross3(material.steering[i],f.axes[i]);
        for(int j=0;j<3;++j) f.known[3+j]+=f.wheel_inertia*wheel.omega*steer_torque[j];
        std::copy_n(wheel.deformation.data(),3,material.deformation[i]);

        const double old_load=wheel.road_support && hit.surface>=0. ? wheel.load : 0.;
        UnsprungConfiguration old{};
        tire_material(material,i,old_load,old,contact_mu(surface,hit,i));
        const double gamma=inclination[i];
        const double cg=old_load>0. && gamma!=0. ? material.camber_stiffness[i/2]*
            pow(old_load/material.reference_load,material.camber_exponent)*
            fmin(1.,fabs(wheel.longitudinal_speed)/f.slip_speed) : 0.;
        const auto& p=old.parameters[i];
        material.trails[i]=brush_trail(v.tire,wheel,p[0],p[1],p[2],cg,gamma);

        const auto frame=contact_frame(hit,body.centers[i],f.axes[i],k.up,v.tire.geometry);
        double row[16]{}, steer_velocity;
        const double radius=tangent_port(material,i,f.axes[i],frame.tangent.data(),frame.offset.data(),row,steer_velocity);
        const double wheel_speed=radius*wheel.omega;
        const double vx=unsprung_dot(row,state.data(),16)+wheel_speed;
        f.rolling[i]=fmax(fabs(vx),fabs(wheel_speed))>=v.tire.static_contact_speed;
        material.camber_factor[i]=f.rolling[i] && gamma!=0. ? sin(gamma)*fmin(1.,
            fabs(vx+steer_velocity+guide_component(motion.bias[i],frame.tangent.data()))/f.slip_speed) : 0.;
    }
    for(int i=0;i<34;++i) {
        scale[i]=i<10 ? 1. : i<16 ? 100. : i<24 ? 1000. : 100.;
        rows[i]=i<16 ? fmax(f.inertia[i][i]*scale[i],1.) : scale[i];
    }
    const bool seed_match=seed_valid && seed_dt==dt && seed_ratio==f.ratio && seed_sync==static_cast<bool>(f.synchronizing);
    const Matrix* seed=seed_match ? &jacobian : nullptr;
    bool use_inv=seed_match && inv_valid;
    JointOutput output;
    result={};
    timer.finish();
    int status=solver.solve(f,motion,ids,v.suspension,material,scale.data(),rows.data(),seed,state,jacobian,result,
                            {.polish=false},&surface,&output,&inverse_jacobian,&use_inv);
    if(status) {
        // 仅在首次求解失败时清除陈旧雅可比并启用近零速齿轮损耗连续过渡，保持常态收敛路径逐位不变且残差门槛不放宽。
        seed_valid=false;
        inv_valid=false;
        use_inv=false;
        result={};
        const double loss_transition=fabs(f.ratio)*v.tire.static_contact_speed/v.tire.geometry.radius;
        status=solver.solve(f,motion,ids,v.suspension,material,scale.data(),rows.data(),nullptr,state,jacobian,result,
                            {.polish=false,.gear_loss_transition=loss_transition},&surface,&output,&inverse_jacobian,&use_inv);
    }
    if(status) return status;
    PhaseTimer integration(Phase::motion);
    seed_dt=dt;
    seed_ratio=f.ratio;
    seed_sync=f.synchronizing;
    seed_valid=result.has_jacobian;
    inv_valid=use_inv;
    drive.accept_step(state,f,output.details);
    last_rolling_drag=0.;
    for(int i=0;i<4;++i) {
        auto& w=wheels[i];
        const auto& contact=output.details.contact[i];
        const auto& g=output.geometry;
        w.feedback_omega=w.omega=state[12+i];
        w.relative_omega=state[12+i]+lab_dot(state.data()+3,f.axes[i]);
        w.rotation+=w.relative_omega*dt;
        w.radius=g.radii[i];
        w.longitudinal_speed=output.details.surface[i][0]+w.radius*w.omega;
        w.lateral_speed=output.details.surface[i][1];
        w.steering=angles[i];
        w.load=g.normal[i];
        w.suspension_force=g.suspension[i];
        w.road_support=w.load>0. && output.end[i].surface>=0.;
        w.force_radial=deflection(output.end[i],v.tire.geometry);
        w.fx=state[16+2*i];
        w.fy=state[17+2*i];
        w.brake_capacity=f.brakes[i];
        w.brake_torque=state[27+i];
        w.force_grip=g.parameters[i][0];
        w.force_residual=result.errors[1];
        w.force_contact_tick=tick+1;
        w.patch_kappa=w.road_support ? contact.kappa : 0.;
        w.patch_alpha=w.road_support
            ? atan2(-contact.patch[1],fmax(fabs(w.longitudinal_speed),v.tire.slip_speed))
            : 0.;
        w.trail=material.trails[i];
        w.aligning_moment=w.trail*w.fy;
        const double steer_work=-dt*(w.fx*g.steering[i][0]+w.fy*g.steering[i][1]+w.load*g.steering[i][2]);
        w.contact_steering_work=(accumulate ? w.contact_steering_work : 0.)+steer_work;
        if(w.radius!=0.) last_rolling_drag+=fabs(output.details.rolling[i])/fabs(w.radius);
        for(int j=0;j<3;++j) {
            w.deformation[j]=contact.elastic[0]*output.basis[i][0][j]+contact.elastic[1]*output.basis[i][1][j];
            w.steering_angular[j]=material.steering[i][j];
        }
    }
    // LabExperiment publishes yaw and beta immediately after applying body impulses.
    // Gyro and guide reactions affect the state used for the next mechanical substep.
    double angular_change[3];
    for(int j=0;j<3;++j) {
        angular_change[j]=output.details.body_torque[j]-f.external_torque[j];
        for(int i=0;i<3;++i)
            angular_change[j]-=f.downstream[i][3+j]*f.downstream_inertias[i]*(output.details.down[i]-f.old_down[i])/dt;
    }
    unsprung_solve3(f.world_inertia,angular_change);
    observed_yaw=body.angular_vel[2]+dt*angular_change[2];
    const auto& spring=output.geometry.suspension;
    const double spring_delta=dt*compensated(spring,4)/v.body.sprung_mass;
    Vec3 velocity=body.linear_vel;
    for(int j=0;j<3;++j) velocity[j]+=spring_delta*k.up[j];
    double local[3];
    matvec<3,3,true>(&k.rotation[0][0],velocity.data(),local);
    observed_beta=fabs(local[1])>1. ? atan2(local[0],fabs(local[1]))/radians : 0.;
    body.integrate(state.data(),output.motion,dt);
    pending=true;
    return 0;
}

int Engine::step(JointSolver& solver,const int* ids,const Command& c,RunSummary& summary) {
    PhaseTimer timer(Phase::subsystems_and_observe);
    const auto k=body.read_kinematics();
    previous_velocity=body.linear_vel;
    previous_cg_velocity=body.center_of_mass(true);
    for(int i=0;i<4;++i) previous_wheel_speeds[i]=body.speeds[i][2];
    steering.advance(c.steering,tick_dt,v.steering);
    const auto target=wheel_angles(steering.angle,v.steering);
    Wheels requests=c.has_wheel_brakes ? c.wheel_brakes : Wheels{c.brake,c.brake,c.brake,c.brake};
    traction.advance(v,wheels,c.throttle,drive.gear,requests,pending);
    stability.advance(v,s.esc_enabled!=0.,body,k,wheels,steering.angle,requests);
    Wheels turn=target, inclination{};
    double compression[4];
    for(int i=0;i<4;++i) compression[i]=k.q[i]+v.body.unsprung_reference[i];
    wheel_kinematics(v.steering,steering.angle,compression,turn,inclination);
    double driven=0.;
    for(int i=0;i<4;++i) {
        const auto axis=mechanical_axis(k,turn[i]);
        driven+=v.powertrain.drive_weights[i]*(wheels[i].omega+lab_dot(body.angular_vel.data(),axis.data()));
    }
    drive.observe(body,k);
    drive.prepare(speed(k),driven,c,fmin(traction.scale,stability.scale));
    brakes.advance(v.braking,s.abs_enabled!=0.,requests,wheels,tick_dt);
    last_throttle=c.throttle;
    last_brake=c.brake;
    const int steps=static_cast<int>(v.tire_substeps);
    const Wheels start{wheels[0].steering,wheels[1].steering,wheels[2].steering,wheels[3].steering};
    timer.finish();
    const double sub_dt=tick_dt/steps;
    Wheels prev_angles=start;
    for(int i=0;i<steps;++i) {
        Wheels angles=target;
        if(steps>1) for(int j=0;j<2;++j) angles[j]=start[j]+(target[j]-start[j])*(i+1)/steps;
        int status=substep(solver,ids,angles,sub_dt,i>0);
        if(status) {
            // 首次子步仍未收敛时按同一物理方程与严格残差门槛做精确半步细分，不放宽精度、不加虚假阻尼。
            seed_valid=false;
            inv_valid=false;
            Wheels mid_angles=angles;
            for(int j=0;j<2;++j) mid_angles[j]=.5*(prev_angles[j]+angles[j]);
            status=substep(solver,ids,mid_angles,.5*sub_dt,i>0);
            if(!status) {
                for(int j=0;j<3;++j) {
                    summary.residual[j]=fmax(summary.residual[j],result.errors[j]);
                    last_errors[j]=result.errors[j];
                }
                status=substep(solver,ids,angles,.5*sub_dt,true);
            }
        }
        if(status) {
            std::copy_n(result.errors,3,summary.residual);
            ++summary.solver_failures;
            return status;
        }
        for(int j=0;j<3;++j) {
            summary.residual[j]=fmax(summary.residual[j],result.errors[j]);
            last_errors[j]=result.errors[j];
        }
        prev_angles=angles;
    }
    ++tick;
    observe(solver);
    return 0;
}

SampleRow Engine::sample(const Command& c,int initial_tick) const {
    PhaseTimer timer(Phase::subsystems_and_observe);
    const auto k=body.read_kinematics();
    const auto position=body.reference_position(k);
    const auto cm=body.center_of_mass(false), cv=body.center_of_mass(true);
    Vec3 acceleration, cg_acceleration;
    for(int j=0;j<3;++j) {
        acceleration[j]=(body.linear_vel[j]-previous_velocity[j])/tick_dt;
        cg_acceleration[j]=(cv[j]-previous_cg_velocity[j])/tick_dt;
    }
    double local_a[3],local_cg_a[3],local_cv[3];
    matvec<3,3,true>(&k.rotation[0][0],acceleration.data(),local_a);
    matvec<3,3,true>(&k.rotation[0][0],cg_acceleration.data(),local_cg_a);
    matvec<3,3,true>(&k.rotation[0][0],cv.data(),local_cv);
    SampleRow row{};
    row.time=(tick-initial_tick)*tick_dt;
    row.tick=tick;
    row.speed=speed(k)*3.6;
    row.pos_x=position[0]; row.pos_y=position[1]; row.pos_z=position[2];
    row.yaw=observed_yaw; row.beta=observed_beta;
    row.heading=heading(k)/radians;
    row.roll=atan2(-k.rotation[2][0],k.rotation[2][2])/radians;
    row.horizontal_speed=hypot_two(body.linear_vel[0],body.linear_vel[1]);
    row.sprung_z=body.position[2]; row.sprung_vz=body.linear_vel[2];
    row.sprung_az=acceleration[2];
    row.cg_pos_x=cm[0]; row.cg_pos_y=cm[1]; row.cg_speed=local_cv[1]*3.6;
    row.cg_ax=local_cg_a[1]; row.cg_ay=local_cg_a[0];
    row.cg_beta=hypot_two(cv[0],cv[1])>1. ? atan2(local_cv[0],fabs(local_cv[1]))/radians : NAN;
    row.ax=local_a[1]; row.ay=local_a[0];
    row.steering=steering.angle; row.steering_request=c.steering;
    row.throttle=c.throttle; row.brake=c.brake; row.engine_throttle=drive.throttle;
    row.rpm=drive.rpm; row.gear=drive.gear; row.clutch=drive.clutch;
    row.path_error=maneuver.path_error(position);
    for(int i=0;i<4;++i) {
        const auto& w=wheels[i];
        row.load[i]=w.load; row.pressure[i]=brakes.pressure[i]; row.abs[i]=brakes.active[i];
        row.omega[i]=w.feedback_omega; row.fx[i]=w.fx; row.fy[i]=w.fy;
        row.kappa[i]=w.kappa; row.alpha[i]=w.alpha;
        row.grip[i]=w.grip; row.force_grip[i]=w.force_grip; row.trail[i]=w.trail;
        row.hub_z[i]=body.centers[i][2]; row.hub_vz[i]=body.speeds[i][2];
        row.hub_az[i]=(body.speeds[i][2]-previous_wheel_speeds[i])/tick_dt;
        row.travel[i]=k.q[i]+v.body.unsprung_reference[i]; row.travel_rate[i]=k.relative[i];
        row.radial[i]=deflection(w.contact,v.tire.geometry);
        row.force_radial[i]=pending ? w.force_radial : row.radial[i];
        row.brake_torque[i]=w.brake_torque;
    }
    std::copy_n(last_errors,3,row.residual);
    return row;
}

SessionSnapshot Engine::full_snapshot() const {
    const auto k=body.read_kinematics();
    const auto position=body.reference_position(k);
    const auto cm=body.center_of_mass(false), cv=body.center_of_mass(true);
    const auto surface=wheel_material(s,maneuver,v.tire);
    const bool stepped=summary.ticks>0.;
    Vec3 acceleration{}, cg_acceleration{};
    if(stepped) {
        for(int j=0;j<3;++j) {
            acceleration[j]=(body.linear_vel[j]-previous_velocity[j])/tick_dt;
            cg_acceleration[j]=(cv[j]-previous_cg_velocity[j])/tick_dt;
        }
    }
    double local_a[3]{};
    matvec<3,3,true>(&k.rotation[0][0],acceleration.data(),local_a);
    SessionSnapshot out{};
    out.tick=tick;
    out.time=tick*tick_dt;
    out.has_stepped=stepped ? 1. : 0.;
    std::copy_n(position.data(),3,out.ref_position);
    std::copy_n(body.quaternion.data(),4,out.ref_quaternion);
    std::copy_n(body.position.data(),3,out.sprung_position);
    std::copy_n(body.linear_vel.data(),3,out.sprung_velocity);
    std::copy_n(acceleration.data(),3,out.sprung_acceleration);
    std::copy_n(body.angular_vel.data(),3,out.angular_velocity);
    std::copy_n(cm.data(),3,out.cg_position);
    std::copy_n(cv.data(),3,out.cg_velocity);
    std::copy_n(cg_acceleration.data(),3,out.cg_acceleration);
    out.speed=speed(k);
    out.heading=heading(k)/radians;
    out.pitch=asin(std::clamp(k.rotation[2][1],-1.,1.))/radians;
    out.roll=atan2(-k.rotation[2][0],k.rotation[2][2])/radians;
    out.acceleration=local_a[1];
    out.lateral_acceleration=local_a[0];
    out.yaw_rate=observed_yaw;
    out.sideslip=observed_beta;
    out.steering=steering.angle;
    out.throttle=last_throttle;
    out.brake=last_brake;
    out.rpm=drive.rpm;
    out.gear=drive.gear;
    out.engine_throttle=drive.throttle;
    out.clutch=drive.clutch;
    out.engine_omega=drive.engine_omega;
    out.shaft_omega=drive.shaft_omega;
    out.aero_drag=last_aero_drag;
    out.rolling_drag=last_rolling_drag;
    out.front_load=wheels[0].load+wheels[1].load;
    out.rear_load=wheels[2].load+wheels[3].load;
    out.traction_limited=std::ranges::any_of(wheels,[](const WheelState& w){
        return std::isfinite(w.kappa) && fabs(w.kappa)>.1;
    }) ? 1. : 0.;
    std::copy_n(last_air_velocity.data(),3,out.air_velocity);
    std::copy_n(last_air_force.data(),3,out.air_force);
    out.aero_power=lab_dot(last_air_force.data(),body.linear_vel.data());
    for(int i=0;i<4;++i) {
        const auto& w=wheels[i];
        std::copy_n(body.centers[i],3,out.wheel_pos[i]);
        std::copy_n(body.speeds[i],3,out.wheel_vel[i]);
        out.wheel_acc[i][0]=out.wheel_acc[i][1]=0.;
        out.wheel_acc[i][2]=stepped ? (body.speeds[i][2]-previous_wheel_speeds[i])/tick_dt : 0.;
        out.wheel_q[i]=k.q[i];
        out.wheel_u[i]=k.relative[i];
        out.wheel_omega[i]=w.feedback_omega;
        out.wheel_rotation[i]=w.rotation;
        out.wheel_relative_omega[i]=w.relative_omega;
        out.wheel_vx[i]=w.longitudinal_speed;
        out.wheel_vy[i]=w.lateral_speed;
        out.wheel_kappa[i]=w.kappa;
        out.wheel_alpha[i]=w.alpha;
        out.wheel_fx[i]=w.fx;
        out.wheel_fy[i]=w.fy;
        out.wheel_drive_torque[i]=w.drive_torque;
        out.wheel_brake_capacity[i]=w.brake_capacity;
        out.wheel_brake_torque[i]=w.brake_torque;
        out.wheel_normal_load[i]=w.load;
        out.wheel_road_support[i]=w.road_support ? 1. : 0.;
        out.wheel_sample_support[i]=w.sample_support ? 1. : 0.;
        out.wheel_steering[i]=w.steering;
        out.wheel_force_tick[i]=w.force_contact_tick;
        out.wheel_sample_tick[i]=w.sample_tick;
        out.wheel_force_residual[i]=w.force_residual;
        out.wheel_force_grip[i]=w.force_grip;
        out.wheel_sample_grip[i]=w.grip;
        out.wheel_trail[i]=w.trail;
        out.wheel_aligning_moment[i]=w.aligning_moment;
        out.wheel_contact_steering_work[i]=w.contact_steering_work;
        out.wheel_radial[i]=deflection(w.contact,v.tire.geometry);
        out.wheel_force_radial[i]=pending ? w.force_radial : out.wheel_radial[i];
        out.wheel_rolling_radius[i]=w.radius;
        out.contact_in_contact[i]=(w.contact.surface>=0. && w.load>0.) ? 1. : 0.;
        if(w.contact.surface>=0.) {
            std::copy_n(w.contact.point,3,out.contact_point[i]);
            std::copy_n(w.contact.normal,3,out.contact_normal[i]);
        } else {
            out.contact_point[i][0]=out.contact_point[i][1]=out.contact_point[i][2]=NAN;
            out.contact_normal[i][0]=out.contact_normal[i][1]=out.contact_normal[i][2]=NAN;
        }
        out.contact_suspension_force[i]=w.suspension_force;
        out.contact_compression[i]=k.q[i]+v.body.unsprung_reference[i];
        const bool asphalt=!(surface.split && w.contact.surface>=0. && w.contact.point[0]>=surface.boundary)
            && !(maneuver.mu_jump_override ? maneuver.mu_jump_active
                 : (maneuver.kind==Maneuver::mu_jump_cornering_braking && maneuver.braking_distance>=10.));
        out.contact_asphalt[i]=asphalt ? 1. : 0.;
        out.brake_requested[i]=brakes.requested[i];
        out.brake_commanded[i]=brakes.command[i];
        out.brake_pressure[i]=brakes.pressure[i];
        out.brake_active[i]=brakes.active[i] ? 1. : 0.;
        out.brake_slip[i]=brakes.previous_valid[i] ? brakes.previous_slip[i] : NAN;
    }
    std::copy_n(last_errors,3,out.residual);
    return out;
}

int Engine::settle() {
    const Surface plane=road_plane();
    const int plane_id=0;
    JointSolver settling(std::span(&plane,1),v.tire.geometry);
    observe(settling);
    int quiet=0;
    for(int i=0;i<360;++i) {
        const int status=step(settling,&plane_id,{.brake=1.,.gear=1},summary);
        if(status) return status;
        quiet=body.settled() ? quiet+1 : 0;
        if(quiet>=24) break;
    }
    if(quiet<24) return -6;
    const int release=std::max(1,static_cast<int>(ceil(8.*v.braking.response_time/tick_dt)));
    for(int i=0;i<release;++i) {
        const int status=step(settling,&plane_id,{},summary);
        if(status) return status;
    }
    std::copy_n(summary.residual,3,residual);
    return 0;
}

int Engine::initialize(const Surface* road,int count,const int* ids) {
    {
        const auto started=Clock::now();
        PhaseTimer timer(Phase::settle);
        int status=0;
        if(s.reuse_settle) {
            const auto entry=settle_cache.find(v,s);
            std::lock_guard lock(entry->mutex);
            if(entry->state) {
                static_cast<SettledState&>(*this)=*entry->state;
                summary.settle_reused=1.;
            } else {
                status=settle();
                if(!status) entry->state=std::make_unique<SettledState>(static_cast<const SettledState&>(*this));
            }
        } else status=settle();
        summary.settle_seconds=seconds(started);
        if(status) return status;
    }
    std::copy_n(residual,3,summary.residual);
    summary.initialization_ticks=initial=tick;
    max_ticks=static_cast<int>(ceil(s.duration/tick_dt));
    maneuver.origin=body.reference_position(body.read_kinematics());

    std::vector<Surface> roads;
    if(count) {
        roads.assign(road,road+count);
        body_ids.assign(ids,ids+count);
        if(s.relative_road) for(auto& surface:roads) translate_road(surface,maneuver.origin);
    } else {
        roads.push_back(road_plane());
        body_ids.push_back(0);
        if(maneuver.kind==Maneuver::ride_bump || maneuver.kind==Maneuver::ride_braking) {
            roads.push_back(bump_surface(v,s,maneuver.origin));
            body_ids.push_back(1);
        }
    }
    active=std::make_unique<JointSolver>(roads,v.tire.geometry);
    initialize_rolling(*active,s.speed_kph/3.6);
    previous=sample({},initial);
    return 0;
}

int Engine::advance(const Command* command,SampleRow& row) {
    if(done()) return 1;
    const double time=summary.ticks*tick_dt;
    const auto k=body.read_kinematics();
    const auto c=command ? *command :
        maneuver.command(time,speed(k),body.reference_position(k),heading(k),steering.angle,v.steering);
    const int status=step(*active,body_ids.data(),c,summary);
    if(status) return status;
    row=sample(c,initial);
    const double displacement[]={row.pos_x-previous.pos_x,row.pos_y-previous.pos_y,row.pos_z-previous.pos_z};
    summary.distance_m+=norm3(displacement);
    if(straight_braking(maneuver.kind)) summary.braking_distance_m=summary.distance_m;
    if(delayed_braking(maneuver.kind) && time>=s.onset) {
        maneuver.braking_distance+=hypot_two(row.cg_pos_x-previous.cg_pos_x,row.cg_pos_y-previous.cg_pos_y);
        summary.braking_distance_m=maneuver.braking_distance;
    }
    previous=row;
    ++summary.ticks;
    summary.duration_s=row.time;
    summary.final_speed_kph=row.speed;
    summary.pos_y=row.pos_y;
    summary.peak_deceleration_mps2=fmin(summary.peak_deceleration_mps2,maneuver.kind==Maneuver::ride_braking ? row.cg_ax : row.ax);
    summary.peak_lateral_acceleration_mps2=fmax(summary.peak_lateral_acceleration_mps2,fabs(row.ay));
    summary.peak_yaw_rate_radps=fmax(summary.peak_yaw_rate_radps,fabs(row.yaw));
    if(std::ranges::any_of(brakes.active,[](bool active){return active;})) ++summary.abs_ticks;
    const bool delay_stop=delayed_braking(maneuver.kind) && (maneuver.kind==Maneuver::ride_braking ? row.time : time)>=s.onset;
    const auto cv=body.center_of_mass(true);
    if((straight_braking(maneuver.kind) && row.horizontal_speed<=.1) ||
       (delay_stop && hypot_two(cv[0],cv[1])<=.1)) summary.stopped=1.;
    return 0;
}

int Engine::run(const Surface* road,int count,const int* ids,SampleRow* samples,int capacity,RunSummary& out) {
    int status=initialize(road,count,ids);
    if(!status) {
        const auto write=[&](const SampleRow& row) {
            if(summary.samples_written<capacity) samples[static_cast<int>(summary.samples_written++)]=row;
        };
        write(previous);
        const auto started=Clock::now();
        while(!done()) {
            SampleRow row;
            status=advance(nullptr,row);
            if(status) break;
            write(row);
        }
        summary.stepping_seconds=seconds(started);
    }
    out=summary;
    return status;
}

template<class Function>
int parallel_jobs(int count,int threads,Function run) {
    if(count<0 || threads<=0) return -5;
    if(!count) return 0;
    std::atomic<int> next_job{0}, failures{0};
    auto worker=[&] {
        for(;;) {
            const int index=next_job.fetch_add(1,std::memory_order_relaxed);
            if(index>=count) break;
            if(run(index)!=0) failures.fetch_add(1,std::memory_order_relaxed);
        }
    };
    std::vector<std::thread> workers;
    const int worker_count=std::min(count,threads);
    workers.reserve(worker_count-1);
    try {
        for(int i=1;i<worker_count;++i) workers.emplace_back(worker);
    } catch(const std::system_error&) {
        for(auto& thread:workers) thread.join();
        throw;
    }
    worker();
    for(auto& thread:workers) thread.join();
    return failures.load(std::memory_order_relaxed);
}

}  // namespace
}  // namespace fast_solver

using namespace fast_solver;

static bool valid_scenario(const VehicleParams* vehicle,const ScenarioParams* scenario,
                           const Surface* road_surfaces,int road_count,const int* road_bodies) {
    return vehicle && scenario && road_count>=0 && (!road_count || (road_surfaces && road_bodies)) &&
       scenario->maneuver>=0. && scenario->maneuver<=static_cast<double>(Maneuver::steady_cornering_braking) &&
       scenario->duration>0. && scenario->duration/tick_dt<INT_MAX-1 &&
       (scenario->maneuver!=static_cast<double>(Maneuver::iso_rough_road) || road_count>0) &&
       vehicle->tire_substeps>=1. && vehicle->tire_substeps<=64. &&
       vehicle->powertrain.gear_count>=1. && vehicle->powertrain.gear_count<=12. &&
       vehicle->powertrain.torque_count>=1. && vehicle->powertrain.torque_count<=32.;
}

int fast_run_scenario(const VehicleParams* vehicle,const ScenarioParams* scenario,
    const Surface* road_surfaces,int road_count,const int* road_bodies,SampleRow* out_samples,int max_samples,
    RunSummary* out_summary) {
    if(!out_summary) return -5;
    *out_summary={};
    const auto started=Clock::now();
    int status=-5;
    if(valid_scenario(vehicle,scenario,road_surfaces,road_count,road_bodies) &&
       max_samples>=0 && (!max_samples || out_samples)) {
        try {
            Engine engine(*vehicle,*scenario);
            status=engine.run(road_surfaces,road_count,road_bodies,out_samples,max_samples,*out_summary);
        } catch(const std::exception&) {
            status=-7;
        }
    }
    out_summary->total_seconds=seconds(started);
    out_summary->status=status;
    return status;
}

int fast_session_create(const VehicleParams* vehicle,const ScenarioParams* scenario,
    const Surface* roads,int count,const int* ids,void** session,SampleRow* row,RunSummary* summary) {
    if(!session || !row || !summary) return -5;
    *session=nullptr;
    *summary={};
    const auto started=Clock::now();
    int status=-5;
    if(valid_scenario(vehicle,scenario,roads,count,ids)) {
        try {
            auto engine=std::make_unique<Engine>(*vehicle,*scenario);
            status=engine->initialize(roads,count,ids);
            engine->summary.total_seconds=seconds(started);
            if(!status) engine->summary.samples_written=1.;
            *summary=engine->summary;
            if(!status) {
                *row=engine->previous;
                *session=engine.release();
            }
        } catch(const std::exception&) {
            status=-7;
        }
    }
    summary->status=status;
    return status;
}

int fast_session_step(void* session,const Command* command,SampleRow* row,RunSummary* summary) {
    if(!session || !row || !summary) return -5;
    auto& engine=*static_cast<Engine*>(session);
    if(command && (!std::isfinite(command->steering) ||
        !(command->throttle>=0. && command->throttle<=1. && command->brake>=0. && command->brake<=1.) ||
        !(command->clutch>=-1. && command->clutch<=1.) ||
        command->gear < -2 || command->gear>engine.gears() || command->direction < -1 || command->direction>1 ||
        (command->has_wheel_brakes && !std::ranges::all_of(command->wheel_brakes,
            [](double value){return value>=0. && value<=1.;})))) return -5;
    if(engine.done()) return 1;
    const auto started=Clock::now();
    int status=-7;
    try {
        status=engine.advance(command,*row);
    } catch(const std::exception&) {}
    const double elapsed=seconds(started);
    engine.summary.stepping_seconds+=elapsed;
    engine.summary.total_seconds+=elapsed;
    engine.summary.status=status;
    if(!status) ++engine.summary.samples_written;
    *summary=engine.summary;
    return status;
}

int fast_session_snapshot(void* session,SessionSnapshot* out) {
    if(!session || !out) return -5;
    *out=static_cast<Engine*>(session)->full_snapshot();
    return 0;
}

int fast_session_set_mu_jump(void* session,int active_jump) {
    if(!session) return -5;
    static_cast<Engine*>(session)->set_mu_jump(active_jump!=0);
    return 0;
}

void fast_session_destroy(void* session) {
    delete static_cast<Engine*>(session);
}

int fast_profile_scenario(const ScenarioJob* job, PhaseProfile* profile) {
    if(!job || !profile) return -5;
    *profile={};
    active_profile=profile;
    const int status=fast_run_scenario(job->vehicle,job->scenario,job->surfaces,job->road_count,
        job->road_bodies,job->samples,job->max_samples,job->summary);
    active_profile=nullptr;
    return status;
}

int fast_run_batch(const ScenarioJob* jobs,int count,int num_threads) {
    if(count<0 || num_threads<=0 || (count && !jobs)) return -5;
    try {
        std::vector<int> order(count);
        std::iota(order.begin(),order.end(),0);
        const auto cost=[&](int index) {
            const auto& job=jobs[index];
            const double duration=job.scenario ? job.scenario->duration : 0.;
            return std::isfinite(duration) ? duration*(job.road_count>4 ? 12. : 1.) : 0.;
        };
        std::stable_sort(order.begin(),order.end(),[&](int a,int b){return cost(a)>cost(b);});
        return parallel_jobs(count,num_threads,[&](int index) {
            const auto& j=jobs[order[index]];
            return fast_run_scenario(j.vehicle,j.scenario,j.surfaces,j.road_count,j.road_bodies,j.samples,j.max_samples,j.summary);
        });
    } catch(const std::exception&) { return -7; }
}

int fast_run_m2_batch(const M2Job* jobs,int count,int num_threads) {
    if(count && !jobs) return -5;
    try {
        return parallel_jobs(count,num_threads,[&](int index) {
            const auto& j=jobs[index];
            if(!j.vehicle || j.ticks<0 || j.radius_m<=0. || !j.samples || (j.ticks && (!j.friction || !j.brakes))) return -5;
            const auto& plant=*j.vehicle;
            double steer;
            auto state=course::balance(plant,j.speed_mps,j.radius_m,j.balance_mu,steer);
            double distance=0.;
            course::CourseM2Forces force{};
            const Wheels mu{j.balance_mu,j.balance_mu,j.balance_mu,j.balance_mu};
            course::course_m2_forces(&plant,&state,steer,mu.data(),plant.grade_sin,plant.grade_cos,&force);
            j.samples[0]={state,force,0.,0.,steer};
            for(int i=0;i<j.ticks;++i) {
                const double turn=j.steering ? j.steering[i] : steer;
                course::course_m2_forces(&plant,&state,turn,j.friction[i],plant.grade_sin,plant.grade_cos,&force);
                course::advance(plant,state,turn,j.friction[i],j.brakes[i],force,distance);
                j.samples[i+1]={state,force,(i+1)*plant.dt,distance,turn};
            }
            return 0;
        });
    } catch(const std::exception&) { return -7; }
}





