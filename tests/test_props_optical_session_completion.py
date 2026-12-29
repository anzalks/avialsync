"""Track 3 completion tests: optical staging, authority isolation, 1-cam exports, session, ROIs."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest
from PySide6.QtWidgets import QApplication

from avialsync.core import physical_props as pp
from avialsync.core.analyzer_api import PropMotionProposal
from avialsync.core.arena_props import ArenaProp
from avialsync.core.belt_rollers import BeltSideView, side_rollers
from avialsync.core.cache import CACHE_DIR_ENV, cache_root
from avialsync.core.calibration import CameraModel
from avialsync.core.channel_reader import MappedChannelReader
from avialsync.core.point_edits import PointKey
from avialsync.core.prop_context import PropCamera, PropContext
from avialsync.core.pyramid import PyramidBuilder, PyramidReader
from avialsync.core.roi_calibration import (
    CalibrationAnchor,
    fit_camera_from_roi_3d,
    fit_planar_homography,
)
from avialsync.core.rois import PolygonROI, RectROI, WellGridROI
from avialsync.core.session import SessionState
from avialsync.core.timeline import TimeMap
from avialsync.core.triggers import TriggerKind
from avialsync.core.ux_commands import SetPhysicalPoseMappingCommand
from avialsync.core.wheel import EncoderBinding, Wheel, WheelFit, WheelGeometry, WheelSpec
from avialsync.ui import (
    changes_panel_props,
    recovery,
    roi_calibration_helpers,
    roi_handles,
)
from avialsync.ui import (
    optical_prop_preview as opp,
)
from avialsync.ui import (
    physical_pose_export_ui as ppe,
)
from avialsync.ui import (
    prop_tracking_export as pte,
)
from avialsync.ui.controllers import import_controller, rig_paths, session_controller
from avialsync.ui.main_window import MainWindow
from avialsync.ui.optical_prop_controls import OpticalPropControls
from avialsync.ui.overlay_registry import clear_plugin_layers
from avialsync.ui.session_prop_restore import restore_session_prop_state


@pytest.fixture(autouse=True)
def _isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    clear_plugin_layers()
    rec = tmp_path / "recovery"
    rec.mkdir()
    monkeypatch.setattr(recovery, "recovery_dir", lambda: rec)
    monkeypatch.setenv(CACHE_DIR_ENV, str(tmp_path / "cache"))
    yield
    clear_plugin_layers()


def _make_cam(name: str = "camA", tx: float = 0.0) -> CameraModel:
    return CameraModel(
        name=name,
        size=(320, 240),
        matrix=np.array([[300.0, 0.0, 160.0], [0.0, 300.0, 120.0], [0.0, 0.0, 1.0]]),
        distortions=np.zeros(5, dtype=np.float64),
        rotation=np.zeros(3, dtype=np.float64),
        translation=np.array([tx, 0.0, 500.0], dtype=np.float64),
    )


def _attach_video(win: MainWindow, path: Path, *, width: int = 320, height: int = 240) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"")
    s = str(path)
    times = np.arange(6, dtype=np.float64) / 20.0
    win._video_fps[s], win._video_frame_times[s] = 20.0, times
    win._video_source_bounds[s] = (0.0, float(times[-1]))
    win._video_time_mappings[s] = (0.0, 0.0)
    pane = win.video_grid.add_pane(s, media_path=s)
    pane.set_frame_times(times)
    pane.time_map = TimeMap(0.0, 0.0)
    pane.surface.set_video_size(width, height)
    win.clock.set_bounds(0.0, float(times[-1]))
    return s


def _make_wheel(name: str, cam_source: str, model: CameraModel, *, bound: str = "") -> Wheel:
    geom = WheelGeometry((0.0, 0.0, 0.0), (0.0, 0.0, 1.0), (1.0, 0.0, 0.0), 80.0, 20.0, 12)
    ctx = PropContext(cameras=(PropCamera.capture(cam_source, model),), reference_camera=model.name)
    binding = (
        EncoderBinding(source_id=bound, channel="ticks", reference_angle=0.0) if bound else None
    )
    spec = WheelSpec(name=name, bar_count=12, radius=80.0, units="mm")
    return Wheel(spec, 0, (), WheelFit(geom, (), (), (), ()), binding=binding, context=ctx)


def _make_1cam_belt(name: str, *, binding: pp.BeltBinding | None = None) -> pp.BeltProp:
    rollers = side_rollers(150.0, 15.0, 40.0)
    track = pp.BeltTrack(
        ((0.0, 15.0, 0.0), (150.0, 15.0, 0.0), (150.0, -15.0, 0.0), (0.0, -15.0, 0.0)), closed=True
    )
    sv = BeltSideView("camA", 0, ((10.0, 100.0), (160.0, 100.0), (10.0, 85.0), (160.0, 85.0)))
    return pp.BeltProp(
        name=name,
        units="mm",
        track=track,
        rollers=rollers,
        surface_width=40.0,
        surface_normal=(0.0, 1.0, 0.0),
        travel_direction=(1.0, 0.0, 0.0),
        side_view=sv,
        binding=binding,
    )


def _box_3d_anchors() -> list[CalibrationAnchor]:
    return [
        CalibrationAnchor("a1", "C1", (20.0, 20.0), (0.0, 0.0, 0.0)),
        CalibrationAnchor("a2", "C2", (260.0, 20.0), (100.0, 0.0, 0.0)),
        CalibrationAnchor("a3", "C3", (260.0, 200.0), (100.0, 80.0, 0.0)),
        CalibrationAnchor("a4", "C4", (20.0, 200.0), (0.0, 80.0, 0.0)),
        CalibrationAnchor("a5", "C5", (45.0, 45.0), (10.0, 10.0, 30.0)),
        CalibrationAnchor("a6", "C6", (235.0, 175.0), (90.0, 70.0, 30.0)),
    ]


def test_session_state_prop_fields_roundtrip() -> None:
    """Verify SessionState defaults, serialization, and round-trip for prop fields."""
    empty = SessionState()
    assert (empty.plotted_derived_sources, empty.live_physical_form_source) == ([], "")
    assert empty.props_snapshot == {}
    spec = {
        "kind": "prop_derived",
        "key": "WheelA",
        "visibility": {"WheelA_angle_deg": True},
        "pinned": ["WheelA_angle_deg"],
    }
    restored = SessionState.from_dict(
        SessionState(
            plotted_derived_sources=[spec],
            live_physical_form_source="/tmp/pose.csv",
            props_snapshot={"WheelA": "version = 3\n"},
        ).to_dict()
    )
    assert restored.plotted_derived_sources == [spec]
    assert restored.live_physical_form_source == "/tmp/pose.csv"
    assert restored.props_snapshot == {"WheelA": "version = 3\n"}


def test_session_state_prop_fields_defensive_parsing() -> None:
    """Exercise defensive branches of _parse_plotted_derived_sources & _parse_props_snapshot."""
    bad = SessionState.from_dict(
        {
            "version": 15,
            "plotted_derived_sources": "bad",
            "live_physical_form_source": 99,
            "props_snapshot": ["bad"],
        }
    )
    assert (bad.plotted_derived_sources, bad.live_physical_form_source) == ([], "")
    assert bad.props_snapshot == {}
    mixed = SessionState.from_dict(
        {
            "version": 15,
            "plotted_derived_sources": [
                "bad-item",
                {"kind": "unknown", "key": "x"},
                {"kind": "prop_derived", "key": 42},
                {"kind": "prop_derived", "key": ""},
                {
                    "kind": "prop_derived",
                    "key": "WheelA",
                    "visibility": {"ch1": 1, "ch2": 0},
                    "pinned": ["ch1", ""],
                },
                {"kind": "physical_pose", "key": "p.csv", "visibility": "bad", "pinned": "bad"},
            ],
            "props_snapshot": {"WheelA": "toml", "": "skip", "Empty": "", "Num": 5},
        }
    )
    assert len(mixed.plotted_derived_sources) == 2
    assert mixed.plotted_derived_sources[0]["visibility"] == {"ch1": True, "ch2": False}
    assert mixed.plotted_derived_sources[0]["pinned"] == ["ch1"]
    assert mixed.plotted_derived_sources[1]["visibility"] == {}
    assert mixed.props_snapshot == {"WheelA": "toml"}


def test_optical_staging_rule8_dismiss_and_vfr_preview(
    qapp: QApplication, qtbot, tmp_path: Path
) -> None:
    """Verify Rule 8 cache staging, dismiss cleanup, 1-cam ball task, and VFR frame_index_at."""
    win = MainWindow()
    qtbot.addWidget(win)
    cam_path = _attach_video(win, tmp_path / "rec" / "camA.mp4")
    pose3d = tmp_path / "rec" / "pose-3d"
    pose3d.mkdir(parents=True, exist_ok=True)

    wheel = _make_wheel("Wheel1", cam_path, _make_cam("camA"), bound="/old/encoder.csv")
    surf = pp.BallSurface((0.0, 0.0, 0.0), 50.0)
    ball_1cam = pp.BallProp(name="Ball1", units="mm", surface=surf)
    win.props_app.store.load([wheel, ball_1cam])

    w_task, err_w = opp.build_optical_prop_task(win, wheel, cam_path, 1)
    s_task, err_s = opp.build_optical_prop_task(win, ball_1cam, cam_path, 1)
    assert (err_w, err_s) == ("", "") and w_task is not None and s_task is not None
    assert s_task.camera_model is None
    assert w_task.output_csv is not None
    assert pose3d not in w_task.output_csv.parents
    assert not w_task.output_csv.resolve().is_relative_to(cache_root().resolve())
    assert list(pose3d.glob("*.csv")) == []

    win._video_frame_times[cam_path] = np.array([0.0, 0.05, 0.12, 1.8, 3.5, 7.2])
    win.clock.set_bounds(0.0, 7.2)
    win.clock.seek(1.9)
    bounded = opp.bound_task_to_preview_window(win, w_task, cam_path, duration_s=2.0)
    assert bounded.output_csv is None and getattr(bounded, "start_frame", -1) == 3

    w_task.output_csv.write_text("time,turn_deg\n0.0,0.0\n", encoding="utf-8")
    dlg = win.analyzer_host.review_prop_proposals(
        (PropMotionProposal("Wheel1", "wheel", "test", derived_csv_path=w_task.output_csv),)
    )
    dlg.reject()
    assert not w_task.output_csv.exists() and list(pose3d.glob("*.csv")) == []


def test_optical_proposal_accept_publishes_and_binds_wheel_belt_ball(
    qapp: QApplication, qtbot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify proposal acceptance publishes CSVs and binds Wheel, continuous Belt, and Ball."""
    imported: list[Path] = []
    monkeypatch.setattr(
        import_controller, "start_data_import", lambda _w, p, **_kw: imported.append(Path(p))
    )
    win = MainWindow()
    qtbot.addWidget(win)
    cam_path = _attach_video(win, tmp_path / "rec" / "camA.mp4")
    pose3d = tmp_path / "rec" / "pose-3d"
    pose3d.mkdir(parents=True, exist_ok=True)

    wheel = _make_wheel("Wheel1", cam_path, _make_cam("camA"), bound="/old/encoder.csv")
    belt = _make_1cam_belt("Belt1")
    ball = pp.BallProp(name="Ball1", units="mm", surface=pp.BallSurface((0.0, 0.0, 0.0), 50.0))
    win.props_app.store.load([wheel, belt, ball])

    wt, _ = opp.build_optical_prop_task(win, wheel, cam_path, 1)
    bt, _ = opp.build_optical_prop_task(win, belt, cam_path, 1)
    st, _ = opp.build_optical_prop_task(win, ball, cam_path, 1)
    assert wt and wt.output_csv and bt and bt.output_csv and st and st.output_csv
    wt.output_csv.write_text("time,turn_deg\n0.0,0.0\n0.05,15.0\n", encoding="utf-8")
    bt.output_csv.write_text("time,travel,speed\n0.0,0.0,0.0\n0.05,4.0,80.0\n", encoding="utf-8")
    st.output_csv.write_text(
        "time,quat_w,quat_qx,quat_qy,quat_qz,omega_deg_s,quality\n0.0,1,0,0,0,0,1\n",
        encoding="utf-8",
    )
    lp_b0 = pp.LadderPoint((pp.StepClick("camA", 0, 30.0, 105.0),))
    lp_b1 = pp.LadderPoint((pp.StepClick("camA", 1, 60.0, 105.0),))
    win.analyzer_host.apply_prop_proposals(
        (
            PropMotionProposal("Wheel1", "wheel", "ok", derived_csv_path=wt.output_csv),
            PropMotionProposal(
                "Belt1",
                "belt",
                "ok",
                belt_visual_frames=(pp.BeltVisualFrame(0, lp_b0), pp.BeltVisualFrame(1, lp_b1)),
                derived_csv_path=bt.output_csv,
            ),
            PropMotionProposal("Ball1", "ball", "ok", derived_csv_path=st.output_csv),
        )
    )
    w_after = win.props_app.store.get("Wheel1")
    b_after = win.props_app.store.get("Belt1")
    s_after = win.props_app.store.get("Ball1")
    assert isinstance(w_after, Wheel) and w_after.binding is not None
    assert Path(w_after.binding.source_id) == pose3d / "Wheel1_optical_wheel.csv"
    assert isinstance(b_after, pp.BeltProp) and b_after.binding == pp.BeltBinding(
        str(pose3d / "Belt1_optical_belt.csv"), "travel", 0, 0.0, 0.0, 1.0
    )
    assert isinstance(s_after, pp.BallProp) and s_after.binding is not None
    assert s_after.binding.channels == ("quat_w", "quat_qx", "quat_qy", "quat_qz")
    assert len(imported) == 3


