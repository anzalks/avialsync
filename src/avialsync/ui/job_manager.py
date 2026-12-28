"""One owner for every background job, so the UI can never be trapped.

Three properties this exists to guarantee, in priority order:

1. **The window always closes.** Shutdown asks every job to cancel, waits a
   bounded moment, and then closes regardless. A hung ``ffprobe`` on a network
   share must not strand the user in an application they cannot quit. Cache
   writes are atomic (staged then renamed), so an abandoned job leaves the
   previous valid sidecar rather than a half-written one — that design is what
   makes abandoning safe.
2. **Work is visible.** Every job carries a human-readable label and a state.
   A job that stops reporting progress is marked *not responding* rather than
   just appearing to hang, so the user can tell the difference between "slow"
   and "stuck".
3. **Ownership is explicit.** A ``QObject`` moved to a ``QThread`` with no
   Python reference is collected before ``started`` fires and its ``run`` slot
   never executes — which silently broke every drop, session save, and session
   load until it was found. Registering here is the only supported way to start
   background work in this application.

This is a ``QObject`` rather than a mixin on ``MainWindow`` deliberately: slots
inherited from a plain mixin lose ``sender()`` and get direct instead of queued
connections, which put widget construction on a worker thread. Both ends
of every connection here are real QObjects.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import Enum
from typing import Protocol, cast

from PySide6.QtCore import QObject, QThread, QTimer, Signal, Slot
from shiboken6 import isValid


class BackgroundWorker(Protocol):
    """What :class:`JobManager` needs of a worker.

    A ``QObject`` with a ``run()`` slot. ``cancel()`` is optional; a worker
    without it simply cannot be asked to stop early, and shutdown abandons it
    rather than waiting.
    """

    def run(self) -> None: ...
    def moveToThread(self, thread: QThread, /) -> bool: ...


logger = logging.getLogger(__name__)

#: A job that has not reported progress for this long is shown as not
#: responding. It is not cancelled — a legitimate 1 GB import can be quiet for a
#: while — but the user is told, which is the difference between slow and stuck.
NOT_RESPONDING_AFTER_S = 20.0

#: How long shutdown waits for cancelled jobs before closing anyway. Long enough
#: for a cooperative worker to notice its cancel flag, short enough that a wedged
#: one does not hold the window open.
SHUTDOWN_GRACE_S = 3.0

_WATCHDOG_INTERVAL_MS = 1000


def drain_abandoned(timeout_ms: int = 2000) -> None:
    """Wait for retained threads to finish, for an orderly interpreter exit.

    Production never needs this — the window has already closed — but leaving
    running QThreads alive at interpreter shutdown makes Qt abort, which turns a
    clean exit into a crash report.
    """
    for job in list(_ABANDONED):
        try:
            # Ask directly rather than waiting for the worker's `finished` to
            # arrive. That signal reaches `thread.quit()` through a queued
            # connection — the worker lives in the thread, the QThread object
            # does not — so it is only delivered when this thread runs an event
            # loop. `quit()` is thread-safe and needs no such favour, and
            # pumping events here to compensate is exactly the hack the
            # architecture forbids.
            job.thread.quit()
            job.thread.wait(timeout_ms)
            finished = job.thread.isFinished()
        except RuntimeError:
            # The C++ thread was already deleted after finishing; the Python
            # wrapper outliving it is not a leak worth reporting.
            finished = True
        if finished and job in _ABANDONED:
            _ABANDONED.remove(job)


#: Every job whose thread has started and not yet finished.
#:
#: Qt aborts the process with "QThread: Destroyed while thread is still running"
#: if a running QThread is destroyed, and a QThread *parented to its manager* is
#: destroyed together with it. That made the abort reachable from ordinary
#: teardown: a window discarded without `closeEvent` — which is what any path
#: that simply drops the manager does — took its
#: running threads down with it and killed the process instead of closing.
#:
#: Threads are therefore created unparented and owned here for as long as they
#: run, so no manager's lifetime can take a running thread with it. Entries are
#: removed when the thread reports finished; anything still here at exit is a
#: wedged job the OS reclaims.
_ABANDONED: list[Job] = []


def _drop_finished_threads() -> None:
    """Release retained jobs whose threads have stopped.

    Never call this from a thread's own ``finished`` emission. Dropping the last
    reference there destroys the QThread while Qt is still emitting from it, and
    the remaining slots on that signal — including the caller's completion
    handler — simply never run. Pruning happens on the next `start()` and in
    `drain_abandoned()`, both on the owning thread.
    """
    for job in list(_ABANDONED):
        try:
            finished = job.thread.isFinished()
        except RuntimeError:
            finished = True
        if finished and job in _ABANDONED:
            _ABANDONED.remove(job)


class _OnUiThread(QObject):
    """Wrap a plain callable so a worker's signal reaches it on the UI thread.

    Connecting ``worker.finished`` straight to a function or a lambda gives a
    *direct* connection. A plain callable is not a ``QObject``, so Qt has no
    receiver whose thread it could queue into, and runs it in the thread that
    emitted — the worker. Every widget the callback then touches is touched
    from there.

    ``Qt.QueuedConnection`` does not fix it: with no context object the
    *sender* supplies the thread affinity, so the call is merely queued back
    into the worker thread.

    Wrapping supplies the missing receiver. ``_fire`` is emitted on the worker
    thread, but this object is parented to *anchor* and so lives on the UI
    thread, which makes that delivery queued and runs ``fn`` where the widgets
    are. The wrapper is owned by *anchor* and dies with it.
    """

    _fire = Signal(object)

    def __init__(self, fn: Callable[..., None], anchor: QObject) -> None:
        super().__init__(anchor)
        self._fn = fn
        self._fire.connect(self._deliver)

    @Slot(object)
    def _deliver(self, args: object) -> None:
        self._fn(*cast(tuple, args))

    def __call__(self, *args: object) -> None:
        # Qt disconnects the receiver when its window dies, but a worker may
        # still hold this Python callable until its own final signal fires.
        if not isValid(self):
            return
        try:
            self._fire.emit(args)
        except RuntimeError:
            if isValid(self):
                raise


def on_ui_thread(fn: Callable[..., None], anchor: QObject) -> Callable[..., None]:
    """Return *fn* wrapped so a worker signal delivers it on *anchor*'s thread.

    Use for any completion handler that is a closure rather than a slot on a
    real ``QObject``; a bound method of a widget already gets a queued
    connection and needs nothing.
    """
    return _OnUiThread(fn, anchor)


class JobState(Enum):
    """What a background job is doing, from the user's point of view."""

    RUNNING = "running"
    CANCELLING = "cancelling"
    NOT_RESPONDING = "not responding"


