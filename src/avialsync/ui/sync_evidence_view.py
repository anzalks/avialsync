"""Showing the evidence behind an alignment, not just its summary.

TTL/event alignment should present the matched evidence, offset/drift fit,
residuals, and confidence before the user accepts it. What it actually presented was one sentence:

    47 matched events; 3 unmatched; offset 1.240000 s; drift +44.6 ms/h;
    maximum residual 3.100 ms.

Those four numbers are a *summary*. They cannot show whether the residuals are
scattered evenly or drifting, whether the rejected events cluster at one end,
or whether the fit is carried by a handful of points at the extremes. A user is
being asked to accept a correction to scientific timing on faith in an average.

This draws the residuals against the tolerance band that decided them, and the
matched and rejected events on a shared axis, so the shape of the fit is
visible before it is accepted.

Decimated like any plot in this application: never more points than pixels.
A 50 kHz TTL channel can match tens of thousands of
events, and drawing all of them would spend the frame budget to produce a
smear.
"""

from __future__ import annotations

import functools

import numpy as np
import pyqtgraph as pg
from pyqtgraph.GraphicsScene.mouseEvents import MouseClickEvent
from PySide6.QtCore import QEvent, Qt, Signal, Slot
from PySide6.QtWidgets import QLabel, QScrollArea, QTabWidget, QVBoxLayout, QWidget

from avialsync.core.drift import describe_drift
from avialsync.core.sync import SyncProposal
from avialsync.ui.axis_nav import AxisNav, NavigableViewBox, show_plot_exporter
from avialsync.ui.coverage_lanes import CoverageLanes, SourceCoverage
from avialsync.ui.design_tokens import spacing
from avialsync.ui.i18n import tr
from avialsync.ui.plot_theme import apply_canvas_palette
from avialsync.ui.theme import coverage_color, status_color
from avialsync.ui.time_format import TimeDisplayMode, format_time

__all__ = ["SyncEvidenceView", "decimate_residuals"]

#: Roughly one marker per horizontal pixel at a usable panel width. Beyond this
#: the scatter is a band rather than a set of points, and the extremes -- which
#: are what a reader is looking for -- are what get lost first.
MAX_PLOTTED_POINTS = 800

#: A residual trend below this is not worth reporting, whatever the scatter.
#: Sub-microsecond drift across a recording is arithmetic, not evidence.
_TREND_FLOOR_MS = 0.001

#: Half-height the residual axis never goes below, so an exact mapping -- whose
#: residuals are zero by construction -- still gets a readable axis instead of a
#: degenerate one the view box fills in for itself.
_MIN_RESIDUAL_EXTENT_MS = 0.01


class _EvidenceTabs(QTabWidget):
    """Keep hidden coverage labels from dictating the visible plot's height."""

    def hasHeightForWidth(self) -> bool:
        # QTabWidget consults every hidden page. A narrow, unlaid-out coverage
        # key can otherwise demand hundreds of lines even on another tab.
        return True

    def heightForWidth(self, _width: int) -> int:
        return self.minimumSizeHint().height()


def _export(plot: pg.PlotWidget) -> None:
    """Open pyqtgraph's exporter for one plot.

    Kept from the stock menu deliberately. Saving a picture of the evidence, or
    its points as text, does not change what was judged -- which is the whole
    reason the rest of that menu is gone.
    """
    show_plot_exporter(plot.getPlotItem())


def _evidence_origin(times: np.ndarray, unmatched: tuple[float, ...]) -> float:
    """The earliest reference event the fit was offered, matched or not."""
    candidates = [float(np.min(times))] if len(times) else []
    if unmatched:
        candidates.append(float(min(unmatched)))
    return min(candidates) if candidates else 0.0


def decimate_residuals(
    times: np.ndarray, residuals: np.ndarray, limit: int = MAX_PLOTTED_POINTS
) -> tuple[np.ndarray, np.ndarray]:
    """Reduce to at most *limit* points, keeping the extremes.

    Not a plain stride: dropping every *n*-th point would drop the worst
    residual as readily as a typical one, and the worst residual is the single
    most important thing on this plot. Each bucket contributes its largest
    absolute residual, so the envelope survives.
    """
    count = len(times)
    if count <= limit or count == 0:
        return times, residuals

    bucket_edges = np.linspace(0, count, limit + 1, dtype=int)
    kept_times = np.empty(limit, dtype=float)
    kept_residuals = np.empty(limit, dtype=float)

    for index in range(limit):
        start, stop = bucket_edges[index], bucket_edges[index + 1]
        if stop <= start:
            stop = start + 1
        window = residuals[start:stop]
        worst = int(np.argmax(np.abs(window)))
        kept_times[index] = times[start + worst]
        kept_residuals[index] = window[worst]

    return kept_times, kept_residuals


