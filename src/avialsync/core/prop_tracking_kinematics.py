"""Headless kinematic series, visual-frame motion, and wheel facing helpers for physical props."""

from __future__ import annotations

import math
from collections.abc import Mapping

import numpy as np
from scipy.spatial.transform import Rotation

from avialsync.core.calibration import CameraModel
from avialsync.core.physical_props import BallProp, BeltProp, UnitQuaternion
from avialsync.core.prop_kinematics_helpers import solve_visual_belt_travels
from avialsync.core.trials import GAP_FACTOR
from avialsync.core.visual_prop_tracking import (
    BeltVisualState,
    ball_visual_state,
    belt_visual_state,
)
from avialsync.core.wheel import Wheel, camera_centre

__all__ = [
    "belt_motion_arrays", "constant_xyz", "enforce_quaternion_hemisphere", "finite_gradient",
    "parse_wheel_bar_index", "populate_ball_motion", "populate_wheel_bars",
    "quaternion_angular_speed", "visual_ball_quat", "wheel_facing_matrix", "wheel_turn_series",
]  # fmt: skip

_WHEEL_FACING_LIMIT = -0.2


def _valid_steps(dt: np.ndarray) -> np.ndarray:
    """Positive time steps that do not bridge an inter-trial timestamp gap."""
    positive: np.ndarray = dt > 1e-9
    if int(np.count_nonzero(positive)) >= 2:
        median_dt = float(np.median(dt[positive]))
        return np.asarray(positive & (dt <= median_dt * GAP_FACTOR), dtype=bool)
    return np.asarray(positive, dtype=bool)


def finite_gradient(values: np.ndarray, times: np.ndarray) -> np.ndarray:
    """Compute ``d(values)/dt`` across consecutive finite samples without bridging gaps."""
    n = len(values)
    rate = np.full(n, np.nan, dtype=np.float64)
    if n < 2:
        return rate
    dt = np.diff(times)
    dv = np.diff(values)
    ok = np.isfinite(values[:-1]) & np.isfinite(values[1:]) & _valid_steps(dt)
    seg = np.where(ok, dv / np.where(dt > 1e-9, dt, 1.0), np.nan)
    if n > 2:
        both = ok[:-1] & ok[1:]
        h_prev = dt[:-1]
        h_next = dt[1:]
        denom = np.where(both, h_prev + h_next, 1.0)
        weighted = (h_next * seg[:-1] + h_prev * seg[1:]) / denom
        rate[1:-1] = np.where(
            both,
            weighted,
            np.where(ok[:-1], seg[:-1], np.where(ok[1:], seg[1:], np.nan)),
        )
    if ok[0]:
        rate[0] = seg[0]
    if ok[-1]:
        rate[-1] = seg[-1]
    return rate


def constant_xyz(point: tuple[float, float, float], count: int) -> np.ndarray:
    """Repeat one static 3D coordinate across *count* frames."""
    arr = np.empty((count, 3), dtype=np.float64)
    arr[:, 0] = point[0]
    arr[:, 1] = point[1]
    arr[:, 2] = point[2]
    return arr


def wheel_turn_series(
    wheel: Wheel,
    ref_frames: np.ndarray,
    encoder_samples: np.ndarray | None,
    encoder_reference: float | None,
) -> np.ndarray:
    """Resolve wheel axial turn in degrees per row using encoder samples or placement frame."""
    turn = np.full(len(ref_frames), np.nan, dtype=np.float64)
    binding = wheel.binding
    if (
        binding is not None
        and encoder_samples is not None
        and len(encoder_samples) == len(ref_frames)
    ):
        ref = (
            binding.reference_angle
            if encoder_reference is None or not math.isfinite(encoder_reference)
            else float(encoder_reference)
        )
        for i in range(len(ref_frames)):
            val = float(encoder_samples[i])
            if math.isfinite(val):
                turn[i] = binding.turn(val, ref)
            elif int(ref_frames[i]) == wheel.frame:
                turn[i] = 0.0
    else:
        turn[ref_frames == wheel.frame] = 0.0
    return turn


