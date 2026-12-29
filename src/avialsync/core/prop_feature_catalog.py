"""Headless feature catalog, derived-channel naming, and 2D/3D prop helpers."""

from __future__ import annotations

import dataclasses
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from avialsync.core.arena_props import ArenaProp
from avialsync.core.calibration import CameraModel
from avialsync.core.ladder_support import lay_out_rungs, rung_places
from avialsync.core.physical_props import (
    BallProp,
    BeltProp,
    Ladder,
    LadderPoint,
    PhysicalProp,
    Point3,
)
from avialsync.core.wheel import Wheel

__all__ = [
    "DERIVED_CHANNEL_UNITS", "PropFeatureSpec", "derived_specs_for_prop",
    "disambiguated_derived_prefix", "generated_ladder_rungs", "is_derived_prop_channel",
    "ladder_2d_feature_pixels", "ladder_feature_points", "prop_features_for",
    "prop_has_3d_geometry", "resolve_derived_channel_unit", "sanitize_feature_token",
    "unique_feature_id",
]  # fmt: skip

#: Known derived kinematic channel suffixes and their default units when imported via AOLEksLoader.
DERIVED_CHANNEL_UNITS: dict[str, str] = {
    "turn_deg": "deg", "angular_velocity_deg_s": "deg/s", "rim_speed": "", "travel": "",
    "speed": "", "quat_w": "", "quat_qx": "", "quat_qy": "", "quat_qz": "",
    "angular_speed_deg_s": "deg/s", "omega_deg_s": "deg/s", "rpm": "rpm", "surface_speed": "",
    "angle_deg": "deg", "bob_speed": "", "quality": "", "snr": "", "lap": "",
    "body_length": "", "body_width": "", "body_area": "", "body_form_area": "",
    "spine_length": "", "nose_to_tail_distance": "", "elongation_ratio": "",
    "spine_bend_deg": "deg", "heading_arena_deg": "deg", "cumulative_distance": "",
    "animal_speed": "", "animal_accel": "", "active_zone_id": "",
}  # fmt: skip


def is_derived_prop_channel(
    column_name: str,
    companion_units: Mapping[str, str] | None = None,
) -> str | None:
    """Return the unit string if *column_name* is a recognized derived prop channel, else None."""
    stripped = column_name.strip()
    if companion_units is not None and stripped in companion_units:
        return str(companion_units[stripped])
    lowered = stripped.lower()
    for suffix, unit in DERIVED_CHANNEL_UNITS.items():
        if lowered == suffix or lowered.endswith(f"_{suffix}"):
            return unit
    if lowered.startswith(("in_zone_", "entries_zone_", "attending_")) or lowered.endswith("_slip"):
        return ""
    if lowered.startswith("dwell_zone_") and lowered.endswith("_s"):
        return "s"
    if lowered.endswith(("_bearing_deg", "_gaze_angle_deg")):
        return "deg"
    if (
        lowered.startswith(("dist_to_", "stance_width_", "com_", "vel_", "speed"))
        or "_dist_to_" in lowered
    ):
        return ""
    return None


def resolve_derived_channel_unit(
    col: str, declared: str, xyz_unit: str, overrides: Mapping[str, str]
) -> str:
    """Resolve physical unit string for a derived kinematic or morphometry column."""
    from avialsync.core.prop_optical_helpers import resolve_derived_channel_unit as _res

    return _res(col, declared, xyz_unit, overrides)


def sanitize_feature_token(
    raw: str,
    fallback: str = "point",
    *,
    guard_axis_suffix: bool = True,
) -> str:
    """Convert an arbitrary user label into a clean ``[a-z0-9_]`` identifier."""
    cleaned = re.sub(r"[^a-zA-Z0-9]+", "_", raw.strip()).strip("_").lower()
    if not cleaned:
        return fallback
    # Avoid trailing _x/_y/_z collisions only when an axis suffix will be appended.
    if guard_axis_suffix and cleaned.endswith(("_x", "_y", "_z")):
        cleaned = f"{cleaned}_pt"
    return cleaned


