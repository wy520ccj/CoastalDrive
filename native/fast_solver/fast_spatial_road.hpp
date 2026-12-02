#pragma once

#include "fast_profile.hpp"

#include "physics/contact_surface.hpp"
#include <algorithm>
#include <span>
#include <stdexcept>
#include <vector>

namespace fast_solver {

struct SlabHint {
    int index = -1;
};

struct ContactAudit {
    std::uint64_t queries = 0;
    std::uint64_t mismatches = 0;
};

struct RoadWorkspace {
    std::array<ContactMemo, 512> memo{};
    std::array<SlabHint, 8> slabs{};
    BoxAxisCache axes{};
};

class SpatialRoadIndex {
public:
    using CustomQueryFn = Hit (*)(const void* ctx, const double* center, const double* axis, const Tire& tire, int lane);

    SpatialRoadIndex(CustomQueryFn fn, const void* ctx)
        : custom_query_(fn), custom_ctx_(ctx) {}

    SpatialRoadIndex(std::span<const Surface> surfaces, const Tire& tire, double width = 0.5)
        : surfaces_(surfaces.begin(), surfaces.end()) {
        const double limit = tire.limit;
        if (!std::isfinite(limit) || limit < 0. || !std::isfinite(width) || width <= 0.)
            throw std::invalid_argument("invalid road grid width or contact limit");

        double lower = INFINITY, upper = -INFINITY;
        std::size_t boxes = 0;
        std::vector<std::array<double, 2>> intervals(surfaces_.size());
        for (int i = 0; i < static_cast<int>(surfaces_.size()); ++i) {
            const auto& surface = surfaces_[i];
            if (surface.type == 2.) {
                planes_.push_back(i);
            } else if (surface.type == 1.) {
                auto& [first, last] = intervals[i];
                first = surface.bounds[1] - limit;
                last = surface.bounds[4] + limit;
                if (first == -INFINITY || last == INFINITY) {
                    // Packets for isolated bumps may omit the world broad-phase bounds.
                    const double local[] = {-surface.translation[0], -surface.translation[1], -surface.translation[2]};
                    double center[3];
                    to_world(surface, local, center);
                    double reach = tire.radius + tire.width + limit;
                    for (int axis = 0; axis < 3; ++axis)
                        reach += fabs(surface.frame[axis][1]) * surface.shape[axis];
                    reach += 64. * DBL_EPSILON * (1. + fabs(center[1]) + reach);
                    if (first == -INFINITY) first = center[1] - reach;
                    if (last == INFINITY) last = center[1] + reach;
                }
                if (!std::isfinite(first) || !std::isfinite(last) || first > last ||
                    surface.bounds[1] > surface.bounds[4])
                    throw std::invalid_argument("invalid box Y bounds");
                lower = std::min(lower, first);
                upper = std::max(upper, last);
                ++boxes;
            } else {
                throw std::invalid_argument("unsupported road surface type");
            }
        }
        flat_plane_ = planes_.size()==1 && horizontal_plane(surfaces_[planes_[0]]);
        if (boxes == 0) return;
        origin_ = lower;
        end_ = upper;
        const double extent = upper - lower;
        if (!std::isfinite(extent)) throw std::invalid_argument("invalid road Y span");
        // Cap grid size for scenes with very large gaps between the boxes.
        width_ = std::max(width, extent / static_cast<double>(boxes * 8 + 1));
        cell_offsets_.resize(bucket(upper) + 2);
        for (std::size_t i = 0; i < surfaces_.size(); ++i) {
            if (surfaces_[i].type != 1.) continue;
            const auto first = bucket(intervals[i][0]), last = bucket(intervals[i][1]);
            for (auto cell = first; cell <= last; ++cell) ++cell_offsets_[cell + 1];
        }
        for (std::size_t i = 1; i < cell_offsets_.size(); ++i) cell_offsets_[i] += cell_offsets_[i - 1];
        cell_surfaces_.resize(cell_offsets_.back());
        auto next = cell_offsets_;
        for (int i = 0; i < static_cast<int>(surfaces_.size()); ++i) {
            const auto& surface = surfaces_[i];
            if (surface.type != 1.) continue;
            const auto first = bucket(intervals[i][0]), last = bucket(intervals[i][1]);
            for (auto cell = first; cell <= last; ++cell) cell_surfaces_[next[cell]++] = i;
        }
    }

