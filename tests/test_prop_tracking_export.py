"""Tests for 3D/2D physical-prop CSV export, subset selection, derived channels, and re-import."""

from __future__ import annotations

import csv
import dataclasses
import math
from pathlib import Path

import numpy as np
import pytest

from avialsync.core.belt_rollers import BeltSideView, side_rollers
from avialsync.core.channel_reader import ChannelKey
from avialsync.core.commands import SetPropTrackingSelectionCommand
from avialsync.core.document import Document
from avialsync.core.physical_props import (
    BallBinding,
    BallProp,
    BallSurface,
    BeltBinding,
    BeltProp,
    BeltTrack,
    Ladder,
    LadderPoint,
    LadderStep,
    RungPattern,
    StepClick,
    UnitQuaternion,
)
from avialsync.core.prop_context import PropCamera, PropContext
from avialsync.core.prop_tracking_export import (
    evaluate_prop_3d,
    is_prop_tracking_csv_path,
    project_prop_to_camera,
    prop_2d_csv_path,
    prop_3d_csv_path,
    write_prop_2d_csv,
    write_prop_3d_csv,
)
from avialsync.core.prop_tracking_selection import (
    PropTrackingConfig,
    PropTrackingSelectionStore,
    derived_specs_for_prop,
    prop_features_for,
)
from avialsync.core.pyramid import PyramidBuilder
from avialsync.core.registry import LoaderRegistry
from avialsync.core.session import SessionState
from avialsync.core.timeline import TimeMap
from avialsync.core.wheel import EncoderBinding, Wheel, WheelFit, WheelSpec
from avialsync.engine.drop_worker import DropScanWorker
from avialsync.engine.export_worker import ReaderReference
from avialsync.engine.prop_tracking_job import PropTrackingJob, run_prop_tracking_job
from avialsync.loaders.aol_eks_loader import AOLEksLoader
from avialsync.loaders.tracking_loader import TrackingLoader
from avialsync.ui.accessibility import unnamed_widgets
from avialsync.ui.batch_import_dialog import BatchImportDialog
from avialsync.ui.controllers.calibration_controller import CalibrationState
from avialsync.ui.controllers.changes_export_controller import _job_for, available_exports
from avialsync.ui.export_dialog import PROP_TRACKING_2D, PROP_TRACKING_3D, ExportChangesDialog
from avialsync.ui.main_window import MainWindow
from avialsync.ui.prop_tracking_dialog import PropDialogEntry, PropTrackingDialog
from avialsync.ui.prop_tracking_export import plot_derived_prop_channels
from tests.wheel_fixture import CAMERAS, TRUTH, clicks_for


class _StubPane:
    def __init__(self, time_map: TimeMap | None = None) -> None:
        self.time_map = time_map if time_map is not None else TimeMap()
        self.paint_canvas = None
        self.surface = None

    def frame_record_at(self, _t: float) -> tuple[int, float]:
        return 0, 0.0

    def display_levels(self) -> None:
        return None

    def __getattr__(self, _name: str):
        return lambda *_a, **_kw: None


def _clicked_point(world: tuple[float, float, float]) -> LadderPoint:
    point = LadderPoint()
    for idx, name in enumerate(("Front", "Left")):
        px, py = CAMERAS[name].project(np.asarray(world, dtype=np.float64))[0]
        point = point.with_click(StepClick(name, idx, float(px), float(py)))
    return point.resolved(CAMERAS)


def _make_wheel(
    *, with_encoder: bool = True, video_path: str = "", name: str = "RunningWheel"
) -> Wheel:
    ctx = (
        PropContext(
            cameras=(PropCamera.capture(video_path, CAMERAS["Front"]),),
            reference_camera="Front",
            reference_time=0.0,
        )
        if video_path
        else PropContext()
    )
    binding = (
        EncoderBinding(source_id="encoder.csv", channel="angle_deg", reference_angle=10.0, sign=1.0)
        if with_encoder
        else None
    )
    return Wheel(
        spec=WheelSpec(name=name, bar_count=36, radius=100.0, units="mm"),
        frame=0,
        clicks=clicks_for([0, 1, 2]),
        fit=WheelFit(
            geometry=TRUTH,
            indices=(0, 1, 2),
            residuals=(),
            spacing_deg=(0.0, 0.0, 0.0),
            parallel_deg=(0.0, 0.0, 0.0),
        ),
        binding=binding,
        context=ctx,
    )


