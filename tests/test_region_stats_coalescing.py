"""A/B region statistics coalesce pin edits and read only the rows Values can show."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from PySide6.QtWidgets import QApplication
from shiboken6 import isValid

from avialsync.ui import recovery
from avialsync.ui.controllers import export_controller
from avialsync.ui.main_window import MainWindow
from avialsync.ui.readout_panel import _MAX_WIDGET_ROWS


@pytest.fixture
def window(qapp: QApplication, qtbot, tmp_path, monkeypatch) -> MainWindow:
    monkeypatch.setattr(recovery, "recovery_dir", lambda: tmp_path)
    win = MainWindow()
    qtbot.addWidget(win)
    win.show()
    yield win
    if isValid(win):
        win.close()


def test_a_pin_gesture_starts_one_stats_job_over_visible_rows_only(
    window: MainWindow, qtbot, monkeypatch: pytest.MonkeyPatch
) -> None:
    rows = [
        SimpleNamespace(reader=f"r{index}", visible=index % 2 == 0)
        for index in range(2 * _MAX_WIDGET_ROWS + 10)
    ]
    monkeypatch.setattr(window.plot_pane, "channels", rows)
    monkeypatch.setattr(
        export_controller.ReaderReference, "from_reader", classmethod(lambda cls, r: r)
    )
    started: list[Any] = []
    monkeypatch.setattr(window, "_run_job", lambda worker, **_kw: started.append(worker))

    export_controller.start_region_stats(window, 1.0, 2.0)
    export_controller.start_region_stats(window, 1.0, 3.0)
    export_controller.start_region_stats(window, 1.0, 4.0)
    assert started == []  # nothing runs while the gesture is still arriving

    qtbot.waitUntil(lambda: bool(started), timeout=2_000)
    qtbot.wait(100)
    assert len(started) == 1
    worker = started[0]
    assert (worker._t0, worker._t1) == (1.0, 4.0)
    assert worker._request_id == window._region_stats_request
    assert len(worker._readers) == _MAX_WIDGET_ROWS
    assert all(int(ref[1:]) % 2 == 0 for ref in worker._readers)


def test_clearing_the_range_cancels_a_pending_stats_job(
    window: MainWindow, qtbot, monkeypatch: pytest.MonkeyPatch
) -> None:
    started: list[Any] = []
    monkeypatch.setattr(window, "_run_job", lambda worker, **_kw: started.append(worker))
    export_controller.start_region_stats(window, 1.0, 2.0)
    export_controller.start_region_stats(window, 2.0, 2.0)
    qtbot.wait(150)
    assert started == []


def test_a_window_closed_while_stats_are_pending_starts_no_job(
    window: MainWindow, qtbot, monkeypatch: pytest.MonkeyPatch
) -> None:
    started: list[Any] = []
    monkeypatch.setattr(window, "_run_job", lambda worker, **_kw: started.append(worker))
    export_controller.start_region_stats(window, 1.0, 2.0)
    window.hide()
    qtbot.wait(150)
    assert started == []
