"""End-to-end pytest-qt tests for Phase 4 ROI physical calibration & mapped pose UI (D-266)."""

from __future__ import annotations

import csv
from fractions import Fraction
from pathlib import Path

import av
import numpy as np
import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QImage, QKeyEvent, QPainter
from PySide6.QtWidgets import QApplication

from avialsync.core.classical_csv_writer import write_dlc_2d_csv
from avialsync.core.rois import RectROI, read_roi_calibration, roi_sidecar_path
from avialsync.core.timeline import TimeMap
from avialsync.engine.changes_export_worker import ChangesExportWorker
from avialsync.loaders.aol_eks_loader import AOLEksLoader
from avialsync.ui import recovery
from avialsync.ui.controllers import changes_export_controller, session_controller
from avialsync.ui.export_dialog import PHYSICAL_MAPPED_POSE
from avialsync.ui.job_manager import on_ui_thread
from avialsync.ui.main_window import MainWindow
from avialsync.ui.overlay_registry import clear_plugin_layers
from avialsync.ui.physical_pose_export_ui import (
    physical_form_2d_overlays,
    physical_pose_job_for,
    physical_pose_state,
)


@pytest.fixture(autouse=True)
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    clear_plugin_layers()
    rec = tmp_path / "recovery"
    rec.mkdir()
    monkeypatch.setattr(recovery, "recovery_dir", lambda: rec)
    yield
    clear_plugin_layers()


def _write_test_video(path: Path, frames: int, width: int, height: int) -> None:
    container = av.open(str(path), mode="w")
    try:
        stream = container.add_stream("mpeg4", rate=20)
        stream.width = width
        stream.height = height
        stream.pix_fmt = "yuv420p"
        tb = Fraction(1, 20)
        stream.time_base = tb
        stream.codec_context.time_base = tb
        img = np.full((height, width, 3), 40, dtype=np.uint8)
        for idx in range(frames):
            vf = av.VideoFrame.from_ndarray(img, format="rgb24")
            vf.pts = idx
            vf.time_base = tb
            for packet in stream.encode(vf):
                container.mux(packet)
        for packet in stream.encode():
            container.mux(packet)
    finally:
        container.close()


def _attach_video(
    win: MainWindow,
    video_path: Path,
    *,
    frames: int = 12,
    fps: float = 20.0,
    width: int = 320,
    height: int = 240,
) -> str:
    _write_test_video(video_path, frames, width, height)
    path_str = str(video_path)
    times = np.arange(frames, dtype=np.float64) / fps
    win._video_fps[path_str] = fps
    win._video_frame_times[path_str] = times
    win._video_source_bounds[path_str] = (0.0, float(times[-1]))
    win._video_time_mappings[path_str] = (0.0, 0.0)
    pane = win.video_grid.add_pane(path_str, media_path=path_str)
    pane.set_frame_times(times)
    pane.time_map = TimeMap(0.0, 0.0)
    pane.surface.set_video_size(width, height)
    win.clock.set_bounds(0.0, float(times[-1]))
    win._refresh_empty_state()
    return path_str


