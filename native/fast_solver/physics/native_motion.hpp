#pragma once
#include "../fast_linalg.hpp"
#include "road_physics.hpp"

using fast_solver::dot_product;
using fast_solver::matmul;
using fast_solver::matvec;

struct MotionConfig {
    double centers[4][3],position[3],guide[3],bias[4][3],jacobians[4][3][10],axes[4][3],compression[4],dt;
};
struct MotionOutput {
    double wheel_velocity[4][3], end_rotation[3][3], mid_axes[4][3], end_axes[4][3];
    double mid_positions[4][3], end_positions[4][3], mid_up[3], end_up[3];
    double average_axes[4][3], compression[4], relative[4];
};
static_assert(sizeof(MotionConfig)==167*sizeof(double));
static_assert(sizeof(MotionOutput)==95*sizeof(double));

inline void ordinary_cross(const double a[3],const double b[3],double result[3]) {
    result[0]=a[1]*b[2]-a[2]*b[1];
    result[1]=a[2]*b[0]-a[0]*b[2];
    result[2]=a[0]*b[1]-a[1]*b[0];
}

inline void increment(const double angular[3],double dt,double out[3][3]) {
    const double vector[]={dt*angular[0],dt*angular[1],dt*angular[2]};
    const double angle=sqrt(dot_product<3>(vector,vector));
    if(angle==0.) {
        for(int j=0;j<3;++j)
            for(int k=0;k<3;++k) out[j][k]=j==k ? 1. : 0.;
        return;
    }
    const double x=vector[0]/angle,y=vector[1]/angle,z=vector[2]/angle;
    const double skew[3][3]={{0.,-z,y},{z,0.,-x},{-y,x,0.}};
    const double sine=sin(angle), cor=1.-cos(angle);
    double weighted[3][3],squared[3][3];
    for(int j=0;j<3;++j)
        for(int k=0;k<3;++k) weighted[j][k]=cor*skew[j][k];
    matmul<3,3,3,false,false>(&weighted[0][0],&skew[0][0],&squared[0][0]);
    for(int j=0;j<3;++j)
        for(int k=0;k<3;++k) out[j][k]=((j==k ? 1. : 0.)+sine*skew[j][k])+squared[j][k];
}

struct Orientation {
    MotionOutput motion{};
    double axis_distance[4];
};

struct OrientationMemo {
    double key[3];
    Orientation value;
    std::uint64_t valid;
};
static_assert(sizeof(OrientationMemo)==103*sizeof(double));

inline void orient(const MotionConfig& c,const double angular[3],Orientation& result) {
    const double h=c.dt;
    auto* out=&result.motion;
    double mid_rotation[3][3];
    increment(angular,.5*h,mid_rotation);
    increment(angular,h,out->end_rotation);
    matmul<4,3,3,false,true>(&c.axes[0][0],&mid_rotation[0][0],&out->mid_axes[0][0]);
    matmul<4,3,3,false,true>(&c.axes[0][0],&out->end_rotation[0][0],&out->end_axes[0][0]);
    matvec<3,3,false>(&mid_rotation[0][0],c.guide,out->mid_up);
    matvec<3,3,false>(&out->end_rotation[0][0],c.guide,out->end_up);
    const double speed=sqrt(dot_product<3>(angular,angular)),angle=h*speed;
    const double axis[]={speed ? angular[0]/speed : 0.,speed ? angular[1]/speed : 0.,speed ? angular[2]/speed : 0.};
    const double sin_half=sin(angle/2.);
    const double average_sine=angle!=0. ? sin(angle)/angle : 1.;
    const double average_cosine=angle!=0. ? 2.*(sin_half*sin_half)/angle : 0.;
    double average_guide[3],guide_change[3];
    average_rotated_vector(c.guide,axis,average_sine,average_cosine,average_guide);
    ordinary_cross(angular,average_guide,guide_change);
    for(double& term:guide_change) term*=h;
    double old_arms[4][3];
    for(int i=0;i<4;++i) {
        average_rotated_vector(c.axes[i],axis,average_sine,average_cosine,out->average_axes[i]);
        for(int j=0;j<3;++j) old_arms[i][j]=c.centers[i][j]-c.position[j];
    }
    matvec<4,3,false>(&old_arms[0][0],guide_change,result.axis_distance);
}

inline void translate_wheel(const MotionConfig& c,const double* velocity,
                            const Orientation& orientation,MotionOutput* out,int i) {
    const double h=c.dt;
    const double* angular=velocity+3;
    auto& wheel=out->wheel_velocity[i];
    matvec<3,10,false>(&c.jacobians[i][0][0],velocity,wheel);
    double arm_change[3];
    double arm[3],difference[3],rotating[3],relative[3];
    for(int j=0;j<3;++j) {
        wheel[j]+=c.bias[i][j];
        out->mid_positions[i][j]=c.centers[i][j]+(.5*h)*wheel[j];
        out->end_positions[i][j]=c.centers[i][j]+h*wheel[j];
        const double old_arm=c.centers[i][j]-c.position[j];
        difference[j]=wheel[j]-velocity[j];
        arm_change[j]=h*difference[j];
        arm[j]=old_arm+arm_change[j];
    }
    ordinary_cross(angular,arm,rotating);
    for(int j=0;j<3;++j) relative[j]=difference[j]-rotating[j];
    // NumPy's length-three einsum reduces lanes 0 and 2 before lane 1.
    out->relative[i]=(relative[0]*out->end_up[0]+relative[2]*out->end_up[2])+relative[1]*out->end_up[1];

    const double guide_distance=dot_product<3>(arm_change,out->end_up);
    out->compression[i]=(c.compression[i]+guide_distance)+orientation.axis_distance[i];
}

inline const Orientation& orientation_for(const MotionConfig& config,const double* angular,
                                           std::array<OrientationMemo,8>& memo) {
    std::uint64_t bits[3],hash=0;
    std::memcpy(bits,angular,sizeof(bits));
    for (auto word:bits) {
        hash=(hash^word)*0x9e3779b185ebca87ULL;
        hash^=hash>>29;
    }
    auto& entry=memo[hash%memo.size()];
    if (!entry.valid || std::memcmp(entry.key,angular,sizeof(entry.key))!=0) {
        orient(config,angular,entry.value);
        std::memcpy(entry.key,angular,sizeof(entry.key));
        entry.valid=1;
    }
    return entry.value;
}
