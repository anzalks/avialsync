"""Time-synchronized two-photon image viewer with bounded background reads.

The pane follows the master clock like a video pane: the frame shown for master
time ``t`` is the one whose presentation interval contains ``t``
(``core/video_timing.frame_index_at``). Reading, averaging, windowing and
overlay all happen on one reader thread per shown stack
(:mod:`avialsync.engine.imaging_reader`); this widget only converts a finished
8-bit picture to a pixmap.
"""

from __future__ import annotations

import dataclasses
from pathlib import Path
from typing import Any

import numpy as np
from PySide6.QtCore import QObject, Qt, QThread, Signal, Slot
from PySide6.QtGui import QAccessible, QCloseEvent, QImage
from PySide6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QLabel,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from avialsync.core.imaging_axes import axis_choices, describe_axes
from avialsync.core.imaging_display import ImagingView
from avialsync.core.session import ImagingEntry
from avialsync.core.source import ImagingMetadata, ImagingSource
from avialsync.core.timeline import TimeMap
from avialsync.core.video_timing import frame_index_at
from avialsync.ui.accessible_views import register_painted
from avialsync.ui.design_tokens import spacing
from avialsync.ui.elided_label import ElidedLabel
from avialsync.ui.i18n import tr
from avialsync.ui.imaging_card import describe_picture, frame_rate
from avialsync.ui.imaging_controls import ImagingControls
from avialsync.ui.imaging_frame_view import ImagingFrameView
from avialsync.ui.imaging_projection import (
    PROJECTION_MAX,
    PROJECTION_MEAN,
    PROJECTION_STD,
    ProjectingImagingReadWorker,
)
from avialsync.ui.time_format import format_rate
from avialsync.ui.video_timing import format_clock

# Threads stopped without waiting are kept referenced until they finish, so
# Python never drops a running QThread (which aborts the process).
_ABANDONED: set[tuple[QThread, QObject]] = set()


def _release_finished_threads() -> None:
    """Drop the abandoned threads that have since finished.

    Polled rather than connected to ``finished``, and released here on
    the UI thread, where dropping the last reference destroys the worker with
    the GIL already held.
    """
    for entry in list(_ABANDONED):
        try:
            finished = entry[0].isFinished() and entry[0].wait(100)
        except RuntimeError:
            finished = True
        if finished:
            _ABANDONED.discard(entry)


@dataclasses.dataclass
class _Stack:
    """One registered stack: how to reopen it, when it is, and how it looks."""

    loader: type[ImagingSource]
    config: dict[str, Any]
    info: ImagingMetadata
    mapping: TimeMap
    view: ImagingView


