"""One stream across a session's parts: a camera's trials as one video, its markers as one source.

A session made of parts (D-217) records the same streams in every part: the
same camera, the same markers, trial after trial. Opened file by file they
are one pane and one 3D object per trial; joined they are what they are -- one
camera, one set of markers -- with the time between parts kept as a gap
(D-219). Any session scanner declares a joined stream as one item:

* :class:`JoinedVideoSource` -- the parts' video files read as one video in
  place (:mod:`~avialsync.engine.segmented_media`), each file at its part's
  start. Any codec: each file is read through its own keyframes.
* :class:`JoinedTimeSeriesSource` -- each part read by its own loader with its
  own config (its own calibration, its own video size), every chunk moved to
  its part's start. Frame-indexed parts (pose on a video's frames) are instead
  numbered on through the joined video's frames, which time them, gaps and all.

``parts`` in the item's config is ``[{"path", "start", "config"?}]``, with
``start`` in seconds from the item's ``source_epoch`` -- the plan from
:func:`avialsync.core.trials.place`. The time series also names the loader
that reads one part (``part_loader``, ``module:Class``).
"""

from __future__ import annotations

import hashlib
import importlib
import inspect
import json
import shutil
from collections.abc import Callable, Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import numpy as np

from avialsync.core.cache import CacheManager, cache_dir_for, source_identity
from avialsync.core.errors import SourceOpenError
from avialsync.core.interval_series import strictly_increasing_indices
from avialsync.core.pose import PoseSchema
from avialsync.core.source import ChannelInfo, TimeSeriesSource
from avialsync.loaders.hdf5_io import open_readonly_hdf5
from avialsync.loaders.video_standard import VideoStandardLoader

#: Last path part of a joined video's source id: ``<first part's file>/joined_parts``.
JOINED_PARTS = "joined_parts"
_VERSION = 1
_MANIFEST_NAME = "parts.segments.json"


def _parts(config: dict[str, Any]) -> list[dict[str, Any]]:
    parts = [dict(part) for part in config.get("parts", ())]
    if not parts:
        raise SourceOpenError("A joined stream needs its parts.")
    return parts


def part_stamp(path: Path) -> dict[str, Any]:
    """What changes when a part's file does: in the config, so a cache follows it."""
    try:
        stat = path.stat()
    except OSError as error:
        raise SourceOpenError(f"Cannot inspect joined stream part {path.name}: {error}") from error
    return {"size": stat.st_size, "mtime": stat.st_mtime_ns}


def _part_media_path(part: dict[str, Any]) -> Path:
    raw = part.get("path") if "path" in part else part.get("video")
    if not raw:
        raise SourceOpenError("A joined video part requires a media path.")
    return Path(str(raw))


def probe_video_dimensions(video_path: Path) -> tuple[int, int] | None:
    """Read ``(width, height)`` from a video stream header without decoding frames."""
    import av

    try:
        with av.open(str(video_path)) as container:
            if not container.streams.video:
                return None
            ctx = container.streams.video[0].codec_context
            w, h = int(ctx.width), int(ctx.height)
            return (w, h) if (w > 0 and h > 0) else None
    except (av.FFmpegError, OSError, ValueError):
        return None


def read_h5_timestamps(h5_path: Path, dataset_path: str) -> np.ndarray:
    """Read and sanitize a 1D float64 timestamp array from an HDF5 dataset."""
    try:
        with open_readonly_hdf5(h5_path) as h5:
            if dataset_path not in h5:
                raise SourceOpenError(f"Dataset {dataset_path} missing in {h5_path.name}")
            raw = np.asarray(h5[dataset_path][:], dtype=np.float64).reshape(-1)
    except OSError as error:
        raise SourceOpenError(f"Cannot read timestamps from {h5_path.name}: {error}") from error
    clean, _ = strictly_increasing_indices(raw)
    if clean.size < 2:
        raise SourceOpenError(f"Too few valid frame timestamps in {h5_path.name}:{dataset_path}")
    return clean


class _PartsCache(CacheManager):
    """A cache entry keyed on every part (and optional timing sidecars), named inside the first."""

    def __init__(self, parts: list[dict[str, Any]], *, tag_prefix: str = "parts") -> None:
        listing: list[dict[str, Any]] = []
        for part in parts:
            media = _part_media_path(part)
            entry: dict[str, Any] = {
                "path": str(media),
                "start": float(part.get("start", 0.0)),
                **part_stamp(media),
            }
            ts_h5 = part.get("timestamps_h5")
            if ts_h5:
                entry["ts_h5"] = str(ts_h5)
                entry["ts_ds"] = str(part.get("timestamps_dataset", "/timestamps"))
                entry["ts_stamp"] = part_stamp(Path(str(ts_h5)))
                if "epoch_origin" in part and part["epoch_origin"] is not None:
                    entry["epoch_origin"] = float(part["epoch_origin"])
            listing.append(entry)
        super().__init__(loader_version=_VERSION, cache_config={"parts": listing})
        self._digest = hashlib.sha1(
            json.dumps(listing, sort_keys=True).encode("utf-8"), usedforsecurity=False
        ).hexdigest()
        self._count = len(parts)
        self._tag_prefix = tag_prefix

    def get_cache_dir(self, source_path: Path) -> Path:
        tag = f"{source_identity(source_path)}#{self._tag_prefix}{self._count}-{self._digest[:12]}"
        return cache_dir_for(tag, self._root)


