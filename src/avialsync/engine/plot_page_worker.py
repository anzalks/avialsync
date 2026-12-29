"""Prepare bounded pyramid pages without querying data on the UI thread."""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass

import numpy as np
from PySide6.QtCore import QObject, Signal, Slot

from avialsync.core.channel_reader import MappedChannelReader
from avialsync.core.pyramid import PyramidReader
from avialsync.core.timeline import TimeMap
from avialsync.core.trials import TimeWarp


@dataclass(frozen=True)
class PlotRowRequest:
    """A row's own pyramid reader and its clock mapping frozen at request time.

    The reader is the row's, not a fresh one: its levels are already mapped,
    which made a warm 48-row page seven times cheaper than reopening them, and
    it adds no memory maps of its own to keep a cache folder busy on Windows.
    `PyramidReader` keeps its level cache consistent across threads.
    """

    index: int
    reader: PyramidReader
    source_id: str
    time_map: TimeMap


@dataclass(frozen=True)
class PlotPage:
    """One viewport of ready-to-draw bounded row curves.

    ``t0`` is the page's start in view time: master time with any collapsed
    gaps drawn as breaks (D-218), master time itself when none are.
    """

    generation: int
    t0: float
    rows: tuple[tuple[int, np.ndarray, np.ndarray], ...]


class PlotPageWorker(QObject):
    """Read and shape one page, stopping when a newer request supersedes it."""

    finished = Signal(object)
    cancelled = Signal()
    error = Signal(str)
    progress = Signal(int)

    def __init__(
        self,
        generation: int,
        t0: float,
        t1: float,
        budget: int,
        rows: tuple[PlotRowRequest, ...],
        warp: TimeWarp | None = None,
    ) -> None:
        super().__init__()
        self.generation = generation
        self.t0 = t0
        self.t1 = t1
        self.warp = warp or TimeWarp()
        self.budget = budget
        self.rows = rows
        self._cancelled = threading.Event()

    def cancel(self) -> None:
        """Discard this page at the next row boundary."""
        self._cancelled.set()

    def can_cancel(self) -> bool:
        return not self._cancelled.is_set()

    @Slot()
    def run(self) -> None:
        """Prepare bounded interleaved min/max curves for the requested viewport."""
        prepared: list[tuple[int, np.ndarray, np.ndarray]] = []
        try:
            first, last = self.warp.to_master(self.t0), self.warp.to_master(self.t1)
            total = len(self.rows)
            for number, spec in enumerate(self.rows):
                if self._cancelled.is_set():
                    self.cancelled.emit()
                    return
                reader = MappedChannelReader(spec.reader, spec.time_map, spec.source_id)
                t, lower, upper, gaps = reader.query(first, last, max_points=self.budget)
                x = np.repeat(self.warp.to_view_array(t) - self.t0, 2)
                y = np.empty(len(x), dtype=np.float64)
                y[0::2] = lower
                y[1::2] = upper
                gap_arr = np.asarray(gaps, dtype=bool)
                if np.any(gap_arr):
                    y[np.repeat(gap_arr, 2)] = np.nan
                prepared.append((spec.index, x, y))
                if (number & 15) == 15 or number + 1 == total:
                    self.progress.emit(int(100 * (number + 1) / max(total, 1)))
                if (number & 7) == 7 and number + 1 < total:
                    time.sleep(0)
            if self._cancelled.is_set():
                self.cancelled.emit()
            else:
                self.finished.emit(PlotPage(self.generation, self.t0, tuple(prepared)))
        except Exception as error:
            self.error.emit(str(error))
        finally:
            # The readers are the rows' own memory maps; a finished worker that
            # still held them would keep a closed trial's cache busy on Windows.
            self.rows = ()
