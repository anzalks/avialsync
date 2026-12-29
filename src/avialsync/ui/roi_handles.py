"""Interactive ROI metadata updating, polygon vertex edits, and screen-scaled handle dragging."""

from __future__ import annotations

import dataclasses
import math
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from PySide6.QtCore import QEvent, QObject, QPointF, Qt, Signal, Slot
from PySide6.QtGui import QMouseEvent

from avialsync.core.rois import CircleROI, PolygonROI, RectROI, WellGridROI
from avialsync.ui.i18n import tr

if TYPE_CHECKING:
    from avialsync.ui.roi_tool import ROITool

__all__ = [
    "ROIHandleEditState",
    "ROIReadWorker",
    "adopt_camera_sidecar",
    "delete_polygon_vertex",
    "ensure_handle_drag_filters",
    "handle_points_for_roi",
    "hit_radius_image_px",
    "insert_polygon_vertex",
    "on_handle_edit_click",
    "pane_display_scale",
    "replace_roi_handle",
    "update_roi_metadata",
]

_SCREEN_HIT_RADIUS_PX = 12.0


class ROIReadWorker(QObject):
    """Read an existing ``_avialroi.toml`` sidecar (ROIs + physical calibration) off-thread."""

    finished = Signal(str, object)
    error = Signal(str, str)

    def __init__(self, video_path: str) -> None:
        super().__init__()
        self._video_path = video_path

    @Slot()
    def run(self) -> None:
        from avialsync.core import rois as core_rois

        try:
            if not core_rois.roi_sidecar_path(self._video_path).is_file():
                self.finished.emit(self._video_path, ((), None))
                return
            rois = core_rois.read_rois(self._video_path)
            read_cal = getattr(core_rois, "read_roi_calibration", None)
            cal = read_cal(self._video_path) if callable(read_cal) else None
        except Exception as exc:  # noqa: BLE001
            self.error.emit(self._video_path, str(exc))
        else:
            self.finished.emit(self._video_path, (rois, cal))


@dataclass
class ROIHandleEditState:
    """Handle adjustment state for dragging or two-click resizing a saved ROI on video."""

    camera_id: str
    roi_id: str
    active_handle: int | None = None


def pane_display_scale(tool: ROITool, camera_id: str) -> float:
    """Return the active display scale (screen pixels per image pixel) for *camera_id*."""
    paths = tool.window.video_grid.pane_paths()
    if camera_id in paths:
        idx = paths.index(camera_id)
        if idx < len(tool.window.video_grid.panes):
            pane = tool.window.video_grid.panes[idx]
            canvas = getattr(pane, "paint_canvas", None)
            scale_fn = getattr(canvas, "_video_scale", None)
            if callable(scale_fn) and (geom := scale_fn()) is not None and geom[0] > 0:
                return float(geom[0])
            surf = getattr(pane, "surface", None)
            fg_fn = getattr(surf, "frame_geometry", None)
            if callable(fg_fn) and (geom := fg_fn()) is not None and geom[0] > 0:
                return float(geom[0])
    return 1.0


def hit_radius_image_px(
    tool: ROITool, camera_id: str, screen_px: float = _SCREEN_HIT_RADIUS_PX
) -> float:
    """Convert *screen_px* device/widget hit tolerance into image-space pixels."""
    return float(screen_px) / max(pane_display_scale(tool, camera_id), 1e-3)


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


