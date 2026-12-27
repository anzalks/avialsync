"""The one channel the user's own work leaves by.

Snapshot, trimmed clip, and data slice render a *range of the recording*.  This
renders *what a person did to it*: their flagged frames and labelled ranges,
their corrected pose data, and a retraining set built from the frames they
corrected.  Those three are chosen together and reported together, because they
are one body of work and the user wants one answer about where it went.

Nothing is offered for a source with nothing to export, so what the dialog shows
is exactly what there is to save.  Every destination defaults beside the data it
came from and every one is editable.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import QThread
from PySide6.QtWidgets import QDialog

from avialsync.core import pose_export
from avialsync.core.sidecar_names import on_disk
from avialsync.ui.annotations import marker_rows
from avialsync.ui.controllers import corrections_controller, identity_controller
from avialsync.ui.export_dialog import (
    ANNOTATIONS,
    CORRECTED_POSE,
    PHYSICAL_MAPPED_POSE,
    PROP_TRACKING_2D,
    PROP_TRACKING_3D,
    REPROJECTED_POSE,
    RETRAINING_SET,
    ExportChangesDialog,
    ExportItem,
)
from avialsync.ui.i18n import tr
from avialsync.ui.job_manager import on_ui_thread
from avialsync.ui.physical_pose_export_ui import (
    can_map_physical_pose,
    open_physical_pose_dialog_modal,
    physical_pose_export_items,
    physical_pose_job_for,
)
from avialsync.ui.prop_tracking_dialog import open_prop_tracking_dialog
from avialsync.ui.prop_tracking_export import (
    can_pick_prop_features,
    prop_export_items,
    prop_job_for,
)
from avialsync.ui.reprojected_pose_export import (
    can_pick_reprojection_markers,
    ensure_reprojection_ready,
    reprojected_export_items,
    reprojected_job_for,
)
from avialsync.ui.reprojection_markers_dialog import open_reprojection_markers_dialog

if TYPE_CHECKING:
    from avialsync.engine.display_pipeline import DisplayLevels
    from avialsync.ui.main_window import MainWindow

logger = logging.getLogger(__name__)


def available_exports(window: MainWindow) -> list[ExportItem]:
    """List every artifact this session's own work could be written as.

    Only what has content: a recording nobody corrected produces no rows, so
    what the dialog shows is exactly what there is to save.
    """
    items: list[ExportItem] = []
    if window.annotation_store.markers:
        items.append(
            ExportItem(
                kind=ANNOTATIONS,
                title=tr("Annotations"),
                detail=tr("{n} flag(s) and range(s), one row per camera.").format(
                    n=len(window.annotation_store.markers)
                ),
                target=_annotation_target(window),
            )
        )

    pose_sources = window.point_edits.source_ids() | window.identity_swaps.source_ids()
    for source_id in sorted(pose_sources):
        source = Path(source_id)
        count = window.point_edits.count_for(source_id)
        swaps = window.identity_swaps.count_for(source_id)
        items.append(
            ExportItem(
                kind=CORRECTED_POSE,
                title=tr("Edited pose data — {source}").format(source=source.name),
                detail=tr(
                    "A copy of the pose file with {corrections} correction(s) and "
                    "{swaps} identity swap(s) applied, for analysis. "
                    "The scorer is marked so it never reads as model output."
                ).format(corrections=count, swaps=swaps),
                target=pose_export.corrected_copy_path(source),
                source_id=source_id,
            )
        )
        if count:
            retrain = _retraining_export_item(window, source_id, source)
            if retrain is not None:
                items.append(retrain)
    manual = bool(items)
    items.extend(reprojected_export_items(window, has_manual_changes=manual))
    items.extend(prop_export_items(window, has_manual_changes=manual))
    items.extend(physical_pose_export_items(window, has_manual_changes=manual))
    return items


def _retraining_export_item(window: MainWindow, source_id: str, source: Path) -> ExportItem | None:
    video = corrections_controller.video_for(window, source_id)
    if not video:
        return None
    video_path = on_disk(video)
    source_disk = on_disk(source)
    schema = identity_controller.schema_for(window, source_id)
    return ExportItem(
        kind=RETRAINING_SET,
        title=tr("Retraining set — {source}").format(source=source.name),
        detail=tr(
            "The {n} corrected frame(s) as labeled data, with their images, "
            "ready to merge into a training set."
        ).format(n=len(_corrected_indices(window, source_id))),
        target=video_path.parent / f"{video_path.stem}_{source_disk.stem}_training_export",
        source_id=source_id,
        video=video,
        selected=False,
        multi_animal=bool(schema and schema.multi_animal),
    )


def _corrected_indices(window: MainWindow, source_id: str) -> set[int]:
    return {index for index, _point, _x, _y, _shown in window.point_edits.for_source(source_id)}


def _annotation_target(window: MainWindow) -> Path:
    """Default the annotation CSV beside the session, or beside the first camera."""
    session = window.session_runtime.path
    if session:
        return Path(session).with_suffix(".annotations.csv")
    videos = window.video_grid.pane_paths()
    if videos:
        return on_disk(videos[0]).with_name("annotations.csv")
    # Home, not a bare name: a relative path in the field would be written
    # wherever the process happens to have been started from, which is not
    # somewhere the user can predict or find it again.
    return Path.home() / "annotations.csv"


def _has_manual_changes(window: MainWindow) -> bool:
    return (
        bool(window.annotation_store.markers)
        or len(window.point_edits) > 0
        or bool(window.identity_swaps.source_ids())
    )


def export_changes(window: MainWindow) -> None:
    """Write the session's annotations, corrected tracking, or 3D reprojections."""
    if ensure_reprojection_ready(
        window,
        has_manual_changes=_has_manual_changes(window),
        proceed=lambda: _present_export_dialog(window),
    ):
        return
    _present_export_dialog(window)


