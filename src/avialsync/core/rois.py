"""Headless 2D arena ROIs, multi-well grids, exclusion masks, and ``_avialroi.toml`` sidecars."""

from __future__ import annotations

import math
import tomllib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final, TypeAlias

import numpy as np
from numpy.typing import NDArray

from avialsync.core import artifact_io, sidecar_names, toml_format
from avialsync.core.errors import PropModelError
from avialsync.core.plane_view import PlaneView
from avialsync.core.roi_calibration import (
    PhysicalROICalibration,
    calibration_from_dict,
    calibration_to_dict,
    calibration_toml_lines,
)

__all__ = [
    "ROI_FORMAT",
    "ROI_ROLES",
    "ROI_SUFFIX",
    "CircleROI",
    "PolygonROI",
    "ROISpec",
    "ROIStore",
    "RectROI",
    "WellGridROI",
    "combined_arena_mask",
    "is_roi_path",
    "rasterize_roi",
    "read_roi_calibration",
    "read_rois",
    "roi_from_dict",
    "roi_sidecar_path",
    "roi_to_dict",
    "write_rois",
]

ROI_ROLES: Final[tuple[str, ...]] = ("arena", "zone", "operant", "exclusion")
ROI_SUFFIX: Final[str] = "_avialroi.toml"
ROI_FORMAT: Final[str] = "avialsync-roi/1"
_INCLUSION_ROLES: Final[frozenset[str]] = frozenset({"arena", "zone", "operant"})


def _validate_role(role: str) -> None:
    if role not in ROI_ROLES:
        raise ValueError(f"ROI role must be one of {ROI_ROLES}, got {role!r}.")


def _validate_finite(*values: float) -> None:
    if any(not math.isfinite(float(val)) for val in values):
        raise ValueError("ROI coordinates and dimensions must be finite numbers.")


def _well_row_label(row_index: int) -> str:
    """Convert 0-based plate row index to ``A..Z, AA..`` notation."""
    idx = int(row_index)
    chars: list[str] = []
    while True:
        idx, rem = divmod(idx, 26)
        chars.append(chr(ord("A") + rem))
        if idx == 0:
            return "".join(reversed(chars))
        idx -= 1


@dataclass(frozen=True, slots=True)
class RectROI:
    """Axis-aligned rectangular region in camera image pixels."""

    roi_id: str
    label: str
    x: float
    y: float
    width: float
    height: float
    role: str = "arena"

    def __post_init__(self) -> None:
        _validate_role(self.role)
        _validate_finite(self.x, self.y, self.width, self.height)


@dataclass(frozen=True, slots=True)
class CircleROI:
    """Circular region in camera image pixels."""

    roi_id: str
    label: str
    cx: float
    cy: float
    radius: float
    role: str = "arena"

    def __post_init__(self) -> None:
        _validate_role(self.role)
        _validate_finite(self.cx, self.cy, self.radius)
        if self.radius < 0.0:
            raise ValueError("CircleROI radius must be non-negative.")


@dataclass(frozen=True, slots=True)
class PolygonROI:
    """Closed polygon region in camera image pixels."""

    roi_id: str
    label: str
    vertices: tuple[tuple[float, float], ...]
    role: str = "arena"

    def __post_init__(self) -> None:
        _validate_role(self.role)
        normalised = tuple((float(px), float(py)) for px, py in self.vertices)
        for px, py in normalised:
            _validate_finite(px, py)
        object.__setattr__(self, "vertices", normalised)


