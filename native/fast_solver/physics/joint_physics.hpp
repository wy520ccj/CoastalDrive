#pragma once
#include <cassert>
#include <cstddef>
#include <cstring>
#include <float.h>
#include <math.h>

/* CPython 3.14.2 vector_norm两维原算法；缩放/补偿平方/微分校正均保持。
 * 来源Modules/mathmodule.c，许可见licenses/CPython-LICENSE.txt。 */
typedef struct{ double hi; double lo; } HypotPair;

static HypotPair
hypot_fast_sum(double a, double b)
{

    assert(fabs(a) >= fabs(b));
    double x = a + b;
    double y = (a - x) + b;
    return HypotPair{x, y};
}

static HypotPair
hypot_product(double x, double y)
{

    double z = x * y;
    double zz = fma(x, y, -z);
    return HypotPair{z, zz};
}

static inline double
hypot_vector_norm(std::ptrdiff_t n, double *vec, double max, int found_nan)
{
    double x, h, scale, csum = 1.0, frac1 = 0.0, frac2 = 0.0;
    HypotPair pr, sm;
    int max_e;
    std::ptrdiff_t i;

    if (isinf(max)) {
        return max;
    }
    if (found_nan) {
        return NAN;
    }
    if (max == 0.0 || n <= 1) {
        return max;
    }
    frexp(max, &max_e);
    if (max_e < -1023) {

        for (i=0 ; i < n ; i++) {
            vec[i] /= DBL_MIN;
        }
        return DBL_MIN * hypot_vector_norm(n, vec, max / DBL_MIN, found_nan);
    }
    scale = ldexp(1.0, -max_e);
    assert(max * scale >= 0.5);
    assert(max * scale < 1.0);
    for (i=0 ; i < n ; i++) {
        x = vec[i];
        assert(isfinite(x) && fabs(x) <= max);
        x *= scale;
        assert(fabs(x) < 1.0);
        pr = hypot_product(x, x);
        assert(pr.hi <= 1.0);
        sm = hypot_fast_sum(csum, pr.hi);
        csum = sm.hi;
        frac1 += pr.lo;
        frac2 += sm.lo;
    }
    h = sqrt(csum - 1.0 + (frac1 + frac2));
    pr = hypot_product(-h, h);
    sm = hypot_fast_sum(csum, pr.hi);
    csum = sm.hi;
    frac1 += pr.lo;
    frac2 += sm.lo;
    x = csum - 1.0 + (frac1 + frac2);
    h +=  x / (2.0 * h);
    return h / scale;
}

static double hypot_two(double x,double y) {
    double vec[2]={fabs(x),fabs(y)},maximum=0.;
    for (int i=0;i<2;++i) if (vec[i]>maximum) maximum=vec[i];
    return hypot_vector_norm(2,vec,maximum,isnan(x) || isnan(y));
}

typedef struct {
    double inertia[16][16],momentum[16],known[16],ports[10][16],response[10],engine[16];
    double downstream[3][16],downstream_inertias[3],downstream_axes[3][3],old_down[3];
    double engine_axis[3],shaft_axis[3],axes[4][3],arms[4][3],guides[4][3],wheel_known[4][3];
    double world_inertia[3][3],external_torque[3],start_angular[3];
    double brakes[4],capacity[3],bias[2],viscosity[3],rolling[4];
    double dt,ratio,share,final_drive,efficiency,clutch,sync_capacity;
    double engine_torque,engine_drag,engine_inertia,shaft_inertia,wheel_inertia;
    double rolling_speed,slip_speed,stiffness,damping,shape,curvature;
    int synchronizing,body_gyro;
} UnsprungFixed;

typedef struct {
    double gx[4][16],gy[4][16],gn[4][16],radii[4],steering[4][3],guide[4][3];
    double previous[4][2],rolling[4],suspension[4],normal[4],parameters[4][3],camber[4];
} UnsprungConfiguration;

typedef struct {
    double target[2],elastic[2],rate[2],patch[2],kappa,alpha;
    const char *mode;
} UnsprungContact;

typedef struct {
    double down[3],surface[4][3],rolling[4],speed[10],gyro[3],body_torque[3];
    UnsprungContact contact[4];
} UnsprungDetails;

