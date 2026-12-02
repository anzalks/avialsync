"""Tests for clock drift wording, video toolbar Grid View / Pan, and camera frame timings."""

from __future__ import annotations

import shutil
from pathlib import Path

import numpy as np
import pytest
from PySide6.QtCore import QEvent, QPointF, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import QCheckBox, QFormLayout, QHBoxLayout, QLabel
from shiboken6 import isValid

from avialsync.core.point_edits import PointEditStore
from avialsync.core.session import SessionState
from avialsync.core.source import ImagingMetadata
from avialsync.loaders.camera_timing import (
    align_frames_to_source,
    discover_camera_timing_file,
    read_camera_frame_timing,
)
from avialsync.ui import recovery
from avialsync.ui.camera_timing_dialog import (
    CameraTimingDialog,
    apply_camera_frame_timing,
    open_camera_timing_dialog,
)
from avialsync.ui.drift_spin import DriftSpinBox
from avialsync.ui.elided_label import ElidedLabel
from avialsync.ui.imaging_card import ImagingInfoWidget
from avialsync.ui.main_window import MainWindow
from avialsync.ui.sidebar import SensorInfoWidget, VideoInfoWidget
from avialsync.ui.source_card import TimingDisclosure
from avialsync.ui.sync_wizard import SyncWizard
from avialsync.ui.video_pane import VideoPane, VideoSurface

VIDEO_FIXTURES = Path(__file__).parent / "fixtures" / "videos"


