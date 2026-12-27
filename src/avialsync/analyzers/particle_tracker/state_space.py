"""Mathematical and state-space tracking engine (C2 — "Particle Tracker" paradigm)."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np
from scipy import ndimage, optimize

from avialsync.core.calibration import CameraModel, epipolar_curve, triangulate

from .segmentation import BlobFeature


@dataclass(frozen=True, slots=True)
class IMMResult:
    """Smoothed trajectories and mode posteriors from the 3-mode IMM filter."""

    positions: np.ndarray
    velocities: np.ndarray
    mode_probs: np.ndarray
    freezing_prob: np.ndarray
    bout_prob: np.ndarray


def _linear_kf_mats(dt: float, model: str, accel_std: float) -> tuple[np.ndarray, np.ndarray]:
    h, q = max(1e-6, float(dt)), float(accel_std) ** 2
    if model == "ca":
        h2 = 0.5 * h * h
        f_mat = np.eye(6, dtype=np.float64)
        f_mat[0, 2] = f_mat[1, 3] = f_mat[2, 4] = f_mat[3, 5] = h
        f_mat[0, 4] = f_mat[1, 5] = h2
        h3 = h2 * h / 6.0
        g = np.array([[h3, 0.0], [0.0, h3], [h2, 0.0], [0.0, h2], [h, 0.0], [0.0, h]])
        return f_mat, q * (g @ g.T) + 1e-6 * np.eye(6)
    f_mat = np.eye(4, dtype=np.float64)
    f_mat[0, 2] = f_mat[1, 3] = h
    q_1d = np.array([[0.25 * h**4, 0.5 * h**3], [0.5 * h**3, h * h]], dtype=np.float64) * q
    q_mat = np.zeros((4, 4), dtype=np.float64)
    q_mat[np.ix_([0, 2], [0, 2])] = q_mat[np.ix_([1, 3], [1, 3])] = q_1d
    return f_mat, q_mat + 1e-6 * np.eye(4)


def kalman_rts_smooth_2d(
    times_s: np.ndarray,
    measurements: np.ndarray,
    *,
    model: str = "cv",
    process_accel_std: float = 650.0,
    meas_std: float = 1.5,
    gate_chi2: float = 144.0,
) -> tuple[np.ndarray, np.ndarray]:
    """Run a VFR-exact 2D CV/CA Kalman filter and offline Rauch-Tung-Striebel smoother."""
    t_arr = np.asarray(times_s, dtype=np.float64).reshape(-1)
    z_arr = np.asarray(measurements, dtype=np.float64).reshape(len(t_arr), 2)
    n, dim, valid = len(t_arr), (6 if model == "ca" else 4), None
    if n == 0:
        return np.empty((0, dim), dtype=np.float64), np.empty(0, dtype=np.float64)
    valid = np.flatnonzero(np.all(np.isfinite(z_arr), axis=1))
    if valid.size == 0:
        return np.full((n, dim), np.nan), np.full(n, np.nan)
    h_mat, r_mat = np.zeros((2, dim)), (float(meas_std) ** 2) * np.eye(2)
    h_mat[0, 0] = h_mat[1, 1] = 1.0
    x_f, p_f = np.zeros((n, dim)), np.zeros((n, dim, dim))
    x_p, p_p, f_l = np.zeros((n, dim)), np.zeros((n, dim, dim)), np.zeros((n, dim, dim))
    p_diag = [25.0, 25.0, 1e5, 1e5, 1e6, 1e6][:dim]
    x_cur, p_cur = np.zeros(dim), np.diag(p_diag)
    x_cur[:2] = z_arr[valid[0]]
    for k in range(n):
        if k > 0:
            f_k, q_k = _linear_kf_mats(float(t_arr[k] - t_arr[k - 1]), model, process_accel_std)
            f_l[k], x_cur, p_cur = f_k, f_k @ x_cur, f_k @ p_cur @ f_k.T + q_k
        x_p[k], p_p[k] = x_cur, p_cur
        if np.all(np.isfinite(z_arr[k])):
            innov, s_mat = z_arr[k] - h_mat @ x_cur, h_mat @ p_cur @ h_mat.T + r_mat
            if k <= valid[0] or float(innov @ np.linalg.solve(s_mat, innov)) <= gate_chi2:
                k_gain = p_cur @ h_mat.T @ np.linalg.inv(s_mat)
                x_cur, p_cur = x_cur + k_gain @ innov, (np.eye(dim) - k_gain @ h_mat) @ p_cur
        x_f[k], p_f[k] = x_cur, p_cur
    x_s, p_s = x_f.copy(), p_f.copy()
    for k in range(n - 2, -1, -1):
        c_g = p_f[k] @ f_l[k + 1].T @ np.linalg.pinv(p_p[k + 1])
        x_s[k] = x_f[k] + c_g @ (x_s[k + 1] - x_p[k + 1])
        p_s[k] = p_f[k] + c_g @ (p_s[k + 1] - p_p[k + 1]) @ c_g.T
    return x_s, p_s[:, 0, 0] + p_s[:, 1, 1]


def _ctrv_predict(state: np.ndarray, dt: float) -> tuple[np.ndarray, np.ndarray]:
    x, y, v, psi, omega = (float(state[i]) for i in range(5))
    h, j_mat = max(1e-6, float(dt)), np.eye(5, dtype=np.float64)
    psi_n = psi + omega * h
    if abs(omega) > 1e-4:
        sd, cd = math.sin(psi_n) - math.sin(psi), math.cos(psi_n) - math.cos(psi)
        dx, dy = (v / omega) * sd, -(v / omega) * cd
        j_mat[0, 2], j_mat[0, 3] = sd / omega, (v / omega) * cd
        j_mat[0, 4], j_mat[1, 2] = (v * h * math.cos(psi_n) - dx) / omega, -cd / omega
        j_mat[1, 3], j_mat[1, 4] = (v / omega) * sd, (v * h * math.sin(psi_n) - dy) / omega
    else:
        dx, dy = v * math.cos(psi) * h, v * math.sin(psi) * h
        j_mat[0, 2], j_mat[0, 3] = math.cos(psi) * h, -v * math.sin(psi) * h
        j_mat[1, 2], j_mat[1, 3] = math.sin(psi) * h, v * math.cos(psi) * h
    j_mat[3, 4] = h
    wrap = (psi_n + math.pi) % (2.0 * math.pi) - math.pi
    return np.array([x + dx, y + dy, v, wrap, omega]), j_mat


def ekf_ctrv_track(
    times_s: np.ndarray,
    measurements: np.ndarray,
    *,
    orientations: np.ndarray | None = None,
    sigma_v: float = 450.0,
    sigma_omega: float = 12.0,
    sigma_pos: float = 1.5,
    sigma_psi: float = 0.35,
) -> np.ndarray:
    """Extended Kalman Filter with Constant Turn-Rate and Velocity (CTRV unicycle) dynamics."""
    t_arr = np.asarray(times_s, dtype=np.float64).reshape(-1)
    z_pos = np.asarray(measurements, dtype=np.float64).reshape(len(t_arr), 2)
    n = len(t_arr)
    if n == 0:
        return np.empty((0, 5), dtype=np.float64)
    valid = np.flatnonzero(np.all(np.isfinite(z_pos), axis=1))
    if valid.size == 0:
        return np.full((n, 5), np.nan, dtype=np.float64)
    psi_obs = None if orientations is None else np.asarray(orientations, np.float64).reshape(n)
    i0 = int(valid[0])
    psi0 = float(psi_obs[i0]) if (psi_obs is not None and np.isfinite(psi_obs[i0])) else 0.0
    x_cur = np.array([z_pos[i0, 0], z_pos[i0, 1], 0.0, psi0, 0.0], dtype=np.float64)
    p_cur, out = np.diag([16.0, 16.0, 1e5, 2.0, 25.0]), np.zeros((n, 5), dtype=np.float64)
    for k in range(n):
        if k > 0:
            dt = max(1e-6, float(t_arr[k] - t_arr[k - 1]))
            x_cur, j_f = _ctrv_predict(x_cur, dt)
            q_d = [0.25 * dt**2, 0.25 * dt**2, (sigma_v * dt) ** 2, 1e-4, (sigma_omega * dt) ** 2]
            p_cur = j_f @ p_cur @ j_f.T + np.diag(q_d)
        if np.all(np.isfinite(z_pos[k])):
            use_psi = psi_obs is not None and np.isfinite(psi_obs[k])
            h_mat = np.zeros((3 if use_psi else 2, 5), dtype=np.float64)
            h_mat[0, 0] = h_mat[1, 1] = 1.0
            if use_psi and psi_obs is not None:
                h_mat[2, 3] = 1.0
                r_mat = np.diag([sigma_pos**2, sigma_pos**2, sigma_psi**2])
                dpsi = (float(psi_obs[k]) - x_cur[3] + math.pi) % (2.0 * math.pi) - math.pi
                innov = np.array([z_pos[k, 0] - x_cur[0], z_pos[k, 1] - x_cur[1], dpsi])
            else:
                r_mat, innov = np.diag([sigma_pos**2, sigma_pos**2]), z_pos[k] - x_cur[:2]
            k_gain = p_cur @ h_mat.T @ np.linalg.inv(h_mat @ p_cur @ h_mat.T + r_mat)
            x_cur = x_cur + k_gain @ innov
            x_cur[3] = (x_cur[3] + math.pi) % (2.0 * math.pi) - math.pi
            p_cur = (np.eye(5) - k_gain @ h_mat) @ p_cur
        out[k] = x_cur
    return out


def imm_track_2d(
    times_s: np.ndarray, measurements: np.ndarray, *, meas_std: float = 1.2
) -> IMMResult:
    """3-mode Interacting Multiple Model filter (0: Freezing/Hover, 1: Cruise, 2: Bout/Dart)."""
    t_arr = np.asarray(times_s, dtype=np.float64).reshape(-1)
    z_arr = np.asarray(measurements, dtype=np.float64).reshape(len(t_arr), 2)
    n = len(t_arr)
    if n == 0:
        e2 = np.empty((0, 2), dtype=np.float64)
        return IMMResult(e2, e2, np.empty((0, 3)), np.empty(0), np.empty(0))
    valid = np.flatnonzero(np.all(np.isfinite(z_arr), axis=1))
    x0 = z_arr[valid[0]] if valid.size else np.zeros(2)
    trans = np.array([[0.92, 0.06, 0.02], [0.07, 0.87, 0.06], [0.04, 0.16, 0.80]])
    mu = np.array([0.4, 0.5, 0.1], dtype=np.float64)
    xs = np.tile(np.array([x0[0], x0[1], 0.0, 0.0], dtype=np.float64), (3, 1))
    ps = np.tile(np.diag([16.0, 16.0, 4e4, 4e4])[None, :, :], (3, 1, 1))
    h_mat = np.array([[1.0, 0.0, 0.0, 0.0], [0.0, 1.0, 0.0, 0.0]], dtype=np.float64)
    r_mat = (float(meas_std) ** 2) * np.eye(2, dtype=np.float64)
    pos_out, vel_out, probs_out = np.zeros((n, 2)), np.zeros((n, 2)), np.zeros((n, 3))
    for k in range(n):
        c_bar = np.maximum(1e-12, trans.T @ mu)
        mu_ij = (trans * mu[:, None]) / c_bar[None, :]
        xs_m, ps_m = mu_ij.T @ xs, np.zeros_like(ps)
        for j in range(3):
            d = xs - xs_m[j]
            ps_m[j] = np.einsum("i,ikl->kl", mu_ij[:, j], ps + d[:, :, None] * d[:, None, :])
        dt = max(1e-6, float(t_arr[k] - t_arr[k - 1])) if k > 0 else 1.0 / 30.0
        m0 = (np.diag([1.0, 1.0, 0.05, 0.05]), np.diag([0.15 * dt, 0.15 * dt, 1.0, 1.0]))
        models = (m0, _linear_kf_mats(dt, "cv", 320.0), _linear_kf_mats(dt, "cv", 2400.0))
        log_lik = np.zeros(3, dtype=np.float64)
        for m, (f_m, q_m) in enumerate(models):
            xp = f_m @ xs_m[m] if k > 0 else xs_m[m]
            pp = f_m @ ps_m[m] @ f_m.T + q_m if k > 0 else ps_m[m]
            if np.all(np.isfinite(z_arr[k])):
                innov, s_mat = z_arr[k] - h_mat @ xp, h_mat @ pp @ h_mat.T + r_mat
                d2 = float(innov @ np.linalg.solve(s_mat, innov))
                log_lik[m] = -0.5 * (d2 + math.log(max(1e-12, float(np.linalg.det(s_mat)))))
                k_gain = pp @ h_mat.T @ np.linalg.inv(s_mat)
                xp, pp = xp + k_gain @ innov, (np.eye(4) - k_gain @ h_mat) @ pp
            xs[m], ps[m] = xp, pp
        log_post = np.log(c_bar) + log_lik
        weights = np.exp(log_post - float(np.max(log_post)))
        mu = weights / float(np.sum(weights))
        fused = mu @ xs
        pos_out[k], vel_out[k], probs_out[k] = fused[:2], fused[2:], mu
    return IMMResult(pos_out, vel_out, probs_out, probs_out[:, 0].copy(), probs_out[:, 2].copy())


def particle_filter_track_2d(
    times_s: np.ndarray,
    score_frames: Sequence[np.ndarray],
    init_xy: tuple[float, float],
    *,
    n_particles: int = 400,
    pos_jitter: float = 3.5,
    vel_jitter: float = 220.0,
    temperature: float = 0.25,
    seed: int = 0,
) -> tuple[np.ndarray, np.ndarray]:
    """Sequential Monte Carlo (Bayesian Particle Filter) for multi-modal clutter."""
    t_arr = np.asarray(times_s, dtype=np.float64).reshape(-1)
    n, np_c = min(len(t_arr), len(score_frames)), max(32, int(n_particles))
    if n == 0:
        return np.empty((0, 2), dtype=np.float64), np.empty(0, dtype=np.float64)
    rng, weights = np.random.default_rng(seed), np.full(np_c, 1.0 / np_c)
    p0 = np.asarray(init_xy, np.float64) + rng.normal(0.0, pos_jitter, (np_c, 2))
    pts = np.column_stack([p0, rng.normal(0.0, 0.5 * vel_jitter, (np_c, 2))])
    positions, ess_ratio, temp = np.zeros((n, 2)), np.zeros(n), max(1e-3, float(temperature))
    for k in range(n):
        if k > 0:
            dt = max(1e-6, float(t_arr[k] - t_arr[k - 1]))
            pts[:, :2] += pts[:, 2:] * dt + rng.normal(0.0, pos_jitter, size=(np_c, 2))
            pts[:, 2:] = 0.85 * pts[:, 2:] + rng.normal(0.0, vel_jitter * math.sqrt(dt), (np_c, 2))
        img = ndimage.gaussian_filter(np.asarray(score_frames[k], dtype=np.float32), sigma=3.0)
        h, w = img.shape[:2]
        pts[:, :2] = np.clip(pts[:, :2], 0.0, [max(0.0, w - 1.0), max(0.0, h - 1.0)])
        obs = ndimage.map_coordinates(img, np.vstack([pts[:, 1], pts[:, 0]]), order=1)
        log_w = np.log(np.maximum(weights, 1e-15)) + (obs / max(float(np.max(img)), 1e-6)) / temp
        weights = np.exp(log_w - float(np.max(log_w)))
        weights /= float(np.sum(weights))
        positions[k] = weights @ pts[:, :2]
        n_eff = 1.0 / float(np.sum(weights * weights))
        ess_ratio[k] = n_eff / float(np_c)
        if n_eff < 0.5 * np_c:
            csum = np.cumsum(weights)
            csum[-1] = 1.0
            pts = pts[np.searchsorted(csum, (rng.random() + np.arange(np_c)) / np_c)]
            weights.fill(1.0 / np_c)
    return positions, ess_ratio


def split_merged_blob_gmm(
    blob_mask: np.ndarray,
    weights: np.ndarray,
    bbox: tuple[int, int, int, int],
    seed_means_xy: np.ndarray,
    *,
    n_iter: int = 10,
) -> list[tuple[float, float, float, float, float]]:
    """Split a merged multi-animal blob into *K* ellipses via 2D EM Gaussian Mixture Model."""
    y0, _y1, x0, _x1 = bbox
    ys, xs = np.nonzero(blob_mask)
    seeds = np.asarray(seed_means_xy, dtype=np.float64).reshape(-1, 2)
    k_c = len(seeds)
    if ys.size < k_c * 3 or k_c <= 1:
        return [(float(s[0]), float(s[1]), 8.0, 4.0, 0.0) for s in seeds]
    pts = np.column_stack([xs.astype(np.float64) + x0, ys.astype(np.float64) + y0])
    pix_w, means = np.maximum(1e-6, weights[ys, xs].astype(np.float64)), seeds.copy()
    covs = np.tile((np.eye(2, dtype=np.float64) * 25.0)[None, :, :], (k_c, 1, 1))
    pis, resp = np.full(k_c, 1.0 / k_c), np.full((len(pts), k_c), 1.0 / k_c)
    for _ in range(max(2, int(n_iter))):
        for c in range(k_c):
            diff, reg_c = pts - means[c], covs[c] + 1.5 * np.eye(2)
            mahal = np.einsum("ni,ij,nj->n", diff, np.linalg.inv(reg_c), diff)
            det_s = math.sqrt(max(1e-6, float(np.linalg.det(reg_c))))
            resp[:, c] = pis[c] * np.exp(-0.5 * np.minimum(mahal, 80.0)) / det_s
        resp /= np.maximum(1e-15, np.sum(resp, axis=1, keepdims=True))
        eff_w = resp * pix_w[:, None]
        nk = np.maximum(1e-6, np.sum(eff_w, axis=0))
        pis = nk / float(np.sum(nk))
        for c in range(k_c):
            means[c] = np.sum(eff_w[:, c : c + 1] * pts, axis=0) / nk[c]
            diff = pts - means[c]
            covs[c] = (diff.T * eff_w[:, c]) @ diff / nk[c] + 1.0 * np.eye(2)
    out: list[tuple[float, float, float, float, float]] = []
    for c in range(k_c):
        c00, c11, c01 = float(covs[c, 0, 0]), float(covs[c, 1, 1]), float(covs[c, 0, 1])
        sp = math.hypot(c00 - c11, 2.0 * c01)
        a_ax = 4.0 * math.sqrt(max(1e-4, 0.5 * (c00 + c11 + sp)))
        b_ax = 4.0 * math.sqrt(max(1e-4, 0.5 * (c00 + c11 - sp)))
        ang = 0.5 * math.atan2(2.0 * c01, c00 - c11)
        out.append((float(means[c, 0]), float(means[c, 1]), a_ax, b_ax, ang))
    return out


def _expand_blobs(
    blobs: Sequence[BlobFeature], pred: np.ndarray, fm_fw: Any, ar: float
) -> list[tuple[float, float, float, float, float]]:
    fm, fw = fm_fw
    raw = [
        (b.centroid_x, b.centroid_y, b.major_axis, b.minor_axis, b.orientation_rad) for b in blobs
    ]
    if fm is None or not blobs or len(pred) <= 1:
        return raw
    dets: list[tuple[float, float, float, float, float]] = []
    b_xy = np.array([[b.centroid_x, b.centroid_y] for b in blobs], dtype=np.float64)
    near = [int(np.argmin(np.linalg.norm(b_xy - p, axis=1))) for p in pred]
    for b_idx, b in enumerate(blobs):
        claimed = [t_idx for t_idx, chosen in enumerate(near) if chosen == b_idx]
        if len(claimed) >= 2 and b.area >= 1.35 * ar:
            y0, y1, x0, x1 = b.bbox
            sub_m = fm[y0:y1, x0:x1]
            sub_w = sub_m.astype(np.float32) if fw is None else fw[y0:y1, x0:x1]
            dets.extend(split_merged_blob_gmm(sub_m, sub_w, b.bbox, pred[claimed]))
        else:
            dets.append(raw[b_idx])
    return dets


def _assign_dets(
    dets: Sequence[tuple[float, float, float, float, float]], state: Any, gate: float, first: bool
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    xs, ps, init, r_mat = state
    m_t = len(xs)
    pos_k, ori_k, lik_k = np.full((m_t, 2), np.nan), np.full(m_t, np.nan), np.zeros(m_t)
    h_mat = np.array([[1.0, 0.0, 0.0, 0.0], [0.0, 1.0, 0.0, 0.0]], dtype=np.float64)
    cost = np.full((m_t, len(dets)), 1e6, dtype=np.float64)
    for i in range(m_t):
        if init[i]:
            inv_s = np.linalg.inv(h_mat @ ps[i] @ h_mat.T + r_mat)
            for j, det in enumerate(dets):
                innov = np.array([det[0] - xs[i, 0], det[1] - xs[i, 1]])
                d2 = float(innov @ inv_s @ innov)
                if d2 <= gate or first:
                    cost[i, j] = d2
    rows, cols = optimize.linear_sum_assignment(cost)
    for r_i, c_j in zip(rows, cols, strict=True):
        c_val = float(cost[r_i, c_j])
        if c_val < 1e5:
            det = dets[c_j]
            k_gain = ps[r_i] @ h_mat.T @ np.linalg.inv(h_mat @ ps[r_i] @ h_mat.T + r_mat)
            xs[r_i] = xs[r_i] + k_gain @ (np.array([det[0], det[1]]) - xs[r_i, :2])
            ps[r_i] = (np.eye(4) - k_gain @ h_mat) @ ps[r_i]
            pos_k[r_i], ori_k[r_i] = xs[r_i, :2], det[4]
            others = [float(cost[r_i, jj]) for jj in range(len(dets)) if jj != c_j]
            second = min(others, default=100.0)
            amb = math.exp(-0.5 * max(0.0, second - c_val)) if second < 1e5 else 0.0
            lik_k[r_i] = float(np.clip((1.0 / (1.0 + 0.1 * c_val)) * (1.0 - 0.55 * amb), 0.05, 1.0))
    return pos_k, ori_k, lik_k


def link_multi_target_tracks(
    times_s: np.ndarray,
    frame_blobs: Sequence[Sequence[BlobFeature]],
    frame_masks: Sequence[np.ndarray] | None = None,
    frame_weights: Sequence[np.ndarray] | None = None,
    *,
    n_targets: int = 2,
    max_gate_chi2: float = 196.0,
    process_accel_std: float = 800.0,
    meas_std: float = 2.0,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Link multi-animal detections via Hungarian + Mahalanobis gating + EM-GMM splitting."""
    t_arr = np.asarray(times_s, dtype=np.float64).reshape(-1)
    n_f, m_t = len(t_arr), max(1, int(n_targets))
    traj = np.full((n_f, m_t, 2), np.nan)
    orient, lik = np.full((n_f, m_t), np.nan), np.zeros((n_f, m_t))
    if n_f == 0:
        return traj, orient, lik
    all_areas = [b.area for blobs in frame_blobs for b in blobs]
    ref_area = float(np.median(all_areas)) if all_areas else 25.0
    xs, init = np.zeros((m_t, 4)), np.zeros(m_t, dtype=bool)
    ps = np.tile(np.diag([36.0, 36.0, 1e5, 1e5])[None, :, :], (m_t, 1, 1))
    r_mat = (float(meas_std) ** 2) * np.eye(2, dtype=np.float64)
    for k in range(n_f):
        if k > 0:
            f_k, q_k = _linear_kf_mats(float(t_arr[k] - t_arr[k - 1]), "cv", process_accel_std)
            for i in range(m_t):
                if init[i]:
                    xs[i], ps[i] = f_k @ xs[i], f_k @ ps[i] @ f_k.T + q_k
        fm = frame_masks[k] if frame_masks is not None else None
        fw = frame_weights[k] if frame_weights is not None else None
        dets = _expand_blobs(frame_blobs[k], xs[:, :2], (fm, fw), ref_area)
        if dets:
            for i in range(min(m_t, len(dets))):
                if not init[i]:
                    xs[i, :2], init[i] = (dets[i][0], dets[i][1]), True
            st = (xs, ps, init, r_mat)
            traj[k], orient[k], lik[k] = _assign_dets(dets, st, max_gate_chi2, k == 0)
    return traj, orient, lik


