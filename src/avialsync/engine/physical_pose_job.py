"""Background jobs for physical mapped animal pose CSV export and live pyramid plotting."""

from __future__ import annotations

import json
import shutil
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
from PySide6.QtCore import QObject, Signal, Slot

from avialsync.core.arena_props import ArenaProp
from avialsync.core.cache import EDITED_SUBDIR, cache_root, write_entry_record
from avialsync.core.calibration import CameraModel
from avialsync.core.edit_program import EditProgram
from avialsync.core.errors import ExportError
from avialsync.core.physical_animal_form import (
    PhysicalBodyFormSpec,
    PhysicalMappedPoseResult,
    evaluate_physical_mapped_pose,
)
from avialsync.core.physical_pose_export import is_zone_channel, write_physical_mapped_pose_csv
from avialsync.core.physical_props import PhysicalProp
from avialsync.core.prop_feature_catalog import sanitize_feature_token, unique_feature_id
from avialsync.core.pyramid import PyramidBuilder, PyramidReader
from avialsync.core.roi_calibration import PhysicalROICalibration
from avialsync.core.rois import ROISpec
from avialsync.core.timeline import TimeMap
from avialsync.engine.export_worker import ReaderReference, _close_reader
from avialsync.engine.prop_tracking_sampling import _to_master_bounded

__all__ = [
    "DerivedPhysicalPoseWorker",
    "PhysicalMappedPoseJob",
    "evaluate_physical_pose_job",
    "physical_pose_cache_dir",
    "run_physical_mapped_pose_job",
]


@dataclass(frozen=True)
class PhysicalMappedPoseJob:
    """Plain-data snapshot for evaluating and exporting physical mapped animal pose."""

    target: Path
    source: Path
    axes: Mapping[str, Sequence[ReaderReference]]
    time_axis: ReaderReference | None = None
    edit_program: EditProgram | None = None
    frame_times: np.ndarray | None = None
    time_map: TimeMap = field(default_factory=TimeMap)
    calibration: PhysicalROICalibration | None = None
    arena: ArenaProp | None = None
    rois: tuple[ROISpec, ...] = ()
    props: tuple[PhysicalProp, ...] = ()
    form_spec: PhysicalBodyFormSpec | None = None
    camera_model: CameraModel | None = None
    selected_parts: tuple[str, ...] | None = None
    include_speeds: bool = True
    include_form: bool = True
    include_zones: bool = True
    provenance_sources: tuple[Path, ...] = ()
    session: Path | None = None


def physical_pose_cache_dir(label: str | Path) -> Path:
    """Return a unique per-user pyramid cache directory for live physical-pose plotting."""
    stem = Path(label).stem if isinstance(label, Path) else str(label)
    slug = sanitize_feature_token(stem) or "pose"
    return cache_root() / "sources" / f"physical-pose-{slug}-{uuid.uuid4().hex[:12]}"


def _manifest_matches_program(cache_dir: Path, program: EditProgram) -> bool:
    if cache_dir.parent.name != EDITED_SUBDIR:
        return False
    manifest = cache_dir / "manifest.json"
    if not manifest.is_file():
        return False
    try:
        payload = json.loads(manifest.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError):
        return False
    return isinstance(payload, dict) and payload.get("fingerprint") == program.fingerprint


def _read_base_values(ref: ReaderReference, use_base: bool) -> tuple[np.ndarray, np.ndarray]:
    mapped = ref.open()
    try:
        if use_base and ref.cache_dir.parent.name == EDITED_SUBDIR:
            base_dir = ref.cache_dir.parent.parent
            raw_reader = PyramidReader(base_dir, ref.channel_id)
            try:
                cols_r = raw_reader.mapped_columns()
                return np.asarray(cols_r[0], dtype=np.float64).copy(), np.asarray(
                    cols_r[1], dtype=np.float64
                ).copy()
            finally:
                raw_reader.close()
        cols_m = mapped.source_reader.mapped_columns()
        return np.asarray(cols_m[0], dtype=np.float64).copy(), np.asarray(
            cols_m[1], dtype=np.float64
        ).copy()
    finally:
        _close_reader(mapped)


def _apply_edit_program(
    raw_tracks: dict[str, np.ndarray], program: EditProgram
) -> dict[str, np.ndarray]:
    if not program:
        return raw_tracks
    corrected = {part: arr.copy() for part, arr in raw_tracks.items()}
    for (raw_point, index), (cx, cy) in program.corrections.items():
        arr = corrected.get(raw_point)
        if arr is not None and 0 <= index < len(arr):
            arr[index, 0] = float(cx)
            arr[index, 1] = float(cy)
    out: dict[str, np.ndarray] = {}
    for part, base_arr in corrected.items():
        dest = base_arr.copy()
        for seg in program.segments_for(part):
            donor = corrected.get(seg.source)
            if donor is None:
                continue
            s0, s1 = seg.bounded(min(len(dest), len(donor)))
            if s0 < s1:
                dest[s0:s1] = donor[s0:s1]
        out[part] = dest
    return out


