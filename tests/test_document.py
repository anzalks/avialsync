"""Tests for the headless command bus (WP-1, D-087).

Every command is exercised against :class:`FakeTarget` rather than a running
``QApplication``.  That is the point of the ``MutationTarget`` protocol: if
these tests ever need Qt, the boundary has been broken.
"""

from __future__ import annotations

import dataclasses
from typing import Any

import pytest

from avialsync.core.commands import (
    AcceptSyncCommand,
    AddMarkerCommand,
    AddSourceCommand,
    BatchCommand,
    MoveMarkerCommand,
    RelabelMarkerCommand,
    RemoveMarkerCommand,
    RemoveSourceCommand,
    ReorderVideosCommand,
    ResetSessionCommand,
    SetCameraROIsCommand,
    SetChannelVisibleCommand,
    SetEthogramSlotsCommand,
    SetIdentityGroupCommand,
    SetIdentitySwapCommand,
    SetImagingViewCommand,
    SetOriginalTrackerVisibleCommand,
    SetOverlayVisibleCommand,
    SetPhysicalPoseMappingCommand,
    SetPlotViewStateCommand,
    SetPropTrackingSelectionCommand,
    SetReprojectionMarkersCommand,
    SetROICalibrationCommand,
    SetSourceMappingCommand,
    SetSourceMappingsCommand,
    SetSourceVisibleCommand,
    SetStimulusBlinkersCommand,
    SetTrackingVisibleCommand,
    SetVideoLevelsCommand,
    SourceMappingChange,
)
from avialsync.core.document import (
    MAX_LOG_ENTRIES,
    Document,
    MarkerRecord,
    MutationTarget,
    SourceRecord,
)
from avialsync.core.identity_swaps import SwapEvent, SwapGroup
from avialsync.core.physical_props import Ladder, LadderStep, PropStore
from avialsync.core.rois import RectROI


