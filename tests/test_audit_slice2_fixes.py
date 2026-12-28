"""Focused regression tests for Slice 2 inspector, ROI, calibration, props, and identity fixes."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest
from PySide6.QtCore import QSettings
from PySide6.QtGui import QKeySequence
from PySide6.QtWidgets import QApplication
from shiboken6 import isValid

from avialsync.core.arena_props import ArenaProp
from avialsync.core.commands import SetEthogramSlotsCommand, SetPlotViewStateCommand
from avialsync.core.identity_groups import CUSTOM, group_id
from avialsync.core.identity_swaps import SwapGroup
from avialsync.core.inspection import IntegrityFlags, SourceInspection
from avialsync.core.messages import Message
from avialsync.core.physical_props import BallProp, BallSurface, Ladder, LadderPoint, LadderStep
from avialsync.core.pose import PosePoint, PoseSchema
from avialsync.core.roi_calibration import CalibrationAnchor, fit_camera_from_roi_3d, fit_scale_2pt
from avialsync.core.rois import RectROI
from avialsync.core.source import ImagingMetadata
from avialsync.engine.display_pipeline import SourceFormat
from avialsync.ui import recovery, workspaces
from avialsync.ui.analyzer_dialog import PropProposalReviewDialog, VideoAnalyzerDialog
from avialsync.ui.annotations import MARKER_COLUMNS, VideoFrame, marker_rows
from avialsync.ui.app_settings import app_settings
from avialsync.ui.controllers import calibration_controller, custom_marker_controller, rig_paths
from avialsync.ui.ethogram_bar import EthogramSlot
from avialsync.ui.identity_braid import BraidNode, build_model
from avialsync.ui.identity_group_dialog import IdentityGroupDialog
from avialsync.ui.identity_panel import IdentityPanel
from avialsync.ui.main_window import MainWindow
from avialsync.ui.optical_prop_preview import apply_proposed_markers_batch
from avialsync.ui.overlay_registry import clear_plugin_layers
from avialsync.ui.physical_pose_export_ui import (
    PhysicalPoseSelection,
    restore_physical_pose_mappings,
    serialize_physical_pose_mappings,
)
from avialsync.ui.prop_rename import rename_saved_prop
from avialsync.ui.prop_tracking_dialog import _prop_kind_label
from tests.wheel_fixture import CAMERAS


@pytest.fixture(autouse=True)
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    clear_plugin_layers()
    QSettings.setDefaultFormat(QSettings.Format.IniFormat)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    rec = tmp_path / "recovery"
    rec.mkdir()
    monkeypatch.setattr(recovery, "recovery_dir", lambda: rec)
    store = app_settings()
    store.clear()
    store.sync()
    yield
    store.clear()
    store.sync()
    clear_plugin_layers()


@pytest.fixture
def window(qapp: QApplication, qtbot) -> MainWindow:
    win = MainWindow()
    qtbot.addWidget(win)
    yield win
    if isValid(win):
        win.close()


def test_marker_comments_8col_export_inline_edit_reseek_and_batch_delete(
    window: MainWindow,
) -> None:
    """Verify S2-01, S2-08, S2-11, and S2-14 on Annotations, ChangesPanel, and MessagePanel."""
    vf = VideoFrame(path="/rig/rec/cam_front.mp4", frame_index=15, media_timestamp=0.5)
    window.annotation_store.add_range(1.0, 3.5, "Groom", video_frames=[vf], comment="clean")
    window.annotation_store.add_point(5.0, "Cue")

    exported = marker_rows(window.annotation_store.markers)
    assert len(MARKER_COLUMNS) == 8
    assert exported[0] == ["Groom", "clean", 1.0, "/rig/rec/cam_front.mp4", 15, 0.5, 3.5, 2.5]
    assert exported[1] == ["Cue", "", 5.0, "", "", "", "", ""]

    panel = window.changes_panel
    assert panel.rows[0].where == "cam_front.mp4"
    assert "2.50s" in panel._when(panel.rows[0])
    assert "clean" in panel.rows[0].detail

    # Inline edit comment, label, and span
    panel._table.selectRow(0)
    assert panel._marker_editor.isVisibleTo(panel)
    panel.label_edit.setText("Deep Groom")
    panel.comment_edit.setText("verified")
    panel.t_start_spin.setValue(1.25)
    panel.t_end_spin.setValue(4.25)
    assert panel.apply_marker_edit_btn.isEnabled()
    panel.apply_marker_edit_btn.click()
    m0 = window.annotation_store.markers[0]
    assert (m0.label, m0.comment, m0.t_start, m0.t_end) == ("Deep Groom", "verified", 1.25, 4.25)

    # S2-08: clicking an already-selected row in ChangesPanel and MessagePanel still seeks
    revisits: list[object] = []
    panel.revisit_requested.connect(revisits.append)
    panel._table.cellClicked.emit(0, 0)
    assert len(revisits) == 1

    window.message_store.set_source_messages(
        "daq.csv", (Message(text="Trial start", time=2.0, channel="events"),)
    )
    seeks: list[float] = []
    window.message_panel.seek_requested.connect(seeks.append)
    window.message_panel._table.selectRow(0)
    assert len(seeks) == 1
    window.message_panel._table.cellClicked.emit(0, 0)
    assert len(seeks) == 2
    assert "Trial start" in window.message_panel.copy_visible_log()

    # S2-11: multi-row Delete in ChangesPanel executes a single undoable BatchCommand
    panel._table.selectAll()
    depth_before = len(window.document)
    panel._delete_button.click()
    assert window.annotation_store.markers == []
    assert len(window.document) == depth_before + 1
    assert window.document.undo(window._mutations)
    assert len(window.annotation_store.markers) == 2


def test_ethogram_mutual_exclusion_groups_per_bout_cancel_and_undoable_slots(
    window: MainWindow,
) -> None:
    """Verify UX-01 mutual-exclusion bout groups, single-bout cancel, and ethogram undo."""
    bar = window.changes_panel.ethogram_bar
    bar.set_slots(
        [
            EthogramSlot(1, "Groom", "bout", group="A"),
            EthogramSlot(2, "Rear", "bout", group="A"),
            EthogramSlot(3, "Sniff", "bout", group=""),
        ],
        persist_settings=False,
    )
    bar.trigger_slot(1, 2.0)
    assert bar.active_bout_digits() == (1,)
    # Starting exclusive group-A slot 2 automatically ends slot 1 at t=5.0
    bar.trigger_slot(2, 5.0)
    assert bar.active_bout_digits() == (2,)
    assert len(window.annotation_store.markers) == 1
    assert (
        window.annotation_store.markers[0].label,
        window.annotation_store.markers[0].t_start,
        window.annotation_store.markers[0].t_end,
    ) == ("Groom", 2.0, 5.0)

    # Parallel ungrouped bout + single-bout cancel
    bar.trigger_slot(3, 6.0)
    assert bar.active_bout_digits() == (2, 3)
    assert len(bar._per_bout_buttons) == 2
    bar.cancel_bout(2)
    assert bar.active_bout_digits() == (3,)

    before = tuple(bar.to_records())
    after = ({"digit": 1, "label": "Freeze", "mode": "bout", "group": "B"},)
    window.document.execute(SetEthogramSlotsCommand(before=before, after=after), window._mutations)
    assert bar.slots[0].label == "Freeze" and bar.slots[0].group == "B"
    assert window.document.undo(window._mutations)
    assert bar.slots[0].label == "Groom" and bar.slots[0].group == "A"


def test_readout_panel_textual_summary_includes_region_stats_and_delta(
    window: MainWindow,
) -> None:
    """Verify S2-09 Text view summary includes Region Stats and Δ Measurement."""
    rp = window.readout_panel
    rp.display_region_stats([{"channel": "speed", "min": 1.0, "max": 9.0, "mean": 4.5, "rms": 5.1}])
    rp.show_delta(1.0, 3.5, camera_states=[("cam0", 3.5, 20.0)])
    summary = rp.textual_summary()
    assert "Region Stats:" in summary and "speed:" in summary
    assert "Δ Measurement" in summary and "cam0:" in summary


def test_roi_calibration_src_z_residuals_row_delete_scale_undo_and_multicam_undo(
    window: MainWindow, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, qtbot
) -> None:
    """Verify S2-02, S2-06, and UX-02 in ROICalibrationDialog and multi-camera promotion."""
    pose3d = tmp_path / "pose-3d"
    monkeypatch.setattr(rig_paths, "pose3d_dir", lambda _rp: pose3d)

    world_pts = [(0, 0, 0), (120, 0, 0), (120, 90, 0), (0, 90, 0), (0, 0, 60), (120, 90, 60)]
    vpaths: list[str] = []
    for idx, model in enumerate(list(CAMERAS.values())[:2]):
        vp = str(tmp_path / f"Cam{idx + 1}.mp4")
        vpaths.append(vp)
        window.video_grid.add_pane(vp, media_path=vp).surface.set_video_size(*model.size)
        proj = model.project(np.asarray(world_pts, dtype=np.float64))
        ancs = [
            CalibrationAnchor(
                f"a{k}", f"B{k}", (float(proj[k, 0]), float(proj[k, 1])), world_pts[k]
            )
            for k in range(len(world_pts))
        ]
        cal = fit_camera_from_roi_3d(vp, model.size, ancs, units="mm")
        window.roi_tool.apply_roi_calibration(vp, cal, persist=False)

    dlg = window.roi_tool.open_calibration_dialog()
    dlg.clear_anchor_table()
    dlg.mode_combo.setCurrentIndex(dlg.mode_combo.findData("scale_2pt"))
    dlg._start_clicking()
    window.roi_tool.on_clicked(vpaths[0], 10.0, 20.0)
    window.roi_tool.on_clicked(vpaths[0], 110.0, 20.0)
    assert dlg.anchor_table.rowCount() == 2 and dlg.undo_click_btn.isEnabled()
    dlg.undo_click_btn.click()
    assert dlg.anchor_table.rowCount() == 1 and window.roi_tool.calib_draft is not None
    window.roi_tool.cancel_calibration_draft()

    dlg.clear_anchor_table()
    dlg.mode_combo.setCurrentIndex(dlg.mode_combo.findData("arena_frame_3d"))
    assert not dlg.anchor_table.isColumnHidden(6)
    pts_3d = [(0.0, 0.0, 10.0), (100.0, 0.0, 10.0), (0.0, 100.0, 10.0), (0.0, 0.0, 60.0)]
    for k, (x, y, z) in enumerate(pts_3d):
        dlg._append_blank_row()
        cells = [f"P{k}", str(x), str(y), str(x), str(y), str(z + 5.0), str(z)]
        for col, val in enumerate(cells):
            dlg.anchor_table.item(k, col).setText(val)
    prop_3d = dlg.fit_proposal()
    assert prop_3d is not None and prop_3d.rms_units < 1e-6
    assert "mm" in dlg.anchor_table.item(0, 7).text()

    # Delete selected row
    dlg.anchor_table.selectRow(3)
    dlg.delete_selected_row()
    assert dlg.anchor_table.rowCount() == 3

    # S2-06: multi-camera promotion is undoable and writes off-thread
    assert dlg.apply_multi_camera_calibration() is True
    assert window._calibration_state is not None
    qtbot.waitUntil(lambda: (pose3d / "calibration.toml").is_file(), timeout=4000)
    assert window.document.undo(window._mutations)
    assert window._calibration_state is None


def test_roi_dialog_update_metadata_and_interactive_handle_adjustment(
    window: MainWindow, tmp_path: Path
) -> None:
    """Verify S2-05 ROI in-place rename/role update and two-click handle adjustment."""
    vp = str(tmp_path / "arena.mp4")
    window.video_grid.add_pane(vp, media_path=vp)
    window.roi_tool.apply_camera_rois(
        vp, (RectROI("r1", "Zone A", 10.0, 20.0, 100.0, 80.0, role="zone"),), persist=False
    )
    dlg = window.roi_tool.open_dialog()
    dlg.roi_list.setCurrentRow(0)
    assert dlg.label_edit.text() == "Zone A"
    dlg.label_edit.setText("Cue Port")
    dlg.role_combo.setCurrentIndex(dlg.role_combo.findData("operant"))
    dlg.update_btn.click()

    updated = window.roi_store.for_camera(vp)[0]
    assert (updated.label, updated.role) == ("Cue Port", "operant")

    # Adjust bottom-right handle (110, 100) -> (160, 120)
    dlg.edit_handles_btn.setChecked(True)
    assert window.roi_tool.on_clicked(vp, 110.0, 100.0)
    assert window.roi_tool.on_clicked(vp, 160.0, 120.0)
    resized = window.roi_store.for_camera(vp)[0]
    assert isinstance(resized, RectROI)
    assert (resized.width, resized.height) == pytest.approx((150.0, 100.0))
    assert window.document.undo(window._mutations)
    assert window.roi_store.for_camera(vp)[0].width == pytest.approx(100.0)


def test_custom_3d_marker_partial_two_view_place_click_undo_rename_and_changes_panel(
    window: MainWindow, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify S2-03, S2-14, and UX-02 partial >= 2 view 3D marker placement and rename."""
    videos = {name: str(tmp_path / f"{name}.mp4") for name in CAMERAS}
    monkeypatch.setattr(rig_paths, "open_videos", lambda _rp: list(videos.values()))
    monkeypatch.setattr(rig_paths, "frame_at", lambda _rp, _t: 7)
    monkeypatch.setattr(rig_paths, "pose3d_dir", lambda _rp: tmp_path / "pose-3d")
    window._calibration_state = calibration_controller.CalibrationState(
        path=tmp_path / "cal.toml",
        cameras={videos[name]: model for name, model in CAMERAS.items()},
    )
    monkeypatch.setattr(custom_marker_controller, "ask_marker_name", lambda *_a: "peg")

    truth = np.array([10.0, -15.0, 95.0])
    custom_marker_controller.toggled(window, True)
    names = list(CAMERAS)
    for cname in names[:2]:
        px, py = CAMERAS[cname].project(truth)[0]
        custom_marker_controller.on_clicked(window, videos[cname], float(px), float(py))

    # Only 2 of 3 cameras clicked: placement still active, Undo & Place from 2 views available
    assert window._marker_placement is not None
    assert window._marker_placement.bar.place_btn.isEnabled()
    assert custom_marker_controller.undo_last_click(window) is True
    assert len(window._marker_placement.clicks) == 1
    px1, py1 = CAMERAS[names[1]].project(truth)[0]
    custom_marker_controller.on_clicked(window, videos[names[1]], float(px1), float(py1))
    assert custom_marker_controller.finish_placement(window) is True

    placed = window.custom_markers.get("peg", 7)
    assert placed is not None and placed.xyz is not None
    assert np.allclose(placed.xyz, truth, atol=1e-5)

    # Listed in ChangesPanel and undoably renameable
    assert any(r.custom_marker == ("peg", 7) for r in window.changes_panel.rows)
    assert custom_marker_controller.rename(window, "peg", "peg_front", frame=7) is True
    assert window.custom_markers.get("peg", 7) is None
    assert window.custom_markers.get("peg_front", 7) is not None
    assert window.document.undo(window._mutations)
    assert window.custom_markers.get("peg", 7) is not None


