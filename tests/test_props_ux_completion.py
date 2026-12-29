"""Track 2 UI/UX completion tests for physical props, arenas, balls, undo, and 3D framing."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest
from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QImage, QKeyEvent
from PySide6.QtWidgets import QApplication
from shiboken6 import isValid

from avialsync.core.arena_props import ARENA_SHAPES, ArenaProp
from avialsync.core.physical_props import (
    BallProp,
    BeltBinding,
    BeltProp,
    BeltTrack,
    MotionCheck,
    StepClick,
)
from avialsync.core.wheel import EncoderBinding, Wheel, WheelCheck, WheelFit, WheelSpec
from avialsync.ui.arena_prop_controls import SceneStep, arena_scene_steps
from avialsync.ui.ball_placement_controls import project_lens_point
from avialsync.ui.main_window import MainWindow
from avialsync.ui.prop_click_modes import (
    handle_escape_key,
    has_active_place_mode,
    prop_epipolar_sources,
)
from avialsync.ui.tracking_3d_pane import Tracking3DPane
from avialsync.ui.wheel_dialogs import _WheelSetupDialog
from tests.test_props_ui import _fake_panes
from tests.wheel_fixture import CAMERAS, TRUTH, clicks_for
from tests.wheel_window import VIDEOS, build_window


@pytest.fixture
def window(qtbot, monkeypatch, tmp_path: Path):
    win = build_window(qtbot, monkeypatch, tmp_path / "pose-3d", {"now": 5, "t": 0.0})
    _fake_panes(win, monkeypatch)
    yield win
    if isValid(win):
        win.close()


def test_arena_controls_expose_all_shape_params_and_block_ghost_save(
    window: MainWindow,
) -> None:
    window.props_app.show("arena")
    panel = window.props_app.panel
    assert panel is not None
    editor = panel.arena_editor
    assert editor.shape.count() == len(ARENA_SHAPES)

    panel.name.setText("ghost_arena")
    assert not panel.records.save_action.isEnabled()
    assert "anchor" in panel.records.save_action.toolTip().lower()
    window.props_app.save_arena()
    assert window.props_app.store.get("ghost_arena") is None

    editor.shape.setCurrentIndex(editor.shape.findData("radial_arm"))
    editor.arm_count_spin.setValue(12)
    editor.arm_length_spin.setValue(240.0)
    editor.arm_width_spin.setValue(60.0)
    editor.hub_radius_spin.setValue(75.0)
    maze_params = dict(editor.current_params())
    assert (maze_params["arm_count"], maze_params["arm_length"]) == (12.0, 240.0)
    assert (maze_params["arm_width"], maze_params["hub_radius"]) == (60.0, 75.0)

    editor.shape.setCurrentIndex(editor.shape.findData("barnes"))
    editor.hole_radius_spin.setValue(22.0)
    editor.hole_ring_spin.setValue(360.0)
    assert dict(editor.current_params())["hole_radius"] == 22.0
    assert dict(editor.current_params())["hole_ring_radius"] == 360.0

    editor.shape.setCurrentIndex(editor.shape.findData("zone_object"))
    editor.interaction_margin_spin.setValue(42.0)
    assert dict(editor.current_params())["interaction_margin"] == 42.0

    editor.shape.setCurrentIndex(editor.shape.findData("pendulum"))
    editor.bob_radius_spin.setValue(18.0)
    editor.amplitude_spin.setValue(45.0)
    editor.freq_spin.setValue(1.5)
    editor.phase_spin.setValue(15.0)
    pend_params = dict(editor.current_params())
    assert (pend_params["bob_radius"], pend_params["amplitude_deg"]) == (18.0, 45.0)
    assert (pend_params["freq_hz"], pend_params["phase_deg"]) == (1.5, 15.0)


def test_arena_save_preserves_unedited_toml_keys(window: MainWindow) -> None:
    window.props_app.show("arena")
    panel = window.props_app.panel
    assert panel is not None
    editor = panel.arena_editor
    seeded = ArenaProp(
        name="radial_1",
        shape="radial_arm",
        clicks=(
            StepClick("Front", 5, 20.0, 20.0),
            StepClick("Front", 5, 120.0, 20.0),
            StepClick("Front", 5, 20.0, 120.0),
            StepClick("Front", 5, 120.0, 120.0),
        ),
        params=(("arm_count", 6.0), ("arm_length", 180.0), ("custom_lab_key", 99.5)),
        camera="Front",
    )
    window.props_app.store.set(seeded.name, seeded)
    panel.select_prop(seeded.name, "arena")
    assert editor.arm_count_spin.value() == 6
    editor.arm_count_spin.setValue(10)
    assert panel.records.save_action.isEnabled()
    panel.records.save_button.click()
    updated = window.props_app.store.get("radial_1")
    assert isinstance(updated, ArenaProp)
    assert updated.param("arm_count", 0.0) == 10.0
    assert updated.param("custom_lab_key", 0.0) == 99.5


def test_new_button_and_in_place_rename_on_save_and_wheel_dialog_spaces(
    window: MainWindow, qtbot
) -> None:
    panel = window.props_app.panel
    assert panel is not None

    # 1. Ball: editing Name on a selected saved prop renames in-place rather than cloning.
    window.props_app.show("ball")
    panel.name.setText("ball_alpha")
    panel.ball_centre_fields[2].setValue(70.0)
    panel.ball_radius.setValue(10.0)
    panel.records.save_button.click()
    assert window.props_app.store.get("ball_alpha") is not None

    panel.name.setText("ball_renamed")
    panel.ball_radius.setValue(12.0)
    panel.records.save_button.click()
    assert window.props_app.store.get("ball_alpha") is None
    renamed = window.props_app.store.get("ball_renamed")
    assert isinstance(renamed, BallProp) and renamed.surface.radius == 12.0

    # Undo restores original name and radius in one atomic step.
    assert window.document.undo(window._mutations)
    assert window.props_app.store.get("ball_alpha") is not None
    assert window.props_app.store.get("ball_renamed") is None
    assert window.document.redo(window._mutations)

    # 2. Clicking New starts a fresh record without overwriting ball_renamed.
    assert panel.new_prop_button.isEnabled()
    panel.new_prop_button.click()
    panel.name.setText("ball_second")
    panel.ball_radius.setValue(8.0)
    panel.records.save_button.click()
    assert window.props_app.store.get("ball_renamed") is not None
    assert window.props_app.store.get("ball_second") is not None

    # 3. _WheelSetupDialog allows spaces in wheel names while rejecting path separators.
    dlg = _WheelSetupDialog(("ball_renamed",), None, [], None)
    qtbot.addWidget(dlg)
    dlg.bars.setValue(36)
    dlg.name_edit.setText("Running wheel 1")
    assert dlg.problem.text() == ""
    dlg.name_edit.setText("bad/wheel")
    assert dlg.problem.text() != ""
    dlg.name_edit.setText("bad\\wheel")
    assert dlg.problem.text() != ""


def test_ball_click_placement_3d_and_back_hemisphere_culling(
    window: MainWindow,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    panel = window.props_app.panel
    assert panel is not None
    window.props_app.show("ball")

    panel.name.setText("sphere_3d")
    panel.ball_placement.mode.setCurrentIndex(panel.ball_placement.mode.findData("calibrated_3d"))
    panel.ball_placement.start.click()
    for idx, world_pt in enumerate(((0.0, 0.0, 70.0), (15.0, 0.0, 70.0))):
        if idx > 0:
            panel.ball_placement.next_point.click()
        for cam_key in ("Front", "Left"):
            px, py = CAMERAS[cam_key].project(np.asarray([world_pt], dtype=np.float64))[0]
            window._on_marker_clicked(VIDEOS[cam_key], float(px), float(py))
    panel.ball_placement.place.click()
    ball_3d = window.props_app.store.get("sphere_3d")
    assert isinstance(ball_3d, BallProp)
    assert ball_3d.surface.centre == pytest.approx((0.0, 0.0, 70.0), abs=0.25)
    assert ball_3d.surface.radius == pytest.approx(15.0, abs=0.25)

    cam_front = CAMERAS["Front"]
    cam_pos = -cam_front.rotation_matrix().T @ cam_front.translation
    centre_v = np.array(ball_3d.surface.centre, dtype=np.float64)
    toward_cam = (cam_pos - centre_v) / np.linalg.norm(cam_pos - centre_v)
    front_pt = tuple(float(v) for v in (centre_v + ball_3d.surface.radius * toward_cam))
    back_pt = tuple(float(v) for v in (centre_v - ball_3d.surface.radius * toward_cam))

    monkeypatch.setattr(
        "avialsync.ui.props_app.prop_motion.material_point",
        lambda _win, _prop, _t: front_pt,
    )
    assert any(
        lbl == "mark" for lbl, _p, _c in window.props_app.camera_drawing(VIDEOS["Front"], 0.0)
    )

    monkeypatch.setattr(
        "avialsync.ui.props_app.prop_motion.material_point",
        lambda _win, _prop, _t: back_pt,
    )
    assert not any(
        lbl == "mark" for lbl, _p, _c in window.props_app.camera_drawing(VIDEOS["Front"], 0.0)
    )


def test_ball_1cam_circle_placement_and_distortion_cone_culling(window: MainWindow) -> None:
    panel = window.props_app.panel
    assert panel is not None
    window.props_app.show("ball")

    class _NarrowConeCam:
        def rotation_matrix(self) -> np.ndarray:
            return np.eye(3)

        translation = np.zeros(3)

        def valid_distortion_mask(self, norm_xy: np.ndarray) -> np.ndarray:
            return np.sum(norm_xy**2, axis=1) < 0.01

        def project_normalised(self, norm_xy: np.ndarray) -> np.ndarray:
            return norm_xy * 500.0 + 320.0

    narrow = _NarrowConeCam()
    assert project_lens_point(narrow, (0.0, 0.0, 100.0)) is not None  # type: ignore[arg-type]
    assert project_lens_point(narrow, (80.0, 80.0, 10.0)) is None  # type: ignore[arg-type]

    window._calibration_state = None
    panel.new_prop_button.click()
    panel.name.setText("ball_1cam")
    panel.ball_placement.mode.setCurrentIndex(panel.ball_placement.mode.findData("circle_2d"))
    panel.ball_placement.start.click()
    for angle in (0.0, 2.0, 4.0):
        window._on_marker_clicked(
            VIDEOS["Front"], 200.0 + 40.0 * np.cos(angle), 150.0 + 40.0 * np.sin(angle)
        )
    assert "calibrated camera" not in panel.status.text().lower()
    panel.ball_placement.place.click()
    ball_2d = window.props_app.store.get("ball_1cam")
    assert isinstance(ball_2d, BallProp)
    assert ball_2d.context.reference_camera == "Front"
    assert [c.name for c in ball_2d.context.cameras] == ["Front"]
    assert ball_2d.surface.centre[:2] == pytest.approx((200.0, 150.0), abs=0.5)
    assert ball_2d.surface.radius == pytest.approx(40.0, abs=0.5)
    assert any(
        lbl == "ball_1cam" for lbl, _p, _c in window.props_app.camera_drawing(VIDEOS["Front"], 0.0)
    )
    assert not any(lbl == "ball_1cam" for lbl, _p, _c in window.props_app.scene_steps(0.0))


def test_single_point_reclick_navigation_and_1cam_vs_3d_prompts(window: MainWindow) -> None:
    panel = window.props_app.panel
    assert panel is not None
    window.props_app.show("arena")
    editor = panel.arena_editor
    editor.shape.setCurrentIndex(editor.shape.findData("y_maze"))
    editor.placement_mode.setCurrentIndex(editor.placement_mode.findData("plane_2d"))
    panel.name.setText("ymaze_1")

    editor.start_clicks.click()
    assert "hub" in panel.status.text().lower()
    pts = [(100.0, 100.0), (180.0, 100.0), (60.0, 170.0), (60.0, 30.0)]
    for px, py in pts:
        window._on_marker_clicked(VIDEOS["Front"], px, py)
        assert "calibrated camera" not in panel.status.text().lower()
    editor.place_button.click()
    saved = window.props_app.store.get("ymaze_1")
    assert isinstance(saved, ArenaProp) and len(saved.clicks) == 4

    # Re-enter clicks on saved ymaze_1: seeds all 4 points; step back to point 2 and re-click it!
    editor.start_clicks.click()
    assert window.props_app.draft is not None and len(window.props_app.draft.points) == 4
    editor.next_point.click()
    assert "arm 1" in panel.status.text().lower()
    editor.next_point.click()
    editor.previous_point.click()
    assert window.props_app.draft.active == 1
    window._on_marker_clicked(VIDEOS["Front"], 195.0, 105.0)
    editor.place_button.click()
    updated = window.props_app.store.get("ymaze_1")
    assert isinstance(updated, ArenaProp) and len(updated.clicks) == 4
    assert (updated.clicks[1].x, updated.clicks[1].y) == (195.0, 105.0)
    assert (updated.clicks[0].x, updated.clicks[0].y) == (100.0, 100.0)
    assert (updated.clicks[2].x, updated.clicks[2].y) == (60.0, 170.0)


def test_ctrl_z_pops_draft_click_and_pan_escape_preserves_draft(window: MainWindow) -> None:
    panel = window.props_app.panel
    assert panel is not None

    window.props_app.show("ladder")
    panel.name.setText("keep_me")
    panel.create_button.click()
    assert window.props_app.store.get("keep_me") is not None and window.document.can_undo()

    panel.add_point.click()
    window._on_marker_clicked(VIDEOS["Front"], 45.0, 55.0)
    assert window.props_app.draft is not None and len(window.props_app.draft.history) == 1
    assert "draft click" in window._undo_actions.undo_action.text().lower()
    window._undo_actions.undo_action.trigger()
    assert window.props_app.draft is not None and len(window.props_app.draft.history) == 0
    assert window.props_app.store.get("keep_me") is not None

    window._on_marker_clicked(VIDEOS["Front"], 48.0, 58.0)
    window.video_grid.set_pan_mode(True)
    esc = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Escape, Qt.KeyboardModifier.NoModifier)
    assert handle_escape_key(window, window, esc) is True
    assert window.video_grid.pan_mode is False
    assert window.props_app.draft is not None and len(window.props_app.draft.history) == 1
    assert handle_escape_key(window, window, esc) is True
    assert window.props_app.draft is None


def test_wheel_calibrating_place_mode_and_epipolar_check_guides(window: MainWindow) -> None:
    window.wheel_state.calibrating = "w_cal"
    assert has_active_place_mode(window) is True
    window.wheel_state.calibrating = None

    wheel = Wheel(
        WheelSpec("w_chk", 36),
        5,
        clicks_for([0, 1]),
        WheelFit(TRUTH, (0, 1), (), (0.0, 0.0), (0.0, 0.0)),
        binding=EncoderBinding(
            "enc", "ch", 0.0, checks=(WheelCheck(5, 10.0, "Front", 33.0, 44.0),)
        ),
    )
    belt = BeltProp(
        "b_chk",
        BeltTrack(((0.0, 0.0, 70.0), (20.0, 0.0, 70.0))),
        travel_direction=(1.0, 0.0, 0.0),
        binding=BeltBinding(
            "enc", "tr", 0, 0.0, 0.0, 1.0, checks=(MotionCheck(5, "Left", 77.0, 88.0, 1.2, (1.0,)),)
        ),
    )
    window.props_app.store.load((wheel, belt))
    window.wheel_state.checking = "w_chk"
    window.props_app.checking = "b_chk"
    epi = prop_epipolar_sources(window)
    assert any(px == (33.0, 44.0) for _lbl, _vid, px in epi)
    assert any(px == (77.0, 88.0) for _lbl, _vid, px in epi)


def test_tracking_3d_pane_frames_props_with_pose_and_renders_dashed_zones(
    qapp: QApplication, qtbot
) -> None:
    pane = Tracking3DPane()
    qtbot.addWidget(pane)
    pane.resize(320, 240)
    canvas = pane.canvas

    # Pose near origin + large 3D open-field arena spanning 4000 mm.
    canvas._names = ("snout", "tail")
    canvas._positions = np.array([[0.0, 0.0, 0.0], [15.0, 0.0, 0.0]], dtype=np.float64)
    canvas._valid = np.array([True, True], dtype=bool)

    arena = ArenaProp(
        name="big_box",
        shape="open_field_box",
        points_3d=(
            (-2000.0, -2000.0, 0.0),
            (2000.0, -2000.0, 0.0),
            (-2000.0, 2000.0, 0.0),
            (2000.0, 2000.0, 0.0),
        ),
        params=(("width", 4000.0), ("length", 4000.0), ("border_fraction", 0.2)),
    )
    scene_items = arena_scene_steps(arena, 0.0)
    assert any(isinstance(s, SceneStep) and s.is_solid for s in scene_items)
    assert any(isinstance(s, SceneStep) and not s.is_solid for s in scene_items)

    canvas.set_prop_source(lambda _t: scene_items)
    canvas.fit_current_pose()
    assert canvas._radius > 1000.0
    fitted_radius = canvas._radius

    # Stepping onto an all-NaN pose frame keeps bounds stable rather than jumping.
    canvas._bounds_held = False
    canvas._valid = np.array([False, False], dtype=bool)
    canvas._expand_scene_bounds()
    assert canvas._radius == pytest.approx(fitted_radius)

    # Render dashed vs solid 3D segments cleanly without crashing or identical output.
    img_dashed = QImage(320, 240, QImage.Format.Format_ARGB32_Premultiplied)
    canvas.render(img_dashed)
    solid_only = [SceneStep(s[0], s[1], s[2], is_solid=True) for s in scene_items]
    canvas.set_prop_source(lambda _t: solid_only)
    img_solid = QImage(320, 240, QImage.Format.Format_ARGB32_Premultiplied)
    canvas.render(img_solid)
    assert img_dashed != img_solid
