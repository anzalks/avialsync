"""Pure NumPy + SciPy ndimage segmentation and classical feature extraction (C1).

Operates directly on 8-bit or uncrushed 10/12/14/16-bit PyAV luminance and RGB
arrays without OpenCV (D-075) or Qt imports (Rule 2).
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np
from scipy import ndimage

from avialsync.core.errors import SourceOpenError


@dataclass(frozen=True, slots=True)
class BlobFeature:
    """Sub-pixel moment, shape, and asymmetry summary of one connected foreground blob."""

    centroid_x: float
    centroid_y: float
    area: int
    mass: float
    major_axis: float
    minor_axis: float
    eccentricity: float
    orientation_rad: float
    skewness: float
    bbox: tuple[int, int, int, int]
    label_id: int


def disk_footprint(radius: int) -> np.ndarray:
    """Build a 2D circular boolean structuring element of *radius* pixels."""
    r = max(0, int(radius))
    if r == 0:
        return np.ones((1, 1), dtype=bool)
    grid = np.arange(-r, r + 1, dtype=np.int32)
    yy, xx = np.meshgrid(grid, grid, indexing="ij")
    return np.asarray((xx * xx + yy * yy) <= r * r, dtype=bool)


def to_luma_float(frame: np.ndarray) -> np.ndarray:
    """Convert a 2D greyscale or 3D RGB array into a 2D ``float32`` luminance plane."""
    arr = np.asarray(frame)
    if arr.ndim == 2:
        return arr.astype(np.float32, copy=False)
    if arr.ndim == 3 and arr.shape[2] >= 3:
        rgb = arr[:, :, :3].astype(np.float32, copy=False)
        luma = 0.299 * rgb[:, :, 0] + 0.587 * rgb[:, :, 1] + 0.114 * rgb[:, :, 2]
        return np.asarray(luma, dtype=np.float32)
    raise SourceOpenError(f"Expected 2D greyscale or (H, W, 3) RGB frame, got shape {arr.shape}.")


def estimate_percentile_background(
    frames: Sequence[np.ndarray], percentile: float = 90.0
) -> np.ndarray:
    """Estimate a static temporal percentile background immune to animal freezing bouts."""
    if not frames:
        raise SourceOpenError("Cannot estimate background from an empty frame sequence.")
    lumas = np.stack([to_luma_float(f) for f in frames], axis=0)
    return np.asarray(
        np.percentile(lumas, float(np.clip(percentile, 0.0, 100.0)), axis=0), np.float32
    )


class RunningBackground:
    """Foreground-masked exponential moving average background estimator."""

    def __init__(self, initial: np.ndarray, *, alpha: float = 0.02, dilate_px: int = 3) -> None:
        self._bg = to_luma_float(initial).copy()
        self._alpha = float(np.clip(alpha, 0.0, 1.0))
        self._struct = disk_footprint(max(1, dilate_px))

    @property
    def image(self) -> np.ndarray:
        return self._bg

    def update(self, frame: np.ndarray, foreground_mask: np.ndarray | None = None) -> np.ndarray:
        """Blend *frame* into the background only outside dilated foreground regions."""
        luma = to_luma_float(frame)
        if foreground_mask is None or not np.any(foreground_mask):
            self._bg += self._alpha * (luma - self._bg)
            return self._bg
        bg_zone = ~ndimage.binary_dilation(np.asarray(foreground_mask, dtype=bool), self._struct)
        self._bg[bg_zone] += self._alpha * (luma[bg_zone] - self._bg[bg_zone])
        return self._bg


def signed_foreground(
    frame: np.ndarray, background: np.ndarray, polarity: str = "dark_on_light"
) -> np.ndarray:
    """Compute signed contrast rejecting opposite-polarity specular water glints or shadows."""
    luma, bg = to_luma_float(frame), np.asarray(background, dtype=np.float32)
    if polarity == "dark_on_light":
        return np.asarray(np.maximum(0.0, bg - luma), dtype=np.float32)
    if polarity == "light_on_dark":
        return np.asarray(np.maximum(0.0, luma - bg), dtype=np.float32)
    return np.asarray(np.abs(luma - bg), dtype=np.float32)


def beer_lambert_contrast(
    frame: np.ndarray, background: np.ndarray, polarity: str = "dark_on_light", *, eps: float = 1.0
) -> np.ndarray:
    """Compute flat-field Beer-Lambert optical density ``+-log((I + eps) / (B + eps))``."""
    luma = np.maximum(0.0, to_luma_float(frame))
    bg = np.maximum(0.0, np.asarray(background, dtype=np.float32))
    safe_eps = max(1e-3, float(eps))
    log_ratio = np.log((bg + safe_eps) / (luma + safe_eps))
    if polarity == "dark_on_light":
        return np.asarray(np.maximum(0.0, log_ratio), dtype=np.float32)
    if polarity == "light_on_dark":
        return np.asarray(np.maximum(0.0, -log_ratio), dtype=np.float32)
    return np.asarray(np.abs(log_ratio), dtype=np.float32)


def local_texture_variance(frame: np.ndarray, window: int = 9) -> np.ndarray:
    """Compute ``O(1)`` local spatial variance preserving 12/14/16-bit dynamic range."""
    luma, w = to_luma_float(frame).astype(np.float64), max(3, int(window))
    mean = ndimage.uniform_filter(luma, size=w, mode="nearest")
    mean_sq = ndimage.uniform_filter(luma * luma, size=w, mode="nearest")
    return np.asarray(np.maximum(0.0, mean_sq - mean * mean), dtype=np.float32)


def albino_on_bedding_contrast(
    frame: np.ndarray,
    background_luma: np.ndarray,
    background_texture_var: np.ndarray,
    *,
    window: int = 9,
    chroma_weight: float = 0.5,
) -> np.ndarray:
    """Contrast enhancer for low-contrast albino rodents on granular light bedding."""
    cur_var = local_texture_variance(frame, window=window)
    bg_scale = float(np.percentile(background_texture_var, 90)) + 1e-6
    tex_deficit = np.maximum(0.0, background_texture_var - cur_var) / bg_scale
    luma_diff = np.abs(to_luma_float(frame) - background_luma) / max(
        float(np.ptp(background_luma)), 1.0
    )
    score = tex_deficit + 0.5 * luma_diff
    arr = np.asarray(frame)
    if arr.ndim == 3 and arr.shape[2] >= 2 and chroma_weight > 0.0:
        r_ch, g_ch = arr[:, :, 0].astype(np.float32), arr[:, :, 1].astype(np.float32)
        pink = np.maximum(0.0, r_ch - g_ch) / max(float(np.max(r_ch)), 1.0)
        score = score + float(chroma_weight) * pink
    return np.asarray(score, dtype=np.float32)


def otsu_threshold(values: np.ndarray, bins: int = 256) -> float:
    """Compute Otsu's bimodal threshold via vectorized ``np.bincount``."""
    flat = np.asarray(values, dtype=np.float64).ravel()
    flat = flat[np.isfinite(flat)]
    if flat.size == 0:
        return 0.0
    vmin, vmax = float(np.min(flat)), float(np.max(flat))
    if vmax <= vmin + 1e-12:
        return vmin
    n_bins = max(16, int(bins))
    scaled = np.clip(((flat - vmin) / (vmax - vmin) * (n_bins - 1)).astype(np.int32), 0, n_bins - 1)
    prob = np.bincount(scaled, minlength=n_bins).astype(np.float64) / float(flat.size)
    omega = np.cumsum(prob)
    centers = np.linspace(vmin, vmax, n_bins, dtype=np.float64)
    mu = np.cumsum(prob * centers)
    denom = omega * (1.0 - omega)
    valid = denom > 1e-12
    sigma_b2 = np.zeros(n_bins, dtype=np.float64)
    sigma_b2[valid] = ((mu[-1] * omega[valid] - mu[valid]) ** 2) / denom[valid]
    return float(centers[int(np.argmax(sigma_b2))])


