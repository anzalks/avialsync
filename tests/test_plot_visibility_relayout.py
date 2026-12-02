"""Regression tests for plot geometry recovery after hiding or clearing all channels."""

from __future__ import annotations

from pathlib import Path

import numpy as np
from PySide6.QtWidgets import QApplication

from avialsync.core.pyramid import PyramidBuilder
from avialsync.ui.plot_pane import PlotPane


def _build_channels(tmp_path: Path, count: int) -> tuple[Path, list[str]]:
    cache_dir = tmp_path / f"pyr_{count}"
    cache_dir.mkdir(parents=True, exist_ok=True)
    times = np.linspace(0.0, 10.0, 500)
    names: list[str] = []
    for idx in range(count):
        name = f"group{idx % 2}_ch{idx}"
        values = np.sin(times + idx * 0.4)
        PyramidBuilder(cache_dir, name).build_and_save(times, values)
        names.append(name)
    return cache_dir, names


def test_unchecking_all_channels_one_by_one_and_restoring_fills_plot_area(
    qapp: QApplication, qtbot, tmp_path: Path
) -> None:
    """Unchecking every plot one-by-one and turning any plot back on must fill the viewport."""
    cache_dir, names = _build_channels(tmp_path, 4)
    pane = PlotPane()
    qtbot.addWidget(pane)
    pane.resize(920, 420)
    pane.show()
    qapp.processEvents()

    pane.load_channels(cache_dir, names, source_id="/rig/board.csv")
    pane.wait_for_pending_rows()
    pane.set_timeline_bounds(0.0, 10.0)
    qapp.processEvents()

    viewport_w = pane._plot_scroll.viewport().width()
    assert viewport_w > 700
    initial_vb_w = pane.channels[0].plot_item.vb.geometry().width()
    assert initial_vb_w > viewport_w * 0.75

    # Uncheck every channel one by one (the exact user gesture in Sources tree).
    for name in names:
        pane.set_channel_visible(name, False)
        qapp.processEvents()
    assert pane._master_plot is None

    # Bring back a non-zero channel first (e.g. second channel) — must not link to a hidden 8px ch0!
    pane.set_channel_visible(names[1], True)
    qapp.processEvents()
    assert pane.graphics_layout.ci.geometry().width() >= viewport_w - 4
    assert pane.channels[1].plot_item.vb.geometry().width() >= initial_vb_w - 4

    # Hide again and bring back channel 0, then the remaining channels one by one.
    pane.set_channel_visible(names[1], False)
    qapp.processEvents()
    for name in names:
        pane.set_channel_visible(name, True)
        qapp.processEvents()
        ch = next(c for c in pane.channels if c.name == name)
        assert ch.plot_item.vb.geometry().width() >= initial_vb_w - 4
    assert pane.graphics_layout.ci.geometry().height() >= pane._plot_scroll.viewport().height() - 4


def test_bulk_hide_all_and_show_all_for_small_and_large_channel_sets(
    qapp: QApplication, qtbot, tmp_path: Path
) -> None:
    """Both <=8 and >8 batch visibility paths restore full plot width and height."""
    for count in (4, 12):
        cache_dir, names = _build_channels(tmp_path, count)
        pane = PlotPane()
        qtbot.addWidget(pane)
        pane.resize(900, 400)
        pane.show()
        qapp.processEvents()

        pane.load_channels(cache_dir, names, source_id=f"/rig/s_{count}.csv")
        pane.wait_for_pending_rows()
        pane.set_timeline_bounds(0.0, 10.0)
        qapp.processEvents()

        viewport_w = pane._plot_scroll.viewport().width()
        pane.set_channels_visible({name: False for name in names})
        qapp.processEvents()
        assert pane._master_plot is None

        pane.set_channels_visible({name: True for name in names})
        qapp.processEvents()
        assert pane.graphics_layout.ci.geometry().width() >= viewport_w - 4
        for ch in pane.channels:
            assert ch.plot_item.vb.geometry().width() > viewport_w * 0.75
        pane.close()


def test_removing_channels_one_by_one_and_reloading_fills_plot_area(
    qapp: QApplication, qtbot, tmp_path: Path
) -> None:
    """Closing channels manually one-by-one and loading again fills the plot area."""
    cache_dir, names = _build_channels(tmp_path, 3)
    pane = PlotPane()
    qtbot.addWidget(pane)
    pane.resize(880, 380)
    pane.show()
    qapp.processEvents()

    pane.load_channels(cache_dir, names, source_id="/rig/manual.csv")
    pane.wait_for_pending_rows()
    qapp.processEvents()
    viewport_w = pane._plot_scroll.viewport().width()

    for name in names:
        pane.remove_channel(name)
        qapp.processEvents()
    assert pane.channels == []
    assert pane._master_plot is None

    pane.load_channels(cache_dir, names, source_id="/rig/manual.csv")
    pane.wait_for_pending_rows()
    qapp.processEvents()
    assert pane.graphics_layout.ci.geometry().width() >= viewport_w - 4
    for ch in pane.channels:
        assert ch.plot_item.vb.geometry().width() > viewport_w * 0.75


def test_grouped_overlay_and_pinned_modes_recover_after_clearing_all_visible(
    qapp: QApplication, qtbot, tmp_path: Path
) -> None:
    """Grouped, Overlaid, Heatmap, and Pinned stacks never stay compressed after hiding all."""
    cache_dir, names = _build_channels(tmp_path, 4)
    pane = PlotPane()
    qtbot.addWidget(pane)
    pane.resize(900, 420)
    pane.show()
    qapp.processEvents()

    pane.load_channels(cache_dir, names, source_id="/rig/modes.csv")
    pane.wait_for_pending_rows()
    pane.set_timeline_bounds(0.0, 10.0)
    pane.set_channel_pinned(names[0], True)
    qapp.processEvents()

    # Pinned + Stacked hide all -> show all
    pane.set_channels_visible({name: False for name in names})
    qapp.processEvents()
    pane.set_channels_visible({name: True for name in names})
    qapp.processEvents()
    assert pane._pinned_layout.ci.geometry().width() > 700
    assert pane.channels[0].plot_item.vb.geometry().width() > 650

    for mode in ("grouped", "overlay", "heatmap"):
        pane.set_view_mode(mode)
        qapp.processEvents()
        pane.set_channels_visible({name: False for name in names})
        qapp.processEvents()
        pane.set_channels_visible({name: True for name in names})
        qapp.processEvents()
        mode_w = pane._mode_view._scroll.viewport().width()
        assert pane._mode_view.graphics_layout.ci.geometry().width() >= mode_w - 4
        assert pane._mode_view.plot_item.vb.geometry().width() > mode_w * 0.70
