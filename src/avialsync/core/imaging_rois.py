"""Format-neutral 2D segmentation mask geometry, polygon contours, and live ROI painting.

Shared by NWB ``PlaneSegmentation`` (``image_mask`` / ``pixel_mask``), Cellpose,
Suite2p, CaImAn, and custom :class:`~avialsync.core.source.ImagingSource`
plugins so every imaging format produces consistent ``roi_boxes``, simplified
outer boundary ``roi_contours``, and ``O(H * W)`` vectorized fluorescence mask
frames without duplicating geometry code per loader.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

import numpy as np


def trace_mask_contour(
    binary_mask: np.ndarray,
    *,
    offset_x: float = 0.0,
    offset_y: float = 0.0,
) -> tuple[tuple[float, float], ...]:
    """Trace and simplify the outer pixel-grid boundary polygon of a 2D boolean mask."""
    mask = np.asarray(binary_mask, dtype=bool)
    if mask.ndim != 2 or not bool(np.any(mask)):
        return ()
    edges = _directed_boundary_edges(mask)
    loop = _longest_closed_loop(edges)
    simplified = _simplify_collinear_loop(loop)
    return tuple((float(offset_x + px), float(offset_y + py)) for px, py in simplified)


def _directed_boundary_edges(
    mask: np.ndarray,
) -> dict[tuple[int, int], list[tuple[int, int]]]:
    h, w = mask.shape
    padded = np.pad(mask, 1, mode="constant", constant_values=False)
    core = padded[1 : h + 1, 1 : w + 1]
    edges: dict[tuple[int, int], list[tuple[int, int]]] = {}

    # Clockwise around occupied pixels in image (x right, y down) coordinates:
    # top: (x, y) -> (x+1, y); right: (x+1, y) -> (x+1, y+1);
    # bottom: (x+1, y+1) -> (x, y+1); left: (x, y+1) -> (x, y).
    ys, xs = np.nonzero(core & ~padded[0:h, 1 : w + 1])
    for y, x in zip(ys.tolist(), xs.tolist(), strict=True):
        edges.setdefault((x, y), []).append((x + 1, y))

    ys, xs = np.nonzero(core & ~padded[1 : h + 1, 2 : w + 2])
    for y, x in zip(ys.tolist(), xs.tolist(), strict=True):
        edges.setdefault((x + 1, y), []).append((x + 1, y + 1))

    ys, xs = np.nonzero(core & ~padded[2 : h + 2, 1 : w + 1])
    for y, x in zip(ys.tolist(), xs.tolist(), strict=True):
        edges.setdefault((x + 1, y + 1), []).append((x, y + 1))

    ys, xs = np.nonzero(core & ~padded[1 : h + 1, 0:w])
    for y, x in zip(ys.tolist(), xs.tolist(), strict=True):
        edges.setdefault((x, y + 1), []).append((x, y))
    return edges


def _longest_closed_loop(
    edges: dict[tuple[int, int], list[tuple[int, int]]],
) -> list[tuple[int, int]]:
    best: list[tuple[int, int]] = []
    # Turn right/straight consistently at saddle corners by sorting outgoing lists.
    remaining = {k: list(v) for k, v in edges.items()}
    for start in sorted(remaining):
        while remaining.get(start):
            loop: list[tuple[int, int]] = [start]
            curr = remaining[start].pop(0)
            while curr != start and remaining.get(curr):
                loop.append(curr)
                curr = remaining[curr].pop(0)
            if len(loop) > len(best):
                best = loop
    return best


def _simplify_collinear_loop(loop: list[tuple[int, int]]) -> list[tuple[int, int]]:
    kept: list[tuple[int, int]] = []
    n = len(loop)
    for idx in range(n):
        prev_pt = loop[(idx - 1) % n]
        curr_pt = loop[idx]
        next_pt = loop[(idx + 1) % n]
        dx1, dy1 = curr_pt[0] - prev_pt[0], curr_pt[1] - prev_pt[1]
        dx2, dy2 = next_pt[0] - curr_pt[0], next_pt[1] - curr_pt[1]
        if dx1 * dy2 != dy1 * dx2:
            kept.append(curr_pt)
    return kept


def extract_label_mask_rois(
    masks: np.ndarray,
    unit_ids: np.ndarray | None = None,
    *,
    background_labels: Sequence[int] = (0,),
    explicit_contours: Mapping[int, np.ndarray] | None = None,
    explicit_coords: Mapping[int, np.ndarray] | None = None,
) -> tuple[
    dict[str, tuple[int, int, int, int]],
    dict[str, tuple[tuple[float, float], ...]],
    np.ndarray,
]:
    """Extract ``(roi_boxes, roi_contours, pixel_unit_idx)`` from a 2D integer label image."""
    label_img = np.asarray(masks, dtype=np.int64)
    if label_img.ndim != 2:
        raise ValueError(f"masks must be 2D, got shape {label_img.shape}.")
    bg = {int(b) for b in background_labels}
    if unit_ids is None:
        discovered = np.unique(label_img)
        units = np.asarray(
            [int(u) for u in discovered.tolist() if int(u) >= 0 and int(u) not in bg],
            dtype=np.int64,
        )
    else:
        units = np.asarray(unit_ids, dtype=np.int64).reshape(-1)

    max_label = int(
        max(
            int(label_img.max()) if label_img.size else 0,
            int(units.max()) if units.size else 0,
        )
    )
    lut = np.full(max_label + 1, -1, dtype=np.int32)
    for pos, uid in enumerate(units.tolist()):
        if 0 <= uid <= max_label and uid not in bg:
            lut[uid] = pos
    pixel_unit_idx = (
        lut[np.clip(label_img, 0, max_label)]
        if label_img.size
        else np.empty(label_img.shape, dtype=np.int32)
    )

    pixel_Coords = _group_label_pixels(label_img, bg)
    roi_boxes: dict[str, tuple[int, int, int, int]] = {}
    roi_contours: dict[str, tuple[tuple[float, float], ...]] = {}

    for uid in units.tolist():
        if uid < 0 or uid in bg:
            continue
        roi_key = f"roi{int(uid)}"
        box, poly = _single_unit_geometry(
            int(uid), label_img, pixel_Coords, explicit_contours, explicit_coords
        )
        if box is not None:
            roi_boxes[roi_key] = box
        if poly:
            roi_contours[roi_key] = poly

    return roi_boxes, roi_contours, pixel_unit_idx


def _group_label_pixels(
    label_img: np.ndarray, bg: set[int]
) -> dict[int, tuple[np.ndarray, np.ndarray]]:
    if label_img.size == 0:
        return {}
    w = label_img.shape[1]
    flat = label_img.ravel()
    fg_flat = np.flatnonzero((flat >= 0) & ~np.isin(flat, list(bg)))
    if fg_flat.size == 0:
        return {}
    fg_labels = flat[fg_flat]
    order = np.argsort(fg_labels, kind="mergesort")
    sorted_labels = fg_labels[order]
    sorted_pos = fg_flat[order]
    splits = np.flatnonzero(np.diff(sorted_labels) != 0) + 1
    starts = np.r_[0, splits]
    ends = np.r_[splits, sorted_labels.size]
    grouped: dict[int, tuple[np.ndarray, np.ndarray]] = {}
    for s, e in zip(starts.tolist(), ends.tolist(), strict=True):
        uid = int(sorted_labels[s])
        pos_slice = sorted_pos[s:e]
        grouped[uid] = (pos_slice // w, pos_slice % w)
    return grouped


def _single_unit_geometry(
    uid: int,
    label_img: np.ndarray,
    grouped_pixels: Mapping[int, tuple[np.ndarray, np.ndarray]],
    explicit_contours: Mapping[int, np.ndarray] | None,
    explicit_coords: Mapping[int, np.ndarray] | None,
) -> tuple[tuple[int, int, int, int] | None, tuple[tuple[float, float], ...]]:
    if explicit_contours is not None and uid in explicit_contours:
        raw_c = np.asarray(explicit_contours[uid], dtype=np.float64)
        if raw_c.ndim == 2 and raw_c.shape[0] >= 3 and raw_c.shape[1] >= 2:
            pts = raw_c[:, :2]
            x0, x1 = int(np.floor(pts[:, 0].min())), int(np.ceil(pts[:, 0].max()))
            y0, y1 = int(np.floor(pts[:, 1].min())), int(np.ceil(pts[:, 1].max()))
            box = (x0, y0, max(1, x1 - x0 + 1), max(1, y1 - y0 + 1))
            return box, tuple((float(pt[0]), float(pt[1])) for pt in pts)

    ys_xs: tuple[np.ndarray, np.ndarray] | None = None
    if explicit_coords is not None and uid in explicit_coords:
        coords = np.asarray(explicit_coords[uid], dtype=np.int64)
        if coords.ndim == 2 and coords.shape[0] >= 2 and coords.shape[1] > 0:
            ys_xs = (coords[0], coords[1])
    if ys_xs is None:
        ys_xs = grouped_pixels.get(uid)
    if ys_xs is None or ys_xs[0].size == 0:
        return None, ()

    ys_i, xs_i = ys_xs
    x0, x1 = int(xs_i.min()), int(xs_i.max())
    y0, y1 = int(ys_i.min()), int(ys_i.max())
    bw, bh = max(1, x1 - x0 + 1), max(1, y1 - y0 + 1)
    h, w = label_img.shape
    cx0, cy0 = max(0, x0), max(0, y0)
    cx1, cy1 = min(w, x1 + 1), min(h, y1 + 1)
    if cx1 > cx0 and cy1 > cy0 and uid in grouped_pixels:
        sub = label_img[cy0:cy1, cx0:cx1] == uid
        poly = trace_mask_contour(sub, offset_x=float(cx0), offset_y=float(cy0))
    else:
        local = np.zeros((bh, bw), dtype=bool)
        local[ys_i - y0, xs_i - x0] = True
        poly = trace_mask_contour(local, offset_x=float(x0), offset_y=float(y0))
    return (x0, y0, bw, bh), poly


def extract_cropped_mask_rois(
    crops: Sequence[np.ndarray],
    corners: Sequence[tuple[int, int]],
    roi_names: Sequence[str],
) -> tuple[
    dict[str, tuple[int, int, int, int]],
    dict[str, tuple[tuple[float, float], ...]],
]:
    """Build ``(roi_boxes, roi_contours)`` from per-ROI mask crops and ``(top, left)`` corners."""
    boxes: dict[str, tuple[int, int, int, int]] = {}
    contours: dict[str, tuple[tuple[float, float], ...]] = {}
    count = min(len(crops), len(corners), len(roi_names))
    for idx in range(count):
        crop = np.asarray(crops[idx])
        top, left = int(corners[idx][0]), int(corners[idx][1])
        name = str(roi_names[idx])
        if crop.ndim != 2 or crop.size == 0:
            continue
        occupied = np.isfinite(crop) & (crop != 0)
        if not bool(np.any(occupied)):
            continue
        boxes[name] = (left, top, int(crop.shape[1]), int(crop.shape[0]))
        contours[name] = trace_mask_contour(occupied, offset_x=float(left), offset_y=float(top))
    return boxes, contours


def paint_roi_values_on_lut(pixel_unit_idx: np.ndarray, values: np.ndarray) -> np.ndarray:
    """Paint 1D per-unit *values* onto a 2D ``pixel_unit_idx`` LUT (``-1`` -> ``NaN``)."""
    lut = np.asarray(pixel_unit_idx, dtype=np.int32)
    vec = np.asarray(values, dtype=np.float32).reshape(-1)
    if vec.size == 0:
        return np.full(lut.shape, np.nan, dtype=np.float32)
    padded = np.empty(vec.shape[0] + 1, dtype=np.float32)
    padded[:-1] = vec
    padded[-1] = np.nan
    safe_idx = np.where((lut >= 0) & (lut < vec.shape[0]), lut, -1)
    return np.ascontiguousarray(padded[safe_idx])
