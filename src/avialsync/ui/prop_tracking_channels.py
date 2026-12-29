"""Managed derived-channel cache lifecycle, live plotting, and sensor/clock snapshots for props."""

from __future__ import annotations

import dataclasses
import uuid
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING

import numpy as np
from PySide6.QtCore import QThread, QTimer

from avialsync.core import cache_store
from avialsync.core.cache import SOURCES_DIR, cache_root
from avialsync.core.channel_reader import ChannelKey, MappedChannelReader
from avialsync.core.channel_store import columns_intact
from avialsync.core.commands import SetChannelVisibleCommand
from avialsync.core.inspection import SourceInspection
from avialsync.core.physical_props import BallProp, BeltProp, PhysicalProp
from avialsync.core.prop_tracking_export import is_prop_tracking_3d_csv
from avialsync.core.prop_tracking_selection import sanitize_feature_token
from avialsync.core.sidecar_names import on_disk
from avialsync.core.timeline import TimeMap
from avialsync.core.wheel import Wheel
from avialsync.engine.export_worker import ReaderReference
from avialsync.engine.prop_tracking_job import DerivedPropChannelsWorker
from avialsync.ui import prop_context
from avialsync.ui.i18n import tr
from avialsync.ui.job_manager import on_ui_thread

if TYPE_CHECKING:
    from avialsync.ui.main_window import MainWindow

__all__ = [
    "DERIVED_SOURCE_PREFIX",
    "cleanup_derived_prop_channels",
    "derived_source_id",
    "disambiguated_prop_slugs",
    "is_prop_explicitly_active",
    "on_derived_channel_closed",
    "plot_derived_prop_channels",
    "pose_3d_clock",
    "reader_ref_for",
    "refresh_derived_for_source",
    "schedule_derived_prop_refresh",
    "sensor_bindings",
    "video_timing_snapshot",
]

DERIVED_SOURCE_PREFIX = "prop_derived:"


def derived_source_id(prop_name: str) -> str:
    """Return the exact non-lossy PlotPane ``source_id`` for *prop_name*."""
    return f"{DERIVED_SOURCE_PREFIX}{prop_name}"


def cleanup_derived_prop_channels(
    window: MainWindow,
    prop_name: str | None = None,
) -> None:
    """Close plotted derived-channel readers and remove their managed cache entries."""
    tracked: dict[str, Path] = getattr(window.props_app, "_derived_cache_dirs", {})
    dirs: list[Path] = []
    if prop_name is None:
        dirs.extend(tracked.values())
        tracked.clear()
        exact_sid: str | None = None
    else:
        prev = tracked.pop(prop_name, None)
        if prev is not None:
            dirs.append(prev)
        exact_sid = derived_source_id(prop_name)

    if hasattr(window, "plot_pane"):
        for row in list(window.plot_pane.channels):
            sid = row.reader.source_id
            matches = (
                sid.startswith(DERIVED_SOURCE_PREFIX) if exact_sid is None else sid == exact_sid
            )
            if matches and row.reader.cache_dir not in dirs:
                dirs.append(row.reader.cache_dir)

    seen: set[Path] = set()
    for cdir in dirs:
        if cdir in seen:
            continue
        seen.add(cdir)
        if hasattr(window, "plot_pane"):
            window.plot_pane.remove_channels(cdir)
        cache_store.remove_entries([cache_store.CacheEntry(cdir, "")])

    if hasattr(window, "_channel_units"):
        stale_keys = [
            key
            for key in window._channel_units
            if (
                key.source_id.startswith(DERIVED_SOURCE_PREFIX)
                if exact_sid is None
                else key.source_id == exact_sid
            )
        ]
        for key in stale_keys:
            del window._channel_units[key]


def _bump_derived_revision(window: MainWindow, prop_name: str) -> int:
    revs: dict[str, int] = getattr(window.props_app, "_derived_revisions", None)  # type: ignore[assignment]
    if revs is None:
        revs = {}
        window.props_app._derived_revisions = revs  # type: ignore[attr-defined]
    nxt = revs.get(prop_name, 0) + 1
    revs[prop_name] = nxt
    return nxt


def _current_derived_revision(window: MainWindow, prop_name: str) -> int:
    revs: dict[str, int] = getattr(window.props_app, "_derived_revisions", {})
    return revs.get(prop_name, 0)


def on_derived_channel_closed(window: MainWindow, source_id: str, channel: str) -> bool:
    """Record an undoable visibility command when closing a plotted derived row."""
    if not source_id.startswith((DERIVED_SOURCE_PREFIX, "physical_pose:")):
        return False
    window._record(SetChannelVisibleCommand(source_id=source_id, channel=channel, visible=False))
    return True


