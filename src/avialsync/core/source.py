"""Source plugin abstract base classes."""

import re
from abc import ABC, abstractmethod
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

from avialsync.core.calibration import CameraModel, ImageCorrection
from avialsync.core.messages import Message
from avialsync.core.pose import PoseSchema
from avialsync.core.rotary_motion import PeriodicRotaryMotion
from avialsync.core.settings_schema import Setting
from avialsync.core.trials import FrameGaps
from avialsync.core.wheel import WheelGeometry

#: The plugin API this application implements (D-220). A plugin declares the
#: version it was written against as ``api_version``; the registry refuses one
#: written for another, with the reason in Help → Diagnostics, rather than let
#: it fail halfway through a scan.
PLUGIN_API_VERSION = 2


@dataclass
class ChannelInfo:
    """Metadata for a single data channel."""

    name: str
    unit: str
    dtype: str
    rate_hz: float | None  # None indicates irregular sampling
    shown: bool = True  # Initial plot visibility; the reader and cache remain available.
    description: str = ""  # Additional channel-specific context for the inspector.
    #: This channel is a trigger line: one of ``frame_strobe``, ``frame_trigger``,
    #: ``sync_train`` or ``sparse_events`` (`core.triggers.TriggerKind`). Empty
    #: means an ordinary trace, which alignment still offers as sparse events.
    #: The sync wizard starts from this kind; the user still accepts the fit.
    trigger: str = ""
    #: The source a trigger line is evidence about, e.g. the camera file a strobe
    #: came from, when the recording says so. Matched against loaded video paths.
    trigger_for: str = ""


#: Unit spellings formats use for "no unit", shown as nothing at all.
_UNITLESS = {"", "dimensionless", "none", "1", "a.u.", "au", "n/a", "n.a.", "na"}
#: ASCII stand-ins for the micro sign, and the SI names NWB spells out in full,
#: written the way a reader expects.
_MICRO = {
    "uv": "µV",
    "um": "µm",
    "us": "µs",
    "ua": "µA",
    "us/cm": "µS/cm",
    "volts": "V",
    "volt": "V",
    "amperes": "A",
    "ampere": "A",
    "meters": "m",
    "meter": "m",
    "seconds": "s",
    "second": "s",
}


def display_unit(unit: str) -> str:
    """One spelling for a loader's declared unit, so every source reads alike.

    ``uV`` from neo and ``µV`` from another format are the same unit; a
    "dimensionless" quantity has no unit to show. Anything else is kept as the
    file wrote it.
    """
    text = unit.strip()
    if text.lower() in _UNITLESS:
        return ""
    return _MICRO.get(text.lower(), text)


def container_of(path: Path) -> Path | None:
    """Return the existing file *path* names an object inside of, or ``None``.

    A source is named by its path, and one file can hold several sources: an
    NWB file holds its time series and its imaging, and the imaging is named
    ``session.nwb/acquisition/TwoPhotonSeries`` so the two are told apart.
    Such a path does not exist on disk, but an existing file or the
    outermost marked Zarr group can contain it. Ordinary directories do not
    count as containers for a recording that has gone missing.
    """
    store: Path | None = None
    for parent in path.parents:
        if parent.exists():
            if parent.is_file():
                return parent
            # A Zarr store is a directory that behaves as one recording.
            # Groups inside it also have Zarr markers, so keep the outermost.
            if (parent / "zarr.json").is_file() or (parent / ".zgroup").is_file():
                store = parent
    return store


def source_exists(path: Path) -> bool:
    """Whether the source *path* names is there: a file, a folder, or an object in a file."""
    return path.exists() or container_of(path) is not None


def source_display_name(path: Path | str, *, with_qualifier: bool = True) -> str:
    """Return a human-readable source name, unwrapping virtual joined-stream suffixes."""
    target = Path(path)
    if target.name in ("joined_trials", "joined_parts") and target.parent.name:
        if not with_qualifier:
            return target.parent.name
        return f"{target.parent.name} ({target.name.replace('_', ' ')})"
    return target.name


