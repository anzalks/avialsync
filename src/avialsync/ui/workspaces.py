"""Named window layouts.

A session is looked at in more than one way. Aligning two recordings wants the
plots tall and the video small; checking a tracking overlay wants the opposite;
reading recorded messages wants the inspector wide. Rearranging the splitters
each time is the kind of friction that stops people doing it at all.

A workspace is the window geometry plus every splitter position, the
inspector's selected tab, and the optional detached Plot pane geometry — the
state ``session_controller`` already persists as *the* layout, stored under a
name instead of as the single implicit one.

**Layout is not session data.** These live in ``QSettings`` beside the window
geometry, not in the ``.avv`` file, because a layout belongs to the person and
their screen rather than to the recording. That boundary is already correct in
``core/session.py`` and this does not move it.

**Scope note.** The Plot pane can float as a separate window for a second
display while its original splitter slot remains reserved and restorable.
Converting all four nested splitters to ``QDockWidget`` is still out of scope:
they carry ``PaneProportions`` tracking, a policy re-assertion, and a
collapsed-pane repair, and the plot behaviour depends on them.
"""

from __future__ import annotations

import dataclasses
import json
from typing import TYPE_CHECKING, Any

from PySide6.QtCore import QByteArray, QSettings, Qt
from PySide6.QtWidgets import QInputDialog
from shiboken6 import isValid

from avialsync.core.channel_reader import ChannelKey
from avialsync.ui.app_settings import app_settings
from avialsync.ui.i18n import tr
from avialsync.ui.inspector_dock import (
    apply_dock_state,
    default_dock_width,
    dock_state,
    inspector_width_from_splitter_state,
)
from avialsync.ui.workspace_codec import (
    as_bool as _as_bool,
)
from avialsync.ui.workspace_codec import (
    as_bytes as _as_bytes,
)
from avialsync.ui.workspace_codec import (
    as_camera_views as _as_camera_views,
)
from avialsync.ui.workspace_codec import (
    as_int as _as_int,
)
from avialsync.ui.workspace_codec import (
    as_json_dict as _as_json_dict,
)
from avialsync.ui.workspace_codec import (
    as_json_list as _as_json_list,
)
from avialsync.ui.workspace_codec import (
    as_pinned_channels as _as_pinned_channels,
)
from avialsync.ui.workspace_codec import (
    decode_geometry_map,
    decode_int_geometry_map,
    encode_geometry_map,
)

if TYPE_CHECKING:
    from avialsync.ui.main_window import MainWindow

__all__ = ["Workspace", "capture", "apply", "save", "load", "names", "remove"]

_GROUP = "workspaces"

#: The splitters that make up a layout, by the attribute that holds each. The
#: inspector is a dock now; its place is in ``dock_state``.
_SPLITTERS = ("_v_splitter", "_media_splitter", "imaging_splitter", "_content_splitter")
#: Where a workspace saved before the inspector was a dock kept its width.
_LEGACY_INSPECTOR = "_h_splitter"


@dataclasses.dataclass(frozen=True)
class Workspace:
    """One saved arrangement of the window."""

    geometry: QByteArray
    splitters: dict[str, QByteArray]
    inspector_tab: int
    plots_detached: bool = False
    plots_geometry: QByteArray = dataclasses.field(default_factory=QByteArray)
    #: ``QMainWindow.saveState``: where the inspector dock sits.
    dock_state: QByteArray = dataclasses.field(default_factory=QByteArray)
    #: An older workspace's inspector width, read from its old splitter state.
    legacy_inspector_width: int | None = None
    tracking_3d_detached: bool = False
    tracking_3d_geometry: QByteArray = dataclasses.field(default_factory=QByteArray)
    imaging_detached: bool = False
    imaging_geometry: QByteArray = dataclasses.field(default_factory=QByteArray)
    camera_order: tuple[str, ...] = ()
    camera_views: dict[str, dict[str, float]] = dataclasses.field(default_factory=dict)
    view_3d: dict[str, Any] = dataclasses.field(default_factory=dict)
    plot_view_mode: str = "stacked"
    pinned_channels: tuple[tuple[str, str], ...] = ()
    detached_cameras: dict[str, QByteArray] = dataclasses.field(default_factory=dict)
    popped_inspector_pages: dict[int, QByteArray] = dataclasses.field(default_factory=dict)
    grid_mode: bool = False
    bone_mode: str = ""
    bone_thickness: int = 0
    plot_row_height: int = 0


