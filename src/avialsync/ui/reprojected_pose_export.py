"""UI-thread snapshot builders for calibrated 3D-to-2D reprojected pose exports."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from pathlib import Path
from typing import TYPE_CHECKING
from weakref import WeakKeyDictionary

import numpy as np

from avialsync.core import calibration_ref, custom_markers
from avialsync.core.calibration import corrected, read_calibration
from avialsync.core.channel_reader import MappedChannelReader
from avialsync.core.errors import CalibrationError
from avialsync.core.inspection import SourceInspection
from avialsync.core.pose import split_channel
from avialsync.core.prop_tracking_selection import sanitize_feature_token
from avialsync.core.reprojected_pose_export import (
    REPROJECTED_SUFFIX,
    match_3d_to_2d_names,
    reprojected_copy_path,
)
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

_CUSTOM_SOURCE_FALLBACK = "custom_markers_3d.csv"
_Triplet = tuple[MappedChannelReader, MappedChannelReader, MappedChannelReader]
_QUIET_FALLBACK_CACHE: WeakKeyDictionary[
    MainWindow, tuple[tuple[object, ...], CalibrationState | None]
] = WeakKeyDictionary()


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
    if not videos:
        return False
    pose_ids = _pose_3d_ids(window)
    if not pose_ids:
        return False
    primary = pose_ids[0]
    state = _quiet_calibration_state(window)
    if state is not None and any(video in state.cameras for video in videos):
        return any(
            bool(_selected_markers_for(window, pid, video, include_custom=pid == primary)[2])
            for pid in pose_ids
            for video in videos
            if video in state.cameras
        )
    if len(videos) < 2 or rig_paths.pose3d_dir(window.rig_paths) is None:
        return False
    return any(
        bool(
            window.reprojection_selection.selected_for(
                video, _source_marker_names(window, pid, include_custom=pid == primary)
            )
        )
        for pid in pose_ids
        for video in videos
    )


def available_3d_markers(window: MainWindow) -> list[str]:
    """Return ordered 3D marker names across 3D pose sources, loose XYZ, and custom markers."""
    seen: dict[str, None] = {}
    for pose_id in _pose_3d_ids(window):
        for name in _triplets_for(window, pose_id):
            seen.setdefault(name, None)
    for name in window.tracking_3d_pane.canvas.point_names:
        seen.setdefault(name, None)
    for name in _custom_markers_by_name(window):
        seen.setdefault(name, None)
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
    if not pose_ids:
        return []
    primary_id = pose_ids[0]
    slugs = _source_slug_map(pose_ids)
    items: list[ExportItem] = []
    for pose_id in pose_ids:
        inc_custom = pose_id == primary_id
        if not _source_marker_names(window, pose_id, include_custom=inc_custom):
            continue
        suffix = f" ({Path(pose_id).name})" if len(pose_ids) > 1 else ""
        for video in window.video_grid.pane_paths():
            if video not in state.cameras:
                continue
            _trip, _cust, selected_names, total_count = _selected_markers_for(
                window, pose_id, video, include_custom=inc_custom
            )
            if not selected_names:
                continue
            items.append(
                _item_for_camera(
                    window,
                    pose_id,
                    video,
                    suffix,
                    source_slug=slugs[pose_id],
                    selected_names=selected_names,
                    total_count=total_count,
                    selected=not has_manual_changes,
                )
            )
    return items


def _source_slug_map(pose_ids: Sequence[str]) -> dict[str, str]:
    if len(pose_ids) <= 1:
        return {pid: "" for pid in pose_ids}
    assigned: dict[str, str] = {}
    used: set[str] = set()
    for idx, pid in enumerate(pose_ids):
        slug = sanitize_feature_token(on_disk(pid).stem, f"pose{idx + 1}")
        if slug in used:
            parent_tok = sanitize_feature_token(Path(pid).parent.name, "")
            slug = f"{parent_tok}_{slug}" if parent_tok else f"{slug}_{idx + 1}"
        while slug in used:
            slug = f"{slug}_{idx + 1}"
        used.add(slug)
        assigned[pid] = slug
    return assigned


def _item_for_camera(
    window: MainWindow,
    pose_id: str,
    video: str,
    suffix: str,
    *,
    source_slug: str,
    selected_names: tuple[str, ...],
    total_count: int,
    selected: bool,
) -> ExportItem:
    pose_2d = rig_paths.pose_2d_file(window.rig_paths, video)
    subset = summarize_selected_markers(selected_names, total_count)
    base = on_disk(pose_2d) if pose_2d is not None else on_disk(video)
    target = (
        base.with_name(f"{base.stem}_{source_slug}{REPROJECTED_SUFFIX}")
        if source_slug
        else reprojected_copy_path(base)
    )
    detail = (
        _copy_detail(base.name, len(selected_names), total_count, subset)
        if pose_2d is not None
        else _standalone_detail(base.name, len(selected_names), total_count, subset)
    )
    return ExportItem(
        kind=REPROJECTED_POSE,
        title=tr("Reprojected 2D pose — {source}").format(source=f"{base.name}{suffix}"),
        detail=detail,
        target=target,
        source_id=pose_id,
        video=video,
        selected=selected,
    )


def _copy_detail(file_name: str, count: int, total: int, subset: str | None) -> str:
    if subset is not None:
        return tr(
            "A copy of {file} replacing x/y for {k}/{total} selected marker(s) ({names}) "
            "with calibrated 3D-to-2D projections; other columns, scorer, and likelihood "
            "stay untouched."
        ).format(file=file_name, k=count, total=total, names=subset)
    return tr(
        "A copy of {file} with matched x/y columns replaced by calibrated "
        "3D-to-2D projections; header, scorer, and likelihood stay untouched."
    ).format(file=file_name)


def _standalone_detail(video_name: str, count: int, total: int, subset: str | None) -> str:
    if subset is not None:
        return tr(
            "Calibrated 3D-to-2D projected coordinates for {k}/{total} selected "
            "marker(s) ({names}) on {video}'s frame grid."
        ).format(k=count, total=total, names=subset, video=video_name)
    return tr("Calibrated 3D-to-2D projected pose coordinates on {video}'s frame grid.").format(
        video=video_name
    )


def reprojected_job_for(window: MainWindow, item: ExportItem) -> ReprojectedPoseJob | None:
    """Snapshot currently selected readers, calibration, and frame grid for worker execution."""
    state = _quiet_calibration_state(window)
    camera = state.cameras.get(item.video) if state is not None else None
    pose_ids = _pose_3d_ids(window)
    inc_custom = bool(pose_ids and item.source_id == pose_ids[0])
    triplets, custom_sel, selected_names, _total = _selected_markers_for(
        window, item.source_id, item.video, include_custom=inc_custom
    )
    if state is None or camera is None or not selected_names:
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
    all_labels = _point_labels_for(window, item.source_id)
    point_labels = (
        {name: all_labels[name] for name in selected_names if name in all_labels}
        if all_labels is not None and set(selected_names) <= set(all_labels)
        else None
    )
    return ReprojectedPoseJob(
        target=item.target,
        video=on_disk(item.video),
        camera=camera,
        pose_3d_source=on_disk(item.source_id),
        calibration_path=state.path,
        axes=axes,
        video_time_map=_video_time_map_for(window, item.video),
        template_2d=template_2d,
        frame_times=frame_times,
        point_labels=point_labels,
        session=Path(window.session_runtime.path) if window.session_runtime.path else None,
        custom_markers=custom_sel,
    )


def _video_time_map_for(window: MainWindow, video: str) -> TimeMap:
    tmap = window.video_grid.time_map_for(video)
    if tmap is not None:
        return tmap.copy()
    if video in window._video_time_mappings:
        offset, drift = window._video_time_mappings[video]
        return TimeMap(offset=offset, drift_ms_per_hour=drift)
    return TimeMap()


def _source_marker_names(
    window: MainWindow, source_id: str, *, include_custom: bool
) -> tuple[str, ...]:
    triplets = _triplets_for(window, source_id)
    custom = _custom_markers_by_name(window) if include_custom else {}
    return tuple(dict.fromkeys((*triplets, *custom)))


def _selected_markers_for(
    window: MainWindow, source_id: str, video: str, *, include_custom: bool
) -> tuple[
    dict[str, _Triplet],
    dict[str, dict[int, tuple[float, float, float]]],
    tuple[str, ...],
    int,
]:
    triplets = _triplets_for(window, source_id)
    raw_custom = _custom_markers_by_name(window) if include_custom else {}
    custom = {name: frames for name, frames in raw_custom.items() if name not in triplets}
    all_names = list(dict.fromkeys((*triplets, *custom)))
    if not all_names:
        return {}, {}, (), 0
    _pose_file, names_2d = camera_2d_points(window, video)
    if names_2d:
        matched_3d = set(match_3d_to_2d_names(tuple(all_names), names_2d).values())
        relevant = [name for name in all_names if name in matched_3d]
    else:
        relevant = all_names
    selected_names = tuple(
        name for name in relevant if window.reprojection_selection.allows(video, name)
    )
    sel_triplets = {name: triplets[name] for name in selected_names if name in triplets}
    sel_custom = {name: custom[name] for name in selected_names if name in custom}
    return sel_triplets, sel_custom, selected_names, len(relevant)


def _pose_3d_ids(window: MainWindow) -> list[str]:
    ids = [
        source_id
        for source_id in sorted(window._pose_3d_sources)
        if window._tracking_visibility.get(source_id, {}).get("overlay", True)
    ]
    for loose_id in sorted(_loose_3d_sources(window)):
        if loose_id not in ids:
            ids.append(loose_id)
    if not ids and _custom_markers_by_name(window):
        folder = rig_paths.pose3d_dir(window.rig_paths)
        marker_path = (
            folder / f"pose{custom_markers.MARKER_SUFFIX}"
            if folder is not None
            else Path(_CUSTOM_SOURCE_FALLBACK)
        )
        ids.append(str(marker_path))
    return ids


def _custom_markers_by_name(window: MainWindow) -> dict[str, dict[int, tuple[float, float, float]]]:
    by_name: dict[str, dict[int, tuple[float, float, float]]] = {}
    for marker in window.custom_markers:
        if marker.xyz is not None and marker.name:
            x, y, z = marker.xyz
            by_name.setdefault(marker.name, {})[int(marker.frame)] = (float(x), float(y), float(z))
    return by_name


def _group_xyz_channels(by_channel: dict[str, MappedChannelReader]) -> dict[str, _Triplet]:
    grouped: dict[str, dict[str, MappedChannelReader]] = {}
    for channel_id, reader in by_channel.items():
        split = split_channel(channel_id)
        if split is not None:
            grouped.setdefault(split[0], {})[split[1]] = reader
    return {
        name: (axes["x"], axes["y"], axes["z"])
        for name, axes in grouped.items()
        if {"x", "y", "z"} <= set(axes)
    }


def _loose_3d_sources(window: MainWindow) -> dict[str, dict[str, _Triplet]]:
    by_source: dict[str, dict[str, MappedChannelReader]] = {}
    checked_by_source: dict[str, set[str] | None] = {}
    for reader in window._plotted_readers:
        if not isinstance(reader, MappedChannelReader) or not reader.source_id:
            continue
        if reader.source_id in window._tracking_visibility:
            continue
        if split_channel(reader.channel_id) is None:
            continue
        sid = reader.source_id
        if sid not in checked_by_source:
            card = window.sidebar.sensor_widget(sid)
            checked_by_source[sid] = set(card.checked_channels()) if card is not None else None
        checked = checked_by_source[sid]
        if checked is not None and reader.channel_id not in checked:
            continue
        by_source.setdefault(sid, {})[reader.channel_id] = reader
    return {
        sid: triplets
        for sid, by_ch in by_source.items()
        if (triplets := _group_xyz_channels(by_ch))
    }


def _triplets_for(window: MainWindow, source_id: str) -> dict[str, _Triplet]:
    if source_id not in window._pose_3d_sources:
        return _loose_3d_sources(window).get(source_id, {})
    readers = window._pose_3d_sources.get(source_id, [])
    card = window.sidebar.sensor_widget(source_id)
    checked = set(card.checked_channels()) if card is not None else None
    by_channel = {
        r.channel_id: r
        for r in readers
        if isinstance(r, MappedChannelReader) and (checked is None or r.channel_id in checked)
    }
    inspection = window._inspections.get(source_id)
    pose = inspection.pose if isinstance(inspection, SourceInspection) else None
    if pose is not None:
        triplets = {
            pt.name: (
                by_channel[pt.channel("x")],
                by_channel[pt.channel("y")],
                by_channel[pt.channel("z")],
            )
            for pt in pose.points_with("x", "y", "z")
            if {pt.channel("x"), pt.channel("y"), pt.channel("z")} <= set(by_channel)
        }
        if triplets:
            return triplets
    return _group_xyz_channels(by_channel)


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
    videos = tuple(window.video_grid.pane_paths())
    folder = rig_paths.pose3d_dir(window.rig_paths) if videos else None
    cache_key = (
        window.session_runtime.generation,
        videos,
        str(folder) if folder is not None else "",
        tuple((h.camera, h.correction) for h in window.session_runtime.camera_corrections),
    )
    cached = _QUIET_FALLBACK_CACHE.get(window)
    if cached is not None and cached[0] == cache_key:
        return cached[1]
    state = _probe_fallback_calibration(window, videos, folder)
    _QUIET_FALLBACK_CACHE[window] = (cache_key, state)
    return state


def _probe_fallback_calibration(
    window: MainWindow, videos: tuple[str, ...], folder: Path | None
) -> CalibrationState | None:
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
