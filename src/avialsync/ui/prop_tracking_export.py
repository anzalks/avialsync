"""UI-thread snapshot builders and live derived-channel plotting for physical props."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

import numpy as np
from PySide6.QtCore import QThread

from avialsync.core.cache import cache_root
from avialsync.core.calibration import CameraModel
from avialsync.core.channel_reader import ChannelKey, MappedChannelReader
from avialsync.core.inspection import SourceInspection
from avialsync.core.physical_props import BallProp, BeltProp, PhysicalProp
from avialsync.core.prop_tracking_export import prop_2d_csv_path, prop_3d_csv_path
from avialsync.core.prop_tracking_selection import (
    PropFeatureSpec,
    derived_specs_for_prop,
    prop_features_for,
    sanitize_feature_token,
)
from avialsync.core.reprojection_selection import summarize_selected_markers
from avialsync.core.sidecar_names import on_disk
from avialsync.core.timeline import TimeMap
from avialsync.core.wheel import Wheel
from avialsync.engine.export_worker import ReaderReference
from avialsync.engine.prop_tracking_job import DerivedPropChannelsWorker, PropTrackingJob
from avialsync.ui import prop_context
from avialsync.ui.batch_import_dialog import _disambiguated_video_names
from avialsync.ui.controllers import rig_paths
from avialsync.ui.export_dialog import PROP_TRACKING_2D, PROP_TRACKING_3D, ExportItem
from avialsync.ui.i18n import tr
from avialsync.ui.job_manager import on_ui_thread
from avialsync.ui.reprojected_pose_export import _quiet_calibration_state

if TYPE_CHECKING:
    from avialsync.ui.main_window import MainWindow

__all__ = [
    "available_prop_targets",
    "can_export_prop_tracking",
    "can_pick_prop_features",
    "plot_derived_prop_channels",
    "prop_camera_map",
    "prop_export_items",
    "prop_features_for_window",
    "prop_job_for",
    "resolve_3d_prop_job",
]


def can_pick_prop_features(window: MainWindow) -> bool:
    """Return whether at least one accepted prop and a frame clock are loaded."""
    if len(window.props_app.store) == 0:
        return False
    return bool(window._pose_3d_sources) or bool(window.video_grid.pane_paths())


def can_export_prop_tracking(window: MainWindow) -> bool:
    """Return whether at least one prop has selected 3D/2D tracking output ready."""
    return bool(prop_export_items(window, has_manual_changes=False))


def prop_features_for_window(window: MainWindow, prop: PhysicalProp) -> tuple[PropFeatureSpec, ...]:
    """Return all 3D landmark specs for *prop* using its resolved camera models."""
    return prop_features_for(prop, _cameras_3d_for(window, prop))


def prop_camera_map(window: MainWindow, prop: PhysicalProp) -> dict[str, CameraModel | None]:
    """Return ``{video_path: camera_model_or_None}`` for loaded views that project *prop*."""
    videos = list(window.video_grid.pane_paths())
    if not videos:
        return {}
    if isinstance(prop, BeltProp) and prop.side_view is not None and prop.rollers is not None:
        return {
            video: None for video in videos if rig_paths.camera_name(video) == prop.side_view.camera
        }
    models_by_name = _cameras_3d_for(window, prop)
    state = _quiet_calibration_state(window)
    out: dict[str, CameraModel | None] = {}
    for video in videos:
        direct = prop_context.camera_for(prop, video)
        if direct is not None:
            out[video] = direct
            continue
        cam_name = rig_paths.camera_name(video)
        if cam_name in models_by_name:
            out[video] = models_by_name[cam_name]
        elif state is not None and video in state.cameras:
            out[video] = state.cameras[video]
    return out


def available_prop_targets(window: MainWindow, prop: PhysicalProp) -> list[str]:
    """Return ordered target IDs ``['3d', *camera_video_paths]`` available for *prop*."""
    if not window._pose_3d_sources and not window.video_grid.pane_paths():
        return []
    return ["3d", *prop_camera_map(window, prop)]


def prop_export_items(window: MainWindow, *, has_manual_changes: bool) -> list[ExportItem]:
    """Build 3D and per-camera 2D prop CSV export items honoring live selections."""
    if not can_pick_prop_features(window):
        return []
    videos = list(window.video_grid.pane_paths())
    short_names = _disambiguated_video_names(videos)
    items: list[ExportItem] = []
    for prop in window.props_app.store:
        items.extend(_items_for_prop(window, prop, short_names, selected=not has_manual_changes))
    return items


def _items_for_prop(
    window: MainWindow,
    prop: PhysicalProp,
    short_names: dict[str, str],
    *,
    selected: bool,
) -> list[ExportItem]:
    specs = prop_features_for_window(window, prop)
    all_fids = tuple(s.feature_id for s in specs)
    targets = available_prop_targets(window, prop)
    if not targets:
        return []
    store = window.prop_tracking_selection
    chosen_fids = store.selected_features(prop.name, all_fids)
    chosen_targets = set(store.selected_targets(prop.name, targets))
    inc_derived = store.include_derived(prop.name)
    derived_specs = derived_specs_for_prop(prop) if inc_derived else ()

    out: list[ExportItem] = []
    if "3d" in chosen_targets and (chosen_fids or derived_specs):
        dnames = tuple(cid for cid, _lbl, _u in derived_specs)
        out.append(
            _build_3d_item(window, prop, chosen_fids, len(all_fids), dnames, selected=selected)
        )
    cam_map = prop_camera_map(window, prop)
    if chosen_fids:
        for video in cam_map:
            if video in chosen_targets:
                lbl = short_names.get(video, Path(video).name)
                out.append(
                    _build_2d_item(
                        window, prop, video, lbl, chosen_fids, len(all_fids), selected=selected
                    )
                )
    return out


def _build_3d_item(
    window: MainWindow,
    prop: PhysicalProp,
    chosen_fids: tuple[str, ...],
    total_fids: int,
    derived_names: tuple[str, ...],
    *,
    selected: bool,
) -> ExportItem:
    target = prop_3d_csv_path(_default_3d_folder(window), prop.name)
    subset = summarize_selected_markers(chosen_fids, total_fids)
    feat_desc = (
        tr("{k}/{total} selected 3D feature(s) ({names})").format(
            k=len(chosen_fids), total=total_fids, names=subset
        )
        if subset is not None
        else tr("{n} 3D feature(s)").format(n=len(chosen_fids))
    )
    if derived_names:
        detail = tr(
            "{features} plus {d} derived kinematic channel(s) ({dnames}), frame-matched "
            "and ready to open as 3D Tracking (EKS)."
        ).format(features=feat_desc, d=len(derived_names), dnames=", ".join(derived_names))
    else:
        detail = tr("{features}, frame-matched and ready to open as 3D Tracking (EKS).").format(
            features=feat_desc
        )
    return ExportItem(
        kind=PROP_TRACKING_3D,
        title=tr("3D prop tracking — {prop}").format(prop=prop.name),
        detail=detail,
        target=target,
        source_id=prop.name,
        selected=selected,
    )


def _build_2d_item(
    window: MainWindow,
    prop: PhysicalProp,
    video: str,
    cam_label: str,
    chosen_fids: tuple[str, ...],
    total_fids: int,
    *,
    selected: bool,
) -> ExportItem:
    pose_2d = rig_paths.pose_2d_file(window.rig_paths, video)
    target = prop_2d_csv_path(pose_2d if pose_2d is not None else video, prop.name)
    subset = summarize_selected_markers(chosen_fids, total_fids)
    if subset is not None:
        detail = tr(
            "Projected 2D coordinates for {k}/{total} selected feature(s) ({names}) of '{prop}' "
            "on {cam}'s exact frame grid (DeepLabCut 3-row CSV)."
        ).format(k=len(chosen_fids), total=total_fids, names=subset, prop=prop.name, cam=cam_label)
    else:
        detail = tr(
            "Projected 2D coordinates for all {n} feature(s) of '{prop}' on {cam}'s exact "
            "frame grid (DeepLabCut 3-row CSV)."
        ).format(n=len(chosen_fids), prop=prop.name, cam=cam_label)
    return ExportItem(
        kind=PROP_TRACKING_2D,
        title=tr("2D prop tracking — {prop} ({cam})").format(prop=prop.name, cam=cam_label),
        detail=detail,
        target=target,
        source_id=prop.name,
        video=video,
        selected=selected,
    )


def prop_job_for(window: MainWindow, item: ExportItem) -> PropTrackingJob | None:
    """Snapshot live prop geometry, sensor readers, and frame clock for *item*."""
    prop = window.props_app.store.get(item.source_id)
    if prop is None:
        return None
    specs = prop_features_for_window(window, prop)
    all_fids = tuple(s.feature_id for s in specs)
    selected_fids = window.prop_tracking_selection.selected_features(prop.name, all_fids)
    inc_derived = window.prop_tracking_selection.include_derived(prop.name)
    if item.kind == PROP_TRACKING_3D:
        if not selected_fids and not (inc_derived and derived_specs_for_prop(prop)):
            return None
        return resolve_3d_prop_job(
            window,
            prop,
            target=item.target,
            selected_features=selected_fids,
            include_derived=inc_derived,
        )
    if item.kind == PROP_TRACKING_2D:
        if not selected_fids:
            return None
        return _resolve_2d_prop_job(window, prop, item.video, item.target, selected_fids)
    return None


def resolve_3d_prop_job(
    window: MainWindow,
    prop: PhysicalProp,
    *,
    target: Path,
    selected_features: tuple[str, ...],
    include_derived: bool,
) -> PropTrackingJob | None:
    """Build a 3D :class:`PropTrackingJob` anchored to 3D pose or reference camera."""
    pose_clock, pose_fps, pose_epoch, pose_src = _pose_3d_clock(window)
    ref_video = _reference_video_for_prop(window, prop)
    if pose_clock is None and ref_video is None:
        return None
    v_path, frame_times, v_tmap = _video_timing_snapshot(window, ref_video)
    scalar_ref, quat_refs, ref_master_t, sensor_src = _sensor_bindings(window, prop)
    prov = tuple(p for p in (pose_src, v_path, sensor_src) if p is not None)
    session = Path(window.session_runtime.path) if window.session_runtime.path else None
    return PropTrackingJob(
        target=target,
        prop=prop,
        selected_features=selected_features,
        include_derived=include_derived,
        export_2d=False,
        cameras_3d=_cameras_3d_for(window, prop),
        video=v_path,
        video_time_map=v_tmap,
        frame_times=frame_times,
        pose_3d_clock=pose_clock,
        pose_3d_fps=pose_fps,
        pose_3d_start_epoch=pose_epoch,
        scalar_channel=scalar_ref,
        quaternion_channels=quat_refs,
        reference_master_time=ref_master_t,
        provenance_sources=prov,
        session=session,
    )


def _resolve_2d_prop_job(
    window: MainWindow,
    prop: PhysicalProp,
    video: str,
    target: Path,
    selected_features: tuple[str, ...],
) -> PropTrackingJob | None:
    cam_map = prop_camera_map(window, prop)
    if video not in cam_map:
        return None
    v_path, frame_times, v_tmap = _video_timing_snapshot(window, video)
    if v_path is None and frame_times is None:
        return None
    pose_2d = rig_paths.pose_2d_file(window.rig_paths, video)
    disk_2d = on_disk(pose_2d) if pose_2d is not None else None
    template_2d = disk_2d if disk_2d is not None and disk_2d.is_file() else None
    scalar_ref, quat_refs, ref_master_t, sensor_src = _sensor_bindings(window, prop)
    prov = tuple(p for p in (v_path, template_2d, sensor_src) if p is not None)
    session = Path(window.session_runtime.path) if window.session_runtime.path else None
    return PropTrackingJob(
        target=target,
        prop=prop,
        selected_features=selected_features,
        include_derived=False,
        export_2d=True,
        camera=cam_map[video],
        camera_name=rig_paths.camera_name(video),
        cameras_3d=_cameras_3d_for(window, prop),
        video=v_path,
        video_time_map=v_tmap,
        frame_times=frame_times,
        template_2d=template_2d,
        scalar_channel=scalar_ref,
        quaternion_channels=quat_refs,
        reference_master_time=ref_master_t,
        provenance_sources=prov,
        session=session,
    )


def plot_derived_prop_channels(window: MainWindow, prop_name: str) -> bool:
    """Compute and plot *prop_name*'s derived kinematic channels via a background worker."""
    prop = window.props_app.store.get(prop_name)
    if prop is None or not derived_specs_for_prop(prop):
        window.notifications.show_warning(tr("This prop has no motion-derived channels to plot."))
        return False
    job = resolve_3d_prop_job(
        window,
        prop,
        target=Path("."),
        selected_features=(),
        include_derived=True,
    )
    if job is None:
        window.notifications.show_warning(
            tr("Load a camera video or 3D tracking source to time derived prop channels.")
        )
        return False
    slug = sanitize_feature_token(prop.name, "prop")
    cache_dir = cache_root() / "derived_props" / slug
    source_id = f"prop_derived:{slug}"
    worker = DerivedPropChannelsWorker(source_id, cache_dir, job)

    def _on_done(sid: str, cdir: str, channels: list, units: dict) -> None:
        cpath = Path(cdir)
        window.plot_pane.remove_channels(cpath)
        window.plot_pane.load_channels(cpath, list(channels), 0.0, 0.0, source_id=sid)
        scoped: dict[ChannelKey | str, str] = {
            ChannelKey(sid, str(ch)): str(u) for ch, u in units.items() if u
        }
        if scoped:
            window._channel_units.update(
                {k: u for k, u in scoped.items() if isinstance(k, ChannelKey)}
            )
            window.plot_pane.set_channel_units(scoped)
        window._recompute_bounds()
        window.notifications.show_success(
            tr("Plotted {n} derived channel(s) for '{name}'.").format(
                n=len(channels), name=prop.name
            )
        )

    def _on_err(msg: str) -> None:
        window.notifications.show_error(tr("Could not compute derived prop channels"), details=msg)

    def _wire(thread: QThread) -> None:
        worker.finished.connect(on_ui_thread(_on_done, window))
        worker.error.connect(on_ui_thread(_on_err, window))
        worker.finished.connect(thread.quit)
        worker.error.connect(thread.quit)

    window._run_job(worker, label=tr("Computing derived prop channels"), configure=_wire)
    return True


