"""Window keyboard actions and focus policy, with explicit component inputs.

The live QAction remains the authority for text, shortcuts, repeat and category.
This builder shares the window's action list and letter set, and owns no clock
or playback state. Event delivery stays on the window's real Qt receiver.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QAction, QKeyEvent, QKeySequence, QValidator
from PySide6.QtWidgets import (
    QAbstractItemView,
    QAbstractSpinBox,
    QApplication,
    QComboBox,
    QLineEdit,
    QPlainTextEdit,
    QTextEdit,
    QWidget,
)

from avialsync.core.timeline import MasterClock
from avialsync.engine.player import Player
from avialsync.ui.i18n import tr
from avialsync.ui.plot_pane import PlotPane
from avialsync.ui.transport import Transport


@dataclass(frozen=True)
class KeyboardContext:
    """Only the components and callbacks needed to build window shortcuts."""

    owner: QWidget
    actions: list[QAction]
    letters: set[str]
    clock: MasterClock
    player: Player
    transport: Transport
    plots: PlotPane
    annotate: Callable[[], None]
    cycle_theme: Callable[[], None]
    show_shortcuts: Callable[[], None]
    ethogram_trigger: Callable[[int], None] | None = None


class KeyboardActions:
    """Build keyboard-only actions alongside menu-owned actions."""

    def __init__(self, context: KeyboardContext) -> None:
        self.context = context
        self._playback()
        self._navigation()
        self._marking()
        self._view()

    def add(
        self,
        text: str,
        category: str,
        handler: Callable[[], None],
        *keys: Any,
        repeatable: bool = False,
    ) -> QAction:
        """Register a live action with repeat opted into only for repeated gestures."""
        action = QAction(text, self.context.owner)
        action.setShortcuts([QKeySequence(key) for key in keys])
        action.setShortcutContext(Qt.ShortcutContext.WindowShortcut)
        # Qt defaults to repeat. Toggles would flap on every OS key repeat,
        # so only stepping, jumping and zoom explicitly opt into it.
        action.setAutoRepeat(repeatable)
        action.triggered.connect(handler)
        action.setProperty("av_category", category)
        self.context.owner.addAction(action)
        self.context.actions.append(action)
        for sequence in action.shortcuts():
            shortcut = sequence.toString()
            if len(shortcut) == 1 and shortcut.isprintable():
                self.context.letters.add(shortcut.lower())
        return action

    def _playback(self) -> None:
        ctx = self.context
        self.add(
            tr("Play / Pause"),
            "Playback",
            lambda: ctx.transport.play_toggled.emit(not ctx.clock.state.playing),
            Qt.Key.Key_Space,
        )
        self.add(
            tr("Step back 1 frame"),
            "Playback",
            lambda: ctx.transport.frame_step_requested.emit(-1),
            Qt.Key.Key_Left,
            Qt.Key.Key_Comma,
            repeatable=True,
        )
        self.add(
            tr("Step forward 1 frame"),
            "Playback",
            lambda: ctx.transport.frame_step_requested.emit(1),
            Qt.Key.Key_Right,
            Qt.Key.Key_Period,
            repeatable=True,
        )
        self.add(
            tr("Jump back 1 second"),
            "Playback",
            lambda: ctx.transport.jump_requested.emit(-1.0),
            "Shift+Left",
            repeatable=True,
        )
        self.add(
            tr("Jump forward 1 second"),
            "Playback",
            lambda: ctx.transport.jump_requested.emit(1.0),
            "Shift+Right",
            repeatable=True,
        )

    def _navigation(self) -> None:
        ctx = self.context
        self.add(tr("Shuttle reverse"), "Playback", ctx.transport.shuttle_reverse, "J")
        self.add(tr("Pause"), "Playback", ctx.transport.shuttle_pause, "K")
        self.add(tr("Shuttle forward"), "Playback", ctx.transport.shuttle_forward, "L")
        self.add(
            tr("Jump to start"),
            "Playback",
            lambda: ctx.player.seek(ctx.clock.state.bounds[0]),
            Qt.Key.Key_Home,
        )
        self.add(
            tr("Jump to end"),
            "Playback",
            lambda: ctx.player.seek(ctx.clock.state.bounds[1]),
            Qt.Key.Key_End,
        )

    def _marking(self) -> None:
        ctx = self.context
        self.add(
            tr("Set A/B in-point"), "Marking", ctx.transport.ab_in, Qt.Key.Key_BracketLeft, "I"
        )
        self.add(
            tr("Set A/B out-point"), "Marking", ctx.transport.ab_out, Qt.Key.Key_BracketRight, "O"
        )
        act_flag = self.add(tr("Add marker at playhead"), "Marking", ctx.annotate, "M")
        act_flag.setToolTip(
            tr(
                "Flag the current frame across all cameras (M). "
                "Add labels or mark behavior segments (keys 1–9) in the Edits side menu."
            )
        )
        if ctx.ethogram_trigger is not None:
            for digit in range(1, 10):
                self.add(
                    tr("Ethogram behavior {digit}").format(digit=digit),
                    "Marking",
                    lambda d=digit: ctx.ethogram_trigger(d),  # type: ignore[misc]
                    str(digit),
                )

    def _view(self) -> None:
        ctx = self.context
        self.add(tr("Cycle theme"), "View", ctx.cycle_theme, "Ctrl+T")
        self.add(tr("Plot zoom in"), "View", ctx.plots.zoom_in, "+", repeatable=True)
        self.add(tr("Plot zoom out"), "View", ctx.plots.zoom_out, "-", repeatable=True)
        self.add(tr("Keyboard shortcuts (alias)"), "View", ctx.show_shortcuts, "?")


def refresh_letter_shortcuts(actions: Sequence[QAction], letters: set[str]) -> None:
    """Rebuild *letters* from every current single-character shortcut on *actions*."""
    letters.clear()
    for action in actions:
        for sequence in action.shortcuts():
            shortcut = sequence.toString()
            if len(shortcut) == 1 and shortcut.isprintable():
                letters.add(shortcut.lower())


def restore_workspace_focus(owner: QWidget) -> None:
    """Give *owner* keyboard focus when loaded data hides the welcome screen."""
    app = QApplication.instance()
    focus = app.focusWidget() if isinstance(app, QApplication) else None
    if focus is None or not focus.isVisible():
        owner.setFocus()


def _has_open_popup_or_modal(app: object) -> bool:
    if not isinstance(app, QApplication):
        return False
    return app.activePopupWidget() is not None or app.activeModalWidget() is not None


def _belongs_to_workspace(owner: QWidget, focus: QWidget | None) -> bool:
    """Return whether *focus* sits inside *owner* or one of its detached panes."""
    if focus is None:
        app = QApplication.instance()
        active = app.activeWindow() if isinstance(app, QApplication) else None
        if active is None:
            return owner.isVisible()
        return active is owner or (
            active.parent() is owner and bool(active.property("av_workspace_window"))
        )
    top = focus.window()
    return top is owner or (top.parent() is owner and bool(top.property("av_workspace_window")))


def reserve_playhead_key(owner: QWidget, event: QEvent) -> bool:
    """Reserve playhead keys within this window, preserving an active editor's caret."""
    if not isinstance(event, QKeyEvent) or event.key() not in _PLAYHEAD_KEYS:
        return False
    app = QApplication.instance()
    if _has_open_popup_or_modal(app):
        return False
    focus = app.focusWidget() if isinstance(app, QApplication) else None
    if not _belongs_to_workspace(owner, focus):
        return False
    if focus is None:
        return True
    return event.key() == Qt.Key.Key_Space or not _is_mid_edit(focus)


