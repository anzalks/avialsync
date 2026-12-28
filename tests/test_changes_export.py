"""The one export channel: what it offers, what it writes, and what it says.

Export used to be four menu items and a fifth button on the annotation panel,
each with its own dialog and — in the panel's case — its own copy of the CSV
layout, written on the UI thread. This covers the single surface that replaced
it, and carries forward the three properties the removed
``AnnotationExportWorker`` used to pin: the row layout, that the worker cannot
see later edits to the store, and that an unwritable path is reported rather
than swallowed.
"""

from __future__ import annotations

import csv
import json
from pathlib import Path

import numpy as np
import pytest
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication
from shiboken6 import isValid

from avialsync.core.channel_reader import MappedChannelReader
from avialsync.core.dlc_export import LabeledFrame
from avialsync.core.errors import ExportError
from avialsync.core.identity_groups import ANIMALS, groups_for_schema
from avialsync.core.identity_swaps import SwapEvent
from avialsync.core.point_edits import PointKey, PointMove
from avialsync.core.pose_header import read_pose_header
from avialsync.core.pyramid import PyramidBuilder, PyramidReader
from avialsync.core.timeline import TimeMap
from avialsync.engine.changes_export_worker import (
    AnnotationJob,
    ChangesExportWorker,
    CorrectedPoseJob,
    RetrainingJob,
)
from avialsync.ui import recovery
from avialsync.ui.annotations import (
    MARKER_COLUMNS,
    AnnotationStore,
    VideoFrame,
    marker_rows,
    write_marker_rows,
)
from avialsync.ui.controllers import changes_export_controller
from avialsync.ui.export_dialog import ANNOTATIONS, CORRECTED_POSE, RETRAINING_SET
from avialsync.ui.main_window import MainWindow


def _register_export_pose(
    window: MainWindow, source: str, times: list[float], rate: float, cache: Path
) -> None:
    """Register real cached channels so export snapshots can reopen them on a worker."""
    from tests.test_fix_tracker import _register_pose_source

    _register_pose_source(window, source, times, rate)
    cache.mkdir()
    axis = np.asarray(times, dtype=np.float64)
    points = []
    for channel in ("nose_x", "nose_y"):
        PyramidBuilder(cache, channel).build_and_save(axis, np.zeros(len(axis)))
        points.append(MappedChannelReader(PyramidReader(cache, channel), TimeMap(), source))
    window._overlay_sources["cam.mp4"][source]["points"] = {"nose": tuple(points)}


@pytest.fixture(autouse=True)
def isolated_recovery_dir(tmp_path, monkeypatch):
    target = tmp_path / "appdata"
    target.mkdir()
    monkeypatch.setattr(recovery, "recovery_dir", lambda: target)
    yield target


@pytest.fixture
def window(qapp: QApplication, qtbot) -> MainWindow:
    win = MainWindow()
    qtbot.addWidget(win)
    yield win
    if isValid(win):
        win.close()


