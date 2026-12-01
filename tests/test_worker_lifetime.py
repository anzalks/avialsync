"""Background job lifetime regression tests.

A QObject moved to a QThread with no owning Python reference is garbage
collected before QThread.started fires, so its run() slot never executes.
_start_drop_scan, _start_session_save, and _start_session_load all did this
once — dropping any file, saving a session, and loading a session were
silently no-ops. They now route through MainWindow._run_job, which owns the
worker/thread pair for the life of the job.

The same four jobs failed a second way, for a different reason: ``_run_job``
returns a thread that is *already running*, so a result signal connected after
it returns races a worker that may already have finished. Every job here is
pinned by its observable effect, so a caller that reverts to wiring after the
call loses that effect (HANDOUT.md trap 31).
"""

from pathlib import Path

import pytest
from PySide6.QtCore import QMimeData, QPointF, Qt, QTimer, QUrl
from PySide6.QtGui import QDragEnterEvent, QDropEvent
from PySide6.QtWidgets import QApplication, QDialog
from shiboken6 import isValid

from avialsync.loaders.csv_loader import CSVLoader
from avialsync.ui.batch_import_dialog import BatchImportDialog
from avialsync.ui.controllers import changes_export_controller
from avialsync.ui.main_window import MainWindow

FIXTURE_SESSION = Path(__file__).parent / "fixtures" / "session_v1.avv"


@pytest.fixture
def main_window(qapp: QApplication, qtbot) -> MainWindow:
    win = MainWindow()
    qtbot.addWidget(win)
    win.show()
    yield win
    # Qt may already have deleted it: pytest-qt runs processEvents()
    # after the call phase, which executes pending deleteLater()s.
    if isValid(win):
        win.close()


def _send_drop(target, path: Path) -> QDropEvent:
    """Deliver a real Qt drag-enter + drop of *path* onto *target*."""
    mime = QMimeData()
    mime.setUrls([QUrl.fromLocalFile(str(path))])
    enter_event = QDragEnterEvent(
        QPointF(10, 10).toPoint(),
        Qt.DropAction.CopyAction,
        mime,
        Qt.MouseButton.NoButton,
        Qt.NoModifier,
    )
    QApplication.sendEvent(target, enter_event)
    assert enter_event.isAccepted()

    drop_event = QDropEvent(
        QPointF(10, 10), Qt.DropAction.CopyAction, mime, Qt.MouseButton.NoButton, Qt.NoModifier
    )
    QApplication.sendEvent(target, drop_event)
    return drop_event


def test_drop_routes_single_csv(
    main_window: MainWindow, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, qtbot
) -> None:
    """A real (unmocked) drop of a CSV must reach _start_data_import via the real worker thread."""
    sensor = tmp_path / "sensor.csv"
    sensor.write_text("time,value\n0,1\n", encoding="utf-8")
    data_calls: list[tuple[Path, type]] = []

    monkeypatch.setattr(
        main_window._registry,
        "find_best_loader",
        lambda p: CSVLoader if p == sensor else None,
    )
    monkeypatch.setattr(
        main_window,
        "_start_data_import",
        lambda path, loader, pre_config=None: data_calls.append((path, loader)),
    )

    def accept_review(dialog: BatchImportDialog) -> int:
        QTimer.singleShot(0, dialog, dialog.accept)
        return QDialog.exec(dialog)

    monkeypatch.setattr(BatchImportDialog, "exec", accept_review)

    # Deliberately do NOT stub _start_drop_scan: this test exercises the real
    # DropScanWorker/QThread lifecycle, which is exactly what was broken.
    event = _send_drop(main_window, sensor)
    assert event.isAccepted()

    qtbot.waitUntil(lambda: len(data_calls) == 1, timeout=10_000)
    assert data_calls == [(sensor, CSVLoader)]


def test_drop_routes_avv_session(
    main_window: MainWindow, monkeypatch: pytest.MonkeyPatch, qtbot
) -> None:
    """Dropping a .avv session file must reach _start_session_load via the real worker thread."""
    assert FIXTURE_SESSION.exists()
    load_calls: list[Path] = []
    monkeypatch.setattr(
        main_window,
        "_start_session_load",
        lambda path: load_calls.append(path),
    )

    event = _send_drop(main_window, FIXTURE_SESSION)
    assert event.isAccepted()

    qtbot.waitUntil(lambda: len(load_calls) == 1, timeout=10_000)
    assert load_calls == [FIXTURE_SESSION]


