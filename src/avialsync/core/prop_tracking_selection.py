"""Headless feature catalog and selection store for 3D/2D physical-prop tracking."""

from __future__ import annotations

import dataclasses
import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from avialsync.core.calibration import CameraModel
from avialsync.core.ladder_support import lay_out_rungs, rung_places
from avialsync.core.physical_props import BallProp, BeltProp, Ladder, PhysicalProp, Point3
from avialsync.core.wheel import Wheel

__all__ = [
    "DERIVED_CHANNEL_UNITS",
    "PropConfigSnapshot",
    "PropFeatureSpec",
    "PropTrackingConfig",
    "PropTrackingSelectionStore",
    "derived_specs_for_prop",
    "generated_ladder_rungs",
    "is_derived_prop_channel",
    "ladder_feature_points",
    "prop_features_for",
    "sanitize_feature_token",
    "unique_feature_id",
]

#: Known derived kinematic channel suffixes and their default units when imported via AOLEksLoader.
DERIVED_CHANNEL_UNITS: dict[str, str] = {
    "turn_deg": "deg",
    "angular_velocity_deg_s": "deg/s",
    "rim_speed": "",
    "travel": "",
    "speed": "",
    "quat_w": "",
    "quat_qx": "",
    "quat_qy": "",
    "quat_qz": "",
    "angular_speed_deg_s": "deg/s",
}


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
    return None


def sanitize_feature_token(raw: str, fallback: str = "point") -> str:
    """Convert an arbitrary user label into a clean ``[a-z0-9_]`` identifier."""
    cleaned = re.sub(r"[^a-zA-Z0-9]+", "_", raw.strip()).strip("_").lower()
    if not cleaned:
        return fallback
    # Avoid trailing _x/_y/_z collisions before an axis suffix is appended.
    if cleaned.endswith(("_x", "_y", "_z")):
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


@dataclass(frozen=True)
class PropFeatureSpec:
    """One exportable 3D landmark belonging to a physical prop."""

    feature_id: str
    label: str
    group: str
    clicked_reference: bool = False


def prop_features_for(
    prop: PhysicalProp,
    cameras: Mapping[str, CameraModel] | None = None,
) -> tuple[PropFeatureSpec, ...]:
    """Return the ordered 3D landmark features defined by *prop*."""
    if isinstance(prop, Wheel):
        return _wheel_features(prop)
    if isinstance(prop, Ladder):
        return _ladder_features(prop, cameras or {})
    if isinstance(prop, BeltProp):
        return _belt_features(prop)
    return _ball_features(prop)


