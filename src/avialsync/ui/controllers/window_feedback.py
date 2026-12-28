"""Present window feedback using supplied widgets and the existing job owner.

MainWindow retains its Qt receivers and job-start entry point. This component
only presents their state; it does not discover sources or own another registry.
"""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import QObject
from PySide6.QtGui import QAction
from PySide6.QtWidgets import QApplication, QMainWindow

from avialsync.ui.feedback import ActivityBar, JobsPanel, NotificationStrip
from avialsync.ui.feedback.cache_indicator import CacheIndicator
from avialsync.ui.feedback.error_presenter import present
from avialsync.ui.feedback.tasks_button import TasksButton
from avialsync.ui.feedback.text_dialog import show_text
from avialsync.ui.i18n import tr
from avialsync.ui.job_manager import Job, JobManager
from avialsync.ui.transport import Transport


class WindowFeedback(QObject):
    """Own feedback presentation with the window's lifetime and thread affinity."""

    def __init__(
        self,
        owner: QMainWindow,
        jobs: JobManager,
        transport: Transport,
        activity: ActivityBar,
        notifications: NotificationStrip,
        panel: JobsPanel,
    ) -> None:
        super().__init__(owner)
        self.owner = owner
        self.jobs = jobs
        self.transport = transport
        self.activity = activity
        self.notifications = notifications
        self.panel = panel
        self.transport.status_line.expired.connect(self._restore_live_job_status)

    def install_status(
        self,
        run_job: Callable[..., object],
        clear_action: QAction,
    ) -> tuple[CacheIndicator, TasksButton]:
        """Install existing status widgets, retaining the window's registered job entry point."""
        bar = self.owner.statusBar()
        bar.addWidget(self.transport.status_line, 1)
        cache = CacheIndicator(self.jobs, run_job, self.owner)
        cache.set_clear_action(clear_action)
        bar.addPermanentWidget(cache)
        bar.addPermanentWidget(self.activity)
        tasks = TasksButton(self.panel, self.owner)
        bar.addPermanentWidget(tasks)
        return cache, tasks

    def cancel_active_task(self, cancel: Callable[[], None] | None) -> None:
        """Cancel the active foreground-tracked task, falling back to cancel_all only when unset."""
        if cancel is not None:
            try:
                cancel()
            except RuntimeError:
                pass  # Its worker's C++ object is already gone.
        else:
            self.jobs.cancel_all()
        self.activity.end()

    def show_task_details(self, details: str) -> None:
        """Show full failure text only in response to the user's details action."""
        show_text(self.owner, tr("Details"), details)

    def _default_recoveries(self) -> dict[str, Callable[[], None]]:
        """Built-in recovery actions available on every window."""
        return {
            "copy_diagnostics": self._copy_diagnostics,
            "open_log": self._open_log,
        }

    def _copy_diagnostics(self) -> None:
        """Copy full version, machine diagnostics, and preferences to the clipboard."""
        from avialsync.ui.about import version_report
        from avialsync.ui.diagnostics import format_diagnostics
        from avialsync.ui.preferences_dialog import settings_report

        diag = dict(getattr(self.owner, "_diag", {}))
        registry = getattr(self.owner, "registry", None)
        plugin_errors = getattr(registry, "plugin_errors", None)
        if plugin_errors is not None:
            diag["plugin_errors"] = plugin_errors
        plugin_settings = registry.plugin_settings() if registry is not None else ()
        payload = "\n\n".join(
            (version_report(), format_diagnostics(diag), settings_report(plugin_settings))
        )
        clipboard = QApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(payload)
            self.notifications.show_success(tr("Diagnostics copied to the clipboard."))

    def _open_log(self) -> None:
        """Switch the inspector to the Log page and ensure its dock is visible."""
        dock = getattr(self.owner, "_inspector_dock", None)
        if dock is not None:
            dock.setVisible(True)
        tabs = getattr(self.owner, "_left_tabs", None)
        msg_panel = getattr(self.owner, "message_panel", None)
        if tabs is not None and msg_panel is not None:
            idx = tabs.indexOf(msg_panel)
            if idx >= 0:
                tabs.setCurrentIndex(idx)

    def report_failure(
        self,
        error: BaseException,
        *,
        doing: str = "",
        recoveries: dict[str, Callable[[], None]] | None = None,
    ) -> None:
        """Present typed failures through the single error presenter, wiring recovery buttons."""
        presented = present(error, doing=doing)
        message = f"{presented.title}. {presented.cause}"
        handlers = self._default_recoveries()
        if recoveries:
            handlers.update(recoveries)
        available = [
            (rec.label, handlers[rec.action_id])
            for rec in presented.recoveries
            if rec.action_id in handlers
        ]
        if presented.recoverable:
            primary_label = available[0][0] if available else ""
            primary_cb = available[0][1] if available else None
            extra = tuple(available[1:])
            self.notifications.show_error(
                message,
                details=presented.details,
                action_label=primary_label,
                on_action=primary_cb,
                extra_actions=extra,
            )
        else:  # pragma: no cover - no unrecoverable presenter exists yet
            show_text(self.owner, presented.title, presented.details, lead=message)

    def _cancel_single_job(self, job: Job) -> None:
        """Cancel one job in the Tasks popover without stopping unrelated background work."""
        self.jobs._request_cancel(job)
        self.jobs.jobs_changed.emit()

    def refresh_jobs_panel(self) -> None:
        """Read running-job rows and per-job cancel callbacks from the sole registry."""

        def _make_cancel(target: Job) -> Callable[[], None]:
            def _cancel() -> None:
                self._cancel_single_job(target)

            return _cancel

        announced = self.jobs.announced_jobs()
        rows = [job.panel_row() for job in announced]
        cancels: list[Callable[[], None] | None] = [
            _make_cancel(job) if job.can_cancel() else None for job in announced
        ]
        self.panel.refresh(rows, cancel_callbacks=cancels)

    def jobs_changed(
        self,
        refresh_availability: Callable[[], None],
        refresh_panel: Callable[[], None],
    ) -> None:
        """Refresh command availability and both busy and idle presentations."""
        refresh_availability()
        text = self.jobs.status_text()
        if not text:
            self.transport.set_status(tr("Ready"))
        else:
            kind = "error" if self.jobs.stalled_jobs() else "busy"
            self.transport.set_status(text, kind)
        refresh_panel()

    def _restore_live_job_status(self) -> None:
        """Restore active job text after a transient warning/error status expires."""
        text = self.jobs.status_text()
        if text:
            kind = "error" if self.jobs.stalled_jobs() else "busy"
            self.transport.set_status(text, kind)

    def ui_stalled(self, milliseconds: float) -> None:
        """Present the existing heartbeat's observation without another timer."""
        self.transport.set_status(
            tr("Interface stalled for {seconds:.1f} s").format(seconds=milliseconds / 1000.0),
            "error",
        )
