"""Trigger evidence from a CSV, either as a sampled line or as event times.

The two shapes a lab actually has. A DAQ export carries a time column and one
or more logical lines sampled alongside the data, and the events are the
transitions in them. A camera's own log carries a timestamp per exposure, and
the events are the rows. Both arrive as `.csv`; nothing about the file says
which, or which of its columns is a camera strobe rather than a stimulus
marker, or which camera a strobe belongs to.

So the configuration says, and the configuration is what the session stores.
Declaring a column ``frame_strobe`` is a statement about the wiring -- that
these pulses were emitted by exposures that happened -- and
`core.alignment.choose_method` derives the model from it rather than asking the
user to pick one. Declaring it ``frame_trigger`` says the opposite, and gets a
weaker model for it.
"""

from __future__ import annotations

import csv
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any

import numpy as np
import polars as pl

from avialsync.core.errors import FileUnreadableError, SyncEvidenceError
from avialsync.core.source import TriggerSource
from avialsync.core.triggers import TrainSpec, TriggerKind, extract_pulses

__all__ = [
    "LEVEL",
    "TIMESTAMPS",
    "TrainSpec",
    "TriggerCSVSource",
    "describe_config",
    "preview_trigger_counts",
]

#: A column sampled alongside the data; the events are its transitions.
LEVEL = "level"
#: A column holding one timestamp per event; the events are its rows.
TIMESTAMPS = "timestamps"
_CSV_BATCH_ROWS = 250_000

_UNIT_SCALE: dict[str, float] = {"s": 1.0, "ms": 1e-3, "us": 1e-6, "ns": 1e-9}

#: Column names that are a time axis, in the spellings labs actually use.
_TIME_NAMES: frozenset[str] = frozenset(
    {
        "time",
        "timestamp",
        "timestamps",
        "t",
        "seconds",
        "sec",
        "time_s",
        "time_ms",
        "time_us",
        "time_ns",
        "timestamp_s",
        "timestamp_ms",
        "timestamp_us",
        "timestamp_ns",
        "sample_time",
    }
)
_TIME_PREFIXES: tuple[str, ...] = ("time ", "time(", "timestamp ", "timestamp(")

#: Column names that look like a logical line worth ranking first as a train.
_TRIGGER_HINTS = ("ttl", "trigger", "strobe", "sync", "pulse", "exposure", "frame", "event")


def _is_time_column(header_name: str) -> bool:
    """Return whether *header_name* identifies a time or timestamp axis."""
    lowered = header_name.strip().lower()
    return lowered in _TIME_NAMES or lowered.startswith(_TIME_PREFIXES)


def _has_trigger_hint(header_name: str) -> bool:
    """Return whether *header_name* carries a known TTL/trigger substring."""
    lowered = header_name.strip().lower()
    return any(hint in lowered for hint in _TRIGGER_HINTS)


def _infer_time_unit(time_column: str) -> str:
    """Infer ``s``, ``ms``, ``us``, or ``ns`` from a header suffix when present."""
    lowered = time_column.strip().lower()
    for unit in ("ns", "us", "ms"):
        if lowered.endswith((f"_{unit}", f"({unit})", f"[{unit}]", f" {unit}")):
            return unit
    return "s"


def describe_config(config: dict[str, Any]) -> str:
    """One line naming what this configuration claims, for a report or a log."""
    trains = config.get("trains", [])
    if not trains:
        return "no trigger trains configured"
    return "; ".join(
        f"{train.get('id', '?')} = {train.get('kind', '?')} from column "
        f"{train.get('column', '?')!r}"
        for train in trains
    )