static int tire_curve_values_tan(double kappa,double tan_alpha,double grip,double cx,double cy,
    double shape,double curvature,double target[2],double camber) {
    target[0]=target[1]=0.;
    if (grip==0.) return 1;
    double qx=cx*kappa,qy=-cy*tan_alpha,magnitude;
    if (camber!=0.) qy+=camber;
    double sq=qx*qx+qy*qy;
    magnitude=(sq>1e-200 && sq<1e200) ? sqrt(sq) : hypot_two(qx,qy);
    if (magnitude==0.) return 1;
    double n=magnitude/(shape*grip);
    double force=grip*sin(shape*atan(n-curvature*(n-atan(n))));
    double scale=force/magnitude;
    target[0]=scale*qx; target[1]=scale*qy;
    return 1;
}

static int tire_curve_values(double kappa,double alpha,double grip,double cx,double cy,
    double shape,double curvature,double target[2],double camber) {
    return tire_curve_values_tan(kappa,tan(alpha),grip,cx,cy,shape,curvature,target,camber);
}

static int tire_contact_camber_values(const double force[2],const double previous[2],const double slip[2],
    double denominator,int rolling,double grip,double cx,double cy,double dt,double stiffness,double damping,
    double shape,double curvature,double target[2],double deformation[2],double rate[2],
    double patch[2],double *kappa,double *alpha,const char **mode,double camber) {
    double inv_impedance=1./(stiffness*dt+damping);
    double impedance=stiffness*dt+damping;
    for (int i=0; i<2; ++i) {
        rate[i]=(force[i]-stiffness*previous[i])*inv_impedance;
        deformation[i]=previous[i]+dt*rate[i]; patch[i]=slip[i]-rate[i];
    }
    double inv_denom=1./denominator;
    *kappa=patch[0]*inv_denom;
    double tan_alpha=-patch[1]*inv_denom;
    if (alpha) *alpha=atan2(-patch[1],denominator);
    if (rolling) {
        if (!tire_curve_values_tan(*kappa,tan_alpha,grip,cx,cy,shape,curvature,target,camber)) return 0;
        *mode="compliant-rolling";
    } else {
        double trial[2],magnitude;
        for (int i=0; i<2; ++i) trial[i]=stiffness*previous[i]+impedance*slip[i];
        double sq=trial[0]*trial[0]+trial[1]*trial[1];
        magnitude=(sq>1e-200 && sq<1e200) ? sqrt(sq) : hypot_two(trial[0],trial[1]);
        if (magnitude<=grip) {
            target[0]=trial[0]; target[1]=trial[1]; *mode="compliant-sticking";
        } else {
            double scale=grip/magnitude;
            for (int i=0; i<2; ++i) target[i]=scale*trial[i];
            *mode="compliant-sliding";
        }
    }
    return 1;
}

static double lab_joint_clip(double value,double lower,double upper) {
    if (lower>upper) return upper;
    if (value<lower) return lower;
    if (value>upper) return upper;
    return value;
}
static double lab_joint_array_clip(double value,double lower,double upper) {
    if (isnan(value)) return value;
    if (isnan(lower)) return lower;
    if (isnan(upper)) return upper;
    value=value>lower ? value : lower;
    return value<upper ? value : upper;
}

static void joint_cross(const double *a,const double *b,double *c) {
    c[0]=a[1]*b[2]-a[2]*b[1];c[1]=a[2]*b[0]-a[0]*b[2];c[2]=a[0]*b[1]-a[1]*b[0];
}

static double unsprung_dot(const double *row,const double *value,int size) {
    double sum=0.;
    for (int i=0;i<size;++i) sum+=row[i]*value[i];
    return sum;
}

static void unsprung_solve3(const double input[3][3],double value[3]) {
    double a[3][3];
    memcpy(a,input,sizeof(a));
    for (int j=0;j<2;++j) {
        int pivot=j;
        for (int i=j+1;i<3;++i) if (fabs(a[i][j])>fabs(a[pivot][j])) pivot=i;
        if (pivot!=j) {
            for (int k=j;k<3;++k) { double swap=a[j][k]; a[j][k]=a[pivot][k]; a[pivot][k]=swap; }
            double swap=value[j]; value[j]=value[pivot]; value[pivot]=swap;
        }
        for (int i=j+1;i<3;++i) {
            double factor=a[i][j]/a[j][j];
            for (int k=j+1;k<3;++k) a[i][k]-=factor*a[j][k];
            value[i]-=factor*value[j];
        }
    }
    for (int i=2;i>=0;--i) {
        value[i]/=a[i][i];
        for (int j=0;j<i;++j) value[j]-=a[j][i]*value[i];
    }
}

