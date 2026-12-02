#include "fast_joint_solver.hpp"

using fast_solver::JointSolver;
using fast_solver::Matrix;
using fast_solver::SolveResult;
using fast_solver::State;

extern "C" __declspec(dllexport) JointSolver* fast_create(
    const Surface* surfaces, int count, const Tire* tire, double cell_width) {
    if (count < 0 || !tire || (count && !surfaces)) return nullptr;
    try {
        return new JointSolver(std::span(surfaces, static_cast<std::size_t>(count)), *tire, cell_width);
    } catch (const std::exception&) {
        return nullptr;
    }
}

extern "C" __declspec(dllexport) void fast_destroy(JointSolver* solver) {
    delete solver;
}

extern "C" __declspec(dllexport) int fast_solve(
    JointSolver* solver, const UnsprungFixed* fixed, const MotionConfig* motion, const int* bodies,
    const LabNormalParameters* suspension, const Material* material, const double* scale, const double* rows,
    const double* initial_jacobian, double* values, double* final_jacobian, double* errors, int* meta,
    int use_updates, int polish) {
    State state;
    Matrix seed, final;
    std::copy_n(values, state.size(), state.begin());
    if (initial_jacobian) std::copy_n(initial_jacobian, seed.size(), seed.begin());
    SolveResult result;
    const int status = solver->solve(*fixed, *motion, bodies, *suspension, *material, scale, rows,
        initial_jacobian ? &seed : nullptr, state, final, result,
        {.polish = polish != 0, .broyden = use_updates != 0});
    std::copy_n(result.errors, 3, errors);
    if (status != 0) return status;
    std::copy(state.begin(), state.end(), values);
    meta[0] = result.iterations;
    meta[1] = result.has_jacobian;
    if (result.has_jacobian) std::copy(final.begin(), final.end(), final_jacobian);
    return 0;
}

extern "C" __declspec(dllexport) int fast_audit(
    JointSolver* solver, const UnsprungFixed* fixed, const MotionConfig* motion, const int* bodies,
    const LabNormalParameters* suspension, const Material* material, const double* scale, const double* rows,
    const double* values, fast_solver::KernelAudit* audit) {
    State state;
    std::copy_n(values, state.size(), state.begin());
    return solver->audit(*fixed, *motion, bodies, *suspension, *material, scale, rows, state, *audit);
}

extern "C" __declspec(dllexport) int fast_evaluate(
    JointSolver* solver, const UnsprungFixed* fixed, const MotionConfig* motion, const int* bodies,
    const LabNormalParameters* suspension, const Material* material, const double* values, double* residual) {
    State state, value;
    std::copy_n(values, state.size(), state.begin());
    if (!solver->residual(*fixed, *motion, bodies, *suspension, *material, state, value)) return 0;
    std::copy(value.begin(), value.end(), residual);
    return 1;
}

extern "C" __declspec(dllexport) int fast_mechanics(
    double body_mass, const double* wheel_mass, const double arms[4][3], const double* inertia,
    const double* rotation, const double* displacement, const double* velocity, fast_solver::Mechanics* output) {
    return fast_solver::fast_assemble_mechanics(body_mass, wheel_mass, arms, inertia, rotation, displacement, velocity, output);
}
