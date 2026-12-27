"""Law 2: nothing is drawn over video that the user cannot turn off (D-090).

The conformance test here is :func:`test_the_registry_matches_what_is_drawn`.
It enumerates the registry against a hardcoded expectation, so adding an overlay
without registering it fails CI rather than review -- which is the whole point.
Before this existed, ``PaintCanvas`` had two visibility methods that no
production code called, and the camera name and timecode had no switch at all.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from PySide6.QtWidgets import QApplication
from shiboken6 import isValid

from avialsync.core.session import SessionState
from avialsync.ui import recovery
from avialsync.ui.main_window import MainWindow
from avialsync.ui.menus.view import rebuild_overlays_menu
from avialsync.ui.overlay_registry import (
    OVERLAY_LAYERS,
    OverlayState,
    all_layers,
    clear_plugin_layers,
    default_visible_for,
    layer_for,
    register_plugin_layers,
)
from avialsync.ui.video_overlay import PaintCanvas

#: What the panes and grid exporter draw. Kept apart from the registry so a new
#: overlay cannot be added silently.
EXPECTED_INVENTORY = {
    "tracking.points",
    "tracking.point_labels",
    "tracking.skeleton_2d",
    "tracking.trails",
    "tracking.confidence",
    "tracking.epipolar",
    "tracking.legend",
    "tracking.corrections",
    "tracking.custom_markers",
    "tracking.wheel",
    "tracking.wheel_hidden",
    "tracking.props",
    "tracking.rois",
    "tracking.physical_form",
    "tracking.reprojection",
    "tracking.reprojection_skeleton",
    "tracking.3d_point_labels",
    "tracking.edit_handles",
    "camera.name",
    "camera.osd",
    "camera.stimulus_blinker",
    "camera.loupe",
    "camera.no_footage",
    "export.frame_number",
}


@pytest.fixture(autouse=True)
def clean_dynamic_plugin_layers():
    clear_plugin_layers()
    yield
    clear_plugin_layers()


@pytest.fixture(autouse=True)
def isolated_recovery_dir(tmp_path, monkeypatch):
    target = tmp_path / "appdata"
    target.mkdir()
    monkeypatch.setattr(recovery, "recovery_dir", lambda: target)
    yield target


@pytest.fixture
def window(qapp: QApplication, qtbot) -> MainWindow:
    win = MainWindow()
    qtbot.addWidget(win)
    win.show()
    yield win
    # Qt may already have deleted it: pytest-qt runs processEvents()
    # after the call phase, which executes pending deleteLater()s.
    if isValid(win):
        win.close()


# ── conformance ──────────────────────────────────────────────────────


def test_the_registry_matches_what_is_drawn() -> None:
    """Adding an overlay without registering it must fail here."""
    registered = {layer.overlay_id for layer in OVERLAY_LAYERS}
    assert registered == EXPECTED_INVENTORY


def test_every_layer_is_fully_described() -> None:
    for layer in OVERLAY_LAYERS:
        assert layer.label, f"{layer.overlay_id} has no label"
        assert layer.group, f"{layer.overlay_id} has no group"
        assert layer.description, f"{layer.overlay_id} has no tooltip"


def test_overlay_ids_are_unique() -> None:
    ids = [layer.overlay_id for layer in OVERLAY_LAYERS]
    assert len(ids) == len(set(ids))


def test_every_layer_has_a_menu_entry(window: MainWindow) -> None:
    """The menu is generated, so this holds by construction -- and must keep holding."""
    assert set(window._overlay_actions) == EXPECTED_INVENTORY


# ── the state model ──────────────────────────────────────────────────


def test_defaults_come_from_the_registry() -> None:
    state = OverlayState()
    for layer in OVERLAY_LAYERS:
        assert state.is_visible(layer.overlay_id) is layer.default_visible


def test_body_part_names_default_off() -> None:
    """Nine tracked points' names cover the animal in the reference session."""
    assert layer_for("tracking.point_labels").default_visible is False


def test_a_global_change_applies_everywhere() -> None:
    state = OverlayState()
    assert state.set_visible("tracking.points", False) is True
    assert state.is_visible("tracking.points") is False
    assert state.is_visible("tracking.points", "/tmp/cam1.mp4") is False


def test_a_per_camera_override_beats_the_global(tmp_path) -> None:
    state = OverlayState()
    state.set_visible("tracking.points", False)
    state.set_visible("tracking.points", True, camera="/tmp/cam1.mp4")

    assert state.is_visible("tracking.points", "/tmp/cam1.mp4") is True
    assert state.is_visible("tracking.points", "/tmp/cam2.mp4") is False, "others untouched"


def test_clearing_an_override_follows_the_global_again() -> None:
    state = OverlayState()
    state.set_visible("tracking.points", False)
    state.set_visible("tracking.points", True, camera="/tmp/cam1.mp4")
    state.clear_override("tracking.points", "/tmp/cam1.mp4")
    assert state.is_visible("tracking.points", "/tmp/cam1.mp4") is False


def test_setting_the_same_value_reports_no_change() -> None:
    state = OverlayState()
    assert state.set_visible("tracking.points", True) is False


