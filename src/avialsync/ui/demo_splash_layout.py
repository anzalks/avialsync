"""Workspace region extraction and non-overlapping callout geometry for the demo guide."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from PySide6.QtCore import QPointF, QRect, QRectF
from PySide6.QtWidgets import QWidget

from avialsync.ui.i18n import tr
from avialsync.ui.plot_row import _GUTTER_WIDTH_PX

__all__ = [
    "CalloutSide",
    "DemoCanvasPlan",
    "DemoRegion",
    "PlacedCallout",
    "can_capture_demo_splash",
    "capture_demo_regions",
    "demo_workspace_ready",
    "plan_demo_canvas",
]

CalloutSide = Literal["left", "top", "right", "bottom"]

_BOX_INSET_PX = 1.5
_BADGE_SIZE_PX = 16.0
_ARROW_GAP_PX = 24.0
_CARD_GAP_PX = 8.0


@dataclass(frozen=True)
class DemoRegion:
    """One highlighted workspace region in normalized ``[0, 1]`` window coordinates."""

    key: str
    side: CalloutSide
    title: str
    summary: str
    norm_rect: tuple[float, float, float, float]
    anchor_bias: float = 0.5


@dataclass(frozen=True)
class PlacedCallout:
    """Resolved screen geometry for one region frame, badge, card, and leader arrow."""

    index: int
    region: DemoRegion
    box_rect: QRectF
    badge_rect: QRectF
    card_rect: QRectF
    arrow_start: QPointF
    arrow_ctrl1: QPointF
    arrow_ctrl2: QPointF
    arrow_end: QPointF


@dataclass(frozen=True)
class DemoCanvasPlan:
    """Complete layout plan for the central screenshot and surrounding callout ring."""

    image_rect: QRectF
    callouts: tuple[PlacedCallout, ...]


def can_capture_demo_splash(window: object) -> bool:
    """Return whether *window* exposes the live workspace panes needed for a guide."""
    required = ("video_grid", "plot_pane", "transport", "view_toolbar", "data_streams")
    return isinstance(window, QWidget) and all(hasattr(window, attr) for attr in required)


def demo_workspace_ready(window: object, video_count: int, channel_count: int) -> bool:
    """Return whether every demo camera frame and initial plot page has rendered."""
    if not can_capture_demo_splash(window):
        return False
    video_grid = getattr(window, "video_grid", None)
    video_state = getattr(window, "video_load_state", None)
    plot_pane = getattr(window, "plot_pane", None)
    import_state = getattr(window, "import_state", None)
    if video_grid is None or video_state is None or plot_pane is None or import_state is None:
        return False
    panes = getattr(video_grid, "panes", ())
    videos_ready = (
        len(panes) >= video_count
        and all(
            getattr(pane, "_media_loaded", False)
            and getattr(getattr(pane, "surface", None), "_buffer", None) is not None
            for pane in panes
        )
        and not video_state.pending
        and not video_state.active_probes
        and video_state.pane_initializing is None
    )
    plots_ready = (
        len(plot_pane.channels) >= channel_count
        and not import_state.pending
        and import_state.active_thread is None
        and not plot_pane._pending_rows
        and not plot_pane._finish_loading_pending
        and plot_pane._last_installed_generation > 0
    )
    return bool(videos_ready and plots_ready)


def _widget_rect_in(window: QWidget, widget: object) -> QRect | None:
    """Return *widget*'s visible clipped bounds in *window* coordinates."""
    if not isinstance(widget, QWidget) or not widget.isVisible():
        return None
    if widget.width() <= 6 or widget.height() <= 6:
        return None
    top_left = widget.mapTo(window, widget.rect().topLeft())
    clipped = QRect(top_left, widget.size()).intersected(window.rect())
    return clipped if clipped.width() > 6 and clipped.height() > 6 else None


def _normalize_rect(rect: QRect, win_w: float, win_h: float) -> tuple[float, float, float, float]:
    """Convert *rect* to normalized ``(x0, y0, x1, y1)`` with a clean visual inset."""
    inset_x = min(_BOX_INSET_PX, max(0.0, (rect.width() - 4.0) * 0.25))
    inset_y = min(_BOX_INSET_PX, max(0.0, (rect.height() - 4.0) * 0.25))
    x0 = max(0.0, min(1.0, (rect.left() + inset_x) / win_w))
    y0 = max(0.0, min(1.0, (rect.top() + inset_y) / win_h))
    x1 = max(x0 + 0.005, min(1.0, (rect.left() + rect.width() - inset_x) / win_w))
    y1 = max(y0 + 0.005, min(1.0, (rect.top() + rect.height() - inset_y) / win_h))
    return (x0, y0, x1, y1)