class SyncEvidenceView(QWidget):
    """Residuals against the tolerance that judged them."""

    #: The window the user wants fitted, in the reference source's own clock,
    #: or ``None`` when they have cleared it.
    restriction_changed = Signal(object)

    #: A point on the evidence was clicked, in the reference source's own clock.
    #: The natural question at a 40 ms outlier is what the footage looks like
    #: there, and it was unaskable: the dialog ran under `exec()` and blocked
    #: the window it was asking about.
    point_selected = Signal(float)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(spacing("s"), spacing("s"), spacing("s"), spacing("s"))

        self._headline = QLabel(tr("No alignment has been proposed."))
        self._headline.setWordWrap(True)
        layout.addWidget(self._headline)

        # The correspondence panel, above the residuals and sharing their time
        # axis. Residuals are *conditional on the pairing*: they measure how
        # tightly the matched pairs agree and are silent about whether those
        # are the right pairs, so a degenerate match reports a smaller residual
        # than a correct one. On this plot a wrong pairing cannot hide -- the
        # slope is the rate, so a fit at four times the true rate is a line at
        # four to one, and a whole-period lag error is a line of correct slope
        # sitting in the wrong place. Neither is visible in a residual at all.
        self._pairing = pg.PlotWidget(viewBox=NavigableViewBox())
        self._pairing.setLabel("left", tr("Target time (s)"))
        self._pairing.showGrid(x=True, y=True, alpha=0.2)
        self._pairing.setMinimumHeight(180)
        self._pairing.setMenuEnabled(False)

        # A navigable view box, not a bare one: the wheel means time unless a
        # modifier says otherwise, so the tolerance band cannot be scrolled off
        # the plot by someone who believes they are moving along the recording.
        self._view_box = NavigableViewBox()
        self._plot = pg.PlotWidget(viewBox=self._view_box)
        # No `units=`. pyqtgraph SI-prefixes a unit at large values, and a
        # recording nine hours into its own time base turns the axis into
        # "34.5 ks" -- a quantity nobody reasons in. The domain goes in the
        # label instead, and `show_proposal` states the origin it is relative to.
        self._plot.setLabel("left", tr("Residual (ms)"))
        self._plot.showGrid(x=True, y=True, alpha=0.2)
        self._plot.setMinimumHeight(180)
        # A managed menu replaces pyqtgraph's own, which offers Downsample and
        # Average -- changes to the evidence, made while it is being judged,
        # with no record that anything changed. Installed below, once
        # the nav that owns the actions exists.
        self._plot.setMenuEnabled(False)
        self._apply_palette()

        # The nav wraps the canvas rather than sitting under it, so each control
        # group stands against the axis it moves.
        self._nav = AxisNav(self._plot, self)

        # Tabs let each evidence view use the available height independently.
        self._panels = _EvidenceTabs(self)
        self._panels.setAccessibleName(tr("Alignment evidence views"))
        self._panels.setAccessibleDescription(
            tr("Review correspondence, residual timing errors, and recording coverage.")
        )
        self._panels.addTab(self._pairing, tr("Correspondence"))
        self._panels.addTab(self._nav, tr("Residuals"))
        layout.addWidget(self._panels, 1)

        # Where each recording has data, and where the alignment is measured
        # rather than extended. Deliberately *not* x-linked to the panels above:
        # those are in reference-event time and this is the whole session on the
        # master clock, and tying them would mean one of the two axes lying
        # about what it shows.
        self._lanes = CoverageLanes(self)
        coverage_scroll = QScrollArea(self._panels)
        coverage_scroll.setWidgetResizable(True)
        coverage_scroll.setAccessibleName(tr("Recording coverage"))
        coverage_scroll.setAccessibleDescription(tr("Scroll to review coverage for every source."))
        coverage_scroll.setWidget(self._lanes)
        self._panels.addTab(coverage_scroll, tr("Coverage"))

        # One time axis across the two evidence panels. Moving either moves
        # both, so a point picked out above is the same instant below it.
        # Hidden tab geometries differ. pyqtgraph's screen-aligned X link uses
        # those geometries and stretches the range when a tab is resized.
        # Share the domain numerically so one second means the same in both.
        self._sharing_range = False
        self._pairing.getViewBox().sigXRangeChanged.connect(self._share_x_range)
        self._plot.getViewBox().sigXRangeChanged.connect(self._share_x_range)

        for plot in (self._plot, self._pairing):
            self._nav.install_menu(plot, exporter=functools.partial(_export, plot))

        #: A draggable window over the evidence. "The first thirty seconds are
        #: garbage, fit from there on" is a routine scientific control, and the
        #: only way to say it was to edit the file.
        self._restriction = pg.LinearRegionItem(movable=True)
        self._restriction.setZValue(-8)
        self._restriction.hide()
        self._restriction.sigRegionChangeFinished.connect(self._on_restriction_moved)
        self._plot.addItem(self._restriction)

        self._readout = QLabel("")
        self._readout.setWordWrap(True)
        self._readout.setAccessibleName(tr("Evidence under the cursor"))
        layout.addWidget(self._readout)

        self._reading = QLabel("")
        self._reading.setWordWrap(True)
        layout.addWidget(self._reading)

        # A scatter nobody can interrogate point by point is a picture of
        # evidence rather than the evidence.
        for plot in (self._plot, self._pairing):
            plot.scene().sigMouseMoved.connect(self._on_hover)
            plot.scene().sigMouseClicked.connect(self._on_click)
        #: Reference-event times as plotted, and their absolute counterparts,
        #: so a point picked off the canvas can be named in either.
        self._plotted_times: np.ndarray = np.empty(0)
        self._origin: float = 0.0

        self.setAccessibleName(tr("Alignment evidence"))
        self._headline_shown = True
        self._proposal: SyncProposal | None = None
        self._residuals: np.ndarray = np.empty(0)
        self._display_indices: np.ndarray = np.empty(0, dtype=np.int64)

    # ── following the appearance ─────────────────────────────────────

    def _share_x_range(self, source: object, span: tuple[float, float]) -> None:
        """Retain a shared evidence domain across hidden and resized tabs."""
        if self._sharing_range:
            return
        self._sharing_range = True
        try:
            for plot in (self._pairing, self._plot):
                view = plot.getViewBox()
                if view is not source:
                    view.setXRange(float(span[0]), float(span[1]), padding=0.0)
        finally:
            self._sharing_range = False

    def changeEvent(self, event: QEvent) -> None:
        """Re-theme the canvas, and redraw the evidence already drawn on it."""
        super().changeEvent(event)
        if event.type() in (QEvent.Type.PaletteChange, QEvent.Type.ApplicationPaletteChange):
            self._apply_palette()
            # The scatter and the tolerance band are pyqtgraph items built from
            # colours fixed when they were plotted, so re-penning the axes does
            # not reach them. Redrawing from the retained proposal does, and
            # costs nothing — the points are already decimated.
            if self._proposal is not None:
                self.show_proposal(self._proposal)

    def _apply_palette(self) -> None:
        """Point the canvas at the live palette.

        This view built a ``PlotWidget`` and never told it anything about the
        appearance at all, so it inherited whichever global pyqtgraph config
        option the last-constructed plot pane happened to leave behind — a
        theme chosen somewhere else, at an unrelated time.
        """
        apply_canvas_palette(self._plot, self.palette())
        apply_canvas_palette(self._pairing, self.palette())

    # ── showing a proposal ───────────────────────────────────────────

    def set_coverage(self, sources: list[SourceCoverage]) -> None:
        """Show where each recording has data, independently of any proposal.

        Set before a fit is previewed, because "do these recordings even
        overlap" is the question a person asks first and is answerable without
        fitting anything.
        """
        self._lanes.show_sources(sources)

    def show_coverage(self) -> None:
        """Lead with coverage, the one view that has content before any fit."""
        self._panels.setCurrentIndex(self._panels.count() - 1)

    def set_headline_shown(self, shown: bool) -> None:
        """Whether the statistics headline shows for a current proposal.

        A host that leads with its own result sentence hides it; it is still
        shown to mark drawn evidence as out of date.
        """
        self._headline_shown = shown
        self._headline.setVisible(shown)

    def mark_out_of_date(self) -> None:
        """Say the drawn evidence belongs to a previous preview, without erasing it.

        The plot stays so a fit window can still be chosen from it; its reading
        is withdrawn, because it describes a fit that no longer applies.
        """
        if self._proposal is None:
            return
        self._headline.setText(
            tr("Previous preview — out of date. Preview again to judge the fit.")
        )
        self._headline.show()
        self._reading.setText("")

    def show_proposal(self, proposal: SyncProposal | None) -> None:
        """Draw the evidence behind *proposal*, or clear."""
        if proposal is not None and self._proposal is None:
            # The first result replaces the coverage shown while waiting.
            self._panels.setCurrentIndex(0)
        self._headline.setVisible(self._headline_shown)
        self._plot.clear()
        self._pairing.clear()
        # `clear()` removes every item including the restriction, which is the
        # user's own state and must outlive a re-preview.
        self._plot.addItem(self._restriction)
        self._proposal = proposal
        if proposal is None:
            self._headline.setText(tr("No alignment has been proposed."))
            self._reading.setText("")
            self._nav.set_home_range(None, None)
            return

        fit = proposal.fit
        self._headline.setText(
            tr(
                "{matched} matched, {rejected} rejected · offset {offset} s · drift {drift} · "
                "RMS {rms} ms · worst {worst} ms"
            ).format(
                matched=fit.matched_count,
                rejected=fit.rejected_count,
                offset=f"{fit.offset:.6f}",
                drift=describe_drift(fit.drift_ms_per_hour),
                rms=f"{fit.rms_residual * 1000:.3f}",
                worst=f"{fit.max_residual * 1000:.3f}",
                method=str(fit.method),
            )
        )

        if not proposal.matches:
            self._reading.setText(
                tr(
                    "No individual matches were retained, so there is nothing to plot. "
                    "The summary above is the whole of the evidence."
                )
            )
            return

        display = proposal.display
        times = (
            display.reference_times
            if display is not None
            else np.array([match.reference_time for match in proposal.matches], dtype=float)
        )
        residuals = (
            display.residual_ms
            if display is not None
            else np.array([match.residual * 1000.0 for match in proposal.matches], dtype=float)
        )
        rejected_times = (
            display.rejected_times
            if display is not None
            else np.asarray(proposal.unmatched_references, dtype=float)
        )

        # Everything is drawn relative to the first piece of evidence, matched
        # or not. Five-digit tick labels whose leading four digits never change
        # spend the axis on a constant the reader has to subtract by eye; the
        # constant belongs in the label, stated once.
        origin = (
            display.origin
            if display is not None
            else _evidence_origin(times, proposal.unmatched_references)
        )
        self._plot.setLabel(
            "bottom",
            tr("Time from {origin} (s)").format(
                origin=format_time(origin, TimeDisplayMode.RELATIVE)
            ),
        )

        plotted_times, plotted_residuals = decimate_residuals(times - origin, residuals)

        tolerance_ms = proposal.tolerance * 1000.0
        if tolerance_ms > 0:
            # The band that decided which events counted. Without it the
            # scatter has no scale and "3 ms" means nothing.
            band = pg.LinearRegionItem(
                values=(-tolerance_ms, tolerance_ms),
                orientation="horizontal",
                movable=False,
                brush=pg.mkBrush(coverage_color(self.palette())),
            )
            band.setZValue(-10)
            self._plot.addItem(band)

        self._plot.plot(
            plotted_times,
            plotted_residuals,
            pen=None,
            symbol="o",
            symbolSize=5,
            symbolBrush=pg.mkBrush(status_color(self.palette(), "info")),
        )

        if len(rejected_times):
            # Rejected events at the foot of the plot: where they sit in time
            # is the question -- a cluster at one end means the recordings
            # only overlap partly, which no residual can show.
            rejected = rejected_times - origin
            floor = float(np.min(plotted_residuals)) if len(plotted_residuals) else 0.0
            self._plot.plot(
                rejected,
                np.full(len(rejected), floor),
                pen=None,
                symbol="x",
                symbolSize=7,
                symbolBrush=pg.mkBrush(status_color(self.palette(), "error")),
            )

        self._plotted_times = times - origin
        self._display_indices = (
            display.match_indices if display is not None else np.arange(len(times), dtype=np.int64)
        )
        self._origin = origin
        self._residuals = residuals
        targets = (
            display.target_times
            if display is not None
            else np.array([match.target_time for match in proposal.matches], dtype=float)
        )
        self._draw_pairing(times - origin, targets, rejected_times - origin)
        self._set_home_range(
            times - origin,
            residuals,
            proposal,
            rejected_times - origin,
            display.span if display is not None else None,
        )
        self._reading.setText(self._read_the_shape(times, residuals, proposal))

    def _draw_pairing(self, times: np.ndarray, targets: np.ndarray, rejected: np.ndarray) -> None:
        """Reference time against the target time it was matched to.

        A correct alignment is a dense diagonal with clean margins. The ink on
        the margins is the rejected evidence, drawn where it sits in time: a
        fit that matched a quarter of its events has a margin three-quarters
        solid, which is a quantity of ink rather than a percentage in a clause
        at the bottom of the dialog.
        """
        if not len(targets):
            return
        targets = targets - targets[0]
        plotted_x, plotted_y = decimate_residuals(times, targets)

        self._pairing.plot(
            plotted_x,
            plotted_y,
            pen=None,
            symbol="o",
            symbolSize=4,
            symbolBrush=pg.mkBrush(status_color(self.palette(), "info")),
        )
        # One second of reference per second of target, anchored at the first
        # pair. Without it the slope only reads against the axis numbers, and
        # two axes at different scales make any straight line look like 45
        # degrees; against it, a rate difference is a visible divergence and a
        # matching rate is points lying on the guide.
        span = float(plotted_x[-1] - plotted_x[0])
        guide = pg.PlotDataItem(
            [float(plotted_x[0]), float(plotted_x[0]) + span],
            [float(plotted_y[0]), float(plotted_y[0]) + span],
            pen=pg.mkPen(coverage_color(self.palette()), width=1, style=Qt.PenStyle.DashLine),
        )
        guide.setZValue(-5)
        self._pairing.addItem(guide)

        if len(rejected):
            floor = float(np.min(plotted_y))
            self._pairing.plot(
                rejected,
                np.full(len(rejected), floor),
                pen=None,
                symbol="|",
                symbolSize=8,
                symbolBrush=pg.mkBrush(status_color(self.palette(), "error")),
            )
        self._pairing.setLabel("bottom", tr("Reference time (s)"))

    def _set_home_range(
        self,
        times: np.ndarray,
        residuals: np.ndarray,
        proposal: SyncProposal,
        rejected: np.ndarray,
        span: tuple[float, float] | None = None,
    ) -> None:
        """Declare what "all" means, and start there.

        Auto-ranging to the plotted points is what let a fit that matched 23 %
        of its evidence present itself inside a fifty-second window where it
        looked clean. The home range spans every reference event the fit was
        offered -- the rejected ones are the evidence that something is wrong,
        so they are never the part that goes off screen. Vertically it always
        contains the tolerance band, because the band is what gives the
        residuals a scale.
        """
        spans = [times]
        if len(rejected):
            spans.append(rejected)
        if span is not None:
            # A bounded summary keeps the worst pairs, not necessarily the
            # first and last; the summary carries the whole extent instead.
            spans.append(np.asarray(span, dtype=float))
        everything = np.concatenate(spans)
        x_home = (float(np.min(everything)), float(np.max(everything)))

        tolerance_ms = proposal.tolerance * 1000.0
        extent = max(
            float(np.max(np.abs(residuals))) if len(residuals) else 0.0,
            tolerance_ms,
        )
        # A fit whose residuals are zero by construction still needs a visible
        # axis; without a floor the view box would be asked for a zero-height
        # range and would pick its own.
        extent = max(extent, _MIN_RESIDUAL_EXTENT_MS)
        y_home = (-extent * 1.2, extent * 1.2)

        self._nav.set_home_range(x_home, y_home)
        self._nav.reset_both()

    # ── restricting the fit ──────────────────────────────────────────

    def set_restriction(self, window: tuple[float, float] | None) -> None:
        """Show, or clear, the window the next fit will be computed over."""
        if window is None:
            self._restriction.hide()
            return
        blocked = self._restriction.blockSignals(True)
        try:
            self._restriction.setRegion((window[0] - self._origin, window[1] - self._origin))
        finally:
            self._restriction.blockSignals(blocked)
        self._restriction.show()
        self._panels.setCurrentIndex(1)

    def evidence_span(self) -> tuple[float, float] | None:
        """First and last plotted reference event, in that source's own clock."""
        if not len(self._plotted_times):
            return None
        return (
            float(self._plotted_times[0]) + self._origin,
            float(self._plotted_times[-1]) + self._origin,
        )

    def restriction(self) -> tuple[float, float] | None:
        """The window in the reference's own clock, or None when not in use."""
        if not self._restriction.isVisible():
            return None
        low, high = self._restriction.getRegion()
        return (float(low) + self._origin, float(high) + self._origin)

    @Slot()
    def _on_restriction_moved(self) -> None:
        self.restriction_changed.emit(self.restriction())

    # ── interrogating a point ────────────────────────────────────────

    def _nearest(self, scene_pos: object, plot: pg.PlotWidget) -> int | None:
        """Index of the plotted event closest in time to a scene position."""
        if not len(self._plotted_times):
            return None
        view_pos = plot.getViewBox().mapSceneToView(scene_pos)
        index = int(np.argmin(np.abs(self._plotted_times - float(view_pos.x()))))
        return index

    @Slot(object)
    def _on_hover(self, scene_pos: object) -> None:
        """Name the event under the cursor, in the session's own time format."""
        for plot in (self._plot, self._pairing):
            if not plot.sceneBoundingRect().contains(scene_pos):
                continue
            index = self._nearest(scene_pos, plot)
            if index is None:
                return
            absolute = float(self._plotted_times[index]) + self._origin
            self._readout.setText(
                tr("Event {n} of {total} at {when} · residual {residual:.3f} ms").format(
                    n=int(self._display_indices[index]) + 1,
                    total=(
                        self._proposal.fit.matched_count
                        if self._proposal
                        else len(self._plotted_times)
                    ),
                    when=format_time(absolute, TimeDisplayMode.RELATIVE),
                    residual=float(self._residuals[index]),
                )
            )
            return
        self._readout.setText("")

    @Slot(object)
    def _on_click(self, event: MouseClickEvent) -> None:
        """Publish the clicked event's own timestamp, for the window to seek to."""
        scene_pos = event.scenePos()
        for plot in (self._plot, self._pairing):
            if not plot.sceneBoundingRect().contains(scene_pos):
                continue
            index = self._nearest(scene_pos, plot)
            if index is None:
                return
            self.point_selected.emit(float(self._plotted_times[index]) + self._origin)
            return

    # ── saying what the plot shows ───────────────────────────────────

    @staticmethod
    def _read_the_shape(times: np.ndarray, residuals: np.ndarray, proposal: SyncProposal) -> str:
        """Describe the fit in words, for a reader who cannot see the plot.

        Also the accessible description: a scatter plot is invisible to a
        screen reader, and the shape it shows is the thing being judged.
        """
        notes: list[str] = []

        if len(times) >= 3:
            # A residual trend means the offset/drift model has not absorbed
            # everything, which is exactly what a plain average hides.
            slope = float(np.polyfit(times - times[0], residuals, 1)[0])
            span = float(times[-1] - times[0]) or 1.0
            drift_across = abs(slope) * span
            scatter = float(np.std(residuals))
            # Both tests, because either alone misreports. Against scatter
            # alone, perfectly flat residuals have a standard deviation of
            # exactly zero and any floating-point slope beats it. Against an
            # absolute floor alone, a genuinely noisy fit would hide a real
            # trend inside its own spread.
            if drift_across > scatter and drift_across > _TREND_FLOOR_MS:
                notes.append(
                    tr(
                        "Residuals trend by {drift_ms:.3f} ms across the recording, "
                        "so some timing difference the fit did not absorb remains."
                    ).format(drift_ms=drift_across)
                )
            else:
                notes.append(tr("Residuals are scattered evenly, with no remaining trend."))

        # From the counts, not the presented list: that is capped at a few
        # hundred evidence points and understated a large rejection.
        fit = proposal.fit
        total = fit.paired_of or (len(proposal.unmatched_references) + fit.matched_count)
        rejected = max(0, total - fit.matched_count)
        if rejected:
            notes.append(
                tr("{rejected} of {total} reference events found no partner ({rate:.0f}%).").format(
                    rejected=rejected,
                    total=total,
                    rate=100.0 * rejected / max(total, 1),
                )
            )
        outside = fit.reference_count - total if fit.overlap_reference_count else 0
        if outside > 0:
            notes.append(
                tr("{outside} more fall outside this recording and were not expected to.").format(
                    outside=outside
                )
            )

        if proposal.fit.matched_count < 10:
            notes.append(
                tr(
                    "Few matches: an offset fitted from this many events is easily "
                    "moved by one bad one."
                )
            )

        return " ".join(notes)
