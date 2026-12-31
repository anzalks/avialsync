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