@pytest.fixture(autouse=True)
def _isolated_recovery(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    target = tmp_path / "recovery"
    target.mkdir()
    monkeypatch.setattr(recovery, "recovery_dir", lambda: target)


@pytest.fixture
def window(qapp, qtbot) -> MainWindow:
    win = MainWindow()
    qtbot.addWidget(win)
    win.show()
    qtbot.waitUntil(lambda: not win._job_manager.jobs(), timeout=5_000)
    yield win
    if isValid(win):
        win.close()


def _mouse_event(
    etype: QEvent.Type,
    pos: QPointF,
    button: Qt.MouseButton,
    buttons: Qt.MouseButton,
    modifiers: Qt.KeyboardModifier = Qt.KeyboardModifier.NoModifier,
) -> QMouseEvent:
    return QMouseEvent(etype, pos, pos, button, buttons, modifiers)


# ── Item 1: Clock drift wording unified across cards, spins, and sync form ───


def test_clock_drift_terminology_unified_across_sidebar_and_sync_controls(qtbot) -> None:
    sensor_card = SensorInfoWidget("/rec/imu.csv", ["acc_x"])
    video_card = VideoInfoWidget(
        "/rec/cam.mp4",
        {"codec": "h264", "fps": 30.0, "measured_fps": 30.0, "is_vfr": False, "duration": 10.0},
    )
    imaging_card = ImagingInfoWidget(
        "/rec/stack.tif",
        ImagingMetadata(
            frame_count=10,
            height=64,
            width=64,
            dtype="uint16",
            frame_times=np.arange(10, dtype=np.float64) * 0.1,
            timing_source="frame_rate",
        ),
    )
    wizard = SyncWizard([], [])
    for widget in (sensor_card, video_card, imaging_card, wizard):
        qtbot.addWidget(widget)

    for widget in (sensor_card, video_card, imaging_card):
        labels = [lbl.text() for lbl in widget.findChildren(QLabel)]
        assert "Clock drift:" in labels
        assert "Drift:" not in labels
        assert not any("clock gain" in lbl.lower() for lbl in labels)
        spin = widget.findChild(DriftSpinBox)
        assert spin is not None
        assert "clock drift" in spin.toolTip().lower()
        assert "clock gain" not in spin.toolTip().lower()
        for form in widget.findChildren(QFormLayout):
            assert form.rowWrapPolicy() == QFormLayout.RowWrapPolicy.WrapLongRows

    disclosure = sensor_card.findChild(TimingDisclosure)
    assert disclosure is not None
    assert "clock drift" in disclosure.toggle.toolTip().lower()
    assert disclosure.summary_label.accessibleName() == "Offset and clock drift"
    assert wizard._manual_drift.accessibleName() == "Manual clock drift"
    assert "clock drift" in wizard._manual_drift.toolTip().lower()
    assert "clock gain" not in wizard._manual_drift.toolTip().lower()


# ── Items 2 & 4: Leftmost Grid View + Pan button + Ctrl+drag & middle-drag ──


def test_grid_view_starts_leftmost_in_video_toolbar_and_leaves_sidebar(
    window: MainWindow, monkeypatch: pytest.MonkeyPatch
) -> None:
    toolbar = window.view_toolbar
    layout = toolbar.layout()
    assert isinstance(layout, QHBoxLayout)
    ordered_widgets = [
        layout.itemAt(i).widget() for i in range(layout.count()) if layout.itemAt(i).widget()
    ]
    assert ordered_widgets[:5] == [
        toolbar.grid_view_button,
        toolbar.flag_button,
        toolbar.pan_button,
        toolbar.fix_tracker_button,
        toolbar.add_marker_button,
    ]
    # Sidebar Videos group box no longer embeds a Grid view checkbox.
    sidebar_checks = [
        chk.text().lower() for chk in window.sidebar.videos_group.findChildren(QCheckBox)
    ]
    assert not any("grid" in text for text in sidebar_checks)

    # Enable video tools by presenting two open camera paths.
    monkeypatch.setattr(window.video_grid, "pane_paths", lambda: ["/rec/a.mp4", "/rec/b.mp4"])
    window.video_grid._paths = ["/rec/a.mp4", "/rec/b.mp4"]
    window._refresh_action_availability()

    assert toolbar.grid_view_button.isEnabled()
    assert window.video_grid.grid_mode is False
    toolbar.grid_view_button.click()
    assert window.video_grid.grid_mode is True
    assert window._act_grid_view.isChecked() is True
    toolbar.grid_view_button.click()
    assert window.video_grid.grid_mode is False


def test_pan_button_mode_and_mutual_exclusion_with_edit_tools(
    window: MainWindow, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(window.video_grid, "pane_paths", lambda: ["/rec/a.mp4"])
    window.video_grid._paths = ["/rec/a.mp4"]
    window._refresh_action_availability()

    pan_btn = window.view_toolbar.pan_button
    assert pan_btn.isEnabled()
    assert window.video_grid.pan_mode is False

    pan_btn.click()
    assert window.video_grid.pan_mode is True
    assert window._act_pan_videos.isChecked() is True

    # Activating Fix Tracker turns off Pan mode automatically; activating Pan turns off Fix Tracker.
    window.video_grid.set_point_edit_mode(True)
    assert window.video_grid.point_edit_mode is True
    assert window.video_grid.pan_mode is False
    assert window._act_pan_videos.isChecked() is False

    pan_btn.click()
    assert window.video_grid.pan_mode is True
    assert window.video_grid.point_edit_mode is False


def test_video_surface_pans_on_middle_drag_ctrl_left_drag_and_pan_mode(qtbot) -> None:
    surface = VideoSurface()
    qtbot.addWidget(surface)
    surface.resize(320, 180)
    surface.set_video_size(640, 360)
    surface.zoom_by(2.5, QPointF(160.0, 90.0))
    initial = surface.view_transform()

    # Plain left-drag when pan_mode is False does NOT pan.
    surface.mousePressEvent(
        _mouse_event(
            QEvent.Type.MouseButtonPress,
            QPointF(100.0, 80.0),
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.LeftButton,
        )
    )
    surface.mouseMoveEvent(
        _mouse_event(
            QEvent.Type.MouseMove,
            QPointF(140.0, 100.0),
            Qt.MouseButton.NoButton,
            Qt.MouseButton.LeftButton,
        )
    )
    surface.mouseReleaseEvent(
        _mouse_event(
            QEvent.Type.MouseButtonRelease,
            QPointF(140.0, 100.0),
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.NoButton,
        )
    )
    assert surface.view_transform() == initial

    # Middle-drag pans.
    surface.mousePressEvent(
        _mouse_event(
            QEvent.Type.MouseButtonPress,
            QPointF(100.0, 80.0),
            Qt.MouseButton.MiddleButton,
            Qt.MouseButton.MiddleButton,
        )
    )
    surface.mouseMoveEvent(
        _mouse_event(
            QEvent.Type.MouseMove,
            QPointF(130.0, 95.0),
            Qt.MouseButton.NoButton,
            Qt.MouseButton.MiddleButton,
        )
    )
    surface.mouseReleaseEvent(
        _mouse_event(
            QEvent.Type.MouseButtonRelease,
            QPointF(130.0, 95.0),
            Qt.MouseButton.MiddleButton,
            Qt.MouseButton.NoButton,
        )
    )
    after_middle = surface.view_transform()
    assert after_middle[1:] != initial[1:]

    # Ctrl + left-drag pans even when pan_mode is False.
    surface.mousePressEvent(
        _mouse_event(
            QEvent.Type.MouseButtonPress,
            QPointF(120.0, 90.0),
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.ControlModifier,
        )
    )
    surface.mouseMoveEvent(
        _mouse_event(
            QEvent.Type.MouseMove,
            QPointF(90.0, 70.0),
            Qt.MouseButton.NoButton,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.ControlModifier,
        )
    )
    surface.mouseReleaseEvent(
        _mouse_event(
            QEvent.Type.MouseButtonRelease,
            QPointF(90.0, 70.0),
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.NoButton,
        )
    )
    after_ctrl = surface.view_transform()
    assert after_ctrl[1:] != after_middle[1:]

    # Pan button mode left-drag pans without modifier keys.
    surface.set_pan_mode(True)
    surface.mousePressEvent(
        _mouse_event(
            QEvent.Type.MouseButtonPress,
            QPointF(90.0, 70.0),
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.LeftButton,
        )
    )
    surface.mouseMoveEvent(
        _mouse_event(
            QEvent.Type.MouseMove,
            QPointF(125.0, 85.0),
            Qt.MouseButton.NoButton,
            Qt.MouseButton.LeftButton,
        )
    )
    surface.mouseReleaseEvent(
        _mouse_event(
            QEvent.Type.MouseButtonRelease,
            QPointF(125.0, 85.0),
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.NoButton,
        )
    )
    after_pan_btn = surface.view_transform()
    assert after_pan_btn[1:] != after_ctrl[1:]


def test_ctrl_left_drag_pans_while_fix_tracker_mode_is_active(qtbot) -> None:
    pane = VideoPane()
    qtbot.addWidget(pane)
    pane.resize(320, 180)
    surface = pane.surface
    surface.resize(320, 180)
    surface.set_video_size(640, 360)
    surface.zoom_by(2.5, QPointF(160.0, 90.0))

    canvas = pane.paint_canvas
    canvas.resize(320, 180)
    pane.set_point_edits(PointEditStore())
    pane.set_point_edit_mode(True)
    moves: list[object] = []
    pane.point_moved.connect(moves.append)

    before = surface.view_transform()
    canvas.mousePressEvent(
        _mouse_event(
            QEvent.Type.MouseButtonPress,
            QPointF(160.0, 90.0),
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.ControlModifier,
        )
    )
    canvas.mouseMoveEvent(
        _mouse_event(
            QEvent.Type.MouseMove,
            QPointF(120.0, 65.0),
            Qt.MouseButton.NoButton,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.ControlModifier,
        )
    )
    canvas.mouseReleaseEvent(
        _mouse_event(
            QEvent.Type.MouseButtonRelease,
            QPointF(120.0, 65.0),
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.NoButton,
        )
    )
    after = surface.view_transform()
    assert after[1:] != before[1:]
    assert moves == []
    pane.close()


# ── Item 3: Camera frame timing parsing, auto-discovery, Align menu & undo ──


def test_camera_timing_parser_and_discovery_distinguish_timings_from_pose_csvs(
    tmp_path: Path,
) -> None:
    video = tmp_path / "FrontCam.mp4"
    video.write_bytes(b"\x00" * 64)

    # Pose / DLC CSV with same stem must NEVER be treated as a camera timing file.
    pose_csv = tmp_path / "FrontCam.csv"
    pose_csv.write_text(
        "scorer,DLC_resnet50,DLC_resnet50\nbodyparts,nose,nose\ncoords,x,y\n0,120.5,88.2\n1,121.0,89.1\n",
        encoding="utf-8",
    )
    assert discover_camera_timing_file(video, nominal_fps=100.0) is None

    # Add a 2-column frame timing file with header and a dropped frame (#2 skipped).
    ts_csv = tmp_path / "FrontCam_timestamps.csv"
    ts_csv.write_text(
        "frame_number,timestamp_ms\n0,1000.0\n1,1010.0\n3,1030.0\n4,1040.0\n",
        encoding="utf-8",
    )
    found = discover_camera_timing_file(video, nominal_fps=100.0)
    assert found is not None
    assert found.path == ts_csv
    assert found.unit == "ms"
    assert found.frame_span == (0, 4)
    assert found.dropped_frames == 1
    assert np.allclose(found.times_s, [0.0, 0.01, 0.03, 0.04])

    # Sparse frame-index alignment onto a 5-frame video maps row 2 (counter 3) -> source[3].
    source_pts = np.array([0.0, 0.01, 0.02, 0.03, 0.04], dtype=np.float64)
    aligned = align_frames_to_source(found, source_pts, start_time=2.0)
    assert aligned is not None
    exact_master, exact_source = aligned
    assert np.allclose(exact_source, [0.0, 0.01, 0.03, 0.04])
    assert np.allclose(exact_master, [2.0, 2.01, 2.03, 2.04])

    # Explicit single-column timestamp files work when opted into.
    one_col = tmp_path / "single_col.txt"
    one_col.write_text("0.000\n0.020\n0.045\n", encoding="utf-8")
    assert read_camera_frame_timing(one_col, explicit=True, allow_single_column=False) is None
    parsed_single = read_camera_frame_timing(one_col, explicit=True, allow_single_column=True)
    assert parsed_single is not None
    assert parsed_single.frame_span == (0, 2)
    assert np.allclose(parsed_single.times_s, [0.0, 0.02, 0.045])


def test_loading_video_auto_aligns_associated_timing_file_and_dialog_supports_override_and_undo(
    window: MainWindow, qtbot, tmp_path: Path
) -> None:
    fixture_video = VIDEO_FIXTURES / "dropped_frames.mp4"
    if not fixture_video.exists():
        pytest.fail("Fixtures not generated — run: python tools/make_fixtures.py")

    cam_path = tmp_path / "FaceCam.mp4"
    shutil.copy2(fixture_video, cam_path)

    # Probe frame count so our sidecar supplies distinct hardware exposure times.
    from avialsync.loaders.video_standard import VideoStandardLoader

    probe = VideoStandardLoader()
    probe.open(cam_path, {})
    raw_frames = probe.frame_times()
    assert raw_frames is not None and len(raw_frames) >= 4
    n_frames = len(raw_frames)

    # Hardware exposure times with a deliberate 80 ms exposure pause mid-recording.
    exposures_s = np.arange(n_frames, dtype=np.float64) * 0.025
    exposures_s[n_frames // 2 :] += 0.080
    auto_sidecar = tmp_path / "FaceCam-relative times.txt"
    lines = [
        f"{idx + 1}\t{t_s * 1000.0:.3f}\t08-05-2026;09:35:{26.0 + t_s:07.4f}"
        for idx, t_s in enumerate(exposures_s)
    ]
    auto_sidecar.write_text("\n".join(lines) + "\n", encoding="utf-8")

    # Align menu action starts disabled before any camera is loaded.
    align_action = window.__dict__["_act_camera_frame_timings"]
    assert not align_action.isEnabled()

    window._load_video(cam_path)
    qtbot.waitUntil(lambda: str(cam_path) in window.video_grid.pane_paths(), timeout=10_000)
    qtbot.waitUntil(lambda: not window._job_manager.jobs(), timeout=10_000)

    cam_key = str(cam_path)
    assert align_action.isEnabled()

    # Auto-discovered timing file is active on the camera's TimeMap, card, and properties!
    tm = window.video_grid.time_map_for(cam_key)
    assert tm is not None and tm.has_exact_mapping
    assert tm.to_source(float(exposures_s[-1])) == pytest.approx(float(raw_frames[-1]), abs=1e-4)
    ins = window._inspections.get(cam_key)
    assert ins is not None
    assert ins.import_config.get("frame_timestamps") == str(auto_sidecar)
    card = window.sidebar._video_widgets[cam_key]
    status_lbl = card.findChild(ElidedLabel, "alignment_status")
    assert status_lbl is not None
    assert "Frame timing file" in status_lbl.fullText()
    assert auto_sidecar.name in status_lbl.fullText()

    # SessionState round-trip preserves the timing file config in VideoEntry.metadata.
    saved_state = window._build_session_state()
    reloaded = SessionState.from_dict(saved_state.to_dict())
    assert reloaded.videos[0].metadata.get("frame_timestamps") == str(auto_sidecar)

    # Open Align -> Align Camera Frame Timings... and switch to an alternate CSV timing file.
    alt_csv = tmp_path / "custom_cam_times.csv"
    alt_exposures = np.arange(n_frames, dtype=np.float64) * 0.040
    alt_csv.write_text(
        "frame,time_s\n"
        + "\n".join(f"{idx},{val:.6f}" for idx, val in enumerate(alt_exposures))
        + "\n",
        encoding="utf-8",
    )

    dlg = open_camera_timing_dialog(window)
    assert isinstance(dlg, CameraTimingDialog)
    qtbot.waitUntil(lambda: not window._job_manager.jobs(), timeout=5_000)
    dlg.path_edit.setText(str(alt_csv))
    qtbot.waitUntil(lambda: dlg._probed_timing is not None, timeout=5_000)
    assert f"{n_frames} frames aligned" in dlg.summary_label.text()
    dlg._on_apply()

    tm_after_alt = window.video_grid.time_map_for(cam_key)
    assert tm_after_alt is not None and tm_after_alt.has_exact_mapping
    assert tm_after_alt.to_source(float(alt_exposures[-1])) == pytest.approx(
        float(raw_frames[-1]), abs=1e-4
    )
    assert window._inspections[cam_key].import_config.get("frame_timestamps") == str(alt_csv)

    # Revert to container timestamps via apply_camera_frame_timing(..., None), then undo & redo!
    assert apply_camera_frame_timing(window, cam_key, None) is True
    tm_container = window.video_grid.time_map_for(cam_key)
    assert tm_container is not None and not tm_container.has_exact_mapping
    assert window._inspections[cam_key].import_config.get("frame_timestamps") == ""

    window._undo_actions.undo_action.trigger()
    tm_undone = window.video_grid.time_map_for(cam_key)
    assert tm_undone is not None and tm_undone.has_exact_mapping
    assert tm_undone.to_source(float(alt_exposures[-1])) == pytest.approx(
        float(raw_frames[-1]), abs=1e-4
    )
    assert window._inspections[cam_key].import_config.get("frame_timestamps") == str(alt_csv)

    # Undoing once more restores the originally auto-detected sidecar!
    window._undo_actions.undo_action.trigger()
    tm_orig = window.video_grid.time_map_for(cam_key)
    assert tm_orig is not None and tm_orig.has_exact_mapping
    assert tm_orig.to_source(float(exposures_s[-1])) == pytest.approx(
        float(raw_frames[-1]), abs=1e-4
    )
    assert window._inspections[cam_key].import_config.get("frame_timestamps") == str(auto_sidecar)

    window._undo_actions.redo_action.trigger()
    window._undo_actions.redo_action.trigger()
    tm_redone = window.video_grid.time_map_for(cam_key)
    assert tm_redone is not None and not tm_redone.has_exact_mapping
    assert window._inspections[cam_key].import_config.get("frame_timestamps") == ""
