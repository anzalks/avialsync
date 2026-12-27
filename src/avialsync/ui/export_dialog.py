"""One dialog for everything the user's own work can leave the session as.

Exporting used to be four unrelated menu items and a fifth button on the
annotation panel, each with its own file dialog, its own wording, and — in the
panel's case — its own copy of the CSV layout written on the UI thread.  A user
who had flagged frames *and* corrected points had no single place that said what
they had produced or where it would go.

This lists one row per artifact that actually has content, with the destination
already filled in beside the recording it came from.  Nothing is offered for a
source with nothing to export, so what is on screen is exactly what there is to
save.  Every destination is editable and has a Browse button, so "beside the
data" is a default rather than a rule.

The shape is the one :mod:`avialsync.ui.relink_dialog` and
:mod:`avialsync.ui.batch_import_dialog` already use — an explanatory line, a
table with a control per row, and a standard button box — because a dialog that
invents its own layout reads as a different application's.

Writing happens off the UI thread: an edited copy of a
pose file is a full pass over hundreds of thousands of rows, and a retraining
set decodes a video frame for every corrected image.
"""

from __future__ import annotations

import dataclasses
import os
from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from avialsync.core.dlc_export import training_csv_path
from avialsync.ui.export_destinations import choose_file, choose_folder
from avialsync.ui.i18n import tr
from avialsync.ui.tables import ThemedTable

__all__ = [
    "ANNOTATIONS",
    "CORRECTED_POSE",
    "PHYSICAL_MAPPED_POSE",
    "PROP_TRACKING_2D",
    "PROP_TRACKING_3D",
    "REPROJECTED_POSE",
    "RETRAINING_SET",
    "ExportItem",
    "ExportChangesDialog",
]

#: What an artifact is. The kind decides which writer runs, never the label.
ANNOTATIONS = "annotations"
CORRECTED_POSE = "corrected_pose"
PHYSICAL_MAPPED_POSE = "physical_mapped_pose"
PROP_TRACKING_3D = "prop_tracking_3d"
PROP_TRACKING_2D = "prop_tracking_2d"
REPROJECTED_POSE = "reprojected_pose"
RETRAINING_SET = "retraining_set"

_COLUMNS = ("Export", "Destination", "Format", "Scorer", "")


@dataclasses.dataclass
class ExportItem:
    """One thing that can be written, and where it would go by default."""

    kind: str
    title: str
    detail: str
    target: Path
    #: The pose source this artifact derives from; empty for annotations.
    source_id: str = ""
    #: The video the pose source overlays, for a retraining set's images.
    video: str = ""
    selected: bool = True
    profile: str = "dlc"
    scorer: str = ""
    multi_animal: bool = False