@dataclass(frozen=True, slots=True)
class WellGridROI:
    """Perspective-mapped multi-well plate grid (``A1..``) over 4 clicked corners."""

    roi_id: str
    label: str
    rows: int
    cols: int
    corners: tuple[tuple[float, float], ...]
    well_radius_fraction: float = 0.42
    role: str = "arena"

    def __post_init__(self) -> None:
        _validate_role(self.role)
        if int(self.rows) < 1 or int(self.cols) < 1:
            raise ValueError("WellGridROI rows and cols must be >= 1.")
        normalised = tuple((float(px), float(py)) for px, py in self.corners)
        if len(normalised) != 4:
            raise ValueError("WellGridROI requires exactly 4 corner points.")
        for px, py in normalised:
            _validate_finite(px, py)
        _validate_finite(self.well_radius_fraction)
        if not (0.0 < float(self.well_radius_fraction) <= 1.0):
            raise ValueError("WellGridROI well_radius_fraction must be in (0.0, 1.0].")
        object.__setattr__(self, "corners", normalised)

    def _plane_view(self) -> PlaneView:
        w, h = float(self.cols), float(self.rows)
        try:
            return PlaneView(((0.0, 0.0), (w, 0.0), (w, h), (0.0, h)), self.corners)
        except PropModelError:
            return PlaneView(((0.0, 0.0), (w, 0.0), (0.0, h), (w, h)), self.corners)

    def well_circles(self) -> tuple[CircleROI, ...]:
        """Map ``(rows, cols)`` cell centres and radii through :class:`PlaneView` (``A1..``)."""
        view = self._plane_view()
        rf = float(self.well_radius_fraction)
        circles: list[CircleROI] = []
        for r in range(self.rows):
            row_tag = _well_row_label(r)
            v = float(r) + 0.5
            for c in range(self.cols):
                u = float(c) + 0.5
                pts = (
                    view.pixel(u, v),
                    view.pixel(u - rf, v),
                    view.pixel(u + rf, v),
                    view.pixel(u, v - rf),
                    view.pixel(u, v + rf),
                )
                if any(pt is None for pt in pts):
                    continue
                centre, west, east, north, south = pts
                assert centre and west and east and north and south
                rx = 0.5 * math.hypot(east[0] - west[0], east[1] - west[1])
                ry = 0.5 * math.hypot(south[0] - north[0], south[1] - north[1])
                well_label = f"{row_tag}{c + 1}"
                well_id = f"{self.roi_id}_{well_label}" if self.roi_id else well_label
                circles.append(
                    CircleROI(well_id, well_label, centre[0], centre[1], min(rx, ry), self.role)
                )
        return tuple(circles)


ROISpec: TypeAlias = RectROI | CircleROI | PolygonROI | WellGridROI


def _paint_circle(mask: NDArray[np.bool_], cx: float, cy: float, radius: float) -> None:
    height, width = mask.shape
    if radius <= 0.0 or height <= 0 or width <= 0:
        return
    r0, r1 = max(0, int(math.floor(cy - radius))), min(height, int(math.ceil(cy + radius)) + 1)
    c0, c1 = max(0, int(math.floor(cx - radius))), min(width, int(math.ceil(cx + radius)) + 1)
    if r0 >= r1 or c0 >= c1:
        return
    ys = np.arange(r0, r1, dtype=np.float64)[:, None] - cy
    xs = np.arange(c0, c1, dtype=np.float64)[None, :] - cx
    mask[r0:r1, c0:c1] |= (xs * xs + ys * ys) <= (radius * radius)


def _paint_polygon(mask: NDArray[np.bool_], vertices: tuple[tuple[float, float], ...]) -> None:
    height, width = mask.shape
    if len(vertices) < 3 or height <= 0 or width <= 0:
        return
    pts = np.asarray(vertices, dtype=np.float64)
    c0 = max(0, int(math.floor(float(np.min(pts[:, 0])))))
    c1 = min(width, int(math.ceil(float(np.max(pts[:, 0])))) + 1)
    r0 = max(0, int(math.floor(float(np.min(pts[:, 1])))))
    r1 = min(height, int(math.ceil(float(np.max(pts[:, 1])))) + 1)
    if r0 >= r1 or c0 >= c1:
        return
    ys = np.arange(r0, r1, dtype=np.float64)
    xs = np.arange(c0, c1, dtype=np.float64)
    sub = np.zeros((r1 - r0, c1 - c0), dtype=bool)
    count = len(vertices)
    for i in range(count):
        x0, y0 = vertices[i]
        x1, y1 = vertices[(i + 1) % count]
        if y0 == y1:
            continue
        active = (y0 > ys) != (y1 > ys)
        if np.any(active):
            x_cross = x0 + (ys[active] - y0) * ((x1 - x0) / (y1 - y0))
            sub[active] ^= xs[None, :] < x_cross[:, None]
    mask[r0:r1, c0:c1] |= sub


