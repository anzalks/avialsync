"""Camera-click sphere/circle placement controls and projection helpers for BallProp."""

from __future__ import annotations

from collections.abc import Mapping, Sequence

import numpy as np
from PySide6.QtCore import Signal
from PySide6.QtWidgets import QComboBox, QLabel, QPushButton, QVBoxLayout, QWidget

from avialsync.core.calibration import CameraModel
from avialsync.core.errors import PropModelError
from avialsync.core.physical_props import BallProp, BallSurface, LadderPoint, Point3
from avialsync.core.prop_context import PropCamera, PropContext
from avialsync.ui.i18n import tr
from avialsync.ui.prop_overlay import PropPixel

__all__ = [
    "BallPlacementControls",
    "ball_mark_visible_2d",
    "ball_placement_prompt",
    "fit_ball_from_draft_points",
    "is_uncalibrated_2d_ball",
    "make_uncalibrated_ball_context",
    "project_lens_point",
]

_PIXEL_IDENTITY_MATRIX: tuple[tuple[float, ...], ...] = (
    (1.0, 0.0, 0.0),
    (0.0, 1.0, 0.0),
    (0.0, 0.0, 1.0),
)


def make_uncalibrated_ball_context(
    video_source: str,
    camera_name: str,
    size: tuple[int, int] = (1920, 1080),
) -> PropContext:
    """Build a portable 1-camera pixel-space :class:`PropContext` for an uncalibrated ball."""
    w = max(int(size[0]), 1)
    h = max(int(size[1]), 1)
    cam = PropCamera(
        source=video_source or camera_name,
        name=camera_name,
        size=(w, h),
        matrix=_PIXEL_IDENTITY_MATRIX,
        distortions=(0.0, 0.0, 0.0, 0.0),
        rotation=(0.0, 0.0, 0.0),
        translation=(0.0, 0.0, 0.0),
    )
    return PropContext(cameras=(cam,), reference_camera=camera_name)


def _fallback_fit_ball_3d(points_3d: Sequence[Point3]) -> BallSurface:
    if len(points_3d) == 2:
        c = np.asarray(points_3d[0], dtype=np.float64)
        s = np.asarray(points_3d[1], dtype=np.float64)
        r = float(np.linalg.norm(s - c))
        if not np.isfinite(r) or r <= 1e-4:
            raise PropModelError("Ball centre and surface clicks are too close.")
        return BallSurface((float(c[0]), float(c[1]), float(c[2])), r)
    if len(points_3d) < 4:
        raise PropModelError("Click 2 (centre + surface) or at least 4 surface points in 3D.")
    pts = np.asarray(points_3d, dtype=np.float64)
    a_mat = np.column_stack((2.0 * pts, np.ones(len(pts), dtype=np.float64)))
    b_vec = np.sum(pts * pts, axis=1)
    rank = int(np.linalg.matrix_rank(pts - pts[0]))
    if rank < 3:
        raise PropModelError("Ball 3D surface clicks must not be coplanar.")
    sol, *_ = np.linalg.lstsq(a_mat, b_vec, rcond=None)
    cx, cy, cz, d_term = (float(v) for v in sol)
    r_sq = d_term + cx * cx + cy * cy + cz * cz
    if not np.isfinite(r_sq) or r_sq <= 1e-8:
        raise PropModelError("Could not fit a positive-radius 3D sphere from clicks.")
    return BallSurface((cx, cy, cz), float(np.sqrt(r_sq)))


