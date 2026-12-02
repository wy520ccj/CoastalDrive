#pragma once

#include "fast_rigid_body.hpp"
#include "physics/contact_surface.hpp"
#include <algorithm>
#include <cmath>
#include <cstdint>
#include <numbers>
#include <unordered_map>
#include <vector>

namespace fast_solver {

enum class GameRoadKind : int {
    Straight = 0,
    HighwayCurve = 1,
    PolylineOpen = 2,
    PolylineClosed = 3,
};

struct GameRoadPoint {
    double x, y, z, heading, grade;
};

struct GameRoadDesc {
    int kind;                  // GameRoadKind
    int seed;                  // HighwayCurve seed
    int hills;                 // HighwayCurve hills flag (0/1)
    int point_count;           // Polyline point count
    const GameRoadPoint* points;
    double asphalt_half_width; // 6.75 (endless/career) or 4.30 (coastal)
    double shoulder_half_width;// 8.50 (endless/career) or 6.40 (coastal)
    double rail_half_width;    // 7.88 (endless/career) or 5.88 (coastal)
};

struct GameRoadSample {
    double s = 0.;
    double lateral = 0.;
    double x = 0., y = 0., z = 0.;
    double heading = 0.; // degrees
    double grade = 0.;   // degrees
    double tangent[3] = {0., 1., 0.};
    double right[3] = {1., 0., 0.};
    double normal[3] = {0., 0., 1.};
    bool on_asphalt = true;
};

class GameRoad {
public:
    static constexpr double kDegToRad = std::numbers::pi / 180.;
    static constexpr double kRadToDeg = 180. / std::numbers::pi;
    static constexpr int kCellLength = 1000;

    explicit GameRoad(const GameRoadDesc& desc)
        : kind_(static_cast<GameRoadKind>(desc.kind)),
          seed_(desc.seed),
          hills_(desc.hills != 0),
          asphalt_half_(desc.asphalt_half_width > 0. ? desc.asphalt_half_width : 6.75),
          shoulder_half_(desc.shoulder_half_width > 0. ? desc.shoulder_half_width : 8.5),
          rail_half_(desc.rail_half_width > 0. ? desc.rail_half_width : 7.88) {
        if (kind_ == GameRoadKind::HighwayCurve) {
            height_ = hills_ ? 12. : 0.;
            base_height_ = hills_ ? 16. : 0.;
            y_table_.resize(kCellLength + 1);
            y_table_[0] = 0.;
            double prev = forward_slope(0.);
            for (int s = 1; s <= kCellLength; ++s) {
                double cur = forward_slope(static_cast<double>(s) / kCellLength);
                y_table_[s] = y_table_[s - 1] + 0.5 * (prev + cur);
                prev = cur;
            }
            advance_ = y_table_.back();
        } else if (kind_ == GameRoadKind::PolylineOpen || kind_ == GameRoadKind::PolylineClosed) {
            if (desc.points && desc.point_count >= 2) {
                points_.assign(desc.points, desc.points + desc.point_count);
                build_polyline_index();
            }
        }
        flat_surface_ = make_horizontal_plane(0.);
    }

    GameRoadKind kind() const { return kind_; }
    double asphalt_half_width() const { return asphalt_half_; }
    double shoulder_half_width() const { return shoulder_half_; }
    double rail_half_width() const { return rail_half_; }
    double total_length() const { return total_length_; }
    double advance() const { return advance_; }

    double heading_at(double s) const {
        if (kind_ != GameRoadKind::HighwayCurve) return sample_at(s).heading;
        const double idx = std::floor(s / kCellLength);
        const double t = (s - idx * kCellLength) / kCellLength;
        const auto [side, hill] = curve_signs(static_cast<std::int64_t>(idx));
        const auto [dx, dy, dz] = curve_derivative(t, side, hill);
        return std::atan2(-dx, dy) * kRadToDeg;
    }

