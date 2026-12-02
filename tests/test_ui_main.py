"""Main Window regression tests."""

import tempfile
import threading
from pathlib import Path
from unittest.mock import MagicMock, patch

import numpy as np
import pytest
from PySide6.QtCore import QMimeData, QObject, QPointF, Qt, QThread, QUrl, Signal, Slot
from PySide6.QtGui import QDragEnterEvent, QDropEvent
from PySide6.QtWidgets import QApplication, QMessageBox, QSplitter, QWidget
from shiboken6 import isValid

from avialsync.core.session import (
    SensorEntry,
    SessionState,
    SyncProvenance,
    VideoEntry,
)
from avialsync.core.source import SessionLayout
from avialsync.core.sync import SyncFit, SyncMatch, SyncProposal
from avialsync.loaders.csv_loader import CSVLoader
from avialsync.loaders.neo_loader import NeoLoader
from avialsync.loaders.tracking_loader import TrackingLoader
from avialsync.loaders.video_standard import VideoStandardLoader
from avialsync.ui.main_window import _MAX_VIDEO_PROBES, MainWindow


@pytest.fixture
def main_window(qapp: QApplication, qtbot) -> MainWindow:
    win = MainWindow()
    qtbot.addWidget(win)
    win.show()
    qtbot.waitUntil(lambda: not win._job_manager.jobs(), timeout=5000)
    yield win
    # Qt may already have deleted it: pytest-qt runs processEvents()
    # after the call phase, which executes pending deleteLater()s.
    if isValid(win):
        win.close()


# ── Bug a: _on_annotate_requested crash ──────────────────────────────


def test_close_stops_master_tick_timer(main_window: MainWindow) -> None:
    """Closed windows must not leave precise playback timers in the Qt loop."""
    assert main_window.player._timer.isActive()

    main_window.close()

    assert not main_window.player._timer.isActive()


def test_annotate_no_attribute_error(main_window: MainWindow) -> None:
    """_on_annotate_requested must not raise with zero videos loaded."""
    main_window._on_annotate_requested()


def test_data_streams_uses_the_video_plot_native_splitter_style(
    main_window: MainWindow,
) -> None:
    """Plots and Data Streams share the same native vertical splitter treatment."""
    assert isinstance(main_window._content_splitter, QSplitter)
    assert main_window._content_splitter.widget(0) is main_window._v_splitter
    assert main_window._content_splitter.widget(1) is main_window.data_streams
    assert main_window._content_splitter.handle(1).isVisible()
    assert main_window.transport.parentWidget() is not main_window._content_splitter


def test_inspector_uses_compact_tabs_for_sources_values_messages_annotations_and_props(
    main_window: MainWindow,
) -> None:
    """The inspector preserves its panels without stacked panes consuming workspace height.

    Messages sit next to Annotations because both answer "what happened here":
    Messages from the rig's side, read-only, and Annotations from the user's.
    """
    assert main_window._left_tabs.tabText(0) == "Sources"
    assert main_window._left_tabs.tabText(1) == "Values"
    assert main_window._left_tabs.tabText(2) == "Log"
    assert main_window._left_tabs.tabText(3) == "Edits"
    menu_titles = [act.text().replace("&", "") for act in main_window.menuBar().actions()]
    assert "Edit" in menu_titles
    assert "Edits" not in menu_titles
    assert main_window._left_tabs.widget(0) is main_window.sidebar
    assert main_window._left_tabs.widget(1) is main_window.readout_panel
    assert main_window._left_tabs.widget(2) is main_window.message_panel
    assert main_window._left_tabs.widget(3) is main_window.changes_panel
    assert main_window._left_tabs.tabText(4) == "Props"
    assert main_window._left_tabs.widget(4) is main_window.props_app.tab
    assert main_window.wheel_tab.parentWidget() is not None
    assert main_window.wheel_panel.parentWidget() is not main_window.sidebar


