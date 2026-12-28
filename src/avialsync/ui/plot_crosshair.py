"""Synchronized hover crosshair, inline value pill, and on-canvas A/B measure callouts."""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING, Any

import pyqtgraph as pg
from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QBrush, QColor, QFont, QFontMetricsF, QPainter, QPalette, QPen
from PySide6.QtWidgets import QApplication, QGraphicsItem

from avialsync.ui.plot_theme import measure_pen

if TYPE_CHECKING:
    from avialsync.ui.plot_row import ChannelPlot

logger = logging.getLogger(__name__)

__all__ = [
    "HoverCrosshair",
    "format_measure_delta",
    "redraw_measure_callouts",
]


def _hover_pen(palette: QPalette) -> object:
    color = QColor(palette.color(QPalette.ColorRole.Text))
    color.setAlpha(115)
    return pg.mkPen(color, width=1, style=Qt.PenStyle.DotLine)


def _pill_colors(palette: QPalette) -> tuple[QColor, QColor, QColor]:
    bg = QColor(palette.color(QPalette.ColorRole.Base))
    bg.setAlpha(215)
    fg = QColor(palette.color(QPalette.ColorRole.Text))
    border = QColor(palette.color(QPalette.ColorRole.Mid))
    border.setAlpha(180)
    return bg, fg, border


def _safe_remove_item(plot_item: pg.PlotItem, item: object) -> None:
    try:
        plot_item.removeItem(item)
    except RuntimeError:
        logger.debug("Plot item was already removed", exc_info=True)


class HoverCrosshair:
    """Lightweight hover hairline across visible plot rows + inline value readout."""

    def __init__(self) -> None:
        self._lines: dict[int, tuple[pg.PlotItem, pg.InfiniteLine]] = {}
        self._pill: pg.TextItem | None = None
        self._pill_host: pg.PlotItem | None = None
        self._pen_rgba: int | None = None
        self._pen: object = None
        self.last_hover_time: float | None = None

    def update(
        self,
        channels: list[ChannelPlot],
        hovered: ChannelPlot | None,
        x_page: float,
        t_master: float,
        palette: QPalette,
        *,
        host_plot: pg.PlotItem | None = None,
        show_name: bool = False,
    ) -> None:
        """Move hover hairlines to *x_page* and show *hovered*'s sample at *t_master*."""
        self.last_hover_time = t_master
        self._sync_hairlines(channels, x_page, palette)
        if hovered is None or not hovered.visible:
            self._hide_pill()
            return
        self._update_pill(
            hovered,
            x_page,
            t_master,
            palette,
            host_plot=host_plot,
            show_name=show_name,
        )

    def _sync_hairlines(
        self,
        channels: list[ChannelPlot],
        x_page: float,
        palette: QPalette,
    ) -> None:
        rgba = palette.color(QPalette.ColorRole.Text).rgba()
        pen_changed = rgba != self._pen_rgba or self._pen is None
        if pen_changed:
            self._pen_rgba = rgba
            self._pen = _hover_pen(palette)
        pen = self._pen

        active = [ch for ch in channels if ch.visible and not getattr(ch, "culled", False)]
        alive_ids = {id(ch.plot_item) for ch in active}
        for key in list(self._lines):
            if key not in alive_ids:
                plot_item, line = self._lines.pop(key)
                _safe_remove_item(plot_item, line)

        for ch in active:
            pid = id(ch.plot_item)
            entry = self._lines.get(pid)
            if entry is None:
                line = pg.InfiniteLine(pos=x_page, angle=90, movable=False, pen=pen)
                line.setZValue(6)
                ch.plot_item.addItem(line, ignoreBounds=True)
                self._lines[pid] = (ch.plot_item, line)
            else:
                _, line = entry
                if pen_changed:
                    line.setPen(pen)
                line.setValue(x_page)
                if not line.isVisible():
                    line.show()

    def _update_pill(
        self,
        hovered: ChannelPlot,
        x_page: float,
        t_master: float,
        palette: QPalette,
        *,
        host_plot: pg.PlotItem | None = None,
        show_name: bool = False,
    ) -> None:
        sample = hovered.reader.available_sample_at(t_master)
        val_str = "—" if sample is None else f"{sample[1]:.4g}"
        unit_str = f" {hovered.unit}" if hovered.unit else ""
        prefix = f"{hovered.name} · " if show_name else ""
        text = f"{prefix}{t_master:.3f} s · {val_str}{unit_str}"
        target_plot = host_plot if host_plot is not None else hovered.plot_item

        bg, fg, border = _pill_colors(palette)
        if self._pill is None:
            self._pill = pg.TextItem(text="", color=fg, fill=bg, border=pg.mkPen(border, width=1))
            self._pill.setFont(QApplication.font())
            self._pill.setText(text)
            self._pill.setZValue(12)
        else:
            self._pill.setColor(fg)
            self._pill.fill = pg.mkBrush(bg)
            self._pill.border = pg.mkPen(border, width=1)
            self._pill.setText(text)

        if self._pill_host is not target_plot:
            if self._pill_host is not None:
                _safe_remove_item(self._pill_host, self._pill)
            target_plot.addItem(self._pill, ignoreBounds=True)
            self._pill_host = target_plot

        view_range = target_plot.vb.viewRange()
        x_lo, x_hi = view_range[0]
        y_lo, y_hi = view_range[1]
        anchor_right = x_page > (x_lo + x_hi) * 0.65
        self._pill.setAnchor((1.0 if anchor_right else 0.0, 0.0))
        self._pill.setPos(x_page, y_hi - (y_hi - y_lo) * 0.04)
        self._pill.show()

    def clear(self) -> bool:
        """Hide hover hairlines and pill; returns True if hover was active."""
        was_active = self.last_hover_time is not None
        self.last_hover_time = None
        for _, line in self._lines.values():
            line.hide()
        self._hide_pill()
        return was_active

    def discard_items(self) -> None:
        """Remove all graphics items before rows are torn down."""
        self.last_hover_time = None
        for plot_item, line in self._lines.values():
            _safe_remove_item(plot_item, line)
        self._lines.clear()
        if self._pill is not None and self._pill_host is not None:
            _safe_remove_item(self._pill_host, self._pill)
        self._pill = None
        self._pill_host = None

    def _hide_pill(self) -> None:
        if self._pill is not None:
            self._pill.hide()


