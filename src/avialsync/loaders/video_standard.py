"""Standard Video Loader."""

import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

from avialsync.core.errors import SourceOpenError
from avialsync.core.source import VideoMetadata, VideoSource

logger = logging.getLogger(__name__)

#: Divisor turning a sidecar's integer timestamps into seconds.  Machine-vision
#: cameras stamp a free-running nanosecond counter, which is why only the
#: *differences* between rows are used and the absolute value is discarded.
_SIDECAR_NANOSECONDS = 1e9


#: Serialises the one place this module changes PyAV's process-wide logging.
_LOG_LEVEL_LOCK = threading.Lock()


#: Containers claimed on sight, without opening the file.  Every one of these
#: is a format the bundled FFmpeg opens routinely; the list is a fast path, not
#: the limit of what loads — see :meth:`VideoStandardLoader.can_open`.
_VIDEO_SUFFIXES = frozenset(
    {
        ".mp4",
        ".m4v",
        ".mov",
        ".mkv",
        ".webm",
        ".avi",
        ".mpg",
        ".mpeg",
        ".m2v",
        ".ts",
        ".mts",
        ".m2ts",
        ".wmv",
        ".asf",
        ".flv",
        ".ogv",
        ".3gp",
        ".3g2",
        ".dv",
        ".mxf",
        ".vob",
        ".y4m",
        ".nut",
    }
)

#: Extensions never probed, whatever FFmpeg would make of them.
#:
#: Two reasons, both load-bearing.  **Still images**: FFmpeg opens a PNG as a
#: one-frame video stream, so an unguarded probe would claim every screenshot
#: in a session folder as a camera.  **Other loaders' formats**: handing every
#: dropped CSV to FFmpeg's format detector costs a file open per drop and risks
#: a misdetection on data that already has a loader that understands it.
_NOT_VIDEO_SUFFIXES = frozenset(
    {
        # Still images.
        ".png",
        ".jpg",
        ".jpeg",
        ".gif",
        ".bmp",
        ".tif",
        ".tiff",
        ".webp",
        ".svg",
        ".ico",
        # Tables, arrays, and archives owned by the data loaders.
        ".csv",
        ".tsv",
        ".txt",
        ".json",
        ".yaml",
        ".yml",
        ".xml",
        ".md",
        ".npy",
        ".npz",
        ".h5",
        ".hdf5",
        ".nwb",
        ".mat",
        ".parquet",
        ".pkl",
        # DeepLabCut writes its detections, assemblies and metadata as
        # ``.pickle``, never ``.pkl``, and those files sit in the same folder as
        # the recording they describe. FFmpeg's detection is permissive enough
        # to find a "video stream" in one -- a four-frame 25 fps container that
        # then raises InvalidDataError on the first decode, after blocking the
        # UI thread for seconds probing it.
        ".pickle",
        ".zip",
        ".gz",
        # Audio: openable, but it has no video stream to find.
        ".wav",
        ".mp3",
        ".flac",
        ".aac",
        ".m4a",
        ".ogg",
        ".opus",
        # Ours, and the operating system's.
        ".avv",
        ".log",
        ".ini",
        ".cfg",
        ".ds_store",
    }
)


def _holds_video_stream(path: Path) -> bool:
    """Return whether *path* opens as a container carrying real video.

    Header read only — nothing is decoded.  ``can_open`` runs on every dropped
    path for every registered loader, so this must be cheap, silent, and
    incapable of raising: a probe that threw would cost the drop, and a probe
    that logged would fill the console with FFmpeg's opinion of every CSV.

    Requires non-zero dimensions as well as a video stream.  A stream that
    declares no size is not something the panes can display, and accepting it
    would trade a clean rejection here for a failure after the pane exists.
    """
    import av

    if not path.is_file():
        # A folder, a missing file, or an object named inside another file
        # (``session.nwb/acquisition/TwoPhotonSeries``): none is a
        # container, and opening one only asks FFmpeg to fail.
        return False
    if av.logging.get_level() is None:
        # PyAV's default since 13: every FFmpeg message already goes to a no-op
        # callback, so the probe is silent without touching logging at all.
        return _probe_video_stream(path)
    # Someone enabled PyAV logging. Quietening it for the probe swaps a
    # process-wide callback, so the swap is serialised: two probes that
    # interleaved it each saved the other's PANIC as "previous" and the last
    # restore left PyAV's Python callback installed for good -- a callback that
    # takes the GIL and two Python locks from inside FFmpeg's own threads, which
    # deadlocked a pane's decoder against the thread waiting on it.
    with _LOG_LEVEL_LOCK:
        previous_level = av.logging.get_level()
        try:
            av.logging.set_level(av.logging.PANIC)
            return _probe_video_stream(path)
        finally:
            av.logging.set_level(previous_level)


