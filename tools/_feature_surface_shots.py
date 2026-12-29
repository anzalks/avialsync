"""Extended 0.1.14–0.1.16 UI surface captures for ``generate_feature_screenshots.py``.

Captures Grouped plot mode with sticky pinned rows and A–B measure callouts,
collapsible Values group summaries, live Stimulus blinker circles on video,
Export Annotation Grid, calibrated Fix Tracker 3× loupe and epipolar guides,
dual-mode 3D reprojection skeleton comparison, Pick Reprojection Markers,
Pick Prop Tracking Features, Export Changes (all 5 artifact kinds), and the
non-modal Demo Mode workspace guide popup.
"""

from __future__ import annotations

import math
import tempfile
from pathlib import Path

import numpy as np
from _feature_tracking_shots import capture_0118_tracking_surfaces
from PySide6.QtCore import QEvent, QPointF, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import QApplication
from screenshot_kit import capture, pin_layout, settle, wait_until

from avialsync import demo
from avialsync.core.calibration import CameraModel
from avialsync.core.channel_reader import ChannelKey
from avialsync.engine.importer import ImportWorker
from avialsync.loaders.csv_loader import CSVLoader
from avialsync.loaders.tracking_loader import TrackingLoader
from avialsync.ui import stimulus_grid_sources
from avialsync.ui.controllers import changes_export_controller
from avialsync.ui.demo_splash import show_demo_splash
from avialsync.ui.demo_splash_layout import demo_workspace_ready
from avialsync.ui.export_dialog import ExportChangesDialog
from avialsync.ui.main_window import MainWindow
from avialsync.ui.prop_tracking_dialog import PropTrackingDialog, _build_dialog_entries
from avialsync.ui.reprojected_pose_export import (
    available_3d_markers,
    calibrated_camera_paths,
    camera_2d_points,
)
from avialsync.ui.reprojection_markers_dialog import CameraViewSpec, ReprojectionMarkersDialog

_POSE_PARTS = ("snout", "left_paw", "right_paw", "tailbase")
_POSE_SKELETON = [("snout", "left_paw"), ("snout", "right_paw"), ("snout", "tailbase")]


def _show_tab(window: MainWindow, app: QApplication, label: str) -> None:
    tabs = window._left_tabs
    for index in range(tabs.count()):
        if tabs.tabText(index) == label:
            tabs.setCurrentIndex(index)
            settle(app)
            return
    raise RuntimeError(f"No inspector page called {label!r}.")


def _import_roi_traces(window: MainWindow, app: QApplication, session: Path) -> Path:
    """Import an 8-ROI synthetic ΔF/F CSV so Grouped mode and Values bank summaries engage."""
    roi_csv = session / "synthetic_roi_traces.csv"
    times = np.linspace(0.0, 4.0, 800)
    cols = [times]
    for idx in range(1, 9):
        phase = idx * 0.45
        trace = 0.25 + 0.65 * np.exp(-((times - (0.7 + 0.35 * (idx % 5))) ** 2) / 0.04)
        trace = trace + 0.08 * np.sin(2.0 * math.pi * (1.2 + 0.15 * idx) * times + phase)
        cols.append(trace)
    header = ",".join(["time", *(f"roi{i}" for i in range(1, 9)), "laser_ttl"])
    laser = ((times >= 0.65) & (times <= 0.95)).astype(np.float64)
    cols.append(laser)
    np.savetxt(roi_csv, np.column_stack(cols), delimiter=",", header=header, comments="")
    worker = ImportWorker(roi_csv, {"time_col": "time", "time_unit": "s"}, CSVLoader)
    errors: list[str] = []
    worker.error.connect(errors.append)
    worker.finished.connect(
        lambda p, c, ch, b, ins: window._on_import_finished(p, c, ch, b, ins)  # noqa: PLW0108
    )
    worker.run()
    if errors:
        raise RuntimeError(f"ROI CSV import failed: {errors[0]}")
    wait_until(
        app,
        lambda: (
            not window.plot_pane._pending_rows
            and any(ch.name == "roi8" for ch in window.plot_pane.channels)
        ),
        "8-ROI trace rows",
        timeout_ms=20_000,
    )
    settle(app, 60)
    return roi_csv


