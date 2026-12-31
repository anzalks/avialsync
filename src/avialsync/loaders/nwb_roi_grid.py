"""Every ROI of an NWB plane segmentation, tiled into one picture per frame.

A plane segmentation names cells by their masks. Shown one series at a time, a
file with hundreds of ROIs offers one field of view -- or, for patch-scanned
acquisitions that store a small window per cell, one cell. This source lays
every ROI out as a tile of one grid image, so the imaging pane shows them all at
the playhead with its levels, averaging, zoom and time mapping unchanged.

Each tile shows the best evidence the file holds, never a reconstruction:

* **Raw crops** when an image series on the same imaging plane covers every
  mask: the tile is that series' pixels around the ROI, frame by frame.
* **Response on the mask** otherwise: the ROI's mask, its pixels set to the
  ROI's value at that frame in the file's ``RoiResponseSeries`` (ΔF/F before
  fluorescence). This is a map of a measured trace, not imaging, and the source
  says so in its label and timing.

Pixels outside a mask, and the one-pixel gutters between tiles, are NaN: drawn
black and ignored by the automatic levels, so a window is measured on cells.
"""

from __future__ import annotations

import threading
from collections import OrderedDict
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

from avialsync.core.errors import SourceOpenError
from avialsync.core.imaging_rois import extract_cropped_mask_rois
from avialsync.core.source import ImagingMetadata, ImagingSource
from avialsync.loaders import nwb_format, nwb_read
from avialsync.loaders.nwb_format import SeriesInfo
from avialsync.loaders.nwb_storage import children, is_dataset, is_group
from avialsync.loaders.roi_grid_layout import geometry, pack

__all__ = ["NWBRoiGridSource", "RoiGrid", "find_roi_grids", "plane_rois_for_series"]

#: Response series preferred for the mask view, most interpretable first.
_RESPONSE_PARENTS = ("DfOverF", "Fluorescence")
_MASK_CACHE_LIMIT = 8
_MASK_CACHE_LOCK = threading.Lock()
_MASK_CACHE: OrderedDict[
    tuple[str, int, int, str], tuple[tuple[np.ndarray, ...], tuple[tuple[int, int], ...]]
] = OrderedDict()


@dataclass(frozen=True)
class RoiGrid:
    """One plane segmentation the grid can show, found without reading samples."""

    path: str
    name: str
    roi_count: int
    mode: str  # "raw" or "response"
    series: str  # the image or response series the tiles are read from


def _type(group: Any) -> str:
    value = group.attrs.get("neurodata_type", "")
    return value.decode() if isinstance(value, bytes) else str(value)


def _segmentations(handle: Any) -> Iterator[Any]:
    processing = handle.get("processing")
    if not is_group(processing):
        return
    for module in children(processing):
        if not is_group(module):
            continue
        for interface in children(module):
            if not is_group(interface) or _type(interface) != "ImageSegmentation":
                continue
            for table in children(interface):
                if is_group(table) and _type(table) == "PlaneSegmentation":
                    yield table


def _link_target(group: Any, name: str) -> Any:
    """The object an NWB link points at, or ``None``.

    Compared by identity, not by ``.name``: h5py names a linked group by the
    path it was reached through, so two links to one plane have two names.
    """
    try:
        return group[name]
    except (KeyError, ValueError, OSError):
        return None


def _region_table(handle: Any, region: Any) -> str | None:
    try:
        return str(handle[region.attrs["table"]].name)
    except (KeyError, TypeError, ValueError, OSError):
        return None


def _masks(table: Any) -> tuple[list[np.ndarray], list[tuple[int, int]]]:
    """Each ROI's mask cropped to its bounding box, and the box's top-left corner.

    ``pixel_mask`` rows are ``(x, y, weight)`` with x the column; ``image_mask``
    is one full-field array per ROI. Both are read once, at open.
    """
    if is_dataset(table.get("pixel_mask")) and is_dataset(table.get("pixel_mask_index")):
        pixels = np.asarray(table["pixel_mask"][()])
        ends = np.asarray(table["pixel_mask_index"][()], dtype=np.int64)
        starts = np.concatenate([[0], ends[:-1]])
        crops, corners = [], []
        for start, end in zip(starts, ends, strict=True):
            # Some writers list every pixel of a cell's patch and mark the cell
            # by weight; the box is the cell's, or a tile is mostly empty patch.
            weights = np.asarray(pixels["weight"][start:end], np.float32)
            inside = weights != 0
            rows = np.asarray(pixels["y"][start:end], dtype=np.int64)[inside]
            cols = np.asarray(pixels["x"][start:end], dtype=np.int64)[inside]
            if not len(rows):
                crops.append(np.full((1, 1), np.nan, np.float32))
                corners.append((0, 0))
                continue
            top, left = int(rows.min()), int(cols.min())
            crop = np.full((rows.max() - top + 1, cols.max() - left + 1), np.nan, np.float32)
            crop[rows - top, cols - left] = weights[inside]
            crops.append(crop)
            corners.append((top, left))
        return crops, corners
    if is_dataset(table.get("image_mask")):
        images = table["image_mask"]
        crops, corners = [], []
        for index in range(images.shape[0]):
            image = np.asarray(images[index], dtype=np.float32)
            rows, cols = np.nonzero(image)
            if not len(rows):
                crops.append(np.full((1, 1), np.nan, np.float32))
                corners.append((0, 0))
                continue
            top, left = int(rows.min()), int(cols.min())
            crop = image[top : rows.max() + 1, left : cols.max() + 1].copy()
            crop[crop == 0] = np.nan
            crops.append(crop)
            corners.append((top, left))
        return crops, corners
    raise SourceOpenError(f"{table.name} stores no pixel or image masks.")