static void unsprung_gyro_impulse(const UnsprungFixed *w,const double body_torque[3],double gyro[3]) {
    double angular[3],momentum[3],jacobian[3][3],correction[3];
    for (int i=0;i<3;++i) angular[i]=body_torque[i]-w->external_torque[i];
    unsprung_solve3(w->world_inertia,angular);
    for (int i=0;i<3;++i) angular[i]=w->start_angular[i]+w->dt*angular[i];
    for (int i=0;i<3;++i) momentum[i]=unsprung_dot(w->world_inertia[i],angular,3);
    joint_cross(angular,momentum,correction);
    for (int i=0;i<3;++i) {
        double inertia_column[3],basis[3]={0.},left[3],right[3];
        for (int j=0;j<3;++j) inertia_column[j]=w->world_inertia[j][i];
        basis[i]=1.;
        joint_cross(angular,inertia_column,left);
        joint_cross(momentum,basis,right);
        for (int j=0;j<3;++j)
            jacobian[j][i]=w->world_inertia[j][i]+w->dt*(left[j]-right[j]);
        correction[i]*=w->dt;
    }
    unsprung_solve3(jacobian,correction);
    for (int i=0;i<3;++i) gyro[i]=unsprung_dot(w->world_inertia[i],correction,3)*-1.;
}

static void unsprung_ports(const UnsprungFixed *w,const double torque[10],const double speed[10],
                           const double inertial_torques[3],double result[10],double gear_loss_transition=0.) {
    double drive=w->ratio*(torque[1]-torque[2]);
    double axle[2]={w->share*drive-w->final_drive*(w->share*inertial_torques[0]+inertial_torques[1]),
        (1-w->share)*drive-w->final_drive*((1-w->share)*inertial_torques[0]+inertial_torques[2])};
    result[0]=torque[0]-lab_joint_clip(torque[0]+speed[0]/(w->dt*w->response[0]),-w->clutch,w->clutch);
    if (w->ratio!=0.&&!w->synchronizing) {
        result[1]=speed[1]/(w->dt*w->response[1]);
        double slope=torque[1]*speed[2]>=0. ? 1-w->efficiency : 1-1/w->efficiency;
        // 近零速按轴速连续衰减损耗矩，跨过零点时保持被动耗散。
        if (gear_loss_transition>0.) slope*=fmin(1.,fabs(speed[2])/gear_loss_transition);
        result[2]=torque[2]-slope*torque[1];
    } else {
        result[1]=w->ratio!=0. ? torque[1]-lab_joint_clip(torque[1]+speed[1]/(w->dt*w->response[1]),
                                                         -w->sync_capacity,w->sync_capacity) : torque[1];
        result[2]=torque[2];
    }
    for (int i=0;i<4;++i) {
        int j=3+i;
        result[j]=torque[j]-lab_joint_array_clip(torque[j]+speed[j]/(w->dt*w->response[j]),-w->brakes[i],w->brakes[i]);
    }
    for (int i=0;i<3;++i) {
        double limit=w->capacity[i];
        if (i<2&&w->bias[i]>1.) {
            double capacity=fabs(axle[i])*(w->bias[i]-1.)/(2*(w->bias[i]+1.));
            if (capacity<limit) limit=capacity;
        }
        result[7+i]=torque[7+i]-lab_joint_array_clip(w->viscosity[i]*speed[7+i],-limit,limit);
    }
}

