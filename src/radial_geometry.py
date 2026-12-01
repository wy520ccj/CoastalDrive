"""唯一世界静态道路的连续有符号接触；轮心/轮轴可为共同求解的试探末构型。"""

import sys
from dataclasses import dataclass
from functools import cached_property
from itertools import product
from math import fma, hypot

import numpy as np
from panda3d.core import BitMask32
from radial_contact_kernels import signed_distance
from wheel_contact_kernels import (
    radial_box_bounds,
    radial_contact_frames,
    radial_plane_values,
    radial_query_hits,
)

from box_radial_geometry import box_section
from suspension_contacts import StaticSupportShapes, static_support_shapes
from unsprung_body import quaternion_rotation
from unsprung_dynamics import small_norm
from wheel_envelope import cylinder_support


@dataclass(frozen=True)
class UnsprungGeometry:
    hits: tuple
    deflection: np.ndarray
    offsets: np.ndarray
    normals: np.ndarray
    tangents: np.ndarray
    laterals: np.ndarray
    normal_offsets: np.ndarray


@dataclass(frozen=True)
class RadialHit:
    node: object
    point: tuple
    normal: tuple
    plane: tuple | None


def _cached_plane(surface,centers,axes,config,keys,cache):
    values = [cache.get(key) for key in keys]
    missing = [i for i,value in enumerate(values) if value is None]
    if len(missing)==len(keys):
        # 全缺失保留原批量与矩阵布局；部分缺失只用原行视图，不压紧或重排。
        computed = surface.query_plane(centers,axes,config)
    else:
        computed = [surface.query_plane(centers[i:i+1],axes[i:i+1],config)[0] for i in missing]
    for index,value in zip(missing,computed,strict=True):
        cache[keys[index]] = values[index] = value
    return tuple(values)


@dataclass(frozen=True)
class RadialSurface:
    body: object
    frame: np.ndarray
    translation: np.ndarray
    vertices: tuple
    plane: tuple | None
    triangles: object
    margin: float
    half: tuple = ()

    @cached_property
    def plane_frame(self):
        """本子步只读平面的常量项；矩阵运算保留原布局和舍入。"""
        local_normal = np.asarray(self.plane[0])
        normal = self.frame.T@local_normal
        normal /= small_norm(normal)
        plane = tuple(normal),float(self.plane[1]-np.dot(self.plane[0],self.translation))
        return local_normal,normal,plane

    def query_plane(self, centers, axes, config):
        local_normal,normal,plane = self.plane_frame
        count = len(centers)
        local_centers = np.asarray([self.frame@center+self.translation for center in centers])
        local_axes = np.asarray([self.frame@axis for axis in axes])
        distances,point_inputs = np.empty(count),np.empty((count,3))
        radial_plane_values((local_centers,local_axes,local_normal,self.translation),
            (distances,point_inputs),count,config.wheel_radius,config.wheel_width/2,
            config.wheel_shoulder_radius,config.wheel_crown_height,self.plane[1])
        return tuple((float(distance),normal,self.frame.T@point,plane)
                     for distance,point in zip(distances,point_inputs))

    def query(self, center, axis, config):
        if self.plane is not None:
            yield from self.query_plane((center,),(axis,),config)
            return
        local_center,local_axis = self.frame@center+self.translation,self.frame@axis
        section = None
        if self.half and self.margin==0.:
            half,gap = np.asarray(self.half,dtype=float),np.empty(3)
            radial_box_bounds((local_center,local_axis,half),(gap,),config.wheel_radius,config.wheel_width/2,
                config.wheel_shoulder_radius,config.wheel_crown_height)
            if small_norm(gap)>config.wheel_radius+config.suspension_travel:
                return
            section = box_section(local_center,local_axis,self.half,config)
        vertices = (self.vertices,)
        if self.triangles is not None:
            padding = (config.wheel_radius+config.wheel_width/2+self.margin,)*3
            vertices = self.triangles.candidates(tuple(local_center),tuple(local_center),padding)
        results = ([section] if section is not None else [(*signed_distance(tuple(local_center),tuple(local_axis),points,
            config.wheel_radius,config.wheel_width,config.wheel_shoulder_radius,
            config.wheel_crown_height,self.margin),None) for points in vertices])
        for distance,normal,_wheel,point,plane in results:
            if self.half and self.margin==0. and section is None:
                # 一般凸体结果仅在面内部核对解析平面；棱的全局证明由剖面算法完成。
                half = np.asarray(self.half)
                tolerance = 16*np.finfo(float).eps*max(1.,max(half),max(abs(np.asarray(point))))
                boundary = np.abs(np.abs(point)-half)<=tolerance
                if np.count_nonzero(boundary)==1:
                    index = int(np.flatnonzero(boundary)[0])
                    exact_normal = np.zeros(3)
                    exact_normal[index] = np.copysign(1.,point[index])
                    lower = np.asarray(cylinder_support(tuple(-exact_normal),tuple(local_axis),config.wheel_radius,
                        config.wheel_width/2,config.wheel_shoulder_radius,config.wheel_crown_height))
                    exact_distance = np.dot(exact_normal,local_center+lower)-half[index]
                    exact_point = local_center+lower-exact_distance*exact_normal
                    if all(abs(exact_point[j])<half[j]-tolerance for j in range(3) if j!=index):
                        distance,normal,point = float(exact_distance),exact_normal,exact_point
                        plane = tuple(exact_normal),float(half[index])
            normal = self.frame.T@normal
            normal /= small_norm(normal)
            world_plane = None if plane is None else (tuple(normal),float(plane[1]-np.dot(plane[0],self.translation)))
            yield distance,normal,self.frame.T@(np.asarray(point)-self.translation),world_plane