def _read_job_tracks(
    job: PhysicalMappedPoseJob,
    should_cancel: Callable[[], bool] | None,
) -> tuple[dict[str, np.ndarray], np.ndarray | None, TimeMap]:
    if not job.axes:
        raise ExportError(f"Pose source {job.source.name} has no coordinate channels to map.")
    prog = job.edit_program
    all_mat = bool(
        prog
        and all(
            _manifest_matches_program(r.cache_dir, prog) for rs in job.axes.values() for r in rs
        )
    )
    use_base = bool(prog) and not all_mat
    first_t: np.ndarray | None = None
    first_tmap = job.time_map
    tracks: dict[str, np.ndarray] = {}
    for part, refs in job.axes.items():
        if should_cancel is not None and should_cancel():
            raise ExportError("Physical pose export was cancelled.")
        if len(refs) < 2:
            continue
        cols: list[np.ndarray] = []
        for ref in refs[:3]:
            t_col, v_col = _read_base_values(ref, use_base=use_base)
            if first_t is None:
                first_t, first_tmap = t_col, (ref.time_map or first_tmap)
            cols.append(v_col)
        m_len = min(len(c) for c in cols)
        tracks[part] = np.column_stack([c[:m_len] for c in cols])
    if not tracks:
        raise ExportError(f"No 2D or 3D bodypart tracks found in {job.source.name}.")
    n_rows = min(len(arr) for arr in tracks.values())
    tracks = {part: arr[:n_rows] for part, arr in tracks.items()}
    if use_base and prog is not None:
        tracks = _apply_edit_program(tracks, prog)
    return tracks, first_t, first_tmap


def _resolve_pose_tracks_and_clock(
    job: PhysicalMappedPoseJob,
    should_cancel: Callable[[], bool] | None,
) -> tuple[np.ndarray, np.ndarray, dict[str, np.ndarray]]:
    raw_tracks, first_t, first_tmap = _read_job_tracks(job, should_cancel)
    n_rows = len(next(iter(raw_tracks.values())))
    if job.time_axis is not None:
        t_reader = job.time_axis.open()
        try:
            src_t = np.asarray(t_reader.source_reader.mapped_columns()[0], dtype=np.float64)[
                :n_rows
            ]
            t_map = t_reader.time_map
        finally:
            _close_reader(t_reader)
    elif first_t is not None:
        src_t, t_map = first_t[:n_rows], first_tmap
    else:
        src_t, t_map = np.arange(n_rows, dtype=np.float64), job.time_map
    if job.frame_times is not None and len(job.frame_times) >= n_rows:
        master_t = _to_master_bounded(
            job.time_map, np.asarray(job.frame_times, dtype=np.float64)[:n_rows]
        )
        return np.arange(n_rows, dtype=np.int64), master_t, raw_tracks
    master_t = _to_master_bounded(t_map, src_t)
    dt_med = 0.0
    if len(src_t) >= 2:
        pos_dt = np.diff(src_t)
        pos_dt = pos_dt[np.isfinite(pos_dt) & (pos_dt > 1e-6)]
        dt_med = float(np.median(pos_dt)) if len(pos_dt) else 0.0
    fin_t = src_t[np.isfinite(src_t)]
    t0 = float(fin_t[0]) if len(fin_t) else 0.0
    frames = (
        np.rint((src_t - t0) / dt_med).astype(np.int64)
        if dt_med > 1e-6 and len(fin_t) == len(src_t)
        else np.arange(n_rows, dtype=np.int64)
    )
    return frames, master_t, raw_tracks


def evaluate_physical_pose_job(
    job: PhysicalMappedPoseJob,
    *,
    should_cancel: Callable[[], bool] | None = None,
) -> PhysicalMappedPoseResult:
    """Read pose columns, apply ``EditProgram`` repairs, and compute physical mapped pose."""
    if should_cancel is not None and should_cancel():
        raise ExportError("Physical pose export was cancelled.")
    frames, master_t, tracks = _resolve_pose_tracks_and_clock(job, should_cancel)
    if should_cancel is not None and should_cancel():
        raise ExportError("Physical pose export was cancelled.")
    return evaluate_physical_mapped_pose(
        frames,
        master_t,
        tracks,
        calibration=job.calibration,
        arena=job.arena,
        rois=job.rois,
        props=job.props,
        form_spec=job.form_spec,
        camera_model=job.camera_model,
    )


