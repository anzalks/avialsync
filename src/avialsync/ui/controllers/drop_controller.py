"""Drag-and-drop intake and capability-resolved import routing.

Everything a dropped path goes through before it becomes a normal load: the Qt
drag/drop overrides, the background scan that classifies what was dropped, and
the routing of each resolved candidate to the video or time-series path.
``MainWindow.open_path`` enters here too, so ``avialsync open <path>`` and a
drop cannot drift apart.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import QThread
from PySide6.QtGui import QDragEnterEvent, QDropEvent

from avialsync.core.errors import FileUnreadableError
from avialsync.core.source import (
    ImagingSource,
    SessionItem,
    SessionLayout,
    TimeSeriesSource,
    VideoSource,
)
from avialsync.ui.controllers import wheel_rotation
from avialsync.ui.job_manager import on_ui_thread
from avialsync.ui.time_format import TimeDisplayMode

if TYPE_CHECKING:
    from avialsync.ui.main_window import MainWindow

logger = logging.getLogger(__name__)


def drag_enter(window: MainWindow, event: QDragEnterEvent) -> None:
    if event.mimeData().hasUrls():
        event.acceptProposedAction()


def drop_event(window: MainWindow, event: QDropEvent) -> None:
    if not event.mimeData().hasUrls():
        event.ignore()
        return
    event.acceptProposedAction()

    paths = [Path(url.toLocalFile()) for url in event.mimeData().urls()]
    paths = [p for p in paths if p.exists()]

    if not paths:
        return

    window._start_drop_scan(paths)


def loaded_items(window: MainWindow) -> list[SessionItem]:
    """What is open now, each source's zero as a Unix time, for a drop to land against.

    Read from where each source sits on the timeline rather than from where
    its session declared it, so a hand-corrected placement is what a later
    drop lines up with. Empty without a wall-clock session zero.
    """
    from avialsync.loaders.video_standard import VideoStandardLoader

    zero = window.session_runtime.start_time
    if not zero:
        return []
    items: list[SessionItem] = []
    for source_id in window.imaging_pane.source_paths():
        loader, config, mapping = window.imaging_pane.source_config(source_id)
        # t_source = t_master + offset: the stack's zero is at master -offset.
        items.append(
            SessionItem(Path(source_id), loader, config, source_epoch=zero - mapping.offset)
        )
    for path, (start, _end) in window.video_master_spans().items():
        items.append(SessionItem(Path(path), VideoStandardLoader, source_epoch=zero + start))
    return items


def start_drop_scan(window: MainWindow, paths: list[Path]) -> None:
    """Launch background scanning for dropped paths."""
    from avialsync.engine.drop_worker import DropScanWorker

    window.transport.set_status("Scanning files…")
    from avialsync.ui.controllers.plugin_controller import publish_plugin_settings

    publish_plugin_settings(window.registry)
    worker = DropScanWorker(paths, window.registry, loaded_items(window))

    # Wired through `configure`, which runs before the thread starts. Connecting
    # after `_run_job` returns is a race: the thread is already running, and a
    # scan of one small file can finish before the main thread gets here, so
    # `finished` is emitted with no receiver and the drop is silently a no-op.
    def _wire(thread: QThread) -> None:
        worker.finished.connect(window._on_drop_scan_finished)
        worker.session_found.connect(window._on_drop_session_found)
        worker.error.connect(window._on_drop_scan_error)
        worker.cancelled.connect(on_ui_thread(lambda: window.transport.set_status(""), window))

        worker.finished.connect(thread.quit)
        worker.error.connect(thread.quit)
        worker.cancelled.connect(thread.quit)
        # No `worker.deleteLater` here: these signals are emitted in the
        # worker thread, where the worker also lives, so the connection is
        # direct and ~QObject runs inside that thread — severing connections
        # while holding one of Qt's pooled signal/slot mutexes and then
        # taking the GIL for PySide's disconnectNotify, which deadlocks a UI
        # thread holding the GIL and waiting on a colliding mutex.
        # The owning registry drops its reference on the UI thread instead.

    window._run_job(worker, configure=_wire)


def on_drop_session_found(window: MainWindow, path: str) -> None:
    """Handle a .avv file found during drop scanning."""
    window._start_session_load(Path(path))


def on_drop_scan_error(window: MainWindow, error_msg: str) -> None:
    window.transport.set_status("")
    window.report_failure(
        FileUnreadableError(error_msg), doing="Those dropped files could not be scanned"
    )


def _adopt_declared_evidence(window: MainWindow, layout: SessionLayout) -> None:
    """What the session recorded about itself: a partner to find, and its trials.

    Trials are kept visible on the session timeline as a Data Streams lane and a
    boundary on every plot. Only a layout that declares them sets them; an
    ordinary file dropped into the session leaves an experiment's trials alone.
    """
    _remember_pairing(window, layout)
    if layout.segments:
        window.show_trial_segments(layout.segments)


def _remember_pairing(window: MainWindow, layout: SessionLayout) -> None:
    """Keep the plugin's offer to find this recording's partner, while it is open.

    New cameras without one replace an earlier offer: the partner belonged to
    the recording those cameras replaced.
    """
    if layout.pairing is not None:
        window.session_runtime.pairing = layout.pairing
        window.session_runtime.pending_pair = None
    elif any(item.kind == "video" for item in layout.items):
        window.session_runtime.pairing = None
        window.session_runtime.pending_pair = None


def _adopt_skeleton_and_rig(window: MainWindow, layout: SessionLayout) -> None:
    """Adopt declared pose bones and rotary prop configuration from *layout*."""
    # Set unconditionally, including to nothing: a session that declares no
    # skeleton must not inherit the previous one's bones, and an empty list is
    # what hands the 3D view over to its own detection.
    skeleton = list(layout.skeleton or [])
    window.tracking_3d_pane.set_skeleton(skeleton)
    if hasattr(window.video_grid, "set_skeleton_2d"):
        window.video_grid.set_skeleton_2d(skeleton)
    window.session_runtime.camera_corrections = layout.camera_corrections
    wheel_rotation.adopt_rig(window, layout.rotary)


def apply_session_layout(window: MainWindow, layout: object) -> None:
    """Adopt the settings a session plugin reported for the folder it laid out.

    Format-neutral properties may be declared by any session. An ordinary file
    drop carries an empty layout and leaves the current time mode unchanged.

    Typed ``object`` and checked, because it arrives over a Qt signal declared
    ``Signal(list, object)`` — Qt cannot enforce the payload type, so anything
    still connected from an older build would otherwise crash the drop handler
    rather than be ignored.
    """
    if not isinstance(layout, SessionLayout):
        return
    _adopt_declared_evidence(window, layout)

    window.session_runtime.camera_fps = layout.camera_fps
    window.session_runtime.anchor_epoch = layout.anchor_epoch
    # A session knows what each item is; a dialog or lane can only re-derive a
    # name from the path. Keyed by path: candidate tuples are unpacked by arity.
    window.session_runtime.item_labels = {
        str(item.path): item.label for item in layout.items if item.label
    }
    window.session_runtime.item_kinds = {
        str(item.path): item.kind for item in layout.items if item.kind
    }
    window.transport.overview.set_source_labels(window.session_runtime.item_labels)
    # Which items share one Data Streams lane is the session's call for the same
    # reason: seven files extracted from three videos cover one span, and only
    # the thing that laid them out knows that they do.
    window.session_runtime.coverage_groups = {
        str(item.path): item.coverage_group for item in layout.items if item.coverage_group
    }
    # What instant each file's timestamps count from. The session is the only
    # thing that knows -- a camera counts from its own first frame, a MATLAB
    # log from midnight -- and declaring it is what lets every one of them be
    # placed on one clock without anybody typing an offset.
    window.timebase.declared_epochs = {
        str(item.path): float(item.source_epoch)
        for item in layout.items
        if item.source_epoch is not None
    }

    # The session sees every item at once, so it -- not whichever probe happens
    # to finish first -- declares where master zero is. Through
    # `adopt_session_start`, because that is the one authority for the session
    # zero: this used to write `transport.set_t_epoch` directly and leave
    # `_session_start_time` at 0.0, so the clock read correct wall time while
    # the placement machinery believed the session had no wall clock at all and
    # left every AOL source to carry its own 34526 s by hand.
    declared = layout.session_epoch or layout.anchor_epoch
    if declared > 0.0:
        window.adopt_session_start(declared)
    if layout.anchor_epoch > 0.0:
        # Wall clock only from a real UTC instant; a zone-less clock (Vicon) only places.
        window._set_time_mode(TimeDisplayMode.UTC)

    _adopt_skeleton_and_rig(window, layout)

    # A scan that left something out has to say so on screen.  The log already
    # holds the detail; what belongs here is the fact that the session in front
    # of the user is not everything the folder contained.
    if layout.warnings:
        first = layout.warnings[0]
        more = len(layout.warnings) - 1
        window.transport.set_status(
            first + (f" (and {more} more)" if more else ""), severity="warning"
        )


def on_drop_scan_finished(
    window: MainWindow,
    candidates: list[tuple[Path, type | None, dict | None]],
    layout: object = None,
) -> None:
    window.transport.set_status("")

    apply_session_layout(window, layout)

    if not candidates:
        return

    window._process_drop_candidates(candidates)


def route_import_candidate(
    window: MainWindow,
    path: Path,
    loader_cls: type[TimeSeriesSource | VideoSource | ImagingSource],
    config: dict | None = None,
) -> None:
    """Route one capability-resolved source through its normal loader path."""
    if loader_cls is None:
        logger.warning("Ignoring import candidate with no loader: %s", path)
        return
    config = config or {}
    if issubclass(loader_cls, VideoSource):
        offset = config.get("offset", 0.0)
        if "offset" in config:
            config = dict(config)
            del config["offset"]
        window._load_video(path, offset=offset, config=config)
    elif issubclass(loader_cls, ImagingSource):
        window.load_imaging(path, loader_cls, config)
    else:
        window._start_data_import(path, loader_cls, pre_config=config)


def process_drop_candidates(
    window: MainWindow, candidates: list[tuple[Path, type | None, dict | None]]
) -> None:
    """Present the batch import dialog and route accepted items."""
    from PySide6.QtWidgets import QDialog

    from avialsync.ui.batch_import_dialog import BatchImportDialog
    from avialsync.ui.controllers import window_shortcuts

    dialog = BatchImportDialog(
        candidates,
        window,
        labels=window.session_runtime.item_labels,
        kinds=window.session_runtime.item_kinds,
        video_paths=window.video_grid.pane_paths(),
        # Already discovered by the drop worker: a fresh registry here imported
        # every loader on the UI thread, about 0.4 s on the first drop.
        registry=window.registry,
    )
    try:
        accepted = dialog.exec() == QDialog.DialogCode.Accepted
        selections = dialog.get_selections() if accepted else []
    finally:
        dialog.deleteLater()
        window_shortcuts.restore_workspace_focus(window)
    if accepted:
        window.video_grid.begin_batch_add()
        try:
            for path, loader_cls, config in selections:
                window._route_import_candidate(path, loader_cls, config)
        finally:
            window.video_grid.end_batch_add()