def _present_export_dialog(window: MainWindow) -> None:
    items = available_exports(window)
    if not items:
        window.notifications.show_warning(
            tr(
                "There is nothing to export yet — flag a frame, correct a point, "
                "accept an identity swap, or load calibrated 3D tracking first."
            )
        )
        return

    def _pick_reprojection(dlg: ExportChangesDialog) -> list[ExportItem] | None:
        if open_reprojection_markers_dialog(window, parent=dlg):
            return available_exports(window)
        return None

    def _pick_props(dlg: ExportChangesDialog) -> list[ExportItem] | None:
        if open_prop_tracking_dialog(window, parent=dlg):
            return available_exports(window)
        return None

    def _pick_physical(dlg: ExportChangesDialog) -> list[ExportItem] | None:
        if open_physical_pose_dialog_modal(window, parent=dlg):
            return available_exports(window)
        return None

    picker = _pick_reprojection if can_pick_reprojection_markers(window) else None
    prop_picker = _pick_props if can_pick_prop_features(window) else None
    phys_picker = _pick_physical if can_map_physical_pose(window) else None
    dialog = ExportChangesDialog(
        items,
        window,
        on_pick_reprojection=picker,
        on_pick_prop_features=prop_picker,
        on_map_physical_pose=phys_picker,
    )
    if dialog.exec() != QDialog.DialogCode.Accepted:
        return
    chosen = dialog.selected_items()
    if chosen:
        _start_changes_export(window, chosen)


def _start_changes_export(window: MainWindow, chosen: list[ExportItem]) -> None:
    jobs = [job for job in (_job_for(window, item) for item in chosen) if job is not None]
    if not jobs:
        window.notifications.show_warning(tr("Nothing was written: no artifact had any content."))
        return

    from avialsync.engine.changes_export_worker import ChangesExportWorker

    worker = ChangesExportWorker(jobs)

    def on_finished(results: list) -> None:
        from avialsync.ui.controllers.artifact_write_controller import show_exported

        show_exported(
            window,
            tr("Exported: {summary}").format(summary="; ".join(str(line) for line in results)),
            chosen[0].target,
        )

    def on_error(message: str) -> None:
        window.notifications.show_error(tr("The export did not finish"), details=message)

    def _wire(thread: QThread) -> None:
        worker.finished.connect(on_ui_thread(on_finished, window))
        worker.error.connect(on_ui_thread(on_error, window))
        worker.finished.connect(thread.quit)
        worker.error.connect(thread.quit)

    window._run_job(worker, label="Exporting changes", configure=_wire)


