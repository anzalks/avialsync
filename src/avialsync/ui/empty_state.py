"""What the window says before anything is loaded.

Launching with no data gave bare splitters: no drop target, no mention of the
entry points, and no hint that ``avialsync demo`` generates a complete sample
session. That demo is the best onboarding asset the project has — four cameras,
sensor and ephys traces, tracking, all synchronised — and it was reachable only
from a command line the target user may never open.

Deliberately not a wizard. It names the three things that work, and gets out of
the way the moment anything is loaded.
"""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QAction, QShowEvent
from PySide6.QtWidgets import (
    QFrame,
    QLabel,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from avialsync.ui.action_button import ActionButton
from avialsync.ui.design_tokens import ControlRole, apply_role, spacing
from avialsync.ui.i18n import tr
from avialsync.ui.theme import follow_palette

_BUTTON_WIDTH = 250


class EmptyState(QWidget):
    """The first thing a new user sees."""

    demo_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        content = self._build_content()

        # The controls live inside a scroll area so an empty video grid never
        # raises VideoGrid.BASE_MIN_HEIGHT (keeping 640x480 reachable) while
        # every control retains its natural height instead of squashing.
        scroll = QScrollArea(self)
        scroll.setWidget(content)
        scroll.setWidgetResizable(True)
        # After setWidget, never before: QScrollArea.setWidget switches the
        # content's fill back on, so setting it earlier did nothing.
        content.setAutoFillBackground(False)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.viewport().setAutoFillBackground(False)
        scroll.verticalScrollBar().setAccessibleName(tr("Scroll the drop-zone message"))
        scroll.horizontalScrollBar().setAccessibleName(tr("Scroll the drop-zone message sideways"))

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(scroll)
        self.setAccessibleName(tr("No recordings are open"))

    def _build_content(self) -> QWidget:
        content = QWidget(self)
        layout = QVBoxLayout(content)
        layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.setSpacing(spacing("s"))

        headline = QLabel(tr("Drop recordings here"), content)
        headline.setAlignment(Qt.AlignmentFlag.AlignCenter)
        font = headline.font()
        font.setPointSize(max(font.pointSize() + 4, 14))
        font.setBold(True)
        headline.setFont(font)

        detail = QLabel(
            tr(
                "Drop video, sensor, ephys, imaging, tracking, or session files —\n"
                "or an entire recording folder."
            ),
            content,
        )
        detail.setAlignment(Qt.AlignmentFlag.AlignCenter)
        follow_palette(
            detail,
            lambda palette: f"color: {palette.placeholderText().color().name()};",
        )

        self.open_videos_button = ActionButton(content)
        self.open_data_button = ActionButton(content)
        self.open_folder_button = ActionButton(content)
        self.open_folder_button.setVisible(False)
        apply_role(self.open_videos_button, ControlRole.PRIMARY, "video")
        apply_role(self.open_data_button, ControlRole.SECONDARY, "data")
        apply_role(self.open_folder_button, ControlRole.SECONDARY, "open")

        self.demo_button = QPushButton(tr("Try the demo session"), content)
        self.demo_button.setToolTip(
            tr(
                "Generate and open a complete sample session: four cameras, "
                "sensor and ephys traces, and tracking, all on one clock."
            )
        )
        apply_role(self.demo_button, ControlRole.SECONDARY, "play")
        self.demo_button.clicked.connect(self.demo_requested)

        self.recover_button = ActionButton(content)
        self.recover_button.setVisible(False)
        apply_role(self.recover_button, ControlRole.SECONDARY, "reset")

        layout.addWidget(headline)
        layout.addSpacing(spacing("xs"))
        layout.addWidget(detail)
        layout.addSpacing(spacing("m"))
        for button in (self.open_videos_button, self.open_data_button, self.open_folder_button):
            button.setFixedWidth(_BUTTON_WIDTH)
            layout.addWidget(button, alignment=Qt.AlignmentFlag.AlignCenter)
        layout.addSpacing(spacing("m"))
        for tail_button in (self.demo_button, self.recover_button):
            tail_button.setFixedWidth(_BUTTON_WIDTH)
            layout.addWidget(tail_button, alignment=Qt.AlignmentFlag.AlignCenter)
        return content

    def install_open_actions(self, open_video: QAction, open_data: QAction) -> None:
        """Show the open buttons, driven by the File menu's single-authority actions."""
        self.open_videos_button.set_action(open_video)
        apply_role(self.open_videos_button, ControlRole.PRIMARY, "video")
        self.open_data_button.set_action(open_data)
        apply_role(self.open_data_button, ControlRole.SECONDARY, "data")
        owner = self.parentWidget()
        if owner is not None:
            folder_act = getattr(owner, "_act_open_folder", None)
            if isinstance(folder_act, QAction):
                self.open_folder_button.set_action(folder_act)
                apply_role(self.open_folder_button, ControlRole.SECONDARY, "open")
                self.open_folder_button.setVisible(True)
            recover_act = getattr(owner, "_act_recover_unsaved", None)
            if isinstance(recover_act, QAction):
                self.recover_button.set_action(recover_act)
                apply_role(self.recover_button, ControlRole.SECONDARY, "reset")
                recover_act.changed.connect(self.refresh_dynamic_buttons)
        self.refresh_dynamic_buttons()

    def refresh_dynamic_buttons(self) -> None:
        """Show Recover Unsaved Work only when a recovery snapshot is actionable."""
        rec_act = self.recover_button.action
        self.recover_button.setVisible(bool(rec_act is not None and rec_act.isEnabled()))

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        self.refresh_dynamic_buttons()
