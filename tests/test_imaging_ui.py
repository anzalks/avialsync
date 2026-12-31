"""Imaging viewer integration with the master clock and session document (D-190)."""

from pathlib import Path

import numpy as np
import pytest
import tifffile
from PySide6.QtCore import Qt
from shiboken6 import isValid

from avialsync.core.session import SessionState
from avialsync.loaders.imaging_loader import TIFFImagingLoader
from avialsync.ui.main_window import MainWindow

_TIMEOUT = 10_000


@pytest.fixture
def window(qtbot):
    win = MainWindow()
    qtbot.addWidget(win)
    win.show()
    yield win
    if isValid(win):
        win.close()


def _two_channel_stack(path: Path) -> np.ndarray:
    """Channel 0 brightens frame by frame; channel 1 is a fixed left/right split."""
    frames = []
    for index in range(6):
        green = np.full((24, 32), 100 + 100 * index, np.uint16)
        magenta = np.zeros((24, 32), np.uint16)
        magenta[:, 16:] = 1000
        frames.append(np.stack([green, magenta]))
    stack = np.stack(frames)
    tifffile.imwrite(path, stack, ome=True, metadata={"axes": "TCYX", "TimeIncrement": 0.1})
    return stack


def _open(window: MainWindow, qtbot, path: Path, config: dict | None = None) -> None:
    window.load_imaging(path, TIFFImagingLoader, config or {})
    qtbot.waitUntil(lambda: str(path) in window.imaging_pane.source_paths(), timeout=_TIMEOUT)
    qtbot.waitUntil(lambda: window.imaging_pane._worker is not None, timeout=_TIMEOUT)


def _picture(window: MainWindow, qtbot) -> np.ndarray:
    """Wait for the pane to show a fresh picture and return it as RGB."""
    pane = window.imaging_pane
    pane._image = None
    pane._rerender()
    qtbot.waitUntil(lambda: pane._image is not None, timeout=_TIMEOUT)
    image = pane._image.convertToFormat(pane._image.Format.Format_RGB888)
    data = np.frombuffer(image.constBits(), np.uint8, image.sizeInBytes())
    return (
        data.reshape(image.height(), image.bytesPerLine())[:, : image.width() * 3]
        .reshape(image.height(), image.width(), 3)
        .copy()
    )


def test_imaging_follows_master_time_below_the_3d_view(window, qtbot, tmp_path):
    path = tmp_path / "calcium.tif"
    stack = np.stack([np.full((24, 32), index * 100, np.uint16) for index in range(4)])
    tifffile.imwrite(path, stack, photometric="minisblack")
    _open(window, qtbot, path, {"fps": 10.0})
    pane = window.imaging_pane
    assert pane.isVisible() and window.imaging_splitter.isVisible()
    assert window.imaging_splitter.widget(0) is window.tracking_3d_pane
    assert window.imaging_splitter.widget(1) is pane
    assert window.sidebar.btn_open_imaging.isVisible()
    window.player.seek(0.25)
    # The video overlay's readout (D-183, D-196): zero-based frame, then the picture.
    qtbot.waitUntil(
        lambda: pane.status_label.text() == "00:00:00.200 · f 2 / 3 · 32×24 · 16-bit · 10.0 fps",
        timeout=_TIMEOUT,
    )
    pane._on_frame_failed(str(path), pane._last_index, "damaged page")
    assert pane._image is None
    assert pane.frame_label.text() == "Imaging frame unavailable"
    # The session bounds clamp a seek to the stack, so ask the pane directly
    # for a time another, longer source could put the playhead at.
    pane.set_cursor(5.0)
    assert pane.frame_label.text() == "No imaging data at this time"


