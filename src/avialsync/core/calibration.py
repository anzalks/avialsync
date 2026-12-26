"""Multi-camera calibration in anipose's ``calibration.toml`` form.

A point placed by hand in every camera view becomes a 3D point only through a
calibration: each camera's intrinsics and its pose in one shared world frame.
anipose writes exactly that to ``calibration.toml`` and triangulated the pose
this application shows with it, so reading the same file puts a hand-placed
marker in the same frame and the same units as the ``_eks.csv`` beside it.

**The camera model is OpenCV's**, which is what anipose hands to
``cv2.projectPoints``: ``matrix`` is ``K``, ``distortions`` are
``(k1, k2, p1, p2, k3)``, ``rotation`` is a Rodrigues vector and
``translation`` places the world origin in camera coordinates, so a world point
``X`` lands at ``R @ X + t``. Skew is not part of that model -- OpenCV reads
only ``fx, fy, cx, cy`` from ``K`` -- which is why :func:`fit_camera` fits
without it rather than writing a term every reader would silently drop.

**A fitted calibration is a reconstruction, not a measurement.** When the
original file is lost, :func:`fit_camera` recovers each camera from pairs the
session already holds: the triangulated 3D pose and that camera's own 2D
tracking. It reproduces the projection well -- a few pixels, about the error
anipose itself reports -- but the tracked volume is a few centimetres seen from
tens of centimetres, which does not pin focal length and principal point down
separately. The intrinsics it writes are therefore numbers that project
correctly, not physical properties of the lens, and no distortion is fitted:
the data cannot tell distortion from a focal-length change, and a fitted term
only made the solution wander. ``metadata`` records that it was fitted.

No OpenCV here: the model is a dozen lines of numpy, and ``pip install
avialsync`` must not grow a native dependency for them.

**A camera may carry an image correction** (:class:`ImageCorrection`, D-226):
an affine plus a smooth residual warp applied after the lens model, as a rig's
own camera refinement supplies it. It is part of the camera, so projecting and
triangulating both go through it, and anipose's file never stores it.
"""

from __future__ import annotations

import dataclasses
import tomllib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from functools import cached_property
from pathlib import Path
from typing import Any

import numpy as np
from scipy.optimize import least_squares
from scipy.spatial.transform import Rotation

from avialsync.core.errors import CalibrationError
from avialsync.core.toml_format import toml_key, toml_value, write_atomic

__all__ = [
    "ImageCorrection",
    "CameraModel",
    "Calibration",
    "read_calibration",
    "parse_calibration",
    "same_native_camera",
    "corrected",
    "write_calibration",
    "triangulate",
    "epipolar_curve",
    "fit_camera",
]

#: Pairs used to fit one camera. The solve is over-determined a thousandfold
#: long before this; the cap keeps a long session's fit to a second or two.
_FIT_SAMPLES = 20_000
#: Pairs worse than this share of the fit are dropped before refining, so a
#: mislabelled frame in the tracking does not pull a camera towards it.
_TRIM_PERCENTILE = 90.0
_UNDISTORT_ITERATIONS = 20