def _register_2d_pose(win: MainWindow, tmp_path: Path, cam: str, name: str, x0: float) -> str:
    cache_dir = tmp_path / f"pose_{name}"
    cache_dir.mkdir(parents=True, exist_ok=True)
    t = np.arange(5, dtype=np.float64) * 0.05
    PyramidBuilder(cache_dir, "paw_x").build_and_save(t, np.full(5, x0, dtype=np.float64))
    PyramidBuilder(cache_dir, "paw_y").build_and_save(t, np.full(5, 80.0, dtype=np.float64))
    sid = str(tmp_path / f"{name}.csv")
    rx = MappedChannelReader(PyramidReader(cache_dir, "paw_x"), TimeMap(), sid)
    ry = MappedChannelReader(PyramidReader(cache_dir, "paw_y"), TimeMap(), sid)
    win._overlay_sources.setdefault(cam, {})[sid] = {"points": {"paw": (rx, ry)}}
    return sid


def test_operant_modes_roi_pose_selectors_and_edited_pose_interactions(
    qapp: QApplication, qtbot, tmp_path: Path
) -> None:
    """Verify dark beam-break & articulated modes, ROI/pose combos, and PointEdit awareness."""
    win = MainWindow()
    qtbot.addWidget(win)
    cam_path = _attach_video(win, tmp_path / "camA.mp4")
    win.roi_tool.apply_camera_rois(
        cam_path,
        (
            RectROI("arena_bg", "Box", 5.0, 5.0, 280.0, 200.0, role="arena"),
            RectROI("op_left", "Left Port", 20.0, 20.0, 30.0, 30.0, role="operant"),
            RectROI("op_right", "Right Lever", 150.0, 40.0, 35.0, 35.0, role="operant"),
        ),
        persist=False,
    )
    _register_2d_pose(win, tmp_path, cam_path, "pose_first", 25.0)
    sid_second = _register_2d_pose(win, tmp_path, cam_path, "pose_second", 60.0)
    win.point_edits.set(PointKey(sid_second, "paw", 2), (199.0, 211.0))
    pnp_cal = fit_camera_from_roi_3d(cam_path, (320, 240), _box_3d_anchors(), units="mm")
    win.roi_tool.apply_roi_calibration(cam_path, pnp_cal, persist=False)
    win.props_app.store.load([_make_wheel("WheelOp", cam_path, _make_cam("camA"))])

    controls = OpticalPropControls(win)
    controls.set_cameras([cam_path])
    modes = [controls.detector_combo.itemData(i) for i in range(controls.detector_combo.count())]
    assert ("led_or_beam", "beam_occlusion") in modes and ("articulated", "template") in modes
    controls.roi_combo.setCurrentIndex(controls.roi_combo.findData("op_right"))
    op_task, op_err = opp.build_operant_task(win, cam_path, "articulated", "template", controls)
    assert op_err == "" and op_task is not None and op_task.channel_prefix == "right_lever"
    assert op_task.bg_mask is not None and op_task.closed_template is not None

    controls.pose_combo.setCurrentIndex(controls.pose_combo.findData(sid_second))
    int_task, int_err = opp.build_interaction_task(win, "WheelOp", controls)
    assert int_err == "" and int_task is not None and int_task.camera_model is not None
    assert np.allclose(int_task.bodyparts["paw"][2], [199.0, 211.0])


