"""Camera frame-timing sidecar discovery, parsing, and frame-number alignment.

Supports AOL ``<Camera>-relative times.txt`` logs, two-column ``frame_number,
timestamp`` CSV/TSV/text files in ``s``/``ms``/``us``/``ns``, and explicit
single-column timestamp lists while rejecting pose CSVs and AvialSync sidecars.
"""

from __future__ import annotations

import datetime
import logging
import re
import statistics
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from avialsync.core.pose_header import read_pose_header
from avialsync.core.prop_tracking_export import is_prop_tracking_csv_path
from avialsync.core.registry import is_own_sidecar
from avialsync.core.reprojected_pose_export import is_reprojected_pose_path
from avialsync.core.rig_naming import match_label
from avialsync.core.session_time import ABSOLUTE_EPOCH_FLOOR

logger = logging.getLogger(__name__)

_MAX_TIMING_BYTES = 256 * 1024 * 1024
_UNIT_DIVISORS: dict[str, float] = {"s": 1.0, "ms": 1e3, "us": 1e6, "ns": 1e9}
_POSE_HEADER_TOKENS = frozenset({"scorer", "bodyparts", "coords", "individuals", "likelihood"})
_AOL_STAMP_RE = re.compile(r"^\d{2}-\d{2}-\d{4};\d{2}:\d{2}:\d{2}(?:\.\d+)?$")
_CANDIDATE_SUFFIXES = (
    "-relative times.txt",
    "_relative_times.txt",
    "-relative_times.txt",
    "_timestamps.txt",
    "_timestamps.csv",
    "-timestamps.txt",
    "-timestamps.csv",
    "_frame_times.txt",
    "_frame_times.csv",
    "-frame-times.txt",
    "-frame-times.csv",
    "_times.txt",
    "_times.csv",
    "_timing.txt",
    "_timing.csv",
    ".txt",
    ".tsv",
    ".csv",
)


@dataclass(frozen=True)
class CameraFrameTiming:
    """Validated per-frame exposure evidence parsed from a camera timing file."""

    path: Path
    frame_numbers: np.ndarray
    times_s: np.ndarray
    raw_start_s: float
    start_epoch: float | None = None
    dropped_frames: int = 0
    unit: str = "s"
    folder_epoch_probed: bool = False

    @property
    def frame_count(self) -> int:
        """Number of recorded frame rows in the timing file."""
        return int(len(self.times_s))

    @property
    def frame_span(self) -> tuple[int, int]:
        """First and last frame numbers listed in the timing file."""
        return int(self.frame_numbers[0]), int(self.frame_numbers[-1])

    @property
    def duration_s(self) -> float:
        """Total elapsed time spanned by the timing rows, in seconds."""
        return float(self.times_s[-1] - self.times_s[0]) if len(self.times_s) >= 2 else 0.0

    @property
    def measured_fps(self) -> float:
        """Median-derived frame rate across contiguous intervals, in Hz."""
        if len(self.times_s) < 2:
            return 0.0
        diffs = np.diff(self.times_s)
        positive = diffs[diffs > 1e-9]
        if len(positive) == 0:
            return 0.0
        med = float(np.median(positive))
        contiguous = positive[positive <= med * 5.0]
        mean_dt = float(np.mean(contiguous if len(contiguous) else positive))
        return (1.0 / mean_dt) if mean_dt > 0.0 else 0.0


def is_excluded_timing_candidate(path: Path) -> bool:
    """Return True if *path* is an AvialSync artifact or pose CSV rather than timings."""
    lower = path.name.lower()
    if (
        is_own_sidecar(path)
        or is_reprojected_pose_path(path)
        or is_prop_tracking_csv_path(path)
        or lower.endswith(("_corrected.csv", "_eks.csv", "_eks_input.csv"))
    ):
        return True
    if lower.endswith(".csv"):
        try:
            if read_pose_header(path) is not None:
                return True
        except OSError:
            return True
    return False


def _parse_aol_wall_epoch(token: str) -> float | None:
    if not _AOL_STAMP_RE.match(token):
        return None
    try:
        dt = datetime.datetime.strptime(token, "%d-%m-%Y;%H:%M:%S.%f")
    except ValueError:
        try:
            dt = datetime.datetime.strptime(token, "%d-%m-%Y;%H:%M:%S")
        except ValueError:
            return None
    return dt.replace(tzinfo=datetime.UTC).timestamp()


def _dropped_from_counters(counters: np.ndarray) -> int:
    steps = np.diff(counters)
    if len(steps) == 0 or not np.all(steps > 0):
        return 0
    return int(np.sum(steps[steps > 1] - 1))