@dataclass(frozen=True, eq=False)
class ImageCorrection:
    """An image-space correction applied after a camera's lens model.

    ``pixel = A·p + r(A·p)``: *p* is the native projection, ``A`` the 3x3
    ``affine``, and ``r`` a thin-plate-spline displacement through
    ``control_pixels`` (each displaced by ``displacements`` pixels, fitted with
    ``smoothing``), evaluated on pixels divided by ``scale``. With fewer than
    three non-collinear controls the residual is zero. This is the projection
    the wheel-calibration analysis's ``camera_projection.ProjectionCamera``
    defines, reproduced term for term.
    """

    affine: tuple[tuple[float, float, float], ...]
    control_pixels: tuple[tuple[float, float], ...] = ()
    displacements: tuple[tuple[float, float], ...] = ()
    smoothing: float = 0.0
    scale: float = 720.0
    #: The image size the correction maps into, when it differs from the camera's.
    size: tuple[int, int] | None = None
    #: Who supplied it, for display.
    source: str = ""

    @cached_property
    def _linear(self) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        affine = np.asarray(self.affine, dtype=np.float64)
        linear = affine[:2, :2]
        return linear, affine[:2, 2], np.linalg.inv(linear)

    @cached_property
    def _field(self) -> Any:
        controls = np.asarray(self.control_pixels, dtype=np.float64).reshape(-1, 2)
        if len(controls) < 3:
            return None
        design = np.column_stack([np.ones(len(controls)), controls])
        if np.linalg.matrix_rank(design) != 3:
            return None
        from scipy.interpolate import RBFInterpolator

        return RBFInterpolator(
            controls / self.scale,
            np.asarray(self.displacements, dtype=np.float64).reshape(-1, 2),
            smoothing=self.smoothing,
            kernel="thin_plate_spline",
        )

    def _residual(self, pixels: np.ndarray) -> np.ndarray:
        function = self._field
        if function is None:
            return np.zeros_like(pixels)
        out: np.ndarray = function(pixels / self.scale)
        return out

    def apply(self, pixels: np.ndarray) -> np.ndarray:
        """Native pixels ``(N, 2)`` to corrected pixels."""
        linear, offset, _ = self._linear
        moved: np.ndarray = np.atleast_2d(pixels) @ linear.T + offset
        out: np.ndarray = moved + self._residual(moved)
        return out

    def invert(self, pixels: np.ndarray) -> np.ndarray:
        """Corrected pixels ``(N, 2)`` back to native ones.

        The residual is a few pixels and smooth, so ``u = p - r(u)`` settles
        to well under a thousandth of a pixel in a handful of steps.
        """
        target = np.atleast_2d(np.asarray(pixels, dtype=np.float64))
        moved = target.copy()
        for _ in range(_UNDISTORT_ITERATIONS):
            moved = target - self._residual(moved)
        linear, offset, inverse = self._linear
        native: np.ndarray = (moved - offset) @ inverse.T
        return native