def test_physical_pose_undoable_mapping_and_plot_view_mutation_target(
    window: MainWindow, tmp_path: Path
) -> None:
    """Verify S2-04 undoable physical pose mapping persistence and SetPlotViewStateCommand."""
    vp = str(tmp_path / "cam.mp4")
    window.video_grid.add_pane(vp, media_path=vp)
    cal = fit_scale_2pt(
        vp,
        (
            CalibrationAnchor("a0", "O", (0.0, 0.0), (0.0, 0.0, 0.0)),
            CalibrationAnchor("a1", "X", (100.0, 0.0), (50.0, 0.0, 0.0)),
        ),
        units="mm",
    )
    window.roi_tool.apply_roi_calibration(vp, cal, persist=False)
    pose_sid = str(tmp_path / "pose.csv")
    window._overlay_sources[vp] = {pose_sid: {"points": {"snout": (object(), object())}}}

    dlg = window.roi_tool.open_physical_pose_dialog()
    dlg.speeds_check.setChecked(False)
    assert dlg.commit_selection() == pose_sid
    saved_map = serialize_physical_pose_mappings(window)
    assert saved_map[pose_sid]["include_speeds"] is False
    assert window.document.undo(window._mutations)
    assert serialize_physical_pose_mappings(window) == {}
    assert window.document.redo(window._mutations)
    assert serialize_physical_pose_mappings(window)[pose_sid]["include_speeds"] is False

    # Roundtrip PhysicalPoseSelection dict restore with relink
    relinked = str(tmp_path / "moved_pose.csv")
    restore_physical_pose_mappings(window, saved_map, {pose_sid: relinked})
    assert isinstance(
        PhysicalPoseSelection.from_dict(serialize_physical_pose_mappings(window)[relinked]),
        PhysicalPoseSelection,
    )

    # SetPlotViewStateCommand replays through WindowMutationTarget
    window.document.execute(
        SetPlotViewStateCommand("stacked", "overlay", (), (("s1", "ch1"),)),
        window._mutations,
    )
    assert window.plot_pane.view_mode == "overlay"
    assert window.document.undo(window._mutations)
    assert window.plot_pane.view_mode == "stacked"


