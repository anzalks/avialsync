"""Headless calibration re-resolution and cross-frame interaction helpers for props."""

from __future__ import annotations

import dataclasses
import math
from collections.abc import Mapping

import numpy as np

from avialsync.core import arena_props as _ap
from avialsync.core import ladder_support as _ls
from avialsync.core import roi_calibration as _rc
from avialsync.core.arena_shapes import unit_scale
from avialsync.core.belt_rollers import rollers_from_corners
from avialsync.core.calibration import CameraModel
from avialsync.core.errors import PropModelError
from avialsync.core.physical_props import (
    BallProp,
    BeltProp,
    BeltTrack,
    Ladder,
    PhysicalProp,
    Point3,
)
from avialsync.core.roi_calibration import PhysicalROICalibration
from avialsync.core.wheel import Wheel, camera_centre

__all__ = [
    "convert_length_units",
    "map_1cam_prop_to_physical",
    "project_3d_points_to_camera",
    "ray_plane_arena_uv",
    "resolve_with_calibration",
    "sample_2d_prop_locus",
    "sample_dynamic_3d_locus",
    "transform_3d_locus_for_pose",
]

_MM_PER_UNIT: dict[str, float] = {"mm": 1.0, "cm": 10.0, "m": 1000.0}


def convert_length_units(from_unit: str, to_unit: str) -> float:
    """Return multiplicative factor converting *from_unit* into *to_unit*."""
    if from_unit in _MM_PER_UNIT and to_unit in _MM_PER_UNIT:
        return _MM_PER_UNIT[from_unit] / _MM_PER_UNIT[to_unit]
    return 1.0


def _resolve_belt_corners(prop: BeltProp, cameras: Mapping[str, CameraModel]) -> BeltProp:
    assert prop.corners is not None
    c0, c1, c2, c3 = (pt.resolved(cameras) for pt in prop.corners)
    res_corners = (c0, c1, c2, c3)
    if c0.xyz is None or c1.xyz is None or c2.xyz is None or c3.xyz is None or prop.rollers is None:
        return dataclasses.replace(prop, corners=res_corners)
    xyz = (c0.xyz, c1.xyz, c2.xyz, c3.xyz)
    seen = {ck.camera for c in res_corners for ck in c.clicks if ck.camera in cameras}
    vp = np.mean([camera_centre(cameras[n]) for n in sorted(seen)], axis=0)
    old_xyz = [c.xyz for c in prop.corners]
    dist_arg: float | None = prop.rollers.run_length
    if all(p is not None for p in old_xyz):
        op = np.asarray(old_xyz, dtype=np.float64)
        old_span = max(
            float(np.linalg.norm((op[2] + op[3] - op[0] - op[1]) / 2.0)),
            float(np.linalg.norm((op[1] + op[2] - op[0] - op[3]) / 2.0)),
        )
        if math.isclose(prop.rollers.run_length, old_span, rel_tol=1e-4):
            dist_arg = None
    try:
        new_r, _, _ = rollers_from_corners(
            xyz, prop.rollers.radius, dist_arg, (float(vp[0]), float(vp[1]), float(vp[2]))
        )
    except PropModelError:
        return dataclasses.replace(prop, corners=res_corners)
    new_track = BeltTrack(tuple(new_r.point_at(s) for s in new_r.sample_distances()), True)
    new_dir: Point3 | None = None
    if prop.travel_direction is not None:
        sgn = 1.0 if float(np.dot(prop.travel_direction, prop.rollers.axes()[0])) >= 0.0 else -1.0
        run_u = new_r.axes()[0] * sgn
        new_dir = (float(run_u[0]), float(run_u[1]), float(run_u[2]))
    new_bind = prop.binding
    if new_bind is not None and new_bind.reference_distance > new_r.length:
        new_bind = dataclasses.replace(new_bind, reference_distance=new_r.length)
    return dataclasses.replace(
        prop,
        track=new_track,
        rollers=new_r,
        corners=res_corners,
        surface_width=new_r.width,
        surface_normal=new_r.top_normal,
        travel_direction=new_dir,
        binding=new_bind,
    )