    Hit query(const double* center, const double* axis, const Tire& tire,
              RoadWorkspace& work, int lane, ContactAudit* audit = nullptr) const {
        PhaseTimer timer(Phase::contact_query);
        if (custom_query_) {
            return custom_query_(custom_ctx_, center, axis, tire, lane);
        }
        if (flat_plane_ && cell_offsets_.empty() && !audit) {
            Hit hit{}, trial{};
            hit.surface=-1.;
            double limit=tire.limit;
            const int i=planes_[0];
            if(inside_road_bounds(surfaces_[i],center,limit))
                accept(i,from_horizontal_plane(surfaces_[i],center,axis,tire,trial),trial,tire.limit,hit,limit);
            return hit;
        }
        std::uint64_t key[6], hash = 0;
        std::memcpy(key, center, 3 * sizeof(double));
        std::memcpy(key + 3, axis, 3 * sizeof(double));
        for (auto word : key) {
            hash = (hash ^ word) * 0x9e3779b185ebca87ULL;
            hash ^= hash >> 29;
        }
        auto& memo = work.memo[hash % work.memo.size()];
        if (!memo.valid || std::memcmp(memo.key, key, sizeof(key)) != 0) {
            memo.hit = search(center, axis, tire, work.axes, work.slabs[lane]);
            std::memcpy(memo.key, key, sizeof(key));
            memo.valid = 1;
        }

        if (audit) {
            const Hit linear = scan(center, axis, tire, work.axes);
            ++audit->queries;
            audit->mismatches += std::memcmp(&memo.hit, &linear, sizeof(Hit)) != 0;
        }
        return memo.hit;
    }

    Hit scan(const double* center, const double* axis, const Tire& tire, BoxAxisCache& axes) const {
        Hit best{};
        best.surface = -1.;
        double limit = tire.limit;
        for (int i = 0; i < static_cast<int>(surfaces_.size()); ++i) {
            const auto& surface = surfaces_[i];
            if (!inside_road_bounds(surface, center, limit)) continue;
            Hit trial{};
            const int status=flat_plane_ && surface.type==2. ? from_horizontal_plane(surface,center,axis,tire,trial)
                : from_surface(surface,center,axis,tire,trial,axes,INFINITY,false);
            if (!accept(i, status,
                        trial, tire.limit, best, limit))
                break;
        }
        return best;
    }

private:
    std::size_t bucket(double y) const { return static_cast<std::size_t>((y - origin_) / width_); }

    std::span<const int> candidates(double y) const {
        if (cell_offsets_.empty() || !(y >= origin_ && y <= end_)) return {};
        const auto cell = bucket(y);
        return std::span(cell_surfaces_).subspan(cell_offsets_[cell], cell_offsets_[cell + 1] - cell_offsets_[cell]);
    }

    static bool accept(int index, int status, const Hit& trial, double tire_limit, Hit& best, double& limit) {
        if (status == 2) {
            best.surface = -2.;
            return false;
        }
        if (status == 1 && trial.distance <= tire_limit && trial.normal[2] >= .5 &&
            (best.surface < 0. || trial.distance < best.distance)) {
            best = trial;
            best.surface = index;
            limit = std::max(0., std::min(best.distance, tire_limit));
        }
        return true;
    }

    Hit search(const double* center, const double* axis, const Tire& tire, BoxAxisCache& axes,
               SlabHint& hint) const {
        const auto boxes = candidates(center[1]);
        Hit seed{};
        int seed_index = -1;
        if (hint.index >= 0 && inside_road_bounds(surfaces_[hint.index], center, tire.limit) &&
            from_surface(surfaces_[hint.index], center, axis, tire, seed, axes, INFINITY, true) == 1 &&
            seed.distance <= tire.limit && seed.normal[2] >= .5)
            seed_index = hint.index;

        Hit best{};
        best.surface = -1.;
        double limit = tire.limit;
        std::size_t plane = 0, box = 0;
        // Preserve source order for exact ties and for the incumbent-dependent AABB test.
        while (plane < planes_.size() || box < boxes.size()) {
            const int index = box == boxes.size() || (plane < planes_.size() && planes_[plane] < boxes[box])
                ? planes_[plane++] : boxes[box++];
            const auto& surface = surfaces_[index];
            if (!inside_road_bounds(surface, center, limit)) continue;
            double incumbent = INFINITY;
            if (surface.type == 1. && surface.shape[3] == 1.) {
                if (seed_index >= 0) incumbent = seed.distance;
                if (best.surface >= 0.) incumbent = std::min(incumbent, best.distance);
            }
            Hit trial{};
            int status = 1;
            if (index == seed_index) trial = seed;
            else if(flat_plane_ && surface.type==2.) status=from_horizontal_plane(surface,center,axis,tire,trial);
            else status = from_surface(surface, center, axis, tire, trial, axes, incumbent, true);
            if (!accept(index, status, trial, tire.limit, best, limit)) break;
        }
        const int index = static_cast<int>(best.surface);
        if (index >= 0 && surfaces_[index].type == 1. && surfaces_[index].shape[3] == 1.)
            hint.index = index;
        else
            hint.index = -1;
        return best;
    }

    std::vector<Surface> surfaces_;
    std::vector<int> planes_, cell_surfaces_;
    std::vector<std::size_t> cell_offsets_;
    bool flat_plane_=false;
    double origin_ = 0., end_ = 0., width_ = 0.5;
    CustomQueryFn custom_query_ = nullptr;
    const void* custom_ctx_ = nullptr;
};

}  // namespace fast_solver
