"""Channel-coloured stimulus TTL blinker selection, live evaluation, and menu helpers."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QBrush, QColor, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import QMenu

from avialsync.core.channel_reader import ChannelKey
from avialsync.core.commands import SetStimulusBlinkersCommand
from avialsync.core.settings_schema import setting_for
from avialsync.engine.blinker_render import (
    GridBlinker,
    draw_blinker_circles,
    is_ttl_active,
    sample_reader_active,
)
from avialsync.engine.export_worker import ReaderReference
from avialsync.ui.app_settings import settings_revision
from avialsync.ui.i18n import tr
from avialsync.ui.preferences_dialog import read_setting
from avialsync.ui.theme import swatch_outline_color, trace_color

if TYPE_CHECKING:
    from avialsync.ui.main_window import MainWindow
    from avialsync.ui.plot_row import ChannelPlot

__all__ = [
    "GridBlinker",
    "StimulusBlinkerStore",
    "active_blinkers_at",
    "blinker_settings",
    "channel_rgb",
    "channel_rgb_for_reference",
    "clear_channel_blinkers",
    "draw_blinker_circles",
    "grid_blinkers_for_window",
    "invalidate_blinker_settings_cache",
    "is_ttl_active",
    "populate_blinker_menu",
    "sample_reader_active",
    "sync_blinker_source",
    "toggle_channel_blinker",
]

_cached_revision: int = -1
_cached_threshold: float | None = None
_cached_active_low: bool | None = None


def invalidate_blinker_settings_cache() -> None:
    """Drop cached blinker settings so the next paint re-reads updated preferences."""
    global _cached_revision, _cached_threshold, _cached_active_low
    _cached_revision = -1
    _cached_threshold = None
    _cached_active_low = None


def blinker_settings() -> tuple[float, bool]:
    """Return ``(threshold, active_low)`` cached per settings revision off the paint path."""
    global _cached_revision, _cached_threshold, _cached_active_low
    rev = settings_revision()
    if rev != _cached_revision or _cached_threshold is None or _cached_active_low is None:
        thresh_setting = setting_for("overlays/stimulus_blinker_threshold")
        invert_setting = setting_for("overlays/stimulus_blinker_active_low")
        _cached_threshold = (
            float(read_setting(thresh_setting)) if thresh_setting is not None else 0.5
        )
        _cached_active_low = (
            bool(read_setting(invert_setting)) if invert_setting is not None else False
        )
        _cached_revision = rev
    return _cached_threshold, _cached_active_low


class StimulusBlinkerStore:
    """Ordered session store of ``(source_id, channel_name)`` traces driving video blinkers."""

    def __init__(self) -> None:
        self._channels: list[tuple[str, str]] = []
        self._observers: list[Callable[[], None]] = []

    def observe(self, callback: Callable[[], None]) -> None:
        """Notify *callback* whenever selected blinker channels change."""
        self._observers.append(callback)

    def _notify(self) -> None:
        for callback in list(self._observers):
            callback()

    def channels(self) -> tuple[tuple[str, str], ...]:
        """Return selected ``(source_id, channel)`` pairs in selection order."""
        return tuple(self._channels)

    @staticmethod
    def _pair(key: ChannelKey | tuple[str, str]) -> tuple[str, str]:
        if isinstance(key, ChannelKey):
            return (str(key.source_id), str(key.channel_id))
        return (str(key[0]), str(key[1]))

    def is_selected(self, key: ChannelKey | tuple[str, str]) -> bool:
        """Whether *key* currently drives an on-video stimulus blinker."""
        return self._pair(key) in self._channels

    def set_selected(self, key: ChannelKey | tuple[str, str], selected: bool) -> bool:
        """Add or remove *key*; return whether anything changed."""
        pair = self._pair(key)
        present = pair in self._channels
        if selected and not present:
            self._channels.append(pair)
            self._notify()
            return True
        if not selected and present:
            self._channels.remove(pair)
            self._notify()
            return True
        return False

    def snapshot(self) -> tuple[tuple[str, str], ...]:
        """Return an immutable snapshot for undo/redo commands."""
        return tuple(self._channels)

    def apply_snapshot(self, channels: Sequence[tuple[str, str]]) -> None:
        """Replace selected channels from a command snapshot."""
        cleaned: list[tuple[str, str]] = []
        for src, ch in channels:
            pair = (str(src), str(ch))
            if pair[1] and pair not in cleaned:
                cleaned.append(pair)
        if cleaned == self._channels:
            return
        self._channels = cleaned
        self._notify()

    def clear(self) -> None:
        """Remove all selected blinker channels."""
        if not self._channels:
            return
        self._channels.clear()
        self._notify()

    def forget_source(self, source_id: str) -> None:
        """Remove any selected blinker channels owned by an unloaded *source_id*."""
        target = str(source_id)
        remaining = [pair for pair in self._channels if pair[0] != target]
        if len(remaining) == len(self._channels):
            return
        self._channels = remaining
        self._notify()

    def to_list(self) -> list[dict[str, str]]:
        """Serialise for ``SessionState.stimulus_blinkers``."""
        return [{"source_id": src, "channel": ch} for src, ch in self._channels]

    def load(self, raw: object) -> None:
        """Restore from ``SessionState.stimulus_blinkers``."""
        if not isinstance(raw, list):
            self.clear()
            return
        restored: list[tuple[str, str]] = []
        for item in raw:
            if isinstance(item, dict) and item.get("channel"):
                pair = (str(item.get("source_id", "")), str(item["channel"]))
                if pair not in restored:
                    restored.append(pair)
        if restored != self._channels:
            self._channels = restored
            self._notify()

    def relink(self, relink_map: Mapping[str, str]) -> None:
        """Remap ``source_id`` paths when session files were relocated."""
        if not relink_map or not self._channels:
            return
        remapped: list[tuple[str, str]] = []
        for src, ch in self._channels:
            pair = (relink_map.get(src, src), ch)
            if pair not in remapped:
                remapped.append(pair)
        if remapped != self._channels:
            self._channels = remapped
            self._notify()


def channel_rgb(window: MainWindow, channel: ChannelPlot) -> tuple[int, int, int]:
    """Return the exact RGB colour ``PlotPane`` uses to draw *channel*."""
    col = trace_color(window.plot_pane.palette(), channel.color_index)
    return (col.red(), col.green(), col.blue())


def channel_rgb_for_reference(
    window: MainWindow, reference: ReaderReference
) -> tuple[int, int, int]:
    """Resolve the plotted RGB trace colour for *reference*."""
    for ch in window.plot_pane.channels:
        if (ch.reader.cache_dir, ch.reader.channel_id) == (
            reference.cache_dir,
            reference.channel_id,
        ):
            return channel_rgb(window, ch)
    col = trace_color(window.plot_pane.palette(), 0)
    return (col.red(), col.green(), col.blue())


def active_blinkers_at(window: MainWindow, t_master: float) -> list[tuple[int, int, int]]:
    """Return active stimulus blinker RGB colours at *t_master* in selection order."""
    selected = window.stimulus_blinkers.channels()
    if not selected:
        return []
    threshold, active_low = blinker_settings()
    by_key = {(ch.reader.source_id, ch.name): ch for ch in window.plot_pane.channels}
    colors: list[tuple[int, int, int]] = []
    for pair in selected:
        ch = by_key.get(pair)
        if ch is not None and sample_reader_active(
            ch.reader, t_master, threshold, active_low=active_low
        ):
            colors.append(channel_rgb(window, ch))
    return colors


def sync_blinker_source(window: MainWindow) -> None:
    """Install the live blinker callback only while at least one channel is selected."""
    grid = getattr(window, "video_grid", None)
    if grid is None:
        return
    if window.stimulus_blinkers.channels():
        grid.set_blinker_source(lambda t: active_blinkers_at(window, t))
        clock = getattr(window, "clock", None)
        if clock is not None:
            grid.set_master_time(clock.state.t)
    else:
        grid.set_blinker_source(None)


def grid_blinkers_for_window(window: MainWindow) -> tuple[GridBlinker, ...]:
    """Snapshot worker-safe :class:`GridBlinker` specs for selected blinker channels."""
    selected = window.stimulus_blinkers.channels()
    if not selected:
        return ()
    threshold, active_low = blinker_settings()
    by_key = {(ch.reader.source_id, ch.name): ch for ch in window.plot_pane.channels}
    specs: list[GridBlinker] = []
    for pair in selected:
        ch = by_key.get(pair)
        if ch is not None:
            specs.append(
                GridBlinker(
                    reference=ReaderReference.from_reader(ch.reader),
                    color=channel_rgb(window, ch),
                    threshold=threshold,
                    active_low=active_low,
                )
            )
    return tuple(specs)


def toggle_channel_blinker(window: MainWindow, key: ChannelKey) -> None:
    """Toggle *key* as an on-video stimulus blinker and record on the undo stack."""
    before = window.stimulus_blinkers.snapshot()
    now_on = not window.stimulus_blinkers.is_selected(key)
    if not window.stimulus_blinkers.set_selected(key, now_on):
        return
    after = window.stimulus_blinkers.snapshot()
    window._record(SetStimulusBlinkersCommand(before=before, after=after))


def clear_channel_blinkers(window: MainWindow) -> None:
    """Clear all selected stimulus blinker channels as one undoable command."""
    before = window.stimulus_blinkers.snapshot()
    if not before:
        return
    window.stimulus_blinkers.clear()
    window._record(SetStimulusBlinkersCommand(before=before, after=()))


def _swatch_icon(rgb: tuple[int, int, int]) -> QIcon:
    pixmap = QPixmap(14, 14)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    try:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setPen(swatch_outline_color())
        painter.setBrush(QBrush(QColor(*rgb)))
        painter.drawEllipse(QRectF(1.5, 1.5, 11.0, 11.0))
    finally:
        painter.end()
    return QIcon(pixmap)


def populate_blinker_menu(window: MainWindow, menu: QMenu) -> None:
    """Populate *menu* with checkable channel items coloured by their plotted trace."""
    menu.clear()
    menu.setToolTipsVisible(True)
    channels = list(window.plot_pane.channels)
    if not channels:
        empty = menu.addAction(tr("Load a time-series or TTL source to pick blinker channels"))
        empty.setEnabled(False)
        return
    multi_source = len({ch.reader.source_id for ch in channels}) > 1
    for ch in channels:
        key = ch.reader.key
        src_name = Path(ch.reader.source_id).name if ch.reader.source_id else ""
        title = f"{src_name} — {ch.name}" if (multi_source and src_name) else ch.name
        act = menu.addAction(_swatch_icon(channel_rgb(window, ch)), title)
        act.setCheckable(True)
        act.setChecked(window.stimulus_blinkers.is_selected(key))
        act.setToolTip(
            tr(
                "Blink a circle in {name}'s trace colour at the top-left of videos "
                "and exports while this signal is high"
            ).format(name=ch.name)
        )
        act.triggered.connect(
            lambda _checked=False, target=key: toggle_channel_blinker(window, target)
        )
    menu.addSeparator()
    clear_act = menu.addAction(tr("Clear All Stimulus Blinkers"))
    clear_act.setEnabled(bool(window.stimulus_blinkers.channels()))
    clear_act.setToolTip(tr("Turn off stimulus blinkers for every plotted channel"))
    clear_act.triggered.connect(lambda: clear_channel_blinkers(window))
