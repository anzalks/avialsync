"""Background worker for scanning dropped files and classifying candidates.

Format-neutral by construction. A dropped directory is offered to the
registered :class:`~avialsync.core.source.SessionSource` plugins first; if one
claims it, that plugin decides what the folder contains. Nothing here knows any
lab's folder layout, and adding support for one must not require editing this
file.
"""

import dataclasses
import logging
from collections.abc import Sequence
from pathlib import Path
from weakref import WeakKeyDictionary

from PySide6.QtCore import QObject, Signal, Slot

from avialsync.core.prop_tracking_export import is_prop_tracking_csv_path
from avialsync.core.registry import LoaderRegistry, is_own_sidecar
from avialsync.core.reprojected_pose_export import is_reprojected_pose_path
from avialsync.core.source import (
    SessionItem,
    SessionLayout,
    SessionSource,
    TimeSeriesSource,
    VideoSource,
)

logger = logging.getLogger(__name__)

#: Candidate-config key naming the readers tied for a file; the review asks.
TIED_KEY = "_tied_loaders"

_FRAME_INDEXED_MEMO: WeakKeyDictionary[type, tuple[object, bool]] = WeakKeyDictionary()


def loader_is_frame_indexed(loader_class: type | None) -> bool:
    """Return whether *loader_class* is frame-indexed, memoized per class."""
    if (
        loader_class is None
        or not isinstance(loader_class, type)
        or not issubclass(loader_class, TimeSeriesSource)
    ):
        return False
    method = getattr(loader_class, "is_frame_indexed", None)
    if method is TimeSeriesSource.is_frame_indexed:
        return False
    cached = _FRAME_INDEXED_MEMO.get(loader_class)
    if cached is not None and cached[0] is method:
        return cached[1]
    try:
        result = bool(loader_class().is_frame_indexed())
    except Exception as exc:  # noqa: BLE001 - loader boundary
        logger.debug("Failed to probe %s: %s", loader_class, exc)
        result = False
    _FRAME_INDEXED_MEMO[loader_class] = (method, result)
    return result


def _pair_dropped_camera_timings(
    candidates: list[tuple[Path, type | None, dict | None]],
) -> list[tuple[Path, type | None, dict | None]]:
    """Attach co-dropped camera frame-timing files onto their video candidates."""
    from avialsync.loaders.camera_timing import candidate_timing_paths, read_camera_frame_timing

    by_path = {path: idx for idx, (path, _, _) in enumerate(candidates)}
    consumed: set[Path] = set()
    updated = list(candidates)
    for idx, (path, loader_cls, cfg) in enumerate(candidates):
        if (
            loader_cls is None
            or not isinstance(loader_cls, type)
            or not issubclass(loader_cls, VideoSource)
            or (cfg and "frame_timestamps" in cfg)
        ):
            continue
        for sidecar in candidate_timing_paths(path):
            if sidecar not in by_path or sidecar in consumed:
                continue
            timing = read_camera_frame_timing(sidecar, explicit=False)
            if timing is None:
                continue
            merged = dict(cfg or {})
            merged["frame_timestamps"] = str(sidecar)
            merged["frame_timestamps_unit"] = timing.unit
            if timing.unit == "aol_relative_ms":
                merged["frame_timestamps_format"] = "aol_relative_ms"
            updated[idx] = (path, loader_cls, merged)
            consumed.add(sidecar)
            break
    return [item for item in updated if item[0] not in consumed]


