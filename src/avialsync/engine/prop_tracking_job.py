"""Background worker jobs for 3D/2D physical-prop CSV exports and live derived channels."""

from __future__ import annotations

import csv
import itertools
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
from PySide6.QtCore import QObject, Signal, Slot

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
from avialsync.engine.export_worker import ReaderReference, _close_reader

__all__ = [
    "DerivedPropChannelsWorker",
    "PropTrackingJob",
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
    session: Path | None = None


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
            return frames, reader.time_map.to_master_array(src_t)
        finally:
            _close_reader(reader)

    raw_times = _resolve_video_times(job)
    if is_2d and job.template_2d is not None and job.template_2d.is_file():
        tpl_frames = _read_dlc_frame_indices(job.template_2d)
        if tpl_frames is not None and len(tpl_frames) > 0 and len(raw_times) > 0:
            clipped = np.clip(tpl_frames, 0, len(raw_times) - 1)
            in_range = (tpl_frames >= 0) & (tpl_frames < len(raw_times))
            mapped = job.video_time_map.to_master_array(raw_times[clipped])
            mapped[~in_range] = np.nan
            return tpl_frames, mapped

    frames = np.arange(len(raw_times), dtype=np.int64)
    return frames, job.video_time_map.to_master_array(raw_times)


def _resolve_video_times(job: PropTrackingJob) -> np.ndarray:
    if job.frame_times is not None:
        return np.asarray(job.frame_times, dtype=np.float64)
    if job.video is None or not job.video.is_file():
        raise ExportError("A reference camera video is required to time prop frames.")
    from avialsync.engine.pyav_reader import PyAVReader

    with PyAVReader(job.video) as reader:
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


def _interpolate_column(
    t_col: np.ndarray,
    v_col: np.ndarray,
    g_col: np.ndarray,
    query_src: np.ndarray,
) -> np.ndarray:
    out = np.full(len(query_src), np.nan, dtype=np.float64)
    if len(t_col) == 0 or len(query_src) == 0:
        return out
    t0, t1 = float(t_col[0]), float(t_col[-1])
    finite_q = np.isfinite(query_src) & (query_src >= t0) & (query_src <= t1)
    if not np.any(finite_q):
        return out
    q = query_src[finite_q]
    right = np.searchsorted(t_col, q, side="left")
    exact = (right < len(t_col)) & (np.asarray(t_col[np.minimum(right, len(t_col) - 1)]) == q)
    left = np.maximum(right - 1, 0)
    right_c = np.minimum(right, len(t_col) - 1)

    t_l = np.asarray(t_col[left], dtype=np.float64)
    t_r = np.asarray(t_col[right_c], dtype=np.float64)
    v_l = np.asarray(v_col[left], dtype=np.float64)
    v_r = np.asarray(v_col[right_c], dtype=np.float64)
    gapped = (~exact) & np.asarray(g_col[left], dtype=bool)
    span = t_r - t_l
    alpha = np.where(span > 0.0, (q - t_l) / np.where(span > 0.0, span, 1.0), 0.0)
    interp = np.where(
        exact, np.asarray(v_col[right_c], dtype=np.float64), v_l + alpha * (v_r - v_l)
    )
    interp[gapped | (~np.isfinite(interp))] = np.nan
    out[finite_q] = interp
    return out


def _sample_scalar_series(
    ref: ReaderReference,
    master_times: np.ndarray,
    reference_master_time: float | None,
) -> tuple[np.ndarray, float | None]:
    reader = ref.open()
    try:
        t_col, v_col, g_col = reader.source_reader.mapped_columns()
        q_src = reader.time_map.to_source_array(master_times)
        samples = _interpolate_column(t_col, v_col, g_col, q_src)
        ref_val: float | None = None
        if reference_master_time is not None and np.isfinite(reference_master_time):
            ref_q = reader.time_map.to_source_array(
                np.array([reference_master_time], dtype=np.float64)
            )
            r_arr = _interpolate_column(t_col, v_col, g_col, ref_q)
            if np.isfinite(r_arr[0]):
                ref_val = float(r_arr[0])
        return samples, ref_val
    finally:
        _close_reader(reader)


def _slerp_rows(q0: np.ndarray, q1: np.ndarray, alpha: np.ndarray) -> np.ndarray:
    n0 = q0 / np.maximum(np.linalg.norm(q0, axis=1, keepdims=True), 1e-12)
    n1 = q1 / np.maximum(np.linalg.norm(q1, axis=1, keepdims=True), 1e-12)
    dots = np.sum(n0 * n1, axis=1)
    flip = dots < 0.0
    n1[flip] = -n1[flip]
    dots = np.clip(np.abs(dots), 0.0, 1.0)
    close = dots > 1.0 - 1e-7
    theta = np.arccos(dots)
    sin_t = np.where(close, 1.0, np.sin(theta))
    w0 = np.where(close, 1.0 - alpha, np.sin((1.0 - alpha) * theta) / sin_t)
    w1 = np.where(close, alpha, np.sin(alpha * theta) / sin_t)
    blended = w0[:, None] * n0 + w1[:, None] * n1
    normed = blended / np.maximum(np.linalg.norm(blended, axis=1, keepdims=True), 1e-12)
    return np.asarray(normed, dtype=np.float64)


def _sample_quaternion_series(
    refs: tuple[ReaderReference, ReaderReference, ReaderReference, ReaderReference],
    master_times: np.ndarray,
    reference_master_time: float | None,
) -> tuple[np.ndarray, tuple[float, float, float, float] | None]:
    readers = [r.open() for r in refs]
    try:
        cols = [r.source_reader.mapped_columns() for r in readers]
        t_col = cols[0][0]
        q_src = readers[0].time_map.to_source_array(master_times)
        samples = _slerp_column_set(t_col, cols, q_src)
        ref_quat: tuple[float, float, float, float] | None = None
        if reference_master_time is not None and np.isfinite(reference_master_time):
            ref_q = readers[0].time_map.to_source_array(
                np.array([reference_master_time], dtype=np.float64)
            )
            r_mat = _slerp_column_set(t_col, cols, ref_q)
            if np.all(np.isfinite(r_mat[0])):
                ref_quat = (
                    float(r_mat[0, 0]),
                    float(r_mat[0, 1]),
                    float(r_mat[0, 2]),
                    float(r_mat[0, 3]),
                )
        return samples, ref_quat
    finally:
        for r in readers:
            _close_reader(r)


def _slerp_column_set(
    t_col: np.ndarray,
    cols: list[tuple[np.ndarray, np.ndarray, np.ndarray]],
    query_src: np.ndarray,
) -> np.ndarray:
    out = np.full((len(query_src), 4), np.nan, dtype=np.float64)
    if len(t_col) == 0 or len(query_src) == 0:
        return out
    t0, t1 = float(t_col[0]), float(t_col[-1])
    ok_q = np.isfinite(query_src) & (query_src >= t0) & (query_src <= t1)
    if not np.any(ok_q):
        return out
    q = query_src[ok_q]
    right = np.searchsorted(t_col, q, side="left")
    exact = (right < len(t_col)) & (np.asarray(t_col[np.minimum(right, len(t_col) - 1)]) == q)
    left = np.maximum(right - 1, 0)
    right_c = np.minimum(right, len(t_col) - 1)
    gapped = (~exact) & (
        np.asarray(cols[0][2][left], dtype=bool)
        | np.asarray(cols[1][2][left], dtype=bool)
        | np.asarray(cols[2][2][left], dtype=bool)
        | np.asarray(cols[3][2][left], dtype=bool)
    )
    q_l = np.column_stack([np.asarray(c[1][left], dtype=np.float64) for c in cols])
    q_r = np.column_stack([np.asarray(c[1][right_c], dtype=np.float64) for c in cols])
    valid_rows = (
        (~gapped)
        & np.all(np.isfinite(q_l), axis=1)
        & np.all(np.isfinite(q_r), axis=1)
        & (np.linalg.norm(q_l, axis=1) >= 1e-12)
        & (np.linalg.norm(q_r, axis=1) >= 1e-12)
    )
    if np.any(valid_rows):
        t_l = np.asarray(t_col[left[valid_rows]], dtype=np.float64)
        t_r = np.asarray(t_col[right_c[valid_rows]], dtype=np.float64)
        span = t_r - t_l
        alpha = np.where(span > 0.0, (q[valid_rows] - t_l) / np.where(span > 0.0, span, 1.0), 0.0)
        alpha = np.where(exact[valid_rows], 1.0, np.clip(alpha, 0.0, 1.0))
        sub = _slerp_rows(q_l[valid_rows], q_r[valid_rows], alpha)
        sub_out = np.full((len(q), 4), np.nan, dtype=np.float64)
        sub_out[valid_rows] = sub
        out[ok_q] = sub_out
    return out


class DerivedPropChannelsWorker(QObject):
    """Build cached pyramid channels for one prop's derived kinematics off the UI thread."""

    finished = Signal(str, str, list, dict)  # source_id, cache_dir, channels, units
    error = Signal(str)

    def __init__(self, source_id: str, cache_dir: Path, job: PropTrackingJob) -> None:
        super().__init__()
        self._source_id = source_id
        self._cache_dir = cache_dir
        self._job = job
        self._cancelled = False

    def cancel(self) -> None:
        self._cancelled = True

    @Slot()
    def run(self) -> None:
        try:
            evaluated = evaluate_prop_job_3d(self._job, should_cancel=lambda: self._cancelled)
            if not evaluated.derived:
                raise ExportError("This prop has no derived kinematic channels to plot.")
            times = np.asarray(evaluated.master_times, dtype=np.float64)
            valid_t = np.isfinite(times)
            times = times[valid_t]
            if len(times) > 1:
                order = np.argsort(times, kind="mergesort")
                times = times[order]
                dedup = np.ones(len(times), dtype=bool)
                dedup[:-1] = np.diff(times) > 0.0
            else:
                order = np.arange(len(times), dtype=np.intp)
                dedup = np.ones(len(times), dtype=bool)
            axis = times[dedup]
            if len(axis) == 0:
                raise ExportError("No valid frame timestamps available to plot derived channels.")
            self._cache_dir.mkdir(parents=True, exist_ok=True)
            built: list[str] = []
            for ch_name, values in evaluated.derived.items():
                if self._cancelled:
                    raise ExportError("Derived channel build was cancelled.")
                vals = np.asarray(values, dtype=np.float64)[valid_t][order][dedup]
                PyramidBuilder(self._cache_dir, ch_name).build_and_save(axis, vals)
                built.append(ch_name)
            self.finished.emit(
                self._source_id,
                str(self._cache_dir),
                built,
                dict(evaluated.derived_units),
            )
        except Exception as exc:  # noqa: BLE001 - reported via error signal
            self.error.emit(str(exc))
