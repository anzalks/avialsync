"""Species and behavioral-arena classical tracking presets (C4)."""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np
from scipy import ndimage, signal

from avialsync.core import analyzer_api as api
from avialsync.core.rois import WellGridROI, rasterize_roi

from . import segmentation as seg
from . import state_space as ss
from .de_cabling import track_tethered_sequence

_STYLES: tuple[str, ...] = ("solid", "dashed", "dotted", "dashdot")
_GLYPHS: tuple[str, ...] = ("circle", "square", "triangle", "diamond")


@dataclass(frozen=True, slots=True)
class PresetOutput:
    """Normalized 2D pose tracks, primary centroids, derived traces, and CVD-safe overlays."""

    bodyparts: tuple[str, ...]
    individuals: tuple[str, ...] | None
    tracks: dict[str, np.ndarray]
    primary_2d: np.ndarray
    derived: dict[str, np.ndarray]
    units: dict[str, str]
    triggers: dict[str, str]
    overlays: dict[int, api.PluginFrameOverlay]


def _pack(xy: np.ndarray, lik: np.ndarray | float = 1.0) -> np.ndarray:
    out = np.full((len(xy), 3), np.nan, dtype=np.float64)
    out[:, :2] = xy
    valid = np.all(np.isfinite(xy), axis=1)
    vals = float(lik) if isinstance(lik, (int, float)) else np.asarray(lik, np.float64)[valid]
    out[valid, 2] = vals
    return out


def _speed(times_s: np.ndarray, xy: np.ndarray) -> np.ndarray:
    spd = np.zeros(len(times_s), dtype=np.float64)
    if len(times_s) >= 2:
        dt, dxy = np.maximum(1e-6, np.diff(times_s)), np.diff(xy, axis=0)
        step = np.where(np.all(np.isfinite(dxy), axis=1), np.hypot(dxy[:, 0], dxy[:, 1]) / dt, 0.0)
        spd[1:], spd[0] = step, step[0]
    return spd


