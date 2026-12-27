"""Visual operant hardware detectors generating synthetic TTL and rate traces (Phase B2).

Converts cue LEDs, beam breaks, articulated doors/levers, and rhythmic lickspout
motion inside user-placed ROIs into continuous readouts, debounced TTL states,
and event timestamps suitable for ``Align`` and ``Stimulus Blinker``.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

import numpy as np
from scipy.ndimage import binary_closing, binary_dilation, binary_opening
from scipy.signal import find_peaks

from avialsync.core.errors import PropModelError

__all__ = [
    "OPERANT_MODES",
    "OperantDetectionResult",
    "detect_articulated_state",
    "detect_lickspout_bouts",
    "detect_roi_led_or_beam",
]

OPERANT_MODES: tuple[str, ...] = (
    "luminance",
    "red_chroma",
    "green_chroma",
    "blue_chroma",
    "beam_occlusion",
)


@dataclass(frozen=True)
class OperantDetectionResult:
    """Continuous analog signal, debounced binary TTL state, and rising-edge timestamps."""

    times_s: np.ndarray
    signal: np.ndarray
    state_ttl: np.ndarray
    event_times_s: np.ndarray
    rate_hz: np.ndarray | None = None


def _iter_raw_frames(frames: Iterable[Any]) -> list[tuple[float, np.ndarray]]:
    out: list[tuple[float, np.ndarray]] = []
    if isinstance(frames, np.ndarray) and frames.ndim in (3, 4):
        is_single_rgb = frames.ndim == 3 and frames.shape[2] in (3, 4) and frames.shape[0] > 8
        if not is_single_rgb:
            return [(i / 30.0, np.asarray(frames[i], dtype=np.float64)) for i in range(len(frames))]
    for idx, item in enumerate(frames):
        if isinstance(item, tuple) and len(item) == 3:
            out.append((float(item[1]), np.asarray(item[2], dtype=np.float64)))
        elif isinstance(item, tuple) and len(item) == 2:
            out.append((float(item[0]), np.asarray(item[1], dtype=np.float64)))
        else:
            out.append((idx / 30.0, np.asarray(item, dtype=np.float64)))
    return out


def _validate_mask(roi_mask: np.ndarray) -> np.ndarray:
    mask = np.asarray(roi_mask, dtype=bool)
    if mask.ndim != 2 or not np.any(mask):
        raise PropModelError("Operant detector ROI mask must be a non-empty 2D boolean mask.")
    return mask


def _channel_plane(frame: np.ndarray, mode: str) -> np.ndarray:
    if frame.ndim == 2:
        return -frame if mode == "beam_occlusion" else frame
    if frame.ndim != 3 or frame.shape[2] < 3:
        plane = frame[:, :, 0]
        return -plane if mode == "beam_occlusion" else plane
    r, g, b = frame[:, :, 0], frame[:, :, 1], frame[:, :, 2]
    if mode == "red_chroma":
        return np.asarray(2.0 * r - g - b, dtype=np.float64)
    if mode == "green_chroma":
        return np.asarray(2.0 * g - r - b, dtype=np.float64)
    if mode == "blue_chroma":
        return np.asarray(2.0 * b - r - g, dtype=np.float64)
    luma = np.asarray(0.299 * r + 0.587 * g + 0.114 * b, dtype=np.float64)
    return -luma if mode == "beam_occlusion" else luma


def _otsu_1d(values: np.ndarray) -> float:
    vmin, vmax = float(np.min(values)), float(np.max(values))
    if vmax - vmin <= 1e-12:
        return vmax
    bins = 128
    scaled = np.clip(((values - vmin) / (vmax - vmin) * (bins - 1)).astype(np.int64), 0, bins - 1)
    counts = np.bincount(scaled, minlength=bins).astype(np.float64)
    probs = counts / max(1.0, float(np.sum(counts)))
    omega = np.cumsum(probs)
    centers = vmin + (np.arange(bins, dtype=np.float64) + 0.5) * (vmax - vmin) / bins
    mu = np.cumsum(probs * centers)
    mu_t = float(mu[-1])
    denom = omega * (1.0 - omega)
    valid = denom > 1e-12
    between = np.zeros(bins, dtype=np.float64)
    between[valid] = ((mu_t * omega[valid] - mu[valid]) ** 2) / denom[valid]
    return float(centers[int(np.argmax(between))])


def _schmitt_debounce(
    signal: np.ndarray, tau_on: float, tau_off: float, min_pulse_frames: int
) -> np.ndarray:
    state = np.zeros(len(signal), dtype=bool)
    active = False
    for i, val in enumerate(signal):
        if not active and float(val) >= tau_on:
            active = True
        elif active and float(val) <= tau_off:
            active = False
        state[i] = active
    width = max(1, int(min_pulse_frames))
    if width >= 2 and len(state) >= width:
        kernel = np.ones(width, dtype=bool)
        state = np.asarray(binary_opening(state, structure=kernel), dtype=bool)
        state = np.asarray(binary_closing(state, structure=kernel), dtype=bool)
    return state.astype(np.float64)


def _rising_edges(times_s: np.ndarray, state_ttl: np.ndarray) -> np.ndarray:
    if len(state_ttl) == 0:
        return np.empty(0, dtype=np.float64)
    high = state_ttl > 0.5
    edges = np.flatnonzero(high[1:] & (~high[:-1])) + 1
    if high[0] and not np.all(high):
        edges = np.concatenate(([0], edges))
    return np.asarray(times_s[edges], dtype=np.float64)


def detect_roi_led_or_beam(
    frames: Iterable[Any],
    roi_mask: np.ndarray,
    *,
    mode: str = "luminance",
    bg_mask: np.ndarray | None = None,
    min_pulse_frames: int = 2,
) -> OperantDetectionResult:
    """Extract reference-subtracted ROI intensity/chroma and debounced Schmitt-trigger TTLs."""
    if mode not in OPERANT_MODES:
        raise PropModelError(f"Unsupported operant detection mode {mode!r}.")
    mask = _validate_mask(roi_mask)
    items = _iter_raw_frames(frames)
    if not items:
        e = np.empty(0, dtype=np.float64)
        return OperantDetectionResult(e, e, e, e)
    ref_mask: np.ndarray | None = None
    if bg_mask is not None:
        cand = np.asarray(bg_mask, dtype=bool)
        if cand.shape == mask.shape and np.any(cand):
            ref_mask = cand
    else:
        ring = np.asarray(binary_dilation(mask, iterations=4), dtype=bool) & (~mask)
        if np.any(ring):
            ref_mask = ring
    times = np.array([it[0] for it in items], dtype=np.float64)
    raw = np.zeros(len(items), dtype=np.float64)
    for k, (_t, img) in enumerate(items):
        plane = _channel_plane(img, mode)
        fg = float(np.mean(plane[mask]))
        bg = float(np.mean(plane[ref_mask])) if ref_mask is not None else 0.0
        raw[k] = fg - bg
    med = float(np.median(raw))
    mad = max(1.4826 * float(np.median(np.abs(raw - med))), 1e-6)
    ptp = float(np.ptp(raw))
    if ptp <= 4.0 * mad or ptp <= 1e-6:
        zeros = np.zeros(len(items), dtype=np.float64)
        return OperantDetectionResult(times, raw - med, zeros, np.empty(0, dtype=np.float64))
    otsu = _otsu_1d(raw)
    center = max(otsu, med + 2.5 * mad)
    s_max, s_min = float(np.max(raw)), float(np.min(raw))
    tau_on = center + 0.12 * (s_max - center)
    tau_off = center - 0.15 * (center - s_min)
    ttl = _schmitt_debounce(raw, tau_on, tau_off, min_pulse_frames)
    norm_sig = (raw - s_min) / max(s_max - s_min, 1e-9)
    return OperantDetectionResult(times, norm_sig, ttl, _rising_edges(times, ttl))


def _extract_template_vec(template: np.ndarray, mask: np.ndarray) -> np.ndarray:
    arr = np.asarray(template, dtype=np.float64)
    if arr.ndim == 3:
        arr = _channel_plane(arr, "luminance")
    if arr.shape == mask.shape:
        return np.asarray(arr[mask], dtype=np.float64)
    flat = arr.ravel()
    if len(flat) == int(np.count_nonzero(mask)):
        return flat
    raise PropModelError("Articulated state template shape must match roi_mask.")


def detect_articulated_state(
    frames: Iterable[Any],
    roi_mask: np.ndarray,
    closed_template: np.ndarray,
    open_template: np.ndarray,
) -> OperantDetectionResult:
    """Classify door, lever, or feeder state between *closed_template* and *open_template*."""
    mask = _validate_mask(roi_mask)
    c_vec = _extract_template_vec(closed_template, mask)
    o_vec = _extract_template_vec(open_template, mask)
    delta = o_vec - c_vec
    denom = float(delta @ delta)
    if denom <= 1e-9:
        raise PropModelError("Open and closed templates must differ inside roi_mask.")
    items = _iter_raw_frames(frames)
    if not items:
        e = np.empty(0, dtype=np.float64)
        return OperantDetectionResult(e, e, e, e)
    times = np.array([it[0] for it in items], dtype=np.float64)
    scores = np.zeros(len(items), dtype=np.float64)
    c_zm = c_vec - float(np.mean(c_vec))
    o_zm = o_vec - float(np.mean(o_vec))
    cn, on = float(np.linalg.norm(c_zm)), float(np.linalg.norm(o_zm))
    for k, (_t, img) in enumerate(items):
        x_vec = _channel_plane(img, "luminance")[mask]
        proj = float(((x_vec - c_vec) @ delta) / denom)
        if cn > 1e-6 and on > 1e-6:
            x_zm = x_vec - float(np.mean(x_vec))
            xn = float(np.linalg.norm(x_zm))
            if xn > 1e-6:
                zncc = 0.5 * (float(x_zm @ o_zm) / (xn * on) - float(x_zm @ c_zm) / (xn * cn) + 1.0)
                proj = 0.5 * proj + 0.5 * zncc
        scores[k] = float(np.clip(proj, 0.0, 1.0))
    ttl = _schmitt_debounce(scores, 0.58, 0.42, 1)
    return OperantDetectionResult(times, scores, ttl, _rising_edges(times, ttl))


def detect_lickspout_bouts(
    frames: Iterable[Any],
    roi_mask: np.ndarray,
    *,
    band_hz: tuple[float, float] = (4.0, 14.0),
) -> OperantDetectionResult:
    """Detect rhythmic lick pulses and active bout rate inside a spout ROI."""
    mask = _validate_mask(roi_mask)
    f_low, f_high = float(band_hz[0]), float(band_hz[1])
    if f_low <= 0.0 or f_high <= f_low:
        raise PropModelError("Lickspout frequency band must satisfy 0 < low_hz < high_hz.")
    items = _iter_raw_frames(frames)
    if not items:
        e = np.empty(0, dtype=np.float64)
        return OperantDetectionResult(e, e, e, e, rate_hz=e)
    n = len(items)
    times = np.array([it[0] for it in items], dtype=np.float64)
    roi_mat = np.vstack([_channel_plane(it[1], "luminance")[mask] for it in items])
    base = np.median(roi_mat, axis=0)
    energy = np.mean(np.abs(roi_mat - base[None, :]), axis=1)
    dt_pos = np.diff(times)
    dt_pos = dt_pos[dt_pos > 1e-9]
    fs = 1.0 / float(np.median(dt_pos)) if len(dt_pos) else 30.0
    min_dist = max(1, int(np.floor(fs / (1.15 * f_high))))
    med = float(np.median(energy))
    mad = 1.4826 * float(np.median(np.abs(energy - med)))
    emax = float(np.max(energy))
    if emax <= 1e-6:
        z = np.zeros(n, dtype=np.float64)
        return OperantDetectionResult(times, z, z, np.empty(0, dtype=np.float64), rate_hz=z)
    prom = max(0.18 * emax, med + 2.0 * mad) if mad > 0 else 0.25 * emax
    peaks, _props = find_peaks(energy, distance=min_dist, prominence=min(prom, 0.6 * emax))
    event_t = np.asarray(times[peaks], dtype=np.float64).copy()
    for idx_p, p in enumerate(peaks):
        if 0 < int(p) < n - 1:
            ym, y0, yp = float(energy[p - 1]), float(energy[p]), float(energy[p + 1])
            denom = ym - 2.0 * y0 + yp
            if denom < -1e-12:
                frac = float(np.clip(0.5 * (ym - yp) / denom, -0.5, 0.5))
                dt_local = 0.5 * float(times[p + 1] - times[p - 1])
                event_t[idx_p] = float(times[p]) + frac * dt_local
    ttl = np.zeros(n, dtype=np.float64)
    rate = np.zeros(n, dtype=np.float64)
    max_isi = 1.0 / max(0.75 * f_low, 0.2)
    min_isi = 1.0 / (1.35 * f_high)
    for (ia, ib), (ta, tb) in zip(
        zip(peaks, peaks[1:], strict=False), zip(event_t, event_t[1:], strict=False), strict=True
    ):
        isi = float(tb - ta)
        if min_isi <= isi <= max_isi:
            ttl[ia : ib + 1] = 1.0
            rate[ia : ib + 1] = 1.0 / isi
    if len(peaks) > 0 and not np.any(ttl > 0.0):
        ttl[peaks] = 1.0
    return OperantDetectionResult(times, energy / emax, ttl, event_t, rate_hz=rate)
