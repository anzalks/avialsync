"""Construction and state for one pyramid-backed time-series plot row."""

from __future__ import annotations

import html
import weakref
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import QEvent, QObject, Qt
from PySide6.QtGui import QPalette
from PySide6.QtWidgets import QGraphicsItem, QGraphicsProxyWidget, QToolButton

from avialsync.core.channel_reader import ChannelKey, MappedChannelReader
from avialsync.core.pyramid import PyramidReader
from avialsync.core.timeline import TimeMap
from avialsync.ui.design_tokens import ControlRole, apply_role
from avialsync.ui.i18n import tr
from avialsync.ui.plot_sweep import SweepCurveItem
from avialsync.ui.plot_theme import apply_coverage_region_palette, gap_marker_pen
from avialsync.ui.theme import coverage_color, playhead_color, plot_colors, trace_color

# Every row's left axis is pinned to one width so the gutters line up down the
# stack (PLOT_UX_PLAN.md "aligned channel gutters"); it is not derived from
# content, or each row would sit at its own indent. It has to hold the rotated
# label *and* the tick numbers beside it. The label is up to three stacked
# lines — name, unit, Y range — and 70 px fitted only one, so the range ran
# over the ticks.
_GUTTER_WIDTH_PX = 104

Y_FIT_ONCE = "fit_once"
Y_AUTO = "auto"
Y_MANUAL = "manual"


@dataclass
class ChannelPlot:
    """UI and cached-data state for a single time-series channel."""

    name: str
    reader: MappedChannelReader
    plot_item: pg.PlotItem
    curve: SweepCurveItem
    cursor_line: pg.InfiniteLine
    close_button: QToolButton
    close_proxy: QGraphicsProxyWidget
    coverage_region: pg.LinearRegionItem | None = None
    coverage_bounds: tuple[float, float] | None = None
    #: Position in the categorical trace sequence.  Retained because a theme
    #: switch has to re-derive this row's colour, and the sequence is only
    #: meaningful by index — without it a re-themed stack would have to guess.
    color_index: int = 0
    gap_markers: list[pg.InfiniteLine] = field(default_factory=list)
    gap_times: tuple[float, ...] = ()
    unit: str = ""
    y_mode: str = Y_FIT_ONCE
    y_range: tuple[float, float] | None = None
    row_height: int = 110
    visible: bool = True
    pinned: bool = False
    pinned_in_layout: bool = False
    culled: bool = False
    #: The page start its curve data is relative to, once a page is installed.
    #: Pages arrive from a worker, so between a page change and its arrival
    #: the row is offset by the difference and its samples stay at their
    #: true times instead of reading as the new page's.
    page_t0: float | None = None
    #: ``(source_channel_name, concise_gutter_label)`` derived from the source's
    #: hierarchy so deep NWB/ephys paths do not clip inside the 104 px gutter.
    gutter_alias: tuple[str, str] = ("", "")


