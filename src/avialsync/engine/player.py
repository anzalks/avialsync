"""Player orchestrator."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

import numpy as np
from PySide6.QtCore import QObject, Qt, QTimer

from avialsync.core.timeline import MasterClock
from avialsync.core.trials import TimeWarp
from avialsync.engine.seeker import SeekGroup

#: Co-exposure window across synchronized cameras (1 ms): absorbs container
#: timebase rounding (e.g. Matroska's 1 ms grid vs MP4's 90 kHz grid) and
#: sub-millisecond hardware trigger / linear-fit residuals while staying well
#: below even a 500 fps camera's 2 ms frame interval.
_COEXPOSURE_TOLERANCE_S = 1e-3

if TYPE_CHECKING:
    # Layering: the engine must not depend on the UI at module scope, or
    # `engine` cannot be imported headlessly.  These names
    # are used purely as annotations, so deferring them costs nothing.
    from avialsync.ui.imaging_pane import ImagingPane
    from avialsync.ui.plot_pane import PlotPane
    from avialsync.ui.readout_panel import ReadoutPanel
    from avialsync.ui.tracking_3d_pane import Tracking3DPane
    from avialsync.ui.transport import Transport
    from avialsync.ui.video_grid import VideoGrid
    from avialsync.ui.video_pane import VideoPane

logger = logging.getLogger(__name__)

#: Presentation refresh rate for text/pose consumers.  The master clock still
#: ticks at 60 Hz; only label formatting and pose resampling are throttled.
#: 20 Hz is above the rate at which a person can read a changing number and
#: leaves two thirds of every 60 Hz tick budget for decoding and painting.
_PRESENTATION_HZ = 20.0
_PRESENTATION_INTERVAL_S = 1.0 / _PRESENTATION_HZ

#: Playback timing samples ``time.perf_counter`` and never ``time.monotonic``.
#: Through Python 3.12 — and this project pins ``<3.13`` — ``time.monotonic`` on
#: Windows is ``GetTickCount64``, which steps 15.625 ms at a time.  That is not
#: *coarser* than the 16 ms tick — it is a shade finer, which is exactly why
#: the number looks harmless — but it is the same *size*, and a clock only
#: measures intervals it is far finer than.  At 16 / 15.625 = 1.024 every tick
#: spans one step or two, so :meth:`MasterClock.advance` is handed 15.625 ms or
#: 31.25 ms and never the ~16 ms that actually elapsed: the playhead dawdles at
#: 0.94x, then leaps at 1.88x, while the wall clock runs evenly.
#: Raising the system timer resolution does not help — ``timeBeginPeriod`` moves
#: the interrupt, not ``GetTickCount64``'s published tick.
#: ``perf_counter`` is ``QueryPerformanceCounter`` there (~100 ns) and is
#: monotonic on every platform we ship, the only property ``advance`` needs.
#: CPython gave ``monotonic`` the same clock in 3.13 (gh-88494); we cannot wait.
_now = time.perf_counter


def _local_master_period(pane: object, source_t: float) -> float:
    """Return *pane*'s local frame period in master seconds near *source_t*, or ``0.0``."""
    frame_times = getattr(pane, "_frame_times", None)
    time_map = getattr(pane, "time_map", None)
    if not isinstance(frame_times, np.ndarray) or len(frame_times) < 2 or time_map is None:
        return 0.0
    idx = max(
        1, min(int(np.searchsorted(frame_times, source_t, side="left")), len(frame_times) - 1)
    )
    t0 = float(time_map.to_master(float(frame_times[idx - 1])))
    t1 = float(time_map.to_master(float(frame_times[idx])))
    return abs(t1 - t0)


