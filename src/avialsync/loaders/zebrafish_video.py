"""HDF5-timed video loader for single and joined multi-trial zebrafish MP4 recordings.

Freely-swimming MP4 containers commonly declare a nominal frame rate (e.g. 90 fps)
that disagrees by more than 2x with the actual hardware frame-exposure timestamps
stored in ``<video_stem>.hdf5:/timestamps`` or
``<experiment>.hdf5:/repeat<RR>/raw_data/freely_swimming_full_movie_timestamps``.

:class:`ZebrafishVideoSource` binds those per-frame HDF5 Unix timestamps directly
via :meth:`~avialsync.core.source.VideoSource.exact_time_mapping` and joins
multi-repeat or sequential back-to-back experiment MP4s into a single shared
:class:`~avialsync.engine.segmented_media.SegmentedReader` stream in the per-user
cache without copying video bytes or modifying recording folders.
"""

from __future__ import annotations

import hashlib
import json
import logging
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

import h5py
import numpy as np

from avialsync.core.cache import CacheManager, cache_dir_for, source_identity
from avialsync.core.errors import SourceOpenError
from avialsync.loaders.joined_parts import part_stamp
from avialsync.loaders.video_standard import VideoStandardLoader
from avialsync.loaders.zebrafish_format import (
    resolve_single_mp4_timestamps,
    strictly_increasing_indices,
)

logger = logging.getLogger(__name__)

#: Virtual child name under the first MP4 file for a joined multi-part stream.
ZEBRAFISH_JOINED_VIDEO = "zebrafish_joined_video"
_CACHE_VERSION = 1
_MANIFEST_NAME = "zebrafish_parts.segments.json"


def _read_h5_timestamps(h5_path: Path, dataset_path: str) -> np.ndarray:
    """Read and clean a 1D float64 Unix timestamp array from an HDF5 dataset."""
    try:
        with h5py.File(h5_path, "r") as h5:
            if dataset_path not in h5:
                raise SourceOpenError(f"Dataset {dataset_path} missing in {h5_path.name}")
            raw = np.asarray(h5[dataset_path][:], dtype=np.float64).reshape(-1)
    except OSError as error:
        raise SourceOpenError(f"Cannot read timestamps from {h5_path.name}: {error}") from error
    clean, _ = strictly_increasing_indices(raw)
    if clean.size < 2:
        raise SourceOpenError(f"Too few valid frame timestamps in {h5_path.name}:{dataset_path}")
    return clean


class _ZebrafishVideoCache(CacheManager):
    """Per-user cache entry keyed on every joined video and HDF5 timestamp file."""

    def __init__(self, parts: list[dict[str, Any]]) -> None:
        listing: list[dict[str, Any]] = []
        for part in parts:
            video = Path(str(part["video"]))
            entry: dict[str, Any] = {
                "video": str(video),
                "start": float(part.get("start", 0.0)),
                **part_stamp(video),
            }
            ts_h5 = part.get("timestamps_h5")
            if ts_h5:
                entry["ts_h5"] = str(ts_h5)
                entry["ts_ds"] = str(part.get("timestamps_dataset", "/timestamps"))
                entry["ts_stamp"] = part_stamp(Path(str(ts_h5)))
            listing.append(entry)
        super().__init__(loader_version=_CACHE_VERSION, cache_config={"parts": listing})
        self._digest = hashlib.sha1(
            json.dumps(listing, sort_keys=True).encode("utf-8"), usedforsecurity=False
        ).hexdigest()
        self._count = len(parts)

    def get_cache_dir(self, source_path: Path) -> Path:
        tag = f"{source_identity(source_path)}#zfvideo{self._count}-{self._digest[:12]}"
        return cache_dir_for(tag, self._root)


