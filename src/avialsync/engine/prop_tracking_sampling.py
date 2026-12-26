"""Master-time scalar and quaternion sensor sampling helpers for prop tracking jobs."""

from __future__ import annotations

from typing import Any

import numpy as np

from avialsync.core.timeline import TimeMap
from avialsync.engine.export_worker import ReaderReference, _close_reader

__all__ = [
    "_ULP_SLACK_S",
    "_interpolate_column",
    "_sample_quaternion_series",
    "_sample_scalar_series",
    "_slerp_column_set",
    "_slerp_rows",
    "_to_master_bounded",
    "_to_source_bounded",
]

#: Float64 round-trip slack matching MappedChannelReader.available_sample_at.
_ULP_SLACK_S = 5e-7


def _to_master_bounded(time_map: TimeMap, source_times: np.ndarray) -> np.ndarray:
    """Map source timestamps to master time, masking out-of-coverage exact-mapping samples."""
    src = np.asarray(source_times, dtype=np.float64)
    mapped = np.array(time_map.to_master_array(src), dtype=np.float64, copy=True)
    invalid = ~np.isfinite(src)
    if time_map.has_exact_mapping and time_map._exact_source is not None:
        ex_src = time_map._exact_source
        invalid |= (src < float(ex_src[0]) - _ULP_SLACK_S) | (
            src > float(ex_src[-1]) + _ULP_SLACK_S
        )
    mapped[invalid] = np.nan
    return mapped


def _to_source_bounded(time_map: TimeMap, master_times: np.ndarray) -> np.ndarray:
    """Map master timestamps to source time, masking out-of-coverage exact-mapping samples."""
    master = np.asarray(master_times, dtype=np.float64)
    mapped = np.array(time_map.to_source_array(master), dtype=np.float64, copy=True)
    invalid = ~np.isfinite(master)
    if time_map.has_exact_mapping and time_map._exact_master is not None:
        scale, shift = time_map._exact_adjustment()
        adjusted = master * scale + shift
        ex_m = time_map._exact_master
        invalid |= (adjusted < float(ex_m[0]) - _ULP_SLACK_S) | (
            adjusted > float(ex_m[-1]) + _ULP_SLACK_S
        )
    mapped[invalid] = np.nan
    return mapped


def _interpolate_column(
    t_col: Any,
    v_col: Any,
    g_col: np.ndarray,
    query_src: np.ndarray,
) -> np.ndarray:
    out = np.full(len(query_src), np.nan, dtype=np.float64)
    n = min(len(t_col), len(v_col), len(g_col))
    if n == 0 or len(query_src) == 0:
        return out
    t_col, v_col, g_col = t_col[:n], v_col[:n], g_col[:n]
    t0, t1 = float(t_col[0]), float(t_col[-1])
    finite_q = (
        np.isfinite(query_src) & (query_src >= t0 - _ULP_SLACK_S) & (query_src <= t1 + _ULP_SLACK_S)
    )
    if not np.any(finite_q):
        return out
    q = np.clip(query_src[finite_q], t0, t1)
    right = np.searchsorted(t_col, q, side="left")
    right_c = np.minimum(right, n - 1)
    left_raw = np.maximum(right - 1, 0)
    t_l_raw = np.asarray(t_col[left_raw], dtype=np.float64)
    t_r_raw = np.asarray(t_col[right_c], dtype=np.float64)
    exact_right = (right < n) & (np.abs(t_r_raw - q) <= _ULP_SLACK_S)
    exact_left = (~exact_right) & (np.abs(q - t_l_raw) <= _ULP_SLACK_S)
    exact = exact_right | exact_left
    exact_idx = np.where(exact_right, right_c, left_raw)
    left = np.where(exact, exact_idx, left_raw)
    right_eff = np.where(exact, exact_idx, right_c)

    t_l = np.asarray(t_col[left], dtype=np.float64)
    t_r = np.asarray(t_col[right_eff], dtype=np.float64)
    v_l = np.asarray(v_col[left], dtype=np.float64)
    v_r = np.asarray(v_col[right_eff], dtype=np.float64)
    gapped = (~exact) & np.asarray(g_col[left], dtype=bool)
    span = t_r - t_l
    alpha = np.where(span > 0.0, (q - t_l) / np.where(span > 0.0, span, 1.0), 0.0)
    blended = np.where(np.isfinite(v_r), v_l + alpha * (v_r - v_l), v_l)
    interp = np.where(exact, np.asarray(v_col[exact_idx], dtype=np.float64), blended)
    interp[gapped | (~np.isfinite(v_l)) | (~np.isfinite(interp))] = np.nan
    out[finite_q] = interp
    return out