def test_physical_pose_authority_isolation_and_1cam_prop_exports(
    qapp: QApplication, qtbot, tmp_path: Path
) -> None:
    """Ensure 2D ROI calibration stays camera-scoped, Arena doesn't leak, and 1-cam exports work."""
    win = MainWindow()
    qtbot.addWidget(win)
    cam_a = _attach_video(win, tmp_path / "camA.mp4")
    cam_b = _attach_video(win, tmp_path / "camB.mp4")
    hom = fit_planar_homography(cam_a, _box_3d_anchors()[:4], units="mm")
    win.roi_tool.apply_roi_calibration(cam_a, hom, persist=False)

    clicks = tuple(
        pp.StepClick("camA", 0, x, y)
        for x, y in ((10.0, 10.0), (210.0, 10.0), (210.0, 110.0), (10.0, 110.0))
    )
    arena_1cam = ArenaProp(
        name="BoxA", shape="open_field_box", units="mm", camera="camA", clicks=clicks
    )
    belt_1cam = _make_1cam_belt(
        "Belt1Cam", binding=pp.BeltBinding("belt.csv", "travel", 0, 0.0, 0.0, 1.0)
    )
    lp_m = pp.LadderPoint((pp.StepClick("camA", 0, 50.0, 50.0),))
    ball_1cam = pp.BallProp(
        name="Ball1Cam",
        units="mm",
        surface=pp.BallSurface((0.0, 0.0, 0.0), 40.0),
        visual_reference_frame=0,
        visual_frames=(pp.BallVisualFrame(0, (lp_m, lp_m, lp_m)),),
    )
    win.props_app.store.load([arena_1cam, belt_1cam, ball_1cam])

    choices_a = ppe.available_calibration_choices(win, "2d", cam_a)
    assert ("roi", cam_a) in [k for k, _ in choices_a]
    assert ("roi", cam_a) not in [k for k, _ in ppe.available_calibration_choices(win, "2d", cam_b)]
    assert ppe._resolve_authority(
        win, choices_a, ppe.PhysicalPoseSelection(calib_key=("roi", cam_a))
    ) == (hom, None)
    assert list(pte.prop_camera_map(win, arena_1cam)) == [cam_a]
    assert pte.available_prop_targets(win, belt_1cam) == ["3d", cam_a]
    items = pte.prop_export_items(win, has_manual_changes=True)
    by_src = {(it.source_id, it.kind): it for it in items}
    assert by_src[("Belt1Cam", "prop_tracking_3d")].selected is True
    assert by_src[("Ball1Cam", "prop_tracking_3d")].selected is True


