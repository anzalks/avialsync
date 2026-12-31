"""Temporal projections (Mean/Max/Std), ROI overlays, and window readouts for 2P imaging."""

from __future__ import annotations

import dataclasses
import math
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import numpy as np
from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPen, QPolygonF

from avialsync.core.imaging_display import (
    ImagingView,
    auto_window,
    average_range,
    compose,
)
from avialsync.core.source import ImagingSource
from avialsync.engine.imaging_reader import ImagingReadWorker
from avialsync.ui.i18n import tr
from avialsync.ui.label_stamps import draw_haloed_label

__all__ = [
    "PROJECTION_MAX",
    "PROJECTION_MEAN",
    "PROJECTION_MODES",
    "PROJECTION_STD",
    "ProjectingImagingReadWorker",
    "compute_scale_bar",
    "draw_all_rois_layer",
    "draw_imaging_overlays",
    "format_effective_windows",
]

PROJECTION_MEAN = "mean"
PROJECTION_MAX = "max"
PROJECTION_STD = "std"
PROJECTION_MODES = (PROJECTION_MEAN, PROJECTION_MAX, PROJECTION_STD)

#: Default frame span used for Max / Std projections when moving average is Off.
_DEFAULT_PROJECTION_SPAN = 15


class ProjectingImagingReadWorker(ImagingReadWorker):
    """Extend :class:`ImagingReadWorker` with Max/Std projections and float range probing."""

    #: ``(path, finite_min, finite_max)`` measured from finite plane samples.
    range_measured = Signal(str, float, float)

    def __init__(
        self,
        path: Path,
        loader_cls: type[ImagingSource],
        config: dict[str, Any],
        frame_count: int,
    ) -> None:
        super().__init__(path, loader_cls, config, frame_count)
        self._projection = PROJECTION_MEAN
        self._proj_windows: dict[tuple[str, int], tuple[float, float]] = {}
        self._measured_bounds: tuple[float, float] | None = None

    def request_projected(
        self, index: int, view: ImagingView, projection: str, revision: int = 0
    ) -> None:
        """Queue a frame render using *projection* (``'mean'``, ``'max'``, or ``'std'``)."""
        mode = projection if projection in PROJECTION_MODES else PROJECTION_MEAN
        with self._lock:
            if mode != self._projection:
                self._projection = mode
            self._pending = (index, view, int(revision))

    def _projection_frames(self, index: int, average: int, mode: str) -> range:
        if mode == PROJECTION_MEAN:
            return average_range(index, self._frame_count, average)
        span = average if average > 1 else _DEFAULT_PROJECTION_SPAN
        if self._frame_count <= 1:
            return range(0, max(1, self._frame_count))
        return average_range(index, self._frame_count, min(span, 31))

    def _render_with_planes(
        self, index: int, view: ImagingView
    ) -> tuple[np.ndarray | None, tuple[np.ndarray, ...]]:
        with self._lock:
            mode = self._projection
        frames = self._projection_frames(index, view.average, mode)
        planes = []
        bounds_changed = False
        lo_all, hi_all = (
            self._measured_bounds if self._measured_bounds is not None else (math.inf, -math.inf)
        )

        for channel, shown in enumerate(view.channels):
            if not shown.visible:
                continue
            plane = self._project_channel(frames, channel, mode)
            finite = plane[np.isfinite(plane)]
            if finite.size > 0:
                p_min, p_max = float(finite.min()), float(finite.max())
                if p_min < lo_all or p_max > hi_all:
                    lo_all = min(lo_all, p_min)
                    hi_all = max(hi_all, p_max)
                    bounds_changed = True
            if mode == PROJECTION_MEAN:
                if not shown.measured:
                    low, high = auto_window(plane)
                    shown = dataclasses.replace(shown, auto_low=low, auto_high=high)
                    self.window_measured.emit(str(self._path), channel, low, high)
            else:
                wkey = (mode, channel)
                low, high = self._proj_windows.get(wkey) or auto_window(plane)
                self._proj_windows[wkey] = (low, high)
                shown = dataclasses.replace(shown, auto_low=low, auto_high=high)
            planes.append((plane, shown))

        if bounds_changed and math.isfinite(lo_all) and math.isfinite(hi_all):
            if hi_all <= lo_all:
                hi_all = lo_all + 1.0
            self._measured_bounds = (lo_all, hi_all)
            self.range_measured.emit(str(self._path), lo_all, hi_all)

        if not planes:
            return None, ()
        return compose(planes, show_clipping=view.show_clipping), tuple(p for p, _ in planes)

    def _project_channel(self, frames: range, channel: int, mode: str) -> np.ndarray:
        if mode == PROJECTION_MEAN or len(frames) <= 1:
            return self._mean(frames, channel)
        if mode == PROJECTION_MAX:
            acc: np.ndarray | None = None
            any_finite: np.ndarray | None = None
            for frame in frames:
                plane = self._plane(frame, channel).astype(np.float32, copy=False)
                valid = np.isfinite(plane)
                if acc is None:
                    acc = np.where(valid, plane, -np.inf).astype(np.float32)
                    any_finite = valid.copy()
                else:
                    assert any_finite is not None
                    acc = np.where(valid, np.maximum(acc, plane), acc)
                    any_finite |= valid
            assert acc is not None and any_finite is not None
            acc[~any_finite] = np.nan
            return acc

        count: np.ndarray | None = None
        mean_acc: np.ndarray | None = None
        m2_acc: np.ndarray | None = None
        for frame in frames:
            plane = self._plane(frame, channel).astype(np.float32, copy=False)
            valid = np.isfinite(plane)
            if count is None:
                count = valid.astype(np.float32)
                mean_acc = np.where(valid, plane, 0.0).astype(np.float32)
                m2_acc = np.zeros_like(mean_acc)
            else:
                assert mean_acc is not None and m2_acc is not None
                next_count = count + valid.astype(np.float32)
                safe_div = np.where(next_count > 0.0, next_count, 1.0)
                delta = np.where(valid, plane - mean_acc, 0.0)
                mean_acc = mean_acc + np.where(valid, delta / safe_div, 0.0)
                delta2 = np.where(valid, plane - mean_acc, 0.0)
                m2_acc = m2_acc + np.where(valid, delta * delta2, 0.0)
                count = next_count
        assert count is not None and m2_acc is not None
        out = np.full(count.shape, np.nan, dtype=np.float32)
        mask = count > 0.0
        out[mask] = np.sqrt(np.maximum(0.0, m2_acc[mask] / count[mask]))
        return out


