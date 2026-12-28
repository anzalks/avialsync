"""Build the Edit menu from live actions."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

from PySide6.QtGui import QAction, QKeySequence
from PySide6.QtWidgets import QMenu, QMenuBar

from avialsync.ui import ethogram_bar, pose_suspects
from avialsync.ui.controllers import custom_marker_controller, identity_view
from avialsync.ui.i18n import tr
from avialsync.ui.physical_pose_export_ui import can_map_physical_pose
from avialsync.ui.prop_tracking_dialog import open_prop_tracking_dialog
from avialsync.ui.prop_tracking_export import can_pick_prop_features
from avialsync.ui.reprojected_pose_export import can_pick_reprojection_markers
from avialsync.ui.reprojection_markers_dialog import open_reprojection_markers_dialog
from avialsync.ui.undo_adapter import install_edit_menu

if TYPE_CHECKING:
    from avialsync.ui.main_window import MainWindow

Register = Callable[[QAction, str], QAction]


def build_edit_menu(window: MainWindow, menu: QMenuBar, _reg: Register) -> QMenu:
    """Create undo and editing actions from live commands."""
    window._edit_menu = QMenu(tr("Edit"), menu)
    window._edit_menu.setToolTipsVisible(True)
    menu.addMenu(window._edit_menu)
    window.__dict__.setdefault("_menus", []).append(window._edit_menu)
    window._undo_actions = install_edit_menu(window, window._edit_menu)
    _reg(window._undo_actions.undo_action, "Edit")
    _reg(window._undo_actions.redo_action, "Edit")
    _edit_tracking(window, window._edit_menu, _reg)
    _edit_suspects(window, window._edit_menu, _reg)
    _edit_geometry(window, window._edit_menu, _reg)
    _edit_props(window, window._edit_menu, _reg)
    _edit_annotations(window, window._edit_menu, _reg)
    return window._edit_menu


def _edit_tracking(window: MainWindow, edit_menu: QMenu, _reg: Register) -> None:
    """Add point and identity repair commands."""
    # Fix Tracker. One QAction drives both the menu entry and the button in
    # the Data Streams header, so the label, the shortcut, and the checked
    # state have a single author.
    window._edit_menu.addSeparator()
    window._act_fix_tracker = window._edit_menu.addAction(tr("Fix Tracker"))
    window._act_fix_tracker.setCheckable(True)
    window._act_fix_tracker.setShortcut(QKeySequence("Ctrl+Shift+T"))
    window._act_fix_tracker.setToolTip(
        tr("Drag a tracked point where it belongs, in every video pane")
    )
    window._act_fix_tracker.toggled.connect(window._toggle_point_edit_mode)
    _reg(window._act_fix_tracker, "Edit")
    window.view_toolbar.install_fix_tracker_action(window._act_fix_tracker)
    window._require(
        window._act_fix_tracker,
        lambda: (
            window._act_fix_tracker.isChecked()
            or bool(identity_view.pose_sources(window))
            or any(bool(sources) for sources in window._overlay_sources.values())
        ),
        tr("Import 2D tracking before dragging tracked points into place."),
    )

    # Fix Identities: the other half of the same job. Fix Tracker moves a
    # coordinate the model got wrong; this fixes a *label* it got wrong,
    # which is one statement about every frame from there on.
    window._act_fix_identities = window._edit_menu.addAction(tr("Fix Identities…"))
    window._act_fix_identities.setToolTip(
        tr("Find and undo places where the tracker exchanged two labels")
    )
    window._act_fix_identities.triggered.connect(window._open_identity_panel)
    _reg(window._act_fix_identities, "Edit")
    window._require(
        window._act_fix_identities,
        lambda: bool(identity_view.pose_sources(window)),
        tr("Import 2D tracking before fixing which point is which."),
    )


def _edit_suspects(window: MainWindow, edit_menu: QMenu, _reg: Register) -> None:
    """Jump between low-likelihood and velocity-spike pose frames."""
    window._act_prev_suspect = edit_menu.addAction(tr("Previous Suspect Frame"))
    window._act_prev_suspect.setShortcut(QKeySequence("Ctrl+["))
    window._act_prev_suspect.setToolTip(
        tr("Seek to the previous low-confidence or abrupt-jump pose frame (Ctrl+[)")
    )
    window._act_prev_suspect.triggered.connect(lambda: pose_suspects.jump_suspect_frame(window, -1))
    window._require(
        window._act_prev_suspect,
        lambda: bool(window._pose_schemas),
        tr("Import 2D tracking before stepping through suspect pose frames."),
    )
    _reg(window._act_prev_suspect, "Edit")

    window._act_next_suspect = edit_menu.addAction(tr("Next Suspect Frame"))
    window._act_next_suspect.setShortcut(QKeySequence("Ctrl+]"))
    window._act_next_suspect.setToolTip(
        tr("Seek to the next low-confidence or abrupt-jump pose frame (Ctrl+])")
    )
    window._act_next_suspect.triggered.connect(lambda: pose_suspects.jump_suspect_frame(window, 1))
    window._require(
        window._act_next_suspect,
        lambda: bool(window._pose_schemas),
        tr("Import 2D tracking before stepping through suspect pose frames."),
    )
    _reg(window._act_next_suspect, "Edit")


def _edit_geometry(window: MainWindow, edit_menu: QMenu, _reg: Register) -> None:
    """Add 3D marker and wheel placement commands."""
    # Add 3D Marker: name a point, click it in every camera, triangulate.
    # Checked while a placement is in progress; unchecking cancels it. Same
    # one-QAction-drives-menu-and-button shape as Fix Tracker.
    window._act_add_marker = window._edit_menu.addAction(tr("Add 3D Marker"))
    window._act_add_marker.setCheckable(True)
    window._act_add_marker.setToolTip(
        tr("Name a new marker and click it once in each camera to place it in 3D")
    )
    window._act_add_marker.toggled.connect(
        lambda checked: custom_marker_controller.toggled(window, checked)
    )
    window._require(
        window._act_add_marker,
        lambda: len(window.video_grid.pane_paths()) >= 2,
        tr("Load at least two camera videos to place a 3D marker"),
    )
    _reg(window._act_add_marker, "Edit")
    window.view_toolbar.install_add_marker_action(window._act_add_marker)

    window._act_pick_reprojection_markers = edit_menu.addAction(tr("Pick Reprojection Markers…"))
    window._act_pick_reprojection_markers.setToolTip(
        tr("Choose which 3D markers are reprojected onto each camera view and exported")
    )
    window._act_pick_reprojection_markers.triggered.connect(
        lambda: open_reprojection_markers_dialog(window)
    )
    window._require(
        window._act_pick_reprojection_markers,
        lambda: can_pick_reprojection_markers(window),
        tr("Load 3D tracking and calibrated camera videos before picking reprojection markers."),
    )
    _reg(window._act_pick_reprojection_markers, "Edit")


def _edit_props(window: MainWindow, edit_menu: QMenu, _reg: Register) -> None:
    """Add physical prop inspector and prop feature selection commands."""
    window._act_add_prop = edit_menu.addAction(tr("Add Physical Prop…"))
    window._act_add_prop.setToolTip(tr("Open the physical props inspector"))
    window._act_add_prop.triggered.connect(window.props_app.show)
    _reg(window._act_add_prop, "Edit")

    window._act_pick_prop_features = edit_menu.addAction(tr("Pick Prop Tracking Features…"))
    window._act_pick_prop_features.setToolTip(
        tr("Choose which 3D/2D physical-prop landmarks and derived channels to export")
    )
    window._act_pick_prop_features.triggered.connect(lambda: open_prop_tracking_dialog(window))
    window._require(
        window._act_pick_prop_features,
        lambda: can_pick_prop_features(window),
        tr("Add a physical prop and load a camera video or 3D tracking source first."),
    )
    _reg(window._act_pick_prop_features, "Edit")
    if window.props_app.panel is not None:
        window.props_app.panel.install_prop_features_action(window._act_pick_prop_features)
    _edit_rois_and_analyzers(window, edit_menu, _reg)


def _edit_rois_and_analyzers(window: MainWindow, edit_menu: QMenu, _reg: Register) -> None:
    """Add ROI, physical space calibration, physical pose mapping, and analyzer commands."""
    window._act_edit_rois = edit_menu.addAction(tr("Arena ROIs && Masks…"))
    window._act_edit_rois.setProperty("av_id", "edit_arena_rois_masks")
    window._act_edit_rois.setToolTip(
        tr("Draw 2D arena boundaries, multi-well grids, operant regions, and exclusion masks")
    )
    window._act_edit_rois.triggered.connect(lambda: window.roi_tool.open_dialog())
    window._require(
        window._act_edit_rois,
        lambda: bool(window.video_grid.pane_paths()),
        tr("Load at least one camera video before editing arena ROIs and masks."),
    )
    _reg(window._act_edit_rois, "Edit")

    window._act_calibrate_roi = edit_menu.addAction(tr("Calibrate Physical Space from ROI…"))
    window._act_calibrate_roi.setToolTip(
        tr("Click ROI or arena landmarks to calibrate physical scale, homography, or 3D camera")
    )
    window._act_calibrate_roi.triggered.connect(lambda: window.roi_tool.open_calibration_dialog())
    window._require(
        window._act_calibrate_roi,
        lambda: bool(window.video_grid.pane_paths()),
        tr("Load at least one camera video before calibrating physical space from an ROI."),
    )
    _reg(window._act_calibrate_roi, "Edit")

    window._act_map_physical_pose = edit_menu.addAction(tr("Map Tracking to Physical Space…"))
    window._act_map_physical_pose.setToolTip(
        tr("Map 2D or 3D tracking into calibrated physical space, body form, plots, and 3D view")
    )
    window._act_map_physical_pose.triggered.connect(
        lambda: window.roi_tool.open_physical_pose_dialog()
    )
    window._require(
        window._act_map_physical_pose,
        lambda: can_map_physical_pose(window),
        tr("Load 2D or 3D tracking and apply an ROI physical calibration or Arena prop first."),
    )
    _reg(window._act_map_physical_pose, "Edit")
    if window.props_app.panel is not None:
        window.props_app.panel.install_roi_calibration_action(window._act_calibrate_roi)
        window.props_app.panel.install_physical_pose_action(window._act_map_physical_pose)

    window._act_run_analyzer = edit_menu.addAction(tr("Run Video Tracker / Analyzer…"))
    window._act_run_analyzer.setToolTip(
        tr("Run an enabled classical particle tracker or video analyzer plugin in the background")
    )
    window._act_run_analyzer.triggered.connect(lambda: window.analyzer_host.open_dialog())
    window._require(
        window._act_run_analyzer,
        lambda: bool(window.video_grid.pane_paths()) and bool(window.registry.analyzers()),
        tr("Load a camera video and enable a video analyzer plugin first."),
    )
    _reg(window._act_run_analyzer, "Edit")


def _edit_annotations(window: MainWindow, edit_menu: QMenu, _reg: Register) -> None:
    """Range annotation and marker navigation commands."""
    edit_menu.addSeparator()
    window._act_mark_range = edit_menu.addAction(tr("Mark A–B Range"))
    window._act_mark_range.setShortcut(QKeySequence("Shift+M"))
    window._act_mark_range.setToolTip(
        tr("Create a range annotation spanning the current A–B loop (Shift+M)")
    )
    window._act_mark_range.triggered.connect(lambda: ethogram_bar.mark_ab_range(window))
    window._require(
        window._act_mark_range,
        lambda: window.transport.ab_range() is not None,
        tr("Set loop in and out points (I and O) before marking an A–B range."),
    )
    _reg(window._act_mark_range, "Marking")

    window._act_prev_marker = edit_menu.addAction(tr("Previous Marker"))
    window._act_prev_marker.setShortcut(QKeySequence("Alt+Left"))
    window._act_prev_marker.setToolTip(tr("Seek to the previous annotation marker (Alt+←)"))
    window._act_prev_marker.triggered.connect(lambda: ethogram_bar.jump_to_marker(window, -1))
    window._require(
        window._act_prev_marker,
        lambda: bool(window.annotation_store.markers),
        tr("Add at least one marker before jumping between markers."),
    )
    _reg(window._act_prev_marker, "Marking")

    window._act_next_marker = edit_menu.addAction(tr("Next Marker"))
    window._act_next_marker.setShortcut(QKeySequence("Alt+Right"))
    window._act_next_marker.setToolTip(tr("Seek to the next annotation marker (Alt+→)"))
    window._act_next_marker.triggered.connect(lambda: ethogram_bar.jump_to_marker(window, 1))
    window._require(
        window._act_next_marker,
        lambda: bool(window.annotation_store.markers),
        tr("Add at least one marker before jumping between markers."),
    )
    _reg(window._act_next_marker, "Marking")
