"""Headless 3D and 2D trajectory evaluation for physical props."""

from __future__ import annotations

import dataclasses
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

import numpy as np
from scipy.spatial.transform import Rotation

from avialsync.core.calibration import CameraModel
from avialsync.core.physical_props import BallProp, BeltProp, Ladder, PhysicalProp, UnitQuaternion
from avialsync.core.prop_tracking_selection import (
    derived_specs_for_prop,
    generated_ladder_rungs,
    prop_features_for,
    sanitize_feature_token,
)
from avialsync.core.visual_prop_tracking import (
    ball_visual_state,
    belt_visual_state,
    belt_visual_travel,
)
from avialsync.core.wheel import Wheel, camera_centre

__all__ = [
    "PropEvaluated3D",
    "evaluate_prop_3d",
    "project_prop_to_camera",
]

_WHEEL_FACING_LIMIT = -0.2


@dataclass(frozen=True)
class PropEvaluated3D:
    """Evaluated 3D feature coordinates and derived kinematic series on a frame grid."""

    frame_indices: np.ndarray
    master_times: np.ndarray
    features_xyz: dict[str, np.ndarray]
    derived: dict[str, np.ndarray]
    derived_units: dict[str, str]
    wheel_turn_deg: np.ndarray | None = None


def _finite_gradient(values: np.ndarray, times: np.ndarray) -> np.ndarray:
    """Compute ``d(values)/dt`` across consecutive finite samples without bridging gaps."""
    n = len(values)
    rate = np.full(n, np.nan, dtype=np.float64)
    if n < 2:
        return rate
    dt = np.diff(times)
    dv = np.diff(values)
    ok = np.isfinite(values[:-1]) & np.isfinite(values[1:]) & (dt > 1e-9)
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


def evaluate_prop_3d(
    prop: PhysicalProp,
    frame_indices: np.ndarray,
    master_times: np.ndarray,
    *,
    cameras: Mapping[str, CameraModel] | None = None,
    selected_features: Sequence[str] | None = None,
    include_derived: bool = True,
    scalar_samples: np.ndarray | None = None,
    scalar_reference: float | None = None,
    quaternion_samples: np.ndarray | None = None,
    quaternion_reference: tuple[float, float, float, float] | None = None,
) -> PropEvaluated3D:
    """Evaluate selected 3D prop landmarks and derived channels at *frame_indices*."""
    frames = np.asarray(frame_indices, dtype=np.int64).reshape(-1)
    times = np.asarray(master_times, dtype=np.float64).reshape(-1)
    if len(frames) != len(times):
        raise ValueError("frame_indices and master_times must have equal length.")
    cam_map = dict(cameras or {})
    all_specs = prop_features_for(prop, cam_map)
    wanted = (
        tuple(s.feature_id for s in all_specs)
        if selected_features is None
        else tuple(s.feature_id for s in all_specs if s.feature_id in set(selected_features))
    )

    if isinstance(prop, Wheel):
        xyz, derived, turn = _eval_wheel(
            prop, frames, times, wanted, scalar_samples, scalar_reference
        )
    elif isinstance(prop, Ladder):
        xyz, derived, turn = _eval_ladder(prop, len(frames), cam_map, wanted), {}, None
    elif isinstance(prop, BeltProp):
        xyz, derived, turn = (
            *_eval_belt(prop, frames, times, cam_map, wanted, scalar_samples, scalar_reference),
            None,
        )
    elif isinstance(prop, BallProp):
        xyz, derived, turn = (
            *_eval_ball(
                prop, frames, times, cam_map, wanted, quaternion_samples, quaternion_reference
            ),
            None,
        )
    else:  # pragma: no cover - exhaustive union
        xyz, derived, turn = {}, {}, None

    derived_units = {cid: unit for cid, _lbl, unit in derived_specs_for_prop(prop)}
    return PropEvaluated3D(
        frame_indices=frames,
        master_times=times,
        features_xyz=xyz,
        derived=derived if include_derived else {},
        derived_units=derived_units,
        wheel_turn_deg=turn,
    )


def _constant_xyz(point: tuple[float, float, float], count: int) -> np.ndarray:
    arr = np.empty((count, 3), dtype=np.float64)
    arr[:, 0] = point[0]
    arr[:, 1] = point[1]
    arr[:, 2] = point[2]
    return arr