def test_wheel_3d_and_2d_evaluation_facing_likelihood_and_derived_channels(
    tmp_path: Path,
) -> None:
    wheel = _make_wheel()
    frames = np.arange(5, dtype=np.int64)
    times = np.array([0.0, 0.1, 0.2, 0.3, 0.4], dtype=np.float64)
    # 90 deg/s rotation starting from reference_angle=10.0 -> turns 0, 9, 18, 27, 36 deg
    encoder = np.array([10.0, 19.0, 28.0, 37.0, 46.0], dtype=np.float64)

    ev = evaluate_prop_3d(
        wheel,
        frames,
        times,
        selected_features=("centre", "bar_0_left", "bar_18_left"),
        include_derived=True,
        scalar_samples=encoder,
        scalar_reference=10.0,
    )
    assert tuple(ev.features_xyz) == ("centre", "bar_0_left", "bar_18_left")
    np.testing.assert_allclose(ev.derived["runningwheel_turn_deg"], [0.0, 9.0, 18.0, 27.0, 36.0])
    np.testing.assert_allclose(ev.derived["runningwheel_angular_velocity_deg_s"], 90.0)
    expected_rim_speed = math.radians(90.0) * 100.0
    np.testing.assert_allclose(ev.derived["runningwheel_rim_speed"], expected_rim_speed)

    # Project onto Front camera: top bar (bar 0 at turn=0) faces camera (likelihood=1.0),
    # bottom bar (bar 18 at turn=0, z=-100) faces away from camera (likelihood=0.0).
    proj = project_prop_to_camera(wheel, CAMERAS["Front"], ev, camera_name="Front")
    assert proj["bar_0_left"][0, 2] == pytest.approx(1.0)
    assert proj["bar_18_left"][0, 2] == pytest.approx(0.0)

    out_3d = prop_3d_csv_path(tmp_path, wheel.name)
    rep_3d = write_prop_3d_csv(out_3d, ev)
    assert rep_3d.rows == 5
    assert rep_3d.written_rows == 5
    assert is_prop_tracking_csv_path(out_3d)

    out_2d = prop_2d_csv_path(tmp_path / "Front_eks.csv", wheel.name)
    assert out_2d.name == "Front_runningwheel_prop_2d.csv"
    rep_2d = write_prop_2d_csv(out_2d, frames, proj)
    assert rep_2d.rows == 5
    assert is_prop_tracking_csv_path(out_2d)


