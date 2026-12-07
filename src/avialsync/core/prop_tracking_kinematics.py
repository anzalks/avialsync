"""Headless kinematic series, visual-frame motion, and wheel facing helpers for physical props."""

from __future__ import annotations

import math
from collections.abc import Mapping

import numpy as np
from scipy.spatial.transform import Rotation

from avialsync.core.calibration import CameraModel
from avialsync.core.physical_props import BallProp, BeltProp, UnitQuaternion
from avialsync.core.trials import GAP_FACTOR
from avialsync.core.visual_prop_tracking import (
    ball_visual_state,
    belt_visual_state,
    belt_visual_travel,
)
from avialsync.core.wheel import Wheel, camera_centre

__all__ = [
    "belt_motion_arrays",
    "constant_xyz",
    "enforce_quaternion_hemisphere",
    "finite_gradient",
    "parse_wheel_bar_index",
    "populate_ball_motion",
    "populate_wheel_bars",
    "quaternion_angular_speed",
    "visual_ball_quat",
    "wheel_facing_matrix",
    "wheel_turn_series",
]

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
        rate[1:-1] = np.where(
            both,
            0.5 * (seg[:-1] + seg[1:]),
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


def belt_motion_arrays(
    belt: BeltProp,
    ref_frames: np.ndarray,
    cameras: Mapping[str, CameraModel],
    scalar_samples: np.ndarray | None,
    scalar_reference: float | None,
) -> tuple[np.ndarray, np.ndarray]:
    """Evaluate belt signed travel and moving surface-mark 3D coordinates."""
    n = len(ref_frames)
    travel = np.full(n, np.nan, dtype=np.float64)
    mark_xyz = np.full((n, 3), np.nan, dtype=np.float64)
    if belt.binding is not None and scalar_samples is not None and len(scalar_samples) == n:
        assert belt.travel_direction is not None
        tangent = tuple(
            b - a for a, b in zip(belt.track.vertices[0], belt.track.vertices[1], strict=True)
        )
        alignment = sum(a * b for a, b in zip(tangent, belt.travel_direction, strict=True))
        signed_scale = math.copysign(1.0, alignment) * belt.binding.units_per_reading
        ref = (
            belt.binding.reference_reading
            if scalar_reference is None or not math.isfinite(scalar_reference)
            else float(scalar_reference)
        )
        for i in range(n):
            val = float(scalar_samples[i])
            if math.isfinite(val) and (pt := belt.material_point(val, ref)) is not None:
                travel[i] = signed_scale * (val - ref)
                mark_xyz[i] = pt
    elif belt.visual_frames and cameras:
        known = {vf.frame for vf in belt.visual_frames}
        for i, f_val in enumerate(ref_frames):
            f_int = int(f_val)
            if f_int not in known:
                continue
            v_state = belt_visual_state(belt, f_int, cameras)
            if v_state is not None:
                mark_xyz[i] = v_state.point
            if (v_travel := belt_visual_travel(belt, f_int, cameras)) is not None:
                travel[i] = v_travel
    return travel, mark_xyz


def populate_ball_motion(
    xyz: dict[str, np.ndarray],
    ball: BallProp,
    ref_frames: np.ndarray,
    cameras: Mapping[str, CameraModel],
    wanted_set: set[str],
    quat_samples: np.ndarray | None,
    quat_reference: tuple[float, float, float, float] | None,
) -> np.ndarray:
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
            _eval_visual_ball(xyz, quats, ball, ref_frames, cameras)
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
    corr = UnitQuaternion(*ball.binding.orientation_correction)
    corr_inv, ref_inv = corr.inverse(), ref_q.inverse()
    for i in range(n):
        row = quat_samples[i]
        if not np.all(np.isfinite(row)) or float(np.linalg.norm(row)) < 1e-12:
            continue
        q_now = UnitQuaternion(float(row[0]), float(row[1]), float(row[2]), float(row[3]))
        vis_rel = corr.composed(q_now.composed(ref_inv)).composed(corr_inv)
        quats[i] = (vis_rel.w, vis_rel.x, vis_rel.y, vis_rel.z)
        for m_idx, local_dir in enumerate(ball.surface_marks):
            if f"mark_{m_idx}" in xyz:
                xyz[f"mark_{m_idx}"][i] = ball.surface.material_point(local_dir, vis_rel)


def _eval_visual_ball(
    xyz: dict[str, np.ndarray],
    quats: np.ndarray,
    ball: BallProp,
    ref_frames: np.ndarray,
    cameras: Mapping[str, CameraModel],
) -> None:
    assert ball.visual_reference_frame is not None
    ref_state = ball_visual_state(ball, ball.visual_reference_frame, cameras)
    if ref_state is None:
        return
    known = {vf.frame for vf in ball.visual_frames}
    centre_arr = np.asarray(ball.surface.centre, dtype=np.float64)
    for i, f_val in enumerate(ref_frames):
        f_int = int(f_val)
        if f_int in known and (v_state := ball_visual_state(ball, f_int, cameras)) is not None:
            quats[i] = visual_ball_quat(ref_state.marks, v_state.marks, centre_arr)
            for m_idx, pt in enumerate(v_state.marks):
                if f"landmark_{m_idx}" in xyz:
                    xyz[f"landmark_{m_idx}"][i] = pt


def enforce_quaternion_hemisphere(quats: np.ndarray) -> np.ndarray:
    """Flip antipodal signs so consecutive finite quaternions satisfy ``dot(q[i], q[i-1]) >= 0``."""
    for i in range(1, len(quats)):
        if np.all(np.isfinite(quats[i])) and np.all(np.isfinite(quats[i - 1])):
            if float(np.dot(quats[i], quats[i - 1])) < 0.0:
                quats[i] = -quats[i]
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
    dots = np.clip(np.abs(np.sum(quats[:-1] * quats[1:], axis=1)), 0.0, 1.0)
    deg = np.degrees(2.0 * np.arccos(dots))
    seg = np.where(ok, deg / np.where(dt > 1e-9, dt, 1.0), np.nan)
    if n > 2:
        both = ok[:-1] & ok[1:]
        speed[1:-1] = np.where(
            both,
            0.5 * (seg[:-1] + seg[1:]),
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
