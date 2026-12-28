"""Snapshot, data-slice, video-clip, stimulus-grid, and A/B region-statistics export.

Every job hands immutable captures or worker-safe reader references to a
background thread via ``window._run_job``, announces completions through
``window.notifications``, and routes failures through ``window.report_failure``
so raw worker diagnostics stay behind "Show details".
"""

from __future__ import annotations

import importlib.util
import logging
from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import QThread, QTimer
from PySide6.QtWidgets import QDialog

from avialsync.core.errors import ExportError
from avialsync.engine.export_worker import ReaderReference
from avialsync.engine.snapshot import SnapshotFigure
from avialsync.engine.stimulus_grid_export import GridBand, GridLabels, GridSignal
from avialsync.engine.stimulus_grid_layout import GridRow
from avialsync.engine.stimulus_grid_worker import (
    StimulusEventScanWorker,
    StimulusGridExportWorker,
    StimulusTimelineWorker,
)
from avialsync.ui.clip_naming import planned_trim_clips
from avialsync.ui.controllers.artifact_write_controller import loaded_sources, show_exported
from avialsync.ui.export_activity import bind_export_activity, default_export_path
from avialsync.ui.export_destinations import choose_file, choose_folder
from avialsync.ui.i18n import tr
from avialsync.ui.job_manager import on_ui_thread
from avialsync.ui.snapshot_capture import capture_figure, capture_pane_figure

if TYPE_CHECKING:
    from avialsync.ui.main_window import MainWindow
    from avialsync.ui.stimulus_grid_dialog import StimulusGridDialog

logger = logging.getLogger(__name__)


def reader_references(window: MainWindow) -> list[ReaderReference]:
    """Return worker-safe references for the currently visible data channels."""
    return [ReaderReference.from_reader(channel.reader) for channel in window.plot_pane.channels]


# ── A/B region statistics ────────────────────────────────────────────


#: Pin drags and transport/plot A–B mirroring deliver several edits per
#: gesture; only the last one is measured, after the gesture settles.
_REGION_STATS_COALESCE_MS = 90


class _RegionStatsTimer(QTimer):
    """Single-shot window-owned timer carrying the newest pending A/B request."""

    def __init__(self, window: MainWindow) -> None:
        super().__init__(window)
        self.setObjectName("region_stats_coalesce")
        self.setSingleShot(True)
        self.setInterval(_REGION_STATS_COALESCE_MS)
        self.pending: tuple[int, float, float] | None = None


def _region_stats_timer(window: MainWindow) -> _RegionStatsTimer:
    timer = window.findChild(_RegionStatsTimer, "region_stats_coalesce")
    if timer is None:
        timer = _RegionStatsTimer(window)
        timer.timeout.connect(lambda: _launch_region_stats(window, timer))
    return timer


def _launch_region_stats(window: MainWindow, timer: _RegionStatsTimer) -> None:
    """Start one worker for the newest request, over the rows Values can show."""
    pending, timer.pending = timer.pending, None
    if pending is None or not window.isVisible():
        # A window closed inside the coalescing interval has already shut its
        # jobs down; starting one now would leave a thread running at exit.
        return
    request_id, t0, t1 = pending
    from avialsync.engine.export_worker import RegionStatsWorker
    from avialsync.ui.readout_panel import _MAX_WIDGET_ROWS

    # Values mounts at most _MAX_WIDGET_ROWS stats rows, from visible channels.
    # Reading every hidden ROI as well only contends with the UI thread.
    shown = [ch.reader for ch in window.plot_pane.channels if ch.visible][:_MAX_WIDGET_ROWS]
    if not shown:
        window.readout_panel.clear_region_stats()
        return
    refs = [ReaderReference.from_reader(reader) for reader in shown]
    worker = RegionStatsWorker(request_id, refs, t0, t1)

    def _wire(_thread: QThread) -> None:
        worker.finished.connect(window._on_region_stats_finished)
        worker.error.connect(window._on_region_stats_error)

    window._run_job(
        worker, label=tr("Measuring the A/B region"), configure=_wire, announce_after_s=0.5
    )