def source_size_bytes(path: Path | str | None) -> int:
    """Return on-disk bytes for a file, directory store, or enclosed object.

    Remote URLs and missing paths return ``0``. Directory stores (such as
    ``.zarr`` folders) sum their regular files while counting hard links once.
    """
    if path is None:
        return 0
    raw = str(path)
    if "://" in raw:
        return 0
    target = Path(raw)
    if not target.exists():
        container = container_of(target)
        if container is None:
            return 0
        target = container
    if target.name.endswith(".nwb-link"):
        return 0
    if target.is_file():
        return int(target.stat().st_size)
    from avialsync.core.cache_store import _tree_size

    return _tree_size(target)


@dataclass(frozen=True, slots=True)
class VideoMetadata:
    """Format-neutral video metadata exposed by every video source.

    Timestamp-derived rate fields are authoritative when present.  The nominal
    rate remains visible because containers commonly declare a CFR rate even
    when their presentation timestamps prove that the media is VFR.
    """

    container: str = ""
    codec: str = "unknown"
    profile: str = ""
    pixel_format: str = ""
    width: int = 0
    height: int = 0
    nominal_fps: float = 0.0
    measured_fps: float = 0.0
    min_frame_rate: float = 0.0
    max_frame_rate: float = 0.0
    is_vfr: bool = False
    frame_count: int | None = None
    duration: float = 0.0
    start_time: float | None = None
    file_size_bytes: int = 0

    #: Exposures the camera took but did not store, when it recorded a frame
    #: counter to prove it. This is genuinely missing data, but it is *not* a
    #: gap: every frame that was kept still lands at the instant it was exposed,
    #: so nothing is misaligned and no stretch of the timeline is uncovered.
    #: What is lost is temporal resolution, which no gap marker describes —
    #: one-frame drops sit far below the pyramid's 10x-median gap threshold and
    #: marking 9 073 of them would bury the trace rather than inform it.
    dropped_frames: int = 0


#: Where to break a class name into words: after a lower-case run, and before
#: the last capital of a capital run that starts a new word.  The second case is
#: what keeps an acronym together — ``AOLSession`` is "AOL Session", not "AOL
#: Session" spelt "AOLSession" nor "A O L Session".
_NAME_WORD_BOUNDARY = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")


def default_display_name(cls: type) -> str:
    """Derive a readable format name from a class name.

    ``AOLEksLoader`` becomes "AOL Eks", ``CSVLoader`` becomes "CSV",
    ``VideoStandardLoader`` becomes "Video Standard". Only a fallback: a
    format that cares how it is listed overrides ``display_name``.

    A plugin that does not override this is listed by whatever comes out, so the
    acronym case is not cosmetic. The previous rule split only after a
    lower-case letter, which never broke a capital run: ``AOLSession`` came back
    as "AOLSession" — the very example this docstring claimed to handle.
    """
    name = cls.__name__
    for suffix in ("Loader", "Source"):
        if name.endswith(suffix) and name != suffix:
            name = name[: -len(suffix)]
    return _NAME_WORD_BOUNDARY.sub(" ", name) or cls.__name__


class _Nameable:
    """Naming hooks shared by every source contract.

    The import dialog once held a table mapping loader class names to labels,
    which meant adding a format meant editing the UI, and third-party plugins
    were listed by bare class name because they were not in the table. A format
    names itself instead.

    **Convention: name the kind of data, never the rig.** ``"Video"``,
    ``"IMU / Motion Data"``, ``"TTL Events"`` — a camera is a camera whichever
    system recorded it, and an IMU stream is the same shape of data wherever it
    came from. Which rig an item belongs to is the session's business and
    already sits in its :attr:`SessionItem.label`; repeating it here produced
    "Open Ephys Video" for something that is simply a video.

    One reader commonly serves several kinds — every stream of an acquisition
    recording goes through the same one — so a reader offers each kind it can be
    meant as, via :meth:`display_aliases`, and a session picks between them with
    :attr:`SessionItem.kind`. Without that an 18-channel IMU was typed
    "Electrophysiology Data" purely because neo is what reads it.

    Names must be unique across all registered plugins, aliases included: the
    import dialog is a picker, and two identical entries cannot be told apart.
    """

    @classmethod
    def display_name(cls) -> str:
        """Return the human-readable name for this format."""
        return default_display_name(cls)

    @classmethod
    def display_aliases(cls) -> list[str]:
        """Return extra labels this loader should also be offered under.

        For a general-purpose format that users think of by *purpose* rather
        than by encoding — a CSV that is a TTL log, a trigger list, or a plain
        trace. Each alias appears as its own choice, all resolving here.
        """
        return []

    #: The plugin API this class was written against (:data:`PLUGIN_API_VERSION`).
    api_version: int = PLUGIN_API_VERSION

    @classmethod
    def plugin_id(cls) -> str:
        """Stable identifier: the prefix its settings are stored under.

        Defaults to the lower-cased class name. Several classes of one plugin
        may share an id, and then share its settings.
        """
        return cls.__name__.lower()

    @classmethod
    def settings(cls) -> tuple[Setting, ...]:
        """Preferences this plugin needs: folders, tolerances, choices.

        Keys are the plugin's own (``"data_folder"``); the application stores
        them under ``plugins/<plugin_id>/`` and shows them in Preferences, one
        tab per plugin, grouped under :meth:`display_name`. Values reach the
        plugin through :meth:`configure`.
        """
        return ()

    @classmethod
    def configure(cls, values: dict[str, Any]) -> None:
        """Receive the current values of :meth:`settings`, keyed by the plugin's keys.

        Called before every drop scan and whenever a value changes, on the UI
        thread; store what the scan will need. The default ignores them.
        """


