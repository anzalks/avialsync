"""Background worker jobs for 3D/2D physical-prop CSV exports and live derived channels."""

from __future__ import annotations

import csv
import itertools
import shutil
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
from PySide6.QtCore import QObject, Signal, Slot

from avialsync.core.cache import write_entry_record
from avialsync.core.calibration import CameraModel
from avialsync.core.errors import ExportError
from avialsync.core.physical_props import PhysicalProp
from avialsync.core.pose_header import parse_pose_header
from avialsync.core.prop_tracking_export import (
    PropEvaluated3D,
    evaluate_prop_3d,
    project_prop_to_camera,
    write_prop_2d_csv,
    write_prop_3d_csv,
)
from avialsync.core.pyramid import PyramidBuilder
from avialsync.core.timeline import TimeMap
from avialsync.core.trials import FrameGaps
from avialsync.core.video_timing import PTS_EPSILON_S, frame_index_at
from avialsync.engine.export_worker import ReaderReference, _close_reader
from avialsync.engine.prop_tracking_sampling import (
    _ULP_SLACK_S,
    _interpolate_column,
    _sample_quaternion_series,
    _sample_scalar_series,
    _slerp_column_set,
    _slerp_rows,
    _to_master_bounded,
    _to_source_bounded,
)

__all__ = [
    "DerivedPropChannelsWorker",
    "PropTrackingJob",
    "_ULP_SLACK_S",
    "_interpolate_column",
    "_sample_quaternion_series",
    "_sample_scalar_series",
    "_slerp_column_set",
    "_slerp_rows",
    "_to_master_bounded",
    "_to_source_bounded",
    "evaluate_prop_job_3d",
    "run_prop_tracking_job",
]


@dataclass(frozen=True)
class PropTrackingJob:
    """Plain-data snapshot for writing one 3D or per-camera 2D prop tracking CSV."""

    target: Path
    prop: PhysicalProp
    selected_features: tuple[str, ...]
    include_derived: bool = True
    export_2d: bool = False
    camera: CameraModel | None = None
    camera_name: str = ""
    cameras_3d: Mapping[str, CameraModel] = field(default_factory=dict)
    video: Path | None = None
    video_time_map: TimeMap = field(default_factory=TimeMap)
    frame_times: np.ndarray | None = None
    ref_video: Path | None = None
    ref_video_time_map: TimeMap = field(default_factory=TimeMap)
    ref_frame_times: np.ndarray | None = None
    template_2d: Path | None = None
    pose_3d_clock: ReaderReference | None = None
    pose_3d_fps: float = 0.0
    pose_3d_start_epoch: float = 0.0
    scalar_channel: ReaderReference | None = None
    quaternion_channels: (
        tuple[ReaderReference, ReaderReference, ReaderReference, ReaderReference] | None
    ) = None
    reference_master_time: float | None = None
    provenance_sources: tuple[Path, ...] = ()
    cache_source: Path | None = None
    session: Path | None = None
    derived_prefix: str | None = None


def run_prop_tracking_job(
    job: PropTrackingJob,
    *,
    should_cancel: Callable[[], bool] | None = None,
) -> str:
    """Evaluate *job.prop* on its target frame grid and publish the 3D or 2D CSV."""
    evaluated = evaluate_prop_job_3d(job, should_cancel=should_cancel)
    is_2d = job.export_2d or job.camera is not None
    if not is_2d:
        report = write_prop_3d_csv(
            job.target,
            evaluated,
            sources=job.provenance_sources,
            session=job.session,
        )
        extra = (
            f" + {len(report.derived_channels)} derived channel(s)"
            if report.derived_channels
            else ""
        )
        return (
            f"{len(report.landmarks)} 3D prop feature(s){extra} in "
            f"{report.rows} row(s) → {job.target.name}"
        )
    projected = project_prop_to_camera(job.prop, job.camera, evaluated, camera_name=job.camera_name)
    report = write_prop_2d_csv(
        job.target,
        evaluated.frame_indices,
        projected,
        sources=job.provenance_sources,
        session=job.session,
    )
    return f"{len(report.landmarks)} 2D prop feature(s) in {report.rows} row(s) → {job.target.name}"


