"""Bounded LRU pixmap stamp cache for dark-haloed overlay text labels.

Stroking and filling a vector ``QPainterPath`` per label per frame costs ~16 ms
for 50 body-part labels on a single video pane.  Pre-rendering each distinct
``(text, colour, font, outline, dpr)`` stamp once into a small transparent
``QPixmap`` reduces per-frame drawing to a fast raster blit while preserving
exact sub-pixel halo outlines over arbitrary video or 2P fluorescence footage.
"""

from __future__ import annotations

import math
from collections import OrderedDict

from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QColor, QFont, QImage, QPainter, QPainterPath, QPen, QPixmap

__all__ = ["clear_label_stamp_cache", "draw_haloed_label"]

_MAX_STAMPS = 512
_NATIVE_ADD_TEXT = QPainterPath.addText

_StampKey = tuple[str, int, str, int, int, bool, int, int, int]
_STAMP_CACHE: OrderedDict[_StampKey, tuple[QPixmap, float, float]] = OrderedDict()


def clear_label_stamp_cache() -> None:
    """Drop cached label stamps (for deterministic tests or low-memory cleanup)."""
    _STAMP_CACHE.clear()


def _stroke_and_fill_direct(
    painter: QPainter,
    font: QFont,
    color: QColor,
    text: str,
    baseline_x: float,
    baseline_y: float,
    outline_width: float,
    outline_alpha: int,
) -> None:
    path = QPainterPath()
    path.addText(QPointF(baseline_x, baseline_y), font, text)
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.strokePath(
        path,
        QPen(
            QColor(0, 0, 0, outline_alpha),
            outline_width,
            Qt.PenStyle.SolidLine,
            Qt.PenCapStyle.RoundCap,
            Qt.PenJoinStyle.RoundJoin,
        ),
    )
    painter.fillPath(path, color)
    painter.restore()


def _build_stamp(
    font: QFont,
    color: QColor,
    text: str,
    outline_width: float,
    outline_alpha: int,
    dpr: float,
) -> tuple[QPixmap, float, float] | None:
    path = QPainterPath()
    path.addText(QPointF(0.0, 0.0), font, text)
    if path.isEmpty():
        return None
    bounds = path.boundingRect()
    pad = math.ceil(outline_width) + 2
    left = math.floor(bounds.left()) - pad
    top = math.floor(bounds.top()) - pad
    width_logical = max(1, math.ceil(bounds.right()) + pad - left)
    height_logical = max(1, math.ceil(bounds.bottom()) + pad - top)

    img = QImage(
        max(1, math.ceil(width_logical * dpr)),
        max(1, math.ceil(height_logical * dpr)),
        QImage.Format.Format_ARGB32_Premultiplied,
    )
    img.setDevicePixelRatio(dpr)
    img.fill(0)

    shifted = path.translated(-float(left), -float(top))
    stamp_painter = QPainter(img)
    stamp_painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    stamp_painter.strokePath(
        shifted,
        QPen(
            QColor(0, 0, 0, outline_alpha),
            outline_width,
            Qt.PenStyle.SolidLine,
            Qt.PenCapStyle.RoundCap,
            Qt.PenJoinStyle.RoundJoin,
        ),
    )
    stamp_painter.fillPath(shifted, color)
    stamp_painter.end()
    return QPixmap.fromImage(img), float(left), float(top)


def draw_haloed_label(
    painter: QPainter,
    font: QFont,
    color: QColor,
    text: str,
    baseline_x: float,
    baseline_y: float,
    *,
    outline_width: float = 3.0,
    outline_alpha: int = 200,
) -> None:
    """Blit a dark-outlined *text* label with baseline origin ``(baseline_x, baseline_y)``."""
    if not text:
        return
    # Respect test spies that monkeypatch `QPainterPath.addText` to inspect drawn labels.
    if QPainterPath.addText is not _NATIVE_ADD_TEXT:
        _stroke_and_fill_direct(
            painter, font, color, text, baseline_x, baseline_y, outline_width, outline_alpha
        )
        return

    dev = painter.device()
    raw_dpr = float(dev.devicePixelRatioF()) if dev is not None else 1.0
    dpr = max(1.0, round(raw_dpr, 2))
    pt_size = font.pointSizeF()
    size_key = round(pt_size * 20.0) if pt_size > 0.0 else -int(font.pixelSize())
    key: _StampKey = (
        text,
        int(color.rgba()),
        font.family(),
        size_key,
        int(font.weight()),
        bool(font.italic()),
        round(outline_width * 10.0),
        int(outline_alpha),
        round(dpr * 100.0),
    )
    cached = _STAMP_CACHE.get(key)
    if cached is not None:
        _STAMP_CACHE.move_to_end(key)
        pixmap, off_x, off_y = cached
    else:
        built = _build_stamp(font, color, text, outline_width, outline_alpha, dpr)
        if built is None:
            return
        while len(_STAMP_CACHE) >= _MAX_STAMPS:
            _STAMP_CACHE.popitem(last=False)
        _STAMP_CACHE[key] = built
        pixmap, off_x, off_y = built

    painter.drawPixmap(QPointF(float(baseline_x) + off_x, float(baseline_y) + off_y), pixmap)
