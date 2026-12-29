"""Focused regression tests for Slice 3 Wave 2 canvas, plot, pose, 2P, 3D, and transport fixes."""

from __future__ import annotations

import datetime as dt
import math
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QImage, QKeyEvent, QMouseEvent, QWheelEvent
from PySide6.QtWidgets import QApplication, QMenu, QWidget

from avialsync.core.channel_reader import ChannelKey, MappedChannelReader
from avialsync.core.point_edits import PointKey
from avialsync.core.pyramid import PyramidBuilder, PyramidReader
from avialsync.core.source import ImagingMetadata, ImagingSource, VideoMetadata, VideoSource
from avialsync.core.timeline import TimeMap
from avialsync.ui import imaging_integration
from avialsync.ui.app_settings import app_settings
from avialsync.ui.controllers import session_controller
from avialsync.ui.imaging_projection import (
    PROJECTION_MAX,
    PROJECTION_STD,
    compute_scale_bar,
    format_effective_windows,
)
from avialsync.ui.main_window import MainWindow
from avialsync.ui.menus.pane_menu import show_pane_menu
from avialsync.ui.plot_modes import (
    PLOT_MODE_GROUPED,
    PLOT_MODE_HEATMAP,
    PLOT_MODE_OVERLAY,
    PLOT_MODE_STACKED,
    toggle_channel_pin,
)
from avialsync.ui.plot_pane import PlotPane
from avialsync.ui.plot_row import Y_MANUAL
from avialsync.ui.point_edit_actions import (
    interpolate_point_edits,
    place_missing_point,
    set_point_to_missing,
)
from avialsync.ui.point_edit_tool import CUSTOM_MARKER_SOURCE
from avialsync.ui.prop_click_modes import handle_escape_key
from avialsync.ui.scrub_bar import ScrubBar
from avialsync.ui.time_format import TimeDisplayMode, format_time, parse_time_input
from avialsync.ui.timeline_keys import lane_times
from avialsync.ui.tracking_3d_pane import Tracking3DPane
from avialsync.ui.transport import TimelineEvidence, Transport, _EventLane
from avialsync.ui.video_grid import VideoGrid
from avialsync.ui.video_overlay import OverlayTrack

_GEOMETRY_SETTINGS_KEYS = (
    "window/geometry",
    "window/dock_state",
    "inspector/page",
    "splitter/horizontal",
    "splitter/vertical",
    "splitter/content",
    "splitter/media",
    "splitter/right_media",
    "splitter/proportions_v2",
    "splitter/proportions_v3",
)


@pytest.fixture(autouse=True)
def _preserve_geometry_settings():
    settings = app_settings()
    saved = {k: settings.value(k) for k in _GEOMETRY_SETTINGS_KEYS if settings.contains(k)}
    yield
    for key in _GEOMETRY_SETTINGS_KEYS:
        if key in saved:
            settings.setValue(key, saved[key])
        else:
            settings.remove(key)


def _mouse(
    widget: QWidget,
    etype: QEvent.Type,
    pos: QPointF,
    btn: Qt.MouseButton = Qt.MouseButton.LeftButton,
    btns: Qt.MouseButton | None = None,
    mods: Qt.KeyboardModifier = Qt.KeyboardModifier.NoModifier,
) -> QMouseEvent:
    default_btns = btn if etype != QEvent.Type.MouseButtonRelease else Qt.MouseButton.NoButton
    active_btns = default_btns if btns is None else btns
    event_btn = Qt.MouseButton.NoButton if etype == QEvent.Type.MouseMove else btn
    return QMouseEvent(etype, pos, widget.mapToGlobal(pos), event_btn, active_btns, mods)


def _wheel(widget: QWidget, pos: QPointF, delta_y: int, mods: Qt.KeyboardModifier) -> QWheelEvent:
    gpos = widget.mapToGlobal(pos)
    nb, ns = Qt.MouseButton.NoButton, Qt.ScrollPhase.NoScrollPhase
    return QWheelEvent(pos, gpos, QPoint(0, 0), QPoint(0, delta_y), nb, mods, ns, False)