@dataclass
class Job:
    """One unit of background work, owned for its whole lifetime."""

    label: str
    worker: BackgroundWorker
    thread: QThread
    state: JobState = JobState.RUNNING
    started_at: float = field(default_factory=time.monotonic)
    last_progress_at: float = field(default_factory=time.monotonic)
    progress_percent: int | None = None
    #: How long the job runs before it is shown. Registered either way -- it
    #: is still cancelled, watched for stalls and abandoned at shutdown -- but
    #: work that usually finishes within a frame or two, such as a plot page,
    #: would otherwise flash through the status bar and replace what it said.
    announce_after_s: float = 0.0

    @property
    def announced(self) -> bool:
        """Whether the job has run long enough to be shown to the user."""
        return self.elapsed >= self.announce_after_s

    @property
    def elapsed(self) -> float:
        return time.monotonic() - self.started_at

    def can_cancel(self) -> bool:
        """Whether the worker offers a cooperative cancel."""
        available = getattr(self.worker, "can_cancel", None)
        if callable(available):
            return bool(available())
        return callable(getattr(self.worker, "cancel", None))

    def panel_row(self) -> tuple[str, str, float]:
        """Show progress beside the job state in the Tasks panel."""
        state = self.state.value
        if self.progress_percent is not None:
            state = f"{state} ({self.progress_percent}%)"
        return self.label, state, self.elapsed