    GameRoadSample sample_at(double s, double lateral = 0.) const {
        GameRoadSample out{};
        out.s = s;
        out.lateral = lateral;
        if (kind_ == GameRoadKind::Straight) {
            out.x = lateral;
            out.y = s;
            out.z = 0.;
            out.heading = 0.;
            out.grade = 0.;
            fill_frame(out);
            out.on_asphalt = std::fabs(lateral) <= asphalt_half_;
            return out;
        }
        if (kind_ == GameRoadKind::HighwayCurve) {
            const double idx_d = std::floor(s / kCellLength);
            const std::int64_t idx = static_cast<std::int64_t>(idx_d);
            const double local = s - idx_d * kCellLength;
            const double t = local / kCellLength;
            const auto [side, hill] = curve_signs(idx);
            const double b = curve_bump(t);
            const double cx = side * 60. * b;
            const double cz = base_height_ + hill * height_ * b;
            int row = static_cast<int>(local);
            if (row < 0) row = 0;
            if (row >= kCellLength) row = kCellLength - 1;
            const double frac = local - row;
            const double cy = idx_d * advance_ + y_table_[row] * (1. - frac) + y_table_[row + 1] * frac;
            const auto [dx, dy, dz] = curve_derivative(t, side, hill);
            const double horiz = std::hypot(dx, dy);
            out.x = cx + lateral * dy / horiz;
            out.y = cy - lateral * dx / horiz;
            out.z = cz;
            out.heading = std::atan2(-dx, dy) * kRadToDeg;
            out.grade = std::atan2(dz, horiz) * kRadToDeg;
            fill_frame(out);
            out.on_asphalt = std::fabs(lateral) <= asphalt_half_;
            return out;
        }
        if (kind_ == GameRoadKind::PolylineOpen && points_.size() >= 2) {
            const double len = static_cast<double>(points_.size() - 1);
            double cx, cy, cz, h, g;
            if (s < 0. || s > len) {
                const auto& p = (s < 0.) ? points_.front() : points_.back();
                const double extra = (s < 0.) ? s : (s - len);
                const double a = p.heading * kDegToRad;
                cx = p.x - extra * std::sin(a);
                cy = p.y + extra * std::cos(a);
                cz = p.z;
                h = p.heading;
                g = 0.;
            } else {
                const int i = std::min(static_cast<int>(s), static_cast<int>(points_.size()) - 2);
                const double t = s - i;
                const auto& a = points_[i];
                const auto& b = points_[i + 1];
                cx = a.x + (b.x - a.x) * t;
                cy = a.y + (b.y - a.y) * t;
                cz = a.z + (b.z - a.z) * t;
                h = blend_angle(a.heading, b.heading, t);
                g = a.grade + (b.grade - a.grade) * t;
            }
            const double rad = h * kDegToRad;
            out.x = cx + lateral * std::cos(rad);
            out.y = cy + lateral * std::sin(rad);
            out.z = cz;
            out.heading = h;
            out.grade = g;
            fill_frame(out);
            out.on_asphalt = std::fabs(lateral) <= asphalt_half_;
            return out;
        }
        if (kind_ == GameRoadKind::PolylineClosed && points_.size() >= 2) {
            double sw = std::fmod(s, total_length_);
            if (sw < 0.) sw += total_length_;
            auto it = std::upper_bound(cum_s_.begin(), cum_s_.end(), sw);
            int i = static_cast<int>(it - cum_s_.begin()) - 1;
            const int n = static_cast<int>(points_.size());
            if (i < 0) i = 0;
            if (i >= n) i = n - 1;
            const double seg_l = seg_len_[i];
            const double t = seg_l > 0. ? std::clamp((sw - cum_s_[i]) / seg_l, 0., 1.) : 0.;
            const auto& a = points_[i];
            const auto& b = points_[(i + 1) % n];
            const double cx = a.x + (b.x - a.x) * t;
            const double cy = a.y + (b.y - a.y) * t;
            const double cz = a.z + (b.z - a.z) * t;
            const double h = blend_angle(a.heading, b.heading, t);
            const double g = a.grade + (b.grade - a.grade) * t;
            const double rad = h * kDegToRad;
            out.s = sw;
            out.x = cx + lateral * std::cos(rad);
            out.y = cy + lateral * std::sin(rad);
            out.z = cz;
            out.heading = h;
            out.grade = g;
            fill_frame(out);
            out.on_asphalt = std::fabs(lateral) <= asphalt_half_;
            return out;
        }
        fill_frame(out);
        return out;
    }

