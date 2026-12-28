"""Add 3D Marker: name a point, click it across calibrated cameras, and triangulate.

Supports full multi-camera completion, partial (>= 2 view) placement via the
non-modal placement bar, click undo, Fix Tracker drag re-triangulation,
undoable renaming/deletion, and off-thread sidecar persistence in ``pose-3d/``.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

import numpy as np

from avialsync.core import custom_markers
from avialsync.core.calibration import triangulate
from avialsync.core.commands import BatchCommand, SetCustomMarkerCommand
from avialsync.core.custom_markers import CustomMarker
from avialsync.core.errors import CalibrationError
from avialsync.ui.controllers import calibration_controller as calibration
from avialsync.ui.controllers import rig_paths
from avialsync.ui.custom_marker_dialogs import (
    MarkerPlacementBar,
    ask_marker_name,
    is_valid_marker_name,
)
from avialsync.ui.i18n import tr

if TYPE_CHECKING:
    from collections.abc import Callable
    from typing import Any

    from avialsync.ui.main_window import MainWindow

logger = logging.getLogger(__name__)


@dataclass
class MarkerPlacement:
    """A marker being placed: its name, its frame, and the clicks so far."""

    name: str
    frame: int
    #: Video path -> ``(x, y)`` in that video's pixels.
    clicks: dict[str, tuple[float, float]] = field(default_factory=dict)
    order: list[str] = field(default_factory=list)
    bar: Any = None


def _placement(window: MainWindow) -> MarkerPlacement | None:
    return window._marker_placement


def _set_placement(window: MainWindow, value: MarkerPlacement | None) -> None:
    window._marker_placement = value


def _execute(window: MainWindow, command: Any) -> None:
    window.document.execute(command, window._mutations)


# ── where things are ─────────────────────────────────────────────────


def _marker_file_2d(window: MainWindow, video: str) -> Path:
    """Beside the camera's 2D pose file, or in ``pose-3d/`` when it has none."""
    pose = rig_paths.pose_2d_file(window.rig_paths, video)
    if pose is not None:
        return custom_markers.marker_file_for(pose)
    folder = rig_paths.pose3d_dir(window.rig_paths) or Path(video).parent
    return folder / f"{rig_paths.camera_name(video)}{custom_markers.MARKER_SUFFIX}"


def _marker_file_3d(window: MainWindow) -> Path | None:
    if window._pose_3d_sources:
        return custom_markers.marker_file_for(next(iter(window._pose_3d_sources)))
    folder = rig_paths.pose3d_dir(window.rig_paths)
    return None if folder is None else folder / f"pose{custom_markers.MARKER_SUFFIX}"


# ── the placement gesture ────────────────────────────────────────────


def _set_action_checked(window: MainWindow, checked: bool) -> None:
    action = window._act_add_marker
    blocked = action.blockSignals(True)
    try:
        action.setChecked(checked)
    finally:
        action.blockSignals(blocked)


def _taken_names(window: MainWindow) -> set[str]:
    names = set(window.custom_markers.names())
    for sources in window._overlay_sources.values():
        for entry in sources.values():
            names.update(entry.get("points", {}).keys())
    names.update(window.tracking_3d_pane.canvas.point_names)
    return names


def toggled(window: MainWindow, checked: bool) -> None:
    """The Add 3D Marker action: start a placement, or cancel the one running."""
    if not checked:
        cancel(window, tr("3D marker not added."))
        return
    name = ask_marker_name(window, _taken_names(window))
    if name is None:
        _set_action_checked(window, False)
        return
    calibration.acquire_calibration(
        window,
        lambda: _begin_placement(window, name),
        lambda: _set_action_checked(window, False),
    )


def _begin_placement(window: MainWindow, name: str) -> None:
    frame = rig_paths.frame_at(window.rig_paths, window.clock.state.t)
    if frame is None:
        _set_action_checked(window, False)
        return
    if window._act_fix_tracker.isChecked():
        window._act_fix_tracker.setChecked(False)
    # Both gestures take the same click; the window coordinates ownership.
    window._cancel_competing_placement("marker")
    if window.clock.state.playing:
        window.transport.play_toggled.emit(False)

    def _place() -> None:
        finish_placement(window)

    def _undo() -> None:
        undo_last_click(window)

    bar = MarkerPlacementBar(
        on_place=_place,
        on_undo=_undo,
        on_cancel=lambda: cancel(window, tr("3D marker not added.")),
        parent=window,
    )
    _set_placement(window, MarkerPlacement(name=name, frame=frame, bar=bar))
    _set_action_checked(window, True)
    window.video_grid.set_marker_place_mode(True)
    if window.isVisible():
        bar.show()
    _report_progress(window)