def _build_pyramid_pane(qtbot, tmp_path: Path, names: list[str]) -> PlotPane:
    cache_dir = tmp_path / "pyr"
    cache_dir.mkdir(parents=True, exist_ok=True)
    t = np.linspace(0.0, 20.0, 401, dtype=np.float64)
    for idx, name in enumerate(names):
        PyramidBuilder(cache_dir, name).build_and_save(t, np.sin(t) + idx * 2.0)
    pane = PlotPane()
    qtbot.addWidget(pane)
    pane.resize(800, 420)
    pane.show()
    pane.set_timeline_bounds(0.0, 20.0)
    pane.set_window_duration(5.0)
    pane.load_channels(cache_dir, names, source_id="ephys.csv")
    pane.wait_for_pending_rows()
    pane.set_cursor(2.0, immediate=True)
    qtbot.waitUntil(lambda: pane._last_installed_generation > 0, timeout=3000)
    return pane


def test_s3_04_parse_time_input_modes_and_transport_jump(qtbot) -> None:
    epoch = dt.datetime(2026, 5, 10, 14, 20, 0, tzinfo=dt.UTC).timestamp()
    formatted_utc = format_time(185.125, TimeDisplayMode.UTC, epoch)
    assert parse_time_input(formatted_utc, TimeDisplayMode.UTC, epoch) == pytest.approx(185.125)
    assert parse_time_input("14:23:05.125", TimeDisplayMode.UTC, epoch) == pytest.approx(185.125)
    assert parse_time_input("+4.5", TimeDisplayMode.UTC, epoch) == pytest.approx(4.5)
    formatted_local = format_time(42.25, TimeDisplayMode.LOCAL_TOD, epoch)
    assert parse_time_input(formatted_local, TimeDisplayMode.LOCAL_TOD, epoch) == pytest.approx(
        42.25, abs=1e-3
    )
    assert parse_time_input("01:30.5", TimeDisplayMode.RELATIVE, 0.0) == pytest.approx(90.5)

    transport = Transport()
    qtbot.addWidget(transport)
    transport.set_bounds(0.0, 600.0)
    transport.set_t_epoch(epoch)
    transport.set_time_mode(TimeDisplayMode.UTC)
    jumped: list[float] = []
    transport.seek_requested.connect(lambda t, _exact: jumped.append(t))
    for raw_text in (formatted_utc, "invalid-time"):
        transport._time_editing = True
        transport._time_edit.setText(raw_text)
        transport._on_jump()
        assert not transport._time_editing
    assert jumped[-1] == pytest.approx(185.125)


def test_s3_01_timeline_overview_viewport_drag_and_zoom(qtbot) -> None:
    evidence = TimelineEvidence()
    qtbot.addWidget(evidence)
    evidence.resize(700, 120)
    evidence.show()
    overview = evidence.overview
    overview.set_bounds(0.0, 100.0)
    overview.set_cursor(15.0)
    overview.set_viewport(10.0, 20.0, 5.0)

    panned: list[float] = []
    overview.viewport_pan_requested.connect(panned.append)
    overview.viewport_seek_requested.connect(lambda cur, _ex: overview.set_viewport(0.0, 20.0, cur))
    overview._dragging_viewport = True
    overview._drag_phase = overview._viewport_phase
    overview._viewport_drag_offset = float(overview._content_x(15.0) - overview._content_x(10.0))
    for _ in range(4):
        overview._move_viewport(float(overview._content_x(35.0)), exact=False)
    overview._dragging_viewport = False
    assert panned[-1] == pytest.approx(30.0, abs=0.5)
    assert overview._cursor == pytest.approx(panned[-1] + 5.0, abs=0.5)

    overview.wheelEvent(
        _wheel(overview, QPointF(300.0, 20.0), 120, Qt.KeyboardModifier.ControlModifier)
    )
    assert overview.is_zoomed and evidence.reset_zoom_button.isEnabled()
    evidence.reset_zoom_button.click()
    assert not overview.is_zoomed and not evidence.reset_zoom_button.isEnabled()


