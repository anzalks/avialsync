"""Video grid layout manager."""

import logging
import math
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

import numpy as np
from PySide6.QtCore import QEvent, QMargins, QObject, QPoint, Qt, Signal
from PySide6.QtGui import QMouseEvent, QResizeEvent
from PySide6.QtWidgets import QGridLayout, QLabel, QSizePolicy, QWidget

from avialsync.core.source import source_display_name
from avialsync.core.timeline import PreparedExactMapping, TimeMap
from avialsync.ui.design_tokens import spacing
from avialsync.ui.i18n import tr
from avialsync.ui.video_grid_overlays import GridOverlayMixin
from avialsync.ui.video_pane import VideoPane

logger = logging.getLogger(__name__)


class VideoGrid(GridOverlayMixin, QWidget):
    """Manages N VideoPanes in either a horizontal strip or an NxN grid.

    Uses a single QGridLayout and re-arranges children when the mode
    changes, avoiding the Qt limitation that prevents swapping layouts. What is
    drawn over the panes -- tracking, corrections, markers, reprojection, the
    wheel -- is routed by :class:`GridOverlayMixin`.
    """

    #: Floor for an empty grid: tall enough to read as a pane and as a drop
    #: target, low enough that it never dictates how window height is shared.
    #: A widget placed over the grid must survive it by degrading -- the
    #: placeholder label by eliding, the empty state by scrolling -- and never
    #: by raising this floor, which is the window's minimum height by proxy.
    BASE_MIN_HEIGHT = 72

    #: A picture interaction selects the source named by its original path.
    pane_activated = Signal(str)
    # Emitted when the user right-clicks inside any video pane.
    # path = the pane's video path; pos = QPoint (global screen position).
    pane_right_clicked = Signal(str, object)
    displayed_panes_changed = Signal()
    pane_attached = Signal(str)
    #: A pane has left the grid's model but its decoder is still being stopped.
    #:
    #: Tearing a libmpv client down could take the whole process with it on
    #: Windows. Stopping a decode thread is a far tamer
    #: operation, but this still happens mid-session, where losing the process
    #: would cost everything since the last autosave. Persisting here costs one
    #: small write and keeps that cheap insurance.
    pane_detached = Signal(str)
    #: A finished "Fix Tracker" drag in any pane, as a
    #: :class:`~avialsync.core.point_edits.PointMove`.
    point_moved = Signal(object)
    #: ``(path, x, y)``: a click placing a new 3D marker in one camera.
    marker_clicked = Signal(str, float, float)
    #: ``(path, name, frame, x, y)``: a hand-placed 3D marker was dragged.
    custom_point_moved = Signal(str, str, int, float, float)
    #: ``(before, after)``: camera panes were reordered by drag or menu.
    panes_reordered = Signal(tuple, tuple)
    #: Emitted when the grid's NxN vs horizontal-strip arrangement changes.
    grid_mode_changed = Signal(bool)
    #: Emitted when the grid's left-drag pan mode changes.
    pan_mode_changed = Signal(bool)
    #: Emitted when fullscreen/double-click targets a detached camera window.
    detached_fullscreen_requested = Signal(str)
    #: Emitted when a detached camera's visibility checkbox changes.
    detached_visibility_changed = Signal(str, bool)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.panes: list[VideoPane] = []
        self._fullscreen_pane: VideoPane | None = None
        self._paths: list[str] = []
        self._pane_enabled: list[bool] = []
        self._detached_paths: set[str] = set()
        self._pending_camera_views: dict[str, dict[str, float]] = {}
        self._drag_source_path: str | None = None
        self._drag_origin_global: QPoint | None = None
        self._pending_header_drag: tuple[str, QPoint] | None = None
        self._hidden_bodyparts: set[str] = set()
        self._grid_mode: bool = False
        self._grid_user_overridden: bool = False
        self._pan_mode: bool = False
        self._suspended_place_mode: bool = False
        self._batch_depth: int = 0
        self._init_grid_overlays()

        self._layout = QGridLayout(self)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._layout.setSpacing(spacing("xs"))

        self.lbl_empty = QLabel(
            tr(
                "No videos loaded.\nDrag and drop videos or CSV "
                "files here.\nDouble-click a pane to maximise."
            )
        )
        self.lbl_empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        # The placeholder asks for a drop-target's worth of height but must not
        # *demand* it: as a hard minimum it pinned the whole media row at 200 px,
        # so shrinking the window took every lost pixel out of the plot area
        # instead of scaling the two together.
        self.lbl_empty.setMinimumHeight(0)
        self.lbl_empty.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Ignored)
        self._layout.addWidget(self.lbl_empty, 0, 0)
        #: The window's own empty state, when it has one (`set_empty_widget`).
        self._empty_widget: QWidget | None = None
        # Keep an empty grid readable as a pane and as a drop target, without
        # letting it dictate how the window's height is shared.
        self.setMinimumHeight(self.BASE_MIN_HEIGHT)

    # ── Public API ────────────────────────────────────────────────────

    def set_display_levels(self, path: str, levels) -> None:
        """Apply a display window to one camera."""
        try:
            index = self._paths.index(path)
        except ValueError:
            return
        self.panes[index].set_display_levels(levels)

    def set_overlay_visibility(self, resolver) -> None:
        """Apply overlay visibility to every pane.

        Takes a callable rather than a dict so a per-camera override is
        resolved against the path each pane actually holds; the grid does not
        need to know how that resolution works.
        """
        self._overlay_resolver = resolver
        for path, pane in zip(self._paths, self.panes, strict=False):
            pane.apply_overlay_visibility(resolver(path))

    def apply_overlays_to(self, path: str) -> None:
        """Apply the current overlay visibility to one pane.

        Called when a pane is built: a camera opened after the user set a layer
        must not come up showing it.
        """
        resolver = getattr(self, "_overlay_resolver", None)
        if resolver is None:
            return
        try:
            index = self._paths.index(path)
        except ValueError:
            return
        self.panes[index].apply_overlay_visibility(resolver(path))

    def reset_all_views(self) -> None:
        """Every pane back to its fitted, centred view: zoom 1.00x, no pan."""
        for pane in self.panes:
            pane.surface.reset_view()

    def pane_paths(self) -> list[str]:
        """Return a copy of the loaded video paths, parallel to self.panes."""
        return list(self._paths)

    def time_map_for(self, path: str) -> TimeMap | None:
        """Return the mapping the pane named *path* decodes by, if it is loaded."""
        try:
            mapping: TimeMap = self.panes[self._paths.index(path)].time_map
        except (ValueError, IndexError):
            return None
        return mapping

    def media_path_for(self, path: str) -> str:
        """Return the file the pane named *path* decodes: its proxy if it has one."""
        try:
            pane = self.panes[self._paths.index(path)]
        except ValueError:
            return path
        return str(getattr(pane, "media_path", "") or path)

    def visible_panes(self) -> list[VideoPane]:
        """Return panes currently selected and displayed (in grid or detached)."""
        if self._fullscreen_pane is not None:
            try:
                index = self.panes.index(self._fullscreen_pane)
            except ValueError:
                return []
            shown = [self._fullscreen_pane] if self._is_pane_enabled(index) else []
            for idx, (path, pane) in enumerate(zip(self._paths, self.panes, strict=False)):
                if path in self._detached_paths and pane is not self._fullscreen_pane:
                    if self._is_pane_enabled(idx):
                        shown.append(pane)
            return shown
        return [pane for index, pane in enumerate(self.panes) if self._is_pane_enabled(index)]

    def is_pane_detached(self, path: str) -> bool:
        """Whether *path* is currently shown in its own detached window."""
        return path in self._detached_paths

    def set_pane_detached(self, path: str, detached: bool) -> VideoPane | None:
        """Mark *path* detached from or returned to this grid layout."""
        try:
            idx = self._paths.index(path)
        except ValueError:
            return None
        pane = self.panes[idx]
        if detached:
            if path in self._detached_paths:
                return pane
            if self._fullscreen_pane is pane:
                self._fullscreen_pane = None
            self._detached_paths.add(path)
            self._layout.removeWidget(pane)
        else:
            if path not in self._detached_paths:
                return pane
            self._detached_paths.discard(path)
            pane.setParent(self)
        self._relayout()
        self._update_labels()
        self.displayed_panes_changed.emit()
        return pane

    def reorder_panes(self, order: Sequence[str]) -> bool:
        """Arrange loaded camera panes in *order* without reloading decoders."""
        new_order = [p for p in order if p in self._paths]
        new_order.extend(p for p in self._paths if p not in new_order)
        if new_order == self._paths:
            return False
        by_path = {
            path: (
                self.panes[i],
                self._is_pane_enabled(i),
            )
            for i, path in enumerate(self._paths)
        }
        self._paths = new_order
        self.panes = [by_path[p][0] for p in new_order]
        self._pane_enabled = [by_path[p][1] for p in new_order]
        self._relayout()
        self._update_labels()
        self.displayed_panes_changed.emit()
        return True

    def move_pane(self, path: str, delta: int) -> tuple[tuple[str, ...], tuple[str, ...]] | None:
        """Shift camera *path* by *delta* slots and emit ``panes_reordered``."""
        try:
            idx = self._paths.index(path)
        except ValueError:
            return None
        target = max(0, min(len(self._paths) - 1, idx + delta))
        if target == idx:
            return None
        before = tuple(self._paths)
        reordered = list(self._paths)
        reordered.insert(target, reordered.pop(idx))
        after = tuple(reordered)
        if self.reorder_panes(after):
            self.panes_reordered.emit(before, after)
            return before, after
        return None

    def camera_views(self) -> dict[str, dict[str, float]]:
        """Non-default ``(zoom, pan_x, pan_y)`` transforms keyed by camera path."""
        views: dict[str, dict[str, float]] = {}
        for path, pane in zip(self._paths, self.panes, strict=False):
            surface = getattr(pane, "surface", None)
            if surface is None or surface.is_default_view:
                continue
            zoom, px, py = surface.view_transform()
            views[path] = {"zoom": zoom, "pan_x": px, "pan_y": py}
        return views

    def apply_camera_views(
        self, views: Mapping[str, Mapping[str, float]], *, defer_unloaded: bool = False
    ) -> None:
        """Restore per-camera zoom/pan transforms, optionally deferring until panes open."""
        if defer_unloaded:
            self._pending_camera_views = {
                str(p): {str(k): float(v) for k, v in spec.items()} for p, spec in views.items()
            }
        for path, pane in zip(self._paths, self.panes, strict=False):
            surface = getattr(pane, "surface", None)
            if surface is None:
                continue
            spec = views.get(path)
            if spec:
                surface.set_view_transform(
                    float(spec.get("zoom", 1.0)),
                    float(spec.get("pan_x", 0.0)),
                    float(spec.get("pan_y", 0.0)),
                )
            elif not defer_unloaded:
                surface.reset_view()

    def clear_camera_views(self) -> None:
        """Forget deferred camera view transforms and grid override on session reset."""
        self._pending_camera_views.clear()
        self._grid_user_overridden = False

    def clear(self) -> None:
        """Remove all camera panes and reset per-session grid state."""
        for path in list(self._paths):
            self.remove_pane(path)
        self.clear_camera_views()
        self.set_grid_mode(False)

    def _is_pane_enabled(self, index: int) -> bool:
        """Treat panes added without an enabled flag as visible."""
        return index >= len(self._pane_enabled) or self._pane_enabled[index]

    def frame_records_at(self, t_master: float) -> list[dict[str, Any]]:
        """Return per-video frame records at *t_master* for annotation storage.

        Each record: {"path": str, "frame_index": int, "media_timestamp": float}.
        This is the single authority for frame computation — every caller
        must use this rather than replicating the fps/time_map logic.
        """
        records: list[dict[str, Any]] = []
        for path, pane in zip(self._paths, self.panes, strict=False):
            frame_index, media_timestamp = pane.frame_record_at(t_master)
            records.append(
                {
                    "path": path,
                    "frame_index": frame_index,
                    "media_timestamp": media_timestamp,
                }
            )
        return records

    @property
    def grid_mode(self) -> bool:
        """Whether camera panes are arranged in an NxN grid."""
        return self._grid_mode

    def set_grid_mode(self, enabled: bool) -> None:
        """Switch between horizontal-strip and NxN grid layout."""
        enabled = bool(enabled)
        if enabled == self._grid_mode:
            return
        self._grid_mode = enabled
        self._relayout()
        self.grid_mode_changed.emit(enabled)

    def set_user_grid_mode(self, enabled: bool) -> None:
        """Apply an explicit user Grid View choice so auto-grid respects it."""
        self._grid_user_overridden = True
        self.set_grid_mode(enabled)

    def auto_enable_grid_for_multi_camera(self) -> bool:
        """Switch to NxN grid once 4+ cameras load unless the user chose otherwise."""
        if not self._grid_user_overridden and not self._grid_mode and len(self._paths) >= 4:
            self.set_grid_mode(True)
            return True
        return False

    @property
    def pan_mode(self) -> bool:
        """Whether camera panes pan on plain left-button drag when magnified."""
        return self._pan_mode

    def set_pan_mode(self, enabled: bool) -> None:
        """Turn left-drag panning on or off across every camera pane."""
        enabled = bool(enabled)
        if enabled == self._pan_mode:
            return
        self._pan_mode = enabled
        if enabled:
            self._suspended_place_mode = bool(self._marker_place_mode)
            if self._point_edit_mode:
                super().set_point_edit_mode(False)
            if self._marker_place_mode:
                super().set_marker_place_mode(False)
        elif self._suspended_place_mode:
            self._suspended_place_mode = False
            super().set_marker_place_mode(True)
        for pane in self.panes:
            if hasattr(pane, "set_pan_mode"):
                pane.set_pan_mode(enabled)
        self.pan_mode_changed.emit(enabled)

    def set_point_edit_mode(self, enabled: bool) -> None:
        """Turn Fix Tracker on or off, exiting Pan mode when enabled."""
        if enabled:
            self._suspended_place_mode = False
            if self._pan_mode:
                self.set_pan_mode(False)
        super().set_point_edit_mode(enabled)

    def set_marker_place_mode(self, enabled: bool) -> None:
        """Turn 3D-marker/prop click placement on or off, exiting Pan mode when enabled."""
        self._suspended_place_mode = False
        if enabled and self._pan_mode:
            self.set_pan_mode(False)
        super().set_marker_place_mode(enabled)

    def add_pane(
        self,
        path: str,
        *,
        media_path: str | None = None,
        on_file_loaded: Callable[[], None] | None = None,
    ) -> VideoPane:
        """Add a pane identified by original *path*, playing *media_path* if supplied."""
        pane = VideoPane(self)
        pane.activated.connect(lambda _p=path: self.pane_activated.emit(_p))
        pane.double_clicked.connect(self._on_pane_double_clicked)
        pane.point_moved.connect(self.point_moved)
        pane.marker_clicked.connect(lambda x, y, _p=path: self.marker_clicked.emit(_p, x, y))
        pane.custom_point_moved.connect(
            lambda name, frame, x, y, _p=path: self.custom_point_moved.emit(_p, name, frame, x, y)
        )
        canvas = getattr(pane, "paint_canvas", None)  # stand-in panes have none
        if canvas is not None:
            canvas.drag_preview_changed.connect(self.refresh_point_edits)
        # Forward right-click with path so MainWindow can build a context menu.
        if on_file_loaded is not None:
            pane.file_loaded.connect(on_file_loaded)
        pane.right_clicked.connect(lambda pos, _p=path: self.pane_right_clicked.emit(_p, pos))
        # Width by column stretch alone, so two cameras split the strip in
        # proportion to their pictures rather than to their name labels.
        policy = pane.sizePolicy()
        policy.setHorizontalPolicy(QSizePolicy.Policy.Ignored)
        pane.setSizePolicy(policy)
        surface = getattr(pane, "surface", None)  # stand-in panes have none
        if surface is not None:
            surface.view_changed.connect(self._fit_panes_to_picture)
            surface.installEventFilter(self)
            pending_view = self._pending_camera_views.pop(path, None)
            if pending_view is not None:
                surface.set_view_transform(
                    float(pending_view.get("zoom", 1.0)),
                    float(pending_view.get("pan_x", 0.0)),
                    float(pending_view.get("pan_y", 0.0)),
                )
        paint_canvas = getattr(pane, "paint_canvas", None)
        if paint_canvas is not None:
            paint_canvas.installEventFilter(self)
            if self._hidden_bodyparts and hasattr(paint_canvas, "set_hidden_bodyparts"):
                paint_canvas.set_hidden_bodyparts(self._hidden_bodyparts)
        pane.installEventFilter(self)
        self.panes.append(pane)
        self._paths.append(path)
        self._pane_enabled.append(True)
        self._apply_held_overlays(pane, path)
        if self._pan_mode:
            pane.set_pan_mode(True)
        pane.open(media_path or path)
        if self._batch_depth == 0:
            self._relayout()
            self._update_labels()
        self.pane_attached.emit(path)
        return pane

    def remove_pane(self, path: str) -> None:
        """Remove a video pane by path."""
        try:
            idx = self._paths.index(path)
        except ValueError:
            return

        pane = self.panes.pop(idx)
        self._paths.pop(idx)
        self._detached_paths.discard(path)
        self._pending_camera_views.pop(path, None)
        if idx < len(self._pane_enabled):
            self._pane_enabled.pop(idx)
        # The held tracks own channel readers over mmap'd pyramids. A camera the
        # user removed is not coming back on its own, so holding them past this
        # point is retention with no reader.
        self._overlay_tracks.pop(path, None)

        if self._fullscreen_pane == pane:
            self._fullscreen_pane = None

        self._layout.removeWidget(pane)
        # After the model no longer lists this pane, so a listener persists the
        # session as it will be, and before `close()`, which is what terminates
        # the client and can fault.
        self.pane_detached.emit(path)
        pane.close()
        pane.deleteLater()
        if self._batch_depth == 0:
            self._relayout()
            self._update_labels()
            self.displayed_panes_changed.emit()

    def shutdown(self) -> None:
        """Stop every pane's decoder before their Qt parent is destroyed.

        Each pane is torn down independently. A pane owns a decode thread
        that outlives its widget, so letting one failure abort the loop leaves
        every later pane's thread running and the process never exits — the
        window appears to refuse to close.
        """
        for pane in self.panes:
            try:
                pane.close()
            except Exception:
                logger.exception("Ignoring a failure while closing a video pane")
            try:
                pane.deleteLater()
            except RuntimeError:
                logger.debug("Video pane was already destroyed", exc_info=True)
        self.panes.clear()
        self._paths.clear()
        self._detached_paths.clear()
        self._pending_camera_views.clear()
        self._grid_user_overridden = False
        self._fullscreen_pane = None
        self._pane_enabled.clear()
        self._overlay_tracks.clear()
        self._tracking_readers.clear()

    def set_offset(self, path: str, offset: float) -> None:
        """Update the time offset for a specific video."""
        try:
            idx = self._paths.index(path)
            mapping = self.panes[idx].time_map
            mapping.adjust_mapping(offset, mapping.drift_ms_per_hour)
        except ValueError:
            pass

    def adjust_mapping(self, path: str, offset: float, drift_ms_per_hour: float) -> None:
        """Adjust manual values without replacing accepted per-frame evidence."""
        if path in self._paths:
            self.panes[self._paths.index(path)].time_map.adjust_mapping(offset, drift_ms_per_hour)

    def set_sync_mapping(
        self,
        path: str,
        offset: float,
        drift_ms_per_hour: float,
        exact_master: np.ndarray | None = None,
        exact_source: np.ndarray | None = None,
        prepared_mapping: PreparedExactMapping | None = None,
    ) -> None:
        """Apply a user-accepted absolute synchronization mapping to one video."""
        try:
            idx = self._paths.index(path)
            pane = self.panes[idx]
            pane.time_map.set_mapping(offset, drift_ms_per_hour)
            if prepared_mapping is not None:
                pane.time_map.install_prepared_exact_mapping(prepared_mapping)
            elif exact_master is not None and exact_source is not None:
                # Undo and a reopened session hand back the frozen arrays the
                # fit produced; `set_exact_mapping` shares those unscanned.
                pane.time_map.set_exact_mapping(exact_master, exact_source)
        except ValueError:
            pass

    def set_pane_visible(self, path: str, visible: bool) -> None:
        """Show or hide a video pane without unloading it."""
        try:
            idx = self._paths.index(path)
        except ValueError:
            return
        while len(self._pane_enabled) < len(self.panes):
            self._pane_enabled.append(True)
        if self._pane_enabled[idx] == visible:
            return
        self._pane_enabled[idx] = visible
        if not visible and self._fullscreen_pane is self.panes[idx]:
            self._fullscreen_pane = None
        if path in self._detached_paths:
            self.detached_visibility_changed.emit(path, visible)
        self._relayout()
        self.displayed_panes_changed.emit()

    # ── Internal ──────────────────────────────────────────────────────

    def begin_batch_add(self) -> None:
        """Defer relayout until end_batch_add(). Use for multi-file drops."""
        self._batch_depth += 1

    def end_batch_add(self) -> None:
        """Resume relayout after a batch add sequence."""
        self._batch_depth = max(0, self._batch_depth - 1)
        if self._batch_depth == 0:
            self._relayout()
            self._update_labels()
            self.displayed_panes_changed.emit()

    def set_empty_widget(self, widget: QWidget) -> None:
        """Hold the window's empty state in the grid wherever no pane is shown.

        Every relayout empties the layout. The window's empty state used to be
        added to it once, so the first relayout -- the start of a multi-file
        load -- dropped it out of the layout while it stayed visible, and the
        grid's own placeholder was drawn over it.
        """
        self._empty_widget = widget
        self.refresh_empty()

    def refresh_empty(self) -> None:
        """Re-place the empty state after its owner changed whether it shows."""
        if not self.visible_panes():
            self._relayout()

    def _place_empty(self) -> None:
        """No pane to show: the window's empty state if it shows, else the grid's note.

        The note is for a grid whose cameras are all switched off while other
        sources are open, when the window's empty state is rightly hidden.
        """
        empty = self._empty_widget
        if empty is not None and not empty.isHidden():
            self.lbl_empty.setVisible(False)
            self._layout.addWidget(empty, 0, 0)
        else:
            self.lbl_empty.setVisible(True)
            self._layout.addWidget(self.lbl_empty, 0, 0)

    def _relayout(self) -> None:
        """Remove all widgets from the grid and re-add them in the
        current arrangement (strip or NxN).  Widgets stay parented to
        *self* the whole time — only their grid position changes."""

        self.setUpdatesEnabled(False)
        try:
            # Remove every widget from the layout without unparenting
            while self._layout.count():
                self._layout.takeAt(0)

            # Reset stretches
            for c in range(self._layout.columnCount()):
                self._layout.setColumnStretch(c, 0)
            for r in range(self._layout.rowCount()):
                self._layout.setRowStretch(r, 0)

            for path, pane in zip(self._paths, self.panes, strict=False):
                if path not in self._detached_paths:
                    pane.setVisible(False)
            all_visible = self.visible_panes()
            pane_to_path = {pane: path for path, pane in zip(self._paths, self.panes, strict=False)}
            visible_panes = [
                pane for pane in all_visible if pane_to_path.get(pane) not in self._detached_paths
            ]
            n = len(visible_panes)

            # ── Empty state ──────────────────────────────────────────
            if n == 0:
                if not all_visible:
                    self._place_empty()
                else:
                    self.lbl_empty.setVisible(False)
                return

            self.lbl_empty.setVisible(False)

            # ── Fullscreen override ──────────────────────────────────
            if self._fullscreen_pane and self._fullscreen_pane in visible_panes:
                self._fullscreen_pane.setVisible(True)
                self._layout.addWidget(self._fullscreen_pane, 0, 0)
                self._layout.setColumnStretch(0, 1)
                self._layout.setRowStretch(0, 1)
                return

            # ── Normal: only user-enabled panes visible ──────────────
            for pane in visible_panes:
                pane.setVisible(True)

            if self._grid_mode:
                cols = math.ceil(math.sqrt(n))
                for i, pane in enumerate(visible_panes):
                    row, col = divmod(i, cols)
                    self._layout.addWidget(pane, row, col)
                for c in range(cols):
                    self._layout.setColumnStretch(c, 1)
                rows = math.ceil(n / cols)
                for r in range(rows):
                    self._layout.setRowStretch(r, 1)
            else:
                # Horizontal strip: all in row 0. One or two cameras are
                # sized to their pictures by _fit_panes_to_picture.
                for i, pane in enumerate(visible_panes):
                    self._layout.addWidget(pane, 0, i)
                    self._layout.setColumnStretch(i, 1)
                self._layout.setRowStretch(0, 1)
        finally:
            self._fit_panes_to_picture()
            self.setUpdatesEnabled(True)

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._fit_panes_to_picture()

    def _fit_panes_to_picture(self) -> None:
        """Size one or two strip panes to their pictures' aspect.

        A lone camera otherwise fills the whole cell and draws small inside a
        black letterbox, with its name and timecode in the letterbox corners.
        The grid's margins shrink the strip to the pictures' combined shape and
        the column stretches split it by each picture's aspect, so no pane gains
        a minimum size and the grid's own floor is unchanged. Three or more
        cameras, the NxN grid, and the fullscreen pane fill their cells as before.
        """
        if not hasattr(self, "_base_margins"):
            self._base_margins = self._layout.contentsMargins()
        base = self._base_margins
        # Widgets only: anything standing in for a pane that is not one is not laid out.
        visible = [
            pane
            for path, pane in zip(self._paths, self.panes, strict=False)
            if path not in self._detached_paths and isinstance(pane, QWidget) and pane.isVisible()
        ]
        sizes = [getattr(pane, "video_size", None) for pane in visible]
        fit = 0 < len(visible) <= 2 and not self._grid_mode and self._fullscreen_pane is None
        if not fit or any(size is None or not all(size) for size in sizes):
            if self._layout.contentsMargins() != base:
                self._layout.setContentsMargins(base)
            return
        aspects = [size[0] / size[1] for size in sizes if size is not None]
        spacing = self._layout.horizontalSpacing() * (len(visible) - 1)
        width = self.width() - base.left() - base.right()
        height = self.height() - base.top() - base.bottom()
        if width <= spacing or height <= 0:
            return
        row_height = min(float(height), (width - spacing) / sum(aspects))
        spare_x = int((width - spacing - row_height * sum(aspects)) / 2)
        spare_y = int((height - row_height) / 2)
        margins = QMargins(
            base.left() + spare_x,
            base.top() + spare_y,
            base.right() + spare_x,
            base.bottom() + spare_y,
        )
        for column, aspect in enumerate(aspects):
            self._layout.setColumnStretch(column, max(1, round(aspect * 1000)))
        if self._layout.contentsMargins() != margins:
            self._layout.setContentsMargins(margins)

    def _update_labels(self) -> None:
        """Update camera labels, disambiguating duplicate filenames."""
        from collections import defaultdict

        def _base_and_parent(raw: str) -> tuple[str, str]:
            target = Path(raw)
            base = source_display_name(target, with_qualifier=False)
            parent_dir = (
                target.parent.parent
                if target.name in ("joined_trials", "joined_parts")
                else target.parent
            )
            return base, parent_dir.name

        parsed = [_base_and_parent(p) for p in self._paths]
        name_counts: dict[str, int] = defaultdict(int)
        for base, _parent in parsed:
            name_counts[base] += 1

        for i, (base, parent_name) in enumerate(parsed):
            label = f"{parent_name}/{base}" if name_counts[base] > 1 and parent_name else base
            self.panes[i].set_label("" if len(self.panes) == 1 else label)

    def toggle_fullscreen(self, path: str | None = None) -> None:
        """Toggle fullscreen for the pane identified by *path*.

        If *path* is None, the active fullscreen pane or the first in-grid
        enabled pane is used (for toolbar/shortcut use).
        """
        if not self.panes:
            return
        if path is not None:
            if path in self._detached_paths:
                self.detached_fullscreen_requested.emit(path)
                return
            try:
                pane = self.panes[self._paths.index(path)]
            except ValueError:
                return
        elif self._fullscreen_pane is not None:
            pane = self._fullscreen_pane
        else:
            in_grid = next(
                (
                    p
                    for idx, (pth, p) in enumerate(zip(self._paths, self.panes, strict=False))
                    if pth not in self._detached_paths and self._is_pane_enabled(idx)
                ),
                None,
            )
            if in_grid is None:
                return
            pane = in_grid
        self._on_pane_double_clicked(pane)

    def _on_pane_double_clicked(self, pane: VideoPane) -> None:
        """Toggle fullscreen for the clicked pane."""
        try:
            pane_path = self._paths[self.panes.index(pane)]
        except ValueError:
            pane_path = None
        if pane_path is not None and pane_path in self._detached_paths:
            self.detached_fullscreen_requested.emit(pane_path)
            return
        if self._fullscreen_pane is pane:
            self._fullscreen_pane = None
        else:
            self._fullscreen_pane = pane
        self._relayout()
        self.displayed_panes_changed.emit()

    def _path_for_watched(self, watched: QObject) -> str | None:
        for path, pane in zip(self._paths, self.panes, strict=False):
            if watched is pane or (
                isinstance(watched, QWidget)
                and isinstance(pane, QWidget)
                and pane.isAncestorOf(watched)
            ):
                return path
        return None

    def _pane_path_at_global(self, global_pos: QPoint) -> str | None:
        for path, pane in zip(self._paths, self.panes, strict=False):
            if path in self._detached_paths or not pane.isVisible():
                continue
            local = pane.mapFromGlobal(global_pos)
            if pane.rect().contains(local):
                return path
        return None

    def hidden_bodyparts(self) -> frozenset[str]:
        """Return body-part names currently hidden by the per-bodypart filter."""
        return frozenset(self._hidden_bodyparts)

    def set_bodypart_visible(self, name: str, visible: bool) -> None:
        """Show or hide a single body part across all camera pose overlays."""
        if visible:
            self._hidden_bodyparts.discard(name)
        else:
            self._hidden_bodyparts.add(name)
        self._push_hidden_bodyparts()

    def show_all_bodyparts(self) -> None:
        """Restore visibility for every filtered body part."""
        if not self._hidden_bodyparts:
            return
        self._hidden_bodyparts.clear()
        self._push_hidden_bodyparts()

    def _push_hidden_bodyparts(self) -> None:
        frozen = frozenset(self._hidden_bodyparts)
        for pane in self.panes:
            canvas = getattr(pane, "paint_canvas", None)
            if canvas is not None and hasattr(canvas, "set_hidden_bodyparts"):
                canvas.set_hidden_bodyparts(frozen)

    def _start_tile_reorder_press(self, watched: QObject, event: QMouseEvent) -> bool:
        path = self._path_for_watched(watched)
        if path is None or path in self._detached_paths:
            return False
        pane = self.panes[self._paths.index(path)]
        lbl = getattr(pane, "lbl_name", None)
        in_header = (
            lbl is not None
            and lbl.isVisible()
            and lbl.geometry().contains(pane.mapFromGlobal(event.globalPosition().toPoint()))
        )
        ctrl_held = bool(event.modifiers() & Qt.KeyboardModifier.ControlModifier)
        pan_gesture = ctrl_held or self._pan_mode
        if bool(event.modifiers() & Qt.KeyboardModifier.AltModifier):
            self._pending_header_drag = None
            self._drag_source_path = path
            self._drag_origin_global = event.globalPosition().toPoint()
            return True
        if (
            in_header
            and not pan_gesture
            and not self._point_edit_mode
            and not self._marker_place_mode
        ):
            self._pending_header_drag = (path, event.globalPosition().toPoint())
        else:
            self._pending_header_drag = None
        return False

    def _finish_tile_reorder_release(self, end_pos: QPoint) -> None:
        src = self._drag_source_path
        origin = self._drag_origin_global
        self._drag_source_path = None
        self._drag_origin_global = None
        if src is None or origin is None or (end_pos - origin).manhattanLength() < 8:
            return
        dst = self._pane_path_at_global(end_pos)
        if dst is not None and dst != src and src in self._paths and dst in self._paths:
            before = tuple(self._paths)
            reordered = list(self._paths)
            reordered.insert(reordered.index(dst), reordered.pop(reordered.index(src)))
            after = tuple(reordered)
            if self.reorder_panes(after):
                self.panes_reordered.emit(before, after)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # noqa: N802
        """Allow Alt+Left-drag (or dragging a camera's top-left title) to reorder tiles."""
        if len(self._paths) >= 2 and isinstance(event, QMouseEvent):
            etype = event.type()
            if etype == QEvent.Type.MouseButtonDblClick:
                self._pending_header_drag = None
                self._drag_source_path = None
                self._drag_origin_global = None
                return super().eventFilter(watched, event)
            if (
                etype == QEvent.Type.MouseButtonPress
                and event.button() == Qt.MouseButton.LeftButton
            ):
                if self._start_tile_reorder_press(watched, event):
                    return True
            elif etype == QEvent.Type.MouseMove:
                if self._pending_header_drag is not None:
                    src_path, origin = self._pending_header_drag
                    if not bool(event.buttons() & Qt.MouseButton.LeftButton):
                        self._pending_header_drag = None
                    elif (event.globalPosition().toPoint() - origin).manhattanLength() >= 8:
                        self._pending_header_drag = None
                        self._drag_source_path = src_path
                        self._drag_origin_global = origin
                        return True
                if self._drag_source_path is not None:
                    return True
            elif (
                etype == QEvent.Type.MouseButtonRelease
                and event.button() == Qt.MouseButton.LeftButton
            ):
                self._pending_header_drag = None
                if self._drag_source_path is not None:
                    self._finish_tile_reorder_release(event.globalPosition().toPoint())
                    return True
        return super().eventFilter(watched, event)
