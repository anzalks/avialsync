"""The imaging pane's display controls: channels, brightness, contrast, averaging.

Every control edits an :class:`~avialsync.core.imaging_display.ImagingView` and
reports the whole new view with the *aspect* it changed, so the window can log
one undoable command per drag. Nothing here touches pixels: the reader
thread renders whatever view it is handed.

Each channel row names its colour in words beside the swatch, because colour is
never the only carrier of meaning.
"""

from __future__ import annotations

import dataclasses

from PySide6.QtCore import QEvent, Qt, Signal, Slot
from PySide6.QtGui import QColor, QIcon, QPixmap, QResizeEvent, QShowEvent
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSlider,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from avialsync.core.imaging_display import (
    CHANNEL_COLORS,
    MAX_AVERAGE,
    PERCEPTUAL_COLORMAPS,
    ChannelView,
    ImagingView,
)
from avialsync.ui.design_tokens import ControlRole, apply_role, spacing
from avialsync.ui.elided_label import ElidedLabel
from avialsync.ui.i18n import tr
from avialsync.ui.imaging_projection import (
    PROJECTION_MAX,
    PROJECTION_MEAN,
    PROJECTION_STD,
    format_effective_windows,
)

__all__ = ["ImagingControls"]

#: Slider travel either side of zero for brightness and contrast.
_STEPS = 100


def _color_names() -> dict[str, str]:
    """Colour and perceptual-LUT keys to translated names, in menu order."""
    return {
        "grey": tr("Grey"),
        "green": tr("Green"),
        "magenta": tr("Magenta"),
        "cyan": tr("Cyan"),
        "yellow": tr("Yellow"),
        "red": tr("Red"),
        "blue": tr("Blue"),
        "viridis": tr("Viridis"),
        "magma": tr("Magma"),
        "inferno": tr("Inferno"),
        "turbo": tr("Turbo"),
    }


def _swatch(color: str) -> QIcon:
    lut = PERCEPTUAL_COLORMAPS.get(color)
    if lut is not None:
        pixmap = QPixmap(12, 12)
        painter_img = pixmap.toImage()
        for x in range(12):
            r, g, b = (int(v) for v in lut[round(x * 255 / 11)])
            col = QColor(r, g, b)
            for y in range(12):
                painter_img.setPixelColor(x, y, col)
        return QIcon(QPixmap.fromImage(painter_img))
    pixmap = QPixmap(12, 12)
    pixmap.fill(QColor(*CHANNEL_COLORS[color]))
    return QIcon(pixmap)


class _ChannelRow:
    """The widgets for one channel, placed into the shared grid."""

    def __init__(self, parent: QWidget, channel: int, name: str) -> None:
        number = channel + 1
        # The tick box is the *acquired* channel -- which recorded signal is
        # drawn -- and carries the name the file gives it. The colour list
        # beside it only says what colour that signal is drawn in. Shown even
        # for a single channel, so the two are never confused.
        self.shown = QCheckBox(name, parent)
        self.shown.setAccessibleName(tr("Show acquired channel {name}").format(name=name))
        self.shown.setAccessibleDescription(
            tr("Include the {name} channel in the picture").format(name=name)
        )
        self.shown.setToolTip(tr("Acquired channel {number} of the stack").format(number=number))
        self.color = QComboBox(parent)
        for key, name in _color_names().items():
            self.color.addItem(_swatch(key), name, key)
        self.color.setAccessibleName(tr("Display colour of {name}").format(name=name))
        self.color.setAccessibleDescription(
            tr("Colour the {name} channel is drawn in; does not change which data is shown").format(
                name=name
            )
        )
        self.color.setToolTip(tr("Display colour only; the tick box chooses the channel"))
        self.brightness = self._slider(
            parent,
            tr("{name} brightness").format(name=name),
            tr("Move the display window down to brighten, up to darken"),
        )
        self.contrast = self._slider(
            parent,
            tr("{name} contrast").format(name=name),
            tr("Narrow the display window for more contrast, widen it for less"),
        )
        self.widgets = (self.shown, self.color, self.brightness, self.contrast)
        for widget in self.widgets:
            widget.setFocusPolicy(Qt.FocusPolicy.TabFocus)

    @staticmethod
    def _slider(parent: QWidget, name: str, description: str) -> QSlider:
        slider = QSlider(Qt.Orientation.Horizontal, parent)
        slider.setRange(-_STEPS, _STEPS)
        slider.setAccessibleName(name)
        slider.setAccessibleDescription(description)
        slider.setToolTip(description)
        return slider

    def show_channel(self, view: ChannelView) -> None:
        self.shown.setChecked(view.visible)
        index = self.color.findData(view.color)
        self.color.setCurrentIndex(max(index, 0))
        self.brightness.setValue(round(view.brightness * _STEPS))
        self.contrast.setValue(round(view.contrast * _STEPS))


