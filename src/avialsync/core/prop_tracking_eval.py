"""Headless 3D and 2D trajectory evaluation for physical props."""

from __future__ import annotations

import dataclasses
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

import numpy as np

from avialsync.core.calibration import CameraModel
from avialsync.core.physical_props import BallProp, BeltProp, Ladder, PhysicalProp
from avialsync.core.prop_tracking_kinematics import (
    belt_motion_arrays,
    constant_xyz,
    finite_gradient,
    parse_wheel_bar_index,
    populate_ball_motion,
    populate_wheel_bars,
    quaternion_angular_speed,
    wheel_facing_matrix,
    wheel_turn_series,
)
from avialsync.core.prop_tracking_selection import (
    derived_specs_for_prop,
    generated_ladder_rungs,
    prop_features_for,
    sanitize_feature_token,
)
from avialsync.core.wheel import Wheel

__all__ = [
    "PropEvaluated3D",
    "evaluate_prop_3d",
    "project_prop_to_camera",
]


@dataclass(frozen=True)
class PropEvaluated3D:
    """Evaluated 3D feature coordinates and derived kinematic series on a frame grid."""

    frame_indices: np.ndarray
    master_times: np.ndarray
    features_xyz: dict[str, np.ndarray]
    derived: dict[str, np.ndarray]
    derived_units: dict[str, str]
    wheel_turn_deg: np.ndarray | None = None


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
    reference_frames: np.ndarray | None = None,
) -> PropEvaluated3D:
    """Evaluate selected 3D prop landmarks and derived channels at *frame_indices*."""
    frames = np.asarray(frame_indices, dtype=np.int64).reshape(-1)
    times = np.asarray(master_times, dtype=np.float64).reshape(-1)
    ref_frames = (
        frames
        if reference_frames is None
        else np.asarray(reference_frames, dtype=np.int64).reshape(-1)
    )
    if len(frames) != len(times) or len(ref_frames) != len(frames):
        raise ValueError("frame_indices, master_times, and reference_frames must match in length.")
    cam_map = dict(cameras or {})
    all_specs = prop_features_for(prop, cam_map)
    wanted = (
        tuple(s.feature_id for s in all_specs)
        if selected_features is None
        else tuple(s.feature_id for s in all_specs if s.feature_id in set(selected_features))
    )

    if isinstance(prop, Wheel):
        xyz, derived, turn = _eval_wheel(
            prop, ref_frames, times, wanted, scalar_samples, scalar_reference
        )
    elif isinstance(prop, Ladder):
        xyz, derived, turn = _eval_ladder(prop, len(frames), cam_map, wanted), {}, None
    elif isinstance(prop, BeltProp):
        xyz, derived = _eval_belt(
            prop, ref_frames, times, cam_map, wanted, scalar_samples, scalar_reference
        )
        turn = None
    else:
        xyz, derived = _eval_ball(
            prop, ref_frames, times, cam_map, wanted, quaternion_samples, quaternion_reference
        )
        turn = None

    derived_units = {cid: unit for cid, _lbl, unit in derived_specs_for_prop(prop)}
    return PropEvaluated3D(
        frame_indices=frames,
        master_times=times,
        features_xyz=xyz,
        derived=derived if include_derived else {},
        derived_units=derived_units,
        wheel_turn_deg=turn,
    )