def test_s3_12_14_17_scrub_bar_shuttle_ab_and_timeline_keys(qtbot) -> None:
    bar = ScrubBar()
    qtbot.addWidget(bar)
    bar.resize(500, 28)
    bar.show()
    bar.setRange(0, 10_000)
    groove = bar.track_rect()
    assert bar._value_at_x(float(groove.left())) == 0
    assert bar._value_at_x(float(groove.left() + groove.width())) == 10_000

    transport = Transport()
    qtbot.addWidget(transport)
    transport.show()
    transport.set_bounds(0.0, 20.0)
    assert "Shift+" in transport._jump_back_btn.toolTip()
    transport.shuttle_reverse()
    assert not transport._reverse_badge.isHidden()
    transport.shuttle_pause()
    assert transport._reverse_badge.isHidden()
    transport.shuttle_slow_forward()
    assert float(transport.rate_combo.currentData()) == pytest.approx(0.25)
    assert transport.direction == 1

    transport.set_time(2.0)
    transport._ab_in_btn.click()
    transport.set_time(8.0)
    transport._ab_out_btn.click()
    transport.set_time(12.0)
    transport._ab_in_btn.click()
    assert transport._ab_in_t == pytest.approx(12.0) and transport._ab_out_t is None
    transport._ab_in_btn.click()
    assert transport._ab_in_t is None

    ev_times = lane_times(_EventLane(((2.0, "ok"),), ((4.25, "cand"),)))
    mk_times = lane_times(SimpleNamespace(markers=[(1.0, 3.5, "#ff0")]))
    sg_times = lane_times(SimpleNamespace(segments=[(0.0, 5.0, "s1"), (5.0, 9.0, "s2")]))
    assert 4.25 in ev_times and 3.5 in mk_times and 9.0 in sg_times


def test_s3_02_06_07_11_plot_nav_modes_and_measure_drag(qtbot, tmp_path: Path) -> None:
    pane = _build_pyramid_pane(qtbot, tmp_path, ["lfp.ch0", "lfp.ch1", "emg.ch0"])
    try:
        vp = pane.graphics_layout.viewport()
        c0, c1 = QPointF(250.0, 60.0), QPointF(210.0, 60.0)
        lb, sh = Qt.MouseButton.LeftButton, Qt.KeyboardModifier.ShiftModifier
        assert pane._navigator.eventFilter(
            vp, _mouse(vp, QEvent.Type.MouseButtonPress, c0, mods=sh)
        )
        assert pane._navigator.eventFilter(
            vp, _mouse(vp, QEvent.Type.MouseMove, c1, btns=lb, mods=sh)
        )
        assert pane._navigator.eventFilter(vp, _mouse(vp, QEvent.Type.MouseButtonRelease, c1))
        assert not pane._navigator.suppress_click

        pane.set_window_duration(2.0)
        assert pane._sweep_control._manual_start is not None
        pane.set_center_playhead(True)
        pane.set_cursor(10.0, immediate=True)
        assert pane.sweep_start == pytest.approx(9.0)

        assert pane._navigator.eventFilter(vp, _wheel(vp, c0, 120, Qt.KeyboardModifier.AltModifier))
        assert pane.channels[0].y_mode == Y_MANUAL

        pane.set_measure_a(9.2)
        pane.set_measure_b(10.4)
        assert pane._measure_a_lines and pane._measure_a_lines[0].movable
        pane._measure_a_lines[0].setValue(0.5)
        pane._measure_a_lines[0].sigPositionChangeFinished.emit(pane._measure_a_lines[0])
        assert pane._measure_a == pytest.approx(pane.master_at(0.5))

        pane.set_channel_pinned(pane.channels[0].reader.key, True)
        for mode in (PLOT_MODE_GROUPED, PLOT_MODE_OVERLAY, PLOT_MODE_HEATMAP):
            pane.set_view_mode(mode)
            assert not pane._pinned_layout.isHidden()

        hovered: list[object] = []
        pane.hovered_channel_changed.connect(hovered.append)
        center = pane._mode_view.plot_item.vb.sceneBoundingRect().center()
        pane._interactions._apply_mode_moved(center)
        assert hovered and isinstance(hovered[-1], ChannelKey)
        assert pane._interactions._hover._pill is not None
    finally:
        pane.shutdown()
        pane.close()


