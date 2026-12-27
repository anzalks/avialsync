"""End-to-end pytest-qt tests for Phase A & B UI integration (D-263, D-264)."""

from __future__ import annotations

from fractions import Fraction
from pathlib import Path

import av
import numpy as np
import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QImage, QKeyEvent, QPainter
from PySide6.QtWidgets import QApplication

from avialsync.core.analyzer_api import (
    AnalyzerContext,
    AnalyzerResult,
    GeneratedTrackArtifact,
    OverlayEllipse,
    OverlayLayerSpec,
    OverlayPolyline,
    OverlayVector,
    PluginFrameOverlay,
    PropMotionProposal,
    VideoAnalyzerPlugin,
)
from avialsync.core.arena_props import ARENA_SHAPES, ArenaProp
from avialsync.core.calibration import Calibration, write_calibration
from avialsync.core.classical_csv_writer import write_dlc_2d_csv, write_event_timeseries_csv
from avialsync.core.physical_props import (
    BeltProp,
    BeltTrack,
    BeltVisualFrame,
    LadderPoint,
    StepClick,
)
from avialsync.core.rois import (
    CircleROI,
    PolygonROI,
    RectROI,
    WellGridROI,
    read_rois,
    roi_sidecar_path,
)
from avialsync.core.rotary_calibration import RotaryObservation
from avialsync.core.settings_schema import Setting
from avialsync.core.timeline import TimeMap
from avialsync.core.wheel import Wheel, WheelSpec
from avialsync.core.wheel_fit import fit_wheel
from avialsync.ui import recovery
from avialsync.ui.controllers import calibration_controller, session_controller
from avialsync.ui.main_window import MainWindow
from avialsync.ui.overlay_registry import clear_plugin_layers
from avialsync.ui.video_pane import VideoPane
from tests.wheel_fixture import CAMERAS, clicks_for


@pytest.fixture(autouse=True)
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    clear_plugin_layers()
    rec = tmp_path / "recovery"
    rec.mkdir()
    monkeypatch.setattr(recovery, "recovery_dir", lambda: rec)
    yield
    clear_plugin_layers()


def _write_synthetic_video(
    path: Path, frames: int = 16, width: int = 160, height: int = 120
) -> Path:
    """Encode a deterministic synthetic RGB video via PyAV (both time_bases set)."""
    container = av.open(str(path), mode="w")
    try:
        stream = container.add_stream("mpeg4", rate=20)
        stream.width = width
        stream.height = height
        stream.pix_fmt = "yuv420p"
        tb = Fraction(1, 20)
        stream.time_base = tb
        stream.codec_context.time_base = tb
        yy, xx = np.mgrid[0:height, 0:width]
        for idx in range(frames):
            img = np.full((height, width, 3), 30, dtype=np.uint8)
            # Moving stripe pattern on lower belt region; clean dark surround for top-left LED
            stripe = ((xx + idx * 4) % 24 < 12).astype(np.uint8) * 140
            img[:, :, 0] = np.clip(30 + stripe, 0, 255)
            img[:, :, 1] = np.clip(30 + stripe, 0, 255)
            img[:, :, 2] = np.clip(30 + stripe, 0, 255)
            img[:54, :54, :] = 20
            if idx in (3, 4, 10, 11):
                img[18:42, 18:42, :] = 245
            # Moving bright particle for tracker
            cx = 50 + idx * 4
            cy = 60 + (idx % 3) * 2
            mask = (xx - cx) ** 2 + (yy - cy) ** 2 <= 36
            img[mask] = 250
            vf = av.VideoFrame.from_ndarray(img, format="rgb24")
            vf.pts = idx
            vf.time_base = tb
            for packet in stream.encode(vf):
                container.mux(packet)
        for packet in stream.encode():
            container.mux(packet)
    finally:
        container.close()
    return path


