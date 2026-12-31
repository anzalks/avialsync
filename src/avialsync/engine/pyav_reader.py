"""Headless exact-frame video reading on PyAV.

This is the decoder the application scrubs with.  It owns four things: the
presentation-timestamp table, the resolution of a source time to a frame index,
seek-and-decode, and a small window of recently decoded frames.

No PySide6 import — a reader works without Qt.  It is
also safe to drive from a worker thread: PyAV releases the GIL during decode, so
several readers genuinely decode in parallel.  One reader is
*not* re-entrant, because it carries decoder position; give each pane its own.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
from collections import OrderedDict
from collections.abc import Iterator
from pathlib import Path
from typing import Protocol, Self, cast

import av
import numpy as np
import xxhash

from avialsync.core.cache import CacheManager
from avialsync.core.errors import CacheError, SourceOpenError
from avialsync.core.video_timing import frame_index_at
from avialsync.engine.display_pipeline import _contiguous, extract_native_greyscale

# Imported at module scope deliberately. The rule forbidding a top-level decoder
# import existed because a missing libmpv crashed with a ctypes traceback
# at launch; PyAV carries its own FFmpeg inside its wheel, so that case cannot
# occur — pip either installed the decoder or the install itself failed.
# Deferring it would only move its 94 ms first-import onto whichever thread
# reached it first: a decode thread on first open, or the diagnostics thread,
# with the two able to contend on the import lock. Paying it once at startup is
# both cheaper to reason about and deterministic.

#: Frames kept per reader.  Held in the decoder's own pixel format rather than
#: RGB — 2.3 MB per 1440x1080 frame instead of 4.6 MB — because converting on
#: demand costs 0.28 ms and re-decoding costs milliseconds.  Twenty-four frames
#: covers a slider drag's worth of back-and-forth on three cameras for ~166 MB,
#: inside the 2.5 GB idle budget.
DEFAULT_CACHE_FRAMES = 24
#: Per-reader decoded-frame memory ceiling (~96 MiB), always retaining >= 2 frames.
DEFAULT_MAX_CACHE_BYTES = 96 * 1024 * 1024
VIDEO_INDEX_CACHE_VERSION = 3
_PTS_NAME = "video_pts_ticks.npy"
_KEYFRAMES_NAME = "video_keyframe_indices.npy"
_INDEX_META_NAME = "video_index.json"
logger = logging.getLogger(__name__)


def _array_digest(values: np.ndarray) -> str:
    """Detect a changed but still ordered cached timestamp or keyframe table."""
    return xxhash.xxh64(memoryview(values).cast("B")).hexdigest()


def _frame_nbytes(frame: av.VideoFrame) -> int:
    """Estimate total plane buffer bytes held by a decoded ``av.VideoFrame``."""
    try:
        total = sum(int(plane.buffer_size) for plane in frame.planes)
        if total > 0:
            return total
    except (AttributeError, TypeError):
        pass
    return max(1, int(frame.width) * int(frame.height) * 3)


class _TimeBase(Protocol):
    @property
    def numerator(self) -> int: ...

    @property
    def denominator(self) -> int: ...

    def __float__(self) -> float: ...


def _frame_array(frame: av.VideoFrame, native_greyscale: bool) -> np.ndarray:
    return (
        extract_native_greyscale(frame)
        if native_greyscale
        else _contiguous(frame.to_ndarray(format="rgb24"))
    )


class PyAVReader:
    """Decode the exact frame presented at a given source time.

    The reader never guesses a frame from a nominal rate.  Every lookup goes
    through the demuxed timestamp table, so variable-rate and dropped-exposure
    footage resolve as correctly as clean CFR material.

    Attributes:
        path: The media file being read.
    """

    def __new__(
        cls,
        path: Path | str,
        max_cached_frames: int = DEFAULT_CACHE_FRAMES,
        *,
        table: tuple[np.ndarray, np.ndarray] | None = None,
    ) -> Self:
        """Open a joined-video manifest as one video (``engine.segmented_media``)."""
        del max_cached_frames, table
        if cls is PyAVReader and str(path).endswith(".segments.json"):
            from avialsync.engine.segmented_media import SegmentedReader

            return cast(Self, super().__new__(SegmentedReader))
        return super().__new__(cls)

    def __init__(
        self,
        path: Path | str,
        max_cached_frames: int = DEFAULT_CACHE_FRAMES,
        *,
        table: tuple[np.ndarray, np.ndarray] | None = None,
    ) -> None:
        """Open ``path`` and build its presentation-timestamp table.

        Args:
            path: Media file to read.
            max_cached_frames: Size of the recently-decoded frame window.
            table: ``(pts ticks, keyframe indices)`` already known for this
                file, as a joined video's manifest stores them; skips looking
                the table up, which is most of opening a file.

        Raises:
            SourceOpenError: The file cannot be opened or carries no video
                stream with usable timestamps.
        """
        self.path = Path(path)
        self._max_cached_frames = max(1, max_cached_frames)
        self._max_cache_bytes = DEFAULT_MAX_CACHE_BYTES
        self._cache_bytes = 0
        self._cache: OrderedDict[int, av.VideoFrame] = OrderedDict()
        self._decoded_index: int | None = None
        self._frames: Iterator[av.VideoFrame] | None = None

        try:
            self._container = av.open(str(self.path))
        except (av.FFmpegError, OSError) as error:
            raise SourceOpenError(f"Cannot open video: {self.path} ({error})") from error
        try:
            self._stream = self._container.streams.video[0]
        except IndexError:
            self._container.close()
            raise SourceOpenError(f"No video stream in: {self.path}") from None

        try:
            # Multi-threaded decode per stream, capped at 4 so 16 cameras spawn <= 64 threads.
            self._stream.thread_type = "AUTO"
            self._stream.thread_count = min(4, max(1, os.cpu_count() or 2))

            # Without a time base a packet timestamp is an uninterpretable integer.
            # Refusing here is the honest outcome: the alternative is to invent a
            # rate and silently misdate every frame in the file.
            time_base = self._stream.time_base
            if time_base is None:
                raise SourceOpenError(
                    "Video stream declares no time base, so its timestamps cannot be read: "
                    f"{self.path}"
                )

            if table is not None:
                self._pts_ticks, self._keyframe_indices = table
            else:
                self._pts_ticks, self._keyframe_indices = self._known_table(time_base)
            if not len(self._pts_ticks):
                raise SourceOpenError(f"Video stream carries no timestamps: {self.path}")
            self._frame_times: np.ndarray = self._pts_ticks * float(time_base)
        except SourceOpenError:
            self._container.close()
            raise
        except Exception as error:
            self._container.close()
            raise SourceOpenError(f"Cannot read video timestamps: {self.path} ({error})") from error

    def _known_table(self, time_base: _TimeBase) -> tuple[np.ndarray, np.ndarray]:
        """The cached table, else the container's own index, else one full read."""
        cached = self._load_cached_index(time_base)
        if cached is not None:
            self._cache_manager().record_access(self.path)
            return cached
        indexed = self._index_table()
        table = indexed if indexed is not None else self._build_pts_table()
        if len(table[0]):
            self._pts_ticks, self._keyframe_indices = table
            self._save_cached_index(time_base)
        return table

    def _cache_manager(self) -> CacheManager:
        """Use the loader's source entry for this decoder's index."""
        return CacheManager(loader_version=VIDEO_INDEX_CACHE_VERSION)

    def _load_cached_index(self, time_base: _TimeBase) -> tuple[np.ndarray, np.ndarray] | None:
        """Reuse only a complete, ordered index for this file and stream time base."""
        manager = self._cache_manager()
        if not manager.is_cache_valid(self.path):
            return None
        directory = manager.get_cache_dir(self.path)
        try:
            metadata = json.loads((directory / _INDEX_META_NAME).read_text(encoding="utf-8"))
            if metadata["time_base"] != [time_base.numerator, time_base.denominator]:
                return None
            pts = np.load(directory / _PTS_NAME, mmap_mode="r", allow_pickle=False)
            keyframes = np.load(directory / _KEYFRAMES_NAME, mmap_mode="r", allow_pickle=False)
            if (
                pts.ndim != 1
                or keyframes.ndim != 1
                or pts.dtype != np.int64
                or keyframes.dtype != np.int64
                or len(pts) == 0
                or len(keyframes) == 0
                or keyframes[0] != 0
                or keyframes[-1] >= len(pts)
                or np.any(np.diff(pts) <= 0)
                or np.any(np.diff(keyframes) <= 0)
                or _array_digest(pts) != metadata["pts_hash"]
                or _array_digest(keyframes) != metadata["keyframes_hash"]
            ):
                return None
            return pts, keyframes
        except (OSError, TypeError, ValueError, AttributeError, KeyError):
            logger.warning("Ignoring invalid video index for %s", self.path, exc_info=True)
            return None

    def _save_cached_index(self, time_base: _TimeBase) -> None:
        """Atomically persist the one table used for playback and loader timing."""
        manager = self._cache_manager()
        staging: Path | None = None
        try:
            staging = manager.get_temp_cache_dir(self.path)
            np.save(staging / _PTS_NAME, self._pts_ticks, allow_pickle=False)
            np.save(staging / _KEYFRAMES_NAME, self._keyframe_indices, allow_pickle=False)
            (staging / _INDEX_META_NAME).write_text(
                json.dumps(
                    {
                        "time_base": [time_base.numerator, time_base.denominator],
                        "pts_hash": _array_digest(self._pts_ticks),
                        "keyframes_hash": _array_digest(self._keyframe_indices),
                    }
                ),
                encoding="utf-8",
            )
            manager.commit_cache(self.path, staging)
        except (CacheError, OSError):
            logger.warning("Could not cache video index for %s", self.path, exc_info=True)
            if staging is not None:
                shutil.rmtree(staging, ignore_errors=True)

    # -- table -----------------------------------------------------------

    def _index_table(self) -> tuple[np.ndarray, np.ndarray] | None:
        """The frame table from the container's own index, when it is provably complete.

        An AVI of MJPEG -- every camera on the AOL rig -- or a non-reordered
        MP4/MOV (no B-frames or ``ctts`` composition offsets, verified against
        leading packets) carries an index of every frame's timestamp, so the
        index *is* the table a full demux would build: tens of milliseconds to
        read instead of streaming multi-gigabyte media payloads over USB. Used
        only when the index has one entry per frame the header declares, none
        empty, in strictly increasing order; anything else is read in full.
        """
        fmt = (self._container.format.name or "").split(",")[0]
        if fmt == "mov":
            from avialsync.engine.mp4_index import mp4_index_table

            return mp4_index_table(self._container, self._stream, self.path)
        if fmt != "avi":
            return None
        if (self._stream.codec_context.name or "") != "mjpeg":
            return None
        try:
            entries = self._stream.index_entries
            ticks = np.fromiter((entry.timestamp for entry in entries), dtype=np.int64)
            sizes = np.fromiter((entry.size for entry in entries), dtype=np.int64)
        except (AttributeError, TypeError, ValueError):
            return None
        declared = int(self._stream.frames or 0)
        if (
            not len(ticks)
            or len(ticks) != declared
            or bool(np.any(sizes <= 0))
            or bool(np.any(np.diff(ticks) <= 0))
        ):
            return None
        return ticks, np.arange(len(ticks), dtype=np.int64)

    def _build_pts_table(self) -> tuple[np.ndarray, np.ndarray]:
        """Demux one pass to collect presentation timestamps and keyframes.

        Demux only — no decode — so this reads the file's packet headers rather
        than its pixels.

        Trap: long-GOP H.264 arrives in *decode* order, so the raw packet
        sequence is not sorted by pts.  Sorting into display order here is what
        makes every later ``searchsorted`` mean what it says; skipping it
        scrambles every lookup quietly rather than loudly.
        """
        ticks: list[int] = []
        keyframe_ticks: list[int] = []
        for packet in self._container.demux(self._stream):
            if packet.pts is None:
                continue
            ticks.append(packet.pts)
            if packet.is_keyframe:
                keyframe_ticks.append(packet.pts)
        self._rewind()

        pts = np.unique(np.asarray(ticks, dtype=np.int64))
        keyframes = np.searchsorted(pts, np.unique(np.asarray(keyframe_ticks, dtype=np.int64)))
        if not len(keyframes) or keyframes[0] != 0:
            # A stream whose first frame is not flagged as a keyframe would
            # otherwise leave early indices with nowhere to seek back to.
            keyframes = np.concatenate(([0], keyframes))
        return pts, np.unique(keyframes)

    @property
    def frame_times(self) -> np.ndarray:
        """Presentation timestamps in source seconds, display order."""
        return self._frame_times

    @property
    def frame_count(self) -> int:
        """Number of frames the container actually carries timestamps for."""
        return int(len(self._pts_ticks))

    @property
    def stream(self) -> av.VideoStream:
        """The decoded video stream, for callers building format metadata."""
        return self._stream

    def index_at_time(self, source_time: float) -> int:
        """Return the frame index presented at ``source_time``.

        The one resolution step in the application: whatever calls this both
        selects and names the frame, so a readout can never disagree with the
        picture beside it.
        """
        return frame_index_at(self._frame_times, source_time)

    def time_at_index(self, index: int) -> float:
        """Return the real presentation timestamp of ``index``."""
        clamped = max(0, min(int(index), self.frame_count - 1))
        return float(self._frame_times[clamped])

    # -- decoding --------------------------------------------------------

    def frame_at_time(self, source_time: float) -> av.VideoFrame:
        """Return the frame whose presentation interval contains ``source_time``."""
        return self.frame_at_index(self.index_at_time(source_time))

    def frame_at_index(self, index: int) -> av.VideoFrame:
        """Return frame ``index``, decoding only what is not already cached.

        Raises:
            SourceOpenError: The stream ended before the requested frame, which
                means the timestamp table and the packet data disagree.
        """
        target = max(0, min(int(index), self.frame_count - 1))
        cached = self._cache.get(target)
        if cached is not None:
            self._cache.move_to_end(target)
            return cached

        if not self._can_reach_by_decoding(target):
            self._seek_to_keyframe_for(target)
        return self._decode_until(target)

    def iter_frames(
        self,
        start_index: int = 0,
        stop_index: int | None = None,
        *,
        step: int = 1,
        native_greyscale: bool = True,
    ) -> Iterator[tuple[int, float, np.ndarray]]:
        """Stream ``(index, source_time_s, array)`` sequentially without polluting ``_cache``."""
        if int(step) < 1:
            raise SourceOpenError(f"step must be >= 1, got {step}.")
        stride = int(step)
        total = self.frame_count
        start = max(0, int(start_index))
        stop = total if stop_index is None else min(total, max(0, int(stop_index)))
        if start >= stop:
            return
        if not hasattr(self, "_container"):
            for idx in range(start, stop, stride):
                yield (
                    idx,
                    float(self._frame_times[idx]),
                    _frame_array(self.frame_at_index(idx), native_greyscale),
                )
            return
        yield from self._iter_container_frames(start, stop, stride, native_greyscale)

    def _iter_container_frames(
        self, start: int, stop: int, stride: int, native_greyscale: bool
    ) -> Iterator[tuple[int, float, np.ndarray]]:
        container = av.open(str(self.path))
        try:
            stream = container.streams.video[0]
            stream.thread_type = "AUTO"
            stream.thread_count = min(4, max(1, os.cpu_count() or 2))
            keyframe = self._keyframe_index_for(start)
            if keyframe > 0:
                container.seek(
                    int(self._pts_ticks[keyframe]), stream=stream, backward=True, any_frame=False
                )
            decode_iter = container.decode(stream)
            next_wanted = start
            while next_wanted < stop:
                progressed = False
                for frame in decode_iter:
                    if frame.pts is None:
                        continue
                    idx = int(np.searchsorted(self._pts_ticks, frame.pts))
                    if (
                        idx >= self.frame_count
                        or self._pts_ticks[idx] != frame.pts
                        or idx < next_wanted
                    ):
                        continue
                    while next_wanted < idx and next_wanted < stop:
                        next_wanted += stride
                    if idx == next_wanted and next_wanted < stop:
                        yield (
                            idx,
                            float(self._frame_times[idx]),
                            _frame_array(frame, native_greyscale),
                        )
                        next_wanted += stride
                    if next_wanted >= stop:
                        return
                    if (
                        stride > 1
                        and next_wanted - idx
                        > next_wanted - (kf := self._keyframe_index_for(next_wanted)) + 1
                    ):
                        container.seek(
                            int(self._pts_ticks[kf]), stream=stream, backward=True, any_frame=False
                        )
                        decode_iter = container.decode(stream)
                        progressed = True
                        break
                if not progressed:
                    break
        finally:
            container.close()

    def _can_reach_by_decoding(self, target: int) -> bool:
        """Return True if walking forward decodes no more frames than re-seeking.

        Both sides are counted in *frames*, never in seconds.  Walking costs the
        frames between here and there; re-seeking costs the frames from the
        covering keyframe to there, plus a decoder flush.  Ties therefore go to
        the walk, which is what happens when the decoder sits one frame short of
        the next keyframe: identical decode work, one pointless seek avoided.

        The seconds-based version of this rule is the trap.  A fixed 2-second
        window at 230 fps walks ~460 frames forward where a re-seek costs ~125,
        and that alone took the 3-cam jump case from 106 ms to 293 ms — over
        budget.  Nothing here may be expressed in seconds.
        """
        decoded = self._decoded_index
        if decoded is None or decoded >= target:
            return False
        walk_frames = target - decoded
        reseek_frames = target - self._keyframe_index_for(target) + 1
        return walk_frames <= reseek_frames

    def _keyframe_index_for(self, target: int) -> int:
        """Return the last keyframe at or before ``target``."""
        position = int(np.searchsorted(self._keyframe_indices, target, side="right")) - 1
        return int(self._keyframe_indices[max(0, position)])

    def _seek_to_keyframe_for(self, target: int) -> None:
        """Seek so that decoding forward reaches ``target``."""
        keyframe = self._keyframe_index_for(target)
        self._container.seek(
            int(self._pts_ticks[keyframe]),
            stream=self._stream,
            backward=True,
            any_frame=False,
        )
        self._frames = self._container.decode(self._stream)
        self._decoded_index = None

    def _rewind(self) -> None:
        """Return the container to the start with a clean decoder."""
        self._container.seek(0, stream=self._stream, backward=True, any_frame=False)
        self._frames = None
        self._decoded_index = None

    def _decode_until(self, target: int) -> av.VideoFrame:
        """Decode forward until ``target`` has been produced, caching the walk.

        Frames passed on the way are cached too — they cost nothing extra now,
        and a scrub that just walked over them is very likely to be asked for
        them again.
        """
        if self._frames is None:
            self._frames = self._container.decode(self._stream)

        for frame in self._frames:
            if frame.pts is None:
                continue
            index = int(np.searchsorted(self._pts_ticks, frame.pts))
            if index >= self.frame_count or self._pts_ticks[index] != frame.pts:
                # A timestamp the table does not know about. The table is the
                # authority for what frame numbers exist; anything else would
                # let a decoder artefact rename a frame.
                continue
            self._decoded_index = index
            self._store(index, frame)
            if index >= target:
                break

        found = self._cache.get(target)
        if found is None:
            raise SourceOpenError(
                f"Frame {target} of {self.path.name} is listed in the timestamp table "
                "but the stream ended before decoding it"
            )
        self._cache.move_to_end(target)
        return found

    def _store(self, index: int, frame: av.VideoFrame) -> None:
        if not self._cache:
            self._cache_bytes = 0
        prev = self._cache.pop(index, None)
        if prev is not None:
            self._cache_bytes = max(0, self._cache_bytes - _frame_nbytes(prev))
        self._cache[index] = frame
        self._cache_bytes += _frame_nbytes(frame)
        min_keep = min(2, self._max_cached_frames)
        while len(self._cache) > self._max_cached_frames or (
            len(self._cache) > min_keep and self._cache_bytes > self._max_cache_bytes
        ):
            _, evicted = self._cache.popitem(last=False)
            self._cache_bytes = max(0, self._cache_bytes - _frame_nbytes(evicted))

    # -- lifecycle -------------------------------------------------------

    def close(self) -> None:
        """Release the container and the cached frames."""
        self._cache.clear()
        self._cache_bytes = 0
        self._frames = None
        self._container.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()


def to_rgb_array(frame: av.VideoFrame) -> np.ndarray:
    """Convert a decoded frame to a contiguous ``(H, W, 3)`` uint8 RGB array.

    Costs ~0.5 ms at 1440x1080 — negligible beside the seek budget, and the
    reason frames are cached in their native pixel format rather than as RGB.
    """
    return _contiguous(frame.to_ndarray(format="rgb24"))