def _apply_plotted_derived_channels(
    window: MainWindow,
    expected_name: str,
    generation: int,
    revision: int,
    sid: str,
    cdir: str,
    channels: list[str],
    units: dict[str, str],
    *,
    quiet: bool = False,
    preserved_visibility: dict[str, bool] | None = None,
    preserved_pins: set[str] | None = None,
) -> None:
    cpath = Path(cdir)
    if (
        generation != window.session_runtime.generation
        or revision != _current_derived_revision(window, expected_name)
        or window.props_app.store.get(expected_name) is None
    ):
        cache_store.remove_entries([cache_store.CacheEntry(cpath, "")])
        return
    cleanup_derived_prop_channels(window, expected_name)
    window.props_app._derived_cache_dirs[expected_name] = cpath
    window.plot_pane.load_channels(
        cpath, list(channels), 0.0, 0.0, source_id=sid, visibility=preserved_visibility
    )
    if preserved_pins:
        window.plot_pane.apply_pinned_channels(
            [{"source_id": sid, "channel": ch} for ch in channels if ch in preserved_pins]
        )
        for ch in channels:
            if ch in preserved_pins:
                window.plot_pane.set_channel_pinned(ChannelKey(sid, str(ch)), True)
    scoped: dict[ChannelKey | str, str] = {
        ChannelKey(sid, str(ch)): str(u) for ch, u in units.items() if u
    }
    if scoped:
        window._channel_units.update({k: u for k, u in scoped.items() if isinstance(k, ChannelKey)})
        window.plot_pane.set_channel_units(scoped)
    window._recompute_bounds()
    if not quiet:
        window.notifications.show_success(
            tr("Plotted {n} derived channel(s) for '{name}'.").format(
                n=len(channels), name=expected_name
            )
        )


def plot_derived_prop_channels(window: MainWindow, prop_name: str, *, quiet: bool = False) -> bool:
    """Compute and plot *prop_name*'s derived kinematic channels via a background worker."""
    from avialsync.ui.prop_tracking_export import (
        _default_3d_folder,
        derived_prefix_for_window,
        derived_specs_for_window,
        resolve_3d_prop_job,
    )

    prop = window.props_app.store.get(prop_name)
    if prop is None or not derived_specs_for_window(window, prop):
        if not quiet:
            window.notifications.show_warning(
                tr("This prop has no motion-derived channels to plot.")
            )
        else:
            cleanup_derived_prop_channels(window, prop_name)
        return False
    job = resolve_3d_prop_job(
        window, prop, target=Path("."), selected_features=(), include_derived=True
    )
    if job is None:
        if quiet:
            cleanup_derived_prop_channels(window, prop.name)
        else:
            window.notifications.show_warning(
                tr("Load a camera video or 3D tracking source to time derived prop channels.")
            )
        return False

    sid = derived_source_id(prop.name)
    preserved_vis: dict[str, bool] | None = None
    preserved_pins: set[str] | None = None
    if quiet and hasattr(window, "plot_pane"):
        existing = [row for row in window.plot_pane.channels if row.reader.source_id == sid]
        if existing:
            preserved_vis = {row.name: row.visible for row in existing}
            preserved_pins = {row.name for row in existing if row.pinned}

    revision = _bump_derived_revision(window, prop.name)
    cleanup_derived_prop_channels(window, prop.name)
    slug = derived_prefix_for_window(window, prop) or sanitize_feature_token(prop.name, "prop")
    cache_dir = cache_root() / SOURCES_DIR / f"prop-derived-{slug}-{uuid.uuid4().hex[:12]}"
    cache_src = (
        job.provenance_sources[0]
        if job.provenance_sources
        else (_default_3d_folder(window) / f"{slug}.prop")
    )
    job = dataclasses.replace(job, cache_source=cache_src)
    expected_name = prop.name
    generation = window.session_runtime.generation
    worker = DerivedPropChannelsWorker(sid, cache_dir, job)

    def _on_done(out_sid: str, cdir: str, channels: list, units: dict) -> None:
        _apply_plotted_derived_channels(
            window,
            expected_name,
            generation,
            revision,
            out_sid,
            cdir,
            channels,
            units,
            quiet=quiet,
            preserved_visibility=preserved_vis,
            preserved_pins=preserved_pins,
        )

    def _on_err(msg: str) -> None:
        if generation == window.session_runtime.generation and not quiet:
            window.notifications.show_error(
                tr("Could not compute derived prop channels"), details=msg
            )

    def _wire(_thread: QThread) -> None:
        worker.finished.connect(on_ui_thread(_on_done, window))
        worker.error.connect(on_ui_thread(_on_err, window))

    window._run_job(worker, label=tr("Computing derived prop channels"), configure=_wire)
    return True


