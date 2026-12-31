"""Shared-clock HDF5 chunk and 25 Hz step-grid readers for zebrafish behavior traces."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import h5py
import numpy as np

from avialsync.core.interval_series import strictly_increasing_indices
from avialsync.core.session_time import ABSOLUTE_EPOCH_FLOOR
from avialsync.loaders.zebrafish_format import (
    decode_h5_str_list,
    extract_bout_intervals,
    group_raw_time_span,
    paint_interval_grid,
    read_pandas_block_column,
)

CHUNK_ROWS = 262_144
STEP_GRID_HZ = 25.0


def rebase_times(times: np.ndarray, start_off: float, origin: Any) -> np.ndarray:
    """Place raw or trial-relative timestamps onto the session part's timeline."""
    if times.size == 0:
        return times
    if origin is None:
        return np.ascontiguousarray(times + start_off, dtype=np.float64) if start_off else times
    orig_f = float(origin)
    sample_med = float(np.median(times[: min(64, times.size)]))
    if orig_f >= ABSOLUTE_EPOCH_FLOOR and sample_med < ABSOLUTE_EPOCH_FLOOR:
        return np.ascontiguousarray(start_off + times, dtype=np.float64)
    return np.ascontiguousarray(start_off + (times - orig_f), dtype=np.float64)


def read_fish_group_chunks(
    m_grp: Any,
    fish: str,
    col_by_ch: dict[str, str],
    start_off: float,
    origin: Any,
    last_t: float,
) -> Iterator[dict[str, tuple[np.ndarray, np.ndarray]]]:
    """Read all requested columns for *fish* in one pass per chunk."""
    ds = (
        m_grp.get(f"raw_data/{fish}/freely_swimming_tracking_data")
        if isinstance(m_grp, h5py.Group)
        else None
    )
    if not isinstance(ds, h5py.Dataset) or ds.shape[0] == 0:
        return
    cols = decode_h5_str_list(ds.attrs.get("column_names"))
    t_idx = cols.index("time") if "time" in cols else 0
    ch_indices = {ch: cols.index(col) for ch, col in col_by_ch.items() if col in cols}
    if not ch_indices:
        return
    needed = sorted({t_idx, *ch_indices.values()})
    for r0 in range(0, int(ds.shape[0]), CHUNK_ROWS):
        r1 = min(int(ds.shape[0]), r0 + CHUNK_ROWS)
        cols_read = {c_i: np.asarray(ds[r0:r1, c_i], dtype=np.float64) for c_i in needed}
        clean_t, idx = strictly_increasing_indices(cols_read[t_idx])
        if clean_t.size == 0:
            continue
        rebased = rebase_times(clean_t, start_off, origin)
        keep = rebased > last_t
        if not np.any(keep):
            continue
        shared_t = np.ascontiguousarray(rebased[keep], dtype=np.float64)
        sel = idx[keep]
        last_t = float(shared_t[-1])
        nan_fill = np.full(shared_t.size, np.nan, dtype=np.float64)
        yield {
            ch: (
                shared_t,
                np.ascontiguousarray(cols_read[ch_indices[ch]][sel], dtype=np.float64)
                if ch in ch_indices
                else nan_fill,
            )
            for ch in col_by_ch
        }


def read_tail_group_chunks(
    m_grp: Any,
    p_grp: Any,
    col_by_ch: dict[str, str],
    start_off: float,
    origin: Any,
    last_t: float,
) -> Iterator[dict[str, tuple[np.ndarray, np.ndarray]]]:
    """Read 300 Hz tail traces sequentially by column without cross-column seek thrashing."""
    raw_ds = (
        m_grp.get("raw_data/fish00/tail_tracking_data") if isinstance(m_grp, h5py.Group) else None
    )
    if isinstance(raw_ds, h5py.Dataset) and raw_ds.shape[0] > 0:
        cols = decode_h5_str_list(raw_ds.attrs.get("column_names"))
        ch_indices = {ch: cols.index(col) for ch, col in col_by_ch.items() if col in cols}
        if ch_indices:
            t_idx = cols.index("time") if "time" in cols else 0
            raw_t = np.asarray(raw_ds[:, t_idx], dtype=np.float64)
            clean_t, idx = strictly_increasing_indices(raw_t)
            rebased = rebase_times(clean_t, start_off, origin)
            keep = rebased > last_t
            if not np.any(keep):
                return
            shared_all = np.ascontiguousarray(rebased[keep], dtype=np.float64)
            sel = idx[keep]
            loaded = {
                ch: np.asarray(raw_ds[:, c_idx], dtype=np.float64)[sel]
                for ch, c_idx in ch_indices.items()
            }
            yield from _slice_shared_columns(shared_all, col_by_ch, loaded)
            return
    pd_grp = p_grp.get("all_tail_data_pandas") if isinstance(p_grp, h5py.Group) else None
    if not isinstance(pd_grp, h5py.Group):
        return
    t_col = read_pandas_block_column(pd_grp, "time_absolute")
    if t_col is None:
        t_col = read_pandas_block_column(pd_grp, "time")
    if t_col is None or t_col.size == 0:
        return
    is_sorted = bool(t_col.size <= 1 or np.all(np.diff(t_col) >= 0))
    order = None if is_sorted else np.argsort(t_col, kind="mergesort")
    sorted_t = t_col if order is None else t_col[order]
    clean_t, idx = strictly_increasing_indices(sorted_t)
    rebased = rebase_times(clean_t, start_off, origin)
    keep = rebased > last_t
    if not np.any(keep):
        return
    shared_all = np.ascontiguousarray(rebased[keep], dtype=np.float64)
    sel = idx[keep] if order is None else order[idx[keep]]
    loaded_pd: dict[str, np.ndarray] = {}
    for ch, col_name in col_by_ch.items():
        v_col = read_pandas_block_column(pd_grp, col_name)
        if v_col is not None and v_col.size == t_col.size:
            loaded_pd[ch] = v_col[sel]
    if loaded_pd:
        yield from _slice_shared_columns(shared_all, col_by_ch, loaded_pd)


