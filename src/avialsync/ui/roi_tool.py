"""Interactive 2D arena ROI placement, physical calibration, undo/redo, and ``_avialroi.toml``."""

from __future__ import annotations

import logging
import math
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, TypeVar

from avialsync.ui import roi_calibration_helpers, roi_handles
from avialsync.ui.i18n import tr
from avialsync.ui.physical_pose_export_ui import (
    cleanup_physical_pose_channels,
    physical_form_2d_overlays,
    physical_form_3d_wireframe,
    physical_pose_state,
)
from avialsync.ui.physical_pose_live import (
    install_physical_pose_auto_refresh,
    schedule_physical_pose_refresh,
)
from avialsync.ui.roi_calibration_widgets import (
    ROICalibrationDraft,
    cancel_calib_draft,
    handle_calib_click,
    start_calib_draft,
    undo_calib_click,
)
from avialsync.ui.roi_dialog import ROIDialog

if TYPE_CHECKING:
    from avialsync.ui.main_window import MainWindow
    from avialsync.ui.physical_pose_dialog import PhysicalPoseDialog
    from avialsync.ui.roi_calibration_dialog import ROICalibrationDialog

logger = logging.getLogger(__name__)

__all__ = ["ROICalibrationDraft", "ROIDraft", "ROITool"]


@dataclass
class ROIDraft:
    camera_id: str
    shape: str
    role: str
    label: str
    rows: int = 8
    cols: int = 12
    well_radius_fraction: float = 0.42
    clicks: list[tuple[float, float]] = field(default_factory=list)


_DlgT = TypeVar("_DlgT")


def _raise_nonmodal(dlg: _DlgT) -> _DlgT:
    dlg.refresh()  # type: ignore[attr-defined]
    dlg.show()  # type: ignore[attr-defined]
    dlg.raise_()  # type: ignore[attr-defined]
    dlg.activateWindow()  # type: ignore[attr-defined]
    return dlg


