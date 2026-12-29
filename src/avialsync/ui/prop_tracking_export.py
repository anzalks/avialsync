"""UI-thread snapshot builders and export item constructors for physical props."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from avialsync.core.arena_props import ArenaProp
from avialsync.core.calibration import CameraModel
from avialsync.core.physical_props import BallProp, BeltProp, Ladder, PhysicalProp
from avialsync.core.prop_tracking_export import prop_2d_csv_path, prop_3d_csv_path
from avialsync.core.prop_tracking_selection import (
    PropFeatureSpec,
    derived_specs_for_prop,
    disambiguated_derived_prefix,
    prop_features_for,
    prop_has_3d_geometry,
)
from avialsync.core.reprojection_selection import summarize_selected_markers
from avialsync.core.sidecar_names import on_disk
from avialsync.engine.prop_tracking_job import PropTrackingJob
from avialsync.ui import prop_context
from avialsync.ui.batch_import_dialog import _disambiguated_video_names
from avialsync.ui.controllers import rig_paths
from avialsync.ui.export_dialog import PROP_TRACKING_2D, PROP_TRACKING_3D, ExportItem
from avialsync.ui.i18n import tr
from avialsync.ui.prop_tracking_channels import (
    cleanup_derived_prop_channels,
    disambiguated_prop_slugs,
    is_prop_explicitly_active,
    plot_derived_prop_channels,
    pose_3d_clock,
    sensor_bindings,
    video_timing_snapshot,
)
from avialsync.ui.reprojected_pose_export import _quiet_calibration_state

if TYPE_CHECKING:
    from avialsync.ui.main_window import MainWindow

__all__ = [
    "available_prop_targets",
    "can_export_prop_tracking",
    "can_pick_prop_features",
    "cleanup_derived_prop_channels",
    "derived_prefix_for_window",
    "derived_specs_for_window",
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


def _has_3d_geometry(window: MainWindow, prop: PhysicalProp) -> bool:
    return prop_has_3d_geometry(prop, _cameras_3d_for(window, prop))


def derived_prefix_for_window(window: MainWindow, prop: PhysicalProp) -> str:
    """Return a collision-free derived-channel prefix for *prop* across session props."""
    return disambiguated_derived_prefix(prop.name, [item.name for item in window.props_app.store])


def derived_specs_for_window(
    window: MainWindow, prop: PhysicalProp
) -> tuple[tuple[str, str, str], ...]:
    """Return ``(channel_id, label, unit)`` derived kinematic specs with disambiguated IDs."""
    return derived_specs_for_prop(prop, prefix=derived_prefix_for_window(window, prop))


def prop_features_for_window(window: MainWindow, prop: PhysicalProp) -> tuple[PropFeatureSpec, ...]:
    """Return all landmark specs for *prop* using its resolved camera models."""
    return prop_features_for(prop, _cameras_3d_for(window, prop))


def prop_camera_map(window: MainWindow, prop: PhysicalProp) -> dict[str, CameraModel | None]:
    """Return ``{video_path: camera_model_or_None}`` for loaded views that project *prop*."""
    videos = list(window.video_grid.pane_paths())
    if not videos:
        return {}
    if isinstance(prop, BeltProp) and prop.side_view is not None:
        side_cam = prop.side_view.camera
        return {
            video: (prop_context.camera_for(prop, video, window) if prop.rollers else None)
            for video in videos
            if rig_paths.camera_name(video) == side_cam or video == side_cam
        }
    if isinstance(prop, ArenaProp) and not prop.has_3d():
        arena_cams = ({prop.camera} if prop.camera else set()) | {
            c.camera for c in prop.clicks if c.camera
        }
        return {
            video: None
            for video in videos
            if rig_paths.camera_name(video) in arena_cams or video in arena_cams
        }
    models_by_name = _cameras_3d_for(window, prop)
    state = _quiet_calibration_state(window)
    if isinstance(prop, BallProp) and not models_by_name and (state is None or not state.cameras):
        ref_set = {prop.context.reference_camera} if prop.context.reference_camera else set()
        ball_cams = ref_set | {c.name for c in prop.context.cameras if c.name}
        if not ball_cams:
            return {videos[0]: None}
        return {
            video: None
            for video in videos
            if rig_paths.camera_name(video) in ball_cams or video in ball_cams
        }
    clicked_ladder_cams = (
        {click.camera for step in prop.steps for pt in step.points for click in pt.clicks}
        if isinstance(prop, Ladder)
        else set()
    )
    if isinstance(prop, Ladder) and not _has_3d_geometry(window, prop):
        return {
            video: None
            for video in videos
            if rig_paths.camera_name(video) in clicked_ladder_cams or video in clicked_ladder_cams
        }
    out: dict[str, CameraModel | None] = {}
    for video in videos:
        direct = prop_context.camera_for(prop, video, window)
        if direct is not None:
            out[video] = direct
            continue
        cam_name = rig_paths.camera_name(video)
        if cam_name in models_by_name:
            out[video] = models_by_name[cam_name]
        elif state is not None and video in state.cameras:
            out[video] = state.cameras[video]
        elif cam_name in clicked_ladder_cams:
            out[video] = None
    return out


def available_prop_targets(window: MainWindow, prop: PhysicalProp) -> list[str]:
    """Return ordered target IDs ``['3d', *camera_video_paths]`` available for *prop*."""
    if not window._pose_3d_sources and not window.video_grid.pane_paths():
        return []
    cam_targets = list(prop_camera_map(window, prop))
    if _has_3d_geometry(window, prop) or bool(derived_specs_for_window(window, prop)):
        return ["3d", *cam_targets]
    return cam_targets


def prop_export_items(window: MainWindow, *, has_manual_changes: bool) -> list[ExportItem]:
    """Build 3D and per-camera 2D prop CSV export items honoring live selections."""
    if not can_pick_prop_features(window):
        return []
    props = list(window.props_app.store)
    slugs = disambiguated_prop_slugs(props)
    videos = list(window.video_grid.pane_paths())
    short_names = _disambiguated_video_names(videos)
    active = {p.name: is_prop_explicitly_active(window, p) for p in props}
    any_active = any(active.values())
    items: list[ExportItem] = []
    for prop in props:
        default_sel = active[prop.name] or (
            not has_manual_changes and not any_active and len(props) <= 4
        )
        items.extend(
            _items_for_prop(
                window, prop, short_names, prop_slug=slugs[prop.name], selected=default_sel
            )
        )
    return items


def _items_for_prop(
    window: MainWindow,
    prop: PhysicalProp,
    short_names: dict[str, str],
    *,
    prop_slug: str,
    selected: bool,
) -> list[ExportItem]:
    specs = prop_features_for_window(window, prop)
    all_fids = tuple(s.feature_id for s in specs)
    targets = available_prop_targets(window, prop)
    if not targets:
        return []
    store = window.prop_tracking_selection
    chosen_fids = store.selected_features(prop.name, all_fids)
    fids_3d = chosen_fids if _has_3d_geometry(window, prop) else ()
    chosen_targets = set(store.selected_targets(prop.name, targets))
    inc_derived = store.include_derived(prop.name)
    derived_specs = derived_specs_for_window(window, prop) if inc_derived else ()

    out: list[ExportItem] = []
    if "3d" in chosen_targets and (fids_3d or derived_specs):
        dnames = tuple(cid for cid, _lbl, _u in derived_specs)
        out.append(
            _build_3d_item(
                window,
                prop,
                fids_3d,
                len(all_fids),
                dnames,
                prop_slug=prop_slug,
                selected=selected,
            )
        )
    cam_map = prop_camera_map(window, prop)
    if chosen_fids:
        for video in cam_map:
            if video in chosen_targets:
                lbl = short_names.get(video, Path(video).name)
                out.append(
                    _build_2d_item(
                        window,
                        prop,
                        video,
                        lbl,
                        chosen_fids,
                        len(all_fids),
                        prop_slug=prop_slug,
                        selected=selected,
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
    prop_slug: str,
    selected: bool,
) -> ExportItem:
    target = prop_3d_csv_path(_default_3d_folder(window), prop.name, prop_slug=prop_slug)
    if not chosen_fids and derived_names:
        return ExportItem(
            kind=PROP_TRACKING_3D,
            title=tr("Prop kinematics — {prop}").format(prop=prop.name),
            detail=tr("Derived kinematic channel(s) ({dnames}), frame-matched CSV.").format(
                dnames=", ".join(derived_names)
            ),
            target=target,
            source_id=prop.name,
            selected=selected,
        )
    subset = summarize_selected_markers(chosen_fids, total_fids)
    feat_desc = (
        tr("{k}/{total} selected 3D feature(s) ({names})").format(
            k=len(chosen_fids), total=total_fids, names=subset
        )
        if subset is not None
        else tr("{n} 3D feature(s)").format(n=len(chosen_fids))
    )
    detail = (
        tr("{features} plus {d} derived channel(s) ({dnames}), frame-matched 3D CSV.").format(
            features=feat_desc, d=len(derived_names), dnames=", ".join(derived_names)
        )
        if derived_names
        else tr("{features}, frame-matched and ready to open as 3D Tracking (EKS).").format(
            features=feat_desc
        )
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
    prop_slug: str,
    selected: bool,
) -> ExportItem:
    pose_2d = rig_paths.pose_2d_file(window.rig_paths, video)
    cam_stem = rig_paths.camera_name(video)
    target = prop_2d_csv_path(
        pose_2d if pose_2d is not None else video,
        prop.name,
        camera_stem=cam_stem,
        prop_slug=prop_slug,
    )
    subset = summarize_selected_markers(chosen_fids, total_fids)
    detail = (
        tr(
            "Projected 2D coordinates for {k}/{total} selected feature(s) ({names}) of '{prop}' "
            "on {cam}'s exact frame grid (DeepLabCut 3-row CSV)."
        ).format(k=len(chosen_fids), total=total_fids, names=subset, prop=prop.name, cam=cam_label)
        if subset is not None
        else tr(
            "Projected 2D coordinates for all {n} feature(s) of '{prop}' on {cam}'s exact "
            "frame grid (DeepLabCut 3-row CSV)."
        ).format(n=len(chosen_fids), prop=prop.name, cam=cam_label)
    )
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
        fids_3d = selected_fids if _has_3d_geometry(window, prop) else ()
        if not fids_3d and not (inc_derived and derived_specs_for_window(window, prop)):
            return None
        return resolve_3d_prop_job(
            window,
            prop,
            target=item.target,
            selected_features=fids_3d,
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
    p_clock, p_fps, p_epoch, p_src = pose_3d_clock(window)
    ref_video = _reference_video_for_prop(window, prop)
    if p_clock is None and ref_video is None:
        return None
    v_path, frame_times, v_tmap = video_timing_snapshot(window, ref_video)
    scalar_ref, quat_refs, ref_master_t, sensor_src = sensor_bindings(window, prop)
    prov = tuple(dict.fromkeys(p for p in (p_src, v_path, sensor_src) if p is not None))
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
        ref_video=v_path,
        ref_video_time_map=v_tmap,
        ref_frame_times=frame_times,
        pose_3d_clock=p_clock,
        pose_3d_fps=p_fps,
        pose_3d_start_epoch=p_epoch,
        scalar_channel=scalar_ref,
        quaternion_channels=quat_refs,
        reference_master_time=ref_master_t,
        provenance_sources=prov,
        session=session,
        derived_prefix=derived_prefix_for_window(window, prop),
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
    v_path, frame_times, v_tmap = video_timing_snapshot(window, video)
    if v_path is None and frame_times is None:
        return None
    ref_video = _reference_video_for_prop(window, prop)
    ref_v_path, ref_ftimes, ref_v_tmap = video_timing_snapshot(window, ref_video)
    pose_2d = rig_paths.pose_2d_file(window.rig_paths, video)
    disk_2d = on_disk(pose_2d) if pose_2d is not None else None
    template_2d = disk_2d if disk_2d is not None and disk_2d.is_file() else None
    scalar_ref, quat_refs, ref_master_t, sensor_src = sensor_bindings(window, prop)
    prov = tuple(
        dict.fromkeys(p for p in (v_path, ref_v_path, template_2d, sensor_src) if p is not None)
    )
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
        ref_video=ref_v_path,
        ref_video_time_map=ref_v_tmap,
        ref_frame_times=ref_ftimes,
        template_2d=template_2d,
        scalar_channel=scalar_ref,
        quaternion_channels=quat_refs,
        reference_master_time=ref_master_t,
        provenance_sources=prov,
        session=session,
    )


def _cameras_3d_for(window: MainWindow, prop: PhysicalProp) -> dict[str, CameraModel]:
    models = prop_context.models(window, prop)
    if models:
        return models
    state = _quiet_calibration_state(window)
    if state is None:
        return {}
    return {rig_paths.camera_name(v): m for v, m in state.cameras.items()}


def _default_3d_folder(window: MainWindow) -> Path:
    if (pose3d := rig_paths.pose3d_dir(window.rig_paths)) is not None:
        return pose3d
    if window._pose_3d_sources:
        return on_disk(next(iter(sorted(window._pose_3d_sources)))).parent
    if videos := window.video_grid.pane_paths():
        return on_disk(videos[0]).parent
    return Path(window.session_runtime.path).parent if window.session_runtime.path else Path.home()


def _reference_video_for_prop(window: MainWindow, prop: PhysicalProp) -> str | None:
    if not (videos := list(window.video_grid.pane_paths())):
        return None
    if ref_cam := prop.context.reference_camera:
        for cam in prop.context.cameras:
            if cam.name == ref_cam and cam.source in videos:
                return cam.source
        for video in videos:
            if rig_paths.camera_name(video) == ref_cam:
                return video
    cam_map = prop_camera_map(window, prop)
    return next(iter(cam_map)) if cam_map else videos[0]
