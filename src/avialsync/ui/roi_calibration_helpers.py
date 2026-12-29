"""Seed-anchor, proposal fitting, multi-camera 3D promotion, and preview helpers (D-266)."""

from __future__ import annotations

import contextlib
import dataclasses
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np

from avialsync.core import calibration_ref
from avialsync.core.analyzer_api import OverlayPolyline, OverlayVector, PluginFrameOverlay
from avialsync.core.arena_props import ArenaProp
from avialsync.core.artifact_provenance import companion_path
from avialsync.core.calibration import read_calibration, write_calibration
from avialsync.ui import prop_context
from avialsync.ui.controllers import calibration_controller, rig_paths
from avialsync.ui.i18n import tr
from avialsync.ui.reprojected_pose_export import _quiet_calibration_state
from avialsync.ui.roi_handles import ROIReadWorker

if TYPE_CHECKING:
    from avialsync.ui.main_window import MainWindow

__all__ = [
    "ROIReadWorker",
    "apply_multi_camera_box_calibration",
    "available_seed_sources",
    "calibration_preview_overlay",
    "camera_model_for",
    "can_build_multi_camera_calibration",
    "compute_calibration_proposal",
    "fill_3d_seed_table",
    "format_part_heights",
    "parse_part_heights",
    "read_3d_table_arrays",
    "seed_3d_alignment_rows",
    "seed_anchors_for",
    "video_image_size",
]


def parse_part_heights(text: str) -> tuple[tuple[str, float], ...]:
    """Parse ``'back=25, snout=10'`` into ``(('back', 25.0), ('snout', 10.0))``."""
    pairs: list[tuple[str, float]] = []
    for raw in text.split(","):
        tok = raw.strip()
        if tok and "=" in tok:
            name, val = tok.split("=", 1)
            if name.strip():
                pairs.append((name.strip(), float(val.strip())))
    return tuple(pairs)


def format_part_heights(heights: Sequence[tuple[str, float]]) -> str:
    return ", ".join(f"{name}={val:g}" for name, val in heights)


def camera_model_for(window: MainWindow, video_path: str) -> Any:
    """Return any known :class:`CameraModel` for *video_path*, or ``None``."""
    if not video_path:
        return None
    cal = window.roi_store.calibration_for(video_path)
    if cal is not None and cal.fitted_camera is not None:
        return cal.fitted_camera
    state = _quiet_calibration_state(window)
    if state is not None and video_path in state.cameras:
        return state.cameras[video_path]
    for prop in window.props_app.store:
        model = prop_context.camera_for(prop, video_path, window)
        if model is not None:
            return model
    return None


def video_image_size(window: MainWindow, video_path: str) -> tuple[int, int]:
    """Return ``(width, height)`` in pixels for *video_path*."""
    paths = window.video_grid.pane_paths()
    if video_path in paths:
        size = window.video_grid.panes[paths.index(video_path)].video_size
        if size is not None and size[0] > 0 and size[1] > 0:
            return int(size[0]), int(size[1])
    ins = window._inspections.get(video_path)
    cfg = ins.import_config if ins is not None else {}
    return max(2, int(cfg.get("width", 0) or 640)), max(2, int(cfg.get("height", 0) or 480))


def compute_calibration_proposal(
    window: MainWindow,
    *,
    camera_id: str,
    mode: str,
    units: str,
    anchors: Sequence[Any],
    src_3d: np.ndarray | None = None,
    dst_3d: np.ndarray | None = None,
    labels_3d: Sequence[str] = (),
    fit_scale: bool = False,
    part_heights_text: str = "",
) -> Any:
    """Fit an unapplied :class:`PhysicalROICalibration` proposal."""
    from avialsync.core.roi_calibration import (
        fit_arena_3d_alignment,
        fit_camera_from_roi_3d,
        fit_planar_homography,
        fit_scale_2pt,
    )

    cam = camera_id or "3d"
    if mode == "arena_frame_3d":
        assert src_3d is not None and dst_3d is not None
        proposal = fit_arena_3d_alignment(
            cam, src_3d, dst_3d, labels=labels_3d, units=units, fit_scale=fit_scale
        )
    elif mode == "scale_2pt":
        proposal = fit_scale_2pt(cam, anchors[:2], units=units)
    elif mode == "homography_planar":
        proposal = fit_planar_homography(
            cam, anchors, units=units, camera_model=camera_model_for(window, cam)
        )
    else:
        proposal = fit_camera_from_roi_3d(cam, video_image_size(window, cam), anchors, units=units)
    heights = parse_part_heights(part_heights_text)
    return dataclasses.replace(proposal, part_heights=heights) if heights else proposal