def test_roi_physical_calibration_click_seed_rule8_undo_and_sidecar(
    qapp: QApplication, qtbot, tmp_path: Path
) -> None:
    """Verify preconditions, ROI seeding, click calibration, Rule 8 apply, undo/redo, and TOML."""
    win = MainWindow()
    qtbot.addWidget(win)
    win.show()

    assert not win._act_calibrate_roi.isEnabled()
    assert not win._act_map_physical_pose.isEnabled()
    assert win._act_calibrate_roi.toolTip()

    video_path = tmp_path / "cam_top.mp4"
    video_str = _attach_video(win, video_path)
    assert win._act_calibrate_roi.isEnabled()
    assert not win._act_map_physical_pose.isEnabled()

    # Add a saved RectROI and open ROICalibrationDialog via ROI dialog ActionButton
    roi_dlg = win.roi_tool.open_dialog()
    assert roi_dlg.calibrate_roi_btn.isEnabled()
    win.roi_tool.apply_camera_rois(
        video_str,
        (RectROI("r_arena", "Open Field", 20.0, 20.0, 200.0, 100.0, role="arena"),),
        persist=False,
    )

    cal_dlg = win.roi_tool.open_calibration_dialog()
    # Test click mode + Undo Last Click + Escape cancellation
    cal_dlg.mode_combo.setCurrentIndex(cal_dlg.mode_combo.findData("scale_2pt"))
    cal_dlg._start_clicking()
    assert win.roi_tool.calib_draft is not None
    assert win.roi_tool.on_clicked(video_str, 10.0, 10.0)
    assert len(win.roi_tool.calib_draft.clicks) == 1
    win.roi_tool.undo_calibration_click()
    assert len(win.roi_tool.calib_draft.clicks) == 0
    esc = QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_Escape, Qt.KeyboardModifier.NoModifier)
    QApplication.sendEvent(win, esc)
    assert win.roi_tool.calib_draft is None

    # Switch to 4+ point planar homography and seed from the saved RectROI
    cal_dlg.mode_combo.setCurrentIndex(cal_dlg.mode_combo.findData("homography_planar"))
    cal_dlg.refresh()
    seeded = cal_dlg.seed_from_selected()
    assert seeded == 4
    # Edit target physical dimensions to 200 x 100 mm (exact 1.0 mm/px mapping from (20,20))
    cal_dlg.anchor_table.item(1, 3).setText("200")
    cal_dlg.anchor_table.item(2, 3).setText("200")
    cal_dlg.anchor_table.item(2, 4).setText("100")
    cal_dlg.anchor_table.item(3, 4).setText("100")

    proposal = cal_dlg.fit_proposal()
    assert proposal is not None
    assert proposal.mode == "homography_planar"
    assert proposal.rms_px < 1e-4
    # Rule 8: store remains unmutated until explicit Apply Physical Calibration
    assert win.roi_store.calibration_for(video_str) is None

    assert cal_dlg.apply_proposal() is True
    applied = win.roi_store.calibration_for(video_str)
    assert applied is not None
    assert applied.mode == "homography_planar"

    sidecar = roi_sidecar_path(video_path)
    qtbot.waitUntil(
        lambda: sidecar.is_file() and read_roi_calibration(video_path) is not None, timeout=4000
    )
    on_disk_cal = read_roi_calibration(video_path)
    assert on_disk_cal is not None
    assert on_disk_cal.units == "mm"
    assert len(on_disk_cal.anchors) == 4

    # Undo and Redo via command bus
    win.document.undo(win._mutations)
    assert win.roi_store.calibration_for(video_str) is None
    win.document.redo(win._mutations)
    assert win.roi_store.calibration_for(video_str) is not None

    # SessionState persistence & restore
    state = session_controller.build_session_state(win)
    assert video_str in state.roi_calibrations
    win.roi_store.clear()
    assert win.roi_store.calibration_for(video_str) is None
    win.roi_tool.restore_session(state, {})
    assert win.roi_store.calibration_for(video_str) is not None


def test_multi_camera_box_3d_pnp_calibration_promotion(
    qapp: QApplication, qtbot, tmp_path: Path
) -> None:
    """Verify >= 2 cameras with 6+ point 3D box calibrations combine into a rig Calibration."""
    from avialsync.core.roi_calibration import CalibrationAnchor, fit_camera_from_roi_3d
    from tests.wheel_fixture import CAMERAS

    win = MainWindow()
    qtbot.addWidget(win)
    win.show()

    world_pts = [
        (0.0, 0.0, 0.0),
        (120.0, 0.0, 0.0),
        (120.0, 90.0, 0.0),
        (0.0, 90.0, 0.0),
        (0.0, 0.0, 60.0),
        (120.0, 90.0, 60.0),
        (0.0, 90.0, 60.0),
    ]
    cam_models = list(CAMERAS.values())[:2]
    vpaths = []
    for idx, model in enumerate(cam_models):
        vp = tmp_path / f"Cam{idx + 1}.mp4"
        vs = _attach_video(win, vp, width=model.size[0], height=model.size[1])
        vpaths.append(vs)
        proj = model.project(np.asarray(world_pts, dtype=np.float64))
        anchors = [
            CalibrationAnchor(
                f"a{k + 1}", f"B{k + 1}", (float(proj[k, 0]), float(proj[k, 1])), world_pts[k]
            )
            for k in range(len(world_pts))
        ]
        cal = fit_camera_from_roi_3d(vs, model.size, anchors, units="mm")
        win.roi_tool.apply_roi_calibration(vs, cal, persist=False)

    cal_dlg = win.roi_tool.open_calibration_dialog()
    assert cal_dlg.apply_multicam_btn.isEnabled()
    assert cal_dlg.apply_multi_camera_calibration() is True
    assert win._calibration_state is not None
    assert set(vpaths) <= set(win._calibration_state.cameras)