def _wheel_turn_series(
    wheel: Wheel,
    frames: np.ndarray,
    encoder_samples: np.ndarray | None,
    encoder_reference: float | None,
) -> np.ndarray:
    turn = np.full(len(frames), np.nan, dtype=np.float64)
    binding = wheel.binding
    if binding is not None and encoder_samples is not None and len(encoder_samples) == len(frames):
        ref = (
            binding.reference_angle
            if encoder_reference is None or not math.isfinite(encoder_reference)
            else float(encoder_reference)
        )
        for i in range(len(frames)):
            val = float(encoder_samples[i])
            if math.isfinite(val):
                turn[i] = binding.turn(val, ref)
            elif int(frames[i]) == wheel.frame:
                turn[i] = 0.0
    else:
        turn[frames == wheel.frame] = 0.0
    return turn


def _eval_wheel(
    wheel: Wheel,
    frames: np.ndarray,
    times: np.ndarray,
    wanted: tuple[str, ...],
    encoder_samples: np.ndarray | None,
    encoder_reference: float | None,
) -> tuple[dict[str, np.ndarray], dict[str, np.ndarray], np.ndarray]:
    n = len(frames)
    turn = _wheel_turn_series(wheel, frames, encoder_samples, encoder_reference)
    geom = wheel.geometry
    x_ax, y_ax, z_ax = geom.basis()
    centre_arr = np.asarray(geom.centre, dtype=np.float64)
    offset = geom.half_width * z_ax

    wanted_set = set(wanted)
    xyz: dict[str, np.ndarray] = {}
    if "centre" in wanted_set:
        xyz["centre"] = _constant_xyz(geom.centre, n)
    if "axle_left" in wanted_set:
        pt_l = centre_arr - offset
        xyz["axle_left"] = _constant_xyz((float(pt_l[0]), float(pt_l[1]), float(pt_l[2])), n)
    if "axle_right" in wanted_set:
        pt_r = centre_arr + offset
        xyz["axle_right"] = _constant_xyz((float(pt_r[0]), float(pt_r[1]), float(pt_r[2])), n)

    _populate_wheel_bars(xyz, wheel, turn, wanted_set)
    ordered_xyz = {fid: xyz[fid] for fid in wanted if fid in xyz}
    prefix = sanitize_feature_token(wheel.name, "prop")
    omega = _finite_gradient(turn, times)
    derived = {
        f"{prefix}_turn_deg": turn,
        f"{prefix}_angular_velocity_deg_s": omega,
        f"{prefix}_rim_speed": np.radians(omega) * geom.radius,
    }
    return ordered_xyz, derived, turn


def _populate_wheel_bars(
    xyz: dict[str, np.ndarray],
    wheel: Wheel,
    turn: np.ndarray,
    wanted_set: set[str],
) -> None:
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


def _eval_ladder(
    ladder: Ladder,
    count: int,
    cameras: Mapping[str, CameraModel],
    wanted: tuple[str, ...],
) -> dict[str, np.ndarray]:
    resolved = (
        dataclasses.replace(ladder, steps=tuple(s.resolved(cameras) for s in ladder.steps))
        if cameras
        else ladder
    )
    static_pts: dict[str, tuple[float, float, float]] = {}
    used_ids: set[str] = set()
    for step_idx, step in enumerate(resolved.steps):
        base = sanitize_feature_token(step.label, f"step_{step_idx}")
        while base in used_ids:
            base = f"{base}_{step_idx}"
        used_ids.add(base)
        if len(step.points) == 1:
            if (p0 := step.points[0].xyz) is not None:
                static_pts[base] = p0
        elif len(step.points) == 2:
            for side_idx, side in enumerate(("left", "right")):
                if (ps := step.points[side_idx].xyz) is not None:
                    static_pts[f"{base}_{side}"] = ps
        else:
            for pt_idx, pt in enumerate(step.points):
                if pt.xyz is not None:
                    static_pts[f"{base}_pt_{pt_idx}"] = pt.xyz
    for num, ends in generated_ladder_rungs(resolved):
        if len(ends) == 1 and ends[0] is not None:
            static_pts[f"est_step_{num}"] = ends[0]
        elif len(ends) >= 2:
            for side_idx, side in enumerate(("left", "right")):
                pt_xyz = ends[side_idx] if side_idx < len(ends) else None
                if pt_xyz is not None:
                    static_pts[f"est_rung_{num}_{side}"] = pt_xyz
    return {fid: _constant_xyz(static_pts[fid], count) for fid in wanted if fid in static_pts}