class ZebrafishVideoSource(VideoStandardLoader):
    """Single or multi-trial joined zebrafish video timed by HDF5 frame timestamps."""

    def __init__(self) -> None:
        super().__init__()
        self._parts: list[dict[str, Any]] = []
        self._joined_manifest: Path | None = None
        self._raw_config: dict[str, Any] = {}
        self._timing_summary_text: str = ""

    @classmethod
    def display_name(cls) -> str:
        return "Video"

    @classmethod
    def display_aliases(cls) -> list[str]:
        return ["Video (Joined Parts)"]

    @classmethod
    def can_open(cls, path: Path) -> float:
        """Claim virtual joined paths (1.0) and MP4s with zebrafish HDF5 frame timestamps (0.95)."""
        if path.name == ZEBRAFISH_JOINED_VIDEO and path.parent.is_file():
            return 1.0
        if path.is_file() and path.suffix.lower() == ".mp4":
            if resolve_single_mp4_timestamps(path) is not None:
                return 0.95
        return 0.0

    def open(self, path: Path, config: dict[str, Any]) -> None:
        self._raw_config = dict(config)
        parts_cfg = config.get("parts")
        if parts_cfg or path.name == ZEBRAFISH_JOINED_VIDEO:
            self._parts = [dict(p) for p in (parts_cfg or ())]
            if not self._parts:
                raise SourceOpenError("Joined zebrafish video requires non-empty parts config.")
            self._path = path
            self._config = dict(config)
            return

        super().open(path, dict(config))
        self._bind_single_hdf5_timestamps(path, config)

    def _bind_single_hdf5_timestamps(self, path: Path, config: dict[str, Any]) -> None:
        ts_h5_raw = config.get("timestamps_h5")
        ts_ds = str(config.get("timestamps_dataset") or "")
        if ts_h5_raw and ts_ds:
            ts_h5 = Path(str(ts_h5_raw))
        else:
            resolved = resolve_single_mp4_timestamps(path)
            if resolved is None:
                return
            ts_h5, ts_ds = resolved

        if self._frame_times is None or len(self._frame_times) < 2:
            return
        recorded = _read_h5_timestamps(ts_h5, ts_ds)
        count = min(len(self._frame_times), len(recorded))
        if count < 2:
            return
        origin = float(config.get("epoch_origin", recorded[0]))
        master = recorded[:count] - origin
        source = np.asarray(self._frame_times[:count], dtype=np.float64)
        valid = (np.r_[True, np.diff(master) > 0.0]) & (np.r_[True, np.diff(source) > 0.0])
        master = np.ascontiguousarray(master[valid], dtype=np.float64)
        source = np.ascontiguousarray(source[valid], dtype=np.float64)
        if len(master) < 2:
            return
        self._exact_master = master
        self._exact_source = source
        self._timing_file = f"{ts_h5}#{ts_ds}"
        self._timing_summary_text = f"{ts_h5.name}:{ts_ds}"
        self._timing_start_epoch = origin

    def needs_conversion(self) -> bool:
        return bool(self._parts)

    def prepare_is_atomic(self) -> bool:
        return bool(self._parts)

    def prepare(self, progress_cb: Callable[[float], None]) -> Path:
        if not self._parts:
            return super().prepare(progress_cb)
        first_video = Path(str(self._parts[0]["video"]))
        cache = _ZebrafishVideoCache(self._parts)
        entry = cache.get_cache_dir(first_video)
        manifest = entry / _MANIFEST_NAME
        stamps_npz = entry / "exact_mapping.npz"
        if not (cache.is_cache_valid(first_video) and manifest.is_file() and stamps_npz.is_file()):
            self._build_joined_cache(cache, first_video, progress_cb)
        clean_cfg = {k: v for k, v in self._raw_config.items() if k != "parts"}
        super().open(manifest, clean_cfg)
        with np.load(stamps_npz, allow_pickle=False) as saved:
            master = np.asarray(saved["master"], dtype=np.float64)
            counts = [int(c) for c in saved["counts"].tolist()]
        if self._frame_times is not None and len(self._frame_times) >= len(master) >= 2:
            source = np.asarray(self._frame_times[: len(master)], dtype=np.float64)
            valid = (np.r_[True, np.diff(master) > 0.0]) & (np.r_[True, np.diff(source) > 0.0])
            if int(np.count_nonzero(valid)) >= 2:
                self._exact_master = np.ascontiguousarray(master[valid], dtype=np.float64)
                self._exact_source = np.ascontiguousarray(source[valid], dtype=np.float64)
        self._timing_summary_text = f"HDF5 timestamps ({len(counts)} parts joined)"
        if "session_epoch" in self._raw_config:
            self._timing_start_epoch = float(self._raw_config["session_epoch"])
        self._joined_manifest = manifest
        progress_cb(1.0)
        return manifest

    def _measure_part_segment(
        self, part: dict[str, Any], prev_end: float | None
    ) -> tuple[Any, tuple[np.ndarray, np.ndarray, float], np.ndarray, int]:
        from avialsync.engine.segmented_media import Segment, file_table

        video = Path(str(part["video"]))
        ticks, keys, base = file_table(video)
        if len(ticks) == 0:
            raise SourceOpenError(f"{video.name} contains no decodable video frames.")
        part_start = float(part.get("start", 0.0))
        ts_h5, ts_ds = part.get("timestamps_h5"), str(part.get("timestamps_dataset") or "")
        if ts_h5 and ts_ds:
            recorded = _read_h5_timestamps(Path(str(ts_h5)), ts_ds)
            origin = float(part.get("epoch_origin", recorded[0]))
            keep = min(len(ticks), len(recorded))
            part_master = part_start + (recorded[:keep] - origin)
        else:
            keep = len(ticks)
            part_master = part_start + (ticks[:keep] - ticks[0]) * base
        if keep < 2:
            raise SourceOpenError(f"{video.name} has fewer than 2 timed frames.")
        if prev_end is not None and part_master[0] <= prev_end:
            part_master = part_master + ((prev_end - part_master[0]) + 1e-3)
        seg = Segment(
            str(video.resolve()), 0, keep, start=float(part_master[0]), end=float(part_master[-1])
        )
        return seg, (ticks, keys, base), part_master, keep

    def _build_joined_cache(
        self,
        cache: _ZebrafishVideoCache,
        first_video: Path,
        progress_cb: Callable[[float], None],
    ) -> None:
        from avialsync.engine.segmented_media import write_manifest, write_tables

        staging = cache.get_temp_cache_dir(first_video)
        try:
            tables: list[tuple[np.ndarray, np.ndarray, float]] = []
            segments: list[Any] = []
            master_chunks: list[np.ndarray] = []
            counts: list[int] = []
            for idx, part in enumerate(self._parts):
                prev_end = float(master_chunks[-1][-1]) if master_chunks else None
                seg, table, part_master, keep = self._measure_part_segment(part, prev_end)
                segments.append(seg)
                tables.append(table)
                master_chunks.append(part_master)
                counts.append(keep)
                progress_cb((idx + 1) / len(self._parts))
            write_manifest(staging / _MANIFEST_NAME, segments)
            write_tables(staging / _MANIFEST_NAME, tables)
            np.savez(
                staging / "exact_mapping.npz",
                master=np.concatenate(master_chunks).astype(np.float64),
                counts=np.asarray(counts, dtype=np.int64),
            )
            cache.commit_cache(first_video, staging)
        except BaseException:
            shutil.rmtree(staging, ignore_errors=True)
            raise

    def media_path(self) -> Path:
        if self._parts:
            if self._joined_manifest is None:
                raise SourceOpenError("Joined zebrafish video has not been prepared.")
            return self._joined_manifest
        return super().media_path()

    def timing_summary(self) -> str:
        return self._timing_summary_text or super().timing_summary()

    def import_config(self) -> dict[str, Any]:
        return {k: v for k, v in self._raw_config.items() if not str(k).startswith("_")}
