#pragma once
#include <math.h>
#include <float.h>
#include <cstdint>
#include <cstring>
#include <algorithm>
#include "../fast_profile.hpp"
#include "fused_arithmetic.hpp"

static double lab_dot(const double a[3],const double b[3]) {
    double result=0.;
    for (int i=0;i<3;++i) result+=a[i]*b[i];
    return result;
}

static double dot(const double a[3], const double b[3]) {
    return lab_fma(a[2], b[2], lab_fma(a[1], b[1], a[0]*b[0]));
}

static double cross_component(double a, double b, double c, double d) {
    const double product = c*d;
    // Recover the rounding of the subtracting product, including near parallel vectors.
    return lab_fma(a,b,-product) + lab_fma(-c,d,product);
}

static void support_cross(const double a[3], const double b[3], double result[3]) {
    result[0]=cross_component(a[1],b[2],a[2],b[1]);
    result[1]=cross_component(a[2],b[0],a[0],b[2]);
    result[2]=cross_component(a[0],b[1],a[1],b[0]);
}

struct LabBoxSupport;

typedef struct {
    double center[3],axis[3],basis[2][3],edge[3];
    double radius,half_width,shoulder,crown;
    const LabBoxSupport* support;
} LabBoxCone;

#include "box_prepared_support.hpp"

static int lab_box_from_trig(const LabBoxCone *cone,double cosine,double sine,double normal[3],double wheel[3],double values[2]) {
    double tangent[3],negative[3],support_point[3],delta[3];
    for (int j=0;j<3;++j) {
        normal[j]=cosine*cone->basis[0][j]+sine*cone->basis[1][j];
        tangent[j]=-sine*cone->basis[0][j]+cosine*cone->basis[1][j];
        negative[j]=-normal[j];
    }
    if (!support_for_box(*cone,negative,support_point)) return 0;
    for (int j=0;j<3;++j) { wheel[j]=cone->center[j]+support_point[j]; delta[j]=wheel[j]-cone->edge[j]; }
    values[0]=lab_dot(normal,delta); values[1]=lab_dot(tangent,delta);
    return 1;
}

static void box_edge_bounds_values(double a,double b,double first,double out[3]) {
    double length=lab_sqrt((0.+a*a)+b*b),squared=length*length-first*first;
    double minimum=b<a ? b : a,maximum=b>a ? b : a;
    double negative_a=a<0. ? a : 0.,negative_b=b<0. ? b : 0.;
    double positive_a=a>0. ? a : 0.,positive_b=b>0. ? b : 0.;
    double low=minimum<0. ? -lab_sqrt((0.+negative_a*negative_a)+negative_b*negative_b) : minimum;
    double high=maximum>0. ? lab_sqrt((0.+positive_a*positive_a)+positive_b*positive_b) : maximum;
    out[0]=lab_sqrt(squared<0. ? 0. : squared);
    out[1]=low;
    out[2]=high;
}

typedef struct {
    double distance,normal[3],wheel[3],road[3],plane_offset;
    int found,plane;
} LabBoxWitness;

static void lab_box_witness(LabBoxWitness *best,double distance,const double normal[3],const double wheel[3],
    const double road[3],int plane,double plane_offset) {
    if (best->found && distance<=best->distance) return;
    best->found=1;best->distance=distance;best->plane=plane;best->plane_offset=plane_offset;
    memcpy(best->normal,normal,sizeof(best->normal));
    memcpy(best->wheel,wheel,sizeof(best->wheel));
    memcpy(best->road,road,sizeof(best->road));
}

static void average_rotated_vector(const double value[3],const double axis[3],
                                   double average_sine,double average_cosine,double average[3]) {
    const double projection=dot(value,axis);
    double tangent[3];
    tangent[0]=axis[1]*value[2]-axis[2]*value[1];
    tangent[1]=axis[2]*value[0]-axis[0]*value[2];
    tangent[2]=axis[0]*value[1]-axis[1]*value[0];
    for (int a=0; a<3; ++a) {
        const double parallel=projection*axis[a], radial=value[a]-parallel;
        average[a]=parallel+average_sine*radial+average_cosine*tangent[a];
    }
}