class JoinedVideoSource(VideoStandardLoader):
    """A camera's part files as one video, each at its part's start, read in place."""

    _cache_tag_prefix = "parts"
    _manifest_filename = _MANIFEST_NAME

    def __init__(self) -> None:
        super().__init__()
        self._parts: list[dict[str, Any]] = []
        self._joined: Path | None = None
        self._parts_config: dict[str, Any] = {}
        self._timing_summary_text: str = ""

    @classmethod
    def display_name(cls) -> str:
        return "Video (Joined Parts)"

    @classmethod
    def can_open(cls, path: Path) -> float:
        """Claim only the joined name inside an existing file; sessions declare it."""
        return 1.0 if path.name == JOINED_PARTS and path.parent.is_file() else 0.0

    def open(self, path: Path, config: dict[str, Any]) -> None:
        self._parts, self._config = _parts(config), dict(config)
        self._parts_config = dict(config)

    def needs_conversion(self) -> bool:
        return True

    def prepare_is_atomic(self) -> bool:
        return True

    def _has_recorded_part_timestamps(self) -> bool:
        return any(
            bool(p.get("timestamps_h5") and p.get("timestamps_dataset")) for p in self._parts
        )

    def prepare(self, progress_cb: Callable[[float], None]) -> Path:
        if not self._parts:
            raise SourceOpenError("A joined video has not been opened.")
        first = _part_media_path(self._parts[0])
        cache = _PartsCache(self._parts, tag_prefix=self._cache_tag_prefix)
        entry = cache.get_cache_dir(first)
        manifest = entry / self._manifest_filename
        stamps_npz = entry / "exact_mapping.npz"
        uses_recorded = self._has_recorded_part_timestamps()
        ready = (
            cache.is_cache_valid(first)
            and manifest.is_file()
            and (not uses_recorded or stamps_npz.is_file())
        )
        if not ready:
            self._build(cache, first, progress_cb)
        config = {key: value for key, value in self._config.items() if key != "parts"}
        super().open(manifest, config)
        if uses_recorded and stamps_npz.is_file():
            self._install_joined_exact_mapping(stamps_npz)
        self._joined = manifest
        progress_cb(1.0)
        return manifest

    def _install_joined_exact_mapping(self, stamps_npz: Path) -> None:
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
        if "session_epoch" in self._parts_config:
            self._timing_start_epoch = float(self._parts_config["session_epoch"])

    def _measure_part(
        self, part: dict[str, Any], prev_end: float | None, uses_recorded: bool
    ) -> tuple[Any, tuple[np.ndarray, np.ndarray, float], np.ndarray | None, int]:
        from avialsync.engine.segmented_media import Segment, file_table

        media = _part_media_path(part)
        ticks, keys, base = file_table(media)
        if not len(ticks):
            raise SourceOpenError(f"{media.name} holds no frames.")
        start = float(part.get("start", 0.0))
        if not uses_recorded:
            return (
                Segment(str(media.resolve()), 0, len(ticks), start),
                (ticks, keys, base),
                None,
                len(ticks),
            )
        ts_h5, ts_ds = part.get("timestamps_h5"), str(part.get("timestamps_dataset") or "")
        if ts_h5 and ts_ds:
            recorded = read_h5_timestamps(Path(str(ts_h5)), ts_ds)
            origin = float(part.get("epoch_origin", recorded[0]))
            keep = min(len(ticks), len(recorded))
            part_master = start + (recorded[:keep] - origin)
        else:
            keep = len(ticks)
            part_master = start + (ticks[:keep] - ticks[0]) * base
        if keep < 2:
            raise SourceOpenError(f"{media.name} has fewer than 2 timed frames.")
        if prev_end is not None and part_master[0] <= prev_end:
            part_master = part_master + ((prev_end - part_master[0]) + 1e-3)
        seg = Segment(
            str(media.resolve()), 0, keep, start=float(part_master[0]), end=float(part_master[-1])
        )
        return seg, (ticks, keys, base), part_master, keep

    def _build(self, cache: _PartsCache, first: Path, progress_cb: Callable[[float], None]) -> None:
        """One table per file, read once, and the manifest placing each file at its start."""
        from avialsync.engine.segmented_media import (
            write_exact_mapping,
            write_manifest,
            write_tables,
        )

        staging = cache.get_temp_cache_dir(first)
        uses_recorded = self._has_recorded_part_timestamps()
        try:
            tables = []
            segments = []
            master_chunks: list[np.ndarray] = []
            counts: list[int] = []
            for number, part in enumerate(self._parts):
                prev_end = float(master_chunks[-1][-1]) if master_chunks else None
                seg, table, part_master, keep = self._measure_part(part, prev_end, uses_recorded)
                tables.append(table)
                segments.append(seg)
                if part_master is not None:
                    master_chunks.append(part_master)
                    counts.append(keep)
                progress_cb((number + 1) / len(self._parts))
            manifest_path = staging / self._manifest_filename
            write_manifest(manifest_path, segments)
            write_tables(manifest_path, tables)
            if uses_recorded and master_chunks:
                write_exact_mapping(
                    manifest_path,
                    np.concatenate(master_chunks).astype(np.float64),
                    np.asarray(counts, dtype=np.int64),
                )
            cache.commit_cache(first, staging)
        except BaseException:
            # Our own staging directory under the cache root, never a recording.
            shutil.rmtree(staging, ignore_errors=True)
            raise

    def timing_summary(self) -> str:
        return self._timing_summary_text or super().timing_summary()

    def media_path(self) -> Path:
        if self._joined is None:
            raise SourceOpenError("A joined video has not been prepared.")
        return self._joined

    def import_config(self) -> dict[str, Any]:
        """Persist joined ``parts`` for session save and restore."""
        return {k: v for k, v in self._parts_config.items() if not str(k).startswith("_")}