def rasterize_roi(roi: ROISpec, shape: tuple[int, int]) -> NDArray[np.bool_]:
    """Rasterize *roi* onto an ``(H, W)`` boolean pixel mask."""
    height, width = max(0, int(shape[0])), max(0, int(shape[1]))
    mask: NDArray[np.bool_] = np.zeros((height, width), dtype=bool)
    if height == 0 or width == 0:
        return mask
    if isinstance(roi, RectROI):
        if roi.width != 0.0 and roi.height != 0.0:
            x0, x1 = min(roi.x, roi.x + roi.width), max(roi.x, roi.x + roi.width)
            y0, y1 = min(roi.y, roi.y + roi.height), max(roi.y, roi.y + roi.height)
            r0, r1 = max(0, int(math.ceil(y0))), min(height, int(math.ceil(y1)))
            c0, c1 = max(0, int(math.ceil(x0))), min(width, int(math.ceil(x1)))
            if r0 < r1 and c0 < c1:
                mask[r0:r1, c0:c1] = True
        return mask
    if isinstance(roi, CircleROI):
        _paint_circle(mask, roi.cx, roi.cy, roi.radius)
        return mask
    if isinstance(roi, PolygonROI):
        _paint_polygon(mask, roi.vertices)
        return mask
    if isinstance(roi, WellGridROI):
        for well in roi.well_circles():
            _paint_circle(mask, well.cx, well.cy, well.radius)
        return mask
    raise TypeError(f"Unsupported ROI specification: {type(roi).__name__}")


def combined_arena_mask(rois: Sequence[ROISpec], shape: tuple[int, int]) -> NDArray[np.bool_]:
    """Combine inclusion ROIs (or full frame if none) and subtract ``exclusion`` ROIs."""
    height, width = max(0, int(shape[0])), max(0, int(shape[1]))
    inclusions = [roi for roi in rois if roi.role in _INCLUSION_ROLES]
    exclusions = [roi for roi in rois if roi.role == "exclusion"]
    mask: NDArray[np.bool_] = (
        np.zeros((height, width), dtype=bool)
        if inclusions
        else np.ones((height, width), dtype=bool)
    )
    for roi in inclusions:
        mask |= rasterize_roi(roi, (height, width))
    for roi in exclusions:
        mask &= ~rasterize_roi(roi, (height, width))
    return mask


def roi_to_dict(roi: ROISpec) -> dict[str, Any]:
    """Serialise one :data:`ROISpec` to a JSON- and TOML-compatible dict."""
    base = {"roi_id": roi.roi_id, "label": roi.label, "role": roi.role}
    if isinstance(roi, RectROI):
        return {
            "kind": "rect",
            **base,
            "x": float(roi.x),
            "y": float(roi.y),
            "width": float(roi.width),
            "height": float(roi.height),
        }
    if isinstance(roi, CircleROI):
        return {
            "kind": "circle",
            **base,
            "cx": float(roi.cx),
            "cy": float(roi.cy),
            "radius": float(roi.radius),
        }
    if isinstance(roi, PolygonROI):
        return {
            "kind": "polygon",
            **base,
            "vertices": [[float(px), float(py)] for px, py in roi.vertices],
        }
    if isinstance(roi, WellGridROI):
        return {
            "kind": "well_grid",
            **base,
            "rows": int(roi.rows),
            "cols": int(roi.cols),
            "corners": [[float(px), float(py)] for px, py in roi.corners],
            "well_radius_fraction": float(roi.well_radius_fraction),
        }
    raise TypeError(f"Unsupported ROI specification: {type(roi).__name__}")