class JobManager(QObject):
    """Owns every background worker/thread pair and reports their state."""

    #: Emitted whenever the set of jobs or any job's state changes.
    jobs_changed = Signal()
    #: Emitted whenever any job starts or ends, shown or not. ``jobs_changed``
    #: stays quiet about a job too brief to be shown, so a command that waits for
    #: idle listens here: a job ending unseen would otherwise leave it disabled.
    membership_changed = Signal()

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._jobs: dict[QThread, Job] = {}
        self._shutting_down = False
        self._watchdog = QTimer(self)
        self._watchdog.setInterval(_WATCHDOG_INTERVAL_MS)
        self._watchdog.timeout.connect(self._check_for_stalls)

    # ── Starting work ────────────────────────────────────────────────

    def start(
        self,
        label: str,
        worker: BackgroundWorker,
        configure: Callable[[QThread], None] | None = None,
        *,
        announce_after_s: float = 0.0,
    ) -> QThread:
        """Own *worker* on a new thread and start it.

        ``configure`` runs after the standard wiring and before the thread
        starts, so callers can connect their own result signals.
        ``announce_after_s`` keeps a job that ends sooner out of the status bar
        and Tasks panel; work past ~500 ms is reported.
        """
        # Deliberately unparented: see `_ABANDONED`. A thread parented to this
        # manager is destroyed with it, and destroying a running QThread aborts
        # the process, so a manager discarded without `shutdown()` would crash
        # rather than close.
        _drop_finished_threads()
        thread = QThread()
        worker.moveToThread(thread)
        job = Job(label=label, worker=worker, thread=thread, announce_after_s=announce_after_s)
        self._jobs[thread] = job
        _ABANDONED.append(job)

        thread.started.connect(worker.run)
        thread.finished.connect(self._on_thread_finished)
        thread.finished.connect(thread.deleteLater)

        for signal_name in ("progress", "finished", "error"):
            signal = getattr(worker, signal_name, None)
            if signal is not None and hasattr(signal, "connect"):
                signal.connect(self._note_progress)

        # Quit the thread when the worker reports it is done. Without this the
        # thread's event loop runs forever: the job never leaves the registry,
        # so the status bar stays busy and the still-running QThread makes Qt
        # abort at interpreter exit. Callers may connect their own handlers to
        # the same signals; queued slots still run.
        for signal_name in ("finished", "error", "cancelled"):
            signal = getattr(worker, signal_name, None)
            if signal is not None and hasattr(signal, "connect"):
                signal.connect(thread.quit)

        if configure is not None:
            configure(thread)

        if not self._shutting_down and not self._watchdog.isActive():
            self._watchdog.start()
        thread.start()
        self.membership_changed.emit()
        if announce_after_s > 0:
            QTimer.singleShot(int(announce_after_s * 1000), self, lambda: self._announce(thread))
        else:
            self.jobs_changed.emit()
        return thread

    def _announce(self, thread: QThread) -> None:
        """Show a delayed job that is still running; one that ended stays unseen."""
        if thread in self._jobs:
            self.jobs_changed.emit()

    # ── Reporting ────────────────────────────────────────────────────

    def jobs(self) -> list[Job]:
        """Every job currently owned, newest last."""
        return list(self._jobs.values())

    def announced_jobs(self) -> list[Job]:
        """The jobs the user is shown: every one past its announce delay."""
        return [job for job in self._jobs.values() if job.announced]

    def is_busy(self) -> bool:
        return bool(self._jobs)

    def is_shutting_down(self) -> bool:
        """Whether :meth:`shutdown` has run; nothing new should start after it."""
        return self._shutting_down

    def stalled_jobs(self) -> list[Job]:
        """Jobs that have gone quiet for longer than the watchdog allows."""
        return [job for job in self._jobs.values() if job.state is JobState.NOT_RESPONDING]

    def status_text(self) -> str:
        """A one-line summary for the transport status area."""
        jobs = self.announced_jobs()
        if not jobs:
            return ""
        stalled = [job for job in jobs if job.state is JobState.NOT_RESPONDING]
        if stalled:
            names = ", ".join(job.label for job in stalled[:2])
            suffix = f" (+{len(stalled) - 2} more)" if len(stalled) > 2 else ""
            return f"Not responding: {names}{suffix}"
        if len(jobs) == 1:
            percent = jobs[0].progress_percent
            return f"{jobs[0].label}… {percent}%" if percent is not None else f"{jobs[0].label}…"
        return f"{jobs[0].label} (+{len(jobs) - 1} more)…"

    # ── Cancelling and shutdown ──────────────────────────────────────

    def cancel_all(self) -> None:
        """Ask every cancellable job to stop; never blocks."""
        for job in self._jobs.values():
            self._request_cancel(job)
        self.jobs_changed.emit()

    def shutdown(self, grace_s: float = SHUTDOWN_GRACE_S) -> list[str]:
        """Stop everything and return the labels that had to be abandoned.

        Always returns within roughly *grace_s*. The window closes either way:
        being unable to quit is a worse failure than an abandoned background
        job, and atomic cache commits mean an abandoned one cannot corrupt a
        sidecar.
        """
        self._shutting_down = True
        self._watchdog.stop()
        for job in list(self._jobs.values()):
            self._request_cancel(job)
            job.thread.quit()

        deadline = time.monotonic() + max(0.0, grace_s)
        for job in list(self._jobs.values()):
            remaining_ms = int(max(0.0, deadline - time.monotonic()) * 1000)
            job.thread.wait(remaining_ms)

        still_running = [job for job in self._jobs.values() if job.thread.isRunning()]
        # Nothing to detach: threads are unparented and already retained in
        # `_ABANDONED` for as long as they run, so a wedged job survives this
        # manager either way. QThread.terminate() is still not used: on a thread
        # blocked in Python it deadlocks against the GIL, which is worse than
        # the job it was meant to stop. Every real worker here is cooperative
        # and will notice its cancel flag; a thread stuck in a blocked syscall
        # exits when that syscall does.

        abandoned = [job.label for job in still_running]
        if abandoned:
            logger.warning(
                "Closing with %d background job(s) still running: %s. "
                "Cache commits are atomic, so the previous sidecar remains valid.",
                len(abandoned),
                ", ".join(abandoned),
            )
        self._jobs.clear()
        self.jobs_changed.emit()
        return abandoned

    # ── Internals ────────────────────────────────────────────────────

    def _request_cancel(self, job: Job) -> None:
        if not job.can_cancel():
            return
        job.state = JobState.CANCELLING
        try:
            job.worker.cancel()  # type: ignore[attr-defined]  # guarded by can_cancel()
        except RuntimeError:
            # The worker's C++ side is already gone; nothing left to cancel.
            logger.debug("Cancel skipped for finished job %s", job.label)

    def _note_progress(self, *args: object) -> None:
        """Refresh the watchdog clock for whichever job reported."""
        sender = self.sender()
        for job in self._jobs.values():
            if job.worker is sender:
                job.last_progress_at = time.monotonic()
                changed = False
                if args and type(args[0]) is int and 0 <= args[0] <= 100:
                    if job.progress_percent != args[0]:
                        job.progress_percent = args[0]
                        changed = True
                if job.state is JobState.NOT_RESPONDING:
                    job.state = JobState.RUNNING
                    changed = True
                if changed and job.announced:
                    self.jobs_changed.emit()
                return

    def _check_for_stalls(self) -> None:
        changed = False
        for job in self._jobs.values():
            quiet_for = time.monotonic() - job.last_progress_at
            if job.state is JobState.RUNNING and quiet_for > NOT_RESPONDING_AFTER_S:
                job.state = JobState.NOT_RESPONDING
                logger.warning("Job %r has not reported for %.0fs", job.label, quiet_for)
                changed = True
        if changed:
            self.jobs_changed.emit()

    def _on_thread_finished(self) -> None:
        """Drop finished threads without relying on sender() identity."""
        finished = [thread for thread in self._jobs if not isValid(thread) or thread.isFinished()]
        if self._shutting_down:
            for thread in finished:
                self._jobs.pop(thread, None)
            self._watchdog.stop()
            return
        # Only a job that was shown needs its disappearance shown: announcing
        # the end of one nobody saw would reset the status line it never used.
        seen = any(self._jobs[thread].announced for thread in finished)
        for thread in finished:
            self._jobs.pop(thread, None)
        if not self._jobs:
            self._watchdog.stop()
        if seen:
            self.jobs_changed.emit()
        if finished:
            self.membership_changed.emit()
