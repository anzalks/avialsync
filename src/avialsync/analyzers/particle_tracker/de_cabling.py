"""Tethered / wired animal de-cabling solutions (C3).

Implements four combinable zero-AI remedies for ephys headstages, Neuropixels /
tetrode SPI cables, miniscope coax, and optogenetic patch cords:
(i)   Scale-selective morphological opening (``r_wire < r_kernel < r_body``),
(ii)  Euclidean Distance-Transform (EDT) ridge-peak torso moment weighting,
(iii) Dual-LED opponent-chrominance / IR-retroreflective headstage rigid-body beacons,
(iv)  Kalman Mahalanobis elliptical gating + overhead commutator anchor ray suppression.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

import numpy as np
from scipy import ndimage

from avialsync.core.calibration import CameraModel, triangulate

from .segmentation import (
    detect_snout_and_tail_base,
    disambiguate_head_tail_viterbi,
    disk_footprint,
    estimate_percentile_background,
    otsu_threshold,
    signed_foreground,
    to_luma_float,
)
from .state_space import kalman_rts_smooth_2d


@dataclass(frozen=True, slots=True)
class HeadstagePose2D:
    """Rigid 2-beacon headstage detection yielding wire-immune position and 0..360° yaw."""

    head_x: float
    head_y: float
    azimuth_rad: float
    beacon_a: tuple[float, float]
    beacon_b: tuple[float, float]
    confidence: float


def erase_tether_morphology(
    raw_mask: np.ndarray, *, wire_radius_px: int = 2, body_radius_px: int = 14
) -> tuple[np.ndarray, np.ndarray]:
    """(i) Erase thin cables via disk opening ``r_wire < r_kernel < r_body``."""
    binary = np.asarray(raw_mask, dtype=bool)
    r_wire = max(1, int(wire_radius_px))
    r_body = max(r_wire + 2, int(body_radius_px))
    r_kernel = min(r_body - 1, max(r_wire + 1, (r_wire + r_body) // 2 - 1))
    opened = ndimage.binary_opening(binary, structure=disk_footprint(r_kernel))
    body_mask = np.asarray(ndimage.binary_fill_holes(opened), dtype=bool)
    if not np.any(body_mask) and np.any(binary):
        body_mask = np.asarray(
            ndimage.binary_opening(binary, structure=disk_footprint(r_wire + 1)), dtype=bool
        )
    return body_mask, np.asarray(binary & (~body_mask), dtype=bool)


def edt_torso_moments(
    raw_mask: np.ndarray, contrast: np.ndarray | None = None, *, wire_cutoff_px: float = 3.5
) -> tuple[float, float, float, float, float, np.ndarray]:
    """(ii) Compute EDT ridge-peak weighted torso moments immune to coiled cable loops."""
    binary = np.asarray(raw_mask, dtype=bool)
    edt = np.asarray(ndimage.distance_transform_edt(binary), dtype=np.float32)
    peak_max = float(np.max(edt)) if edt.size else 0.0
    if peak_max <= 0.0:
        nan = float("nan")
        return nan, nan, nan, nan, nan, edt
    eff_cut = min(float(wire_cutoff_px), 0.55 * peak_max)
    core = edt > eff_cut
    labels, n_cc = ndimage.label(core)
    if n_cc > 1:
        py, px = divmod(int(np.argmax(edt)), edt.shape[1])
        core = labels == int(labels[py, px])
    ys, xs = np.nonzero(core)
    if ys.size == 0:
        ys, xs = np.nonzero(binary)
    ridge_w = np.maximum(1e-4, (edt[ys, xs].astype(np.float64) - eff_cut) ** 2)
    if contrast is not None:
        ridge_w = ridge_w * np.maximum(1e-3, np.asarray(contrast, dtype=np.float64)[ys, xs])
    mass = float(np.sum(ridge_w))
    xf, yf = xs.astype(np.float64), ys.astype(np.float64)
    xc, yc = float(np.sum(ridge_w * xf) / mass), float(np.sum(ridge_w * yf) / mass)
    dx, dy = xf - xc, yf - yc
    mu20 = float(np.sum(ridge_w * dx * dx) / mass) + 1.0
    mu02 = float(np.sum(ridge_w * dy * dy) / mass) + 1.0
    mu11 = float(np.sum(ridge_w * dx * dy) / mass)
    span = math.hypot(mu20 - mu02, 2.0 * mu11)
    lam1, lam2 = max(1e-4, 0.5 * (mu20 + mu02 + span)), max(1e-4, 0.5 * (mu20 + mu02 - span))
    ang = 0.5 * math.atan2(2.0 * mu11, mu20 - mu02)
    return xc, yc, 6.6 * math.sqrt(lam1), 6.6 * math.sqrt(lam2), ang, edt


def _beacon_peaks(channel: np.ndarray, max_peaks: int = 4) -> list[tuple[float, float, float]]:
    c_arr = np.asarray(channel, dtype=np.float32)
    c_max = float(np.max(c_arr)) if c_arr.size else 0.0
    if c_max <= 1e-3:
        return []
    thresh = max(0.35 * c_max, float(np.percentile(c_arr, 99.5)))
    labels, count = ndimage.label(c_arr >= thresh)
    if count == 0:
        return []
    peaks: list[tuple[float, float, float]] = []
    for idx, slc in enumerate(ndimage.find_objects(labels), start=1):
        if slc is None:
            continue
        ys, xs = np.nonzero(labels[slc] == idx)
        if 0 < ys.size <= 400:
            w = np.maximum(1e-6, c_arr[slc][ys, xs].astype(np.float64))
            m = float(np.sum(w))
            y0, x0 = int(slc[0].start or 0), int(slc[1].start or 0)
            cx_p, cy_p = float(np.sum(w * (xs + x0)) / m), float(np.sum(w * (ys + y0)) / m)
            peaks.append((cx_p, cy_p, float(np.max(w))))
    peaks.sort(key=lambda p: p[2], reverse=True)
    return peaks[:max_peaks]


def detect_dual_led_headstage(
    frame: np.ndarray,
    *,
    expected_baseline_px: float = 12.0,
    baseline_tol_px: float = 5.5,
    mode: str = "red_blue",
) -> HeadstagePose2D | None:
    """(iii) Detect dual-LED chrominance or IR-retroreflective headstage beacons."""
    arr = np.asarray(frame)
    if arr.ndim == 3 and arr.shape[2] >= 3 and mode in ("red_blue", "red_green"):
        r_c, g_c, b_c = (arr[:, :, i].astype(np.float32) for i in range(3))
        ch_a = np.maximum(0.0, 2.0 * r_c - g_c - b_c)
        raw_b = (2.0 * b_c - r_c - g_c) if mode == "red_blue" else (2.0 * g_c - r_c - b_c)
        peaks_a, peaks_b = _beacon_peaks(ch_a), _beacon_peaks(np.maximum(0.0, raw_b))
    else:
        ir_peaks = _beacon_peaks(to_luma_float(arr), max_peaks=6)
        peaks_a, peaks_b = ir_peaks, ir_peaks
    best_pair: tuple[tuple[float, float], tuple[float, float], float] | None = None
    best_err = float("inf")
    for pa in peaks_a:
        for pb in peaks_b:
            dist = math.hypot(pa[0] - pb[0], pa[1] - pb[1])
            err = abs(dist - float(expected_baseline_px))
            if dist >= 1.5 and err <= float(baseline_tol_px) and err < best_err:
                best_err = err
                conf = float(np.clip(1.0 - err / max(float(baseline_tol_px), 1.0), 0.1, 1.0))
                best_pair = ((pa[0], pa[1]), (pb[0], pb[1]), conf)
    if best_pair is None:
        return None
    pa_xy, pb_xy, conf = best_pair
    az = math.atan2(pa_xy[1] - pb_xy[1], pa_xy[0] - pb_xy[0])
    return HeadstagePose2D(
        0.5 * (pa_xy[0] + pb_xy[0]), 0.5 * (pa_xy[1] + pb_xy[1]), az, pa_xy, pb_xy, conf
    )


def solve_3_beacon_headstage_pose_3d(
    cameras: Mapping[str, CameraModel],
    beacons_2d: Mapping[str, Sequence[tuple[float, float]]],
    template_3d: np.ndarray,
) -> tuple[np.ndarray, np.ndarray, float] | None:
    """Triangulate 3 headstage beacons across >=2 cameras and solve 6-DOF rigid head pose."""
    tpl = np.asarray(template_3d, dtype=np.float64).reshape(3, 3)
    usable = [c for c in beacons_2d if c in cameras and len(beacons_2d[c]) >= 3]
    if len(usable) < 2:
        return None
    world_pts, errors = [], []
    for idx in range(3):
        views = [
            (cameras[c], (float(beacons_2d[c][idx][0]), float(beacons_2d[c][idx][1])))
            for c in usable
        ]
        xyz, err = triangulate(views)
        if not np.all(np.isfinite(xyz)):
            return None
        world_pts.append(xyz)
        errors.append(err)
    obs = np.stack(world_pts, axis=0)
    c_tpl, c_obs = np.mean(tpl, axis=0), np.mean(obs, axis=0)
    u_mat, _s, vt_mat = np.linalg.svd((obs - c_obs).T @ (tpl - c_tpl))
    rot = u_mat @ np.diag([1.0, 1.0, float(np.linalg.det(u_mat @ vt_mat))]) @ vt_mat
    trans = c_obs - rot @ c_tpl
    rms = float(np.sqrt(np.mean(np.sum(((tpl @ rot.T + trans) - obs) ** 2, axis=1))))
    return rot, trans, max(rms, float(np.mean(errors)))


def suppress_commutator_tether_clutter(
    mask: np.ndarray,
    pred_xy: tuple[float, float],
    innov_cov_2x2: np.ndarray,
    *,
    commutator_xy: tuple[float, float] | None = None,
    body_radius_px: float = 14.0,
    chi2_gate: float = 16.0,
    ray_half_angle_rad: float = 0.45,
) -> np.ndarray:
    """(iv) Gate foreground by Kalman Mahalanobis ellipse and suppress tether-ray clutter."""
    binary = np.asarray(mask, dtype=bool)
    if not (math.isfinite(pred_xy[0]) and math.isfinite(pred_xy[1])) or not np.any(binary):
        return binary
    ys, xs = np.nonzero(binary)
    dx, dy = xs.astype(np.float64) - float(pred_xy[0]), ys.astype(np.float64) - float(pred_xy[1])
    base_cov = np.asarray(innov_cov_2x2, np.float64).reshape(2, 2)
    inv_c = np.linalg.inv(base_cov + (body_radius_px**2) * np.eye(2))
    mahal = dx * (inv_c[0, 0] * dx + inv_c[0, 1] * dy) + dy * (inv_c[1, 0] * dx + inv_c[1, 1] * dy)
    keep = mahal <= float(chi2_gate)
    if commutator_xy is not None:
        rx = float(commutator_xy[0]) - float(pred_xy[0])
        ry = float(commutator_xy[1]) - float(pred_xy[1])
        r_len = math.hypot(rx, ry)
        if r_len > 1e-3:
            rad = np.hypot(dx, dy)
            cos_a = (dx * (rx / r_len) + dy * (ry / r_len)) / np.maximum(rad, 1e-6)
            keep &= ~((rad > 1.3 * float(body_radius_px)) & (cos_a >= math.cos(ray_half_angle_rad)))
    gated = np.zeros_like(binary, dtype=bool)
    gated[ys[keep], xs[keep]] = True
    return gated if np.any(gated) else binary


def _segment_tethered_frames(
    frames: Sequence[np.ndarray],
    bg: np.ndarray,
    arena_mask: np.ndarray | None,
    radii: tuple[int, int],
    polarity: str,
    comm: tuple[float, float],
    led_cfg: tuple[bool, float],
) -> tuple[
    np.ndarray,
    np.ndarray,
    np.ndarray,
    np.ndarray,
    np.ndarray,
    np.ndarray,
    list[np.ndarray],
    list[np.ndarray],
]:
    n, (w_rad, b_rad), (use_leds, led_base) = len(frames), radii, led_cfg
    raw_cent, axes_ab = np.full((n, 2), np.nan), np.full((n, 2), np.nan)
    raw_theta, asym = np.full(n, np.nan), np.zeros(n)
    led_xy, led_az = np.full((n, 2), np.nan), np.full(n, np.nan)
    body_masks: list[np.ndarray] = []
    wire_masks: list[np.ndarray] = []
    pred_xy: tuple[float, float] | None = None
    for k in range(n):
        fg = signed_foreground(frames[k], bg, polarity=polarity)
        if arena_mask is not None:
            fg = fg * arena_mask.astype(np.float32)
        full_raw_m = fg >= max(otsu_threshold(fg), 0.18 * float(np.max(fg)), 1e-3)
        raw_m = full_raw_m
        if pred_xy is not None:
            raw_m = suppress_commutator_tether_clutter(
                raw_m, pred_xy, np.eye(2) * 36.0, commutator_xy=comm, body_radius_px=b_rad
            )
        body_m, _local_w = erase_tether_morphology(
            raw_m, wire_radius_px=w_rad, body_radius_px=b_rad
        )
        wire_m = np.asarray(full_raw_m & (~body_m), dtype=bool)
        xc, yc, maj, min_ax, ang, _edt = edt_torso_moments(
            body_m if np.any(body_m) else raw_m, fg, wire_cutoff_px=float(w_rad) + 0.5
        )
        if math.isfinite(xc) and math.isfinite(yc):
            raw_cent[k], axes_ab[k], raw_theta[k], pred_xy = (xc, yc), (maj, min_ax), ang, (xc, yc)
        if use_leds and (hs := detect_dual_led_headstage(frames[k], expected_baseline_px=led_base)):
            led_xy[k], led_az[k] = (hs.head_x, hs.head_y), hs.azimuth_rad
            asym[k] = 3.0 * math.cos(ang - hs.azimuth_rad) if math.isfinite(ang) else 0.0
        body_masks.append(body_m)
        wire_masks.append(wire_m)
    return raw_cent, axes_ab, raw_theta, asym, led_xy, led_az, body_masks, wire_masks


def _finalize_tethered_kinematics(
    frames: Sequence[np.ndarray],
    bg: np.ndarray,
    arena_mask: np.ndarray | None,
    sm_cent: np.ndarray,
    heading: np.ndarray,
    led_xy: np.ndarray,
    masks_bw: tuple[Sequence[np.ndarray], Sequence[np.ndarray]],
    radii: tuple[int, int],
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    n, (body_masks, wire_masks), (w_rad, b_rad) = len(sm_cent), masks_bw, radii
    snout, tail_b, motion_px = np.full((n, 2), np.nan), np.full((n, 2), np.nan), np.zeros(n)
    prev_luma, bg_noise = to_luma_float(frames[0]), max(4.0, 0.03 * float(np.ptp(bg)))
    wire_guard = disk_footprint(max(2, w_rad + 2))
    for k in range(n):
        c_pt = (float(sm_cent[k, 0]), float(sm_cent[k, 1]))
        sn_xy, tb_xy = detect_snout_and_tail_base(
            body_masks[k], c_pt, tail_open_radius=max(2, b_rad // 3), heading_rad=float(heading[k])
        )
        has_led = bool(np.all(np.isfinite(led_xy[k])))
        snout[k] = (float(led_xy[k, 0]), float(led_xy[k, 1])) if has_led else sn_xy
        tail_b[k] = tb_xy
        cur_luma = to_luma_float(frames[k])
        if k > 0:
            wire_excl = ndimage.binary_dilation(wire_masks[k] | wire_masks[k - 1], wire_guard)
            diff_m = (np.abs(cur_luma - prev_luma) > bg_noise) & (~wire_excl)
            if arena_mask is not None:
                diff_m &= arena_mask
            motion_px[k] = float(np.count_nonzero(diff_m))
        prev_luma = cur_luma
    return snout, tail_b, motion_px


def track_tethered_sequence(
    times_s: np.ndarray,
    frames: Sequence[np.ndarray],
    *,
    arena_mask: np.ndarray | None = None,
    wire_radius_px: int = 2,
    body_radius_px: int = 14,
    polarity: str = "dark_on_light",
    commutator_xy: tuple[float, float] | None = None,
    use_headstage_leds: bool = False,
    led_baseline_px: float = 12.0,
) -> dict[str, np.ndarray]:
    """Run the full (i)+(ii)+(iii)+(iv) de-cabled tethered-rodent tracking pipeline."""
    t_arr = np.asarray(times_s, dtype=np.float64).reshape(-1)
    n = min(len(t_arr), len(frames))
    if n == 0:
        e2 = np.empty((0, 2), dtype=np.float64)
        return {"centroid": e2, "snout": e2, "tail_base": e2, "is_freezing": np.zeros(0)}
    pct = 90.0 if polarity == "dark_on_light" else 10.0
    bg = estimate_percentile_background([frames[i] for i in range(0, n, max(1, n // 40))], pct)
    comm = commutator_xy if commutator_xy is not None else (0.5 * bg.shape[1], 0.0)
    radii, led_cfg = (wire_radius_px, body_radius_px), (use_headstage_leds, led_baseline_px)
    seg = _segment_tethered_frames(frames[:n], bg, arena_mask, radii, polarity, comm, led_cfg)
    raw_cent, axes_ab, raw_theta, asym, led_xy, led_az, body_masks, wire_masks = seg
    sm_state, _ = kalman_rts_smooth_2d(t_arr[:n], raw_cent, process_accel_std=550.0, meas_std=1.2)
    sm_cent = sm_state[:, :2]
    viterbi_h = disambiguate_head_tail_viterbi(sm_cent, raw_theta, asym)
    heading = np.where(np.isfinite(led_az), led_az, viterbi_h)
    snout, tail_b, motion_px = _finalize_tethered_kinematics(
        frames[:n], bg, arena_mask, sm_cent, heading, led_xy, (body_masks, wire_masks), radii
    )
    speed = np.hypot(sm_state[:, 2], sm_state[:, 3])
    area_tol = max(5.0, 0.04 * math.pi * body_radius_px**2)
    freezing = ((motion_px <= area_tol) & (speed <= 15.0)).astype(np.float64)
    if n >= 2:
        freezing[0] = freezing[1]
    out = {"centroid": sm_cent, "snout": snout, "tail_base": tail_b, "axes": axes_ab}
    out.update({"heading_rad": heading, "speed_px_s": speed, "motion_pixels": motion_px})
    out.update({"is_freezing": freezing, "led_head_xy": led_xy})
    return out