def _store() -> QSettings:
    return app_settings()


def capture(window: MainWindow) -> Workspace:
    """Take the window's current arrangement."""
    from avialsync.ui.tracking_skeleton import BoneMode

    detachment = window.panel_detachment
    bone_obj = getattr(window.tracking_3d_pane.canvas, "_bone_mode", BoneMode.AUTO)
    bone_val = str(bone_obj.value) if isinstance(bone_obj, BoneMode) else str(bone_obj or "")
    bone_spin = getattr(window.tracking_3d_pane, "bone_thickness", None)
    bone_thick = int(round(float(bone_spin.value()))) if bone_spin is not None else 0
    row_h = int(
        getattr(window.plot_pane, "row_height", None)
        or getattr(window.plot_pane, "_row_height", 0)
        or 0
    )
    return Workspace(
        geometry=window.saveGeometry(),
        splitters={
            name: getattr(window, name).saveState() for name in _SPLITTERS if hasattr(window, name)
        },
        inspector_tab=window._left_tabs.currentIndex(),
        plots_detached=window._plots_detached,
        plots_geometry=(
            window._detached_plot_window.saveGeometry()
            if window._plots_detached and window._detached_plot_window is not None
            else QByteArray()
        ),
        dock_state=dock_state(window),
        tracking_3d_detached=detachment.tracking_3d_detached,
        tracking_3d_geometry=detachment.tracking_3d_geometry(),
        imaging_detached=detachment.imaging_detached,
        imaging_geometry=detachment.imaging_geometry(),
        camera_order=tuple(window.video_grid.pane_paths()),
        camera_views=window.video_grid.camera_views(),
        view_3d=window.tracking_3d_pane.view_orientation(),
        plot_view_mode=window.plot_pane.view_mode,
        pinned_channels=tuple(
            (str(ch.reader.source_id), str(ch.name))
            for ch in window.plot_pane.channels
            if ch.pinned
        ),
        detached_cameras={
            path: dlg.saveGeometry()
            for path, dlg in detachment.camera_windows.items()
            if isValid(dlg)
        },
        popped_inspector_pages={
            idx: dlg.saveGeometry()
            for idx, dlg in detachment.inspector_windows.items()
            if isValid(dlg)
        },
        grid_mode=bool(getattr(window.video_grid, "grid_mode", False)),
        bone_mode=bone_val,
        bone_thickness=bone_thick,
        plot_row_height=row_h,
    )


