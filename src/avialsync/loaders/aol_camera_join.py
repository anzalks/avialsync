"""One video per camera across an AOL experiment's trials, each on its own trial.

The camera PC saves each trial in a folder of its own, named by its own clock
when it armed -- never by the controller's trial name, and seconds apart from
it -- so a trial's cameras are found by *when* they recorded
(:func:`~avialsync.loaders.aol_trial_matching.match_cameras`): saved inside the
trial folder, named after it, started on its trigger by the camera clock, or
the only recording left between two that did. Recordings are looked for in the
trial folders, beside them, under the configured camera data folders, and in a
sibling tree that mirrors the controller's ``<date>/<experiment>`` (such as
``videos/<date>/<experiment>`` next to ``<date>``).

Each camera's per-trial recordings are joined trial after trial, each segment
starting at its trial's start on the session timeline (the controller's
trigger starts every camera) and trimmed to that trial's length (the camera's
stop is not triggered, so its last frames overrun the trial). Trials sit at
their ``STARTTIME`` (D-217), so the time between two trials is a gap in the
joined video too, where the pane shows no footage. A recording that did not
start on its trial's trigger is placed where its own clock puts it, and keeps
only the frames inside the trial.

The joined video is not copied. The cache holds a manifest naming each trial's
own file and the run of frames it contributes, with a per-frame timestamp
sidecar, and :class:`~avialsync.engine.segmented_media.SegmentedReader` plays
the files as one video. Each file's frames are counted from its own AVI index,
so preparing a camera reads no footage: a 17-trial camera takes under a second
instead of minutes. A recording whose index cannot vouch for every frame (a
container without one, an empty dropped-frame entry) is joined the old way, a
stream copy -- no re-encoding -- into the cache. Neither is ever written beside
a recording.
Each frame keeps the time its camera recorded for it, moved onto the
joined timeline. Joining needs intra-frame or reorder-free video (MJPEG, as
this rig writes): frames of a stream that reorders packets cannot be retimed
one by one, and that is refused rather than guessed.
"""

from __future__ import annotations

import hashlib
import json
import logging
import shutil
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from typing import Any

import numpy as np

from avialsync.core.cache import CacheManager, cache_dir_for, source_identity
from avialsync.core.errors import SourceOpenError
from avialsync.loaders.aol_trial_matching import CameraPairing, CameraRecording, first_frame_stamp
from avialsync.loaders.video_standard import VideoStandardLoader

logger = logging.getLogger(__name__)

#: Last path part of a joined camera's source id: ``<first segment video>/joined_trials``.
JOINED_NAME = "joined_trials"
# 8: monotonic per-segment counter rebasing + real segment end for gap preservation.
# 7: each file at its trial's start, gaps kept (D-217). 6: a manifest of the
# trial files, with their frame ticks, instead of a copy (D-216).
_JOIN_VERSION = 8
_VIDEO_NAME = "joined.mkv"
_MANIFEST_NAME = "joined.segments.json"
_STAMPS_NAME = "joined_timestamps.csv"
_TIMING_SUFFIX = "-relative times.txt"
_VIDEO_SUFFIXES = (".mp4", ".avi")


@dataclass(frozen=True)
class CameraSegment:
    """One trial's recording of one camera, placed on the joined timeline."""

    video: Path
    timing: Path
    start: float  # seconds on the session timeline where the trial's trigger falls
    length: float  # the trial's length; later frames are the camera's overrun
    offset: float = 0.0  # the camera's first frame after the trigger; 0 when on it

    def to_config(self) -> dict[str, Any]:
        return {
            "video": str(self.video),
            "timing": str(self.timing),
            "start": self.start,
            "length": self.length,
            "offset": self.offset,
        }

    @classmethod
    def from_config(cls, data: dict[str, Any]) -> CameraSegment:
        return cls(
            Path(data["video"]),
            Path(data["timing"]),
            float(data["start"]),
            float(data["length"]),
            float(data.get("offset", 0.0)),
        )


def _safe_is_dir(path: Path) -> bool:
    try:
        return path.is_dir()
    except OSError:
        return False


def _safe_is_file(path: Path) -> bool:
    try:
        return path.is_file()
    except OSError:
        return False