def resolve_with_calibration(
    prop: PhysicalProp, cameras: Mapping[str, CameraModel]
) -> PhysicalProp:
    """Re-triangulate saved prop click geometry against an updated *cameras* map."""
    if isinstance(prop, Ladder):
        return dataclasses.replace(prop, steps=tuple(s.resolved(cameras) for s in prop.steps))
    if isinstance(prop, _ap.ArenaProp):
        groups = prop.grouped_anchor_clicks()
        if not groups:
            return prop
        solved = _ap.triangulate_arena_clicks(groups, cameras)
        return dataclasses.replace(prop, points_3d=solved) if len(solved) >= 2 else prop
    if isinstance(prop, BeltProp) and prop.corners is not None and prop.side_view is None:
        return _resolve_belt_corners(prop, cameras)
    return prop


def project_3d_points_to_camera(pts_3d: np.ndarray, camera: CameraModel) -> np.ndarray:
    """Project finite 3D world points in front of *camera* with valid lens distortion."""
    if len(pts_3d) == 0:
        return np.empty((0, 2), dtype=np.float64)
    cam_pts = pts_3d @ camera.rotation_matrix().T + camera.translation
    front = cam_pts[:, 2] > 1e-6
    if not bool(np.any(front)):
        return np.empty((0, 2), dtype=np.float64)
    norm_xy = cam_pts[front, :2] / cam_pts[front, 2:3]
    valid = camera.valid_distortion_mask(norm_xy)
    if not bool(np.any(valid)):
        return np.empty((0, 2), dtype=np.float64)
    return np.asarray(camera.project_normalised(norm_xy[valid]), dtype=np.float64)


def sample_dynamic_3d_locus(
    prop: PhysicalProp, time_s: float, ref_t0: float, wheel_turn_deg: float | None = None
) -> tuple[np.ndarray, float] | None:
    """Return time-varying ``(locus_Mx3, radius)`` at *time_s* for moving 3D props."""
    if isinstance(prop, Wheel) and wheel_turn_deg is not None and math.isfinite(wheel_turn_deg):
        ends = prop.geometry.bar_ends(wheel_turn_deg)
        alphas = np.linspace(0.0, 1.0, 5)[None, :, None]
        bars = ends[:, 0:1, :] * (1.0 - alphas) + ends[:, 1:2, :] * alphas
        return bars.reshape(-1, 3), 0.0
    if isinstance(prop, _ap.ArenaProp) and prop._frame_3d() is not None and math.isfinite(time_s):
        if prop.shape == "pendulum":
            uvz = prop.dynamic_point_uvw(time_s, ref_t0=ref_t0)
            assert uvz is not None
            p3 = prop.plane_to_3d(*uvz)
            assert p3 is not None
            us = unit_scale(prop.units)
            ln = prop._dims()[1]
            rad = max(3.0 * us, prop.param("bob_radius", 0.08 * ln))
            return np.asarray([p3], dtype=np.float64), rad
        if prop.shape == "rotarod":
            uvz = prop.dynamic_point_uvw(time_s, ref_t0=ref_t0)
            assert uvz is not None
            p0 = prop.plane_to_3d(0.0, uvz[1], uvz[2])
            p1 = prop.plane_to_3d(prop._dims()[1], uvz[1], uvz[2])
            assert p0 is not None and p1 is not None
            a0, a1 = np.asarray(p0), np.asarray(p1)
            seg = np.array([a0 + f * (a1 - a0) for f in np.linspace(0.0, 1.0, 7)])
            return seg, 0.0
    return None


def _sample_1cam_ladder_2d(prop: Ladder, camera_model: CameraModel | None) -> np.ndarray:
    cams = [ck.camera for s in prop.steps for p in s.points for ck in p.clicks]
    cam_n = (
        camera_model.name
        if (camera_model and camera_model.name in cams)
        else (cams[0] if cams else "")
    )
    pts_2d: list[np.ndarray] = []
    for step in prop.steps:
        if step.irregular == "missing":
            continue
        cks = [
            np.array([ck.x, ck.y], float)
            for p in step.points
            for ck in p.clicks
            if ck.camera == cam_n
        ]
        pts_2d.extend(
            (cks[0] + f * (cks[1] - cks[0]) for f in np.linspace(0.0, 1.0, 7))
            if len(cks) == 2
            else cks
        )
    if cam_n:
        for _num, ends in _ls.lay_out_rungs(
            prop, camera=cam_n, camera_model=camera_model
        ).generated:
            ve = [np.asarray(e, float) for e in ends if e is not None]
            pts_2d.extend(
                (ve[0] + f * (ve[1] - ve[0]) for f in np.linspace(0.0, 1.0, 7))
                if len(ve) == 2
                else ve
            )
    return np.asarray(pts_2d, dtype=np.float64) if pts_2d else np.empty((0, 2), dtype=np.float64)


