"""Dialog for selecting 3D/2D prop tracking feature subsets, targets, and derived channels."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from avialsync.core.arena_props import ArenaProp
from avialsync.core.commands import SetPropTrackingSelectionCommand
from avialsync.core.physical_props import BallProp, BeltProp, Ladder, PhysicalProp
from avialsync.core.prop_tracking_selection import (
    PropConfigSnapshot,
    PropFeatureSpec,
    PropTrackingConfig,
    PropTrackingSelectionStore,
)
from avialsync.core.wheel import Wheel
from avialsync.ui.accessibility import apply_accessibility
from avialsync.ui.batch_import_dialog import _disambiguated_video_names
from avialsync.ui.i18n import tr
from avialsync.ui.prop_tracking_channels import cleanup_derived_prop_channels
from avialsync.ui.prop_tracking_export import (
    available_prop_targets,
    derived_specs_for_window,
    plot_derived_prop_channels,
    prop_camera_map,
    prop_features_for_window,
)
from avialsync.ui.reprojection_markers_dialog import _swatch_icon
from avialsync.ui.tables import ThemedTable
from avialsync.ui.tracking_colors import color_for_point

if TYPE_CHECKING:
    from avialsync.ui.main_window import MainWindow

__all__ = [
    "PropDialogEntry",
    "PropTrackingDialog",
    "open_prop_tracking_dialog",
]


@dataclass(frozen=True)
class PropDialogEntry:
    """Metadata for one physical prop in :class:`PropTrackingDialog`."""

    name: str
    kind_label: str
    features: tuple[PropFeatureSpec, ...]
    targets: tuple[tuple[str, str], ...]
    derived_specs: tuple[tuple[str, str, str], ...]


@dataclass
class _DraftChoice:
    features: list[str]
    targets: list[str]
    include_derived: bool


class PropTrackingDialog(QDialog):
    """Select which landmarks, 3D/2D CSV targets, and derived channels export per prop."""

    def __init__(
        self,
        entries: Sequence[PropDialogEntry],
        initial: Mapping[str, PropTrackingConfig],
        parent: QWidget | None = None,
        *,
        on_plot_derived: Callable[[str], None] | None = None,
        on_remove_derived: Callable[[str], None] | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(tr("Pick Prop Tracking Features"))
        self.setMinimumSize(760, 460)
        self.resize(860, 520)
        self._entries = list(entries)
        self._by_name = {e.name: e for e in self._entries}
        self._on_plot_derived = on_plot_derived
        self._on_remove_derived = on_remove_derived
        self._current_prop = self._entries[0].name if self._entries else ""
        self._drafts: dict[str, _DraftChoice] = {}
        for entry in self._entries:
            cfg = initial.get(entry.name, PropTrackingConfig())
            all_f = [f.feature_id for f in entry.features]
            all_t = [t[0] for t in entry.targets]
            self._drafts[entry.name] = _DraftChoice(
                features=all_f if cfg.features is None else [f for f in all_f if f in cfg.features],
                targets=all_t if cfg.targets is None else [t for t in all_t if t in cfg.targets],
                include_derived=cfg.include_derived,
            )

        self._target_checks: list[tuple[str, QCheckBox]] = []
        layout = QVBoxLayout(self)
        intro = QLabel(
            tr(
                "Choose which physical-prop landmarks, 3D/2D CSV outputs, and optional "
                "derived kinematic channels to export. Exported CSVs match session frames "
                "and open directly as 3D or 2D tracking."
            ),
            self,
        )
        intro.setWordWrap(True)
        layout.addWidget(intro)
        if len(self._entries) > 1:
            layout.addLayout(self._build_prop_selector())
        self._targets_row = QHBoxLayout()
        layout.addLayout(self._targets_row)
        layout.addLayout(self._build_derived_row())
        layout.addLayout(self._build_toolbar())
        layout.addWidget(self._build_table(), 1)
        layout.addLayout(self._build_footer())
        if self._current_prop:
            self._load_prop_into_ui(self._current_prop)
        apply_accessibility(self)

    def _build_prop_selector(self) -> QHBoxLayout:
        row = QHBoxLayout()
        lbl = QLabel(tr("Physical prop:"), self)
        row.addWidget(lbl)
        self._prop_combo = QComboBox(self)
        lbl.setBuddy(self._prop_combo)
        for entry in self._entries:
            self._prop_combo.addItem(f"{entry.name} ({entry.kind_label})", entry.name)
        self._prop_combo.setAccessibleName(tr("Physical prop"))
        self._prop_combo.setAccessibleDescription(
            tr("Choose which physical prop to configure for 3D and 2D tracking export")
        )
        self._prop_combo.currentIndexChanged.connect(self._on_prop_switched)
        row.addWidget(self._prop_combo, 1)
        return row

    def _build_derived_row(self) -> QHBoxLayout:
        row = QHBoxLayout()
        self._derived_check = QCheckBox(tr("Include derived kinematic channels in 3D CSV"), self)
        self._derived_check.setAccessibleName(
            tr("Include derived kinematic channels in 3D prop CSV")
        )
        self._derived_check.setAccessibleDescription(
            tr("Write turn angle, angular velocity, linear speed, or quaternion channels")
        )
        self._derived_check.toggled.connect(lambda _on: self._sync_current_draft())
        row.addWidget(self._derived_check, 1)

        self._plot_derived_btn = QPushButton(tr("Plot Derived Channels"), self)
        self._plot_derived_btn.setAccessibleName(tr("Plot derived kinematic channels on timeline"))
        self._plot_derived_btn.setAccessibleDescription(
            tr("Compute and add this prop's kinematic channels to the plot pane now")
        )
        self._plot_derived_btn.clicked.connect(self._handle_plot_derived)
        row.addWidget(self._plot_derived_btn)

        self._remove_derived_btn = QPushButton(tr("Remove Plotted Traces"), self)
        self._remove_derived_btn.setAccessibleName(tr("Remove plotted derived prop channels"))
        self._remove_derived_btn.setAccessibleDescription(
            tr("Remove this prop's plotted kinematic traces from the plot pane")
        )
        self._remove_derived_btn.clicked.connect(self._handle_remove_derived)
        row.addWidget(self._remove_derived_btn)
        return row

    def _build_toolbar(self) -> QHBoxLayout:
        row = QHBoxLayout()
        self._filter_edit = QLineEdit(self)
        self._filter_edit.setPlaceholderText(tr("Filter prop features…"))
        self._filter_edit.setClearButtonEnabled(True)
        self._filter_edit.setAccessibleName(tr("Filter prop features"))
        self._filter_edit.setAccessibleDescription(
            tr("Show only prop features whose label or column stem matches this text")
        )
        self._filter_edit.textChanged.connect(self._apply_filter)
        row.addWidget(self._filter_edit, 1)

        self._all_btn = QPushButton(tr("Select All"), self)
        self._all_btn.setAccessibleName(tr("Select all visible prop features"))
        self._all_btn.setAccessibleDescription(tr("Enable every visible feature row"))
        self._all_btn.clicked.connect(lambda: self._set_features_checked("all"))
        row.addWidget(self._all_btn)

        self._ref_btn = QPushButton(tr("Clicked Reference Only"), self)
        self._ref_btn.setAccessibleName(tr("Select clicked reference features only"))
        self._ref_btn.setAccessibleDescription(
            tr("Keep clicked bars, steps, or marks and uncheck generated rungs or unclicked bars")
        )
        self._ref_btn.clicked.connect(lambda: self._set_features_checked("clicked"))
        row.addWidget(self._ref_btn)

        self._clear_btn = QPushButton(tr("Clear All"), self)
        self._clear_btn.setAccessibleName(tr("Clear all visible prop features"))
        self._clear_btn.setAccessibleDescription(tr("Disable every visible feature row"))
        self._clear_btn.clicked.connect(lambda: self._set_features_checked("none"))
        row.addWidget(self._clear_btn)
        return row

    def _build_table(self) -> ThemedTable:
        self._table = ThemedTable(0, 3, self)
        self._table.setHorizontalHeaderLabels([tr("Feature"), tr("CSV Column Stem"), tr("Group")])
        self._table.setWordWrap(False)
        self._table.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        self._table.verticalHeader().hide()
        self._table.setSelectionMode(QTableWidget.SelectionMode.NoSelection)
        self._table.setAccessibleName(tr("Prop tracking features"))
        self._table.setAccessibleDescription(
            tr("Tick which prop landmarks are included in 3D and 2D tracking CSV exports")
        )
        header = self._table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self._table.itemChanged.connect(lambda _item: self._sync_current_draft())
        return self._table

    def _build_footer(self) -> QHBoxLayout:
        footer = QHBoxLayout()
        self._summary_label = QLabel(self)
        footer.addWidget(self._summary_label, 1)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel,
            self,
        )
        apply_btn = buttons.button(QDialogButtonBox.StandardButton.Ok)
        apply_btn.setText(tr("Apply"))
        apply_btn.setAccessibleName(tr("Apply prop tracking feature selection"))
        cancel_btn = buttons.button(QDialogButtonBox.StandardButton.Cancel)
        cancel_btn.setAccessibleName(tr("Cancel prop tracking feature changes"))
        buttons.accepted.connect(self._accept_with_sync)
        buttons.rejected.connect(self.reject)
        footer.addWidget(buttons)
        return footer

    def _on_prop_switched(self, index: int) -> None:
        self._sync_current_draft()
        name = str(self._prop_combo.itemData(index) or "")
        if name in self._by_name:
            self._current_prop = name
            self._load_prop_into_ui(name)

    def _load_prop_into_ui(self, prop_name: str) -> None:
        entry = self._by_name[prop_name]
        draft = self._drafts[prop_name]
        self._rebuild_target_checks(entry, draft)

        has_derived = bool(entry.derived_specs)
        has_3d_target = any(tid == "3d" for tid, _lbl in entry.targets)
        self._derived_check.blockSignals(True)
        self._derived_check.setEnabled(has_derived and has_3d_target)
        self._derived_check.setChecked(draft.include_derived and has_derived and has_3d_target)
        d_names = ", ".join(cid for cid, _l, _u in entry.derived_specs)
        self._derived_check.setText(
            tr("Include derived kinematic channels in 3D CSV ({names})").format(names=d_names)
            if has_derived and has_3d_target
            else tr("Derived kinematic channels ({names}; 2D-only prop)").format(names=d_names)
            if has_derived
            else tr("Include derived kinematic channels in 3D CSV (none for static prop)")
        )
        self._derived_check.blockSignals(False)
        self._plot_derived_btn.setEnabled(has_derived and self._on_plot_derived is not None)
        self._remove_derived_btn.setEnabled(has_derived and self._on_remove_derived is not None)

        chosen_set = set(draft.features)
        self._table.blockSignals(True)
        self._table.setRowCount(len(entry.features))
        for row_idx, spec in enumerate(entry.features):
            feat_item = QTableWidgetItem(_swatch_icon(color_for_point(spec.feature_id)), spec.label)
            feat_item.setFlags(
                (feat_item.flags() & ~Qt.ItemFlag.ItemIsEditable) | Qt.ItemFlag.ItemIsUserCheckable
            )
            feat_item.setData(Qt.ItemDataRole.UserRole, spec.feature_id)
            feat_item.setCheckState(
                Qt.CheckState.Checked if spec.feature_id in chosen_set else Qt.CheckState.Unchecked
            )
            self._table.setItem(row_idx, 0, feat_item)

            stem_item = QTableWidgetItem(spec.feature_id)
            stem_item.setFlags(stem_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
            self._table.setItem(row_idx, 1, stem_item)

            grp_item = QTableWidgetItem(spec.group)
            grp_item.setFlags(grp_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
            self._table.setItem(row_idx, 2, grp_item)
        self._table.blockSignals(False)
        self._apply_filter(self._filter_edit.text())
        self._refresh_summary()

    def _rebuild_target_checks(self, entry: PropDialogEntry, draft: _DraftChoice) -> None:
        while self._targets_row.count():
            child = self._targets_row.takeAt(0)
            widget = child.widget() if child is not None else None
            if widget is not None:
                widget.deleteLater()
        self._target_checks.clear()
        lbl = QLabel(tr("Export outputs:"), self)
        self._targets_row.addWidget(lbl)
        chosen = set(draft.targets)
        for target_id, target_label in entry.targets:
            chk = QCheckBox(target_label, self)
            chk.setChecked(target_id in chosen)
            chk.setAccessibleName(
                tr("Export {target} for {prop}").format(target=target_label, prop=entry.name)
            )
            chk.setAccessibleDescription(
                tr("Include {target} in Export Changes").format(target=target_label)
            )
            chk.toggled.connect(lambda _on: self._sync_current_draft())
            self._targets_row.addWidget(chk)
            self._target_checks.append((target_id, chk))
        self._targets_row.addStretch(1)
        apply_accessibility(self)

    def _apply_filter(self, text: str) -> None:
        if not self._current_prop:
            return
        needle = text.strip().lower()
        entry = self._by_name[self._current_prop]
        for row_idx, spec in enumerate(entry.features):
            haystack = f"{spec.label} {spec.feature_id} {spec.group}".lower()
            self._table.setRowHidden(row_idx, bool(needle and needle not in haystack))

    def _set_features_checked(self, mode: str) -> None:
        if not self._current_prop:
            return
        entry = self._by_name[self._current_prop]
        self._table.blockSignals(True)
        for row_idx, spec in enumerate(entry.features):
            if mode != "clicked" and self._table.isRowHidden(row_idx):
                continue
            item = self._table.item(row_idx, 0)
            if item is None:
                continue
            want = mode == "all" or (mode == "clicked" and spec.clicked_reference)
            item.setCheckState(Qt.CheckState.Checked if want else Qt.CheckState.Unchecked)
        self._table.blockSignals(False)
        self._sync_current_draft()

    def _sync_current_draft(self) -> None:
        if not self._current_prop or self._current_prop not in self._by_name:
            return
        entry = self._by_name[self._current_prop]
        chosen_features: list[str] = []
        for row_idx, spec in enumerate(entry.features):
            item = self._table.item(row_idx, 0)
            if item is not None and item.checkState() == Qt.CheckState.Checked:
                chosen_features.append(spec.feature_id)
        chosen_targets = [tid for tid, chk in self._target_checks if chk.isChecked()]
        self._drafts[self._current_prop] = _DraftChoice(
            features=chosen_features,
            targets=chosen_targets,
            include_derived=(
                self._derived_check.isChecked()
                if entry.derived_specs
                else self._drafts[self._current_prop].include_derived
            ),
        )
        self._refresh_summary()

    def _refresh_summary(self) -> None:
        if not self._current_prop:
            return
        entry = self._by_name[self._current_prop]
        draft = self._drafts[self._current_prop]
        d_count = len(entry.derived_specs) if draft.include_derived else 0
        self._summary_label.setText(
            tr("{f}/{ftot} features · {t}/{ttot} outputs · {d} derived channel(s)").format(
                f=len(draft.features),
                ftot=len(entry.features),
                t=len(draft.targets),
                ttot=len(entry.targets),
                d=d_count,
            )
        )

    def _handle_plot_derived(self) -> None:
        if self._current_prop and self._on_plot_derived is not None:
            self._on_plot_derived(self._current_prop)

    def _handle_remove_derived(self) -> None:
        if self._current_prop and self._on_remove_derived is not None:
            self._on_remove_derived(self._current_prop)

    def _accept_with_sync(self) -> None:
        self._sync_current_draft()
        self.accept()

    def build_snapshot(self) -> PropConfigSnapshot:
        """Normalize edited drafts into a compact :class:`PropTrackingSelectionStore` snapshot."""
        snap: PropConfigSnapshot = {}
        for entry in self._entries:
            draft = self._drafts[entry.name]
            cfg = PropTrackingSelectionStore.build_config(
                chosen_features=draft.features,
                all_features=[f.feature_id for f in entry.features],
                chosen_targets=draft.targets,
                all_targets=[t[0] for t in entry.targets],
                include_derived=draft.include_derived,
            )
            if cfg != PropTrackingConfig():
                snap[entry.name] = (cfg.features, cfg.targets, cfg.include_derived)
        return snap


def _prop_kind_label(prop: PhysicalProp) -> str:
    if isinstance(prop, Wheel):
        return tr("Wheel")
    if isinstance(prop, Ladder):
        return tr("Ladder")
    if isinstance(prop, BeltProp):
        return tr("Belt")
    if isinstance(prop, BallProp):
        return tr("Ball")
    if isinstance(prop, ArenaProp):
        return tr("Arena / Apparatus")
    return tr("Prop")


def _build_dialog_entries(
    window: MainWindow,
    props: Sequence[PhysicalProp],
) -> tuple[list[PropDialogEntry], dict[str, PropTrackingConfig]]:
    short_names = _disambiguated_video_names(window.video_grid.pane_paths())
    entries: list[PropDialogEntry] = []
    initial: dict[str, PropTrackingConfig] = {}
    for prop in props:
        raw_targets = available_prop_targets(window, prop)
        cam_map = prop_camera_map(window, prop)
        target_pairs: list[tuple[str, str]] = []
        if "3d" in raw_targets:
            target_pairs.append(("3d", tr("3D CSV")))
        for video in cam_map:
            if video in raw_targets:
                lbl = short_names.get(video, Path(video).name)
                target_pairs.append((video, tr("2D CSV ({cam})").format(cam=lbl)))
        entries.append(
            PropDialogEntry(
                name=prop.name,
                kind_label=_prop_kind_label(prop),
                features=prop_features_for_window(window, prop),
                targets=tuple(target_pairs),
                derived_specs=derived_specs_for_window(window, prop),
            )
        )
        initial[prop.name] = window.prop_tracking_selection.config_for(prop.name)
    return entries, initial


def open_prop_tracking_dialog(window: MainWindow, *, parent: QWidget | None = None) -> bool:
    """Open the prop tracking feature/target selector and record undoable changes."""
    props = list(window.props_app.store)
    if not props:
        window.notifications.show_warning(
            tr("Add or load a physical prop before picking prop tracking features.")
        )
        return False
    entries, initial = _build_dialog_entries(window, props)

    def _plot_now(prop_name: str) -> None:
        plot_derived_prop_channels(window, prop_name)

    dialog = PropTrackingDialog(
        entries,
        initial,
        parent or window,
        on_plot_derived=_plot_now,
        on_remove_derived=lambda prop_name: cleanup_derived_prop_channels(window, prop_name),
    )
    if dialog.exec() != QDialog.DialogCode.Accepted:
        return False

    store = window.prop_tracking_selection
    before = store.snapshot()
    after = dialog.build_snapshot()
    for existing_name, existing_val in before.items():
        if all(e.name != existing_name for e in entries):
            after[existing_name] = existing_val
    if after == before:
        return False
    window.document.execute(
        SetPropTrackingSelectionCommand(before=before, after=after),
        window._mutations,
    )
    return True
