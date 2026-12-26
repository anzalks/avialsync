"""Headless CSV writers, sidecar naming, and provenance for physical-prop tracking exports."""

from __future__ import annotations

import csv
import json
import math
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from avialsync.core.artifact_io import publish
from avialsync.core.artifact_provenance import companion_path, record, write_companion
from avialsync.core.prop_tracking_eval import (
    PropEvaluated3D,
    evaluate_prop_3d,
    project_prop_to_camera,
)
from avialsync.core.prop_tracking_selection import sanitize_feature_token
from avialsync.core.sidecar_names import on_disk

__all__ = [
    "PROP_2D_SUFFIX",
    "PROP_3D_SUFFIX",
    "PROP_SCORER",
    "PropEvaluated3D",
    "PropExportReport",
    "evaluate_prop_3d",
    "is_prop_tracking_3d_csv",
    "is_prop_tracking_csv_path",
    "project_prop_to_camera",
    "prop_2d_csv_path",
    "prop_3d_csv_path",
    "write_prop_2d_csv",
    "write_prop_3d_csv",
]

PROP_3D_SUFFIX = "_prop_3d.csv"
PROP_2D_SUFFIX = "_prop_2d.csv"
PROP_SCORER = "avialsync_prop"


@dataclass(frozen=True)
class PropExportReport:
    """Summary of a written 3D or 2D prop tracking CSV."""

    rows: int = 0
    written_rows: int = 0
    landmarks: tuple[str, ...] = ()
    derived_channels: tuple[str, ...] = ()
    derived_units: tuple[tuple[str, str], ...] = ()
    linear_unit: str | None = None


def is_prop_tracking_3d_csv(path: Path | str) -> bool:
    """Return whether *path* is an exported 3D prop tracking CSV (by suffix or companion JSON)."""
    target = Path(path)
    if target.name.lower().endswith(PROP_3D_SUFFIX):
        return True
    sidecar = companion_path(target)
    if not sidecar.is_file():
        return False
    try:
        payload = json.loads(sidecar.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError):
        return False
    return isinstance(payload, dict) and (
        payload.get("artifact_kind") == "prop_tracking_3d"
        or payload.get("kind") == "prop-tracking-3d"
    )


def is_prop_tracking_csv_path(path: Path | str) -> bool:
    """Return whether *path* is an exported 3D or 2D prop tracking CSV."""
    lowered = Path(path).name.lower()
    return (
        lowered.endswith(PROP_3D_SUFFIX)
        or lowered.endswith(PROP_2D_SUFFIX)
        or is_prop_tracking_3d_csv(path)
    )


def prop_3d_csv_path(
    folder: Path | str,
    prop_name: str,
    *,
    prop_slug: str = "",
) -> Path:
    """Default ``<PropName>_prop_3d.csv`` destination inside *folder*."""
    stem = prop_slug or sanitize_feature_token(prop_name, "prop")
    return Path(folder) / f"{stem}{PROP_3D_SUFFIX}"


def prop_2d_csv_path(
    video_or_pose: Path | str,
    prop_name: str,
    *,
    camera_stem: str = "",
    prop_slug: str = "",
) -> Path:
    """Default ``<CameraStem>_<PropName>_prop_2d.csv`` beside *video_or_pose*."""
    disk = on_disk(video_or_pose)
    prop_stem = prop_slug or sanitize_feature_token(prop_name, "prop")
    cam_stem = camera_stem.strip() or disk.stem
    if cam_stem.lower().endswith("_eks"):
        cam_stem = cam_stem[:-4]
    return disk.with_name(f"{cam_stem}_{prop_stem}{PROP_2D_SUFFIX}")


def write_prop_3d_csv(
    target: Path | str,
    evaluated: PropEvaluated3D,
    *,
    sources: tuple[Path | str, ...] = (),
    session: Path | None = None,
) -> PropExportReport:
    """Write ``<PropName>_prop_3d.csv`` with ``fnum``, XYZ columns, kinematics, and ``time_s``."""
    target_path = Path(target)
    provenance_sources = tuple(dict.fromkeys(Path(s) for s in sources if str(s)))
    landmarks = tuple(evaluated.features_xyz)
    derived_names = tuple(evaluated.derived)
    derived_units = tuple((name, evaluated.derived_units.get(name, "")) for name in derived_names)

    header = ["fnum"]
    for fid in landmarks:
        header.extend([f"{fid}_x", f"{fid}_y", f"{fid}_z"])
    header.extend(derived_names)
    header.append("time_s")

    result: list[PropExportReport] = []

    def _write(temporary: Path) -> None:
        written_rows = 0
        with open(temporary, "w", newline="", encoding="utf-8") as handle:
            writer = csv.writer(handle)
            writer.writerow(header)
            for i in range(len(evaluated.frame_indices)):
                row, has_data = _format_3d_row(evaluated, landmarks, derived_names, i)
                if has_data:
                    written_rows += 1
                writer.writerow(row)
        result.append(
            PropExportReport(
                rows=len(evaluated.frame_indices),
                written_rows=written_rows,
                landmarks=landmarks,
                derived_channels=derived_names,
                derived_units=derived_units,
                linear_unit=evaluated.linear_unit,
            )
        )

    publish(target_path, _write, kind="prop-tracking-3d", sources=provenance_sources)
    report = result[0]
    _write_prop_provenance("prop-tracking-3d", target_path, provenance_sources, session, report)
    return report


