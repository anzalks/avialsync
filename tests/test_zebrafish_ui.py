"""Qt UI integration tests for zebrafish BatchImportDialog and ImagingPane ROI contours."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtGui import QImage, QPainter

from avialsync.core.registry import LoaderRegistry
from avialsync.loaders.zebrafish_imaging import ZebrafishImagingSource
from avialsync.loaders.zebrafish_pose import ZebrafishPoseSource
from avialsync.loaders.zebrafish_roi import ZebrafishROISource
from avialsync.loaders.zebrafish_session import ZebrafishSessionSource
from avialsync.loaders.zebrafish_tracking import ZebrafishBehaviorSource
from avialsync.loaders.zebrafish_video import ZebrafishVideoSource
from avialsync.ui.batch_import_dialog import BatchImportDialog
from avialsync.ui.imaging_pane import ImagingPane, _point_in_or_on_polygon
from avialsync.ui.imaging_projection import draw_imaging_overlays
from tests.test_zebrafish_session import (
    build_2p_imaging_dir,
    build_2026_freely_swimming_dir,
)


def test_batch_import_dialog_preselects_media_and_skips_optional_streams(
    qtbot, tmp_path: Path
) -> None:
    registry = LoaderRegistry(plugin_dirs=[])
    beh_dir = build_2026_freely_swimming_dir(tmp_path)
    img_dir = build_2p_imaging_dir(tmp_path, include_main_h5=True, include_curated_csv=True)

    beh_layout = ZebrafishSessionSource().scan(beh_dir, registry)
    img_layout = ZebrafishSessionSource().scan(img_dir, registry)
    combined_items = [*beh_layout.items, *img_layout.items]

    candidates = [(item.path, item.loader, dict(item.config)) for item in combined_items]
    labels = {str(item.path): item.label for item in combined_items if item.label}
    kinds = {str(item.path): item.kind for item in combined_items if item.kind}

    dialog = BatchImportDialog(candidates, labels=labels, kinds=kinds, registry=registry)
    qtbot.addWidget(dialog)

    initial = dialog.get_selections()
    selected_loaders = [loader for _path, loader, _cfg in initial]
    # Both Video and 2P Imaging are pre-selected, alongside pose, behavior, and ROI traces
    assert ZebrafishVideoSource in selected_loaders
    assert ZebrafishPoseSource in selected_loaders
    assert ZebrafishBehaviorSource in selected_loaders
    assert ZebrafishImagingSource in selected_loaders
    assert ZebrafishROISource in selected_loaders

    selected_paths = {str(path) for path, _loader, _cfg in initial}
    # Optional background movie and raw unregistered 2P stacks default to Skip
    assert not any("background_movie" in p for p in selected_paths)
    assert not any(p.endswith("/raw") for p in selected_paths)

    # Clicking Load All keeps optional _exclusive_group items skipped
    dialog.select_all()
    after_load_all = {str(path) for path, _loader, _cfg in dialog.get_selections()}
    assert after_load_all == selected_paths


def test_imaging_pane_polygon_roi_contours_and_click_hit_testing(qtbot, tmp_path: Path) -> None:
    registry = LoaderRegistry(plugin_dirs=[])
    img_dir = build_2p_imaging_dir(tmp_path, include_main_h5=True, include_curated_csv=True)
    layout = ZebrafishSessionSource().scan(img_dir, registry)
    mc_item = next(
        item
        for item in layout.items
        if item.loader is ZebrafishImagingSource and item.config.get("mode") == "mc_rois"
    )
    src = ZebrafishImagingSource()
    metadata = src.open(mc_item.path, dict(mc_item.config))
    src.close()

    pane = ImagingPane()
    qtbot.addWidget(pane)
    pane.resize(360, 320)
    pane.show()

    clicked_rois: list[str] = []
    pane.roi_clicked.connect(clicked_rois.append)

    pane.add_source(
        str(mc_item.path),
        ZebrafishImagingSource,
        dict(mc_item.config),
        metadata,
        label=mc_item.label,
    )
    try:
        qtbot.waitUntil(lambda: pane._image is not None, timeout=4000)
        # 2-channel stack defaults to ("green", "magenta") and auto-enables All ROIs
        view = pane.view_for(str(mc_item.path))
        assert [ch.color for ch in view.channels] == ["green", "magenta"]
        assert pane.controls.all_rois_check.isEnabled()
        assert pane.controls.all_rois_check.isChecked()

        # unit 10002 polygon is [[10, 10], [12, 10], [12, 12], [10, 12]]
        assert pane._roi_at_image_pixel(11, 11) == "roi10002"
        assert pane._roi_at_image_pixel(0, 0) is None
        pane._on_pixel_clicked(11, 11)
        assert clicked_rois == ["roi10002"]

        # Verify offscreen polygon painting executes cleanly for both All ROIs and highlight
        canvas = QImage(200, 200, QImage.Format.Format_ARGB32)
        painter = QPainter(canvas)
        try:
            draw_imaging_overlays(
                painter,
                200,
                200,
                10.0,
                10.0,
                4.0,
                20,
                [("roi10000", 2.0, 4.0, 3.0, 3.0), ("roi10002", 10.0, 10.0, 3.0, 3.0)],
                True,
                (10.0, 10.0, 3.0, 3.0),
                "roi10002",
                1.0,
                0.231,
                all_roi_contours=metadata.roi_contours,
                roi_highlight_contour=metadata.roi_contours["roi10002"],
            )
        finally:
            painter.end()

        # Verify non-convex / diagonal triangle polygon test rejects outer bbox corner
        triangle = ((0.0, 0.0), (10.0, 0.0), (0.0, 10.0))
        assert _point_in_or_on_polygon(2.0, 2.0, triangle)
        assert not _point_in_or_on_polygon(9.0, 9.0, triangle)
    finally:
        pane.shutdown()


def test_mainwindow_end_to_end_2p_curated_rois(qtbot, tmp_path: Path) -> None:
    from avialsync.core.channel_reader import ChannelKey
    from avialsync.ui.controllers.drop_controller import apply_session_layout
    from avialsync.ui.main_window import MainWindow

    registry = LoaderRegistry(plugin_dirs=[])
    img_dir = build_2p_imaging_dir(
        tmp_path / "m_2p", include_main_h5=True, include_curated_csv=True
    )
    img_layout = ZebrafishSessionSource().scan(img_dir, registry)

    window = MainWindow()
    qtbot.addWidget(window)
    window.resize(1100, 720)
    window.show()

    apply_session_layout(window, img_layout)
    for item in img_layout.items:
        if "_exclusive_group" in item.config:
            continue
        window._route_import_candidate(item.path, item.loader, dict(item.config))

    qtbot.waitUntil(
        lambda: (
            len(window.imaging_pane.source_paths()) == 2
            and window.import_state.active_thread is None
            and not window.import_state.pending
        ),
        timeout=8000,
    )
    qtbot.waitUntil(lambda: not window.plot_pane._pending_rows, timeout=4000)

    # First chronological plane (z001) stays selected automatically at launch
    qtbot.waitUntil(lambda: window.imaging_pane._image is not None, timeout=4000)
    assert "z001" in str(window.imaging_pane.current_source_path())

    z1_roi_path = str(
        next(
            it.path
            for it in img_layout.items
            if it.loader is ZebrafishROISource and it.config.get("z_tag") == "z001"
        )
    )
    assert window.plot_pane.is_channel_visible(ChannelKey(z1_roi_path, "z1_roi10002"))
    assert not window.plot_pane.is_channel_visible(ChannelKey(z1_roi_path, "z1_roi10000"))

    # Clicking hidden unit 10000 at (3, 5) in ImagingPane reveals its trace and highlights polygon
    window.imaging_pane._on_pixel_clicked(3, 5)
    assert window.plot_pane.is_channel_visible(ChannelKey(z1_roi_path, "z1_roi10000"))
    assert window.imaging_pane.frame_label._roi_highlight_contour is not None
    assert len(window.message_store.messages()) >= 2

    window.imaging_pane.shutdown()
    window.plot_pane.clear_sources()


def test_mainwindow_end_to_end_joined_multi_trial_video(qtbot, tmp_path: Path) -> None:
    from avialsync.ui.controllers.drop_controller import apply_session_layout
    from avialsync.ui.main_window import MainWindow
    from tests.test_zebrafish_session import build_2025_freely_swimming_dir

    registry = LoaderRegistry(plugin_dirs=[])
    coll = tmp_path / "m_beh"
    build_2025_freely_swimming_dir(coll)
    build_2026_freely_swimming_dir(coll)
    beh_layout = ZebrafishSessionSource().scan(coll, registry)

    window = MainWindow()
    qtbot.addWidget(window)
    window.resize(1100, 720)
    window.show()

    apply_session_layout(window, beh_layout)
    for item in beh_layout.items:
        if "_exclusive_group" in item.config:
            continue
        window._route_import_candidate(item.path, item.loader, dict(item.config))

    qtbot.waitUntil(
        lambda: (
            len(window.video_grid.panes) == 1
            and window.video_load_state.pane_initializing is None
            and window.import_state.active_thread is None
            and not window.import_state.pending
        ),
        timeout=10000,
    )
    qtbot.waitUntil(lambda: not window.plot_pane._pending_rows, timeout=4000)

    pane = window.video_grid.panes[0]
    assert len(pane.paint_canvas.tracks) == 1
    assert "fish00_pt00" in pane.paint_canvas.tracks[0].points

    # Seek into Trial 1 (128x128) then Trial 2 (192x192, after ~0.383 s + 1.0 s gap)
    window.player.seek(0.1, exact=True)
    qtbot.waitUntil(lambda: pane.surface.video_size == (128, 128), timeout=4000)
    window.player.seek(1.5, exact=True)
    qtbot.waitUntil(lambda: pane.surface.video_size == (192, 192), timeout=4000)

    window.plot_pane.clear_sources()
    window.close()


def test_multiplane_keyboard_stepping_and_focus_release(qtbot, tmp_path: Path) -> None:
    import pytest
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication

    from avialsync.ui.controllers.drop_controller import apply_session_layout
    from avialsync.ui.main_window import MainWindow
    from avialsync.ui.sidebar import SensorInfoWidget

    registry = LoaderRegistry(plugin_dirs=[])
    img_dir = build_2p_imaging_dir(
        tmp_path / "m_keys", include_main_h5=True, include_curated_csv=True
    )
    img_layout = ZebrafishSessionSource().scan(img_dir, registry)

    window = MainWindow()
    qtbot.addWidget(window)
    window.resize(1100, 720)
    window.show()
    qtbot.waitExposed(window)

    apply_session_layout(window, img_layout)
    for item in img_layout.items:
        if "_exclusive_group" in item.config:
            continue
        window._route_import_candidate(item.path, item.loader, dict(item.config))

    qtbot.waitUntil(
        lambda: (
            len(window.imaging_pane.source_paths()) == 2
            and window.import_state.active_thread is None
            and not window.import_state.pending
            and not window.plot_pane._pending_rows
            and window.imaging_pane._image is not None
        ),
        timeout=8000,
    )
    app = QApplication.instance()
    assert isinstance(app, QApplication)

    # 1. Multi-plane Left/Right stepping bridges z001 -> z000 -> z001 and switches active stack
    assert "z001" in str(window.imaging_pane.current_source_path())
    window.player.seek(7.5 + 1e-7, exact=True)  # last frame of z001 (16 frames * 0.5 s)
    assert "z001" in str(window.imaging_pane.current_source_path())

    QTest.keyClick(app.focusWidget() or window, Qt.Key.Key_Right)
    app.processEvents()
    assert window.clock.state.t == pytest.approx(55.0, abs=1e-3)
    assert "z000" in str(window.imaging_pane.current_source_path())

    QTest.keyClick(app.focusWidget() or window, Qt.Key.Key_Left)
    app.processEvents()
    assert window.clock.state.t == pytest.approx(7.5, abs=1e-3)
    assert "z001" in str(window.imaging_pane.current_source_path())

    # 2. Typing in sidebar filter and clicking 2P image releases editor focus for arrow stepping
    filt = window.sidebar._source_filter
    filt.setFocus(Qt.FocusReason.MouseFocusReason)
    QTest.keyClicks(filt, "roi")
    app.processEvents()
    assert filt.hasFocus() and filt.isModified()

    qtbot.mouseClick(window.imaging_pane.frame_label, Qt.MouseButton.LeftButton)
    app.processEvents()
    assert not filt.hasFocus()
    t_before = window.clock.state.t
    QTest.keyClick(app.focusWidget() or window, Qt.Key.Key_Left)
    app.processEvents()
    assert window.clock.state.t == pytest.approx(t_before - 0.5, abs=1e-3)

    # 3. Escape exits sidebar filter and clears modified state so playhead & letter keys work
    filt.setFocus(Qt.FocusReason.MouseFocusReason)
    QTest.keyClicks(filt, "z1")
    app.processEvents()
    assert filt.hasFocus() and filt.isModified()
    QTest.keyClick(filt, Qt.Key.Key_Escape)
    app.processEvents()
    assert not filt.hasFocus() and not filt.isModified()
    filt.clear()

    # 4. Channel tree and non-editable QComboBox yield single-key shortcuts ([ / L / K)
    sensor_cards = window.sidebar.findChildren(SensorInfoWidget)
    assert sensor_cards
    tree = sensor_cards[0].tree
    tree.setFocus(Qt.FocusReason.MouseFocusReason)
    app.processEvents()
    QTest.keyClick(tree, Qt.Key.Key_BracketLeft)
    app.processEvents()
    assert window.transport._ab_in_t is not None

    window.imaging_pane.source_choice.setFocus(Qt.FocusReason.MouseFocusReason)
    app.processEvents()
    QTest.keyClick(window.imaging_pane.source_choice, Qt.Key.Key_L)
    app.processEvents()
    assert window.clock.state.playing
    QTest.keyClick(window.imaging_pane.source_choice, Qt.Key.Key_K)
    app.processEvents()
    assert not window.clock.state.playing

    window.imaging_pane.shutdown()
    window.plot_pane.clear_sources()
    window.close()


def test_fast_playback_jump_scaling_and_inflight_imaging_delivery(qtbot, tmp_path: Path) -> None:
    import numpy as np
    import pytest

    from avialsync.ui.controllers.drop_controller import apply_session_layout
    from avialsync.ui.main_window import MainWindow

    registry = LoaderRegistry(plugin_dirs=[])
    img_dir = build_2p_imaging_dir(
        tmp_path / "m_fast", include_main_h5=True, include_curated_csv=True
    )
    img_layout = ZebrafishSessionSource().scan(img_dir, registry)

    window = MainWindow()
    qtbot.addWidget(window)
    window.resize(1100, 720)
    window.show()
    qtbot.waitExposed(window)

    apply_session_layout(window, img_layout)
    for item in img_layout.items:
        if "_exclusive_group" in item.config:
            continue
        window._route_import_candidate(item.path, item.loader, dict(item.config))

    qtbot.waitUntil(
        lambda: (
            len(window.imaging_pane.source_paths()) == 2 and window.imaging_pane._image is not None
        ),
        timeout=8000,
    )
    for btn in (
        window.transport._jump_back_btn,
        window.transport._step_back_btn,
        window.transport._step_fwd_btn,
        window.transport._jump_fwd_btn,
    ):
        assert btn.autoRepeat()

    window.player.seek(0.0, exact=True)
    qtbot.waitUntil(lambda: "f 0 /" in window.imaging_pane.status_label.text(), timeout=4000)
    _ = window.imaging_pane.frame_label.grab()
    cached_overlay = window.imaging_pane.frame_label._rois_pixmap_cache
    assert cached_overlay is not None

    img_h = window.imaging_pane._image.height()
    img_w = window.imaging_pane._image.width()
    window.imaging_pane._last_index = 5
    synth = np.full((img_h, img_w, 3), 180, dtype=np.uint8)
    window.imaging_pane._on_frame(str(window.imaging_pane.current_source_path()), 2, synth)
    assert "f 2 /" in window.imaging_pane.status_label.text()
    _ = window.imaging_pane.frame_label.grab()
    assert window.imaging_pane.frame_label._rois_pixmap_cache is not None
    assert (
        window.imaging_pane.frame_label._rois_pixmap_cache[1].cacheKey()
        == cached_overlay[1].cacheKey()
    )

    window.player.seek(0.5, exact=True)
    window.player.set_rate(4.0)
    window.player.set_playing(True)
    window.transport.jump_requested.emit(1.0)
    assert window.clock.state.playing
    assert window.clock.state.t == pytest.approx(4.5, abs=0.2)
    window.player.set_playing(False)

    window.imaging_pane.shutdown()
    window.plot_pane.clear_sources()
    window.close()


def test_video_tracking_checkboxes_preserve_and_restore_fish_pose_overlays(
    qtbot, tmp_path: Path
) -> None:
    from avialsync.ui.controllers.drop_controller import apply_session_layout
    from avialsync.ui.main_window import MainWindow

    registry = LoaderRegistry(plugin_dirs=[])
    beh_dir = build_2026_freely_swimming_dir(tmp_path / "m_track_chk")
    beh_layout = ZebrafishSessionSource().scan(beh_dir, registry)

    window = MainWindow()
    qtbot.addWidget(window)
    window.resize(1100, 720)
    window.show()
    qtbot.waitExposed(window)

    apply_session_layout(window, beh_layout)
    pose_item = None
    for item in beh_layout.items:
        if "_exclusive_group" in item.config:
            continue
        if item.loader is ZebrafishPoseSource:
            pose_item = item
        window._route_import_candidate(item.path, item.loader, dict(item.config))

    assert pose_item is not None
    pose_path = str(pose_item.path)
    qtbot.waitUntil(
        lambda: (
            len(window.video_grid.panes) == 1
            and pose_path in window._tracking_visibility
            and window.sidebar.sensor_widget(pose_path) is not None
            and bool(window.video_grid.panes[0].paint_canvas.tracks)
        ),
        timeout=8000,
    )

    pane = window.video_grid.panes[0]
    canvas = pane.paint_canvas
    initial_point_count = len(canvas.tracks[0].points)
    assert initial_point_count > 0

    # 1. Video toolbar Tracking points checkbox mirrors View -> Overlays -> Tracking points
    tp_box = window.view_toolbar.tracking_points_box
    assert tp_box.action is window._overlay_actions["tracking.points"]
    assert tp_box.isChecked() and canvas._points_visible
    tp_box.click()
    assert not tp_box.isChecked() and not canvas._points_visible
    tp_box.click()
    assert tp_box.isChecked() and canvas._points_visible

    # 2. Sidebar pose card Show overlay checkbox hides and restores all fish points
    pose_card = window.sidebar.sensor_widget(pose_path)
    assert pose_card is not None
    assert len(pose_card.checked_channels()) > 0
    assert pose_card.show_overlay.isChecked()
    pose_card.show_overlay.click()
    assert not pose_card.show_overlay.isChecked()
    assert canvas.tracks == []
    pose_card.show_overlay.click()
    assert pose_card.show_overlay.isChecked()
    assert len(canvas.tracks) == 1
    assert len(canvas.tracks[0].points) == initial_point_count

    # 3. Video toolbar Show Original Tracking toggle never wipes overlaid points
    orig_box = window.view_toolbar.original_tracker_box
    orig_box.click()
    assert orig_box.isChecked()
    assert len(canvas.tracks) == 1 and len(canvas.tracks[0].points) == initial_point_count
    orig_box.click()
    assert not orig_box.isChecked()
    assert len(canvas.tracks) == 1 and len(canvas.tracks[0].points) == initial_point_count

    # 4. Sidebar pose card Show plot checkbox plots the checked coordinate channels on demand
    assert not pose_card.show_plot.isChecked()
    pose_card.show_plot.click()
    window.plot_pane.wait_for_pending_rows()
    plotted_pose = [
        ch for ch in window.plot_pane.channels if ch.reader.source_id == pose_path and ch.visible
    ]
    assert len(plotted_pose) > 0

    window.plot_pane.clear_sources()
    window.close()


def test_cache_deletion_restores_zebrafish_virtual_sources_and_cross_day_drops_stay_compact(
    qtbot, tmp_path: Path, monkeypatch
) -> None:
    from avialsync.ui.controllers import cache_controller
    from avialsync.ui.controllers.drop_controller import apply_session_layout
    from avialsync.ui.main_window import MainWindow
    from tests.test_zebrafish_session import build_2025_freely_swimming_dir

    monkeypatch.setenv("AVIALSYNC_CACHE_DIR", str(tmp_path / "isolated_cache"))
    registry = LoaderRegistry(plugin_dirs=[])
    img_dir = build_2p_imaging_dir(
        tmp_path / "m_cache_2p", include_main_h5=True, include_curated_csv=True
    )
    img_layout = ZebrafishSessionSource().scan(img_dir, registry)

    # Cross-day drop (>24 h apart) onto an already-loaded session shifts onto session start
    beh_2025 = build_2025_freely_swimming_dir(tmp_path / "m_cache_2025")
    cross = ZebrafishSessionSource().scan_together([beh_2025], img_layout.items, registry)
    assert cross is not None
    cross_layout, claimed = cross
    assert claimed == [beh_2025]
    assert cross_layout.session_epoch == img_layout.session_epoch
    assert any("24 h" in w for w in cross_layout.warnings)

    window = MainWindow()
    qtbot.addWidget(window)
    window.resize(1100, 720)
    window.show()
    qtbot.waitExposed(window)

    apply_session_layout(window, img_layout)
    expected_sensor_paths: set[str] = set()
    for item in img_layout.items:
        if "_exclusive_group" in item.config:
            continue
        if item.loader in (ZebrafishBehaviorSource, ZebrafishROISource):
            expected_sensor_paths.add(str(item.path))
        window._route_import_candidate(item.path, item.loader, dict(item.config))

    qtbot.waitUntil(
        lambda: (
            expected_sensor_paths <= set(window._sensor_cache_dirs)
            and len(window.imaging_pane.source_paths()) == 2
        ),
        timeout=8000,
    )
    beh_path = next(p for p in expected_sensor_paths if p.endswith("zebrafish_behavior_traces"))
    beh_card = window.sidebar.sensor_widget(beh_path)
    assert beh_card is not None
    expected_label = beh_card._display_name

    # Delete all cache while session is loaded -> workspace resets, deletes cache, and re-imports
    cache_controller.delete_all_cache(window)
    qtbot.waitUntil(
        lambda: (
            not window.import_state.pending
            and window.import_state.active_thread is None
            and expected_sensor_paths <= set(window._sensor_cache_dirs)
            and len(window.imaging_pane.source_paths()) == 2
        ),
        timeout=10000,
    )
    restored_card = window.sidebar.sensor_widget(beh_path)
    assert restored_card is not None
    assert restored_card._display_name == expected_label

    window.imaging_pane.shutdown()
    window.plot_pane.clear_sources()
    window.close()