@dataclass(frozen=True)
class SessionItem:
    """One file a session contributes, with the loader and config it needs.

    ``loader`` may be ``None`` to let the registry resolve it by capability,
    which is what a session should do for ordinary media it does not own the
    format of.
    """

    path: Path
    loader: type["TimeSeriesSource | VideoSource | ImagingSource"] | None = None
    config: dict[str, Any] = field(default_factory=dict)

    #: What to call this item in the import dialog, when its filename is not
    #: enough. A session already knows what each piece *is* — how many channels,
    #: at what rate — while the dialog can only re-derive a name from the path,
    #: and four streams of one recording all read as their directory names with
    #: nothing to say which is the 30 kHz one. Empty means "use the filename".
    #:
    #: Deliberately not part of ``config``: config is hashed into the
    #: cache key, so wording a label better would invalidate every cache built
    #: with the old one — several gigabytes rebuilt to reword a table cell.
    label: str = ""

    #: What kind of data this is, in the user's terms — "Video", "IMU / Motion
    #: Data", "TTL Events". One loader commonly reads several kinds: every
    #: stream of an acquisition recording goes through the same reader, so an
    #: 18-channel IMU was typed "Electrophysiology Data" purely because neo is
    #: what reads it. The kind must match one of the loader's own
    #: :meth:`~_Nameable.display_name` or :meth:`~_Nameable.display_aliases`
    #: labels, since it selects among them; empty means the loader's own name.
    kind: str = ""

    #: Name of the shared Data Streams lane this item's coverage belongs in.
    #: Items naming the same group draw as one span rather than one lane each.
    #:
    #: For the case where several files are one recording seen from one angle:
    #: a rig that extracts pose and per-ROI metrics from three cameras emits
    #: seven derived files that all start and end with the same video, so seven
    #: identical lanes crowd out the sources whose coverage actually differs.
    #: Only a session knows which of its items share a span that way — nothing
    #: about the files themselves says so. Empty means the item gets its own
    #: lane, which is right for anything with a span of its own.
    #:
    #: Not part of ``config``, for the same reason :attr:`label` is not: config
    #: is hashed into the cache key, so renaming a lane would rebuild
    #: every pyramid underneath it.
    coverage_group: str = ""

    #: Unix epoch of this item's own t=0 -- the instant its timestamps count
    #: from. ``None`` means the item makes no claim and keeps its own zero.
    #:
    #: This is the one thing a session has to say for its files to land on a
    #: shared clock, and it is one number rather than a placement per item
    #: because placement is derived: ``session_zero - source_epoch``
    #: (`core/session_time.py`). A camera whose container counts from its first
    #: frame declares that frame's absolute instant; a log written as seconds
    #: since midnight declares midnight; a file already in Unix time declares
    #: ``0.0``. Each is a fact about the file, which is why a loader can answer
    #: it and the application cannot.
    #:
    #: Not part of ``config``, for the same reason :attr:`label` is not: config
    #: is hashed into the cache key, and a source's placement must not
    #: be able to invalidate the samples underneath it. Re-placing a recording
    #: is a mapping change and must stay one.
    source_epoch: float | None = None