def mad_threshold(values: np.ndarray, k: float = 4.5) -> float:
    """Compute robust outlier threshold ``median + k * 1.4826 * MAD``."""
    flat = np.asarray(values, dtype=np.float64).ravel()
    flat = flat[np.isfinite(flat)]
    if flat.size == 0:
        return 0.0
    med = float(np.median(flat))
    return med + float(k) * (1.4826 * float(np.median(np.abs(flat - med))) + 1e-6)


def adaptive_threshold_mask(
    contrast: np.ndarray,
    window: int = 31,
    offset: float = 0.05,
    arena_mask: np.ndarray | None = None,
) -> np.ndarray:
    """Segment local peaks exceeding an ``O(1)`` box-filtered neighbourhood baseline."""
    c_arr = np.asarray(contrast, dtype=np.float32)
    mask: np.ndarray = (
        c_arr - ndimage.uniform_filter(c_arr, max(3, int(window)), mode="nearest")
    ) > float(offset)
    if arena_mask is not None:
        mask &= np.asarray(arena_mask, dtype=bool)
    return np.asarray(mask, dtype=bool)


def hysteresis_threshold_mask(
    contrast: np.ndarray, low: float, high: float, arena_mask: np.ndarray | None = None
) -> np.ndarray:
    """Dual-threshold hysteresis segmentation via ``scipy.ndimage.binary_propagation``."""
    c_arr = np.asarray(contrast, dtype=np.float32)
    core, support = c_arr >= max(float(low), float(high)), c_arr >= float(low)
    if arena_mask is not None:
        allowed = np.asarray(arena_mask, dtype=bool)
        core, support = core & allowed, support & allowed
    if not np.any(core):
        return np.zeros_like(core, dtype=bool)
    return np.asarray(ndimage.binary_propagation(core, mask=support), dtype=bool)


