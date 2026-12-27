"""Headless feature catalog and selection store for 3D/2D physical-prop tracking."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from avialsync.core.prop_feature_catalog import (
    DERIVED_CHANNEL_UNITS,
    PropFeatureSpec,
    _arena_features,
    _ball_features,
    _belt_features,
    _ladder_features,
    _wheel_features,
    derived_specs_for_prop,
    disambiguated_derived_prefix,
    generated_ladder_rungs,
    is_derived_prop_channel,
    ladder_2d_feature_pixels,
    ladder_feature_points,
    prop_features_for,
    prop_has_3d_geometry,
    sanitize_feature_token,
    unique_feature_id,
)

__all__ = [
    "DERIVED_CHANNEL_UNITS",
    "PropConfigSnapshot",
    "PropFeatureSpec",
    "PropTrackingConfig",
    "PropTrackingSelectionStore",
    "_arena_features",
    "_ball_features",
    "_belt_features",
    "_ladder_features",
    "_wheel_features",
    "derived_specs_for_prop",
    "disambiguated_derived_prefix",
    "generated_ladder_rungs",
    "is_derived_prop_channel",
    "ladder_2d_feature_pixels",
    "ladder_feature_points",
    "prop_features_for",
    "prop_has_3d_geometry",
    "sanitize_feature_token",
    "unique_feature_id",
]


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