    GameRoadSample project(double x, double y) const {
        if (kind_ == GameRoadKind::Straight) {
            return sample_at(y, x);
        }
        if (kind_ == GameRoadKind::HighwayCurve) {
            double s = distance_at_y(y);
            for (int iter = 0; iter < 8; ++iter) {
                const auto p = sample_at(s, 0.);
                const double gr = p.grade * kDegToRad;
                const double tx = -p.right[1], ty = p.right[0];
                const double cg = std::max(0.25, std::cos(gr));
                const double corr = ((x - p.x) * tx + (y - p.y) * ty) / cg;
                s += corr;
                if (std::fabs(corr) < 1e-8) break;
            }
            const auto p = sample_at(s, 0.);
            const double lat = (x - p.x) * p.right[0] + (y - p.y) * p.right[1];
            return sample_at(s, lat);
        }
        if (kind_ == GameRoadKind::PolylineOpen && points_.size() >= 2) {
            return project_polyline_open(x, y);
        }
        if (kind_ == GameRoadKind::PolylineClosed && points_.size() >= 2) {
            return project_polyline_closed(x, y);
        }
        return sample_at(y, x);
    }

    // 热启动 O(1) 投影：已知上拍弧长 s_hint 时，1–2 次切线牛顿步即可精确收敛，避免重复全局搜索
    GameRoadSample project_near(double x, double y, double s_hint) const {
        if (kind_ == GameRoadKind::Straight) {
            return sample_at(y, x);
        }
        if (kind_ == GameRoadKind::HighwayCurve) {
            double s = s_hint;
            GameRoadSample p = sample_at(s, 0.);
            for (int iter = 0; iter < 3; ++iter) {
                const double gr = p.grade * kDegToRad;
                const double tx = -p.right[1], ty = p.right[0];
                const double cg = std::max(0.25, std::cos(gr));
                const double corr = ((x - p.x) * tx + (y - p.y) * ty) / cg;
                if (std::fabs(corr) > 40.0) return project(x, y);
                s += corr;
                p = sample_at(s, 0.);
                if (std::fabs(corr) < 1e-4) break;
            }
            const double lat = (x - p.x) * p.right[0] + (y - p.y) * p.right[1];
            // 直接复用中心点样本拼出带横向偏移的结果，省去一次额外 sample_at！
            p.lateral = lat;
            p.x += lat * p.right[0];
            p.y += lat * p.right[1];
            p.on_asphalt = std::fabs(lat) <= asphalt_half_;
            return p;
        }
        return project(x, y);
    }

    void update_wheel_planes(const double centers[4][3], bool out_asphalt[4]) const {
        if (kind_ == GameRoadKind::Straight) {
            for (int i = 0; i < 4; ++i) {
                wheel_planes_[i] = flat_surface_;
                out_asphalt[i] = std::fabs(centers[i][0]) <= asphalt_half_;
            }
            wheel_planes_ready_ = true;
            return;
        }
        for (int i = 0; i < 4; ++i) {
            const GameRoadSample s = has_wheel_s_hint_
                ? project_near(centers[i][0], centers[i][1], wheel_s_hint_[i])
                : project(centers[i][0], centers[i][1]);
            wheel_s_hint_[i] = s.s;
            out_asphalt[i] = s.on_asphalt;
            double z_ground = s.z;
            if (std::fabs(s.lateral) > shoulder_half_) {
                const double over = std::min(1.0, (std::fabs(s.lateral) - shoulder_half_) / 0.8);
                z_ground -= 0.32 * over;
            }
            Surface plane{};
            plane.type = 2.;
            plane.frame[0][0] = plane.frame[1][1] = plane.frame[2][2] = 1.;
            plane.bounds[0] = plane.bounds[1] = plane.bounds[2] = -INFINITY;
            plane.bounds[3] = plane.bounds[4] = plane.bounds[5] = INFINITY;
            const double nx = s.normal[0], ny = s.normal[1], nz = s.normal[2];
            plane.shape[0] = nx;
            plane.shape[1] = ny;
            plane.shape[2] = nz;
            plane.shape[3] = nx * centers[i][0] + ny * centers[i][1] + nz * z_ground;
            plane.shape[4] = nx;
            plane.shape[5] = ny;
            plane.shape[6] = nz;
            plane.shape[7] = 0.;
            wheel_planes_[i] = plane;
        }
        wheel_planes_ready_ = true;
        has_wheel_s_hint_ = true;
    }