class ExportChangesDialog(QDialog):
    """Choose which artifacts to write, and where each one goes."""

    def __init__(
        self,
        items: list[ExportItem],
        parent: QWidget | None = None,
        *,
        on_pick_reprojection: Callable[[ExportChangesDialog], list[ExportItem] | None]
        | None = None,
        on_pick_prop_features: Callable[[ExportChangesDialog], list[ExportItem] | None]
        | None = None,
        on_map_physical_pose: Callable[[ExportChangesDialog], list[ExportItem] | None]
        | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(tr("Export Changes"))
        self.setMinimumSize(900, 320)
        self.resize(980, 340)
        self._items: list[ExportItem] = []
        self._on_pick_reprojection = on_pick_reprojection
        self._on_pick_prop_features = on_pick_prop_features
        self._on_map_physical_pose = on_map_physical_pose

        layout = QVBoxLayout(self)

        intro = QLabel(
            tr(
                "Only recordings with something to export are listed. Each "
                "destination defaults beside its data. A retraining destination "
                "is a folder whose contents can be copied into your project root."
            )
        )
        intro.setWordWrap(True)
        layout.addWidget(intro)

        self._table = ThemedTable(0, len(_COLUMNS))
        self._table.setHorizontalHeaderLabels([tr(name) for name in _COLUMNS])
        # Disable word-wrap so Windows drive colons ("C:\...") never break onto a
        # clipped second line ("C:..."), and middle-elide long paths so both the
        # root folder and the target filename stay readable.
        self._table.setWordWrap(False)
        self._table.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        header = self._table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        self._table.verticalHeader().hide()
        self._table.setSelectionMode(QTableWidget.SelectionMode.NoSelection)
        self._table.setAccessibleName(tr("Artifacts to export"))
        self._table.setAccessibleDescription(
            tr("Tick what to write, and where each file should go")
        )
        layout.addWidget(self._table)
        layout.addWidget(self._build_button_box())
        self._table.itemChanged.connect(self._update_can_export)
        self.set_items(items)

    def _build_button_box(self) -> QDialogButtonBox:
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        export_btn = buttons.button(QDialogButtonBox.StandardButton.Ok)
        export_btn.setText(tr("Export"))
        export_btn.setAccessibleName(tr("Export selected artifacts"))
        cancel_btn = buttons.button(QDialogButtonBox.StandardButton.Cancel)
        cancel_btn.setAccessibleName(tr("Cancel export"))
        self._pick_markers_button: QPushButton | None = None
        if self._on_pick_reprojection is not None:
            pick_btn = buttons.addButton(
                tr("Pick Reprojection Markers…"),
                QDialogButtonBox.ButtonRole.ActionRole,
            )
            pick_btn.setAccessibleName(tr("Pick reprojection markers per camera view"))
            pick_btn.setAccessibleDescription(
                tr("Choose which 3D markers are reprojected and exported for each camera")
            )
            pick_btn.clicked.connect(self._handle_pick_reprojection)
            self._pick_markers_button = pick_btn
        self._pick_props_button: QPushButton | None = None
        if self._on_pick_prop_features is not None:
            prop_btn = buttons.addButton(
                tr("Pick Prop Tracking Features…"),
                QDialogButtonBox.ButtonRole.ActionRole,
            )
            prop_btn.setAccessibleName(tr("Pick prop tracking features and derived channels"))
            prop_btn.setAccessibleDescription(
                tr("Choose which 3D/2D prop landmarks and kinematic channels are exported")
            )
            prop_btn.clicked.connect(self._handle_pick_prop_features)
            self._pick_props_button = prop_btn
        self._map_physical_button: QPushButton | None = None
        if self._on_map_physical_pose is not None:
            phys_btn = buttons.addButton(
                tr("Map Tracking to Physical Space…"),
                QDialogButtonBox.ButtonRole.ActionRole,
            )
            phys_btn.setAccessibleName(tr("Map tracking to physical space and body form"))
            phys_btn.setAccessibleDescription(
                tr("Configure physical calibration, body-form morphometry, and mapped pose columns")
            )
            phys_btn.clicked.connect(self._handle_map_physical_pose)
            self._map_physical_button = phys_btn
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        self._export_button = export_btn
        return buttons

    def _handle_pick_reprojection(self) -> None:
        if self._on_pick_reprojection is None:
            return
        updated = self._on_pick_reprojection(self)
        if updated is not None:
            self.set_items(updated, preserve_edits=True)

    def _handle_pick_prop_features(self) -> None:
        if self._on_pick_prop_features is None:
            return
        updated = self._on_pick_prop_features(self)
        if updated is not None:
            self.set_items(updated, preserve_edits=True)

    def _handle_map_physical_pose(self) -> None:
        if self._on_map_physical_pose is None:
            return
        updated = self._on_map_physical_pose(self)
        if updated is not None:
            self.set_items(updated, preserve_edits=True)

    def _capture_row_edits(self) -> dict[tuple[str, str, str], tuple[bool, str, str, str]]:
        saved: dict[tuple[str, str, str], tuple[bool, str, str, str]] = {}
        for row, item in enumerate(self._items):
            title = self._table.item(row, 0)
            dest = self._table.item(row, 1)
            if title is None or dest is None:
                continue
            prof_w = self._table.cellWidget(row, 2)
            scor_w = self._table.cellWidget(row, 3)
            prof = (
                str(prof_w.currentData() or item.profile)
                if isinstance(prof_w, QComboBox)
                else item.profile
            )
            scor = scor_w.text() if isinstance(scor_w, QLineEdit) else item.scorer
            saved[(item.kind, item.source_id, item.video)] = (
                title.checkState() == Qt.CheckState.Checked,
                dest.text(),
                prof,
                scor,
            )
        return saved

    def set_items(self, items: list[ExportItem], *, preserve_edits: bool = False) -> None:
        """Populate or refresh export rows, keeping user edits for matching items."""
        prior = self._capture_row_edits() if preserve_edits else {}
        self._items = list(items)
        has_retraining = any(item.kind == RETRAINING_SET for item in self._items)
        self._table.blockSignals(True)
        self._table.setRowCount(len(self._items))
        self._table.setColumnHidden(2, not has_retraining)
        self._table.setColumnHidden(3, not has_retraining)

        for row, item in enumerate(self._items):
            prev = prior.get((item.kind, item.source_id, item.video))
            checked = prev[0] if prev is not None else item.selected
            target_text = prev[1] if prev is not None else str(item.target)
            prof_val = prev[2] if prev is not None else item.profile
            scor_val = prev[3] if prev is not None else item.scorer

            title = QTableWidgetItem(item.title)
            title.setFlags(
                (title.flags() & ~Qt.ItemFlag.ItemIsEditable) | Qt.ItemFlag.ItemIsUserCheckable
            )
            title.setCheckState(Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)
            title.setToolTip(item.detail)
            self._table.setItem(row, 0, title)

            destination = QTableWidgetItem(target_text)
            destination.setToolTip(target_text)
            self._table.setItem(row, 1, destination)

            if item.kind == RETRAINING_SET:
                self._populate_retraining_cells(row, item, prof_val, scor_val)
            else:
                self._table.removeCellWidget(row, 2)
                self._table.removeCellWidget(row, 3)

            browse = QPushButton(tr("Browse…"))
            browse.setAccessibleName(
                tr("Choose a destination for {title}").format(title=item.title)
            )
            browse.clicked.connect(lambda _checked=False, index=row: self._browse(index))
            self._table.setCellWidget(row, 4, browse)

        self._table.blockSignals(False)
        self._update_can_export()

    def _populate_retraining_cells(
        self, row: int, item: ExportItem, prof_val: str, scor_val: str
    ) -> None:
        profile = QComboBox(self._table)
        profile.addItem(tr("DeepLabCut"), "dlc")
        if not item.multi_animal:
            profile.addItem(tr("Lightning Pose (single view)"), "lightning_pose")
        profile.setAccessibleName(tr("Training format for {title}").format(title=item.title))
        profile.setAccessibleDescription(tr("Choose the project format for these labels"))
        profile.setCurrentIndex(max(0, profile.findData(prof_val)))
        self._table.setCellWidget(row, 2, profile)

        scorer = QLineEdit(self._table)
        scorer.setText(scor_val)
        scorer.setPlaceholderText(tr("Project scorer"))
        scorer.setAccessibleName(tr("Project scorer for {title}").format(title=item.title))
        scorer.setAccessibleDescription(tr("Enter the scorer name used by your project"))
        scorer.textChanged.connect(self._update_can_export)
        self._table.setCellWidget(row, 3, scorer)

    def _update_can_export(self, changed: object = None) -> None:
        """Keep destination tooltips synced and validate every checked export row."""
        if isinstance(changed, QTableWidgetItem) and changed.column() == 1:
            text = changed.text().strip()
            if changed.toolTip() != text:
                self._table.blockSignals(True)
                changed.setToolTip(text)
                self._table.blockSignals(False)
        if not self._items:
            self._export_button.setEnabled(False)
            self._export_button.setToolTip(
                tr("Select at least one artifact or reprojection marker to export")
            )
            return
        reason = self._invalid_export_reason()
        self._export_button.setEnabled(reason is None)
        self._export_button.setToolTip(reason or "")

    def _invalid_export_reason(self) -> str | None:
        checked_count = 0
        seen_targets: set[str] = set()
        for row, item in enumerate(self._items):
            title = self._table.item(row, 0)
            if title is None or title.checkState() != Qt.CheckState.Checked:
                continue
            checked_count += 1
            destination = self._table.item(row, 1)
            dest_text = destination.text().strip() if destination is not None else ""
            if not dest_text:
                return tr("Choose a destination for every ticked artifact")
            norm_target = os.path.normcase(os.path.abspath(dest_text))
            if norm_target in seen_targets:
                return tr("Each ticked artifact must have a distinct destination")
            seen_targets.add(norm_target)
            if item.kind == RETRAINING_SET and not self._row_has_valid_scorer(row):
                return tr("Enter a portable scorer name used by the target project")
        if checked_count == 0:
            return tr("Tick at least one artifact to export")
        return None

    def _row_has_valid_scorer(self, row: int) -> bool:
        scorer = self._table.cellWidget(row, 3)
        if not isinstance(scorer, QLineEdit):
            return False
        try:
            training_csv_path(Path("."), "video", scorer.text().strip(), "dlc")
        except ValueError:
            return False
        return True

    def _browse(self, index: int) -> None:
        item = self._table.item(index, 1)
        if item is None:
            return
        target = Path(item.text())
        if self._items[index].kind == RETRAINING_SET:
            parent = choose_folder(
                self, "changes", tr("Choose Export Parent Folder"), target.parent
            )
            chosen = parent / target.name if parent else None
        else:
            chosen = choose_file(
                self,
                "changes",
                tr("Export To"),
                target,
                tr("CSV files (*.csv);;All files (*)"),
            )
        if chosen:
            item.setText(str(chosen))
            item.setToolTip(str(chosen))

    def selected_items(self) -> list[ExportItem]:
        """Return the ticked artifacts, each with the destination as edited."""
        chosen: list[ExportItem] = []
        for row, item in enumerate(self._items):
            title = self._table.item(row, 0)
            destination = self._table.item(row, 1)
            if title is None or destination is None:
                continue
            if title.checkState() != Qt.CheckState.Checked:
                continue
            text = destination.text().strip()
            if not text:
                continue
            target = Path(text)
            if item.kind == RETRAINING_SET:
                profile = self._table.cellWidget(row, 2)
                scorer = self._table.cellWidget(row, 3)
                if not isinstance(profile, QComboBox) or not isinstance(scorer, QLineEdit):
                    continue
                chosen.append(
                    dataclasses.replace(
                        item,
                        target=target,
                        profile=str(profile.currentData()),
                        scorer=scorer.text().strip(),
                        selected=True,
                    )
                )
            else:
                chosen.append(dataclasses.replace(item, target=target, selected=True))
        return chosen