def start_region_stats(window: MainWindow, t0: float, t1: float) -> None:
    """Calculate A/B statistics in a registered worker once the edit settles.

    Registered like every other job even though it reports into the readout:
    registration gives it an owner, a stall watchdog, and orderly abandonment
    at shutdown. Superseded requests are filtered by id on arrival.
    """
    timer = _region_stats_timer(window)
    window._region_stats_request += 1
    if t0 >= t1:
        timer.stop()
        timer.pending = None
        window.readout_panel.clear_region_stats()
        return
    timer.pending = (window._region_stats_request, t0, t1)
    timer.start()


def on_region_stats_finished(window: MainWindow, request_id: int, stats: object) -> None:
    """Display only the newest completed region-statistics request."""
    if request_id != window._region_stats_request:
        return
    if isinstance(stats, list):
        window.readout_panel.display_region_stats(stats)


def on_region_stats_error(window: MainWindow, request_id: int, error: str) -> None:
    """Keep stale or failed background requests out of the readout."""
    if request_id == window._region_stats_request:
        logger.warning("Could not calculate A/B region statistics: %s", error)
        window.readout_panel.clear_region_stats()


# ── Snapshot ─────────────────────────────────────────────────────────


def export_snapshot_for_pane(window: MainWindow, path: str) -> None:
    """Export a snapshot of a single video pane, captured before the file dialog."""
    try:
        idx = window.video_grid._paths.index(path)
    except ValueError:
        return
    pane = window.video_grid.panes[idx]
    figure = capture_pane_figure(window, pane, Path(path).name)
    if figure.is_empty:
        window.notifications.show_warning(
            tr("There is nothing to snapshot in {name} yet.").format(name=Path(path).name)
        )
        return
    out_path = choose_file(
        window,
        "snapshot",
        tr("Snapshot — {name}").format(name=Path(path).name),
        default_export_path(window, f"snapshot_{Path(path).stem}.png"),
        tr("PNG Images (*.png)"),
    )
    if not out_path:
        return
    window._start_snapshot_export(figure, out_path)


def export_snapshot(window: MainWindow) -> None:
    """Compose the displayed cameras, 3D pose, and channel stack into one figure."""
    figure = capture_figure(window)
    if figure.is_empty:
        window.notifications.show_warning(
            tr("There is nothing to snapshot: load a video or a data file first.")
        )
        return
    path = choose_file(
        window,
        "snapshot",
        tr("Export Snapshot"),
        default_export_path(window, "snapshot.png"),
        tr("PNG Images (*.png)"),
    )
    if not path:
        return
    window._start_snapshot_export(figure, path)


def start_snapshot_export(window: MainWindow, figure: SnapshotFigure, path: Path) -> None:
    """Hand an immutable captured figure to a background composer and encoder."""
    from avialsync.engine.export_worker import SnapshotWorker

    worker = SnapshotWorker(figure, path, loaded_sources(window), window.session_runtime.path)
    label = tr("Exporting snapshot {name}").format(name=path.name)

    def _wire(thread: QThread) -> None:
        del thread
        worker.finished.connect(window._on_snapshot_finished)
        worker.error.connect(window._on_snapshot_error)
        bind_export_activity(window, worker, label)

    window._run_job(worker, label=label, configure=_wire)


def on_snapshot_finished(window: MainWindow, path: str) -> None:
    """Report background snapshot completion on the UI thread."""
    show_exported(window, tr("Snapshot saved: {name}").format(name=Path(path).name), Path(path))


def on_snapshot_error(window: MainWindow, error: str) -> None:
    """Report background snapshot failure on the UI thread."""
    window.report_failure(ExportError(error), doing=tr("The snapshot could not be saved"))


# ── Data slice ───────────────────────────────────────────────────────


def parquet_available() -> bool:
    """Return whether pyarrow is installed for Parquet slice export."""
    try:
        return importlib.util.find_spec("pyarrow") is not None
    except (ImportError, ValueError):
        return False


def export_data_slice(window: MainWindow) -> None:
    if not window.plot_pane.channels:
        window.notifications.show_warning(tr("Load sensor data before exporting a data slice."))
        return
    t0, t1 = window.clock.state.bounds
    if window.player._ab_in is not None and window.player._ab_out is not None:
        t0 = min(window.player._ab_in, window.player._ab_out)
        t1 = max(window.player._ab_in, window.player._ab_out)
    has_parquet = parquet_available()
    file_filter = (
        tr("CSV files (*.csv);;Parquet files (*.parquet)")
        if has_parquet
        else tr("CSV files (*.csv)")
    )
    path = choose_file(
        window,
        "data-slice",
        tr("Export Data Slice"),
        default_export_path(window, "data_export.csv"),
        file_filter,
    )
    if not path:
        return
    if path.suffix.lower() == ".parquet" and not has_parquet:
        err = ExportError(tr("Parquet export requires pyarrow; choose a .csv filename instead."))
        window.report_failure(err, doing=tr("The data slice could not be written"))
        return
    window._start_data_export(t0, t1, path)


