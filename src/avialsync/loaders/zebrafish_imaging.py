"""Two-photon imaging stack loader with live Cellpose ROI fluorescence channel and contours."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import h5py
import numpy as np

from avialsync.core.errors import SourceOpenError
from avialsync.core.source import ImagingMetadata, ImagingSource
from avialsync.loaders.zebrafish_format import strictly_increasing_indices

_CELLPOSE_BG_LABEL = 9999
_MAX_CACHED_F_ELEMENTS = 8_000_000
#: Raw-data chunk cache sized for multi-frame gzipped 2P chunks (e.g. 52x799x399 uint16 = 33 MB).
_HDF5_RDCC_NBYTES = 128 * 1024 * 1024
_HDF5_RDCC_NSLOTS = 10007


@dataclass
class _OpenPlaneRepeat:
    """Open HDF5 handles and precomputed Cellpose mask lookup for one plane repeat."""

    group_name: str
    frame_indices: np.ndarray
    mc_ds: h5py.Dataset | None
    raw_ds: h5py.Dataset | None
    time_avg_plane: np.ndarray | None
    pixel_unit_idx: np.ndarray | None
    f_cached: np.ndarray | None
    f_ds: h5py.Dataset | None


def read_plane_timestamps(m_grp: Any, p_grp: Any) -> np.ndarray:
    """Read Unix timestamps from ``imaging_information[:, 0]`` across main or preprocessed HDF5."""
    info_ds = None
    if isinstance(m_grp, h5py.Group) and "raw_data/fish00/imaging_information" in m_grp:
        info_ds = m_grp["raw_data/fish00/imaging_information"]
    elif isinstance(p_grp, h5py.Group) and "preprocessed_data/fish00/imaging_information" in p_grp:
        info_ds = p_grp["preprocessed_data/fish00/imaging_information"]
    if not isinstance(info_ds, h5py.Dataset) or info_ds.shape[0] == 0:
        raise SourceOpenError("Missing imaging_information timestamp table in 2P plane group.")
    col0 = info_ds[:] if info_ds.ndim == 1 else info_ds[:, 0]
    return np.asarray(col0, dtype=np.float64).reshape(-1)


def _extract_rois_from_cellpose(
    cp_grp: h5py.Group,
) -> tuple[
    dict[str, tuple[int, int, int, int]],
    dict[str, tuple[tuple[float, float], ...]],
    np.ndarray,
]:
    """Read ROI bounding boxes, polygon contours, and fast ``(H, W) -> unit_slot`` LUT."""
    masks = np.asarray(cp_grp["masks"][:, :], dtype=np.int64)
    unit_names = np.asarray(cp_grp["unit_names"][:], dtype=np.int64).reshape(-1)
    max_label = int(
        max(
            int(masks.max()) if masks.size else 0,
            int(unit_names.max()) if unit_names.size else 0,
        )
    )
    lut = np.full(max_label + 1, -1, dtype=np.int32)
    valid_units = unit_names[(unit_names >= 0) & (unit_names != _CELLPOSE_BG_LABEL)]
    for pos, uid in enumerate(unit_names.tolist()):
        if 0 <= uid <= max_label and uid != _CELLPOSE_BG_LABEL:
            lut[uid] = pos
    pixel_unit_idx = lut[np.clip(masks, 0, max_label)]

    roi_boxes: dict[str, tuple[int, int, int, int]] = {}
    roi_contours: dict[str, tuple[tuple[float, float], ...]] = {}
    contours_grp = cp_grp.get("unit_contours")
    masks_grp = cp_grp.get("unit_masks")

    for uid in valid_units.tolist():
        roi_key = f"roi{int(uid)}"
        uid_str = str(int(uid))
        box, poly = _unit_geometry(uid, uid_str, masks, contours_grp, masks_grp)
        if box is not None:
            roi_boxes[roi_key] = box
        if poly is not None:
            roi_contours[roi_key] = poly

    return roi_boxes, roi_contours, pixel_unit_idx


def _unit_geometry(
    uid: int,
    uid_str: str,
    masks: np.ndarray,
    contours_grp: Any,
    masks_grp: Any,
) -> tuple[tuple[int, int, int, int] | None, tuple[tuple[float, float], ...] | None]:
    if isinstance(contours_grp, h5py.Group) and uid_str in contours_grp:
        raw_c = np.asarray(contours_grp[uid_str][:, :], dtype=np.float64)
        if raw_c.ndim == 2 and raw_c.shape[0] >= 3 and raw_c.shape[1] >= 2:
            pts = raw_c[:, :2]
            x0, x1 = int(np.floor(pts[:, 0].min())), int(np.ceil(pts[:, 0].max()))
            y0, y1 = int(np.floor(pts[:, 1].min())), int(np.ceil(pts[:, 1].max()))
            box = (x0, y0, max(1, x1 - x0 + 1), max(1, y1 - y0 + 1))
            return box, tuple((float(pt[0]), float(pt[1])) for pt in pts)
    if isinstance(masks_grp, h5py.Group) and uid_str in masks_grp:
        coords = np.asarray(masks_grp[uid_str][:, :], dtype=np.int64)
        if coords.ndim == 2 and coords.shape[0] >= 2 and coords.shape[1] > 0:
            ys_i, xs_i = coords[0], coords[1]
            x0, x1, y0, y1 = int(xs_i.min()), int(xs_i.max()), int(ys_i.min()), int(ys_i.max())
            return (x0, y0, max(1, x1 - x0 + 1), max(1, y1 - y0 + 1)), None
    ys_m, xs_m = np.nonzero(masks == uid)
    if xs_m.size > 0:
        x0, x1, y0, y1 = int(xs_m.min()), int(xs_m.max()), int(ys_m.min()), int(ys_m.max())
        return (x0, y0, max(1, x1 - x0 + 1), max(1, y1 - y0 + 1)), None
    return None, None


class ZebrafishImagingSource(ImagingSource):
    """Lazy 2P plane reader with optional live Cellpose ROI fluorescence channel."""

    def __init__(self) -> None:
        self._handles: dict[Path, h5py.File] = {}
        self._repeats: list[_OpenPlaneRepeat] = []
        self._cum_lengths: np.ndarray = np.empty(0, dtype=np.int64)
        self._mode: str = "mc_rois"
        self._channel_count: int = 1
        self._height: int = 0
        self._width: int = 0

    @classmethod
    def display_name(cls) -> str:
        return "Imaging Stack (2P)"

    @classmethod
    def display_aliases(cls) -> list[str]:
        return ["Imaging Stack (2P + Cellpose ROIs)", "Imaging Stack (2P Raw)"]

    @classmethod
    def can_open(cls, path: Path) -> float:
        return 0.0

    def _get_h5(self, path: Path | None) -> h5py.File | None:
        if path is None or not path.is_file():
            return None
        resolved = path.resolve()
        if resolved not in self._handles:
            self._handles[resolved] = h5py.File(
                resolved,
                "r",
                rdcc_nbytes=_HDF5_RDCC_NBYTES,
                rdcc_nslots=_HDF5_RDCC_NSLOTS,
                rdcc_w0=0.75,
            )
        return self._handles[resolved]

    def open(self, path: Path, config: dict[str, Any]) -> ImagingMetadata:
        self.close()
        self._mode = str(config.get("mode", "mc_rois"))
        raw_repeats = config.get("repeats")
        if raw_repeats:
            repeat_cfgs = [dict(r) for r in raw_repeats]
        else:
            repeat_cfgs = [
                {
                    "group": str(config.get("group", "")),
                    "main_h5": config.get("main_h5"),
                    "preproc_h5": config.get("preproc_h5"),
                }
            ]
        start_off = float(config.get("start", 0.0))
        origin_cfg = config.get("epoch_origin")
        try:
            return self._open_repeats(path, repeat_cfgs, start_off, origin_cfg)
        except BaseException:
            self.close()
            raise

    def _open_repeats(
        self,
        path: Path,
        repeat_cfgs: list[dict[str, Any]],
        start_off: float,
        origin_cfg: Any,
    ) -> ImagingMetadata:
        all_times: list[np.ndarray] = []
        roi_boxes: dict[str, tuple[int, int, int, int]] = {}
        roi_contours: dict[str, tuple[tuple[float, float], ...]] = {}
        any_cellpose = False
        using_time_avg_only = True
        base_dtype = "uint16"
        last_time = -np.inf

        for rcfg in repeat_cfgs:
            loaded = self._open_one_repeat(path, rcfg, start_off, origin_cfg, last_time)
            if loaded is None:
                continue
            rep, clean_t, boxes, contours, has_cp, has_movie, dt_name = loaded
            last_time = float(clean_t[-1])
            all_times.append(clean_t)
            self._repeats.append(rep)
            any_cellpose = any_cellpose or has_cp
            if has_movie:
                using_time_avg_only = False
            base_dtype = dt_name
            if not roi_boxes and boxes:
                roi_boxes, roi_contours = boxes, contours

        if not self._repeats or not all_times:
            raise SourceOpenError(f"No valid timed 2P frames in {path.name}")
        frame_times = np.concatenate(all_times).astype(np.float64)
        if frame_times.size < 2:
            raise SourceOpenError(f"2P plane {path.name} requires at least 2 frames.")
        self._cum_lengths = np.cumsum([len(r.frame_indices) for r in self._repeats], dtype=np.int64)
        self._channel_count = 2 if (self._mode != "raw" and any_cellpose) else 1
        ch_names, meta_dtype = self._channel_labels(using_time_avg_only, base_dtype)
        return ImagingMetadata(
            frame_count=int(frame_times.size),
            height=self._height,
            width=self._width,
            dtype=meta_dtype,
            frame_times=frame_times,
            timing_source="imaging_information[:, 0] (HDF5 Unix timestamps)",
            dataset=",".join(rep.group_name for rep in self._repeats),
            channel_count=self._channel_count,
            channel_names=ch_names,
            roi_boxes=roi_boxes,
            roi_contours=roi_contours,
        )

    def _load_cellpose_for_repeat(
        self, p_grp: Any, f_limit: int
    ) -> tuple[
        dict[str, tuple[int, int, int, int]],
        dict[str, tuple[tuple[float, float], ...]],
        np.ndarray | None,
        np.ndarray | None,
        h5py.Dataset | None,
        int,
        bool,
    ]:
        cp_grp = (
            p_grp.get("preprocessed_data/fish00/cellpose_segmentation")
            if (self._mode != "raw" and isinstance(p_grp, h5py.Group))
            else None
        )
        if not (isinstance(cp_grp, h5py.Group) and "F" in cp_grp and "masks" in cp_grp):
            return {}, {}, None, None, None, f_limit, False
        cand = cp_grp["F"]
        if not (isinstance(cand, h5py.Dataset) and cand.ndim == 2):
            return {}, {}, None, None, None, f_limit, False
        limit = min(f_limit, int(cand.shape[1]))
        boxes, contours, pix_lut = _extract_rois_from_cellpose(cp_grp)
        if cand.size <= _MAX_CACHED_F_ELEMENTS:
            return (
                boxes,
                contours,
                pix_lut,
                np.asarray(cand[:, :limit], dtype=np.float32),
                None,
                limit,
                True,
            )
        return boxes, contours, pix_lut, None, cand, limit, True

    def _open_one_repeat(
        self,
        path: Path,
        rcfg: dict[str, Any],
        start_off: float,
        origin_cfg: Any,
        last_time: float,
    ) -> (
        tuple[
            _OpenPlaneRepeat,
            np.ndarray,
            dict[str, tuple[int, int, int, int]],
            dict[str, tuple[tuple[float, float], ...]],
            bool,
            bool,
            str,
        ]
        | None
    ):
        gname = str(rcfg.get("group") or "")
        m_h5 = self._get_h5(Path(str(rcfg["main_h5"])) if rcfg.get("main_h5") else None)
        p_h5 = self._get_h5(Path(str(rcfg["preproc_h5"])) if rcfg.get("preproc_h5") else None)
        m_grp = m_h5[gname] if (m_h5 is not None and gname in m_h5) else None
        p_grp = p_h5[gname] if (p_h5 is not None and gname in p_h5) else None
        if m_grp is None and p_grp is None:
            raise SourceOpenError(f"2P plane group {gname!r} not found for {path.name}")
        raw_ts = read_plane_timestamps(m_grp, p_grp)
        mc_ds, raw_ds, avg_plane, f_limit, h, w, dt_name = self._resolve_anatomy_datasets(
            m_grp, p_grp, len(raw_ts)
        )
        if self._height == 0:
            self._height, self._width = h, w
        boxes, contours, pix_lut, f_cached, f_ds, f_limit, has_cp = self._load_cellpose_for_repeat(
            p_grp, f_limit
        )
        clean_t, idx = strictly_increasing_indices(raw_ts[:f_limit])
        if origin_cfg is not None:
            clean_t = np.ascontiguousarray(
                start_off + (clean_t - float(origin_cfg)), dtype=np.float64
            )
        keep = clean_t > last_time
        clean_t, idx = clean_t[keep], idx[keep]
        if clean_t.size == 0:
            return None
        rep = _OpenPlaneRepeat(gname, idx, mc_ds, raw_ds, avg_plane, pix_lut, f_cached, f_ds)
        return (
            rep,
            clean_t,
            boxes,
            contours,
            has_cp,
            (mc_ds is not None or raw_ds is not None),
            dt_name,
        )

    def _channel_labels(
        self, using_time_avg_only: bool, base_dtype: str
    ) -> tuple[tuple[str, ...], str]:
        if self._mode == "raw":
            return ("2P Raw",), base_dtype
        anat = "2P Time-Averaged" if using_time_avg_only else "2P Motion-Corrected"
        if self._channel_count == 2:
            return (anat, "Cellpose ROI F"), "float32"
        return (anat,), base_dtype

    def _resolve_anatomy_datasets(
        self, m_grp: Any, p_grp: Any, info_len: int
    ) -> tuple[h5py.Dataset | None, h5py.Dataset | None, np.ndarray | None, int, int, int, str]:
        if self._mode == "raw":
            raw_ds = (
                m_grp.get("raw_data/fish00/imaging_data_channel0")
                if isinstance(m_grp, h5py.Group)
                else None
            )
            if not isinstance(raw_ds, h5py.Dataset) or raw_ds.ndim != 3:
                raise SourceOpenError("Requested raw 2P dataset is absent.")
            return (
                None,
                raw_ds,
                None,
                min(info_len, int(raw_ds.shape[0])),
                int(raw_ds.shape[1]),
                int(raw_ds.shape[2]),
                str(raw_ds.dtype),
            )

        for key, is_mc in (
            ("mc_data/fish00/imaging_data_channel0", True),
            ("raw_data/fish00/imaging_data_channel0", False),
        ):
            ds = m_grp.get(key) if isinstance(m_grp, h5py.Group) else None
            if isinstance(ds, h5py.Dataset) and ds.ndim == 3:
                return (
                    (ds if is_mc else None),
                    (None if is_mc else ds),
                    None,
                    min(info_len, int(ds.shape[0])),
                    int(ds.shape[1]),
                    int(ds.shape[2]),
                    str(ds.dtype),
                )

        avg_ds = (
            p_grp.get("preprocessed_data/fish00/imaging_data_channel0_time_averaged")
            if isinstance(p_grp, h5py.Group)
            else None
        )
        if isinstance(avg_ds, h5py.Dataset) and avg_ds.ndim == 2:
            plane = np.ascontiguousarray(avg_ds[:, :])
            return (
                None,
                None,
                plane,
                info_len,
                int(plane.shape[0]),
                int(plane.shape[1]),
                str(plane.dtype),
            )
        raise SourceOpenError("No 2P imaging dataset or time-averaged plane found.")

    def read_frame(self, index: int, channel: int = 0) -> np.ndarray:
        if not self._repeats or index < 0 or index >= int(self._cum_lengths[-1]):
            raise IndexError(f"2P frame index {index} out of bounds")
        rep_slot = int(np.searchsorted(self._cum_lengths, index, side="right"))
        prev_total = 0 if rep_slot == 0 else int(self._cum_lengths[rep_slot - 1])
        rep = self._repeats[rep_slot]
        raw_idx = int(rep.frame_indices[index - prev_total])

        if channel == 0:
            if rep.mc_ds is not None:
                return np.ascontiguousarray(rep.mc_ds[raw_idx, :, :])
            if rep.raw_ds is not None:
                return np.ascontiguousarray(rep.raw_ds[raw_idx, :, :])
            if rep.time_avg_plane is not None:
                return rep.time_avg_plane
            raise SourceOpenError("No anatomy source available for channel 0.")

        if channel == 1 and rep.pixel_unit_idx is not None:
            if rep.f_cached is not None:
                f_vec = rep.f_cached[:, raw_idx]
            elif rep.f_ds is not None:
                f_vec = np.asarray(rep.f_ds[:, raw_idx], dtype=np.float32)
            else:
                return np.full((self._height, self._width), np.nan, dtype=np.float32)
            padded = np.empty(f_vec.shape[0] + 1, dtype=np.float32)
            padded[:-1] = f_vec
            padded[-1] = np.nan
            return np.ascontiguousarray(padded[rep.pixel_unit_idx])

        return np.full((self._height, self._width), np.nan, dtype=np.float32)

    def close(self) -> None:
        self._repeats = []
        self._cum_lengths = np.empty(0, dtype=np.int64)
        handles = list(self._handles.values())
        self._handles.clear()
        for h5 in handles:
            try:
                h5.close()
            except OSError:
                pass