def format_measure_delta(channel: ChannelPlot, t_a: float, t_b: float) -> str:
    """Format ``Δt``, ``Hz``, and ``Δy`` between *t_a* and *t_b* for *channel*."""
    t_lo, t_hi = (t_a, t_b) if t_a <= t_b else (t_b, t_a)
    dt = t_hi - t_lo
    hz_part = f" ({1.0 / dt:.2f} Hz)" if dt > 1e-6 else ""
    sa = channel.reader.available_sample_at(t_lo)
    sb = channel.reader.available_sample_at(t_hi)
    if sa is not None and sb is not None:
        dy = sb[1] - sa[1]
        unit = f" {channel.unit}" if channel.unit else ""
        return f"Δt {dt:.3f} s{hz_part} · Δy {dy:+.4g}{unit}"
    return f"Δt {dt:.3f} s{hz_part}"


class _CalloutBand(pg.GraphicsObject):
    """Lightweight shaded vertical interval [x0, x1] avoiding LinearRegionItem child setup."""

    def __init__(self, span: tuple[float, float], brush: QBrush) -> None:
        super().__init__()
        self._x0 = float(span[0])
        self._x1 = float(span[1])
        self._brush = brush
        self._bounds = QRectF()
        self.setZValue(-4)

    def getRegion(self) -> tuple[float, float]:  # noqa: N802
        return (self._x0, self._x1)

    def setRegion(self, span: Sequence[float]) -> None:  # noqa: N802
        x0, x1 = float(span[0]), float(span[1])
        if abs(self._x0 - x0) <= 1e-9 and abs(self._x1 - x1) <= 1e-9:
            return
        self.prepareGeometryChange()
        self._x0, self._x1 = x0, x1
        self._bounds = QRectF()
        self.update()

    def setBrush(self, brush: QBrush) -> None:  # noqa: N802
        self._brush = brush
        self.update()

    def viewRangeChanged(self) -> None:  # noqa: N802
        self.prepareGeometryChange()
        self._bounds = QRectF()
        self.update()

    def boundingRect(self) -> QRectF:  # noqa: N802
        if self._bounds.isNull():
            vb = self.getViewBox()
            if vb is not None:
                vr = vb.viewRect()
                x_lo = min(self._x0, self._x1)
                w = max(1e-6, abs(self._x1 - self._x0))
                self._bounds = QRectF(x_lo, vr.top(), w, vr.height())
        return self._bounds

    def paint(self, painter: QPainter, option: Any, widget: Any = None) -> None:
        del option, widget
        vb = self.getViewBox()
        if vb is None:
            return
        vr = vb.viewRect()
        x_lo = min(self._x0, self._x1)
        w = abs(self._x1 - self._x0)
        if w > 0.0:
            painter.fillRect(QRectF(x_lo, vr.top(), w, vr.height()), self._brush)


