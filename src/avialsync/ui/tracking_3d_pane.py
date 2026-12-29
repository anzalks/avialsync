"""Interactive 3D view for cached tracking-coordinate channels."""

from __future__ import annotations

import logging
import math
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
from PySide6.QtCore import QEvent, QObject, QPoint, QPointF, QRect, QRectF, QSize, Qt, Signal
from PySide6.QtGui import (
    QAccessible,
    QAction,
    QColor,
    QContextMenuEvent,
    QMouseEvent,
    QPainter,
    QPaintEvent,
    QPalette,
    QPen,
    QPolygonF,
    QWheelEvent,
)
from PySide6.QtWidgets import (
    QGridLayout,
    QMenu,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from avialsync.core.channel_reader import MappedChannelReader
from avialsync.core.columns import RegularTimes
from avialsync.core.pose import split_channel
from avialsync.core.skeleton import SkeletonEstimate, frame_budget, infer_skeleton
from avialsync.core.timeline import TimeMap
from avialsync.ui.accessible_views import register_painted
from avialsync.ui.cylinder_paint import draw_cylinders
from avialsync.ui.i18n import tr
from avialsync.ui.label_layout import LabelLayout
from avialsync.ui.overlay_registry import default_visible_for
from avialsync.ui.pose_overlay_extras import marker_radius
from avialsync.ui.theme import neutral_on_canvas
from avialsync.ui.tracking_3d_controls import Tracking3DControls
from avialsync.ui.tracking_colors import color_for_point, register_points
from avialsync.ui.tracking_skeleton import (
    BoneMode,
    bone_depths,
    resolve_edges,
    sample_trajectories,
)
from avialsync.ui.zoom_controls import ZOOM_STEP, ZoomControls

_MAX_LABELS = 24
#: Hand-placed markers are hollow and wider than a tracked point, matching the
#: ring the video overlay draws, so the two are never read as the same kind.
_CUSTOM_RADIUS = 7

#: ``t_master -> [(name, xyz)]``: the hand-placed markers on the frame at *t*.
CustomPointSource = Callable[[float], list[tuple[str, np.ndarray]]]
#: ``t_master -> [(ends (N, 2, 3), preview, bar diameter)]``: every wheel's bars at *t*;
#: the diameter, in world units, is None until one is set.
WheelSceneSource = Callable[[float], list[tuple[np.ndarray, bool, float | None]]]
PropSceneSource = Callable[[float], list[tuple[str, tuple[np.ndarray | None, ...], bool]]]
PhysicalFormSceneSource = Callable[
    [float], list[tuple[tuple[tuple[float, float, float], ...], bool]]
]
#: A wheel is structure, not a tracked point: achromatic, and behind the pose.
_WHEEL_WEIGHT = 0.40
_SAMPLE_TOLERANCE_S = 0.1
_GRID_COMPARE_LIMIT = 100_000
logger = logging.getLogger(__name__)

# ── Achromatic structure, stated as distance from the canvas ─────────────
#
# Every one of these was a literal grey, which is a fixed distance from white
# and therefore an arbitrary one from anything else: the same value that read
# as a faint rule on the white canvas this view used to force became the
# brightest mark in the view once the canvas followed the theme.  As a weight
# they mean what they are for on both surfaces (see `theme.neutral_on_canvas`).

#: Outline around a marker, separating it from the canvas and from its neighbours.
_POINT_OUTLINE_WEIGHT = 0.55

#: Bones. A derived skeleton sits one step further back than a declared one.
_DECLARED_BONE_WEIGHT = 0.62
_DERIVED_BONE_WEIGHT = 0.48
#: Largest physically meaningful entry while still allowing unusual coordinate scales.
_MAX_BONE_THICKNESS = 1.0e6

#: The ground-plane grid: present, never competing with the pose on top of it.
_GRID_WEIGHT = 0.30
_GRID_ALPHA = 90

# Landmark name fragments used to orient the view anatomically.
# Matching is substring-based and case-insensitive; unmatched data keeps the
# neutral Z-up default rather than guessing.
_HEAD_HINTS = ("head", "nose", "snout", "skull", "ear", "eye", "beak")
_FOOT_HINTS = ("toe", "foot", "feet", "ankle", "heel", "paw", "hoof")
# Samples used to estimate the anatomical axis; bounded so a long session does
# not turn view setup into a full-trajectory scan.
_ORIENT_SAMPLE_LIMIT = 4096


def _view_matrix(up_axis: int, up_sign: float) -> np.ndarray:
    """Build a right-handed basis whose third row is the chosen 'up' direction.

    Rows map world XYZ onto view XYZ, so ``points @ matrix.T`` puts the
    anatomical vertical on view +Z, which is what the camera math treats as up.
    """
    identity = np.eye(3, dtype=np.float64)
    others = [index for index in range(3) if index != up_axis]
    matrix = np.stack((identity[others[0]], identity[others[1]], identity[up_axis] * up_sign))
    if np.linalg.det(matrix) < 0:
        matrix[[0, 1]] = matrix[[1, 0]]
    return matrix


@dataclass(frozen=True)
class _PointChannels:
    """Memory-mapped coordinate arrays for one named point."""

    name: str
    values: tuple[np.ndarray, np.ndarray, np.ndarray]
    gaps: tuple[np.ndarray, np.ndarray, np.ndarray]


@dataclass(frozen=True)
class _SourceSamples:
    """Tracking points whose coordinates share one source timestamp array.

    ``times`` stays in the source's own time base — mapping a whole trajectory
    to master time would copy it.  ``time_map`` converts the scalar cursor query
    instead, which is what keeps pose sampling inside the ≤2 ms tick budget.
    """

    times: np.ndarray
    points: tuple[_PointChannels, ...]
    time_map: TimeMap


@dataclass(frozen=True)
class PreparedTracking3D:
    """Worker-prepared pose arrays and orientation-specific skeleton estimates."""

    sources: tuple[_SourceSamples, ...]
    mismatched: int
    samples: tuple[tuple[tuple[str, ...], np.ndarray], ...]
    detected_up: tuple[int, bool] | None
    skeletons: dict[tuple[int, bool], SkeletonEstimate]


def prepare_tracking_3d(readers: Iterable[MappedChannelReader]) -> PreparedTracking3D:
    """Open pose arrays and derive skeletons away from the event loop."""
    sources, mismatched = _build_sources(readers)
    samples = tuple(
        sample_trajectories(source.points, frame_budget(len(source.points))) for source in sources
    )
    skeletons: dict[tuple[int, bool], SkeletonEstimate] = {}
    for axis in range(3):
        for inverted in (False, True):
            up = np.eye(3)[axis] * (-1.0 if inverted else 1.0)
            estimates = [infer_skeleton(names, frames, up=up) for names, frames in samples]
            skeletons[axis, inverted] = _combine_skeleton_estimates(estimates)
    return PreparedTracking3D(sources, mismatched, samples, detect_up_axis(sources), skeletons)


def _combine_skeleton_estimates(estimates: Iterable[SkeletonEstimate]) -> SkeletonEstimate:
    """Join per-source estimates without inferring edges across recordings."""
    edges: list[tuple[str, str]] = []
    roots: list[str] = []
    parents: dict[str, str] = {}
    variation: dict[tuple[str, str], float] = {}
    frames_used = 0
    for estimate in estimates:
        edges.extend(estimate.edges)
        roots.extend(estimate.roots)
        parents.update(estimate.parents)
        variation.update(estimate.variation)
        frames_used = max(frames_used, estimate.frames_used)
    return SkeletonEstimate(tuple(edges), tuple(roots), parents, variation, frames_used)


def _coordinate_name(channel_id: str) -> tuple[str, str] | None:
    """Return ``(point_name, axis)`` for a reader that carries only a name.

    The 3D view is fed loose readers -- plotted channels as well as registered
    pose sources -- so it cannot always reach a schema. It uses the one naming
    rule rather than a second copy of it.
    """
    return split_channel(channel_id.lower())


def _nearest_index(times: np.ndarray, target: float) -> int | None:
    """Resolve the active sample index at *target* (last sample with ``pts <= target``)."""
    if len(times) == 0:
        return None
    if (
        target < float(times[0]) - _SAMPLE_TOLERANCE_S
        or target > float(times[-1]) + _SAMPLE_TOLERANCE_S
    ):
        return None
    index = int(np.searchsorted(times, target + 1e-6, side="right")) - 1
    return max(0, min(index, len(times) - 1))


def _same_time_axis(
    reference: MappedChannelReader,
    candidate: MappedChannelReader,
    reference_times: np.ndarray,
    candidate_times: np.ndarray,
) -> bool:
    """Accept only identical sample grids without scanning a long mmap on the UI thread."""
    if len(reference_times) != len(candidate_times):
        return False
    if isinstance(reference_times, RegularTimes) and isinstance(candidate_times, RegularTimes):
        # Verified grids (core.columns): the same record is the same axis.
        return bool(np.array_equal(reference_times.as_record(), candidate_times.as_record()))
    left_reader = getattr(reference, "source_reader", reference)
    right_reader = getattr(candidate, "source_reader", candidate)
    left = left_reader.cache_dir / f"{reference.channel_id}_t.npy"
    right = right_reader.cache_dir / f"{candidate.channel_id}_t.npy"
    try:
        if left.samefile(right):
            return True
    except OSError:
        return False
    return len(reference_times) <= _GRID_COMPARE_LIMIT and bool(
        np.array_equal(reference_times, candidate_times)
    )


def _crosses_gap(times: np.ndarray, gaps: np.ndarray, index: int, target: float) -> bool:
    """Whether the nearest sample would reach across a known missing interval."""
    if target > float(times[index]):
        return bool(gaps[index])
    return index > 0 and target < float(times[index]) and bool(gaps[index - 1])


def _build_sources(
    readers: Iterable[MappedChannelReader],
) -> tuple[tuple[_SourceSamples, ...], int]:
    """Group complete XYZ triplets by source cache and pre-warm their mmap arrays."""
    by_source: dict[Path, dict[str, dict[str, MappedChannelReader]]] = {}
    for reader in readers:
        coordinate = _coordinate_name(reader.channel_id)
        if coordinate is None:
            continue
        point_name, axis = coordinate
        source_points = by_source.setdefault(reader.cache_dir, {})
        source_points.setdefault(point_name, {})[axis] = reader

    sources: list[_SourceSamples] = []
    mismatched = 0
    for source_points in by_source.values():
        points: list[_PointChannels] = []
        reference_times: np.ndarray | None = None
        reference_reader: MappedChannelReader | None = None
        source_time_map = TimeMap()
        for point_name, axes in source_points.items():
            if set(axes) != {"x", "y", "z"}:
                continue
            arrays = [axes[axis].mapped_columns() for axis in ("x", "y", "z")]
            x_reader = axes["x"]
            if reference_times is None:
                reference_times = arrays[0][0]
                reference_reader = x_reader
                source_time_map = getattr(x_reader, "time_map", source_time_map)
            if reference_reader is None or any(
                not _same_time_axis(reference_reader, axes[axis], reference_times, arrays[index][0])
                for index, axis in enumerate(("x", "y", "z"))
            ):
                logger.warning("Skipping 3D point %s with mismatched axis timestamps", point_name)
                mismatched += 1
                continue
            points.append(
                _PointChannels(
                    name=point_name,
                    values=(arrays[0][1], arrays[1][1], arrays[2][1]),
                    gaps=(arrays[0][2], arrays[1][2], arrays[2][2]),
                )
            )
        if reference_times is not None and points:
            sources.append(
                _SourceSamples(
                    times=reference_times,
                    points=tuple(points),
                    time_map=source_time_map,
                )
            )
    return tuple(sources), mismatched


def _mean_axis_position(
    sources: tuple[_SourceSamples, ...], hints: tuple[str, ...]
) -> np.ndarray | None:
    """Mean XYZ of every point whose name matches *hints*, or None if none match."""
    totals = np.zeros(3, dtype=np.float64)
    matched = 0
    for source in sources:
        for point in source.points:
            lowered = point.name.lower()
            if not any(hint in lowered for hint in hints):
                continue
            sample_count = len(point.values[0])
            if sample_count == 0:
                continue
            step = max(1, sample_count // _ORIENT_SAMPLE_LIMIT)
            means = []
            for axis in range(3):
                window = point.values[axis][::step]
                with np.errstate(invalid="ignore"):
                    means.append(np.nanmean(window))
            if not all(np.isfinite(value) for value in means):
                continue
            totals += np.asarray(means, dtype=np.float64)
            matched += 1
    if matched == 0:
        return None
    return totals / matched


def detect_up_axis(sources: tuple[_SourceSamples, ...]) -> tuple[int, bool] | None:
    """Infer which world axis is anatomically vertical, and whether it is flipped.

    Returns ``(axis_index, inverted)`` where *inverted* means larger coordinate
    values are anatomically lower -- the usual case for image-derived
    reconstructions, whose vertical axis grows downward. Returns ``None`` when
    the data carries no recognisable head/foot landmarks, so the caller can keep
    a neutral default instead of guessing (never silently invent).
    """
    head = _mean_axis_position(sources, _HEAD_HINTS)
    foot = _mean_axis_position(sources, _FOOT_HINTS)
    if head is None or foot is None:
        return None
    separation = head - foot
    axis = int(np.argmax(np.abs(separation)))
    if not np.isfinite(separation[axis]) or separation[axis] == 0.0:
        return None
    # head below foot in raw coordinates => the axis grows downward
    return axis, bool(separation[axis] < 0)


#: Height the zoom strip takes in the canvas's bottom-left corner.
_ZOOM_STRIP_HEIGHT = 32


class Tracking3DCanvas(QWidget):
    """Custom-painted current-pose view with mouse orbit and wheel zoom."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setMinimumWidth(0)
        # The canvas is the part of this pane that scales: a pose still reads
        # at 64px, while the header above is fixed chrome that cannot shrink.
        # It was 88px; with a 13 pt application font and a wide 3D font the
        # window then needed 494px, and at 480 the header was the one squeezed.
        # The floor is what a compact workspace can afford -- videos, 3D, plots,
        # Data Streams and the transport all have to fit a 640x480 window. A pane
        # minimum is the window's minimum by proxy.
        self.setMinimumHeight(64)
        register_painted(self, QAccessible.Role.Graphic, self.accessible_value)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAccessibleName(tr("Interactive 3D tracking plot"))
        self.setMouseTracking(True)

        self._sources: tuple[_SourceSamples, ...] = ()
        self._clock_mismatch_count = 0
        self._names: tuple[str, ...] = ()
        self._positions = np.empty((0, 3), dtype=np.float64)
        self._valid = np.empty(0, dtype=bool)
        self._hidden_bodyparts: frozenset[str] = frozenset()
        self._time = 0.0
        #: Hand-placed 3D markers: where to ask, and what it said at ``_time``.
        self._custom_source: CustomPointSource | None = None
        self._custom_points: list[tuple[str, np.ndarray]] = []
        #: Wheels: where to ask, and what it said at ``_time``.
        self._wheel_source: WheelSceneSource | None = None
        self._wheels: list[tuple[np.ndarray, bool, float | None]] = []
        self._prop_source: PropSceneSource | None = None
        self._prop_steps: list[tuple[str, tuple[np.ndarray | None, ...], bool]] = []
        self._physical_form_source: PhysicalFormSceneSource | None = None
        self._physical_form_lines: list[tuple[tuple[tuple[float, float, float], ...], bool]] = []

        # Topology the data declared, and topology derived from its geometry.
        # They are kept apart so a declared skeleton is never diluted by a
        # derived one, and so the view can say which it is drawing.
        self._declared_edges: list[tuple[str, str]] = []
        self._inference_samples: tuple[tuple[tuple[str, ...], np.ndarray], ...] = ()
        self._prepared_skeletons: dict[tuple[int, bool], SkeletonEstimate] = {}
        self._inferred = SkeletonEstimate()
        self._bone_mode = BoneMode.AUTO
        self._active_edges: list[tuple[str, str]] = []
        self._skeleton_is_derived = False
        self._depths: dict[str, int] = {}
        #: Diameter of declared bones in the calibration's coordinate units.
        #: Zero retains the lightweight line representation.
        self._bone_thickness = 0.0
        self._point_labels_visible = default_visible_for("tracking.3d_point_labels")
        self._wheel_visible = default_visible_for("tracking.wheel")
        self._wheel_hidden_visible = default_visible_for("tracking.wheel_hidden")
        self._props_visible = default_visible_for("tracking.props")
        self._physical_form_visible = default_visible_for("tracking.physical_form")

        # Which world axis renders upward. Z-up is the neutral default; loading
        # data with recognisable head/foot landmarks re-orients it.
        self._up_axis = 2
        self._up_inverted = False
        self._up_auto = True
        self._view_basis = _view_matrix(self._up_axis, 1.0)

        self._azimuth = math.radians(40.0)
        self._elevation = math.radians(25.0)
        self._zoom = 1.0
        self._center = np.zeros(3, dtype=np.float64)
        self._radius = 1.0
        self._scene_min = np.zeros(3, dtype=np.float64)
        self._scene_max = np.zeros(3, dtype=np.float64)
        self._has_scene_bounds = False
        self._bounds_held = False
        self._drag_origin: QPoint | None = None
        #: Middle-button pan, in screen pixels from the fitted centre. Held in
        #: screen space rather than world space because the gesture is a screen
        #: one: a drag of ten pixels should move the scene ten pixels whatever
        #: the zoom, which is how the video panes behave.
        self._pan = QPointF()
        self._pan_origin: QPoint | None = None
        self._pan_button: Qt.MouseButton | None = None

        # The same zoom strip as the video and imaging panes, with this view's
        # own zoom: buttons zoom about the scene centre, like the wheel here.
        self.zoom_controls = ZoomControls(self)
        self.zoom_controls.zoom_in_requested.connect(lambda: self.zoom_by(ZOOM_STEP))
        self.zoom_controls.zoom_out_requested.connect(lambda: self.zoom_by(1.0 / ZOOM_STEP))
        self.zoom_controls.reset_requested.connect(self.reset_zoom)
        corner = QGridLayout(self)
        corner.setContentsMargins(0, 0, 0, 0)
        corner.addWidget(
            self.zoom_controls, 0, 0, Qt.AlignmentFlag.AlignBottom | Qt.AlignmentFlag.AlignLeft
        )

    def accessible_value(self) -> str:
        """Points shown and the view angles, read on query."""
        return tr("{n} points; azimuth {az}°, elevation {el}°").format(
            n=self.point_count,
            az=f"{math.degrees(self._azimuth):.0f}",
            el=f"{math.degrees(self._elevation):.0f}",
        )

    @property
    def point_count(self) -> int:
        """Number of complete XYZ points available to the view."""
        return len(self._names)

    @property
    def custom_count(self) -> int:
        """Hand-placed 3D markers shown at the current time."""
        return len(self._custom_points)

    @property
    def custom_points(self) -> list[tuple[str, np.ndarray]]:
        """``(name, xyz)`` of the hand-placed markers shown at the current time."""
        return list(self._custom_points)

    def set_custom_point_source(self, source: CustomPointSource | None) -> None:
        """Ask *source* for the hand-placed markers every time the cursor moves."""
        self._custom_source = source
        self.set_cursor(self._time)

    def set_wheel_source(self, source: WheelSceneSource | None) -> None:
        """Ask *source* for every wheel's bars each time the cursor moves."""
        self._wheel_source = source
        self.set_cursor(self._time)

    def set_prop_source(self, source: PropSceneSource | None) -> None:
        """Ask for solved physical-prop geometry on cursor changes."""
        self._prop_source = source
        self.set_cursor(self._time)

    def set_physical_form_source(self, source: PhysicalFormSceneSource | None) -> None:
        """Ask for mapped physical animal body-form wireframes on cursor changes."""
        self._physical_form_source = source
        self.set_cursor(self._time)

    def _visible_wheels(self) -> list[tuple[np.ndarray, bool, float | None]]:
        if self._wheel_visible or self._wheel_hidden_visible:
            return self._wheels
        return [item for item in self._wheels if item[1]]

    def _visible_props(self) -> list[tuple[str, tuple[np.ndarray | None, ...], bool]]:
        return self._prop_steps if self._props_visible else []

    def _visible_physical_form(self) -> list[tuple[tuple[tuple[float, float, float], ...], bool]]:
        return self._physical_form_lines if self._physical_form_visible else []

    @property
    def has_physical_form(self) -> bool:
        """Whether a mapped physical animal body form is currently active."""
        return bool(self._physical_form_lines)

    @property
    def wheel_count(self) -> int:
        """Wheels drawn at the current time."""
        return len(self._visible_wheels())

    @property
    def scene_available(self) -> bool:
        """Whether the pane has pose points or physical geometry to frame."""
        return bool(
            self.point_count
            or self._custom_points
            or self._visible_wheels()
            or self._visible_props()
            or self._visible_physical_form()
        )

    def _drawn_positions(self) -> np.ndarray:
        """Frame tracked pose points together with visible physical props and wheels."""
        parts: list[np.ndarray] = []
        tracked = self._positions[self._valid]
        if len(tracked):
            parts.append(tracked.reshape(-1, 3))
        if self._custom_points:
            custom = np.asarray([xyz for _, xyz in self._custom_points], dtype=np.float64)
            if len(custom):
                parts.append(custom.reshape(-1, 3))
        for step in self._visible_props():
            positions = step[1]
            for position in positions:
                if position is not None:
                    arr = np.asarray(position, dtype=np.float64).reshape(-1, 3)
                    finite = arr[np.all(np.isfinite(arr), axis=1)]
                    if len(finite):
                        parts.append(finite)
        for pts_3d, _solid in self._visible_physical_form():
            arr = np.asarray(pts_3d, dtype=np.float64).reshape(-1, 3)
            finite = arr[np.all(np.isfinite(arr), axis=1)]
            if len(finite):
                parts.append(finite)
        for ends, _preview, _diameter in self._visible_wheels():
            arr = np.asarray(ends, dtype=np.float64).reshape(-1, 3)
            finite = arr[np.all(np.isfinite(arr), axis=1)]
            if len(finite):
                parts.append(finite)
        return np.vstack(parts) if parts else np.empty((0, 3), dtype=np.float64)

    @property
    def point_names(self) -> tuple[str, ...]:
        """Names of complete XYZ coordinate triplets."""
        return self._names

    @property
    def positions(self) -> np.ndarray:
        """Copy of the currently sampled XYZ positions, including NaN placeholders."""
        return self._positions.copy()

    @property
    def up_axis(self) -> int:
        """Index of the world axis currently rendered upward."""
        return self._up_axis

    @property
    def up_inverted(self) -> bool:
        """Whether larger values on :attr:`up_axis` render downward."""
        return self._up_inverted

    def set_up_axis(self, axis: int, inverted: bool, *, automatic: bool = False) -> None:
        """Choose which world axis renders upward, and its direction.

        Setting this explicitly (``automatic=False``) pins the choice, so later
        data loads do not silently re-orient a view the user has adjusted.
        """
        self._up_axis = int(axis) % 3
        self._up_inverted = bool(inverted)
        self._up_auto = automatic
        self._view_basis = _view_matrix(self._up_axis, -1.0 if self._up_inverted else 1.0)
        self._has_scene_bounds = False
        self._bounds_held = False
        # Re-root the derived skeleton: the topology does not change with the
        # view, but which end of it counts as the top does, and the taper reads
        # backwards if the flow keeps pointing at what is now the bottom.
        self._infer_skeleton()
        self.set_cursor(self._time)
        self.fit_current_pose()

    def _to_view(self, points: np.ndarray) -> np.ndarray:
        """Rotate world coordinates so the anatomical vertical is view +Z."""
        rotated: np.ndarray = np.asarray(points, dtype=np.float64) @ self._view_basis.T
        return rotated

    def set_readers(self, readers: Iterable[MappedChannelReader]) -> None:
        """Select complete XYZ triplets and retain only their mmap-backed arrays."""
        self._sources, self._clock_mismatch_count = _build_sources(readers)
        self._names = tuple(point.name for source in self._sources for point in source.points)
        self._inference_samples = tuple(
            sample_trajectories(source.points, frame_budget(len(source.points)))
            for source in self._sources
        )
        self._prepared_skeletons = {}
        # Colours are decided here, on the whole point set, rather than at paint
        # time: a body part the 2D overlay already named keeps that colour, and
        # one only this view knows about gets its own.
        register_points(self._names)
        self._positions = np.full((len(self._names), 3), np.nan, dtype=np.float64)
        self._valid = np.zeros(len(self._names), dtype=bool)
        self._has_scene_bounds = False
        self._bounds_held = False
        if self._up_auto:
            detected = detect_up_axis(self._sources)
            if detected is not None:
                axis, inverted = detected
                self._up_axis = axis
                self._up_inverted = inverted
                self._view_basis = _view_matrix(axis, -1.0 if inverted else 1.0)
        self._infer_skeleton()
        self.set_cursor(self._time)

    def set_prepared(self, prepared: PreparedTracking3D) -> None:
        """Install arrays and estimates produced by a registered worker."""
        self._sources = prepared.sources
        self._clock_mismatch_count = prepared.mismatched
        self._names = tuple(point.name for source in self._sources for point in source.points)
        self._inference_samples = prepared.samples
        self._prepared_skeletons = prepared.skeletons
        register_points(self._names)
        self._positions = np.full((len(self._names), 3), np.nan, dtype=np.float64)
        self._valid = np.zeros(len(self._names), dtype=bool)
        self._has_scene_bounds = False
        self._bounds_held = False
        if self._up_auto and prepared.detected_up is not None:
            self._up_axis, self._up_inverted = prepared.detected_up
            self._view_basis = _view_matrix(self._up_axis, -1.0 if self._up_inverted else 1.0)
        self._infer_skeleton()
        self.set_cursor(self._time)

    def set_skeleton(self, edges: list[tuple[str, str]]) -> None:
        """Set the skeleton edges the data itself declared.

        Each edge is a ``(name_a, name_b)`` pair referencing point names. Names
        are resolved against the points actually loaded, so an edge a loader
        prefixed differently still lands; an edge whose endpoints are missing or
        ambiguous is skipped. Topology is never invented from names —
        an empty list means the data declared none, which in ``BoneMode.AUTO``
        hands the view over to the geometry-derived estimate.
        """
        self._declared_edges = list(edges)
        self._refresh_bones()

    def set_bone_mode(self, mode: BoneMode) -> None:
        """Choose between declared, derived, and no skeleton."""
        self._bone_mode = mode
        self._refresh_bones()

    @property
    def bone_mode(self) -> BoneMode:
        """Which skeleton the view is currently drawing."""
        return self._bone_mode

    @property
    def declared_skeleton(self) -> list[tuple[str, str]]:
        """Copy of the skeleton the session declared, before name resolution."""
        return list(self._declared_edges)

    @property
    def inferred_skeleton(self) -> SkeletonEstimate:
        """The geometry-derived estimate for the loaded points."""
        return self._inferred

    @property
    def skeleton_edges(self) -> list[tuple[str, str]]:
        """Edges the view draws right now, parent first where a flow is known."""
        return list(self._active_edges)

    @property
    def skeleton_is_derived(self) -> bool:
        """Whether the drawn skeleton came from geometry rather than the data."""
        return self._skeleton_is_derived

    @property
    def point_labels_visible(self) -> bool:
        """Whether tracked body-part names are drawn in this scene."""
        return self._point_labels_visible

    def set_point_labels_visible(self, visible: bool) -> None:
        """Apply the registered 3D label layer to widget and snapshot rendering."""
        if self._point_labels_visible != visible:
            self._point_labels_visible = visible
            self.update()

    def set_wheel_visible(self, visible: bool, hidden_bars: bool | None = None) -> None:
        """Apply registered wheel overlay visibility to 3D rendering."""
        next_vis = bool(visible)
        next_hid = self._wheel_hidden_visible if hidden_bars is None else bool(hidden_bars)
        if self._wheel_visible != next_vis or self._wheel_hidden_visible != next_hid:
            self._wheel_visible = next_vis
            self._wheel_hidden_visible = next_hid
            self.update()

    def set_props_visible(self, visible: bool) -> None:
        """Apply registered physical-props overlay visibility to 3D rendering."""
        next_vis = bool(visible)
        if self._props_visible != next_vis:
            self._props_visible = next_vis
            self.update()

    def set_physical_form_visible(self, visible: bool) -> None:
        """Apply registered physical animal body-form overlay visibility to 3D rendering."""
        next_vis = bool(visible)
        if self._physical_form_visible != next_vis:
            self._physical_form_visible = next_vis
            self.update()

    @property
    def bone_thickness(self) -> float:
        """Diameter of declared bones in the calibration's coordinate units."""
        return self._bone_thickness

    def set_bone_thickness(self, thickness: float) -> None:
        """Set the declared-bone diameter in the calibration's coordinate units."""
        value = float(thickness)
        if not np.isfinite(value):
            raise ValueError("Bone thickness must be finite")
        value = float(np.clip(value, 0.0, _MAX_BONE_THICKNESS))
        if value == self._bone_thickness:
            return
        self._bone_thickness = value
        self.update()

    def _infer_skeleton(self) -> None:
        """Derive topology per source, from the strided samples taken on load.

        Per source, never across them: two caches share no timestamp array, so a
        pair drawn from both would be compared at times that never coincided.
        """
        prepared = self._prepared_skeletons.get((self._up_axis, self._up_inverted))
        if prepared is None:
            up = np.eye(3)[self._up_axis] * (-1.0 if self._up_inverted else 1.0)
            prepared = _combine_skeleton_estimates(
                infer_skeleton(names, samples, up=up) for names, samples in self._inference_samples
            )
        self._inferred = prepared
        self._refresh_bones()

    def _refresh_bones(self) -> None:
        """Resolve the mode into the edge list and taper depths the painter uses."""
        declared = resolve_edges(self._declared_edges, self._names)
        if self._bone_mode is BoneMode.OFF:
            active: list[tuple[str, str]] = []
            derived = False
        elif self._bone_mode is BoneMode.DETECTED or not declared:
            active = list(self._inferred.edges)
            derived = bool(active)
        else:
            active = declared
            derived = False
        self._active_edges = active
        self._skeleton_is_derived = derived
        self._depths = bone_depths(active, self._inferred.roots) if derived else {}
        self.update()

    def set_cursor(self, t_master: float) -> None:
        """Sample and display the pose nearest to the master-clock time."""
        self._time = t_master
        position_index = 0
        for source in self._sources:
            source_time = source.time_map.to_source(t_master)
            sample_index = _nearest_index(source.times, source_time)
            for point in source.points:
                values = np.full(3, np.nan, dtype=np.float64)
                if sample_index is not None:
                    for axis in range(3):
                        if not _crosses_gap(
                            source.times, point.gaps[axis], sample_index, source_time
                        ):
                            values[axis] = point.values[axis][sample_index]
                self._positions[position_index] = values
                position_index += 1
        self._valid = np.all(np.isfinite(self._positions), axis=1)
        if self._hidden_bodyparts and self._names:
            for idx, pt_name in enumerate(self._names):
                if pt_name in self._hidden_bodyparts:
                    self._valid[idx] = False
        self._custom_points = []
        if self._custom_source is not None:
            self._custom_points = [
                (name, np.asarray(xyz, dtype=np.float64))
                for name, xyz in self._custom_source(t_master)
                if np.all(np.isfinite(xyz))
            ]
        # Not part of the scene bounds: a wheel is several times the animal's
        # size, and fitting the view to it would shrink the pose to a speck.
        self._wheels = [] if self._wheel_source is None else self._wheel_source(t_master)
        self._prop_steps = [] if self._prop_source is None else self._prop_source(t_master)
        self._physical_form_lines = (
            [] if self._physical_form_source is None else self._physical_form_source(t_master)
        )
        self._expand_scene_bounds()
        self.update()

    def fit_current_pose(self) -> None:
        """Fit the camera to the valid points at the current master time.

        Fitting also *holds* the scale. Bounds otherwise grow with every pose
        the cursor passes, and since the projection divides by the resulting
        radius, the whole scene quietly shrank as the animal moved -- a point
        the rig holds still, like a head bar, drifted across the pane and
        nothing in the view said why. Fit View means fit to this and stay
        there; loading different tracking releases the hold.
        """
        valid_positions = self._to_view(self._drawn_positions())
        if len(valid_positions) == 0:
            return
        self._scene_min = np.min(valid_positions, axis=0)
        self._scene_max = np.max(valid_positions, axis=0)
        self._has_scene_bounds = True
        self._bounds_held = True
        self._update_camera_bounds()
        self._zoom = 1.0
        self._pan = QPointF()
        self.update()

    def reset_view(self) -> None:
        """Restore the default orbit and fit the current pose."""
        self._azimuth = math.radians(40.0)
        self._elevation = math.radians(25.0)
        self.fit_current_pose()

    def _expand_scene_bounds(self) -> None:
        """Widen the camera bounds to include the current pose, unless held."""
        if self._bounds_held:
            return
        valid_positions = self._to_view(self._drawn_positions())
        if len(valid_positions) == 0:
            return
        current_min = np.min(valid_positions, axis=0)
        current_max = np.max(valid_positions, axis=0)
        if self._has_scene_bounds:
            self._scene_min = np.minimum(self._scene_min, current_min)
            self._scene_max = np.maximum(self._scene_max, current_max)
        else:
            self._scene_min = current_min
            self._scene_max = current_max
            self._has_scene_bounds = True
        self._update_camera_bounds()

    def _update_camera_bounds(self) -> None:
        self._center = (self._scene_min + self._scene_max) / 2.0
        span = self._scene_max - self._scene_min
        self._radius = max(float(np.max(span)) * 0.65, 1e-6)

    def _camera_basis(self) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        cos_elevation = math.cos(self._elevation)
        direction = np.array(
            [
                cos_elevation * math.cos(self._azimuth),
                cos_elevation * math.sin(self._azimuth),
                math.sin(self._elevation),
            ]
        )
        right = np.array([-math.sin(self._azimuth), math.cos(self._azimuth), 0.0])
        up = np.cross(direction, right)
        return right, up, direction

    def _target_size(self, width: int | None, height: int | None) -> tuple[int, int]:
        """Resolve a render target, defaulting to the widget's own size."""
        return (
            self.width() if width is None else width,
            self.height() if height is None else height,
        )

    def _project(
        self, points: np.ndarray, width: int | None = None, height: int | None = None
    ) -> tuple[np.ndarray, np.ndarray]:
        """Project world points to screen; the anatomical vertical maps to screen up."""
        return self._project_view(self._to_view(points), width, height)

    def _project_view(
        self, view_points: np.ndarray, width: int | None = None, height: int | None = None
    ) -> tuple[np.ndarray, np.ndarray]:
        """Project points already expressed in view space (see :meth:`_to_view`).

        The target size is a parameter rather than the widget's own, so an
        export can re-project the same pose into a differently shaped tile
        instead of magnifying a capture of this one.
        """
        target_width, target_height = self._target_size(width, height)
        right, up, direction = self._camera_basis()
        relative = np.asarray(view_points, dtype=np.float64) - self._center
        scale = 0.38 * min(target_width, target_height) * self._zoom / self._radius
        screen = np.column_stack((relative @ right, relative @ up))
        screen *= scale
        screen[:, 0] += target_width / 2.0 + self._pan.x()
        screen[:, 1] = target_height / 2.0 - screen[:, 1] + self._pan.y()
        return screen, relative @ direction

    def changeEvent(self, event: QEvent) -> None:
        """Repaint when the appearance changes.

        Qt repaints its own widgets on a palette change; a widget that paints
        itself has to ask. Without this the pose kept the previous theme's
        canvas until something else happened to invalidate it — a resize, a
        rotate, or the next tracking sample.
        """
        super().changeEvent(event)
        if event.type() in (QEvent.Type.PaletteChange, QEvent.Type.ApplicationPaletteChange):
            self.update()

    def paintEvent(self, event: QPaintEvent) -> None:
        """Draw a bounded current pose; trajectory history is never rendered here."""
        del event
        painter = QPainter(self)
        self.render_scene(painter, self.width(), self.height())

    def render_scene(self, painter: QPainter, width: int, height: int) -> None:
        """Draw the current pose into a target of arbitrary size.

        The single painting authority for this view: :meth:`paintEvent` is a
        call to it at the widget's own size, and a snapshot export is the same
        call at the size its tile wants.  Nothing draws a second version of the
        pose.
        """
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        bounds = QRect(0, 0, width, height)
        palette = self.palette()
        painter.fillRect(bounds, palette.color(QPalette.ColorRole.Base))
        self._draw_grid(painter, width, height, palette)

        self._draw_wheels(painter, width, height, palette)
        self._draw_props(painter, width, height, palette)
        self._draw_physical_form(painter, width, height)
        valid_indices = np.flatnonzero(self._valid)
        if len(valid_indices) == 0 and (
            self._custom_points
            or self._visible_wheels()
            or self._visible_props()
            or self._visible_physical_form()
        ):
            self._draw_custom_points(painter, width, height, palette)
            self._draw_corner_axes(painter, width, height)
            return
        if len(valid_indices) == 0:
            painter.setPen(palette.color(QPalette.ColorRole.PlaceholderText))
            message = (
                "Load tracking channels ending in _x, _y, and _z"
                if self.point_count == 0
                else "No 3D tracking at the current time"
            )
            painter.drawText(bounds, Qt.AlignmentFlag.AlignCenter, message)
            self._draw_corner_axes(painter, width, height)
            return

        # Build a name→screen-position map for skeleton drawing.
        screen, depth = self._project(self._positions[valid_indices], width, height)
        name_to_pose: dict[str, tuple[np.ndarray, float, np.ndarray]] = {}
        for i, vi in enumerate(valid_indices):
            point_index = int(vi)
            name_to_pose[self._names[point_index]] = (
                screen[i],
                float(depth[i]),
                self._positions[point_index],
            )

        # Draw skeleton edges behind the points.
        self._draw_skeleton(painter, name_to_pose, palette, self._pixels_per_unit(width, height))

        # Draw points depth-sorted (back to front).
        # Solved once rather than per point: it is the same colour for every
        # marker and this loop runs on the paint path.
        outline = QPen(neutral_on_canvas(palette, _POINT_OUTLINE_WEIGHT), 1)
        label_color = palette.color(QPalette.ColorRole.Text)
        pt_radius = marker_radius()
        label_dx = pt_radius + 3
        order = np.argsort(depth)
        for draw_order in order:
            point_index = int(valid_indices[draw_order])
            x, y = screen[draw_order]
            color = color_for_point(self._names[point_index])
            painter.setPen(outline)
            painter.setBrush(_qcolor(color))
            painter.drawEllipse(QPoint(round(float(x)), round(float(y))), pt_radius, pt_radius)
            if self._point_labels_visible and len(valid_indices) <= _MAX_LABELS:
                painter.setPen(label_color)
                painter.drawText(
                    round(float(x)) + label_dx, round(float(y)) - 5, self._names[point_index]
                )

        self._draw_custom_points(painter, width, height, palette)
        self._draw_corner_axes(painter, width, height)

    def _draw_physical_form(self, painter: QPainter, width: int, height: int) -> None:
        """Draw the mapped physical animal skeleton (solid + dots) and body ellipse (dashed)."""
        from avialsync.ui.cvd import palette_for_surface

        lines = self._visible_physical_form()
        if not lines:
            return
        cvd = palette_for_surface(self.palette().color(QPalette.ColorRole.Base).lightness() < 128)
        solid_col = QColor(*cvd[0], 235)
        dash_col = QColor(*cvd[2], 215)
        for pts_3d, is_solid in lines:
            arr = np.asarray(pts_3d, dtype=np.float64)
            finite = np.all(np.isfinite(arr), axis=1)
            if int(np.count_nonzero(finite)) < 2:
                continue
            screen, _depth = self._project(arr[finite], width, height)
            pts_2d = [QPointF(float(x), float(y)) for x, y in screen]
            pen = QPen(
                solid_col if is_solid else dash_col,
                2.2 if is_solid else 1.6,
                Qt.PenStyle.SolidLine if is_solid else Qt.PenStyle.DashLine,
            )
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawPolyline(QPolygonF(pts_2d))
            if is_solid:
                painter.setBrush(solid_col)
                for pt in pts_2d:
                    painter.drawEllipse(pt, 3.0, 3.0)

    def _draw_props(self, painter: QPainter, width: int, height: int, palette: QPalette) -> None:
        """Draw only solved step points, without bridging unsolved ones."""
        visible_props = self._visible_props()
        if not visible_props:
            return
        color = neutral_on_canvas(palette, _WHEEL_WEIGHT)
        mesh_color = QColor(color)
        mesh_color.setAlpha(170)
        backing = QColor(palette.color(QPalette.ColorRole.Base))
        backing.setAlpha(215)
        # Keep names off the axis gizmo and the orbit readout in the corners.
        corners = (
            QRectF(0, height - 96, 96, 96),
            QRectF(width - 200, height - 26, 200, 26),
        )
        labels = LabelLayout(painter, QRectF(4, 4, width - 8, height - 8), corners, backing=backing)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        for step in visible_props:
            label, positions, closed = step[0], step[1], step[2]
            is_solid = bool(step[3]) if len(step) > 3 else bool(getattr(step, "is_solid", True))
            surface_face = is_solid and not label and closed and len(positions) == 4
            mesh_line = surface_face or not label or len(positions) > 8 or not is_solid
            screen: list[QPointF | None] = []
            for position in positions:
                if position is None:
                    screen.append(None)
                else:
                    xy, _depth = self._project(position.reshape(1, 3), width, height)
                    screen.append(QPointF(float(xy[0, 0]), float(xy[0, 1])))
            if surface_face and all(point is not None for point in screen):
                fill = QColor(color)
                fill.setAlpha(55)
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(fill)
                painter.drawPolygon(QPolygonF([point for point in screen if point is not None]))
                painter.setBrush(Qt.BrushStyle.NoBrush)
            pen = QPen(mesh_color if mesh_line else color, 1 if mesh_line else 2)
            if not is_solid:
                pen.setStyle(Qt.PenStyle.DashLine)
            painter.setPen(pen)
            half = 2 if len(screen) >= 2 and not closed else 4
            for index, point in enumerate(screen):
                if point is None:
                    continue
                if not mesh_line and is_solid:
                    painter.drawRect(
                        QRect(round(point.x()) - half, round(point.y()) - half, half * 2, half * 2)
                    )
                    labels.mark(point)
                following = index + 1 if index + 1 < len(screen) else 0 if closed else -1
                other = screen[following] if following >= 0 else None
                if other is not None:
                    painter.drawLine(point, other)
                    labels.line(point, other)
            visible = [point for point in screen if point is not None]
            if label.strip() and visible:
                # A rung is named at its right-hand end, an outline outside its right edge.
                anchor = (
                    max(visible, key=lambda point: point.x()) if len(visible) > 1 else visible[0]
                )
                labels.label(anchor, label, color)
        labels.draw()

    def _draw_wheels(self, painter: QPainter, width: int, height: int, palette: QPalette) -> None:
        """Each wheel: its bars, and the two rims through their ends; dashed until accepted.

        With a bar diameter set, the bars are solid cylinders drawn over
        the rims, so a rim is seen passing behind the bars it joins.
        """
        visible_wheels = self._visible_wheels()
        if not visible_wheels:
            return
        color = neutral_on_canvas(palette, _WHEEL_WEIGHT)
        # The view is orthographic, so one world length is one screen length.
        target_width, target_height = self._target_size(width, height)
        pixels_per_unit = 0.38 * min(target_width, target_height) * self._zoom / self._radius
        for ends, preview, diameter in visible_wheels:
            count = len(ends)
            if count == 0:
                continue
            screen, depth = self._project(ends.reshape(-1, 3), width, height)
            points = [QPointF(float(x), float(y)) for x, y in screen]
            bar_width = (diameter or 0.0) * pixels_per_unit
            solid = bar_width > 1.0
            pen = QPen(color, 1)
            if preview:
                pen.setStyle(Qt.PenStyle.DashLine)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            for side in (0, 1):
                rim = [points[2 * bar + side] for bar in range(count)]
                painter.drawPolyline([*rim, rim[0]])
            if solid:
                pairs = screen.reshape(-1, 2, 2)
                depths = depth.reshape(-1, 2)
                draw_cylinders(
                    painter,
                    pairs[:, 0],
                    pairs[:, 1],
                    depths[:, 0],
                    depths[:, 1],
                    np.linalg.norm(ends[:, 1] - ends[:, 0], axis=1),
                    bar_width,
                    color,
                )
                continue
            painter.setPen(pen)
            for bar in range(count):
                painter.drawLine(points[2 * bar], points[2 * bar + 1])

    def _draw_custom_points(
        self, painter: QPainter, width: int, height: int, palette: QPalette
    ) -> None:
        """Hand-placed markers: hollow rings on top of the pose, always named."""
        if not self._custom_points:
            return
        positions = np.asarray([xyz for _, xyz in self._custom_points], dtype=np.float64)
        screen, _ = self._project(positions, width, height)
        outline = QPen(neutral_on_canvas(palette, _POINT_OUTLINE_WEIGHT), 4)
        label_color = palette.color(QPalette.ColorRole.Text)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        for (name, _), (x, y) in zip(self._custom_points, screen, strict=True):
            centre = QPoint(round(float(x)), round(float(y)))
            painter.setPen(outline)
            painter.drawEllipse(centre, _CUSTOM_RADIUS, _CUSTOM_RADIUS)
            painter.setPen(QPen(_qcolor(color_for_point(name)), 2))
            painter.drawEllipse(centre, _CUSTOM_RADIUS, _CUSTOM_RADIUS)
            painter.setPen(label_color)
            painter.drawText(centre.x() + _CUSTOM_RADIUS + 2, centre.y() - 5, name)

    def _draw_skeleton(
        self,
        painter: QPainter,
        name_to_pose: dict[str, tuple[np.ndarray, float, np.ndarray]],
        palette: QPalette,
        pixels_per_unit: float,
    ) -> None:
        """Draw the bones in force, tapering a derived skeleton along its flow.

        A derived skeleton is drawn dashed and tapering outward from its root,
        so it never passes for topology the recording declared: the reader can
        see at a glance that these bones are AvialSync's reading of the
        geometry, and which way that reading runs.

        Achromatic on purpose, so the bones never compete with the marker
        colours the points carry — and a derived skeleton sits one step back
        from a declared one, which is a second, quieter way of saying the same
        thing the dashes say.
        """
        if not self._active_edges:
            return
        weight = _DERIVED_BONE_WEIGHT if self._skeleton_is_derived else _DECLARED_BONE_WEIGHT
        color = neutral_on_canvas(palette, weight)
        if self._bone_thickness and not self._skeleton_is_derived:
            self._draw_solid_bones(painter, name_to_pose, color, pixels_per_unit)
            return
        for name_a, name_b in self._active_edges:
            pose_a = name_to_pose.get(name_a)
            pose_b = name_to_pose.get(name_b)
            if pose_a is None or pose_b is None:
                continue
            screen_a, _depth_a, _world_a = pose_a
            screen_b, _depth_b, _world_b = pose_b
            pen = QPen(color, self._bone_width(name_a, pixels_per_unit))
            if self._skeleton_is_derived:
                pen.setStyle(Qt.PenStyle.DashLine)
            painter.setPen(pen)
            painter.drawLine(
                QPointF(float(screen_a[0]), float(screen_a[1])),
                QPointF(float(screen_b[0]), float(screen_b[1])),
            )

    def _draw_solid_bones(
        self,
        painter: QPainter,
        name_to_pose: dict[str, tuple[np.ndarray, float, np.ndarray]],
        color: QColor,
        pixels_per_unit: float,
    ) -> None:
        """Draw declared bones as shaded cylinders, like measured wheel bars."""
        starts: list[np.ndarray] = []
        ends: list[np.ndarray] = []
        start_depths: list[float] = []
        end_depths: list[float] = []
        lengths: list[float] = []
        for name_a, name_b in self._active_edges:
            pose_a = name_to_pose.get(name_a)
            pose_b = name_to_pose.get(name_b)
            if pose_a is None or pose_b is None:
                continue
            screen_a, depth_a, world_a = pose_a
            screen_b, depth_b, world_b = pose_b
            starts.append(screen_a)
            ends.append(screen_b)
            start_depths.append(depth_a)
            end_depths.append(depth_b)
            lengths.append(float(np.linalg.norm(world_b - world_a)))
        if not starts:
            return
        draw_cylinders(
            painter,
            np.asarray(starts),
            np.asarray(ends),
            np.asarray(start_depths),
            np.asarray(end_depths),
            np.asarray(lengths),
            self._bone_thickness * pixels_per_unit,
            color,
        )

    def _bone_width(self, parent: str, pixels_per_unit: float) -> float:
        """Thin a bone as it runs further from the root it was flowed out from."""
        thickness = self._bone_thickness * pixels_per_unit
        if not self._skeleton_is_derived:
            return max(2.0, thickness)
        return max(1.0, 3.0 - 0.5 * self._depths.get(parent, 0), thickness)

    def _pixels_per_unit(self, width: int, height: int) -> float:
        """Return this target's orthographic pixel scale for one scene unit."""
        return 0.38 * min(width, height) * self._zoom / self._radius

    def _draw_grid(self, painter: QPainter, width: int, height: int, palette: QPalette) -> None:
        """Draw a faint ground-plane grid behind the pose.

        Faint *relative to its canvas*, which a literal light grey is not: on a
        dark canvas the same ``#c8c8c8`` stopped being a background rule and
        became the brightest thing in the view.
        """
        if not self._has_scene_bounds:
            return
        grid_color = neutral_on_canvas(palette, _GRID_WEIGHT)
        grid_color.setAlpha(_GRID_ALPHA)
        painter.setPen(QPen(grid_color, 1))

        radius = self._radius
        grid_points: list[np.ndarray] = []
        for step in np.linspace(-radius, radius, 7):
            grid_points.extend(
                [
                    self._center + np.array([-radius, step, 0.0]),
                    self._center + np.array([radius, step, 0.0]),
                    self._center + np.array([step, -radius, 0.0]),
                    self._center + np.array([step, radius, 0.0]),
                ]
            )
        # Grid points are constructed around the view-space centre already.
        grid_screen, _ = self._project_view(np.asarray(grid_points), width, height)
        for index in range(0, len(grid_screen), 2):
            start = grid_screen[index]
            end = grid_screen[index + 1]
            painter.drawLine(
                round(float(start[0])),
                round(float(start[1])),
                round(float(end[0])),
                round(float(end[1])),
            )

    def _draw_corner_axes(self, painter: QPainter, width: int, height: int) -> None:
        """Draw a compact orientation indicator in the bottom-left corner."""
        # `width` positions the orbit readout against the right edge; the triad
        # itself is anchored to the left one.
        right, up, _direction = self._camera_basis()
        ax_len = 28  # pixels
        margin = 40
        cx = margin
        # Raised clear of the zoom strip, which holds the corner below it.
        cy = height - margin - _ZOOM_STRIP_HEIGHT

        # Unit world axes carried into view space, so the labels keep naming the
        # source coordinate system even when a different axis renders upward.
        axes_3d = self._to_view(np.eye(3))
        labels = ("X", "Y", "Z")
        colors = ((220, 70, 70), (70, 180, 90), (70, 120, 230))
        for i in range(3):
            dx = float(np.dot(axes_3d[i], right)) * ax_len
            dy = -float(np.dot(axes_3d[i], up)) * ax_len  # screen Y is flipped
            painter.setPen(QPen(_qcolor(colors[i]), 2))
            painter.drawLine(cx, cy, round(cx + dx), round(cy + dy))
            painter.drawText(round(cx + dx * 1.25) - 3, round(cy + dy * 1.25) + 4, labels[i])

        self._draw_orientation_readout(painter, width, height)

    def _draw_orientation_readout(self, painter: QPainter, width: int, height: int) -> None:
        """State the orbit in numbers, beside the axes it applies to.

        The triad shows which way the world is pointing; it does not say how
        far the camera has been turned to get there. That mattered the moment
        anyone tried to reproduce a view: a screenshot of this pane records its
        orientation only as a picture, so matching it again meant dragging
        until it looked right. The figures are what the capture harness takes
        as ``--azimuth`` and ``--elevation``, in the same units.
        """
        # Right-aligned, in the corner opposite the triad. On the left it sat
        # under the axes and read as a label for them; the figures describe the
        # camera, not the world arrows, and the two are easier to tell apart at
        # opposite ends of the same edge.
        readout = self._orientation_readout()
        painter.setPen(QPen(self.palette().color(QPalette.ColorRole.WindowText), 1))
        text_width = painter.fontMetrics().horizontalAdvance(readout)
        painter.drawText(max(12, width - text_width - 12), height - 10, readout)

    def _orientation_readout(self) -> str:
        """The orbit as text. Separate from painting so it can be asserted on.

        Azimuth is wrapped to a single turn: orbiting is a drag that accumulates,
        so after a few passes the raw angle is several thousand degrees and
        naming it that way would be arithmetic rather than a bearing.
        """
        centre = (
            f"  x {self._pan.x():+.0f}  y {self._pan.y():+.0f}" if not self._pan.isNull() else ""
        )
        return (
            f"az {math.degrees(self._azimuth) % 360:.0f}°  "
            f"el {math.degrees(self._elevation):.0f}°  "
            f"{self._zoom:.2f}×{centre}"
        )

    def set_hidden_bodyparts(self, hidden: set[str] | frozenset[str]) -> None:
        """Hide filtered body parts in the 3D pose view."""
        frozen = frozenset(hidden)
        if frozen == self._hidden_bodyparts:
            return
        self._hidden_bodyparts = frozen
        self.set_cursor(self._time)

    def set_orthographic_preset(self, preset: str) -> None:
        """Snap camera orbit to ``'top'``, ``'side'``, or ``'front'`` orthographic view."""
        key = preset.strip().lower()
        if key == "top":
            self._azimuth = 0.0
            self._elevation = 1.48
        elif key == "side":
            self._azimuth = math.radians(90.0)
            self._elevation = 0.0
        elif key == "front":
            self._azimuth = 0.0
            self._elevation = 0.0
        else:
            return
        self._pan = QPointF()
        self.update()

    def contextMenuEvent(self, event: QContextMenuEvent) -> None:
        """Offer standard orthographic views and Fit View on right-click."""
        menu = QMenu(self)
        act_top = menu.addAction(tr("Top View"))
        act_side = menu.addAction(tr("Side View"))
        act_front = menu.addAction(tr("Front View"))
        menu.addSeparator()
        act_fit = menu.addAction(tr("Fit View"))
        act_fit.setEnabled(self.scene_available)
        chosen = menu.exec(event.globalPos())
        if chosen == act_top:
            self.set_orthographic_preset("top")
        elif chosen == act_side:
            self.set_orthographic_preset("side")
        elif chosen == act_front:
            self.set_orthographic_preset("front")
        elif chosen == act_fit:
            self.reset_view()

    def _starts_pan(self, event: QMouseEvent) -> bool:
        if event.button() == Qt.MouseButton.MiddleButton:
            return True
        if event.button() == Qt.MouseButton.LeftButton:
            mods = event.modifiers()
            return bool(
                mods
                & (
                    Qt.KeyboardModifier.ControlModifier
                    | Qt.KeyboardModifier.MetaModifier
                    | Qt.KeyboardModifier.ShiftModifier
                )
            )
        return False

    def mousePressEvent(self, event: QMouseEvent) -> None:
        """Begin orbiting on primary-button drag, or panning on middle / Ctrl / Shift drag."""
        if self._starts_pan(event):
            self._pan_origin = event.position().toPoint()
            self._pan_button = event.button()
            self._drag_origin = None
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            event.accept()
            return
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_origin = event.position().toPoint()
            event.accept()
            return
        super().mousePressEvent(event)

    def pan_by(self, delta: QPointF) -> None:
        """Slide the projected scene by *delta* screen pixels."""
        self._pan += delta
        self.update()

    def reset_pan(self) -> None:
        """Put the scene back in the middle of the pane."""
        self._pan = QPointF()
        self.update()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        """Orbit on a held left button, or pan while the active pan button is held."""
        if (
            self._pan_origin is not None
            and self._pan_button is not None
            and bool(event.buttons() & self._pan_button)
        ):
            position = event.position().toPoint()
            self.pan_by(QPointF(position - self._pan_origin))
            self._pan_origin = position
            event.accept()
            return
        if self._drag_origin is None or not event.buttons() & Qt.MouseButton.LeftButton:
            super().mouseMoveEvent(event)
            return
        current = event.position().toPoint()
        delta = current - self._drag_origin
        self._drag_origin = current
        self._azimuth += math.radians(delta.x() * 0.5)
        self._elevation = float(
            np.clip(self._elevation + math.radians(delta.y() * 0.5), -1.48, 1.48)
        )
        self.update()
        event.accept()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        """Finish an orbit or a pan gesture."""
        if self._pan_origin is not None and event.button() == self._pan_button:
            self._pan_origin = None
            self._pan_button = None
            self.unsetCursor()
            event.accept()
            return
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_origin = None
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def zoom_by(self, factor: float) -> None:
        """Scale the view about the scene centre."""
        if factor <= 0.0:
            return
        self._zoom = float(np.clip(self._zoom * factor, 0.1, 20.0))
        self.update()

    def reset_zoom(self) -> None:
        """Undo zoom and pan, keeping the orbit the user chose."""
        self._zoom = 1.0
        self._pan = QPointF()
        self.update()

    def view_orientation(self) -> dict[str, Any]:
        """Serialisable 3D camera orientation, vertical axis, zoom, and pan."""
        return {
            "up_axis": int(self._up_axis),
            "up_inverted": bool(self._up_inverted),
            "up_auto": bool(self._up_auto),
            "azimuth": float(self._azimuth),
            "elevation": float(self._elevation),
            "zoom": float(self._zoom),
            "pan_x": float(self._pan.x()),
            "pan_y": float(self._pan.y()),
        }

    def apply_view_orientation(self, state: Mapping[str, Any]) -> None:
        """Restore a persisted 3D camera orientation and zoom."""
        if not state:
            return
        if "up_axis" in state and not bool(state.get("up_auto", True)):
            self._up_axis = int(state["up_axis"]) % 3
            self._up_inverted = bool(state.get("up_inverted", False))
            self._up_auto = False
            self._view_basis = _view_matrix(self._up_axis, -1.0 if self._up_inverted else 1.0)
            self._infer_skeleton()
        if "azimuth" in state:
            self._azimuth = float(state["azimuth"])
        if "elevation" in state:
            self._elevation = float(np.clip(float(state["elevation"]), -1.48, 1.48))
        if "zoom" in state:
            self._zoom = float(np.clip(float(state["zoom"]), 0.1, 20.0))
        if "pan_x" in state or "pan_y" in state:
            self._pan = QPointF(float(state.get("pan_x", 0.0)), float(state.get("pan_y", 0.0)))
        self.update()

    def wheelEvent(self, event: QWheelEvent) -> None:
        """Zoom around the current scene center."""
        self.zoom_by(1.15 ** (event.angleDelta().y() / 120.0))
        event.accept()

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:
        """Fit the current pose on double click."""
        if event.button() == Qt.MouseButton.LeftButton:
            self.reset_view()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)


def _qcolor(rgb: tuple[int, int, int]) -> QColor:
    """Construct QColor from an RGB tuple."""
    return QColor(*rgb)


class _ControlsScrollArea(QScrollArea):
    """Track control height and reserve scrollbar space only when needed."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.horizontalScrollBar().rangeChanged.connect(self._on_scroll_range_changed)

    def _on_scroll_range_changed(self, _minimum: int, _maximum: int) -> None:
        self.updateGeometry()

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        handled = super().eventFilter(watched, event)
        if watched is self.widget() and event.type() in (
            QEvent.Type.LayoutRequest,
            QEvent.Type.FontChange,
            QEvent.Type.StyleChange,
        ):
            # QScrollArea observes its content but does not forward a changed
            # height hint to the outer layout after fonts or actions change.
            self.updateGeometry()
        return handled

    def sizeHint(self) -> QSize:
        content = self.widget()
        if content is None:
            return super().sizeHint()
        height = content.sizeHint().height()
        scrollbar = self.horizontalScrollBar()
        if scrollbar.maximum() > 0:
            height += scrollbar.sizeHint().height()
        return QSize(0, height)

    def minimumSizeHint(self) -> QSize:
        return self.sizeHint()


class Tracking3DPane(QWidget):
    """Timeline-synchronized 3D tracking pane."""

    skeleton_changed = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("tracking_3d_pane")
        self.setAccessibleName(tr("3D Tracking pane"))
        self.setMinimumWidth(112)
        self._prepare_revision = 0
        self._pending_orientation: dict[str, Any] | None = None

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        header = Tracking3DControls(_MAX_BONE_THICKNESS, self)
        self.title_label = header.title_label
        self.status_label = header.status_label
        self.up_axis_combo = header.up_axis_combo
        self.bone_combo = header.bone_combo
        self.bone_style_combo = header.bone_style_combo
        self.bone_thickness = header.bone_thickness
        self.display_button = header.display_button
        self.display_popup = header.display_popup
        self.point_labels_checkbox = header.point_labels_checkbox
        self.top_view_button = header.top_view_button
        self.side_view_button = header.side_view_button
        self.front_view_button = header.front_view_button
        self.fit_button = header.fit_button
        self.reprojection_button = header.reprojection_button
        self.up_axis_combo.activated.connect(self._on_up_axis_selected)
        self.bone_combo.activated.connect(self._on_bone_mode_selected)
        self.bone_thickness.valueChanged.connect(self._on_bone_thickness_changed)
        self.top_view_button.clicked.connect(lambda: self.set_orthographic_preset("top"))
        self.side_view_button.clicked.connect(lambda: self.set_orthographic_preset("side"))
        self.front_view_button.clicked.connect(lambda: self.set_orthographic_preset("front"))
        self.fit_button.clicked.connect(self._fit_view)

        # On a narrow display the view controls cannot dictate the width of
        # the whole media splitter. Keep them at a usable size and let the
        # header scroll sideways instead of squeezing the video pane to zero.
        self.header_scroll = _ControlsScrollArea(self)
        # Keep the existing attribute for callers; both name the one footer.
        self.controls_scroll = self.header_scroll
        self.header_scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        self.header_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.header_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.header_scroll.setWidget(header)
        self.header_scroll.setWidgetResizable(True)
        self.header_scroll.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.header_scroll.horizontalScrollBar().setAccessibleName(
            tr("Scroll the 3D controls sideways")
        )

        self.canvas = Tracking3DCanvas(self)
        layout.addWidget(self.canvas, 1)
        layout.addWidget(self.controls_scroll)

    def install_reprojection_action(self, action: QAction) -> None:
        """Show the 3D -> 2D reprojection toggle, driven by its overlay action."""
        self.reprojection_button.set_action(action)
        self.reprojection_button.set_icon_only("reproject")
        self.reprojection_button.setAccessibleDescription(
            tr("Project the 3D points back onto every camera through the calibration")
        )
        self.reprojection_button.show()

    def install_point_labels_action(self, action: QAction) -> None:
        """Bind the 3D label switch to the existing overlay command and its undo."""
        self.point_labels_checkbox.set_action(action)

    def set_readers(self, readers: list[MappedChannelReader]) -> None:
        """Use complete XYZ channel triplets from the active cached readers."""
        self._prepare_revision += 1
        self.canvas.set_readers(readers)
        self._finish_readers()

    def begin_prepare(self) -> int:
        """Clear old pose evidence and invalidate superseded job results."""
        self._prepare_revision += 1
        self.canvas.set_prepared(PreparedTracking3D((), 0, (), None, {}))
        self._finish_readers()
        self.status_label.setText(tr("Preparing 3D tracking"))
        return self._prepare_revision

    @property
    def prepare_revision(self) -> int:
        """Revision used to reject results for a superseded channel selection."""
        return self._prepare_revision

    def set_prepared(self, prepared: PreparedTracking3D) -> None:
        """Install a prepared pose result without opening files or deriving geometry."""
        self._prepare_revision += 1
        self.canvas.set_prepared(prepared)
        self._finish_readers()

    def _finish_readers(self) -> None:
        """Refresh bounded widget state after the pose arrays have been installed."""
        self._refresh_status()
        self.fit_button.setEnabled(self.canvas.scene_available)
        self._sync_up_axis_combo()
        if self.canvas.point_count:
            self.canvas.fit_current_pose()
            if self._pending_orientation is not None:
                self.canvas.apply_view_orientation(self._pending_orientation)
                self._sync_up_axis_combo()
                self._pending_orientation = None
        self.skeleton_changed.emit()

    def view_orientation(self) -> dict[str, Any]:
        """Return the current or pending 3D camera orientation."""
        if self._pending_orientation is not None and not self.canvas.point_count:
            return dict(self._pending_orientation)
        return self.canvas.view_orientation()

    def set_view_orientation(
        self, state: Mapping[str, Any], *, defer_until_loaded: bool = False
    ) -> None:
        """Apply *state* to the 3D canvas, retaining it across async pose load if needed."""
        if not state:
            self._pending_orientation = None
            return
        self.canvas.apply_view_orientation(state)
        self._sync_up_axis_combo()
        if defer_until_loaded and not self.canvas.point_count:
            self._pending_orientation = dict(state)
        else:
            self._pending_orientation = None

    def reset_session_state(self) -> None:
        """Restore default skeleton, bone mode/thickness, up-axis, and camera view on reset."""
        self._pending_orientation = None
        self.set_skeleton([])
        self.set_bone_mode(BoneMode.AUTO)
        self.bone_thickness.setValue(0.0)
        self.canvas.set_up_axis(2, False, automatic=True)
        self._sync_up_axis_combo()
        self.canvas.reset_view()

    def _refresh_status(self) -> None:
        """Say how many points are loaded, and where their bones came from.

        The provenance is part of the status rather than a tooltip: a derived
        skeleton is a reading of the data, and a reader who cannot tell it from
        a declared one has been handed a conclusion the recording never made.
        """
        count = self.canvas.point_count
        missing = self.canvas._clock_mismatch_count
        if not count:
            self.status_label.setText(
                tr("XYZ points hidden: their timestamps differ")
                if missing
                else tr("No XYZ tracking channels")
            )
            return
        suffix = "" if count == 1 else "s"
        text = f"{count} tracked point{suffix}"
        bones = len(self.canvas.skeleton_edges)
        if bones:
            origin = "detected" if self.canvas.skeleton_is_derived else "from session"
            text += f" · {bones} bone{'' if bones == 1 else 's'} ({origin})"
        if missing:
            text += " · " + tr("{count} point(s) hidden: timestamps differ").format(count=missing)
        self.status_label.setText(text)

    def _sync_up_axis_combo(self) -> None:
        """Reflect the canvas's current orientation without re-triggering it."""
        target = (self.canvas.up_axis, self.canvas.up_inverted)
        # findData compares QVariants, and a Python tuple never matches there.
        index = next(
            (
                row
                for row in range(self.up_axis_combo.count())
                if tuple(self.up_axis_combo.itemData(row) or ()) == target
            ),
            -1,
        )
        if index >= 0:
            self.up_axis_combo.blockSignals(True)
            self.up_axis_combo.setCurrentIndex(index)
            self.up_axis_combo.blockSignals(False)

    def _on_up_axis_selected(self, index: int) -> None:
        """Pin an explicit vertical axis chosen by the user."""
        data = self.up_axis_combo.itemData(index)
        if data is None:
            return
        axis, inverted = data
        self.canvas.set_up_axis(axis, inverted, automatic=False)
        self.skeleton_changed.emit()

    def set_up_axis(self, axis: int, inverted: bool) -> None:
        """Pin which source axis renders upward (see :meth:`Tracking3DCanvas.set_up_axis`)."""
        self.canvas.set_up_axis(axis, inverted, automatic=False)
        self._sync_up_axis_combo()
        self.skeleton_changed.emit()

    def set_skeleton(self, edges: list[tuple[str, str]]) -> None:
        """Set the connectivity the session declared; empty falls back to detection."""
        self.canvas.set_skeleton(edges)
        self._refresh_status()
        self.skeleton_changed.emit()

    def set_bone_mode(self, mode: BoneMode) -> None:
        """Pin which skeleton the view draws (see :class:`BoneMode`)."""
        self.canvas.set_bone_mode(mode)
        index = self.bone_combo.findData(mode)
        if index >= 0:
            self.bone_combo.blockSignals(True)
            self.bone_combo.setCurrentIndex(index)
            self.bone_combo.blockSignals(False)
        self._refresh_status()
        self.skeleton_changed.emit()

    def _on_bone_mode_selected(self, index: int) -> None:
        """Apply the skeleton mode the user chose in the display panel."""
        mode = self.bone_combo.itemData(index)
        if mode is None:
            return
        self.canvas.set_bone_mode(mode)
        self._refresh_status()
        self.skeleton_changed.emit()

    def _on_bone_thickness_changed(self, diameter: float) -> None:
        """Apply the visual diameter selected in the 3D display panel."""
        self.canvas.set_bone_thickness(diameter)

    def set_cursor(self, t_master: float) -> None:
        """Update from the same master-clock value used by video and 2D plots."""
        self.canvas.set_cursor(t_master)
        available = self.canvas.scene_available
        if self.fit_button.isEnabled() != available:
            self.fit_button.setEnabled(available)
        if self.canvas.point_count == 0:
            label = tr("Physical props in 3D") if available else tr("No XYZ tracking channels")
            if self.status_label.text() != label:
                self.status_label.setText(label)

    def _fit_view(self) -> None:
        self.canvas.reset_view()

    def set_orthographic_preset(self, preset: str) -> None:
        """Snap the 3D view to ``'top'``, ``'side'``, or ``'front'``."""
        self.canvas.set_orthographic_preset(preset)

    def set_hidden_bodyparts(self, hidden: set[str] | frozenset[str]) -> None:
        """Filter out named body parts in the 3D canvas."""
        self.canvas.set_hidden_bodyparts(hidden)
