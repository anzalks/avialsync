"""Regression tests for architecture, worker lifecycle, overlay, and accessibility tightening."""

from __future__ import annotations

import csv
import os
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import av
import numpy as np
import pytest
from PySide6.QtCore import QObject, QRectF, QTimer
from PySide6.QtGui import QColor, QImage, QPainter
from PySide6.QtWidgets import (
    QApplication,
    QDoubleSpinBox,
    QFormLayout,
    QLabel,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)
from shiboken6 import isValid

from avialsync.core import annotation_io, cache_leases
from avialsync.core.channel_store import safe_channel_stem
from avialsync.core.errors import ExportError, FileUnreadableError
from avialsync.core.pose import PosePoint, PoseSchema
from avialsync.core.pyramid import PyramidBuilder
from avialsync.demo import (
    _ABANDONED_DEMO,
    DemoData,
    DemoGenerationWorker,
    DemoLaunch,
    DemoProgressDialog,
    _generate_video,
)
from avialsync.engine.stimulus_grid_worker import StimulusTimelineWorker
from avialsync.ui import annotations, diagnostics, pose_suspects, recovery
from avialsync.ui.accessibility import apply_accessibility, derive_name, unnamed_widgets
from avialsync.ui.controllers import export_controller
from avialsync.ui.main_window import MainWindow
from avialsync.ui.pose_overlay_extras import _loupe_target_rect
from avialsync.ui.video_overlay import OverlayTrack, PaintCanvas


@pytest.fixture(autouse=True)
def isolated_recovery_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    target = tmp_path / "appdata"
    target.mkdir()
    monkeypatch.setattr(recovery, "recovery_dir", lambda: target)
    yield target


@pytest.fixture
def window(qapp: QApplication, qtbot) -> MainWindow:
    win = MainWindow()
    qtbot.addWidget(win)
    win.show()
    qtbot.waitUntil(lambda: not win._job_manager.jobs(), timeout=5000)
    yield win
    if isValid(win):
        win.close()


# ── core/annotation_io & layering ────────────────────────────────────


def test_annotation_io_writes_marker_csv_and_provenance(tmp_path: Path) -> None:
    """Headless marker writer shares identity with ui.annotations and guards sources."""
    assert annotations.MARKER_COLUMNS is annotation_io.MARKER_COLUMNS
    assert annotations.write_marker_rows is annotation_io.write_marker_rows

    source_file = tmp_path / "sensor.csv"
    source_file.write_text("time,ch\n0.0,1.0\n", encoding="utf-8")
    session_file = tmp_path / "session.avv"
    out_csv = tmp_path / "markers.csv"

    annotation_io.write_marker_rows(
        out_csv,
        [[1.25, "", "point", "cue", "trial 1"], [2.0, 3.5, "region", "bout", ""]],
        sources=[source_file],
        session=session_file,
    )

    with out_csv.open(encoding="utf-8", newline="") as fh:
        rows = list(csv.reader(fh))
    assert rows[0] == list(annotation_io.MARKER_COLUMNS)
    assert rows[1] == ["1.25", "", "point", "cue", "trial 1"]
    assert rows[2] == ["2.0", "3.5", "region", "bout", ""]
    assert (tmp_path / "markers_avialsync.json").is_file()

    with pytest.raises(ExportError, match="loaded source file"):
        annotation_io.write_marker_rows(source_file, [], sources=[source_file])


# ── Demo lifecycle & staging ─────────────────────────────────────────


def test_demo_progress_dialog_cancel_on_reject_and_close(qapp: QApplication, qtbot) -> None:
    """Esc (reject) and window-frame close emit cancelled; owner close does not."""
    host = QWidget()
    qtbot.addWidget(host)

    dlg_reject = DemoProgressDialog(host)
    qtbot.addWidget(dlg_reject)
    emitted_reject: list[bool] = []
    dlg_reject.cancelled.connect(lambda: emitted_reject.append(True))
    dlg_reject.reject()
    assert len(emitted_reject) == 1

    dlg_close = DemoProgressDialog(host)
    qtbot.addWidget(dlg_close)
    emitted_close: list[bool] = []
    dlg_close.cancelled.connect(lambda: emitted_close.append(True))
    dlg_close.show()
    dlg_close.close()
    assert len(emitted_close) == 1

    dlg_owner = DemoProgressDialog(host)
    qtbot.addWidget(dlg_owner)
    emitted_owner: list[bool] = []
    dlg_owner.cancelled.connect(lambda: emitted_owner.append(True))
    dlg_owner.show()
    dlg_owner.close_from_owner()
    assert emitted_owner == []