class _CalloutBadge(pg.GraphicsObject):
    """Pixel-sharp centered text badge avoiding QGraphicsTextItem HTML/font-alias overhead."""

    def __init__(self) -> None:
        super().__init__()
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIgnoresTransformations, True)
        self._text = ""
        self._font: QFont = QApplication.font()
        self._bg_brush: QBrush = pg.mkBrush(QColor(0, 0, 0, 200))
        self._fg_pen: QPen = pg.mkPen(QColor(255, 255, 255))
        self._border_pen: QPen = pg.mkPen(QColor(128, 128, 128), width=1)
        self._rect = QRectF(-20.0, 0.0, 40.0, 18.0)

    def toPlainText(self) -> str:  # noqa: N802
        return self._text

    def configure(
        self,
        text: str,
        *,
        fg: QColor,
        bg_brush: QBrush,
        border_pen: QPen,
        font: QFont,
        metrics: QFontMetricsF,
    ) -> None:
        font_changed = font.key() != self._font.key()
        if text != self._text or font_changed:
            self.prepareGeometryChange()
            self._text = text
            self._font = font
            w = metrics.horizontalAdvance(text) + 12.0
            h = metrics.height() + 6.0
            self._rect = QRectF(-w * 0.5, 0.0, w, h)
        self._fg_pen = pg.mkPen(fg)
        self._bg_brush = bg_brush
        self._border_pen = border_pen
        self.update()

    def boundingRect(self) -> QRectF:  # noqa: N802
        return self._rect.adjusted(-1.0, -1.0, 1.0, 1.0)

    def paint(self, painter: QPainter, option: Any, widget: Any = None) -> None:
        del option, widget
        if not self._text:
            return
        painter.setBrush(self._bg_brush)
        painter.setPen(self._border_pen)
        painter.drawRect(self._rect)
        painter.setFont(self._font)
        painter.setPen(self._fg_pen)
        painter.drawText(self._rect, int(Qt.AlignmentFlag.AlignCenter), self._text)


def _ensure_callout_pair(
    plot_item: pg.PlotItem,
    mounted_by_pid: dict[int, tuple[_CalloutBand, _CalloutBadge | None]],
    *,
    need_badge: bool,
    shade_brush: QBrush,
) -> tuple[_CalloutBand, _CalloutBadge | None]:
    pid = id(plot_item)
    mounted = mounted_by_pid.get(pid)
    cached = getattr(plot_item, "_av_callout_pair", None)
    if mounted is not None:
        region, badge = mounted
    elif isinstance(cached, tuple) and len(cached) == 2:
        region, badge = cached
        plot_item.addItem(region, ignoreBounds=True)
        if need_badge and badge is not None:
            plot_item.addItem(badge, ignoreBounds=True)
    else:
        region = _CalloutBand((0.0, 0.0), shade_brush)
        badge = _CalloutBadge()
        badge.setZValue(11)
        plot_item._av_callout_pair = region, badge
        plot_item.addItem(region, ignoreBounds=True)
        if need_badge:
            plot_item.addItem(badge, ignoreBounds=True)
        return region, badge if need_badge else None

    if need_badge:
        if badge is None:
            pair = getattr(plot_item, "_av_callout_pair", None)
            badge = pair[1] if isinstance(pair, tuple) else _CalloutBadge()
            badge.setZValue(11)
            plot_item._av_callout_pair = region, badge
            plot_item.addItem(badge, ignoreBounds=True)
    elif badge is not None:
        _safe_remove_item(plot_item, badge)
        badge = None
    return region, badge


