"""Build the Align menu from live actions."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

from PySide6.QtGui import QAction, QKeySequence
from PySide6.QtWidgets import QMenu, QMenuBar

from avialsync.ui.i18n import tr

if TYPE_CHECKING:
    from avialsync.ui.main_window import MainWindow

Register = Callable[[QAction, str], QAction]


def _add_partner_action(window: MainWindow, menu: QMenu, register: Register) -> QAction:
    """Add the search for a recording made with the loaded one on another machine."""
    from avialsync.ui.controllers import pairing_controller

    action = menu.addAction(tr("Find Matching Recording…"))
    action.setToolTip(
        tr("Ask the session's plugin for the recording made with it, by recorded start time")
    )
    action.triggered.connect(lambda: pairing_controller.find_partner(window))
    register(action, "Align")
    window._require(
        action,
        lambda: pairing_controller.can_find_partner(window),
        tr("Load a session whose plugin can find a matching recording."),
    )
    return action


def build_align_menu(window: MainWindow, menu: QMenuBar, _reg: Register) -> QMenu:
    """Create this menu and connect its actions to the window."""
    # ── Align ─────────────────────────────────────────────────────
    # Promoted out of File. Alignment is not a file operation -- it is the
    # reason this application exists, and it sat between Open Sensor Data
    # and Save Session.
    window._align_menu = QMenu(tr("Align"), menu)
    window._align_menu.setToolTipsVisible(True)
    menu.addMenu(window._align_menu)
    window.__dict__.setdefault("_menus", []).append(window._align_menu)

    window._act_synchronize = window._align_menu.addAction(tr("Align recordings…"))
    act = window._act_synchronize
    act.setToolTip(tr("Preview timing from recorded signals, visible events or manual corrections"))
    act.triggered.connect(window._open_sync_wizard)
    _reg(act, "Align")
    window.sidebar.install_align_action(act)
    window._require(
        act,
        window._has_alignment_evidence,
        tr("Load two recordings to compare shared or visual events."),
    )

    window._act_find_partner = _add_partner_action(window, window._align_menu, _reg)

    act = window._align_menu.addAction(tr("Open Trigger Evidence…"))
    act.setToolTip(tr("Load a TTL or strobe file and say what each of its lines is"))
    act.triggered.connect(window._open_trigger_evidence)
    _reg(act, "Align")

    _add_camera_timing_action(window, window._align_menu, _reg)
    _add_report_action(window, window._align_menu, _reg)

    window._align_menu.addSeparator()
    _add_nudge_actions(window, window._align_menu, _reg)
    return window._align_menu


def _add_nudge_actions(window: MainWindow, menu: QMenu, register: Register) -> None:
    """Add keyboard-shortcutted alignment nudge actions."""
    from avialsync.ui.alignment_nudge import can_nudge_alignment

    act = menu.addAction(tr("Nudge selected source earlier"))
    act.setShortcut(QKeySequence("Ctrl+Shift+Left"))
    act.setToolTip(
        tr("Shift the selected source's alignment earlier on the master timeline (Ctrl+Shift+←)")
    )
    act.triggered.connect(lambda: window._nudge_alignment(+1))
    register(act, "Align")
    window._require(
        act,
        lambda: can_nudge_alignment(window),
        tr("Load a video, imaging stack, or sensor recording before nudging its alignment."),
    )

    act = menu.addAction(tr("Nudge selected source later"))
    act.setShortcut(QKeySequence("Ctrl+Shift+Right"))
    act.setToolTip(
        tr("Shift the selected source's alignment later on the master timeline (Ctrl+Shift+→)")
    )
    act.triggered.connect(lambda: window._nudge_alignment(-1))
    register(act, "Align")
    window._require(
        act,
        lambda: can_nudge_alignment(window),
        tr("Load a video, imaging stack, or sensor recording before nudging its alignment."),
    )


def _add_camera_timing_action(window: MainWindow, menu: QMenu, register: Register) -> QAction:
    """Add Align → Align Camera Frame Timings… for per-camera text/CSV timing files."""
    from avialsync.ui.camera_timing_dialog import open_camera_timing_dialog

    action = menu.addAction(tr("Align Camera Frame Timings…"))
    action.setToolTip(
        tr(
            "Align a camera's frames with an associated text or CSV frame-timing file "
            "(or revert to video container timestamps)"
        )
    )
    action.triggered.connect(lambda: open_camera_timing_dialog(window))
    register(action, "Align")
    window.__dict__["_act_camera_frame_timings"] = action
    window._require(
        action,
        lambda: bool(window.video_grid.pane_paths()),
        tr("Load a camera video before aligning its frame timings."),
    )
    return action


def _add_report_action(window: MainWindow, menu: QMenu, register: Register) -> None:
    """Use the same live accepted records for report availability and export."""
    from avialsync.ui.sync_review import export_report

    action = menu.addAction(tr("Export Alignment Report…"))
    action.setToolTip(tr("Save accepted alignment evidence and evaluated clock mappings as JSON"))
    action.triggered.connect(lambda: export_report(window))
    register(action, "Align")
    window._require(
        action,
        window.has_alignment_records,
        tr("Accept an alignment before exporting its report."),
    )
