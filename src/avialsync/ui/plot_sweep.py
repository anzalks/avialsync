"""Shared fixed-window sweep state and controls for time-series plots."""

from __future__ import annotations

import math
from dataclasses import dataclass
from enum import StrEnum
from typing import Any
from weakref import ReferenceType, ref

import pyqtgraph as pg
from PySide6.QtCore import QRectF, Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QDoubleSpinBox,
    QHBoxLayout,
    QLabel,
    QSlider,
    QWidget,
)

from avialsync.ui.design_tokens import spacing
from avialsync.ui.i18n import tr


class PlotPresentation(StrEnum):
    """The plot presentation selected from one authoritative master clock."""

    #: Automatic while paused or scrubbing: show the complete page.
    REVIEW = "review"
    #: The only selectable live presentation: reveal up to the sweep edge, then
    #: clear and restart at the page boundary.  A "Sweep" mode that instead kept
    #: the previous page underneath was removed.
    SCOPE = "scope"


class SweepCurveItem(pg.PlotCurveItem):
    """Curve whose already-decimated data may be revealed by a moving sweep edge."""

    def __init__(self, **kwargs: object) -> None:
        super().__init__(**kwargs)
        self._sweep_position = 0.0
        self._reveal_enabled = True
        self._pending_xy: tuple[Any, Any] | None = None

    def setData(self, *args: Any, **kwargs: Any) -> None:  # noqa: N802
        """Clear any deferred off-screen payload when installing curve data directly."""
        self._pending_xy = None
        super().setData(*args, **kwargs)

    def set_deferred_data(self, x: Any, y: Any) -> None:
        """Stage ``(x, y)`` without building a ``QPainterPath`` while culled off-screen."""
        self._pending_xy = (x, y)

    def flush_deferred_data(self) -> bool:
        """Materialize staged off-screen curve data into PyQtGraph's path item."""
        if self._pending_xy is None:
            return False
        x, y = self._pending_xy
        self._pending_xy = None
        super().setData(x, y)
        return True

    def getData(self) -> Any:  # noqa: N802
        """Return staged ``(x, y)`` immediately even before the curve is unculled."""
        if self._pending_xy is not None:
            return self._pending_xy
        return super().getData()

    def set_sweep_position(self, position: float) -> None:
        """Move the paint clip without rebuilding or re-querying curve data."""
        if math.isclose(position, self._sweep_position, abs_tol=1e-12):
            return
        self._sweep_position = position
        self.update()

    def set_reveal_enabled(self, enabled: bool) -> None:
        """Choose clipped live playback or a complete Review page."""
        if enabled == self._reveal_enabled:
            return
        self._reveal_enabled = enabled
        self.update()

    def paint(self, painter: Any, option: Any, widget: Any = None) -> None:
        """Paint only data at or left of the sweep edge."""
        self.flush_deferred_data()
        if not self._reveal_enabled:
            super().paint(painter, option, widget)
            return
        bounds = self.boundingRect()
        clip_width = max(0.0, self._sweep_position - bounds.left())
        if clip_width <= 0.0:
            return
        if self._sweep_position >= bounds.right():
            super().paint(painter, option, widget)
            return
        painter.save()
        try:
            painter.setClipRect(
                QRectF(bounds.left(), bounds.top(), clip_width, bounds.height()),
                Qt.ClipOperation.IntersectClip,
            )
            super().paint(painter, option, widget)
        finally:
            painter.restore()


@dataclass(frozen=True)
class SweepPosition:
    """Display position derived from one authoritative master-clock value."""

    start: float
    phase: float
    changed: bool