def _sample_scalar_series(
    ref: ReaderReference,
    master_times: np.ndarray,
    reference_master_time: float | None,
) -> tuple[np.ndarray, float | None]:
    reader = ref.open()
    try:
        t_col, v_col, g_col = reader.source_reader.mapped_columns()
        q_src = _to_source_bounded(reader.time_map, master_times)
        samples = _interpolate_column(t_col, v_col, g_col, q_src)
        ref_val: float | None = None
        if reference_master_time is not None and np.isfinite(reference_master_time):
            ref_q = _to_source_bounded(
                reader.time_map, np.array([reference_master_time], dtype=np.float64)
            )
            r_arr = _interpolate_column(t_col, v_col, g_col, ref_q)
            if np.isfinite(r_arr[0]):
                ref_val = float(r_arr[0])
        return samples, ref_val
    finally:
        _close_reader(reader)


def _slerp_rows(q0: np.ndarray, q1: np.ndarray, alpha: np.ndarray) -> np.ndarray:
    n0 = q0 / np.maximum(np.linalg.norm(q0, axis=1, keepdims=True), 1e-12)
    n1 = q1 / np.maximum(np.linalg.norm(q1, axis=1, keepdims=True), 1e-12)
    dots = np.sum(n0 * n1, axis=1)
    flip = dots < 0.0
    n1[flip] = -n1[flip]
    dots = np.clip(np.abs(dots), 0.0, 1.0)
    close = dots > 1.0 - 1e-7
    theta = np.arccos(dots)
    sin_t = np.where(close, 1.0, np.sin(theta))
    w0 = np.where(close, 1.0 - alpha, np.sin((1.0 - alpha) * theta) / sin_t)
    w1 = np.where(close, alpha, np.sin(alpha * theta) / sin_t)
    blended = w0[:, None] * n0 + w1[:, None] * n1
    normed = blended / np.maximum(np.linalg.norm(blended, axis=1, keepdims=True), 1e-12)
    return np.asarray(normed, dtype=np.float64)


def _sample_quaternion_series(
    refs: tuple[ReaderReference, ReaderReference, ReaderReference, ReaderReference],
    master_times: np.ndarray,
    reference_master_time: float | None,
) -> tuple[np.ndarray, tuple[float, float, float, float] | None]:
    readers = [r.open() for r in refs]
    try:
        cols = [r.source_reader.mapped_columns() for r in readers]
        t_col = cols[0][0]
        q_srcs = [_to_source_bounded(r.time_map, master_times) for r in readers]
        q_src = q_srcs[0].copy()
        for other_q in q_srcs[1:]:
            mismatch = (~np.isfinite(other_q)) | (np.abs(other_q - q_src) > _ULP_SLACK_S)
            q_src[mismatch] = np.nan
        samples = _slerp_column_set(t_col, cols, q_src)
        ref_quat: tuple[float, float, float, float] | None = None
        if reference_master_time is not None and np.isfinite(reference_master_time):
            ref_arr = np.array([reference_master_time], dtype=np.float64)
            ref_qs = [_to_source_bounded(r.time_map, ref_arr) for r in readers]
            ref_q = ref_qs[0].copy()
            for other_rq in ref_qs[1:]:
                if (not np.isfinite(other_rq[0])) or abs(
                    float(other_rq[0] - ref_q[0])
                ) > _ULP_SLACK_S:
                    ref_q[0] = np.nan
            r_mat = _slerp_column_set(t_col, cols, ref_q)
            if np.all(np.isfinite(r_mat[0])):
                ref_quat = (
                    float(r_mat[0, 0]),
                    float(r_mat[0, 1]),
                    float(r_mat[0, 2]),
                    float(r_mat[0, 3]),
                )
        return samples, ref_quat
    finally:
        for r in readers:
            _close_reader(r)