def test_rig_paths_stability_and_session_prop_roundtrip(
    qapp: QApplication, qtbot, tmp_path: Path
) -> None:
    """Keep existing per-camera pose-3d folders and round-trip props + operant TTLs via .avv."""
    dir_a, dir_b = tmp_path / "cam_a_dir", tmp_path / "cam_b_dir"
    pose3d_a = dir_a / "pose-3d"
    pose3d_a.mkdir(parents=True)
    (pose3d_a / "wheel_prop.toml").write_text("version = 3\n", encoding="utf-8")
    rp = rig_paths.RigPathsContext(
        video_paths=lambda: [str(dir_a / "camA.mp4"), str(dir_b / "camB.mp4")],
        pose_sources={},
        overlays={},
        calibrated_videos=lambda: (),
        frame_index=lambda _i, _t: 0,
    )
    assert rig_paths.pose3d_dir(rp) == pose3d_a

    win = MainWindow()
    qtbot.addWidget(win)
    cam_old = _attach_video(win, dir_a / "camA.mp4")
    win.props_app.store.load(
        [_make_wheel("WheelSess", cam_old, _make_cam("camA"), bound=str(dir_a / "enc.csv"))]
    )
    ttl_csv = dir_a / "operant_ttl.csv"
    ttl_csv.write_text("time,lever_active\n0.0,0\n0.1,1\n0.2,0\n0.4,1\n", encoding="utf-8")
    win.analyzer_host.register_csv_triggers(
        ttl_csv, {"lever_active": TriggerKind.SPARSE_EVENTS.value}
    )
    st = ppe.physical_pose_state(win)
    st.active_source_id = str(dir_a / "pose.csv")
    st.live_result = object()  # type: ignore[assignment]

    roundtripped = SessionState.from_dict(session_controller.build_session_state(win).to_dict())
    assert "WheelSess" in roundtripped.props_snapshot
    assert roundtripped.live_physical_form_source == str(dir_a / "pose.csv")

    win2 = MainWindow()
    qtbot.addWidget(win2)
    cam_new = _attach_video(win2, dir_b / "camA.mp4")
    relink = {cam_old: cam_new, str(dir_a / "enc.csv"): str(dir_b / "enc.csv")}
    restore_session_prop_state(win2, roundtripped, relink)
    w_restored = win2.props_app.store.get("WheelSess")
    assert isinstance(w_restored, Wheel) and w_restored.binding is not None
    assert w_restored.binding.source_id == str(dir_b / "enc.csv")
    assert w_restored.context.cameras[0].source == cam_new
    assert str(ttl_csv) in win2._trigger_trains and str(ttl_csv) in win2._trigger_configs


