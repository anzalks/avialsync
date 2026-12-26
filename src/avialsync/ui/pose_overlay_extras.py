"""2D pose overlay rendering helpers: skeleton limbs, trails, confidence, loupe, epipolar."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING

import numpy as np
from PySide6.QtCore import QPointF, QRect, QRectF, Qt
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetrics,
    QImage,
    QPainter,
    QPainterPath,
    QPen,
    QPolygonF,
)

from avialsync.core.reprojected_pose_export import match_3d_to_2d_names
from avialsync.core.settings_schema import setting_for
from avialsync.ui.app_settings import settings_revision
from avialsync.ui.preferences_dialog import read_setting
from avialsync.ui.tracking_colors import color_for_point

if TYPE_CHECKING:
    from avialsync.ui.main_window import MainWindow
    from avialsync.ui.marker_overlay import ResolvedPoint
    from avialsync.ui.video_overlay import OverlayTrack

__all__ = [
    "DUAL_REPROJECTION_SKELETON_COLOR",
    "LegendEntry",
    "LegendLayout",
    "SOLO_SKELETON_COLOR",
    "confidence_threshold",
    "draw_2d_skeleton",
    "draw_epipolar_guides",
    "draw_magnifier_loupe",
    "draw_motion_trails",
    "draw_overlay_legend",
    "epipolar_guides_for",
    "infer_2d_edges",
    "invalidate_overlay_settings_cache",
    "layout_overlay_legend",
    "marker_radius",
    "skeleton_comparison_colors",
    "style_point_by_confidence",
    "trail_frame_count",
]

#: Crisp off-white used for skeleton limbs whenever only one pose family (raw 2D
#: OR 3D reprojection) is shown on a camera, and for the raw 2D skeleton when
#: both are shown together.
SOLO_SKELETON_COLOR: tuple[int, int, int] = (235, 240, 245)
#: Pastel sky blue used for the 3D-to-2D reprojection skeleton when raw 2D
#: tracking is simultaneously visible on the same camera (CVD distance >= 0.20).
DUAL_REPROJECTION_SKELETON_COLOR: tuple[int, int, int] = (118, 198, 255)


def skeleton_comparison_colors(
    *, raw_active: bool, reprojection_active: bool
) -> tuple[tuple[int, int, int], tuple[int, int, int]]:
    """Return ``(raw_skeleton_rgb, reprojection_skeleton_rgb)`` for active layers."""
    if raw_active and reprojection_active:
        return SOLO_SKELETON_COLOR, DUAL_REPROJECTION_SKELETON_COLOR
    return SOLO_SKELETON_COLOR, SOLO_SKELETON_COLOR


_LOUPE_SIZE = 136
_LOUPE_ZOOM = 3.0
_cached_settings_revision: int = -1
_cached_marker_radius: int | None = None
_cached_confidence_threshold: float | None = None
_cached_trail_frames: int | None = None


def invalidate_overlay_settings_cache() -> None:
    """Drop cached overlay settings so the next paint re-reads updated preferences."""
    global _cached_settings_revision, _cached_marker_radius
    global _cached_confidence_threshold, _cached_trail_frames
    _cached_settings_revision = -1
    _cached_marker_radius = None
    _cached_confidence_threshold = None
    _cached_trail_frames = None


def _sync_revision() -> None:
    global _cached_settings_revision, _cached_marker_radius
    global _cached_confidence_threshold, _cached_trail_frames
    rev = settings_revision()
    if rev != _cached_settings_revision:
        _cached_settings_revision = rev
        _cached_marker_radius = None
        _cached_confidence_threshold = None
        _cached_trail_frames = None


def marker_radius() -> int:
    """Read the configured pose marker radius in logical pixels (cached off paint path)."""
    global _cached_marker_radius
    _sync_revision()
    if _cached_marker_radius is None:
        setting = setting_for("overlays/marker_radius")
        val = int(read_setting(setting)) if setting is not None else 5
        _cached_marker_radius = max(2, min(12, val))
    return _cached_marker_radius


def confidence_threshold() -> float:
    """Read the configured pose likelihood cutoff in ``[0.0, 1.0]`` (cached off paint path)."""
    global _cached_confidence_threshold
    _sync_revision()
    if _cached_confidence_threshold is None:
        setting = setting_for("overlays/confidence_threshold")
        val = float(read_setting(setting)) if setting is not None else 0.3
        _cached_confidence_threshold = min(max(val, 0.0), 1.0)
    return _cached_confidence_threshold


def trail_frame_count() -> int:
    """Read the configured motion-trail window in frames (cached off paint path)."""
    global _cached_trail_frames
    _sync_revision()
    if _cached_trail_frames is None:
        setting = setting_for("overlays/trail_frames")
        val = int(read_setting(setting)) if setting is not None else 15
        _cached_trail_frames = max(1, min(120, val))
    return _cached_trail_frames


def infer_2d_edges(points: Sequence[ResolvedPoint]) -> list[tuple[str, str]]:
    """Build a lightweight 2D minimum spanning tree when no explicit skeleton is given.

    Connects points belonging to the same individual prefix (if any) without
    bridging two animals or long outlier jumps (> 40 % of the span).
    """
    if len(points) < 2:
        return []
    by_group: dict[str, list[ResolvedPoint]] = {}
    for pt in points:
        prefix = pt.name.split("_", 1)[0] if "_" in pt.name else ""
        # Group only when several points share a prefix (multi-animal naming).
        by_group.setdefault(prefix, []).append(pt)
    if all(len(members) == 1 for members in by_group.values()):
        groups = [list(points)]
    else:
        groups = [m for m in by_group.values() if len(m) >= 2]

    edges: list[tuple[str, str]] = []
    for members in groups:
        coords = np.array([(m.x, m.y) for m in members], dtype=np.float64)
        span = float(np.hypot(*(coords.max(axis=0) - coords.min(axis=0))))
        max_len = span * 1.01 if len(members) <= 3 else max(span * 0.75, 24.0)
        n = len(members)
        in_tree = [False] * n
        in_tree[0] = True
        for _ in range(n - 1):
            best_pair: tuple[int, int] | None = None
            best_dist = float("inf")
            for i in range(n):
                if not in_tree[i]:
                    continue
                for j in range(n):
                    if in_tree[j]:
                        continue
                    d = float(np.hypot(coords[i, 0] - coords[j, 0], coords[i, 1] - coords[j, 1]))
                    if d < best_dist:
                        best_dist = d
                        best_pair = (i, j)
            if best_pair is None:
                break
            in_tree[best_pair[1]] = True
            if best_dist <= max_len:
                edges.append((members[best_pair[0]].name, members[best_pair[1]].name))
    return edges


def _resolve_skeleton_edges(
    by_name: dict[str, ResolvedPoint],
    points: Sequence[ResolvedPoint],
    declared_edges: Sequence[tuple[str, str]],
    *,
    allow_inferred_fallback: bool,
) -> list[tuple[str, str]]:
    direct = [(a, b) for a, b in declared_edges if a in by_name and b in by_name]
    if direct:
        return direct
    if declared_edges:
        edge_names = tuple(dict.fromkeys(name for edge in declared_edges for name in edge))
        to_edge = match_3d_to_2d_names(edge_names, tuple(by_name))
        from_edge = {edge_name: pt_name for pt_name, edge_name in to_edge.items()}
        mapped = [
            (from_edge[a], from_edge[b])
            for a, b in declared_edges
            if a in from_edge and b in from_edge
        ]
        if mapped:
            return mapped
    return infer_2d_edges(points) if allow_inferred_fallback else []


def draw_2d_skeleton(
    painter: QPainter,
    points: Sequence[ResolvedPoint],
    declared_edges: Sequence[tuple[str, str]],
    scale: float,
    offset_x: float,
    offset_y: float,
    *,
    color: tuple[int, int, int] = SOLO_SKELETON_COLOR,
    dashed: bool = False,
    allow_inferred_fallback: bool = True,
) -> None:
    """Paint limb segments behind pose or reprojected markers."""
    if len(points) < 2:
        return
    by_name = {pt.name: pt for pt in points}
    edges = _resolve_skeleton_edges(
        by_name,
        points,
        declared_edges,
        allow_inferred_fallback=allow_inferred_fallback,
    )
    if not edges:
        return
    painter.save()
    style = Qt.PenStyle.DashLine if dashed else Qt.PenStyle.SolidLine
    under_pen = QPen(QColor(0, 0, 0, 175), 3.4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
    line_pen = QPen(QColor(*color, 230), 1.8, style, Qt.PenCapStyle.RoundCap)
    for name_a, name_b in edges:
        pa, pb = by_name[name_a], by_name[name_b]
        p1 = QPointF(offset_x + pa.x * scale, offset_y + pa.y * scale)
        p2 = QPointF(offset_x + pb.x * scale, offset_y + pb.y * scale)
        painter.setPen(under_pen)
        painter.drawLine(p1, p2)
        painter.setPen(line_pen)
        painter.drawLine(p1, p2)
    painter.restore()


def draw_motion_trails(
    painter: QPainter,
    track: OverlayTrack,
    resolved: Sequence[ResolvedPoint],
    scale: float,
    offset_x: float,
    offset_y: float,
    frames: int,
) -> None:
    """Draw fading recent-history comet tails from mmap'd reader columns."""
    if frames <= 0:
        return
    painter.save()
    painter.setBrush(Qt.BrushStyle.NoBrush)
    for pt in resolved:
        readers = track.points.get(pt.name)
        if readers is None or pt.key is None:
            continue
        rx, ry = readers
        cols_x = getattr(rx, "mapped_columns", None)
        cols_y = getattr(ry, "mapped_columns", None)
        if not callable(cols_x) or not callable(cols_y):
            continue
        try:
            _, vx, gx = cols_x()
            _, vy, gy = cols_y()
        except (OSError, ValueError):
            continue
        end_idx = min(pt.key.index, len(vx) - 1, len(vy) - 1)
        start_idx = max(0, end_idx - frames)
        if end_idx <= start_idx:
            continue
        xs = np.asarray(vx[start_idx : end_idx + 1], dtype=np.float64)
        ys = np.asarray(vy[start_idx : end_idx + 1], dtype=np.float64)
        gaps = np.asarray(gx[start_idx:end_idx], dtype=bool) | np.asarray(
            gy[start_idx:end_idx], dtype=bool
        )
        valid = (~gaps) & np.isfinite(xs[:-1] + ys[:-1] + xs[1:] + ys[1:])
        if not np.any(valid):
            continue
        base_color = QColor(*pt.color)
        count = len(xs) - 1
        for k in np.flatnonzero(valid):
            idx = int(k)
            frac = (idx + 1) / count
            seg_color = QColor(base_color)
            seg_color.setAlpha(int(35 + 175 * frac))
            painter.setPen(QPen(seg_color, 1.0 + 1.4 * frac, Qt.PenStyle.SolidLine))
            x0, y0 = offset_x + float(xs[idx]) * scale, offset_y + float(ys[idx]) * scale
            x1, y1 = offset_x + float(xs[idx + 1]) * scale, offset_y + float(ys[idx + 1]) * scale
            painter.drawLine(QPointF(x0, y0), QPointF(x1, y1))
    painter.restore()