@dataclass(frozen=True)
class RotaryHint:
    """A wheel the session knows is there, and the channel that turns it.

    A presentation hint like :attr:`SessionLayout.skeleton`: it pre-fills the
    Add Wheel dialog and is never applied on its own. The rig's semantics --
    which channel is the cumulative angle, how many bars the wheel has -- belong
    to the plugin that knows the rig, not to UI code guessing from channel names.

    ``source`` is the item carrying ``channel``; ``bar_count``, ``radius`` and
    ``units`` are 0 / 0.0 / "" when the session does not say. A plugin may
    also offer a calibrated transfer and direction. They are a proposal for
    the Props workflow unless the plugin sets ``motion_default``: then it is
    the rig's own model, applied when a wheel on ``channel`` is placed, as its
    own undo step, and named by ``motion_source`` wherever the wheel is shown.
    """

    channel: str
    source: Path | None = None
    bar_count: int = 0
    radius: float = 0.0
    units: str = ""
    motion_model: PeriodicRotaryMotion | None = None
    motion_sign: float = 1.0
    motion_default: bool = False
    motion_source: str = ""
    #: The rig's own calibrated wheel, when it has one: geometry in the
    #: calibration's world frame with ``zero`` at turn 0 of ``motion_model``'s
    #: absolute angle, so bars are drawn at that model's angle with no clicks.
    geometry: WheelGeometry | None = None
    geometry_source: str = ""


@dataclass(frozen=True)
class CameraCorrectionHint:
    """A rig's image correction for one camera, and the native camera it fits.

    Applied to a loaded calibration's camera of the same name only when that
    camera's intrinsics, distortion and pose are the native ones here: a
    correction fitted on one calibration means nothing on another.
    """

    camera: CameraModel
    correction: ImageCorrection


@dataclass(frozen=True)
class SessionLayout:
    """What a recording folder contains, plus the settings that span it.

    Session-wide settings are fields rather than another entry in ``items``.
    They were once smuggled through the item list as a fake ``Path`` row, which
    every consumer then had to recognise and strip; anything that forgot leaked
    a non-existent file into the import dialog.
    """

    items: list[SessionItem] = field(default_factory=list)

    #: UTC epoch that session-relative timestamps are measured from. ``0.0``
    #: means the session declares no absolute anchor and times stay relative.
    #:
    #: Distinct from :attr:`session_epoch`, and the two are commonly different:
    #: an AOL recording measures its logs from midnight while its master zero
    #: is the instant the cameras started, nine hours later.
    anchor_epoch: float = 0.0

    #: Unix epoch this session wants master-clock zero to be. ``0.0`` leaves it
    #: to be derived from whichever source declares one first.
    #:
    #: Declared by the session because only the session sees every item at
    #: once. Derivation is order-dependent -- probes finish concurrently -- so
    #: without this the timeline's origin would depend on which file happened
    #: to load fastest, and two opens of one folder could number their
    #: timestamps differently.
    session_epoch: float = 0.0

    #: Nominal camera rate shared by the session's video and frame-indexed
    #: sources. ``0.0`` means unknown; sources then resolve their own.
    camera_fps: float = 0.0

    #: Body-part pairs to draw as a skeleton over pose data, if any.
    skeleton: list[tuple[str, str]] | None = None

    #: A running wheel and the encoder channel that turns it, if the rig has one.
    rotary: RotaryHint | None = None

    #: Image corrections the rig's cameras need on top of their calibration.
    camera_corrections: tuple[CameraCorrectionHint, ...] = ()

    #: Named stretches of the recording -- an experiment's trials -- as
    #: ``(start, end, label)`` in Unix-epoch seconds. Shown as a lane in Data
    #: Streams and as boundaries on the plots, so the structure the acquisition
    #: imposed stays visible after its pieces are joined into one timeline.
    segments: list[tuple[float, float, str]] = field(default_factory=list)

    #: This recording can be paired with one made on another machine: the
    #: scanner offers **Align → Find Matching Recording**, which asks it to
    #: :meth:`SessionSource.find_partner`. ``None`` offers nothing.
    pairing: "PairingHint | None" = None

    #: What the scan could not lay out, in the user's words rather than the log's.
    #: A scanner must not fail a whole folder because one recording in it is
    #: unreadable — the other recordings are still good — but dropping the bad
    #: one silently is worse than either: the session then looks complete while
    #: missing data, and nothing on screen says so.
    warnings: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class PairingHint:
    """A loaded recording whose partner, made on another machine, can be searched for."""

    #: The wall-clock instant a partner must match, as the scanner reads it.
    epoch: float
    #: The scanner whose :meth:`SessionSource.find_partner` searches for it.
    finder: type["SessionSource"]


