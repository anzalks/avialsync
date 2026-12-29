"""Live physical-prop editing, sidecar jobs, and camera projections."""

from __future__ import annotations

import dataclasses
import math
import re
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np
from PySide6.QtCore import QThread
from PySide6.QtWidgets import QWidget

from avialsync.core.arena_props import (
    ArenaProp,
    arena_expected_clicks,
    triangulate_arena_clicks,
)
from avialsync.core.calibration import CameraModel
from avialsync.core.commands import (
    BatchCommand,
    MoveLadderStepCommand,
    SetLadderLayoutCommand,
    SetLadderStepCommand,
    SetPhysicalPropCommand,
)
from avialsync.core.errors import PropModelError, PropMotionCalibrationError
from avialsync.core.physical_props import (
    LADDER_SUPPORTS,
    STEP_IRREGULARITIES,
    BallBinding,
    BallProp,
    BallSurface,
    BallVisualFrame,
    BeltBinding,
    BeltProp,
    BeltRollers,
    BeltTrack,
    BeltVisualFrame,
    Ladder,
    LadderLayout,
    LadderPoint,
    LadderStep,
    Point3,
    PropStore,
    RungPattern,
    StepClick,
    UnitQuaternion,
    WheelView,
)
from avialsync.core.prop_file import (
    PROP_VERSION,
    PropFileIssue,
    PropKind,
    PropRecord,
    prop_kind,
    prop_path,
)
from avialsync.core.prop_motion_calibration import (
    BallMotionCalibrationProposal,
    BeltMotionCalibrationProposal,
)
from avialsync.core.prop_write_queue import PropWriteQueue
from avialsync.core.visual_prop_tracking import (
    AMBIGUOUS_CROSSING,
    INCONSISTENT_VIEWS,
    MARKS_TOO_CLOSE,
    NOT_RIGID,
    OFF_PATH,
    OFF_SPHERE,
    BallVisualState,
    BeltVisualState,
    ball_visual_problem,
    belt_visual_problem,
    belt_visual_travel,
)
from avialsync.core.wheel import Wheel
from avialsync.engine.prop_file_worker import (
    PropFileReadWorker,
    PropFileWriteWorker,
    PropWriteResult,
)
from avialsync.ui import belt_placement, prop_context, prop_motion
from avialsync.ui.arena_prop_controls import (
    SceneStep,
    arena_camera_drawings,
    arena_placement_prompt,
    arena_scene_steps,
    merge_arena_params,
)
from avialsync.ui.ball_placement_controls import (
    ball_mark_visible_2d,
    ball_placement_prompt,
    fit_ball_from_draft_points,
    is_uncalibrated_2d_ball,
    make_uncalibrated_ball_context,
    project_lens_point,
)
from avialsync.ui.belt_placement_controls import placement_prompt
from avialsync.ui.controllers import (
    calibration_controller,
    rig_paths,
    wheel_controller,
    wheel_display,
    wheel_rotation,
)
from avialsync.ui.i18n import tr
from avialsync.ui.job_manager import on_ui_thread
from avialsync.ui.ladder_pattern_controls import pattern_readiness, seed_steps
from avialsync.ui.optical_prop_controls import OpticalPropController
from avialsync.ui.prop_click_modes import refresh_undo_actions
from avialsync.ui.prop_overlay import UNNAMED, PropDrawing, PropPixel
from avialsync.ui.prop_rename import rename_saved_prop
from avialsync.ui.prop_support_drawing import (
    placement_pixels,
    placement_positions,
    rung_pixels,
    rung_positions,
    side_view_pixels,
)
from avialsync.ui.prop_tracking_channels import (
    cleanup_derived_prop_channels,
    schedule_derived_prop_refresh,
)
from avialsync.ui.props_panel import PropsPanel, PropsTab, irregular_text, support_text

if TYPE_CHECKING:
    from avialsync.ui.main_window import MainWindow


@dataclass
class StepDraft:
    """Unaccepted image observations for one step."""

    ladder: str
    label: str
    points: list[LadderPoint] = field(default_factory=lambda: [LadderPoint()])
    active: int = 0
    minimum_points: int = 1
    before: LadderStep | None = None
    rung: bool = False
    purpose: str = "step"
    """``"step"``, ``"belt_rollers"``, ``"belt_side"``, ``"arena_*"``, or ``"ball_*"``."""
    history: list[tuple[int, str, StepClick | None]] = field(default_factory=list)
    reclicking_active: bool = False


def _ball_rings(ball: BallProp) -> tuple[tuple[str, tuple[Point3, ...]], ...]:
    """Return a sphere wire mesh from declared centre and radius."""
    cx, cy, cz = ball.surface.centre
    radius = ball.surface.radius

    def ring(direction: tuple[float, float, float]) -> Point3:
        return (cx + radius * direction[0], cy + radius * direction[1], cz + radius * direction[2])

    rings: list[tuple[str, tuple[Point3, ...]]] = []
    turns = [math.tau * index / 36 for index in range(36)]
    for latitude in (-60, -30, 0, 30, 60):
        elevation = math.radians(latitude)
        points = tuple(
            ring(
                (
                    math.cos(elevation) * math.cos(turn),
                    math.cos(elevation) * math.sin(turn),
                    math.sin(elevation),
                )
            )
            for turn in turns
        )
        rings.append((f"lat {latitude}", points))
    for longitude in (0, 45, 90, 135):
        angle = math.radians(longitude)
        points = tuple(
            ring(
                (math.cos(turn) * math.cos(angle), math.cos(turn) * math.sin(angle), math.sin(turn))
            )
            for turn in turns
        )
        rings.append((f"lon {longitude}", points))
    return tuple(rings)


def _interpolate(start: Point3, end: Point3, fraction: float) -> Point3:
    return (
        start[0] + fraction * (end[0] - start[0]),
        start[1] + fraction * (end[1] - start[1]),
        start[2] + fraction * (end[2] - start[2]),
    )