def test_ladder_belt_and_ball_evaluation_and_subset_presets() -> None:
    # 1. Ladder with clicked steps + generated RungPattern rungs
    s0 = LadderStep(
        "s0",
        "Rung A",
        (_clicked_point((0.0, -20.0, 50.0)), _clicked_point((0.0, 20.0, 50.0))),
    )
    s1 = LadderStep(
        "s1",
        "Rung B",
        (_clicked_point((40.0, -20.0, 50.0)), _clicked_point((40.0, 20.0, 50.0))),
    )
    ladder = Ladder(
        "HorizontalLadder",
        (s0, s1),
        support="side_rails",
        pattern=RungPattern(first="s0", second="s1", count=3, between_endpoints=True),
    )
    l_specs = prop_features_for(ladder, CAMERAS)
    l_ids = [s.feature_id for s in l_specs]
    assert "rung_a_left" in l_ids
    assert "est_rung_2_left" in l_ids
    clicked_only = [s.feature_id for s in l_specs if s.clicked_reference]
    assert "rung_a_left" in clicked_only
    assert "est_rung_2_left" not in clicked_only
    assert derived_specs_for_prop(ladder) == ()

    frames = np.arange(4, dtype=np.int64)
    times = np.array([0.0, 0.5, 1.0, 1.5], dtype=np.float64)
    ev_ladder = evaluate_prop_3d(
        ladder, frames, times, cameras=CAMERAS, selected_features=clicked_only
    )
    assert set(ev_ladder.features_xyz) == set(clicked_only)
    np.testing.assert_allclose(ev_ladder.features_xyz["rung_a_left"][:, 2], 50.0)

    # 2. BeltProp (including 1-camera side_view 2D projection without 3D CameraModel)
    rollers = side_rollers(100.0, 10.0, 20.0)
    track = BeltTrack(tuple(rollers.point_at(s) for s in rollers.sample_distances()), True)
    side_view = BeltSideView(
        camera="Side",
        frame=0,
        pixels=((100.0, 200.0), (300.0, 200.0), (100.0, 180.0), (300.0, 180.0)),
    )
    belt = BeltProp(
        "Treadmill",
        track,
        "mm",
        (1.0, 0.0, 0.0),
        BeltBinding("enc.csv", "dist", 0, 0.0, 10.0, 1.0),
        surface_width=20.0,
        surface_normal=(0.0, 1.0, 0.0),
        rollers=rollers,
        side_view=side_view,
    )
    ev_belt = evaluate_prop_3d(
        belt,
        frames,
        times,
        scalar_samples=np.array([0.0, 5.0, 10.0, 15.0]),
        scalar_reference=0.0,
    )
    np.testing.assert_allclose(ev_belt.derived["treadmill_travel"], [0.0, 5.0, 10.0, 15.0])
    np.testing.assert_allclose(ev_belt.derived["treadmill_speed"], 10.0)
    proj_side = project_prop_to_camera(belt, None, ev_belt, camera_name="Side")
    assert np.all(np.isfinite(proj_side["surface_mark"][:, :2]))

    # 3. BallProp with quaternion orientation + angular speed
    ball = BallProp(
        name="StyrofoamBall",
        surface=BallSurface(centre=(0.0, 0.0, 50.0), radius=40.0),
        units="mm",
        surface_marks=((0.0, 0.0, 1.0),),
        binding=BallBinding(
            source_id="imu.csv",
            channels=("qw", "qx", "qy", "qz"),
            reference_frame=0,
            reference_orientation=UnitQuaternion(1.0, 0.0, 0.0, 0.0),
        ),
    )
    angles = np.radians([0.0, 10.0, 20.0, 30.0])
    quats = np.column_stack([np.cos(angles / 2.0), np.zeros(4), np.zeros(4), np.sin(angles / 2.0)])
    ev_ball = evaluate_prop_3d(
        ball,
        frames,
        times,
        quaternion_samples=quats,
        quaternion_reference=(1.0, 0.0, 0.0, 0.0),
    )
    assert "mark_0" in ev_ball.features_xyz
    np.testing.assert_allclose(
        ev_ball.derived["styrofoamball_angular_speed_deg_s"], 20.0, atol=1e-4
    )