@dataclass(frozen=True)
class PartnerSearch:
    """What :meth:`SessionSource.find_partner` found, or why it found nothing."""

    #: The recording to load and place; ``None`` when nothing was paired.
    path: Path | None
    #: One line for the user: what was found, or why nothing was.
    message: str
    #: Evidence for the acceptance prompt: clocks, offsets, residuals.
    details: str = ""
    #: The partner's recorded length in seconds, compared with the loaded video.
    duration: float | None = None
    #: Anything else :meth:`SessionSource.partner_targets` needs back.
    data: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class LoadedSource:
    """A source that is open now, as :meth:`SessionSource.partner_targets` sees it."""

    source_id: str
    config: dict[str, Any] = field(default_factory=dict)


class SessionSource(_Nameable, ABC):
    """Plugin contract for a whole recording folder.

    Additive to API v1 and outside it: ``TimeSeriesSource`` and ``VideoSource``
    are unchanged, and a plugin that implements neither this nor anything else
    is unaffected. Implement it when one directory *is* the recording — several
    videos, pose data, and instrument traces that only mean something together,
    with a shared clock.

    Without it a folder can still be claimed, by returning a non-zero
    ``can_open`` from an ordinary loader, but that yields exactly one source.
    This is what lets one folder fan out into many, each with its own loader and
    role, which is the difference between "a directory of files" and "a session".

    Registered under the ``avialsync.sessions`` entry-point group, separately
    from ``avialsync.loaders``: a session scanner is asked about directories
    before per-file capability resolution runs at all.
    """

    @classmethod
    @abstractmethod
    def can_open(cls, path: Path) -> float:
        """Return 0..1 confidence that *path* is a session this can lay out.

        Called with every dropped path, files as well as directories: most
        sessions are folders, but a container format such as NWB holds a whole
        session in one file. A scanner for folders returns 0.0 for a
        file. Must be cheap — it runs for every dropped path, on the scan
        thread, before anything is read.
        """

    @abstractmethod
    def scan(self, path: Path, registry: Any) -> SessionLayout:
        """Return the session's contents and the settings that span them.

        ``registry`` resolves loaders by capability, so a session names its own
        formats explicitly and defers ordinary media to whatever can read it.
        Runs off the UI thread; it may read files, and must not touch Qt.
        """

    def scan_together(
        self, paths: Sequence[Path], loaded: Sequence[SessionItem], registry: Any
    ) -> tuple[SessionLayout, list[Path]] | None:
        """Lay out several dropped paths as one session, or a drop onto what is loaded.

        Optional; the default claims nothing. Asked once per drop, before any
        path is scanned on its own: some recordings are split across folders
        that only make sense together -- a microscope's trials and the camera
        PC's recordings of them -- and a scanner that sees one folder at a time
        cannot pair them. *loaded* describes the sources already open, each
        ``source_epoch`` being where its own zero sits now in Unix time, so a
        later drop can be placed against them.

        Returns the layout and the dropped paths it used (those are not scanned
        again), or ``None`` to leave every path to :meth:`scan`. Runs off the
        UI thread under the same rules as :meth:`scan`.
        """
        return None

    @classmethod
    def find_partner(cls, epoch: float) -> PartnerSearch:
        """Search for the recording made with a loaded one, on another machine.

        Optional; asked only for a layout that declared
        :attr:`SessionLayout.pairing` naming this class. *epoch* is that hint's
        instant. Read search folders and tolerances from :meth:`configure`.
        Runs off the UI thread; return a :class:`PartnerSearch` whose ``path``
        is ``None`` and whose ``message`` says why when nothing matches.
        """
        return PartnerSearch(None, f"{cls.display_name()} cannot search for a partner.")

    @classmethod
    def partner_targets(
        cls, match: PartnerSearch, loaded: Sequence[LoadedSource]
    ) -> list[tuple[str, float]]:
        """The loaded sources that are *match*, with each one's zero after it.

        Each entry is ``(source id, seconds from the partner's zero to this
        source's own zero)``. Accepting the pairing places the partner's zero on
        the paired recording's first video frame. The default is every loaded
        source whose id is the partner's path, at zero.
        """
        wanted = str(match.path)
        return [(source.source_id, 0.0) for source in loaded if source.source_id == wanted]


