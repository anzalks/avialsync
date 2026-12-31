"""File → Cache: delete, trim, or show derived entries.

The cache holds only what AvialSync can rebuild from the files beside it, so
these commands never ask "are you sure": nothing the user made can be lost,
only the time a re-import takes.  What they must not do is pull arrays out
from under a loaded trial, which is still reading them -- and on Windows cannot
let go of them while it does.  So a loaded workspace is captured, closed,
emptied of its cache and then put back exactly as it was: the same sources,
mappings and markers, re-imported from the original files, and still marked
unsaved when it was. Trimming leaves the workspace open and protects its entries.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import QThread, QUrl
from PySide6.QtGui import QDesktopServices

from avialsync.core import cache_store
from avialsync.core.cache import cache_root
from avialsync.core.errors import CacheError
from avialsync.ui.controllers import session_controller
from avialsync.ui.feedback.cache_indicator import format_size
from avialsync.ui.i18n import tr
from avialsync.ui.job_manager import on_ui_thread

if TYPE_CHECKING:
    from avialsync.core.session import SessionState
    from avialsync.ui.main_window import MainWindow

logger = logging.getLogger(__name__)


def loaded_sources(state: SessionState) -> list[str]:
    """Every file *state* was opened from."""
    return [
        *(entry.path for entry in state.videos),
        *(entry.path for entry in state.sensors),
        *(entry.path for entry in state.triggers),
        *(entry.path for entry in state.imaging),
    ]


def delete_trial_cache(window: MainWindow) -> None:
    """Delete the cache of every source in the loaded trial's folder."""
    state = session_controller.build_session_state(window)
    folders = cache_store.working_folders(loaded_sources(state))
    if not folders:
        return
    where = folders[0].name if len(folders) == 1 else tr("the loaded files")
    _remove(window, folders, where)


def delete_all_cache(window: MainWindow) -> None:
    """Delete every cached entry, for every recording ever opened."""
    _remove(window, None, tr("every recording"))


def trim_cache(window: MainWindow) -> None:
    """Keep recent cached work within a 10 GB, 30 day manual cleanup policy."""
    _remove(window, None, tr("older unused recordings"), trim=True)


def show_cache_folder(window: MainWindow) -> None:
    """Open the cache folder in the platform's file manager."""
    root = cache_root()
    try:
        root.mkdir(parents=True, exist_ok=True)
    except OSError as error:
        window.report_failure(CacheError(str(error)), doing="The cache folder could not be created")
        return
    QDesktopServices.openUrl(QUrl.fromLocalFile(str(root)))


def _remove(
    window: MainWindow, folders: list[Path] | None, where: str, *, trim: bool = False
) -> None:
    """Run cache cleanup; only explicit deletion closes and restores a trial."""
    from avialsync.engine.cache_worker import CacheRemovalWorker

    root = cache_root()
    state: SessionState | None = session_controller.build_session_state(window)
    path = window.session_runtime.path
    was_dirty = window.document.is_dirty
    saved_labels = dict(window.session_runtime.item_labels)
    saved_groups = dict(window.session_runtime.coverage_groups)
    saved_epochs = dict(window.timebase.declared_epochs)
    saved_trials = list(window.timebase.trial_epochs)
    protected_sources = loaded_sources(state) if state is not None and trim else []
    if state is not None and loaded_sources(state) and not trim:
        session_controller.reset_session(window, discard_recovery=False)
    else:
        state = None
    generation = window.session_runtime.generation
    worker = CacheRemovalWorker(root, folders, trim=trim, protected_sources=protected_sources)

    def _rehydrate_runtime() -> None:
        window.session_runtime.item_labels.update(saved_labels)
        window.session_runtime.coverage_groups.update(saved_groups)
        window.timebase.declared_epochs.update(saved_epochs)
        if saved_trials:
            window.show_trial_segments(saved_trials)

    def on_finished(report: cache_store.RemovalReport) -> None:
        restored = False
        # A workspace the user opened meanwhile is theirs now; the one this
        # removal closed is not put back over it.
        if state is not None and generation == window.session_runtime.generation:
            window.session_runtime.path = path
            window.session_runtime.dirty_after_restore = generation if was_dirty else None
            _rehydrate_runtime()
            session_controller.restore_session(window, state)
            if saved_trials:
                window.show_trial_segments(saved_trials)
            restored = True
        _report(window, report, where, restored)

    def on_error(message: str) -> None:
        if state is not None and generation == window.session_runtime.generation:
            window.session_runtime.path = path
            window.session_runtime.dirty_after_restore = generation if was_dirty else None
            _rehydrate_runtime()
            session_controller.restore_session(window, state)
            if saved_trials:
                window.show_trial_segments(saved_trials)
        window.report_failure(CacheError(message), doing="The cache could not be deleted")

    def _wire(thread: QThread) -> None:
        # Wrapped: both rebuild panes, which must happen on the UI thread.
        worker.finished.connect(on_ui_thread(on_finished, window))
        worker.error.connect(on_ui_thread(on_error, window))

    label = tr("Trimming cached imports") if trim else tr("Deleting cached imports")
    window._run_job(worker, label=label, configure=_wire)


def _report(
    window: MainWindow, report: cache_store.RemovalReport, where: str, restored: bool
) -> None:
    """Say what was removed, what was kept, and what happens next."""
    message = tr("Deleted {n} cached import(s) for {where}, freeing {size}.").format(
        n=report.removed, where=where, size=format_size(report.freed_bytes)
    )
    if restored:
        message += " " + tr("Re-importing from the original files.")
    if report.failed:
        details = "\n".join(f"{directory}: {reason}" for directory, reason in report.failed)
        window.notifications.show_warning(
            message
            + " "
            + tr("{n} could not be removed and were kept.").format(n=len(report.failed)),
            details=details,
        )
        return
    window.notifications.show_success(message)
