#pragma once

static double compensated(const double *values, int count) {
    double main_sum = 0.0, correction = 0.0;
    for (int i = 0; i < count; ++i) {
        double next = main_sum + values[i];
        correction += fabs(main_sum) >= fabs(values[i])
            ? (main_sum - next) + values[i] : (values[i] - next) + main_sum;
        main_sum = next;
    }
    return correction != 0.0 && isfinite(correction) ? main_sum + correction : main_sum;
}

static void suspension_elastic_values(const double compression[4],const double rates[4],const double bars[2],
    const double stops[4],double travel,double *spring,double bar[2],double *stop,double force[4]) {
    double matrix[16]={0.},terms[4],excess[4];
    for (int i=0; i<4; ++i) {
        matrix[i*4+i]=rates[i];
        terms[i]=rates[i]*compression[i]*compression[i]/2;
        double bounded=compression[i]<travel ? compression[i] : travel;
        bounded=bounded>-travel ? bounded : -travel;
        excess[i]=compression[i]-bounded;
    }
    *spring=compensated(terms,4);
    for (int axle=0; axle<2; ++axle) {
        int left=2*axle,right=left+1;
        matrix[left*4+left]+=bars[axle]; matrix[right*4+right]+=bars[axle];
        matrix[left*4+right]-=bars[axle]; matrix[right*4+left]-=bars[axle];
        const double difference=compression[left]-compression[right];
        bar[axle]=bars[axle]*(difference*difference)/2;
    }
    for (int i=0; i<4; ++i) terms[i]=stops[i]*excess[i]*excess[i]/2;
    *stop=compensated(terms,4);
    for (int i=0; i<4; ++i) {
        for (int j=0; j<4; ++j) terms[j]=matrix[i*4+j]*compression[j];
        force[i]=compensated(terms,4)+stops[i]*excess[i];
    }
}

typedef struct {
    int count;
    double *q,*x,*m,*square,*cubic,reference;
} LabNormalCurve;
typedef struct {
    double rates[4],bars[2],stops[4],travel,preloads[4],compression[4],extension[4];
    int coil,installation,nonlinear_damper;
    LabNormalCurve spring[4],damper[4],force[4];
} LabNormalParameters;

static int lab_normal_interval(const LabNormalCurve *curve,double q) {
    int lo=0,hi=curve->count;
    while (lo<hi) { int middle=lo+(hi-lo)/2; if (q<curve->q[middle]) hi=middle; else lo=middle+1; }
    int index=lo-1;
    if (index<0) index=0;
    if (index>curve->count-2) index=curve->count-2;
    return index;
}
static void lab_normal_installation(const LabNormalCurve *curve,double q,double *position,double *ratio,double *gradient) {
    if (q<curve->q[0] || q>curve->q[curve->count-1]) {
        int end=q<curve->q[0] ? 0 : curve->count-1;
        *position=curve->x[end]+curve->m[end]*(q-curve->q[end]); *ratio=curve->m[end]; *gradient=0.;
    } else {
        int i=lab_normal_interval(curve,q);
        double t=q-curve->q[i],square=curve->square[i],cubic=curve->cubic[i],m=curve->m[i];
        *position=curve->x[i]+t*(m+t*(square+t*cubic));
        *ratio=m+t*(2*square+3*t*cubic); *gradient=2*square+6*t*cubic;
    }
    *position/=curve->reference; *ratio/=curve->reference; *gradient/=curve->reference;
}
static double lab_normal_positive(double value) {
    if (isnan(value)) return value;
    return value>0. ? value : 0.;
}