def _eval_belt(
    belt: BeltProp,
    frames: np.ndarray,
    times: np.ndarray,
    cameras: Mapping[str, CameraModel],
    wanted: tuple[str, ...],
    scalar_samples: np.ndarray | None,
    scalar_reference: float | None,
) -> tuple[dict[str, np.ndarray], dict[str, np.ndarray]]:
    n = len(frames)
    wanted_set = set(wanted)
    xyz: dict[str, np.ndarray] = {}
    if belt.rollers is not None:
        if "roller_first" in wanted_set:
            xyz["roller_first"] = _constant_xyz(belt.rollers.first, n)
        if "roller_second" in wanted_set:
            xyz["roller_second"] = _constant_xyz(belt.rollers.second, n)
    else:
        for idx, vertex in enumerate(belt.track.vertices):
            if f"vertex_{idx}" in wanted_set:
                xyz[f"vertex_{idx}"] = _constant_xyz(vertex, n)

    travel, mark_xyz = _belt_motion_arrays(belt, frames, cameras, scalar_samples, scalar_reference)
    if "surface_mark" in wanted_set:
        xyz["surface_mark"] = mark_xyz
    ordered_xyz = {fid: xyz[fid] for fid in wanted if fid in xyz}
    derived: dict[str, np.ndarray] = {}
    if belt.binding is not None or belt.visual_frames:
        prefix = sanitize_feature_token(belt.name, "prop")
        derived[f"{prefix}_travel"] = travel
        derived[f"{prefix}_speed"] = _finite_gradient(travel, times)
    return ordered_xyz, derived


def _belt_motion_arrays(
    belt: BeltProp,
    frames: np.ndarray,
    cameras: Mapping[str, CameraModel],
    scalar_samples: np.ndarray | None,
    scalar_reference: float | None,
) -> tuple[np.ndarray, np.ndarray]:
    n = len(frames)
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
        for i, f_val in enumerate(frames):
            f_int = int(f_val)
            if f_int not in known:
                continue
            v_state = belt_visual_state(belt, f_int, cameras)
            if v_state is not None:
                mark_xyz[i] = v_state.point
            if (v_travel := belt_visual_travel(belt, f_int, cameras)) is not None:
                travel[i] = v_travel
    return travel, mark_xyz


def _eval_ball(
    ball: BallProp,
    frames: np.ndarray,
    times: np.ndarray,
    cameras: Mapping[str, CameraModel],
    wanted: tuple[str, ...],
    quat_samples: np.ndarray | None,
    quat_reference: tuple[float, float, float, float] | None,
) -> tuple[dict[str, np.ndarray], dict[str, np.ndarray]]:
    n = len(frames)
    wanted_set = set(wanted)
    xyz: dict[str, np.ndarray] = {}
    if "centre" in wanted_set:
        xyz["centre"] = _constant_xyz(ball.surface.centre, n)
    quats = _populate_ball_motion(
        xyz, ball, frames, cameras, wanted_set, quat_samples, quat_reference
    )
    ordered_xyz = {fid: xyz[fid] for fid in wanted if fid in xyz}
    derived: dict[str, np.ndarray] = {}
    if ball.binding is not None or ball.visual_frames:
        prefix = sanitize_feature_token(ball.name, "prop")
        derived[f"{prefix}_quat_w"] = quats[:, 0]
        derived[f"{prefix}_quat_qx"] = quats[:, 1]
        derived[f"{prefix}_quat_qy"] = quats[:, 2]
        derived[f"{prefix}_quat_qz"] = quats[:, 3]
        derived[f"{prefix}_angular_speed_deg_s"] = _quaternion_angular_speed(quats, times)
    return ordered_xyz, derived


def _populate_ball_motion(
    xyz: dict[str, np.ndarray],
    ball: BallProp,
    frames: np.ndarray,
    cameras: Mapping[str, CameraModel],
    wanted_set: set[str],
    quat_samples: np.ndarray | None,
    quat_reference: tuple[float, float, float, float] | None,
) -> np.ndarray:
    n = len(frames)
    quats = np.full((n, 4), np.nan, dtype=np.float64)
    if ball.binding is not None and quat_samples is not None and len(quat_samples) == n:
        ref_q = (
            ball.binding.reference_orientation
            if quat_reference is None
            else UnitQuaternion(*quat_reference)
        )
        corr = UnitQuaternion(*ball.binding.orientation_correction)
        corr_inv, ref_inv = corr.inverse(), ref_q.inverse()
        for m_idx in range(len(ball.surface_marks)):
            if f"mark_{m_idx}" in wanted_set:
                xyz[f"mark_{m_idx}"] = np.full((n, 3), np.nan, dtype=np.float64)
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
    elif ball.visual_frames and cameras:
        known = {vf.frame for vf in ball.visual_frames}
        ref_state = (
            ball_visual_state(ball, ball.visual_reference_frame, cameras)
            if ball.visual_reference_frame is not None
            else None
        )
        centre_arr = np.asarray(ball.surface.centre, dtype=np.float64)
        for m_idx in range(3):
            if f"landmark_{m_idx}" in wanted_set:
                xyz[f"landmark_{m_idx}"] = np.full((n, 3), np.nan, dtype=np.float64)
        for i, f_val in enumerate(frames):
            f_int = int(f_val)
            if f_int in known and (v_state := ball_visual_state(ball, f_int, cameras)) is not None:
                if ref_state is not None:
                    quats[i] = _visual_ball_quat(ref_state.marks, v_state.marks, centre_arr)
                for m_idx, pt in enumerate(v_state.marks):
                    if f"landmark_{m_idx}" in xyz:
                        xyz[f"landmark_{m_idx}"][i] = pt
    return quats