class ImagingPane(QWidget):
    """Shows one of the session's imaging stacks at the master playhead.

    Offset, drift, properties and removal live on the stack's Sources card;
    this pane is the picture and how it is drawn.
    """

    error = Signal(str)
    #: ``(path, before, after, aspect)`` as view dicts, after a display edit.
    view_changed = Signal(str, object, object, str)
    #: ``(path, {"axes": ..., "z": ...})`` when the user picks another reading.
    layout_requested = Signal(str, object)
    #: A master time to show: emitted when the user picks a stack with no data at the playhead.
    seek_requested = Signal(float)
    decode_requested = Signal()
    #: Emitted with ``roi_id`` (e.g. ``'roi17'``) when an ROI tile is clicked in the image.
    roi_clicked = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setAccessibleName(tr("Imaging viewer"))
        self.setAccessibleDescription(tr("Shows the imaging frame at the master timeline position"))
        self._sources: dict[str, _Stack] = {}
        self._projections: dict[str, str] = {}
        self._thread: QThread | None = None
        self._worker: ProjectingImagingReadWorker | None = None
        self._last_index: int | None = None
        self._view_revision: int = 0
        self._synced_rois_key: tuple[str, int, int, int] | None = None
        self._last_time = 0.0
        self._image: QImage | None = None
        self._current_planes: tuple[np.ndarray, ...] = ()
        self._highlighted_roi: str | None = None
        self._show_all_rois = False
        self._user_toggled_all_rois = False
        self._show_roi_names = False
        self._out_of_range = False
        self._reported_frame_failure = False

        # The picture takes the height; the stack choice and controls stay one line each.
        layout = QVBoxLayout(self)
        gap = spacing("s", self)
        layout.setContentsMargins(gap, gap, gap, gap)
        layout.setSpacing(gap)
        self.source_choice = QComboBox(self)
        self.source_choice.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.source_choice.setAccessibleName(tr("Imaging source"))
        self.source_choice.setAccessibleDescription(tr("Choose the imaging stack to display"))
        self.source_choice.currentIndexChanged.connect(self._activate_selected)
        self.source_choice.activated.connect(self._source_picked)
        layout.addWidget(self.source_choice)

        self.frame_label = ImagingFrameView(self)
        self.frame_label.setText(tr("No imaging source"))
        self.frame_label.setAccessibleName(tr("Imaging frame"))
        self.frame_label.setAccessibleDescription(tr("Current image plane"))
        self.frame_label.pixel_hovered.connect(self._on_pixel_hovered)
        self.frame_label.pixel_clicked.connect(self._on_pixel_clicked)
        register_painted(
            self.frame_label, QAccessible.Role.Graphic, lambda: self.status_label.text()
        )
        layout.addWidget(self.frame_label, 1)

        # Controls sit under the picture they adjust.
        self.controls = ImagingControls(self)
        self.controls.view_edited.connect(self._on_view_edited)
        self.controls.projection_changed.connect(self._on_projection_changed)
        self.controls.all_rois_toggled.connect(self._on_all_rois_toggled)
        self.controls.roi_names_toggled.connect(self._on_roi_names_toggled)
        status_row = QHBoxLayout()
        status_row.setSpacing(gap)
        self.status_label = ElidedLabel("", self, mode=Qt.TextElideMode.ElideRight)
        self.status_label.setAccessibleName(tr("Imaging frame status"))
        status_row.addWidget(self.status_label, 1)
        self.pixel_label = QLabel("", self)
        self.pixel_label.setAccessibleName(tr("Hovered imaging pixel value"))
        self.pixel_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        status_row.addWidget(self.pixel_label)
        self.auto_button = self.controls.auto_button
        layout.addLayout(status_row)
        layout.addWidget(self.controls)
        self.layout_row = QWidget(self)
        self._build_layout_row(self.layout_row)
        layout.addWidget(self.layout_row)

    def _build_layout_row(self, row_widget: QWidget) -> None:
        """Which dimension is time, channel or depth, and which plane: shown when it can vary.

        A stack opens with a default reading so the data is visible at once;
        these are where that reading is corrected. Each order is named
        by what its dimensions would be and their sizes, not by axis letters.
        """
        row = QHBoxLayout(row_widget)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(spacing("s", self))
        self._axes_label = QLabel(tr("Axes"), row_widget)
        row.addWidget(self._axes_label)
        self.axes_choice = QComboBox(row_widget)
        self.axes_choice.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.axes_choice.setAccessibleName(tr("Imaging axis order"))
        self.axes_choice.setAccessibleDescription(
            tr("Choose which dimension of the stack is time, channels or depth")
        )
        self.axes_choice.setToolTip(
            tr("The stack opened with this reading of its dimensions; pick another if it is wrong")
        )
        self.axes_choice.activated.connect(self._axes_picked)
        row.addWidget(self.axes_choice, 1)
        self._plane_label = QLabel(tr("Plane"), row_widget)
        row.addWidget(self._plane_label)
        self.plane_spin = QSpinBox(row_widget)
        self.plane_spin.setAccessibleName(tr("Imaging depth plane"))
        self.plane_spin.setAccessibleDescription(tr("Depth plane of the stack to show"))
        self.plane_spin.setKeyboardTracking(False)
        self.plane_spin.valueChanged.connect(self._plane_picked)
        self.plane_spin.editingFinished.connect(self._release_plane_spin_focus)
        row.addWidget(self.plane_spin)
        row_widget.setVisible(False)

    @Slot()
    def _release_plane_spin_focus(self) -> None:
        if (le := self.plane_spin.lineEdit()) is not None:
            le.setModified(False)
        self.frame_label.setFocus(Qt.FocusReason.OtherFocusReason)

    def _show_layout(self, stack: _Stack) -> None:
        """Offer the other readings of *stack*'s dimensions, if it has any."""
        info = stack.info
        choices = axis_choices(info.shape) if info.axes else []
        blocked = self.axes_choice.blockSignals(True)
        self.axes_choice.clear()
        for axes in choices:
            self.axes_choice.addItem(describe_axes(info.shape, axes), axes)
        self.axes_choice.setCurrentIndex(max(self.axes_choice.findData(info.axes), 0))
        self.axes_choice.blockSignals(blocked)
        many_orders = len(choices) > 1
        self._axes_label.setVisible(many_orders)
        self.axes_choice.setVisible(many_orders)
        planes = info.depth_planes > 1
        blocked = self.plane_spin.blockSignals(True)
        self.plane_spin.setRange(0, max(info.depth_planes - 1, 0))
        self.plane_spin.setValue(int(stack.config.get("z") or 0))
        self.plane_spin.blockSignals(blocked)
        self._plane_label.setVisible(planes)
        self.plane_spin.setVisible(planes)
        self.layout_row.setVisible(many_orders or planes)

    @Slot(int)
    def _axes_picked(self, index: int) -> None:
        path = self.source_choice.currentData()
        axes = self.axes_choice.itemData(index)
        if path in self._sources and axes and axes != self._sources[path].info.axes:
            # A new order can drop the depth axis or change its size.
            self.layout_requested.emit(path, {"axes": axes, "z": None})

    @Slot(int)
    def _plane_picked(self, plane: int) -> None:
        path = self.source_choice.currentData()
        if path in self._sources:
            self.layout_requested.emit(path, {"z": plane})

    # ── registered stacks ────────────────────────────────────────────

    def add_source(
        self,
        path: str,
        loader_cls: type[ImagingSource],
        config: dict[str, Any],
        metadata: ImagingMetadata,
        offset: float = 0.0,
        drift_ms_per_hour: float = 0.0,
        view: ImagingView | None = None,
        label: str = "",
    ) -> None:
        """Register a stack and keep the stack covering the playhead (or earliest) active."""
        shown = (view or ImagingView()).fitted(metadata.channel_count, metadata.channel_names)
        mapping = TimeMap(offset, drift_ms_per_hour)
        new_stack = _Stack(loader_cls, dict(config), metadata, mapping, shown)
        prev_path = self.current_source_path()
        self._sources[path] = new_stack
        if self.source_choice.findData(path) < 0:
            new_start = self._stack_master_start(new_stack)
            ins_at = self.source_choice.count()
            if new_start is not None:
                for idx in range(self.source_choice.count()):
                    existing_p = self.source_choice.itemData(idx)
                    existing_s = self._sources.get(existing_p)
                    ex_start = self._stack_master_start(existing_s) if existing_s else None
                    if ex_start is not None and new_start < ex_start:
                        ins_at = idx
                        break
            blocked = self.source_choice.blockSignals(True)
            self.source_choice.insertItem(ins_at, label or Path(path).name, path)
            if prev_path is not None:
                self.source_choice.setCurrentIndex(self.source_choice.findData(prev_path))
            self.source_choice.blockSignals(blocked)
        should_select = prev_path is None or prev_path == path
        if prev_path is not None and prev_path != path and prev_path in self._sources:
            cur_stack = self._sources[prev_path]
            if not self._stack_covers_master(cur_stack, self._last_time):
                if self._stack_covers_master(new_stack, self._last_time):
                    should_select = True
                else:
                    cur_start = self._stack_master_start(cur_stack)
                    new_start = self._stack_master_start(new_stack)
                    if new_start is not None and (cur_start is None or new_start < cur_start):
                        should_select = True
        if should_select:
            target_idx = self.source_choice.findData(path)
            if self.source_choice.currentIndex() != target_idx:
                self.source_choice.setCurrentIndex(target_idx)
            elif self._worker is None:
                self._activate_selected()

    def current_source_path(self) -> str | None:
        """Return the currently selected imaging source path, or ``None``."""
        data = self.source_choice.currentData()
        return str(data) if isinstance(data, str) and data in self._sources else None

    @staticmethod
    def _stack_master_start(stack: _Stack) -> float | None:
        if stack.info.frame_count == 0:
            return None
        return float(stack.mapping.to_master(float(stack.info.frame_times[0])))

    @staticmethod
    def _stack_covers_master(stack: _Stack, t_master: float) -> bool:
        info = stack.info
        if info.frame_count == 0 or not stack.mapping.contains_master_time(t_master):
            return False
        source_time = stack.mapping.to_source(t_master)
        if (
            source_time < info.frame_times[0]
            or source_time > info.frame_times[-1] + info.tail_duration
        ):
            return False
        return not info.frame_gaps.in_gap(source_time)

    def has_data_at(self, t_master: float) -> bool:
        """Return whether any registered imaging stack covers *t_master*."""
        return any(self._stack_covers_master(s, t_master) for s in self._sources.values())

    def earliest_master_start(self) -> float | None:
        """Return the earliest first-frame master timestamp across registered stacks."""
        starts = [
            st for s in self._sources.values() if (st := self._stack_master_start(s)) is not None
        ]
        return min(starts) if starts else None

    def session_entries(self) -> list[ImagingEntry]:
        """Serialize each stack's loader, choices, mapping and display."""
        return [
            ImagingEntry(
                path=path,
                loader_id=stack.loader.__name__,
                import_config=dict(stack.config),
                offset=stack.mapping.offset,
                drift_ms_per_hour=stack.mapping.drift_ms_per_hour,
                display=stack.view.to_dict(),
            )
            for path, stack in self._sources.items()
        ]

    def source_paths(self) -> tuple[str, ...]:
        """Return all registered imaging paths."""
        return tuple(self._sources)

    def metadata_for(self, path: str) -> ImagingMetadata:
        """Return the stack metadata needed for coverage and persistence."""
        return self._sources[path].info

    def source_config(self, path: str) -> tuple[type[ImagingSource], dict[str, Any], TimeMap]:
        """Return the loader, import choices and accepted mapping for one stack."""
        stack = self._sources[path]
        return stack.loader, dict(stack.config), stack.mapping

    def view_for(self, path: str) -> ImagingView:
        """Return how one stack is shown."""
        return self._sources[path].view

    def remove_source(self, path: str) -> None:
        """Remove one source, keeping another selection active if available."""
        if path not in self._sources:
            return
        index = self.source_choice.findData(path)
        if index == self.source_choice.currentIndex():
            self._stop_worker()
        del self._sources[path]
        self._projections.pop(path, None)
        self._synced_rois_key = None
        self.source_choice.removeItem(index)
        if not self._sources:
            self.clear_sources()

    def clear_sources(self) -> None:
        """Discard the current session's imaging sources."""
        self._stop_worker()
        self._sources.clear()
        self._projections.clear()
        self._synced_rois_key = None
        self.source_choice.clear()
        self.controls.set_has_rois(False)
        self.controls.set_all_rois_checked(False)
        self.controls.set_roi_names_checked(False)
        self._show_all_rois = False
        self._user_toggled_all_rois = False
        self._show_roi_names = False
        self.controls.set_projection_mode(PROJECTION_MEAN)
        self.controls.set_view(ImagingView())
        self._show_message(tr("No imaging source"))
        self.status_label.clear()
        self.pixel_label.clear()
        self._current_planes = ()
        self.frame_label.set_all_rois(())
        self.frame_label.set_show_roi_names(False)
        self.frame_label.set_roi_highlight(None)
        self.layout_row.setVisible(False)

    def shutdown(self) -> None:
        """Stop the reader before Qt destroys the pane, and free stopped readers.

        A worker still referenced at interpreter exit has its slot connections
        torn down by PySide in an order that can crash the process, so readers
        abandoned by earlier source switches are waited for and released too.
        """
        self._stop_worker(wait=True)
        for thread, _worker in list(_ABANDONED):
            try:
                thread.wait(3000)
            except RuntimeError:
                pass
        _release_finished_threads()

    def closeEvent(self, event: QCloseEvent) -> None:
        """Stop the active reader when a standalone pane closes directly."""
        self._stop_worker()
        super().closeEvent(event)

    # ── mapping and display ──────────────────────────────────────────

    def set_mapping(self, path: str, offset: float, drift_ms_per_hour: float) -> None:
        """Apply a mapping and re-request the plane at the current time."""
        if path not in self._sources:
            return
        mapping = self._sources[path].mapping
        mapping.adjust_mapping(offset, drift_ms_per_hour)
        if self.source_choice.currentData() == path:
            self._last_index = None
            self.set_cursor(self._last_time)

    def set_view(self, path: str, view: ImagingView) -> None:
        """Show *path* with *view* (undo, redo, restore) and re-render it."""
        stack = self._sources.get(path)
        if stack is None:
            return
        stack.view = view.fitted(stack.info.channel_count, stack.info.channel_names)
        if self.source_choice.currentData() == path:
            self.controls.set_view(stack.view)
            self._rerender()

    @Slot(object, str)
    def _on_view_edited(self, view: object, aspect: str) -> None:
        path = self.source_choice.currentData()
        stack = self._sources.get(path)
        if stack is None or not isinstance(view, ImagingView):
            return
        before, stack.view = stack.view, view
        self._rerender()
        self.view_changed.emit(path, before.to_dict(), view.to_dict(), aspect)

    @Slot(str)
    def _on_projection_changed(self, mode: str) -> None:
        path = self.source_choice.currentData()
        if path not in self._sources:
            return
        self._projections[path] = mode
        self._rerender()

    @Slot(bool)
    def _on_all_rois_toggled(self, checked: bool) -> None:
        self._user_toggled_all_rois = True
        self._show_all_rois = bool(checked)
        self.frame_label.set_show_all_rois(self._show_all_rois)

    @Slot(bool)
    def _on_roi_names_toggled(self, checked: bool) -> None:
        self._show_roi_names = bool(checked)
        self.frame_label.set_show_roi_names(self._show_roi_names)

    @Slot(str, float, float)
    def _on_range_measured(self, path: str, low: float, high: float) -> None:
        sender = self.sender()
        if sender is not None and sender is not self._worker:
            return
        if path == self.source_choice.currentData():
            self.controls.set_measured_range((low, high))

    @Slot(str, int, float, float)
    def _on_window_measured(self, path: str, channel: int, low: float, high: float) -> None:
        """Keep a measured reference window so the session reproduces this picture.

        A measurement, not an edit: it fills in what "automatic" meant for this
        data and is not an undo step of its own.
        """
        stack = self._sources.get(path)
        if stack is None or channel >= len(stack.view.channels):
            return
        current = stack.view.channels[channel]
        if current.measured:
            return
        measured = dataclasses.replace(current, auto_low=low, auto_high=high)
        stack.view = stack.view.with_channel(channel, measured)
        if self.source_choice.currentData() == path:
            self.controls.set_view(stack.view)

    # ── following the clock ──────────────────────────────────────────

    def frame_step_master_target(self, t_master: float, direction: int) -> float | None:
        """Master time of the neighbouring acquired frame across registered imaging stacks.

        Follows the active stack while inside its span so overlapping stacks keep
        the user's plane selection, and bridges seamlessly across sequential
        planes or inter-plane gaps at boundaries.
        """
        stack = self._sources.get(self.source_choice.currentData())
        covering_stack: _Stack | None = None
        if stack is not None and self._stack_covers_master(stack, t_master):
            covering_stack = stack
            times = stack.info.frame_times
            source_time = stack.mapping.to_source(t_master)
            target = frame_index_at(times, source_time) + (1 if direction > 0 else -1)
            if 0 <= target < len(times):
                return float(stack.mapping.to_master(float(times[target]))) + 1e-7

        candidates: list[float] = []
        for cand in self._sources.values():
            if cand is covering_stack or cand.info.frame_count == 0:
                continue
            c_times = cand.info.frame_times
            src_t = cand.mapping.to_source(t_master)
            if direction > 0:
                idx = int(np.searchsorted(c_times, src_t, side="right"))
                while (
                    idx < len(c_times)
                    and float(cand.mapping.to_master(float(c_times[idx]))) <= t_master + 1e-6
                ):
                    idx += 1
                if idx < len(c_times):
                    candidates.append(float(cand.mapping.to_master(float(c_times[idx]))))
            else:
                idx = min(len(c_times) - 1, int(np.searchsorted(c_times, src_t, side="right")))
                while (
                    idx >= 0
                    and float(cand.mapping.to_master(float(c_times[idx]))) >= t_master - 1e-6
                ):
                    idx -= 1
                if idx >= 0:
                    candidates.append(float(cand.mapping.to_master(float(c_times[idx]))))
        if not candidates:
            return None
        chosen = min(candidates) if direction > 0 else max(candidates)
        return chosen + 1e-7

    def set_cursor(self, t_master: float) -> None:
        """Request the presentation plane containing this master instant."""
        self._last_time = t_master
        current_path = self.source_choice.currentData()
        stack = self._sources.get(current_path)
        if stack is None:
            return
        if not self._stack_covers_master(stack, t_master):
            covering_path = next(
                (
                    p
                    for idx in range(self.source_choice.count())
                    if isinstance((p := self.source_choice.itemData(idx)), str)
                    and p in self._sources
                    and self._stack_covers_master(self._sources[p], t_master)
                ),
                None,
            )
            if covering_path is not None and covering_path != current_path:
                self.source_choice.setCurrentIndex(self.source_choice.findData(covering_path))
                return
            if not self._out_of_range:
                self._show_message(tr("No imaging data at this time"))
            self._out_of_range = True
            self._last_index = None
            return
        info = stack.info
        source_time = stack.mapping.to_source(t_master)
        self._out_of_range = False
        index = frame_index_at(info.frame_times, source_time)
        if index == self._last_index or self._worker is None:
            return
        self._last_index = index
        proj = self._projections.get(self.source_choice.currentData(), PROJECTION_MEAN)
        req_proj = getattr(self._worker, "request_projected", None)
        if callable(req_proj):
            req_proj(index, stack.view, proj, self._view_revision)
        elif self._view_revision:
            self._worker.request(index, stack.view, self._view_revision)
        else:
            self._worker.request(index, stack.view)
        self.decode_requested.emit()

    def _rerender(self) -> None:
        """Re-request the shown frame after a display change."""
        self._view_revision += 1
        self._last_index = None
        self.set_cursor(self._last_time)

    # ── reader thread ────────────────────────────────────────────────

    @Slot()
    @Slot(int)
    def _source_picked(self, _index: int) -> None:
        """Bring a stack the user picked into view when the playhead is outside it.

        Choosing a stack is a request to see it. A trial's analysis covers ten
        seconds of an experiment of minutes; with the playhead elsewhere the
        choice looked like it did nothing but print "No imaging data".
        """
        stack = self._sources.get(self.source_choice.currentData())
        if stack is None or stack.info.frame_count == 0:
            return
        times = stack.info.frame_times
        source_time = stack.mapping.to_source(self._last_time)
        if times[0] <= source_time <= times[-1] + stack.info.tail_duration:
            return
        self.seek_requested.emit(float(stack.mapping.to_master(float(times[0]))) + 1e-7)

    def _activate_selected(self) -> None:
        self._stop_worker()
        self._view_revision += 1
        self._synced_rois_key = None
        self._out_of_range = False
        self._reported_frame_failure = False
        path = self.source_choice.currentData()
        stack = self._sources.get(path)
        if stack is None:
            return
        # A zoom chosen for one field of view means nothing on another.
        self.frame_label.reset_view()
        self._show_message(tr("Loading imaging frame…"))
        self._show_layout(stack)
        self.controls.set_channel_names(stack.info.channel_names)
        kind = np.dtype(stack.info.dtype)
        self.controls.set_value_range(
            (float(np.iinfo(kind).min), float(np.iinfo(kind).max)) if kind.kind in "ui" else None
        )
        has_rois = bool(stack.info.roi_boxes or stack.info.roi_contours)
        self.controls.set_has_rois(has_rois)
        if not self._user_toggled_all_rois:
            self._show_all_rois = bool(
                has_rois and (stack.config.get("show_rois_by_default") or stack.info.roi_contours)
            )
        self.controls.set_all_rois_checked(self._show_all_rois)
        self.controls.set_roi_names_checked(self._show_roi_names)
        self.controls.set_projection_mode(self._projections.get(path, PROJECTION_MEAN))
        self.controls.set_view(stack.view)
        um_px = stack.config.get("pixel_size_um")
        self.frame_label.set_pixel_size_um(
            float(um_px) if isinstance(um_px, (int, float)) else None
        )
        self.frame_label.set_show_all_rois(self._show_all_rois)
        self.frame_label.set_show_roi_names(self._show_roi_names)
        worker = ProjectingImagingReadWorker(
            Path(path), stack.loader, stack.config, stack.info.frame_count
        )
        # Unparented, like JobManager's threads: Python owns the pair in
        # ``self._thread``/``_ABANDONED`` so rapid plane switches never call
        # ``setParent(None)`` on a concurrently starting or exiting QThread.
        thread = QThread()
        thread.setObjectName(f"avialsync-imaging:{Path(path).name}")
        worker.moveToThread(thread)
        self._worker, self._thread = worker, thread
        self._last_index = None
        self.decode_requested.connect(worker.decode_pending, Qt.ConnectionType.QueuedConnection)
        worker.opened.connect(self._on_worker_opened)
        worker.planes_ready.connect(self._on_planes_ready)
        worker.frame_ready.connect(self._on_frame)
        worker.frame_failed.connect(self._on_frame_failed)
        worker.failed.connect(self._on_worker_failed)
        worker.window_measured.connect(self._on_window_measured)
        worker.range_measured.connect(self._on_range_measured)
        thread.started.connect(worker.open)
        thread.finished.connect(worker.close)
        # Never `thread.finished.connect(worker.deleteLater)`: that runs
        # ~QObject on the reader thread, which holds a pooled signal-slot mutex
        # while PySide waits for the GIL, and deadlocks a UI thread holding the
        # GIL in any connect. Python drops the worker on the UI thread instead,
        # in `_stop_worker`, `_release_finished_threads` or `shutdown`.
        thread.start()

    def _stop_worker(self, *, wait: bool = False) -> None:
        if self._thread is None or self._worker is None:
            return
        self.decode_requested.disconnect(self._worker.decode_pending)
        thread, worker = self._thread, self._worker
        self._thread = None
        self._worker = None
        thread.quit()
        _release_finished_threads()
        if not wait or not thread.wait(3000):
            _ABANDONED.add((thread, worker))
        self._last_index = None

    @Slot(str)
    def _on_worker_opened(self, path: str) -> None:
        """Request the current frame after the reader opens on its thread."""
        sender = self.sender()
        if sender is not None and sender is not self._worker:
            return
        if path == self.source_choice.currentData():
            self.set_cursor(self._last_time)

    @Slot(str, str)
    def _on_worker_failed(self, path: str, message: str) -> None:
        sender = self.sender()
        if sender is not None and sender is not self._worker:
            return
        if path != self.source_choice.currentData():
            return
        self._show_message(tr("Could not open imaging source"))
        self.error.emit(message)

    @Slot(str, int, str)
    def _on_frame_failed(self, path: str, index: int, message: str) -> None:
        """Keep a damaged page from masquerading as the preceding frame."""
        sender = self.sender()
        if sender is not None and sender is not self._worker:
            return
        if path != self.source_choice.currentData() or index != self._last_index:
            return
        self._show_message(tr("Imaging frame unavailable"))
        self.status_label.setText(tr("Frame {index} could not be read").format(index=index))
        # Once per shown stack: playing through a damaged stretch must not raise
        # a notification per frame. The status line names every frame it hits.
        if not self._reported_frame_failure:
            self._reported_frame_failure = True
            self.error.emit(message)

    @Slot(str, int, object)
    def _on_frame(self, path: str, index: int, image: object) -> None:
        """Adopt a finished picture if it still belongs to the active stack and view."""
        sender = self.sender()
        if sender is not None and sender is not self._worker:
            return
        emitted_rev = (
            self._worker.take_emitted_revision()
            if (sender is self._worker and self._worker is not None)
            else None
        )
        if (
            path != self.source_choice.currentData()
            or self._out_of_range
            or (emitted_rev is not None and emitted_rev != self._view_revision)
        ):
            return
        stack = self._sources[path]
        if not isinstance(image, np.ndarray):
            self._show_message(tr("No channel is shown. Tick a channel to see the image."))
            return
        height, width = image.shape[:2]
        image_format = (
            QImage.Format.Format_Grayscale8 if image.ndim == 2 else QImage.Format.Format_RGB888
        )
        # copy(): QImage borrows the array, and the array is the worker's.
        self._image = QImage(image.data, width, height, image.strides[0], image_format).copy()
        self._show_image()
        average = stack.view.average
        # The video overlay's own shape: when, the zero-based frame an
        # exported row carries, then what the picture is.
        info = stack.info
        clamped_idx = max(0, min(int(index), info.frame_count - 1))
        status = (
            f"{format_clock(float(info.frame_times[clamped_idx]))} · f {clamped_idx} / "
            f"{info.frame_count - 1} · {describe_picture(info)}"
        )
        # The rate the file's own frame times give, as the video overlay shows its own.
        rate = frame_rate(info)
        if rate > 0:
            status += " · " + tr("{rate} fps").format(rate=format_rate(rate))
        proj = self._projections.get(path, PROJECTION_MEAN)
        if proj == PROJECTION_MAX:
            status += " · " + tr("max projection")
        elif proj == PROJECTION_STD:
            status += " · " + tr("std projection")
        elif average > 1:
            status += " · " + tr("mean of {count}").format(count=average)
        self.status_label.setText(status)

    @Slot(str, int, object)
    def _on_planes_ready(self, path: str, index: int, planes: object) -> None:
        del index
        sender = self.sender()
        if sender is not None and sender is not self._worker:
            return
        if path == self.source_choice.currentData() and not self._out_of_range:
            self._current_planes = tuple(planes) if isinstance(planes, tuple) else ()

    def _show_message(self, text: str) -> None:
        self._image = None
        self._current_planes = ()
        self.pixel_label.clear()
        self.frame_label.setText(text)

    def _show_image(self) -> None:
        if self._image is not None:
            self.frame_label.set_image(self._image)
            self._sync_all_rois()
            self._apply_roi_highlight()

    def _sync_all_rois(self) -> None:
        current_path = self.source_choice.currentData()
        stack = self._sources.get(current_path)
        if stack is None or self._image is None or not stack.info.roi_boxes:
            self._synced_rois_key = None
            self.frame_label.set_all_rois(())
            return
        roi_key = (str(current_path), id(stack.info), self._image.width(), self._image.height())
        if roi_key == self._synced_rois_key:
            return
        self._synced_rois_key = roi_key
        sx = self._image.width() / max(1, stack.info.width)
        sy = self._image.height() / max(1, stack.info.height)
        scaled = [
            (rid, left * sx, top * sy, width * sx, height * sy)
            for rid, (left, top, width, height) in stack.info.roi_boxes.items()
        ]
        scaled_contours = {
            rid: tuple((px * sx, py * sy) for px, py in pts)
            for rid, pts in stack.info.roi_contours.items()
        }
        self.frame_label.set_all_rois(scaled, contours=scaled_contours)

    def _roi_spatial_index(
        self, roi_boxes: dict[str, tuple[int, int, int, int]]
    ) -> tuple[int, dict[tuple[int, int], list[tuple[str, int, int, int, int]]]]:
        cached = getattr(self, "_roi_box_index", None)
        if cached is not None and cached[0] == id(roi_boxes):
            return cached[1], cached[2]
        cell = max(
            16,
            max((max(w, h) for _l, _t, w, h in roi_boxes.values()), default=16),
        )
        grid: dict[tuple[int, int], list[tuple[str, int, int, int, int]]] = {}
        for roi_id, (left, top, width, height) in roi_boxes.items():
            entry = (roi_id, left, top, width, height)
            x0, x1 = left // cell, (left + max(0, width - 1)) // cell
            y0, y1 = top // cell, (top + max(0, height - 1)) // cell
            for gx in range(x0, x1 + 1):
                for gy in range(y0, y1 + 1):
                    grid.setdefault((gx, gy), []).append(entry)
        self._roi_box_index = (id(roi_boxes), cell, grid)
        return cell, grid

    def _roi_at_image_pixel(self, ix: int, iy: int) -> str | None:
        stack = self._sources.get(self.source_choice.currentData())
        if stack is None or self._image is None or not stack.info.roi_boxes:
            return None
        sx = stack.info.width / max(1, self._image.width())
        sy = stack.info.height / max(1, self._image.height())
        fx = ix * sx
        fy = iy * sy
        cell, grid = self._roi_spatial_index(stack.info.roi_boxes)
        candidates = grid.get((int(fx) // cell, int(fy) // cell), ())
        bbox_fallback: str | None = None
        for roi_id, left, top, width, height in candidates:
            if left <= fx < left + width and top <= fy < top + height:
                contour = stack.info.roi_contours.get(roi_id)
                if contour and len(contour) >= 3:
                    if _point_in_or_on_polygon(fx, fy, contour):
                        return roi_id
                elif bbox_fallback is None:
                    bbox_fallback = roi_id
        return bbox_fallback

    def _on_pixel_hovered(self, coords: object) -> None:
        if not isinstance(coords, tuple) or len(coords) != 2:
            self.pixel_label.clear()
            return
        ix, iy = int(coords[0]), int(coords[1])
        vals: list[str] = []
        for plane in self._current_planes:
            if 0 <= iy < plane.shape[0] and 0 <= ix < plane.shape[1]:
                v = float(plane[iy, ix])
                vals.append("NaN" if np.isnan(v) else f"{v:.4g}")
        if not vals and self._image is not None:
            col = self._image.pixelColor(ix, iy)
            vals.append(str(col.green() if col.red() == col.green() == col.blue() else col.name()))
        roi = self._roi_at_image_pixel(ix, iy)
        roi_part = f" · {roi}" if roi else ""
        val_part = f" · {' / '.join(vals)}" if vals else ""
        self.pixel_label.setText(f"({ix}, {iy}){val_part}{roi_part}")

    def _on_pixel_clicked(self, ix: int, iy: int) -> None:
        roi = self._roi_at_image_pixel(ix, iy)
        if roi is not None:
            self.highlight_roi(roi)
            self.roi_clicked.emit(roi)

    def highlight_roi(self, roi_id: str | None) -> None:
        """Outline *roi_id* in the current imaging mosaic, or clear when ``None``."""
        self._highlighted_roi = roi_id
        self._apply_roi_highlight()

    def _apply_roi_highlight(self) -> None:
        stack = self._sources.get(self.source_choice.currentData())
        if (
            self._highlighted_roi is None
            or stack is None
            or self._image is None
            or self._highlighted_roi not in stack.info.roi_boxes
        ):
            self.frame_label.set_roi_highlight(None)
            return
        left, top, width, height = stack.info.roi_boxes[self._highlighted_roi]
        sx = self._image.width() / max(1, stack.info.width)
        sy = self._image.height() / max(1, stack.info.height)
        raw_contour = stack.info.roi_contours.get(self._highlighted_roi)
        scaled_contour = (
            tuple((px * sx, py * sy) for px, py in raw_contour) if raw_contour else None
        )
        self.frame_label.set_roi_highlight(
            (left * sx, top * sy, width * sx, height * sy),
            self._highlighted_roi,
            contour=scaled_contour,
        )


def _point_in_or_on_polygon(px: float, py: float, contour: tuple[tuple[float, float], ...]) -> bool:
    """Return True if ``(px, py)`` lies inside or within 0.75 px of polygon *contour*."""
    inside = False
    n = len(contour)
    x0, y0 = contour[-1]
    for i in range(n):
        x1, y1 = contour[i]
        dx, dy = x1 - x0, y1 - y0
        seg_len2 = dx * dx + dy * dy
        if seg_len2 > 0.0:
            t = min(max(((px - x0) * dx + (py - y0) * dy) / seg_len2, 0.0), 1.0)
            dist2 = (px - (x0 + t * dx)) ** 2 + (py - (y0 + t * dy)) ** 2
            if dist2 <= 0.5625:
                return True
        elif (px - x0) ** 2 + (py - y0) ** 2 <= 0.5625:
            return True
        if ((y1 > py) != (y0 > py)) and (px < (x0 - x1) * (py - y1) / (y0 - y1) + x1):
            inside = not inside
        x0, y0 = x1, y1
    return inside