def _slice_shared_columns(
    shared_t: np.ndarray,
    col_by_ch: dict[str, str],
    loaded: dict[str, np.ndarray],
) -> Iterator[dict[str, tuple[np.ndarray, np.ndarray]]]:
    for r0 in range(0, int(shared_t.size), CHUNK_ROWS):
        r1 = min(int(shared_t.size), r0 + CHUNK_ROWS)
        t_slice = np.ascontiguousarray(shared_t[r0:r1], dtype=np.float64)
        nan_fill = np.full(t_slice.size, np.nan, dtype=np.float64)
        yield {
            ch: (
                t_slice,
                np.ascontiguousarray(loaded[ch][r0:r1], dtype=np.float64)
                if ch in loaded
                else nan_fill,
            )
            for ch in col_by_ch
        }


def build_shared_grid_chunk(
    m_grp: Any,
    p_grp: Any,
    specs: dict[str, dict[str, Any]],
    start_off: float,
    origin: Any,
    last_t: float,
) -> dict[str, tuple[np.ndarray, np.ndarray]] | None:
    """Paint all stimulus and swim-bout channels onto one shared 25 Hz time grid."""
    stim_ds = None
    if isinstance(m_grp, h5py.Group) and "raw_data/stimulus_information" in m_grp:
        stim_ds = m_grp["raw_data/stimulus_information"]
    elif isinstance(p_grp, h5py.Group) and "preprocessed_data/stimulus_information" in p_grp:
        stim_ds = p_grp["preprocessed_data/stimulus_information"]
    stim_arr = (
        np.asarray(stim_ds[:, :3], dtype=np.float64)
        if (isinstance(stim_ds, h5py.Dataset) and stim_ds.shape[0] > 0)
        else None
    )
    bout_cache: dict[str, np.ndarray | None] = {}
    for spec in specs.values():
        if spec["kind"] in ("bout_active", "bout_metric"):
            mcol = str(spec.get("column", ""))
            if mcol not in bout_cache:
                bout_cache[mcol] = extract_bout_intervals(m_grp, p_grp, mcol)
    if stim_arr is None and not any(b is not None and b.shape[0] > 0 for b in bout_cache.values()):
        return None
    span = _unified_grid_span(group_raw_time_span(m_grp, p_grp), stim_arr, bout_cache)
    if span is None:
        return None
    empty_iv = np.empty((0, 3), dtype=np.float64)
    shared_t: np.ndarray | None = None
    keep: np.ndarray | None = None
    values_by_ch: dict[str, np.ndarray] = {}
    for ch, spec in specs.items():
        kind = spec["kind"]
        baseline = -1.0 if kind == "stim_index" else 0.0
        iv = _intervals_for_grid_spec(kind, spec, stim_arr, bout_cache, empty_iv)
        painted = paint_interval_grid(iv, baseline=baseline, span=span, rate_hz=STEP_GRID_HZ)
        if painted is None:
            return None
        if shared_t is None:
            rebased = rebase_times(painted[0], start_off, origin)
            keep = rebased > last_t
            if not np.any(keep):
                return None
            shared_t = np.ascontiguousarray(rebased[keep], dtype=np.float64)
        assert keep is not None
        values_by_ch[ch] = np.ascontiguousarray(painted[1][keep], dtype=np.float64)
    assert shared_t is not None
    return {ch: (shared_t, values_by_ch[ch]) for ch in specs}


def _unified_grid_span(
    base_span: tuple[float, float] | None,
    stim_arr: np.ndarray | None,
    bout_cache: dict[str, np.ndarray | None],
) -> tuple[float, float] | None:
    mins: list[float] = []
    maxs: list[float] = []
    if base_span is not None and np.isfinite(base_span[0]) and np.isfinite(base_span[1]):
        mins.append(base_span[0])
        maxs.append(base_span[1])
    for arr in (stim_arr, *bout_cache.values()):
        if arr is not None and arr.ndim == 2 and arr.shape[0] > 0:
            fin = np.isfinite(arr[:, 0]) & np.isfinite(arr[:, 1]) & (arr[:, 1] >= arr[:, 0])
            if np.any(fin):
                mins.append(float(np.min(arr[fin, 0])))
                maxs.append(float(np.max(arr[fin, 1])))
    if not mins:
        return None
    lo, hi = min(mins), max(maxs)
    return (lo, hi if hi > lo else lo + 1.0 / STEP_GRID_HZ)


def _intervals_for_grid_spec(
    kind: str,
    spec: dict[str, Any],
    stim_arr: np.ndarray | None,
    bout_cache: dict[str, np.ndarray | None],
    empty_iv: np.ndarray,
) -> np.ndarray:
    if kind == "stim_index":
        return stim_arr if stim_arr is not None else empty_iv
    if kind == "stim_gate":
        if stim_arr is None:
            return empty_iv
        iv = stim_arr.copy()
        iv[:, 2] = np.where(np.round(stim_arr[:, 2]) == int(spec.get("stim_index", -1)), 1.0, 0.0)
        return iv
    b_arr = bout_cache.get(str(spec.get("column", "")))
    if b_arr is None or b_arr.shape[0] == 0:
        return empty_iv
    if kind == "bout_active":
        iv = b_arr.copy()
        iv[:, 2] = 1.0
        return iv
    return b_arr
