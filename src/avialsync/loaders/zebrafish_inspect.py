"""Read-only HDF5 and directory structure inspection for zebrafish experiments."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import h5py
import numpy as np

from avialsync.core.interval_series import strictly_increasing_indices
from avialsync.core.session_time import ABSOLUTE_EPOCH_FLOOR
from avialsync.loaders.hdf5_io import open_readonly_hdf5
from avialsync.loaders.zebrafish_format import (
    FISH_GROUP_RE,
    PLANE_GROUP_RE,
    PREPROC_SUFFIX,
    REPEAT_BEHAVIOR_RE,
    decode_h5_str,
    find_curated_roi_csvs,
    group_raw_time_span,
    is_zebrafish_h5_file,
    parse_elabftw_json,
    parse_experiment_info_txt,
    probe_video_dimensions,
    resolve_single_mp4_timestamps,
)


@dataclass(frozen=True)
class BehaviorRepeatSpec:
    """Metadata for one ``/repeat<RR>`` freely-swimming behavioral block."""

    repeat_name: str
    h5_path: Path
    video_path: Path | None
    background_video_path: Path | None
    timestamps_h5: Path | None
    timestamps_dataset: str
    video_width: int
    video_height: int
    fish_ids: tuple[str, ...]
    first_ts: float
    last_ts: float
    has_bouts: bool
    has_stimuli: bool


@dataclass(frozen=True)
class ImagingPlaneRepeatSpec:
    """One ``repeat<RR>`` acquisition slice of a specific 2P Z-plane."""

    group_name: str
    repeat_index: int
    main_h5: Path | None
    preproc_h5: Path | None
    frame_count: int
    height: int
    width: int
    first_ts: float
    last_ts: float
    has_mc: bool
    has_raw: bool
    has_time_avg: bool
    has_cellpose: bool
    unit_count: int
    has_tail_raw: bool
    has_tail_pandas: bool
    has_bouts: bool
    has_stimuli: bool


@dataclass(frozen=True)
class ImagingPlaneSpec:
    """One physical 2P plane ``(tile, z, wavelength)`` across its repeat(s)."""

    tile_tag: str
    z_tag: str
    wavelength_nm: int
    position_z_um: float | None
    pixel_size_um: float | None
    objective_name: str
    repeats: tuple[ImagingPlaneRepeatSpec, ...]

    @property
    def first_ts(self) -> float:
        return min(r.first_ts for r in self.repeats)

    @property
    def last_ts(self) -> float:
        return max(r.last_ts for r in self.repeats)

    @property
    def plane_label(self) -> str:
        parts: list[str] = [
            f"repeat{self.repeats[0].repeat_index:02d}"
            if len(self.repeats) == 1
            else f"{len(self.repeats)} repeats",
            self.tile_tag,
            f"{self.z_tag} ({self.position_z_um:.1f} µm)"
            if self.position_z_um is not None
            else self.z_tag,
            f"{self.wavelength_nm} nm",
        ]
        return " · ".join(parts)


@dataclass(frozen=True)
class ExperimentSummary:
    """Complete read-only inventory of one zebrafish experiment folder or HDF5 file."""

    folder: Path
    name: str
    main_h5: Path | None
    preproc_h5: Path | None
    behavior_repeats: tuple[BehaviorRepeatSpec, ...]
    imaging_planes: tuple[ImagingPlaneSpec, ...]
    curated_roi_csvs: tuple[Path, ...]
    metadata_lines: tuple[str, ...]
    first_ts: float
    last_ts: float
    warnings: tuple[str, ...] = field(default_factory=tuple)

    @property
    def duration(self) -> float:
        return max(0.0, self.last_ts - self.first_ts)


def _first_last_from_1d_or_col0(ds: h5py.Dataset) -> tuple[float, float] | None:
    if ds.shape[0] == 0:
        return None
    first = float(ds[0] if ds.ndim == 1 else ds[0, 0])
    last = float(ds[-1] if ds.ndim == 1 else ds[-1, 0])
    if not (np.isfinite(first) and np.isfinite(last)):
        arr = np.asarray(ds[:] if ds.ndim == 1 else ds[:, 0], dtype=np.float64)
        clean, _ = strictly_increasing_indices(arr)
        if clean.size == 0:
            return None
        return float(clean[0]), float(clean[-1])
    return min(first, last), max(first, last)


def _find_repeat_videos(folder: Path, repeat_name: str) -> tuple[Path | None, Path | None]:
    try:
        mp4s = sorted(folder.glob("*.mp4"))
    except OSError:
        return None, None
    full_video: Path | None = None
    bg_video: Path | None = None
    token = repeat_name.lower()
    for mp4 in mp4s:
        lower = mp4.stem.lower()
        if token not in lower:
            continue
        if "background_movie" in lower:
            bg_video = bg_video or mp4
        elif "freely_swimming_full_movie" in lower or full_video is None:
            full_video = mp4
    return full_video, bg_video


def _resolve_repeat_bounds(
    main_h5: Path,
    key: str,
    raw: h5py.Group,
    full_video: Path | None,
    fish_ids: list[str],
) -> tuple[Path | None, str, tuple[float, float] | None]:
    ts_h5: Path | None = None
    ts_ds = ""
    bounds: tuple[float, float] | None = None
    if full_video is not None:
        resolved = resolve_single_mp4_timestamps(full_video)
        if resolved is not None:
            ts_h5, ts_ds = resolved
            with open_readonly_hdf5(ts_h5) as th5:
                bounds = _first_last_from_1d_or_col0(th5[ts_ds])
    if bounds is None and "freely_swimming_full_movie_timestamps" in raw:
        ts_h5 = main_h5
        ts_ds = f"/{key}/raw_data/freely_swimming_full_movie_timestamps"
        bounds = _first_last_from_1d_or_col0(raw["freely_swimming_full_movie_timestamps"])
    if bounds is None and fish_ids:
        tr_ds = raw[fish_ids[0]].get("freely_swimming_tracking_data")
        if isinstance(tr_ds, h5py.Dataset):
            bounds = _first_last_from_1d_or_col0(tr_ds)
    return ts_h5, ts_ds, bounds


def _inspect_behavior_repeats(folder: Path, main_h5: Path) -> list[BehaviorRepeatSpec]:
    specs: list[BehaviorRepeatSpec] = []
    with open_readonly_hdf5(main_h5) as h5:
        for key in sorted(h5.keys()):
            if not REPEAT_BEHAVIOR_RE.match(key):
                continue
            grp = h5[key]
            raw = grp.get("raw_data") if isinstance(grp, h5py.Group) else None
            if not isinstance(grp, h5py.Group) or not isinstance(raw, h5py.Group):
                continue
            full_video, bg_video = _find_repeat_videos(folder, key)
            fish_ids = sorted(k for k in raw.keys() if FISH_GROUP_RE.match(k))
            ts_h5, ts_ds, bounds = _resolve_repeat_bounds(main_h5, key, raw, full_video, fish_ids)
            if bounds is None:
                continue
            vw, vh = probe_video_dimensions(full_video) if full_video is not None else (0, 0)
            specs.append(
                BehaviorRepeatSpec(
                    repeat_name=key,
                    h5_path=main_h5,
                    video_path=full_video,
                    background_video_path=bg_video,
                    timestamps_h5=ts_h5,
                    timestamps_dataset=ts_ds,
                    video_width=vw,
                    video_height=vh,
                    fish_ids=tuple(fish_ids),
                    first_ts=bounds[0],
                    last_ts=bounds[1],
                    has_bouts="all_bout_data_pandas" in grp or "interpolated_data" in grp,
                    has_stimuli="stimulus_information" in raw,
                )
            )
    specs.sort(key=lambda item: item.first_ts)
    return specs


def _plane_attrs_from_dataset(ds: h5py.Dataset) -> tuple[float | None, float | None, str]:
    pos_z_raw = ds.attrs.get("position_z")
    pos_z = float(pos_z_raw) if pos_z_raw is not None else None
    dx_raw = ds.attrs.get("dx")
    unit_raw = decode_h5_str(ds.attrs.get("dx_dy_unit", "")).lower()
    px_um: float | None = None
    if dx_raw is not None and (not unit_raw or unit_raw.startswith(("micron", "um", "µm"))):
        px_um = float(dx_raw)
    objective = decode_h5_str(ds.attrs.get("objective_name", ""))
    return pos_z, px_um, objective


def _inspect_imaging_planes(
    main_h5: Path | None, preproc_h5: Path | None
) -> list[ImagingPlaneSpec]:
    group_names: set[str] = set()
    main_file = open_readonly_hdf5(main_h5) if main_h5 is not None else None
    pre_file = open_readonly_hdf5(preproc_h5) if preproc_h5 is not None else None
    try:
        for h5 in (main_file, pre_file):
            if h5 is not None:
                group_names.update(k for k in h5.keys() if PLANE_GROUP_RE.match(k))
        grouped: dict[tuple[str, str, int], list[ImagingPlaneRepeatSpec]] = {}
        plane_meta: dict[tuple[str, str, int], tuple[float | None, float | None, str]] = {}
        for gname in sorted(group_names):
            match = PLANE_GROUP_RE.match(gname)
            if match is None:
                continue
            pkey = (
                f"tile{match.group('tile')}",
                f"z{match.group('z')}",
                int(match.group("wavelength")),
            )
            m_grp = main_file[gname] if (main_file and gname in main_file) else None
            p_grp = pre_file[gname] if (pre_file and gname in pre_file) else None
            spec, attrs = _build_plane_repeat_spec(
                gname, int(match.group("repeat")), main_h5, preproc_h5, m_grp, p_grp
            )
            if spec is not None:
                grouped.setdefault(pkey, []).append(spec)
                if pkey not in plane_meta or plane_meta[pkey][0] is None:
                    plane_meta[pkey] = attrs
        planes: list[ImagingPlaneSpec] = []
        for (tile_tag, z_tag, wl), reps in grouped.items():
            reps.sort(key=lambda r: (r.first_ts, r.repeat_index))
            pos_z, px_um, objective = plane_meta.get((tile_tag, z_tag, wl), (None, None, ""))
            planes.append(
                ImagingPlaneSpec(
                    tile_tag=tile_tag,
                    z_tag=z_tag,
                    wavelength_nm=wl,
                    position_z_um=pos_z,
                    pixel_size_um=px_um,
                    objective_name=objective,
                    repeats=tuple(reps),
                )
            )
        planes.sort(key=lambda p: p.first_ts)
        return planes
    finally:
        if main_file is not None:
            main_file.close()
        if pre_file is not None:
            pre_file.close()


def _build_plane_repeat_spec(
    gname: str,
    rep_idx: int,
    main_h5: Path | None,
    preproc_h5: Path | None,
    m_grp: Any,
    p_grp: Any,
) -> tuple[ImagingPlaneRepeatSpec | None, tuple[float | None, float | None, str]]:
    mc_ds = m_grp.get("mc_data/fish00/imaging_data_channel0") if m_grp is not None else None
    raw_ds = m_grp.get("raw_data/fish00/imaging_data_channel0") if m_grp is not None else None
    avg_ds = (
        p_grp.get("preprocessed_data/fish00/imaging_data_channel0_time_averaged")
        if p_grp is not None
        else None
    )
    info_ds = (m_grp.get("raw_data/fish00/imaging_information") if m_grp is not None else None) or (
        p_grp.get("preprocessed_data/fish00/imaging_information") if p_grp is not None else None
    )
    if (
        not isinstance(info_ds, h5py.Dataset)
        or (bounds := _first_last_from_1d_or_col0(info_ds)) is None
    ):
        return None, (None, None, "")
    shape_ds = mc_ds if isinstance(mc_ds, h5py.Dataset) else raw_ds
    if isinstance(shape_ds, h5py.Dataset) and shape_ds.ndim == 3:
        f_count, height, width = (
            int(shape_ds.shape[0]),
            int(shape_ds.shape[1]),
            int(shape_ds.shape[2]),
        )
        attrs = _plane_attrs_from_dataset(shape_ds)
    elif isinstance(avg_ds, h5py.Dataset) and avg_ds.ndim == 2:
        f_count, height, width = int(info_ds.shape[0]), int(avg_ds.shape[0]), int(avg_ds.shape[1])
        attrs = _plane_attrs_from_dataset(avg_ds)
    else:
        return None, (None, None, "")
    cp_grp = (
        p_grp.get("preprocessed_data/fish00/cellpose_segmentation") if p_grp is not None else None
    )
    has_cp = isinstance(cp_grp, h5py.Group) and "F" in cp_grp and "masks" in cp_grp
    unit_count = int(cp_grp["F"].shape[0]) if has_cp and isinstance(cp_grp, h5py.Group) else 0
    has_bouts = bool(
        (m_grp is not None and ("interpolated_data" in m_grp or "all_bout_data_pandas" in m_grp))
        or (p_grp is not None and "all_bout_data_pandas" in p_grp)
    )
    has_stim = bool(
        (m_grp is not None and "raw_data/stimulus_information" in m_grp)
        or (p_grp is not None and "preprocessed_data/stimulus_information" in p_grp)
    )
    spec = ImagingPlaneRepeatSpec(
        gname,
        rep_idx,
        main_h5 if m_grp is not None else None,
        preproc_h5 if p_grp is not None else None,
        min(f_count, int(info_ds.shape[0])),
        height,
        width,
        bounds[0],
        bounds[1],
        isinstance(mc_ds, h5py.Dataset),
        isinstance(raw_ds, h5py.Dataset),
        isinstance(avg_ds, h5py.Dataset),
        has_cp,
        unit_count,
        bool(m_grp is not None and "raw_data/fish00/tail_tracking_data" in m_grp),
        bool(p_grp is not None and "all_tail_data_pandas" in p_grp),
        has_bouts,
        has_stim,
    )
    return spec, attrs


def _compose_metadata_lines(folder: Path, primary_h5: Path | None) -> list[str]:
    info = parse_experiment_info_txt(folder)
    elab = parse_elabftw_json(folder)
    attrs: dict[str, str] = {}
    if primary_h5 is not None:
        try:
            with open_readonly_hdf5(primary_h5) as h5:
                for k in (
                    "experiment_ID",
                    "experimenter_name",
                    "fish_age",
                    "fish_genotype",
                    "setup_index",
                    "arena_index",
                    "stimulus",
                ):
                    if k in h5.attrs:
                        attrs[k] = decode_h5_str(h5.attrs[k])
        except OSError:
            pass
    lines: list[str] = []
    exp_id = attrs.get("experiment_ID") or info.get("experiment_ID") or folder.name
    genotype = attrs.get("fish_genotype") or info.get("fish_genotype") or ""
    age = attrs.get("fish_age") or info.get("fish_age") or ""
    head = f"Experiment {exp_id}"
    if genotype:
        head += f" · genotype: {genotype}"
    if age:
        head += f" · age: {age} dpf"
    lines.append(head)
    if elab:
        lines.append(f"eLabFTW entry id={elab.get('id', '?')} ({elab.get('unique_id', '')})")
    py_scripts = sorted(p.name for p in folder.glob("*.py") if not p.name.startswith("."))
    stim_ref = info.get("stimulus_information_stimulus_script") or attrs.get("stimulus") or ""
    if py_scripts or stim_ref:
        script_desc = ", ".join(py_scripts) if py_scripts else Path(stim_ref).name
        lines.append(f"Stimulus script: {script_desc}")
    return lines


def _locate_h5_pair(target: Path) -> tuple[Path, Path | None, Path | None]:
    if target.is_file():
        folder = target.parent
        is_pre = target.name.lower().endswith(PREPROC_SUFFIX)
        preproc_h5: Path | None = target if is_pre else None
        main_h5: Path | None = None if is_pre else target
        if is_pre:
            sibling = folder / f"{target.name[: -len(PREPROC_SUFFIX)]}.hdf5"
            if is_zebrafish_h5_file(sibling):
                main_h5 = sibling
        else:
            sibling_pre = folder / f"{target.stem}{PREPROC_SUFFIX}"
            if is_zebrafish_h5_file(sibling_pre):
                preproc_h5 = sibling_pre
        return folder, main_h5, preproc_h5

    folder = target
    h5_files = sorted(
        child
        for child in folder.iterdir()
        if not child.name.startswith(".")
        and child.suffix.lower() in (".hdf5", ".h5")
        and is_zebrafish_h5_file(child)
    )
    preproc_candidates = [p for p in h5_files if p.name.lower().endswith(PREPROC_SUFFIX)]
    main_candidates = [p for p in h5_files if not p.name.lower().endswith(PREPROC_SUFFIX)]
    named_main = [p for p in main_candidates if p.stem == folder.name]
    main_h5 = named_main[0] if named_main else (main_candidates[0] if main_candidates else None)
    preproc_h5 = preproc_candidates[0] if preproc_candidates else None
    return folder, main_h5, preproc_h5


def _collect_auxiliary_bounds(
    main_h5: Path | None, preproc_h5: Path | None
) -> list[tuple[float, float]]:
    """Collect raw stimulus and tail-tracking bounds so master t=0 never underflows."""
    spans: list[tuple[float, float]] = []
    m_file = open_readonly_hdf5(main_h5) if main_h5 is not None else None
    p_file = open_readonly_hdf5(preproc_h5) if preproc_h5 is not None else None
    try:
        gnames = {
            k
            for h5 in (m_file, p_file)
            if h5 is not None
            for k in h5.keys()
            if REPEAT_BEHAVIOR_RE.match(k) or PLANE_GROUP_RE.match(k)
        }
        for gname in sorted(gnames):
            m_grp = m_file[gname] if (m_file and gname in m_file) else None
            p_grp = p_file[gname] if (p_file and gname in p_file) else None
            if (span := group_raw_time_span(m_grp, p_grp)) is not None:
                spans.append(span)
    finally:
        if m_file is not None:
            m_file.close()
        if p_file is not None:
            p_file.close()
    return spans


def inspect_experiment(target: Path) -> ExperimentSummary:
    """Inspect a zebrafish experiment folder or standalone HDF5 file."""
    folder, main_h5, preproc_h5 = _locate_h5_pair(target)
    behavior_repeats = _inspect_behavior_repeats(folder, main_h5) if main_h5 is not None else []
    imaging_planes = _inspect_imaging_planes(main_h5, preproc_h5)
    aux_spans = _collect_auxiliary_bounds(main_h5, preproc_h5)
    curated_csvs = find_curated_roi_csvs(folder)
    meta_lines = _compose_metadata_lines(folder, main_h5 or preproc_h5)

    primary_starts = [r.first_ts for r in behavior_repeats] + [p.first_ts for p in imaging_planes]
    primary_ends = [r.last_ts for r in behavior_repeats] + [p.last_ts for p in imaging_planes]
    use_epoch = any(ts >= ABSOLUTE_EPOCH_FLOOR for ts in primary_starts)
    valid_aux = [sp for sp in aux_spans if (not use_epoch or sp[0] >= ABSOLUTE_EPOCH_FLOOR)]
    starts = primary_starts + [sp[0] for sp in valid_aux]
    ends = primary_ends + [sp[1] for sp in valid_aux]
    first_ts = min(starts) if starts else 0.0
    last_ts = max(ends) if ends else first_ts

    return ExperimentSummary(
        folder=folder,
        name=folder.name if target.is_dir() else target.stem,
        main_h5=main_h5,
        preproc_h5=preproc_h5,
        behavior_repeats=tuple(behavior_repeats),
        imaging_planes=tuple(imaging_planes),
        curated_roi_csvs=tuple(curated_csvs),
        metadata_lines=tuple(meta_lines),
        first_ts=first_ts,
        last_ts=last_ts,
    )
