"""Inspector controls and job runner for Phase B optical kinematics and interactions."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np
from PySide6.QtCore import QThread, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QFormLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from avialsync.core.analyzer_api import PropMotionProposal
from avialsync.core.optical_prop_kinematics import (
    OpticalBallResult,
    OpticalBeltResult,
    OpticalWheelResult,
)
from avialsync.core.physical_props import BallProp, BeltProp
from avialsync.core.rois import rasterize_roi
from avialsync.core.timeline import TimeMap
from avialsync.core.wheel import Wheel
from avialsync.engine.optical_prop_worker import (
    OperantDetectionTask,
    OpticalBallTask,
    OpticalBeltTask,
    OpticalPropJobResult,
    OpticalPropTask,
    OpticalPropWorker,
    OpticalWheelTask,
    PropInteractionTask,
)
from avialsync.ui import prop_context
from avialsync.ui.controllers import import_controller, rig_paths
from avialsync.ui.i18n import tr
from avialsync.ui.job_manager import on_ui_thread

if TYPE_CHECKING:
    from avialsync.ui.main_window import MainWindow

__all__ = ["OpticalPropController", "OpticalPropControls"]


class OpticalPropControls(QWidget):
    """Compact Props controls for encoder-free optical tracking, TTLs, and interactions."""

    run_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setAccessibleName(tr("Optical and interaction tools"))
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 4, 0, 0)
        root.addWidget(QLabel(tr("Optical & Interaction Tools"), self))

        self._form = form = QFormLayout()
        form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)

        self.tool_combo = QComboBox(self)
        self.tool_combo.addItem(tr("Optical prop motion (video)"), "optical_prop")
        self.tool_combo.addItem(tr("Operant ROI → synthetic TTL"), "operant_ttl")
        self.tool_combo.addItem(tr("Animal–prop distances & slips"), "animal_interaction")
        self.tool_combo.setAccessibleName(tr("Optical or interaction tool"))
        self.tool_combo.setAccessibleDescription(
            tr(
                "Choose encoder-free optical prop tracking, operant TTL detection, "
                "or pose interactions."
            )
        )
        form.addRow(tr("Tool"), self.tool_combo)

        self.camera_combo = QComboBox(self)
        self.camera_combo.setAccessibleName(tr("Optical analysis camera"))
        self.camera_combo.setAccessibleDescription(
            tr("Camera video streamed for optical prop tracking or operant ROI detection.")
        )
        form.addRow(tr("Camera"), self.camera_combo)

        self.detector_combo = QComboBox(self)
        self.detector_combo.addItem(tr("Luminance LED / beam break"), ("led_or_beam", "luminance"))
        self.detector_combo.addItem(tr("Red LED chrominance"), ("led_or_beam", "red_chroma"))
        self.detector_combo.addItem(tr("Green LED chrominance"), ("led_or_beam", "green_chroma"))
        self.detector_combo.addItem(tr("Blue LED chrominance"), ("led_or_beam", "blue_chroma"))
        self.detector_combo.addItem(tr("Lickspout bouts (4–14 Hz)"), ("lickspout", "luminance"))
        self.detector_combo.setAccessibleName(tr("Operant ROI detector mode"))
        self.detector_combo.setAccessibleDescription(
            tr("Choose Schmitt-trigger LED/beam detection or rhythmic lickspout bout extraction.")
        )
        form.addRow(tr("Detector"), self.detector_combo)
        root.addLayout(form)

        self.run_button = QPushButton(tr("Run Background Tool"), self)
        self.run_button.setAccessibleName(self.run_button.text())
        self.run_button.setAccessibleDescription(
            tr("Run the selected optical or interaction analysis as a background job.")
        )
        self.run_button.clicked.connect(self.run_requested)
        root.addWidget(self.run_button)

        self.status_label = QLabel("", self)
        self.status_label.setWordWrap(True)
        root.addWidget(self.status_label)
        self.tool_combo.currentIndexChanged.connect(self._sync_visibility)
        self._sync_visibility()

    def _sync_visibility(self) -> None:
        tool = str(self.tool_combo.currentData() or "optical_prop")
        self._form.setRowVisible(self.camera_combo, tool in ("optical_prop", "operant_ttl"))
        self._form.setRowVisible(self.detector_combo, tool == "operant_ttl")
        self.status_label.setVisible(bool(self.status_label.text()))

    def set_cameras(self, camera_paths: list[str]) -> None:
        prev = str(self.camera_combo.currentData() or "")
        self.camera_combo.blockSignals(True)
        self.camera_combo.clear()
        for path in camera_paths:
            self.camera_combo.addItem(Path(path).name, path)
        idx = self.camera_combo.findData(prev)
        if idx >= 0:
            self.camera_combo.setCurrentIndex(idx)
        self.camera_combo.blockSignals(False)

    def set_status(self, message: str) -> None:
        self.status_label.setText(message)
        self.status_label.setVisible(bool(message))


class OpticalPropController:
    """Build and execute :class:`OpticalPropWorker` tasks via ``MainWindow._run_job``."""

    def __init__(self, window: MainWindow) -> None:
        self.window = window

    def run_from_controls(self, controls: OpticalPropControls, prop_name: str) -> QThread | None:
        """Dispatch the currently selected tool in *controls*."""
        tool = str(controls.tool_combo.currentData() or "optical_prop")
        cam_path = str(controls.camera_combo.currentData() or "")
        if tool == "optical_prop":
            return self.start_optical_prop(prop_name, cam_path, controls=controls)
        if tool == "operant_ttl":
            det_data = controls.detector_combo.currentData() or ("led_or_beam", "luminance")
            return self.start_operant_detection(
                cam_path, detector=str(det_data[0]), mode=str(det_data[1]), controls=controls
            )
        return self.start_animal_interactions(prop_name, controls=controls)

    def start_optical_prop(
        self,
        prop_name: str,
        camera_path: str,
        *,
        controls: OpticalPropControls | None = None,
    ) -> QThread | None:
        """Launch encoder-free optical tracking for a saved Wheel, BeltProp, or BallProp."""
        prop = self.window.props_app.store.get(prop_name)
        if prop is None or not camera_path:
            self._notify_status(controls, tr("Select a saved wheel, belt, or ball and a camera."))
            return None
        task = self._build_optical_prop_task(prop, camera_path, controls)
        if task is None:
            return None
        return self.launch_task(
            task,
            label=tr("Optical tracking for {name}").format(name=prop.name),
            controls=controls,
        )

    def _build_optical_prop_task(
        self,
        prop: Any,
        camera_path: str,
        controls: OpticalPropControls | None,
    ) -> OpticalPropTask | None:
        media = Path(self.window.video_grid.media_path_for(camera_path))
        cam_name = rig_paths.camera_name(camera_path)
        tmap = self.window.video_grid.time_map_for(camera_path) or TimeMap()
        model = prop_context.camera_for(prop, camera_path, self.window)
        out_dir = rig_paths.pose3d_dir(self.window.rig_paths) or media.parent
        if isinstance(prop, Wheel):
            if model is None:
                self._notify_status(
                    controls, tr("Optical wheel tracking needs a calibrated camera.")
                )
                return None
            return OpticalWheelTask(
                prop,
                cam_name,
                model,
                media,
                time_map=tmap,
                output_csv=out_dir / f"{prop.name}_optical_wheel.csv",
            )
        if isinstance(prop, BeltProp):
            return OpticalBeltTask(
                prop,
                cam_name,
                model,
                media,
                time_map=tmap,
                output_csv=out_dir / f"{prop.name}_optical_belt.csv",
            )
        if isinstance(prop, BallProp):
            if model is None:
                self._notify_status(
                    controls, tr("Optical ball tracking needs a calibrated camera.")
                )
                return None
            return OpticalBallTask(
                prop,
                model,
                cam_name,
                media,
                time_map=tmap,
                output_csv=out_dir / f"{prop.name}_optical_ball.csv",
            )
        self._notify_status(controls, tr("Optical kinematics apply to wheel, belt, or ball props."))
        return None

    def start_operant_detection(
        self,
        camera_path: str,
        *,
        detector: str = "led_or_beam",
        mode: str = "luminance",
        controls: OpticalPropControls | None = None,
    ) -> QThread | None:
        """Detect visual operant LED/beam/lickspout events inside an ROI on *camera_path*."""
        if not camera_path:
            self._notify_status(controls, tr("Open a camera video first."))
            return None
        rois = self.window.roi_store.for_camera(camera_path)
        operant_rois = [r for r in rois if getattr(r, "role", "") == "operant"] or [
            r for r in rois if getattr(r, "role", "") != "exclusion"
        ]
        if not operant_rois:
            self._notify_status(
                controls,
                tr(
                    "Add an Operant or Arena ROI on this camera in "
                    "Edit → Arena ROIs & Masks… first."
                ),
            )
            return None
        roi_obj = operant_rois[0]
        mask = rasterize_roi(roi_obj, self._video_shape_hw(camera_path))
        media = Path(self.window.video_grid.media_path_for(camera_path))
        tmap = self.window.video_grid.time_map_for(camera_path) or TimeMap()
        slug = (
            "".join(ch if ch.isalnum() else "_" for ch in roi_obj.label.lower()).strip("_")
            or "operant"
        )
        task = OperantDetectionTask(
            roi_mask=mask,
            detector=detector,
            mode=mode,
            channel_prefix=slug,
            camera_id=camera_path,
            video_path=media,
            time_map=tmap,
            output_csv=media.parent / f"{media.stem}_{slug}_operant_ttl.csv",
        )
        return self.launch_task(
            task,
            label=tr("Detecting operant events on {camera}").format(camera=media.name),
            controls=controls,
        )

    def start_animal_interactions(
        self,
        prop_name: str,
        *,
        controls: OpticalPropControls | None = None,
    ) -> QThread | None:
        """Compute animal-to-prop distances, gaze, zones, and foot-slips from loaded pose."""
        prop = self.window.props_app.store.get(prop_name)
        if prop is None:
            self._notify_status(controls, tr("Select a saved physical prop first."))
            return None
        sampled = self._collect_pose_trajectories()
        if sampled is None:
            self._notify_status(controls, tr("Import a 3D or 2D pose tracking source first."))
            return None
        times_s, bodyparts, cam_path, src_paths = sampled
        cam_model = prop_context.camera_for(prop, cam_path, self.window) if cam_path else None
        out_dir = rig_paths.pose3d_dir(self.window.rig_paths) or (
            src_paths[0].parent if src_paths else Path.cwd()
        )
        task = PropInteractionTask(
            prop=prop,
            times_s=times_s,
            bodyparts=bodyparts,
            camera_model=cam_model,
            output_csv=out_dir / f"{prop.name}_interactions.csv",
            provenance_sources=src_paths,
        )
        return self.launch_task(
            task,
            label=tr("Computing animal interactions with {name}").format(name=prop.name),
            controls=controls,
        )

    def launch_task(
        self,
        task: OpticalPropTask,
        *,
        label: str,
        controls: OpticalPropControls | None = None,
    ) -> QThread:
        """Run *task* on :class:`OpticalPropWorker` via ``MainWindow._run_job``."""
        worker = OpticalPropWorker(task)
        self.window.activity_bar.begin(label)
        self.window._active_cancel = worker.cancel
        generation = self.window.session_runtime.generation

        def on_progress(pct: int, msg: str) -> None:
            self.window.activity_bar.set_progress(pct)
            if msg and controls is not None:
                controls.set_status(msg)

        def on_finished(outcome: object) -> None:
            self.window.activity_bar.end()
            self.window._active_cancel = None
            if generation == self.window.session_runtime.generation and isinstance(
                outcome, OpticalPropJobResult
            ):
                self.handle_job_result(outcome, controls=controls)

        def on_error(exc: object) -> None:
            self.window.activity_bar.end()
            self.window._active_cancel = None
            if generation == self.window.session_runtime.generation:
                err = exc if isinstance(exc, BaseException) else RuntimeError(str(exc))
                self.window.report_failure(err, doing=label)

        def wire(thread: QThread) -> None:
            worker.progress.connect(on_ui_thread(on_progress, self.window))
            worker.finished.connect(on_ui_thread(on_finished, self.window))
            worker.error.connect(on_ui_thread(on_error, self.window))
            worker.finished.connect(thread.quit)
            worker.error.connect(thread.quit)

        return self.window._run_job(worker, label=label, configure=wire)

    def handle_job_result(
        self,
        outcome: OpticalPropJobResult,
        *,
        controls: OpticalPropControls | None = None,
    ) -> None:
        """Present Rule 8 prop proposals or auto-import operant/interaction CSVs."""
        proposal = _optical_proposal_for(outcome)
        if proposal is not None:
            self._notify_status(controls, proposal.summary)
            self.window.analyzer_host.review_prop_proposals((proposal,))
            return
        if outcome.csv_path is not None and outcome.csv_path.is_file():
            import_controller.start_data_import(
                self.window, outcome.csv_path, pre_config={"auto_resolved": True}
            )
            if outcome.triggers:
                self.window.analyzer_host.register_csv_triggers(
                    outcome.csv_path, dict(outcome.triggers)
                )
        if outcome.proposed_markers:
            markers = outcome.proposed_markers

            def _add_bouts() -> None:
                self._apply_proposed_markers(markers)

            self.window.notifications.show_success(
                tr("Interaction channels imported ({n} bout/slip proposals available).").format(
                    n=len(markers)
                ),
                action_label=tr("Add Bout Markers"),
                on_action=_add_bouts,
            )
            self._notify_status(
                controls,
                tr("Imported interaction channels and proposed {n} bout markers.").format(
                    n=len(markers)
                ),
            )
        else:
            msg = tr("Imported {file}.").format(
                file=outcome.csv_path.name if outcome.csv_path else outcome.kind
            )
            self.window.notifications.show_success(msg)
            self._notify_status(controls, msg)

    def _apply_proposed_markers(self, markers: tuple[tuple[float, float, str], ...]) -> None:
        for t0, t1, label in markers:
            self.window.annotation_store.add_range(float(t0), float(t1), str(label))

    def _video_shape_hw(self, camera_path: str) -> tuple[int, int]:
        paths = self.window.video_grid.pane_paths()
        if camera_path in paths:
            idx = paths.index(camera_path)
            if idx < len(self.window.video_grid.panes):
                size = self.window.video_grid.panes[idx].video_size
                if size is not None and size[0] > 0 and size[1] > 0:
                    return (int(size[1]), int(size[0]))
        return (480, 640)

    def _collect_pose_trajectories(
        self,
    ) -> tuple[np.ndarray, dict[str, np.ndarray], str, tuple[Path, ...]] | None:
        from avialsync.core.pose import split_channel

        for src_id, readers in self.window._pose_3d_sources.items():
            by_part: dict[str, dict[str, Any]] = {}
            for r in readers:
                sp = split_channel(r.channel_id)
                if sp is not None and sp[1] in ("x", "y", "z"):
                    by_part.setdefault(sp[0], {})[sp[1]] = r
            complete = {p: ax for p, ax in by_part.items() if set(ax) == {"x", "y", "z"}}
            if not complete:
                continue
            first_r = next(iter(complete.values()))["x"]
            raw_t = np.asarray(first_r.mapped_columns()[0], dtype=np.float64)
            times_s = np.asarray([first_r.time_map.to_master(float(t)) for t in raw_t])
            parts = {
                p: np.column_stack(
                    [
                        np.asarray(ax[a].mapped_columns()[1], dtype=np.float64)
                        for a in ("x", "y", "z")
                    ]
                )
                for p, ax in complete.items()
            }
            return times_s, parts, "", (Path(src_id),)

        for cam_path, sources in self.window._overlay_sources.items():
            for src_id, entry in sources.items():
                pts_map = entry.get("points") or {}
                if not pts_map:
                    continue
                rx0, _ry0 = next(iter(pts_map.values()))
                raw_t2 = np.asarray(rx0.mapped_columns()[0], dtype=np.float64)
                times_2d = np.asarray([rx0.time_map.to_master(float(t)) for t in raw_t2])
                parts_2d = {
                    name: np.column_stack(
                        [
                            np.asarray(rx.mapped_columns()[1], dtype=np.float64),
                            np.asarray(ry.mapped_columns()[1], dtype=np.float64),
                        ]
                    )
                    for name, (rx, ry) in pts_map.items()
                }
                return times_2d, parts_2d, cam_path, (Path(src_id),)
        return None

    def _notify_status(self, controls: OpticalPropControls | None, message: str) -> None:
        self.window.transport.set_status(message, "info")
        if controls is not None:
            controls.set_status(message)


def _optical_proposal_for(outcome: OpticalPropJobResult) -> PropMotionProposal | None:
    res = outcome.result
    if isinstance(res, OpticalWheelResult):
        return PropMotionProposal(
            prop_name=outcome.prop_name,
            kind="wheel",
            summary=tr(
                "{obs} spoke alignments, {chk} direction checks extracted from video."
            ).format(obs=len(res.proposed_observations), chk=len(res.proposed_checks)),
            wheel_observations=res.proposed_observations,
            wheel_checks=res.proposed_checks,
            derived_csv_path=outcome.csv_path,
        )
    if isinstance(res, OpticalBeltResult):
        return PropMotionProposal(
            prop_name=outcome.prop_name,
            kind="belt",
            summary=tr("{count} optical belt keyframes extracted from video.").format(
                count=len(res.proposed_frames)
            ),
            belt_visual_frames=res.proposed_frames,
            derived_csv_path=outcome.csv_path,
        )
    if isinstance(res, OpticalBallResult):
        return PropMotionProposal(
            prop_name=outcome.prop_name,
            kind="ball",
            summary=tr("3-DOF optical sphere orientation tracked across {n} frames.").format(
                n=len(res.times_s)
            ),
            derived_csv_path=outcome.csv_path,
        )
    return None
