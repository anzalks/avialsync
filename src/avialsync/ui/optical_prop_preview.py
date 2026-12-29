"""Pose-trajectory sampling, 5-second preview helpers, and batch marker apply (Phase B)."""

from __future__ import annotations

import dataclasses
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np

from avialsync.core.analyzer_api import PropMotionProposal
from avialsync.core.commands import AddMarkerCommand, BatchCommand
from avialsync.core.optical_prop_kinematics import (
    OpticalBallResult,
    OpticalBeltResult,
    OpticalWheelResult,
)
from avialsync.core.pose import split_channel
from avialsync.core.rois import rasterize_roi
from avialsync.core.timeline import TimeMap
from avialsync.core.video_timing import frame_index_at
from avialsync.core.visual_operant_detectors import OperantDetectionResult
from avialsync.engine.optical_prop_worker import (
    OperantDetectionTask,
    OpticalBallTask,
    OpticalBeltTask,
    OpticalPropJobResult,
    OpticalPropTask,
    OpticalWheelTask,
    PropInteractionTask,
)
from avialsync.ui import ethogram_bar, prop_context, roi_calibration_helpers
from avialsync.ui.annotations import Marker
from avialsync.ui.controllers import rig_paths
from avialsync.ui.i18n import tr
from avialsync.ui.mutation_target import marker_record
from avialsync.ui.optical_prop_staging import (
    articulated_templates_for,
    operant_background_mask,
    read_edited_2d_pose,
    read_edited_3d_pose,
    stage_optical_csv,
)

if TYPE_CHECKING:
    from avialsync.ui.main_window import MainWindow

__all__ = [
    "apply_proposed_markers_batch",
    "bound_task_to_preview_window",
    "build_interaction_task",
    "build_operant_task",
    "build_optical_prop_task",
    "candidate_operant_rois",
    "collect_pose_trajectories",
    "format_preview_outcome",
    "optical_proposal_for",
    "video_shape_hw",
]


def video_shape_hw(window: MainWindow, camera_path: str) -> tuple[int, int]:
    """Return ``(height, width)`` in pixels for *camera_path*."""
    paths = window.video_grid.pane_paths()
    if camera_path in paths:
        idx = paths.index(camera_path)
        if idx < len(window.video_grid.panes):
            size = window.video_grid.panes[idx].video_size
            if size is not None and size[0] > 0 and size[1] > 0:
                return (int(size[1]), int(size[0]))
    return (480, 640)


def collect_pose_trajectories(
    window: MainWindow,
    source_id: str = "",
) -> tuple[np.ndarray, dict[str, np.ndarray], str, tuple[Path, ...]] | None:
    """Snapshot 3D or 2D pose trajectories in master seconds with active edits applied."""
    for src_id, readers in window._pose_3d_sources.items():
        if source_id and src_id != source_id:
            continue
        by_part: dict[str, dict[str, Any]] = {}
        for r in readers:
            sp = split_channel(r.channel_id)
            if sp is not None and sp[1] in ("x", "y", "z"):
                by_part.setdefault(sp[0], {})[sp[1]] = r
        complete = {p: ax for p, ax in by_part.items() if set(ax) == {"x", "y", "z"}}
        if not complete:
            continue
        times_s, parts = read_edited_3d_pose(window, src_id, complete)
        return times_s, parts, "", (Path(src_id),)

    for cam_path, sources in window._overlay_sources.items():
        for src_id, entry in sources.items():
            if source_id and src_id != source_id:
                continue
            pts_map = entry.get("points") or {}
            if not pts_map:
                continue
            times_2d, parts_2d = read_edited_2d_pose(window, src_id, pts_map)
            return times_2d, parts_2d, cam_path, (Path(src_id),)
    if source_id:
        return collect_pose_trajectories(window, "")
    return None


def optical_proposal_for(outcome: OpticalPropJobResult) -> PropMotionProposal | None:
    """Convert an optical prop tracking result into a Rule 8 review proposal."""
    res = outcome.result
    if isinstance(res, OpticalWheelResult):
        return PropMotionProposal(
            prop_name=outcome.prop_name,
            kind="wheel",
            summary=tr(
                "{obs} spoke alignments, {chk} direction checks extracted from video."
            ).format(obs=len(res.proposed_observations), chk=len(res.proposed_checks)),
            wheel_observations=res.proposed_observations,
            wheel_checks=res.proposed_checks,
            derived_csv_path=outcome.csv_path,
        )
    if isinstance(res, OpticalBeltResult):
        return PropMotionProposal(
            prop_name=outcome.prop_name,
            kind="belt",
            summary=tr("{count} optical belt keyframes extracted from video.").format(
                count=len(res.proposed_frames)
            ),
            belt_visual_frames=res.proposed_frames,
            derived_csv_path=outcome.csv_path,
        )
    if isinstance(res, OpticalBallResult):
        return PropMotionProposal(
            prop_name=outcome.prop_name,
            kind="ball",
            summary=tr("3-DOF optical sphere orientation tracked across {n} frames.").format(
                n=len(res.times_s)
            ),
            derived_csv_path=outcome.csv_path,
        )
    return None


