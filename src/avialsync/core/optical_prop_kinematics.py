"""Encoder-free video kinematics for speckled balls, belts, and spoked wheels (Phase B1)."""

from __future__ import annotations

import math
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from typing import Any

import numpy as np

from avialsync.core import physical_props as _pp
from avialsync.core.calibration import CameraModel
from avialsync.core.errors import PropModelError
from avialsync.core.plane_view import PlaneView
from avialsync.core.prop_kinematics_helpers import ball_cap_ortho
from avialsync.core.prop_optical_helpers import build_belt_proposals
from avialsync.core.prop_tracking_kinematics import (
    _valid_steps,
    enforce_quaternion_hemisphere,
    finite_gradient,
)
from avialsync.core.rotary_calibration import RotaryObservation
from avialsync.core.wheel import Wheel, WheelCheck, WheelGeometry, camera_centre

CamOpt = CameraModel | None


@dataclass(frozen=True)
class OpticalBallResult:
    """3-DOF FicTrac-style speckled-sphere orientation and angular velocity from video."""

    frame_indices: np.ndarray
    times_s: np.ndarray
    quaternions: np.ndarray
    omega_rad_s: np.ndarray
    quality: np.ndarray


@dataclass(frozen=True)
class OpticalBeltResult:
    """Rectified treadmill belt displacement, speed, lap count, and visual-frame proposals."""

    frame_indices: np.ndarray
    times_s: np.ndarray
    travel: np.ndarray
    speed: np.ndarray
    quality: np.ndarray
    lap_counts: np.ndarray
    proposed_frames: tuple[_pp.BeltVisualFrame, ...]


@dataclass(frozen=True)
class OpticalWheelResult:
    """Spoke-ring harmonic wheel turn, angular velocity, SNR, and rotary check proposals."""

    frame_indices: np.ndarray
    times_s: np.ndarray
    cyclic_angle_deg: np.ndarray
    turn_deg: np.ndarray
    angular_velocity_deg_s: np.ndarray
    snr: np.ndarray
    proposed_observations: tuple[RotaryObservation, ...]
    proposed_checks: tuple[WheelCheck, ...]


def _to_grey_float(image: np.ndarray) -> np.ndarray:
    arr = np.asarray(image, dtype=np.float64)
    if arr.ndim == 3:
        if arr.shape[2] >= 3:
            return np.asarray(0.299 * arr[:, :, 0] + 0.587 * arr[:, :, 1] + 0.114 * arr[:, :, 2])
        return np.asarray(arr[:, :, 0])
    if arr.ndim != 2:
        raise PropModelError("Expected a 2D greyscale or 3D RGB image frame.")
    return arr


def iter_timed_greyscale_frames(frames: Iterable[Any]) -> Iterator[tuple[int, float, np.ndarray]]:
    """Yield ``(frame_index, time_s, grey_2d_float64)`` from flexible frame inputs."""
    if isinstance(frames, np.ndarray) and frames.ndim in (3, 4):
        is_single_rgb = frames.ndim == 3 and frames.shape[2] in (3, 4) and frames.shape[0] > 8
        if not is_single_rgb:
            for idx in range(len(frames)):
                yield idx, idx / 30.0, _to_grey_float(frames[idx])
            return
    for auto_idx, item in enumerate(frames):
        if isinstance(item, tuple) and len(item) == 3:
            yield int(item[0]), float(item[1]), _to_grey_float(item[2])
        elif isinstance(item, tuple) and len(item) == 2:
            yield auto_idx, float(item[0]), _to_grey_float(item[1])
        else:
            yield auto_idx, auto_idx / 30.0, _to_grey_float(item)


def _rotmat_from_vec(rotvec: np.ndarray) -> np.ndarray:
    ang = float(np.linalg.norm(rotvec))
    if ang <= 1e-12:
        return np.eye(3, dtype=np.float64)
    kx, ky, kz = float(rotvec[0] / ang), float(rotvec[1] / ang), float(rotvec[2] / ang)
    k_mat = np.array([[0.0, -kz, ky], [kz, 0.0, -kx], [-ky, kx, 0.0]], dtype=np.float64)
    return np.asarray(np.eye(3) + math.sin(ang) * k_mat + (1.0 - math.cos(ang)) * (k_mat @ k_mat))