def _header_unit_hint(header_fields: list[str]) -> str | None:
    if len(header_fields) < 2:
        return None
    col = header_fields[1].strip().lower()
    if col.endswith(("_ns", "(ns)")) or "nanosec" in col or col == "ns":
        return "ns"
    if col.endswith(("_us", "(us)", "_usec")) or "microsec" in col or col == "us":
        return "us"
    if col.endswith(("_ms", "(ms)", "_msec")) or "millisec" in col or col == "ms":
        return "ms"
    if col.endswith(("_s", "(s)", "_sec")) or col in {"s", "sec", "seconds", "time_s"}:
        return "s"
    return None


def _infer_unit(raw_times: np.ndarray, *, has_decimal: bool, nominal_fps: float) -> str:
    del has_decimal
    diffs = np.diff(raw_times)
    positive = diffs[diffs > 0.0]
    median_dt = float(np.median(positive)) if len(positive) else float(np.median(diffs))
    if median_dt >= 1e5:
        return "ns"
    if median_dt < 1.5:
        if nominal_fps >= 400.0 and median_dt >= 0.2:
            return "ms"
        return "s"
    if median_dt < 250.0:
        if 0.0 < nominal_fps <= 1.0 and abs(median_dt - (1.0 / nominal_fps)) <= 0.5 * median_dt:
            return "s"
        return "ms"
    if 0.0 < nominal_fps <= 5.0:
        expected_ms = 1000.0 / nominal_fps
        if abs(median_dt - expected_ms) <= 0.4 * expected_ms:
            return "ms"
    return "us"


def _looks_like_pose_or_sensor_header(fields: list[str]) -> bool:
    lowered = [f.strip().strip('"').lower() for f in fields if f.strip()]
    if not lowered:
        return False
    if any(tok in _POSE_HEADER_TOKENS for tok in lowered):
        return True
    return any(tok.endswith(("_x", "_y", "_z", "_likelihood")) for tok in lowered)


def read_aol_frame_timing(path: Path) -> CameraFrameTiming | None:
    """Parse an AOL ``<frame> <rel_ms> <wall_clock>`` whitespace file."""
    counters: list[float] = []
    times_ms: list[float] = []
    first_epoch: float | None = None
    try:
        with path.open(encoding="utf-8") as handle:
            for line in handle:
                fields = line.split()
                if not fields or fields[0].startswith("#"):
                    continue
                if len(fields) < 3:
                    return None
                counters.append(float(fields[0]))
                times_ms.append(float(fields[1]))
                if first_epoch is None:
                    first_epoch = _parse_aol_wall_epoch(fields[2])
    except (OSError, UnicodeError, ValueError):
        return None
    if len(counters) < 2:
        return None
    cnt_arr = np.asarray(counters, dtype=np.float64)
    sec_arr = np.asarray(times_ms, dtype=np.float64) / 1_000.0
    if not (np.all(np.isfinite(cnt_arr)) and np.all(np.isfinite(sec_arr))):
        return None
    if not np.all(np.abs(cnt_arr - np.round(cnt_arr)) <= 1e-6):
        return None
    if np.any(np.diff(sec_arr) <= 0.0):
        return None
    int_counters = np.round(cnt_arr).astype(np.int64)
    raw_start = float(sec_arr[0])
    rebased = sec_arr - raw_start
    return CameraFrameTiming(
        path=path,
        frame_numbers=int_counters,
        times_s=rebased,
        raw_start_s=raw_start,
        start_epoch=first_epoch,
        dropped_frames=_dropped_from_counters(int_counters),
        unit="aol_relative_ms",
    )


def _split_line(line: str, delimiter: str | None) -> list[str]:
    if delimiter is None:
        return line.split()
    return [part.strip() for part in line.split(delimiter)]


def _detect_delimiter(sample_line: str) -> str | None:
    for sep in (",", "\t", ";"):
        if sep in sample_line:
            return sep
    return None