def apply_proposed_markers_batch(
    window: MainWindow, markers: tuple[tuple[float, float, str], ...]
) -> None:
    """Add all proposed bout range markers as one undoable ``BatchCommand`` with camera frames."""
    if not markers:
        return
    base_idx = len(window.annotation_store.markers)
    base_color = window.annotation_store._color_idx
    cmds: list[AddMarkerCommand] = []
    for offset, (raw_t0, raw_t1, raw_lbl) in enumerate(markers):
        t0, t1 = (float(raw_t0), float(raw_t1))
        if t0 > t1:
            t0, t1 = t1, t0
        lbl = str(raw_lbl)
        idx = base_idx + offset
        vfs = ethogram_bar.frames_at(window, t0) if window.video_grid.panes else []
        full_marker = Marker(
            t_start=t0,
            t_end=t1,
            label=lbl,
            color_index=base_color + offset,
            video_frames=vfs,
        )
        window._mutations.retain_removed(full_marker)
        cmds.append(AddMarkerCommand(marker_record(full_marker, idx)))
    window.annotation_store._color_idx = base_color + len(cmds)
    batch = BatchCommand(
        commands=tuple(cmds),
        label=tr("Add {count} proposed bout markers").format(count=len(cmds)),
    )
    window.document.execute(batch, window._mutations)


def bound_task_to_preview_window(
    window: MainWindow,
    task: OpticalPropTask,
    camera_path: str,
    duration_s: float = 5.0,
) -> OpticalPropTask:
    """Restrict *task* to a 5-second preview span around ``clock.state.t`` without CSV writes."""
    now = float(window.clock.state.t)
    if isinstance(task, PropInteractionTask):
        mask = (task.times_s >= now) & (task.times_s <= now + duration_s)
        if int(np.count_nonzero(mask)) < 4:
            n_keep = min(len(task.times_s), 150)
            sl = slice(0, n_keep)
            sub_t = task.times_s[sl]
            sub_parts = {k: v[sl] for k, v in task.bodyparts.items()}
        else:
            sub_t = task.times_s[mask]
            sub_parts = {k: v[mask] for k, v in task.bodyparts.items()}
        return dataclasses.replace(task, times_s=sub_t, bodyparts=sub_parts, output_csv=None)

    tmap = window.video_grid.time_map_for(camera_path)
    src_t = max(0.0, float(tmap.to_source(now)) if tmap is not None else now)
    raw_ft = window._video_frame_times.get(camera_path)
    if raw_ft is not None and len(raw_ft) > 0:
        ft = np.asarray(raw_ft, dtype=np.float64)
        f0 = max(0, int(frame_index_at(ft, src_t)))
        f1 = max(f0 + 15, int(frame_index_at(ft, src_t + duration_s)) + 1)
    else:
        fps = float(window._video_fps.get(camera_path, 30.0) or 30.0)
        f0 = max(0, int(round(src_t * fps)))
        f1 = f0 + max(15, int(round(duration_s * fps)))
    if isinstance(task, (OpticalWheelTask, OpticalBeltTask, OpticalBallTask, OperantDetectionTask)):
        return dataclasses.replace(task, start_frame=f0, stop_frame=f1, output_csv=None)
    return task


def format_preview_outcome(outcome: OpticalPropJobResult) -> str:
    """Summarize a 5-second dry-run preview result without importing files."""
    proposal = optical_proposal_for(outcome)
    if proposal is not None:
        return tr("Preview (5 s): {summary}").format(summary=proposal.summary)
    res = outcome.result
    if isinstance(res, OperantDetectionResult):
        return tr("Preview (5 s): detected {events} event(s) across {frames} frames.").format(
            events=len(res.event_times_s), frames=len(res.times_s)
        )
    return tr("Preview (5 s): {n} interaction/slip bout(s) detected.").format(
        n=len(outcome.proposed_markers)
    )


def build_optical_prop_task(
    window: MainWindow, prop: Any, camera_path: str, stride: int
) -> tuple[OpticalPropTask | None, str]:
    """Construct an :class:`OpticalPropTask` or return ``(None, error_message)``."""
    from avialsync.core.physical_props import BallProp, BeltProp
    from avialsync.core.wheel import Wheel

    media = Path(window.video_grid.media_path_for(camera_path))
    cam_name = rig_paths.camera_name(camera_path)
    tmap = window.video_grid.time_map_for(camera_path) or TimeMap()
    model = prop_context.camera_for(prop, camera_path, window)
    out_dir = rig_paths.pose3d_dir(window.rig_paths) or media.parent
    if isinstance(prop, Wheel):
        if model is None:
            return None, tr("Optical wheel tracking needs a calibrated camera.")
        csv_p = stage_optical_csv(out_dir / f"{prop.name}_optical_wheel.csv", sources=(media,))
        return (
            OpticalWheelTask(
                prop, cam_name, model, media, time_map=tmap, step=stride, output_csv=csv_p
            ),
            "",
        )
    if isinstance(prop, BeltProp):
        csv_p = stage_optical_csv(out_dir / f"{prop.name}_optical_belt.csv", sources=(media,))
        return (
            OpticalBeltTask(
                prop, cam_name, model, media, time_map=tmap, step=stride, output_csv=csv_p
            ),
            "",
        )
    if isinstance(prop, BallProp):
        csv_p = stage_optical_csv(out_dir / f"{prop.name}_optical_ball.csv", sources=(media,))
        return (
            OpticalBallTask(
                prop,
                model,
                cam_name,
                media,
                time_map=tmap,
                step=stride,
                output_csv=csv_p,
            ),
            "",
        )
    return None, tr("Optical kinematics apply to wheel, belt, or ball props.")