def _response_series(
    handle: Any, contents: nwb_format.FileContents, table_path: str
) -> SeriesInfo | None:
    """The response series whose ROIs are rows of *table_path*, ΔF/F first."""
    found = []
    for info in contents.of_kind("signal"):
        group = handle[info.path]
        region = group.get("rois")
        if is_dataset(region) and _region_table(handle, region) == table_path:
            parent = info.path.rstrip("/").split("/")[-2] if info.path.count("/") > 1 else ""
            rank = _RESPONSE_PARENTS.index(parent) if parent in _RESPONSE_PARENTS else 99
            found.append((rank, info.path, info))
    return min(found, key=lambda item: item[:2])[2] if found else None


def _raw_series(
    handle: Any,
    contents: nwb_format.FileContents,
    table: Any,
    extent: tuple[int, int],
    corners: list[tuple[int, int]] | None = None,
) -> SeriesInfo | None:
    """An image series on the segmentation's plane whose frame covers every mask."""
    if corners is not None and any(top < 0 or left < 0 for top, left in corners):
        return None
    plane = _link_target(table, "imaging_plane")
    if plane is None:
        return None
    for info in contents.of_kind("imaging"):
        if len(info.frame_shape) != 2:
            continue
        if _link_target(handle[info.path], "imaging_plane") != plane:
            continue  # h5py and Zarr objects compare equal when they are one object
        if info.frame_shape[0] >= extent[0] and info.frame_shape[1] >= extent[1]:
            return info
    return None


def _cached_masks(container: Path, table: Any) -> tuple[list[np.ndarray], list[tuple[int, int]]]:
    """Read a segmentation's masks once across discovery, probe, and reader workers."""
    key: tuple[str, int, int, str] | None = None
    try:
        resolved = container.resolve()
        if resolved.is_file():
            stat = resolved.stat()
            key = (str(resolved), int(stat.st_mtime_ns), int(stat.st_size), str(table.name))
    except OSError:
        key = None
    if key is not None:
        with _MASK_CACHE_LOCK:
            cached = _MASK_CACHE.get(key)
            if cached is not None:
                _MASK_CACHE.move_to_end(key)
                return list(cached[0]), list(cached[1])
    crops, corners = _masks(table)
    for crop in crops:
        crop.setflags(write=False)
    if key is not None:
        with _MASK_CACHE_LOCK:
            _MASK_CACHE[key] = (tuple(crops), tuple(corners))
            while len(_MASK_CACHE) > _MASK_CACHE_LIMIT:
                _MASK_CACHE.popitem(last=False)
    return crops, corners


def find_roi_grids(path: Path, contents: nwb_format.FileContents | None = None) -> list[RoiGrid]:
    """Plane segmentations in *path* that the grid can show, with what it would show."""
    contents = contents or nwb_format.scan(path)
    grids: list[RoiGrid] = []
    with nwb_format.open_file(path) as handle:
        for table in _segmentations(handle):
            try:
                crops, corners = _cached_masks(path, table)
            except SourceOpenError:
                continue
            extent = _extent(crops, corners)
            raw = _raw_series(handle, contents, table, extent, corners)
            response = None if raw else _response_series(handle, contents, str(table.name))
            source = raw or response
            if source is None:
                continue
            grids.append(
                RoiGrid(
                    path=str(table.name),
                    name=str(table.name).rsplit("/", 1)[-1],
                    roi_count=len(crops),
                    mode="raw" if raw else "response",
                    series=source.path,
                )
            )
    return grids