def _format_3d_row(
    evaluated: PropEvaluated3D,
    landmarks: tuple[str, ...],
    derived_names: tuple[str, ...],
    row_idx: int,
) -> tuple[list[str], bool]:
    row: list[str] = [str(int(evaluated.frame_indices[row_idx]))]
    any_finite = False
    for fid in landmarks:
        pt = evaluated.features_xyz[fid][row_idx]
        if (
            math.isfinite(float(pt[0]))
            and math.isfinite(float(pt[1]))
            and math.isfinite(float(pt[2]))
        ):
            row.extend([repr(float(pt[0])), repr(float(pt[1])), repr(float(pt[2]))])
            any_finite = True
        else:
            row.extend(["", "", ""])
    for dname in derived_names:
        dval = float(evaluated.derived[dname][row_idx])
        if math.isfinite(dval):
            row.append(repr(dval))
            any_finite = True
        else:
            row.append("")
    t_val = float(evaluated.master_times[row_idx])
    row.append(repr(t_val) if math.isfinite(t_val) else "")
    return row, any_finite


def write_prop_2d_csv(
    target: Path | str,
    frame_indices: np.ndarray,
    projected: Mapping[str, np.ndarray],
    *,
    scorer: str = PROP_SCORER,
    sources: tuple[Path | str, ...] = (),
    session: Path | None = None,
) -> PropExportReport:
    """Write a DeepLabCut-compatible 3-header-row 2D prop tracking CSV."""
    target_path = Path(target)
    provenance_sources = tuple(dict.fromkeys(Path(s) for s in sources if str(s)))
    landmarks = tuple(projected)
    frames = np.asarray(frame_indices, dtype=np.int64).reshape(-1)
    width = 3 * len(landmarks)
    header = [
        ["scorer"] + [scorer] * width,
        ["bodyparts"] + [fid for fid in landmarks for _ in range(3)],
        ["coords"] + ["x", "y", "likelihood"] * len(landmarks),
    ]
    result: list[PropExportReport] = []

    def _write(temporary: Path) -> None:
        written_rows = 0
        with open(temporary, "w", newline="", encoding="utf-8") as handle:
            writer = csv.writer(handle)
            for line in header:
                writer.writerow(line)
            for i in range(len(frames)):
                row = [str(int(frames[i]))]
                any_finite = False
                for fid in landmarks:
                    px, py, lik = (
                        float(projected[fid][i, 0]),
                        float(projected[fid][i, 1]),
                        float(projected[fid][i, 2]),
                    )
                    if math.isfinite(px) and math.isfinite(py):
                        row.extend([repr(px), repr(py), repr(lik if math.isfinite(lik) else 1.0)])
                        any_finite = True
                    else:
                        row.extend(["", "", ""])
                if any_finite:
                    written_rows += 1
                writer.writerow(row)
        result.append(
            PropExportReport(
                rows=len(frames),
                written_rows=written_rows,
                landmarks=landmarks,
            )
        )

    publish(target_path, _write, kind="prop-tracking-2d", sources=provenance_sources)
    report = result[0]
    _write_prop_provenance("prop-tracking-2d", target_path, provenance_sources, session, report)
    return report


def _write_prop_provenance(
    kind: str,
    target_path: Path,
    sources: tuple[Path, ...],
    session: Path | None,
    report: PropExportReport,
) -> None:
    payload = record(
        kind,
        sources,
        session=session,
        edit_counts={
            "rows": report.rows,
            "written_rows": report.written_rows,
            "landmarks": len(report.landmarks),
            "derived_channels": len(report.derived_channels),
        },
    )
    payload["artifact_kind"] = (
        "prop_tracking_3d" if kind == "prop-tracking-3d" else "prop_tracking_2d"
    )
    payload["prop_landmarks"] = list(report.landmarks)
    if report.linear_unit is not None:
        payload["linear_unit"] = report.linear_unit
    if report.derived_channels:
        payload["derived_channels"] = list(report.derived_channels)
        payload["derived_units"] = dict(report.derived_units)
    write_companion(target_path, payload, sources=sources)