class FakeTarget:
    """A dictionary-backed stand-in for the live application."""

    def __init__(self) -> None:
        self.mappings: dict[str, tuple[float, float]] = {}
        self.markers: list[MarkerRecord] = []
        self.source_visible: dict[str, bool] = {}
        self.channel_visible: dict[tuple[str, str], bool] = {}
        self.overlay_visible: dict[tuple[str, str | None], bool | None] = {}
        self.tracking_visible: dict[tuple[str, str], bool] = {}
        self.tracked_points: dict[tuple[str, str, int], tuple[float, float] | None] = {}
        self.identity_swaps: list[Any] = []
        self.identity_groups: list[tuple[str, Any]] = []
        self.original_tracker_visible = False
        self.custom_markers: dict[tuple[str, int], Any] = {}
        self.wheels: dict[str, Any] = {}
        self.props = PropStore()
        self.sources: dict[str, SourceRecord] = {}
        self.imaging_views: dict[str, dict[str, Any]] = {}
        self.video_levels: dict[str, dict[str, float]] = {}
        self.imaging_layouts: dict[str, dict[str, Any]] = {}
        self.sync_evidence: dict[str, Any] = {}
        self.video_order: tuple[str, ...] = ("cam1", "cam2")
        self.reprojection_markers: dict[str, tuple[str, ...]] = {}
        self.prop_tracking: dict[str, Any] = {}
        self.stimulus_blinkers: tuple[tuple[str, str], ...] = ()
        self.camera_rois: dict[str, tuple[Any, ...]] = {}
        self.roi_calibrations: dict[str, Any] = {}
        self.physical_pose_mappings: dict[str, dict[str, Any]] = {}
        self.plot_view_mode: str = "stacked"
        self.plot_view_pins: tuple[tuple[str, str], ...] = ()
        self.ethogram_slots: tuple[dict[str, Any], ...] = ()
        self.cleared = 0
        self.captures = 0

    def set_source_mapping(self, source_id: str, offset: float, drift_ms_per_hour: float) -> None:
        self.mappings[source_id] = (offset, drift_ms_per_hour)

    def source_mapping(self, source_id: str) -> tuple[float, float]:
        return self.mappings.get(source_id, (0.0, 0.0))

    def restore_alignment_records(self, records: tuple[Any, ...]) -> None:
        for record in records:
            self.sync_evidence[record.target_id] = record

    def add_marker(self, marker: MarkerRecord) -> None:
        self.markers.append(marker)

    def remove_marker(self, marker: MarkerRecord) -> None:
        self.markers = [m for m in self.markers if m != marker]

    def set_marker_label(self, index: int, label: str) -> None:
        self.markers[index] = dataclasses.replace(self.markers[index], label=label)

    def set_marker_span(self, index: int, t_start: float, t_end: float | None) -> None:
        self.markers[index] = dataclasses.replace(self.markers[index], t_start=t_start, t_end=t_end)

    def set_source_visible(self, source_id: str, visible: bool) -> None:
        self.source_visible[source_id] = visible

    def set_channel_visible(self, source_id: str, channel: str, visible: bool) -> None:
        self.channel_visible[(source_id, channel)] = visible

    def set_overlay_visible(
        self, overlay_id: str, camera: str | None, visible: bool | None
    ) -> None:
        self.overlay_visible[(overlay_id, camera)] = visible

    def set_tracking_visible(self, source_id: str, surface: str, visible: bool) -> None:
        self.tracking_visible[(source_id, surface)] = visible

    def set_original_tracker_visible(self, visible: bool) -> None:
        self.original_tracker_visible = visible

    def set_tracked_point(
        self,
        source_id: str,
        point: str,
        index: int,
        position: tuple[float, float] | None,
        shown_as: str = "",
    ) -> None:
        del shown_as  # provenance; it changes nothing about where the value goes
        key = (source_id, point, index)
        if position is None:
            self.tracked_points.pop(key, None)
        else:
            self.tracked_points[key] = position

    def set_identity_swap(self, source_id: str, event: Any, accepted: bool) -> None:
        held = (source_id, event)
        if accepted:
            if held not in self.identity_swaps:
                self.identity_swaps.append(held)
        elif held in self.identity_swaps:
            self.identity_swaps.remove(held)

    def set_identity_group(self, source_id: str, group: Any, present: bool) -> None:
        held = (source_id, group)
        if present and held not in self.identity_groups:
            self.identity_groups.append(held)
        elif not present and held in self.identity_groups:
            self.identity_groups.remove(held)

    def set_custom_marker(self, name: str, frame: int, marker: Any) -> None:
        if marker is None:
            self.custom_markers.pop((name, frame), None)
        else:
            self.custom_markers[(name, frame)] = marker

    def set_wheel(self, name: str, wheel: Any) -> None:
        if wheel is None:
            self.wheels.pop(name, None)
        else:
            self.wheels[name] = wheel

    def set_ladder(self, name: str, ladder: Ladder | None) -> None:
        self.props.set(name, ladder)

    def set_physical_prop(self, name: str, prop: Any) -> None:
        self.props.set(name, prop)

    def set_ladder_step(
        self,
        name: str,
        step_id: str,
        step: LadderStep | None,
        position: int | None = None,
        *,
        context: Any = None,
    ) -> None:
        del context
        self.props.set_step(name, step_id, step, position)

    def move_ladder_step(self, name: str, step_id: str, position: int) -> None:
        self.props.move_step(name, step_id, position)

    def set_ladder_layout(self, name: str, layout: Any) -> None:
        self.props.set_layout(name, layout)

    def set_imaging_view(self, source_id: str, view: dict[str, Any]) -> None:
        self.imaging_views[source_id] = view

    def set_video_levels(self, source_id: str, levels: dict[str, float]) -> None:
        self.video_levels[source_id] = levels

    def set_imaging_layout(self, source_id: str, layout: dict[str, Any]) -> None:
        self.imaging_layouts[source_id] = layout

    def add_source(self, record: SourceRecord) -> None:
        self.sources[record.source_id] = record

    def remove_source(self, source_id: str) -> None:
        self.sources.pop(source_id, None)

    def set_video_order(self, order: tuple[str, ...]) -> None:
        self.video_order = tuple(order)

    def set_reprojection_markers(self, selection: dict[str, tuple[str, ...]]) -> None:
        self.reprojection_markers = dict(selection)

    def set_prop_tracking_selection(self, selection: dict[str, Any]) -> None:
        self.prop_tracking = dict(selection)

    def set_stimulus_blinkers(self, channels: tuple[tuple[str, str], ...]) -> None:
        self.stimulus_blinkers = tuple(channels)

    def set_camera_rois(self, camera_id: str, rois: tuple[Any, ...]) -> None:
        if rois:
            self.camera_rois[camera_id] = tuple(rois)
        else:
            self.camera_rois.pop(camera_id, None)

    def set_roi_calibration(self, camera_id: str, calibration: Any) -> None:
        if calibration is None:
            self.roi_calibrations.pop(camera_id, None)
        else:
            self.roi_calibrations[camera_id] = calibration

    def set_physical_pose_mapping(self, source_id: str, mapping: dict[str, Any] | None) -> None:
        if mapping is None:
            self.physical_pose_mappings.pop(source_id, None)
        else:
            self.physical_pose_mappings[source_id] = dict(mapping)

    def set_plot_view_state(self, mode: str, pins: tuple[tuple[str, str], ...]) -> None:
        self.plot_view_mode = str(mode)
        self.plot_view_pins = tuple(pins)

    def set_ethogram_slots(self, slots: tuple[dict[str, Any], ...]) -> None:
        self.ethogram_slots = tuple(dict(slot) for slot in slots)

    def apply_sync(
        self, source_id: str, offset: float, drift_ms_per_hour: float, evidence: Any
    ) -> None:
        self.mappings[source_id] = (offset, drift_ms_per_hour)
        self.sync_evidence[source_id] = evidence

    def capture_workspace(self) -> Any:
        self.captures += 1
        return {
            "mappings": dict(self.mappings),
            "markers": list(self.markers),
            "sources": dict(self.sources),
            "tracking_visible": dict(self.tracking_visible),
            "original_tracker_visible": self.original_tracker_visible,
            "video_order": self.video_order,
            "reprojection_markers": dict(self.reprojection_markers),
            "prop_tracking": dict(self.prop_tracking),
            "stimulus_blinkers": self.stimulus_blinkers,
            "camera_rois": dict(self.camera_rois),
            "roi_calibrations": dict(self.roi_calibrations),
            "physical_pose_mappings": {k: dict(v) for k, v in self.physical_pose_mappings.items()},
            "plot_view_mode": self.plot_view_mode,
            "plot_view_pins": self.plot_view_pins,
            "ethogram_slots": tuple(dict(s) for s in self.ethogram_slots),
        }

    def restore_workspace(self, snapshot: Any) -> None:
        self.mappings = dict(snapshot["mappings"])
        self.markers = list(snapshot["markers"])
        self.sources = dict(snapshot["sources"])
        self.tracking_visible = dict(snapshot["tracking_visible"])
        self.original_tracker_visible = snapshot["original_tracker_visible"]
        self.video_order = snapshot["video_order"]
        self.reprojection_markers = dict(snapshot.get("reprojection_markers", {}))
        self.prop_tracking = dict(snapshot.get("prop_tracking", {}))
        self.stimulus_blinkers = tuple(snapshot.get("stimulus_blinkers", ()))
        self.camera_rois = dict(snapshot.get("camera_rois", {}))
        self.roi_calibrations = dict(snapshot.get("roi_calibrations", {}))
        self.physical_pose_mappings = {
            k: dict(v) for k, v in snapshot.get("physical_pose_mappings", {}).items()
        }
        self.plot_view_mode = str(snapshot.get("plot_view_mode", "stacked"))
        self.plot_view_pins = tuple(snapshot.get("plot_view_pins", ()))
        self.ethogram_slots = tuple(dict(s) for s in snapshot.get("ethogram_slots", ()))

    def clear_workspace(self) -> None:
        self.cleared += 1
        self.mappings.clear()
        self.markers.clear()
        self.sources.clear()
        self.tracking_visible.clear()
        self.original_tracker_visible = False
        self.video_order = ()
        self.reprojection_markers.clear()
        self.prop_tracking.clear()
        self.stimulus_blinkers = ()
        self.camera_rois.clear()
        self.roi_calibrations.clear()
        self.physical_pose_mappings.clear()
        self.plot_view_mode = "stacked"
        self.plot_view_pins = ()
        self.ethogram_slots = ()