def _attach_video(
    win: MainWindow,
    video_path: Path,
    *,
    frames: int = 16,
    fps: float = 20.0,
) -> str:
    """Attach a lightweight camera pane backed by *video_path* without async decode lag."""
    path_str = str(video_path)
    times = np.arange(frames, dtype=np.float64) / fps
    win._video_fps[path_str] = fps
    win._video_frame_times[path_str] = times
    win._video_source_bounds[path_str] = (0.0, float(times[-1]))
    win._video_time_mappings[path_str] = (0.0, 0.0)
    pane = win.video_grid.add_pane(path_str, media_path=path_str)
    pane.set_frame_times(times)
    pane.time_map = TimeMap(0.0, 0.0)
    pane.surface.set_video_size(160, 120)
    win.clock.set_bounds(0.0, float(times[-1]))
    win._refresh_empty_state()
    return path_str


class _DemoAnalyzerPlugin(VideoAnalyzerPlugin):
    """Test VideoAnalyzerPlugin emitting 2D DLC CSV, TTL CSV, overlays, and proposals."""

    @classmethod
    def display_name(cls) -> str:
        return "Demo Classical Analyzer"

    @classmethod
    def plugin_id(cls) -> str:
        return "demo_classical_analyzer"

    @classmethod
    def settings(cls) -> tuple[Setting, ...]:
        return (
            Setting(
                key="plugins/demo_classical_analyzer/threshold",
                default=25.0,
                kind=float,
                label="Detection threshold",
                group="Plugins",
                help_text="Intensity threshold for synthetic test analyzer.",
                minimum=1.0,
                maximum=255.0,
            ),
        )

    @classmethod
    def overlay_layers(cls) -> tuple[OverlayLayerSpec, ...]:
        return (
            OverlayLayerSpec(
                overlay_id="plugin.demo_classical_analyzer.detections",
                label="Demo particle ellipses & headings",
                group="Plugins",
                default_visible=True,
                per_camera=True,
                description="Body ellipses, midlines, and heading vectors.",
            ),
        )

    def analyze(self, context: AnalyzerContext, progress, is_cancelled) -> AnalyzerResult:
        del is_cancelled
        progress(40, "Tracking synthetic particles…")
        cam = context.cameras[0]
        n = max(4, len(cam.frame_times))
        out_dir = context.output_dir or cam.media_path.parent
        tracks = {
            ("ind1", "snout"): np.column_stack(
                [np.linspace(40.0, 90.0, n), np.full(n, 55.0), np.full(n, 0.95)]
            ),
            ("ind1", "centroid"): np.column_stack(
                [np.linspace(35.0, 85.0, n), np.full(n, 60.0), np.full(n, 0.98)]
            ),
            ("ind2", "snout"): np.column_stack(
                [np.linspace(95.0, 45.0, n), np.full(n, 75.0), np.full(n, 0.92)]
            ),
            ("ind2", "centroid"): np.column_stack(
                [np.linspace(100.0, 50.0, n), np.full(n, 80.0), np.full(n, 0.96)]
            ),
        }
        csv_2d = write_dlc_2d_csv(
            out_dir / f"{cam.media_path.stem}_avialtrack2d.csv",
            "avialsync_demo",
            n,
            tracks,
            individuals=("ind1", "ind2"),
            bodyparts=("snout", "centroid"),
            sources=(cam.media_path,),
        )
        times_s = (
            cam.frame_times if len(cam.frame_times) == n else np.arange(n, dtype=np.float64) / 20.0
        )
        ttl_vals = np.zeros(n, dtype=np.float64)
        ttl_vals[2:4] = 1.0
        ttl_vals[8:10] = 1.0
        csv_ev = write_event_timeseries_csv(
            out_dir / f"{cam.media_path.stem}_events.csv",
            times_s,
            {"cue_ttl": ttl_vals},
            units={"cue_ttl": "TTL"},
            triggers={"cue_ttl": "sparse_events"},
            sources=(cam.media_path,),
        )
        frame_overlay = PluginFrameOverlay(
            ellipses=(OverlayEllipse(60.0, 60.0, 22.0, 12.0, 0.25, label="ind1", glyph="diamond"),),
            polylines=(
                OverlayPolyline(((48.0, 60.0), (60.0, 60.0), (72.0, 62.0)), style="dashed"),
            ),
            vectors=(OverlayVector(60.0, 60.0, 76.0, 58.0, label="hdg"),),
        )
        proposals = (
            PropMotionProposal(
                prop_name="wheel",
                kind="wheel",
                summary="3 spoke alignments extracted from video.",
                wheel_observations=(
                    RotaryObservation(0.0, 0.0, 0),
                    RotaryObservation(10.0, 10.0, 3),
                    RotaryObservation(20.0, 20.0, 6),
                ),
            ),
        )
        return AnalyzerResult(
            artifacts=(
                GeneratedTrackArtifact(
                    path=csv_2d,
                    kind="classical-tracking-2d",
                    camera_id=cam.camera_id,
                    role="overlay2d",
                    label="Demo Tracker",
                ),
                GeneratedTrackArtifact(
                    path=csv_ev,
                    kind="optical-events",
                    camera_id=cam.camera_id,
                    role="timeseries",
                    trigger_channels={"cue_ttl": "sparse_events"},
                ),
            ),
            prop_proposals=proposals,
            overlays={
                "plugin.demo_classical_analyzer.detections": {cam.camera_id: {0: frame_overlay}}
            },
            summary="Tracked 2 animals and 1 operant event stream.",
        )