def _append_region(
    out: list[DemoRegion],
    rect: QRect | None,
    win_w: float,
    win_h: float,
    *,
    key: str,
    side: CalloutSide,
    title: str,
    summary: str,
    anchor_bias: float = 0.5,
) -> None:
    """Append one normalized :class:`DemoRegion` when *rect* is visible on screen."""
    if rect is None or rect.width() <= 6 or rect.height() <= 6:
        return
    out.append(
        DemoRegion(
            key=key,
            side=side,
            title=title,
            summary=summary,
            norm_rect=_normalize_rect(rect, win_w, win_h),
            anchor_bias=anchor_bias,
        )
    )


def capture_demo_regions(window: QWidget) -> tuple[DemoRegion, ...]:
    """Measure live workspace widgets on *window* into normalized guide regions."""
    win_w = float(max(1, window.width()))
    win_h = float(max(1, window.height()))
    regions: list[DemoRegion] = []
    _append_region(
        regions,
        _widget_rect_in(window, getattr(window, "inspector_dock", None)),
        win_w,
        win_h,
        key="side_menu",
        side="top",
        title=tr("Side Menu (Inspector)"),
        summary=tr("Sources, Values, Log, Edits, Props & Exports; quality badges & clock offsets."),
        anchor_bias=0.50,
    )
    _append_region(
        regions,
        _widget_rect_in(window, getattr(window, "video_grid", None)),
        win_w,
        win_h,
        key="video_pane",
        side="top",
        title=tr("Video Panes"),
        summary=tr("Synced CFR & VFR camera views with timecode OSD, zoom, pan, and levels."),
        anchor_bias=0.50,
    )
    _append_region(
        regions,
        _widget_rect_in(window, getattr(window, "tracking_3d_pane", None)),
        win_w,
        win_h,
        key="pose_3d",
        side="top",
        title=tr("3D Pose View"),
        summary=tr("Live 3D articulated skeleton on the master clock; drag to orbit or reproject."),
        anchor_bias=0.50,
    )
    _append_region(
        regions,
        _widget_rect_in(window, getattr(window, "view_toolbar", None)),
        win_w,
        win_h,
        key="marks_tools",
        side="left",
        title=tr("Marks & Video Tools"),
        summary=tr("Flag Frame (M), 1–9 behavior marks, Grid, Pan, Fix Tracker, and Snapshot."),
        anchor_bias=0.50,
    )
    _append_plot_regions(regions, window, win_w, win_h)
    _append_region(
        regions,
        _widget_rect_in(window, getattr(window, "data_streams", None)),
        win_w,
        win_h,
        key="data_streams",
        side="right",
        title=tr("Data Streams & Marks"),
        summary=tr("Session-wide coverage spans, recorded data gaps, TTL trains, and marks."),
        anchor_bias=0.50,
    )
    _append_region(
        regions,
        _widget_rect_in(window, getattr(window, "transport", None)),
        win_w,
        win_h,
        key="scrubber",
        side="bottom",
        title=tr("Timeline Scrubber"),
        summary=tr("Master scrubber, Space play, ←/→ exact frame step, J/K/L shuttle, & I/O loop."),
        anchor_bias=0.56,
    )
    return tuple(regions)