def test_an_unknown_layer_is_refused() -> None:
    assert OverlayState().set_visible("not.a.layer", False) is False


def test_forgetting_a_camera_drops_its_overrides() -> None:
    state = OverlayState()
    state.set_visible("tracking.points", False, camera="/tmp/cam1.mp4")
    state.forget_camera("/tmp/cam1.mp4")
    assert state.has_override("tracking.points", "/tmp/cam1.mp4") is False


# ── the locked layer (D-010) ─────────────────────────────────────────


def test_the_no_footage_placeholder_cannot_be_hidden() -> None:
    """Hiding it would let a blank pane be mistaken for black footage."""
    state = OverlayState()
    assert state.set_visible("camera.no_footage", False) is False
    assert state.is_visible("camera.no_footage") is True


def test_the_locked_layer_is_registered_and_shown_greyed(window: MainWindow) -> None:
    """Registered, not omitted: the exception stays visible, not folklore."""
    action = window._overlay_actions["camera.no_footage"]
    assert action.isEnabled() is False
    assert action.toolTip(), "the reason it is locked must be readable"


def test_export_frame_number_is_registered_and_locked(window: MainWindow) -> None:
    layer = layer_for("export.frame_number")
    assert layer is not None and layer.locked and layer.default_visible
    assert window._overlay_actions[layer.overlay_id].isEnabled() is False


def test_hide_all_leaves_the_locked_layer_alone(window: MainWindow) -> None:
    window._set_all_overlays(False)
    assert window.overlay_state.is_visible("camera.no_footage") is True
    assert window.overlay_state.is_visible("tracking.points") is False


# ── persistence (schema v7) ──────────────────────────────────────────


def test_only_differences_from_default_are_written() -> None:
    """So a later change of default still reaches sessions with no preference."""
    state = OverlayState()
    assert state.to_dict() == {}

    state.set_visible("tracking.points", False)
    assert state.to_dict() == {"global": {"tracking.points": False}}


def test_visibility_round_trips_through_the_session() -> None:
    state = OverlayState()
    state.set_visible("tracking.points", False)
    state.set_visible("camera.osd", False, camera="/tmp/cam1.mp4")
    payload = state.to_dict()

    restored = OverlayState()
    restored.load(payload)
    assert restored.is_visible("tracking.points") is False
    assert restored.is_visible("camera.osd", "/tmp/cam1.mp4") is False
    assert restored.is_visible("camera.osd", "/tmp/cam2.mp4") is True


def test_an_unknown_layer_in_a_session_is_skipped() -> None:
    """A session written with a plugin overlay must still open without it."""
    state = OverlayState()
    state.load({"global": {"plugin.something": False, "tracking.points": False}})
    assert state.is_visible("tracking.points") is False
    assert layer_for("plugin.something") is None


def test_loading_resets_anything_the_payload_omits() -> None:
    state = OverlayState()
    state.set_visible("tracking.points", False)
    state.load({})
    assert state.is_visible("tracking.points") is True


def test_a_v6_session_loads_with_default_overlays() -> None:
    """The migration test: a pre-v7 file renders exactly as it did before."""
    v6 = {"version": 6, "videos": [], "sensors": [], "markers": []}
    state = SessionState.from_dict(v6)
    assert state.overlays == {}

    overlays = OverlayState()
    overlays.load(state.overlays)
    for layer in OVERLAY_LAYERS:
        assert overlays.is_visible(layer.overlay_id) is layer.default_visible


def test_the_session_writes_the_current_schema_version() -> None:
    """A bump is deliberate, so the number is written out rather than derived.

    The name no longer carries it: this test asserted 9 under a name that said
    8 for a whole schema version, which is how a literal and its label drift.
    """
    assert SessionState().to_dict()["version"] == 15


# ── the window wiring ────────────────────────────────────────────────


def test_toggling_a_layer_is_undoable(window: MainWindow) -> None:
    window._on_overlay_toggled("tracking.points", False)
    assert window.overlay_state.is_visible("tracking.points") is False
    assert window.document.undo_label() == "Hide overlay Tracking points"

    window.document.undo(window._mutations)
    assert window.overlay_state.is_visible("tracking.points") is True


def test_a_per_camera_toggle_is_undoable(window: MainWindow) -> None:
    window._on_overlay_toggled("camera.osd", False, camera="/tmp/cam1.mp4")
    assert window.overlay_state.is_visible("camera.osd", "/tmp/cam1.mp4") is False

    window.document.undo(window._mutations)
    assert window.overlay_state.is_visible("camera.osd", "/tmp/cam1.mp4") is True


def test_the_menu_check_state_follows_an_undo(window: MainWindow) -> None:
    """A checkbox left ticked after undo would lie about what is drawn."""
    action = window._overlay_actions["tracking.points"]
    window._on_overlay_toggled("tracking.points", False)
    window._apply_overlay_state()
    assert action.isChecked() is False

    window.document.undo(window._mutations)
    assert action.isChecked() is True


# ── one authority for a layer's default (D-138) ──────────────────────


