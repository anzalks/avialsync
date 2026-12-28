"""Interactive ROI metadata updating and control-handle editing helpers (D-266)."""

from __future__ import annotations

import dataclasses
import math
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from avialsync.core.rois import CircleROI, PolygonROI, RectROI, WellGridROI
from avialsync.ui.i18n import tr

if TYPE_CHECKING:
    from avialsync.ui.roi_tool import ROITool

__all__ = [
    "ROIHandleEditState",
    "adopt_camera_sidecar",
    "handle_points_for_roi",
    "on_handle_edit_click",
    "replace_roi_handle",
    "update_roi_metadata",
]

_HIT_RADIUS_PX = 18.0


@dataclass
class ROIHandleEditState:
    """Two-click handle adjustment state for resizing/reshaping a saved ROI on video."""

    camera_id: str
    roi_id: str
    active_handle: int | None = None


def handle_points_for_roi(roi: Any) -> tuple[tuple[float, float], ...]:
    """Return editable control handle ``(x, y)`` coordinates in image pixels for *roi*."""
    if isinstance(roi, RectROI):
        x0, y0, x1, y1 = roi.x, roi.y, roi.x + roi.width, roi.y + roi.height
        return ((x0, y0), (x1, y0), (x1, y1), (x0, y1))
    if isinstance(roi, CircleROI):
        cx, cy, r = roi.cx, roi.cy, roi.radius
        return ((cx, cy), (cx + r, cy), (cx, cy + r), (cx - r, cy), (cx, cy - r))
    if isinstance(roi, PolygonROI):
        return tuple((float(vx), float(vy)) for vx, vy in roi.vertices)
    if isinstance(roi, WellGridROI):
        return tuple((float(cx), float(cy)) for cx, cy in roi.corners)
    return ()


def replace_roi_handle(roi: Any, handle_index: int, x: float, y: float) -> Any | None:
    """Return a copy of *roi* with control handle *handle_index* moved to ``(x, y)``."""
    handles = list(handle_points_for_roi(roi))
    if not 0 <= handle_index < len(handles):
        return None
    if isinstance(roi, RectROI):
        opp = handles[(handle_index + 2) % 4]
        w, h = abs(x - opp[0]), abs(y - opp[1])
        if w < 1.0 or h < 1.0:
            return None
        return dataclasses.replace(roi, x=min(x, opp[0]), y=min(y, opp[1]), width=w, height=h)
    if isinstance(roi, CircleROI):
        if handle_index == 0:
            return dataclasses.replace(roi, cx=float(x), cy=float(y))
        rad = math.hypot(x - roi.cx, y - roi.cy)
        return dataclasses.replace(roi, radius=rad) if rad >= 1.0 else None
    if isinstance(roi, PolygonROI):
        handles[handle_index] = (float(x), float(y))
        return dataclasses.replace(roi, vertices=tuple(handles))
    if isinstance(roi, WellGridROI):
        handles[handle_index] = (float(x), float(y))
        try:
            updated = dataclasses.replace(roi, corners=tuple(handles[:4]))
            updated.well_circles()
        except Exception:  # noqa: BLE001
            return None
        return updated
    return None


def update_roi_metadata(
    tool: ROITool,
    camera_id: str,
    roi_id: str,
    *,
    label: str,
    role: str,
    rows: int | None = None,
    cols: int | None = None,
    well_radius_fraction: float | None = None,
) -> bool:
    """Rename or re-role a saved ROI undoably through ``SetCameraROIsCommand``."""
    before = tool.window.roi_store.for_camera(camera_id)
    target = next((r for r in before if r.roi_id == roi_id), None)
    if target is None:
        return False
    clean_label = label.strip() or target.label
    kwargs: dict[str, Any] = {"label": clean_label, "role": role}
    if isinstance(target, WellGridROI):
        if rows is not None:
            kwargs["rows"] = int(rows)
        if cols is not None:
            kwargs["cols"] = int(cols)
        if well_radius_fraction is not None:
            kwargs["well_radius_fraction"] = float(well_radius_fraction)
    updated = dataclasses.replace(target, **kwargs)
    if updated == target:
        return False
    after = tuple(updated if r.roi_id == roi_id else r for r in before)
    tool._execute_roi_command(
        camera_id,
        before,
        after,
        tr("Update ROI {label}").format(label=clean_label),
    )
    return True


