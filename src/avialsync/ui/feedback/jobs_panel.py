"""What is running and what just finished.

``JobManager`` has always known this — state, elapsed time, whether a worker
offers a cancel, whether it has gone quiet — and none of it was visible.  When
something takes longer than expected the only honest answer to "is it stuck?"
was the log.

History is bounded at :data:`_MAX_HISTORY`: this is a glance, not an audit
trail, and an unbounded list of finished jobs is a memory leak with a scrollbar.
"""

from __future__ import annotations

import dataclasses
import time
from collections.abc import Callable, Sequence

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QGroupBox,
    QHeaderView,
    QPushButton,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from avialsync.ui.design_tokens import spacing
from avialsync.ui.empty_note import EmptyNote
from avialsync.ui.i18n import tr
from avialsync.ui.tables import ThemedTable

#: Finished jobs kept for reference.
_MAX_HISTORY = 20


@dataclasses.dataclass(frozen=True)
class FinishedJob:
    """One completed job, for the history rows."""

    label: str
    outcome: str
    duration_s: float
    finished_at: float


class JobsPanel(QGroupBox):
    """Running jobs above, recently finished below."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(tr("Background Tasks"), parent)
        self._history: list[FinishedJob] = []

        layout = QVBoxLayout(self)
        layout.setContentsMargins(spacing("s"), spacing("s"), spacing("s"), spacing("s"))

        self._table = ThemedTable(0, 4)
        self._table.setHorizontalHeaderLabels([tr("Task"), tr("State"), tr("Time"), ""])
        header = self._table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        self._table.verticalHeader().setVisible(False)
        self._table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self._table.setAccessibleName(tr("Background tasks, running and recently finished"))
        layout.addWidget(self._table)
        self.empty_note = EmptyNote(
            tr(
                "Nothing is running. Imports, exports, cache builds and session saves "
                "appear here while they work, then stay listed for a while."
            ),
            self,
        )
        layout.addWidget(self.empty_note)
        self._table.hide()

    # ── updating ─────────────────────────────────────────────────────

    def record_finished(self, label: str, outcome: str, duration_s: float) -> None:
        """Note a job that ended, keeping the history bounded."""
        self._history.insert(0, FinishedJob(label, outcome, duration_s, time.monotonic()))
        del self._history[_MAX_HISTORY:]

    def refresh(
        self,
        running: list[tuple[str, str, float]],
        cancel_callbacks: Sequence[Callable[[], None] | None] | None = None,
    ) -> None:
        """Redraw from *running* -- ``(label, state, elapsed_seconds)`` -- plus history.

        Callers rate-limit this; it is never driven from the clock tick.
        """
        rows: list[tuple[str, str, float, bool, Callable[[], None] | None]] = []
        for idx, (label, state, elapsed) in enumerate(running):
            cancel_cb = (
                cancel_callbacks[idx]
                if cancel_callbacks is not None and idx < len(cancel_callbacks)
                else None
            )
            rows.append((label, state, elapsed, False, cancel_cb))
        rows.extend((job.label, job.outcome, job.duration_s, True, None) for job in self._history)

        self._table.setRowCount(len(rows))
        self._table.setVisible(bool(rows))
        self.empty_note.setVisible(not rows)
        for index, (label, state, seconds, done, cancel_cb) in enumerate(rows):
            self._table.removeCellWidget(index, 3)
            name = QTableWidgetItem(label)
            if done:
                # Finished rows read as history rather than competing with what
                # is happening now.
                name.setForeground(self.palette().placeholderText())
            self._table.setItem(index, 0, name)

            state_item = QTableWidgetItem(state)
            state_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self._table.setItem(index, 1, state_item)

            time_item = QTableWidgetItem(tr("{seconds:.1f} s").format(seconds=seconds))
            time_item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            self._table.setItem(index, 2, time_item)

            if not done and cancel_cb is not None:
                btn = QPushButton(tr("Cancel"), self._table)
                btn.setAccessibleName(tr("Cancel {task}").format(task=label))
                btn.setToolTip(tr("Stop {task}").format(task=label))
                btn.setEnabled("cancelling" not in state)
                btn.clicked.connect(cancel_cb)
                self._table.setCellWidget(index, 3, btn)
            else:
                self._table.setItem(index, 3, QTableWidgetItem(""))

    # ── inspection ───────────────────────────────────────────────────

    @property
    def row_count(self) -> int:
        return self._table.rowCount()

    @property
    def history(self) -> list[FinishedJob]:
        return list(self._history)
