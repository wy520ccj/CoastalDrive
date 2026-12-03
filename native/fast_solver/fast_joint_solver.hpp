#pragma once

#include "fast_linalg.hpp"
#include "fast_spatial_road.hpp"
#include "physics/native_configuration.hpp"
#include "physics/algebraic_jacobian.hpp"

namespace fast_solver {

struct SolverOptions {
    bool stop_at_tolerance = true;
    bool polish = false;
    bool broyden = true;
    double gear_loss_transition = 0.;
};

struct SolveResult {
    double errors[3]{};
    int iterations = 0;
    bool has_jacobian = false;
};

struct JointOutput {
    MotionOutput motion;
    UnsprungConfiguration geometry{};
    UnsprungDetails details;
    double basis[4][3][3];
    Hit end[4];
};

struct KernelAudit {
    ContactAudit contact{};
    std::uint64_t wheel_values = 0, wheel_mismatches = 0;
    std::uint64_t algebraic_values = 0, algebraic_mismatches = 0;
};

class JointSolver {
public:
    JointSolver(std::span<const Surface> surfaces, const Tire& tire, double cell_width = 0.5)
        : tire_(tire), road_(surfaces, tire, cell_width) {}

    JointSolver(SpatialRoadIndex::CustomQueryFn fn, const void* ctx, const Tire& tire)
        : tire_(tire), road_(fn, ctx) {}

    int solve(const UnsprungFixed& fixed, const MotionConfig& motion, const int* bodies,
              const LabNormalParameters& suspension, const Material& material,
              const double* scale, const double* rows, const Matrix* seed,
              State& state, Matrix& final_jacobian, SolveResult& result, SolverOptions options = {},
              const WheelMaterial* wheels = nullptr, JointOutput* output = nullptr,
              Matrix* inverse_cache = nullptr, bool* has_inverse = nullptr);

    Hit road_contact(const double* center, const double* axis, int wheel) {
        return road_.query(center,axis,tire_,road_workspace_,wheel);
    }

    bool audit(const UnsprungFixed& fixed, const MotionConfig& motion, const int* bodies,
               const LabNormalParameters& suspension, const Material& material,
               const double* scale, const double* rows, const State& state, KernelAudit& audit);

    bool residual(const UnsprungFixed& fixed, const MotionConfig& motion, const int* bodies,
                  const LabNormalParameters& suspension, const Material& material,
                  const State& state, State& value) {
        Step step{*this, {&motion, bodies, &suspension, &material, &tire_}};
        UnsprungDetails details;
        return step.evaluate(fixed, state, value, details);
    }

private:
    struct Step {
        JointSolver& solver;
        GeometryContext context;
        std::array<OrientationMemo, 8> orientations{};
        State cached_state;
        MotionOutput motion;
        UnsprungConfiguration geometry;
        Hit end[4];
        double basis[4][3][3];
        bool valid = false;
        double gear_loss_transition = 0.;
        KernelAudit* audit = nullptr;

        bool wheel(const State& state, const MotionOutput& pose, int i, UnsprungConfiguration& out, Hit* end_hit = nullptr, double (*wheel_basis)[3] = nullptr) {
            auto& road = solver.road_;
            auto& work = solver.road_workspace_;
            auto* contact_audit = audit ? &audit->contact : nullptr;
            const Hit mid = road.query(pose.mid_positions[i], pose.mid_axes[i], solver.tire_, work, i, contact_audit);
            const Hit end = road.query(pose.end_positions[i], pose.end_axes[i], solver.tire_, work, i + 4, contact_audit);
            if(end_hit) *end_hit=end;
            return assemble_wheel(context, pose, state.data(), i, mid, end, out, wheel_basis);
        }

        bool configure(const State& state, MotionOutput& pose, UnsprungConfiguration& out, bool for_output = false) {
            PhaseTimer timer(Phase::motion);
            const auto& c = *context.motion;
            const auto& orientation = orientation_for(c, state.data() + 3, orientations);
            pose = orientation.motion;
            for (int i = 0; i < 4; ++i) translate_wheel(c, state.data(), orientation, &pose, i);
            for (int i = 0; i < 4; ++i) {
                out.suspension[i] = suspension_force(*context.suspension, pose, i);
                if (!wheel(state, pose, i, out, for_output ? &end[i] : nullptr,
                           for_output ? basis[i] : nullptr)) return false;
            }
            return true;
        }

