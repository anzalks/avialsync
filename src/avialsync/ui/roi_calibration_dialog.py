"""Non-modal click-based ROI physical calibration dialog (D-266)."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

from PySide6.QtGui import QShowEvent
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from avialsync.ui import roi_calibration_helpers as helpers
from avialsync.ui.accessibility import apply_accessibility
from avialsync.ui.action_button import ActionButton
from avialsync.ui.i18n import tr
from avialsync.ui.roi_calibration_widgets import (
    CALIB_TABLE_COLS,
    DEFAULT_WORLD_ANCHORS,
    insert_anchor_row,
    make_calib_button,
    populate_anchor_residuals,
    read_table_anchors,
)
from avialsync.ui.tables import ThemedTable

if TYPE_CHECKING:
    from avialsync.ui.roi_tool import ROITool

__all__ = ["ROICalibrationDialog", "parse_part_heights"]

parse_part_heights = helpers.parse_part_heights
_TABLE_COLS = CALIB_TABLE_COLS
_btn = make_calib_button


class ROICalibrationDialog(QDialog):
    """Interactive click-based physical space calibration without a checkerboard."""

    def __init__(self, tool: ROITool, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._tool = tool
        self._proposal: Any = None
        self._updating_table = False
        self.setModal(False)
        self.setWindowTitle(tr("Calibrate Physical Space from ROI"))
        self.setAccessibleName(tr("Calibrate Physical Space from ROI dialog"))
        self.setMinimumWidth(560)

        root = QVBoxLayout(self)
        self._build_top_form(root)
        self._build_mode_rows(root)
        self._build_anchor_table(root)
        self._build_click_and_fit_rows(root)
        self._build_footer_row(root)
        self.refresh()

    @property
    def proposal(self) -> Any:
        return self._proposal

    def _build_top_form(self, root: QVBoxLayout) -> None:
        form = QFormLayout()
        self.camera_combo = QComboBox(self)
        self.camera_combo.setAccessibleName(tr("Calibration target camera"))
        self.camera_combo.setAccessibleDescription(tr("Choose the camera view to calibrate."))
        self.camera_combo.currentIndexChanged.connect(self._on_camera_changed)
        form.addRow(tr("Camera"), self.camera_combo)

        self.mode_combo = QComboBox(self)
        for lbl, key in (
            (tr("2-Point Scale / Ruler"), "scale_2pt"),
            (tr("4+ Point Planar Floor / ROI Homography"), "homography_planar"),
            (tr("6+ Point 3D Box / Arena Camera Fit (No Checkerboard)"), "box_3d_pnp"),
            (tr("Align Existing 3D Pose to Arena"), "arena_frame_3d"),
        ):
            self.mode_combo.addItem(lbl, key)
        self.mode_combo.setAccessibleName(tr("Physical calibration mode"))
        self.mode_combo.setAccessibleDescription(tr("Choose click calibration or 3D alignment."))
        self.mode_combo.currentIndexChanged.connect(self._on_mode_changed)
        form.addRow(tr("Mode"), self.mode_combo)

        self.units_combo = QComboBox(self)
        for unit in ("mm", "cm", "m"):
            self.units_combo.addItem(unit, unit)
        self.units_combo.setAccessibleName(tr("Physical distance units"))
        self.units_combo.setAccessibleDescription(tr("Linear unit for world X, Y, Z coordinates."))
        self.units_combo.currentIndexChanged.connect(lambda _i: self._invalidate_proposal())
        form.addRow(tr("Units"), self.units_combo)
        root.addLayout(form)

    def _build_mode_rows(self, root: QVBoxLayout) -> None:
        self.ruler_row = QWidget(self)
        r_lay = QHBoxLayout(self.ruler_row)
        r_lay.setContentsMargins(0, 0, 0, 0)
        r_lay.addWidget(QLabel(tr("Known distance:"), self.ruler_row))
        self.ruler_length_spin = QDoubleSpinBox(self.ruler_row)
        self.ruler_length_spin.setRange(0.001, 1_000_000.0)
        self.ruler_length_spin.setDecimals(3)
        self.ruler_length_spin.setValue(100.0)
        self.ruler_length_spin.setAccessibleName(tr("Known ruler distance"))
        self.ruler_length_spin.setAccessibleDescription(tr("Distance between the two points."))
        self.ruler_length_spin.valueChanged.connect(self._on_ruler_length_changed)
        r_lay.addWidget(self.ruler_length_spin, 1)
        root.addWidget(self.ruler_row)

        self.seed_row = QWidget(self)
        s_lay = QHBoxLayout(self.seed_row)
        s_lay.setContentsMargins(0, 0, 0, 0)
        self.seed_combo = QComboBox(self.seed_row)
        self.seed_combo.setAccessibleName(tr("Existing ROI or Arena to seed from"))
        self.seed_combo.setAccessibleDescription(tr("Choose a saved ROI or Arena prop."))
        self.seed_btn = _btn(
            self.seed_row, tr("Seed from Selected ROI / Arena"), tr("Pre-fill anchor corners.")
        )
        self.seed_btn.clicked.connect(self.seed_from_selected)
        s_lay.addWidget(self.seed_combo, 1)
        s_lay.addWidget(self.seed_btn)
        root.addWidget(self.seed_row)

        self.pose3d_row = QWidget(self)
        p_lay = QHBoxLayout(self.pose3d_row)
        p_lay.setContentsMargins(0, 0, 0, 0)
        self.fit_scale_check = QCheckBox(tr("Fit uniform scale (Sim(3))"), self.pose3d_row)
        self.fit_scale_check.setAccessibleName(self.fit_scale_check.text())
        self.fit_scale_check.setAccessibleDescription(tr("Fit uniform scale alongside rotation."))
        self.seed_3d_btn = _btn(
            self.pose3d_row, tr("Seed from Current 3D Pose / Markers"), tr("Load 3D landmarks.")
        )
        self.seed_3d_btn.clicked.connect(self._seed_from_3d_pose)
        p_lay.addWidget(self.fit_scale_check)
        p_lay.addWidget(self.seed_3d_btn)
        root.addWidget(self.pose3d_row)

        h_form = QFormLayout()
        self.part_heights_edit = QLineEdit(self)
        self.part_heights_edit.setPlaceholderText(tr("Optional: back=25, snout=10"))
        self.part_heights_edit.setAccessibleName(tr("Per-bodypart elevation above floor"))
        self.part_heights_edit.setAccessibleDescription(tr("Comma-separated part=height offsets."))
        self.part_heights_edit.textChanged.connect(lambda _t: self._invalidate_proposal())
        h_form.addRow(tr("Bodypart heights (z)"), self.part_heights_edit)
        root.addLayout(h_form)

    def _build_anchor_table(self, root: QVBoxLayout) -> None:
        self.applied_label = QLabel(tr("Applied calibration: none"), self)
        self.applied_label.setWordWrap(True)
        root.addWidget(self.applied_label)
        self.anchor_table = ThemedTable(0, len(_TABLE_COLS), self)
        self.anchor_table.setHorizontalHeaderLabels([tr(c) for c in _TABLE_COLS])
        self.anchor_table.verticalHeader().hide()
        self.anchor_table.setMaximumHeight(175)
        self.anchor_table.setAccessibleName(tr("Calibration anchor coordinates"))
        self.anchor_table.setAccessibleDescription(tr("Edit pixel/source and physical X, Y, Z."))
        for col in range(len(_TABLE_COLS)):
            self.anchor_table.horizontalHeader().setSectionResizeMode(
                col, QHeaderView.ResizeMode.Stretch
            )
        self.anchor_table.itemChanged.connect(self._on_table_edited)
        root.addWidget(self.anchor_table)

    def _build_click_and_fit_rows(self, root: QVBoxLayout) -> None:
        click_row = QHBoxLayout()
        self.start_clicks_btn = _btn(self, tr("Start Clicking Landmarks"), tr("Click landmarks."))
        self.undo_click_btn = _btn(self, tr("Undo Last Click"), tr("Pop last clicked landmark."))
        self.cancel_clicks_btn = _btn(self, tr("Cancel Clicks"), tr("Exit landmark click mode."))
        self.add_row_btn = _btn(self, tr("Add Row"), tr("Append an editable anchor row."))
        self.delete_row_btn = _btn(self, tr("Delete Row"), tr("Delete selected anchor row."))
        self.clear_table_btn = _btn(self, tr("Clear Table"), tr("Remove all anchor rows."))
        for b in (
            self.start_clicks_btn, self.undo_click_btn, self.cancel_clicks_btn,
            self.add_row_btn, self.delete_row_btn, self.clear_table_btn,
        ):  # fmt: skip
            click_row.addWidget(b)
        root.addLayout(click_row)

        self.proposal_label = QLabel(
            tr("Click landmarks on video (or seed from an ROI), then fit a calibration proposal."),
            self,
        )
        self.proposal_label.setWordWrap(True)
        root.addWidget(self.proposal_label)

        fit_row = QHBoxLayout()
        self.fit_btn = _btn(self, tr("Fit Calibration Proposal"), tr("Compute proposal & RMS."))
        self.apply_btn = _btn(self, tr("Apply Physical Calibration"), tr("Accept calibration."))
        self.apply_multicam_btn = _btn(
            self, tr("Apply as Multi-Camera 3D Calibration"), tr("Combine >= 2 3D box fits.")
        )
        for b in (self.fit_btn, self.apply_btn, self.apply_multicam_btn):
            fit_row.addWidget(b)
        root.addLayout(fit_row)

    def _build_footer_row(self, root: QVBoxLayout) -> None:
        bottom = QHBoxLayout()
        self.clear_calib_btn = _btn(self, tr("Clear Camera Calibration"), tr("Clear calibration."))
        self.map_pose_btn = ActionButton(self)
        if hasattr(self._tool.window, "_act_map_physical_pose"):
            act = self._tool.window._act_map_physical_pose
            self.map_pose_btn.set_action(act)
            self.map_pose_btn.setAccessibleName(act.text().replace("&", "").rstrip("…").strip())
            self.map_pose_btn.setAccessibleDescription(act.toolTip())
        self.close_btn = _btn(self, tr("Close"), tr("Close calibration dialog."))
        bottom.addWidget(self.clear_calib_btn)
        bottom.addWidget(self.map_pose_btn)
        bottom.addStretch(1)
        bottom.addWidget(self.close_btn)
        root.addLayout(bottom)

        self.start_clicks_btn.clicked.connect(self._start_clicking)
        self.undo_click_btn.clicked.connect(self._tool.undo_calibration_click)
        self.cancel_clicks_btn.clicked.connect(self._tool.cancel_calibration_draft)
        self.add_row_btn.clicked.connect(self._append_blank_row)
        self.delete_row_btn.clicked.connect(self.delete_selected_row)
        self.clear_table_btn.clicked.connect(self.clear_anchor_table)
        self.anchor_table.itemSelectionChanged.connect(self._sync_states)
        self.fit_btn.clicked.connect(self.fit_proposal)
        self.apply_btn.clicked.connect(self.apply_proposal)
        self.apply_multicam_btn.clicked.connect(self.apply_multi_camera_calibration)
        self.clear_calib_btn.clicked.connect(self._clear_calibration)
        self.close_btn.clicked.connect(self.close)

    def showEvent(self, event: QShowEvent) -> None:  # noqa: N802
        super().showEvent(event)
        apply_accessibility(self)

    def current_camera(self) -> str:
        return str(self.camera_combo.currentData() or "")

    def current_mode(self) -> str:
        return str(self.mode_combo.currentData() or "homography_planar")

    def current_units(self) -> str:
        return str(self.units_combo.currentData() or "mm")

    def _on_camera_changed(self, _index: int) -> None:
        self._proposal = None
        self._load_existing_into_form()
        self._refresh_seed_choices()
        self._sync_states()
        self._tool._repaint()

    def _on_mode_changed(self, _index: int) -> None:
        mode = self.current_mode()
        is_3d = mode == "arena_frame_3d"
        self.ruler_row.setVisible(mode == "scale_2pt")
        self.seed_row.setVisible(mode in ("homography_planar", "box_3d_pnp"))
        self.pose3d_row.setVisible(is_3d)
        self.anchor_table.setColumnHidden(6, not is_3d)
        hdr = self.anchor_table.horizontalHeader()
        vis_src_z = hdr.visualIndex(6)
        target_vis = 3 if is_3d else 6
        if vis_src_z >= 0 and vis_src_z != target_vis:
            hdr.moveSection(vis_src_z, target_vis)
        self._invalidate_proposal()

    def _on_ruler_length_changed(self, value: float) -> None:
        if self.current_mode() == "scale_2pt" and self.anchor_table.rowCount() >= 2:
            self._updating_table = True
            self.anchor_table.setItem(0, 3, QTableWidgetItem("0"))
            self.anchor_table.setItem(0, 4, QTableWidgetItem("0"))
            self.anchor_table.setItem(1, 3, QTableWidgetItem(f"{float(value):g}"))
            self.anchor_table.setItem(1, 4, QTableWidgetItem("0"))
            self._updating_table = False
        self._invalidate_proposal()

    def _on_table_edited(self, _item: QTableWidgetItem) -> None:
        if not self._updating_table:
            self._invalidate_proposal()

    def _invalidate_proposal(self) -> None:
        self._proposal = None
        self._sync_states()
        self._tool._repaint()

    def _start_clicking(self) -> None:
        if (cam := self.current_camera()) and self.current_mode() != "arena_frame_3d":
            self._tool.start_calibration_draft(cam, mode=self.current_mode())

    def append_clicked_pixel(self, x: float, y: float) -> None:
        row, mode = self.anchor_table.rowCount(), self.current_mode()
        defs = (
            [(0.0, 0.0, 0.0), (float(self.ruler_length_spin.value()), 0.0, 0.0)]
            if mode == "scale_2pt"
            else DEFAULT_WORLD_ANCHORS
        )
        wx, wy, wz = defs[row] if row < len(defs) else (0.0, 0.0, 0.0)
        self._insert_row(f"A{row + 1}", x, y, wx, wy, wz)
        min_pts = {"scale_2pt": 2, "homography_planar": 4, "box_3d_pnp": 6}.get(mode, 4)
        if self.anchor_table.rowCount() >= min_pts:
            self.fit_proposal(quiet=True)
        self._sync_states()

    def pop_last_anchor_row(self) -> None:
        if self.anchor_table.rowCount() > 0:
            self.anchor_table.removeRow(self.anchor_table.rowCount() - 1)
            self._invalidate_proposal()

    def _append_blank_row(self) -> None:
        self._insert_row(f"A{self.anchor_table.rowCount() + 1}", 0.0, 0.0, 0.0, 0.0, 0.0)
        self._invalidate_proposal()

    def _insert_row(
        self, label: str, px: float, py: float, wx: float, wy: float, wz: float
    ) -> None:
        self._updating_table = True
        insert_anchor_row(self.anchor_table, label, px, py, wx, wy, wz)
        self._updating_table = False

    def delete_selected_row(self) -> None:
        sel = sorted({idx.row() for idx in self.anchor_table.selectedIndexes()}, reverse=True)
        cur = self.anchor_table.currentRow()
        for r in sel or ([cur] if cur >= 0 else []):
            if 0 <= r < self.anchor_table.rowCount():
                self.anchor_table.removeRow(r)
                self._invalidate_proposal()

    def clear_anchor_table(self) -> None:
        self._tool.cancel_calibration_draft()
        self.set_anchors(())

    def set_anchors(self, anchors: Sequence[Any]) -> None:
        self._updating_table = True
        self.anchor_table.setRowCount(0)
        for anchor in anchors:
            insert_anchor_row(self.anchor_table, anchor.label, *anchor.pixel_xy, *anchor.world_xyz)
        self._updating_table = False
        self._invalidate_proposal()

    def current_anchors(self) -> list[Any]:
        return read_table_anchors(self.anchor_table)

    def seed_from_selected(self) -> int:
        data = self.seed_combo.currentData()
        if not isinstance(data, tuple) or len(data) != 2:
            return 0
        if anchors := helpers.seed_anchors_for(
            self._tool.window, self.current_camera(), data[0], data[1]
        ):
            self.set_anchors(anchors)
            self.fit_proposal(quiet=True)
        return len(anchors)

    def _seed_from_3d_pose(self) -> None:
        self._updating_table = True
        helpers.fill_3d_seed_table(self._tool.window, self.anchor_table)
        self._updating_table = False
        self._invalidate_proposal()

    def fit_proposal(self, *, quiet: bool = False) -> Any:
        try:
            mode = self.current_mode()
            src3, dst3, lbl3 = (
                helpers.read_3d_table_arrays(self.anchor_table)
                if mode == "arena_frame_3d"
                else (None, None, [])
            )
            proposal = helpers.compute_calibration_proposal(
                self._tool.window,
                camera_id=self.current_camera(),
                mode=mode,
                units=self.current_units(),
                anchors=[] if mode == "arena_frame_3d" else self.current_anchors(),
                src_3d=src3,
                dst_3d=dst3,
                labels_3d=lbl3,
                fit_scale=self.fit_scale_check.isChecked(),
                part_heights_text=self.part_heights_edit.text(),
            )
        except Exception as exc:  # noqa: BLE001
            self._proposal = None
            self._updating_table = True
            populate_anchor_residuals(self.anchor_table, None)
            self._updating_table = False
            if not quiet:
                self.proposal_label.setText(
                    tr("Could not fit calibration: {reason}").format(reason=str(exc))
                )
            self._sync_states()
            return None
        self._proposal = proposal
        self._updating_table = True
        populate_anchor_residuals(
            self.anchor_table,
            proposal,
            helpers.camera_model_for(self._tool.window, self.current_camera()),
        )
        self._updating_table = False
        self.proposal_label.setText(
            tr(
                "Proposal ({mode}): RMS {px:.2f} px · {u:.3f} {units} "
                "— review preview on video, then click Apply Physical Calibration."
            ).format(
                mode=proposal.mode, px=proposal.rms_px, u=proposal.rms_units, units=proposal.units
            )
        )
        self._sync_states()
        self._tool._repaint()
        return proposal

    def apply_proposal(self) -> bool:
        if self._proposal is None:
            return False
        cam = self._proposal.camera_id
        self._tool.cancel_calibration_draft()
        self._tool.execute_set_calibration(cam, self._proposal)
        self._proposal = None
        self._load_existing_into_form()
        self.proposal_label.setText(
            tr("Applied physical calibration on {camera}.").format(camera=Path(cam).name or cam)
        )
        self._sync_states()
        return True

    def apply_multi_camera_calibration(self) -> bool:
        return helpers.apply_multi_camera_box_calibration(self._tool.window, self._proposal)

    def _clear_calibration(self) -> None:
        if cam := self.current_camera():
            self._proposal = None
            self._tool.execute_set_calibration(cam, None)
            self.refresh()

    def refresh(self) -> None:
        selected, videos = self.current_camera(), self._tool.window.video_grid.pane_paths()
        self.camera_combo.blockSignals(True)
        self.camera_combo.clear()
        for path in videos:
            self.camera_combo.addItem(Path(path).name, path)
        if not videos and self._tool.window._pose_3d_sources:
            self.camera_combo.addItem(tr("3D Pose Frame"), "3d")
        if (idx := self.camera_combo.findData(selected)) >= 0:
            self.camera_combo.setCurrentIndex(idx)
        elif videos:
            focused = self._tool.window._focused_video_path() or videos[0]
            self.camera_combo.setCurrentIndex(max(0, self.camera_combo.findData(focused)))
        self.camera_combo.blockSignals(False)
        self._on_mode_changed(0)
        self._load_existing_into_form()
        self._refresh_seed_choices()
        self._sync_states()

    def _load_existing_into_form(self) -> None:
        cam = self.current_camera()
        calib = self._tool.window.roi_store.calibration_for(cam) if cam else None
        if calib is None:
            self.applied_label.setText(tr("Applied calibration on this camera: none"))
            return
        msg = tr("Applied: {m} ({u}) · RMS {px:.2f} px / {eu:.3f} {u}").format(
            m=calib.mode, u=calib.units, px=calib.rms_px, eu=calib.rms_units
        )
        self.applied_label.setText(msg)
        if (u_idx := self.units_combo.findData(calib.units)) >= 0:
            self.units_combo.blockSignals(True)
            self.units_combo.setCurrentIndex(u_idx)
            self.units_combo.blockSignals(False)
        self.part_heights_edit.blockSignals(True)
        self.part_heights_edit.setText(helpers.format_part_heights(calib.part_heights))
        self.part_heights_edit.blockSignals(False)
        if self.anchor_table.rowCount() == 0 and calib.anchors:
            self.set_anchors(calib.anchors)

    def _refresh_seed_choices(self) -> None:
        self.seed_combo.clear()
        for kind, ident, label in helpers.available_seed_sources(
            self._tool.window, self.current_camera()
        ):
            self.seed_combo.addItem(label, (kind, ident))
        self.seed_btn.setEnabled(self.seed_combo.count() > 0)

    def _sync_states(self) -> None:
        cam, mode, draft = self.current_camera(), self.current_mode(), self._tool.calib_draft
        done_scale = getattr(self._tool, "_completed_scale_draft", None)
        n_rows = self.anchor_table.rowCount()
        has_sel = bool(self.anchor_table.selectedIndexes()) or self.anchor_table.currentRow() >= 0
        self.start_clicks_btn.setEnabled(bool(cam) and mode != "arena_frame_3d")
        self.undo_click_btn.setEnabled(
            bool(draft and draft.clicks) or bool(done_scale and done_scale.clicks)
        )
        self.cancel_clicks_btn.setEnabled(draft is not None)
        self.delete_row_btn.setEnabled(n_rows > 0 and has_sel)
        self.clear_table_btn.setEnabled(n_rows > 0)
        self.fit_btn.setEnabled(n_rows >= 2)
        self.apply_btn.setEnabled(self._proposal is not None)
        has_cal = bool(cam) and self._tool.window.roi_store.calibration_for(cam) is not None
        self.clear_calib_btn.setEnabled(has_cal)
        self.apply_multicam_btn.setEnabled(
            helpers.can_build_multi_camera_calibration(self._tool.window, self._proposal)
        )
