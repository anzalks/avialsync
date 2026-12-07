"""Worker and undoable command-bus application for camera frame-timing files."""

from __future__ import annotations

import dataclasses
from pathlib import Path
from typing import TYPE_CHECKING, Any

from PySide6.QtCore import QObject, Signal, Slot

from avialsync.core.commands import AcceptSyncCommand
from avialsync.core.inspection import SourceInspection
from avialsync.core.session import SyncProvenance
from avialsync.core.sync import AlignmentMethod
from avialsync.core.timeline import PreparedExactMapping
from avialsync.loaders.camera_timing import (
    CameraFrameTiming,
    align_frames_to_source,
    discover_camera_timing_file,
    read_camera_frame_timing,
    shared_aol_folder_epoch,
)
from avialsync.ui import tracking_timing
from avialsync.ui.sync_acceptance import install_sync_mapping

if TYPE_CHECKING:
    from avialsync.ui.main_window import MainWindow

__all__ = [
    "CameraTimingProbeWorker",
    "apply_camera_frame_timing",
    "restore_camera_timebase_for_evidence",
    "sync_camera_timing_from_evidence",
]

_TIMEBASE_UNDO: dict[tuple[int, str], tuple[bool, float | None, bool, float | None, float]] = {}


class CameraTimingProbeWorker(QObject):
    """Parse a camera frame-timing file off the UI thread."""

    finished = Signal(int, object)
    error = Signal(int, str)

    def __init__(
        self,
        request_id: int,
        video_path: Path,
        timing_path: Path | None,
        *,
        unit: str,
        nominal_fps: float,
        single_column: bool,
    ) -> None:
        super().__init__()
        self._request_id = request_id
        self._video_path = video_path
        self._timing_path = timing_path
        self._unit = unit
        self._nominal_fps = nominal_fps
        self._single_column = single_column

    @Slot()
    def run(self) -> None:
        try:
            if self._timing_path is None:
                found = discover_camera_timing_file(self._video_path, nominal_fps=self._nominal_fps)
                self.finished.emit(self._request_id, _with_probed_folder_epoch(found))
                return
            timing = read_camera_frame_timing(
                self._timing_path,
                unit=self._unit,
                nominal_fps=self._nominal_fps,
                explicit=True,
                allow_single_column=self._single_column,
            )
            self.finished.emit(self._request_id, _with_probed_folder_epoch(timing))
        except Exception as exc:  # noqa: BLE001
            self.error.emit(self._request_id, str(exc))


def _with_probed_folder_epoch(timing: CameraFrameTiming | None) -> CameraFrameTiming | None:
    if timing is None or timing.unit != "aol_relative_ms":
        return timing
    folder_epoch = shared_aol_folder_epoch(timing.path)
    return dataclasses.replace(
        timing,
        start_epoch=float(folder_epoch) if folder_epoch is not None else timing.start_epoch,
        folder_epoch_probed=True,
    )


def _build_timing_provenance(
    camera_path: str,
    timing: CameraFrameTiming,
    prepared: PreparedExactMapping,
    *,
    effective: float,
    drift: float,
    target_count: int,
    declared_epoch: float | None = None,
) -> SyncProvenance:
    f_start, f_end = timing.frame_span
    settings: dict[str, Any] = {
        "frame_timestamps": str(timing.path),
        "unit": timing.unit,
        "frame_span": [f_start, f_end],
        "dropped_frames": timing.dropped_frames,
    }
    if declared_epoch is not None:
        settings["declared_epoch"] = float(declared_epoch)
    return SyncProvenance(
        reference_id=str(timing.path),
        target_id=camera_path,
        offset=effective,
        drift_ms_per_hour=drift,
        rms_residual=0.0,
        max_residual=0.0,
        matched_count=int(len(prepared.master)),
        rejected_count=max(0, timing.frame_count - int(len(prepared.master))),
        tolerance=0.0,
        method=AlignmentMethod.EXACT.value,
        reference_count=timing.frame_count,
        target_count=target_count,
        overlap_reference_count=int(len(prepared.master)),
        exact_master=prepared.master,
        exact_source=prepared.source,
        exact_offset_anchor=effective,
        exact_drift_anchor=drift,
        settings=settings,
    )