def _apply_detached_panes(window: MainWindow, workspace: Workspace) -> None:
    """Restore detached-window state and geometries for Plots, 3D, and Imaging."""
    window._act_detach_plots.setChecked(workspace.plots_detached)
    if workspace.plots_detached and not workspace.plots_geometry.isEmpty():
        detached = window._detached_plot_window
        if detached is not None:
            detached.restoreGeometry(workspace.plots_geometry)
            window._bring_onto_screen(detached)

    act_3d = getattr(window, "_act_detach_3d", None)
    if act_3d is not None:
        act_3d.setChecked(workspace.tracking_3d_detached)
    if workspace.tracking_3d_detached and not workspace.tracking_3d_geometry.isEmpty():
        det_3d = window.panel_detachment.tracking_3d_window
        if det_3d is not None:
            det_3d.restoreGeometry(workspace.tracking_3d_geometry)
            window._bring_onto_screen(det_3d)

    act_img = getattr(window, "_act_detach_imaging", None)
    if act_img is not None:
        act_img.setChecked(workspace.imaging_detached)
    if workspace.imaging_detached and not workspace.imaging_geometry.isEmpty():
        det_img = window.panel_detachment.imaging_window
        if det_img is not None:
            det_img.restoreGeometry(workspace.imaging_geometry)
            window._bring_onto_screen(det_img)

    detachment = window.panel_detachment
    for existing_cam in list(detachment.camera_windows):
        if existing_cam not in workspace.detached_cameras:
            detachment.set_camera_detached(existing_cam, False)
    loaded_cams = set(window.video_grid.pane_paths())
    for cam_path, cam_geom in workspace.detached_cameras.items():
        if cam_path in loaded_cams:
            detachment.set_camera_detached(cam_path, True)
            cam_dlg = detachment.camera_windows.get(cam_path)
            if cam_dlg is not None and not cam_geom.isEmpty():
                cam_dlg.restoreGeometry(cam_geom)
                window._bring_onto_screen(cam_dlg)

    for existing_idx in list(detachment.inspector_windows):
        if existing_idx not in workspace.popped_inspector_pages:
            detachment.return_inspector_page(existing_idx)
    for page_idx, page_geom in workspace.popped_inspector_pages.items():
        detachment.pop_out_inspector_page(page_idx)
        page_dlg = detachment.inspector_windows.get(page_idx)
        if page_dlg is not None and not page_geom.isEmpty():
            page_dlg.restoreGeometry(page_geom)
            window._bring_onto_screen(page_dlg)


def _apply_canvas_and_plot_prefs(window: MainWindow, workspace: Workspace) -> None:
    from avialsync.ui.tracking_skeleton import BoneMode

    set_grid = getattr(window.video_grid, "set_grid_mode", None)
    if callable(set_grid):
        set_grid(workspace.grid_mode)
    act_grid = getattr(window, "_act_grid_view", None)
    if act_grid is not None:
        blocked = act_grid.blockSignals(True)
        act_grid.setChecked(workspace.grid_mode)
        act_grid.blockSignals(blocked)
    if workspace.bone_mode:
        for candidate in BoneMode:
            if candidate.value == workspace.bone_mode:
                window.tracking_3d_pane.set_bone_mode(candidate)
                break
    bone_spin = getattr(window.tracking_3d_pane, "bone_thickness", None)
    if workspace.bone_thickness > 0 and bone_spin is not None:
        bone_spin.setValue(float(workspace.bone_thickness))
    set_row_h = getattr(window.plot_pane, "set_row_height", None)
    if workspace.plot_row_height > 0 and callable(set_row_h):
        set_row_h(workspace.plot_row_height)


def apply(window: MainWindow, workspace: Workspace) -> None:
    """Put the window into *workspace* and re-assert splitter invariants."""
    if workspace.geometry:
        window.restoreGeometry(workspace.geometry)

    for name, state in workspace.splitters.items():
        splitter = getattr(window, name, None)
        if splitter is not None and state:
            splitter.restoreState(state)
    if not workspace.dock_state.isEmpty():
        apply_dock_state(window, window.inspector_dock, workspace.dock_state)
    elif workspace.legacy_inspector_width:
        window.resizeDocks(
            [window.inspector_dock],
            [default_dock_width(window._left_tabs, workspace.legacy_inspector_width)],
            Qt.Orientation.Horizontal,
        )

    _apply_detached_panes(window, workspace)
    tab_count = window._left_tabs.count()
    window._left_tabs.setCurrentIndex(max(0, min(workspace.inspector_tab, tab_count - 1)))

    if workspace.camera_order:
        window.video_grid.reorder_panes(workspace.camera_order)
        window.sidebar.reorder_videos(workspace.camera_order)
    window.video_grid.reset_all_views()
    if workspace.camera_views:
        window.video_grid.apply_camera_views(workspace.camera_views)
    else:
        window.video_grid.clear_camera_views()
    if workspace.view_3d:
        window.tracking_3d_pane.set_view_orientation(workspace.view_3d)
    _apply_canvas_and_plot_prefs(window, workspace)
    window.plot_pane.set_view_mode(workspace.plot_view_mode)
    pinned_set = set(workspace.pinned_channels)
    for ch in list(window.plot_pane.channels):
        key = ChannelKey(str(ch.reader.source_id), str(ch.name))
        if ch.pinned and key not in pinned_set:
            window.plot_pane.set_channel_pinned(key, False)
    for src, ch_name in workspace.pinned_channels:
        window.plot_pane.set_channel_pinned(ChannelKey(src, ch_name), True)

    window._enforce_splitter_policy()
    window._repair_collapsed_panes()
    window._pane_proportions.record_all()