def _cameras_in(folder: Path) -> dict[str, tuple[Path, Path]]:
    """``camera -> (video, timing file)`` for the camera recordings in *folder*."""
    from avialsync.loaders.camera_timing import discover_camera_timing_file

    found: dict[str, tuple[Path, Path]] = {}
    try:
        children = sorted(folder.iterdir())
    except OSError:
        return found
    seen_stems: set[str] = set()
    for timing in children:
        if not timing.name.endswith(_TIMING_SUFFIX) or not _safe_is_file(timing):
            continue
        camera = timing.name[: -len(_TIMING_SUFFIX)]
        for suffix in _VIDEO_SUFFIXES:  # MP4 first, as the AOL session prefers it
            for candidate in (folder / f"{camera}{suffix}", folder / f"{camera}{suffix.upper()}"):
                if _safe_is_file(candidate):
                    found[camera] = (candidate, timing)
                    seen_stems.add(camera.casefold())
                    break
            if camera in found:
                break
    video_candidates = sorted(
        (
            child
            for child in children
            if _safe_is_file(child)
            and not child.name.startswith(".")
            and child.suffix.lower() in _VIDEO_SUFFIXES
        ),
        key=lambda item: (item.stem.casefold(), item.suffix.lower() != ".mp4"),
    )
    for video in video_candidates:
        key = video.stem.casefold()
        if key in seen_stems:
            continue
        discovered = discover_camera_timing_file(video)
        if discovered is not None and discovered.path.parent == folder:
            found[video.stem] = (video, discovered.path)
            seen_stems.add(key)
    return found


def camera_files(folder: Path) -> dict[str, tuple[Path, Path]]:
    """``camera -> (video, timing file)`` for one recording folder."""
    return _cameras_in(folder)


def is_camera_folder(folder: Path) -> bool:
    """Whether *folder* holds one recording's camera videos and their frame times."""
    return _safe_is_dir(folder) and bool(_cameras_in(folder))


def camera_folders_in(folder: Path) -> list[Path]:
    """The camera recordings directly inside *folder* (an experiment's, on the camera PC)."""
    try:
        return sorted(child for child in folder.iterdir() if is_camera_folder(child))
    except OSError:
        return []


#: Camera data folders to search besides the trial folders themselves, and how
#: far apart a camera and a trial may start and still be matched. Set by the
#: window from the user's settings before a scan starts: the scanner runs on a
#: worker and has no settings of its own to read.
_CAMERA_ROOTS: tuple[Path, ...] = ()
_TRIAL_ROOTS: tuple[Path, ...] = ()
_MATCH_TOLERANCE_S = 10.0


def configure_camera_roots(
    roots: Sequence[Path],
    tolerance_s: float | None = None,
    trial_roots: Sequence[Path] | None = None,
) -> None:
    """Set the camera (and microscope) data folders later scans search (empty: none)."""
    global _CAMERA_ROOTS, _MATCH_TOLERANCE_S, _TRIAL_ROOTS
    _CAMERA_ROOTS = tuple(Path(root) for root in roots if str(root).strip())
    if tolerance_s is not None:
        _MATCH_TOLERANCE_S = float(tolerance_s)
    if trial_roots is not None:
        _TRIAL_ROOTS = tuple(Path(root) for root in trial_roots if str(root).strip())


def trial_roots() -> tuple[Path, ...]:
    """The configured microscope saved-data folders."""
    return _TRIAL_ROOTS


def camera_roots() -> tuple[Path, ...]:
    """The configured camera data folders."""
    return _CAMERA_ROOTS


def match_tolerance() -> float:
    """The configured camera-to-trial start tolerance, in seconds."""
    return _MATCH_TOLERANCE_S


def _mirrors(experiment: Path, roots: Sequence[Path]) -> list[Path]:
    """Folders that may hold *experiment*'s camera recordings, on the camera PC's tree.

    Under each camera data root: ``<date>/<experiment>``, ``<date>`` and the
    root. Beside the controller's own tree: any sibling of the date folder
    that mirrors ``<date>/<experiment>`` (a ``videos`` folder next to it).
    """
    date = experiment.parent
    places = [experiment]
    for root in roots:
        places += [root / date.name / experiment.name, root / date.name, root]
    try:
        siblings = sorted(child for child in date.parent.iterdir() if _safe_is_dir(child))
    except OSError:
        siblings = []
    places += [sibling / date.name / experiment.name for sibling in siblings if sibling != date]
    return places