def populate_wheel_bars(
    xyz: dict[str, np.ndarray],
    wheel: Wheel,
    turn: np.ndarray,
    wanted_set: set[str],
) -> None:
    """Populate requested ``bar_<i>_left`` and ``bar_<i>_right`` 3D trajectories."""
    geom = wheel.geometry
    bar_wanted = [
        (bar_idx, f"bar_{bar_idx}_left" in wanted_set, f"bar_{bar_idx}_right" in wanted_set)
        for bar_idx in range(geom.bar_count)
        if f"bar_{bar_idx}_left" in wanted_set or f"bar_{bar_idx}_right" in wanted_set
    ]
    if not bar_wanted:
        return
    n = len(turn)
    valid = np.isfinite(turn)
    for bar_idx, want_l, want_r in bar_wanted:
        if want_l:
            xyz[f"bar_{bar_idx}_left"] = np.full((n, 3), np.nan, dtype=np.float64)
        if want_r:
            xyz[f"bar_{bar_idx}_right"] = np.full((n, 3), np.nan, dtype=np.float64)
    if not np.any(valid):
        return
    x_ax, y_ax, z_ax = geom.basis()
    centre_arr = np.asarray(geom.centre, dtype=np.float64)
    offset = geom.half_width * z_ax
    bar_indices = np.array([b[0] for b in bar_wanted], dtype=np.float64)
    angles = np.radians(turn[valid, None] + bar_indices[None, :] * (360.0 / geom.bar_count))
    radial = np.cos(angles)[:, :, None] * x_ax + np.sin(angles)[:, :, None] * y_ax
    rim = centre_arr + geom.radius * radial
    for k, (bar_idx, want_l, want_r) in enumerate(bar_wanted):
        if want_l:
            xyz[f"bar_{bar_idx}_left"][valid] = rim[:, k, :] - offset
        if want_r:
            xyz[f"bar_{bar_idx}_right"][valid] = rim[:, k, :] + offset


def _visual_span_alpha(
    ref_frames: np.ndarray,
    times: np.ndarray | None,
    frame_a: int,
    frame_b: int,
    valid_dt: np.ndarray | None,
) -> tuple[np.ndarray, np.ndarray]:
    """Return ``(intermediate_indices, alphas)`` between two solved keyframes without gaps."""
    empty_idx = np.empty(0, dtype=np.intp)
    empty_alpha = np.empty(0, dtype=np.float64)
    if frame_b <= frame_a + 1:
        return empty_idx, empty_alpha
    span_rows = np.flatnonzero((ref_frames >= frame_a) & (ref_frames <= frame_b))
    if len(span_rows) == 0:
        return empty_idx, empty_alpha
    if times is not None and valid_dt is not None and len(times) == len(ref_frames):
        lo, hi = int(span_rows[0]), int(span_rows[-1])
        if not np.all(np.isfinite(times[lo : hi + 1])) or not np.all(valid_dt[lo:hi]):
            return empty_idx, empty_alpha
    mid_rows = np.flatnonzero((ref_frames > frame_a) & (ref_frames < frame_b))
    if len(mid_rows) == 0:
        return empty_idx, empty_alpha
    rows_a = np.flatnonzero(ref_frames == frame_a)
    rows_b = np.flatnonzero(ref_frames == frame_b)
    if times is not None and len(times) == len(ref_frames) and len(rows_a) and len(rows_b):
        t_a = float(times[int(rows_a[0])])
        t_b = float(times[int(rows_b[0])])
        if math.isfinite(t_a) and math.isfinite(t_b) and t_b > t_a:
            alphas = np.clip((times[mid_rows] - t_a) / (t_b - t_a), 0.0, 1.0)
            return mid_rows, np.asarray(alphas, dtype=np.float64)
    alphas = (ref_frames[mid_rows].astype(np.float64) - float(frame_a)) / float(frame_b - frame_a)
    return mid_rows, np.clip(alphas, 0.0, 1.0)


def _slerp_unit_pair(
    q0: tuple[float, float, float, float],
    q1: tuple[float, float, float, float],
    alphas: np.ndarray,
) -> np.ndarray:
    """Shortest-arc SLERP between two unit quaternions across ``(M,)`` *alphas*."""
    a = np.asarray(q0, dtype=np.float64)
    b = np.asarray(q1, dtype=np.float64)
    a = a / max(float(np.linalg.norm(a)), 1e-12)
    b = b / max(float(np.linalg.norm(b)), 1e-12)
    dot = float(np.dot(a, b))
    if dot < 0.0:
        b = -b
        dot = -dot
    dot = min(1.0, max(0.0, dot))
    if dot > 1.0 - 1e-7:
        blended = (1.0 - alphas)[:, None] * a[None, :] + alphas[:, None] * b[None, :]
    else:
        theta = math.acos(dot)
        sin_t = math.sin(theta)
        w0 = np.sin((1.0 - alphas) * theta) / sin_t
        w1 = np.sin(alphas * theta) / sin_t
        blended = w0[:, None] * a[None, :] + w1[:, None] * b[None, :]
    norms = np.maximum(np.linalg.norm(blended, axis=1, keepdims=True), 1e-12)
    return np.asarray(blended / norms, dtype=np.float64)