static double crown_secant_value(double a0,double a1,double radius,double half_width,double shoulder,double crown) {
    double half=half_width-shoulder,core=radius-shoulder;
    double r0=1-a0*a0,r1=1-a1*a1;
    double b0=lab_sqrt(r0>0. ? r0 : 0.),b1=lab_sqrt(r1>0. ? r1 : 0.);
    int inside0=crown>0. && fabs(a0)*half<2*crown*b0;
    int inside1=crown>0. && fabs(a1)*half<2*crown*b1;
    double radial=b0+b1!=0. ? -(a0+a1)/(b0+b1) : 0.;
    if (inside0 && inside1)
        return core*radial+(half*half)/(4*crown)*((a0+a1)-a0*a0*radial/b0)/b1;
    if (!inside0 && !inside1) {
        double axial=a1!=a0 ? (fabs(a1)-fabs(a0))/(a1-a0) : (a0!=0. ? copysign(1.,a0) : 0.);
        return half*axial+(core-crown)*radial;
    }
    double h0=inside0 ? core*b0+(half*half)*a0*a0/(4*crown*b0) : half*fabs(a0)+(core-crown)*b0;
    double h1=inside1 ? core*b1+(half*half)*a1*a1/(4*crown*b1) : half*fabs(a1)+(core-crown)*b1;
    return (h1-h0)/(a1-a0);
}

static int lab_box_section_trig(const LabBoxCone*,double angle,double trig[2]) {
    trig[0]=cos(angle);trig[1]=sin(angle);return 1;
}

#include <array>
#include <cstdint>

struct AxisEntry {
    bool valid=false;
    double key[7];
    double offsets[6][3];
};

using BoxAxisCache = std::array<AxisEntry, 256>;

static int lab_box_axis_values(const double center[3],const double axis[3],double radius,double width,
                               double shoulder,double crown,double normals[6][3],double wheels[6][3],
                               BoxAxisCache& cache) {
    const double key[]={axis[0],axis[1],axis[2],radius,width,shoulder,crown};
    std::uint64_t bits[7];
    std::memcpy(bits,key,sizeof(bits));
    std::uint64_t index=0;
    for(auto word : bits) {
        index=(index^word)*0x9e3779b185ebca87ULL;
        index ^= index>>29;
    }
    auto& entry=cache[index%cache.size()];
    const bool hit=entry.valid && std::memcmp(entry.key,key,sizeof(key))==0;
    if(!hit) {
        entry.valid=false;
        const double axis_sq=dot(axis,axis);
        const double length=lab_sqrt(axis_sq);
        const double half=width-shoulder;
        if(!(axis_sq>0. && isfinite(length) && half!=0.)) return 0;
        const double core=radius-shoulder;
        const double inv_len=1./length;
        const double u[3]={axis[0]*inv_len,axis[1]*inv_len,axis[2]*inv_len};
        for(int i=0;i<3;++i) {
            const int negative=2*i,positive=negative+1;
            const double axial=u[i];
            const int j1=(i+1)%3,j2=(i+2)%3;
            const double radial_len=lab_sqrt(u[j1]*u[j1]+u[j2]*u[j2]);
            double x,tread;
            support_profile(axial,radial_len,core,half,crown,x,tread);
            const double radial_scale=radial_len!=0. ? tread/radial_len : 0.;
            for(int k=0;k<3;++k) {
                const double radial_k=(k==i ? 1. : 0.)-axial*u[k];
                const double off=lab_fma(radial_scale,radial_k,x*u[k])+(k==i ? shoulder : 0.);
                entry.offsets[negative][k]=off;
                entry.offsets[positive][k]=-off;
            }
        }
        std::memcpy(entry.key,key,sizeof(key));
        entry.valid=true;
    }
    for(int i=0;i<3;++i) {
        const int negative=2*i,positive=negative+1;
        for(int k=0;k<3;++k) {
            normals[negative][k]=k==i ? -1. : 0.;
            normals[positive][k]=k==i ? 1. : 0.;
            wheels[negative][k]=center[k]+entry.offsets[negative][k];
            wheels[positive][k]=center[k]+entry.offsets[positive][k];
        }
    }
    return 1;
}


