"""Rule 8 staging for optical prop CSVs, articulated ROI templates, and edited pose sampling."""

from __future__ import annotations

import csv
import dataclasses
import json
import shutil
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np

from avialsync.core.artifact_provenance import companion_path
from avialsync.core.classical_csv_writer import write_event_timeseries_csv
from avialsync.core.physical_props import BeltBinding, BeltProp
from avialsync.core.prop_context import PropContext
from avialsync.core.pyramid import PyramidReader
from avialsync.core.rois import rasterize_roi
from avialsync.ui.controllers import identity_controller

if TYPE_CHECKING:
    from avialsync.ui.main_window import MainWindow

__all__ = [
    "articulated_templates_for",
    "ball_quaternion_columns",
    "cleanup_all_staged_optical_csvs",
    "discard_staged_optical_csv",
    "operant_background_mask",
    "publish_accepted_optical_csv",
    "read_edited_2d_pose",
    "read_edited_3d_pose",
    "stage_optical_csv",
    "updated_belt_for_proposal",
]

_STAGED_TARGETS: dict[Path, tuple[Path, tuple[Path, ...]]] = {}


def stage_optical_csv(final_target: Path, sources: tuple[Path, ...] = ()) -> Path:
    """Allocate a temp-staged CSV target outside ``cache_root()`` and recording folders."""
    staging_dir = Path(tempfile.mkdtemp(prefix="avialsync-optical-stage-"))
    staged_csv = staging_dir / final_target.name
    _STAGED_TARGETS[staged_csv.resolve()] = (Path(final_target), tuple(sources))
    return staged_csv


def discard_staged_optical_csv(csv_path: Path | str | None) -> None:
    """Delete an unaccepted staged optical CSV and its staging directory."""
    if not csv_path:
        return
    resolved = Path(csv_path).resolve()
    entry = _STAGED_TARGETS.pop(resolved, None)
    if entry is not None:
        shutil.rmtree(resolved.parent, ignore_errors=True)


def cleanup_all_staged_optical_csvs() -> None:
    """Remove any remaining unaccepted staged optical CSV folders."""
    for staged in list(_STAGED_TARGETS):
        _STAGED_TARGETS.pop(staged, None)
        shutil.rmtree(staged.parent, ignore_errors=True)


def publish_accepted_optical_csv(csv_path: Path | str | None) -> Path | None:
    """Publish a staged optical CSV beside the recording via ``write_event_timeseries_csv``."""
    if not csv_path:
        return None
    raw_path = Path(csv_path)
    resolved = raw_path.resolve()
    entry = _STAGED_TARGETS.pop(resolved, None)
    if entry is None:
        return raw_path if raw_path.is_file() else None
    final_target, sources = entry
    try:
        if not resolved.is_file():
            return None
        times_s, channels = _read_timeseries_csv(resolved)
        units, triggers = _read_companion_meta(resolved)
        final_target.parent.mkdir(parents=True, exist_ok=True)
        return write_event_timeseries_csv(
            final_target,
            times_s,
            channels,
            units=units,
            triggers=triggers,
            sources=sources,
        )
    finally:
        shutil.rmtree(resolved.parent, ignore_errors=True)


def _read_timeseries_csv(path: Path) -> tuple[np.ndarray, dict[str, np.ndarray]]:
    with path.open("r", newline="", encoding="utf-8") as handle:
        reader = csv.reader(handle)
        header = next(reader, [])
        if not header:
            return np.empty(0, dtype=np.float64), {}
        cols: list[list[float]] = [[] for _ in header]
        for row in reader:
            if not row:
                continue
            for idx in range(len(header)):
                cell = row[idx].strip() if idx < len(row) else ""
                cols[idx].append(float(cell) if cell else float("nan"))
    times = np.asarray(cols[0], dtype=np.float64)
    channels = {
        str(header[i]): np.asarray(cols[i], dtype=np.float64) for i in range(1, len(header))
    }
    return times, channels


def _read_companion_meta(path: Path) -> tuple[dict[str, str], dict[str, str]]:
    comp = companion_path(path)
    if not comp.is_file():
        return {}, {}
    try:
        data = json.loads(comp.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}, {}
    raw_u = data.get("channel_units")
    raw_t = data.get("channel_triggers")
    units = {str(k): str(v) for k, v in raw_u.items()} if isinstance(raw_u, dict) else {}
    trigs = {str(k): str(v) for k, v in raw_t.items()} if isinstance(raw_t, dict) else {}
    return units, trigs