def available_seed_sources(window: MainWindow, camera_id: str) -> list[tuple[str, str, str]]:
    """Return ``[(kind, id, label), ...]`` of ROIs and Arenas usable to seed anchors."""
    seeds: list[tuple[str, str, str]] = []
    if camera_id:
        for roi in window.roi_store.for_camera(camera_id):
            seeds.append(
                ("roi", roi.roi_id, f"ROI: {roi.label} ({type(roi).__name__.removesuffix('ROI')})")
            )
    cam_name = rig_paths.camera_name(camera_id) if camera_id else ""
    for prop in window.props_app.store:
        if isinstance(prop, ArenaProp):
            if len(prop._camera_clicks(cam_name)) >= 4 or (
                prop.has_3d() and camera_model_for(window, camera_id) is not None
            ):
                seeds.append(
                    ("arena", prop.name, f"Arena: {prop.name} ({prop.shape}, {prop.units})")
                )
    return seeds


def seed_anchors_for(window: MainWindow, camera_id: str, source_kind: str, ident: str) -> list[Any]:
    """Build 4+ :class:`CalibrationAnchor` entries from an existing ROI or ``ArenaProp``."""
    from avialsync.core.roi_calibration import CalibrationAnchor

    if source_kind == "roi":
        roi = next((r for r in window.roi_store.for_camera(camera_id) if r.roi_id == ident), None)
        img_size = video_image_size(window, camera_id)
        return _anchors_from_roi(roi, CalibrationAnchor, img_size) if roi is not None else []
    prop = window.props_app.store.get(ident)
    return (
        _anchors_from_arena(window, camera_id, prop, CalibrationAnchor)
        if isinstance(prop, ArenaProp)
        else []
    )


def _anchors_from_roi(
    roi: Any, anchor_cls: Any, image_size: tuple[int, int] = (640, 480)
) -> list[Any]:
    img_span = max(1.0, float(max(image_size[0], image_size[1])))
    scale_phys = 100.0 / img_span
    if hasattr(roi, "corners") and len(roi.corners) >= 4:
        w = max(9.0, float(getattr(roi, "cols", 12) - 1) * 9.0)
        h = max(9.0, float(getattr(roi, "rows", 8) - 1) * 9.0)
        world = ((0.0, 0.0, 0.0), (w, 0.0, 0.0), (w, h, 0.0), (0.0, h, 0.0))
        return [
            anchor_cls(f"a{i + 1}", f"C{i + 1}", (float(px), float(py)), world[i])
            for i, (px, py) in enumerate(roi.corners[:4])
        ]
    if hasattr(roi, "width") and hasattr(roi, "height"):
        x0, y0 = float(roi.x), float(roi.y)
        x1, y1 = float(roi.x + roi.width), float(roi.y + roi.height)
        w_p = round(max(1.0, float(roi.width) * scale_phys), 3)
        h_p = round(max(1.0, float(roi.height) * scale_phys), 3)
        pxs = ((x0, y0), (x1, y0), (x1, y1), (x0, y1))
        wld = ((0.0, 0.0, 0.0), (w_p, 0.0, 0.0), (w_p, h_p, 0.0), (0.0, h_p, 0.0))
        return [anchor_cls(f"a{i + 1}", f"C{i + 1}", pxs[i], wld[i]) for i in range(4)]
    if hasattr(roi, "cx") and hasattr(roi, "radius"):
        cx, cy, r = float(roi.cx), float(roi.cy), float(roi.radius)
        r_p = round(max(1.0, r * scale_phys), 3)
        pxs = ((cx - r, cy), (cx, cy - r), (cx + r, cy), (cx, cy + r))
        wld = ((-r_p, 0.0, 0.0), (0.0, r_p, 0.0), (r_p, 0.0, 0.0), (0.0, -r_p, 0.0))
        return [anchor_cls(f"a{i + 1}", f"R{i + 1}", pxs[i], wld[i]) for i in range(4)]
    verts = getattr(roi, "vertices", ())
    n = len(verts)
    if n < 4:
        return []
    cx_p = sum(float(vx) for vx, _vy in verts) / n
    cy_p = sum(float(vy) for _vx, vy in verts) / n
    return [
        anchor_cls(
            f"a{i + 1}",
            f"V{i + 1}",
            (float(vx), float(vy)),
            (
                round((float(vx) - cx_p) * scale_phys, 3),
                round((float(vy) - cy_p) * scale_phys, 3),
                0.0,
            ),
        )
        for i, (vx, vy) in enumerate(verts)
    ]


