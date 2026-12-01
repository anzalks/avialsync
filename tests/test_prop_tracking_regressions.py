"""Regression tests for D-256 prop-tracking timing, cache lifecycle, unplotted sensors, and UI."""

from __future__ import annotations

import csv
import dataclasses
from pathlib import Path

import numpy as np
import pytest
from PySide6.QtWidgets import QDialog

from avialsync.core import cache_store
from avialsync.core.cache import CACHE_DIR_ENV
from avialsync.core.physical_props import (
    BallBinding,
    BallProp,
    BallSurface,
    BallVisualFrame,
    BeltProp,
    BeltTrack,
    BeltVisualFrame,
    LadderPoint,
    StepClick,
    UnitQuaternion,
)
from avialsync.core.prop_context import PropCamera, PropContext
from avialsync.core.prop_tracking_export import evaluate_prop_3d, prop_3d_csv_path
from avialsync.core.pyramid import PyramidBuilder
from avialsync.core.timeline import TimeMap
from avialsync.core.wheel import EncoderBinding, Wheel, WheelFit, WheelSpec
from avialsync.engine.export_worker import ReaderReference
from avialsync.engine.prop_tracking_job import (
    PropTrackingJob,
    evaluate_prop_job_3d,
    run_prop_tracking_job,
)
from avialsync.ui.accessibility import unnamed_widgets
from avialsync.ui.controllers.calibration_controller import CalibrationState
from avialsync.ui.export_dialog import PROP_TRACKING_2D, PROP_TRACKING_3D
from avialsync.ui.main_window import MainWindow
from avialsync.ui.prop_tracking_dialog import (
    PropDialogEntry,
    PropTrackingDialog,
    open_prop_tracking_dialog,
)
from avialsync.ui.prop_tracking_export import (
    plot_derived_prop_channels,
    prop_export_items,
    prop_job_for,
)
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


def _stereo_point(world: tuple[float, float, float]) -> LadderPoint:
    point = LadderPoint()
    for idx, name in enumerate(("Front", "Left")):
        px, py = CAMERAS[name].project(np.asarray(world, dtype=np.float64))[0]
        point = point.with_click(StepClick(name, idx, float(px), float(py)))
    return point.resolved(CAMERAS)


def _wheel_for(video_path: str, *, name: str = "RunningWheel", with_encoder: bool = True) -> Wheel:
    binding = (
        EncoderBinding(source_id="encoder.csv", channel="angle_deg", reference_angle=0.0, sign=1.0)
        if with_encoder
        else None
    )
    return Wheel(
        spec=WheelSpec(name=name, bar_count=36, radius=100.0, units="mm"),
        frame=1,
        clicks=clicks_for([0, 1, 2]),
        fit=WheelFit(
            geometry=TRUTH,
            indices=(0, 1, 2),
            residuals=(),
            spacing_deg=(0.0, 0.0, 0.0),
            parallel_deg=(0.0, 0.0, 0.0),
        ),
        binding=binding,
        context=PropContext(
            cameras=(
                PropCamera.capture(video_path, CAMERAS["Front"]),
                PropCamera.capture("Left.mp4", CAMERAS["Left"]),
            ),
            reference_camera="Front",
            reference_time=0.1,
        ),
    )


