"""Multi-fish 2D articulated midline pose loader for zebrafish MP4 overlays."""

from __future__ import annotations

import re
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any

import h5py
import numpy as np

from avialsync.core.errors import MissingColumnError, SourceOpenError
from avialsync.core.interval_series import strictly_increasing_indices
from avialsync.core.pose import PosePoint, PoseSchema
from avialsync.core.source import ChannelInfo, TimeSeriesSource
from avialsync.loaders.hdf5_io import open_readonly_hdf5
from avialsync.loaders.zebrafish_format import (
    FISH_GROUP_RE,
    decode_h5_str_list,
)

DEFAULT_MIDLINE_POINTS = 10
_CHUNK_ROWS = 262_144


def build_fish_skeleton(
    fish_ids: Sequence[str], num_points: int = DEFAULT_MIDLINE_POINTS
) -> list[tuple[str, str]]:
    """Return consecutive spine edges ``(fish00_pt00, fish00_pt01)`` across all fish."""
    edges: list[tuple[str, str]] = []
    for fish in fish_ids:
        for idx in range(max(0, num_points - 1)):
            edges.append((f"{fish}_pt{idx:02d}", f"{fish}_pt{idx + 1:02d}"))
    return edges


def _midline_column_indices(col_names: Sequence[str], count: int) -> tuple[list[int], list[int]]:
    xs = [i for i, c in enumerate(col_names) if re.match(r"^midline_x\d+$", c)]
    ys = [i for i, c in enumerate(col_names) if re.match(r"^midline_y\d+$", c)]
    n_avail = min(len(xs), len(ys))
    if n_avail == 0:
        return [], []
    picked = np.linspace(0, n_avail - 1, min(max(2, count), n_avail)).round().astype(int)
    unique_idx = list(dict.fromkeys(int(i) for i in picked))
    return [xs[i] for i in unique_idx], [ys[i] for i in unique_idx]


