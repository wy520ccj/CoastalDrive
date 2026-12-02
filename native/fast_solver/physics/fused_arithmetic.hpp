#pragma once

#include <cmath>
#if defined(LAB_HARDWARE_FMA) || defined(LAB_HARDWARE_SQRT)
#include <immintrin.h>
#endif

static inline double lab_fma(double first,double second,double addend) {
#if defined(LAB_HARDWARE_FMA)
    return _mm_cvtsd_f64(_mm_fmadd_sd(_mm_set_sd(first),_mm_set_sd(second),_mm_set_sd(addend)));
#else
    return std::fma(first,second,addend);
#endif
}

static inline double lab_sqrt(double value) {
#if defined(LAB_HARDWARE_SQRT)
    const __m128d operand=_mm_set_sd(value);
    return _mm_cvtsd_f64(_mm_sqrt_sd(operand,operand));
#else
    return std::sqrt(value);
#endif
}