def test_channels_overlay_and_each_can_be_hidden(window, qtbot, tmp_path):
    path = tmp_path / "two_channel.ome.tif"
    _two_channel_stack(path)
    _open(window, qtbot, path)
    controls = window.imaging_pane.controls
    assert [c.color for c in controls.view().channels] == ["green", "magenta"]
    rgb = _picture(window, qtbot)
    assert rgb[:, 20:, 0].min() > 200, "magenta half carries red"
    assert rgb[:, :10, 0].max() == 0, "the green-only half carries none"
    controls._rows[1].shown.setChecked(False)
    rgb = _picture(window, qtbot)
    assert rgb[..., 0].max() == 0 and rgb[..., 2].max() == 0, "only green remains"
    controls._rows[0].shown.setChecked(False)
    qtbot.waitUntil(lambda: "No channel is shown" in window.imaging_pane.frame_label.text())


def test_brightness_contrast_and_auto_levels_change_only_the_picture(window, qtbot, tmp_path):
    path = tmp_path / "levels.tif"
    stack = np.stack([np.tile(np.arange(32, dtype=np.uint16) * 100, (24, 1)) for _ in range(3)])
    tifffile.imwrite(path, stack, photometric="minisblack")
    _open(window, qtbot, path, {"fps": 5.0})
    pane = window.imaging_pane
    before = _picture(window, qtbot)[0, :, 0].astype(int)
    assert pane.view_for(str(path)).channels[0].measured, "the reference window is kept"
    row = pane.controls._rows[0]
    row.brightness.setValue(50)
    brighter = _picture(window, qtbot)[0, :, 0].astype(int)
    assert brighter.mean() > before.mean()
    row.contrast.setValue(60)
    steeper = _picture(window, qtbot)[0, :, 0].astype(int)
    assert np.count_nonzero((steeper > 0) & (steeper < 255)) < np.count_nonzero(
        (before > 0) & (before < 255)
    )
    pane.auto_button.click()
    assert row.brightness.value() == 0 and row.contrast.value() == 0
    np.testing.assert_allclose(_picture(window, qtbot)[0, :, 0], before, atol=1)
    status = pane.status_label.text()
    assert " · f 0 / 2 · " in status


def test_the_moving_average_is_centred_and_undoable(window, qtbot, tmp_path):
    path = tmp_path / "ramp.ome.tif"
    _two_channel_stack(path)
    _open(window, qtbot, path)
    pane = window.imaging_pane
    pane.controls._rows[1].shown.setChecked(False)
    # Levels are measured on the first picture drawn. Every frame here is one
    # flat value, so letting that race the seek made frame 2 read 0 or 255.
    _picture(window, qtbot)
    window.player.seek(0.25)  # frame 2, green value 300
    raw = _picture(window, qtbot)[0, 0, 1]
    pane.controls.average.setValue(1)  # one frame either side
    qtbot.waitUntil(lambda: "mean of 3" in pane.status_label.text(), timeout=_TIMEOUT)
    # Frames 1-3 average to frame 2's own value: centred, so no shift in time.
    assert _picture(window, qtbot)[0, 0, 1] == raw
    assert window.document.undo(window._mutations)
    assert pane.controls.average.value() == 0
    assert pane.controls.average.text() == "Off"
    assert pane.view_for(str(path)).average == 1
    assert window.document.undo(window._mutations)
    assert pane.view_for(str(path)).channels[1].visible


