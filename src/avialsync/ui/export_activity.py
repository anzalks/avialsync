"""Default recording folder resolution and ActivityBar wiring for export jobs."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from avialsync.ui.export_destinations import default_recording_folder
from avialsync.ui.job_manager import on_ui_thread

if TYPE_CHECKING:
    from avialsync.ui.main_window import MainWindow


def default_export_path(window: MainWindow, filename: str) -> Path:
    """Place a first-time export suggestion beside the open session or recording."""
    return default_recording_folder(window) / filename


def bind_export_activity(window: MainWindow, worker: object, label: str) -> None:
    """Connect an export worker's progress, completion, and cancellation to ``ActivityBar``."""
    cancel_fn = getattr(worker, "cancel", None)
    cancellable = callable(cancel_fn)
    if hasattr(worker, "progress"):
        window.activity_bar.begin(label, cancellable=cancellable)
    else:
        window.activity_bar.set_indeterminate(label)
        window.activity_bar._cancel.setVisible(cancellable)
    if cancellable:
        window._active_cancel = cancel_fn  # type: ignore[assignment]

    progress_sig = getattr(worker, "progress", None)
    if progress_sig is not None and hasattr(progress_sig, "connect"):
        progress_sig.connect(window.activity_bar.set_progress)

    def _finish(*_args: object) -> None:
        if cancellable and window._active_cancel == cancel_fn:
            window._active_cancel = None
        if window.activity_bar.description == label:
            window.activity_bar.end()

    wrapped_finish = on_ui_thread(_finish, window)
    for sig_name in ("finished", "error", "cancelled"):
        sig = getattr(worker, sig_name, None)
        if sig is not None and hasattr(sig, "connect"):
            sig.connect(wrapped_finish)
