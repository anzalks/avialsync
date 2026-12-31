"""Unit tests for core/imaging_rois.py (100% statement and branch coverage)."""

from __future__ import annotations

import numpy as np
import pytest

from avialsync.core.imaging_rois import (
    extract_cropped_mask_rois,
    extract_label_mask_rois,
    paint_roi_values_on_lut,
    trace_mask_contour,
)


def test_trace_mask_contour_simplifies_rectangles_and_handles_empty_or_saddle() -> None:
    assert trace_mask_contour(np.zeros((6, 6), dtype=bool)) == ()
    assert trace_mask_contour(np.ones((4,), dtype=bool)) == ()

    rect = np.zeros((8, 10), dtype=bool)
    rect[2:5, 3:7] = True
    poly = trace_mask_contour(rect, offset_x=10.0, offset_y=20.0)
    assert len(poly) == 4
    xs = [pt[0] for pt in poly]
    ys = [pt[1] for pt in poly]
    assert min(xs) == pytest.approx(13.0) and max(xs) == pytest.approx(17.0)
    assert min(ys) == pytest.approx(22.0) and max(ys) == pytest.approx(25.0)

    # Diagonal kissing pixels (saddle corner) still yield a closed outer polygon
    saddle = np.zeros((4, 4), dtype=bool)
    saddle[1, 1] = True
    saddle[2, 2] = True
    saddle_poly = trace_mask_contour(saddle)
    assert len(saddle_poly) == 8

    # Two disconnected islands: retains the larger outer perimeter over a smaller second island
    islands = np.zeros((8, 8), dtype=bool)
    islands[0:4, 0:4] = True
    islands[6, 6] = True
    island_poly = trace_mask_contour(islands)
    assert len(island_poly) == 4
    assert max(pt[0] for pt in island_poly) == pytest.approx(4.0)


def test_extract_label_mask_rois_auto_discovery_explicit_and_edge_cases() -> None:
    with pytest.raises(ValueError, match="2D"):
        extract_label_mask_rois(np.zeros((2, 3, 4), dtype=np.int32))

    # Empty image & background-only image
    b_empty, c_empty, lut_empty = extract_label_mask_rois(np.zeros((0, 0), dtype=np.int32))
    assert b_empty == {} and c_empty == {} and lut_empty.shape == (0, 0)

    b_bg, c_bg, lut_bg = extract_label_mask_rois(
        np.full((4, 4), 9999, dtype=np.int32), background_labels=(0, 9999)
    )
    assert b_bg == {} and c_bg == {} and np.all(lut_bg == -1)

    # Two cells + background 9999, auto-discovered unit_ids
    masks = np.full((12, 14), 9999, dtype=np.int32)
    masks[1:4, 2:6] = 10001
    masks[6:10, 8:12] = 10002
    boxes, contours, lut = extract_label_mask_rois(masks, background_labels=(9999,))
    assert boxes["roi10001"] == (2, 1, 4, 3)
    assert boxes["roi10002"] == (8, 6, 4, 4)
    assert len(contours["roi10001"]) == 4
    assert len(contours["roi10002"]) == 4

    # Explicit contours, explicit coords (without mask presence), and missing/bg units
    exp_contours = {10001: np.array([[2.0, 1.0], [5.5, 1.0], [4.0, 3.8]])}
    exp_coords = {10003: np.array([[2, 2, 3, 3], [1, 2, 1, 2]], dtype=np.int64)}
    boxes2, contours2, lut2 = extract_label_mask_rois(
        masks,
        np.array([-1, 9999, 10001, 10002, 10003, 10099], dtype=np.int64),
        background_labels=(9999,),
        explicit_contours=exp_contours,
        explicit_coords=exp_coords,
    )
    assert "roi10001" in contours2 and len(contours2["roi10001"]) == 3
    assert boxes2["roi10003"] == (1, 2, 2, 2)
    assert len(contours2["roi10003"]) == 4
    assert "roi10099" not in boxes2

    # Malformed explicit contour/coords fall back to mask pixels cleanly
    boxes3, contours3, _ = extract_label_mask_rois(
        masks,
        np.array([10002], dtype=np.int64),
        background_labels=(9999,),
        explicit_contours={10002: np.array([[1.0, 2.0]])},
        explicit_coords={10002: np.zeros((1, 0), dtype=np.int64)},
    )
    assert boxes3["roi10002"] == (8, 6, 4, 4)
    assert len(contours3["roi10002"]) == 4

    # Out-of-bounds explicit coords exercise local fallback branch
    boxes4, contours4, _ = extract_label_mask_rois(
        np.zeros((2, 2), dtype=np.int32),
        np.array([7], dtype=np.int64),
        explicit_coords={7: np.array([[5, 6], [5, 6]], dtype=np.int64)},
    )
    assert boxes4["roi7"] == (5, 5, 2, 2) and len(contours4["roi7"]) >= 3

    # Paint live fluorescence values onto LUT
    painted = paint_roi_values_on_lut(lut, np.array([12.5, 42.0], dtype=np.float32))
    assert painted[2, 3] == pytest.approx(12.5)
    assert painted[7, 9] == pytest.approx(42.0)
    assert np.isnan(painted[0, 0])

    empty_painted = paint_roi_values_on_lut(lut, np.array([], dtype=np.float32))
    assert np.all(np.isnan(empty_painted))


def test_extract_cropped_mask_rois() -> None:
    crop_ok = np.array([[np.nan, 1.0, 1.0], [0.0, 0.5, 1.0]], dtype=np.float32)
    crop_empty = np.full((2, 2), np.nan, dtype=np.float32)
    crop_1d = np.ones((3,), dtype=np.float32)
    boxes, contours = extract_cropped_mask_rois(
        [crop_ok, crop_empty, crop_1d],
        [(10, 20), (0, 0), (5, 5)],
        ["roi0", "roi1", "roi2"],
    )
    assert list(boxes) == ["roi0"]
    assert boxes["roi0"] == (20, 10, 3, 2)
    assert "roi0" in contours and len(contours["roi0"]) >= 4