def _numpy_matvec_matches_box_kernel():
    if sys.platform != "win32":
        return False
    matrix = np.array(((.392, 2.6, -.43292), (-.1293181, .48792, .7382), (-.847, -.253, .992)))
    vector = (1.89237, 2.011832, -1.136)
    matches_column = matrix.T @ vector
    matches_row = matrix @ vector
    expected_col = []
    expected_row = []
    for j in range(3):
        a, b, c = map(float, matrix[j])
        expected_row.append(fma(c, vector[2], fma(a, vector[0], b * vector[1])))
        a, b, c = map(float, matrix[:, j])
        expected_col.append((a * vector[0] + b * vector[1]) + c * vector[2])
    return tuple(matches_column) == tuple(expected_col) and tuple(matches_row) == tuple(expected_row)


_NATIVE_BOX_MATVEC = _numpy_matvec_matches_box_kernel()


def _supported_radial_frame(road, part, body_pose, shape_pose):
    _inverse, _frame, _translation, half, margin, plane, triangles, _bounds = part
    body_rotation = quaternion_rotation(body_pose.getQuat())
    rotation = body_rotation @ quaternion_rotation(shape_pose.getQuat())
    position = np.asarray(tuple(body_pose.getPos())) + body_rotation @ np.asarray(tuple(shape_pose.getPos()))
    frame, translation = rotation.T, -rotation.T @ position
    vertices = tuple(product(*((-h,h) for h in half))) if half else ()
    frame.flags.writeable = translation.flags.writeable = position.flags.writeable = False
    surface = RadialSurface(road, frame, translation, vertices, plane, triangles, margin, half)
    extent = np.abs(rotation) @ half if half and not margin else None
    return surface, position, extent