def test_sources_levels_detachment_workspaces_props_optical_analyzer_and_identity(
    window: MainWindow, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, qtbot
) -> None:
    """Verify S2-07, S2-10..S2-16, UX-03, and UX-04 across Sources, Workspaces, Props, Identity."""
    # S2-07 & S2-15: Sidebar custom-label filter, Sensor Properties item, Imaging badge/checkbox
    window.sidebar.add_sensor("/tmp/raw_01.bin", ["ch0"], label="Neuropixels Probe A")
    info = ImagingMetadata(
        width=64,
        height=64,
        frame_count=5,
        dtype="uint16",
        frame_times=np.arange(5) * 0.1,
        timing_source="synthetic",
    )
    window.sidebar.add_imaging("/tmp/stack.tif", info, 0.0, 0.0, label="GCaMP Cortex")
    window.sidebar._source_filter.setText("neuropixels")
    sw = window.sidebar.sensor_widget("/tmp/raw_01.bin")
    iw = window.sidebar.imaging_widget("/tmp/stack.tif")
    assert sw is not None and iw is not None
    assert not sw.isHidden() and iw.isHidden()
    window.sidebar._source_filter.setText("gcamp")
    assert sw.isHidden() and not iw.isHidden()
    window.sidebar._source_filter.clear()
    s_menu = sw.more_button.menu()
    assert s_menu is not None and s_menu.actions()[0].text() == "Properties"
    window.sidebar.set_imaging_inspection(
        "/tmp/stack.tif",
        SourceInspection(path="/tmp/stack.tif", integrity_flags=IntegrityFlags(has_gaps=True)),
    )
    window.sidebar.set_imaging_alignment("/tmp/stack.tif", "Unaligned", accepted=False)
    assert not iw._badge_btn.isHidden() and iw.visibility_cb.isChecked()

    # LevelsPanel sits above Sensor Data and includes camera name in title
    cl = window.sidebar.content_layout
    assert cl.indexOf(window.levels_panel) < cl.indexOf(window.sidebar.sensors_group)
    window.levels_panel.set_source_format(
        SourceFormat(pix_fmt="gray12le", bits=12, component_count=1), camera_name="CamA.mp4"
    )
    assert "CamA.mp4" in window.levels_panel.title() and "12-bit" in window.levels_panel.title()

    # S2-10 & Workspaces: pop-out page + camera zoom reset + rescue dialogs
    vp = str(tmp_path / "cam0.mp4")
    window.video_grid.add_pane(vp, media_path=vp)
    window._left_tabs._request_pop_out(1)
    assert window.panel_detachment.is_inspector_page_popped(1)
    window._left_tabs.setCurrentIndex(3)
    ws_clean = workspaces.capture(window)
    assert 1 in ws_clean.popped_inspector_pages and ws_clean.inspector_tab == 3
    window.panel_detachment.return_inspector_page(1)
    window.video_grid.apply_camera_views({vp: {"zoom": 3.0, "pan_x": 0.2, "pan_y": 0.1}})
    assert window.video_grid.camera_views()
    workspaces.apply(window, ws_clean)
    assert window.panel_detachment.is_inspector_page_popped(1)
    assert window._left_tabs.currentIndex() == 3
    assert window.video_grid.camera_views() == {}

    roi_dlg = window.roi_tool.open_dialog()
    roi_dlg.move(-5000, -5000)
    window.panel_detachment.bring_panels_back()
    assert not window.panel_detachment.is_inspector_page_popped(1)

    # S2-13, S2-14, S2-16: Props New/Rename, step_label fill, Arena kind label, Optical batch
    monkeypatch.setattr(rig_paths, "pose3d_dir", lambda _rp: tmp_path / "pose-3d")
    ball = BallProp("ball_a", BallSurface((0.0, 0.0, 0.0), 10.0), units="mm")
    window.props_app.store.set("ball_a", ball)
    p_panel = window.props_app.panel
    assert p_panel is not None
    p_panel.select_prop("ball_a", "ball")
    assert rename_saved_prop(window.props_app, "ball_a", "ball_renamed") is True
    assert window.props_app.store.get("ball_renamed") is not None
    p_panel.begin_new_prop_draft()
    assert p_panel._draft_new_record is True and p_panel.current_prop() == ""
    assert window.document.undo(window._mutations)
    assert window.props_app.store.get("ball_a") is not None

    step0 = LadderStep("s1", "Rung 1", (LadderPoint(),), irregular="raised")
    window.props_app.store.set("lad", Ladder("lad", steps=(step0,)))
    p_panel.select_prop("lad", "ladder")
    p_panel.steps.setCurrentRow(0)
    assert p_panel.step_label.text() == "Rung 1"
    assert _prop_kind_label(ArenaProp("box", "open_field_box")) == "Arena / Apparatus"

    depth0 = len(window.document)
    apply_proposed_markers_batch(window, ((1.0, 2.0, "Contact 1"), (3.0, 4.0, "Contact 2")))
    assert len(window.annotation_store.markers) == 2
    assert len(window.document) == depth0 + 1
    assert window.document.undo(window._mutations)
    assert len(window.annotation_store.markers) == 0

    # Analyzer disabled tooltips + IdentityGroupDialog & IdentityPanel
    va_dlg = VideoAnalyzerDialog(window.analyzer_host, window)
    for chk in va_dlg.camera_checks.values():
        chk.setChecked(False)
    assert not va_dlg.run_btn.isEnabled() and va_dlg.run_btn.toolTip()
    va_dlg.close()
    pr_dlg = PropProposalReviewDialog((), lambda _p: None, window)
    assert not pr_dlg.apply_btn.isEnabled() and pr_dlg.apply_btn.toolTip()
    pr_dlg.close()

    pts = tuple(PosePoint("", f"p{i}", ("x", "y")) for i in range(1, 5))
    ig_dlg = IdentityGroupDialog(PoseSchema(points=pts, frame_indexed=True), ())
    qtbot.addWidget(ig_dlg)
    assert not ig_dlg._row_widgets[0][1].isEnabled()
    ig_dlg._add_pair(part_name="extra")
    assert len(ig_dlg._rows) == 2 and ig_dlg._row_widgets[1][1].isEnabled()
    ig_dlg._row_widgets[1][1].click()
    assert len(ig_dlg._rows) == 1

    id_panel = IdentityPanel()
    qtbot.addWidget(id_panel)
    assert id_panel._apply.shortcut() == QKeySequence("Ctrl+Return")
    id_panel.set_sources(["/a/pose1.csv", "/b/pose2.csv"], "/a/pose1.csv")
    assert not id_panel._source_row_widget.isHidden()
    c_grp = SwapGroup(
        group_id(CUSTOM, "paws"),
        ("L", "R"),
        ("front",),
        (("L", "front", "p1"), ("R", "front", "p2")),
    )
    id_panel.set_groups("/a/pose1.csv", [c_grp], {})
    assert not id_panel._edit_group.isHidden() and id_panel._delete_group.isEnabled()
    nodes = [
        BraidNode(index=5, at=0.5, lanes=("L", "R"), accepted=False, detail="d1"),
        BraidNode(index=15, at=1.5, lanes=("L", "R"), accepted=False, detail="d2"),
    ]
    id_panel.show_model(
        build_model(lanes=("L", "R"), times=np.arange(25) * 0.1, routing=[], nodes=nodes, tracks={})
    )
    assert id_panel.step_crossing(1) and id_panel._node_box.currentIndex() == 1
    assert id_panel.step_crossing(-1) and id_panel._node_box.currentIndex() == 0