def insert_polygon_vertex(
    tool: ROITool, camera_id: str, roi_id: str, after_index: int | None = None
) -> bool:
    """Insert a midpoint vertex into a saved ``PolygonROI`` via an undoable command."""
    before = tool.window.roi_store.for_camera(camera_id)
    target = next((r for r in before if r.roi_id == roi_id), None)
    if not isinstance(target, PolygonROI) or len(target.vertices) < 3:
        return False
    verts = list(target.vertices)
    n = len(verts)
    if after_index is not None and 0 <= after_index < n:
        idx = after_index
    elif (
        tool.handle_edit is not None
        and tool.handle_edit.roi_id == roi_id
        and tool.handle_edit.active_handle is not None
        and 0 <= tool.handle_edit.active_handle < n
    ):
        idx = tool.handle_edit.active_handle
    else:
        idx = max(
            range(n),
            key=lambda i: math.hypot(
                verts[(i + 1) % n][0] - verts[i][0], verts[(i + 1) % n][1] - verts[i][1]
            ),
        )
    nxt = verts[(idx + 1) % n]
    mid = ((verts[idx][0] + nxt[0]) * 0.5, (verts[idx][1] + nxt[1]) * 0.5)
    verts.insert(idx + 1, mid)
    updated = dataclasses.replace(target, vertices=tuple(verts))
    after = tuple(updated if r.roi_id == roi_id else r for r in before)
    tool._execute_roi_command(
        camera_id,
        before,
        after,
        tr("Insert vertex on {label}").format(label=target.label),
    )
    if tool.handle_edit is not None and tool.handle_edit.roi_id == roi_id:
        tool.handle_edit.active_handle = idx + 1
    return True


def delete_polygon_vertex(
    tool: ROITool, camera_id: str, roi_id: str, vertex_index: int | None = None
) -> bool:
    """Remove a vertex from a saved ``PolygonROI`` (>= 4 vertices) via an undoable command."""
    before = tool.window.roi_store.for_camera(camera_id)
    target = next((r for r in before if r.roi_id == roi_id), None)
    if not isinstance(target, PolygonROI) or len(target.vertices) <= 3:
        return False
    verts = list(target.vertices)
    n = len(verts)
    if vertex_index is not None and 0 <= vertex_index < n:
        idx = vertex_index
    elif (
        tool.handle_edit is not None
        and tool.handle_edit.roi_id == roi_id
        and tool.handle_edit.active_handle is not None
        and 0 <= tool.handle_edit.active_handle < n
    ):
        idx = tool.handle_edit.active_handle
    else:
        idx = n - 1
    verts.pop(idx)
    if tool.handle_edit is not None and tool.handle_edit.roi_id == roi_id:
        tool.handle_edit.active_handle = None
    updated = dataclasses.replace(target, vertices=tuple(verts))
    after = tuple(updated if r.roi_id == roi_id else r for r in before)
    tool._execute_roi_command(
        camera_id,
        before,
        after,
        tr("Delete vertex on {label}").format(label=target.label),
    )
    return True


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