@pytest.fixture()
def target() -> FakeTarget:
    return FakeTarget()


def _marker(t: float = 1.0, label: str = "spike", index: int = 0) -> MarkerRecord:
    return MarkerRecord(t_start=t, t_end=None, label=label, index=index)


def _source(source_id: str = "cam1") -> SourceRecord:
    return SourceRecord(source_id=source_id, path=f"/data/{source_id}.mp4", kind="video")


def _ux_commands() -> list[Any]:
    """Instances of Wave 1 UX and batch commands for the round-trip sweep."""
    return [
        SetPhysicalPoseMappingCommand(
            "pose.csv",
            before=None,
            after={"authority": "roi", "units": "mm"},
        ),
        SetPlotViewStateCommand(
            before_mode="stacked",
            after_mode="overlay",
            before_pins=(),
            after_pins=(("daq.csv", "ch0"),),
        ),
        SetEthogramSlotsCommand(
            before=(),
            after=({"key": 1, "label": "Freeze", "kind": "range"},),
        ),
        BatchCommand(
            commands=(
                AddMarkerCommand(_marker(t=7.5, label="batched")),
                SetSourceMappingCommand("cam1", before=(0.0, 0.0), after=(1.5, 0.0)),
            ),
            label="Batch marker and offset",
        ),
    ]