def _has_plotted_derived(window: MainWindow, prop_name: str) -> bool:
    tracked: dict[str, Path] = getattr(window.props_app, "_derived_cache_dirs", {})
    if prop_name in tracked:
        return True
    sid = derived_source_id(prop_name)
    return hasattr(window, "plot_pane") and any(
        row.reader.source_id == sid for row in window.plot_pane.channels
    )


def schedule_derived_prop_refresh(window: MainWindow, prop_name: str) -> None:
    """Coalesce a quiet recomputation for *prop_name* when its derived traces are plotted."""
    if not _has_plotted_derived(window, prop_name):
        return
    pending: set[str] | None = getattr(window.props_app, "_pending_derived_refresh", None)
    if pending is None:
        pending = set()
        window.props_app._pending_derived_refresh = pending  # type: ignore[attr-defined]
    was_empty = not pending
    pending.add(prop_name)
    if not was_empty:
        return

    def _flush() -> None:
        names = sorted(pending)
        pending.clear()
        for name in names:
            if window.props_app.store.get(name) is not None:
                plot_derived_prop_channels(window, name, quiet=True)
            else:
                cleanup_derived_prop_channels(window, name)

    QTimer.singleShot(0, window, _flush)


def refresh_derived_for_source(
    window: MainWindow, source_id: str, *, force_all: bool = False
) -> None:
    """Recompute any plotted derived prop channels whose motion or clock depends on *source_id*."""
    tracked: dict[str, Path] = getattr(window.props_app, "_derived_cache_dirs", {})
    has_any = bool(tracked) or (
        hasattr(window, "plot_pane")
        and any(
            row.reader.source_id.startswith(DERIVED_SOURCE_PREFIX)
            for row in window.plot_pane.channels
        )
    )
    if not has_any:
        return
    is_camera = source_id in window.video_grid.pane_paths()
    is_pose_3d = source_id in window._pose_3d_sources
    for prop in window.props_app.store:
        if not _has_plotted_derived(window, prop.name):
            continue
        binding = getattr(prop, "binding", None)
        bound_sid = getattr(binding, "source_id", None)
        if force_all or bound_sid == source_id or is_camera or is_pose_3d:
            schedule_derived_prop_refresh(window, prop.name)


def _is_reimported_prop_3d_source(source_id: str) -> bool:
    disk = on_disk(source_id)
    return is_prop_tracking_3d_csv(disk) or is_prop_tracking_3d_csv(Path(source_id))


def pose_3d_clock(
    window: MainWindow,
) -> tuple[ReaderReference | None, float, float, Path | None]:
    """Snapshot the active 3D pose stream's clock reader, nominal fps, and epoch."""
    for source_id in sorted(window._pose_3d_sources):
        if _is_reimported_prop_3d_source(source_id):
            continue
        readers = window._pose_3d_sources.get(source_id, [])
        first = next((r for r in readers if isinstance(r, MappedChannelReader)), None)
        if first is None:
            continue
        ins = window._inspections.get(source_id)
        cfg = ins.import_config if isinstance(ins, SourceInspection) else {}
        fps = float(cfg.get("fps", 0.0))
        start_epoch = float(cfg.get("start_epoch", 0.0))
        disk = on_disk(source_id)
        return (
            ReaderReference.from_reader(first),
            fps,
            start_epoch,
            disk if disk.exists() else None,
        )
    return None, 0.0, 0.0, None


def video_timing_snapshot(
    window: MainWindow, video: str | None
) -> tuple[Path | None, np.ndarray | None, TimeMap]:
    """Copy a loaded camera video's path, presentation timestamps, and TimeMap."""
    if not video:
        return None, None, TimeMap()
    raw = window._video_frame_times.get(video)
    frame_times = (
        np.asarray(raw, dtype=np.float64).copy() if raw is not None and len(raw) > 0 else None
    )
    tmap = window.video_grid.time_map_for(video)
    if tmap is not None:
        v_tmap = tmap.copy()
    elif video in window._video_time_mappings:
        off, drift = window._video_time_mappings[video]
        v_tmap = TimeMap(offset=off, drift_ms_per_hour=drift)
    else:
        v_tmap = TimeMap()
    disk = on_disk(video)
    return (disk if disk.is_file() else None), frame_times, v_tmap