class ZebrafishPoseSource(TimeSeriesSource):
    """Multi-fish 2D articulated midline pose source timed by HDF5 Unix timestamps."""

    def __init__(self) -> None:
        self._parts: list[dict[str, Any]] = []
        self._fish_ids: tuple[str, ...] = ()
        self._num_points: int = DEFAULT_MIDLINE_POINTS
        self._schema: PoseSchema = PoseSchema()
        self._channels: list[ChannelInfo] = []

    @classmethod
    def display_name(cls) -> str:
        return "2D Midline Tracking (HDF5)"

    @classmethod
    def pose_roles(cls) -> tuple[str, ...]:
        return ("overlay2d",)

    @classmethod
    def can_open(cls, path: Path) -> float:
        return 0.0

    def open(self, path: Path, config: dict[str, Any]) -> None:
        raw_parts = config.get("parts")
        if raw_parts:
            self._parts = [dict(p) for p in raw_parts]
        else:
            self._parts = [
                {
                    "h5_path": str(config.get("h5_path") or path),
                    "repeat": str(config.get("repeat") or "repeat00"),
                    "video_width": int(config.get("video_width") or 1),
                    "video_height": int(config.get("video_height") or 1),
                    "start": float(config.get("start", 0.0)),
                    "epoch_origin": config.get("epoch_origin"),
                }
            ]
        self._num_points = max(2, int(config.get("midline_points", DEFAULT_MIDLINE_POINTS)))
        fish_seen, rate_hz = self._probe_fish_and_rate()
        if not fish_seen:
            raise SourceOpenError(f"No freely_swimming_tracking_data found for {path.name}")
        self._fish_ids = tuple(fish_seen)
        self._build_schema(rate_hz)

    def _probe_fish_and_rate(self) -> tuple[list[str], float | None]:
        fish_seen: list[str] = []
        rates: list[float] = []
        for part in self._parts:
            h5_file = Path(str(part["h5_path"]))
            repeat = str(part["repeat"])
            try:
                with open_readonly_hdf5(h5_file) as h5:
                    raw = h5.get(f"{repeat}/raw_data")
                    if not isinstance(raw, h5py.Group):
                        continue
                    for key in sorted(raw.keys()):
                        if FISH_GROUP_RE.match(key) and "freely_swimming_tracking_data" in raw[key]:
                            if key not in fish_seen:
                                fish_seen.append(key)
                    if fish_seen and fish_seen[0] in raw:
                        ds = raw[fish_seen[0]]["freely_swimming_tracking_data"]
                        if ds.shape[0] >= 16:
                            sample_t = np.asarray(ds[: min(256, ds.shape[0]), 0], dtype=np.float64)
                            dt = np.diff(sample_t[np.isfinite(sample_t)])
                            dt = dt[dt > 0]
                            if dt.size:
                                rates.append(float(1.0 / np.median(dt)))
            except OSError as error:
                raise SourceOpenError(f"Cannot open pose HDF5 {h5_file.name}: {error}") from error
        return fish_seen, (float(np.median(rates)) if rates else None)

    def _build_schema(self, rate_hz: float | None) -> None:
        points: list[PosePoint] = []
        channels: list[ChannelInfo] = []
        for fish in self._fish_ids:
            for pt_idx in range(self._num_points):
                pt = PosePoint(individual=fish, bodypart=f"pt{pt_idx:02d}", axes=("x", "y"))
                points.append(pt)
                for axis in ("x", "y"):
                    channels.append(
                        ChannelInfo(
                            name=pt.channel(axis),
                            unit="px",
                            dtype="float64",
                            rate_hz=rate_hz,
                            shown=True,
                        )
                    )
        self._schema = PoseSchema(points=tuple(points), frame_indexed=False)
        self._channels = channels

    def channels(self) -> list[ChannelInfo]:
        return list(self._channels)

    def pose_schema(self) -> PoseSchema | None:
        return self._schema

    def read_chunks(self, ch: str) -> Iterator[tuple[np.ndarray, np.ndarray]]:
        known = {c.name for c in self._channels}
        if ch not in known:
            raise MissingColumnError(ch, sorted(known))
        for batch in self.read_all_chunks((ch,)):
            yield batch[ch]

    def read_all_chunks(
        self, channels: tuple[str, ...] | None = None
    ) -> Iterator[dict[str, tuple[np.ndarray, np.ndarray]]]:
        wanted = tuple(channels or (c.name for c in self._channels))
        last_time = -np.inf
        for part in self._parts:
            for chunk in self._iter_part_chunks(part, wanted, last_time):
                first_t = next(iter(chunk.values()))[0]
                if len(first_t):
                    last_time = float(first_t[-1])
                yield chunk

    def _iter_part_chunks(
        self,
        part: dict[str, Any],
        wanted: tuple[str, ...],
        min_after: float,
    ) -> Iterator[dict[str, tuple[np.ndarray, np.ndarray]]]:
        h5_file = Path(str(part["h5_path"]))
        repeat = str(part["repeat"])
        width = float(part.get("video_width") or 1.0)
        height = float(part.get("video_height") or 1.0)
        start_offset = float(part.get("start", 0.0))
        origin_cfg = part.get("epoch_origin")

        with open_readonly_hdf5(h5_file) as h5:
            raw = h5.get(f"{repeat}/raw_data")
            if not isinstance(raw, h5py.Group):
                return
            present_fish = [
                f for f in self._fish_ids if f in raw and "freely_swimming_tracking_data" in raw[f]
            ]
            if not present_fish:
                return
            ref_ds = raw[present_fish[0]]["freely_swimming_tracking_data"]
            col_names = decode_h5_str_list(ref_ds.attrs.get("column_names"))
            col_map = {name: i for i, name in enumerate(col_names)}
            base_cols = (
                col_map.get("x_position", 2),
                col_map.get("y_position", 3),
                col_map.get("accumulated_orientation", 5),
            )
            t_col = col_map.get("time", 0)
            mx_cols, my_cols = _midline_column_indices(col_names, self._num_points)
            n_rows = int(ref_ds.shape[0])
            origin = float(origin_cfg) if origin_cfg is not None else 0.0
            for row0 in range(0, n_rows, _CHUNK_ROWS):
                row1 = min(n_rows, row0 + _CHUNK_ROWS)
                clean_t, idx = strictly_increasing_indices(
                    np.asarray(ref_ds[row0:row1, t_col], dtype=np.float64)
                )
                if clean_t.size == 0:
                    continue
                times = start_offset + (clean_t - origin) if origin_cfg is not None else clean_t
                keep_after = times > min_after
                if not np.all(keep_after):
                    times, idx = times[keep_after], idx[keep_after]
                if times.size == 0:
                    continue
                min_after = float(times[-1])
                yield self._compute_pose_chunk(
                    raw,
                    present_fish,
                    (row0, row1),
                    idx,
                    times,
                    wanted,
                    base_cols,
                    (mx_cols, my_cols),
                    (width, height),
                )

    def _compute_pose_chunk(
        self,
        raw: h5py.Group,
        present_fish: list[str],
        row_span: tuple[int, int],
        idx: np.ndarray,
        times: np.ndarray,
        wanted: tuple[str, ...],
        base_cols: tuple[int, int, int],
        midline_cols: tuple[list[int], list[int]],
        dims: tuple[float, float],
    ) -> dict[str, tuple[np.ndarray, np.ndarray]]:
        row0, row1 = row_span
        x_col, y_col, ori_col = base_cols
        mx_cols, my_cols = midline_cols
        width, height = dims
        wanted_set = set(wanted)
        computed: dict[str, np.ndarray] = {}
        for fish in present_fish:
            if not any(ch.startswith(f"{fish}_") for ch in wanted_set):
                continue
            ds = raw[fish]["freely_swimming_tracking_data"]
            if len(wanted_set) <= 2:
                xpos = np.asarray(ds[row0:row1, x_col], dtype=np.float64)[idx]
                ypos = np.asarray(ds[row0:row1, y_col], dtype=np.float64)[idx]
                theta = np.deg2rad(np.asarray(ds[row0:row1, ori_col], dtype=np.float64)[idx])
                block: np.ndarray | None = None
            else:
                block = np.asarray(ds[row0:row1, :], dtype=np.float64)[idx]
                xpos = block[:, x_col]
                ypos = block[:, y_col]
                theta = np.deg2rad(block[:, ori_col])
            cos_t, sin_t = np.cos(theta), np.sin(theta)
            for pt_idx in range(self._num_points):
                ch_x, ch_y = f"{fish}_pt{pt_idx:02d}_x", f"{fish}_pt{pt_idx:02d}_y"
                if ch_x not in wanted_set and ch_y not in wanted_set:
                    continue
                if pt_idx < len(mx_cols):
                    if block is not None:
                        mx, my = block[:, mx_cols[pt_idx]], block[:, my_cols[pt_idx]]
                    else:
                        mx = np.asarray(ds[row0:row1, mx_cols[pt_idx]], dtype=np.float64)[idx]
                        my = np.asarray(ds[row0:row1, my_cols[pt_idx]], dtype=np.float64)[idx]
                    ax = xpos + cos_t * mx - sin_t * my
                    ay = ypos + sin_t * mx + cos_t * my
                else:
                    ax, ay = xpos, ypos
                if ch_x in wanted_set:
                    computed[ch_x] = np.ascontiguousarray((ax + 1.0) * 0.5 * width)
                if ch_y in wanted_set:
                    computed[ch_y] = np.ascontiguousarray((1.0 - ay) * 0.5 * height)
        nan_fill = np.full(times.size, np.nan, dtype=np.float64)
        return {ch: (times, computed.get(ch, nan_fill)) for ch in wanted}