def unique_feature_id(candidate: str, used_ids: set[str]) -> str:
    """Return *candidate* (or ``candidate_2``, ``candidate_3``, ...) and record it in *used_ids*."""
    chosen = candidate
    suffix = 2
    while chosen in used_ids:
        chosen = f"{candidate}_{suffix}"
        suffix += 1
    used_ids.add(chosen)
    return chosen


def disambiguated_derived_prefix(
    prop_name: str,
    all_prop_names: Iterable[str] = (),
) -> str:
    """Return a clean, collision-free derived-channel prefix for *prop_name*."""
    base = sanitize_feature_token(prop_name, "prop", guard_axis_suffix=False)
    ordered = (
        sorted({str(name) for name in all_prop_names if str(name)})
        if isinstance(all_prop_names, (set, frozenset))
        else list(dict.fromkeys(str(name) for name in all_prop_names if str(name)))
    )
    used: set[str] = set()
    for name in ordered:
        cand = sanitize_feature_token(name, "prop", guard_axis_suffix=False)
        assigned = unique_feature_id(cand, used)
        if name == prop_name:
            return assigned
    return base


@dataclass(frozen=True)
class PropFeatureSpec:
    """One exportable 3D or 2D landmark belonging to a physical prop."""

    feature_id: str
    label: str
    group: str
    clicked_reference: bool = False


def prop_has_3d_geometry(
    prop: PhysicalProp,
    cameras: Mapping[str, CameraModel] | None = None,
) -> bool:
    """Return whether *prop* defines exportable 3D world coordinates."""
    if isinstance(prop, (Wheel, BallProp)):
        return True
    if isinstance(prop, BeltProp):
        return prop.side_view is None
    if isinstance(prop, ArenaProp):
        return prop.has_3d()
    return len(ladder_feature_points(prop, cameras or {})) > 0


def prop_features_for(
    prop: PhysicalProp,
    cameras: Mapping[str, CameraModel] | None = None,
) -> tuple[PropFeatureSpec, ...]:
    """Return the ordered landmark features defined by *prop*."""
    if isinstance(prop, Wheel):
        return _wheel_features(prop)
    if isinstance(prop, Ladder):
        return _ladder_features(prop, cameras or {})
    if isinstance(prop, BeltProp):
        return _belt_features(prop)
    if isinstance(prop, ArenaProp):
        return _arena_features(prop)
    return _ball_features(prop)


def derived_specs_for_prop(
    prop: PhysicalProp,
    *,
    prefix: str | None = None,
) -> tuple[tuple[str, str, str], ...]:
    """Return ``(channel_id, label, unit)`` derived kinematic channels for *prop*."""
    resolved = (
        sanitize_feature_token(prop.name, "prop", guard_axis_suffix=False)
        if prefix is None
        else prefix
    )
    if isinstance(prop, Wheel):
        unit = prop.spec.units
        speed_unit = f"{unit}/s" if unit else "units/s"
        return (
            (f"{resolved}_turn_deg", "Wheel turn (deg)", "deg"),
            (f"{resolved}_angular_velocity_deg_s", "Angular velocity (deg/s)", "deg/s"),
            (f"{resolved}_rim_speed", f"Linear rim speed ({speed_unit})", speed_unit),
        )
    if isinstance(prop, BeltProp) and (prop.binding is not None or prop.visual_frames):
        unit = prop.units
        speed_unit = f"{unit}/s" if unit else "units/s"
        return (
            (f"{resolved}_travel", f"Belt travel ({unit or 'units'})", unit),
            (f"{resolved}_speed", f"Belt speed ({speed_unit})", speed_unit),
        )
    if isinstance(prop, BallProp) and (prop.binding is not None or prop.visual_frames):
        return (
            (f"{resolved}_quat_w", "Orientation quaternion w", ""),
            (f"{resolved}_quat_qx", "Orientation quaternion x", ""),
            (f"{resolved}_quat_qy", "Orientation quaternion y", ""),
            (f"{resolved}_quat_qz", "Orientation quaternion z", ""),
            (f"{resolved}_angular_speed_deg_s", "Angular speed (deg/s)", "deg/s"),
        )
    if isinstance(prop, ArenaProp) and prop.shape == "rotarod":
        unit = prop.units
        speed_unit = f"{unit}/s" if unit else "units/s"
        return (
            (f"{resolved}_rpm", "Rotarod speed (rpm)", "rpm"),
            (f"{resolved}_surface_speed", f"Rotarod surface speed ({speed_unit})", speed_unit),
        )
    if isinstance(prop, ArenaProp) and prop.shape == "pendulum":
        unit = prop.units
        speed_unit = f"{unit}/s" if unit else "units/s"
        return (
            (f"{resolved}_angle_deg", "Pendulum angle (deg)", "deg"),
            (f"{resolved}_angular_velocity_deg_s", "Pendulum angular velocity (deg/s)", "deg/s"),
            (f"{resolved}_bob_speed", f"Pendulum bob speed ({speed_unit})", speed_unit),
        )
    return ()