class RadialRoads:
    """当前子步真实静态几何的只读描述，不拥有另一套物体或积分状态。"""

    box_bounds = None

    def __init__(self, world, body, config, static_shapes=None):
        groups = (static_support_shapes(world,body,BitMask32.bit(0),packet_cache={})
                  if static_shapes is None else static_shapes)
        car_y = float(body.getTransform().getPos().y)
        max_reach = config.wheelbase + config.wheel_radius + config.suspension_travel + 1.0
        surfaces, bounds = [], []
        radial_frames = groups.radial_frames if isinstance(groups, StaticSupportShapes) else None
        has_bounds = False
        # 把板元真实世界包围盒扩张为可容纳轮胎包围球的轮心区间。
        reach = hypot(config.wheel_radius, config.wheel_width / 2)
        rounding = 64 * np.finfo(float).eps
        for road,supported,parts in groups:
            y_span = road.getPythonTag("y_span")
            if y_span is not None and (car_y + max_reach < y_span[0] or car_y - max_reach > y_span[1]):
                continue
            body_pose = road.getTransform() if supported else None
            for index,part in enumerate(parts):
                _inverse,_frame,_translation,half,margin,plane,triangles,_bounds = part
                extent = None
                if supported:
                    shape_pose = road.getShapeTransform(index)
                    cached = radial_frames.get(id(part)) if radial_frames is not None else None
                    if cached is None or cached[0] != body_pose or cached[1] != shape_pose:
                        surface, position, local_extent = _supported_radial_frame(road, part, body_pose, shape_pose)
                        if radial_frames is not None:
                            radial_frames[id(part)] = body_pose, shape_pose, surface, position, local_extent
                    else:
                        surface, position, local_extent = cached[2:]
                    surfaces.append(surface)
                    if y_span is not None and half and margin==0. and plane is None and triangles is None:
                        extent = local_extent + (reach + rounding * (np.abs(position) + local_extent + reach + 1.))
                        bounds.append(tuple(position - extent) + tuple(position + extent))
                        has_bounds = True
                elif isinstance(groups,StaticSupportShapes) and road in groups.hulls:
                    hull = groups.hull_parts[id(part)]
                    rotation_body = quaternion_rotation(hull.body_pose[3:])
                    rotation = rotation_body@quaternion_rotation(hull.shape_pose[3:])
                    position = np.asarray(hull.body_pose[:3])+rotation_body@hull.shape_pose[:3]
                    surfaces.append(RadialSurface(road,rotation.T,-rotation.T@position,
                        hull.vertices,None,None,hull.margin))
                else:
                    raise ValueError(f"独立轮心有符号接触尚不支持该静态形状：{road.getName()}")
                if extent is None:
                    bounds.append((float("-inf"),) * 3 + (float("inf"),) * 3)
        self.surfaces,self.config = tuple(surfaces),config
        self.box_bounds = np.asarray(bounds) if has_bounds else None

    @cached_property
    def native_boxes(self):
        return np.asarray(tuple(
            (*surface.frame.flat, *surface.translation, *surface.half)
            if surface.half and surface.margin == 0. and surface.plane is None and surface.triangles is None
            and surface.frame.flags.f_contiguous and surface.frame.dtype == np.float64
            else (0.,) * 15
            for surface in self.surfaces
        ))

    def query(self, centers, up, axes, *, surface_cache=None):
        """缓存仅供持有本描述/配置的有限接触对象使用，下一子步必须重建。"""
        config = self.config
        centers,up,axes = map(np.asarray,(centers,up,axes))
        count = len(centers)
        if surface_cache is None:
            keys = None
            planes = tuple(surface.query_plane(centers,axes,config) if surface.plane is not None else None
                           for surface in self.surfaces)
        else:
            layout = centers.dtype.str,centers.shape[1:],centers.strides[1:],axes.dtype.str,axes.shape[1:],axes.strides[1:]
            keys = tuple((layout,center.tobytes(),axis.tobytes()) for center,axis in zip(centers,axes,strict=True))
            planes = tuple(_cached_plane(surface,centers,axes,config,keys,cache) if surface.plane is not None else None
                           for surface,cache in zip(self.surfaces,surface_cache,strict=True))
        touch,distances = np.zeros(count),np.zeros(count)
        points,hit_normals = np.zeros((count,3)),np.zeros((count,3))
        # 旧检查点和独立几何描述可以只提供 surfaces。
        bounds = getattr(self, "box_bounds", None) if centers.dtype == np.float64 else None
        use_native_boxes = (
            _NATIVE_BOX_MATVEC and bounds is not None and axes.dtype == np.float64
            and centers.flags.c_contiguous and axes.flags.c_contiguous
        )
        boxes = self.native_boxes if use_native_boxes else None
        tire = (config.wheel_radius, config.wheel_width / 2, config.wheel_shoulder_radius, config.wheel_crown_height)
        hits = radial_query_hits((self.surfaces,planes,centers,axes,keys,surface_cache,config,RadialHit,
                                  config.wheel_radius+config.suspension_travel),
                                 (touch,distances,points,hit_normals),count,bounds,boxes,tire)
        delta = np.empty(count)
        offsets,normals,tangents,laterals,normal_offsets = (np.empty((count,3)) for _ in range(5))
        radial_contact_frames((centers,axes,up,touch,distances,points,hit_normals),
            (delta,offsets,normals,tangents,laterals,normal_offsets),count,
            config.wheel_radius,config.wheel_width/2,config.wheel_shoulder_radius,
            config.wheel_crown_height,config.suspension_travel)
        return UnsprungGeometry(tuple(hits),delta,offsets,normals,tangents,laterals,normal_offsets)
