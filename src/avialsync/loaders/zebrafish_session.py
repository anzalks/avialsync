"""Session scanner for single and multi-experiment zebrafish behavior & 2P folders.

Handles three drag-and-drop shapes seamlessly:

1. **Single experiment directory** (freely-swimming behavior, 2P calcium imaging
   with tail tracking + Cellpose preprocessing, or a hybrid session holding both).
2. **Standalone zebrafish ``.hdf5`` / ``_preprocessed_data.h5`` container**.
3. **Parent collection directory** (or multi-selected experiment directories)
   holding multiple experiment folders: orders experiments chronologically,
   rebases them sequentially back-to-back on one shared master timeline, joins
   videos into one shared Video pane, joins 2D multi-fish pose overlays (preserving
   each trial's own video dimensions), joins behavioral/stimulus/bout traces, and
   marks each trial or Z-plane span on :attr:`~avialsync.core.source.SessionLayout.segments`.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any

from avialsync.core.session_time import ABSOLUTE_EPOCH_FLOOR
from avialsync.core.source import SessionItem, SessionLayout, SessionSource
from avialsync.loaders.joined_parts import part_stamp
from avialsync.loaders.video_standard import VideoStandardLoader
from avialsync.loaders.zebrafish_format import (
    is_zebrafish_experiment_dir,
    is_zebrafish_h5_file,
    resolve_single_mp4_timestamps,
    zebrafish_child_experiments,
)
from avialsync.loaders.zebrafish_imaging import ZebrafishImagingSource
from avialsync.loaders.zebrafish_inspect import (
    BehaviorRepeatSpec,
    ExperimentSummary,
    ImagingPlaneSpec,
    inspect_experiment,
)
from avialsync.loaders.zebrafish_pose import ZebrafishPoseSource, build_fish_skeleton
from avialsync.loaders.zebrafish_roi import ZebrafishROISource
from avialsync.loaders.zebrafish_tracking import ZebrafishBehaviorSource
from avialsync.loaders.zebrafish_video import ZEBRAFISH_JOINED_VIDEO, ZebrafishVideoSource

_INTER_EXPERIMENT_GAP_S = 1.0


class ZebrafishSessionSource(SessionSource):
    """Lay out zebrafish freely-swimming behavior and 2P calcium imaging sessions."""

    @classmethod
    def display_name(cls) -> str:
        return "Zebrafish Behavior & 2P Session"

    @classmethod
    def can_open(cls, path: Path) -> float:
        if is_zebrafish_experiment_dir(path):
            return 0.95
        if path.is_file() and is_zebrafish_h5_file(path):
            return 0.92
        if zebrafish_child_experiments(path):
            return 0.90
        return 0.0

    def scan_together(
        self, paths: Sequence[Path], loaded: Sequence[SessionItem], registry: Any
    ) -> tuple[SessionLayout, list[Path]] | None:
        del loaded, registry
        claimed = [path for path in paths if is_zebrafish_experiment_dir(path)]
        if len(claimed) < 2:
            return None
        summaries = [inspect_experiment(path) for path in claimed]
        summaries.sort(key=lambda exp: (exp.first_ts, exp.name))
        return _build_layout(summaries, rebase_back_to_back=True), claimed

    def scan(self, path: Path, registry: Any) -> SessionLayout:
        del registry
        if is_zebrafish_experiment_dir(path) or (path.is_file() and is_zebrafish_h5_file(path)):
            return _build_layout([inspect_experiment(path)], rebase_back_to_back=False)
        children = zebrafish_child_experiments(path)
        summaries = [inspect_experiment(child) for child in children]
        summaries.sort(key=lambda exp: (exp.first_ts, exp.name))
        return _build_layout(summaries, rebase_back_to_back=len(summaries) > 1)


def _build_layout(
    experiments: Sequence[ExperimentSummary], *, rebase_back_to_back: bool
) -> SessionLayout:
    if not experiments:
        return SessionLayout(warnings=["No readable zebrafish experiments found."])

    positive_starts = [exp.first_ts for exp in experiments if exp.first_ts >= ABSOLUTE_EPOCH_FLOOR]
    session_epoch = positive_starts[0] if positive_starts else 0.0
    anchor_epoch = session_epoch if (not rebase_back_to_back and session_epoch > 0.0) else 0.0
    declared_epoch: float | None = session_epoch if session_epoch >= ABSOLUTE_EPOCH_FLOOR else None

    exp_starts: list[float] = []
    cursor = 0.0
    for exp in experiments:
        if rebase_back_to_back:
            exp_starts.append(cursor)
            cursor += max(exp.duration, 1e-3) + _INTER_EXPERIMENT_GAP_S
        else:
            exp_starts.append(
                max(0.0, exp.first_ts - session_epoch) if session_epoch > 0.0 else 0.0
            )

    items: list[SessionItem] = []
    warnings: list[str] = [w for exp in experiments for w in exp.warnings]

    video_item_path = _append_video_items(
        items, experiments, exp_starts, session_epoch, declared_epoch, rebase_back_to_back
    )
    all_fish = _append_pose_item(items, experiments, exp_starts, declared_epoch, video_item_path)
    _append_behavior_item(items, experiments, exp_starts, declared_epoch)
    _append_imaging_items(items, experiments, exp_starts, declared_epoch)

    segments = _build_segments(experiments, exp_starts, session_epoch, rebase_back_to_back)
    skeleton = build_fish_skeleton(all_fish) if all_fish else None

    return SessionLayout(
        items=items,
        anchor_epoch=anchor_epoch,
        session_epoch=session_epoch,
        skeleton=skeleton,
        segments=segments,
        warnings=warnings,
    )


def _append_video_items(
    items: list[SessionItem],
    experiments: Sequence[ExperimentSummary],
    exp_starts: Sequence[float],
    session_epoch: float,
    declared_epoch: float | None,
    rebase_back_to_back: bool,
) -> Path | None:
    video_parts: list[tuple[ExperimentSummary, float, BehaviorRepeatSpec]] = []
    bg_parts: list[tuple[ExperimentSummary, float, BehaviorRepeatSpec]] = []
    for exp, exp_start in zip(experiments, exp_starts, strict=True):
        for rep in exp.behavior_repeats:
            if rep.video_path is not None:
                video_parts.append((exp, exp_start, rep))
            if rep.background_video_path is not None:
                bg_parts.append((exp, exp_start, rep))

    primary_video_path: Path | None = None
    if len(video_parts) == 1 and not rebase_back_to_back:
        exp, _exp_start, rep = video_parts[0]
        assert rep.video_path is not None
        primary_video_path = rep.video_path
        cfg: dict[str, Any] = (
            {
                "timestamps_h5": str(rep.timestamps_h5),
                "timestamps_dataset": rep.timestamps_dataset,
                "epoch_origin": exp.first_ts,
            }
            if rep.timestamps_h5 is not None and rep.timestamps_dataset
            else {}
        )
        items.append(
            SessionItem(
                path=primary_video_path,
                loader=ZebrafishVideoSource,
                config=cfg,
                label=f"{exp.name} · {rep.repeat_name} full movie",
                kind="Video",
                coverage_group=f"{exp.name}:behavior",
                source_epoch=declared_epoch,
            )
        )
    elif len(video_parts) >= 1:
        primary_video_path = _build_joined_video_item(
            items, video_parts, session_epoch, declared_epoch
        )

    _append_background_video_items(items, bg_parts, session_epoch)
    return primary_video_path


def _build_joined_video_item(
    items: list[SessionItem],
    video_parts: Sequence[tuple[ExperimentSummary, float, BehaviorRepeatSpec]],
    session_epoch: float,
    declared_epoch: float | None,
) -> Path:
    first_mp4 = video_parts[0][2].video_path
    assert first_mp4 is not None
    joined_path = first_mp4 / ZEBRAFISH_JOINED_VIDEO
    parts_payload: list[dict[str, Any]] = []
    for exp, exp_start, rep in video_parts:
        assert rep.video_path is not None
        entry: dict[str, Any] = {
            "video": str(rep.video_path),
            "start": exp_start + max(0.0, rep.first_ts - exp.first_ts),
            "epoch_origin": rep.first_ts,
        }
        if rep.timestamps_h5 is not None and rep.timestamps_dataset:
            entry["timestamps_h5"] = str(rep.timestamps_h5)
            entry["timestamps_dataset"] = rep.timestamps_dataset
        parts_payload.append(entry)
    cfg: dict[str, Any] = {"parts": parts_payload}
    if session_epoch >= ABSOLUTE_EPOCH_FLOOR:
        cfg["session_epoch"] = session_epoch
    items.append(
        SessionItem(
            path=joined_path,
            loader=ZebrafishVideoSource,
            config=cfg,
            label=f"Freely-swimming full movie ({len(parts_payload)} trials joined)",
            kind="Video",
            coverage_group="zebrafish:behavior",
            source_epoch=declared_epoch,
        )
    )
    return joined_path


def _append_background_video_items(
    items: list[SessionItem],
    bg_parts: Sequence[tuple[ExperimentSummary, float, BehaviorRepeatSpec]],
    session_epoch: float,
) -> None:
    for exp, exp_start, rep in bg_parts:
        bg_mp4 = rep.background_video_path
        assert bg_mp4 is not None
        resolved_bg = resolve_single_mp4_timestamps(bg_mp4)
        bg_loader: type[ZebrafishVideoSource | VideoStandardLoader] = (
            ZebrafishVideoSource if resolved_bg is not None else VideoStandardLoader
        )
        bg_cfg: dict[str, Any] = {"_exclusive_group": f"optional_bg:{bg_mp4}"}
        if resolved_bg is not None:
            bg_cfg["timestamps_h5"] = str(resolved_bg[0])
            bg_cfg["timestamps_dataset"] = resolved_bg[1]
            bg_cfg["epoch_origin"] = exp.first_ts
        bg_epoch = (session_epoch + exp_start) if session_epoch >= ABSOLUTE_EPOCH_FLOOR else None
        items.append(
            SessionItem(
                path=bg_mp4,
                loader=bg_loader,
                config=bg_cfg,
                label=f"{exp.name} · {rep.repeat_name} background movie (optional)",
                kind="Video",
                coverage_group=f"{exp.name}:behavior",
                source_epoch=bg_epoch,
            )
        )


def _append_pose_item(
    items: list[SessionItem],
    experiments: Sequence[ExperimentSummary],
    exp_starts: Sequence[float],
    declared_epoch: float | None,
    video_item_path: Path | None,
) -> list[str]:
    pose_parts: list[dict[str, Any]] = []
    all_fish: list[str] = []
    first_h5: Path | None = None
    for exp, exp_start in zip(experiments, exp_starts, strict=True):
        for rep in exp.behavior_repeats:
            if not rep.fish_ids:
                continue
            if first_h5 is None:
                first_h5 = rep.h5_path
            for fid in rep.fish_ids:
                if fid not in all_fish:
                    all_fish.append(fid)
            pose_parts.append(
                {
                    "h5_path": str(rep.h5_path),
                    "repeat": rep.repeat_name,
                    "video_width": rep.video_width or 1,
                    "video_height": rep.video_height or 1,
                    "start": exp_start,
                    "epoch_origin": exp.first_ts,
                    **part_stamp(rep.h5_path),
                }
            )
    if not pose_parts or first_h5 is None:
        return []
    pose_cfg: dict[str, Any] = {"parts": pose_parts}
    if video_item_path is not None:
        pose_cfg["role"] = "overlay2d"
        pose_cfg["overlay_video"] = str(video_item_path)
    label_prefix = (
        f"{experiments[0].name} · " if len(experiments) == 1 else f"{len(pose_parts)} trials · "
    )
    items.append(
        SessionItem(
            path=first_h5,
            loader=ZebrafishPoseSource,
            config=pose_cfg,
            label=f"{label_prefix}2D fish midline tracking ({len(all_fish)} fish)",
            kind="Tracking Data (2D/3D)",
            coverage_group=(
                f"{experiments[0].name}:behavior" if len(experiments) == 1 else "zebrafish:behavior"
            ),
            source_epoch=declared_epoch,
        )
    )
    return all_fish


def _ordered_behavior_groups(exp: ExperimentSummary) -> list[str]:
    timed_groups: list[tuple[float, str]] = [
        (rep.first_ts, rep.repeat_name)
        for rep in exp.behavior_repeats
        if rep.fish_ids or rep.has_bouts or rep.has_stimuli
    ]
    timed_groups.extend(
        (prep.first_ts, prep.group_name)
        for plane in exp.imaging_planes
        for prep in plane.repeats
        if prep.has_tail_raw or prep.has_tail_pandas or prep.has_bouts or prep.has_stimuli
    )
    timed_groups.sort(key=lambda pair: pair[0])
    return list(dict.fromkeys(gname for _ts, gname in timed_groups))


def _append_behavior_item(
    items: list[SessionItem],
    experiments: Sequence[ExperimentSummary],
    exp_starts: Sequence[float],
    declared_epoch: float | None,
) -> None:
    parts: list[dict[str, Any]] = []
    metadata_lines: list[str] = []
    anchor_h5: Path | None = None
    for exp, exp_start in zip(experiments, exp_starts, strict=True):
        ordered_groups = _ordered_behavior_groups(exp)
        primary = exp.main_h5 or exp.preproc_h5
        if not ordered_groups or primary is None:
            continue
        anchor_h5 = anchor_h5 or primary
        parts.append(
            {
                "h5_path": str(exp.main_h5) if exp.main_h5 else "",
                "preproc_h5": str(exp.preproc_h5) if exp.preproc_h5 else "",
                "groups": ordered_groups,
                "start": exp_start,
                "epoch_origin": exp.first_ts,
                **part_stamp(primary),
            }
        )
        metadata_lines.extend(exp.metadata_lines)
    if not parts or anchor_h5 is None:
        return
    single = len(experiments) == 1
    label = (
        f"{experiments[0].name} · Behavioral, stimulus & bout traces"
        if single
        else f"Behavioral, stimulus & bout traces ({len(parts)} trials joined)"
    )
    items.append(
        SessionItem(
            path=anchor_h5 / "zebrafish_behavior_traces",
            loader=ZebrafishBehaviorSource,
            config={"parts": parts, "metadata_lines": metadata_lines},
            label=label,
            kind="Behavioral & Stimulus Traces",
            coverage_group=f"{experiments[0].name}:behavior" if single else "zebrafish:behavior",
            source_epoch=declared_epoch,
        )
    )


def _append_imaging_items(
    items: list[SessionItem],
    experiments: Sequence[ExperimentSummary],
    exp_starts: Sequence[float],
    declared_epoch: float | None,
) -> None:
    multi_exp = len(experiments) > 1
    for exp, exp_start in zip(experiments, exp_starts, strict=True):
        prefix = f"{exp.name} · " if multi_exp else ""
        slug_prefix = f"{exp.name}_" if multi_exp else ""
        for plane in exp.imaging_planes:
            _append_single_plane_items(
                items, exp, exp_start, plane, prefix, slug_prefix, declared_epoch
            )


def _plane_repeats_config(plane: ImagingPlaneSpec) -> list[dict[str, str]]:
    return [
        {
            "group": r.group_name,
            "main_h5": str(r.main_h5) if r.main_h5 else "",
            "preproc_h5": str(r.preproc_h5) if r.preproc_h5 else "",
        }
        for r in plane.repeats
    ]


def _append_single_plane_items(
    items: list[SessionItem],
    exp: ExperimentSummary,
    exp_start: float,
    plane: ImagingPlaneSpec,
    prefix: str,
    slug_prefix: str,
    declared_epoch: float | None,
) -> None:
    container = exp.preproc_h5 or exp.main_h5
    if container is None:
        return
    plane_slug = f"{slug_prefix}{plane.tile_tag}_{plane.z_tag}_{plane.wavelength_nm}nm"
    repeats_cfg = _plane_repeats_config(plane)
    has_cp = any(r.has_cellpose for r in plane.repeats)
    px_cfg = {"pixel_size_um": plane.pixel_size_um} if plane.pixel_size_um is not None else {}
    base_cfg = {"repeats": repeats_cfg, "start": exp_start, "epoch_origin": exp.first_ts, **px_cfg}
    cov_grp = f"{exp.name}:{plane.z_tag}"
    stack_title = "2P + Cellpose ROIs" if has_cp else "2P Stack"
    items.append(
        SessionItem(
            path=container / plane_slug / "mc_rois",
            loader=ZebrafishImagingSource,
            config={"mode": "mc_rois", "show_rois_by_default": has_cp, **base_cfg},
            label=f"{prefix}{stack_title} · {plane.plane_label}",
            kind="Imaging Stack (2P)",
            coverage_group=cov_grp,
            source_epoch=declared_epoch,
        )
    )
    if exp.main_h5 is not None and any(r.has_raw and r.has_mc for r in plane.repeats):
        raw_path = exp.main_h5 / plane_slug / "raw"
        items.append(
            SessionItem(
                path=raw_path,
                loader=ZebrafishImagingSource,
                config={"mode": "raw", "_exclusive_group": f"optional_raw:{raw_path}", **base_cfg},
                label=f"{prefix}2P Raw (unregistered, optional) · {plane.plane_label}",
                kind="Imaging Stack (2P)",
                coverage_group=cov_grp,
                source_epoch=declared_epoch,
            )
        )
    if exp.preproc_h5 is not None and any(
        r.has_cellpose and r.unit_count > 0 for r in plane.repeats
    ):
        n_units = max(r.unit_count for r in plane.repeats)
        roi_cfg = {
            "z_tag": plane.z_tag,
            "tile_tag": plane.tile_tag,
            "repeats": repeats_cfg,
            "curated_csvs": [str(c) for c in exp.curated_roi_csvs],
            "start": exp_start,
            "epoch_origin": exp.first_ts,
        }
        items.append(
            SessionItem(
                path=exp.preproc_h5 / plane_slug / "cellpose_F",
                loader=ZebrafishROISource,
                config=roi_cfg,
                label=f"{prefix}Cellpose F traces · {plane.plane_label} ({n_units} ROIs)",
                kind="Calcium Traces (ROI)",
                coverage_group=cov_grp,
                source_epoch=declared_epoch,
            )
        )


def _build_segments(
    experiments: Sequence[ExperimentSummary],
    exp_starts: Sequence[float],
    session_epoch: float,
    rebase_back_to_back: bool,
) -> list[tuple[float, float, str]]:
    if session_epoch < ABSOLUTE_EPOCH_FLOOR:
        return []
    raw_segments: list[tuple[float, float, str]] = []
    if rebase_back_to_back or len(experiments) > 1:
        for exp, exp_start in zip(experiments, exp_starts, strict=True):
            if exp.imaging_planes:
                for plane in exp.imaging_planes:
                    p0 = session_epoch + exp_start + max(0.0, plane.first_ts - exp.first_ts)
                    p1 = session_epoch + exp_start + max(0.0, plane.last_ts - exp.first_ts)
                    if p1 > p0:
                        raw_segments.append((p0, p1, f"{exp.name} · {plane.plane_label}"))
            else:
                s0 = session_epoch + exp_start
                s1 = s0 + max(exp.duration, 1e-3)
                raw_segments.append((s0, s1, exp.name))
    else:
        exp = experiments[0]
        if exp.imaging_planes:
            for plane in exp.imaging_planes:
                for rep in plane.repeats:
                    if rep.last_ts > rep.first_ts:
                        raw_segments.append((rep.first_ts, rep.last_ts, plane.plane_label))
        elif len(exp.behavior_repeats) > 1:
            for brep in exp.behavior_repeats:
                if brep.last_ts > brep.first_ts:
                    raw_segments.append((brep.first_ts, brep.last_ts, brep.repeat_name))

    raw_segments.sort(key=lambda seg: (seg[0], seg[1]))
    clean: list[tuple[float, float, str]] = []
    prev_end = -1.0
    for start, end, label in raw_segments:
        clamped_start = max(start, prev_end) if prev_end > 0.0 else start
        if end > clamped_start + 1e-6:
            clean.append((clamped_start, end, label))
            prev_end = end
    return clean