def _probe_video_stream(path: Path) -> bool:
    import av

    try:
        with av.open(str(path)) as container:
            for stream in container.streams.video:
                codec_context = stream.codec_context
                if codec_context and codec_context.width and codec_context.height:
                    return True
            return False
    except Exception:
        # Anything unopenable is simply not ours to claim.
        return False


@dataclass(frozen=True)
class RecordedFrames:
    """Per-frame exposure evidence read from a capture sidecar."""

    #: Exposure time of each stored frame, in seconds from the first.
    times: np.ndarray

    #: Exposures the camera counted but did not store.  Derived from the frame
    #: counter, which is the only thing that proves they existed: the timestamps
    #: alone cannot distinguish "a frame was dropped here" from "the camera ran
    #: slower here", and on one real recording that was 9 073 frames — a quarter
    #: of the take — invisible in every other field.
    dropped: int = 0


def read_frame_timestamps(sidecar: Path) -> RecordedFrames | None:
    """Return per-frame exposure evidence from a ``frame_number,timestamp`` sidecar.

    Supports optional header rows and seconds, milliseconds, microseconds, or
    integer nanosecond counters. Returns ``None`` rather than raising for
    anything unreadable so a missing or malformed sidecar degrades timing
    without costing the video.
    """
    from avialsync.loaders.camera_timing import read_camera_frame_timing

    timing = read_camera_frame_timing(sidecar, explicit=True)
    if timing is None:
        logger.warning("Cannot parse frame timestamp sidecar %s", sidecar)
        return None
    return RecordedFrames(times=timing.times_s, dropped=timing.dropped_frames)


def read_aol_relative_times(sidecar: Path) -> RecordedFrames | None:
    """Read AOL's whitespace-separated frame, milliseconds and wall-clock rows."""
    from avialsync.loaders.camera_timing import read_aol_frame_timing

    timing = read_aol_frame_timing(sidecar)
    if timing is None:
        logger.warning("Cannot parse AOL relative-times file %s", sidecar)
        return None
    return RecordedFrames(times=timing.times_s, dropped=timing.dropped_frames)