def _eval_visual_belt(
    belt: BeltProp,
    ref_frames: np.ndarray,
    cameras: Mapping[str, CameraModel],
    times: np.ndarray | None,
    travel: np.ndarray,
    mark_xyz: np.ndarray,
) -> None:
    sorted_vfs = sorted(belt.visual_frames, key=lambda item: item.frame)
    states: dict[int, BeltVisualState] = {}
    for vf in sorted_vfs:
        if (v_state := belt_visual_state(belt, vf.frame, cameras)) is not None:
            states[vf.frame] = v_state
            if len(rows := np.flatnonzero(ref_frames == vf.frame)):
                mark_xyz[rows] = v_state.point
    solved_travel, ref_s, sign = solve_visual_belt_travels(belt, sorted_vfs, states)
    for frame_k, v_travel in solved_travel.items():
        if len(rows := np.flatnonzero(ref_frames == frame_k)):
            travel[rows] = v_travel
    n = len(ref_frames)
    valid_dt = (
        _valid_steps(np.diff(times)) if times is not None and len(times) == n and n >= 2 else None
    )
    for vf_a, vf_b in zip(sorted_vfs, sorted_vfs[1:], strict=False):
        t_a, t_b = solved_travel.get(vf_a.frame), solved_travel.get(vf_b.frame)
        if t_a is None or t_b is None:
            continue
        mid_idx, alphas = _visual_span_alpha(ref_frames, times, vf_a.frame, vf_b.frame, valid_dt)
        if len(mid_idx):
            t_mid = t_a + alphas * (t_b - t_a)
            travel[mid_idx] = t_mid
            for row_i, tv in zip(mid_idx, t_mid, strict=True):
                ds = sign * float(tv)
                pt = (
                    belt.rollers.point_at(ref_s + ds)
                    if belt.rollers is not None
                    else belt.track.material_point(ref_s, ds)
                )
                assert pt is not None
                mark_xyz[int(row_i)] = pt


def belt_motion_arrays(
    belt: BeltProp,
    ref_frames: np.ndarray,
    cameras: Mapping[str, CameraModel],
    scalar_samples: np.ndarray | None,
    scalar_reference: float | None,
    *,
    times: np.ndarray | None = None,
) -> tuple[np.ndarray, np.ndarray]:
    """Evaluate belt signed travel and moving surface-mark 3D coordinates."""
    n = len(ref_frames)
    travel, mark_xyz = np.full(n, np.nan), np.full((n, 3), np.nan)
    if belt.binding is not None and scalar_samples is not None and len(scalar_samples) == n:
        assert belt.travel_direction is not None
        tan = tuple(
            b - a for a, b in zip(belt.track.vertices[0], belt.track.vertices[1], strict=True)
        )
        signed_scale = (
            math.copysign(1.0, sum(a * b for a, b in zip(tan, belt.travel_direction, strict=True)))
            * belt.binding.units_per_reading
        )
        ref = (
            belt.binding.reference_reading
            if (scalar_reference is None or not math.isfinite(scalar_reference))
            else float(scalar_reference)
        )
        for i in range(n):
            val = float(scalar_samples[i])
            if math.isfinite(val) and (pt := belt.material_point(val, ref)) is not None:
                travel[i], mark_xyz[i] = signed_scale * (val - ref), pt
    elif belt.visual_frames and (cameras or belt.side_view is not None):
        _eval_visual_belt(belt, ref_frames, cameras, times, travel, mark_xyz)
    return travel, mark_xyz


def populate_ball_motion(
    xyz: dict[str, np.ndarray], ball: BallProp, ref_frames: np.ndarray,
    cameras: Mapping[str, CameraModel], wanted_set: set[str], quat_samples: np.ndarray | None,
    quat_reference: tuple[float, float, float, float] | None, *, times: np.ndarray | None = None,
) -> np.ndarray:  # fmt: skip
    """Populate ball surface marks / visual landmarks and return hemisphere-continuous quats."""
    n = len(ref_frames)
    quats = np.full((n, 4), np.nan, dtype=np.float64)
    if ball.binding is not None:
        for m_idx in range(len(ball.surface_marks)):
            if f"mark_{m_idx}" in wanted_set:
                xyz[f"mark_{m_idx}"] = np.full((n, 3), np.nan, dtype=np.float64)
        if quat_samples is not None and len(quat_samples) == n:
            _eval_sensor_ball(xyz, quats, ball, quat_samples, quat_reference)
    elif ball.visual_frames:
        for m_idx in range(3):
            if f"landmark_{m_idx}" in wanted_set:
                xyz[f"landmark_{m_idx}"] = np.full((n, 3), np.nan, dtype=np.float64)
        if cameras:
            _eval_visual_ball(xyz, quats, ball, ref_frames, cameras, times=times)
    return enforce_quaternion_hemisphere(quats)


