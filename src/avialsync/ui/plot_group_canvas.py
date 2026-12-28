"""Signal-grouped band partitioning and rendering for PlotModeCanvas."""

from __future__ import annotations

import html
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QPalette

from avialsync.ui.channel_tree import channel_tree_paths
from avialsync.ui.i18n import tr
from avialsync.ui.plot_row import ChannelPlot
from avialsync.ui.plot_sweep import SweepCurveItem
from avialsync.ui.theme import plot_colors, trace_color

#: Maximum channels drawn as overlaid traces inside one signal-group band;
#: denser groups (e.g. 16-200 ROIs or 32 electrodes) render as a Viridis raster.
GROUP_OVERLAY_LIMIT = 8

_PEN_STYLES = (
    Qt.PenStyle.SolidLine,
    Qt.PenStyle.DashLine,
    Qt.PenStyle.DotLine,
    Qt.PenStyle.DashDotLine,
)


@dataclass(frozen=True)
class SignalGroupBand:
    """One coherent signal band sharing source, hierarchy group, and physical unit."""

    source_id: str
    title: str
    unit: str
    channels: tuple[ChannelPlot, ...]
    leaves: tuple[str, ...]


def build_signal_group_bands(all_channels: list[ChannelPlot]) -> list[SignalGroupBand]:
    """Partition visible *all_channels* into coherent per-group plot bands."""
    paths_by_source: dict[str, dict[str, list[str]]] = {}
    names_by_source: dict[str, list[str]] = {}
    for ch in all_channels:
        names_by_source.setdefault(ch.reader.source_id, []).append(ch.name)
    for src, names in names_by_source.items():
        paths_by_source[src] = channel_tree_paths(names)

    visible = [ch for ch in all_channels if ch.visible]
    if not visible:
        return []

    buckets: dict[tuple[str, str, str], list[tuple[ChannelPlot, list[str]]]] = {}
    raw_titles: dict[tuple[str, str, str], str] = {}
    for ch in visible:
        src = ch.reader.source_id
        parts = paths_by_source.get(src, {}).get(ch.name, [ch.name])
        if len(parts) > 1:
            group_key = "/".join(parts[:-1])
            title = parts[-2] if len(parts) == 2 else f"{parts[-3]} · {parts[-2]}"
        else:
            group_key = f"__solo__:{ch.name}"
            title = parts[0]
        bkey = (src, group_key, ch.unit)
        buckets.setdefault(bkey, []).append((ch, parts))
        raw_titles[bkey] = title

    title_sources: dict[str, set[str]] = {}
    for (src, _gk, _unit), title in raw_titles.items():
        title_sources.setdefault(title, set()).add(src)

    bands: list[SignalGroupBand] = []
    for bkey, entries in buckets.items():
        src, _gk, unit = bkey
        title = raw_titles[bkey]
        if len(title_sources.get(title, ())) > 1 and src:
            title = f"{title} · {Path(src).stem}"
        bands.append(
            SignalGroupBand(
                source_id=src,
                title=title,
                unit=unit,
                channels=tuple(ch for ch, _ in entries),
                leaves=tuple(parts[-1] for _, parts in entries),
            )
        )
    return bands


def _sample_channel_onto_grid(
    x_arr: np.ndarray, y_arr: np.ndarray, grid_x: np.ndarray
) -> np.ndarray:
    """Sample one channel onto *grid_x*, collapsing pyramid envelopes and leaving gaps NaN."""
    sampled = np.full(len(grid_x), np.nan, dtype=np.float64)
    finite = np.isfinite(x_arr) & np.isfinite(y_arr)
    if not np.any(finite):
        return sampled
    # Split wherever NaN gap separators break the curve so gaps stay uninterpolated.
    edges = np.flatnonzero(np.diff(np.concatenate(([False], finite, [False]))))
    bin_half = 0.5 * (grid_x[1] - grid_x[0]) if len(grid_x) > 1 else 0.5
    for start, stop in edges.reshape(-1, 2):
        seg_x = x_arr[start:stop]
        seg_y = y_arr[start:stop]
        if len(seg_x) > 1 and not bool(np.all(seg_x[1:] >= seg_x[:-1])):
            order = np.argsort(seg_x, kind="mergesort")
            seg_x = seg_x[order]
            seg_y = seg_y[order]
        unique_x, inv = np.unique(seg_x, return_inverse=True)
        if len(unique_x) != len(seg_x):
            counts = np.bincount(inv)
            mean_y = np.bincount(inv, weights=seg_y) / np.maximum(counts, 1)
        else:
            mean_y = seg_y
        if len(unique_x) == 1:
            near = np.abs(grid_x - unique_x[0]) <= bin_half
            sampled[near] = mean_y[0]
            continue
        in_span = (grid_x >= unique_x[0]) & (grid_x <= unique_x[-1])
        if np.any(in_span):
            sampled[in_span] = np.interp(grid_x[in_span], unique_x, mean_y)
    return sampled