def save(name: str, workspace: Workspace) -> None:
    """Store *workspace* under *name*, replacing any previous one."""
    if not name.strip():
        return
    store = _store()
    store.beginGroup(f"{_GROUP}/{name.strip()}")
    store.setValue("geometry", workspace.geometry)
    for splitter_name, state in workspace.splitters.items():
        store.setValue(f"splitter_{splitter_name}", state)
    store.setValue("inspector_tab", workspace.inspector_tab)
    store.setValue("plots_detached", workspace.plots_detached)
    store.setValue("plots_geometry", workspace.plots_geometry)
    store.setValue("dock_state", workspace.dock_state)
    store.setValue("tracking_3d_detached", workspace.tracking_3d_detached)
    store.setValue("tracking_3d_geometry", workspace.tracking_3d_geometry)
    store.setValue("imaging_detached", workspace.imaging_detached)
    store.setValue("imaging_geometry", workspace.imaging_geometry)
    store.setValue("camera_order_json", json.dumps(list(workspace.camera_order)))
    store.setValue("camera_views_json", json.dumps(workspace.camera_views))
    store.setValue("view_3d_json", json.dumps(workspace.view_3d))
    store.setValue("plot_view_mode", workspace.plot_view_mode)
    store.setValue(
        "pinned_channels_json",
        json.dumps([list(pair) for pair in workspace.pinned_channels]),
    )
    store.setValue("detached_cameras_json", encode_geometry_map(workspace.detached_cameras))
    store.setValue("popped_inspector_json", encode_geometry_map(workspace.popped_inspector_pages))
    store.setValue("grid_mode", workspace.grid_mode)
    store.setValue("bone_mode", workspace.bone_mode)
    store.setValue("bone_thickness", workspace.bone_thickness)
    store.setValue("plot_row_height", workspace.plot_row_height)
    store.endGroup()


def load(name: str) -> Workspace | None:
    """The workspace stored under *name*, or ``None``."""
    store = _store()
    store.beginGroup(f"{_GROUP}/{name}")
    try:
        geometry = store.value("geometry")
        if geometry is None:
            return None
        splitters = {}
        for splitter_name in _SPLITTERS:
            state = store.value(f"splitter_{splitter_name}")
            if state is not None:
                splitters[splitter_name] = state
        docks = _as_bytes(store.value("dock_state", QByteArray()))
        legacy = store.value(f"splitter_{_LEGACY_INSPECTOR}")
        legacy_width = (
            inspector_width_from_splitter_state(legacy)
            if docks.isEmpty() and isinstance(legacy, QByteArray)
            else None
        )
        raw_mode = store.value("plot_view_mode", "stacked")
        plot_mode = str(raw_mode) if isinstance(raw_mode, str) and raw_mode else "stacked"
        return Workspace(
            geometry=geometry,
            splitters=splitters,
            inspector_tab=_as_int(store.value("inspector_tab", 0)),
            plots_detached=_as_bool(store.value("plots_detached", False)),
            plots_geometry=_as_bytes(store.value("plots_geometry", QByteArray())),
            dock_state=docks,
            legacy_inspector_width=legacy_width,
            tracking_3d_detached=_as_bool(store.value("tracking_3d_detached", False)),
            tracking_3d_geometry=_as_bytes(store.value("tracking_3d_geometry", QByteArray())),
            imaging_detached=_as_bool(store.value("imaging_detached", False)),
            imaging_geometry=_as_bytes(store.value("imaging_geometry", QByteArray())),
            camera_order=tuple(_as_json_list(store.value("camera_order_json", ""))),
            camera_views=_as_camera_views(store.value("camera_views_json", "")),
            view_3d=_as_json_dict(store.value("view_3d_json", "")),
            plot_view_mode=plot_mode,
            pinned_channels=_as_pinned_channels(store.value("pinned_channels_json", "")),
            detached_cameras=decode_geometry_map(store.value("detached_cameras_json", "")),
            popped_inspector_pages=decode_int_geometry_map(
                store.value("popped_inspector_json", "")
            ),
            grid_mode=_as_bool(store.value("grid_mode", False)),
            bone_mode=str(store.value("bone_mode", "") or ""),
            bone_thickness=_as_int(store.value("bone_thickness", 0)),
            plot_row_height=_as_int(store.value("plot_row_height", 0)),
        )
    finally:
        store.endGroup()