def test_roi_dialog_wellgrid_polygon_seeding_and_multicam_undo(
    qapp: QApplication, qtbot, tmp_path: Path
) -> None:
    """Verify WellGrid ROI sync, Polygon vertex edits, frame-scaled seeding, and 3D PnP undo."""
    win = MainWindow()
    qtbot.addWidget(win)
    cam_a = _attach_video(win, tmp_path / "camA.mp4", width=640, height=320)
    cam_b = _attach_video(win, tmp_path / "camB.mp4", width=640, height=320)
    well = WellGridROI(
        "wg1", "Plate96", 8, 12, ((10.0, 10.0), (210.0, 10.0), (210.0, 150.0), (10.0, 150.0))
    )
    poly = PolygonROI("pg1", "ZoneTri", ((20.0, 20.0), (120.0, 20.0), (70.0, 100.0)))
    rect = RectROI("rc1", "WideRect", 0.0, 0.0, 320.0, 160.0)
    win.roi_tool.apply_camera_rois(cam_a, (well, poly, rect), persist=False)

    seeded = roi_calibration_helpers.seed_anchors_for(win, cam_a, "roi", "rc1")
    assert len(seeded) == 4 and seeded[2].world_xyz == (50.0, 25.0, 0.0)

    win.roi_tool.apply_roi_calibration(
        cam_a,
        fit_camera_from_roi_3d(cam_a, (640, 320), _box_3d_anchors(), units="mm"),
        persist=False,
    )
    win.roi_tool.apply_roi_calibration(
        cam_b,
        fit_camera_from_roi_3d(cam_b, (640, 320), _box_3d_anchors(), units="mm"),
        persist=False,
    )
    assert roi_calibration_helpers.apply_multi_camera_box_calibration(win)
    qtbot.waitUntil(lambda: not win._job_manager.jobs(), timeout=3000)
    assert win._calibration_state is not None and len(win._calibration_state.cameras) == 2
    win.document.undo(win._mutations)
    qtbot.waitUntil(lambda: not win._job_manager.jobs(), timeout=3000)
    assert win._calibration_state is None

    dlg = win.roi_tool.open_dialog()
    for i in range(dlg.roi_list.count()):
        if dlg.roi_list.item(i).data(0x0100) == "wg1":
            dlg.roi_list.setCurrentRow(i)
            break
    assert dlg.shape_combo.currentData() == "well_grid" and not dlg.grid_widget.isHidden()
    assert roi_handles.insert_polygon_vertex(win.roi_tool, cam_a, "pg1")
    assert len(win.roi_store.for_camera(cam_a)[1].vertices) == 4  # type: ignore[attr-defined]
    assert roi_handles.delete_polygon_vertex(win.roi_tool, cam_a, "pg1", 1)
    assert len(win.roi_store.for_camera(cam_a)[1].vertices) == 3  # type: ignore[attr-defined]
    assert roi_handles.hit_radius_image_px(win.roi_tool, cam_a) > 0.0