def _anchors_from_arena(
    window: MainWindow, camera_id: str, prop: ArenaProp, anchor_cls: Any
) -> list[Any]:
    cam_name = rig_paths.camera_name(camera_id) if camera_id else ""
    clicks = prop._camera_clicks(cam_name)
    plane_pts = prop._plane_anchors_2d()[0]
    if len(clicks) >= 4 and len(plane_pts) >= 4:
        return [
            anchor_cls(
                f"a{i + 1}",
                f"A{i + 1}",
                clicks[i],
                (float(plane_pts[i][0]), float(plane_pts[i][1]), 0.0),
            )
            for i in range(4)
        ]
    model = camera_model_for(window, camera_id)
    if prop.has_3d() and model is not None and len(plane_pts) >= 4:
        valid3 = [p for u, v in plane_pts[:4] if (p := prop.plane_to_3d(u, v, 0.0)) is not None]
        if len(valid3) >= 4:
            proj = model.project(np.asarray(valid3, dtype=np.float64))
            return [
                anchor_cls(
                    f"a{i + 1}",
                    f"A{i + 1}",
                    (float(proj[i, 0]), float(proj[i, 1])),
                    (float(plane_pts[i][0]), float(plane_pts[i][1]), 0.0),
                )
                for i in range(4)
            ]
    return []


def seed_3d_alignment_rows(
    window: MainWindow,
) -> list[tuple[str, float, float, float, float, float, float]]:
    targets = [(0.0, 0.0, 0.0), (100.0, 0.0, 0.0), (0.0, 100.0, 0.0), (100.0, 100.0, 0.0)]
    rows: list[tuple[str, float, float, float, float, float, float]] = []
    for m in window.custom_markers:
        if m.xyz is not None and len(rows) < 6:
            tx, ty, tz = targets[len(rows)] if len(rows) < len(targets) else (0.0, 0.0, 0.0)
            rows.append((m.name, *m.xyz, tx, ty, tz))
    if len(rows) >= 3:
        return rows
    canvas = window.tracking_3d_pane.canvas
    pos = canvas.positions
    for idx, name in enumerate(canvas.point_names):
        if idx < len(pos) and np.all(np.isfinite(pos[idx])) and len(rows) < 6:
            tx, ty, tz = targets[len(rows)] if len(rows) < len(targets) else (0.0, 0.0, 0.0)
            rows.append(
                (name, float(pos[idx, 0]), float(pos[idx, 1]), float(pos[idx, 2]), tx, ty, tz)
            )
    return rows


def fill_3d_seed_table(window: MainWindow, table: Any) -> None:
    from avialsync.ui.roi_calibration_widgets import insert_anchor_row

    table.setRowCount(0)
    for lbl, sx, sy, sz, wx, wy, wz in seed_3d_alignment_rows(window):
        insert_anchor_row(table, lbl, sx, sy, wx, wy, wz, sz=sz)


def read_3d_table_arrays(table: Any) -> tuple[np.ndarray, np.ndarray, list[str]]:
    src, dst, labels = [], [], []
    for row in range(table.rowCount()):
        c = [table.item(row, j) for j in range(min(7, table.columnCount()))]
        if len(c) > 6 and c[6] is not None and c[6].text().strip():
            sz = float(c[6].text().strip())
        elif c[2] is not None and c[2].data(0x0100) is not None:
            sz = float(c[2].data(0x0100))
        else:
            sz = 0.0
        labels.append(c[0].text().strip() if c[0] else f"P{row + 1}")
        src.append([float(c[1].text()), float(c[2].text()), sz])
        dst.append([float(c[3].text()), float(c[4].text()), float(c[5].text())])
    return np.asarray(src, dtype=np.float64), np.asarray(dst, dtype=np.float64), labels


