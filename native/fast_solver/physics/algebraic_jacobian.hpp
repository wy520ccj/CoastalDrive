#pragma once

#include "joint_physics.hpp"
#include "../fast_linalg.hpp"

namespace fast_solver {

// Replacing a product keeps the full residual's left-to-right rounding.
template<int Size>
struct DotProbe {
    double products[Size], prefix[Size + 1];

    void prepare(const double* a, const double* b, int stride = 1) {
        prefix[0] = 0.;
        for (int i = 0; i < Size; ++i) {
            products[i] = a[i * stride] * b[i];
            prefix[i + 1] = prefix[i] + products[i];
        }
    }

    double value() const { return prefix[Size]; }

    double replace(int i, double product) const {
        if (product == products[i]) return value();
        double sum = prefix[i] + product;
        for (int j = i + 1; j < Size; ++j) sum += products[j];
        return sum;
    }
};

struct AlgebraicJacobian {
    const UnsprungFixed& w;
    const UnsprungConfiguration& g;
    const State& base;
    const State& residual;
    const UnsprungDetails& details;
    State probe;
    double gear_loss_transition;
    DotProbe<16> inertia[16], ports[10], down[3], engine, contact[4][2];
    DotProbe<10> torques[16];
    DotProbe<4> fx[16], fy[16];
    double normal[16]{}, inertial[3], rotor[3], wheel_moment[4][3]{};

    AlgebraicJacobian(const UnsprungFixed& fixed, const UnsprungConfiguration& geometry,
                      const State& state, const State& values, const UnsprungDetails& info, double loss_transition)
        : w(fixed), g(geometry), base(state), residual(values), details(info), probe(state),
          gear_loss_transition(loss_transition) {
        engine.prepare(w.engine, base.data());
        for (int i = 0; i < 3; ++i) {
            down[i].prepare(w.downstream[i], base.data());
            inertial[i] = inertia_torque(i, details.down[i]);
        }
        rotor_bias(details.down, rotor);
        for (int i = 0; i < 4; ++i) {
            contact[i][0].prepare(g.gx[i], base.data());
            contact[i][1].prepare(g.gy[i], base.data());
            if (w.body_gyro) moment(i, wheel_moment[i]);
        }
        for (int j = 0; j < 16; ++j) {
            inertia[j].prepare(w.inertia[j], base.data());
            torques[j].prepare(&w.ports[0][0] + j, base.data() + 24, 16);
            double gx[4], gy[4], x[4], y[4];
            for (int i = 0; i < 4; ++i) {
                normal[j] += g.gn[i][j] * g.normal[i];
                gx[i] = g.gx[i][j];
                gy[i] = g.gy[i][j];
                x[i] = base[16 + 2 * i];
                y[i] = base[17 + 2 * i];
            }
            fx[j].prepare(gx, x);
            fy[j].prepare(gy, y);
        }
        for (int i = 0; i < 10; ++i) ports[i].prepare(w.ports[i], base.data());
    }

    double inertia_torque(int i, double speed) const {
        return w.downstream_inertias[i] * (speed - w.old_down[i]) / w.dt;
    }

    void rotor_bias(const double speeds[3], double result[3]) const {
        double spin[3];
        for (int j = 0; j < 3; ++j) {
            double wheels = 0., downstream = 0.;
            for (int i = 0; i < 4; ++i) wheels += probe[12 + i] * w.axes[i][j];
            for (int i = 0; i < 3; ++i)
                downstream += (w.downstream_inertias[i] * speeds[i]) * w.downstream_axes[i][j];
            spin[j] = w.engine_inertia * probe[10] * w.engine_axis[j]
                    + w.shaft_inertia * probe[11] * w.shaft_axis[j] - w.wheel_inertia * wheels + downstream;
        }
        joint_cross(probe.data() + 3, spin, result);
    }

    void moment(int i, double result[3]) const {
        double force[3];
        for (int j = 0; j < 3; ++j) {
            force[j] = probe[16 + 2 * i] * g.gx[i][j] + probe[17 + 2 * i] * g.gy[i][j]
                     + g.normal[i] * g.gn[i][j] - g.suspension[i] * w.guides[i][j] + w.wheel_known[i][j];
        }
        joint_cross(w.arms[i], force, result);
    }

    void tire_rows(int i, double sx, double sy, double denominator, State& out) const {
        const double slip[] = {-sx, -sy};
        const double* p = g.parameters[i];
        UnsprungContact c;
        const int row = 16 + 2 * i;
        tire_contact_camber_values(probe.data() + row, g.previous[i], slip, denominator, w.rolling[i] != 0.,
            p[0], p[1], p[2], w.dt, w.stiffness, w.damping, w.shape, w.curvature, c.target, c.elastic, c.rate,
            c.patch, &c.kappa, nullptr, &c.mode, g.camber[i]);
        for (int j = 0; j < 2; ++j) out[row + j] = probe[row + j] - c.target[j];
    }

    double slip_denominator(double sx, double wheel_speed) const {
        double denominator = fabs(sx + wheel_speed);
        if (w.slip_speed > denominator) denominator = w.slip_speed;
        return denominator;
    }

