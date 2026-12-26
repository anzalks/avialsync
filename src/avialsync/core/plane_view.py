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
            target_pairs = [(float(row[0]), float(row[1])) for row in norm_img]
        else:
            target_pairs = [(float(row[0]), float(row[1])) for row in image_arr]
        rows = []
        for (u, v), (x, y) in zip(plane, target_pairs, strict=True):
            rows.append((u, v, 1.0, 0.0, 0.0, 0.0, -x * u, -x * v, -x))
            rows.append((0.0, 0.0, 0.0, u, v, 1.0, -y * u, -y * v, -y))
        system = np.asarray(rows, dtype=np.float64)
        _, singular, vh = np.linalg.svd(system)
        # Three collinear points leave a second null direction: no unique map.
        if singular[-2] < 1e-9 * max(1.0, singular[0]):
            raise PropModelError("Three of the four points are in a line.")
        matrix = vh[-1].reshape(3, 3)
        sides = [float(matrix[2] @ (u, v, 1.0)) for u, v in plane]
        if not (all(side > 0 for side in sides) or all(side < 0 for side in sides)):
            raise PropModelError("The clicked points cannot show one flat surface.")
        self._matrix = matrix / (1.0 if sides[0] > 0 else -1.0)
        self._inverse = np.linalg.inv(self._matrix)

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
