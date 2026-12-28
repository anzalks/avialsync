"""Dialog for mapping 2D/3D tracking to physical arena space & animal body form (D-266)."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

from PySide6.QtCore import Qt
from PySide6.QtGui import QShowEvent
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from avialsync.core.commands import SetPhysicalPoseMappingCommand
from avialsync.ui.accessibility import apply_accessibility
from avialsync.ui.i18n import tr
from avialsync.ui.physical_pose_export_ui import (
    PHYSICAL_POSE_DERIVED_PREFIX,
    PhysicalPoseSelection,
    available_calibration_choices,
    available_pose_sources,
    cleanup_physical_pose_channels,
    physical_pose_state,
    plot_physical_pose_channels,
    show_physical_form_live,
)

if TYPE_CHECKING:
    from avialsync.ui.main_window import MainWindow

__all__ = ["PhysicalPoseDialog"]


def _parse_pair(text: str) -> tuple[str, str] | None:
    parts = [tok.strip() for tok in text.replace("->", ",").split(",") if tok.strip()]
    return (parts[0], parts[1]) if len(parts) >= 2 else None


def _parse_limb_pairs(text: str) -> tuple[tuple[str, str], ...]:
    return tuple(p for group in text.split(";") if (p := _parse_pair(group)) is not None)


def _format_pair(pair: tuple[str, str] | None) -> str:
    return f"{pair[0]}, {pair[1]}" if pair is not None else ""


def _format_limb_pairs(pairs: tuple[tuple[str, str], ...]) -> str:
    return "; ".join(f"{a}, {b}" for a, b in pairs)


class PhysicalPoseDialog(QDialog):
    """Configure physical coordinate mapping, body-form morphometry, plots, and 3D/2D views."""

    def __init__(
        self, window: MainWindow, parent: QWidget | None = None, *, modal: bool = False
    ) -> None:
        super().__init__(parent)
        self._window = window
        self._modal_mode = modal
        self.setModal(modal)
        self.setWindowTitle(tr("Map Tracking to Physical Space"))
        self.setAccessibleName(tr("Map Tracking to Physical Space dialog"))
        self.setMinimumWidth(520)

        root = QVBoxLayout(self)
        self._build_source_and_authority_form(root)
        self._build_bodyparts_list(root)
        self._build_form_spec_form(root)
        self._build_output_toggles(root)
        self._build_action_buttons(root)
        self.refresh()

    def _build_source_and_authority_form(self, root: QVBoxLayout) -> None:
        intro = QLabel(
            tr(
                "Maps 2D pixel or 3D pose tracking into metric arena coordinates, "
                "honoring all Fix Tracker and Fix Identities repairs."
            ),
            self,
        )
        intro.setWordWrap(True)
        root.addWidget(intro)

        form = QFormLayout()
        self.source_combo = QComboBox(self)
        self.source_combo.setAccessibleName(tr("Tracking pose source"))
        self.source_combo.setAccessibleDescription(
            tr("Choose the 2D camera overlay or 3D pose recording to map into physical space.")
        )
        self.source_combo.currentIndexChanged.connect(self._on_source_changed)
        form.addRow(tr("Pose source"), self.source_combo)

        self.calib_combo = QComboBox(self)
        self.calib_combo.setAccessibleName(tr("Physical calibration authority"))
        self.calib_combo.setAccessibleDescription(
            tr("Choose the ROI Physical Calibration or Arena prop defining physical axes.")
        )
        form.addRow(tr("Physical space"), self.calib_combo)
        root.addLayout(form)

    def _build_bodyparts_list(self, root: QVBoxLayout) -> None:
        hdr = QHBoxLayout()
        hdr.addWidget(QLabel(tr("Bodyparts to map & export:"), self))
        self.all_parts_btn = QPushButton(tr("All"), self)
        self.none_parts_btn = QPushButton(tr("None"), self)
        for btn, desc in (
            (self.all_parts_btn, tr("Tick every bodypart in the selected pose source.")),
            (self.none_parts_btn, tr("Untick all bodyparts.")),
        ):
            btn.setAccessibleName(btn.text())
            btn.setAccessibleDescription(desc)
            hdr.addWidget(btn)
        root.addLayout(hdr)

        self.parts_list = QListWidget(self)
        self.parts_list.setMaximumHeight(115)
        self.parts_list.setAccessibleName(tr("Bodyparts to map to physical space"))
        self.parts_list.setAccessibleDescription(
            tr("Tick bodyparts included in the mapped physical XYZ and speed CSV columns.")
        )
        root.addWidget(self.parts_list)
        self.all_parts_btn.clicked.connect(lambda: self._set_all_parts(True))
        self.none_parts_btn.clicked.connect(lambda: self._set_all_parts(False))

    def _build_form_spec_form(self, root: QVBoxLayout) -> None:
        spec_form = QFormLayout()
        self.spine_edit = QLineEdit(self)
        self.spine_edit.setPlaceholderText(tr("Auto-inferred, e.g. snout, neck, back, tail_base"))
        self.spine_edit.setAccessibleName(tr("Articulated spine chain"))
        self.spine_edit.setAccessibleDescription(
            tr("Ordered anterior-to-posterior bodyparts forming the animal midline.")
        )
        spec_form.addRow(tr("Spine chain"), self.spine_edit)

        self.head_pair_edit = QLineEdit(self)
        self.head_pair_edit.setPlaceholderText(tr("Optional: left_ear, right_ear"))
        self.head_pair_edit.setAccessibleName(tr("Head lateral pair"))
        self.head_pair_edit.setAccessibleDescription(tr("Left and right head landmarks."))
        spec_form.addRow(tr("Head pair"), self.head_pair_edit)

        self.width_pair_edit = QLineEdit(self)
        self.width_pair_edit.setPlaceholderText(tr("Optional: left_flank, right_flank"))
        self.width_pair_edit.setAccessibleName(tr("Body width pair"))
        self.width_pair_edit.setAccessibleDescription(tr("Left and right torso or wing landmarks."))
        spec_form.addRow(tr("Width pair"), self.width_pair_edit)

        self.limbs_edit = QLineEdit(self)
        self.limbs_edit.setPlaceholderText(tr("Optional: fl_paw, fr_paw; hl_paw, hr_paw"))
        self.limbs_edit.setAccessibleName(tr("Limb stance pairs"))
        self.limbs_edit.setAccessibleDescription(tr("Semicolon-separated bilateral limb pairs."))
        spec_form.addRow(tr("Limb pairs"), self.limbs_edit)

        self.infer_btn = QPushButton(tr("Auto-Infer Body Form from Landmarks"), self)
        self.infer_btn.setAccessibleName(self.infer_btn.text())
        self.infer_btn.setAccessibleDescription(
            tr("Detect rodent, zebrafish, fly, or centroid body-form topology from landmark names.")
        )
        self.infer_btn.clicked.connect(self._auto_infer_spec)
        spec_form.addRow(self.infer_btn)
        root.addLayout(spec_form)

    def _build_output_toggles(self, root: QVBoxLayout) -> None:
        self.speeds_check = QCheckBox(
            tr("Include perspective-corrected speeds && acceleration"), self
        )
        self.form_check = QCheckBox(
            tr(
                "Include Physical Body Form morphometry "
                "(body_length, elongation_ratio, spine_bend_deg, body_width, body_form_area)"
            ),
            self,
        )
        self.zones_check = QCheckBox(
            tr("Include arena zone occupancy, wall distance && prop distances"), self
        )
        for chk, desc in (
            (
                self.speeds_check,
                tr("Compute per-part and center-of-mass speed in physical units/s."),
            ),
            (self.form_check, tr("Compute metric body length, elongation, bend, width, and area.")),
            (self.zones_check, tr("Compute active_zone_id, in_zone_*, wall, and prop distances.")),
        ):
            chk.setChecked(True)
            chk.setAccessibleName(chk.text().replace("&&", "&"))
            chk.setAccessibleDescription(desc)
            root.addWidget(chk)

        self.status_label = QLabel("", self)
        self.status_label.setWordWrap(True)
        root.addWidget(self.status_label)

    def _build_action_buttons(self, root: QVBoxLayout) -> None:
        live_row = QHBoxLayout()
        self.plot_btn = QPushButton(tr("Plot Physical Form && Kinematics"), self)
        self.remove_plots_btn = QPushButton(tr("Remove Plotted Traces"), self)
        self.show_3d_btn = QPushButton(tr("Show Physical Animal Form in 3D && Video"), self)
        for btn, desc in (
            (self.plot_btn, tr("Build decimation-pyramid traces and load rows in PlotPane.")),
            (self.remove_plots_btn, tr("Remove plotted physical form and kinematic traces.")),
            (self.show_3d_btn, tr("Render physical animal skeleton, body ellipse, and heading.")),
        ):
            btn.setAccessibleName(btn.text().replace("&&", "&"))
            btn.setAccessibleDescription(desc)
            live_row.addWidget(btn)
        root.addLayout(live_row)

        footer = QHBoxLayout()
        self.save_cfg_btn = QPushButton(
            tr("Apply") if self._modal_mode else tr("Save Mapping Settings"), self
        )
        self.save_cfg_btn.setAccessibleName(self.save_cfg_btn.text())
        self.save_cfg_btn.setAccessibleDescription(tr("Save physical pose mapping choices."))
        self.close_btn = QPushButton(tr("Cancel") if self._modal_mode else tr("Close"), self)
        self.close_btn.setAccessibleName(self.close_btn.text())
        self.close_btn.setAccessibleDescription(tr("Close the physical pose mapping dialog."))
        footer.addStretch(1)
        footer.addWidget(self.save_cfg_btn)
        footer.addWidget(self.close_btn)
        root.addLayout(footer)

        self.plot_btn.clicked.connect(self.trigger_plot)
        self.remove_plots_btn.clicked.connect(self.remove_plotted_traces)
        self.show_3d_btn.clicked.connect(self.trigger_show_3d)
        self.save_cfg_btn.clicked.connect(self._on_apply_clicked)
        self.close_btn.clicked.connect(self.reject if self._modal_mode else self.close)

    def showEvent(self, event: QShowEvent) -> None:  # noqa: N802
        super().showEvent(event)
        apply_accessibility(self)

    def current_source_meta(self) -> tuple[str, str, str, tuple[str, ...]] | None:
        data = self.source_combo.currentData()
        return data if isinstance(data, tuple) and len(data) == 4 else None

    def refresh(self) -> None:
        prev = self.current_source_meta()
        prev_sid = prev[0] if prev is not None else ""
        self.source_combo.blockSignals(True)
        self.source_combo.clear()
        for sid, kind, cam, parts in available_pose_sources(self._window):
            self.source_combo.addItem(f"{Path(sid).name} ({kind.upper()})", (sid, kind, cam, parts))
        for i in range(self.source_combo.count()):
            meta = self.source_combo.itemData(i)
            if prev_sid and isinstance(meta, tuple) and meta[0] == prev_sid:
                self.source_combo.setCurrentIndex(i)
                break
        self.source_combo.blockSignals(False)
        self._on_source_changed(0)

    def _on_source_changed(self, _index: int) -> None:
        meta = self.current_source_meta()
        self.calib_combo.clear()
        self.parts_list.clear()
        if meta is None:
            self._sync_buttons(ready=False)
            return
        sid, kind, cam, parts = meta
        choices = available_calibration_choices(self._window, kind, cam)
        for key, lbl in choices:
            self.calib_combo.addItem(lbl, key)
        saved = physical_pose_state(self._window).selections.get(sid)
        if saved is not None and saved.calib_key is not None:
            for idx in range(self.calib_combo.count()):
                if self.calib_combo.itemData(idx) == saved.calib_key:
                    self.calib_combo.setCurrentIndex(idx)
                    break
        chosen = (
            set(saved.selected_parts) if saved and saved.selected_parts is not None else set(parts)
        )
        for part in parts:
            it = QListWidgetItem(part)
            it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            it.setCheckState(Qt.CheckState.Checked if part in chosen else Qt.CheckState.Unchecked)
            self.parts_list.addItem(it)
        if saved is not None and saved.form_spec is not None:
            self._populate_spec_fields(saved.form_spec)
        else:
            self._auto_infer_spec()
        if saved is not None:
            self.speeds_check.setChecked(saved.include_speeds)
            self.form_check.setChecked(saved.include_form)
            self.zones_check.setChecked(saved.include_zones)
        self._sync_buttons(ready=bool(choices))

    def _auto_infer_spec(self) -> None:
        from avialsync.core.physical_animal_form import infer_body_form_spec

        if (meta := self.current_source_meta()) is not None:
            self._populate_spec_fields(infer_body_form_spec(meta[3]))

    def _populate_spec_fields(self, spec: Any) -> None:
        self.spine_edit.setText(", ".join(spec.spine_chain))
        self.head_pair_edit.setText(_format_pair(spec.head_pair))
        self.width_pair_edit.setText(_format_pair(spec.width_pair))
        self.limbs_edit.setText(_format_limb_pairs(spec.limb_pairs))

    def current_form_spec(self) -> Any:
        from avialsync.core.physical_animal_form import PhysicalBodyFormSpec

        spine = tuple(tok.strip() for tok in self.spine_edit.text().split(",") if tok.strip())
        return PhysicalBodyFormSpec(
            spine_chain=spine,
            head_pair=_parse_pair(self.head_pair_edit.text()),
            width_pair=_parse_pair(self.width_pair_edit.text()),
            limb_pairs=_parse_limb_pairs(self.limbs_edit.text()),
        )

    def _set_all_parts(self, checked: bool) -> None:
        st = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
        for i in range(self.parts_list.count()):
            self.parts_list.item(i).setCheckState(st)

    def commit_selection(self) -> str | None:
        meta = self.current_source_meta()
        if meta is None or self.calib_combo.count() == 0:
            return None
        sid = meta[0]
        parts = tuple(
            self.parts_list.item(i).text()
            for i in range(self.parts_list.count())
            if self.parts_list.item(i).checkState() == Qt.CheckState.Checked
        )
        ck = self.calib_combo.currentData()
        new_sel = PhysicalPoseSelection(
            calib_key=ck if isinstance(ck, tuple) else None,
            selected_parts=parts,
            form_spec=self.current_form_spec(),
            include_speeds=self.speeds_check.isChecked(),
            include_form=self.form_check.isChecked(),
            include_zones=self.zones_check.isChecked(),
            explicitly_configured=True,
        )
        st = physical_pose_state(self._window)
        prev = st.selections.get(sid)
        before_dict = prev.to_dict() if prev is not None else None
        after_dict = new_sel.to_dict()
        if after_dict != before_dict and not self._window._recording_suspended:
            self._window.document.execute(
                SetPhysicalPoseMappingCommand(source_id=sid, before=before_dict, after=after_dict),
                self._window._mutations,
            )
        else:
            st.selections[sid] = new_sel
            self._window._refresh_action_availability()
        return sid

    def remove_plotted_traces(self) -> None:
        meta = self.current_source_meta()
        sid = meta[0] if meta is not None else None
        cleanup_physical_pose_channels(self._window, sid)
        self.status_label.setText(tr("Removed plotted physical form & kinematic traces."))
        self._sync_buttons(ready=bool(self.calib_combo.count()))

    def trigger_plot(self) -> bool:
        if not (sid := self.commit_selection()):
            return False
        if plot_physical_pose_channels(self._window, sid):
            self.status_label.setText(tr("Computing physical form & kinematic plot traces…"))
            return True
        return False

    def trigger_show_3d(self) -> bool:
        if not (sid := self.commit_selection()):
            return False
        if show_physical_form_live(self._window, sid):
            self.status_label.setText(
                tr("Showing physical animal body form in 3D view and video overlays.")
            )
            return True
        return False

    def _on_apply_clicked(self) -> None:
        self.commit_selection()
        if self._modal_mode:
            self.accept()
        else:
            self.status_label.setText(tr("Saved mapping settings for File → Export Changes…"))

    def _sync_buttons(self, *, ready: bool) -> None:
        for btn in (self.plot_btn, self.show_3d_btn, self.save_cfg_btn):
            btn.setEnabled(ready)
        meta = self.current_source_meta()
        sid = meta[0] if meta is not None else ""
        pref = f"{PHYSICAL_POSE_DERIVED_PREFIX}{sid}" if sid else PHYSICAL_POSE_DERIVED_PREFIX
        has_plotted = any(
            row.reader.source_id == pref or (not sid and row.reader.source_id.startswith(pref))
            for row in self._window.plot_pane.channels
        )
        self.remove_plots_btn.setEnabled(has_plotted)
        if not ready:
            self.status_label.setText(
                tr("Apply an ROI Physical Calibration or save an Arena prop first.")
            )