def test_s3_03_13_measure_camera_frames_and_plot_view_undo(qtbot, tmp_path: Path) -> None:
    win = MainWindow()
    qtbot.addWidget(win)
    win.show()
    fake_pane = SimpleNamespace(
        _label_text="CamA",
        _frame_times=np.arange(150, dtype=np.float64) * 0.02,
        time_pos=1.0,
        time_map=TimeMap(),
        has_footage_at_master=lambda _t: True,
        frame_record_at=lambda t: (round(t * 50.0), t),
        displayed_frame_rate_now=lambda: 50.0,
        _nominal_fps=30.0,
        close=lambda: None,
        deleteLater=lambda: None,
    )
    win.video_grid._paths = ["/tmp/cam_a.mp4"]
    win.video_grid.panes = [fake_pane]  # type: ignore[list-item]
    try:
        win._on_measure_changed(1.0, 2.0)
        txts = [w.text() for w in win.readout_panel._delta_extra_widgets if hasattr(w, "text")]
        assert "CamA" in "\n".join(txts) and "50 frames" in "\n".join(txts)
        win.video_grid._paths.clear()
        win.video_grid.panes.clear()
        cache_dir = tmp_path / "undo_pyr"
        cache_dir.mkdir(parents=True, exist_ok=True)
        t = np.linspace(0.0, 5.0, 51, dtype=np.float64)
        for ch in ("a", "b"):
            PyramidBuilder(cache_dir, ch).build_and_save(t, np.cos(t))
        win.plot_pane.set_timeline_bounds(0.0, 5.0)
        win.plot_pane.load_channels(cache_dir, ["a", "b"], source_id="s.csv")
        win.plot_pane.wait_for_pending_rows()
        win.plot_pane._on_user_view_mode_changed(PLOT_MODE_HEATMAP)
        toggle_channel_pin(win.plot_pane, ChannelKey("s.csv", "a"))
        assert win.plot_pane.pinned_channel_keys() == (("s.csv", "a"),) and win.document.can_undo
        win.document.undo(win._mutations)
        win.document.undo(win._mutations)
        assert win.plot_pane.view_mode == PLOT_MODE_STACKED
    finally:
        win.video_grid._paths.clear()
        win.video_grid.panes.clear()
        win.close()


def test_s3_05_10_15_video_grid_header_cursor_and_overlay_time(qtbot) -> None:
    grid = VideoGrid()
    qtbot.addWidget(grid)
    grid.resize(600, 240)
    grid.show()
    try:
        p1, p2 = grid.add_pane("/tmp/nonexistent_1.mp4"), grid.add_pane("/tmp/nonexistent_2.mp4")
        for idx, pane in enumerate((p1, p2), 1):
            pane.surface.set_video_size(100, 80)
            pane.set_label(f"Cam {idx}")
        qtbot.wait(20)
        p1.surface.set_pan_mode(True)
        assert p1.surface.cursor().shape() != Qt.CursorShape.OpenHandCursor
        p1.surface.zoom_by(2.0)
        assert p1.surface.cursor().shape() == Qt.CursorShape.OpenHandCursor
        p1.surface.reset_view()
        assert p1.surface.cursor().shape() != Qt.CursorShape.OpenHandCursor
        assert not grid.eventFilter(
            p1, _mouse(p1, QEvent.Type.MouseButtonPress, QPointF(p1.lbl_name.geometry().center()))
        )
        p1.paint_canvas.set_plugin_overlay_source(lambda _t: ())
        p1.paint_canvas.update_time(1.25)
        assert p1.paint_canvas.t == pytest.approx(1.25)
    finally:
        grid.shutdown()
        grid.close()


