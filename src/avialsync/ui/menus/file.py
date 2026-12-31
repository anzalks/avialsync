"""Build the File menu from live actions."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

from PySide6.QtGui import QAction, QKeySequence
from PySide6.QtWidgets import QMenu, QMenuBar

from avialsync.ui import annotation_grid_export
from avialsync.ui.feedback.cache_indicator import is_measuring
from avialsync.ui.i18n import tr
from avialsync.ui.physical_pose_export_ui import can_export_physical_pose
from avialsync.ui.prop_tracking_export import can_export_prop_tracking
from avialsync.ui.reprojected_pose_export import can_export_reprojected_pose
from avialsync.ui.stimulus_grid_sources import has_annotation_grid_inputs, has_stimulus_inputs

if TYPE_CHECKING:
    from avialsync.ui.main_window import MainWindow

Register = Callable[[QAction, str], QAction]


def _attach_menu(window: MainWindow, parent: QMenuBar | QMenu, sub: QMenu) -> QMenu:
    """Add *sub* to *parent* and retain a Python reference on *window*."""
    sub.setToolTipsVisible(True)
    parent.addMenu(sub)
    window.__dict__.setdefault("_menus", []).append(sub)
    return sub


def build_file_menu(window: MainWindow, menu: QMenuBar, _reg: Register) -> QMenu:
    """Create File actions in their original order."""
    file_menu = _attach_menu(window, menu, QMenu(tr("File"), menu))
    file_menu.aboutToShow.connect(window._refresh_action_availability)
    _file_open(window, file_menu, _reg)
    _file_reset(window, file_menu, _reg)
    _file_changes(window, file_menu, _reg)
    _file_exports(window, file_menu, _reg)
    _file_cache(window, file_menu, _reg)
    _file_application(window, file_menu, _reg)
    return file_menu


def _file_open(window: MainWindow, file_menu: QMenu, _reg: Register) -> None:
    """Open recordings, sessions, and recovery snapshots."""
    # Ctrl+Shift+V (not Ctrl+V — system Paste collision)
    window._act_open_video = file_menu.addAction(tr("Open Videos…"))
    act = window._act_open_video
    # Renamed from "Open Video(s)…"; keep that label's id so a remapped
    # shortcut survives the rename.
    act.setProperty("av_id", "file_open_video_s")
    act.setShortcut(QKeySequence("Ctrl+Shift+V"))
    act.setToolTip(tr("Open one or more camera video files on the master timeline (Ctrl+Shift+V)"))
    act.triggered.connect(window._open_video)
    _reg(act, "File")

    # Ctrl+Shift+D (not Ctrl+D — bookmark/dock collision)
    window._act_open_sensor = file_menu.addAction(tr("Open Sensor/Ephys Data…"))
    act = window._act_open_sensor
    act.setShortcut(QKeySequence("Ctrl+Shift+D"))
    act.setToolTip(tr("Open CSV, electrophysiology, tracking or NWB files"))
    act.triggered.connect(window._open_data)
    _reg(act, "File")

    _file_dandi(window, file_menu, _reg)
    _file_imaging(window, file_menu, _reg)

    from avialsync.ui.session_extras import open_folder_prompt

    open_folder = file_menu.addAction(tr("Open Folder…"))
    open_folder.setShortcut(QKeySequence("Ctrl+Shift+O"))
    open_folder.setToolTip(
        tr("Scan and open a recording or session folder on the master timeline (Ctrl+Shift+O)")
    )
    open_folder.triggered.connect(lambda: open_folder_prompt(window))
    _reg(open_folder, "File")
    window.__dict__["_act_open_folder"] = open_folder

    file_menu.addSeparator()
    _file_session(window, file_menu, _reg)


def _file_session(window: MainWindow, file_menu: QMenu, _reg: Register) -> None:
    """Save, open, or recover session snapshots."""
    from avialsync.ui.session_extras import save_session_as

    window._act_save_session = file_menu.addAction(tr("Save Session…"))
    act = window._act_save_session
    act.setShortcut(QKeySequence(QKeySequence.StandardKey.Save))
    act.setToolTip(
        tr("Save loaded sources, alignment, overlays, and annotations to the current .avv file")
    )
    act.triggered.connect(window._save_session)
    _reg(act, "File")
    window._require(
        act,
        window._anything_loaded,
        tr("Open a recording first — an empty workspace has nothing to save."),
    )

    save_as = file_menu.addAction(tr("Save Session As…"))
    seen_save_as: list[QKeySequence] = []
    for seq in (
        QKeySequence(QKeySequence.StandardKey.SaveAs),
        QKeySequence("Ctrl+Shift+S"),
    ):
        if not seq.isEmpty() and all(seq.toString() != s.toString() for s in seen_save_as):
            seen_save_as.append(seq)
    save_as.setShortcuts(seen_save_as)
    save_as.setToolTip(tr("Save the current session to a new .avv file (Ctrl+Shift+S)"))
    save_as.triggered.connect(lambda: save_session_as(window))
    _reg(save_as, "File")
    window._require(
        save_as,
        window._anything_loaded,
        tr("Open a recording first — an empty workspace has nothing to save."),
    )
    window.__dict__["_act_save_session_as"] = save_as

    open_sess = file_menu.addAction(tr("Open Session…"))
    open_sess.setShortcut(QKeySequence(QKeySequence.StandardKey.Open))
    open_sess.setToolTip(tr("Open a saved AvialSync session (.avv) file"))
    open_sess.triggered.connect(window._open_session)
    _reg(open_sess, "File")
    window.sidebar.install_open_session_action(open_sess)
    window.__dict__["_act_open_session"] = open_sess

    recover_act = file_menu.addAction(tr("Recover Unsaved Work…"))
    recover_act.setToolTip(tr("Restore the automatic recovery snapshot from the previous session"))
    recover_act.triggered.connect(window._recover_unsaved_work)
    _reg(recover_act, "File")
    window._require(
        recover_act,
        lambda: window.session_runtime.pending_recovery is not None,
        tr("No unsaved work from a previous run was found to recover."),
    )
    window.__dict__["_act_recover_unsaved"] = recover_act


def _file_imaging(window: MainWindow, file_menu: QMenu, reg: Register) -> None:
    """Open imaging stacks: HDF5, TIFF, and NWB image series."""
    window._act_open_imaging = file_menu.addAction(tr("Open Imaging…"))
    act = window._act_open_imaging
    # Renamed from "Open 2P Imaging…": it opens one-photon, NWB and ROI-grid
    # stacks too. Keep that label's id so a remapped shortcut survives.
    act.setProperty("av_id", "file_open_2p_imaging")
    act.setToolTip(tr("Open an HDF5, TIFF or NWB imaging stack on the shared timeline"))
    act.triggered.connect(window._open_imaging)
    reg(act, "File")


def _file_dandi(window: MainWindow, file_menu: QMenu, reg: Register) -> None:
    """Expose streamed NWB assets through the ordinary file menu."""
    window._act_open_nwb = file_menu.addAction(tr("Open NWB…"))
    act = window._act_open_nwb
    # Renamed from "Open NWB from DANDI…": it opens local files too. Keep that
    # label's id so a remapped shortcut survives.
    act.setProperty("av_id", "file_open_nwb_from_dandi")
    act.setToolTip(tr("Open a local NWB file, or stream one from DANDI by its address"))
    act.triggered.connect(window._open_nwb)
    reg(act, "File")


def _file_reset(window: MainWindow, file_menu: QMenu, _reg: Register) -> None:
    """Reset Session, and the buttons that reach Open and Reset outside the menu.

    Reset had only a sidebar button with its own text, so it was the one
    workspace command the palette, the shortcut editor and the menu bar could
    not reach. It is undoable and never asks first.
    """
    window._act_reset_session = file_menu.addAction(tr("Reset Session"))
    act = window._act_reset_session
    act.setToolTip(tr("Close all loaded sources and start a fresh session (undoable)"))
    act.triggered.connect(window._reset_session)
    _reg(act, "File")
    window.sidebar.install_open_actions(window._act_open_video, window._act_open_sensor, act)
    window.sidebar.install_open_imaging_action(window._act_open_imaging)
    window.sidebar.install_open_nwb_action(window._act_open_nwb)
    # Empty pages offer the command that fills them.
    window.message_panel.install_empty_action(window._act_open_sensor)
    window.readout_panel.install_empty_action(window._act_open_sensor)
    file_menu.addSeparator()


def _file_changes(window: MainWindow, file_menu: QMenu, _reg: Register) -> None:
    """Offer change export and recent sessions."""
    file_menu.addSeparator()

    window._act_export_changes = file_menu.addAction(tr("Export Changes…"))
    act = window._act_export_changes
    act.setToolTip(
        tr("Export annotations, point corrections, identity swaps, and reprojected tracking")
    )
    act.triggered.connect(window._export_changes)
    window.changes_panel.set_export_action(act)
    window.export_panel.bind("changes", act)
    _reg(act, "File")
    window._require(
        act,
        lambda: (
            bool(window.annotation_store.markers)
            or len(window.point_edits) > 0
            or bool(window.identity_swaps.source_ids())
            or can_export_reprojected_pose(window)
            or can_export_prop_tracking(window)
            or can_export_physical_pose(window)
        ),
        tr(
            "Flag a frame, correct a tracked point, accept an identity swap, "
            "place a physical prop, or load calibrated 3D tracking first."
        ),
    )

    window._recent_menu = _attach_menu(window, file_menu, QMenu(tr("Recent Sessions"), file_menu))
    window._rebuild_recent_menu()

    file_menu.addSeparator()


def _file_exports(window: MainWindow, file_menu: QMenu, _reg: Register) -> None:
    """Offer media and data exports and proxy generation."""
    # Export Snapshot — Ctrl+E is the single authority; no duplicate QShortcut
    window._act_snapshot = file_menu.addAction(tr("Export Snapshot…"))
    window._act_snapshot.setShortcut(QKeySequence("Ctrl+E"))
    window._act_snapshot.setToolTip(
        tr("Export a publication figure of the current video frames and plots (Ctrl+E)")
    )
    window._act_snapshot.triggered.connect(window._export_snapshot)
    window.export_panel.bind("snapshot", window._act_snapshot)
    _reg(window._act_snapshot, "File")
    window.view_toolbar.install_snapshot_action(window._act_snapshot)
    window._require(
        window._act_snapshot,
        window._anything_loaded,
        tr("Load a video or a data file to have something to snapshot."),
    )

    act = file_menu.addAction(tr("Export Trimmed Video Clip…"))
    act.setToolTip(tr("Export frame-accurate trimmed video clips between the A–B loop markers"))
    act.triggered.connect(window._export_video_clip)
    window.export_panel.bind("clip", act)
    _reg(act, "File")
    window._require(
        act,
        lambda: bool(window.video_grid._paths) and window.transport.ab_range() is not None,
        tr("Load a video and mark an A/B loop — [ and ] set where a clip starts and ends."),
    )

    _file_grid_exports(window, file_menu, _reg)

    act = file_menu.addAction(tr("Export Data Slice…"))
    act.setToolTip(
        tr("Export plotted time-series channels over the full session or A–B range to CSV")
    )
    act.triggered.connect(window._export_data_slice)
    window.export_panel.bind("data-slice", act)
    _reg(act, "File")
    window._require(
        act,
        lambda: bool(window.plot_pane.channels),
        tr("Load sensor or ephys data to have a slice to export."),
    )

    act = file_menu.addAction(tr("Generate Proxy…"))
    act.setToolTip(tr("Generate a lightweight playback proxy video for smoother scrubbing"))
    act.triggered.connect(window._generate_proxy)
    _reg(act, "File")
    window._require(
        act,
        lambda: bool(window.video_grid._paths),
        tr("Load a video first — a proxy is a lighter copy of one."),
    )

    file_menu.addSeparator()


def _file_grid_exports(window: MainWindow, file_menu: QMenu, _reg: Register) -> None:
    """Register Stimulus Grid and Annotation Grid actions."""
    act = file_menu.addAction(tr("Export Stimulus Grid…"))
    act.setToolTip(tr("Export synchronized multi-event comparison grids or per-event clips"))
    act.triggered.connect(window._export_stimulus_grid)
    window.export_panel.bind("stimulus-grid", act)
    _reg(act, "File")
    window._require(
        act,
        lambda: has_stimulus_inputs(window),
        tr("Load a video or imaging stack and a sensor channel or TTL event source first."),
    )

    ann = file_menu.addAction(tr("Export Annotation Grid…"))
    ann.setToolTip(
        tr(
            "Export flagged frames and annotated segments as a comparison grid, "
            "per-event clips, or frame images"
        )
    )
    ann.triggered.connect(lambda: annotation_grid_export.export_annotation_grid(window))
    window.changes_panel.set_annotation_grid_action(ann)
    window.export_panel.bind("annotation-grid", ann)
    _reg(ann, "File")
    window._require(
        ann,
        lambda: has_annotation_grid_inputs(window),
        tr("Load a video or imaging stack and flag at least one frame or segment first."),
    )


def _file_cache(window: MainWindow, file_menu: QMenu, _reg: Register) -> None:
    """Offer deletion, trimming, and the cache folder."""
    from avialsync.ui.controllers import cache_controller

    def idle() -> bool:
        # A job may be writing into the cache, or a sidecar beside the data
        # that the reload would then read half-written. Measuring its size
        # writes nothing, and must not grey out the button beside the size.
        return not any(not is_measuring(job) for job in window._job_manager.jobs())

    cache_menu = _attach_menu(window, file_menu, QMenu(tr("Cache"), file_menu))
    # Opening the submenu re-answers its preconditions: a job may have finished
    # since File itself was opened.
    cache_menu.aboutToShow.connect(window._refresh_action_availability)

    act = cache_menu.addAction(tr("Delete Cache for This Trial"))
    trial_cache_tip = tr(
        "Delete the cached imports of every file in this trial's folder, then re-import it."
    )
    act.setToolTip(trial_cache_tip)
    act.setStatusTip(trial_cache_tip)
    act.triggered.connect(lambda: cache_controller.delete_trial_cache(window))
    _reg(act, "File")
    window._require(
        act,
        lambda: window._anything_loaded() and idle(),
        tr("Open a trial, and let background work finish — its cache is what this deletes."),
    )

    act = window._act_delete_all_cache = cache_menu.addAction(tr("Delete All Cache"))
    all_cache_tip = tr(
        "Delete every cached import. Recordings, corrections and sessions are not touched."
    )
    act.setToolTip(all_cache_tip)
    act.setStatusTip(all_cache_tip)
    act.triggered.connect(lambda: cache_controller.delete_all_cache(window))
    _reg(act, "File")
    window._require(
        act, idle, tr("Let background work finish first — it may be writing to the cache.")
    )

    act = cache_menu.addAction(tr("Trim Cache"))
    trim_tip = tr("Remove cached entries unused for 30 days or beyond 10 GB.")
    act.setToolTip(trim_tip)
    act.setStatusTip(trim_tip)
    act.triggered.connect(lambda: cache_controller.trim_cache(window))
    _reg(act, "File")
    window._require(
        act, idle, tr("Let background work finish first — it may be writing to the cache.")
    )

    act = cache_menu.addAction(tr("Show Cache Folder"))
    act.setToolTip(tr("Open the per-user binary cache folder in the system file manager"))
    act.triggered.connect(lambda: cache_controller.show_cache_folder(window))
    _reg(act, "File")

    file_menu.addSeparator()


def _file_application(window: MainWindow, file_menu: QMenu, _reg: Register) -> None:
    """Offer preferences and platform quit."""
    # Preferences stays in the File menu on every platform.
    # `PreferencesRole` moved it into the macOS application menu, which is
    # named after the running process -- so anyone who starts AvialSync
    # from a terminal or a conda env looks in "File", is told by our own
    # documentation to look in "File", and finds it under a menu called
    # "python". Cmd+, still works, and About and Quit keep their roles.
    act = file_menu.addAction(tr("Preferences…"))
    act.setShortcut(QKeySequence(QKeySequence.StandardKey.Preferences))
    act.setMenuRole(QAction.MenuRole.NoRole)
    act.setToolTip(tr("Configure appearance, overlays, caching, and session defaults"))
    act.triggered.connect(window._help_controller.show_preferences)
    _reg(act, "File")

    # Plugins: their folder, a reload, and a switch for each. Filled when
    # opened, so it lists what discovery found rather than what it had found
    # when the window was built.
    from avialsync.ui.controllers.plugin_controller import fill_plugin_menu, seed_plugin_menu

    def _register_plugin_actions(target_menu: QMenu) -> None:
        window._all_actions[:] = [
            item for item in window._all_actions if not item.property("av_plugin_dynamic")
        ]
        for plugin_act in target_menu.actions():
            if plugin_act.isSeparator() or not plugin_act.text():
                continue
            plugin_act.setProperty("av_plugin_dynamic", True)
            _reg(plugin_act, "File")

    def _refresh_plugins_menu(target_menu: QMenu) -> None:
        fill_plugin_menu(window, target_menu)
        _register_plugin_actions(target_menu)

    plugins_menu = _attach_menu(window, file_menu, QMenu(tr("Plugins"), file_menu))
    seed_plugin_menu(window, plugins_menu)
    _register_plugin_actions(plugins_menu)
    plugins_menu.aboutToShow.connect(lambda: _refresh_plugins_menu(plugins_menu))

    file_menu.addSeparator()

    # Quit — macOS QuitRole moves this to the app menu
    act = file_menu.addAction(tr("Quit"))
    act.setShortcut(QKeySequence(QKeySequence.StandardKey.Quit))
    act.setMenuRole(QAction.MenuRole.QuitRole)
    act.setToolTip(tr("Quit AvialSync (an automatic recovery snapshot is saved on exit)"))
    act.triggered.connect(window.close)
    _reg(act, "File")