def test_changes_panel_lists_and_undoably_deletes_props_rois_and_mappings(
    qapp: QApplication, qtbot, tmp_path: Path
) -> None:
    """Verify Edits panel lists props, ROIs, and calibrations and batch-deletes undoably."""
    win = MainWindow()
    qtbot.addWidget(win)
    cam_a = _attach_video(win, tmp_path / "camA.mp4")
    win.props_app.store.load([_make_wheel("WheelEd", cam_a, _make_cam("camA"))])
    win.roi_tool.apply_camera_rois(cam_a, (RectROI("rc1", "Box", 0, 0, 50, 50),), persist=False)
    win.document.execute(
        SetPhysicalPoseMappingCommand("poseA.csv", None, ppe.PhysicalPoseSelection().to_dict()),
        win._mutations,
    )
    panel = win.changes_panel
    panel.refresh()
    assert {"Physical prop", "Arena ROI", "Calibration"} <= {r.kind for r in panel._all_rows}

    selected = [
        r for r in panel._all_rows if r.prop_name == "WheelEd" or r.phys_pose_source == "poseA.csv"
    ]
    assert changes_panel_props.delete_batch_with_props(win, win.annotation_store, selected)
    assert win.props_app.store.get("WheelEd") is None
    assert "poseA.csv" not in ppe.physical_pose_state(win).selections
    win.document.undo(win._mutations)
    assert win.props_app.store.get("WheelEd") is not None
    assert "poseA.csv" in ppe.physical_pose_state(win).selections