def start_data_export(window: MainWindow, t0: float, t1: float, path: Path) -> None:
    """Write a cached data slice on a worker thread."""
    from avialsync.engine.export_worker import DataExportWorker

    worker = DataExportWorker(
        window._reader_references(),
        t0,
        t1,
        path,
        window.session_runtime.path,
        alignment_evidence=window.accepted_alignment_records(),
    )
    label = tr("Exporting data to {name}").format(name=path.name)

    def _wire(thread: QThread) -> None:
        del thread
        worker.finished.connect(window._on_data_export_finished)
        worker.error.connect(window._on_data_export_error)
        bind_export_activity(window, worker, label)

    window._run_job(worker, label=label, configure=_wire)


def on_data_export_finished(window: MainWindow, path: str) -> None:
    """Report a completed data export on the UI thread."""
    show_exported(window, tr("Data exported to {name}").format(name=Path(path).name), Path(path))


def on_data_export_error(window: MainWindow, error: str) -> None:
    """Show a worker-side export failure on the UI thread."""
    window.report_failure(ExportError(error), doing=tr("The data slice could not be written"))


# ── Video clip ───────────────────────────────────────────────────────


def _source_range(window: MainWindow, path: str, t0: float, t1: float) -> tuple[float, float]:
    """The master-time A/B loop on this camera's own clock, which a trim cuts by."""
    mapping = window.video_grid.time_map_for(path)
    if mapping is None:
        return t0, t1
    return mapping.to_source(t0), mapping.to_source(t1)


def export_video_clip(window: MainWindow) -> None:
    """Export a trimmed video clip for all loaded videos based on A/B loop."""
    if not window.video_grid._paths:
        window.notifications.show_warning(tr("Load a video before exporting a clip."))
        return
    t0, t1 = window.transport._ab_in_t, window.transport._ab_out_t
    if t0 is None or t1 is None:
        window.notifications.show_warning(
            tr("Set an A/B loop first — the [ and ] buttons mark where a clip starts and ends.")
        )
        return
    if t0 > t1:
        t0, t1 = t1, t0

    if len(window.video_grid._paths) == 1:
        path = choose_file(
            window,
            "clip",
            tr("Export Trimmed Video Clip"),
            default_export_path(window, "clip.mp4"),
            tr("Video files (*.mp4 *.mkv *.mov *.avi)"),
        )
        if not path:
            return
        only = window.video_grid._paths[0]
        clips = [
            (window.video_grid.media_path_for(only), *_source_range(window, only, t0, t1), path)
        ]
    else:
        out_dir = choose_folder(
            window, "clip", tr("Export Trimmed Video Clip"), default_export_path(window, "").parent
        )
        if not out_dir:
            return
        clips = planned_trim_clips(
            list(window.video_grid.pane_paths()),
            window.video_grid.media_path_for,
            lambda orig: _source_range(window, orig, t0, t1),
            out_dir,
            loaded_sources(window),
        )
    window._start_video_clip_export(clips)


def start_video_clip_export(
    window: MainWindow, clips: list[tuple[str, float, float, Path]]
) -> None:
    """Run ffmpeg trim work in a worker thread."""
    from avialsync.engine.export_worker import VideoClipWorker

    worker = VideoClipWorker(clips, loaded_sources(window))
    label = (
        tr("Exporting 1 video clip")
        if len(clips) == 1
        else tr("Exporting {count} video clips").format(count=len(clips))
    )

    def _wire(thread: QThread) -> None:
        del thread
        worker.finished.connect(
            on_ui_thread(
                lambda successful, total: on_video_clip_finished(
                    window, successful, total, clips[0][3]
                ),
                window,
            )
        )
        worker.error.connect(window._on_video_clip_error)
        bind_export_activity(window, worker, label)

    window._run_job(worker, label=label, configure=_wire)


