"""Live pyramid plot wiring and 2D/3D physical animal body-form visualization (D-266)."""

from __future__ import annotations

import inspect
import math
import uuid
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np
from PySide6.QtCore import QObject, QThread, QTimer, Signal, Slot

from avialsync.core import cache_store
from avialsync.core.analyzer_api import OverlayPolyline, OverlayVector, PluginFrameOverlay
from avialsync.core.cache import SOURCES_DIR, cache_root
from avialsync.core.channel_reader import ChannelKey
from avialsync.core.pose import split_channel
from avialsync.core.prop_tracking_selection import sanitize_feature_token
from avialsync.ui import roi_calibration_helpers
from avialsync.ui.i18n import tr
from avialsync.ui.job_manager import on_ui_thread

if TYPE_CHECKING:
    from avialsync.ui.main_window import MainWindow

__all__ = [
    "PHYSICAL_POSE_DERIVED_PREFIX",
    "cleanup_physical_pose_channels",
    "install_physical_pose_auto_refresh",
    "physical_form_2d_overlays",
    "physical_form_3d_wireframe",
    "plot_physical_pose_channels",
    "schedule_physical_pose_refresh",
    "show_physical_form_live",
]

PHYSICAL_POSE_DERIVED_PREFIX = "physical_pose:"


def cleanup_physical_pose_channels(window: MainWindow, source_id: str | None = None) -> None:
    """Remove plotted derived physical-pose channels and their cache entries."""
    from avialsync.ui.physical_pose_export_ui import physical_pose_state

    state = physical_pose_state(window)
    dirs: list[Path] = []
    if source_id is None:
        dirs.extend(state.derived_cache_dirs.values())
        state.derived_cache_dirs.clear()
        exact_sid = None
    else:
        if (prev := state.derived_cache_dirs.pop(source_id, None)) is not None:
            dirs.append(prev)
        exact_sid = f"{PHYSICAL_POSE_DERIVED_PREFIX}{source_id}"
    for row in list(window.plot_pane.channels):
        sid = row.reader.source_id
        match = (
            sid.startswith(PHYSICAL_POSE_DERIVED_PREFIX) if exact_sid is None else sid == exact_sid
        )
        if match and row.reader.cache_dir not in dirs:
            dirs.append(row.reader.cache_dir)
    for cdir in dict.fromkeys(dirs):
        window.plot_pane.remove_channels(cdir)
        cache_store.remove_entries([cache_store.CacheEntry(cdir, "")])


def plot_physical_pose_channels(window: MainWindow, source_id: str, *, quiet: bool = False) -> bool:
    """Run ``DerivedPhysicalPoseWorker`` via ``_run_job`` and mount traces in ``PlotPane``."""
    from avialsync.engine.physical_pose_job import DerivedPhysicalPoseWorker
    from avialsync.ui.physical_pose_export_ui import build_physical_pose_job, physical_pose_state

    job = build_physical_pose_job(window, source_id)
    if job is None:
        return False
    slug = sanitize_feature_token(Path(source_id).stem, "pose")
    sid = f"{PHYSICAL_POSE_DERIVED_PREFIX}{source_id}"
    cdir = cache_root() / SOURCES_DIR / f"physical-pose-{slug}-{uuid.uuid4().hex[:12]}"
    worker = _construct_derived_worker(DerivedPhysicalPoseWorker, sid, cdir, job)
    generation = window.session_runtime.generation

    def _on_done(*args: Any) -> None:
        if generation != window.session_runtime.generation:
            return
        out_sid, out_dir, channels, units = _unpack_derived_finished(sid, cdir, args)
        kinematic_chs = [c for c in channels if split_channel(str(c)) is None] or list(channels)
        cleanup_physical_pose_channels(window, source_id)
        physical_pose_state(window).derived_cache_dirs[source_id] = Path(out_dir)
        window.plot_pane.load_channels(Path(out_dir), kinematic_chs, 0.0, 0.0, source_id=out_sid)
        scoped: dict[ChannelKey | str, str] = {
            ChannelKey(out_sid, str(ch)): str(u) for ch, u in units.items() if u
        }
        if scoped:
            window._channel_units.update(
                {k: u for k, u in scoped.items() if isinstance(k, ChannelKey)}
            )
            window.plot_pane.set_channel_units(scoped)
        window._recompute_bounds()
        dlg = getattr(window.roi_tool, "physical_pose_dialog", None)
        if dlg is not None:
            dlg.refresh()
        if not quiet:
            window.notifications.show_success(
                tr("Plotted {n} physical form & kinematic channel(s).").format(n=len(kinematic_chs))
            )

    def _on_err(msg: str) -> None:
        if generation == window.session_runtime.generation:
            window.notifications.show_error(
                tr("Could not plot physical form & kinematics"), details=msg
            )

    def _wire(thread: QThread) -> None:
        worker.finished.connect(on_ui_thread(_on_done, window))
        worker.error.connect(on_ui_thread(_on_err, window))
        worker.finished.connect(thread.quit)
        worker.error.connect(thread.quit)

    window._run_job(worker, label=tr("Computing physical form & kinematics"), configure=_wire)
    return True