def populate_heatmap_item(
    plot_item: Any,
    channels: tuple[ChannelPlot, ...] | list[ChannelPlot],
    labels: tuple[str, ...] | list[str],
    window_duration: float,
    heatmap_lut: np.ndarray,
    *,
    percentile_clip: bool = True,
) -> pg.ImageItem:
    """Render *channels* as a row-normalized 2D Viridis carpet on *plot_item*."""
    n_rows = len(channels)
    n_bins = 256
    dur = max(window_duration, 1e-6)
    grid_x = np.linspace(0.0, dur, n_bins)
    use_transparent_zero = heatmap_lut.ndim == 2 and heatmap_lut.shape == (256, 4)
    matrix = np.zeros((n_bins, n_rows), dtype=np.uint8 if use_transparent_zero else np.float32)
    sampled_rows = np.full((n_rows, n_bins), np.nan, dtype=float)
    valid_row_mask = np.zeros(n_rows, dtype=bool)

    for row_idx, ch in enumerate(channels):
        xs, ys = ch.curve.getData()
        if xs is None or ys is None or len(xs) < 1:
            continue
        x_arr = np.asarray(xs, dtype=np.float64)
        y_arr = np.asarray(ys, dtype=np.float64)
        sampled = _sample_channel_onto_grid(x_arr, y_arr, grid_x)
        if np.any(np.isfinite(sampled)):
            sampled_rows[row_idx] = sampled
            valid_row_mask[row_idx] = True

    if np.any(valid_row_mask):
        active = sampled_rows[valid_row_mask]
        if percentile_clip:
            lo, hi = np.nanpercentile(active, (2.0, 98.0), axis=1)
        else:
            lo, hi = np.nanmin(active, axis=1), np.nanmax(active, axis=1)
        denom = np.where(hi > lo + 1e-12, hi - lo, 1.0)
        normed = np.clip((active - lo[:, None]) / denom[:, None], 0.0, 1.0)
        dest_cols = (n_rows - 1) - np.flatnonzero(valid_row_mask)
        if use_transparent_zero:
            encoded = np.zeros(normed.shape, dtype=np.uint8)
            finite_mask = np.isfinite(active)
            encoded[finite_mask] = 1 + np.round(normed[finite_mask] * 254.0).astype(np.uint8)
            matrix[:, dest_cols] = encoded.T
        else:
            matrix[:, dest_cols] = np.nan_to_num(normed, nan=0.0).T.astype(np.float32)

    img = pg.ImageItem(matrix)
    img.setLookupTable(heatmap_lut)
    img.setLevels([0, 255] if use_transparent_zero else [0.0, 1.0])
    img.setRect(QRectF(0.0, 0.0, dur, float(n_rows)))
    img.setZValue(1)
    plot_item.addItem(img)
    plot_item.setYRange(0.0, float(n_rows), padding=0)

    max_ticks = 6 if n_rows <= 24 else 8
    step = max(1, (n_rows + max_ticks - 1) // max_ticks)
    ticks = [
        (
            float(n_rows - 1 - i) + 0.5,
            labels[i] if len(labels[i]) <= 16 else f"…{labels[i][-15:]}",
        )
        for i in range(0, n_rows, step)
    ]
    plot_item.getAxis("left").setTicks([ticks])
    return img


def render_group_band(
    plot_item: Any,
    band: SignalGroupBand,
    window_duration: float,
    palette: QPalette,
    heatmap_lut: np.ndarray,
    *,
    reveal: bool,
    phase: float,
    percentile_clip: bool = True,
) -> tuple[list[SweepCurveItem], pg.ImageItem | None, pg.LegendItem | None]:
    """Populate *plot_item* for one *band* as overlaid traces or a dense raster."""
    curves: list[SweepCurveItem] = []
    legend: pg.LegendItem | None = None
    n_ch = len(band.channels)

    if n_ch > GROUP_OVERLAY_LIMIT:
        plot_item.showGrid(x=False, y=False)
        meta = tr("{count} ch").format(count=n_ch)
        if band.unit:
            meta = f"{meta} · {band.unit}"
        gutter = f"{html.escape(band.title)}<br/>({html.escape(meta)})"
        plot_item.getAxis("left").setLabel(gutter)
        img = populate_heatmap_item(
            plot_item,
            band.channels,
            band.leaves,
            window_duration,
            heatmap_lut,
            percentile_clip=percentile_clip,
        )
        return curves, img, None

    plot_item.showGrid(x=True, y=True, alpha=plot_colors(palette).grid_alpha)
    gutter_lines = [html.escape(band.title)]
    if band.unit:
        gutter_lines.append(html.escape(f"({band.unit})"))
    plot_item.getAxis("left").setLabel("<br/>".join(gutter_lines))

    if n_ch > 1:
        legend = plot_item.addLegend(offset=(-10, 8))
    y_min = float("inf")
    y_max = float("-inf")
    for idx, (ch, leaf) in enumerate(zip(band.channels, band.leaves, strict=True)):
        xs, ys = ch.curve.getData()
        style = _PEN_STYLES[(idx // 6) % len(_PEN_STYLES)] if n_ch > 1 else Qt.PenStyle.SolidLine
        pen = pg.mkPen(color=trace_color(palette, ch.color_index), width=1.4, style=style)
        curve = SweepCurveItem(pen=pen, connect="finite", name=leaf)
        curve.set_reveal_enabled(reveal)
        curve.set_sweep_position(phase)
        if xs is not None and ys is not None and len(xs) > 0:
            curve.setData(xs, ys)
            finite = np.asarray(ys)[np.isfinite(ys)]
            if len(finite):
                y_min = min(y_min, float(finite.min()))
                y_max = max(y_max, float(finite.max()))
        plot_item.addItem(curve)
        curves.append(curve)
        if legend is not None:
            legend.addItem(curve, html.escape(leaf))

    if np.isfinite(y_min) and np.isfinite(y_max):
        pad = max(1e-3, (y_max - y_min) * 0.08) if not np.isclose(y_min, y_max) else 1.0
        plot_item.setYRange(y_min - pad, y_max + pad, padding=0)
    else:
        plot_item.setYRange(-1.0, 1.0, padding=0)
    return curves, None, legend
