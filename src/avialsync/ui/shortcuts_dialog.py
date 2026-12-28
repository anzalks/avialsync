"""Keyboard shortcuts, listed and editable — still derived from live QActions.

The listing has always come from the live ``QAction`` objects rather than a
hardcoded table, which is what makes it impossible for it to drift from the
real bindings. That property is kept: editing was *added* to it, not
substituted for it.

Shortcuts were fixed before this. Every editor, DAW and IDE competing for the
same muscle memory allows rebinding, and a user whose habits came from one of
them had to relearn rather than adjust.
"""

from PySide6.QtCore import QAbstractItemModel, QModelIndex, QPersistentModelIndex, Qt
from PySide6.QtGui import QAction, QKeySequence
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QHeaderView,
    QKeySequenceEdit,
    QLabel,
    QLineEdit,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from avialsync.ui.controllers.window_shortcuts import refresh_letter_shortcuts
from avialsync.ui.i18n import tr
from avialsync.ui.shortcut_overrides import (
    clear_override,
    conflicting_action,
    remember_default,
    restore_default_shortcuts,
    store_override,
)
from avialsync.ui.tables import ThemedTable

# Preferred display order for categories
_CATEGORY_ORDER = ["Playback", "Marking", "Edit", "Align", "View", "File", "Help", "Other"]


def _format_action_keys(act: QAction) -> str:
    """Format all active shortcuts on *act* in platform-native notation."""
    return "  /  ".join(
        text
        for text in (
            seq.toString(QKeySequence.SequenceFormat.NativeText) for seq in act.shortcuts()
        )
        if text
    )


def _clean_action_label(text: str) -> str:
    """Strip single-ampersand mnemonics while preserving escaped ``&&``."""
    return text.replace("&&", "\x00").replace("&", "").replace("\x00", "&").rstrip(". ").strip()


class _KeySequenceDelegate(QStyledItemDelegate):
    """Capture a single key combination directly by pressing keys on double-click."""

    def createEditor(
        self,
        parent: QWidget,
        _option: QStyleOptionViewItem,
        _index: QModelIndex | QPersistentModelIndex,
    ) -> QWidget:
        editor = QKeySequenceEdit(parent)
        editor.setMaximumSequenceLength(1)
        editor.setClearButtonEnabled(True)
        editor.setAccessibleName(tr("Press shortcut keys"))
        editor.editingFinished.connect(lambda ed=editor: self._commit_and_close(ed))
        return editor

    def _commit_and_close(self, editor: QKeySequenceEdit) -> None:
        self.commitData.emit(editor)
        self.closeEditor.emit(editor, QStyledItemDelegate.EndEditHint.NoHint)

    def setEditorData(self, editor: QWidget, index: QModelIndex | QPersistentModelIndex) -> None:
        if isinstance(editor, QKeySequenceEdit):
            current = str(index.data(Qt.ItemDataRole.EditRole) or "").split("  /  ")[0].strip()
            editor.setKeySequence(QKeySequence(current))

    def setModelData(
        self,
        editor: QWidget,
        model: QAbstractItemModel,
        index: QModelIndex | QPersistentModelIndex,
    ) -> None:
        if isinstance(editor, QKeySequenceEdit):
            model.setData(index, editor.keySequence().toString(), Qt.ItemDataRole.EditRole)


