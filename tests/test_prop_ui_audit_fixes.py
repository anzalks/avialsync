"""Regression tests for physical-prop UI, click-mode, calibration, overlay, and undo fixes."""

from __future__ import annotations

import dataclasses
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QImage
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from avialsync.core.belt_rollers import BeltSideView, side_rollers
from avialsync.core.calibration import Calibration, write_calibration
from avialsync.core.channel_reader import MappedChannelReader
from avialsync.core.physical_props import (
    BallProp,
    BallSurface,
    BeltBinding,
    BeltProp,
    BeltTrack,
    Ladder,
    LadderPoint,
    LadderStep,
    MotionCheck,
    StepClick,
)
from avialsync.core.pyramid import PyramidBuilder, PyramidReader
from avialsync.core.rotary_calibration import RotaryObservation
from avialsync.core.timeline import TimeMap
from avialsync.core.wheel import EncoderBinding, Wheel, WheelCheck, WheelSpec, project_bars
from avialsync.core.wheel_fit import fit_wheel
from avialsync.ui import prop_context, prop_motion, recovery, source_records
from avialsync.ui.controllers import (
    calibration_controller,
    wheel_controller,
    wheel_display,
    wheel_rotation,
)
from avialsync.ui.main_window import MainWindow
from avialsync.ui.overlay_registry import layer_for
from avialsync.ui.pose_overlay_extras import epipolar_guides_for
from avialsync.ui.prop_tracking_channels import pose_3d_clock
from avialsync.ui.prop_tracking_export import (
    available_prop_targets,
    derived_specs_for_window,
    prop_camera_map,
)
from avialsync.ui.video_pane import VideoPane
from tests.wheel_fixture import CAMERAS, TRUTH, clicks_for
from tests.wheel_window import FRAME, VIDEOS, build_window, place, start_placing


@pytest.fixture(autouse=True)
def isolated_recovery_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    target = tmp_path / "appdata"
    target.mkdir()
    monkeypatch.setattr(recovery, "recovery_dir", lambda: target)
    return target


def _attach_stub_videos(
    win: MainWindow,
    tmp_path: Path,
    names: tuple[str, ...] = ("Front", "Left", "Right"),
    *,
    frame_offsets: tuple[int, ...] = (0, 0, 0),
) -> list[str]:
    times = np.arange(60, dtype=np.float64) / 30.0
    paths: list[str] = []
    for name, f_off in zip(names, frame_offsets, strict=False):
        path = str(tmp_path / f"{name}.mp4")
        pane = win.video_grid.add_pane(path)
        pane_times = times[f_off:] - float(times[f_off])
        pane.set_frame_times(pane_times)
        pane.time_map = TimeMap()
        win._video_frame_times[path] = pane_times
        paths.append(path)
    win.clock.set_bounds(0.0, float(times[-1]))
    return paths