def style_point_by_confidence(
    painter: QPainter,
    color: QColor,
    confidence: float | None,
    threshold: float,
    *,
    enabled: bool,
    is_ensemble: bool,
) -> bool:
    """Configure *painter* pen/brush; returns True when styled as low-confidence."""
    width = 2 if is_ensemble else 1
    if not enabled or confidence is None or not np.isfinite(confidence) or confidence >= threshold:
        outline = QColor(12, 14, 18, 210) if is_ensemble else color
        painter.setPen(QPen(outline, 1.5 if is_ensemble else 1.0))
        painter.setBrush(color)
        return False
    ratio = max(0.15, float(confidence) / max(threshold, 1e-3))
    ring = QColor(color)
    ring.setAlpha(int(120 + 110 * ratio))
    fill = QColor(color)
    fill.setAlpha(int(45 * ratio))
    painter.setPen(QPen(ring, width, Qt.PenStyle.DashLine))
    painter.setBrush(fill)
    return True


def draw_epipolar_guides(
    painter: QPainter,
    guides: Sequence[tuple[str, np.ndarray]],
    scale: float,
    offset_x: float,
    offset_y: float,
) -> None:
    """Draw projected epipolar ray curves from clicks in other calibrated cameras."""
    if not guides:
        return
    painter.save()
    for name, pixels in guides:
        if len(pixels) < 2:
            continue
        poly = QPolygonF(
            [
                QPointF(offset_x + float(px) * scale, offset_y + float(py) * scale)
                for px, py in pixels
            ]
        )
        color = QColor(*color_for_point(name))
        halo = QPen(QColor(0, 0, 0, 175), 3.5, Qt.PenStyle.SolidLine)
        dash = QPen(color, 1.8, Qt.PenStyle.DashLine)
        painter.setPen(halo)
        painter.drawPolyline(poly)
        painter.setPen(dash)
        painter.drawPolyline(poly)
    painter.restore()


