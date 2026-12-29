"""Animal-to-prop geometric kinematics, head-gaze, zone bouts, and foot-slip detection (Phase B4).

Computes derived interaction channels between tracked animal bodyparts (3D or 2D)
and any accepted :data:`~avialsync.core.physical_props.PhysicalProp`. Proposed
timeline range markers are returned for explicit user review (Rule 8).
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

import numpy as np

from avialsync.core.arena_props import ArenaProp
from avialsync.core.arena_shapes import unit_scale
from avialsync.core.calibration import CameraModel
from avialsync.core.ladder_support import lay_out_rungs
from avialsync.core.physical_props import BallProp, BeltProp, Ladder, PhysicalProp
from avialsync.core.prop_eval_helpers import ray_plane_arena_uv
from avialsync.core.prop_feature_catalog import sanitize_feature_token
from avialsync.core.prop_optical_helpers import compute_part_prop_distances
from avialsync.core.prop_tracking_kinematics import finite_gradient
from avialsync.core.wheel import Wheel

__all__ = ["InteractionResult", "compute_prop_animal_interactions"]

_GAZE_CONE_DEG = 25.0
_PAW_TOKENS = ("paw", "foot", "limb", "hand", "toe", "ankle", "wrist")
_HEAD_FRONT = ("snout", "nose", "head", "beak", "rostrum")
_HEAD_BASE = ("neck", "head_base", "ears", "shoulder", "nape", "centroid", "body")


@dataclass(frozen=True)
class InteractionResult:
    """Derived animal-prop kinematic channels, units, and reviewable bout proposals."""

    times_s: np.ndarray
    channels: dict[str, np.ndarray]
    units: dict[str, str]
    proposed_markers: tuple[tuple[float, float, str], ...] = ()


def _sample_prop_locus_3d(prop: PhysicalProp) -> tuple[np.ndarray, float]:
    """Return ``(locus_points_Mx3, sphere_radius)`` representing *prop* in 3D."""
    if isinstance(prop, BallProp):
        return np.asarray([prop.surface.centre], dtype=np.float64), float(prop.surface.radius)
    if isinstance(prop, Wheel):
        ends = prop.geometry.bar_ends(0.0)
        alphas = np.linspace(0.0, 1.0, 5)[None, :, None]
        bars = ends[:, 0:1, :] * (1.0 - alphas) + ends[:, 1:2, :] * alphas
        return bars.reshape(-1, 3), 0.0
    if isinstance(prop, BeltProp):
        if prop.side_view is not None:
            return np.empty((0, 3), dtype=np.float64), 0.0
        if prop.rollers is not None:
            pts = [prop.rollers.point_at(s) for s in prop.rollers.sample_distances(16)]
            return np.asarray(pts, dtype=np.float64), 0.0
        verts = prop.track.vertices
        segs: list[np.ndarray] = []
        pairs = zip(verts, (*verts[1:], verts[0]) if prop.track.closed else verts[1:], strict=False)
        for a, b in pairs:
            av, bv = np.asarray(a), np.asarray(b)
            segs.extend(av + f * (bv - av) for f in np.linspace(0.0, 1.0, 9))
        return np.asarray(segs, dtype=np.float64), 0.0
    if isinstance(prop, Ladder):
        pts_l: list[np.ndarray] = []
        for step in prop.steps:
            if step.irregular == "missing":
                continue
            known = [np.asarray(p.xyz, dtype=np.float64) for p in step.points if p.xyz is not None]
            if len(known) == 2:
                pts_l.extend(known[0] + f * (known[1] - known[0]) for f in np.linspace(0.0, 1.0, 7))
            else:
                pts_l.extend(known)
        for _num, rung_ends in lay_out_rungs(prop).generated:
            ve = [np.asarray(e, dtype=np.float64) for e in rung_ends if e is not None]
            pts_l.extend(
                (ve[0] + f * (ve[1] - ve[0]) for f in np.linspace(0.0, 1.0, 7))
                if len(ve) == 2
                else ve
            )
        return (np.asarray(pts_l, dtype=np.float64) if pts_l else np.empty((0, 3))), 0.0
    if prop.has_3d():
        if prop.shape == "zone_object" and (c3 := prop.plane_to_3d(0.0, 0.0, 0.0)) is not None:
            us = unit_scale(prop.units)
            return np.asarray([c3], dtype=np.float64), prop.param("radius", 40.0 * us)
        samples: list[tuple[float, float, float]] = []
        for poly, _solid in prop.wireframe_3d(0.0):
            for a_pt, b_pt in zip(poly, poly[1:], strict=False):
                av, bv = np.asarray(a_pt), np.asarray(b_pt)
                for f in np.linspace(0.0, 1.0, 5):
                    p = av + f * (bv - av)
                    samples.append((float(p[0]), float(p[1]), float(p[2])))
        return (
            np.asarray(samples, dtype=np.float64) if samples else np.asarray(prop.points_3d)
        ), 0.0
    return np.empty((0, 3), dtype=np.float64), 0.0


def _sample_arena_locus_2d(arena: ArenaProp) -> tuple[np.ndarray, float]:
    us = unit_scale(arena.units)
    if arena.shape == "zone_object":
        return np.array([[0.0, 0.0]], dtype=np.float64), arena.param("radius", 40.0 * us)
    pts: list[np.ndarray] = []
    for zone in arena.zones():
        for ring in (zone.polygon, *zone.holes):
            for a, b in zip(ring, (*ring[1:], ring[0]), strict=False):
                av, bv = np.asarray(a), np.asarray(b)
                pts.extend(av + f * (bv - av) for f in np.linspace(0.0, 0.8, 5))
    return (np.asarray(pts, dtype=np.float64) if pts else np.zeros((1, 2))), 0.0


def _nearest_locus(
    coords: np.ndarray, locus: np.ndarray, radius: float
) -> tuple[np.ndarray, np.ndarray]:
    """Return ``(min_dist_T, nearest_target_TxD)`` for ``(T, D)`` animal trajectory."""
    n, dim = coords.shape
    dist = np.full(n, np.nan, dtype=np.float64)
    nearest = np.full((n, dim), np.nan, dtype=np.float64)
    if len(locus) == 0:
        return dist, nearest
    finite = np.all(np.isfinite(coords), axis=1)
    if not np.any(finite):
        return dist, nearest
    valid = coords[finite]
    d_mat = np.linalg.norm(locus[None, :, :] - valid[:, None, :], axis=2)
    best_idx = np.argmin(d_mat, axis=1)
    raw_d = d_mat[np.arange(len(valid)), best_idx]
    dist[finite] = np.maximum(0.0, raw_d - radius)
    nearest[finite] = locus[best_idx]
    return dist, nearest


def _resolve_head_pair(
    bodyparts: Mapping[str, np.ndarray], head_pair: tuple[str, str] | None
) -> tuple[str, str] | None:
    if head_pair is not None and head_pair[0] in bodyparts and head_pair[1] in bodyparts:
        return head_pair
    names = list(bodyparts)
    front = next((n for tok in _HEAD_FRONT for n in names if tok in n.lower()), None)
    base = next((n for tok in _HEAD_BASE for n in names if n != front and tok in n.lower()), None)
    return (base, front) if (base is not None and front is not None) else None


def _add_gaze_and_bearing(
    channels: dict[str, np.ndarray], units: dict[str, str], prefix: str,
    base_xyz: np.ndarray, front_xyz: np.ndarray, target_xyz: np.ndarray, target_radius: float,
) -> None:  # fmt: skip
    n = len(front_xyz)
    bearing, gaze, attend = (np.full(n, np.nan, dtype=np.float64) for _ in range(3))
    head_v, to_t = front_xyz - base_xyz, target_xyz - front_xyz
    h_norm, t_norm = np.linalg.norm(head_v, axis=1), np.linalg.norm(to_t, axis=1)
    ok = (
        np.all(np.isfinite(head_v), axis=1)
        & np.all(np.isfinite(to_t), axis=1)
        & (h_norm > 1e-9)
        & (t_norm > 1e-9)
    )
    if np.any(ok):
        hv, tv = head_v[ok], to_t[ok]
        cos_ang = np.clip(np.sum(hv * tv, axis=1) / (h_norm[ok] * t_norm[ok]), -1.0, 1.0)
        center_deg = np.degrees(np.arccos(cos_ang))
        subtend = (
            np.degrees(np.arcsin(np.clip(target_radius / np.maximum(t_norm[ok], 1e-9), 0.0, 1.0)))
            if target_radius > 0
            else 0.0
        )
        gaze_ok = np.maximum(0.0, center_deg - subtend)
        gaze[ok] = gaze_ok
        attend[ok] = np.where(gaze_ok <= _GAZE_CONE_DEG, 1.0, 0.0)
        bearing[ok] = np.degrees(
            np.arctan2(
                hv[:, 0] * tv[:, 1] - hv[:, 1] * tv[:, 0], hv[:, 0] * tv[:, 0] + hv[:, 1] * tv[:, 1]
            )
        )
    channels[f"{prefix}_bearing_deg"], units[f"{prefix}_bearing_deg"] = bearing, "deg"
    channels[f"{prefix}_gaze_angle_deg"], units[f"{prefix}_gaze_angle_deg"] = gaze, "deg"
    channels[f"attending_{prefix}"], units[f"attending_{prefix}"] = attend, ""


def _single_winding_and_dist(
    uv: np.ndarray, polygon: Sequence[tuple[float, float]]
) -> tuple[np.ndarray, np.ndarray]:
    poly = np.asarray(polygon, dtype=np.float64)
    a, b = poly, np.roll(poly, -1, axis=0)
    px, py = uv[:, 0:1], uv[:, 1:2]
    ax, ay, bx, by = a[None, :, 0], a[None, :, 1], b[None, :, 0], b[None, :, 1]
    cross = (bx - ax) * (py - ay) - (by - ay) * (px - ax)
    up = (ay <= py) & (by > py) & (cross > 0.0)
    down = (ay > py) & (by <= py) & (cross < 0.0)
    winding = np.sum(up.astype(np.int32) - down.astype(np.int32), axis=1) != 0
    ex, ey = bx - ax, by - ay
    t_seg = np.clip(
        ((px - ax) * ex + (py - ay) * ey) / np.maximum(ex * ex + ey * ey, 1e-12), 0.0, 1.0
    )
    min_d = np.min(np.hypot(px - (ax + t_seg * ex), py - (ay + t_seg * ey)), axis=1)
    return winding, min_d


def _winding_and_edge_dist(
    uv: np.ndarray,
    polygon: Sequence[tuple[float, float]],
    holes: Sequence[Sequence[tuple[float, float]]] = (),
) -> tuple[np.ndarray, np.ndarray]:
    """Vectorized 2D polygon-minus-holes winding membership and exact edge distance."""
    inside, min_d = _single_winding_and_dist(uv, polygon)
    for hole in holes:
        in_h, d_h = _single_winding_and_dist(uv, hole)
        inside = inside & (~in_h)
        min_d = np.minimum(min_d, d_h)
    return inside, min_d


def _extract_bouts(
    times_s: np.ndarray, mask: np.ndarray, label: str
) -> list[tuple[float, float, str]]:
    bouts: list[tuple[float, float, str]] = []
    in_bout, start_t = False, 0.0
    for i, flag in enumerate(mask):
        if flag and not in_bout:
            in_bout, start_t = True, float(times_s[i])
        elif not flag and in_bout:
            in_bout = False
            bouts.append((start_t, float(times_s[i - 1]), label))
    if in_bout and len(times_s):
        bouts.append((start_t, float(times_s[-1]), label))
    return bouts


def _evaluate_arena_zones(
    arena: ArenaProp, times_s: np.ndarray, uv_body: np.ndarray,
    channels: dict[str, np.ndarray], units: dict[str, str],
) -> list[tuple[float, float, str]]:  # fmt: skip
    proposals: list[tuple[float, float, str]] = []
    n = len(times_s)
    finite = np.all(np.isfinite(uv_body), axis=1)
    dt = np.zeros(n, dtype=np.float64)
    if n > 1:
        raw_dt = np.diff(times_s)
        dt[1:] = np.where(np.isfinite(raw_dt) & (raw_dt > 0.0), raw_dt, 0.0)
    for zone in arena.zones():
        occ, dwell, entries = np.full(n, np.nan), np.zeros(n), np.zeros(n)
        if np.any(finite):
            inside_raw, edge_d = _winding_and_edge_dist(uv_body[finite], zone.polygon, zone.holes)
            hyst, state = 0.5, False
            clean_in = np.zeros(int(np.count_nonzero(finite)), dtype=bool)
            for k, (ins, ed) in enumerate(zip(inside_raw, edge_d, strict=True)):
                if not state and ins and (ed >= hyst or k == 0):
                    state = True
                elif state and (not ins) and ed >= hyst:
                    state = False
                clean_in[k] = state
            occ[finite] = clean_in.astype(np.float64)
            active_full = np.isfinite(occ) & (occ > 0.5)
            dwell = np.cumsum(np.where(active_full, dt, 0.0))
            ent_flags = np.zeros(n, dtype=bool)
            ent_flags[0] = bool(active_full[0])
            if n > 1:
                ent_flags[1:] = active_full[1:] & (~active_full[:-1])
            entries = np.cumsum(ent_flags.astype(np.float64))
            proposals.extend(_extract_bouts(times_s, active_full, f"{arena.name}: {zone.label}"))
        zid = sanitize_feature_token(zone.zone_id, "zone", guard_axis_suffix=False)
        channels[f"in_zone_{zid}"], units[f"in_zone_{zid}"] = occ, ""
        channels[f"dwell_zone_{zid}_s"], units[f"dwell_zone_{zid}_s"] = dwell, "s"
        channels[f"entries_zone_{zid}"], units[f"entries_zone_{zid}"] = entries, ""
    return proposals


def _slip_plane_for(
    prop: PhysicalProp, default_threshold: float
) -> tuple[np.ndarray | None, np.ndarray | None, list[tuple[np.ndarray, str]], float]:
    step_refs: list[tuple[np.ndarray, str]] = []
    eff_thresh = max(1e-3, float(default_threshold))
    if isinstance(prop, Ladder):
        ref_pts: list[np.ndarray] = []
        fallback_pts: list[np.ndarray] = []
        for step in prop.steps:
            s_pts = [np.asarray(p.xyz, dtype=np.float64) for p in step.points if p.xyz is not None]
            if s_pts:
                tag = f" [{step.irregular}]" if step.irregular else ""
                step_refs.append((np.mean(s_pts, axis=0), f"{step.label}{tag}"))
                if step.irregular not in ("missing", "raised", "lowered"):
                    ref_pts.extend(s_pts)
                elif step.irregular != "missing":
                    fallback_pts.extend(s_pts)
        pts_all = ref_pts or fallback_pts
        if len(pts_all) == 1:
            return pts_all[0], np.array([0.0, 0.0, 1.0]), step_refs, eff_thresh
        if len(pts_all) >= 2:
            mat = np.asarray(pts_all, dtype=np.float64)
            origin = np.mean(mat, axis=0)
            _, sing, vh = np.linalg.svd(mat - origin, full_matrices=True)
            if len(sing) >= 2 and float(sing[1]) > 1e-4 * max(1.0, float(sing[0])):
                norm = vh[-1]
            else:
                dir_u = vh[0]
                up = np.array([0.0, 0.0, 1.0] if abs(float(dir_u[2])) < 0.99 else [0.0, 1.0, 0.0])
                perp = up - float(np.dot(up, dir_u)) * dir_u
                norm = perp / max(float(np.linalg.norm(perp)), 1e-9)
            return origin, (norm if float(norm[2]) >= 0.0 else -norm), step_refs, eff_thresh
    elif (
        isinstance(prop, ArenaProp)
        and prop.shape == "beam"
        and (frame := prop._frame_3d()) is not None
    ):
        norm = frame[3] if float(frame[3][2]) >= 0.0 else -frame[3]
        return frame[0], norm, step_refs, prop.param("fault_drop", eff_thresh)
    return None, None, step_refs, eff_thresh


def _detect_foot_slips(
    prop: PhysicalProp, times_s: np.ndarray, bodyparts_3d: Mapping[str, np.ndarray],
    threshold: float, channels: dict[str, np.ndarray], units: dict[str, str],
) -> list[tuple[float, float, str]]:  # fmt: skip
    plane_origin, normal_up, step_refs, eff_thresh = _slip_plane_for(prop, threshold)
    if plane_origin is None or normal_up is None:
        return []
    paws = [n for n in bodyparts_3d if any(t in n.lower() for t in _PAW_TOKENS)] or list(
        bodyparts_3d
    )
    bouts: list[tuple[float, float, str]] = []
    for name in paws:
        xyz = bodyparts_3d[name]
        if xyz.shape[1] < 3:
            continue
        tok = sanitize_feature_token(name, "paw", guard_axis_suffix=False)
        finite = np.all(np.isfinite(xyz), axis=1)
        dz = np.where(finite, (xyz - plane_origin[None, :]) @ normal_up, np.nan)
        vz = finite_gradient(dz, times_s)
        slip = np.zeros(len(times_s), dtype=bool)
        active = False
        for i in range(len(times_s)):
            if not math.isfinite(float(dz[i])):
                active = False
                continue
            v_ok = (not math.isfinite(float(vz[i]))) or float(vz[i]) < 0.0
            if not active and float(dz[i]) < -eff_thresh and v_ok:
                active = True
            elif active and float(dz[i]) >= -0.5 * eff_thresh:
                active = False
            slip[i] = active
        channels[f"{tok}_slip"], units[f"{tok}_slip"] = (
            np.where(finite, slip.astype(np.float64), np.nan),
            "",
        )
        for t0, t1, _raw in _extract_bouts(times_s, slip, name):
            mid = min(max(0, int(np.searchsorted(times_s, 0.5 * (t0 + t1)))), len(xyz) - 1)
            label = f"{name} slip on {prop.name}"
            if step_refs and np.all(np.isfinite(xyz[mid])):
                near_s = min(step_refs, key=lambda sr: float(np.linalg.norm(xyz[mid] - sr[0])))
                label = f"{name} slip near {near_s[1]}"
            bouts.append((t0, t1, label))
    return bouts


def _prepare_bodyparts(
    prop: PhysicalProp,
    n: int,
    bodyparts: Mapping[str, np.ndarray],
    camera_model: CameraModel | None,
) -> tuple[dict[str, np.ndarray], bool, bool]:
    sample_arr = np.asarray(next(iter(bodyparts.values())), dtype=np.float64)
    if sample_arr.ndim == 2 and sample_arr.shape[1] >= 3:
        bad_a = isinstance(prop, ArenaProp) and not prop.has_3d()
        bad_b = isinstance(prop, BeltProp) and prop.side_view is not None
        bad_l = isinstance(prop, Ladder) and not any(
            p.xyz is not None for s in prop.steps for p in s.points
        )
        if bad_a or bad_b or bad_l:
            return {}, True, False
        norm = {
            nm: a[:, :3]
            for nm, raw in bodyparts.items()
            if (a := np.asarray(raw, float)).ndim == 2 and len(a) == n and a.shape[1] >= 3
        }
        return norm, True, False
    norm_2d: dict[str, np.ndarray] = {}
    arena_plane = False
    for name, raw in bodyparts.items():
        arr = np.asarray(raw, dtype=np.float64)
        if arr.ndim != 2 or len(arr) != n or arr.shape[1] < 2:
            continue
        if isinstance(prop, ArenaProp) and not prop.has_3d():
            if (mapped := prop.pixels_to_plane(arr[:, :2], camera_model=camera_model)) is not None:
                norm_2d[name], arena_plane = mapped, True
        elif isinstance(prop, ArenaProp) and prop.has_3d() and camera_model is not None:
            mapped = ray_plane_arena_uv(prop, arr[:, :2], camera_model)
            assert mapped is not None
            norm_2d[name], arena_plane = mapped, True
        else:
            norm_2d[name] = arr[:, :2]
    return norm_2d, False, arena_plane


def _populate_distances_and_gaze(
    prop: PhysicalProp,
    times: np.ndarray,
    norm_parts: Mapping[str, np.ndarray],
    is_3d_pose: bool,
    arena_plane: bool,
    camera_model: CameraModel | None,
    wheel_turn_deg: np.ndarray | None,
    head_pair: tuple[str, str] | None,
    channels: dict[str, np.ndarray],
    units: dict[str, str],
) -> None:
    def _tok(s: str) -> str:
        return sanitize_feature_token(s, "part", guard_axis_suffix=False)

    prefix = sanitize_feature_token(prop.name, "prop", guard_axis_suffix=False)
    nearest, rad = compute_part_prop_distances(
        prop,
        times,
        norm_parts,
        is_3d_pose,
        arena_plane,
        camera_model,
        wheel_turn_deg,
        _sample_prop_locus_3d(prop),
        _sample_arena_locus_2d,
        _tok,
        _nearest_locus,
        channels,
        units,
    )
    if (pair := _resolve_head_pair(norm_parts, head_pair)) is not None:
        _add_gaze_and_bearing(
            channels, units, prefix, norm_parts[pair[0]], norm_parts[pair[1]], nearest[pair[1]], rad
        )


def compute_prop_animal_interactions(
    prop: PhysicalProp,
    times_s: np.ndarray,
    bodyparts: Mapping[str, np.ndarray],
    *,
    head_pair: tuple[str, str] | None = None,
    camera_model: CameraModel | None = None,
    slip_drop_threshold: float = 5.0,
    wheel_turn_deg: np.ndarray | None = None,
) -> InteractionResult:
    """Compute animal-to-prop distances, bearing, gaze cone, arena zones, and foot slips."""
    times = np.asarray(times_s, dtype=np.float64).reshape(-1)
    channels: dict[str, np.ndarray] = {}
    units: dict[str, str] = {}
    if not bodyparts or len(times) == 0:
        return InteractionResult(times, channels, units)
    norm_parts, is_3d_pose, arena_plane = _prepare_bodyparts(
        prop, len(times), bodyparts, camera_model
    )
    if not norm_parts:
        return InteractionResult(times, channels, units)
    _populate_distances_and_gaze(
        prop,
        times,
        norm_parts,
        is_3d_pose,
        arena_plane,
        camera_model,
        wheel_turn_deg,
        head_pair,
        channels,
        units,
    )
    proposals: list[tuple[float, float, str]] = []
    if isinstance(prop, ArenaProp) and (is_3d_pose or arena_plane):
        ref_n = next(
            (k for k in norm_parts if "centroid" in k.lower() or "body" in k.lower()),
            next(iter(norm_parts)),
        )
        mapped_uv = prop.world_to_plane(norm_parts[ref_n]) if is_3d_pose else None
        pts_uv = mapped_uv if mapped_uv is not None else norm_parts[ref_n]
        proposals.extend(_evaluate_arena_zones(prop, times, pts_uv[:, :2], channels, units))
    is_slip_prop = isinstance(prop, Ladder) or (
        isinstance(prop, ArenaProp) and prop.shape == "beam"
    )
    if is_3d_pose and is_slip_prop:
        proposals.extend(
            _detect_foot_slips(prop, times, norm_parts, slip_drop_threshold, channels, units)
        )
    return InteractionResult(times, channels, units, tuple(proposals))
