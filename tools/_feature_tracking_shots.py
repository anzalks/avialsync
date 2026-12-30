"""Dark-theme 0.1.18 tracking, ROI, physical-calibration, and arena surface captures.

Invoked from ``tools/_feature_surface_shots.py`` during native
``generate_feature_screenshots.py`` runs (never under ``QT_QPA_PLATFORM=offscreen``).
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QComboBox
from screenshot_kit import capture, pin_layout, settle, wait_until

from avialsync.core.arena_props import ArenaProp
from avialsync.core.calibration import CameraModel
from avialsync.core.rois import CircleROI, PolygonROI, RectROI
from avialsync.ui.main_window import MainWindow


def _show_tab(window: MainWindow, app: QApplication, label: str) -> None:
    tabs = window._left_tabs
    for index in range(tabs.count()):
        if tabs.tabText(index) == label:
            tabs.setCurrentIndex(index)
            settle(app)
            return
    raise RuntimeError(f"No inspector page called {label!r}.")


def _capture_arena_prop(
    window: MainWindow,
    app: QApplication,
    out_dir: Path,
    models: dict[str, CameraModel],
    paths: dict[str, str],
) -> None:
    """Capture Props tab + calibrated 2D/3D Arena / Apparatus wireframe."""
    window.resize(1680, 920)
    settle(app)
    window.resizeDocks([window.inspector_dock], [450], Qt.Orientation.Horizontal)
    window._media_splitter.setSizes((860, 360))
    _show_tab(window, app, "Props")
    window._on_overlay_toggled("wheel.model", False)
    window._on_overlay_toggled("tracking.props", True)
    panel = window.props_app.panel
    assert panel is not None
    panel.kind.setCurrentIndex(panel.kind.findData("arena"))
    panel.name.setText("Open Field")
    ed = panel.arena_editor
    ed.shape.setCurrentIndex(ed.shape.findData("open_field_box"))
    ed.placement_mode.setCurrentIndex(ed.placement_mode.findData("calibrated_3d"))
    ed.units.setCurrentIndex(ed.units.findData("mm"))
    ed.width_spin.setValue(110.0)
    ed.length_spin.setValue(110.0)
    ed.wall_spin.setValue(28.0)
    ed.start_clicks.click()
    corners = (
        (-55.0, -55.0, 62.0),
        (55.0, -55.0, 62.0),
        (55.0, 55.0, 62.0),
        (-55.0, 55.0, 62.0),
    )
    for idx, pt in enumerate(corners):
        if idx:
            ed.next_point.click()
        for cam in ("camera_1", "camera_2"):
            px, py = models[cam].project(np.asarray(pt, dtype=np.float64))[0]
            assert window.props_app.on_clicked(paths[cam], float(px), float(py))
    ed.place_button.click()
    arena = window.props_app.store.get("Open Field")
    assert isinstance(arena, ArenaProp)
    window.tracking_3d_pane.canvas.fit_current_pose()
    if window.props_app.tab is not None:
        window.props_app.tab.verticalScrollBar().setValue(0)
    settle(app, 60)
    capture(window, out_dir / "feature_props_arena.png")


def _capture_roi_and_calibration_dialogs(
    window: MainWindow,
    app: QApplication,
    out_dir: Path,
    paths: dict[str, str],
) -> None:
    """Capture Edit -> Arena ROIs & Masks... and Calibrate Physical Space from ROI..."""
    cam1 = paths["camera_1"]
    window._on_overlay_toggled("tracking.rois", True)
    rois = (
        RectROI("r_arena", "Open Field Floor", 130.0, 58.0, 380.0, 240.0, role="arena"),
        PolygonROI(
            "p_zone",
            "Reward Zone",
            ((235.0, 105.0), (405.0, 105.0), (425.0, 235.0), (215.0, 235.0)),
            role="zone",
        ),
        CircleROI("c_led", "Cue LED", 545.0, 74.0, 20.0, role="operant"),
        RectROI("r_mask", "Tether Clamp", 24.0, 22.0, 74.0, 56.0, role="exclusion"),
    )
    window.roi_tool.apply_camera_rois(cam1, rois, persist=False)
    roi_dlg = window.roi_tool.open_dialog()
    try:
        roi_dlg.roi_list.setCurrentRow(1)
        roi_dlg.resize(840, 520)
        settle(app, 60)
        capture(roi_dlg, out_dir / "feature_roi_dialog.png")
    finally:
        roi_dlg.close()
        settle(app)

    cal_dlg = window.roi_tool.open_calibration_dialog()
    try:
        cal_dlg.mode_combo.setCurrentIndex(cal_dlg.mode_combo.findData("homography_planar"))
        cal_dlg.units_combo.setCurrentIndex(cal_dlg.units_combo.findData("mm"))
        cal_dlg.refresh()
        cal_dlg.seed_combo.setCurrentIndex(0)
        assert cal_dlg.seed_from_selected() >= 4
        cal_dlg.anchor_table.item(1, 3).setText("400")
        cal_dlg.anchor_table.item(2, 3).setText("400")
        cal_dlg.anchor_table.item(2, 4).setText("400")
        cal_dlg.anchor_table.item(3, 4).setText("400")
        cal_dlg.part_heights_edit.setText("snout=12, tailbase=8")
        assert cal_dlg.fit_proposal() is not None
        assert cal_dlg.apply_proposal() is True
        wait_until(
            app,
            lambda: not window._job_manager.is_busy(),
            "ROI physical calibration sidecar write",
            timeout_ms=10_000,
        )
        cal_dlg.resize(820, 560)
        settle(app, 60)
        capture(cal_dlg, out_dir / "feature_roi_calibration_dialog.png")
    finally:
        cal_dlg.close()
        settle(app)


def _capture_analyzer_and_physical_pose_dialogs(
    window: MainWindow,
    app: QApplication,
    out_dir: Path,
    paths: dict[str, str],
) -> None:
    """Capture Run Video Tracker / Analyzer... and Map Tracking to Physical Space..."""
    ana_dlg = window.analyzer_host.open_dialog()
    try:
        ana_dlg.refresh()
        preset_editor = ana_dlg._setting_editors.get("preset")
        if isinstance(preset_editor, QComboBox):
            idx = preset_editor.findData("rodent_tethered_ephys")
            if idx >= 0:
                preset_editor.setCurrentIndex(idx)
        ana_dlg.resize(680, 670)
        settle(app, 60)
        capture(ana_dlg, out_dir / "feature_video_analyzer_dialog.png")
    finally:
        ana_dlg.close()
        settle(app)

    window._refresh_action_availability()
    phys_dlg = window.roi_tool.open_physical_pose_dialog()
    try:
        phys_dlg.refresh()
        phys_dlg.head_pair_edit.setText("left_paw, right_paw")
        phys_dlg.limbs_edit.setText("left_paw, right_paw")
        phys_dlg.resize(860, 620)
        settle(app, 60)
        capture(phys_dlg, out_dir / "feature_physical_pose_dialog.png")
    finally:
        phys_dlg.close()
        settle(app)

    window.props_app.remove_prop("arena", "Open Field")
    window.roi_tool.clear_camera(paths["camera_1"])
    window._on_overlay_toggled("wheel.model", True)
    pin_layout(window)
    settle(app)


def capture_0118_tracking_surfaces(
    window: MainWindow,
    app: QApplication,
    out_dir: Path,
    models: dict[str, CameraModel],
    paths: dict[str, str],
) -> None:
    """Capture the five 0.1.18 tracking, ROI, calibration, and arena screenshots."""
    _capture_arena_prop(window, app, out_dir, models, paths)
    _capture_roi_and_calibration_dialogs(window, app, out_dir, paths)
    _capture_analyzer_and_physical_pose_dialogs(window, app, out_dir, paths)