def _loupe_target_rect(
    cursor_wx: float,
    widget_width: int,
    widget_height: int,
    top_left_y: int,
    chrome: Sequence[QRectF],
) -> tuple[int, int, QRectF]:
    """Place the magnifier inset in the opposite top corner clear of pane chrome."""
    margin = 10
    on_left = cursor_wx > widget_width * 0.5
    left = margin if on_left else max(margin, widget_width - _LOUPE_SIZE - margin)
    right = left + _LOUPE_SIZE
    top = max(34, top_left_y) if on_left else 34
    column_chrome = sorted(
        (r for r in chrome if r.isValid() and r.right() > left and r.left() < right),
        key=lambda r: r.top(),
    )
    for rect in column_chrome:
        if rect.bottom() <= top:
            continue
        if rect.top() >= top + _LOUPE_SIZE or rect.top() >= widget_height * 0.5:
            break
        candidate = int(np.ceil(rect.bottom())) + 4
        if candidate + _LOUPE_SIZE + margin <= widget_height:
            top = candidate
    if top + _LOUPE_SIZE + margin > widget_height:
        top = max(margin, widget_height - _LOUPE_SIZE - margin)
    return left, top, QRectF(left, top, _LOUPE_SIZE, _LOUPE_SIZE)


def draw_magnifier_loupe(
    painter: QPainter,
    image: QImage | None,
    video_xy: tuple[float, float],
    widget_width: int,
    widget_height: int,
    scale: float,
    offset_x: float,
    offset_y: float,
    *,
    top_left_y: int = 34,
    chrome: Sequence[QRectF] = (),
) -> None:
    """Paint a 3x corner magnifier inset around *video_xy* during precision edits."""
    if image is None or image.isNull() or widget_width < 180 or widget_height < 180:
        return
    vx, vy = video_xy
    left, top, target = _loupe_target_rect(
        offset_x + vx * scale, widget_width, widget_height, top_left_y, chrome
    )

    half_patch = (_LOUPE_SIZE / _LOUPE_ZOOM) * 0.5
    ix0 = max(0, int(round(vx - half_patch)))
    iy0 = max(0, int(round(vy - half_patch)))
    ix1 = min(image.width(), int(round(vx + half_patch)))
    iy1 = min(image.height(), int(round(vy + half_patch)))
    if ix1 <= ix0 or iy1 <= iy0:
        return
    cropped = image.copy(QRect(ix0, iy0, ix1 - ix0, iy1 - iy0))

    painter.save()
    clip = QPainterPath()
    clip.addRoundedRect(target, 8.0, 8.0)
    painter.fillPath(clip, QColor(0, 0, 0, 220))
    painter.setClipPath(clip)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, False)
    painter.drawImage(target, cropped)
    painter.setClipping(False)

    # Frame + precision crosshair at exact sub-pixel target
    painter.setPen(QPen(QColor(0, 0, 0, 200), 3))
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.drawRoundedRect(target, 8.0, 8.0)
    painter.setPen(QPen(QColor(255, 255, 255, 230), 1.5))
    painter.drawRoundedRect(target, 8.0, 8.0)

    cx = left + ((vx - ix0) / max(1, ix1 - ix0)) * _LOUPE_SIZE
    cy = top + ((vy - iy0) / max(1, iy1 - iy0)) * _LOUPE_SIZE
    painter.setPen(QPen(QColor(0, 255, 255, 220), 1.2))
    painter.drawLine(QPointF(cx - 10, cy), QPointF(cx + 10, cy))
    painter.drawLine(QPointF(cx, cy - 10), QPointF(cx, cy + 10))
    painter.restore()