def read_camera_frame_timing(
    path: Path,
    *,
    unit: str = "auto",
    nominal_fps: float = 0.0,
    explicit: bool = False,
    allow_single_column: bool = False,
) -> CameraFrameTiming | None:
    """Parse camera frame numbers and exposure timestamps from *path*.

    Args:
        path: Text or CSV timing file.
        unit: ``"auto"``, ``"s"``, ``"ms"``, ``"us"``, ``"ns"``, or ``"aol_relative_ms"``.
        nominal_fps: Optional nominal video fps to disambiguate ``ms`` vs ``s``.
        explicit: True when the user or a session config named *path* directly;
            False during automatic sidecar discovery (which enforces stricter
            2-column and strictly increasing counter checks).
        allow_single_column: Accept a 1-column per-frame timestamp list when True.
    """
    try:
        if not path.is_file():
            return None
        size = path.stat().st_size
        if size == 0 or size > _MAX_TIMING_BYTES:
            return None
    except OSError:
        return None

    if not explicit and is_excluded_timing_candidate(path):
        return None

    if unit == "aol_relative_ms" or (
        unit == "auto" and path.name.lower().endswith("relative times.txt")
    ):
        aol = read_aol_frame_timing(path)
        if aol is not None or unit == "aol_relative_ms":
            return aol

    try:
        with path.open(encoding="utf-8-sig") as handle:
            non_empty = [
                stripped
                for raw in handle
                if (stripped := raw.strip()) and not stripped.startswith("#")
            ]
    except (OSError, UnicodeError):
        return None

    if len(non_empty) < 2:
        return None

    delimiter = _detect_delimiter(non_empty[0])
    first_fields = _split_line(non_empty[0], delimiter)
    if delimiter is None and len(first_fields) == 3 and unit == "auto":
        if _AOL_STAMP_RE.match(first_fields[2]) or explicit:
            aol = read_aol_frame_timing(path)
            if aol is not None:
                return aol

    header_unit: str | None = None
    data_lines = non_empty
    try:
        float(first_fields[0])
        if len(first_fields) >= 2:
            float(first_fields[1])
    except ValueError:
        if _looks_like_pose_or_sensor_header(first_fields):
            return None
        header_unit = _header_unit_hint(first_fields)
        data_lines = non_empty[1:]

    if len(data_lines) < 2:
        return None

    sample_fields = _split_line(data_lines[0], delimiter)
    ncols = len(sample_fields)
    if ncols == 1:
        if not allow_single_column:
            return None
    elif ncols < 2 or (not explicit and ncols != 2):
        return None

    counters_list: list[float] = []
    times_list: list[float] = []
    has_decimal = False
    try:
        for idx, line in enumerate(data_lines):
            fields = _split_line(line, delimiter)
            if ncols == 1:
                if len(fields) != 1:
                    return None
                counters_list.append(float(idx))
                token = fields[0]
            else:
                if len(fields) < 2 or (not explicit and len(fields) != 2):
                    return None
                counters_list.append(float(fields[0]))
                token = fields[1]
            if "." in token or "e" in token.lower():
                has_decimal = True
            times_list.append(float(token))
    except ValueError:
        return None

    cnt_arr = np.asarray(counters_list, dtype=np.float64)
    raw_times = np.asarray(times_list, dtype=np.float64)
    if not (np.all(np.isfinite(cnt_arr)) and np.all(np.isfinite(raw_times))):
        return None
    if not np.all(np.abs(cnt_arr - np.round(cnt_arr)) <= 1e-6) or np.any(cnt_arr < 0):
        return None
    if np.any(np.diff(raw_times) <= 0.0):
        return None

    int_counters = np.round(cnt_arr).astype(np.int64)
    if not explicit and np.any(np.diff(int_counters) <= 0):
        return None

    chosen_unit = unit
    if chosen_unit == "auto":
        chosen_unit = header_unit or _infer_unit(
            raw_times, has_decimal=has_decimal, nominal_fps=nominal_fps
        )
    divisor = _UNIT_DIVISORS.get(chosen_unit, 1.0)
    sec_arr = raw_times / divisor
    if np.any(np.diff(sec_arr) <= 0.0):
        return None

    raw_start_s = float(sec_arr[0])
    start_epoch = raw_start_s if raw_start_s >= ABSOLUTE_EPOCH_FLOOR else None
    rebased = sec_arr - raw_start_s
    return CameraFrameTiming(
        path=path,
        frame_numbers=int_counters,
        times_s=rebased,
        raw_start_s=raw_start_s,
        start_epoch=start_epoch,
        dropped_frames=_dropped_from_counters(int_counters),
        unit=chosen_unit,
    )