def _parse_pairs(raw: object, field_name: str) -> tuple[tuple[float, float], ...]:
    if not isinstance(raw, (list, tuple)):
        raise ValueError(f"ROI field {field_name!r} must be a sequence of [x, y] pairs.")
    pairs: list[tuple[float, float]] = []
    for item in raw:
        if not isinstance(item, (list, tuple)) or len(item) != 2:
            raise ValueError(f"ROI field {field_name!r} entries must have length 2.")
        pairs.append((float(item[0]), float(item[1])))
    return tuple(pairs)


def roi_from_dict(raw: Mapping[str, Any]) -> ROISpec:
    """Deserialise one :data:`ROISpec` from a dict representation."""
    kind = str(raw.get("kind", ""))
    roi_id, label, role = (
        str(raw["roi_id"]),
        str(raw.get("label", "")),
        str(raw.get("role", "arena")),
    )
    if kind == "rect":
        return RectROI(
            roi_id,
            label,
            float(raw["x"]),
            float(raw["y"]),
            float(raw["width"]),
            float(raw["height"]),
            role,
        )
    if kind == "circle":
        return CircleROI(
            roi_id, label, float(raw["cx"]), float(raw["cy"]), float(raw["radius"]), role
        )
    if kind == "polygon":
        return PolygonROI(roi_id, label, _parse_pairs(raw["vertices"], "vertices"), role)
    if kind == "well_grid":
        return WellGridROI(
            roi_id,
            label,
            int(raw["rows"]),
            int(raw["cols"]),
            _parse_pairs(raw["corners"], "corners"),
            float(raw.get("well_radius_fraction", 0.42)),
            role,
        )
    raise ValueError(f"Unknown ROI kind: {kind!r}")


class ROIStore:
    """In-memory per-camera ROI and physical ROI calibration collection for a session."""

    def __init__(self) -> None:
        self._by_camera: dict[str, tuple[ROISpec, ...]] = {}
        self._calibrations: dict[str, PhysicalROICalibration] = {}

    def for_camera(self, camera_id: str) -> tuple[ROISpec, ...]:
        """Return the immutable tuple of ROIs configured for *camera_id*."""
        return self._by_camera.get(str(camera_id), ())

    def set_camera(self, camera_id: str, rois: Sequence[ROISpec]) -> None:
        """Replace *camera_id*'s ROIs, removing empty entries."""
        items = tuple(rois)
        if items:
            self._by_camera[str(camera_id)] = items
        else:
            self._by_camera.pop(str(camera_id), None)

    def forget_camera(self, camera_id: str) -> None:
        """Remove any stored ROIs and physical calibration for *camera_id*."""
        self._by_camera.pop(str(camera_id), None)
        self._calibrations.pop(str(camera_id), None)

    def all_cameras(self) -> dict[str, tuple[ROISpec, ...]]:
        """Return a shallow copy of ``camera_id -> tuple[ROISpec, ...]``."""
        return dict(self._by_camera)

    def calibration_for(self, camera_id: str) -> PhysicalROICalibration | None:
        """Return the accepted :class:`PhysicalROICalibration` for *camera_id*, or ``None``."""
        return self._calibrations.get(str(camera_id))

    def set_calibration(self, camera_id: str, calib: PhysicalROICalibration | None) -> None:
        """Store or clear *camera_id*'s physical ROI calibration."""
        if calib is None:
            self._calibrations.pop(str(camera_id), None)
        else:
            self._calibrations[str(camera_id)] = calib

    def all_calibrations(self) -> dict[str, PhysicalROICalibration]:
        """Return a shallow copy of ``camera_id -> PhysicalROICalibration``."""
        return dict(self._calibrations)

    def clear(self) -> None:
        """Drop ROIs and physical calibrations across all cameras."""
        self._by_camera.clear()
        self._calibrations.clear()

    def to_dict(self) -> dict[str, list[dict[str, Any]]]:
        """Serialise all non-empty camera ROI tuples for ``.avv`` persistence."""
        return {
            cam: [roi_to_dict(r) for r in rois] for cam, rois in self._by_camera.items() if rois
        }

    def load(self, raw: Mapping[str, Any]) -> None:
        """Replace stored ROIs from a session dictionary payload."""
        self._by_camera.clear()
        for camera_id, entries in raw.items():
            if camera_id and isinstance(entries, (list, tuple)):
                parsed = tuple(roi_from_dict(item) for item in entries if isinstance(item, Mapping))
                if parsed:
                    self._by_camera[str(camera_id)] = parsed

    def calibrations_to_dict(self) -> dict[str, dict[str, Any]]:
        """Serialise all per-camera physical ROI calibrations for ``.avv`` persistence."""
        return {cam: calibration_to_dict(cal) for cam, cal in self._calibrations.items()}

    def load_calibrations(self, raw: Mapping[str, Any]) -> None:
        """Replace stored physical ROI calibrations from a session dictionary payload."""
        self._calibrations.clear()
        for camera_id, item in raw.items():
            if camera_id and isinstance(item, Mapping):
                self._calibrations[str(camera_id)] = calibration_from_dict(item)


