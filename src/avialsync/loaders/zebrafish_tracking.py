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
from avialsync.loaders.zebrafish_format import (
    FISH_GROUP_RE,
    decode_h5_str_list,
    strictly_increasing_indices,
)

_CHUNK_ROWS = 65_536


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
        m_h5 = h5py.File(main_p, "r") if (main_p and main_p.is_file()) else None
        p_h5 = h5py.File(pre_p, "r") if (pre_p and pre_p.is_file()) else None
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
            if "tail_tip_deflection" not in self._specs:
                self._register_channel(
                    ChannelInfo(
                        name="tail_tip_deflection",
                        unit="deg",
                        dtype="float64",
                        rate_hz=300.0,
                        shown=True,
                        description="Tail tip deflection from preprocessed tail table",
                    ),
                    {"kind": "tail_trace", "column": "tail_tip_deflection"},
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

    def read_chunks(self, ch: str) -> Iterator[tuple[np.ndarray, np.ndarray]]:
        if ch not in self._specs:
            raise MissingColumnError(ch, [c.name for c in self._channels])
        spec = self._specs[ch]
        kind = spec["kind"]
        last_t = -np.inf
        for part in self._parts:
            for t, v in self._read_part_channel(part, kind, spec):
                keep = t > last_t
                if not np.all(keep):
                    t, v = t[keep], v[keep]
                if t.size:
                    last_t = float(t[-1])
                    yield t, v

    def _read_part_channel(
        self, part: dict[str, Any], kind: str, spec: dict[str, Any]
    ) -> Iterator[tuple[np.ndarray, np.ndarray]]:
        main_p = Path(str(part["h5_path"])) if part.get("h5_path") else None
        pre_p = Path(str(part["preproc_h5"])) if part.get("preproc_h5") else None
        groups = [str(g) for g in part.get("groups", (part.get("repeat", "repeat00"),))]
        start_off = float(part.get("start", 0.0))
        origin = part.get("epoch_origin")
        m_h5 = h5py.File(main_p, "r") if (main_p and main_p.is_file()) else None
        p_h5 = h5py.File(pre_p, "r") if (pre_p and pre_p.is_file()) else None
        try:
            for gname in groups:
                m_grp = m_h5[gname] if (m_h5 and gname in m_h5) else None
                p_grp = p_h5[gname] if (p_h5 and gname in p_h5) else None
                if kind == "fish_col":
                    yield from _stream_fish_column(
                        m_grp, spec["fish"], spec["column"], start_off, origin
                    )
                elif kind == "tail_trace":
                    yield from _stream_tail_column(m_grp, p_grp, spec["column"], start_off, origin)
                elif kind in ("stim_index", "stim_gate"):
                    chunk = _build_stimulus_step(m_grp, p_grp, kind, spec, start_off, origin)
                    if chunk is not None:
                        yield chunk
                elif kind in ("bout_active", "bout_metric"):
                    chunk = _build_bout_step(m_grp, p_grp, kind, spec, start_off, origin)
                    if chunk is not None:
                        yield chunk
        finally:
            if m_h5 is not None:
                m_h5.close()
            if p_h5 is not None:
                p_h5.close()


def _rebase(times: np.ndarray, start_off: float, origin: Any) -> np.ndarray:
    if origin is None:
        return times
    return np.ascontiguousarray(start_off + (times - float(origin)), dtype=np.float64)


def _stream_2d_table(
    ds: h5py.Dataset, t_idx: int, v_idx: int, start_off: float, origin: Any
) -> Iterator[tuple[np.ndarray, np.ndarray]]:
    for r0 in range(0, int(ds.shape[0]), _CHUNK_ROWS):
        r1 = min(int(ds.shape[0]), r0 + _CHUNK_ROWS)
        clean_t, idx = strictly_increasing_indices(np.asarray(ds[r0:r1, t_idx], dtype=np.float64))
        if clean_t.size:
            vals = np.ascontiguousarray(np.asarray(ds[r0:r1, v_idx], dtype=np.float64)[idx])
            yield _rebase(clean_t, start_off, origin), vals


def _stream_fish_column(
    m_grp: Any, fish: str, column: str, start_off: float, origin: Any
) -> Iterator[tuple[np.ndarray, np.ndarray]]:
    ds = (
        m_grp.get(f"raw_data/{fish}/freely_swimming_tracking_data")
        if isinstance(m_grp, h5py.Group)
        else None
    )
    if not isinstance(ds, h5py.Dataset) or ds.shape[0] == 0:
        return
    cols = decode_h5_str_list(ds.attrs.get("column_names"))
    if column in cols:
        t_idx = cols.index("time") if "time" in cols else 0
        yield from _stream_2d_table(ds, t_idx, cols.index(column), start_off, origin)


def _stream_tail_column(
    m_grp: Any, p_grp: Any, column: str, start_off: float, origin: Any
) -> Iterator[tuple[np.ndarray, np.ndarray]]:
    raw_ds = (
        m_grp.get("raw_data/fish00/tail_tracking_data") if isinstance(m_grp, h5py.Group) else None
    )
    if isinstance(raw_ds, h5py.Dataset) and raw_ds.shape[0] > 0:
        cols = decode_h5_str_list(raw_ds.attrs.get("column_names"))
        if column in cols:
            t_idx = cols.index("time") if "time" in cols else 0
            yield from _stream_2d_table(raw_ds, t_idx, cols.index(column), start_off, origin)
            return
    pd_grp = p_grp.get("all_tail_data_pandas") if isinstance(p_grp, h5py.Group) else None
    if isinstance(pd_grp, h5py.Group) and "block0_values" in pd_grp and "block0_items" in pd_grp:
        items = decode_h5_str_list(pd_grp["block0_items"][:])
        if "time" in items and column in items:
            yield from _stream_2d_table(
                pd_grp["block0_values"], items.index("time"), items.index(column), start_off, origin
            )


def _build_stimulus_step(
    m_grp: Any, p_grp: Any, kind: str, spec: dict[str, Any], start_off: float, origin: Any
) -> tuple[np.ndarray, np.ndarray] | None:
    ds = None
    if isinstance(m_grp, h5py.Group) and "raw_data/stimulus_information" in m_grp:
        ds = m_grp["raw_data/stimulus_information"]
    elif isinstance(p_grp, h5py.Group) and "preprocessed_data/stimulus_information" in p_grp:
        ds = p_grp["preprocessed_data/stimulus_information"]
    if not isinstance(ds, h5py.Dataset) or ds.shape[0] == 0:
        return None
    arr = np.asarray(ds[:, :3], dtype=np.float64)
    baseline = -1.0 if kind == "stim_index" else 0.0
    target_idx = int(spec.get("stim_index", -1))
    ts_list: list[float] = []
    vs_list: list[float] = []
    eps = 1e-4
    for row in arr:
        t0, t1, sidx = float(row[0]), float(row[1]), float(row[2])
        if np.isfinite(t0) and np.isfinite(t1) and t1 > t0:
            active_val = (
                sidx if kind == "stim_index" else (1.0 if round(sidx) == target_idx else 0.0)
            )
            ts_list.extend([t0 - eps, t0, t1 - eps, t1])
            vs_list.extend([baseline, active_val, active_val, baseline])
    if not ts_list:
        return None
    clean_t, idx = strictly_increasing_indices(np.asarray(ts_list, dtype=np.float64))
    return _rebase(clean_t, start_off, origin), np.ascontiguousarray(
        np.asarray(vs_list, dtype=np.float64)[idx]
    )


def _extract_bout_intervals(m_grp: Any, p_grp: Any, metric_col: str) -> np.ndarray | None:
    for grp in (m_grp, p_grp):
        if not isinstance(grp, h5py.Group):
            continue
        interp = grp.get("interpolated_data")
        if isinstance(interp, h5py.Group):
            rows: list[np.ndarray] = []
            for fkey in sorted(interp.keys()):
                bds = (
                    interp[fkey].get("bout_data") if isinstance(interp[fkey], h5py.Group) else None
                )
                if isinstance(bds, h5py.Dataset) and bds.shape[0] > 0:
                    cols = decode_h5_str_list(bds.attrs.get("column_names"))
                    s_i = cols.index("start_time") if "start_time" in cols else 0
                    e_i = cols.index("end_time") if "end_time" in cols else 3
                    m_i = cols.index(metric_col) if (metric_col and metric_col in cols) else s_i
                    mat = np.asarray(bds[:, :], dtype=np.float64)
                    rows.append(np.column_stack((mat[:, s_i], mat[:, e_i], mat[:, m_i])))
            if rows:
                return np.vstack(rows)
        pd_grp = grp.get("all_bout_data_pandas")
        if (
            isinstance(pd_grp, h5py.Group)
            and "block0_values" in pd_grp
            and "block0_items" in pd_grp
        ):
            cols = decode_h5_str_list(pd_grp["block0_items"][:])
            mat = np.asarray(pd_grp["block0_values"][:, :], dtype=np.float64)
            if mat.shape[0] > 0 and "start_time" in cols and "end_time" in cols:
                s_i, e_i = cols.index("start_time"), cols.index("end_time")
                m_i = cols.index(metric_col) if (metric_col and metric_col in cols) else s_i
                return np.column_stack((mat[:, s_i], mat[:, e_i], mat[:, m_i]))
    return None


def _build_bout_step(
    m_grp: Any, p_grp: Any, kind: str, spec: dict[str, Any], start_off: float, origin: Any
) -> tuple[np.ndarray, np.ndarray] | None:
    intervals = _extract_bout_intervals(m_grp, p_grp, str(spec.get("column", "")))
    if intervals is None or intervals.shape[0] == 0:
        return None
    intervals = intervals[np.argsort(intervals[:, 0], kind="mergesort")]
    ts_list: list[float] = []
    vs_list: list[float] = []
    eps = 1e-4
    for row in intervals:
        t0, t1, val = float(row[0]), float(row[1]), float(row[2])
        if np.isfinite(t0) and np.isfinite(t1) and t1 > t0:
            active = 1.0 if kind == "bout_active" else val
            ts_list.extend([t0 - eps, t0, t1 - eps, t1])
            vs_list.extend([0.0, active, active, 0.0])
    if not ts_list:
        return None
    clean_t, idx = strictly_increasing_indices(np.asarray(ts_list, dtype=np.float64))
    return _rebase(clean_t, start_off, origin), np.ascontiguousarray(
        np.asarray(vs_list, dtype=np.float64)[idx]
    )
