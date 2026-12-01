"""Tests for calibrated 3D-to-2D reprojected pose CSV export (core, worker, and UI)."""

from __future__ import annotations

import csv
import json
from pathlib import Path

import numpy as np
import pytest
from PySide6.QtWidgets import QApplication
from shiboken6 import isValid

from avialsync.core.calibration import Calibration, CameraModel, write_calibration
from avialsync.core.channel_reader import MappedChannelReader
from avialsync.core.errors import ExportError
from avialsync.core.inspection import SourceInspection
from avialsync.core.pose import PosePoint, PoseSchema
from avialsync.core.pyramid import PyramidBuilder, PyramidReader
from avialsync.core.reprojected_pose_export import (
    REPROJECTED_SCORER,
    is_reprojected_pose_path,
    match_3d_to_2d_names,
    project_frames_to_camera,
    reprojected_copy_path,
    write_reprojected_copy,
    write_reprojected_csv,
)
from avialsync.core.timeline import TimeMap
from avialsync.engine.changes_export_worker import ChangesExportWorker, ReprojectedPoseJob
from avialsync.engine.export_worker import ReaderReference
from avialsync.ui import recovery
from avialsync.ui.controllers import changes_export_controller
from avialsync.ui.controllers.calibration_controller import CalibrationState
from avialsync.ui.export_dialog import (
    ANNOTATIONS,
    REPROJECTED_POSE,
    ExportChangesDialog,
    ExportItem,
)
from avialsync.ui.main_window import MainWindow
from avialsync.ui.reprojected_pose_export import (
    can_export_reprojected_pose,
    ensure_reprojection_ready,
)
from tests.wheel_fixture import CAMERAS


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