def kalman_rts_smooth_3d(
    times_s: np.ndarray,
    xyz_meas: np.ndarray,
    *,
    process_accel_std: float = 600.0,
    meas_std: float = 2.0,
) -> tuple[np.ndarray, np.ndarray]:
    """VFR-exact 3D ``[X, Y, Z, Vx, Vy, Vz]`` Kalman filter and RTS smoother."""
    t_arr = np.asarray(times_s, dtype=np.float64).reshape(-1)
    xyz = np.asarray(xyz_meas, dtype=np.float64).reshape(len(t_arr), 3)
    if len(t_arr) == 0:
        return np.empty((0, 6), dtype=np.float64), np.empty(0, dtype=np.float64)
    qa, rm = process_accel_std, meas_std
    xy_sm, v_xy = kalman_rts_smooth_2d(
        t_arr, xyz[:, :2], process_accel_std=qa, meas_std=rm, gate_chi2=64.0
    )
    xz_sm, v_xz = kalman_rts_smooth_2d(
        t_arr, xyz[:, [0, 2]], process_accel_std=qa, meas_std=rm, gate_chi2=64.0
    )
    cols = [xy_sm[:, 0], xy_sm[:, 1], xz_sm[:, 1], xy_sm[:, 2], xy_sm[:, 3], xz_sm[:, 3]]
    return np.column_stack(cols), v_xy + 0.5 * v_xz