def _compose_rotvec(dtheta: np.ndarray, base_q: _pp.UnitQuaternion) -> _pp.UnitQuaternion:
    ang = float(np.linalg.norm(dtheta))
    if ang <= 1e-12:
        return base_q
    axis = (float(dtheta[0] / ang), float(dtheta[1] / ang), float(dtheta[2] / ang))
    return _pp.UnitQuaternion.about_axis(axis, ang).composed(base_q)


def _quat_to_rotvec(q: _pp.UnitQuaternion) -> np.ndarray:
    sign = -1.0 if q.w < 0.0 else 1.0
    ang = 2.0 * math.acos(min(1.0, abs(q.w)))
    s_sin = math.hypot(q.x, q.y, q.z)
    if s_sin <= 1e-12:
        return np.zeros(3, dtype=np.float64)
    return sign * np.array([q.x, q.y, q.z], dtype=np.float64) * (ang / s_sin)


def _ball_cap_geometry(
    ball: _pp.BallProp, cam: CamOpt, shape: tuple[int, int]
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    centre, rad = np.asarray(ball.surface.centre, dtype=np.float64), float(ball.surface.radius)
    if cam is None:
        return ball_cap_ortho(centre, rad, shape)
    uv_list, rv_list, jac_list = list[tuple[float, float]](), list[np.ndarray](), list[np.ndarray]()
    cam_pos, rot_t = camera_centre(cam), cam.rotation_matrix().T
    c_px = cam.project(centre)[0]
    perp = np.cross(cam_pos - centre, np.array([1.0, 0.0, 0.0]))
    if float(np.linalg.norm(perp)) < 1e-6:
        perp = np.cross(cam_pos - centre, np.array([0.0, 1.0, 0.0]))
    r_px = float(
        np.linalg.norm(cam.project(centre + rad * perp / float(np.linalg.norm(perp)))[0] - c_px)
    )
    oc, eps = cam_pos - centre, max(1e-4 * rad, 1e-5)
    c_quad, eye = float(oc @ oc) - rad * rad, np.eye(3, dtype=np.float64) * eps
    for py in np.linspace(c_px[1] - 0.72 * r_px, c_px[1] + 0.72 * r_px, 31):
        for px in np.linspace(c_px[0] - 0.72 * r_px, c_px[0] + 0.72 * r_px, 31):
            if (
                not (2.0 < px < shape[1] - 3.0 and 2.0 < py < shape[0] - 3.0)
                or math.hypot(px - c_px[0], py - c_px[1]) > 0.74 * r_px
            ):
                continue
            xn, yn = cam.normalise(np.array([[px, py]], dtype=np.float64))[0]
            ray = rot_t @ np.array([xn, yn, 1.0], dtype=np.float64)
            ray /= float(np.linalg.norm(ray))
            b_val = float(oc @ ray)
            disc = b_val * b_val - c_quad
            if disc <= 1e-9 or (-b_val - math.sqrt(disc)) <= 1e-6:
                continue
            pt3 = cam_pos + (-b_val - math.sqrt(disc)) * ray
            rv = pt3 - centre
            cols = [
                (cam.project(pt3 + eye[a])[0] - cam.project(pt3 - eye[a])[0]) / (2 * eps)
                for a in range(3)
            ]
            skew = np.array([[0.0, -rv[2], rv[1]], [rv[2], 0.0, -rv[0]], [-rv[1], rv[0], 0.0]])
            uv_list.append((float(px), float(py)))
            rv_list.append(rv)
            jac_list.append(-np.column_stack(cols) @ skew)
    if len(uv_list) < 16:
        raise PropModelError("Ball projection is too small or off-screen for optical tracking.")
    return centre, np.asarray(uv_list), np.asarray(rv_list), np.asarray(jac_list)


def _samp2(im: np.ndarray, ys: np.ndarray, xs: np.ndarray) -> np.ndarray:
    from scipy.ndimage import map_coordinates

    return np.asarray(map_coordinates(im, [ys, xs], order=1, mode="nearest"), dtype=np.float64)


def _solve_ball_gn(
    imgs: tuple[np.ndarray, np.ndarray], cam: CamOpt, geom: Any, w0: np.ndarray
) -> tuple[np.ndarray, float]:
    from scipy.ndimage import gaussian_filter, map_coordinates

    centre, uv0, rv0, a_mats = geom
    w_vec, q_corr = w0.copy(), 0.0
    ux, uy = uv0[:, 0], uv0[:, 1]
    for sigma, n_iter in ((2.2, 3), (0.65, 5)):
        r_im, c_im = gaussian_filter(imgs[0], sigma=sigma), gaussian_filter(imgs[1], sigma=sigma)
        ref_v = _samp2(r_im, uy, ux)
        ref_std = float(np.std(ref_v))
        if ref_std <= 1e-5:
            return np.zeros(3, dtype=np.float64), 0.0
        gx = _samp2(r_im, uy, ux + 0.5) - _samp2(r_im, uy, ux - 0.5)
        gy = _samp2(r_im, uy + 0.5, ux) - _samp2(r_im, uy - 0.5, ux)
        j_mat = gx[:, None] * a_mats[:, 0, :] + gy[:, None] * a_mats[:, 1, :]
        ref_z = ref_v - float(np.mean(ref_v))
        for _ in range(n_iter):
            rot_pts = rv0 @ _rotmat_from_vec(w_vec).T
            uv_w = (
                centre[:2][None, :] + rot_pts[:, :2]
                if cam is None
                else cam.project(centre[None, :] + rot_pts)
            )
            cur_v = map_coordinates(c_im, [uv_w[:, 1], uv_w[:, 0]], order=3, mode="nearest")
            cur_std = float(np.std(cur_v))
            if cur_std <= 1e-5:
                return np.zeros(3, dtype=np.float64), 0.0
            cur_s = (cur_v - float(np.mean(cur_v))) * (ref_std / cur_std)
            err = ref_z - cur_s
            mad = max(1.4826 * float(np.median(np.abs(err))), 1e-3 * ref_std)
            jw = j_mat * (1.0 / np.maximum(1.0, np.abs(err) / (1.6 * mad)))[:, None]
            step = np.linalg.solve(jw.T @ j_mat + 1e-6 * np.eye(3), jw.T @ err)
            if float(np.linalg.norm(step)) > 0.2:
                step *= 0.2 / float(np.linalg.norm(step))
            q_base = _compose_rotvec(w_vec, _pp.UnitQuaternion.identity())
            w_vec = _quat_to_rotvec(_compose_rotvec(step, q_base))
            denom_c = float(np.linalg.norm(ref_z) * np.linalg.norm(cur_s))
            q_corr = float(np.clip((ref_z @ cur_s) / max(denom_c, 1e-9), 0.0, 1.0))
            if float(np.linalg.norm(step)) < 1e-5:
                break
    return w_vec, q_corr


def track_optical_ball(
    frames: Iterable[Any],
    ball: _pp.BallProp,
    camera_model: CamOpt = None,
    *,
    template_lock: bool = True,
) -> OpticalBallResult:
    """Recover 3-DOF sphere rotation and angular velocity from speckled-ball video."""
    items = list(iter_timed_greyscale_frames(frames))
    if not items:
        ef, ei = np.empty(0, dtype=np.float64), np.empty(0, dtype=np.int64)
        return OpticalBallResult(ei, ef, np.empty((0, 4)), np.empty((0, 3)), ef)
    geom = _ball_cap_geometry(ball, camera_model, items[0][2].shape)
    n = len(items)
    f_idx = np.array([it[0] for it in items], dtype=np.int64)
    times = np.array([it[1] for it in items], dtype=np.float64)
    valid_dt = _valid_steps(np.diff(times)) if n >= 2 else np.empty(0, dtype=bool)
    quats, omega, qual = np.zeros((n, 4)), np.full((n, 3), np.nan), np.ones(n)
    q_cur = anchor_q = _pp.UnitQuaternion.identity()
    anchor_img, prev_step = items[0][2], np.zeros(3, dtype=np.float64)
    quats[0] = (1.0, 0.0, 0.0, 0.0)
    for k in range(1, n):
        if not bool(valid_dt[k - 1]):
            anchor_img, anchor_q = items[k][2], q_cur
            prev_step = np.zeros(3, dtype=np.float64)
            qual[k], quats[k] = 0.0, (q_cur.w, q_cur.x, q_cur.y, q_cur.z)
            continue
        pair = (items[k - 1][2], items[k][2])
        dtheta, q_step = _solve_ball_gn(pair, camera_model, geom, prev_step)
        q_next = _compose_rotvec(dtheta, q_cur)
        if template_lock and q_step > 0.4:
            q_rel = q_next.composed(anchor_q.inverse())
            if 2.0 * math.acos(min(1.0, abs(q_rel.w))) < math.radians(10.0):
                init_r = _quat_to_rotvec(q_rel)
                dt_l, q_l = _solve_ball_gn((anchor_img, items[k][2]), camera_model, geom, init_r)
                if q_l >= 0.65:
                    q_next = _compose_rotvec(dt_l, anchor_q)
                    dtheta = _quat_to_rotvec(q_next.composed(q_cur.inverse()))
            else:
                anchor_img, anchor_q = items[k][2], q_next
        q_cur, prev_step = q_next, dtheta
        omega[k] = dtheta / max(1e-6, float(times[k] - times[k - 1]))
        qual[k], quats[k] = q_step, (q_cur.w, q_cur.x, q_cur.y, q_cur.z)
    if n > 1 and bool(valid_dt[0]):
        omega[0] = omega[1]
    elif n == 1:
        omega[0] = 0.0
    return OpticalBallResult(f_idx, times, enforce_quaternion_hemisphere(quats), omega, qual)


def _belt_rectification_grid(
    belt: _pp.BeltProp, cam: CamOpt
) -> tuple[np.ndarray, np.ndarray, float, float, float, PlaneView | None]:
    n_s, n_w = 192, 16
    if belt.side_view is not None and belt.rollers is not None:
        pv = belt.side_view.plane_view(belt.rollers, cam)
        s_vals = np.linspace(0.05 * belt.rollers.run_length, 0.95 * belt.rollers.run_length, n_s)
        y_vals = np.linspace(0.35 * belt.rollers.radius, 0.95 * belt.rollers.radius, n_w)
        x_px, y_px = np.zeros((n_w, n_s)), np.zeros((n_w, n_s))
        for iw, yv in enumerate(y_vals):
            for is_, sv in enumerate(s_vals):
                px = pv.pixel(float(sv), float(yv))
                if px is None:
                    raise PropModelError("Belt side-view strip projects beyond the horizon.")
                x_px[iw, is_], y_px[iw, is_] = px
        sign = 1.0 if (belt.travel_direction is None or belt.travel_direction[0] >= 0.0) else -1.0
        return y_px, x_px, float(s_vals[0]), float(s_vals[1] - s_vals[0]), sign, pv
    if cam is None:
        raise PropModelError("A calibrated CameraModel is required to track a 3D belt optically.")
    if belt.rollers is not None:
        run, top, axle = belt.rollers.axes()
        s_vals = np.linspace(0.05 * belt.rollers.run_length, 0.95 * belt.rollers.run_length, n_s)
        w_vals = np.linspace(-0.38 * belt.rollers.width, 0.38 * belt.rollers.width, n_w)
        base = np.asarray(belt.rollers.first) + belt.rollers.radius * top
    else:
        v0, v1 = np.asarray(belt.track.vertices[0]), np.asarray(belt.track.vertices[1])
        run_len = float(np.linalg.norm(v1 - v0))
        run = (v1 - v0) / max(run_len, 1e-9)
        normal = np.asarray(belt.surface_normal or (0.0, 0.0, 1.0), dtype=np.float64)
        axle = np.cross(normal, run)
        axle /= max(float(np.linalg.norm(axle)), 1e-9)
        width = belt.surface_width or max(10.0, 0.1 * run_len)
        s_vals = np.linspace(0.05 * run_len, 0.95 * run_len, n_s)
        w_vals = np.linspace(-0.38 * width, 0.38 * width, n_w)
        base = v0
    pts = base[None, None, :] + s_vals[None, :, None] * run + w_vals[:, None, None] * axle
    flat_pts = pts.reshape(-1, 3)
    cam_pts = flat_pts @ cam.rotation_matrix().T + cam.translation
    if not bool(np.all(cam_pts[:, 2] > 1e-3)):
        raise PropModelError("Belt top strip lies behind or too close to the camera.")
    norm_xy = cam_pts[:, :2] / cam_pts[:, 2:3]
    if not bool(np.all(cam.valid_distortion_mask(norm_xy))):
        raise PropModelError("Belt top strip falls outside the camera's valid distortion region.")
    proj = cam.project_normalised(norm_xy).reshape(n_w, n_s, 2)
    tan = np.asarray(belt.track.vertices[1]) - np.asarray(belt.track.vertices[0])
    sign = 1.0 if float(np.dot(tan, np.asarray(belt.travel_direction or tan))) >= 0.0 else -1.0
    return proj[:, :, 1], proj[:, :, 0], float(s_vals[0]), float(s_vals[1] - s_vals[0]), sign, None


def _shift_1d_subpixel(prev_1d: np.ndarray, cur_1d: np.ndarray) -> tuple[float, float]:
    from scipy.fft import irfft, rfft
    from scipy.ndimage import map_coordinates

    n_s = len(prev_1d)
    a0, b0 = prev_1d - float(np.mean(prev_1d)), cur_1d - float(np.mean(cur_1d))
    if float(np.std(a0)) <= 1e-6 or float(np.std(b0)) <= 1e-6:
        return 0.0, 0.0
    win, pad = np.hanning(n_s), 2 * n_s
    cross = rfft(b0 * win, n=pad) * np.conj(rfft(a0 * win, n=pad))
    corr = np.fft.fftshift(irfft(cross / (np.abs(cross) ** 0.75 + 1e-9), n=pad))
    mid, max_s = pad // 2, n_s // 3
    lag_int = int(np.argmax(corr[mid - max_s : mid + max_s + 1])) - max_s
    shift = float(lag_int)
    margin = min(n_s // 4, max(6, abs(lag_int) + 4))
    xs = np.arange(margin, n_s - margin, dtype=np.float64)
    if len(xs) < 12:
        return shift, 0.5
    a_zm = prev_1d[margin : n_s - margin] - float(np.mean(prev_1d[margin : n_s - margin]))
    for _ in range(4):
        pos = np.clip(xs + shift, 1.0, n_s - 2.0)
        fw = map_coordinates(cur_1d, [pos], order=3, mode="nearest")
        fp = map_coordinates(cur_1d, [pos + 0.5], order=3, mode="nearest")
        df = fp - map_coordinates(cur_1d, [pos - 0.5], order=3, mode="nearest")
        denom = float(df @ df)
        if denom <= 1e-9:
            break
        delta = float(df @ (a_zm - (fw - float(np.mean(fw))))) / denom
        shift += float(np.clip(delta, -1.5, 1.5))
        if abs(delta) < 1e-5:
            break
    fw_f = map_coordinates(cur_1d, [np.clip(xs + shift, 1.0, n_s - 2.0)], order=3, mode="nearest")
    fw_zm = fw_f - float(np.mean(fw_f))
    nrm = float(np.linalg.norm(a_zm) * np.linalg.norm(fw_zm))
    return shift, float(np.clip((a_zm @ fw_zm) / max(nrm, 1e-9), 0.0, 1.0))


def _belt_proposals(
    belt: _pp.BeltProp, view: Any, traj: Any, max_p: int
) -> tuple[_pp.BeltVisualFrame, ...]:
    return build_belt_proposals(belt, view, traj, max_p)


def track_optical_belt(
    frames: Iterable[Any],
    belt: _pp.BeltProp,
    camera_name: str,
    camera_model: CamOpt = None,
    *,
    max_proposals: int = 12,
) -> OpticalBeltResult:
    """Measure belt surface travel, speed, lap counts, and visual frames via strip rectification."""
    items = list(iter_timed_greyscale_frames(frames))
    if not items:
        ef, ei = np.empty(0, dtype=np.float64), np.empty(0, dtype=np.int64)
        return OpticalBeltResult(ei, ef, ef, ef, ef, ei, ())
    y_px, x_px, s_min, ds, sign_dir, side_pv = _belt_rectification_grid(belt, camera_model)
    n = len(items)
    f_idx = np.array([it[0] for it in items], dtype=np.int64)
    times = np.array([it[1] for it in items], dtype=np.float64)
    grid_yx = [y_px, x_px]
    from scipy.ndimage import map_coordinates

    kymo = np.vstack(
        [
            np.median(map_coordinates(it[2], grid_yx, order=1, mode="nearest"), axis=0)
            for it in items
        ]
    )
    step_ds, qual = np.zeros(n), np.ones(n)
    valid_dt = _valid_steps(np.diff(times)) if n >= 2 else np.empty(0, dtype=bool)
    for k in range(1, n):
        if not bool(valid_dt[k - 1]):
            qual[k] = 0.0
            continue
        sh, qv = _shift_1d_subpixel(kymo[k - 1], kymo[k])
        step_ds[k], qual[k] = sh * ds, qv
    raw_disp = np.cumsum(step_ds)
    travel = sign_dir * raw_disp
    s0 = s_min + int(np.argmax(np.abs(np.gradient(kymo[0]))[8:-8]) + 8) * ds
    raw_l = np.floor((s0 + raw_disp) / max(belt.path_length, 1e-9)).astype(np.int64)
    laps = raw_l if belt.track.closed else np.zeros(n, dtype=np.int64)
    view, traj = (camera_name, camera_model, side_pv), (f_idx, raw_disp, qual, laps, s0)
    props = _belt_proposals(belt, view, traj, max_proposals)
    return OpticalBeltResult(
        f_idx, times, travel, finite_gradient(travel, times), qual, laps, props
    )


def _wheel_rim_sampling(
    wheel: Wheel, cam: CameraModel, shape: tuple[int, int]
) -> tuple[np.ndarray, np.ndarray, np.ndarray, list[np.ndarray], int]:
    geom = wheel.geometry
    bar_n = geom.bar_count
    thetas = np.linspace(0.0, 2.0 * math.pi, max(360, 16 * bar_n), endpoint=False)
    x_ax, y_ax, z_ax = geom.basis()
    centre, cam_pos = np.asarray(geom.centre, dtype=np.float64), camera_centre(cam)
    radial = np.cos(thetas)[:, None] * x_ax + np.sin(thetas)[:, None] * y_ax
    rim_mid = centre + geom.radius * radial
    to_c = cam_pos - centre
    in_plane = to_c - float(to_c @ z_ax) * z_ax
    ip_norm = float(np.linalg.norm(in_plane))
    is_axial = ip_norm <= 0.45 * max(float(np.linalg.norm(to_c)), 1e-9)
    face_ok = (
        np.ones(len(thetas), dtype=bool) if is_axial else ((radial @ (in_plane / ip_norm)) > -0.15)
    )
    depths = rim_mid @ cam.rotation_matrix()[2] + float(cam.translation[2])
    mid_px = cam.project(rim_mid)
    in_x = (mid_px[:, 0] >= 1) & (mid_px[:, 0] < shape[1] - 1)
    in_y = (mid_px[:, 1] >= 1) & (mid_px[:, 1] < shape[0] - 1)
    vis = face_ok & (depths > 1e-3) & in_x & in_y
    if int(np.count_nonzero(vis)) < max(16, 2 * bar_n):
        raise PropModelError("Too few camera-facing wheel rim samples for optical spoke tracking.")
    th_vis = thetas[vis]
    z_offs = np.linspace(-0.7 * geom.half_width, 0.7 * geom.half_width, 5)
    pts_3d = rim_mid[vis][None, :, :] + z_offs[:, None, None] * z_ax[None, None, :]
    px_grid = cam.project(pts_3d.reshape(-1, 3)).reshape(5, len(th_vis), 2)
    sides = [
        np.exp(1j * k * th_vis) for k in (bar_n - 2, bar_n - 1, bar_n + 1, bar_n + 2) if k >= 1
    ]
    detrend_w = max(3, len(th_vis) // max(2, bar_n // 2))
    return px_grid[:, :, 1], px_grid[:, :, 0], np.exp(1j * bar_n * th_vis), sides, detrend_w


def _wheel_proposals(
    geom: WheelGeometry, view: Any, traj: Any, max_p: int
) -> tuple[tuple[RotaryObservation, ...], tuple[WheelCheck, ...]]:
    cam_name, cam = view
    f_idx, turn_deg, cyclic, snr = traj
    if max_p <= 0 or len(f_idx) == 0:
        return (), ()
    obs_list: list[RotaryObservation] = []
    chk_list: list[WheelCheck] = []
    centre, cam_pos = np.asarray(geom.centre, dtype=np.float64), camera_centre(cam)
    for k in range(0, len(f_idx), max(1, len(f_idx) // max_p)):
        if len(obs_list) >= max_p or snr[k] < 1.2:
            continue
        ends = geom.bar_ends(float(turn_deg[k]))
        mids = ends.mean(axis=1)
        best_bar = int(np.argmax(np.sum((mids - centre) * (cam_pos - mids), axis=1)))
        px = cam.project(ends[best_bar, 0])[0]
        fi, td, cy = int(f_idx[k]), float(turn_deg[k]), float(cyclic[k])
        obs_list.append(RotaryObservation(td, cy, evidence_index=fi))
        chk_list.append(WheelCheck(fi, td, cam_name, float(px[0]), float(px[1])))
    return tuple(obs_list), tuple(chk_list)


def track_optical_wheel(
    frames: Iterable[Any],
    wheel: Wheel,
    camera_name: str,
    camera_model: CameraModel,
    *,
    max_proposals: int = 12,
) -> OpticalWheelResult:
    """Recover encoder-free wheel rotation and spoke-check proposals via N-th spatial harmonic."""
    items = list(iter_timed_greyscale_frames(frames))
    if not items:
        ef = np.empty(0, dtype=np.float64)
        return OpticalWheelResult(np.empty(0, dtype=np.int64), ef, ef, ef, ef, ef, (), ())
    bar_n = wheel.geometry.bar_count
    y_px, x_px, exp_main, sides, det_w = _wheel_rim_sampling(wheel, camera_model, items[0][2].shape)
    phasors = np.zeros(len(items), dtype=np.complex128)
    snr = np.zeros(len(items), dtype=np.float64)
    from scipy.ndimage import map_coordinates, uniform_filter1d

    for k, (_fi, _ts, img) in enumerate(items):
        prof = np.median(map_coordinates(img, [y_px, x_px], order=1, mode="nearest"), axis=0)
        det = prof - uniform_filter1d(prof, size=det_w, mode="nearest")
        zk = complex(np.sum(det * exp_main))
        noise = float(np.median([abs(complex(np.sum(det * es))) for es in sides])) if sides else 1.0
        phasors[k], snr[k] = zk, float(abs(zk) / max(noise, 1e-6))
    f_idx = np.array([it[0] for it in items], dtype=np.int64)
    times = np.array([it[1] for it in items], dtype=np.float64)
    turn_deg = np.degrees(np.unwrap(np.angle(phasors * np.conj(phasors[0])))) / float(bar_n)
    cyclic = np.mod(turn_deg, 360.0 / bar_n)
    view, traj = (camera_name, camera_model), (f_idx, turn_deg, cyclic, snr)
    obs, chks = _wheel_proposals(wheel.geometry, view, traj, max_proposals)
    vel = finite_gradient(turn_deg, times)
    return OpticalWheelResult(f_idx, times, cyclic, turn_deg, vel, snr, obs, chks)
