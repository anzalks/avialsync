"""Headless optical proposal, derived-unit, and interaction distance helpers."""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping
from typing import Any

import numpy as np

from avialsync.core import physical_props as _pp
from avialsync.core.arena_props import ArenaProp
from avialsync.core.arena_shapes import unit_scale
from avialsync.core.calibration import CameraModel
from avialsync.core.prop_eval_helpers import sample_2d_prop_locus
from avialsync.core.prop_kinematics_helpers import (
    eval_dynamic_part_distances,
    solve_visual_belt_travels,
)
from avialsync.core.visual_prop_tracking import BeltVisualState
from avialsync.core.wheel import Wheel

_LINEAR_DERIVED = (
    "travel",
    "body_length",
    "body_width",
    "spine_length",
    "nose_to_tail_distance",
    "cumulative_distance",
)
_SPEED_DERIVED = ("rim_speed", "speed", "animal_speed", "bob_speed", "surface_speed")


def resolve_derived_channel_unit(
    col: str, declared: str, xyz_unit: str, overrides: Mapping[str, str]
) -> str:
    """Resolve physical unit string for a derived kinematic or morphometry column."""
    if col in overrides:
        return overrides[col]
    if declared:
        return declared
    low = col.strip().lower()
    if (
        low in _LINEAR_DERIVED
        or low.endswith("_travel")
        or low.startswith(("stance_width_", "dist_to_"))
        or "_dist_to_" in low
    ):
        return xyz_unit
    if low in ("body_form_area", "body_area"):
        return f"{xyz_unit}^2" if xyz_unit else ""
    if (
        low in _SPEED_DERIVED
        or low.endswith(("_rim_speed", "_speed", "_bob_speed", "_surface_speed"))
        or low.startswith(("vel_", "speed"))
    ):
        return f"{xyz_unit}/s" if xyz_unit else "units/s"
    if low == "animal_accel" or low.endswith("_accel"):
        return f"{xyz_unit}/s^2" if xyz_unit else "units/s^2"
    return ""


def build_belt_proposals(
    belt: _pp.BeltProp, view: Any, traj: Any, max_p: int
) -> tuple[_pp.BeltVisualFrame, ...]:
    """Select up to *max_p* visible top-run seam keyframes for optical belt review."""
    cam_name, cam, side_pv = view
    f_idx, raw_disp, qual, _laps, s0 = traj
    if max_p <= 0 or len(f_idx) == 0:
        return ()
    v0, v1 = np.asarray(belt.track.vertices[0]), np.asarray(belt.track.vertices[1])
    rl = belt.rollers.run_length if belt.rollers is not None else float(np.linalg.norm(v1 - v0))
    loop_l = max(belt.path_length, 1e-9)
    disp_arr, qual_arr = np.asarray(raw_disp, dtype=np.float64), np.asarray(qual, dtype=np.float64)
    cands = (
        [s0] if not belt.track.closed else [(s0 + m * loop_l / 12.0) % loop_l for m in range(12)]
    )
    best_s, best_vis = float(cands[0]), np.empty(0, dtype=np.intp)
    for sc in cands:
        rs = sc + disp_arr
        ps_arr = np.mod(rs, loop_l) if belt.track.closed else rs
        vis = np.flatnonzero((qual_arr >= 0.1) & (ps_arr >= 0.05 * rl) & (ps_arr <= 0.95 * rl))
        if len(vis) > len(best_vis):
            best_s, best_vis = float(sc), vis
    if len(best_vis) == 0:
        return ()
    picks = best_vis[
        np.unique(np.rint(np.linspace(0, len(best_vis) - 1, min(max_p, len(best_vis)))).astype(int))
    ]
    out: list[_pp.BeltVisualFrame] = []
    for k in picks:
        raw_s = best_s + float(disp_arr[k])
        ps = raw_s % loop_l if belt.track.closed else raw_s
        pt3 = belt.rollers.point_at(ps) if belt.rollers else belt.track.material_point(0.0, ps)
        assert pt3 is not None
        px = (
            side_pv.pixel(pt3[0], pt3[1])
            if side_pv is not None
            else (tuple(cam.project(np.asarray(pt3))[0]) if cam is not None else None)
        )
        if px is not None:
            ck = _pp.StepClick(cam_name, int(f_idx[k]), float(px[0]), float(px[1]))
            lp = int(math.floor(raw_s / loop_l)) if belt.track.closed else None
            out.append(_pp.BeltVisualFrame(int(f_idx[k]), _pp.LadderPoint().with_click(ck), lap=lp))
    return tuple(out)


