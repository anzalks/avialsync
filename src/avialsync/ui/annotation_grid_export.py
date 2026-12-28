"""Annotation-focused comparison grid, per-event clips, and aligned frame PNG export."""

from __future__ import annotations

from collections.abc import Iterable
from contextlib import ExitStack
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import QObject, QThread, Signal, Slot
from PySide6.QtWidgets import QDialog

from avialsync.core.errors import ExportError
from avialsync.engine.blinker_render import GridBlinker, open_blinker_readers
from avialsync.engine.changes_export_worker import _save_png
from avialsync.engine.pyav_reader import PyAVReader
from avialsync.engine.stimulus_grid_export import _reader_bounds, plan_grid
from avialsync.engine.stimulus_grid_imaging import GridImaging, ImagingRow
from avialsync.engine.stimulus_grid_layout import GridLabels, GridRow, GridVideo
from avialsync.engine.stimulus_grid_render import RowReader, _image_to_rgb, _render_frame
from avialsync.ui import stimulus_blinker
from avialsync.ui.clip_naming import non_overwriting_path
from avialsync.ui.controllers.artifact_write_controller import loaded_sources, show_exported
from avialsync.ui.export_activity import bind_export_activity, default_export_path
from avialsync.ui.export_destinations import choose_file, choose_folder, default_recording_folder
from avialsync.ui.i18n import tr
from avialsync.ui.job_manager import on_ui_thread

if TYPE_CHECKING:
    from avialsync.ui.main_window import MainWindow
    from avialsync.ui.stimulus_grid_dialog import StimulusGridDialog
    from avialsync.ui.stimulus_grid_rows import GridRowsPanel


class AnnotatedFramesExportWorker(QObject):
    """Render one aligned multi-camera/imaging PNG per selected annotation/event timestamp."""

    finished = Signal(int, str)  # count, folder
    error = Signal(str)
    cancelled = Signal()
    progress = Signal(int)

    def __init__(
        self,
        videos: tuple[GridRow, ...],
        events: tuple[float, ...],
        out_dir: Path,
        labels: GridLabels,
        *,
        high_detail: bool = False,
        forbidden: Iterable[Path] = (),
        title_template: str = "Annotated frame #{index} · {time:.3f} s",
        current_template: str = "Master time: {time:.3f} s",
    ) -> None:
        super().__init__()
        self._videos = videos
        self._events = events
        self._out_dir = out_dir
        self._labels = labels
        self._high_detail = high_detail
        self._forbidden = tuple(forbidden)
        self._title_template = title_template
        self._current_template = current_template
        self._cancelled = False

    def cancel(self) -> None:
        self._cancelled = True

    @Slot()
    def run(self) -> None:
        if self._cancelled:
            self.cancelled.emit()
            return
        try:
            self._out_dir.mkdir(parents=True, exist_ok=True)
            reserved: set[Path] = set()
            written = 0
            with ExitStack() as stack:
                readers: dict[int, RowReader] = {}
                aspects: list[float] = []
                for idx, row in enumerate(self._videos):
                    if self._cancelled:
                        self.cancelled.emit()
                        return
                    if isinstance(row, GridImaging):
                        img_row = ImagingRow(row)
                        stack.callback(img_row.close)
                        readers[idx] = img_row
                        aspects.append(row.aspect_ratio)
                    else:
                        reader = stack.enter_context(PyAVReader(row.path, max_cached_frames=2))
                        codec = reader.stream.codec_context
                        aspects.append(
                            codec.width / codec.height
                            if codec.width > 0 and codec.height > 0
                            else 16 / 9
                        )
                        readers[idx] = (reader, row.time_map, _reader_bounds(reader, row.time_map))

                layout = plan_grid(
                    len(self._videos),
                    1,
                    0.0,
                    0.1,
                    high_detail=self._high_detail,
                    cell_aspect_ratios=aspects,
                )
                blinker_readers = open_blinker_readers(self._videos, stack)
                total = max(1, len(self._events))
                for ev_idx, ev_time in enumerate(self._events, start=1):
                    if self._cancelled:
                        self.cancelled.emit()
                        return
                    frame_labels = GridLabels(
                        title=self._title_template.format(index=ev_idx, time=ev_time),
                        event=self._labels.event,
                        no_footage=self._labels.no_footage,
                        ruler=self._labels.ruler,
                        current=self._current_template.format(time=ev_time),
                        no_signal=self._labels.no_signal,
                        frame=self._labels.frame,
                        no_imaging=self._labels.no_imaging,
                        band=self._labels.band,
                    )
                    image = _render_frame(
                        self._videos,
                        (ev_time,),
                        readers,
                        layout,
                        0.0,
                        0.0,
                        0.1,
                        frame_labels,
                        blinker_readers=blinker_readers,
                    )
                    stamp = f"{ev_time:.3f}".replace("-", "neg").replace(".", "_")
                    candidate = self._out_dir / f"annotation_{ev_idx:03d}_{stamp}s.png"
                    dest = non_overwriting_path(candidate, reserved, self._forbidden)
                    if not _save_png(_image_to_rgb(image), dest):
                        raise ExportError(f"Could not write {dest.name}")
                    written += 1
                    self.progress.emit(round(100 * ev_idx / total))
            self.finished.emit(written, str(self._out_dir))
        except Exception as exc:
            self.error.emit(str(exc))


