#pragma once

#include "fast_profile.hpp"
#include <algorithm>
#include <array>
#include <cmath>
#include <immintrin.h>

namespace fast_solver {

using State = std::array<double, 34>;
using Matrix = std::array<double, 34 * 34>;

template<int Size>
inline double dot_product(const double* a, const double* b) {
    double sum = 0.;
    for (int i = 0; i < Size; ++i) sum += a[i] * b[i];
    return sum;
}

template<int Rows, int Cols, bool Transpose = false>
inline void matvec(const double* a, const double* x, double* out) {
    if constexpr (!Transpose && Rows == 34 && Cols == 34) {
        for (int i=0;i<Rows;++i) {
            const double* row=a+i*Cols;
            __m256d sum=_mm256_setzero_pd();
            for(int j=0;j<32;j+=4)
                sum=_mm256_fmadd_pd(_mm256_loadu_pd(row+j),_mm256_loadu_pd(x+j),sum);
            const __m128d pairs=_mm_add_pd(_mm256_castpd256_pd128(sum),_mm256_extractf128_pd(sum,1));
            const double total=_mm_cvtsd_f64(_mm_add_sd(pairs,_mm_unpackhi_pd(pairs,pairs)));
            out[i]=(total+row[32]*x[32])+row[33]*x[33];
        }
    } else if constexpr (!Transpose) {
        for (int i = 0; i < Rows; ++i) out[i] = dot_product<Cols>(a + i * Cols, x);
    } else {
        for (int j = 0; j < Cols; ++j) {
            double sum = 0.;
            for (int i = 0; i < Rows; ++i) sum += a[i * Cols + j] * x[i];
            out[j] = sum;
        }
    }
}

template<int Rows, int Cols, int Inner, bool TransposeA = false, bool TransposeB = false>
inline void matmul(const double* a, const double* b, double* out) {
    for (int i = 0; i < Rows; ++i) {
        for (int j = 0; j < Cols; ++j) {
            double sum = 0.;
            for (int k = 0; k < Inner; ++k) {
                sum += a[TransposeA ? k * Rows + i : i * Inner + k]
                     * b[TransposeB ? j * Inner + k : k * Cols + j];
            }
            out[i * Cols + j] = sum;
        }
    }
}

inline bool solve_34x34(const Matrix& jacobian, State& rhs) {
    PhaseTimer timer(Phase::lu_solve);
    constexpr int size = 34, stride = 36;
    int active[size], constrained[10], n=0, fixed=0;
    for (int i=0; i<24; ++i) active[n++]=i;
    for (int i=24; i<size; ++i) {
        const auto* row=jacobian.data()+i*size;
        const double diagonal=row[i];
        if (diagonal!=0. && std::isfinite(diagonal) &&
            std::all_of(row,row+i,[](double x){return x==0.;}) &&
            std::all_of(row+i+1,row+size,[](double x){return x==0.;})) {
            rhs[i]/=diagonal;
            constrained[fixed++]=i;
        } else active[n++]=i;
    }

    // A diagonal-only constraint fixes its variable directly. Substitute it before
    // factoring the remaining coupled rows with partial pivoting.
    alignas(32) double lu[size][stride];
    double* rows[size];
    double value[size];
    for (int i=0; i<n; ++i) {
        const auto* original=jacobian.data()+active[i]*size;
        auto* row=rows[i]=lu[i];
        double term=rhs[active[i]];
        for (int j=0; j<fixed; ++j) term-=original[constrained[j]]*rhs[constrained[j]];
        value[i]=term;
        if (fixed) {
            std::copy_n(original,24,row);
            for(int j=24;j<n;++j) row[j]=original[active[j]];
        } else std::copy_n(original,size,row);
    }

    for (int k=0; k<n; ++k) {
        int pivot=k;
        double largest=std::abs(rows[k][k]);
        for (int i=k+1; i<n; ++i) {
            const double candidate=std::abs(rows[i][k]);
            if (candidate>largest) {
                pivot=i;
                largest=candidate;
            }
        }
        const double pivot_value=rows[pivot][k];
        if (pivot_value==0. || !std::isfinite(pivot_value)) return false;
        std::swap(rows[k],rows[pivot]);
        std::swap(value[k],value[pivot]);
        const auto* diagonal=rows[k];
        const double reciprocal=1./pivot_value;
        const bool finite_reciprocal=std::isfinite(reciprocal);
        for (int i=k+1; i<n; ++i) {
            auto* row=rows[i];
            const double factor=finite_reciprocal ? row[k]*reciprocal : row[k]/pivot_value;
            if (factor==0.) continue;
            const auto factors=_mm256_set1_pd(factor);
            int j=k+1;
            for (;j+4<=n;j+=4) {
                const auto updated=_mm256_fnmadd_pd(factors,_mm256_loadu_pd(diagonal+j),_mm256_loadu_pd(row+j));
                _mm256_storeu_pd(row+j,updated);
            }
            for (;j<n;++j) row[j]-=factor*diagonal[j];
            value[i]-=factor*value[k];
        }
    }
    for (int k=n-1;k>=0;--k) {
        value[k]/=rows[k][k];
        for (int i=0;i<k;++i) value[i]-=rows[i][k]*value[k];
        rhs[active[k]]=value[k];
    }
    return true;
}

inline void matvec_trans_34(const double* a, const double* x, double* out) {
    alignas(32) double acc[36]{};
    for (int i = 0; i < 34; ++i) {
        const double xi = x[i];
        if (xi == 0.) continue;
        const auto xv = _mm256_set1_pd(xi);
        const double* row = a + i * 34;
        for (int j = 0; j < 32; j += 4)
            _mm256_store_pd(acc + j, _mm256_fmadd_pd(xv, _mm256_loadu_pd(row + j), _mm256_load_pd(acc + j)));
        acc[32] += xi * row[32];
        acc[33] += xi * row[33];
    }
    std::copy_n(acc, 34, out);
}

inline void rank1_update_34(double* a, const double* u, const double* v, double scale) {
    for (int i = 0; i < 34; ++i) {
        const double ui = u[i] * scale;
        if (ui == 0.) continue;
        const auto uv = _mm256_set1_pd(ui);
        double* row = a + i * 34;
        for (int j = 0; j < 32; j += 4)
            _mm256_storeu_pd(row + j, _mm256_fmadd_pd(uv, _mm256_loadu_pd(v + j), _mm256_loadu_pd(row + j)));
        row[32] += ui * v[32];
        row[33] += ui * v[33];
    }
}

inline bool invert_34x34(const Matrix& jacobian, Matrix& inverse) {
    PhaseTimer timer(Phase::lu_solve);
    constexpr int n = 34, stride = 36;
    alignas(32) double lu[n][stride];
    alignas(32) double inv[n][stride]{};
    double* lrows[n];
    double* irows[n];
    for (int i = 0; i < n; ++i) {
        lrows[i] = lu[i];
        irows[i] = inv[i];
        std::copy_n(jacobian.data() + i * n, n, lrows[i]);
        irows[i][i] = 1.;
    }
    for (int k = 0; k < n; ++k) {
        int pivot = k;
        double largest = std::abs(lrows[k][k]);
        for (int i = k + 1; i < n; ++i) {
            const double candidate = std::abs(lrows[i][k]);
            if (candidate > largest) { pivot = i; largest = candidate; }
        }
        const double pivot_value = lrows[pivot][k];
        if (pivot_value == 0. || !std::isfinite(pivot_value)) return false;
        std::swap(lrows[k], lrows[pivot]);
        std::swap(irows[k], irows[pivot]);
        const double inv_piv = 1. / pivot_value;
        if (!std::isfinite(inv_piv)) return false;
        const auto pv = _mm256_set1_pd(inv_piv);
        double* ldiag = lrows[k];
        double* idiag = irows[k];
        for (int j = k; j < n; ++j) ldiag[j] *= inv_piv;
        for (int j = 0; j < 32; j += 4) _mm256_store_pd(idiag + j, _mm256_mul_pd(_mm256_load_pd(idiag + j), pv));
        idiag[32] *= inv_piv;
        idiag[33] *= inv_piv;
        for (int i = 0; i < n; ++i) {
            if (i == k) continue;
            double* lrow = lrows[i];
            const double factor = lrow[k];
            if (factor == 0.) continue;
            const auto fv = _mm256_set1_pd(factor);
            int j = k + 1;
            for (; j + 4 <= n; j += 4)
                _mm256_storeu_pd(lrow + j, _mm256_fnmadd_pd(fv, _mm256_loadu_pd(ldiag + j), _mm256_loadu_pd(lrow + j)));
            for (; j < n; ++j) lrow[j] -= factor * ldiag[j];
            double* irow = irows[i];
            for (int c = 0; c < 32; c += 4)
                _mm256_store_pd(irow + c, _mm256_fnmadd_pd(fv, _mm256_load_pd(idiag + c), _mm256_load_pd(irow + c)));
            irow[32] -= factor * idiag[32];
            irow[33] -= factor * idiag[33];
        }
    }
    for (int i = 0; i < n; ++i) std::copy_n(irows[i], n, inverse.data() + i * n);
    return true;
}

struct Mechanics {
    double mass[10][10], bias[10], jacobians[4][3][10], arms[4][3], guides[4][3], wheel_velocity[4][3];
    double kinetic_energy, derivative[10][10], inertia[3][3];
};
static_assert(sizeof(Mechanics)==376*sizeof(double));

inline void cross(const double a[3],const double b[3],double result[3]) {
    result[0]=a[1]*b[2]-a[2]*b[1];
    result[1]=a[2]*b[0]-a[0]*b[2];
    result[2]=a[0]*b[1]-a[1]*b[0];
}

inline void skew(const double v[3],double out[3][3]) {
    const double x=v[0],y=v[1],z=v[2];
    out[0][0]=0.; out[0][1]=-z; out[0][2]=y;
    out[1][0]=z; out[1][1]=0.; out[1][2]=-x;
    out[2][0]=-y; out[2][1]=x; out[2][2]=0.;
}

inline int fast_assemble_mechanics(
    double body_mass,const double* mass,const double local_arms[4][3],const double* local_inertia,
    const double* rotation,const double* displacement,const double* velocity,Mechanics* output) {
    for(int axis=0;axis<10;++axis) if(!std::isfinite(velocity[axis])) return 0;
    for(int wheel=0;wheel<4;++wheel) if(!std::isfinite(displacement[wheel])) return 0;
    double gram[3][3];
    matmul<3,3,3,true,false>(rotation,rotation,&gram[0][0]);
    for(int row=0;row<3;++row)
        for(int col=0;col<3;++col)
            if(!(std::abs(gram[row][col]-(row==col ? 1. : 0.))<5e-13)) return 0;
    double cofactor[3];
    cross(rotation+3,rotation+6,cofactor);
    if(!(std::abs(dot_product<3>(rotation,cofactor)-1.)<5e-13)) return 0;

    constexpr double local_guides[4][3]={{0.,0.,1.},{0.,0.,1.},{0.,0.,1.},{0.,0.,1.}};
    auto& result=*output;
    result={};
    double displaced[4][3], body_rotation[3][3];
    for(int wheel=0;wheel<4;++wheel)
        for(int axis=0;axis<3;++axis) displaced[wheel][axis]=local_arms[wheel][axis]+displacement[wheel]*local_guides[wheel][axis];
    matmul<4,3,3,false,true>(&displaced[0][0],rotation,&result.arms[0][0]);
    matmul<4,3,3,false,true>(&local_guides[0][0],rotation,&result.guides[0][0]);
    matmul<3,3,3,false,false>(rotation,local_inertia,&body_rotation[0][0]);
    matmul<3,3,3,false,true>(&body_rotation[0][0],rotation,&result.inertia[0][0]);

    const auto* angular=velocity+3;
    double angular_skew[3][3],left[3][3],right[3][3],momentum[3];
    skew(angular,angular_skew);
    matmul<3,3,3,false,false>(&angular_skew[0][0],&result.inertia[0][0],&left[0][0]);
    matmul<3,3,3,false,false>(&result.inertia[0][0],&angular_skew[0][0],&right[0][0]);
    matvec<3,3,false>(&result.inertia[0][0],angular,momentum);
    cross(angular,momentum,result.bias+3);
    for(int a=0;a<3;++a) {
        result.mass[a][a]=body_mass;
        for(int b=0;b<3;++b) {
            result.mass[3+a][3+b]=result.inertia[a][b];
            result.derivative[3+a][3+b]=left[a][b]-right[a][b];
        }
    }

    for(int wheel=0;wheel<4;++wheel) {
        const auto& arm=result.arms[wheel];
        const auto& guide=result.guides[wheel];
        auto& jacobian=result.jacobians[wheel];
        double jacobian_rate[3][10]{},weighted[3][10],arm_skew[3][3],rate_skew[3][3];
        double first_cross[3],guide_cross[3],arm_rate[3],centrifugal[3];
        skew(arm,arm_skew);
        cross(angular,arm,first_cross);
        cross(angular,guide,guide_cross);
        cross(angular,first_cross,centrifugal);
        const auto relative=velocity[6+wheel];
        for(int axis=0;axis<3;++axis) {
            arm_rate[axis]=first_cross[axis]+guide[axis]*relative;
            centrifugal[axis]+=(2.*guide_cross[axis])*relative;
        }
        skew(arm_rate,rate_skew);
        for(int row=0;row<3;++row) {
            jacobian[row][row]=1.;
            jacobian[row][6+wheel]=guide[row];
            jacobian_rate[row][6+wheel]=guide_cross[row];
            for(int col=0;col<3;++col) {
                jacobian[row][3+col]=-arm_skew[row][col];
                jacobian_rate[row][3+col]=-rate_skew[row][col];
            }
            for(int col=0;col<10;++col) weighted[row][col]=mass[wheel]*jacobian[row][col];
        }

        double increment[10][10], from_rate[10][10], to_rate[10][10], bias_increment[10];
        matmul<10,10,3,true,false>(&weighted[0][0],&jacobian[0][0],&increment[0][0]);
        matmul<10,10,3,true,false>(&jacobian_rate[0][0],&jacobian[0][0],&from_rate[0][0]);
        matmul<10,10,3,true,false>(&jacobian[0][0],&jacobian_rate[0][0],&to_rate[0][0]);
        matvec<3,10,true>(&weighted[0][0],centrifugal,bias_increment);
        matvec<3,10,false>(&jacobian[0][0],velocity,result.wheel_velocity[wheel]);
        for(int row=0;row<10;++row) {
            result.bias[row]+=bias_increment[row];
            for(int col=0;col<10;++col) {
                result.mass[row][col]+=increment[row][col];
                result.derivative[row][col]+=mass[wheel]*(from_rate[row][col]+to_rate[row][col]);
            }
        }
    }
    double half_velocity[10],energy_port[10];
    for(int axis=0;axis<10;++axis) half_velocity[axis]=.5*velocity[axis];
    matvec<10,10,true>(&result.mass[0][0],half_velocity,energy_port);
    result.kinetic_energy=dot_product<10>(energy_port,velocity);
    return 1;
}

}  // namespace fast_solver