def test_reset_session_button_requests_a_clean_workspace(main_window: MainWindow, qtbot) -> None:
    """Reset removes loaded state so the same window accepts a fresh drop."""
    from avialsync.core.timeline import TimeMap

    video_path = "/tmp/camera.mp4"
    sensor_path = "/tmp/sensor.csv"
    cache_dir = Path("/tmp/sensor_cache")
    pane = QWidget()
    main_window.video_grid.panes.append(pane)
    main_window.video_grid._paths.append(video_path)
    main_window.video_grid._pane_enabled.append(True)
    main_window.sidebar.add_video(video_path, {})
    main_window.sidebar.add_sensor(sensor_path, ["force"])
    main_window.session_runtime.path = Path("/tmp/prior.avv")
    main_window._video_fps[video_path] = 30.0
    main_window._sensor_cache_dirs[sensor_path] = cache_dir
    main_window._overlay_sources[video_path] = {}
    main_window._pose_3d_sources[sensor_path] = []
    main_window._sync_provenance.append(object())
    main_window._overview_gaps[1.0] = "Source: sensor.csv"
    main_window.session_runtime.item_labels[sensor_path] = "Force"
    main_window.plot_pane._source_time_maps[cache_dir] = TimeMap()
    main_window.annotation_store.add_point(1.0, "mark")
    main_window.message_store._by_source[sensor_path] = ()
    main_window.transport.set_source_coverage(video_path, 0.0, 2.0, "video")
    main_window.transport.set_gap_events([(1.0, "gap")])

    # The button is File → Reset Session's own action (rule 15, D-181).
    assert main_window.sidebar.btn_reset_session.action is main_window._act_reset_session
    with qtbot.waitSignal(main_window._act_reset_session.triggered):
        main_window.sidebar.btn_reset_session.click()

    assert main_window.session_runtime.path is None
    assert main_window.session_runtime.generation == 1
    assert not main_window.video_grid.panes
    assert not main_window.video_grid.pane_paths()
    assert not main_window.sidebar._video_widgets
    assert main_window.sidebar.sensor_widget(sensor_path) is None
    assert not main_window.plot_pane.channels
    assert not main_window.plot_pane._source_time_maps
    assert not main_window.annotation_store.markers
    assert not main_window.message_store._by_source
    assert not main_window._video_fps
    assert not main_window._sensor_cache_dirs
    assert not main_window._overlay_sources
    assert not main_window._pose_3d_sources
    assert not main_window._sync_provenance
    assert not main_window._overview_gaps
    assert main_window.clock.state.bounds == (0.0, 0.0)
    assert main_window.clock.state.t == 0.0
    assert not main_window.transport.overview._coverage
    assert not main_window.transport.overview._gap_events


def test_annotate_with_pane_present_no_error(main_window: MainWindow) -> None:
    """_on_annotate_requested must not raise when a pane is present.

    test_annotate_no_attribute_error missed this: with empty panes the for-loop
    body never runs. The crash lived inside the loop — pane.time_map.path raised
    AttributeError because TimeMap has no .path attribute.
    """
    from unittest.mock import MagicMock

    from avialsync.core.timeline import TimeMap

    fake_pane = MagicMock()
    fake_pane.time_map = TimeMap()  # real TimeMap — to_source() works, no .path
    fake_pane.frame_record_at.return_value = (0, 0.0)

    main_window.video_grid.panes.append(fake_pane)
    main_window.video_grid._paths.append("/fake/video.mp4")

    # Before fix: AttributeError 'TimeMap' has no attribute 'path'
    main_window._on_annotate_requested()

    # One marker must have been added to the store
    assert len(main_window.annotation_store.markers) == 1


def test_accepted_sync_mapping_updates_video_and_session(main_window: MainWindow) -> None:
    """A user-accepted proposal changes only the target TimeMap and is persisted."""
    from unittest.mock import MagicMock

    from avialsync.core.timeline import TimeMap

    pane = MagicMock()
    pane.time_map = TimeMap()
    main_window.video_grid.panes.append(pane)
    main_window.video_grid._paths.append("/fake/camera.mp4")
    proposal = SyncProposal(
        reference_id="sensor:ttl",
        target_id="/fake/camera.mp4",
        fit=SyncFit(1.25, 12.6, 0.0, 0.0, 4, 0),
        matches=(SyncMatch(0.0, 1.25, 0.0),),
        tolerance=0.01,
    )

    main_window._accept_sync_proposal("/fake/camera.mp4", proposal)

    assert pane.time_map.to_source(100.0) == pytest.approx(101.25035)
    state = main_window._build_session_state()
    assert state.videos[0].drift_ms_per_hour == pytest.approx(12.6)
    assert state.sync_provenance[0].target_id == "/fake/camera.mp4"


