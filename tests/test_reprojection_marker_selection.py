"""Tests for per-camera 3D-to-2D reprojection marker selection across UI and export."""

from __future__ import annotations

import csv
import json
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest
from PySide6.QtWidgets import QApplication
from shiboken6 import isValid

from avialsync.core.artifact_provenance import companion_path
from avialsync.core.calibration import Calibration, write_calibration
from avialsync.core.commands import SetReprojectionMarkersCommand
from avialsync.core.inspection import SourceInspection
from avialsync.core.pose import PosePoint, PoseSchema
from avialsync.core.pose_header import read_pose_header
from avialsync.core.reprojection_selection import (
    ReprojectionSelectionStore,
    summarize_selected_markers,
)
from avialsync.core.session import SessionState, VideoEntry
from avialsync.engine.changes_export_worker import ChangesExportWorker
from avialsync.ui import recovery
from avialsync.ui.accessibility import apply_accessibility, unnamed_widgets
from avialsync.ui.controllers import calibration_controller, changes_export_controller
from avialsync.ui.controllers.calibration_controller import CalibrationState
from avialsync.ui.export_dialog import ExportChangesDialog
from avialsync.ui.main_window import MainWindow
from avialsync.ui.reprojected_pose_export import reprojected_job_for
from avialsync.ui.reprojection_markers_dialog import (
    CameraViewSpec,
    ReprojectionMarkersDialog,
)
from tests.test_calibration import CAMERAS
from tests.test_reprojected_pose_export import _build_3d_cache