def align_frames_to_source(
    timing: CameraFrameTiming,
    source_frame_times: np.ndarray,
    *,
    start_time: float = 0.0,
) -> tuple[np.ndarray, np.ndarray] | None:
    """Align parsed camera *timing* rows to decoded *source_frame_times*.

    When row count equals the video's stored frame count, rows pair 1-to-1 with
    stored frames (preserving hardware exposure-drop accounting). When fewer
    rows are present and ``timing.frame_numbers`` strictly index stored frames
    (0-based or 1-based), each row aligns to its exact indexed video frame.
    """
    source = np.asarray(source_frame_times, dtype=np.float64)
    if len(source) < 2 or len(timing.times_s) < 2:
        return None

    n_video = len(source)
    n_rows = len(timing.times_s)
    counters = timing.frame_numbers
    monotonic = bool(np.all(np.diff(counters) > 0))

    if n_rows == n_video:
        exact_source = source
        exact_master = timing.times_s + float(start_time)
    elif (
        n_rows < n_video
        and monotonic
        and (
            (0 <= int(counters[0]) and int(counters[-1]) < n_video)
            or (1 <= int(counters[0]) and int(counters[-1]) <= n_video)
        )
    ):
        base_idx = 0 if int(counters[-1]) < n_video else 1
        idx = (counters - base_idx).astype(np.intp)
        exact_source = source[idx]
        lead = (
            timing.raw_start_s
            if int(counters[0]) > base_idx
            and timing.start_epoch is None
            and 0.0 < timing.raw_start_s < 86_400.0
            else 0.0
        )
        exact_master = timing.times_s + lead + float(start_time)
    else:
        paired = min(n_video, n_rows)
        if paired < 2:
            return None
        exact_source = source[:paired]
        exact_master = timing.times_s[:paired] + float(start_time)

    if np.any(np.diff(exact_master) <= 0.0) or np.any(np.diff(exact_source) <= 0.0):
        return None
    return np.asarray(exact_master, dtype=np.float64), np.asarray(exact_source, dtype=np.float64)


def candidate_timing_paths(video_path: Path) -> list[Path]:
    """Return ordered candidate frame-timing files beside *video_path*."""
    folder, stem = video_path.parent, video_path.stem
    seen: dict[Path, None] = {}
    for sfx in _CANDIDATE_SUFFIXES:
        candidate = folder / f"{stem}{sfx}"
        if candidate != video_path and candidate.is_file():
            seen[candidate] = None
    try:
        rel_files = sorted(folder.glob("*-relative times.txt"))
    except OSError:
        rel_files = []
    if rel_files:
        labels = [p.name[: -len("-relative times.txt")] for p in rel_files]
        matched = match_label(stem, labels)
        if matched is not None:
            for rel_path, label in zip(rel_files, labels, strict=False):
                if label == matched:
                    seen[rel_path] = None
    return list(seen)


def discover_camera_timing_file(
    video_path: Path, *, nominal_fps: float = 0.0
) -> CameraFrameTiming | None:
    """Find and validate an associated frame-timing file beside *video_path*, if any."""
    for candidate in candidate_timing_paths(video_path):
        if (timing := read_camera_frame_timing(candidate, nominal_fps=nominal_fps)) is not None:
            return timing
    return None


def shared_aol_folder_epoch(path: Path) -> float | None:
    """Return median first-frame epoch across sibling AOL ``*-relative times.txt`` files."""
    if not path.name.lower().endswith("relative times.txt"):
        return None
    try:
        siblings = sorted(path.parent.glob("*-relative times.txt")) or [path]
    except OSError:
        siblings = [path]
    stamps: list[float] = []
    for candidate in siblings:
        try:
            with candidate.open(encoding="utf-8", errors="replace") as handle:
                for line in handle:
                    fields = line.split()
                    if len(fields) >= 3 and not fields[0].startswith("#"):
                        if (parsed := _parse_aol_wall_epoch(fields[2])) is not None:
                            stamps.append(parsed)
                        break
        except OSError:
            continue
    return float(statistics.median(stamps)) if stamps else None


def _relink_entry(
    entry: dict[str, object], keys: tuple[str, ...], relink_map: dict[str, str]
) -> dict[str, object]:
    out = dict(entry)
    for key in keys:
        val = out.get(key)
        if isinstance(val, str) and val:
            out[key] = relink_map.get(val, val)
    return out


def relinked_video_config(
    metadata: dict[str, object] | None, relink_map: dict[str, str]
) -> dict[str, object] | None:
    """Return a copy of persisted video ``import_config`` with relinked paths."""
    if not metadata:
        return None
    cfg = _relink_entry(metadata, ("frame_timestamps",), relink_map)
    segs = cfg.get("segments")
    if isinstance(segs, list):
        cfg["segments"] = [
            _relink_entry(s, ("video", "timing"), relink_map) if isinstance(s, dict) else s
            for s in segs
        ]
    parts = cfg.get("parts")
    if isinstance(parts, list):
        cfg["parts"] = [
            _relink_entry(p, ("path",), relink_map) if isinstance(p, dict) else p for p in parts
        ]
    return cfg