def _append_plot_regions(
    regions: list[DemoRegion], window: QWidget, win_w: float, win_h: float
) -> None:
    """Split ``PlotPane`` cleanly into Y-axis scales, trace canvas, and span controls."""
    plot_pane = getattr(window, "plot_pane", None)
    if plot_pane is None:
        return
    scroll_rect = _widget_rect_in(window, getattr(plot_pane, "_plot_scroll", None))
    if scroll_rect is not None and scroll_rect.width() > 80:
        gutter_w = min(_GUTTER_WIDTH_PX, max(44, scroll_rect.width() // 3))
        scales_rect = QRect(
            scroll_rect.left(), scroll_rect.top(), gutter_w - 2, scroll_rect.height()
        )
        traces_rect = QRect(
            scroll_rect.left() + gutter_w + 2,
            scroll_rect.top(),
            scroll_rect.width() - gutter_w - 2,
            scroll_rect.height(),
        )
        _append_region(
            regions,
            traces_rect,
            win_w,
            win_h,
            key="plotting_area",
            side="right",
            title=tr("Plotting Area"),
            summary=tr(
                "Pyramid-decimated sensor & ephys traces, playhead cursor, and click-to-seek."
            ),
            anchor_bias=0.42,
        )
        _append_region(
            regions,
            scales_rect,
            win_w,
            win_h,
            key="scales",
            side="left",
            title=tr("Channel Scales"),
            summary=tr("Aligned Y-axis amplitude scales and physical units; right-click to fit."),
            anchor_bias=0.58,
        )
    _append_region(
        regions,
        _widget_rect_in(window, getattr(plot_pane, "_header_strip", None)),
        win_w,
        win_h,
        key="span_modes",
        side="right",
        title=tr("Time Span & Modes"),
        summary=tr("Shared X-axis time span scale, Fit Y, Stacked/Grouped/Heatmap, and Reset."),
        anchor_bias=0.50,
    )


def _pack_intervals(
    centers: Sequence[float], sizes: Sequence[float], low: float, high: float, gap: float
) -> list[float]:
    """Place 1D intervals near *centers* inside ``[low, high]`` without overlap."""
    count = len(sizes)
    if count == 0:
        return []
    span = max(1.0, high - low)
    effective_gap = gap
    needed = sum(sizes) + effective_gap * max(0, count - 1)
    if needed > span and count > 1:
        effective_gap = max(2.0, (span - sum(sizes)) / (count - 1))
    starts = [
        max(low, min(high - size, center - size * 0.5))
        for center, size in zip(centers, sizes, strict=True)
    ]
    for idx in range(1, count):
        starts[idx] = max(starts[idx], starts[idx - 1] + sizes[idx - 1] + effective_gap)
    if starts[-1] + sizes[-1] > high:
        starts[-1] = max(low, high - sizes[-1])
        for idx in range(count - 2, -1, -1):
            starts[idx] = max(low, min(starts[idx], starts[idx + 1] - effective_gap - sizes[idx]))
    return starts


def _fit_image_rect(canvas: QRectF, aspect: float, side_w: float, band_h: float) -> QRectF:
    """Fit the screenshot inside the central viewport while keeping its aspect ratio."""
    avail_w = max(120.0, canvas.width() - 2.0 * (side_w + _ARROW_GAP_PX))
    avail_h = max(90.0, canvas.height() - 2.0 * (band_h + _ARROW_GAP_PX))
    safe_aspect = max(0.4, min(3.5, aspect))
    if avail_w / avail_h > safe_aspect:
        img_h = avail_h
        img_w = img_h * safe_aspect
    else:
        img_w = avail_w
        img_h = img_w / safe_aspect
    left = canvas.center().x() - img_w * 0.5
    top = canvas.center().y() - img_h * 0.5
    return QRectF(left, top, img_w, img_h)


def _badge_rect_for(box: QRectF, side: CalloutSide) -> QRectF:
    """Place the numbered badge on *box* clear of the arriving arrowhead."""
    s = _BADGE_SIZE_PX
    if box.height() < 30.0:
        cy = box.center().y() - s * 0.5
        if side == "left":
            return QRectF(max(box.left() + 18.0, box.right() - s - 4.0), cy, s, s)
        return QRectF(box.left() + 4.0, cy, s, s)
    return QRectF(box.left() + 4.0, box.top() + 4.0, s, s)


def _connect_arrow(
    side: CalloutSide, card: QRectF, box: QRectF, bias: float
) -> tuple[QPointF, QPointF, QPointF, QPointF]:
    """Compute cubic Bezier control points from *card* to its *box* edge."""
    if side == "left":
        start = QPointF(card.right(), card.center().y())
        end_y = box.top() + box.height() * bias
        end = QPointF(box.left(), end_y)
        dx = max(16.0, (end.x() - start.x()) * 0.45)
        return start, QPointF(start.x() + dx, start.y()), QPointF(end.x() - dx, end.y()), end
    if side == "right":
        start = QPointF(card.left(), card.center().y())
        end_y = box.top() + box.height() * bias
        end = QPointF(box.right(), end_y)
        dx = max(16.0, (start.x() - end.x()) * 0.45)
        return start, QPointF(start.x() - dx, start.y()), QPointF(end.x() + dx, end.y()), end
    if side == "top":
        start = QPointF(card.center().x(), card.bottom())
        end_x = max(
            box.left() + 14.0,
            min(box.right() - 14.0, box.left() + box.width() * bias),
        )
        end = QPointF(end_x, box.top())
        dy = max(12.0, (end.y() - start.y()) * 0.5)
        return start, QPointF(start.x(), start.y() + dy), QPointF(end.x(), end.y() - dy), end
    start = QPointF(card.center().x(), card.top())
    end_x = max(
        box.left() + 18.0,
        min(box.right() - 18.0, box.left() + box.width() * bias),
    )
    end = QPointF(end_x, box.bottom())
    dy = max(12.0, (start.y() - end.y()) * 0.5)
    return start, QPointF(start.x(), start.y() - dy), QPointF(end.x(), end.y() + dy), end


def plan_demo_canvas(
    canvas: QRectF,
    pixmap_aspect: float,
    regions: Sequence[DemoRegion],
    line_height: float,
) -> DemoCanvasPlan:
    """Compute a responsive, collision-free callout layout inside *canvas*."""
    pad = canvas.adjusted(6.0, 6.0, -6.0, -6.0)
    side_w = max(152.0, min(232.0, pad.width() * 0.215))
    band_h = max(62.0, min(84.0, line_height * 4.4))
    image_rect = _fit_image_rect(pad, pixmap_aspect, side_w, band_h)
    boxes = [
        QRectF(
            image_rect.left() + r.norm_rect[0] * image_rect.width(),
            image_rect.top() + r.norm_rect[1] * image_rect.height(),
            (r.norm_rect[2] - r.norm_rect[0]) * image_rect.width(),
            (r.norm_rect[3] - r.norm_rect[1]) * image_rect.height(),
        )
        for r in regions
    ]
    cards = _place_all_cards(pad, image_rect, regions, boxes, side_w, band_h)
    callouts: list[PlacedCallout] = []
    for idx, (region, box, card) in enumerate(zip(regions, boxes, cards, strict=True), start=1):
        start, c1, c2, end = _connect_arrow(region.side, card, box, region.anchor_bias)
        callouts.append(
            PlacedCallout(
                index=idx,
                region=region,
                box_rect=box,
                badge_rect=_badge_rect_for(box, region.side),
                card_rect=card,
                arrow_start=start,
                arrow_ctrl1=c1,
                arrow_ctrl2=c2,
                arrow_end=end,
            )
        )
    return DemoCanvasPlan(image_rect=image_rect, callouts=tuple(callouts))


def _place_all_cards(
    pad: QRectF,
    image_rect: QRectF,
    regions: Sequence[DemoRegion],
    boxes: Sequence[QRectF],
    side_w: float,
    band_h: float,
) -> list[QRectF]:
    """Place callout cards on each side of *image_rect* in monotonic target order."""
    result = [QRectF() for _ in regions]
    v_card_h = max(62.0, min(84.0, band_h + 2.0))
    for side in ("left", "right"):
        indices = [i for i, r in enumerate(regions) if r.side == side]
        indices.sort(key=lambda i: boxes[i].top() + boxes[i].height() * regions[i].anchor_bias)
        x = (
            max(pad.left(), image_rect.left() - _ARROW_GAP_PX - side_w)
            if side == "left"
            else min(pad.right() - side_w, image_rect.right() + _ARROW_GAP_PX)
        )
        centers = [boxes[i].top() + boxes[i].height() * regions[i].anchor_bias for i in indices]
        tops = _pack_intervals(
            centers,
            [v_card_h] * len(indices),
            max(pad.top(), image_rect.top() - 8.0),
            min(pad.bottom(), image_rect.bottom() + 8.0),
            _CARD_GAP_PX,
        )
        for i, top in zip(indices, tops, strict=True):
            result[i] = QRectF(x, top, side_w, v_card_h)
    for side in ("top", "bottom"):
        indices = [i for i, r in enumerate(regions) if r.side == side]
        indices.sort(key=lambda i: boxes[i].center().x())
        if not indices:
            continue
        avail_span = pad.width() - _CARD_GAP_PX * max(0, len(indices) - 1)
        max_per_card = avail_span / max(1, len(indices))
        ideal_w = 390.0 if len(indices) == 1 else (285.0 if len(indices) == 2 else 272.0)
        card_w = max(145.0, min(ideal_w, max_per_card))
        y = (
            max(pad.top(), image_rect.top() - _ARROW_GAP_PX - band_h)
            if side == "top"
            else min(pad.bottom() - band_h, image_rect.bottom() + _ARROW_GAP_PX)
        )
        centers = [boxes[i].center().x() for i in indices]
        lefts = _pack_intervals(
            centers, [card_w] * len(indices), pad.left(), pad.right(), _CARD_GAP_PX
        )
        for i, left in zip(indices, lefts, strict=True):
            result[i] = QRectF(left, y, card_w, band_h)
    return result
