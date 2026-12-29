"""AOL EKS 3D Tracking Loader.

Parses Ensemble Kalman Smoother (EKS) CSV files produced by the
Lightning Pose / Anipose triangulation pipeline. Each row is one frame;
only the x/y/z coordinate triplets per bodypart (plus exported prop kinematics)
are imported.
"""

from __future__ import annotations

import json
import logging
import math
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import numpy as np
import polars as pl

from avialsync.core.artifact_provenance import companion_path
from avialsync.core.errors import MissingColumnError, NonMonotonicTimeError, SourceOpenError
from avialsync.core.physical_pose_export import is_physical_mapped_pose_csv
from avialsync.core.pose import PosePoint, PoseSchema, split_channel
from avialsync.core.prop_feature_catalog import resolve_derived_channel_unit
from avialsync.core.prop_tracking_export import is_prop_tracking_3d_csv
from avialsync.core.prop_tracking_selection import is_derived_prop_channel
from avialsync.core.source import ChannelInfo, TimeSeriesSource

logger = logging.getLogger(__name__)

_BATCH_SIZE = 50_000
_HEADER_MEMO: dict[str, tuple[int, int, tuple[str, ...]]] = {}


def _read_header_cols(path: Path) -> list[str] | None:
    """Read and memoize the first CSV header row by ``(mtime_ns, size)``."""
    try:
        st = path.stat()
    except OSError:
        return None
    key = str(path)
    cached = _HEADER_MEMO.get(key)
    if cached is not None and cached[0] == st.st_mtime_ns and cached[1] == st.st_size:
        return list(cached[2])
    try:
        with open(path, encoding="utf-8") as handle:
            cols = tuple(c.strip() for c in handle.readline().strip().split(","))
    except (OSError, UnicodeError):
        return None
    if len(_HEADER_MEMO) >= 256:
        _HEADER_MEMO.clear()
    _HEADER_MEMO[key] = (st.st_mtime_ns, st.st_size, cols)
    return list(cols)


def _axes_by_bodypart(columns: list[str]) -> dict[str, set[str]]:
    """Map a body-part name to the axes its columns carry."""
    found: dict[str, set[str]] = {}
    for column in columns:
        split = split_channel(column)
        if split is not None:
            found.setdefault(split[0], set()).add(split[1])
    return found


def _complete_triplets(columns: list[str]) -> tuple[str, ...]:
    """Body parts carrying all three of x, y and z, in column order."""
    axes = _axes_by_bodypart(columns)
    return tuple(name for name, found in axes.items() if {"x", "y", "z"} <= found)


def _companion_units(path: Path) -> tuple[str, dict[str, str]]:
    """Read linear and per-channel units from ``*_avialsync.json`` if present."""
    xyz_unit = "mm"
    overrides: dict[str, str] = {}
    sidecar = companion_path(path)
    if not sidecar.is_file():
        return xyz_unit, overrides
    try:
        payload = json.loads(sidecar.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError):
        return xyz_unit, overrides
    if not isinstance(payload, dict):
        return xyz_unit, overrides
    for u_key in ("linear_unit", "coordinate_unit", "units"):
        if u_key in payload and isinstance(payload[u_key], str):
            xyz_unit = payload[u_key].strip()
            break
    for map_key in ("derived_units", "channel_units", "units"):
        raw_map = payload.get(map_key)
        if isinstance(raw_map, dict):
            for k, v in raw_map.items():
                if isinstance(k, str) and isinstance(v, str):
                    overrides[k] = v
    return xyz_unit, overrides


def _is_avialsync_3d_table(path: Path, cols: list[str] | None = None) -> bool:
    if is_prop_tracking_3d_csv(path) or is_physical_mapped_pose_csv(path):
        return True
    return bool(
        cols
        and "fnum" in cols
        and "time_s" in cols
        and any(c in cols for c in ("center_of_mass_x", "animal_speed", "body_length"))
    )


def _strip_skeleton_prefixes(raw_xyz: list[str], skeleton_edges: Any) -> list[str]:
    """Strip model prefixes using skeleton bodyparts ordered longest-first."""
    known_bodyparts = list(dict.fromkeys(name for edge in skeleton_edges for name in edge))
    known_bodyparts.sort(key=len, reverse=True)
    stripped: list[str] = []
    for col in raw_xyz:
        found_bp = next(
            (bp for bp in known_bodyparts if col.endswith((f"{bp}_x", f"{bp}_y", f"{bp}_z"))),
            None,
        )
        stripped.append(f"{found_bp}{col[-2:]}" if found_bp else col)
    return stripped


