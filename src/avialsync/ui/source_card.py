"""Pieces of a compact source card in the Sources page.

A card shows what a source is at a glance -- kind, name, quality, visibility --
and keeps the rest one click away: offset and drift behind a Timing
disclosure, Properties, Copy details and Remove in one overflow menu. The
disclosure wraps the card's own spin boxes rather than copies of them, so the
offset a user drags is still the one authority and the command bus's drag
coalescing is unchanged.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import QSize, Qt
from PySide6.QtWidgets import (
    QAbstractButton,
    QApplication,
    QDoubleSpinBox,
    QHBoxLayout,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from avialsync.core.drift import describe_drift
from avialsync.ui.design_tokens import spacing
from avialsync.ui.elided_label import ElidedLabel
from avialsync.ui.i18n import tr
from avialsync.ui.icons import set_svg_icon
from avialsync.ui.menu_button import MenuGlyphButton
from avialsync.ui.time_format import format_number

__all__ = [
    "TimingDisclosure",
    "kind_glyph",
    "overflow_button",
    "short_path",
]


def short_path(path: str, base: str | None = None) -> str:
    """*path* relative to *base* when inside it, else ``…/parent/name``.

    A temporary or deep absolute path says nothing the file name and its
    folder do not, and it is the widest text a card would otherwise show.
    """
    target = Path(path)
    if base:
        try:
            return target.relative_to(Path(base)).as_posix()
        except ValueError:
            pass
    if target.parent.name:
        return f"…/{target.parent.name}/{target.name}"
    return target.name


def kind_glyph(name: str, accessible_name: str, parent: QWidget | None = None) -> QPushButton:
    """A palette-inked glyph naming a source's kind; inert, never a control."""
    glyph = QPushButton(parent)
    glyph.setFlat(True)
    glyph.setProperty("av_role", "tool")
    glyph.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    glyph.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
    glyph.setIconSize(QSize(16, 16))
    # Fixed, like the issues button: an unsized push button took the platform's
    # minimum button width on macOS and left the file name "ca…p4".
    glyph.setFixedSize(24, 24)
    glyph.setAccessibleName(accessible_name)
    glyph.setToolTip(accessible_name)
    set_svg_icon(glyph, name)
    return glyph


def overflow_button(
    parent: QWidget,
    accessible_name: str,
    items: list[tuple[str, Callable[[], None], bool]],
) -> MenuGlyphButton:
    """A ``⋯`` button whose menu holds *items*: ``(label, slot, destructive)``.

    Destructive items sit last, after a separator, and carry the bin glyph as
    well as their label, so they are told apart by shape and place, not hue.
    """
    button = MenuGlyphButton("more", accessible_name, parent)
    button.setFixedSize(24, 24)
    menu = button.menu()
    ordinary = [item for item in items if not item[2]]
    destructive = [item for item in items if item[2]]
    for label, slot, _ in ordinary:
        menu.addAction(label).triggered.connect(slot)
    if ordinary and destructive:
        menu.addSeparator()
    for label, slot, _ in destructive:
        action = menu.addAction(label)
        action.setProperty("av_role", "destructive")
        action.setIcon(_danger_icon(button))
        action.triggered.connect(slot)
    return button


def _danger_icon(owner: QAbstractButton):  # noqa: ANN202 -- QIcon, imported lazily
    from avialsync.ui.icons import svg_icon

    return svg_icon(owner, owner.palette(), "remove", "danger")


class TimingDisclosure(QWidget):
    """``▸ Timing  +0.000000 s · +54.0 ms/h`` over the card's own spin boxes."""

    def __init__(
        self,
        body: QWidget,
        offset_spin: QDoubleSpinBox,
        drift_spin: QDoubleSpinBox,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._offset = offset_spin
        self._drift = drift_spin
        self.body = body
        self.toggle = QPushButton(self)
        self.toggle.setCheckable(True)
        self.toggle.setFlat(True)
        self.toggle.setAccessibleName(tr("Timing"))
        self.toggle.setAccessibleDescription(
            tr("Show or hide this source's offset and clock drift")
        )
        self.toggle.setText(tr("Timing"))
        self.toggle.toggled.connect(self._set_open)
        # The values elide rather than widen the sidebar past its minimum.
        self.summary_label = ElidedLabel("", self, Qt.TextElideMode.ElideRight)
        self.summary_label.setAccessibleName(tr("Offset and clock drift"))
        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        header.addWidget(self.toggle)
        header.addWidget(self.summary_label, 1)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(spacing("xs"))
        layout.addLayout(header)
        layout.addWidget(body)
        offset_spin.valueChanged.connect(self._refresh)
        drift_spin.valueChanged.connect(self._refresh)
        self._set_open(False)

    def is_open(self) -> bool:
        return self.toggle.isChecked()

    def set_open(self, opened: bool) -> None:
        self.toggle.setChecked(opened)

    def _set_open(self, opened: bool) -> None:
        self.body.setVisible(opened)
        set_svg_icon(self.toggle, "chevron-down" if opened else "chevron-right")
        self._refresh()

    def summary(self) -> str:
        """The values the closed disclosure shows inline."""
        offset = self._offset.value()
        sign = "+" if offset >= 0 else "−"
        return tr("{sign}{offset} s · {drift}").format(
            sign=sign,
            offset=format_number(abs(offset), self._offset.decimals()),
            drift=describe_drift(self._drift.value()),
        )

    def _refresh(self, *_args: object) -> None:
        self.summary_label.setText(self.summary())
        self.toggle.setToolTip(tr("Offset and clock drift: {values}").format(values=self.summary()))


def copy_to_clipboard(text: str) -> None:
    """Put *text* on the clipboard, as Copy details does."""
    clipboard = QApplication.clipboard()
    if clipboard is not None:
        clipboard.setText(text)


def commit_on_edit(spin: QDoubleSpinBox) -> None:
    """Emit one value per edit, not one per keystroke.

    Qt spin boxes track the keyboard by default, so typing ``123`` emits 1,
    then 12, then 123. Each of those is a complete re-alignment of a source:
    three remaps, three coverage updates, and -- while the master timeline was
    still an accumulator -- three permanent stretches of it. Typing a
    four-digit offset walked the session through every prefix of it and kept
    the widest.

    Off, the value commits on Return, on Tab, on focus loss, and on the arrow
    keys and the step buttons, which is every gesture that means "I have
    decided". The digits in between are not decisions.
    """
    spin.setKeyboardTracking(False)
    spin.editingFinished.connect(
        lambda s=spin: le.setModified(False) if (le := s.lineEdit()) is not None else None
    )


def show_value(spin: QDoubleSpinBox, value: float) -> None:
    """Display *value* in *spin*, widening its range rather than clamping.

    A Qt spin box silently substitutes its own limit for anything outside its
    range, and `mapping()` then reports the substitute as fact -- which is how
    a session came to be saved with an offset nobody chose. These
    controls carry a hand correction, so the declared range is the right one to
    *type* in; a value that arrives from a restored session or an accepted fit
    is shown as it is, whatever it is.
    """
    value = float(value)
    minimum, maximum = spin.minimum(), spin.maximum()
    if value < minimum or value > maximum:
        spin.setRange(min(minimum, value), max(maximum, value))
    spin.setValue(value)