def evaluate_prop_job_3d(
    job: PropTrackingJob,
    *,
    should_cancel: Callable[[], bool] | None = None,
) -> PropEvaluated3D:
    """Resolve frame indices, master times, and sensor samples, then evaluate 3D prop points."""
    if should_cancel is not None and should_cancel():
        raise ExportError("Prop tracking export was cancelled.")
    frames, master_times = _resolve_grid(job)
    ref_frames = _resolve_reference_frames(job, frames, master_times)
    scalar_vals: np.ndarray | None = None
    scalar_ref: float | None = None
    if job.scalar_channel is not None:
        scalar_vals, scalar_ref = _sample_scalar_series(
            job.scalar_channel, master_times, job.reference_master_time
        )
    quat_vals: np.ndarray | None = None
    quat_ref: tuple[float, float, float, float] | None = None
    if job.quaternion_channels is not None:
        quat_vals, quat_ref = _sample_quaternion_series(
            job.quaternion_channels, master_times, job.reference_master_time
        )
    if should_cancel is not None and should_cancel():
        raise ExportError("Prop tracking export was cancelled.")
    return evaluate_prop_3d(
        job.prop,
        frames,
        master_times,
        cameras=job.cameras_3d,
        selected_features=job.selected_features,
        include_derived=job.include_derived,
        scalar_samples=scalar_vals,
        scalar_reference=scalar_ref,
        quaternion_samples=quat_vals,
        quaternion_reference=quat_ref,
        reference_frames=ref_frames,
        derived_prefix=job.derived_prefix,
    )


def _resolve_grid(job: PropTrackingJob) -> tuple[np.ndarray, np.ndarray]:
    is_2d = job.export_2d or job.camera is not None
    if not is_2d and job.pose_3d_clock is not None:
        reader = job.pose_3d_clock.open()
        try:
            src_t = np.asarray(reader.source_reader.mapped_columns()[0], dtype=np.float64)
            if job.pose_3d_fps > 0.0:
                frames = np.rint((src_t - job.pose_3d_start_epoch) * job.pose_3d_fps).astype(
                    np.int64
                )
            else:
                frames = np.arange(len(src_t), dtype=np.int64)
            return frames, _to_master_bounded(reader.time_map, src_t)
        finally:
            _close_reader(reader)

    raw_times = _read_video_times(job.frame_times, job.video)
    if is_2d and job.template_2d is not None and job.template_2d.is_file():
        tpl_frames = _read_dlc_frame_indices(job.template_2d)
        if tpl_frames is not None and len(tpl_frames) > 0 and len(raw_times) > 0:
            in_range = (tpl_frames >= 0) & (tpl_frames < len(raw_times))
            if np.any(in_range):
                valid_tpl = tpl_frames[in_range]
                return valid_tpl, _to_master_bounded(job.video_time_map, raw_times[valid_tpl])

    frames = np.arange(len(raw_times), dtype=np.int64)
    return frames, _to_master_bounded(job.video_time_map, raw_times)


def _resolve_reference_frames(
    job: PropTrackingJob,
    frames: np.ndarray,
    master_times: np.ndarray,
) -> np.ndarray:
    """Resolve causal presentation frame indices on ``prop.context.reference_camera``."""
    ref_times: np.ndarray | None = None
    ref_tmap = job.ref_video_time_map
    if job.ref_frame_times is not None or (job.ref_video is not None and job.ref_video.is_file()):
        ref_times = _read_video_times(job.ref_frame_times, job.ref_video)
    elif (
        job.pose_3d_clock is None
        and (
            not job.prop.context.reference_camera
            or not job.camera_name
            or job.camera_name == job.prop.context.reference_camera
        )
        and (job.frame_times is not None or (job.video is not None and job.video.is_file()))
    ):
        ref_times = _read_video_times(job.frame_times, job.video)
        ref_tmap = job.video_time_map

    if ref_times is None or len(ref_times) == 0:
        return np.where(np.isfinite(master_times), frames, -1).astype(np.int64)

    ref_src = _to_source_bounded(ref_tmap, master_times)
    frame_gaps = FrameGaps(ref_times)
    lower = float(ref_times[0]) - PTS_EPSILON_S
    tail_dt = float(ref_times[-1] - ref_times[-2]) if len(ref_times) >= 2 else (1.0 / 30.0)
    upper = float(ref_times[-1]) + max(tail_dt - PTS_EPSILON_S, PTS_EPSILON_S)
    out = np.full(len(master_times), -1, dtype=np.int64)
    for i, src_t in enumerate(ref_src):
        val = float(src_t)
        if np.isfinite(val) and lower <= val <= upper and not frame_gaps.in_gap(val):
            out[i] = frame_index_at(ref_times, val)
    return out