def test_s3_15_16_pose_proofreading_escape_and_marker_delete(
    qtbot, monkeypatch, tmp_path: Path
) -> None:
    win = MainWindow()
    qtbot.addWidget(win)
    win.show()
    cache_dir = tmp_path / "pose_pyr"
    cache_dir.mkdir(parents=True, exist_ok=True)
    times = np.arange(6, dtype=np.float64) * 0.1
    xs = np.array([10.0, 12.0, np.nan, 16.0, 18.0, 20.0])
    ys = np.array([20.0, 22.0, np.nan, 26.0, 28.0, 30.0])
    PyramidBuilder(cache_dir, "nose_x").build_and_save(times, xs)
    PyramidBuilder(cache_dir, "nose_y").build_and_save(times, ys)
    tm = TimeMap()
    pose_id = str(tmp_path / "pose.csv")
    rx = MappedChannelReader(PyramidReader(cache_dir, "nose_x"), tm, pose_id)
    ry = MappedChannelReader(PyramidReader(cache_dir, "nose_y"), tm, pose_id)
    try:
        pane = win.video_grid.add_pane("/tmp/cam_pose.mp4")
        pane.surface.set_video_size(64, 64)
        pane.set_overlay_tracks([OverlayTrack(label="DLC", points={"nose": (rx, ry)})])
        place_missing_point(win, PointKey(pose_id, "nose", 0), "nose", (10.0, 20.0))
        place_missing_point(win, PointKey(pose_id, "nose", 4), "nose", (50.0, 60.0))
        assert interpolate_point_edits(win, PointKey(pose_id, "nose", 4), (50.0, 60.0), "nose") == 3
        assert win.point_edits.get(PointKey(pose_id, "nose", 2)) == pytest.approx((30.0, 40.0))
        win.document.undo(win._mutations)
        assert win.point_edits.get(PointKey(pose_id, "nose", 2)) is None
        set_point_to_missing(win, PointKey(pose_id, "nose", 0), "nose")
        ov0 = win.point_edits.get(PointKey(pose_id, "nose", 0))
        assert ov0 is not None and math.isnan(ov0[0])
        win.video_grid.set_bodypart_visible("nose", False)
        pane.paint_canvas.t = 0.4
        assert pane.paint_canvas._resolve(pane.paint_canvas.tracks[0]) == []
        win.video_grid.show_all_bodyparts()
        win._act_fix_tracker.setChecked(True)
        mk_key = PointKey(CUSTOM_MARKER_SOURCE, "m1", 0)
        pane.paint_canvas._drag = SimpleNamespace(
            key=mk_key, name="m1", before=(5.0, 5.0), position=(9.0, 9.0)
        )
        esc = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Escape, Qt.KeyboardModifier.NoModifier)
        assert handle_escape_key(win, win, esc) and pane.paint_canvas._drag is None
        assert handle_escape_key(win, win, esc) and not win._act_fix_tracker.isChecked()
        pane.set_custom_markers({0: [("m1", 20.0, 20.0)]})
        pane.paint_canvas._current_frame = lambda: 0  # type: ignore[method-assign]
        win.video_grid.set_point_edit_mode(True)
        menus: list[list[str]] = []

        class _CapMenu(QMenu):
            def exec(self, *_a: object) -> None:  # type: ignore[override]
                menus.append([a.text() for a in self.actions() if a.text()])

        monkeypatch.setattr("avialsync.ui.menus.pane_menu.QMenu", _CapMenu)
        sc, ox, oy = pane.paint_canvas._video_scale()
        pt = pane.paint_canvas.mapToGlobal(QPoint(round(ox + 20.0 * sc), round(oy + 20.0 * sc)))
        show_pane_menu(win, "/tmp/cam_pose.mp4", pt)
        assert menus and any("Delete 3D marker m1" in item for item in menus[0])
    finally:
        rx.source_reader.close()
        ry.source_reader.close()
        win.close()