class DropScanWorker(QObject):
    """Scan dropped paths for importable sources off the UI thread."""

    #: candidates, session layout (empty when no plugin claimed a folder)
    finished = Signal(list, object)
    session_found = Signal(str)
    error = Signal(str)
    cancelled = Signal()

    def __init__(
        self,
        paths: list[Path],
        registry: LoaderRegistry,
        loaded: Sequence[SessionItem] = (),
    ) -> None:
        super().__init__()
        self._paths = paths
        self._registry = registry
        # What is already open, so a drop can be laid out against it.
        self._loaded = list(loaded)
        self._is_cancelled = False
        self._layout = SessionLayout()

    def cancel(self) -> None:
        self._is_cancelled = True

    @Slot()
    def run(self) -> None:
        try:
            all_candidates, paths = self._scan_together(self._paths)

            for path in paths:
                if self._is_cancelled:
                    break
                all_candidates.extend(self._collect_drop_candidates(path))

            if self._is_cancelled:
                self.cancelled.emit()
            else:
                self.finished.emit(_pair_dropped_camera_timings(all_candidates), self._layout)

        except Exception as e:
            logger.exception("Error scanning drop candidates")
            self.error.emit(str(e))

    def _collect_drop_candidates(self, path: Path) -> list[tuple[Path, type | None, dict | None]]:
        """Collect paths and their best-guess loaders recursively, avoiding session files."""
        if path.suffix.lower() == ".avv":
            self.session_found.emit(str(path))
            return []

        # A directory may *be* a recording rather than merely contain files, and
        # a file may be a whole session -- an NWB file holds a session's time
        # series, imaging and videos in one. Ask the session plugins
        # before falling back to per-file scanning.
        session_candidates = self._scan_session(path)
        if session_candidates is not None:
            return session_candidates

        loader_class = self._registry.find_best_loader(path)

        if loader_class is not None:
            loader_is_frame_indexed(loader_class)
            tied = self._registry.tied_loaders(path)
            if tied:
                # Several readers are equally sure: the review makes the user
                # choose rather than letting registration order decide.
                return [(path, loader_class, {TIED_KEY: [cls.display_name() for cls in tied]})]
            return [(path, loader_class, None)]

        candidates = []
        if path.is_dir():
            session_files = list(path.glob("*.avv"))
            if session_files:
                return self._collect_drop_candidates(session_files[0])
            for child in path.iterdir():
                if self._is_cancelled:
                    break
                if child.name.startswith("."):
                    continue
                if (
                    is_own_sidecar(child)
                    or is_prop_tracking_csv_path(child)
                    or is_reprojected_pose_path(child)
                ):
                    # Also ours: a corrections file is a CSV, so without this a
                    # folder the user has corrected offers to import the
                    # corrections back as a data source beside the pose file
                    # they belong to.
                    continue
                candidates.extend(self._collect_drop_candidates(child))
        else:
            candidates.append((path, None, None))

        return candidates

    def _scan_together(
        self, paths: list[Path]
    ) -> tuple[list[tuple[Path, type | None, dict | None]], list[Path]]:
        """Let session plugins lay out several dropped paths as one recording.

        Returns the candidates of every layout claimed this way and the paths
        left for scanning one at a time. A plugin that fails here is reported
        and the paths fall through, exactly as for :meth:`_scan_session`.
        """
        candidates: list[tuple[Path, type | None, dict | None]] = []
        for session_cls in self._registry.sessions():
            if self._is_cancelled or not paths:
                break
            try:
                claimed = session_cls().scan_together(paths, self._loaded, self._registry)
            except Exception as error:  # noqa: BLE001 - plugin boundary
                logger.exception("Session plugin %s failed on a drop", session_cls.__name__)
                self._registry.plugin_errors.append(
                    (session_cls.display_name(), f"scan failed: {type(error).__name__}: {error}")
                )
                continue
            if claimed is None:
                continue
            layout, used = claimed
            self._adopt(session_cls, layout, ", ".join(path.name for path in used))
            for item in layout.items:
                loader_is_frame_indexed(item.loader)
            candidates += [(item.path, item.loader, item.config) for item in layout.items]
            paths = [path for path in paths if path not in used]
        return candidates, paths

    def _adopt(self, session_cls: type[SessionSource], layout: SessionLayout, name: str) -> None:
        """Keep the first claiming session's settings; later ones only add items."""
        # Session-wide settings — the wall-clock anchor above all — describe one
        # recording, and the drop reports exactly one set of them. The first
        # session to claim keeps them: dropping two folders at once used to leave
        # whichever happened to be scanned last owning the timeline's anchor,
        # which is arbitrary, and silent. Their *items* all still load.
        if self._layout.items or self._layout.anchor_epoch:
            logger.info(
                "%s also laid out %s; its items load, but the timeline keeps the first "
                "session's settings (anchor_epoch=%.3f). Drop one session at a time to "
                "read wall clock from this one.",
                session_cls.display_name(),
                name,
                self._layout.anchor_epoch,
            )
            self._layout = dataclasses.replace(
                self._layout,
                items=[*self._layout.items, *layout.items],
                warnings=[*self._layout.warnings, *layout.warnings],
            )
        else:
            self._layout = layout

    def _scan_session(self, path: Path) -> list[tuple[Path, type | None, dict | None]] | None:
        """Lay out *path* with the session plugin that claims it, if any.

        Returns ``None`` when no plugin claims the directory, so the caller
        falls back to scanning its files individually. A plugin that claims the
        folder but then fails is reported and also falls back: a broken session
        scanner must not make the folder unopenable.
        """
        session_cls = self._registry.find_best_session(path)
        if session_cls is None:
            return None
        try:
            layout = session_cls().scan(path, self._registry)
        except Exception as error:  # noqa: BLE001 - plugin boundary
            logger.exception("Session plugin %s failed on %s", session_cls.__name__, path)
            # Named as the user knows it: Diagnostics is read by whoever
            # installed the plugin, not by whoever wrote its class.
            self._registry.plugin_errors.append(
                (session_cls.display_name(), f"scan failed: {type(error).__name__}: {error}")
            )
            return None

        tied = self._registry.tied_sessions(path)
        if tied:
            names = ", ".join(cls.display_name() for cls in tied)
            layout = dataclasses.replace(
                layout,
                warnings=[
                    *layout.warnings,
                    f"{names} all claim {path.name}; {session_cls.display_name()} laid it out. "
                    "Switch the others off in File → Plugins to choose.",
                ],
            )
        self._adopt(session_cls, layout, path.name)
        for item in layout.items:
            loader_is_frame_indexed(item.loader)
        return [(item.path, item.loader, item.config) for item in layout.items]
