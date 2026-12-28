"""The document model: what changed, whether it is saved, and how to undo it.

Before this module existed the application could not answer "has this session
changed?".  There was no dirty flag and no single place a mutation passed
through: an offset changed a spin box, an annotation changed a table, an
accepted fit changed a ``TimeMap``, and nothing observed all three.  Three
consequences followed — the window title was a constant, closing never
preserved anything, and nothing could be undone.

Every user-visible mutation is now a :class:`Command` executed against a
:class:`Document`.  Dirty state, undo, and the autosave trigger all derive from
that one log rather than being tracked separately.

Two constraints shape the design, and both are load-bearing:

**Inverse operations, never state snapshots.**  A snapshot of a session with
128 channels of pyramid metadata per undo step would consume the 2.5 GB
idle-RAM budget within roughly twenty edits.  A command carries only what it
needs to reverse itself — an offset command is a source id and two floats.
:data:`MAX_LOG_ENTRIES` bounds the rest.  :class:`ResetSessionCommand` is the
single sanctioned exception, and its docstring explains why it does not generalise.

**The bus is headless.**  ``core/`` may not import PySide6, so ``QUndoStack``
cannot live here.  This module is
plain Python; :mod:`avialsync.ui.undo_adapter` wraps each command in a
``QUndoCommand``.  Commands act on a :class:`MutationTarget` — a protocol the
UI implements — so the bus never touches a widget and runs against a plain
fake.

The concrete commands live in :mod:`avialsync.core.commands`; this module is
only the bus and the contracts it works against.
"""

from __future__ import annotations

import dataclasses
import time
from collections.abc import Callable, Iterator, Sequence
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

if TYPE_CHECKING:
    from avialsync.core.custom_markers import CustomMarker
    from avialsync.core.physical_props import Ladder, LadderLayout, LadderStep, PhysicalProp
    from avialsync.core.prop_context import PropContext
    from avialsync.core.wheel import Wheel

__all__ = [
    "MAX_LOG_ENTRIES",
    "Command",
    "MutationTarget",
    "MarkerRecord",
    "SourceRecord",
    "Document",
    "released",
]

#: Upper bound on retained undo history.  Commands are small (an offset command
#: is a source id and two floats, about 80 bytes), so 200 entries costs roughly
#: 16 KB — three orders of magnitude below the point where the idle-RAM budget
#: would notice.  The cap exists so that a pathological session cannot grow the
#: log without limit, not because the entries are expensive.
MAX_LOG_ENTRIES = 200


@dataclasses.dataclass(frozen=True)
class MarkerRecord:
    """An annotation marker, as the command bus sees it.

    Deliberately not :class:`avialsync.ui.annotations.Marker`: that type is a UI
    object carrying palette-resolved colour and per-video frame snapshots, and
    ``core/`` may not depend on it.  The adapter converts.
    """

    t_start: float
    t_end: float | None
    label: str
    index: int


@dataclasses.dataclass(frozen=True)
class SourceRecord:
    """Enough about a loaded source to put it back after a removal."""

    source_id: str
    path: str
    kind: str
    offset: float = 0.0
    drift_ms_per_hour: float = 0.0
    visible: bool = True
    payload: dict[str, Any] = dataclasses.field(default_factory=dict)