class _FloatRoiStack(ImagingSource):
    @classmethod
    def can_open(cls, path: Path) -> float:
        return 1.0

    def open(self, path: Path, config: dict) -> ImagingMetadata:
        boxes = {"roi0": (0, 0, 7, 7), "roi1": (8, 8, 7, 7)}
        return ImagingMetadata(
            4, 16, 16, "float32", np.arange(4) * 0.1, "synthetic", 1, roi_boxes=boxes
        )

    def read_frame(self, index: int, channel: int = 0) -> np.ndarray:
        arr = np.full((16, 16), float(index * 10.0), dtype=np.float32)
        arr[8:15, 8:15] = float(50.0 + index * 20.0)
        return arr

    def close(self) -> None:
        pass


def test_s3_08_09_imaging_projections_and_roi_linking(qtbot, tmp_path: Path) -> None:
    assert compute_scale_bar(256, 2.0, 1.5) is not None
    win = MainWindow()
    qtbot.addWidget(win)
    win.resize(1100, 720)
    win.show()
    try:
        cache_dir = tmp_path / "rois_pyr"
        cache_dir.mkdir(parents=True, exist_ok=True)
        t = np.linspace(0.0, 0.3, 31, dtype=np.float64)
        for name in ("Df.roi0", "Df.roi1"):
            PyramidBuilder(cache_dir, name).build_and_save(t, np.sin(t))
        win.plot_pane.set_timeline_bounds(0.0, 0.3)
        chs, vis = ["Df.roi0", "Df.roi1"], {"Df.roi1": False}
        win.plot_pane.load_channels(cache_dir, chs, source_id="rois.nwb", visibility=vis)
        win.plot_pane.wait_for_pending_rows()
        win.sidebar.add_sensor("rois.nwb", chs, channel_visibility=vis)
        win.plot_pane.set_view_mode(PLOT_MODE_HEATMAP)
        meta = _FloatRoiStack().open(Path("stack.nwb"), {})
        win.imaging_pane.setVisible(True)
        win.imaging_pane.add_source("stack.nwb", _FloatRoiStack, {}, meta)
        win.imaging_pane.set_cursor(0.0)
        qtbot.waitUntil(lambda: win.imaging_pane._image is not None, timeout=3000)
        ctrl = win.imaging_pane.controls
        assert ctrl.full_range_button.isEnabled() and ctrl.all_rois_check.isEnabled()
        assert format_effective_windows(ctrl.view()) != ""
        ctrl.all_rois_check.setChecked(True)
        assert win.imaging_pane.frame_label._show_all_rois
        for mode, label in ((PROJECTION_MAX, "max projection"), (PROJECTION_STD, "std projection")):
            ctrl.projection_combo.setCurrentIndex(ctrl.projection_combo.findData(mode))
            qtbot.waitUntil(
                lambda expected=label: expected in win.imaging_pane.status_label.text(),
                timeout=3000,
            )
        win.imaging_pane._on_pixel_clicked(10, 10)
        assert win.plot_pane.view_mode == PLOT_MODE_HEATMAP
        assert win.plot_pane.is_channel_visible(ChannelKey("rois.nwb", "Df.roi1"))
        assert win.document.can_undo
    finally:
        win.imaging_pane.shutdown()
        win.close()