def on_handle_edit_click(
    tool: ROITool, state: ROIHandleEditState, video_path: str, x: float, y: float
) -> bool:
    """Select or place a control handle on the active ROI during handle-edit mode."""
    if video_path != state.camera_id:
        return False
    before = tool.window.roi_store.for_camera(state.camera_id)
    roi = next((r for r in before if r.roi_id == state.roi_id), None)
    if roi is None:
        return False
    handles = handle_points_for_roi(roi)
    if not handles:
        return False
    if state.active_handle is None:
        dists = [math.hypot(hx - x, hy - y) for hx, hy in handles]
        best = int(min(range(len(dists)), key=dists.__getitem__))
        if dists[best] > _HIT_RADIUS_PX * 3.0 and len(handles) > 1:
            msg = tr("Click near one of {label}'s handles to pick it up.").format(label=roi.label)
            tool.window.transport.set_status(msg, "info")
            if tool.dialog is not None:
                tool.dialog.set_status(msg)
            return True
        state.active_handle = best
        msg = tr("Click the new position for {label} handle #{n}.").format(
            label=roi.label, n=best + 1
        )
        tool.window.transport.set_status(msg, "info")
        if tool.dialog is not None:
            tool.dialog.set_status(msg)
        tool._repaint()
        return True

    updated = replace_roi_handle(roi, state.active_handle, float(x), float(y))
    state.active_handle = None
    if updated is None:
        tool._reject_click(tr("Invalid ROI handle placement."))
        return True
    after = tuple(updated if r.roi_id == state.roi_id else r for r in before)
    tool._execute_roi_command(
        state.camera_id,
        before,
        after,
        tr("Adjust ROI {label}").format(label=updated.label),
    )
    msg = tr("Adjusted {label} handle — click another handle or untick Adjust Handles.").format(
        label=updated.label
    )
    tool.window.transport.set_status(msg, "info")
    if tool.dialog is not None:
        tool.dialog.set_status(msg)
    return True


def adopt_camera_sidecar(tool: ROITool, video_path: str) -> None:
    """Read an existing ``_avialroi.toml`` sidecar off-thread on first camera attach."""
    from pathlib import Path

    from PySide6.QtCore import QThread

    from avialsync.ui import roi_calibration_helpers
    from avialsync.ui.job_manager import on_ui_thread

    has_data = bool(tool.window.roi_store.for_camera(video_path)) or (
        tool.window.roi_store.calibration_for(video_path) is not None
    )
    if video_path in tool._adopted or has_data:
        return
    tool._adopted.add(video_path)
    generation = tool.window.session_runtime.generation
    worker = roi_calibration_helpers.ROIReadWorker(video_path)

    def done(cam: str, payload: tuple[tuple[Any, ...], Any]) -> None:
        if generation != tool.window.session_runtime.generation:
            return
        rois, calib = payload
        if rois and not tool.window.roi_store.for_camera(cam):
            tool.apply_camera_rois(cam, rois, persist=False)
        if calib is not None and tool.window.roi_store.calibration_for(cam) is None:
            tool.apply_roi_calibration(cam, calib, persist=False)

    def failed(cam: str, err: str) -> None:
        if generation == tool.window.session_runtime.generation:
            tool.window.notifications.show_warning(
                tr("Saved arena ROIs for {name} could not be read.").format(name=Path(cam).name),
                details=err,
            )

    def wire(thread: QThread) -> None:
        worker.finished.connect(on_ui_thread(done, tool.window))
        worker.error.connect(on_ui_thread(failed, tool.window))
        worker.finished.connect(thread.quit)
        worker.error.connect(thread.quit)

    tool.window._run_job(
        worker,
        label=tr("Reading arena ROIs for {name}").format(name=Path(video_path).name),
        configure=wire,
    )