def _triangulate_pair(
    cams_ab: Any, pts_ab: Any, extras: Sequence[tuple[CameraModel, np.ndarray]], max_err: float
) -> tuple[np.ndarray, np.ndarray]:
    (cam_a, cam_b), (pts_a, pts_b) = cams_ab, pts_ab
    m_t = len(pts_a)
    xyz_k, err_k = np.full((m_t, 3), np.nan), np.full(m_t, np.nan)
    cost = np.full((m_t, len(pts_b)), 1e6, dtype=np.float64)
    sols: dict[tuple[int, int], tuple[np.ndarray, float]] = {}
    for i in range(m_t):
        if np.all(np.isfinite(pts_a[i])):
            pa = (float(pts_a[i, 0]), float(pts_a[i, 1]))
            epi = epipolar_curve(cam_a, cam_b, pa)
            for j in range(len(pts_b)):
                if np.all(np.isfinite(pts_b[j])):
                    pb = (float(pts_b[j, 0]), float(pts_b[j, 1]))
                    ed = float(np.min(np.linalg.norm(epi - pts_b[j], axis=1))) if len(epi) else 0.0
                    xyz, rep = triangulate([(cam_a, pa), (cam_b, pb)])
                    za = float((cam_a.rotation_matrix() @ xyz + cam_a.translation)[2])
                    zb = float((cam_b.rotation_matrix() @ xyz + cam_b.translation)[2])
                    if za > 0.0 and zb > 0.0 and rep <= max_err:
                        cost[i, j], sols[(i, j)] = rep + 0.25 * ed, (xyz, rep)
    rows, cols = optimize.linear_sum_assignment(cost)
    for r_i, c_j in zip(rows, cols, strict=True):
        if (r_i, c_j) in sols:
            xyz_b, rep_b = sols[(r_i, c_j)]
            pa_r = (float(pts_a[r_i, 0]), float(pts_a[r_i, 1]))
            pb_c = (float(pts_b[c_j, 0]), float(pts_b[c_j, 1]))
            views = [(cam_a, pa_r), (cam_b, pb_c)]
            for c_mod, cand in extras:
                fin = np.flatnonzero(np.all(np.isfinite(cand), axis=1))
                if fin.size:
                    dists = np.linalg.norm(cand[fin] - c_mod.project(xyz_b)[0], axis=1)
                    if float(np.min(dists)) <= max_err:
                        be = int(fin[int(np.argmin(dists))])
                        views.append((c_mod, (float(cand[be, 0]), float(cand[be, 1]))))
            xyz_k[r_i], err_k[r_i] = triangulate(views) if len(views) > 2 else (xyz_b, rep_b)
    return xyz_k, err_k


