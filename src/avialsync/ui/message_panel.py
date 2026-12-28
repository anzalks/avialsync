"""Recorded messages: the store that maps them, and the panel that lists them.

A message is prose the *rig* wrote — an acquisition system's annotation stream,
a commented file header.  It is deliberately not an
:class:`~avialsync.ui.annotations.Marker`: a marker is authored by the user,
editable in place, and exported as their own work, while a message is evidence
belonging to the source file.  Sharing one store would make a data record
silently editable and would mix the two provenances in the annotation export,
so they stay apart and merely sit in neighbouring tabs.
"""

from __future__ import annotations

import dataclasses
from collections import Counter
from collections.abc import Iterable
from pathlib import Path

import numpy as np
from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtGui import QAction
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from avialsync.core.messages import Message
from avialsync.core.timeline import TimeMap
from avialsync.ui.design_tokens import ControlRole, apply_role, spacing
from avialsync.ui.empty_note import EmptyNote
from avialsync.ui.i18n import tr
from avialsync.ui.source_card import copy_to_clipboard
from avialsync.ui.tables import ThemedTable
from avialsync.ui.time_format import TimeDisplayMode, format_time


@dataclasses.dataclass(frozen=True)
class MappedMessage:
    """One message placed on the master clock, with the file it came from."""

    text: str
    #: Master-time seconds, or ``None`` for a record the file never timestamped.
    time: float | None
    source_id: str
    channel: str


def _time_maps_equal(first: TimeMap, second: TimeMap) -> bool:
    """Return whether two :class:`TimeMap` instances evaluate identically."""
    if (
        first.offset != second.offset
        or first.drift_ms_per_hour != second.drift_ms_per_hour
        or first._base_offset != second._base_offset
        or first._t_ref != second._t_ref
        or first.has_exact_mapping != second.has_exact_mapping
    ):
        return False
    if not first.has_exact_mapping:
        return True
    return (
        first._exact_offset_anchor == second._exact_offset_anchor
        and first._exact_drift_anchor == second._exact_drift_anchor
        and (
            first._exact_master is second._exact_master
            or np.array_equal(first._exact_master, second._exact_master)  # type: ignore[arg-type]
        )
        and (
            first._exact_source is second._exact_source
            or np.array_equal(first._exact_source, second._exact_source)  # type: ignore[arg-type]
        )
    )


class MessageStore(QObject):
    """Messages from every loaded source, on the master clock.

    Raw source times are kept, never mapped-and-forgotten: an offset correction
    has to move a note with the samples it describes, and that is only possible
    while the source-time original still exists.  This mirrors how channel data
    is remapped without being re-imported.
    """

    changed = Signal()

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._by_source: dict[str, tuple[Message, ...]] = {}
        self._maps: dict[str, TimeMap] = {}
        self._mappings = self._maps

    def set_source_messages(self, source_id: str, messages: tuple[Message, ...]) -> None:
        """Replace the messages attributed to *source_id*."""
        if not messages:
            if self._by_source.pop(source_id, None) is not None:
                self.changed.emit()
            return
        self._by_source[source_id] = tuple(messages)
        self.changed.emit()

    def set_source_time_map(self, source_id: str, time_map: TimeMap) -> None:
        """Install a full :class:`TimeMap` (including exact/piecewise knots) for *source_id*."""
        copied = time_map.copy()
        existing = self._maps.get(source_id)
        if existing is not None and _time_maps_equal(existing, copied):
            return
        if (
            existing is None
            and not copied.has_exact_mapping
            and copied.offset == 0.0
            and copied.drift_ms_per_hour == 0.0
            and copied._base_offset == 0.0
        ):
            return
        self._maps[source_id] = copied
        if source_id in self._by_source:
            self.changed.emit()

    def set_source_mapping(self, source_id: str, offset: float, drift_ms_per_hour: float) -> None:
        """Re-place one source's messages after its alignment changed."""
        offset = float(offset)
        drift_ms_per_hour = float(drift_ms_per_hour)
        existing = self._maps.get(source_id)
        if existing is None:
            if offset == 0.0 and drift_ms_per_hour == 0.0:
                return
            self._maps[source_id] = TimeMap(offset=offset, drift_ms_per_hour=drift_ms_per_hour)
        else:
            if existing.offset == offset and existing.drift_ms_per_hour == drift_ms_per_hour:
                return
            if (
                source_id not in self._by_source
                and not existing.has_exact_mapping
                and offset == 0.0
                and drift_ms_per_hour == 0.0
            ):
                self._maps.pop(source_id, None)
                return
            updated = existing.copy()
            updated.adjust_mapping(offset, drift_ms_per_hour)
            self._maps[source_id] = updated
        if source_id in self._by_source:
            self.changed.emit()

    def remove_source(self, source_id: str) -> None:
        self._maps.pop(source_id, None)
        if self._by_source.pop(source_id, None) is not None:
            self.changed.emit()

    def clear(self) -> None:
        had_any = bool(self._by_source)
        self._by_source.clear()
        self._maps.clear()
        if had_any:
            self.changed.emit()

    def messages(self) -> list[MappedMessage]:
        """Return every message on the master clock, untimed notes first.

        A recording that a session fans out into several streams hands the same
        annotation stream to each import, so the identical note arrives once per
        stream.  Collapsing them here rather than in the loader keeps the plugin
        contract honest — a source reports what it contains — and puts the fix
        where the duplication is actually observable.
        """
        seen: set[tuple[str, str]] = set()
        untimed: list[MappedMessage] = []
        timed: list[MappedMessage] = []
        for source_id, messages in self._by_source.items():
            time_map = self._maps.get(source_id)
            for message in messages:
                master = (
                    None
                    if message.time is None
                    else (message.time if time_map is None else time_map.to_master(message.time))
                )
                # Two streams of one recording repeat a note verbatim at the
                # same instant; two genuinely distinct notes that collide on
                # both text and microsecond are indistinguishable evidence
                # anyway, so showing one of them loses nothing a user could act
                # on.
                key = ("" if master is None else f"{master:.6f}", message.text)
                if key in seen:
                    continue
                seen.add(key)
                mapped = MappedMessage(
                    text=message.text,
                    time=master,
                    source_id=source_id,
                    channel=message.channel,
                )
                (untimed if master is None else timed).append(mapped)
        timed.sort(key=lambda m: float(m.time or 0.0))
        return untimed + timed