class TimeSeriesSource(_Nameable, ABC):
    """Frozen v1 plugin contract for chunked time-series ingestion.

    Instances are created and used by :class:`engine.importer.ImportWorker` on a
    background thread.  Implementations must not retain Qt objects.  The importer
    owns cache construction, decimation, gap detection, and all subsequent reads.
    """

    @classmethod
    @abstractmethod
    def can_open(cls, path: Path) -> float:
        """Return a confidence in ``[0.0, 1.0]`` without expensive I/O."""
        pass

    @abstractmethod
    def open(self, path: Path, config: dict[str, Any]) -> None:
        """Read metadata required for :meth:`channels` and :meth:`read_chunks`.

        ``config`` is plugin-defined, JSON-serialisable import configuration.
        Raise a typed source error with actionable context when it cannot be read.
        """
        pass

    @abstractmethod
    def channels(self) -> list[ChannelInfo]:
        """Return stable metadata for every importable channel."""
        pass

    @abstractmethod
    def read_chunks(self, ch: str) -> Iterator[tuple[np.ndarray, np.ndarray]]:
        """Yield one-dimensional ``float64`` time/value chunks for *ch*.

        Chunks, including their boundaries, must be globally chronological.
        Duplicate timestamps must keep the final value.  A loader may sort its
        input or raise :class:`NonMonotonicTimeError`; it must never silently emit
        decreasing times.  NaN and infinity values pass through.  Core computes
        gaps after ingest using a 10× median-sample-interval threshold.
        """
        pass

    def messages(self) -> list[Message]:
        """Return free-text records this file stores, or an empty list.

        Additive default, so frozen v1 plugins are unaffected.  Override it when
        the format carries prose the experimenter wrote — an acquisition
        system's annotation stream, a commented file header, a note appended
        when the session ended.  Times are in this source's own timeline, the
        same one :meth:`read_chunks` yields, so the session's ``TimeMap`` places
        a message and the samples it describes together.

        Called once by the importer after :meth:`open`, on the import thread.
        Return :data:`~avialsync.core.messages.Message` records with ``time`` set
        to ``None`` for anything the file did not timestamp; do not invent a time
        for it.  A source that logs prose per sample must bound what it returns —
        the importer caps the list, but building millions of strings to have them
        discarded is the loader's own cost.
        """
        return []

    def is_frame_indexed(self) -> bool:
        """Return True if this source stores frame numbers instead of wall-clock time.

        Frame-indexed sources require an explicit fps to convert frame indices to seconds.
        The UI uses this flag to drive automatic fps resolution from loaded video.
        Default False; loaders that store raw frame counters should override to return True.
        """
        return False

    @classmethod
    def pose_roles(cls) -> tuple[str, ...]:
        """Return pose uses this loader can support in a manual import.

        An empty tuple preserves the v1 plugin default. A loader that supplies
        coordinate channels may offer ``pose3d`` and/or ``overlay2d``; the user
        still declares which meaning this recording gives the file. Session
        plugins can supply the same roles in :attr:`SessionItem.config`.

        This is the *user's* declaration -- what this recording means -- and is
        distinct from :meth:`pose_schema`, which is the file's own structure.
        """
        return ()

    def pose_schema(self) -> PoseSchema | None:
        """Return this source's pose structure, or ``None`` if it has none.

        Called after :meth:`open`. A loader that emits tracked coordinates
        states here what its channels mean -- individuals, body parts, axes,
        confidence, derived columns -- instead of leaving every consumer to
        recover it by splitting ``_x`` off a channel name. Non-pose
        loaders inherit ``None`` and are unaffected.

        The schema is carried to consumers on
        :class:`~avialsync.core.inspection.SourceInspection`, which the import
        manifest persists, so a cache hit still knows what its channels mean.
        """
        return None