class ImagingControls(QWidget):
    """Channel rows plus averaging and automatic levels for one stack."""

    #: ``(view, aspect)`` -- the whole new view and what the user changed.
    view_edited = Signal(object, str)
    #: Emitted with ``'mean'``, ``'max'``, or ``'std'`` when the projection mode changes.
    projection_changed = Signal(str)
    #: Emitted when the All ROIs contour overlay checkbox is toggled.
    all_rois_toggled = Signal(bool)
    #: Emitted when the ROI names label visibility checkbox is toggled.
    roi_names_toggled = Signal(bool)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setAccessibleName(tr("Imaging display controls"))
        self._view = ImagingView()
        self._rows: list[_ChannelRow] = []
        self._names: tuple[str, ...] = ()
        self._value_range: tuple[float, float] | None = None
        self._measured_range: tuple[float, float] | None = None
        self._updating = False

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self._grid = QGridLayout()
        self._grid.setHorizontalSpacing(spacing("s", self))
        self._grid.setVerticalSpacing(spacing("xs", self))
        self._grid.setColumnStretch(3, 1)
        self._grid.setColumnStretch(5, 1)
        # One heading per column, so "which channel" and "what colour" are
        # read as the two different questions they are.
        self._headings = [
            QLabel(tr("Channel"), self),
            QLabel(tr("Colour"), self),
            QLabel(tr("Brightness"), self),
            QLabel(tr("Contrast"), self),
        ]
        for heading, (column, span) in zip(
            self._headings, ((0, 1), (1, 1), (2, 2), (4, 2)), strict=True
        ):
            self._grid.addWidget(heading, 0, column, 1, span)
        layout.addLayout(self._grid)
        self.window_label = ElidedLabel("", self, mode=Qt.TextElideMode.ElideRight)
        self.window_label.setAccessibleName(tr("Effective display intensity window"))
        self.window_label.setToolTip(
            tr("Current low and high intensity limits applied before 8-bit display mapping")
        )
        layout.addWidget(self.window_label)
        self._compact_average_rows = False
        self._average_box = QVBoxLayout()
        self._average_box.setContentsMargins(0, spacing("s", self), 0, 0)
        self._average_box.setSpacing(spacing("xs", self))
        self._primary_avg_row = QHBoxLayout()
        self._primary_avg_row.setContentsMargins(0, 0, 0, 0)
        self._primary_avg_row.setSpacing(spacing("s", self))
        self._secondary_avg_row = QHBoxLayout()
        self._secondary_avg_row.setContentsMargins(0, 0, 0, 0)
        self._secondary_avg_row.setSpacing(spacing("s", self))
        self._average_box.addLayout(self._primary_avg_row)
        self._init_average_controls()
        self._rebuild_average_rows(False)
        layout.addLayout(self._average_box)

    def _init_average_controls(self) -> None:
        self._average_label = QLabel(tr("Average"), self)
        # Centred odd-length window counted as half-width (±N frames).
        self.average = QSpinBox(self)
        self.average.setRange(0, MAX_AVERAGE // 2)
        self.average.setSpecialValueText(tr("Off"))
        self.average.setPrefix("±")
        self.average.setSuffix(tr(" frames"))
        self.average.setKeyboardTracking(False)
        self.average.setAccessibleName(tr("Moving average half-width in frames"))
        self.average.setAccessibleDescription(
            tr("Average this many frames either side of the current one; Off shows raw frames")
        )
        self.average.setToolTip(
            tr("Centred on the current frame, so averaging never shifts an event in time")
        )
        self.average.valueChanged.connect(self._on_average)
        self.average.editingFinished.connect(self._release_average_focus)
        self.projection_combo = QComboBox(self)
        self.projection_combo.addItem(tr("Mean"), PROJECTION_MEAN)
        self.projection_combo.addItem(tr("Max"), PROJECTION_MAX)
        self.projection_combo.addItem(tr("Std"), PROJECTION_STD)
        self.projection_combo.setAccessibleName(tr("Temporal projection mode"))
        self.projection_combo.setToolTip(
            tr("Combine frames using centered Mean, Max intensity, or Std activity projection")
        )
        self.projection_combo.currentIndexChanged.connect(self._on_projection_changed)
        self.clipping_check = QCheckBox(tr("Clip"), self)
        self.clipping_check.setAccessibleName(tr("Highlight clipped pixels"))
        self.clipping_check.setAccessibleDescription(
            tr("Highlight under-exposed pixels in cyan and saturated pixels in red")
        )
        self.clipping_check.setToolTip(
            tr("Highlight under-exposed (cyan) and saturated (red) pixels at window limits")
        )
        apply_role(self.clipping_check, ControlRole.SECONDARY)
        self.clipping_check.toggled.connect(self._on_clipping)
        self._init_roi_checks()
        self._init_level_buttons()
        for control in (
            self.projection_combo,
            self.clipping_check,
            self.all_rois_check,
            self.roi_names_check,
            self.auto_button,
            self.full_range_button,
        ):
            control.setFocusPolicy(Qt.FocusPolicy.TabFocus)

    def _single_row_min_width(self) -> int:
        items = (
            self._average_label,
            self.average,
            self.projection_combo,
            self.clipping_check,
            self.all_rois_check,
            self.roi_names_check,
            self.auto_button,
            self.full_range_button,
        )
        gap = max(0, self._primary_avg_row.spacing())
        total = sum(max(w.minimumWidth(), w.sizeHint().width()) for w in items)
        return total + gap * (len(items) - 1) + 16

    def _rebuild_average_rows(self, compact: bool) -> None:
        while self._primary_avg_row.count():
            self._primary_avg_row.takeAt(0)
        while self._secondary_avg_row.count():
            self._secondary_avg_row.takeAt(0)
        sec_idx = self._average_box.indexOf(self._secondary_avg_row)
        if sec_idx >= 0:
            self._average_box.takeAt(sec_idx)
        for widget in (
            self._average_label,
            self.average,
            self.projection_combo,
            self.clipping_check,
        ):
            self._primary_avg_row.addWidget(widget)
        if compact:
            self._primary_avg_row.addStretch(1)
            self._secondary_avg_row.addWidget(self.all_rois_check)
            self._secondary_avg_row.addWidget(self.roi_names_check)
            self._secondary_avg_row.addStretch(1)
            self._secondary_avg_row.addWidget(self.auto_button)
            self._secondary_avg_row.addWidget(self.full_range_button)
            self._average_box.addLayout(self._secondary_avg_row)
        else:
            self._primary_avg_row.addWidget(self.all_rois_check)
            self._primary_avg_row.addWidget(self.roi_names_check)
            self._primary_avg_row.addStretch(1)
            self._primary_avg_row.addWidget(self.auto_button)
            self._primary_avg_row.addWidget(self.full_range_button)
        self._compact_average_rows = compact
        self.updateGeometry()

    def _sync_average_rows(self, available_width: int) -> None:
        want_compact = 0 < available_width < self._single_row_min_width()
        if want_compact != self._compact_average_rows:
            self._rebuild_average_rows(want_compact)

    def showEvent(self, event: QShowEvent) -> None:  # noqa: N802
        super().showEvent(event)
        self._sync_average_rows(self.width())

    def resizeEvent(self, event: QResizeEvent) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._sync_average_rows(event.size().width())

    def changeEvent(self, event: QEvent) -> None:  # noqa: N802
        super().changeEvent(event)
        if event.type() in (QEvent.Type.FontChange, QEvent.Type.StyleChange):
            self._sync_average_rows(self.width())

    def _init_roi_checks(self) -> None:
        no_rois_tip = tr("This imaging source carries no ROI bounding boxes")
        self.all_rois_check = QCheckBox(tr("All ROIs"), self)
        self.all_rois_check.setAccessibleName(tr("Show all ROI contours"))
        self.all_rois_check.setToolTip(no_rois_tip)
        self.all_rois_check.setEnabled(False)
        apply_role(self.all_rois_check, ControlRole.SECONDARY)
        self.all_rois_check.toggled.connect(self.all_rois_toggled.emit)
        self.roi_names_check = QCheckBox(tr("ROI names"), self)
        self.roi_names_check.setAccessibleName(tr("Show ROI names"))
        self.roi_names_check.setAccessibleDescription(
            tr("Draw each ROI identifier beside its contour or highlight on the imaging frame")
        )
        self.roi_names_check.setToolTip(no_rois_tip)
        self.roi_names_check.setEnabled(False)
        apply_role(self.roi_names_check, ControlRole.SECONDARY)
        self.roi_names_check.toggled.connect(self.roi_names_toggled.emit)

    @Slot()
    def _release_average_focus(self) -> None:
        if (le := self.average.lineEdit()) is not None:
            le.setModified(False)
        host = self.parentWidget()
        if host is not None:
            host.setFocus(Qt.FocusReason.OtherFocusReason)

    def _init_level_buttons(self) -> None:
        # Auto and Full range, the same pair the video's Display Levels offers.
        self.auto_button = QPushButton(tr("Auto"), self)
        self.auto_button.setAccessibleName(tr("Automatic display levels"))
        self.auto_button.setAccessibleDescription(
            tr("Measure each visible channel's levels from the picture now shown")
        )
        self.auto_button.setToolTip(tr("Choose black and white from what this frame contains"))
        self.auto_button.clicked.connect(self.apply_auto_levels)
        self.full_range_button = QPushButton(tr("Full range"), self)
        self.full_range_button.setAccessibleName(tr("Full display range"))
        self.full_range_button.setToolTip(tr("Show the whole recorded range"))
        self.full_range_button.clicked.connect(self.apply_full_range)

    # ── state in ─────────────────────────────────────────────────────

    def view(self) -> ImagingView:
        """Return the view these controls show."""
        return self._view

    def set_channel_names(self, names: tuple[str, ...]) -> None:
        """Name each acquired channel as the file does; ``Ch N`` where it is silent."""
        if names == self._names:
            return
        self._names = names
        # Rebuilt rather than relabelled: names arrive with a new stack, whose
        # rows are about to be replaced anyway.
        self._rebuild(len(self._rows))
        self.set_view(self._view)

    def set_value_range(self, value_range: tuple[float, float] | None) -> None:
        """The stored integer sample range Full range shows; float data measures dynamically."""
        self._value_range = value_range
        self._measured_range = None
        self._sync_full_range_enabled()

    def set_measured_range(self, value_range: tuple[float, float] | None) -> None:
        """Supply a finite ``(min, max)`` range measured from float planes."""
        self._measured_range = value_range
        self._sync_full_range_enabled()

    def set_has_rois(self, has_rois: bool) -> None:
        """Enable or disable the All ROIs and ROI names switches for the active stack."""
        enabled = bool(has_rois)
        no_rois_tip = tr("This imaging source carries no ROI bounding boxes")
        self.all_rois_check.setEnabled(enabled)
        self.all_rois_check.setToolTip(
            tr("Outline every ROI in the field of view") if enabled else no_rois_tip
        )
        self.roi_names_check.setEnabled(enabled)
        self.roi_names_check.setToolTip(
            tr("Show or hide ROI identifier labels on the imaging frame")
            if enabled
            else no_rois_tip
        )

    def set_all_rois_checked(self, checked: bool) -> None:
        """Synchronize the All ROIs checkbox without emitting a user-toggle signal."""
        blocked = self.all_rois_check.blockSignals(True)
        self.all_rois_check.setChecked(bool(checked))
        self.all_rois_check.blockSignals(blocked)

    def set_roi_names_checked(self, checked: bool) -> None:
        """Synchronize the ROI names checkbox without emitting a user-toggle signal."""
        blocked = self.roi_names_check.blockSignals(True)
        self.roi_names_check.setChecked(bool(checked))
        self.roi_names_check.blockSignals(blocked)

    def set_projection_mode(self, mode: str) -> None:
        """Display *mode* in the projection selector without emitting a change signal."""
        idx = self.projection_combo.findData(mode)
        if idx >= 0 and self.projection_combo.currentIndex() != idx:
            blocked = self.projection_combo.blockSignals(True)
            self.projection_combo.setCurrentIndex(idx)
            self.projection_combo.blockSignals(blocked)

    def _effective_full_range(self) -> tuple[float, float] | None:
        return self._value_range if self._value_range is not None else self._measured_range

    def _sync_full_range_enabled(self) -> None:
        sliders_moved = any(
            c.brightness != 0.0 or c.contrast != 0.0 for c in self._view.channels if c.visible
        )
        self.full_range_button.setEnabled(self._effective_full_range() is not None or sliders_moved)
        self._refresh_window_readout()

    def _refresh_window_readout(self) -> None:
        text = format_effective_windows(self._view, self._names)
        self.window_label.setText(text)
        self.window_label.setVisible(bool(text))

    def _channel_name(self, channel: int) -> str:
        if channel < len(self._names) and self._names[channel]:
            return self._names[channel]
        return tr("Ch {number}").format(number=channel + 1)

    def set_view(self, view: ImagingView) -> None:
        """Show *view* without reporting it as an edit."""
        if len(view.channels) != len(self._rows):
            self._rebuild(len(view.channels))
        self._view = view
        self._updating = True
        try:
            for row, channel in zip(self._rows, view.channels, strict=True):
                row.show_channel(channel)
            self.average.setValue(view.average // 2)
            self.clipping_check.setChecked(view.show_clipping)
            self._name_average_unit()
            self._sync_full_range_enabled()
        finally:
            self._updating = False

    def _rebuild(self, count: int) -> None:
        for row in self._rows:
            for widget in row.widgets:
                self._grid.removeWidget(widget)
                widget.deleteLater()
        self._rows = []
        for channel in range(count):
            row = _ChannelRow(self, channel, self._channel_name(channel))
            grid_row = channel + 1
            self._grid.addWidget(row.shown, grid_row, 0)
            self._grid.addWidget(row.color, grid_row, 1)
            self._grid.addWidget(row.brightness, grid_row, 2, 1, 2)
            self._grid.addWidget(row.contrast, grid_row, 4, 1, 2)
            row.shown.toggled.connect(
                lambda on, c=channel: self._edit_channel(c, "channels", visible=on)
            )
            row.color.currentIndexChanged.connect(
                lambda _i, c=channel, box=row.color: self._edit_channel(
                    c, "colour", color=str(box.currentData())
                )
            )
            row.brightness.valueChanged.connect(
                lambda value, c=channel: self._edit_channel(
                    c, "brightness", brightness=value / _STEPS
                )
            )
            row.contrast.valueChanged.connect(
                lambda value, c=channel: self._edit_channel(c, "contrast", contrast=value / _STEPS)
            )
            self._rows.append(row)
        has_channels = count > 0
        for heading in self._headings:
            heading.setVisible(has_channels)

    # ── edits out ────────────────────────────────────────────────────

    def _emit(self, view: ImagingView, aspect: str) -> None:
        self._view = view
        self._sync_full_range_enabled()
        self.view_edited.emit(view, aspect)

    @Slot(int)
    def _on_projection_changed(self, _index: int) -> None:
        if self._updating:
            return
        self.projection_changed.emit(str(self.projection_combo.currentData()))

    def _edit_channel(self, channel: int, aspect: str, **changes: object) -> None:
        if self._updating or channel >= len(self._view.channels):
            return
        updated = dataclasses.replace(self._view.channels[channel], **changes)  # type: ignore[arg-type]
        self._emit(self._view.with_channel(channel, updated), aspect)

    @Slot(int)
    def _on_average(self, _half_width: int) -> None:
        if self._updating:
            return
        self._name_average_unit()
        frames = 2 * self.average.value() + 1
        if frames != self._view.average:
            self._emit(dataclasses.replace(self._view, average=frames), "averaging")

    @Slot(bool)
    def _on_clipping(self, checked: bool) -> None:
        if self._updating:
            return
        if bool(checked) != self._view.show_clipping:
            self._emit(dataclasses.replace(self._view, show_clipping=bool(checked)), "clipping")

    def _name_average_unit(self) -> None:
        self.average.setSuffix(tr(" frame") if self.average.value() == 1 else tr(" frames"))

    @Slot()
    def apply_auto_levels(self) -> None:
        """Re-measure each visible channel's window and reset its sliders."""
        channels = tuple(
            dataclasses.replace(c, auto_low=None, auto_high=None, brightness=0.0, contrast=0.0)
            if c.visible
            else c
            for c in self._view.channels
        )
        view = dataclasses.replace(self._view, channels=channels)
        self.set_view(view)
        self._emit(view, "levels")

    @Slot()
    def apply_full_range(self) -> None:
        """Window each visible channel over its full range and reset brightness/contrast."""
        span = self._effective_full_range()
        if span is not None:
            low, high = span
            channels = tuple(
                dataclasses.replace(c, auto_low=low, auto_high=high, brightness=0.0, contrast=0.0)
                if c.visible
                else c
                for c in self._view.channels
            )
        elif any(c.brightness != 0.0 or c.contrast != 0.0 for c in self._view.channels):
            channels = tuple(
                dataclasses.replace(c, brightness=0.0, contrast=0.0) if c.visible else c
                for c in self._view.channels
            )
        else:
            return
        view = dataclasses.replace(self._view, channels=channels)
        self.set_view(view)
        self._emit(view, "levels")
