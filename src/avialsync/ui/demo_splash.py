"""Non-modal Demo Mode welcome popup with live annotated workspace callouts."""

from __future__ import annotations

from collections.abc import Sequence

from PySide6.QtCore import QSize, Qt, QUrl
from PySide6.QtGui import QDesktopServices, QKeyEvent, QPixmap
from PySide6.QtWidgets import (
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)
from shiboken6 import isValid

from avialsync.ui.about import project_urls
from avialsync.ui.demo_splash_canvas import DemoAnnotatedCanvas, DemoModeBadge
from avialsync.ui.demo_splash_layout import (
    DemoRegion,
    can_capture_demo_splash,
    capture_demo_regions,
)
from avialsync.ui.design_tokens import (
    ControlRole,
    TypeRole,
    apply_role,
    apply_type_role,
    spacing,
)
from avialsync.ui.i18n import tr
from avialsync.ui.panel_detachment import bring_onto_screen

__all__ = [
    "DemoAnnotatedCanvas",
    "DemoModeBadge",
    "DemoSplashDialog",
    "documentation_url",
    "open_documentation",
    "show_demo_splash",
]


def documentation_url() -> str:
    """Return the Read the Docs landing URL from package metadata."""
    return project_urls().get("Documentation") or "https://avialsync.readthedocs.io/"


def open_documentation() -> bool:
    """Open the AvialSync Read the Docs guide in the system browser."""
    return bool(QDesktopServices.openUrl(QUrl(documentation_url())))


class DemoSplashDialog(QDialog):
    """Non-modal welcome splash shown exclusively when opening the AvialSync demo."""

    def __init__(
        self,
        pixmap: QPixmap,
        regions: Sequence[DemoRegion],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setModal(False)
        self.setWindowTitle(tr("AvialSync — Demo Mode Workspace Guide"))
        self.setAccessibleName(tr("Demo Mode workspace guide"))

        root = QVBoxLayout(self)
        pad = spacing("l", self)
        root.setContentsMargins(pad, pad, pad, pad)
        root.setSpacing(spacing("m", self))

        root.addLayout(self._build_header())
        root.addWidget(self._build_divider())

        self.canvas = DemoAnnotatedCanvas(pixmap, regions, self)
        root.addWidget(self.canvas, 1)

        root.addWidget(self._build_divider())
        root.addLayout(self._build_footer())

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802
        if event.key() in (Qt.Key.Key_Right, Qt.Key.Key_Down):
            self.canvas.step_active(1)
            event.accept()
            return
        if event.key() in (Qt.Key.Key_Left, Qt.Key.Key_Up):
            self.canvas.step_active(-1)
            event.accept()
            return
        super().keyPressEvent(event)

    def _build_header(self) -> QVBoxLayout:
        header = QVBoxLayout()
        header.setSpacing(spacing("xs", self))
        self.title_label = QLabel(tr("Welcome to Demo Mode"), self)
        apply_type_role(self.title_label, TypeRole.HEADING)
        header.addWidget(self.title_label)

        self.subtitle_label = QLabel(
            tr(
                "You are viewing a generated 4-angle calibrated camera (CFR & VFR), dense "
                "sensor/ephys, 3D pose + horizontal ladder prop, and editable 2D tracking "
                "session in Demo Mode. Hover any callout or marked region to spotlight it."
            ),
            self,
        )
        self.subtitle_label.setWordWrap(True)
        apply_type_role(self.subtitle_label, TypeRole.CAPTION)
        header.addWidget(self.subtitle_label)
        return header

    def _build_divider(self) -> QFrame:
        line = QFrame(self)
        line.setFrameShape(QFrame.Shape.HLine)
        line.setFrameShadow(QFrame.Shadow.Plain)
        return line

    def _build_footer(self) -> QHBoxLayout:
        footer = QHBoxLayout()
        footer.setSpacing(spacing("m", self))
        self.mode_note = QLabel(
            tr("Demo Mode uses local sample files — nothing you edit alters real recordings."),
            self,
        )
        self.mode_note.setWordWrap(True)
        apply_type_role(self.mode_note, TypeRole.CAPTION)
        footer.addWidget(self.mode_note, 1)

        url = documentation_url()
        self.docs_button = QPushButton(tr("Click here for Documentation (Read the Docs)"), self)
        self.docs_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.docs_button.setToolTip(
            tr("Open the AvialSync user guide and tutorials on Read the Docs ({url})").format(
                url=url
            )
        )
        apply_role(self.docs_button, ControlRole.SECONDARY, "open")
        self.docs_button.clicked.connect(open_documentation)
        footer.addWidget(self.docs_button)

        self.explore_button = QPushButton(tr("Explore Demo"), self)
        self.explore_button.setToolTip(
            tr("Close this overview and interact with the live synchronized demo (Esc)")
        )
        apply_role(self.explore_button, ControlRole.PRIMARY, "play")
        self.explore_button.clicked.connect(self.accept)
        footer.addWidget(self.explore_button)
        return footer


def _initial_splash_size(window: QWidget) -> QSize:
    """Choose a generous splash size that fits cleanly within the target display."""
    screen = window.screen()
    if screen is not None:
        avail = screen.availableGeometry()
        max_w = max(680, avail.width() - 48)
        max_h = max(460, avail.height() - 48)
    else:
        max_w, max_h = 1180, 780
    target_w = min(1180, max(780, round(window.width() * 0.94)), max_w)
    target_h = min(780, max(540, round(window.height() * 0.92)), max_h)
    return QSize(target_w, target_h)


def show_demo_splash(window: QWidget) -> DemoSplashDialog | None:
    """Capture *window*'s live demo workspace and present the non-modal guide popup."""
    if not can_capture_demo_splash(window):
        return None
    for existing in window.findChildren(DemoSplashDialog):
        if isValid(existing):
            existing.close()
            existing.deleteLater()
    proportions = getattr(window, "_pane_proportions", None)
    if proportions is not None and hasattr(proportions, "reapply"):
        proportions.reapply()
    if (win_layout := window.layout()) is not None:
        win_layout.activate()
    regions = capture_demo_regions(window)
    if not regions:
        return None
    pixmap = window.grab()
    if pixmap.isNull():
        return None
    dialog = DemoSplashDialog(pixmap, regions, parent=window)
    dialog.resize(_initial_splash_size(window))
    win_geo = window.frameGeometry()
    dialog.move(
        win_geo.center().x() - dialog.width() // 2,
        win_geo.center().y() - dialog.height() // 2,
    )
    dialog.show()
    bring_onto_screen(window, dialog)
    dialog.raise_()
    dialog.activateWindow()
    return dialog
