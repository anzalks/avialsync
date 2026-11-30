"""AOL EKS 3D Tracking Loader.

Parses Ensemble Kalman Smoother (EKS) CSV files produced by the
Lightning Pose / Anipose triangulation pipeline. Each row is one frame;
only the x/y/z coordinate triplets per bodypart are imported.
"""

import logging
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import numpy as np
import polars as pl

from avialsync.core.errors import MissingColumnError, NonMonotonicTimeError, SourceOpenError
from avialsync.core.pose import PosePoint, PoseSchema, split_channel
from avialsync.core.prop_tracking_selection import is_derived_prop_channel
from avialsync.core.source import ChannelInfo, TimeSeriesSource

logger = logging.getLogger(__name__)

_BATCH_SIZE = 50_000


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


class AOLEksLoader(TimeSeriesSource):
    """Tracking Data (2D/3D).

    Format: standard CSV with header row. Columns follow the pattern
    ``{bodypart}_x``, ``{bodypart}_y``, ``{bodypart}_z`` with optional
    metadata columns (error, ncams, score, M_*, center_*, fnum).
    Only x/y/z triplets are imported. The ``fnum`` column (if present)
    provides frame indices; otherwise row index is used.
    """

    @classmethod
    def display_name(cls) -> str:
        return "3D Tracking (EKS)"

    @classmethod
    def pose_roles(cls) -> tuple[str, ...]:
        """The CSV shape can be a 2D camera track or a 3D pose."""
        return ("overlay2d", "pose3d")

    def __init__(self) -> None:
        self._path: Path | None = None
        self._config: dict[str, Any] = {}
        self._xyz_channels: list[str] = []
        self._derived_channels: list[tuple[str, str]] = []
        self._has_fnum: bool = False
        self._has_time_s: bool = False
        self._col_mapping: dict[str, str] = {}

    def is_frame_indexed(self) -> bool:
        """EKS data is always frame-indexed."""
        return True

    @classmethod
    def can_open(cls, path: Path) -> float:
        """Detect EKS or 3D prop tracking CSV by filename pattern and header structure."""
        if path.is_dir():
            return 0.0
        if path.suffix.lower() != ".csv":
            return 0.0

        # High confidence for _eks.csv in a pose-3d path
        if "_eks" in path.stem.lower():
            return 0.95

        # A complete x/y/z triplet on one body part, not a column count that
        # happens to divide by three. Counting made the claim depend on how many
        # points the user tracked: a flat *2D* file with three body parts has
        # six ``_x``/``_y`` columns, divides cleanly, and was claimed as 3D
        # tracking, while the same file with two body parts was not.
        try:
            with open(path, encoding="utf-8") as f:
                header = f.readline().strip()
        except (OSError, UnicodeError):
            return 0.0
        cols = [c.strip() for c in header.split(",")]
        if path.name.lower().endswith("_prop_3d.csv") and (
            _complete_triplets(cols) or any(is_derived_prop_channel(c) is not None for c in cols)
        ):
            return 0.95
        if _complete_triplets(cols):
            return 0.85
        return 0.0

    def open(self, path: Path, config: dict[str, Any]) -> None:
        """Read headers and identify x/y/z and optional prop kinematic channels."""
        self._path = path
        self._config = config

        with open(path, encoding="utf-8") as f:
            header_line = f.readline().strip()

        all_cols = [c.strip() for c in header_line.split(",")]
        self._has_fnum = "fnum" in all_cols
        self._has_time_s = path.name.lower().endswith("_prop_3d.csv") and "time_s" in all_cols

        # Extract _x, _y, _z columns plus recognized derived prop kinematic columns
        raw_xyz = [c for c in all_cols if split_channel(c) is not None]
        self._derived_channels = [
            (c, unit)
            for c in all_cols
            if split_channel(c) is None and (unit := is_derived_prop_channel(c)) is not None
        ]

        if not raw_xyz and not self._derived_channels:
            raise SourceOpenError(
                f"No x/y/z coordinate columns found in EKS file: {path}. "
                "Check that this is a pose-3d EKS export with <bodypart>_x/_y/_z columns."
            )

        # Try to use skeleton to identify bodyparts and strip model prefixes.
        # Order is skeleton order (de-duplicated) and matching is longest-name
        # first, so an ambiguous suffix always resolves the same way; iterating a
        # set here made channel names -- and therefore cache keys and session
        # files -- depend on PYTHONHASHSEED.
        skeleton_edges = self._config.get("skeleton", [])
        known_bodyparts = list(dict.fromkeys(name for edge in skeleton_edges for name in edge))
        known_bodyparts.sort(key=len, reverse=True)

        self._xyz_channels = []
        for c in raw_xyz:
            found_bp = None
            for bp in known_bodyparts:
                if c.endswith(f"{bp}_x") or c.endswith(f"{bp}_y") or c.endswith(f"{bp}_z"):
                    found_bp = bp
                    break
            if found_bp:
                suffix = c[-2:]  # _x, _y, _z
                self._xyz_channels.append(f"{found_bp}{suffix}")
            else:
                self._xyz_channels.append(c)

        self._col_mapping = dict(zip(self._xyz_channels, raw_xyz, strict=True))
        for dcol, _dunit in self._derived_channels:
            self._col_mapping[dcol] = dcol

        bodyparts = []
        for ch in self._xyz_channels:
            bp = ch.rsplit("_", 1)[0]
            if bp not in bodyparts:
                bodyparts.append(bp)

        logger.info(
            "EKS loader found %d bodyparts (%d channels) in %s",
            len(bodyparts),
            len(self._xyz_channels),
            path.name,
        )

    def pose_schema(self) -> PoseSchema | None:
        """The body parts and axes this flat export declares.

        Flat exports carry no individuals, so every point's individual is empty
        and the body part is the whole name -- which is what it always was.
        """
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
        return PoseSchema(points=points, frame_indexed=True)

    def channels(self) -> list[ChannelInfo]:
        """Return one ChannelInfo per x/y/z coordinate and optional derived prop channel.

        EKS rows are one video frame each, so the sample rate is exactly the
        camera fps supplied by the AOL manifest.
        """
        unit = "mm"  # EKS 3D coordinates are typically in mm
        rate_hz = float(self._config.get("fps", 0.0)) or None
        xyz_infos = [
            ChannelInfo(name=ch, unit=unit, dtype="Float64", rate_hz=rate_hz)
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
        self, channels: "tuple[str, ...] | None" = None
    ) -> Iterator[dict[str, tuple[np.ndarray, np.ndarray]]]:
        """Yield x/y/z channels from a single CSV pass.

        ``channels`` restricts the projection to a subset; the default reads
        every channel, which is what the importer wants.  Restricting it does not
        change chronology handling — batch boundaries are carried the same way
        ``CSVLoader._read_batches`` carries them, so a duplicate or backward
        frame number spanning two batches is treated exactly like one inside a
        batch.
        """
        if self._path is None:
            raise SourceOpenError("EKS source used before open(). Call open(path, config) first.")

        fps = float(self._config.get("fps", 30.0))

        # Determine which columns to read and force them to Float64
        # to prevent Polars from inferring them as Int64 if the first few rows are integers.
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

        schema_overrides = {col: pl.Float64 for col in use_cols}

        reader = (
            pl.scan_csv(
                self._path,
                has_header=True,
                schema_overrides=schema_overrides,
            )
            .select(use_cols)
            .collect_batches(chunk_size=_BATCH_SIZE)
        )

        row_offset = 0
        pending_time: float | None = None
        pending_values: dict[str, float] | None = None
        start_epoch = float(self._config.get("start_epoch", 0.0))

        for batch in reader:
            # Build time array from frame numbers (or exact exported master time_s)
            if self._has_fnum:
                fnum = batch["fnum"].cast(pl.Float64).to_numpy()
            else:
                # Each row is one frame, use row index
                fnum = np.arange(row_offset, row_offset + len(batch), dtype=np.float64)

            fallback_t = (fnum / fps) + start_epoch
            if use_time_s:
                raw_ts = batch["time_s"].cast(pl.Float64).to_numpy()
                t = np.where(np.isfinite(raw_ts), raw_ts, fallback_t)
            else:
                t = fallback_t

            # Map original cols back to stripped channel names for yielding
            values: dict[str, np.ndarray] = {}
            for ch_name, orig_col in selected.items():
                if orig_col in batch.columns:
                    values[ch_name] = batch[orig_col].cast(pl.Float64).to_numpy()

            # Prepend the retained sample so boundary duplicates and backward
            # jumps are caught identically to in-batch ones.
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

            if len(t):
                pending_time = float(t[-1])
                pending_values = {name: float(array[-1]) for name, array in values.items()}
                if len(t) > 1:
                    yield {ch_name: (t[:-1], array[:-1]) for ch_name, array in values.items()}
            row_offset += len(batch)

        # Flush the retained final sample.
        if pending_time is not None and pending_values is not None:
            yield {
                name: (
                    np.asarray([pending_time], dtype=np.float64),
                    np.asarray([value], dtype=np.float64),
                )
                for name, value in pending_values.items()
            }