def test_video_only_calibration_autoload_acquire_and_disabled_tooltips(
    qapp: QApplication, qtbot, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(VideoPane, "open", lambda _self, _path: None)
    win = MainWindow()
    qtbot.addWidget(win)
    panel = win.props_app.panel
    assert panel is not None

    # Empty workspace: exact clarified disabled tooltips on Add and Save.
    assert not panel.create_button.isEnabled()
    assert (
        panel.create_button.toolTip()
        == "Open a camera video or 3D tracking recording before adding a prop."
    )
    assert not panel.records.save_button.isEnabled()
    assert (
        panel.records.save_button.toolTip()
        == "Open a camera video or 3D tracking recording before saving a prop."
    )

    # Adding then removing a 3D pose source refreshes create availability immediately.
    pose_path = str(tmp_path / "pose-3d" / "tracks.csv")
    win._pose_3d_sources[pose_path] = []
    win.props_app._update_create_availability()
    assert panel.create_button.isEnabled()
    win._pose_3d_sources.pop(pose_path, None)
    source_records.cleanup_removed_sensor(win, pose_path)
    assert not panel.create_button.isEnabled()

    # Video-only session with 2 open cameras and no calibration yet shows Choose Calibration…
    # and triggers acquire_calibration on 3D belt corner clicking.
    _attach_stub_videos(win, tmp_path, ("Front", "Left"))
    win.props_app.show("belt")
    assert win._calibration_state is None
    assert not panel.calibrate_button.isHidden()

    acquired_calls: list[str] = []
    monkeypatch.setattr(
        calibration_controller,
        "acquire_calibration",
        lambda _w, _ready, _cancel: acquired_calls.append("called") or _cancel(),
    )
    win.props_app.start_belt_placement("rollers")
    assert acquired_calls == ["called"]

    # When pose-3d/calibration.toml exists on disk, Props auto-loads it on a video-only session.
    win2 = MainWindow()
    qtbot.addWidget(win2)
    pose3d = tmp_path / "vid_only" / "pose-3d"
    pose3d.mkdir(parents=True)
    write_calibration(pose3d / "calibration.toml", Calibration(cameras=tuple(CAMERAS.values())))
    _attach_stub_videos(win2, tmp_path / "vid_only", ("Front", "Left"))
    win2.props_app.show("belt")
    assert win2._calibration_state is not None
    assert len(win2._calibration_state.cameras) == 2
    assert win2.props_app.panel is not None and win2.props_app.panel.calibrate_button.isHidden()
    win2.close()
    win.close()


def test_third_camera_opened_later_and_explicit_calibration_project_existing_props(
    qapp: QApplication, qtbot, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(VideoPane, "open", lambda _self, _path: None)
    pose3d = tmp_path / "pose-3d"
    pose3d.mkdir()
    write_calibration(pose3d / "calibration.toml", Calibration(cameras=tuple(CAMERAS.values())))

    win = MainWindow()
    qtbot.addWidget(win)
    front_path, left_path = _attach_stub_videos(win, tmp_path, ("Front", "Left"))
    win.props_app.show("ladder")
    assert win._calibration_state is not None and len(win._calibration_state.cameras) == 2

    world = np.asarray((0.0, 0.0, 70.0))
    clicks = tuple(
        StepClick(cam, 0, *map(float, CAMERAS[cam].project(world)[0])) for cam in ("Front", "Left")
    )
    ctx_two = prop_context.capture(win, 0)
    assert {c.name for c in ctx_two.cameras} == {"Front", "Left"}
    ladder = Ladder(
        "walkway",
        (LadderStep("s1", "Step 1", (LadderPoint(clicks).resolved(CAMERAS),)),),
        context=ctx_two,
    )
    wheel = Wheel(
        WheelSpec("wheel", 36),
        0,
        clicks_for([0, 1]),
        fit_wheel(WheelSpec("wheel", 36), clicks_for([0, 1]), CAMERAS),
        context=ctx_two,
    )
    win.props_app.store.set(ladder.name, ladder)
    win.props_app.store.set(wheel.name, wheel)

    # Opening the 3rd calibrated camera AFTER props were saved immediately projects onto Right!
    right_path = _attach_stub_videos(win, tmp_path, ("Right",))[0]
    calibration_controller.calibration_quietly(win)
    assert right_path in win._calibration_state.cameras
    assert "Right" in prop_context.models(win, ladder)
    assert prop_context.camera_for(ladder, right_path, win) is not None
    right_ladder_drawings = win.props_app.camera_drawing(right_path, 0.0)
    assert right_ladder_drawings and right_ladder_drawings[0][1][0] is not None
    right_wheel_drawing = wheel_display.pane_drawing(win, right_path, 0.0)
    assert right_wheel_drawing is not None and len(right_wheel_drawing.bars) > 3

    # Explicitly imported/updated calibration overrides stale saved camera projections.
    shifted_front = dataclasses.replace(
        CAMERAS["Front"],
        translation=CAMERAS["Front"].translation + np.array([5.0, 0.0, 0.0]),
    )
    win._calibration_state = calibration_controller.CalibrationState(
        path=pose3d / "updated.toml",
        cameras={
            front_path: shifted_front,
            left_path: CAMERAS["Left"],
            right_path: CAMERAS["Right"],
        },
        explicit=True,
    )
    assert prop_context.camera_for(ladder, front_path, win) is shifted_front
    assert prop_context.models(win, ladder)["Front"] is shifted_front

    # bind_belt captures PropContext when empty and records reference_time for the bound frame.
    sensor_cache = tmp_path / "belt_cache"
    sensor_cache.mkdir()
    PyramidBuilder(sensor_cache, "dist").build_and_save(
        np.linspace(0.0, 1.0, 31), np.linspace(0.0, 30.0, 31)
    )
    win._sensor_cache_dirs["enc"] = sensor_cache
    win.plot_pane.load_channels(sensor_cache, ["dist"], 0.0, 0.0, source_id="enc")
    bare_belt = BeltProp(
        "bare_belt",
        BeltTrack(((0.0, 0.0, 70.0), (20.0, 0.0, 70.0))),
        travel_direction=(1.0, 0.0, 0.0),
    )
    win.props_app.store.set(bare_belt.name, bare_belt)
    win.clock.seek(5.0 / 30.0)
    panel = win.props_app.panel
    assert panel is not None
    panel.select_prop("bare_belt", "belt")
    win.props_app._refresh_motion_channels()
    panel.select_channel(panel.belt_channel, ("enc", "dist"))
    win.props_app.bind_belt()
    bound_belt = win.props_app.store.get("bare_belt")
    assert isinstance(bound_belt, BeltProp) and bound_belt.context.cameras
    assert bound_belt.context.reference_time == pytest.approx(5.0 / 30.0)
    win.close()


def test_live_timemap_resampling_for_wheel_and_belt_motion_calibration(
    qapp: QApplication, qtbot, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(VideoPane, "open", lambda _self, _path: None)
    win = MainWindow()
    qtbot.addWidget(win)
    monkeypatch.setattr(
        win,
        "_run_job",
        lambda w, label="", configure=None, **_kw: (
            configure(SimpleNamespace(quit=lambda: None)) if configure else None,
            w.run(),
        ),
    )
    front, left, right = _attach_stub_videos(win, tmp_path)
    win._calibration_state = calibration_controller.CalibrationState(
        path=tmp_path / "calibration.toml",
        cameras={front: CAMERAS["Front"], left: CAMERAS["Left"], right: CAMERAS["Right"]},
    )

    # Sensor reads 90 * t_source deg. Initially TimeMap offset = 0.0; later shifted by +0.2 s!
    enc_cache = tmp_path / "enc"
    enc_cache.mkdir()
    src_t = np.linspace(0.0, 3.0, 301, dtype=np.float64)
    PyramidBuilder(enc_cache, "angle").build_and_save(src_t, src_t * 90.0)
    enc_sid = str(tmp_path / "encoder.csv")
    win._sensor_cache_dirs[enc_sid] = enc_cache
    win.plot_pane.load_channels(enc_cache, ["angle"], 0.0, 0.0, source_id=enc_sid)

    spec = WheelSpec("wheel", 36)
    ctx = prop_context.capture(win, 0)
    # Record 4 rotary observations under initial offset=0.0, while true offset=+0.2 s.
    # (i.e. true wheel turn since frame 0 is 90 * (frame / 30.0) with gain=1.0).
    obs_frames = (3, 6, 9, 12)
    stale_obs = tuple(
        RotaryObservation(
            reading=0.0, angle_degrees=(90.0 * (f / 30.0)) % spec.pitch, evidence_index=f
        )
        for f in obs_frames
    )
    # Also record 2 stale reversed-sign checks with old wrong encoder_angle=0.0.
    stale_checks: list[WheelCheck] = []
    for f in (6, 15):
        true_turn = -90.0 * (f / 30.0)
        px, in_front, facing = project_bars(TRUTH, TRUTH.bar_ends(true_turn), CAMERAS["Front"])
        idx = next(i for i in range(len(px)) if in_front[i] and facing[i])
        stale_checks.append(WheelCheck(f, 0.0, "Front", float(px[idx, 0, 0]), float(px[idx, 0, 1])))

    wheel = Wheel(
        spec,
        0,
        clicks_for([0, 1]),
        fit_wheel(spec, clicks_for([0, 1]), CAMERAS),
        binding=EncoderBinding(
            enc_sid,
            "angle",
            reference_angle=0.0,
            checks=tuple(stale_checks),
            rotation_observations=stale_obs,
        ),
        context=ctx,
    )
    win.props_app.store.set(wheel.name, wheel)

    # Shift encoder TimeMap offset to +0.2 s: reference becomes 18.0, frame f becomes 18 + 3*f.
    win.plot_pane.set_source_mapping(enc_cache, 0.2, 0.0)
    settled, _res = prop_motion.settle_wheel_binding_on_live_timemap(
        win,
        wheel.geometry,
        wheel.binding,
        CAMERAS,
        wheel=wheel,  # type: ignore[arg-type]
    )
    assert settled.sign == -1.0 and settled.measured is True

    wheel_rotation.fit(win, wheel.name)
    proposal = win.wheel_state.motion_proposals.get(wheel.name)
    assert proposal is not None
    assert proposal.motion_model.gain == pytest.approx(1.0, rel=1e-2)
    assert (proposal.rms_degrees or 0.0) < 1e-3

    # Belt live TimeMap resampling: stale source_values=(0.0,) re-sample on live TimeMap!
    belt_checks: list[MotionCheck] = []
    for f in (3, 6, 9):
        dist = 2.0 + 0.1 * (90.0 * (f / 30.0))
        xy = CAMERAS["Front"].project(np.asarray((dist, 0.0, 70.0)))[0]
        belt_checks.append(MotionCheck(f, "Front", float(xy[0]), float(xy[1]), 1.0, (0.0,)))
    belt = BeltProp(
        "belt",
        BeltTrack(((0.0, 0.0, 70.0), (50.0, 0.0, 70.0)), closed=False),
        travel_direction=(1.0, 0.0, 0.0),
        binding=BeltBinding(enc_sid, "angle", 0, 0.0, 1.5, 0.09, tuple(belt_checks)),
        context=ctx,
    )
    win.props_app.store.set(belt.name, belt)
    win.props_app.fit_motion("belt", belt.name)
    belt_prop = win.props_app._motion_proposals.get(belt.name)
    assert belt_prop is not None
    assert (belt_prop.rms_px or 0.0) < 1e-2
    win.close()


def test_cross_camera_check_click_uses_reference_camera_frame_counter(
    qapp: QApplication, qtbot, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(VideoPane, "open", lambda _self, _path: None)
    win = MainWindow()
    qtbot.addWidget(win)
    front_path, left_path = _attach_stub_videos(win, tmp_path, ("Front", "Left"))
    # Give Left a +0.5 s offset so at master t=0.0, Front is at frame 0 while Left is at frame 15!
    win.video_grid.panes[1].time_map = TimeMap(offset=0.5)
    win._calibration_state = calibration_controller.CalibrationState(
        path=tmp_path / "calibration.toml",
        cameras={front_path: CAMERAS["Front"], left_path: CAMERAS["Left"]},
    )
    enc_cache = tmp_path / "enc2"
    enc_cache.mkdir()
    t_arr = np.linspace(-1.0, 2.0, 301)
    PyramidBuilder(enc_cache, "dist").build_and_save(t_arr, 10.0 * t_arr + 20.0)
    win._sensor_cache_dirs["s"] = enc_cache
    win.plot_pane.channels.append(
        SimpleNamespace(
            reader=MappedChannelReader(PyramidReader(enc_cache, "dist"), TimeMap(), "s")
        )
    )
    ctx = prop_context.capture(win, 0)
    belt = BeltProp(
        "belt",
        BeltTrack(((0.0, 0.0, 70.0), (40.0, 0.0, 70.0)), closed=False),
        travel_direction=(1.0, 0.0, 0.0),
        binding=BeltBinding("s", "dist", 0, 20.0, 0.0, 1.0),
        context=ctx,
    )
    # At master t=0.0, Front is at reference_frame=0 (even though Left is at frame 15): refused.
    win.clock.seek(0.0)
    assert prop_motion.check_click(win, belt, left_path, 100.0, 100.0) is None

    # At master t=6/30, Front is at frame 6 while Left is at frame 21: MotionCheck.frame == 6.
    win.clock.seek(6.0 / 30.0)
    xy = CAMERAS["Left"].project(np.asarray((2.0, 0.0, 70.0)))[0]
    chk = prop_motion.check_click(win, belt, left_path, float(xy[0]), float(xy[1]))
    assert chk is not None
    assert chk.frame == 6
    assert chk.camera == "Left"
    assert chk.residual_px == pytest.approx(0.0, abs=1e-5)
    win.close()


def test_click_modes_pan_restore_fix_tracker_escape_undo_and_epipolar_guides(
    qapp: QApplication, qtbot, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(VideoPane, "open", lambda _self, _path: None)
    win = MainWindow()
    qtbot.addWidget(win)
    monkeypatch.setattr(
        win,
        "_run_job",
        lambda w, label="", configure=None, **_kw: (
            configure(SimpleNamespace(quit=lambda: None)) if configure else None,
            w.run(),
        ),
    )
    front, left, right = _attach_stub_videos(win, tmp_path)
    win._calibration_state = calibration_controller.CalibrationState(
        path=tmp_path / "calibration.toml",
        cameras={front: CAMERAS["Front"], left: CAMERAS["Left"], right: CAMERAS["Right"]},
    )
    win.show()

    # 1. Wheel placement + 1-camera click -> epipolar guide in sibling cameras + Pan ON/OFF restore!
    start_placing(win, monkeypatch)
    assert win.video_grid._marker_place_mode is True
    _, x0, y0 = clicks_for([0])[0].views[0]
    assert wheel_controller.on_clicked(win, front, x0, y0)
    assert epipolar_guides_for(win, left, 0.0)

    win._act_pan_videos.setChecked(True)
    assert win.video_grid.pan_mode is True
    assert win.video_grid._marker_place_mode is False
    win._act_pan_videos.setChecked(False)
    assert win.video_grid.pan_mode is False
    assert win.video_grid._marker_place_mode is True

    # Escape cancels active wheel placement cleanly.
    QTest.keyClick(win, Qt.Key.Key_Escape)
    assert win.wheel_state.placement is None
    assert win.video_grid._marker_place_mode is False

    # 2. Ladder StepDraft: Undo click, Previous point, 3rd-camera preview, Epipolar, Fix Tracker!
    panel = win.props_app.panel
    assert panel is not None
    win.props_app.show("ladder")
    panel.name.setText("lad")
    panel.create_button.click()
    panel.add_rung.click()
    assert win.props_app.draft is not None
    assert not panel.previous_point.isEnabled()
    assert not panel.undo_click.isEnabled()

    world_pt = np.asarray((0.0, -10.0, 70.0))
    fx, fy = CAMERAS["Front"].project(world_pt)[0]
    lx, ly = CAMERAS["Left"].project(world_pt)[0]
    win._on_marker_clicked(front, float(fx), float(fy))
    assert panel.undo_click.isEnabled()
    assert epipolar_guides_for(win, left, 0.0)

    win._on_marker_clicked(left, float(lx), float(ly))
    # Unclicked 3rd camera previews the solved 3D draft point as a dashed mark!
    right_preview = win.props_app.camera_drawing(right, 0.0)
    assert right_preview and right_preview[0][1][0] is not None and not right_preview[0][1][0][2]

    panel.next_point.click()
    assert win.props_app.draft.active == 1
    assert panel.previous_point.isEnabled()
    panel.previous_point.click()
    assert win.props_app.draft.active == 0

    panel.undo_click.click()
    assert win.props_app.draft.points[0].xyz is None
    assert len(win.props_app.draft.points[0].clicks) == 1

    # Turning Fix Tracker ON cancels PropsApp draft; starting step unchecks Fix Tracker!
    win._overlay_sources[front] = {"pose.csv": {"points": {}}}
    win._refresh_action_availability()
    win._act_fix_tracker.setChecked(True)
    assert win.props_app.draft is None
    panel.add_point.click()
    assert not win._act_fix_tracker.isChecked()
    assert win.props_app.draft is not None

    # Escape cancels active PropsApp draft too!
    QTest.keyClick(win, Qt.Key.Key_Escape)
    assert win.props_app.draft is None

    # 3. Internal PropsApp mode transitions: start_check clears visual_tracking cleanly.
    belt = BeltProp(
        "b_mode",
        BeltTrack(((0.0, 0.0, 70.0), (20.0, 0.0, 70.0))),
        travel_direction=(1.0, 0.0, 0.0),
        binding=BeltBinding("s", "d", 0, 0.0, 0.0, 1.0),
        context=prop_context.capture(win, 0),
    )
    win.props_app.store.set(belt.name, belt)
    win.props_app.visual_tracking = ("belt", belt.name)
    win.props_app.start_check("belt", belt.name)
    assert win.props_app.visual_tracking is None
    assert win.props_app.checking == belt.name

    # Switching prop kind clears active PropsApp click mode.
    panel.kind.setCurrentIndex(panel.kind.findData("ball"))
    assert win.props_app.checking is None
    win.close()


def test_status_visibility_overflow_tooltips_3d_overlays_wheel_cue_and_off_cursor(
    qapp: QApplication, qtbot, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    frame = {"now": FRAME, "t": 0.0}
    win = build_window(qtbot, monkeypatch, tmp_path / "pose-3d", frame)
    win.show()
    panel = win.props_app.panel
    assert panel is not None

    # 1. Status routed to Belt and Ball StepPanel instructions (not buried in hidden ladder_editor).
    win.props_app.show("belt")
    win.props_app._status("Belt validation message")
    assert panel.belt_steps.instruction.text() == "Belt validation message"
    win.props_app.show("ball")
    win.props_app._status("Ball validation message")
    assert panel.ball_steps.instruction.text() == "Ball validation message"

    # 2. StepPanel overflow QAction mirrors dynamic button tooltip updates.
    overflow_menu = panel.ladder_steps.overflow.menu()
    assert overflow_menu is not None
    relabel_action = next(
        act for btn, act in panel.ladder_steps._overflow_sources if btn is panel.relabel_step
    )
    panel.relabel_step.setToolTip("Custom dynamic reason")
    assert relabel_action.toolTip() == "Custom dynamic reason"

    # 3. WheelDrawing.prompt carries the camera placement cue during wheel placement.
    start_placing(win, monkeypatch)
    cue_drawing = wheel_display.pane_drawing(win, VIDEOS["Front"], 0.0)
    assert cue_drawing is not None and "1A" in cue_drawing.prompt
    wheel_controller.cancel(win)

    # 4. 3D view honors tracking.wheel and tracking.props overlay visibility + updated description.
    props_layer = layer_for("tracking.props")
    assert props_layer is not None
    assert "belts" in props_layer.description and "balls" in props_layer.description

    place(win, [0, 1], WheelSpec("wheel", 36), monkeypatch)
    wheel_controller.accept(win)
    win.props_app.store.set("ball", BallProp("ball", BallSurface((0.0, 0.0, 70.0), 15.0)))
    canvas_3d = win.tracking_3d_pane.canvas
    canvas_3d.resize(240, 200)
    canvas_3d.set_cursor(0.0)
    canvas_3d.fit_current_pose()
    assert canvas_3d.scene_available is True

    win._on_overlay_toggled("tracking.wheel", False)
    win._on_overlay_toggled("tracking.props", False)
    assert canvas_3d.wheel_count == 0
    assert canvas_3d.scene_available is False
    img_hidden = QImage(240, 200, QImage.Format.Format_ARGB32_Premultiplied)
    canvas_3d.render(img_hidden)

    win._on_overlay_toggled("tracking.wheel", True)
    win._on_overlay_toggled("tracking.props", True)
    assert canvas_3d.wheel_count == 1
    assert canvas_3d.scene_available is True
    img_shown = QImage(240, 200, QImage.Format.Format_ARGB32_Premultiplied)
    canvas_3d.render(img_shown)
    assert img_shown != img_hidden
    win.close()


def test_off_cursor_wheel_and_prop_rendering(
    qapp: QApplication, qtbot, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(VideoPane, "open", lambda _self, _path: None)
    win2 = MainWindow()
    qtbot.addWidget(win2)
    front_p, left_p = _attach_stub_videos(win2, tmp_path / "off", ("Front", "Left"))
    win2._calibration_state = calibration_controller.CalibrationState(
        path=tmp_path / "off" / "calibration.toml",
        cameras={front_p: CAMERAS["Front"], left_p: CAMERAS["Left"]},
    )
    enc_c = tmp_path / "off_enc"
    enc_c.mkdir()
    t_s = np.linspace(0.0, 2.0, 201)
    PyramidBuilder(enc_c, "d").build_and_save(t_s, t_s * 50.0)
    win2._sensor_cache_dirs["s"] = enc_c
    win2.plot_pane.load_channels(enc_c, ["d"], 0.0, 0.0, source_id="s")
    ctx2 = prop_context.capture(win2, 0)
    w_bound = Wheel(
        WheelSpec("w", 36),
        0,
        clicks_for([0, 1]),
        fit_wheel(WheelSpec("w", 36), clicks_for([0, 1]), CAMERAS),
        binding=EncoderBinding("s", "d", 0.0),
        context=ctx2,
    )
    belt_bound = BeltProp(
        "b",
        BeltTrack(((0.0, 0.0, 70.0), (100.0, 0.0, 70.0)), closed=False),
        travel_direction=(1.0, 0.0, 0.0),
        binding=BeltBinding("s", "d", 0, 0.0, 0.0, 1.0),
        context=ctx2,
    )
    win2.props_app.store.set("w", w_bound)
    win2.props_app.store.set("b", belt_bound)
    win2.clock.seek(0.0)
    d_at_0 = wheel_display.pane_drawing(win2, front_p, 0.0)
    d_at_1 = wheel_display.pane_drawing(win2, front_p, 1.0)
    assert d_at_0 is not None and d_at_1 is not None
    assert d_at_0.bars[0].x1 != pytest.approx(d_at_1.bars[0].x1)

    p_at_0 = [pts for lbl, pts, _c in win2.props_app.camera_drawing(front_p, 0.0) if lbl == "mark"]
    p_at_1 = [pts for lbl, pts, _c in win2.props_app.camera_drawing(front_p, 1.0) if lbl == "mark"]
    assert p_at_0 and p_at_1 and p_at_0[0][0] != p_at_1[0][0]
    win2.close()


def test_undoable_prop_selection_1cam_targets_pose3d_clock_and_props_action_button(
    qapp: QApplication, qtbot, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(VideoPane, "open", lambda _self, _path: None)
    win = MainWindow()
    qtbot.addWidget(win)
    front, left = _attach_stub_videos(win, tmp_path, ("Front", "Left"))
    panel = win.props_app.panel
    assert panel is not None

    # 1. PropsPanel exposes ActionButton bound directly to live _act_pick_prop_features (Rule 15).
    assert panel.pick_features_button.action is win._act_pick_prop_features
    assert panel.pick_features_button.text() == win._act_pick_prop_features.text()

    # 2. 1-camera side-view belt and 1-camera 2D ladder omit '3d' and offer 2D camera target!
    rollers = side_rollers(80.0, 10.0, 20.0)
    side_belt = BeltProp(
        "side_belt",
        BeltTrack(tuple(rollers.point_at(s) for s in rollers.sample_distances()), True),
        "mm",
        (1.0, 0.0, 0.0),
        surface_width=20.0,
        surface_normal=(0.0, 1.0, 0.0),
        rollers=rollers,
        side_view=BeltSideView(
            "Front", 0, ((10.0, 50.0), (90.0, 50.0), (10.0, 40.0), (90.0, 40.0))
        ),
    )
    ladder_2d = Ladder(
        "ladder_2d",
        (LadderStep("s0", "Foothold", (LadderPoint((StepClick("Front", 0, 25.0, 40.0),)),)),),
    )
    win.props_app.store.set(side_belt.name, side_belt)
    win.props_app.store.set(ladder_2d.name, ladder_2d)
    assert available_prop_targets(win, side_belt) == [front]
    assert available_prop_targets(win, ladder_2d) == [front]
    assert list(prop_camera_map(win, ladder_2d)) == [front]

    # 3. pose_3d_clock skips re-imported *_prop_3d.csv sources!
    reimp_cache = tmp_path / "reimp"
    reimp_cache.mkdir()
    PyramidBuilder(reimp_cache, "centre_x").build_and_save(
        np.array([0.0, 0.1]), np.array([1.0, 2.0])
    )
    reimp_path = str(tmp_path / "wheel_prop_3d.csv")
    win._pose_3d_sources[reimp_path] = [
        MappedChannelReader(PyramidReader(reimp_cache, "centre_x"), TimeMap(), reimp_path)
    ]
    assert pose_3d_clock(win)[0] is None

    # 4. Disambiguated derived channel prefixes when two prop names slugify alike.
    w1 = Wheel(
        WheelSpec("Wheel-1", 36, 100.0, "mm"),
        0,
        clicks_for([0, 1]),
        fit_wheel(WheelSpec("Wheel-1", 36), clicks_for([0, 1]), CAMERAS),
        binding=EncoderBinding("e", "a", 0.0),
    )
    w2 = Wheel(
        WheelSpec("Wheel 1", 36, 100.0, "mm"),
        0,
        clicks_for([0, 1]),
        fit_wheel(WheelSpec("Wheel 1", 36), clicks_for([0, 1]), CAMERAS),
        binding=EncoderBinding("e", "a", 0.0),
    )
    win.props_app.store.set(w1.name, w1)
    win.props_app.store.set(w2.name, w2)
    ids_1 = {cid for cid, _l, _u in derived_specs_for_window(win, w1)}
    ids_2 = {cid for cid, _l, _u in derived_specs_for_window(win, w2)}
    assert ids_1 and ids_2 and ids_1.isdisjoint(ids_2)

    # 5. Undo/Redo of prop removal and camera removal restores PropTrackingSelectionStore!
    snap_entry = {
        side_belt.name: (("surface_mark",), (front,), False),
        w1.name: (("centre",), ("3d", left), False),
    }
    win.prop_tracking_selection.apply_snapshot(snap_entry)
    assert win.prop_tracking_selection.snapshot() == snap_entry

    win.props_app.remove_prop("belt", side_belt.name)
    assert side_belt.name not in win.prop_tracking_selection.snapshot()
    assert win.document.undo(win._mutations) is True
    assert win.prop_tracking_selection.snapshot()[side_belt.name] == snap_entry[side_belt.name]
    assert win.document.redo(win._mutations) is True
    assert side_belt.name not in win.prop_tracking_selection.snapshot()

    win.props_app.remove_prop("wheel", w1.name)
    assert w1.name not in win.prop_tracking_selection.snapshot()
    assert win.document.undo(win._mutations) is True
    assert win.prop_tracking_selection.snapshot()[w1.name] == snap_entry[w1.name]

    win._on_video_remove_requested(left)
    assert left not in (win.prop_tracking_selection.config_for(w1.name).targets or ())
    assert win.document.undo(win._mutations) is True
    assert left in (win.prop_tracking_selection.config_for(w1.name).targets or ())
    win.close()
