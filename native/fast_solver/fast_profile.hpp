#pragma once

#include <chrono>

namespace fast_solver {

enum class Phase {
    settle, mechanics, motion, contact_query, jacobian, lu_solve, residual_eval, subsystems_and_observe, count
};
struct PhaseProfile {
    double microseconds[static_cast<int>(Phase::count)]{};
    double calls[static_cast<int>(Phase::count)]{};
    double newton_roots=0., bisection_roots=0.;
    double endpoints=0., endpoints_checked=0., endpoint_exact_delta=0., endpoint_trig_delta=0.;
};

inline thread_local PhaseProfile* active_profile = nullptr;

class PhaseTimer {
    using Clock = std::chrono::steady_clock;
    inline static thread_local PhaseTimer* current_ = nullptr;
    PhaseTimer* parent_ = nullptr;
    PhaseProfile* profile_ = active_profile;
    Clock::time_point start_;
    int phase_;

    void accumulate(Clock::time_point now) const {
        profile_->microseconds[phase_] += std::chrono::duration<double, std::micro>(now - start_).count();
    }

public:
    explicit PhaseTimer(Phase phase) : phase_(static_cast<int>(phase)) {
        if (!profile_) return;
        if (current_ && current_->phase_ == static_cast<int>(Phase::settle)) {
            profile_ = nullptr;
            return;
        }
        start_ = Clock::now();
        parent_ = current_;
        if (parent_) parent_->accumulate(start_);
        current_ = this;
        ++profile_->calls[phase_];
    }
    void finish() {
        if (!profile_) return;
        const auto now = Clock::now();
        accumulate(now);
        if (parent_) parent_->start_ = now;
        current_ = parent_;
        profile_ = nullptr;
    }
    ~PhaseTimer() { finish(); }
};

}  // namespace fast_solver