        bool configure_probe(const State& state, int column, UnsprungConfiguration& out) {
            const auto& c = *context.motion;
            PhaseTimer timer(Phase::motion);
            const int i = column - 6;
            for (int other = 0; other < 4; ++other) {
                if (other == i) continue;
                for (int axis = 0; axis < 3; ++axis) {
                    if (c.jacobians[other][axis][column] != 0.) {
                        MotionOutput full_pose;
                        return configure(state, full_pose, out);
                    }
                }
            }
            out = geometry;
            auto pose = motion;
            const auto& orientation = orientation_for(c, state.data() + 3, orientations);
            translate_wheel(c, state.data(), orientation, &pose, i);
            out.suspension[i] = suspension_force(*context.suspension, pose, i);
            // The anti-roll spring shares compression across this axle.
            if (context.suspension->bars[i / 2] != 0.)
                out.suspension[i ^ 1] = suspension_force(*context.suspension, pose, i ^ 1);
            return wheel(state, pose, i, out);
        }

        bool evaluate(const UnsprungFixed& fixed, const State& state, State& value, UnsprungDetails& details) {
            PhaseTimer timer(Phase::residual_eval);
            if (!valid || std::memcmp(cached_state.data(), state.data(), 10 * sizeof(double)) != 0) {
                valid = false;
                if (!configure(state, motion, geometry, true)) return false;
                std::copy_n(state.data(), 10, cached_state.data());
                valid = true;
            }
            unsprung_fixed_values(&fixed, &geometry, state.data(), value.data(), &details, gear_loss_transition);
            return true;
        }

        bool differentiate(const UnsprungFixed& fixed, const State& state, const State& base,
                           const UnsprungDetails& details, const double* scale, const double* rows,
                           bool forward, Matrix& jacobian, double eps_factor = 1e-5) {
            PhaseTimer timer(Phase::jacobian);
            AlgebraicJacobian sparse(fixed, geometry, state, base, details, gear_loss_transition);
            State perturbed = state;
            for (int col = 0; col < 34; ++col) {
                const double epsilon = eps_factor * scale[col];
                State high, low;
                State expected_high, expected_low;
                const int sides = forward ? 1 : 2;
                for (int sign = 0; sign < sides; ++sign) {
                    perturbed[col] = sign == 0 ? state[col] + epsilon : state[col] - epsilon;
                    State& sample = sign == 0 ? high : low;
                    State& expected = sign == 0 ? expected_high : expected_low;
                    if (col < 10) {
                        UnsprungConfiguration probe{};
                        MotionOutput pose;
                        const bool configured = col < 6 ? configure(perturbed, pose, probe)
                                                       : configure_probe(perturbed, col, probe);
                        if (!configured) return false;
                        UnsprungDetails scratch;
                        {
                            PhaseTimer residual_timer(Phase::residual_eval);
                            unsprung_fixed_values(&fixed, &probe, perturbed.data(), sample.data(), &scratch, gear_loss_transition);
                        }
                        if (audit && col >= 6) {
                            UnsprungConfiguration full{};
                            if (!configure(perturbed, pose, full)) return false;
                            unsprung_fixed_values(&fixed, &full, perturbed.data(), expected.data(), &scratch, gear_loss_transition);
                        }
                    } else {
                        sparse.evaluate(col, perturbed[col], sample);
                        if (audit) {
                            UnsprungDetails scratch;
                            unsprung_fixed_values(&fixed, &geometry, perturbed.data(), expected.data(), &scratch, gear_loss_transition);
                        }
                    }
                }
                perturbed[col] = state[col];
                const double denominator = forward ? epsilon : 2. * epsilon;
                const State& lower = forward ? base : low;
                for (int row = 0; row < 34; ++row) {
                    const double entry = (high[row] - lower[row]) / denominator * scale[col] / rows[row];
                    jacobian[row * 34 + col] = entry;
                    if (audit && col >= 6) {
                        const auto& expected_lower = forward ? base : expected_low;
                        const double expected = (expected_high[row] - expected_lower[row]) / denominator
                                                * scale[col] / rows[row];
                        if (col < 10) {
                            ++audit->wheel_values;
                            audit->wheel_mismatches += entry != expected;
                        } else {
                            ++audit->algebraic_values;
                            audit->algebraic_mismatches += entry != expected;
                        }
                    }
                }
            }
            return true;
        }
    };