def _sync_single_callout(
    plot_item: pg.PlotItem,
    span: tuple[float, float],
    label: str | None,
    mounted_by_pid: dict[int, tuple[_CalloutBand, _CalloutBadge | None]],
    shade_brush: QBrush,
    bg_brush: QBrush,
    fg: QColor,
    border_pen: QPen,
    font: QFont,
    metrics: QFontMetricsF,
) -> list[tuple[pg.PlotItem, object]]:
    region, badge = _ensure_callout_pair(
        plot_item,
        mounted_by_pid,
        need_badge=label is not None,
        shade_brush=shade_brush,
    )
    region.setBrush(shade_brush)
    cur = region.getRegion()
    if abs(cur[0] - span[0]) > 1e-9 or abs(cur[1] - span[1]) > 1e-9:
        region.setRegion(list(span))
    items: list[tuple[pg.PlotItem, object]] = [(plot_item, region)]
    if label is not None and badge is not None:
        badge.configure(
            label,
            fg=fg,
            bg_brush=bg_brush,
            border_pen=border_pen,
            font=font,
            metrics=metrics,
        )
        y_lo, y_hi = plot_item.vb.viewRange()[1]
        badge.setPos((span[0] + span[1]) * 0.5, y_hi - (y_hi - y_lo) * 0.06)
        items.append((plot_item, badge))
    return items


def redraw_measure_callouts(
    channels: list[ChannelPlot],
    measure_a: float | None,
    measure_b: float | None,
    x_range: Callable[[float, float], tuple[float, float] | None],
    old_items: list[tuple[pg.PlotItem, object]],
    palette: QPalette,
    *,
    mode_plots: Sequence[pg.PlotItem] = (),
) -> list[tuple[pg.PlotItem, object]]:
    """Draw shaded span + ``Δt``/``Δy`` callout badges when both Measure A and B exist."""
    if measure_a is None or measure_b is None:
        for plot_item, item in old_items:
            _safe_remove_item(plot_item, item)
        return []
    t_lo, t_hi = min(measure_a, measure_b), max(measure_a, measure_b)
    span = x_range(t_lo, t_hi)
    if span is None:
        for plot_item, item in old_items:
            _safe_remove_item(plot_item, item)
        return []

    has_visible = any(ch.visible for ch in channels)
    targets: list[tuple[pg.PlotItem, ChannelPlot | None, bool]] = []
    if mode_plots:
        if has_visible:
            for idx, p_item in enumerate(mode_plots):
                if p_item is not None:
                    targets.append((p_item, None, idx == 0))
    else:
        for ch in channels:
            if ch.visible and not ch.culled:
                targets.append((ch.plot_item, ch, True))

    target_pids = {id(p_item) for p_item, _, _ in targets}
    mounted_by_pid: dict[int, tuple[_CalloutBand, _CalloutBadge | None]] = {}
    for plot_item, item in old_items:
        pid = id(plot_item)
        if pid not in target_pids:
            _safe_remove_item(plot_item, item)
            continue
        prev = mounted_by_pid.get(pid)
        if isinstance(item, _CalloutBand):
            mounted_by_pid[pid] = (item, prev[1] if prev is not None else None)
        elif isinstance(item, _CalloutBadge) and prev is not None:
            mounted_by_pid[pid] = (prev[0], item)

    if not targets:
        return []

    bg, fg, _ = _pill_colors(palette)
    bg_brush = pg.mkBrush(bg)
    accent = measure_pen(palette, "in").color()
    shade = QColor(accent)
    shade.setAlpha(28)
    shade_brush = pg.mkBrush(shade)
    border_pen = pg.mkPen(accent, width=1)
    font = QApplication.font()
    metrics = QFontMetricsF(font)
    dt = t_hi - t_lo
    mode_label = f"Δt {dt:.3f} s" + (f" ({1.0 / dt:.2f} Hz)" if dt > 1e-6 else "")

    new_items: list[tuple[pg.PlotItem, object]] = []
    for p_item, ch_opt, show_badge in targets:
        lbl = (
            format_measure_delta(ch_opt, t_lo, t_hi)
            if ch_opt is not None
            else (mode_label if show_badge else None)
        )
        new_items.extend(
            _sync_single_callout(
                p_item,
                span,
                lbl,
                mounted_by_pid,
                shade_brush,
                bg_brush,
                fg,
                border_pen,
                font,
                metrics,
            )
        )
    return new_items