def _belt_mesh_lines(belt: BeltProp) -> tuple[tuple[tuple[Point3, ...], bool], ...]:
    """Ribbon faces and measured-width grid lines for display."""
    lines: list[tuple[tuple[Point3, ...], bool]] = []
    quads = belt.surface_quads()
    for index, quad in enumerate(quads):
        lines.append((quad, True))
        subdivisions = (
            (0.25, 0.5, 0.75) if belt.rollers is None or index in (0, len(quads) // 2) else ()
        )
        for fraction in subdivisions:
            lines.append(
                (
                    (
                        _interpolate(quad[0], quad[3], fraction),
                        _interpolate(quad[1], quad[2], fraction),
                    ),
                    False,
                )
            )
    return tuple(lines)


_NUMBERED_STEP_RE = re.compile(r"^(?:rung|step)\s*\d+$", re.IGNORECASE)


def _step_label(step: LadderStep) -> str:
    """Suppress generic 'Rung N' / 'Step N' numbering; keep custom names & anomaly tags."""
    raw = step.label.strip()
    custom = "" if not raw or _NUMBERED_STEP_RE.match(raw) else raw
    if not step.irregular:
        return custom or UNNAMED
    tag = irregular_text(step.irregular)
    return tr("{label} · {tag}").format(label=custom, tag=tag) if custom else tag


def _same_centreline(before: BeltRollers | None, after: BeltRollers | None) -> bool:
    """Whether two roller declarations move a mark identically; width does not."""
    if before is None or after is None:
        return before is after
    return dataclasses.replace(before, width=after.width) == after


def _short_prop_name(name: str) -> str:
    """Keep geometry labels readable over dense camera and 3D views."""
    return name if len(name) <= 12 else name[:11] + "…"


class PropsApp:
    """Small coordinator for props; the document bus owns accepted edits."""

    def __init__(self, window: MainWindow) -> None:
        self.window = window
        self.store = PropStore()
        self.store.observe(self._changed)
        self.wheels = WheelView(self.store)
        self.panel: PropsPanel | None = None
        self.tab: PropsTab | None = None
        self._draft: StepDraft | None = None
        self._checking: str | None = None
        self._visual_tracking: tuple[str, str] | None = None
        self._adopted: set[Path] = set()
        self._discovery_sources: dict[Path, tuple[str, ...]] = {}
        self._known_kinds: dict[str, PropKind] = {}
        self._edited: set[str] = set()
        self._write_queues: dict[Path, PropWriteQueue] = {}
        self._folders: dict[str, Path] = {}
        self._known_sidecars: set[tuple[Path, str]] = set()
        self._display_key: tuple[tuple[str, int], ...] | None = None
        self._display_ladders: tuple[Ladder, ...] = ()
        self._pending_placement: belt_placement.Placement | None = None
        self._pending_ball_camera: str = ""
        self._motion_fitting: set[str] = set()
        self._motion_proposals: dict[
            str, BeltMotionCalibrationProposal | BallMotionCalibrationProposal
        ] = {}
        self._derived_cache_dirs: dict[str, Path] = {}
        self.optical_controller = OpticalPropController(window)

    # What is collecting clicks. Properties so that the panel's Save, Next and
    # Cancel follow every one of the many places that start or end a gesture.

    @property
    def draft(self) -> StepDraft | None:
        return self._draft

    @draft.setter
    def draft(self, value: StepDraft | None) -> None:
        self._draft = value
        self._show_activity()

    @property
    def checking(self) -> str | None:
        return self._checking

    @checking.setter
    def checking(self, value: str | None) -> None:
        self._checking = value
        self._show_activity()

    @property
    def visual_tracking(self) -> tuple[str, str] | None:
        return self._visual_tracking

    @visual_tracking.setter
    def visual_tracking(self, value: tuple[str, str] | None) -> None:
        self._visual_tracking = value
        self._show_activity()

    def _show_activity(self) -> None:
        if self.panel is not None:
            draft = self._draft
            arena_ready = (
                draft is not None
                and draft.purpose.startswith("arena_")
                and sum(1 for pt in draft.points if pt.clicks) >= 2
            )
            self.panel.set_arena_anchors_ready(arena_ready)
            self.panel.set_activity(
                draft is not None,
                self._checking is not None or self._visual_tracking is not None,
                can_previous=draft is not None and draft.active > 0,
                can_undo_click=draft is not None and bool(draft.history),
            )
        refresh_undo_actions(self.window)

    def make_panel(self, wheel_tab: QWidget | None = None) -> PropsTab:
        """Create the one inspector and connect its controls."""
        panel = PropsPanel(self.store, self.window)
        panel.create_requested.connect(self.create)
        panel.place_requested.connect(self.start_step)
        panel.previous_point_requested.connect(self.previous_point)
        panel.next_point_requested.connect(self.next_point)
        panel.undo_click_requested.connect(self.undo_draft_click)
        panel.calibration_requested.connect(self.choose_calibration)
        panel.save_step_requested.connect(self.save_step)
        panel.save_next_step_requested.connect(self.save_and_next_step)
        panel.ladder_support_requested.connect(self.set_support)
        panel.step_irregular_requested.connect(self.tag_step)
        panel.belt_placement_requested.connect(self.start_belt_placement)
        panel.rung_count_requested.connect(self.set_rung_count)
        panel.cancel_step_requested.connect(self.cancel_step)
        panel.remove_step_requested.connect(self.remove_step)
        panel.reclick_step_requested.connect(self.reclick_step)
        panel.relabel_step_requested.connect(self.relabel_step)
        panel.move_step_requested.connect(self.move_step)
        panel.save_record_requested.connect(self.save_record)
        panel.belt_bind_requested.connect(self.bind_belt)
        panel.ball_bind_requested.connect(self.bind_ball)
        panel.visual_track_requested.connect(self.start_visual_track)
        panel.visual_clear_requested.connect(self.clear_visual_track)
        panel.visual_lap_requested.connect(self.set_visual_lap)
        panel.motion_check_requested.connect(self.start_check)
        panel.motion_fit_requested.connect(self.fit_motion)
        panel.motion_apply_requested.connect(self.apply_motion)
        panel.remove_prop_requested.connect(self.remove_prop)
        panel.new_prop_requested.connect(self.begin_new_prop)
        panel.rename_prop_requested.connect(self.rename_prop)
        panel.prop_selected.connect(self._show_selected_prop)
        panel.arena_editor.start_clicks_requested.connect(self.start_arena_placement)
        panel.arena_editor.previous_point_requested.connect(self.previous_point)
        panel.arena_editor.next_point_requested.connect(self.next_point)
        panel.arena_editor.undo_click_requested.connect(self.undo_draft_click)
        panel.arena_editor.place_requested.connect(self.save_step)
        panel.arena_editor.cancel_requested.connect(self.cancel_step)
        panel.ball_placement.start_requested.connect(self.start_ball_placement)
        panel.ball_placement.previous_point_requested.connect(self.previous_point)
        panel.ball_placement.next_point_requested.connect(self.next_point)
        panel.ball_placement.undo_click_requested.connect(self.undo_draft_click)
        panel.ball_placement.place_requested.connect(self.save_step)
        panel.ball_placement.cancel_requested.connect(self.cancel_step)
        panel.optical_controls.run_requested.connect(
            lambda: self.optical_controller.run_from_controls(
                panel.optical_controls, panel.current_prop()
            )
        )
        panel.optical_controls.preview_requested.connect(
            lambda: self.optical_controller.preview_from_controls(
                panel.optical_controls, panel.current_prop()
            )
        )
        self.panel = panel
        self._show_activity()
        panel.kind.currentIndexChanged.connect(self._on_kind_switched)
        self.window.video_grid.pane_attached.connect(self._update_create_availability)
        self.window.video_grid.pane_detached.connect(self._update_create_availability)
        self.window.plot_pane.sources_changed.connect(self.dependencies_changed)
        self.tab = PropsTab(panel, wheel_tab, self.window)
        self._update_create_availability()
        return self.tab

    def _on_kind_switched(self) -> None:
        """Clear competing drafts/checks and gate visual tracking to its own kind."""
        self._pending_ball_camera = ""
        if self.draft is not None or self.checking is not None:
            self.draft = None
            self.checking = None
        kind = str(self.panel.kind.currentData() or "") if self.panel is not None else ""
        if kind == "wheel" and self.visual_tracking is not None:
            self.visual_tracking = None
        if kind != "wheel":
            wheel_controller.cancel(self.window, tr("Wheel not added."))
            wheel_controller.stop_checking(self.window)
            wheel_rotation.stop(self.window)
            active_vis = self.visual_tracking is not None and self.visual_tracking[0] == kind
            self.window.video_grid.set_marker_place_mode(active_vis)
            self.refresh()
        self._update_create_availability()

    def choose_calibration(self) -> None:
        """Import or compute a multi-camera calibration directly from Props."""
        calibration_controller.acquire_calibration(
            self.window,
            self._after_calibration_acquired,
            lambda: None,
        )

    def _after_calibration_acquired(self) -> None:
        self._update_create_availability()
        self.dependencies_changed()

    def _re_resolve_calibrated_props(self) -> None:
        """Re-triangulate saved 3D props when camera calibration updates."""
        cameras = wheel_display.camera_models(self.window)
        if not cameras:
            return
        from avialsync.core import prop_file as core_prop_file

        resolver = getattr(core_prop_file, "resolve_with_calibration", None)
        self._display_key = None
        for prop in list(self.store):
            updated: PropRecord | None = None
            if callable(resolver):
                candidate = resolver(prop, cameras)
                if isinstance(candidate, (Ladder, BeltProp, BallProp, Wheel, ArenaProp)):
                    updated = candidate
            elif isinstance(prop, Ladder):
                updated = dataclasses.replace(
                    prop, steps=tuple(s.resolved(cameras) for s in prop.steps)
                )
            if updated is not None and updated != prop:
                self.store.set(prop.name, updated)

    def dependencies_changed(self) -> None:
        """Refresh wheel, belt, and ball motion/overlays and re-resolve calibrated props."""
        self._re_resolve_calibrated_props()
        self._refresh_motion_channels()
        if self.wheels:
            wheel_display.refresh(self.window)
        if any(isinstance(p, (BeltProp, BallProp, ArenaProp, Ladder)) for p in self.store):
            self.window.video_grid.refresh_point_edits()
            self.window.tracking_3d_pane.canvas.set_cursor(self.window.clock.state.t)
            for prop in self.store:
                if isinstance(prop, (BeltProp, BallProp)):
                    schedule_derived_prop_refresh(self.window, prop.name)
            if self.panel is not None:
                cur = self.store.get(self.panel.current_prop())
                if isinstance(cur, (BeltProp, BallProp)):
                    self._saved_visual_feedback(cur)

    def show(self, kind: str | None = None) -> None:
        """Show the inspector from the live Edit action."""
        calibration_controller.calibration_quietly(self.window)
        if self.panel is not None and self.tab is not None:
            if kind is not None:
                index = self.panel.kind.findData(kind)
                if index >= 0:
                    self.panel.kind.setCurrentIndex(index)
            self._update_create_availability()
            self._refresh_motion_channels()
            self.window._left_tabs.setCurrentWidget(self.tab)
            if self.panel.kind.currentData() != "wheel":
                self.panel.name.setFocus()

    def _update_create_availability(self) -> None:
        """Explain missing video context before a creation gesture."""
        calibration_controller.calibration_quietly(self.window)
        panel = self.panel
        if panel is None:
            return
        kind = panel.kind.currentData()
        open_vids = rig_paths.open_videos(self.window.rig_paths)
        if kind == "wheel":
            available = len(self.window.video_grid.pane_paths()) >= 2
            reason = tr("Load at least two camera videos to place a wheel.")
        else:
            available = rig_paths.pose3d_dir(self.window.rig_paths) is not None
            reason = tr("Open a camera video or 3D tracking recording before adding a prop.")
        panel.create_button.setEnabled(available)
        panel.create_button.setToolTip("" if available else reason)
        panel.set_saving_available(rig_paths.pose3d_dir(self.window.rig_paths) is not None)
        panel.set_calibration_needed(
            kind != "wheel" and len(open_vids) >= 2 and self.window._calibration_state is None
        )
        panel.optical_controls.set_cameras(open_vids)

    def create(self, name: str, checked: bool = False) -> None:
        """Add the selected prop kind or toggle wheel placement."""
        if self.panel is not None and self.panel.kind.currentData() == "wheel":
            wheel_controller.toggled(self.window, checked)
            return
        calibration_controller.calibration_quietly(self.window)
        if not name:
            self._status(tr("Enter a ladder name first."))
            return
        try:
            folder = rig_paths.pose3d_dir(self.window.rig_paths)
            if folder is None:
                self._status(
                    tr("Open a camera video or 3D tracking recording before adding a prop.")
                )
                return
            prop_path(folder, name)
            if name.casefold() in {used.casefold() for used in self.store.names()}:
                self._status(tr("That prop name is already used in this recording."))
                return
            ladder = Ladder(name)
        except PropModelError:
            self._status(tr("Choose a filename-safe prop name."))
            return
        self._accept_prop(ladder, tr("Add ladder {name}").format(name=name))
        if self.panel is not None:
            self.panel.select_prop(name, "ladder")

    def begin_new_prop(self) -> None:
        """Enter clean new-prop draft mode without altering any saved prop."""
        if self.panel is None:
            return
        self.cancel_step()
        self._pending_placement = None
        self._pending_ball_camera = ""
        if self.panel.kind.currentData() == "wheel":
            wheel_controller.toggled(self.window, True)
            return
        self.panel.begin_new_prop_draft()
        if self.panel.kind.currentData() == "arena":
            self._status(tr("Enter a name, click arena anchors, then choose Place."))
        else:
            self._status(tr("Enter a name and geometry for the new prop, then choose Save."))

    def _selected_for_edit(self, expected_type: type) -> Any:
        if self.panel is None or self.panel._draft_new_record:
            return None
        cur_name = self.panel.current_prop()
        cur = self.store.get(cur_name) if cur_name else None
        return cur if isinstance(cur, expected_type) else None

    def _accept_or_rename_prop(
        self,
        before: PropRecord | None,
        prop: PropRecord,
        label: str,
    ) -> None:
        if before is None or before.name == prop.name:
            self._accept_prop(prop, label)
            return
        if not prop.context.cameras:
            ctx = before.context if before.context.cameras else prop_context.capture(self.window)
            prop = dataclasses.replace(prop, context=ctx)
        before_sel = self.window.prop_tracking_selection.snapshot()
        after_sel = dict(before_sel)
        if before.name in after_sel:
            after_sel[prop.name] = after_sel.pop(before.name)
        changed_sel = after_sel != before_sel
        cmds = (
            SetPhysicalPropCommand(before.name, before, None, label),
            SetPhysicalPropCommand(
                prop.name,
                None,
                prop,
                label,
                before_prop_selection=before_sel if changed_sel else None,
                after_prop_selection=after_sel if changed_sel else None,
            ),
        )
        self.window.document.execute(BatchCommand(cmds, label=label), self.window._mutations)

    def rename_prop(self, _kind: str, name: str) -> bool:
        """Prompt and rename a saved prop undoably."""
        return rename_saved_prop(self, name)

    def _show_selected_prop(self, kind: str, name: str) -> None:
        """Load declared belt or ball fields for the selected saved record."""
        calibration_controller.calibration_quietly(self.window)
        if self.panel is None or not name or self.panel._draft_new_record:
            return
        self._pending_ball_camera = ""
        prop = self.store.get(name)
        self._refresh_motion_channels()
        self.panel.name.setText(name)
        if kind == "belt" and isinstance(prop, BeltProp):
            if self._pending_placement is None:
                self.panel.set_belt_fields(prop)
        elif kind == "ball" and isinstance(prop, BallProp):
            self.panel.set_ball_fields(prop)
        elif kind == "arena" and isinstance(prop, ArenaProp):
            self.panel.arena_editor.set_fields(prop)
        elif kind == "wheel" and isinstance(prop, Wheel):
            self.window.wheel_panel.select_record(name)
        if isinstance(prop, (BeltProp, BallProp)):
            proposal = self._motion_proposals.get(prop.name)
            self.panel.set_motion_proposal(prop.name, self._proposal_text(prop, proposal))
            self._saved_visual_feedback(prop)

    def _refresh_motion_channels(self) -> None:
        if self.panel is None:
            return
        seen: set[tuple[str, str]] = set()
        channels: list[tuple[str, str, str]] = []
        for row in self.window.plot_pane.channels:
            key = (row.reader.source_id, row.reader.channel_id)
            if key[0] and key not in seen:
                seen.add(key)
                channels.append((*key, f"{key[1]} · {Path(key[0]).name}"))
        self.panel.set_motion_channels(channels)

    def save_belt(self) -> None:
        """Edit the fixed path, invalidating motion only if geometry changes."""
        panel = self.panel
        if panel is None:
            return
        selected = self._selected_for_edit(BeltProp)
        name = panel.name.text().strip() or (selected.name if selected is not None else "")
        try:
            folder = rig_paths.pose3d_dir(self.window.rig_paths)
            if folder is None:
                self._status(
                    tr("Open a camera video or 3D tracking recording before adding a prop.")
                )
                return
            prop_path(folder, name)
            before = selected if selected is not None else self.store.get(name)
            taken = {u.casefold() for u in self.store.names()}
            if before is not None:
                taken.discard(before.name.casefold())
            if name.casefold() in taken:
                self._status(tr("That prop name is already used in this recording."))
                return
            if before is not None and not isinstance(before, BeltProp):
                self._status(tr("That name belongs to a different prop kind."))
                return
            vertices, closed, units, direction, width, normal, roller_values = panel.belt_values()
            rollers = None
            if roller_values is not None:
                if width is None or normal is None:
                    raise PropModelError("Measure the belt width and top direction.")
                rollers = BeltRollers(*roller_values, width, normal)
                vertices = tuple(rollers.point_at(s) for s in rollers.sample_distances())
                closed = True
            mode = str(panel.belt_geometry_mode.currentData() or "")
            corners, side_view = belt_placement.kept(
                self._pending_placement, before if isinstance(before, BeltProp) else None, mode
            )
            if mode == "side" and side_view is None:
                self._status(tr("Click both hubs and the belt top in one camera, then save."))
                return
            declared = BeltProp(
                name,
                BeltTrack(vertices, closed),
                units,
                direction,
                surface_width=width,
                surface_normal=normal,
                rollers=rollers,
                corners=corners,
                side_view=side_view,
            )
            same_direction = isinstance(before, BeltProp) and (
                (before.travel_direction is None and declared.travel_direction is None)
                or (
                    before.travel_direction is not None
                    and declared.travel_direction is not None
                    and all(
                        math.isclose(a, b, abs_tol=1e-4)
                        for a, b in zip(
                            before.travel_direction, declared.travel_direction, strict=True
                        )
                    )
                )
            )
            binding = (
                before.binding
                if isinstance(before, BeltProp)
                and before.track == declared.track
                and _same_centreline(before.rollers, declared.rollers)
                and before.units == units
                and same_direction
                else None
            )
            visual_frames = before.visual_frames if isinstance(before, BeltProp) else ()
            visual_reference = (
                before.visual_reference_frame
                if isinstance(before, BeltProp) and visual_frames
                else None
            )
            belt = dataclasses.replace(
                declared,
                binding=binding,
                visual_frames=visual_frames,
                visual_reference_frame=visual_reference,
            )
        except PropModelError:
            self._status(tr("Check the belt path, surface width and normal, and prop name."))
            return
        label = (
            tr("Edit belt {name}").format(name=name)
            if before
            else tr("Add belt {name}").format(name=name)
        )
        self._accept_or_rename_prop(before, belt, label)
        self._pending_placement = None
        panel.select_prop(name, "belt")
        self._status(
            tr("Belt geometry saved; displacement binding kept.")
            if belt.binding
            else tr("Belt geometry saved; surface motion remains unknown.")
        )
        self._saved_visual_feedback(belt)

    def save_ball(self) -> None:
        """Add or edit a declared sphere without inventing its orientation."""
        panel = self.panel
        if panel is None:
            return
        selected = self._selected_for_edit(BallProp)
        name = panel.name.text().strip() or (selected.name if selected is not None else "")
        try:
            folder = rig_paths.pose3d_dir(self.window.rig_paths)
            if folder is None:
                self._status(
                    tr("Open a camera video or 3D tracking recording before adding a prop.")
                )
                return
            prop_path(folder, name)
            before = selected if selected is not None else self.store.get(name)
            taken = {u.casefold() for u in self.store.names()}
            if before is not None:
                taken.discard(before.name.casefold())
            if name.casefold() in taken:
                self._status(tr("That prop name is already used in this recording."))
                return
            if before is not None and not isinstance(before, BallProp):
                self._status(tr("That name belongs to a different prop kind."))
                return
            centre, radius, units = panel.ball_values()
            marks = before.surface_marks if isinstance(before, BallProp) else ()
            binding = before.binding if isinstance(before, BallProp) else None
            visual_frames = before.visual_frames if isinstance(before, BallProp) else ()
            visual_reference = (
                before.visual_reference_frame
                if isinstance(before, BallProp) and visual_frames
                else None
            )
            if isinstance(before, BallProp) and (
                before.surface != BallSurface(centre, radius) or before.units != units
            ):
                if binding is not None:
                    binding = dataclasses.replace(binding, checks=())
            if self._pending_ball_camera:
                vid_src = next(
                    (
                        v
                        for v in rig_paths.open_videos(self.window.rig_paths)
                        if rig_paths.camera_name(v) == self._pending_ball_camera
                    ),
                    self._pending_ball_camera,
                )
                ball_ctx = make_uncalibrated_ball_context(vid_src, self._pending_ball_camera)
            else:
                ball_ctx = (
                    before.context if isinstance(before, BallProp) else prop_context.PropContext()
                )
            ball = BallProp(
                name,
                BallSurface(centre, radius),
                units,
                marks,
                binding,
                visual_reference,
                visual_frames,
                context=ball_ctx,
            )
        except PropModelError:
            self._status(tr("Check the ball dimensions and choose a filename-safe prop name."))
            return
        self._pending_ball_camera = ""
        label = (
            tr("Edit ball {name}").format(name=name)
            if before
            else tr("Add ball {name}").format(name=name)
        )
        self._accept_or_rename_prop(before, ball, label)
        panel.select_prop(name, "ball")
        self._status(
            tr("Ball geometry saved; orientation binding kept.")
            if ball.binding
            else tr("Ball geometry saved; orientation remains unknown.")
        )
        self._saved_visual_feedback(ball)

    def _saved_visual_feedback(self, prop: BeltProp | BallProp) -> None:
        """Recheck kept camera evidence after declared geometry changes."""
        accepted = self.store.get(prop.name)
        if isinstance(accepted, (BeltProp, BallProp)):
            prop = accepted
        if not prop.visual_frames:
            return
        displayed = prop_context.frame_and_time(self.window, prop, self.window.clock.state.t)
        frames = {item.frame for item in prop.visual_frames}
        frame = (
            displayed[0]
            if displayed is not None and displayed[0] in frames
            else prop.visual_frames[0].frame
        )
        self._visual_feedback(prop, frame, prop_context.models(self.window, prop))

    def bind_belt(self) -> None:
        """Bind a measured displacement channel at the currently displayed frame."""
        panel = self.panel
        belt = self.store.get(panel.current_prop()) if panel is not None else None
        if panel is None or not isinstance(belt, BeltProp):
            return
        channel = panel.belt_channel.currentData()
        found = prop_context.frame_and_time(self.window, belt, self.window.clock.state.t)
        reading = (
            prop_motion.scalar_reading(self.window, channel[0], channel[1], found[1])
            if channel and found
            else None
        )
        if reading is None or found is None:
            self._status(tr("Choose a loaded displacement channel with a reading on this frame."))
            return
        try:
            binding = BeltBinding(
                channel[0],
                channel[1],
                found[0],
                reading,
                panel.belt_reference_distance.value(),
                panel.belt_scale.value(),
            )
            candidate = dataclasses.replace(
                belt,
                binding=binding,
                visual_reference_frame=None,
                visual_frames=(),
                context=prop_context.with_reference_frame(self.window, belt, found[0]),
            )
            candidate.material_point(reading)
        except PropModelError:
            self._status(tr("Set a travel direction along the path and a valid mark distance."))
            return
        self.window.document.execute(
            SetPhysicalPropCommand(belt.name, belt, candidate, tr("Bind belt displacement")),
            self.window._mutations,
        )
        self._status(
            tr("Belt displacement bound at frame {frame}; check a later frame.").format(
                frame=found[0]
            )
        )

    def bind_ball(self) -> None:
        """Bind four same-source quaternion channels and one identified mark."""
        panel = self.panel
        ball = self.store.get(panel.current_prop()) if panel is not None else None
        if panel is None or not isinstance(ball, BallProp):
            return
        keys = [combo.currentData() for combo in panel.ball_channels]
        if any(key is None for key in keys) or len({key[0] for key in keys if key}) != 1:
            self._status(tr("Choose four orientation channels from one source."))
            return
        typed_keys = [key for key in keys if key is not None]
        found = prop_context.frame_and_time(self.window, ball, self.window.clock.state.t)
        mark = tuple(float(field.value()) for field in panel.ball_mark_fields)
        norm = math.hypot(*mark)
        if found is None or norm < 1e-12:
            self._status(tr("Choose a displayed reference frame and a nonzero surface mark."))
            return
        mark = (mark[0] / norm, mark[1] / norm, mark[2] / norm)
        try:
            provisional = dataclasses.replace(ball, surface_marks=(mark,))
            binding = BallBinding(
                typed_keys[0][0],
                tuple(key[1] for key in typed_keys),
                found[0],
                # Read below from the same sample index before accepting the binding.
                UnitQuaternion.identity(),
                invert_quaternion=bool(panel.ball_invert_quaternion.isChecked()),
            )
            provisional = dataclasses.replace(
                provisional, binding=binding, visual_reference_frame=None, visual_frames=()
            )
            raw = prop_motion.orientation_values(self.window, provisional, found[1])
            if raw is None:
                self._status(
                    tr("The four orientation components need one valid synchronized sample.")
                )
                return
            candidate = dataclasses.replace(
                provisional,
                binding=dataclasses.replace(
                    binding, reference_orientation=UnitQuaternion(*raw), reference_values=raw
                ),
                context=prop_context.with_reference_frame(self.window, ball, found[0]),
            )
        except PropModelError:
            self._status(tr("Choose four distinct quaternion channels and a valid surface mark."))
            return
        self.window.document.execute(
            SetPhysicalPropCommand(ball.name, ball, candidate, tr("Bind ball orientation")),
            self.window._mutations,
        )
        self._status(
            tr("Ball orientation bound at frame {frame}; check a later frame.").format(
                frame=found[0]
            )
        )

    def start_visual_track(self, kind: str, name: str) -> None:
        """Collect named marks at displayed frames without inventing motion between them."""
        prop = self.store.get(name)
        if (
            (kind == "belt" and not isinstance(prop, BeltProp))
            or (kind == "ball" and not isinstance(prop, BallProp))
            or not isinstance(prop, (BeltProp, BallProp))
        ):
            return
        if isinstance(prop, BeltProp) and prop.travel_direction is None:
            self._status(tr("Set and save the belt travel direction before visual tracking."))
            return
        if isinstance(prop, BeltProp):
            assert prop.travel_direction is not None
            tangent = tuple(
                b - a for a, b in zip(prop.track.vertices[0], prop.track.vertices[1], strict=True)
            )
            alignment = sum(a * b for a, b in zip(tangent, prop.travel_direction, strict=True))
            if abs(alignment) < 1e-9 * math.hypot(*tangent):
                self._status(tr("Set the belt direction along its first path segment."))
                return
        if self.visual_tracking == (kind, name):
            self.cancel_step()
            return
        needs_3d = not (isinstance(prop, BeltProp) and prop.side_view is not None)
        if (
            needs_3d
            and not prop.context.cameras
            and self.window._calibration_state is None
            and len(rig_paths.open_videos(self.window.rig_paths)) >= 2
        ):
            calibration_controller.acquire_calibration(
                self.window,
                lambda: self._begin_visual_track(kind, name),
                lambda: None,
            )
            return
        self._begin_visual_track(kind, name)

    def _begin_visual_track(self, kind: str, name: str) -> None:
        prop = self.store.get(name)
        if not isinstance(prop, (BeltProp, BallProp)):
            return
        self._update_create_availability()
        self.window._cancel_competing_placement("prop")
        if self.window.clock.state.playing:
            self.window.transport.play_toggled.emit(False)
        self.draft = None
        self.checking = None
        self.visual_tracking = (kind, name)
        self.window.video_grid.set_marker_place_mode(True)
        self._status(
            tr("Click the belt mark in {camera} on each frame.").format(
                camera=prop.side_view.camera
            )
            if isinstance(prop, BeltProp) and prop.side_view is not None
            else tr("Click the same belt mark in two calibrated cameras on each frame.")
            if kind == "belt"
            else tr("Choose A, B, or C; click that ball mark in two cameras on each frame.")
        )

    def clear_visual_track(self, kind: str, name: str) -> None:
        """Remove visual motion through an inverse command, preserving fixed geometry."""
        prop = self.store.get(name)
        if (
            (kind == "belt" and not isinstance(prop, BeltProp))
            or (kind == "ball" and not isinstance(prop, BallProp))
            or not isinstance(prop, (BeltProp, BallProp))
            or not prop.visual_frames
        ):
            return
        if isinstance(prop, BeltProp):
            changed: BeltProp | BallProp = dataclasses.replace(
                prop, visual_reference_frame=None, visual_frames=()
            )
        else:
            changed = dataclasses.replace(prop, visual_reference_frame=None, visual_frames=())
        self.window.document.execute(
            SetPhysicalPropCommand(name, prop, changed, tr("Clear visual prop track")),
            self.window._mutations,
        )
        self.cancel_step()

    def set_visual_lap(self, name: str) -> None:
        """Accept the user's explicit winding for one observed closed-path frame."""
        belt = self.store.get(name)
        panel = self.panel
        if not isinstance(belt, BeltProp) or panel is None:
            return
        reference = prop_context.frame_and_time(self.window, belt, self.window.clock.state.t)
        if reference is None:
            return
        if not belt.track.closed:
            return
        before = next((item for item in belt.visual_frames if item.frame == reference[0]), None)
        if before is None or not before.point.clicks:
            self._status(tr("Click the belt mark on this frame before setting its lap count."))
            return
        observed = dataclasses.replace(before, lap=panel.belt_lap.value())
        frames = tuple(
            observed if item.frame == before.frame else item for item in belt.visual_frames
        )
        changed = dataclasses.replace(belt, visual_frames=frames)
        self.window.document.execute(
            SetPhysicalPropCommand(name, belt, changed, tr("Set belt visual lap count")),
            self.window._mutations,
        )
        self._status(
            tr("Belt mark lap count set to {count} at frame {frame}.").format(
                count=observed.lap, frame=observed.frame
            )
        )

    def _record_visual_click(self, video: str, x: float, y: float) -> None:
        """Save one actual camera observation at the reference pane's current frame."""
        tracking = self.visual_tracking
        if tracking is None:
            return
        _kind, name = tracking
        prop = self.store.get(name)
        if not isinstance(prop, (BeltProp, BallProp)):
            return
        reference = prop_context.frame_and_time(self.window, prop, self.window.clock.state.t)
        camera_frame = prop_motion.frame_time(self.window, video, self.window.clock.state.t)
        if (
            reference is None
            or camera_frame is None
            or reference[0] < 0
            or camera_frame[0] < 0
            or not isinstance(prop, (BeltProp, BallProp))
        ):
            self._status(tr("Show a video frame before recording a visual prop mark."))
            return
        frame = reference[0]
        click = StepClick(rig_paths.camera_name(video), camera_frame[0], float(x), float(y))
        cameras = prop_context.models(self.window, prop)
        changed: BeltProp | BallProp = (
            self._visual_belt_click(prop, frame, click, cameras)
            if isinstance(prop, BeltProp)
            else self._visual_ball_click(prop, frame, click, cameras)
        )
        self.window.document.execute(
            SetPhysicalPropCommand(name, prop, changed, tr("Record visual prop mark")),
            self.window._mutations,
        )
        self._visual_feedback(changed, frame, cameras)

    @staticmethod
    def _visual_belt_click(
        prop: BeltProp, frame: int, click: StepClick, cameras: dict[str, CameraModel]
    ) -> BeltProp:
        """Replace one camera's belt observation without losing its other views."""
        before = next((item for item in prop.visual_frames if item.frame == frame), None)
        observed = before or BeltVisualFrame(frame)
        observed = dataclasses.replace(
            observed, point=observed.point.with_click(click).resolved(cameras)
        )
        frames = tuple(item for item in prop.visual_frames if item.frame != frame) + (observed,)
        return dataclasses.replace(
            prop,
            binding=None,
            visual_reference_frame=prop.visual_reference_frame
            if prop.visual_reference_frame is not None
            else frame,
            visual_frames=tuple(sorted(frames, key=lambda item: item.frame)),
        )

    def _visual_ball_click(
        self, prop: BallProp, frame: int, click: StepClick, cameras: dict[str, CameraModel]
    ) -> BallProp:
        """Replace one named landmark's camera observation on this frame."""
        mark_index = int(self.panel.ball_visual_mark.currentData()) if self.panel else 0
        before = next((item for item in prop.visual_frames if item.frame == frame), None)
        observed = before or BallVisualFrame(frame)
        marks = list(observed.marks)
        marks[mark_index] = marks[mark_index].with_click(click).resolved(cameras)
        observed = dataclasses.replace(observed, marks=(marks[0], marks[1], marks[2]))
        frames = tuple(item for item in prop.visual_frames if item.frame != frame) + (observed,)
        return dataclasses.replace(
            prop,
            binding=None,
            visual_reference_frame=prop.visual_reference_frame
            if prop.visual_reference_frame is not None
            else frame,
            visual_frames=tuple(sorted(frames, key=lambda item: item.frame)),
        )

    def _visual_feedback(
        self, changed: BeltProp | BallProp, frame: int, cameras: dict[str, CameraModel]
    ) -> None:
        """Report fit quality and ambiguity without changing the raw observations."""
        result = prop_motion.visual_state(self.window, changed, frame)
        if isinstance(changed, BeltProp) and isinstance(result, BeltVisualState):
            travel = belt_visual_travel(changed, frame, cameras)
            detail = (
                tr("Signed travel {distance:g} {unit}.").format(
                    distance=travel, unit=changed.units or tr("calibration units")
                )
                if travel is not None
                else tr("Position solved; set lap counts for signed travel.")
            )
            self._status(
                tr("Frame {frame}: {detail} Offset {offset:.3g}; fit {error:.1f} px.").format(
                    frame=frame, detail=detail, offset=result.offset, error=result.error_px
                )
            )
        elif isinstance(result, BallVisualState):
            self._status(
                tr("Frame {frame}: rotation fit {residual:.3g}; pixel error {error:.1f}.").format(
                    frame=frame, residual=result.residual, error=result.error_px
                )
            )
        else:
            problem = (
                belt_visual_problem(changed, frame, cameras)
                if isinstance(changed, BeltProp)
                else ball_visual_problem(changed, frame, cameras)
            )
            reason = {
                OFF_PATH: tr("The mark is off the declared belt path; check its points and units."),
                INCONSISTENT_VIEWS: tr("The camera clicks disagree; check clicks and calibration."),
                AMBIGUOUS_CROSSING: tr("The belt path crosses here; mark position is ambiguous."),
                OFF_SPHERE: tr(
                    "The marks are off the declared sphere; check centre, radius and units."
                ),
                MARKS_TOO_CLOSE: tr("The ball marks are too close to distinguish rotation."),
                NOT_RIGID: tr("The ball marks do not move as one sphere; check their identities."),
            }.get(problem or "", tr("More calibrated camera views or landmarks are needed."))
            self._status(tr("Frame {frame} saved; {reason}").format(frame=frame, reason=reason))

    def start_check(self, kind: str, name: str) -> None:
        """Take the next video click as a later-frame motion check."""
        prop = self.store.get(name)
        if (
            (kind == "belt" and not isinstance(prop, BeltProp))
            or (kind == "ball" and not isinstance(prop, BallProp))
            or not isinstance(prop, (BeltProp, BallProp))
            or prop.binding is None
        ):
            return
        if self.checking == name:
            self.cancel_step()
            return
        needs_3d = not (isinstance(prop, BeltProp) and prop.side_view is not None)
        if (
            needs_3d
            and not prop.context.cameras
            and self.window._calibration_state is None
            and len(rig_paths.open_videos(self.window.rig_paths)) >= 2
        ):
            calibration_controller.acquire_calibration(
                self.window,
                lambda: self._begin_check(name),
                lambda: None,
            )
            return
        self._begin_check(name)

    def _begin_check(self, name: str) -> None:
        prop = self.store.get(name)
        if not isinstance(prop, (BeltProp, BallProp)) or prop.binding is None:
            return
        self._update_create_availability()
        self.window._cancel_competing_placement("prop")
        if self.window.clock.state.playing:
            self.window.transport.play_toggled.emit(False)
        self.draft = None
        self.visual_tracking = None
        self.checking = name
        self.window.video_grid.set_marker_place_mode(True)
        self._status(
            tr("Click the identified moving mark on a later frame in {camera}.").format(
                camera=prop.side_view.camera
            )
            if isinstance(prop, BeltProp) and prop.side_view is not None
            else tr("Click the identified moving mark on a later frame in any calibrated camera.")
        )

    @staticmethod
    def _proposal_text(
        prop: BeltProp | BallProp,
        proposal: BeltMotionCalibrationProposal | BallMotionCalibrationProposal | None,
    ) -> str | None:
        """Describe an unaccepted video-motion proposal in the prop's own terms."""
        if proposal is None:
            return None
        if isinstance(prop, BeltProp) and isinstance(proposal, BeltMotionCalibrationProposal):
            return tr(
                "Video proposal from {count} checks: RMS {rms:.1f} px. Review and apply it."
            ).format(count=proposal.observation_count, rms=proposal.rms_px or 0.0)
        if isinstance(prop, BallProp) and isinstance(proposal, BallMotionCalibrationProposal):
            return tr(
                "Video proposal from {count} checks: RMS {rms:.1f} px. Review and apply it."
            ).format(count=proposal.observation_count, rms=proposal.rms_px or 0.0)
        return None

    def _finish_motion_fit(
        self,
        name: str,
        prop: BeltProp | BallProp,
        proposal: BeltMotionCalibrationProposal | BallMotionCalibrationProposal | None,
        message: str = "",
    ) -> None:
        """Keep a proposal only while the exact saved evidence still matches."""
        self._motion_fitting.discard(name)
        current = self.store.get(name)
        if current != prop:
            return
        if proposal is None:
            self.window.report_failure(
                PropMotionCalibrationError(message), doing=tr("Fitting prop motion to video")
            )
            return
        self._motion_proposals[name] = proposal
        text = self._proposal_text(prop, proposal)
        if self.panel is not None:
            self.panel.set_motion_proposal(name, text)
        if text is not None:
            self._status(text)

    def fit_motion(self, kind: str, name: str) -> None:
        """Build a non-mutating belt or ball video-alignment proposal in a worker."""
        from avialsync.engine.prop_motion_calibration_worker import PropMotionCalibrationWorker

        prop = self.store.get(name)
        if (
            name in self._motion_fitting
            or (kind == "belt" and not isinstance(prop, BeltProp))
            or (kind == "ball" and not isinstance(prop, BallProp))
        ):
            return
        if not isinstance(prop, (BeltProp, BallProp)) or prop.binding is None:
            return
        checks = prop.binding.checks
        if len(checks) < 3:
            self._status(tr("Save at least three video checks before fitting motion."))
            return
        ref_reading, ref_orientation = prop_motion.reference_baseline(self.window, prop)
        resampled = prop_motion.resampled_prop_for_fit(self.window, prop)
        worker = PropMotionCalibrationWorker(
            resampled,
            prop_context.models(self.window, prop),
            reference_reading=ref_reading,
            reference_orientation=ref_orientation,
        )
        self._motion_fitting.add(name)

        def finished(
            proposal: BeltMotionCalibrationProposal | BallMotionCalibrationProposal,
        ) -> None:
            self._finish_motion_fit(name, prop, proposal)

        def failed(message: str) -> None:
            self._finish_motion_fit(name, prop, None, message)

        def wire(thread: QThread) -> None:
            worker.finished.connect(on_ui_thread(finished, self.window))
            worker.error.connect(on_ui_thread(failed, self.window))
            worker.finished.connect(thread.quit)
            worker.error.connect(thread.quit)

        self.window._run_job(
            worker,
            label=tr("Fitting {kind} motion to video").format(kind=kind),
            configure=wire,
        )

    def apply_motion(self, kind: str, name: str) -> None:
        """Accept one explicitly reviewed video-alignment proposal through the command bus."""
        prop = self.store.get(name)
        proposal = self._motion_proposals.get(name)
        if (
            kind == "belt"
            and isinstance(prop, BeltProp)
            and isinstance(proposal, BeltMotionCalibrationProposal)
            and prop.binding is not None
        ):
            belt_binding = dataclasses.replace(
                prop.binding,
                reference_reading=(
                    prop.binding.reference_reading
                    if proposal.reference_reading is None
                    else proposal.reference_reading
                ),
                reference_distance=proposal.reference_distance,
                units_per_reading=proposal.units_per_reading,
            )
            changed: BeltProp | BallProp = dataclasses.replace(prop, binding=belt_binding)
        elif (
            kind == "ball"
            and isinstance(prop, BallProp)
            and isinstance(proposal, BallMotionCalibrationProposal)
            and prop.binding is not None
        ):
            correction = proposal.orientation_correction
            ref_q = proposal.reference_orientation
            ball_binding = dataclasses.replace(
                prop.binding,
                reference_orientation=(
                    prop.binding.reference_orientation if ref_q is None else ref_q
                ),
                reference_values=(
                    prop.binding.reference_values
                    if ref_q is None or prop.binding.reference_values is None
                    else (ref_q.w, ref_q.x, ref_q.y, ref_q.z)
                ),
                orientation_correction=(correction.w, correction.x, correction.y, correction.z),
            )
            changed = dataclasses.replace(prop, binding=ball_binding)
        else:
            return
        del self._motion_proposals[name]
        self.window.document.execute(
            SetPhysicalPropCommand(
                name,
                prop,
                changed,
                tr("Apply {kind} video motion fit").format(kind=kind),
            ),
            self.window._mutations,
        )
        self._status(
            tr("{kind} video motion fit applied. Undo restores the earlier binding.").format(
                kind=kind.capitalize()
            )
        )

    def remove_prop(self, kind: str, name: str) -> None:
        """Remove one saved prop, stopping only its own unfinished workflows."""
        prop = self.store.get(name)
        if prop is None or prop_kind(prop) != kind:
            return
        if isinstance(prop, Wheel):
            # Wheel verification/rotation has specialized ownership cleanup.
            wheel_controller.remove(self.window, name)
            return
        if (
            (self.draft is not None and self.draft.ladder == name)
            or self.checking == name
            or (self.visual_tracking is not None and self.visual_tracking[1] == name)
        ):
            self.cancel_step()
        before_sel = self.window.prop_tracking_selection.snapshot()
        after_sel = {k: v for k, v in before_sel.items() if k != name}
        changed_sel = before_sel != after_sel
        self.window.document.execute(
            SetPhysicalPropCommand(
                name,
                prop,
                None,
                tr("Remove {kind} {name}").format(kind=kind, name=name),
                before_prop_selection=before_sel if changed_sel else None,
                after_prop_selection=after_sel if changed_sel else None,
            ),
            self.window._mutations,
        )
        self._status(tr("Removed {kind} {name}.").format(kind=kind, name=name))

    def start_arena_placement(self) -> None:
        """Start collecting anchor clicks for an ArenaProp in 2D PlaneView or 3D."""
        panel = self.panel
        if panel is None:
            return
        open_vids = rig_paths.open_videos(self.window.rig_paths)
        is_3d = panel.arena_editor.is_3d_mode()
        if is_3d:
            if len(open_vids) < 2:
                self._status(
                    tr(
                        "Load at least two camera videos for 3D arena placement, "
                        "or use single-camera mode."
                    )
                )
                return
            if self.window._calibration_state is None:
                calibration_controller.acquire_calibration(
                    self.window, lambda: self._begin_arena_placement(True), lambda: None
                )
                return
        elif not open_vids:
            self._status(tr("Open a camera video before clicking arena anchors."))
            return
        self._begin_arena_placement(is_3d)

    def _seed_arena_points(
        self,
        saved: ArenaProp | None,
        shape: str,
        is_3d: bool,
    ) -> list[LadderPoint]:
        if saved is None or saved.shape != shape or not saved.clicks:
            return [LadderPoint()]
        expected = 2 if shape == "operant_lever" else arena_expected_clicks(shape)
        cameras = wheel_display.camera_models(self.window)
        grouped = getattr(saved, "anchor_clicks", None)
        if grouped:
            pts = [LadderPoint(tuple(grp)).resolved(cameras) for grp in grouped if grp]
            return pts if pts else [LadderPoint()]
        if not is_3d and not saved.has_3d():
            pts = [LadderPoint((c,)) for c in saved.clicks[:expected]]
            return pts if pts else [LadderPoint()]
        if is_3d and saved.has_3d():
            buckets: list[list[StepClick]] = []
            current: list[StepClick] = []
            seen_cams: set[str] = set()
            for clk in saved.clicks:
                if clk.camera in seen_cams:
                    buckets.append(current)
                    current = [clk]
                    seen_cams = {clk.camera}
                else:
                    current.append(clk)
                    seen_cams.add(clk.camera)
            if current:
                buckets.append(current)
            pts = [LadderPoint(tuple(b)).resolved(cameras) for b in buckets[:expected]]
            return pts if pts else [LadderPoint()]
        return [LadderPoint()]

    def _begin_arena_placement(self, is_3d: bool) -> None:
        panel = self.panel
        if panel is None:
            return
        shape = panel.arena_editor.current_shape()
        selected = self._selected_for_edit(ArenaProp)
        seeded = self._seed_arena_points(selected, shape, is_3d)
        self._update_create_availability()
        self.window._cancel_competing_placement("prop")
        if self.window.clock.state.playing:
            self.window.transport.play_toggled.emit(False)
        self.checking = None
        self.visual_tracking = None
        expected = 2 if shape == "operant_lever" else arena_expected_clicks(shape)
        self.draft = StepDraft(
            selected.name if selected is not None else "",
            tr("arena anchor"),
            points=seeded,
            minimum_points=expected,
            purpose="arena_3d" if is_3d else "arena_2d",
            reclicking_active=bool(seeded[0].clicks),
        )
        self.window.video_grid.set_marker_place_mode(True)
        self._status(arena_placement_prompt(shape, 0, is_3d))
        self.refresh()

    def _finish_arena_placement(self, draft: StepDraft) -> bool:
        """Build or update an ArenaProp from clicked 2D or 3D anchors."""
        panel = self.panel
        if panel is None:
            return False
        selected = self._selected_for_edit(ArenaProp)
        name = (
            panel.name.text().strip()
            or draft.ladder
            or (selected.name if selected is not None else "")
        )
        if not name:
            name = panel.arena_editor.current_shape()
            panel.name.setText(name)
        is_3d = draft.purpose == "arena_3d"
        non_empty = [pt for pt in draft.points if pt.clicks]
        if len(non_empty) < 2:
            self._status(tr("Click at least two arena anchor points before placing."))
            return False
        if is_3d:
            cameras = wheel_display.camera_models(self.window)
            pts_3d = triangulate_arena_clicks([pt.clicks for pt in non_empty], cameras)
            if len(pts_3d) < 2:
                self._status(tr("Click each anchor in at least two calibrated cameras."))
                return False
            flat_clicks = tuple(c for pt in non_empty for c in pt.clicks)
            cam_name = ""
        else:
            flat_clicks = tuple(pt.clicks[0] for pt in non_empty if pt.clicks)
            cam_name = flat_clicks[0].camera if flat_clicks else ""
            pts_3d = ()
        anchor_groups = tuple(tuple(pt.clicks) for pt in non_empty)
        self.cancel_step()
        return self._commit_arena(
            name,
            clicks=flat_clicks,
            points_3d=pts_3d,
            camera=cam_name,
            anchor_clicks=anchor_groups,
        )

    def save_arena(self) -> None:
        """Save or update an ArenaProp's parameters and geometry."""
        panel = self.panel
        if panel is None:
            return
        if self.draft is not None and self.draft.purpose.startswith("arena_"):
            self._finish_arena_placement(self.draft)
            return
        selected = self._selected_for_edit(ArenaProp)
        name = panel.name.text().strip() or (selected.name if selected is not None else "")
        if not name:
            self._status(tr("Enter an arena name first."))
            return
        before = selected if selected is not None else self.store.get(name)
        clicks = before.clicks if isinstance(before, ArenaProp) else ()
        pts_3d = before.points_3d if isinstance(before, ArenaProp) else ()
        camera = before.camera if isinstance(before, ArenaProp) else ""
        if not clicks and not pts_3d:
            self._status(tr("Click arena anchors in the camera view(s) before saving."))
            return
        anchor_groups = (
            getattr(before, "anchor_clicks", ()) if isinstance(before, ArenaProp) else ()
        )
        self._commit_arena(
            name,
            clicks=clicks,
            points_3d=pts_3d,
            camera=camera,
            anchor_clicks=anchor_groups,
        )

    def _build_arena_instance(
        self,
        name: str,
        before: ArenaProp | None,
        clicks: tuple[StepClick, ...],
        points_3d: tuple[Point3, ...],
        camera: str,
        anchor_clicks: tuple[tuple[StepClick, ...], ...],
    ) -> ArenaProp:
        assert self.panel is not None
        active_params = self.panel.arena_editor.current_params()
        merged_params = (
            merge_arena_params(before.params, active_params)
            if before is not None
            else active_params
        )
        kwargs: dict[str, Any] = {
            "name": name,
            "shape": self.panel.arena_editor.current_shape(),
            "clicks": clicks,
            "points_3d": points_3d,
            "params": merged_params,
            "units": self.panel.arena_editor.current_units(),
            "camera": camera,
            "context": before.context if before is not None else prop_context.capture(self.window),
        }
        if anchor_clicks and "anchor_clicks" in ArenaProp.__dataclass_fields__:
            kwargs["anchor_clicks"] = anchor_clicks
        return ArenaProp(**kwargs)

    def _commit_arena(
        self,
        name: str,
        *,
        clicks: tuple[StepClick, ...],
        points_3d: tuple[Point3, ...],
        camera: str,
        anchor_clicks: tuple[tuple[StepClick, ...], ...] = (),
    ) -> bool:
        panel = self.panel
        if panel is None:
            return False
        if not clicks and not points_3d:
            self._status(tr("Click arena anchors in the camera view(s) before saving."))
            return False
        selected = self._selected_for_edit(ArenaProp)
        try:
            folder = rig_paths.pose3d_dir(self.window.rig_paths)
            if folder is None:
                self._status(
                    tr("Open a camera video or 3D tracking recording before adding a prop.")
                )
                return False
            prop_path(folder, name)
            before = selected if selected is not None else self.store.get(name)
            taken = {u.casefold() for u in self.store.names()}
            if before is not None:
                taken.discard(before.name.casefold())
            if name.casefold() in taken:
                self._status(tr("That prop name is already used in this recording."))
                return False
            if before is not None and not isinstance(before, ArenaProp):
                self._status(tr("That name belongs to a different prop kind."))
                return False
            arena = self._build_arena_instance(
                name, before, clicks, points_3d, camera, anchor_clicks
            )
        except PropModelError as err:
            self._status(str(err))
            return False
        self._accept_or_rename_prop(before, arena, tr("Save arena {name}").format(name=name))
        panel.select_prop(name, "arena")
        self._status(tr("Saved arena {name}.").format(name=name))
        return True

    def start_ball_placement(self) -> None:
        """Start collecting 3D surface clicks or 1-camera 2D silhouette rim clicks for Ball."""
        panel = self.panel
        if panel is None:
            return
        open_vids = rig_paths.open_videos(self.window.rig_paths)
        is_3d = panel.ball_placement.is_3d_mode()
        if is_3d:
            if len(open_vids) < 2:
                self._status(
                    tr(
                        "Load at least two camera videos for 3D ball placement, "
                        "or use single-camera 2D rim mode."
                    )
                )
                return
            if self.window._calibration_state is None:
                calibration_controller.acquire_calibration(
                    self.window, lambda: self._begin_ball_placement(True), lambda: None
                )
                return
        elif not open_vids:
            self._status(tr("Open a camera video before clicking the ball rim."))
            return
        self._begin_ball_placement(is_3d)

    def _begin_ball_placement(self, is_3d: bool) -> None:
        panel = self.panel
        if panel is None:
            return
        selected = self._selected_for_edit(BallProp)
        self._update_create_availability()
        self.window._cancel_competing_placement("prop")
        if self.window.clock.state.playing:
            self.window.transport.play_toggled.emit(False)
        self.checking = None
        self.visual_tracking = None
        self.draft = StepDraft(
            selected.name if selected is not None else "",
            tr("ball point"),
            minimum_points=2 if is_3d else 3,
            purpose="ball_3d" if is_3d else "ball_2d",
        )
        self.window.video_grid.set_marker_place_mode(True)
        self._status(ball_placement_prompt(is_3d, 0))
        self.refresh()

    def _finish_ball_placement(self, draft: StepDraft) -> bool:
        panel = self.panel
        if panel is None:
            return False
        is_3d = draft.purpose == "ball_3d"
        cameras = wheel_display.camera_models(self.window)
        outcome = fit_ball_from_draft_points(
            draft.points,
            is_3d=is_3d,
            cameras=cameras,
            nominal_radius=panel.ball_radius.value(),
        )
        if isinstance(outcome, str):
            self._status(outcome)
            return False
        surface, uncal_cam = outcome
        for field_spin, val in zip(panel.ball_centre_fields, surface.centre, strict=True):
            field_spin.setValue(float(val))
        panel.ball_radius.setValue(float(surface.radius))
        self._pending_ball_camera = uncal_cam
        self.cancel_step()
        selected = self._selected_for_edit(BallProp)
        target_name = panel.name.text().strip() or (selected.name if selected is not None else "")
        if target_name:
            self.save_ball()
        else:
            self._status(tr("Ball fitted from clicks; enter a name and choose Save."))
        return True

    def start_belt_placement(self, mode: str) -> None:
        """Collect four clicks that place measured rollers, in 3D or in one view."""
        if self.panel is None or mode not in ("rollers", "side"):
            return
        if mode == "rollers" and self.window._calibration_state is None:
            open_vids = rig_paths.open_videos(self.window.rig_paths)
            if len(open_vids) < 2:
                self._status(
                    tr(
                        "Load at least two camera videos for 3D belt placement, "
                        "or use one-camera side view."
                    )
                )
                return
            calibration_controller.acquire_calibration(
                self.window,
                lambda: self._begin_belt_placement("rollers"),
                lambda: None,
            )
            return
        self._begin_belt_placement(mode)

    def _begin_belt_placement(self, mode: str) -> None:
        if self.panel is None:
            return
        selected = self._selected_for_edit(BeltProp)
        seeded: list[LadderPoint] = [LadderPoint()]
        if selected is not None:
            cameras = prop_context.models(self.window, selected)
            if mode == "rollers" and selected.corners:
                seeded = [pt.resolved(cameras) for pt in selected.corners]
            elif mode == "side" and selected.side_view is not None:
                seeded = [
                    LadderPoint((StepClick(selected.side_view.camera, 0, px, py),))
                    for px, py in selected.side_view.pixels
                ]
        self._update_create_availability()
        self.window._cancel_competing_placement("prop")
        if self.window.clock.state.playing:
            self.window.transport.play_toggled.emit(False)
        self.checking = None
        self.visual_tracking = None
        self.draft = StepDraft(
            selected.name if selected is not None else "",
            tr("belt placement"),
            points=seeded,
            minimum_points=4,
            purpose=f"belt_{mode}",
            reclicking_active=bool(seeded[0].clicks),
        )
        self.window.video_grid.set_marker_place_mode(True)
        self._status(placement_prompt(mode, 0))
        self.refresh()

    def _finish_belt_placement(self, draft: StepDraft) -> bool:
        """Fill the belt fields from four clicks and the typed measurements."""
        panel = self.panel
        if panel is None:
            return False
        mode = draft.purpose.removeprefix("belt_")
        if len(draft.points) < 4 or any(not point.clicks for point in draft.points[:4]):
            self._status(tr("Click all four placement points before placing the belt."))
            return False
        saved = self.store.get(draft.ladder)
        cameras = (
            prop_context.models(self.window, saved)
            if saved is not None
            else wheel_display.camera_models(self.window)
        )
        placed = belt_placement.place(
            mode,
            draft.points[:4],
            panel,
            cameras,
        )
        if isinstance(placed, str):
            self._status(placed)
            return False
        self._pending_placement = placed
        self.cancel_step()
        saved = self.store.get(panel.current_prop())
        if isinstance(saved, BeltProp) and saved.name == (panel.name.text().strip() or saved.name):
            self.save_belt()
        else:
            self._status(tr("Belt placed from clicks; name it and save the belt."))
        panel.belt_placement.status.setText(placed.report)
        return True

    def set_support(self, name: str, support: str) -> None:
        """Change how a ladder's rungs are held through one undoable command."""
        ladder = self.store.get(name)
        layout = next((item for item in LADDER_SUPPORTS if item == support), None)
        if not isinstance(ladder, Ladder) or layout is None or ladder.support == layout:
            return
        self.window.document.execute(
            SetLadderLayoutCommand(
                name,
                ladder.layout,
                LadderLayout(layout, ladder.pattern),
                tr("Set ladder support: {layout}").format(layout=support_text(layout)),
            ),
            self.window._mutations,
        )

    def set_rung_count(self, name: str, count: int, between_endpoints: bool = False) -> None:
        """Fill between endpoints, extend from neighbours, or remove the guide."""
        ladder = self.store.get(name)
        if not isinstance(ladder, Ladder):
            return
        pattern = None
        if count:
            draft = self.draft
            pending = draft is not None and draft.ladder == name
            preview = ladder.steps
            if pending:
                assert draft is not None
                if draft.before is not None or draft.purpose != "step":
                    self._status(tr("Finish or cancel the current step before changing spacing."))
                    return
                if not any(p.clicks for p in draft.points):
                    self.cancel_step()
                    pending = False
                else:
                    if len(draft.points) < draft.minimum_points or any(
                        not p.clicks for p in draft.points
                    ):
                        self._status(tr("Click every point before filling the ladder."))
                        return
                    preview = (
                        *preview,
                        LadderStep("__pending__", draft.label, tuple(draft.points)),
                    )
            ready, reason = pattern_readiness(preview, between_endpoints, count, ladder.pattern)
            if not ready:
                self._status(reason)
                return
            if pending:
                if not self.save_step():
                    return
                updated = self.store.get(name)
                assert isinstance(updated, Ladder)
                ladder = updated
            seeds = seed_steps(ladder.steps, between_endpoints, ladder.pattern)
            assert seeds is not None
            pattern = RungPattern(seeds[0].step_id, seeds[1].step_id, count, between_endpoints)
        if pattern == ladder.pattern:
            return
        self.window.document.execute(
            SetLadderLayoutCommand(
                name,
                ladder.layout,
                LadderLayout(ladder.support, pattern),
                tr("Set ladder spacing for {count} steps").format(count=count)
                if pattern is not None
                else tr("Remove ladder spacing guide"),
            ),
            self.window._mutations,
        )
        self._status(
            tr("{count} steps including anchors; guides are estimates.").format(count=count)
            if pattern is not None
            else tr("Only clicked steps are shown.")
        )

    def tag_step(self, name: str, step_id: str, tag: str) -> None:
        """Mark one step irregular, or regular again, without touching its clicks."""
        ladder = self.store.get(name)
        irregular = next((item for item in STEP_IRREGULARITIES if item == tag), None)
        if not isinstance(ladder, Ladder) or irregular is None:
            return
        step = next((item for item in ladder.steps if item.step_id == step_id), None)
        if step is None or step.irregular == irregular:
            return
        self.window.document.execute(
            SetLadderStepCommand(
                name,
                step_id,
                step,
                dataclasses.replace(step, irregular=irregular),
                tr("Tag step {label}").format(label=step.label),
            ),
            self.window._mutations,
        )

    def save_and_next_step(self) -> None:
        """Save this step and start the next of the same kind, for clicking a whole ladder."""
        draft = self.draft
        if draft is None or draft.purpose != "step" or draft.before is not None:
            self.save_step()
            return
        ladder, rung = draft.ladder, draft.rung
        if self.save_step():
            self.start_step(ladder, "", rung)

    def start_step(self, name: str, label: str, rung: bool) -> None:
        """Start collecting a foothold or explicit rung endpoints."""
        ladder = self.store.get(name)
        if not isinstance(ladder, Ladder):
            return
        if (
            not ladder.context.cameras
            and self.window._calibration_state is None
            and len(rig_paths.open_videos(self.window.rig_paths)) >= 2
        ):
            calibration_controller.acquire_calibration(
                self.window,
                lambda: self._begin_step(name, label, rung),
                lambda: self._begin_step(name, label, rung),
            )
            return
        self._begin_step(name, label, rung)

    def _begin_step(self, name: str, label: str, rung: bool) -> None:
        ladder = self.store.get(name)
        if not isinstance(ladder, Ladder):
            return
        self._update_create_availability()
        self.window._cancel_competing_placement("prop")
        if self.window.clock.state.playing:
            self.window.transport.play_toggled.emit(False)
        self.checking = None
        self.visual_tracking = None
        self.draft = StepDraft(
            name,
            label or tr("Step {number}").format(number=len(ladder.steps) + 1),
            minimum_points=2 if rung else 1,
            rung=rung,
        )
        self.window.video_grid.set_marker_place_mode(True)
        self._status(tr("Click this point in each camera where it is visible."))
        self.refresh()

    def _draft_point_prompt(self, draft: StepDraft) -> str:
        if draft.purpose.startswith("belt_"):
            return placement_prompt(draft.purpose.removeprefix("belt_"), draft.active)
        if draft.purpose.startswith("arena_"):
            shape = (
                self.panel.arena_editor.current_shape()
                if self.panel is not None
                else "open_field_box"
            )
            return arena_placement_prompt(shape, draft.active, draft.purpose == "arena_3d")
        if draft.purpose.startswith("ball_"):
            return ball_placement_prompt(draft.purpose == "ball_3d", draft.active)
        return tr("Click point {number} in its visible cameras.").format(number=draft.active + 1)

    def previous_point(self) -> None:
        """Return to the previous point on the active placement draft for single-point re-click."""
        draft = self.draft
        if draft is None or draft.active <= 0:
            return
        draft.active -= 1
        draft.reclicking_active = bool(draft.points[draft.active].clicks)
        self._show_activity()
        self._status(self._draft_point_prompt(draft))
        self.refresh()

    def next_point(self) -> None:
        """Advance to another independently clicked point on the active placement draft."""
        draft = self.draft
        if draft is None or not draft.points[draft.active].clicks:
            self._status(tr("Click the current point in at least one camera first."))
            return
        if draft.purpose.startswith("belt_") and draft.active >= 3:
            self._status(tr("All four points are started; choose Place belt from clicks."))
            return
        if draft.purpose.startswith("arena_") and draft.active + 1 >= draft.minimum_points:
            self._status(
                tr("All {n} arena anchors are started; choose Place arena from clicks.").format(
                    n=draft.minimum_points
                )
            )
            return
        if draft.active + 1 == len(draft.points):
            draft.points.append(LadderPoint())
        draft.active += 1
        draft.reclicking_active = bool(draft.points[draft.active].clicks)
        self._show_activity()
        self._status(self._draft_point_prompt(draft))
        self.refresh()

    def undo_draft_click(self) -> None:
        """Restore the previous observation on the most recently clicked draft point."""
        draft = self.draft
        if draft is None or not draft.history:
            return
        point_idx, cam_name, prev_click = draft.history.pop()
        point = draft.points[point_idx].without_click(cam_name)
        if prev_click is not None:
            point = point.with_click(prev_click)
        prop = self.store.get(draft.ladder)
        cameras = (
            prop_context.models(self.window, prop)
            if prop is not None
            else wheel_display.camera_models(self.window)
        )
        draft.points[point_idx] = point.resolved(cameras)
        draft.active = point_idx
        self._show_activity()
        self._status(
            tr("Undid {camera} click on point {point}.").format(
                camera=cam_name, point=point_idx + 1
            )
        )
        self.refresh()

    def on_clicked(self, video: str, x: float, y: float) -> bool:
        """Record exactly the clicked camera pixel and its displayed frame."""
        if self.visual_tracking is not None:
            if self.panel is not None and self.panel.kind.currentData() != self.visual_tracking[0]:
                return False
            self._record_visual_click(video, x, y)
            return True
        if self.checking is not None:
            prop = self.store.get(self.checking)
            if isinstance(prop, (BeltProp, BallProp)) and prop.binding is not None:
                check = prop_motion.check_click(self.window, prop, video, x, y)
                if check is None:
                    self._status(
                        tr("No predicted mark on this frame; check the camera and channels.")
                    )
                else:
                    # One camera/frame is one observation. Re-clicking it
                    # refines evidence instead of silently giving it extra
                    # numerical weight in a later video fit.
                    kept = tuple(
                        item
                        for item in prop.binding.checks
                        if (item.frame, item.camera) != (check.frame, check.camera)
                    )
                    if isinstance(prop, BeltProp):
                        belt_binding = dataclasses.replace(prop.binding, checks=(*kept, check))
                        changed_belt = dataclasses.replace(prop, binding=belt_binding)
                    else:
                        ball_binding = dataclasses.replace(prop.binding, checks=(*kept, check))
                        changed_ball = dataclasses.replace(prop, binding=ball_binding)
                    changed: BeltProp | BallProp = (
                        changed_belt if isinstance(prop, BeltProp) else changed_ball
                    )
                    self.window.document.execute(
                        SetPhysicalPropCommand(prop.name, prop, changed, tr("Check prop motion")),
                        self.window._mutations,
                    )
                    self._status(
                        tr("Frame {frame} check: {residual:.1f} px from predicted mark.").format(
                            frame=check.frame, residual=check.residual_px
                        )
                    )
                    self.cancel_step()
            return True
        draft = self.draft
        if draft is None:
            return False
        paths = self.window.video_grid.pane_paths()
        if video not in paths:
            return True
        pane = self.window.video_grid.panes[paths.index(video)]
        frame = int(pane.frame_record_at(self.window.clock.state.t)[0])
        click = StepClick(rig_paths.camera_name(video), frame, float(x), float(y))
        if (
            draft.purpose in ("arena_2d", "ball_2d")
            and not draft.reclicking_active
            and any(c.camera == click.camera for c in draft.points[draft.active].clicks)
            and (draft.purpose == "ball_2d" or draft.active + 1 < draft.minimum_points)
        ):
            if draft.active + 1 == len(draft.points):
                draft.points.append(LadderPoint())
            draft.active += 1
        draft.reclicking_active = False
        prev_click = next(
            (c for c in draft.points[draft.active].clicks if c.camera == click.camera),
            None,
        )
        draft.history.append((draft.active, click.camera, prev_click))
        point = draft.points[draft.active].with_click(click)
        prop = self.store.get(draft.ladder)
        cameras = (
            prop_context.models(self.window, prop)
            if prop is not None
            else wheel_display.camera_models(self.window)
        )
        draft.points[draft.active] = point.resolved(cameras)
        self._show_activity()
        if draft.purpose == "arena_2d":
            shape = (
                self.panel.arena_editor.current_shape()
                if self.panel is not None
                else "open_field_box"
            )
            detail = (
                arena_placement_prompt(shape, draft.active + 1, False)
                if draft.active + 1 < draft.minimum_points
                else tr("Ready to choose Place arena from clicks.")
            )
        elif draft.purpose == "belt_side":
            detail = (
                placement_prompt("side", draft.active + 1)
                if draft.active < 3
                else tr("Ready to choose Place belt from clicks.")
            )
        elif draft.purpose == "ball_2d":
            clicked_count = sum(1 for pt in draft.points if pt.clicks)
            detail = (
                tr("Ready to choose Place ball from clicks (or click more rim points).")
                if clicked_count >= 3
                else ball_placement_prompt(False, draft.active + 1)
            )
        elif draft.points[draft.active].xyz is not None:
            detail = tr("3D fit error {error:.1f} px.").format(
                error=draft.points[draft.active].error_px or 0.0
            )
        elif len(cameras) < 2:
            detail = tr("Recorded in single-camera 2D view.")
        else:
            detail = tr("Still 2D; click this point in another calibrated camera.")
        self._status(
            tr("Recorded {camera} at frame {frame} for point {point}. {detail}").format(
                camera=click.camera, frame=frame, point=draft.active + 1, detail=detail
            )
        )
        self.refresh()
        return True

    def save_step(self) -> bool:
        """Accept only the points the user actually clicked; report whether it saved."""
        draft = self.draft
        if draft is None:
            return False
        if draft.purpose.startswith("belt_"):
            return self._finish_belt_placement(draft)
        if draft.purpose.startswith("arena_"):
            return self._finish_arena_placement(draft)
        if draft.purpose.startswith("ball_"):
            return self._finish_ball_placement(draft)
        if len(draft.points) < draft.minimum_points or any(not p.clicks for p in draft.points):
            self._status(tr("Click every point in at least one camera before saving."))
            return False
        closed = bool(self.panel.closed.isChecked()) if self.panel is not None else False
        if closed and len(draft.points) < 3:
            self._status(tr("A closed outline needs at least three clicked points."))
            return False
        tag = str(self.panel.step_irregular.currentData() or "") if self.panel else ""
        step = LadderStep(
            draft.before.step_id if draft.before is not None else uuid.uuid4().hex,
            draft.label,
            tuple(draft.points),
            closed,
            next((item for item in STEP_IRREGULARITIES if item == tag), ""),
        )
        ladder = self.store.get(draft.ladder)
        context = (
            prop_context.capture(self.window)
            if isinstance(ladder, Ladder) and not ladder.context.cameras
            else None
        )
        contexts = (
            (ladder.context, context)
            if isinstance(ladder, Ladder) and context is not None and context.cameras
            else None
        )
        self.window.document.execute(
            SetLadderStepCommand(
                draft.ladder,
                step.step_id,
                draft.before,
                step,
                tr("Edit step {label}").format(label=step.label)
                if draft.before is not None
                else tr("Add step {label}").format(label=step.label),
                contexts=contexts,
            ),
            self.window._mutations,
        )
        self.cancel_step()
        if self.panel is not None and draft.before is None:
            # Irregular places are the exception; the next step starts regular.
            self.panel.step_irregular.setCurrentIndex(0)
        unresolved = sum(point.xyz is None for point in step.points)
        if unresolved:
            self._status(tr("Step saved; {count} point(s) are still 2D.").format(count=unresolved))
        else:
            self._status(tr("Step saved with its original clicks and 3D fit."))
        return True

    def cancel_step(self) -> None:
        """Discard an unfinished prop click or motion check."""
        self.draft = None
        self.checking = None
        self.visual_tracking = None
        self.window.video_grid.set_marker_place_mode(False)
        self.refresh()

    def remove_step(self, name: str, step_id: str) -> None:
        """Delete one step without changing its neighbours."""
        ladder = self.store.get(name)
        if not isinstance(ladder, Ladder):
            return
        for position, step in enumerate(ladder.steps):
            if step.step_id == step_id:
                self.window.document.execute(
                    SetLadderStepCommand(
                        name,
                        step_id,
                        step,
                        None,
                        tr("Remove step {label}").format(label=step.label),
                        position,
                    ),
                    self.window._mutations,
                )
                return

    def reclick_step(self, name: str, step_id: str) -> None:
        """Revisit the exact points and overwrite only cameras the user clicks."""
        ladder = self.store.get(name)
        if not isinstance(ladder, Ladder):
            return
        step = next((item for item in ladder.steps if item.step_id == step_id), None)
        if step is None:
            return
        if (
            not ladder.context.cameras
            and self.window._calibration_state is None
            and len(rig_paths.open_videos(self.window.rig_paths)) >= 2
        ):
            calibration_controller.acquire_calibration(
                self.window,
                lambda: self._begin_reclick_step(name, step_id),
                lambda: self._begin_reclick_step(name, step_id),
            )
            return
        self._begin_reclick_step(name, step_id)

    def _begin_reclick_step(self, name: str, step_id: str) -> None:
        ladder = self.store.get(name)
        if not isinstance(ladder, Ladder):
            return
        step = next((item for item in ladder.steps if item.step_id == step_id), None)
        if step is None:
            return
        self._update_create_availability()
        self.window._cancel_competing_placement("prop")
        if self.window.clock.state.playing:
            self.window.transport.play_toggled.emit(False)
        self.checking = None
        self.visual_tracking = None
        self.draft = StepDraft(
            name,
            step.label,
            list(step.points),
            minimum_points=len(step.points),
            before=step,
            rung=len(step.points) == 2,
        )
        if self.panel is not None:
            self.panel.closed.setChecked(step.closed)
        self.window.video_grid.set_marker_place_mode(True)
        self._status(tr("Re-click point 1 in the cameras you want to correct."))
        self.refresh()

    def relabel_step(self, name: str, step_id: str, label: str) -> None:
        """Rename one step without rebuilding any neighbour or pixel click."""
        ladder = self.store.get(name)
        if not isinstance(ladder, Ladder):
            return
        step = next((item for item in ladder.steps if item.step_id == step_id), None)
        if step is None or step.label == label:
            return
        changed = dataclasses.replace(step, label=label)
        self.window.document.execute(
            SetLadderStepCommand(
                name, step_id, step, changed, tr("Rename step {label}").format(label=label)
            ),
            self.window._mutations,
        )

    def move_step(self, name: str, step_id: str, offset: int) -> None:
        """Reorder one step by index, preserving each observation."""
        ladder = self.store.get(name)
        if not isinstance(ladder, Ladder):
            return
        old = next((i for i, s in enumerate(ladder.steps) if s.step_id == step_id), -1)
        new = old + offset
        if old < 0 or not 0 <= new < len(ladder.steps):
            return
        self.window.document.execute(
            MoveLadderStepCommand(name, step_id, old, new, tr("Reorder ladder step")),
            self.window._mutations,
        )

    def _status(self, message: str) -> None:
        if self.panel is not None:
            self.panel.show_status(message)
        self.window.transport.set_status(message, "info")

    def _changed(self, _name: str | None) -> None:
        self._display_key = None
        if _name is None:
            self._motion_proposals.clear()
            for prop in self.store:
                self._known_kinds[prop.name] = prop_kind(prop)
            for tracked_name in list(self._derived_cache_dirs):
                if self.store.get(tracked_name) is not None:
                    schedule_derived_prop_refresh(self.window, tracked_name)
                else:
                    cleanup_derived_prop_channels(self.window, tracked_name)
        else:
            self._motion_proposals.pop(_name, None)
            if self.panel is not None:
                self.panel.set_motion_proposal(_name, None)
            changed_prop = self.store.get(_name)
            if changed_prop is not None:
                self._known_kinds[_name] = prop_kind(changed_prop)
                if _name in self._derived_cache_dirs:
                    schedule_derived_prop_refresh(self.window, _name)
            else:
                cleanup_derived_prop_channels(self.window, _name)
        if self.panel is not None:
            self.panel.refresh()
        if hasattr(self.window, "_update_tracking_pane_visibility"):
            self.window._update_tracking_pane_visibility()
        self.refresh()

    def _resolved_for_display(self, cameras: dict[str, CameraModel]) -> tuple[Ladder, ...]:
        """Cache derived positions against the current calibration and raw clicks."""
        explicit = int(bool(getattr(self.window._calibration_state, "explicit", False)))
        key = (
            ("__explicit__", explicit),
            *sorted((name, id(model)) for name, model in cameras.items()),
        )
        if key != self._display_key:
            self._display_ladders = tuple(
                dataclasses.replace(
                    ladder,
                    steps=tuple(
                        step.resolved(prop_context.models(self.window, ladder))
                        for step in ladder.steps
                    ),
                )
                for ladder in self.store
                if isinstance(ladder, Ladder)
            )
            self._display_key = key
        return self._display_ladders

    def has_scene_geometry(self) -> bool:
        """Whether a prop contributes actual geometry to the 3D pane."""
        if any(
            isinstance(prop, BallProp)
            or (isinstance(prop, BeltProp) and prop.side_view is None)
            or (isinstance(prop, ArenaProp) and prop.has_3d())
            for prop in self.store
        ):
            return True
        cameras = wheel_display.camera_models(self.window)
        return any(
            point.xyz is not None
            for ladder in self._resolved_for_display(cameras)
            for step in ladder.steps
            for point in step.points
        )

    def refresh(self) -> None:
        """Repaint every pane and the 3D view after a store or draft change."""
        if self.panel is not None:
            draft = self.draft
            pending = (
                tuple(draft.points)
                if draft is not None
                and draft.purpose == "step"
                and draft.before is None
                and draft.ladder == self.panel.current_prop()
                and len(draft.points) >= draft.minimum_points
                and all(p.clicks for p in draft.points)
                else ()
            )
            blocked = (
                draft is not None
                and draft.purpose == "step"
                and draft.ladder == self.panel.current_prop()
                and not pending
                and (draft.before is not None or any(p.clicks for p in draft.points))
            )
            self.panel.set_pattern_draft(pending, blocked=blocked)
        if hasattr(self.window, "video_grid"):
            # A source callback schedules a composite on every presented frame.
            # Keep the empty-session fast path until there is a prop or draft.
            active = self.draft is not None or any(
                not isinstance(prop, Wheel) for prop in self.store
            )
            self.window.video_grid.set_prop_source(self.camera_drawing if active else None)
        if hasattr(self.window, "tracking_3d_pane"):
            self.window.tracking_3d_pane.set_cursor(self.window.clock.state.t)

    def _motion_at(
        self, prop: BeltProp | BallProp, frame: int, t_frame: float
    ) -> tuple[Point3, ...]:
        """Return observed visual marks or the channel-driven mark at this frame."""
        if prop.visual_frames:
            state = prop_motion.visual_state(self.window, prop, frame)
            if isinstance(state, BeltVisualState):
                return (state.point,)
            if isinstance(state, BallVisualState):
                return state.marks
            return ()
        point = prop_motion.material_point(self.window, prop, t_frame)
        return () if point is None else (point,)

    def _visual_pixels(
        self, prop: BeltProp | BallProp, camera: str, frame: int, camera_frame: int
    ) -> list[PropDrawing]:
        """Show actual visual clicks on their own video frame, even before stereo fit."""
        observation = next((item for item in prop.visual_frames if item.frame == frame), None)
        if observation is None:
            return []
        points = (
            (observation.point,) if isinstance(observation, BeltVisualFrame) else observation.marks
        )
        drawings: list[PropDrawing] = []
        for index, point in enumerate(points):
            click = next(
                (
                    item
                    for item in point.clicks
                    if item.camera == camera and item.frame == camera_frame
                ),
                None,
            )
            if click is not None:
                label = tr("mark") if isinstance(prop, BeltProp) else ("A", "B", "C")[index]
                drawings.append((label, ((click.x, click.y, True),), False))
        return drawings

    def camera_drawing(self, video: str, _time: float) -> list[PropDrawing]:
        """Observed pixels first; only solved points may project to another view."""
        camera = rig_paths.camera_name(video)
        cameras = wheel_display.camera_models(self.window)
        ref_t: float | None = None
        drawings: list[PropDrawing] = []
        for ladder in self._resolved_for_display(cameras):
            model = prop_context.camera_for(ladder, video, self.window)
            step_pixels: list[list[PropPixel]] = []
            to_project: list[Point3] = []
            proj_slots: list[tuple[list[PropPixel], int]] = []
            for step in ladder.steps:
                pixels: list[PropPixel] = []
                step_pixels.append(pixels)
                for point in step.points:
                    click = next((c for c in point.clicks if c.camera == camera), None)
                    if click is not None:
                        pixels.append((click.x, click.y, True))
                    elif model is not None and point.xyz is not None:
                        proj_slots.append((pixels, len(pixels)))
                        to_project.append(point.xyz)
                        pixels.append(None)
                    else:
                        pixels.append(None)
            if to_project and model is not None:
                for slot_idx, pt_xyz in enumerate(to_project):
                    projected_px = self._project_declared(model, pt_xyz)
                    if projected_px is not None:
                        target_list, pos = proj_slots[slot_idx]
                        target_list[pos] = projected_px
            for step, pixels in zip(ladder.steps, step_pixels, strict=True):
                if any(pixel is not None for pixel in pixels):
                    drawings.append((_step_label(step), tuple(pixels), step.closed))
            drawings.extend(
                rung_pixels(
                    ladder,
                    step_pixels,
                    project=partial(self._project_declared, model) if model is not None else None,
                    camera_model=model,
                )
            )
        for prop in self.store:
            if isinstance(prop, BeltProp):
                model = prop_context.camera_for(prop, video, self.window)
                project = self._belt_projection(prop, camera, model)
                if project is None:
                    continue
                camera_frame = prop_motion.frame_time(self.window, video, _time)
                if ref_t is None:
                    ref_t = prop_context.reference_query_time(self.window, video, _time)
                reference = prop_context.frame_and_time(self.window, prop, ref_t)
                sample_t = (
                    camera_frame[1]
                    if camera_frame is not None
                    else (reference[1] if reference is not None else _time)
                )
                marks = (
                    self._motion_at(prop, reference[0], sample_t)
                    if reference is not None
                    else (() if prop.visual_frames else self._motion_at(prop, -1, sample_t))
                )
                material = marks[0] if marks else None
                for mesh_points, closed in _belt_mesh_lines(prop):
                    mesh = tuple(project(point) for point in mesh_points)
                    if all(pixel is not None for pixel in mesh):
                        drawings.append(("", mesh, closed))
                if prop.corners is not None:
                    belt_cams = prop_context.models(self.window, prop)
                    drawings.extend(
                        placement_pixels(
                            [corner.resolved(belt_cams) for corner in prop.corners],
                            camera,
                            project,
                            "rollers",
                            named=False,
                        )
                    )
                drawings.extend(side_view_pixels(prop, camera))
                belt_pixels = tuple(project(point) for point in prop.track.vertices)
                if any(pixel is not None for pixel in belt_pixels):
                    drawings.append(
                        (
                            _short_prop_name(prop.name),
                            belt_pixels,
                            prop.track.closed,
                        )
                    )
                observed = next(
                    (
                        item
                        for item in prop.visual_frames
                        if reference and item.frame == reference[0]
                    ),
                    None,
                )
                clicked_here = (
                    observed is not None
                    and camera_frame is not None
                    and any(
                        click.camera == camera and click.frame == camera_frame[0]
                        for click in observed.point.clicks
                    )
                )
                if material is not None and not clicked_here:
                    pixel = project(material)
                    if pixel is not None:
                        drawings.append((tr("mark"), (pixel,), False))
                if reference is not None and camera_frame is not None and prop.visual_frames:
                    drawings.extend(
                        self._visual_pixels(prop, camera, reference[0], camera_frame[0])
                    )
            elif isinstance(prop, BallProp):
                camera_frame = prop_motion.frame_time(self.window, video, _time)
                model = prop_context.camera_for(prop, video, self.window)
                if ref_t is None:
                    ref_t = prop_context.reference_query_time(self.window, video, _time)
                reference = prop_context.frame_and_time(self.window, prop, ref_t)
                sample_t = (
                    camera_frame[1]
                    if camera_frame is not None
                    else (reference[1] if reference is not None else _time)
                )
                marks = (
                    self._motion_at(prop, reference[0], sample_t)
                    if reference is not None
                    else (() if prop.visual_frames else self._motion_at(prop, -1, sample_t))
                )
                if is_uncalibrated_2d_ball(prop, cameras):
                    if prop.context.cameras[0].name == camera:
                        cx, cy, _cz = prop.surface.centre
                        rad = prop.surface.radius
                        circle_px: tuple[PropPixel, ...] = tuple(
                            (
                                cx + rad * math.cos(math.tau * i / 36),
                                cy + rad * math.sin(math.tau * i / 36),
                                False,
                            )
                            for i in range(36)
                        )
                        drawings.append((_short_prop_name(prop.name), circle_px, True))
                else:
                    for ring_index, (_plane, points) in enumerate(_ball_rings(prop)):
                        ball_pixels = tuple(
                            self._project_declared(model, point) for point in points
                        )
                        if any(pixel is not None for pixel in ball_pixels):
                            drawings.append(
                                (
                                    _short_prop_name(prop.name) if ring_index == 0 else "",
                                    ball_pixels,
                                    True,
                                )
                            )
                observed_ball = next(
                    (
                        item
                        for item in prop.visual_frames
                        if reference and item.frame == reference[0]
                    ),
                    None,
                )
                for index, mark in enumerate(marks):
                    if (
                        observed_ball is not None
                        and camera_frame is not None
                        and any(
                            click.camera == camera and click.frame == camera_frame[0]
                            for click in observed_ball.marks[index].clicks
                        )
                    ):
                        continue
                    pixel = ball_mark_visible_2d(prop, mark, camera, model, cameras)
                    if pixel is not None:
                        drawings.append(
                            (
                                ("A", "B", "C")[index] if prop.visual_frames else tr("mark"),
                                (pixel,),
                                False,
                            )
                        )
                if reference is not None and camera_frame is not None and prop.visual_frames:
                    drawings.extend(
                        self._visual_pixels(prop, camera, reference[0], camera_frame[0])
                    )
            elif isinstance(prop, ArenaProp):
                model = prop_context.camera_for(prop, video, self.window)
                drawings.extend(arena_camera_drawings(prop, camera, model, _time))
        draft_model = cameras.get(camera)
        if self.draft is not None and self.draft.ladder:
            draft_owner = self.store.get(self.draft.ladder)
            if draft_owner is not None:
                draft_model = prop_context.camera_for(draft_owner, video, self.window)
        if self.draft is not None and self.draft.purpose.startswith("belt_"):
            drawings.extend(
                placement_pixels(
                    self.draft.points,
                    camera,
                    lambda xyz: self._project_declared(draft_model, xyz),
                    self.draft.purpose.removeprefix("belt_"),
                )
            )
        elif self.draft is not None:
            pixels = []
            for point in self.draft.points:
                click = next((c for c in point.clicks if c.camera == camera), None)
                if click is not None:
                    pixels.append((click.x, click.y, True))
                elif point.xyz is not None:
                    pixels.append(self._project_declared(draft_model, point.xyz))
                else:
                    pixels.append(None)
            if any(pixel is not None for pixel in pixels):
                drawings.append((self.draft.label, tuple(pixels), False))
        return drawings

    def scene_steps(self, _time: float) -> list[tuple[str, tuple[np.ndarray | None, ...], bool]]:
        """Only triangulated points enter 3D; unsolved points stay in camera views."""
        steps: list[tuple[str, tuple[np.ndarray | None, ...], bool]] = []
        for ladder in self._resolved_for_display(wheel_display.camera_models(self.window)):
            for step in ladder.steps:
                positions = tuple(
                    None if point.xyz is None else np.asarray(point.xyz, dtype=np.float64)
                    for point in step.points
                )
                if any(position is not None for position in positions):
                    steps.append(
                        SceneStep(_step_label(step), positions, step.closed, is_solid=True)
                    )
            steps.extend(
                SceneStep(lbl, pts, closed, is_solid=False)
                for lbl, pts, closed in rung_positions(ladder)
            )
        cameras_3d = wheel_display.camera_models(self.window)
        for prop in self.store:
            if isinstance(prop, BeltProp) and prop.side_view is None:
                reference = (
                    prop_context.frame_and_time(self.window, prop, _time)
                    if prop.binding or prop.visual_frames
                    else None
                )
                marks = self._motion_at(prop, reference[0], reference[1]) if reference else ()
                material = marks[0] if marks else None
                steps.extend(
                    (
                        "",
                        tuple(np.asarray(point, dtype=np.float64) for point in mesh_points),
                        closed,
                    )
                    for mesh_points, closed in _belt_mesh_lines(prop)
                )
                steps.extend(placement_positions(prop, prop_context.models(self.window, prop)))
                steps.append(
                    (
                        _short_prop_name(prop.name),
                        tuple(np.asarray(point, dtype=np.float64) for point in prop.track.vertices),
                        prop.track.closed,
                    )
                )
                if material is not None:
                    steps.append(
                        (
                            tr("mark"),
                            (np.asarray(material),),
                            False,
                        )
                    )
            elif isinstance(prop, BallProp) and not is_uncalibrated_2d_ball(prop, cameras_3d):
                reference = (
                    prop_context.frame_and_time(self.window, prop, _time)
                    if prop.binding or prop.visual_frames
                    else None
                )
                marks = self._motion_at(prop, reference[0], reference[1]) if reference else ()
                material = marks[0] if marks else None
                for ring_index, (_plane, points) in enumerate(_ball_rings(prop)):
                    steps.append(
                        (
                            _short_prop_name(prop.name) if ring_index == 0 else "",
                            tuple(np.asarray(point, dtype=np.float64) for point in points),
                            True,
                        )
                    )
                for index, mark in enumerate(marks):
                    steps.append(
                        (
                            ("A", "B", "C")[index] if prop.visual_frames else tr("mark"),
                            (np.asarray(mark),),
                            False,
                        )
                    )
            elif isinstance(prop, ArenaProp):
                steps.extend(arena_scene_steps(prop, _time))
        return steps

    def _belt_projection(
        self, belt: BeltProp, camera: str, model: CameraModel | None
    ) -> Callable[[Point3], PropPixel | None] | None:
        """How this camera shows a belt's geometry, or None where it does not.

        A one-camera belt's coordinates are its side plane's, so only its own
        view can show it, through the plane map its clicks fixed.
        """
        view, rollers = belt.side_view, belt.rollers
        if view is None:
            return lambda point: self._project_declared(model, point)
        if view.camera != camera or rollers is None:
            return None
        try:
            mapping = prop_motion.side_plane_view(view, rollers, model)
        except PropModelError:
            return None

        def project(point: Point3) -> PropPixel | None:
            pixel = mapping.pixel(point[0], point[1])
            return None if pixel is None else (pixel[0], pixel[1], False)

        return project

    @staticmethod
    def _project_declared(camera: CameraModel | None, point: Point3) -> PropPixel | None:
        """Project declared 3D geometry as a guide, honoring depth and distortion cone."""
        return project_lens_point(camera, point)

    def reset(self) -> None:
        """Forget this session's props and discovery state."""
        self.cancel_step()
        cleanup_derived_prop_channels(self.window)
        self.store.clear()
        self._adopted.clear()
        self._discovery_sources.clear()
        self._known_kinds.clear()
        self._edited.clear()
        self._known_sidecars.clear()
        self._folders.clear()
        self._derived_cache_dirs.clear()

    def _accept_prop(self, prop: PropRecord, label: str) -> None:
        """Accept changed declarations once; an unchanged Save retries persistence."""
        before = self.store.get(prop.name)
        if before == prop:
            self.save_prop(prop.name)
            return
        if not prop.context.cameras:
            context = (
                before.context
                if before is not None and before.context.cameras
                else prop_context.capture(self.window)
            )
            prop = dataclasses.replace(prop, context=context)
        if before == prop:
            self.save_prop(prop.name)
            return
        self.window.document.execute(
            SetPhysicalPropCommand(prop.name, before, prop, label), self.window._mutations
        )

    def save_record(self, kind: str, name: str) -> None:
        """The shared Save command; only declaration preparation varies by kind."""
        if kind == "belt":
            self.save_belt()
        elif kind == "ball":
            self.save_ball()
        elif kind == "arena":
            self.save_arena()
        else:
            self.save_prop(name)

    def save_prop(self, name: str) -> None:
        """Re-save an accepted prop, including retrying an earlier failed write.

        Persistence alone changes no accepted evidence and records no undo step.
        Placement drafts must still be explicitly accepted by their own workflow.
        """
        if self.store.get(name) is None:
            return
        if rig_paths.pose3d_dir(self.window.rig_paths) is None:
            self._status(tr("Open a camera video or 3D tracking recording before saving a prop."))
            return
        self.persist(name)

    def persist(self, name: str) -> None:
        """Queue the latest accepted revision, serialized per recording folder."""
        self._edited.add(name)
        folder = self._folders.get(name) or rig_paths.pose3d_dir(self.window.rig_paths)
        if folder is None:
            return
        self._folders[name] = folder
        prop = self.store.get(name)
        kind = prop_kind(prop) if prop is not None else self._known_kinds.get(name, "ladder")
        queue = self._write_queues.setdefault(folder, PropWriteQueue())
        if not queue.enqueue(
            folder,
            name,
            prop,
            kind,
            (folder, name) in self._known_sidecars,
            self.window.session_runtime.generation,
        ):
            return
        worker = PropFileWriteWorker(
            folder,
            name,
            prop,
            kind=kind,
            overwrite_existing=(folder, name) in self._known_sidecars,
            queue=queue,
        )

        def complete(result: PropWriteResult) -> None:
            request = result.request
            if request.generation != self.window.session_runtime.generation:
                return
            if not queue.is_current(request):
                return
            if result.error:
                self.window.notifications.show_warning(
                    tr("Prop {name} could not be saved beside the data.").format(name=request.name),
                    details=result.error,
                    action_label=tr("Retry"),
                    on_action=lambda: self.save_prop(request.name),
                )
            elif result.path is not None:
                self._known_sidecars.add((folder, request.name))
                self.window.notifications.show_success(
                    tr("Prop {name} saved as {file}.").format(
                        name=request.name, file=result.path.name
                    )
                )

        def wire(_thread: QThread) -> None:
            worker.revision_finished.connect(on_ui_thread(complete, self.window))

        self.window._run_job(worker, label=tr("Saving physical prop"), configure=wire)

    def adopt(self, *, force: bool = False) -> None:
        """Load sidecars after the recording folder becomes known."""
        self._update_create_availability()
        folder = rig_paths.pose3d_dir(self.window.rig_paths)
        sources = tuple(rig_paths.open_videos(self.window.rig_paths))
        if folder is None or (
            not force and folder in self._adopted and self._discovery_sources.get(folder) == sources
        ):
            return
        self._adopted.add(folder)
        self._discovery_sources[folder] = sources
        generation = self.window.session_runtime.generation
        worker = PropFileReadWorker(folder, sources, queues=dict(self._write_queues))

        def finished(props: list[PropRecord], issues: list[PropFileIssue]) -> None:
            if (
                generation != self.window.session_runtime.generation
                or self._discovery_sources.get(folder) != sources
            ):
                return
            for issue in issues:
                message = (
                    tr(
                        "Saved prop {file} uses format {found}; this build reads format {expected}."
                    ).format(file=issue.filename, found=issue.detail, expected=PROP_VERSION)
                    if issue.reason == "unsupported_version"
                    else tr(
                        "Saved prop {file} could not be loaded. Check the file and retry."
                    ).format(file=issue.filename)
                )
                self.window.notifications.show_warning(
                    message,
                    details=issue.reason,
                    action_label=tr("Retry"),
                    on_action=lambda: self.adopt(force=True),
                )
            existing = {prop.name: prop for prop in self.store}
            for prop in props:
                if prop.name not in self._edited and prop.name not in existing:
                    existing[prop.name] = prop
                    owner = worker.locations.get(prop.name, folder)
                    self._known_sidecars.add((owner, prop.name))
                    self._folders[prop.name] = owner
            self.store.load(existing.values())
            if existing:
                calibration_controller.calibration_quietly(self.window)
                self.refresh()
                wheel_rotation.offer_session_defaults(self.window)

        def failed(error: str) -> None:
            if generation != self.window.session_runtime.generation:
                return
            self._adopted.discard(folder)
            self.window.notifications.show_warning(
                tr("Saved physical props could not be read."),
                details=error,
                action_label=tr("Retry"),
                on_action=self.adopt,
            )

        def wire(_thread: QThread) -> None:
            worker.finished.connect(on_ui_thread(finished, self.window))
            worker.error.connect(on_ui_thread(failed, self.window))

        self.window._run_job(worker, label=tr("Reading saved physical props"), configure=wire)