def test_demo_worker_catches_value_error_and_ffmpeg_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """Codec/value errors from PyAV reach failed signal instead of killing QThread."""
    failures: list[str] = []
    worker = DemoGenerationWorker()
    worker.failed.connect(failures.append)

    def _raise_val(_progress, _cancelled):
        raise ValueError("invalid time_base")

    monkeypatch.setattr("avialsync.demo.ensure_demo_data", _raise_val)
    worker.run()
    assert failures == ["invalid time_base"]

    def _raise_av(_progress, _cancelled):
        raise av.FFmpegError(22, "mux rejected packet")

    monkeypatch.setattr("avialsync.demo.ensure_demo_data", _raise_av)
    worker.run()
    assert len(failures) == 2
    assert "mux rejected packet" in failures[1]


def test_demo_staging_unique_name_and_launch_guards(
    window: MainWindow, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Unique staging paths, single active launch guard, and cancel/shutdown suppression."""
    staged: list[Path] = []

    def _fake_encode(dest: Path, *_args, **_kwargs) -> None:
        staged.append(dest)
        dest.write_bytes(b"mp4")

    monkeypatch.setattr("avialsync.demo.encode_video", _fake_encode)
    target_mp4 = tmp_path / "cam1.mp4"
    _generate_video(target_mp4, lambda _p, _m: None, lambda: False, 0, 25, duration=0.1)
    assert target_mp4.read_bytes() == b"mp4"
    assert len(staged) == 1
    assert f".partial.{os.getpid()}." in staged[0].name

    raised: list[bool] = []
    window._demo_launch = SimpleNamespace(
        is_running=lambda: True,
        raise_dialog=lambda: raised.append(True),
        shutdown=lambda: None,
    )
    window._launch_demo()
    assert raised == [True]
    window._demo_launch = None

    launch = DemoLaunch(window)
    loaded: list[object] = []
    monkeypatch.setattr("avialsync.demo.load_demo", lambda _win, d: loaded.append(d))
    sample = DemoData(
        videos=(target_mp4, target_mp4, target_mp4, target_mp4),
        sensors=tmp_path / "s.csv",
        ephys=tmp_path / "e.csv",
        tracking=tmp_path / "t.csv",
    )
    launch._on_cancelled()
    launch._on_finished(sample)
    QApplication.processEvents()
    assert loaded == [], "cancelled demo must not load into window on late finish"


def test_demo_shutdown_detaches_unresponsive_thread(
    window: MainWindow, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Close-time shutdown detaches a thread that misses timeout instead of aborting."""
    gate = threading.Event()

    def _block(_progress, _cancelled):
        gate.wait(timeout=2.0)
        raise RuntimeError("Demo preparation was cancelled.")

    monkeypatch.setattr("avialsync.demo.ensure_demo_data", _block)
    launch = DemoLaunch(window)
    window._demo_launch = launch
    before_count = len(_ABANDONED_DEMO)
    launch.start()
    try:
        launch.shutdown(timeout_ms=5)
        assert len(_ABANDONED_DEMO) == before_count + 1
        assert launch._thread.parent() is None
    finally:
        gate.set()
        launch._thread.wait(3000)
        if len(_ABANDONED_DEMO) > before_count:
            _ABANDONED_DEMO.pop()
        window._demo_launch = None


# ── Startup diagnostics QObject-bound singleShot ─────────────────────


def test_startup_diagnostics_slow_disk_binds_qobject_owner(
    window: MainWindow, monkeypatch: pytest.MonkeyPatch, qtbot
) -> None:
    """Slow-disk warning schedules singleShot with a QObject receiver to avoid UAF."""
    calls: list[tuple[object, ...]] = []
    monkeypatch.setattr(diagnostics, "_STARTUP_DIAGNOSTICS", None)
    monkeypatch.setattr(diagnostics, "probe_hwdec", lambda: {})
    monkeypatch.setattr(diagnostics, "probe_disk_speed", lambda *_args: 12.5)
    monkeypatch.setattr(QTimer, "singleShot", lambda *args: calls.append(args))

    diagnostics.run_startup_diagnostics(parent=window)
    qtbot.waitUntil(lambda: len(calls) == 1, timeout=2000)

    assert len(calls[0]) == 3
    assert calls[0][0] == 0
    assert isinstance(calls[0][1], QObject)
    assert calls[0][1] is window.notifications


# ── Suspect-frame safe_channel_stem, pins, & error handling ──────────


def test_suspect_scan_safe_stem_pin_release_and_error_reporting(
    window: MainWindow, tmp_path: Path, qtbot
) -> None:
    """Special-char stems resolve, corrupt caches emit error, and pins always close."""
    cache_dir = tmp_path / "pose_cache"
    cache_dir.mkdir()
    raw_name = "L/paw:1_x"
    times = np.array([0.0, 0.1, 0.2, 0.3, 0.4], dtype=np.float64)
    PyramidBuilder(cache_dir, raw_name).build_and_save(times, np.ones(5))
    assert (cache_dir / f"{safe_channel_stem(raw_name)}_v.npy").exists()
    assert pose_suspects._resolve_channel_dir(raw_name, cache_dir, None) == cache_dir

    # Corrupt y-channel value file triggers worker error while still releasing pins.
    bad_dir = tmp_path / "bad_pose_cache"
    bad_dir.mkdir()
    PyramidBuilder(bad_dir, "nose_x").build_and_save(times, np.ones(5))
    PyramidBuilder(bad_dir, "nose_y").build_and_save(times, np.ones(5))
    (bad_dir / "nose_y_v.npy").write_bytes(b"corrupt")

    schema = PoseSchema(points=(PosePoint("", "nose", ("x", "y"), False),))
    source_id = str(tmp_path / "pose.csv")
    window._pose_schemas[source_id] = schema
    window._pose_cache_dirs[source_id] = bad_dir

    reported: list[Exception] = []
    window.report_failure = lambda err, **_kw: reported.append(err)  # type: ignore[method-assign]

    pose_suspects.jump_suspect_frame(window, 1)
    qtbot.waitUntil(lambda: len(reported) == 1 and not window._job_manager.jobs(), timeout=5000)
    assert isinstance(reported[0], FileUnreadableError)
    assert bad_dir.absolute() not in cache_leases._PINNED


# ── Parquet slice UI gating & stimulus worker configure ──────────────


def test_parquet_slice_filter_and_unavailable_guard(
    window: MainWindow, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When pyarrow is absent, UI hides Parquet filter and rejects .parquet choices."""
    monkeypatch.setitem(sys.modules, "pyarrow", None)
    assert export_controller.parquet_available() is False

    window.plot_pane.channels.append(SimpleNamespace(reader=SimpleNamespace(source_id="s")))
    seen_filters: list[str] = []

    def _fake_choose(_win, _kind, _title, _default, file_filter: str) -> Path:
        seen_filters.append(file_filter)
        return tmp_path / "slice.parquet"

    started: list[Path] = []
    reported: list[Exception] = []
    monkeypatch.setattr(export_controller, "choose_file", _fake_choose)
    monkeypatch.setattr(window, "_start_data_export", lambda _t0, _t1, p: started.append(p))
    monkeypatch.setattr(window, "report_failure", lambda err, **_kw: reported.append(err))

    export_controller.export_data_slice(window)

    assert len(seen_filters) == 1
    assert "Parquet" not in seen_filters[0]
    assert started == []
    assert len(reported) == 1
    assert isinstance(reported[0], ExportError)


def test_stimulus_dialog_worker_connects_inside_configure(
    window: MainWindow, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Stimulus dialog workers connect completion signals via _run_job(configure=...)."""
    captured_configure: list[object] = []

    def _fake_run_job(_worker, *, label: str, configure=None, **_kw):
        assert label
        captured_configure.append(configure)

    monkeypatch.setattr(window, "_run_job", _fake_run_job)
    worker = StimulusTimelineWorker([], 1.0)
    dialog = SimpleNamespace(set_preview=lambda _p: None, set_preview_error=lambda _e: None)

    export_controller._run_stimulus_dialog_worker(window, dialog, worker)  # type: ignore[arg-type]

    assert len(captured_configure) == 1
    assert callable(captured_configure[0])


# ── Loupe chrome, dual-skeleton legend, Fix Tracker gate, spinbox a11y ──


def test_loupe_clears_top_left_and_top_right_chrome(qapp: QApplication) -> None:
    """Magnifier inset avoids stacked top-left readouts and two-line top-right OSD."""
    chrome = (
        QRectF(6, 4, 110, 24),  # top-left camera title
        QRectF(6, 31, 130, 24),  # top-left zoom/pan pill (even without a legend)
        QRectF(230, 4, 160, 50),  # top-right two-line timecode/format OSD
        QRectF(310, 220, 80, 28),  # bottom-right zoom buttons (ignored for top inset)
    )
    # Cursor in right half -> loupe goes top-left below both title and zoom pill
    left_x, left_y, left_rect = _loupe_target_rect(300.0, 400, 260, 34, chrome)
    assert left_x == 10
    assert left_y >= 59
    assert not left_rect.intersects(chrome[1])

    # Cursor in left half -> loupe goes top-right below two-line OSD
    right_x, right_y, right_rect = _loupe_target_rect(80.0, 400, 260, 34, chrome)
    assert right_x > 200
    assert right_y >= 58
    assert not right_rect.intersects(chrome[2])

    # Smoke-draw loupe with chrome onto an image
    src = QImage(320, 240, QImage.Format.Format_RGB32)
    src.fill(QColor(40, 50, 60))
    dst = QImage(400, 260, QImage.Format.Format_RGB32)
    painter = QPainter(dst)
    try:
        from avialsync.ui.pose_overlay_extras import draw_magnifier_loupe

        draw_magnifier_loupe(painter, src, (60.0, 60.0), 400, 260, 1.0, 0.0, 0.0, chrome=chrome)
    finally:
        painter.end()


def test_dual_skeleton_legend_requires_two_points_each_and_fix_tracker_precondition(
    window: MainWindow, qtbot, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Single-point pose does not show dual-skeleton legend; Fix Tracker requires 2D pose."""
    assert window._act_fix_tracker.isEnabled() is False
    assert "2d tracking" in window._act_fix_tracker.toolTip().lower()

    window._pose_schemas["pose.csv"] = PoseSchema(
        points=(PosePoint("", "nose", ("x", "y"), False),)
    )
    window._refresh_action_availability()
    assert window._act_fix_tracker.isEnabled() is True

    host = QWidget()
    host.video_size = (240, 180)  # type: ignore[attr-defined]
    qtbot.addWidget(host)
    canvas = PaintCanvas(host)
    canvas.resize(240, 180)

    class _OneSample:
        source_id = "pose.csv"

        def coverage(self):
            return (0.0, 1.0)

        def sample_at(self, _t: float):
            return (0, 50.0)

    one_pt_track = OverlayTrack(
        label="DLC",
        points={"nose": (_OneSample(), _OneSample())},  # type: ignore[dict-item]
        is_ensemble=True,
        edges=(("nose", "tail"),),
    )
    canvas.set_tracks([one_pt_track])
    canvas.set_reprojection_source(lambda _t: [("nose", 60.0, 60.0)])
    canvas.set_skeleton_2d_visible(True)
    canvas.set_reprojection_skeleton_visible(True)

    drawn_legends: list[object] = []
    monkeypatch.setattr(
        "avialsync.ui.video_overlay.draw_overlay_legend",
        lambda _p, plan: drawn_legends.append(plan),
    )
    img = QImage(240, 180, QImage.Format.Format_ARGB32)
    canvas.render(img)
    assert drawn_legends == [], "1-point pose cannot draw skeleton limbs so no dual legend"


def test_spinboxes_are_swept_and_derive_form_or_buddy_labels(qapp: QApplication, qtbot) -> None:
    """QSpinBox and QDoubleSpinBox are in INTERACTIVE and derive form/buddy labels."""
    panel = QWidget()
    qtbot.addWidget(panel)
    outer = QVBoxLayout(panel)
    form = QFormLayout()
    pulse_spin = QSpinBox(panel)
    form.addRow("&Pulse width:", pulse_spin)
    outer.addLayout(form)

    buddy_label = QLabel("Gain &factor:", panel)
    gain_spin = QDoubleSpinBox(panel)
    buddy_label.setBuddy(gain_spin)
    outer.addWidget(buddy_label)
    outer.addWidget(gain_spin)

    bare_spin = QSpinBox(panel)
    outer.addWidget(bare_spin)
    panel.show()
    qtbot.waitExposed(panel)

    assert derive_name(pulse_spin) == "Pulse width"
    assert derive_name(gain_spin) == "Gain factor"
    apply_accessibility(panel)
    assert pulse_spin.accessibleName() == "Pulse width"
    assert gain_spin.accessibleName() == "Gain factor"
    assert unnamed_widgets(panel) == [bare_spin]