def _collect_box_3d_calibrations(window: MainWindow, pending: Any = None) -> dict[str, Any]:
    found = {
        c: cal
        for c, cal in window.roi_store.all_calibrations().items()
        if cal.fitted_camera is not None
    }
    if pending is not None and getattr(pending, "fitted_camera", None) is not None:
        found[pending.camera_id] = pending
    return found


def can_build_multi_camera_calibration(window: MainWindow, pending: Any = None) -> bool:
    return len(_collect_box_3d_calibrations(window, pending)) >= 2


@dataclasses.dataclass
class _SetMultiCameraCalibrationCommand:
    """Undoable live ``CalibrationState`` and ``calibration.toml`` promotion command."""

    window: Any
    before_state: Any
    after_state: Any
    folder: Path | None = None
    calib_path: Path | None = None
    prev_calibration: Any = None
    after_calibration: Any = None
    had_file: bool = False
    command_id: str = "calibration.multicam_roi"

    @property
    def label(self) -> str:
        return tr("Apply multi-camera 3D calibration")

    def apply(self, _target: Any) -> None:
        self.window._calibration_state = self.after_state
        self.window._refresh_action_availability()
        self.window.video_grid.refresh_point_edits()
        if self.folder is not None and self.calib_path is not None and self.after_calibration:
            cpath, folder, cal = self.calib_path, self.folder, self.after_calibration

            def _write_apply() -> Path:
                folder.mkdir(parents=True, exist_ok=True)
                if cpath.exists():
                    calibration_ref.keep_aside(cpath)
                return write_calibration(cpath, cal)

            self.window.artifact_writes.enqueue(
                cpath,
                label=tr("Saving multi-camera 3D calibration"),
                write=_write_apply,
                success=lambda _p: None,
                failure=lambda err: self.window.notifications.show_warning(
                    tr("Multi-camera calibration file could not be saved."), details=err
                ),
            )

    def revert(self, _target: Any) -> None:
        self.window._calibration_state = self.before_state
        self.window._refresh_action_availability()
        self.window.video_grid.refresh_point_edits()
        if self.folder is None or self.calib_path is None:
            return
        cpath, prev_cal, had = self.calib_path, self.prev_calibration, self.had_file

        def _write_revert() -> Path:
            if prev_cal is not None:
                return write_calibration(cpath, prev_cal)
            if not had:
                with contextlib.suppress(OSError):
                    cpath.unlink(missing_ok=True)
                    companion_path(cpath).unlink(missing_ok=True)
            return cpath

        self.window.artifact_writes.enqueue(
            cpath,
            label=tr("Restoring multi-camera 3D calibration"),
            write=_write_revert,
            success=lambda _p: None,
            failure=lambda _err: None,
        )


def apply_multi_camera_box_calibration(window: MainWindow, pending: Any = None) -> bool:
    """Combine >= 2 ``box_3d_pnp`` fits into a live multi-camera :class:`CalibrationState`."""
    from avialsync.core.commands import BatchCommand, SetROICalibrationCommand
    from avialsync.core.roi_calibration import build_multi_camera_roi_calibration

    by_video = _collect_box_3d_calibrations(window, pending)
    if len(by_video) < 2:
        return False
    combined = build_multi_camera_roi_calibration(
        [_with_short_name(v, c) for v, c in by_video.items()]
    )
    folder = rig_paths.pose3d_dir(window.rig_paths)
    calib_path = (folder / "calibration.toml") if folder is not None else Path("calibration.toml")
    had_file = bool(folder is not None and calib_path.is_file())
    prev_cal = None
    if had_file:
        with contextlib.suppress(Exception):
            prev_cal = read_calibration(calib_path)
    cameras = {
        v: model
        for v in window.video_grid.pane_paths()
        if (model := combined.camera(rig_paths.camera_name(v)) or combined.camera(v)) is not None
    }
    after_state = calibration_controller.CalibrationState(path=calib_path, cameras=cameras)
    state_cmd = _SetMultiCameraCalibrationCommand(
        window,
        window._calibration_state,
        after_state,
        folder,
        calib_path,
        prev_cal,
        combined,
        had_file,
    )
    cmds: list[Any] = []
    if pending is not None and pending.camera_id in by_video:
        before_cal = window.roi_store.calibration_for(pending.camera_id)
        if before_cal != pending:
            cmds.append(
                SetROICalibrationCommand(
                    camera_id=pending.camera_id,
                    before=before_cal,
                    after=pending,
                    label=tr("Set ROI physical calibration"),
                )
            )
    cmds.append(state_cmd)
    top_cmd: Any = (
        cmds[0] if len(cmds) == 1 else BatchCommand(commands=tuple(cmds), label=state_cmd.label)
    )
    window.document.execute(top_cmd, window._mutations)
    window.notifications.show_success(
        tr("Applied multi-camera 3D calibration across {n} cameras.").format(n=len(cameras))
    )
    return True