static int lab_box_section_value(const LabBoxCone *cone,double angle,double normal[3],double wheel[3],double values[2]) {
    double trig[2];
    return lab_box_section_trig(cone,angle,trig) && lab_box_from_trig(cone,trig[0],trig[1],normal,wheel,values);
}



#include "box_analytic_root.hpp"

/* 同一已验证的双精度 Box 本构，直接在轮心批量遍历中调用。 */
static int lab_fast_box_curvature(const LabBoxCone *cone,int axis,double values[3]) {
    double sum=0.;
    for (int j=0;j<3;++j)
        if (j!=axis) sum+=cone->axis[j]*cone->axis[j];
    double rho=lab_sqrt(sum);
    if (rho>=1.) return 0;
    double q=lab_sqrt(1.-rho*rho);
    double radius=cone->radius-cone->shoulder,width=cone->half_width-cone->shoulder;
    double coefficient=width*width/(4.*cone->crown);
    double q3=q*q*q;
    double first=radius*rho/q+coefficient*(2.*rho/q+(rho*rho*rho)/q3);
    double second=radius/q3+coefficient*(2.+rho*rho)/(q3*q*q);
    if (rho>2.*cone->crown/lab_sqrt(width*width+4.*cone->crown*cone->crown))
        first=fmax(first,width+radius*rho/q);
    values[0]=first*rho;
    values[1]=second*rho*rho+first*rho;
    values[2]=(radius-cone->crown)*q+cone->shoulder;
    return 1;
}

static void box_axis_endpoint(const LabBoxCone& cone,const double normals[6][3],const double wheels[6][3],
                              const int fixed[2],int row,bool high,double values[2]) {
    const int first=2*fixed[0]+int((row&2)!=0), second=2*fixed[1]+int((row&1)!=0);
    const int face=high ? second : first, tangent=high ? first : second;
    double delta[3];
    for(int j=0;j<3;++j) delta[j]=wheels[face][j]-cone.edge[j];
    values[0]=lab_dot(normals[face],delta);
    values[1]=(high ? -1. : 1.)*lab_dot(normals[tangent],delta);
}