def test_unplotted_sensor_binding_resolved_via_columns_intact(qtbot, tmp_path: Path) -> None:
    """Sensors with Show plot off (not in PlotPane) still resolve via columns_intact."""
    win = MainWindow()
    qtbot.addWidget(win)
    front_video = tmp_path / "Front.mp4"
    front_video.write_bytes(b"stub")
    win.video_grid._paths = [str(front_video)]
    win.video_grid.panes = [_StubPane()]  # type: ignore[list-item]
    win._video_frame_times[str(front_video)] = np.array([0.0, 0.1, 0.2, 0.3], dtype=np.float64)
    win._calibration_state = CalibrationState(
        path=tmp_path / "calibration.toml",
        cameras={str(front_video): CAMERAS["Front"]},
    )

    enc_cache = tmp_path / "unplotted_enc"
    enc_cache.mkdir()
    PyramidBuilder(enc_cache, "angle_deg").build_and_save(
        np.array([1.0, 1.1, 1.2, 1.3], dtype=np.float64),
        np.array([10.0, 20.0, 30.0, 40.0], dtype=np.float64),
    )
    enc_source = str(tmp_path / "encoder.csv")
    win._sensor_cache_dirs[enc_source] = enc_cache
    win._pending_sensor_mappings[enc_source] = (1.0, 0.0)
    assert win.plot_pane.reader_for(enc_cache, "angle_deg") is None

    wheel = Wheel(
        spec=WheelSpec(name="UnplottedWheel", bar_count=36, radius=100.0, units="mm"),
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
    win.props_app.store.set(wheel.name, wheel)

    items = prop_export_items(win, has_manual_changes=False)
    item_3d = next(it for it in items if it.kind == PROP_TRACKING_3D)
    job = prop_job_for(win, item_3d)
    assert job is not None and job.scalar_channel is not None
    ev = evaluate_prop_job_3d(job)
    np.testing.assert_allclose(
        ev.derived["unplottedwheel_turn_deg"], [0.0, 10.0, 20.0, 30.0], atol=1e-6
    )


def test_derived_channels_replot_over_mmap_sources_cache_and_prop_removal(
    qtbot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Re-plotting >8,192 mmap samples works on Windows, uses sources/, and cleans on remove."""
    cache_dir_root = tmp_path / "user_cache"
    monkeypatch.setenv(CACHE_DIR_ENV, str(cache_dir_root))

    win = MainWindow()
    qtbot.addWidget(win)
    trial_dir = tmp_path / "trial"
    trial_dir.mkdir()
    front_video = trial_dir / "Front.mp4"
    front_video.write_bytes(b"stub")
    frame_times = np.linspace(0.0, 99.99, 10_000, dtype=np.float64)
    win.video_grid._paths = [str(front_video)]
    win.video_grid.panes = [_StubPane()]  # type: ignore[list-item]
    win._video_frame_times[str(front_video)] = frame_times

    enc_cache = tmp_path / "mmap_enc"
    enc_cache.mkdir()
    PyramidBuilder(enc_cache, "angle_deg").build_and_save(frame_times, frame_times * 36.0)
    enc_src = str(trial_dir / "encoder.csv")
    win._sensor_cache_dirs[enc_src] = enc_cache

    wheel = Wheel(
        spec=WheelSpec(name="MmapWheel", bar_count=36, radius=100.0, units="mm"),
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
            source_id=enc_src, channel="angle_deg", reference_angle=0.0, sign=1.0
        ),
        context=PropContext(
            cameras=(PropCamera.capture(str(front_video), CAMERAS["Front"]),),
            reference_camera="Front",
            reference_time=0.0,
        ),
    )
    win.props_app.store.set(wheel.name, wheel)
    win.prop_tracking_selection.apply_snapshot({wheel.name: (("centre",), ("3d",), True)})

    assert plot_derived_prop_channels(win, wheel.name) is True
    qtbot.waitUntil(
        lambda: any(ch.reader.channel_id == "mmapwheel_turn_deg" for ch in win.plot_pane.channels),
        timeout=5000,
    )
    entries_1 = cache_store.list_entries(cache_dir_root)
    assert len(entries_1) == 1 and entries_1[0].directory.parent == cache_dir_root / "sources"
    assert len(cache_store.entries_under([trial_dir], cache_dir_root)) == 1
    first_dir = entries_1[0].directory

    assert plot_derived_prop_channels(win, wheel.name) is True
    qtbot.waitUntil(
        lambda: (
            win.props_app._derived_cache_dirs.get(wheel.name) not in (None, first_dir)
            and any(ch.reader.channel_id == "mmapwheel_turn_deg" for ch in win.plot_pane.channels)
        ),
        timeout=5000,
    )
    assert not (cache_dir_root / "derived_props").exists()

    win.props_app.remove_prop("wheel", wheel.name)
    assert all(not ch.reader.source_id.startswith("prop_derived:") for ch in win.plot_pane.channels)
    assert win.prop_tracking_selection.snapshot() == {}
    assert cache_store.remove_all(cache_dir_root).failed == []


def test_exact_timemap_out_of_coverage_nan_and_ulp_boundary_slack(tmp_path: Path) -> None:
    """Exact TimeMaps mask out-of-coverage samples to NaN while accepting 1-ULP boundary drift."""
    front_video = tmp_path / "Front.mp4"
    front_video.write_bytes(b"stub")
    raw_times = np.array([0.0, 0.1, 0.2, 0.3, 0.4, 0.5], dtype=np.float64)
    cam_tmap = TimeMap()
    epoch_base = 1_700_000_000.0
    cam_tmap.set_exact_mapping(
        epoch_base + np.array([0.1, 0.2, 0.3, 0.4], dtype=np.float64),
        np.array([0.1, 0.2, 0.3, 0.4], dtype=np.float64),
    )

    enc_cache = tmp_path / "exact_enc"
    enc_cache.mkdir()
    enc_t = epoch_base + np.array([0.1 + 2e-7, 0.2, 0.3 - 2e-7], dtype=np.float64)
    enc_v = np.array([10.0, 25.0, 40.0], dtype=np.float64)
    PyramidBuilder(enc_cache, "angle_deg").build_and_save(enc_t, enc_v)
    enc_ref = ReaderReference(
        cache_dir=enc_cache,
        channel_id="angle_deg",
        time_map=TimeMap(),
        source_id=str(tmp_path / "encoder.csv"),
    )

    wheel = _wheel_for(str(front_video), with_encoder=True)
    out_3d = prop_3d_csv_path(tmp_path, wheel.name)
    job = PropTrackingJob(
        target=out_3d,
        prop=wheel,
        selected_features=("bar_0_left",),
        include_derived=True,
        cameras_3d=CAMERAS,
        video=front_video,
        video_time_map=cam_tmap,
        frame_times=raw_times,
        scalar_channel=enc_ref,
        reference_master_time=epoch_base + 0.1,
    )
    ev = evaluate_prop_job_3d(job)
    assert np.isnan(ev.master_times[0]) and np.isnan(ev.master_times[5])
    np.testing.assert_allclose(ev.master_times[1:5], epoch_base + np.array([0.1, 0.2, 0.3, 0.4]))
    np.testing.assert_allclose(ev.derived["runningwheel_turn_deg"][1:4], [0.0, 15.0, 30.0])
    assert np.isnan(ev.derived["runningwheel_turn_deg"][0])
    assert np.isnan(ev.derived["runningwheel_turn_deg"][4])
    assert np.isnan(ev.derived["runningwheel_turn_deg"][5])

    run_prop_tracking_job(job)
    with open(out_3d, encoding="utf-8") as handle:
        rows = list(csv.reader(handle))[1:]
    assert rows[0][-1] == "" and rows[5][-1] == ""
    finite_ts = [float(r[-1]) for r in rows if r[-1] != ""]
    assert len(finite_ts) == len(set(finite_ts)) == 4


def test_secondary_camera_uses_reference_camera_frames_for_visual_props(tmp_path: Path) -> None:
    """Visual Belt/Ball and un-encoded Wheel match reference-camera exposure intervals."""
    front_video = tmp_path / "Front.mp4"
    side_video = tmp_path / "Side.mp4"
    front_video.write_bytes(b"stub")
    side_video.write_bytes(b"stub")

    front_times = np.array([0.0, 0.1, 0.2], dtype=np.float64)
    side_times = np.array([-0.05, 0.00, 0.05, 0.10, 0.15, 0.20, 0.25, 0.35], dtype=np.float64)
    ctx = PropContext(
        cameras=(
            PropCamera.capture(str(front_video), CAMERAS["Front"]),
            PropCamera.capture(str(side_video), CAMERAS["Left"]),
        ),
        reference_camera="Front",
        reference_time=0.1,
    )

    def _eval_on_side(prop, fid: str) -> list[int]:
        ev = evaluate_prop_job_3d(
            PropTrackingJob(
                target=tmp_path / "out_prop_2d.csv",
                prop=prop,
                selected_features=(fid,),
                include_derived=False,
                export_2d=True,
                camera=CAMERAS["Left"],
                camera_name="Side",
                cameras_3d=CAMERAS,
                video=side_video,
                frame_times=side_times,
                ref_video=front_video,
                ref_frame_times=front_times,
            )
        )
        return list(np.flatnonzero(np.all(np.isfinite(ev.features_xyz[fid]), axis=1)))

    vf1 = BeltVisualFrame(1, _stereo_point((15.0, 0.0, 50.0)))
    vis_belt = BeltProp(
        "VisBelt",
        BeltTrack(((0.0, 0.0, 50.0), (40.0, 0.0, 50.0)), closed=False),
        "mm",
        (1.0, 0.0, 0.0),
        visual_reference_frame=1,
        visual_frames=(vf1,),
        context=ctx,
    )
    assert _eval_on_side(vis_belt, "surface_mark") == [3, 4]

    unencoded_wheel = dataclasses.replace(
        _wheel_for(str(front_video), with_encoder=False), context=ctx
    )
    assert _eval_on_side(unencoded_wheel, "bar_0_left") == [3, 4]

    surf = BallSurface((0.0, 0.0, 50.0), 30.0)
    dirs = ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0))
    m1 = tuple(_stereo_point(surf.material_point(d, UnitQuaternion.identity())) for d in dirs)
    vis_ball = BallProp(
        "VisBall",
        surf,
        "mm",
        visual_reference_frame=1,
        visual_frames=(BallVisualFrame(1, (m1[0], m1[1], m1[2])),),
        context=ctx,
    )
    assert _eval_on_side(vis_ball, "landmark_0") == [3, 4]


def test_quaternion_hemisphere_continuity_and_unequal_channel_lengths(tmp_path: Path) -> None:
    """Antipodal sign flips stay hemisphere-continuous; unequal channel lengths slice safely."""
    surf = BallSurface((0.0, 0.0, 50.0), 40.0)
    ball = BallProp(
        name="Ball",
        surface=surf,
        units="mm",
        surface_marks=((0.0, 0.0, 1.0),),
        binding=BallBinding("imu.csv", ("qw", "qx", "qy", "qz"), 0, UnitQuaternion.identity()),
    )
    angles = np.radians([0.0, 15.0, 30.0, 45.0])
    raw_q = np.column_stack([np.cos(angles / 2.0), np.zeros(4), np.zeros(4), np.sin(angles / 2.0)])
    raw_q[1] *= -1.0
    raw_q[3] *= -1.0
    ev = evaluate_prop_3d(
        ball,
        np.arange(4, dtype=np.int64),
        np.array([0.0, 0.1, 0.2, 0.3]),
        quaternion_samples=raw_q,
        quaternion_reference=(1.0, 0.0, 0.0, 0.0),
    )
    assert np.all(ev.derived["ball_quat_w"] > 0.9)

    q_cache = tmp_path / "unequal_quat"
    q_cache.mkdir()
    t5 = np.array([0.0, 0.1, 0.2, 0.3, 0.4], dtype=np.float64)
    t3 = np.array([0.0, 0.1, 0.2], dtype=np.float64)
    PyramidBuilder(q_cache, "qw").build_and_save(t5, np.ones(5))
    PyramidBuilder(q_cache, "qx").build_and_save(t5, np.zeros(5))
    PyramidBuilder(q_cache, "qy").build_and_save(t5, np.zeros(5))
    PyramidBuilder(q_cache, "qz").build_and_save(t3, np.zeros(3))

    def _qref(ch: str) -> ReaderReference:
        return ReaderReference(
            cache_dir=q_cache, channel_id=ch, time_map=TimeMap(), source_id="imu.csv"
        )

    q_refs = (_qref("qw"), _qref("qx"), _qref("qy"), _qref("qz"))
    ev_short = evaluate_prop_job_3d(
        PropTrackingJob(
            target=tmp_path / "ball_prop_3d.csv",
            prop=ball,
            selected_features=("mark_0",),
            frame_times=t5,
            quaternion_channels=q_refs,
            reference_master_time=0.0,
        )
    )
    assert np.all(np.isfinite(ev_short.features_xyz["mark_0"][:3]))
    assert np.all(np.isnan(ev_short.features_xyz["mark_0"][3:]))


def test_slug_collisions_camera_stem_and_multi_prop_dialog(
    qtbot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Colliding prop slugs disambiguate, non-prefixed DLC uses camera stem, and dialog switches."""
    win = MainWindow()
    qtbot.addWidget(win)
    pose2d_dir = tmp_path / "pose-2d"
    pose2d_dir.mkdir()
    dlc_csv = pose2d_dir / "DLC_resnet50_trialShuffle1.csv"
    dlc_csv.write_text(
        "scorer,s,s,s\nbodyparts,p,p,p\ncoords,x,y,likelihood\n0,1,2,1\n", encoding="utf-8"
    )
    cam_video = tmp_path / "Front.mp4"
    cam_video.write_bytes(b"stub")
    win.video_grid._paths = [str(cam_video)]
    win.video_grid.panes = [_StubPane()]  # type: ignore[list-item]
    win._video_frame_times[str(cam_video)] = np.array([0.0], dtype=np.float64)
    win._overlay_sources[str(cam_video)] = {str(dlc_csv): {"points": {}}}
    win._calibration_state = CalibrationState(
        path=tmp_path / "calibration.toml",
        cameras={str(cam_video): CAMERAS["Front"]},
    )
    win.props_app.store.set(
        "Wheel-1", _wheel_for(str(cam_video), name="Wheel-1", with_encoder=False)
    )
    win.props_app.store.set(
        "Wheel 1", _wheel_for(str(cam_video), name="Wheel 1", with_encoder=False)
    )

    items = prop_export_items(win, has_manual_changes=False)
    targets_3d = [it.target for it in items if it.kind == PROP_TRACKING_3D]
    targets_2d = [it.target for it in items if it.kind == PROP_TRACKING_2D]
    assert len(targets_3d) == 2 and len(set(targets_3d)) == 2
    assert {p.name for p in targets_2d} == {
        "Front_wheel_1_prop_2d.csv",
        "Front_wheel_1_2_prop_2d.csv",
    }
    assert all(p.parent == pose2d_dir for p in targets_2d)

    entries = [
        PropDialogEntry("Wheel-1", "Wheel", (), (("3d", "3D CSV"),), ()),
        PropDialogEntry("Wheel 1", "Wheel", (), (("3d", "3D CSV"), (str(cam_video), "2D CSV")), ()),
    ]
    dlg = PropTrackingDialog(entries, {})
    qtbot.addWidget(dlg)
    dlg.show()
    assert unnamed_widgets(dlg) == []
    dlg._prop_combo.setCurrentIndex(1)
    assert unnamed_widgets(dlg) == []

    def _reject_exec(_self: PropTrackingDialog) -> int:
        return int(QDialog.DialogCode.Rejected)

    monkeypatch.setattr(PropTrackingDialog, "exec", _reject_exec)
    assert open_prop_tracking_dialog(win) is False
