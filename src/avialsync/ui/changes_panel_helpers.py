"""Inline marker editing, 3D-marker rows, and batched deletion for ``ChangesPanel``."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from PySide6.QtWidgets import (
    QDoubleSpinBox,
    QFormLayout,
    QHBoxLayout,
    QLineEdit,
    QPushButton,
    QWidget,
)

from avialsync.core.commands import (
    BatchCommand,
    RemoveMarkerCommand,
    SetCustomMarkerCommand,
    SetIdentitySwapCommand,
    SetTrackedPointCommand,
)
from avialsync.ui.design_tokens import ControlRole, apply_role, spacing
from avialsync.ui.i18n import tr
from avialsync.ui.mutation_target import marker_record

if TYPE_CHECKING:
    from avialsync.ui.changes_panel import ChangeRow, ChangesPanel

__all__ = [
    "apply_marker_editor",
    "build_marker_editor",
    "custom_marker_rows",
    "delete_changes_batch",
    "sync_marker_editor",
]


def build_marker_editor(panel: ChangesPanel) -> QWidget:
    """Create the compact inline editor for annotation comments, times, and 3D marker names."""
    box = QWidget(panel)
    form = QFormLayout(box)
    form.setContentsMargins(0, 0, 0, 0)
    form.setSpacing(spacing("xs"))
    form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)

    panel.label_edit = QLineEdit(box)
    panel.label_edit.setPlaceholderText(tr("Label or marker name…"))
    panel.label_edit.setAccessibleName(tr("Selected edit label"))
    panel.label_edit.setAccessibleDescription(tr("Edit the selected flag, range, or 3D marker."))
    form.addRow(tr("Label"), panel.label_edit)

    panel.comment_edit = QLineEdit(box)
    panel.comment_edit.setPlaceholderText(tr("Optional reviewer comment…"))
    panel.comment_edit.setAccessibleName(tr("Selected marker comment"))
    panel.comment_edit.setAccessibleDescription(
        tr("Free-text comment saved in the session and exported in the annotation CSV.")
    )
    form.addRow(tr("Comment"), panel.comment_edit)

    span_host = QWidget(box)
    span_row = QHBoxLayout(span_host)
    span_row.setContentsMargins(0, 0, 0, 0)
    span_row.setSpacing(spacing("xs"))
    panel.t_start_spin = QDoubleSpinBox(span_host)
    panel.t_start_spin.setRange(-86_400.0, 864_000.0)
    panel.t_start_spin.setDecimals(3)
    panel.t_start_spin.setSingleStep(0.05)
    panel.t_start_spin.setSuffix(" s")
    panel.t_start_spin.setAccessibleName(tr("Marker start time"))
    panel.t_start_spin.setAccessibleDescription(tr("Start time in master seconds."))

    panel.t_end_spin = QDoubleSpinBox(span_host)
    panel.t_end_spin.setRange(-86_400.0, 864_000.0)
    panel.t_end_spin.setDecimals(3)
    panel.t_end_spin.setSingleStep(0.05)
    panel.t_end_spin.setSuffix(" s")
    panel.t_end_spin.setAccessibleName(tr("Range end time"))
    panel.t_end_spin.setAccessibleDescription(tr("End time in master seconds for range markers."))

    span_row.addWidget(panel.t_start_spin, 1)
    span_row.addWidget(panel.t_end_spin, 1)
    panel._span_host = span_host
    form.addRow(tr("Span"), span_host)

    panel.apply_marker_edit_btn = QPushButton(tr("Update Selected Edit"), box)
    apply_role(panel.apply_marker_edit_btn, ControlRole.SECONDARY)
    panel.apply_marker_edit_btn.setAccessibleName(panel.apply_marker_edit_btn.text())
    panel.apply_marker_edit_btn.setAccessibleDescription(
        tr("Apply edited label, comment, or start/end timestamps to the selected edit.")
    )
    panel.apply_marker_edit_btn.clicked.connect(lambda: apply_marker_editor(panel))
    form.addRow(panel.apply_marker_edit_btn)

    panel._editor_form = form
    box.setVisible(False)
    return box


def sync_marker_editor(panel: ChangesPanel, row: ChangeRow | None) -> None:
    """Show and populate the inline editor for a selected annotation or 3D marker."""
    box = panel._marker_editor
    if row is None or (row.marker_index is None and row.custom_marker is None):
        box.setVisible(False)
        return
    is_annot = row.marker_index is not None
    panel.label_edit.setText(row.label)
    panel._editor_form.setRowVisible(panel.comment_edit, is_annot)
    panel._editor_form.setRowVisible(panel._span_host, is_annot)
    if is_annot and row.marker_index is not None:
        markers = panel._annotations.markers
        if 0 <= row.marker_index < len(markers):
            marker = markers[row.marker_index]
            panel.comment_edit.setText(marker.comment)
            panel.t_start_spin.setValue(marker.t_start)
            has_end = marker.t_end is not None
            panel.t_end_spin.setVisible(has_end)
            panel.t_end_spin.setValue(marker.t_end if marker.t_end is not None else marker.t_start)
    box.setVisible(True)


def apply_marker_editor(panel: ChangesPanel) -> bool:
    """Commit inline edits to the selected annotation or custom 3D marker."""
    row = panel._selected_row()
    if row is None:
        return False
    new_label = panel.label_edit.text().strip()
    if row.marker_index is not None:
        idx = row.marker_index
        markers = panel._annotations.markers
        if not 0 <= idx < len(markers):
            return False
        marker = markers[idx]
        new_comment = panel.comment_edit.text().strip()
        t0 = float(panel.t_start_spin.value())
        t1 = float(panel.t_end_spin.value()) if marker.t_end is not None else None
        if new_label != marker.label:
            panel._annotations.set_label(idx, new_label)
        if new_comment != marker.comment:
            panel._annotations.set_comment(idx, new_comment)
        panel._annotations.set_span(idx, t0, t1)
        return True
    if row.custom_marker is not None and panel._window is not None and new_label:
        from avialsync.ui.controllers import custom_marker_controller

        old_name, frame = row.custom_marker
        if new_label != old_name:
            return custom_marker_controller.rename(panel._window, old_name, new_label, frame=frame)
    return False


def _resolve_marker_time(window: Any, marker: Any) -> tuple[float | None, str | None]:
    if window is None:
        return None, None
    from avialsync.ui.controllers import rig_paths

    view_cams = {cam for cam, _x, _y in marker.views}
    paths = list(window.video_grid.pane_paths())
    chosen_cam: str | None = next(
        (p for p in paths if rig_paths.camera_name(p) in view_cams),
        paths[0] if paths else None,
    )
    for path in ([chosen_cam] if chosen_cam else []) + paths:
        if not path:
            continue
        ft = window._video_frame_times.get(path)
        tmap = window.video_grid.time_map_for(path)
        if ft is not None and 0 <= marker.frame < len(ft):
            raw = float(ft[marker.frame])
            return (raw if tmap is None else float(tmap.to_master(raw))), chosen_cam
        fps = float(window._video_fps.get(path, 0.0) or 0.0)
        if fps > 0:
            raw = marker.frame / fps
            return (raw if tmap is None else float(tmap.to_master(raw))), chosen_cam
    for readers in window._pose_3d_sources.values():
        if readers:
            cols = readers[0].source_reader.mapped_columns()[0]
            if 0 <= marker.frame < len(cols):
                return float(readers[0].time_map.to_master(float(cols[marker.frame]))), chosen_cam
    return None, chosen_cam


def custom_marker_rows(window: Any, store: Any, row_cls: Any) -> list[Any]:
    """Build :class:`ChangeRow` records for hand-placed 3D markers."""
    if store is None:
        return []
    out: list[Any] = []
    for marker in store:
        t_master, camera = _resolve_marker_time(window, marker)
        where = ", ".join(cam for cam, _x, _y in marker.views) or tr("3D view")
        if marker.xyz is not None:
            detail = tr("{name} at frame {frame} ({x:.1f}, {y:.1f}, {z:.1f})").format(
                name=marker.name,
                frame=marker.frame,
                x=marker.xyz[0],
                y=marker.xyz[1],
                z=marker.xyz[2],
            )
        else:
            detail = tr("{name} at frame {frame}").format(name=marker.name, frame=marker.frame)
        out.append(
            row_cls(
                kind=tr("3D marker"),
                t_master=t_master,
                where=where,
                detail=detail,
                camera=camera,
                label=marker.name,
                custom_marker=(marker.name, marker.frame),
            )
        )
    return out


def delete_changes_batch(window: Any, annotations: Any, changes: list[ChangeRow]) -> bool:
    """Execute a multi-item deletion as a single undoable :class:`BatchCommand`."""
    if window is None or len(changes) <= 1:
        return False
    commands: list[Any] = []
    markers_list = annotations.markers
    marker_indices = sorted(
        {c.marker_index for c in changes if c.marker_index is not None}, reverse=True
    )
    for idx in marker_indices:
        if 0 <= idx < len(markers_list):
            marker = markers_list[idx]
            window._mutations.retain_removed(marker)
            commands.append(RemoveMarkerCommand(marker_record(marker, idx)))
    for change in changes:
        if change.point is not None:
            key = change.point
            before = window.point_edits.get(key)
            if before is not None:
                shown = window.point_edits.shown_as(key)
                placed = window._locate_correction(key)
                frame = placed[2] if placed is not None else None
                commands.append(
                    SetTrackedPointCommand(
                        source_id=key.source_id,
                        point=key.point,
                        index=key.index,
                        before=before,
                        after=None,
                        display_frame=frame,
                        shown_as=shown,
                        before_shown_as=shown,
                    )
                )
        elif change.swap is not None:
            commands.append(
                SetIdentitySwapCommand(
                    source_id=change.swap_source_id, event=change.swap, accepted=False
                )
            )
        elif change.custom_marker is not None:
            name, frame = change.custom_marker
            before_m = window.custom_markers.get(name, frame)
            if before_m is not None:
                commands.append(SetCustomMarkerCommand(name, frame, before_m, None))
    if not commands:
        return False
    batch = BatchCommand(
        commands=tuple(commands),
        label=tr("Delete {count} edits").format(count=len(commands)),
    )
    window.document.execute(batch, window._mutations)
    return True
