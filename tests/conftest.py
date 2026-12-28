"""Pytest configuration."""

import faulthandler
import gc
import os
import sys
import tempfile
from collections.abc import Iterator
from pathlib import Path
from typing import TextIO

import pytest

from avialsync.ui import recovery

_CACHE_SANDBOX: str | None = None


@pytest.hookimpl(trylast=True)
def pytest_configure(config: pytest.Config) -> None:
    """Set up the settings and cache sandboxes, then re-arm faulthandler on Windows."""
    _sandbox_settings(config)
    _sandbox_cache()
    # The application's number policy (D-173), so a test machine's locale
    # cannot change what a spin box shows.
    from avialsync.ui.time_format import apply_number_locale

    apply_number_locale()
    _rearm_faulthandler(config)


def _sandbox_settings(config: pytest.Config) -> None:
    """Point every ``QSettings`` in the process at a throwaway directory.

    The suite drives real application code, and thirteen places in it construct
    ``QSettings("AvialSync", "AvialSync")`` and write to it — the theme and font
    preferences, window and splitter geometry, recent files, shortcut overrides,
    the plot presentation. Unsandboxed, running the tests silently edits the
    developer's own installed application: a run that exercised the appearance
    menu left ``theme/preference = light`` behind, and the next real launch came
    up light on a dark desktop, looking exactly like a broken theme.

    Individual tests had been monkeypatching ``QSettings`` one module at a time,
    which only ever covers the module somebody remembered. This covers the
    process: ``setDefaultFormat`` moves storage off the Windows registry and the
    macOS preference store onto an ini file, and ``setPath`` puts that file
    under a temporary directory. Done here rather than in a fixture because
    collection imports test modules, and an import is early enough to construct
    a ``QSettings``.

    **It only reaches stores opened through ``ui/app_settings.app_settings``.**
    ``QSettings("AvialSync", "AvialSync")`` ignores ``setDefaultFormat`` and
    always opens the native store, so for as long as the application opened it
    that way this sandbox covered nothing and every run wrote into the real
    preferences (INTERFACE_DESIGN_PLAN F-36). ``tests/test_app_settings.py``
    keeps that constructor out of the tree.
    """
    del config
    from PySide6.QtCore import QSettings

    sandbox = tempfile.mkdtemp(prefix="avialsync-settings-")
    QSettings.setDefaultFormat(QSettings.Format.IniFormat)
    QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, sandbox)


def _sandbox_cache() -> None:
    """Point the derived-data cache at a throwaway directory for the whole run.

    The cache lives in one per-user folder (D-160). Unsandboxed, every import a
    test performs would land in the developer's real
    ``~/Library/Caches/avialsync`` (or its Windows/Linux equivalent) and stay
    there. An environment variable rather than a fixture, for the same reason
    as the settings sandbox: worker threads and subprocesses read it too.
    """
    from avialsync.core.cache import CACHE_DIR_ENV

    global _CACHE_SANDBOX
    _CACHE_SANDBOX = tempfile.mkdtemp(prefix="avialsync-cache-")
    os.environ[CACHE_DIR_ENV] = _CACHE_SANDBOX


@pytest.hookimpl(tryfirst=True)
def pytest_runtest_setup(item: pytest.Item) -> None:
    """Restore the suite cache after a collection-time import changed the environment."""
    del item
    from avialsync.core.cache import CACHE_DIR_ENV

    assert _CACHE_SANDBOX is not None, "pytest cache sandbox was not configured"
    os.environ[CACHE_DIR_ENV] = _CACHE_SANDBOX


def _rearm_faulthandler(config: pytest.Config) -> None:
    """Re-arm faulthandler without its all-threads walk on Windows.

    pytest enables faulthandler with ``all_threads=True``. On Windows that
    installs a *vectored* exception handler, which the OS runs on first chance
    for every SEH exception in the process, on whatever thread raised it.

    libmpv used to raise ``0xe24c4a02`` on its own native threads routinely,
    several times per ``mpv.MPV()`` construction. CPython only ignores
    non-error codes and MSC C++ exceptions (``0xe06d7363``), so that one was
    treated as fatal: faulthandler called ``_Py_DumpTracebackThreads`` to walk
    *every* Python thread's frame chain — from a libmpv thread holding no GIL
    and having no thread state, while the owning threads pushed and popped
    those frames. Reading a reused frame faulted the process with
    ``0xC0000005``, charged to whichever test happened to be running.

    **That trigger is gone with libmpv (D-075).** This is retained as cheap
    insurance, not because anything is known to need it: PyAV's FFmpeg does not
    raise SEH exceptions on foreign threads the way libmpv did. It costs only
    the cross-thread walk in a Windows fault report, which is unsafe from a
    foreign thread anyway. See HANDOUT.md trap 30 before removing it — the
    failure it prevented took weeks to attribute.
    """
    if sys.platform != "win32":
        return

    # pytest dups stderr so its handler keeps working under capture; reuse that
    # fd rather than a second one. The stash key is private API, so fall back to
    # the real stderr rather than losing the fault report if it ever moves.
    stream: int | TextIO | None = sys.__stderr__
    try:
        from _pytest.faulthandler import fault_handler_stderr_fd_key
    except ImportError:
        pass
    else:
        if fault_handler_stderr_fd_key in config.stash:
            stream = config.stash[fault_handler_stderr_fd_key]

    if stream is not None:
        faulthandler.enable(file=stream, all_threads=False)


