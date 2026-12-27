"""Every graphic drawn over video, and the switch that turns it off.

Nothing is composited on a video frame that the user cannot
turn off.  Before this module the situation had drifted in both directions at
once.  ``PaintCanvas`` carried ``set_point_labels_visible`` and
``set_legend_visible`` that no production code ever called — the toggles
existed, the control surface did not — while the camera name and the timecode
readout were drawn with no toggle at all.  Adding the next overlay without a
registry adds the next unreachable method.

So there is one declaration of what exists.  :data:`OVERLAY_LAYERS` is the
inventory; the **View → Overlays** menu is generated from it, per-camera
overrides use the same labels in the pane context menu, and the panes and the
grid exporter draw only what it lists.

A plugin contributing an overlay registers a layer here and gets its checkbox
automatically — the registry is the extension point, not a fixed list.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Sequence
from typing import Any

__all__ = [
    "OverlayLayer",
    "OVERLAY_LAYERS",
    "OverlayState",
    "all_layers",
    "clear_plugin_layers",
    "default_visible_for",
    "layer_for",
    "register_plugin_layers",
]


@dataclasses.dataclass(frozen=True)
class OverlayLayer:
    """One switchable graphic drawn over a video frame."""

    overlay_id: str
    label: str
    group: str
    default_visible: bool = True
    #: A layer the user may not hide, because hiding it would make the pane
    #: misleading rather than merely plainer. It is still registered and still
    #: appears in the menu -- greyed, with the reason in its tooltip -- so the
    #: inventory stays complete and the exception is visible rather than
    #: folklore.
    locked: bool = False
    #: Whether a single camera can override the global setting.
    per_camera: bool = True
    #: Shown as the menu entry's tooltip.
    description: str = ""


#: The complete inventory. Anything painted over a frame belongs here.
OVERLAY_LAYERS: tuple[OverlayLayer, ...] = (
    OverlayLayer(
        overlay_id="tracking.points",
        label="Tracking points",
        group="Tracking",
        default_visible=True,
        description="Predicted body-part positions drawn over the footage.",
    ),
    OverlayLayer(
        overlay_id="tracking.point_labels",
        label="Body-part names",
        group="Tracking",
        # Off by default: with nine tracked points the names cover the animal,
        # which is the state the reference session ships in.
        default_visible=False,
        description="The name of each tracked point, drawn beside its marker.",
    ),
    OverlayLayer(
        overlay_id="tracking.skeleton_2d",
        label="2D skeleton",
        group="Tracking",
        default_visible=False,
        description="Limb lines connecting tracked body parts on each camera view.",
    ),
    OverlayLayer(
        overlay_id="tracking.trails",
        label="Motion trails",
        group="Tracking",
        default_visible=False,
        description="Fading trajectory tails showing recent tracked positions.",
    ),
    OverlayLayer(
        overlay_id="tracking.confidence",
        label="Confidence cues",
        group="Tracking",
        default_visible=True,
        description=(
            "Draw low-likelihood pose predictions as translucent dashed rings below "
            "the confidence threshold in Preferences."
        ),
    ),
    OverlayLayer(
        overlay_id="tracking.epipolar",
        label="Epipolar guide lines",
        group="Tracking",
        default_visible=True,
        description=(
            "Projected camera-ray lines across calibrated views while placing or "
            "adjusting a landmark."
        ),
    ),
    OverlayLayer(
        overlay_id="tracking.legend",
        label="Track legend",
        group="Tracking",
        default_visible=True,
        description="Key naming each prediction source, when more than one is drawn.",
    ),
    OverlayLayer(
        overlay_id="tracking.corrections",
        label="Hand-corrected marks",
        group="Tracking",
        default_visible=True,
        description=(
            "A ring around every point you moved with Fix Tracker, so a "
            "correction is never mistaken for the model's own output."
        ),
    ),
    OverlayLayer(
        overlay_id="tracking.custom_markers",
        label="Hand-placed 3D markers",
        group="Tracking",
        default_visible=True,
        description=(
            "Markers you placed with Add 3D Marker, drawn as hollow rings so "
            "they are never mistaken for the model's own points."
        ),
    ),
    OverlayLayer(
        overlay_id="tracking.wheel",
        label="Wheel model",
        group="Tracking",
        default_visible=True,
        description=(
            "Bars generated from a wheel you placed in Props, turned by its "
            "encoder: drawn as thin lines, never as points, because they are a "
            "model rather than anything the tracker saw."
        ),
    ),
    OverlayLayer(
        overlay_id="tracking.wheel_hidden",
        label="Wheel bars out of sight",
        group="Tracking",
        # Off by default: behind the side plate they clutter the animal, and
        # whether a bar is hidden is itself the model's estimate.
        default_visible=False,
        description=(
            "The wheel's bars a camera cannot see -- behind the side plate or "
            "under nearer bars -- drawn faint."
        ),
    ),
    OverlayLayer(
        overlay_id="tracking.props",
        label="Physical props",
        group="Tracking",
        default_visible=True,
        description=(
            "User-clicked ladders, treadmill belts, balls, and arenas: solid squares "
            "mark actual camera clicks; dashed marks and lines show projected or "
            "estimated geometry."
        ),
    ),
    OverlayLayer(
        overlay_id="tracking.rois",
        label="Arena ROIs and masks",
        group="Tracking",
        default_visible=True,
        per_camera=True,
        description=(
            "User-defined arena boundaries, multi-well grids, operant regions, and exclusion masks."
        ),
    ),
    OverlayLayer(
        overlay_id="tracking.reprojection",
        label="3D reprojection",
        group="Tracking",
        # Off by default: it needs a calibration, and switching it on is what
        # asks for one.
        default_visible=False,
        description=(
            "The 3D points projected back into each camera through the "
            "calibration, drawn as crosses beside the 2D tracking."
        ),
    ),
    OverlayLayer(
        overlay_id="tracking.reprojection_skeleton",
        label="3D reprojection skeleton",
        group="Tracking",
        default_visible=False,
        description="Limb lines connecting 3D points projected back onto each camera view.",
    ),
    OverlayLayer(
        overlay_id="tracking.edit_handles",
        label="Fix Tracker handles",
        group="Tracking",
        default_visible=True,
        locked=True,
        per_camera=False,
        description=(
            "Shown only while Fix Tracker is on, and not switchable then: "
            "hiding the handles would leave the mode nothing to grab."
        ),
    ),
    OverlayLayer(
        overlay_id="tracking.3d_point_labels",
        label="3D body-part names",
        group="3D view",
        default_visible=True,
        per_camera=False,
        description="Body-part names beside tracked points in the 3D view and its snapshots.",
    ),
    OverlayLayer(
        overlay_id="camera.name",
        label="Camera name",
        group="Camera chrome",
        default_visible=True,
        description="The file name, drawn in the corner of the pane.",
    ),
    OverlayLayer(
        overlay_id="camera.osd",
        label="Timecode and format readout",
        group="Camera chrome",
        default_visible=True,
        description=(
            "Time, frame number, resolution and bit depth; at full detail also the rate, "
            "codec, pixel format and size."
        ),
    ),
    OverlayLayer(
        overlay_id="camera.stimulus_blinker",
        label="Stimulus blinker",
        group="Camera chrome",
        default_visible=True,
        description=(
            "Channel-coloured circle below the camera name that lights up while a "
            "selected stimulus or TTL trace is high, on screen and in exports."
        ),
    ),
    OverlayLayer(
        overlay_id="camera.loupe",
        label="Precision magnifier loupe",
        group="Camera chrome",
        default_visible=True,
        description=(
            "Magnified corner inset around the cursor while dragging a point in Fix "
            "Tracker or placing a 3D marker."
        ),
    ),
    OverlayLayer(
        overlay_id="camera.no_footage",
        label="“No Footage” placeholder",
        group="Camera chrome",
        default_visible=True,
        locked=True,
        per_camera=False,
        description=(
            "Always shown. Hiding it would let a blank pane be mistaken for black footage."
        ),
    ),
    OverlayLayer(
        overlay_id="export.frame_number",
        label="Export frame number",
        group="Export",
        default_visible=True,
        locked=True,
        per_camera=False,
        description="Always identifies each camera's source frame in composed figure snapshots.",
    ),
)

_BUILTIN_BY_ID: dict[str, OverlayLayer] = {layer.overlay_id: layer for layer in OVERLAY_LAYERS}
_PLUGIN_LAYERS: dict[str, OverlayLayer] = {}
_BY_ID: dict[str, OverlayLayer] = dict(_BUILTIN_BY_ID)


def all_layers() -> tuple[OverlayLayer, ...]:
    """Built-in overlay layers followed by any dynamically registered plugin layers."""
    return OVERLAY_LAYERS + tuple(_PLUGIN_LAYERS.values())


def register_plugin_layers(specs: Sequence[Any]) -> tuple[OverlayLayer, ...]:
    """Register dynamic plugin overlay specifications so View -> Overlays lists them."""
    registered: list[OverlayLayer] = []
    for spec in specs:
        layer = (
            spec
            if isinstance(spec, OverlayLayer)
            else OverlayLayer(
                overlay_id=str(spec.overlay_id),
                label=str(spec.label),
                group=str(getattr(spec, "group", "Plugins") or "Plugins"),
                default_visible=bool(getattr(spec, "default_visible", True)),
                locked=False,
                per_camera=bool(getattr(spec, "per_camera", True)),
                description=str(getattr(spec, "description", "") or spec.label),
            )
        )
        if layer.overlay_id in _BUILTIN_BY_ID:
            continue
        _PLUGIN_LAYERS[layer.overlay_id] = layer
        _BY_ID[layer.overlay_id] = layer
        registered.append(layer)
    return tuple(registered)


def clear_plugin_layers() -> None:
    """Remove dynamically registered plugin layers (used when reloading or in tests)."""
    _PLUGIN_LAYERS.clear()
    _BY_ID.clear()
    _BY_ID.update(_BUILTIN_BY_ID)


def default_visible_for(overlay_id: str) -> bool:
    """Whether *overlay_id* shows before anyone has said otherwise.

    The one place that answers this. A widget that hardcodes its own starting
    value is a second authority on a layer's default, and the two drift: the
    tracking canvas came up drawing body-part names that this registry declares
    off, so the menu's unchecked box and the pixels disagreed until something
    happened to push the resolved state.
    """
    layer = _BY_ID.get(overlay_id)
    return layer.default_visible if layer is not None else True


def layer_for(overlay_id: str) -> OverlayLayer | None:
    """Return the registered layer with *overlay_id*, if any."""
    return _BY_ID.get(overlay_id)


class OverlayState:
    """Which layers are shown, globally and per camera.

    Global settings are the default for every pane; a per-camera entry
    overrides one.  Kept out of ``core/`` because it is presentation, but kept
    out of the panes too: a four-camera rig must be able to set a layer once.
    """

    def __init__(self) -> None:
        self._global: dict[str, bool] = {
            layer.overlay_id: layer.default_visible for layer in all_layers()
        }
        self._per_camera: dict[str, dict[str, bool]] = {}
        self._deferred_global: dict[str, bool] = {}
        self._deferred_per_camera: dict[str, dict[str, bool]] = {}

    def sync_registered_layers(self) -> None:
        """Seed newly registered plugin layers and apply any deferred session choices."""
        for layer in all_layers():
            oid = layer.overlay_id
            if oid not in self._global:
                self._global[oid] = self._deferred_global.pop(oid, layer.default_visible)
            elif oid in self._deferred_global and not layer.locked:
                self._global[oid] = self._deferred_global.pop(oid)
        for cam, overrides in list(self._deferred_per_camera.items()):
            for oid in list(overrides):
                found_layer = _BY_ID.get(oid)
                if found_layer is not None and not found_layer.locked and found_layer.per_camera:
                    self._per_camera.setdefault(cam, {})[oid] = overrides.pop(oid)
            if not overrides:
                self._deferred_per_camera.pop(cam, None)

    # ── reading ──────────────────────────────────────────────────────

    def is_visible(self, overlay_id: str, camera: str | None = None) -> bool:
        """Whether *overlay_id* shows, for *camera* or globally."""
        layer = _BY_ID.get(overlay_id)
        if layer is not None and layer.locked:
            return True
        if camera is not None:
            override = self._per_camera.get(camera, {}).get(overlay_id)
            if override is not None:
                return override
        default = layer.default_visible if layer is not None else True
        return self._global.get(overlay_id, default)

    def visibility_for(self, camera: str) -> dict[str, bool]:
        """The resolved visibility of every layer for one camera."""
        return {
            layer.overlay_id: self.is_visible(layer.overlay_id, camera) for layer in all_layers()
        }

    def has_override(self, overlay_id: str, camera: str) -> bool:
        """Whether *camera* differs from the global setting for this layer."""
        return overlay_id in self._per_camera.get(camera, {})

    def camera_overrides(self, camera: str) -> dict[str, bool]:
        """Return a copy of explicit per-camera overrides for *camera*."""
        return dict(self._per_camera.get(camera, {}))

    # ── writing ──────────────────────────────────────────────────────

    def set_visible(self, overlay_id: str, visible: bool, camera: str | None = None) -> bool:
        """Set a layer's visibility. Returns whether anything changed.

        A locked layer never changes, and says so by returning False rather
        than raising: the menu entry is disabled, so reaching here at all means
        a caller bypassed the UI, and refusing quietly is better than crashing
        the pane it was drawn on.
        """
        layer = _BY_ID.get(overlay_id)
        if layer is None or layer.locked:
            return False
        if camera is not None and not layer.per_camera:
            return False

        if camera is None:
            if self._global.get(overlay_id) == visible:
                return False
            self._global[overlay_id] = visible
            return True

        overrides = self._per_camera.setdefault(camera, {})
        if overrides.get(overlay_id) == visible:
            return False
        overrides[overlay_id] = visible
        return True

    def clear_override(self, overlay_id: str, camera: str) -> None:
        """Drop a per-camera override so the camera follows the global setting."""
        self._per_camera.get(camera, {}).pop(overlay_id, None)

    def forget_camera(self, camera: str) -> None:
        """Drop every override for a camera that is no longer loaded."""
        self._per_camera.pop(camera, None)

    # ── persistence (schema v7) ──────────────────────────────────────

    def to_dict(self) -> dict[str, object]:
        """Serialise for the session file, omitting anything at its default.

        Writing only differences keeps a v7 file honest about what the user
        actually chose, and lets a later change of default reach sessions that
        never expressed a preference.
        """
        globals_ = {
            overlay_id: visible
            for overlay_id, visible in self._global.items()
            if overlay_id in _BY_ID and _BY_ID[overlay_id].default_visible != visible
        }
        cameras = {
            camera: {oid: vis for oid, vis in overrides.items() if oid in _BY_ID}
            for camera, overrides in self._per_camera.items()
            if overrides
        }
        cameras = {cam: ov for cam, ov in cameras.items() if ov}
        payload: dict[str, object] = {}
        if globals_:
            payload["global"] = globals_
        if cameras:
            payload["per_camera"] = cameras
        return payload

    def load(self, payload: dict[str, object] | None) -> None:
        """Restore from a session file, ignoring layers this build lacks.

        A session written by a build with a plugin overlay must still open
        without it; the unknown id is skipped rather than resurrected as a
        layer nothing draws.
        """
        self.__init__()  # type: ignore[misc]
        if not payload:
            return
        stored_global = payload.get("global")
        if isinstance(stored_global, dict):
            for overlay_id, visible in stored_global.items():
                if overlay_id in _BY_ID:
                    if not _BY_ID[overlay_id].locked:
                        self._global[overlay_id] = bool(visible)
                else:
                    self._deferred_global[str(overlay_id)] = bool(visible)
        stored_cameras = payload.get("per_camera")
        if isinstance(stored_cameras, dict):
            for camera, overrides in stored_cameras.items():
                if not isinstance(overrides, dict):
                    continue
                clean: dict[str, bool] = {}
                deferred: dict[str, bool] = {}
                for overlay_id, visible in overrides.items():
                    if overlay_id in _BY_ID:
                        if not _BY_ID[overlay_id].locked and _BY_ID[overlay_id].per_camera:
                            clean[overlay_id] = bool(visible)
                    else:
                        deferred[str(overlay_id)] = bool(visible)
                if clean:
                    self._per_camera[str(camera)] = clean
                if deferred:
                    self._deferred_per_camera[str(camera)] = deferred