@dataclass(frozen=True)
class CameraModel:
    """One camera: OpenCV intrinsics, distortion, and pose in the world frame."""

    name: str
    size: tuple[int, int]
    matrix: np.ndarray
    distortions: np.ndarray = field(default_factory=lambda: np.zeros(5))
    rotation: np.ndarray = field(default_factory=lambda: np.zeros(3))
    translation: np.ndarray = field(default_factory=lambda: np.zeros(3))
    #: Image-space refinement after the lens model, if the rig supplies one.
    correction: ImageCorrection | None = None

    def rotation_matrix(self) -> np.ndarray:
        """The 3x3 rotation taking world axes to camera axes."""
        # SciPy 1.17 still requests a writable buffer, even though it only reads it.
        # Saved prop cameras share frozen arrays; copy these three coefficients only.
        matrix: np.ndarray = Rotation.from_rotvec(self.rotation.copy()).as_matrix()
        return matrix

    def project(self, points: np.ndarray) -> np.ndarray:
        """Project world points ``(N, 3)`` to pixels ``(N, 2)``, with distortion."""
        world = np.atleast_2d(np.asarray(points, dtype=np.float64))
        camera = world @ self.rotation_matrix().T + self.translation
        normalised = camera[:, :2] / camera[:, 2:3]
        return self.project_normalised(normalised)

    def project_normalised(self, normalised: np.ndarray) -> np.ndarray:
        """Project ideal pinhole coordinates ``(x/z, y/z)`` to pixels ``(N, 2)``."""
        norm = np.atleast_2d(np.asarray(normalised, dtype=np.float64))
        distorted = self._distort(norm)
        fx, fy = self.matrix[0, 0], self.matrix[1, 1]
        cx, cy = self.matrix[0, 2], self.matrix[1, 2]
        pixels: np.ndarray = np.column_stack((fx * distorted[:, 0] + cx, fy * distorted[:, 1] + cy))
        if self.correction is not None:
            pixels = self.correction.apply(pixels)
        return pixels

    def valid_distortion_mask(self, normalised: np.ndarray) -> np.ndarray:
        """Return ``(N,)`` boolean mask where the lens distortion map stays monotonic."""
        norm = np.atleast_2d(np.asarray(normalised, dtype=np.float64))
        finite: np.ndarray = np.isfinite(norm).all(axis=1)
        if not np.any(self.distortions) or not np.any(finite):
            return finite
        k1, k2, p1, p2, k3 = self._coefficients()
        s_limit = _radial_fold_limit(k1, k2, k3)
        out = np.zeros(len(norm), dtype=bool)
        sub = norm[finite]
        x, y = sub[:, 0], sub[:, 1]
        r2 = x * x + y * y
        radial = 1.0 + k1 * r2 + k2 * r2 * r2 + k3 * r2 * r2 * r2
        drad = k1 + 2.0 * k2 * r2 + 3.0 * k3 * r2 * r2
        j_xx = radial + 2.0 * x * x * drad + 2.0 * p1 * y + 6.0 * p2 * x
        j_xy = 2.0 * x * y * drad + 2.0 * p1 * x + 2.0 * p2 * y
        j_yy = radial + 2.0 * y * y * drad + 6.0 * p1 * y + 2.0 * p2 * x
        det = j_xx * j_yy - j_xy * j_xy
        out[finite] = (r2 < s_limit) & (radial > 0.0) & (det > 1e-6)
        return out

    def normalise(self, pixels: np.ndarray) -> np.ndarray:
        """Undo intrinsics and distortion: pixels ``(N, 2)`` to ideal ``x/z, y/z``.

        OpenCV's ``undistortPoints`` fixed-point iteration: the forward model
        has no closed-form inverse, and at the distortion a lab lens shows the
        iteration settles well inside a hundredth of a pixel.
        """
        pixels = np.atleast_2d(np.asarray(pixels, dtype=np.float64))
        if self.correction is not None:
            pixels = self.correction.invert(pixels)
        fx, fy = self.matrix[0, 0], self.matrix[1, 1]
        cx, cy = self.matrix[0, 2], self.matrix[1, 2]
        observed = np.column_stack(((pixels[:, 0] - cx) / fx, (pixels[:, 1] - cy) / fy))
        if not np.any(self.distortions):
            return observed
        k1, k2, p1, p2, k3 = self._coefficients()
        ideal = observed.copy()
        for _ in range(_UNDISTORT_ITERATIONS):
            x, y = ideal[:, 0], ideal[:, 1]
            r2 = x * x + y * y
            radial = 1.0 + k1 * r2 + k2 * r2 * r2 + k3 * r2 * r2 * r2
            dx = 2.0 * p1 * x * y + p2 * (r2 + 2.0 * x * x)
            dy = p1 * (r2 + 2.0 * y * y) + 2.0 * p2 * x * y
            ideal = np.column_stack(
                ((observed[:, 0] - dx) / radial, (observed[:, 1] - dy) / radial)
            )
        return ideal

    def extrinsic(self) -> np.ndarray:
        """``[R | t]``, the 3x4 projection in normalised camera coordinates."""
        return np.column_stack((self.rotation_matrix(), self.translation))

    def _coefficients(self) -> tuple[float, float, float, float, float]:
        padded = np.zeros(5)
        count = min(5, len(self.distortions))
        padded[:count] = self.distortions[:count]
        return (
            float(padded[0]),
            float(padded[1]),
            float(padded[2]),
            float(padded[3]),
            float(padded[4]),
        )

    def _distort(self, normalised: np.ndarray) -> np.ndarray:
        if not np.any(self.distortions):
            return normalised
        k1, k2, p1, p2, k3 = self._coefficients()
        x, y = normalised[:, 0], normalised[:, 1]
        r2 = x * x + y * y
        radial = 1.0 + k1 * r2 + k2 * r2 * r2 + k3 * r2 * r2 * r2
        distorted: np.ndarray = np.column_stack(
            (
                x * radial + 2.0 * p1 * x * y + p2 * (r2 + 2.0 * x * x),
                y * radial + p1 * (r2 + 2.0 * y * y) + 2.0 * p2 * x * y,
            )
        )
        return distorted