def test_session_restore_queues_exact_mapping_for_async_video_open(
    main_window: MainWindow, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Exact arrays survive the asynchronous gap between restore and pane creation."""
    video = tmp_path / "camera.mp4"
    video.touch()
    monkeypatch.setattr(main_window, "_load_video", lambda *_args, **_kwargs: None)
    state = SessionState(
        videos=[VideoEntry(path=str(video))],
        sync_provenance=[
            SyncProvenance(
                reference_id="trigger",
                target_id=str(video),
                offset=0.0,
                drift_ms_per_hour=0.0,
                rms_residual=0.0,
                max_residual=0.0,
                matched_count=3,
                rejected_count=0,
                tolerance=0.0,
                exact_master=np.asarray([100.0, 101.0, 102.0]),
                exact_source=np.asarray([0.0, 1.0, 2.0]),
            )
        ],
    )

    main_window._restore_session(state)

    master, source = main_window._pending_exact_mappings[str(video)]
    assert master.tolist() == [100.0, 101.0, 102.0]
    assert source.tolist() == [0.0, 1.0, 2.0]


def test_programmatic_import_completion_needs_no_progress_dialog(
    main_window: MainWindow, tmp_path: Path
) -> None:
    """D-170: programmatic imports finish through status bar, never a dialog."""
    from avialsync.core.inspection import SourceInspection
    from avialsync.core.pyramid import PyramidBuilder

    cache_dir = tmp_path / "demo_cache"
    cache_dir.mkdir()
    PyramidBuilder(cache_dir, "ttl").build_and_save(np.array([0.0, 1.0]), np.array([0.0, 1.0]))
    main_window._on_import_finished(
        "demo.csv",
        str(cache_dir),
        ["ttl"],
        (0.0, 1.0),
        SourceInspection(path="demo.csv"),
    )

    assert main_window.transport.status_line.text() == "Status: Ready · imported demo.csv"
    assert main_window.transport.status_text() == "Ready · imported demo.csv"


# ── Bug b: _start_csv_import → _start_data_import ────────────────────


def test_session_restore_calls_data_import(main_window: MainWindow) -> None:
    """Session restore with a sensor entry must call _start_data_import.

    Regression: _restore_session was calling self._start_csv_import() which
    does not exist — AttributeError on every session restore with sensors.
    """
    with tempfile.NamedTemporaryFile(suffix=".csv", delete=False) as f:
        csv_path = Path(f.name)
        f.write(b"t,x\n0.0,1.0\n1.0,2.0\n")

    state = SessionState(sensors=[SensorEntry(path=str(csv_path), channels=[])])

    with patch.object(main_window, "_start_data_import") as mock_import:
        main_window._restore_session(state)
        mock_import.assert_called_once_with(csv_path)


def test_session_restore_replays_manual_pose_role_and_camera(
    main_window: MainWindow, tmp_path: Path
) -> None:
    video = tmp_path / "camera.mp4"
    pose = tmp_path / "points.csv"
    video.touch()
    pose.touch()
    config = {"role": "overlay2d", "overlay_video": str(video), "fps": 30.0}
    state = SessionState(sensors=[SensorEntry(path=str(pose), import_config=config)])

    with patch.object(main_window, "_start_data_import") as mock_import:
        main_window._restore_session(state)

    mock_import.assert_called_once_with(pose, pre_config=config, restoring=True)


def test_loader_wizard_keeps_pose_role_chosen_in_import_review(
    main_window: MainWindow, qtbot, tmp_path: Path
) -> None:
    path = tmp_path / "points.csv"
    path.write_bytes(b"time,x\n0,1\n")
    config = {"role": "overlay2d", "overlay_video": str(tmp_path / "camera.mp4")}

    with (
        patch("avialsync.ui.import_wizard.ImportWizard") as wizard_class,
        patch.object(main_window, "_enqueue_import") as enqueue,
    ):
        wizard = wizard_class.return_value
        wizard.exec.return_value = wizard_class.DialogCode.Accepted
        wizard.config.return_value = {"time_col": "time"}
        main_window._start_data_import(path, CSVLoader, config)
        qtbot.waitUntil(lambda: enqueue.called, timeout=15_000)

    wizard_class.assert_called_once_with(path, b"time,x\n0,1\n", main_window)
    enqueue.assert_called_once_with(path, CSVLoader, {**config, "time_col": "time"})


def test_single_unclaimed_file_reaches_import_review(
    main_window: MainWindow, tmp_path: Path
) -> None:
    """An unknown file remains available for a manually chosen loader."""
    path = tmp_path / "recording.xyz"
    candidates = [(path, None, None)]

    with patch.object(main_window, "_process_drop_candidates") as review:
        main_window._on_drop_scan_finished(candidates, SessionLayout())

    review.assert_called_once_with(candidates)


@pytest.mark.parametrize("role", ["overlay2d", "pose3d_overlay2d"])
def test_single_declared_session_pair_reaches_import_review(
    main_window: MainWindow,
    tmp_path: Path,
    role: str,
) -> None:
    from avialsync.core.source import SessionItem
    from avialsync.loaders.vicon_c3d_loader import ViconC3DLoader

    video = tmp_path / "trial.avi"
    tracking = tmp_path / "trial.c3d"
    config = {"role": role, "overlay_video": str(video), "xcp_path": "trial.xcp"}
    layout = SessionLayout(
        items=[
            SessionItem(path=video, loader=VideoStandardLoader),
            SessionItem(path=tracking, loader=ViconC3DLoader, config=config),
        ]
    )
    candidates = [(video, VideoStandardLoader, {}), (tracking, ViconC3DLoader, config)]

    with (
        patch.object(main_window, "_process_drop_candidates") as review,
        patch.object(main_window, "_route_import_candidate") as route,
    ):
        main_window._on_drop_scan_finished(candidates, layout)

    review.assert_called_once_with(candidates)
    route.assert_not_called()


@pytest.mark.parametrize(
    ("suffix", "loader_class", "target"),
    [
        (".mp4", VideoStandardLoader, "video"),
        (".cine", VideoStandardLoader, "video"),
        (".csv", CSVLoader, "data"),
        (".tracking", TrackingLoader, "data"),
        (".nix", NeoLoader, "data"),
    ],
)
def test_drop_routing_uses_loader_capability(
    main_window: MainWindow,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    suffix: str,
    loader_class: type,
    target: str,
) -> None:
    """Dropped files route by registered source type, not a suffix allow-list."""
    from avialsync.engine.drop_worker import DropScanWorker

    path = tmp_path / f"recording{suffix}"
    path.touch()
    monkeypatch.setattr(
        "avialsync.core.registry.LoaderRegistry.find_best_loader",
        lambda _registry, _path: loader_class,
    )
    worker = DropScanWorker([path], main_window._registry)
    candidates = worker._collect_drop_candidates(path)
    # The worker might append `_is_frame_indexed: True` if TimeSeriesSource, so
    # don't assert config is strictly None
    assert len(candidates) == 1
    assert candidates[0][0] == path
    assert candidates[0][1] == loader_class


def test_drop_directory_routes_each_supported_child(
    main_window: MainWindow, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A generic directory falls back to capability-routing its direct children."""
    from avialsync.engine.drop_worker import DropScanWorker

    video = tmp_path / "camera.anyvideo"
    sensor = tmp_path / "sensor.anysensor"
    video.touch()
    sensor.touch()

    def find_loader(_registry, path: Path):
        return VideoStandardLoader if path == video else CSVLoader if path == sensor else None

    monkeypatch.setattr("avialsync.core.registry.LoaderRegistry.find_best_loader", find_loader)
    worker = DropScanWorker([tmp_path], main_window._registry)
    candidates = worker._collect_drop_candidates(tmp_path)
    assert len(candidates) == 2
    paths = {c[0] for c in candidates}
    assert paths == {video, sensor}
    for _, _loader_cls, config in candidates:
        assert config is None


def test_video_load_keeps_worker_alive_until_thread_finishes(
    main_window: MainWindow, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Video workers need an explicit owner after being moved to a QThread."""

    class _IdleWorker(QObject):
        opened = Signal(str, object, str)
        error = Signal(str, str)
        cancelled = Signal()

        def __init__(self, path: Path, config: dict | None = None) -> None:
            super().__init__()
            self.path = path

        @Slot()
        def run(self) -> None:
            return

    monkeypatch.setattr("avialsync.engine.video_worker.VideoOpenWorker", _IdleWorker)

    main_window._load_video(Path("camera.mp4"))

    assert len(main_window.video_load_state.active_probes) == 1
    assert len(main_window._job_manager.jobs()) == 1
    for thread in main_window.video_load_state.active_probes:
        thread.quit()
        assert thread.wait(1_000)


def test_video_probes_run_bounded_in_parallel(
    main_window: MainWindow, monkeypatch: pytest.MonkeyPatch, qtbot
) -> None:
    """Metadata probes overlap up to the bound; they are independent per file.

    Serialising them made a four-camera session pay four probe latencies in a
    row.  Native *pane* construction is the part that must stay one at a time
    (see test_video_panes_are_built_one_at_a_time_in_request_order).
    """
    started: list[Path] = []
    release = threading.Event()

    class _IdleWorker(QObject):
        opened = Signal(str, object, str)
        error = Signal(str, str)
        cancelled = Signal()

        def __init__(self, path: Path, config: dict | None = None) -> None:
            super().__init__()
            self.path = path

        @Slot()
        def run(self) -> None:
            started.append(self.path)
            release.wait(timeout=2.0)
            self.cancelled.emit()

    monkeypatch.setattr("avialsync.engine.video_worker.VideoOpenWorker", _IdleWorker)
    paths = [Path(f"camera_{index}.mp4") for index in range(5)]
    for path in paths:
        main_window._load_video(path)

    qtbot.waitUntil(lambda: len(started) == _MAX_VIDEO_PROBES, timeout=2_000)
    # Bounded: the remaining files wait rather than spawning a probe each.
    assert len(main_window.video_load_state.active_probes) == _MAX_VIDEO_PROBES
    assert len(main_window.video_load_state.pending) == len(paths) - _MAX_VIDEO_PROBES

    release.set()

    qtbot.waitUntil(lambda: len(started) == len(paths), timeout=4_000)
    qtbot.waitUntil(lambda: not main_window.video_load_state.active_probes, timeout=4_000)
    assert not main_window.video_load_state.pending


def test_video_panes_are_built_one_at_a_time_in_request_order(
    main_window: MainWindow, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Probes finish out of order; panes must not (D-040)."""
    built: list[str] = []
    monkeypatch.setattr(
        MainWindow,
        "_create_video_pane",
        lambda self, path, loader, media: (
            built.append(path),
            setattr(self.video_load_state, "pane_initializing", path),
        )[0],
    )
    main_window.video_load_state.request_order = ["a.mp4", "b.mp4", "c.mp4"]

    # "b" probes first — it must still wait for "a".
    main_window._on_video_opened("b.mp4", object(), "b.mp4")
    assert built == []

    main_window._on_video_opened("a.mp4", object(), "a.mp4")
    assert built == ["a.mp4"]
    assert main_window.video_load_state.pane_initializing == "a.mp4"

    # Only when "a" reports ready does "b" get built — never two at once.
    main_window._on_video_pane_ready()
    assert built == ["a.mp4", "b.mp4"]
    assert main_window.video_load_state.pane_initializing == "b.mp4"

    main_window._on_video_pane_ready()
    assert built == ["a.mp4", "b.mp4"]  # "c" has not probed yet
    assert main_window.video_load_state.request_order == ["c.mp4"]


def test_a_failed_probe_does_not_block_later_panes(
    main_window: MainWindow, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One unreadable file must not strand every file queued behind it."""
    built: list[str] = []
    monkeypatch.setattr(
        MainWindow,
        "_create_video_pane",
        lambda self, path, loader, media: (
            built.append(path),
            setattr(self.video_load_state, "pane_initializing", path),
        )[0],
    )
    monkeypatch.setattr(QMessageBox, "critical", lambda *args, **kwargs: None)
    main_window.video_load_state.request_order = ["broken.mp4", "good.mp4"]
    main_window._on_video_opened("good.mp4", object(), "good.mp4")

    main_window._on_video_open_error("broken.mp4", "unreadable")

    assert built == ["good.mp4"]


def test_multiple_data_imports_are_serialized(
    main_window: MainWindow, qtbot, tmp_path: Path
) -> None:
    """Demo sensor, ephys, and tracking imports must not replace one another's workers."""
    first = tmp_path / "first.csv"
    second = tmp_path / "second.csv"
    first.write_text("time,value\n0,1\n1,2\n", encoding="utf-8")
    second.write_text("time,value\n0,3\n1,4\n", encoding="utf-8")
    config = {"time_col": "time", "time_unit": "s", "separator": ","}

    main_window._enqueue_import(first, CSVLoader, config)
    main_window._enqueue_import(second, CSVLoader, config)

    qtbot.waitUntil(
        lambda: str(first) in main_window._inspections and str(second) in main_window._inspections,
        timeout=10_000,
    )


def test_drop_real_video_completes_async_open(
    main_window: MainWindow, qtbot, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A dropped video must complete its real worker lifecycle without closing the app."""
    video = Path("tests/fixtures/videos/camera_1.mp4")
    assert video.exists()
    pane = MagicMock()
    widget_threads: list[bool] = []

    def add_pane(*args, **kwargs):
        widget_threads.append(QThread.currentThread() == QApplication.instance().thread())
        return pane

    monkeypatch.setattr(main_window.video_grid, "add_pane", add_pane)
    monkeypatch.setattr(main_window.sidebar, "add_video", lambda *args: None)
    monkeypatch.setattr(main_window.sidebar, "set_video_loader", lambda *args: None)
    monkeypatch.setattr(main_window.sidebar, "set_video_pane", lambda *args: None)
    monkeypatch.setattr(main_window.sidebar, "set_video_inspection", lambda *args: None)
    monkeypatch.setattr(main_window, "_recompute_bounds", lambda *args: None)

    main_window._load_video(video)

    qtbot.waitUntil(lambda: not main_window.video_load_state.active_probes, timeout=10_000)
    assert str(video) in main_window._video_fps
    assert widget_threads == [True]
    pane.set_vfr.assert_called_once_with(False)


def test_video_sidebar_summary_receives_probed_codec(
    main_window: MainWindow, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A successfully probed video must not fall back to UNKNOWN in the sidebar."""
    from unittest.mock import MagicMock

    from avialsync.loaders.video_standard import VideoStandardLoader

    loader = VideoStandardLoader()
    loader._codec = "h264"
    loader._duration = 10.0
    loader._fps = 30.0
    loader._file_size = 12_345_678
    pane = MagicMock()
    metadata: dict[str, object] = {}
    monkeypatch.setattr(main_window.video_grid, "add_pane", lambda *_args, **_kwargs: pane)
    monkeypatch.setattr(
        main_window.sidebar,
        "add_video",
        lambda _path, values: metadata.update(values),
    )
    monkeypatch.setattr(main_window.sidebar, "set_video_loader", lambda *_args: None)
    monkeypatch.setattr(main_window.sidebar, "set_video_pane", lambda *_args: None)
    monkeypatch.setattr(main_window.sidebar, "set_video_inspection", lambda *_args: None)
    monkeypatch.setattr(main_window, "_recompute_bounds", lambda *_args: None)
    synchronize_pane = MagicMock()
    monkeypatch.setattr(main_window.player, "seek", synchronize_pane)

    main_window._on_video_opened("camera.mp4", loader, "camera.mp4")

    assert metadata["codec"] == "h264"
    assert metadata["file_size_bytes"] == 12_345_678
    pane.set_video_metadata.assert_called_once_with(loader.video_metadata())
    synchronize_pane.assert_called_once_with(main_window.clock.state.t, exact=True)


def test_video_coverage_is_projected_onto_master_time(main_window: MainWindow, monkeypatch) -> None:
    """Evidence spans must reflect source offset/drift, never raw media time."""
    from unittest.mock import MagicMock

    coverage = MagicMock()
    monkeypatch.setattr(main_window.transport, "set_source_coverage", coverage)

    main_window._set_video_coverage("camera.mp4", (0.0, 10.0), offset=1.0, drift_ms_per_hour=0.0)

    # No session grouped it, so it keeps a lane of its own ("" group).
    coverage.assert_called_once_with("camera.mp4", -1.0, 9.0, "video", "")


def test_real_drop_event_reviews_sensor_file(
    main_window: MainWindow, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, qtbot
) -> None:
    """A supported single-file drop still opens review without closing the window."""
    from avialsync.engine.drop_worker import DropScanWorker
    from avialsync.loaders.csv_loader import CSVLoader

    sensor = tmp_path / "sensor.csv"
    sensor.write_text("time,value\n0,1\n", encoding="utf-8")
    data_calls: list[tuple[Path, type]] = []
    review_calls: list[list[tuple[Path, type | None, dict | None]]] = []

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
    monkeypatch.setattr(main_window, "_process_drop_candidates", review_calls.append)

    def sync_start_drop_scan(paths):
        worker = DropScanWorker(paths, main_window._registry)
        candidates = worker._collect_drop_candidates(paths[0])
        main_window._on_drop_scan_finished(candidates, SessionLayout())

    monkeypatch.setattr(main_window, "_start_drop_scan", sync_start_drop_scan)

    mime = QMimeData()
    mime.setUrls([QUrl.fromLocalFile(str(sensor))])
    enter_event = QDragEnterEvent(
        QPointF(10, 10).toPoint(),
        Qt.DropAction.CopyAction,
        mime,
        Qt.MouseButton.NoButton,
        Qt.NoModifier,
    )
    QApplication.sendEvent(main_window, enter_event)
    assert enter_event.isAccepted()
    event = QDropEvent(
        QPointF(10, 10), Qt.DropAction.CopyAction, mime, Qt.MouseButton.NoButton, Qt.NoModifier
    )

    QApplication.sendEvent(main_window, event)

    assert event.isAccepted()
    assert main_window.isVisible()
    assert len(review_calls) == 1
    assert [(path, loader) for path, loader, _ in review_calls[0]] == [(sensor, CSVLoader)]
    assert data_calls == []


def test_drop_over_video_grid_forwards_to_import_review(
    main_window: MainWindow, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, qtbot
) -> None:
    """A single supported file dropped over video reaches the same review dialog."""
    from avialsync.engine.drop_worker import DropScanWorker
    from avialsync.loaders.csv_loader import CSVLoader

    sensor = tmp_path / "sensor.csv"
    sensor.write_text("time,value\n0,1\n", encoding="utf-8")
    data_calls: list[tuple[Path, type]] = []
    review_calls: list[list[tuple[Path, type | None, dict | None]]] = []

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
    monkeypatch.setattr(main_window, "_process_drop_candidates", review_calls.append)

    def sync_start_drop_scan(paths):
        worker = DropScanWorker(paths, main_window._registry)
        candidates = worker._collect_drop_candidates(paths[0])
        main_window._on_drop_scan_finished(candidates, SessionLayout())

    monkeypatch.setattr(main_window, "_start_drop_scan", sync_start_drop_scan)

    mime = QMimeData()
    mime.setUrls([QUrl.fromLocalFile(str(sensor))])
    enter_event = QDragEnterEvent(
        QPointF(10, 10).toPoint(),
        Qt.DropAction.CopyAction,
        mime,
        Qt.MouseButton.NoButton,
        Qt.NoModifier,
    )
    QApplication.sendEvent(main_window.video_grid, enter_event)
    assert enter_event.isAccepted()
    drop_event = QDropEvent(
        QPointF(10, 10), Qt.DropAction.CopyAction, mime, Qt.MouseButton.NoButton, Qt.NoModifier
    )

    QApplication.sendEvent(main_window.video_grid, drop_event)

    assert drop_event.isAccepted()
    assert main_window.isVisible()
    assert len(review_calls) == 1
    assert [(path, loader) for path, loader, _ in review_calls[0]] == [(sensor, CSVLoader)]
    assert data_calls == []


def test_frame_step_walks_samples_when_only_data_is_loaded(
    main_window: MainWindow, qtbot, tmp_path: Path
) -> None:
    """Every control a video session has works on data alone: one step, one sample."""
    from avialsync.core.inspection import SourceInspection
    from avialsync.core.pyramid import PyramidBuilder

    cache_dir = tmp_path / "signal_cache"
    cache_dir.mkdir()
    times = np.arange(0.0, 5.0, 0.01)
    PyramidBuilder(cache_dir, "signal").build_and_save(times, np.sin(times))
    main_window._on_import_finished(
        "signal.csv", str(cache_dir), ["signal"], (0.0, 4.99), SourceInspection(path="signal.csv")
    )
    qtbot.waitUntil(lambda: bool(main_window.plot_pane.channels), timeout=5000)
    main_window.player.seek(1.0, exact=True)
    main_window.transport.frame_step_requested.emit(1)
    assert main_window.clock.state.t == pytest.approx(1.01, abs=1e-6)
    main_window.transport.frame_step_requested.emit(-1)
    main_window.transport.frame_step_requested.emit(-1)
    assert main_window.clock.state.t == pytest.approx(0.99, abs=1e-6)