def _all_commands() -> list[Any]:
    """One instance of every command type, for the round-trip sweep."""
    return [
        SetSourceMappingCommand("cam1", before=(0.0, 0.0), after=(1.25, 3.0)),
        SetSourceMappingsCommand(
            (
                SourceMappingChange("cam1", (0.0, 0.0), (1.0, 0.0)),
                SourceMappingChange("trial", (0.0, 0.0), (0.0, 0.0)),
            )
        ),
        AddMarkerCommand(_marker(t=5.0, label="new")),
        RemoveMarkerCommand(_marker()),
        RelabelMarkerCommand(index=0, before="spike", after="burst"),
        MoveMarkerCommand(index=0, before=(1.0, None), after=(2.5, None)),
        ReorderVideosCommand(before=("cam1", "cam2"), after=("cam2", "cam1")),
        SetReprojectionMarkersCommand(before={}, after={"cam1": ("nose",)}),
        SetPropTrackingSelectionCommand(before={}, after={"wheel": (("centre",), ("3d",), True)}),
        SetStimulusBlinkersCommand(before=(), after=(("daq.csv", "ttl_0"),)),
        SetCameraROIsCommand(
            "cam1",
            before=(),
            after=(RectROI("r1", "Box", 0.0, 0.0, 50.0, 50.0),),
        ),
        SetROICalibrationCommand(
            "cam1",
            before=None,
            after={"mode": "scale_2pt", "units": "mm"},
        ),
        *_ux_commands(),
        SetSourceVisibleCommand("cam1", visible=False),
        SetChannelVisibleCommand("ephys", "ch3", visible=False),
        SetOverlayVisibleCommand("tracking.legend", visible=False),
        SetTrackingVisibleCommand("pose.csv", "overlay", visible=True),
        SetOriginalTrackerVisibleCommand(visible=True),
        SetIdentitySwapCommand(
            source_id="two.csv",
            event=SwapEvent(index=6810, group="animals", lanes=("testMouse", "conSpecific")),
            accepted=True,
        ),
        SetIdentityGroupCommand(
            source_id="two.csv",
            group=SwapGroup(
                name="custom:tail",
                lanes=("A", "B"),
                parts=("tail",),
                members=(("A", "tail", "a_tail"), ("B", "tail", "b_tail")),
            ),
        ),
        SetImagingViewCommand(
            "gcamp.tif", before={"average": 1}, after={"average": 5}, aspect="averaging"
        ),
        AcceptSyncCommand("cam1", before=(0.0, 0.0), after=(0.5, 1.0), evidence={"n": 47}),
        AddSourceCommand(_source("cam9")),
        RemoveSourceCommand(_source()),
        ResetSessionCommand(),
    ]