def _snapshot_loader_provenance(
    window: MainWindow, camera_path: str, before_offset: float, before_drift: float
) -> SyncProvenance | None:
    """Capture an auto-discovered timing file's live exact mapping for Undo."""
    pane_tm = window.video_grid.time_map_for(camera_path)
    if pane_tm is None or pane_tm._exact_master is None or pane_tm._exact_source is None:
        return None
    ins = window._inspections.get(camera_path)
    cfg = dict(ins.import_config or {}) if ins else {}
    ts_path = str(cfg.get("frame_timestamps") or "")
    unit = str(cfg.get("frame_timestamps_unit") or "auto")
    effective = window.effective_offset(camera_path, before_offset)
    prepared = PreparedExactMapping.adopt(pane_tm._exact_master, pane_tm._exact_source)
    dropped = 1 if (ins is not None and ins.integrity_flags.frames_dropped) else 0
    return SyncProvenance(
        reference_id=ts_path or camera_path,
        target_id=camera_path,
        offset=effective,
        drift_ms_per_hour=before_drift,
        rms_residual=0.0,
        max_residual=0.0,
        matched_count=int(len(prepared.master)),
        rejected_count=0,
        tolerance=0.0,
        method=AlignmentMethod.EXACT.value,
        reference_count=int(len(prepared.master)),
        target_count=int(len(prepared.source)),
        overlap_reference_count=int(len(prepared.master)),
        exact_master=prepared.master,
        exact_source=prepared.source,
        exact_offset_anchor=pane_tm._exact_offset_anchor,
        exact_drift_anchor=pane_tm._exact_drift_anchor,
        settings={
            "frame_timestamps": ts_path,
            "unit": unit,
            "dropped_frames": dropped,
        },
    )


def _set_camera_timing_inspection(
    window: MainWindow,
    camera_path: str,
    timing_path: str,
    *,
    unit: str = "",
    dropped_frames: int = 0,
) -> None:
    """Immutably update ``SourceInspection`` and card properties for *camera_path*."""
    ins = window._inspections.get(camera_path) or SourceInspection(path=camera_path)
    cfg: dict[str, Any] = dict(ins.import_config or {})
    if timing_path:
        cfg["frame_timestamps"] = timing_path
        if unit:
            cfg["frame_timestamps_unit"] = unit
        if unit == "aol_relative_ms":
            cfg["frame_timestamps_format"] = "aol_relative_ms"
        else:
            cfg.pop("frame_timestamps_format", None)
        flags = dataclasses.replace(ins.integrity_flags, frames_dropped=dropped_frames > 0)
    else:
        cfg["frame_timestamps"] = ""
        cfg.pop("frame_timestamps_unit", None)
        cfg.pop("frame_timestamps_format", None)
        flags = dataclasses.replace(ins.integrity_flags, frames_dropped=False)
    updated = dataclasses.replace(ins, import_config=cfg, integrity_flags=flags)
    window._inspections[camera_path] = updated
    window.sidebar.set_video_inspection(camera_path, updated)
    card = window.sidebar._video_widgets.get(camera_path)
    if card is not None and hasattr(card._props_panel, "set_timing_source"):
        card._props_panel.set_timing_source(timing_path)


def sync_camera_timing_from_evidence(window: MainWindow, source_id: str, evidence: Any) -> None:
    """Keep camera ``import_config['frame_timestamps']`` aligned across Undo / Redo."""
    if source_id not in window.video_grid.pane_paths():
        return
    settings = getattr(evidence, "settings", None)
    if isinstance(settings, dict) and "frame_timestamps" in settings:
        _set_camera_timing_inspection(
            window,
            source_id,
            str(settings.get("frame_timestamps") or ""),
            unit=str(settings.get("unit") or ""),
            dropped_frames=int(settings.get("dropped_frames") or 0),
        )
        return
    ins = window._inspections.get(source_id)
    if evidence is None and ins is not None and "frame_timestamps" in (ins.import_config or {}):
        _set_camera_timing_inspection(window, source_id, "")