class TriggerCSVSource(TriggerSource):
    """Read declared trigger trains out of a delimited text file.

    Configuration shape::

        {
          "time_column": "t",
          "trains": [
            {"id": "front_strobe", "column": "cam0", "kind": "frame_strobe",
             "mode": "level", "threshold": 0.5, "target": "front.mp4"},
            {"id": "sync", "column": "sync", "kind": "sync_train", "mode": "level"},
            {"id": "stim", "column": "stim_time", "kind": "sparse_events",
             "mode": "timestamps"}
          ]
        }

    ``time_column`` is required for ``level`` trains and ignored by
    ``timestamps`` ones, whose column *is* the time.
    """

    @classmethod
    def display_name(cls) -> str:
        """Named for the kind of evidence, not the rig that produced it."""
        return "Trigger / TTL (CSV)"

    @classmethod
    def display_aliases(cls) -> list[str]:
        """The purposes users come looking for this under."""
        return ["Camera Frame Strobe (CSV)", "Sync Pulse Train (CSV)"]

    def __init__(self) -> None:
        self._path: Path | None = None
        self._config: dict[str, Any] = {}
        self._columns: tuple[str, ...] = ()
        self._separator: str = ","
        self._resolutions: dict[str, float] = {}
        self._incomplete: dict[str, int] = {}

    # ── discovery ────────────────────────────────────────────────────

    @classmethod
    def can_open(cls, path: Path) -> float:
        """Prefer a delimited file whose header names something trigger-shaped.

        Deliberately below `CSVLoader`'s flat 0.8 unless the header actually
        looks like trigger evidence: most CSVs in a recording folder are data,
        and a format that volunteers for all of them is a format the user has
        to keep correcting.
        """
        if path.is_dir() or path.suffix.lower() not in (".csv", ".tsv", ".txt"):
            return 0.0
        header = _peek_header(path)
        if not header or not any(_is_time_column(name) for name in header):
            return 0.0
        non_time = [name for name in header if not _is_time_column(name)]
        if any(_has_trigger_hint(name) for name in non_time):
            return 0.9
        return 0.2

    @classmethod
    def suggest_trains(cls, path: Path) -> list[dict[str, Any]]:
        """A starting configuration the user corrects, never one applied silently.

        Includes all non-time columns in the header (hint-matching columns ranked
        first) so DAQ exports naming lines ``cam0``, ``din0``, ``dio1``, ``gpio0``,
        ``ch0``, or ``stim_time`` are never dropped. Every level suggestion starts
        as ``sync_train`` so frame-strobe topology is never guessed silently.
        """
        header = _peek_header(path)
        if not header:
            return []
        time_index = next((i for i, col in enumerate(header) if _is_time_column(col)), -1)
        time_column = header[time_index] if time_index >= 0 else ""
        non_time = [
            col for idx, col in enumerate(header) if idx != time_index and not _is_time_column(col)
        ]
        ordered = [
            *[col for col in non_time if _has_trigger_hint(col)],
            *[col for col in non_time if not _has_trigger_hint(col)],
        ]
        default_mode = LEVEL if time_column else TIMESTAMPS
        default_kind = (
            str(TriggerKind.SYNC_TRAIN) if time_column else str(TriggerKind.SPARSE_EVENTS)
        )
        trains: list[dict[str, Any]] = [
            {
                "id": col,
                "column": col,
                "kind": default_kind,
                "mode": default_mode,
                "threshold": 0.5,
                "active_low": False,
            }
            for col in ordered
        ]
        if not trains and time_column:
            trains = [
                {
                    "id": "events",
                    "column": time_column,
                    "kind": str(TriggerKind.SPARSE_EVENTS),
                    "mode": TIMESTAMPS,
                    "active_low": False,
                }
            ]
        unit = _infer_time_unit(time_column)
        return [{"time_column": time_column, "time_unit": unit, "trains": trains}] if trains else []

    # ── the contract ─────────────────────────────────────────────────

    def open(self, path: Path, config: dict[str, Any]) -> None:
        if path.is_dir():
            raise FileUnreadableError(
                f"{path.name} is a folder, not a delimited file. Choose a single file, "
                "or a format that reads a recording directory."
            )
        separator = "\t" if path.suffix.lower() == ".tsv" else ","
        try:
            sample = pl.read_csv(path, separator=separator, n_rows=16)
        except Exception as error:  # noqa: BLE001 - polars raises many shapes
            raise FileUnreadableError(f"{path.name} could not be read: {error}") from error

        self._path = path
        self._config = dict(config)
        self._columns = tuple(sample.columns)
        self._separator = separator
        self._resolutions.clear()
        self._incomplete.clear()
        self._validate()

    def trains(self) -> list[str]:
        return [str(train["id"]) for train in self._config.get("trains", [])]

    def kind_of(self, train_id: str) -> str:
        return str(self._train(train_id).get("kind", TriggerKind.SYNC_TRAIN))

    def read_train(self, train_id: str) -> tuple[np.ndarray, np.ndarray | None]:
        if self._path is None:
            raise FileUnreadableError("No trigger file has been opened.")
        train = self._train(train_id)
        column = str(train["column"])
        self._require_column(column)
        unit = str(self._config.get("time_unit", "s"))
        if unit not in _UNIT_SCALE:
            raise FileUnreadableError(
                "Choose seconds, milliseconds, microseconds, or nanoseconds for trigger timestamps."
            )
        scale = _UNIT_SCALE[unit]
        if str(train.get("mode", LEVEL)) == TIMESTAMPS:
            return self._read_timestamp_train(self._path, column, scale)
        return self._read_level_train(self._path, train_id, train, column, scale)

    def _read_timestamp_train(
        self, path: Path, column: str, scale: float
    ) -> tuple[np.ndarray, None]:
        parts: list[np.ndarray] = []
        try:
            batches = iter(
                pl.scan_csv(path, separator=self._separator)
                .select(column)
                .collect_batches(chunk_size=_CSV_BATCH_ROWS)
            )
            for batch in batches:
                arr = batch.get_column(column).cast(pl.Float64).to_numpy() * scale
                parts.append(arr[np.isfinite(arr)])
        except Exception as error:  # noqa: BLE001
            raise FileUnreadableError(f"{self._name()} could not be read: {error}") from error
        times = np.concatenate(parts) if parts else np.empty(0, dtype=np.float64)
        if len(times) and np.any(np.diff(times) <= 0):
            times = np.unique(times)
        return times, None

    def _read_level_train(
        self, path: Path, train_id: str, train: dict[str, Any], column: str, scale: float
    ) -> tuple[np.ndarray, np.ndarray | None]:
        time_column = str(self._config.get("time_column", ""))
        self._require_column(time_column)
        max_interval = 0.0
        prev_last_time: float | None = None

        def _iter_level_chunks() -> Iterator[tuple[np.ndarray, np.ndarray]]:
            nonlocal max_interval, prev_last_time
            select_cols = [time_column] if time_column == column else [time_column, column]
            try:
                batch_iter = iter(
                    pl.scan_csv(path, separator=self._separator)
                    .select(select_cols)
                    .collect_batches(chunk_size=_CSV_BATCH_ROWS)
                )
            except Exception as error:  # noqa: BLE001
                raise FileUnreadableError(f"{self._name()} could not be read: {error}") from error
            while True:
                try:
                    batch = next(batch_iter)
                    t_chunk = batch.get_column(time_column).cast(pl.Float64).to_numpy() * scale
                    v_chunk = batch.get_column(column).cast(pl.Float64).to_numpy()
                except StopIteration:
                    break
                except Exception as error:  # noqa: BLE001
                    raise FileUnreadableError(
                        f"{self._name()} could not be read: {error}"
                    ) from error
                if len(t_chunk) == 0:
                    continue
                if prev_last_time is not None:
                    dt = float(t_chunk[0] - prev_last_time)
                    max_interval = dt if np.isfinite(dt) and dt > max_interval else max_interval
                if len(t_chunk) > 1:
                    diffs = np.diff(t_chunk)
                    valid = diffs[np.isfinite(diffs) & (diffs > 0.0)]
                    if len(valid):
                        max_interval = max(max_interval, float(valid.max()))
                prev_last_time = float(t_chunk[-1])
                yield t_chunk, v_chunk

        active_low = bool(train.get("active_low", self._config.get("active_low", False)))
        pulses = extract_pulses(
            _iter_level_chunks(),
            source_id=f"{self._name()}:{train_id}",
            kind=TriggerKind(self.kind_of(train_id)),
            threshold=float(train.get("threshold", 0.5)),
            min_interval=float(train.get("min_interval", 0.0)),
            active_low=active_low,
        )
        self._resolutions[train_id] = max_interval
        self._incomplete[train_id] = pulses.incomplete_count
        return pulses.times, pulses.durations

    def time_resolution(self, train_id: str) -> float:
        """Return the observed timestamp quantization for a sampled train, in seconds."""
        return self._resolutions.get(train_id, 0.0)

    def incomplete_count(self, train_id: str) -> int:
        """Return sampled pulses excluded because an edge crossed unavailable data."""
        return self._incomplete.get(train_id, 0)

    def target_hint(self, train_id: str) -> str:
        return str(self._train(train_id).get("target", ""))

    # ── internals ────────────────────────────────────────────────────

    def _name(self) -> str:
        return self._path.name if self._path is not None else "trigger-csv"

    def _train(self, train_id: str) -> dict[str, Any]:
        for train in self._config.get("trains", []):
            if str(train.get("id")) == train_id:
                return dict(train)
        raise FileUnreadableError(
            f"{self._name()} has no trigger train called {train_id!r}. It offers: "
            f"{', '.join(self.trains()) or 'none'}."
        )

    def _require_column(self, name: str) -> None:
        if self._path is None:
            raise FileUnreadableError("No trigger file has been opened.")
        if name not in self._columns:
            raise FileUnreadableError(
                f"{self._name()} has no column {name!r}. It has: {', '.join(self._columns)}."
            )

    def _validate(self) -> None:
        """Refuse a configuration that names something the file does not have.

        At open, not at read: a train that cannot be read is worth knowing
        about while the user is still looking at the import dialog, not once an
        alignment has been set up around it.
        """
        declared = self._config.get("trains", [])
        if not declared:
            raise FileUnreadableError(
                f"{self._name()} was opened as trigger evidence with no trains declared. "
                "Say which columns are trigger lines and what kind of trigger each one is."
            )
        seen: set[str] = set()
        for train in declared:
            train_id = str(train.get("id", ""))
            if not train_id:
                raise FileUnreadableError("Every trigger train needs an id.")
            if train_id in seen:
                raise FileUnreadableError(f"Two trigger trains are both called {train_id!r}.")
            seen.add(train_id)
            self._require_column(str(train.get("column", "")))
            try:
                TriggerKind(str(train.get("kind", "")))
            except ValueError:
                raise FileUnreadableError(
                    f"{train_id!r} declares an unknown trigger kind "
                    f"{train.get('kind')!r}. Known kinds: "
                    f"{', '.join(k.value for k in TriggerKind)}."
                ) from None
            if str(train.get("mode", LEVEL)) == LEVEL:
                self._require_column(str(self._config.get("time_column", "")))