def clean_foreground_mask(
    mask: np.ndarray, *, open_radius: int = 1, close_radius: int = 2, fill_holes: bool = True
) -> np.ndarray:
    """Apply disk opening, closing, and hole filling to a raw foreground mask."""
    out = np.asarray(mask, dtype=bool)
    if open_radius > 0:
        out = ndimage.binary_opening(out, structure=disk_footprint(open_radius))
    if close_radius > 0:
        out = ndimage.binary_closing(out, structure=disk_footprint(close_radius))
    if fill_holes:
        out = ndimage.binary_fill_holes(out)
    return np.asarray(out, dtype=bool)


def _moments_in_slice(
    comp_mask: np.ndarray, comp_weights: np.ndarray, y0: int, x0: int, label_id: int
) -> BlobFeature:
    ys, xs = np.nonzero(comp_mask)
    w = np.maximum(1e-6, comp_weights[ys, xs].astype(np.float64))
    mass = float(np.sum(w))
    xf, yf = xs.astype(np.float64) + x0, ys.astype(np.float64) + y0
    xc, yc = float(np.sum(w * xf) / mass), float(np.sum(w * yf) / mass)
    dx, dy = xf - xc, yf - yc
    mu20 = float(np.sum(w * dx * dx) / mass) + 1.0 / 12.0
    mu02 = float(np.sum(w * dy * dy) / mass) + 1.0 / 12.0
    mu11 = float(np.sum(w * dx * dy) / mass)
    diff = math.hypot(mu20 - mu02, 2.0 * mu11)
    lam1, lam2 = max(1e-6, 0.5 * (mu20 + mu02 + diff)), max(1e-6, 0.5 * (mu20 + mu02 - diff))
    theta = 0.5 * math.atan2(2.0 * mu11, mu20 - mu02)
    proj = dx * math.cos(theta) + dy * math.sin(theta)
    skew = float(np.sum(w * (proj**3)) / (mass * (lam1**1.5) + 1e-9))
    h, wid = comp_mask.shape
    return BlobFeature(
        xc,
        yc,
        int(ys.size),
        mass,
        4.0 * math.sqrt(lam1),
        4.0 * math.sqrt(lam2),
        math.sqrt(max(0.0, 1.0 - lam2 / lam1)),
        theta,
        skew,
        (y0, y0 + h, x0, x0 + wid),
        label_id,
    )


def extract_blob_features(
    mask: np.ndarray,
    weights: np.ndarray | None = None,
    *,
    min_area: int = 6,
    max_area: int | None = None,
) -> list[BlobFeature]:
    """Extract intensity-weighted sub-pixel blob moments using ``find_objects`` tight slices."""
    binary = np.asarray(mask, dtype=bool)
    labels, count = ndimage.label(binary)
    if count == 0:
        return []
    w_img = np.asarray(weights, np.float32) if weights is not None else binary.astype(np.float32)
    blobs: list[BlobFeature] = []
    for idx, slc in enumerate(ndimage.find_objects(labels), start=1):
        if slc is None:
            continue
        comp = labels[slc] == idx
        area = int(np.count_nonzero(comp))
        if area < min_area or (max_area is not None and area > max_area):
            continue
        blobs.append(
            _moments_in_slice(comp, w_img[slc], int(slc[0].start or 0), int(slc[1].start or 0), idx)
        )
    blobs.sort(key=lambda b: b.mass, reverse=True)
    return blobs