def _radial_fold_limit(k1: float, k2: float, k3: float) -> float:
    """Smallest positive ``r^2`` where radial magnification ``d(r_d)/dr`` crosses zero."""
    coeffs = [7.0 * k3, 5.0 * k2, 3.0 * k1, 1.0]
    while len(coeffs) > 1 and abs(coeffs[0]) <= 1e-18:
        coeffs.pop(0)
    if len(coeffs) <= 1:
        return float("inf")
    roots = np.roots(np.asarray(coeffs, dtype=np.float64))
    positive = [float(r.real) for r in roots if abs(float(r.imag)) < 1e-7 and float(r.real) > 0.0]
    return min(positive, default=float("inf"))


@dataclass(frozen=True)
class Calibration:
    """Every camera of one rig, plus what the file says about how it was made."""

    cameras: tuple[CameraModel, ...]
    metadata: dict[str, str | float | bool] = field(default_factory=dict)

    @property
    def names(self) -> tuple[str, ...]:
        """Camera names, in file order."""
        return tuple(camera.name for camera in self.cameras)

    def camera(self, name: str) -> CameraModel | None:
        """Return the camera called *name*, or None."""
        for camera in self.cameras:
            if camera.name == name:
                return camera
        return None


# ── the file ─────────────────────────────────────────────────────────


def read_calibration(path: Path | str) -> Calibration:
    """Read an anipose ``calibration.toml``.

    Raises :class:`CalibrationError` naming what is wrong: a file that cannot
    be read, one with no cameras, or a fisheye camera, whose model this module
    does not implement and must not approximate with the pinhole one.
    """
    path = Path(path)
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as error:
        raise CalibrationError(f"Could not read calibration {path}: {error}") from error
    return parse_calibration(text, path)


def parse_calibration(text: str, path: Path | str = "calibration.toml") -> Calibration:
    """Parse anipose ``calibration.toml`` text; *path* only names it in errors."""
    path = Path(path)
    try:
        document = tomllib.loads(text)
    except tomllib.TOMLDecodeError as error:
        raise CalibrationError(f"Could not read calibration {path}: {error}") from error

    cameras: list[CameraModel] = []
    for key in sorted(k for k in document if k.startswith("cam_")):
        section = document[key]
        if section.get("fisheye", False):
            raise CalibrationError(
                f"Camera {section.get('name', key)} in {path.name} is a fisheye camera, "
                "which AvialSync cannot triangulate yet."
            )
        try:
            width, height = (int(v) for v in section["size"])
            cameras.append(
                CameraModel(
                    name=str(section.get("name", key)),
                    size=(width, height),
                    matrix=np.asarray(section["matrix"], dtype=np.float64).reshape(3, 3),
                    distortions=np.asarray(section.get("distortions", [0.0] * 5), dtype=np.float64),
                    rotation=np.asarray(section["rotation"], dtype=np.float64).reshape(3),
                    translation=np.asarray(section["translation"], dtype=np.float64).reshape(3),
                )
            )
        except (KeyError, TypeError, ValueError) as error:
            raise CalibrationError(f"Camera {key} in {path.name} is incomplete: {error}") from error
    if not cameras:
        raise CalibrationError(f"{path.name} describes no cameras.")
    metadata = document.get("metadata", {})
    if not isinstance(metadata, Mapping):
        raise CalibrationError(f"Metadata in {path.name} must be a TOML table.")
    return Calibration(
        cameras=tuple(cameras),
        metadata={str(k): v for k, v in metadata.items() if isinstance(v, (str, float, int, bool))},
    )


