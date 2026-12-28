"""Context-menu pose proofreading: missing points, NaN, revert, interpolation, bodypart filter."""

from __future__ import annotations

import math
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from PySide6.QtGui import QAction
from PySide6.QtWidgets import QMenu

from avialsync.core.commands import SetTrackedPointCommand
from avialsync.core.point_edits import PointEditStore, PointKey, PointMove
from avialsync.core.ux_commands import BatchCommand
from avialsync.ui.controllers import corrections_controller, point_edit_controller
from avialsync.ui.i18n import tr
from avialsync.ui.point_edit_tool import CUSTOM_MARKER_SOURCE

if TYPE_CHECKING:
    from avialsync.ui.main_window import MainWindow
    from avialsync.ui.marker_overlay import ResolvedPoint
    from avialsync.ui.video_overlay import OverlayTrack, PaintCanvas

__all__ = [
    "add_pose_proofreading_actions",
    "interpolate_point_edits",
    "place_missing_point",
    "set_point_to_missing",
]

_COVERAGE_SLACK_S = 0.1


def _sample_index_at_time(reader: Any, t_master: float) -> int | None:
    """Return the pose sample index at *t_master* even when the sample value is a NaN gap."""
    coverage_fn = getattr(reader, "coverage", None)
    bounds = coverage_fn() if callable(coverage_fn) else None
    if bounds is not None:
        if not (bounds[0] - _COVERAGE_SLACK_S <= t_master <= bounds[1] + _COVERAGE_SLACK_S):
            return None
    sample_at = getattr(reader, "sample_at", None)
    if not callable(sample_at):
        return None
    sample = sample_at(t_master)
    if sample is None:
        return None
    return int(sample[0])


def _missing_points_at_current_frame(
    canvas: PaintCanvas,
    edits: PointEditStore | None,
) -> list[tuple[str, PointKey]]:
    """Return ``(display_name, PointKey)`` for bodyparts missing at ``canvas.t``."""
    missing: list[tuple[str, PointKey]] = []
    seen: set[tuple[str, str]] = set()
    ordered = sorted(canvas.tracks, key=lambda trk: not trk.is_ensemble)
    for track in ordered:
        for name, (reader_x, reader_y) in sorted(track.points.items()):
            source_id = str(getattr(reader_x, "source_id", "") or "")
            if not source_id or (source_id, name) in seen:
                continue
            idx = _sample_index_at_time(reader_x, canvas.t)
            if idx is None:
                continue
            seen.add((source_id, name))
            col = canvas.data_point(source_id, name, idx)
            key = PointKey(source_id, col, idx)
            override = edits.get(key) if edits is not None else None
            if override is not None:
                if math.isnan(override[0]) or math.isnan(override[1]):
                    missing.append((name, key))
                continue
            sx = canvas._sample(reader_x)
            sy = canvas._sample(reader_y)
            if sx is None or sy is None or math.isnan(sx[1]) or math.isnan(sy[1]):
                missing.append((name, key))
    return missing


def _nan_overridden_at_current_frame(
    canvas: PaintCanvas,
    edits: PointEditStore | None,
) -> list[tuple[str, PointKey]]:
    """Return ``(display_name, PointKey)`` for points overridden to NaN on this frame."""
    if edits is None:
        return []
    out: list[tuple[str, PointKey]] = []
    for name, key in _missing_points_at_current_frame(canvas, edits):
        ov = edits.get(key)
        if ov is not None and (math.isnan(ov[0]) or math.isnan(ov[1])):
            out.append((name, key))
    return out


def _nearest_anchor_edit(
    edits: PointEditStore,
    key: PointKey,
) -> tuple[int, tuple[float, float]] | None:
    """Find the nearest finite hand correction on ``(key.source_id, key.point)``."""
    earlier: tuple[int, tuple[float, float]] | None = None
    later: tuple[int, tuple[float, float]] | None = None
    for cand_key, pos in edits.items():
        if cand_key.source_id != key.source_id or cand_key.point != key.point:
            continue
        if math.isnan(pos[0]) or math.isnan(pos[1]):
            continue
        if cand_key.index < key.index:
            if earlier is None or cand_key.index > earlier[0]:
                earlier = (cand_key.index, pos)
        elif cand_key.index > key.index:
            if later is None or cand_key.index < later[0]:
                later = (cand_key.index, pos)
    if earlier is not None and key.index - earlier[0] >= 2:
        return earlier
    if later is not None and later[0] - key.index >= 2:
        return later
    return None