# ── the protocol boundary ────────────────────────────────────────────
#
# Architecture rule 2 (core/ imports no PySide6) is proved for this module
# by tests/test_headless_core.py, which globs core/*.py and checks both the
# runtime import and the AST. It is not restated here.


def test_fake_target_satisfies_the_protocol(target: FakeTarget) -> None:
    assert isinstance(target, MutationTarget)


# ── round trips ──────────────────────────────────────────────────────


@pytest.mark.parametrize("command", _all_commands(), ids=lambda c: type(c).__name__)
def test_apply_then_revert_restores_state(command: Any, target: FakeTarget) -> None:
    """Every command type round-trips to byte-identical state."""
    # Seed what the *remove* commands act on. The *add* commands must target
    # something disjoint from this seed: FakeTarget.remove_marker filters by
    # equality, so an add whose value already exists would revert by deleting
    # the seeded copy too, and the round trip would fail for the wrong reason.
    target.add_marker(_marker())
    target.add_source(_source())
    target.set_source_mapping("cam1", 0.0, 0.0)
    target.set_source_mapping("trial", 0.0, 0.0)
    target.set_tracking_visible("pose.csv", "overlay", False)
    before = target.capture_workspace()

    doc = Document()
    doc.execute(command, target)
    assert doc.undo(target) is True

    after = target.capture_workspace()
    assert after == before


@pytest.mark.parametrize("command", _all_commands(), ids=lambda c: type(c).__name__)
def test_every_command_has_an_id_and_a_label(command: Any) -> None:
    assert command.command_id
    assert command.label
    assert isinstance(command.label, str)


def test_undoing_an_accepted_fit_restores_the_dependent_evidence_it_superseded(
    target: FakeTarget,
) -> None:
    """Accepting a fit can supersede alignments chained through this source; undo restores them."""
    from types import SimpleNamespace

    dependent = SimpleNamespace(target_id="cam2", superseded_by="")
    command = AcceptSyncCommand(
        "cam1",
        before=(0.0, 0.0),
        after=(0.5, 1.0),
        evidence={"n": 47},
        dependent_before=(dependent,),
    )
    command.apply(target)
    target.sync_evidence["cam2"] = SimpleNamespace(target_id="cam2", superseded_by="cam1")
    command.revert(target)
    assert target.mappings["cam1"] == (0.0, 0.0)
    assert target.sync_evidence["cam2"] is dependent


def test_redo_reapplies(target: FakeTarget) -> None:
    doc = Document()
    doc.execute(SetSourceMappingCommand("cam1", (0.0, 0.0), (2.0, 0.0)), target)
    doc.undo(target)
    assert target.source_mapping("cam1") == (0.0, 0.0)
    assert doc.redo(target) is True
    assert target.source_mapping("cam1") == (2.0, 0.0)


def test_undo_and_redo_on_empty_history_are_noops(target: FakeTarget) -> None:
    doc = Document()
    assert doc.undo(target) is False
    assert doc.redo(target) is False


# ── dirty state ──────────────────────────────────────────────────────


def test_new_document_is_clean() -> None:
    assert Document().is_dirty is False


def test_execute_makes_it_dirty_and_save_makes_it_clean(target: FakeTarget) -> None:
    doc = Document()
    doc.execute(AddMarkerCommand(_marker()), target)
    assert doc.is_dirty is True
    doc.mark_saved()
    assert doc.is_dirty is False


def test_undoing_back_to_the_save_point_is_clean_again(target: FakeTarget) -> None:
    doc = Document()
    doc.mark_saved()
    doc.execute(AddMarkerCommand(_marker()), target)
    assert doc.is_dirty is True
    doc.undo(target)
    assert doc.is_dirty is False