def _import_calibrated_pose(
    window: MainWindow,
    app: QApplication,
    session: Path,
    models: dict[str, CameraModel],
    paths: dict[str, str],
) -> tuple[Path, Path]:
    """Write and route synthetic 3D and 2D pose tracks matching ``models``."""
    pose3d = session / "synthetic_pose_3d.csv"
    pose2d = session / "camera_1_pose_2d.csv"
    h3 = [
        "scorer," + ",".join(["DLC3D"] * (3 * len(_POSE_PARTS))),
        "bodyparts," + ",".join(p for p in _POSE_PARTS for _ in range(3)),
        "coords," + ",".join(["x", "y", "z"] * len(_POSE_PARTS)),
    ]
    h2 = [
        "scorer," + ",".join(["DLC2D"] * (3 * len(_POSE_PARTS))),
        "bodyparts," + ",".join(p for p in _POSE_PARTS for _ in range(3)),
        "coords," + ",".join(["x", "y", "likelihood"] * len(_POSE_PARTS)),
    ]
    cam1 = models["camera_1"]
    offsets = {
        "snout": (0.0, 26.0, 14.0),
        "left_paw": (-22.0, 8.0, -10.0),
        "right_paw": (22.0, 8.0, -10.0),
        "tailbase": (0.0, -30.0, 6.0),
    }
    for frame in range(120):
        ang = 2.0 * math.pi * (frame / 60.0)
        cx = 28.0 * math.cos(ang)
        cy = 20.0 * math.sin(ang)
        cz = 72.0 + 8.0 * math.sin(2.0 * ang)
        row3 = [str(frame)]
        row2 = [str(frame)]
        for part in _POSE_PARTS:
            dx, dy, dz = offsets[part]
            pt3 = np.asarray((cx + dx, cy + dy, cz + dz), dtype=np.float64)
            px, py = cam1.project(pt3)[0]
            row3 += [f"{pt3[0]:.3f}", f"{pt3[1]:.3f}", f"{pt3[2]:.3f}"]
            # Slightly offset left_paw with low confidence so dual-skeleton & hollow ring show.
            err_x = 11.0 if part == "left_paw" else 1.5
            err_y = -9.0 if part == "left_paw" else -1.0
            conf = 0.22 if part == "left_paw" else 0.98
            row2 += [f"{float(px) + err_x:.2f}", f"{float(py) + err_y:.2f}", f"{conf:.2f}"]
        h3.append(",".join(row3))
        h2.append(",".join(row2))
    pose3d.write_text("\n".join(h3) + "\n", encoding="utf-8")
    pose2d.write_text("\n".join(h2) + "\n", encoding="utf-8")

    window.tracking_3d_pane.set_skeleton(list(_POSE_SKELETON))
    window.video_grid.set_skeleton_2d(list(_POSE_SKELETON))
    window._route_import_candidate(
        pose2d,
        TrackingLoader,
        {
            "fps": 30.0,
            "coords": ["x", "y"],
            "role": "overlay2d",
            "overlay_video": paths["camera_1"],
            "overlay_label": "camera_1_pose_2d",
        },
    )
    window._route_import_candidate(
        pose3d,
        TrackingLoader,
        {"fps": 30.0, "coords": ["x", "y", "z"], "role": "pose3d"},
    )
    wait_until(
        app,
        lambda: (
            bool(window.video_grid.panes[0].paint_canvas.tracks)
            and bool(available_3d_markers(window))
        ),
        "calibrated 2D and 3D pose tracks",
        timeout_ms=25_000,
    )
    settle(app, 60)
    return pose2d, pose3d


def _capture_grouped_plots_and_values(
    window: MainWindow, app: QApplication, out_dir: Path, session: Path
) -> None:
    """Capture Grouped plot mode (with pinned TTL & Δt callout) and Values bank summaries."""
    ttl_key = ChannelKey(str(session / "signal_base.csv"), "TTL")
    window.plot_pane.set_channel_pinned(ttl_key, True)
    window.plot_pane.set_measure_a(0.50)
    window.plot_pane.set_measure_b(2.00)
    window.plot_pane.set_view_mode("grouped")
    settle(app, 80)
    wait_until(
        app,
        lambda: not window._job_manager.is_busy(),
        "grouped plot page",
        timeout_ms=15_000,
    )
    settle(app, 60)
    capture(
        window,
        out_dir / "feature_plot_grouped_measure.png",
        (window.plot_pane.view_mode_combo,),
        crop=window.plot_pane,
    )
    window.plot_pane.set_view_mode("stacked")
    window.plot_pane.set_channel_pinned(ttl_key, False)
    window.plot_pane.clear_measure()
    settle(app)

    _show_tab(window, app, "Values")
    window.resizeDocks([window.inspector_dock], [440], Qt.Orientation.Horizontal)
    window.player.seek(0.75, exact=True)
    window.readout_panel.set_cursor(0.75)
    settle(app, 60)
    capture(window, out_dir / "feature_values_grouped.png", crop=window._left_tabs)
    _show_tab(window, app, "Sources")
    settle(app)