    Hit wheel_contact(const double center[3], const double axis[3], const Tire& tire, int lane = -1) const {
        Hit hit{};
        hit.surface = -1.;
        if (kind_ == GameRoadKind::Straight) {
            Hit trial{};
            const int status = from_horizontal_plane(flat_surface_, center, axis, tire, trial);
            if (status == 1 && trial.distance <= tire.limit && trial.normal[2] >= 0.5) {
                hit = trial;
                hit.surface = 0.;
            }
            return hit;
        }
        Surface plane{};
        if (wheel_planes_ready_ && lane >= 0) {
            plane = wheel_planes_[lane & 3];
        } else {
            const GameRoadSample s = project(center[0], center[1]);
            double z_ground = s.z;
            if (std::fabs(s.lateral) > shoulder_half_) {
                const double over = std::min(1.0, (std::fabs(s.lateral) - shoulder_half_) / 0.8);
                z_ground -= 0.32 * over;
            }
            plane.type = 2.;
            plane.frame[0][0] = plane.frame[1][1] = plane.frame[2][2] = 1.;
            plane.bounds[0] = plane.bounds[1] = plane.bounds[2] = -INFINITY;
            plane.bounds[3] = plane.bounds[4] = plane.bounds[5] = INFINITY;
            const double nx = s.normal[0], ny = s.normal[1], nz = s.normal[2];
            plane.shape[0] = nx;
            plane.shape[1] = ny;
            plane.shape[2] = nz;
            plane.shape[3] = nx * center[0] + ny * center[1] + nz * z_ground;
            plane.shape[4] = nx;
            plane.shape[5] = ny;
            plane.shape[6] = nz;
            plane.shape[7] = 0.;
        }

        Hit trial{};
        const int status = from_plane(plane, center, axis, tire, trial);
        if (status == 1 && trial.distance <= tire.limit && trial.normal[2] >= 0.5) {
            hit = trial;
            hit.surface = 0.;
        }
        return hit;
    }

    static Hit contact_trampoline(const void* ctx, const double* center, const double* axis, const Tire& tire, int lane) {
        return static_cast<const GameRoad*>(ctx)->wheel_contact(center, axis, tire, lane);
    }

private:
    static std::uint64_t mix64(std::uint64_t v) {
        v ^= v >> 30;
        v *= 0xBF58476D1CE4E5B9ULL;
        v ^= v >> 27;
        v *= 0x94D049BB133111EBULL;
        return v ^ (v >> 31);
    }

    static double curve_bump(double t) {
        const double u = t * (1. - t);
        return 64. * u * u * u;
    }

    static double curve_slope(double t) {
        const double u = t * (1. - t);
        return 192. * u * u * (1. - 2. * t) / kCellLength;
    }

    Vec3 curve_derivative(double t, double side, double hill) const {
        const double d = curve_slope(t);
        const double dx = side * 60. * d;
        const double dz = hill * height_ * d;
        const double dy = std::sqrt(std::max(1e-12, 1. - dx * dx - dz * dz));
        return {dx, dy, dz};
    }

    double forward_slope(double t) const {
        const double d = curve_slope(t);
        return std::sqrt(std::max(1e-12, 1. - (60. * d) * (60. * d) - (height_ * d) * (height_ * d)));
    }

    std::pair<double, double> curve_signs(std::int64_t index) const {
        const std::uint64_t seed_u = static_cast<std::uint64_t>(static_cast<std::int64_t>(seed_));
        const std::uint64_t idx_u = static_cast<std::uint64_t>(index);
        const std::uint64_t bits = mix64(seed_u ^ mix64(idx_u));
        return {(bits & 1ULL) ? -1. : 1., (bits & 2ULL) ? -1. : 1.};
    }

    double distance_at_y(double y) const {
        const double idx_d = std::floor(y / advance_);
        const double local_y = y - idx_d * advance_;
        auto it = std::upper_bound(y_table_.begin(), y_table_.end(), local_y);
        int row = static_cast<int>(it - y_table_.begin()) - 1;
        if (row < 0) row = 0;
        if (row >= kCellLength) row = kCellLength - 1;
        const double y0 = y_table_[row];
        const double dy = y_table_[row + 1] - y0;
        const double frac = dy > 0. ? (local_y - y0) / dy : 0.;
        return idx_d * kCellLength + row + frac;
    }

