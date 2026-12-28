"""Undoable physical-prop renaming dialog and command builder ( all 5 prop kinds)."""

from __future__ import annotations

import dataclasses
from pathlib import Path
from typing import TYPE_CHECKING, Any

from PySide6.QtGui import QShowEvent
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QLabel,
    QLineEdit,
    QVBoxLayout,
    QWidget,
)

from avialsync.core.arena_props import ArenaProp
from avialsync.core.commands import BatchCommand, SetPhysicalPropCommand, SetWheelCommand
from avialsync.core.errors import PropModelError
from avialsync.core.physical_props import BallProp, BeltProp, Ladder, PhysicalProp
from avialsync.core.prop_file import prop_path
from avialsync.core.wheel import Wheel
from avialsync.ui.accessibility import apply_accessibility
from avialsync.ui.controllers import rig_paths
from avialsync.ui.i18n import tr

if TYPE_CHECKING:
    from avialsync.ui.props_app import PropsApp

__all__ = ["PropRenameDialog", "ask_prop_rename", "rename_saved_prop"]


class PropRenameDialog(QDialog):
    """Modal prompt requested by the user to rename an existing physical prop."""

    def __init__(
        self,
        old_name: str,
        folder: Path,
        taken_casefold: set[str],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._old_name = old_name
        self._folder = folder
        self._taken = taken_casefold - {old_name.casefold()}
        self.setWindowTitle(tr("Rename Physical Prop"))
        self.setAccessibleName(tr("Rename physical prop dialog"))

        layout = QVBoxLayout(self)
        lead = QLabel(
            tr("Enter a new filename-safe name for “{name}”:").format(name=old_name), self
        )
        lead.setWordWrap(True)
        layout.addWidget(lead)

        self.edit = QLineEdit(old_name, self)
        self.edit.setAccessibleName(tr("New physical prop name"))
        self.edit.setAccessibleDescription(
            tr("Unique filename-safe name for this physical prop in the recording.")
        )
        self.edit.selectAll()
        layout.addWidget(self.edit)

        self.problem = QLabel("", self)
        self.problem.setWordWrap(True)
        self.problem.setAccessibleName(tr("Prop name validation message"))
        layout.addWidget(self.problem)

        self.buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel, self
        )
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        layout.addWidget(self.buttons)
        self.edit.textChanged.connect(self._validate)
        self._validate(old_name)

    def showEvent(self, event: QShowEvent) -> None:  # noqa: N802
        super().showEvent(event)
        apply_accessibility(self)

    def _validate(self, text: str) -> None:
        clean = text.strip()
        err = ""
        if not clean:
            err = tr("Enter a prop name.")
        elif clean == self._old_name:
            err = tr("Enter a different name.")
        elif clean.casefold() in self._taken:
            err = tr("That prop name is already used in this recording.")
        else:
            try:
                prop_path(self._folder, clean)
            except PropModelError as exc:
                err = str(exc)
        self.problem.setText(err)
        self.problem.setVisible(bool(err))
        ok_btn = self.buttons.button(QDialogButtonBox.StandardButton.Ok)
        if ok_btn is not None:
            ok_btn.setEnabled(not err)


def ask_prop_rename(
    parent: QWidget | None, old_name: str, folder: Path, taken_names: set[str]
) -> str | None:
    """Prompt the user for a validated replacement prop name; ``None`` if cancelled."""
    dlg = PropRenameDialog(old_name, folder, {n.casefold() for n in taken_names}, parent=parent)
    if dlg.exec() != QDialog.DialogCode.Accepted:
        return None
    return dlg.edit.text().strip() or None


def _renamed_copy(prop: PhysicalProp, clean: str) -> PhysicalProp:
    if isinstance(prop, Wheel):
        return dataclasses.replace(prop, spec=dataclasses.replace(prop.spec, name=clean))
    if isinstance(prop, Ladder):
        return dataclasses.replace(prop, name=clean)
    if isinstance(prop, BeltProp):
        return dataclasses.replace(prop, name=clean)
    if isinstance(prop, BallProp):
        return dataclasses.replace(prop, name=clean)
    if isinstance(prop, ArenaProp):
        return dataclasses.replace(prop, name=clean)
    raise PropModelError(f"Unsupported prop: {type(prop).__name__}")


def rename_saved_prop(app: PropsApp, old_name: str, new_name: str | None = None) -> bool:
    """Rename any saved prop (Ladder, Wheel, Belt, Ball, Arena) as one undo step."""
    prop = app.store.get(old_name)
    if prop is None:
        return False
    folder = app._folders.get(old_name) or rig_paths.pose3d_dir(app.window.rig_paths) or Path(".")
    if new_name is None:
        new_name = ask_prop_rename(app.window, old_name, folder, set(app.store.names()))
    if not new_name:
        return False
    clean = new_name.strip()
    taken_cf = {n.casefold() for n in app.store.names()} - {old_name.casefold()}
    if not clean or clean == old_name or clean.casefold() in taken_cf:
        return False
    try:
        prop_path(folder, clean)
        renamed = _renamed_copy(prop, clean)
    except Exception as exc:  # noqa: BLE001
        app._status(str(exc))
        return False

    app.cancel_step()
    before_sel = app.window.prop_tracking_selection.snapshot()
    after_sel = dict(before_sel)
    if old_name in after_sel:
        after_sel[clean] = after_sel.pop(old_name)
    changed_sel = after_sel != before_sel

    lbl = tr("Rename prop {old} to {new}").format(old=old_name, new=clean)
    cmds: list[Any]
    if isinstance(prop, Wheel) and isinstance(renamed, Wheel):
        cmds = [
            SetWheelCommand(old_name, prop, None),
            SetWheelCommand(
                clean,
                None,
                renamed,
                before_prop_selection=before_sel if changed_sel else None,
                after_prop_selection=after_sel if changed_sel else None,
            ),
        ]
    else:
        cmds = [
            SetPhysicalPropCommand(old_name, prop, None, lbl),
            SetPhysicalPropCommand(
                clean,
                None,
                renamed,
                lbl,
                before_prop_selection=before_sel if changed_sel else None,
                after_prop_selection=after_sel if changed_sel else None,
            ),
        ]
    app.window.document.execute(BatchCommand(tuple(cmds), label=lbl), app.window._mutations)
    if app.panel is not None:
        from avialsync.core.prop_file import prop_kind

        app.panel.select_prop(clean, prop_kind(renamed))
    app._status(tr("Renamed {old} to {new}.").format(old=old_name, new=clean))
    return True
