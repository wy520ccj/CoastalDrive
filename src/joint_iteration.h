#include "joint_contact_api.h"
#include "joint_iteration_helpers.h"

typedef struct {
    double key[6],gradients[24],alignment[4],touching[4];
} JointGeometryRecord;
typedef struct {
    int busy,sweep,game,shared_branch,shared_port,warm_branches[4],warm_modes[27][4],cache_count;
    WheelMap *map;SuspensionCoefficients *suspension;JointContactApi *api;void *contacts;
    double state[9],initial_velocity[3],velocity[3],port_values[4],forces[4][3];
    double previous[8],moment_x[12],moment_y[12],rolling[4],supported[4],loads[4],lateral_bias[4];
    double hardware[20],law[28],parameters[12],normal[4],gradients[24],touching[4],alignment[4];
    double responses[36],mobility[16],road[4],active[3],bias_ports[2];
    double camber_law[8],camber[4];
    const Pacejka52Parameters *pacejka52;
    double p52_mu[4];
    Pacejka52Contact p52_contacts[4];
    double maximum,brake_error,normal_error,geometry_error;
    JointGeometryRecord geometry_cache[512];
} JointWork;

static void joint_workspace_free(PyObject *capsule) {
    PyMem_Free(PyCapsule_GetPointer(capsule,"CoastalDrive.joint_workspace.v1"));
}
static PyObject *joint_workspace(PyObject *self,PyObject *args) {
    JointWork *work=PyMem_Calloc(1,sizeof(*work));if(!work)return PyErr_NoMemory();
    PyObject *capsule=PyCapsule_New(work,"CoastalDrive.joint_workspace.v1",joint_workspace_free);
    if(!capsule)PyMem_Free(work);return capsule;
}
static void joint_cross(const double *a,const double *b,double *c) {
    c[0]=a[1]*b[2]-a[2]*b[1];c[1]=a[2]*b[0]-a[0]*b[2];c[2]=a[0]*b[1]-a[1]*b[0];
}
static int joint_geometry(JointWork *w,const double *velocity,const double *angular,
                          double *gradients,double *alignment,double *touching) {
    double key[6];memcpy(key,velocity,3*sizeof(double));memcpy(key+3,angular,3*sizeof(double));
    for(int i=0;i<w->cache_count;++i)if(memcmp(key,w->geometry_cache[i].key,sizeof(key))==0) {
        JointGeometryRecord *r=&w->geometry_cache[i];memcpy(gradients,r->gradients,24*sizeof(double));
        memcpy(alignment,r->alignment,4*sizeof(double));memcpy(touching,r->touching,4*sizeof(double));return 1;
    }
    if(!w->api->evaluate(w->contacts,velocity,angular,w->map->shared->dt,gradients,alignment,touching))return 0;
    if(w->cache_count<512) {
        JointGeometryRecord *r=&w->geometry_cache[w->cache_count++];memcpy(r->key,key,sizeof(key));
        memcpy(r->gradients,gradients,24*sizeof(double));memcpy(r->alignment,alignment,4*sizeof(double));memcpy(r->touching,touching,4*sizeof(double));
    }
    return 1;
}
static void joint_projection(JointWork *w) {
    const MassCoefficients *data=&w->map->shared->mass;double bare[24],mass=w->map->load.mass;
    for(int i=0;i<4;++i) {
        double source[9]={0.},terms[6];
        for(int a=0;a<3;++a){source[a]=w->gradients[6*i+a+3];bare[6*i+a]=w->gradients[6*i+a]/mass;}
        mass_response_values(data,source,w->responses+9*i);
        for(int a=0;a<3;++a){for(int b=0;b<3;++b)terms[b]=data->inverse[a*3+b]*w->gradients[6*i+b+3];bare[6*i+a+3]=compensated(terms,3);}
    }
    for(int i=0;i<4;++i)for(int j=0;j<4;++j){double terms[6];for(int a=0;a<6;++a)terms[a]=w->gradients[6*i+a]*bare[6*j+a];w->mobility[4*i+j]=compensated(terms,6);}
}
static int joint_normal(JointWork *w,const double *velocity,const double *angular,int precondition,double result[4]) {
    SuspensionCoefficients *data=w->suspension;double speed[4],terms[6],zero[16]={0.},end[4],raw[4],damping[4];
    const double *mobility=precondition?w->mobility:zero;
    for(int i=0;i<4;++i) {
        for(int a=0;a<6;++a)terms[a]=w->gradients[6*i+a]*(a<3?velocity[a]:angular[a-3]);double free=compensated(terms,6);
        for(int j=0;j<4;++j)terms[j]=mobility[4*i+j]*w->normal[j];speed[i]=free-data->dt*compensated(terms,4);
    }
    return suspension_contact_values(data->compression,speed,mobility,w->touching,data->stiffness,data->cd,data->ed,data->stops,
        data->travel,data->dt,data->geometry,end,result,raw,damping);
}
static void joint_load_parameters(JointWork *w) {
    for(int i=0;i<4;++i){const double *p=w->law+7*i;double load=w->loads[i],ratio=load/p[1];
        w->parameters[3*i]=load==0.?0.:p[0]*load*pow(ratio,p[2]-1);
        w->parameters[3*i+1]=p[3]*pow(ratio,p[4]);w->parameters[3*i+2]=p[5]*pow(ratio,p[6]);
        w->camber[i]=w->camber_law[2*i]!=0.&&load>0.
            ? w->camber_law[2*i]*pow(ratio,w->camber_law[2*i+1]) : 0.;
        if (w->pacejka52) {
            Pacejka52Contact *contact=w->p52_contacts+i;
            memset(contact,0,sizeof(*contact));
            pacejka52_prepare(contact,w->pacejka52,load,w->p52_mu[i],w->camber[i],w->rolling[i]!=0.);
            w->parameters[3*i]=0.5*(contact->dx+contact->dy);
            w->parameters[3*i+1]=fmax(0.,contact->kx);
            w->parameters[3*i+2]=fmax(0.,contact->ky);
        }
    }
}
static void joint_normal_loads(JointWork *w) {
    for(int i=0;i<4;++i)w->loads[i]=w->supported[i]!=0.&&w->touching[i]!=0.&&w->normal[i]>0.?w->normal[i]/w->alignment[i]:0.;
    joint_load_parameters(w);
}
static void joint_load(JointWork *w,int exclude,double angular[9],double normal[9],double velocity[3]) {
    LoadCoefficients *data=&w->map->load;double terms[4];
    for(int a=0;a<9;++a){int count=0;for(int i=0;i<4;++i)if(i!=exclude)terms[count++]=w->forces[i][0]*data->responses[27*i+a]
        +w->forces[i][1]*data->responses[27*i+9+a]-w->forces[i][2]*data->responses[27*i+18+a];angular[a]=data->dt*compensated(terms,count);}
    for(int a=0;a<3;++a){int count=0;for(int i=0;i<4;++i)if(i!=exclude)terms[count++]=w->forces[i][0]*data->tangents[3*i+a]+w->forces[i][1]*data->axles[3*i+a];
        velocity[a]=w->initial_velocity[a]+data->dt/data->mass*compensated(terms,count);}
    for(int a=0;a<9;++a){for(int i=0;i<4;++i)terms[i]=w->normal[i]*w->responses[9*i+a];normal[a]=data->dt*compensated(terms,4);}
    for(int a=0;a<3;++a){for(int i=0;i<4;++i)terms[i]=w->normal[i]*w->gradients[6*i+a];velocity[a]=velocity[a]+data->dt/data->mass*compensated(terms,4);}
}
static int joint_shared(JointWork *w,const double guess[9]) {
    double state[11],angular[9],normal[9];memcpy(state,guess,9*sizeof(double));joint_load(w,-1,angular,normal,w->velocity);
    return joint_shared_values(w->map->shared,state,angular,normal,w->loads,w->supported,w->shared_branch,w->bias_ports,
        w->state,w->road,w->active,w->port_values,&w->shared_branch,&w->shared_port);
}
typedef struct {
    JointWheelForce *wheel;
    double camber;
} JointCamberWheel;