def names() -> list[str]:
    """Every saved workspace name, sorted."""
    store = _store()
    store.beginGroup(_GROUP)
    try:
        return sorted(store.childGroups())
    finally:
        store.endGroup()


def remove(name: str) -> None:
    _store().remove(f"{_GROUP}/{name}")


# ── View → Workspace commands ────────────────────────────────


def rebuild_menu(window: MainWindow) -> None:
    """Regenerate the Workspace menu from what is actually stored."""
    menu = window._workspace_menu
    menu.clear()
    saved = names()
    if saved:
        for name in saved:
            act = menu.addAction(name)
            act.triggered.connect(lambda _c, n=name: apply_named(window, n))
    else:
        act = menu.addAction(tr("(no saved layouts)"))
        act.setEnabled(False)
    menu.addSeparator()
    act = menu.addAction(tr("Save Current Layout…"))
    act.triggered.connect(lambda: save_current(window))
    if saved:
        act = menu.addAction(tr("Delete Layout…"))
        act.triggered.connect(lambda: delete_one(window))


def save_current(window: MainWindow) -> None:
    """Name the current arrangement and store it."""
    name, accepted = QInputDialog.getText(window, tr("Save Layout"), tr("Name this layout:"))
    if not accepted or not name.strip():
        return
    save(name, capture(window))
    rebuild_menu(window)
    window.notifications.show_success(tr("Layout saved as “{name}”.").format(name=name.strip()))


def apply_named(window: MainWindow, name: str) -> None:
    """Arrange the window as the stored layout *name*."""
    workspace = load(name)
    if workspace is None:
        window.notifications.show_warning(
            tr("Layout “{name}” is no longer stored.").format(name=name)
        )
        rebuild_menu(window)
        return
    apply(window, workspace)


def delete_one(window: MainWindow) -> None:
    """Delete a saved layout, and offer it back for as long as the message shows.

    The deletion happens and the layout is offered back under Undo on the
    notification strip rather than behind an "are you sure?" gate: never
    block, always inform.
    """
    saved = names()
    if not saved:
        return
    name, accepted = QInputDialog.getItem(
        window, tr("Delete Layout"), tr("Layout:"), saved, 0, False
    )
    if not (accepted and name):
        return
    removed = load(name)
    remove(name)
    rebuild_menu(window)
    if removed is None:
        window.notifications.show_warning(tr("Layout “{name}” was already gone.").format(name=name))
        return

    def _restore() -> None:
        save(name, removed)
        rebuild_menu(window)
        window.notifications.show_success(tr("Layout “{name}” is back.").format(name=name))

    window.notifications.show_warning(
        tr("Deleted layout “{name}”.").format(name=name),
        action_label=tr("Undo"),
        on_action=_restore,
    )