def _wheel_features(wheel: Wheel) -> tuple[PropFeatureSpec, ...]:
    bar_count = wheel.geometry.bar_count
    clicked_bars = {idx % bar_count for idx in wheel.fit.indices}
    specs: list[PropFeatureSpec] = [
        PropFeatureSpec("centre", "Wheel centre", "Axle & centre", clicked_reference=True),
        PropFeatureSpec("axle_left", "Axle (left plate)", "Axle & centre", clicked_reference=True),
        PropFeatureSpec(
            "axle_right", "Axle (right plate)", "Axle & centre", clicked_reference=True
        ),
    ]
    for bar_idx in range(wheel.geometry.bar_count):
        is_clicked = bar_idx in clicked_bars
        tag = " (clicked)" if is_clicked else ""
        specs.append(
            PropFeatureSpec(
                f"bar_{bar_idx}_left",
                f"Bar {bar_idx} left{tag}",
                "Bars",
                clicked_reference=is_clicked,
            )
        )
        specs.append(
            PropFeatureSpec(
                f"bar_{bar_idx}_right",
                f"Bar {bar_idx} right{tag}",
                "Bars",
                clicked_reference=is_clicked,
            )
        )
    return tuple(specs)


def _step_base_token(label: str, step_idx: int, used_bases: set[str]) -> str:
    base = sanitize_feature_token(label, f"step_{step_idx}")
    while base in used_bases:
        base = f"{base}_{step_idx}"
    used_bases.add(base)
    return base


def _append_step_features(
    items: list[tuple[PropFeatureSpec, Any]],
    label: str,
    base: str,
    coords: list[Any],
    used_feature_ids: set[str],
) -> None:
    if len(coords) == 1:
        if coords[0] is not None:
            fid = unique_feature_id(base, used_feature_ids)
            items.append(
                (PropFeatureSpec(fid, label, "Clicked steps", clicked_reference=True), coords[0])
            )
        return
    if len(coords) == 2:
        for side_idx, side in enumerate(("left", "right")):
            if coords[side_idx] is not None:
                fid = unique_feature_id(f"{base}_{side}", used_feature_ids)
                spec = PropFeatureSpec(
                    fid, f"{label} ({side})", "Clicked steps", clicked_reference=True
                )
                items.append((spec, coords[side_idx]))
        return
    for pt_idx, coord in enumerate(coords):
        if coord is not None:
            fid = unique_feature_id(f"{base}_pt_{pt_idx}", used_feature_ids)
            spec = PropFeatureSpec(
                fid, f"{label} #{pt_idx + 1}", "Clicked steps", clicked_reference=True
            )
            items.append((spec, coord))


