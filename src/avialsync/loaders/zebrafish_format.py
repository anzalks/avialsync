"""Headless schema detection, timestamp sanitization, and sidecar parsers for zebrafish data."""

from __future__ import annotations

import csv
import json
import re
from pathlib import Path
from typing import Any

import h5py
import numpy as np

from avialsync.core.interval_series import sample_interval_grid
from avialsync.core.session_time import ABSOLUTE_EPOCH_FLOOR
from avialsync.loaders.hdf5_io import open_readonly_hdf5
from avialsync.loaders.joined_parts import probe_video_dimensions as _probe_video_dims

REPEAT_BEHAVIOR_RE = re.compile(r"^repeat(?P<repeat>\d+)$")
PLANE_GROUP_RE = re.compile(
    r"^repeat(?P<repeat>\d+)_tile(?P<tile>\d+)_z(?P<z>\d+)_(?P<wavelength>\d+)nm$"
)
FISH_GROUP_RE = re.compile(r"^fish(?P<fish>\d+)$")
PREPROC_SUFFIX = "_preprocessed_data.h5"

#: Derived registration or diagnostic files deliberately ignored during session scan.
IGNORED_STATIC_SUFFIXES = frozenset(
    {".tif", ".tiff", ".nrrd", ".png", ".jpg", ".jpeg", ".bmp", ".db", ".gz"}
)


def decode_h5_str(value: Any) -> str:
    """Convert an HDF5 scalar, byte string, or 1-element array into a clean Python string."""
    if isinstance(value, np.ndarray) and value.ndim == 0:
        value = value.item()
    if isinstance(value, (bytes, np.bytes_)):
        return value.decode("utf-8", errors="replace").strip()
    return str(value).strip()


def decode_h5_str_list(value: Any) -> list[str]:
    """Decode an HDF5 string sequence attribute (e.g. ``@column_names``)."""
    if value is None:
        return []
    if isinstance(value, (str, bytes, np.bytes_)):
        return [decode_h5_str(value)]
    arr = np.asarray(value)
    if arr.ndim == 0:
        return [decode_h5_str(arr.item())]
    return [decode_h5_str(item) for item in arr.tolist()]


def is_curated_roi_csv(path: Path) -> bool:
    """Return True when *path* is a ``plane,cell_id,...`` curated ROI table rather than a trace."""
    try:
        if not path.is_file() or path.suffix.lower() != ".csv":
            return False
        with path.open("r", encoding="utf-8-sig", errors="replace") as handle:
            first_line = handle.readline(512).strip()
    except OSError:
        return False
    if not first_line:
        return False
    cols = [part.strip().lower() for part in first_line.split(",")]
    return len(cols) >= 2 and cols[0] == "plane" and cols[1] == "cell_id"


def parse_curated_roi_csv(path: Path) -> dict[str, dict[int, str]]:
    """Parse ``plane,cell_id,...`` rows into ``{plane_tag: {10000 + cell_id: description}}``."""
    curated: dict[str, dict[int, str]] = {}
    if not is_curated_roi_csv(path):
        return curated
    try:
        with path.open("r", encoding="utf-8-sig", newline="") as handle:
            for row in csv.DictReader(handle):
                plane = (row.get("plane") or "").strip()
                cell_raw = (row.get("cell_id") or "").strip()
                if not plane or not cell_raw:
                    continue
                try:
                    cell_id = int(float(cell_raw))
                except ValueError:
                    continue
                unit_id = cell_id if cell_id >= 10000 else 10000 + cell_id
                extras = [
                    f"{k.strip()}={str(v).strip()}"
                    for k, v in row.items()
                    if k and k.strip().lower() not in ("plane", "cell_id") and v is not None
                ]
                note = f"Curated {path.name}: cell_id={cell_id}"
                if extras:
                    note += f" ({', '.join(extras)})"
                curated.setdefault(plane, {})[unit_id] = note
    except OSError:
        return {}
    return curated


def find_curated_roi_csvs(folder: Path) -> list[Path]:
    """Return sorted curated ROI CSV tables directly inside *folder*."""
    try:
        children = sorted(folder.iterdir())
    except OSError:
        return []
    return [child for child in children if is_curated_roi_csv(child)]


def is_zebrafish_h5_file(path: Path) -> bool:
    """Cheaply verify whether *path* is a zebrafish behavior or 2P HDF5 container."""
    try:
        if not path.is_file() or path.suffix.lower() not in (".hdf5", ".h5"):
            return False
    except OSError:
        return False
    try:
        with open_readonly_hdf5(path) as h5:
            attrs = set(h5.attrs.keys())
            if "experiment_ID" in attrs or ("setup_index" in attrs and "arena_index" in attrs):
                if any(REPEAT_BEHAVIOR_RE.match(k) or PLANE_GROUP_RE.match(k) for k in h5.keys()):
                    return True
            for key in h5.keys():
                if not (REPEAT_BEHAVIOR_RE.match(key) or PLANE_GROUP_RE.match(key)):
                    continue
                grp = h5[key]
                if isinstance(grp, h5py.Group) and (
                    set(grp.keys())
                    & {"raw_data", "mc_data", "preprocessed_data", "all_bout_data_pandas"}
                ):
                    return True
    except (OSError, ValueError, KeyError):
        return False
    return False


