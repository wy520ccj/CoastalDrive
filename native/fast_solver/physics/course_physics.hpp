#pragma once
#include <array>
#include <cassert>
#include <cstddef>
#include <float.h>
#include <math.h>

namespace fast_solver::course {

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
    double fz0, lcx, pcx1, pdx1, pdx2, pex1, pex2, pex3, pex4, pkx1, pkx2, pkx3;
    double rbx1, rbx2, rcx1, rex1, rex2, rhx1;
    double lcy, pcy1, pdy1, pdy2, pey1, pey2, pky1, pky2;
    double rby1, rby2, rby3, rcy1, rey1, rey2, rhy1, rhy2, nominal_mu;
} Pacejka52Parameters;

typedef struct {
    const Pacejka52Parameters *parameters;
    double dx, dy, kx, ky, cx, cy, bx, by, ex_positive, ex_negative, ey, exa, eyk, shyk, camber;
} Pacejka52Contact;

static void pacejka52_prepare_scaled(Pacejka52Contact *c,const Pacejka52Parameters *p,double fz,
    double mu,double camber,int rolling) {
    c->parameters=p;
    if (fz<=1.) return;
    double dfz=(fz-p->fz0)/p->fz0;
    c->kx=fz*(p->pkx1+p->pkx2*dfz)*exp(p->pkx3*dfz);
    c->ky=fabs(p->pky1)*p->fz0*sin(2.*atan(fz/fmax(p->pky2*p->fz0,1.)));
    double mu_scale=mu/p->nominal_mu;
    c->dx=fmax(0.05,(p->pdx1+p->pdx2*dfz)*mu_scale)*fz;
    c->dy=fmax(0.05,(fabs(p->pdy1)-p->pdy2*dfz)*mu_scale)*fz;
    if (!rolling) return;
    c->cx=p->pcx1*p->lcx;
    c->cy=p->pcy1*p->lcy;
    c->bx=c->kx/fmax(c->cx*c->dx,1e-6);
    c->by=c->ky/fmax(c->cy*c->dy,1e-6);
    double ex=p->pex1+p->pex2*dfz+p->pex3*dfz*dfz;
    c->ex_positive=fmin(0.99,ex*(1.-p->pex4));
    c->ex_negative=fmin(0.99,ex*(1.+p->pex4));
    c->ey=fmin(0.99,p->pey1+p->pey2*dfz);
    c->exa=fmin(0.99,p->rex1+p->rex2*dfz);
    c->eyk=fmin(0.99,p->rey1+p->rey2*dfz);
    c->shyk=p->rhy1+p->rhy2*dfz;
    c->camber=camber!=0. ? camber/fmax(c->ky,1e-6) : 0.;
}

static double pacejka52_angle(double scaled_slip,double shape,double curvature) {
    return shape*atan(scaled_slip-curvature*(scaled_slip-atan(scaled_slip)));
}

static double pacejka52_weight(double b,double c,double e,double shift,double slip) {
    double at_zero=cos(pacejka52_angle(b*shift,c,e));
    double weight=cos(pacejka52_angle(b*(slip+shift),c,e))/fmax(at_zero,1e-6);
    return fmax(0.,fmin(1.,weight));
}

static void pacejka52_force_with_sign(const Pacejka52Contact *c,double kappa,double alpha,int positive,double out[2]) {
    const Pacejka52Parameters *p=c->parameters;
    double tan_alpha=tan(fmax(-1.4,fmin(1.4,alpha)));
    double ex=positive ? c->ex_positive : c->ex_negative;
    double fx=c->dx*sin(pacejka52_angle(c->bx*kappa,c->cx,ex));
    double fy=-c->dy*sin(pacejka52_angle(c->by*(tan_alpha-c->camber),c->cy,c->ey));
    double bxa=p->rbx1*cos(atan(p->rbx2*kappa));
    double byk=p->rby1*cos(atan(p->rby2*(tan_alpha-p->rby3)));
    out[0]=fx*pacejka52_weight(bxa,p->rcx1,c->exa,p->rhx1,tan_alpha);
    out[1]=fy*pacejka52_weight(byk,p->rcy1,c->eyk,c->shyk,kappa);
}

typedef struct {
    Pacejka52Parameters tire;
    double positions[4][2];
    double mass,wheelbase,front_share,cg_height,front_track,rear_track,front_roll_share;
    double radius,inertia,yaw_inertia,grade_sin,grade_cos,gravity,dt;
} CourseM2;

typedef struct {
    double u,v,yaw,omega[4],ax,ay;
} CourseM2State;

typedef struct {
    double x[4],y[4],load[4],slip[4];
} CourseM2Forces;