def _eval_wheel(
    wheel: Wheel,
    ref_frames: np.ndarray,
    times: np.ndarray,
    wanted: tuple[str, ...],
    encoder_samples: np.ndarray | None,
    encoder_reference: float | None,
) -> tuple[dict[str, np.ndarray], dict[str, np.ndarray], np.ndarray]:
    n = len(ref_frames)
    turn = wheel_turn_series(wheel, ref_frames, encoder_samples, encoder_reference)
    geom = wheel.geometry
    _x_ax, _y_ax, z_ax = geom.basis()
    centre_arr = np.asarray(geom.centre, dtype=np.float64)
    offset = geom.half_width * z_ax

    wanted_set = set(wanted)
    xyz: dict[str, np.ndarray] = {}
    if "centre" in wanted_set:
        xyz["centre"] = constant_xyz(geom.centre, n)
    if "axle_left" in wanted_set:
        pt_l = centre_arr - offset
        xyz["axle_left"] = constant_xyz((float(pt_l[0]), float(pt_l[1]), float(pt_l[2])), n)
    if "axle_right" in wanted_set:
        pt_r = centre_arr + offset
        xyz["axle_right"] = constant_xyz((float(pt_r[0]), float(pt_r[1]), float(pt_r[2])), n)

    populate_wheel_bars(xyz, wheel, turn, wanted_set)
    ordered_xyz = {fid: xyz[fid] for fid in wanted}
    prefix = sanitize_feature_token(wheel.name, "prop")
    omega = finite_gradient(turn, times)
    derived = {
        f"{prefix}_turn_deg": turn,
        f"{prefix}_angular_velocity_deg_s": omega,
        f"{prefix}_rim_speed": np.radians(omega) * geom.radius,
    }
    return ordered_xyz, derived, turn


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
        if len(ends) == 1:
            static_pts[f"est_step_{num}"] = ends[0]
        else:
            static_pts[f"est_rung_{num}_left"] = ends[0]
            static_pts[f"est_rung_{num}_right"] = ends[1]
    return {fid: constant_xyz(static_pts[fid], count) for fid in wanted}


def _eval_belt(
    belt: BeltProp,
    ref_frames: np.ndarray,
    times: np.ndarray,
    cameras: Mapping[str, CameraModel],
    wanted: tuple[str, ...],
    scalar_samples: np.ndarray | None,
    scalar_reference: float | None,
) -> tuple[dict[str, np.ndarray], dict[str, np.ndarray]]:
    n = len(ref_frames)
    wanted_set = set(wanted)
    xyz: dict[str, np.ndarray] = {}
    if belt.rollers is not None:
        if "roller_first" in wanted_set:
            xyz["roller_first"] = constant_xyz(belt.rollers.first, n)
        if "roller_second" in wanted_set:
            xyz["roller_second"] = constant_xyz(belt.rollers.second, n)
    else:
        for idx, vertex in enumerate(belt.track.vertices):
            if f"vertex_{idx}" in wanted_set:
                xyz[f"vertex_{idx}"] = constant_xyz(vertex, n)

    travel, mark_xyz = belt_motion_arrays(
        belt, ref_frames, cameras, scalar_samples, scalar_reference
    )
    if "surface_mark" in wanted_set:
        xyz["surface_mark"] = mark_xyz
    ordered_xyz = {fid: xyz[fid] for fid in wanted}
    derived: dict[str, np.ndarray] = {}
    if belt.binding is not None or belt.visual_frames:
        prefix = sanitize_feature_token(belt.name, "prop")
        derived[f"{prefix}_travel"] = travel
        derived[f"{prefix}_speed"] = finite_gradient(travel, times)
    return ordered_xyz, derived


def _eval_ball(
    ball: BallProp,
    ref_frames: np.ndarray,
    times: np.ndarray,
    cameras: Mapping[str, CameraModel],
    wanted: tuple[str, ...],
    quat_samples: np.ndarray | None,
    quat_reference: tuple[float, float, float, float] | None,
) -> tuple[dict[str, np.ndarray], dict[str, np.ndarray]]:
    n = len(ref_frames)
    wanted_set = set(wanted)
    xyz: dict[str, np.ndarray] = {}
    if "centre" in wanted_set:
        xyz["centre"] = constant_xyz(ball.surface.centre, n)
    quats = populate_ball_motion(
        xyz, ball, ref_frames, cameras, wanted_set, quat_samples, quat_reference
    )
    ordered_xyz = {fid: xyz[fid] for fid in wanted}
    derived: dict[str, np.ndarray] = {}
    if ball.binding is not None or ball.visual_frames:
        prefix = sanitize_feature_token(ball.name, "prop")
        derived[f"{prefix}_quat_w"] = quats[:, 0]
        derived[f"{prefix}_quat_qx"] = quats[:, 1]
        derived[f"{prefix}_quat_qy"] = quats[:, 2]
        derived[f"{prefix}_quat_qz"] = quats[:, 3]
        derived[f"{prefix}_angular_speed_deg_s"] = quaternion_angular_speed(quats, times)
    return ordered_xyz, derived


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
        wheel_facing_matrix(prop, camera, evaluated.wheel_turn_deg)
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
                bar_idx = parse_wheel_bar_index(fid)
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
