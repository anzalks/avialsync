"""Regression tests for audit UI, detachment, lifecycle, undo, and theme fixes."""

from __future__ import annotations

import ast
from pathlib import Path
from unittest.mock import MagicMock

import numpy as np
import pyqtgraph as pg
import pytest
from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QAction, QKeySequence
from PySide6.QtWidgets import QApplication, QWidget
from shiboken6 import isValid

from avialsync.core.channel_reader import ChannelKey
from avialsync.core.inspection import SourceInspection
from avialsync.core.point_edits import PointKey, PointMove
from avialsync.core.pyramid import PyramidBuilder
from avialsync.core.session import ImagingEntry, SensorEntry, SessionState, VideoEntry
from avialsync.core.timeline import TimeMap
from avialsync.demo import DemoData, DemoLaunch
from avialsync.loaders.camera_timing import CameraFrameTiming
from avialsync.ui import recovery
from avialsync.ui.annotation_grid_export import AnnotatedFramesExportWorker
from avialsync.ui.camera_timing_apply import CameraTimingProbeWorker, apply_camera_frame_timing
from avialsync.ui.camera_timing_dialog import CameraTimingDialog
from avialsync.ui.controllers import (
    cache_controller,
    calibration_controller,
    point_edit_controller,
    session_controller,
    sources_controller,
    window_shortcuts,
)
from avialsync.ui.inspector_nav import InspectorNav
from avialsync.ui.main_window import MainWindow
from avialsync.ui.menus import view as view_menu
from avialsync.ui.plot_modes import _HEATMAP_LUT, populate_heatmap_item
from avialsync.ui.stimulus_grid_dialog import (
    StimulusEventSourceOption,
    StimulusGridDialog,
)
from avialsync.ui.sync_wizard import SyncWizard
from avialsync.ui.tracking_3d_pane import BoneMode
from avialsync.ui.video_overlay import PaintCanvas