@runtime_checkable
class MutationTarget(Protocol):
    """The operations a command needs from the live application.

    The UI implements this; the bus only ever sees the protocol.  That is what
    keeps ``core/`` headless and lets every command run against a plain fake
    instead of a running ``QApplication``.

    Every method must be safe to call from the UI thread and must not block —
    the UI thread never blocks, for undo as much as for anything else.
    """

    def set_source_mapping(self, source_id: str, offset: float, drift_ms_per_hour: float) -> None:
        """Apply a source-to-master ``offset`` and ``drift_ms_per_hour``."""

    def source_mapping(self, source_id: str) -> tuple[float, float]:
        """Return the current ``(offset, drift_ms_per_hour)`` for *source_id*."""

    def add_marker(self, marker: MarkerRecord) -> None:
        """Insert *marker* into the annotation store."""

    def remove_marker(self, marker: MarkerRecord) -> None:
        """Remove the marker matching *marker* from the annotation store."""

    def set_marker_label(self, index: int, label: str) -> None:
        """Set the label of the marker at *index*."""

    def set_marker_span(self, index: int, t_start: float, t_end: float | None) -> None:
        """Move the marker at *index* to *t_start* (and *t_end* for ranges)."""

    def set_source_visible(self, source_id: str, visible: bool) -> None:
        """Show or hide a whole source without unloading it."""

    def set_channel_visible(self, source_id: str, channel: str, visible: bool) -> None:
        """Show or hide one channel of a time-series source."""

    def set_overlay_visible(
        self, overlay_id: str, camera: str | None, visible: bool | None
    ) -> None:
        """Show or hide a registered overlay layer, or clear a camera override with None."""

    def set_tracking_visible(self, source_id: str, surface: str, visible: bool) -> None:
        """Show or hide one tracking source on its overlay/view or plot surface."""

    def set_original_tracker_visible(self, visible: bool) -> None:
        """Choose the raw or edited pose cache for this session's readers."""

    def set_tracked_point(
        self,
        source_id: str,
        point: str,
        index: int,
        position: tuple[float, float] | None,
        shown_as: str = "",
    ) -> None:
        """Override one tracked coordinate, or clear it when *position* is None.

        ``index`` is the sample index within *source_id*; ``point`` is the
        column in the pose file and ``position`` is in that recording's own
        video pixels.  *shown_as* is the name the point carried on screen, which
        differs from ``point`` while an identity flip is in force.  The
        imported file and its cache are never written -- see
        :mod:`avialsync.core.point_edits`.
        """

    def set_identity_swap(self, source_id: str, event: Any, accepted: bool) -> None:
        """Accept or undo one identity flip on a pose source.

        *event* is a :class:`~avialsync.core.identity_swaps.SwapEvent`; it is
        typed loosely here for the same reason the marker is not -- this
        protocol names what the UI must provide, not what each store holds.
        Nothing about the recording or its cache is carried: the edited data is
        reproduced from the accepted set.
        """

    def set_identity_group(self, source_id: str, group: Any, present: bool) -> None:
        """Declare or remove a user-named identity group beside one pose source."""

    def set_custom_marker(self, name: str, frame: int, marker: CustomMarker | None) -> None:
        """Place, move, or remove one hand-placed 3D marker.

        *marker* carries its per-camera clicks and its triangulated position,
        both resolved before the command was built, so replaying it needs no
        calibration. None removes the marker from every camera and the 3D view.
        """

    def set_wheel(self, name: str, wheel: Wheel | None) -> None:
        """Place, re-fit, or remove one wheel.

        *wheel* carries its clicks, its fit, and its encoder binding, all
        resolved before the command was built, so replaying it needs neither the
        calibration nor the encoder. None removes it from every view.
        """

    def set_ladder(self, name: str, ladder: Ladder | None) -> None:
        """Accept or remove one physical prop, preserving its click evidence."""

    def set_physical_prop(self, name: str, prop: PhysicalProp | None) -> None:
        """Set or remove one typed physical prop through the shared mutation funnel."""

    def set_ladder_step(
        self,
        name: str,
        step_id: str,
        step: LadderStep | None,
        position: int | None = None,
        *,
        context: PropContext | None = None,
    ) -> None:
        """Change one ladder step without copying the other steps into history."""

    def move_ladder_step(self, name: str, step_id: str, position: int) -> None:
        """Change one step's position without storing all its neighbours."""

    def set_ladder_layout(self, name: str, layout: LadderLayout) -> None:
        """Change one ladder's support and rung pattern, keeping every click."""

    def set_imaging_layout(self, source_id: str, layout: dict[str, Any]) -> None:
        """Reopen an imaging stack with *layout*'s ``axes`` and ``z`` import choices."""

    def set_video_levels(self, source_id: str, levels: dict[str, float]) -> None:
        """Show camera *source_id* through *levels*: ``black``, ``white``, ``gamma``.

        Display only: the recording, its frames and their times are untouched.
        """

    def set_imaging_view(self, source_id: str, view: dict[str, Any]) -> None:
        """Show an imaging stack with *view*: channels, levels and averaging.

        *view* is :meth:`avialsync.core.imaging_display.ImagingView.to_dict`
        output; it changes how planes look, never which plane is shown when.
        """

    def add_source(self, record: SourceRecord) -> None:
        """Load a source back into the workspace."""

    def remove_source(self, source_id: str) -> None:
        """Unload a source from the workspace."""

    def set_video_order(self, order: tuple[str, ...]) -> None:
        """Arrange loaded camera panes in *order*."""

    def set_reprojection_markers(self, selection: dict[str, tuple[str, ...]]) -> None:
        """Apply per-camera 3D-to-2D reprojection marker subsets."""

    def set_prop_tracking_selection(self, selection: dict[str, Any]) -> None:
        """Apply per-prop 3D/2D tracking feature subsets, targets, and derived toggles."""

    def set_stimulus_blinkers(self, channels: tuple[tuple[str, str], ...]) -> None:
        """Apply the ``(source_id, channel)`` traces driving on-video stimulus blinkers."""

    def set_camera_rois(self, camera_id: str, rois: tuple[Any, ...]) -> None:
        """Apply the arena, zone, operant, and exclusion ROIs for *camera_id*."""

    def set_roi_calibration(self, camera_id: str, calibration: Any) -> None:
        """Apply or clear the click-based physical ROI calibration for *camera_id*."""

    def set_physical_pose_mapping(self, source_id: str, mapping: dict[str, Any] | None) -> None:
        """Apply or clear the physical-space pose mapping configuration for *source_id*."""

    def set_plot_view_state(self, mode: str, pins: tuple[tuple[str, str], ...]) -> None:
        """Apply the plot presentation *mode* and pinned ``(source_id, channel)`` pairs."""

    def set_ethogram_slots(self, slots: tuple[dict[str, Any], ...]) -> None:
        """Apply the configured ethogram hotkey slot definitions."""

    def apply_sync(
        self, source_id: str, offset: float, drift_ms_per_hour: float, evidence: Any
    ) -> None:
        """Apply an accepted synchronization proposal, retaining its evidence."""

    def restore_alignment_records(self, records: tuple[Any, ...]) -> None:
        """Restore the evidence annotations contradicted by one reversed edit."""

    def capture_workspace(self) -> Any:
        """Return an opaque snapshot sufficient to restore the whole workspace.

        Only :class:`ResetSessionCommand` uses this.  See its docstring for why
        it is not the general mechanism.
        """

    def restore_workspace(self, snapshot: Any) -> None:
        """Restore a snapshot previously returned by :meth:`capture_workspace`."""

    def clear_workspace(self) -> None:
        """Return the workspace to its empty, ready-to-open state."""


