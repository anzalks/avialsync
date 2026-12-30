"""Headless geometric, optical, and visual-keyframe helpers for physical props."""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass

import numpy as np

from avialsync.core import roi_calibration as _rc
from avialsync.core.arena_props import ArenaProp
from avialsync.core.calibration import CameraModel
from avialsync.core.errors import PropModelError
from avialsync.core.physical_props import BeltProp, BeltVisualFrame, PhysicalProp
from avialsync.core.prop_eval_helpers import sample_dynamic_3d_locus
from avialsync.core.prop_feature_catalog import sanitize_feature_token
from avialsync.core.roi_calibration import PhysicalROICalibration
from avialsync.core.rois import CircleROI, PolygonROI, RectROI, ROISpec, WellGridROI
from avialsync.core.visual_prop_tracking import BeltVisualState

Pair2 = tuple[float, float]


def _poly_area_centroid(poly: Sequence[Pair2]) -> tuple[float, np.ndarray]:
    arr = np.asarray(poly, dtype=np.float64)
    nxt = np.roll(arr, -1, axis=0)
    cross = arr[:, 0] * nxt[:, 1] - nxt[:, 0] * arr[:, 1]
    signed_a = 0.5 * float(np.sum(cross))
    if abs(signed_a) <= 1e-9:
        return 0.0, np.mean(arr, axis=0)
    c_xy = np.sum((arr + nxt) * cross[:, None], axis=0) / (6.0 * signed_a)
    return abs(signed_a), c_xy


def polygon_centroid_with_holes(
    polygon: Sequence[Pair2], holes: Sequence[Sequence[Pair2]] = ()
) -> Pair2:
    """Area-weighted geometric centroid of *polygon* minus any interior *holes*."""
    area_o, cent_o = _poly_area_centroid(polygon)
    net_a = area_o
    moment = area_o * cent_o
    for hole in holes:
        area_h, cent_h = _poly_area_centroid(hole)
        net_a -= area_h
        moment = moment - area_h * cent_h
    if net_a <= 1e-9:
        return (float(cent_o[0]), float(cent_o[1]))
    res = moment / net_a
    return (float(res[0]), float(res[1]))


@dataclass(frozen=True)
class AffinePlaneMap:
    """Lens-aware 2D affine plane map for 4-click T-mazes with 3 collinear tips."""

    lin: np.ndarray
    inv_lin: np.ndarray
    off: np.ndarray
    camera: CameraModel | None = None

    def pixel(self, u: float, v: float) -> Pair2 | None:
        pt = np.array([[u, v]], dtype=np.float64) @ self.lin + self.off[None, :]
        if self.camera is not None:
            if not bool(self.camera.valid_distortion_mask(pt)[0]):
                return None
            px = self.camera.project_normalised(pt)[0]
        else:
            px = pt[0]
        return (float(px[0]), float(px[1]))

    def plane(self, px: float, py: float) -> Pair2 | None:
        pt = np.array([[px, py]], dtype=np.float64)
        if self.camera is not None:
            pt = self.camera.normalise(pt)
            if not bool(np.all(np.isfinite(pt))) or not bool(
                self.camera.valid_distortion_mask(pt)[0]
            ):
                return None
        uv = (pt[0] - self.off) @ self.inv_lin
        return (float(uv[0]), float(uv[1]))


def fit_t_maze_affine(
    r1: float, img: Sequence[Pair2], camera: CameraModel | None = None
) -> AffinePlaneMap | None:
    """Fit a lens-aware 2D affine plane map from ``[hub, stem, right, left]`` clicks."""
    raw_xy = np.asarray(img[:4], dtype=np.float64)
    if camera is not None:
        xy = camera.normalise(raw_xy)
        if not bool(np.all(np.isfinite(xy))) or not bool(np.all(camera.valid_distortion_mask(xy))):
            return None
    else:
        xy = raw_xy
    anchors = np.array(
        [[0.0, 0.0, 1.0], [0.0, -r1, 1.0], [r1, 0.0, 1.0], [-r1, 0.0, 1.0]], dtype=np.float64
    )
    mat, *_ = np.linalg.lstsq(anchors, xy, rcond=None)
    lin, off = mat[:2, :], mat[2, :]
    if abs(float(np.linalg.det(lin))) <= 1e-10 * max(1e-12, float(np.sum(lin * lin))):
        return None
    return AffinePlaneMap(lin, np.linalg.inv(lin), off, camera)


