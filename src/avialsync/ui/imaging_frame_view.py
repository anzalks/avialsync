"""The two-photon picture: fitted, zoomable and pannable, or a message in its place.

It behaves like the video surface (``ui/video_pane.py``): the wheel zooms around
the cursor, the middle button pans a magnified picture, and the zoom strip in
the corner zooms about the centre or resets. The zoom belongs to this view
alone; the video and 3D panes keep their own.

Enlarged, every imaging pixel stays a sharp square, the field's convention for
reading single-cell detail. Shrunk, the reduction filters, because dropping
whole rows and columns would alias the picture.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from PySide6.QtCore import QEvent, QPointF, QRectF, Qt, Signal
from PySide6.QtGui import (
    QImage,
    QMouseEvent,
    QPainter,
    QPaintEvent,
    QPixmap,
    QResizeEvent,
    QWheelEvent,
)
from PySide6.QtWidgets import QGridLayout, QSizePolicy, QWidget

from avialsync.ui.i18n import tr
from avialsync.ui.imaging_projection import draw_all_rois_layer, draw_imaging_overlays
from avialsync.ui.zoom_controls import ZOOM_STEP, ZoomControls

__all__ = ["ImagingFrameView"]

#: Largest magnification over the fitted picture.
MAX_ZOOM = 40.0


class ImagingFrameView(QWidget):
    """Paint one composed imaging frame with its own zoom and pan."""

    #: ``(ix, iy)`` in image pixels while hovering, or ``None`` when leaving the image.
    pixel_hovered = Signal(object)
    #: ``(ix, iy)`` in image pixels when left-clicked.
    pixel_clicked = Signal(int, int)
    #: Emitted when the left-drag pan tool button is toggled on or off.
    pan_mode_changed = Signal(bool)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        # Ignored: the picture fills whatever room the pane gives it and never
        # holds the pane at the size of the last frame shown.
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        self.setMinimumSize(80, 80)
        self.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.setMouseTracking(True)
        self._image: QImage | None = None
        self._message = ""
        self._zoom = 1.0
        self._pan = QPointF()
        self._pan_mode = False
        self._pan_origin: QPointF | None = None
        self._pan_button: Qt.MouseButton | None = None
        self._roi_highlight: tuple[float, float, float, float] | None = None
        self._roi_highlight_contour: tuple[tuple[float, float], ...] | None = None
        self._roi_label = ""
        self._all_rois: tuple[tuple[str, float, float, float, float], ...] = ()
        self._all_roi_contours: dict[str, tuple[tuple[float, float], ...]] = {}
        self._rois_pixmap_cache: tuple[tuple[object, ...], QPixmap] | None = None
        self._show_all_rois = False
        self._show_roi_names = False
        self._pixel_size_um: float | None = None

        self.zoom_controls = ZoomControls(self)
        self.zoom_controls.zoom_in_requested.connect(lambda: self.zoom_by(ZOOM_STEP))
        self.zoom_controls.zoom_out_requested.connect(lambda: self.zoom_by(1.0 / ZOOM_STEP))
        self.zoom_controls.reset_requested.connect(self.reset_view)
        self.pan_button = self.zoom_controls.add_glyph_button(
            "pan",
            tr("Pan imaging view"),
            tr(
                "Pan the magnified imaging view by left-dragging "
                "(middle-drag or Ctrl/Shift+drag also pans; Escape exits)"
            ),
        )
        self.pan_button.setCheckable(True)
        self.pan_button.setAccessibleDescription(
            tr("Toggle left-button drag panning on the magnified imaging view")
        )
        self.pan_button.toggled.connect(self.set_pan_mode)
        grid = QGridLayout(self)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.addWidget(
            self.zoom_controls, 0, 0, Qt.AlignmentFlag.AlignBottom | Qt.AlignmentFlag.AlignLeft
        )

    # ── content ──────────────────────────────────────────────────────

    def text(self) -> str:
        """The message shown instead of a picture, or ``""`` while one is shown."""
        return self._message

    def setText(self, text: str) -> None:  # noqa: N802 - mirrors QLabel, which this replaced
        """Show *text* in place of the picture."""
        self._image = None
        self._message = text
        self.zoom_controls.setVisible(False)
        self._sync_pan_cursor()
        self.update()

    def set_image(self, image: QImage) -> None:
        """Show *image*, keeping the zoom and pan the user chose."""
        resized = self._image is None or self._image.size() != image.size()
        self._image = image
        self._message = ""
        self.zoom_controls.setVisible(True)
        if resized:
            self._clamp_pan()
        self._sync_pan_cursor()
        self.update()

    def set_roi_highlight(
        self,
        box: tuple[float, float, float, float] | None,
        label: str = "",
        contour: Sequence[tuple[float, float]] | None = None,
    ) -> None:
        """Outline *box* (or polygon *contour*) in image pixels for ROI linking."""
        poly = tuple((float(x), float(y)) for x, y in contour) if contour else None
        if (
            box == self._roi_highlight
            and label == self._roi_label
            and poly == self._roi_highlight_contour
        ):
            return
        self._roi_highlight = box
        self._roi_highlight_contour = poly
        self._roi_label = label
        self.update()

    def set_all_rois(
        self,
        boxes: Sequence[tuple[str, float, float, float, float]],
        contours: Mapping[str, Sequence[tuple[float, float]]] | None = None,
    ) -> None:
        """Supply scaled ROI boxes and optional polygon contours for the All ROIs overlay."""
        updated = tuple(boxes)
        updated_contours = (
            {rid: tuple((float(x), float(y)) for x, y in pts) for rid, pts in contours.items()}
            if contours
            else {}
        )
        if updated != self._all_rois or updated_contours != self._all_roi_contours:
            self._all_rois = updated
            self._all_roi_contours = updated_contours
            self._rois_pixmap_cache = None
            if self._show_all_rois:
                self.update()

    def set_show_all_rois(self, visible: bool) -> None:
        """Toggle drawing every ROI bounding box over the imaging frame."""
        flag = bool(visible)
        if flag != self._show_all_rois:
            self._show_all_rois = flag
            self.update()

    def set_show_roi_names(self, visible: bool) -> None:
        """Toggle drawing ROI identifier labels over contours and active highlights."""
        flag = bool(visible)
        if flag != self._show_roi_names:
            self._show_roi_names = flag
            self._rois_pixmap_cache = None
            self.update()

    def set_pixel_size_um(self, um_per_px: float | None) -> None:
        """Set physical pixel spacing in micrometres when known, or ``None`` for pixel units."""
        if um_per_px != self._pixel_size_um:
            self._pixel_size_um = um_per_px
            self.update()

    def image_pixel_at(self, widget_pos: QPointF) -> tuple[int, int] | None:
        """Convert *widget_pos* to ``(ix, iy)`` inside the current image, or ``None``."""
        geometry = self._geometry()
        if geometry is None or self._image is None:
            return None
        scale, left, top = geometry
        if scale <= 0.0:
            return None
        ix = int((widget_pos.x() - left) / scale)
        iy = int((widget_pos.y() - top) / scale)
        if 0 <= ix < self._image.width() and 0 <= iy < self._image.height():
            return ix, iy
        return None

    def zoom(self) -> float:
        """Magnification over the fitted picture; 1.0 is fitted."""
        return self._zoom

    def visible_fraction(self) -> tuple[float, float, float, float] | None:
        """The part of the picture on screen as ``(x, y, width, height)`` fractions.

        ``None`` while the whole picture is shown, so an export of it takes all
        of it; zoomed in, an export takes exactly this part.
        """
        geometry = self._geometry()
        if geometry is None or self._image is None or self._zoom == 1.0:
            return None
        scale, left, top = geometry
        width, height = self._image.width(), self._image.height()
        x0 = min(max(-left / scale, 0.0), width)
        y0 = min(max(-top / scale, 0.0), height)
        x1 = min(max((self.width() - left) / scale, 0.0), width)
        y1 = min(max((self.height() - top) / scale, 0.0), height)
        if x1 <= x0 or y1 <= y0:
            return None
        return x0 / width, y0 / height, (x1 - x0) / width, (y1 - y0) / height

    # ── zoom and pan ─────────────────────────────────────────────────

    def zoom_by(self, factor: float, anchor: QPointF | None = None) -> None:
        """Scale around *anchor* (the centre by default), keeping that pixel under it."""
        if factor <= 0.0:
            return
        next_zoom = min(max(self._zoom * factor, 1.0), MAX_ZOOM)
        if next_zoom == self._zoom:
            return
        before = self._geometry()
        if anchor is None:
            anchor = QPointF(self.width() / 2.0, self.height() / 2.0)
        self._zoom = next_zoom
        after = self._geometry()
        if before is not None and after is not None:
            scale, left, top = before
            source_x = (anchor.x() - left) / scale
            source_y = (anchor.y() - top) / scale
            new_scale, new_left, new_top = after
            self._pan += QPointF(
                anchor.x() - new_left - source_x * new_scale,
                anchor.y() - new_top - source_y * new_scale,
            )
        self._clamp_pan()
        self._sync_pan_cursor()
        self.update()

    def pan_by(self, delta: QPointF) -> None:
        """Shift a magnified picture by *delta* widget pixels, clamped to its edges."""
        self._pan += delta
        self._clamp_pan()
        self.update()

    def reset_view(self) -> None:
        """Back to the fitted, centred picture."""
        self._zoom = 1.0
        self._pan = QPointF()
        self._sync_pan_cursor()
        self.update()

    @property
    def pan_mode(self) -> bool:
        """Whether plain left-button dragging pans the magnified imaging frame."""
        return self._pan_mode

    def set_pan_mode(self, enabled: bool) -> None:
        """Enable or disable left-button drag panning on this imaging view."""
        flag = bool(enabled)
        if self.pan_button.isChecked() != flag:
            blocked = self.pan_button.blockSignals(True)
            self.pan_button.setChecked(flag)
            self.pan_button.blockSignals(blocked)
        if flag == self._pan_mode:
            return
        self._pan_mode = flag
        if not flag:
            self._pan_origin = None
            self._pan_button = None
        self._sync_pan_cursor()
        self.pan_mode_changed.emit(flag)

    def _sync_pan_cursor(self) -> None:
        if self._pan_origin is not None and self._pan_button is not None:
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
        elif self._pan_mode and self._image is not None and self._zoom > 1.0:
            self.setCursor(Qt.CursorShape.OpenHandCursor)
        else:
            self.unsetCursor()

    def _geometry(self) -> tuple[float, float, float] | None:
        """``(scale, left, top)`` of the picture in widget pixels, pan included."""
        if self._image is None or self.width() <= 0 or self.height() <= 0:
            return None
        image_width, image_height = self._image.width(), self._image.height()
        if image_width <= 0 or image_height <= 0:
            return None
        scale = min(self.width() / image_width, self.height() / image_height) * self._zoom
        left = (self.width() - image_width * scale) / 2.0 + self._pan.x()
        top = (self.height() - image_height * scale) / 2.0 + self._pan.y()
        return scale, left, top

    def _clamp_pan(self) -> None:
        """Keep a panned picture from uncovering empty space past its edges."""
        if self._image is None or self._image.isNull():
            self._pan = QPointF()
            return
        fitted = min(self.width() / self._image.width(), self.height() / self._image.height())
        scale = fitted * self._zoom
        max_x = max(0.0, (self._image.width() * scale - self.width()) / 2.0)
        max_y = max(0.0, (self._image.height() * scale - self.height()) / 2.0)
        self._pan = QPointF(
            min(max(self._pan.x(), -max_x), max_x), min(max(self._pan.y(), -max_y), max_y)
        )

    # ── Qt events ────────────────────────────────────────────────────

    def _cached_all_rois_pixmap(self, left: float, top: float, scale: float) -> QPixmap | None:
        w, h = self.width(), self.height()
        if not (self._show_all_rois and self._all_rois) or w <= 0 or h <= 0:
            return None
        dpr = max(1.0, self.devicePixelRatioF())
        skip = self._roi_label if self._roi_highlight is not None else ""
        key = (
            w,
            h,
            round(left, 3),
            round(top, 3),
            round(scale, 6),
            round(dpr, 3),
            skip,
            round(self._zoom, 4),
            self._show_roi_names,
        )
        if self._rois_pixmap_cache is not None and self._rois_pixmap_cache[0] == key:
            return self._rois_pixmap_cache[1]
        pixmap = QPixmap(max(1, round(w * dpr)), max(1, round(h * dpr)))
        pixmap.setDevicePixelRatio(dpr)
        pixmap.fill(Qt.GlobalColor.transparent)
        layer_painter = QPainter(pixmap)
        draw_all_rois_layer(
            layer_painter,
            w,
            h,
            left,
            top,
            scale,
            self._all_rois,
            self._all_roi_contours,
            skip,
            self._zoom,
            show_roi_names=self._show_roi_names,
        )
        layer_painter.end()
        self._rois_pixmap_cache = (key, pixmap)
        return pixmap

    def paintEvent(self, event: QPaintEvent) -> None:
        """Draw the picture at its zoom, or the message centred."""
        painter = QPainter(self)
        painter.fillRect(self.rect(), self.palette().window())
        geometry = self._geometry()
        if self._image is not None and geometry is not None:
            scale, left, top = geometry
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, scale < 1.0)
            target = QRectF(left, top, self._image.width() * scale, self._image.height() * scale)
            painter.drawImage(target, self._image)
            draw_imaging_overlays(
                painter,
                self.width(),
                self.height(),
                left,
                top,
                scale,
                self._image.width(),
                self._all_rois,
                self._show_all_rois,
                self._roi_highlight,
                self._roi_label,
                self._zoom,
                self._pixel_size_um,
                all_roi_contours=self._all_roi_contours,
                roi_highlight_contour=self._roi_highlight_contour,
                cached_rois_pixmap=self._cached_all_rois_pixmap(left, top, scale),
                show_roi_names=self._show_roi_names,
            )
        elif self._message:
            painter.setPen(self.palette().windowText().color())
            painter.drawText(
                self.rect(), Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap, self._message
            )
        painter.end()

    def resizeEvent(self, event: QResizeEvent) -> None:
        """Keep the retained pan inside the picture at the new size."""
        super().resizeEvent(event)
        self._clamp_pan()

    def wheelEvent(self, event: QWheelEvent) -> None:
        """Zoom around the cursor with the scroll wheel."""
        steps = event.angleDelta().y() / 120.0
        if steps and self._image is not None:
            self.zoom_by(1.15**steps, event.position())
            event.accept()
            return
        super().wheelEvent(event)

    def _starts_pan(self, event: QMouseEvent) -> bool:
        if self._zoom <= 1.0:
            return False
        if event.button() == Qt.MouseButton.MiddleButton:
            return True
        if event.button() == Qt.MouseButton.LeftButton:
            if self._pan_mode:
                return True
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
        """Start middle, modifier+left, or pan-mode drag, or report an ROI/pixel click."""
        self.setFocus(Qt.FocusReason.MouseFocusReason)
        if self._starts_pan(event):
            self._pan_origin = event.position()
            self._pan_button = event.button()
            self._sync_pan_cursor()
            event.accept()
            return
        if event.button() == Qt.MouseButton.LeftButton:
            if self._pan_mode:
                event.accept()
                return
            px = self.image_pixel_at(event.position())
            if px is not None:
                self.pixel_clicked.emit(px[0], px[1])
                event.accept()
                return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        """Pan while the active pan button is held, or emit live image pixel coordinates."""
        if (
            self._pan_origin is None
            or self._pan_button is None
            or not bool(event.buttons() & self._pan_button)
        ):
            self.pixel_hovered.emit(self.image_pixel_at(event.position()))
            super().mouseMoveEvent(event)
            return
        position = event.position()
        self.pan_by(position - self._pan_origin)
        self._pan_origin = position
        event.accept()

    def leaveEvent(self, event: QEvent) -> None:
        """Clear pixel readout when pointer leaves the frame view."""
        self.pixel_hovered.emit(None)
        super().leaveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        """Finish an active pan gesture."""
        if self._pan_origin is not None and event.button() == self._pan_button:
            self._pan_origin = None
            self._pan_button = None
            self._sync_pan_cursor()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:
        """Fit the picture again on double click."""
        if event.button() == Qt.MouseButton.LeftButton:
            self.reset_view()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)