def ladder_feature_points(
    ladder: Ladder, cameras: Mapping[str, CameraModel]
) -> tuple[tuple[PropFeatureSpec, Point3], ...]:
    """Return ``(PropFeatureSpec, xyz)`` pairs with unique feature IDs across steps and rungs."""
    resolved = (
        dataclasses.replace(ladder, steps=tuple(s.resolved(cameras) for s in ladder.steps))
        if cameras
        else ladder
    )
    items: list[tuple[PropFeatureSpec, Point3]] = []
    used_bases: set[str] = set()
    used_feature_ids: set[str] = set()
    for step_idx, step in enumerate(resolved.steps):
        base = _step_base_token(step.label, step_idx, used_bases)
        _append_step_features(
            items, step.label, base, [pt.xyz for pt in step.points], used_feature_ids
        )
    for num, ends in generated_ladder_rungs(resolved):
        if len(ends) == 1:
            fid = unique_feature_id(f"est_step_{num}", used_feature_ids)
            items.append((PropFeatureSpec(fid, f"Step {num} (est.)", "Generated rungs"), ends[0]))
        else:
            for side_idx, side in enumerate(("left", "right")):
                fid = unique_feature_id(f"est_rung_{num}_{side}", used_feature_ids)
                spec = PropFeatureSpec(fid, f"Rung {num} ({side}, est.)", "Generated rungs")
                items.append((spec, ends[side_idx]))
    return tuple(items)


def _click_pixel(point: LadderPoint, camera: str) -> tuple[float, float] | None:
    click = next((item for item in point.clicks if item.camera == camera), None)
    return None if click is None else (float(click.x), float(click.y))


def ladder_2d_feature_pixels(
    ladder: Ladder,
    camera: str,
    camera_model: CameraModel | None = None,
) -> tuple[tuple[PropFeatureSpec, tuple[float, float]], ...]:
    """Return 2D clicked-step and generated-rung ``(PropFeatureSpec, (x, y))`` pairs on *camera*."""
    items: list[tuple[PropFeatureSpec, tuple[float, float]]] = []
    used_bases: set[str] = set()
    used_feature_ids: set[str] = set()
    for step_idx, step in enumerate(ladder.steps):
        base = _step_base_token(step.label, step_idx, used_bases)
        coords = [_click_pixel(pt, camera) for pt in step.points]
        _append_step_features(items, step.label, base, coords, used_feature_ids)
    layout = lay_out_rungs(ladder, camera=camera, camera_model=camera_model)
    for num, ends in layout.generated:
        if len(ends) == 1:
            assert ends[0] is not None
            fid = unique_feature_id(f"est_step_{num}", used_feature_ids)
            px = (float(ends[0][0]), float(ends[0][1]))
            items.append((PropFeatureSpec(fid, f"Step {num} (est.)", "Generated rungs"), px))
        else:
            for side, end_pt in zip(("left", "right"), ends, strict=False):
                if end_pt is not None:
                    fid = unique_feature_id(f"est_rung_{num}_{side}", used_feature_ids)
                    px = (float(end_pt[0]), float(end_pt[1]))
                    spec = PropFeatureSpec(fid, f"Rung {num} ({side}, est.)", "Generated rungs")
                    items.append((spec, px))
    return tuple(items)


def _ladder_features(
    ladder: Ladder, cameras: Mapping[str, CameraModel]
) -> tuple[PropFeatureSpec, ...]:
    solved_3d = ladder_feature_points(ladder, cameras)
    if solved_3d:
        return tuple(spec for spec, _xyz in solved_3d)
    cam_names = list(
        dict.fromkeys(
            click.camera for step in ladder.steps for pt in step.points for click in pt.clicks
        )
    )
    by_id: dict[str, PropFeatureSpec] = {}
    for cam_name in cam_names:
        for spec, _px in ladder_2d_feature_pixels(ladder, cam_name, cameras.get(cam_name)):
            by_id.setdefault(spec.feature_id, spec)
    return tuple(by_id.values())