def same_native_camera(a: CameraModel, b: CameraModel) -> bool:
    """Whether *a* and *b* are one camera: name, intrinsics, distortion and pose.

    The image size is not compared: a correction may map into a frame size
    the native calibration never recorded.
    """
    return (
        a.name == b.name
        and np.allclose(a.matrix, b.matrix, rtol=1e-9, atol=1e-9)
        and np.allclose(_padded(a.distortions), _padded(b.distortions), rtol=1e-9, atol=1e-12)
        and np.allclose(a.rotation, b.rotation, rtol=1e-9, atol=1e-9)
        and np.allclose(a.translation, b.translation, rtol=1e-9, atol=1e-9)
    )


def _padded(values: np.ndarray) -> np.ndarray:
    out = np.zeros(5)
    count = min(5, len(values))
    out[:count] = np.asarray(values, dtype=np.float64)[:count]
    return out


def corrected(
    calibration: Calibration, corrections: Sequence[tuple[CameraModel, ImageCorrection]]
) -> Calibration:
    """*calibration* with each correction applied to the native camera it was fitted on.

    A camera whose parameters differ from the correction's native camera is
    left alone, as is one that already carries a correction.
    """
    cameras = []
    for camera in calibration.cameras:
        for native, correction in corrections:
            if camera.correction is None and same_native_camera(camera, native):
                camera = dataclasses.replace(
                    camera, size=correction.size or camera.size, correction=correction
                )
                break
        cameras.append(camera)
    return dataclasses.replace(calibration, cameras=tuple(cameras))


def write_calibration(path: Path | str, calibration: Calibration) -> Path:
    """Write *calibration* as an anipose ``calibration.toml``, atomically.

    Hand-written rather than a TOML library: the layout is a handful of flat
    tables, and matching anipose's own output keeps the file diffable against
    one it wrote.
    """
    path = Path(path)
    lines: list[str] = []
    for index, camera in enumerate(calibration.cameras):
        lines += [
            f"[cam_{index}]",
            f"name = {toml_value(camera.name)}",
            f"size = {toml_value(list(camera.size))}",
            f"matrix = {toml_value(camera.matrix)}",
            f"distortions = {toml_value(camera.distortions)}",
            f"rotation = {toml_value(camera.rotation)}",
            f"translation = {toml_value(camera.translation)}",
            "",
        ]
    lines.append("[metadata]")
    lines += [
        f"{toml_key(key)} = {toml_value(value)}" for key, value in calibration.metadata.items()
    ]
    return write_atomic(path, lines, kind="calibration")


# ── triangulation ────────────────────────────────────────────────────


def triangulate(
    views: Sequence[tuple[CameraModel, tuple[float, float]]],
) -> tuple[np.ndarray, float]:
    """Triangulate one point seen by two or more cameras.

    Linear least squares on undistorted coordinates -- anipose's
    ``triangulate_simple`` -- then the mean reprojection error in pixels, which
    is what anipose writes as ``<point>_error``. Raises
    :class:`CalibrationError` for fewer than two views: one ray has no depth.
    """
    if len(views) < 2:
        raise CalibrationError("A 3D point needs the same marker in at least two cameras.")
    rows: list[np.ndarray] = []
    for camera, pixel in views:
        x, y = camera.normalise(np.asarray([pixel], dtype=np.float64))[0]
        projection = camera.extrinsic()
        rows.append(x * projection[2] - projection[0])
        rows.append(y * projection[2] - projection[1])
    solution = np.linalg.svd(np.asarray(rows))[2][-1]
    if abs(float(solution[3])) <= 1e-12:
        raise CalibrationError("Camera rays are parallel or degenerate and do not intersect.")
    point: np.ndarray = solution[:3] / solution[3]
    errors = [
        float(np.linalg.norm(camera.project(point)[0] - np.asarray(pixel)))
        for camera, pixel in views
    ]
    return point, float(np.mean(errors))


