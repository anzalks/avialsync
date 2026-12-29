"""Surface physical props, arena ROIs, ROI calibrations, and physical pose mappings in Edits."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt

from avialsync.core.arena_props import ArenaProp
from avialsync.core.commands import (
    BatchCommand,
    RemoveMarkerCommand,
    SetCameraROIsCommand,
    SetCustomMarkerCommand,
    SetIdentitySwapCommand,
    SetPhysicalPropCommand,
    SetROICalibrationCommand,
    SetTrackedPointCommand,
    SetWheelCommand,
)
from avialsync.core.physical_props import BallProp, BeltProp, Ladder, PhysicalProp
from avialsync.core.ux_commands import SetPhysicalPoseMappingCommand
from avialsync.core.wheel import Wheel
from avialsync.ui.controllers import rig_paths
from avialsync.ui.i18n import tr
from avialsync.ui.mutation_target import marker_record
from avialsync.ui.physical_pose_export_ui import physical_pose_state

__all__ = [
    "command_for_prop_or_roi_delete",
    "delete_batch_with_props",
    "delete_single_prop_or_roi",
    "install_prop_roi_observers",
    "revisit_prop_or_roi_row",
    "session_prop_and_roi_rows",
]


def install_prop_roi_observers(panel: Any) -> None:
    """Refresh *panel* whenever the command log or prop store mutates."""
    win = panel._window
    if win is None:
        return
    doc_obs = getattr(getattr(win, "document", None), "observe_log", None)
    if callable(doc_obs):
        doc_obs(panel.refresh)
    prop_store = getattr(getattr(win, "props_app", None), "store", None)
    prop_obs = getattr(prop_store, "observe", None)
    if callable(prop_obs):
        prop_obs(lambda *_a: panel.refresh())


def _prop_type_summary(prop: PhysicalProp) -> tuple[str, str]:
    if isinstance(prop, Wheel):
        bound = f", {Path(prop.binding.source_id).name}" if prop.binding else ""
        return tr("Wheel"), f"{prop.name} ({tr('Wheel')}{bound})"
    if isinstance(prop, Ladder):
        return tr("Ladder"), tr("{name} (Ladder, {n} step(s))").format(
            name=prop.name, n=len(prop.steps)
        )
    if isinstance(prop, BeltProp):
        return tr("Belt"), f"{prop.name} ({tr('Belt')})"
    if isinstance(prop, BallProp):
        return tr("Ball"), f"{prop.name} ({tr('Ball')})"
    if isinstance(prop, ArenaProp):
        return tr("Arena"), f"{prop.name} ({prop.shape}, {prop.units})"
    return tr("Prop"), prop.name


def _camera_for_prop(window: Any, prop: PhysicalProp) -> str | None:
    videos = list(window.video_grid.pane_paths()) if hasattr(window, "video_grid") else []
    if not videos:
        return None
    wanted = ""
    if isinstance(prop, ArenaProp) and prop.camera:
        wanted = prop.camera
    elif isinstance(prop, BeltProp) and prop.side_view is not None:
        wanted = prop.side_view.camera
    elif prop.context.reference_camera:
        wanted = prop.context.reference_camera
    if wanted:
        for v in videos:
            if v == wanted or rig_paths.camera_name(v) == wanted:
                return str(v)
    return None


def _roi_and_calib_rows(window: Any, row_cls: Any) -> list[Any]:
    out: list[Any] = []
    roi_store = getattr(window, "roi_store", None)
    if roi_store is not None:
        for cam_id, rois in sorted(roi_store.all_cameras().items()):
            cam_short = Path(cam_id).name or cam_id
            for roi in rois:
                shape_lbl = type(roi).__name__.removesuffix("ROI")
                out.append(
                    row_cls(
                        kind=tr("Arena ROI"),
                        t_master=None,
                        where=cam_short,
                        detail=f"{roi.label} · {shape_lbl} [{roi.role}]",
                        camera=cam_id,
                        roi_target=(cam_id, roi.roi_id),
                    )
                )
        for cam_id, cal in sorted(roi_store.all_calibrations().items()):
            cam_short = Path(cam_id).name or cam_id
            out.append(
                row_cls(
                    kind=tr("Calibration"),
                    t_master=None,
                    where=cam_short,
                    detail=tr("ROI physical calibration ({mode}, {units})").format(
                        mode=cal.mode, units=cal.units
                    ),
                    camera=cam_id if cam_id != "3d" else None,
                    roi_calib_camera=cam_id,
                )
            )
    for src_id, sel in sorted(physical_pose_state(window).selections.items()):
        auth = sel.calib_key[1] if sel.calib_key is not None else tr("auto")
        out.append(
            row_cls(
                kind=tr("Calibration"),
                t_master=None,
                where=Path(src_id).name or src_id,
                detail=tr("Physical space mapping ({auth})").format(auth=Path(auth).name or auth),
                phys_pose_source=src_id,
            )
        )
    return out


def session_prop_and_roi_rows(window: Any, row_cls: Any) -> list[Any]:
    """Build :class:`ChangeRow` entries for props, arena ROIs, calibrations, and pose mappings."""
    if window is None:
        return []
    out: list[Any] = []
    props_app = getattr(window, "props_app", None)
    if props_app is not None:
        for prop in props_app.store:
            kind_lbl, detail = _prop_type_summary(prop)
            cam = _camera_for_prop(window, prop)
            where = Path(cam).name if cam else kind_lbl
            out.append(
                row_cls(
                    kind=tr("Physical prop"),
                    t_master=None,
                    where=where,
                    detail=detail,
                    camera=cam,
                    prop_name=prop.name,
                )
            )
    out.extend(_roi_and_calib_rows(window, row_cls))
    return out


def revisit_prop_or_roi_row(window: Any, row: Any) -> None:
    """Open or focus the corresponding inspector page or non-modal dialog for *row*."""
    if window is None or row is None:
        return
    if getattr(row, "prop_name", ""):
        props_app = getattr(window, "props_app", None)
        tabs = getattr(window, "_left_tabs", None)
        if props_app is not None:
            panel = getattr(props_app, "panel", None)
            if tabs is not None and panel is not None:
                set_cur = getattr(tabs, "setCurrentWidget", None)
                if callable(set_cur):
                    set_cur(panel)
            select_fn = getattr(props_app, "select_prop", None) or getattr(
                panel, "select_prop", None
            )
            if callable(select_fn):
                select_fn(row.prop_name)
        return
    roi_tool = getattr(window, "roi_tool", None)
    if roi_tool is None:
        return
    if (roi_target := getattr(row, "roi_target", None)) is not None:
        cam_id, roi_id = roi_target
        dlg = roi_tool.open_dialog()
        if (c_idx := dlg.camera_combo.findData(cam_id)) >= 0:
            dlg.camera_combo.setCurrentIndex(c_idx)
        for i in range(dlg.roi_list.count()):
            item = dlg.roi_list.item(i)
            if item is not None and item.data(Qt.ItemDataRole.UserRole) == roi_id:
                dlg.roi_list.setCurrentRow(i)
                break
    elif getattr(row, "roi_calib_camera", ""):
        roi_tool.open_calibration_dialog()
    elif getattr(row, "phys_pose_source", ""):
        roi_tool.open_physical_pose_dialog()


def command_for_prop_or_roi_delete(window: Any, change: Any) -> Any | None:
    """Construct the inverse-operation command deleting *change*, or ``None``."""
    if window is None:
        return None
    if prop_name := getattr(change, "prop_name", ""):
        before = window.props_app.store.get(prop_name)
        if isinstance(before, Wheel):
            return SetWheelCommand(
                before.name, before, None, tr("Delete wheel {name}").format(name=before.name)
            )
        if before is not None:
            return SetPhysicalPropCommand(
                before.name, before, None, tr("Delete prop {name}").format(name=before.name)
            )
    if (roi_target := getattr(change, "roi_target", None)) is not None:
        cam_id, roi_id = roi_target
        before_rois = window.roi_store.for_camera(cam_id)
        after_rois = tuple(r for r in before_rois if r.roi_id != roi_id)
        if len(after_rois) != len(before_rois):
            return SetCameraROIsCommand(
                camera_id=cam_id, before=before_rois, after=after_rois, label=tr("Delete arena ROI")
            )
    if calib_cam := getattr(change, "roi_calib_camera", ""):
        before_cal = window.roi_store.calibration_for(calib_cam)
        if before_cal is not None:
            return SetROICalibrationCommand(
                camera_id=calib_cam,
                before=before_cal,
                after=None,
                label=tr("Clear ROI physical calibration"),
            )
    if phys_src := getattr(change, "phys_pose_source", ""):
        sel = physical_pose_state(window).selections.get(phys_src)
        if sel is not None:
            return SetPhysicalPoseMappingCommand(
                source_id=phys_src, before=sel.to_dict(), after=None
            )
    return None


def delete_single_prop_or_roi(window: Any, change: Any) -> bool:
    """Execute a single prop/ROI/calibration deletion through ``window.document``."""
    cmd = command_for_prop_or_roi_delete(window, change)
    if cmd is None or window is None:
        return False
    window.document.execute(cmd, window._mutations)
    return True


def _is_prop_or_roi_row(change: Any) -> bool:
    return bool(
        getattr(change, "prop_name", "")
        or getattr(change, "roi_target", None) is not None
        or getattr(change, "roi_calib_camera", "")
        or getattr(change, "phys_pose_source", "")
    )


def _batch_roi_commands(window: Any, changes: list[Any]) -> list[Any]:
    roi_removals: dict[str, set[str]] = {}
    for change in changes:
        if (rt := getattr(change, "roi_target", None)) is not None:
            roi_removals.setdefault(rt[0], set()).add(rt[1])
    cmds: list[Any] = []
    for cam_id, roi_ids in roi_removals.items():
        before_rois = window.roi_store.for_camera(cam_id)
        after_rois = tuple(r for r in before_rois if r.roi_id not in roi_ids)
        if len(after_rois) != len(before_rois):
            cmds.append(
                SetCameraROIsCommand(
                    camera_id=cam_id,
                    before=before_rois,
                    after=after_rois,
                    label=tr("Delete arena ROI"),
                )
            )
    return cmds


def delete_batch_with_props(window: Any, annotations: Any, changes: list[Any]) -> bool:
    """Execute a multi-row deletion involving props/ROIs/calibrations as one ``BatchCommand``."""
    if window is None or len(changes) <= 1 or not any(_is_prop_or_roi_row(c) for c in changes):
        return False
    commands: list[Any] = []
    markers_list = annotations.markers
    marker_idxs = sorted(
        {c.marker_index for c in changes if c.marker_index is not None}, reverse=True
    )
    for idx in marker_idxs:
        if 0 <= idx < len(markers_list):
            marker = markers_list[idx]
            window._mutations.retain_removed(marker)
            commands.append(RemoveMarkerCommand(marker_record(marker, idx)))
    commands.extend(_batch_roi_commands(window, changes))
    for change in changes:
        if getattr(change, "roi_target", None) is not None:
            continue
        before_pt = window.point_edits.get(change.point) if change.point is not None else None
        if change.point is not None and before_pt is not None:
            key = change.point
            shown = window.point_edits.shown_as(key)
            placed = window._locate_correction(key)
            commands.append(
                SetTrackedPointCommand(
                    source_id=key.source_id,
                    point=key.point,
                    index=key.index,
                    before=before_pt,
                    after=None,
                    display_frame=placed[2] if placed is not None else None,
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
            if (before_m := window.custom_markers.get(name, frame)) is not None:
                commands.append(SetCustomMarkerCommand(name, frame, before_m, None))
        elif (prop_cmd := command_for_prop_or_roi_delete(window, change)) is not None:
            commands.append(prop_cmd)
    if not commands:
        return False
    batch = BatchCommand(
        commands=tuple(commands),
        label=tr("Delete {count} edits").format(count=len(commands)),
    )
    window.document.execute(batch, window._mutations)
    return True