def plane_rois_for_series(
    container: Path, handle: Any, series_info: SeriesInfo
) -> tuple[dict[str, tuple[int, int, int, int]], dict[str, tuple[tuple[float, float], ...]]]:
    """Return full-field ``(roi_boxes, roi_contours)`` for a 2D series plane segmentation."""
    if len(series_info.frame_shape) != 2:
        return {}, {}
    try:
        series_group = handle[series_info.path]
    except (KeyError, ValueError, OSError):
        return {}, {}
    plane = _link_target(series_group, "imaging_plane")
    if plane is None:
        return {}, {}
    for table in _segmentations(handle):
        if _link_target(table, "imaging_plane") != plane:
            continue
        try:
            crops, corners = _cached_masks(container, table)
        except SourceOpenError:
            continue
        if not crops or any(top < 0 or left < 0 for top, left in corners):
            continue
        extent = _extent(crops, corners)
        if series_info.frame_shape[0] < extent[0] or series_info.frame_shape[1] < extent[1]:
            continue
        table_ids = (
            np.asarray(table["id"][()], dtype=np.int64)
            if is_dataset(table.get("id"))
            else np.arange(len(crops), dtype=np.int64)
        )
        names = [f"roi{int(i)}" for i in table_ids[: len(crops)]]
        return extract_cropped_mask_rois(crops, corners, names)
    return {}, {}


def _extent(crops: list[np.ndarray], corners: list[tuple[int, int]]) -> tuple[int, int]:
    return (
        max(top + crop.shape[0] for crop, (top, _) in zip(crops, corners, strict=True)),
        max(left + crop.shape[1] for crop, (_, left) in zip(crops, corners, strict=True)),
    )