static int joint_camber_wheel_values(void *context,double fx,double fy,int jacobian,double *result) {
    JointCamberWheel *camber_wheel=context;
    JointWheelForce *data=camber_wheel->wheel;
    double state[9],velocity[3],brake,force[2]={fx,fy},speed[2],slip[2],gradients[2][3];
    int branch,mode;
    if (!joint_wheel_force_state(data,fx,fy,state,velocity,&brake,&branch,&mode)) return 0;
    if (jacobian) {
        if (!wheel_derivative_values(data->map,data->wheel,branch,mode,state,velocity,data->moment_x,data->moment_y,
            data->radius,data->tangent,data->axle,speed,slip,gradients)) return 0;
    } else {
        wheel_velocity_values(state,velocity,data->wheel+5,data->tangent,data->axle,
            data->moment_x,data->moment_y,data->radius,speed,slip);
    }
    return wheel_constitutive_values(force,speed,slip,gradients,jacobian,data->previous,data->parameters,
        data->hardware,data->map->shared->dt,1,data->lateral_bias,data->hypot,camber_wheel->camber,result);
}

static int joint_wheel(JointWork *w,int i,const double gyro[3]) {
    JointWheelForce c={0};c.map=w->map;c.wheel=i;c.rolling=w->rolling[i]!=0.;c.hypot=Py_None;c.game=w->game;
    c.warm_branches=w->warm_branches;c.warm_modes=w->warm_modes;
    double angular[9],normal[9],force[2]={w->forces[i][0],w->forces[i][1]},brake;
    joint_load(w,i,angular,normal,c.velocity);SharedMap *data=w->map->shared;
    known_values(&data->mass,data->base,gyro,angular,normal,data->dt,data->rolling?w->road:NULL,c.base);
    memcpy(c.active,w->active,sizeof(c.active));memcpy(c.tangent,w->map->load.tangents+3*i,sizeof(c.tangent));
    memcpy(c.axle,w->map->load.axles+3*i,sizeof(c.axle));memcpy(c.moment_x,w->moment_x+3*i,sizeof(c.moment_x));
    memcpy(c.moment_y,w->moment_y+3*i,sizeof(c.moment_y));memcpy(c.previous,w->previous+2*i,sizeof(c.previous));
    memcpy(c.parameters,w->parameters+3*i,sizeof(c.parameters));memcpy(c.hardware,w->hardware+5*i,sizeof(c.hardware));c.radius=data->radii[i];
    c.lateral_bias=w->lateral_bias[i];
    int predict=w->sweep==0&&c.rolling&&w->loads[i]>0.;
    if (w->pacejka52) {
        c.pacejka52=w->p52_contacts+i;
        c.camber=w->camber[i];
        c.parameters[0]=1.05*fmax(c.pacejka52->dx,c.pacejka52->dy);
        if (!joint_wheel_force_result(&c,.0001,force,predict,&brake)) return 0;
    } else if (c.rolling && w->camber[i]!=0.) {
        JointCamberWheel context={&c,w->camber[i]};
        double error,state[9],end_velocity[3];
        int branch,mode;
        if (!rolling_root_values(joint_camber_wheel_values,&context,c.parameters[0],w->game?.1:.0001,
                                 force,c.hypot,&error,w->game)
            || !joint_wheel_force_state(&c,force[0],force[1],state,end_velocity,&brake,&branch,&mode)) return 0;
    } else if(!joint_wheel_force_result(&c,w->game?.1:.0001,force,predict,&brake))return 0;
    w->forces[i][0]=force[0];w->forces[i][1]=force[1];w->forces[i][2]=brake;return 1;
}
static int joint_contact_errors(JointWork *w,double *errors) {
    SharedMap *data=w->map->shared;w->maximum=0.;w->brake_error=0.;
    double corrected_brakes[4][3];
    if (w->pacejka52) {
        memcpy(corrected_brakes,w->forces,sizeof(corrected_brakes));
        if (!joint_brake_values(w->map,w->state,corrected_brakes,w->shared_branch,w->shared_port)) return 0;
    }
    for(int i=0;i<4;++i){const double *p=w->parameters+3*i,*h=w->hardware+5*i;double speed[2],slip[2],target[2],deformation[2],rate[2],patch[2],kappa,alpha,terms[9];const char *mode;
        wheel_velocity_values(w->state,w->velocity,i+5,w->map->load.tangents+3*i,w->map->load.axles+3*i,w->moment_x+3*i,w->moment_y+3*i,data->radii[i],speed,slip);
        if (w->pacejka52) {
            double residual[4];
            pacejka52_residual(w->p52_contacts+i,w->forces[i],speed[0],slip,NULL,0,w->previous+2*i,
                h,data->dt,w->rolling[i]!=0.,w->lateral_bias[i],residual);
            double error=hypot_two(residual[0],residual[1]);
            if(errors){errors[2*i]=residual[0];errors[2*i+1]=residual[1];}
            if(error>w->maximum)w->maximum=error;
            double brake_error=fabs(w->forces[i][2]-corrected_brakes[i][2]);
            if(brake_error>w->brake_error)w->brake_error=brake_error;
            continue;
        }
        speed[1]+=w->lateral_bias[i];slip[1]-=w->lateral_bias[i];
        double denominator=fabs(speed[0])>h[0]?fabs(speed[0]):h[0];
        if(!tire_contact_camber_values(w->forces[i],w->previous+2*i,slip,denominator,w->rolling[i]!=0.,p[0],p[1],p[2],data->dt,h[1],h[2],h[3],h[4],Py_None,target,deformation,rate,patch,&kappa,&alpha,&mode,w->camber[i]))return 0;
        double ex=w->forces[i][0]-target[0],ey=w->forces[i][1]-target[1],error=hypot_two(ex,ey);
        if(w->game&&!isfinite(error))return 0;
        if(errors){errors[2*i]=ex;errors[2*i+1]=ey;}if(error>w->maximum)w->maximum=error;
        for(int a=0;a<9;++a)terms[a]=w->map->brake_gradients[i][a]*w->state[a];double brake_speed=compensated(terms,9);
        for(int a=0;a<9;++a)terms[a]=w->map->brake_gradients[i][a]*w->map->load.responses[27*i+18+a];double response=compensated(terms,9);
        double brake=w->forces[i][2],demand=brake+brake_speed/(data->dt*response),capacity=w->map->brakes[i];
        if(w->game&&!isfinite(demand))return 0;
        demand=demand<capacity?demand:capacity;demand=demand>-capacity?demand:-capacity;error=fabs(brake-demand);if(error>w->brake_error)w->brake_error=error;
    }
    return 1;
}
static int joint_contact_residual(JointWork *w,const double values[8],const double brakes[4],const double guess[9],double errors[8]) {
    for(int i=0;i<4;++i){w->forces[i][0]=values[2*i];w->forces[i][1]=values[2*i+1];w->forces[i][2]=brakes[i];}
    if(!joint_shared(w,guess)||!joint_brake_values(w->map,w->state,w->forces,w->shared_branch,w->shared_port)||!joint_shared(w,w->state))return 0;
    return joint_contact_errors(w,errors);
}
static int joint_correct_contacts(JointWork *w) {
    double original_maximum=w->maximum,original_brake_error=w->brake_error;
    double original[12],values[8],brakes[4],guess[9],saved_velocity[3],errors[8],columns[8][8],rows[8][9],largest=0.;
    memcpy(original,w->forces,sizeof(original));memcpy(guess,w->state,sizeof(guess));memcpy(saved_velocity,w->velocity,sizeof(saved_velocity));
    for(int i=0;i<4;++i){values[2*i]=w->forces[i][0];values[2*i+1]=w->forces[i][1];brakes[i]=w->forces[i][2];}
    if(!joint_contact_residual(w,values,brakes,guess,errors))return 0;
    for(int j=0;j<8;++j){double plus[8],minus[8],high[8],low[8];memcpy(plus,values,sizeof(values));memcpy(minus,values,sizeof(values));plus[j]+=.01;minus[j]-=.01;
        if(!joint_contact_residual(w,plus,brakes,guess,high)||!joint_contact_residual(w,minus,brakes,guess,low))return 0;
        for(int i=0;i<8;++i)columns[j][i]=(high[i]-low[i])/.02;}
    for(int i=0;i<8;++i){for(int j=0;j<8;++j){rows[i][j]=columns[j][i];if(fabs(rows[i][j])>largest)largest=fabs(rows[i][j]);}rows[i][8]=-errors[i];}
    int row=0,pivots[8];double rounding=32*(nextafter(largest,INFINITY)-largest);
    for(int col=0;col<8;++col){int pivot=row;for(int i=row+1;i<8;++i)if(fabs(rows[i][col])>fabs(rows[pivot][col]))pivot=i;
        if(fabs(rows[pivot][col])<=rounding)continue;
        for(int j=0;j<9;++j){double swap=rows[row][j];rows[row][j]=rows[pivot][j];rows[pivot][j]=swap;}
        double scale=rows[row][col];for(int j=0;j<9;++j)rows[row][j]/=scale;
        for(int i=0;i<8;++i)if(i!=row){double factor=rows[i][col];for(int j=0;j<9;++j)rows[i][j]-=factor*rows[row][j];}
        pivots[row]=col;if(++row==8)break;}
    double delta[8]={0.},before=0.;for(int i=0;i<row;++i)delta[pivots[i]]=rows[i][8];
    for(int i=0;i<4;++i){double e=hypot_two(errors[2*i],errors[2*i+1]);if(e>before)before=e;}
    int accepted=0;
    for(int attempt=0;attempt<8;++attempt){double candidate[8],after[8];for(int i=0;i<8;++i)candidate[i]=values[i]+ldexp(1.,-attempt)*delta[i];
        if(!joint_contact_residual(w,candidate,brakes,guess,after))return 0;
        double maximum=0.;for(int i=0;i<4;++i){double e=hypot_two(after[2*i],after[2*i+1]);if(e>maximum)maximum=e;}
        if(maximum<before){accepted=1;break;}}
    if(!accepted)memcpy(w->forces,original,sizeof(original));
    memcpy(w->state,guess,sizeof(guess));memcpy(w->velocity,saved_velocity,sizeof(saved_velocity));
    w->maximum=original_maximum;w->brake_error=original_brake_error;return accepted||!w->game;
}
static int joint_suspension_residual(JointWork *w,const double values[6],const double guess[9],double errors[6]) {
    double state[9];memcpy(state,guess,9*sizeof(double));memcpy(state,values+3,3*sizeof(double));
    if(!joint_geometry(w,values,values+3,w->gradients,w->alignment,w->touching))return 0;
    joint_projection(w);if(!joint_normal(w,values,values+3,0,w->normal)||!joint_shared(w,state))return 0;
    for(int a=0;a<6;++a)errors[a]=values[a]-(a<3?w->velocity[a]:w->state[a-3]);return 1;
}
static int joint_correct_suspension(JointWork *w) {
    double saved_gradients[24],saved_alignment[4],saved_touching[4],saved_normal[4],guess[9],saved_velocity[3],values[6],errors[6],columns[6][6];
    memcpy(saved_gradients,w->gradients,sizeof(saved_gradients));memcpy(saved_alignment,w->alignment,sizeof(saved_alignment));
    memcpy(saved_touching,w->touching,sizeof(saved_touching));memcpy(saved_normal,w->normal,sizeof(saved_normal));
    memcpy(guess,w->state,sizeof(guess));memcpy(saved_velocity,w->velocity,sizeof(saved_velocity));memcpy(values,w->velocity,3*sizeof(double));memcpy(values+3,w->state,3*sizeof(double));
    if(!joint_suspension_residual(w,values,guess,errors))return 0;
    for(int j=0;j<6;++j){double plus[6],minus[6],high[6],low[6];memcpy(plus,values,sizeof(values));memcpy(minus,values,sizeof(values));plus[j]+=.0001;minus[j]-=.0001;
        if(!joint_suspension_residual(w,plus,guess,high)||!joint_suspension_residual(w,minus,guess,low))return 0;
        for(int i=0;i<6;++i)columns[j][i]=(high[i]-low[i])/.0002;}
    double matrix[36],rhs[6],lu[36],delta[6],residual[6],correction[6],terms[7],partials[7],before=0.;Py_ssize_t order[6];
    for(int i=0;i<6;++i){rhs[i]=-errors[i];if(fabs(errors[i])>before)before=fabs(errors[i]);for(int j=0;j<6;++j)matrix[6*i+j]=columns[j][i];}
    if(!lu_values(matrix,rhs,6,lu,order,delta,residual,correction,terms,partials))return 0;
    int accepted=0;
    for(int attempt=0;attempt<8;++attempt){double candidate[6],after[6],maximum=0.;for(int i=0;i<6;++i)candidate[i]=values[i]+ldexp(1.,-attempt)*delta[i];
        if(!joint_suspension_residual(w,candidate,guess,after))return 0;for(int i=0;i<6;++i)if(fabs(after[i])>maximum)maximum=fabs(after[i]);
        if(maximum<before){joint_normal_loads(w);accepted=1;break;}}
    if(!accepted){memcpy(w->gradients,saved_gradients,sizeof(saved_gradients));memcpy(w->alignment,saved_alignment,sizeof(saved_alignment));
        memcpy(w->touching,saved_touching,sizeof(saved_touching));memcpy(w->normal,saved_normal,sizeof(saved_normal));joint_projection(w);}
    memcpy(w->state,guess,sizeof(guess));memcpy(w->velocity,saved_velocity,sizeof(saved_velocity));return accepted||!w->game;
}