def test_interactive_roi_tool_undo_sidecar_painting_and_session_roundtrip(
    qapp: QApplication, qtbot, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(VideoPane, "open", lambda _self, _path: None)
    win = MainWindow()
    qtbot.addWidget(win)

    # Precondition: greyed out with explanatory tooltip before any video is loaded.
    assert not win._act_edit_rois.isEnabled()
    assert "camera video" in win._act_edit_rois.toolTip().lower()

    vid_file = _write_synthetic_video(tmp_path / "Front.mp4", frames=8)
    cam = _attach_video(win, vid_file, frames=8)
    assert win._act_edit_rois.isEnabled()

    dlg = win.roi_tool.open_dialog()
    assert dlg.isVisible() and not dlg.isModal()

    # 1. Click-place a Rectangle ROI (2 clicks)
    dlg.label_edit.setText("Main Arena")
    dlg.shape_combo.setCurrentIndex(dlg.shape_combo.findData("rect"))
    dlg.role_combo.setCurrentIndex(dlg.role_combo.findData("arena"))
    dlg.start_btn.click()
    assert win.roi_tool.draft is not None and win.video_grid._marker_place_mode

    # Toggling Pan Videos ON -> OFF preserves and restores active ROI placement cursor!
    win._act_pan_videos.setChecked(True)
    assert not win.video_grid._marker_place_mode
    win._act_pan_videos.setChecked(False)
    assert win.video_grid._marker_place_mode

    win._on_marker_clicked(cam, 10.0, 15.0)
    assert win.roi_tool.draft is not None and len(win.roi_tool.draft.clicks) == 1
    win._on_marker_clicked(cam, 140.0, 105.0)
    assert win.roi_tool.draft is None
    rois = win.roi_store.for_camera(cam)
    assert len(rois) == 1 and isinstance(rois[0], RectROI)
    assert rois[0].label == "Main Arena"

    # 2. Click-place a Circle Operant ROI, a Polygon Exclusion Mask, and a 2x3 WellGridROI
    dlg.label_edit.setText("Cue LED")
    dlg.shape_combo.setCurrentIndex(dlg.shape_combo.findData("circle"))
    dlg.role_combo.setCurrentIndex(dlg.role_combo.findData("operant"))
    dlg.start_btn.click()
    win._on_marker_clicked(cam, 30.0, 30.0)
    win._on_marker_clicked(cam, 40.0, 30.0)
    assert len(win.roi_store.for_camera(cam)) == 2
    assert isinstance(win.roi_store.for_camera(cam)[1], CircleROI)

    dlg.label_edit.setText("Clamp Mask")
    dlg.shape_combo.setCurrentIndex(dlg.shape_combo.findData("polygon"))
    dlg.role_combo.setCurrentIndex(dlg.role_combo.findData("exclusion"))
    dlg.start_btn.click()
    win._on_marker_clicked(cam, 5.0, 5.0)
    win._on_marker_clicked(cam, 25.0, 5.0)
    win._on_marker_clicked(cam, 25.0, 25.0)
    win._on_marker_clicked(cam, 5.0, 99.0)
    dlg.undo_click_btn.click()
    assert win.roi_tool.draft is not None and len(win.roi_tool.draft.clicks) == 3
    dlg.finish_poly_btn.click()
    assert isinstance(win.roi_store.for_camera(cam)[2], PolygonROI)

    dlg.label_edit.setText("Plate 6")
    dlg.shape_combo.setCurrentIndex(dlg.shape_combo.findData("well_grid"))
    dlg.role_combo.setCurrentIndex(dlg.role_combo.findData("zone"))
    dlg.rows_spin.setValue(2)
    dlg.cols_spin.setValue(3)
    dlg.start_btn.click()
    for px, py in ((20.0, 20.0), (120.0, 20.0), (120.0, 90.0), (20.0, 90.0)):
        win._on_marker_clicked(cam, px, py)
    assert len(win.roi_store.for_camera(cam)) == 4
    assert isinstance(win.roi_store.for_camera(cam)[3], WellGridROI)

    # Escape cancels an unfinished ROI draft cleanly.
    dlg.start_btn.click()
    assert win.roi_tool.draft is not None
    esc = QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_Escape, Qt.KeyboardModifier.NoModifier)
    QApplication.sendEvent(win, esc)
    assert win.roi_tool.draft is None

    # Wait for coalesced _avialroi.toml sidecar write and verify disk contents.
    qtbot.waitUntil(lambda: win.artifact_writes.idle, timeout=4000)
    sidecar = roi_sidecar_path(vid_file)
    assert sidecar.is_file()
    disk_rois = read_rois(vid_file)
    assert len(disk_rois) == 4 and disk_rois[3].label == "Plate 6"

    # PaintCanvas renders tracking.rois cleanly onto a QImage.
    pane = win.video_grid.panes[0]
    pane.resize(320, 240)
    pane.paint_canvas.resize(320, 240)
    target_img = QImage(320, 240, QImage.Format.Format_ARGB32_Premultiplied)
    target_img.fill(0)
    pane.paint_canvas.render(target_img)

    # Undo & Redo work cleanly via SetCameraROIsCommand.
    assert win.document.undo(win._mutations)
    assert len(win.roi_store.for_camera(cam)) == 3
    assert win.document.redo(win._mutations)
    assert len(win.roi_store.for_camera(cam)) == 4
    qtbot.waitUntil(lambda: win.artifact_writes.idle, timeout=4000)

    # SessionState.rois round-trip preserves camera ROIs across reset/restore.
    saved_state = session_controller.build_session_state(win)
    assert cam in saved_state.rois and len(saved_state.rois[cam]) == 4
    win.roi_tool.reset()
    assert win.roi_store.for_camera(cam) == ()
    win.roi_tool.restore_session(saved_state, {})
    assert len(win.roi_store.for_camera(cam)) == 4
    dlg.close()
    win.close()