def ball_quaternion_columns(csv_path: Path) -> tuple[str, str, str, str]:
    """Return the 4 quaternion column names present in *csv_path*."""
    if csv_path.is_file():
        try:
            with csv_path.open("r", encoding="utf-8") as handle:
                first_line = handle.readline()
            cols = {c.strip() for c in first_line.split(",")}
            if {"quat_w", "quat_qx", "quat_qy", "quat_qz"} <= cols:
                return ("quat_w", "quat_qx", "quat_qy", "quat_qz")
        except OSError:
            pass
    return ("quat_w", "quat_x", "quat_y", "quat_z")


def operant_background_mask(
    window: MainWindow,
    camera_path: str,
    roi_obj: Any,
    shape_hw: tuple[int, int],
    roi_mask: np.ndarray,
) -> np.ndarray | None:
    """Build an optional ambient-illumination background mask from an enclosing Arena ROI."""
    if getattr(roi_obj, "role", "") == "arena":
        return None
    for other in window.roi_store.for_camera(camera_path):
        if getattr(other, "role", "") == "arena" and other.roi_id != roi_obj.roi_id:
            bg: np.ndarray = np.logical_and(rasterize_roi(other, shape_hw), ~roi_mask)
            if int(np.count_nonzero(bg)) >= 16:
                return bg
    return None


def _current_pane_frame(window: MainWindow, camera_path: str) -> np.ndarray | None:
    paths = window.video_grid.pane_paths()
    if camera_path not in paths:
        return None
    pane = window.video_grid.panes[paths.index(camera_path)]
    buf = getattr(pane.surface, "_buffer", None)
    return buf if isinstance(buf, np.ndarray) and buf.size > 0 else None


def articulated_templates_for(
    window: MainWindow,
    camera_path: str,
    roi_mask: np.ndarray,
    closed_override: np.ndarray | None = None,
    open_override: np.ndarray | None = None,
) -> tuple[np.ndarray, np.ndarray]:
    """Return valid ``(closed_template, open_template)`` arrays matching *roi_mask*."""
    n_px = max(1, int(np.count_nonzero(roi_mask)))
    c_raw = (
        closed_override if closed_override is not None else _current_pane_frame(window, camera_path)
    )
    c_vec = _mask_luminance(c_raw, roi_mask) if c_raw is not None else None
    o_vec = _mask_luminance(open_override, roi_mask) if open_override is not None else None
    if c_vec is None and o_vec is None:
        return np.full(n_px, 25.0, dtype=np.float64), np.full(n_px, 230.0, dtype=np.float64)
    if c_vec is None and o_vec is not None:
        mean_o = float(np.mean(o_vec))
        c_vec = np.clip(o_vec - 120.0 if mean_o >= 128.0 else o_vec + 120.0, 0.0, 255.0)
    assert c_vec is not None
    if o_vec is None or float(np.sum((o_vec - c_vec) ** 2)) <= 1e-6:
        mean_c = float(np.mean(c_vec))
        o_vec = np.clip(c_vec + 120.0 if mean_c < 128.0 else c_vec - 120.0, 0.0, 255.0)
        if float(np.sum((o_vec - c_vec) ** 2)) <= 1e-6:
            o_vec = c_vec + 100.0
    return c_vec, o_vec


def _mask_luminance(frame: np.ndarray, roi_mask: np.ndarray) -> np.ndarray | None:
    arr = np.asarray(frame, dtype=np.float64)
    if arr.ndim == 3:
        arr = 0.2126 * arr[..., 0] + 0.7152 * arr[..., 1] + 0.0722 * arr[..., 2]
    if arr.shape == roi_mask.shape:
        return np.asarray(arr[roi_mask], dtype=np.float64)
    if arr.ndim == 1 and len(arr) == int(np.count_nonzero(roi_mask)):
        return arr.copy()
    return None


