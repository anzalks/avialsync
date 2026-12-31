"""Headless schema detection, timestamp sanitization, and sidecar parsers for zebrafish data."""

from __future__ import annotations

import csv
import json
import re
from pathlib import Path
from typing import Any

import h5py
import numpy as np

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


def strictly_increasing_indices(times: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Filter non-finite timestamps, sort if needed, and keep the final sample on duplicates."""
    raw = np.asarray(times, dtype=np.float64).reshape(-1)
    finite_idx = np.flatnonzero(np.isfinite(raw))
    if finite_idx.size == 0:
        return np.empty(0, dtype=np.float64), np.empty(0, dtype=np.intp)
    t = raw[finite_idx]
    if t.size > 1 and bool(np.any(np.diff(t) < 0)):
        order = np.argsort(t, kind="mergesort")
        finite_idx = finite_idx[order]
        t = t[order]
    if t.size > 1:
        keep = np.ones(t.size, dtype=bool)
        keep[:-1] = np.diff(t) > 0.0
        t = t[keep]
        finite_idx = finite_idx[keep]
    return np.ascontiguousarray(t, dtype=np.float64), finite_idx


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
        with h5py.File(path, "r") as h5:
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
    import av

    try:
        with av.open(str(video_path)) as container:
            ctx = container.streams.video[0].codec_context
            return int(ctx.width or 0), int(ctx.height or 0)
    except Exception:  # noqa: BLE001 - header probe fallback
        return 0, 0


def resolve_single_mp4_timestamps(video_path: Path) -> tuple[Path, str] | None:
    """Locate ``(h5_path, dataset_path)`` holding Unix frame timestamps for a zebrafish MP4."""
    sibling_h5 = video_path.with_suffix(".hdf5")
    if sibling_h5.is_file():
        try:
            with h5py.File(sibling_h5, "r") as h5:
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
            with h5py.File(cand, "r") as h5:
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
    """Sample ``(t_start, t_end, value)`` intervals onto a uniform time grid.

    A uniform step grid (default 25 Hz, 40 ms spacing) avoids bimodal sub-millisecond
    step-edge timestamps that ``build_gap_mask`` would otherwise misclassify as
    recording dropouts across every hold plateau and inter-bout baseline.
    """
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
    dt = 1.0 / max(rate_hz, 1.0)
    t_candidates_min: list[float] = []
    t_candidates_max: list[float] = []
    if valid.shape[0] > 0:
        t_candidates_min.append(float(np.min(valid[:, 0])))
        t_candidates_max.append(float(np.max(valid[:, 1])))
    if span is not None and np.isfinite(span[0]) and np.isfinite(span[1]) and span[1] > span[0]:
        t_candidates_min.append(float(span[0]))
        t_candidates_max.append(float(span[1]))
    if not t_candidates_min:
        return None
    g0, g1 = min(t_candidates_min), max(t_candidates_max)
    n_pts = max(2, int(round((g1 - g0) / dt)) + 1)
    grid_t = np.ascontiguousarray(g0 + np.arange(n_pts, dtype=np.float64) * dt, dtype=np.float64)
    grid_v = np.full(n_pts, baseline, dtype=np.float64)
    if valid.shape[0] > 0:
        order = np.argsort(valid[:, 0], kind="mergesort")
        ordered = valid[order]
        starts = np.searchsorted(grid_t, ordered[:, 0], side="left")
        stops = np.searchsorted(grid_t, ordered[:, 1], side="right")
        for i0, i1, val in zip(
            starts.tolist(), stops.tolist(), ordered[:, 2].tolist(), strict=True
        ):
            clamped0 = min(max(0, i0), n_pts - 1)
            clamped1 = max(clamped0 + 1, min(n_pts, i1))
            grid_v[clamped0:clamped1] = val
    return grid_t, grid_v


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