def _read_video_times(frame_times: np.ndarray | None, video: Path | None) -> np.ndarray:
    if frame_times is not None:
        return np.asarray(frame_times, dtype=np.float64)
    if video is None or not video.is_file():
        raise ExportError("A reference camera video is required to time prop frames.")
    from avialsync.engine.pyav_reader import PyAVReader

    with PyAVReader(video) as reader:
        return np.asarray(reader.frame_times, dtype=np.float64).copy()


def _read_dlc_frame_indices(path: Path) -> np.ndarray | None:
    try:
        with open(path, newline="", encoding="utf-8") as handle:
            reader = csv.reader(handle)
            peeked = list(itertools.islice(reader, 4))
            header = parse_pose_header(peeked)
            if header is None:
                return None
            indices: list[int] = []
            for row in itertools.chain(peeked[header.rows :], reader):
                if not row:
                    continue
                indices.append(int(float(row[0])))
            return np.asarray(indices, dtype=np.int64)
    except (OSError, ValueError, UnicodeError):
        return None


class DerivedPropChannelsWorker(QObject):
    """Build cached pyramid channels for one prop's derived kinematics off the UI thread."""

    finished = Signal(str, str, list, dict)  # source_id, cache_dir, channels, units
    error = Signal(str)

    def __init__(self, source_id: str, cache_dir: Path, job: PropTrackingJob) -> None:
        super().__init__()
        self._source_id, self._cache_dir, self._job = source_id, cache_dir, job
        self._cancelled = False

    def cancel(self) -> None:
        self._cancelled = True

    @Slot()
    def run(self) -> None:
        created = False
        try:
            evaluated = evaluate_prop_job_3d(self._job, should_cancel=lambda: self._cancelled)
            if not evaluated.derived:
                raise ExportError("This prop has no derived kinematic channels to plot.")
            axis, valid_t, order, dedup = _monotonic_time_axis(evaluated.master_times)
            self._cache_dir.mkdir(parents=True, exist_ok=True)
            created = True
            record_src = self._job.cache_source or (
                self._job.provenance_sources[0]
                if self._job.provenance_sources
                else self._job.target
            )
            write_entry_record(self._cache_dir, record_src)
            built: list[str] = []
            for ch_name, values in evaluated.derived.items():
                if self._cancelled:
                    raise ExportError("Derived channel build was cancelled.")
                vals = np.asarray(values, dtype=np.float64)[valid_t][order][dedup]
                PyramidBuilder(self._cache_dir, ch_name).build_and_save(axis, vals)
                built.append(ch_name)
            self.finished.emit(
                self._source_id, str(self._cache_dir), built, dict(evaluated.derived_units)
            )
        except Exception as exc:  # noqa: BLE001 - reported via error signal
            if created:
                shutil.rmtree(self._cache_dir, ignore_errors=True)
            self.error.emit(str(exc))


def _monotonic_time_axis(
    master_times: np.ndarray,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    times = np.asarray(master_times, dtype=np.float64)
    valid_t = np.isfinite(times)
    finite_times = times[valid_t]
    if len(finite_times) > 1:
        order = np.argsort(finite_times, kind="mergesort")
        sorted_times = finite_times[order]
        dedup = np.ones(len(sorted_times), dtype=bool)
        dedup[:-1] = np.diff(sorted_times) > 0.0
    else:
        order = np.arange(len(finite_times), dtype=np.intp)
        sorted_times = finite_times
        dedup = np.ones(len(finite_times), dtype=bool)
    axis = sorted_times[dedup]
    if len(axis) == 0:
        raise ExportError("No valid frame timestamps available to plot derived channels.")
    return axis, valid_t, order, dedup