static void unsprung_fixed_values(const UnsprungFixed *w,const UnsprungConfiguration *g,
                                  const double values[34],double residual[34],UnsprungDetails *details,double gear_loss_transition=0.) {
    const double *end=values,*forces=values+16,*torques=values+24;
    double inertial_torques[3],spin[3],rotor_bias[3],body_torque[3],wheel_moment[3]={0.};
    for (int j=0;j<3;++j) {
        details->down[j]=unsprung_dot(w->downstream[j],end,16);
        inertial_torques[j]=w->downstream_inertias[j]*(details->down[j]-w->old_down[j])/w->dt;
    }
    for (int j=0;j<3;++j) {
        double wheels=0.,downstream=0.;
        for (int i=0;i<4;++i) wheels+=end[12+i]*w->axes[i][j];
        for (int i=0;i<3;++i) downstream+=(w->downstream_inertias[i]*details->down[i])*w->downstream_axes[i][j];
        spin[j]=w->engine_inertia*end[10]*w->engine_axis[j]+w->shaft_inertia*end[11]*w->shaft_axis[j]
            -w->wheel_inertia*wheels+downstream;
    }
    joint_cross(end+3,spin,rotor_bias);
    double drag=w->engine_drag*unsprung_dot(w->engine,end,16);
    for (int i=0;i<4;++i) {
        double *surface=details->surface[i];
        surface[0]=(unsprung_dot(g->gx[i],end,16)+g->steering[i][0])+g->guide[i][0];
        surface[1]=(unsprung_dot(g->gy[i],end,16)+g->steering[i][1])+g->guide[i][1];
        surface[2]=(unsprung_dot(g->gn[i],end,16)+g->steering[i][2])+g->guide[i][2];
        double wheel_speed=g->radii[i]*end[12+i],absolute=fabs(wheel_speed);
        double radius_squared=g->radii[i]*g->radii[i];
        details->rolling[i]=g->rolling[i]*g->normal[i]*radius_squared*end[12+i]
            /(absolute>w->rolling_speed ? absolute : w->rolling_speed);
        if (w->body_gyro) {
            double force[3],moment[3];
            for (int j=0;j<3;++j)
                force[j]=forces[2*i]*g->gx[i][j]+forces[2*i+1]*g->gy[i][j]+g->normal[i]*g->gn[i][j]
                    -g->suspension[i]*w->guides[i][j]+w->wheel_known[i][j];
            joint_cross(w->arms[i],force,moment);
            for (int j=0;j<3;++j) wheel_moment[j]+=moment[j];
        }
        double denominator=fabs(surface[0]+wheel_speed);
        if (w->slip_speed>denominator) denominator=w->slip_speed;
        const double slip[2]={-surface[0],-surface[1]},*p=g->parameters[i];
        UnsprungContact *c=details->contact+i;
        tire_contact_camber_values(forces+2*i,g->previous[i],slip,denominator,w->rolling[i]!=0.,p[0],p[1],p[2],
            w->dt,w->stiffness,w->damping,w->shape,w->curvature,c->target,c->elastic,c->rate,c->patch,
            &c->kappa,nullptr,&c->mode,g->camber[i]);
        for (int j=0;j<2;++j) residual[16+2*i+j]=forces[2*i+j]-c->target[j];
    }
    for (int j=0;j<16;++j) {
        double normal=0.,fx=0.,fy=0.,torque=0.;
        for (int i=0;i<4;++i) {
            normal+=g->gn[i][j]*g->normal[i];
            fx+=g->gx[i][j]*forces[2*i];
            fy+=g->gy[i][j]*forces[2*i+1];
        }
        for (int i=0;i<10;++i) torque+=w->ports[i][j]*torques[i];
        double suspension=j>=6&&j<10 ? g->suspension[j-6] : 0.;
        double reaction=w->known[j]+w->engine_torque*w->engine[j]-drag*w->engine[j];
        reaction=(((reaction-suspension)+normal)+fx)+fy-torque;
        if (j>=12) reaction-=details->rolling[j-12];
        double rotor=j>=3&&j<6 ? rotor_bias[j-3] : 0.;
        if (j>=3&&j<6&&w->body_gyro) body_torque[j-3]=reaction-rotor-wheel_moment[j-3];
        residual[j]=(unsprung_dot(w->inertia[j],end,16)-w->momentum[j])-w->dt*(reaction-rotor);
    }
    if (w->body_gyro) {
        memcpy(details->body_torque,body_torque,sizeof(body_torque));
        unsprung_gyro_impulse(w,body_torque,details->gyro);
        for (int i=0;i<3;++i) residual[3+i]-=details->gyro[i];
    } else memset(details->gyro,0,sizeof(details->gyro));
    for (int i=0;i<10;++i) details->speed[i]=unsprung_dot(w->ports[i],end,16);
    unsprung_ports(w,torques,details->speed,inertial_torques,residual+24,gear_loss_transition);
}