def on_video_clip_finished(
    window: MainWindow, successful: int, total: int, path: Path | None = None
) -> None:
    """Show ffmpeg trim results once all worker jobs finish."""
    if successful == total:
        message = tr("Exported {count} clips.").format(count=successful)
        if path is not None:
            show_exported(window, message, path)
        else:
            window.notifications.show_success(message)
    else:
        window.notifications.show_warning(
            tr("Exported {done} of {total} clips.").format(done=successful, total=total)
        )


def on_video_clip_error(window: MainWindow, error: str) -> None:
    """Show an ffmpeg worker failure on the UI thread."""
    window.report_failure(ExportError(error), doing=tr("The clip could not be exported"))


# ── Stimulus-aligned camera grid ─────────────────────────────────────


def _run_stimulus_dialog_worker(
    window: MainWindow,
    dialog: StimulusGridDialog,
    worker: StimulusEventScanWorker | StimulusTimelineWorker,
) -> None:
    is_timeline = isinstance(worker, StimulusTimelineWorker)
    label = tr("Preparing stimulus timeline") if is_timeline else tr("Finding stimulus events")

    def _wire(_thread: QThread) -> None:
        if isinstance(worker, StimulusTimelineWorker):
            worker.finished.connect(dialog.set_preview)
            worker.error.connect(dialog.set_preview_error)
        else:
            worker.finished.connect(dialog.set_events)
            worker.error.connect(dialog.set_scan_error)
            worker.cancelled.connect(dialog.set_scan_cancelled)

    window._run_job(worker, label=label, configure=_wire)


def export_stimulus_grid(window: MainWindow) -> None:
    """Choose sensor or TTL events and export an aligned comparison grid or per-event clips."""
    from avialsync.ui import annotation_grid_export
    from avialsync.ui import stimulus_grid_sources as sources

    dialog, rows = sources.build_stimulus_dialog(window)
    try:
        dialog.scan_requested.connect(lambda w: _run_stimulus_dialog_worker(window, dialog, w))
        dialog.preview_requested.connect(lambda w: _run_stimulus_dialog_worker(window, dialog, w))
        dialog.request_preview()
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        annotation_grid_export.run_selected_grid_export(window, dialog, rows)
    finally:
        dialog.deleteLater()


def start_stimulus_grid_export(
    window: MainWindow,
    videos: tuple[GridRow, ...],
    events: tuple[float, ...],
    before: float,
    after: float,
    fps: int,
    destination: Path,
    labels: GridLabels,
    *,
    signal: GridSignal | None = None,
    bands: tuple[GridBand, ...] = (),
    playback_speed: float = 1.0,
    high_detail: bool = False,
) -> None:
    """Run grid decoding and encoding as a named, cancellable job."""
    worker = StimulusGridExportWorker(
        videos,
        events,
        before,
        after,
        destination,
        fps,
        labels,
        signal,
        playback_speed,
        high_detail,
        bands,
        loaded_sources(window),
    )

    label = tr("Exporting stimulus grid to {path}").format(path=destination)

    def _wire(_thread: QThread) -> None:
        worker.finished.connect(window._on_stimulus_grid_export_finished)
        worker.error.connect(window._on_stimulus_grid_export_error)
        bind_export_activity(window, worker, label)

    window._run_job(worker, label=label, configure=_wire)


def _mp4_output_path(value: str) -> Path:
    """Return a selected grid destination with the required MP4 suffix."""
    path = Path(value)
    return path if path.suffix.lower() == ".mp4" else path.with_suffix(".mp4")


def on_stimulus_grid_export_finished(window: MainWindow, path: str, replaced: bool) -> None:
    """Report the completed comparison video through the notification strip."""
    output_path = str(Path(path).resolve())
    if replaced:
        show_exported(
            window,
            tr("Replaced stimulus grid at {path}. Reopen the video to see the new export.").format(
                path=output_path
            ),
            Path(path),
        )
    else:
        show_exported(
            window, tr("Stimulus grid exported to {path}").format(path=output_path), Path(path)
        )


def on_stimulus_grid_export_error(window: MainWindow, error: str) -> None:
    """Present a failed comparison export with its recovery details available."""
    window.report_failure(ExportError(error), doing=tr("The stimulus grid could not be exported"))