def _drag(widget: QWidget, p0: QPointF, p1: QPointF, mods: Qt.KeyboardModifier) -> None:
    widget.mousePressEvent(_mouse(widget, QEvent.Type.MouseButtonPress, p0, mods=mods))
    widget.mouseMoveEvent(
        _mouse(widget, QEvent.Type.MouseMove, p1, btns=Qt.MouseButton.LeftButton, mods=mods)
    )
    widget.mouseReleaseEvent(_mouse(widget, QEvent.Type.MouseButtonRelease, p1, mods=mods))


def test_s3_09_trackpad_pan_and_3d_orthographic_presets(qtbot) -> None:
    from avialsync.ui.imaging_frame_view import ImagingFrameView

    fv = ImagingFrameView()
    qtbot.addWidget(fv)
    fv.resize(200, 200)
    fv.show()
    fv.set_image(QImage(64, 64, QImage.Format.Format_Grayscale8))
    fv.zoom_by(3.0)
    clicked: list[tuple[int, int]] = []
    fv.pixel_clicked.connect(lambda x, y: clicked.append((x, y)))
    p0, p1 = QPointF(40.0, 40.0), QPointF(55.0, 50.0)
    _drag(fv, p0, p1, Qt.KeyboardModifier.ControlModifier)
    assert not clicked and not fv._pan.isNull()

    t3d = Tracking3DPane()
    qtbot.addWidget(t3d)
    t3d.resize(400, 300)
    t3d.show()
    az_before = t3d.canvas._azimuth
    _drag(t3d.canvas, p0, p1, Qt.KeyboardModifier.ShiftModifier)
    assert t3d.canvas._azimuth == pytest.approx(az_before) and not t3d.canvas._pan.isNull()

    t3d.top_view_button.click()
    assert t3d.canvas._elevation == pytest.approx(1.48)
    t3d.side_view_button.click()
    assert t3d.canvas._azimuth == pytest.approx(math.radians(90.0))
    t3d.front_view_button.click()
    assert t3d.canvas._azimuth == pytest.approx(0.0) and t3d.canvas._elevation == pytest.approx(0.0)


def test_s3_layout_proportions_v2_and_empty_note_buttons(qtbot, monkeypatch) -> None:
    settings = app_settings()
    settings.remove("splitter/proportions_v2")
    settings.remove("splitter/proportions_v3")
    donor = MainWindow()
    qtbot.addWidget(donor)
    try:
        donor._v_splitter.setSizes([116, 190])
        settings.setValue("splitter/vertical", donor._v_splitter.saveState())
    finally:
        donor.close()
    win = MainWindow()
    qtbot.addWidget(win)
    try:
        win.resize(1280, 800)
        win.show()
        QApplication.processEvents()
        assert win.readout_panel.empty_note.button.isHidden()
        assert win.message_panel._empty.button.isHidden()
        assert win.readout_panel.empty_note.button.action is win._act_open_sensor
        monkeypatch.setattr(win.video_grid, "pane_paths", lambda: ["/rec/cam.mp4"])
        win._refresh_empty_state()
        win._pane_proportions.reapply()
        assert not win.readout_panel.empty_note.button.isHidden()
        assert not win.message_panel._empty.button.isHidden()
        videos, plots = win._v_splitter.sizes()
        assert videos > 1.8 * plots
        win._pane_resize_timer.stop()
        win._pane_proportions.set_fractions(win._v_splitter, (0.58, 0.42))
        win._pane_proportions.reapply()
        session_controller.save_geometry(win)
    finally:
        win.close()
    win2 = MainWindow()
    qtbot.addWidget(win2)
    try:
        win2.resize(1280, 800)
        win2.show()
        QApplication.processEvents()
        monkeypatch.setattr(win2.video_grid, "pane_paths", lambda: ["/rec/cam.mp4"])
        win2._refresh_empty_state()
        win2._pane_proportions.reapply()
        v2, p2 = win2._v_splitter.sizes()
        assert v2 / (v2 + p2) == pytest.approx(0.58, abs=0.02)
    finally:
        win2.close()