def start_annotated_frames_export(
    window: MainWindow,
    videos: tuple[GridRow, ...],
    events: tuple[float, ...],
    out_dir: Path,
    labels: GridLabels,
    *,
    high_detail: bool = False,
) -> None:
    """Launch ``AnnotatedFramesExportWorker`` through ``window._run_job``."""
    worker = AnnotatedFramesExportWorker(
        videos,
        events,
        out_dir,
        labels,
        high_detail=high_detail,
        forbidden=loaded_sources(window),
        title_template=tr("Annotated frame #{index} · {time:.3f} s"),
        current_template=tr("Master time: {time:.3f} s"),
    )
    job_label = tr("Exporting {count} annotated frame image(s)").format(count=len(events))

    def _wire(_thread: QThread) -> None:
        worker.finished.connect(
            on_ui_thread(
                lambda count, folder: show_exported(
                    window,
                    tr("Exported {count} annotated frame image(s) to {folder}.").format(
                        count=count, folder=Path(folder).name
                    ),
                    Path(folder),
                ),
                window,
            )
        )
        worker.error.connect(
            on_ui_thread(
                lambda err: window.report_failure(
                    ExportError(err),
                    doing=tr("Annotated frame images could not be exported"),
                ),
                window,
            )
        )
        worker.cancelled.connect(
            on_ui_thread(
                lambda: window.transport.set_status(tr("Annotated frame export cancelled")),
                window,
            )
        )
        bind_export_activity(window, worker, job_label)

    window._run_job(
        worker,
        label=job_label,
        configure=_wire,
    )


def run_selected_grid_export(
    window: MainWindow,
    dialog: StimulusGridDialog,
    rows: GridRowsPanel,
    *,
    kind_key: str = "stimulus-grid",
    default_filename: str = "stimulus_grid.mp4",
    dialog_title: str = "",
) -> None:
    """Execute the accepted Stimulus / Annotation Grid dialog in grid, clips, or frames mode."""
    from avialsync.ui import stimulus_grid_sources as sources
    from avialsync.ui.controllers import export_controller

    sources.remember(window, rows.choices())
    events = dialog.selected_events()
    if not events:
        return
    mode = dialog.export_mode()
    before, after = dialog.before_spin.value(), dialog.after_spin.value()
    rec_folder = default_recording_folder(window)
    if mode == "clips":
        out_dir = choose_folder(window, "clip", tr("Export Event Video Clips"), rec_folder)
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
                export_controller.start_video_clip_export(window, clips)
        return
    videos = tuple(rows.picture_rows())
    if not videos:
        return
    channel = dialog.channel_option()
    if channel is not None:
        fallback = GridBlinker(
            reference=channel.reference,
            color=stimulus_blinker.channel_rgb_for_reference(window, channel.reference),
            threshold=dialog.threshold_spin.value(),
            active_low=dialog.falling_edge(),
        )
        videos = tuple(
            replace(row, blinkers=(fallback,))
            if isinstance(row, GridVideo) and row.blinker_enabled and not row.blinkers
            else row
            for row in videos
        )
    is_annotation = kind_key == "annotation-grid"
    if mode == "frames":
        out_dir = choose_folder(
            window,
            kind_key,
            tr("Export Annotated Frame Images"),
            rec_folder,
        )
        if out_dir:
            start_annotated_frames_export(
                window,
                videos,
                events,
                out_dir,
                sources.grid_labels(annotation=is_annotation),
                high_detail=dialog.high_detail(),
            )
        return
    destination = choose_file(
        window,
        kind_key,
        dialog_title or tr("Export Stimulus Grid"),
        default_export_path(window, default_filename),
        tr("MP4 Video (*.mp4)"),
    )
    if not destination:
        return
    bands = rows.bands(
        channel.reference if channel is not None else None,
        dialog.threshold_spin.value() if channel is not None else None,
    )
    export_controller.start_stimulus_grid_export(
        window,
        videos,
        events,
        before,
        after,
        dialog.fps_spin.value(),
        export_controller._mp4_output_path(str(destination)),
        sources.grid_labels(annotation=kind_key == "annotation-grid"),
        bands=tuple(bands),
        playback_speed=dialog.playback_speed(),
        high_detail=dialog.high_detail(),
    )


def export_annotation_grid(window: MainWindow) -> None:
    """Open the grid/clip/frame export dialog pre-focused on annotations and flags."""
    from avialsync.ui import stimulus_grid_sources as sources
    from avialsync.ui.controllers import export_controller

    dialog, rows = sources.build_stimulus_dialog(window)
    dialog.select_annotation_source()
    dialog.scan_requested.connect(
        lambda w: export_controller._run_stimulus_dialog_worker(window, dialog, w)
    )
    dialog.preview_requested.connect(
        lambda w: export_controller._run_stimulus_dialog_worker(window, dialog, w)
    )
    dialog.request_preview()
    if dialog.exec() != QDialog.DialogCode.Accepted:
        return
    run_selected_grid_export(
        window,
        dialog,
        rows,
        kind_key="annotation-grid",
        default_filename="annotation_grid.mp4",
        dialog_title=tr("Export Annotation Grid"),
    )
