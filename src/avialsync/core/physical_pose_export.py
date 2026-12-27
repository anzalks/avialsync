"""Headless CSV export and companion provenance for physical mapped animal pose (Phase 4, D-266).

Writes strictly numeric ``*_physical_3d.csv`` tables + ``*_avialsync.json`` provenance
companions so :class:`~avialsync.loaders.aol_eks_loader.AOLEksLoader` re-imports every
mapped XYZ coordinate, speed, body-form morphometry, and zone channel with exact units.
"""

from __future__ import annotations

import csv
import json
import math
from collections.abc import Iterable, Sequence
from pathlib import Path

import numpy as np

from avialsync.core.artifact_io import publish
from avialsync.core.artifact_provenance import companion_path, record, write_companion
from avialsync.core.physical_animal_form import PhysicalMappedPoseResult
from avialsync.core.pose import split_channel
from avialsync.core.prop_feature_catalog import sanitize_feature_token
from avialsync.core.sidecar_names import on_disk

__all__ = [
    "PHYSICAL_POSE_SUFFIX",
    "is_physical_mapped_pose_csv",
    "is_zone_channel",
    "physical_pose_csv_path",
    "write_physical_mapped_pose_csv",
]

PHYSICAL_POSE_SUFFIX = "_physical_3d.csv"


def physical_pose_csv_path(source_path: Path | str) -> Path:
    """Return the default ``<stem>_physical_3d.csv`` export path beside *source_path*."""
    disk = on_disk(source_path)
    return disk.with_name(f"{disk.stem}{PHYSICAL_POSE_SUFFIX}")


def is_zone_channel(channel_name: str) -> bool:
    """Return whether *channel_name* is a spatial arena/ROI/prop mapping channel."""
    return (
        channel_name == "active_zone_id"
        or channel_name == "dist_to_arena_wall"
        or channel_name.startswith("in_zone_")
        or channel_name.startswith("dist_to_")
    )


def is_physical_mapped_pose_csv(path: Path | str) -> bool:
    """Return whether *path* is an AvialSync physical mapped pose CSV export."""
    target = Path(path)
    sidecar = companion_path(target)
    if sidecar.is_file():
        try:
            payload = json.loads(sidecar.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, ValueError):
            payload = None
        if isinstance(payload, dict):
            kind = payload.get("artifact_kind") or payload.get("kind")
            if kind in ("physical_mapped_pose", "physical-mapped-pose"):
                return True
            if kind is not None:
                return False
    return target.name.lower().endswith(PHYSICAL_POSE_SUFFIX)


def _fmt_num(val: float) -> str:
    return f"{val:.6f}" if math.isfinite(val) else ""


def _unique_token(raw_name: str, used: set[str]) -> str:
    base = sanitize_feature_token(raw_name) or "part"
    tok = base
    idx = 2
    while tok in used:
        tok = f"{base}_{idx}"
        idx += 1
    used.add(tok)
    return tok


def _select_export_columns(
    result: PhysicalMappedPoseResult,
    selected_parts: Sequence[str] | None,
    include_speeds: bool,
    include_form: bool,
    include_zones: bool,
) -> tuple[list[str], list[np.ndarray], dict[str, str]]:
    chosen = (
        list(result.mapped_points)
        if selected_parts is None
        else [p for p in selected_parts if p in result.mapped_points]
    )
    used_parts: set[str] = set()
    part_tokens: list[tuple[str, str]] = [(p, _unique_token(p, used_parts)) for p in chosen]
    headers: list[str] = []
    arrays: list[np.ndarray] = []
    derived_units: dict[str, str] = {}

    for part, tok in part_tokens:
        xyz = result.mapped_points[part]
        for ax_idx, ax in enumerate(("x", "y", "z")):
            headers.append(f"{tok}_{ax}")
            arrays.append(xyz[:, ax_idx])

    used_cols = set(headers) | {"fnum", "time_s"}
    if include_speeds:
        spd_unit = f"{result.units}/s" if result.units else "units/s"
        for part, tok in part_tokens:
            if part not in result.part_speeds:
                continue
            col = f"{tok}_speed"
            if col in used_cols:
                col = _unique_token(col, used_cols)
            else:
                used_cols.add(col)
            headers.append(col)
            arrays.append(result.part_speeds[part])
            derived_units[col] = spd_unit

    for ch_name, values in result.form_channels.items():
        zone_ch = is_zone_channel(ch_name)
        if (zone_ch and not include_zones) or (not zone_ch and not include_form):
            continue
        col = ch_name
        if col in used_cols:
            col = _unique_token(col, used_cols)
        else:
            used_cols.add(col)
        headers.append(col)
        arrays.append(values)
        if split_channel(col) is None:
            derived_units[col] = str(result.form_units.get(ch_name, ""))

    return headers, arrays, derived_units


def _stream_physical_pose_csv(
    temporary: Path,
    frames: np.ndarray,
    times: np.ndarray,
    headers: Sequence[str],
    arrays: Sequence[np.ndarray],
) -> None:
    with open(temporary, "w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["fnum", *headers, "time_s"])
        for i in range(len(frames)):
            t_val = float(times[i]) if i < len(times) else math.nan
            row = [str(int(frames[i]))]
            row.extend(_fmt_num(float(col_arr[i])) for col_arr in arrays)
            row.append(f"{t_val:.9f}" if math.isfinite(t_val) else "")
            writer.writerow(row)


def write_physical_mapped_pose_csv(
    target: Path | str,
    result: PhysicalMappedPoseResult,
    *,
    selected_parts: Sequence[str] | None = None,
    include_speeds: bool = True,
    include_form: bool = True,
    include_zones: bool = True,
    sources: Iterable[Path | str] = (),
    session: Path | None = None,
) -> Path:
    """Atomically write *result* as a numeric CSV plus ``_avialsync.json`` companion."""
    target_path = Path(target)
    source_list = tuple(Path(s) for s in sources)
    headers, arrays, derived_units = _select_export_columns(
        result, selected_parts, include_speeds, include_form, include_zones
    )
    frames = np.asarray(result.frame_indices, dtype=np.int64)
    times = np.asarray(result.times_s, dtype=np.float64)
    published = publish(
        target_path,
        lambda tmp: _stream_physical_pose_csv(tmp, frames, times, headers, arrays),
        kind="physical-mapped-pose",
        sources=source_list,
    )
    payload = record("physical-mapped-pose", source_list, session=session)
    payload["artifact_kind"] = "physical_mapped_pose"
    payload["linear_unit"] = result.units
    payload["derived_units"] = derived_units
    payload["zone_names"] = list(result.zone_names)
    write_companion(published, payload, sources=source_list)
    return published