def is_zebrafish_experiment_dir(path: Path) -> bool:
    """Return True if *path* is a single zebrafish experiment folder."""
    try:
        if not path.is_dir():
            return False
        children = list(path.iterdir())
    except OSError:
        return False
    return any(
        not child.name.startswith(".")
        and child.suffix.lower() in (".hdf5", ".h5")
        and is_zebrafish_h5_file(child)
        for child in children
    )


def zebrafish_child_experiments(path: Path) -> list[Path]:
    """Return direct child experiment directories when *path* is a multi-experiment folder."""
    try:
        if not path.is_dir() or is_zebrafish_experiment_dir(path):
            return []
        children = sorted(child for child in path.iterdir() if not child.name.startswith("."))
    except OSError:
        return []
    return [child for child in children if is_zebrafish_experiment_dir(child)]


def parse_experiment_info_txt(folder: Path) -> dict[str, str]:
    """Parse ``experiment_information.txt`` key/value lines when present."""
    info_path = folder / "experiment_information.txt"
    result: dict[str, str] = {}
    if not info_path.is_file():
        return result
    try:
        for line in info_path.read_text(encoding="utf-8", errors="replace").splitlines():
            if ":" in line:
                key, _, val = line.partition(":")
                if key.strip():
                    result[key.strip()] = val.strip()
    except OSError:
        return {}
    return result


def parse_elabftw_json(folder: Path) -> dict[str, Any]:
    """Read ``.elabftw_experiment_ids.json`` when present."""
    elab_path = folder / ".elabftw_experiment_ids.json"
    if not elab_path.is_file():
        return {}
    try:
        data = json.loads(elab_path.read_text(encoding="utf-8", errors="replace"))
        return dict(data) if isinstance(data, dict) else {}
    except (OSError, ValueError, TypeError):
        return {}


def probe_video_dimensions(video_path: Path) -> tuple[int, int]:
    """Read ``(width, height)`` from a video container header via PyAV without decoding."""
    return _probe_video_dims(video_path) or (0, 0)


def resolve_single_mp4_timestamps(video_path: Path) -> tuple[Path, str] | None:
    """Locate ``(h5_path, dataset_path)`` holding Unix frame timestamps for a zebrafish MP4."""
    sibling_h5 = video_path.with_suffix(".hdf5")
    if sibling_h5.is_file():
        try:
            with open_readonly_hdf5(sibling_h5) as h5:
                if "timestamps" in h5 and isinstance(h5["timestamps"], h5py.Dataset):
                    return sibling_h5, "/timestamps"
        except OSError:
            pass
    match = re.search(r"(repeat\d+)", video_path.stem)
    if match is None or "background_movie" in video_path.stem.lower():
        return None
    ds_path = f"/{match.group(1)}/raw_data/freely_swimming_full_movie_timestamps"
    try:
        candidates = sorted(video_path.parent.glob("*.hdf5"))
    except OSError:
        return None
    for cand in candidates:
        if cand == sibling_h5:
            continue
        try:
            with open_readonly_hdf5(cand) as h5:
                if ds_path in h5 and isinstance(h5[ds_path], h5py.Dataset):
                    return cand, ds_path
        except OSError:
            continue
    return None


def read_pandas_block_column(pd_grp: h5py.Group, column_name: str) -> np.ndarray | None:
    """Read a named column across PyTables/pandas ``block<N>_items`` / ``block<N>_values``.

    Automatically converts integer ``datetime64[ns]`` Unix timestamps (``> 1e14``)
    into float64 Unix epoch seconds so stimulus-aligned pandas tables retain their
    true wall-clock timeline positions.
    """
    block_idx = 0
    while f"block{block_idx}_items" in pd_grp and f"block{block_idx}_values" in pd_grp:
        items_ds = pd_grp[f"block{block_idx}_items"]
        vals_ds = pd_grp[f"block{block_idx}_values"]
        if isinstance(items_ds, h5py.Dataset) and isinstance(vals_ds, h5py.Dataset):
            items = decode_h5_str_list(items_ds[:])
            if column_name in items and vals_ds.ndim == 2 and vals_ds.shape[0] > 0:
                col_i = items.index(column_name)
                arr = np.asarray(vals_ds[:, col_i], dtype=np.float64)
                if vals_ds.dtype.kind in ("i", "u"):
                    finite = arr[np.isfinite(arr)]
                    if finite.size > 0 and float(np.median(np.abs(finite[:64]))) > 1e14:
                        arr = arr * 1e-9
                return np.ascontiguousarray(arr, dtype=np.float64)
        block_idx += 1
    return None


