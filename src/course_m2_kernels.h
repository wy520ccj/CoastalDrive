/* 独立七自由度模型。保持课程实现的稳态预平衡、四个显式子步及低速制动分支。 */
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

static const char *course_m2_name="mechanical_kernels.course_m2";

static void course_m2_free(PyObject *capsule) {
    PyMem_Free(PyCapsule_GetPointer(capsule,course_m2_name));
}

static PyObject *course_m2_prepare(PyObject *self,PyObject *args) {
    PyObject *tire,*positions,*constants;
    double p[14];
    if (!PyArg_ParseTuple(args,"OOO",&tire,&positions,&constants) || !vector(constants,p,14)) return NULL;
    const Pacejka52Parameters *parameters=PyCapsule_GetPointer(tire,pacejka52_parameter_name);
    if (!parameters) return NULL;
    CourseM2 value={.tire=*parameters,.mass=p[0],.wheelbase=p[1],.front_share=p[2],.cg_height=p[3],
        .front_track=p[4],.rear_track=p[5],.front_roll_share=p[6],.radius=p[7],.inertia=p[8],.yaw_inertia=p[9],
        .grade_sin=p[10],.grade_cos=p[11],.gravity=p[12],.dt=p[13]};
    if (!matrix_values(positions,&value.positions[0][0],4,2)) return NULL;
    CourseM2 *copy=PyMem_Malloc(sizeof(*copy));
    if (!copy) return PyErr_NoMemory();
    *copy=value;
    PyObject *capsule=PyCapsule_New(copy,course_m2_name,course_m2_free);
    if (!capsule) PyMem_Free(copy);
    return capsule;
}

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

static PyObject *course_m2_vector(const double values[4]) {
    return Py_BuildValue("(dddd)",values[0],values[1],values[2],values[3]);
}

static PyObject *course_m2_balance(PyObject *self,PyObject *args) {
    PyObject *capsule;
    double speed,radius,mu;
    if (!PyArg_ParseTuple(args,"Oddd",&capsule,&speed,&radius,&mu)) return NULL;
    const CourseM2 *p=PyCapsule_GetPointer(capsule,course_m2_name);
    if (!p) return NULL;
    double yaw=-speed/radius,steer=-p->wheelbase/radius,friction[4]={mu,mu,mu,mu};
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
    return Py_BuildValue("(dddNddd)",state.u,state.v,state.yaw,course_m2_vector(state.omega),state.ax,state.ay,steer);
}

static PyObject *course_m2_sample(PyObject *self,PyObject *args) {
    PyObject *capsule,*wheels,*mu;
    CourseM2State state;
    double steer,friction[4];
    if (!PyArg_ParseTuple(args,"OdddOdddO",&capsule,&state.u,&state.v,&state.yaw,&wheels,&steer,&state.ax,&state.ay,&mu)
        || !vector(wheels,state.omega,4) || !vector(mu,friction,4)) return NULL;
    const CourseM2 *p=PyCapsule_GetPointer(capsule,course_m2_name);
    if (!p) return NULL;
    CourseM2Forces force;
    course_m2_forces(p,&state,steer,friction,p->grade_sin,p->grade_cos,&force);
    return Py_BuildValue("(NNNN)",course_m2_vector(force.x),course_m2_vector(force.y),
        course_m2_vector(force.load),course_m2_vector(force.slip));
}

static PyObject *course_m2_advance(PyObject *self,PyObject *args) {
    PyObject *capsule,*wheels,*mu,*torques,*fx,*fy;
    CourseM2State state;
    CourseM2Forces force;
    double steer,friction[4],brake[4],distance;
    if (!PyArg_ParseTuple(args,"OdddOdddOOOOd",&capsule,&state.u,&state.v,&state.yaw,&wheels,&steer,
        &state.ax,&state.ay,&mu,&torques,&fx,&fy,&distance) || !vector(wheels,state.omega,4) ||
        !vector(mu,friction,4) || !vector(torques,brake,4) || !vector(fx,force.x,4) || !vector(fy,force.y,4)) return NULL;
    const CourseM2 *p=PyCapsule_GetPointer(capsule,course_m2_name);
    if (!p) return NULL;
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
    return Py_BuildValue("(dddNddddd)",state.u,state.v,state.yaw,course_m2_vector(state.omega),
        state.ax,state.ay,distance,.25*accel_x,.25*accel_y);
}