def place_missing_point(
    window: MainWindow,
    key: PointKey,
    shown_as: str,
    xy: tuple[float, float],
) -> None:
    """Place a coordinate for a missing/NaN bodypart through the undoable command bus."""
    before = window.point_edits.get(key)
    point_edit_controller.on_tracked_point_moved(
        window,
        PointMove(
            key=key,
            before=before,
            after=(float(xy[0]), float(xy[1])),
            shown_as=shown_as,
        ),
    )


def set_point_to_missing(window: MainWindow, key: PointKey, shown_as: str) -> None:
    """Mark a false-positive tracked point as missing (NaN) on its current frame."""
    before = window.point_edits.get(key)
    point_edit_controller.on_tracked_point_moved(
        window,
        PointMove(
            key=key,
            before=before,
            after=(float("nan"), float("nan")),
            shown_as=shown_as,
        ),
    )


def interpolate_point_edits(
    window: MainWindow,
    target_key: PointKey,
    target_xy: tuple[float, float],
    shown_as: str,
) -> int:
    """Linearly interpolate ``target_key.point`` from its nearest finite correction."""
    anchor = _nearest_anchor_edit(window.point_edits, target_key)
    if anchor is None:
        return 0
    other_idx, other_xy = anchor
    if other_idx < target_key.index:
        idx0, xy0 = other_idx, other_xy
        idx1, xy1 = target_key.index, target_xy
    else:
        idx0, xy0 = target_key.index, target_xy
        idx1, xy1 = other_idx, other_xy
    span = idx1 - idx0
    if span < 2:
        return 0

    commands: list[SetTrackedPointCommand] = []
    for idx in range(idx0 + 1, idx1):
        alpha = (idx - idx0) / span
        ix = float(xy0[0] + alpha * (xy1[0] - xy0[0]))
        iy = float(xy0[1] + alpha * (xy1[1] - xy0[1]))
        k = PointKey(target_key.source_id, target_key.point, idx)
        before = window.point_edits.get(k)
        before_shown = window.point_edits.shown_as(k) if before is not None else ""
        commands.append(
            SetTrackedPointCommand(
                source_id=k.source_id,
                point=k.point,
                index=idx,
                before=before,
                after=(ix, iy),
                display_frame=corrections_controller.frame_for(window, k.source_id, idx),
                shown_as=shown_as,
                before_shown_as=before_shown,
            )
        )
    if not commands:
        return 0
    batch = BatchCommand(
        commands=tuple(commands),
        label=tr("Interpolate {name} ({n} frames)").format(name=shown_as, n=len(commands)),
        command_id="tracking.interpolate",
    )
    window.document.execute(batch, window._mutations)
    return len(commands)


def _all_track_bodyparts(tracks: list[OverlayTrack], hidden: frozenset[str]) -> list[str]:
    names = {pt_name for trk in tracks for pt_name in trk.points}
    names.update(hidden)
    return sorted(names)


def _sync_bodypart_filter(window: MainWindow) -> None:
    grid = getattr(window, "video_grid", None)
    if grid is None or not hasattr(grid, "hidden_bodyparts"):
        return
    t3d = getattr(window, "tracking_3d_pane", None)
    if t3d is not None and hasattr(t3d, "set_hidden_bodyparts"):
        t3d.set_hidden_bodyparts(grid.hidden_bodyparts())


def _make_set_missing_cb(window: MainWindow, key: PointKey, name: str) -> Callable[[], None]:
    def _run() -> None:
        set_point_to_missing(window, key, name)

    return _run


def _make_revert_cb(window: MainWindow, key: PointKey) -> Callable[[], None]:
    def _run() -> None:
        point_edit_controller.restore_predicted_point(window, key)

    return _run


def _make_interp_cb(
    window: MainWindow, key: PointKey, xy: tuple[float, float], name: str
) -> Callable[[], None]:
    def _run() -> None:
        interpolate_point_edits(window, key, xy, name)

    return _run


def _make_place_cb(
    window: MainWindow, key: PointKey, name: str, xy: tuple[float, float]
) -> Callable[[], None]:
    def _run() -> None:
        place_missing_point(window, key, name, xy)

    return _run


def _make_show_all_cb(window: MainWindow, grid: Any) -> Callable[[], None]:
    def _run() -> None:
        grid.show_all_bodyparts()
        _sync_bodypart_filter(window)

    return _run


def _make_toggle_part_cb(
    window: MainWindow, grid: Any, action: QAction, part: str
) -> Callable[[], None]:
    def _run() -> None:
        grid.set_bodypart_visible(part, action.isChecked())
        _sync_bodypart_filter(window)

    return _run


