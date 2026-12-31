"""Uniform grid sampling and timestamp sanitization for interval and step time series.

Plotting decimation (:func:`avialsync.core.pyramid.build_gap_mask`) breaks lines
whenever consecutive samples sit further apart than ten times the median sample
spacing. Emitting sparse ``[t0 - eps, t0, t1 - eps, t1]`` square-wave edges
skews ``median(diff(t))`` to ``eps`` and shatters plateaus and baselines into
artificial ``NaN`` gaps. Sampling intervals onto a rate-capped uniform grid
preserves box edges, sub-cell short pulses, and genuine inter-recording gaps
alike for NWB ``TimeIntervals``, behavioral bouts, stimulus epochs, and plugins.
"""

from __future__ import annotations

import math

import numpy as np

#: Default maximum sample budget per interval grid (~32 MB of float64).
DEFAULT_MAX_GRID_SAMPLES = 4_000_000


def strictly_increasing_indices(times: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Filter non-finite timestamps, stable-sort, and retain the last sample on duplicates."""
    raw = np.asarray(times, dtype=np.float64).reshape(-1)
    finite_idx = np.flatnonzero(np.isfinite(raw))
    if finite_idx.size == 0:
        return np.empty(0, dtype=np.float64), np.empty(0, dtype=np.intp)
    clean = raw[finite_idx]
    if clean.size > 1 and bool(np.any(np.diff(clean) < 0.0)):
        order = np.argsort(clean, kind="mergesort")
        finite_idx = finite_idx[order]
        clean = clean[order]
    if clean.size > 1:
        keep = np.ones(clean.size, dtype=bool)
        keep[:-1] = np.diff(clean) > 0.0
        clean = clean[keep]
        finite_idx = finite_idx[keep]
    return np.ascontiguousarray(clean, dtype=np.float64), finite_idx


def sample_interval_grid(
    starts: np.ndarray,
    stops: np.ndarray,
    values: np.ndarray | None = None,
    *,
    span: tuple[float, float] | None = None,
    target_rate_hz: float = 25.0,
    max_samples: int = DEFAULT_MAX_GRID_SAMPLES,
    baseline: float = 0.0,
) -> tuple[np.ndarray, np.ndarray, float] | None:
    """Sample binary or valued intervals onto a uniform ``(times, grid_values, rate_hz)`` grid.

    Every interval ``[start, stop]`` occupies at least one grid cell so pulses
    shorter than ``1 / rate_hz`` remain visible even when long recordings
    coarsen ``rate_hz`` to honour *max_samples*.
    """
    if target_rate_hz <= 0.0 or max_samples < 2:
        raise ValueError("target_rate_hz must be > 0 and max_samples must be >= 2.")
    s0 = np.asarray(starts, dtype=np.float64).reshape(-1)
    s1 = np.asarray(stops, dtype=np.float64).reshape(-1)
    n = min(s0.size, s1.size)
    if values is not None:
        vals = np.asarray(values, dtype=np.float64).reshape(-1)
        n = min(n, vals.size)
        vals = vals[:n]
    else:
        vals = None
    s0, s1 = s0[:n], s1[:n]

    valid = np.isfinite(s0)
    if vals is not None:
        valid &= np.isfinite(vals)
    s0 = s0[valid]
    s1 = s1[valid]
    if vals is not None:
        vals = vals[valid]

    if s0.size == 0 and span is None:
        return None
    if s0.size > 0:
        s1 = np.where(np.isfinite(s1) & (s1 >= s0), s1, s0)

    low, high = _resolve_grid_bounds(s0, s1, span, target_rate_hz)
    duration = max(high - low, 0.0)
    rate = (
        float(target_rate_hz)
        if duration == 0.0
        else min(float(target_rate_hz), float(max_samples) / duration)
    )
    step = 1.0 / rate
    if span is None:
        origin = low - step
        count = int(math.ceil((high - origin) / step)) + 2
    else:
        origin = low
        count = max(2, int(math.ceil((high - origin) / step)) + 1)
    times = np.ascontiguousarray(origin + np.arange(count, dtype=np.float64) * step)
    if span is not None and times[-1] > high and count > 2:
        times[-1] = high

    if s0.size == 0:
        return times, np.full(count, baseline, dtype=np.float64), rate

    first = np.floor((s0 - origin) / step).astype(np.int64)
    last = np.maximum(first + 1, np.ceil((s1 - origin) / step).astype(np.int64))
    np.clip(first, 0, count, out=first)
    np.clip(last, 0, count, out=last)

    if vals is None:
        marks = np.zeros(count + 1, dtype=np.int64)
        np.add.at(marks, first, 1)
        np.add.at(marks, last, -1)
        active = np.cumsum(marks[:count]) > 0
        out = np.where(active, 1.0, float(baseline)).astype(np.float64)
        return times, out, rate

    out = np.full(count, float(baseline), dtype=np.float64)
    for i0, i1, v in zip(first.tolist(), last.tolist(), vals.tolist(), strict=True):
        if i1 > i0:
            out[i0:i1] = v
    return times, out, rate


def _resolve_grid_bounds(
    starts: np.ndarray,
    stops: np.ndarray,
    span: tuple[float, float] | None,
    target_rate_hz: float,
) -> tuple[float, float]:
    if span is not None:
        lo, hi = float(span[0]), float(span[1])
        if hi <= lo:
            hi = lo + (1.0 / target_rate_hz)
        return lo, hi
    return float(np.min(starts)), float(np.max(stops))