def pandas_block_bounds(pd_grp: h5py.Group, *column_names: str) -> tuple[float, float] | None:
    """Return ``(min_ts, max_ts)`` across one or more columns in a pandas HDFStore group."""
    mins: list[float] = []
    maxs: list[float] = []
    for name in column_names:
        col = read_pandas_block_column(pd_grp, name)
        if col is None or col.size == 0:
            continue
        finite = col[np.isfinite(col)]
        if finite.size > 0:
            mins.append(float(np.min(finite)))
            maxs.append(float(np.max(finite)))
    if not mins:
        return None
    return min(mins), max(maxs)


def paint_interval_grid(
    intervals: np.ndarray,
    baseline: float,
    span: tuple[float, float] | None = None,
    rate_hz: float = 25.0,
) -> tuple[np.ndarray, np.ndarray] | None:
    """Sample ``(t_start, t_end, value)`` intervals onto a uniform time grid."""
    if intervals.ndim != 2 or intervals.shape[0] == 0 or intervals.shape[1] < 3:
        return None
    finite_mask = (
        np.isfinite(intervals[:, 0])
        & np.isfinite(intervals[:, 1])
        & np.isfinite(intervals[:, 2])
        & (intervals[:, 1] >= intervals[:, 0])
    )
    valid = intervals[finite_mask]
    if valid.shape[0] == 0 and span is None:
        return None
    merged_span: tuple[float, float] | None = None
    mins: list[float] = []
    maxs: list[float] = []
    if valid.shape[0] > 0:
        mins.append(float(np.min(valid[:, 0])))
        maxs.append(float(np.max(valid[:, 1])))
    if span is not None and np.isfinite(span[0]) and np.isfinite(span[1]) and span[1] > span[0]:
        mins.append(float(span[0]))
        maxs.append(float(span[1]))
    if not mins:
        return None
    merged_span = (min(mins), max(maxs))
    order = np.argsort(valid[:, 0], kind="mergesort") if valid.shape[0] > 0 else np.empty(0, int)
    ordered = valid[order] if valid.shape[0] > 0 else np.empty((0, 3), dtype=np.float64)
    sampled = sample_interval_grid(
        ordered[:, 0],
        ordered[:, 1],
        ordered[:, 2],
        span=merged_span,
        target_rate_hz=max(rate_hz, 1.0),
        baseline=baseline,
    )
    return (sampled[0], sampled[1]) if sampled is not None else None


def dataset_end_bounds(ds: Any) -> tuple[float, float] | None:
    """Return ``(min, max)`` from the first/last entries of a 1D or 2D time-column dataset."""
    if not isinstance(ds, h5py.Dataset) or ds.shape[0] == 0:
        return None
    t0 = float(ds[0] if ds.ndim == 1 else ds[0, 0])
    t1 = float(ds[-1] if ds.ndim == 1 else ds[-1, 0])
    if np.isfinite(t0) and np.isfinite(t1):
        return min(t0, t1), max(t0, t1)
    return None


def stimulus_bounds(ds: Any) -> tuple[float, float] | None:
    """Return ``(min_start, max_end)`` from a ``(N, >=2)`` stimulus table."""
    if not isinstance(ds, h5py.Dataset) or ds.ndim != 2 or ds.shape[0] == 0 or ds.shape[1] < 2:
        return None
    arr = np.asarray(ds[:, :2], dtype=np.float64)
    finite = arr[np.isfinite(arr)]
    return (float(np.min(finite)), float(np.max(finite))) if finite.size > 0 else None


def group_raw_time_span(m_grp: Any, p_grp: Any) -> tuple[float, float] | None:
    """Return ``(min_ts, max_ts)`` across raw imaging, tracking, tail, and stimulus tables."""
    spans: list[tuple[float, float]] = []
    if isinstance(m_grp, h5py.Group):
        for rel in (
            "raw_data/fish00/imaging_information",
            "raw_data/freely_swimming_full_movie_timestamps",
            "raw_data/fish00/freely_swimming_tracking_data",
            "raw_data/fish00/tail_tracking_data",
        ):
            if (b := dataset_end_bounds(m_grp.get(rel))) is not None:
                spans.append(b)
        if (sb := stimulus_bounds(m_grp.get("raw_data/stimulus_information"))) is not None:
            spans.append(sb)
    if isinstance(p_grp, h5py.Group):
        if (
            ib := dataset_end_bounds(p_grp.get("preprocessed_data/fish00/imaging_information"))
        ) is not None:
            spans.append(ib)
        if (
            psb := stimulus_bounds(p_grp.get("preprocessed_data/stimulus_information"))
        ) is not None:
            spans.append(psb)
        has_raw_tail = (
            isinstance(m_grp, h5py.Group) and "raw_data/fish00/tail_tracking_data" in m_grp
        )
        pd_tail = p_grp.get("all_tail_data_pandas")
        if not has_raw_tail and isinstance(pd_tail, h5py.Group):
            if (tb := pandas_block_bounds(pd_tail, "time_absolute")) is not None:
                spans.append(tb)
    if not spans:
        return None
    return min(s[0] for s in spans), max(s[1] for s in spans)


