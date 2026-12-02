#pragma once

#include "fast_joint_solver.hpp"

namespace fast_solver {

using Vec3 = std::array<double,3>;
using Quat = std::array<double,4>;
constexpr double gravity = 9.81;
constexpr double tick_dt = 1. / 120.;

inline Vec3 cross3(const double* a, const double* b) {
    Vec3 result;
    ordinary_cross(a,b,result.data());
    return result;
}

inline double norm3(const double* a) { return sqrt(lab_dot(a,a)); }

inline Vec3 unit3(Vec3 value) {
    const double norm=norm3(value.data());
    for (double& item:value) item/=norm;
    return value;
}

struct BodyParams {
    double sprung_mass, principal_axes[3][3], principal_inertia[3], partition_center[3];
    double wheel_arms[4][3], wheel_masses[4], unsprung_reference[4], inertia[3][3];
    double mass, yaw_inertia, spawn_z, angular_damping;
};

struct Kinematics {
    double rotation[3][3], q[4], relative[4], transverse[4][2], up[3];
};

struct RigidBody {
    explicit RigidBody(const BodyParams& params) : config(params) {
        for(int j=0;j<3;++j) position[j]=config.partition_center[j];
        position[2]+=config.spawn_z;
        for(int i=0;i<4;++i) {
            for(int j=0;j<3;++j) centers[i][j]=position[j]+config.wheel_arms[i][j];
            centers[i][2]-=config.unsprung_reference[i];
        }
    }

    BodyParams config;
    Vec3 position{}, linear_vel{}, angular_vel{};
    Quat quaternion{1.,0.,0.,0.};
    double centers[4][3]{}, speeds[4][3]{};

    void rotation(double (&r)[3][3]) const {
        const auto [w,x,y,z]=quaternion;
        r[0][0]=1.-2.*(y*y+z*z); r[0][1]=2.*(x*y-z*w); r[0][2]=2.*(x*z+y*w);
        r[1][0]=2.*(x*y+z*w); r[1][1]=1.-2.*(x*x+z*z); r[1][2]=2.*(y*z-x*w);
        r[2][0]=2.*(x*z-y*w); r[2][1]=2.*(y*z+x*w); r[2][2]=1.-2.*(x*x+y*y);
    }

    Kinematics read_kinematics() const {
        Kinematics k{};
        rotation(k.rotation);
        for(int j=0;j<3;++j) k.up[j]=k.rotation[j][2];
        for(int i=0;i<4;++i) {
            Vec3 arm, relative;
            for(int j=0;j<3;++j) arm[j]=centers[i][j]-position[j];
            const auto rotation_speed=cross3(angular_vel.data(),arm.data());
            for(int j=0;j<3;++j) relative[j]=speeds[i][j]-linear_vel[j]-rotation_speed[j];
            k.relative[i]=lab_dot(relative.data(),k.up);
            for(int axis=0;axis<3;++axis) {
                double local=0.;
                for(int j=0;j<3;++j) local+=k.rotation[j][axis]*arm[j];
                const double displacement=local-config.wheel_arms[i][axis];
                if(axis==2) k.q[i]=displacement;
                else k.transverse[i][axis]=displacement;
            }
        }
        return k;
    }

    void velocity_bias(const Kinematics& k, double dt, double (&bias)[4][3]) const {
        constexpr double stop_erp=.2;
        for(int i=0;i<4;++i)
            for(int j=0;j<3;++j)
                bias[i][j]=(-stop_erp/dt)*(k.rotation[j][0]*k.transverse[i][0]
                                          +k.rotation[j][1]*k.transverse[i][1]);
    }

    void integrate(const double* state, const MotionOutput& motion, double dt) {
        const double damping=pow(1.-config.angular_damping,dt);
        for(int j=0;j<3;++j) {
            linear_vel[j]=state[j];
            angular_vel[j]=state[3+j]*damping;
            position[j]+=dt*linear_vel[j];
        }
        const double speed=norm3(angular_vel.data()), half_angle=.5*dt*speed;
        const double scale=speed!=0. ? sin(half_angle)/speed : .5*dt;
        const double a=cos(half_angle), b=scale*angular_vel[0], c=scale*angular_vel[1], d=scale*angular_vel[2];
        const auto [w,x,y,z]=quaternion;
        quaternion={a*w-b*x-c*y-d*z,a*x+b*w+c*z-d*y,a*y-b*z+c*w+d*x,a*z+b*y-c*x+d*w};
        const double length=sqrt(dot_product<4>(quaternion.data(),quaternion.data()));
        for(double& item:quaternion) item/=length;
        for(int i=0;i<4;++i)
            for(int j=0;j<3;++j) {
                speeds[i][j]=motion.wheel_velocity[i][j];
                centers[i][j]+=dt*speeds[i][j];
            }
    }

    Vec3 reference_position(const Kinematics& k) const {
        Vec3 result;
        matvec<3,3>(&k.rotation[0][0],config.partition_center,result.data());
        for(int j=0;j<3;++j) result[j]=position[j]-result[j];
        return result;
    }

    Vec3 center_of_mass(bool velocity) const {
        const auto& sprung=velocity ? linear_vel : position;
        const auto& points=velocity ? speeds : centers;
        Vec3 result;
        for(int j=0;j<3;++j) {
            double sum=0.;
            for(int i=0;i<4;++i) sum+=config.wheel_masses[i]*points[i][j];
            result[j]=(config.sprung_mass*sprung[j]+sum)/config.mass;
        }
        return result;
    }

    bool settled() const {
        if(norm3(linear_vel.data())>.001 || norm3(angular_vel.data())>.001) return false;
        for(const auto& velocity:speeds) if(norm3(velocity)>.001) return false;
        return true;
    }
};

}  // namespace fast_solver