def _bracket_channel(
    col: tuple[Any, Any, np.ndarray],
    q_raw: np.ndarray,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Locate left/right bracketing timestamps, values, exact flags, and gaps for one channel."""
    t_c, v_c, g_c = col
    m = min(len(t_c), len(v_c), len(g_c))
    t_c, v_c, g_c = t_c[:m], v_c[:m], g_c[:m]
    q_c = np.clip(q_raw, float(t_c[0]), float(t_c[-1]))
    right = np.searchsorted(t_c, q_c, side="left")
    right_c = np.minimum(right, m - 1)
    left_raw = np.maximum(right - 1, 0)
    t_l_raw = np.asarray(t_c[left_raw], dtype=np.float64)
    t_r_raw = np.asarray(t_c[right_c], dtype=np.float64)
    exact_right = (right < m) & (np.abs(t_r_raw - q_c) <= _ULP_SLACK_S)
    exact_left = (~exact_right) & (np.abs(q_c - t_l_raw) <= _ULP_SLACK_S)
    exact = exact_right | exact_left
    exact_idx = np.where(exact_right, right_c, left_raw)
    left = np.where(exact, exact_idx, left_raw)
    right_eff = np.where(exact, exact_idx, right_c)
    tl = np.asarray(t_c[left], dtype=np.float64)
    tr = np.asarray(t_c[right_eff], dtype=np.float64)
    vl = np.asarray(v_c[left], dtype=np.float64)
    vr = np.asarray(v_c[right_eff], dtype=np.float64)
    gapped = (~exact) & np.asarray(g_c[left], dtype=bool)
    return tl, tr, vl, vr, exact, gapped


def _slerp_column_set(
    _t_col: Any,
    cols: list[tuple[Any, Any, np.ndarray]],
    query_src: np.ndarray,
) -> np.ndarray:
    """SLERP 4 quaternion channels onto *query_src*, requiring matching channel timestamps."""
    out = np.full((len(query_src), 4), np.nan, dtype=np.float64)
    if len(cols) != 4 or len(query_src) == 0:
        return out
    lengths = [min(len(c[0]), len(c[1]), len(c[2])) for c in cols]
    if any(length == 0 for length in lengths):
        return out
    t0 = max(float(c[0][0]) for c in cols)
    t1 = min(float(c[0][length - 1]) for c, length in zip(cols, lengths, strict=True))
    if t1 < t0 - _ULP_SLACK_S:
        return out
    ok_q = (
        np.isfinite(query_src) & (query_src >= t0 - _ULP_SLACK_S) & (query_src <= t1 + _ULP_SLACK_S)
    )
    if not np.any(ok_q):
        return out
    q_raw = query_src[ok_q]
    brackets = [_bracket_channel(col, q_raw) for col in cols]
    tl_0, tr_0, _vl_0, _vr_0, exact_0, _gap_0 = brackets[0]
    same_times = np.ones(len(q_raw), dtype=bool)
    gapped = np.zeros(len(q_raw), dtype=bool)
    for tl_k, tr_k, _vl_k, _vr_k, _ex_k, gap_k in brackets:
        same_times &= (np.abs(tl_k - tl_0) <= _ULP_SLACK_S) & (np.abs(tr_k - tr_0) <= _ULP_SLACK_S)
        gapped |= gap_k
    q_l = np.column_stack([b[2] for b in brackets])
    q_r = np.column_stack([b[3] for b in brackets])
    valid_rows = (
        same_times
        & (~gapped)
        & np.all(np.isfinite(q_l), axis=1)
        & np.all(np.isfinite(q_r), axis=1)
        & (np.linalg.norm(q_l, axis=1) >= 1e-12)
        & (np.linalg.norm(q_r, axis=1) >= 1e-12)
    )
    if np.any(valid_rows):
        q_valid = np.clip(q_raw[valid_rows], tl_0[valid_rows], tr_0[valid_rows])
        span = tr_0[valid_rows] - tl_0[valid_rows]
        alpha = np.where(
            span > 0.0, (q_valid - tl_0[valid_rows]) / np.where(span > 0.0, span, 1.0), 0.0
        )
        alpha = np.where(exact_0[valid_rows], 1.0, np.clip(alpha, 0.0, 1.0))
        sub_out = np.full((len(q_raw), 4), np.nan, dtype=np.float64)
        sub_out[valid_rows] = _slerp_rows(q_l[valid_rows], q_r[valid_rows], alpha)
        out[ok_q] = sub_out
    return out