def _first_finite_time_s(path: Path, has_fnum: bool) -> tuple[float, float] | None:
    """Locate the first finite ``(fnum, time_s)`` knot when batch 0 is all blank."""
    cols = ["fnum", "time_s"] if has_fnum else ["time_s"]
    df = (
        pl.scan_csv(path, has_header=True, schema_overrides=dict.fromkeys(cols, pl.Float64))
        .with_row_index("_row")
        .filter(pl.col("time_s").is_not_null() & pl.col("time_s").is_finite())
        .head(1)
        .collect()
    )
    if df.is_empty():
        return None
    f_val = float(df["fnum"][0]) if has_fnum and df["fnum"][0] is not None else float(df["_row"][0])
    return (f_val, float(df["time_s"][0]))


def _resolve_batch_times(
    fnum: np.ndarray,
    raw_ts: np.ndarray,
    fps: float,
    start_epoch: float,
    anchor: tuple[float, float] | None,
    future_knot: tuple[float, float] | None,
) -> tuple[np.ndarray, tuple[float, float] | None]:
    """Fill blank ``time_s`` entries monotonically while keeping finite stamps exact."""
    finite_mask = np.isfinite(raw_ts)
    if np.all(finite_mask):
        next_anchor = (float(fnum[-1]), float(raw_ts[-1])) if len(raw_ts) else anchor
        return raw_ts, next_anchor
    fin_idx = np.flatnonzero(finite_mask)
    step_default = 1.0 / fps if fps > 0.0 else 1.0 / 30.0
    if len(fin_idx) == 0:
        ref = anchor if anchor is not None else future_knot
        if ref is None:
            return (fnum * step_default) + start_epoch, None
        filled = ref[1] + (fnum - ref[0]) * step_default
        return filled, ((float(fnum[-1]), float(filled[-1])) if len(filled) else ref)

    kf: list[float] = []
    kt: list[float] = []
    if anchor is not None:
        kf.append(anchor[0])
        kt.append(anchor[1])
    for idx_k in fin_idx:
        fk, tk = float(fnum[idx_k]), float(raw_ts[idx_k])
        if not kf or fk > kf[-1]:
            kf.append(fk)
            kt.append(tk)
    kf_arr = np.asarray(kf, dtype=np.float64)
    kt_arr = np.asarray(kt, dtype=np.float64)

    out = raw_ts.copy()
    nan_idx = np.flatnonzero(~finite_mask)
    fn_nan = fnum[nan_idx]
    before = fn_nan < kf_arr[0]
    after = fn_nan > kf_arr[-1]
    inside = ~(before | after)
    step0 = (
        (kt_arr[1] - kt_arr[0]) / (kf_arr[1] - kf_arr[0])
        if len(kf_arr) >= 2 and kf_arr[1] > kf_arr[0] and kt_arr[1] > kt_arr[0]
        else step_default
    )
    step1 = (
        (kt_arr[-1] - kt_arr[-2]) / (kf_arr[-1] - kf_arr[-2])
        if len(kf_arr) >= 2 and kf_arr[-1] > kf_arr[-2] and kt_arr[-1] > kt_arr[-2]
        else step_default
    )
    filled_nan = np.empty(len(nan_idx), dtype=np.float64)
    filled_nan[before] = kt_arr[0] + (fn_nan[before] - kf_arr[0]) * step0
    filled_nan[after] = kt_arr[-1] + (fn_nan[after] - kf_arr[-1]) * step1
    if np.any(inside):
        filled_nan[inside] = np.interp(fn_nan[inside], kf_arr, kt_arr)
    out[nan_idx] = filled_nan
    return out, (float(fnum[-1]), float(out[-1]))