def _write_dlc_template(path: Path) -> None:
    """Write a 2D DLC/EKS CSV with scorer, likelihood, smoother columns, and a 2D-only part."""
    with open(path, "w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["scorer", *(["DLC_resnet50"] * 8)])
        writer.writerow(
            [
                "bodyparts",
                "nose",
                "nose",
                "nose",
                "nose",
                "paw",
                "paw",
                "whisker_only",
                "whisker_only",
            ]
        )
        writer.writerow(["coords", "x", "y", "likelihood", "zscore", "x", "y", "x", "y"])
        writer.writerow([0, 1.0, 2.0, 0.91, 0.12, 3.0, 4.0, 77.0, 88.0])
        writer.writerow([1, 5.0, 6.0, 0.42, 1.85, 7.0, 8.0, 79.0, 89.0])
        writer.writerow([2, 9.0, 10.0, 0.15, 3.40, 11.0, 12.0, 80.0, 90.0])


def _build_3d_cache(
    cache_dir: Path,
    times: np.ndarray,
    points_xyz: dict[str, np.ndarray],
) -> list[MappedChannelReader]:
    cache_dir.mkdir(parents=True, exist_ok=True)
    readers: list[MappedChannelReader] = []
    tmap = TimeMap()
    for name, xyz in points_xyz.items():
        for axis_i, axis in enumerate(("x", "y", "z")):
            ch = f"{name}_{axis}"
            PyramidBuilder(cache_dir, ch).build_and_save(times, xyz[:, axis_i])
            readers.append(MappedChannelReader(PyramidReader(cache_dir, ch), tmap, str(cache_dir)))
    return readers


# ── Headless core: naming, matching, projection, and CSV writers ─────


def test_reprojected_path_helpers_and_name_matching() -> None:
    src = Path("/data/FaceCam_eks.csv")
    dest = reprojected_copy_path(src)
    assert dest == Path("/data/FaceCam_eks_reprojected.csv")
    assert is_reprojected_pose_path(dest)
    assert is_reprojected_pose_path("CAM_REPROJECTED.CSV")
    assert not is_reprojected_pose_path(src)

    matched = match_3d_to_2d_names(
        [
            "",
            "head_bar",
            "CaseA",
            "casea",
            "ensemble_paw",
            "snout",
            "dup1_ear",
            "dup2_ear",
            "tail",
        ],
        ["", "head_bar", "TAIL", "CASEA", "paw", "dlc_snout", "ear", "whisker"],
    )
    assert matched == {
        "head_bar": "head_bar",
        "TAIL": "tail",
        "paw": "ensemble_paw",
        "dlc_snout": "snout",
    }
    assert match_3d_to_2d_names([], []) == {}


def test_project_frames_to_camera_filters_nan_and_points_behind_camera() -> None:
    cam = CameraModel(
        name="Front",
        size=(640, 480),
        matrix=np.array([[500.0, 0.0, 320.0], [0.0, 500.0, 240.0], [0.0, 0.0, 1.0]]),
        distortions=np.zeros(5),
        rotation=np.zeros(3),
        translation=np.zeros(3),
    )
    world = {
        "all_nan": np.full((2, 3), np.nan),
        "all_behind": np.array([[0.0, 0.0, -10.0], [1.0, 2.0, 0.0]]),
        "mixed": np.array(
            [
                [np.nan, 0.0, 50.0],
                [0.0, 0.0, -5.0],
                [10.0, -20.0, 100.0],
            ]
        ),
    }
    projected = project_frames_to_camera(cam, world)
    assert np.all(np.isnan(projected["all_nan"]))
    assert np.all(np.isnan(projected["all_behind"]))
    assert np.all(np.isnan(projected["mixed"][:2]))
    assert np.allclose(projected["mixed"][2], [370.0, 140.0])


def test_write_reprojected_copy_preserves_scorer_likelihood_derived_and_unmatched_columns(
    tmp_path: Path,
) -> None:
    source = tmp_path / "FaceCam_eks.csv"
    _write_dlc_template(source)
    target = reprojected_copy_path(source)

    projected = {
        "nose": np.array([[101.5, 202.25], [np.nan, np.nan]]),
        "ensemble_paw": np.array([[301.0, 401.0], [302.0, 402.0]]),
    }
    report = write_reprojected_copy(
        source,
        target,
        projected,
        sources=(tmp_path / "pose3d.csv",),
        session=tmp_path / "trial.avv",
    )
    # Frame 0: nose + paw projected (2); Frame 1: nose NaN (cleared) + paw projected (1);
    # Frame 2: past len(xy)=2 -> nose + paw cleared (2).
    assert report.rows == 3
    assert report.projected_rows == 2
    assert report.projected_points == 3
    assert report.cleared_points == 3

    rows = list(csv.reader(target.open(newline="", encoding="utf-8")))
    # Header rows — including original scorer — stay untouched!
    original_rows = list(csv.reader(source.open(newline="", encoding="utf-8")))
    assert rows[:3] == original_rows[:3]

    # Row 0 (frame 0): nose x/y & paw x/y replaced; likelihood, zscore, whisker_only untouched!
    assert float(rows[3][1]) == pytest.approx(101.5)
    assert float(rows[3][2]) == pytest.approx(202.25)
    assert rows[3][3] == "0.91"
    assert rows[3][4] == "0.12"
    assert float(rows[3][5]) == pytest.approx(301.0)
    assert float(rows[3][6]) == pytest.approx(401.0)
    assert rows[3][7:9] == ["77.0", "88.0"]

    # Row 1 (frame 1): nose cleared to "", likelihood 0.42 & zscore 1.85 untouched, paw projected!
    assert rows[4][1:5] == ["", "", "0.42", "1.85"]
    assert float(rows[4][5]) == pytest.approx(302.0)
    assert float(rows[4][6]) == pytest.approx(402.0)
    assert rows[4][7:9] == ["79.0", "89.0"]

    # Row 2 (frame 2): out-of-range in projected -> cleared x/y, likelihood 0.15 untouched!
    assert rows[5][1:5] == ["", "", "0.15", "3.4"]
    assert rows[5][5:9] == ["", "", "80.0", "90.0"]

    companion = target.with_name("FaceCam_eks_reprojected_avialsync.json")
    meta = json.loads(companion.read_text(encoding="utf-8"))
    assert meta["format"] == "avialsync-reprojected-pose/1"
    assert meta["edit_counts"]["projected_points"] == 3


def test_write_reprojected_copy_edge_cases_and_validation(tmp_path: Path) -> None:
    source = tmp_path / "pose.csv"
    # Header where "only_x" lacks y, "only_y" lacks x, plus short/malformed/negative rows
    with open(source, "w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["scorer", "DLC", "DLC", "DLC", "DLC"])
        writer.writerow(["bodyparts", "nose", "nose", "only_x", "only_y"])
        writer.writerow(["coords", "x", "y", "x", "y"])
        writer.writerow([])
        writer.writerow(["not_a_frame", "1", "2", "3", "4"])
        writer.writerow(["-1", "1", "2", "3", "4"])
        writer.writerow(["0"])  # shorter than x_col=1
        writer.writerow(["0", "1"])  # shorter than y_col=2
        writer.writerow(["1", "5", "6", "7", "8"])
        writer.writerow(["2", "9", "10", "11", "12"])

    with pytest.raises(ValueError, match="different path"):
        write_reprojected_copy(source, source, {})

    bad = tmp_path / "plain.csv"
    bad.write_text("time,val\n0.0,1.0\n", encoding="utf-8")
    with pytest.raises(ValueError, match="no DeepLabCut"):
        write_reprojected_copy(bad, tmp_path / "plain_reprojected.csv", {})

    # Empty targets dict exercises `and targets` False branch
    unmatched_target = tmp_path / "unmatched_reprojected.csv"
    rep_unmatched = write_reprojected_copy(source, unmatched_target, {"other": np.zeros((2, 2))})
    assert rep_unmatched.rows == 7
    assert rep_unmatched.projected_points == 0

    # Header-only CSV (0 data rows)
    header_only = tmp_path / "header_only.csv"
    with open(header_only, "w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["scorer", "DLC", "DLC"])
        writer.writerow(["bodyparts", "nose", "nose"])
        writer.writerow(["coords", "x", "y"])
    rep_empty = write_reprojected_copy(
        header_only,
        tmp_path / "header_only_reprojected.csv",
        {"nose": np.array([[1.0, 2.0]])},
    )
    assert rep_empty.rows == 0

    # Matched nose (incl. finite px + NaN py at frame 2) + incomplete columns + malformed rows
    edge_target = tmp_path / "edge_reprojected.csv"
    rep_edge = write_reprojected_copy(
        source,
        edge_target,
        {
            "nose": np.array([[10.0, 20.0], [30.0, 40.0], [50.0, np.nan]]),
            "only_x": np.zeros((3, 2)),
            "only_y": np.zeros((3, 2)),
        },
    )
    assert rep_edge.rows == 7
    assert rep_edge.projected_points == 1
    assert rep_edge.cleared_points == 1


def test_write_reprojected_csv_standalone_single_and_multi_animal(tmp_path: Path) -> None:
    single_target = tmp_path / "CamA_reprojected.csv"
    rep_single = write_reprojected_csv(
        single_target,
        ["nose"],
        {"nose": np.array([[12.5, 34.5], [np.nan, np.nan]])},
        frame_count=3,
    )
    assert rep_single.rows == 3
    assert rep_single.projected_rows == 1
    assert rep_single.projected_points == 1
    assert rep_single.cleared_points == 2
    rows_single = list(csv.reader(single_target.open(newline="", encoding="utf-8")))
    assert rows_single[0] == ["scorer", REPROJECTED_SCORER, REPROJECTED_SCORER, REPROJECTED_SCORER]
    assert rows_single[1] == ["bodyparts", "nose", "nose", "nose"]
    assert rows_single[2] == ["coords", "x", "y", "likelihood"]
    assert rows_single[3] == ["0", "12.5", "34.5", "1.0"]
    assert rows_single[4] == ["1", "", "", ""]
    assert rows_single[5] == ["2", "", "", ""]

    multi_target = tmp_path / "CamB_reprojected.csv"
    rep_multi = write_reprojected_csv(
        multi_target,
        ["m1_nose"],
        {"m1_nose": np.array([[50.0, 60.0]])},
        frame_count=1,
        point_labels={"m1_nose": ("m1", "nose")},
    )
    assert rep_multi.projected_points == 1
    rows_multi = list(csv.reader(multi_target.open(newline="", encoding="utf-8")))
    assert rows_multi[1] == ["individuals", "m1", "m1", "m1"]
    assert rows_multi[2] == ["bodyparts", "nose", "nose", "nose"]

    # Standalone edge branches: finite px + NaN py, empty bodyparts, and zero frames
    partial_nan_target = tmp_path / "CamC_reprojected.csv"
    rep_pnan = write_reprojected_csv(
        partial_nan_target,
        ["nose"],
        {"nose": np.array([[12.5, np.nan]])},
        frame_count=1,
    )
    assert rep_pnan.cleared_points == 1
    assert rep_pnan.projected_rows == 0

    zero_target = tmp_path / "CamZero_reprojected.csv"
    rep_zero = write_reprojected_csv(zero_target, [], {}, frame_count=0, point_labels={})
    assert rep_zero.rows == 0


# ── Worker & UI integration: Export Changes + Exports tab ────────────


def test_worker_reprojected_pose_job_respects_time_map_and_gaps(tmp_path: Path, qtbot) -> None:
    cam = CAMERAS["Front"]
    truth_0 = np.array([10.0, -20.0, 95.0])
    truth_1 = np.array([15.0, -15.0, 100.0])
    truth_2 = np.array([20.0, -10.0, 105.0])
    # Regular dt=0.1 except a 2.0 s gap between index 1 (t=1.1) and index 2 (t=3.1).
    times_3d = np.array([1.0, 1.1, 3.1, 3.2], dtype=np.float64)
    readers = _build_3d_cache(
        tmp_path / "cache3d",
        times_3d,
        {"nose": np.vstack([truth_0, truth_1, truth_2, truth_2])},
    )
    by_ch = {r.channel_id: ReaderReference.from_reader(r) for r in readers}
    template = tmp_path / "Front_eks.csv"
    _write_dlc_template(template)
    target = reprojected_copy_path(template)

    # Video local times [0.0, 1.0, 2.1] shifted by offset=-1.0 -> master [1.0, 2.0, 3.1].
    # At master 2.0, sample index 1 (t=1.1) precedes the 2.0 s gap -> masked as NaN!
    video_map = TimeMap(offset=-1.0)
    job = ReprojectedPoseJob(
        target=target,
        video=tmp_path / "Front.mp4",
        camera=cam,
        pose_3d_source=tmp_path / "pose3d.csv",
        calibration_path=tmp_path / "calibration.toml",
        axes={"nose": (by_ch["nose_x"], by_ch["nose_y"], by_ch["nose_z"])},
        video_time_map=video_map,
        template_2d=template,
        frame_times=np.array([0.0, 1.0, 2.1], dtype=np.float64),
    )
    worker = ChangesExportWorker([job])
    results: list[list[str]] = []
    errors: list[str] = []
    worker.finished.connect(results.append)
    worker.error.connect(errors.append)
    worker.run()

    assert not errors
    assert "2 reprojected point(s) in 3 row(s)" in results[0][0]
    rows = list(csv.reader(target.open(newline="", encoding="utf-8")))
    px0 = cam.project(truth_0)[0]
    px2 = cam.project(truth_2)[0]
    assert float(rows[3][1]) == pytest.approx(float(px0[0]))
    assert float(rows[3][2]) == pytest.approx(float(px0[1]))
    assert rows[3][3] == "0.91"  # likelihood untouched
    assert rows[4][1:4] == ["", "", "0.42"]  # gapped 3D interval cleared, likelihood kept
    assert float(rows[5][1]) == pytest.approx(float(px2[0]))
    assert float(rows[5][2]) == pytest.approx(float(px2[1]))
    assert rows[5][3] == "0.15"  # likelihood untouched

    for r in readers:
        r.source_reader.close()


def test_export_changes_and_exports_tab_offer_reprojected_pose_and_preserve_manual_selection(
    window: MainWindow, tmp_path: Path, qtbot
) -> None:
    assert not window._act_export_changes.isEnabled()
    assert not can_export_reprojected_pose(window)

    cam_front = str(tmp_path / "Front.mp4")
    cam_left = str(tmp_path / "Left.mp4")
    (tmp_path / "Front.mp4").write_bytes(b"")
    (tmp_path / "Left.mp4").write_bytes(b"")
    pose_front = tmp_path / "Front_eks.csv"
    _write_dlc_template(pose_front)

    pose3d_dir = tmp_path / "pose-3d"
    pose3d_dir.mkdir()
    pose3d_path = str(pose3d_dir / "session_3d.csv")
    cal_path = pose3d_dir / "calibration.toml"
    write_calibration(
        cal_path,
        Calibration(cameras=(CAMERAS["Front"], CAMERAS["Left"])),
    )

    truth = np.array([[10.0, -20.0, 95.0], [12.0, -18.0, 98.0], [14.0, -16.0, 100.0]])
    readers = _build_3d_cache(
        tmp_path / "cache_ui",
        np.array([0.0, 0.1, 0.2], dtype=np.float64),
        {"nose": truth, "paw": truth + 5.0},
    )
    window._pose_3d_sources[pose3d_path] = readers
    window._inspections[pose3d_path] = SourceInspection(
        path=Path(pose3d_path),
        pose=PoseSchema(
            points=(
                PosePoint("", "nose", ("x", "y", "z")),
                PosePoint("", "paw", ("x", "y", "z")),
            )
        ),
    )
    window.video_grid._paths = [cam_front, cam_left]
    window._video_frame_times[cam_front] = np.array([0.0, 0.1, 0.2])
    window._video_frame_times[cam_left] = np.array([0.0, 0.1, 0.2])
    window._overlay_sources[cam_front] = {
        str(pose_front): {"label": "EKS", "is_ensemble": True, "points": {}}
    }
    window._calibration_state = CalibrationState(
        path=cal_path,
        cameras={cam_front: CAMERAS["Front"], cam_left: CAMERAS["Left"]},
    )
    window._refresh_action_availability()

    # Both File -> Export Changes... and the Exports inspector tab button follow the same QAction!
    assert window._act_export_changes.isEnabled()
    assert window.export_panel._buttons["changes"].isEnabled()

    # With no manual edits, reprojected exports are offered and ticked by default.
    items = changes_export_controller.available_exports(window)
    assert [it.kind for it in items] == [REPROJECTED_POSE, REPROJECTED_POSE]
    assert all(it.selected for it in items)
    assert items[0].target == tmp_path / "Front_eks_reprojected.csv"
    assert items[1].target == tmp_path / "Left_reprojected.csv"

    # Execute both jobs (template copy on Front + standalone synthesis on Left)
    jobs = [changes_export_controller._job_for(window, it) for it in items]
    assert all(isinstance(j, ReprojectedPoseJob) for j in jobs)
    worker = ChangesExportWorker(jobs)
    done: list[list[str]] = []
    worker.finished.connect(done.append)
    worker.run()
    assert len(done) == 1 and len(done[0]) == 2
    assert items[0].target.is_file()
    assert items[1].target.is_file()

    # When a manual annotation also exists, manual changes stay ticked and reprojections unticked.
    window.annotation_store.add_point(0.1, label="reach")
    mixed = changes_export_controller.available_exports(window)
    assert [it.kind for it in mixed] == [ANNOTATIONS, REPROJECTED_POSE, REPROJECTED_POSE]
    assert mixed[0].selected is True
    assert mixed[1].selected is False
    assert mixed[2].selected is False

    for r in readers:
        r.source_reader.close()


def test_ensure_reprojection_ready_requests_calibration_only_when_needed(
    window: MainWindow, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cam_a = str(tmp_path / "A.mp4")
    cam_b = str(tmp_path / "B.mp4")
    pose3d = str(tmp_path / "pose-3d" / "p3d.csv")
    readers = _build_3d_cache(tmp_path / "c3d", np.array([0.0, 0.1]), {"nose": np.ones((2, 3))})
    window._pose_3d_sources[pose3d] = readers
    window.video_grid._paths = [cam_a, cam_b]

    asked: list[bool] = []
    monkeypatch.setattr(
        "avialsync.ui.controllers.calibration_controller.acquire_calibration",
        lambda _w, on_ready, _on_cancel: (asked.append(True), on_ready()),
    )
    proceeded: list[bool] = []
    assert (
        ensure_reprojection_ready(
            window, has_manual_changes=True, proceed=lambda: proceeded.append(True)
        )
        is False
    )
    assert not asked

    assert (
        ensure_reprojection_ready(
            window, has_manual_changes=False, proceed=lambda: proceeded.append(True)
        )
        is True
    )
    assert asked == [True]
    assert proceeded == [True]

    for r in readers:
        r.source_reader.close()


def test_worker_cancellation_and_missing_video_raise_export_error(tmp_path: Path) -> None:
    readers = _build_3d_cache(tmp_path / "cancel_cache", np.array([0.0]), {"nose": np.ones((1, 3))})
    by_ch = {r.channel_id: ReaderReference.from_reader(r) for r in readers}
    missing_video_job = ReprojectedPoseJob(
        target=tmp_path / "out_reprojected.csv",
        video=tmp_path / "absent.mp4",
        camera=CAMERAS["Front"],
        pose_3d_source=tmp_path / "p3d.csv",
        calibration_path=tmp_path / "cal.toml",
        axes={"nose": (by_ch["nose_x"], by_ch["nose_y"], by_ch["nose_z"])},
        frame_times=None,
    )
    from avialsync.engine.reprojected_pose_job import run_reprojected_pose_job

    with pytest.raises(ExportError, match="unavailable"):
        run_reprojected_pose_job(missing_video_job)

    cancel_job = ReprojectedPoseJob(
        target=tmp_path / "out_reprojected.csv",
        video=tmp_path / "absent.mp4",
        camera=CAMERAS["Front"],
        pose_3d_source=tmp_path / "p3d.csv",
        calibration_path=tmp_path / "cal.toml",
        axes={"nose": (by_ch["nose_x"], by_ch["nose_y"], by_ch["nose_z"])},
        frame_times=np.array([0.0]),
    )
    with pytest.raises(ExportError, match="cancelled"):
        run_reprojected_pose_job(cancel_job, should_cancel=lambda: True)

    for r in readers:
        r.source_reader.close()


def test_export_changes_dialog_shows_full_windows_paths_without_drive_colon_wrap(
    qtbot, tmp_path: Path
) -> None:
    """Long Windows paths must middle-elide cleanly instead of wrapping at 'C:...'."""
    from PySide6.QtCore import Qt

    from avialsync.ui import export_destinations

    # Even if an earlier Browse saved another folder, rows still default beside their own data.
    other_dir = tmp_path / "other_folder"
    other_dir.mkdir()
    export_destinations.remember("changes", other_dir / "old.csv")

    deep_target = Path(
        r"C:\Users\researcher\Documents\experiments\2026_11_30_session_04\pose_2d"
        r"\FaceCam_eks_reprojected.csv"
    )
    item = ExportItem(
        kind=REPROJECTED_POSE,
        title="Reprojected 2D pose — FaceCam_eks.csv",
        detail="Reprojected pose",
        target=deep_target,
    )
    dialog = ExportChangesDialog([item])
    qtbot.addWidget(dialog)
    dialog.show()

    assert dialog._table.wordWrap() is False
    assert dialog._table.textElideMode() == Qt.TextElideMode.ElideMiddle
    assert dialog._table.isColumnHidden(2) is True
    assert dialog._table.isColumnHidden(3) is True
    dest_item = dialog._table.item(0, 1)
    assert dest_item is not None
    assert Path(dest_item.text()) == deep_target
    assert Path(dest_item.toolTip()) == deep_target

    # Render the Destination cell and confirm text extends well past the 'C:' prefix!
    qtbot.waitExposed(dialog)
    grabbed = dialog._table.viewport().grab().toImage()
    col_x = dialog._table.columnViewportPosition(1)
    col_w = dialog._table.columnWidth(1)
    row_y = dialog._table.rowViewportPosition(0)
    row_h = dialog._table.rowHeight(0)
    assert col_w > 250
    bg = grabbed.pixelColor(col_x + col_w - 4, row_y + 2)
    far_right_glyphs = sum(
        1
        for x in range(col_x + 80, col_x + min(col_w - 10, 260))
        for y in range(row_y + 3, row_y + row_h - 3)
        if abs(grabbed.pixelColor(x, y).lightness() - bg.lightness()) > 30
    )
    assert far_right_glyphs > 25, (
        "path text must render across the Destination column, not stop at 'C:...'"
    )


def test_exact_time_map_coverage_pre_start_nan_and_mismatched_channel_lengths(
    tmp_path: Path,
) -> None:
    from avialsync.engine.reprojected_pose_job import run_reprojected_pose_job

    cam = CAMERAS["Front"]
    truth_0 = np.array([10.0, -20.0, 95.0])
    truth_1 = np.array([15.0, -15.0, 100.0])

    # Build unequal-length XYZ channels: z has only 2 samples while x & y have 3!
    cache_dir = tmp_path / "unequal_cache"
    cache_dir.mkdir()
    PyramidBuilder(cache_dir, "nose_x").build_and_save(
        np.array([1.0, 1.1, 1.2]), np.array([truth_0[0], truth_1[0], 30.0])
    )
    PyramidBuilder(cache_dir, "nose_y").build_and_save(
        np.array([1.0, 1.1, 1.2]), np.array([truth_0[1], truth_1[1], -5.0])
    )
    PyramidBuilder(cache_dir, "nose_z").build_and_save(
        np.array([1.0, 1.1]), np.array([truth_0[2], truth_1[2]])
    )

    pose_map = TimeMap()
    pose_map.set_exact_mapping(np.array([10.0, 10.1]), np.array([1.0, 1.1]))
    rx = MappedChannelReader(PyramidReader(cache_dir, "nose_x"), pose_map, "pose3d")
    ry = MappedChannelReader(PyramidReader(cache_dir, "nose_y"), pose_map, "pose3d")
    rz = MappedChannelReader(PyramidReader(cache_dir, "nose_z"), pose_map, "pose3d")

    video_map = TimeMap()
    video_map.set_exact_mapping(
        np.array([9.95, 10.0, 10.1, 10.2]),
        np.array([0.0, 0.1, 0.2, 0.3]),
    )
    # Frame 0 (src=-0.1): outside video_map exact_source -> NaN!
    # Frame 1 (src=0.0 -> master=9.95): 50 ms BEFORE pose_map / times[0] -> causal NaN!
    # Frame 2 (src=0.1 -> master=10.0 -> pose=1.0): covered -> truth_0!
    # Frame 3 (src=0.2 -> master=10.1 -> pose=1.1): covered -> truth_1!
    # Frame 4 (src=0.3 -> master=10.2): outside pose_map exact_master [10.0, 10.1] -> NaN!
    target = tmp_path / "Front_reprojected.csv"
    job = ReprojectedPoseJob(
        target=target,
        video=tmp_path / "Front.mp4",
        camera=cam,
        pose_3d_source=tmp_path / "pose3d.csv",
        calibration_path=tmp_path / "calibration.toml",
        axes={
            "nose": (
                ReaderReference.from_reader(rx),
                ReaderReference.from_reader(ry),
                ReaderReference.from_reader(rz),
            )
        },
        video_time_map=video_map,
        frame_times=np.array([-0.1, 0.0, 0.1, 0.2, 0.3], dtype=np.float64),
    )
    summary = run_reprojected_pose_job(job)
    assert "2 reprojected point(s) in 5 row(s)" in summary
    rows = list(csv.reader(target.open(newline="", encoding="utf-8")))
    assert rows[3][1:4] == ["", "", ""]  # Frame 0: out of video exact coverage
    assert rows[4][1:4] == ["", "", ""]  # Frame 1: pre-start (9.95 < 10.0) stays NaN!
    px0 = cam.project(truth_0)[0]
    px1 = cam.project(truth_1)[0]
    assert float(rows[5][1]) == pytest.approx(float(px0[0]))
    assert float(rows[6][1]) == pytest.approx(float(px1[0]))
    assert rows[7][1:4] == ["", "", ""]  # Frame 4: out of pose exact coverage

    for r in (rx, ry, rz):
        r.source_reader.close()


def test_loose_3d_channels_custom_markers_multi_source_targets_and_quiet_cache(
    window: MainWindow, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    from avialsync.core.custom_markers import CustomMarker
    from avialsync.ui import reprojected_pose_export as rpe

    cam_front = str(tmp_path / "Front.mp4")
    (tmp_path / "Front.mp4").write_bytes(b"")
    window.video_grid._paths = [cam_front]
    window.video_grid.panes = [
        SimpleNamespace(
            time_map=TimeMap(),
            set_custom_markers=lambda _m: None,
            frame_record_at=lambda _t: (0, 0.0),
            close=lambda: None,
            deleteLater=lambda: None,
        )
    ]
    window._video_frame_times[cam_front] = np.array([0.0, 0.1], dtype=np.float64)

    # Verify negative _quiet_calibration_state lookup is memoized (not re-probed per refresh)
    locate_calls: list[int] = []
    orig_locate = rpe.calibration_ref.locate
    monkeypatch.setattr(
        rpe.calibration_ref,
        "locate",
        lambda folder: (locate_calls.append(1), orig_locate(folder))[1],
    )
    assert rpe.calibrated_camera_paths(window) == []
    assert rpe.calibrated_camera_paths(window) == []
    assert len(locate_calls) == 1

    # Install calibration, 1 pose3d source, 1 loose plotted 3D source, and 1 custom 3D marker
    cal_path = tmp_path / "calibration.toml"
    write_calibration(cal_path, Calibration(cameras=(CAMERAS["Front"],)))
    window._calibration_state = CalibrationState(
        path=cal_path, cameras={cam_front: CAMERAS["Front"]}
    )

    pose_a = str(tmp_path / "run1" / "_eks.csv")
    loose_b = str(tmp_path / "run2" / "_eks.csv")
    readers_a = _build_3d_cache(
        tmp_path / "cache_a", np.array([0.0, 0.1]), {"nose": np.array([[5.0, -5.0, 90.0]] * 2)}
    )
    readers_b = _build_3d_cache(
        tmp_path / "cache_b", np.array([0.0, 0.1]), {"beak": np.array([[8.0, -3.0, 92.0]] * 2)}
    )
    for r in readers_b:
        r._source_id = loose_b  # loose plotted source id distinct from cache_dir
    window._pose_3d_sources[pose_a] = readers_a
    window._plotted_readers = list(readers_b)
    window.custom_markers.load([CustomMarker(name="post", frame=1, xyz=(2.0, 4.0, 88.0))])

    assert rpe.available_3d_markers(window) == ["nose", "beak", "post"]
    items = rpe.reprojected_export_items(window, has_manual_changes=False)
    assert len(items) == 2
    # Colliding `_eks.csv` stems in run1/ vs run2/ produce distinct *_reprojected.csv targets!
    assert items[0].target != items[1].target
    assert items[0].target.name.endswith("_reprojected.csv")
    assert items[1].target.name.endswith("_reprojected.csv")

    jobs = [rpe.reprojected_job_for(window, it) for it in items]
    assert all(j is not None for j in jobs)
    worker = ChangesExportWorker([j for j in jobs if j is not None])
    worker.run()

    rows_0 = list(csv.reader(items[0].target.open(newline="", encoding="utf-8")))
    # First job carries both pose_a ('nose') and custom marker ('post' on frame 1 only)!
    assert rows_0[1] == ["bodyparts", "nose", "nose", "nose", "post", "post", "post"]
    assert rows_0[3][4:7] == ["", "", ""]  # frame 0: custom marker absent -> blank
    assert rows_0[4][4] != "" and rows_0[4][6] == "1.0"  # frame 1: custom marker projected!

    rows_1 = list(csv.reader(items[1].target.open(newline="", encoding="utf-8")))
    assert rows_1[1] == ["bodyparts", "beak", "beak", "beak"]

    for r in (*readers_a, *readers_b):
        r.source_reader.close()


def test_session_restore_preserves_reprojection_and_prop_tracking_with_relink(
    window: MainWindow, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from avialsync.core.session import VideoEntry
    from avialsync.ui.controllers import relink_controller, session_controller

    old_cam = str(tmp_path / "old" / "Front.mp4")
    new_dir = tmp_path / "moved"
    new_dir.mkdir()
    new_cam_path = new_dir / "Front.mp4"
    new_cam_path.write_bytes(b"")

    window.reprojection_selection.load({old_cam: ["nose", "tail"]})
    window.prop_tracking_selection.load(
        {
            "RunWheel": {
                "features": ["center", "bar_0_a"],
                "targets": ["3d", old_cam],
                "include_derived": False,
            }
        }
    )
    saved = session_controller.build_session_state(window)
    saved.videos = [VideoEntry(path=old_cam)]

    # Simulate opening the saved .avv session after a workspace reset and relinking the moved camera
    window.reset_transient_ui_state()
    assert window.reprojection_selection.to_dict() == {}
    assert window.prop_tracking_selection.to_dict() == {}

    monkeypatch.setattr(
        relink_controller,
        "relink_missing",
        lambda _win, _state: {old_cam: str(new_cam_path)},
    )
    monkeypatch.setattr(window, "_load_video", lambda *_a, **_kw: None)
    session_controller.restore_session(window, saved)

    assert window.reprojection_selection.to_dict() == {str(new_cam_path): ["nose", "tail"]}
    assert window.prop_tracking_selection.to_dict() == {
        "RunWheel": {
            "features": ["center", "bar_0_a"],
            "targets": ["3d", str(new_cam_path)],
            "include_derived": False,
        }
    }
    # Subsequent autosave / build_session_state must keep both relinked selections intact
    resaved = session_controller.build_session_state(window)
    assert resaved.reprojection_markers == {str(new_cam_path): ["nose", "tail"]}
    assert resaved.prop_tracking == {
        "RunWheel": {
            "features": ["center", "bar_0_a"],
            "targets": ["3d", str(new_cam_path)],
            "include_derived": False,
        }
    }