def epipolar_guides_for(
    window: MainWindow, target_video: str, _t_master: float
) -> list[tuple[str, np.ndarray]]:
    """Return ``[(name, pixels)]`` epipolar curves for *target_video* from sibling clicks/drags."""
    from avialsync.core.calibration import epipolar_curve

    state = window._calibration_state
    if state is None or target_video not in state.cameras:
        return []
    target_cam = state.cameras[target_video]
    sources: list[tuple[str, str, tuple[float, float]]] = []
    placement = window._marker_placement
    if placement is not None:
        for clicked_video, xy in placement.clicks.items():
            sources.append((placement.name, clicked_video, xy))
    from avialsync.ui.prop_click_modes import prop_epipolar_sources

    sources.extend(prop_epipolar_sources(window))
    for pane_path, pane in zip(
        window.video_grid.pane_paths(), window.video_grid.panes, strict=False
    ):
        canvas = getattr(pane, "paint_canvas", None)
        active = getattr(canvas, "active_drag_point", None) if canvas is not None else None
        if active is not None:
            sources.append((active[0], pane_path, active[1]))
    guides: list[tuple[str, np.ndarray]] = []
    for name, src_video, pixel in sources:
        if src_video == target_video or src_video not in state.cameras:
            continue
        curve = epipolar_curve(state.cameras[src_video], target_cam, pixel)
        if len(curve) >= 2:
            guides.append((name, curve))
    return guides


