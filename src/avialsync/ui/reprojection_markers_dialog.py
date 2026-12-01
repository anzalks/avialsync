"""Dialog for choosing per-camera 3D markers for 2D reprojection overlay and export."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import (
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

from avialsync.core.commands import SetReprojectionMarkersCommand
from avialsync.core.reprojected_pose_export import match_3d_to_2d_names
from avialsync.core.sidecar_names import on_disk
from avialsync.ui.batch_import_dialog import _disambiguated_video_names
from avialsync.ui.controllers import calibration_controller
from avialsync.ui.i18n import tr
from avialsync.ui.reprojected_pose_export import (
    available_3d_markers,
    calibrated_camera_paths,
    camera_2d_points,
)
from avialsync.ui.tables import ThemedTable
from avialsync.ui.tracking_colors import color_for_point

if TYPE_CHECKING:
    from avialsync.ui.main_window import MainWindow

__all__ = [
    "CameraViewSpec",
    "ReprojectionMarkersDialog",
    "open_reprojection_markers_dialog",
]


def _swatch_icon(rgb: tuple[int, int, int]) -> QIcon:
    pixmap = QPixmap(12, 12)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(QColor(18, 20, 24, 200))
    painter.setBrush(QColor(*rgb))
    painter.drawEllipse(1, 1, 10, 10)
    painter.end()
    return QIcon(pixmap)


class CameraViewSpec:
    """Metadata for one calibrated camera column in :class:`ReprojectionMarkersDialog`."""

    def __init__(
        self,
        video: str,
        label: str,
        pose_2d_name: str | None = None,
        points_2d: Sequence[str] = (),
    ) -> None:
        self.video = video
        self.label = label
        self.pose_2d_name = pose_2d_name
        self.points_2d = tuple(points_2d)


class ReprojectionMarkersDialog(QDialog):
    """Select which 3D markers project onto each calibrated camera view and CSV export."""

    def __init__(
        self,
        markers: Sequence[str],
        views: Sequence[CameraViewSpec],
        initial_selected: Mapping[str, Sequence[str]],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(tr("Pick Reprojection Markers"))
        self.setMinimumSize(720, 420)
        self.resize(820, 480)
        self._markers = list(markers)
        self._views = list(views)

        layout = QVBoxLayout(self)
        intro = QLabel(
            tr(
                "Choose which 3D markers are projected onto each camera view and written "
                "to its reprojected 2D CSV export. Unchecked markers keep their original "
                "2D values in exported copies."
            ),
            self,
        )
        intro.setWordWrap(True)
        layout.addWidget(intro)
        layout.addLayout(self._build_toolbar())
        layout.addWidget(self._build_table(initial_selected), 1)

        footer = QHBoxLayout()
        self._summary_label = QLabel(self)
        footer.addWidget(self._summary_label, 1)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel,
            self,
        )
        apply_btn = buttons.button(QDialogButtonBox.StandardButton.Ok)
        apply_btn.setText(tr("Apply"))
        apply_btn.setAccessibleName(tr("Apply reprojection marker selection"))
        apply_btn.setAccessibleDescription(tr("Save per-camera 3D reprojection marker selections"))
        cancel_btn = buttons.button(QDialogButtonBox.StandardButton.Cancel)
        cancel_btn.setAccessibleName(tr("Cancel reprojection marker changes"))
        cancel_btn.setAccessibleDescription(
            tr("Close without changing reprojection marker selections")
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        footer.addWidget(buttons)
        layout.addLayout(footer)
        self._refresh_summary()

    def _build_toolbar(self) -> QHBoxLayout:
        row = QHBoxLayout()
        self._filter_edit = QLineEdit(self)
        self._filter_edit.setPlaceholderText(tr("Filter markers…"))
        self._filter_edit.setClearButtonEnabled(True)
        self._filter_edit.setAccessibleName(tr("Filter 3D markers"))
        self._filter_edit.setAccessibleDescription(
            tr("Show only 3D markers whose name matches this text")
        )
        self._filter_edit.textChanged.connect(self._apply_filter)
        row.addWidget(self._filter_edit, 1)

        self._scope_combo = QComboBox(self)
        self._scope_combo.addItem(tr("All camera views"), "")
        for view in self._views:
            self._scope_combo.addItem(view.label, view.video)
        self._scope_combo.setAccessibleName(tr("Camera view scope for bulk selection"))
        self._scope_combo.setAccessibleDescription(
            tr("Choose whether Select All and Clear All act on every view or one camera")
        )
        row.addWidget(self._scope_combo)

        self._select_all_btn = QPushButton(tr("Select All"), self)
        self._select_all_btn.setAccessibleName(tr("Select all visible markers in scope"))
        self._select_all_btn.setAccessibleDescription(
            tr("Enable every visible 3D marker for the chosen camera scope")
        )
        self._select_all_btn.clicked.connect(lambda: self._set_visible_checked(True))
        row.addWidget(self._select_all_btn)

        self._clear_all_btn = QPushButton(tr("Clear All"), self)
        self._clear_all_btn.setAccessibleName(tr("Clear all visible markers in scope"))
        self._clear_all_btn.setAccessibleDescription(
            tr("Disable every visible 3D marker for the chosen camera scope")
        )
        self._clear_all_btn.clicked.connect(lambda: self._set_visible_checked(False))
        row.addWidget(self._clear_all_btn)
        return row

    def _build_table(self, initial_selected: Mapping[str, Sequence[str]]) -> ThemedTable:
        self._table = ThemedTable(len(self._markers), 1 + len(self._views), self)
        headers = [tr("3D Marker"), *(view.label for view in self._views)]
        self._table.setHorizontalHeaderLabels(headers)
        self._table.setWordWrap(False)
        self._table.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        self._table.verticalHeader().hide()
        self._table.setSelectionMode(QTableWidget.SelectionMode.NoSelection)
        self._table.setAccessibleName(tr("3D markers per camera view"))
        self._table.setAccessibleDescription(
            tr("Tick which 3D markers are reprojected and exported in each camera view")
        )
        header = self._table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        for col in range(1, 1 + len(self._views)):
            header.setSectionResizeMode(col, QHeaderView.ResizeMode.Stretch)

        matched_by_view = [
            {v3d: k2d for k2d, v3d in match_3d_to_2d_names(self._markers, view.points_2d).items()}
            for view in self._views
        ]
        chosen_sets = {
            view.video: set(initial_selected.get(view.video, self._markers)) for view in self._views
        }
        for row_idx, marker in enumerate(self._markers):
            name_item = QTableWidgetItem(_swatch_icon(color_for_point(marker)), marker)
            name_item.setFlags(name_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
            name_item.setToolTip(
                tr("Double-click to toggle '{name}' across all views").format(name=marker)
            )
            self._table.setItem(row_idx, 0, name_item)
            for v_idx, view in enumerate(self._views):
                cell = QTableWidgetItem()
                cell.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsUserCheckable)
                checked = marker in chosen_sets[view.video]
                cell.setCheckState(Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)
                cell.setToolTip(
                    self._cell_tooltip(marker, view, matched_by_view[v_idx].get(marker))
                )
                self._table.setItem(row_idx, v_idx + 1, cell)

        self._table.itemChanged.connect(lambda _item: self._refresh_summary())
        self._table.cellDoubleClicked.connect(self._on_cell_double_clicked)
        return self._table

    @staticmethod
    def _cell_tooltip(marker: str, view: CameraViewSpec, matched_2d: str | None) -> str:
        if view.pose_2d_name:
            if matched_2d:
                return tr("Replaces '{col}' (x, y) in {file}; likelihood stays untouched.").format(
                    col=matched_2d, file=view.pose_2d_name
                )
            if view.points_2d:
                return tr(
                    "Shown on {view} overlay; {file} has no matching 2D column for '{marker}'."
                ).format(view=view.label, file=view.pose_2d_name, marker=marker)
            return tr("Reprojected onto {view} ({file}).").format(
                view=view.label, file=view.pose_2d_name
            )
        stem = on_disk(view.video).stem
        return tr(
            "Projected onto {view} and included in standalone {stem}_reprojected.csv."
        ).format(view=view.label, stem=stem)

    def _apply_filter(self, text: str) -> None:
        needle = text.strip().lower()
        for row_idx, marker in enumerate(self._markers):
            self._table.setRowHidden(row_idx, bool(needle and needle not in marker.lower()))

    def _set_visible_checked(self, checked: bool) -> None:
        scope_video = str(self._scope_combo.currentData() or "")
        cols = [
            idx + 1
            for idx, view in enumerate(self._views)
            if not scope_video or view.video == scope_video
        ]
        state = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
        self._table.blockSignals(True)
        for row_idx in range(len(self._markers)):
            if self._table.isRowHidden(row_idx):
                continue
            for col in cols:
                item = self._table.item(row_idx, col)
                if item is not None:
                    item.setCheckState(state)
        self._table.blockSignals(False)
        self._refresh_summary()

    def _on_cell_double_clicked(self, row_idx: int, col_idx: int) -> None:
        if col_idx != 0 or not (0 <= row_idx < len(self._markers)):
            return
        items = [self._table.item(row_idx, c) for c in range(1, 1 + len(self._views))]
        valid = [it for it in items if it is not None]
        if not valid:
            return
        all_checked = all(it.checkState() == Qt.CheckState.Checked for it in valid)
        target = Qt.CheckState.Unchecked if all_checked else Qt.CheckState.Checked
        self._table.blockSignals(True)
        for it in valid:
            it.setCheckState(target)
        self._table.blockSignals(False)
        self._refresh_summary()

    def _refresh_summary(self) -> None:
        selected = self.selected_by_video()
        total = len(self._markers)
        parts = [f"{view.label}: {len(selected[view.video])}/{total}" for view in self._views]
        self._summary_label.setText(" · ".join(parts))

    def selected_by_video(self) -> dict[str, list[str]]:
        """Return the ticked 3D marker names per calibrated camera view."""
        chosen: dict[str, list[str]] = {}
        for v_idx, view in enumerate(self._views):
            col = v_idx + 1
            chosen[view.video] = [
                marker
                for row_idx, marker in enumerate(self._markers)
                if (item := self._table.item(row_idx, col)) is not None
                and item.checkState() == Qt.CheckState.Checked
            ]
        return chosen


def open_reprojection_markers_dialog(window: MainWindow, *, parent: QWidget | None = None) -> bool:
    """Open the per-view reprojection marker picker, acquiring calibration if needed."""
    if not calibrated_camera_paths(window):

        def _after_calibration() -> None:
            _present_picker(window, parent=parent)

        calibration_controller.acquire_calibration(window, _after_calibration, lambda: None)
        return False
    return _present_picker(window, parent=parent)


def _present_picker(window: MainWindow, *, parent: QWidget | None = None) -> bool:
    markers = available_3d_markers(window)
    cameras = calibrated_camera_paths(window)
    if not markers or not cameras:
        window.notifications.show_warning(
            tr("Load 3D tracking and calibrated camera videos before picking reprojection markers.")
        )
        return False
    short_names = _disambiguated_video_names(cameras)
    views: list[CameraViewSpec] = []
    for video in cameras:
        pose_file, pts_2d = camera_2d_points(window, video)
        views.append(
            CameraViewSpec(
                video=video,
                label=short_names.get(video, Path(video).name),
                pose_2d_name=pose_file,
                points_2d=pts_2d,
            )
        )
    initial = {
        video: window.reprojection_selection.selected_for(video, markers) for video in cameras
    }
    dialog = ReprojectionMarkersDialog(markers, views, initial, parent or window)
    if dialog.exec() != QDialog.DialogCode.Accepted:
        return False

    before = window.reprojection_selection.snapshot()
    after = window.reprojection_selection.build_snapshot(dialog.selected_by_video(), markers)
    calibrated_set = set(cameras)
    for cam, names in before.items():
        if cam not in calibrated_set:
            after[cam] = names
    if after == before:
        return False
    window.document.execute(
        SetReprojectionMarkersCommand(before=before, after=after),
        window._mutations,
    )
    if parent is None and not any(
        window.overlay_state.is_visible("tracking.reprojection", cam)
        or window.overlay_state.is_visible("tracking.reprojection_skeleton", cam)
        for cam in cameras
    ):
        window.notifications.show_success(
            tr("Reprojection marker selection updated."),
            action_label=tr("Show 3D Reprojection"),
            on_action=lambda: window._on_overlay_toggled("tracking.reprojection", True),
        )
    return True