#: What an empty Log page says fills it.
_NO_MESSAGES = tr(
    "No log entries yet. Log entries appear here when an opened recording carries them, "
    "such as an acquisition system's event log."
)


class MessagePanel(QGroupBox):
    """Chronological list of recorded log entries; a row seeks the timeline.

    Read-only by construction.  The table never accepts an edit trigger, because
    the text belongs to the source file and an editable cell would invite a user
    to change a record they cannot save back.
    """

    seek_requested = Signal(float)

    _TIME_COLUMN = 0
    _SOURCE_COLUMN = 1
    _TEXT_COLUMN = 2

    def __init__(self, store: MessageStore, parent: QWidget | None = None) -> None:
        super().__init__(tr("Log"), parent)
        self._store = store
        self._store.changed.connect(self._refresh)
        self._filter = ""
        self._rows: list[MappedMessage] = []
        self._untimed: list[MappedMessage] = []
        self._names: dict[str, str] = {}
        self._time_mode = TimeDisplayMode.RELATIVE
        self._t_epoch = 0.0
        self._just_selected_row: int | None = None

        layout = QVBoxLayout(self)
        layout.setContentsMargins(spacing("s"), spacing("s"), spacing("s"), spacing("s"))

        top_row = QHBoxLayout()
        top_row.setContentsMargins(0, 0, 0, 0)
        top_row.setSpacing(spacing("xs"))
        self._search = QLineEdit(self)
        self._search.setPlaceholderText(tr("Filter log…"))
        self._search.setClearButtonEnabled(True)
        self._search.setAccessibleName(tr("Filter recorded log"))
        self._search.setToolTip(tr("Filter recorded log entries by text, source, or channel"))
        self._search.textChanged.connect(self._on_filter_changed)
        self.copy_button = QPushButton(tr("Copy Log"), self)
        apply_role(self.copy_button, ControlRole.SECONDARY)
        self.copy_button.setAccessibleName(tr("Copy visible log entries"))
        self.copy_button.setAccessibleDescription(
            tr("Copy visible recorded log entries and untimed source notes to the clipboard.")
        )
        self.copy_button.setToolTip(tr("Copy visible log entries to the clipboard"))
        self.copy_button.clicked.connect(self.copy_visible_log)
        top_row.addWidget(self._search, 1)
        top_row.addWidget(self.copy_button)
        layout.addLayout(top_row)

        # Untimed records are a separate block above the table, not rows in it.
        # The file gave them no time, and a "—" in a sorted time column reads as
        # a missing measurement rather than as a property of the record.
        self._notes = QLabel(self)
        self._notes.setWordWrap(True)
        self._notes.setTextInteractionFlags(Qt.TextInteractionFlag.TextBrowserInteraction)
        self._notes.setAccessibleName(tr("Untimed source notes"))
        self._notes.setVisible(False)
        layout.addWidget(self._notes)

        self._table = ThemedTable(0, 3, self)
        self._table.setHorizontalHeaderLabels([tr("Time"), tr("Source"), tr("Log")])
        header = self._table.horizontalHeader()
        header.setSectionResizeMode(self._TIME_COLUMN, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(self._SOURCE_COLUMN, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(self._TEXT_COLUMN, QHeaderView.ResizeMode.Stretch)
        metrics = self._table.fontMetrics()
        pad = spacing("xl", self._table)
        self._table.setColumnWidth(
            self._TIME_COLUMN, metrics.horizontalAdvance("00:00:00.000") + pad
        )
        self._table.setColumnWidth(
            self._SOURCE_COLUMN, metrics.horizontalAdvance("Board-100.stream · ch") + pad
        )
        self._table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._table.setAccessibleName(tr("Recorded log"))
        self._table.setToolTip(tr("Click a recorded log entry to seek the master timeline to it"))
        self._table.itemSelectionChanged.connect(self._on_row_activated)
        self._table.cellClicked.connect(self._on_cell_clicked)
        layout.addWidget(self._table)

        self._empty = EmptyNote(_NO_MESSAGES, self)
        layout.addWidget(self._empty)

        self._refresh()

    # ── Public API ────────────────────────────────────────────────────

    def set_time_mode(self, mode: TimeDisplayMode, t_epoch: float = 0.0) -> None:
        """Adopt the window's time display mode, like every other timed widget."""
        self._time_mode = mode
        self._t_epoch = t_epoch
        self._refresh()

    # ── Internal ──────────────────────────────────────────────────────

    def _on_filter_changed(self, text: str) -> None:
        self._filter = text.strip().casefold()
        self._apply_filter()

    def _matches(self, message: MappedMessage) -> bool:
        if not self._filter:
            return True
        name = self._names.get(message.source_id) or _source_name(message.source_id)
        haystack = f"{message.text} {name} {message.channel}"
        return self._filter in haystack.casefold()

    def _refresh(self) -> None:
        """Rebuild every row from the store, then apply the current filter.

        Called when the store changes or the time display does — the two things
        that change what a row *says*.  Typing in the filter box changes neither:
        it only changes which rows are worth looking at.  Rebuilding the table
        for a keystroke measured 51–87 ms at :data:`~avialsync.core.messages.MAX_MESSAGES`,
        two to three times the 30 ms an interaction is allowed to hold the UI
        thread for, so filtering hides rows instead.
        """
        messages = self._store.messages()
        self._untimed = [message for message in messages if message.time is None]
        self._rows = [message for message in messages if message.time is not None]
        self._names = _display_names(message.source_id for message in messages)

        was_enabled = self._table.updatesEnabled()
        self._table.setUpdatesEnabled(False)
        blocked = self._table.blockSignals(True)
        try:
            self._table.setRowCount(len(self._rows))
            for row, message in enumerate(self._rows):
                time_item = QTableWidgetItem(
                    format_time(float(message.time or 0.0), self._time_mode, self._t_epoch)
                )
                source_label = self._names.get(message.source_id) or _source_name(message.source_id)
                if message.channel:
                    source_label = f"{source_label} · {message.channel}"
                source_item = QTableWidgetItem(source_label)
                text_item = QTableWidgetItem(message.text)
                # The full text is the tooltip because a long note is elided in the
                # cell, and this panel exists to let it be read.
                text_item.setToolTip(message.text)
                self._table.setItem(row, self._TIME_COLUMN, time_item)
                self._table.setItem(row, self._SOURCE_COLUMN, source_item)
                self._table.setItem(row, self._TEXT_COLUMN, text_item)
        finally:
            self._table.blockSignals(blocked)
            self._table.setUpdatesEnabled(was_enabled)
        self._apply_filter()

    def _apply_filter(self) -> None:
        """Show the rows that match the filter, without rebuilding any of them."""
        notes = [note for note in self._untimed if self._matches(note)]
        self._notes.setVisible(bool(notes))
        if notes:
            self._notes.setText(
                "\n".join(
                    f"{self._names.get(note.source_id) or _source_name(note.source_id)}"
                    f": {note.text}"
                    for note in notes
                )
            )

        was_enabled = self._table.updatesEnabled()
        self._table.setUpdatesEnabled(False)
        blocked = self._table.blockSignals(True)
        shown = 0
        try:
            for row, message in enumerate(self._rows):
                hidden = not self._matches(message)
                self._table.setRowHidden(row, hidden)
                shown += not hidden
        finally:
            self._table.blockSignals(blocked)
            self._table.setUpdatesEnabled(was_enabled)

        has_any = bool(notes or shown)
        self.copy_button.setEnabled(has_any)
        self._table.setVisible(bool(shown))
        self._empty.setVisible(not has_any)
        self._empty.setText(
            tr("No message matches this filter.")
            if (self._rows or self._untimed) and not has_any
            else _NO_MESSAGES
        )

    def install_empty_action(self, action: QAction) -> None:
        """Offer the command that brings messages in."""
        self._empty.set_action(action)

    def copy_visible_log(self) -> str:
        """Format and copy visible untimed notes and timed log rows to the clipboard."""
        lines: list[str] = []
        if self._notes.isVisible() and self._notes.text():
            lines.append(self._notes.text())
        for row_idx in range(self._table.rowCount()):
            if self._table.isRowHidden(row_idx):
                continue
            cols: list[str] = []
            for col_idx in (self._TIME_COLUMN, self._SOURCE_COLUMN, self._TEXT_COLUMN):
                cell = self._table.item(row_idx, col_idx)
                cols.append(cell.text() if cell is not None else "")
            lines.append("\t".join(cols))
        payload = "\n".join(lines)
        if payload:
            copy_to_clipboard(payload)
        return payload

    def _on_row_activated(self) -> None:
        rows = {index.row() for index in self._table.selectedIndexes()}
        if len(rows) != 1:
            return
        row = rows.pop()
        if 0 <= row < len(self._rows):
            if QApplication.mouseButtons() != Qt.MouseButton.NoButton:
                self._just_selected_row = row
            else:
                self._just_selected_row = None
            time = self._rows[row].time
            if time is not None:
                self.seek_requested.emit(float(time))

    def _on_cell_clicked(self, row: int, _col: int) -> None:
        if self._just_selected_row == row:
            self._just_selected_row = None
            return
        self._just_selected_row = None
        if 0 <= row < len(self._rows) and not self._table.isRowHidden(row):
            time = self._rows[row].time
            if time is not None:
                self.seek_requested.emit(float(time))


def _source_name(source_id: str) -> str:
    """Return the file name of *source_id*, falling back to the id itself."""
    return Path(source_id).name or source_id


#: How far up a path the disambiguator may walk.  Four segments reaches the
#: record node in ``Record Node 101/experiment1/recording1/continuous/<stream>``,
#: which is the deepest collision this format produces.
_MAX_NAME_DEPTH = 5


def _path_tail(source_id: str, depth: int) -> str:
    """Return the last *depth* segments of *source_id*."""
    parts = Path(source_id).parts
    if not parts:
        return source_id
    return "/".join(parts[-depth:])


def _display_names(source_ids: Iterable[str]) -> dict[str, str]:
    """Return a short label per source, extended only as far as it must be.

    Two record nodes of one Open Ephys session write the same stream directory
    name under different ``Record Node N`` parents, so a file name alone labels
    both rows identically and the panel cannot say which rig wrote which note.
    Sources that do not collide keep the bare file name they always had.
    """
    labels: dict[str, str] = {}
    remaining = list(dict.fromkeys(source_ids))
    for depth in range(1, _MAX_NAME_DEPTH + 1):
        if not remaining:
            break
        candidates = {source_id: _path_tail(source_id, depth) for source_id in remaining}
        counts = Counter(candidates.values())
        still_ambiguous: list[str] = []
        for source_id in remaining:
            if counts[candidates[source_id]] == 1:
                labels[source_id] = candidates[source_id]
            else:
                still_ambiguous.append(source_id)
        remaining = still_ambiguous
    # Distinct ids that are still identical this far up differ only above the
    # depth cap; the full id is the only thing left that tells them apart.
    for source_id in remaining:
        labels[source_id] = source_id
    return labels