class Command(Protocol):
    """One reversible, user-visible mutation.

    ``label`` is shown verbatim in the Edit menu ("Set offset for cam2.mp4 to
    1.240 s"), so write it as the user would read it, not as a method name.
    """

    command_id: str

    @property
    def label(self) -> str:
        """What the Edit menu shows for this mutation."""

    def apply(self, target: MutationTarget) -> None:
        """Perform the mutation."""

    def revert(self, target: MutationTarget) -> None:
        """Undo exactly what :meth:`apply` did."""


def _merged(first: Any, second: Any) -> Any | None:
    """Return a command combining *first* then *second*, or ``None``.

    Coalescing lives here rather than on the protocol so that a command type
    which does not merge needs no boilerplate.  Only continuous controls merge:
    a spin-box drag emits ``valueChanged`` on every step, and without this a
    single drag would push two hundred entries and evict the real history
    behind it.
    """
    merge = getattr(first, "merge_with", None)
    if merge is None:
        return None
    result = merge(second)
    return result


class Document:
    """The session's mutation log, and the single source of dirty state.

    Observers are plain callables, not Qt signals — this class must remain
    importable without PySide6.  The UI adapter converts them to signals.
    """

    def __init__(self, *, max_log_entries: int = MAX_LOG_ENTRIES) -> None:
        self._max_log_entries = max_log_entries
        self._done: list[Command] = []
        self._undone: list[Command] = []
        self._clean_depth = 0
        self._evicted = False
        self._forced_dirty = False
        self._observers: list[Callable[[bool], None]] = []
        self._log_observers: list[Callable[[], None]] = []
        self._session_path: str | None = None
        self._last_change: float = 0.0

    # ── dirty state ──────────────────────────────────────────────────

    @property
    def is_dirty(self) -> bool:
        """Whether the session has changes not present in the saved file.

        Once history has been evicted past the last save point the document can
        no longer prove itself clean by returning to a depth, so it stays dirty.
        Reporting clean on a document whose evidence has been discarded is the
        one failure mode here that silently loses a user's work.
        """
        if self._forced_dirty:
            return True
        if self._evicted:
            return True
        return len(self._done) != self._clean_depth

    @property
    def session_path(self) -> str | None:
        """Path this document was last saved to or loaded from, if any."""
        return self._session_path

    @session_path.setter
    def session_path(self, path: str | None) -> None:
        self._session_path = path

    @property
    def last_change_time(self) -> float:
        """``time.time()`` of the most recent mutation, or 0.0 if untouched."""
        return self._last_change

    def observe_log(self, callback: Callable[[], None]) -> Callable[[], None]:
        """Register *callback*, called whenever the undo history changes.

        Distinct from :meth:`observe_dirty`, which fires only on a clean/dirty
        transition. An Edit menu needs more than that: recording a second
        command while already dirty changes what Undo would reverse and what it
        should be called, but crosses no transition at all.
        """
        self._log_observers.append(callback)

        def _dispose() -> None:
            if callback in self._log_observers:
                self._log_observers.remove(callback)

        return _dispose

    def _notify_log(self) -> None:
        for callback in list(self._log_observers):
            callback()

    def observe_dirty(self, callback: Callable[[bool], None]) -> Callable[[], None]:
        """Register *callback*, called with the new dirty state on change.

        Returns a function that unregisters it.  The callback fires only on a
        genuine transition, so a caller may connect a title repaint to it
        directly without adding a second throttle.
        """
        self._observers.append(callback)

        def _dispose() -> None:
            if callback in self._observers:
                self._observers.remove(callback)

        return _dispose

    def mark_saved(self) -> None:
        """Record that the current state has been written to disk."""
        was_dirty = self.is_dirty
        self._clean_depth = len(self._done)
        self._evicted = False
        self._forced_dirty = False
        self._notify(was_dirty)
        self._notify_log()

    def mark_dirty(self) -> None:
        """Record that the workspace holds state no file has.

        Dirtiness is otherwise derived from the log, which cannot express this
        one case: restoring a recovery snapshot puts a whole workspace back
        without recording a single command, so the log is empty, the depth
        matches, and the document would call itself clean while holding work
        that exists in no file the user chose. Cleared by
        :meth:`mark_saved` and by :meth:`clear`, so it never outlives the state
        that justified it.
        """
        was_dirty = self.is_dirty
        self._forced_dirty = True
        self._notify(was_dirty)
        self._notify_log()

    def _notify(self, was_dirty: bool) -> None:
        now_dirty = self.is_dirty
        if now_dirty == was_dirty:
            return
        for callback in list(self._observers):
            callback(now_dirty)

    # ── the log ──────────────────────────────────────────────────────

    def execute(self, command: Command, target: MutationTarget) -> None:
        """Apply *command* to *target* and record it as undoable.

        A command that merges with the one before it replaces that entry rather
        than adding another, so a continuous drag stays a single undo step.
        """
        was_dirty = self.is_dirty
        command.apply(target)
        self._discard_redo()

        if self._done and len(self._done) > self._clean_depth:
            combined = _merged(self._done[-1], command)
            if combined is not None:
                self._done[-1] = combined
                self._last_change = time.time()
                self._notify(was_dirty)
                self._notify_log()
                return

        self._done.append(command)
        self._trim()
        self._last_change = time.time()
        self._notify(was_dirty)
        self._notify_log()

    def record(self, command: Command) -> None:
        """Record an already-applied *command* without re-applying it.

        For mutations the UI performs itself before the bus hears about them.
        Prefer :meth:`execute`; this exists so that wiring an existing widget
        does not require inverting its signal order first.
        """
        was_dirty = self.is_dirty
        self._discard_redo()
        if self._done and len(self._done) > self._clean_depth:
            combined = _merged(self._done[-1], command)
            if combined is not None:
                self._done[-1] = combined
                self._last_change = time.time()
                self._notify(was_dirty)
                self._notify_log()
                return
        self._done.append(command)
        self._trim()
        self._last_change = time.time()
        self._notify(was_dirty)
        self._notify_log()

    def _discard_redo(self) -> None:
        """Drop the redo stack after a new command diverges from it.

        Those commands are unreachable from here on, so anything they hold for
        undo's benefit is released with them.  If the last save point sat on
        that discarded redo branch, no remaining depth represents the saved
        file until the user saves again.
        """
        if not self._undone:
            return
        if self._clean_depth > len(self._done):
            self._clean_depth = len(self._done)
            self._evicted = True
        released(self._undone)
        self._undone.clear()

    def _trim(self) -> None:
        overflow = len(self._done) - self._max_log_entries
        if overflow <= 0:
            return
        # An evicted command can never be undone again, so anything it was
        # holding on undo's behalf must go with it.  Without this the one
        # sanctioned bulk snapshot (ResetSessionCommand) would outlive its
        # usefulness and quietly defeat the memory bound this cap exists for.
        released(self._done[:overflow])
        del self._done[:overflow]
        self._clean_depth -= overflow
        if self._clean_depth < 0:
            self._clean_depth = 0
            self._evicted = True

    def can_undo(self) -> bool:
        """Whether there is a command to undo."""
        return bool(self._done)

    def can_redo(self) -> bool:
        """Whether there is an undone command to redo."""
        return bool(self._undone)

    def undo_label(self) -> str | None:
        """Label of the command :meth:`undo` would reverse."""
        return self._done[-1].label if self._done else None

    def redo_label(self) -> str | None:
        """Label of the command :meth:`redo` would re-apply."""
        return self._undone[-1].label if self._undone else None

    def undo(self, target: MutationTarget) -> bool:
        """Reverse the most recent command.  Returns whether anything happened."""
        if not self._done:
            return False
        was_dirty = self.is_dirty
        command = self._done.pop()
        command.revert(target)
        self._undone.append(command)
        self._last_change = time.time()
        self._notify(was_dirty)
        self._notify_log()
        return True

    def redo(self, target: MutationTarget) -> bool:
        """Re-apply the most recently undone command."""
        if not self._undone:
            return False
        was_dirty = self.is_dirty
        command = self._undone.pop()
        command.apply(target)
        self._done.append(command)
        self._last_change = time.time()
        self._notify(was_dirty)
        self._notify_log()
        return True

    def clear(self) -> None:
        """Drop all history and mark the document clean.

        Called when a session is loaded: undo is session-scoped, and carrying a
        previous session's commands across a load would let undo apply them to
        sources that are no longer there.
        """
        was_dirty = self.is_dirty
        released(self._done)
        released(self._undone)
        self._done.clear()
        self._undone.clear()
        self._clean_depth = 0
        self._evicted = False
        self._forced_dirty = False
        self._notify(was_dirty)
        self._notify_log()

    def __len__(self) -> int:
        return len(self._done)

    def __iter__(self) -> Iterator[Command]:
        return iter(self._done)

    # ── recovery ─────────────────────────────────────────────────────

    def recovery_payload(self, state: Any) -> dict[str, Any]:
        """Wrap a serialised session *state* as a recovery snapshot.

        The snapshot carries the originating path when there was one, so the
        launch-time check can compare it against that file's mtime and stay
        quiet when the saved file is already newer.
        """
        return {
            "recovered_at": time.time(),
            "session_path": self._session_path,
            "state": state,
        }


def released(commands: Sequence[Command]) -> None:
    """Release any bulk state held by *commands* being evicted from the log.

    Only :class:`~avialsync.core.commands.ResetSessionCommand` holds anything,
    but the bus must not know that: a future command that retains something is
    freed correctly without touching this file.
    """
    for command in commands:
        release = getattr(command, "release", None)
        if callable(release):
            release()
