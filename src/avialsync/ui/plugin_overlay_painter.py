"""Paint registered arena ROIs and dynamic plugin frame overlays over video (D-263).

All categorical colours come from the CVD-validated Okabe-Ito palette
(:mod:`avialsync.ui.cvd`) and are paired with distinct dash styles, fill
hatching, and vertex/centroid glyphs so colour never carries meaning alone
(Rule 17, D-094).
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Any

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QBrush, QColor, QPainter, QPen, QPolygonF

from avialsync.ui.cvd import palette_for_surface
from avialsync.ui.label_layout import LabelLayout

__all__ = [
    "draw_camera_rois",
    "draw_plugin_frame_overlays",
]

_CVD_PALETTE: tuple[tuple[int, int, int], ...] = palette_for_surface(True)

_ROLE_STYLE: dict[str, tuple[int, Qt.PenStyle, str]] = {
    "arena": (0, Qt.PenStyle.SolidLine, "square"),
    "zone": (1, Qt.PenStyle.DashLine, "diamond"),
    "operant": (2, Qt.PenStyle.DashDotLine, "triangle"),
    "exclusion": (3, Qt.PenStyle.DotLine, "cross"),
}


def _palette_qcolor(index: int, alpha: int = 235) -> QColor:
    r, g, b = _CVD_PALETTE[int(index) % len(_CVD_PALETTE)]
    return QColor(r, g, b, alpha)


def _pen_style(style_name: str) -> Qt.PenStyle:
    lowered = style_name.lower()
    if lowered == "dashed":
        return Qt.PenStyle.DashLine
    if lowered in ("dotted", "dot"):
        return Qt.PenStyle.DotLine
    if lowered in ("dashdot", "dash_dot"):
        return Qt.PenStyle.DashDotLine
    return Qt.PenStyle.SolidLine


def _draw_glyph(painter: QPainter, pt: QPointF, glyph: str, radius: float = 4.0) -> None:
    """Draw a distinct geometric glyph so categorical items differ by shape."""
    x, y = pt.x(), pt.y()
    kind = glyph.lower()
    if kind == "square":
        painter.drawRect(QRectF(x - radius, y - radius, radius * 2.0, radius * 2.0))
    elif kind == "diamond":
        poly = QPolygonF(
            [
                QPointF(x, y - radius * 1.25),
                QPointF(x + radius * 1.25, y),
                QPointF(x, y + radius * 1.25),
                QPointF(x - radius * 1.25, y),
            ]
        )
        painter.drawPolygon(poly)
    elif kind == "triangle":
        poly = QPolygonF(
            [
                QPointF(x, y - radius * 1.3),
                QPointF(x + radius * 1.2, y + radius),
                QPointF(x - radius * 1.2, y + radius),
            ]
        )
        painter.drawPolygon(poly)
    elif kind == "cross":
        painter.drawLine(QPointF(x - radius, y - radius), QPointF(x + radius, y + radius))
        painter.drawLine(QPointF(x - radius, y + radius), QPointF(x + radius, y - radius))
    else:
        painter.drawEllipse(pt, radius, radius)


def _apply_exclusion_brush(painter: QPainter, color: QColor, role: str) -> None:
    if role == "exclusion":
        hatch = QColor(color)
        hatch.setAlpha(130)
        painter.setBrush(QBrush(hatch, Qt.BrushStyle.DiagCrossPattern))
    else:
        fill = QColor(color)
        fill.setAlpha(28)
        painter.setBrush(QBrush(fill))


def draw_camera_rois(
    painter: QPainter,
    rois: Sequence[Any],
    draft_points: Sequence[tuple[float, float]],
    draft_role: str,
    scale: float,
    offset_x: float,
    offset_y: float,
    bounds: QRectF | None = None,
    avoid: tuple[QRectF, ...] = (),
) -> None:
    """Paint saved per-camera ROIs and any active click-placement draft."""
    if not rois and not draft_points:
        return
    labels = LabelLayout(painter, bounds or QRectF(painter.viewport()), avoid)
    painter.save()
    try:
        for roi in rois:
            _draw_one_roi(painter, labels, roi, scale, offset_x, offset_y)
        if draft_points:
            _draw_roi_draft(painter, draft_points, draft_role, scale, offset_x, offset_y)
    finally:
        painter.restore()
    labels.draw()


def _draw_one_roi(
    painter: QPainter,
    labels: LabelLayout,
    roi: Any,
    scale: float,
    offset_x: float,
    offset_y: float,
) -> None:
    role = str(getattr(roi, "role", "arena") or "arena")
    pal_idx, pen_style, glyph = _ROLE_STYLE.get(role, _ROLE_STYLE["arena"])
    color = _palette_qcolor(pal_idx)
    pen = QPen(color, 1.8, pen_style)
    painter.setPen(pen)
    _apply_exclusion_brush(painter, color, role)
    label_text = str(getattr(roi, "label", "") or getattr(roi, "roi_id", ""))
    anchor: QPointF | None = None

    if hasattr(roi, "well_circles") and callable(roi.well_circles):
        anchor = _draw_well_grid_roi(painter, labels, roi, glyph, scale, offset_x, offset_y)
    elif hasattr(roi, "width") and hasattr(roi, "height"):
        rx = offset_x + float(roi.x) * scale
        ry = offset_y + float(roi.y) * scale
        rw = float(roi.width) * scale
        rh = float(roi.height) * scale
        rect = QRectF(rx, ry, rw, rh).normalized()
        painter.drawRect(rect)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        for corner in (rect.topLeft(), rect.topRight(), rect.bottomRight(), rect.bottomLeft()):
            _draw_glyph(painter, corner, glyph, 3.5)
            labels.mark(corner)
        anchor = rect.topRight()
    elif hasattr(roi, "cx") and hasattr(roi, "radius"):
        cx = offset_x + float(roi.cx) * scale
        cy = offset_y + float(roi.cy) * scale
        rad = max(1.5, float(roi.radius) * scale)
        center = QPointF(cx, cy)
        painter.drawEllipse(center, rad, rad)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        _draw_glyph(painter, center, glyph, 3.5)
        anchor = QPointF(cx + rad, cy)
        labels.mark(anchor)
    elif hasattr(roi, "vertices"):
        pts = [
            QPointF(offset_x + float(vx) * scale, offset_y + float(vy) * scale)
            for vx, vy in roi.vertices
        ]
        if len(pts) >= 2:
            painter.drawPolygon(QPolygonF(pts))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            for pt in pts:
                _draw_glyph(painter, pt, glyph, 3.5)
                labels.mark(pt)
            anchor = max(pts, key=lambda p: p.x())

    if anchor is not None and label_text:
        tag = f"{label_text} [{role}]" if role != "arena" else label_text
        labels.label(anchor, tag, color, dashed=(role != "arena"))


def _draw_well_grid_roi(
    painter: QPainter,
    labels: LabelLayout,
    roi: Any,
    glyph: str,
    scale: float,
    offset_x: float,
    offset_y: float,
) -> QPointF | None:
    corners = [
        QPointF(offset_x + float(px) * scale, offset_y + float(py) * scale)
        for px, py in getattr(roi, "corners", ())
    ]
    anchor: QPointF | None = None
    if len(corners) >= 3:
        painter.drawPolygon(QPolygonF(corners))
        anchor = corners[0]
        for pt in corners:
            painter.setBrush(Qt.BrushStyle.NoBrush)
            _draw_glyph(painter, pt, glyph, 3.5)
            labels.mark(pt)
    for well in roi.well_circles():
        wcx = offset_x + float(well.cx) * scale
        wcy = offset_y + float(well.cy) * scale
        wr = max(1.5, float(well.radius) * scale)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawEllipse(QPointF(wcx, wcy), wr, wr)
    return anchor


def _draw_roi_draft(
    painter: QPainter,
    draft_points: Sequence[tuple[float, float]],
    draft_role: str,
    scale: float,
    offset_x: float,
    offset_y: float,
) -> None:
    pal_idx, _style, glyph = _ROLE_STYLE.get(draft_role, _ROLE_STYLE["arena"])
    color = _palette_qcolor(pal_idx)
    painter.setPen(QPen(color, 2.0, Qt.PenStyle.DashLine))
    painter.setBrush(Qt.BrushStyle.NoBrush)
    pts = [
        QPointF(offset_x + float(px) * scale, offset_y + float(py) * scale)
        for px, py in draft_points
    ]
    for idx, pt in enumerate(pts):
        _draw_glyph(painter, pt, glyph, 4.5)
        if idx > 0:
            painter.drawLine(pts[idx - 1], pt)


def draw_plugin_frame_overlays(
    painter: QPainter,
    frame_overlays: Sequence[Any],
    scale: float,
    offset_x: float,
    offset_y: float,
    bounds: QRectF | None = None,
    avoid: tuple[QRectF, ...] = (),
) -> None:
    """Paint visible :class:`PluginFrameOverlay` geometry at the displayed frame."""
    if not frame_overlays:
        return
    labels = LabelLayout(painter, bounds or QRectF(painter.viewport()), avoid)
    painter.save()
    try:
        for overlay in frame_overlays:
            for poly in getattr(overlay, "polylines", ()):
                _draw_plugin_polyline(painter, labels, poly, scale, offset_x, offset_y)
            for ellipse in getattr(overlay, "ellipses", ()):
                _draw_plugin_ellipse(painter, labels, ellipse, scale, offset_x, offset_y)
            for vec in getattr(overlay, "vectors", ()):
                _draw_plugin_vector(painter, labels, vec, scale, offset_x, offset_y)
    finally:
        painter.restore()
    labels.draw()


def _draw_plugin_ellipse(
    painter: QPainter,
    labels: LabelLayout,
    ellipse: Any,
    scale: float,
    offset_x: float,
    offset_y: float,
) -> None:
    color = _palette_qcolor(int(getattr(ellipse, "palette_index", 0)))
    style = _pen_style(str(getattr(ellipse, "style", "solid")))
    cx = offset_x + float(ellipse.cx) * scale
    cy = offset_y + float(ellipse.cy) * scale
    rx = max(1.5, float(ellipse.major) * scale * 0.5)
    ry = max(1.5, float(ellipse.minor) * scale * 0.5)
    angle_deg = math.degrees(float(getattr(ellipse, "angle_rad", 0.0)))

    painter.save()
    painter.translate(cx, cy)
    painter.rotate(angle_deg)
    painter.setPen(QPen(color, 1.8, style))
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.drawEllipse(QPointF(0.0, 0.0), rx, ry)
    painter.restore()

    center = QPointF(cx, cy)
    painter.setPen(QPen(color, 1.8, Qt.PenStyle.SolidLine))
    _draw_glyph(painter, center, str(getattr(ellipse, "glyph", "circle")), 3.5)
    labels.mark(center)
    lbl = str(getattr(ellipse, "label", "") or "")
    if lbl:
        labels.label(
            QPointF(cx + rx, cy),
            lbl,
            color,
            dashed=(style != Qt.PenStyle.SolidLine),
        )


def _draw_plugin_polyline(
    painter: QPainter,
    labels: LabelLayout,
    poly: Any,
    scale: float,
    offset_x: float,
    offset_y: float,
) -> None:
    raw_pts = getattr(poly, "points", ())
    if len(raw_pts) < 2:
        return
    color = _palette_qcolor(int(getattr(poly, "palette_index", 0)))
    style = _pen_style(str(getattr(poly, "style", "solid")))
    pts = [
        QPointF(offset_x + float(px) * scale, offset_y + float(py) * scale) for px, py in raw_pts
    ]
    painter.setPen(QPen(color, 1.8, style))
    painter.setBrush(Qt.BrushStyle.NoBrush)
    if bool(getattr(poly, "closed", False)):
        painter.drawPolygon(QPolygonF(pts))
    else:
        painter.drawPolyline(QPolygonF(pts))
    for idx in range(len(pts) - 1):
        labels.line(pts[idx], pts[idx + 1])
    lbl = str(getattr(poly, "label", "") or "")
    if lbl:
        labels.label(pts[-1], lbl, color, dashed=(style != Qt.PenStyle.SolidLine))


def _draw_plugin_vector(
    painter: QPainter,
    labels: LabelLayout,
    vec: Any,
    scale: float,
    offset_x: float,
    offset_y: float,
) -> None:
    color = _palette_qcolor(int(getattr(vec, "palette_index", 0)))
    p0 = QPointF(offset_x + float(vec.x0) * scale, offset_y + float(vec.y0) * scale)
    p1 = QPointF(offset_x + float(vec.x1) * scale, offset_y + float(vec.y1) * scale)
    painter.setPen(QPen(color, 2.0, Qt.PenStyle.SolidLine))
    painter.drawLine(p0, p1)
    dx = p1.x() - p0.x()
    dy = p1.y() - p0.y()
    length = math.hypot(dx, dy)
    if length > 2.0:
        angle = math.atan2(dy, dx)
        head = min(8.0, max(4.5, length * 0.32))
        wing1 = QPointF(
            p1.x() - head * math.cos(angle - 0.48),
            p1.y() - head * math.sin(angle - 0.48),
        )
        wing2 = QPointF(
            p1.x() - head * math.cos(angle + 0.48),
            p1.y() - head * math.sin(angle + 0.48),
        )
        painter.setBrush(QBrush(color))
        painter.drawPolygon(QPolygonF([p1, wing1, wing2]))
        painter.setBrush(Qt.BrushStyle.NoBrush)
    labels.line(p0, p1)
    lbl = str(getattr(vec, "label", "") or "")
    if lbl:
        labels.label(p1, lbl, color, dashed=False)