def triangulate_multi_camera_tracks(
    times_s: np.ndarray,
    camera_models: Mapping[str, CameraModel],
    tracks_2d: Mapping[str, np.ndarray],
    *,
    max_reproj_err_px: float = 18.0,
) -> tuple[np.ndarray, np.ndarray]:
    """Match multi-animal 2D tracks across calibrated views via epipolar Hungarian assignment."""
    cams = [name for name in tracks_2d if name in camera_models]
    t_arr = np.asarray(times_s, dtype=np.float64).reshape(-1)
    if len(cams) < 2 or len(t_arr) == 0:
        return np.empty((len(t_arr), 0, 3)), np.empty((len(t_arr), 0))
    tensors: dict[str, np.ndarray] = {}
    for c in cams:
        a = np.asarray(tracks_2d[c], dtype=np.float64)
        tensors[c] = a[:, None, :] if a.ndim == 2 else a
    n_f, m_t, _ = tensors[cams[0]].shape
    raw_3d, err_px = np.full((n_f, m_t, 3), np.nan), np.full((n_f, m_t), np.nan)
    cams_ab = (camera_models[cams[0]], camera_models[cams[1]])
    for k in range(n_f):
        ex = [(camera_models[c], tensors[c][k]) for c in cams[2:]]
        pts_ab = (tensors[cams[0]][k], tensors[cams[1]][k])
        raw_3d[k], err_px[k] = _triangulate_pair(cams_ab, pts_ab, ex, max_reproj_err_px)
    smoothed_3d = np.full_like(raw_3d, np.nan)
    for i in range(m_t):
        if np.any(np.isfinite(raw_3d[:, i, 0])):
            smoothed_3d[:, i, :] = kalman_rts_smooth_3d(t_arr, raw_3d[:, i, :])[0][:, :3]
    return smoothed_3d, err_px