def blob_head_tail_asymmetry(blob_mask: np.ndarray, blob: BlobFeature) -> float:
    """Combine 3rd-moment skewness, periodic contour curvature, and EDT width asymmetry."""
    y0, _y1, x0, _x1 = blob.bbox
    comp = np.asarray(blob_mask, dtype=bool)
    ux, uy = math.cos(blob.orientation_rad), math.sin(blob.orientation_rad)
    xc_loc, yc_loc = blob.centroid_x - x0, blob.centroid_y - y0
    edt = ndimage.distance_transform_edt(comp)
    ys, xs = np.nonzero(comp)
    if ys.size < 6:
        return -blob.skewness
    proj = (xs - xc_loc) * ux + (ys - yc_loc) * uy
    pos_w = float(np.mean(edt[ys[proj >= 0], xs[proj >= 0]])) if np.any(proj >= 0) else 0.0
    neg_w = float(np.mean(edt[ys[proj < 0], xs[proj < 0]])) if np.any(proj < 0) else 0.0
    edt_score = (pos_w - neg_w) / (pos_w + neg_w + 1e-6)
    py, px = np.nonzero(comp & (~ndimage.binary_erosion(comp, border_value=0)))
    curv_score = 0.0
    if py.size >= 8:
        order = np.argsort(np.arctan2(py - yc_loc, px - xc_loc))
        sx = ndimage.gaussian_filter1d(px[order].astype(np.float64), sigma=1.5, mode="wrap")
        sy = ndimage.gaussian_filter1d(py[order].astype(np.float64), sigma=1.5, mode="wrap")
        dx, dy = np.gradient(sx), np.gradient(sy)
        ddx, ddy = np.gradient(dx), np.gradient(dy)
        kappa = np.abs(dx * ddy - dy * ddx) / np.maximum((dx * dx + dy * dy) ** 1.5, 1e-6)
        p_perim = (sx - xc_loc) * ux + (sy - yc_loc) * uy
        pos_k = float(np.max(kappa[p_perim >= 0])) if np.any(p_perim >= 0) else 0.0
        neg_k = float(np.max(kappa[p_perim < 0])) if np.any(p_perim < 0) else 0.0
        curv_score = (neg_k - pos_k) / (neg_k + pos_k + 1e-6)
    return float(1.5 * edt_score + 1.0 * curv_score - 0.5 * blob.skewness)


def disambiguate_head_tail_viterbi(
    centroids: np.ndarray,
    orientations: np.ndarray,
    asymmetry_scores: np.ndarray,
    *,
    flip_penalty: float = 2.5,
    min_speed: float = 1.5,
) -> np.ndarray:
    """Resolve ``+-pi`` axial orientation ambiguity globally via 2-state Viterbi DP."""
    n = len(orientations)
    if n == 0:
        return np.empty(0, dtype=np.float64)
    c_xy = np.asarray(centroids, dtype=np.float64).reshape(n, 2)
    thetas = np.asarray(orientations, dtype=np.float64).reshape(n)
    asym = np.asarray(asymmetry_scores, dtype=np.float64).reshape(n)
    vel = np.zeros((n, 2), dtype=np.float64)
    if n >= 2:
        diff = np.diff(c_xy, axis=0)
        vel[1:] = np.where(np.isfinite(diff), diff, 0.0)
        vel[0] = vel[1]
    candidates = np.column_stack([thetas, (thetas + 2.0 * math.pi) % (2.0 * math.pi) - math.pi])
    dp, back = np.zeros((n, 2), dtype=np.float64), np.zeros((n, 2), dtype=np.int32)
    for t in range(n):
        speed = float(np.hypot(vel[t, 0], vel[t, 1]))
        v_ang = math.atan2(vel[t, 1], vel[t, 0]) if speed >= min_speed else None
        for s in (0, 1):
            ang = float(candidates[t, s]) if np.isfinite(candidates[t, s]) else 0.0
            unary = (1.0 if s == 0 else -1.0) * (asym[t] if math.isfinite(asym[t]) else 0.0)
            if v_ang is not None:
                unary += 1.8 * math.cos(ang - v_ang)
            if t == 0:
                dp[t, s] = unary
            else:
                s0 = dp[t - 1, 0] + flip_penalty * math.cos(ang - float(candidates[t - 1, 0]))
                s1 = dp[t - 1, 1] + flip_penalty * math.cos(ang - float(candidates[t - 1, 1]))
                best_p = 0 if s0 >= s1 else 1
                dp[t, s], back[t, s] = unary + (s0 if best_p == 0 else s1), best_p
    states = np.zeros(n, dtype=np.int32)
    states[-1] = int(np.argmax(dp[-1]))
    for t in range(n - 2, -1, -1):
        states[t] = back[t + 1, states[t + 1]]
    return np.asarray(
        np.where(np.isfinite(thetas), candidates[np.arange(n), states], np.nan), np.float64
    )