@pytest.fixture(autouse=True)
def no_startup_diagnostics(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Keep the startup diagnostics off the suite's background threads.

    ``MainWindow`` schedules ``_run_diagnostics`` 500 ms after construction, and
    it writes a 32 MB file to measure disk speed on a daemon thread. Which test
    is running when that timer fires is a race, so its cost — and any failure —
    lands on whatever unrelated test is in flight.

    This used to guard something sharper: the probe behind it constructed and
    terminated a real ``mpv.MPV``, and a native fault there was charged to an
    innocent test, which is what made the Windows fault so hard to place. That
    probe is gone with libmpv (D-075); the disk measurement is reason enough to
    keep the fixture.

    ``_STARTUP_DIAGNOSTICS`` is reset per test because it caches for the whole
    session, so whether the work runs at all would otherwise depend on order.
    """
    from avialsync.ui import diagnostics
    from avialsync.ui.main_window import MainWindow

    monkeypatch.setattr(MainWindow, "_run_diagnostics", lambda _self: None)
    monkeypatch.setattr(diagnostics, "_STARTUP_DIAGNOSTICS", None)
    yield


@pytest.fixture(autouse=True)
def isolated_recovery_dir(
    tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Path]:
    """Keep every window's recovery snapshot out of the real app-data directory.

    Two directions, both of which cross tests. Closing a ``MainWindow`` that
    holds anything writes a recovery snapshot, and ``MainWindow.__init__`` now
    reads one back to offer it (D-105) -- so without this redirect a window
    built in one test surfaces a notification bar left by an entirely different
    test that happened to run first, and the whole suite writes into the
    developer's real app-data directory and offers them a restore on their next
    genuine launch.

    Autouse, because the read is in ``MainWindow.__init__``: any test that
    builds a window is exposed, not only the ones that mean to exercise
    recovery.

    ``tmp_path_factory``, deliberately, and not ``tmp_path``. This fixture runs
    for every test including the ones that make assertions about their own
    ``tmp_path``, and an ``appdata`` directory created there is indistinguishable
    from the thing under test leaving a file behind --
    ``test_disk_probe_uses_unique_file_and_cleans_it`` asserts its ``tmp_path``
    is empty and went red on two runners for exactly that reason. A directory of
    its own belongs to this fixture and to nothing else.
    """
    target = tmp_path_factory.mktemp("recovery-appdata")
    monkeypatch.setattr(recovery, "recovery_dir", lambda: target)
    yield target
    if "PySide6.QtWidgets" in sys.modules:
        from PySide6.QtWidgets import QApplication, QMainWindow
        from shiboken6 import isValid

        app = QApplication.instance()
        if isinstance(app, QApplication):
            was_gc = gc.isenabled()
            gc.disable()
            try:
                tops = list(app.topLevelWidgets())
            finally:
                if was_gc:
                    gc.enable()
            for top in tops:
                if isinstance(top, QMainWindow) and isValid(top):
                    jm = getattr(top, "_job_manager", None)
                    if jm is None or not jm.is_shutting_down():
                        top.close()
                    top.deleteLater()


_LAST_TEARDOWN_MODULE: Path | None = None


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_teardown(item: pytest.Item) -> Iterator[None]:
    """Flush DeferredDelete widgets per test and run full cyclic GC once per module."""
    global _LAST_TEARDOWN_MODULE
    yield
    if not ({"qtbot", "qapp", "window", "pane"} & set(item.fixturenames)):
        return
    from PySide6.QtCore import QCoreApplication, QEvent

    if QCoreApplication.instance() is not None:
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        if item.path != _LAST_TEARDOWN_MODULE:
            _LAST_TEARDOWN_MODULE = item.path
            gc.collect()
        else:
            gc.collect(0)


def _drain_thread_pool(pool: object, timeout_ms: int = 5000) -> None:
    """Stop and join retained ``(QThread, QObject)`` pairs before interpreter teardown."""
    if not isinstance(pool, (list, set)):
        return
    for entry in list(pool):
        if not isinstance(entry, tuple) or len(entry) != 2:
            continue
        thread, worker = entry
        finished = False
        try:
            stop = getattr(worker, "stop", None)
            if callable(stop):
                stop()
            thread.quit()
            thread.wait(timeout_ms)
            finished = bool(thread.isFinished())
        except RuntimeError:
            finished = True
        if finished:
            if isinstance(pool, set):
                pool.discard(entry)
            elif entry in pool:
                pool.remove(entry)


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    """Drain detached background QThreads before Py_FinalizeEx destroys live threads."""
    del session, exitstatus
    job_mod = sys.modules.get("avialsync.ui.job_manager")
    if job_mod is not None:
        job_mod.drain_abandoned(timeout_ms=5000)
    pane_mod = sys.modules.get("avialsync.ui.video_pane")
    if pane_mod is not None:
        pane_mod.drain_abandoned_decoders(timeout_ms=5000)
    for mod_name, attr_name in (
        ("avialsync.ui.imaging_pane", "_ABANDONED"),
        ("avialsync.demo", "_ABANDONED_DEMO"),
    ):
        mod = sys.modules.get(mod_name)
        if mod is not None:
            _drain_thread_pool(getattr(mod, attr_name, None), timeout_ms=5000)