def sample_2d_prop_locus(
    prop: PhysicalProp,
    camera_model: CameraModel | None,
    static_3d: tuple[np.ndarray, float],
) -> tuple[np.ndarray, float, str]:
    """Return ``(locus_Mx2, radius_2d, unit_str)`` for a 2D pixel animal pose."""
    if isinstance(prop, BeltProp) and prop.side_view is not None and prop.rollers is not None:
        pv = prop.side_view.plane_view(prop.rollers, camera_model)
        px_pts = [
            px
            for s in prop.rollers.sample_distances(16)
            if (px := pv.pixel(*prop.rollers.point_at(s)[:2])) is not None
        ]
        return (np.asarray(px_pts, dtype=np.float64) if px_pts else np.empty((0, 2))), 0.0, "px"
    if isinstance(prop, Ladder) and not any(
        p.xyz is not None for s in prop.steps for p in s.points
    ):
        return _sample_1cam_ladder_2d(prop, camera_model), 0.0, "px"
    if isinstance(prop, BallProp) and camera_model is None:
        c = prop.surface.centre
        return np.array([[c[0], c[1]]], dtype=np.float64), float(prop.surface.radius), "px"
    if camera_model is not None and len(static_3d[0]) > 0:
        proj = project_3d_points_to_camera(static_3d[0], camera_model)
        rad_px = 0.0
        if static_3d[1] > 0.0 and len(proj) > 0:
            c3, cam_pos = static_3d[0][0], camera_centre(camera_model)
            perp = np.cross(cam_pos - c3, np.array([1.0, 0.0, 0.0]))
            if float(np.linalg.norm(perp)) < 1e-6:
                perp = np.cross(cam_pos - c3, np.array([0.0, 1.0, 0.0]))
            rim_px = project_3d_points_to_camera(
                np.asarray([c3 + static_3d[1] * perp / float(np.linalg.norm(perp))]), camera_model
            )
            rad_px = float(np.linalg.norm(rim_px[0] - proj[0])) if len(rim_px) > 0 else 0.0
        return proj, rad_px, "px"
    return np.empty((0, 2), dtype=np.float64), 0.0, "px"


def ray_plane_arena_uv(
    arena: _ap.ArenaProp, pixels_xy: np.ndarray, cam: CameraModel
) -> np.ndarray | None:
    """Intersect undistorted *cam* pixel rays with a 3D *arena* floor plane ``w = 0``."""
    if (f := arena._frame_3d()) is None:
        return None
    origin, ax_u, ax_v, ax_w = f
    out = np.full((len(pixels_xy), 2), np.nan, dtype=np.float64)
    fin = np.all(np.isfinite(pixels_xy), axis=1)
    if not bool(np.any(fin)):
        return out
    norm_xy = cam.normalise(pixels_xy[fin])
    ok_n = np.all(np.isfinite(norm_xy), axis=1) & cam.valid_distortion_mask(norm_xy)
    if not bool(np.any(ok_n)):
        return out
    rot_t = cam.rotation_matrix().T
    cam_pos = camera_centre(cam)
    rays = np.column_stack([norm_xy[ok_n], np.ones(int(np.count_nonzero(ok_n)))]) @ rot_t.T
    denom = rays @ ax_w
    num = float((origin - cam_pos) @ ax_w)
    hit = np.abs(denom) > 1e-9
    t_hit = np.where(hit, num / np.where(hit, denom, 1.0), -1.0)
    valid_t = hit & (t_hit > 0.0)
    if bool(np.any(valid_t)):
        pts3 = cam_pos[None, :] + t_hit[valid_t, None] * rays[valid_t]
        rel = pts3 - origin[None, :]
        idx = np.flatnonzero(fin)[ok_n][valid_t]
        out[idx, 0] = rel @ ax_u
        out[idx, 1] = rel @ ax_v
    return out