class SweepWindowControl(QWidget):
    """One continuous shared duration control and deterministic page calculator."""

    window_changed = Signal(float)

    _SLIDER_STEPS = 2000
    _MIN_WINDOW_SECONDS = 0.001
    _DEFAULT_WINDOW_SECONDS = 10.0
    _DRAG_REFRESH_MS = 33
    _UNITS = (("ms", 0.001), ("s", 1.0), ("min", 60.0), ("h", 3600.0))

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        # A strong child → parent reference would make a Python/Qt ownership
        # cycle. A standalone PlotPane can then be collected after its C++
        # children, faulting in shiboken during later, unrelated work.
        self._focus_target: ReferenceType[QWidget] | None = ref(parent) if parent else None
        self._bounds = (0.0, 0.0)
        self._window_seconds = self._DEFAULT_WINDOW_SECONDS
        self._last_master_t = 0.0
        self._sweep_start: float | None = None
        self._manual_start: float | None = None
        self._center_playhead = False
        self._pending_window_seconds: float | None = None
        self._slider_drag_active = False

        layout = QHBoxLayout(self)
        layout.setContentsMargins(spacing("s"), 0, spacing("s"), 0)
        layout.setSpacing(spacing("s"))
        layout.addWidget(QLabel(tr("Time span"), self))

        self.span_field = QWidget(self)
        field_layout = QHBoxLayout(self.span_field)
        field_layout.setContentsMargins(0, 0, 0, 0)
        field_layout.setSpacing(0)

        self.limit_spin = QDoubleSpinBox(self)
        self.limit_spin.setDecimals(3)
        self.limit_spin.setRange(0.001, 999_999.0)
        self.limit_spin.setSingleStep(1.0)
        self.limit_spin.setKeyboardTracking(False)
        self.limit_spin.setAccessibleName(tr("Shared plot time span"))
        self.limit_spin.setToolTip(tr("Time span shared by every visible plot"))
        self.limit_spin.setValue(self._DEFAULT_WINDOW_SECONDS)
        self.limit_spin.valueChanged.connect(self._on_limit_value_changed)
        self.limit_spin.editingFinished.connect(self._release_editor_focus)
        field_layout.addWidget(self.limit_spin)

        self.unit_combo = QComboBox(self)
        for label, seconds in self._UNITS:
            self.unit_combo.addItem(label, seconds)
        self.unit_combo.setCurrentText("s")
        self.unit_combo.setAccessibleName(tr("Shared plot time span unit"))
        self.unit_combo.setToolTip(
            tr("Choose the adjustment unit without changing the current duration")
        )
        self.unit_combo.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.unit_combo.currentIndexChanged.connect(self._on_unit_changed)
        self.unit_combo.activated.connect(self._release_editor_focus)
        field_layout.addWidget(self.unit_combo)
        layout.addWidget(self.span_field)

        self.slider = QSlider(Qt.Orientation.Horizontal, self)
        self.slider.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.slider.setRange(1, self._SLIDER_STEPS)
        self.slider.setMinimumWidth(84)
        self.slider.setAccessibleName(tr("Shared plot window slider"))
        self.slider.setToolTip(tr("Continuously adjust the time span shared by every visible plot"))
        self.slider.sliderPressed.connect(self._on_slider_pressed)
        self.slider.sliderReleased.connect(self._on_slider_released)
        self.slider.valueChanged.connect(self._on_slider_changed)
        layout.addWidget(self.slider, 1)
        self.value_label = QLabel(self._format_window(self._window_seconds), self)
        self.value_label.setMinimumWidth(72)
        self.value_label.setAlignment(Qt.AlignmentFlag.AlignRight)
        # The spin box and unit selector are the displayed value. Keep this
        # derived label as a compatibility readout for existing callers.
        self.value_label.hide()
        self.slider.setEnabled(False)

        self._drag_timer = QTimer(self)
        self._drag_timer.setSingleShot(True)
        self._drag_timer.setInterval(self._DRAG_REFRESH_MS)
        self._drag_timer.timeout.connect(self._commit_pending_window)

    @property
    def window_duration(self) -> float:
        """Return the shared sweep duration in seconds."""
        return self._window_seconds

    @property
    def sweep_start(self) -> float | None:
        """Return the absolute master time at the current sweep's left edge."""
        return self._sweep_start

    @property
    def last_master_time(self) -> float:
        """Return the latest master-clock value supplied by the player."""
        return self._last_master_t

    @property
    def center_playhead(self) -> bool:
        """Return True when the window follows the playhead centered continuously."""
        return self._center_playhead

    def set_center_playhead(self, enabled: bool) -> None:
        """Enable or disable continuous playhead-centered windowing."""
        flag = bool(enabled)
        if self._center_playhead == flag:
            return
        self._center_playhead = flag
        if flag:
            self._manual_start = None
        self._sweep_start = None

    def set_bounds(self, t0: float, t1: float) -> None:
        """Set master bounds and anchor all future sweeps to their start."""
        if t1 < t0:
            raise ValueError("Plot timeline bounds require t1 >= t0")
        self._pending_window_seconds = None
        self._drag_timer.stop()
        first_bounds = self._timeline_duration() <= 0
        self._bounds = (t0, t1)
        total = self._timeline_duration()
        if first_bounds and total > 0:
            self._window_seconds = min(max(self._window_seconds, self._minimum_window()), total)
            self._last_master_t = t0
        elif total > 0:
            self._window_seconds = min(self._window_seconds, total)
        self._sweep_start = None
        self._manual_start = None
        self._sync_widgets()
        self.window_changed.emit(self._window_seconds)

    def set_window_duration(self, seconds: float) -> None:
        """Set and emit a duration clamped to the current master bounds."""
        if not math.isfinite(seconds):
            raise ValueError("Plot window duration must be finite")
        self._pending_window_seconds = None
        self._drag_timer.stop()
        self._commit_window(seconds)

    def reset_window(self) -> None:
        """Expand the sweep to the complete master timeline."""
        self._manual_start = None
        total = self._timeline_duration()
        if total > 0:
            self._commit_window(total)

    def set_manual_start(self, view_start: float) -> bool:
        """Pan the shared viewport to *view_start* in view-time seconds."""
        t0, t1 = self._bounds
        duration = self._window_seconds
        clamped = min(max(view_start, t0), max(t0, t1 - duration)) if t1 > t0 else view_start
        if self._sweep_start is not None and math.isclose(clamped, self._sweep_start, abs_tol=1e-9):
            return False
        self._manual_start = clamped
        self._sweep_start = clamped
        return True

    def follow_time_if_outside(self, view_t: float) -> None:
        """Release manual pan when an explicit seek or playback leaves the panned window."""
        if self._manual_start is None:
            return
        if not (self._manual_start <= view_t <= self._manual_start + self._window_seconds):
            self._manual_start = None

    def zoom_around(self, seconds: float, anchor_view_t: float, fraction: float) -> None:
        """Zoom the shared duration while keeping *anchor_view_t* at *fraction* of the width."""
        maximum = self._maximum_window()
        duration = min(seconds, maximum) if maximum > 0 else seconds
        duration = max(self._minimum_window(), duration)
        t0, t1 = self._bounds
        frac = min(1.0, max(0.0, fraction))
        desired_start = anchor_view_t - frac * duration
        clamped_start = (
            min(max(desired_start, t0), max(t0, t1 - duration)) if t1 > t0 else desired_start
        )
        self._window_seconds = duration
        self._manual_start = clamped_start
        self._sweep_start = clamped_start
        self._sync_widgets()
        self.window_changed.emit(self._window_seconds)

    def zoom_in(self) -> None:
        """Move the continuous slider one small step inward."""
        self.slider.setValue(max(self.slider.minimum(), self.slider.value() - 50))

    def zoom_out(self) -> None:
        """Move the continuous slider one small step outward."""
        self.slider.setValue(min(self._SLIDER_STEPS, self.slider.value() + 50))

    def advance(self, master_t: float) -> SweepPosition:
        """Derive the current sweep solely from a master-clock timestamp."""
        self._last_master_t = master_t
        duration = self._window_seconds
        if duration <= 0:
            return SweepPosition(0.0, 0.0, False)

        t0, t1 = self._bounds
        bounded_t = min(max(master_t, t0), t1) if t1 > t0 else master_t
        if self._manual_start is not None:
            sweep_start = self._manual_start
            phase = bounded_t - sweep_start
        elif self._center_playhead:
            desired = bounded_t - 0.5 * duration
            sweep_start = min(max(desired, t0), max(t0, t1 - duration)) if t1 > t0 else desired
            phase = bounded_t - sweep_start
        else:
            elapsed = max(0.0, bounded_t - t0)
            sweep_start = t0 + math.floor(elapsed / duration) * duration
            phase = bounded_t - sweep_start
            if bounded_t == t1 and elapsed > 0 and math.isclose(phase, 0.0, abs_tol=1e-9):
                sweep_start -= duration
                phase = duration

        changed = self._sweep_start is None or not math.isclose(
            sweep_start, self._sweep_start, abs_tol=1e-9
        )
        self._sweep_start = sweep_start
        return SweepPosition(sweep_start, phase, changed)

    def slider_from_duration(self, seconds: float) -> int:
        """Map a duration logarithmically across the available shared range."""
        minimum = self._minimum_window()
        maximum = self._maximum_window()
        if maximum <= minimum or seconds <= minimum:
            return 1
        fraction = (math.log(seconds) - math.log(minimum)) / (math.log(maximum) - math.log(minimum))
        usable_steps = self._SLIDER_STEPS - 1
        return 1 + round(max(0.0, min(1.0, fraction)) * usable_steps)

    def _timeline_duration(self) -> float:
        return max(0.0, self._bounds[1] - self._bounds[0])

    def _minimum_window(self) -> float:
        maximum = self._maximum_window()
        return min(self._MIN_WINDOW_SECONDS, maximum) if maximum > 0 else 0.0

    def _maximum_window(self) -> float:
        total = self._timeline_duration()
        return total if total > 0 else self._window_seconds

    def _duration_from_slider(self, value: int) -> float:
        minimum = self._minimum_window()
        maximum = self._maximum_window()
        if maximum <= minimum:
            return maximum
        usable_steps = self._SLIDER_STEPS - 1
        fraction = (value - 1) / usable_steps
        return math.exp(math.log(minimum) + fraction * (math.log(maximum) - math.log(minimum)))

    def _on_slider_changed(self, value: int) -> None:
        duration = self._duration_from_slider(value)
        if duration <= 0:
            return
        self._pending_window_seconds = duration
        self.value_label.setText(self._format_window(duration))
        if self._slider_drag_active:
            if not self._drag_timer.isActive():
                self._drag_timer.start()
        else:
            self._commit_pending_window()

    def _on_slider_pressed(self) -> None:
        self._slider_drag_active = True

    def _on_slider_released(self) -> None:
        self._slider_drag_active = False
        self._drag_timer.stop()
        self._commit_pending_window()

    def _commit_pending_window(self) -> None:
        duration = self._pending_window_seconds
        self._pending_window_seconds = None
        if duration is not None:
            self._commit_window(duration)

    def _commit_window(self, seconds: float) -> None:
        maximum = self._maximum_window()
        duration = min(seconds, maximum) if maximum > 0 else seconds
        duration = max(self._minimum_window(), duration)
        changed = not math.isclose(duration, self._window_seconds, abs_tol=1e-12)
        if not changed:
            self._sync_widgets()
            return
        old_duration = self._window_seconds
        self._window_seconds = duration
        self._sweep_start = None
        if self._manual_start is not None:
            t0, t1 = self._bounds
            if t1 > t0 and duration >= (t1 - t0) - 1e-9:
                self._manual_start = None
            else:
                center = self._manual_start + 0.5 * old_duration
                desired = center - 0.5 * duration
                self._manual_start = (
                    min(max(desired, t0), max(t0, t1 - duration)) if t1 > t0 else desired
                )
        self._sync_widgets()
        self.window_changed.emit(self._window_seconds)

    def _on_limit_value_changed(self, value: float) -> None:
        self._commit_window(value * self._unit_seconds())

    def _on_unit_changed(self, _index: int) -> None:
        """Convert the displayed value while preserving the physical duration."""
        self._sync_widgets()

    def _release_editor_focus(self) -> None:
        """Return accepted editor input to the containing playback surface."""
        if (le := self.limit_spin.lineEdit()) is not None:
            le.setModified(False)
        target = self._focus_target() if self._focus_target is not None else None
        if target is not None:
            target.setFocus(Qt.FocusReason.OtherFocusReason)

    def set_focus_target(self, target: QWidget) -> None:
        """Name the playback surface that regains focus after editing."""
        self._focus_target = ref(target)

    def _unit_seconds(self) -> float:
        return float(self.unit_combo.currentData())

    def _sync_widgets(self) -> None:
        unit_seconds = self._unit_seconds()
        self.limit_spin.blockSignals(True)
        self.limit_spin.setValue(self._window_seconds / unit_seconds)
        if self.unit_combo.currentText() == "ms":
            self.limit_spin.setSingleStep(1.0)
        elif self.unit_combo.currentText() == "s":
            self.limit_spin.setSingleStep(0.1)
        elif self.unit_combo.currentText() == "min":
            self.limit_spin.setSingleStep(0.1)
        else:
            self.limit_spin.setSingleStep(0.01)
        self.limit_spin.blockSignals(False)
        self.slider.blockSignals(True)
        self.slider.setValue(self.slider_from_duration(self._window_seconds))
        self.slider.blockSignals(False)
        self.slider.setEnabled(
            self._timeline_duration() > 0 and self._maximum_window() > self._minimum_window()
        )
        self.value_label.setText(self._format_window(self._window_seconds))

    def _format_window(self, seconds: float) -> str:
        unit = self.unit_combo.currentText()
        value = seconds / self._unit_seconds()
        if unit == "ms":
            return f"{value:.1f} ms"
        return f"{value:.3f} {unit}"