    static double blend_angle(double a, double b, double t) {
        double d = std::fmod(b - a + 180., 360.);
        if (d < 0.) d += 360.;
        return a + (d - 180.) * t;
    }

    static void fill_frame(GameRoadSample& s) {
        const double h = s.heading * kDegToRad;
        const double g = s.grade * kDegToRad;
        const double sh = std::sin(h), ch = std::cos(h);
        const double sg = std::sin(g), cg = std::cos(g);
        s.tangent[0] = -sh * cg;
        s.tangent[1] = ch * cg;
        s.tangent[2] = sg;
        s.right[0] = ch;
        s.right[1] = sh;
        s.right[2] = 0.;
        s.normal[0] = sh * sg;
        s.normal[1] = -ch * sg;
        s.normal[2] = cg;
    }

    static Surface make_horizontal_plane(double z) {
        Surface surface{};
        surface.type = 2.;
        for (int i = 0; i < 3; ++i) {
            surface.frame[i][i] = 1.;
            surface.bounds[i] = -INFINITY;
            surface.bounds[3 + i] = INFINITY;
        }
        surface.shape[2] = 1.;
        surface.shape[3] = z;
        surface.shape[6] = 1.;
        return surface;
    }

    static std::int64_t cell_key(int cx, int cy) {
        return (static_cast<std::int64_t>(cx) << 32) ^ static_cast<std::uint32_t>(cy);
    }

    void build_polyline_index() {
        grid_.clear();
        const int n = static_cast<int>(points_.size());
        const int stride = (kind_ == GameRoadKind::PolylineClosed) ? 2 : 8;
        for (int i = 0; i < n; i += stride) {
            const int cx = static_cast<int>(std::floor(points_[i].x / 32.));
            const int cy = static_cast<int>(std::floor(points_[i].y / 32.));
            grid_[cell_key(cx, cy)].push_back(i);
        }
        if (kind_ == GameRoadKind::PolylineOpen) {
            total_length_ = static_cast<double>(n - 1);
        } else {
            seg_len_.resize(n);
            cum_s_.resize(n + 1);
            cum_s_[0] = 0.;
            for (int i = 0; i < n; ++i) {
                const auto& a = points_[i];
                const auto& b = points_[(i + 1) % n];
                seg_len_[i] = std::hypot(b.x - a.x, b.y - a.y);
                cum_s_[i + 1] = cum_s_[i] + seg_len_[i];
            }
            total_length_ = cum_s_.back();
        }
    }

    GameRoadSample project_polyline_open(double x, double y) const {
        const int len = static_cast<int>(points_.size()) - 1;
        const int cx = static_cast<int>(std::floor(x / 32.));
        const int cy = static_cast<int>(std::floor(y / 32.));
        int nearest = -1;
        double best_coarse = INFINITY;
        for (int dx = -1; dx <= 1; ++dx) {
            for (int dy = -1; dy <= 1; ++dy) {
                auto it = grid_.find(cell_key(cx + dx, cy + dy));
                if (it == grid_.end()) continue;
                for (int idx : it->second) {
                    const double d2 = (points_[idx].x - x) * (points_[idx].x - x) +
                                      (points_[idx].y - y) * (points_[idx].y - y);
                    if (d2 < best_coarse) {
                        best_coarse = d2;
                        nearest = idx;
                    }
                }
            }
        }
        if (nearest < 0) {
            for (int idx = 0; idx <= len; idx += 8) {
                const double d2 = (points_[idx].x - x) * (points_[idx].x - x) +
                                  (points_[idx].y - y) * (points_[idx].y - y);
                if (d2 < best_coarse) {
                    best_coarse = d2;
                    nearest = idx;
                }
            }
        }
        double best = INFINITY, best_s = 0.;
        const int lo = std::max(0, nearest - 12);
        const int hi = std::min(len, nearest + 13);
        for (int i = lo; i < hi; ++i) {
            const auto& a = points_[i];
            const auto& b = points_[i + 1];
            const double dx = b.x - a.x, dy = b.y - a.y;
            const double denom = dx * dx + dy * dy;
            const double t = denom > 0. ? std::clamp(((x - a.x) * dx + (y - a.y) * dy) / denom, 0., 1.) : 0.;
            const double ex = x - a.x - t * dx, ey = y - a.y - t * dy;
            const double err = ex * ex + ey * ey;
            if (err < best) {
                best = err;
                best_s = i + t;
            }
        }
        // Tangent extensions beyond both ends (matching CareerCourse.project).
        for (int end_idx = 0; end_idx < 2; ++end_idx) {
            const auto& p = (end_idx == 0) ? points_.front() : points_.back();
            const double origin = (end_idx == 0) ? 0. : static_cast<double>(len);
            const double a = p.heading * kDegToRad;
            const double extra = -(x - p.x) * std::sin(a) + (y - p.y) * std::cos(a);
            if ((end_idx == 0 && extra < 0.) || (end_idx == 1 && extra > 0.)) {
                const double lat = (x - p.x) * std::cos(a) + (y - p.y) * std::sin(a);
                const double err = lat * lat;
                if (err < best) {
                    best = err;
                    best_s = origin + extra;
                }
            }
        }
        const auto center = sample_at(best_s, 0.);
        const double hr = center.heading * kDegToRad;
        const double lat = (x - center.x) * std::cos(hr) + (y - center.y) * std::sin(hr);
        return sample_at(best_s, lat);
    }