class _ROIHandleDragFilter(QObject):
    """Smooth press-drag-release ROI handle manipulation on ``PaintCanvas``."""

    def __init__(self, tool: ROITool) -> None:
        super().__init__(tool.window)
        self._tool = tool
        self._dragging_handle: int | None = None
        self._press_pos = QPointF()
        self._before_rois: tuple[Any, ...] = ()
        self._orig_roi: Any = None
        self._moved = False

    def _image_xy(self, canvas: Any, pos: QPointF) -> tuple[float, float] | None:
        scale_fn = getattr(canvas, "_video_scale", None)
        geom = scale_fn() if callable(scale_fn) else None
        if geom is None or geom[0] <= 0:
            return None
        scale, ox, oy = geom
        return (float(pos.x()) - ox) / scale, (float(pos.y()) - oy) / scale

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        state = self._tool.handle_edit
        if state is None or self._tool.window.video_grid.pan_mode:
            return False
        paths = self._tool.window.video_grid.pane_paths()
        if state.camera_id not in paths:
            return False
        pane = self._tool.window.video_grid.panes[paths.index(state.camera_id)]
        if watched is not getattr(pane, "paint_canvas", None) or not isinstance(event, QMouseEvent):
            return False
        etype = event.type()
        if etype == QEvent.Type.MouseButtonPress and event.button() == Qt.MouseButton.LeftButton:
            if bool(event.modifiers() & Qt.KeyboardModifier.ControlModifier):
                return False
            return self._on_press(watched, state, event)
        if etype == QEvent.Type.MouseMove and self._dragging_handle is not None:
            return self._on_move(watched, state, event)
        if (
            etype == QEvent.Type.MouseButtonRelease
            and event.button() == Qt.MouseButton.LeftButton
            and self._dragging_handle is not None
        ):
            return self._on_release(watched, state, event)
        return False

    def _on_press(self, canvas: Any, state: ROIHandleEditState, event: QMouseEvent) -> bool:
        if state.active_handle is not None:
            return False
        xy = self._image_xy(canvas, event.position())
        if xy is None:
            return False
        before = self._tool.window.roi_store.for_camera(state.camera_id)
        roi = next((r for r in before if r.roi_id == state.roi_id), None)
        handles = handle_points_for_roi(roi) if roi is not None else ()
        if not handles:
            return False
        dists = [math.hypot(hx - xy[0], hy - xy[1]) for hx, hy in handles]
        best = int(min(range(len(dists)), key=dists.__getitem__))
        if dists[best] > hit_radius_image_px(self._tool, state.camera_id) and len(handles) > 1:
            return False
        self._dragging_handle = best
        self._press_pos = event.position()
        self._before_rois = before
        self._orig_roi = roi
        self._moved = False
        state.active_handle = best
        self._tool._repaint()
        return True

    def _on_move(self, canvas: Any, state: ROIHandleEditState, event: QMouseEvent) -> bool:
        if (event.position() - self._press_pos).manhattanLength() >= 2.0:
            self._moved = True
        if self._moved and (xy := self._image_xy(canvas, event.position())) is not None:
            preview = replace_roi_handle(self._orig_roi, self._dragging_handle or 0, xy[0], xy[1])
            if preview is not None:
                after = tuple(preview if r.roi_id == state.roi_id else r for r in self._before_rois)
                self._tool.window.roi_store.set_camera(state.camera_id, after)
                self._tool._repaint()
        return True

    def _on_release(self, canvas: Any, state: ROIHandleEditState, event: QMouseEvent) -> bool:
        h_idx = self._dragging_handle or 0
        before, orig, was_moved = self._before_rois, self._orig_roi, self._moved
        self._dragging_handle = None
        self._before_rois = ()
        self._orig_roi = None
        self._moved = False
        if not was_moved:
            msg = tr("Click the new position for {label} handle #{n}.").format(
                label=orig.label, n=h_idx + 1
            )
            self._tool.window.transport.set_status(msg, "info")
            if self._tool.dialog is not None:
                self._tool.dialog.set_status(msg)
            return True
        self._tool.window.roi_store.set_camera(state.camera_id, before)
        state.active_handle = None
        xy = self._image_xy(canvas, event.position())
        updated = replace_roi_handle(orig, h_idx, xy[0], xy[1]) if xy is not None else None
        if updated is None or updated == orig:
            self._tool._repaint()
            return True
        after = tuple(updated if r.roi_id == state.roi_id else r for r in before)
        self._tool._execute_roi_command(
            state.camera_id,
            before,
            after,
            tr("Adjust ROI {label}").format(label=updated.label),
        )
        return True


def ensure_handle_drag_filters(tool: ROITool) -> None:
    """Install the smooth ROI handle drag eventFilter on every open camera pane."""
    filt = getattr(tool, "_handle_drag_filter", None)
    if filt is None:
        filt = _ROIHandleDragFilter(tool)
        tool._handle_drag_filter = filt  # type: ignore[attr-defined]
    installed: set[int] = getattr(tool, "_handle_drag_canvases", set())
    for pane in tool.window.video_grid.panes:
        canvas = getattr(pane, "paint_canvas", None)
        if canvas is not None and id(canvas) not in installed:
            canvas.installEventFilter(filt)
            installed.add(id(canvas))
    tool._handle_drag_canvases = installed  # type: ignore[attr-defined]


def on_handle_edit_click(
    tool: ROITool, state: ROIHandleEditState, video_path: str, x: float, y: float
) -> bool:
    """Select or place a control handle on the active ROI (screen-scaled hit tolerance)."""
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
        if dists[best] > hit_radius_image_px(tool, state.camera_id) and len(handles) > 1:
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

    from avialsync.ui.job_manager import on_ui_thread

    ensure_handle_drag_filters(tool)
    has_data = bool(tool.window.roi_store.for_camera(video_path)) or (
        tool.window.roi_store.calibration_for(video_path) is not None
    )
    if video_path in tool._adopted or has_data:
        return
    tool._adopted.add(video_path)
    generation = tool.window.session_runtime.generation
    worker = ROIReadWorker(video_path)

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