def recording(folder: Path) -> CameraRecording | None:
    """*folder*'s cameras as one recording, started at their median first-frame stamp."""
    cameras = _cameras_in(folder)
    if not cameras:
        return None
    stamps = sorted(
        stamp for _video, timing in cameras.values() if (stamp := first_frame_stamp(timing))
    )
    return CameraRecording(folder, stamps[len(stamps) // 2] if stamps else 0.0)


def find_recordings(trial_folders: Sequence[Path], roots: Sequence[Path]) -> list[CameraRecording]:
    """Every camera recording that could belong to these trials, each folder once."""
    folders: dict[Path, None] = {}
    for trial in trial_folders:
        if is_camera_folder(trial):
            folders[trial] = None
    for experiment in dict.fromkeys(trial.parent for trial in trial_folders):
        for place in _mirrors(experiment, roots):
            if _safe_is_dir(place):
                folders.update(dict.fromkeys(camera_folders_in(place)))
    return [found for folder in folders if (found := recording(folder)) is not None]


def recording_length(folder: Path) -> float:
    """How long a recording ran: its longest camera's last frame plus one frame period."""
    lengths = [0.0]
    for _video, timing in _cameras_in(folder).values():
        try:
            times = _timing_rows(timing)[1]
        except (OSError, SourceOpenError):
            continue
        lengths.append(float(times[-1] + np.median(np.diff(times))))
    return max(lengths)


def _recorded_span(timing: Path) -> float | None:
    """Seconds from a recording's first frame to its last."""
    try:
        return float(_timing_rows(timing)[1][-1])
    except (OSError, SourceOpenError):
        return None


def camera_segments(
    pairs: Sequence[CameraPairing],
    starts: Mapping[Path, float],
    lengths: Mapping[Path, float],
) -> tuple[dict[str, list[CameraSegment]], list[str]]:
    """Each camera's per-trial segments, and the recordings that fall outside their trial.

    A recording placed by its own clock may have stopped before its trial
    began, or started after it ended; it then contributes no frames, and is
    named rather than joined as an empty segment.
    """
    joined: dict[str, list[CameraSegment]] = {}
    notes: list[str] = []
    for pair in pairs:
        folder, trial = pair.camera.folder, pair.trial.folder
        cameras = _cameras_in(folder)
        if not cameras or trial not in starts:
            continue
        length = lengths[trial]
        spans = {cam: _recorded_span(timing) for cam, (_video, timing) in cameras.items()}
        known_spans = [s for s in spans.values() if s is not None]
        outside = pair.offset >= length or (
            pair.offset < 0.0 and bool(known_spans) and pair.offset + max(known_spans) < 0.0
        )
        if outside:
            notes.append(
                f"{folder.name}'s cameras recorded outside trial {trial.name} "
                f"({pair.offset:+.1f} s from its trigger); none of their frames are shown."
            )
            continue
        for camera, (video, timing) in cameras.items():
            cam_span = spans.get(camera)
            if pair.offset < 0.0 and cam_span is not None and pair.offset + cam_span < 0.0:
                continue
            joined.setdefault(camera, []).append(
                CameraSegment(video, timing, starts[trial], length, pair.offset)
            )
    return joined, notes


def joined_source_id(segments: Sequence[CameraSegment]) -> Path:
    """The source id of a joined camera: a name inside its first recording."""
    return segments[0].video / JOINED_NAME


def joined_timing_summary(segments: Sequence[Mapping[str, Any]]) -> str:
    """Summarize per-trial camera timing files across a joined camera's segments."""
    names = [
        Path(str(seg["timing"])).name
        for seg in segments
        if isinstance(seg, Mapping) and seg.get("timing")
    ]
    if not names:
        return ""
    unique = list(dict.fromkeys(names))
    count = len(names)
    head = unique[0] if len(unique) == 1 else f"{unique[0]} (+{len(unique) - 1} more)"
    trial_word = "trial" if count == 1 else "trials"
    return f"{head} ({count} {trial_word} joined)"


def _timing_rows(path: Path) -> tuple[np.ndarray, np.ndarray]:
    """``(frame counters, seconds since the first frame)`` from a camera timing file."""
    from avialsync.loaders.camera_timing import read_camera_frame_timing

    parsed = read_camera_frame_timing(path, explicit=True)
    if parsed is not None:
        return (
            np.asarray(parsed.frame_numbers, dtype=np.float64),
            np.asarray(parsed.times_s, dtype=np.float64),
        )
    counters: list[float] = []
    seconds: list[float] = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        fields = line.split()
        if len(fields) < 2:
            continue
        try:
            counters.append(float(fields[0]))
            seconds.append(float(fields[1]) / 1000.0)
        except ValueError:
            continue
    if len(seconds) < 2:
        raise SourceOpenError(f"{path.name} holds no usable frame times.")
    times = np.asarray(seconds, dtype=np.float64)
    return np.asarray(counters, dtype=np.float64), times - times[0]


def _rebased_segment_counters(
    counters: np.ndarray, first: int, keep: int, counter_base: int
) -> tuple[np.ndarray, int]:
    """Keep intra-trial exposure drops while advancing cleanly by +1 across trials."""
    raw = np.round(counters[first:keep]).astype(np.int64)
    if len(raw) == 0:
        return raw, counter_base
    if len(raw) > 1 and bool(np.all(np.diff(raw) > 0)):
        local = raw - int(raw[0]) + 1
    else:
        local = np.arange(1, len(raw) + 1, dtype=np.int64)
    shifted = local + counter_base
    return shifted, int(shifted[-1])


class _JoinCache(CacheManager):
    """A cache entry keyed on the first recording and on every segment it joins."""

    def __init__(self, segments: Sequence[CameraSegment]) -> None:
        listing = []
        for segment in segments:
            try:
                stat = segment.video.stat()
                timing_mtime = segment.timing.stat().st_mtime_ns
            except OSError as error:
                raise SourceOpenError(
                    f"Cannot read joined camera segment {segment.video.name}: {error}"
                ) from error
            listing.append(
                {
                    **segment.to_config(),
                    "size": stat.st_size,
                    "mtime": stat.st_mtime_ns,
                    "timing_mtime": timing_mtime,
                }
            )
        super().__init__(loader_version=_JOIN_VERSION, cache_config={"segments": listing})
        self._digest = json.dumps(listing, sort_keys=True)
        self._count = len(segments)

    def get_cache_dir(self, source_path: Path) -> Path:
        # A stable digest: the built-in hash() changes between runs.
        digest = hashlib.sha1(self._digest.encode("utf-8")).hexdigest()[:12]
        tag = f"{source_identity(source_path)}#joined{self._count}-{digest}"
        return cache_dir_for(tag, self._root)


def _join(
    segments: Sequence[CameraSegment],
    video_out: Path,
    stamps_out: Path,
    progress: Callable[[float], None],
) -> None:
    """Stream-copy every segment's frames onto the joined timeline."""
    import av

    rows: list[str] = []
    counter_base = 0
    prev_out_pts: int | None = None
    # Packet times are written in milliseconds.
    time_base = Fraction(1, 1000)
    output = None
    stream = None
    try:
        for number, segment in enumerate(segments):
            counters, times = _timing_rows(segment.timing)
            # Where each frame falls in its trial; only those inside it are kept.
            placed = segment.offset + times
            first = int(np.searchsorted(placed, 0.0, side="left"))
            keep = int(np.searchsorted(placed, segment.length, side="left"))
            if first >= keep:
                progress((number + 1) / len(segments))
                continue
            seg_counters: list[int] = []
            with av.open(str(segment.video)) as source:
                source_stream = source.streams.video[0]
                frame = 0
                last_pts: int | None = None
                kept_instants: list[int] = []
                for packet in source.demux(source_stream):
                    if packet.size == 0 or packet.pts is None:
                        continue
                    if last_pts is not None and packet.pts <= last_pts:
                        raise SourceOpenError(
                            f"{segment.video.name} reorders its frames; only intra-frame "
                            "camera video (such as MJPEG) can be joined."
                        )
                    last_pts = packet.pts
                    if frame >= keep:
                        break
                    if frame >= first:
                        if output is None:
                            output = av.open(str(video_out), mode="w", format="matroska")
                            stream = output.add_stream_from_template(source_stream)
                            stream.time_base = time_base
                        assert stream is not None
                        instant = segment.start + float(placed[frame])
                        pts_ms = round(instant * 1000)
                        if prev_out_pts is not None and pts_ms <= prev_out_pts:
                            pts_ms = prev_out_pts + 1
                        prev_out_pts = pts_ms
                        packet.stream = stream
                        packet.pts = packet.dts = pts_ms
                        packet.time_base = time_base
                        output.mux(packet)
                        kept_instants.append(round(instant * 1e9))
                    frame += 1
            actual_keep = min(keep, first + len(kept_instants))
            shifted, counter_base = _rebased_segment_counters(
                counters, first, actual_keep, counter_base
            )
            seg_counters = [int(c) for c in shifted]
            for cnt, ns in zip(seg_counters, kept_instants, strict=True):
                rows.append(f"{cnt},{ns}")
            progress((number + 1) / len(segments))
    finally:
        if output is not None:
            output.close()
    if output is None or not rows:
        raise SourceOpenError("None of this camera's recordings fall inside their trials.")
    stamps_out.write_text("\n".join(rows) + "\n", encoding="utf-8")


def _indexed_frames(video: Path) -> tuple[np.ndarray, Fraction] | None:
    """The frame ticks and time base *video*'s own index vouches for, or ``None``.

    The same conditions the reader's index fast path uses
    (:meth:`PyAVReader._index_table`): an MJPEG AVI whose index has one
    non-empty entry per declared frame. Its frames are then numbered exactly as
    :func:`_join` numbers them, by their order among non-empty packets.
    """
    import av

    try:
        with av.open(str(video)) as container:
            if (container.format.name or "").split(",")[0] != "avi":
                return None
            stream = container.streams.video[0]
            if (stream.codec_context.name or "") != "mjpeg":
                return None
            entries = stream.index_entries
            sizes = np.fromiter((entry.size for entry in entries), dtype=np.int64)
            ticks = np.fromiter((entry.timestamp for entry in entries), dtype=np.int64)
            declared = int(stream.frames or 0)
            time_base = stream.time_base
    except (av.FFmpegError, OSError, IndexError, AttributeError):
        return None
    if time_base is None or not len(sizes) or len(sizes) != declared or int(sizes.min()) <= 0:
        return None
    if bool(np.any(np.diff(ticks) <= 0)):
        return None
    return ticks, Fraction(time_base.numerator, time_base.denominator)


def _manifest(
    segments: Sequence[CameraSegment],
    manifest_out: Path,
    stamps_out: Path,
    progress: Callable[[float], None],
) -> bool:
    """Write the manifest and sidecar for *segments*; ``False`` if any needs the copy.

    Keeps exactly the frames and rows :func:`_join` keeps, without reading a
    frame: the counts come from each file's index.
    """
    from avialsync.engine.segmented_media import Segment, write_manifest

    rows: list[str] = []
    kept: list[Segment] = []
    kept_ticks: list[np.ndarray] = []
    shared_base: Fraction | None = None
    counter_base = 0
    for number, segment in enumerate(segments):
        counters, times = _timing_rows(segment.timing)
        placed = segment.offset + times
        first = int(np.searchsorted(placed, 0.0, side="left"))
        keep = int(np.searchsorted(placed, segment.length, side="left"))
        if first >= keep:
            progress((number + 1) / len(segments))
            continue
        indexed = _indexed_frames(segment.video)
        if indexed is None:
            return False
        ticks, time_base = indexed
        if shared_base is not None and time_base != shared_base:
            return False  # one joined timeline needs one time base
        shared_base = time_base
        keep = min(keep, len(ticks), len(placed))
        if first >= keep:
            progress((number + 1) / len(segments))
            continue
        start = segment.start + float(placed[first])
        end = segment.start + float(placed[keep - 1])
        kept.append(Segment(str(segment.video.resolve()), first, keep, start, end))
        kept_ticks.append(ticks[first:keep])
        shifted, counter_base = _rebased_segment_counters(counters, first, keep, counter_base)
        for idx, frame in enumerate(range(first, keep)):
            instant = segment.start + float(placed[frame])
            rows.append(f"{int(shifted[idx])},{round(instant * 1e9)}")
        progress((number + 1) / len(segments))
    if not kept:
        return False
    write_manifest(manifest_out, kept, kept_ticks, shared_base)
    stamps_out.write_text("\n".join(rows) + "\n", encoding="utf-8")
    return True


def _first_instant(stamps: Path) -> float:
    """The joined timeline's time of the first joined frame, from its sidecar."""
    with stamps.open(encoding="utf-8") as handle:
        first = handle.readline().strip()
    if not first:
        raise SourceOpenError("None of this camera's recordings fall inside their trials.")
    return int(first.split(",")[1]) / 1e9


class AOLJoinedCameraSource(VideoStandardLoader):
    """One camera's trials as a single video, joined in the per-user cache."""

    def __init__(self) -> None:
        super().__init__()
        self._segments: list[CameraSegment] = []
        self._source_id: Path | None = None
        self._joined: Path | None = None
        self._join_config: dict[str, Any] = {}

    @classmethod
    def display_name(cls) -> str:
        return "Video (Joined Trials)"

    @classmethod
    def can_open(cls, path: Path) -> float:
        """Claim only the joined-camera name inside an existing recording."""
        return 1.0 if path.name == JOINED_NAME and _safe_is_file(path.parent) else 0.0

    def open(self, path: Path, config: dict[str, Any]) -> None:
        segments = [CameraSegment.from_config(dict(item)) for item in config.get("segments", ())]
        if not segments:
            raise SourceOpenError("A joined camera needs its trial segments.")
        self._segments, self._source_id, self._config = segments, path, dict(config)
        self._join_config = dict(config)

    def needs_conversion(self) -> bool:
        return True

    def prepare_is_atomic(self) -> bool:
        """The join writes one file and its timestamps before publishing either."""
        return True

    def prepare(self, progress_cb: Callable[[float], None]) -> Path:
        if self._source_id is None:
            raise SourceOpenError("Joined camera source has not been opened.")
        first = self._segments[0].video
        cache = _JoinCache(self._segments)
        entry = cache.get_cache_dir(first)
        built = (entry / _MANIFEST_NAME).is_file() or (entry / _VIDEO_NAME).is_file()
        if not (cache.is_cache_valid(first) and built):
            self._build(cache, progress_cb, copy=False)
        # A manifest's frames and the sidecar's rows are written from the same
        # kept ranges, so they cannot disagree; the copy is used only when an
        # index could not vouch for its file (``_manifest``).
        joined = self._open_joined(entry)
        self._joined = joined
        progress_cb(1.0)
        return joined

    def _build(
        self, cache: _JoinCache, progress_cb: Callable[[float], None], *, copy: bool
    ) -> None:
        first = self._segments[0].video
        staging = cache.get_temp_cache_dir(first)
        try:
            listed = not copy and _manifest(
                self._segments, staging / _MANIFEST_NAME, staging / _STAMPS_NAME, progress_cb
            )
            if not listed:
                (staging / _MANIFEST_NAME).unlink(missing_ok=True)
                _join(self._segments, staging / _VIDEO_NAME, staging / _STAMPS_NAME, progress_cb)
            cache.commit_cache(first, staging)
        except BaseException:
            # Our own staging directory under the cache root, never the recording.
            shutil.rmtree(staging, ignore_errors=True)
            raise

    def _open_joined(self, entry: Path) -> Path:
        manifest = entry / _MANIFEST_NAME
        joined = manifest if manifest.is_file() else entry / _VIDEO_NAME
        config = {
            key: value for key, value in self._config.items() if key not in ("segments", "fps")
        }
        # The sidecar is rebased to its first frame, which is not the
        # timeline's zero when early trials have no camera recording, or the
        # first recording did not start on its trigger: its own stamp says.
        start = _first_instant(entry / _STAMPS_NAME)
        config.update(
            {
                "frame_timestamps": str(entry / _STAMPS_NAME),
                "frame_timestamps_unit": "ns",
                "start_time": start,
            }
        )
        super().open(joined, config)
        self._timing_file = ""
        self._timing_start_epoch = None
        mapping = self.exact_time_mapping()
        if mapping is not None and len(mapping[0]) > 1:
            # The container's declared rate is not the camera's: the camera's
            # own recorded frame times say what it really ran at.
            self._fps = 1.0 / float(np.median(np.diff(mapping[0])))
        return joined

    def import_config(self) -> dict[str, Any]:
        """Persist joined-trial ``segments`` rather than the internal cache sidecar."""
        return {k: v for k, v in self._join_config.items() if not str(k).startswith("_")}

    def timing_summary(self) -> str:
        """Describe the per-trial camera timing files joined into this stream."""
        return joined_timing_summary([seg.to_config() for seg in self._segments])

    def media_path(self) -> Path:
        if self._joined is None:
            raise SourceOpenError("Joined camera has not been prepared.")
        return self._joined