def test_session_keeps_choices_mapping_and_display(qtbot, window, tmp_path):
    path = tmp_path / "calcium.tif"
    stack = np.stack([np.full((24, 32), index * 100, np.uint16) for index in range(4)])
    tifffile.imwrite(path, stack, photometric="minisblack")
    _open(window, qtbot, path, {"fps": 10.0})
    pane = window.imaging_pane
    pane.controls._rows[0].color.setCurrentIndex(pane.controls._rows[0].color.findData("green"))
    pane.controls.average.setValue(2)
    card = window.sidebar.imaging_widget(str(path))
    assert card is not None, "an imaging stack has a Sources card like a camera (D-196)"
    card.offset_spin.setValue(0.05)
    assert pane.source_config(str(path))[2].offset == 0.05
    assert window.document.undo(window._mutations)
    assert pane.source_config(str(path))[2].offset == 0.0
    assert card.offset_spin.value() == 0.0, "undo shows on the card"
    card.offset_spin.setValue(0.05)

    restored = SessionState.from_dict(window._build_session_state().to_dict())
    entry = restored.imaging[0]
    assert entry.path == str(path)
    assert entry.import_config["fps"] == 10.0
    assert entry.offset == 0.05
    assert entry.display["average"] == 5
    assert entry.display["channels"][0]["color"] == "green"

    window._on_imaging_remove_requested(str(path))
    assert not pane.source_paths()
    assert window.sidebar.imaging_widget(str(path)) is None
    assert window.sidebar.imaging_widget(str(path)) is None
    assert window.sidebar.imaging_widget(str(path)) is None
    assert window.document.undo(window._mutations)
    qtbot.waitUntil(lambda: str(path) in pane.source_paths(), timeout=_TIMEOUT)
    assert pane.view_for(str(path)).average == 5, "undoing a removal brings its display back"
    window.close()

    reopened = MainWindow()
    qtbot.addWidget(reopened)
    reopened.show()
    reopened._restore_session(restored)
    qtbot.waitUntil(lambda: str(path) in reopened.imaging_pane.source_paths(), timeout=_TIMEOUT)
    assert reopened.imaging_pane.metadata_for(str(path)).frame_count == 4
    assert reopened.imaging_pane.view_for(str(path)).channels[0].color == "green"
    assert reopened.imaging_pane.controls.average.value() == 2
    assert reopened.sidebar.imaging_widget(str(path)).offset_spin.value() == 0.05
    reopened.close()


def test_every_typed_average_is_a_window_it_shows(window, qtbot, tmp_path):
    """Typing 2 used to snap back to 1: an even frame count has no centre."""
    path = tmp_path / "ramp.ome.tif"
    _two_channel_stack(path)
    _open(window, qtbot, path)
    box = window.imaging_pane.controls.average
    box.lineEdit().selectAll()
    qtbot.keyClicks(box.lineEdit(), "12")
    qtbot.keyClick(box.lineEdit(), Qt.Key.Key_Return)
    assert box.value() == 12
    assert window.imaging_pane.view_for(str(path)).average == 25
    box.lineEdit().selectAll()
    qtbot.keyClicks(box.lineEdit(), "2")
    qtbot.keyClick(box.lineEdit(), Qt.Key.Key_Return)
    assert box.value() == 2
    assert box.text() == "±2 frames"
    assert window.imaging_pane.view_for(str(path)).average == 5


def test_the_imaging_picture_zooms_like_the_video(window, qtbot, tmp_path):
    path = tmp_path / "ramp.ome.tif"
    _two_channel_stack(path)
    _open(window, qtbot, path)
    _picture(window, qtbot)
    view = window.imaging_pane.frame_label
    strip = view.zoom_controls
    assert strip.isVisible()
    assert [b.accessibleName() for b in (strip.zoom_in_button, strip.zoom_out_button)] == [
        "Zoom in",
        "Zoom out",
    ]
    assert strip.zoom_in_button.toolTip().startswith("Zoom in")
    assert strip.zoom_out_button.toolTip().startswith("Zoom out")
    strip.zoom_in_button.click()
    assert view.zoom() == pytest.approx(1.25)
    strip.zoom_out_button.click()
    strip.zoom_out_button.click()
    assert view.zoom() == 1.0, "never smaller than the fitted picture"
    strip.zoom_in_button.click()
    strip.reset_zoom_button.click()
    assert view.zoom() == 1.0
    assert window.tracking_3d_pane.canvas.zoom_controls is not strip, "each pane zooms alone"