def restore_camera_timebase_for_evidence(window: MainWindow, source_id: str, evidence: Any) -> None:
    """Restore or re-apply ``declared_epochs`` / ``base_offsets`` on Undo and Redo."""
    settings = getattr(evidence, "settings", None)
    if isinstance(settings, dict) and settings.get("declared_epoch") is not None:
        window.timebase.declared_epochs[source_id] = float(settings["declared_epoch"])
        window.declare_base_offset(source_id, 0.0)
        return
    saved = _TIMEBASE_UNDO.get((id(window), source_id))
    if saved is None:
        return
    had_epoch, before_epoch, had_base, before_base, before_session_start = saved
    if had_epoch and before_epoch is not None:
        window.timebase.declared_epochs[source_id] = before_epoch
    else:
        window.timebase.declared_epochs.pop(source_id, None)
    if had_base and before_base is not None:
        window.timebase.base_offsets[source_id] = before_base
    else:
        window.timebase.base_offsets.pop(source_id, None)
    if (
        before_session_start == 0.0
        and not window.timebase.declared_epochs
        and not window.timebase.base_offsets
    ):
        window.forget_session_start()


def apply_camera_frame_timing(
    window: MainWindow,
    camera_path: str,
    timing: CameraFrameTiming | None,
    *,
    user_offset: float | None = None,
) -> bool:
    """Install *timing* (or revert to container PTS when ``None``) undoably."""
    if camera_path not in window.video_grid.pane_paths():
        return False
    source_frames = window._video_frame_times.get(camera_path)
    if source_frames is None or len(source_frames) < 2:
        return False

    before = window._recorded_mappings.get(camera_path, (0.0, 0.0))
    chosen_offset = before[0] if user_offset is None else float(user_offset)
    drift = before[1]
    previous = next(
        (item for item in window._sync_provenance if item.target_id == camera_path), None
    )
    if previous is None:
        previous = _snapshot_loader_provenance(window, camera_path, before[0], before[1])

    newly_declared_epoch: float | None = None
    if timing is not None and timing.start_epoch is not None:
        if camera_path not in window.timebase.declared_epochs:
            _TIMEBASE_UNDO[(id(window), camera_path)] = (
                False,
                None,
                camera_path in window.timebase.base_offsets,
                window.timebase.base_offsets.get(camera_path),
                float(window.session_runtime.start_time),
            )
            epoch = (
                shared_aol_folder_epoch(timing.path)
                if timing.unit == "aol_relative_ms" and not timing.folder_epoch_probed
                else None
            ) or timing.start_epoch
            newly_declared_epoch = float(epoch)
            window.timebase.declared_epochs[camera_path] = newly_declared_epoch
            window.declare_base_offset(camera_path, 0.0)

    effective = window.effective_offset(camera_path, chosen_offset)

    prepared: PreparedExactMapping | None = None
    provenance: SyncProvenance | None = None
    if timing is not None:
        aligned = align_frames_to_source(timing, source_frames, start_time=effective)
        if aligned is None:
            if newly_declared_epoch is not None:
                restore_camera_timebase_for_evidence(window, camera_path, previous)
            return False
        prepared = PreparedExactMapping.prepare(aligned[0], aligned[1])
        provenance = _build_timing_provenance(
            camera_path,
            timing,
            prepared,
            effective=effective,
            drift=drift,
            target_count=int(len(source_frames)),
            declared_epoch=newly_declared_epoch,
        )

    install_sync_mapping(
        window,
        camera_path,
        effective,
        drift,
        prepared=prepared,
        anchor_offset=effective if prepared is not None else None,
        anchor_drift=drift if prepared is not None else None,
    )
    window._sync_provenance = [
        item for item in window._sync_provenance if item.target_id != camera_path
    ]
    if provenance is not None:
        window._sync_provenance.append(provenance)

    if timing is not None:
        _set_camera_timing_inspection(
            window,
            camera_path,
            str(timing.path),
            unit=timing.unit,
            dropped_frames=timing.dropped_frames,
        )
    else:
        _set_camera_timing_inspection(window, camera_path, "")

    window._record(
        AcceptSyncCommand(
            source_id=camera_path,
            before=before,
            after=window._recorded_mappings.get(camera_path, (chosen_offset, drift)),
            evidence=provenance,
            before_evidence=previous,
        )
    )
    tracking_timing.calibrate_overlay_timing(window, camera_path)
    window.refresh_alignment_badges()
    window._refresh_action_availability()
    window.player.seek(window.clock.state.t, exact=True)
    return True
