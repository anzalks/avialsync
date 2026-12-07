"""The right-click menu on a video pane.

Moved from MainWindow (WINDOW_COMPOSITION_PLAN A5), which keeps a delegator
(D-066); every command it offers goes through the window's own methods.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

from PySide6.QtGui import QAction
from PySide6.QtWidgets import QApplication, QMenu

from avialsync.core.commands import ClearCameraOverlayOverridesCommand
from avialsync.ui.controllers import custom_marker_controller
from avialsync.ui.i18n import tr
from avialsync.ui.overlay_registry import OVERLAY_LAYERS

if TYPE_CHECKING:
    from avialsync.ui.main_window import MainWindow


def show_pane_menu(window: MainWindow, path: str, pos: Any) -> None:
    """Show a per-pane context menu on video right-click."""
    menu = QMenu(window)
    menu.setToolTipsVisible(True)

    # Delete a hand-placed 3D marker under the pointer. Only outside Fix
    # Tracker, which owns the gesture on points, and only for markers the
    # user placed: a model's prediction is not theirs to delete.
    act_delete_marker = None
    marker_hit = None
    if not window.video_grid.point_edit_mode:
        marker_hit = window.video_grid.custom_marker_at(path, pos)
    if marker_hit is not None:
        act_delete_marker = menu.addAction(tr("Delete 3D marker {name}").format(name=marker_hit[0]))
        menu.addSeparator()

    act_fs = menu.addAction(tr("Fullscreen this camera"))
    act_fs.setToolTip(tr("Expand this camera across the video grid, or return to all cameras"))
    act_snap = menu.addAction(tr("Snapshot this camera"))
    act_snap.setToolTip(tr("Export an image snapshot of this camera's current frame and overlays"))
    layout_actions = _add_layout_actions(window, menu, path)
    menu.addSeparator()
    camera_actions, act_follow = _add_camera_overlays(window, menu, path)
    menu.addSeparator()
    act_props = menu.addAction(tr("Properties…"))
    act_props.setToolTip(tr("Inspect codec, frame rate, bit depth, and timing details"))
    act_copy = menu.addAction(tr("Copy frame info"))
    act_copy.setToolTip(tr("Copy this camera's path, frame index, and media timestamp"))

    chosen = menu.exec(pos)
    if act_delete_marker is not None and chosen == act_delete_marker and marker_hit:
        custom_marker_controller.delete(window, marker_hit[0], marker_hit[1])
        return
    if _handle_layout_choice(window, path, chosen, layout_actions):
        return
    if chosen in camera_actions:
        overlay_id = camera_actions[chosen]
        window._on_overlay_toggled(overlay_id, chosen.isChecked(), camera=path)
        return
    if chosen == act_follow:
        _clear_camera_overrides(window, path)
        return
    if chosen == act_fs:
        window.video_grid.toggle_fullscreen(path)
    elif chosen == act_snap:
        window._export_snapshot_for_pane(path)
    elif chosen == act_props:
        window._show_video_properties(path)
    elif chosen == act_copy:
        _copy_frame_info(window, path)


def _clear_camera_overrides(window: MainWindow, path: str) -> None:
    before_overrides = window.overlay_state.camera_overrides(path)
    if not before_overrides:
        return
    for layer in OVERLAY_LAYERS:
        window.overlay_state.clear_override(layer.overlay_id, path)
    record = getattr(window, "_record", None)
    if callable(record):
        record(
            ClearCameraOverlayOverridesCommand(
                camera=path,
                before=before_overrides,
                display_name=Path(path).name,
            )
        )
    window._apply_overlay_state()


def _add_layout_actions(window: MainWindow, menu: QMenu, path: str) -> dict[str, QAction]:
    """Detach/re-dock and tile ordering commands for one camera pane."""
    actions: dict[str, QAction] = {}
    detachment = getattr(window, "panel_detachment", None)
    detached = bool(detachment is not None and detachment.is_camera_detached(path))
    if detachment is not None:
        label = tr("Return camera to grid") if detached else tr("Detach this camera")
        actions["detach"] = menu.addAction(label)
    pane_paths_fn = getattr(window.video_grid, "pane_paths", None)
    paths = pane_paths_fn() if callable(pane_paths_fn) else []
    if path in paths and len(paths) >= 2 and not detached:
        idx = paths.index(path)
        act_left = menu.addAction(tr("Move Camera Left"))
        act_left.setEnabled(idx > 0)
        act_right = menu.addAction(tr("Move Camera Right"))
        act_right.setEnabled(idx < len(paths) - 1)
        actions["left"] = act_left
        actions["right"] = act_right
    return actions


def _handle_layout_choice(
    window: MainWindow, path: str, chosen: QAction | None, actions: dict[str, QAction]
) -> bool:
    if chosen is None:
        return False
    detachment = getattr(window, "panel_detachment", None)
    if chosen is actions.get("detach") and detachment is not None:
        detached = detachment.is_camera_detached(path)
        detachment.set_camera_detached(path, not detached)
        return True
    if chosen is actions.get("left"):
        window.video_grid.move_pane(path, -1)
        return True
    if chosen is actions.get("right"):
        window.video_grid.move_pane(path, 1)
        return True
    return False


def _add_camera_overlays(
    window: MainWindow, menu: QMenu, path: str
) -> tuple[dict[QAction, str], QAction]:
    """Per-camera overrides, with the same labels as View -> Overlays.

    The View menu sets the default for every camera; this overrides one.
    """
    overlays_menu = QMenu(tr("Overlays on this camera"), menu)
    overlays_menu.setToolTipsVisible(True)
    menu.addMenu(overlays_menu)
    menu.__dict__["_overlays_menu"] = overlays_menu
    camera_actions: dict[QAction, str] = {}
    for layer in OVERLAY_LAYERS:
        if layer.locked or not layer.per_camera:
            continue
        act = overlays_menu.addAction(tr(layer.label))
        act.setCheckable(True)
        act.setChecked(window.overlay_state.is_visible(layer.overlay_id, path))
        act.setToolTip(tr(layer.description))
        camera_actions[act] = layer.overlay_id
    overlays_menu.addSeparator()
    act_follow = overlays_menu.addAction(tr("Follow the View menu"))
    act_follow.setToolTip(
        tr("Clear per-camera overlay overrides and inherit global View → Overlays")
    )
    return camera_actions, act_follow


def _copy_frame_info(window: MainWindow, path: str) -> None:
    """Put this camera's current frame index and media time on the clipboard."""
    records = window.video_grid.frame_records_at(window.clock.state.t)
    info_lines = [
        f"path={r['path']}\nframe={r['frame_index']}\nmedia_t={r['media_timestamp']:.6f}"
        for r in records
        if r["path"] == path
    ]
    text = "\n".join(info_lines) if info_lines else f"path={path}"
    clipboard = QApplication.clipboard()
    if clipboard:
        clipboard.setText(text)
