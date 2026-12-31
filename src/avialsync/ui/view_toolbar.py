"""The row under the video panes: what acts on the cameras and what is drawn on them.

Controls sit under the thing they act on. Flagging a frame, tracking
correction and hand-placed markers are all done on the video, and Snapshot, Fit All Videos
and Fullscreen change how the video is shown, so they live here -- not in the
Data Streams header, where they used to share one row with the lanes'
own controls.

Placement and toggles are :class:`~avialsync.ui.action_button.ActionButton`\\ s
on the Edit and View menus' own actions; the window installs those
once it has built its menus.
"""

from __future__ import annotations

from PySide6.QtCore import Signal
from PySide6.QtGui import QAction
from PySide6.QtWidgets import QHBoxLayout, QPushButton, QWidget

from avialsync.core.settings_schema import setting_for
from avialsync.ui.action_button import ActionButton, ActionCheckBox
from avialsync.ui.design_tokens import ControlRole, apply_role, spacing
from avialsync.ui.i18n import tr
from avialsync.ui.preferences_dialog import read_setting

__all__ = ["ViewToolbar"]


class ViewToolbar(QWidget):
    """Grid View, Flag Frame, Pan, Fix Tracker, Add 3D Marker | Snapshot, Fit All, Fullscreen."""

    flag_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setAccessibleName(tr("Video tools"))
        self.setAccessibleDescription(
            tr(
                "Arrange cameras, flag frames, pan, correct tracking, place markers, "
                "and change how the videos are shown"
            )
        )
        row = QHBoxLayout(self)
        row.setContentsMargins(spacing("xs"), spacing("xs"), spacing("xs"), spacing("xs"))
        row.setSpacing(spacing("s"))
        self._labels_shown = False
        # Grid View sits leftmost so layout arrangement starts the video tools row.
        self.grid_view_button = ActionButton(self)
        row.addWidget(self.grid_view_button)
        # Flag Frame marks the frame on screen: a video gesture, beside Grid View.
        self._flag_short_label = tr("Flag")
        self.flag_button = QPushButton(tr("Flag Frame"), self)
        self.flag_button.setToolTip(
            tr(
                "Flag the current frame across all cameras (M).\n"
                "Add a label or mark behavior segments (keys 1–9) in the Edits side menu."
            )
        )
        self.flag_button.setStatusTip(
            tr(
                "Flag the current frame (M) — label flags or use 1–9 behavior keys "
                "in the Edits side menu"
            )
        )
        # One look for the whole row: every video tool is a glyph.
        apply_role(self.flag_button, ControlRole.TOOL, "flag")
        self.flag_button.clicked.connect(self.flag_requested.emit)
        row.addWidget(self.flag_button)
        # Filled by the install_* methods once the window has built the
        # QActions; in the layout from the start so they do not shuffle the row.
        self.pan_button = ActionButton(self)
        self.fix_tracker_button = ActionButton(self)
        self.add_marker_button = ActionButton(self)
        # Driven by View -> Overlays -> Tracking points (Rule 15 single authority)
        # so the primary video tracking overlay switch sits directly under the cameras.
        self.tracking_points_box = ActionCheckBox(self)
        # Ticked, the panes draw what the model predicted instead of what the
        # accepted swaps make of it -- beside the other video controls, because
        # it changes what the video shows.
        self.original_tracker_box = ActionCheckBox(self)
        for button in (
            self.pan_button,
            self.fix_tracker_button,
            self.add_marker_button,
            self.tracking_points_box,
            self.original_tracker_box,
        ):
            row.addWidget(button)
        row.addStretch(1)
        # Glyph buttons on the menu's own actions, which retires the
        # exception that kept these two as text buttons of their own.
        self.snapshot_button = ActionButton(self)
        self.fit_videos_button = ActionButton(self)
        self.fullscreen_button = ActionButton(self)
        for button in (self.snapshot_button, self.fit_videos_button, self.fullscreen_button):
            row.addWidget(button)
        self.reload_preferences()

    def set_labels_shown(self, shown: bool) -> None:
        """Show or hide short text labels beside the video toolbar icons."""
        self._labels_shown = bool(shown)
        self.flag_button.setText(self._flag_short_label if self._labels_shown else "")
        for button in (
            self.grid_view_button,
            self.pan_button,
            self.fix_tracker_button,
            self.add_marker_button,
            self.snapshot_button,
            self.fit_videos_button,
            self.fullscreen_button,
        ):
            button.set_label_shown(self._labels_shown)

    def install_grid_view_action(self, action: QAction) -> None:
        """Show Grid View at the start of the toolbar, driven by View → Grid View."""
        self.grid_view_button.set_action(action)
        self.grid_view_button.set_icon_only("grid", tr("Grid"))
        self.grid_view_button.set_label_shown(self._labels_shown)
        self.grid_view_button.setAccessibleDescription(
            tr("Arrange camera videos in an NxN grid instead of a horizontal strip")
        )
        self.grid_view_button.setStatusTip(
            tr("Arrange camera videos in an NxN grid instead of a horizontal strip")
        )

    def install_pan_action(self, action: QAction) -> None:
        """Show the Pan toggle beside the video edit tools, driven by View → Pan Videos."""
        self.pan_button.set_action(action)
        self.pan_button.set_icon_only("pan", tr("Pan"))
        self.pan_button.set_label_shown(self._labels_shown)
        self.pan_button.setAccessibleDescription(
            tr(
                "Toggle left-drag panning on magnified camera views "
                "(Ctrl+left-drag and middle-drag also pan)"
            )
        )
        self.pan_button.setStatusTip(
            tr("Drag magnified camera views to pan (Ctrl+left-drag and middle-drag always pan)")
        )

    def reload_preferences(self) -> None:
        """Apply the ``interface/toolbar_labels`` preference."""
        setting = setting_for("interface/toolbar_labels")
        shown = bool(read_setting(setting)) if setting is not None else False
        self.set_labels_shown(shown)

    def install_snapshot_action(self, action: QAction) -> None:
        """Show Snapshot as a glyph, driven by File → Export Snapshot…."""
        self.snapshot_button.set_action(action)
        self.snapshot_button.set_icon_only("snapshot", tr("Snapshot"))
        self.snapshot_button.set_label_shown(self._labels_shown)
        self.snapshot_button.setAccessibleDescription(tr("Export a figure of the current moment"))
        self.snapshot_button.setStatusTip(tr("Export a figure of the current moment"))

    def install_fullscreen_action(self, action: QAction) -> None:
        """Show Fullscreen as a glyph, driven by View → Fullscreen."""
        self.fullscreen_button.set_action(action)
        self.fullscreen_button.set_icon_only("fullscreen", tr("Fullscreen"))
        self.fullscreen_button.set_label_shown(self._labels_shown)
        self.fullscreen_button.setAccessibleDescription(
            tr("Show the selected camera alone, or return to every camera")
        )
        self.fullscreen_button.setStatusTip(
            tr("Show the selected camera alone, or return to every camera")
        )

    def install_fix_tracker_action(self, action: QAction) -> None:
        """Show the Fix Tracker toggle, driven by the menu's own QAction."""
        self.fix_tracker_button.set_action(action)
        self.fix_tracker_button.set_icon_only("edit", tr("Fix Tracker"))
        self.fix_tracker_button.set_label_shown(self._labels_shown)
        self.fix_tracker_button.setAccessibleDescription(
            tr("Toggle dragging of tracked points in every video pane")
        )
        self.fix_tracker_button.setStatusTip(
            tr("Drag mis-tracked pose landmarks on any camera frame to correct them")
        )

    def install_tracking_points_action(self, action: QAction) -> None:
        """Show the Tracking points toggle under the cameras, driven by View → Overlays."""
        self.tracking_points_box.set_action(action)
        self.tracking_points_box.setAccessibleDescription(
            tr("Show or hide predicted tracking points drawn over the camera footage")
        )
        self.tracking_points_box.setStatusTip(
            tr("Show or hide predicted tracking points drawn over the camera footage")
        )

    def install_original_tracker_action(self, action: QAction) -> None:
        """Show the Show Original Tracking toggle, driven by the View menu's own QAction."""
        # No text of its own: the QAction's label is the one authority for what
        # this command is called, here and in the View menu.
        self.original_tracker_box.set_action(action)
        self.original_tracker_box.setAccessibleDescription(
            tr("Draw the tracking the model predicted, ignoring accepted identity swaps")
        )
        self.original_tracker_box.setStatusTip(
            tr("Compare the raw model predictions against accepted identity swaps")
        )

    def install_add_marker_action(self, action: QAction) -> None:
        """Show the Add 3D Marker toggle beside Fix Tracker, driven by its QAction."""
        self.add_marker_button.set_action(action)
        self.add_marker_button.set_icon_only("marker", tr("3D Marker"))
        self.add_marker_button.set_label_shown(self._labels_shown)
        self.add_marker_button.setAccessibleDescription(
            tr("Name a new marker, then click it once in each camera to place it in 3D")
        )
        self.add_marker_button.setStatusTip(
            tr("Click a landmark across calibrated cameras to triangulate a 3D marker")
        )

    def install_fit_videos_action(self, action: QAction) -> None:
        """Show Fit All Videos beside Fullscreen as a glyph, driven by its View QAction."""
        self.fit_videos_button.set_action(action)
        self.fit_videos_button.set_icon_only("fit", tr("Fit All"))
        self.fit_videos_button.set_label_shown(self._labels_shown)
        self.fit_videos_button.setAccessibleDescription(
            tr("Set every camera back to its whole frame, zoom 1.00x and no pan")
        )
        self.fit_videos_button.setStatusTip(
            tr("Reset zoom and pan on every loaded camera pane (Ctrl+Shift+0)")
        )