def test_observers_fire_only_on_transitions(target: FakeTarget) -> None:
    doc = Document()
    seen: list[bool] = []
    doc.observe_dirty(seen.append)

    doc.execute(AddMarkerCommand(_marker(1.0)), target)
    doc.execute(AddMarkerCommand(_marker(2.0)), target)
    doc.execute(AddMarkerCommand(_marker(3.0)), target)
    assert seen == [True], "three mutations, one clean->dirty transition"

    doc.mark_saved()
    assert seen == [True, False]


def test_observer_can_be_disposed(target: FakeTarget) -> None:
    doc = Document()
    seen: list[bool] = []
    dispose = doc.observe_dirty(seen.append)
    dispose()
    doc.execute(AddMarkerCommand(_marker()), target)
    assert seen == []


def test_clear_drops_history_and_cleans(target: FakeTarget) -> None:
    doc = Document()
    doc.execute(AddMarkerCommand(_marker()), target)
    doc.clear()
    assert doc.is_dirty is False
    assert doc.can_undo() is False


# ── coalescing (WP-1 step 6) ─────────────────────────────────────────


def test_a_spinbox_drag_is_one_undo_step(target: FakeTarget) -> None:
    """200 valueChanged steps must not become 200 undo entries."""
    doc = Document()
    doc.mark_saved()
    previous = 0.0
    for step in range(200):
        after = (step + 1) * 0.01
        doc.execute(SetSourceMappingCommand("cam1", (previous, 0.0), (after, 0.0)), target)
        previous = after

    assert len(doc) == 1, "a continuous drag is one command"
    assert target.source_mapping("cam1") == pytest.approx((2.0, 0.0))

    doc.undo(target)
    assert target.source_mapping("cam1") == (0.0, 0.0), "undo returns to the drag's start"


def test_a_drag_does_not_merge_across_sources(target: FakeTarget) -> None:
    doc = Document()
    doc.execute(SetSourceMappingCommand("cam1", (0.0, 0.0), (1.0, 0.0)), target)
    doc.execute(SetSourceMappingCommand("cam2", (0.0, 0.0), (1.0, 0.0)), target)
    assert len(doc) == 2


def test_an_imaging_brightness_drag_is_one_step_and_contrast_another(
    target: FakeTarget,
) -> None:
    """D-190: one drag per control merges; a second control starts its own step."""
    doc = Document()
    views = [{"brightness": step / 10} for step in range(6)]
    for before, after in zip(views, views[1:], strict=False):
        doc.execute(SetImagingViewCommand("gcamp.tif", before, after, "brightness"), target)
    doc.execute(
        SetImagingViewCommand("gcamp.tif", views[-1], {"contrast": 0.5}, "contrast"), target
    )
    assert len(doc) == 2
    doc.undo(target)
    assert target.imaging_views["gcamp.tif"] == views[-1]
    doc.undo(target)
    assert target.imaging_views["gcamp.tif"] == views[0], "undo returns to the drag's start"


def test_a_camera_levels_drag_is_one_step_and_gamma_another(target: FakeTarget) -> None:
    """D-209: a black-point drag merges; a gamma drag on the same camera starts its own."""
    doc = Document()
    levels = [{"black": step / 20, "white": 1.0, "gamma": 1.0} for step in range(5)]
    for before, after in zip(levels, levels[1:], strict=False):
        doc.execute(SetVideoLevelsCommand("cam.avi", before, after, "black point"), target)
    lifted = {**levels[-1], "gamma": 1.5}
    doc.execute(SetVideoLevelsCommand("cam.avi", levels[-1], lifted, "gamma"), target)
    assert len(doc) == 2
    doc.undo(target)
    assert target.video_levels["cam.avi"] == levels[-1]
    doc.undo(target)
    assert target.video_levels["cam.avi"] == levels[0], "undo returns to the drag's start"


def test_typing_a_label_is_one_undo_step(target: FakeTarget) -> None:
    target.add_marker(_marker(label=""))
    doc = Document()
    for i in range(1, 6):
        doc.execute(RelabelMarkerCommand(0, before="spike"[: i - 1], after="spike"[:i]), target)
    assert len(doc) == 1
    doc.undo(target)
    assert target.markers[0].label == ""