def _report_progress(window: MainWindow) -> None:
    placement = _placement(window)
    state = window._calibration_state
    if placement is None or state is None:
        return
    remaining = [Path(v).stem for v in state.cameras if v not in placement.clicks]
    rest_text = ", ".join(remaining)
    if placement.bar is not None:
        placement.bar.update_progress(
            placement.name, placement.frame, len(placement.clicks), len(state.cameras), rest_text
        )
    hint = (
        tr(" (or click Place from {n} views)").format(n=len(placement.clicks))
        if len(placement.clicks) >= 2
        else ""
    )
    window.transport.set_status(
        tr("{name} at frame {frame}: {done}/{total} cameras — click it in {rest}{hint}.").format(
            name=placement.name,
            frame=placement.frame,
            done=len(placement.clicks),
            total=len(state.cameras),
            rest=rest_text,
            hint=hint,
        ),
        "info",
    )


def cancel(window: MainWindow, message: str | None = None) -> None:
    """Abandon a placement in progress, if there is one."""
    placement = _placement(window)
    had = placement is not None
    if placement is not None and placement.bar is not None:
        placement.bar.close()
    _set_placement(window, None)
    window.video_grid.set_marker_place_mode(False)
    window.video_grid.refresh_point_edits()
    _set_action_checked(window, False)
    if had and message:
        window.transport.set_status(message, "info")


def undo_last_click(window: MainWindow) -> bool:
    """Remove the most recently clicked camera view during an active placement."""
    placement = _placement(window)
    if placement is None or not placement.clicks:
        return False
    last_video = placement.order.pop() if placement.order else next(reversed(placement.clicks))
    placement.clicks.pop(last_video, None)
    window.video_grid.refresh_point_edits()
    _report_progress(window)
    return True


def finish_placement(window: MainWindow) -> bool:
    """Triangulate and commit the in-progress 3D marker from >= 2 clicked views."""
    placement = _placement(window)
    if placement is None or len(placement.clicks) < 2:
        return False
    marker = CustomMarker(name=placement.name, frame=placement.frame)
    for clicked, (cx, cy) in placement.clicks.items():
        marker = marker.with_view(rig_paths.camera_name(clicked), cx, cy)
    solved = _triangulated(window, marker)
    cancel(window)
    if solved is None:
        return False
    _execute(window, SetCustomMarkerCommand(solved.name, solved.frame, None, solved))
    window.transport.set_status(
        tr("{name} added at frame {frame} ({error:.1f} px reprojection).").format(
            name=solved.name, frame=solved.frame, error=solved.error or 0.0
        ),
        "info",
    )
    return True


def on_clicked(window: MainWindow, video: str, x: float, y: float) -> None:
    """One click of a placement: record it, and finish once every camera has one."""
    placement = _placement(window)
    state = window._calibration_state
    if placement is None or state is None:
        return
    if video not in state.cameras:
        window.transport.set_status(
            tr("{camera} is not in the calibration; click the marker in another camera.").format(
                camera=Path(video).stem
            ),
            "warning",
        )
        return
    frame = rig_paths.frame_at(window.rig_paths, window.clock.state.t)
    if frame is not None and frame != placement.frame:
        placement.frame = frame
        placement.clicks.clear()
        placement.order.clear()
    if video in placement.order:
        placement.order.remove(video)
    placement.order.append(video)
    placement.clicks[video] = (float(x), float(y))
    if len(placement.clicks) < len(state.cameras):
        window.video_grid.refresh_point_edits()
        _report_progress(window)
        return
    finish_placement(window)


def _triangulated(window: MainWindow, marker: CustomMarker) -> CustomMarker | None:
    """*marker* with its 3D position solved from every calibrated view."""
    state = window._calibration_state
    if state is None:
        return None
    by_camera = {rig_paths.camera_name(video): model for video, model in state.cameras.items()}
    views = [(by_camera[camera], (x, y)) for camera, x, y in marker.views if camera in by_camera]
    try:
        xyz, error = triangulate(views)
    except CalibrationError as failure:
        window.report_failure(
            failure, doing=tr("{name} could not be placed in 3D").format(name=marker.name)
        )
        return None
    return CustomMarker(
        name=marker.name,
        frame=marker.frame,
        views=marker.views,
        xyz=(float(xyz[0]), float(xyz[1]), float(xyz[2])),
        error=error,
    )