def map_1cam_prop_to_physical(
    prop: PhysicalProp, calib: PhysicalROICalibration, cam: CameraModel | None
) -> np.ndarray | None:
    """Map a 1-camera belt or ladder on *calib.camera_id* into *calib* physical space."""
    if calib.mode == "arena_frame_3d":
        return None
    if isinstance(prop, BeltProp) and prop.side_view is not None:
        if calib.camera_id and prop.side_view.camera != calib.camera_id:
            return None
        loc_px, _r, _u = sample_2d_prop_locus(prop, cam, (np.empty((0, 3)), 0.0))
        return _rc.map_pixels_to_physical(calib, loc_px, camera_model=cam) if len(loc_px) else None
    if isinstance(prop, Ladder) and not any(
        p.xyz is not None for s in prop.steps for p in s.points
    ):
        cams = {ck.camera for s in prop.steps for p in s.points for ck in p.clicks}
        if calib.camera_id and calib.camera_id not in cams:
            return None
        loc_px, _r, _u = sample_2d_prop_locus(prop, cam, (np.empty((0, 3)), 0.0))
        return _rc.map_pixels_to_physical(calib, loc_px, camera_model=cam) if len(loc_px) else None
    return None


def _camera_matches_calib_world(calib: PhysicalROICalibration, cam: CameraModel) -> bool:
    if len(calib.anchors) < 2:
        return False
    world = np.array([a.world_xyz for a in calib.anchors], dtype=np.float64)
    target_px = np.array([a.pixel_xy for a in calib.anchors], dtype=np.float64)
    proj = project_3d_points_to_camera(world, cam)
    if len(proj) != len(target_px):
        return False
    return float(np.max(np.linalg.norm(proj - target_px, axis=1))) <= 3.0


def transform_3d_locus_for_pose(
    prop: PhysicalProp,
    loc3: np.ndarray,
    rad: float,
    pose_units: str,
    pose_is_3d: bool,
    calib: PhysicalROICalibration | None,
    arena: _ap.ArenaProp | None,
    cam: CameraModel | None,
) -> tuple[np.ndarray, float] | None:
    """Transform a 3D prop locus into the active pose authority's coordinate frame & units."""
    prop_u = prop.spec.units if isinstance(prop, Wheel) else prop.units
    u_fac = convert_length_units(prop_u, pose_units)
    if isinstance(prop, Wheel) and prop.world_per_unit > 0.0 and prop_u == pose_units:
        u_fac = 1.0 / prop.world_per_unit
    if calib is not None:
        if calib.rigid_3d_transform is not None:
            scale = float(calib.rigid_3d_transform[2])
            pre = u_fac if math.isclose(scale, 1.0, rel_tol=1e-6) else 1.0
            return _rc.map_3d_to_arena(calib, loc3 * pre), rad * pre * scale
        if cam is not None and _camera_matches_calib_world(calib, cam):
            return loc3 * u_fac, rad * u_fac
        if cam is not None:
            px = project_3d_points_to_camera(loc3, cam)
            if len(px) == 0:
                return None
            return _rc.map_pixels_to_physical(calib, px, camera_model=cam), rad * u_fac
        return None
    if arena is not None:
        if arena.has_3d():
            uvw = arena.world_to_plane(loc3 * u_fac)
            return (uvw, rad * u_fac) if uvw is not None else None
        if cam is not None:
            px = project_3d_points_to_camera(loc3, cam)
            uv = arena.pixels_to_plane(px, camera_model=cam) if len(px) else None
            if uv is not None and np.any(np.isfinite(uv)):
                fin = uv[np.all(np.isfinite(uv), axis=1)]
                return np.column_stack([fin, np.zeros(len(fin))]), rad * u_fac
        return None
    if pose_is_3d:
        return loc3 * u_fac, rad * u_fac
    if cam is not None:
        px = project_3d_points_to_camera(loc3, cam)
        return (np.column_stack([px, np.zeros(len(px))]), 0.0) if len(px) else None
    return None
