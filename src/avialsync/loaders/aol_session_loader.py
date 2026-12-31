"""AOL Session Folder Loader.

Detects an AOL multi-camera experiment folder by its signature files and
returns a structured manifest of files to load: labeled videos, EKS 3D
tracking data, and encoder log, with per-camera timing metadata.

This module provides folder-level detection and manifest building. The
actual file loading is routed through the normal AvialSync import pipeline
via the individual AOL loaders (AOLEncoderLoader, AOLEksLoader) and the
standard video loader.
"""

import datetime
import logging
import math
import os
import statistics
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import h5py
import numpy as np

from avialsync.core.errors import RotaryCalibrationError
from avialsync.core.pose import split_channel
from avialsync.core.prop_tracking_export import is_prop_tracking_csv_path
from avialsync.core.registry import is_own_sidecar
from avialsync.core.reprojected_pose_export import is_reprojected_pose_path
from avialsync.core.rig_naming import match_label
from avialsync.core.settings_schema import Setting
from avialsync.core.source import (
    CameraCorrectionHint,
    LoadedSource,
    PairingHint,
    PartnerSearch,
    RotaryHint,
    SessionItem,
    SessionLayout,
    SessionSource,
)
from avialsync.loaders.aol_pairing import (
    AOL_PLUGIN_ID,
    AOL_SETTINGS,
    aol_partner_targets,
    configure_aol,
    find_aol_partner,
)
from avialsync.loaders.aol_trial_matching import parse_aol_stamp

logger = logging.getLogger(__name__)

#: Anatomical order of the AOL rig: up one forelimb, across the head bar, and
#: down the other. Consecutive members are bones; a rig missing a joint links
#: straight across it rather than losing two edges. Applies only when
#: ``trial_config.yml`` declares no skeleton of its own.
#: One Data Streams lane for everything derived frame-for-frame from the cameras
#: (3D pose, per-camera 2D pose, and extracted ROI metrics); raw videos keep
#: their own lanes because camera presence differs from tracking coverage.
VIDEO_DERIVED_COVERAGE_GROUP = "Video tracking"

DEFAULT_SKELETON_CHAIN: tuple[str, ...] = (
    "left_toe",
    "left_paw",
    "left_elbow",
    "left_shoulder",
    "head_bar",
    "right_shoulder",
    "right_elbow",
    "right_paw",
    "right_toe",
)


@dataclass(frozen=True)
class AOL2DTrack:
    """The fused 2D pose prediction bound to the camera it was tracked on.

    Exactly one per camera: the ensemble-fused ``*_eks`` result.  The individual
    contributing-model predictions it was built from are deliberately not
    loaded — they are intermediate pipeline output, and overlaying five nearly
    identical point clouds per camera obscures the very thing the fused result
    exists to show.  Tracks are overlaid on their camera's video, never plotted.
    """

    path: Path
    camera: str
    # "eks" for the fused result, otherwise the model directory name.
    model: str

    @property
    def is_ensemble(self) -> bool:
        """Whether this is the fused ensemble result rather than a single model."""
        return self.model == "eks"


@dataclass(frozen=True)
class AOLMetricFile:
    """One (ROI, metric) extraction result under a `data_root`-style export.

    Layout is fixed by the optical-flow/MI toolbox's own contract
    (``docs/formats/avialsync_data_schema.md`` §2): ``<video_type>/<roi_id>__<metric>.mat``,
    with ``video_type`` the same camera name AOL's own videos and timing files
    use, sanitized. ``camera`` here is already resolved back to AOL's own
    camera label where possible -- see ``_collect_extracted_metrics``.
    """

    path: Path
    camera: str
    roi_id: str
    metric: str


@dataclass(frozen=True)
class AOLVideoExtraction:
    """One camera's exported ROI metrics from the video-extraction toolbox.

    The export is ``video-extraction/<variant>/<Camera>.mat`` (MATLAB v7.3 /
    HDF5) beside its ``<Camera>.metadata.json`` sidecar. Preferred over the
    upstream per-``(ROI, metric)`` v6 store, which holds the same numbers but
    no time axis, no ROI labels and no ROI geometry.
    """

    path: Path
    camera: str
    variant: str
    metrics: tuple[str, ...]