def reserve_letter_shortcut(owner: QWidget, letters: set[str], event: QEvent) -> bool:
    """Reclaim single-key shortcuts from non-editors and editors rejecting the character."""
    if not isinstance(event, QKeyEvent) or event.text().lower() not in letters:
        return False
    mods = event.modifiers() & ~Qt.KeyboardModifier.ShiftModifier
    if mods != Qt.KeyboardModifier.NoModifier:
        return False
    app = QApplication.instance()
    if _has_open_popup_or_modal(app):
        return False
    focus = app.focusWidget() if isinstance(app, QApplication) else None
    if not _belongs_to_workspace(owner, focus):
        return False
    if focus is None:
        return True
    return _editor_rejects_text(focus, event.text())


_PLAYHEAD_KEYS = frozenset(
    {
        Qt.Key.Key_Space,
        Qt.Key.Key_Left,
        Qt.Key.Key_Right,
        Qt.Key.Key_Home,
        Qt.Key.Key_End,
        Qt.Key.Key_Comma,
        Qt.Key.Key_Period,
    }
)


def _validates_as_invalid(result: object) -> bool:
    """Return whether a Qt validator refused the text outright.

    ``QValidator.validate`` is typed as returning ``object`` by the PySide6
    stubs; it is really the state, or a tuple beginning with it, depending on
    the validator. Both shapes are read here rather than assumed, because
    guessing wrong would silently make every letter look acceptable and quietly
    undo the reservation this feeds.
    """
    state = result[0] if isinstance(result, tuple) and result else result
    return state == QValidator.State.Invalid


def _editor_rejects_text(widget: QWidget, text: str) -> bool:
    """Return whether *widget* would refuse *text* as typed input.

    A numeric field cannot hold a letter, so a letter arriving there is not
    editing — it is a shortcut the field happens to be swallowing. Asking the
    widget's own validator is what keeps this honest: a field that really does
    accept letters (an annotation label) keeps them, and only a field that would
    discard the character gives it up.
    """
    if len(text) != 1 or not text.isprintable():
        return False
    if isinstance(widget, QAbstractSpinBox):
        line_edit = widget.lineEdit()
        current = line_edit.text() if line_edit is not None else ""
        position = line_edit.cursorPosition() if line_edit is not None else len(current)
        candidate = current[:position] + text + current[position:]
        return _validates_as_invalid(widget.validate(candidate, position + 1))
    if isinstance(widget, QLineEdit):
        validator = widget.validator()
        if validator is None:
            # No validator means the field accepts arbitrary text, so a letter
            # typed into it is editing and belongs to the field.
            return False
        current = widget.text()
        position = widget.cursorPosition()
        candidate = current[:position] + text + current[position:]
        return _validates_as_invalid(validator.validate(candidate, position + 1))
    if isinstance(widget, (QTextEdit, QPlainTextEdit)):
        return bool(widget.isReadOnly())
    if isinstance(widget, QComboBox):
        combo_edit = widget.lineEdit()
        if widget.isEditable() and combo_edit is not None:
            return _editor_rejects_text(combo_edit, text)
        return True
    if isinstance(widget, QAbstractItemView):
        return widget.state() != QAbstractItemView.State.EditingState
    return False


def _is_mid_edit(widget: QWidget) -> bool:
    """Return whether *widget* is a text editor with an edit in progress.

    Only such a widget keeps the caret keys; an editor merely holding focus has
    no claim on them.
    """
    if isinstance(widget, QLineEdit):
        return bool(widget.isModified())
    if isinstance(widget, QAbstractSpinBox):
        line_edit = widget.lineEdit()
        return bool(line_edit is not None and line_edit.isModified())
    return False