def on_moved(window: MainWindow, video: str, name: str, frame: int, x: float, y: float) -> None:
    """A Fix Tracker drag of a custom marker: re-triangulate, as one undo step."""
    before = window.custom_markers.get(name, frame)
    if before is None:
        return
    moved = before.with_view(rig_paths.camera_name(video), x, y)
    if not calibration.resolve_calibration(window):
        # No calibration to re-solve with: keep the click, keep the old 3D
        # rather than dropping it, and say so.
        moved = CustomMarker(moved.name, moved.frame, moved.views, before.xyz, before.error)
        window.notifications.show_warning(
            tr("No calibration is loaded, so {name}'s 3D position was not updated.").format(
                name=name
            )
        )
    else:
        moved = _triangulated(window, moved) or moved
    _execute(window, SetCustomMarkerCommand(name, frame, before, moved))


def delete(window: MainWindow, name: str, frame: int) -> None:
    """Remove one marker from every camera and the 3D view, undoably."""
    before = window.custom_markers.get(name, frame)
    if before is None:
        return
    _execute(window, SetCustomMarkerCommand(name, frame, before, None))


def rename(window: MainWindow, old_name: str, new_name: str, frame: int | None = None) -> bool:
    """Rename a hand-placed 3D marker across one or all frames as one undo step."""
    clean = new_name.strip()
    taken = _taken_names(window) - {old_name}
    if clean == old_name or not is_valid_marker_name(clean, taken):
        return False
    targets = [
        m
        for m in window.custom_markers
        if m.name == old_name and (frame is None or m.frame == frame)
    ]
    if not targets:
        return False
    cmds: list[SetCustomMarkerCommand] = []
    for marker in targets:
        renamed = CustomMarker(
            name=clean, frame=marker.frame, views=marker.views, xyz=marker.xyz, error=marker.error
        )
        cmds.append(SetCustomMarkerCommand(old_name, marker.frame, marker, None))
        cmds.append(SetCustomMarkerCommand(clean, marker.frame, None, renamed))
    _execute(
        window,
        BatchCommand(
            commands=tuple(cmds),
            label=tr("Rename 3D marker {old} to {new}").format(old=old_name, new=clean),
        ),
    )
    return True


# ── display, persistence, adoption ───────────────────────────────────


def refresh(window: MainWindow) -> None:
    """Push the store to every pane and the 3D view."""
    for video in set(rig_paths.open_videos(window.rig_paths)) | set(window._overlay_sources):
        camera = rig_paths.camera_name(video)
        by_frame: dict[int, list[tuple[str, float, float]]] = {}
        for marker in window.custom_markers:
            view = marker.view(camera)
            if view is not None:
                by_frame.setdefault(marker.frame, []).append((marker.name, view[0], view[1]))
        window.video_grid.set_custom_markers(video, by_frame)
    window.tracking_3d_pane.canvas.set_cursor(window.clock.state.t)
    window._update_tracking_pane_visibility()


def points_at(window: MainWindow, t_master: float) -> list[tuple[str, np.ndarray]]:
    """Return 3D hand-placed markers active on the frame shown at *t_master*."""
    if not len(window.custom_markers):
        return []
    frame = rig_paths.frame_at(window.rig_paths, t_master)
    if frame is None:
        return []
    return [
        (marker.name, np.asarray(marker.xyz, dtype=np.float64))
        for marker in window.custom_markers.at_frame(frame)
        if marker.xyz is not None
    ]


def _enqueue(window: MainWindow, target: Path, write: Callable[[], Path]) -> None:
    """Queue one marker file; announce the first save and warn on a failed one."""

    def success(written: Path) -> None:
        if not window._announced_marker_files:
            window._announced_marker_files = True
            window.notifications.show_success(
                tr(
                    "3D markers are saved beside the pose files, in {file} and its siblings."
                ).format(file=written.name)
            )

    def failure(error: str) -> None:
        logger.warning("Could not write custom markers: %s", error)
        window.notifications.show_warning(
            tr("3D markers could not be saved beside the data."), details=error
        )

    window.artifact_writes.enqueue(
        target, label=tr("Saving custom markers"), write=write, success=success, failure=failure
    )


