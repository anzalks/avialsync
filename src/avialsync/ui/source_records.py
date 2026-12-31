"""Describe loaded sources for the undoable document command bus."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

from shiboken6 import isValid

from avialsync.core.document import SourceRecord
from avialsync.core.source import TimeSeriesSource
from avialsync.ui import prop_tracking_channels
from avialsync.ui.camera_timing_dialog import CameraTimingDialog
from avialsync.ui.imaging_integration import source_payload

if TYPE_CHECKING:
    from avialsync.ui.main_window import MainWindow


def anything_loaded(window: MainWindow) -> bool:
    """Whether any source contributes to the workspace."""
    return bool(
        window.video_grid.pane_paths()
        or window._sensor_cache_dirs
        or window._tracking_plot_sources
        or window._pose_3d_sources
        or window.imaging_pane.source_paths()
    )


def timeseries_loader_named(window: MainWindow, loader_id: str) -> type[TimeSeriesSource] | None:
    """Return the registered :class:`TimeSeriesSource` matching *loader_id*, if any."""
    if not loader_id:
        return None
    for cls in window._registry.loaders():
        if cls.__name__ == loader_id and issubclass(cls, TimeSeriesSource):
            return cls
    return None


def explicit_timeseries_loader_for(
    window: MainWindow, path: Path, loader_id: str
) -> type[TimeSeriesSource] | None:
    """Return *loader_id*'s class only when auto-discovery on *path* would not pick it."""
    named = timeseries_loader_named(window, loader_id)
    if named is None:
        return None
    auto = window._registry.find_best_loader(path, kind=TimeSeriesSource)
    return None if auto is named else named


def source_record(window: MainWindow, source_id: str, kind: str) -> SourceRecord:
    """Capture a source's mapping and the import choices needed by undo."""
    offset, drift_ms_per_hour = window._recorded_mappings.get(source_id, (0.0, 0.0))
    payload: dict[str, Any] = {}
    if kind == "imaging" and source_id in window.imaging_pane.source_paths():
        payload, offset, drift_ms_per_hour = source_payload(window, source_id)
    elif (ins := window._inspections.get(source_id)) is not None:
        payload = {
            "loader_id": ins.loader_id,
            "config": dict(ins.import_config),
        }
    return SourceRecord(
        source_id=source_id,
        path=source_id,
        kind=kind,
        offset=offset,
        drift_ms_per_hour=drift_ms_per_hour,
        payload=payload,
    )


def reset_transient_dialogs_and_readouts(window: MainWindow) -> None:
    """Cancel in-flight demo launch, close transient dialogs, and clear readout rows on reset."""
    demo_launch = getattr(window, "_demo_launch", None)
    if demo_launch is not None:
        cancel = getattr(demo_launch, "cancel_for_reset", None)
        if callable(cancel):
            cancel()
    wizard = getattr(window, "_sync_wizard", None)
    window._sync_wizard = None
    if wizard is not None and isValid(wizard):
        wizard.close()
        wizard.deleteLater()
    for dialog in window.findChildren(CameraTimingDialog):
        if isValid(dialog):
            dialog.close()
    readout = getattr(window, "readout_panel", None)
    if readout is not None:
        readout.set_camera_frame_records([])
        readout.clear_delta()
        readout.clear_region_stats()


def cleanup_removed_video(window: MainWindow, path: str) -> None:
    """Release inspections, prop selections, derived channels, and camera readout rows."""
    inspection = window._inspections.pop(path, None)
    if inspection is not None:
        inspection.release_cache_pin()
    window._video_fps.pop(path, None)
    window._recorded_mappings.pop(path, None)
    window.prop_tracking_selection.forget_camera(path)
    prop_tracking_channels.refresh_derived_for_source(window, path, force_all=True)
    window.readout_panel.set_camera_frame_records(
        [
            (
                Path(str(record["path"])).name,
                int(record["frame_index"]),
                float(record["media_timestamp"]),
            )
            for record in window.video_grid.frame_records_at(window.clock.state.t)
        ]
    )


def cleanup_removed_sensor(window: MainWindow, path: str) -> None:
    """Prune stimulus blinkers, recorded mappings, derived prop traces, and empty state."""
    window._recorded_mappings.pop(path, None)
    window.stimulus_blinkers.forget_source(path)
    prop_tracking_channels.refresh_derived_for_source(window, path, force_all=True)
    props = getattr(window, "props_app", None)
    if props is not None:
        props._update_create_availability()
    window._refresh_empty_state()