def _cameras_3d_for(window: MainWindow, prop: PhysicalProp) -> dict[str, CameraModel]:
    models = prop_context.models(window, prop)
    if models:
        return models
    state = _quiet_calibration_state(window)
    if state is None:
        return {}
    return {rig_paths.camera_name(v): m for v, m in state.cameras.items()}


def _default_3d_folder(window: MainWindow) -> Path:
    pose3d = rig_paths.pose3d_dir(window.rig_paths)
    if pose3d is not None:
        return pose3d
    if window._pose_3d_sources:
        return on_disk(next(iter(sorted(window._pose_3d_sources)))).parent
    videos = window.video_grid.pane_paths()
    if videos:
        return on_disk(videos[0]).parent
    if window.session_runtime.path:
        return Path(window.session_runtime.path).parent
    return Path.home()


def _pose_3d_clock(
    window: MainWindow,
) -> tuple[ReaderReference | None, float, float, Path | None]:
    for source_id in sorted(window._pose_3d_sources):
        readers = window._pose_3d_sources.get(source_id, [])
        first = next((r for r in readers if isinstance(r, MappedChannelReader)), None)
        if first is None:
            continue
        ins = window._inspections.get(source_id)
        cfg = ins.import_config if isinstance(ins, SourceInspection) else {}
        fps = float(cfg.get("fps", 0.0))
        start_epoch = float(cfg.get("start_epoch", 0.0))
        disk = on_disk(source_id)
        return (
            ReaderReference.from_reader(first),
            fps,
            start_epoch,
            disk if disk.exists() else None,
        )
    return None, 0.0, 0.0, None


