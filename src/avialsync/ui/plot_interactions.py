"""Stateful interaction controller for plot measurements, markers, and menus."""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping, Sequence
from time import perf_counter as _elapsed
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any
from weakref import ReferenceType, ref

import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QAction

from avialsync.core.channel_reader import ChannelKey
from avialsync.ui.annotations import AnnotationStore
from avialsync.ui.axis_nav import show_plot_exporter
from avialsync.ui.i18n import tr
from avialsync.ui.plot_crosshair import HoverCrosshair, redraw_measure_callouts
from avialsync.ui.plot_mode_helpers import prompt_manual_y_range, resolve_mode_hover_channel
from avialsync.ui.plot_modes import toggle_channel_pin
from avialsync.ui.plot_overlays import (
    PageTransform,
    redraw_annotations,
    redraw_gap_markers,
    redraw_identity_markers,
    redraw_measure_lines,
    redraw_segment_boundaries,
    show_context_menu,
    show_mode_context_menu,
)
from avialsync.ui.plot_row import Y_AUTO, Y_FIT_ONCE, Y_MANUAL, ChannelPlot, reveal_row_tools

if TYPE_CHECKING:
    from avialsync.ui.plot_pane import PlotPane

logger = logging.getLogger(__name__)
_HOVER_MIN_INTERVAL_S = 1.0 / 30.0