def _fallback_ball_from_circle(
    clicks_xy: Sequence[tuple[float, float]],
    camera: CameraModel | None,
    nominal_radius: float = 50.0,
) -> BallSurface:
    if len(clicks_xy) < 3:
        raise PropModelError("Click at least 3 rim points in one camera.")
    pts = np.asarray(clicks_xy, dtype=np.float64)
    if int(np.linalg.matrix_rank(pts - pts[0])) < 2:
        raise PropModelError("Ball rim clicks must not be collinear.")
    a_mat = np.column_stack((2.0 * pts, np.ones(len(pts), dtype=np.float64)))
    b_vec = np.sum(pts * pts, axis=1)
    sol, *_ = np.linalg.lstsq(a_mat, b_vec, rcond=None)
    cx_px, cy_px, d_term = (float(v) for v in sol)
    r_sq = d_term + cx_px * cx_px + cy_px * cy_px
    r_px = float(np.sqrt(max(r_sq, 0.0)))
    if not np.isfinite(r_px) or r_px <= 1.0:
        raise PropModelError("Ball rim circle radius must exceed 1 pixel.")
    if camera is None:
        return BallSurface((cx_px, cy_px, 0.0), r_px)
    nom_r = float(nominal_radius) if nominal_radius > 0.0 else 50.0
    norm_xy = camera.normalise(np.array([[cx_px, cy_px]], dtype=np.float64))[0]
    fx = float(camera.matrix[0, 0])
    depth = max(nom_r * 1.5, fx * nom_r / r_px)
    cam_pt = np.array([float(norm_xy[0]) * depth, float(norm_xy[1]) * depth, depth], dtype=float)
    rot = camera.rotation_matrix()
    world = rot.T @ (cam_pt - camera.translation)
    return BallSurface((float(world[0]), float(world[1]), float(world[2])), nom_r)


def fit_ball_from_draft_points(
    points: Sequence[LadderPoint],
    *,
    is_3d: bool,
    cameras: Mapping[str, CameraModel],
    nominal_radius: float,
) -> tuple[BallSurface, str] | str:
    """Fit a :class:`BallSurface` from 3D triangulated points or 1-camera 2D rim clicks.

    Returns ``(surface, owning_camera_if_uncalibrated)`` on success, or a translated
    human-readable error message when clicks are incomplete or degenerate.
    """
    try:
        from avialsync.core import ball_fit as core_ball_fit  # type: ignore[attr-defined]

        fit_3d_fn = core_ball_fit.fit_ball_3d
        fit_2d_fn = core_ball_fit.ball_from_camera_circle
    except ImportError:
        fit_3d_fn = _fallback_fit_ball_3d
        fit_2d_fn = _fallback_ball_from_circle

    try:
        if is_3d:
            solved = [pt.resolved(cameras).xyz for pt in points if pt.clicks]
            xyzs = [xyz for xyz in solved if xyz is not None]
            if len(xyzs) not in (2,) and len(xyzs) < 4:
                return tr(
                    "Click 2 points (centre + surface) or at least 4 surface points "
                    "in >= 2 calibrated cameras."
                )
            return fit_3d_fn(xyzs), ""
        clicks = [pt.clicks[0] for pt in points if pt.clicks]
        if len(clicks) < 3:
            return tr("Click at least 3 rim points along the ball silhouette in one camera.")
        cam_name = clicks[0].camera
        same_cam = [(c.x, c.y) for c in clicks if c.camera == cam_name]
        if len(same_cam) < 3:
            return tr("Click at least 3 rim points in the same camera view.")
        cam_model = cameras.get(cam_name)
        surface = fit_2d_fn(same_cam, cam_model, nominal_radius=nominal_radius)
        return surface, ("" if cam_model is not None else cam_name)
    except PropModelError as exc:
        return str(exc)


def ball_placement_prompt(is_3d: bool, step: int) -> str:
    """Human-readable status prompt for active ball placement *step*."""
    if is_3d:
        if step == 0:
            return tr(
                "Click ball point 1 in >= 2 calibrated cameras (centre+surface pair, "
                "or 4+ surface points)."
            )
        return tr(
            "Click ball point {n} in >= 2 calibrated cameras, then Next point or Place."
        ).format(n=step + 1)
    return tr(
        "Click ball rim point {n} (need >= 3 along silhouette in one camera), then Place."
    ).format(n=step + 1)


def project_lens_point(camera: CameraModel | None, point: Point3) -> PropPixel | None:
    """Project 3D *point* into *camera*, honoring positive depth and distortion cone."""
    if camera is None:
        return None
    xyz = np.asarray(point, dtype=np.float64)
    rot = camera.rotation_matrix()
    camera_point = rot @ xyz + camera.translation
    if not np.isfinite(camera_point).all() or float(camera_point[2]) <= 1e-6:
        return None
    norm_xy = (camera_point[:2] / camera_point[2]).reshape(1, 2)
    if not bool(camera.valid_distortion_mask(norm_xy)[0]):
        return None
    pixel = camera.project_normalised(norm_xy)[0]
    if not np.isfinite(pixel).all():
        return None
    return (float(pixel[0]), float(pixel[1]), False)