def roi_sidecar_path(video_path: Path | str) -> Path:
    """Return the ``_avialroi.toml`` sidecar path beside *video_path* (D-160)."""
    return sidecar_names.beside(video_path, ROI_SUFFIX)


def is_roi_path(path: Path | str) -> bool:
    """Return whether *path* is an AvialSync ``_avialroi.toml`` sidecar."""
    return Path(path).name.lower().endswith(ROI_SUFFIX)


def write_rois(
    video_path: Path | str,
    rois: Sequence[ROISpec],
    calibration: PhysicalROICalibration | None = None,
) -> Path:
    """Atomically write *rois* and optional *calibration* to ``_avialroi.toml`` (D-197)."""
    target = Path(video_path) if is_roi_path(video_path) else roi_sidecar_path(video_path)
    lines = [f"format = {toml_format.toml_value(ROI_FORMAT)}", "version = 1"]
    for roi in rois:
        lines.extend(["", "[[roi]]"])
        lines.extend(f"{k} = {toml_format.toml_value(v)}" for k, v in roi_to_dict(roi).items())
    if calibration is not None:
        lines.extend(calibration_toml_lines(calibration))
    return toml_format.write_atomic(target, lines, kind="roi")


def _load_roi_document(video_path: Path | str) -> tuple[Path, dict[str, Any]] | None:
    target = Path(video_path) if is_roi_path(video_path) else roi_sidecar_path(video_path)
    if not target.is_file():
        return None
    document = tomllib.loads(artifact_io.read_text(target))
    fmt = document.get("format", ROI_FORMAT)
    if fmt != ROI_FORMAT:
        raise ValueError(f"Unsupported ROI sidecar format in {target.name}: {fmt!r}")
    return target, document


def read_rois(video_path: Path | str) -> tuple[ROISpec, ...]:
    """Read ROIs from *video_path*'s ``_avialroi.toml`` sidecar, or ``()`` if absent."""
    loaded = _load_roi_document(video_path)
    if loaded is None:
        return ()
    target, document = loaded
    entries = document.get("roi", [])
    if not isinstance(entries, list):
        raise ValueError(f"Malformed [[roi]] table list in {target.name}.")
    return tuple(roi_from_dict(item) for item in entries if isinstance(item, Mapping))


def read_roi_calibration(video_path: Path | str) -> PhysicalROICalibration | None:
    """Read optional ``[calibration]`` from *video_path*'s ``_avialroi.toml`` sidecar."""
    loaded = _load_roi_document(video_path)
    if loaded is None:
        return None
    _target, document = loaded
    raw = document.get("calibration")
    return calibration_from_dict(raw) if isinstance(raw, Mapping) else None