    Tire tire_;
    SpatialRoadIndex road_;
    RoadWorkspace road_workspace_{};
};

inline bool check_errors(const State& residual,double errors[3]) {
    constexpr int bounds[] = {0,16,24,34};
    for (int region=0;region<3;++region) {
        double largest=0.;
        for (int i=bounds[region];i<bounds[region+1];++i) {
            if (!isfinite(residual[i])) { largest=INFINITY; break; }
            largest=std::max(largest,fabs(residual[i]));
        }
        errors[region]=largest;
    }
    return errors[0]<1e-9 && errors[1]<1e-5 && errors[2]<1e-9;
}

inline State scaled(const State& state,const double* divisor) {
    State result;
    for (int i=0;i<34;++i) result[i]=state[i]/divisor[i];
    return result;
}

struct DryRow {
    int index;
    double capacity, impulse;
    State stick{},slide{};
};


inline int JointSolver::solve(const UnsprungFixed& fixed, const MotionConfig& motion, const int* bodies,
    const LabNormalParameters& suspension, const Material& material, const double* scale, const double* rows,
    const Matrix* seed, State& state, Matrix& final_jacobian, SolveResult& result, SolverOptions options,
    const WheelMaterial* wheels, JointOutput* output, Matrix* inverse_cache, bool* has_inverse) {
    Step step{*this, {&motion, bodies, &suspension, &material, &tire_, wheels}};
    step.gear_loss_transition = options.gear_loss_transition;
    State values = state;
    Matrix jacobian, inverse;
    bool use_updates = options.broyden;
    bool ready = use_updates && seed;
    if (ready) jacobian = *seed;
    bool inv_valid = ready && inverse_cache && has_inverse && *has_inverse;
    if (inv_valid) inverse = *inverse_cache;
    auto* errors = result.errors;
    DryRow dry[6];
    const int indexes[]={0,3,4,5,6,1};
    const double capacities[]={fixed.clutch,fixed.brakes[0],fixed.brakes[1],fixed.brakes[2],
                               fixed.brakes[3],fixed.sync_capacity};
    const int row_count=fixed.ratio!=0. && fixed.synchronizing ? 6 : 5;
    for(int j=0;j<row_count;++j) {
        const int port=indexes[j], i=24+port;
        auto& r=dry[j];
        r.index=port;
        r.capacity=capacities[j];
        r.impulse=fixed.dt*fixed.response[port];
        r.slide[i]=scale[i]/rows[i];
        if(r.capacity>0.)
            for(int k=0;k<16;++k) r.stick[k]=(-fixed.ports[port][k]/r.impulse)*scale[k]/rows[i];
    }

    int iteration=0;
    int fine_diff_stage=0;
    constexpr int max_iterations=50;
    for (;iteration<max_iterations;++iteration) {
        if (iteration==16 && use_updates) {
            use_updates=false;
            ready=false;
            inv_valid=false;
        }
        State value;
        UnsprungDetails details;
        if (!step.evaluate(fixed,values,value,details)) return -1;
        const bool polishing=check_errors(value,errors);
        if (polishing && (!use_updates || !ready || (options.stop_at_tolerance && !options.polish))) break;
        const bool fresh=!ready;
        if(fresh) {
            const bool forward_diff=fine_diff_stage==2 ? true : use_updates;
            const double eps_factor=fine_diff_stage>0 ? 1e-8 : 1e-5;
            if (!step.differentiate(fixed,values,value,details,scale,rows,forward_diff,jacobian,eps_factor)) return -1;
            ready=true;
            inv_valid=false;
        }
        double speeds[10]{};
        matvec<10,16>(&fixed.ports[0][0],values.data(),speeds);
        for(int j=0;j<row_count;++j) {
            const auto& r=dry[j];
            const int index=24+r.index;
            const bool sticks=r.capacity>0. && fabs(values[index]+speeds[r.index]/r.impulse)<r.capacity;
            const auto& target=sticks ? r.stick : r.slide;
            double* jrow=jacobian.data()+index*34;
            if (inv_valid) {
                State diff{};
                double max_diff=0.;
                for(int col=0;col<34;++col) {
                    const double d=target[col]-jrow[col];
                    diff[col]=d;
                    const double ad=fabs(d);
                    if(ad>max_diff) max_diff=ad;
                }
                if (max_diff>1e-13) {
                    State v_vec, col_i;
                    matvec_trans_34(inverse.data(),diff.data(),v_vec.data());
                    const double alpha=1.+v_vec[index];
                    if (fabs(alpha)>1e-8 && std::isfinite(alpha)) {
                        for(int row=0;row<34;++row) col_i[row]=inverse[row*34+index];
                        rank1_update_34(inverse.data(),col_i.data(),v_vec.data(),-1./alpha);
                    } else {
                        inv_valid=false;
                    }
                    std::copy_n(target.data(),34,jrow);
                }
            } else {
                std::copy_n(target.data(),34,jrow);
            }
        }
        const State normalized=scaled(value,rows);
        State delta;
        if (!inv_valid) {
            if (use_updates) {
                if (!invert_34x34(jacobian,inverse)) {
                    if(polishing) break;
                    if(fresh) return -2;
                    ready=false;
                    continue;
                }
                inv_valid=true;
                PhaseTimer timer(Phase::lu_solve);
                matvec<34,34>(inverse.data(),normalized.data(),delta.data());
            } else {
                delta=normalized;
                if(!solve_34x34(jacobian,delta)) {
                    if(polishing) break;
                    if(fresh) return -2;
                    ready=false;
                    continue;
                }
            }
        } else {
            PhaseTimer timer(Phase::lu_solve);
            matvec<34,34>(inverse.data(),normalized.data(),delta.data());
        }
        for(int i=0;i<34;++i) delta[i]*=scale[i];
        const double before=sqrt(dot_product<34>(normalized.data(),normalized.data()));
        bool accepted=false;
        const int attempts=use_updates ? 12 : 20;
        for(int i=0;i<attempts;++i) {
            State trial,candidate;
            const double factor=ldexp(1.,-i);
            for(int j=0;j<34;++j) trial[j]=values[j]-factor*delta[j];
            if(!step.evaluate(fixed,trial,candidate,details)) return -1;
            const State trial_norm=scaled(candidate,rows);
            const double after=sqrt(dot_product<34>(trial_norm.data(),trial_norm.data()));
            if(!(after<before)) continue;
            if(polishing) {
                double trial_errors[3];
                if(!check_errors(candidate,trial_errors)) continue;
                std::copy_n(trial_errors,3,errors);
            } else if(use_updates && i==0 && after<.5*before) {
                State displacement,difference,prediction,weight;
                for(int j=0;j<34;++j) {
                    displacement[j]=(trial[j]-values[j])/scale[j];
                    difference[j]=(candidate[j]-value[j])/rows[j];
                }
                const double length=dot_product<34>(displacement.data(),displacement.data());
                if(length>0.) {
                    PhaseTimer timer(Phase::jacobian);
                    matvec<34,34>(jacobian.data(),displacement.data(),prediction.data());
                    const double inv_len=1./length;
                    for(int row=0;row<34;++row) weight[row]=(difference[row]-prediction[row])*inv_len;
                    rank1_update_34(jacobian.data(),weight.data(),displacement.data(),1.);
                    if (inv_valid) {
                        State u_vec;
                        matvec<34,34>(inverse.data(),difference.data(),u_vec.data());
                        const double denom=dot_product<34>(displacement.data(),u_vec.data());
                        if (fabs(denom)>1e-12*length && std::isfinite(denom)) {
                            State w_vec, s_minus_u;
                            matvec_trans_34(inverse.data(),displacement.data(),w_vec.data());
                            for(int j=0;j<34;++j) s_minus_u[j]=displacement[j]-u_vec[j];
                            rank1_update_34(inverse.data(),s_minus_u.data(),w_vec.data(),1./denom);
                        } else {
                            inv_valid=false;
                        }
                    }
                } else {
                    ready=false;
                    inv_valid=false;
                }
            } else {
                ready=false;
                inv_valid=false;
            }
            values=trial;
            accepted=true;
            break;
        }
        if(polishing) break;
        if(!accepted) {
            ready=false;
            inv_valid=false;
            if(!fresh) continue;
            if(!use_updates) {
                // 非光滑黏滑拐点（如限滑差速器）被 1e-5 差分跨界时，收窄至 1e-8 局部切线重试；仍严格执行原残差门槛。
                if(fine_diff_stage<2) {
                    ++fine_diff_stage;
                    continue;
                }
                return -3;
            }
            use_updates=0;
        }
    }
    if(iteration==max_iterations) return -4;
    if (output) {
        State value;
        if (!step.evaluate(fixed,values,value,output->details) || !check_errors(value,errors)) return -4;
        output->motion=step.motion;
        output->geometry=step.geometry;
        std::copy_n(step.end,4,output->end);
        std::memcpy(output->basis,step.basis,sizeof(output->basis));
    }
    state=values;
    result.iterations=iteration;
    result.has_jacobian=use_updates && ready;
    if(result.has_jacobian) final_jacobian=jacobian;
    if(inverse_cache && has_inverse) {
        *has_inverse=result.has_jacobian && inv_valid;
        if(*has_inverse) *inverse_cache=inverse;
    }
    return 0;
}

inline bool JointSolver::audit(const UnsprungFixed& fixed, const MotionConfig& motion, const int* bodies,
    const LabNormalParameters& suspension, const Material& material, const double* scale, const double* rows,
    const State& state, KernelAudit& audit) {
    Step step{*this, {&motion, bodies, &suspension, &material, &tire_}};
    step.audit = &audit;
    State value;
    UnsprungDetails details;
    Matrix jacobian;
    return step.evaluate(fixed, state, value, details)
        && step.differentiate(fixed, state, value, details, scale, rows, true, jacobian)
        && step.differentiate(fixed, state, value, details, scale, rows, false, jacobian);
}

}  // namespace fast_solver
