"""Generate a scrubbing proxy for the selected camera, as a registered job.

Moved from MainWindow (WINDOW_COMPOSITION_PLAN A3), which keeps one delegator
per function (D-066). The worker signals still reach the window's own methods,
so delivery stays queued onto the UI thread. The worker is no longer also held
on the window: :class:`~avialsync.ui.job_manager.JobManager` owns it until its
thread finishes (D-148), and nothing read the duplicate handles.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import QThread

from avialsync.ui.i18n import tr
from avialsync.ui.job_manager import on_ui_thread

if TYPE_CHECKING:
    from avialsync.ui.main_window import MainWindow


#: Map resolved proxy output path -> original camera source path while/after transcoding.
_PROXY_TARGETS: dict[str, str] = {}


def generate_proxy(window: MainWindow) -> None:
    """Ask where to write a proxy of the selected camera, then build it in the background."""
    if not window.video_grid._paths:
        window.notifications.show_warning(tr("Load a video before generating a proxy."))
        return

    from avialsync.engine.proxy import ProxyWorker
    from avialsync.ui import export_destinations
    from avialsync.ui.controllers.artifact_write_controller import loaded_sources

    # The selected camera, as a nudge moves it. This was the first camera
    # whatever was selected, so with three loaded only one could be proxied.
    path = window._focused_video_path()
    if path is None:
        window.notifications.show_warning(
            tr("Click the camera you want a proxy of first, or open one fullscreen.")
        )
        return
    video_path = Path(path)
    chosen = export_destinations.choose_proxy(window, video_path)  # D-244
    if chosen is None:
        return
    _PROXY_TARGETS[str(chosen)] = path
    _PROXY_TARGETS[str(chosen.resolve())] = path
    media_path = Path(window.video_grid.media_path_for(path))
    worker = ProxyWorker(video_path, chosen, loaded_sources(window), media_path)

    # Proxy generation is minutes of transcoding. Behind a modal that was
    # minutes of unusable application, for work the user started so they
    # could keep looking at the session.
    job_label = tr("Generating proxy for {name}").format(name=video_path.name)
    window.activity_bar.begin(job_label)
    window._active_cancel = worker.cancel

    def _wire(_thread: QThread) -> None:
        worker.progress.connect(window.activity_bar.set_progress)
        worker.finished.connect(
            on_ui_thread(lambda orig, proxy: on_proxy_finished(window, proxy, orig), window)
        )
        worker.error.connect(window._on_proxy_error)
        worker.cancelled.connect(on_ui_thread(lambda: on_proxy_cancelled(window), window))

    # Registered rather than hand-wired. `JobManager` connects
    # `started -> run` and quits the thread on `finished`/`error`, and a
    # transcode that wedges is reported as not responding instead of merely
    # looking busy.
    window._run_job(worker, label=job_label, configure=_wire)


def _end_proxy_activity(window: MainWindow) -> None:
    window.activity_bar.end()
    window._active_cancel = None


def _resolve_target_camera(window: MainWindow, proxy_path: Path, orig: str) -> str:
    """Identify which loaded camera pane *proxy_path* belongs to."""
    paths = window.video_grid.pane_paths()
    if orig and orig in paths:
        return orig
    remembered = _PROXY_TARGETS.get(str(proxy_path)) or _PROXY_TARGETS.get(
        str(proxy_path.resolve())
    )
    if remembered and remembered in paths:
        return remembered
    from avialsync.engine.proxy import proxy_path_for

    for candidate in paths:
        if proxy_path_for(Path(candidate)) == proxy_path:
            return candidate
    return orig if orig in paths else ""


def attach_proxy_in_place(window: MainWindow, proxy_path: Path, orig: str = "") -> None:
    """Switch the target camera pane's backing decode media to *proxy_path* in-place."""
    target = _resolve_target_camera(window, proxy_path, orig)
    paths = window.video_grid.pane_paths()
    if not target or target not in paths:
        window._load_video(proxy_path)
        return

    pane = window.video_grid.panes[paths.index(target)]
    saved_times = getattr(pane, "_frame_times", None)
    saved_bounds = getattr(pane, "_source_bounds", None)
    saved_vfr = bool(getattr(pane, "_is_vfr", False))

    def _restore_timing_on_ready() -> None:
        try:
            pane.file_loaded.disconnect(_restore_timing_on_ready)
        except (RuntimeError, TypeError):
            pass
        current_times = getattr(pane, "_frame_times", None)
        if saved_times is not None and (
            current_times is None or len(saved_times) == len(current_times)
        ):
            pane.set_frame_times(saved_times)
        if saved_bounds is not None:
            pane.set_source_bounds(saved_bounds)
        pane.set_vfr(saved_vfr)
        window.player.seek(window.clock.state.t, exact=True)

    file_loaded = getattr(pane, "file_loaded", None)
    if file_loaded is not None and hasattr(file_loaded, "connect"):
        file_loaded.connect(_restore_timing_on_ready)
    pane.open(str(proxy_path))
    window.player.seek(window.clock.state.t, exact=True)
    window.transport.set_status(tr("Using scrubbing proxy {name}").format(name=proxy_path.name))


def on_proxy_finished(window: MainWindow, proxy: str, orig: str = "") -> None:
    """Offer the finished proxy, attaching it to its camera pane in-place."""
    _end_proxy_activity(window)
    proxy_path = Path(proxy)
    target = _resolve_target_camera(window, proxy_path, orig)
    window.notifications.show_success(
        tr("Proxy ready: {name} (720p 8-bit, for scrubbing)").format(name=proxy_path.name),
        action_label=tr("Open Proxy"),
        on_action=lambda: attach_proxy_in_place(window, proxy_path, target),
    )


def on_proxy_cancelled(window: MainWindow) -> None:
    """Clear activity indicators when proxy generation is cancelled."""
    _end_proxy_activity(window)


def on_proxy_error(window: MainWindow, error: str) -> None:
    """End the activity and report the failure, raw text behind "Show details"."""
    _end_proxy_activity(window)
    window.notifications.show_error(tr("Could not generate the proxy"), details=error)
