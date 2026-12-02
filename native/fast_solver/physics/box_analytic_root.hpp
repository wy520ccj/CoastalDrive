#pragma once

struct BoxArc {
    double axial[2], distance[2], half_width, crown, core, length, side;
};

static BoxArc box_arc(const LabBoxCone& cone) {
    BoxArc arc{};
    arc.length=lab_sqrt(lab_dot(cone.axis,cone.axis));
    arc.half_width=cone.half_width-cone.shoulder;
    arc.crown=cone.crown;
    arc.core=cone.radius-cone.shoulder;
    arc.side=arc.half_width*arc.half_width/(2.*arc.crown);
    double relative[3];
    for(int i=0;i<3;++i) relative[i]=cone.center[i]-cone.edge[i];
    for(int i=0;i<2;++i) {
        arc.axial[i]=lab_dot(cone.basis[i],cone.axis)/arc.length;
        arc.distance[i]=lab_dot(cone.basis[i],relative);
    }
    return arc;
}

static bool box_arc_derivatives(const BoxArc& arc,double angle,double& first,double& second) {
    const double sine=sin(angle),cosine=cos(angle);
    const double axis=cosine*arc.axial[0]+sine*arc.axial[1];
    const double cross=-sine*arc.axial[0]+cosine*arc.axial[1];
    const double squared=1.-axis*axis;
    if(!(squared>.25)) return false;
    const double radial=lab_sqrt(squared),inverse=1./radial,inverse_cube=inverse/squared;
    const double free=-arc.side*axis*inverse;
    const double x=fmax(-arc.half_width,fmin(arc.half_width,free));
    const double u=x/arc.half_width;
    const double tread=arc.core-arc.crown*u*u;
    const double pull=x+tread*axis*inverse;
    const double dx=fabs(free)<arc.half_width ? -arc.side*inverse_cube : 0.;
    const double tread_slope=-(u*(2.*arc.crown)/arc.half_width)*dx;
    const double curvature=dx+tread_slope*axis*inverse+tread*inverse_cube;
    first=(-sine*arc.distance[0]+cosine*arc.distance[1])+pull*cross;
    second=-(cosine*arc.distance[0]+sine*arc.distance[1])+curvature*cross*cross-pull*axis;
    return isfinite(first) && second<0.;
}

static bool propose_box_root(const LabBoxCone& cone,double ceiling,double left,double right,
                             double tolerance,double normal[3],double wheel[3],double values[2]) {
    const auto arc=box_arc(cone);
    if(!(arc.length>0. && arc.half_width>0.)) return false;
    double lo=0.,hi=ceiling,angle=ceiling*(left/(left-right));
    for(int i=0;i<8 && lo<angle && angle<hi;++i) {
        double first,second;
        if(!box_arc_derivatives(arc,angle,first,second)) return false;
        const double correction=first/second;
        if(fabs(correction)<1e-13 && fabs(first)<1e-12) {
            const double limit=fmin(.25*tolerance,1e-11*(1.+cone.radius));
            if(!lab_box_section_value(&cone,angle,normal,wheel,values)) return false;
            if(fabs(values[1])<=limit) return true;
            // The canonical witness rounds independently of the analytic derivative.
            const double refined=angle-values[1]/second;
            return 0.<refined && refined<ceiling &&
                   lab_box_section_value(&cone,refined,normal,wheel,values) && fabs(values[1])<=limit;
        }
        if(first>0.) lo=angle; else hi=angle;
        const double trial=angle-correction;
        angle=lo<trial && trial<hi ? trial : (lo+hi)/2.;
    }
    return false;
}