def is_uncalibrated_2d_ball(
    ball: BallProp,
    cameras: Mapping[str, CameraModel],
) -> bool:
    """Return True when *ball* lives in 1-camera pixel space without 3D calibration."""
    if len(ball.context.cameras) != 1:
        return False
    only = ball.context.cameras[0]
    return only.matrix == _PIXEL_IDENTITY_MATRIX and only.name not in cameras


def ball_mark_visible_2d(
    ball: BallProp,
    mark: Point3,
    camera_name: str,
    camera: CameraModel | None,
    cameras: Mapping[str, CameraModel],
) -> PropPixel | None:
    """Project a ball surface mark, culling marks occluded on the back hemisphere."""
    centre = np.asarray(ball.surface.centre, dtype=np.float64)
    xyz = np.asarray(mark, dtype=np.float64)
    if is_uncalibrated_2d_ball(ball, cameras):
        if ball.context.cameras[0].name != camera_name:
            return None
        if float(xyz[2] - centre[2]) < -1e-6:
            return None
        return (float(xyz[0]), float(xyz[1]), False)
    if camera is None:
        return None
    rot = camera.rotation_matrix()
    cam_pos = -rot.T @ camera.translation
    radial = xyz - centre
    r_norm = float(np.linalg.norm(radial))
    if r_norm > 1e-9 and float(np.dot(radial, cam_pos - xyz)) <= 0.0:
        return None
    return project_lens_point(camera, mark)


class BallPlacementControls(QWidget):
    """Camera-click placement controls for calibrated 3D or 1-camera 2D rim balls."""

    start_requested = Signal()
    previous_point_requested = Signal()
    next_point_requested = Signal()
    undo_click_requested = Signal()
    place_requested = Signal()
    cancel_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setAccessibleName(tr("Ball click placement controls"))
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)

        self.mode = QComboBox(self)
        self.mode.addItem(tr("Single-camera 2D rim circle (3+ rim points)"), "circle_2d")
        self.mode.addItem(tr("Calibrated multi-camera 3D (2 or 4+ points)"), "calibrated_3d")
        self.mode.setAccessibleName(tr("Ball click placement mode"))
        self.mode.setAccessibleDescription(
            tr("Fit ball geometry from 2D silhouette rim clicks or calibrated 3D views.")
        )
        layout.addWidget(self.mode)

        self.start = QPushButton(tr("Click ball rim"), self)
        self.previous_point = QPushButton(tr("Previous ball point"), self)
        self.next_point = QPushButton(tr("Next ball point"), self)
        self.undo_click = QPushButton(tr("Undo ball click"), self)
        self.place = QPushButton(tr("Place ball from clicks"), self)
        self.cancel = QPushButton(tr("Cancel ball clicks"), self)
        for btn, desc in (
            (self.start, tr("Start clicking ball rim or surface points in the camera view(s).")),
            (self.previous_point, tr("Return to the previous ball placement point.")),
            (self.next_point, tr("Advance to the next ball placement point.")),
            (self.undo_click, tr("Undo the most recent ball placement click.")),
            (self.place, tr("Fit ball centre and radius from the recorded camera clicks.")),
            (self.cancel, tr("Discard unfinished ball placement clicks.")),
        ):
            btn.setAccessibleName(btn.text())
            btn.setAccessibleDescription(desc)
            layout.addWidget(btn)

        self.status = QLabel(
            tr("Click 3+ rim points in one camera or 3D points across calibrated views."),
            self,
        )
        self.status.setWordWrap(True)
        layout.addWidget(self.status)

        self.mode.currentIndexChanged.connect(self._sync_mode_labels)
        self.start.clicked.connect(self.start_requested)
        self.previous_point.clicked.connect(self.previous_point_requested)
        self.next_point.clicked.connect(self.next_point_requested)
        self.undo_click.clicked.connect(self.undo_click_requested)
        self.place.clicked.connect(self.place_requested)
        self.cancel.clicked.connect(self.cancel_requested)
        self._sync_mode_labels()

    def is_3d_mode(self) -> bool:
        return bool(self.mode.currentData() == "calibrated_3d")

    def _sync_mode_labels(self) -> None:
        text = tr("Click 3D ball points") if self.is_3d_mode() else tr("Click ball rim")
        self.start.setText(text)
        self.start.setAccessibleName(text)