def test_exported_3d_and_2d_prop_csvs_reimport_with_exact_frame_matching(
    qtbot, tmp_path: Path
) -> None:
    """Exported 3D and 2D prop CSVs open straight back in and match VFR + offset frames 1-to-1."""
    pose2d_dir = tmp_path / "pose-2d"
    pose3d_dir = tmp_path / "pose-3d"
    pose2d_dir.mkdir()
    pose3d_dir.mkdir()

    front_video = tmp_path / "Front.mp4"
    front_video.write_bytes(b"stub")
    # Non-uniform VFR camera timestamps + non-zero TTL sync offset (-2.5 s -> +2.5 s)
    vfr_raw_times = np.array([0.0, 0.031, 0.067, 0.098, 0.135, 0.171], dtype=np.float64)
    cam_tmap = TimeMap(offset=-2.5)
    expected_master_times = cam_tmap.to_master_array(vfr_raw_times)

    # Build encoder pyramid on master clock
    enc_cache = tmp_path / "enc_cache"
    enc_cache.mkdir()
    enc_t = np.linspace(2.4, 2.8, 41, dtype=np.float64)
    enc_v = 10.0 + (enc_t - 2.5) * 180.0
    PyramidBuilder(enc_cache, "angle_deg").build_and_save(enc_t, enc_v)
    enc_ref = ReaderReference(
        cache_dir=enc_cache,
        channel_id="angle_deg",
        time_map=TimeMap(),
        source_id=str(tmp_path / "encoder.csv"),
    )

    wheel = _make_wheel(with_encoder=True, video_path=str(front_video))
    out_3d = prop_3d_csv_path(pose3d_dir, wheel.name)
    out_2d = prop_2d_csv_path(pose2d_dir / "Front_eks.csv", wheel.name)

    run_prop_tracking_job(
        PropTrackingJob(
            target=out_3d,
            prop=wheel,
            selected_features=("centre", "bar_0_left"),
            include_derived=True,
            export_2d=False,
            cameras_3d=CAMERAS,
            video=front_video,
            video_time_map=cam_tmap,
            frame_times=vfr_raw_times,
            scalar_channel=enc_ref,
            reference_master_time=float(expected_master_times[0]),
        )
    )
    run_prop_tracking_job(
        PropTrackingJob(
            target=out_2d,
            prop=wheel,
            selected_features=("centre", "bar_0_left"),
            include_derived=False,
            export_2d=True,
            camera=CAMERAS["Front"],
            camera_name="Front",
            cameras_3d=CAMERAS,
            video=front_video,
            video_time_map=cam_tmap,
            frame_times=vfr_raw_times,
            scalar_channel=enc_ref,
            reference_master_time=float(expected_master_times[0]),
        )
    )

    # 1. Registry auto-detects both on direct open, while folder drops skip them
    reg = LoaderRegistry()
    assert reg.find_best_loader(out_3d) is AOLEksLoader
    assert reg.find_best_loader(out_2d) is TrackingLoader
    folder_scan = DropScanWorker([pose3d_dir], reg)._collect_drop_candidates(pose3d_dir)
    assert all(cand[0] != out_3d for cand in folder_scan)

    # 2. BatchImportDialog auto-assigns "3D pose" and "2D pose on Front.mp4"
    batch_dlg = BatchImportDialog(
        [(out_3d, AOLEksLoader, None), (out_2d, TrackingLoader, None)],
        video_paths=[str(front_video)],
        registry=reg,
    )
    qtbot.addWidget(batch_dlg)
    selections = {p: cfg for p, _ldr, cfg in batch_dlg.get_selections()}
    assert selections[out_3d]["role"] == "pose3d"
    assert selections[out_2d]["role"] == "overlay2d"
    assert selections[out_2d]["overlay_video"] == str(front_video)

    # 3. Re-import both straight into MainWindow and verify exact frame-by-frame timestamp match
    win = MainWindow()
    qtbot.addWidget(win)
    win.video_grid._paths = [str(front_video)]
    win.video_grid.panes = [_StubPane(cam_tmap)]  # type: ignore[list-item]
    win._video_frame_times[str(front_video)] = vfr_raw_times
    win._video_fps[str(front_video)] = 30.0

    win._route_import_candidate(out_3d, AOLEksLoader, selections[out_3d])
    win._route_import_candidate(out_2d, TrackingLoader, selections[out_2d])
    qtbot.waitUntil(
        lambda: (
            str(out_3d) in win._pose_3d_sources
            and str(out_2d) in win._overlay_sources.get(str(front_video), {})
        ),
        timeout=5000,
    )

    # 3D re-imported pose readers match expected_master_times 1-to-1 (0.0 ms error)
    pose3d_readers = win._pose_3d_sources[str(out_3d)]
    assert {r.channel_id for r in pose3d_readers} == {
        "centre_x",
        "centre_y",
        "centre_z",
        "bar_0_left_x",
        "bar_0_left_y",
        "bar_0_left_z",
    }
    r_3d = pose3d_readers[0]
    src_t_3d = np.asarray(r_3d.source_reader.mapped_columns()[0], dtype=np.float64)
    np.testing.assert_allclose(
        r_3d.time_map.to_master_array(src_t_3d), expected_master_times, atol=1e-9
    )

    # Ticking "Show plot" on the 3D prop CSV plots BOTH 3D points AND derived kinematic channels
    win._apply_tracking_visibility(str(out_3d), "plot", True)
    qtbot.waitUntil(
        lambda: (
            {
                ch.reader.channel_id
                for ch in win.plot_pane.channels
                if ch.reader.source_id == str(out_3d)
            }
            >= {
                "bar_0_left_x",
                "runningwheel_turn_deg",
                "runningwheel_angular_velocity_deg_s",
                "runningwheel_rim_speed",
            }
        ),
        timeout=3000,
    )

    # 2D re-imported overlay readers AND plotted channels lock onto Front.mp4's exact VFR timestamps
    entry_2d = win._overlay_sources[str(front_video)][str(out_2d)]
    rx_2d, _ry_2d = entry_2d["points"]["bar_0_left"]
    assert rx_2d.time_map.has_exact_mapping
    src_t_2d = np.asarray(rx_2d.source_reader.mapped_columns()[0], dtype=np.float64)
    np.testing.assert_allclose(
        rx_2d.time_map.to_master_array(src_t_2d), expected_master_times, atol=1e-9
    )

    win._apply_tracking_visibility(str(out_2d), "plot", True)
    qtbot.waitUntil(
        lambda: any(
            ch.reader.source_id == str(out_2d) and ch.reader.channel_id == "bar_0_left_x"
            for ch in win.plot_pane.channels
        ),
        timeout=3000,
    )
    plot_r_2d = next(
        ch.reader
        for ch in win.plot_pane.channels
        if ch.reader.source_id == str(out_2d) and ch.reader.channel_id == "bar_0_left_x"
    )
    assert plot_r_2d.time_map.has_exact_mapping
    np.testing.assert_allclose(
        plot_r_2d.time_map.to_master_array(src_t_2d), expected_master_times, atol=1e-9
    )