def point_budget_for_width(width: int) -> int:
    """Quantize viewport width to avoid re-querying for every resize pixel."""
    bounded_width = max(64, width)
    return min(8192, ((bounded_width + 63) // 64) * 64)


def refresh_channel_plot(
    channel: ChannelPlot,
    t0: float,
    t1: float,
    point_budget: int,
) -> None:
    """Draw the bounded pyramid slice as one min/max polyline.

    Each pyramid point covers many samples, so it has both a minimum and a
    maximum.  Those are interleaved into a single curve — ``(x, min)`` then
    ``(x, max)`` per column — which strokes one vertical span per pixel and
    connects them, the way an oscilloscope or an audio waveform is drawn.

    This replaced a lower curve plus an invisible upper curve plus an
    alpha-blended ``FillBetweenItem`` between them.  Three items became
    one, no blending is done, and the peaks survive: the visible line used to be
    the per-column *minimum*, so a spike was drawn short by the height of the
    shaded band that covered the difference.
    """
    t, vmin, vmax, gap = channel.reader.query(t0, t1, max_points=point_budget)
    if len(t) == 0:
        channel.curve.setData([], [])
        return
    x = t - t0
    lower = np.asarray(vmin, dtype=np.float64)
    upper = np.asarray(vmax, dtype=np.float64)

    xs = np.repeat(x, 2)
    ys = np.empty(len(x) * 2, dtype=np.float64)
    ys[0::2] = lower
    ys[1::2] = upper
    # A gap must break the stroke, not be drawn across; connect="finite" does
    # that for NaN, and both ends of the column have to carry it.
    gap_mask = np.repeat(np.asarray(gap, dtype=bool), 2)
    ys[gap_mask] = np.nan
    channel.curve.setData(xs, ys)

    if channel.y_mode == Y_AUTO:
        fit_channel_y(channel)


def set_channel_unit(channel: ChannelPlot, unit: str) -> None:
    """Show a channel's unit in the fixed left-axis gutter."""
    if channel.unit == unit:
        return
    channel.unit = unit
    _update_channel_gutter(channel)


def fit_channel_y(channel: ChannelPlot) -> None:
    """Fit a stable finite Y range from the currently loaded bounded page."""
    _, interleaved = channel.curve.getData()
    if interleaved is None:
        return
    # The curve interleaves each column's min and max, so it already spans the
    # full range; there is no separate boundary series to concatenate.
    values = np.asarray(interleaved)
    values = values[np.isfinite(values)]
    if len(values) == 0:
        return
    low, high = float(values.min()), float(values.max())
    if np.isclose(low, high):
        pad = max(1.0, abs(low) * 0.1)
    else:
        pad = (high - low) * 0.08
    channel.y_range = (low - pad, high + pad)
    channel.plot_item.setYRange(*channel.y_range, padding=0)
    if channel.plot_item.vb.autoRangeEnabled()[1]:
        channel.plot_item.enableAutoRange(axis="y", enable=False)


def set_channel_gutter_alias(channel: ChannelPlot, short_label: str) -> None:
    """Assign a concise gutter label derived from *channel*'s group hierarchy."""
    pair = (channel.name, short_label)
    if channel.gutter_alias == pair:
        return
    channel.gutter_alias = pair
    _update_channel_gutter(channel)


def _update_channel_gutter(channel: ChannelPlot) -> None:
    """Name the axis: the channel (concisely when nested), and its unit.

    The fitted range was a third line here. The tick numbers already state the
    limits, so it repeated them in a crowded gutter; the label says only what
    the axis means. Joined with ``<br/>`` rather than ``\\n``: pyqtgraph wraps
    an axis label in a ``<span>`` for ``setHtml``, where a newline is whitespace.
    """
    shown_name = (
        channel.gutter_alias[1]
        if channel.gutter_alias[0] == channel.name and channel.gutter_alias[1]
        else channel.name
    )
    lines = [html.escape(shown_name)]
    if channel.unit:
        lines.append(html.escape(f"({channel.unit})"))
    axis = channel.plot_item.getAxis("left")
    axis.setLabel("<br/>".join(lines))
    if shown_name != channel.name:
        axis.setToolTip(channel.name)


def update_channel_coverage(
    channel: ChannelPlot,
    x_range: Callable[[float, float], tuple[float, float] | None],
) -> None:
    """Move one cached coverage region into the current page's positions.

    *x_range* clips master ``[start, end]`` to the page (``PlotPane.x_range``).
    """
    if not channel.visible or channel.coverage_region is None:
        return
    if channel.coverage_bounds is None:
        if channel.coverage_region.isVisible():
            channel.coverage_region.hide()
        return
    region = x_range(*channel.coverage_bounds)
    if region is None:
        if channel.coverage_region.isVisible():
            channel.coverage_region.hide()
        return
    current = channel.coverage_region.getRegion()
    if abs(current[0] - region[0]) > 1e-9 or abs(current[1] - region[1]) > 1e-9:
        channel.coverage_region.setRegion(list(region))
    if not channel.coverage_region.isVisible():
        channel.coverage_region.show()


def apply_channel_visibility(channel: ChannelPlot) -> None:
    """Apply the row's authoritative visibility state to both graphics items."""
    minimum_height = channel.row_height if channel.visible else 0
    maximum_height = 16777215 if channel.visible else 0
    if channel.plot_item.isVisible() != channel.visible:
        channel.plot_item.setVisible(channel.visible)
    if channel.close_proxy.isVisible() != channel.visible:
        channel.close_proxy.setVisible(channel.visible)
    if channel.plot_item.minimumHeight() != minimum_height:
        channel.plot_item.setMinimumHeight(minimum_height)
    if channel.plot_item.maximumHeight() != maximum_height:
        channel.plot_item.setMaximumHeight(maximum_height)
    if channel.close_proxy.minimumHeight() != minimum_height:
        channel.close_proxy.setMinimumHeight(minimum_height)
    if channel.close_proxy.maximumHeight() != maximum_height:
        channel.close_proxy.setMaximumHeight(maximum_height)


def cull_offscreen_rows(
    channels: list[ChannelPlot],
    top: float,
    bottom: float,
    *,
    phase: float | None = None,
    sweep_start: float | None = None,
) -> bool:
    """Draw only the rows whose geometry meets ``[top, bottom]``.

    The stack is one tall view inside a scroll area, so Qt treats every row as
    on screen. Keep ``PlotItem`` visible so stack layout and user row visibility
    stay intact, while hiding off-screen rows' ``ViewBox``, axes, and child data
    items. Restore the sweep phase before revealing deferred off-screen data.
    """
    changed = False
    for channel in channels:
        vb = channel.plot_item.getViewBox()
        group = vb.childGroup
        if not channel.visible:
            if not channel.culled:
                channel.culled = True
                changed = True
            if group.isVisible():
                group.setVisible(False)
            continue
        geometry = channel.plot_item.geometry()
        near = geometry.height() <= 0 or (geometry.bottom() >= top and geometry.top() <= bottom)
        was_culled = channel.culled
        channel.culled = not near
        if was_culled != channel.culled:
            changed = True
        if vb.isVisible() != near:
            vb.setVisible(near)
        for ax_name in ("left", "bottom"):
            ax = channel.plot_item.getAxis(ax_name)
            if ax.isVisible() != near:
                ax.setVisible(near)
        if group.isVisible() != near:
            group.setVisible(near)
        if near:
            if was_culled and not channel.plot_item.layout.isActivated():
                channel.plot_item.layout.activate()
            if channel.curve.flush_deferred_data() and (
                channel.y_mode == Y_AUTO
                or (channel.y_mode == Y_FIT_ONCE and channel.y_range is None)
            ):
                fit_channel_y(channel)
                if channel.y_mode == Y_FIT_ONCE and channel.y_range is not None:
                    channel.y_mode = Y_MANUAL
            if was_culled and sweep_start is not None and channel.page_t0 is not None:
                channel.curve.setPos(channel.page_t0 - sweep_start, 0.0)
            if phase is not None:
                if channel.cursor_line.value() != phase:
                    channel.cursor_line.setValue(phase)
                channel.curve.set_sweep_position(phase)
    return changed


def enforce_channel_visibility(channels: list[ChannelPlot]) -> None:
    """Reapply visibility after a graphics-layout geometry change."""
    for channel in channels:
        apply_channel_visibility(channel)


class _RevealOnFocus(QObject):
    """Show a row tool while it has keyboard focus, whatever the pointer does."""

    def __init__(self, proxy: QGraphicsProxyWidget, parent: QObject) -> None:
        super().__init__(parent)
        # Weak, because the proxy owns the button that owns this filter: a strong
        # reference closed a cycle only Python's collector could free, on
        # whichever thread it next ran (see detach_row).
        self._proxy = weakref.ref(proxy)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # noqa: N802
        proxy = self._proxy()
        if proxy is not None and event.type() == QEvent.Type.FocusIn:
            proxy.setOpacity(1.0)
        elif proxy is not None and event.type() == QEvent.Type.FocusOut:
            proxy.setOpacity(0.0)
        return super().eventFilter(watched, event)


def detach_row(graphics_layout: pg.GraphicsLayoutWidget, channel: ChannelPlot) -> None:
    """Take a row out of the layout and have Qt delete its button, here.

    The button sits in the scene through a ``QGraphicsProxyWidget``, which makes
    it a hidden top-level window. Left to Python's cycle collector, it was
    destroyed on whatever thread next collected -- a pyramid save worker, an
    importer -- and a top-level window's destructor waits for the GUI thread to
    flush window events. With the GUI thread waiting on that worker, both waited
    forever. ``deleteLater`` runs the destructor on the GUI thread, from
    its event loop, whatever happens to the Python wrapper afterwards.
    """
    graphics_layout.removeItem(channel.plot_item)
    graphics_layout.removeItem(channel.close_proxy)
    channel.close_proxy.deleteLater()


def reveal_row_tools(channels: list[ChannelPlot], scene_y: float) -> None:
    """Show the tools of the row under the pointer; fade the rest."""
    for channel in channels:
        focused = channel.close_button.hasFocus()
        if not channel.visible or channel.culled:
            over = False
        else:
            band = channel.plot_item.sceneBoundingRect()
            over = band.top() <= scene_y <= band.bottom()
        opacity = 1.0 if over or focused else 0.0
        if channel.close_proxy.opacity() != opacity:
            channel.close_proxy.setOpacity(opacity)


def create_channel_plot(
    graphics_layout: pg.GraphicsLayoutWidget,
    row: int,
    cache_dir: Path,
    channel_name: str,
    color_index: int,
    close_requested: Callable[[ChannelKey | str], None],
    time_map: TimeMap | None = None,
    source_id: str = "",
    row_height: int = 110,
    visible: bool = True,
    existing_reader: MappedChannelReader | None = None,
) -> ChannelPlot:
    """Create one row without deciding shared X-axis ownership.

    The row always reads through a :class:`MappedChannelReader`, so every time it
    handles is master time regardless of the source's own clock.
    """
    reader = (
        existing_reader
        if existing_reader is not None
        else MappedChannelReader(PyramidReader(cache_dir, channel_name), time_map, source_id)
    )
    close_button = QToolButton()
    close_button.setText(tr("Hide plot"))
    close_button.setAutoRaise(True)
    close_button.setFixedSize(18, 18)
    close_button.setAccessibleName(tr("Hide plot {name}").format(name=channel_name))
    close_button.setToolTip(tr("Hide {name}").format(name=channel_name))
    apply_role(close_button, ControlRole.TOOL, "close")
    close_button.setFocusPolicy(Qt.FocusPolicy.TabFocus)
    close_target: ChannelKey | str = reader.key if source_id else channel_name
    close_button.clicked.connect(
        lambda _checked=False, target=close_target: close_requested(target)
    )
    close_proxy = QGraphicsProxyWidget()
    close_proxy.setWidget(close_button)
    # Shown while the pointer is over the row or the button has keyboard focus;
    # transparent, not hidden, so Tab still reaches it.
    close_proxy.setOpacity(0.0)
    close_button.installEventFilter(_RevealOnFocus(close_proxy, close_button))
    if not visible:
        close_proxy.setVisible(False)
        close_proxy.setMinimumHeight(0)
        close_proxy.setMaximumHeight(0)
    graphics_layout.addItem(close_proxy, row=row, col=0)

    plot_item = pg.PlotItem(enableMenu=False)
    plot_item.setFlag(QGraphicsItem.GraphicsItemFlag.ItemHasNoContents, True)
    if visible:
        plot_item.setMinimumHeight(row_height)
    else:
        plot_item.setVisible(False)
        plot_item.setMinimumHeight(0)
        plot_item.setMaximumHeight(0)
    graphics_layout.addItem(plot_item, row=row, col=1)
    # Escaped for the same reason the gutter is: this label is rendered as HTML,
    # so a channel named "I<V" or "a & b" would lose part of its name.
    plot_item.setLabel("left", html.escape(channel_name))
    plot_item.setLabel("bottom", "Master time", units="s")
    left_axis = plot_item.getAxis("left")
    left_axis.setWidth(_GUTTER_WIDTH_PX)
    # The gutter is authored text — the channel's name, unit, and fitted range.
    # Auto SI prefixing rewrites that label as the Y range changes, both
    # appending a scale factor to a label that already states its range and
    # re-rendering its HTML on a hot path.
    left_axis.enableAutoSIPrefix(False)
    plot_item.showGrid(x=True, y=False, alpha=plot_colors(graphics_layout.palette()).grid_alpha)
    # Every row draws its own X grid through its bottom axis, so a span change
    # regenerates the same tick geometry once per row. pyqtgraph's third tick
    # level (every 0.2 s on a 20 s span, 14 px apart) was 80 % of those lines
    # and most of a 48-row span change's UI time; major and minor remain.
    bottom_axis = plot_item.getAxis("bottom")
    bottom_axis.setStyle(maxTickLevel=1, showValues=False)
    bottom_axis.showLabel(False)
    bottom_axis.enableAutoSIPrefix(False)
    # The hidden top and right axes are linked like the visible ones, and
    # pyqtgraph's automatic SI prefix rewrote their (never shown) HTML label
    # on every range change: 48 of the 49 label renders a span change made.
    for hidden in ("top", "right"):
        plot_item.getAxis(hidden).enableAutoSIPrefix(False)
    plot_item.setMouseEnabled(x=False, y=False)
    # The row's own menu (markers, measure, Y scale, hide) is the only one. With
    # pyqtgraph's left on, a right-click opened both: its ViewBox menu popped up
    # first and stayed open behind ours, offering Plot Options -- Downsample,
    # Average, Transforms -- which change the evidence with no record (see
    # ``axis_nav.install_menu`` for the same reasoning on the evidence views).
    plot_item.setMenuEnabled(False)
    plot_item.enableAutoRange(axis="y", enable=False)
    plot_item.enableAutoRange(axis="x", enable=False)

    # Solved against the palette the row is actually being built into, so a row
    # added after a theme switch matches the rows already on screen.
    palette = graphics_layout.palette()
    pen = pg.mkPen(color=trace_color(palette, color_index), width=1.4)
    # One curve carrying interleaved per-column min/max — see refresh_channel_plot.
    # A row is a bright trace, a playhead, and nothing else.
    curve = SweepCurveItem(pen=pen, connect="finite")
    curve.setZValue(2)
    plot_item.addItem(curve)
    cursor_line = pg.InfiniteLine(
        angle=90, movable=False, pen=pg.mkPen(playhead_color(palette), width=2)
    )
    plot_item.addItem(cursor_line)

    coverage_region = None
    coverage_bounds = reader.coverage()
    if coverage_bounds is not None:
        coverage_region = pg.LinearRegionItem(
            values=list(coverage_bounds),
            movable=False,
            brush=pg.mkBrush(coverage_color(palette)),
        )
        coverage_region.setZValue(-10)
        apply_coverage_region_palette(coverage_region, palette)
        plot_item.addItem(coverage_region)

    return ChannelPlot(
        name=channel_name,
        reader=reader,
        plot_item=plot_item,
        curve=curve,
        cursor_line=cursor_line,
        close_button=close_button,
        close_proxy=close_proxy,
        coverage_region=coverage_region,
        coverage_bounds=coverage_bounds,
        color_index=color_index,
        row_height=row_height,
        visible=visible,
    )


def apply_channel_palette(channel: ChannelPlot, palette: QPalette) -> None:
    """Re-derive one row's own graphics for *palette*.

    The axes and the canvas belong to the view and are handled by
    :func:`avialsync.ui.plot_theme.apply_canvas_palette`; what is left is
    everything this row drew for itself — the trace, the playhead, the coverage
    wash, and any retained gap evidence. None of it is a Qt widget, so none of
    it hears a palette change; each one is a literal from the moment it was
    constructed until something re-pens it.
    """
    channel.curve.setPen(pg.mkPen(color=trace_color(palette, channel.color_index), width=1.4))
    channel.cursor_line.setPen(pg.mkPen(playhead_color(palette), width=2))
    if channel.coverage_region is not None:
        channel.coverage_region.setBrush(pg.mkBrush(coverage_color(palette)))
        apply_coverage_region_palette(channel.coverage_region, palette)
    gap_pen = gap_marker_pen(palette)
    for marker in channel.gap_markers:
        marker.setPen(gap_pen)
