"""Tests for channel-coloured stimulus TTL blinker overlays on video and in exports."""

from __future__ import annotations

from pathlib import Path

import av
import numpy as np
import pytest
from PySide6.QtCore import QPoint
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QMenu, QWidget
from shiboken6 import isValid

from avialsync.core.pyramid import PyramidBuilder
from avialsync.core.session import SessionState
from avialsync.engine.stimulus_grid_export import export_stimulus_grid
from avialsync.engine.stimulus_grid_layout import plan_grid
from avialsync.ui import recovery, stimulus_blinker
from avialsync.ui.annotation_grid_export import AnnotatedFramesExportWorker
from avialsync.ui.app_settings import app_settings
from avialsync.ui.main_window import MainWindow
from avialsync.ui.snapshot_capture import capture_video_tile
from avialsync.ui.stimulus_grid_sources import camera_rows, grid_labels
from avialsync.ui.theme import trace_color
from avialsync.ui.video_pane import VideoPane


@pytest.fixture(autouse=True)
def isolated_recovery_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    target = tmp_path / "appdata"
    target.mkdir()
    monkeypatch.setattr(recovery, "recovery_dir", lambda: target)
    yield target


@pytest.fixture
def window(qapp, qtbot) -> MainWindow:
    win = MainWindow()
    qtbot.addWidget(win)
    win.resize(1280, 820)
    win.show()
    yield win
    if isValid(win):
        win.close()


def _write_dark_test_video(path: Path, *, fps: int = 20, duration_s: float = 1.0) -> Path:
    """Encode a uniform dark-grey video so blinker pixels are unambiguous in RGB."""
    width, height = 320, 240
    total_frames = int(round(fps * duration_s))
    with av.open(str(path), mode="w") as container:
        stream = container.add_stream("mpeg4", rate=fps)
        stream.width = width
        stream.height = height
        stream.pix_fmt = "yuv420p"
        from fractions import Fraction

        tb = Fraction(1, fps)
        stream.time_base = tb
        stream.codec_context.time_base = tb
        fill = np.full((height, width, 3), 24, dtype=np.uint8)
        for idx in range(total_frames):
            vframe = av.VideoFrame.from_ndarray(fill, format="rgb24")
            vframe.pts = idx
            vframe.time_base = tb
            for packet in stream.encode(vframe):
                container.mux(packet)
        for packet in stream.encode():
            container.mux(packet)
    return path


def _write_ttl_cache(cache_dir: Path) -> Path:
    """Create a 2-channel pyramid cache where ``stim_ttl`` is high on [0.20, 0.50] s."""
    cache_dir.mkdir(parents=True, exist_ok=True)
    times = np.linspace(0.0, 1.0, 201, dtype=np.float64)  # 200 Hz (5 ms step)
    baseline = np.zeros_like(times)
    ttl = np.where((times >= 0.20) & (times <= 0.50), 1.0, 0.0)
    PyramidBuilder(cache_dir, "baseline").build_and_save(times, baseline)
    PyramidBuilder(cache_dir, "stim_ttl").build_and_save(times, ttl)
    return cache_dir


def _render_composite(pane: VideoPane) -> np.ndarray:
    """Render ``[pane.surface, pane.paint_canvas]`` into an RGB array."""
    w = max(1, pane.surface.width())
    h = max(1, pane.surface.height())
    image = QImage(w, h, QImage.Format.Format_RGB888)
    image.fill(0)
    for widget in (pane.surface, pane.paint_canvas):
        QWidget.render(widget, image, QPoint())
    ptr = image.constBits()
    arr = np.frombuffer(ptr, dtype=np.uint8, count=image.sizeInBytes())
    rows = arr.reshape(image.height(), image.bytesPerLine())
    return rows[:, : image.width() * 3].reshape(image.height(), image.width(), 3).copy()


def _count_matching_rgb(rgb_patch: np.ndarray, target: tuple[int, int, int], tol: int = 35) -> int:
    """Count pixels close to *target* RGB (tolerant to YUV420 MP4 chroma subsampling)."""
    diff = np.abs(rgb_patch.astype(np.int16) - np.array(target, dtype=np.int16))
    return int(np.count_nonzero(np.all(diff <= tol, axis=2)))