static int joint_sweep(JointWork *w) {
    if(!joint_shared(w,w->state)||!joint_geometry(w,w->velocity,w->state,w->gradients,w->alignment,w->touching))return 0;
    joint_projection(w);if(!joint_normal(w,w->velocity,w->state,1,w->normal))return 0;
    joint_normal_loads(w);if(!joint_shared(w,w->state))return 0;
    double spin[3],gyro[3];rotor_spin_values(&w->map->shared->spin,w->state,spin);joint_cross(spin,w->state,gyro);
    for(int j=0;j<4;++j){int i=w->sweep%2?3-j:j;if(!joint_wheel(w,i,gyro))return 0;}
    if(!joint_shared(w,w->state)||!joint_brake_values(w->map,w->state,w->forces,w->shared_branch,w->shared_port)||!joint_shared(w,w->state))return 0;
    if(!joint_normal(w,w->velocity,w->state,0,w->normal))return 0;joint_normal_loads(w);
    int clamped=0;
    if(w->game)for(int i=0;i<4;++i) {
        double fx=w->forces[i][0],fy=w->forces[i][1];
        clamp_tire_force(w->forces[i],w->parameters[3*i]);
        clamped|=fx!=w->forces[i][0]||fy!=w->forces[i][1];
    }
    if(!joint_shared(w,w->state))return 0;
    if(clamped&&(!joint_brake_values(w->map,w->state,w->forces,w->shared_branch,w->shared_port)||!joint_shared(w,w->state)))return 0;
    if(!joint_contact_errors(w,NULL))return 0;
    double target_forces[4],target_gradients[24],target_alignment[4],target_touching[4],terms[4];
    if(!joint_normal(w,w->velocity,w->state,0,target_forces)||!joint_geometry(w,w->velocity,w->state,target_gradients,target_alignment,target_touching))return 0;
    w->normal_error=0.;w->geometry_error=0.;
    for(int i=0;i<4;++i){double error=fabs(w->normal[i]-target_forces[i]);if(w->game&&!isfinite(error))return 0;if(error>w->normal_error)w->normal_error=error;}
    for(int a=0;a<6;++a){for(int i=0;i<4;++i)terms[i]=w->normal[i]*(target_gradients[6*i+a]-w->gradients[6*i+a]);
        double error=fabs(compensated(terms,4));if(w->game&&!isfinite(error))return 0;if(error>w->geometry_error)w->geometry_error=error;}
    w->geometry_error*=w->map->shared->dt;
    return 1;
}
static int joint_finite_values(const double *values,int count) {
    for(int i=0;i<count;++i)if(!isfinite(values[i]))return 0;
    return 1;
}
static int joint_feasible(const JointWork *w) {
    if(!joint_finite_values(w->state,9)||!joint_finite_values(w->velocity,3)
        ||!joint_finite_values(w->gradients,24)||!joint_finite_values(w->port_values,4)
        ||!joint_finite_values(w->road,4)||!joint_finite_values(w->active,3)
        ||!joint_finite_values(w->bias_ports,2)||!joint_finite_values(w->parameters,12))return 0;
    for(int i=0;i<4;++i)if(!joint_finite_values(w->forces[i],3)||!isfinite(w->normal[i])||w->normal[i]<0.
        ||(w->touching[i]!=0.&&(!isfinite(w->alignment[i])||w->alignment[i]<=0.)))return 0;
    return 1;
}
static int joint_iterate_game(JointWork *w) {
    /* 保存完整末状态和活动集；当前机械子步的几何缓存可共用。 */
    unsigned char best[offsetof(JointWork,geometry_cache)];
    double initial[9],best_merit=DBL_MAX,previous_merit=DBL_MAX;
    memcpy(initial,w->state,sizeof(initial));
    int limit=w->map->shared->dt<1./180.?10:14,corrected=0;
    for(w->sweep=0;w->sweep<limit;++w->sweep) {
        double old_state[9],old_forces[4][3],old_normal[4];
        memcpy(old_state,w->state,sizeof(old_state));memcpy(old_forces,w->forces,sizeof(old_forces));
        memcpy(old_normal,w->normal,sizeof(old_normal));
        if(!joint_sweep(w)||!joint_feasible(w))break;
        double merit=fmax(fmax(w->maximum/.5,w->brake_error/.05),fmax(w->normal_error,w->geometry_error/1e-4));
        if(merit<1.)return 1;
        if(merit<best_merit){best_merit=merit;memcpy(best,w,sizeof(best));}
        if(w->sweep>=5&&merit>=previous_merit) {
            for(int a=0;a<9;++a)w->state[a]=.5*old_state[a]+.5*w->state[a];
            for(int i=0;i<4;++i) {
                for(int a=0;a<3;++a)w->forces[i][a]=.5*old_forces[i][a]+.5*w->forces[i][a];
                w->normal[i]=w->touching[i]!=0.?.5*old_normal[i]+.5*w->normal[i]:0.;
            }
            joint_normal_loads(w);
            for(int i=0;i<4;++i)clamp_tire_force(w->forces[i],w->parameters[3*i]);
        } else if(!corrected&&w->sweep>=8&&w->sweep+1<limit) {
            corrected=1;
            if(w->maximum>=.5||w->geometry_error>=1e-4) {
                if(!joint_correct_contacts(w))break;
                for(int i=0;i<4;++i)clamp_tire_force(w->forces[i],w->parameters[3*i]);
            } else if(w->normal_error>=1.&&!joint_correct_suspension(w))break;
        }
        previous_merit=merit;
    }
    if(best_merit<DBL_MAX) {
        int sweep=w->sweep<limit?w->sweep:limit-1;
        memcpy(w,best,sizeof(best));w->sweep=sweep;return 1;
    }
    /* 机械反力全部置零（摩擦圆内），由调用方在Bullet中施加被动阻尼。 */
    for(int a=0;a<9;++a)w->state[a]=isfinite(initial[a])?initial[a]:0.;
    for(int a=0;a<3;++a)w->velocity[a]=isfinite(w->initial_velocity[a])?w->initial_velocity[a]:0.;
    memset(w->port_values,0,sizeof(w->port_values));memset(w->forces,0,sizeof(w->forces));
    memset(w->camber,0,sizeof(w->camber));
    memset(w->normal,0,sizeof(w->normal));memset(w->gradients,0,sizeof(w->gradients));
    memset(w->touching,0,sizeof(w->touching));memset(w->loads,0,sizeof(w->loads));
    memset(w->parameters,0,sizeof(w->parameters));memset(w->road,0,sizeof(w->road));
    memset(w->active,0,sizeof(w->active));memset(w->bias_ports,0,sizeof(w->bias_ports));
    w->shared_branch=0;w->shared_port=-1;w->sweep=-1;
    w->maximum=w->brake_error=w->normal_error=w->geometry_error=0.;
    return 1;
}
static int joint_iterate(JointWork *w) {
    joint_projection(w);joint_load_parameters(w);
    if(w->game)return joint_iterate_game(w);
    int limit=w->pacejka52 ? 35 : 20;
    for(w->sweep=0;w->sweep<limit;++w->sweep) {
        if(!joint_sweep(w))return 0;
        if(w->maximum<.001&&w->brake_error<1e-9&&w->normal_error<1e-10&&w->geometry_error<1e-12)return 1;
        if(w->sweep>=8&&(w->maximum>=.001||w->geometry_error>=1e-12||(w->pacejka52&&w->brake_error>=1e-9))&&!joint_correct_contacts(w))return 0;
        if(w->sweep>=8&&w->maximum<.001&&(w->normal_error>=1e-10||w->geometry_error>=1e-12)&&!joint_correct_suspension(w))return 0;
    }
    char message[256];PyOS_snprintf(message,sizeof(message),"连续原生共同求解超过%d轮：力%.9g，制动%.9g，法向%.9g，几何%.9g",limit,w->maximum,w->brake_error,w->normal_error,w->geometry_error);
    PyErr_SetString(PyExc_ArithmeticError,message);return 0;
}
static PyObject *joint_vector_object(const double *data,int n) {
    PyObject *result=PyTuple_New(n);if(!result)return NULL;
    for(int i=0;i<n;++i){PyObject *value=PyFloat_FromDouble(data[i]);if(!value){Py_DECREF(result);return NULL;}PyTuple_SET_ITEM(result,i,value);}return result;
}
static PyObject *joint_matrix_object(const double *data,int rows,int columns) {
    PyObject *result=PyTuple_New(rows);if(!result)return NULL;
    for(int i=0;i<rows;++i){PyObject *row=joint_vector_object(data+i*columns,columns);if(!row){Py_DECREF(result);return NULL;}PyTuple_SET_ITEM(result,i,row);}return result;
}
static PyObject *joint_solve(PyObject *self,PyObject *args) {
    PyObject *workspace,*wheel,*suspension,*contacts,*input,*camber=Py_None,*p52=Py_None,*mu=Py_None;
    int game=0;
    if(!PyArg_ParseTuple(args,"OOOOO|pOOO",&workspace,&wheel,&suspension,&contacts,&input,&game,&camber,&p52,&mu))return NULL;
    JointWork *w=PyCapsule_GetPointer(workspace,"CoastalDrive.joint_workspace.v1");if(!w)return NULL;
    if(w->busy){PyErr_SetString(PyExc_RuntimeError,"同一原生共同求解工作区被重入");return NULL;}
    w->map=PyCapsule_GetPointer(wheel,wheel_map_name);w->suspension=PyCapsule_GetPointer(suspension,suspension_coefficients_name);
    w->contacts=PyCapsule_GetPointer(contacts,JOINT_CONTACT_PACKET_NAME);if(!w->map||!w->suspension||!w->contacts)return NULL;
    static JointContactApi *cached_joint_contact_api=NULL;
    if(!cached_joint_contact_api){
        PyObject *module=PyImport_ImportModule("wheel_contact_kernels");if(!module)return NULL;
        PyObject *api=PyObject_GetAttrString(module,"_joint_contact_api");Py_DECREF(module);if(!api)return NULL;
        cached_joint_contact_api=PyCapsule_GetPointer(api,JOINT_CONTACT_API_NAME);Py_DECREF(api);
        if(!cached_joint_contact_api)return NULL;
    }
    w->api=cached_joint_contact_api;if(!tuple_fields(input,15))return NULL;
    if(!vector(PyTuple_GET_ITEM(input,0),w->state,9)||!vector(PyTuple_GET_ITEM(input,1),w->initial_velocity,3)
        ||!matrix_values(PyTuple_GET_ITEM(input,2),&w->forces[0][0],4,3)||!matrix_values(PyTuple_GET_ITEM(input,3),w->previous,4,2)
        ||!matrix_values(PyTuple_GET_ITEM(input,4),w->moment_x,4,3)||!matrix_values(PyTuple_GET_ITEM(input,5),w->moment_y,4,3)
        ||!vector(PyTuple_GET_ITEM(input,6),w->rolling,4)||!vector(PyTuple_GET_ITEM(input,7),w->supported,4)
        ||!vector(PyTuple_GET_ITEM(input,8),w->loads,4)||!matrix_values(PyTuple_GET_ITEM(input,9),w->hardware,4,5)
        ||!matrix_values(PyTuple_GET_ITEM(input,10),w->law,4,7)||!matrix_values(PyTuple_GET_ITEM(input,11),w->gradients,4,6)
        ||!vector(PyTuple_GET_ITEM(input,12),w->touching,4)||!vector(PyTuple_GET_ITEM(input,13),w->alignment,4)
        ||!vector(PyTuple_GET_ITEM(input,14),w->lateral_bias,4))return NULL;
    memset(w->camber_law,0,sizeof(w->camber_law));
    if(camber!=Py_None&&!matrix_values(camber,w->camber_law,4,2))return NULL;
    w->pacejka52=NULL;
    if (p52!=Py_None) {
        w->pacejka52=PyCapsule_GetPointer(p52,pacejka52_parameter_name);
        if(!w->pacejka52||!vector(mu,w->p52_mu,4))return NULL;
    }
    memset(w->normal,0,sizeof(w->normal));memset(w->road,0,sizeof(w->road));memset(w->bias_ports,0,sizeof(w->bias_ports));memset(w->warm_branches,0,sizeof(w->warm_branches));
    for(int i=0;i<27;++i)for(int j=0;j<4;++j)w->warm_modes[i][j]=-1;
    w->cache_count=0;w->shared_branch=0;w->shared_port=-1;w->busy=1;w->game=game;
    NativeSolveError error={0};error.thread_state=PyThreadState_Get();error.owner=&native_solve_error;
    native_solve_error=&error;w->api->begin(&error);
    PyThreadState *saved=PyEval_SaveThread();
    int success=joint_iterate(w);
    if(saved)PyEval_RestoreThread(saved);
    w->api->end();native_solve_error=NULL;w->busy=0;
    if(game&&success) {
        PyObject *failure=error.exception?error.exception:error.type;
        if(failure&&PyErr_GivenExceptionMatches(failure,PyExc_ArithmeticError)) {
            Py_CLEAR(error.exception);error.type=NULL;
        }
    }
    if(error.exception){PyErr_SetRaisedException(error.exception);return NULL;}
    if(error.type){
        if(error.type==PyExc_MemoryError&&error.message[0]==0)PyErr_NoMemory();
        else PyErr_SetString(error.type,error.message);
        return NULL;
    }
    if(!success)return NULL;
    PyObject *result=PyTuple_New(23);if(!result)return NULL;
    PyTuple_SET_ITEM(result,0,joint_vector_object(w->state,9));PyTuple_SET_ITEM(result,1,joint_vector_object(w->velocity,3));
    PyTuple_SET_ITEM(result,2,PyFloat_FromDouble(w->port_values[0]));PyTuple_SET_ITEM(result,3,PyFloat_FromDouble(w->port_values[2]));PyTuple_SET_ITEM(result,4,PyFloat_FromDouble(w->port_values[1]));
    PyTuple_SET_ITEM(result,5,joint_matrix_object(&w->forces[0][0],4,3));
    PyObject *modes=PyTuple_New(4),*alignment=PyTuple_New(4),*touching=PyTuple_New(4);
    if(!modes||!alignment||!touching){Py_XDECREF(modes);Py_XDECREF(alignment);Py_XDECREF(touching);Py_DECREF(result);return NULL;}
    for(int i=0;i<4;++i){PyTuple_SET_ITEM(modes,i,PyUnicode_FromString(w->loads[i]>0.?"magic-formula":"airborne"));
        PyTuple_SET_ITEM(alignment,i,w->touching[i]!=0.?PyFloat_FromDouble(w->alignment[i]):Py_NewRef(Py_None));PyTuple_SET_ITEM(touching,i,PyBool_FromLong(w->touching[i]!=0.));}
    PyTuple_SET_ITEM(result,6,modes);PyTuple_SET_ITEM(result,7,joint_vector_object(w->normal,4));PyTuple_SET_ITEM(result,8,joint_matrix_object(w->gradients,4,6));
    PyTuple_SET_ITEM(result,9,alignment);PyTuple_SET_ITEM(result,10,touching);PyTuple_SET_ITEM(result,11,joint_vector_object(w->loads,4));PyTuple_SET_ITEM(result,12,joint_matrix_object(w->parameters,4,3));
    PyTuple_SET_ITEM(result,13,PyLong_FromLong(w->shared_branch));PyTuple_SET_ITEM(result,14,PyLong_FromLong(w->shared_port));PyTuple_SET_ITEM(result,15,joint_vector_object(w->road,4));
    PyTuple_SET_ITEM(result,16,joint_vector_object(w->active,3));PyTuple_SET_ITEM(result,17,joint_vector_object(w->bias_ports,2));PyTuple_SET_ITEM(result,18,PyLong_FromLong(w->sweep+1));
    PyTuple_SET_ITEM(result,19,PyFloat_FromDouble(w->normal_error));PyTuple_SET_ITEM(result,20,PyFloat_FromDouble(w->geometry_error));PyTuple_SET_ITEM(result,21,PyFloat_FromDouble(w->maximum));PyTuple_SET_ITEM(result,22,PyFloat_FromDouble(w->brake_error));
    for(int i=0;i<23;++i)if(!PyTuple_GET_ITEM(result,i)){Py_DECREF(result);return NULL;}
    if(PyErr_Occurred()){Py_DECREF(result);return NULL;}
    w->map=NULL;w->suspension=NULL;w->contacts=NULL;return result;
}