def _build_hit_point_actions(
    window: MainWindow,
    menu: QMenu,
    hit: ResolvedPoint,
    edits: PointEditStore | None,
    callbacks: dict[QAction, Callable[[], None]],
) -> None:
    if hit.key is None:
        return
    key = hit.key
    safe_name = hit.name.replace("&", "&&")
    act_nan = menu.addAction(tr("Set {name} to missing (NaN)").format(name=safe_name))
    callbacks[act_nan] = _make_set_missing_cb(window, key, hit.name)

    if edits is not None and edits.get(key) is not None:
        act_rev = menu.addAction(tr("Revert {name} to prediction").format(name=safe_name))
        callbacks[act_rev] = _make_revert_cb(window, key)

    if edits is not None:
        anchor = _nearest_anchor_edit(edits, key)
        if anchor is not None:
            label = (
                tr("Interpolate {name} from previous edit").format(name=safe_name)
                if anchor[0] < key.index
                else tr("Interpolate {name} to next edit").format(name=safe_name)
            )
            act_interp = menu.addAction(label)
            callbacks[act_interp] = _make_interp_cb(window, key, (hit.x, hit.y), hit.name)


def _build_bodypart_filter_menu(
    window: MainWindow,
    grid: Any,
    menu: QMenu,
    tracks: list[OverlayTrack],
    callbacks: dict[QAction, Callable[[], None]],
) -> None:
    hidden: frozenset[str] = (
        grid.hidden_bodyparts() if hasattr(grid, "hidden_bodyparts") else frozenset()
    )
    all_parts = _all_track_bodyparts(tracks, hidden)
    if not all_parts or not hasattr(grid, "set_bodypart_visible"):
        return
    parts_menu = QMenu(tr("Visible body parts"), menu)
    menu.addMenu(parts_menu)
    menu.__dict__["_bodyparts_menu"] = parts_menu
    act_all = parts_menu.addAction(tr("Show All Body Parts"))
    act_all.setEnabled(bool(hidden))
    callbacks[act_all] = _make_show_all_cb(window, grid)
    parts_menu.addSeparator()
    for part in all_parts:
        act_p = parts_menu.addAction(part.replace("&", "&&"))
        act_p.setCheckable(True)
        act_p.setChecked(part not in hidden)
        callbacks[act_p] = _make_toggle_part_cb(window, grid, act_p, part)


def _noop_menu_handler(_chosen: QAction | None) -> bool:
    return False


def add_pose_proofreading_actions(
    window: MainWindow,
    menu: QMenu,
    path: str,
    global_pos: Any,
) -> Callable[[QAction | None], bool]:
    """Populate SLEAP/DLC pose proofreading actions on *menu* and return a handler."""
    grid = getattr(window, "video_grid", None)
    paths_fn = getattr(grid, "pane_paths", None)
    panes = getattr(grid, "panes", None)
    if grid is None or not callable(paths_fn) or not isinstance(panes, list):
        return _noop_menu_handler
    paths = paths_fn()
    if path not in paths:
        return _noop_menu_handler
    canvas = getattr(panes[paths.index(path)], "paint_canvas", None)
    if canvas is None or not getattr(canvas, "tracks", ()):
        return _noop_menu_handler

    edits: PointEditStore | None = getattr(window, "point_edits", None)
    callbacks: dict[QAction, Callable[[], None]] = {}
    local = canvas.mapFromGlobal(global_pos)
    video_xy = canvas._to_video(float(local.x()), float(local.y()))
    hit = canvas.point_at(float(local.x()), float(local.y()))
    if hit is not None and hit.key is not None and hit.key.source_id != CUSTOM_MARKER_SOURCE:
        if edits is not None and hasattr(window, "document"):
            _build_hit_point_actions(window, menu, hit, edits, callbacks)

    if edits is not None and hasattr(window, "document") and video_xy is not None:
        missing = _missing_points_at_current_frame(canvas, edits)
        if missing:
            place_menu = QMenu(tr("Place missing point here"), menu)
            menu.addMenu(place_menu)
            menu.__dict__["_place_missing_menu"] = place_menu
            for disp_name, key in missing:
                act = place_menu.addAction(disp_name.replace("&", "&&"))
                callbacks[act] = _make_place_cb(window, key, disp_name, video_xy)
        for disp_name, key in _nan_overridden_at_current_frame(canvas, edits):
            safe = disp_name.replace("&", "&&")
            act_r = menu.addAction(tr("Revert {name} to prediction").format(name=safe))
            callbacks[act_r] = _make_revert_cb(window, key)

    _build_bodypart_filter_menu(window, grid, menu, canvas.tracks, callbacks)
    if callbacks:
        menu.addSeparator()

    def _handle(chosen: QAction | None) -> bool:
        if chosen is None or chosen not in callbacks:
            return False
        callbacks[chosen]()
        return True

    return _handle
