/* Pacejka 5.2 与柔性接触。参数来自 tire_pacejka52.py，载荷项在单轮求根前计算。 */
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

static const char *pacejka52_parameter_name="mechanical_kernels.pacejka52";

static void pacejka52_parameters_free(PyObject *capsule) {
    PyMem_Free(PyCapsule_GetPointer(capsule,pacejka52_parameter_name));
}

static PyObject *pacejka52_parameters(PyObject *self,PyObject *args) {
    PyObject *table;
    Pacejka52Parameters p;
    if (!PyArg_ParseTuple(args,"O!d",&PyDict_Type,&table,&p.nominal_mu)) return NULL;
    if (!isfinite(p.nominal_mu) || p.nominal_mu<=0.) {
        PyErr_SetString(PyExc_ValueError,"Pacejka 5.2 标称附着须为有限正值");
        return NULL;
    }
#define TAKE(field,key) \
    { \
        PyObject *value=PyDict_GetItemString(table,key); \
        if (!value) {PyErr_SetString(PyExc_KeyError,key);return NULL;} \
        p.field=PyFloat_AsDouble(value); \
        if (PyErr_Occurred()) return NULL; \
    }
    TAKE(fz0,"FZ0"); TAKE(lcx,"LCX"); TAKE(pcx1,"PCX1"); TAKE(pdx1,"PDX1"); TAKE(pdx2,"PDX2");
    TAKE(pex1,"PEX1"); TAKE(pex2,"PEX2"); TAKE(pex3,"PEX3"); TAKE(pex4,"PEX4");
    TAKE(pkx1,"PKX1"); TAKE(pkx2,"PKX2"); TAKE(pkx3,"PKX3");
    TAKE(rbx1,"RBX1"); TAKE(rbx2,"RBX2"); TAKE(rcx1,"RCX1"); TAKE(rex1,"REX1"); TAKE(rex2,"REX2"); TAKE(rhx1,"RHX1");
    TAKE(lcy,"LCY"); TAKE(pcy1,"PCY1"); TAKE(pdy1,"PDY1"); TAKE(pdy2,"PDY2"); TAKE(pey1,"PEY1"); TAKE(pey2,"PEY2");
    TAKE(pky1,"PKY1"); TAKE(pky2,"PKY2");
    TAKE(rby1,"RBY1"); TAKE(rby2,"RBY2"); TAKE(rby3,"RBY3"); TAKE(rcy1,"RCY1");
    TAKE(rey1,"REY1"); TAKE(rey2,"REY2"); TAKE(rhy1,"RHY1"); TAKE(rhy2,"RHY2");
#undef TAKE
    Pacejka52Parameters *copy=PyMem_Malloc(sizeof(*copy));
    if (!copy) return PyErr_NoMemory();
    *copy=p;
    PyObject *capsule=PyCapsule_New(copy,pacejka52_parameter_name,pacejka52_parameters_free);
    if (!capsule) PyMem_Free(copy);
    return capsule;
}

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

static void pacejka52_prepare(Pacejka52Contact *c,const Pacejka52Parameters *p,double fz,
    double mu,double camber,int rolling) {
    if (mu<=0.) {
        pacejka52_prepare_scaled(c,p,fz,mu,0.,0);
        c->dx=c->dy=0.;
        return;
    }
    pacejka52_prepare_scaled(c,p,fz,mu,camber,rolling);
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

static void pacejka52_force(const Pacejka52Contact *c,double kappa,double alpha,double out[2]) {
    pacejka52_force_with_sign(c,kappa,alpha,kappa>=0.,out);
}

static int pacejka52_residual(const Pacejka52Contact *c,const double force[2],double vx,double slip[2],
    const double gradients[2][3],int jacobian,const double previous[2],const double hardware[5],
    double dt,int rolling,double lateral_bias,double out[4]) {
    if (!(c->dx>0.) || !(c->dy>0.)) {
        out[0]=jacobian ? 1. : force[0];
        out[1]=jacobian ? -0. : force[1];
        if (jacobian) {out[2]=-0.;out[3]=1.;}
        return 1;
    }

    slip[1]-=lateral_bias;
    double stiffness=hardware[1],impedance=stiffness*dt+hardware[2];
    double target[2],derivative[4];
    if (rolling) {
        double denominator=fmax(fabs(vx),hardware[0]);
        double patch_x=slip[0]-(force[0]-stiffness*previous[0])/impedance;
        double patch_y=slip[1]-(force[1]-stiffness*previous[1])/impedance;
        double kappa=patch_x/denominator,alpha=atan2(-patch_y,denominator);
        if (jacobian) {
            double plus_k[2],minus_k[2],plus_a[2],minus_a[2];
            const double step=1e-6;
            pacejka52_force(c,kappa+step,alpha,plus_k);
            pacejka52_force(c,kappa-step,alpha,minus_k);
            pacejka52_force(c,kappa,alpha+step,plus_a);
            pacejka52_force(c,kappa,alpha-step,minus_a);
            double inv_den=1./denominator,inv_den2=inv_den*inv_den;
            double rad2=denominator*denominator+patch_y*patch_y;
            for (int i=0;i<2;++i) {
                double dden=fabs(vx)>hardware[0] ? copysign(1.,vx)*gradients[i][2] : 0.;
                double dpx=gradients[i][0]-(i==0 ? 1./impedance : 0.);
                double dpy=gradients[i][1]-(i==1 ? 1./impedance : 0.);
                double dk=(dpx*denominator-patch_x*dden)*inv_den2;
                double da=(-dpy*denominator+patch_y*dden)/rad2;
                for (int j=0;j<2;++j)
                    derivative[2*j+i]=(plus_k[j]-minus_k[j])/(2.*step)*dk+(plus_a[j]-minus_a[j])/(2.*step)*da;
            }
        } else {
            pacejka52_force(c,kappa,alpha,target);
        }
    } else {
        double tx=stiffness*previous[0]+impedance*slip[0],ty=stiffness*previous[1]+impedance*slip[1];
        double ux=tx/c->dx,uy=ty/c->dy,norm=hypot_two(ux,uy);
        if (jacobian) {
            for (int i=0;i<2;++i) {
                derivative[i]=impedance*gradients[i][0];
                derivative[2+i]=impedance*gradients[i][1];
            }
            if (norm>1.) {
                double inv=1./norm,inv3=inv*inv*inv;
                double p00=(uy*uy)*inv3,p01=-(tx*uy/c->dy)*inv3;
                double p10=-(ty*ux/c->dx)*inv3,p11=(ux*ux)*inv3;
                for (int i=0;i<2;++i) {
                    double dx=derivative[i],dy=derivative[i+2];
                    derivative[i]=p00*dx+p01*dy;
                    derivative[i+2]=p10*dx+p11*dy;
                }
            }
        } else {
            target[0]=norm<=1. ? tx : tx/norm;
            target[1]=norm<=1. ? ty : ty/norm;
        }
    }
    if (jacobian) {
        out[0]=1.-derivative[0];out[1]=-derivative[1];
        out[2]=-derivative[2];out[3]=1.-derivative[3];
    } else {
        out[0]=force[0]-target[0];out[1]=force[1]-target[1];
    }
    return 1;
}

