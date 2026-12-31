"""The live application, as the command bus sees it.

:class:`~avialsync.core.document.Document` executes commands against a
``MutationTarget`` — a protocol declared in ``core/`` precisely so the bus never
touches a widget.  This module is the one implementation that does, binding that
protocol to a running :class:`~avialsync.ui.main_window.MainWindow`.

Two rules shape everything here.

**Drive the control, not just the model.**  Undoing an offset has to move the
spin box the user moved, not only the pane behind it: a control still showing a
value the session no longer holds is worse than no undo, because it lies about
the current state.  So each method goes in through the same widget API the user
would have used, and lets the existing signal chain do the rest.

**Suspend recording while replaying.**  Driving those widgets makes them emit
the very signals that record commands, so an undo would immediately record
itself as a new edit and the stack would never unwind.  :meth:`replaying` holds
the window's recording flag down for the duration.
"""

from __future__ import annotations

import contextlib
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np

from avialsync.core.channel_reader import ChannelKey
from avialsync.core.document import MarkerRecord, SourceRecord
from avialsync.core.point_edits import PointKey
from avialsync.core.prop_context import PropContext
from avialsync.ui import imaging_integration, sync_lifecycle, video_levels
from avialsync.ui.annotations import Marker
from avialsync.ui.sync_acceptance import install_sync_mapping

if TYPE_CHECKING:
    from avialsync.ui.main_window import MainWindow


def marker_record(marker: Marker, index: int) -> MarkerRecord:
    """Describe a UI :class:`Marker` in the bus's own vocabulary.

    ``core/`` may not import the UI's ``Marker`` — it carries palette-resolved
    colour and per-video frame snapshots — so the two types stay separate and
    this is the seam between them.
    """
    return MarkerRecord(
        t_start=marker.t_start,
        t_end=marker.t_end,
        label=marker.label,
        index=index,
    )