def epipolar_curve(
    source_camera: CameraModel,
    target_camera: CameraModel,
    pixel: tuple[float, float],
    *,
    samples: int = 32,
) -> np.ndarray:
    """Sample the 2D epipolar curve in *target_camera* for a ray through *pixel* in *source_camera*.

    Back-projects *pixel* through *source_camera* (undoing lens distortion and any
    :class:`ImageCorrection`) and projects positive-depth points along that ray
    through *target_camera*. Returns an ``(M, 2)`` array of finite pixel coordinates
    clipped to a generous margin around *target_camera*'s image frame (empty ``(0, 2)``
    when no part of the ray falls in front of *target_camera*).
    """
    x_n, y_n = source_camera.normalise(np.asarray([pixel], dtype=np.float64))[0]
    r_src = source_camera.rotation_matrix()
    r_tgt = target_camera.rotation_matrix()
    center_src = -r_src.T @ source_camera.translation
    center_tgt = -r_tgt.T @ target_camera.translation
    scale = max(
        float(np.linalg.norm(center_src - center_tgt)),
        float(np.linalg.norm(source_camera.translation)),
        1.0,
    )
    depths = np.geomspace(0.05 * scale, 20.0 * scale, max(2, int(samples)))
    ray_cam = np.column_stack((x_n * depths, y_n * depths, depths))
    world = (ray_cam - source_camera.translation) @ r_src
    tgt_cam = world @ r_tgt.T + target_camera.translation
    in_front = tgt_cam[:, 2] > 1e-6
    if not np.any(in_front):
        return np.empty((0, 2), dtype=np.float64)
    projected = target_camera.project(world[in_front])
    width, height = target_camera.size
    margin_x = max(float(width), 1.0) * 0.5
    margin_y = max(float(height), 1.0) * 0.5
    valid = (
        np.isfinite(projected).all(axis=1)
        & (projected[:, 0] >= -margin_x)
        & (projected[:, 0] <= width + margin_x)
        & (projected[:, 1] >= -margin_y)
        & (projected[:, 1] <= height + margin_y)
    )
    return np.asarray(projected[valid], dtype=np.float64)


# ── fitting a camera from 3D↔2D pairs ────────────────────────────────


def _normalising_transform(points: np.ndarray) -> np.ndarray:
    """Hartley normalisation: centre, and scale to unit mean distance."""
    dimension = points.shape[1]
    centre = points.mean(axis=0)
    spread = float(np.linalg.norm(points - centre, axis=1).mean() / np.sqrt(dimension))
    if not np.isfinite(spread) or spread <= 1e-12:
        raise CalibrationError(
            "Point correspondences are collinear or identical and cannot fit a camera."
        )
    transform = np.eye(dimension + 1)
    transform[:dimension, :dimension] /= spread
    transform[:dimension, dimension] = -centre / spread
    return transform


def _direct_linear_transform(world: np.ndarray, pixels: np.ndarray) -> np.ndarray:
    """The 3x4 projection that best maps *world* to *pixels*, linearly."""
    t_world = _normalising_transform(world)
    t_image = _normalising_transform(pixels)
    w = (t_world @ np.column_stack((world, np.ones(len(world)))).T).T
    p = (t_image @ np.column_stack((pixels, np.ones(len(pixels)))).T).T
    system = np.zeros((2 * len(w), 12))
    system[0::2, 4:8] = -w
    system[0::2, 8:] = p[:, 1:2] * w
    system[1::2, 0:4] = w
    system[1::2, 8:] = -p[:, 0:1] * w
    solution = np.linalg.svd(system, full_matrices=False)[2][-1].reshape(3, 4)
    projection: np.ndarray = np.linalg.inv(t_image) @ solution @ t_world
    # Scale is free; the sign is not. Points must sit in front of the camera.
    if np.median(projection[2] @ np.column_stack((world, np.ones(len(world)))).T) < 0:
        projection = -projection
    return projection