def derived_specs_for_prop(prop: PhysicalProp) -> tuple[tuple[str, str, str], ...]:
    """Return ``(channel_id, label, unit)`` derived kinematic channels for *prop*."""
    prefix = sanitize_feature_token(prop.name, "prop")
    if isinstance(prop, Wheel):
        unit = prop.spec.units
        speed_unit = f"{unit}/s" if unit else "units/s"
        return (
            (f"{prefix}_turn_deg", "Wheel turn (deg)", "deg"),
            (f"{prefix}_angular_velocity_deg_s", "Angular velocity (deg/s)", "deg/s"),
            (f"{prefix}_rim_speed", f"Linear rim speed ({speed_unit})", speed_unit),
        )
    if isinstance(prop, BeltProp) and (prop.binding is not None or prop.visual_frames):
        unit = prop.units
        speed_unit = f"{unit}/s" if unit else "units/s"
        return (
            (f"{prefix}_travel", f"Belt travel ({unit or 'units'})", unit),
            (f"{prefix}_speed", f"Belt speed ({speed_unit})", speed_unit),
        )
    if isinstance(prop, BallProp) and (prop.binding is not None or prop.visual_frames):
        return (
            (f"{prefix}_quat_w", "Orientation quaternion w", ""),
            (f"{prefix}_quat_qx", "Orientation quaternion x", ""),
            (f"{prefix}_quat_qy", "Orientation quaternion y", ""),
            (f"{prefix}_quat_qz", "Orientation quaternion z", ""),
            (f"{prefix}_angular_speed_deg_s", "Angular speed (deg/s)", "deg/s"),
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
        base = sanitize_feature_token(step.label, f"step_{step_idx}")
        while base in used_bases:
            base = f"{base}_{step_idx}"
        used_bases.add(base)
        if len(step.points) == 1:
            if (p0 := step.points[0].xyz) is not None:
                fid = unique_feature_id(base, used_feature_ids)
                items.append(
                    (
                        PropFeatureSpec(fid, step.label, "Clicked steps", clicked_reference=True),
                        p0,
                    )
                )
        elif len(step.points) == 2:
            for side_idx, side in enumerate(("left", "right")):
                if (ps := step.points[side_idx].xyz) is not None:
                    fid = unique_feature_id(f"{base}_{side}", used_feature_ids)
                    items.append(
                        (
                            PropFeatureSpec(
                                fid,
                                f"{step.label} ({side})",
                                "Clicked steps",
                                clicked_reference=True,
                            ),
                            ps,
                        )
                    )
        else:
            for pt_idx, pt in enumerate(step.points):
                if pt.xyz is not None:
                    fid = unique_feature_id(f"{base}_pt_{pt_idx}", used_feature_ids)
                    items.append(
                        (
                            PropFeatureSpec(
                                fid,
                                f"{step.label} #{pt_idx + 1}",
                                "Clicked steps",
                                clicked_reference=True,
                            ),
                            pt.xyz,
                        )
                    )
    for num, ends in generated_ladder_rungs(resolved):
        if len(ends) == 1:
            fid = unique_feature_id(f"est_step_{num}", used_feature_ids)
            items.append((PropFeatureSpec(fid, f"Step {num} (est.)", "Generated rungs"), ends[0]))
        else:
            for side_idx, side in enumerate(("left", "right")):
                fid = unique_feature_id(f"est_rung_{num}_{side}", used_feature_ids)
                items.append(
                    (
                        PropFeatureSpec(
                            fid,
                            f"Rung {num} ({side}, est.)",
                            "Generated rungs",
                        ),
                        ends[side_idx],
                    )
                )
    return tuple(items)


def _ladder_features(
    ladder: Ladder, cameras: Mapping[str, CameraModel]
) -> tuple[PropFeatureSpec, ...]:
    return tuple(spec for spec, _xyz in ladder_feature_points(ladder, cameras))


def generated_ladder_rungs(
    resolved_ladder: Ladder,
) -> tuple[tuple[int, tuple[Point3, ...]], ...]:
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


@dataclass(frozen=True)
class PropTrackingConfig:
    """User-selected features, targets, and derived-channel toggle for one prop."""

    features: tuple[str, ...] | None = None
    targets: tuple[str, ...] | None = None
    include_derived: bool = True


PropConfigSnapshot = dict[str, tuple[tuple[str, ...] | None, tuple[str, ...] | None, bool]]


class PropTrackingSelectionStore:
    """Single headless authority for per-prop tracking features and export targets."""

    def __init__(self) -> None:
        self._configs: dict[str, PropTrackingConfig] = {}
        self._observers: list[Callable[[], None]] = []

    def observe(self, callback: Callable[[], None]) -> None:
        """Register *callback* to run whenever selection state changes."""
        self._observers.append(callback)

    def _notify(self) -> None:
        for callback in list(self._observers):
            callback()

    def config_for(self, prop_name: str) -> PropTrackingConfig:
        """Return stored config for *prop_name*, or all-enabled defaults."""
        return self._configs.get(prop_name, PropTrackingConfig())

    def selected_features(self, prop_name: str, available: Sequence[str]) -> tuple[str, ...]:
        """Return ordered subset of *available* feature IDs enabled for *prop_name*."""
        cfg = self.config_for(prop_name)
        if cfg.features is None:
            return tuple(available)
        allowed = set(cfg.features)
        return tuple(fid for fid in available if fid in allowed)

    def selected_targets(self, prop_name: str, available_targets: Sequence[str]) -> tuple[str, ...]:
        """Return ordered subset of *available_targets* (``'3d'`` + camera paths) enabled."""
        cfg = self.config_for(prop_name)
        if cfg.targets is None:
            return tuple(available_targets)
        allowed = set(cfg.targets)
        return tuple(t for t in available_targets if t in allowed)

    def include_derived(self, prop_name: str) -> bool:
        """Return whether derived kinematic channels are enabled for *prop_name*."""
        return self.config_for(prop_name).include_derived

    @staticmethod
    def build_config(
        *,
        chosen_features: Iterable[str],
        all_features: Sequence[str],
        chosen_targets: Iterable[str],
        all_targets: Sequence[str],
        include_derived: bool,
    ) -> PropTrackingConfig:
        """Normalize choices so full selections stay ``None`` (default-tracking)."""
        feat_tuple = tuple(dict.fromkeys(str(f) for f in chosen_features if str(f)))
        norm_feat = None if all_features and set(feat_tuple) >= set(all_features) else feat_tuple
        targ_tuple = tuple(dict.fromkeys(str(t) for t in chosen_targets if str(t)))
        norm_targ = None if all_targets and set(targ_tuple) >= set(all_targets) else targ_tuple
        return PropTrackingConfig(
            features=norm_feat,
            targets=norm_targ,
            include_derived=bool(include_derived),
        )

    def snapshot(self) -> PropConfigSnapshot:
        """Return a compact, immutable snapshot for command-bus undo/redo."""
        return {
            name: (cfg.features, cfg.targets, cfg.include_derived)
            for name, cfg in sorted(self._configs.items())
        }

    def forget_prop(self, prop_name: str) -> None:
        """Remove stored selection overrides for a deleted prop."""
        if prop_name in self._configs:
            del self._configs[prop_name]
            self._notify()

    def forget_camera(self, camera_path: str) -> None:
        """Remove a closed camera path from any stored target overrides."""
        if not camera_path or not self._configs:
            return
        updated: dict[str, PropTrackingConfig] = {}
        for name, cfg in self._configs.items():
            if cfg.targets is None or camera_path not in cfg.targets:
                updated[name] = cfg
                continue
            kept = tuple(t for t in cfg.targets if t != camera_path)
            updated[name] = PropTrackingConfig(
                features=cfg.features,
                targets=kept,
                include_derived=cfg.include_derived,
            )
        if updated != self._configs:
            self._configs = updated
            self._notify()

    def apply_snapshot(self, snapshot: Mapping[str, tuple[Any, Any, bool]]) -> bool:
        """Adopt *snapshot* and notify observers when anything changed."""
        parsed: dict[str, PropTrackingConfig] = {}
        for name, (raw_feat, raw_targ, derived) in snapshot.items():
            if not name:
                continue
            cfg = PropTrackingConfig(
                features=None if raw_feat is None else tuple(str(x) for x in raw_feat),
                targets=None if raw_targ is None else tuple(str(x) for x in raw_targ),
                include_derived=bool(derived),
            )
            if cfg != PropTrackingConfig():
                parsed[str(name)] = cfg
        if parsed == self._configs:
            return False
        self._configs = parsed
        self._notify()
        return True

    def clear(self) -> None:
        """Reset all per-prop selections to defaults."""
        if not self._configs:
            return
        self._configs.clear()
        self._notify()

    def relink(self, relink_map: Mapping[str, str]) -> None:
        """Update stored camera target paths after session relinking."""
        if not relink_map or not self._configs:
            return
        updated: dict[str, PropTrackingConfig] = {}
        for name, cfg in self._configs.items():
            if cfg.targets is None:
                updated[name] = cfg
                continue
            remapped = tuple(
                dict.fromkeys(t if t == "3d" else relink_map.get(t, t) for t in cfg.targets)
            )
            updated[name] = PropTrackingConfig(
                features=cfg.features,
                targets=remapped,
                include_derived=cfg.include_derived,
            )
        if updated != self._configs:
            self._configs = updated
            self._notify()

    def to_dict(self) -> dict[str, dict[str, Any]]:
        """Serialize non-default prop selections for ``SessionState``."""
        out: dict[str, dict[str, Any]] = {}
        for name, cfg in sorted(self._configs.items()):
            entry: dict[str, Any] = {"include_derived": cfg.include_derived}
            if cfg.features is not None:
                entry["features"] = list(cfg.features)
            if cfg.targets is not None:
                entry["targets"] = list(cfg.targets)
            out[name] = entry
        return out

    def load(self, payload: Mapping[str, Any] | None) -> None:
        """Restore per-prop selections from a parsed session dictionary."""
        parsed: dict[str, PropTrackingConfig] = {}
        if isinstance(payload, Mapping):
            for name, raw in payload.items():
                if not name or not isinstance(raw, Mapping):
                    continue
                raw_f = raw.get("features")
                raw_t = raw.get("targets")
                cfg = PropTrackingConfig(
                    features=(
                        tuple(str(x) for x in raw_f) if isinstance(raw_f, (list, tuple)) else None
                    ),
                    targets=(
                        tuple(str(x) for x in raw_t) if isinstance(raw_t, (list, tuple)) else None
                    ),
                    include_derived=bool(raw.get("include_derived", True)),
                )
                if cfg != PropTrackingConfig():
                    parsed[str(name)] = cfg
        if parsed != self._configs:
            self._configs = parsed
            self._notify()