def _coexposed_ceiling(
    panes: list[VideoPane],
    anchor_pane: object | None,
    anchor: float,
    current_t: float,
    direction: int,
) -> float:
    """Lift *anchor* across co-exposed same-rate sibling camera frames within 1 ms."""
    anchor_map = getattr(anchor_pane, "time_map", None) if anchor_pane is not None else None
    anchor_period = (
        _local_master_period(anchor_pane, float(anchor_map.to_source(anchor)))
        if anchor_map is not None
        else 0.0
    )
    ceiling = anchor
    limit = anchor + _COEXPOSURE_TOLERANCE_S
    for pane in panes:
        if pane is anchor_pane:
            continue
        frame_times = getattr(pane, "_frame_times", None)
        time_map = getattr(pane, "time_map", None)
        if not isinstance(frame_times, np.ndarray) or len(frame_times) == 0 or time_map is None:
            continue
        source_anchor = float(time_map.to_source(anchor))
        if anchor_period > 0.0:
            sibling_period = _local_master_period(pane, source_anchor)
            if sibling_period > 0.0 and (
                abs(sibling_period - anchor_period) > 0.05 * max(sibling_period, anchor_period)
            ):
                continue
        start_idx = max(0, int(np.searchsorted(frame_times, source_anchor, side="left")) - 1)
        stop_idx = min(len(frame_times), start_idx + 4)
        for idx in range(start_idx, stop_idx):
            master_pts = float(time_map.to_master(float(frame_times[idx])))
            if anchor < master_pts < limit and (direction > 0 or master_pts < current_t - 1e-9):
                ceiling = max(ceiling, master_pts)
    return ceiling