static int lab_box_section_values_with_axes(LabBoxCone cone,const double half[3],
    double tolerance,LabBoxWitness *witness,const double normals[6][3],const double wheels[6][3],
    double incumbent=INFINITY,bool prune=false) {
    constexpr double ceiling=1.5707963267948966;
    const bool check_incumbent=prune && isfinite(incumbent);
    for (int free_axis=0;free_axis<3;++free_axis) {
        double clearance=fmin(half[free_axis]-wheels[2*free_axis][free_axis],wheels[2*free_axis+1][free_axis]+half[free_axis]);
        if (clearance<=0.) continue;
        double values[3];
        if (!lab_fast_box_curvature(&cone,free_axis,values)) continue;
        double first=values[0],second=values[1],lower_support=values[2];
        int fixed[2],count=0;
        LabBoxWitness best={0};
        for (int index=0;index<3;++index) {
            if (index==free_axis) continue;
            fixed[count++]=index;
            for (int side=0;side<2;++side) {
                int row=2*index+side,eligible=1;
                double distance=lab_dot(normals[row],wheels[row])-half[index],road[3];
                for (int j=0;j<3;++j) {
                    road[j]=wheels[row][j]-distance*normals[row][j];
                    if (j!=index && !(fabs(road[j])<=half[j]+tolerance)) eligible=0;
                }
                if (eligible) lab_box_witness(&best,distance,normals[row],wheels[row],road,1,half[index]);
            }
        }
        double max_bound=-INFINITY;
        for (int row=0;row<4;++row) {
            for (int j=0;j<3;++j) cone.edge[j]=0.;
            double delta[2];
            for (int k=0;k<2;++k) {
                double sign=(row & (k==0 ? 2 : 1)) ? 1. : -1.;
                int index=fixed[k];
                cone.edge[index]=sign*half[index];
                delta[k]=(cone.center[index]-cone.edge[index])*sign;
                for (int j=0;j<3;++j) cone.basis[k][j]=sign*(j==index ? 1. : 0.);
            }
            double normal[3],wheel[3],at_lo[2],at_hi[2],bounds[3];
            box_edge_bounds_values(delta[0],delta[1],first,bounds);
            box_axis_endpoint(cone,normals,wheels,fixed,row,false,at_lo);
            box_axis_endpoint(cone,normals,wheels,fixed,row,true,at_hi);
            if(auto* profile=fast_solver::active_profile) {
                if((static_cast<std::uint64_t>(profile->endpoints++) & 1023)==0) {
                    double check[2];
                    if(lab_box_from_trig(&cone,0.,1.,normal,wheel,check)) {
                        ++profile->endpoints_checked;
                        for(int i=0;i<2;++i)
                            profile->endpoint_exact_delta=fmax(profile->endpoint_exact_delta,fabs(check[i]-at_hi[i]));
                    }
                    if(lab_box_section_value(&cone,ceiling,normal,wheel,check))
                        for(int i=0;i<2;++i)
                            profile->endpoint_trig_delta=fmax(profile->endpoint_trig_delta,fabs(check[i]-at_hi[i]));
                }
            }
            double upper=fmax(at_lo[0],at_hi[0]);
            double critical=bounds[0],minimum_dot=bounds[1],maximum_dot=bounds[2];
            if (critical>second && minimum_dot>-critical) {
                if (at_lo[1]>0. && at_hi[1]<0.) {
                    double values[2];
                    const bool newton=propose_box_root(cone,ceiling,at_lo[1],at_hi[1],tolerance,normal,wheel,values);
                    if(auto* profile=fast_solver::active_profile)
                        ++(newton ? profile->newton_roots : profile->bisection_roots);
                    if (!newton) {
                        double lo=0.,hi=ceiling;
                        for (int iteration=0;iteration<52;++iteration) {
                            const double middle=(lo+hi)/2.;
                            if (!lab_box_section_value(&cone,middle,normal,wheel,values)) return -1;
                            if (values[1]>0.) lo=middle;else hi=middle;
                        }
                        if (!lab_box_section_value(&cone,(lo+hi)/2.,normal,wheel,values)) return -1;
                    }
                    double distance=values[0],road[3],squared=0.;
                    if (check_incumbent && distance - 64.*DBL_EPSILON*(1.+fabs(distance)) > incumbent)
                        return 3;
                    upper=fmax(upper,distance);
                    memcpy(road,cone.edge,sizeof(road));road[free_axis]=wheel[free_axis];
                    for (int j=0;j<3;++j) {
                        double error=wheel[j]-road[j]-distance*normal[j];
                        squared+=error*error;
                    }
                    if (fabs(road[free_axis])<=half[free_axis]+tolerance && lab_sqrt(squared)<=tolerance)
                        lab_box_witness(&best,distance,normal,wheel,road,0,0.);
                }
            } else if (!(critical>second && maximum_dot<critical)) {
                upper=maximum_dot-lower_support;
            }
            max_bound=fmax(max_bound,upper);
        }
        if (best.found && (best.distance>=0. || (-best.distance<clearance && max_bound<=best.distance+tolerance)))
            {*witness=best;return 1;}
    }
    return 0;
}

static int lab_box_section_values(LabBoxCone cone,const double half[3],
    double tolerance,LabBoxWitness *witness,BoxAxisCache& cache) {
    double normals[6][3],wheels[6][3];
    if (!lab_box_axis_values(cone.center,cone.axis,cone.radius,cone.half_width,cone.shoulder,cone.crown,normals,wheels,cache))
        return -1;
    return lab_box_section_values_with_axes(cone,half,tolerance,witness,normals,wheels);
}