class ROITool:
    """Coordinate interactive camera ROI editing, physical calibration, and persistence."""

    def __init__(self, window: MainWindow) -> None:
        self.window = window
        self.draft: ROIDraft | None = None
        self.calib_draft: ROICalibrationDraft | None = None
        self._completed_scale_draft: ROICalibrationDraft | None = None
        self.handle_edit: roi_handles.ROIHandleEditState | None = None
        self.dialog: ROIDialog | None = None
        self.calib_dialog: ROICalibrationDialog | None = None
        self.physical_pose_dialog: PhysicalPoseDialog | None = None
        self._adopted: set[str] = set()
        install_physical_pose_auto_refresh(window)
        window.video_grid.set_roi_source(self.pane_drawing)
        window.video_grid.set_physical_form_source(
            lambda path, t: physical_form_2d_overlays(window, path, t)
        )
        window.tracking_3d_pane.canvas.set_physical_form_source(
            lambda t: physical_form_3d_wireframe(window, t)
        )
        window.video_grid.pane_attached.connect(self._on_video_attached)
        window.video_grid.pane_detached.connect(self._on_video_detached)

    def open_dialog(self) -> ROIDialog:
        if self.dialog is None:
            self.dialog = ROIDialog(self, self.window)
        return _raise_nonmodal(self.dialog)

    def open_calibration_dialog(self) -> ROICalibrationDialog:
        from avialsync.ui.roi_calibration_dialog import ROICalibrationDialog

        if self.calib_dialog is None:
            self.calib_dialog = ROICalibrationDialog(self, self.window)
        return _raise_nonmodal(self.calib_dialog)

    def open_physical_pose_dialog(self) -> PhysicalPoseDialog:
        from avialsync.ui.physical_pose_dialog import PhysicalPoseDialog

        if self.physical_pose_dialog is None:
            self.physical_pose_dialog = PhysicalPoseDialog(self.window, self.window, modal=False)
        return _raise_nonmodal(self.physical_pose_dialog)

    def pane_drawing(
        self, video_path: str, _t: float
    ) -> tuple[Sequence[Any], Sequence[tuple[float, float]], str]:
        """Return ``(saved_rois, draft_clicks, draft_role)`` for *video_path*."""
        rois = self.window.roi_store.for_camera(video_path)
        if self.draft is not None and self.draft.camera_id == video_path:
            return rois, tuple(self.draft.clicks), self.draft.role
        if self.calib_draft is not None and self.calib_draft.camera_id == video_path:
            return rois, tuple(self.calib_draft.clicks), "arena"
        if self.handle_edit is not None and self.handle_edit.camera_id == video_path:
            target = next((r for r in rois if r.roi_id == self.handle_edit.roi_id), None)
            if target is not None:
                return rois, roi_handles.handle_points_for_roi(target), target.role
        return rois, (), "arena"

    def calibration_preview_overlay(self, video_path: str) -> Any:
        prop = self.calib_dialog.proposal if self.calib_dialog is not None else None
        if prop is None and not (self.calib_dialog is not None and self.calib_dialog.isVisible()):
            return None
        return roi_calibration_helpers.calibration_preview_overlay(self.window, video_path, prop)

    def start_draft(
        self,
        camera_id: str,
        *,
        shape: str,
        role: str = "arena",
        label: str = "",
        rows: int = 8,
        cols: int = 12,
        well_radius_fraction: float = 0.42,
    ) -> None:
        self.cancel_calibration_draft()
        self.window._cancel_competing_placement("roi")  # type: ignore[arg-type]
        if self.window.clock.state.playing:
            self.window.transport.play_toggled.emit(False)
        clean_label = (
            label or f"{role.capitalize()} {len(self.window.roi_store.for_camera(camera_id)) + 1}"
        )
        self.draft = ROIDraft(camera_id, shape, role, clean_label, rows, cols, well_radius_fraction)
        self.window.video_grid.set_marker_place_mode(True)
        self._announce_prompt()
        self._repaint()

    def start_calibration_draft(self, camera_id: str, *, mode: str) -> None:
        start_calib_draft(self, camera_id, mode=mode)

    def _announce_prompt(self) -> None:
        if self.draft is None:
            return
        cam, n = Path(self.draft.camera_id).name, len(self.draft.clicks)
        prompts = {
            "rect": tr("Click corner {step}/2 on {camera} for rectangle ROI.").format(
                step=n + 1, camera=cam
            ),
            "circle": tr("Click {part} ({step}/2) on {camera} for circle ROI.").format(
                part=tr("centre") if n == 0 else tr("rim"), step=n + 1, camera=cam
            ),
            "well_grid": tr(
                "Click outer well-plate corner {step}/4 (top-left, top-right, bottom-right, "
                "bottom-left) on {camera}."
            ).format(step=n + 1, camera=cam),
            "polygon": tr(
                "Click polygon vertex {step} on {camera} "
                "({count} placed; Finish Polygon when >= 3)."
            ).format(step=n + 1, camera=cam, count=n),
        }
        msg = prompts.get(self.draft.shape, tr("Click on {camera}.").format(camera=cam))
        self.window.transport.set_status(msg, "info")
        if self.dialog is not None:
            self.dialog.set_status(msg)
            self.dialog._sync_button_states()

    def on_clicked(self, video_path: str, x: float, y: float) -> bool:
        if self.calib_draft is not None:
            return handle_calib_click(self, video_path, x, y)
        if self.handle_edit is not None:
            return roi_handles.on_handle_edit_click(self, self.handle_edit, video_path, x, y)
        if self.draft is None:
            return False
        if video_path != self.draft.camera_id:
            if not self.draft.clicks:
                self.draft.camera_id = video_path
            else:
                msg = tr("Click on {camera} to finish this ROI, or press Escape to cancel.").format(
                    camera=Path(self.draft.camera_id).name
                )
                self.window.transport.set_status(msg, "warning")
                if self.dialog is not None:
                    self.dialog.set_status(msg)
                return True
        self.draft.clicks.append((float(x), float(y)))
        if self.draft.shape == "rect" and len(self.draft.clicks) >= 2:
            self._finalize_rect()
        elif self.draft.shape == "circle" and len(self.draft.clicks) >= 2:
            self._finalize_circle()
        elif self.draft.shape == "well_grid" and len(self.draft.clicks) >= 4:
            self._finalize_well_grid()
        else:
            self._announce_prompt()
            self._repaint()
        return True

    def undo_calibration_click(self) -> None:
        undo_calib_click(self)

    def cancel_calibration_draft(self) -> None:
        cancel_calib_draft(self)

    def _next_roi_id(self) -> str:
        return f"roi_{uuid.uuid4().hex[:8]}"

    def _finalize_rect(self) -> None:
        from avialsync.core.rois import RectROI

        assert self.draft is not None
        (x0, y0), (x1, y1) = self.draft.clicks[:2]
        w, h = abs(x1 - x0), abs(y1 - y0)
        if w < 1.0 or h < 1.0:
            self.draft.clicks.pop()
            self._reject_click(tr("Rectangle corners must span at least 1 pixel."))
            return
        self._commit_draft_roi(
            RectROI(
                self._next_roi_id(),
                self.draft.label,
                min(x0, x1),
                min(y0, y1),
                w,
                h,
                role=self.draft.role,
            )
        )

    def _finalize_circle(self) -> None:
        from avialsync.core.rois import CircleROI

        assert self.draft is not None
        (cx, cy), (rx, ry) = self.draft.clicks[:2]
        if (rad := math.hypot(rx - cx, ry - cy)) < 1.0:
            self.draft.clicks.pop()
            self._reject_click(tr("Circle radius must be at least 1 pixel."))
            return
        self._commit_draft_roi(
            CircleROI(self._next_roi_id(), self.draft.label, cx, cy, rad, role=self.draft.role)
        )

    def _finalize_well_grid(self) -> None:
        from avialsync.core.rois import WellGridROI

        assert self.draft is not None
        d = self.draft
        try:
            roi = WellGridROI(
                self._next_roi_id(),
                d.label,
                d.rows,
                d.cols,
                tuple(d.clicks[:4]),
                d.well_radius_fraction,
                d.role,
            )
            roi.well_circles()
        except Exception as exc:  # noqa: BLE001
            d.clicks.pop()
            self._reject_click(str(exc))
            return
        self._commit_draft_roi(roi)

    def finish_polygon(self) -> None:
        from avialsync.core.rois import PolygonROI

        if self.draft is not None and self.draft.shape == "polygon" and len(self.draft.clicks) >= 3:
            self._commit_draft_roi(
                PolygonROI(
                    self._next_roi_id(),
                    self.draft.label,
                    tuple(self.draft.clicks),
                    role=self.draft.role,
                )
            )

    def _reject_click(self, message: str) -> None:
        self.window.transport.set_status(message, "warning")
        if self.dialog is not None:
            self.dialog.set_status(message)
            self.dialog._sync_button_states()
        self._repaint()

    def _commit_draft_roi(self, roi: Any) -> None:
        assert self.draft is not None
        cam = self.draft.camera_id
        self.draft = None
        self.window.video_grid.set_marker_place_mode(False)
        before = self.window.roi_store.for_camera(cam)
        self._execute_roi_command(
            cam, before, (*before, roi), tr("Add ROI {label}").format(label=roi.label)
        )
        done_msg = tr("Added ROI {label} on {camera}.").format(
            label=roi.label, camera=Path(cam).name
        )
        self.window.transport.set_status(done_msg, "info")
        if self.dialog is not None:
            self.dialog.label_edit.clear()
            self.dialog.set_status(done_msg)
            self.dialog.refresh()

    def undo_last_click(self) -> None:
        if self.draft is not None and self.draft.clicks:
            self.draft.clicks.pop()
            self._announce_prompt()
            self._repaint()

    def cancel_draft(self) -> None:
        if self.calib_draft is not None or self._completed_scale_draft is not None:
            self.cancel_calibration_draft()
        if self.handle_edit is not None:
            self.set_handle_edit("", "")
        if self.draft is None:
            return
        self.draft = None
        self.window.video_grid.set_marker_place_mode(False)
        if self.dialog is not None:
            self.dialog.set_status(tr("ROI clicks cancelled."))
            self.dialog._sync_button_states()
        self._repaint()

    def set_handle_edit(self, camera_id: str, roi_id: str) -> None:
        """Enable or clear two-click ROI handle adjustment on *camera_id*."""
        if not camera_id or not roi_id:
            self.handle_edit = None
            if self.draft is None and self.calib_draft is None:
                self.window.video_grid.set_marker_place_mode(False)
            self._repaint()
            return
        self.cancel_calibration_draft()
        self.draft = None
        self.window._cancel_competing_placement("roi")  # type: ignore[arg-type]
        self.handle_edit = roi_handles.ROIHandleEditState(camera_id=camera_id, roi_id=roi_id)
        self.window.video_grid.set_marker_place_mode(True)
        msg = tr("Click a handle on the video to pick it up, then click its new position.")
        self.window.transport.set_status(msg, "info")
        if self.dialog is not None:
            self.dialog.set_status(msg)
        self._repaint()

    def update_roi(self, camera_id: str, roi_id: str, **kwargs: Any) -> bool:
        """Update label, role, or grid dimensions on an existing ROI undoably."""
        return roi_handles.update_roi_metadata(self, camera_id, roi_id, **kwargs)

    def delete_roi(self, camera_id: str, roi_id: str) -> None:
        before = self.window.roi_store.for_camera(camera_id)
        after = tuple(r for r in before if r.roi_id != roi_id)
        if len(after) != len(before):
            self._execute_roi_command(camera_id, before, after, tr("Delete arena ROI"))

    def clear_camera(self, camera_id: str) -> None:
        if before := self.window.roi_store.for_camera(camera_id):
            self._execute_roi_command(camera_id, before, (), tr("Clear arena ROIs"))

    def _execute_roi_command(
        self, camera_id: str, before: tuple[Any, ...], after: tuple[Any, ...], label: str
    ) -> None:
        from avialsync.core.commands import SetCameraROIsCommand

        self.window.document.execute(
            SetCameraROIsCommand(camera_id=camera_id, before=before, after=after, label=label),
            self.window._mutations,
        )

    def execute_set_calibration(self, camera_id: str, calibration: Any) -> None:
        from avialsync.core.commands import SetROICalibrationCommand

        before = self.window.roi_store.calibration_for(camera_id)
        lbl = (
            tr("Clear ROI physical calibration")
            if calibration is None
            else tr("Set ROI physical calibration")
        )
        self.window.document.execute(
            SetROICalibrationCommand(
                camera_id=camera_id, before=before, after=calibration, label=lbl
            ),
            self.window._mutations,
        )

    def apply_camera_rois(
        self, camera_id: str, rois: Sequence[Any], *, persist: bool = True
    ) -> None:
        self.window.roi_store.set_camera(camera_id, tuple(rois))
        self._refresh_dialogs_and_actions()
        if persist and not self.window.session_runtime.restoring:
            self._persist_sidecar(camera_id)

    def apply_roi_calibration(
        self, camera_id: str, calibration: Any, *, persist: bool = True
    ) -> None:
        self.window.roi_store.set_calibration(camera_id, calibration)
        self._refresh_dialogs_and_actions()
        schedule_physical_pose_refresh(self.window)
        if persist and not self.window.session_runtime.restoring and camera_id != "3d":
            self._persist_sidecar(camera_id)

    def _refresh_dialogs_and_actions(self) -> None:
        self._repaint()
        for dlg in (self.dialog, self.calib_dialog, self.physical_pose_dialog):
            if dlg is not None:
                dlg.refresh()
        self.window._refresh_action_availability()

    def _persist_sidecar(self, camera_id: str) -> None:
        from avialsync.core.rois import roi_sidecar_path, write_rois

        video_path = Path(camera_id)
        if not video_path.parent.exists():
            return
        rois = self.window.roi_store.for_camera(camera_id)
        calib = self.window.roi_store.calibration_for(camera_id)
        self.window.artifact_writes.enqueue(
            roi_sidecar_path(video_path),
            label=tr("Saving arena ROIs for {name}").format(name=video_path.name),
            write=lambda: write_rois(video_path, rois, calibration=calib),
            success=lambda _p: None,
            failure=lambda err: self.window.notifications.show_warning(
                tr("Arena ROIs for {name} could not be saved beside the video.").format(
                    name=video_path.name
                ),
                details=err,
            ),
        )

    def _on_video_attached(self, video_path: str) -> None:
        self._refresh_dialogs_and_actions()
        roi_handles.adopt_camera_sidecar(self, video_path)

    def _on_video_detached(self, _video_path: str) -> None:
        self._refresh_dialogs_and_actions()

    def restore_session(self, state: Any, relink_map: Mapping[str, str]) -> None:
        if isinstance(raw_rois := getattr(state, "rois", None), Mapping) and raw_rois:
            self.window.roi_store.load(
                {str(relink_map.get(str(c), str(c))): v for c, v in raw_rois.items()}
            )
        if isinstance(raw_cals := getattr(state, "roi_calibrations", None), Mapping) and raw_cals:
            self.window.roi_store.load_calibrations(
                {str(relink_map.get(str(c), str(c))): v for c, v in raw_cals.items()}
            )
        self._refresh_dialogs_and_actions()

    def reset(self) -> None:
        self.cancel_draft()
        cleanup_physical_pose_channels(self.window)
        st = physical_pose_state(self.window)
        st.selections.clear()
        st.live_result = st.live_calibration = st.live_arena = None
        st.live_camera_id = ""
        self.window.roi_store.clear()
        self._adopted.clear()
        for dlg in (self.dialog, self.calib_dialog, self.physical_pose_dialog):
            if dlg is not None:
                dlg.hide()
        self._repaint()

    def _repaint(self) -> None:
        self.window.video_grid.refresh_point_edits()
