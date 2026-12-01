"""Qt tests for ExportChangesDialog row validation and accessibility."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt

from avialsync.ui.accessibility import apply_accessibility, unnamed_widgets
from avialsync.ui.export_dialog import (
    ANNOTATIONS,
    REPROJECTED_POSE,
    RETRAINING_SET,
    ExportChangesDialog,
    ExportItem,
)


def test_export_dialog_disables_export_on_zero_checked_blank_or_duplicate_targets(
    qtbot, tmp_path: Path
) -> None:
    empty_dlg = ExportChangesDialog([])
    qtbot.addWidget(empty_dlg)
    assert not empty_dlg._export_button.isEnabled()

    items = [
        ExportItem(
            kind=ANNOTATIONS,
            title="Annotations",
            detail="2 flags",
            target=tmp_path / "annotations.csv",
        ),
        ExportItem(
            kind=REPROJECTED_POSE,
            title="Reprojected 2D pose — CamA.mp4",
            detail="Projected coordinates",
            target=tmp_path / "CamA_reprojected.csv",
        ),
    ]
    dlg = ExportChangesDialog(items)
    qtbot.addWidget(dlg)
    dlg.show()
    qtbot.waitExposed(dlg)

    apply_accessibility(dlg)
    assert unnamed_widgets(dlg) == []
    assert dlg._export_button.isEnabled()

    # 1. Unchecking every row disables Export with a clear tooltip
    dlg._table.item(0, 0).setCheckState(Qt.CheckState.Unchecked)
    dlg._table.item(1, 0).setCheckState(Qt.CheckState.Unchecked)
    assert not dlg._export_button.isEnabled()
    assert dlg._export_button.toolTip()

    # 2. Ticking a row with a blank destination disables Export
    dlg._table.item(0, 0).setCheckState(Qt.CheckState.Checked)
    assert dlg._export_button.isEnabled()
    dlg._table.item(0, 1).setText("   ")
    assert not dlg._export_button.isEnabled()
    assert dlg._export_button.toolTip()

    # 3. Duplicate destination across two ticked rows disables Export
    shared = str(tmp_path / "same_output.csv")
    dlg._table.item(0, 1).setText(shared)
    dlg._table.item(1, 0).setCheckState(Qt.CheckState.Checked)
    dlg._table.item(1, 1).setText(shared)
    assert not dlg._export_button.isEnabled()
    assert "distinct" in dlg._export_button.toolTip().lower()

    # Unticking the colliding second row re-enables Export immediately
    dlg._table.item(1, 0).setCheckState(Qt.CheckState.Unchecked)
    assert dlg._export_button.isEnabled()


def test_export_dialog_preserve_edits_keeps_user_changes(qtbot, tmp_path: Path) -> None:
    item_ann = ExportItem(
        kind=ANNOTATIONS,
        title="Annotations",
        detail="1 flag",
        target=tmp_path / "ann.csv",
    )
    item_ret = ExportItem(
        kind=RETRAINING_SET,
        title="Retraining",
        detail="1 frame",
        target=tmp_path / "retrain",
        source_id="pose.csv",
        video="cam.mp4",
        scorer="alice",
    )
    dlg = ExportChangesDialog([item_ann, item_ret])
    qtbot.addWidget(dlg)

    custom_ann = str(tmp_path / "custom_ann.csv")
    dlg._table.item(0, 1).setText(custom_ann)
    scorer_edit = dlg._table.cellWidget(1, 3)
    scorer_edit.setText("bob")

    dlg.set_items([item_ann, item_ret], preserve_edits=True)
    chosen = dlg.selected_items()
    assert chosen[0].target == Path(custom_ann)
    assert chosen[1].scorer == "bob"
