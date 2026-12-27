"""Interactive 2D arena ROI placement, undo/redo, and ``_avialroi.toml`` persistence."""

from __future__ import annotations

import logging
import math
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from PySide6.QtCore import QObject, QThread, Signal, Slot

from avialsync.ui.i18n import tr
from avialsync.ui.job_manager import on_ui_thread
from avialsync.ui.roi_dialog import ROIDialog

if TYPE_CHECKING:
    from avialsync.ui.main_window import MainWindow

logger = logging.getLogger(__name__)

__all__ = ["ROIDraft", "ROITool"]


class _ROIReadWorker(QObject):
    """Read an existing ``_avialroi.toml`` sidecar off the UI thread."""

    finished = Signal(str, object)
    error = Signal(str, str)

    def __init__(self, video_path: str) -> None:
        super().__init__()
        self._video_path = video_path

    @Slot()
    def run(self) -> None:
        from avialsync.core.rois import read_rois, roi_sidecar_path

        try:
            sidecar = roi_sidecar_path(self._video_path)
            if not sidecar.is_file():
                self.finished.emit(self._video_path, ())
                return
            rois = read_rois(self._video_path)
        except Exception as exc:  # noqa: BLE001
            self.error.emit(self._video_path, str(exc))
        else:
            self.finished.emit(self._video_path, rois)


@dataclass
class ROIDraft:
    """In-progress ROI click placement on one camera view."""

    camera_id: str
    shape: str
    role: str
    label: str
    rows: int = 8
    cols: int = 12
    well_radius_fraction: float = 0.42
    clicks: list[tuple[float, float]] = field(default_factory=list)


