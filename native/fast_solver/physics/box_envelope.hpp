#pragma once

struct EnvelopeGap {
    double squared=0.,signed_lower=-INFINITY;
};

static EnvelopeGap tire_envelope_gap(const double center[3],const double axis[3],const double half[3],const Tire& tire) {
    const double core_width=tire.width-tire.shoulder;
    const double axis_squared=lab_dot(axis,axis);
    if(!(core_width>0. && tire.shoulder>=0. && tire.crown>=0. && tire.crown<=tire.radius-tire.shoulder
         && tire.limit>=0. && .998<axis_squared && axis_squared<1.002)) return {};
    const double upper_axis[]={1.002*fabs(axis[0]),1.002*fabs(axis[1]),1.002*fabs(axis[2])};
    const double core_radius=tire.radius-tire.shoulder;
    EnvelopeGap result;
    for(int j=0;j<3;++j) {
        // Bound the perpendicular projection by the L1 norm of the other
        // two axis components, capped by the unit-vector bound.
        const double other=upper_axis[(j+1)%3]+upper_axis[(j+2)%3];
        const double radial=other<1. ? other : 1.;
        const double extent=(tire.shoulder+core_radius*radial)+core_width*upper_axis[j];
        const double magnitude=fabs(center[j]);
        const double guard=64.*DBL_EPSILON*(1.+magnitude+half[j]+extent+tire.limit);
        const double signed_gap=((magnitude-half[j])-extent)-guard;
        const double gap=fmax(0.,signed_gap);
        result.signed_lower=fmax(result.signed_lower,signed_gap);
        result.squared+=gap*gap;
    }
    return result;
}