def test_blinker_selection_undo_redo_menu_and_session_roundtrip(
    window: MainWindow, qtbot, tmp_path: Path
) -> None:
    cache_dir = _write_ttl_cache(tmp_path / "sensor_cache")
    src_id = str(tmp_path / "daq_signals.csv")
    window.plot_pane.load_channels(cache_dir, ["baseline", "stim_ttl"], source_id=src_id)
    window.plot_pane.wait_for_pending_rows()
    assert len(window.plot_pane.channels) == 2

    stim_ch = next(ch for ch in window.plot_pane.channels if ch.name == "stim_ttl")
    expected_qcol = trace_color(window.plot_pane.palette(), stim_ch.color_index)
    expected_rgb = (expected_qcol.red(), expected_qcol.green(), expected_qcol.blue())
    assert stimulus_blinker.channel_rgb(window, stim_ch) == expected_rgb

    # Toggle via PlotPane signal (same signal emitted by right-click -> Show Stimulus Blinker)
    window.plot_pane.blinker_toggle_requested.emit(stim_ch.reader.key)
    assert window.stimulus_blinkers.is_selected(stim_ch.reader.key) is True
    assert window.document.undo_label() == "Select stimulus blinker channels"

    # Populate View -> Overlays -> Stimulus Blinker Channels menu
    sub = QMenu(window)
    stimulus_blinker.populate_blinker_menu(window, sub)
    actions = {a.text(): a for a in sub.actions() if a.text()}
    assert "stim_ttl" in actions
    assert actions["stim_ttl"].isChecked() is True

    # Undo and Redo
    assert window.document.undo(window._mutations) is True
    assert window.stimulus_blinkers.is_selected(stim_ch.reader.key) is False
    assert window.document.redo(window._mutations) is True
    assert window.stimulus_blinkers.is_selected(stim_ch.reader.key) is True

    # Session round-trip + relink
    saved_dict = window._build_session_state().to_dict()
    assert saved_dict["stimulus_blinkers"] == [{"source_id": src_id, "channel": "stim_ttl"}]
    decoded = SessionState.from_dict(saved_dict)
    relinked_store = stimulus_blinker.StimulusBlinkerStore()
    relinked_store.load(decoded.stimulus_blinkers)
    moved_src = str(tmp_path / "moved" / "daq_signals.csv")
    relinked_store.relink({src_id: moved_src})
    assert relinked_store.channels() == ((moved_src, "stim_ttl"),)


