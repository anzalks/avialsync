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
from avialsync.ui import ethogram_bar
from avialsync.ui.annotations import Marker
from avialsync.ui.i18n import tr
from avialsync.ui.mutation_target import marker_record

if TYPE_CHECKING:
    from avialsync.ui.main_window import MainWindow

__all__ = [
    "apply_proposed_markers_batch",
    "bound_task_to_preview_window",
    "build_optical_prop_task",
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
) -> tuple[np.ndarray, dict[str, np.ndarray], str, tuple[Path, ...]] | None:
    """Snapshot 3D or 2D pose trajectories in master seconds."""
    for src_id, readers in window._pose_3d_sources.items():
        by_part: dict[str, dict[str, Any]] = {}
        for r in readers:
            sp = split_channel(r.channel_id)
            if sp is not None and sp[1] in ("x", "y", "z"):
                by_part.setdefault(sp[0], {})[sp[1]] = r
        complete = {p: ax for p, ax in by_part.items() if set(ax) == {"x", "y", "z"}}
        if not complete:
            continue
        first_r = next(iter(complete.values()))["x"]
        raw_t = np.asarray(first_r.mapped_columns()[0], dtype=np.float64)
        times_s = np.asarray([first_r.time_map.to_master(float(t)) for t in raw_t])
        parts = {
            p: np.column_stack(
                [np.asarray(ax[a].mapped_columns()[1], dtype=np.float64) for a in ("x", "y", "z")]
            )
            for p, ax in complete.items()
        }
        return times_s, parts, "", (Path(src_id),)

    for cam_path, sources in window._overlay_sources.items():
        for src_id, entry in sources.items():
            pts_map = entry.get("points") or {}
            if not pts_map:
                continue
            rx0, _ry0 = next(iter(pts_map.values()))
            raw_t2 = np.asarray(rx0.mapped_columns()[0], dtype=np.float64)
            times_2d = np.asarray([rx0.time_map.to_master(float(t)) for t in raw_t2])
            parts_2d = {
                name: np.column_stack(
                    [
                        np.asarray(rx.mapped_columns()[1], dtype=np.float64),
                        np.asarray(ry.mapped_columns()[1], dtype=np.float64),
                    ]
                )
                for name, (rx, ry) in pts_map.items()
            }
            return times_2d, parts_2d, cam_path, (Path(src_id),)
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

    fps = float(window._video_fps.get(camera_path, 30.0) or 30.0)
    tmap = window.video_grid.time_map_for(camera_path)
    src_t = float(tmap.to_source(now)) if tmap is not None else now
    f0 = max(0, int(round(max(0.0, src_t) * fps)))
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
    window: MainWindow,
    prop: Any,
    camera_path: str,
    stride: int,
) -> tuple[OpticalPropTask | None, str]:
    """Construct an :class:`OpticalPropTask` or return ``(None, error_message)``."""
    from avialsync.core.physical_props import BallProp, BeltProp
    from avialsync.core.timeline import TimeMap
    from avialsync.core.wheel import Wheel
    from avialsync.ui import prop_context
    from avialsync.ui.controllers import rig_paths

    media = Path(window.video_grid.media_path_for(camera_path))
    cam_name = rig_paths.camera_name(camera_path)
    tmap = window.video_grid.time_map_for(camera_path) or TimeMap()
    model = prop_context.camera_for(prop, camera_path, window)
    out_dir = rig_paths.pose3d_dir(window.rig_paths) or media.parent
    if isinstance(prop, Wheel):
        if model is None:
            return None, tr("Optical wheel tracking needs a calibrated camera.")
        return (
            OpticalWheelTask(
                prop,
                cam_name,
                model,
                media,
                time_map=tmap,
                step=stride,
                output_csv=out_dir / f"{prop.name}_optical_wheel.csv",
            ),
            "",
        )
    if isinstance(prop, BeltProp):
        return (
            OpticalBeltTask(
                prop,
                cam_name,
                model,
                media,
                time_map=tmap,
                step=stride,
                output_csv=out_dir / f"{prop.name}_optical_belt.csv",
            ),
            "",
        )
    if isinstance(prop, BallProp):
        if model is None:
            return None, tr("Optical ball tracking needs a calibrated camera.")
        return (
            OpticalBallTask(
                prop,
                model,
                cam_name,
                media,
                time_map=tmap,
                step=stride,
                output_csv=out_dir / f"{prop.name}_optical_ball.csv",
            ),
            "",
        )
    return None, tr("Optical kinematics apply to wheel, belt, or ball props.")