def _loader_class(name: str) -> type[TimeSeriesSource]:
    """The loader one part is read with, from its ``module:Class`` name."""
    module_name, _, class_name = name.partition(":")
    try:
        loader = getattr(importlib.import_module(module_name), class_name)
    except (ImportError, AttributeError) as error:
        raise SourceOpenError(f"The loader {name} for a joined stream is not installed.") from error
    if not (isinstance(loader, type) and issubclass(loader, TimeSeriesSource)):
        raise SourceOpenError(f"{name} does not read time series.")
    return loader


def loader_name(loader: type) -> str:
    """The ``module:Class`` name :class:`JoinedTimeSeriesSource` reads a part with."""
    return f"{loader.__module__}:{loader.__qualname__}"


class JoinedTimeSeriesSource(TimeSeriesSource):
    """A stream's parts, each read by its own loader, moved to each part's start.

    Parts need not record the same channels -- a later block of trials may
    track more markers. The joined source has every channel any part has;
    where a part did not record one, it reads NaN for that part's samples,
    which every view shows as missing, never as a value.
    """

    def __init__(self) -> None:
        self._parts: list[dict[str, Any]] = []
        self._loader: type[TimeSeriesSource] | None = None
        self._readers: list[TimeSeriesSource] = []
        self._channels: list[ChannelInfo] = []
        #: A part's spelling of a channel -> the joined one, where they differ in case.
        self._names: dict[str, str] = {}

    @classmethod
    def display_name(cls) -> str:
        return "Time Series (Joined Parts)"

    @classmethod
    def pose_roles(cls) -> tuple[str, ...]:
        return ("overlay2d", "pose3d", "pose3d_overlay2d")

    @classmethod
    def can_open(cls, path: Path) -> float:
        return 0.0  # declared by a session, never claimed by a drop

    def is_frame_indexed(self) -> bool:
        return bool(self._readers) and self._readers[0].is_frame_indexed()

    def open(self, path: Path, config: dict[str, Any]) -> None:
        """Open every part: their headers say which channels the joined stream has."""
        self.close()
        self._parts = _parts(config)
        self._loader = _loader_class(str(config.get("part_loader", "")))
        readers: list[TimeSeriesSource] = []
        try:
            for part in self._parts:
                readers.append(self._open_part(part))
        except BaseException:
            for reader in readers:
                close_fn = getattr(reader, "close", None)
                if callable(close_fn):
                    close_fn()
            raise
        self._readers = readers
        self._names = _one_spelling([[c.name for c in r.channels()] for r in self._readers])
        known: dict[str, ChannelInfo] = {}
        for reader in self._readers:
            for channel in reader.channels():
                name = self._names.get(channel.name, channel.name)
                known.setdefault(name, replace(channel, name=name))
        self._channels = list(known.values())

    def close(self) -> None:
        """Close all underlying part readers."""
        for reader in self._readers:
            close_fn = getattr(reader, "close", None)
            if callable(close_fn):
                close_fn()
        self._readers = []

    def _open_part(self, part: dict[str, Any]) -> TimeSeriesSource:
        assert self._loader is not None
        loader = self._loader()
        loader.open(Path(part["path"]), dict(part.get("config") or {}))
        return loader

    def channels(self) -> list[ChannelInfo]:
        if not self._readers:
            raise SourceOpenError("A joined stream has not been opened.")
        return list(self._channels)

    def pose_schema(self) -> PoseSchema | None:
        """Every part's points, in the order they first appear."""
        schemas = [schema for reader in self._readers if (schema := reader.pose_schema())]
        if not schemas:
            return None
        points: dict[str, Any] = {}
        for schema in schemas:
            for point in schema.points:
                points.setdefault(point.name.casefold(), point)
        return replace(schemas[0], points=tuple(points.values()))

    def read_chunks(self, ch: str) -> Iterator[tuple[np.ndarray, np.ndarray]]:
        for chunk in self.read_all_chunks((ch,)):
            yield chunk[ch]

    def read_all_chunks(
        self, channels: tuple[str, ...] | None = None
    ) -> Iterator[dict[str, tuple[np.ndarray, np.ndarray]]]:
        """Each part's chunks in turn, every time moved to its part's start."""
        if not self._readers:
            raise SourceOpenError("A joined stream has not been opened.")
        wanted = tuple(channels or (channel.name for channel in self._channels))
        # Frame-indexed parts (pose sampled on a video's frames) are numbered on
        # through the joined video's frames, not moved by seconds: the video's
        # own frame times say when each frame was, gaps included, and a time
        # shifted by a part's start would name a frame the video does not have.
        indexed = self.is_frame_indexed()
        frames_before = 0
        for part, reader in zip(self._parts, self._readers, strict=True):
            # This part's own spelling of each joined channel it recorded.
            own = {self._names.get(c.name, c.name): c.name for c in reader.channels()}
            present = {name: own[name] for name in wanted if name in own}
            # A part with none of the wanted channels still has samples: read
            # one of its own for their times, and the wanted ones are NaN there.
            asked = tuple(present.values()) or tuple(list(own.values())[:1])
            config = dict(part.get("config") or {})
            fps = float(config.get("fps") or 0.0)
            if indexed and fps > 0:
                start = frames_before / fps
            else:
                start = float(part["start"])
            seen = 0
            max_frame_span = 0
            for chunk in _chunks(reader, asked):
                times = next(iter(chunk.values()))[0]
                seen += len(times)
                if indexed and fps > 0 and len(times):
                    max_frame_span = max(max_frame_span, round(float(times[-1]) * fps) + 1)
                missing = np.full(len(times), np.nan, dtype=np.float64)
                yield {
                    name: (start + times, chunk[present[name]][1] if name in present else missing)
                    for name in wanted
                }
            declared_frames = int(config.get("frame_count") or 0)
            frames_before += max(declared_frames, seen, max_frame_span)