class ROITool:
    """Coordinate interactive camera ROI editing, sidecars, and session persistence."""

    def __init__(self, window: MainWindow) -> None:
        self.window = window
        self.draft: ROIDraft | None = None
        self.dialog: ROIDialog | None = None
        self._adopted: set[str] = set()
        window.video_grid.set_roi_source(self.pane_drawing)
        window.video_grid.pane_attached.connect(self._on_video_attached)
        window.video_grid.pane_detached.connect(self._on_video_detached)

    def open_dialog(self) -> ROIDialog:
        """Open or raise the non-modal Arena ROIs & Masks dialog."""
        if self.dialog is None:
            self.dialog = ROIDialog(self, self.window)
        self.dialog.refresh()
        self.dialog.show()
        self.dialog.raise_()
        self.dialog.activateWindow()
        return self.dialog

    def pane_drawing(
        self, video_path: str, _t: float
    ) -> tuple[Sequence[Any], Sequence[tuple[float, float]], str]:
        """Return ``(saved_rois, draft_clicks, draft_role)`` for *video_path*."""
        rois = self.window.roi_store.for_camera(video_path)
        if self.draft is not None and self.draft.camera_id == video_path:
            return rois, tuple(self.draft.clicks), self.draft.role
        return rois, (), "arena"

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
        """Begin interactive ROI click collection on *camera_id*."""
        self.window._cancel_competing_placement("roi")  # type: ignore[arg-type]
        if self.window.clock.state.playing:
            self.window.transport.play_toggled.emit(False)
        existing_count = len(self.window.roi_store.for_camera(camera_id))
        clean_label = label or f"{role.capitalize()} {existing_count + 1}"
        self.draft = ROIDraft(
            camera_id=camera_id,
            shape=shape,
            role=role,
            label=clean_label,
            rows=rows,
            cols=cols,
            well_radius_fraction=well_radius_fraction,
        )
        self.window.video_grid.set_marker_place_mode(True)
        self._announce_prompt()
        self._repaint()

    def _announce_prompt(self) -> None:
        if self.draft is None:
            return
        cam_name = Path(self.draft.camera_id).name
        n = len(self.draft.clicks)
        prompts = {
            "rect": tr("Click corner {step}/2 on {camera} for rectangle ROI.").format(
                step=n + 1, camera=cam_name
            ),
            "circle": tr("Click {part} ({step}/2) on {camera} for circle ROI.").format(
                part=tr("centre") if n == 0 else tr("rim"), step=n + 1, camera=cam_name
            ),
            "well_grid": tr(
                "Click outer well-plate corner {step}/4 (top-left, top-right, bottom-right, "
                "bottom-left) on {camera}."
            ).format(step=n + 1, camera=cam_name),
            "polygon": tr(
                "Click polygon vertex {step} on {camera} "
                "({count} placed; Finish Polygon when >= 3)."
            ).format(step=n + 1, camera=cam_name, count=n),
        }
        msg = prompts.get(self.draft.shape, tr("Click on {camera}.").format(camera=cam_name))
        self.window.transport.set_status(msg, "info")
        if self.dialog is not None:
            self.dialog.set_status(msg)
            self.dialog._sync_button_states()

    def on_clicked(self, video_path: str, x: float, y: float) -> bool:
        """Consume a video click while an ROI draft is active."""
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
        shape = self.draft.shape
        if shape == "rect" and len(self.draft.clicks) >= 2:
            self._finalize_rect()
            return True
        if shape == "circle" and len(self.draft.clicks) >= 2:
            self._finalize_circle()
            return True
        if shape == "well_grid" and len(self.draft.clicks) >= 4:
            self._finalize_well_grid()
            return True
        self._announce_prompt()
        self._repaint()
        return True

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
        roi = RectROI(
            self._next_roi_id(),
            self.draft.label,
            min(x0, x1),
            min(y0, y1),
            w,
            h,
            role=self.draft.role,
        )
        self._commit_draft_roi(roi)

    def _finalize_circle(self) -> None:
        from avialsync.core.rois import CircleROI

        assert self.draft is not None
        (cx, cy), (rx, ry) = self.draft.clicks[:2]
        rad = math.hypot(rx - cx, ry - cy)
        if rad < 1.0:
            self.draft.clicks.pop()
            self._reject_click(tr("Circle radius must be at least 1 pixel."))
            return
        roi = CircleROI(self._next_roi_id(), self.draft.label, cx, cy, rad, role=self.draft.role)
        self._commit_draft_roi(roi)

    def _finalize_well_grid(self) -> None:
        from avialsync.core.rois import WellGridROI

        assert self.draft is not None
        try:
            roi = WellGridROI(
                self._next_roi_id(),
                self.draft.label,
                self.draft.rows,
                self.draft.cols,
                tuple(self.draft.clicks[:4]),
                well_radius_fraction=self.draft.well_radius_fraction,
                role=self.draft.role,
            )
            roi.well_circles()
        except Exception as exc:  # noqa: BLE001
            self.draft.clicks.pop()
            self._reject_click(str(exc))
            return
        self._commit_draft_roi(roi)

    def finish_polygon(self) -> None:
        """Close and commit an active multi-click polygon ROI."""
        from avialsync.core.rois import PolygonROI

        if self.draft is None or self.draft.shape != "polygon" or len(self.draft.clicks) < 3:
            return
        roi = PolygonROI(
            self._next_roi_id(),
            self.draft.label,
            tuple(self.draft.clicks),
            role=self.draft.role,
        )
        self._commit_draft_roi(roi)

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
        after = (*before, roi)
        self._execute_roi_command(cam, before, after, tr("Add ROI {label}").format(label=roi.label))
        done_msg = tr("Added ROI {label} on {camera}.").format(
            label=roi.label, camera=Path(cam).name
        )
        self.window.transport.set_status(done_msg, "info")
        if self.dialog is not None:
            self.dialog.label_edit.clear()
            self.dialog.set_status(done_msg)
            self.dialog.refresh()

    def undo_last_click(self) -> None:
        """Remove the last click from the active ROI placement draft."""
        if self.draft is None or not self.draft.clicks:
            return
        self.draft.clicks.pop()
        self._announce_prompt()
        self._repaint()

    def cancel_draft(self) -> None:
        """Exit ROI click placement without committing."""
        if self.draft is None:
            return
        self.draft = None
        self.window.video_grid.set_marker_place_mode(False)
        if self.dialog is not None:
            self.dialog.set_status(tr("ROI clicks cancelled."))
            self.dialog._sync_button_states()
        self._repaint()

    def delete_roi(self, camera_id: str, roi_id: str) -> None:
        """Remove one ROI from *camera_id* undoably."""
        before = self.window.roi_store.for_camera(camera_id)
        after = tuple(r for r in before if r.roi_id != roi_id)
        if len(after) == len(before):
            return
        self._execute_roi_command(camera_id, before, after, tr("Delete arena ROI"))

    def clear_camera(self, camera_id: str) -> None:
        """Remove all ROIs on *camera_id* undoably."""
        before = self.window.roi_store.for_camera(camera_id)
        if not before:
            return
        self._execute_roi_command(camera_id, before, (), tr("Clear arena ROIs"))

    def _execute_roi_command(
        self, camera_id: str, before: tuple[Any, ...], after: tuple[Any, ...], label: str
    ) -> None:
        from avialsync.core.commands import SetCameraROIsCommand

        self.window.document.execute(
            SetCameraROIsCommand(camera_id=camera_id, before=before, after=after, label=label),
            self.window._mutations,
        )

    def apply_camera_rois(
        self, camera_id: str, rois: Sequence[Any], *, persist: bool = True
    ) -> None:
        """Apply *rois* to the store, repaint panes, and queue ``_avialroi.toml`` write."""
        clean = tuple(rois)
        self.window.roi_store.set_camera(camera_id, clean)
        self._repaint()
        if self.dialog is not None:
            self.dialog.refresh()
        if persist and not self.window.session_runtime.restoring:
            self._persist_sidecar(camera_id, clean)

    def _persist_sidecar(self, camera_id: str, rois: tuple[Any, ...]) -> None:
        from avialsync.core.rois import roi_sidecar_path, write_rois

        video_path = Path(camera_id)
        if not video_path.parent.exists():
            return
        target = roi_sidecar_path(video_path)
        self.window.artifact_writes.enqueue(
            target,
            label=tr("Saving arena ROIs for {name}").format(name=video_path.name),
            write=lambda: write_rois(video_path, rois),
            success=lambda _p: None,
            failure=lambda err: self.window.notifications.show_warning(
                tr("Arena ROIs for {name} could not be saved beside the video.").format(
                    name=video_path.name
                ),
                details=err,
            ),
        )

    def _on_video_attached(self, video_path: str) -> None:
        if self.dialog is not None:
            self.dialog.refresh()
        if video_path in self._adopted or self.window.roi_store.for_camera(video_path):
            return
        self._adopted.add(video_path)
        generation = self.window.session_runtime.generation
        worker = _ROIReadWorker(video_path)

        def done(cam: str, rois: tuple[Any, ...]) -> None:
            if generation != self.window.session_runtime.generation:
                return
            if rois and not self.window.roi_store.for_camera(cam):
                self.apply_camera_rois(cam, rois, persist=False)

        def failed(cam: str, err: str) -> None:
            if generation != self.window.session_runtime.generation:
                return
            self.window.notifications.show_warning(
                tr("Saved arena ROIs for {name} could not be read.").format(name=Path(cam).name),
                details=err,
            )

        def wire(thread: QThread) -> None:
            worker.finished.connect(on_ui_thread(done, self.window))
            worker.error.connect(on_ui_thread(failed, self.window))
            worker.finished.connect(thread.quit)
            worker.error.connect(thread.quit)

        self.window._run_job(
            worker,
            label=tr("Reading arena ROIs for {name}").format(name=Path(video_path).name),
            configure=wire,
        )

    def _on_video_detached(self, _video_path: str) -> None:
        if self.dialog is not None:
            self.dialog.refresh()

    def restore_session(self, state: Any, relink_map: Mapping[str, str]) -> None:
        """Restore ``SessionState.rois`` into ``window.roi_store`` with relinked paths."""
        raw = getattr(state, "rois", None)
        if not isinstance(raw, Mapping) or not raw:
            return
        relinked = {str(relink_map.get(str(cam), str(cam))): items for cam, items in raw.items()}
        self.window.roi_store.load(relinked)
        self._repaint()

    def reset(self) -> None:
        """Clear all ROI state and active drafts on session reset."""
        self.cancel_draft()
        self.window.roi_store.clear()
        self._adopted.clear()
        if self.dialog is not None:
            self.dialog.hide()
        self._repaint()

    def _repaint(self) -> None:
        self.window.video_grid.refresh_point_edits()
