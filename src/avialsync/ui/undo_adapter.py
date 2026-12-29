"""The Edit menu, driven by the document's own history.

This was planned as a ``QUndoStack`` fed by wrapping each
:class:`~avialsync.core.document.Command` in a ``QUndoCommand``.  That is not
what this does, and the reason is worth stating where the code is.

:class:`~avialsync.core.document.Document` already *is* an undo stack.  It
holds the ordered history, coalesces continuous edits so a two-hundred-step
spin-box drag stays one entry, bounds itself at
:data:`~avialsync.core.document.MAX_LOG_ENTRIES`, releases the bulk state a
reset retains, and derives dirty state from where the save point sits in that
same history.  Adding a ``QUndoStack`` beside it would mean two
histories that must agree about depth, coalescing, and eviction — and the first
time they disagreed, the title would claim saved while the stack still had
edits, or undo would step somewhere the document had already discarded.

So there is one stack.  This module is the menu that drives it: two actions
whose text and enablement follow the document, and which call
``undo``/``redo`` against the live :class:`WindowMutationTarget`.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from PySide6.QtCore import QObject
from PySide6.QtGui import QAction, QKeySequence

from avialsync.ui.i18n import tr
from avialsync.ui.prop_click_modes import active_draft_undo_label, undo_active_draft_click

if TYPE_CHECKING:
    from PySide6.QtWidgets import QMenu

    from avialsync.ui.main_window import MainWindow


class UndoActions(QObject):
    """Undo and Redo, kept in step with the document's history.

    The labels are not static.  A user reading "Undo" learns nothing about what
    is about to happen; "Undo Set offset for cam2.mp4 to 1.240 s" tells them
    whether they want it.  The text comes from the command's own ``label``, so
    there is no second place where an action is named.
    """

    def __init__(self, window: MainWindow) -> None:
        super().__init__(window)
        self._window = window

        self.undo_action = QAction(tr("Undo"), window)
        self.undo_action.setShortcut(QKeySequence(QKeySequence.StandardKey.Undo))
        self.undo_action.triggered.connect(self._undo)

        self.redo_action = QAction(tr("Redo"), window)
        # Both conventions, stated explicitly and deduplicated so Windows does
        # not list Ctrl+Y twice when StandardKey.Redo resolves to Ctrl+Y.
        redo_sequences: list[QKeySequence] = []
        for candidate in (
            QKeySequence(QKeySequence.StandardKey.Redo),
            QKeySequence("Ctrl+Shift+Z"),
            QKeySequence("Ctrl+Y"),
        ):
            if not candidate.isEmpty() and all(
                candidate.toString() != existing.toString() for existing in redo_sequences
            ):
                redo_sequences.append(candidate)
        self.redo_action.setShortcuts(redo_sequences)
        self.redo_action.triggered.connect(self._redo)

        window.document.observe_log(self.refresh)
        self.refresh()

    def _undo(self) -> None:
        if undo_active_draft_click(self._window):
            self.refresh()
            return
        self._window.document.undo(self._window._mutations)

    def _redo(self) -> None:
        self._window.document.redo(self._window._mutations)

    def refresh(self) -> None:
        """Re-label and re-enable both actions from active click drafts or the document."""
        document = self._window.document
        draft_undo = active_draft_undo_label(self._window)
        if draft_undo is not None:
            self.undo_action.setEnabled(True)
            self.undo_action.setText(tr("Undo {label}").format(label=draft_undo))
        else:
            undo_label = document.undo_label()
            self.undo_action.setEnabled(document.can_undo())
            self.undo_action.setText(
                tr("Undo {label}").format(label=undo_label) if undo_label else tr("Undo")
            )

        redo_label = document.redo_label()
        self.redo_action.setEnabled(document.can_redo())
        self.redo_action.setText(
            tr("Redo {label}").format(label=redo_label) if redo_label else tr("Redo")
        )


def install_edit_menu(window: MainWindow, menu: QMenu) -> UndoActions:
    """Populate the Edit menu and return the actions, for the shortcuts dialog."""
    actions = UndoActions(window)
    menu.addAction(actions.undo_action)
    menu.addAction(actions.redo_action)
    return actions