def detect_snout_and_tail_base(
    mask: np.ndarray,
    centroid: tuple[float, float],
    *,
    tail_open_radius: int = 4,
    heading_rad: float | None = None,
) -> tuple[tuple[float, float], tuple[float, float]]:
    """Extract rodent ``(snout_xy, tail_base_xy)`` via morphological tail erosion."""
    binary = np.asarray(mask, dtype=bool)
    ys, xs = np.nonzero(binary)
    if ys.size == 0:
        return (float("nan"), float("nan")), (float("nan"), float("nan"))
    core = ndimage.binary_opening(binary, structure=disk_footprint(max(1, tail_open_radius)))
    if not np.any(core):
        core = binary
    py, px = np.nonzero(core & (~ndimage.binary_erosion(core, border_value=0)))
    if py.size == 0:
        py, px = ys, xs
    tail_rem = binary & (~core)
    tail_base: tuple[float, float] | None = None
    if np.any(tail_rem):
        t_labels, t_count = ndimage.label(tail_rem)
        if t_count > 0:
            best_t = int(np.argmax(np.bincount(t_labels.ravel())[1:])) + 1
            ty, tx = np.nonzero(t_labels == best_t)
            idx_tb = int(
                np.argmin(
                    np.min(
                        (px[:, None] - tx[None, :]) ** 2 + (py[:, None] - ty[None, :]) ** 2, axis=1
                    )
                )
            )
            tail_base = (float(px[idx_tb]), float(py[idx_tb]))
    ang = float(heading_rad) if heading_rad is not None and math.isfinite(heading_rad) else 0.0
    ux, uy = math.cos(ang), math.sin(ang)
    if tail_base is None:
        proj = (px - centroid[0]) * ux + (py - centroid[1]) * uy
        hi_i, lo_i = int(np.argmax(proj)), int(np.argmin(proj))
        return (float(px[hi_i]), float(py[hi_i])), (float(px[lo_i]), float(py[lo_i]))
    dist_tb = np.hypot(px - tail_base[0], py - tail_base[1])
    if heading_rad is not None and math.isfinite(heading_rad):
        dist_tb = dist_tb + 0.35 * ((px - centroid[0]) * ux + (py - centroid[1]) * uy)
    sn_idx = int(np.argmax(dist_tb))
    return (float(px[sn_idx]), float(py[sn_idx])), tail_base


def trace_arc_midline_skeleton(
    contrast: np.ndarray,
    head_xy: tuple[float, float],
    initial_tail_angle_rad: float,
    *,
    n_segments: int = 10,
    step_px: float = 3.5,
    arc_half_width_rad: float = 1.35,
    n_arc_samples: int = 25,
) -> np.ndarray:
    """Trace an ``(n_segments + 1, 2)`` larval midline skeleton via semicircular arc stepping."""
    img = np.asarray(contrast, dtype=np.float32)
    pts = np.full((max(1, int(n_segments)) + 1, 2), np.nan, dtype=np.float64)
    if not (math.isfinite(head_xy[0]) and math.isfinite(head_xy[1])):
        return pts
    pts[0] = (float(head_xy[0]), float(head_xy[1]))
    cur_x, cur_y, cur_ang = float(head_xy[0]), float(head_xy[1]), float(initial_tail_angle_rad)
    offsets = np.linspace(-arc_half_width_rad, arc_half_width_rad, max(5, int(n_arc_samples)))
    for k in range(1, len(pts)):
        angles = cur_ang + offsets
        coords = np.vstack([cur_y + step_px * np.sin(angles), cur_x + step_px * np.cos(angles)])
        vals = np.maximum(0.0, ndimage.map_coordinates(img, coords, order=1, mode="constant"))
        total = float(np.sum(vals))
        if total > 1e-6:
            cur_ang += math.atan2(
                float(np.sum(vals * np.sin(offsets))), float(np.sum(vals * np.cos(offsets)))
            )
        cur_x += step_px * math.cos(cur_ang)
        cur_y += step_px * math.sin(cur_ang)
        pts[k] = (cur_x, cur_y)
    return pts