def _construct_derived_worker(cls: Any, sid: str, cdir: Path, job: Any) -> Any:
    params = list(inspect.signature(cls.__init__).parameters)[1:]
    if len(params) >= 3 and params[0] == "source_id":
        return cls(sid, cdir, job)
    if len(params) == 1:
        return cls(job)
    kwargs: dict[str, Any] = {}
    if "source_id" in params:
        kwargs["source_id"] = sid
    if "cache_dir" in params:
        kwargs["cache_dir"] = cdir
    return cls(job, **kwargs)


def _unpack_derived_finished(
    default_sid: str, default_cdir: Path, args: tuple[Any, ...]
) -> tuple[str, str, list[str], dict[str, str]]:
    if len(args) == 4:
        return str(args[0]), str(args[1]), list(args[2]), dict(args[3])
    if len(args) == 3:
        return default_sid, str(args[0]), list(args[1]), dict(args[2])
    payload = args[0]
    return (
        str(getattr(payload, "source_id", default_sid)),
        str(getattr(payload, "cache_dir", default_cdir)),
        list(getattr(payload, "channels", ())),
        dict(getattr(payload, "units", {})),
    )


class _PhysicalFormEvalWorker(QObject):
    """Evaluate :class:`PhysicalMappedPoseResult` off-thread for 2D/3D form overlays."""

    finished = Signal(object)
    error = Signal(str)

    def __init__(self, job: Any) -> None:
        super().__init__()
        self._job = job

    @Slot()
    def run(self) -> None:
        from avialsync.engine.physical_pose_job import evaluate_physical_pose_job

        try:
            res = evaluate_physical_pose_job(self._job)
        except Exception as exc:  # noqa: BLE001
            self.error.emit(str(exc))
        else:
            self.finished.emit(res)


def show_physical_form_live(window: MainWindow, source_id: str) -> bool:
    """Compute physical animal body form off-thread and display in 3D & 2D video."""
    from avialsync.ui.physical_pose_export_ui import (
        available_pose_sources,
        build_physical_pose_job,
        physical_pose_state,
    )

    job = build_physical_pose_job(window, source_id)
    if job is None:
        return False
    meta = next((row for row in available_pose_sources(window) if row[0] == source_id), None)
    cam = meta[2] if meta is not None else ""
    worker = _PhysicalFormEvalWorker(job)
    generation = window.session_runtime.generation

    def _done(result: Any) -> None:
        if generation != window.session_runtime.generation:
            return
        st = physical_pose_state(window)
        st.active_source_id, st.live_result = source_id, result
        st.live_calibration, st.live_arena, st.live_camera_id = job.calibration, job.arena, cam
        if not window.overlay_state.is_visible("tracking.physical_form"):
            window._on_overlay_toggled("tracking.physical_form", True)
        window._update_tracking_pane_visibility()
        window.tracking_3d_pane.canvas.set_cursor(window.clock.state.t)
        window.tracking_3d_pane.canvas.fit_current_pose()
        window.tracking_3d_pane.fit_button.setEnabled(
            window.tracking_3d_pane.canvas.scene_available
        )
        window.video_grid.refresh_point_edits()

    def _err(msg: str) -> None:
        if generation == window.session_runtime.generation:
            window.notifications.show_error(
                tr("Could not build 3D/2D physical animal form"), details=msg
            )

    def _wire(thread: QThread) -> None:
        worker.finished.connect(on_ui_thread(_done, window))
        worker.error.connect(on_ui_thread(_err, window))
        worker.finished.connect(thread.quit)
        worker.error.connect(thread.quit)

    window._run_job(worker, label=tr("Evaluating physical animal body form"), configure=_wire)
    return True


