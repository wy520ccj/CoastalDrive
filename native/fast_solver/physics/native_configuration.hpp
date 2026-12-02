#pragma once
#include "native_motion.hpp"
#include "contact_surface.hpp"
#include "joint_physics.hpp"
#include "normal_physics.hpp"
#include <algorithm>

struct Material {
    double target_deflection[4], initial_deflection[4], previous_deflection[4];
    double target_body[4], target_normal[4][3], target_offset[4];
    double arms[4][3], guides[4][3], brakes[4][16], steering[4][3], trails[4], deformation[4][3];
    double radial_k[4], radial_d[4], camber_factor[4];
    double mu, rolling_coefficient, reference_load, peak_exponent, long_exponent, lateral_exponent, camber_exponent;
    double long_stiffness, lateral_stiffness[2], camber_stiffness[2];
    double pacejka, p52[11];
};
static_assert(sizeof(Material)==184*sizeof(double));

struct WheelMaterial {
    double mu[4], rolling[4];
    double right_mu, boundary;
    bool split;
};

struct GeometryContext {
    const MotionConfig* motion;
    const int* bodies;
    const LabNormalParameters* suspension;
    const Material* material;
    const Tire* tire;
    const WheelMaterial* wheels = nullptr;
};

inline double suspension_force(const LabNormalParameters& c,const MotionOutput& motion,int i) {
    const int mate=i^1;
    const double bar=c.bars[i/2];
    double terms[4]{};
    terms[i]=((c.coil ? 0. : c.rates[i])+bar)*motion.compression[i];
    terms[mate]=(0.-bar)*motion.compression[mate];
    const double compression=motion.compression[i];
    const double bounded=std::max(-c.travel,std::min(compression,c.travel));
    double force=compensated(terms,4)+c.stops[i]*(compression-bounded);
    const double q=motion.compression[i], velocity=motion.relative[i];
    double position=q,ratio=1.,gradient=0.;
    if(c.coil) {
        if(c.installation) lab_normal_installation(c.spring+i,q,&position,&ratio,&gradient);
        const double active=lab_normal_positive(position+c.preloads[i]/c.rates[i]);
        force+=c.rates[i]*active*ratio;
    }
    position=q;ratio=1.;gradient=0.;
    if(c.installation) lab_normal_installation(c.damper+i,q,&position,&ratio,&gradient);
    if(c.nonlinear_damper) {
        const auto& curve=c.force[i];
        const double speed=ratio*velocity;
        const int index=lab_normal_interval(&curve,speed);
        const double value=curve.x[index]+curve.m[index]*(speed-curve.q[index]);
        force+=ratio*value;
    } else {
        double coefficient=velocity>=0. ? c.compression[i] : c.extension[i];
        if(c.installation) coefficient=coefficient*(ratio*ratio);
        force+=coefficient*velocity;
    }
    return force;
}