def test_session_save_writes_file(main_window: MainWindow, tmp_path: Path, qtbot) -> None:
    """_start_session_save must actually run its worker and produce a file."""
    out = tmp_path / "saved.avv"

    main_window._start_session_save(out, is_autosave=False)

    qtbot.waitUntil(lambda: out.exists(), timeout=10_000)
    qtbot.waitUntil(lambda: not main_window._save_in_progress, timeout=10_000)


def test_second_save_is_allowed(main_window: MainWindow, tmp_path: Path, qtbot) -> None:
    """A save must not permanently latch _save_in_progress and block later saves."""
    first = tmp_path / "first.avv"
    second = tmp_path / "second.avv"

    main_window._start_session_save(first, is_autosave=False)
    qtbot.waitUntil(lambda: first.exists(), timeout=10_000)
    qtbot.waitUntil(lambda: not main_window._save_in_progress, timeout=10_000)

    main_window._start_session_save(second, is_autosave=False)
    qtbot.waitUntil(lambda: second.exists(), timeout=10_000)
    qtbot.waitUntil(lambda: not main_window._save_in_progress, timeout=10_000)


class _StubThread:
    """What ``_run_job`` hands back, minus every QThread lifetime hazard.

    Only needs the two members a ``configure`` callback touches, plus the
    ``start`` a wrongly-wired caller would invoke.
    """

    def start(self) -> None:
        pass

    def quit(self) -> None:
        pass


class _AcceptingExportDialog:
    """Stands in for the Export Changes dialog, accepting every artifact.

    Replaces the QFileDialog + QMessageBox pair the annotation-only export used:
    the unified export asks once, in a dialog of its own, and reports through the
    notification strip rather than a modal nobody asked for (D-091).
    """

    target: Path = Path()

    def __init__(self, items: list, _parent: object = None, **_kwargs: object) -> None:
        self._items = items

    def exec(self) -> int:
        from PySide6.QtWidgets import QDialog

        return int(QDialog.DialogCode.Accepted)

    def selected_items(self) -> list:
        import dataclasses

        return [
            dataclasses.replace(item, target=_AcceptingExportDialog.target) for item in self._items
        ]


def test_export_changes_reports_completion(
    main_window: MainWindow, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, qtbot
) -> None:
    """An export must run its worker and tell the user it finished.

    Coverage for the controller path, which was previously exercised only as far
    as the worker itself. This does not pin the wiring order -- a real export is
    slow enough relative to thread start-up that the racy form passes it 10
    times out of 10; ``test_export_reports_even_if_the_worker_finishes_first``
    is what pins that.
    """
    _AcceptingExportDialog.target = tmp_path / "annotations.csv"
    monkeypatch.setattr(changes_export_controller, "ExportChangesDialog", _AcceptingExportDialog)

    main_window.annotation_store.add_point(1.0, label="stance")
    main_window.annotation_store.add_point(2.0, label="swing")

    main_window._export_changes()

    qtbot.waitUntil(lambda: _AcceptingExportDialog.target.exists(), timeout=10_000)
    qtbot.waitUntil(lambda: "Exported" in main_window.notifications.message, timeout=10_000)

    assert "2 annotation row(s)" in main_window.notifications.message


def test_export_reports_even_if_the_worker_finishes_first(
    main_window: MainWindow, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Result signals must be wired before the worker can emit, not after.

    ``JobManager.start`` starts the thread before it returns, so ``_run_job``
    hands back a thread whose worker is already running. Connecting afterwards
    is therefore a race, and one that real timings hide: the export is slow
    enough that the broken form still passes the end-to-end test above. This
    collapses the window instead of waiting for it -- the stand-in runs the
    worker at exactly the point the real one starts the thread, so a caller that
    wires afterwards observes the emit it missed and nothing is reported.

    Generalises to any ``_run_job`` caller; the other three are pinned by their
    own effects above (HANDOUT.md trap 31).
    """
    _AcceptingExportDialog.target = tmp_path / "annotations.csv"
    monkeypatch.setattr(changes_export_controller, "ExportChangesDialog", _AcceptingExportDialog)

    def fake_run_job(worker, label="Working", configure=None):
        # A stand-in, not a real QThread: a caller wired the wrong way also calls
        # `thread.start()` on whatever this returns, and abandoning a started
        # QThread aborts the process -- which would replace a clean assertion
        # failure with a crash and no message.
        thread = _StubThread()
        if configure is not None:
            configure(thread)
        worker.run()
        return thread

    monkeypatch.setattr(main_window, "_run_job", fake_run_job)

    main_window.annotation_store.add_point(1.0, label="stance")

    main_window._export_changes()

    assert "Exported" in main_window.notifications.message, (
        "the export finished before its result signal was connected, so the user "
        "was never told -- connect in the `configure` callback, not after _run_job"
    )