    void evaluate(int column, double value, State& out) {
        const bool speed_probe = column < 16;
        const bool force_probe = column >= 16 && column < 24;
        const int force_wheel = force_probe ? (column - 16) / 2 : -1;
        const int torque = column - 24;
        probe[column] = value;

        double spin_bias[3], rolling[4], downstream_torques[3];
        std::copy_n(rotor, 3, spin_bias);
        std::copy_n(details.rolling, 4, rolling);
        std::copy_n(inertial, 3, downstream_torques);
        std::copy_n(residual.data() + 16, 18, out.data() + 16);
        if (speed_probe) {
            double speeds[3], port_speeds[10];
            for (int i = 0; i < 3; ++i) {
                speeds[i] = down[i].replace(column, w.downstream[i][column] * value);
                downstream_torques[i] = inertia_torque(i, speeds[i]);
            }
            rotor_bias(speeds, spin_bias);
            for (int i = 0; i < 4; ++i) {
                const double sx = (contact[i][0].replace(column, g.gx[i][column] * value)
                    + g.steering[i][0]) + g.guide[i][0];
                const double sy = (contact[i][1].replace(column, g.gy[i][column] * value)
                    + g.steering[i][1]) + g.guide[i][1];
                const double wheel_speed = g.radii[i] * probe[12 + i];
                if (column == 12 + i) {
                    const double absolute = fabs(wheel_speed);
                    const double radius_squared = g.radii[i] * g.radii[i];
                    rolling[i] = g.rolling[i] * g.normal[i] * radius_squared * value
                               / (absolute > w.rolling_speed ? absolute : w.rolling_speed);
                }
                if (column == 12 + i || sx != details.surface[i][0] || sy != details.surface[i][1])
                    tire_rows(i, sx, sy, slip_denominator(sx, wheel_speed), out);
            }
            for (int i = 0; i < 10; ++i)
                port_speeds[i] = ports[i].replace(column, w.ports[i][column] * value);
            unsprung_ports(&w, probe.data() + 24, port_speeds, downstream_torques, out.data() + 24, gear_loss_transition);
        } else if (force_probe) {
            const int i = force_wheel;
            const double sx = details.surface[i][0], sy = details.surface[i][1];
            tire_rows(i, sx, sy, slip_denominator(sx, g.radii[i] * probe[12 + i]), out);
        } else if (torque == 0) {
            out[column] = value - lab_joint_clip(value + details.speed[0] / (w.dt * w.response[0]), -w.clutch, w.clutch);
        } else if (torque < 3 || torque >= 7) {
            // Gear and axle-bias limits couple driveline torque ports.
            unsprung_ports(&w, probe.data() + 24, details.speed, inertial, out.data() + 24, gear_loss_transition);
        } else {
            const double cap = w.brakes[torque - 3];
            out[column] = value - lab_joint_array_clip(value + details.speed[torque] / (w.dt * w.response[torque]), -cap, cap);
        }

        double wheel_sum[3]{}, body_torque[3];
        if (w.body_gyro) {
            for (int i = 0; i < 4; ++i) {
                double changed[3];
                const double* contribution = wheel_moment[i];
                if (i == force_wheel) {
                    moment(i, changed);
                    contribution = changed;
                }
                for (int j = 0; j < 3; ++j) wheel_sum[j] += contribution[j];
            }
        }
        const double drag = w.engine_drag * (speed_probe ? engine.replace(column, w.engine[column] * value) : engine.value());
        for (int j = 0; j < 16; ++j) {
            const double x = force_probe && column % 2 == 0
                ? fx[j].replace(force_wheel, g.gx[force_wheel][j] * value) : fx[j].value();
            const double y = force_probe && column % 2 != 0
                ? fy[j].replace(force_wheel, g.gy[force_wheel][j] * value) : fy[j].value();
            const double turn = torque >= 0 ? torques[j].replace(torque, w.ports[torque][j] * value) : torques[j].value();
            const double suspension = j >= 6 && j < 10 ? g.suspension[j - 6] : 0.;
            double reaction = w.known[j] + w.engine_torque * w.engine[j] - drag * w.engine[j];
            reaction = (((reaction - suspension) + normal[j]) + x) + y - turn;
            if (j >= 12) reaction -= rolling[j - 12];
            const bool angular = j >= 3 && j < 6;
            const double bias = angular ? spin_bias[j - 3] : 0.;
            if (angular && w.body_gyro) body_torque[j - 3] = reaction - bias - wheel_sum[j - 3];
            const double momentum = speed_probe ? inertia[j].replace(column, w.inertia[j][column] * value) : inertia[j].value();
            out[j] = (momentum - w.momentum[j]) - w.dt * (reaction - bias);
        }
        if (w.body_gyro) {
            double gyro[3];
            unsprung_gyro_impulse(&w, body_torque, gyro);
            for (int j = 0; j < 3; ++j) out[3 + j] -= gyro[j];
        }
        probe[column] = base[column];
    }
};

}  // namespace fast_solver
