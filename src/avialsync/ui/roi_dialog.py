"""Non-modal dialog for interactive 2D arena ROIs, multi-well grids, and exclusion masks."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

from PySide6.QtCore import Qt
from PySide6.QtGui import QShowEvent
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from avialsync.core.rois import CircleROI, PolygonROI, WellGridROI
from avialsync.ui import roi_handles
from avialsync.ui.accessibility import apply_accessibility
from avialsync.ui.action_button import ActionButton
from avialsync.ui.i18n import tr

if TYPE_CHECKING:
    from avialsync.ui.roi_tool import ROITool

__all__ = ["ROIDialog"]


class ROIDialog(QDialog):
    """Configure and click-place per-camera ROIs, well plates, and exclusion masks."""

    def __init__(self, tool: ROITool, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._tool = tool
        self.setModal(False)
        self.setWindowTitle(tr("Arena ROIs & Masks"))
        self.setAccessibleName(tr("Arena ROIs and Masks dialog"))
        self.setMinimumWidth(420)

        root = QVBoxLayout(self)
        self._build_camera_and_list(root)
        self._build_new_roi_form(root)
        self._build_action_buttons(root)
        self.refresh()

    def _build_camera_and_list(self, root: QVBoxLayout) -> None:
        cam_form = QFormLayout()
        self.camera_combo = QComboBox(self)
        self.camera_combo.setAccessibleName(tr("Target camera"))
        self.camera_combo.setAccessibleDescription(
            tr("Choose the camera view whose arena ROIs and masks are shown and edited.")
        )
        self.camera_combo.currentIndexChanged.connect(self._on_camera_changed)
        cam_form.addRow(tr("Camera"), self.camera_combo)
        root.addLayout(cam_form)

        self.roi_list = QListWidget(self)
        self.roi_list.setAccessibleName(tr("Saved ROIs on selected camera"))
        self.roi_list.setAccessibleDescription(
            tr("Lists arena boundaries, zones, operant regions, and exclusion masks.")
        )
        self.roi_list.setMaximumHeight(130)
        self.roi_list.currentRowChanged.connect(self._on_roi_selected)
        root.addWidget(self.roi_list)

    def _build_new_roi_form(self, root: QVBoxLayout) -> None:
        form = QFormLayout()
        self.label_edit = QLineEdit(self)
        self.label_edit.setPlaceholderText(tr("e.g. Open Field, Well Plate, Cue LED, Tether Clamp"))
        self.label_edit.setAccessibleName(tr("New ROI label"))
        self.label_edit.setAccessibleDescription(tr("Human-readable label for the next ROI."))
        form.addRow(tr("Label"), self.label_edit)

        self.shape_combo = QComboBox(self)
        self.shape_combo.addItem(tr("Rectangle (2 corners)"), "rect")
        self.shape_combo.addItem(tr("Circle (centre + rim)"), "circle")
        self.shape_combo.addItem(tr("Polygon (multi-click)"), "polygon")
        self.shape_combo.addItem(tr("Multi-well grid (4 corners)"), "well_grid")
        self.shape_combo.setAccessibleName(tr("ROI shape"))
        self.shape_combo.setAccessibleDescription(
            tr("Geometric shape to click on the camera view.")
        )
        self.shape_combo.currentIndexChanged.connect(self._on_shape_changed)
        form.addRow(tr("Shape"), self.shape_combo)

        self.role_combo = QComboBox(self)
        self.role_combo.addItem(tr("Arena boundary"), "arena")
        self.role_combo.addItem(tr("Named zone"), "zone")
        self.role_combo.addItem(tr("Operant hardware / LED"), "operant")
        self.role_combo.addItem(tr("Exclusion mask"), "exclusion")
        self.role_combo.setAccessibleName(tr("ROI semantic role"))
        self.role_combo.setAccessibleDescription(
            tr("Controls whether the region includes arena area, tags events, or masks clutter.")
        )
        form.addRow(tr("Role"), self.role_combo)
        root.addLayout(form)
        self._build_grid_controls(root)

    def _build_grid_controls(self, root: QVBoxLayout) -> None:
        self.grid_widget = QWidget(self)
        grid_row = QHBoxLayout(self.grid_widget)
        grid_row.setContentsMargins(0, 0, 0, 0)
        self.rows_spin = QSpinBox(self.grid_widget)
        self.rows_spin.setRange(1, 32)
        self.rows_spin.setValue(8)
        self.rows_spin.setPrefix(tr("Rows: "))
        self.rows_spin.setAccessibleName(tr("Well-plate rows"))
        self.rows_spin.setAccessibleDescription(tr("Number of well rows in the grid."))
        self.cols_spin = QSpinBox(self.grid_widget)
        self.cols_spin.setRange(1, 48)
        self.cols_spin.setValue(12)
        self.cols_spin.setPrefix(tr("Cols: "))
        self.cols_spin.setAccessibleName(tr("Well-plate columns"))
        self.cols_spin.setAccessibleDescription(tr("Number of well columns in the grid."))
        self.radius_frac_spin = QDoubleSpinBox(self.grid_widget)
        self.radius_frac_spin.setRange(0.10, 0.50)
        self.radius_frac_spin.setSingleStep(0.02)
        self.radius_frac_spin.setDecimals(2)
        self.radius_frac_spin.setValue(0.42)
        self.radius_frac_spin.setPrefix(tr("Well r: "))
        self.radius_frac_spin.setAccessibleName(tr("Well radius fraction"))
        self.radius_frac_spin.setAccessibleDescription(
            tr("Well circle radius as a fraction of cell pitch.")
        )
        grid_row.addWidget(self.rows_spin)
        grid_row.addWidget(self.cols_spin)
        grid_row.addWidget(self.radius_frac_spin)
        self.grid_widget.setVisible(False)
        root.addWidget(self.grid_widget)

    def _build_action_buttons(self, root: QVBoxLayout) -> None:
        self.status_label = QLabel(
            tr("Choose a shape and role, then click Start Clicking on Video."), self
        )
        self.status_label.setWordWrap(True)
        root.addWidget(self.status_label)

        click_row = QHBoxLayout()
        self.start_btn = QPushButton(tr("Start Clicking on Video"), self)
        self.undo_click_btn = QPushButton(tr("Undo Last Click"), self)
        self.finish_poly_btn = QPushButton(tr("Finish Polygon"), self)
        self.cancel_clicks_btn = QPushButton(tr("Cancel Clicks"), self)
        for btn, desc in (
            (self.start_btn, tr("Begin interactive ROI click placement on the selected camera.")),
            (self.undo_click_btn, tr("Remove the most recent placement click.")),
            (self.finish_poly_btn, tr("Close and save the polygon ROI from the current vertices.")),
            (self.cancel_clicks_btn, tr("Discard unfinished ROI clicks.")),
        ):
            btn.setAccessibleName(btn.text())
            btn.setAccessibleDescription(desc)
            click_row.addWidget(btn)
        root.addLayout(click_row)
        self.start_btn.clicked.connect(self._start_clicking)
        self.undo_click_btn.clicked.connect(self._tool.undo_last_click)
        self.finish_poly_btn.clicked.connect(self._tool.finish_polygon)
        self.cancel_clicks_btn.clicked.connect(self._tool.cancel_draft)
        self._build_manage_buttons(root)

    def _build_manage_buttons(self, root: QVBoxLayout) -> None:
        edit_row = QHBoxLayout()
        footer_row = QHBoxLayout()
        self.update_btn = QPushButton(tr("Update Selected ROI"), self)
        self.edit_handles_btn = QPushButton(tr("Adjust Handles"), self)
        self.edit_handles_btn.setCheckable(True)
        self.insert_vertex_btn = QPushButton(tr("Insert Vertex"), self)
        self.delete_vertex_btn = QPushButton(tr("Delete Vertex"), self)
        self.delete_btn = QPushButton(tr("Delete Selected ROI"), self)
        self.clear_btn = QPushButton(tr("Clear Camera ROIs"), self)
        self.calibrate_roi_btn = ActionButton(self)
        if hasattr(self._tool.window, "_act_calibrate_roi"):
            act = self._tool.window._act_calibrate_roi
            self.calibrate_roi_btn.set_action(act)
            self.calibrate_roi_btn.setAccessibleName(
                act.text().replace("&", "").rstrip("…").strip()
            )
            self.calibrate_roi_btn.setAccessibleDescription(act.toolTip())
        self.close_btn = QPushButton(tr("Close"), self)
        for btn, desc in (
            (self.update_btn, tr("Save edited label and role onto the selected ROI (undoable).")),
            (self.edit_handles_btn, tr("Drag or click corners, rim, or vertices on the video.")),
            (self.insert_vertex_btn, tr("Insert a midpoint vertex into the selected polygon ROI.")),
            (self.delete_vertex_btn, tr("Delete the active or last vertex of the polygon ROI.")),
            (self.delete_btn, tr("Remove the highlighted ROI from this camera (undoable).")),
            (self.clear_btn, tr("Remove all ROIs from this camera (undoable).")),
            (self.close_btn, tr("Close the Arena ROIs dialog.")),
        ):
            btn.setAccessibleName(btn.text())
            btn.setAccessibleDescription(desc)
        for w in (
            self.update_btn,
            self.edit_handles_btn,
            self.insert_vertex_btn,
            self.delete_vertex_btn,
            self.delete_btn,
        ):
            edit_row.addWidget(w)
        edit_row.addStretch(1)
        root.addLayout(edit_row)
        footer_row.addWidget(self.clear_btn)
        footer_row.addWidget(self.calibrate_roi_btn)
        footer_row.addStretch(1)
        footer_row.addWidget(self.close_btn)
        root.addLayout(footer_row)
        self.update_btn.clicked.connect(self._update_selected)
        self.edit_handles_btn.toggled.connect(self._toggle_handle_edit)
        self.insert_vertex_btn.clicked.connect(self._insert_polygon_vertex)
        self.delete_vertex_btn.clicked.connect(self._delete_polygon_vertex)
        self.delete_btn.clicked.connect(self._delete_selected)
        self.clear_btn.clicked.connect(self._clear_camera)
        self.close_btn.clicked.connect(self.close)

    def showEvent(self, event: QShowEvent) -> None:  # noqa: N802
        super().showEvent(event)
        apply_accessibility(self)

    def current_camera(self) -> str:
        return str(self.camera_combo.currentData() or "")

    def _on_camera_changed(self, _index: int) -> None:
        self._refresh_list()
        self._sync_button_states()

    def _on_shape_changed(self, _index: int) -> None:
        self.grid_widget.setVisible(self.shape_combo.currentData() == "well_grid")
        self._sync_button_states()

    def _start_clicking(self) -> None:
        camera = self.current_camera()
        if not camera:
            return
        shape = str(self.shape_combo.currentData() or "rect")
        role = str(self.role_combo.currentData() or "arena")
        label = self.label_edit.text().strip()
        self._tool.start_draft(
            camera,
            shape=shape,
            role=role,
            label=label,
            rows=int(self.rows_spin.value()),
            cols=int(self.cols_spin.value()),
            well_radius_fraction=float(self.radius_frac_spin.value()),
        )

    def _selected_roi_id(self) -> str:
        item = self.roi_list.currentItem()
        return str(item.data(Qt.ItemDataRole.UserRole) or "") if item is not None else ""

    def _selected_roi_object(self) -> Any | None:
        camera, roi_id = self.current_camera(), self._selected_roi_id()
        if not camera or not roi_id:
            return None
        return next(
            (r for r in self._tool.window.roi_store.for_camera(camera) if r.roi_id == roi_id),
            None,
        )

    def _on_roi_selected(self, _row: int) -> None:
        camera, roi_id = self.current_camera(), self._selected_roi_id()
        roi = self._selected_roi_object()
        if roi is not None:
            self.label_edit.setText(roi.label)
            r_idx = self.role_combo.findData(roi.role)
            if r_idx >= 0:
                self.role_combo.setCurrentIndex(r_idx)
            shape_code = (
                "well_grid"
                if isinstance(roi, WellGridROI)
                else "polygon"
                if isinstance(roi, PolygonROI)
                else "circle"
                if isinstance(roi, CircleROI)
                else "rect"
            )
            s_idx = self.shape_combo.findData(shape_code)
            if s_idx >= 0:
                self.shape_combo.setCurrentIndex(s_idx)
            self.grid_widget.setVisible(shape_code == "well_grid")
            if isinstance(roi, WellGridROI):
                self.rows_spin.setValue(int(roi.rows))
                self.cols_spin.setValue(int(roi.cols))
                self.radius_frac_spin.setValue(float(roi.well_radius_fraction))
        if self.edit_handles_btn.isChecked():
            self._tool.set_handle_edit(camera, roi_id if roi is not None else "")
        self._sync_button_states()

    def _insert_polygon_vertex(self) -> None:
        camera, roi_id = self.current_camera(), self._selected_roi_id()
        if camera and roi_id:
            roi_handles.insert_polygon_vertex(self._tool, camera, roi_id)

    def _delete_polygon_vertex(self) -> None:
        camera, roi_id = self.current_camera(), self._selected_roi_id()
        if camera and roi_id:
            roi_handles.delete_polygon_vertex(self._tool, camera, roi_id)

    def _update_selected(self) -> None:
        camera, roi_id = self.current_camera(), self._selected_roi_id()
        if camera and roi_id:
            self._tool.update_roi(
                camera,
                roi_id,
                label=self.label_edit.text(),
                role=str(self.role_combo.currentData() or "arena"),
                rows=int(self.rows_spin.value()),
                cols=int(self.cols_spin.value()),
                well_radius_fraction=float(self.radius_frac_spin.value()),
            )

    def _toggle_handle_edit(self, enabled: bool) -> None:
        roi_handles.ensure_handle_drag_filters(self._tool)
        camera, roi_id = self.current_camera(), self._selected_roi_id()
        self._tool.set_handle_edit(camera, roi_id if enabled else "")
        self._sync_button_states()

    def _delete_selected(self) -> None:
        camera, roi_id = self.current_camera(), self._selected_roi_id()
        if camera and roi_id:
            self._tool.delete_roi(camera, roi_id)

    def _clear_camera(self) -> None:
        camera = self.current_camera()
        if camera:
            self._tool.clear_camera(camera)

    def set_status(self, text: str) -> None:
        self.status_label.setText(text)

    def refresh(self) -> None:
        """Synchronize the camera dropdown, ROI list, and action enablement."""
        selected = self.current_camera()
        videos = self._tool.window.video_grid.pane_paths()
        self.camera_combo.blockSignals(True)
        self.camera_combo.clear()
        for path in videos:
            self.camera_combo.addItem(Path(path).name, path)
        idx = self.camera_combo.findData(selected)
        if idx >= 0:
            self.camera_combo.setCurrentIndex(idx)
        elif videos:
            focused = self._tool.window._focused_video_path() or videos[0]
            f_idx = self.camera_combo.findData(focused)
            self.camera_combo.setCurrentIndex(max(0, f_idx))
        self.camera_combo.blockSignals(False)
        roi_handles.ensure_handle_drag_filters(self._tool)
        self._refresh_list()
        self._sync_button_states()

    def _refresh_list(self) -> None:
        prev_id = self._selected_roi_id()
        self.roi_list.blockSignals(True)
        self.roi_list.clear()
        camera = self.current_camera()
        if camera:
            for roi in self._tool.window.roi_store.for_camera(camera):
                item = QListWidgetItem(_describe_roi(roi))
                item.setData(Qt.ItemDataRole.UserRole, roi.roi_id)
                self.roi_list.addItem(item)
                if roi.roi_id == prev_id:
                    self.roi_list.setCurrentItem(item)
        self.roi_list.blockSignals(False)

    def _sync_button_states(self) -> None:
        camera = self.current_camera()
        draft = self._tool.draft
        has_cam = bool(camera)
        has_sel = self.roi_list.currentItem() is not None
        rois = self._tool.window.roi_store.for_camera(camera) if has_cam else ()
        self.start_btn.setEnabled(has_cam)
        self.undo_click_btn.setEnabled(draft is not None and bool(draft.clicks))
        self.finish_poly_btn.setEnabled(
            draft is not None and draft.shape == "polygon" and len(draft.clicks) >= 3
        )
        self.cancel_clicks_btn.setEnabled(draft is not None)
        self.update_btn.setEnabled(has_sel)
        self.edit_handles_btn.setEnabled(has_sel)
        sel_roi = self._selected_roi_object()
        if isinstance(sel_roi, PolygonROI):
            self.insert_vertex_btn.setVisible(True)
            self.delete_vertex_btn.setVisible(True)
            self.insert_vertex_btn.setEnabled(True)
            self.delete_vertex_btn.setEnabled(len(sel_roi.vertices) > 3)
        else:
            self.insert_vertex_btn.setVisible(False)
            self.delete_vertex_btn.setVisible(False)
            self.insert_vertex_btn.setEnabled(False)
            self.delete_vertex_btn.setEnabled(False)
        if not has_sel and self.edit_handles_btn.isChecked():
            self.edit_handles_btn.blockSignals(True)
            self.edit_handles_btn.setChecked(False)
            self.edit_handles_btn.blockSignals(False)
        self.delete_btn.setEnabled(has_sel)
        self.clear_btn.setEnabled(bool(rois))


def _describe_roi(roi: Any) -> str:
    kind = type(roi).__name__.removesuffix("ROI")
    if hasattr(roi, "rows") and hasattr(roi, "cols"):
        detail = f"{roi.rows}×{roi.cols}"
    elif hasattr(roi, "width") and hasattr(roi, "height"):
        detail = f"{roi.width:.0f}×{roi.height:.0f} px"
    elif hasattr(roi, "radius"):
        detail = f"r={roi.radius:.0f} px"
    elif hasattr(roi, "vertices"):
        detail = f"{len(roi.vertices)} pts"
    else:
        detail = ""
    suffix = f" ({detail})" if detail else ""
    return f"{roi.label} · {kind}{suffix} [{roi.role}]"
