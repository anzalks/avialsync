"""Session save/save-as, open-folder, recent-files cleanup, and v15 extras."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

from PySide6.QtWidgets import QFileDialog

from avialsync.core.session import SessionState
from avialsync.ui.export_destinations import default_recording_folder
from avialsync.ui.i18n import tr
from avialsync.ui.physical_pose_export_ui import (
    physical_pose_state,
    restore_physical_pose_mappings,
    serialize_physical_pose_mappings,
)
from avialsync.ui.recent_files import clear_recent, get_recent
from avialsync.ui.tracking_skeleton import BoneMode

if TYPE_CHECKING:
    from avialsync.ui.main_window import MainWindow


def open_folder_prompt(window: MainWindow) -> None:
    """Ask for a recording or session directory and route it through ``window.open_path``."""
    start_dir = str(default_recording_folder(window))
    chosen = QFileDialog.getExistingDirectory(window, tr("Open Folder"), start_dir)
    if chosen:
        window.open_path(Path(chosen))


def save_session_in_place_or_prompt(window: MainWindow) -> None:
    """Save in-place when the session already has a `.avv` path; otherwise prompt."""
    current = window.session_runtime.path
    if current is not None:
        window._start_session_save(current, is_autosave=False)
        return
    save_session_as(window)


def save_session_as(window: MainWindow) -> None:
    """Always prompt for a new `.avv` destination, defaulting to the recording folder."""
    current = window.session_runtime.path
    default_target = (
        current if current is not None else default_recording_folder(window) / "session.avv"
    )
    chosen, _ = QFileDialog.getSaveFileName(
        window,
        tr("Save Session As"),
        str(default_target),
        tr("AvialSync Session (*.avv)"),
    )
    if not chosen:
        return
    if not chosen.endswith(".avv"):
        chosen += ".avv"
    window._start_session_save(Path(chosen), is_autosave=False)


def open_session_prompt(window: MainWindow) -> None:
    """Prompt to open a saved `.avv` session, starting in the active or recent folder."""
    recent = get_recent()
    start_dir = ""
    for candidate in recent:
        parent = Path(candidate).parent
        if parent.is_dir():
            start_dir = str(parent)
            break
    if not start_dir:
        start_dir = str(default_recording_folder(window))
    chosen, _ = QFileDialog.getOpenFileName(
        window,
        tr("Open Session"),
        start_dir,
        tr("AvialSync Session (*.avv)"),
    )
    if chosen:
        window._start_session_load(Path(chosen))


def populate_recent_menu(window: MainWindow) -> None:
    """Rebuild ``File -> Recent Sessions`` with a ``Clear Recent Sessions`` command."""
    window._recent_menu.clear()
    recent = get_recent()
    empty = getattr(window, "empty_state", None)
    if not recent:
        act = window._recent_menu.addAction(tr("(no recent files)"))
        act.setEnabled(False)
        if empty is not None and hasattr(empty, "refresh_dynamic_buttons"):
            empty.refresh_dynamic_buttons()
        return
    for rpath in recent:
        act = window._recent_menu.addAction(Path(rpath).name.replace("&", "&&"))
        act.setToolTip(rpath)
        act.triggered.connect(lambda _checked=False, p=rpath: window._open_recent(p))
    window._recent_menu.addSeparator()
    clear_act = window._recent_menu.addAction(tr("Clear Recent Sessions"))
    clear_act.setToolTip(tr("Remove all entries from the Recent Sessions menu"))
    clear_act.triggered.connect(lambda: _clear_and_rebuild_recent(window))
    if empty is not None and hasattr(empty, "refresh_dynamic_buttons"):
        empty.refresh_dynamic_buttons()


def _clear_and_rebuild_recent(window: MainWindow) -> None:
    clear_recent()
    populate_recent_menu(window)


def collect_session_extras(window: MainWindow) -> dict[str, Any]:
    """Capture Wave 1 v15 SessionState fields defensively from live UI components."""
    ethogram_slots: list[dict[str, Any]] = []
    changes_panel = getattr(window, "changes_panel", None)
    bar = getattr(changes_panel, "ethogram_bar", None) if changes_panel is not None else None
    to_records = getattr(bar, "to_records", None)
    if callable(to_records):
        raw_records = to_records()
        if isinstance(raw_records, list):
            ethogram_slots = [dict(item) for item in raw_records if isinstance(item, dict)]

    row_combo = getattr(window.plot_pane, "row_height_combo", None)
    row_height = (
        int(row_combo.currentData() or 0)
        if row_combo is not None
        else int(getattr(window.plot_pane, "_row_height", 0) or 0)
    )
    bone_mode_obj = getattr(window.tracking_3d_pane.canvas, "_bone_mode", BoneMode.AUTO)
    bone_mode_val = (
        str(bone_mode_obj.value) if isinstance(bone_mode_obj, BoneMode) else str(bone_mode_obj)
    )
    if bone_mode_val == BoneMode.AUTO.value:
        bone_mode_val = ""
    bone_spin = getattr(window.tracking_3d_pane, "bone_thickness", None)
    bone_thick = int(round(float(bone_spin.value()))) if bone_spin is not None else 0

    return {
        "physical_pose_mappings": serialize_physical_pose_mappings(window),
        "ethogram_slots": ethogram_slots,
        "grid_view": bool(window.video_grid.grid_mode),
        "plot_row_height": row_height,
        "bone_mode": bone_mode_val,
        "bone_thickness": bone_thick,
    }


def restore_session_extras(
    window: MainWindow, state: SessionState, relink_map: dict[str, str]
) -> None:
    """Restore Wave 1 v15 SessionState fields defensively onto live UI components."""
    restore_physical_pose_mappings(
        window, getattr(state, "physical_pose_mappings", None), relink_map
    )

    slots = getattr(state, "ethogram_slots", None)
    changes_panel = getattr(window, "changes_panel", None)
    bar = getattr(changes_panel, "ethogram_bar", None) if changes_panel is not None else None
    set_records = getattr(bar, "set_records", None)
    if callable(set_records) and isinstance(slots, list) and slots:
        set_records(slots)

    grid_enabled = bool(getattr(state, "grid_view", False))
    window.video_grid.set_grid_mode(grid_enabled)
    grid_act = window.__dict__.get("_act_grid_view")
    if grid_act is not None:
        blocked = grid_act.blockSignals(True)
        grid_act.setChecked(grid_enabled)
        grid_act.blockSignals(blocked)

    row_h = int(getattr(state, "plot_row_height", 0) or 0)
    if row_h > 0:
        row_combo = getattr(window.plot_pane, "row_height_combo", None)
        if row_combo is not None:
            idx = row_combo.findData(row_h)
            if idx >= 0:
                row_combo.setCurrentIndex(idx)
        set_row_h = getattr(window.plot_pane, "set_row_height", None) or getattr(
            window.plot_pane, "_set_row_height", None
        )
        if callable(set_row_h):
            set_row_h(row_h)

    raw_bone = str(getattr(state, "bone_mode", "") or "")
    if raw_bone:
        for candidate in BoneMode:
            if candidate.value == raw_bone:
                window.tracking_3d_pane.set_bone_mode(candidate)
                break
    bone_thick = int(getattr(state, "bone_thickness", 0) or 0)
    bone_spin = getattr(window.tracking_3d_pane, "bone_thickness", None)
    if bone_thick > 0 and bone_spin is not None:
        bone_spin.setValue(float(bone_thick))


def reset_session_extras(window: MainWindow) -> None:
    """Reset v15 UI state on session reset."""
    st = physical_pose_state(window)
    st.selections.clear()
    st.active_source_id = ""
    st.live_result = None
    changes_panel = getattr(window, "changes_panel", None)
    bar = getattr(changes_panel, "ethogram_bar", None) if changes_panel is not None else None
    set_records = getattr(bar, "set_records", None)
    if callable(set_records):
        set_records([])
    window.video_grid.set_grid_mode(False)
    grid_act = window.__dict__.get("_act_grid_view")
    if grid_act is not None:
        blocked = grid_act.blockSignals(True)
        grid_act.setChecked(False)
        grid_act.blockSignals(blocked)