def format_effective_windows(view: ImagingView, names: Sequence[str] = ()) -> str:
    """Format the live numeric ``[low .. high]`` display window for visible channels."""
    parts: list[str] = []
    visible = [(idx, ch) for idx, ch in enumerate(view.channels) if ch.visible]
    if not visible:
        return ""
    multi = len(visible) > 1
    for idx, ch in visible:
        low, high = ch.window()
        span_str = f"[{low:.4g} .. {high:.4g}]"
        if multi:
            name = names[idx] if idx < len(names) and names[idx] else f"Ch {idx + 1}"
            parts.append(f"{name} {span_str}")
        else:
            parts.append(tr("Window {span}").format(span=span_str))
    return " · ".join(parts)


def compute_scale_bar(
    image_width: int,
    scale: float,
    um_per_px: float | None = None,
) -> tuple[float, str] | None:
    """Return ``(bar_screen_px, label)`` for a 1-2-5 rounded scale bar on an imaging frame."""
    if image_width <= 0 or scale <= 0.0:
        return None
    unit_per_px = um_per_px if (um_per_px is not None and um_per_px > 0.0) else 1.0
    unit_name = "µm" if (um_per_px is not None and um_per_px > 0.0) else "px"
    target_screen_px = min(96.0, max(36.0, image_width * scale * 0.22))
    raw_units = (target_screen_px / scale) * unit_per_px
    if raw_units <= 0.0 or not math.isfinite(raw_units):
        return None
    exponent = math.floor(math.log10(raw_units))
    base = 10.0**exponent
    best_units = base
    for mult in (1.0, 2.0, 5.0, 10.0):
        cand = mult * base
        cand_px = (cand / unit_per_px) * scale
        if cand_px <= max(120.0, image_width * scale * 0.45):
            best_units = cand
    bar_px = (best_units / unit_per_px) * scale
    if bar_px < 12.0:
        return None
    val_txt = f"{best_units:g} {unit_name}"
    return bar_px, val_txt


def draw_all_rois_layer(
    painter: QPainter,
    widget_width: int,
    widget_height: int,
    left: float,
    top: float,
    scale: float,
    all_rois: Sequence[tuple[str, float, float, float, float]],
    all_roi_contours: Mapping[str, Sequence[tuple[float, float]]] | None,
    skip_label: str,
    zoom: float,
    *,
    show_roi_names: bool = False,
) -> None:
    """Rasterize every non-highlighted ROI contour or bounding box onto *painter*."""
    del zoom
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    under_pen = QPen(QColor(0, 0, 0, 140), 2.5)
    roi_pen = QPen(QColor(255, 205, 70, 175), 1.2)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    for label, rx, ry, rw, rh in all_rois:
        if skip_label and label == skip_label:
            continue
        sx0 = left + rx * scale
        sy0 = top + ry * scale
        sw = max(3.0, rw * scale)
        sh = max(3.0, rh * scale)
        if (
            sx0 + sw < -4.0
            or sx0 > widget_width + 4.0
            or sy0 + sh < -4.0
            or sy0 > widget_height + 4.0
        ):
            continue
        pts = all_roi_contours.get(label) if all_roi_contours else None
        if pts and len(pts) >= 3:
            poly = QPolygonF([QPointF(left + px * scale, top + py * scale) for px, py in pts])
            painter.setPen(under_pen)
            painter.drawPolygon(poly)
            painter.setPen(roi_pen)
            painter.drawPolygon(poly)
        else:
            rect = QRectF(sx0, sy0, sw, sh)
            painter.setPen(under_pen)
            painter.drawRect(rect)
            painter.setPen(roi_pen)
            painter.drawRect(rect)
        if show_roi_names and label:
            draw_haloed_label(
                painter,
                painter.font(),
                QColor(255, 215, 90),
                label,
                sx0 + 1.0,
                sy0 - 2.0,
                outline_width=2.5,
                outline_alpha=180,
            )


