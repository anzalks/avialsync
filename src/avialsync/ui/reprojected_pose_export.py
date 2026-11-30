"""UI-thread snapshot builders for calibrated 3D-to-2D reprojected pose exports."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

import numpy as np

from avialsync.core import calibration_ref
from avialsync.core.calibration import corrected, read_calibration
from avialsync.core.channel_reader import MappedChannelReader
from avialsync.core.errors import CalibrationError
from avialsync.core.inspection import SourceInspection
from avialsync.core.pose import split_channel
from avialsync.core.reprojected_pose_export import match_3d_to_2d_names, reprojected_copy_path
from avialsync.core.reprojection_selection import summarize_selected_markers
from avialsync.core.sidecar_names import on_disk
from avialsync.core.timeline import TimeMap
from avialsync.engine.export_worker import ReaderReference
from avialsync.engine.reprojected_pose_job import ReprojectedPoseJob
from avialsync.ui.controllers import calibration_controller, rig_paths
from avialsync.ui.controllers.calibration_controller import CalibrationState
from avialsync.ui.export_dialog import REPROJECTED_POSE, ExportItem
from avialsync.ui.i18n import tr

if TYPE_CHECKING:
    from avialsync.ui.main_window import MainWindow

__all__ = [
    "available_3d_markers",
    "calibrated_camera_paths",
    "camera_2d_points",
    "can_export_reprojected_pose",
    "can_pick_reprojection_markers",
    "ensure_reprojection_ready",
    "reprojected_export_items",
    "reprojected_job_for",
]


def can_pick_reprojection_markers(window: MainWindow) -> bool:
    """Return whether 3D markers and camera views are loaded for per-view selection."""
    videos = window.video_grid.pane_paths()
    if not videos or not available_3d_markers(window):
        return False
    state = _quiet_calibration_state(window)
    if state is not None and any(video in state.cameras for video in videos):
        return True
    return len(videos) >= 2 and rig_paths.pose3d_dir(window.rig_paths) is not None


def can_export_reprojected_pose(window: MainWindow) -> bool:
    """Return whether calibrated 3D pose has at least one selected marker to export."""
    videos = window.video_grid.pane_paths()
    pose_ids = _pose_3d_ids(window)
    if not videos or not pose_ids:
        return False
    state = _quiet_calibration_state(window)
    if state is not None and any(video in state.cameras for video in videos):
        return any(
            bool(_selected_triplets_for(window, pose_id, video)[0])
            for pose_id in pose_ids
            for video in videos
            if video in state.cameras
        )
    if len(videos) < 2 or rig_paths.pose3d_dir(window.rig_paths) is None:
        return False
    return any(
        bool(window.reprojection_selection.selected_for(video, tuple(_triplets_for(window, pid))))
        for pid in pose_ids
        for video in videos
    )


def available_3d_markers(window: MainWindow) -> list[str]:
    """Return ordered 3D marker names across active 3D pose sources and custom markers."""
    seen: dict[str, None] = {}
    for pose_id in _pose_3d_ids(window):
        for name in _triplets_for(window, pose_id):
            seen.setdefault(name, None)
    for name in window.tracking_3d_pane.canvas.point_names:
        seen.setdefault(name, None)
    for marker in window.custom_markers:
        if marker.xyz is not None and marker.name:
            seen.setdefault(marker.name, None)
    return list(seen)


def calibrated_camera_paths(window: MainWindow) -> list[str]:
    """Return loaded camera paths covered by the active or discoverable calibration."""
    state = _quiet_calibration_state(window)
    if state is None:
        return []
    return [video for video in window.video_grid.pane_paths() if video in state.cameras]


def camera_2d_points(window: MainWindow, video: str) -> tuple[str | None, tuple[str, ...]]:
    """Return ``(pose_2d_filename, 2d_point_names)`` from in-memory metadata (zero disk I/O)."""
    pose_2d = rig_paths.pose_2d_file(window.rig_paths, video)
    if pose_2d is None:
        return None, ()
    key = str(pose_2d)
    schema = window._pose_schemas.get(key)
    if schema is None:
        ins = window._inspections.get(key)
        schema = ins.pose if isinstance(ins, SourceInspection) else None
    if schema is not None:
        return on_disk(pose_2d).name, tuple(pt.name for pt in schema.points_with("x", "y"))
    overlay_pts = window._overlay_sources.get(video, {}).get(key, {}).get("points")
    if isinstance(overlay_pts, dict) and overlay_pts:
        return on_disk(pose_2d).name, tuple(str(name) for name in overlay_pts)
    return on_disk(pose_2d).name, ()


def ensure_reprojection_ready(
    window: MainWindow,
    *,
    has_manual_changes: bool,
    proceed: Callable[[], None],
) -> bool:
    """Acquire calibration when Export Changes was invoked solely for 3D reprojections."""
    if has_manual_changes:
        return False
    state = _quiet_calibration_state(window)
    if state is not None and any(v in state.cameras for v in window.video_grid.pane_paths()):
        return False
    if not can_export_reprojected_pose(window):
        return False
    calibration_controller.acquire_calibration(window, proceed, lambda: None)
    return True


def reprojected_export_items(window: MainWindow, *, has_manual_changes: bool) -> list[ExportItem]:
    """List one ``*_reprojected.csv`` export row per calibrated camera with selected markers."""
    state = _quiet_calibration_state(window)
    if state is None or not state.cameras:
        return []
    pose_ids = _pose_3d_ids(window)
    items: list[ExportItem] = []
    for pose_id in pose_ids:
        all_triplets = _triplets_for(window, pose_id)
        if not all_triplets:
            continue
        suffix = f" ({Path(pose_id).name})" if len(pose_ids) > 1 else ""
        for video in window.video_grid.pane_paths():
            if video not in state.cameras:
                continue
            selected_triplets, total_count = _selected_triplets_for(window, pose_id, video)
            if not selected_triplets:
                continue
            items.append(
                _item_for_camera(
                    window,
                    pose_id,
                    video,
                    suffix,
                    selected_names=tuple(selected_triplets),
                    total_count=total_count,
                    selected=not has_manual_changes,
                )
            )
    return items


def _item_for_camera(
    window: MainWindow,
    pose_id: str,
    video: str,
    suffix: str,
    *,
    selected_names: tuple[str, ...],
    total_count: int,
    selected: bool,
) -> ExportItem:
    pose_2d = rig_paths.pose_2d_file(window.rig_paths, video)
    subset = summarize_selected_markers(selected_names, total_count)
    if pose_2d is not None:
        disk_source = on_disk(pose_2d)
        target = reprojected_copy_path(disk_source)
        label = disk_source.name
        if subset is not None:
            detail = tr(
                "A copy of {file} replacing x/y for {k}/{total} selected marker(s) ({names}) "
                "with calibrated 3D-to-2D projections; other columns, scorer, and likelihood "
                "stay untouched."
            ).format(
                file=disk_source.name,
                k=len(selected_names),
                total=total_count,
                names=subset,
            )
        else:
            detail = tr(
                "A copy of {file} with matched x/y columns replaced by calibrated "
                "3D-to-2D projections; header, scorer, and likelihood stay untouched."
            ).format(file=disk_source.name)
    else:
        disk_video = on_disk(video)
        target = reprojected_copy_path(disk_video)
        label = disk_video.name
        if subset is not None:
            detail = tr(
                "Calibrated 3D-to-2D projected coordinates for {k}/{total} selected "
                "marker(s) ({names}) on {video}'s frame grid."
            ).format(
                k=len(selected_names),
                total=total_count,
                names=subset,
                video=disk_video.name,
            )
        else:
            detail = tr(
                "Calibrated 3D-to-2D projected pose coordinates on {video}'s frame grid."
            ).format(video=disk_video.name)
    return ExportItem(
        kind=REPROJECTED_POSE,
        title=tr("Reprojected 2D pose — {source}").format(source=f"{label}{suffix}"),
        detail=detail,
        target=target,
        source_id=pose_id,
        video=video,
        selected=selected,
    )


def reprojected_job_for(window: MainWindow, item: ExportItem) -> ReprojectedPoseJob | None:
    """Snapshot currently selected readers, calibration, and frame grid for worker execution."""
    state = _quiet_calibration_state(window)
    camera = state.cameras.get(item.video) if state is not None else None
    triplets, _total = _selected_triplets_for(window, item.source_id, item.video)
    if state is None or camera is None or not triplets:
        return None
    axes = {
        name: (
            ReaderReference.from_reader(rx),
            ReaderReference.from_reader(ry),
            ReaderReference.from_reader(rz),
        )
        for name, (rx, ry, rz) in triplets.items()
    }
    pose_2d = rig_paths.pose_2d_file(window.rig_paths, item.video)
    disk_2d = on_disk(pose_2d) if pose_2d is not None else None
    template_2d = disk_2d if disk_2d is not None and disk_2d.is_file() else None
    raw_times = window._video_frame_times.get(item.video)
    frame_times = (
        np.asarray(raw_times, dtype=np.float64).copy()
        if raw_times is not None and len(raw_times) > 0
        else None
    )
    tmap = window.video_grid.time_map_for(item.video)
    if tmap is not None:
        video_time_map = tmap.copy()
    elif item.video in window._video_time_mappings:
        offset, drift = window._video_time_mappings[item.video]
        video_time_map = TimeMap(offset=offset, drift_ms_per_hour=drift)
    else:
        video_time_map = TimeMap()
    all_labels = _point_labels_for(window, item.source_id)
    point_labels = (
        {name: all_labels[name] for name in triplets if name in all_labels}
        if all_labels is not None
        else None
    )
    session = Path(window.session_runtime.path) if window.session_runtime.path else None
    return ReprojectedPoseJob(
        target=item.target,
        video=on_disk(item.video),
        camera=camera,
        pose_3d_source=on_disk(item.source_id),
        calibration_path=state.path,
        axes=axes,
        video_time_map=video_time_map,
        template_2d=template_2d,
        frame_times=frame_times,
        point_labels=point_labels,
        session=session,
    )


def _selected_triplets_for(
    window: MainWindow, source_id: str, video: str
) -> tuple[dict[str, tuple[MappedChannelReader, MappedChannelReader, MappedChannelReader]], int]:
    """Return ``(selected_triplets, total_available_for_camera)`` honoring live selection."""
    all_triplets = _triplets_for(window, source_id)
    if not all_triplets:
        return {}, 0
    _pose_file, names_2d = camera_2d_points(window, video)
    if names_2d:
        matched_3d = set(match_3d_to_2d_names(tuple(all_triplets), names_2d).values())
        relevant = {name: trip for name, trip in all_triplets.items() if name in matched_3d}
    else:
        relevant = all_triplets
    selected = {
        name: trip
        for name, trip in relevant.items()
        if window.reprojection_selection.allows(video, name)
    }
    return selected, len(relevant)


def _pose_3d_ids(window: MainWindow) -> list[str]:
    return [
        source_id
        for source_id in sorted(window._pose_3d_sources)
        if window._tracking_visibility.get(source_id, {}).get("overlay", True)
    ]


def _triplets_for(
    window: MainWindow, source_id: str
) -> dict[str, tuple[MappedChannelReader, MappedChannelReader, MappedChannelReader]]:
    readers = window._pose_3d_sources.get(source_id, [])
    by_channel = {r.channel_id: r for r in readers if isinstance(r, MappedChannelReader)}
    inspection = window._inspections.get(source_id)
    pose = inspection.pose if isinstance(inspection, SourceInspection) else None
    triplets: dict[str, tuple[MappedChannelReader, MappedChannelReader, MappedChannelReader]] = {}
    if pose is not None:
        for point in pose.points_with("x", "y", "z"):
            cx, cy, cz = point.channel("x"), point.channel("y"), point.channel("z")
            if cx in by_channel and cy in by_channel and cz in by_channel:
                triplets[point.name] = (by_channel[cx], by_channel[cy], by_channel[cz])
        if triplets:
            return triplets
    grouped: dict[str, dict[str, MappedChannelReader]] = {}
    for channel_id, reader in by_channel.items():
        split = split_channel(channel_id)
        if split is not None:
            grouped.setdefault(split[0], {})[split[1]] = reader
    for name, axes in grouped.items():
        if set(axes) == {"x", "y", "z"}:
            triplets[name] = (axes["x"], axes["y"], axes["z"])
    return triplets


def _point_labels_for(window: MainWindow, source_id: str) -> dict[str, tuple[str, str]] | None:
    inspection = window._inspections.get(source_id)
    pose = inspection.pose if isinstance(inspection, SourceInspection) else None
    if pose is None or not pose.multi_animal:
        return None
    return {
        point.name: (point.individual, point.bodypart) for point in pose.points_with("x", "y", "z")
    }


def _quiet_calibration_state(window: MainWindow) -> CalibrationState | None:
    calibration_controller.calibration_quietly(window)
    if window._calibration_state is not None:
        return window._calibration_state
    videos = window.video_grid.pane_paths()
    folder = rig_paths.pose3d_dir(window.rig_paths) if videos else None
    link = calibration_ref.locate(folder) if folder is not None else None
    if link is None or not link.calibration.is_file():
        return None
    try:
        hints = window.session_runtime.camera_corrections
        cal = corrected(
            read_calibration(link.calibration),
            [(h.camera, h.correction) for h in hints],
        )
    except CalibrationError:
        return None
    names = calibration_ref.camera_names(cal, list(videos), link.sources)
    cameras = {
        video: model for video, name in names.items() if (model := cal.camera(name)) is not None
    }
    return CalibrationState(path=link.calibration, cameras=cameras) if cameras else None