def test_imaging_pan_button_drags_zoomed_view_and_escape_exits_pan_mode(window, qtbot, tmp_path):
    from PySide6.QtCore import QEvent, QPointF
    from PySide6.QtGui import QMouseEvent
    from PySide6.QtTest import QTest

    from avialsync.core.source import ImagingMetadata, ImagingSource

    class _RoiStack(ImagingSource):
        @classmethod
        def can_open(cls, path: Path) -> float:
            return 0.0

        def open(self, path: Path, config: dict) -> ImagingMetadata:
            return ImagingMetadata(
                frame_count=4,
                height=64,
                width=64,
                dtype="uint8",
                frame_times=np.arange(4, dtype=np.float64) * 0.5,
                timing_source="synthetic",
                roi_boxes={"roi1": (4, 20, 56, 24)},
            )

        def read_frame(self, index: int, channel: int = 0) -> np.ndarray:
            del index, channel
            img = np.zeros((64, 64), dtype=np.uint8)
            img[20:44, 16:48] = 200
            return img

        def close(self) -> None:
            pass

    dummy = tmp_path / "pan_rois.bin"
    dummy.write_bytes(b"rois")
    window.resize(960, 640)
    window.show()
    qtbot.waitExposed(window)
    window.load_imaging(dummy, _RoiStack, {})
    pane = window.imaging_pane
    qtbot.waitUntil(lambda: pane._image is not None, timeout=_TIMEOUT)

    view = pane.frame_label
    strip = view.zoom_controls
    layout = strip.layout()
    buttons = [layout.itemAt(i).widget() for i in range(layout.count())]
    assert buttons == [
        strip.zoom_in_button,
        strip.zoom_out_button,
        strip.reset_zoom_button,
        view.pan_button,
    ]
    assert view.pan_button.isCheckable()
    assert not view.pan_button.icon().isNull()
    assert view.pan_button.accessibleName() == "Pan imaging view"
    assert view.pan_button.accessibleDescription() != ""

    clicked_rois: list[str] = []
    pane.roi_clicked.connect(clicked_rois.append)

    # Enable Pan mode and zoom in so left-button drag pans without clicking ROIs.
    view.pan_button.click()
    assert view.pan_mode is True
    for _ in range(4):
        strip.zoom_in_button.click()
    assert view.zoom() > 2.0
    assert view.cursor().shape() == Qt.CursorShape.OpenHandCursor

    before_frac = view.visible_fraction()
    assert before_frac is not None
    p0 = QPointF(view.width() * 0.5, view.height() * 0.5)
    p1 = QPointF(p0.x() - 28.0, p0.y() - 18.0)
    press = QMouseEvent(
        QEvent.Type.MouseButtonPress,
        p0,
        view.mapToGlobal(p0.toPoint()),
        Qt.MouseButton.LeftButton,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
    )
    view.mousePressEvent(press)
    assert view.cursor().shape() == Qt.CursorShape.ClosedHandCursor
    move = QMouseEvent(
        QEvent.Type.MouseMove,
        p1,
        view.mapToGlobal(p1.toPoint()),
        Qt.MouseButton.NoButton,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
    )
    view.mouseMoveEvent(move)
    release = QMouseEvent(
        QEvent.Type.MouseButtonRelease,
        p1,
        view.mapToGlobal(p1.toPoint()),
        Qt.MouseButton.LeftButton,
        Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier,
    )
    view.mouseReleaseEvent(release)
    assert view.cursor().shape() == Qt.CursorShape.OpenHandCursor
    after_frac = view.visible_fraction()
    assert after_frac is not None and after_frac[:2] != before_frac[:2]
    assert clicked_rois == [], "left-dragging in pan mode must not select ROIs"

    # Escape exits imaging pan mode just like video pan mode.
    QTest.keyClick(view, Qt.Key.Key_Escape)
    assert view.pan_mode is False
    assert not view.pan_button.isChecked()