def _reference_video_for_prop(window: MainWindow, prop: PhysicalProp) -> str | None:
    videos = list(window.video_grid.pane_paths())
    if not videos:
        return None
    if prop.context.reference_camera:
        for cam in prop.context.cameras:
            if cam.name == prop.context.reference_camera and cam.source in videos:
                return cam.source
        for video in videos:
            if rig_paths.camera_name(video) == prop.context.reference_camera:
                return video
    cam_map = prop_camera_map(window, prop)
    if cam_map:
        return next(iter(cam_map))
    return videos[0]


def _video_timing_snapshot(
    window: MainWindow, video: str | None
) -> tuple[Path | None, np.ndarray | None, TimeMap]:
    if not video:
        return None, None, TimeMap()
    raw = window._video_frame_times.get(video)
    frame_times = (
        np.asarray(raw, dtype=np.float64).copy() if raw is not None and len(raw) > 0 else None
    )
    tmap = window.video_grid.time_map_for(video)
    if tmap is not None:
        v_tmap = tmap.copy()
    elif video in window._video_time_mappings:
        off, drift = window._video_time_mappings[video]
        v_tmap = TimeMap(offset=off, drift_ms_per_hour=drift)
    else:
        v_tmap = TimeMap()
    disk = on_disk(video)
    return (disk if disk.is_file() else None), frame_times, v_tmap