def test_a_drag_does_not_merge_across_a_save_point(target: FakeTarget) -> None:
    """Merging past a save would make the saved state unreachable by undo."""
    doc = Document()
    doc.execute(SetSourceMappingCommand("cam1", (0.0, 0.0), (1.0, 0.0)), target)
    doc.mark_saved()
    doc.execute(SetSourceMappingCommand("cam1", (1.0, 0.0), (2.0, 0.0)), target)
    assert len(doc) == 2
    doc.undo(target)
    assert doc.is_dirty is False


# ── memory bounds (WP-1 step 3) ──────────────────────────────────────


def test_the_log_caps(target: FakeTarget) -> None:
    doc = Document()
    for i in range(MAX_LOG_ENTRIES + 50):
        doc.execute(AddMarkerCommand(_marker(t=float(i))), target)
    assert len(doc) == MAX_LOG_ENTRIES


def test_a_document_whose_save_point_was_evicted_stays_dirty(target: FakeTarget) -> None:
    """Reporting clean after losing the evidence would silently lose work."""
    doc = Document(max_log_entries=5)
    doc.execute(AddMarkerCommand(_marker(0.0)), target)
    doc.mark_saved()
    for i in range(1, 20):
        doc.execute(AddMarkerCommand(_marker(float(i))), target)
    assert doc.is_dirty is True


def test_eviction_releases_the_reset_snapshot(target: FakeTarget) -> None:
    """The one sanctioned bulk snapshot must not outlive its undo entry."""
    doc = Document(max_log_entries=3)
    reset = ResetSessionCommand()
    target.add_source(_source())
    doc.execute(reset, target)
    assert reset.snapshot is not None

    for i in range(5):
        doc.execute(AddMarkerCommand(_marker(float(i))), target)

    assert reset.snapshot is None, "evicted reset must release its workspace"


def test_clear_releases_the_reset_snapshot(target: FakeTarget) -> None:
    doc = Document()
    reset = ResetSessionCommand()
    doc.execute(reset, target)
    assert reset.snapshot is not None
    doc.clear()
    assert reset.snapshot is None


def test_discarded_redo_releases_the_reset_snapshot(target: FakeTarget) -> None:
    doc = Document()
    reset = ResetSessionCommand()
    doc.execute(reset, target)
    doc.undo(target)
    doc.execute(AddMarkerCommand(_marker()), target)  # diverges, discarding redo
    assert reset.snapshot is None


# ── reset session (0.1.6) ────────────────────────────────────────────


def test_reset_session_is_undoable(target: FakeTarget) -> None:
    """One sidebar click clears everything; undo must put it all back."""
    target.add_source(_source("cam1"))
    target.add_source(_source("cam2"))
    target.add_marker(_marker(1.0, "spike"))
    target.add_marker(_marker(2.0, "burst"))
    target.set_source_mapping("cam1", 1.5, 2.0)
    before = target.capture_workspace()

    doc = Document()
    doc.execute(ResetSessionCommand(), target)
    assert target.sources == {}
    assert target.markers == []

    doc.undo(target)
    assert target.capture_workspace() == before


def test_reset_captures_the_workspace_once(target: FakeTarget) -> None:
    """Redoing a reset must not re-capture an already-emptied workspace."""
    target.add_source(_source())
    doc = Document()
    reset = ResetSessionCommand()

    doc.execute(reset, target)
    captured = reset.snapshot
    doc.undo(target)
    doc.redo(target)

    assert reset.snapshot == captured, "the snapshot is the pre-reset state, not the post-reset one"
    doc.undo(target)
    assert target.sources != {}


# ── recovery payload (D-089) ─────────────────────────────────────────


def test_recovery_payload_carries_time_and_path() -> None:
    doc = Document()
    doc.session_path = "/tmp/session.avv"
    payload = doc.recovery_payload({"videos": []})
    assert payload["session_path"] == "/tmp/session.avv"
    assert payload["state"] == {"videos": []}
    assert payload["recovered_at"] > 0


def test_recovery_payload_for_an_untitled_session() -> None:
    payload = Document().recovery_payload({"videos": []})
    assert payload["session_path"] is None