def test_analyzer_dialog_auto_imports_into_fix_tracker_and_gates_proposals_by_rule_8(
    qapp: QApplication, qtbot, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(VideoPane, "open", lambda _self, _path: None)
    win = MainWindow()
    qtbot.addWidget(win)

    # Inject our test analyzer into the window's registry.
    win.registry.loaders()
    win.registry._analyzers.append(_DemoAnalyzerPlugin)

    assert not win._act_run_analyzer.isEnabled()
    vid_file = _write_synthetic_video(tmp_path / "Front.mp4", frames=12)
    cam = _attach_video(win, vid_file, frames=12)
    assert win._act_run_analyzer.isEnabled()

    # Place a Wheel beforehand so we can verify Rule 8 non-mutation until Apply Proposal.
    wheel = Wheel(
        WheelSpec("wheel", 36),
        0,
        clicks_for([0, 1]),
        fit_wheel(WheelSpec("wheel", 36), clicks_for([0, 1]), CAMERAS),
    )
    win.props_app.store.set(wheel.name, wheel)

    dlg = win.analyzer_host.open_dialog()
    idx = dlg.plugin_combo.findData(_DemoAnalyzerPlugin)
    assert idx >= 0
    dlg.plugin_combo.setCurrentIndex(idx)
    assert "plugins/demo_classical_analyzer/threshold" in dlg._setting_editors

    dlg.run_btn.click()

    # Wait for background analyzer job AND auto-imported pose/event CSV imports to finish!
    qtbot.waitUntil(
        lambda: (
            "plugin.demo_classical_analyzer.detections" in win._overlay_actions
            and bool(win._overlay_sources.get(cam))
            and win.import_state.active_thread is None
            and not win.import_state.pending
        ),
        timeout=8000,
    )

    # 1. Dynamic plugin overlay registered in View -> Overlays and renders on PaintCanvas.
    assert win.overlay_state.is_visible("plugin.demo_classical_analyzer.detections", cam)
    overlays_frame0 = win.analyzer_host.overlays_for_pane(cam, 0.0)
    assert len(overlays_frame0) == 1 and len(overlays_frame0[0].ellipses) == 1
    pane = win.video_grid.panes[0]
    pane.resize(320, 240)
    pane.paint_canvas.resize(320, 240)
    img = QImage(320, 240, QImage.Format.Format_ARGB32_Premultiplied)
    img.fill(0)
    painter = QPainter(img)
    painter.end()
    pane.paint_canvas.render(img)

    # 2. Auto-imported 2D multi-animal DLC CSV immediately unlocked Fix Tracker,
    #    Fix Identities…, and Previous/Next Suspect Frame!
    win._refresh_action_availability()
    assert win._act_fix_tracker.isEnabled()
    assert win._act_fix_identities.isEnabled()
    assert win._act_prev_suspect.isEnabled()
    assert win._act_next_suspect.isEnabled()

    # 3. Synthetic TTL trigger train registered for Align.
    assert any("events.csv" in k for k in win._trigger_trains)

    # 4. Rule 8: Wheel binding was NOT mutated before clicking Apply Proposal!
    current_wheel = win.wheels.get("wheel")
    assert current_wheel is not None and current_wheel.binding is None
    review_dlg = win.analyzer_host.proposal_dialog
    assert review_dlg is not None and review_dlg.isVisible()

    review_dlg.apply_btn.click()
    updated_wheel = win.wheels.get("wheel")
    assert updated_wheel is not None and updated_wheel.binding is not None
    assert len(updated_wheel.binding.rotation_observations) == 3

    # Undo reverses the applied proposal cleanly!
    assert win.document.undo(win._mutations)
    assert win.wheels.get("wheel").binding is None
    dlg.close()
    win.close()


def test_arena_props_1cam_and_3d_placement_and_optical_tools(
    qapp: QApplication, qtbot, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(VideoPane, "open", lambda _self, _path: None)
    pose3d = tmp_path / "pose-3d"
    pose3d.mkdir()
    write_calibration(pose3d / "calibration.toml", Calibration(cameras=tuple(CAMERAS.values())))

    win = MainWindow()
    qtbot.addWidget(win)
    front_file = _write_synthetic_video(tmp_path / "Front.mp4", frames=16)
    left_file = _write_synthetic_video(tmp_path / "Left.mp4", frames=16)
    front = _attach_video(win, front_file, frames=16)
    left = _attach_video(win, left_file, frames=16)

    win.props_app.show("arena")
    panel = win.props_app.panel
    assert panel is not None
    assert panel.arena_editor.shape.count() == len(ARENA_SHAPES)

    # 1. Place a 1-camera open_field_box from 4 corners in Front.
    panel.name.setText("skinner_box")
    panel.arena_editor.shape.setCurrentIndex(panel.arena_editor.shape.findData("open_field_box"))
    panel.arena_editor.placement_mode.setCurrentIndex(
        panel.arena_editor.placement_mode.findData("plane_2d")
    )
    panel.arena_editor.start_clicks.click()
    for px, py in ((20.0, 20.0), (140.0, 20.0), (20.0, 100.0), (140.0, 100.0)):
        win._on_marker_clicked(front, px, py)
    panel.arena_editor.place_button.click()

    box = win.props_app.store.get("skinner_box")
    assert isinstance(box, ArenaProp) and not box.has_3d()
    drawings_2d = win.props_app.camera_drawing(front, 0.0)
    assert any(lbl == "skinner_box" for lbl, _pts, _closed in drawings_2d)

    # 2. Place a calibrated 3D Barnes maze across Front + Left and verify 3D scene_steps.
    panel.name.setText("barnes_3d")
    panel.arena_editor.shape.setCurrentIndex(panel.arena_editor.shape.findData("barnes"))
    panel.arena_editor.placement_mode.setCurrentIndex(
        panel.arena_editor.placement_mode.findData("calibrated_3d")
    )
    win._calibration_state = calibration_controller.CalibrationState(
        path=pose3d / "calibration.toml",
        cameras={front: CAMERAS["Front"], left: CAMERAS["Left"]},
    )
    panel.arena_editor.start_clicks.click()
    world_anchors = ((0.0, 0.0, 70.0), (40.0, 0.0, 70.0), (0.0, 40.0, 70.0))
    for step_idx, wpt in enumerate(world_anchors):
        if step_idx > 0:
            panel.arena_editor.next_point.click()
        arr = np.asarray([wpt], dtype=np.float64)
        fx, fy = CAMERAS["Front"].project(arr)[0]
        lx, ly = CAMERAS["Left"].project(arr)[0]
        win._on_marker_clicked(front, float(fx), float(fy))
        win._on_marker_clicked(left, float(lx), float(ly))
    panel.arena_editor.place_button.click()

    barnes = win.props_app.store.get("barnes_3d")
    assert isinstance(barnes, ArenaProp) and barnes.has_3d()
    steps_3d = win.props_app.scene_steps(0.0)
    assert any(lbl == "barnes_3d" for lbl, _pts, _closed in steps_3d)
    assert win.props_app.has_scene_geometry()

    # 3. Operant ROI -> synthetic TTL via OpticalPropController._run_job!
    win.roi_tool.apply_camera_rois(
        front,
        (RectROI("led_1", "Cue LED", 18.0, 18.0, 24.0, 24.0, role="operant"),),
        persist=False,
    )
    win.props_app.optical_controller.start_operant_detection(
        front, detector="led_or_beam", mode="luminance", controls=panel.optical_controls
    )
    qtbot.waitUntil(
        lambda: (
            any("operant_ttl.csv" in k for k in win._trigger_trains)
            and win.import_state.active_thread is None
            and not win.import_state.pending
        ),
        timeout=8000,
    )
    assert any("operant_ttl.csv" in k for k in win._sensor_cache_dirs)

    # 4. Optical belt proposal review (Rule 8) via handle_job_result.
    belt = BeltProp(
        "treadmill",
        BeltTrack(((0.0, 0.0, 70.0), (30.0, 0.0, 70.0)), closed=False),
        travel_direction=(1.0, 0.0, 0.0),
    )
    win.props_app.store.set(belt.name, belt)
    proposed_vf = BeltVisualFrame(
        frame=2,
        point=LadderPoint(
            clicks=(StepClick("Front", 2, 50.0, 60.0), StepClick("Left", 2, 52.0, 61.0)),
            xyz=(10.0, 0.0, 70.0),
            error_px=0.2,
        ),
    )
    from avialsync.core.optical_prop_kinematics import OpticalBeltResult
    from avialsync.engine.optical_prop_worker import OpticalPropJobResult

    fake_belt_outcome = OpticalPropJobResult(
        kind="belt",
        result=OpticalBeltResult(
            frame_indices=np.array([0, 2]),
            times_s=np.array([0.0, 0.1]),
            travel=np.array([0.0, 10.0]),
            speed=np.array([100.0, 100.0]),
            quality=np.array([0.9, 0.9]),
            lap_counts=np.array([0, 0]),
            proposed_frames=(proposed_vf,),
        ),
        prop_name="treadmill",
    )
    win.props_app.optical_controller.handle_job_result(
        fake_belt_outcome, controls=panel.optical_controls
    )
    # Not applied until user clicks Apply Proposal!
    assert win.props_app.store.get("treadmill").visual_frames == ()
    assert win.analyzer_host.proposal_dialog is not None
    win.analyzer_host.proposal_dialog.apply_btn.click()
    assert len(win.props_app.store.get("treadmill").visual_frames) == 1
    win.close()
