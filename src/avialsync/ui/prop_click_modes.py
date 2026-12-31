"""Shared click-mode coordination, Escape cancellation, and epipolar guide sources for props."""

from __future__ import annotations

from typing import TYPE_CHECKING

from PySide6.QtCore import QEvent, QObject, Qt
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import QAbstractSpinBox, QApplication, QLineEdit, QWidget

from avialsync.core.physical_props import BallProp, BeltProp
from avialsync.ui import prop_context
from avialsync.ui.belt_placement_controls import placement_point_label
from avialsync.ui.controllers import (
    custom_marker_controller,
    rig_paths,
    wheel_controller,
    wheel_rotation,
)
from avialsync.ui.controllers.wheel_placement import POINTS, end_label
from avialsync.ui.i18n import tr

if TYPE_CHECKING:
    from avialsync.ui.main_window import MainWindow

__all__ = [
    "WINDOW_FILTER_EVENTS",
    "active_draft_undo_label",
    "handle_escape_key",
    "has_active_place_mode",
    "prop_epipolar_sources",
    "refresh_undo_actions",
    "undo_active_draft_click",
]

WINDOW_FILTER_EVENTS = frozenset(
    (
        QEvent.Type.KeyPress,
        QEvent.Type.ShortcutOverride,
        QEvent.Type.DragEnter,
        QEvent.Type.Drop,
    )
)


def has_active_place_mode(window: MainWindow) -> bool:
    """Return whether any 3D-marker, wheel, ROI, or physical-prop click workflow is active."""
    if getattr(window, "_marker_placement", None) is not None:
        return True
    roi_tool = getattr(window, "roi_tool", None)
    if roi_tool is not None and (roi_tool.draft is not None or roi_tool.calib_draft is not None):
        return True
    wheel_state = getattr(window, "wheel_state", None)
    if wheel_state is not None and (
        wheel_state.placement is not None
        or wheel_state.checking is not None
        or wheel_state.calibrating is not None
    ):
        return True
    props = getattr(window, "props_app", None)
    if props is not None and (
        props.draft is not None or props.checking is not None or props.visual_tracking is not None
    ):
        return True
    return False


def active_draft_undo_label(window: MainWindow) -> str | None:
    """Return an Undo menu label when an in-progress prop or wheel click draft has clicks."""
    props = getattr(window, "props_app", None)
    if props is not None and props.draft is not None and bool(props.draft.history):
        return tr("draft click")
    wheel_state = getattr(window, "wheel_state", None)
    if (
        wheel_state is not None
        and wheel_state.placement is not None
        and bool(wheel_state.placement.history)
    ):
        return tr("wheel click")
    return None


def undo_active_draft_click(window: MainWindow) -> bool:
    """Pop the latest in-progress prop or wheel placement click before document Undo."""
    props = getattr(window, "props_app", None)
    if props is not None and props.draft is not None and bool(props.draft.history):
        props.undo_draft_click()
        return True
    wheel_state = getattr(window, "wheel_state", None)
    if (
        wheel_state is not None
        and wheel_state.placement is not None
        and bool(wheel_state.placement.history)
    ):
        wheel_controller.undo_click(window)
        return True
    return False


def refresh_undo_actions(window: MainWindow) -> None:
    """Sync Edit -> Undo enablement and label with active click drafts."""
    undo_actions = getattr(window, "_undo_actions", None)
    if undo_actions is not None:
        undo_actions.refresh()


def _belongs_to_window(window: MainWindow, watched: QObject | None) -> bool:
    if watched is None or watched is window:
        return True
    if not isinstance(watched, QWidget):
        return True
    top = watched.window()
    return top is window or (top.parent() is window and bool(top.property("av_workspace_window")))


def _cancel_drag_or_pan(window: MainWindow) -> bool:
    grid = getattr(window, "video_grid", None)
    if grid is not None:
        for pane in getattr(grid, "panes", ()):
            canvas = getattr(pane, "paint_canvas", None)
            if canvas is not None and hasattr(canvas, "cancel_active_drag"):
                if canvas.cancel_active_drag():
                    window.transport.set_status(tr("Point drag cancelled."), "info")
                    return True
        if getattr(grid, "pan_mode", False):
            act_pan = getattr(window, "_act_pan_videos", None)
            if act_pan is not None and act_pan.isChecked():
                act_pan.setChecked(False)
            else:
                grid.set_pan_mode(False)
            window.transport.set_status(tr("Pan mode off."), "info")
            return True
    imaging_pane = getattr(window, "imaging_pane", None)
    frame_view = getattr(imaging_pane, "frame_label", None)
    if frame_view is not None and getattr(frame_view, "pan_mode", False):
        frame_view.set_pan_mode(False)
        window.transport.set_status(tr("Pan mode off."), "info")
        return True
    return False


