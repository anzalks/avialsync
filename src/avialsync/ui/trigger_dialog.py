"""Saying what each column of a trigger file actually is.

Nothing in a CSV says whether a logical line is a camera's exposure strobe, a
pulse generator's trigger, or a shared sync wave -- and that distinction is not
cosmetic. A strobe is evidence that frames *happened* and licenses an exact
per-frame mapping; a trigger records only that they were asked for, and a drop
looks exactly like a frame that arrived. So the user declares it, once, and the
declaration is what the session stores and what the model ladder reads.

The dialog leads with that question rather than burying it: the kind column is
the first thing after the name, and nothing is pre-selected as a strobe.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtGui import QShowEvent
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFormLayout,
    QHeaderView,
    QLabel,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from avialsync.core.triggers import TrainSpec, TriggerKind
from avialsync.loaders.trigger_csv import preview_trigger_counts
from avialsync.ui.i18n import tr
from avialsync.ui.tables import ThemedTable
from avialsync.ui.theme import set_bold

__all__ = ["TriggerEvidenceDialog"]

#: What each kind means, in the terms that decide what it licenses. Shown as
#: the row's tooltip, because the difference between two of these is the
#: difference between an exact mapping and a fitted one.
_KIND_HELP = {
    TriggerKind.FRAME_STROBE: tr(
        "The camera emitted one pulse per exposure it actually took. Pulse count is "
        "frame count, a dropped frame shows as a gap in the train, and each frame can "
        "be given the time its own exposure was measured at."
    ),
    TriggerKind.FRAME_TRIGGER: tr(
        "A pulse generator asked the camera for each exposure. This records the "
        "request, not the result: a frame the camera dropped looks exactly like one it "
        "kept, so pairing by index would shift everything after the loss."
    ),
    TriggerKind.SYNC_TRAIN: tr(
        "A shared square wave both systems recorded, far sparser than the frame rate. "
        "Enough to follow the two clocks wherever they wander, not enough to identify "
        "a frame."
    ),
    TriggerKind.SPARSE_EVENTS: tr(
        "A few landmarks -- a start pulse, a stop pulse, a switch thrown by hand. "
        "Enough to place a recording, rarely enough to check the placing."
    ),
}

_COLUMNS = (
    "Use",
    "Train",
    "Column",
    "What it is",
    "Evidence about",
    "Input",
    "High threshold",
    "Minimum interval (s)",
    "Active-low",
    "Detected",
)


@dataclass(frozen=True)
class TrainChoice:
    """One train the user kept, and what they said it is."""

    train_id: str
    column: str
    kind: TriggerKind
    target: str
    mode: str
    active_low: bool = False


def _disambiguated_target_names(target_paths: list[str]) -> list[str]:
    """Disambiguate equal camera filenames with shortest parent folder context."""
    names = [Path(p).name for p in target_paths]
    groups: dict[str, list[int]] = defaultdict(list)
    for idx, name in enumerate(names):
        groups[name].append(idx)
    for name, indices in groups.items():
        if len(indices) < 2:
            continue
        peers = [Path(target_paths[i]) for i in indices]
        distinct: list[str] | None = None
        for depth in range(1, 4):
            contexts = [str(Path(*peer.parent.parts[-depth:])) for peer in peers]
            if len(set(contexts)) == len(peers):
                distinct = contexts
                break
        for number, idx in enumerate(indices, start=1):
            names[idx] = (
                tr("{name} — {folder}").format(name=name, folder=distinct[number - 1])
                if distinct is not None
                else tr("{name} ({number})").format(name=name, number=number)
            )
    return names


class TriggerEvidenceDialog(QDialog):
    """Confirm or correct what a trigger file's columns are."""

    def __init__(
        self,
        path: Path,
        suggestion: dict[str, Any],
        target_paths: list[str],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(tr("Trigger evidence — {name}").format(name=path.name))
        self._path = path
        self._suggestion = suggestion
        self._target_paths = list(target_paths)
        self._target_labels = _disambiguated_target_names(self._target_paths)
        self._building = True

        layout = QVBoxLayout(self)
        heading = QLabel(
            tr(
                "Say what each of these columns is. Which way the wire ran decides what "
                "the pulses can prove, and nothing in the file records it."
            )
        )
        heading.setWordWrap(True)
        set_bold(heading)
        layout.addWidget(heading)
        form = QFormLayout()
        self._time_column = QComboBox(self)
        columns = list(
            dict.fromkeys(
                [str(suggestion.get("time_column", ""))]
                + [str(t.get("column", "")) for t in suggestion.get("trains", [])]
            )
        )
        self._time_column.addItems([c for c in columns if c])
        self._time_column.setAccessibleName(tr("Trigger time column"))
        self._time_column.setAccessibleDescription(
            tr("Column containing timestamps for sampled logical lines.")
        )
        self._units = QComboBox(self)
        for label, value in (
            (tr("Seconds"), "s"),
            (tr("Milliseconds"), "ms"),
            (tr("Microseconds"), "us"),
            (tr("Nanoseconds"), "ns"),
        ):
            self._units.addItem(label, value)
        self._units.setCurrentIndex(max(0, self._units.findData(suggestion.get("time_unit", "s"))))
        self._units.setAccessibleName(tr("Trigger timestamp units"))
        self._units.setAccessibleDescription(
            tr("Convert the file's timestamps to seconds without modifying the file.")
        )
        self._time_column.currentIndexChanged.connect(self._refresh_preview)
        self._units.currentIndexChanged.connect(self._refresh_preview)
        form.addRow(tr("Time column:"), self._time_column)
        form.addRow(tr("Timestamp units:"), self._units)
        layout.addLayout(form)

        trains = list(suggestion.get("trains", []))
        self._row_by_train_id: dict[str, int] = {}
        self._table = ThemedTable(len(trains), len(_COLUMNS), self)
        self._table.setHorizontalHeaderLabels([tr(name) for name in _COLUMNS])
        self._table.verticalHeader().setVisible(False)
        self._table.setAccessibleName(tr("Trigger trains in this file"))
        self._configure_table_header(len(trains))
        was_enabled = self._table.updatesEnabled()
        self._table.setUpdatesEnabled(False)
        try:
            for row, train in enumerate(trains):
                self._build_row(row, train)
        finally:
            self._table.setUpdatesEnabled(was_enabled)
        layout.addWidget(self._table)

        self._note = QLabel(
            tr(
                "Nothing is offered as an exposure strobe by default: whether these "
                "pulses came from frames that happened is a fact about the wiring, and "
                "it is what decides whether an exact per-frame mapping is allowed."
            )
        )
        self._note.setWordWrap(True)
        layout.addWidget(self._note)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Cancel | QDialogButtonBox.StandardButton.Ok,
            self,
        )
        self._ok_button = buttons.button(QDialogButtonBox.StandardButton.Ok)
        self._ok_button.setText(tr("Use as evidence"))
        self._ok_button.setAccessibleName(tr("Use as evidence"))
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self._building = False
        self._update_accept_enabled()
        if len(trains) <= 64:
            self._refresh_preview()

    # ── construction ─────────────────────────────────────────────────

    def _configure_table_header(self, train_count: int) -> None:
        """Avoid O(N) widget measurement stalls on wide trigger files."""
        header = self._table.horizontalHeader()
        metrics = self._table.fontMetrics()
        if train_count > 64:
            header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
            header.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
            widths = {
                0: min(72, max(44, metrics.horizontalAdvance(tr("Use")) + 24)),
                1: min(180, max(90, metrics.horizontalAdvance(tr("Train")) + 32)),
                2: min(180, max(90, metrics.horizontalAdvance(tr("Column")) + 32)),
                4: min(200, max(130, metrics.horizontalAdvance(tr("(ask when aligning)")) + 36)),
                5: min(180, max(120, metrics.horizontalAdvance(tr("Event timestamps")) + 36)),
                6: min(150, max(110, metrics.horizontalAdvance(tr("High threshold")) + 24)),
                7: min(170, max(130, metrics.horizontalAdvance(tr("Minimum interval (s)")) + 24)),
                8: min(110, max(80, metrics.horizontalAdvance(tr("Active-low")) + 24)),
                9: min(170, max(120, metrics.horizontalAdvance(tr("Detected")) + 40)),
            }
            for col, width in widths.items():
                self._table.setColumnWidth(col, width)
        else:
            header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
            header.setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
            header.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
            self._table.setColumnWidth(
                0, min(72, max(44, metrics.horizontalAdvance(tr("Use")) + 24))
            )

    def _build_row(self, row: int, train: dict[str, Any]) -> None:
        """One row per column the provider found, defaulting to kept."""
        train_id = str(train.get("id", ""))
        self._row_by_train_id.setdefault(train_id, row)
        use = QCheckBox(self)
        use.setChecked(True)
        use.setAccessibleName(tr("Use {name} as evidence").format(name=train_id))
        use.toggled.connect(self._update_accept_enabled)
        self._table.setCellWidget(row, 0, use)

        self._table.setItem(row, 1, QTableWidgetItem(train_id))
        self._table.setItem(row, 2, QTableWidgetItem(str(train.get("column", ""))))

        kinds = QComboBox(self)
        for kind in TriggerKind:
            kinds.addItem(_kind_label(kind), str(kind))
            kinds.setItemData(kinds.count() - 1, tr(_KIND_HELP[kind]), Qt.ItemDataRole.ToolTipRole)
        kinds.setCurrentIndex(kinds.findData(str(train.get("kind", TriggerKind.SYNC_TRAIN))))
        kinds.setAccessibleName(tr("What {name} is evidence of").format(name=train_id))
        kinds.currentIndexChanged.connect(lambda _i, combo=kinds: self._explain(combo))
        kinds.currentIndexChanged.connect(self._refresh_preview)
        self._table.setCellWidget(row, 3, kinds)

        targets = QComboBox(self)
        targets.addItem(tr("(ask when aligning)"), "")
        for label, candidate in zip(self._target_labels, self._target_paths, strict=True):
            targets.addItem(label, candidate)
            targets.setItemData(targets.count() - 1, candidate, Qt.ItemDataRole.ToolTipRole)
        hinted = str(train.get("target", ""))
        if hinted:
            index = targets.findData(hinted)
            targets.setCurrentIndex(index if index >= 0 else 0)
        targets.setAccessibleName(tr("What {name} is evidence about").format(name=train_id))
        self._table.setCellWidget(row, 4, targets)
        mode = QComboBox(self)
        mode.addItem(tr("Sampled signal"), "level")
        mode.addItem(tr("Event timestamps"), "timestamps")
        mode.setCurrentIndex(max(0, mode.findData(train.get("mode", "level"))))
        mode.setAccessibleName(tr("Input type for {name}").format(name=train_id))
        mode.setAccessibleDescription(tr("Use transitions in a signal or one timestamp per event."))
        mode.currentIndexChanged.connect(self._refresh_preview)
        self._table.setCellWidget(row, 5, mode)
        for column, key, default in ((6, "threshold", 0.5), (7, "min_interval", 0.0)):
            spin = QDoubleSpinBox(self)
            spin.setRange(-1e12 if column == 6 else 0.0, 1e12)
            spin.setDecimals(6)
            spin.setKeyboardTracking(False)
            spin.setValue(float(train.get(key, default)))
            spin.setAccessibleName(
                tr("Pulse threshold for {name}").format(name=train_id)
                if column == 6
                else tr("Minimum pulse interval for {name}").format(name=train_id)
            )
            spin.setAccessibleDescription(
                tr("Applied only to a sampled logical signal; interval is in seconds.")
            )
            spin.setEnabled(mode.currentData() == "level")
            mode.currentIndexChanged.connect(
                lambda _i, choice=mode, control=spin: control.setEnabled(
                    choice.currentData() == "level"
                )
            )
            spin.valueChanged.connect(self._refresh_preview)
            self._table.setCellWidget(row, column, spin)

        active_low = QCheckBox(self)
        active_low.setChecked(bool(train.get("active_low", False)))
        active_low.setAccessibleName(tr("Active-low falling edge for {name}").format(name=train_id))
        active_low.setToolTip(
            tr("Extract pulses on high-to-low falling transitions (inverted TTL).")
        )
        active_low.setAccessibleDescription(active_low.toolTip())
        active_low.setEnabled(mode.currentData() == "level")
        mode.currentIndexChanged.connect(
            lambda _i, choice=mode, control=active_low: control.setEnabled(
                choice.currentData() == "level"
            )
        )
        active_low.toggled.connect(self._refresh_preview)
        self._table.setCellWidget(row, 8, active_low)

        detected = QTableWidgetItem("")
        detected.setFlags(detected.flags() & ~Qt.ItemFlag.ItemIsEditable)
        self._table.setItem(row, 9, detected)

    def _explain(self, combo: QComboBox) -> None:
        """Put the chosen kind's consequences under the table, not in a tooltip only."""
        self._note.setText(tr(_KIND_HELP[TriggerKind(str(combo.currentData()))]))

    def _update_accept_enabled(self) -> None:
        """Disable confirmation when every train row has been unticked."""
        if getattr(self, "_building", False):
            return
        any_kept = bool(self.choices())
        self._ok_button.setEnabled(any_kept)
        self._ok_button.setToolTip(
            "" if any_kept else tr("Tick at least one column to use as trigger evidence.")
        )

    def _refresh_preview(self, *_args: object) -> None:
        """Compute live pulse counts and median Hz on a bounded prefix of the CSV."""
        if getattr(self, "_building", False) or self._table.rowCount() > 64:
            return
        specs: list[TrainSpec] = []
        row_for_col: list[tuple[int, str]] = []
        for row in range(self._table.rowCount()):
            col_item = self._table.item(row, 2)
            kinds = self._table.cellWidget(row, 3)
            mode = self._table.cellWidget(row, 5)
            thresh = self._table.cellWidget(row, 6)
            min_int = self._table.cellWidget(row, 7)
            act_low = self._table.cellWidget(row, 8)
            if (
                col_item is None
                or not isinstance(kinds, QComboBox)
                or not isinstance(mode, QComboBox)
            ):
                continue
            col_name = col_item.text()
            specs.append(
                TrainSpec(
                    train_id=f"row_{row}",
                    column=col_name,
                    kind=TriggerKind(str(kinds.currentData())),
                    mode=str(mode.currentData()),
                    threshold=thresh.value() if isinstance(thresh, QDoubleSpinBox) else 0.5,
                    min_interval=min_int.value() if isinstance(min_int, QDoubleSpinBox) else 0.0,
                    active_low=act_low.isChecked() if isinstance(act_low, QCheckBox) else False,
                )
            )
            row_for_col.append((row, col_name))
        counts = preview_trigger_counts(
            self._path,
            self._time_column.currentText(),
            str(self._units.currentData() or "s"),
            specs,
        )
        for row, col_name in row_for_col:
            count, hz = counts.get(col_name, (0, None))
            item = self._table.item(row, 9)
            if item is None:
                continue
            text = (
                tr("{count} pulses ({hz:.2f} Hz)").format(count=count, hz=hz)
                if hz is not None
                else tr("{count} events").format(count=count)
            )
            item.setText(text)

    # ── result ───────────────────────────────────────────────────────

    def choices(self) -> list[TrainChoice]:
        """The trains the user kept, with what they said each one is."""
        kept: list[TrainChoice] = []
        for row in range(self._table.rowCount()):
            use = self._table.cellWidget(row, 0)
            if not isinstance(use, QCheckBox) or not use.isChecked():
                continue
            kinds = self._table.cellWidget(row, 3)
            targets = self._table.cellWidget(row, 4)
            train_item = self._table.item(row, 1)
            column_item = self._table.item(row, 2)
            mode = self._table.cellWidget(row, 5)
            act_low = self._table.cellWidget(row, 8)
            if not isinstance(mode, QComboBox):
                continue
            if not isinstance(kinds, QComboBox) or not isinstance(targets, QComboBox):
                continue
            kept.append(
                TrainChoice(
                    train_id=train_item.text() if train_item else "",
                    column=column_item.text() if column_item else "",
                    kind=TriggerKind(str(kinds.currentData())),
                    target=str(targets.currentData()),
                    mode=str(mode.currentData()),
                    active_low=act_low.isChecked() if isinstance(act_low, QCheckBox) else False,
                )
            )
        return kept

    def config(self) -> dict[str, Any]:
        """The provider configuration these choices amount to."""
        return {
            "time_column": self._time_column.currentText(),
            "time_unit": self._units.currentData(),
            "trains": [
                {
                    "id": choice.train_id,
                    "column": choice.column,
                    "kind": str(choice.kind),
                    "mode": choice.mode,
                    "target": choice.target,
                    "threshold": self._parameter(choice.train_id, 6),
                    "min_interval": self._parameter(choice.train_id, 7),
                    "active_low": choice.active_low,
                }
                for choice in self.choices()
            ],
        }

    def _parameter(self, train_id: str, column: int) -> float:
        row = self._row_by_train_id.get(train_id)
        if row is not None:
            item = self._table.item(row, 1)
            control = self._table.cellWidget(row, column)
            if item is not None and item.text() == train_id and isinstance(control, QDoubleSpinBox):
                return control.value()
        for row in range(self._table.rowCount()):
            item = self._table.item(row, 1)
            control = self._table.cellWidget(row, column)
            if item is not None and item.text() == train_id and isinstance(control, QDoubleSpinBox):
                return control.value()
        return 0.0

    def showEvent(self, event: QShowEvent) -> None:
        """Keep the table's own scrollbars usable on a small display."""
        super().showEvent(event)
        area = self.screen().availableGeometry().adjusted(16, 32, -16, -32)
        self.setMaximumSize(area.size())
        self.resize(min(1100, area.width()), min(580, area.height()))


def _kind_label(kind: TriggerKind) -> str:
    """A name a person recognises, rather than the wire value."""
    return {
        TriggerKind.FRAME_STROBE: tr("Camera exposure strobe"),
        TriggerKind.FRAME_TRIGGER: tr("External frame trigger"),
        TriggerKind.SYNC_TRAIN: tr("Shared sync pulse train"),
        TriggerKind.SPARSE_EVENTS: tr("Sparse landmarks"),
    }[kind]