def candidate_operant_rois(window: Any, camera_path: str) -> list[Any]:
    """Return Operant ROIs first, followed by non-exclusion Arena/Zone ROIs."""
    rois = list(window.roi_store.for_camera(camera_path))
    operant = [r for r in rois if getattr(r, "role", "") == "operant"]
    others = [r for r in rois if getattr(r, "role", "") not in ("operant", "exclusion")]
    return operant + others


def build_operant_task(
    window: MainWindow,
    camera_path: str,
    detector: str,
    mode: str,
    controls: Any,
    *,
    roi_id: str = "",
) -> tuple[OperantDetectionTask | None, str]:
    """Build an :class:`OperantDetectionTask` for the selected ROI and detector mode."""
    if not camera_path:
        return None, tr("Open a camera video first.")
    operant_rois = candidate_operant_rois(window, camera_path)
    if not operant_rois:
        return None, tr("Add an Operant or Arena ROI on this camera in Edit → Arena ROIs & Masks…")
    chosen_id = roi_id or (str(controls.roi_combo.currentData() or "") if controls else "")
    roi_obj = next((r for r in operant_rois if r.roi_id == chosen_id), operant_rois[0])
    shape_hw = video_shape_hw(window, camera_path)
    mask = rasterize_roi(roi_obj, shape_hw)
    bg_mask = operant_background_mask(window, camera_path, roi_obj, shape_hw, mask)
    c_tmpl, o_tmpl = (None, None)
    if detector == "articulated":
        c_tmpl, o_tmpl = articulated_templates_for(
            window,
            camera_path,
            mask,
            controls.closed_template if controls is not None else None,
            controls.open_template if controls is not None else None,
        )
    media = Path(window.video_grid.media_path_for(camera_path))
    tmap = window.video_grid.time_map_for(camera_path) or TimeMap()
    slug = (
        "".join(ch if ch.isalnum() else "_" for ch in roi_obj.label.lower()).strip("_") or "operant"
    )
    debounce = int(controls.min_pulse_spin.value()) if controls is not None else 2
    stride = int(controls.frame_step_spin.value()) if controls is not None else 1
    return (
        OperantDetectionTask(
            roi_mask=mask,
            detector=detector,
            mode=mode,
            bg_mask=bg_mask,
            min_pulse_frames=debounce,
            closed_template=c_tmpl,
            open_template=o_tmpl,
            channel_prefix=slug,
            camera_id=camera_path,
            video_path=media,
            time_map=tmap,
            step=stride,
            output_csv=media.parent / f"{media.stem}_{slug}_operant_ttl.csv",
        ),
        "",
    )


def build_interaction_task(
    window: MainWindow, prop_name: str, controls: Any, *, pose_source_id: str = ""
) -> tuple[PropInteractionTask | None, str]:
    """Build a :class:`PropInteractionTask` using the chosen pose source and active edits."""
    prop = window.props_app.store.get(prop_name)
    if prop is None:
        return None, tr("Select a saved physical prop first.")
    chosen_pose = pose_source_id or (
        str(controls.pose_combo.currentData() or "") if controls is not None else ""
    )
    sampled = collect_pose_trajectories(window, source_id=chosen_pose)
    if sampled is None:
        return None, tr("Import a 3D or 2D pose tracking source first.")
    times_s, bodyparts, cam_path, src_paths = sampled
    cam_model = (
        roi_calibration_helpers.camera_model_for(window, cam_path)
        or prop_context.camera_for(prop, cam_path, window)
        if cam_path
        else None
    )
    out_dir = rig_paths.pose3d_dir(window.rig_paths) or (
        src_paths[0].parent if src_paths else Path.cwd()
    )
    thresh = float(controls.slip_threshold_spin.value()) if controls is not None else 5.0
    return (
        PropInteractionTask(
            prop=prop,
            times_s=times_s,
            bodyparts=bodyparts,
            camera_model=cam_model,
            slip_drop_threshold=thresh,
            output_csv=out_dir / f"{prop.name}_interactions.csv",
            provenance_sources=src_paths,
        ),
        "",
    )