class VideoStandardLoader(VideoSource):
    """Loads standard videos, probing metadata and frame timing with PyAV."""

    @classmethod
    def display_name(cls) -> str:
        return "Video"

    def __init__(self) -> None:
        self._path: Path | None = None
        self._config: dict[str, Any] = {}
        self._start_time: float | None = None
        self._fps: float = 30.0
        self._frame_times: np.ndarray | None = None
        self._timing_stats_source: np.ndarray | None = None
        self._timing_stats: tuple[bool, float, float, float] = (False, 30.0, 30.0, 30.0)
        # Extended metadata — all probed from the container with PyAV
        self._codec: str = "unknown"
        self._duration: float = 0.0
        self._container: str = ""
        self._width: int = 0
        self._height: int = 0
        self._pix_fmt: str = ""
        self._profile: str = ""
        self._frame_count: int | None = None
        self._file_size: int = 0
        # Per-frame timing supplied by the acquisition system, when it recorded
        # any.  Config-driven and never auto-discovered: a same-stem CSV beside a
        # video is at least as likely to be pose output as a timestamp log.
        self._exact_master: np.ndarray | None = None
        self._exact_source: np.ndarray | None = None
        self._dropped_frames: int = 0
        self._timing_file: str = ""
        self._timing_start_epoch: float | None = None

    @classmethod
    def can_open(cls, path: Path) -> float:
        """Score this file as standard video.

        Two gates, deliberately in this order.  A known container extension is
        claimed outright without touching the file, which keeps the common case
        free.  Anything else is *probed*: the decoder opens it and looks for a
        real video stream, so a recording FFmpeg can genuinely play is accepted
        even when nobody thought to list its extension.  Probing became worth
        doing when it stopped meaning "launch ffprobe" and started meaning "read
        a header in-process".

        A probed match scores below the extension-claiming loaders on purpose.
        FFmpeg's format detection is deliberately permissive, and a loader that
        outranked :class:`CSVLoader` on a misdetected table would be worse than
        one that never probed at all.
        """
        suffix = path.suffix.lower()
        if suffix in _VIDEO_SUFFIXES:
            return 0.9
        if suffix in _NOT_VIDEO_SUFFIXES:
            return 0.0
        return 0.5 if _holds_video_stream(path) else 0.0

    def open(self, path: Path, config: dict[str, Any]) -> None:
        self._path = path
        self._config = config
        self._probe_metadata(path)

        # The decoder validates and reuses its PTS index. Using that same
        # authority here keeps VFR, stepping, and trigger alignment consistent.
        self._extract_frame_times(path)
        # Override FPS and scale timestamps if explicitly requested (e.g. by a session plugin)
        override_fps = self._config.get("fps")
        if override_fps is not None and override_fps > 0 and self._fps > 0:
            scale = self._fps / float(override_fps)
            self._fps = float(override_fps)
            self._duration *= scale
            if self._frame_times is not None:
                self._frame_times = self._frame_times * scale

        from avialsync.engine.segmented_media import is_segmented

        if is_segmented(path) and self._frame_times is not None and len(self._frame_times):
            # The first file's header describes one trial, not the joined video.
            # Its parts sit at their recorded starts (D-217), so the first frame
            # is wherever the first part began -- 570 s in, for a camera that
            # missed a session's first trials -- and the bounds start there.
            # Counted from zero they ended that much early, and every later
            # trial showed No Footage over frames it had.
            self._frame_count = len(self._frame_times)
            self._duration = float(self._frame_times[-1] - self._frame_times[0])
            self._start_time = float(self._frame_times[0])
        if self._frame_count is None and self._frame_times is not None:
            self._frame_count = len(self._frame_times)
        self._frame_rate_statistics()
        self._bind_recorded_frame_times(config)

    def _probe_metadata(self, path: Path) -> None:
        """Read container and stream metadata with PyAV.

        This used to shell out to ``ffprobe`` and parse its JSON.  PyAV reads
        the same fields from the same FFmpeg libraries in-process, so the media
        runtime no longer has to exist on the machine and a four-camera
        session stops paying four process launches.

        Nothing here decodes: opening a container reads headers only.
        """
        import av

        from avialsync.core.source import source_size_bytes
        from avialsync.engine.segmented_media import (
            is_segmented,
            manifest_size_bytes,
            read_manifest,
        )

        # A joined video's files share codec and frame size: its first file
        # describes them. Its length comes from the joined frame table, and its
        # byte size sums the underlying segment recordings rather than the JSON
        # manifest in the cache.
        segmented = is_segmented(path)
        probed = Path(read_manifest(path)[0].path) if segmented else path
        try:
            container = av.open(str(probed))
        except (av.FFmpegError, OSError) as error:
            raise SourceOpenError(f"Failed to probe video: {path} ({error})") from error

        try:
            self._container = (container.format.name or "").split(",")[0]
            # Container timings are in microseconds on FFmpeg's own time base,
            # not the stream's. A container that declares neither is normal for
            # a raw stream; the frame table below is the authority regardless.
            if container.start_time is not None:
                self._start_time = container.start_time / 1_000_000.0
            self._duration = (container.duration or 0) / 1_000_000.0
            self._file_size = manifest_size_bytes(path) if segmented else source_size_bytes(path)

            try:
                stream = container.streams.video[0]
            except IndexError as error:
                raise SourceOpenError(f"No video stream found in {path}") from error

            codec_context = stream.codec_context
            self._codec = codec_context.name or "unknown"
            self._profile = codec_context.profile or ""
            self._pix_fmt = codec_context.pix_fmt or ""
            self._width = int(codec_context.width or 0)
            self._height = int(codec_context.height or 0)
            # ``base_rate`` is ffprobe's ``r_frame_rate``: the container's
            # declared rate, which for VFR media is a claim the frame
            # timestamps below routinely contradict.
            if stream.base_rate:
                self._fps = float(stream.base_rate)
            self._frame_count = int(stream.frames) or None
        finally:
            container.close()

    def _bind_recorded_frame_times(self, config: dict[str, Any]) -> None:
        """Adopt per-frame exposure times the acquisition system recorded, if given.

        A container declares a constant nominal rate whether or not the camera
        achieved it, so a capture that free-ran at 45.8 Hz and dropped frames
        still arrives labelled 30 fps CFR — 785 s of footage stretched across
        895 s of timeline, and no offset takes that back out because the error
        accumulates.  Correcting the *rate* is not enough either: with drops
        spread through the recording a single rate still leaves over a second of
        error at the worst frame.  The result is a per-frame mapping instead.

        Config keys:
            ``frame_timestamps``: path to a ``frame_number,timestamp`` sidecar.
            ``start_time``: master time of the first recorded frame (default 0).
        """
        sidecar_value = config.get("frame_timestamps")
        if not sidecar_value:
            return
        from avialsync.loaders.camera_timing import (
            align_frames_to_source,
            read_aol_frame_timing,
            read_camera_frame_timing,
            shared_aol_folder_epoch,
        )

        sidecar = Path(str(sidecar_value))
        unit = str(config.get("frame_timestamps_unit") or "auto")
        single_col = bool(config.get("frame_timestamps_single_column", False))
        if config.get("frame_timestamps_format") == "aol_relative_ms" or unit == "aol_relative_ms":
            timing = read_aol_frame_timing(sidecar)
        else:
            timing = read_camera_frame_timing(
                sidecar,
                unit=unit,
                nominal_fps=self._fps,
                explicit=True,
                allow_single_column=single_col,
            )
        if timing is None:
            logger.warning("Cannot parse frame timestamp sidecar %s", sidecar)
            return
        self._dropped_frames = timing.dropped_frames
        self._timing_file = str(sidecar)
        self._timing_start_epoch = (
            shared_aol_folder_epoch(sidecar) or timing.start_epoch
            if timing.unit == "aol_relative_ms"
            else timing.start_epoch
        )
        source = self._frame_times
        if source is None or len(source) < 2:
            logger.warning(
                "No container frame timestamps for %s; sidecar timing cannot be applied.",
                self._path,
            )
            return

        if len(source) != timing.frame_count:
            logger.warning(
                "%s has %d frames while %s lists %d frame rows.",
                Path(str(self._path)).name,
                len(source),
                sidecar.name,
                timing.frame_count,
            )
        aligned = align_frames_to_source(
            timing, source, start_time=float(config.get("start_time", 0.0))
        )
        if aligned is None:
            return
        self._exact_master, self._exact_source = aligned
        logger.info(
            "%s timed from %s: %d frames over %.3f s (container claimed %.3f s at %.3f fps); "
            "%d exposure(s) dropped.",
            Path(str(self._path)).name,
            sidecar.name,
            len(self._exact_master),
            float(self._exact_master[-1] - self._exact_master[0]),
            self._duration,
            self._fps,
            self._dropped_frames,
        )

    def timing_file(self) -> str:
        """Path to the frame-timing sidecar bound on open, or ``""``."""
        return self._timing_file

    def timing_summary(self) -> str:
        """Human-readable timing provenance for source cards and properties."""
        return Path(self._timing_file).name if self._timing_file else ""

    def timing_start_epoch(self) -> float | None:
        """Wall-clock UTC epoch of the first timed frame when recorded, else ``None``."""
        return self._timing_start_epoch

    def import_config(self) -> dict[str, Any]:
        """Persisted loader configuration for session save and restore."""
        return {k: v for k, v in self._config.items() if not str(k).startswith("_")}

    def exact_time_mapping(self) -> tuple[np.ndarray, np.ndarray] | None:
        """Return per-frame ``(master_time, source_time)`` evidence, if recorded."""
        if self._exact_master is None or self._exact_source is None:
            return None
        return self._exact_master, self._exact_source

    def _extract_frame_times(self, path: Path) -> None:
        """Build the presentation-timestamp table with the decoder's own code.

        Deliberately :class:`PyAVReader` rather than a second implementation.
        The pane decodes through that class, and the table it builds is what
        selects the frame on screen; a loader that derived its own table from
        the same file by different means would be a second authority on which
        frame is which — the exact split decoding in-process removed.
        Both are now literally the same code, so they cannot disagree.

        Costs one demux pass, no decode: 225 ms on a 716 MB, 13 844-frame file,
        which is why the result is cached in the video's cache entry.
        """
        from avialsync.engine.pyav_reader import PyAVReader

        try:
            with PyAVReader(path) as reader:
                self._frame_times = np.asarray(reader.frame_times, dtype=np.float64)
        except (SourceOpenError, OSError) as error:
            logger.warning("Failed to extract frame times for %s: %s", path, error)
            self._frame_times = None

        if self._frame_times is None or len(self._frame_times) == 0:
            logger.warning("Frame times empty or extraction failed for %s", path)

    def needs_conversion(self) -> bool:
        return False

    def prepare(self, progress_cb: Callable[[float], None]) -> Path:
        if self._path is None:
            raise SourceOpenError("Video source has not been opened.")
        return self._path

    def media_path(self) -> Path:
        if self._path is None:
            raise SourceOpenError("Video source has not been opened.")
        return self._path

    def start_time(self) -> float | None:
        return self._start_time

    def frame_times(self) -> np.ndarray | None:
        return self._frame_times

    def is_vfr(self) -> bool:
        """Return whether decoded frame timestamps have variable intervals."""
        return self._frame_rate_statistics()[0]

    def _frame_rate_statistics(self) -> tuple[bool, float, float, float]:
        if self._timing_stats_source is self._frame_times:
            return self._timing_stats
        stats = _interval_rate_statistics(self._frame_times, self._fps)
        self._timing_stats_source = self._frame_times
        self._timing_stats = stats
        return stats

    def _recorded_duration(self) -> float:
        """Return the span the frames actually cover, in master-time seconds."""
        if self._exact_master is None or len(self._exact_master) < 2:
            return self._duration
        return float(self._exact_master[-1] - self._exact_master[0])

    def _recorded_rate_statistics(self) -> tuple[bool, float, float, float]:
        """Return ``(is_vfr, measured, min, max)`` from whichever timing is authoritative."""
        if self._exact_master is None or len(self._exact_master) < 2:
            return self._frame_rate_statistics()
        return _interval_rate_statistics(self._exact_master, self._fps)

    def video_metadata(self) -> VideoMetadata:
        """Return timestamp-authoritative stream metadata for inspection and OSD.

        When the acquisition system recorded when each frame was exposed, the
        rate fields describe *that*, on the master timeline, and ``nominal_fps``
        keeps the container's claim beside it — which is what that field is for.
        Derived from the container's own presentation timestamps instead, a
        sidecar-timed camera read "CFR 30.000 · measured 30.000", because the
        container really is CFR: the readout could not show the very discrepancy
        the sidecar exists to correct.
        """
        is_vfr, measured, min_rate, max_rate = self._recorded_rate_statistics()
        return VideoMetadata(
            container=self._container,
            codec=self._codec,
            profile=self._profile,
            pixel_format=self._pix_fmt,
            width=self._width,
            height=self._height,
            nominal_fps=self._fps,
            measured_fps=measured,
            min_frame_rate=min_rate,
            max_frame_rate=max_rate,
            is_vfr=is_vfr,
            frame_count=self._frame_count,
            duration=self._recorded_duration(),
            start_time=self._start_time,
            file_size_bytes=self._file_size,
            dropped_frames=self._dropped_frames,
        )

    def time_bounds(self) -> tuple[float, float]:
        st = self._start_time or 0.0
        return (st, st + getattr(self, "_duration", 0.0))

    def fps(self) -> float:
        return self._fps

    def label(self) -> str:
        if self._path is None:
            return "Unknown"
        return self._path.name


