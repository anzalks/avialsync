"""Headless streaming CSV writers for classical 2D/3D tracking and optical event traces."""

from __future__ import annotations

import csv
import math
from collections.abc import Mapping, Sequence
from functools import partial
from pathlib import Path
from typing import Any

import numpy as np
from numpy.typing import NDArray

from avialsync.core.artifact_io import publish
from avialsync.core.artifact_provenance import record, write_companion

__all__ = ["write_dlc_2d_csv", "write_event_timeseries_csv", "write_tracked_3d_csv"]


def _prov_sources(sources: Sequence[Path | str]) -> tuple[Path, ...]:
    return tuple(dict.fromkeys(Path(s) for s in sources if str(s)))


def _coerce_track_2d(raw: object, frame_count: int, key_label: str) -> NDArray[np.float64]:
    arr = np.asarray(raw, dtype=np.float64)
    if arr.ndim != 2 or arr.shape[0] != frame_count or arr.shape[1] not in (2, 3):
        raise ValueError(f"2D track {key_label!r} must have shape ({frame_count}, 2|3).")
    if arr.shape[1] == 3:
        return arr
    return np.column_stack([arr, np.ones(frame_count, dtype=np.float64)])


def _infer_multi_bodyparts(tracks: Mapping[Any, Any], inds: tuple[str, ...]) -> tuple[str, ...]:
    found: list[str] = []
    for key in tracks:
        part = ""
        if isinstance(key, tuple) and len(key) == 2:
            part = str(key[1])
        elif isinstance(key, str) and ":" in key:
            part = key.split(":", 1)[1]
        elif isinstance(key, str):
            part = next((key[len(i) + 1 :] for i in inds if key.startswith(f"{i}_")), "")
        if part and part not in found:
            found.append(part)
    return tuple(found)


def _resolve_dlc_columns(
    scorer: str,
    frame_count: int,
    tracks: Mapping[Any, Any],
    individuals: Sequence[str] | None,
    bodyparts: Sequence[str],
) -> tuple[list[list[str]], tuple[NDArray[np.float64], ...], tuple[str, ...]]:
    if individuals is None:
        parts = tuple(str(p) for p in bodyparts) if bodyparts else tuple(str(k) for k in tracks)
        arrays = tuple(_coerce_track_2d(tracks[p], frame_count, p) for p in parts)
        header = [
            ["scorer", *([scorer] * (3 * len(parts)))],
            ["bodyparts", *(p for p in parts for _ in range(3))],
            ["coords", *(["x", "y", "likelihood"] * len(parts))],
        ]
        return header, arrays, parts
    inds = tuple(str(ind) for ind in individuals)
    parts = tuple(str(p) for p in bodyparts) if bodyparts else _infer_multi_bodyparts(tracks, inds)
    arrays_list: list[NDArray[np.float64]] = []
    matched = 0
    for ind in inds:
        for part in parts:
            hit = next(
                (tracks[k] for k in ((ind, part), f"{ind}:{part}", f"{ind}_{part}") if k in tracks),
                None,
            )
            if hit is None:
                arrays_list.append(np.full((frame_count, 3), np.nan, dtype=np.float64))
            else:
                matched += 1
                arrays_list.append(_coerce_track_2d(hit, frame_count, f"{ind}:{part}"))
    if tracks and inds and parts and matched == 0:
        raise KeyError("No (individual, bodypart) tracks matched the supplied keys.")
    n_pts = len(inds) * len(parts)
    header = [
        ["scorer", *([scorer] * (3 * n_pts))],
        ["individuals", *(ind for ind in inds for _p in parts for _ in range(3))],
        ["bodyparts", *(p for _ind in inds for p in parts for _ in range(3))],
        ["coords", *(["x", "y", "likelihood"] * n_pts)],
    ]
    return header, tuple(arrays_list), parts