def _visual_ball_quat(
    ref_marks: tuple[tuple[float, float, float], ...],
    cur_marks: tuple[tuple[float, float, float], ...],
    centre: np.ndarray,
) -> tuple[float, float, float, float]:
    origin = np.stack([np.asarray(p, dtype=np.float64) - centre for p in ref_marks])
    target = np.stack([np.asarray(p, dtype=np.float64) - centre for p in cur_marks])
    left, _s, right = np.linalg.svd(target.T @ origin)
    corr = np.diag((1.0, 1.0, float(np.linalg.det(left @ right))))
    qx, qy, qz, qw = Rotation.from_matrix(left @ corr @ right).as_quat()
    return (float(qw), float(qx), float(qy), float(qz))


def _quaternion_angular_speed(quats: np.ndarray, times: np.ndarray) -> np.ndarray:
    n = len(quats)
    speed = np.full(n, np.nan, dtype=np.float64)
    if n < 2:
        return speed
    dt = np.diff(times)
    ok = (
        np.all(np.isfinite(quats[:-1]), axis=1)
        & np.all(np.isfinite(quats[1:]), axis=1)
        & (dt > 1e-9)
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


def project_prop_to_camera(
    prop: PhysicalProp,
    camera: CameraModel | None,
    evaluated: PropEvaluated3D,
    *,
    camera_name: str = "",
) -> dict[str, np.ndarray]:
    """Project evaluated 3D prop features into ``(T, 3)`` ``(x, y, likelihood)`` arrays."""
    n = len(evaluated.frame_indices)
    if (
        isinstance(prop, BeltProp)
        and prop.side_view is not None
        and prop.rollers is not None
        and camera_name
        and prop.side_view.camera == camera_name
    ):
        return _project_side_view_belt(prop, evaluated)
    if camera is None:
        return {}

    z_axis = camera.rotation_matrix()[2]
    tz = float(camera.translation[2])
    wheel_facing_map = (
        _wheel_facing_matrix(prop, camera, evaluated.wheel_turn_deg)
        if isinstance(prop, Wheel) and evaluated.wheel_turn_deg is not None
        else None
    )
    out: dict[str, np.ndarray] = {}
    for fid, raw_xyz in evaluated.features_xyz.items():
        coords = np.asarray(raw_xyz, dtype=np.float64).reshape(n, 3)
        arr = np.full((n, 3), np.nan, dtype=np.float64)
        finite = np.all(np.isfinite(coords), axis=1)
        if np.any(finite):
            valid_xyz = coords[finite]
            in_front = (valid_xyz @ z_axis + tz) > 0.0
            if np.any(in_front):
                keep = np.flatnonzero(finite)[in_front]
                arr[keep, :2] = camera.project(valid_xyz[in_front])
                bar_idx = _parse_wheel_bar_index(fid)
                if wheel_facing_map is not None and bar_idx is not None:
                    arr[keep, 2] = np.where(wheel_facing_map[keep, bar_idx], 1.0, 0.0)
                else:
                    arr[keep, 2] = 1.0
        out[fid] = arr
    return out


def _project_side_view_belt(belt: BeltProp, evaluated: PropEvaluated3D) -> dict[str, np.ndarray]:
    assert belt.side_view is not None and belt.rollers is not None
    n = len(evaluated.frame_indices)
    plane = belt.side_view.plane_view(belt.rollers)
    out: dict[str, np.ndarray] = {}
    for fid, xyz in evaluated.features_xyz.items():
        arr = np.full((n, 3), np.nan, dtype=np.float64)
        for i in range(n):
            if np.all(np.isfinite(xyz[i])):
                px = plane.pixel(float(xyz[i, 0]), float(xyz[i, 1]))
                if px is not None:
                    arr[i] = (px[0], px[1], 1.0)
        out[fid] = arr
    return out


def _parse_wheel_bar_index(feature_id: str) -> int | None:
    if not feature_id.startswith("bar_"):
        return None
    parts = feature_id.split("_")
    if len(parts) == 3 and parts[1].isdigit() and parts[2] in ("left", "right"):
        return int(parts[1])
    return None


def _wheel_facing_matrix(wheel: Wheel, camera: CameraModel, turn_deg: np.ndarray) -> np.ndarray:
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
