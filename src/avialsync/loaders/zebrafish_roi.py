"""Cellpose ROI calcium fluorescence ``F(t)`` trace loader with curated CSV filtering."""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import h5py
import numpy as np

from avialsync.core.errors import MissingColumnError, SourceOpenError
from avialsync.core.interval_series import strictly_increasing_indices
from avialsync.core.source import ChannelInfo, TimeSeriesSource
from avialsync.loaders.hdf5_io import open_readonly_hdf5
from avialsync.loaders.zebrafish_format import parse_curated_roi_csv
from avialsync.loaders.zebrafish_imaging import read_plane_timestamps

_DEFAULT_TOP_VARIANCE_SHOWN = 10


class ZebrafishROISource(TimeSeriesSource):
    """Cellpose fluorescence ``F(t)`` traces linked to ``roi<unit_id>`` tokens."""

    def __init__(self) -> None:
        self._repeats: list[dict[str, Any]] = []
        self._z_tag: str = "z000"
        self._start_off: float = 0.0
        self._origin_cfg: Any = None
        self._channels: list[ChannelInfo] = []
        self._unit_by_channel: dict[str, int] = {}

    @classmethod
    def display_name(cls) -> str:
        return "Calcium Traces (ROI)"

    @classmethod
    def can_open(cls, path: Path) -> float:
        return 0.0

    @classmethod
    def prepare_import_config(cls, path: Path, config: dict[str, Any]) -> dict[str, Any]:
        del path
        return {**config, "_zf_roi_rev": 2}

    def open(self, path: Path, config: dict[str, Any]) -> None:
        self._z_tag = str(config.get("z_tag") or "z000")
        self._start_off = float(config.get("start", 0.0))
        self._origin_cfg = config.get("epoch_origin")
        raw_repeats = config.get("repeats")
        if raw_repeats:
            self._repeats = [dict(r) for r in raw_repeats]
        else:
            self._repeats = [
                {
                    "group": str(config.get("group", "")),
                    "preproc_h5": str(config.get("preproc_h5") or path),
                    "main_h5": config.get("main_h5"),
                }
            ]

        curated_all: dict[str, dict[int, str]] = {}
        for csv_raw in config.get("curated_csvs", ()):
            for ptag, umap in parse_curated_roi_csv(Path(str(csv_raw))).items():
                curated_all.setdefault(ptag, {}).update(umap)
        plane_curated = curated_all.get(self._z_tag, {})

        unit_ids, variances, rate_hz = self._probe_units()
        if not unit_ids:
            raise SourceOpenError(f"No Cellpose ROI fluorescence traces found for {path.name}")

        if curated_all:
            shown_units = set(plane_curated.keys())
        else:
            ranked = sorted(
                zip(unit_ids, variances, strict=True), key=lambda pair: pair[1], reverse=True
            )
            shown_units = {uid for uid, _var in ranked[:_DEFAULT_TOP_VARIANCE_SHOWN]}

        z_match = re.match(r"^z0*(\d+)$", self._z_tag.strip(), re.IGNORECASE)
        z_short = f"z{int(z_match.group(1))}" if z_match else self._z_tag
        self._channels = []
        self._unit_by_channel = {}
        for uid in unit_ids:
            cell_num = uid - 10000 if uid >= 10000 else uid
            ch_name = f"{z_short}_roi{uid}"
            desc = (
                plane_curated.get(uid) or f"Cellpose ROI {uid} ({self._z_tag}, cell_id={cell_num})"
            )
            self._channels.append(
                ChannelInfo(
                    name=ch_name,
                    unit="F",
                    dtype="float64",
                    rate_hz=rate_hz,
                    shown=uid in shown_units,
                    description=desc,
                )
            )
            self._unit_by_channel[ch_name] = uid

    def _probe_units(self) -> tuple[list[int], list[float], float | None]:
        first = self._repeats[0]
        pre_p = Path(str(first["preproc_h5"]))
        main_p = Path(str(first["main_h5"])) if first.get("main_h5") else None
        gname = str(first["group"])
        try:
            with open_readonly_hdf5(pre_p) as p_h5:
                p_grp = p_h5.get(gname)
                cp = (
                    p_grp.get("preprocessed_data/fish00/cellpose_segmentation")
                    if isinstance(p_grp, h5py.Group)
                    else None
                )
                if not isinstance(cp, h5py.Group) or "F" not in cp or "unit_names" not in cp:
                    return [], [], None
                unit_names = [int(u) for u in np.asarray(cp["unit_names"][:]).reshape(-1).tolist()]
                f_sample = np.asarray(cp["F"][:, : min(2048, cp["F"].shape[1])], dtype=np.float64)
                variances = [
                    float(v) if np.isfinite(v := np.nanvar(row)) else 0.0 for row in f_sample
                ]
                m_h5 = open_readonly_hdf5(main_p) if (main_p and main_p.is_file()) else None
                try:
                    m_grp = m_h5[gname] if (m_h5 and gname in m_h5) else None
                    raw_t = read_plane_timestamps(m_grp, p_grp)
                finally:
                    if m_h5 is not None:
                        m_h5.close()
                clean_t, _ = strictly_increasing_indices(raw_t)
                rate_hz = float(1.0 / np.median(np.diff(clean_t))) if clean_t.size >= 8 else None
                return unit_names, variances, rate_hz
        except OSError as error:
            raise SourceOpenError(
                f"Cannot read Cellpose ROIs from {pre_p.name}: {error}"
            ) from error

    def channels(self) -> list[ChannelInfo]:
        return list(self._channels)

    def read_chunks(self, ch: str) -> Iterator[tuple[np.ndarray, np.ndarray]]:
        if ch not in self._unit_by_channel:
            raise MissingColumnError(ch, [c.name for c in self._channels])
        for chunk in self.read_all_chunks((ch,)):
            yield chunk[ch]

    def read_all_chunks(
        self, channels: tuple[str, ...] | None = None
    ) -> Iterator[dict[str, tuple[np.ndarray, np.ndarray]]]:
        wanted = tuple(channels or (c.name for c in self._channels))
        last_t = -np.inf
        for rep in self._repeats:
            chunk = self._read_repeat_chunk(rep, wanted, last_t)
            if chunk is not None:
                first_t = next(iter(chunk.values()))[0]
                last_t = float(first_t[-1])
                yield chunk

    def _read_repeat_chunk(
        self, rep: dict[str, Any], wanted: tuple[str, ...], last_t: float
    ) -> dict[str, tuple[np.ndarray, np.ndarray]] | None:
        pre_p = Path(str(rep["preproc_h5"]))
        main_p = Path(str(rep["main_h5"])) if rep.get("main_h5") else None
        gname = str(rep["group"])
        with open_readonly_hdf5(pre_p) as p_h5:
            p_grp = p_h5.get(gname)
            cp = (
                p_grp.get("preprocessed_data/fish00/cellpose_segmentation")
                if isinstance(p_grp, h5py.Group)
                else None
            )
            if not isinstance(cp, h5py.Group) or "F" not in cp or "unit_names" not in cp:
                return None
            m_h5 = open_readonly_hdf5(main_p) if (main_p and main_p.is_file()) else None
            try:
                m_grp = m_h5[gname] if (m_h5 and gname in m_h5) else None
                raw_t = read_plane_timestamps(m_grp, p_grp)
            finally:
                if m_h5 is not None:
                    m_h5.close()
            f_ds = cp["F"]
            limit = min(len(raw_t), int(f_ds.shape[1]))
            clean_t, idx = strictly_increasing_indices(raw_t[:limit])
            if self._origin_cfg is not None:
                clean_t = np.ascontiguousarray(
                    self._start_off + (clean_t - float(self._origin_cfg)), dtype=np.float64
                )
            keep = clean_t > last_t
            clean_t, idx = clean_t[keep], idx[keep]
            if clean_t.size == 0:
                return None
            unit_map = {
                int(u): pos
                for pos, u in enumerate(np.asarray(cp["unit_names"][:]).reshape(-1).tolist())
            }
            nan_row = np.full(clean_t.size, np.nan, dtype=np.float64)
            if len(wanted) == 1:
                only_ch = wanted[0]
                pos = unit_map.get(self._unit_by_channel.get(only_ch, -1), -1)
                row = (
                    np.ascontiguousarray(np.asarray(f_ds[pos, :limit], dtype=np.float64)[idx])
                    if pos >= 0
                    else nan_row
                )
                return {only_ch: (clean_t, row)}
            f_mat = np.asarray(f_ds[:, :limit], dtype=np.float64)[:, idx]
            return {
                ch: (
                    clean_t,
                    np.ascontiguousarray(f_mat[pos])
                    if (pos := unit_map.get(self._unit_by_channel.get(ch, -1), -1)) >= 0
                    else nan_row,
                )
                for ch in wanted
            }
