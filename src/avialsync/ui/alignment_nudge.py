"""Keyboard nudging across video, 2P imaging, and single-sensor recordings."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

import numpy as np

from avialsync.core.pyramid import PyramidReader
from avialsync.core.video_timing import frame_index_at
from avialsync.ui import imaging_integration
from avialsync.ui.controllers import sources_controller
from avialsync.ui.i18n import tr

if TYPE_CHECKING:
    from avialsync.ui.main_window import MainWindow


def can_nudge_alignment(window: MainWindow) -> bool:
    """Return whether any loaded video, imaging stack, or sensor can be nudged."""
    return bool(
        window.video_grid.pane_paths()
        or window.imaging_pane.source_paths()
        or window._sensor_cache_dirs
    )


def _imaging_step(window: MainWindow, path: str, direction: int) -> float:
    """One imaging frame of *path* in master seconds at the current playhead."""
    info = window.imaging_pane.metadata_for(path)
    frames = np.asarray(info.frame_times, dtype=np.float64)
    mapping = window.imaging_pane.source_config(path)[2]
    if len(frames) > 1:
        idx = frame_index_at(frames, mapping.to_source(window.clock.state.t))
        other = max(0, min(idx + direction, len(frames) - 1))
        if other == idx:
            other = max(0, min(idx - direction, len(frames) - 1))
        dt = abs(mapping.to_master(float(frames[other])) - mapping.to_master(float(frames[idx])))
        if dt > 0:
            return dt * (1.0 + mapping.drift_ms_per_hour / 3_600_000.0)
    if info.tail_duration > 0:
        return float(info.tail_duration)
    return 1.0 / 30.0


def _sensor_step(window: MainWindow, path: str) -> float:
    """One sample period of *path* in seconds, defaulting to 1 ms."""
    cache_dir = window._sensor_cache_dirs.get(path)
    if cache_dir is not None:
        for ch in window.plot_pane.channels:
            if ch.reader.cache_dir == cache_dir:
                times = ch.reader.source_reader.mapped_columns()[0]
                if len(times) > 1:
                    diffs = np.diff(times[: min(len(times), 2048)])
                    pos = diffs[np.isfinite(diffs) & (diffs > 0)]
                    if len(pos):
                        return float(np.median(pos))
        for p_cache, ch_name, _tm, _sid, _vis in window.plot_pane._pending_rows:
            if p_cache == cache_dir:
                reader = PyramidReader(cache_dir, ch_name)
                times = reader.mapped_columns()[0]
                if len(times) > 1:
                    diffs = np.diff(times[: min(len(times), 2048)])
                    pos = diffs[np.isfinite(diffs) & (diffs > 0)]
                    if len(pos):
                        return float(np.median(pos))
    return 0.001


def nudge_non_video_alignment(window: MainWindow, direction: int) -> bool:
    """Nudge an active imaging stack or sole sensor source when no camera is focused."""
    video_paths = window.video_grid.pane_paths()
    imaging_paths = window.imaging_pane.source_paths()
    if imaging_paths and (not video_paths or not window.imaging_pane.isHidden()):
        chosen = str(window.imaging_pane.source_choice.currentData() or "")
        target = (
            chosen
            if chosen in imaging_paths
            else (imaging_paths[0] if len(imaging_paths) == 1 else "")
        )
        if target:
            step = _imaging_step(window, target, direction)
            offset, drift = window._recorded_mappings.get(target, (0.0, 0.0))
            new_offset = offset + direction * step
            imaging_integration.change_mapping(window, target, new_offset, drift)
            window.imaging_pane.set_cursor(window.clock.state.t)
            window.transport.set_status(
                tr("{name} offset {offset:+.3f} s ({direction:+d} frame)").format(
                    name=Path(target).name, offset=new_offset, direction=direction
                ),
                "info",
            )
            return True

    if video_paths:
        return False

    sensor_paths = list(window._sensor_cache_dirs)
    if len(sensor_paths) == 1:
        target = sensor_paths[0]
        step = _sensor_step(window, target)
        offset, drift = window._recorded_mappings.get(target, (0.0, 0.0))
        new_offset = offset + direction * step
        window.sidebar.set_sensor_mapping(target, new_offset, drift)
        sources_controller.on_sensor_mapping_changed(window, target, new_offset, drift)
        window.transport.set_status(
            tr("{name} offset {offset:+.4f} s ({direction:+d} sample)").format(
                name=Path(target).name, offset=new_offset, direction=direction
            ),
            "info",
        )
        return True
    if len(sensor_paths) > 1:
        window.notifications.show_warning(
            tr(
                "More than one sensor source is loaded — adjust its offset in Sources "
                "or Align recordings…."
            )
        )
        return True
    return False
