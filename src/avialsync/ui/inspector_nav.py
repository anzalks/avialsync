"""The inspector's page rail: icon and label buttons beside a page stack.

Six text tabs in a 280 px pane elided to "Sour…" and "Mess…". A rail
stacks its buttons vertically, so a label is as wide as the rail, never a
share of it; when the window is too short for every button the rail scrolls
vertically instead of cropping one.

The public surface mirrors the part of ``QTabWidget`` the window, the session
and workspace persistence, and the screenshot tools already use (``addTab``,
``currentIndex``, ``setCurrentWidget``, ``tabText`` …), so moving from tabs to
a rail changed what the inspector looks like and nothing that drives it.
"""

from __future__ import annotations

from PySide6.QtCore import QEvent, QObject, QPoint, QSettings, Qt, Signal
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import (
    QButtonGroup,
    QFrame,
    QHBoxLayout,
    QMenu,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from avialsync.ui.design_tokens import spacing
from avialsync.ui.i18n import tr
from avialsync.ui.icons import set_svg_icon

__all__ = ["INSPECTOR_PAGES", "InspectorNav"]

#: Inspector pages by their persisted name, in rail order. A name, not an
#: index, so reordering or adding a page never restores the wrong one.
INSPECTOR_PAGES = ("sources", "values", "messages", "changes", "props", "exports")

_ICON_TOOLTIPS: dict[str, str] = {
    "sources": "Sources — open recordings, toggle channels, and adjust timing offsets",
    "values": "Values — inspect live signal readouts, camera frames, and A–B measurements",
    "messages": "Log — browse recorded acquisition events and seek to their timestamps",
    "log": "Log — browse recorded acquisition events and seek to their timestamps",
    "changes": "Edits — use 1–9 behavior keys and review flags, segments, corrections, and swaps",
    "edits": "Edits — use 1–9 behavior keys and review flags, segments, corrections, and swaps",
    "props": "Props — configure physical props, wheels, ladders, and calibration geometry",
    "exports": "Exports — export session edits, snapshots, clips, stimulus grids, and data slices",
}


class InspectorNav(QWidget):
    """A vertically scrolling page rail and the page it selects."""

    currentChanged = Signal(int)  # noqa: N815 -- the QTabWidget signal it replaces
    popped_page_activated = Signal(int)
    pop_out_requested = Signal(int)
    return_page_requested = Signal(int)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._buttons: list[QToolButton] = []
        self._original_pages: list[QWidget] = []
        self._group = QButtonGroup(self)
        self._group.setExclusive(True)
        self._group.idClicked.connect(self.setCurrentIndex)

        self._rail = QWidget()
        self._rail_layout = QVBoxLayout(self._rail)
        gap = spacing("xs", self)
        self._rail_layout.setContentsMargins(gap, gap, gap, gap)
        self._rail_layout.setSpacing(gap)
        self._rail_layout.addStretch(1)

        self.rail_scroll = QScrollArea(self)
        self.rail_scroll.setObjectName("inspector_rail")
        self.rail_scroll.setAccessibleName(tr("Inspector pages"))
        self.rail_scroll.setAccessibleDescription(
            tr("Choose an inspector page. Scrolls vertically when the window is short.")
        )
        self.rail_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.rail_scroll.setWidgetResizable(True)
        self.rail_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.rail_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.rail_scroll.verticalScrollBar().setAccessibleName(tr("Scroll the inspector pages"))
        self.rail_scroll.setWidget(self._rail)
        self.rail_scroll.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Expanding)
        # The rail may be shorter than its buttons; it must never set the
        # window's minimum height (640x480 floor).
        self.rail_scroll.setMinimumHeight(0)

        self._stack = QStackedWidget(self)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self._separator = QFrame(self)
        self._separator.setFrameShape(QFrame.Shape.VLine)
        self._separator.setFrameShadow(QFrame.Shadow.Sunken)
        layout.addWidget(self.rail_scroll)
        layout.addWidget(self._separator)
        layout.addWidget(self._stack, 1)

    # ── QTabWidget-compatible surface ───────────────────────────────

    def addTab(  # noqa: N802
        self,
        page: QWidget,
        label: str,
        icon: str | None = None,
        *,
        tooltip: str | None = None,
    ) -> int:
        """Append *page* under *label*, shown with AvialSync glyph *icon*."""
        index = self._stack.addWidget(page)
        button = QToolButton(self._rail)
        button.setText(label)
        button.setCheckable(True)
        button.setAutoRaise(True)
        button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextUnderIcon)
        button.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        button.setAccessibleName(label)
        desc = tr("Show the {page} page").format(page=label)
        button.setAccessibleDescription(desc)
        default_tip = tr(_ICON_TOOLTIPS[icon]) if icon in _ICON_TOOLTIPS else desc
        button.setToolTip(tooltip or default_tip)
        button.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        button.customContextMenuRequested.connect(
            lambda pos, idx=index: self._show_button_context_menu(idx, pos)
        )
        button.installEventFilter(self)
        if icon is not None:
            set_svg_icon(button, icon)
        self._group.addButton(button, index)
        self._rail_layout.insertWidget(self._rail_layout.count() - 1, button)
        self._buttons.append(button)
        self._original_pages.append(page)
        if index == 0:
            button.setChecked(True)
        self._fit_rail_width()
        return index

    def count(self) -> int:
        return self._stack.count()

    def currentIndex(self) -> int:  # noqa: N802
        return self._stack.currentIndex()

    def currentWidget(self) -> QWidget | None:  # noqa: N802
        return self._stack.currentWidget()

    def widget(self, index: int) -> QWidget | None:
        return self._stack.widget(index)

    def indexOf(self, page: QWidget) -> int:  # noqa: N802
        idx = self._stack.indexOf(page)
        if idx >= 0:
            return idx
        return self._original_pages.index(page) if page in self._original_pages else -1

    def tabText(self, index: int) -> str:  # noqa: N802
        return self._buttons[index].text()

    def rail_width(self) -> int:
        """The rail and its separator: what a page does not get of this widget's width."""
        return self.rail_scroll.width() + self._separator.sizeHint().width()

    def button(self, index: int) -> QToolButton:
        """The rail button that selects page *index*."""
        return self._buttons[index]

    def setCurrentIndex(self, index: int) -> None:  # noqa: N802
        if not 0 <= index < self.count():
            return
        is_popped = (
            index < len(self._original_pages)
            and self._stack.widget(index) is not self._original_pages[index]
        )
        if index == self.currentIndex():
            self._buttons[index].setChecked(True)
            if is_popped:
                self.popped_page_activated.emit(index)
            return
        self._stack.setCurrentIndex(index)
        self._buttons[index].setChecked(True)
        self.rail_scroll.ensureWidgetVisible(self._buttons[index])
        if is_popped:
            self.popped_page_activated.emit(index)
        self.currentChanged.emit(index)

    def setCurrentWidget(self, page: QWidget) -> None:  # noqa: N802
        self.setCurrentIndex(self.indexOf(page))

    def swap_page_widget(self, index: int, replacement: QWidget) -> QWidget | None:
        """Replace page *index*'s widget in place while keeping rail order."""
        old = self._stack.widget(index)
        if old is None or old is replacement:
            return None
        was_current = self._stack.currentIndex() == index
        self._stack.removeWidget(old)
        self._stack.insertWidget(index, replacement)
        if was_current:
            self._stack.setCurrentIndex(index)
        return old

    # ── persistence ─────────────────────────────────────────────────

    def save_page(self, settings: QSettings) -> None:
        """Remember the current page by name under ``inspector/page``."""
        if 0 <= self.currentIndex() < len(INSPECTOR_PAGES):
            settings.setValue("inspector/page", INSPECTOR_PAGES[self.currentIndex()])

    def restore_page(self, settings: QSettings) -> None:
        """Show the saved page, reading an older ``inspector/tab`` index once."""
        page = settings.value("inspector/page", None)
        aliases = {"log": "messages", "edits": "changes"}
        resolved = aliases.get(page, page) if isinstance(page, str) else None
        if isinstance(resolved, str) and resolved in INSPECTOR_PAGES:
            index = INSPECTOR_PAGES.index(resolved)
        else:
            raw = settings.value("inspector/tab", 0, type=int)
            index = raw if isinstance(raw, int) else 0
        self.setCurrentIndex(max(0, min(index, self.count() - 1)))

    # ── behaviour ───────────────────────────────────────────────────

    def is_page_popped(self, index: int) -> bool:
        """Return whether page *index* has been swapped out into a pop-out window."""
        return (
            0 <= index < len(self._original_pages)
            and self._stack.widget(index) is not self._original_pages[index]
        )

    def _show_button_context_menu(self, index: int, pos: QPoint) -> None:
        if not 0 <= index < len(self._buttons):
            return
        button = self._buttons[index]
        page_name = button.text()
        menu = QMenu(button)
        if self.is_page_popped(index):
            act = menu.addAction(tr("Return {page} to Inspector").format(page=page_name))
            act.triggered.connect(lambda: self._request_return_page(index))
        else:
            act = menu.addAction(tr("Pop Out {page}").format(page=page_name))
            act.triggered.connect(lambda: self._request_pop_out(index))
        menu.exec(button.mapToGlobal(pos))

    def _request_pop_out(self, index: int) -> None:
        self.pop_out_requested.emit(index)
        detachment = getattr(self.window(), "panel_detachment", None)
        if detachment is not None and not detachment.is_inspector_page_popped(index):
            detachment.pop_out_inspector_page(index)

    def _request_return_page(self, index: int) -> None:
        self.return_page_requested.emit(index)
        detachment = getattr(self.window(), "panel_detachment", None)
        if detachment is not None and detachment.is_inspector_page_popped(index):
            detachment.return_inspector_page(index)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # noqa: N802
        """Up and Down move between pages, as arrows move between tabs."""
        if isinstance(event, QKeyEvent) and event.type() == QEvent.Type.KeyPress:
            step = {Qt.Key.Key_Up: -1, Qt.Key.Key_Down: 1}.get(Qt.Key(event.key()), 0)
            if step and watched in self._buttons:
                target = (self._buttons.index(watched) + step) % len(self._buttons)
                self.setCurrentIndex(target)
                self._buttons[target].setFocus(Qt.FocusReason.TabFocusReason)
                return True
        return super().eventFilter(watched, event)

    def changeEvent(self, event: QEvent) -> None:
        """Re-measure the labels when the font changes, so none ever elides."""
        if event.type() == QEvent.Type.FontChange:
            self._fit_rail_width()
        super().changeEvent(event)

    def _fit_rail_width(self) -> None:
        widest = max((button.sizeHint().width() for button in self._buttons), default=0)
        margins = self._rail_layout.contentsMargins()
        bar = self.rail_scroll.verticalScrollBar().sizeHint().width()
        self.rail_scroll.setFixedWidth(widest + margins.left() + margins.right() + bar)