def generated_ladder_rungs(
    resolved_ladder: Ladder,
) -> tuple[tuple[int, tuple[Point3, ...]], ...]:
    """Return 3D extrapolated rungs for *resolved_ladder* when its anchor steps are solved."""
    pattern = resolved_ladder.pattern
    if pattern is None:
        return ()
    ids = [step.step_id for step in resolved_ladder.steps]
    if pattern.first not in ids or pattern.second not in ids:
        return ()
    pat_tuple = (ids.index(pattern.first), ids.index(pattern.second), pattern.count)
    solved = [[pt.xyz for pt in step.points] for step in resolved_ladder.steps]
    layout = lay_out_rungs(
        solved,
        pat_tuple,
        rung_places(solved, pat_tuple, between_endpoints=pattern.between_endpoints),
        between_endpoints=pattern.between_endpoints,
    )
    out: list[tuple[int, tuple[Point3, ...]]] = []
    for num, pts in layout.generated:
        typed: list[Point3] = []
        for p in pts:
            assert p is not None
            typed.append((float(p[0]), float(p[1]), float(p[2])))
        out.append((num, tuple(typed)))
    return tuple(out)


def _belt_features(belt: BeltProp) -> tuple[PropFeatureSpec, ...]:
    specs: list[PropFeatureSpec] = []
    if belt.binding is not None or belt.visual_frames:
        specs.append(
            PropFeatureSpec(
                "surface_mark", "Moving belt mark", "Moving material", clicked_reference=True
            )
        )
    if belt.rollers is not None:
        specs.append(
            PropFeatureSpec(
                "roller_first", "First roller hub", "Support geometry", clicked_reference=True
            )
        )
        specs.append(
            PropFeatureSpec(
                "roller_second", "Second roller hub", "Support geometry", clicked_reference=True
            )
        )
    else:
        for idx in range(len(belt.track.vertices)):
            specs.append(
                PropFeatureSpec(
                    f"vertex_{idx}",
                    f"Path vertex {idx}",
                    "Support geometry",
                    clicked_reference=True,
                )
            )
    return tuple(specs)


def _ball_features(ball: BallProp) -> tuple[PropFeatureSpec, ...]:
    specs: list[PropFeatureSpec] = [
        PropFeatureSpec("centre", "Sphere centre", "Support geometry", clicked_reference=True)
    ]
    if ball.binding is not None:
        for idx in range(len(ball.surface_marks)):
            specs.append(
                PropFeatureSpec(
                    f"mark_{idx}",
                    f"Surface mark {idx}",
                    "Moving material",
                    clicked_reference=True,
                )
            )
    elif ball.visual_frames:
        for idx in range(3):
            specs.append(
                PropFeatureSpec(
                    f"landmark_{idx}",
                    f"Visual landmark {idx + 1}",
                    "Moving material",
                    clicked_reference=True,
                )
            )
    return tuple(specs)


def _arena_features(arena: ArenaProp) -> tuple[PropFeatureSpec, ...]:
    specs: list[PropFeatureSpec] = []
    anchor_count = len(arena.points_3d) if arena.has_3d() else len(arena.grouped_anchor_clicks())
    for idx in range(anchor_count):
        specs.append(
            PropFeatureSpec(
                f"anchor_{idx + 1}",
                f"Anchor {idx + 1}",
                "Apparatus anchors",
                clicked_reference=True,
            )
        )
    for zone in arena.zones():
        specs.append(PropFeatureSpec(f"zone_{zone.zone_id}", zone.label, "Arena zones"))
    if arena.shape == "rotarod":
        specs.append(PropFeatureSpec("rod_mark", "Rotarod phase mark", "Moving material"))
    elif arena.shape == "pendulum":
        specs.append(PropFeatureSpec("bob", "Pendulum bob", "Moving material"))
    return tuple(specs)