class PlotInteractionController:
    """Own page-local overlay state while delegating semantic actions to PlotPane."""

    def __init__(self, pane: PlotPane) -> None:
        self._pane_ref: ReferenceType[PlotPane] = ref(pane)
        self._extra_context_actions: list[QAction] = []
        self._blinker_predicate: Callable[[ChannelKey], bool] | None = None
        self._measure_a: float | None = None
        self._measure_b: float | None = None
        self._measure_a_lines: list[pg.InfiniteLine] = []
        self._measure_b_lines: list[pg.InfiniteLine] = []
        self._measure_callout_items: list[tuple[pg.PlotItem, object]] = []
        self._hover = HoverCrosshair()
        self._last_hovered_key: ChannelKey | None = None
        self._last_hover_at = 0.0
        self._pending_hover: tuple[str, Any, object] | None = None
        self._hover_timer = QTimer(pane)
        self._hover_timer.setSingleShot(True)
        self._hover_timer.timeout.connect(self._flush_pending_hover)
        self._annotation_store: AnnotationStore | None = None
        self._annotation_items: list[tuple[pg.PlotItem, object]] = []
        self._identity_events: dict[str, tuple[tuple[float, str], ...]] = {}
        self._identity_items: list[tuple[pg.PlotItem, Any]] = []
        self._segment_bounds: tuple[float, ...] = ()
        self._segment_bounds_arr: np.ndarray = np.empty(0, dtype=np.float64)
        self._segment_items: list[tuple[pg.PlotItem, Any]] = []
        self._gap_times: dict[ChannelKey | str, tuple[float, ...]] = {}

    @property
    def _pane(self) -> PlotPane:
        pane = self._pane_ref()
        if pane is None:
            raise RuntimeError("PlotPane has already been destroyed")
        return pane

    def shutdown(self) -> None:
        """Stop hover timers and release graphics item references before pane teardown."""
        self._pending_hover = None
        self._hover_timer.stop()
        self._hover.discard_items()
        self._extra_context_actions.clear()
        self._measure_a_lines.clear()
        self._measure_b_lines.clear()
        self._measure_callout_items.clear()
        self._annotation_items.clear()
        self._identity_items.clear()
        self._segment_items.clear()

    def set_context_actions(self, actions: list[QAction]) -> None:
        """Register shared QActions for the plot context menu."""
        self._extra_context_actions = list(actions)

    def set_blinker_predicate(self, predicate: Callable[[ChannelKey], bool] | None) -> None:
        """Register a predicate checking whether a channel drives a video stimulus blinker."""
        self._blinker_predicate = predicate

    def set_measure_a(self, time: float) -> None:
        """Place measurement pin A and publish a complete A/B interval."""
        self.set_measure_pins(time, self._measure_b)

    def set_measure_b(self, time: float) -> None:
        """Place measurement pin B and publish a complete A/B interval."""
        self.set_measure_pins(self._measure_a, time)

    def clear_measure(self) -> None:
        """Remove both measurement pins."""
        self.set_measure_pins(None, None)

    def set_measure_pins(
        self,
        t_a: float | None,
        t_b: float | None,
        *,
        emit_pins: bool = True,
    ) -> None:
        """Synchronize Measure A/B pins, normalizing linear past-to-future order when both exist."""
        if t_a is not None and t_b is not None and t_a > t_b:
            t_a, t_b = t_b, t_a
        had_measure = self._measure_a is not None or self._measure_b is not None
        if self._measure_a == t_a and self._measure_b == t_b:
            return
        self._measure_a = t_a
        self._measure_b = t_b
        self.redraw_measure_lines()
        if t_a is not None and t_b is not None:
            self._pane.measure_changed.emit(t_a, t_b)
        elif had_measure:
            self._pane.measure_cleared.emit()
        if emit_pins:
            self._pane.measure_pins_changed.emit(self._measure_a, self._measure_b)

    def _real_channels(self) -> list[ChannelPlot]:
        return [ch for ch in self._pane.channels if isinstance(ch, ChannelPlot)]

    def _mode_plots(self) -> list[pg.PlotItem]:
        if getattr(self._pane, "_view_mode", "stacked") == "stacked":
            return []
        mode_view = getattr(self._pane, "_mode_view", None)
        if mode_view is None or getattr(mode_view, "plot_item", None) is None:
            return []
        return [
            p_item
            for p_item in (mode_view.plot_item, *getattr(mode_view, "_extra_plots", ()))
            if p_item is not None
        ]

    def _overlay_targets(self) -> list[Any]:
        """Return stacked rows plus every Grouped / Overlaid / Heatmap band."""
        rows = self._real_channels()
        targets: list[Any] = list(rows)
        mode_plots = self._mode_plots()
        if mode_plots:
            has_visible = any(ch.visible for ch in rows)
            for p_item in mode_plots:
                targets.append(SimpleNamespace(plot_item=p_item, visible=has_visible))
        return targets

    def _on_dragged_measure_a(self, x_page: float) -> None:
        clamped = min(self._pane.window_duration, max(0.0, x_page))
        self.set_measure_a(self._pane.master_at(clamped))

    def _on_dragged_measure_b(self, x_page: float) -> None:
        clamped = min(self._pane.window_duration, max(0.0, x_page))
        self.set_measure_b(self._pane.master_at(clamped))

    def redraw_measure_lines(self) -> None:
        """Refresh measurement pins in the current shared page across all channels and bands."""
        self._measure_a_lines, self._measure_b_lines = redraw_measure_lines(
            self._overlay_targets(),
            self._measure_a,
            self._measure_b,
            self._pane._display_x,
            self._measure_a_lines,
            self._measure_b_lines,
            self._pane.palette(),
            on_move_a=self._on_dragged_measure_a,
            on_move_b=self._on_dragged_measure_b,
        )
        self._measure_callout_items = redraw_measure_callouts(
            self._real_channels(),
            self._measure_a,
            self._measure_b,
            self._pane.x_range,
            self._measure_callout_items,
            self._pane.palette(),
            mode_plots=self._mode_plots(),
        )

    def clear_hover(self) -> None:
        """Hide hover crosshair and notify listeners when pointer exits the plots."""
        self._pending_hover = None
        self._hover_timer.stop()
        if self._last_hovered_key is not None:
            self._last_hovered_key = None
            self._pane.hovered_channel_changed.emit(None)
        if self._hover.clear():
            self._pane.hover_time_changed.emit(None)

    def set_gap_markers(self, channel_id: ChannelKey | str, gap_times: list[float]) -> None:
        """Update stored gap evidence for one channel and redraw the page."""
        self.set_gap_markers_bulk({channel_id: gap_times})

    def set_gap_markers_bulk(
        self,
        markers_by_channel: (
            Mapping[ChannelKey, Sequence[float]]
            | Mapping[str, Sequence[float]]
            | Mapping[ChannelKey | str, Sequence[float]]
        ),
    ) -> None:
        """Update stored gap evidence for many channels with a single redraw."""
        if not markers_by_channel:
            return
        by_key: dict[ChannelKey, tuple[float, ...]] = {}
        by_name: dict[str, tuple[float, ...]] = {}
        for channel_id, gap_times in markers_by_channel.items():
            stored = tuple(gap_times)
            self._gap_times[channel_id] = stored
            if isinstance(channel_id, ChannelKey):
                by_key[channel_id] = stored
            else:
                by_name[channel_id] = stored
        matched = False
        for channel in self._pane.channels:
            key = channel.reader.key
            if key in by_key:
                channel.gap_times = by_key[key]
                matched = True
            elif channel.name in by_name:
                channel.gap_times = by_name[channel.name]
                matched = True
        if matched:
            self.redraw_gap_markers()

    def gap_times_for(self, key: ChannelKey, name: str) -> tuple[float, ...]:
        """Return queued gap evidence for a newly constructed row, if any."""
        if key in self._gap_times:
            return self._gap_times[key]
        return self._gap_times.get(name, ())

    def forget_gap_markers(self, key: ChannelKey) -> None:
        """Drop queued gap evidence for a removed source channel."""
        self._gap_times.pop(key, None)

    def clear_gap_markers(self) -> None:
        """Drop all queued gap evidence when clearing sources."""
        self._gap_times.clear()

    def _page_transform(self) -> PageTransform | None:
        start = self._pane.sweep_start
        duration = self._pane.window_duration
        if start is None or duration < 0.0:
            return None
        warp = self._pane._warp
        return PageTransform(
            sweep_start=start,
            window_duration=duration,
            warp=warp,
            master_lo=warp.to_master(start - 1e-7),
            master_hi=warp.to_master(start + duration + 1e-7),
        )

    def redraw_gap_markers(self) -> None:
        """Refresh all visible gap evidence."""
        redraw_gap_markers(
            self._real_channels(),
            self._pane._display_x,
            self._pane.palette(),
            page=self._page_transform(),
        )

    def set_identity_events(self, source_id: str, events: list[tuple[float, str]]) -> None:
        """Show accepted flips from one source on that source's plot rows."""
        self._identity_events[source_id] = tuple(sorted(events, key=lambda item: item[0]))
        self.redraw_identity_markers()

    def redraw_identity_markers(self) -> None:
        """Refresh page-local flip boundaries from the accepted event store."""
        self._identity_items = redraw_identity_markers(
            self._real_channels(),
            self._identity_events,
            self._pane._display_x,
            self._pane.palette(),
            self._identity_items,
            page=self._page_transform(),
        )

    def set_segment_boundaries(self, times: list[float]) -> None:
        """Mark where the recording's trials meet, on every plot row."""
        self._segment_bounds_arr = np.sort(np.asarray(times, dtype=np.float64))
        self._segment_bounds = tuple(float(t) for t in self._segment_bounds_arr)
        self.redraw_segment_boundaries()

    def redraw_segment_boundaries(self) -> None:
        """Draw the trial boundaries that fall on the visible page."""
        if len(self._segment_bounds_arr) == 0 and not self._segment_items:
            return
        self._segment_items = redraw_segment_boundaries(
            self._overlay_targets(),
            self._segment_bounds_arr,
            self._pane._display_x,
            self._pane.palette(),
            self._segment_items,
            page=self._page_transform(),
        )

    def set_annotation_store(self, store: AnnotationStore) -> None:
        """Subscribe to authoritative annotation changes once."""
        self._annotation_store = store
        store.changed.connect(self.redraw_annotations)
        self.redraw_annotations()

    def redraw_annotations(self) -> None:
        """Refresh page-local annotation graphics."""
        store = self._annotation_store
        self._annotation_items = redraw_annotations(
            self._overlay_targets(),
            store,
            self._pane._display_x,
            self._pane.x_range,
            self._annotation_items,
            master_at=self._pane.master_at,
            x_of=self._pane.x_of,
            on_marker_moved=store.set_span if store is not None else None,
            page=self._page_transform(),
        )

    def redraw_page_overlays(self) -> None:
        """Refresh overlays whose X coordinates depend on the current page."""
        self.redraw_gap_markers()
        self.redraw_measure_lines()
        self.redraw_annotations()
        self.redraw_identity_markers()
        self.redraw_segment_boundaries()

    def _schedule_hover(self, kind: str, scene_pos: Any, scene: object = None) -> bool:
        """Return True when due to run immediately; otherwise arm a trailing 30 Hz timer."""
        now = _elapsed()
        remaining = _HOVER_MIN_INTERVAL_S - (now - self._last_hover_at)
        if remaining <= 0.001:
            self._pending_hover = None
            self._hover_timer.stop()
            self._last_hover_at = now
            return True
        self._pending_hover = (kind, scene_pos, scene)
        if not self._hover_timer.isActive():
            self._hover_timer.start(max(1, int(remaining * 1000.0)))
        return False

    def _flush_pending_hover(self) -> None:
        pending = self._pending_hover
        self._pending_hover = None
        if pending is None or self._pane_ref() is None:
            return
        self._last_hover_at = _elapsed()
        kind, scene_pos, scene = pending
        if kind == "mode":
            self._apply_mode_moved(scene_pos)
        else:
            self._apply_scene_moved(scene_pos, scene)

    def on_scene_moved(self, scene_pos: Any, scene: object = None) -> None:
        """Reveal row tools and update synchronized hover crosshair on pointer motion."""
        if self._schedule_hover("scene", scene_pos, scene):
            self._apply_scene_moved(scene_pos, scene)

    def _apply_scene_moved(self, scene_pos: Any, scene: object = None) -> None:
        scene_rows = [
            ch for ch in self._pane.channels if scene is None or ch.plot_item.scene() is scene
        ]
        reveal_row_tools(scene_rows, float(scene_pos.y()))
        if self._pane.sweep_start is None or self._pane.window_duration <= 0:
            return
        hovered = next(
            (
                candidate
                for candidate in scene_rows
                if candidate.visible
                and not candidate.culled
                and candidate.plot_item.vb.sceneBoundingRect().contains(scene_pos)
            ),
            None,
        )
        if hovered is None:
            self.clear_hover()
            return
        if hovered.reader.key != self._last_hovered_key:
            self._last_hovered_key = hovered.reader.key
            self._pane.hovered_channel_changed.emit(hovered.reader.key)
        x_page = float(hovered.plot_item.vb.mapSceneToView(scene_pos).x())
        x_clamped = min(self._pane.window_duration, max(0.0, x_page))
        t_master = self._pane.master_at(x_clamped)
        self._hover.update(self._pane.channels, hovered, x_clamped, t_master, self._pane.palette())
        self._pane.hover_time_changed.emit(t_master)

    def on_scene_clicked(self, event: Any, scene: object = None) -> None:
        """Seek on left-clicks and show actions for right-clicks in visible rows."""
        self._pane.setFocus(Qt.FocusReason.MouseFocusReason)
        nav = getattr(self._pane, "_navigator", None)
        if nav is not None and nav.suppress_click:
            nav.suppress_click = False
            return
        if self._pane.sweep_start is None:
            return
        scene_pos = event.scenePos()
        channel = next(
            (
                candidate
                for candidate in self._pane.channels
                if candidate.visible
                and not candidate.culled
                and (scene is None or candidate.plot_item.scene() is scene)
                and candidate.plot_item.vb.sceneBoundingRect().contains(scene_pos)
            ),
            None,
        )
        if channel is None:
            return
        if event.button() == Qt.MouseButton.LeftButton:
            mods = (
                event.modifiers() if hasattr(event, "modifiers") else Qt.KeyboardModifier.NoModifier
            )
            if bool(mods & Qt.KeyboardModifier.ShiftModifier):
                return
            view_pos = channel.plot_item.vb.mapSceneToView(scene_pos)
            self._pane.seek_requested.emit(self._pane.master_at(float(view_pos.x())))
            event.accept()
            return
        if event.button() != Qt.MouseButton.RightButton:
            return
        is_blinker = (
            bool(self._blinker_predicate(channel.reader.key))
            if callable(self._blinker_predicate)
            else False
        )
        choice = show_context_menu(
            event,
            channel,
            self._pane.master_at,
            self._extra_context_actions,
            is_blinker_selected=is_blinker,
        )
        if choice is not None:
            self._apply_context_choice(choice, channel)
            event.accept()

    def _apply_context_choice(self, choice: Any, channel: Any) -> None:
        target: ChannelKey | str = (
            choice.channel_key if choice.channel_key is not None else choice.channel_id
        )
        if choice.action == "annotate":
            self._pane.annotate_at_requested.emit(choice.time)
        elif choice.action == "measure_a":
            self.set_measure_a(choice.time)
        elif choice.action == "measure_b":
            self.set_measure_b(choice.time)
        elif choice.action == "clear_measure":
            self.clear_measure()
        elif choice.action == "fit_y":
            self._pane.set_channel_y_mode(target, Y_FIT_ONCE)
        elif choice.action == "auto_y":
            self._pane.set_channel_y_mode(target, Y_AUTO)
        elif choice.action == "hold_y":
            self._pane.set_channel_y_mode(target, Y_MANUAL)
        elif choice.action == "set_y_range":
            self._pane.prompt_channel_y_range(channel)
        elif choice.action == "pin":
            toggle_channel_pin(self._pane, target)
        elif choice.action == "toggle_blinker" and isinstance(target, ChannelKey):
            self._pane.blinker_toggle_requested.emit(target)
        elif choice.action == "export":
            show_plot_exporter(channel.plot_item)
        elif choice.action == "hide":
            self._pane.hide_channel_row(target)

    def on_mode_moved(self, scene_pos: Any) -> None:
        """Update synchronized hover hairline over the Overlaid / Heatmap canvas."""
        if self._schedule_hover("mode", scene_pos):
            self._apply_mode_moved(scene_pos)

    def _apply_mode_moved(self, scene_pos: Any) -> None:
        mode_plots = self._mode_plots()
        if not mode_plots or self._pane.sweep_start is None or self._pane.window_duration <= 0:
            return
        hit = next(
            (p_item for p_item in mode_plots if p_item.vb.sceneBoundingRect().contains(scene_pos)),
            None,
        )
        if hit is None:
            self.clear_hover()
            return
        view_pt = hit.vb.mapSceneToView(scene_pos)
        x_page = float(view_pt.x())
        x_clamped = min(self._pane.window_duration, max(0.0, x_page))
        t_master = self._pane.master_at(x_clamped)
        visible = [ch for ch in self._real_channels() if ch.visible]
        hovered = resolve_mode_hover_channel(
            self._pane._mode_view, visible, hit, float(view_pt.y()), t_master
        )
        new_key = hovered.reader.key if hovered is not None else None
        if new_key != self._last_hovered_key:
            self._last_hovered_key = new_key
            self._pane.hovered_channel_changed.emit(new_key)
        targets = self._overlay_targets()
        self._hover.update(
            targets,
            hovered,
            x_clamped,
            t_master,
            self._pane.palette(),
            host_plot=hit,
            show_name=True,
        )
        self._pane.hover_time_changed.emit(t_master)

    def on_mode_context_menu(self, event: Any) -> None:
        """Show time-axis and channel context menu on Grouped / Overlaid / Heatmap canvas."""
        mode_plots = self._mode_plots()
        if not mode_plots or self._pane.sweep_start is None:
            return
        scene_pos = event.scenePos()
        target_plot = next(
            (p_item for p_item in mode_plots if p_item.vb.sceneBoundingRect().contains(scene_pos)),
            mode_plots[0],
        )
        view_pt = target_plot.vb.mapSceneToView(scene_pos)
        x_clamped = min(self._pane.window_duration, max(0.0, float(view_pt.x())))
        t_master = self._pane.master_at(x_clamped)
        visible = [ch for ch in self._real_channels() if ch.visible]
        mode_view = self._pane._mode_view
        hovered = resolve_mode_hover_channel(
            mode_view, visible, target_plot, float(view_pt.y()), t_master
        )
        band_info = mode_view.band_info_for_plot(target_plot)
        is_heatmap = (band_info is not None and band_info[0] == "heatmap") or (
            band_info is None and mode_view.mode == "heatmap"
        )
        is_blinker = (
            bool(self._blinker_predicate(hovered.reader.key))
            if (hovered is not None and callable(self._blinker_predicate))
            else False
        )
        choice = show_mode_context_menu(
            event,
            target_plot,
            self._pane.master_at,
            self._extra_context_actions,
            channel=hovered,
            is_heatmap_band=is_heatmap,
            percentile_clip=mode_view.heatmap_percentile_clip,
            is_blinker_selected=is_blinker,
        )
        if choice is not None:
            self._apply_mode_context_choice(choice, target_plot, hovered)
            event.accept()

    def _apply_mode_context_choice(
        self, choice: Any, target_plot: pg.PlotItem, hovered: ChannelPlot | None
    ) -> None:
        if choice.action in ("annotate", "measure_a", "measure_b", "clear_measure"):
            self._apply_context_choice(choice, hovered)
        elif choice.action in ("pin", "toggle_blinker", "hide") and hovered is not None:
            self._apply_context_choice(choice, hovered)
        elif choice.action == "export":
            show_plot_exporter(target_plot)
        elif choice.action == "fit_y":
            self._pane.fit_all_y()
        elif choice.action == "set_y_range":
            y_lo, y_hi = target_plot.vb.viewRange()[1]
            res = prompt_manual_y_range(self._pane, tr("Combined Plot"), (float(y_lo), float(y_hi)))
            if res is not None:
                self._pane._mode_view.set_plot_manual_y_range(target_plot, res)
        elif choice.action in ("scale_percentile", "scale_minmax"):
            self._pane._mode_view.set_heatmap_percentile_clip(choice.action == "scale_percentile")
            self._pane._refresh_mode_view()
