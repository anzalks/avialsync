"""Tests for multi-channel Set Measure <-> A-B marker sync and past-to-future ordering."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest
from PySide6.QtWidgets import QApplication
from shiboken6 import isValid

from avialsync.core.pyramid import PyramidBuilder
from avialsync.ui.annotations import AnnotationStore, VideoFrame, marker_rows
from avialsync.ui.ethogram_bar import EthogramBar, EthogramSlot
from avialsync.ui.main_window import MainWindow


def _populate_window_channels(window: MainWindow, tmp_path: Path) -> None:
    cache_dir = tmp_path / "meas_pyr"
    cache_dir.mkdir(parents=True, exist_ok=True)
    t = np.linspace(0.0, 10.0, 200)
    names = ["emg_left", "emg_right", "ttl_stim", "wheel_vel"]
    for idx, name in enumerate(names):
        PyramidBuilder(cache_dir, name).build_and_save(t, np.sin(t + idx))
    window.plot_pane.load_channels(cache_dir, names, source_id="/rig/daq.csv")
    window.plot_pane.wait_for_pending_rows()
    window.transport.set_bounds(0.0, 10.0)
    window.plot_pane.set_timeline_bounds(0.0, 10.0)


def test_set_measure_marks_every_channel_and_syncs_with_ab_markers_and_clear(
    qapp: QApplication, qtbot, tmp_path: Path
) -> None:
    """Set Measure on any channel marks all channels/bands and maps bidirectionally with A-B."""
    window = MainWindow()
    qtbot.addWidget(window)
    window.resize(1280, 800)
    window.show()
    qapp.processEvents()
    try:
        _populate_window_channels(window, tmp_path)
        qapp.processEvents()

        # Set Measure A on plot_pane -> marks all 4 stacked rows AND mode view AND Transport A!
        window.plot_pane.set_measure_a(2.0)
        qapp.processEvents()
        owners_a = {
            getattr(line, "_owner_plot_item", None) for line in window.plot_pane._measure_a_lines
        }
        for ch in window.plot_pane.channels:
            assert ch.plot_item in owners_a
        assert window.transport._ab_in_t == pytest.approx(2.0)
        assert window.transport._ab_in_btn.isChecked()
        assert window.transport.overview._ab_pins == (pytest.approx(2.0), None)

        # Set Measure B -> marks all 4 stacked rows AND sets Transport B!
        window.plot_pane.set_measure_b(6.5)
        qapp.processEvents()
        owners_b = {
            getattr(line, "_owner_plot_item", None) for line in window.plot_pane._measure_b_lines
        }
        for ch in window.plot_pane.channels:
            assert ch.plot_item in owners_b
        assert window.transport.ab_range() == pytest.approx((2.0, 6.5))
        assert window.transport._ab_out_btn.isChecked()

        # Switch to Grouped mode -> every group band (_extra_plots included) gets Measure A & B!
        window.plot_pane.set_view_mode("grouped")
        qapp.processEvents()
        mode_view = window.plot_pane._mode_view
        assert len(mode_view._extra_plots) >= 1
        grouped_owners = {
            getattr(line, "_owner_plot_item", None) for line in window.plot_pane._measure_a_lines
        }
        for band_plot in (mode_view.plot_item, *mode_view._extra_plots):
            assert band_plot in grouped_owners

        # Clicking Clear next to A-B markers clears BOTH Transport A-B AND PlotPane Measure!
        window.transport._ab_clear_btn.click()
        qapp.processEvents()
        assert window.transport._ab_in_t is None
        assert window.transport._ab_out_t is None
        assert window.plot_pane._measure_a is None
        assert window.plot_pane._measure_b is None
        assert window.plot_pane._measure_a_lines == []
        assert window.plot_pane._measure_b_lines == []

        # Setting A-B in reverse order (t+ = 7.0 then t- = 1.5) via Transport normalizes linearly
        # and draws Measure A/B across all plot channels!
        window.transport.set_time(7.0)
        window.transport.ab_in()
        window.transport.set_time(1.5)
        window.transport.ab_out()
        qapp.processEvents()
        assert window.transport._ab_in_t == pytest.approx(1.5)
        assert window.transport._ab_out_t == pytest.approx(7.0)
        assert window.player._ab_in == pytest.approx(1.5)
        assert window.player._ab_out == pytest.approx(7.0)
        assert window.plot_pane._measure_a == pytest.approx(1.5)
        assert window.plot_pane._measure_b == pytest.approx(7.0)

        # Clear Measure from plot clears Transport A-B too!
        window.plot_pane.clear_measure()
        qapp.processEvents()
        assert window.transport._ab_in_t is None
        assert window.transport._ab_out_t is None
    finally:
        if isValid(window):
            window.close()


def test_ethogram_and_annotation_marking_in_reverse_order_is_always_past_to_future(
    qtbot,
) -> None:
    """Clicking/pressing a key at t+ then t- always records linear [t-, t+] and t- frames."""
    store = AnnotationStore()
    store.frame_resolver = lambda t: [
        VideoFrame(path="/rig/cam0.mp4", frame_index=round(t * 30), media_timestamp=t)
    ]
    bar = EthogramBar(store)
    qtbot.addWidget(bar)
    bar.set_slots(
        [
            EthogramSlot(1, "Grooming", "bout"),
            EthogramSlot(2, "Rear", "point"),
        ]
    )

    # Start bout at future frame t+ = 8.0 (frame 240), end bout at past frame t- = 2.5 (frame 75)
    bar.trigger_slot(
        1,
        8.0,
        video_frames=[VideoFrame(path="/rig/cam0.mp4", frame_index=240, media_timestamp=8.0)],
    )
    prose = bar.trigger_slot(
        1,
        2.5,
        video_frames=[VideoFrame(path="/rig/cam0.mp4", frame_index=75, media_timestamp=2.5)],
    )
    assert "2.500–8.000s" in prose
    assert len(store.markers) == 1
    bout = store.markers[0]
    assert bout.t_start == pytest.approx(2.5)
    assert bout.t_end == pytest.approx(8.0)
    assert bout.video_frames[0].frame_index == 75
    assert bout.video_frames[0].media_timestamp == pytest.approx(2.5)

    # Direct add_range with reversed t+ -> t- also resolves video_frames at t-
    direct = store.add_range(
        9.0,
        1.0,
        "Freeze",
        video_frames=[VideoFrame(path="/rig/cam0.mp4", frame_index=270, media_timestamp=9.0)],
    )
    assert direct.t_start == pytest.approx(1.0)
    assert direct.t_end == pytest.approx(9.0)
    assert direct.video_frames[0].frame_index == 30

    # Point keys marked at t+ = 6.0 then t- = 0.5 export linearly past-to-future
    bar.trigger_slot(2, 6.0)
    bar.trigger_slot(2, 0.5)
    rows = marker_rows(store.markers)
    exported_times = [float(r[2]) for r in rows]
    assert exported_times == sorted(exported_times)