static bool gradient(const GeometryContext& ctx,const MotionOutput& motion,const double state[16],int i,
                     const Hit& middle,const Hit& end,double deflection,double normal[3],double tangent[3],
                     double lateral[3],double* row,double& scale) {
    const auto& m=*ctx.material;
    const auto& p=*ctx.motion;
    const auto& t=*ctx.tire;
    const auto& axis=motion.mid_axes[i];
    const auto& wheel=motion.wheel_velocity[i];
    const double* angular=state+3;
    const double* hit_normal=middle.surface>=0. ? middle.normal : motion.mid_up;
    double meridian[3],temp[3],surface[3];
    std::copy_n(hit_normal,3,normal);
    support_cross(axis,normal,meridian);
    const double squared=dot(meridian,meridian);
    const double length=lab_sqrt(dot(axis,axis)),half=t.width-t.shoulder;
    if(!(length>0. && isfinite(length) && half!=0.)) return false;
    const double axial=dot(axis,normal), radial=lab_sqrt(squared);
    double x,tread;
    support_profile(-axial/length,radial/length,t.radius-t.shoulder,half,t.crown,x,tread);
    const double lever=squared!=0. ? (x+(tread/radial)*axial)/length : 0.;
    for(int j=0;j<3;++j) temp[j]=lever*axis[j];
    ordinary_cross(angular,temp,surface);
    for(int j=0;j<3;++j) surface[j]=wheel[j]+surface[j];
    const double displacement=lab_dot(surface,surface);
    if(end.surface>=0. && displacement>0.) {
        double delta=deflection-m.target_deflection[i];
        if(end.plane!=0. && ctx.bodies[int(end.surface)]==m.target_body[i] && end.offset==m.target_offset[i]
                && end.normal[0]==m.target_normal[i][0] && end.normal[1]==m.target_normal[i][1]
                && end.normal[2]==m.target_normal[i][2]) {
            const auto& plane=m.target_normal[i];
            const double eta=lab_dot(plane,p.axes[i]);
            ordinary_cross(angular,motion.average_axes[i],temp);
            const double change=p.dt*lab_dot(plane,temp);
            const double extent=crown_secant_value(eta,eta+change,t.radius,t.width,t.shoulder,t.crown);
            delta=extent*change-p.dt*lab_dot(plane,wheel);
        }
        const double desired=-delta/p.dt,factor=desired-lab_dot(normal,surface);
        for(int j=0;j<3;++j) normal[j]=normal[j]+factor*surface[j]/displacement;
    }
    scale=sqrt(lab_dot(normal,normal));
    if(!(scale>0.)) return false;
    for(int j=0;j<3;++j) {
        normal[j]/=scale;
        temp[j]=m.arms[i][j]+lever*axis[j];
    }
    ordinary_cross(temp,normal,meridian);
    for(int j=0;j<3;++j) { row[j]=normal[j]; row[j+3]=meridian[j]; }
    row[6+i]=lab_dot(m.guides[i],normal);
    ordinary_cross(normal,axis,tangent);
    const double tangent_length=sqrt(lab_dot(tangent,tangent));
    for(int j=0;j<3;++j) tangent[j]/=tangent_length;
    ordinary_cross(tangent,normal,lateral);
    return true;
}

static double tangent_port(const Material& m,int i,const double spin[3],const double axis[3],
                           const double offset[3],double row[16],double& steer) {
    double point[3],moment[3],radial[3],steering_motion[3];
    for(int j=0;j<3;++j) point[j]=m.arms[i][j]+offset[j];
    ordinary_cross(point,axis,moment);
    for(int j=0;j<3;++j) { row[j]=axis[j]; row[3+j]=moment[j]; }
    row[6+i]=lab_dot(m.guides[i],axis);
    ordinary_cross(offset,axis,radial);
    const double radius=lab_dot(spin,radial);
    for(int j=0;j<16;++j) row[j]-=radius*(j>=3 && j<6 ? spin[j-3] : m.brakes[i][j]);
    ordinary_cross(m.steering[i],offset,steering_motion);
    steer=lab_dot(steering_motion,axis);
    return radius;
}

static double guide_component(const double a[3],const double b[3]) {
    // Same reduction order as the three-element NumPy einsum in tire_ports.
    const double value=(a[0]*b[0]+a[2]*b[2])+a[1]*b[1];
    return value==0. ? 0. : value;
}