def _stream_dlc_2d_csv(
    temporary: Path,
    header: Sequence[Sequence[str]],
    frame_count: int,
    arrays: Sequence[NDArray[np.float64]],
) -> None:
    with open(temporary, "w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerows(header)
        for idx in range(frame_count):
            row: list[str] = [str(idx)]
            for arr in arrays:
                px, py, lik = float(arr[idx, 0]), float(arr[idx, 1]), float(arr[idx, 2])
                if math.isfinite(px) and math.isfinite(py):
                    row.extend([repr(px), repr(py), repr(lik if math.isfinite(lik) else 1.0)])
                else:
                    row.extend(["", "", ""])
            writer.writerow(row)


def write_dlc_2d_csv(
    target: Path | str,
    scorer: str,
    frame_count: int,
    tracks: Mapping[Any, Any],
    *,
    individuals: Sequence[str] | None = None,
    bodyparts: Sequence[str] = (),
    sources: Sequence[Path | str] = (),
) -> Path:
    """Write a 3-row single-animal or 4-row multi-animal DLC 2D CSV with 1:1 frame rows."""
    if frame_count < 0:
        raise ValueError(f"frame_count must be >= 0, got {frame_count}.")
    target_path, prov = Path(target), _prov_sources(sources)
    header, arrays, parts = _resolve_dlc_columns(
        str(scorer), int(frame_count), tracks, individuals, bodyparts
    )
    publish(
        target_path,
        partial(_stream_dlc_2d_csv, header=header, frame_count=int(frame_count), arrays=arrays),
        kind="classical-tracking-2d",
        sources=prov,
    )
    payload = record(
        "classical-tracking-2d",
        prov,
        edit_counts={"rows": int(frame_count), "bodyparts": len(parts)},
    )
    payload.update(
        {"artifact_kind": "classical_tracking_2d", "scorer": str(scorer), "bodyparts": list(parts)}
    )
    if individuals is not None:
        payload["individuals"] = [str(ind) for ind in individuals]
    write_companion(target_path, payload, sources=prov)
    return target_path


def _prepare_3d_columns(
    n_rows: int,
    points_3d: Mapping[str, Any],
    derived: Mapping[str, Sequence[float] | NDArray[np.floating[Any]]] | None,
) -> tuple[
    list[str],
    tuple[str, ...],
    list[NDArray[np.float64]],
    tuple[str, ...],
    list[NDArray[np.float64]],
]:
    landmarks = tuple(str(name) for name in points_3d)
    xyz_arrays: list[NDArray[np.float64]] = []
    header = ["fnum"]
    for name in landmarks:
        arr = np.asarray(points_3d[name], dtype=np.float64)
        if arr.shape != (n_rows, 3):
            raise ValueError(f"3D point {name!r} must have shape ({n_rows}, 3), got {arr.shape}.")
        xyz_arrays.append(arr)
        header.extend([f"{name}_x", f"{name}_y", f"{name}_z"])
    derived_map = derived or {}
    d_names = tuple(str(name) for name in derived_map)
    d_arrays = [np.asarray(derived_map[n], dtype=np.float64).reshape(-1) for n in d_names]
    if any(len(a) != n_rows for a in d_arrays):
        raise ValueError("All derived 3D channels must match frame_indices length.")
    header.extend([*d_names, "time_s"])
    return header, landmarks, xyz_arrays, d_names, d_arrays


def _stream_tracked_3d_csv(
    temporary: Path,
    header: Sequence[str],
    frames: NDArray[np.int64],
    times: NDArray[np.float64],
    xyz_arrays: Sequence[NDArray[np.float64]],
    derived_arrays: Sequence[NDArray[np.float64]],
) -> None:
    with open(temporary, "w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(header)
        for i in range(len(frames)):
            row: list[str] = [str(int(frames[i]))]
            for xyz in xyz_arrays:
                px, py, pz = float(xyz[i, 0]), float(xyz[i, 1]), float(xyz[i, 2])
                ok = math.isfinite(px) and math.isfinite(py) and math.isfinite(pz)
                row.extend([repr(px), repr(py), repr(pz)] if ok else ["", "", ""])
            row.extend(
                repr(float(a[i])) if math.isfinite(float(a[i])) else "" for a in derived_arrays
            )
            t_val = float(times[i])
            row.append(repr(t_val) if math.isfinite(t_val) else "")
            writer.writerow(row)


def write_tracked_3d_csv(
    target: Path | str,
    frame_indices: Sequence[int] | NDArray[np.integer[Any]],
    master_times: Sequence[float] | NDArray[np.floating[Any]],
    points_3d: Mapping[str, Any],
    *,
    derived: Mapping[str, Sequence[float] | NDArray[np.floating[Any]]] | None = None,
    linear_unit: str = "mm",
    derived_units: Mapping[str, str] | None = None,
    sources: Sequence[Path | str] = (),
) -> Path:
    """Write an EKS-compatible 3D tracking CSV (``fnum``, ``<part>_x/y/z``, ``time_s``)."""
    target_path, prov = Path(target), _prov_sources(sources)
    frames = np.asarray(frame_indices, dtype=np.int64).reshape(-1)
    times = np.asarray(master_times, dtype=np.float64).reshape(-1)
    if len(frames) != len(times):
        raise ValueError("frame_indices and master_times must have equal length.")
    header, landmarks, xyz_arrays, d_names, d_arrays = _prepare_3d_columns(
        len(frames), points_3d, derived
    )
    writer_fn = partial(
        _stream_tracked_3d_csv,
        header=header,
        frames=frames,
        times=times,
        xyz_arrays=xyz_arrays,
        derived_arrays=d_arrays,
    )
    publish(target_path, writer_fn, kind="classical-tracking-3d", sources=prov)
    counts = {"rows": len(frames), "landmarks": len(landmarks), "derived_channels": len(d_names)}
    payload = record("classical-tracking-3d", prov, edit_counts=counts)
    payload.update(
        {
            "artifact_kind": "classical_tracking_3d",
            "landmarks": list(landmarks),
            "linear_unit": str(linear_unit),
        }
    )
    if d_names:
        payload["derived_channels"] = list(d_names)
    if derived_units:
        payload["derived_units"] = {str(k): str(v) for k, v in derived_units.items()}
    write_companion(target_path, payload, sources=prov)
    return target_path


def _stream_event_timeseries_csv(
    temporary: Path,
    header: Sequence[str],
    times: NDArray[np.float64],
    channel_arrays: Sequence[NDArray[np.float64]],
) -> None:
    with open(temporary, "w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(header)
        for i in range(len(times)):
            vals = (repr(float(a[i])) if math.isfinite(float(a[i])) else "" for a in channel_arrays)
            writer.writerow([repr(float(times[i])), *vals])


def write_event_timeseries_csv(
    target: Path | str,
    times_s: Sequence[float] | NDArray[np.floating[Any]],
    channels: Mapping[str, Sequence[float] | NDArray[np.floating[Any]]],
    *,
    units: Mapping[str, str] | None = None,
    triggers: Mapping[str, str] | None = None,
    sources: Sequence[Path | str] = (),
) -> Path:
    """Write a chronological time-series / synthetic-TTL CSV with companion metadata."""
    target_path, prov = Path(target), _prov_sources(sources)
    times = np.asarray(times_s, dtype=np.float64).reshape(-1)
    if len(times) and not np.all(np.isfinite(times)):
        raise ValueError("times_s must contain only finite timestamps.")
    if len(times) > 1 and bool(np.any(np.diff(times) < 0.0)):
        raise ValueError("times_s must be monotonically non-decreasing.")
    ch_names = tuple(str(name) for name in channels)
    ch_arrays = [np.asarray(channels[name], dtype=np.float64).reshape(-1) for name in ch_names]
    if any(len(arr) != len(times) for arr in ch_arrays):
        raise ValueError("All event channels must match len(times_s).")
    writer_fn = partial(
        _stream_event_timeseries_csv,
        header=["time", *ch_names],
        times=times,
        channel_arrays=ch_arrays,
    )
    publish(target_path, writer_fn, kind="optical-events", sources=prov)
    payload = record(
        "optical-events", prov, edit_counts={"rows": len(times), "channels": len(ch_names)}
    )
    payload.update({"artifact_kind": "optical_events", "channels": list(ch_names)})
    if units:
        payload["channel_units"] = {str(k): str(v) for k, v in units.items()}
    if triggers:
        payload["channel_triggers"] = {str(k): str(v) for k, v in triggers.items()}
    write_companion(target_path, payload, sources=prov)
    return target_path