LegendEntry = tuple[str, tuple[int, int, int]] | tuple[str, tuple[int, int, int], str]
_LEGEND_PAD_X = 8
_LEGEND_PAD_Y = 5
_LEGEND_GAP_X = 6
_LEGEND_ROW_GAP = 3
_LEGEND_DOT = 8


@dataclass(frozen=True)
class LegendLayout:
    """Resolved non-overlapping bounding box and elided rows for a video legend."""

    rect: QRectF
    rows: tuple[tuple[str, tuple[int, int, int], str], ...]
    font: QFont
    swatch_width: int
    row_height: int


def _legend_font(base_font: QFont) -> QFont:
    """Scale *base_font* slightly down for compact video-overlay legends."""
    font = QFont(base_font)
    if font.pointSizeF() > 0:
        font.setPointSizeF(max(7.5, font.pointSizeF() * 0.9))
    elif font.pixelSize() > 0:
        font.setPixelSize(max(10, round(font.pixelSize() * 0.9)))
    return font


def _fit_legend_column(
    col_left: int,
    width: int,
    height: int,
    widget_height: int,
    margin: int,
    chrome: Sequence[QRectF],
) -> int | None:
    """Return a non-overlapping top y in `[col_left, col_left + width]`, or None."""
    col_right = col_left + width
    top = margin
    bottom_limit = widget_height - margin
    for rect in chrome:
        if not rect.isValid() or rect.right() <= col_left or rect.left() >= col_right:
            continue
        if rect.top() <= margin + 4:
            top = max(top, int(np.ceil(rect.bottom())) + 3)
        else:
            bottom_limit = min(bottom_limit, int(np.floor(rect.top())) - 3)
    return top if top + height <= bottom_limit else None