    GameRoadSample project_polyline_closed(double x, double y) const {
        const int n = static_cast<int>(points_.size());
        const int cx = static_cast<int>(std::floor(x / 32.));
        const int cy = static_cast<int>(std::floor(y / 32.));
        int nearest = -1;
        double best_coarse = INFINITY;
        for (int dx = -1; dx <= 1; ++dx) {
            for (int dy = -1; dy <= 1; ++dy) {
                auto it = grid_.find(cell_key(cx + dx, cy + dy));
                if (it == grid_.end()) continue;
                for (int idx : it->second) {
                    const double d2 = (points_[idx].x - x) * (points_[idx].x - x) +
                                      (points_[idx].y - y) * (points_[idx].y - y);
                    if (d2 < best_coarse) {
                        best_coarse = d2;
                        nearest = idx;
                    }
                }
            }
        }
        if (nearest < 0) {
            for (int idx = 0; idx < n; idx += 2) {
                const double d2 = (points_[idx].x - x) * (points_[idx].x - x) +
                                  (points_[idx].y - y) * (points_[idx].y - y);
                if (d2 < best_coarse) {
                    best_coarse = d2;
                    nearest = idx;
                }
            }
        }
        double best = INFINITY, best_s = 0.;
        for (int off = -8; off <= 8; ++off) {
            int i = (nearest + off) % n;
            if (i < 0) i += n;
            const auto& a = points_[i];
            const auto& b = points_[(i + 1) % n];
            const double dx = b.x - a.x, dy = b.y - a.y;
            const double denom = dx * dx + dy * dy;
            const double t = denom > 0. ? std::clamp(((x - a.x) * dx + (y - a.y) * dy) / denom, 0., 1.) : 0.;
            const double ex = x - a.x - t * dx, ey = y - a.y - t * dy;
            const double err = ex * ex + ey * ey;
            if (err < best) {
                best = err;
                best_s = cum_s_[i] + seg_len_[i] * t;
            }
        }
        const auto center = sample_at(best_s, 0.);
        const double hr = center.heading * kDegToRad;
        const double lat = (x - center.x) * std::cos(hr) + (y - center.y) * std::sin(hr);
        return sample_at(best_s, lat);
    }

    GameRoadKind kind_;
    int seed_ = 0;
    bool hills_ = false;
    double height_ = 0., base_height_ = 0., advance_ = 1000.;
    double asphalt_half_ = 6.75, shoulder_half_ = 8.5, rail_half_ = 7.88;
    double total_length_ = 0.;
    std::vector<double> y_table_;
    std::vector<GameRoadPoint> points_;
    std::vector<double> seg_len_, cum_s_;
    std::unordered_map<std::int64_t, std::vector<int>> grid_;
    Surface flat_surface_{};
    mutable Surface wheel_planes_[4]{};
    mutable bool wheel_planes_ready_ = false;
    mutable double wheel_s_hint_[4]{};
    mutable bool has_wheel_s_hint_ = false;
};

}  // namespace fast_solver