class NWBRoiGridSource(ImagingSource):
    """All ROIs of one plane segmentation, one tile each, in a single picture."""

    def __init__(self) -> None:
        self._context: Any = None
        self._handle: Any = None
        self._info: SeriesInfo | None = None
        self._mode = ""
        self._frames = np.empty(0, dtype=np.int64)
        self._crops: list[np.ndarray] = []
        self._corners: list[tuple[int, int]] = []
        self._columns = np.empty(0, dtype=np.int64)
        self._shape = (0, 0)
        self._grid = (0, 0)
        self._tile = (0, 0)
        self._valid_flat = np.empty(0, dtype=np.intp)
        self._valid_weights = np.empty(0, dtype=np.float32)
        self._valid_cols = np.empty(0, dtype=np.intp)
        self._raw_slices: list[tuple[slice, slice, slice, slice]] = []

    @classmethod
    def display_name(cls) -> str:
        return "ROI Grid (NWB)"

    @classmethod
    def can_open(cls, path: Path) -> float:
        named = nwb_format.split_object_path(path)
        return 0.99 if named is not None and "/ImageSegmentation/" in named[1] else 0.0

    def label(self) -> str:
        """Say what the tiles are: raw pixels, or a trace drawn on masks."""
        if self._info is None:
            return "ROI Grid (NWB)"
        response = self._info.path.rstrip("/").split("/")[-2]
        what = "raw crops" if self._mode == "raw" else f"{response} on ROI masks"
        return f"{len(self._crops)} ROIs — {what}"

    def open(self, path: Path, config: dict[str, Any]) -> ImagingMetadata:
        named = nwb_format.split_object_path(path)
        if named is None:
            raise SourceOpenError("Choose a plane segmentation inside the NWB file.")
        container, table_path = named
        contents = nwb_format.scan(container)
        self._context = nwb_format.open_file(container)
        self._handle = self._context.__enter__()
        try:
            table = self._handle.get(table_path)
            if not is_group(table) or _type(table) != "PlaneSegmentation":
                raise SourceOpenError(f"{table_path} is not a plane segmentation.")
            self._crops, self._corners = _cached_masks(container, table)
            table_ids = (
                np.asarray(table["id"][()], dtype=np.int64)
                if is_dataset(table.get("id"))
                else np.arange(len(self._crops), dtype=np.int64)
            )
            raw = _raw_series(
                self._handle, contents, table, _extent(self._crops, self._corners), self._corners
            )
            if raw is not None:
                self._mode, self._info = "raw", raw
                self._columns = np.arange(len(self._crops))
                roi_names = [f"roi{int(i)}" for i in table_ids[: len(self._crops)]]
            else:
                response = _response_series(self._handle, contents, table_path)
                if response is None:
                    raise SourceOpenError(
                        f"{table_path} has no image series or ROI response to show."
                    )
                self._mode, self._info = "response", response
                region = np.asarray(self._handle[response.path]["rois"][()], dtype=np.int64).ravel()
                response_cols = len(response.channel_names())
                if len(region) == 0 or len(region) > response_cols:
                    raise SourceOpenError(
                        f"{response.path} ROI region indices ({len(region)}) do not match "
                        f"its {response_cols} column(s)."
                    )
                if any(int(row) < 0 or int(row) >= len(self._crops) for row in region):
                    raise SourceOpenError(
                        f"{response.path} references an out-of-range ROI index in {table_path}."
                    )
                # Column j of the response is ROI region[j]; tiles follow the
                # response's column order, so tile j is column j.
                self._crops = [self._crops[int(row)] for row in region]
                self._corners = [self._corners[int(row)] for row in region]
                self._columns = np.arange(len(region))
                roi_names = [
                    f"roi{int(table_ids[int(row)])}"
                    if 0 <= int(row) < len(table_ids)
                    else f"roi{int(row)}"
                    for row in region
                ]
            times = nwb_read.read_times(self._handle, self._info, 0, self._info.length)
            usable = np.isfinite(times)
            if len(times) > 1:
                usable[1:] &= times[1:] > np.maximum.accumulate(times[:-1])
            self._frames = np.flatnonzero(usable)
            if not len(self._frames):
                raise SourceOpenError(f"{self._info.name} has no frame with a usable timestamp.")
            self._layout()
            grid_cols = max(1, self._grid[1])
            tile_h, tile_w = self._tile
            tile_corners = [
                ((pos // grid_cols) * tile_h, (pos % grid_cols) * tile_w)
                for pos in range(min(len(self._crops), len(roi_names)))
            ]
            roi_boxes, roi_contours = extract_cropped_mask_rois(
                self._crops[: len(tile_corners)], tile_corners, roi_names[: len(tile_corners)]
            )
            return ImagingMetadata(
                frame_count=len(self._frames),
                height=self._shape[0],
                width=self._shape[1],
                dtype="float32",
                frame_times=times[self._frames],
                timing_source=("NWB timestamps" if self._info.has_timestamps else "NWB frame rate"),
                dataset=table_path,
                channel_count=1,
                roi_boxes=roi_boxes,
                roi_contours=roi_contours,
            )
        except BaseException:
            self.close()
            raise

    def _layout(self) -> None:
        """Choose tile size and precompute vectorized mosaic indices for fast frame reads."""
        self._grid, self._tile, self._shape = geometry(self._crops)
        cols = max(1, self._grid[1])
        tile_h, tile_w = self._tile
        if self._mode == "raw":
            self._raw_slices = [
                (
                    slice((idx // cols) * tile_h, (idx // cols) * tile_h + crop.shape[0]),
                    slice((idx % cols) * tile_w, (idx % cols) * tile_w + crop.shape[1]),
                    slice(top, top + crop.shape[0]),
                    slice(left, left + crop.shape[1]),
                )
                for idx, (crop, (top, left)) in enumerate(
                    zip(self._crops, self._corners, strict=True)
                )
            ]
            self._valid_flat = np.empty(0, dtype=np.intp)
            self._valid_weights = np.empty(0, dtype=np.float32)
            self._valid_cols = np.empty(0, dtype=np.intp)
        else:
            self._raw_slices = []
            weight_mosaic = pack(self._crops, self._grid, self._tile, self._shape)
            col_tiles = [
                np.where(np.isfinite(crop), np.float32(col), np.float32(np.nan))
                for crop, col in zip(self._crops, self._columns, strict=True)
            ]
            col_mosaic = pack(col_tiles, self._grid, self._tile, self._shape)
            flat = np.flatnonzero(np.isfinite(weight_mosaic))
            self._valid_flat = flat.astype(np.intp, copy=False)
            self._valid_weights = weight_mosaic.ravel()[flat].astype(np.float32, copy=True)
            self._valid_cols = col_mosaic.ravel()[flat].astype(np.intp, copy=True)

    def read_frame(self, index: int, channel: int = 0) -> np.ndarray:
        """Compose frame *index*: every ROI's tile in reading order."""
        if self._info is None or self._handle is None:
            raise SourceOpenError("ROI grid is not open.")
        if not 0 <= index < len(self._frames) or channel != 0:
            raise IndexError(index if channel == 0 else channel)
        stored = int(self._frames[index])
        if self._mode == "raw":
            frame = nwb_read.read_frames(self._handle, self._info, stored, stored + 1)[0]
            # The whole box around each cell, not only its mask: the neuropil
            # beside a cell is how its signal is judged.
            out = np.full(self._shape, np.nan, dtype=np.float32)
            for dst_y, dst_x, src_y, src_x in self._raw_slices:
                out[dst_y, dst_x] = frame[src_y, src_x]
            return out
        values = np.asarray(
            nwb_read.read_values(self._handle, self._info, stored, stored + 1)[0],
            dtype=np.float32,
        )
        out = np.full(self._shape, np.nan, dtype=np.float32)
        if len(self._valid_flat):
            out.ravel()[self._valid_flat] = self._valid_weights * values[self._valid_cols]
        return out

    def close(self) -> None:
        if self._context is not None:
            self._context.__exit__(None, None, None)
        self._context = None
        self._handle = None
        self._info = None