def test_live_video_and_snapshot_blinker_tracks_ttl_rise_high_and_fall(
    window: MainWindow, qtbot, tmp_path: Path
) -> None:
    vid1 = _write_dark_test_video(tmp_path / "CamA.mp4")
    vid2 = _write_dark_test_video(tmp_path / "CamB.mp4")
    window._load_video(vid1)
    window._load_video(vid2)
    qtbot.waitUntil(
        lambda: (
            len(window.video_grid.panes) == 2
            and all(p.has_media and p.video_size is not None for p in window.video_grid.panes)
        ),
        timeout=10000,
    )

    cache_dir = _write_ttl_cache(tmp_path / "ttl_cache")
    src_id = str(tmp_path / "stim.csv")
    window.plot_pane.load_channels(cache_dir, ["baseline", "stim_ttl"], source_id=src_id)
    window.plot_pane.wait_for_pending_rows()
    assert len(window.plot_pane.channels) == 2
    window.clock.set_bounds(0.0, 1.0)
    window.transport.set_bounds(0.0, 1.0)

    stim_ch = next(ch for ch in window.plot_pane.channels if ch.name == "stim_ttl")
    rgb = stimulus_blinker.channel_rgb(window, stim_ch)
    stimulus_blinker.toggle_channel_blinker(window, stim_ch.reader.key)

    pane = window.video_grid.panes[0]
    assert pane.lbl_name.isVisible(), "With 2 cameras, camera file name is visible in top-left"

    # 1. Before TTL rises (t = 0.10 s): blinker is OFF
    window.player.seek(0.10, exact=True)
    qtbot.waitUntil(lambda: not pane.is_seeking, timeout=5000)
    pre_img = _render_composite(pane)
    assert _count_matching_rgb(pre_img[:120, :120], rgb, tol=15) == 0
    pre_snap = capture_video_tile(pane, "CamA.mp4")
    assert pre_snap is not None
    pre_snap_ptr = pre_snap.image.convertToFormat(QImage.Format.Format_RGB888)
    pre_snap_arr = np.frombuffer(
        pre_snap_ptr.constBits(), dtype=np.uint8, count=pre_snap_ptr.sizeInBytes()
    ).reshape(pre_snap_ptr.height(), pre_snap_ptr.bytesPerLine())[:, : pre_snap_ptr.width() * 3]
    pre_snap_rgb = pre_snap_arr.reshape(pre_snap_ptr.height(), pre_snap_ptr.width(), 3)
    assert _count_matching_rgb(pre_snap_rgb[:80, :80], rgb, tol=15) == 0

    # 2. While TTL is HIGH (t = 0.30 s): blinker is ON below lbl_name in exact trace colour
    window.player.seek(0.30, exact=True)
    qtbot.waitUntil(lambda: not pane.is_seeking, timeout=5000)
    high_img = _render_composite(pane)
    name_bottom = pane.lbl_name.geometry().bottom()
    below_name_patch = high_img[name_bottom : name_bottom + 90, :120]
    assert _count_matching_rgb(below_name_patch, rgb, tol=12) >= 40

    # Snapshot export also renders the blinker circle in the top-left corner of the tile
    high_snap = capture_video_tile(pane, "CamA.mp4")
    assert high_snap is not None
    snap_rgb8 = high_snap.image.convertToFormat(QImage.Format.Format_RGB888)
    snap_arr = np.frombuffer(
        snap_rgb8.constBits(), dtype=np.uint8, count=snap_rgb8.sizeInBytes()
    ).reshape(snap_rgb8.height(), snap_rgb8.bytesPerLine())[:, : snap_rgb8.width() * 3]
    snap_rgb = snap_arr.reshape(snap_rgb8.height(), snap_rgb8.width(), 3)
    assert _count_matching_rgb(snap_rgb[:80, :80], rgb, tol=12) >= 40

    # Per-camera overlay toggle hides blinker on CamA while keeping CamB visible
    cam_a_path = window.video_grid.pane_paths()[0]
    window._on_overlay_toggled("camera.stimulus_blinker", False, camera=cam_a_path)
    hidden_img = _render_composite(pane)
    assert _count_matching_rgb(hidden_img[:120, :120], rgb, tol=12) == 0
    window._on_overlay_toggled("camera.stimulus_blinker", True, camera=cam_a_path)

    # 3. After TTL falls back LOW (t = 0.65 s): blinker turns OFF again
    window.player.seek(0.65, exact=True)
    qtbot.waitUntil(lambda: not pane.is_seeking, timeout=5000)
    post_img = _render_composite(pane)
    assert _count_matching_rgb(post_img[:120, :120], rgb, tol=15) == 0

    # Active-low preference inverts the state
    settings = app_settings()
    settings.setValue("overlays/stimulus_blinker_active_low", True)
    stimulus_blinker.invalidate_blinker_settings_cache()
    try:
        pane.paint_canvas.update()
        inv_img = _render_composite(pane)
        assert _count_matching_rgb(inv_img[name_bottom : name_bottom + 90, :120], rgb, tol=12) >= 40
    finally:
        settings.remove("overlays/stimulus_blinker_active_low")
        stimulus_blinker.invalidate_blinker_settings_cache()


