"""Unit tests for core/interval_series.py (100% statement and branch coverage)."""

from __future__ import annotations

import numpy as np
import pytest

from avialsync.core.interval_series import sample_interval_grid, strictly_increasing_indices
from avialsync.core.pyramid import build_gap_mask


def test_strictly_increasing_indices_sorts_deduplicates_and_filters_nan() -> None:
    empty_t, empty_i = strictly_increasing_indices(np.array([np.nan, np.inf]))
    assert empty_t.size == 0 and empty_i.size == 0

    single_t, single_i = strictly_increasing_indices(np.array([2.5]))
    np.testing.assert_allclose(single_t, [2.5])
    np.testing.assert_array_equal(single_i, [0])

    # Out-of-order + duplicate 1.0 (must retain the later index 3 over index 0)
    raw = np.array([1.0, 3.0, np.nan, 1.0, 2.0])
    clean_t, clean_i = strictly_increasing_indices(raw)
    np.testing.assert_allclose(clean_t, [1.0, 2.0, 3.0])
    np.testing.assert_array_equal(clean_i, [3, 4, 1])


def test_sample_interval_grid_binary_and_subcell_preservation() -> None:
    assert sample_interval_grid(np.array([]), np.array([])) is None
    assert sample_interval_grid(np.array([np.nan]), np.array([1.0])) is None

    # Empty intervals with explicit span still produce a clean baseline grid
    empty_span = sample_interval_grid(
        np.array([]), np.array([]), span=(5.0, 6.0), target_rate_hz=10.0, baseline=-1.0
    )
    assert empty_span is not None
    t_empty, v_empty, r_empty = empty_span
    assert r_empty == pytest.approx(10.0)
    assert t_empty[0] == pytest.approx(5.0) and t_empty[-1] == pytest.approx(6.0)
    assert np.all(v_empty == -1.0)

    # Degenerate reversed/equal span auto-widens by one step; final sample clamps when overshooting
    deg_span = sample_interval_grid(
        np.array([2.0]), np.array([2.0]), span=(2.0, 2.0), target_rate_hz=10.0
    )
    assert deg_span is not None
    assert deg_span[0][-1] > deg_span[0][0]

    clamp_span = sample_interval_grid(
        np.array([0.1]), np.array([0.2]), span=(0.0, 0.25), target_rate_hz=10.0
    )
    assert clamp_span is not None
    assert clamp_span[0][-1] == pytest.approx(0.25)

    # Sub-cell 1 ms pulse on a 20 Hz (50 ms) grid still occupies 1 cell, with 0 fake gaps!
    starts = np.array([1.0, 5.001])
    stops = np.array([2.0, 5.002])
    res = sample_interval_grid(starts, stops, target_rate_hz=20.0)
    assert res is not None
    times, vals, rate = res
    assert rate == pytest.approx(20.0)
    assert np.count_nonzero(vals > 0.5) >= 21
    gaps = build_gap_mask(times)
    assert not np.any(gaps)

    # Zero-duration single-point interval (span == 0 when starts == stops)
    instant = sample_interval_grid(np.array([4.0]), np.array([3.0]), target_rate_hz=25.0)
    assert instant is not None
    assert np.count_nonzero(instant[1] > 0.5) == 1


def test_sample_interval_grid_valued_and_rate_capping() -> None:
    starts = np.array([0.0, 2.0, 100.0])
    stops = np.array([1.0, 3.0, 101.0])
    values = np.array([3.0, 7.0, 9.0])
    res = sample_interval_grid(
        starts,
        stops,
        values,
        span=(0.0, 10.0),
        target_rate_hz=10.0,
        max_samples=50,
        baseline=0.0,
    )
    assert res is not None
    times, grid_v, rate = res
    assert rate == pytest.approx(5.0)  # capped to 50 / 10.0
    assert grid_v[0] == pytest.approx(3.0)
    assert grid_v[int(np.searchsorted(times, 1.5))] == pytest.approx(0.0)
    assert grid_v[int(np.searchsorted(times, 2.2))] == pytest.approx(7.0)
    # Out-of-span interval at 100..101 s clips cleanly with i0 == i1 == count
    assert not np.any(grid_v == 9.0)


def test_sample_interval_grid_rejects_invalid_parameters() -> None:
    with pytest.raises(ValueError, match="target_rate_hz"):
        sample_interval_grid(np.array([0.0]), np.array([1.0]), target_rate_hz=0.0)
    with pytest.raises(ValueError, match="max_samples"):
        sample_interval_grid(np.array([0.0]), np.array([1.0]), max_samples=1)