def _job_for(window: MainWindow, item: ExportItem) -> object | None:
    """Turn a chosen artifact into a job carrying only plain data.

    Everything the worker needs is resolved here, on the UI thread, so no
    reader, widget, or store is touched from the worker.
    """
    from avialsync.engine.changes_export_worker import (
        CorrectedPoseJob,
        CorrectedPoseSnapshot,
    )

    if item.kind == ANNOTATIONS:
        return _annotation_job(window, item)

    if item.kind == CORRECTED_POSE:
        from avialsync.engine.export_worker import ReaderReference

        program = identity_controller.routes_for(window, item.source_id)
        if not program:
            return None
        overlay = corrections_controller.pose_entry(window, item.source_id)
        points = corrections_controller.points_for(window, item.source_id)
        axis = ReaderReference.from_reader(next(iter(points.values()))[0]) if points else None
        return CorrectedPoseJob(
            source=Path(item.source_id),
            target=item.target,
            corrections={},
            routes=(),
            swaps=window.identity_swaps.count_for(item.source_id),
            snapshot=CorrectedPoseSnapshot(program, axis, float(overlay.get("frame_rate", 0.0))),
        )

    if item.kind == RETRAINING_SET:
        return _retraining_job_for(window, item)
    if item.kind == REPROJECTED_POSE:
        return reprojected_job_for(window, item)
    if item.kind in (PROP_TRACKING_3D, PROP_TRACKING_2D):
        return prop_job_for(window, item)
    if item.kind == PHYSICAL_MAPPED_POSE:
        return physical_pose_job_for(window, item)
    return None


def _retraining_job_for(window: MainWindow, item: ExportItem) -> object | None:
    """Capture references and edits; assemble pose labels on the worker."""
    from avialsync.engine.changes_export_worker import RetrainingJob, RetrainingSnapshot
    from avialsync.engine.export_worker import ReaderReference
    from avialsync.engine.segmented_media import is_segmented

    points = corrections_controller.points_for(window, item.source_id)
    edits = window.point_edits.for_source(item.source_id)
    if not points or not edits:
        return None
    bodyparts = sorted(points)
    axes = {
        part: (ReaderReference.from_reader(pair[0]), ReaderReference.from_reader(pair[1]))
        for part, pair in points.items()
    }
    overlay = corrections_controller.pose_entry(window, item.source_id)
    snapshot = RetrainingSnapshot(
        axes=axes,
        indices=tuple(sorted({index for index, _point, _x, _y, _shown in edits})),
        overrides={(point, index): (x, y) for index, point, x, y, _shown in edits},
        routes=identity_controller.displayed_routes_for(window, item.source_id),
        frame_rate=float(overlay.get("frame_rate", 0.0)),
    )
    schema = identity_controller.schema_for(window, item.source_id)
    point_labels = (
        {point.name: (point.individual, point.bodypart) for point in schema.points}
        if schema is not None and schema.multi_animal
        else None
    )
    levels = _levels_for_video(window, item.video)
    raw_media = window.video_grid.media_path_for(item.video)
    media_override = (
        Path(raw_media)
        if raw_media and (is_segmented(raw_media) or not Path(item.video).is_file())
        else None
    )
    return RetrainingJob(
        target=item.target,
        # The source, never its proxy; joined manifests (.segments.json) use media_path.
        video=Path(item.video),
        video_stem=Path(item.video).stem,
        scorer=item.scorer,
        bodyparts=bodyparts,
        frames=[],
        profile=item.profile,
        point_labels=point_labels,
        display_levels=levels,
        snapshot=snapshot,
        media_path=media_override,
    )


def _levels_for_video(window: MainWindow, video: str) -> DisplayLevels:
    from avialsync.engine.display_pipeline import DisplayLevels

    for path, pane in zip(window.video_grid.pane_paths(), window.video_grid.panes, strict=False):
        if path == video:
            return pane.display_levels()
    return DisplayLevels()


def _annotation_job(window: MainWindow, item: ExportItem) -> object | None:
    """Capture annotation rows and source identity before starting the worker."""
    from avialsync.engine.changes_export_worker import AnnotationJob
    from avialsync.ui.controllers.artifact_write_controller import loaded_sources

    rows = marker_rows(window.annotation_store.markers)
    if not rows:
        return None
    return AnnotationJob(
        target=item.target,
        rows=rows,
        sources=loaded_sources(window),
        session=window.session_runtime.path,
    )