def persist(window: MainWindow) -> None:
    """Queue every camera's 2D marker file and the 3D marker file off-thread."""
    markers = list(window.custom_markers)
    for video in rig_paths.open_videos(window.rig_paths):
        target_2d = _marker_file_2d(window, video)
        camera = rig_paths.camera_name(video)
        pose = rig_paths.pose_2d_file(window.rig_paths, video)
        sources_2d = (Path(video),) if pose is None else (Path(video), pose)
        session = window.session_runtime.path

        def write_2d(
            target: Path = target_2d,
            name: str = camera,
            source_files: tuple[Path, ...] = sources_2d,
            session_file: Path | None = session,
        ) -> Path:
            target.parent.mkdir(parents=True, exist_ok=True)
            return custom_markers.write_2d(
                target, name, markers, sources=source_files, session=session_file
            )

        _enqueue(window, target_2d, write_2d)
    target_3d = _marker_file_3d(window)
    if target_3d is not None:
        sources_3d = tuple(Path(path) for path in window.rig_paths.pose_sources)
        session_3d = window.session_runtime.path

        def write_3d() -> Path:
            target_3d.parent.mkdir(parents=True, exist_ok=True)
            return custom_markers.write_3d(
                target_3d, markers, sources=sources_3d, session=session_3d
            )

        _enqueue(window, target_3d, write_3d)


_MARKER_2D_CACHE: dict[str, tuple[int, int, dict[tuple[str, int], tuple[float, float]]]] = {}
_MARKER_3D_CACHE: dict[
    str,
    tuple[int, int, dict[tuple[str, int], tuple[tuple[float, float, float], float | None]]],
] = {}


def _cached_read_2d(source: Path) -> dict[tuple[str, int], tuple[float, float]]:
    """Read a 2D marker sidecar only when it exists and changed since last read."""
    try:
        st = source.stat()
    except OSError:
        _MARKER_2D_CACHE.pop(str(source), None)
        return {}
    key = str(source)
    cached = _MARKER_2D_CACHE.get(key)
    if cached is not None and cached[0] == st.st_mtime_ns and cached[1] == st.st_size:
        return cached[2]
    parsed = custom_markers.read_2d(source)
    _MARKER_2D_CACHE[key] = (st.st_mtime_ns, st.st_size, parsed)
    return parsed


def _cached_read_3d(
    target: Path | None,
) -> dict[tuple[str, int], tuple[tuple[float, float, float], float | None]]:
    """Read a 3D marker sidecar only when it exists and changed since last read."""
    if target is None:
        return {}
    try:
        st = target.stat()
    except OSError:
        _MARKER_3D_CACHE.pop(str(target), None)
        return {}
    key = str(target)
    cached = _MARKER_3D_CACHE.get(key)
    if cached is not None and cached[0] == st.st_mtime_ns and cached[1] == st.st_size:
        return cached[2]
    parsed = custom_markers.read_3d(target)
    _MARKER_3D_CACHE[key] = (st.st_mtime_ns, st.st_size, parsed)
    return parsed


def adopt(window: MainWindow) -> None:
    """Read the marker files beside whatever pose data is loaded now."""
    views: dict[tuple[str, int], list[tuple[str, float, float]]] = {}
    for video in set(rig_paths.open_videos(window.rig_paths)) | set(window._overlay_sources):
        camera = rig_paths.camera_name(video)
        source = _marker_file_2d(window, video)
        if not source.exists():
            source = custom_markers.marker_file_for(Path(video))
        for key, (x, y) in _cached_read_2d(source).items():
            views.setdefault(key, []).append((camera, x, y))
    solved = _cached_read_3d(_marker_file_3d(window))
    for key in solved:
        views.setdefault(key, [])
    if not views:
        return
    markers = [
        CustomMarker(
            name=name,
            frame=frame,
            views=tuple(sorted(placed)),
            xyz=solved.get((name, frame), (None, None))[0],
            error=solved.get((name, frame), (None, None))[1],
        )
        for (name, frame), placed in views.items()
    ]
    calibration.calibration_quietly(window)
    window.custom_markers.load(markers)