def extract_bout_intervals(m_grp: Any, p_grp: Any, metric_col: str = "") -> np.ndarray | None:
    """Extract ``(start_ts, end_ts, metric_val)`` rows from interpolated or pandas bout tables."""
    for grp in (m_grp, p_grp):
        if not isinstance(grp, h5py.Group):
            continue
        interp = grp.get("interpolated_data")
        if isinstance(interp, h5py.Group):
            rows: list[np.ndarray] = []
            for fkey in sorted(interp.keys()):
                bds = (
                    interp[fkey].get("bout_data") if isinstance(interp[fkey], h5py.Group) else None
                )
                if isinstance(bds, h5py.Dataset) and bds.shape[0] > 0:
                    cols = decode_h5_str_list(bds.attrs.get("column_names"))
                    s_i = cols.index("start_time") if "start_time" in cols else 0
                    e_i = cols.index("end_time") if "end_time" in cols else 3
                    m_i = cols.index(metric_col) if (metric_col and metric_col in cols) else s_i
                    mat = np.asarray(bds[:, :], dtype=np.float64)
                    rows.append(np.column_stack((mat[:, s_i], mat[:, e_i], mat[:, m_i])))
            if rows:
                return np.vstack(rows)
        pd_grp = grp.get("all_bout_data_pandas")
        if isinstance(pd_grp, h5py.Group):
            s_col = read_pandas_block_column(pd_grp, "start_time_absolute")
            if s_col is None:
                s_col = read_pandas_block_column(pd_grp, "start_time")
            e_col = read_pandas_block_column(pd_grp, "end_time_absolute")
            if e_col is None:
                e_col = read_pandas_block_column(pd_grp, "end_time")
            if s_col is not None and e_col is not None and 0 < s_col.size == e_col.size:
                m_col = read_pandas_block_column(pd_grp, metric_col) if metric_col else None
                if m_col is None or m_col.size != s_col.size:
                    m_col = s_col
                return np.column_stack((s_col, e_col, m_col))
    return None


def expand_zebrafish_paths(paths: Any) -> tuple[list[Path], list[Path]]:
    """Expand single experiment folders, standalone HDF5s, and collection directories."""
    claimed: list[Path] = []
    exp_paths: list[Path] = []
    for path in paths:
        if is_zebrafish_experiment_dir(path) or (path.is_file() and is_zebrafish_h5_file(path)):
            claimed.append(path)
            exp_paths.append(path)
        elif children := zebrafish_child_experiments(path):
            claimed.append(path)
            exp_paths.extend(children)
    return claimed, list(dict.fromkeys(exp_paths))


def align_cross_day_drop(layout: Any, anchor_epoch: float, floor: float) -> Any:
    """Shift a newly dropped multi-day recording (>24 h apart) onto the open session start."""
    from dataclasses import replace

    if layout.session_epoch < floor or abs(layout.session_epoch - anchor_epoch) <= 86_400.0:
        return layout
    delta = anchor_epoch - layout.session_epoch
    shifted_items = [
        replace(it, source_epoch=float(it.source_epoch) + delta)
        if it.source_epoch is not None
        else it
        for it in layout.items
    ]
    note = (
        "Recording date differs by more than 24 h from the open session; "
        "aligned to session start (0.0 s) so both datasets share one viewable timeline."
    )
    return replace(
        layout,
        items=shifted_items,
        session_epoch=anchor_epoch,
        anchor_epoch=anchor_epoch if layout.anchor_epoch else 0.0,
        segments=[(s0 + delta, s1 + delta, name) for s0, s1, name in layout.segments],
        warnings=[*layout.warnings, note],
    )


def build_trial_segments(
    experiments: Any,
    exp_starts: Any,
    session_epoch: float,
    rebase_back_to_back: bool,
) -> list[tuple[float, float, str]]:
    """Build sorted, non-overlapping Unix-epoch trial segments for Data Streams and plots."""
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
                raw_segments.append((s0, s0 + max(exp.duration, 1e-3), exp.name))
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