@dataclass(frozen=True, slots=True)
class ImagingMetadata:
    """Shape and source-local presentation times for a two-photon image stack.

    ``frame_times`` are source seconds, one per time point, strictly increasing.
    ``timing_source`` names the evidence they came from, so a stack timed by a
    typed frame rate can be told apart from one timed by its own timestamps.
    Channels are read separately and overlaid by the viewer, so a C axis is not
    an import choice; a Z axis is, because a depth plane is a different
    acquisition rather than another view of the same one.
    """

    frame_count: int
    height: int
    width: int
    dtype: str
    frame_times: np.ndarray
    timing_source: str
    dataset: str = ""
    channel_count: int = 1
    #: The stored dimensions and the order they were read in, so the
    #: viewer can offer the other valid orders. Empty when the source has none.
    shape: tuple[int, ...] = ()
    axes: str = ""
    #: Depth planes the stack holds; the pane offers a plane choice above one.
    depth_planes: int = 1
    #: What the file calls each acquired channel: an OME channel name,
    #: an NWB optical channel or series. Empty where the file names none.
    channel_names: tuple[str, ...] = ()
    #: Optional ``roi_id -> (left, top, width, height)`` bounding boxes in plane pixels.
    roi_boxes: dict[str, tuple[int, int, int, int]] = field(default_factory=dict)
    tail_duration: float = field(init=False)
    #: Where the stack has no frame between its first and last: the time
    #: between trials, or any pause past the gap rule (D-009, D-217).
    frame_gaps: FrameGaps = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        """Compute the final frame's display interval and the gaps once, off the UI thread."""
        duration = float(np.median(np.diff(self.frame_times))) if self.frame_count > 1 else 0.0
        object.__setattr__(self, "tail_duration", duration)
        object.__setattr__(self, "frame_gaps", FrameGaps(self.frame_times))


class ImagingSource(_Nameable, ABC):
    """Random-access image planes on the master timeline, separate from video.

    A reader is opened, read and closed on one background thread. ``read_frame``
    returns one two-dimensional plane in the file's own pixel units; callers
    never request a whole acquisition, and an implementation must not
    materialise one.
    """

    @classmethod
    @abstractmethod
    def can_open(cls, path: Path) -> float:
        """Return a cheap confidence score in ``[0, 1]``."""

    @abstractmethod
    def open(self, path: Path, config: dict[str, Any]) -> ImagingMetadata:
        """Open the stack and return its timing and shape metadata."""

    @abstractmethod
    def read_frame(self, index: int, channel: int = 0) -> np.ndarray:
        """Read exactly one 2D plane by presentation index and channel."""

    @abstractmethod
    def close(self) -> None:
        """Release the file handle on its owning thread."""


class VideoSource(_Nameable, ABC):
    """Frozen v1 plugin contract for video sources.

    ``open`` and optional ``prepare`` run in a background worker.  The returned
    media path is opened by the decoder only after this work has completed successfully.
    """

    @classmethod
    @abstractmethod
    def can_open(cls, path: Path) -> float:
        """Return 0..1 confidence that this loader can open the file."""
        pass

    @abstractmethod
    def open(self, path: Path, config: dict[str, Any]) -> None:
        """Probe source metadata; this method may perform blocking I/O."""
        pass

    @abstractmethod
    def needs_conversion(self) -> bool:
        """Return True if this source needs proxy conversion (e.g., image seq)."""
        pass

    @abstractmethod
    def prepare(self, progress_cb: Callable[[float], None]) -> Path:
        """Produce a playable cached proxy and report progress in ``[0, 1]``."""
        pass

    def prepare_is_atomic(self) -> bool:
        """Whether an in-progress conversion must finish before it can be abandoned."""
        return False

    @abstractmethod
    def media_path(self) -> Path:
        """Return what the decoder actually opens (proxy-aware)."""
        pass

    @abstractmethod
    def start_time(self) -> float | None:
        """Return an optional UTC-epoch metadata guess; user offset always wins."""
        pass

    @abstractmethod
    def time_bounds(self) -> tuple[float, float]:
        """Return source coverage in master-time seconds.

        Sources with a metadata start return ``(start_time, start_time + duration)``;
        sources without one return media-relative ``(0.0, duration)``.
        """
        pass

    @abstractmethod
    def frame_times(self) -> np.ndarray | None:
        """Per-frame timestamps if the container has them."""
        pass

    @abstractmethod
    def fps(self) -> float:
        """Nominal frames per second."""
        pass

    def exact_time_mapping(self) -> tuple[np.ndarray, np.ndarray] | None:
        """Return per-frame ``(master_time, source_time)`` evidence, or ``None``.

        Additive default, so frozen v1 video plugins are unaffected.  Override it
        when the acquisition system recorded when each frame was actually
        exposed — a timestamp sidecar, a hardware trigger log — and the container
        therefore cannot be trusted to say when its frames belong on the
        timeline.  Dropped frames and variable rates make that a piecewise
        relationship that no offset and drift pair can express, which is why this
        returns a table rather than two numbers.

        Both arrays must be the same length and strictly increasing.  The result
        is treated the same as an accepted synchronization proposal, so returning
        a guess here silently overrides what the user would otherwise be asked
        to confirm; return ``None`` when the evidence is absent.
        """
        return None

    def video_metadata(self) -> VideoMetadata:
        """Return format-neutral inspection metadata.

        This additive default preserves compatibility with frozen v1 video
        plugins.  Loaders should override it when they can provide richer
        stream and timestamp evidence.
        """
        start, end = self.time_bounds()
        return VideoMetadata(
            nominal_fps=self.fps(),
            measured_fps=self.fps(),
            duration=max(0.0, end - start),
            start_time=self.start_time(),
        )

    @abstractmethod
    def label(self) -> str:
        """Camera label for the UI."""
        pass