class ShortcutsDialog(QDialog):
    """Lists every registered command, with its key editable.

    Derives content entirely from live QAction objects — impossible to drift
    from the real bindings.
    """

    def __init__(
        self,
        actions_by_group: dict[str, list[QAction]],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(tr("Keyboard Shortcuts"))
        self.setMinimumWidth(600)

        layout = QVBoxLayout(self)
        layout.addWidget(
            QLabel(tr("Double-click a key to press a new shortcut. Reset restores the default."))
        )

        self._search = QLineEdit(self)
        self._search.setPlaceholderText(tr("Filter shortcuts by action, key, or category…"))
        self._search.setClearButtonEnabled(True)
        self._search.setAccessibleName(tr("Filter shortcuts"))
        self._search.textChanged.connect(self._filter_rows)
        layout.addWidget(self._search)

        rows: list[tuple[str, str, str, QAction]] = []
        seen_cats = set(_CATEGORY_ORDER)
        ordered_cats = _CATEGORY_ORDER + [c for c in actions_by_group if c not in seen_cats]

        for cat in ordered_cats:
            acts = actions_by_group.get(cat)
            if not acts:
                continue
            for act in acts:
                remember_default(act)
                rows.append((cat, _format_action_keys(act), _clean_action_label(act.text()), act))

        table = ThemedTable(len(rows), 3)
        table.setHorizontalHeaderLabels([tr("Category"), tr("Key"), tr("Action")])
        header = table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        table.verticalHeader().setVisible(False)
        table.setEditTriggers(
            QTableWidget.EditTrigger.DoubleClicked | QTableWidget.EditTrigger.EditKeyPressed
        )
        table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        table.setItemDelegateForColumn(1, _KeySequenceDelegate(table))

        for row, (cat, key, action_label, act) in enumerate(rows):
            cat_item = QTableWidgetItem(tr(cat))
            cat_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            cat_item.setFlags(cat_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
            table.setItem(row, 0, cat_item)

            key_item = QTableWidgetItem(key)
            key_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            key_item.setToolTip(tr("Double-click to change this shortcut"))
            key_item.setData(Qt.ItemDataRole.UserRole, act)
            table.setItem(row, 1, key_item)

            action_item = QTableWidgetItem(action_label)
            action_item.setFlags(action_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
            table.setItem(row, 2, action_item)

        layout.addWidget(table)
        if not rows:
            layout.addWidget(QLabel(tr("No commands registered.")))

        self._table = table
        table.itemChanged.connect(self._on_key_edited)

        self._notice = QLabel("")
        self._notice.setWordWrap(True)
        layout.addWidget(self._notice)

        btn_box = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        btn_box.rejected.connect(self.close)
        self._reset_selected_button = btn_box.addButton(
            tr("Reset selected"), QDialogButtonBox.ButtonRole.ResetRole
        )
        self._reset_selected_button.setAccessibleName(tr("Reset selected shortcuts to defaults"))
        self._reset_selected_button.clicked.connect(self._reset_selected)
        self._reset_all_button = btn_box.addButton(
            tr("Reset all"), QDialogButtonBox.ButtonRole.ResetRole
        )
        self._reset_all_button.setAccessibleName(tr("Reset all shortcuts to defaults"))
        self._reset_all_button.clicked.connect(self._reset_all)
        layout.addWidget(btn_box)

    # ── filtering & editing ──────────────────────────────────────────

    def _filter_rows(self, query: str) -> None:
        """Show only rows whose category, key, or action matches *query*."""
        terms = query.strip().lower().split()
        for row in range(self._table.rowCount()):
            if not terms:
                self._table.setRowHidden(row, False)
                continue
            parts: list[str] = []
            for col in (0, 1, 2):
                cell = self._table.item(row, col)
                if cell is not None:
                    parts.append(cell.text())
            haystack = " ".join(parts).lower()
            self._table.setRowHidden(row, not all(term in haystack for term in terms))

    def _actions(self) -> list[QAction]:
        """Every action the table holds, for conflict detection."""
        found: list[QAction] = []
        for row in range(self._table.rowCount()):
            item = self._table.item(row, 1)
            act = item.data(Qt.ItemDataRole.UserRole) if item else None
            if isinstance(act, QAction):
                found.append(act)
        return found

    def _sync_parent_letters(self) -> None:
        parent = self.parentWidget()
        actions = getattr(parent, "_all_actions", None)
        letters = getattr(parent, "_letter_shortcuts", None)
        if isinstance(actions, list) and isinstance(letters, set):
            refresh_letter_shortcuts(actions, letters)

    def _on_key_edited(self, item: QTableWidgetItem) -> None:
        """Bind what was typed, reporting a clash rather than refusing it."""
        if item.column() != 1:
            return
        act = item.data(Qt.ItemDataRole.UserRole)
        if not isinstance(act, QAction):
            return

        typed = item.text().strip()
        sequence = QKeySequence(typed)
        if typed and not sequence.toString():
            self._notice.setText(
                tr("{typed} is not a key sequence. The shortcut is unchanged.").format(
                    typed=repr(typed)
                )
            )
            self._show_live_key(item, act)
            return

        clash = conflicting_action(self._actions(), typed, exclude=act)
        act.setShortcut(sequence)
        store_override(act, typed)
        self._show_live_key(item, act)
        self._sync_parent_letters()

        if clash is not None:
            self._notice.setText(
                tr("{typed} is also bound to '{action}'. Both will respond to it.").format(
                    typed=typed, action=_clean_action_label(clash.text())
                )
            )
        else:
            self._notice.setText("")

    def _reset_selected(self) -> None:
        """Give the selected rows all of their built-in shortcuts back."""
        self._reset_rows({index.row() for index in self._table.selectedIndexes()})

    def _reset_all(self) -> None:
        """Restore built-in shortcuts across every listed command."""
        self._reset_rows(set(range(self._table.rowCount())))

    def _reset_rows(self, rows: set[int]) -> None:
        for row in sorted(rows):
            item = self._table.item(row, 1)
            if item is None:
                continue
            act = item.data(Qt.ItemDataRole.UserRole)
            if not isinstance(act, QAction):
                continue
            clear_override(act)
            restore_default_shortcuts(act)
            self._show_live_key(item, act)
        self._sync_parent_letters()
        self._notice.setText("")

    def _show_live_key(self, item: QTableWidgetItem, act: QAction) -> None:
        """Show all of the action's active shortcuts without re-entering the edit handler."""
        blocked = self._table.blockSignals(True)
        try:
            item.setText(_format_action_keys(act))
        finally:
            self._table.blockSignals(blocked)