def _sample_row_at(times_s: np.ndarray, t_master: float) -> int | None:
    if (
        len(times_s) == 0
        or t_master < float(times_s[0]) - 0.15
        or t_master > float(times_s[-1]) + 0.15
    ):
        return None
    return max(
        0, min(int(np.searchsorted(times_s, t_master + 1e-6, side="right")) - 1, len(times_s) - 1)
    )


def physical_form_2d_overlays(
    window: MainWindow, video_path: str, t_master: float
) -> Sequence[PluginFrameOverlay]:
    """Return 2D body-ellipse envelope, heading vector, and any calibration preview."""
    from avialsync.ui.physical_pose_export_ui import physical_pose_state

    overlays: list[PluginFrameOverlay] = []
    if (preview := window.roi_tool.calibration_preview_overlay(video_path)) is not None:
        overlays.append(preview)
    st = physical_pose_state(window)
    if st.live_result is None or (row := _sample_row_at(st.live_result.times_s, t_master)) is None:
        return tuple(overlays)
    calib = window.roi_store.calibration_for(video_path) or st.live_calibration
    cam_model = roi_calibration_helpers.camera_model_for(window, video_path)
    if st.live_camera_id and video_path != st.live_camera_id and cam_model is None:
        return tuple(overlays)
    wires = st.live_result.form_wireframe_2d(row, calib=calib, camera_model=cam_model)
    polylines = tuple(
        OverlayPolyline(
            points=tuple((float(p[0]), float(p[1])) for p in pts),
            closed=False,
            palette_index=4 if is_solid else 5,
            style="solid" if is_solid else "dashed",
        )
        for pts, is_solid in wires
        if len(pts) >= 2 and all(math.isfinite(p[0]) and math.isfinite(p[1]) for p in pts)
    )
    vectors = _heading_vector_2d(st.live_result, row, calib, cam_model)
    if polylines or vectors:
        overlays.append(PluginFrameOverlay(polylines=polylines, vectors=vectors))
    return tuple(overlays)


def _heading_vector_2d(res: Any, row: int, calib: Any, cam_model: Any) -> tuple[OverlayVector, ...]:
    from avialsync.core.roi_calibration import map_physical_to_pixels

    fc = res.form_channels
    if calib is None or "heading_arena_deg" not in fc or "center_of_mass_x" not in fc:
        return ()
    hdg, cx, cy = (
        float(fc["heading_arena_deg"][row]),
        float(fc["center_of_mass_x"][row]),
        float(fc["center_of_mass_y"][row]),
    )
    cz = float(fc.get("center_of_mass_z", np.zeros(len(res.times_s)))[row])
    blen = float(fc.get("body_length", np.full(len(res.times_s), 20.0))[row])
    if not all(math.isfinite(v) for v in (hdg, cx, cy, cz)):
        return ()
    step = max(5.0, (blen if math.isfinite(blen) and blen > 0 else 20.0) * 0.55)
    rad = math.radians(hdg)
    try:
        px = map_physical_to_pixels(
            calib,
            np.array([[cx, cy, cz], [cx + step * math.cos(rad), cy + step * math.sin(rad), cz]]),
            camera_model=cam_model,
        )
    except Exception:  # noqa: BLE001
        return ()
    if px.shape == (2, 2) and np.all(np.isfinite(px)):
        return (
            OverlayVector(
                float(px[0, 0]), float(px[0, 1]), float(px[1, 0]), float(px[1, 1]), palette_index=4
            ),
        )
    return ()