def _rate_from_times(times: np.ndarray) -> tuple[int, float | None]:
    """Compute ``(event_count, median_rate_hz)`` from extracted pulse timestamps."""
    count = int(len(times))
    if count < 2:
        return count, None
    median_dt = float(np.median(np.diff(times)))
    return (count, float(1.0 / median_dt)) if median_dt > 0.0 else (count, None)


def _preview_one_spec(
    df: pl.DataFrame,
    time_column: str,
    scale: float,
    spec: TrainSpec,
) -> tuple[int, float | None]:
    """Evaluate pulse count and median Hz for one :class:`TrainSpec` over *df*."""
    if spec.column not in df.columns:
        return 0, None
    if spec.mode == TIMESTAMPS:
        arr = df.get_column(spec.column).cast(pl.Float64, strict=False).to_numpy() * scale
        times = arr[np.isfinite(arr)]
        if len(times) > 1 and np.any(np.diff(times) <= 0):
            times = np.unique(times)
        return _rate_from_times(times)
    if time_column not in df.columns:
        return 0, None
    t_raw = df.get_column(time_column).cast(pl.Float64, strict=False).to_numpy() * scale
    v_raw = df.get_column(spec.column).cast(pl.Float64, strict=False).to_numpy()
    valid_t = np.isfinite(t_raw)
    try:
        pulses = extract_pulses(
            [(t_raw[valid_t], v_raw[valid_t])],
            source_id=f"preview:{spec.column}",
            kind=TriggerKind(str(spec.kind)),
            threshold=float(spec.threshold),
            min_interval=max(0.0, float(spec.min_interval)),
            active_low=bool(spec.active_low),
        )
    except (SyncEvidenceError, ValueError):
        return 0, None
    return _rate_from_times(pulses.times)