def test_physical_pose_live_plots_3d_overlay_fix_tracker_export_and_eks_reimport(
    qapp: QApplication, qtbot, tmp_path: Path
) -> None:
    """Verify live physical form plots, 3D/2D overlay toggle, Fix Tracker export, and EKS."""
    from avialsync.core.roi_calibration import CalibrationAnchor, fit_planar_homography

    win = MainWindow()
    qtbot.addWidget(win)
    win.show()

    video_path = tmp_path / "arena_cam.mp4"
    n_frames = 12
    video_str = _attach_video(win, video_path, frames=n_frames, fps=20.0)

    # Exact 1.0 mm/px planar calibration with origin at pixel (20, 20) -> world (0, 0, 0)
    anchors = [
        CalibrationAnchor("a1", "O", (20.0, 20.0), (0.0, 0.0, 0.0)),
        CalibrationAnchor("a2", "X", (220.0, 20.0), (200.0, 0.0, 0.0)),
        CalibrationAnchor("a3", "XY", (220.0, 120.0), (200.0, 100.0, 0.0)),
        CalibrationAnchor("a4", "Y", (20.0, 120.0), (0.0, 100.0, 0.0)),
    ]
    calib = fit_planar_homography(video_str, anchors, units="mm")
    win.roi_tool.execute_set_calibration(video_str, calib)
    win.roi_tool.apply_camera_rois(
        video_str,
        (RectROI("zone_left", "Left Zone", 20.0, 20.0, 100.0, 100.0, role="zone"),),
        persist=False,
    )

    # Write and import a synthetic 2D rodent pose CSV
    t_idx = np.arange(n_frames, dtype=np.float64)
    tracks = {
        ("", "snout"): np.column_stack(
            [40.0 + 5.0 * t_idx, np.full(n_frames, 60.0), np.full(n_frames, 0.99)]
        ),
        ("", "neck"): np.column_stack(
            [32.0 + 5.0 * t_idx, np.full(n_frames, 60.0), np.full(n_frames, 0.99)]
        ),
        ("", "back"): np.column_stack(
            [24.0 + 5.0 * t_idx, np.full(n_frames, 60.0), np.full(n_frames, 0.99)]
        ),
        ("", "tail_base"): np.column_stack(
            [16.0 + 5.0 * t_idx, np.full(n_frames, 60.0), np.full(n_frames, 0.99)]
        ),
        ("", "left_ear"): np.column_stack(
            [34.0 + 5.0 * t_idx, np.full(n_frames, 55.0), np.full(n_frames, 0.99)]
        ),
        ("", "right_ear"): np.column_stack(
            [34.0 + 5.0 * t_idx, np.full(n_frames, 65.0), np.full(n_frames, 0.99)]
        ),
    }
    pose_csv = write_dlc_2d_csv(
        tmp_path / "arena_cam_DLC.csv",
        "dlc_rodent",
        n_frames,
        tracks,
        individuals=("",),
        bodyparts=("snout", "neck", "back", "tail_base", "left_ear", "right_ear"),
        sources=(video_path,),
    )
    win._start_data_import(pose_csv, pre_config={"role": "overlay2d", "overlay_video": video_str})
    qtbot.waitUntil(lambda: str(pose_csv) in win._pose_schemas, timeout=5000)
    win._refresh_action_availability()

    assert win._act_map_physical_pose.isEnabled()
    assert win._act_export_changes.isEnabled()

    # Open PhysicalPoseDialog and verify auto-inferred rodent body-form spec
    phys_dlg = win.roi_tool.open_physical_pose_dialog()
    assert "snout" in phys_dlg.spine_edit.text()
    assert "tail_base" in phys_dlg.spine_edit.text()

    # 1. Live Pyramid Plotting in PlotPane
    assert phys_dlg.trigger_plot() is True
    qtbot.waitUntil(
        lambda: (
            {"animal_speed", "body_length"}
            <= {
                row.name
                for row in win.plot_pane.channels
                if row.reader.source_id.startswith("physical_pose:")
            }
        ),
        timeout=5000,
    )
    plotted_names = {
        row.name
        for row in win.plot_pane.channels
        if row.reader.source_id.startswith("physical_pose:")
    }
    assert "animal_speed" in plotted_names
    assert "body_length" in plotted_names
    assert "snout_x" not in plotted_names

    # 2. Show Physical Animal Form in 3D & Video + View -> Overlays toggle
    assert phys_dlg.trigger_show_3d() is True
    qtbot.waitUntil(lambda: physical_pose_state(win).live_result is not None, timeout=5000)
    assert win.tracking_3d_pane.canvas.has_physical_form
    assert bool(physical_form_2d_overlays(win, video_str, 0.0))

    # Render both 3D canvas and 2D video overlay to QImage without errors
    img_3d = QImage(240, 180, QImage.Format.Format_ARGB32)
    painter_3d = QPainter(img_3d)
    try:
        win.tracking_3d_pane.canvas.render_scene(painter_3d, 240, 180)
    finally:
        painter_3d.end()

    # Toggle registered overlay tracking.physical_form off and undo
    win._on_overlay_toggled("tracking.physical_form", False)
    assert not win.overlay_state.is_visible("tracking.physical_form")
    assert win.tracking_3d_pane.canvas._visible_physical_form() == []
    win.document.undo(win._mutations)
    assert win.overlay_state.is_visible("tracking.physical_form")
    assert len(win.tracking_3d_pane.canvas._visible_physical_form()) > 0

    # 3. Apply a Fix Tracker edit on frame 2: snout -> pixel (120, 70) -> physical (100, 50, 0) mm
    win._mutations.set_tracked_point(str(pose_csv), "snout", 2, (120.0, 70.0), "snout")

    items = changes_export_controller.available_exports(win)
    phys_items = [it for it in items if it.kind == PHYSICAL_MAPPED_POSE]
    assert len(phys_items) == 1
    assert phys_items[0].selected is True
    job = physical_pose_job_for(win, phys_items[0])
    assert job is not None

    done_results: list[str] = []
    export_errors: list[str] = []
    worker = ChangesExportWorker([job])

    def _wire(thread):
        worker.finished.connect(on_ui_thread(lambda res: done_results.extend(res), win))
        worker.error.connect(on_ui_thread(lambda msg: export_errors.append(msg), win))
        worker.finished.connect(thread.quit)
        worker.error.connect(thread.quit)

    win._run_job(worker, label="Testing physical pose export", configure=_wire)
    qtbot.waitUntil(lambda: bool(done_results or export_errors), timeout=5000)
    assert not export_errors
    target_csv = phys_items[0].target
    assert target_csv.is_file()

    with open(target_csv, newline="", encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    assert len(rows) == n_frames
    assert float(rows[2]["snout_x"]) == pytest.approx(100.0, abs=1e-2)
    assert float(rows[2]["snout_y"]) == pytest.approx(50.0, abs=1e-2)
    assert float(rows[2]["snout_z"]) == pytest.approx(0.0, abs=1e-2)
    assert "body_length" in rows[2]
    assert "snout_speed" in rows[2]

    # 4. Seamless re-import into AOLEksLoader with exact physical units preserved
    assert AOLEksLoader.can_open(target_csv) >= 0.85
    loader = AOLEksLoader()
    loader.open(target_csv, {})
    ch_by_name = {ch.name: ch for ch in loader.channels()}
    assert "snout_x" in ch_by_name
    assert ch_by_name["snout_x"].unit == "mm"
    assert "body_length" in ch_by_name
    assert ch_by_name["body_length"].unit == "mm"
    assert ch_by_name["snout_speed"].unit == "mm/s"
    chunks = list(loader.read_chunks("snout_x"))
    assert len(chunks) >= 1
    assert sum(len(c[0]) for c in chunks) == n_frames
    assert float(chunks[0][1][2]) == pytest.approx(100.0, abs=1e-2)
