#pragma once
#include "road_physics.hpp"

struct Tire {
    double radius,width,shoulder,crown,limit;
};

#include "box_envelope.hpp"

struct Surface {
    double type,bounds[6],frame[3][3],translation[3],shape[8];
};

struct Hit {
    double surface,distance,point[3],normal[3],plane,offset;
};
struct ContactMemo {
    std::uint64_t valid,key[6];
    Hit hit;
};
static_assert(sizeof(Tire)==5*sizeof(double));
static_assert(sizeof(Surface)==27*sizeof(double));
static_assert(sizeof(Hit)==10*sizeof(double));
static_assert(sizeof(ContactMemo)==17*sizeof(double));

static void to_world(const Surface& surface,const double local[3],double world[3]) {
    const auto& f=surface.frame;
    for(int j=0;j<3;++j)
        world[j]=lab_fma(f[2][j],local[2],lab_fma(f[0][j],local[0],f[1][j]*local[1]));
}

static bool horizontal_plane(const Surface& surface) {
    constexpr double identity[3][3]={{1.,0.,0.},{0.,1.,0.},{0.,0.,1.}};
    constexpr double plane[7]={0.,0.,1.,0.,0.,0.,1.};
    return surface.type==2. && std::memcmp(surface.frame,identity,sizeof(identity))==0 &&
           surface.translation[0]==0. && surface.translation[1]==0. && surface.translation[2]==0. &&
           std::memcmp(surface.shape,plane,sizeof(plane))==0;
}

static int from_horizontal_plane(const Surface& surface,const double center[3],const double axis[3],
                                 const Tire& tire,Hit& hit) {
    double lower[3];
    if(!flat_support(axis,tire.radius,tire.width,tire.shoulder,tire.crown,lower)) return 2;
    hit.distance=center[2]+lower[2];
    hit.point[0]=center[0]+lower[0];
    hit.point[1]=center[1]+lower[1];
    hit.point[2]=0.;
    hit.normal[2]=1.;
    hit.plane=1.;
    hit.offset=surface.shape[7];
    return 1;
}

static int from_plane(const Surface& surface,const double center[3],const double axis[3],const Tire& tire,Hit& hit) {
    double local_center[3],local_axis[3];
    for(int j=0;j<3;++j) {
        local_center[j]=lab_dot(surface.frame[j],center)+surface.translation[j];
        local_axis[j]=lab_dot(surface.frame[j],axis);
    }
    double negative[3],lower[3],wheel[3],point[3];
    for(int j=0;j<3;++j) negative[j]=-surface.shape[j];
    if(!support_values(negative,local_axis,tire.radius,tire.width,tire.shoulder,tire.crown,lower)) return 2;
    for(int j=0;j<3;++j) wheel[j]=local_center[j]+lower[j];
    hit.distance=lab_dot(surface.shape,wheel)-surface.shape[3];
    for(int j=0;j<3;++j) {
        point[j]=(wheel[j]-hit.distance*surface.shape[j])-surface.translation[j];
        hit.normal[j]=surface.shape[4+j];
    }
    to_world(surface,point,hit.point);
    hit.plane=1.;
    hit.offset=surface.shape[7];
    return 1;
}