def _pose_file(tmp_path: Path) -> Path:
    path = tmp_path / "eks.csv"
    with open(path, "w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["scorer", "DLC", "DLC", "DLC", "DLC"])
        writer.writerow(["bodyparts", "nose", "nose", "tail", "tail"])
        writer.writerow(["coords", "x", "y", "x", "y"])
        for frame in range(4):
            writer.writerow([frame, 10.0 + frame, 20.0, 30.0 + frame, 40.0])
    return path


def _run(worker: ChangesExportWorker, qtbot) -> tuple[list, list]:
    """Run a worker on this thread; it touches nothing that needs another."""
    results: list = []
    errors: list = []
    worker.finished.connect(results.append)
    worker.error.connect(errors.append)
    worker.run()
    return results, errors


# ── the annotation rows ──────────────────────────────────────────────


def test_one_row_per_marker_and_camera() -> None:
    """Carried over from the removed worker's own test."""
    store = AnnotationStore()
    store.add_point(
        1.0,
        label="stance",
        video_frames=[
            VideoFrame(path="/cam/a.mp4", frame_index=30, media_timestamp=1.0),
            VideoFrame(path="/cam/b.mp4", frame_index=31, media_timestamp=1.01),
        ],
    )
    store.add_point(2.0, label="swing")

    rows = marker_rows(store.markers)

    assert len(rows) == 3, "two cameras on the first marker, none on the second"
    assert rows[0][:3] == ["stance", "", 1.0]
    assert rows[2][3:] == ["", "", "", "", ""], "a marker with no footage still gets a row"


def test_the_layout_is_defined_once(tmp_path: Path, qtbot) -> None:
    """Three copies of these columns existed; the header comes from one now."""
    target = tmp_path / "ann.csv"
    worker = ChangesExportWorker(
        [AnnotationJob(target=target, rows=[["a", "", 1.0, "", "", "", "", ""]])]
    )

    _run(worker, qtbot)

    assert target.read_text(encoding="utf-8").splitlines()[0] == ",".join(MARKER_COLUMNS)


def test_annotations_cannot_replace_a_loaded_source(tmp_path: Path) -> None:
    source = tmp_path / "tracking.csv"
    source.write_text("original", encoding="utf-8")
    with pytest.raises(ExportError, match="loaded source"):
        write_marker_rows(source, [["a", "", 1.0, "", "", "", "", ""]], sources=(source,))
    assert source.read_text(encoding="utf-8") == "original"


def test_the_worker_cannot_see_later_edits_to_the_store(tmp_path: Path, qtbot) -> None:
    """Rows are resolved on the UI thread, so the worker holds no store at all.

    A stronger form of the deep copy the old worker made: there is nothing left
    for a later edit to leak through.
    """
    store = AnnotationStore()
    store.add_point(1.0, label="original")
    job = AnnotationJob(target=tmp_path / "ann.csv", rows=marker_rows(store.markers))

    store.clear()
    store.add_point(9.0, label="changed")
    _run(ChangesExportWorker([job]), qtbot)

    text = job.target.read_text(encoding="utf-8")
    assert "original" in text
    assert "changed" not in text


def test_an_unwritable_path_is_reported(tmp_path: Path, qtbot) -> None:
    """A missing folder means a typo. Inventing it would hide the mistake."""
    worker = ChangesExportWorker([AnnotationJob(target=tmp_path / "nope" / "ann.csv", rows=[])])

    results, errors = _run(worker, qtbot)

    assert errors
    assert not results


# ── the worker's own reporting ───────────────────────────────────────


def test_every_artifact_is_reported_in_one_answer(tmp_path: Path, qtbot) -> None:
    """They are chosen together, so the user gets one result, not three."""
    source = _pose_file(tmp_path)
    jobs = [
        AnnotationJob(target=tmp_path / "ann.csv", rows=[["a", "", 1.0, "", "", "", "", ""]]),
        CorrectedPoseJob(
            source=source,
            target=tmp_path / "eks_corrected.csv",
            corrections={1: {"nose": (99.0, 88.0)}},
        ),
    ]

    results, errors = _run(ChangesExportWorker(jobs), qtbot)

    assert not errors
    assert len(results[0]) == 2
    assert "1 annotation row(s)" in results[0][0]
    assert "1 corrected point(s)" in results[0][1]


def test_a_retraining_set_without_its_video_is_not_published(tmp_path: Path, qtbot) -> None:
    """A label file without the images it names is not a training set."""
    job = RetrainingJob(
        target=tmp_path / "training_export",
        video=tmp_path / "missing.mp4",
        video_stem="SideCam",
        scorer="avialsync",
        bodyparts=["nose"],
        frames=[LabeledFrame(frame=3, positions={"nose": (1.0, 2.0)})],
    )

    results, errors = _run(ChangesExportWorker([job]), qtbot)

    assert not results
    assert errors and "unavailable" in errors[0]
    assert not job.target.exists()


def test_a_retraining_set_writes_the_frame_png(tmp_path: Path, qtbot) -> None:
    video = Path(__file__).parent / "fixtures" / "videos" / "camera_1.mp4"
    target = tmp_path / "training_export"
    job = RetrainingJob(
        target=target,
        video=video,
        video_stem="FaceCam",
        scorer="avialsync",
        bodyparts=["nose"],
        frames=[LabeledFrame(frame=0, positions={"nose": (1.0, 2.0)})],
    )

    results, errors = _run(ChangesExportWorker([job]), qtbot)

    assert not errors
    assert "1 image(s)" in results[0][0]
    csv_path = target / "labeled-data" / "FaceCam" / "CollectedData_avialsync.csv"
    rows = list(csv.reader(csv_path.open(newline="", encoding="utf-8")))
    assert rows[3][0] == "labeled-data/FaceCam/img00000.png"
    assert not QImage(str(target / rows[3][0])).isNull()
    details = json.loads((csv_path.parent / "CollectedData_avialsync_avialsync.json").read_text())
    assert details["frames"] == [0]
    assert details["bodyparts"] == ["nose"]
    assert details["labelled_points"] == 1


def test_lightning_pose_bundle_has_root_csv_and_matching_image(tmp_path: Path, qtbot) -> None:
    video = Path(__file__).parent / "fixtures" / "videos" / "camera_1.mp4"
    target = tmp_path / "lightning_export"
    job = RetrainingJob(
        target=target,
        video=video,
        video_stem="FaceCam",
        scorer="Alice",
        bodyparts=["nose"],
        frames=[LabeledFrame(frame=0, positions={"nose": (1.0, 2.0)})],
        profile="lightning_pose",
    )
    results, errors = _run(ChangesExportWorker([job]), qtbot)
    assert not errors
    assert "1 image(s)" in results[0][0]
    rows = list(csv.reader((target / "CollectedData.csv").open(newline="", encoding="utf-8")))
    assert rows[0] == ["scorer", "Alice", "Alice"]
    assert (target / rows[3][0]).is_file()


def test_an_absent_frame_does_not_publish_a_partial_training_set(tmp_path: Path, qtbot) -> None:
    video = Path(__file__).parent / "fixtures" / "videos" / "camera_1.mp4"
    target = tmp_path / "training_export"
    job = RetrainingJob(
        target=target,
        video=video,
        video_stem="FaceCam",
        scorer="Alice",
        bodyparts=["nose"],
        frames=[LabeledFrame(frame=999999, positions={"nose": (1.0, 2.0)})],
    )
    results, errors = _run(ChangesExportWorker([job]), qtbot)
    assert not results
    assert errors and "absent" in errors[0]
    assert not target.exists()


def test_an_out_of_frame_point_does_not_publish_training_data(tmp_path: Path, qtbot) -> None:
    video = Path(__file__).parent / "fixtures" / "videos" / "camera_1.mp4"
    target = tmp_path / "training_export"
    job = RetrainingJob(
        target=target,
        video=video,
        video_stem="FaceCam",
        scorer="Alice",
        bodyparts=["nose"],
        frames=[LabeledFrame(frame=0, positions={"nose": (-1.0, 2.0)})],
    )
    results, errors = _run(ChangesExportWorker([job]), qtbot)
    assert not results
    assert errors and "outside" in errors[0]
    assert not target.exists()


def test_an_existing_bundle_is_left_intact(tmp_path: Path, qtbot) -> None:
    video = Path(__file__).parent / "fixtures" / "videos" / "camera_1.mp4"
    target = tmp_path / "training_export"
    target.mkdir()
    sentinel = target / "keep.txt"
    sentinel.write_text("existing")
    job = RetrainingJob(
        target=target,
        video=video,
        video_stem="FaceCam",
        scorer="Alice",
        bodyparts=["nose"],
        frames=[LabeledFrame(frame=0, positions={"nose": (1.0, 2.0)})],
    )
    results, errors = _run(ChangesExportWorker([job]), qtbot)
    assert not results
    assert errors and "already exists" in errors[0]
    assert sentinel.read_text() == "existing"


def test_an_unknown_job_is_an_error_not_a_silent_skip(tmp_path: Path, qtbot) -> None:
    results, errors = _run(ChangesExportWorker([object()]), qtbot)

    assert errors and "Unknown export job" in errors[0]
    assert not results


# ── what the dialog is offered ───────────────────────────────────────


def test_nothing_is_offered_for_a_session_with_no_changes(window: MainWindow) -> None:
    """What is on screen is exactly what there is to save."""
    assert changes_export_controller.available_exports(window) == []


def test_annotations_are_offered_once_there_is_one(window: MainWindow) -> None:
    window.annotation_store.add_point(1.0, label="stance")

    kinds = [item.kind for item in changes_export_controller.available_exports(window)]

    assert kinds == [ANNOTATIONS]


def test_a_corrected_source_offers_both_of_its_artifacts(
    window: MainWindow, tmp_path: Path
) -> None:
    from tests.test_fix_tracker import _register_pose_source

    pose = _pose_file(tmp_path)
    _register_pose_source(window, str(pose), [0.0, 0.1, 0.2, 0.3], rate=10.0)
    window.video_grid.point_moved.emit(
        PointMove(key=PointKey(str(pose), "nose", 1), before=None, after=(99.0, 88.0))
    )

    items = changes_export_controller.available_exports(window)

    assert [item.kind for item in items] == [CORRECTED_POSE, RETRAINING_SET]
    assert items[0].target == tmp_path / "eks_corrected.csv"
    assert items[1].target.name == "cam_eks_training_export"


def test_a_retraining_job_decodes_the_source_not_its_proxy(
    window: MainWindow, tmp_path: Path, monkeypatch
) -> None:
    """A proxy is downscaled; the labels are in the source's pixels."""
    import dataclasses

    pose = _pose_file(tmp_path)
    _register_export_pose(window, str(pose), [0.0, 0.1, 0.2, 0.3], 10.0, tmp_path / "cache")
    window.video_grid.point_moved.emit(
        PointMove(key=PointKey(str(pose), "nose", 1), before=None, after=(99.0, 88.0))
    )
    monkeypatch.setattr(
        window.video_grid, "media_path_for", lambda _path: str(tmp_path / "proxy.mp4")
    )
    item = changes_export_controller.available_exports(window)[1]

    job = changes_export_controller._job_for(window, dataclasses.replace(item, scorer="Alice"))

    assert isinstance(job, RetrainingJob)
    assert job.video == Path(item.video)
    assert job.scorer == "Alice"


def test_a_swap_alone_exports_one_edited_pose_copy(
    window: MainWindow, tmp_path: Path, qtbot
) -> None:
    """A swap changes the tracker even if nobody hand-corrected a coordinate."""
    from tests.test_pose_export import _multi_animal_pose_file

    source = _multi_animal_pose_file(tmp_path)
    header = read_pose_header(source)
    assert header is not None
    source_id = str(source)
    window._pose_schemas[source_id] = header.pose_schema()
    window.identity_swaps.set_groups(source_id, groups_for_schema(header.pose_schema()))
    window.identity_swaps.add(
        source_id,
        SwapEvent(index=1, group=ANIMALS, lanes=("testMouse", "conSpecific")),
    )

    items = changes_export_controller.available_exports(window)
    assert [item.kind for item in items] == [CORRECTED_POSE]
    assert "1 identity swap(s)" in items[0].detail
    assert window._act_export_changes.isEnabled()

    job = changes_export_controller._job_for(window, items[0])
    assert isinstance(job, CorrectedPoseJob)
    results, errors = _run(ChangesExportWorker([job]), qtbot)
    assert not errors
    assert "1 identity swap(s)" in results[0][0]
    with job.target.open(newline="", encoding="utf-8") as handle:
        data = list(csv.reader(handle))[4:]
    assert data[0][1:4] == ["10.0", "20.0", "0.05"]
    assert data[1][1:4] == ["11.0", "21.0", "0.05"]


def test_the_export_job_combines_the_same_program_as_the_viewer(
    window: MainWindow, tmp_path: Path, qtbot
) -> None:
    """A correction on the raw column follows that trajectory through a flip."""
    from tests.test_pose_export import _multi_animal_pose_file

    source = _multi_animal_pose_file(tmp_path)
    header = read_pose_header(source)
    assert header is not None
    source_id = str(source)
    window._pose_schemas[source_id] = header.pose_schema()
    window.identity_swaps.set_groups(source_id, groups_for_schema(header.pose_schema()))
    window.identity_swaps.add(
        source_id,
        SwapEvent(index=1, group=ANIMALS, lanes=("testMouse", "conSpecific")),
    )
    window.point_edits.set(PointKey(source_id, "conSpecific_snout", 1), (99.0, 98.0))

    item = changes_export_controller.available_exports(window)[0]
    job = changes_export_controller._job_for(window, item)
    assert isinstance(job, CorrectedPoseJob)
    results, errors = _run(ChangesExportWorker([job]), qtbot)

    assert not errors
    assert "1 corrected point(s), 1 identity swap(s)" in results[0][0]
    with job.target.open(newline="", encoding="utf-8") as handle:
        data = list(csv.reader(handle))[4:]
    assert data[1][1:7] == ["99.0", "98.0", "1.0", "10.0", "20.0", "0.05"]


def test_the_retraining_set_is_not_ticked_by_default(window: MainWindow, tmp_path: Path) -> None:
    """It decodes a video frame per label; that is a choice, not a default."""
    from tests.test_fix_tracker import _register_pose_source

    pose = _pose_file(tmp_path)
    _register_pose_source(window, str(pose), [0.0, 0.1, 0.2, 0.3], rate=10.0)
    window.video_grid.point_moved.emit(
        PointMove(key=PointKey(str(pose), "nose", 1), before=None, after=(99.0, 88.0))
    )

    items = changes_export_controller.available_exports(window)

    assert items[0].selected is True
    assert items[1].selected is False


def test_a_retraining_job_carries_the_whole_pose(window: MainWindow, tmp_path: Path) -> None:
    """Every body part on the frame, with the correction substituted in."""
    pose = _pose_file(tmp_path)
    _register_export_pose(window, str(pose), [0.0, 0.1, 0.2, 0.3], 10.0, tmp_path / "cache")
    window.video_grid.point_moved.emit(
        PointMove(key=PointKey(str(pose), "nose", 1), before=None, after=(99.0, 88.0))
    )

    from avialsync.ui.controllers import corrections_controller

    bodyparts, frames = corrections_controller.labeled_frames(window, str(pose))

    assert bodyparts == ["nose"], "the stand-in source declares one body part"
    assert len(frames) == 1
    assert frames[0].frame == 1
    assert frames[0].positions["nose"] == (99.0, 88.0)

    from avialsync.engine.changes_export_worker import build_labeled_frames

    item = next(
        item
        for item in changes_export_controller.available_exports(window)
        if item.kind == RETRAINING_SET
    )
    job = changes_export_controller._retraining_job_for(window, item)
    assert isinstance(job, RetrainingJob)
    assert job.snapshot is not None
    assert job.frames == []
    assert build_labeled_frames(job.bodyparts, job.snapshot) == frames


def test_corrected_pose_frame_mapping_is_built_from_pinned_clock_on_worker(
    window: MainWindow, tmp_path: Path
) -> None:
    from avialsync.engine.changes_export_worker import build_corrected_pose_inputs

    pose = _pose_file(tmp_path)
    _register_export_pose(window, str(pose), [10.0, 10.1, 10.2], 10.0, tmp_path / "cache")
    window.point_edits.set(PointKey(str(pose), "nose", 1), (99.0, 88.0))
    item = next(
        item
        for item in changes_export_controller.available_exports(window)
        if item.kind == CORRECTED_POSE
    )

    job = changes_export_controller._job_for(window, item)

    assert isinstance(job, CorrectedPoseJob)
    assert job.corrections == {}
    assert job.snapshot is not None
    corrections, _routes = build_corrected_pose_inputs(job.snapshot)
    assert corrections == {101: {"nose": (99.0, 88.0)}}


def test_corrections_are_grouped_by_the_frame_they_sit_on(
    window: MainWindow, tmp_path: Path
) -> None:
    """The shape the corrected-copy writer streams against."""
    from avialsync.ui.controllers import corrections_controller
    from tests.test_fix_tracker import _register_pose_source

    pose = _pose_file(tmp_path)
    _register_pose_source(window, str(pose), [10.0, 10.1, 10.2, 10.3], rate=10.0)
    window.video_grid.point_moved.emit(
        PointMove(key=PointKey(str(pose), "nose", 1), before=None, after=(99.0, 88.0))
    )

    grouped = corrections_controller.corrections_by_frame(window, str(pose))

    assert grouped == {101: {"nose": (99.0, 88.0)}}, "keyed by video frame, not sample index"


# ── the dialog ───────────────────────────────────────────────────────


def _dialog(qtbot, tmp_path: Path):
    from avialsync.ui.export_dialog import ExportChangesDialog, ExportItem

    items = [
        ExportItem(
            kind=ANNOTATIONS,
            title="Annotations",
            detail="2 flags",
            target=tmp_path / "annotations.csv",
        ),
        ExportItem(
            kind=RETRAINING_SET,
            title="Retraining set",
            detail="3 frames",
            target=tmp_path / "training_export",
            selected=False,
        ),
    ]
    dialog = ExportChangesDialog(items)
    qtbot.addWidget(dialog)
    return dialog


def test_only_ticked_artifacts_are_written(qtbot, tmp_path: Path) -> None:
    """The retraining set is offered unticked; leaving it so must mean no."""
    dialog = _dialog(qtbot, tmp_path)

    chosen = dialog.selected_items()

    assert [item.kind for item in chosen] == [ANNOTATIONS]


def test_ticking_one_adds_it(qtbot, tmp_path: Path) -> None:
    from PySide6.QtCore import Qt

    dialog = _dialog(qtbot, tmp_path)
    dialog._table.item(1, 0).setCheckState(Qt.CheckState.Checked)
    dialog._table.cellWidget(1, 3).setText("my_scorer")

    assert [item.kind for item in dialog.selected_items()] == [ANNOTATIONS, RETRAINING_SET]
    assert dialog.selected_items()[1].scorer == "my_scorer"


def test_a_multi_animal_source_offers_only_deeplabcut(qtbot, tmp_path: Path) -> None:
    from avialsync.ui.export_dialog import ExportChangesDialog, ExportItem

    item = ExportItem(
        kind=RETRAINING_SET,
        title="Retraining set",
        detail="3 frames",
        target=tmp_path / "training_export",
        multi_animal=True,
    )
    dialog = ExportChangesDialog([item])
    qtbot.addWidget(dialog)

    profile = dialog._table.cellWidget(0, 2)
    assert [profile.itemData(i) for i in range(profile.count())] == ["dlc"]


def test_training_scorer_is_required_before_export(qtbot, tmp_path: Path) -> None:
    from PySide6.QtCore import Qt

    dialog = _dialog(qtbot, tmp_path)
    dialog._table.item(1, 0).setCheckState(Qt.CheckState.Checked)
    assert not dialog._export_button.isEnabled()
    dialog._table.cellWidget(1, 3).setText("Alice")
    assert dialog._export_button.isEnabled()
    dialog._table.cellWidget(1, 3).setText("bad/name")
    assert not dialog._export_button.isEnabled()


def test_an_edited_destination_is_the_one_used(qtbot, tmp_path: Path) -> None:
    """ "Beside the data" is a default, not a rule."""
    dialog = _dialog(qtbot, tmp_path)
    dialog._table.item(0, 1).setText(str(tmp_path / "elsewhere" / "flags.csv"))

    assert dialog.selected_items()[0].target == tmp_path / "elsewhere" / "flags.csv"


def test_an_emptied_destination_writes_nothing(qtbot, tmp_path: Path) -> None:
    """A blank path is not a request to write to the working directory."""
    dialog = _dialog(qtbot, tmp_path)
    dialog._table.item(0, 1).setText("   ")

    assert dialog.selected_items() == []


def test_the_dialog_is_shaped_like_the_others(qtbot, tmp_path: Path) -> None:
    """Relink and Review Import Candidates set the house style; this follows it.

    A dialog that invents its own layout reads as a different application's,
    which is what a hand-rolled grid of check boxes and line edits looked like
    beside them.
    """
    from PySide6.QtWidgets import QDialogButtonBox, QTableWidget

    dialog = _dialog(qtbot, tmp_path)

    assert dialog.findChild(QTableWidget) is not None
    assert dialog.findChild(QDialogButtonBox) is not None
    assert dialog._table.verticalHeader().isHidden()
    assert dialog.minimumWidth() >= 600
