#pragma once

#include "fast_maneuvers.hpp"

namespace fast_solver {

inline Surface road_plane() {
    Surface surface{};
    surface.type=2.;
    for(int i=0;i<3;++i) {
        surface.frame[i][i]=1.;
        surface.bounds[i]=-INFINITY;
        surface.bounds[3+i]=INFINITY;
    }
    surface.shape[2]=surface.shape[6]=1.;
    return surface;
}

inline Surface bump_surface(const VehicleParams& v,const ScenarioParams& s,const Vec3& origin) {
    Surface box=road_plane();
    box.type=1.;
    box.shape[0]=.24;
    box.shape[1]=s.bump_length_m/2.;
    box.shape[2]=s.bump_height_m/2.;
    box.translation[0]=-(origin[0]-v.steering.front_track/2.);
    box.translation[1]=-(origin[1]+s.bump_distance_m+box.shape[1]);
    box.translation[2]=-box.shape[2];
    return box;
}

inline double deflection(const Hit& hit,const Tire& tire) {
    if(hit.surface==-2.) throw std::runtime_error("road contact did not converge");
    return hit.surface>=0. ? -hit.distance : -tire.limit;
}

struct ContactFrame {
    Vec3 normal, tangent, lateral, offset;
};

inline ContactFrame contact_frame(const Hit& hit,const double* center,const double* axis,const double* up,const Tire& tire) {
    ContactFrame frame;
    const bool present=hit.surface>=0.;
    for(int j=0;j<3;++j) {
        frame.normal[j]=present ? hit.normal[j] : up[j];
        frame.offset[j]=present ? hit.point[j]-center[j] : -tire.radius*up[j];
    }
    frame.tangent=unit3(cross3(frame.normal.data(),axis));
    frame.lateral=cross3(frame.tangent.data(),frame.normal.data());
    return frame;
}

inline WheelMaterial wheel_material(const ScenarioParams& s,const ManeuverState& maneuver,const TireParams& t) {
    const bool split=maneuver.kind==Maneuver::split_braking;
    const bool jump=maneuver.mu_jump_override
        ? maneuver.mu_jump_active
        : (maneuver.kind==Maneuver::mu_jump_cornering_braking && maneuver.braking_distance>=10.);
    WheelMaterial result{};
    for(int i=0;i<4;++i) {
        result.mu[i]=jump ? s.right_friction : s.friction;
        result.rolling[i]=t.rolling_coefficient;
    }
    result.split=split;
    result.boundary=0.;
    result.right_mu=s.right_friction;
    return result;
}

inline double contact_mu(const WheelMaterial& material,const Hit& hit,int wheel) {
    return material.split && hit.surface>=0. && hit.point[0]>=material.boundary ? material.right_mu : material.mu[wheel];
}

inline void translate_road(Surface& surface,const Vec3& origin) {
    // Generated ISO packets use the point below the initial reference CG as local origin.
    const Vec3 shift{origin[0],origin[1],0.};
    for(int j=0;j<3;++j) {
        surface.bounds[j]+=shift[j];
        surface.bounds[j+3]+=shift[j];
        surface.translation[j]-=lab_dot(surface.frame[j],shift.data());
    }
}

}  // namespace fast_solver