def _with_short_name(video_path: str, cal: Any) -> Any:
    short = rig_paths.camera_name(video_path) or video_path
    cam = cal.fitted_camera
    if cam is not None and getattr(cam, "name", short) != short:
        cam = dataclasses.replace(cam, name=short)
    return dataclasses.replace(cal, camera_id=short, fitted_camera=cam)


def calibration_preview_overlay(
    window: MainWindow, video_path: str, proposal: Any
) -> PluginFrameOverlay | None:
    """Project physical axes and a 4x4 floor grid onto *video_path* for preview."""
    from avialsync.core.roi_calibration import map_physical_to_pixels

    cal = (
        proposal
        if (proposal is not None and proposal.camera_id == video_path)
        else window.roi_store.calibration_for(video_path)
    )
    if cal is None or cal.mode == "arena_frame_3d" or not cal.anchors:
        return None
    cam_model = camera_model_for(window, video_path)
    world_pts = np.asarray([a.world_xyz for a in cal.anchors], dtype=np.float64)
    span = max(10.0, float(np.max(np.ptp(world_pts[:, :2], axis=0))) * 0.45)
    o = world_pts[0]
    try:
        ax = map_physical_to_pixels(
            cal, np.array([o, o + [span, 0.0, 0.0], o + [0.0, span, 0.0]]), camera_model=cam_model
        )
    except Exception:  # noqa: BLE001
        return None
    vecs = (
        (
            OverlayVector(ax[0, 0], ax[0, 1], ax[1, 0], ax[1, 1], f"+X ({cal.units})", 0),
            OverlayVector(ax[0, 0], ax[0, 1], ax[2, 0], ax[2, 1], f"+Y ({cal.units})", 2),
        )
        if ax.shape == (3, 2) and np.all(np.isfinite(ax))
        else ()
    )
    return PluginFrameOverlay(polylines=_grid_lines(cal, world_pts, cam_model), vectors=vecs)


def _grid_lines(cal: Any, world_pts: np.ndarray, cam_model: Any) -> tuple[OverlayPolyline, ...]:
    from avialsync.core.roi_calibration import map_physical_to_pixels

    if cal.mode not in ("homography_planar", "box_3d_pnp") or len(world_pts) < 4:
        return ()
    x0, y0 = float(np.min(world_pts[:, 0])), float(np.min(world_pts[:, 1]))
    x1, y1 = float(np.max(world_pts[:, 0])), float(np.max(world_pts[:, 1]))
    if x1 - x0 <= 1e-6 or y1 - y0 <= 1e-6:
        return ()
    segs = [np.array([[u, y0, 0.0], [u, y1, 0.0]]) for u in np.linspace(x0, x1, 5)]
    segs.extend(np.array([[x0, v, 0.0], [x1, v, 0.0]]) for v in np.linspace(y0, y1, 5))
    out: list[OverlayPolyline] = []
    for seg in segs:
        px = map_physical_to_pixels(cal, seg, camera_model=cam_model)
        if np.all(np.isfinite(px)):
            out.append(
                OverlayPolyline(
                    ((float(px[0, 0]), float(px[0, 1])), (float(px[1, 0]), float(px[1, 1]))),
                    style="dashed",
                    palette_index=1,
                )
            )
    return tuple(out)