def _decompose(projection: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Split ``P = K [R | t]`` by RQ decomposition, with a positive-diagonal K."""
    q, r = np.linalg.qr(np.flipud(projection[:, :3]).T)
    intrinsic = np.flipud(r.T)[:, ::-1]
    rotation = np.flipud(q.T)
    signs = np.diag(np.sign(np.diag(intrinsic)))
    intrinsic = intrinsic @ signs
    rotation = signs @ rotation
    translation = np.linalg.solve(intrinsic, projection[:, 3])
    if np.linalg.det(rotation) < 0:
        rotation, translation = -rotation, -translation
    return intrinsic / intrinsic[2, 2], rotation, translation


def _model_from(name: str, size: tuple[int, int], params: np.ndarray) -> CameraModel:
    fx, fy, cx, cy = params[6:10]
    return CameraModel(
        name=name,
        size=size,
        matrix=np.array([[fx, 0.0, cx], [0.0, fy, cy], [0.0, 0.0, 1.0]]),
        rotation=np.asarray(params[0:3], dtype=np.float64),
        translation=np.asarray(params[3:6], dtype=np.float64),
    )


def fit_camera(
    name: str,
    size: tuple[int, int],
    world: np.ndarray,
    pixels: np.ndarray,
    *,
    seed: int = 0,
) -> tuple[CameraModel, float]:
    """Recover one camera from matching world points and their pixels.

    A linear DLT on a trimmed sample gives the starting point; its skew is
    dropped (see the module docstring) and a robust least-squares refinement
    then fits ``fx, fy, cx, cy`` and the pose. Returns the camera and its median
    reprojection error in pixels over every pair given.

    Raises :class:`CalibrationError` when there are too few finite pairs to
    constrain eleven parameters with any margin.
    """
    world = np.asarray(world, dtype=np.float64).reshape(-1, 3)
    pixels = np.asarray(pixels, dtype=np.float64).reshape(-1, 2)
    finite = np.isfinite(world).all(axis=1) & np.isfinite(pixels).all(axis=1)
    world, pixels = world[finite], pixels[finite]
    if len(world) < 50:
        raise CalibrationError(
            f"Only {len(world)} usable 3D/2D pairs for {name}; at least 50 are needed."
        )
    rng = np.random.default_rng(seed)
    sample = rng.permutation(len(world))[:_FIT_SAMPLES]

    try:
        projection = _direct_linear_transform(world[sample], pixels[sample])
        for _ in range(3):
            projected = np.column_stack((world[sample], np.ones(len(sample)))) @ projection.T
            depths = np.where(np.abs(projected[:, 2:3]) > 1e-12, projected[:, 2:3], 1e-12)
            residual = np.linalg.norm(projected[:, :2] / depths - pixels[sample], axis=1)
            sample = sample[residual <= np.percentile(residual, _TRIM_PERCENTILE)]
            projection = _direct_linear_transform(world[sample], pixels[sample])

        intrinsic, rotation, translation = _decompose(projection)
    except np.linalg.LinAlgError as exc:
        raise CalibrationError(f"Degenerate camera geometry for {name}: {exc}") from exc
    start = np.concatenate(
        (
            Rotation.from_matrix(rotation).as_rotvec(),
            translation,
            [intrinsic[0, 0], intrinsic[1, 1], intrinsic[0, 2], intrinsic[1, 2]],
        )
    )
    fit_world, fit_pixels = world[sample], pixels[sample]

    def residuals(params: np.ndarray) -> np.ndarray:
        projected = _model_from(name, size, params).project(fit_world)
        flat: np.ndarray = (projected - fit_pixels).ravel()
        return flat

    solution = least_squares(
        residuals, start, loss="soft_l1", f_scale=5.0, x_scale="jac", max_nfev=4000
    )
    camera = _model_from(name, size, np.asarray(solution.x))
    error = np.linalg.norm(camera.project(world) - pixels, axis=1)
    return camera, float(np.median(error))