class Player(QObject):
    """Coordinates playback between UI and MasterClock.

    There is no drift correction here, and there must not be one again.  The
    whole apparatus this class used to carry — per-pane residual estimates, a
    smoothing filter, a hysteresis counter, and a quantised speed-nudge grid —
    existed because libmpv ran its own clock and the app could only watch it and
    nudge.  The app now decodes, so it *is* the clock: every tick asks each pane
    for the frame containing master ``t``, and a pane that is slow shows an
    older frame for one tick rather than sliding out of sync.  Sync is exact by
    construction.
    """

    #: Default at class scope so bare ``Player.__new__(Player)`` test harnesses work.
    _loop_ab_enabled: bool = True

    def __init__(
        self,
        clock: MasterClock,
        video_grid: VideoGrid,
        plot_pane: PlotPane,
        transport: Transport,
        parent: QObject | None = None,
        *,
        tracking_3d_pane: Tracking3DPane | None = None,
        imaging_pane: ImagingPane | None = None,
    ):
        super().__init__(parent)
        self.clock = clock
        self.video_grid = video_grid
        self.plot_pane = plot_pane
        self.transport = transport
        self.tracking_3d_pane = tracking_3d_pane
        self.imaging_pane = imaging_pane
        self._readout_panel: ReadoutPanel | None = None
        #: The camera a frame step follows when the user has chosen one.
        self.step_reference: Callable[[], VideoPane | None] | None = None
        self.seeker = SeekGroup(self.video_grid.panes)

        self._timer = QTimer(self)
        # 1000 // 60 is 16 ms, so this is 62.5 Hz rather than 60 -- the extra
        # 2.5 Hz is harmless (the clock integrates real elapsed time, it does
        # not count ticks) but the arithmetic is worth not rediscovering.
        self._timer.setInterval(1000 // 60)  # 16 ms
        self._timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._timer.timeout.connect(self._on_tick)
        self.video_grid.displayed_panes_changed.connect(self._on_displayed_panes_changed)

        self._playing_pane_ids: set[int] = set()
        self._displayed_pane_ids = {id(pane) for pane in self.video_grid.visible_panes()}
        # Presentation consumers are rate-limited independently of the clock.
        self._last_presentation_at = 0.0

        # A/B loop state
        self._ab_in: float | None = None
        self._ab_out: float | None = None
        self._loop_ab_enabled: bool = True

        # Connect transport signals
        self.transport.play_toggled.connect(self.set_playing)
        self.transport.seek_requested.connect(self.seek)
        self.transport.rate_changed.connect(self.set_rate)
        direction_signal = getattr(self.transport, "direction_changed", None)
        if direction_signal is not None:
            direction_signal.connect(self.set_direction)
        self.transport.frame_step_requested.connect(self.step_frame)
        self.transport.ab_loop_changed.connect(self.set_ab_loop)

        # We keep track of manual scrubbing state so the clock doesn't advance
        self._is_scrubbing = False

        # Coalescing: newest pending keyframe-seek target during drag; flushed when seeker settles
        self._pending_scrub_t: float | None = None
        self._last_burst_step_at = 0.0
        self._burst_settle_timer = QTimer(self)
        self._burst_settle_timer.setSingleShot(True)
        self._burst_settle_timer.setInterval(60)
        self._burst_settle_timer.timeout.connect(self._flush_burst_presentation)

    def start(self) -> None:
        self._timer.start()

    def stop(self) -> None:
        """Stop UI ticks before the owning window tears down its panes.

        Teardown only, and one-way: ``start`` is called once, by
        ``MainWindow.__init__``. Anything that means "stop playing but stay
        usable" wants :meth:`reset` instead.
        """
        self._timer.stop()
        self.reset()

    def reset(self) -> None:
        """Return to a paused, idle playhead while staying live.

        The 60 Hz tick is the only caller of ``MasterClock.advance``, so a
        session reset that used :meth:`stop` killed playback for the rest of
        the process: `set_playing` still marked the clock playing and the
        transport still showed a playing state, but nothing ever moved the
        playhead again. Pressing Space after clearing a session and dropping
        new files did nothing at all, and neither did clicking.

        ``_is_scrubbing`` is cleared for the same reason it would be after a
        drag ends: left true through a reset it gates ``advance`` just as
        effectively as a stopped timer.
        """
        self.clock.pause()
        self.clock.set_direction(1)
        self._pending_scrub_t = None
        self._burst_settle_timer.stop()
        self._playing_pane_ids.clear()
        self._is_scrubbing = False
        self.plot_pane.set_scrubbing(False)
        self.plot_pane.set_playing(False)
        self.transport.set_playing(False)

    def set_playing(self, playing: bool) -> None:
        self.plot_pane.set_playing(playing)
        if playing:
            # Wrap around when starting at the active boundary
            current_t = self.clock.state.t
            bounds = self.transport.bounds
            end_t = (
                bounds[1] if (not self._loop_ab_enabled or self._ab_out is None) else self._ab_out
            )
            start_t = (
                bounds[0] if (not self._loop_ab_enabled or self._ab_in is None) else self._ab_in
            )

            if self.clock.state.direction < 0:
                if current_t <= start_t + 0.05:
                    self.seek(end_t, exact=True)
            elif current_t >= end_t - 0.05:
                self.seek(start_t, exact=True)

            self.clock.play()
            self._update_pane_footage(self.clock.state.t)
        else:
            self.clock.pause()
            for pane in self.video_grid.panes:
                pane.pause()
            self._playing_pane_ids.clear()
            # Pause on accepted frame-trigger evidence, then decode that frame exactly.
            self.seek(self.clock.state.t, exact=True)

        self.transport.set_playing(playing)

    def play(self) -> None:
        """Start playback for programmatic callers such as the demo launcher."""
        self.set_playing(True)

    def _flush_burst_presentation(self) -> None:
        """Flush exact UI presentation once a held arrow-key repeat burst settles."""
        self._update_timeline_views(self.clock.state.t, _now(), force=True)

    def _consume_burst_force_flag(self, now: float) -> bool:
        """Return True on the leading press of a key burst, throttling rapid repeats."""
        in_burst = (now - self._last_burst_step_at) < 0.055
        self._last_burst_step_at = now
        if in_burst:
            self._burst_settle_timer.start()
            return False
        self._burst_settle_timer.stop()
        return True

    def seek(
        self,
        t: float,
        exact: bool = True,
        *,
        snap_to_evidence: bool = True,
        force_presentation: bool = True,
    ) -> None:
        """Seek with exact decoding and optional snapping to accepted frame evidence.

        A frame/sample step already names its own evidence-backed instant; it must
        bypass generic snapping or another camera can send it back to the same frame.
        """
        self._is_scrubbing = not exact
        self.plot_pane.set_scrubbing(not exact)
        if exact and snap_to_evidence:
            t = self._snap_to_frame_evidence(t)
        was_playing = self.clock.state.playing
        self.clock.seek(t)
        now = _now()
        if was_playing and self.clock.state.playing:
            # Re-anchor monotonic clock immediately so continuous Shift+arrow jumps
            # during active playback never starve _on_tick clock advancement.
            self.clock.advance(now)

        # Coalesce fast keyframe seeks: if a seek is already in flight and this
        # is a non-exact (drag) seek, remember only the newest target and skip
        # dispatching a new SeekTask — _on_tick will flush it once seeker settles.
        self.seeker.panes = self._update_pane_footage(t)
        if not exact and not self.seeker.is_settled():
            self._pending_scrub_t = t
        else:
            self._pending_scrub_t = None
            self.seeker.seek(t, exact=exact)

        # Update UI instantly (cursor + readout follow live during drag)
        self._update_timeline_views(self.clock.state.t, now, force=force_presentation)

    def jump_relative(self, delta: float) -> None:
        """Jump relative to the current playhead, scaling by playback rate while playing."""
        state = self.clock.state
        step = delta * max(1.0, state.rate) if state.playing else delta
        low, high = state.bounds
        target = max(low, min(high, state.t + step))
        force = self._consume_burst_force_flag(_now())
        self.seek(
            target,
            exact=True,
            snap_to_evidence=not state.playing,
            force_presentation=force,
        )

    def _snap_to_frame_evidence(self, t_master: float) -> float:
        """Use the first active exact mapping as the reference frame clock.

        This is evidence-based sync, not decoder plumbing: when a
        camera's per-frame trigger mapping has been accepted, an exact seek
        lands the *master clock* on a real trigger instant, so an annotation
        records the time the frame was exposed rather than wherever the
        scrubber happened to stop. It survives the PyAV migration untouched —
        MIGRATION_PYAV.md step 5 listed it for deletion alongside the drift
        machinery, but it never had anything to do with chasing libmpv's clock.
        """
        for pane in self.video_grid.visible_panes():
            if not pane.has_footage_at_master(t_master):
                continue
            if getattr(pane.time_map, "has_exact_mapping", False) is True:
                return float(pane.time_map.snap_master_time(t_master))
        return t_master

    def set_rate(self, rate: float) -> None:
        self.clock.set_rate(rate)

    def set_direction(self, direction: int) -> None:
        self.clock.set_direction(direction)

    def step_frame(self, direction: int) -> None:
        """Step to the neighbouring decoded frame across all video panes.

        The step size comes from the reference pane's own presentation
        timestamps, so it is exact on VFR and dropped-exposure footage where
        ``t += 1/fps`` is not.  There is no decoder round-trip to wait
        for: the timestamp table already says where the next frame is, so the
        step is one ordinary seek.
        """
        # Choose from the frame currently shown. Pausing may snap to another
        # camera's trigger, so it must not redefine the step's starting point.
        panes = self._update_pane_footage(self.clock.state.t)
        target = (
            self._frame_step_target(panes, direction)
            if panes
            else self._data_step_target(direction)
        )
        if self.clock.state.playing:
            if target is None:
                self.set_playing(False)
                return
            self.clock.pause()
            for pane in self.video_grid.panes:
                pane.pause()
            self._playing_pane_ids.clear()
            self.plot_pane.set_playing(False)
            self.transport.set_playing(False)
        if target is not None:
            force = self._consume_burst_force_flag(_now())
            self.seek(target, exact=True, snap_to_evidence=False, force_presentation=force)

    def _frame_step_target(self, panes: list[VideoPane], direction: int) -> float | None:
        """Where one frame step goes: the chosen camera's next frame, else the nearest.

        Co-exposed frames across synchronized cameras (within
        :data:`_COEXPOSURE_TOLERANCE_S`) coalesce to the latest timestamp in the
        cluster so every camera's ``pts <= t`` lookup advances together in one
        step rather than stepping one camera per key press or leaving a sibling
        camera one frame behind.
        """
        t = self.clock.state.t
        chosen = self.step_reference() if self.step_reference is not None else None
        if chosen is not None and any(chosen is pane for pane in panes):
            chosen_target = chosen.frame_step_master_target(t, direction)
            if chosen_target is not None and (chosen_target - t) * direction > 1e-9:
                return _coexposed_ceiling(panes, chosen, float(chosen_target), t, direction)
            if len(panes) == 1:
                return chosen_target
        candidates: list[tuple[object, float]] = []
        for pane in panes:
            raw = pane.frame_step_master_target(t, direction)
            if raw is not None and (raw - t) * direction > 1e-9:
                candidates.append((pane, float(raw)))
        imaging = getattr(self, "imaging_pane", None)
        if imaging is not None and imaging.isVisible():
            raw_img = imaging.frame_step_master_target(t, direction)
            if raw_img is not None and (raw_img - t) * direction > 1e-9:
                candidates.append((imaging, float(raw_img)))
        if not candidates:
            return None
        nearest_owner, nearest = min(candidates, key=lambda item: abs(item[1] - t))
        return _coexposed_ceiling(panes, nearest_owner, nearest, t, direction)

    def _data_step_target(self, direction: int) -> float | None:
        """Where a frame step goes with no video: the next imaging frame, else sample.

        Every control a video session has must work on data alone, and "one
        frame" there means one acquired imaging frame, or one recorded sample
        of the first plot row shown.
        """
        t = self.clock.state.t
        imaging = getattr(self, "imaging_pane", None)
        if imaging is not None and imaging.isVisible():
            target = imaging.frame_step_master_target(t, direction)
            if target is not None:
                return float(target)
        for row in self.plot_pane.channels:
            if row.visible:
                return row.reader.neighbour_sample_time(t, direction)
        return None

    def set_ab_loop(self, t_in: float | None, t_out: float | None) -> None:
        """Set or clear the A/B loop region on the master clock, always past-to-future."""
        if t_in is not None and t_out is not None and t_in > t_out:
            t_in, t_out = t_out, t_in
        self._ab_in = t_in
        self._ab_out = t_out

    def set_loop_ab_enabled(self, enabled: bool) -> None:
        """Enable or disable wrapping playback between the active A and B pins."""
        self._loop_ab_enabled = bool(enabled)

    def _update_pane_footage(self, t_master: float) -> list[VideoPane]:
        """Synchronize pane availability with master-time coverage before display or seek."""
        active_panes: list[VideoPane] = []
        displayed_ids = {id(pane) for pane in self.video_grid.visible_panes()}
        for pane in self.video_grid.panes:
            pane_id = id(pane)
            if pane_id not in displayed_ids:
                if pane_id in self._playing_pane_ids:
                    pane.pause()
                    self._playing_pane_ids.discard(pane_id)
                continue
            has_footage = pane.has_footage_at_master(t_master)
            if getattr(pane, "_master_has_footage", None) != has_footage:
                pane.set_has_footage(has_footage)
                if not has_footage:
                    pane.pause()
                    self._playing_pane_ids.discard(pane_id)
            if has_footage:
                active_panes.append(pane)
                if self.clock.state.playing and pane_id not in self._playing_pane_ids:
                    pane.play()
                    self._playing_pane_ids.add(pane_id)
        self._displayed_pane_ids = displayed_ids
        return active_panes

    def _on_displayed_panes_changed(self) -> None:
        """Resynchronize newly displayed panes without stalling the master clock."""
        t_master = self.clock.state.t
        displayed_ids = {id(pane) for pane in self.video_grid.visible_panes()}
        newly_displayed = displayed_ids - self._displayed_pane_ids
        active_panes = self._update_pane_footage(t_master)
        self.seeker.panes = active_panes
        for pane in active_panes:
            if id(pane) in newly_displayed:
                source_t = pane.time_map.to_source(t_master)
                self.seeker.seek_pane(pane, source_t, exact=True)

    def _on_tick(self) -> None:
        now = _now()

        # Flush a coalesced pending scrub seek as soon as the seeker is free
        if self._pending_scrub_t is not None:
            self.seeker.panes = self._update_pane_footage(self._pending_scrub_t)
            if self.seeker.is_settled():
                self.seeker.seek(self._pending_scrub_t, exact=False)
                self._pending_scrub_t = None

        if self.clock.state.playing and not self._is_scrubbing:
            # The master timeline never waits for a decoder. A pane that is still
            # seeking drops frames and rejoins; plots/readout/3D keep moving.
            self.clock.advance(now)

            t = self.clock.state.t
            # With gaps collapsed (D-218), playback does not run through time
            # no source recorded: it goes on from the data after the gap.
            warp = getattr(self.transport, "warp", None)
            gap = warp.gap_at(t) if isinstance(warp, TimeWarp) else None
            if gap is not None:
                self.clock.seek(gap[0] - 1e-6 if self.clock.state.direction < 0 else gap[1])
                t = self.clock.state.t

            # A/B loop enforcement (re-arms clock if _ab_out == bounds[1] auto-paused)
            wrapped = False
            if self._loop_ab_enabled and self._ab_in is not None and self._ab_out is not None:
                if self.clock.state.direction >= 0 and t >= self._ab_out:
                    self.seek(self._ab_in, exact=True)
                    t = self.clock.state.t
                    wrapped = True
                elif self.clock.state.direction < 0 and t <= self._ab_in:
                    self.seek(self._ab_out, exact=True)
                    t = self.clock.state.t
                    wrapped = True
            if wrapped:
                self.clock.play()

            still_playing = self.clock.state.playing
            if not still_playing:
                for pane in self.video_grid.panes:
                    pane.pause()
                self._playing_pane_ids.clear()
                self.plot_pane.set_playing(False)
                self.transport.set_playing(False)

            # Playback is a seek per tick. Each pane is asked for the frame
            # containing master `t`; the request coalesces inside the pane, so a
            # decoder slower than one tick shows an older frame for that tick
            # and rejoins, rather than queueing a backlog or drifting.
            active_panes = self._update_pane_footage(t)
            self.seeker.panes = active_panes
            self.seeker.seek(t, exact=True)

            # Update UI
            self._update_timeline_views(t, now, force=not still_playing)

    def _update_timeline_views(self, t_master: float, now: float, force: bool = False) -> None:
        """Move every timeline observer from one master-time value.

        Authoritative time still advances at 60 Hz — the clock, the plot cursor,
        and the seek bar all see every tick.  Text-formatting consumers are
        different: re-rendering 128 readout labels or resampling a 128-point pose
        sixty times a second costs more than a human can read, so they are
        rate-limited to :data:`_PRESENTATION_HZ` and skipped entirely while their
        panel is collapsed or hidden (P3.5 P1 hot path).

        ``now`` is the caller's already-sampled :data:`_now` value; this
        method never samples the clock itself, so it cannot perturb the tick's
        own timing.  ``force=True`` bypasses the rate limit for discrete events —
        a seek, a frame step, a pause — where a stale readout would be a lie
        rather than a dropped frame.
        """
        # The cursor sees every tick; the plot decides when that becomes pixels.
        # `force` marks the discrete events — seek, pause, frame step — where a
        # stale cursor would be a lie rather than a deferred repaint.
        self.plot_pane.set_cursor(t_master, immediate=force)
        self.transport.set_time(t_master)
        video_grid = getattr(self, "video_grid", None)
        set_grid_master = getattr(video_grid, "set_master_time", None)
        if callable(set_grid_master):
            set_grid_master(t_master)
        imaging_pane = getattr(self, "imaging_pane", None)
        if imaging_pane is not None and imaging_pane.isVisible():
            imaging_pane.set_cursor(t_master)

        if not force and (now - self._last_presentation_at) < _PRESENTATION_INTERVAL_S:
            return
        self._last_presentation_at = now

        if self.tracking_3d_pane is not None and self.tracking_3d_pane.isVisible():
            self.tracking_3d_pane.set_cursor(t_master)
        if self._readout_panel is not None and self._readout_panel.isVisible():
            self._readout_panel.set_cursor(t_master)
            self._readout_panel.set_camera_frame_records(
                [
                    (
                        Path(str(record["path"])).name,
                        int(record["frame_index"]),
                        float(record["media_timestamp"]),
                    )
                    for record in self.video_grid.frame_records_at(t_master)
                ]
            )