@pytest.fixture(autouse=True)
def _isolated_recovery(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    folder = tmp_path / "appdata"
    folder.mkdir()
    monkeypatch.setattr(recovery, "recovery_dir", lambda: folder)
    yield folder


@pytest.fixture
def window(qapp: QApplication, qtbot) -> MainWindow:
    win = MainWindow()
    qtbot.addWidget(win)
    yield win
    if isValid(win):
        win.close()


def _write_three_part_dlc(path: Path) -> None:
    with open(path, "w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["scorer", *(["orig_dlc"] * 9)])
        writer.writerow(
            [
                "bodyparts",
                "nose",
                "nose",
                "nose",
                "paw",
                "paw",
                "paw",
                "tail",
                "tail",
                "tail",
            ]
        )
        writer.writerow(["coords", *(["x", "y", "likelihood"] * 3)])
        writer.writerow([0, 11.0, 21.0, 0.91, 31.0, 41.0, 0.82, 51.0, 61.0, 0.73])
        writer.writerow([1, 12.0, 22.0, 0.94, 32.0, 42.0, 0.85, 52.0, 62.0, 0.76])


# ── Headless information-layer store ─────────────────────────────────


def test_reprojection_selection_store_is_headless() -> None:
    code = (
        "import sys; "
        "import avialsync.core.reprojection_selection; "
        "assert 'PySide6' not in sys.modules"
    )
    res = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=False)
    assert res.returncode == 0, res.stderr


def test_store_normalizes_full_selections_roundtrips_and_notifies() -> None:
    store = ReprojectionSelectionStore()
    events: list[int] = []
    store.observe(lambda: events.append(1))

    markers = ("nose", "paw", "tail")
    assert store.allows("Front.mp4", "nose") is True
    assert store.selected_for("Front.mp4", markers) == markers
    assert not store.has_any_override()

    snap = store.build_snapshot(
        {
            "Front.mp4": ["nose"],
            "Left.mp4": ["nose", "paw", "tail"],  # full set -> normalized out
            "Side.mp4": [],  # empty -> explicitly stored as 0 markers
        },
        markers,
    )
    assert snap == {"Front.mp4": ("nose",), "Side.mp4": ()}
    assert store.apply_snapshot(snap) is True
    assert len(events) == 1
    assert store.apply_snapshot(snap) is False  # idempotent

    assert store.selected_for("Front.mp4", markers) == ("nose",)
    assert store.selected_for("Left.mp4", markers) == markers
    assert store.selected_for("Side.mp4", markers) == ()
    assert store.has_override("Front.mp4") is True
    assert store.has_override("Left.mp4") is False

    # Session dict + relink + forget + clear
    payload = store.to_dict()
    restored = ReprojectionSelectionStore()
    restored.load(payload)
    assert restored.snapshot() == snap
    restored.relink({"Front.mp4": "D:/moved/Front.mp4"})
    assert restored.selected_for("D:/moved/Front.mp4", markers) == ("nose",)
    restored.forget_camera("Side.mp4")
    assert restored.selected_for("Side.mp4", markers) == markers
    restored.clear()
    assert not restored.has_any_override()

    assert summarize_selected_markers(("nose",), 3) == "nose"
    assert summarize_selected_markers(("a", "b", "c", "d", "e"), 6) == "a, b, c, d, +1 more"
    assert summarize_selected_markers(("a", "b"), 2) is None
    assert summarize_selected_markers(("a",), 0) is None
    assert summarize_selected_markers((), 3) == "0 markers"


def test_store_exhaustive_edge_branches() -> None:
    store = ReprojectionSelectionStore()
    events: list[int] = []
    store.observe(lambda: events.append(1))

    # Empty clear, forget, relink, and load(None) do not notify
    store.clear()
    store.forget_camera("absent.mp4")
    store.relink({})
    store.relink({"a.mp4": "b.mp4"})
    store.load(None)
    assert events == []

    # build_snapshot with empty all_markers, blank video key, and blank marker entries
    snap_no_all = store.build_snapshot({"": ["nose"], "Cam.mp4": ["", "nose"]}, ())
    assert snap_no_all == {"Cam.mp4": ("nose",)}
    snap_blank_marker_list = store.build_snapshot({"Cam.mp4": ["nose"]}, ("", "nose"))
    assert snap_blank_marker_list == {}

    # apply_snapshot filters blank video keys and blank marker names
    assert store.apply_snapshot({"": ["x"], "Cam.mp4": ["", "nose"]}) is True
    assert len(events) == 1

    # relink with unrelated camera key is a no-op; forget_camera on absent key is a no-op
    store.relink({"Other.mp4": "Moved.mp4"})
    store.forget_camera("Other.mp4")
    assert len(events) == 1

    # load ignores invalid entries and is idempotent when unchanged
    store.load({"": ["a"], "BadVal": 123, "Cam.mp4": ["", "nose"]})
    assert len(events) == 1
    store.load({"Cam.mp4": ["paw"]})
    assert len(events) == 2
    assert store.selected_for("Cam.mp4", ("nose", "paw")) == ("paw",)


def test_present_picker_preserves_uncalibrated_camera_overrides(
    window: MainWindow, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from PySide6.QtWidgets import QDialog

    from avialsync.ui import reprojection_markers_dialog as rmd

    cam_cal = str(tmp_path / "Front.mp4")
    cam_uncal = str(tmp_path / "Overhead.mp4")
    (tmp_path / "Front.mp4").write_bytes(b"")
    (tmp_path / "Overhead.mp4").write_bytes(b"")
    pose3d_path = str(tmp_path / "pose-3d" / "session_3d.csv")
    readers = _build_3d_cache(
        tmp_path / "cache_uncal",
        np.array([0.0, 0.1], dtype=np.float64),
        {"nose": np.ones((2, 3)), "paw": np.ones((2, 3)) * 2.0},
    )
    window._pose_3d_sources[pose3d_path] = readers
    window.video_grid._paths = [cam_cal, cam_uncal]
    window._calibration_state = CalibrationState(
        path=tmp_path / "cal.toml",
        cameras={cam_cal: CAMERAS["Front"]},
    )
    # Pre-existing .avv override on Overhead.mp4 (not in active calibration)
    window.reprojection_selection.apply_snapshot({cam_uncal: ("paw",)})

    def _accept_nose_only(self: ReprojectionMarkersDialog) -> int:
        self._clear_all_btn.click()
        self._table.item(0, 1).setCheckState(rmd.Qt.CheckState.Checked)
        return int(QDialog.DialogCode.Accepted)

    monkeypatch.setattr(ReprojectionMarkersDialog, "exec", _accept_nose_only)
    assert rmd.open_reprojection_markers_dialog(window) is True
    assert window.reprojection_selection.snapshot() == {
        cam_cal: ("nose",),
        cam_uncal: ("paw",),
    }

    for r in readers:
        r.source_reader.close()


def test_session_state_serializes_reprojection_markers() -> None:
    state = SessionState(
        videos=[VideoEntry(path="/rig/Front.mp4")],
        reprojection_markers={"/rig/Front.mp4": ["nose"]},
    )
    reloaded = SessionState.from_dict(state.to_dict())
    assert reloaded.reprojection_markers == {"/rig/Front.mp4": ["nose"]}


# ── Dialog UX & accessibility ────────────────────────────────────────


def test_reprojection_markers_dialog_scope_filter_toggle_and_accessibility(qtbot) -> None:
    markers = ["nose", "paw", "tail"]
    views = [
        CameraViewSpec("Front.mp4", "Front", "Front_eks.csv", ("nose", "paw", "tail")),
        CameraViewSpec("Side.mp4", "Side", None, ()),
    ]
    dlg = ReprojectionMarkersDialog(
        markers,
        views,
        {"Front.mp4": markers, "Side.mp4": markers},
    )
    qtbot.addWidget(dlg)
    dlg.show()
    qtbot.waitExposed(dlg)

    apply_accessibility(dlg)
    assert unnamed_widgets(dlg) == []
    assert "Front: 3/3" in dlg._summary_label.text()
    assert "Side: 3/3" in dlg._summary_label.text()

    # Clear only Side view via scope selector.
    dlg._scope_combo.setCurrentIndex(2)  # Side
    dlg._clear_all_btn.click()
    assert dlg.selected_by_video() == {"Front.mp4": ["nose", "paw", "tail"], "Side.mp4": []}

    # Filter to 'paw' and Select All in Side view -> only 'paw' enabled on Side!
    dlg._filter_edit.setText("paw")
    assert dlg._table.isRowHidden(0) is True
    assert dlg._table.isRowHidden(1) is False
    dlg._select_all_btn.click()
    dlg._filter_edit.clear()
    assert dlg.selected_by_video() == {"Front.mp4": ["nose", "paw", "tail"], "Side.mp4": ["paw"]}

    # Double-clicking 'nose' row label toggles across all views.
    dlg._on_cell_double_clicked(0, 0)  # mixed (Checked on Front, Unchecked on Side) -> Checked all
    assert "nose" in dlg.selected_by_video()["Side.mp4"]
    dlg._on_cell_double_clicked(0, 0)  # all Checked -> Unchecked all
    assert "nose" not in dlg.selected_by_video()["Front.mp4"]
    assert "nose" not in dlg.selected_by_video()["Side.mp4"]


# ── End-to-end zero-discrepancy between overlay, popup edits, undo, and export ──


def test_picker_selection_drives_live_overlay_and_overrides_export_with_zero_discrepancy(
    window: MainWindow, tmp_path: Path, qtbot
) -> None:
    assert not window._act_pick_reprojection_markers.isEnabled()

    cam_front = str(tmp_path / "Front.mp4")
    cam_left = str(tmp_path / "Left.mp4")
    (tmp_path / "Front.mp4").write_bytes(b"")
    (tmp_path / "Left.mp4").write_bytes(b"")
    pose_front = tmp_path / "Front_eks.csv"
    pose_left = tmp_path / "Left_eks.csv"
    _write_three_part_dlc(pose_front)
    _write_three_part_dlc(pose_left)

    pose3d_dir = tmp_path / "pose-3d"
    pose3d_dir.mkdir()
    pose3d_path = str(pose3d_dir / "session_3d.csv")
    cal_path = pose3d_dir / "calibration.toml"
    write_calibration(cal_path, Calibration(cameras=(CAMERAS["Front"], CAMERAS["Left"])))

    truth_nose = np.array([[5.0, -10.0, 95.0], [6.0, -9.0, 96.0]])
    truth_paw = np.array([[15.0, 5.0, 100.0], [16.0, 6.0, 101.0]])
    truth_tail = np.array([[-12.0, 8.0, 105.0], [-11.0, 9.0, 106.0]])
    readers = _build_3d_cache(
        tmp_path / "cache_sel",
        np.array([0.0, 0.1], dtype=np.float64),
        {"nose": truth_nose, "paw": truth_paw, "tail": truth_tail},
    )
    schema_3d = PoseSchema(
        points=(
            PosePoint("", "nose", ("x", "y", "z")),
            PosePoint("", "paw", ("x", "y", "z")),
            PosePoint("", "tail", ("x", "y", "z")),
        )
    )
    schema_2d = PoseSchema(
        points=(
            PosePoint("", "nose", ("x", "y"), has_likelihood=True),
            PosePoint("", "paw", ("x", "y"), has_likelihood=True),
            PosePoint("", "tail", ("x", "y"), has_likelihood=True),
        )
    )
    window._pose_3d_sources[pose3d_path] = readers
    window._inspections[pose3d_path] = SourceInspection(path=Path(pose3d_path), pose=schema_3d)
    header_front = read_pose_header(pose_front)
    assert header_front is not None
    window._pose_schemas[str(pose_front)] = schema_2d
    window._pose_schemas[str(pose_left)] = schema_2d

    window.video_grid._paths = [cam_front, cam_left]
    window._video_frame_times[cam_front] = np.array([0.0, 0.1])
    window._video_frame_times[cam_left] = np.array([0.0, 0.1])
    window._overlay_sources[cam_front] = {
        str(pose_front): {"label": "EKS", "is_ensemble": True, "points": {}}
    }
    window._overlay_sources[cam_left] = {
        str(pose_left): {"label": "EKS", "is_ensemble": True, "points": {}}
    }
    window._calibration_state = CalibrationState(
        path=cal_path,
        cameras={cam_front: CAMERAS["Front"], cam_left: CAMERAS["Left"]},
    )

    # Populate 3D canvas current positions so live overlay reprojection runs identically.
    canvas_3d = window.tracking_3d_pane.canvas
    canvas_3d._names = ("nose", "paw", "tail")
    canvas_3d._positions = np.vstack([truth_nose[0], truth_paw[0], truth_tail[0]])
    canvas_3d._valid = np.array([True, True, True])
    window._refresh_action_availability()

    assert window._act_pick_reprojection_markers.isEnabled()
    assert window._act_export_changes.isEnabled()

    # Initially all 3 markers reproject onto both views.
    assert [n for n, _, _ in calibration_controller.reprojected(window, cam_front, 0.0)] == [
        "nose",
        "paw",
        "tail",
    ]

    # Step 1: User picks ONLY 'nose' on Front, and 0 markers on Left.
    step1 = window.reprojection_selection.build_snapshot(
        {cam_front: ["nose"], cam_left: []},
        ("nose", "paw", "tail"),
    )
    window.document.execute(
        SetReprojectionMarkersCommand(before={}, after=step1),
        window._mutations,
    )

    # Live overlay immediately shows ONLY 'nose' on Front, and nothing on Left!
    assert [n for n, _, _ in calibration_controller.reprojected(window, cam_front, 0.0)] == ["nose"]
    assert calibration_controller.reprojected(window, cam_left, 0.0) == []

    # Export list offers ONLY Front (with '1/3' & 'nose' in detail), omitting Left!
    items_step1 = changes_export_controller.available_exports(window)
    assert len(items_step1) == 1
    assert items_step1[0].video == cam_front
    assert "1/3" in items_step1[0].detail and "nose" in items_step1[0].detail

    # Step 2: Inside ExportChangesDialog, user edits Front's destination AND then clicks
    # 'Pick Reprojection Markers...' to change Front -> ['tail'] and Left -> ['paw']!
    def _simulate_inline_picker(_dlg: ExportChangesDialog):
        before = window.reprojection_selection.snapshot()
        after = window.reprojection_selection.build_snapshot(
            {cam_front: ["tail"], cam_left: ["paw"]},
            ("nose", "paw", "tail"),
        )
        window.document.execute(
            SetReprojectionMarkersCommand(before=before, after=after),
            window._mutations,
        )
        return changes_export_controller.available_exports(window)

    export_dlg = ExportChangesDialog(
        items_step1, window, on_pick_reprojection=_simulate_inline_picker
    )
    qtbot.addWidget(export_dlg)
    custom_front_out = tmp_path / "Front_custom_reprojected.csv"
    export_dlg._table.item(0, 1).setText(str(custom_front_out))

    assert export_dlg._pick_markers_button is not None
    export_dlg._pick_markers_button.click()

    # Dialog & live overlay both immediately reflect the override: Front -> tail, Left -> paw!
    assert [n for n, _, _ in calibration_controller.reprojected(window, cam_front, 0.0)] == ["tail"]
    assert [n for n, _, _ in calibration_controller.reprojected(window, cam_left, 0.0)] == ["paw"]

    selected_exports = export_dlg.selected_items()
    assert len(selected_exports) == 2
    assert selected_exports[0].target == custom_front_out
    assert "tail" in selected_exports[0].detail
    assert selected_exports[1].video == cam_left
    assert "paw" in selected_exports[1].detail

    # Run worker jobs and verify ONLY the final picked marker columns were replaced!
    jobs = [reprojected_job_for(window, it) for it in selected_exports]
    assert all(j is not None for j in jobs)
    worker = ChangesExportWorker([j for j in jobs if j is not None])
    results: list[list[str]] = []
    errors: list[str] = []
    worker.finished.connect(results.append)
    worker.error.connect(errors.append)
    worker.run()
    assert not errors

    # Front CSV: nose & paw keep original 2D values; ONLY tail x/y replaced; likelihood untouched!
    front_rows = list(csv.reader(custom_front_out.open(newline="", encoding="utf-8")))
    assert front_rows[0] == ["scorer", *(["orig_dlc"] * 9)]
    expected_front_tail0 = CAMERAS["Front"].project(truth_tail[[0]])[0]
    assert front_rows[3][1:7] == [
        "11.0",
        "21.0",
        "0.91",
        "31.0",
        "41.0",
        "0.82",
    ]  # nose & paw untouched!
    assert float(front_rows[3][7]) == pytest.approx(float(expected_front_tail0[0]))
    assert float(front_rows[3][8]) == pytest.approx(float(expected_front_tail0[1]))
    assert front_rows[3][9] == "0.73"  # tail likelihood untouched!
    front_meta = json.loads(companion_path(custom_front_out).read_text(encoding="utf-8"))
    assert front_meta["reprojected_landmarks"] == ["tail"]

    # Left CSV: nose & tail keep original 2D values; ONLY paw x/y replaced; likelihood untouched!
    left_out = selected_exports[1].target
    left_rows = list(csv.reader(left_out.open(newline="", encoding="utf-8")))
    expected_left_paw0 = CAMERAS["Left"].project(truth_paw[[0]])[0]
    assert left_rows[3][1:4] == ["11.0", "21.0", "0.91"]  # nose untouched!
    assert float(left_rows[3][4]) == pytest.approx(float(expected_left_paw0[0]))
    assert float(left_rows[3][5]) == pytest.approx(float(expected_left_paw0[1]))
    assert left_rows[3][6] == "0.82"  # paw likelihood untouched!
    assert left_rows[3][7:10] == ["51.0", "61.0", "0.73"]  # tail untouched!
    left_meta = json.loads(companion_path(left_out).read_text(encoding="utf-8"))
    assert left_meta["reprojected_landmarks"] == ["paw"]

    # Undo returns to Step 1 (Front -> nose, Left -> empty), updating both overlay & export!
    window.document.undo(window._mutations)
    assert [n for n, _, _ in calibration_controller.reprojected(window, cam_front, 0.0)] == ["nose"]
    assert calibration_controller.reprojected(window, cam_left, 0.0) == []
    assert len(changes_export_controller.available_exports(window)) == 1

    # Unchecking all markers across all views disables Export Changes cleanly!
    window.document.execute(
        SetReprojectionMarkersCommand(
            before=window.reprojection_selection.snapshot(),
            after={cam_front: (), cam_left: ()},
        ),
        window._mutations,
    )
    assert not window._act_export_changes.isEnabled()
    assert changes_export_controller.available_exports(window) == []

    for r in readers:
        r.source_reader.close()