def preview_trigger_counts(
    path: Path,
    time_column: str,
    time_unit: str,
    specs: Sequence[TrainSpec],
    max_rows: int = 50_000,
) -> dict[str, tuple[int, float | None]]:
    """Return ``{column: (event_count, median_rate_hz)}`` on a bounded CSV prefix."""
    if not specs:
        return {}
    if time_unit not in _UNIT_SCALE:
        raise FileUnreadableError(
            "Choose seconds, milliseconds, microseconds, or nanoseconds for trigger timestamps."
        )
    if max_rows <= 0 or not path.is_file():
        return {spec.column: (0, None) for spec in specs}
    separator = "\t" if path.suffix.lower() == ".tsv" else ","
    try:
        df = pl.read_csv(path, separator=separator, n_rows=max_rows)
    except Exception:  # noqa: BLE001 - preview never crashes on malformed prefix
        return {spec.column: (0, None) for spec in specs}
    scale = _UNIT_SCALE[time_unit]
    return {spec.column: _preview_one_spec(df, time_column, scale, spec) for spec in specs}


def _peek_header(path: Path) -> list[str]:
    """The first row's field names, without reading the file in."""
    try:
        with path.open("r", encoding="utf-8", errors="replace") as handle:
            first = handle.readline()
    except OSError:
        return []
    stripped = first.rstrip("\r\n")
    if not stripped:
        return []
    separator = "\t" if path.suffix.lower() == ".tsv" else ","
    parsed = next(csv.reader([stripped], delimiter=separator), [])
    return [field.strip() for field in parsed if field.strip()]
