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

from PySide6.QtCore import QThread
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


def start_region_stats(window: MainWindow, t0: float, t1: float) -> None:
    """Calculate A/B statistics in a dedicated worker thread.

    Registered like every other job even though it reports into the readout
    rather than to the user: registration is what gives it an owner, a stall
    watchdog, and an orderly abandonment at shutdown.  Superseded requests are
    filtered by id on arrival, so several may legitimately be in flight.
    """
    if t0 >= t1:
        window.readout_panel.clear_region_stats()
        return

    from avialsync.engine.export_worker import RegionStatsWorker

    window._region_stats_request += 1
    request_id = window._region_stats_request
    worker = RegionStatsWorker(request_id, window._reader_references(), t0, t1)

    def _wire(thread: QThread) -> None:
        worker.finished.connect(window._on_region_stats_finished)
        worker.error.connect(window._on_region_stats_error)

    window._run_job(worker, label=tr("Measuring the A/B region"), configure=_wire)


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
    """Export a snapshot of a single video pane.

    Captured before the file dialog, as in :func:`export_snapshot`: the figure
    records the frame the user was looking at when they asked, not whatever the
    pane had decoded by the time they finished naming a file.
    """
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
        Path(f"snapshot_{Path(path).stem}.png"),
        tr("PNG Images (*.png)"),
    )
    if not out_path:
        return
    window._start_snapshot_export(figure, out_path)


def export_snapshot(window: MainWindow) -> None:
    """Compose the displayed cameras, 3D pose, and channel stack into one figure.

    The capture happens before the file dialog is raised, so the figure records
    the instant the user asked for rather than whatever the window drifted to
    while they picked a filename.
    """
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
        Path("snapshot.png"),
        tr("PNG Images (*.png)"),
    )
    if not path:
        return

    window._start_snapshot_export(figure, path)


def start_snapshot_export(window: MainWindow, figure: SnapshotFigure, path: Path) -> None:
    """Hand an immutable captured figure to a background composer and encoder."""
    from avialsync.engine.export_worker import SnapshotWorker

    worker = SnapshotWorker(figure, path, loaded_sources(window), window.session_runtime.path)

    def _wire(thread: QThread) -> None:
        worker.finished.connect(window._on_snapshot_finished)
        worker.error.connect(window._on_snapshot_error)

    label = tr("Exporting snapshot {name}").format(name=path.name)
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
        window, "data-slice", tr("Export Data Slice"), Path("data_export.csv"), file_filter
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

    def _wire(thread: QThread) -> None:
        worker.finished.connect(window._on_data_export_finished)
        worker.error.connect(window._on_data_export_error)

    window._run_job(
        worker,
        label=tr("Exporting data to {name}").format(name=path.name),
        configure=_wire,
    )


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

    t0 = window.transport._ab_in_t
    t1 = window.transport._ab_out_t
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
            Path("clip.mp4"),
            tr("Video files (*.mp4 *.mkv *.mov *.avi)"),
        )
        if not path:
            return
        only = window.video_grid._paths[0]
        clips = [
            (window.video_grid.media_path_for(only), *_source_range(window, only, t0, t1), path)
        ]
    else:
        out_dir = choose_folder(window, "clip", tr("Export Trimmed Video Clip"), Path.home())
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

    def _wire(thread: QThread) -> None:
        worker.finished.connect(
            on_ui_thread(
                lambda successful, total: on_video_clip_finished(
                    window, successful, total, clips[0][3]
                ),
                window,
            )
        )
        worker.error.connect(window._on_video_clip_error)

    label = (
        tr("Exporting 1 video clip")
        if len(clips) == 1
        else tr("Exporting {count} video clips").format(count=len(clips))
    )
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
    from avialsync.ui import stimulus_grid_sources as sources

    dialog, rows = sources.build_stimulus_dialog(window)
    dialog.scan_requested.connect(lambda w: _run_stimulus_dialog_worker(window, dialog, w))
    dialog.preview_requested.connect(lambda w: _run_stimulus_dialog_worker(window, dialog, w))
    dialog.request_preview()
    if dialog.exec() != QDialog.DialogCode.Accepted:
        return
    sources.remember(window, rows.choices())
    events = dialog.selected_events()
    if not events:
        return
    before, after = dialog.before_spin.value(), dialog.after_spin.value()
    if dialog.export_mode() == "clips":
        out_dir = choose_folder(window, "clip", tr("Export Event Video Clips"), Path.home())
        if out_dir:
            clips = sources.event_clips(
                window,
                rows.camera_keys(),
                events,
                before,
                after,
                out_dir,
                forbidden=loaded_sources(window),
            )
            if clips:
                start_video_clip_export(window, clips)
        return
    videos = tuple(rows.picture_rows())
    if not videos:
        return
    destination = choose_file(
        window,
        "stimulus-grid",
        tr("Export Stimulus Grid"),
        Path("stimulus_grid.mp4"),
        tr("MP4 Video (*.mp4)"),
    )
    if not destination:
        return
    channel = dialog.channel_option()
    bands = rows.bands(
        channel.reference if channel is not None else None,
        dialog.threshold_spin.value() if channel is not None else None,
    )
    start_stimulus_grid_export(
        window,
        videos,
        events,
        before,
        after,
        dialog.fps_spin.value(),
        _mp4_output_path(str(destination)),
        sources.grid_labels(),
        bands=tuple(bands),
        playback_speed=dialog.playback_speed(),
        high_detail=dialog.high_detail(),
    )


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

    def _wire(_thread: QThread) -> None:
        worker.finished.connect(window._on_stimulus_grid_export_finished)
        worker.error.connect(window._on_stimulus_grid_export_error)

    label = tr("Exporting stimulus grid to {path}").format(path=destination)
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