def test_prop_feature_dialog_inline_export_override_undo_session_and_live_plot(
    qtbot, tmp_path: Path
) -> None:
    """Dialog selection, Undo/Redo, SessionState round-trip, Export override, and live plot."""
    # 1. Headless store + Document Undo/Redo + SessionState round-trip
    store = PropTrackingSelectionStore()
    doc = Document()

    class _Target:
        def set_prop_tracking_selection(self, sel: dict) -> None:
            store.apply_snapshot(sel)

    wheel = _make_wheel()
    specs = prop_features_for(wheel)
    all_fids = [s.feature_id for s in specs]
    cfg = store.build_config(
        chosen_features=["centre", "bar_0_left"],
        all_features=all_fids,
        chosen_targets=["3d"],
        all_targets=["3d", "/data/Front.mp4"],
        include_derived=False,
    )
    after_snap = {wheel.name: (cfg.features, cfg.targets, cfg.include_derived)}
    cmd = SetPropTrackingSelectionCommand(before=store.snapshot(), after=after_snap)
    doc.execute(cmd, _Target())  # type: ignore[arg-type]
    assert store.selected_features(wheel.name, all_fids) == ("centre", "bar_0_left")
    assert store.selected_targets(wheel.name, ["3d", "/data/Front.mp4"]) == ("3d",)
    assert store.include_derived(wheel.name) is False

    state = SessionState(prop_tracking=store.to_dict())
    restored = SessionState.from_dict(state.to_dict())
    store2 = PropTrackingSelectionStore()
    store2.load(restored.prop_tracking)
    assert store2.snapshot() == store.snapshot()
    store2.relink({"/data/Front.mp4": "/moved/Front.mp4"})

    assert doc.undo(_Target()) is True  # type: ignore[arg-type]
    assert store.selected_features(wheel.name, all_fids) == tuple(all_fids)
    assert doc.redo(_Target()) is True  # type: ignore[arg-type]
    assert store.selected_features(wheel.name, all_fids) == ("centre", "bar_0_left")

    # 2. PropTrackingDialog accessibility + Clicked Reference Only preset
    entry = PropDialogEntry(
        name=wheel.name,
        kind_label="Wheel",
        features=specs,
        targets=(("3d", "3D CSV"), ("/data/Front.mp4", "2D CSV (Front.mp4)")),
        derived_specs=derived_specs_for_prop(wheel),
    )
    dlg = PropTrackingDialog([entry], {wheel.name: PropTrackingConfig()})
    qtbot.addWidget(dlg)
    dlg.show()
    assert unnamed_widgets(dlg) == []
    dlg._ref_btn.click()
    snap = dlg.build_snapshot()
    chosen_clicked = snap[wheel.name][0]
    assert chosen_clicked is not None
    assert "centre" in chosen_clicked
    assert "bar_0_left" in chosen_clicked
    assert "bar_3_left" not in chosen_clicked

    # 3. MainWindow ExportChangesDialog inline override + live derived-channel plot
    win = MainWindow()
    qtbot.addWidget(win)
    front_video = tmp_path / "Front.mp4"
    front_video.write_bytes(b"stub")
    win.video_grid._paths = [str(front_video)]
    win.video_grid.panes = [_StubPane()]  # type: ignore[list-item]
    win._video_frame_times[str(front_video)] = np.array([0.0, 0.05, 0.10, 0.15], dtype=np.float64)
    win._calibration_state = CalibrationState(
        path=tmp_path / "calibration.toml",
        cameras={str(front_video): CAMERAS["Front"]},
    )

    enc_cache = tmp_path / "live_enc"
    enc_cache.mkdir()
    PyramidBuilder(enc_cache, "angle_deg").build_and_save(
        np.array([0.0, 0.05, 0.10, 0.15]),
        np.array([10.0, 15.0, 20.0, 25.0]),
    )
    enc_source = str(tmp_path / "encoder.csv")
    win._sensor_cache_dirs[enc_source] = enc_cache
    win.plot_pane.load_channels(enc_cache, ["angle_deg"], 0.0, 0.0, source_id=enc_source)

    live_wheel = Wheel(
        spec=WheelSpec(name="LiveWheel", bar_count=36, radius=100.0, units="mm"),
        frame=0,
        clicks=clicks_for([0, 1, 2]),
        fit=WheelFit(
            geometry=TRUTH,
            indices=(0, 1, 2),
            residuals=(),
            spacing_deg=(0.0, 0.0, 0.0),
            parallel_deg=(0.0, 0.0, 0.0),
        ),
        binding=EncoderBinding(
            source_id=enc_source, channel="angle_deg", reference_angle=10.0, sign=1.0
        ),
        context=PropContext(
            cameras=(PropCamera.capture(str(front_video), CAMERAS["Front"]),),
            reference_camera="Front",
            reference_time=0.0,
        ),
    )
    win.props_app.store.set(live_wheel.name, live_wheel)

    items = available_exports(win)
    prop_kinds = {it.kind for it in items}
    assert PROP_TRACKING_3D in prop_kinds
    assert PROP_TRACKING_2D in prop_kinds

    # Inline picker inside ExportChangesDialog overrides exported columns immediately
    def _inline_override(_dlg: ExportChangesDialog) -> list:
        override_cfg = win.prop_tracking_selection.build_config(
            chosen_features=["centre"],
            all_features=[s.feature_id for s in prop_features_for(live_wheel)],
            chosen_targets=["3d"],
            all_targets=["3d", str(front_video)],
            include_derived=True,
        )
        win.prop_tracking_selection.apply_snapshot(
            {
                live_wheel.name: (
                    override_cfg.features,
                    override_cfg.targets,
                    override_cfg.include_derived,
                )
            }
        )
        return available_exports(win)

    exp_dlg = ExportChangesDialog(items, win, on_pick_prop_features=_inline_override)
    qtbot.addWidget(exp_dlg)
    assert exp_dlg._pick_props_button is not None
    exp_dlg._pick_props_button.click()
    chosen_after = exp_dlg.selected_items()
    assert [it.kind for it in chosen_after] == [PROP_TRACKING_3D]
    job_3d = _job_for(win, chosen_after[0])
    assert isinstance(job_3d, PropTrackingJob)
    assert job_3d.selected_features == ("centre",)
    out_csv = tmp_path / "livewheel_prop_3d.csv"
    run_prop_tracking_job(PropTrackingJob(**{**job_3d.__dict__, "target": out_csv}))
    with open(out_csv, encoding="utf-8") as handle:
        header = next(csv.reader(handle))
    assert header == [
        "fnum",
        "centre_x",
        "centre_y",
        "centre_z",
        "livewheel_turn_deg",
        "livewheel_angular_velocity_deg_s",
        "livewheel_rim_speed",
        "time_s",
    ]

    # Live derived-channel plotting adds pyramid channels directly to PlotPane
    assert plot_derived_prop_channels(win, live_wheel.name) is True
    qtbot.waitUntil(
        lambda: any(ch.reader.channel_id == "livewheel_turn_deg" for ch in win.plot_pane.channels),
        timeout=5000,
    )
    win.plot_pane.wait_for_pending_rows()

    derived_sid = f"prop_derived:{live_wheel.name}"
    turn_key = ChannelKey(derived_sid, "livewheel_turn_deg")
    rim_key = ChannelKey(derived_sid, "livewheel_rim_speed")

    # Closing a plotted derived row records SetChannelVisibleCommand so Undo/Redo works
    win.plot_pane.set_channel_pinned(rim_key, True)
    win.plot_pane.hide_channel_row(turn_key)
    assert win.plot_pane.is_channel_visible(turn_key) is False
    win._undo_actions.undo_action.trigger()
    assert win.plot_pane.is_channel_visible(turn_key) is True
    win._undo_actions.redo_action.trigger()
    assert win.plot_pane.is_channel_visible(turn_key) is False

    # Flipping wheel encoder sign refreshes plotted derived channels quietly, keeping vis & pins
    initial_cdir = win.props_app._derived_cache_dirs[live_wheel.name]
    flipped_wheel = dataclasses.replace(
        live_wheel,
        binding=dataclasses.replace(live_wheel.binding, sign=-1.0),  # type: ignore[arg-type]
    )
    win.props_app.store.set(flipped_wheel.name, flipped_wheel)
    qtbot.waitUntil(
        lambda: win.props_app._derived_cache_dirs.get(live_wheel.name) not in (None, initial_cdir),
        timeout=5000,
    )
    win.plot_pane.wait_for_pending_rows()
    turn_row = next(ch for ch in win.plot_pane.channels if ch.reader.key == turn_key)
    rim_row = next(ch for ch in win.plot_pane.channels if ch.reader.key == rim_key)
    assert turn_row.visible is False
    assert rim_row.pinned is True
    sample_end = turn_row.reader.available_sample_at(0.15)
    assert sample_end is not None and sample_end[1] < 0.0

    # Changing the bound sensor's offset also refreshes plotted derived channels automatically
    second_cdir = win.props_app._derived_cache_dirs[live_wheel.name]
    win._on_sensor_mapping_changed(enc_source, 0.05, 0.0)
    qtbot.waitUntil(
        lambda: win.props_app._derived_cache_dirs.get(live_wheel.name) not in (None, second_cdir),
        timeout=5000,
    )
    win.plot_pane.wait_for_pending_rows()
