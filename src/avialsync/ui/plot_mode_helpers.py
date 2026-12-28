"""Mode hit-testing, Y-range dialog, and heatmap scale badge helpers for PlotPane."""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

import pyqtgraph as pg
from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QImage, QPainter, QPalette
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFormLayout,
    QGraphicsItem,
    QWidget,
)

from avialsync.ui.i18n import tr

if TYPE_CHECKING:
    import numpy as np

    from avialsync.ui.plot_modes import PlotModeCanvas
    from avialsync.ui.plot_row import ChannelPlot

__all__ = [
    "HeatmapScaleBadge",
    "prompt_manual_y_range",
    "resolve_mode_hover_channel",
]


class HeatmapScaleBadge(pg.GraphicsObject):
    """Compact top-right Viridis scale legend indicating per-row normalization."""

    def __init__(self, lut: np.ndarray, label: str, palette: QPalette) -> None:
        super().__init__()
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIgnoresTransformations, True)
        self.setZValue(11)
        self._label = label
        self._font: QFont = QApplication.font()
        metrics = QFontMetricsF(self._font)
        text_w = metrics.horizontalAdvance(label)
        bar_w = 52.0
        w = bar_w + text_w + 18.0
        h = max(16.0, metrics.height() + 4.0)
        self._rect = QRectF(-w, 4.0, w - 4.0, h)
        self._bar_w = bar_w

        bg = QColor(palette.color(QPalette.ColorRole.Base))
        bg.setAlpha(210)
        border = QColor(palette.color(QPalette.ColorRole.Mid))
        border.setAlpha(180)
        self._bg = pg.mkBrush(bg)
        self._border = pg.mkPen(border, width=1)
        self._fg = pg.mkPen(palette.color(QPalette.ColorRole.Text))
        self._gradient = _build_lut_strip(lut)

    def boundingRect(self) -> QRectF:  # noqa: N802
        return self._rect.adjusted(-2.0, -2.0, 2.0, 2.0)

    def paint(self, painter: QPainter, option: Any, widget: Any = None) -> None:
        del option, widget
        painter.setBrush(self._bg)
        painter.setPen(self._border)
        painter.drawRoundedRect(self._rect, 3.0, 3.0)
        bar_rect = QRectF(
            self._rect.left() + 5.0,
            self._rect.center().y() - 3.5,
            self._bar_w,
            7.0,
        )
        painter.drawImage(bar_rect, self._gradient)
        painter.setPen(self._border)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRect(bar_rect)
        text_rect = QRectF(
            bar_rect.right() + 5.0,
            self._rect.top(),
            self._rect.right() - bar_rect.right() - 8.0,
            self._rect.height(),
        )
        painter.setFont(self._font)
        painter.setPen(self._fg)
        painter.drawText(
            text_rect,
            int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft),
            self._label,
        )


def _build_lut_strip(lut: np.ndarray) -> QImage:
    width = 64
    img = QImage(width, 1, QImage.Format.Format_RGBA8888)
    n_entries = len(lut)
    for x in range(width):
        idx = min(n_entries - 1, max(1, round(1 + (x / max(1, width - 1)) * (n_entries - 2))))
        rgba = lut[idx]
        color = QColor(int(rgba[0]), int(rgba[1]), int(rgba[2]), int(rgba[3]))
        img.setPixelColor(x, 0, color)
    return img


def resolve_mode_hover_channel(
    mode_view: PlotModeCanvas,
    visible_channels: Sequence[ChannelPlot],
    hit_plot: pg.PlotItem,
    y_view: float,
    t_master: float,
) -> ChannelPlot | None:
    """Resolve the specific ``ChannelPlot`` under *(hit_plot, y_view, t_master)*."""
    band_info = mode_view.band_info_for_plot(hit_plot)
    if band_info is None:
        if not visible_channels:
            return None
        kind = "heatmap" if mode_view.mode == "heatmap" else "traces"
        candidates: Sequence[ChannelPlot] = visible_channels
    else:
        kind, candidates = band_info
    if not candidates:
        return None
    if kind == "heatmap":
        n_rows = len(candidates)
        col = int(math.floor(y_view))
        if col < 0 or col >= n_rows:
            return None
        row_idx = n_rows - 1 - col
        return candidates[row_idx] if 0 <= row_idx < n_rows else None

    best: ChannelPlot | None = None
    best_dist = float("inf")
    for ch in candidates:
        sample = ch.reader.available_sample_at(t_master)
        if sample is None or not math.isfinite(sample[1]):
            continue
        dist = abs(float(sample[1]) - y_view)
        if dist < best_dist:
            best_dist = dist
            best = ch
    return best if best is not None else candidates[0]


def prompt_manual_y_range(
    parent: QWidget | None,
    title_name: str,
    current_range: tuple[float, float],
) -> tuple[float, float] | None:
    """Prompt for an explicit ``(y_min, y_max)`` amplitude range."""
    lo_init, hi_init = current_range
    if not (math.isfinite(lo_init) and math.isfinite(hi_init)):
        lo_init, hi_init = -1.0, 1.0
    if lo_init > hi_init:
        lo_init, hi_init = hi_init, lo_init

    dlg = QDialog(parent)
    dlg.setWindowTitle(tr("Set Y Range — {name}").format(name=title_name))
    form = QFormLayout(dlg)

    lo_spin = QDoubleSpinBox(dlg)
    lo_spin.setDecimals(4)
    lo_spin.setRange(-1e12, 1e12)
    lo_spin.setValue(lo_init)
    lo_spin.setAccessibleName(tr("Minimum Y value"))
    lo_spin.setToolTip(tr("Lower bound of the manual Y axis range"))

    hi_spin = QDoubleSpinBox(dlg)
    hi_spin.setDecimals(4)
    hi_spin.setRange(-1e12, 1e12)
    hi_spin.setValue(hi_init if hi_init > lo_init else lo_init + 1.0)
    hi_spin.setAccessibleName(tr("Maximum Y value"))
    hi_spin.setToolTip(tr("Upper bound of the manual Y axis range"))

    form.addRow(tr("Y minimum"), lo_spin)
    form.addRow(tr("Y maximum"), hi_spin)

    buttons = QDialogButtonBox(
        QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel,
        dlg,
    )
    buttons.accepted.connect(dlg.accept)
    buttons.rejected.connect(dlg.reject)
    form.addRow(buttons)

    if dlg.exec() != QDialog.DialogCode.Accepted:
        return None
    y_lo, y_hi = float(lo_spin.value()), float(hi_spin.value())
    if math.isclose(y_lo, y_hi, abs_tol=1e-12):
        y_hi = y_lo + 1.0
    return (min(y_lo, y_hi), max(y_lo, y_hi))