def test_imaging_roi_names_checkbox_is_optional_and_off_by_default(window, qtbot, tmp_path):
    from PySide6.QtGui import QImage, QPainter

    from avialsync.core.source import ImagingMetadata, ImagingSource
    from avialsync.ui.imaging_projection import draw_imaging_overlays

    class _NamedRoiStack(ImagingSource):
        @classmethod
        def can_open(cls, path: Path) -> float:
            return 0.0

        def open(self, path: Path, config: dict) -> ImagingMetadata:
            return ImagingMetadata(
                frame_count=2,
                height=40,
                width=40,
                dtype="uint8",
                frame_times=np.array([0.0, 0.5], dtype=np.float64),
                timing_source="synthetic",
                roi_boxes={"roi42": (10, 20, 8, 8)},
            )

        def read_frame(self, index: int, channel: int = 0) -> np.ndarray:
            del index, channel
            return np.zeros((40, 40), dtype=np.uint8)

        def close(self) -> None:
            pass

    dummy = tmp_path / "named_rois.bin"
    dummy.write_bytes(b"rois")
    window.load_imaging(dummy, _NamedRoiStack, {"show_rois_by_default": True})
    pane = window.imaging_pane
    qtbot.waitUntil(lambda: pane._image is not None, timeout=_TIMEOUT)

    ctrl = pane.controls
    assert ctrl.all_rois_check.isEnabled() and ctrl.all_rois_check.isChecked()
    assert ctrl.roi_names_check.isEnabled()
    assert not ctrl.roi_names_check.isChecked(), "ROI name text starts hidden by default"
    assert pane.frame_label._show_roi_names is False

    ctrl.roi_names_check.click()
    assert ctrl.roi_names_check.isChecked()
    assert pane.frame_label._show_roi_names is True

    # Narrow docked widths wrap the ROI/level row cleanly instead of clipping into Auto.
    ctrl.resize(440, ctrl.sizeHint().height())
    assert ctrl._compact_average_rows is True
    assert ctrl.roi_names_check.geometry().right() < ctrl.auto_button.geometry().left()
    ctrl.resize(900, ctrl.sizeHint().height())
    assert ctrl._compact_average_rows is False

    def _render_label_band(show_names: bool) -> int:
        canvas = QImage(160, 160, QImage.Format.Format_RGB32)
        canvas.fill(0)
        painter = QPainter(canvas)
        try:
            draw_imaging_overlays(
                painter,
                160,
                160,
                0.0,
                0.0,
                3.0,
                40,
                [("roi42", 10.0, 20.0, 8.0, 8.0)],
                True,
                (10.0, 20.0, 8.0, 8.0),
                "roi42",
                3.0,
                None,
                show_roi_names=show_names,
            )
        finally:
            painter.end()
        # Region strictly above the ROI top edge (y = 20 * 3 = 60 -> rows 36..56).
        lit = 0
        for y in range(36, 56):
            for x in range(24, 110):
                if (canvas.pixel(x, y) & 0x00FFFFFF) != 0:
                    lit += 1
        return lit

    assert _render_label_band(False) == 0
    assert _render_label_band(True) > 0


def test_a_stack_opens_with_a_default_reading_that_can_be_changed_and_undone(
    window, qtbot, tmp_path
):
    """No axis question: the data shows at once, and the pane corrects the reading."""
    import h5py

    from avialsync.loaders.imaging_loader import HDF5ImagingLoader

    path = tmp_path / "stack.h5"
    with h5py.File(path, "w") as handle:
        handle.create_dataset("images", data=np.zeros((6, 2, 8, 10), np.uint16))
    window.load_imaging(path, HDF5ImagingLoader, {"fps": 10.0})
    pane = window.imaging_pane
    qtbot.waitUntil(lambda: str(path) in pane.source_paths(), timeout=_TIMEOUT)
    assert pane.metadata_for(str(path)).axes == "TCYX"
    assert pane.layout_row.isVisible()
    assert pane.axes_choice.currentText() == "Time 6 · Channels 2"

    pane.axes_choice.activated.emit(pane.axes_choice.findData("CTYX"))
    qtbot.waitUntil(
        lambda: str(path) in pane.source_paths() and pane.metadata_for(str(path)).axes == "CTYX",
        timeout=_TIMEOUT,
    )
    assert pane.metadata_for(str(path)).frame_count == 2
    assert window.document.undo(window._mutations)
    qtbot.waitUntil(
        lambda: str(path) in pane.source_paths() and pane.metadata_for(str(path)).axes == "TCYX",
        timeout=_TIMEOUT,
    )
    assert pane.source_config(str(path))[1]["fps"] == 10.0, "other choices are kept"