def draw_imaging_overlays(
    painter: QPainter,
    widget_width: int,
    widget_height: int,
    left: float,
    top: float,
    scale: float,
    image_width: int,
    all_rois: Sequence[tuple[str, float, float, float, float]],
    show_all_rois: bool,
    roi_highlight: tuple[float, float, float, float] | None,
    roi_label: str,
    zoom: float,
    um_per_px: float | None,
    *,
    all_roi_contours: Mapping[str, Sequence[tuple[float, float]]] | None = None,
    roi_highlight_contour: Sequence[tuple[float, float]] | None = None,
    cached_rois_pixmap: object | None = None,
    show_roi_names: bool = False,
) -> None:
    """Paint All-ROIs contours, active ROI highlight, and spatial scale/zoom readout."""
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    if show_all_rois and all_rois:
        if cached_rois_pixmap is not None:
            painter.drawPixmap(0, 0, cached_rois_pixmap)  # type: ignore[call-overload]
        else:
            skip = roi_label if roi_highlight is not None else ""
            draw_all_rois_layer(
                painter,
                widget_width,
                widget_height,
                left,
                top,
                scale,
                all_rois,
                all_roi_contours,
                skip,
                zoom,
                show_roi_names=show_roi_names,
            )

    if roi_highlight is not None:
        rx, ry, rw, rh = roi_highlight
        box_rect = QRectF(
            left + rx * scale,
            top + ry * scale,
            max(4.0, rw * scale),
            max(4.0, rh * scale),
        )
        painter.setBrush(Qt.BrushStyle.NoBrush)
        if roi_highlight_contour and len(roi_highlight_contour) >= 3:
            hl_poly = QPolygonF(
                [QPointF(left + px * scale, top + py * scale) for px, py in roi_highlight_contour]
            )
            painter.setPen(QPen(QColor(0, 0, 0, 200), 4.0))
            painter.drawPolygon(hl_poly)
            painter.setPen(QPen(QColor(0, 255, 255, 240), 2.0))
            painter.drawPolygon(hl_poly)
        else:
            painter.setPen(QPen(QColor(0, 0, 0, 200), 4.0))
            painter.drawRect(box_rect)
            painter.setPen(QPen(QColor(0, 255, 255, 240), 2.0))
            painter.drawRect(box_rect)
        if show_roi_names and roi_label:
            hl_top = box_rect.adjusted(0, -4, 80, 0).topLeft()
            draw_haloed_label(
                painter,
                painter.font(),
                QColor(0, 255, 255),
                roi_label,
                hl_top.x(),
                hl_top.y(),
                outline_width=2.5,
                outline_alpha=200,
            )

    _draw_scale_bar_overlay(
        painter, widget_width, widget_height, image_width, scale, zoom, um_per_px
    )


def _draw_scale_bar_overlay(
    painter: QPainter,
    widget_width: int,
    widget_height: int,
    image_width: int,
    scale: float,
    zoom: float,
    um_per_px: float | None,
) -> None:
    scale_bar = compute_scale_bar(image_width, scale, um_per_px)
    if scale_bar is None or widget_width < 110 or widget_height < 60:
        return
    bar_px, bar_label = scale_bar
    caption = f"{zoom:.2f}× · {bar_label}" if zoom > 1.005 else bar_label
    metrics = painter.fontMetrics()
    text_w = metrics.horizontalAdvance(caption)
    box_w = max(bar_px, float(text_w)) + 12.0
    box_h = metrics.height() + 12.0
    bx = float(widget_width) - box_w - 6.0
    by = float(widget_height) - box_h - 6.0
    bg_rect = QRectF(bx, by, box_w, box_h)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(0, 0, 0, 150))
    painter.drawRoundedRect(bg_rect, 3.0, 3.0)
    painter.setPen(QColor(255, 255, 255, 235))
    painter.drawText(
        QRectF(bx + 6.0, by + 2.0, box_w - 12.0, metrics.height()),
        int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter),
        caption,
    )
    line_y = by + box_h - 5.0
    line_x1 = bx + box_w - 6.0
    painter.setPen(QPen(QColor(255, 255, 255, 240), 2.0))
    painter.drawLine(QPointF(line_x1 - bar_px, line_y), QPointF(line_x1, line_y))