class _StubVideoLoader(VideoSource):
    @classmethod
    def can_open(cls, path: Path) -> float:
        return 1.0

    def label(self) -> str:
        return "Video"

    def open(self, path: Path, config: dict) -> None:
        pass

    def needs_conversion(self) -> bool:
        return False

    def prepare(self, progress_cb) -> Path:
        return Path("/rec/cam.mp4")

    def media_path(self) -> Path:
        return Path("/rec/cam.mp4")

    def start_time(self) -> float | None:
        return None

    def time_bounds(self) -> tuple[float, float]:
        return (0.0, 10.0)

    def frame_times(self) -> np.ndarray | None:
        return np.arange(10, dtype=np.float64) * 0.1

    def fps(self) -> float:
        return 10.0

    def video_metadata(self) -> VideoMetadata:
        return VideoMetadata(codec="h264", width=640, height=360, nominal_fps=10.0, duration=1.0)


def test_s3_visual_dominance_imaging_width_and_4cam_auto_grid(qtbot, monkeypatch) -> None:
    monkeypatch.setattr("avialsync.ui.video_pane.VideoPane.open", lambda _self, _path: None)
    settings = app_settings()
    settings.setValue("splitter/proportions_v3", '{"vertical":[0.28,0.72]}')
    win_v3d = MainWindow()
    qtbot.addWidget(win_v3d)
    try:
        win_v3d.resize(1280, 800)
        win_v3d.show()
        win_v3d._create_video_pane("/rec/v3d.mp4", _StubVideoLoader(), "/rec/v3d.mp4")
        win_v3d.tracking_3d_pane.setVisible(True)
        win_v3d.workspace.sync_visual_media_layout(has_videos=True, has_3d=True, has_imaging=False)
        QApplication.processEvents()
        v3d_top, v3d_plots = win_v3d._v_splitter.sizes()
        assert v3d_top > 1.8 * v3d_plots
    finally:
        win_v3d.close()
        settings.remove("splitter/proportions_v3")

    win = MainWindow()
    qtbot.addWidget(win)
    try:
        win.resize(1280, 800)
        win.show()
        QApplication.processEvents()

        meta = _FloatRoiStack().open(Path("stack.nwb"), {})
        win.imaging_pane.add_source("stack.nwb", _FloatRoiStack, {}, meta)
        imaging_integration._reveal(win)
        win._refresh_empty_state()
        win._pane_proportions.reapply()
        QApplication.processEvents()
        assert win.workspace.video_column.isHidden()
        assert win.imaging_splitter.width() > 0.9 * win.workspace.media.width()
        top_h, plot_h = win._v_splitter.sizes()
        assert top_h > 1.8 * plot_h

        for idx in (1, 2):
            cam = f"/rec/cam_{idx}.mp4"
            win._create_video_pane(cam, _StubVideoLoader(), cam)
        QApplication.processEvents()
        assert not win.workspace.video_column.isHidden()
        assert win.video_grid.grid_mode is False and not win._act_grid_view.isChecked()

        for idx in (3, 4):
            cam = f"/rec/cam_{idx}.mp4"
            win._create_video_pane(cam, _StubVideoLoader(), cam)
        QApplication.processEvents()
        assert win.video_grid.grid_mode is True
        assert win._act_grid_view.isChecked() and win.view_toolbar.grid_view_button.isChecked()
        win._act_grid_view.trigger()
        assert win.video_grid.grid_mode is False
        win._create_video_pane("/rec/cam_5.mp4", _StubVideoLoader(), "/rec/cam_5.mp4")
        assert win.video_grid.grid_mode is False
    finally:
        win.imaging_pane.shutdown()
        win.close()
