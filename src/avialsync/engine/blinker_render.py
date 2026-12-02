"""Shared stimulus TTL blinker evaluation and circle rendering for video and exports."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

import numpy as np
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QBrush, QColor, QPainter, QPen

from avialsync.engine.export_worker import ReaderReference, _close_reader

__all__ = [
    "GridBlinker",
    "active_grid_blinker_colors",
    "draw_blinker_circles",
    "is_ttl_active",
    "open_blinker_readers",
    "sample_reader_active",
]


@dataclass(frozen=True)
class GridBlinker:
    """Worker-safe stimulus TTL blinker specification for one exported camera row."""

    reference: ReaderReference
    color: tuple[int, int, int]
    threshold: float = 0.5
    active_low: bool = False


def is_ttl_active(value: float, threshold: float = 0.5, *, active_low: bool = False) -> bool:
    """Return whether scalar sample *value* is in the active TTL state."""
    if not np.isfinite(value):
        return False
    return bool(value <= threshold) if active_low else bool(value >= threshold)


def sample_reader_active(
    reader: Any,
    t_master: float,
    threshold: float = 0.5,
    *,
    active_low: bool = False,
) -> bool:
    """Return whether *reader* holds an active TTL sample at master time *t_master*."""
    try:
        available = getattr(reader, "available_sample_at", None)
        if callable(available):
            sample = cast(tuple[int, float] | None, available(t_master))
        else:
            sample_at = getattr(reader, "sample_at", None)
            sample = (
                cast(tuple[int, float] | None, sample_at(t_master)) if callable(sample_at) else None
            )
    except (OSError, ValueError):
        return False
    if sample is None:
        return False
    return is_ttl_active(float(sample[1]), threshold, active_low=active_low)


def open_blinker_readers(videos: Sequence[Any], stack: ExitStack) -> dict[tuple[Path, str], Any]:
    """Open each unique :class:`GridBlinker` reader once on the calling worker thread."""
    opened: dict[tuple[Path, str], Any] = {}
    for row in videos:
        for blinker in getattr(row, "blinkers", ()):
            key = (blinker.reference.cache_dir, blinker.reference.channel_id)
            if key not in opened:
                reader = blinker.reference.open()
                stack.callback(_close_reader, reader)
                opened[key] = reader
    return opened


def active_grid_blinker_colors(
    blinkers: Sequence[GridBlinker],
    readers: Mapping[tuple[Path, str], Any],
    t_master: float,
) -> list[tuple[int, int, int]]:
    """Return the RGB colours of all *blinkers* active at *t_master*."""
    active: list[tuple[int, int, int]] = []
    for blinker in blinkers:
        reader = readers.get((blinker.reference.cache_dir, blinker.reference.channel_id))
        if reader is not None and sample_reader_active(
            reader,
            t_master,
            blinker.threshold,
            active_low=blinker.active_low,
        ):
            active.append(blinker.color)
    return active


def draw_blinker_circles(
    painter: QPainter,
    colors: Sequence[tuple[int, int, int]],
    top_left: QPointF,
    diameter: float,
) -> QRectF:
    """Paint publication-style channel-coloured indicator circle(s) at *top_left*.

    Each active stimulus channel renders as a crisp anti-aliased solid disc in
    its exact trace RGB colour, framed by a subtle dark outer halo so it stays
    legible over both dark and bright footage.
    """
    if not colors or diameter <= 0.0:
        return QRectF()
    radius = diameter / 2.0
    gap = max(4.0, round(diameter * 0.35))
    painter.save()
    try:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        halo_pen = QPen(QColor(255, 255, 255, 135), 1.0)
        halo_brush = QBrush(QColor(0, 0, 0, 190))
        for idx, (red, green, blue) in enumerate(colors):
            cx = top_left.x() + radius + idx * (diameter + gap)
            cy = top_left.y() + radius
            painter.setPen(halo_pen)
            painter.setBrush(halo_brush)
            painter.drawEllipse(
                QRectF(cx - radius - 1.5, cy - radius - 1.5, diameter + 3.0, diameter + 3.0)
            )
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QBrush(QColor(int(red), int(green), int(blue))))
            painter.drawEllipse(QRectF(cx - radius, cy - radius, diameter, diameter))
    finally:
        painter.restore()
    total_w = len(colors) * diameter + max(0, len(colors) - 1) * gap
    return QRectF(top_left.x() - 2.0, top_left.y() - 2.0, total_w + 4.0, diameter + 4.0)