def test_the_canvas_starts_at_the_registry_default_not_its_own(qapp: QApplication) -> None:
    """A canvas with its own starting values is a second authority, and they drift.

    ``tracking.point_labels`` is the one that did: the canvas constructed itself
    with names on while the registry -- and so the menu's checkbox -- said off.
    """
    canvas = PaintCanvas()

    assert canvas._points_visible is default_visible_for("tracking.points")
    assert canvas._point_labels_visible is default_visible_for("tracking.point_labels")
    assert canvas._corrections_visible is default_visible_for("tracking.corrections")
    assert canvas._show_legend is default_visible_for("tracking.legend")
    assert canvas._props_visible is default_visible_for("tracking.props")
    assert canvas._rois_visible is default_visible_for("tracking.rois")
    assert canvas._physical_form_visible is default_visible_for("tracking.physical_form")
    assert canvas._reprojection_visible is default_visible_for("tracking.reprojection")
    assert canvas._reprojection_skeleton_visible is default_visible_for(
        "tracking.reprojection_skeleton"
    )
    assert canvas._stimulus_blinker_visible is default_visible_for("camera.stimulus_blinker")
    assert canvas._point_labels_visible is False


def test_default_visible_for_answers_for_every_registered_layer() -> None:
    for layer in OVERLAY_LAYERS:
        assert default_visible_for(layer.overlay_id) is layer.default_visible


def test_a_pane_built_before_any_toggle_receives_the_resolved_state(
    window: MainWindow,
) -> None:
    """`apply_overlays_to` returned early until something installed a resolver.

    A fresh session toggled nothing and restored nothing, so the first camera
    kept whatever the canvas had constructed itself with.
    """
    assert getattr(window.video_grid, "_overlay_resolver", None) is not None
    resolved = window.overlay_state.visibility_for("camera.mp4")
    assert resolved["tracking.point_labels"] is False
    assert resolved["tracking.points"] is True


def test_turning_body_part_names_on_reaches_a_pane(window: MainWindow) -> None:
    window._on_overlay_toggled("tracking.point_labels", True)

    assert window._overlay_actions["tracking.point_labels"].isChecked() is True
    assert window.overlay_state.visibility_for("camera.mp4")["tracking.point_labels"] is True


def test_3d_labels_follow_the_action_and_undo_independently_of_video(
    window: MainWindow, qtbot
) -> None:
    """The display panel follows the registered, session-persisted command."""
    overlay_id = "tracking.3d_point_labels"
    canvas = window.tracking_3d_pane.canvas
    checkbox = window.tracking_3d_pane.point_labels_checkbox
    action = window._overlay_actions[overlay_id]
    assert action.isChecked()
    assert canvas.point_labels_visible
    assert checkbox.isChecked()
    assert checkbox.text() == action.text()
    window.tracking_3d_pane.display_button.click()
    qtbot.waitUntil(window.tracking_3d_pane.display_popup.isVisible)
    assert checkbox.isVisible() and checkbox.isEnabled()
    checkbox.click()
    assert not canvas.point_labels_visible
    assert not checkbox.isChecked()
    assert not window.overlay_state.is_visible("tracking.point_labels")
    assert window.overlay_state.to_dict()["global"][overlay_id] is False
    assert window.document.is_dirty
    window.document.undo(window._mutations)
    assert canvas.point_labels_visible
    assert checkbox.isChecked()
    window.document.redo(window._mutations)
    assert not canvas.point_labels_visible
    assert not checkbox.isChecked()
    restored = OverlayState()
    saved = SessionState(overlays=window.overlay_state.to_dict()).to_dict()
    restored.load(SessionState.from_dict(saved).overlays)
    assert not restored.is_visible(overlay_id)
    assert layer_for(overlay_id).per_camera is False
    window.overlay_state.load(restored.to_dict())
    window._apply_overlay_state()
    assert not canvas.point_labels_visible
    assert not checkbox.isChecked()


def test_dynamic_plugin_overlay_registration_rebuilds_menu_and_persists(
    window: MainWindow,
) -> None:
    """Plugin-declared overlay layers register dynamically and support undoable toggles."""
    spec = SimpleNamespace(
        overlay_id="plugin.particle_tracker.detections",
        label="Particle tracker ellipses & headings",
        group="Plugins",
        default_visible=True,
        per_camera=True,
        description="Classical segmentation ellipses, headings, and tail polylines.",
    )
    added = register_plugin_layers((spec,))
    assert len(added) == 1
    assert any(layer.overlay_id == spec.overlay_id for layer in all_layers())
    rebuild_overlays_menu(window)

    assert spec.overlay_id in window._overlay_actions
    action = window._overlay_actions[spec.overlay_id]
    assert action.isChecked() is True
    window._on_overlay_toggled(spec.overlay_id, False, camera="/tmp/cam1.mp4")
    assert window.overlay_state.is_visible(spec.overlay_id, "/tmp/cam1.mp4") is False
    assert window.overlay_state.is_visible(spec.overlay_id, "/tmp/cam2.mp4") is True

    window.document.undo(window._mutations)
    assert window.overlay_state.is_visible(spec.overlay_id, "/tmp/cam1.mp4") is True
