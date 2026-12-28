"""Modal editor dialog for configuring 1–9 ethogram hotkeys and exclusion groups."""

from __future__ import annotations

from typing import TYPE_CHECKING

from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QVBoxLayout,
    QWidget,
)

from avialsync.ui.design_tokens import ControlRole, apply_role, spacing
from avialsync.ui.i18n import tr

if TYPE_CHECKING:
    from avialsync.ui.ethogram_bar import EthogramSlot

__all__ = ["EthogramConfigDialog"]


class EthogramConfigDialog(QDialog):
    """Edit behavioral labels, Point/Bout modes, and mutual-exclusion groups for keys 1–9."""

    def __init__(self, slots: list[EthogramSlot], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(tr("Configure Ethogram Hotkeys (1–9)"))
        self.setAccessibleName(tr("Configure Ethogram Hotkeys"))
        layout = QVBoxLayout(self)
        lead = QLabel(
            tr(
                "Assign behaviors to number keys 1–9. A Point adds an instant flag; "
                "a Bout starts on the first press and records a range on the second press. "
                "Bouts in the same exclusion group end automatically when another starts."
            ),
            self,
        )
        lead.setWordWrap(True)
        layout.addWidget(lead)

        form = QFormLayout()
        self._edits: list[tuple[int, QLineEdit, QComboBox, QComboBox]] = []
        for slot in slots:
            row = QWidget(self)
            row_layout = QHBoxLayout(row)
            row_layout.setContentsMargins(0, 0, 0, 0)
            row_layout.setSpacing(spacing("xs"))
            edit = QLineEdit(slot.label, row)
            edit.setPlaceholderText(tr("(unused)"))
            edit.setAccessibleName(tr("Label for hotkey {digit}").format(digit=slot.digit))
            combo = QComboBox(row)
            combo.addItem(tr("Bout (start/stop)"), "bout")
            combo.addItem(tr("Point (instant)"), "point")
            combo.setCurrentIndex(1 if slot.mode == "point" else 0)
            combo.setAccessibleName(tr("Mode for hotkey {digit}").format(digit=slot.digit))
            grp_combo = QComboBox(row)
            grp_combo.addItem(tr("No group"), "")
            for grp in ("A", "B", "C", "D"):
                grp_combo.addItem(tr("Group {g} (exclusive)").format(g=grp), grp)
            grp_combo.setCurrentIndex(max(0, grp_combo.findData(slot.group)))
            grp_combo.setAccessibleName(
                tr("Exclusion group for hotkey {digit}").format(digit=slot.digit)
            )
            row_layout.addWidget(edit, 1)
            row_layout.addWidget(combo)
            row_layout.addWidget(grp_combo)
            form.addRow(tr("Key {digit}:").format(digit=slot.digit), row)
            self._edits.append((slot.digit, edit, combo, grp_combo))
        layout.addLayout(form)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel,
            self,
        )
        for btn in buttons.buttons():
            apply_role(btn, ControlRole.SECONDARY)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def result_slots(self) -> list[EthogramSlot]:
        from avialsync.ui.ethogram_bar import EthogramSlot

        return [
            EthogramSlot(
                digit=digit,
                label=edit.text().strip(),
                mode="point" if combo.currentData() == "point" else "bout",
                group=str(grp_combo.currentData() or ""),
            )
            for digit, edit, combo, grp_combo in self._edits
        ]