def _interval_rate_statistics(
    times: np.ndarray | None, fallback_fps: float
) -> tuple[bool, float, float, float]:
    """Return ``(is_vfr, measured, min_rate, max_rate)`` excluding recording gaps.

    Joined multi-trial cameras and gapped streams carry unrecorded stretches
    exceeding ``GAP_FACTOR`` median periods where ``FrameGaps`` withholds the
    picture (D-009, D-217). Counting those empty stretches as frame exposures
    misreported steady cameras as ``0.01 fps`` VFR.
    """
    from avialsync.core.trials import GAP_FACTOR

    if times is None or len(times) < 2:
        return (False, fallback_fps, fallback_fps, fallback_fps)
    intervals = np.diff(times)
    intervals = intervals[intervals > 1e-9]
    if len(intervals) == 0:
        return (False, fallback_fps, fallback_fps, fallback_fps)
    median_interval = float(np.median(intervals))
    contiguous = intervals[intervals <= median_interval * GAP_FACTOR]
    if len(contiguous) > 0:
        intervals = contiguous
        median_interval = float(np.median(intervals))
    tolerance = max(2e-6, median_interval * 5e-3)
    is_vfr = bool(np.any(np.abs(intervals - median_interval) > tolerance))
    measured = float(len(intervals) / float(np.sum(intervals)))
    rates = 1.0 / intervals
    return (is_vfr, measured, float(np.min(rates)), float(np.max(rates)))