def _reader_ref_for(window: MainWindow, source_id: str, channel: str) -> ReaderReference | None:
    cache = window._sensor_cache_dirs.get(source_id)
    if cache is None:
        return None
    reader = window.plot_pane.reader_for(cache, channel)
    if reader is not None:
        return ReaderReference.from_reader(reader)
    if not (cache / f"{channel}_meta.json").is_file():
        return None
    tmap = window.plot_pane.source_time_map(cache)
    return ReaderReference(
        cache_dir=cache,
        channel_id=channel,
        time_map=tmap.copy() if tmap is not None else TimeMap(),
        source_id=source_id,
    )


def _sensor_bindings(
    window: MainWindow, prop: PhysicalProp
) -> tuple[
    ReaderReference | None,
    tuple[ReaderReference, ReaderReference, ReaderReference, ReaderReference] | None,
    float | None,
    Path | None,
]:
    if isinstance(prop, Wheel) and prop.binding is not None:
        ref = _reader_ref_for(window, prop.binding.source_id, prop.binding.channel)
        ref_t = prop_context.reference_time(window, prop)
        disk = on_disk(prop.binding.source_id)
        return ref, None, ref_t, (disk if disk.exists() else None)
    if isinstance(prop, BeltProp) and prop.binding is not None:
        ref = _reader_ref_for(window, prop.binding.source_id, prop.binding.channel)
        ref_t = prop_context.frame_master_time(window, prop, prop.binding.reference_frame)
        disk = on_disk(prop.binding.source_id)
        return ref, None, ref_t, (disk if disk.exists() else None)
    if isinstance(prop, BallProp) and prop.binding is not None:
        r0, r1, r2, r3 = (
            _reader_ref_for(window, prop.binding.source_id, prop.binding.channels[0]),
            _reader_ref_for(window, prop.binding.source_id, prop.binding.channels[1]),
            _reader_ref_for(window, prop.binding.source_id, prop.binding.channels[2]),
            _reader_ref_for(window, prop.binding.source_id, prop.binding.channels[3]),
        )
        q_tuple = (
            (r0, r1, r2, r3)
            if r0 is not None and r1 is not None and r2 is not None and r3 is not None
            else None
        )
        ref_t = prop_context.frame_master_time(window, prop, prop.binding.reference_frame)
        disk = on_disk(prop.binding.source_id)
        return None, q_tuple, ref_t, (disk if disk.exists() else None)
    return None, None, None, None
