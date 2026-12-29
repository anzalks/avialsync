"""Video probing and pane construction.

Files are probed concurrently — metadata and presentation-timestamp extraction
are independent per file — but panes are still built one at a time, in the order
the user asked for them.

The original reason for serialising was libmpv: a client had to accept commands
on one pane before the next was constructed. That constraint is gone now a pane
is an ordinary widget plus its own decode thread. The order is
kept because it is also what makes panes appear in the order the user picked
them, which is user-visible; lifting the serialisation is a separate decision,
not a side effect of the decoder migration.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np
from PySide6.QtCore import QThread, QTimer

from avialsync.core.errors import SourceOpenError
from avialsync.core.inspection import SourceInspection
from avialsync.core.source import VideoSource, source_display_name
from avialsync.core.timeline import PreparedExactMapping, TimeMap
from avialsync.ui import video_levels
from avialsync.ui.controllers import (
    calibration_controller,
    custom_marker_controller,
    wheel_display,
)

if TYPE_CHECKING:
    from avialsync.ui.main_window import MainWindow

logger = logging.getLogger(__name__)

#: Concurrent metadata/timestamp probes.  Bounded because each one demuxes a
#: whole file off the same disk; unbounded fan-out on a 32-camera session would
#: thrash rather than parallelise.  They no longer spawn subprocesses,
#: but they are still IO-bound, which is what this limit is about.
MAX_VIDEO_PROBES = 3


def load_video(
    window: MainWindow,
    path: Path,
    offset: float = 0.0,
    drift_ms_per_hour: float = 0.0,
    config: dict[str, Any] | None = None,
) -> None:
    """Queue a video source for probing and, in request order, pane creation."""
    window.video_load_state.pending.append((path, offset, drift_ms_per_hour, config))
    window.video_load_state.request_order.append(str(path))
    window._start_next_video_load()


def start_next_video_load(window: MainWindow) -> None:
    """Start probes up to the concurrency bound; pane creation stays serialized.

    Two different limits apply here (P3.5 P1 loading).  Metadata and
    presentation-timestamp extraction are independent per file and safe to
    overlap, so up to :data:`MAX_VIDEO_PROBES` run at once and a four-camera
    session stops paying four serial probe latencies.  Pane construction stays
    one at a time, gated by ``_video_pane_initializing``, so panes appear in the
    order the user picked them (see the module docstring for why the
    original libmpv reason no longer applies).
    """
    while (
        len(window.video_load_state.active_probes) < MAX_VIDEO_PROBES
        and window.video_load_state.pending
    ):
        window._start_one_video_probe()


def start_one_video_probe(window: MainWindow) -> None:
    """Spawn a single off-thread metadata/timestamp probe."""
    from avialsync.engine.video_worker import VideoOpenWorker

    path, offset, drift_ms_per_hour, config = window.video_load_state.pending.popleft()
    worker = VideoOpenWorker(path, config)
    window.video_load_state.offsets[str(path)] = offset
    window.video_load_state.drifts[str(path)] = drift_ms_per_hour
    remaining = len(window.video_load_state.pending)
    suffix = f" ({remaining} queued)" if remaining else ""

    def _wire(thread: QThread) -> None:
        # Count capacity before the thread runs. JobManager owns the worker;
        # this set only bounds concurrent probes.
        window.video_load_state.active_probes.add(thread)
        # These QObject slots are queued onto MainWindow's UI thread.  Do not
        # replace them with lambdas: a lambda runs in the emitting worker thread
        # and would create widgets off-thread.
        worker.opened.connect(window._on_video_opened)
        worker.error.connect(window._on_video_open_error)
        # `JobManager` quits the thread on `finished`, `error` and `cancelled`.
        # This worker reports success as `opened`, so that one is ours.
        worker.opened.connect(thread.quit)
        # JobManager drops worker ownership on the UI thread. A
        # `thread.finished.connect(worker.deleteLater)` here would beat it:
        # `finished` is emitted in the worker thread and the worker lives
        # there, making that connection direct and running ~QObject inside the
        # dying thread — where severing connections holds one of Qt's pooled
        # signal/slot mutexes and PySide's disconnectNotify then blocks on the
        # GIL, deadlocking the UI thread.
        thread.finished.connect(window._on_video_thread_finished)

    # Registered like every other job: named in the Tasks panel,
    # watched for stalls, and abandoned in the ordinary way at shutdown. A
    # wedged probe on a network share was the original reason `JobManager`
    # exists, and this was the last caller still outside it.
    window._run_job(worker, label=f"Loading video {path.name}{suffix}", configure=_wire)


def set_video_coverage(
    window: MainWindow,
    path: str,
    source_bounds: tuple[float, float],
    offset: float,
    drift_ms_per_hour: float,
    exact_master: np.ndarray | None = None,
    exact_source: np.ndarray | None = None,
) -> None:
    """Project media bounds through its TimeMap before drawing master-time coverage.

    *offset* is the whole source-to-master mapping, never the residual the
    sidebar shows: this is called with a saved session's mapping, an accepted
    fit's, or nothing at all. The sidebar handlers add the session placement
    back before they call it.
    """
    # A container that records absolute time -- machine-vision formats and the
    # AOL session loader do -- is placed against the session zero like any
    # other wall-clock source, rather than dragging the timeline out to 1.7e9.
    #
    # The placement is *recorded*, not just applied. It used to live and die as
    # a local in this function, so nothing downstream knew a camera had been
    # moved 1.77e9 s to reach master zero: the pane's own TimeMap never heard,
    # and the first hand nudge overwrote the whole mapping with the nudge.
    has_exact = exact_master is not None and exact_source is not None and len(exact_master) >= 2
    base = window.declare_base_offset(path, 0.0 if has_exact else source_bounds[0])
    if offset == 0.0 and drift_ms_per_hour == 0.0:
        offset = base

    if has_exact and exact_master is not None:
        master_bounds = (float(exact_master[0]), float(exact_master[-1]))
    else:
        mapping = TimeMap(offset, drift_ms_per_hour)
        master_bounds = (
            mapping.to_master(source_bounds[0]),
            mapping.to_master(source_bounds[1]),
        )
    window._video_source_bounds[path] = source_bounds
    window._video_time_mappings[path] = (offset, drift_ms_per_hour)
    # Coverage first: the master timeline is derived from the registered spans,
    # so re-placing a camera has to replace its span before the bounds are
    # recomputed, or the timeline keeps the span it had at the old offset.
    window.transport.set_source_coverage(
        path, *master_bounds, "video", window.coverage_group_for(path)
    )
    window._recompute_bounds()


def on_video_opened(
    window: MainWindow, original_path: str, loader: object, media_path: str
) -> None:
    """Hold the probe result until this file's turn to build a native pane.

    Probes finish out of order because they run concurrently.  Panes are
    still built one at a time, in the order the user asked for them, so the
    grid layout does not depend on which file happened to probe fastest.
    """
    window.video_load_state.probed[original_path] = (loader, media_path)
    if original_path not in window.video_load_state.request_order:
        # Opened outside the queue (session restore, direct call): it still
        # takes its turn, appended at the end of the current order.
        window.video_load_state.request_order.append(original_path)
    window._build_next_video_pane()


def build_next_video_pane(window: MainWindow) -> None:
    """Build the next pane in request order, if one is ready and none is busy."""
    while (
        window.video_load_state.pane_initializing is None and window.video_load_state.request_order
    ):
        next_path = window.video_load_state.request_order[0]
        probed = window.video_load_state.probed.pop(next_path, None)
        if probed is None:
            return  # Still probing; a later completion will call back here.
        window.video_load_state.request_order.pop(0)
        loader, media_path = probed
        window._create_video_pane(next_path, loader, media_path)


def _declared_exact_mapping(loader: VideoSource, path: str) -> tuple[np.ndarray, np.ndarray] | None:
    """Return per-frame timing the loader recorded, once it has been validated.

    A source that knows when each of its frames was exposed — from a timestamp
    sidecar or a trigger log — maps to master time piecewise, and no offset and
    drift pair can express that once frames have been dropped.  The contract is
    checked here rather than trusted: this arrives from a plugin, and a mapping
    that is not strictly increasing would corrupt every seek made through it.
    """
    try:
        mapping = loader.exact_time_mapping()
    except Exception:  # noqa: BLE001 - plugin boundary
        logger.warning("%s.exact_time_mapping failed", type(loader).__name__, exc_info=True)
        return None
    if mapping is None:
        return None

    master, source = (np.asarray(values, dtype=np.float64) for values in mapping)
    if master.ndim != 1 or source.ndim != 1 or len(master) != len(source) or len(master) < 2:
        logger.warning("%s: exact time mapping is not a pair of equal-length series.", path)
        return None
    if not (np.all(np.isfinite(master)) and np.all(np.isfinite(source))):
        logger.warning("%s: exact time mapping contains non-finite times.", path)
        return None
    if np.any(np.diff(master) <= 0) or np.any(np.diff(source) <= 0):
        logger.warning("%s: exact time mapping is not strictly increasing.", path)
        return None
    logger.info(
        "%s: using %d declared frame times spanning %.3f s of master time.",
        path,
        len(master),
        float(master[-1] - master[0]),
    )
    prepared = PreparedExactMapping.prepare(master, source)
    return prepared.master, prepared.source


def _adopt_declared_timing_epoch(
    window: MainWindow, original_path: str, loader: VideoSource
) -> None:
    """Register wall-clock start epoch from an auto-discovered camera timing sidecar."""
    if original_path in window.timebase.declared_epochs:
        return
    timing_epoch = getattr(loader, "timing_start_epoch", lambda: None)()
    if isinstance(timing_epoch, (int, float)) and float(timing_epoch) > 0.0:
        window.timebase.declared_epochs[original_path] = float(timing_epoch)


def _record_video_inspection(
    window: MainWindow,
    original_path: str,
    loader: VideoSource,
    *,
    is_vfr: bool,
    drift_ms_per_hour: float,
    dropped_frames: int,
) -> None:
    """Persist video inspection flags and loader config for badges and .avv save."""
    from avialsync.core.inspection import IntegrityFlags

    cfg_fn = getattr(loader, "import_config", None)
    import_cfg = dict(cfg_fn()) if callable(cfg_fn) else {}
    inspection = SourceInspection(
        path=original_path,
        loader_id=type(loader).__name__,
        integrity_flags=IntegrityFlags(
            is_vfr=is_vfr,
            drift_nonzero=bool(drift_ms_per_hour),
            frames_dropped=dropped_frames > 0,
        ),
        import_config=import_cfg,
    )
    window._inspections[original_path] = inspection
    window.sidebar.set_video_inspection(original_path, inspection)
    window.refresh_alignment_badges()


def _add_sidebar_video(window: MainWindow, original_path: str, video_metadata: Any) -> None:
    meta = {
        "codec": video_metadata.codec,
        "fps": video_metadata.nominal_fps,
        "measured_fps": video_metadata.measured_fps,
        "is_vfr": video_metadata.is_vfr,
        "duration": video_metadata.duration,
        "file_size_bytes": video_metadata.file_size_bytes,
    }
    item_label = window.session_runtime.item_labels.get(original_path, "")
    if item_label:
        window.sidebar.add_video(original_path, meta, item_label)
    else:
        window.sidebar.add_video(original_path, meta)


def _sync_after_pane_added(window: MainWindow) -> None:
    """Auto-enable NxN grid for 4+ cameras and keep visual panes dominant."""
    window.video_grid.auto_enable_grid_for_multi_camera()
    window.workspace.sync_visual_media_layout(
        has_videos=bool(window.video_grid.pane_paths()),
        has_3d=not window.tracking_3d_pane.isHidden(),
        has_imaging=not window.imaging_pane.isHidden(),
    )


def create_video_pane(
    window: MainWindow, original_path: str, loader: object, media_path: str
) -> None:
    """Create UI state only after asynchronous source opening succeeds."""
    offset = window.video_load_state.offsets.pop(original_path, 0.0)
    drift_ms_per_hour = window.video_load_state.drifts.pop(original_path, 0.0)
    exact_mapping = window._pending_exact_mappings.pop(original_path, None)
    had_pending_exact = exact_mapping is not None
    if not isinstance(loader, VideoSource):
        window._on_video_open_error(original_path, "Selected loader is not a VideoSource.")
        return
    _adopt_declared_timing_epoch(window, original_path, loader)
    if exact_mapping is None:
        # A restored or accepted proposal outranks the loader's own evidence: the
        # user agreed to that mapping, and silently replacing it with what the
        # container's sidecar claims would undo an explicit decision.
        exact_mapping = _declared_exact_mapping(loader, original_path)
    bounds = loader.time_bounds()
    base_place = window.declare_base_offset(
        original_path, 0.0 if exact_mapping is not None else bounds[0]
    )
    if exact_mapping is not None and not had_pending_exact and base_place != 0.0 and offset == 0.0:
        shifted = PreparedExactMapping.prepare(exact_mapping[0] - base_place, exact_mapping[1])
        exact_mapping = (shifted.master, shifted.source)
    exact_master = exact_mapping[0] if exact_mapping is not None else None
    exact_source = exact_mapping[1] if exact_mapping is not None else None
    window._set_video_coverage(
        original_path,
        bounds,
        offset,
        drift_ms_per_hour,
        exact_master,
        exact_source,
    )
    window.video_load_state.pane_initializing = original_path
    pane = window.video_grid.add_pane(
        original_path,
        media_path=media_path,
        on_file_loaded=window._on_video_pane_ready,
    )
    _sync_after_pane_added(window)
    video_metadata = loader.video_metadata()
    _add_sidebar_video(window, original_path, video_metadata)
    window.sidebar.set_video_loader(original_path, loader)
    window.sidebar.set_video_pane(original_path, pane)
    # A camera opened after a layer was switched off must not come up showing
    # it, and a restored session must not flash the defaults first.
    window._apply_overlays_to_new_pane(original_path)
    # Video-only recordings discover the same prop records as pose sessions.
    window.props_app.adopt()
    # Wheels and markers read back before this camera opened are drawn through
    # the calibration, which may now cover it: extend it, then draw them here.
    if len(window.wheels) or len(window.custom_markers) or len(window.props_app.store):
        calibration_controller.calibration_quietly(window)
        wheel_display.refresh(window)
        custom_marker_controller.refresh(window)
        window.props_app.refresh()
    video_levels.connect_pane(window, pane, original_path)
    # From the one place that knows the whole mapping. `set_video_coverage` has
    # just placed this file against the session zero, and a wall-clock camera
    # whose pane never heard that placement decodes at master time zero against
    # frames stamped 1.77e9 -- which is to say it shows the "No Footage"
    # placeholder and looks like it failed to open.
    effective, effective_drift = window._video_time_mappings.get(
        original_path, (offset, drift_ms_per_hour)
    )
    if effective or effective_drift or exact_mapping is not None:
        window.video_grid.set_sync_mapping(
            original_path,
            effective,
            effective_drift,
            exact_master,
            exact_source,
        )
        pane_tm = window.video_grid.time_map_for(original_path)
        if pane_tm is not None and exact_mapping is not None and not had_pending_exact:
            pane_tm._exact_offset_anchor = effective
            pane_tm._exact_drift_anchor = effective_drift
    # The spin box carries the hand correction alone. Showing the placement in
    # it would clamp at a day and then save the clamp; showing zero
    # while a restored session carried a real correction would lose it on the
    # next save.
    residual = window.user_offset(original_path, effective)
    if residual or effective_drift:
        window.sidebar.set_video_mapping(original_path, residual, effective_drift)
    window._recorded_mappings[original_path] = (residual, effective_drift)
    from avialsync.ui.sync_lifecycle import refresh_coverage, restore_adjustment

    restore_adjustment(window, original_path)
    refresh_coverage(window, original_path)
    # Frame-indexed tracking must use the measured rate; the container's
    # nominal rate can accumulate drift over the recording.
    window._video_fps[original_path] = video_metadata.measured_fps or loader.fps()
    frame_times = loader.frame_times()
    pane.set_frame_times(frame_times)
    pane.set_video_metadata(video_metadata)
    pane.set_source_bounds(bounds)
    is_vfr = video_metadata.is_vfr
    pane.set_vfr(is_vfr)
    # The pane is added asynchronously, after the current master-time seek
    # may already have run. Synchronize it now so paused media decodes its
    # first visible frame and availability reflects the active timeline.
    window.player.seek(window.clock.state.t, exact=True)
    _record_video_inspection(
        window,
        original_path,
        loader,
        is_vfr=is_vfr,
        drift_ms_per_hour=drift_ms_per_hour,
        dropped_frames=video_metadata.dropped_frames,
    )
    if frame_times is not None:
        window._video_frame_times[original_path] = frame_times
        from avialsync.ui.controllers import import_controller

        import_controller.calibrate_overlay_timing(window, original_path)
    if window._frame_indexed_sources:
        # Whatever this camera answers, and only what it answers: each pending
        # source resolves its own rate, so one waiting on a different camera
        # stays waiting.
        window._rebind_frame_indexed_sources()
    window.transport.set_status(f"Ready · loaded {source_display_name(original_path)}")


def on_video_open_error(window: MainWindow, path: str, error: str) -> None:
    """Show a source-open error without leaving a partially-created pane."""
    window.video_load_state.offsets.pop(path, None)
    window.video_load_state.drifts.pop(path, None)
    window.video_load_state.probed.pop(path, None)
    # Drop the failed file from the ordering so later files still get built.
    if path in window.video_load_state.request_order:
        window.video_load_state.request_order.remove(path)
    display = source_display_name(path)
    window.transport.set_status(f"Video failed: {display}", "error")
    # Not a modal: the rest of the session loaded and stays usable, which is
    # the point of never blocking. The raw text goes behind Show details.
    window.report_failure(
        SourceOpenError(error),
        doing=f"Could not open {display}",
    )
    window._build_next_video_pane()


def on_video_thread_finished(window: MainWindow) -> None:
    """Release one probe slot after its thread has stopped on the UI thread."""
    thread = window.sender()
    if isinstance(thread, QThread):
        window.video_load_state.active_probes.discard(thread)
        QTimer.singleShot(0, window, window._start_next_video_load)


def on_video_pane_ready(window: MainWindow) -> None:
    """Build the next pane only after this one accepts media commands."""
    window.video_load_state.pane_initializing = None
    window._build_next_video_pane()
    window._start_next_video_load()
