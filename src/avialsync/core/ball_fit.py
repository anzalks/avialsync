"""Headless 3D sphere and 2D camera-circle fitting for physical Ball props."""

from __future__ import annotations

import math
from collections.abc import Sequence

import numpy as np
from scipy.optimize import least_squares

from avialsync.core.calibration import CameraModel
from avialsync.core.errors import PropModelError
from avialsync.core.physical_props import BallSurface

__all__ = [
    "ball_from_camera_circle",
    "fit_ball_2d_circle",
    "fit_ball_3d",
]


def fit_ball_3d(points_3d: Sequence[tuple[float, float, float]]) -> BallSurface:
    """Fit a 3D :class:`BallSurface` from 2 (centre + surface) or >= 4 surface points."""
    pts = np.asarray(points_3d, dtype=np.float64)
    if pts.ndim != 2 or pts.shape[1] != 3 or not bool(np.all(np.isfinite(pts))):
        raise PropModelError("Sphere fit needs finite 3D coordinates.")
    if len(pts) == 2:
        rad = float(np.linalg.norm(pts[1] - pts[0]))
        if rad <= 1e-4:
            raise PropModelError("Sphere radius must exceed 1e-4.")
        return BallSurface((float(pts[0, 0]), float(pts[0, 1]), float(pts[0, 2])), rad)
    if len(pts) < 4:
        raise PropModelError("Sphere fit requires 2 (centre + surface) or >= 4 3D surface points.")
    mean = np.mean(pts, axis=0)
    rel = pts - mean
    _u, sing, _vh = np.linalg.svd(rel, full_matrices=False)
    if float(sing[0]) <= 1e-6 or float(sing[2]) <= 1e-3 * float(sing[0]):
        raise PropModelError("Sphere surface points cannot be coplanar or degenerate.")
    design = np.column_stack([2.0 * rel, np.ones(len(rel), dtype=np.float64)])
    sol, *_ = np.linalg.lstsq(design, np.sum(rel * rel, axis=1), rcond=None)
    c0 = sol[:3]
    r0 = math.sqrt(max(1e-8, float(sol[3] + np.dot(c0, c0))))
    opt = least_squares(
        lambda x: np.linalg.norm(rel - x[:3], axis=1) - x[3],
        np.array([float(c0[0]), float(c0[1]), float(c0[2]), r0], dtype=np.float64),
    )
    centre = mean + opt.x[:3]
    rad = float(opt.x[3])
    if rad <= 1e-4:
        raise PropModelError("Fitted sphere radius must exceed 1e-4.")
    return BallSurface((float(centre[0]), float(centre[1]), float(centre[2])), rad)


def fit_ball_2d_circle(clicks_xy: Sequence[tuple[float, float]]) -> tuple[float, float, float]:
    """Fit ``(cx_px, cy_px, r_px)`` from >= 3 non-collinear 2D rim clicks."""
    xy = np.asarray(clicks_xy, dtype=np.float64)
    if xy.ndim != 2 or xy.shape[1] != 2 or len(xy) < 3 or not bool(np.all(np.isfinite(xy))):
        raise PropModelError("2D ball circle fit requires >= 3 finite pixel clicks.")
    mean = np.mean(xy, axis=0)
    rel = xy - mean
    _u, sing, _vh = np.linalg.svd(rel, full_matrices=False)
    if float(sing[0]) <= 1e-6 or float(sing[1]) <= 1e-4 * max(1.0, float(sing[0])):
        raise PropModelError("2D ball rim clicks cannot be collinear or coincident.")
    design = np.column_stack([2.0 * rel, np.ones(len(rel), dtype=np.float64)])
    sol, *_ = np.linalg.lstsq(design, np.sum(rel * rel, axis=1), rcond=None)
    c0 = sol[:2]
    r0 = math.sqrt(max(1e-8, float(sol[2] + np.dot(c0, c0))))
    if len(rel) > 3:
        opt = least_squares(
            lambda x: np.linalg.norm(rel - x[:2], axis=1) - x[2],
            np.array([float(c0[0]), float(c0[1]), r0], dtype=np.float64),
        )
        c0, r0 = opt.x[:2], float(opt.x[2])
    if r0 <= 1.0:
        raise PropModelError("Fitted 2D ball circle radius must exceed 1.0 px.")
    return (float(mean[0] + c0[0]), float(mean[1] + c0[1]), float(r0))


def ball_from_camera_circle(
    clicks_xy: Sequence[tuple[float, float]],
    camera: CameraModel | None,
    nominal_radius: float = 50.0,
) -> BallSurface:
    """Build a :class:`BallSurface` from 2D rim clicks in a calibrated or uncalibrated camera."""
    cx_px, cy_px, r_px = fit_ball_2d_circle(clicks_xy)
    if camera is None:
        return BallSurface(centre=(cx_px, cy_px, 0.0), radius=r_px)
    if not math.isfinite(nominal_radius) or nominal_radius <= 0.0:
        raise PropModelError("Nominal ball radius must be positive and finite.")
    xn, yn = camera.normalise(np.array([[cx_px, cy_px]], dtype=np.float64))[0]
    nom = float(nominal_radius)
    depth = max(nom * 1.5, float(camera.matrix[0, 0]) * nom / r_px)
    p_cam = np.array([float(xn) * depth, float(yn) * depth, depth], dtype=np.float64)
    p_world = camera.rotation_matrix().T @ (p_cam - camera.translation)
    return BallSurface(
        centre=(float(p_world[0]), float(p_world[1]), float(p_world[2])),
        radius=nom,
    )