def _eval_sensor_ball(
    xyz: dict[str, np.ndarray],
    quats: np.ndarray,
    ball: BallProp,
    quat_samples: np.ndarray,
    quat_reference: tuple[float, float, float, float] | None,
) -> None:
    assert ball.binding is not None
    n = len(quats)
    ref_q = (
        ball.binding.reference_orientation
        if quat_reference is None
        else UnitQuaternion(*quat_reference)
    )
    for i in range(n):
        row = quat_samples[i]
        if not np.all(np.isfinite(row)) or float(np.linalg.norm(row)) < 1e-12:
            continue
        q_now = UnitQuaternion(float(row[0]), float(row[1]), float(row[2]), float(row[3]))
        vis_rel = ball.binding.visual_rotation(q_now, ref_q)
        quats[i] = (vis_rel.w, vis_rel.x, vis_rel.y, vis_rel.z)
        for m_idx, local_dir in enumerate(ball.surface_marks):
            if f"mark_{m_idx}" in xyz:
                xyz[f"mark_{m_idx}"][i] = ball.surface.material_point(local_dir, vis_rel)


def _eval_visual_ball(
    xyz: dict[str, np.ndarray], quats: np.ndarray, ball: BallProp, ref_frames: np.ndarray,
    cameras: Mapping[str, CameraModel], *, times: np.ndarray | None = None,
) -> None:  # fmt: skip
    assert ball.visual_reference_frame is not None
    if (ref_state := ball_visual_state(ball, ball.visual_reference_frame, cameras)) is None:
        return
    n, centre_arr = len(ref_frames), np.asarray(ball.surface.centre, dtype=np.float64)
    sorted_vfs = sorted(ball.visual_frames, key=lambda item: item.frame)
    solved_quats: dict[int, tuple[float, float, float, float]] = {}
    for vf in sorted_vfs:
        if (v_state := ball_visual_state(ball, vf.frame, cameras)) is None:
            continue
        solved_quats[vf.frame] = q_tuple = visual_ball_quat(
            ref_state.marks, v_state.marks, centre_arr
        )
        if len(rows := np.flatnonzero(ref_frames == vf.frame)):
            quats[rows] = q_tuple
            for m_idx, pt in enumerate(v_state.marks):
                if f"landmark_{m_idx}" in xyz:
                    xyz[f"landmark_{m_idx}"][rows] = pt
    valid_dt = (
        _valid_steps(np.diff(times)) if times is not None and len(times) == n and n >= 2 else None
    )
    ref_vecs = [
        (float(m[0] - centre_arr[0]), float(m[1] - centre_arr[1]), float(m[2] - centre_arr[2]))
        for m in ref_state.marks
    ]
    for vf_a, vf_b in zip(sorted_vfs, sorted_vfs[1:], strict=False):
        q_a, q_b = solved_quats.get(vf_a.frame), solved_quats.get(vf_b.frame)
        if q_a is None or q_b is None:
            continue
        mid_idx, alphas = _visual_span_alpha(ref_frames, times, vf_a.frame, vf_b.frame, valid_dt)
        if len(mid_idx):
            quats[mid_idx] = q_mid = _slerp_unit_pair(q_a, q_b, alphas)
            for k_i, row_i in enumerate(mid_idx):
                uq = UnitQuaternion(
                    float(q_mid[k_i, 0]),
                    float(q_mid[k_i, 1]),
                    float(q_mid[k_i, 2]),
                    float(q_mid[k_i, 3]),
                )
                for m_idx, rvec in enumerate(ref_vecs):
                    if f"landmark_{m_idx}" in xyz:
                        rv = uq.rotate(rvec)
                        xyz[f"landmark_{m_idx}"][int(row_i)] = (
                            float(centre_arr[0] + rv[0]),
                            float(centre_arr[1] + rv[1]),
                            float(centre_arr[2] + rv[2]),
                        )


def enforce_quaternion_hemisphere(quats: np.ndarray) -> np.ndarray:
    """Flip antipodal signs so every finite quaternion aligns with the preceding finite one."""
    last_finite: np.ndarray | None = None
    for i in range(len(quats)):
        if np.all(np.isfinite(quats[i])):
            if last_finite is not None and float(np.dot(quats[i], last_finite)) < 0.0:
                quats[i] = -quats[i]
            last_finite = quats[i]
    return quats