def run_physical_mapped_pose_job(
    job: PhysicalMappedPoseJob,
    *,
    should_cancel: Callable[[], bool] | None = None,
) -> str:
    """Evaluate *job* and atomically publish the physical mapped pose CSV + companion JSON."""
    result = evaluate_physical_pose_job(job, should_cancel=should_cancel)
    sources = job.provenance_sources if job.provenance_sources else (job.source,)
    written = write_physical_mapped_pose_csv(
        job.target,
        result,
        selected_parts=job.selected_parts,
        include_speeds=job.include_speeds,
        include_form=job.include_form,
        include_zones=job.include_zones,
        sources=sources,
        session=job.session,
    )
    parts = (
        list(result.mapped_points)
        if job.selected_parts is None
        else [p for p in job.selected_parts if p in result.mapped_points]
    )
    return (
        f"{len(parts)} physical bodypart(s) ({result.units}) in "
        f"{len(result.frame_indices)} row(s) → {written.name}"
    )


def _monotonic_axis(times: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    valid = np.isfinite(times)
    fin = times[valid]
    if len(fin) > 1:
        order = np.argsort(fin, kind="mergesort")
        srt = fin[order]
        dedup = np.ones(len(srt), dtype=bool)
        dedup[:-1] = np.diff(srt) > 0.0
    else:
        order = np.arange(len(fin), dtype=np.intp)
        srt = fin
        dedup = np.ones(len(fin), dtype=bool)
    axis = srt[dedup]
    if len(axis) == 0:
        raise ExportError("No valid timestamps available to build physical pose plot channels.")
    return axis, valid, order, dedup


class DerivedPhysicalPoseWorker(QObject):
    """Build cached pyramid channels for physical animal pose & body form off the UI thread."""

    finished = Signal(str, str, list, dict)  # source_id, cache_dir, channels, units
    error = Signal(str)

    def __init__(
        self,
        source_id: str,
        cache_dir_or_job: Path | str | PhysicalMappedPoseJob,
        job: PhysicalMappedPoseJob | None = None,
    ) -> None:
        super().__init__()
        self._source_id = str(source_id)
        if isinstance(cache_dir_or_job, PhysicalMappedPoseJob):
            self._job = cache_dir_or_job
            self._cache_dir = physical_pose_cache_dir(self._job.source or source_id)
        else:
            if job is None:
                raise TypeError("DerivedPhysicalPoseWorker requires a PhysicalMappedPoseJob.")
            self._cache_dir = Path(cache_dir_or_job)
            self._job = job
        self._cancelled = False

    def cancel(self) -> None:
        self._cancelled = True

    @Slot()
    def run(self) -> None:
        created = False
        try:
            res = evaluate_physical_pose_job(self._job, should_cancel=lambda: self._cancelled)
            axis, valid, order, dedup = _monotonic_axis(res.times_s)
            self._cache_dir.mkdir(parents=True, exist_ok=True)
            created = True
            write_entry_record(self._cache_dir, self._job.source)
            series: list[tuple[str, np.ndarray, str]] = []
            parts = (
                list(res.mapped_points)
                if self._job.selected_parts is None
                else [p for p in self._job.selected_parts if p in res.mapped_points]
            )
            used_parts: set[str] = set()
            for p in parts:
                tok = unique_feature_id(sanitize_feature_token(p) or "part", used_parts)
                xyz = res.mapped_points[p]
                for idx_a, ax in enumerate(("x", "y", "z")):
                    series.append((f"{tok}_{ax}", xyz[:, idx_a], res.units))
                if self._job.include_speeds and p in res.part_speeds:
                    series.append((f"{tok}_speed", res.part_speeds[p], f"{res.units}/s"))
            for ch_name, arr in res.form_channels.items():
                z_ch = is_zone_channel(ch_name)
                if (z_ch and not self._job.include_zones) or (
                    not z_ch and not self._job.include_form
                ):
                    continue
                series.append((ch_name, arr, res.form_units.get(ch_name, "")))
            built: list[str] = []
            units_out: dict[str, str] = {}
            seen: set[str] = set()
            for name, vals_raw, unit_s in series:
                if self._cancelled:
                    raise ExportError("Physical pose channel build was cancelled.")
                ch_out = unique_feature_id(name, seen)
                vals = np.asarray(vals_raw, dtype=np.float64)[valid][order][dedup]
                PyramidBuilder(self._cache_dir, ch_out).build_and_save(axis, vals)
                built.append(ch_out)
                units_out[ch_out] = unit_s
            self.finished.emit(self._source_id, str(self._cache_dir), built, units_out)
        except Exception as exc:  # noqa: BLE001 - reported via error signal
            if created:
                shutil.rmtree(self._cache_dir, ignore_errors=True)
            self.error.emit(str(exc))