def _resolve_locus_and_scale(
    prop: _pp.PhysicalProp,
    is_3d_pose: bool,
    arena_plane: bool,
    camera_model: CameraModel | None,
    static_3d: tuple[np.ndarray, float],
    arena_2d_fn: Callable[[ArenaProp], tuple[np.ndarray, float]],
) -> tuple[np.ndarray, float, str, float]:
    prop_u = prop.spec.units if isinstance(prop, Wheel) else prop.units
    w_scale = (
        1.0 / prop.world_per_unit
        if (is_3d_pose and isinstance(prop, Wheel) and prop.world_per_unit > 0.0)
        else 1.0
    )
    if is_3d_pose:
        return static_3d[0], static_3d[1], prop_u, w_scale
    if isinstance(prop, ArenaProp) and arena_plane:
        loc2, rad2 = arena_2d_fn(prop)
        return loc2, rad2, prop_u, w_scale
    loc_p, rad_p, u_p = sample_2d_prop_locus(prop, camera_model, static_3d)
    return loc_p, rad_p, u_p, w_scale


def _visual_3d_belt_marks(
    prop: _pp.PhysicalProp, is_3d_pose: bool, times: np.ndarray
) -> np.ndarray | None:
    if not (
        is_3d_pose
        and isinstance(prop, _pp.BeltProp)
        and prop.rollers is not None
        and prop.visual_frames
        and prop.side_view is None
        and prop.travel_direction is not None
    ):
        return None
    vfs = sorted(prop.visual_frames, key=lambda v: v.frame)
    states = {
        vf.frame: BeltVisualState(cl, s_d, off, vf.point.error_px or 0.0, vf.lap)
        for vf in vfs
        if vf.point.xyz is not None
        for off, s_d, cl in (prop.rollers.closest(vf.point.xyz),)
    }
    trav, ref_s, sign = solve_visual_belt_travels(prop, vfs, states)
    if not trav:
        return None
    out = np.full((len(times), 3), np.nan, dtype=np.float64)
    ks = sorted(trav)
    t_interp = np.interp(np.arange(len(times)), ks, [trav[k] for k in ks])
    for i in range(ks[0], min(len(times), ks[-1] + 1)):
        out[i] = prop.rollers.point_at(ref_s + sign * float(t_interp[i]))
    return out


def compute_part_prop_distances(
    prop: _pp.PhysicalProp,
    times: np.ndarray,
    norm_parts: Mapping[str, np.ndarray],
    is_3d_pose: bool,
    arena_plane: bool,
    camera_model: CameraModel | None,
    wheel_turn_deg: np.ndarray | None,
    static_3d: tuple[np.ndarray, float],
    arena_2d_fn: Callable[[ArenaProp], tuple[np.ndarray, float]],
    token_fn: Callable[[str], str],
    nearest_fn: Callable[[np.ndarray, np.ndarray, float], tuple[np.ndarray, np.ndarray]],
    channels: dict[str, np.ndarray],
    units: dict[str, str],
) -> tuple[dict[str, np.ndarray], float]:
    """Populate ``<part>_dist_to_<prop>`` channels and return ``(nearest_points, radius)``."""
    prefix, n = token_fn(prop.name), len(times)
    locus, rad, unit_str, w_scale = _resolve_locus_and_scale(
        prop, is_3d_pose, arena_plane, camera_model, static_3d, arena_2d_fn
    )
    ref_t0 = prop._time_origin(times) if isinstance(prop, ArenaProp) else 0.0
    is_dyn_3d = is_3d_pose and (
        (isinstance(prop, ArenaProp) and prop.shape in ("rotarod", "pendulum"))
        or (isinstance(prop, Wheel) and wheel_turn_deg is not None and len(wheel_turn_deg) == n)
    )
    belt_marks = _visual_3d_belt_marks(prop, is_3d_pose, times)
    pend_r = (
        max(3.0 * unit_scale(prop.units), prop.param("bob_radius", 0.08 * prop._dims()[1]))
        if (
            not is_3d_pose
            and isinstance(prop, ArenaProp)
            and arena_plane
            and prop.shape == "pendulum"
        )
        else None
    )
    nearest: dict[str, np.ndarray] = {}
    for bp_name, coords in norm_parts.items():
        ch_key = f"{token_fn(bp_name)}_dist_to_{prefix}"
        d_arr, near_pts = eval_dynamic_part_distances(
            prop,
            coords,
            times,
            ref_t0,
            locus,
            rad,
            w_scale,
            is_dyn_3d,
            belt_marks,
            wheel_turn_deg,
            pend_r,
            nearest_fn,
        )
        channels[ch_key], units[ch_key], nearest[bp_name] = d_arr, unit_str, near_pts
    return nearest, rad