def ball_cap_ortho(
    centre: np.ndarray, rad: float, shape: tuple[int, int]
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Build orthographic hemisphere cap coordinates and Jacobians for 1-cam FicTrac."""
    uv_l, rv_l, jac_l = list[tuple[float, float]](), list[np.ndarray](), list[np.ndarray]()
    for py in np.linspace(centre[1] - 0.72 * rad, centre[1] + 0.72 * rad, 31):
        for px in np.linspace(centre[0] - 0.72 * rad, centre[0] + 0.72 * rad, 31):
            dx, dy = float(px - centre[0]), float(py - centre[1])
            in_b = 2.0 < px < shape[1] - 3.0 and 2.0 < py < shape[0] - 3.0
            if in_b and math.hypot(dx, dy) <= 0.74 * rad:
                rv = np.array([dx, dy, -math.sqrt(max(0.0, rad * rad - dx * dx - dy * dy))])
                uv_l.append((float(px), float(py)))
                rv_l.append(rv)
                jac_l.append(
                    np.array([[0.0, rv[2], -rv[1]], [-rv[2], 0.0, rv[0]]], dtype=np.float64)
                )
    if len(uv_l) < 16:
        raise PropModelError("Ball projection is too small or off-screen for optical tracking.")
    return centre, np.asarray(uv_l), np.asarray(rv_l), np.asarray(jac_l)


def solve_visual_belt_travels(
    belt: BeltProp,
    sorted_vfs: list[BeltVisualFrame],
    states: Mapping[int, BeltVisualState],
) -> tuple[dict[int, float], float, float]:
    """Unwrap signed travel across ordered belt visual keyframes (honoring explicit laps)."""
    assert belt.travel_direction is not None
    tangent = np.asarray(belt.track.vertices[1]) - np.asarray(belt.track.vertices[0])
    sign = math.copysign(1.0, float(np.dot(tangent, belt.travel_direction)))
    if belt.visual_reference_frame is None or belt.visual_reference_frame not in states:
        return {}, 0.0, sign
    ref_st = states[belt.visual_reference_frame]
    if not belt.track.closed:
        return (
            {f: sign * (st.path_distance - ref_st.path_distance) for f, st in states.items()},
            ref_st.path_distance,
            sign,
        )
    loop_len = belt.path_length
    ordered = [(vf.frame, states[vf.frame]) for vf in sorted_vfs if vf.frame in states]
    if len(ordered) < 2 and ref_st.lap is None:
        return {}, 0.0, sign
    ri = next(i for i, (f, _) in enumerate(ordered) if f == belt.visual_reference_frame)
    ref_lap = ref_st.lap if ref_st.lap is not None else 0
    unw = [0.0] * len(ordered)
    unw[ri] = ref_st.path_distance + ref_lap * loop_len
    for i in range(ri + 1, len(ordered)):
        st = ordered[i][1]
        if st.lap is not None:
            unw[i] = st.path_distance + st.lap * loop_len
        else:
            d = (st.path_distance - unw[i - 1]) % loop_len
            unw[i] = unw[i - 1] + (d - loop_len if d > 0.5 * loop_len else d)
    for i in range(ri - 1, -1, -1):
        st = ordered[i][1]
        if st.lap is not None:
            unw[i] = st.path_distance + st.lap * loop_len
        else:
            d = (st.path_distance - unw[i + 1]) % loop_len
            unw[i] = unw[i + 1] + (d - loop_len if d > 0.5 * loop_len else d)
    return (
        {f: sign * (u - unw[ri]) for (f, _), u in zip(ordered, unw, strict=True)},
        ref_st.path_distance,
        sign,
    )


def eval_dynamic_part_distances(
    prop: PhysicalProp,
    coords: np.ndarray,
    times: np.ndarray,
    ref_t0: float,
    locus: np.ndarray,
    rad: float,
    w_scale: float,
    is_dyn_3d: bool,
    belt_marks: np.ndarray | None,
    wheel_turn_deg: np.ndarray | None,
    pend_bob_r_2d: float | None,
    nearest_fn: Callable[[np.ndarray, np.ndarray, float], tuple[np.ndarray, np.ndarray]],
) -> tuple[np.ndarray, np.ndarray]:
    """Evaluate per-frame animal-to-prop distance and nearest point on moving props."""
    n = len(times)
    if is_dyn_3d or belt_marks is not None:
        d_arr, near_pts = np.full(n, np.nan), np.full_like(coords, np.nan)
        for i in range(n):
            if not np.all(np.isfinite(coords[i])):
                continue
            if belt_marks is not None and np.all(np.isfinite(belt_marks[i])):
                loc_i, rad_i = belt_marks[i : i + 1], 0.0
            else:
                wt = float(wheel_turn_deg[i]) if wheel_turn_deg is not None else None
                dyn = sample_dynamic_3d_locus(prop, float(times[i]), ref_t0, wt)
                loc_i, rad_i = dyn if dyn is not None else (locus, rad)
            di, ni = nearest_fn(coords[i : i + 1], loc_i, rad_i)
            d_arr[i], near_pts[i] = di[0] * w_scale, ni[0]
        return d_arr, near_pts
    if pend_bob_r_2d is not None and isinstance(prop, ArenaProp):
        d_arr, near_pts = np.full(n, np.nan), np.full_like(coords, np.nan)
        for i in range(n):
            uvz = prop.dynamic_point_uvw(float(times[i]), ref_t0=ref_t0)
            if uvz is not None and np.all(np.isfinite(coords[i])):
                di, ni = nearest_fn(coords[i : i + 1], np.array([[uvz[0], uvz[1]]]), pend_bob_r_2d)
                d_arr[i], near_pts[i] = di[0], ni[0]
        return d_arr, near_pts
    d_raw, near_pts = nearest_fn(coords, locus, rad)
    return d_raw * w_scale, near_pts


def roi_polygons_xy(roi: ROISpec) -> list[tuple[str, np.ndarray]]:
    """Expand an :class:`ROISpec` into ``(sanitized_tag, vertices_Nx2)`` polygons."""
    tag = sanitize_feature_token(roi.label or roi.roi_id) or "zone"
    if isinstance(roi, RectROI):
        x0, x1 = min(roi.x, roi.x + roi.width), max(roi.x, roi.x + roi.width)
        y0, y1 = min(roi.y, roi.y + roi.height), max(roi.y, roi.y + roi.height)
        return [(tag, np.array([[x0, y0], [x1, y0], [x1, y1], [x0, y1]], dtype=np.float64))]
    if isinstance(roi, CircleROI):
        ts = np.linspace(0.0, math.tau, 32, endpoint=False)
        return [
            (
                tag,
                np.column_stack(
                    [roi.cx + roi.radius * np.cos(ts), roi.cy + roi.radius * np.sin(ts)]
                ),
            )
        ]
    if isinstance(roi, PolygonROI) and len(roi.vertices) >= 3:
        return [(tag, np.asarray(roi.vertices, dtype=np.float64))]
    if isinstance(roi, WellGridROI):
        ts = np.linspace(0.0, math.tau, 24, endpoint=False)
        return [
            (
                sanitize_feature_token(f"{tag}_{w.label}") or "well",
                np.column_stack([w.cx + w.radius * np.cos(ts), w.cy + w.radius * np.sin(ts)]),
            )
            for w in roi.well_circles()
        ]
    return []


def arena_uv_to_physical(
    uv: np.ndarray,
    arena: ArenaProp,
    calib: PhysicalROICalibration | None,
    cam: CameraModel | None,
) -> np.ndarray:
    """Transform arena-plane ``(u, v)`` coordinates into the active pose authority frame."""
    if calib is not None and calib.mode != "arena_frame_3d" and arena.clicks:
        c = calib.camera_id or arena.camera
        ps = [p for u, v in uv if (p := arena.plane_to_pixel(float(u), float(v), c, cam))]
        if len(ps) == len(uv):
            return _rc.map_pixels_to_physical(calib, np.asarray(ps, float), camera_model=cam)[:, :2]
    if calib is not None and calib.rigid_3d_transform is not None and arena.has_3d():
        p3 = [arena.plane_to_3d(float(u), float(v), 0.0) for u, v in uv]
        return _rc.map_3d_to_arena(calib, np.asarray(p3, dtype=np.float64))[:, :2]
    return uv