@pytest.fixture(autouse=True)
def isolated_recovery(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    rec = tmp_path / "recovery"
    rec.mkdir()
    monkeypatch.setattr(recovery, "recovery_dir", lambda: rec)
    yield rec


@pytest.fixture
def window(qapp: QApplication, qtbot) -> MainWindow:
    win = MainWindow()
    qtbot.addWidget(win)
    win.show()
    yield win
    if isValid(win):
        win.close()


def _write_cached_channel(tmp_path: Path, name: str, times: np.ndarray, values: np.ndarray) -> Path:
    cache_dir = tmp_path / f"pyr_{name}"
    cache_dir.mkdir(parents=True, exist_ok=True)
    PyramidBuilder(cache_dir, name).build_and_save(times, values)
    return cache_dir


def test_inspector_nav_preserves_index_and_emits_when_popped(qapp: QApplication, qtbot) -> None:
    nav = InspectorNav()
    qtbot.addWidget(nav)
    p0, p1 = QWidget(), QWidget()
    nav.addTab(p0, "Sources", icon="sources")
    nav.addTab(p1, "Values", icon="values")

    placeholder = QWidget()
    popped = nav.swap_page_widget(1, placeholder)
    assert popped is p1
    assert nav.indexOf(p1) == 1

    activated: list[int] = []
    nav.popped_page_activated.connect(activated.append)
    nav.setCurrentWidget(p1)
    assert activated == [1]
    # Re-selecting the already-current popped slot also raises the detached window.
    nav.setCurrentIndex(1)
    assert activated == [1, 1]


def test_detached_camera_fullscreen_and_visibility_forwarding(window: MainWindow, qtbot) -> None:
    from avialsync.ui.video_pane import VideoPane

    grid = window.video_grid
    p1, p2 = "/tmp/cam1.mp4", "/tmp/cam2.mp4"
    pane1 = VideoPane(grid)
    pane2 = VideoPane(grid)
    try:
        grid.panes = [pane1, pane2]
        grid._paths = [p1, p2]
        grid._pane_enabled = [True, True]

        fs_requests: list[str] = []
        vis_requests: list[tuple[str, bool]] = []
        grid.detached_fullscreen_requested.connect(fs_requests.append)
        grid.detached_visibility_changed.connect(lambda p, v: vis_requests.append((p, v)))

        grid.set_pane_detached(p1, True)
        # Pathless fullscreen skips detached p1 and targets in-grid p2.
        grid.toggle_fullscreen(None)
        assert grid._fullscreen_pane is pane2
        grid.toggle_fullscreen(None)
        assert grid._fullscreen_pane is None

        # Explicit fullscreen on detached p1 emits signal without setting _fullscreen_pane.
        grid.toggle_fullscreen(p1)
        assert grid._fullscreen_pane is None
        assert fs_requests == [p1]

        grid.set_pane_visible(p1, False)
        assert vis_requests == [(p1, False)]
    finally:
        grid.shutdown()


def test_video_pane_decode_failed_clears_seeking(window: MainWindow) -> None:
    from avialsync.ui.video_pane import VideoPane

    pane = VideoPane(window)
    pane._seek_id = 7
    pane.is_seeking = True
    pane._on_decode_failed(6)
    assert pane.is_seeking is True
    pane._on_decode_failed(7)
    assert pane.is_seeking is False
    pane.close()


def test_heatmap_transparent_gaps_and_midpoint_envelope(qapp: QApplication, qtbot) -> None:
    pw = pg.PlotWidget()
    qtbot.addWidget(pw)
    # Interleaved pyramid envelope pairs (t, t) -> (vmin, vmax) split by a NaN gap at t=2.5.
    xs = np.array([0.0, 0.0, 1.0, 1.0, 2.5, 4.0, 4.0, 5.0, 5.0], dtype=np.float64)
    ys = np.array([0.0, 0.0, 0.0, 10.0, np.nan, 10.0, 10.0, 10.0, 10.0], dtype=np.float64)
    fake_ch = MagicMock()
    fake_ch.curve.getData.return_value = (xs, ys)

    img = populate_heatmap_item(pw.getPlotItem(), [fake_ch], ["sig"], 5.0, _HEATMAP_LUT)
    assert img.image is not None
    assert _HEATMAP_LUT.shape == (256, 4)
    assert int(_HEATMAP_LUT[0, 3]) == 0
    assert int(_HEATMAP_LUT[255, 3]) == 255
    # Bin inside the (1.0, 4.0) NaN gap stays at index 0 (transparent), not bridged.
    assert int(img.image[128, 0]) == 0
    # Duplicate-time envelope (0.0, 10.0) at t=1.0 collapses to midpoint 5.0 -> mid LUT (~128).
    t1_bin = int(round(1.0 / 5.0 * 255))
    assert 100 <= int(img.image[t1_bin, 0]) <= 156


def test_blinker_idle_skip_and_master_time_guard(window: MainWindow, tmp_path: Path) -> None:
    # At startup and when no blinker channels are selected, _blinker is None (no 60 Hz polling).
    assert window.video_grid._blinker is None

    canvas = PaintCanvas()
    called: list[float] = []
    canvas.set_blinker_source(lambda t: (called.append(t), [(255, 0, 0)])[1])
    canvas.t = 42.0  # source-local time
    # Before master time is published, _resolve_blinkers never queries with source-local t.
    assert canvas._resolve_blinkers() == []
    assert called == []
    canvas.set_master_time(1.25)
    assert canvas._resolve_blinkers() == [(255, 0, 0)]
    assert called[-1] == pytest.approx(1.25)

    # Selecting and clearing a blinker channel dynamically toggles video_grid._blinker.
    window.stimulus_blinkers.set_selected(ChannelKey("s.csv", "ttl"), True)
    assert window.video_grid._blinker is not None
    window.stimulus_blinkers.forget_source("s.csv")
    assert window.video_grid._blinker is None


def test_demo_launch_aborts_after_session_reset(
    window: MainWindow, monkeypatch: pytest.MonkeyPatch
) -> None:
    launch = DemoLaunch(window, show_splash=False)
    loaded: list[object] = []
    monkeypatch.setattr("avialsync.demo.load_demo", lambda *a: loaded.append(a))
    window._demo_launch = launch

    session_controller.reset_session(window)
    fake = DemoData(
        videos=(Path("a.mp4"), Path("b.mp4"), Path("c.mp4"), Path("d.mp4")),
        sensors=Path("s.csv"),
        ephys=Path("e.csv"),
        tracking=Path("p.csv"),
    )
    launch._on_finished(fake)
    launch._begin_demo_load(fake)
    assert loaded == []


def test_reset_session_clears_3d_pane_calibration_dialogs_and_readouts(
    window: MainWindow, qtbot
) -> None:
    window.tracking_3d_pane.set_skeleton([("head", "paw")])
    window.tracking_3d_pane.set_bone_mode(BoneMode.OFF)
    window.tracking_3d_pane.bone_thickness.setValue(2.5)
    window.tracking_3d_pane.set_up_axis(1, True)
    window.readout_panel.set_camera_frame_records([("cam1.mp4", 12, 0.4)])

    timing_dlg = CameraTimingDialog(window)
    timing_dlg.show()
    wizard = SyncWizard([], [], window)
    wizard.show()
    window._sync_wizard = wizard

    session_controller.reset_session(window)
    QApplication.processEvents()

    assert window.tracking_3d_pane.canvas.declared_skeleton == []
    assert window.tracking_3d_pane.bone_combo.currentData() == BoneMode.AUTO
    assert window.tracking_3d_pane.bone_thickness.value() == pytest.approx(0.0)
    assert (window.tracking_3d_pane.canvas.up_axis, window.tracking_3d_pane.canvas.up_inverted) == (
        2,
        False,
    )
    assert window.readout_panel._cam_rows == []
    assert window._sync_wizard is None


def test_quiet_calibration_rechecks_after_generation_bump(
    window: MainWindow, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[int] = []
    monkeypatch.setattr(
        calibration_controller.rig_paths,
        "open_videos",
        lambda _ctx: ["/tmp/a.mp4", "/tmp/b.mp4"],
    )
    monkeypatch.setattr(
        calibration_controller.rig_paths,
        "pose3d_dir",
        lambda _ctx: (calls.append(1), None)[1],
    )
    calibration_controller.calibration_quietly(window)
    calibration_controller.calibration_quietly(window)
    assert len(calls) == 1
    window.session_runtime.generation += 1
    calibration_controller.calibration_quietly(window)
    assert len(calls) == 2


def test_camera_timing_off_thread_probe_and_undo_restores_timebase(
    window: MainWindow, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    timing_file = tmp_path / "Webcam-relative times.txt"
    timing_file.write_text(
        "0\t0\t01-02-2026;10:00:00.000\n"
        "1\t33\t01-02-2026;10:00:00.033\n"
        "2\t66\t01-02-2026;10:00:00.066\n",
        encoding="utf-8",
    )
    probed: list[CameraFrameTiming] = []
    worker = CameraTimingProbeWorker(
        1,
        tmp_path / "Webcam.avi",
        timing_file,
        unit="aol_relative_ms",
        nominal_fps=30.0,
        single_column=False,
    )
    worker.finished.connect(lambda _req, res: probed.append(res))
    worker.run()
    assert len(probed) == 1
    assert probed[0].folder_epoch_probed is True

    cam = str(tmp_path / "Webcam.avi")
    pane = MagicMock()
    pane.time_map = (
        window.clock.time_map_for(cam) if hasattr(window.clock, "time_map_for") else None
    )

    pane.time_map = TimeMap()
    pane.has_footage_at_master.return_value = True
    pane.frame_record_at.return_value = (0, 0.0)
    window.video_grid.panes = [pane]
    window.video_grid._paths = [cam]
    window._video_frame_times[cam] = np.array([0.0, 0.033, 0.066], dtype=np.float64)
    window._video_source_bounds[cam] = (0.0, 0.066)

    # UI-thread apply must NOT call shared_aol_folder_epoch when worker already probed it.
    monkeypatch.setattr(
        "avialsync.ui.camera_timing_apply.shared_aol_folder_epoch",
        lambda _p: (_ for _ in ()).throw(AssertionError("UI-thread disk I/O forbidden")),
    )
    assert apply_camera_frame_timing(window, cam, probed[0]) is True
    assert cam in window.timebase.declared_epochs
    assert window.session_start_time > 0.0

    # Undo restores empty declared_epochs, 0.0 base_offset, and 0.0 session_start_time.
    window.document.undo(window._mutations)
    assert cam not in window.timebase.declared_epochs
    assert window.timebase.base_offsets.get(cam, 0.0) == pytest.approx(0.0)
    assert window.session_start_time == pytest.approx(0.0)

    # Redo re-installs declared_epochs and session_start_time.
    window.document.redo(window._mutations)
    assert cam in window.timebase.declared_epochs
    assert window.session_start_time > 0.0
    window.video_grid.panes.clear()
    window.video_grid._paths.clear()


def test_overlay_per_camera_override_and_point_shown_as_undo(
    window: MainWindow, tmp_path: Path
) -> None:
    cam = str(tmp_path / "cam1.mp4")
    assert not window.overlay_state.has_override("camera.name", cam)
    view_menu.overlay_toggled(window, "camera.name", False, camera=cam)
    assert window.overlay_state.has_override("camera.name", cam)
    assert window.overlay_state.is_visible("camera.name", cam) is False

    # Undoing the first per-camera override restores inheritance (no override), not True override.
    window.document.undo(window._mutations)
    assert not window.overlay_state.has_override("camera.name", cam)

    # Tracked point shown_as provenance survives second move + undo.
    key = PointKey(str(tmp_path / "pose.csv"), "col_a", 5)
    point_edit_controller.on_tracked_point_moved(
        window, PointMove(key=key, before=None, after=(10.0, 20.0), shown_as="mouseA_paw")
    )
    point_edit_controller.on_tracked_point_moved(
        window, PointMove(key=key, before=(10.0, 20.0), after=(30.0, 40.0), shown_as="mouseB_paw")
    )
    assert window.point_edits.shown_as(key) == "mouseB_paw"
    window.document.undo(window._mutations)
    assert window.point_edits.get(key) == pytest.approx((10.0, 20.0))
    assert window.point_edits.shown_as(key) == "mouseA_paw"


def test_source_removal_prunes_inspections_blinkers_and_imaging_cache_sources(
    window: MainWindow, tmp_path: Path
) -> None:
    sensor = str(tmp_path / "sens.csv")
    window._inspections[sensor] = SourceInspection(path=sensor)
    window._sensor_cache_dirs[sensor] = tmp_path
    window.stimulus_blinkers.set_selected((sensor, "ttl"), True)
    sources_controller.on_sensor_remove_requested(window, sensor)
    assert sensor not in window._inspections
    assert window.stimulus_blinkers.channels() == ()

    state = SessionState(
        videos=[VideoEntry(path="/v.mp4")],
        sensors=[SensorEntry(path="/s.csv", channels=[])],
        imaging=[ImagingEntry(path="/stack.tif", loader_id="tiff")],
    )
    assert "/stack.tif" in cache_controller.loaded_sources(state)


def test_stimulus_grid_dialog_theme_cvd_and_worker_cancel(
    qapp: QApplication, qtbot, tmp_path: Path
) -> None:
    src = StimulusEventSourceOption(label="TTL", times=(1.0, 2.0, 3.0))
    dlg = StimulusGridDialog([], event_sources=(src,))
    qtbot.addWidget(dlg)
    # Deselect event 1 (2.0 s) so both selected and unselected lines are drawn.
    item = dlg.event_table.item(1, 0)
    assert item is not None
    item.setCheckState(Qt.CheckState.Unchecked)

    lines = [it for it in dlg.timeline.items() if isinstance(it, pg.InfiniteLine)]
    styles = {it.pen.style() for it in lines}
    assert Qt.PenStyle.SolidLine in styles
    assert Qt.PenStyle.DotLine in styles

    fake_scan = MagicMock()
    fake_timeline = MagicMock()
    dlg._scan_worker = fake_scan
    dlg._timeline_worker = fake_timeline
    dlg.changeEvent(QEvent(QEvent.Type.PaletteChange))
    dlg.reject()
    fake_scan.cancel.assert_called_once()
    fake_timeline.cancel.assert_called_once()


def test_letter_shortcuts_refresh_and_cli_timers_and_worker_cancelled(
    window: MainWindow, tmp_path: Path
) -> None:
    act = QAction("Custom test command", window)
    act.setShortcut(QKeySequence("Z"))
    letters = set(window._letter_shortcuts)
    window_shortcuts.refresh_letter_shortcuts([*window._all_actions, act], letters)
    assert "z" in letters

    # AnnotatedFramesExportWorker exposes cancelled signal and emits it when cancelled.
    worker = AnnotatedFramesExportWorker((), (), (), tmp_path)
    cancelled: list[bool] = []
    worker.cancelled.connect(lambda: cancelled.append(True))
    worker.cancel()
    worker.run()
    assert cancelled == [True]

    # Every QTimer.singleShot in __main__.py passes a QObject receiver (3 args).
    main_py = Path("src/avialsync/__main__.py")
    tree = ast.parse(main_py.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "singleShot"
        ):
            assert len(node.args) == 3, f"2-arg QTimer.singleShot at line {node.lineno}"