def layout_overlay_legend(
    base_font: QFont,
    entries: Sequence[LegendEntry],
    widget_width: int,
    widget_height: int,
    chrome: Sequence[QRectF] = (),
    *,
    picture_bounds: QRectF | None = None,
    snapshot_mode: bool = False,
) -> LegendLayout | None:
    """Place the overlay legend below top-left chrome, clear of zoom and view readouts."""
    if not entries or widget_width < 64 or widget_height < 48:
        return None
    normalized: list[tuple[str, tuple[int, int, int], str]] = [
        (item[0], item[1], item[2] if len(item) == 3 else "dot") for item in entries
    ]
    font = _legend_font(base_font)
    metrics = QFontMetrics(font)

    margin = 8
    swatch_w = 16 if any(kind != "dot" for _, _, kind in normalized) else _LEGEND_DOT
    row_h = max(metrics.height(), _LEGEND_DOT)
    height = _LEGEND_PAD_Y * 2 + row_h * len(normalized) + _LEGEND_ROW_GAP * (len(normalized) - 1)
    max_box_w = max(56, widget_width - margin * 2)
    chrome_w = _LEGEND_PAD_X * 2 + swatch_w + _LEGEND_GAP_X
    max_text_w = max(20, max_box_w - chrome_w)
    rows = tuple(
        (metrics.elidedText(label, Qt.TextElideMode.ElideRight, max_text_w), color, kind)
        for label, color, kind in normalized
    )
    width = min(max_box_w, chrome_w + max(metrics.horizontalAdvance(lbl) for lbl, _, _ in rows))

    if snapshot_mode and picture_bounds is not None and picture_bounds.isValid():
        left = max(
            margin, min(round(picture_bounds.left()) + margin, widget_width - width - margin)
        )
        top = max(
            margin, min(round(picture_bounds.top()) + margin, widget_height - height - margin)
        )
        return LegendLayout(QRectF(left, top, width, height), rows, font, swatch_w, row_h)

    left = margin
    placed_top = _fit_legend_column(left, width, height, widget_height, margin, chrome)
    if placed_top is None:
        right_left = max(margin, widget_width - width - margin)
        placed_top = _fit_legend_column(right_left, width, height, widget_height, margin, chrome)
        if placed_top is not None:
            left = right_left
    if placed_top is None:
        return None
    return LegendLayout(QRectF(left, placed_top, width, height), rows, font, swatch_w, row_h)


def draw_overlay_legend(painter: QPainter, plan: LegendLayout) -> None:
    """Paint a pre-positioned overlay legend pill with dot or solid/dashed line swatches."""
    painter.save()
    painter.setFont(plan.font)
    metrics = painter.fontMetrics()
    rect = plan.rect
    painter.setPen(QPen(QColor(255, 255, 255, 28), 1.0))
    painter.setBrush(QColor(12, 14, 18, 178))
    painter.drawRoundedRect(rect, 5.0, 5.0)

    for idx, (label, color, kind) in enumerate(plan.rows):
        row_top = rect.top() + _LEGEND_PAD_Y + idx * (plan.row_height + _LEGEND_ROW_GAP)
        cy = row_top + plan.row_height * 0.5
        if kind == "dot":
            cx = rect.left() + _LEGEND_PAD_X + plan.swatch_width * 0.5
            painter.setPen(QPen(QColor(0, 0, 0, 180), 1.0))
            painter.setBrush(QColor(*color))
            painter.drawEllipse(QPointF(cx, cy), _LEGEND_DOT * 0.5, _LEGEND_DOT * 0.5)
        else:
            x1 = rect.left() + _LEGEND_PAD_X + 1.0
            x2 = rect.left() + _LEGEND_PAD_X + plan.swatch_width - 1.0
            painter.setBrush(Qt.BrushStyle.NoBrush)
            halo = QPen(QColor(0, 0, 0, 190), 3.4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
            stroke = QPen(QColor(*color, 240), 2.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
            if kind == "dashed_line":
                seg = min(5.0, (x2 - x1) * 0.36)
                for seg_a, seg_b in ((x1, x1 + seg), (x2 - seg, x2)):
                    painter.setPen(halo)
                    painter.drawLine(QPointF(seg_a, cy), QPointF(seg_b, cy))
                    painter.setPen(stroke)
                    painter.drawLine(QPointF(seg_a, cy), QPointF(seg_b, cy))
            else:
                painter.setPen(halo)
                painter.drawLine(QPointF(x1, cy), QPointF(x2, cy))
                painter.setPen(stroke)
                painter.drawLine(QPointF(x1, cy), QPointF(x2, cy))
        painter.setPen(QColor(242, 244, 248))
        tx = round(rect.left() + _LEGEND_PAD_X + plan.swatch_width + _LEGEND_GAP_X)
        ty = round(row_top + (plan.row_height - metrics.height()) * 0.5 + metrics.ascent())
        painter.drawText(tx, ty, label)
    painter.restore()