def _capture_blinker_and_annotation_grid(
    window: MainWindow, app: QApplication, out_dir: Path, session: Path
) -> None:
    """Capture live Stimulus blinker on video and the Export Annotation Grid dialog."""
    window._on_overlay_toggled("wheel.model", False)
    window._on_overlay_toggled("tracking.points", False)
    window._on_overlay_toggled("tracking.skeleton_2d", False)
    window._on_overlay_toggled("camera.stimulus_blinker", True)
    ttl_ref = (str(session / "signal_base.csv"), "TTL")
    window.stimulus_blinkers.set_selected(ttl_ref, True)
    window.player.seek(0.251, exact=True)
    settle(app)
    capture(window, out_dir / "feature_stimulus_blinker.png", crop=window.video_grid)
    window.stimulus_blinkers.clear()
    window._on_overlay_toggled("tracking.points", True)
    window._on_overlay_toggled("tracking.skeleton_2d", True)
    settle(app)

    window.annotation_store.add_range(0.45, 1.30, "Grooming")
    window.annotation_store.add_point(1.85, "Stimulus")
    dialog, _rows = stimulus_grid_sources.build_stimulus_dialog(window)
    try:
        dialog.setWindowTitle("Export Annotation Grid")
        dialog.select_annotation_source()
        frames_idx = dialog.export_mode_combo.findData("frames")
        if frames_idx >= 0:
            dialog.export_mode_combo.setCurrentIndex(frames_idx)
        dialog.resize(1120, 720)
        dialog.show()
        settle(app)
        capture(
            dialog,
            out_dir / "feature_annotation_grid_dialog.png",
            [dialog.channel_combo, dialog.export_mode_combo],
            numbered=True,
        )
    finally:
        dialog.close()
        settle(app)


def _capture_loupe_epipolar_and_reprojection(
    window: MainWindow, app: QApplication, out_dir: Path
) -> None:
    """Capture Fix Tracker 3× loupe + epipolar guides, and dual-mode 3D reprojection skeleton."""
    # At t = 1.80 s (frame 54), left_paw sits right on the corner of the synthetic video's
    # bright two-tone target square, giving crisp 3× pixel detail inside the corner loupe.
    window.player.seek(1.80, exact=True)
    for layer_id in (
        "tracking.skeleton_2d",
        "tracking.trails",
        "tracking.confidence",
        "tracking.epipolar",
        "camera.loupe",
    ):
        window._on_overlay_toggled(layer_id, True)
    window._act_fix_tracker.setChecked(True)
    settle(app)

    pane1 = window.video_grid.panes[0]
    canvas = pane1.paint_canvas
    scale_info = canvas._video_scale()
    assert scale_info is not None
    scale, ox, oy = scale_info
    resolved = canvas._resolve(canvas.tracks[0])
    target_pt = next((pt for pt in resolved if pt.name == "left_paw"), resolved[0])
    wx = ox + target_pt.x * scale
    wy = oy + target_pt.y * scale
    press = QMouseEvent(
        QEvent.Type.MouseButtonPress,
        QPointF(wx, wy),
        canvas.mapToGlobal(QPointF(wx, wy).toPoint()),
        Qt.MouseButton.LeftButton,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
    )
    QApplication.sendEvent(canvas, press)
    move = QMouseEvent(
        QEvent.Type.MouseMove,
        QPointF(wx - 7.0, wy - 7.0),
        canvas.mapToGlobal(QPointF(wx - 7.0, wy - 7.0).toPoint()),
        Qt.MouseButton.NoButton,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
    )
    QApplication.sendEvent(canvas, move)
    settle(app)
    capture(window, out_dir / "feature_pose_loupe_epipolar.png", crop=window._media_splitter)

    release = QMouseEvent(
        QEvent.Type.MouseButtonRelease,
        QPointF(wx - 7.0, wy - 7.0),
        canvas.mapToGlobal(QPointF(wx - 7.0, wy - 7.0).toPoint()),
        Qt.MouseButton.LeftButton,
        Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier,
    )
    QApplication.sendEvent(canvas, release)
    window._act_fix_tracker.setChecked(False)
    window._on_overlay_toggled("tracking.trails", False)
    window._on_overlay_toggled("tracking.reprojection", True)
    window._on_overlay_toggled("tracking.reprojection_skeleton", True)
    settle(app)
    capture(window, out_dir / "feature_reprojection_skeleton.png", crop=window._media_splitter)


