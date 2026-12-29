"""Headless 3D and 2D trajectory evaluation for physical props."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import overload

import numpy as np

from avialsync.core.arena_props import ArenaProp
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
    ladder_2d_feature_pixels,
    ladder_feature_points,
    prop_features_for,
    sanitize_feature_token,
)
from avialsync.core.wheel import Wheel, camera_centre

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
    linear_unit: str | None = None


def _prop_linear_unit(prop: PhysicalProp) -> str:
    return prop.spec.units if isinstance(prop, Wheel) else prop.units


def evaluate_prop_3d(
    prop: PhysicalProp, frame_indices: np.ndarray, master_times: np.ndarray, *,
    cameras: Mapping[str, CameraModel] | None = None,
    selected_features: Sequence[str] | None = None, include_derived: bool = True,
    scalar_samples: np.ndarray | None = None, scalar_reference: float | None = None,
    quaternion_samples: np.ndarray | None = None,
    quaternion_reference: tuple[float, float, float, float] | None = None,
    reference_frames: np.ndarray | None = None, derived_prefix: str | None = None,
) -> PropEvaluated3D:  # fmt: skip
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
    prefix = (
        sanitize_feature_token(prop.name, "prop", guard_axis_suffix=False)
        if derived_prefix is None
        else derived_prefix
    )
    xyz, derived, turn = _dispatch_prop_eval(
        prop, ref_frames, times, cam_map, wanted, scalar_samples, scalar_reference,
        quaternion_samples, quaternion_reference, prefix,
    )  # fmt: skip
    derived_units = {cid: unit for cid, _lbl, unit in derived_specs_for_prop(prop, prefix=prefix)}
    return PropEvaluated3D(
        frames,
        times,
        xyz,
        derived if include_derived else {},
        derived_units,
        turn,
        _prop_linear_unit(prop),
    )


def _dispatch_prop_eval(
    prop: PhysicalProp, ref_frames: np.ndarray, times: np.ndarray,
    cam_map: dict[str, CameraModel], wanted: tuple[str, ...],
    scalar_samples: np.ndarray | None, scalar_reference: float | None,
    quaternion_samples: np.ndarray | None,
    quaternion_reference: tuple[float, float, float, float] | None, prefix: str,
) -> tuple[dict[str, np.ndarray], dict[str, np.ndarray], np.ndarray | None]:  # fmt: skip
    if isinstance(prop, Wheel):
        return _eval_wheel(
            prop, ref_frames, times, wanted, scalar_samples, scalar_reference, prefix
        )
    if isinstance(prop, Ladder):
        return _eval_ladder(prop, len(ref_frames), cam_map, wanted), {}, None
    if isinstance(prop, BeltProp):
        xyz, derived = _eval_belt(
            prop, ref_frames, times, cam_map, wanted, scalar_samples, scalar_reference, prefix
        )
        return xyz, derived, None
    if isinstance(prop, ArenaProp):
        xyz, derived = _eval_arena(prop, times, wanted, prefix)
        return xyz, derived, None
    xyz, derived = _eval_ball(
        prop, ref_frames, times, cam_map, wanted, quaternion_samples, quaternion_reference, prefix
    )
    return xyz, derived, None


def _eval_wheel(
    wheel: Wheel,
    ref_frames: np.ndarray,
    times: np.ndarray,
    wanted: tuple[str, ...],
    encoder_samples: np.ndarray | None,
    encoder_reference: float | None,
    prefix: str,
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
    omega = finite_gradient(turn, times)
    scale = wheel.world_per_unit
    physical_radius = geom.radius / scale if math.isfinite(scale) and scale > 0.0 else geom.radius
    derived = {
        f"{prefix}_turn_deg": turn,
        f"{prefix}_angular_velocity_deg_s": omega,
        f"{prefix}_rim_speed": np.radians(omega) * physical_radius,
    }
    return ordered_xyz, derived, turn


def _eval_ladder(
    ladder: Ladder,
    count: int,
    cameras: Mapping[str, CameraModel],
    wanted: tuple[str, ...],
) -> dict[str, np.ndarray]:
    static_pts = {spec.feature_id: xyz for spec, xyz in ladder_feature_points(ladder, cameras)}
    nan_pt = (float("nan"), float("nan"), float("nan"))
    return {fid: constant_xyz(static_pts.get(fid, nan_pt), count) for fid in wanted}


def _eval_belt(
    belt: BeltProp,
    ref_frames: np.ndarray,
    times: np.ndarray,
    cameras: Mapping[str, CameraModel],
    wanted: tuple[str, ...],
    scalar_samples: np.ndarray | None,
    scalar_reference: float | None,
    prefix: str,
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
        belt, ref_frames, cameras, scalar_samples, scalar_reference, times=times
    )
    if "surface_mark" in wanted_set:
        xyz["surface_mark"] = mark_xyz
    ordered_xyz = {fid: xyz[fid] for fid in wanted}
    derived: dict[str, np.ndarray] = {}
    if belt.binding is not None or belt.visual_frames:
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
    prefix: str,
) -> tuple[dict[str, np.ndarray], dict[str, np.ndarray]]:
    n = len(ref_frames)
    wanted_set = set(wanted)
    xyz: dict[str, np.ndarray] = {}
    if "centre" in wanted_set:
        xyz["centre"] = constant_xyz(ball.surface.centre, n)
    quats = populate_ball_motion(
        xyz, ball, ref_frames, cameras, wanted_set, quat_samples, quat_reference, times=times
    )
    ordered_xyz = {fid: xyz[fid] for fid in wanted}
    derived: dict[str, np.ndarray] = {}
    if ball.binding is not None or ball.visual_frames:
        derived[f"{prefix}_quat_w"] = quats[:, 0]
        derived[f"{prefix}_quat_qx"] = quats[:, 1]
        derived[f"{prefix}_quat_qy"] = quats[:, 2]
        derived[f"{prefix}_quat_qz"] = quats[:, 3]
        derived[f"{prefix}_angular_speed_deg_s"] = quaternion_angular_speed(quats, times)
    return ordered_xyz, derived


def _eval_arena(
    arena: ArenaProp, times: np.ndarray, wanted: tuple[str, ...], prefix: str
) -> tuple[dict[str, np.ndarray], dict[str, np.ndarray]]:
    n = len(times)
    nan_pt = (float("nan"), float("nan"), float("nan"))
    static_map: dict[str, tuple[float, float, float]] = {}
    if arena.has_3d():
        for idx, pt in enumerate(arena.points_3d):
            static_map[f"anchor_{idx + 1}"] = pt
    for zone in arena.zones():
        if (z_pt := arena.plane_to_3d(*zone.centroid(), 0.0)) is not None:
            static_map[f"zone_{zone.zone_id}"] = z_pt
    dyn_key = "rod_mark" if arena.shape == "rotarod" else "bob" if arena.shape == "pendulum" else ""
    ref_t0 = arena._time_origin(times)
    xyz: dict[str, np.ndarray] = {}
    for fid in wanted:
        if fid == dyn_key and arena.has_3d():
            arr = np.full((n, 3), np.nan, dtype=np.float64)
            for i, tv in enumerate(times):
                if (uvz := arena.dynamic_point_uvw(float(tv), ref_t0=ref_t0)) is not None:
                    p3 = arena.plane_to_3d(*uvz)
                    assert p3 is not None
                    arr[i] = p3
            xyz[fid] = arr
        else:
            xyz[fid] = constant_xyz(static_map.get(fid, nan_pt), n)
    if arena.shape == "rotarod":
        rpm, speed = arena.rotarod_kinematics(times)
        return xyz, {f"{prefix}_rpm": rpm, f"{prefix}_surface_speed": speed}
    if arena.shape == "pendulum":
        ang, omg, bspd = arena.pendulum_kinematics(times)
        return xyz, {
            f"{prefix}_angle_deg": ang,
            f"{prefix}_angular_velocity_deg_s": omg,
            f"{prefix}_bob_speed": bspd,
        }
    return xyz, {}


@overload
def project_prop_to_camera(
    prop: PhysicalProp,
    camera: CameraModel | None,
    evaluated: PropEvaluated3D,
    *,
    camera_name: str = "",
    camera_model: CameraModel | None = None,
) -> dict[str, np.ndarray]: ...


@overload
def project_prop_to_camera(
    prop: PhysicalProp,
    camera: PropEvaluated3D,
    evaluated: str = "",
    camera_model: CameraModel | None = None,
    *,
    camera_name: str = "",
) -> dict[str, np.ndarray]: ...


def project_prop_to_camera(
    prop: PhysicalProp,
    camera: CameraModel | PropEvaluated3D | None,
    evaluated: PropEvaluated3D | str = "",
    camera_model: CameraModel | None = None,
    *,
    camera_name: str = "",
) -> dict[str, np.ndarray]:
    """Project evaluated prop features into ``(T, 3)`` ``(x, y, likelihood)`` arrays."""
    if isinstance(camera, PropEvaluated3D):
        ev = camera
        cam_name = evaluated if isinstance(evaluated, str) and evaluated else camera_name
        cam = camera_model
    else:
        assert isinstance(evaluated, PropEvaluated3D)
        ev = evaluated
        cam_name = camera_name
        cam = camera if camera is not None else camera_model

    eff_cam = cam_name or (cam.name if cam is not None else "")
    if isinstance(prop, BeltProp) and prop.side_view is not None:
        if prop.rollers is not None and eff_cam and prop.side_view.camera == eff_cam:
            return _project_side_view_belt(prop, ev, cam)
        return {}
    if (
        isinstance(prop, Ladder)
        and eff_cam
        and not any(np.any(np.isfinite(xyz)) for xyz in ev.features_xyz.values())
    ):
        return _project_2d_ladder(prop, ev, eff_cam, cam)
    if isinstance(prop, ArenaProp) and not prop.has_3d():
        return _project_2d_arena(prop, ev, eff_cam, cam) if eff_cam else {}
    if cam is None:
        return {}
    return _project_3d_features(prop, cam, ev)


def _project_3d_features(
    prop: PhysicalProp,
    camera: CameraModel,
    evaluated: PropEvaluated3D,
) -> dict[str, np.ndarray]:
    n = len(evaluated.frame_indices)
    rot = camera.rotation_matrix()
    trans = camera.translation
    cam_pos = camera_centre(camera)
    wheel_facing_map = (
        wheel_facing_matrix(prop, camera, evaluated.wheel_turn_deg)
        if isinstance(prop, Wheel) and evaluated.wheel_turn_deg is not None
        else None
    )
    ball_centre = (
        np.asarray(prop.surface.centre, dtype=np.float64) if isinstance(prop, BallProp) else None
    )
    out: dict[str, np.ndarray] = {}
    for fid, raw_xyz in evaluated.features_xyz.items():
        coords = np.asarray(raw_xyz, dtype=np.float64).reshape(n, 3)
        arr = np.full((n, 3), np.nan, dtype=np.float64)
        finite = np.all(np.isfinite(coords), axis=1)
        if np.any(finite):
            valid_xyz = coords[finite]
            cam_coords = valid_xyz @ rot.T + trans
            in_front = cam_coords[:, 2] > 1e-6
            if np.any(in_front):
                front_xyz = valid_xyz[in_front]
                front_cam = cam_coords[in_front]
                norm_xy = front_cam[:, :2] / front_cam[:, 2:3]
                valid_lens = camera.valid_distortion_mask(norm_xy)
                if np.any(valid_lens):
                    keep = np.flatnonzero(finite)[in_front][valid_lens]
                    kept_xyz = front_xyz[valid_lens]
                    arr[keep, :2] = camera.project_normalised(norm_xy[valid_lens])
                    arr[keep, 2] = _feature_likelihoods(
                        fid, kept_xyz, keep, cam_pos, wheel_facing_map, ball_centre
                    )
        out[fid] = arr
    return out


def _feature_likelihoods(
    fid: str,
    kept_xyz: np.ndarray,
    keep_rows: np.ndarray,
    cam_pos: np.ndarray,
    wheel_facing_map: np.ndarray | None,
    ball_centre: np.ndarray | None,
) -> np.ndarray:
    bar_idx = parse_wheel_bar_index(fid)
    if wheel_facing_map is not None and bar_idx is not None:
        return np.where(wheel_facing_map[keep_rows, bar_idx], 1.0, 0.0)
    if ball_centre is not None and fid != "centre":
        radial = kept_xyz - ball_centre[None, :]
        r_norm = np.linalg.norm(radial, axis=1)
        to_cam = cam_pos[None, :] - kept_xyz
        facing = np.sum(radial * to_cam, axis=1) > 0.0
        return np.where((r_norm <= 1e-9) | facing, 1.0, 0.0)
    return np.ones(len(keep_rows), dtype=np.float64)


def _project_2d_ladder(
    ladder: Ladder,
    evaluated: PropEvaluated3D,
    camera_name: str,
    camera_model: CameraModel | None,
) -> dict[str, np.ndarray]:
    n = len(evaluated.frame_indices)
    pixels = {
        spec.feature_id: px
        for spec, px in ladder_2d_feature_pixels(ladder, camera_name, camera_model)
    }
    if not pixels:
        return {}
    valid_t = np.isfinite(evaluated.master_times)
    out: dict[str, np.ndarray] = {}
    for fid in evaluated.features_xyz:
        arr = np.full((n, 3), np.nan, dtype=np.float64)
        if (px := pixels.get(fid)) is not None and np.any(valid_t):
            arr[valid_t] = (px[0], px[1], 1.0)
        out[fid] = arr
    return out


def _project_2d_arena(
    arena: ArenaProp,
    evaluated: PropEvaluated3D,
    camera_name: str,
    camera_model: CameraModel | None,
) -> dict[str, np.ndarray]:
    n = len(evaluated.frame_indices)
    if (arena.camera and camera_name != arena.camera) or (
        arena.clicks and not any(c.camera == camera_name for c in arena.clicks)
    ):
        return {fid: np.full((n, 3), np.nan, dtype=np.float64) for fid in evaluated.features_xyz}
    clicks = [c for c in arena.clicks if not arena.camera or c.camera == camera_name]
    static_px: dict[str, tuple[float, float]] = {
        f"anchor_{i + 1}": (float(c.x), float(c.y))
        for i, c in enumerate(clicks)
        if c.camera == camera_name
    }
    for zone in arena.zones():
        cu, cv = zone.centroid()
        if (z_px := arena.plane_to_pixel(cu, cv, camera_name, camera_model)) is not None:
            static_px[f"zone_{zone.zone_id}"] = z_px
    dyn_key = "rod_mark" if arena.shape == "rotarod" else "bob" if arena.shape == "pendulum" else ""
    ref_t0 = arena._time_origin(evaluated.master_times)
    valid_t = np.isfinite(evaluated.master_times)
    out: dict[str, np.ndarray] = {}
    for fid in evaluated.features_xyz:
        arr = np.full((n, 3), np.nan, dtype=np.float64)
        if fid == dyn_key:
            for i, mt in enumerate(evaluated.master_times):
                if (uvz := arena.dynamic_point_uvw(float(mt), ref_t0=ref_t0)) is not None and (
                    px := arena.plane_to_pixel(uvz[0], uvz[1], camera_name, camera_model)
                ) is not None:
                    arr[i] = (px[0], px[1], 1.0)
        elif (px := static_px.get(fid)) is not None and np.any(valid_t):
            arr[valid_t] = (px[0], px[1], 1.0)
        out[fid] = arr
    return out


def _project_side_view_belt(
    belt: BeltProp,
    evaluated: PropEvaluated3D,
    camera_model: CameraModel | None = None,
) -> dict[str, np.ndarray]:
    assert belt.side_view is not None and belt.rollers is not None
    n = len(evaluated.frame_indices)
    plane = belt.side_view.plane_view(belt.rollers, camera_model)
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