def _sample_bg(frames: Sequence[np.ndarray], polarity: str) -> np.ndarray:
    step = max(1, len(frames) // 35)
    pct = 10.0 if polarity == "light_on_dark" else 90.0
    return seg.estimate_percentile_background([frames[i] for i in range(0, len(frames), step)], pct)


def _overlays(
    xy_3d: np.ndarray,
    headings: np.ndarray | None,
    axes_2d: np.ndarray,
    labels: Sequence[str],
    v_len: float = 0.0,
    glyph: str | None = None,
) -> dict[int, api.PluginFrameOverlay]:
    n_f, m_t, _ = xy_3d.shape
    overlays: dict[int, api.PluginFrameOverlay] = {}
    for k in range(n_f):
        act = [i for i in range(m_t) if np.all(np.isfinite(xy_3d[k, i]))]
        if act:
            ells, vecs = [], []
            for i in act:
                cx, cy = float(xy_3d[k, i, 0]), float(xy_3d[k, i, 1])
                rp = 0.0 if headings is None else float(headings[k, i])
                psi = rp if math.isfinite(rp) else 0.0
                maj = float(axes_2d[k, 0]) if math.isfinite(float(axes_2d[k, 0])) else 14.0
                mnr = float(axes_2d[k, 1]) if math.isfinite(float(axes_2d[k, 1])) else 8.0
                st, gl = _STYLES[i % 4], glyph or _GLYPHS[i % 4]
                ells.append(api.OverlayEllipse(cx, cy, maj, mnr, psi, labels[i], st, gl, i))
                if v_len > 0.0:
                    tx, ty = cx + v_len * math.cos(psi), cy + v_len * math.sin(psi)
                    vecs.append(api.OverlayVector(cx, cy, tx, ty, "", i))
            overlays[k] = api.PluginFrameOverlay(ellipses=tuple(ells), vectors=tuple(vecs))
    return overlays


def _filter_2d(
    times_s: np.ndarray, raw_xy: np.ndarray, scores: Sequence[np.ndarray], m: str, ori: np.ndarray
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    valid = np.flatnonzero(np.all(np.isfinite(raw_xy), axis=1))
    if valid.size == 0:
        z = np.zeros(len(times_s), dtype=np.float64)
        return raw_xy.copy(), z, z
    if m == "particle":
        init = (float(raw_xy[valid[0], 0]), float(raw_xy[valid[0], 1]))
        pos, _ = ss.particle_filter_track_2d(times_s, scores, init, n_particles=320)
    elif m == "ctrv":
        pos = ss.ekf_ctrv_track(times_s, raw_xy, orientations=ori)[:, :2]
    elif m == "imm":
        imm = ss.imm_track_2d(times_s, raw_xy)
        return imm.positions, imm.freezing_prob, imm.bout_prob
    else:
        kind = "ca" if m == "ca" else "cv"
        pos = ss.kalman_rts_smooth_2d(times_s, raw_xy, model=kind)[0][:, :2]
    imm = ss.imm_track_2d(times_s, pos)
    return pos, imm.freezing_prob, imm.bout_prob


def _well_batch(
    times_s: np.ndarray, frames: Sequence[np.ndarray], wg: WellGridROI, pol: str, bl: bool
) -> PresetOutput:
    n, bg = len(frames), _sample_bg(frames, pol)
    slices: list[tuple[str, slice, slice, np.ndarray]] = []
    for w_roi in wg.well_circles():
        full_m = rasterize_roi(w_roi, bg.shape[:2])
        ys, xs = np.nonzero(full_m)
        if ys.size:
            sy = slice(int(np.min(ys)), int(np.max(ys)) + 1)
            sx = slice(int(np.min(xs)), int(np.max(xs)) + 1)
            slices.append((w_roi.label, sy, sx, full_m[sy, sx]))
    m_w = len(slices)
    raw_xy = np.full((n, m_w, 2), np.nan, dtype=np.float64)
    for k in range(n):
        fn = seg.beer_lambert_contrast if bl else seg.signed_foreground
        fg = fn(frames[k], bg, pol)
        for wi, (_lbl, sy, sx, sub_m) in enumerate(slices):
            patch = fg[sy, sx] * sub_m.astype(np.float32)
            p_max = float(np.max(patch)) if patch.size else 0.0
            if p_max > 1e-4:
                if b := seg.extract_blob_features(patch >= 0.4 * p_max, patch, min_area=3):
                    b0 = b[0]
                    raw_xy[k, wi] = (
                        b0.centroid_x + (sx.start or 0),
                        b0.centroid_y + (sy.start or 0),
                    )
    inds = tuple(w[0] for w in slices)
    tracks, derived, units, sm_all = {}, {}, {}, np.full_like(raw_xy, np.nan)
    for wi, lbl in enumerate(inds):
        imm = ss.imm_track_2d(times_s, raw_xy[:, wi, :])
        sm_all[:, wi, :], tracks[f"{lbl}:centroid"] = imm.positions, _pack(imm.positions, 1.0)
        derived[f"{lbl}_speed_px_s"], units[f"{lbl}_speed_px_s"] = (
            _speed(times_s, imm.positions),
            "px/s",
        )
        derived[f"{lbl}_bout_prob"], units[f"{lbl}_bout_prob"] = imm.bout_prob, ""
    ov = _overlays(sm_all, None, np.tile([[8.0, 5.0]], (n, 1)), inds)
    return PresetOutput(("centroid",), inds, tracks, sm_all, derived, units, {}, ov)


def _wing_ang(lat_s: np.ndarray, lon_s: np.ndarray, sgn: float) -> float:
    if not lat_s.size:
        return 15.0
    denom = max(1e-3, -float(np.mean(lon_s)))
    return abs(math.degrees(math.atan2(sgn * float(np.mean(lat_s)), denom)))


def _fly_wings(
    wing_m: np.ndarray, cx: float, cy: float, hd: float, maj: float
) -> tuple[tuple[float, float], tuple[float, float], float, float]:
    ux, uy = math.cos(hd), math.sin(hd)
    nx, ny = -uy, ux
    wl_d = (cx - 0.4 * maj * ux + 0.3 * maj * nx, cy - 0.4 * maj * uy + 0.3 * maj * ny)
    wr_d = (cx - 0.4 * maj * ux - 0.3 * maj * nx, cy - 0.4 * maj * uy - 0.3 * maj * ny)
    wy, wx = np.nonzero(wing_m)
    dx, dy = wx.astype(np.float64) - cx, wy.astype(np.float64) - cy
    near = (np.hypot(dx, dy) > 1.5) & (np.hypot(dx, dy) <= max(18.0, 1.8 * maj))
    if not np.any(near):
        return wl_d, wr_d, 12.0, 12.0
    dx, dy = dx[near], dy[near]
    lat, lon = dx * nx + dy * ny, dx * ux + dy * uy
    li, ri = np.flatnonzero(lat >= 0.5), np.flatnonzero(lat <= -0.5)
    wl = (cx + float(np.mean(dx[li])), cy + float(np.mean(dy[li]))) if li.size else wl_d
    wr = (cx + float(np.mean(dx[ri])), cy + float(np.mean(dy[ri]))) if ri.size else wr_d
    return wl, wr, _wing_ang(lat[li], lon[li], 1.0), _wing_ang(lat[ri], lon[ri], -1.0)


def _populate_fly(
    times_s: np.ndarray, t_ol: Any, w_masks: Sequence[np.ndarray], pfx: Any, out_d: Any
) -> tuple[np.ndarray, np.ndarray]:
    n, (traj_i, ori_i, lik_i), (tp, dp), (tracks, derived, units) = len(times_s), t_ol, pfx, out_d
    xy = ss.kalman_rts_smooth_2d(times_s, traj_i, process_accel_std=750.0, meas_std=1.2)[0][:, :2]
    hd = seg.disambiguate_head_tail_viterbi(xy, ori_i, np.zeros(n))
    uv = np.column_stack([np.cos(hd), np.sin(hd)])
    wl_xy, wr_xy = np.full((n, 2), np.nan), np.full((n, 2), np.nan)
    wl_a, wr_a = np.zeros(n), np.zeros(n)
    for k in range(n):
        if np.all(np.isfinite(xy[k])):
            res_w = _fly_wings(w_masks[k], float(xy[k, 0]), float(xy[k, 1]), float(hd[k]), 10.0)
            wl_xy[k], wr_xy[k], wl_a[k], wr_a[k] = res_w
    parts = ("centroid", "head", "tail", "wing_left", "wing_right")
    for pn, arr in zip(parts, (xy, xy + 5.0 * uv, xy - 5.0 * uv, wl_xy, wr_xy), strict=True):
        tracks[f"{tp}{pn}"] = _pack(arr, lik_i)
    derived[f"{dp}speed_px_s"], units[f"{dp}speed_px_s"] = _speed(times_s, xy), "px/s"
    derived[f"{dp}wing_left_angle_deg"], units[f"{dp}wing_left_angle_deg"] = wl_a, "deg"
    derived[f"{dp}wing_right_angle_deg"], units[f"{dp}wing_right_angle_deg"] = wr_a, "deg"
    return xy, hd


def run_flies_walking(
    times_s: np.ndarray,
    frames: Sequence[np.ndarray],
    *,
    arena_mask: np.ndarray | None = None,
    well_grid: WellGridROI | None = None,
    polarity: str = "dark_on_light",
    max_animals: int = 1,
) -> PresetOutput:
    """Beer-Lambert + body/wing hysteresis + EM-GMM collision splitting for walking flies."""
    if well_grid is not None:
        return _well_batch(times_s, frames, well_grid, polarity, bl=True)
    n, m_t, bg = len(frames), max(1, int(max_animals)), _sample_bg(frames, polarity)
    f_blobs, b_masks, w_masks, weights = [], [], [], []
    for k in range(n):
        od = seg.beer_lambert_contrast(frames[k], bg, polarity)
        if arena_mask is not None:
            od = od * arena_mask.astype(np.float32)
        hi = max(seg.otsu_threshold(od), 0.32 * float(np.max(od)), 1e-3)
        full_m = seg.hysteresis_threshold_mask(od, 0.38 * hi, hi, arena_mask=arena_mask)
        body_m = seg.clean_foreground_mask(od >= hi, open_radius=1, close_radius=1)
        f_blobs.append(seg.extract_blob_features(body_m, od, min_area=4))
        b_masks.append(body_m)
        w_masks.append(full_m & (~body_m))
        weights.append(od)
    linked = ss.link_multi_target_tracks(times_s, f_blobs, b_masks, weights, n_targets=m_t)
    traj, orient, lik = linked
    inds = None if m_t == 1 else tuple(f"ind{i + 1}" for i in range(m_t))
    out_d: tuple[dict[str, np.ndarray], dict[str, np.ndarray], dict[str, str]] = ({}, {}, {})
    tracks, derived, units = out_d
    headings = np.zeros((n, m_t), dtype=np.float64)
    for i in range(m_t):
        pfx = ("", "") if inds is None else (f"{inds[i]}:", f"{inds[i]}_")
        t_i = (traj[:, i, :], orient[:, i], lik[:, i])
        traj[:, i, :], headings[:, i] = _populate_fly(times_s, t_i, w_masks, pfx, out_d)
    ov = _overlays(traj, headings, np.tile([[10.0, 5.0]], (n, 1)), inds or ("fly",), 8.0)
    parts = ("centroid", "head", "tail", "wing_left", "wing_right")
    return PresetOutput(parts, inds, tracks, traj, derived, units, {}, ov)


def _wing_sec(
    img: np.ndarray, hxy_r: tuple[float, float, float], rad: np.ndarray, ang: np.ndarray, s: float
) -> tuple[float, tuple[float, float]]:
    hx, hy, r_max = hxy_r
    tg = -0.5 * math.pi + s * np.radians(ang)[:, None]
    ys, xs = (hy + rad[None, :] * np.sin(tg)).ravel(), (hx + rad[None, :] * np.cos(tg)).ravel()
    sampled = ndimage.map_coordinates(img, np.vstack([ys, xs]), order=1)
    prof = np.mean(sampled.reshape(len(ang), len(rad)), axis=1)
    prof -= float(np.min(prof))
    p_m = float(np.max(prof))
    above = np.flatnonzero(prof >= 0.45 * p_m) if p_m > 1e-3 else np.array([0])
    amp = float(ang[int(above[-1])]) if above.size else 12.0
    tip_t = -0.5 * math.pi + s * math.radians(amp)
    return amp, (hx + 0.85 * r_max * math.cos(tip_t), hy + 0.85 * r_max * math.sin(tip_t))


def run_flies_tethered_wba(
    times_s: np.ndarray, frames: Sequence[np.ndarray], *, polarity: str = "light_on_dark"
) -> PresetOutput:
    """Polar annular-sector scan extracting tethered-flight WBA_L, WBA_R, Delta_WBA, and Hz."""
    n, lumas = len(frames), [seg.to_luma_float(f) for f in frames]
    h, w = lumas[0].shape[:2]
    hx, hy, r_max = 0.5 * w, 0.5 * h, 0.38 * min(h, w)
    radii, ang_deg = np.linspace(0.32 * r_max, 0.92 * r_max, 12), np.linspace(12.0, 155.0, 72)
    wba_l, wba_r, tip_l, tip_r = np.zeros(n), np.zeros(n), np.zeros((n, 2)), np.zeros((n, 2))
    thorax, overlays = np.tile(np.array([[hx, hy]], dtype=np.float64), (n, 1)), {}
    for k in range(n):
        img = (float(np.max(lumas[k])) - lumas[k]) if polarity == "dark_on_light" else lumas[k]
        wba_l[k], tip_l[k] = _wing_sec(img, (hx, hy, r_max), radii, ang_deg, -1.0)
        wba_r[k], tip_r[k] = _wing_sec(img, (hx, hy, r_max), radii, ang_deg, 1.0)
        tl, tr = (float(tip_l[k, 0]), float(tip_l[k, 1])), (float(tip_r[k, 0]), float(tip_r[k, 1]))
        pl = api.OverlayPolyline(((hx, hy), tl), False, "L", "solid", 0)
        pr = api.OverlayPolyline(((hx, hy), tr), False, "R", "dashed", 1)
        overlays[k] = api.PluginFrameOverlay(polylines=(pl, pr))
    freq_hz = np.zeros(n, dtype=np.float64)
    if n >= 6:
        mw = 0.5 * (wba_l + wba_r)
        phase = np.unwrap(np.angle(signal.hilbert(mw - float(np.mean(mw)))))
        denom = 2.0 * math.pi * np.maximum(1e-6, np.gradient(times_s))
        freq_hz = np.clip(np.abs(np.gradient(phase) / denom), 0.0, 500.0)
    parts = ("thorax", "wing_left_tip", "wing_right_tip")
    tracks = {k: _pack(v) for k, v in zip(parts, (thorax, tip_l, tip_r), strict=True)}
    derived = {"wba_left_deg": wba_l, "wba_right_deg": wba_r, "delta_wba_deg": wba_l - wba_r}
    derived["stroke_freq_hz"] = freq_hz
    units = dict.fromkeys(("wba_left_deg", "wba_right_deg", "delta_wba_deg"), "deg")
    units["stroke_freq_hz"] = "Hz"
    return PresetOutput(parts, None, tracks, thorax[:, None, :], derived, units, {}, overlays)


def _eye_vergence(fg: np.ndarray, head_xy: tuple[float, float]) -> float:
    h, w = fg.shape[:2]
    hx, hy = int(round(head_xy[0])), int(round(head_xy[1]))
    patch = fg[max(0, hy - 12) : min(h, hy + 13), max(0, hx - 12) : min(w, hx + 13)]
    if (p_max := float(np.max(patch)) if patch.size else 0.0) > 1e-3:
        for frac in (0.84, 0.72, 0.60):
            if len(b := seg.extract_blob_features(patch >= frac * p_max, patch, min_area=2)) >= 2:
                d_rad = b[0].orientation_rad - b[1].orientation_rad
                return float(abs(math.degrees((d_rad + 0.5 * math.pi) % math.pi - 0.5 * math.pi)))
    return 0.0


def _trace_larva(
    fgs: Sequence[np.ndarray], head_sm: np.ndarray, tail_dir: np.ndarray, n_seg: int
) -> tuple[np.ndarray, np.ndarray, np.ndarray, dict[int, api.PluginFrameOverlay]]:
    n = len(fgs)
    skels = np.full((n, n_seg + 1, 2), np.nan)
    tip_deg, verg, overlays = np.zeros(n), np.zeros(n), {}
    for k in range(n):
        if np.all(np.isfinite(head_sm[k])):
            h_pt = (float(head_sm[k, 0]), float(head_sm[k, 1]))
            sk = seg.trace_arc_midline_skeleton(fgs[k], h_pt, float(tail_dir[k]), n_segments=n_seg)
            skels[k] = sk
            ba = math.atan2(sk[2, 1] - sk[0, 1], sk[2, 0] - sk[0, 0])
            ta = math.atan2(sk[-1, 1] - sk[-3, 1], sk[-1, 0] - sk[-3, 0])
            tip_deg[k] = math.degrees((ta - ba + math.pi) % (2.0 * math.pi) - math.pi)
            verg[k] = _eye_vergence(fgs[k], h_pt)
            pts = tuple((float(p[0]), float(p[1])) for p in sk if np.all(np.isfinite(p)))
            ell = api.OverlayEllipse(h_pt[0], h_pt[1], 7.0, 5.0, ba + math.pi, label="larva")
            poly = (api.OverlayPolyline(pts, label="tail"),) if len(pts) >= 2 else ()
            overlays[k] = api.PluginFrameOverlay((ell,), poly)
    return skels, tip_deg, verg, overlays


def run_zebrafish_larval(
    times_s: np.ndarray,
    frames: Sequence[np.ndarray],
    *,
    arena_mask: np.ndarray | None = None,
    well_grid: WellGridROI | None = None,
    polarity: str = "dark_on_light",
    tail_segments: int = 10,
) -> PresetOutput:
    """Swim-bladder peak + 7..15-segment arc-stepping tail skeleton + IMM bouts + eye vergence."""
    if well_grid is not None:
        return _well_batch(times_s, frames, well_grid, polarity, bl=False)
    n, n_seg, bg = len(frames), int(np.clip(tail_segments, 7, 15)), _sample_bg(frames, polarity)
    head_raw, tail_dir, fgs = np.full((n, 2), np.nan), np.zeros(n), []
    for k in range(n):
        fg = seg.signed_foreground(frames[k], bg, polarity)
        if arena_mask is not None:
            fg = fg * arena_mask.astype(np.float32)
        fgs.append(fg)
        sm_fg = ndimage.gaussian_filter(fg, sigma=1.4)
        if (peak := float(np.max(sm_fg)) if sm_fg.size else 0.0) > 1e-3:
            py, px = divmod(int(np.argmax(sm_fg)), sm_fg.shape[1])
            head_raw[k] = (float(px), float(py))
            if blobs := seg.extract_blob_features(fg >= 0.18 * peak, fg, min_area=5):
                tail_dir[k] = math.atan2(blobs[0].centroid_y - py, blobs[0].centroid_x - px)
    imm = ss.imm_track_2d(times_s, head_raw)
    skels, tip_deg, verg, ov = _trace_larva(fgs, imm.positions, tail_dir, n_seg)
    parts = ("head", *(f"tail_{s}" for s in range(1, n_seg + 1)))
    tracks = {pname: _pack(skels[:, idx, :]) for idx, pname in enumerate(parts)}
    dt_g = np.maximum(1e-6, np.gradient(times_s)) if n >= 2 else np.ones(max(1, n))
    vigor = np.abs(np.gradient(tip_deg) / dt_g) if n >= 2 else np.zeros(n)
    bouts = ((imm.bout_prob >= 0.45) | (vigor >= 80.0)).astype(np.float64)
    derived = {"speed_px_s": _speed(times_s, imm.positions), "tail_tip_angle_deg": tip_deg}
    derived.update({"tail_vigor_deg_s": vigor, "bout_prob": imm.bout_prob, "vergence_deg": verg})
    derived.update({"freezing_prob": imm.freezing_prob, "bout_events": bouts})
    units = {"speed_px_s": "px/s", "tail_tip_angle_deg": "deg", "tail_vigor_deg_s": "deg/s"}
    units["vergence_deg"] = "deg"
    p2d, trig = imm.positions[:, None, :], {"bout_events": "sparse_events"}
    return PresetOutput(parts, None, tracks, p2d, derived, units, trig, ov)


def _eztrack_motion(
    lumas: Sequence[np.ndarray], masks: Sequence[np.ndarray], arena_m: np.ndarray | None
) -> np.ndarray:
    n, motion_px, samples, guard = len(lumas), np.zeros(len(lumas)), [], seg.disk_footprint(5)
    for k in range(1, min(n, 25)):
        empty = ~ndimage.binary_dilation(masks[k] | masks[k - 1], guard)
        if np.any(empty):
            samples.append(float(np.percentile(np.abs(lumas[k] - lumas[k - 1])[empty], 99.5)))
    tau = max(float(np.median(samples)) * 1.25 if samples else 5.0, 2.0)
    for k in range(1, n):
        diff_m = np.abs(lumas[k] - lumas[k - 1]) > tau
        if arena_m is not None:
            diff_m &= arena_m
        motion_px[k] = float(np.count_nonzero(diff_m))
    if n >= 2:
        motion_px[0] = motion_px[1]
    return motion_px


def run_rodent_wireless(
    times_s: np.ndarray,
    frames: Sequence[np.ndarray],
    *,
    arena_mask: np.ndarray | None = None,
    polarity: str = "dark_on_light",
    filter_model: str = "kalman",
) -> PresetOutput:
    """Wireless rodent: glint-proof water maze, 16-bit texture albino mode, and EzTrack freezing."""
    n, bg = len(frames), _sample_bg(frames, polarity)
    tex_s = [seg.local_texture_variance(frames[i]) for i in range(0, n, max(1, n // 35))]
    bg_var = seg.estimate_percentile_background(tex_s, 50.0)
    raw_xy, raw_ori, asym = np.full((n, 2), np.nan), np.full(n, np.nan), np.zeros(n)
    axes, masks, scores = np.full((n, 2), 16.0), [], []
    is_alb = polarity == "low_contrast_albino"
    alb_fn, sig_fn = seg.albino_on_bedding_contrast, seg.signed_foreground
    for k in range(n):
        fg = alb_fn(frames[k], bg, bg_var) if is_alb else sig_fn(frames[k], bg, polarity)
        if arena_mask is not None:
            fg = fg * arena_mask.astype(np.float32)
        scores.append(fg)
        thr = max(seg.otsu_threshold(fg), 0.25 * float(np.max(fg)), 1e-4)
        m_k = seg.clean_foreground_mask(fg >= thr, open_radius=2, close_radius=3)
        masks.append(m_k)
        if blobs := seg.extract_blob_features(m_k, fg, min_area=12):
            b0, (y0, y1, x0, x1) = blobs[0], blobs[0].bbox
            raw_xy[k], raw_ori[k] = (b0.centroid_x, b0.centroid_y), b0.orientation_rad
            axes[k] = (b0.major_axis, b0.minor_axis)
            asym[k] = seg.blob_head_tail_asymmetry(m_k[y0:y1, x0:x1], b0)
    cent_sm, freeze_p, _ = _filter_2d(times_s, raw_xy, scores, filter_model, raw_ori)
    heading = seg.disambiguate_head_tail_viterbi(cent_sm, raw_ori, asym)
    snout, tail_b = np.full((n, 2), np.nan), np.full((n, 2), np.nan)
    sn_fn = seg.detect_snout_and_tail_base
    for k in range(n):
        c_pt, hd_k = (float(cent_sm[k, 0]), float(cent_sm[k, 1])), float(heading[k])
        snout[k], tail_b[k] = sn_fn(masks[k], c_pt, tail_open_radius=3, heading_rad=hd_k)
    ov = _overlays(cent_sm[:, None, :], heading[:, None], axes, ("rodent",), 12.0)
    motion_px = _eztrack_motion([seg.to_luma_float(f) for f in frames], masks, arena_mask)
    spd = _speed(times_s, cent_sm)
    tracks = {"snout": _pack(snout), "centroid": _pack(cent_sm), "tail_base": _pack(tail_b)}
    f_score = np.maximum(np.exp(-motion_px / 18.0), freeze_p)
    derived = {"speed_px_s": spd, "motion_pixels": motion_px, "freezing_score": f_score}
    derived["is_freezing"] = ((motion_px <= 10.0) & (spd <= 15.0)).astype(np.float64)
    units, trig = {"speed_px_s": "px/s", "motion_pixels": "px"}, {"is_freezing": "sparse_events"}
    parts, p2d = ("snout", "centroid", "tail_base"), cent_sm[:, None, :]
    return PresetOutput(parts, None, tracks, p2d, derived, units, trig, ov)


def run_rodent_tethered_ephys(
    times_s: np.ndarray,
    frames: Sequence[np.ndarray],
    *,
    arena_mask: np.ndarray | None = None,
    polarity: str = "dark_on_light",
    wire_radius_px: int = 2,
    body_radius_px: int = 14,
    headstage_leds: bool = False,
) -> PresetOutput:
    """De-cabled (i)-(iv) tethered rodent tracker with wire-immune freezing and LED beacons."""
    kw: dict[str, Any] = {"arena_mask": arena_mask, "polarity": polarity}
    kw.update({"wire_radius_px": wire_radius_px, "body_radius_px": body_radius_px})
    res = track_tethered_sequence(times_s, frames, use_headstage_leds=headstage_leds, **kw)
    cent, heading = res["centroid"], res["heading_rad"]
    ov = _overlays(cent[:, None, :], heading[:, None], res["axes"], ("tethered",), 14.0, "diamond")
    tracks = {"snout": _pack(res["snout"]), "centroid": _pack(cent)}
    tracks["tail_base"] = _pack(res["tail_base"])
    parts: tuple[str, ...] = ("snout", "centroid", "tail_base")
    if headstage_leds and np.any(np.isfinite(res["led_head_xy"])):
        tracks["headstage"] = _pack(res["led_head_xy"])
        parts = ("snout", "centroid", "tail_base", "headstage")
    derived = {"speed_px_s": res["speed_px_s"], "head_azimuth_deg": np.degrees(heading)}
    derived.update({"motion_pixels": res["motion_pixels"], "is_freezing": res["is_freezing"]})
    units = {"speed_px_s": "px/s", "head_azimuth_deg": "deg", "motion_pixels": "px"}
    p2d, trig = cent[:, None, :], {"is_freezing": "sparse_events"}
    return PresetOutput(parts, None, tracks, p2d, derived, units, trig, ov)