@dataclass
class AOLManifest:
    """Structured manifest of files in an AOL session folder."""

    session_dir: Path
    # Labeled videos (preferred) or raw camera videos
    videos: list[Path] = field(default_factory=list)
    # Camera labels derived from video filenames
    camera_labels: list[str] = field(default_factory=list)
    # EKS 3D tracking CSV (usually one per session)
    eks_files: list[Path] = field(default_factory=list)
    # One fused 2D pose prediction per camera (the ensemble *_eks result)
    pose_2d_tracks: list[AOL2DTrack] = field(default_factory=list)
    # Extracted per-frame metrics (optical flow / motion index / etc.) found
    # anywhere under the session, keyed to the same cameras as the videos.
    metric_files: list[AOLMetricFile] = field(default_factory=list)
    # One exported ROI-metric file per camera from the video-extraction toolbox.
    video_extraction_files: list[AOLVideoExtraction] = field(default_factory=list)
    # Encoder log file
    encoder_file: Path | None = None
    # Per-camera relative timing files
    timing_files: dict[str, Path] = field(default_factory=dict)
    # Parsed video start epochs (float UTC epoch), mapping video str(Path) to epoch
    video_start_epochs: dict[str, float] = field(default_factory=dict)
    # Parsed video start epochs, keyed by camera label instead of video path --
    # metric files have no video of their own to match against.
    camera_start_epochs: dict[str, float] = field(default_factory=dict)
    # Parsed anchor date for encoder (YYYY-MM-DD)
    anchor_date: str | None = None
    # Camera fps from trial_config.yml, or 0.0 when the session does not declare it.
    camera_fps: float = 0.0
    # Trial config metadata
    trial_config: dict[str, object] = field(default_factory=dict)
    # Skeleton mapping from trial config
    skeleton: list[tuple[str, str]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


_CAMERA_SUFFIXES = frozenset({".mp4", ".avi"})


def _eks_bodyparts(path: Path) -> list[str]:
    """Body-part names in an EKS export, from its header line alone.

    One ``readline``: this runs for every claimed folder on the scan thread,
    and the file is the session's full 3D trajectory.
    """
    try:
        with open(path, encoding="utf-8") as handle:
            header = handle.readline().strip()
    except (OSError, UnicodeError) as exc:
        logger.warning("Could not read EKS header %s: %s", path, exc)
        return []

    bodyparts: list[str] = []
    for column in (c.strip() for c in header.split(",")):
        split = split_channel(column)
        if split is not None and split[0] not in bodyparts:
            bodyparts.append(split[0])
    return bodyparts


def default_skeleton(bodyparts: list[str]) -> list[tuple[str, str]]:
    """Bones between consecutive :data:`DEFAULT_SKELETON_CHAIN` parts that exist.

    Matching is by suffix, because a column may still carry the model prefix
    the EKS loader strips later (``ensemble_head_bar`` is ``head_bar``). The
    chain name is what comes back, which is what the loader names the channel
    and therefore what the 3D view sees.

    Returns nothing when fewer than two chain members are present: one bone
    drawn across an unrecognised rig is worse than none, and none is what hands
    the view over to its own detection.
    """
    present = [name for name in DEFAULT_SKELETON_CHAIN if _has_bodypart(name, bodyparts)]
    if len(present) < 2:
        return []
    return list(zip(present, present[1:], strict=False))


def _has_bodypart(name: str, bodyparts: list[str]) -> bool:
    """Whether *name* is one of *bodyparts*, prefixed or not."""
    return any(part == name or part.endswith(f"_{name}") for part in bodyparts)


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


def is_aol_session(path: Path) -> bool:
    """Return True if the directory has AOL session signature files.

    An AOL session folder is identified by having at least:
    - One or more camera .mp4 files (or a labeled_videos/ subdir)
    - At least one *-relative times.txt file
    """
    if not _safe_is_dir(path):
        return False

    try:
        has_timing = any(path.glob("*-relative times.txt"))
        has_video = any(
            _safe_is_file(child) and child.suffix.lower() in _CAMERA_SUFFIXES
            for child in path.iterdir()
        ) or _safe_is_dir(path / "labeled_videos")
    except OSError:
        return False

    return has_timing and has_video


def _hdf5_strings(handle: h5py.File, dataset: h5py.Dataset) -> list[str]:
    """Decode MATLAB char arrays and reference cells without touching MCOS fields."""
    names: list[str] = []
    for value in np.asarray(dataset[()]).reshape(-1):
        if isinstance(value, h5py.Reference):
            if not value:
                names.append("")
                continue
            value = np.asarray(handle[value][()]).reshape(-1)
            if value.dtype.kind in "ui":
                names.append("".join(chr(int(char)) for char in value if int(char)))
            else:
                names.append(b"".join(bytes(part) for part in value).decode("utf-8", "replace"))
        elif isinstance(value, bytes):
            names.append(value.decode("utf-8", "replace").rstrip("\x00"))
        else:
            names.append(str(value))
    return names


def _read_camera_report(path: Path) -> tuple[list[str], list[int], list[float]] | None:
    """Read only the plain camera summary arrays from MATLAB v7.3."""
    from avialsync.loaders.hdf5_io import open_readonly_hdf5

    try:
        with open_readonly_hdf5(path) as handle:
            report = handle["timing_report"]
            names = _hdf5_strings(handle, report["camera_names"])
            counts = np.asarray(report["camera_frame_count"][()]).reshape(-1)
            rates = np.asarray(report["camera_frame_rates_hz"][()]).reshape(-1)
            return names, [int(value) for value in counts], [float(value) for value in rates]
    except (OSError, KeyError, TypeError, ValueError):
        logger.warning("Could not read camera timing report %s", path, exc_info=True)
        return None


def _timing_row_count(path: Path) -> int | None:
    try:
        with path.open(encoding="utf-8") as handle:
            return sum(bool(line.split()) for line in handle)
    except (OSError, UnicodeError):
        return None


def _timing_rate_hz(path: Path | None) -> float | None:
    """Estimate the row cadence from an AOL relative-times file."""
    if path is None:
        return None
    try:
        stamps = [
            float(fields[1])
            for line in path.read_text(encoding="utf-8").splitlines()
            if len(fields := line.split()) >= 2
        ]
    except (OSError, UnicodeError, ValueError):
        return None
    intervals = [right - left for left, right in zip(stamps, stamps[1:], strict=False)]
    positive = [interval for interval in intervals if interval > 0.0]
    if not positive:
        return None
    return 1_000.0 / statistics.median(positive)


def _camera_frame_period(manifest: AOLManifest) -> float:
    """Estimate one exposure period from declared fps or the AOL timing rows."""
    if manifest.camera_fps > 0:
        return 1.0 / manifest.camera_fps
    for path in manifest.timing_files.values():
        try:
            rows = [line.split() for line in path.read_text(encoding="utf-8").splitlines()]
            rows = [row for row in rows if len(row) >= 2]
            if len(rows) >= 2:
                period = (float(rows[1][1]) - float(rows[0][1])) / 1_000.0
                if period > 0:
                    return period
        except (OSError, UnicodeError, ValueError):
            continue
    return 0.0


def _container_frame_count(path: Path) -> int | None:
    """Probe the video header for a declared frame count, without decoding."""
    try:
        import av

        with av.open(str(path)) as container:
            stream = next(iter(container.streams.video), None)
            count = int(stream.frames) if stream is not None else 0
            return count or None
    except Exception:  # noqa: BLE001 - a failed cross-check must not lose the session
        return None


def _check_camera_timing_report(manifest: AOLManifest) -> None:
    """Report disagreements among the report, timing rows and video headers."""
    report_path = manifest.session_dir / "camera_module_timing_report.mat"
    if not report_path.is_file():
        return
    report = _read_camera_report(report_path)
    if report is None:
        manifest.warnings.append("Could not read camera_module_timing_report.mat.")
        return
    names, counts, rates = report
    summary = {name: (count, rate) for name, count, rate in zip(names, counts, rates, strict=False)}
    for video in manifest.videos:
        label = video.stem
        timing_path = manifest.timing_files.get(label)
        expected = summary.get(label)
        if expected is None:
            manifest.warnings.append(f"Camera timing report has no entry for {label}.")
            continue
        count, report_rate = expected
        row_count = _timing_row_count(timing_path) if timing_path else None
        video_count = _container_frame_count(video)
        observed = [("relative-times rows", row_count), ("video frames", video_count)]
        for description, actual in observed:
            if actual is not None and actual != count:
                manifest.warnings.append(
                    f"{label}: timing report lists {count} frames, but {description} has {actual}."
                )
        timing_rate = _timing_rate_hz(timing_path)
        if (
            timing_rate is not None
            and report_rate > 0.0
            and not math.isclose(timing_rate, report_rate, rel_tol=0.01)
        ):
            manifest.warnings.append(
                f"{label}: timing report rate is {report_rate:g} Hz, but relative-times rows "
                f"measure {timing_rate:g} Hz."
            )


def build_manifest(session_dir: Path) -> AOLManifest:
    """Scan an AOL session folder and build a loading manifest.

    Priority for videos:
    1. Root *.mp4 (raw camera recordings)
    2. labeled_videos/*.mp4, only when no raw recording exists

    Raw footage wins because AvialSync draws the pose itself, live, from the
    prediction CSVs. A ``labeled_videos`` render has the same points burned into
    the pixels, so loading it would show every marker twice and make the overlay
    impossible to toggle, recolour, or read a value from.

    The manifest includes camera fps from trial_config.yml when available.
    """
    manifest = AOLManifest(session_dir=session_dir)

    # ── Read trial_config.yml if present ─────────────────────────────
    config_path = session_dir / "trial_config.yml"
    if config_path.is_file():
        manifest.trial_config = _read_trial_config(config_path)
        hw = manifest.trial_config.get("hardware", {})
        if isinstance(hw, dict) and "camera_fps" in hw:
            try:
                rate = float(hw["camera_fps"])  # type: ignore[arg-type]
                if rate > 0.0:
                    manifest.camera_fps = rate
            except (ValueError, TypeError):
                pass

        skeleton = manifest.trial_config.get("skeleton")
        if isinstance(skeleton, dict):
            # The custom YAML parser might leave "- " list markers on keys/values
            manifest.skeleton = [
                (str(k).lstrip("- "), str(v).lstrip("- ")) for k, v in skeleton.items()
            ]
        elif isinstance(skeleton, list):
            edges = []
            for item in skeleton:
                if isinstance(item, dict):
                    for k, v in item.items():
                        edges.append((str(k), str(v)))
                elif isinstance(item, list) and len(item) == 2:
                    edges.append((str(item[0]), str(item[1])))
            manifest.skeleton = edges

    # ── Discover videos ──────────────────────────────────────────────
    # Raw footage first: the overlay is drawn live, so a pre-rendered
    # labeled_videos copy would double every marker.
    _add_root_videos(session_dir, manifest)
    if not manifest.videos:
        labeled_dir = session_dir / "labeled_videos"
        if _safe_is_dir(labeled_dir):
            try:
                labeled_videos = sorted(
                    child
                    for child in labeled_dir.iterdir()
                    if _safe_is_file(child) and child.suffix.lower() in _CAMERA_SUFFIXES
                )
            except OSError:
                labeled_videos = []
            if labeled_videos:
                logger.info(
                    "No raw camera MP4s in %s; falling back to %d labeled video(s).",
                    session_dir.name,
                    len(labeled_videos),
                )
                manifest.videos = labeled_videos
                manifest.camera_labels = [_camera_label_from_labeled(v) for v in labeled_videos]

    # ── Discover EKS tracking files (excluding AvialSync sidecars/exports) ──
    pose_3d = session_dir / "pose-3d"
    if _safe_is_dir(pose_3d):
        try:
            pose_subs = list(pose_3d.iterdir())
        except OSError:
            pose_subs = []
        for sub in pose_subs:
            if _safe_is_dir(sub):
                try:
                    sub_csvs = list(sub.glob("*_eks*.csv"))
                except OSError:
                    sub_csvs = []
                for csv_file in sub_csvs:
                    if not _is_exported_or_sidecar_csv(csv_file):
                        manifest.eks_files.append(csv_file)

    try:
        root_eks = list(session_dir.glob("*_eks*.csv"))
    except OSError:
        root_eks = []
    for csv_file in root_eks:
        if not _is_exported_or_sidecar_csv(csv_file):
            manifest.eks_files.append(csv_file)

    manifest.eks_files.sort()

    # The rig's own skeleton, for a session that declared none of its own.
    if not manifest.skeleton and manifest.eks_files:
        manifest.skeleton = default_skeleton(_eks_bodyparts(manifest.eks_files[0]))
        if manifest.skeleton:
            logger.info(
                "No skeleton in trial_config.yml; using the AOL rig's %d default bones.",
                len(manifest.skeleton),
            )

    # ── Discover 2D per-camera pose predictions ──────────────────────
    manifest.pose_2d_tracks = _collect_2d_tracks(session_dir, manifest.camera_labels)

    # ── Discover extracted per-frame metrics (optical flow / MI / etc.) ──
    (
        manifest.video_extraction_files,
        manifest.metric_files,
    ) = _collect_extracted_metrics(session_dir, manifest.camera_labels)

    # ── Discover encoder log ─────────────────────────────────────────
    encoder = session_dir / "encoder_log.txt"
    if _safe_is_file(encoder):
        manifest.encoder_file = encoder

    # ── Discover per-camera timing files ─────────────────────────────
    try:
        timing_candidates = sorted(session_dir.glob("*-relative times.txt"))
    except OSError:
        timing_candidates = []
    for timing_file in timing_candidates:
        # Extract camera name: "FaceCam-relative times.txt" → "FaceCam"
        cam_name = timing_file.name.replace("-relative times.txt", "")
        manifest.timing_files[cam_name] = timing_file

        # Parse first non-comment stamp line to extract absolute UTC epoch start time
        try:
            dt_parsed: datetime.datetime | None = None
            with open(timing_file, encoding="utf-8", errors="replace") as f:
                for raw_line in f:
                    parts = raw_line.split()
                    if len(parts) < 3 or parts[0].startswith("#"):
                        continue
                    dt_parsed = parse_aol_stamp(parts[2])
                    if dt_parsed is not None:
                        break
            if dt_parsed is not None:
                epoch = dt_parsed.timestamp()
                manifest.camera_start_epochs[cam_name] = epoch

                # Match video file to this camera
                for video in manifest.videos:
                    label = (
                        _camera_label_from_labeled(video)
                        if video.parent.name == "labeled_videos"
                        else video.stem
                    )
                    if label == cam_name:
                        manifest.video_start_epochs[str(video)] = epoch

                # Use the first parsed date as the global encoder anchor date
                if manifest.anchor_date is None:
                    manifest.anchor_date = dt_parsed.strftime("%Y-%m-%d")
        except Exception as e:
            logger.warning("Failed to parse timing file %s: %s", timing_file.name, e)

    # Also discover associated CSV / text camera timing files for any camera lacking
    # an AOL ``*-relative times.txt`` file.
    from avialsync.loaders.camera_timing import discover_camera_timing_file

    for video in manifest.videos:
        cam_label = (
            _camera_label_from_labeled(video)
            if video.parent.name == "labeled_videos"
            else video.stem
        )
        if cam_label in manifest.timing_files:
            continue
        discovered = discover_camera_timing_file(video, nominal_fps=manifest.camera_fps)
        if discovered is not None:
            manifest.timing_files[cam_label] = discovered.path
            if discovered.start_epoch is not None:
                manifest.camera_start_epochs[cam_label] = discovered.start_epoch
                manifest.video_start_epochs[str(video)] = discovered.start_epoch
                if manifest.anchor_date is None:
                    dt_utc = datetime.datetime.fromtimestamp(
                        discovered.start_epoch, tz=datetime.UTC
                    )
                    manifest.anchor_date = dt_utc.strftime("%Y-%m-%d")

    logger.info(
        "AOL manifest: %d videos, %d EKS files, encoder=%s, %d timing files, fps=%.1f",
        len(manifest.videos),
        len(manifest.eks_files),
        "yes" if manifest.encoder_file else "no",
        len(manifest.timing_files),
        manifest.camera_fps,
    )

    _check_camera_timing_report(manifest)
    starts = list(manifest.camera_start_epochs.values())
    if starts:
        shared_start = statistics.median(starts)
        spread = max(starts) - min(starts)
        period = _camera_frame_period(manifest)
        if period > 0.0 and spread > period:
            manifest.warnings.append(
                f"Camera first-frame stamps span {spread * 1000:.1f} ms; "
                "all camera items use their median shared start."
            )
        for video in manifest.videos:
            if str(video) in manifest.video_start_epochs:
                manifest.video_start_epochs[str(video)] = shared_start
        # Pose and metric files are read from those same frames, so they share
        # the one trigger start as well (one camera start per session).
        for camera in manifest.camera_start_epochs:
            manifest.camera_start_epochs[camera] = shared_start
    return manifest


def _collect_2d_tracks(session_dir: Path, camera_labels: list[str]) -> list[AOL2DTrack]:
    """Find the fused per-camera 2D pose CSV under ``predictions/``.

    Layout produced by the Lightning Pose / EKS pipeline::

        predictions/<model_tag>/<Camera>_eks.csv     <- ensemble result  (loaded)
        predictions/<model_tag>/model_N/<Camera>.csv <- contributing model (skipped)

    Only the ensemble result is loaded: one track per camera.  The contributing
    per-model predictions are intermediate output, and drawing all of them puts
    several nearly-coincident point clouds on one frame.
    ``*_eks_input.csv`` is pipeline input, not a prediction, and is ignored.

    Files whose camera cannot be identified are skipped with a warning rather
    than guessed at, so a mislabelled export never lands on the wrong video.
    """
    predictions = session_dir / "predictions"
    if not _safe_is_dir(predictions):
        return []

    by_camera: dict[str, AOL2DTrack] = {}
    try:
        model_dirs = sorted(predictions.iterdir())
    except OSError:
        return []
    for model_dir in model_dirs:
        if not _safe_is_dir(model_dir):
            continue
        try:
            csv_files = sorted(model_dir.glob("*.csv"))
        except OSError:
            continue
        for csv_file in csv_files:
            stem = csv_file.stem.lower()
            if not stem.endswith("_eks") or stem.endswith("_eks_input"):
                continue
            camera = _match_camera(csv_file.stem, camera_labels)
            if camera is None:
                logger.warning("Skipping 2D pose file with unknown camera: %s", csv_file.name)
                continue
            if camera in by_camera:
                logger.warning(
                    "Camera %s already has a fused 2D track (%s); ignoring %s.",
                    camera,
                    by_camera[camera].path.name,
                    csv_file.name,
                )
                continue
            by_camera[camera] = AOL2DTrack(path=csv_file, camera=camera, model="eks")

    tracks = [by_camera[camera] for camera in sorted(by_camera)]
    logger.info("AOL 2D tracks: one fused overlay for each of %d camera(s)", len(tracks))
    return tracks


def _collect_extracted_metrics(
    session_dir: Path, camera_labels: list[str]
) -> tuple[list[AOLVideoExtraction], list[AOLMetricFile]]:
    """Find both extracted-metric stores in one walk of the session folder.

    Two formats, one traversal. The toolbox's per-camera *export* is
    ``video-extraction/<variant>/<Camera>.mat`` beside a JSON sidecar, and its
    upstream store is one ``<roi_id>__<metric>.mat`` per (ROI, metric) under a
    ``data_root``. Neither lives at a fixed path -- the export tree can be
    emitted under a separate root, and ``data_root``'s own name follows the
    lab's ``export_filename`` -- so both are recognised by what the file *is*
    rather than where it sits.

    They are collected together because a session that carries the upstream
    store carries thousands of those small files, and walking the tree twice to
    ask two questions about the same paths doubles that cost for nothing.

    An export supersedes the upstream store for its camera: the two hold the
    same numbers, and importing both would plot every ROI twice, once on the
    export's real timestamps and once on timestamps synthesised from
    ``index / fps``.

    A MATLAB file that is neither -- another tool's output in the same tree --
    matches nothing and is ignored. ``thumbnail.mat`` is a static reference
    image with no ``roi_id`` prefix, so it never matches either.
    """
    from avialsync.loaders.aol_metric_loader import ROI_METRIC_FILENAME_RE
    from avialsync.loaders.aol_video_extraction_loader import read_sidecar

    exports: list[AOLVideoExtraction] = []
    from_store: list[AOLMetricFile] = []

    mat_files: list[Path] = []
    for root, dirs, filenames in os.walk(session_dir, onerror=lambda _err: None):
        dirs.sort()
        root_path = Path(root)
        for fname in sorted(filenames):
            if fname.lower().endswith(".mat"):
                mat_files.append(root_path / fname)

    for mat_file in mat_files:
        meta = read_sidecar(mat_file)
        if meta is not None:
            metrics = meta.get("metrics")
            exports.append(
                AOLVideoExtraction(
                    path=mat_file,
                    camera=str(meta.get("camera") or mat_file.stem),
                    variant=str(meta.get("variant") or mat_file.parent.name),
                    metrics=tuple(str(m) for m in metrics) if isinstance(metrics, list) else (),
                )
            )
            continue

        match = ROI_METRIC_FILENAME_RE.match(mat_file.name)
        if match is None:
            continue
        # The parent folder is the toolbox's `video_type`. Resolve it back to
        # one of AOL's own camera labels with the same longest-match rule 2D
        # pose files use, since the toolbox sanitises punctuation to `_`. A
        # folder matching no known camera keeps its raw name, so a store
        # dropped without its sibling videos still loads -- just unaligned.
        raw_camera = mat_file.parent.name
        camera = _match_camera(raw_camera, camera_labels) or raw_camera
        from_store.append(
            AOLMetricFile(
                path=mat_file, camera=camera, roi_id=match.group(1), metric=match.group(2)
            )
        )

    superseded = {export.camera for export in exports}
    metric_files = [metric for metric in from_store if metric.camera not in superseded]

    if exports:
        logger.info(
            "AOL manifest: %d video-extraction export(s) for camera(s) %s",
            len(exports),
            ", ".join(sorted(superseded)),
        )
    if metric_files:
        logger.info(
            "AOL manifest: %d per-ROI metric file(s) across %d camera folder(s)",
            len(metric_files),
            len({metric.camera for metric in metric_files}),
        )
    if len(from_store) != len(metric_files):
        logger.info(
            "Ignoring %d per-ROI metric file(s) superseded by a video-extraction export.",
            len(from_store) - len(metric_files),
        )
    return exports, metric_files


def _match_camera(stem: str, camera_labels: list[str]) -> str | None:
    """Resolve a file stem to one of the session's cameras.

    The rule lives in :func:`avialsync.core.rig_naming.match_label`, because the
    import dialog answers the same question about a dropped pose file and two
    implementations of "is this file that camera's" would eventually disagree.
    """
    return match_label(stem, camera_labels)


def _add_root_videos(session_dir: Path, manifest: AOLManifest) -> None:
    """Add root-level camera MP4s to the manifest."""
    try:
        entries = list(session_dir.iterdir())
    except OSError:
        entries = []
    candidates = sorted(
        (
            child
            for child in entries
            if _safe_is_file(child)
            and not child.name.startswith(".")
            and child.suffix.lower() in _CAMERA_SUFFIXES
        ),
        key=lambda value: (value.stem.casefold(), value.suffix.lower() != ".mp4"),
    )
    root_videos: list[Path] = []
    seen: dict[str, Path] = {}
    for video in candidates:
        key = video.stem.casefold()
        previous = seen.get(key)
        if previous is not None:
            if previous.suffix.lower() == ".mp4" and video.suffix.lower() == ".avi":
                manifest.warnings.append(
                    f"Both {previous.name} and {video.name} share a camera stem; "
                    f"ignored {video.name}."
                )
                continue
        seen[key] = video
        root_videos.append(video)
    root_videos.sort()
    manifest.videos = root_videos
    manifest.camera_labels = [v.stem for v in root_videos]


def _camera_label_from_labeled(video_path: Path) -> str:
    """Extract camera label from a labeled video filename.

    Example: "FaceCam_eks_raw_models_labeled_default_sv_singleview_ens3.mp4"
    → "FaceCam"
    """
    stem = video_path.stem
    # The camera name is the first part before the first underscore
    # that matches a known camera naming pattern
    parts = stem.split("_")
    if parts:
        return parts[0]
    return stem


def _read_trial_config(path: Path) -> dict[str, object]:
    """Parse a simple YAML trial config without requiring PyYAML.

    Handles the flat key:value and one-level nested structure typical
    of AOL trial_config.yml files. A section written as a YAML *sequence*
    becomes a list, not a mapping: a skeleton branches, so ``head_bar`` is the
    first name of two edges at once, and folding those lines into one dict
    kept only the last of them — a rig lost its shoulders and one leg to a
    parser detail, with no error anywhere to say so.
    """
    config: dict[str, object] = {}
    current_key: str | None = None
    current_section: dict[str, object] | list[object] | None = None

    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                stripped = line.rstrip()
                if not stripped or stripped.lstrip().startswith("#"):
                    continue

                indent = len(line) - len(line.lstrip())
                if indent == 0:
                    key, _, value = stripped.partition(":")
                    if not _:
                        continue
                    current_key, current_section = key.strip(), None
                    if value.strip():
                        config[current_key] = _yaml_value(value.strip())
                        current_key = None
                elif current_key is not None:
                    current_section = _append_config_entry(
                        config, current_key, current_section, stripped.strip()
                    )
    except (OSError, UnicodeError) as exc:
        logger.warning("Could not read trial config %s: %s", path, exc)

    return config


def _append_config_entry(
    config: dict[str, object],
    section_key: str,
    section: dict[str, object] | list[object] | None,
    entry: str,
) -> dict[str, object] | list[object] | None:
    """Add one indented line to its section, creating it as list or mapping."""
    is_item = entry.startswith("-")
    if is_item:
        entry = entry[1:].strip()
    if section is None:
        section = [] if is_item else {}
        config[section_key] = section

    key, separator, value = entry.partition(":")
    if isinstance(section, list):
        if separator:
            section.append({key.strip(): _yaml_value(value.strip())})
        elif entry:
            section.append(_yaml_value(entry))
    elif separator:
        section[key.strip()] = _yaml_value(value.strip())
    return section


def _yaml_value(value: str) -> object:
    """Convert a simple YAML scalar to a Python value."""
    if value.lower() in ("true", "yes"):
        return True
    if value.lower() in ("false", "no"):
        return False
    try:
        return int(value)
    except ValueError:
        pass
    try:
        return float(value)
    except ValueError:
        pass
    return value


class AOLSessionSource(SessionSource):
    """Lay out an AOL multi-camera experiment folder as a session.

    This is the reference implementation of :class:`SessionSource`, and the
    reason that ABC exists: the layout below used to live inside
    ``engine/drop_worker.py``, which meant the application's own drop path
    imported one lab's format by name. Another rig with a comparable folder had
    no way in short of editing that file. Everything AOL-specific now lives
    here, and the drop path knows only "some plugin claims this directory".

    All timing is expressed on one axis. The encoder log is written as
    seconds-since-midnight UTC, so video and pose start epochs are rebased onto
    the same axis by subtracting the session's anchor epoch; do not
    "fix" that by adding the anchor to encoder timestamps instead, which shifts
    it by roughly 20 days.
    """

    @classmethod
    def display_name(cls) -> str:
        return "AOL Session"

    @classmethod
    def plugin_id(cls) -> str:
        return AOL_PLUGIN_ID

    @classmethod
    def settings(cls) -> tuple[Setting, ...]:
        return AOL_SETTINGS

    @classmethod
    def configure(cls, values: dict[str, Any]) -> None:
        configure_aol(values)

    @classmethod
    def find_partner(cls, epoch: float) -> PartnerSearch:
        """The microscope trial these cameras recorded, found by the camera start stamp."""
        return find_aol_partner(epoch)

    @classmethod
    def partner_targets(
        cls, match: PartnerSearch, loaded: Sequence[LoadedSource]
    ) -> list[tuple[str, float]]:
        return aol_partner_targets(match, loaded)

    @classmethod
    def can_open(cls, path: Path) -> float:
        return 1.0 if is_aol_session(path) else 0.0

    def scan(self, path: Path, registry: Any) -> SessionLayout:
        manifest = build_manifest(path)
        anchor_epoch = _anchor_epoch(manifest)
        session_epoch = _session_epoch(manifest, anchor_epoch)

        items: list[SessionItem] = []
        items.extend(_video_items(manifest, anchor_epoch, registry))
        items.extend(_eks_items(manifest, anchor_epoch))
        items.extend(_pose_2d_items(manifest, anchor_epoch, registry))
        items.extend(_video_extraction_items(manifest, anchor_epoch))
        items.extend(_metric_items(manifest, anchor_epoch))
        items.extend(_encoder_items(manifest))

        logger.info(
            "AOL session detected: %d items from %s (fps=%.1f)",
            len(items),
            path.name,
            manifest.camera_fps,
        )
        # Cameras stamped by the camera PC have a microscope trial to find.
        stamped = any(
            item.config.get("frame_timestamps_format") == "aol_relative_ms" for item in items
        )
        return SessionLayout(
            items=items,
            anchor_epoch=anchor_epoch,
            session_epoch=session_epoch,
            camera_fps=manifest.camera_fps,
            skeleton=manifest.skeleton,
            rotary=_rotary_hint(manifest),
            camera_corrections=_camera_corrections(),
            pairing=PairingHint(session_epoch, AOLSessionSource) if stamped else None,
            warnings=manifest.warnings,
        )


def _anchor_epoch(manifest: AOLManifest) -> float:
    """Return the session's UTC midnight anchor, or 0.0 when it declares none."""
    if not manifest.anchor_date:
        return 0.0
    try:
        anchor = datetime.datetime.strptime(manifest.anchor_date, "%Y-%m-%d")
    except ValueError:
        return 0.0
    return anchor.replace(tzinfo=datetime.UTC).timestamp()


def _rebased(start_epoch: float, anchor_epoch: float) -> float:
    """Move an absolute start epoch onto the session's seconds-since-midnight axis."""
    if anchor_epoch > 0.0 and start_epoch > 0.0:
        return start_epoch - anchor_epoch
    return start_epoch


def _session_epoch(manifest: AOLManifest, anchor_epoch: float) -> float:
    """When this recording began, in Unix time -- the session's master zero.

    The earliest camera start, because that is the instant a person means by
    "the start of the session"; the logs that run a fraction of a second either
    side of it land where they truly are, which is what a master clock is for.

    Declared here rather than derived from whichever source loads first: probes
    finish concurrently, so a derived zero would make the timeline's origin
    depend on disk timing, and two opens of one folder could number their
    timestamps differently.
    """
    if anchor_epoch <= 0.0:
        return 0.0
    starts = [epoch for epoch in manifest.video_start_epochs.values() if epoch > 0.0]
    starts.extend(epoch for epoch in manifest.camera_start_epochs.values() if epoch > 0.0)
    if not starts:
        return 0.0
    return float(min(starts))


def _absolute(rebased_start: float, anchor_epoch: float) -> float | None:
    """Undo :func:`_rebased`: a seconds-since-midnight start back to Unix time.

    The session's own axis is seconds since midnight, which is convenient for
    reading a log and useless as a declaration -- 34526 is equally a time of
    day and a nine-hour elapsed time, and nothing downstream can tell which.
    A source epoch is always absolute for exactly that reason.
    """
    if anchor_epoch <= 0.0:
        return None
    return float(anchor_epoch) + float(rebased_start)


def _start_epoch_for(manifest: AOLManifest, video: Path) -> float:
    for vid_path, epoch in manifest.video_start_epochs.items():
        if Path(vid_path).name.lower() == video.name.lower():
            return float(epoch)
    return 0.0


def _video_items(manifest: AOLManifest, anchor_epoch: float, registry: Any) -> list[SessionItem]:
    """Cameras, deferred to whatever loader can read the container."""
    items: list[SessionItem] = []
    for video in manifest.videos:
        loader_cls = registry.find_best_loader(video)
        if loader_cls is None:
            logger.warning("No loader found for AOL video %s", video.name)
            continue
        start_epoch = _rebased(_start_epoch_for(manifest, video), anchor_epoch)
        config: dict[str, Any] = {}
        camera_label = video.stem
        if video.parent.name == "labeled_videos":
            camera_label = _camera_label_from_labeled(video)
        timing_file = manifest.timing_files.get(camera_label)
        if timing_file is not None:
            config["frame_timestamps"] = str(timing_file)
            if timing_file.name.lower().endswith("relative times.txt"):
                config["frame_timestamps_format"] = "aol_relative_ms"
            config["start_time"] = 0.0
        elif manifest.camera_fps > 0:
            config["fps"] = manifest.camera_fps
        items.append(
            SessionItem(
                video,
                loader_cls,
                config,
                label=f"{video.name} — camera",
                # A container counts from its own first frame, so the instant
                # that frame was exposed is this file's zero. Declared rather
                # than pre-baked as `config["offset"]`: an offset in the config
                # is a placement the user then owns and must not touch, and it
                # showed up in the sidebar as a five-digit number to be nudged
                # around.
                source_epoch=_absolute(start_epoch, anchor_epoch),
            )
        )
    return items


def _is_exported_or_sidecar_csv(path: Path) -> bool:
    """Return whether *path* is an AvialSync sidecar or exported pose/prop CSV."""
    return (
        is_own_sidecar(path)
        or is_reprojected_pose_path(path)
        or is_prop_tracking_csv_path(path)
        or path.name.lower().endswith("_corrected.csv")
    )


def _eks_items(manifest: AOLManifest, anchor_epoch: float) -> list[SessionItem]:
    """3D triangulated pose, which drives the 3D view rather than a plot row."""
    from avialsync.loaders.aol_eks_loader import AOLEksLoader

    items: list[SessionItem] = []
    for eks_file in manifest.eks_files:
        if _is_exported_or_sidecar_csv(eks_file):
            continue
        start_epoch = _rebased(resolve_eks_start_epoch(eks_file, manifest), anchor_epoch)
        items.append(
            SessionItem(
                eks_file,
                AOLEksLoader,
                {
                    **({"fps": manifest.camera_fps} if manifest.camera_fps > 0.0 else {}),
                    "start_epoch": start_epoch,
                    "skeleton": manifest.skeleton,
                    "auto_resolved": True,
                    "_is_frame_indexed": True,
                    "role": "pose3d",
                },
                # Named by where it goes: one 3D file and one 2D file per camera
                # all end "_eks.csv", so the label states which view it drives.
                label=f"{eks_file.name} — 3D pose",
                coverage_group=VIDEO_DERIVED_COVERAGE_GROUP,
                source_epoch=anchor_epoch or None,
            )
        )
    return items


def _pose_2d_items(manifest: AOLManifest, anchor_epoch: float, registry: Any) -> list[SessionItem]:
    """Per-camera 2D pose, drawn over its own video and never plotted."""
    items: list[SessionItem] = []
    video_by_camera = {
        label: video for label, video in zip(manifest.camera_labels, manifest.videos, strict=False)
    }
    for track in manifest.pose_2d_tracks:
        overlay_video = video_by_camera.get(track.camera)
        if overlay_video is None:
            logger.warning(
                "Skipping 2D track %s: no video for camera %s", track.path.name, track.camera
            )
            continue
        loader_cls = registry.find_best_loader(track.path)
        if loader_cls is None:
            logger.warning("No loader found for 2D pose file %s", track.path.name)
            continue
        start_epoch = _rebased(_start_epoch_for(manifest, overlay_video), anchor_epoch)
        items.append(
            SessionItem(
                track.path,
                loader_cls,
                {
                    **({"fps": manifest.camera_fps} if manifest.camera_fps > 0.0 else {}),
                    "auto_resolved": True,
                    "_is_frame_indexed": True,
                    # The overlay draws points only. Pose exports carry ~9
                    # columns per body part (likelihood, ensemble medians and
                    # variances); importing all of them built a pyramid per
                    # derived column and froze the UI on a real session.
                    "coords": ["x", "y"],
                    "role": "overlay2d",
                    "overlay_video": str(overlay_video),
                    "overlay_camera": track.camera,
                    "overlay_label": track.model,
                    "overlay_is_ensemble": track.is_ensemble,
                },
                label=f"{track.path.name} — 2D pose over {track.camera}",
                coverage_group=VIDEO_DERIVED_COVERAGE_GROUP,
                # Frame-indexed against its own camera, so its zero is that
                # camera's first frame -- the same instant the video declares.
                source_epoch=_absolute(start_epoch, anchor_epoch),
            )
        )
    return items


def _video_extraction_items(manifest: AOLManifest, anchor_epoch: float) -> list[SessionItem]:
    """Exported ROI metrics, plotted like any other recorded signal.

    No ``role`` is set: unlike the pose exports sitting in the same recording
    folder, these are ordinary sensor traces and belong on plot rows.

    Both timing reference points are handed over rather than one resolved
    offset, because only the loader discovers which axis its file actually
    carries -- an absolute POSIX one needs the anchor subtracted, while a
    recording-relative one needs the camera's rebased start added, and telling
    them apart at scan time would mean opening every HDF5 file.

    Where the camera's own start is known, ``time_base`` asks for it to be the
    anchor. The export's ``absolute_times`` is true POSIX, converted from the
    camera's *local* wall clock at export time, while this session's axis is
    that wall clock read as seconds since midnight. On the reference
    session the two differ by exactly the site's UTC offset, which placed every
    ROI metric one hour before the video it came from. The camera start carries
    no time zone, so it is the one reference both sides already agree on.
    """
    from avialsync.loaders.aol_video_extraction_loader import (
        TIME_BASE_CAMERA_START,
        AOLVideoExtractionLoader,
    )

    items: list[SessionItem] = []
    for export in manifest.video_extraction_files:
        camera_epoch = _start_epoch_for_camera(manifest, export.camera)
        start_epoch = _rebased(camera_epoch, anchor_epoch)
        config: dict[str, Any] = {
            "anchor_epoch": anchor_epoch,
            "start_epoch": start_epoch,
            "auto_resolved": True,
        }
        if camera_epoch > 0.0:
            # Tested on the camera's own epoch, not on the rebased start: a
            # camera that began exactly at the anchor rebases to 0.0, which is
            # a real start rather than a missing one.
            config["time_base"] = TIME_BASE_CAMERA_START
        metrics = ", ".join(export.metrics) if export.metrics else "ROI metrics"
        items.append(
            SessionItem(
                export.path,
                AOLVideoExtractionLoader,
                config,
                label=f"{export.path.name} - {export.camera} {metrics}",
                coverage_group=VIDEO_DERIVED_COVERAGE_GROUP,
                # Whichever axis the file turns out to carry, the loader lands
                # it on this session's seconds-since-midnight one.
                source_epoch=anchor_epoch or None,
            )
        )
    return items


def _start_epoch_for_camera(manifest: AOLManifest, camera: str) -> float:
    return manifest.camera_start_epochs.get(camera, 0.0)


def _metric_items(manifest: AOLManifest, anchor_epoch: float) -> list[SessionItem]:
    """Extracted per-frame metrics (optical flow / motion index / etc.).

    No ``role`` is set: unlike pose data these are ordinary recorded
    signals, so they become plot rows just like the encoder trace.
    """
    from avialsync.loaders.aol_metric_loader import AOLMetricLoader

    items: list[SessionItem] = []
    for metric_file in manifest.metric_files:
        start_epoch = _rebased(_start_epoch_for_camera(manifest, metric_file.camera), anchor_epoch)
        items.append(
            SessionItem(
                metric_file.path,
                AOLMetricLoader,
                {
                    **({"fps": manifest.camera_fps} if manifest.camera_fps > 0.0 else {}),
                    "start_epoch": start_epoch,
                    "metric": metric_file.metric,
                    "auto_resolved": True,
                    "_is_frame_indexed": True,
                },
                label=(
                    f"{metric_file.path.name} — {metric_file.camera} "
                    f"{metric_file.metric.replace('_', ' ')}"
                ),
                coverage_group=VIDEO_DERIVED_COVERAGE_GROUP,
                # Emitted as `frame/fps + start_epoch`, which is rebased: this
                # file's axis counts from midnight.
                source_epoch=anchor_epoch or None,
            )
        )
    return items


def _hardware_number(hardware: object, key: str) -> float:
    """A positive number from ``trial_config.yml``'s hardware section, else 0.0."""
    if not isinstance(hardware, dict):
        return 0.0
    try:
        value = float(str(hardware.get(key, "")).strip().strip("'\""))
    except ValueError:
        return 0.0
    return value if value > 0 else 0.0


def _rotary_hint(manifest: AOLManifest) -> RotaryHint | None:
    """The running wheel the encoder turns, for the Add Wheel dialog.

    The encoder log's unwrapped angle is the channel; the wheel's bar count and
    radius come from ``hardware: wheel_bar_count / wheel_radius /
    wheel_radius_units`` in ``trial_config.yml`` when the lab has written them
    there, and are otherwise left for the user to enter once. The rig's wheel
    model (the built-in default, or the configured file) is the wheel's
    default transfer: it is applied when the wheel is placed.
    """
    from avialsync.loaders.aol_encoder_loader import ANGLE_CHANNEL

    if manifest.encoder_file is None:
        return None
    from avialsync.loaders import aol_rig
    from avialsync.loaders.aol_rotary_calibration import configured_fingerprint, configured_model

    try:
        proposal = configured_model()
    except (OSError, UnicodeError, RotaryCalibrationError) as error:
        manifest.warnings.append(f"Wheel calibration model was ignored: {error}")
        proposal = None
    # The rig's wheel geometry goes only with a model fitted on it (D-226).
    rig = proposal is not None and configured_fingerprint() == aol_rig.fingerprint()
    hardware = manifest.trial_config.get("hardware", {})
    units = (
        str(hardware.get("wheel_radius_units", "")).strip().strip("'\"")
        if isinstance(hardware, dict)
        else ""
    )
    return RotaryHint(
        channel=ANGLE_CHANNEL,
        source=manifest.encoder_file,
        bar_count=int(_hardware_number(hardware, "wheel_bar_count")),
        radius=_hardware_number(hardware, "wheel_radius"),
        units=units if units in ("mm", "cm", "m") else "",
        motion_model=None if proposal is None else proposal.motion_model,
        motion_sign=1.0 if proposal is None else proposal.sign,
        motion_default=proposal is not None,
        motion_source="" if proposal is None else proposal.source,
        geometry=aol_rig.rig_geometry() if rig else None,
        geometry_source=aol_rig.GEOMETRY_SOURCE if rig else "",
    )


def _camera_corrections() -> tuple[CameraCorrectionHint, ...]:
    """The rig's camera corrections; a calibration they were not fitted on ignores them."""
    from avialsync.loaders import aol_rig

    return aol_rig.camera_corrections()


def _encoder_items(manifest: AOLManifest) -> list[SessionItem]:
    """The rotary encoder trace, already on the session's own time axis."""
    from avialsync.loaders.aol_encoder_loader import CAMERA_START_KEY, AOLEncoderLoader

    if manifest.encoder_file is None:
        return []
    config: dict[str, Any] = {"auto_resolved": True}
    if manifest.anchor_date:
        config["anchor_date"] = manifest.anchor_date
    starts = [epoch for epoch in manifest.camera_start_epochs.values() if epoch > 0.0]
    anchor = _anchor_epoch(manifest)
    if starts and anchor > 0.0:
        # The counter resets on the cameras' first frame: time the encoder by
        # it, on the same seconds-since-midnight axis as the video (D-225).
        config[CAMERA_START_KEY] = _rebased(statistics.median(starts), anchor)
    return [
        SessionItem(
            manifest.encoder_file,
            AOLEncoderLoader,
            config,
            label=f"{manifest.encoder_file.name} — rotary encoder",
            # MATLAB writes HH:MM:SS:mmm and the loader keeps that axis, so
            # these timestamps count from midnight on the session's date. The
            # loader is right not to add the anchor itself; declaring it is how
            # the rest of the application finds out.
            source_epoch=_anchor_epoch(manifest) or None,
        )
    ]


def resolve_eks_start_epoch(eks_file: Path, manifest: AOLManifest) -> float:
    """Pick the camera start epoch a 3D EKS file should be timed against.

    The session-level file is literally named ``_eks.csv``, so its leading name
    token is empty -- and an empty token is a substring of every video name.
    Matching on it silently bound the file to whichever video came first. Blank
    tokens are ignored here, and a file that identifies no camera falls back to
    the earliest camera start with a log line rather than an arbitrary one.
    """
    epochs = manifest.video_start_epochs
    if not epochs:
        return 0.0

    tokens = [
        token
        for token in (eks_file.name.split("_")[0], eks_file.parent.name.split("_")[0])
        if token
    ]
    for token in tokens:
        for vid_path, epoch in epochs.items():
            if token.lower() in Path(vid_path).name.lower():
                return float(epoch)

    earliest = min(epochs.values())
    logger.info(
        "3D EKS file %s names no camera; timing it from the earliest camera start (%.3f).",
        eks_file.name,
        earliest,
    )
    return float(earliest)