def visual_ball_quat(
    ref_marks: tuple[tuple[float, float, float], ...],
    cur_marks: tuple[tuple[float, float, float], ...],
    centre: np.ndarray,
) -> tuple[float, float, float, float]:
    """Solve the proper orthogonal rotation from *ref_marks* to *cur_marks* around *centre*."""
    origin = np.stack([np.asarray(p, dtype=np.float64) - centre for p in ref_marks])
    target = np.stack([np.asarray(p, dtype=np.float64) - centre for p in cur_marks])
    left, _s, right = np.linalg.svd(target.T @ origin)
    corr = np.diag((1.0, 1.0, float(np.linalg.det(left @ right))))
    qx, qy, qz, qw = Rotation.from_matrix(left @ corr @ right).as_quat()
    return (float(qw), float(qx), float(qy), float(qz))


def quaternion_angular_speed(quats: np.ndarray, times: np.ndarray) -> np.ndarray:
    """Compute instantaneous angular speed in deg/s across consecutive finite quaternions."""
    n = len(quats)
    speed = np.full(n, np.nan, dtype=np.float64)
    if n < 2:
        return speed
    dt = np.diff(times)
    ok = (
        np.all(np.isfinite(quats[:-1]), axis=1)
        & np.all(np.isfinite(quats[1:]), axis=1)
        & _valid_steps(dt)
    )
    deg = np.full(n - 1, np.nan, dtype=np.float64)
    if np.any(ok):
        q0 = quats[:-1][ok]
        q1 = quats[1:][ok]
        q0 = q0 / np.maximum(np.linalg.norm(q0, axis=1, keepdims=True), 1e-12)
        q1 = q1 / np.maximum(np.linalg.norm(q1, axis=1, keepdims=True), 1e-12)
        aligned = np.where(np.sum(q0 * q1, axis=1, keepdims=True) < 0.0, -q1, q1)
        diff_norm = np.linalg.norm(aligned - q0, axis=1)
        sum_norm = np.linalg.norm(aligned + q0, axis=1)
        deg[ok] = np.degrees(4.0 * np.arctan2(diff_norm, sum_norm))
    seg = np.where(ok, deg / np.where(dt > 1e-9, dt, 1.0), np.nan)
    if n > 2:
        both = ok[:-1] & ok[1:]
        h_prev = dt[:-1]
        h_next = dt[1:]
        denom = np.where(both, h_prev + h_next, 1.0)
        weighted = (h_next * seg[:-1] + h_prev * seg[1:]) / denom
        speed[1:-1] = np.where(
            both,
            weighted,
            np.where(ok[:-1], seg[:-1], np.where(ok[1:], seg[1:], np.nan)),
        )
    if ok[0]:
        speed[0] = seg[0]
    if ok[-1]:
        speed[-1] = seg[-1]
    return speed


def parse_wheel_bar_index(feature_id: str) -> int | None:
    """Extract the integer bar index from ``bar_<i>_left`` or ``bar_<i>_right``."""
    if not feature_id.startswith("bar_"):
        return None
    parts = feature_id.split("_")
    if len(parts) == 3 and parts[1].isdigit() and parts[2] in ("left", "right"):
        return int(parts[1])
    return None


def wheel_facing_matrix(wheel: Wheel, camera: CameraModel, turn_deg: np.ndarray) -> np.ndarray:
    """Return ``(T, bar_count)`` boolean matrix indicating camera-facing bars."""
    n = len(turn_deg)
    bar_count = wheel.geometry.bar_count
    facing_mat = np.zeros((n, bar_count), dtype=bool)
    valid = np.isfinite(turn_deg)
    if not np.any(valid):
        return facing_mat
    geom = wheel.geometry
    x_ax, y_ax, _ = geom.basis()
    cam_pos = camera_centre(camera)
    centre_arr = np.asarray(geom.centre, dtype=np.float64)
    angles = np.radians(
        turn_deg[valid, None]
        + np.arange(bar_count, dtype=np.float64)[None, :] * (360.0 / bar_count)
    )
    radial = np.cos(angles)[:, :, None] * x_ax + np.sin(angles)[:, :, None] * y_ax
    rim_mid = centre_arr + geom.radius * radial
    to_cam = cam_pos - rim_mid
    norms = np.maximum(np.linalg.norm(to_cam, axis=2), 1e-12)
    dots = np.sum(radial * (to_cam / norms[:, :, None]), axis=2)
    facing_mat[valid] = dots >= _WHEEL_FACING_LIMIT
    return facing_mat