def test_each_acquired_channel_has_a_named_switch_apart_from_its_colour(window, qtbot, tmp_path):
    """Choosing which recorded channel to see is not choosing a display colour."""
    path = tmp_path / "ramp.ome.tif"
    _two_channel_stack(path)
    _open(window, qtbot, path)
    controls = window.imaging_pane.controls
    assert [heading.text() for heading in controls._headings] == [
        "Channel",
        "Colour",
        "Brightness",
        "Contrast",
    ]
    assert [row.shown.text() for row in controls._rows] == ["Ch 1", "Ch 2"]
    assert all(not row.shown.isHidden() for row in controls._rows)
    controls.set_channel_names(("GCaMP", "tdTom"))
    assert [row.shown.text() for row in controls._rows] == ["GCaMP", "tdTom"]
    assert [c.visible for c in controls.view().channels] == [True, True], "names keep the view"


def test_one_channel_still_shows_its_switch(window, qtbot, tmp_path):
    path = tmp_path / "calcium.tif"
    tifffile.imwrite(path, np.zeros((4, 6, 8), np.uint16), photometric="minisblack")
    _open(window, qtbot, path, {"fps": 10.0})
    rows = window.imaging_pane.controls._rows
    assert len(rows) == 1
    assert not rows[0].shown.isHidden()
    assert rows[0].shown.text() == "Ch 1"


def test_stopped_reader_threads_are_released_without_connecting_to_them(qtbot):
    """Connecting to a quitting thread deadlocks under PySide6 6.12, so release is polled."""
    import inspect
    import threading

    from PySide6.QtCore import QObject, QThread

    from avialsync.ui import imaging_pane

    assert ".connect(" not in inspect.getsource(imaging_pane.ImagingPane._stop_worker)

    gate = threading.Event()

    class _Held(QThread):
        def run(self) -> None:
            gate.wait(5)

    running, done = _Held(), QThread()
    done.start()
    done.quit()
    assert done.wait(5000)
    running.start()
    entries = {(running, QObject()), (done, QObject())}
    imaging_pane._ABANDONED.update(entries)
    try:
        imaging_pane._release_finished_threads()
        held = {entry[0] for entry in imaging_pane._ABANDONED & entries}
        assert held == {running}
    finally:
        gate.set()
        assert running.wait(5000)
        imaging_pane._release_finished_threads()
    assert not imaging_pane._ABANDONED & entries


