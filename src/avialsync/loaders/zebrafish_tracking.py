"""Behavioral kinematics, 300 Hz tail tracking, stimulus step/triggers, and swim-bout traces."""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import h5py
import numpy as np

from avialsync.core.errors import MissingColumnError, SourceOpenError
from avialsync.core.messages import Message
from avialsync.core.source import ChannelInfo, TimeSeriesSource
from avialsync.core.triggers import TriggerKind
from avialsync.loaders.hdf5_io import open_readonly_hdf5
from avialsync.loaders.zebrafish_behavior_chunks import (
    build_shared_grid_chunk,
    read_fish_group_chunks,
    read_tail_group_chunks,
)
from avialsync.loaders.zebrafish_format import (
    FISH_GROUP_RE,
    decode_h5_str_list,
)

_GRID_KINDS = frozenset(("stim_index", "stim_gate", "bout_active", "bout_metric"))


def _sanitize_slug(text: str) -> str:
    slug = re.sub(r"[^0-9a-zA-Z]+", "_", text.strip()).strip("_").lower()
    return slug or "unnamed"


class ZebrafishBehaviorSource(TimeSeriesSource):
    """Continuous behavioral kinematics, stimulus steps/triggers, swim bouts, and log notes."""

    def __init__(self) -> None:
        self._parts: list[dict[str, Any]] = []
        self._channels: list[ChannelInfo] = []
        self._specs: dict[str, dict[str, Any]] = {}
        self._messages: list[Message] = []

    @classmethod
    def display_name(cls) -> str:
        return "Behavioral & Stimulus Traces"

    @classmethod
    def display_aliases(cls) -> list[str]:
        return ["Stimulus & Bout Events"]

    @classmethod
    def can_open(cls, path: Path) -> float:
        return 0.0

    @classmethod
    def prepare_import_config(cls, path: Path, config: dict[str, Any]) -> dict[str, Any]:
        del path
        return {**config, "_zf_behavior_rev": 3}

    def open(self, path: Path, config: dict[str, Any]) -> None:
        raw_parts = config.get("parts")
        if raw_parts:
            self._parts = [dict(p) for p in raw_parts]
        else:
            self._parts = [dict(config) | {"h5_path": str(config.get("h5_path") or path)}]
        self._channels = []
        self._specs = {}
        self._messages = [
            Message(time=None, text=str(note).strip())
            for note in config.get("metadata_lines", ())
            if str(note).strip()
        ]
        self._discover_channels_and_messages()
        if not self._channels:
            raise SourceOpenError(f"No behavioral, stimulus, or bout traces found in {path.name}")

    def _register_channel(self, info: ChannelInfo, spec: dict[str, Any]) -> None:
        if info.name not in self._specs:
            self._channels.append(info)
            self._specs[info.name] = spec

    def _discover_channels_and_messages(self) -> None:
        stim_names_seen: list[str] = []
        any_stim = False
        any_bouts = False
        for part in self._parts:
            s_found, b_found, s_names = self._scan_one_part(part)
            any_stim = any_stim or s_found
            any_bouts = any_bouts or b_found
            for sname in s_names:
                if sname not in stim_names_seen:
                    stim_names_seen.append(sname)
        self._register_stimulus_and_bout_channels(any_stim, stim_names_seen, any_bouts)

    def _scan_one_part(self, part: dict[str, Any]) -> tuple[bool, bool, list[str]]:
        main_p = Path(str(part["h5_path"])) if part.get("h5_path") else None
        pre_p = Path(str(part["preproc_h5"])) if part.get("preproc_h5") else None
        groups = [str(g) for g in part.get("groups", (part.get("repeat", "repeat00"),))]
        start_off = float(part.get("start", 0.0))
        origin = part.get("epoch_origin")
        m_h5 = open_readonly_hdf5(main_p) if (main_p and main_p.is_file()) else None
        p_h5 = open_readonly_hdf5(pre_p) if (pre_p and pre_p.is_file()) else None
        any_stim = False
        any_bouts = False
        names_seen: list[str] = []
        try:
            for gname in groups:
                m_grp = m_h5[gname] if (m_h5 and gname in m_h5) else None
                p_grp = p_h5[gname] if (p_h5 and gname in p_h5) else None
                self._inspect_group_kinematics(m_grp, p_grp)
                s_found, s_names = self._inspect_group_stimuli(
                    gname, m_grp, p_grp, start_off, origin
                )
                any_stim = any_stim or s_found
                names_seen.extend(s for s in s_names if s not in names_seen)
                any_bouts = any_bouts or self._group_has_bouts(m_grp, p_grp)
        finally:
            if m_h5 is not None:
                m_h5.close()
            if p_h5 is not None:
                p_h5.close()
        return any_stim, any_bouts, names_seen

    def _register_stimulus_and_bout_channels(
        self, any_stim: bool, stim_names: list[str], any_bouts: bool
    ) -> None:
        if any_stim:
            self._register_channel(
                ChannelInfo(
                    name="stimulus_index",
                    unit="",
                    dtype="float64",
                    rate_hz=None,
                    shown=True,
                    description="Active visual stimulus index (-1 between trials)",
                ),
                {"kind": "stim_index"},
            )
            for stim_idx, sname in enumerate(stim_names):
                self._register_channel(
                    ChannelInfo(
                        name=f"stim_{_sanitize_slug(sname)}",
                        unit="",
                        dtype="float64",
                        rate_hz=None,
                        shown=len(stim_names) <= 4,
                        description=f"Binary stimulus gate for {sname!r} (index {stim_idx})",
                        trigger=TriggerKind.SPARSE_EVENTS.value,
                    ),
                    {"kind": "stim_gate", "stim_index": stim_idx, "stim_name": sname},
                )
        if any_bouts:
            self._register_channel(
                ChannelInfo(
                    name="swim_bout_active",
                    unit="",
                    dtype="float64",
                    rate_hz=None,
                    shown=True,
                    description="Swim bout activity indicator (1 during bouts, 0 baseline)",
                    trigger=TriggerKind.SPARSE_EVENTS.value,
                ),
                {"kind": "bout_active"},
            )
            self._register_channel(
                ChannelInfo(
                    name="bout_orientation_change",
                    unit="deg",
                    dtype="float64",
                    rate_hz=None,
                    shown=False,
                    description="Estimated orientation change per detected swim bout",
                ),
                {"kind": "bout_metric", "column": "estimated_orientation_change"},
            )

    def _inspect_group_kinematics(self, m_grp: Any, p_grp: Any) -> None:
        raw = m_grp.get("raw_data") if isinstance(m_grp, h5py.Group) else None
        if isinstance(raw, h5py.Group):
            for key in sorted(raw.keys()):
                if not FISH_GROUP_RE.match(key):
                    continue
                fgrp = raw[key]
                if "freely_swimming_tracking_data" in fgrp:
                    self._register_freely_swimming_fish(key, fgrp["freely_swimming_tracking_data"])
                if "tail_tracking_data" in fgrp:
                    self._register_tail_raw(fgrp["tail_tracking_data"])
        if isinstance(p_grp, h5py.Group) and "all_tail_data_pandas" in p_grp:
            pd_tail = p_grp["all_tail_data_pandas"]
            if isinstance(pd_tail, h5py.Group) and "block0_items" in pd_tail:
                items = decode_h5_str_list(pd_tail["block0_items"][:])
                for col, ch_name, unit in (
                    ("tail_tip_deflection", "tail_tip_deflection", "deg"),
                    (
                        "tail_tip_deflection_windowed_variance",
                        "tail_tip_deflection_variance",
                        "deg^2",
                    ),
                ):
                    if col in items and ch_name not in self._specs:
                        self._register_channel(
                            ChannelInfo(
                                name=ch_name,
                                unit=unit,
                                dtype="float64",
                                rate_hz=300.0,
                                shown=True,
                                description=f"Preprocessed tail tracking: {col}",
                            ),
                            {"kind": "tail_trace", "column": col},
                        )

    def _register_freely_swimming_fish(self, fish_id: str, ds: h5py.Dataset) -> None:
        cols = decode_h5_str_list(ds.attrs.get("column_names"))
        is_primary = fish_id == "fish00"
        metrics = (
            ("posture_midline_curvature", f"{fish_id}_curvature", "1/arena", is_primary),
            ("accumulated_orientation", f"{fish_id}_orientation", "deg", is_primary),
            ("fish_contour_area", f"{fish_id}_contour_area", "px^2", False),
            ("accumulated_path", f"{fish_id}_accumulated_path", "arena", False),
            ("posture_midline_length", f"{fish_id}_midline_length", "arena", False),
        )
        for src_col, ch_name, unit, shown in metrics:
            if src_col in cols:
                self._register_channel(
                    ChannelInfo(
                        name=ch_name,
                        unit=unit,
                        dtype="float64",
                        rate_hz=None,
                        shown=shown,
                        description=f"{fish_id} {src_col}",
                    ),
                    {"kind": "fish_col", "fish": fish_id, "column": src_col},
                )

    def _register_tail_raw(self, ds: h5py.Dataset) -> None:
        cols = decode_h5_str_list(ds.attrs.get("column_names"))
        for col, ch_name, unit, shown in (
            ("tail_tip_deflection", "tail_tip_deflection", "deg", True),
            (
                "tail_tip_deflection_windowed_variance",
                "tail_tip_deflection_variance",
                "deg^2",
                True,
            ),
        ):
            if col in cols:
                self._register_channel(
                    ChannelInfo(
                        name=ch_name,
                        unit=unit,
                        dtype="float64",
                        rate_hz=300.0,
                        shown=shown,
                        description=f"High-speed tail tracking: {col}",
                    ),
                    {"kind": "tail_trace", "column": col},
                )

    def _inspect_group_stimuli(
        self, gname: str, m_grp: Any, p_grp: Any, start_off: float, origin: Any
    ) -> tuple[bool, list[str]]:
        ds = None
        if isinstance(m_grp, h5py.Group) and "raw_data/stimulus_information" in m_grp:
            ds = m_grp["raw_data/stimulus_information"]
        elif isinstance(p_grp, h5py.Group) and "preprocessed_data/stimulus_information" in p_grp:
            ds = p_grp["preprocessed_data/stimulus_information"]
        if not isinstance(ds, h5py.Dataset) or ds.shape[0] == 0:
            return False, []
        names = decode_h5_str_list(ds.attrs.get("stimulus_index_names"))
        arr = np.asarray(ds[:, :3], dtype=np.float64)
        for row in arr[:200]:
            t0, t1, sidx_f = float(row[0]), float(row[1]), float(row[2])
            if not (np.isfinite(t0) and np.isfinite(t1)):
                continue
            sidx = int(round(sidx_f))
            label = names[sidx] if 0 <= sidx < len(names) else f"index {sidx}"
            msg_t = start_off + (t0 - float(origin)) if origin is not None else t0
            self._messages.append(
                Message(time=msg_t, text=f"[{gname}] Stimulus: {label} ({max(0.0, t1 - t0):.1f} s)")
            )
        return True, names

    @staticmethod
    def _group_has_bouts(m_grp: Any, p_grp: Any) -> bool:
        return any(
            isinstance(grp, h5py.Group)
            and ("interpolated_data/fish00/bout_data" in grp or "all_bout_data_pandas" in grp)
            for grp in (m_grp, p_grp)
        )

    def channels(self) -> list[ChannelInfo]:
        return list(self._channels)

    def messages(self) -> list[Message]:
        timed = sorted(
            (m for m in self._messages if m.time is not None), key=lambda m: m.time or 0.0
        )
        untimed = [m for m in self._messages if m.time is None]
        return untimed + timed

    def iter_channel_groups(
        self,
    ) -> Iterator[tuple[list[str], Iterator[dict[str, tuple[np.ndarray, np.ndarray]]]]]:
        """Yield shared-clock channel groups so each HDF5 table and time axis is read once."""
        by_fish: dict[str, list[str]] = {}
        tail_names: list[str] = []
        grid_names: list[str] = []
        for ch in self._channels:
            spec = self._specs[ch.name]
            kind = spec["kind"]
            if kind == "fish_col":
                by_fish.setdefault(str(spec["fish"]), []).append(ch.name)
            elif kind == "tail_trace":
                tail_names.append(ch.name)
            elif kind in _GRID_KINDS:
                grid_names.append(ch.name)
        for fish, names in by_fish.items():
            yield names, self._iter_fish_group(fish, names)
        if tail_names:
            yield tail_names, self._iter_tail_group(tail_names)
        if grid_names:
            yield grid_names, self._iter_grid_group(grid_names)

    def read_chunks(self, ch: str) -> Iterator[tuple[np.ndarray, np.ndarray]]:
        if ch not in self._specs:
            raise MissingColumnError(ch, [c.name for c in self._channels])
        spec = self._specs[ch]
        kind = spec["kind"]
        if kind == "fish_col":
            stream = self._iter_fish_group(str(spec["fish"]), [ch])
        elif kind == "tail_trace":
            stream = self._iter_tail_group([ch])
        else:
            stream = self._iter_grid_group([ch])
        for batch in stream:
            yield batch[ch]

    def _iter_part_groups(self) -> Iterator[tuple[Any, Any, float, Any, Any, Any]]:
        for part in self._parts:
            main_p = Path(str(part["h5_path"])) if part.get("h5_path") else None
            pre_p = Path(str(part["preproc_h5"])) if part.get("preproc_h5") else None
            groups = [str(g) for g in part.get("groups", (part.get("repeat", "repeat00"),))]
            start_off = float(part.get("start", 0.0))
            origin = part.get("epoch_origin")
            m_h5 = open_readonly_hdf5(main_p) if (main_p and main_p.is_file()) else None
            p_h5 = open_readonly_hdf5(pre_p) if (pre_p and pre_p.is_file()) else None
            try:
                for gname in groups:
                    m_grp = m_h5[gname] if (m_h5 and gname in m_h5) else None
                    p_grp = p_h5[gname] if (p_h5 and gname in p_h5) else None
                    yield m_grp, p_grp, start_off, origin, m_h5, p_h5
            finally:
                if m_h5 is not None:
                    m_h5.close()
                if p_h5 is not None:
                    p_h5.close()

    def _iter_fish_group(
        self, fish: str, names: list[str]
    ) -> Iterator[dict[str, tuple[np.ndarray, np.ndarray]]]:
        col_by_ch = {ch: str(self._specs[ch]["column"]) for ch in names}
        last_t = -np.inf
        for m_grp, _p_grp, start_off, origin, _mh, _ph in self._iter_part_groups():
            for batch in read_fish_group_chunks(m_grp, fish, col_by_ch, start_off, origin, last_t):
                last_t = float(next(iter(batch.values()))[0][-1])
                yield batch

    def _iter_tail_group(
        self, names: list[str]
    ) -> Iterator[dict[str, tuple[np.ndarray, np.ndarray]]]:
        col_by_ch = {ch: str(self._specs[ch]["column"]) for ch in names}
        last_t = -np.inf
        for m_grp, p_grp, start_off, origin, _mh, _ph in self._iter_part_groups():
            for batch in read_tail_group_chunks(m_grp, p_grp, col_by_ch, start_off, origin, last_t):
                last_t = float(next(iter(batch.values()))[0][-1])
                yield batch

    def _iter_grid_group(
        self, names: list[str]
    ) -> Iterator[dict[str, tuple[np.ndarray, np.ndarray]]]:
        specs = {ch: self._specs[ch] for ch in names}
        last_t = -np.inf
        for m_grp, p_grp, start_off, origin, _mh, _ph in self._iter_part_groups():
            batch = build_shared_grid_chunk(m_grp, p_grp, specs, start_off, origin, last_t)
            if batch is not None:
                last_t = float(next(iter(batch.values()))[0][-1])
                yield batch