def physical_form_3d_wireframe(
    window: MainWindow, t_master: float
) -> list[tuple[tuple[tuple[float, float, float], ...], bool]]:
    """Return ``[(polyline_3d, is_solid), ...]`` for ``Tracking3DCanvas`` at *t_master*."""
    from avialsync.ui.physical_pose_export_ui import physical_pose_state

    st = physical_pose_state(window)
    if st.live_result is None or (row := _sample_row_at(st.live_result.times_s, t_master)) is None:
        return []
    lines = [
        (tuple((float(p[0]), float(p[1]), float(p[2])) for p in pts), bool(is_solid))
        for pts, is_solid in st.live_result.form_wireframe_3d(row)
        if len(pts) >= 2
    ]
    if (
        st.live_calibration is not None
        and len(st.live_calibration.anchors) >= 3
        and st.live_arena is None
    ):
        floor = [a.world_xyz for a in st.live_calibration.anchors if abs(a.world_xyz[2]) <= 1e-6]
        if len(floor) >= 3:
            lines.append(((*floor, floor[0]), False))
    return lines


def _plotted_physical_pose_sources(window: MainWindow) -> set[str]:
    from avialsync.ui.physical_pose_export_ui import physical_pose_state

    sources = set(physical_pose_state(window).derived_cache_dirs)
    if hasattr(window, "plot_pane"):
        for row in window.plot_pane.channels:
            if row.reader.source_id.startswith(PHYSICAL_POSE_DERIVED_PREFIX):
                sources.add(row.reader.source_id.removeprefix(PHYSICAL_POSE_DERIVED_PREFIX))
    return sources


def schedule_physical_pose_refresh(window: MainWindow, source_id: str | None = None) -> None:
    """Coalesce quiet recomputation of plotted physical-pose traces and live 2D/3D form."""
    from avialsync.ui.physical_pose_export_ui import physical_pose_state

    st = physical_pose_state(window)
    plotted = _plotted_physical_pose_sources(window)
    live_sid = st.active_source_id if st.live_result is not None else ""
    targets = {
        s
        for s in (plotted | ({live_sid} if live_sid else set()))
        if s and (source_id is None or s == source_id)
    }
    if not targets:
        return
    pending: set[str] | None = window.__dict__.get("_pending_phys_pose_refresh")
    if pending is None:
        pending = set()
        window.__dict__["_pending_phys_pose_refresh"] = pending
    was_empty = not pending
    pending.update(targets)
    if not was_empty:
        return

    def _flush() -> None:
        sids = sorted(pending)
        pending.clear()
        now_plotted = _plotted_physical_pose_sources(window)
        for sid in sids:
            if sid in now_plotted:
                plot_physical_pose_channels(window, sid, quiet=True)
            if st.live_result is not None and st.active_source_id == sid:
                show_physical_form_live(window, sid)

    QTimer.singleShot(0, window, _flush)


def install_physical_pose_auto_refresh(window: MainWindow) -> None:
    """Subscribe physical-pose traces/overlays to Fix Tracker and Fix Identities mutations."""
    if window.__dict__.get("_phys_pose_observers_installed"):
        return
    window.__dict__["_phys_pose_observers_installed"] = True
    pe_obs = getattr(getattr(window, "point_edits", None), "observe", None)
    if callable(pe_obs):
        pe_obs(lambda sid=None: schedule_physical_pose_refresh(window, sid))
    sw_obs = getattr(getattr(window, "identity_swaps", None), "observe", None)
    if callable(sw_obs):
        sw_obs(lambda sid=None: schedule_physical_pose_refresh(window, sid))
