#pragma once

struct LabBoxSupport {
    double axis_squared, length, unit[3], half, core;
};

static bool prepare_support_for_box(const LabBoxCone& cone,LabBoxSupport& result) {
    result.axis_squared=dot(cone.axis,cone.axis);
    result.length=lab_sqrt(result.axis_squared);
    result.half=cone.half_width-cone.shoulder;
    if(!(result.axis_squared>0. && isfinite(result.length) && result.half!=0.)) return false;
    result.core=cone.radius-cone.shoulder;
    for(int i=0;i<3;++i) result.unit[i]=cone.axis[i]/result.length;
    return true;
}

static void support_profile(double axial,double radial,double core,double half,double crown,double& x,double& tread) {
    if(crown!=0. && radial!=0.) {
        const double free_x=axial*(half*half)/(2*crown*radial);
        x=fmax(-half,fmin(half,free_x));
    }
    else x=half*(axial>0. ? 1. : axial<0. ? -1. : 0.);
    const double u=x/half;
    tread=core-crown*(u*u);
}

static int support_for_box(const LabBoxCone& cone,const double direction[3],double result[3]) {
    LabBoxSupport local;
    if(!cone.support && !prepare_support_for_box(cone,local)) return 0;
    const auto& cached=cone.support ? *cone.support : local;
    double inner[3],radial[3];
    const double axial=dot(direction,cone.axis)/cached.length;
    support_cross(direction,cone.axis,inner);
    support_cross(cone.axis,inner,radial);
    // Normalizing the cross product cancels the factor axis_squared.
    const double radial_length=lab_sqrt(dot(radial,radial)),length=lab_sqrt(dot(direction,direction));
    if(!isfinite(radial_length) || !isfinite(length)) return 0;
    double x,tread;
    support_profile(axial,radial_length/cached.axis_squared,cached.core,cached.half,cone.crown,x,tread);
    const double radial_scale=radial_length!=0. ? tread/radial_length : 0.;
    const double shoulder_scale=length!=0. ? cone.shoulder/length : 0.;
    for(int i=0;i<3;++i)
        result[i]=lab_fma(radial_scale,radial[i],x*cached.unit[i])+shoulder_scale*direction[i];
    return 1;
}

static int support_values(const double direction[3],const double axis[3],double radius,double half_width,
                          double shoulder,double crown,double result[3]) {
    LabBoxCone cone{.radius=radius,.half_width=half_width,.shoulder=shoulder,.crown=crown};
    std::copy_n(axis,3,cone.axis);
    return support_for_box(cone,direction,result);
}

static bool flat_support(const double axis[3],const double radius,const double width,
                         const double shoulder,const double crown,double out[3]) {
    const double squared=dot(axis,axis), length=lab_sqrt(squared);
    const double radial=lab_sqrt(axis[0]*axis[0]+axis[1]*axis[1]);
    const double half=width-shoulder;
    if(!(squared>0. && isfinite(length) && half!=0.)) return false;
    double x,tread;
    support_profile(-axis[2]/length,radial/length,radius-shoulder,half,crown,x,tread);
    const double scaled_r=radial!=0. ? tread/(radial*length) : 0.;
    const double component=x/length+scaled_r*axis[2];
    out[0]=component*axis[0];
    out[1]=component*axis[1];
    out[2]=(x/length)*axis[2]-scaled_r*(radial*radial)-shoulder;
    return true;
}