def test_stimulus_grid_and_annotated_frame_exports_render_blinker_on_ttl_high(
    window: MainWindow, qtbot, tmp_path: Path
) -> None:
    vid = _write_dark_test_video(tmp_path / "StimCam.mp4", fps=20, duration_s=1.0)
    window._load_video(vid)
    qtbot.waitUntil(
        lambda: len(window.video_grid.panes) == 1 and window.video_grid.panes[0].has_media,
        timeout=10000,
    )
    cache_dir = _write_ttl_cache(tmp_path / "grid_ttl_cache")
    src_id = str(tmp_path / "stim.csv")
    window.plot_pane.load_channels(cache_dir, ["baseline", "stim_ttl"], source_id=src_id)
    window.plot_pane.wait_for_pending_rows()
    assert len(window.plot_pane.channels) == 2

    stim_ch = next(ch for ch in window.plot_pane.channels if ch.name == "stim_ttl")
    rgb = stimulus_blinker.channel_rgb(window, stim_ch)
    stimulus_blinker.toggle_channel_blinker(window, stim_ch.reader.key)

    rows = [opt.row for opt in camera_rows(window)]
    mp4_out = tmp_path / "stim_grid_blinker.mp4"
    # Event at 0.20 s with before=0.15 s (starts at 0.05 s, TTL=0), after=0.50 s (ends at 0.70 s,
    # so [0.20, 0.50] s has TTL=1 and (0.50, 0.70] s returns to TTL=0).
    export_stimulus_grid(
        rows,
        (0.20,),
        before=0.15,
        after=0.50,
        destination=mp4_out,
        labels=grid_labels(),
        fps=20,
    )
    layout = plan_grid(1, 1, 0.15, 0.50, cell_aspect_ratios=[320 / 240])
    cell = layout.cell_rect(0, 0)
    with av.open(str(mp4_out)) as container:
        decoded = [f.to_ndarray(format="rgb24") for f in container.decode(video=0)]
    assert len(decoded) >= 8

    def _corner_hits(frame_arr: np.ndarray) -> int:
        corner = frame_arr[cell.y() : cell.y() + 60, cell.x() : cell.x() + 60]
        return _count_matching_rgb(corner, rgb, tol=40)

    # First frame (t ~ 0.05 s, before TTL rise): blinker OFF
    assert _corner_hits(decoded[0]) == 0
    # Mid-window frames (while TTL is high on [0.20, 0.50] s): blinker ON
    assert max(_corner_hits(f) for f in decoded[3:-3]) >= 25
    # Final frame (t ~ 0.65-0.70 s, after TTL falls back low): blinker OFF
    assert _corner_hits(decoded[-1]) == 0

    # AnnotatedFramesExportWorker PNGs at t=0.10 (low), t=0.30 (high), t=0.65 (low)
    frames_dir = tmp_path / "annotated_pngs"
    done: list[tuple[int, str]] = []
    worker = AnnotatedFramesExportWorker(
        tuple(rows),
        (0.10, 0.30, 0.65),
        frames_dir,
        grid_labels(annotation=True),
    )
    worker.finished.connect(lambda c, d: done.append((c, d)))
    worker.error.connect(pytest.fail)
    worker.run()
    assert len(done) == 1 and done[0][0] == 3

    pngs = sorted(frames_dir.glob("*.png"))
    assert len(pngs) == 3
    png_layout = plan_grid(1, 1, 0.0, 0.1, cell_aspect_ratios=[320 / 240])
    png_cell = png_layout.cell_rect(0, 0)
    counts: list[int] = []
    for png_path in pngs:
        qimg = QImage(str(png_path)).convertToFormat(QImage.Format.Format_RGB888)
        buf = np.frombuffer(qimg.constBits(), dtype=np.uint8, count=qimg.sizeInBytes())
        arr = buf.reshape(qimg.height(), qimg.bytesPerLine())[:, : qimg.width() * 3]
        rgb_img = arr.reshape(qimg.height(), qimg.width(), 3)
        patch = rgb_img[png_cell.y() : png_cell.y() + 60, png_cell.x() : png_cell.x() + 60]
        counts.append(_count_matching_rgb(patch, rgb, tol=20))
    assert counts[0] == 0, "PNG at 0.10 s (TTL low) must not show blinker"
    assert counts[1] >= 25, "PNG at 0.30 s (TTL high) must show channel-coloured blinker"
    assert counts[2] == 0, "PNG at 0.65 s (TTL back low) must not show blinker"