def _capture_picker_and_export_dialogs(
    window: MainWindow, app: QApplication, out_dir: Path
) -> None:
    """Capture marker/prop pickers, Export Changes, and the Demo Mode workspace guide."""
    markers = available_3d_markers(window)
    cameras = calibrated_camera_paths(window)
    views = [
        CameraViewSpec(
            video=cam,
            label=Path(cam).name,
            pose_2d_name=camera_2d_points(window, cam)[0],
            points_2d=camera_2d_points(window, cam)[1],
        )
        for cam in cameras
    ]
    initial_markers = {
        cam: window.reprojection_selection.selected_for(cam, markers) for cam in cameras
    }
    reproj_dlg = ReprojectionMarkersDialog(markers, views, initial_markers, window)
    try:
        reproj_dlg.show()
        settle(app)
        capture(reproj_dlg, out_dir / "feature_reprojection_markers_dialog.png")
    finally:
        reproj_dlg.close()
        settle(app)

    window._on_overlay_toggled("wheel.model", True)
    entries, initial_props = _build_dialog_entries(window, list(window.props_app.store))
    prop_dlg = PropTrackingDialog(
        entries,
        initial_props,
        window,
        on_plot_derived=lambda _name: None,
    )
    try:
        prop_dlg.resize(1180, 520)
        prop_dlg.show()
        settle(app)
        capture(prop_dlg, out_dir / "feature_prop_tracking_dialog.png")
    finally:
        prop_dlg.close()
        settle(app)

    items = changes_export_controller.available_exports(window)
    exp_dlg = ExportChangesDialog(
        items,
        window,
        on_pick_reprojection=lambda _d: None,
        on_pick_prop_features=lambda _d: None,
    )
    try:
        exp_dlg.resize(1040, 440)
        exp_dlg.show()
        settle(app)
        capture(exp_dlg, out_dir / "feature_export_changes_dialog.png")
    finally:
        exp_dlg.close()
        settle(app)

    capture_demo_splash_surface(app, out_dir)


def capture_demo_splash_surface(app: QApplication, out_dir: Path) -> None:
    """Capture the 11-region Welcome to Demo Mode guide over a real 4-camera demo window."""
    prev_seconds = demo.DEMO_VIDEO_SECONDS
    demo.DEMO_VIDEO_SECONDS = 3.0
    demo_win = MainWindow()
    try:
        with tempfile.TemporaryDirectory(prefix="avialsync-demo-shot-") as tmp:
            data = demo.ensure_demo_data(directory=Path(tmp))
            demo_win.resize(1360, 860)
            demo_win.show()
            settle(app, 60)
            pin_layout(demo_win)
            demo.load_demo(demo_win, data)
            wait_until(
                app,
                lambda: (
                    demo_workspace_ready(demo_win, demo.DEMO_VIDEO_COUNT, demo.DEMO_CHANNEL_COUNT)
                    and len(demo_win._pose_schemas) >= demo.DEMO_VIDEO_COUNT
                    and demo._demo_rig_settled(demo_win)
                    and not demo_win._job_manager.jobs()
                ),
                "4-camera calibrated horizontal-ladder demo workspace",
                timeout_ms=30_000,
            )
            demo_win.player.seek(0.25, exact=True)
            settle(app, 120)
            if demo_win.notifications is not None and not demo_win.notifications.is_sticky:
                demo_win.notifications.clear()
            settle(app, 60)
            splash = show_demo_splash(demo_win)
            assert splash is not None
            try:
                settle(app, 80)
                capture(splash, out_dir / "feature_demo_splash.png")
            finally:
                splash.close()
                settle(app, 40)
    finally:
        demo.DEMO_VIDEO_SECONDS = prev_seconds
        demo_win.video_grid.shutdown()
        demo_win.close()
        wait_until(
            app,
            lambda: not demo_win._job_manager.jobs(),
            "demo window job drain",
            timeout_ms=10_000,
        )
        settle(app, 40)


def capture_extended_feature_surfaces(
    window: MainWindow,
    app: QApplication,
    out_dir: Path,
    session: Path,
    models: dict[str, CameraModel],
    paths: dict[str, str],
) -> None:
    """Capture all 0.1.14–0.1.18 workflow screenshots in one reproducible pass."""
    _import_roi_traces(window, app, session)
    _import_calibrated_pose(window, app, session, models, paths)
    _capture_grouped_plots_and_values(window, app, out_dir, session)
    _capture_blinker_and_annotation_grid(window, app, out_dir, session)
    _capture_loupe_epipolar_and_reprojection(window, app, out_dir)
    _capture_picker_and_export_dialogs(window, app, out_dir)
    capture_0118_tracking_surfaces(window, app, out_dir, models, paths)