def test_slow_imaging_reader_never_starves_under_rapid_cursor_bursts(window, qtbot, tmp_path):
    """An ImagingSource slower than key-repeat ticks still paints intermediate frames."""
    import threading

    from avialsync.core.source import ImagingMetadata, ImagingSource

    f1_started = threading.Event()
    f1_release = threading.Event()
    f12_release = threading.Event()

    class _GatedSlowSource(ImagingSource):
        @classmethod
        def can_open(cls, path: Path) -> float:
            return 0.0

        def open(self, path: Path, config: dict) -> ImagingMetadata:
            return ImagingMetadata(
                frame_count=16,
                height=24,
                width=24,
                dtype="uint8",
                frame_times=np.arange(16, dtype=np.float64) * 0.25,
                timing_source="synthetic",
            )

        def read_frame(self, index: int, channel: int = 0) -> np.ndarray:
            del channel
            if index == 1:
                f1_started.set()
                f1_release.wait(timeout=5.0)
            elif index == 12:
                f12_release.wait(timeout=5.0)
            return np.full((24, 24), min(255, 20 + index * 15), dtype=np.uint8)

        def close(self) -> None:
            pass

    dummy = tmp_path / "slow.bin"
    dummy.write_bytes(b"slow")
    window.load_imaging(dummy, _GatedSlowSource, {})
    pane = window.imaging_pane
    qtbot.waitUntil(lambda: pane._image is not None, timeout=_TIMEOUT)
    f1_started.clear()
    f1_release.clear()
    f12_release.clear()

    try:
        t1 = 1 * 0.25 + 1e-4
        window.clock.seek(t1)
        pane.set_cursor(t1)
        assert f1_started.wait(timeout=5.0)
        # Advance playhead rapidly through frames 2..12 while frame 1 is still decoding.
        for step_idx in range(2, 13):
            t_step = step_idx * 0.25 + 1e-4
            window.clock.seek(t_step)
            pane.set_cursor(t_step)
        assert pane._last_index == 12

        # Frame 1 finishes first and must still paint live rather than being discarded.
        f1_release.set()
        qtbot.waitUntil(lambda: "f 1 / 15" in pane.status_label.text(), timeout=_TIMEOUT)

        f12_release.set()
        qtbot.waitUntil(lambda: "f 12 / 15" in pane.status_label.text(), timeout=_TIMEOUT)
    finally:
        f1_release.set()
        f12_release.set()


def test_out_of_order_multi_stack_probes_keep_playhead_and_step_across_stacks(
    window, qtbot, tmp_path
):
    """Out-of-order multi-stack probes preserve t=0, sort chronologically, and step across."""
    import threading

    from avialsync.core.source import ImagingMetadata, ImagingSource

    allow_early = threading.Event()

    class _GatedMultiStackSource(ImagingSource):
        @classmethod
        def can_open(cls, path: Path) -> float:
            return 0.0

        def open(self, path: Path, config: dict) -> ImagingMetadata:
            if config.get("wait_for_late"):
                allow_early.wait(timeout=5.0)
            start_s = float(config["start_s"])
            return ImagingMetadata(
                frame_count=6,
                height=16,
                width=16,
                dtype="uint8",
                frame_times=start_s + np.arange(6, dtype=np.float64) * 0.5,
                timing_source="synthetic",
            )

        def read_frame(self, index: int, channel: int = 0) -> np.ndarray:
            del channel
            return np.full((16, 16), 40 + index * 20, dtype=np.uint8)

        def close(self) -> None:
            pass

    early_file = tmp_path / "z_early.bin"
    late_file = tmp_path / "a_late.bin"
    early_file.write_bytes(b"early")
    late_file.write_bytes(b"late")

    pane = window.imaging_pane
    try:
        window.load_imaging(late_file, _GatedMultiStackSource, {"start_s": 50.0})
        window.load_imaging(
            early_file, _GatedMultiStackSource, {"start_s": 0.0, "wait_for_late": True}
        )
        qtbot.waitUntil(lambda: str(late_file) in pane.source_paths(), timeout=_TIMEOUT)
        allow_early.set()
        qtbot.waitUntil(
            lambda: len(pane.source_paths()) == 2 and not window.imaging_pending, timeout=_TIMEOUT
        )
    finally:
        allow_early.set()

    assert window.clock.state.t == pytest.approx(0.0, abs=1e-4)
    assert pane.source_choice.itemData(0) == str(early_file)
    assert pane.source_choice.itemData(1) == str(late_file)
    assert pane.current_source_path() == str(early_file)

    # Scrubbing into late stack auto-switches; stepping back across gap returns to early stack.
    window.player.seek(50.0 + 1e-4, exact=True)
    assert pane.current_source_path() == str(late_file)
    window.player.step_frame(-1)
    assert window.clock.state.t == pytest.approx(2.5, abs=1e-3)
    assert pane.current_source_path() == str(early_file)
