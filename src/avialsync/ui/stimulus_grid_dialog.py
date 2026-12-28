"""Choose sensor-triggered windows for a comparison-grid video export."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import cast

import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import QEvent, Qt, Signal, Slot
from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from avialsync.core.channel_reader import MappedChannelReader
from avialsync.engine.export_worker import ReaderReference
from avialsync.engine.stimulus_grid_export import MAX_GRID_EVENTS
from avialsync.engine.stimulus_grid_worker import StimulusEventScanWorker, StimulusTimelineWorker
from avialsync.ui.i18n import tr
from avialsync.ui.playback_rates import PLAYBACK_RATE_STEPS, rate_label
from avialsync.ui.plot_theme import apply_canvas_palette
from avialsync.ui.stimulus_grid_rows import GridRowsPanel
from avialsync.ui.tables import ThemedTable
from avialsync.ui.theme import stimulus_preview_colors

_MAX_DISPLAYED_EVENTS = 500


@dataclass(frozen=True)
class StimulusChannelOption:
    """A visible channel and the worker-safe reference that reads it."""

    label: str
    reference: ReaderReference
    reader: MappedChannelReader
    #: The sensor group (data source) this channel belongs to, for the rows list.
    group: str = ""


@dataclass(frozen=True)
class StimulusEventSourceOption:
    """Discrete session event times on the master clock (TTL, trials, log, flags)."""

    label: str
    times: tuple[float, ...]
    default_after: float | None = None
    is_annotation: bool = False


class StimulusGridDialog(QDialog):
    """Inspect a sensor or event timeline and choose event-aligned video windows."""

    scan_requested = Signal(object)
    preview_requested = Signal(object)

    def __init__(
        self,
        channels: list[StimulusChannelOption],
        parent: QWidget | None = None,
        rows: GridRowsPanel | None = None,
        *,
        event_sources: Sequence[StimulusEventSourceOption] = (),
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(tr("Export Stimulus Grid"))
        self.setMinimumSize(1100 if rows is not None else 820, 640)
        self._channels = list(channels)
        self._event_sources = tuple(event_sources)
        self._events: np.ndarray = np.empty(0, dtype=np.float64)
        self._selected_indices: set[int] = set()
        self._scan_worker: StimulusEventScanWorker | None = None
        self._timeline_worker: StimulusTimelineWorker | None = None
        self._updating_events = False
        self._preview: (
            tuple[tuple[float, float], np.ndarray, np.ndarray, np.ndarray, np.ndarray] | None
        ) = None

        outer = QHBoxLayout(self)
        layout = QVBoxLayout()
        outer.addLayout(layout, 3)
        #: Which cameras, imaging and sensor groups the movie carries.
        self.rows_panel = rows
        if rows is not None:
            rows.setParent(self)
            outer.addWidget(rows, 2)
        intro = QLabel(
            tr(
                "Choose a sensor/TTL channel or session event source, review the events, "
                "then export selected windows as an aligned comparison grid or per-event clips."
            )
        )
        intro.setWordWrap(True)
        layout.addWidget(intro)

        scan_form = QFormLayout()
        self.channel_combo = QComboBox(self)
        self.channel_combo.setAccessibleName(tr("Stimulus trigger source"))
        self.channel_combo.setAccessibleDescription(
            tr("Choose a sensor/TTL channel or a session event source to locate stimuli")
        )
        for channel in self._channels:
            self.channel_combo.addItem(channel.label)
        for event_src in self._event_sources:
            self.channel_combo.addItem(event_src.label)
        self.polarity_combo = QComboBox(self)
        self.polarity_combo.setAccessibleName(tr("Trigger edge polarity"))
        self.polarity_combo.setAccessibleDescription(
            tr("Detect upward rising crossings or active-low downward falling crossings")
        )
        self.polarity_combo.addItem(tr("Rising edge"), False)
        self.polarity_combo.addItem(tr("Falling edge (active-low TTL)"), True)
        self.threshold_spin = QDoubleSpinBox(self)
        self.threshold_spin.setRange(-1_000_000_000, 1_000_000_000)
        self.threshold_spin.setDecimals(3)
        self.threshold_spin.setSingleStep(0.1)
        self.threshold_spin.setValue(0.5)
        self.threshold_spin.setKeyboardTracking(False)
        self.threshold_spin.setAccessibleName(tr("Trigger threshold"))
        self.threshold_spin.setAccessibleDescription(
            tr("An event starts when the sensor signal crosses this threshold")
        )
        self.min_interval_spin = QDoubleSpinBox(self)
        self.min_interval_spin.setRange(0, 600)
        self.min_interval_spin.setDecimals(3)
        self.min_interval_spin.setSingleStep(0.01)
        self.min_interval_spin.setValue(0.05)
        self.min_interval_spin.setSuffix(tr(" s"))
        self.min_interval_spin.setKeyboardTracking(False)
        self.min_interval_spin.setAccessibleName(tr("Minimum event spacing"))
        self.min_interval_spin.setAccessibleDescription(
            tr("Ignore repeated trigger edges closer together than this interval")
        )
        scan_controls = QHBoxLayout()
        self.scan_button = QPushButton(tr("Scan events"), self)
        self.scan_button.setAccessibleName(tr("Scan for stimulus events"))
        self.scan_button.clicked.connect(self._scan)
        self.cancel_scan_button = QPushButton(tr("Cancel scan"), self)
        self.cancel_scan_button.setAccessibleName(tr("Cancel stimulus event scan"))
        self.cancel_scan_button.setVisible(False)
        self.cancel_scan_button.clicked.connect(self._cancel_scan)
        scan_controls.addWidget(self.scan_button)
        scan_controls.addWidget(self.cancel_scan_button)
        scan_form.addRow(tr("Trigger source"), self.channel_combo)
        scan_form.addRow(tr("Edge polarity"), self.polarity_combo)
        scan_form.addRow(tr("Threshold"), self.threshold_spin)
        scan_form.addRow(tr("Minimum spacing"), self.min_interval_spin)
        scan_form.addRow(tr("Detection"), scan_controls)
        layout.addLayout(scan_form)

        self.timeline = pg.PlotWidget(self)
        self.timeline.setAccessibleName(tr("Stimulus sensor timeline"))
        self.timeline.setAccessibleDescription(
            tr("Decimated sensor trace with detected event locations")
        )
        self.timeline.setMinimumHeight(170)
        self.timeline.setLabel("bottom", tr("Master time"), units="s")
        self.timeline.setLabel("left", tr("Sensor value"))
        apply_canvas_palette(self.timeline, self.palette())
        layout.addWidget(self.timeline)

        self.event_table = ThemedTable(0, 2, self)
        self.event_table.setHorizontalHeaderLabels([tr("Use"), tr("Event time (s)")])
        self.event_table.horizontalHeader().setStretchLastSection(True)
        self.event_table.verticalHeader().hide()
        self.event_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.event_table.setAccessibleName(tr("Detected stimulus events"))
        self.event_table.setAccessibleDescription(
            tr("Select up to {count} events to compare").format(count=MAX_GRID_EVENTS)
        )
        layout.addWidget(self.event_table, 1)

        event_batch_row = QHBoxLayout()
        self.select_all_events_button = QPushButton(tr("Select All"), self)
        self.select_all_events_button.setAccessibleName(tr("Select all events up to limit"))
        self.select_all_events_button.clicked.connect(self.select_all_events)
        self.clear_all_events_button = QPushButton(tr("Clear All"), self)
        self.clear_all_events_button.setAccessibleName(tr("Clear all selected events"))
        self.clear_all_events_button.clicked.connect(self.clear_selected_events)
        event_batch_row.addWidget(self.select_all_events_button)
        event_batch_row.addWidget(self.clear_all_events_button)
        event_batch_row.addStretch(1)
        layout.addLayout(event_batch_row)

        self.event_details = QLabel(tr("Scan the channel to see the first event and its window."))
        self.event_details.setWordWrap(True)
        self.event_details.setAccessibleName(tr("First selected event details"))
        layout.addWidget(self.event_details)
        self.scan_status = QLabel("")
        self.scan_status.setWordWrap(True)
        layout.addWidget(self.scan_status)

        window_form = QFormLayout()
        self.export_mode_combo = QComboBox(self)
        self.export_mode_combo.setAccessibleName(tr("Export format"))
        self.export_mode_combo.setAccessibleDescription(
            tr(
                "Export one synchronized multi-event grid video, individual trimmed clips, "
                "or aligned frame images per event"
            )
        )
        self.export_mode_combo.addItem(tr("Comparison grid (.mp4)"), "grid")
        self.export_mode_combo.addItem(tr("Trimmed clips per event (folder)"), "clips")
        self.export_mode_combo.addItem(tr("Annotated frame images (.png folder)"), "frames")
        self.before_spin = self._seconds_spin(0, 600, 0.5, tr("Time before stimulus"))
        self.after_spin = self._seconds_spin(0.001, 600, 1.5, tr("Time after stimulus"))
        self.fps_spin = QSpinBox(self)
        self.fps_spin.setRange(1, 120)
        self.fps_spin.setValue(10)
        self.fps_spin.setSuffix(tr(" fps"))
        self.fps_spin.setAccessibleName(tr("Output frame rate"))
        self.fps_spin.setAccessibleDescription(
            tr("Maximum output frame rate; each camera is sampled at every output timestamp")
        )
        self.speed_combo = QComboBox(self)
        self.speed_combo.setAccessibleName(tr("Export playback speed"))
        self.speed_combo.setAccessibleDescription(
            tr("Select a playback speed preset or choose Custom to enter a precise speed")
        )
        for rate in PLAYBACK_RATE_STEPS:
            self.speed_combo.addItem(rate_label(rate), rate)
        self.speed_combo.addItem(tr("Custom…"), None)
        self.speed_combo.setCurrentIndex(PLAYBACK_RATE_STEPS.index(1.0))
        self.output_detail_combo = QComboBox(self)
        self.output_detail_combo.setAccessibleName(tr("Output detail"))
        self.output_detail_combo.setAccessibleDescription(
            tr("Choose the standard compact grid or a higher-detail UHD 4K grid")
        )
        self.output_detail_combo.addItem(tr("Standard"), False)
        self.output_detail_combo.addItem(tr("High detail (UHD 4K)"), True)
        self.custom_speed_spin = QDoubleSpinBox(self)
        self.custom_speed_spin.setRange(0.01, 10.0)
        self.custom_speed_spin.setDecimals(6)
        self.custom_speed_spin.setSingleStep(0.01)
        self.custom_speed_spin.setValue(1.0)
        self.custom_speed_spin.setSuffix(tr("x"))
        self.custom_speed_spin.setKeyboardTracking(False)
        self.custom_speed_spin.setAccessibleName(tr("Custom export playback speed"))
        self.custom_speed_spin.setAccessibleDescription(
            tr("Source seconds played per output second, from 0.01 to 10")
        )
        self.custom_speed_spin.hide()
        speed_controls = QWidget(self)
        speed_layout = QHBoxLayout(speed_controls)
        speed_layout.setContentsMargins(0, 0, 0, 0)
        speed_layout.addWidget(self.speed_combo)
        speed_layout.addWidget(self.custom_speed_spin)
        window_form.addRow(tr("Export format"), self.export_mode_combo)
        window_form.addRow(tr("Before"), self.before_spin)
        window_form.addRow(tr("After"), self.after_spin)
        window_form.addRow(tr("Output frame rate"), self.fps_spin)
        window_form.addRow(tr("Playback speed"), speed_controls)
        window_form.addRow(tr("Output detail"), self.output_detail_combo)
        layout.addLayout(window_form)

        self.buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel,
            parent=self,
        )
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setText(tr("Continue to export"))
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(False)
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        layout.addWidget(self.buttons)

        self.channel_combo.currentIndexChanged.connect(self._channel_changed)
        self.polarity_combo.currentIndexChanged.connect(self._polarity_changed)
        self.threshold_spin.valueChanged.connect(self._detection_settings_changed)
        self.min_interval_spin.valueChanged.connect(self._detection_settings_changed)
        self.export_mode_combo.currentIndexChanged.connect(self._export_mode_changed)
        self.before_spin.valueChanged.connect(self._window_changed)
        self.after_spin.valueChanged.connect(self._window_changed)
        self.speed_combo.currentIndexChanged.connect(self._speed_changed)
        self.custom_speed_spin.valueChanged.connect(self._window_changed)
        self.event_table.itemChanged.connect(self._event_selection_changed)
        self.output_detail_combo.currentIndexChanged.connect(lambda _index: self._refresh_rows())
        if rows is not None:
            rows.changed.connect(self._refresh_rows)
            if self._channels:
                rows.check_group(self._channels[0].group)
        self._apply_source_mode()
        self._refresh_rows()
        self._refresh_timeline()

    def request_preview(self) -> None:
        """Ask the registered job owner for a cached overview of this channel."""
        if self._timeline_worker is not None:
            self._timeline_worker.cancel()
            self._timeline_worker = None
        channel = self.channel_option()
        if channel is not None:
            index = self.channel_combo.currentIndex()
            worker = StimulusTimelineWorker(index, channel.reference)
            self._timeline_worker = worker
            self.preview_requested.emit(worker)

    @Slot(int, object)
    def set_preview(self, index: int, result: object) -> None:
        """Render only the overview for the channel still selected."""
        if index != self.channel_combo.currentIndex():
            return
        self._preview = cast(
            "tuple[tuple[float, float], np.ndarray, np.ndarray, np.ndarray, np.ndarray] | None",
            result,
        )
        self._refresh_timeline()

    @Slot(int, str)
    def set_preview_error(self, index: int, _message: str) -> None:
        """Keep the dialog usable when its optional overview is unavailable."""
        if index == self.channel_combo.currentIndex():
            self._preview = None
            self._refresh_timeline()

    def _seconds_spin(
        self, minimum: float, maximum: float, value: float, accessible_name: str
    ) -> QDoubleSpinBox:
        spin = QDoubleSpinBox(self)
        spin.setRange(minimum, maximum)
        spin.setDecimals(3)
        spin.setSingleStep(0.1)
        spin.setValue(value)
        spin.setSuffix(tr(" s"))
        spin.setKeyboardTracking(False)
        spin.setAccessibleName(accessible_name)
        return spin

    def channel_option(self) -> StimulusChannelOption | None:
        """Return the selected sensor channel, or None when a session event source is active."""
        index = self.channel_combo.currentIndex()
        if 0 <= index < len(self._channels):
            return self._channels[index]
        return None

    def event_source_option(self) -> StimulusEventSourceOption | None:
        """Return the selected session event source, or None when a sensor channel is active."""
        offset = self.channel_combo.currentIndex() - len(self._channels)
        if 0 <= offset < len(self._event_sources):
            return self._event_sources[offset]
        return None

    def falling_edge(self) -> bool:
        """Whether sensor threshold scanning detects downward (active-low TTL) crossings."""
        return bool(self.polarity_combo.currentData())

    def export_mode(self) -> str:
        """Return ``'grid'``, ``'clips'``, or ``'frames'``."""
        return str(self.export_mode_combo.currentData() or "grid")

    def select_annotation_source(self) -> bool:
        """Pre-select the first annotation/flag event source and adopt its segment duration."""
        self.setWindowTitle(tr("Export Annotation Grid"))
        for idx, src in enumerate(self._event_sources):
            if src.is_annotation:
                combo_idx = len(self._channels) + idx
                if self.channel_combo.currentIndex() != combo_idx:
                    self.channel_combo.setCurrentIndex(combo_idx)
                else:
                    self._apply_source_mode()
                if src.default_after is not None and src.default_after > 0:
                    self.after_spin.setValue(min(600.0, max(0.05, round(src.default_after, 3))))
                return True
        return False

    def _max_selectable_events(self) -> int:
        return (
            _MAX_DISPLAYED_EVENTS if self.export_mode() in ("clips", "frames") else MAX_GRID_EVENTS
        )

    def selected_events(self) -> tuple[float, ...]:
        """Return checked event times in chronological order."""
        if not self._selected_indices or len(self._events) == 0:
            return ()
        return tuple(
            float(self._events[index])
            for index in sorted(self._selected_indices)
            if 0 <= index < len(self._events)
        )

    def playback_speed(self) -> float:
        """Return the selected source-time multiplier for the encoded movie."""
        preset = self.speed_combo.currentData()
        return self.custom_speed_spin.value() if preset is None else float(preset)

    def high_detail(self) -> bool:
        """Whether the export should use the larger UHD output bounds."""
        return bool(self.output_detail_combo.currentData())

    @Slot()
    def _scan(self) -> None:
        event_src = self.event_source_option()
        if event_src is not None:
            self.set_events(event_src.times)
            return
        channel = self.channel_option()
        if channel is None:
            return
        self._clear_events()
        worker = StimulusEventScanWorker(
            channel.reference,
            self.threshold_spin.value(),
            self.min_interval_spin.value(),
            falling_edge=self.falling_edge(),
        )
        self._scan_worker = worker
        self._set_scanning(True)
        self.scan_status.setText(tr("Scanning the selected channel…"))
        self.scan_requested.emit(worker)

    @Slot()
    def _cancel_scan(self) -> None:
        if self._scan_worker is not None:
            self._scan_worker.cancel()
            self.scan_status.setText(tr("Cancelling event scan…"))

    @Slot(object)
    def set_events(self, value: object) -> None:
        """Display completed event times and select the first event by default."""
        if not isinstance(value, (tuple, list, np.ndarray)):
            self.set_scan_error("")
            return
        self._events = np.asarray(value, dtype=np.float64)
        total = int(len(self._events))
        limit = self._max_selectable_events()
        self._selected_indices = set(range(min(total, limit)))
        displayed = min(total, _MAX_DISPLAYED_EVENTS)
        self._updating_events = True
        self.event_table.setUpdatesEnabled(False)
        try:
            self.event_table.setRowCount(displayed)
            for row in range(displayed):
                event_time = float(self._events[row])
                use = QTableWidgetItem()
                use.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsUserCheckable)
                use.setCheckState(
                    Qt.CheckState.Checked
                    if row in self._selected_indices
                    else Qt.CheckState.Unchecked
                )
                time_item = QTableWidgetItem(f"{event_time:.3f}")
                time_item.setData(Qt.ItemDataRole.UserRole, event_time)
                time_item.setFlags(time_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                self.event_table.setItem(row, 0, use)
                self.event_table.setItem(row, 1, time_item)
        finally:
            self.event_table.setUpdatesEnabled(True)
            self._updating_events = False
        self._scan_worker = None
        self._set_scanning(False)
        if total > _MAX_DISPLAYED_EVENTS:
            self.scan_status.setText(
                tr("Found {count} events (showing first {shown}). Select up to {limit}.").format(
                    count=total, shown=displayed, limit=limit
                )
            )
        elif total > 0:
            self.scan_status.setText(
                tr("Found {count} events. Select up to {limit}.").format(count=total, limit=limit)
            )
        else:
            self.scan_status.setText(tr("No events found at these detection settings."))
        self._event_selection_changed()

    @Slot(str)
    def set_scan_error(self, _message: str) -> None:
        """Show a plain-language scan failure without exposing worker details."""
        self._scan_worker = None
        self._set_scanning(False)
        self.scan_status.setText(
            tr("The channel could not be scanned. Check the source and retry.")
        )

    @Slot()
    def set_scan_cancelled(self) -> None:
        self._scan_worker = None
        self._set_scanning(False)
        self.scan_status.setText(tr("Event scan cancelled."))

    def _set_scanning(self, scanning: bool) -> None:
        sensor_active = self.channel_option() is not None
        self.scan_button.setEnabled(not scanning and sensor_active)
        self.cancel_scan_button.setVisible(scanning)
        self.channel_combo.setEnabled(not scanning)
        self.polarity_combo.setEnabled(not scanning and sensor_active)
        self.threshold_spin.setEnabled(not scanning and sensor_active)
        self.min_interval_spin.setEnabled(not scanning and sensor_active)

    def _apply_source_mode(self) -> None:
        event_src = self.event_source_option()
        self._set_scanning(False)
        if event_src is not None:
            if event_src.default_after is not None and event_src.default_after > 0:
                self.after_spin.setValue(min(600.0, max(0.05, round(event_src.default_after, 3))))
            self.set_events(event_src.times)

    def _clear_events(self) -> None:
        self._events = np.empty(0, dtype=np.float64)
        self._selected_indices.clear()
        self._updating_events = True
        self.event_table.setUpdatesEnabled(False)
        try:
            self.event_table.setRowCount(0)
        finally:
            self.event_table.setUpdatesEnabled(True)
            self._updating_events = False
        self.scan_status.setText("")
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(False)
        self.event_details.setText(tr("Scan the channel to see the first event and its window."))
        self._refresh_timeline()

    @Slot()
    def select_all_events(self) -> None:
        """Tick displayed events up to the current export mode's event limit."""
        limit = self._max_selectable_events()
        count = min(self.event_table.rowCount(), limit)
        self._selected_indices = set(range(count))
        self._updating_events = True
        try:
            for row in range(self.event_table.rowCount()):
                item = self.event_table.item(row, 0)
                if item is not None:
                    item.setCheckState(
                        Qt.CheckState.Checked
                        if row in self._selected_indices
                        else Qt.CheckState.Unchecked
                    )
        finally:
            self._updating_events = False
        self._event_selection_changed()

    @Slot()
    def clear_selected_events(self) -> None:
        """Untick every displayed event row."""
        self._selected_indices.clear()
        self._updating_events = True
        try:
            for row in range(self.event_table.rowCount()):
                item = self.event_table.item(row, 0)
                if item is not None:
                    item.setCheckState(Qt.CheckState.Unchecked)
        finally:
            self._updating_events = False
        self._event_selection_changed()

    @Slot(int)
    def _channel_changed(self, index: int) -> None:
        self._clear_events()
        self._preview = None
        if self.rows_panel is not None and 0 <= index < len(self._channels):
            self.rows_panel.check_group(self._channels[index].group)
        self._apply_source_mode()
        self.request_preview()

    @Slot(int)
    def _polarity_changed(self, _index: int) -> None:
        self._clear_events()

    @Slot(int)
    def _export_mode_changed(self, _index: int) -> None:
        mode = self.export_mode()
        grid_mode = mode == "grid"
        frames_mode = mode == "frames"
        self.fps_spin.setEnabled(grid_mode)
        self.speed_combo.setEnabled(grid_mode)
        self.custom_speed_spin.setEnabled(grid_mode)
        self.output_detail_combo.setEnabled(grid_mode or frames_mode)
        self.before_spin.setEnabled(not frames_mode)
        self.after_spin.setEnabled(not frames_mode)
        if self.rows_panel is not None:
            self.rows_panel.set_bands_enabled(grid_mode)
        limit = self._max_selectable_events()
        self.event_table.setAccessibleDescription(
            tr("Select up to {count} events to export").format(count=limit)
        )
        if grid_mode and len(self._selected_indices) > MAX_GRID_EVENTS:
            keep = set(sorted(self._selected_indices)[:MAX_GRID_EVENTS])
            self._selected_indices = keep
            self._updating_events = True
            try:
                for row in range(self.event_table.rowCount()):
                    item = self.event_table.item(row, 0)
                    if item is not None:
                        item.setCheckState(
                            Qt.CheckState.Checked if row in keep else Qt.CheckState.Unchecked
                        )
            finally:
                self._updating_events = False
        selected = self.selected_events()
        self._update_event_details(selected)
        self._refresh_rows()

    def _refresh_rows(self) -> None:
        """Re-estimate row sizes; Continue needs events and valid output rows."""
        selected = self.selected_events()
        fits = True
        if self.rows_panel is not None:
            mode = self.export_mode()
            if mode == "clips":
                has_cam = bool(self.rows_panel.camera_keys())
                if not has_cam:
                    self.rows_panel.estimate.setText(
                        tr("Tick at least one camera row to export per-event video clips.")
                    )
                else:
                    self.rows_panel.estimate.setText(
                        tr("Trimming {count} event window(s) per ticked camera.").format(
                            count=len(selected)
                        )
                    )
                fits = has_cam
            elif mode == "frames":
                has_pic = bool(self.rows_panel.picture_rows())
                if not has_pic:
                    self.rows_panel.estimate.setText(
                        tr("Tick at least one camera or imaging row to export frame images.")
                    )
                else:
                    self.rows_panel.estimate.setText(
                        tr("Exporting {count} aligned frame image(s) (.png).").format(
                            count=len(selected)
                        )
                    )
                fits = has_pic
            else:
                fits = self.rows_panel.update_estimate(len(selected), self.high_detail())
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(bool(selected) and fits)

    @Slot(float)
    def _detection_settings_changed(self, _value: float) -> None:
        self._clear_events()

    @Slot(float)
    def _window_changed(self, _value: float) -> None:
        self._update_event_details(self.selected_events())

    @Slot(int)
    def _speed_changed(self, _index: int) -> None:
        preset = self.speed_combo.currentData()
        if preset is not None:
            self.custom_speed_spin.setValue(float(preset))
        self.custom_speed_spin.setVisible(preset is None)
        self._update_event_details(self.selected_events())

    @Slot()
    def _event_selection_changed(self, _item: QTableWidgetItem | None = None) -> None:
        if self._updating_events:
            return
        if _item is not None and _item.column() == 0:
            row = _item.row()
            limit = self._max_selectable_events()
            if _item.checkState() == Qt.CheckState.Checked:
                if row not in self._selected_indices and len(self._selected_indices) >= limit:
                    self._updating_events = True
                    try:
                        _item.setCheckState(Qt.CheckState.Unchecked)
                    finally:
                        self._updating_events = False
                    self.scan_status.setText(
                        tr("Choose no more than {count} events.").format(count=limit)
                    )
                else:
                    self._selected_indices.add(row)
            else:
                self._selected_indices.discard(row)
        selected = self.selected_events()
        self._update_event_details(selected)
        self._refresh_rows()
        self._refresh_timeline()

    def _update_event_details(self, selected: tuple[float, ...]) -> None:
        if not selected:
            self.event_details.setText(
                tr("Scan the channel to see the first event and its window.")
            )
            return
        event_time = selected[0]
        start, end = event_time - self.before_spin.value(), event_time + self.after_spin.value()
        if self.export_mode() == "frames":
            self.event_details.setText(
                tr(
                    "First selected annotation/event: {time:.3f} s "
                    "({count} frame snapshot(s) selected)."
                ).format(time=event_time, count=len(selected))
            )
            return
        if self.export_mode() == "clips":
            self.event_details.setText(
                tr(
                    "First selected event: {time:.3f} s. Clip window: {start:.3f} to {end:.3f} s "
                    "({count} event clip window(s) selected)."
                ).format(time=event_time, start=start, end=end, count=len(selected))
            )
            return
        speed = self.playback_speed()
        output_duration = (self.before_spin.value() + self.after_spin.value()) / speed
        self.event_details.setText(
            tr(
                "First selected event: {time:.3f} s. Export window: {start:.3f} to {end:.3f} s. "
                "Video length: {duration:.2f} s at {speed:g}x."
            ).format(time=event_time, start=start, end=end, duration=output_duration, speed=speed)
        )

    def _refresh_timeline(self) -> None:
        self.timeline.clear()
        apply_canvas_palette(self.timeline, self.palette())
        low_c, high_c, thresh_c, sel_c = stimulus_preview_colors(self.palette())
        channel = self.channel_option()
        if channel is None:
            selected = self.selected_events()
            selected_set = set(selected)
            if len(self._events) > 0:
                lo, hi = float(np.min(self._events)), float(np.max(self._events))
                span = max(1.0, hi - lo)
                self.timeline.setXRange(lo - 0.05 * span, hi + 0.05 * span, padding=0.0)
                for ev in self._events[:_MAX_DISPLAYED_EVENTS]:
                    ev_val = float(ev)
                    is_selected = ev_val in selected_set
                    is_first = bool(selected) and abs(ev_val - selected[0]) < 1e-9
                    width = 2.5 if is_first else (1.6 if is_selected else 1.0)
                    style = Qt.PenStyle.SolidLine if is_selected else Qt.PenStyle.DotLine
                    colour = sel_c if is_selected else high_c
                    self.timeline.addItem(
                        pg.InfiniteLine(
                            pos=ev_val,
                            angle=90,
                            pen=pg.mkPen(colour, width=width, style=style),
                        )
                    )
            return
        reader = channel.reader
        preview_times: np.ndarray | None = None
        mid_values: np.ndarray | None = None
        preview_bounds: tuple[float, float] | None = None
        if self._preview is not None:
            bounds, times, low, high, gaps = self._preview
            preview_bounds = bounds
            preview_times = np.asarray(times, dtype=np.float64)
            low_values = np.asarray(low, dtype=np.float64).copy()
            high_values = np.asarray(high, dtype=np.float64).copy()
            gap_mask = np.asarray(gaps, dtype=bool)
            low_values[gap_mask] = np.nan
            high_values[gap_mask] = np.nan
            mid_values = 0.5 * (low_values + high_values)
            self.timeline.plot(preview_times, low_values, pen=pg.mkPen(low_c, width=1))
            self.timeline.plot(preview_times, high_values, pen=pg.mkPen(high_c, width=1))
            self.timeline.setXRange(bounds[0], bounds[1], padding=0.01)
        threshold = pg.InfiniteLine(
            pos=self.threshold_spin.value(),
            angle=0,
            pen=pg.mkPen(thresh_c, width=1.2, style=Qt.PenStyle.DashLine),
        )
        self.timeline.addItem(threshold)
        selected = self.selected_events()
        if selected:
            if (
                preview_times is not None
                and mid_values is not None
                and preview_bounds is not None
                and len(preview_times) > 0
            ):
                sel_arr = np.asarray(selected, dtype=np.float64)
                in_bounds = (sel_arr >= preview_bounds[0]) & (sel_arr <= preview_bounds[1])
                interp_y = np.interp(sel_arr, preview_times, mid_values)
                valid = in_bounds & np.isfinite(interp_y)
                available = list(
                    zip(sel_arr[valid].tolist(), interp_y[valid].tolist(), strict=True)
                )
            else:
                samples = [(time, reader.available_sample_at(time)) for time in selected]
                available = [(time, sample[1]) for time, sample in samples if sample is not None]
            if available:
                markers = pg.ScatterPlotItem(
                    x=[time for time, _value in available],
                    y=[value for _time, value in available],
                    symbol="t1",
                    size=10,
                    pen=None,
                    brush=sel_c,
                )
                self.timeline.addItem(markers)
            self.timeline.addItem(
                pg.InfiniteLine(
                    pos=selected[0],
                    angle=90,
                    pen=pg.mkPen(sel_c, width=2.5, style=Qt.PenStyle.SolidLine),
                )
            )

    def _cancel_workers(self) -> None:
        if self._scan_worker is not None:
            self._scan_worker.cancel()
            self._scan_worker = None
        if self._timeline_worker is not None:
            self._timeline_worker.cancel()
            self._timeline_worker = None

    def changeEvent(self, event: QEvent) -> None:
        super().changeEvent(event)
        if event.type() in (QEvent.Type.PaletteChange, QEvent.Type.ApplicationPaletteChange):
            if hasattr(self, "timeline"):
                self._refresh_timeline()

    def closeEvent(self, event: QCloseEvent) -> None:
        self._cancel_workers()
        super().closeEvent(event)

    def done(self, result: int) -> None:
        self._cancel_workers()
        super().done(result)