class WindowMutationTarget:
    """Apply and reverse commands against a live ``MainWindow``."""

    def __init__(self, window: MainWindow) -> None:
        self._window = window
        #: Markers removed by a command, kept so the same object -- with its
        #: colour index and per-video frame snapshots -- comes back on undo.
        #: Rebuilding one from a MarkerRecord would silently drop both.
        self._removed_markers: dict[tuple[float, float | None, str], Marker] = {}

    def retain_removed(self, marker: Marker) -> None:
        """Hold a marker the *user* deleted, so undo can restore that object.

        The common deletion path never goes through this target: the user hits
        Delete, the store removes it, and the window records the command after
        the fact. Without retaining it here, undo would construct a fresh marker
        and silently drop the colour index and per-video frame snapshots that
        made it that annotation rather than a new one.
        """
        self._removed_markers[(marker.t_start, marker.t_end, marker.label)] = marker

    # ── replay guard ─────────────────────────────────────────────────

    @contextlib.contextmanager
    def replaying(self) -> Iterator[None]:
        """Suppress command recording for the duration of an undo or redo."""
        window = self._window
        previous = window._recording_suspended
        window._recording_suspended = True
        try:
            yield
        finally:
            window._recording_suspended = previous

    # ── source mapping ───────────────────────────────────────────────

    def set_source_mapping(self, source_id: str, offset: float, drift_ms_per_hour: float) -> None:
        window = self._window
        with self.replaying():
            if source_id in window.video_grid.pane_paths():
                window.sidebar.set_video_mapping(source_id, offset, drift_ms_per_hour)
                window._on_video_offset_changed(source_id, offset)
                window._on_video_mapping_changed(source_id, offset, drift_ms_per_hour)
            elif source_id in window.imaging_pane.source_paths():
                window._on_imaging_mapping_changed(source_id, offset, drift_ms_per_hour)
            else:
                window.sidebar.set_sensor_mapping(source_id, offset, drift_ms_per_hour)
                window._on_sensor_mapping_changed(source_id, offset, drift_ms_per_hour)

    def restore_alignment_records(self, records: tuple[Any, ...]) -> None:
        """Restore only the evidence annotations carried by the inverse edit."""
        sync_lifecycle.restore_records(self._window, records)

    def source_mapping(self, source_id: str) -> tuple[float, float]:
        """The mapping in the domain :meth:`set_source_mapping` replays into.

        That is the sidebar's: a hand correction on top of the session
        placement. Reading the whole mapping out of `_video_time_mappings`
        here and replaying it as a residual added the placement twice, which
        for a wall-clock camera is 1.77e9 s of "undo".
        """
        window = self._window
        if source_id in window.video_grid.pane_paths():
            return window.sidebar.video_mapping(source_id)
        if source_id in window.imaging_pane.source_paths():
            _loader, _config, mapping = window.imaging_pane.source_config(source_id)
            return window.user_offset(source_id, mapping.offset), mapping.drift_ms_per_hour
        return window.sidebar.sensor_mapping(source_id)

    # ── annotations ──────────────────────────────────────────────────

    def add_marker(self, marker: MarkerRecord) -> None:
        window = self._window
        key = (marker.t_start, marker.t_end, marker.label)
        with self.replaying():
            retained = self._removed_markers.pop(key, None)
            if retained is not None:
                window.annotation_store.insert(marker.index, retained)
            elif marker.t_end is None:
                window.annotation_store.add_point(marker.t_start, marker.label)
            else:
                window.annotation_store.add_range(marker.t_start, marker.t_end, marker.label)

    def remove_marker(self, marker: MarkerRecord) -> None:
        window = self._window
        with self.replaying():
            for index, candidate in enumerate(window.annotation_store.markers):
                if (
                    candidate.t_start == marker.t_start
                    and candidate.t_end == marker.t_end
                    and candidate.label == marker.label
                ):
                    self._removed_markers[(marker.t_start, marker.t_end, marker.label)] = candidate
                    window.annotation_store.remove(index)
                    return

    def set_marker_label(self, index: int, label: str) -> None:
        with self.replaying():
            self._window.annotation_store.set_label(index, label)

    def set_marker_span(self, index: int, t_start: float, t_end: float | None) -> None:
        with self.replaying():
            self._window.annotation_store.set_span(index, t_start, t_end)

    # ── visibility ───────────────────────────────────────────────────

    def set_source_visible(self, source_id: str, visible: bool) -> None:
        window = self._window
        with self.replaying():
            window.sidebar.set_video_visible(source_id, visible)
            window.video_grid.set_pane_visible(source_id, visible)

    def set_channel_visible(self, source_id: str, channel: str, visible: bool) -> None:
        window = self._window
        with self.replaying():
            window.sidebar.set_channel_visible(channel, visible, source_id)
            window.plot_pane.set_channel_visible(ChannelKey(source_id, channel), visible)

    def set_channels_visible(self, source_id: str, visibility: Mapping[str, bool]) -> None:
        """Apply a batched group visibility change in one tree and plot update."""
        from avialsync.ui.controllers import sources_controller

        window = self._window
        with self.replaying():
            window.sidebar.set_channels_visible(dict(visibility), source_id)
            if not sources_controller._follow_tracking_rows(window, source_id):
                window.plot_pane.set_channels_visible(
                    {ChannelKey(source_id, ch): vis for ch, vis in visibility.items()}
                )

    def set_overlay_visible(
        self, overlay_id: str, camera: str | None, visible: bool | None
    ) -> None:
        """Show or hide a registered overlay layer, or clear a camera override with None."""
        window = self._window
        with self.replaying():
            if visible is None:
                if camera is not None:
                    window.overlay_state.clear_override(overlay_id, camera)
            else:
                window.overlay_state.set_visible(overlay_id, visible, camera)
            window._apply_overlay_state()

    def set_tracking_visible(self, source_id: str, surface: str, visible: bool) -> None:
        """Apply an undo/redo tracking presentation change through its widget path."""
        with self.replaying():
            self._window._apply_tracking_visibility(source_id, surface, visible)

    def set_original_tracker_visible(self, visible: bool) -> None:
        """Repoint pose readers and keep the View action aligned during undo."""
        from avialsync.ui.controllers import identity_controller

        window = self._window
        with self.replaying():
            window._show_original_tracker = visible
            action = window._act_show_original_tracker
            blocked = action.blockSignals(True)
            action.setChecked(visible)
            action.blockSignals(blocked)
            identity_controller.apply_reader_view(window)

    def set_tracked_point(
        self,
        source_id: str,
        point: str,
        index: int,
        position: tuple[float, float] | None,
        shown_as: str = "",
    ) -> None:
        """Override one tracked coordinate, or restore the prediction.

        Writes the correction store and then the corrections file beside the
        pose source; the pose file itself and its cache entry are never
        touched. This is the one funnel every correction passes through -- drag,
        undo, and redo alike -- which is why persistence hangs off it rather
        than off the store's observers: reading a sidecar in must not echo it
        straight back out.
        """
        window = self._window
        with self.replaying():
            if window.point_edits.set(PointKey(source_id, point, index), position, shown_as):
                window._persist_point_edits(source_id)

    def set_identity_swap(self, source_id: str, event: object, accepted: bool) -> None:
        """Accept or undo one flip, then write it beside the data and rebuild.

        The single funnel every flip passes through -- the drag, its undo and
        its redo alike -- which is why the sidecar write and the cache rebuild
        hang off it rather than off the store's observers: reading a sidecar in
        must not echo it straight back out.
        """
        from avialsync.core.identity_swaps import SwapEvent
        from avialsync.ui.controllers import identity_controller

        if not isinstance(event, SwapEvent):
            return
        with self.replaying():
            identity_controller.apply(self._window, source_id, event, accept=accepted)

    def set_identity_group(self, source_id: str, group: object, present: bool) -> None:
        """Persist an undoable group declaration without rebuilding pose values."""
        from avialsync.core.identity_swaps import SwapGroup
        from avialsync.ui.controllers import identity_controller

        if not isinstance(group, SwapGroup):
            return
        window = self._window
        with self.replaying():
            changed = (
                window.identity_swaps.add_group(source_id, group)
                if present
                else window.identity_swaps.remove_group(source_id, group.name)
            )
            if changed:
                identity_controller.persist(window, source_id)

    def set_custom_marker(self, name: str, frame: int, marker: object) -> None:
        """Place, move, or delete a hand-placed 3D marker, then write its files.

        The single funnel for add, drag, delete, undo and redo alike, so the
        marker files are written from here and never from the store's
        observers -- reading them back in must not echo them out.
        """
        from avialsync.core.custom_markers import CustomMarker
        from avialsync.ui.controllers import custom_marker_controller

        window = self._window
        value = marker if isinstance(marker, CustomMarker) else None
        with self.replaying():
            if window.custom_markers.set(name, frame, value):
                custom_marker_controller.persist(window)

    def set_wheel(self, name: str, wheel: object) -> None:
        """Place, re-fit, or remove a wheel, then write its file.

        The single funnel for add, re-fit, check, remove, undo and redo alike,
        so the wheel's file is written from here and never from the store's
        observers -- reading it back in must not echo it out.
        """
        from avialsync.core.wheel import Wheel

        value = wheel if isinstance(wheel, Wheel) else None
        self.set_physical_prop(name, value)

    def set_ladder(self, name: str, ladder: object) -> None:
        """Accept a ladder through the same undo and persistence funnel."""
        from avialsync.core.physical_props import Ladder

        value = ladder if isinstance(ladder, Ladder) else None
        self.set_physical_prop(name, value)

    def set_physical_prop(self, name: str, prop: object) -> None:
        """Accept or remove a typed prop through undo and generalized persistence."""
        from avialsync.core.arena_props import ArenaProp
        from avialsync.core.physical_props import BallProp, BeltProp, Ladder
        from avialsync.core.wheel import Wheel
        from avialsync.ui.prop_tracking_channels import cleanup_derived_prop_channels

        value = prop if isinstance(prop, (Ladder, BeltProp, BallProp, Wheel, ArenaProp)) else None
        with self.replaying():
            if value is None:
                cleanup_derived_prop_channels(self._window, name)
            if self._window.props_app.store.set(name, value):
                self._window.props_app.persist(name)

    def set_camera_rois(self, camera_id: str, rois: tuple[Any, ...]) -> None:
        """Apply an undoable per-camera arena ROI edit and persist ``_avialroi.toml``."""
        with self.replaying():
            self._window.roi_tool.apply_camera_rois(camera_id, rois)

    def set_roi_calibration(self, camera_id: str, calibration: Any) -> None:
        """Apply an undoable per-camera ROI physical calibration and persist ``_avialroi.toml``."""
        with self.replaying():
            self._window.roi_tool.apply_roi_calibration(camera_id, calibration)

    def set_ladder_step(
        self,
        name: str,
        step_id: str,
        step: object,
        position: int | None = None,
        *,
        context: PropContext | None = None,
    ) -> None:
        """Edit one step; its neighbours remain untouched."""
        from avialsync.core.physical_props import LadderStep

        value = step if isinstance(step, LadderStep) else None
        with self.replaying():
            if self._window.props_app.store.set_step(
                name, step_id, value, position, context=context
            ):
                self._window.props_app.persist(name)

    def move_ladder_step(self, name: str, step_id: str, position: int) -> None:
        """Reorder a step through the accepted store and sidecar queue."""
        with self.replaying():
            if self._window.props_app.store.move_step(name, step_id, position):
                self._window.props_app.persist(name)

    def set_ladder_layout(self, name: str, layout: object) -> None:
        """Change a ladder's support and rung pattern through the store and sidecar queue."""
        from avialsync.core.physical_props import LadderLayout

        if not isinstance(layout, LadderLayout):
            return
        with self.replaying():
            if self._window.props_app.store.set_layout(name, layout):
                self._window.props_app.persist(name)

    # ── imaging display ──────────────────────────────────────────────

    def set_video_levels(self, source_id: str, levels: dict[str, float]) -> None:
        with self.replaying():
            video_levels.apply(self._window, source_id, video_levels.from_dict(levels))

    def set_imaging_view(self, source_id: str, view: dict[str, Any]) -> None:
        with self.replaying():
            imaging_integration.apply_view(self._window, source_id, view)

    def set_imaging_layout(self, source_id: str, layout: dict[str, Any]) -> None:
        with self.replaying():
            imaging_integration.apply_layout(self._window, source_id, layout)

    # ── sources ──────────────────────────────────────────────────────

    def add_source(self, record: SourceRecord) -> None:
        """Reload a removed source.

        Re-opening is asynchronous and goes through the loader registry, so this
        restarts the open rather than restoring widgets directly; the offset and
        drift the source had are re-applied by the caller's command once it
        lands.
        """

        window = self._window
        with self.replaying():
            if record.kind == "video":
                v_cfg = dict(record.payload.get("config", {}))
                if v_cfg:
                    window._load_video(
                        Path(record.path), record.offset, record.drift_ms_per_hour, config=v_cfg
                    )
                else:
                    window._load_video(Path(record.path), record.offset, record.drift_ms_per_hour)
            elif record.kind == "imaging":
                imaging_integration.restore_record(window, record)
            else:
                from avialsync.ui import source_records

                target_path = Path(record.path)
                loader_id = str(record.payload.get("loader_id", ""))
                s_cfg = dict(record.payload.get("config", {}))
                loader_cls = source_records.explicit_timeseries_loader_for(
                    window, target_path, loader_id
                )
                if loader_cls is not None or s_cfg:
                    import_kw: dict[str, Any] = {"pre_config": s_cfg, "restoring": True}
                    if loader_cls is not None:
                        import_kw["loader_cls"] = loader_cls
                    window._start_data_import(target_path, **import_kw)
                else:
                    window._start_data_import(target_path)

    def remove_source(self, source_id: str) -> None:
        window = self._window
        with self.replaying():
            if source_id in window.video_grid.pane_paths():
                window._on_video_remove_requested(source_id)
            elif source_id in window.imaging_pane.source_paths():
                window._on_imaging_remove_requested(source_id)
            else:
                window._on_sensor_remove_requested(source_id)

    def set_video_order(self, order: tuple[str, ...]) -> None:
        window = self._window
        with self.replaying():
            window.video_grid.reorder_panes(order)
            window.sidebar.reorder_videos(order)

    def set_reprojection_markers(self, selection: dict[str, tuple[str, ...]]) -> None:
        with self.replaying():
            self._window.reprojection_selection.apply_snapshot(selection)

    def set_prop_tracking_selection(self, selection: dict[str, Any]) -> None:
        with self.replaying():
            self._window.prop_tracking_selection.apply_snapshot(selection)

    def set_stimulus_blinkers(self, channels: tuple[tuple[str, str], ...]) -> None:
        with self.replaying():
            self._window.stimulus_blinkers.apply_snapshot(channels)

    def set_physical_pose_mapping(self, source_id: str, mapping: dict[str, Any] | None) -> None:
        from avialsync.ui.physical_pose_export_ui import apply_physical_pose_mapping_dict

        with self.replaying():
            apply_physical_pose_mapping_dict(self._window, source_id, mapping)

    def set_plot_view_state(self, mode: str, pins: tuple[tuple[str, str], ...]) -> None:
        window = self._window
        with self.replaying():
            window.plot_pane.set_view_mode(mode)
            wanted = {ChannelKey(src, ch) for src, ch in pins}
            for row in list(window.plot_pane.channels):
                key = ChannelKey(str(row.reader.source_id), str(row.name))
                if row.pinned and key not in wanted:
                    window.plot_pane.set_channel_pinned(key, False)
            apply_pins = getattr(window.plot_pane, "apply_pinned_channels", None)
            if pins and callable(apply_pins):
                apply_pins([{"source_id": src, "channel": ch} for src, ch in pins])
            for src, ch in pins:
                window.plot_pane.set_channel_pinned(ChannelKey(src, ch), True)

    def set_ethogram_slots(self, slots: tuple[dict[str, Any], ...]) -> None:
        with self.replaying():
            self._window.changes_panel.ethogram_bar.set_records(slots, persist_settings=True)

    def apply_sync(
        self, source_id: str, offset: float, drift_ms_per_hour: float, evidence: Any
    ) -> None:
        """Re-apply or reverse an accepted alignment.

        Reversing restores the plain offset/drift mapping the source had before
        acceptance. It deliberately does not re-derive an exact sample mapping:
        raw timestamps are never rewritten, so the
        provenance the command carries is the record of what was accepted.
        """
        window = self._window
        with self.replaying():
            from avialsync.ui import prop_tracking_channels, tracking_timing
            from avialsync.ui.camera_timing_apply import (
                restore_camera_timebase_for_evidence,
                sync_camera_timing_from_evidence,
            )

            restore_camera_timebase_for_evidence(window, source_id, evidence)
            sync_lifecycle.invalidate(window, source_id)
            raw_master = np.asarray(getattr(evidence, "exact_master", []), dtype=np.float64)
            raw_source = np.asarray(getattr(evidence, "exact_source", []), dtype=np.float64)
            install_sync_mapping(
                window,
                source_id,
                window.effective_offset(source_id, offset),
                drift_ms_per_hour,
                raw_master if len(raw_master) else None,
                raw_source if len(raw_source) else None,
                strict=False,
                anchor_offset=getattr(evidence, "exact_offset_anchor", None)
                if getattr(evidence, "exact_offset_anchor", None) is not None
                else getattr(evidence, "offset", None),
                anchor_drift=getattr(evidence, "exact_drift_anchor", None)
                if getattr(evidence, "exact_drift_anchor", None) is not None
                else getattr(evidence, "drift_ms_per_hour", None),
            )
            window._sync_provenance = [
                entry for entry in window._sync_provenance if entry.target_id != source_id
            ]
            if evidence is not None:
                window._sync_provenance.append(evidence)
            sync_camera_timing_from_evidence(window, source_id, evidence)
            tracking_timing.calibrate_overlay_timing(window, source_id)
            prop_tracking_channels.refresh_derived_for_source(window, source_id)
            window.refresh_alignment_badges()
            window._refresh_action_availability()
            window.player.seek(window.clock.state.t, exact=True)

    # ── whole workspace (Reset Session only) ─────────────────────────

    def capture_workspace(self) -> Any:
        """Snapshot enough to restore the workspace after a reset.

        The one place a command is allowed bulk state, and only because there is
        no compact way to describe "everything that was open". It is a
        session document plus the loaded paths, not a deep copy of the widgets.
        """
        window = self._window
        return {
            "state": window._build_session_state(),
            "videos": list(window.video_grid.pane_paths()),
            "imaging": list(window.imaging_pane.source_paths()),
            "sensors": list(window._sensor_cache_dirs),
        }

    def restore_workspace(self, snapshot: Any) -> None:
        from avialsync.ui.workspace_restore import restore_workspace_snapshot

        with self.replaying():
            restore_workspace_snapshot(self._window, snapshot)

    def clear_workspace(self) -> None:
        from avialsync.ui.controllers import session_controller

        with self.replaying():
            session_controller.reset_session(self._window)

    # ── helpers ──────────────────────────────────────────────────────

    @staticmethod
    def display_name(source_id: str) -> str:
        """A source's file name, for command labels the user reads."""
        return Path(source_id).name or source_id