def _unplotted_source_time_map(window: MainWindow, source_id: str, cache: Path) -> TimeMap:
    tmap = window.plot_pane.source_time_map(cache)
    if tmap is not None:
        return tmap.copy()
    pose_readers = window._pose_3d_sources.get(source_id, [])
    first_pose = next((r for r in pose_readers if isinstance(r, MappedChannelReader)), None)
    if first_pose is not None:
        return first_pose.time_map.copy()
    if source_id in window._tracking_plot_sources:
        _c, _chs, off, drift = window._tracking_plot_sources[source_id]
        resolved = TimeMap(offset=off, drift_ms_per_hour=drift)
    elif source_id in window._pending_sensor_mappings:
        off, drift = window._pending_sensor_mappings[source_id]
        resolved = TimeMap(offset=off, drift_ms_per_hour=drift)
    elif source_id in window._recorded_mappings:
        off, drift = window._recorded_mappings[source_id]
        resolved = TimeMap(offset=off, drift_ms_per_hour=drift)
    else:
        resolved = TimeMap()
    if source_id in window._pending_exact_mappings:
        ex_master, ex_source = window._pending_exact_mappings[source_id]
        resolved.set_exact_mapping(ex_master, ex_source)
    return resolved


def reader_ref_for(window: MainWindow, source_id: str, channel: str) -> ReaderReference | None:
    """Resolve a worker-safe :class:`ReaderReference` for a plotted or unplotted channel."""
    cache = window._sensor_cache_dirs.get(source_id) or window._pose_cache_dirs.get(source_id)
    if cache is None:
        return None
    reader = window.plot_pane.reader_for(cache, channel)
    if reader is not None:
        return ReaderReference.from_reader(reader)
    if not columns_intact(cache, channel, [1]):
        return None
    return ReaderReference(
        cache_dir=cache,
        channel_id=channel,
        time_map=_unplotted_source_time_map(window, source_id, cache),
        source_id=source_id,
    )


def sensor_bindings(
    window: MainWindow, prop: PhysicalProp
) -> tuple[
    ReaderReference | None,
    tuple[ReaderReference, ReaderReference, ReaderReference, ReaderReference] | None,
    float | None,
    Path | None,
]:
    """Snapshot bound encoder, belt displacement, or ball quaternion channel readers."""
    if isinstance(prop, Wheel) and prop.binding is not None:
        ref = reader_ref_for(window, prop.binding.source_id, prop.binding.channel)
        ref_t = prop_context.reference_time(window, prop)
        disk = on_disk(prop.binding.source_id)
        return ref, None, ref_t, (disk if disk.exists() else None)
    if isinstance(prop, BeltProp) and prop.binding is not None:
        ref = reader_ref_for(window, prop.binding.source_id, prop.binding.channel)
        ref_t = prop_context.frame_master_time(window, prop, prop.binding.reference_frame)
        disk = on_disk(prop.binding.source_id)
        return ref, None, ref_t, (disk if disk.exists() else None)
    if isinstance(prop, BallProp) and prop.binding is not None:
        r0, r1, r2, r3 = (
            reader_ref_for(window, prop.binding.source_id, prop.binding.channels[0]),
            reader_ref_for(window, prop.binding.source_id, prop.binding.channels[1]),
            reader_ref_for(window, prop.binding.source_id, prop.binding.channels[2]),
            reader_ref_for(window, prop.binding.source_id, prop.binding.channels[3]),
        )
        q_tuple = (
            (r0, r1, r2, r3)
            if r0 is not None and r1 is not None and r2 is not None and r3 is not None
            else None
        )
        ref_t = prop_context.frame_master_time(window, prop, prop.binding.reference_frame)
        disk = on_disk(prop.binding.source_id)
        return None, q_tuple, ref_t, (disk if disk.exists() else None)
    return None, None, None, None


def disambiguated_prop_slugs(props: Sequence[PhysicalProp]) -> dict[str, str]:
    """Assign collision-free sanitized filename slugs when distinct prop names normalize alike."""
    used: set[str] = set()
    slugs: dict[str, str] = {}
    for prop in props:
        base = sanitize_feature_token(prop.name, "prop")
        candidate = base
        suffix = 2
        while candidate in used:
            candidate = f"{base}_{suffix}"
            suffix += 1
        used.add(candidate)
        slugs[prop.name] = candidate
    return slugs


def is_prop_explicitly_active(window: MainWindow, prop: PhysicalProp) -> bool:
    """Return whether *prop* has explicit feature picks, bindings, visual frames, or plots."""
    if prop.name in window.prop_tracking_selection.to_dict():
        return True
    if prop.name in getattr(window.props_app, "_derived_cache_dirs", {}):
        return True
    if getattr(prop, "binding", None) is not None or bool(getattr(prop, "visual_frames", ())):
        return True
    return hasattr(window, "plot_pane") and any(
        row.reader.source_id == f"{DERIVED_SOURCE_PREFIX}{prop.name}"
        for row in window.plot_pane.channels
    )