class AOLEksLoader(TimeSeriesSource):
    """Tracking Data (2D/3D).

    Format: standard CSV with header row. Columns follow the pattern
    ``{bodypart}_x``, ``{bodypart}_y``, ``{bodypart}_z`` with optional
    metadata columns (error, ncams, score, M_*, center_*, fnum, time_s).
    """

    @classmethod
    def display_name(cls) -> str:
        return "3D Tracking (EKS)"

    @classmethod
    def pose_roles(cls) -> tuple[str, ...]:
        """The CSV shape can be a 2D camera track or a 3D pose."""
        return ("overlay2d", "pose3d")

    @classmethod
    def has_3d_pose_triplets(cls, path: Path) -> bool:
        """Return whether *path*'s header contains at least one complete XYZ triplet."""
        cols = _read_header_cols(path)
        return bool(cols and _complete_triplets(cols))

    @classmethod
    def prepare_import_config(cls, path: Path, config: dict[str, Any]) -> dict[str, Any]:
        """Clear provisional-fps flags when an AvialSync 3D table carries explicit ``time_s``."""
        if "start_epoch" not in config:
            cols = _read_header_cols(path)
            if (
                cols is not None
                and "time_s" in cols
                and "fps_provisional" in config
                and _is_avialsync_3d_table(path, cols)
            ):
                cleaned = dict(config)
                cleaned.pop("fps_provisional", None)
                return cleaned
        return config

    def __init__(self) -> None:
        self._path: Path | None = None
        self._config: dict[str, Any] = {}
        self._xyz_channels: list[str] = []
        self._xyz_unit: str = "mm"
        self._derived_channels: list[tuple[str, str]] = []
        self._has_fnum: bool = False
        self._has_time_s: bool = False
        self._col_mapping: dict[str, str] = {}

    def is_frame_indexed(self) -> bool:
        """Frame-indexed unless explicit ``time_s`` master timestamps are in force."""
        return not (self._has_time_s and "start_epoch" not in self._config)

    @classmethod
    def can_open(cls, path: Path) -> float:
        """Detect EKS or 3D prop tracking CSV by filename pattern and header structure."""
        if path.is_dir() or path.suffix.lower() != ".csv":
            return 0.0
        if "_eks" in path.stem.lower():
            return 0.95
        cols = _read_header_cols(path)
        if cols is None:
            return 0.0
        _xyz_u, unit_overrides = _companion_units(path)
        if _is_avialsync_3d_table(path, cols) and (
            _complete_triplets(cols)
            or any(is_derived_prop_channel(c, unit_overrides) is not None for c in cols)
        ):
            return 0.95
        if _complete_triplets(cols):
            return 0.85
        return 0.0

    def open(self, path: Path, config: dict[str, Any]) -> None:
        """Read headers and identify x/y/z and optional prop kinematic channels."""
        raw_fps = config.get("fps")
        if raw_fps is not None:
            fps_val = float(raw_fps)
            if not math.isfinite(fps_val) or fps_val <= 0.0:
                raise SourceOpenError(
                    f"Frame rate (fps) must be positive and finite, got {raw_fps!r}."
                )
        self._path = path
        self._config = config
        all_cols = _read_header_cols(path)
        if all_cols is None:
            raise SourceOpenError(f"Could not read CSV header from {path}.")

        self._has_fnum = "fnum" in all_cols
        self._has_time_s = "time_s" in all_cols and _is_avialsync_3d_table(path, all_cols)
        self._xyz_unit, unit_overrides = _companion_units(path)

        raw_xyz = [c for c in all_cols if split_channel(c) is not None]
        self._derived_channels = [
            (c, resolve_derived_channel_unit(c, unit, self._xyz_unit, unit_overrides))
            for c in all_cols
            if split_channel(c) is None
            and (unit := is_derived_prop_channel(c, unit_overrides)) is not None
        ]
        if not raw_xyz and not self._derived_channels:
            raise SourceOpenError(
                f"No x/y/z coordinate columns found in EKS file: {path}. "
                "Check that this is a pose-3d EKS export with <bodypart>_x/_y/_z columns."
            )

        self._xyz_channels = _strip_skeleton_prefixes(raw_xyz, self._config.get("skeleton", []))
        self._col_mapping = dict(zip(self._xyz_channels, raw_xyz, strict=True))
        for dcol, _dunit in self._derived_channels:
            self._col_mapping[dcol] = dcol

        bodyparts = list(dict.fromkeys(ch.rsplit("_", 1)[0] for ch in self._xyz_channels))
        logger.info(
            "EKS loader found %d bodyparts (%d channels) in %s",
            len(bodyparts),
            len(self._xyz_channels),
            path.name,
        )

    def pose_schema(self) -> PoseSchema | None:
        """The body parts and axes this flat export declares."""
        if not self._xyz_channels:
            return None
        axes = _axes_by_bodypart(self._xyz_channels)
        points = tuple(
            PosePoint(
                individual="",
                bodypart=name,
                axes=tuple(a for a in ("x", "y", "z") if a in found),
            )
            for name, found in axes.items()
        )
        return PoseSchema(points=points, frame_indexed=self.is_frame_indexed())

    def channels(self) -> list[ChannelInfo]:
        """Return one ChannelInfo per x/y/z coordinate and optional derived prop channel."""
        rate_hz = float(self._config.get("fps", 0.0)) or None
        xyz_infos = [
            ChannelInfo(name=ch, unit=self._xyz_unit, dtype="Float64", rate_hz=rate_hz)
            for ch in self._xyz_channels
        ]
        derived_infos = [
            ChannelInfo(name=dcol, unit=dunit, dtype="Float64", rate_hz=rate_hz)
            for dcol, dunit in self._derived_channels
        ]
        return [*xyz_infos, *derived_infos]

    def read_chunks(self, ch: str) -> Iterator[tuple[np.ndarray, np.ndarray]]:
        """Yield (time, value) chunks for one channel."""
        if ch not in self._col_mapping:
            raise MissingColumnError(ch, list(self._col_mapping))
        for chunk in self.read_all_chunks(channels=(ch,)):
            if ch in chunk:
                yield chunk[ch]

    def read_all_chunks(
        self, channels: tuple[str, ...] | None = None
    ) -> Iterator[dict[str, tuple[np.ndarray, np.ndarray]]]:
        """Yield x/y/z and derived channels from a single CSV pass."""
        if self._path is None:
            raise SourceOpenError("EKS source used before open(). Call open(path, config) first.")
        selected = (
            {name: col for name, col in self._col_mapping.items() if name in channels}
            if channels is not None
            else dict(self._col_mapping)
        )
        if not selected:
            return
        use_cols = list(selected.values())
        if self._has_fnum:
            use_cols.append("fnum")
        use_time_s = self._has_time_s and "start_epoch" not in self._config
        if use_time_s:
            use_cols.append("time_s")
        reader = (
            pl.scan_csv(
                self._path,
                has_header=True,
                schema_overrides=dict.fromkeys(use_cols, pl.Float64),
            )
            .select(use_cols)
            .collect_batches(chunk_size=_BATCH_SIZE)
        )
        yield from self._stream_batches(reader, selected, use_time_s)

    def _stream_batches(
        self,
        reader: Any,
        selected: dict[str, str],
        use_time_s: bool,
    ) -> Iterator[dict[str, tuple[np.ndarray, np.ndarray]]]:
        fps = float(self._config.get("fps", 30.0))
        if not math.isfinite(fps) or fps <= 0.0:
            raise SourceOpenError(f"Frame rate (fps) must be positive and finite, got {fps!r}.")
        start_epoch = float(self._config.get("start_epoch", 0.0))
        row_offset = 0
        pending_time: float | None = None
        pending_values: dict[str, float] | None = None
        anchor: tuple[float, float] | None = None
        future_knot: tuple[float, float] | None = None
        probed_future = False

        for batch in reader:
            fnum = (
                batch["fnum"].cast(pl.Float64).to_numpy()
                if self._has_fnum
                else np.arange(row_offset, row_offset + len(batch), dtype=np.float64)
            )
            if use_time_s:
                raw_ts = batch["time_s"].cast(pl.Float64).to_numpy()
                if anchor is None and not probed_future and not np.any(np.isfinite(raw_ts)):
                    probed_future = True
                    assert self._path is not None
                    future_knot = _first_finite_time_s(self._path, self._has_fnum)
                t, anchor = _resolve_batch_times(
                    fnum, raw_ts, fps, start_epoch, anchor, future_knot
                )
            else:
                t = (fnum / fps) + start_epoch

            chunk, pending_time, pending_values = _dedup_and_hold_batch(
                batch, selected, t, row_offset, pending_time, pending_values
            )
            if chunk is not None:
                yield chunk
            row_offset += len(batch)

        if pending_time is not None and pending_values is not None:
            yield {
                name: (
                    np.asarray([pending_time], dtype=np.float64),
                    np.asarray([value], dtype=np.float64),
                )
                for name, value in pending_values.items()
            }


