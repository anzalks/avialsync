"""The perspective map between a flat surface and one camera image.

Four clicked image points of four known points on a plane fix the homography
between them exactly. That lets one uncalibrated view place a planar model --
a ladder's rung lattice, a belt's side profile -- with correct perspective,
while the user's own measurements supply its size.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import TYPE_CHECKING

import numpy as np

from avialsync.core.errors import PropModelError

if TYPE_CHECKING:
    from avialsync.core.calibration import CameraModel

__all__ = ["PlaneView"]

Pair = tuple[float, float]
_TRIPLES = ((0, 1, 2), (0, 1, 3), (0, 2, 3), (1, 2, 3))


def _has_collinear_triple(points: np.ndarray) -> bool:
    """Return True when any three of four 2D points are collinear or coincident."""
    tri = points[np.asarray(_TRIPLES)]
    ab, ac, bc = tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0], tri[:, 2] - tri[:, 1]
    area2 = np.abs(ab[:, 0] * ac[:, 1] - ab[:, 1] * ac[:, 0])
    span2 = np.maximum(
        np.sum(ab * ab, axis=1),
        np.maximum(np.sum(ac * ac, axis=1), np.sum(bc * bc, axis=1)),
    )
    return bool(np.any(area2 <= 1e-9 * np.maximum(span2, 1e-18)))


def _hartley_2d(points: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Center and isotropically scale non-degenerate 2D points."""
    centre = points.mean(axis=0)
    scale = float(np.linalg.norm(points - centre, axis=1).mean()) / math.sqrt(2.0)
    fwd = np.array(
        [
            [1.0 / scale, 0.0, -float(centre[0]) / scale],
            [0.0, 1.0 / scale, -float(centre[1]) / scale],
            [0.0, 0.0, 1.0],
        ],
        dtype=np.float64,
    )
    inv = np.array(
        [
            [scale, 0.0, float(centre[0])],
            [0.0, scale, float(centre[1])],
            [0.0, 0.0, 1.0],
        ],
        dtype=np.float64,
    )
    return (points - centre) / scale, fwd, inv


class PlaneView:
    """Plane coordinates to pixels and back, from four correspondences."""

    def __init__(
        self,
        plane: Sequence[Pair],
        image: Sequence[Pair],
        camera: CameraModel | None = None,
    ) -> None:
        if len(plane) != 4 or len(image) != 4:
            raise PropModelError("A plane view needs exactly four point pairs.")
        plane_arr = np.asarray(plane, dtype=np.float64)
        image_arr = np.asarray(image, dtype=np.float64)
        if (
            plane_arr.shape != (4, 2)
            or image_arr.shape != (4, 2)
            or not np.isfinite(plane_arr).all()
            or not np.isfinite(image_arr).all()
        ):
            raise PropModelError("Plane view points must be finite.")
        self._camera = camera
        if camera is not None:
            norm_img = camera.normalise(image_arr)
            if not np.isfinite(norm_img).all() or not np.all(
                camera.valid_distortion_mask(norm_img)
            ):
                raise PropModelError("The clicked points lie outside the camera's valid lens area.")
            target_arr = np.asarray(norm_img, dtype=np.float64)
        else:
            target_arr = image_arr
        # Any collinear triple in either plane leaves no invertible projective map.
        if _has_collinear_triple(plane_arr) or _has_collinear_triple(target_arr):
            raise PropModelError("Three of the four points are in a line.")
        norm_plane, t_plane, t_plane_inv = _hartley_2d(plane_arr)
        norm_target, t_target, t_target_inv = _hartley_2d(target_arr)
        rows = []
        for (u, v), (x, y) in zip(norm_plane, norm_target, strict=True):
            rows.append((u, v, 1.0, 0.0, 0.0, 0.0, -x * u, -x * v, -x))
            rows.append((0.0, 0.0, 0.0, u, v, 1.0, -y * u, -y * v, -y))
        system = np.asarray(rows, dtype=np.float64)
        _, singular, vh = np.linalg.svd(system)
        h_norm = vh[-1].reshape(3, 3)
        mat_s = np.linalg.svd(h_norm, compute_uv=False)
        sides = [float(h_norm[2] @ (u, v, 1.0)) for u, v in norm_plane]
        if (
            float(singular[-1]) < 1e-9 * max(1.0, float(singular[0]))
            or float(mat_s[-1]) < 1e-8 * max(1.0, float(mat_s[0]))
            or not (all(side > 0 for side in sides) or all(side < 0 for side in sides))
        ):
            raise PropModelError("The clicked points cannot show one flat surface.")
        h_signed = h_norm / (1.0 if sides[0] > 0 else -1.0)
        self._matrix = t_target_inv @ h_signed @ t_plane
        self._inverse = t_plane_inv @ np.linalg.inv(h_signed) @ t_target

    def pixel(self, u: float, v: float) -> Pair | None:
        """The image of a plane point, or None beyond the view's horizon."""
        if not math.isfinite(u) or not math.isfinite(v):
            return None
        x, y, w = self._matrix @ (u, v, 1.0)
        if w <= 1e-12 or not np.isfinite((x, y, w)).all():
            return None
        nx, ny = float(x / w), float(y / w)
        if self._camera is None:
            return (nx, ny)
        norm_pt = np.array([[nx, ny]], dtype=np.float64)
        if not bool(self._camera.valid_distortion_mask(norm_pt)[0]):
            return None
        proj = self._camera.project_normalised(norm_pt)[0]
        if not np.isfinite(proj).all():
            return None
        return (float(proj[0]), float(proj[1]))

    def plane(self, x: float, y: float) -> Pair | None:
        """The plane point a pixel shows, or None where it shows no plane point."""
        if not math.isfinite(x) or not math.isfinite(y):
            return None
        if self._camera is not None:
            norm_pt = self._camera.normalise(np.array([[x, y]], dtype=np.float64))
            if not np.isfinite(norm_pt).all() or not bool(
                self._camera.valid_distortion_mask(norm_pt)[0]
            ):
                return None
            qx, qy = float(norm_pt[0, 0]), float(norm_pt[0, 1])
        else:
            qx, qy = x, y
        u, v, w = self._inverse @ (qx, qy, 1.0)
        if w <= 1e-12 or not np.isfinite((u, v, w)).all():
            return None
        return (float(u / w), float(v / w))