static void tire_material(const Material& m,int wheel,double load,UnsprungConfiguration& out,double mu) {
    const double ratio=load/m.reference_load;
    double grip=0.,cx=0.,cy=0.;
    const int axle=wheel/2;
    if(m.pacejka!=0.) {
        if(load>1.) {
            const double* p=m.p52;
            const double dfz=(load-p[0])/p[0];
            if(mu>0.) {
                const double scaled=mu/p[1];
                const double mux=fmax(.05,(p[2]+p[3]*dfz)*scaled);
                const double muy=fmax(.05,(fabs(p[4])-p[5]*dfz)*scaled);
                grip=.5*(mux*load+muy*load);
            }
            cx=fmax(0.,load*(p[6]+p[7]*dfz)*exp(p[8]*dfz));
            const double slip=load/fmax(p[10]*p[0],1.);
            cy=fmax(0.,fabs(p[9])*p[0]*(2.*slip/(1.+slip*slip)));
        }
    } else {
        if(load!=0.) grip=mu*load*pow(ratio,m.peak_exponent-1.);
        cx=m.long_stiffness*pow(ratio,m.long_exponent);
        cy=m.lateral_stiffness[axle]*pow(ratio,m.lateral_exponent);
    }
    out.parameters[wheel][0]=grip;
    out.parameters[wheel][1]=cx;
    out.parameters[wheel][2]=cy;
    out.camber[wheel]=0.;
    if(m.camber_factor[wheel]!=0.) {
        const double stiffness=load!=0. && m.camber_stiffness[axle]!=0.
            ? m.camber_stiffness[axle]*pow(ratio,m.camber_exponent) : 0.;
        out.camber[wheel]=stiffness*m.camber_factor[wheel];
    }
}

static bool assemble_wheel(const GeometryContext& ctx,const MotionOutput& motion,const double* state,int i,
                           const Hit& mid,const Hit& end,UnsprungConfiguration& out,
                           double (*basis)[3]=nullptr) {
    const auto& m=*ctx.material;
    const auto& p=*ctx.motion;
    const auto& tire=*ctx.tire;
    if(mid.surface==-2. || end.surface==-2.) return false;
    const bool touch=end.surface>=0.;
    const double deflection=touch ? -end.distance : -tire.radius-ctx.suspension->travel;
    double normal[3],tangent[3],lateral[3],scale;
    std::fill_n(out.gn[i],16,0.);
    std::fill_n(out.gx[i],16,0.);
    std::fill_n(out.gy[i],16,0.);
    if(!gradient(ctx,motion,state,i,mid,end,deflection,normal,tangent,lateral,out.gn[i],scale)) return false;
    double offset[3],lateral_offset[3];
    for(int j=0;j<3;++j) {
        offset[j]=mid.surface>=0. ? mid.point[j]-motion.mid_positions[i][j] : -tire.radius*motion.mid_up[j];
        lateral_offset[j]=offset[j]-m.trails[i]*tangent[j];
    }
    const auto& spin=motion.mid_axes[i];
    out.radii[i]=tangent_port(m,i,spin,tangent,offset,out.gx[i],out.steering[i][0]);
    tangent_port(m,i,spin,lateral,lateral_offset,out.gy[i],out.steering[i][1]);
    out.steering[i][2]=-(m.target_deflection[i]-m.initial_deflection[i])/(p.dt*scale);
    out.guide[i][0]=guide_component(p.bias[i],tangent);
    out.guide[i][1]=guide_component(p.bias[i],lateral);
    out.guide[i][2]=guide_component(p.bias[i],normal);
    out.previous[i][0]=lab_dot(m.deformation[i],tangent);
    out.previous[i][1]=lab_dot(m.deformation[i],lateral);
    if(basis) {
        std::copy_n(tangent,3,basis[0]);
        std::copy_n(lateral,3,basis[1]);
        std::copy_n(normal,3,basis[2]);
    }
    const auto* wheels=ctx.wheels;
    double mu=wheels ? wheels->mu[i] : m.mu;
    if(wheels && wheels->split && touch && end.point[0]>=wheels->boundary) mu=wheels->right_mu;
    out.rolling[i]=wheels ? wheels->rolling[i] : m.rolling_coefficient;
    const double positive=lab_normal_positive(deflection);
    const double rate=(positive-lab_normal_positive(m.previous_deflection[i]))/p.dt;
    const double trial=(m.radial_k[i]*touch)*positive+(m.radial_d[i]*touch)*rate;
    out.normal[i]=(deflection>0. && trial>0. ? trial : 0.)*scale;
    tire_material(m,i,out.normal[i],out,mu);
    return true;
}

