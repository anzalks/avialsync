"""The "Fix Tracker" gesture: grabbing a predicted point and putting it right.

Split out of :mod:`avialsync.ui.video_overlay` because painting a marker and
dragging one are separate concerns and the combined module ran past the
500-line rule.  The mixin is applied to ``PaintCanvas``, which supplies the
three things it needs from the overlay side -- the tracks, where they resolve
to right now, and the video-to-widget transform.

It never writes to the correction store.  A finished drag becomes a
:class:`~avialsync.core.point_edits.PointMove` on ``point_moved``; the window
puts it through the command bus so the edit is undoable and marks the document
dirty.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

import numpy as np
from PySide6.QtCore import QEvent, Qt, Signal
from PySide6.QtGui import (
    QColor,
    QContextMenuEvent,
    QKeyEvent,
    QMouseEvent,
    QPainter,
    QPen,
    QWheelEvent,
)
from PySide6.QtWidgets import QApplication, QWidget

from avialsync.core.point_edits import PointEditStore, PointKey, PointMove

if TYPE_CHECKING:
    from avialsync.ui.marker_overlay import ResolvedPoint
    from avialsync.ui.video_overlay import OverlayTrack

__all__ = [
    "PointEditMixin",
    "CUSTOM_MARKER_SOURCE",
    "CORRECTION_RADIUS",
    "HANDLE_RADIUS",
    "HIT_RADIUS",
    "REVISIT_RADIUS",
]

#: Ring drawn around a coordinate the user has corrected by hand. Sized outside
#: the ensemble marker so both remain readable at once.
CORRECTION_RADIUS = 8
#: Grab handle drawn in edit mode, and how near the pointer has to be to take
#: hold of one.  The hit radius is the more generous of the two: a 4 px marker
#: is not a mouse target, and a pose point often sits on a dark, textured area
#: where the handle itself is hard to see.
HANDLE_RADIUS = 9
HIT_RADIUS = 14
#: Ring drawn around a point the Changes panel has navigated to. Wider than
#: both, so it reads as "this one" rather than as another marker.
REVISIT_RADIUS = 14

#: ``PointKey.source_id`` of a hand-placed 3D marker. A custom marker belongs to
#: no pose file, so its key names this instead; a drag of one leaves on
#: ``custom_point_moved`` rather than ``point_moved``, and never reaches the
#: correction store.
CUSTOM_MARKER_SOURCE = "<custom-marker>"


@dataclass
class _Drag:
    """A grab in progress: what is held, and where it has been moved to.

    ``key`` names the file column the value belongs to and ``name`` the label
    it was grabbed under; after an accepted identity flip those differ, and a
    correction needs both.
    """

    key: PointKey
    name: str
    before: tuple[float, float] | None
    position: tuple[float, float]


class PointEditMixin(QWidget):
    """Mouse handling for correcting a tracked point.

    A ``QWidget`` base rather than a bare mixin so that the Qt calls it makes
    -- cursor, mouse tracking, repaint -- are declared where they are used
    instead of being asserted about a host it cannot see. ``PaintCanvas``
    derives from this and supplies the three overlay-side members below.
    """

    #: Emitted with a :class:`PointMove` when a drag finishes somewhere new.
    #: The canvas does not apply it: the window routes it through the command
    #: bus so the correction is undoable and marks the document dirty.
    point_moved = Signal(object)
    #: ``(name, frame, x, y)`` when a hand-placed 3D marker has been dragged.
    custom_point_moved = Signal(str, int, float, float)
    #: ``(x, y)`` in video pixels: a left click while placing a 3D marker.
    marker_clicked = Signal(float, float)
    #: Emitted while a Fix Tracker drag moves or finishes so sibling cameras update epipolar guides.
    drag_preview_changed = Signal()

    # ── supplied by the host canvas ──────────────────────────────────
    tracks: list[OverlayTrack]

    def _resolve(self, track: OverlayTrack) -> list[ResolvedPoint]:  # pragma: no cover - host
        raise NotImplementedError

    def _video_scale(self) -> tuple[float, float, float] | None:  # pragma: no cover - host
        raise NotImplementedError

    def _resolve_custom(self) -> list[ResolvedPoint]:  # pragma: no cover - host
        raise NotImplementedError

    # ── state ────────────────────────────────────────────────────────

    def _init_point_editing(self) -> None:
        #: How to find the column a displayed point is reading. Set by the
        #: window; identity until an accepted flip makes the two differ.
        self._identity_resolver: Callable[[str, str, int], str] | None = None
        """Set up correction state.  Called from the canvas's ``__init__``."""
        #: Hand corrections, owned by the window and shared by every pane.
        self._edits: PointEditStore | None = None
        self._edit_mode = False
        self._drag: _Drag | None = None
        self._hover: PointKey | None = None
        #: A point the Changes panel has just sent the user back to. Drawn
        #: whether or not the mode is on: revisiting a correction is a review
        #: gesture, and with nine markers on screen landing on the right frame
        #: is only half the answer.
        self._highlight: PointKey | None = None
        #: Placing a new 3D marker: a left click anywhere names its position.
        self._place_mode = False
        #: Current pointer in video pixels while placing or dragging, for the loupe.
        self._loupe_video_xy: tuple[float, float] | None = None

    def set_identity_resolver(self, resolver: Callable[[str, str, int], str] | None) -> None:
        """Say how to find the column a displayed point is currently showing.

        ``resolver(source_id, displayed name, sample index) -> column``.  With
        no resolver the two are the same, which is the answer for every source
        that has no accepted identity flip.
        """
        self._identity_resolver = resolver

    def data_point(self, source_id: str, name: str, index: int) -> str:
        """The column behind the marker labelled *name* at *index*."""
        if self._identity_resolver is None or not source_id:
            return name
        return self._identity_resolver(source_id, name, index) or name

    def set_point_edits(self, edits: PointEditStore | None) -> None:
        """Adopt the session's correction store, or drop it."""
        self._edits = edits
        self.update()

    def set_edit_mode(self, enabled: bool) -> None:
        """Turn "Fix Tracker" on or off for this pane.

        Off, the canvas is transparent to the mouse exactly as before, so
        double-click, context menu, wheel zoom and middle-drag pan reach the
        video surface untouched.  On, it takes the pointer and hands back
        anything that is not a left-button gesture on a point.
        """
        enabled = bool(enabled)
        if enabled == self._edit_mode:
            return
        had_drag = self._drag is not None
        self._edit_mode = enabled
        self._drag = None
        self._hover = None
        self._capture_mouse()
        if had_drag:
            self.drag_preview_changed.emit()

    def set_place_mode(self, enabled: bool) -> None:
        """Take a left click anywhere as the position of a new 3D marker.

        Same capture as edit mode -- everything else still reaches the video
        surface -- but a click places rather than grabs.
        """
        enabled = bool(enabled)
        if enabled == self._place_mode:
            return
        self._place_mode = enabled
        self._capture_mouse()

    def _capture_mouse(self) -> None:
        """Take the pointer while either mode is on, and give it back after."""
        active = self._edit_mode or self._place_mode
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, not active)
        self.setMouseTracking(active)
        if not active:
            self._loupe_video_xy = None
        if active:
            self.setCursor(Qt.CursorShape.CrossCursor)
        else:
            self.unsetCursor()
        self.update()

    @property
    def edit_mode(self) -> bool:
        """Whether this pane is currently accepting point corrections."""
        return self._edit_mode

    def set_highlighted_point(self, key: PointKey | None) -> None:
        """Ring one coordinate until something else is highlighted."""
        if key == self._highlight:
            return
        self._highlight = key
        self.update()

    @property
    def highlighted_point(self) -> PointKey | None:
        """The coordinate currently being pointed out, if any."""
        return self._highlight

    @property
    def active_drag_point(self) -> tuple[str, tuple[float, float]] | None:
        """``(name, (x, y))`` currently being dragged in Fix Tracker, if any."""
        if self._drag is None:
            return None
        return self._drag.name, self._drag.position

    def cancel_active_drag(self) -> bool:
        """Abort an in-progress point drag and restore the pre-drag coordinate."""
        if self._drag is None:
            return False
        self._drag = None
        self._loupe_video_xy = None
        self.setCursor(Qt.CursorShape.OpenHandCursor if self._hover else Qt.CursorShape.CrossCursor)
        self.update()
        self.drag_preview_changed.emit()
        return True

    def keyPressEvent(self, event: QKeyEvent) -> None:
        """Cancel an active drag when Escape is pressed directly on the overlay."""
        if event.key() == Qt.Key.Key_Escape and self.cancel_active_drag():
            event.accept()
            return
        super().keyPressEvent(event)

    # ── what the drag draws ──────────────────────────────────────────

    @staticmethod
    def draw_correction_ring(painter: QPainter, color: QColor, x: float, y: float) -> None:
        """Ring a coordinate a person moved, so it never reads as model output."""
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(QColor(255, 255, 255, 220), 2, Qt.PenStyle.DotLine))
        painter.drawEllipse(
            int(x) - CORRECTION_RADIUS,
            int(y) - CORRECTION_RADIUS,
            CORRECTION_RADIUS * 2,
            CORRECTION_RADIUS * 2,
        )
        painter.setPen(QPen(color, 1))
        painter.setBrush(color)

    @staticmethod
    def draw_revisit_ring(painter: QPainter, x: float, y: float) -> None:
        """Ring the point the Changes panel sent the user back to."""
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(QColor(0, 0, 0, 170), 5))
        painter.drawEllipse(
            int(x) - REVISIT_RADIUS, int(y) - REVISIT_RADIUS, REVISIT_RADIUS * 2, REVISIT_RADIUS * 2
        )
        painter.setPen(QPen(QColor(255, 255, 255), 2))
        painter.drawEllipse(
            int(x) - REVISIT_RADIUS, int(y) - REVISIT_RADIUS, REVISIT_RADIUS * 2, REVISIT_RADIUS * 2
        )

    @staticmethod
    def draw_handle(painter: QPainter, color: QColor, x: float, y: float, *, held: bool) -> None:
        """Draw the grab target shown in edit mode."""
        painter.setBrush(Qt.BrushStyle.NoBrush)
        # Dark under-stroke: a thin coloured ring disappears over pale fur, and
        # a handle you cannot see is a handle you cannot aim at.
        painter.setPen(QPen(QColor(0, 0, 0, 170), 4 if held else 3))
        painter.drawEllipse(
            int(x) - HANDLE_RADIUS, int(y) - HANDLE_RADIUS, HANDLE_RADIUS * 2, HANDLE_RADIUS * 2
        )
        painter.setPen(QPen(QColor(255, 255, 255) if held else color, 2 if held else 1))
        painter.drawEllipse(
            int(x) - HANDLE_RADIUS, int(y) - HANDLE_RADIUS, HANDLE_RADIUS * 2, HANDLE_RADIUS * 2
        )
        painter.setBrush(color)

    # ── hit testing ──────────────────────────────────────────────────

    def point_at(self, widget_x: float, widget_y: float) -> ResolvedPoint | None:
        """Return the correctable point nearest *(widget_x, widget_y)*, if near.

        Resolution goes through the same method the painter uses, so the handle
        the user grabs is by construction the marker they can see.  The
        ensemble wins where markers overlap, matching what is drawn on top.
        """
        geometry = self._video_scale()
        if geometry is None:
            return None
        scale, offset_x, offset_y = geometry
        if scale <= 0.0:
            return None

        best: ResolvedPoint | None = None
        best_distance = float(HIT_RADIUS)
        best_is_ensemble = False
        candidates = [(track.is_ensemble, self._resolve(track)) for track in self.tracks]
        # A hand-placed marker is drawn on top of everything, so it wins ties.
        candidates.append((True, self._resolve_custom()))
        for is_ensemble, points in candidates:
            for point in points:
                if point.key is None:
                    continue
                dx = offset_x + point.x * scale - widget_x
                dy = offset_y + point.y * scale - widget_y
                distance = float(np.hypot(dx, dy))
                if distance > HIT_RADIUS:
                    continue
                better = distance < best_distance or (
                    is_ensemble and not best_is_ensemble and distance <= best_distance
                )
                if better:
                    best = point
                    best_distance = distance
                    best_is_ensemble = is_ensemble
        return best

    def custom_marker_at(self, widget_x: float, widget_y: float) -> ResolvedPoint | None:
        """The hand-placed 3D marker under *(widget_x, widget_y)*, if any.

        DLC points are deliberately not candidates: this is what the pane's
        context menu asks before offering to delete a marker, and a model's
        prediction is not the user's to delete.
        """
        point = self.point_at(widget_x, widget_y)
        if point is None or point.key is None or point.key.source_id != CUSTOM_MARKER_SOURCE:
            return None
        return point

    def _to_video(self, widget_x: float, widget_y: float) -> tuple[float, float] | None:
        """Convert widget coordinates to video pixels, clamped to the frame."""
        geometry = self._video_scale()
        if geometry is None:
            return None
        scale, offset_x, offset_y = geometry
        if scale <= 0.0:
            return None
        x = (widget_x - offset_x) / scale
        y = (widget_y - offset_y) / scale
        size = getattr(self.parent(), "video_size", None)
        if size:
            width, height = size
            if width and height:
                x = min(max(x, 0.0), float(width))
                y = min(max(y, 0.0), float(height))
        return x, y

    # ── the gesture ──────────────────────────────────────────────────

    def _forward(self, event: QEvent) -> None:
        """Hand an event we do not own back to the video surface.

        In edit mode this widget is opaque to the mouse, so wheel zoom, the
        middle-button pan, double-click fullscreen and the pane context menu
        would all stop working.  The surface shares this widget's geometry --
        both occupy the same grid cell -- so its local coordinates are ours.
        """
        surface = getattr(self.parent(), "surface", None)
        if surface is None:
            event.ignore()
            return
        QApplication.sendEvent(surface, event)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton and bool(
            event.modifiers() & Qt.KeyboardModifier.ControlModifier
        ):
            self._forward(event)
            return
        if self._place_mode and event.button() == Qt.MouseButton.LeftButton:
            position = event.position()
            placed = self._to_video(position.x(), position.y())
            if placed is not None:
                self.marker_clicked.emit(float(placed[0]), float(placed[1]))
            event.accept()
            return
        if not self._edit_mode or event.button() != Qt.MouseButton.LeftButton:
            self._forward(event)
            return
        position = event.position()
        point = self.point_at(position.x(), position.y())
        if point is None or point.key is None:
            # Not a grab: let the surface have it, so a stray click in edit
            # mode behaves as it does everywhere else.
            self._forward(event)
            return
        if point.key.source_id == CUSTOM_MARKER_SOURCE:
            before: tuple[float, float] | None = (point.x, point.y)
        else:
            before = self._edits.get(point.key) if self._edits is not None else None
        self._drag = _Drag(
            key=point.key, name=point.name, before=before, position=(point.x, point.y)
        )
        self._hover = point.key
        self.setCursor(Qt.CursorShape.ClosedHandCursor)
        event.accept()
        self.update()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        surface = getattr(self.parent(), "surface", None)
        if surface is not None and getattr(surface, "is_panning", False):
            self._forward(event)
            return
        if self._place_mode and not self._edit_mode:
            self._loupe_video_xy = self._to_video(event.position().x(), event.position().y())
            self.update()
            event.accept()
            return
        if not self._edit_mode:
            self._forward(event)
            return
        position = event.position()
        if self._drag is None:
            self._loupe_video_xy = None
            hovered = self.point_at(position.x(), position.y())
            key = hovered.key if hovered is not None else None
            if key != self._hover:
                self._hover = key
                self.setCursor(Qt.CursorShape.OpenHandCursor if key else Qt.CursorShape.CrossCursor)
                self.update()
            event.accept()
            return
        moved = self._to_video(position.x(), position.y())
        if moved is not None:
            self._drag.position = moved
            self._loupe_video_xy = moved
            self.update()
            self.drag_preview_changed.emit()
        event.accept()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        surface = getattr(self.parent(), "surface", None)
        if surface is not None and getattr(surface, "is_panning", False):
            self._forward(event)
            return
        if not self._edit_mode or self._drag is None:
            self._forward(event)
            return
        drag = self._drag
        self._drag = None
        self._loupe_video_xy = None
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        event.accept()
        self.update()
        self.drag_preview_changed.emit()
        after = (float(drag.position[0]), float(drag.position[1]))
        if drag.before is not None and drag.before == after:
            # A click that put the point back exactly where it already was is
            # not an edit; pushing it would add an undo step that does nothing.
            return
        if drag.key.source_id == CUSTOM_MARKER_SOURCE:
            self.custom_point_moved.emit(drag.key.point, drag.key.index, after[0], after[1])
            return
        self.point_moved.emit(
            PointMove(key=drag.key, before=drag.before, after=after, shown_as=drag.name)
        )

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:
        self._forward(event)

    def wheelEvent(self, event: QWheelEvent) -> None:
        self._forward(event)

    def contextMenuEvent(self, event: QContextMenuEvent) -> None:
        self._forward(event)

    def leaveEvent(self, event: QEvent) -> None:
        """Drop the hover highlight and loupe when the pointer leaves the pane."""
        if self._loupe_video_xy is not None and self._drag is None:
            self._loupe_video_xy = None
            self.update()
        if self._hover is not None and self._drag is None:
            self._hover = None
            self.update()
        super().leaveEvent(event)