def _one_spelling(parts: list[list[str]]) -> dict[str, str]:
    """Channel names that differ only in case across parts, mapped to the first spelling.

    A label typed ``Back2`` in one block of trials and ``back2`` in the next
    is one marker -- and two files on a case-insensitive disk (macOS, Windows),
    where they would overwrite each other. Merged only when no single part
    has both spellings; then they are two channels and stay apart.
    """
    within = {
        name.casefold()
        for names in parts
        for name in names
        if sum(other.casefold() == name.casefold() for other in names) > 1
    }
    first: dict[str, str] = {}
    renames: dict[str, str] = {}
    for names in parts:
        for name in names:
            key = name.casefold()
            if key in within:
                continue
            chosen = first.setdefault(key, name)
            if name != chosen:
                renames[name] = chosen
    return renames


def _chunks(
    reader: TimeSeriesSource, channels: tuple[str, ...]
) -> Iterator[dict[str, tuple[np.ndarray, np.ndarray]]]:
    """A part's chunks, through its bulk read when it has one."""
    bulk = getattr(reader, "read_all_chunks", None)
    if callable(bulk):
        if inspect.signature(bulk).parameters:
            yield from bulk(channels)
            return
        # The documented bulk read takes no arguments (D-067) and yields every
        # channel; keep the ones asked for.
        for every in bulk():
            yield {name: every[name] for name in channels if name in every}
        return
    # Without a bulk read, each channel whole: one part is one chunk.
    chunk: dict[str, tuple[np.ndarray, np.ndarray]] = {}
    for name in channels:
        pieces = list(reader.read_chunks(name))
        if not pieces:
            return
        chunk[name] = (
            np.concatenate([times for times, _values in pieces]),
            np.concatenate([values for _times, values in pieces]),
        )
    yield chunk