def handle_escape_key(window: MainWindow, watched: QObject, event: QEvent) -> bool:
    """Cancel an active prop, wheel, or 3D-marker click workflow on Escape."""
    if event.type() != QEvent.Type.KeyPress:
        return False
    if not isinstance(event, QKeyEvent) or event.key() != Qt.Key.Key_Escape:
        return False
    app = QApplication.instance()
    if isinstance(app, QApplication):
        if app.activePopupWidget() is not None or app.activeModalWidget() is not None:
            return False
    if not _belongs_to_window(window, watched):
        return False
    if _cancel_drag_or_pan(window):
        return True
    roi_tool = getattr(window, "roi_tool", None)
    if roi_tool is not None and (roi_tool.draft is not None or roi_tool.calib_draft is not None):
        roi_tool.cancel_draft()
        window.transport.set_status(tr("ROI clicks cancelled."), "info")
        return True
    props = getattr(window, "props_app", None)
    if props is not None and (
        props.draft is not None or props.checking is not None or props.visual_tracking is not None
    ):
        props.cancel_step()
        window.transport.set_status(tr("Prop clicks cancelled."), "info")
        return True
    wheel_state = getattr(window, "wheel_state", None)
    if wheel_state is not None:
        if wheel_state.placement is not None:
            wheel_controller.cancel(window, tr("Wheel not added."))
            return True
        if wheel_state.checking is not None:
            wheel_controller.stop_checking(window)
            window.transport.set_status(tr("Wheel verification cancelled."), "info")
            return True
        if wheel_state.calibrating is not None:
            wheel_rotation.stop(window)
            window.transport.set_status(tr("Wheel rotation alignment closed."), "info")
            return True
    if getattr(window, "_marker_placement", None) is not None:
        custom_marker_controller.cancel(window, tr("3D marker not added."))
        return True
    act_fix = getattr(window, "_act_fix_tracker", None)
    if act_fix is not None and act_fix.isChecked():
        act_fix.setChecked(False)
        return True
    focus = app.focusWidget() if isinstance(app, QApplication) else None
    if isinstance(focus, (QLineEdit, QAbstractSpinBox)) and _belongs_to_window(window, focus):
        if isinstance(focus, QLineEdit):
            focus.setModified(False)
        elif (le := focus.lineEdit()) is not None:
            le.setModified(False)
        focus.clearFocus()
        window.setFocus(Qt.FocusReason.ShortcutFocusReason)
        return True
    return False


def _calibrated_video_by_camera(window: MainWindow) -> dict[str, str]:
    state = getattr(window, "_calibration_state", None)
    if state is None:
        return {}
    return {rig_paths.camera_name(video): video for video in state.cameras}


def prop_epipolar_sources(window: MainWindow) -> list[tuple[str, str, tuple[float, float]]]:
    """Return ``(label, src_video, pixel)`` active 1-camera clicks for wheel and prop workflows."""
    by_camera = _calibrated_video_by_camera(window)
    if not by_camera:
        return []
    sources: list[tuple[str, str, tuple[float, float]]] = []
    current_frame = rig_paths.frame_at(window.rig_paths, window.clock.state.t)
    wheel_state = getattr(window, "wheel_state", None)
    placement = wheel_state.placement if wheel_state is not None else None
    if placement is not None and placement.step < POINTS and current_frame == placement.frame:
        click = placement.clicks.get(placement.end)
        if click is not None:
            label = end_label(*placement.end).upper()
            for cam_name, px, py in click.views:
                if cam_name in by_camera:
                    sources.append((label, by_camera[cam_name], (float(px), float(py))))
    if wheel_state is not None and wheel_state.checking is not None and current_frame is not None:
        wheels = getattr(window, "wheels", None)
        checked_wheel = wheels.get(wheel_state.checking) if wheels is not None else None
        binding = getattr(checked_wheel, "binding", None)
        for chk in getattr(binding, "checks", ()):
            if chk.frame == current_frame and chk.camera in by_camera:
                sources.append((tr("check"), by_camera[chk.camera], (float(chk.x), float(chk.y))))

    props = getattr(window, "props_app", None)
    if props is None:
        return sources
    draft = props.draft
    if draft is not None and draft.purpose not in ("belt_side", "arena_2d", "ball_2d"):
        if 0 <= draft.active < len(draft.points):
            point = draft.points[draft.active]
            lbl = (
                placement_point_label("rollers", draft.active)
                if draft.purpose == "belt_rollers"
                else draft.label
            )
            for step_click in point.clicks:
                if step_click.camera in by_camera:
                    sources.append(
                        (lbl, by_camera[step_click.camera], (step_click.x, step_click.y))
                    )
    if props.checking is not None and current_frame is not None:
        checked_prop = props.store.get(props.checking)
        prop_binding = getattr(checked_prop, "binding", None)
        for chk in getattr(prop_binding, "checks", ()):
            if chk.frame == current_frame and chk.camera in by_camera:
                sources.append((tr("check"), by_camera[chk.camera], (float(chk.x), float(chk.y))))
    if props.visual_tracking is not None:
        _kind, prop_name = props.visual_tracking
        prop = props.store.get(prop_name)
        sources.extend(_visual_epipolar_sources(window, prop, by_camera))
    return sources


def _visual_epipolar_sources(
    window: MainWindow,
    prop: object,
    by_camera: dict[str, str],
) -> list[tuple[str, str, tuple[float, float]]]:
    if isinstance(prop, BeltProp) and prop.side_view is None:
        ref = prop_context.frame_and_time(window, prop, window.clock.state.t)
        if ref is None:
            return []
        obs = next((item for item in prop.visual_frames if item.frame == ref[0]), None)
        if obs is None:
            return []
        return [
            (tr("mark"), by_camera[c.camera], (c.x, c.y))
            for c in obs.point.clicks
            if c.camera in by_camera
        ]
    if isinstance(prop, BallProp):
        ref = prop_context.frame_and_time(window, prop, window.clock.state.t)
        if ref is None:
            return []
        obs_ball = next((item for item in prop.visual_frames if item.frame == ref[0]), None)
        panel = window.props_app.panel
        idx = int(panel.ball_visual_mark.currentData()) if panel is not None else 0
        if obs_ball is None or not 0 <= idx < len(obs_ball.marks):
            return []
        mark_lbl = ("A", "B", "C")[idx]
        return [
            (mark_lbl, by_camera[c.camera], (c.x, c.y))
            for c in obs_ball.marks[idx].clicks
            if c.camera in by_camera
        ]
    return []