static void course_m2_forces(const CourseM2 *p,const CourseM2State *state,double steer,const double mu[4],
    double grade_sin,double grade_cos,CourseM2Forces *force) {
    double total=p->mass*p->gravity*grade_cos;
    double front=fmax(0.,fmin(total,total*p->front_share+p->mass*p->cg_height*(p->gravity*grade_sin-state->ax)/p->wheelbase));
    double rear=total-front;
    double front_transfer=p->mass*p->cg_height*state->ay*p->front_roll_share/p->front_track;
    double rear_transfer=p->mass*p->cg_height*state->ay*(1.-p->front_roll_share)/p->rear_track;
    force->load[0]=fmax(50.,.5*front-front_transfer);force->load[1]=fmax(50.,.5*front+front_transfer);
    force->load[2]=fmax(50.,.5*rear-rear_transfer);force->load[3]=fmax(50.,.5*rear+rear_transfer);
    double front_cos=cos(steer),front_sin=sin(steer);
    for (int i=0;i<4;++i) {
        double cd=i<2 ? front_cos : 1., sd=i<2 ? front_sin : 0.;
        double vx=state->u-state->yaw*p->positions[i][1],vy=state->v+state->yaw*p->positions[i][0];
        double along=vx*cd+vy*sd,across=-vx*sd+vy*cd,denominator=fmax(fabs(along),1.);
        double slip=fmax(-1.,fmin(1.,(p->radius*state->omega[i]-along)/denominator));
        double alpha=atan2(across,denominator),resolved[2];
        Pacejka52Contact c={0};
        pacejka52_prepare_scaled(&c,&p->tire,force->load[i],mu[i],0.,1);
        pacejka52_force_with_sign(&c,slip,alpha,!signbit(slip),resolved);
        force->slip[i]=slip;force->x[i]=resolved[0];force->y[i]=resolved[1];
    }
}

static void course_m2_force_sum(const CourseM2 *p,const CourseM2Forces *force,double steer,double sum[3]) {
    sum[0]=sum[1]=sum[2]=0.;
    double front_cos=cos(steer),front_sin=sin(steer);
    for (int i=0;i<4;++i) {
        double cd=i<2 ? front_cos : 1.,sd=i<2 ? front_sin : 0.;
        double x=force->x[i]*cd-force->y[i]*sd,y=force->x[i]*sd+force->y[i]*cd;
        sum[0]+=x;sum[1]+=y;
        sum[2]+=p->positions[i][0]*y-p->positions[i][1]*x;
    }
}

static CourseM2State balance(const CourseM2& plant,double speed,double radius,double mu,double& steer) {
    const CourseM2* p=&plant;
    steer=-p->wheelbase/radius;
double yaw=-speed/radius,friction[4]={mu,mu,mu,mu};
    CourseM2State state={.u=speed,.yaw=yaw,.ay=speed*yaw};
    for (int i=0;i<4;++i) state.omega[i]=speed/p->radius;
    for (int step=0;step<400;++step) {
        CourseM2Forces force;
        double sum[3];
        course_m2_forces(p,&state,steer,friction,0.,1.,&force);
        course_m2_force_sum(p,&force,steer,sum);
        double drive=fmax(0.,fmin(1800.,220.*(speed-state.u)-.5*sum[0]*p->radius));
        steer=fmax(-.45,fmin(-.005,steer+.04*(yaw-state.yaw)*p->dt));
        state.u+=(sum[0]/p->mass+state.yaw*state.v+2.*(speed-state.u))*p->dt;
        state.v+=(sum[1]/p->mass-state.yaw*state.u)*p->dt;
        state.yaw+=sum[2]/p->yaw_inertia*p->dt;
        for (int i=0;i<4;++i)
            state.omega[i]=fmax(0.,state.omega[i]+((i>=2 ? .5*drive : 0.)-p->radius*force.x[i])/p->inertia*p->dt);
        state.ax=sum[0]/p->mass;state.ay=sum[1]/p->mass;
    }
    return state;
}

static std::array<double,2> advance(const CourseM2& plant,CourseM2State& state,double steer,const double friction[4],const double brake[4],CourseM2Forces& force,double& distance) {
    const CourseM2* p=&plant;
double substep=p->dt/4.,accel_x=0.,accel_y=0.;
    for (int step=0;step<4;++step) {
        if (step) course_m2_forces(p,&state,steer,friction,p->grade_sin,p->grade_cos,&force);
        double sum[3];
        course_m2_force_sum(p,&force,steer,sum);
        state.ax=sum[0]/p->mass+p->gravity*p->grade_sin;state.ay=sum[1]/p->mass;
        accel_x+=state.ax;accel_y+=state.ay;
        double u=fmax(0.,state.u+(state.ax+state.yaw*state.v)*substep);
        double v=state.v+(state.ay-state.yaw*state.u)*substep;
        double yaw=state.yaw+sum[2]/p->yaw_inertia*substep;
        for (int i=0;i<4;++i) {
            double torque=state.omega[i]>.05 ? brake[i] : fmin(brake[i],fmax(0.,-p->radius*force.x[i]));
            state.omega[i]=fmax(0.,state.omega[i]+(-torque-p->radius*force.x[i])/p->inertia*substep);
        }
        distance+=hypot_two(state.u,state.v)*substep;
        state.u=u;state.v=v;state.yaw=yaw;
    }
    return {.25*accel_x,.25*accel_y};
}

static_assert(sizeof(CourseM2)==57*sizeof(double));

}  // namespace fast_solver::course