def _base_values(reader: Any, base_cache: Path | None) -> np.ndarray:
    if base_cache is not None and base_cache.is_dir() and reader.cache_dir != base_cache:
        base_reader = PyramidReader(base_cache, reader.channel_id)
        try:
            return np.asarray(base_reader.mapped_columns()[1], dtype=np.float64).copy()
        finally:
            base_reader.close()
    return np.asarray(reader.mapped_columns()[1], dtype=np.float64).copy()


def read_edited_2d_pose(
    window: MainWindow, src_id: str, pts_map: dict[str, tuple[Any, Any]]
) -> tuple[np.ndarray, dict[str, np.ndarray]]:
    """Read 2D ``(times_s, {part: (N, 2)})`` with active ``point_edits`` and ``identity_swaps``."""
    rx0, _ry0 = next(iter(pts_map.values()))
    base_cache = (
        None if window._show_original_tracker else identity_controller.cache_dir_for(window, src_id)
    )
    raw_t = np.asarray(rx0.mapped_columns()[0], dtype=np.float64)
    times_s = rx0.time_map.to_master_array(raw_t)
    corrected = {
        name: np.column_stack([_base_values(rx, base_cache), _base_values(ry, base_cache)])
        for name, (rx, ry) in pts_map.items()
    }
    if window._show_original_tracker:
        return times_s, corrected
    program = identity_controller.program_for(window, src_id)
    for key, (cx, cy) in window.point_edits.items():
        if key.source_id == src_id and key.point in corrected:
            if 0 <= key.index < len(corrected[key.point]):
                corrected[key.point][key.index, 0] = float(cx)
                corrected[key.point][key.index, 1] = float(cy)
    if not program:
        return times_s, corrected
    routed = {name: arr.copy() for name, arr in corrected.items()}
    for name in routed:
        for seg in program.segments_for(name):
            if seg.source in corrected:
                s0, s1 = seg.bounded(len(routed[name]))
                routed[name][s0:s1] = corrected[seg.source][s0:s1]
    return times_s, routed


def read_edited_3d_pose(
    window: MainWindow, src_id: str, complete: dict[str, dict[str, Any]]
) -> tuple[np.ndarray, dict[str, np.ndarray]]:
    """Read 3D ``(times_s, {part: (N, 3)})`` with active ``identity_swaps`` applied."""
    first_r = next(iter(complete.values()))["x"]
    base_cache = (
        None if window._show_original_tracker else identity_controller.cache_dir_for(window, src_id)
    )
    raw_t = np.asarray(first_r.mapped_columns()[0], dtype=np.float64)
    times_s = first_r.time_map.to_master_array(raw_t)
    raw_parts = {
        p: np.column_stack([_base_values(ax[a], base_cache) for a in ("x", "y", "z")])
        for p, ax in complete.items()
    }
    if window._show_original_tracker:
        return times_s, raw_parts
    program = identity_controller.program_for(window, src_id)
    if not program:
        return times_s, raw_parts
    routed = {name: arr.copy() for name, arr in raw_parts.items()}
    for name in routed:
        for seg in program.segments_for(name):
            if seg.source in raw_parts:
                s0, s1 = seg.bounded(len(routed[name]))
                routed[name][s0:s1] = raw_parts[seg.source][s0:s1]
    return times_s, routed


def updated_belt_for_proposal(
    prop: BeltProp, frames: tuple[Any, ...], csv_sid: str, context: PropContext
) -> BeltProp:
    """Build an updated :class:`BeltProp` for an accepted optical belt proposal."""
    ref_f = int(frames[0].frame) if frames else 0
    travel_dir = prop.travel_direction
    if travel_dir is None:
        v0, v1 = prop.track.vertices[0], prop.track.vertices[1]
        travel_dir = (v1[0] - v0[0], v1[1] - v0[1], v1[2] - v0[2])
    if csv_sid:
        binding = BeltBinding(
            source_id=csv_sid,
            channel="travel",
            reference_frame=ref_f,
            reference_reading=0.0,
            reference_distance=0.0,
            units_per_reading=1.0,
        )
        return dataclasses.replace(
            prop,
            travel_direction=travel_dir,
            binding=binding,
            visual_reference_frame=None,
            visual_frames=(),
            context=context,
        )
    return dataclasses.replace(
        prop,
        travel_direction=travel_dir,
        binding=None,
        visual_reference_frame=ref_f,
        visual_frames=frames,
        context=context,
    )