static int from_surface(const Surface& surface,const double center[3],const double axis[3],const Tire& tire,Hit& hit,
                        BoxAxisCache& cache,double incumbent,bool prune) {
    if(surface.type==2.) return from_plane(surface,center,axis,tire,hit);
    if(surface.type!=1.) return 2;
    double local_center[3],local_axis[3];
    for(int j=0;j<3;++j) {
        local_center[j]=lab_dot(surface.frame[j],center)+surface.translation[j];
        local_axis[j]=lab_dot(surface.frame[j],axis);
    }
    const double* half=surface.shape;
    const double len=lab_sqrt(lab_dot(local_axis,local_axis));
    if(!(len>0.)) return 2;
    double unit_axis[3];
    for(int j=0;j<3;++j) unit_axis[j]=local_axis[j]/len;
    if (prune) {
        const auto envelope=tire_envelope_gap(local_center,unit_axis,half,tire);
        const double guarded_limit=tire.limit+64.*DBL_EPSILON*(1.+tire.limit);
        if (envelope.squared>guarded_limit*guarded_limit) return 0;
        if (envelope.signed_lower>incumbent) return 3;
        const double core_width=tire.width-tire.shoulder;
        const double core_radius=tire.radius-tire.shoulder;
        if (core_width>0. && core_radius>=0. && tire.shoulder>=0. && tire.crown>=0. && tire.crown<=core_radius) {
            double diff[3];
            for(int j=0;j<3;++j) {
                const double clamped=fmax(-half[j],fmin(half[j],local_center[j]));
                diff[j]=local_center[j]-clamped;
            }
            const double dist2=lab_dot(diff,diff);
            if (dist2>0.) {
                const double d_center=lab_sqrt(dist2);
                const double inv_d=1./d_center;
                const double axial=fmin(1.,fabs(lab_dot(diff,unit_axis)*inv_d));
                const double radial=lab_sqrt(fmax(0.,1.-axial*axial));
                double x,tread;
                support_profile(axial,radial,core_radius,core_width,tire.crown,x,tread);
                const double h=tread*radial+x*axial+tire.shoulder;
                const double guard=64.*DBL_EPSILON*(1.+d_center+h+tire.radius+
                    fabs(local_center[0])+fabs(local_center[1])+fabs(local_center[2])+half[0]+half[1]+half[2]);
                const double lower=(d_center-h)-guard;
                if (lower>tire.limit) return 0;
                if (lower>incumbent) return 3;
            }
        }
    }
    double normals[6][3],wheels[6][3];
    if(!lab_box_axis_values(local_center,unit_axis,tire.radius,tire.width,tire.shoulder,tire.crown,normals,wheels,cache)) return 2;
    double gap_squared=0.,sep_lower=-INFINITY;
    for(int j=0;j<3;++j) {
        const double signed_j=fmax(wheels[2*j+1][j]-half[j],-half[j]-wheels[2*j][j]);
        const double guard_j=64.*DBL_EPSILON*(1.+fabs(local_center[j])+half[j]+tire.radius+tire.limit);
        sep_lower=fmax(sep_lower,signed_j-guard_j);
        const double gap=fmax(0.,signed_j);
        gap_squared+=gap*gap;
    }
    const bool outside=lab_sqrt(gap_squared)>tire.limit;
    if(outside) return 0;
    if(prune && isfinite(incumbent)) {
        if(sep_lower>incumbent) return 3;
        if(incumbent>=0. && gap_squared>0.) {
            const double guarded_inc=incumbent+64.*DBL_EPSILON*(1.+incumbent+tire.radius);
            if(gap_squared>guarded_inc*guarded_inc) return 3;
        }
    }
    if(!(tire.crown>0.)) return 2;
    LabBoxCone cone={.radius=tire.radius,.half_width=tire.width,.shoulder=tire.shoulder,.crown=tire.crown};
    for(int j=0;j<3;++j) {
        cone.center[j]=local_center[j];
        cone.axis[j]=unit_axis[j];
    }
    LabBoxSupport cached_support;
    cached_support.axis_squared=1.;
    cached_support.length=1.;
    cached_support.half=tire.width-tire.shoulder;
    cached_support.core=tire.radius-tire.shoulder;
    for(int j=0;j<3;++j) cached_support.unit[j]=unit_axis[j];
    if(cached_support.half!=0.) cone.support=&cached_support;
    double scale=fmax(1.,lab_sqrt(lab_dot(local_center,local_center)));
    for(int j=0;j<3;++j) scale=fmax(scale,half[j]);
    LabBoxWitness witness;
    const int section_status=lab_box_section_values_with_axes(
        cone,half,128.*DBL_EPSILON*scale,&witness,normals,wheels,incumbent,prune);
    if(section_status==3) return 3;
    if(section_status!=1) return 2;
    double point[3];
    for(int j=0;j<3;++j) point[j]=witness.road[j]-surface.translation[j];
    to_world(surface,witness.normal,hit.normal);
    to_world(surface,point,hit.point);
    const double normal_length=lab_sqrt(lab_dot(hit.normal,hit.normal));
    for(double& component : hit.normal) component/=normal_length;
    hit.distance=witness.distance;
    hit.plane=witness.plane;
    hit.offset=witness.plane ? witness.plane_offset-lab_dot(witness.normal,surface.translation) : 0.;
    return 1;
}

static bool inside_road_bounds(const Surface& surface,const double center[3],double limit) {
    const auto& b=surface.bounds;
    return !(center[1]<b[1]-limit || center[1]>b[4]+limit ||
             center[0]<b[0]-limit || center[0]>b[3]+limit ||
             center[2]<b[2]-limit || center[2]>b[5]+limit);
}