class TriggerSource(_Nameable, ABC):
    """Plugin contract for evidence about *when things happened*, not what.

    The third source kind, beside :class:`TimeSeriesSource` and
    :class:`VideoSource`. It returns no samples and no frames: it returns a
    train of instants and says what those instants are evidence of, which is
    the thing that decides how an alignment may be fitted.

    That declaration is the whole point of the boundary. A user who picks
    "exact index mapping" from a dropdown is certifying something only the
    recording knows -- whether every requested exposure actually reached the
    file. A provider that declares ``FRAME_STROBE`` is stating a fact about the
    wiring, and `core.alignment.choose_method` derives the model from it.

    Implementations run on a worker thread and must not retain Qt objects.
    """

    @classmethod
    @abstractmethod
    def can_open(cls, path: Path) -> float:
        """Return a confidence in ``[0.0, 1.0]`` without expensive I/O."""

    @abstractmethod
    def open(self, path: Path, config: dict[str, Any]) -> None:
        """Read what is needed to enumerate trains.

        ``config`` is plugin-defined and JSON-serialisable, so a session can
        reopen the same evidence without asking the user again.
        """

    @abstractmethod
    def trains(self) -> list[str]:
        """Return the identifier of every trigger train this file offers.

        One file often carries several -- a camera strobe on one channel, a
        stimulus marker on another -- and they align different things.
        """

    @abstractmethod
    def kind_of(self, train_id: str) -> str:
        """Return the :class:`core.triggers.TriggerKind` of *train_id*.

        A string rather than the enum so that `core/source.py` stays free of a
        dependency on the trigger module, and a plugin author can return a
        literal without importing anything from us.
        """

    @abstractmethod
    def read_train(self, train_id: str) -> tuple[np.ndarray, np.ndarray | None]:
        """Return ``(times, durations)`` for *train_id*, in the file's own clock.

        *times* is one strictly increasing timestamp per event. *durations* is
        the exposure length of each event where both edges were recorded, and
        ``None`` where only one was -- a provider that has only rising edges
        says so rather than inventing a width.
        """

    @classmethod
    def suggest_trains(cls, path: Path) -> list[dict[str, Any]]:
        """Starting configurations for *path*, for the user to correct.

        A provider that can read a file's headers can usually tell which
        columns are logical lines, which saves the user typing them. It cannot
        tell which of them is a camera's exposure strobe -- that is a fact
        about the wiring -- so a suggestion that guessed one would be guessing
        about the single decision that must not be made on the user's behalf.

        Returns an empty list when the provider has nothing to propose, which
        leaves the user to declare the trains themselves.
        """
        return []

    def target_hint(self, train_id: str) -> str:
        """The source this train is evidence about, when the file names it.

        A strobe file recorded beside ``front_camera.mp4`` usually says so, and
        a provider that knows saves the user from pairing them by hand. An
        empty string means "ask", which is the honest default.
        """
        return ""