def _dedup_and_hold_batch(
    batch: pl.DataFrame,
    selected: dict[str, str],
    t: np.ndarray,
    row_offset: int,
    pending_time: float | None,
    pending_values: dict[str, float] | None,
) -> tuple[dict[str, tuple[np.ndarray, np.ndarray]] | None, float | None, dict[str, float] | None]:
    values = {
        ch_name: batch[orig_col].cast(pl.Float64).to_numpy()
        for ch_name, orig_col in selected.items()
        if orig_col in batch.columns
    }
    if pending_time is not None and pending_values is not None:
        t = np.concatenate(([pending_time], t))
        values = {
            name: np.concatenate(([pending_values[name]], array))
            for name, array in values.items()
            if name in pending_values
        }
    if len(t) > 1:
        dt = np.diff(t)
        if np.any(dt < 0):
            idx = int(np.flatnonzero(dt < 0)[0])
            raise NonMonotonicTimeError(
                f"Non-monotonic frame numbers at row {row_offset + idx + 1}. "
                "EKS rows must be ordered by increasing frame number.",
                row=row_offset + idx + 1,
            )
        keep = np.ones(len(t), dtype=bool)
        keep[:-1] = dt > 0
        t = t[keep]
        values = {ch_name: v[keep] for ch_name, v in values.items()}

    if not len(t):
        return None, pending_time, pending_values
    next_time = float(t[-1])
    next_values = {name: float(array[-1]) for name, array in values.items()}
    chunk = (
        {ch_name: (t[:-1], array[:-1]) for ch_name, array in values.items()} if len(t) > 1 else None
    )
    return chunk, next_time, next_values
