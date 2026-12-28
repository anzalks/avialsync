"""Inspector controls and job runner for Phase B optical kinematics and interactions."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

from PySide6.QtCore import QThread, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QDoubleSpinBox,
    QFormLayout,
    QLabel,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from avialsync.core.rois import rasterize_roi
from avialsync.core.timeline import TimeMap
from avialsync.engine.optical_prop_worker import (
    OperantDetectionTask,
    OpticalPropJobResult,
    OpticalPropTask,
    OpticalPropWorker,
    PropInteractionTask,
)
from avialsync.ui import prop_context
from avialsync.ui.controllers import import_controller, rig_paths
from avialsync.ui.i18n import tr
from avialsync.ui.job_manager import on_ui_thread
from avialsync.ui.optical_prop_preview import (
    apply_proposed_markers_batch,
    bound_task_to_preview_window,
    build_optical_prop_task,
    collect_pose_trajectories,
    format_preview_outcome,
    optical_proposal_for,
    video_shape_hw,
)

if TYPE_CHECKING:
    from avialsync.ui.main_window import MainWindow

__all__ = ["OpticalPropController", "OpticalPropControls"]


class OpticalPropControls(QWidget):
    """Compact Props controls for encoder-free optical tracking, TTLs, and interactions."""

    run_requested = Signal()
    preview_requested = Signal()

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
        self._build_parameter_spins(form)
        root.addLayout(form)
        self._build_buttons(root)

        self.status_label = QLabel("", self)
        self.status_label.setWordWrap(True)
        root.addWidget(self.status_label)
        self.tool_combo.currentIndexChanged.connect(self._sync_visibility)
        self._sync_visibility()

    def _build_parameter_spins(self, form: QFormLayout) -> None:
        self.min_pulse_spin = QSpinBox(self)
        self.min_pulse_spin.setRange(1, 120)
        self.min_pulse_spin.setValue(2)
        self.min_pulse_spin.setSuffix(tr(" frames"))
        self.min_pulse_spin.setAccessibleName(tr("Minimum pulse debounce frames"))
        self.min_pulse_spin.setAccessibleDescription(
            tr("Minimum consecutive frames required to confirm an operant LED or beam pulse.")
        )
        form.addRow(tr("Debounce"), self.min_pulse_spin)

        self.frame_step_spin = QSpinBox(self)
        self.frame_step_spin.setRange(1, 30)
        self.frame_step_spin.setValue(1)
        self.frame_step_spin.setSuffix(tr("× stride"))
        self.frame_step_spin.setAccessibleName(tr("Video frame sampling stride"))
        self.frame_step_spin.setAccessibleDescription(
            tr("Analyze every Nth video frame (1 analyzes every frame).")
        )
        form.addRow(tr("Stride"), self.frame_step_spin)

        self.slip_threshold_spin = QDoubleSpinBox(self)
        self.slip_threshold_spin.setRange(0.1, 500.0)
        self.slip_threshold_spin.setDecimals(1)
        self.slip_threshold_spin.setValue(5.0)
        self.slip_threshold_spin.setAccessibleName(tr("Slip or contact distance threshold"))
        self.slip_threshold_spin.setAccessibleDescription(
            tr("Distance drop threshold in prop/calibration units for slip and contact bouts.")
        )
        form.addRow(tr("Threshold"), self.slip_threshold_spin)

    def _build_buttons(self, root: QVBoxLayout) -> None:
        self.preview_button = QPushButton(tr("Preview (5 s)"), self)
        self.preview_button.setAccessibleName(self.preview_button.text())
        self.preview_button.setAccessibleDescription(
            tr("Run a quick 5-second preview around the playhead without writing CSV files.")
        )
        self.preview_button.clicked.connect(self.preview_requested)
        self.run_button = QPushButton(tr("Run Background Tool"), self)
        self.run_button.setAccessibleName(self.run_button.text())
        self.run_button.setAccessibleDescription(
            tr("Run the selected optical or interaction analysis as a background job.")
        )
        self.run_button.clicked.connect(self.run_requested)
        root.addWidget(self.preview_button)
        root.addWidget(self.run_button)

    def _sync_visibility(self) -> None:
        tool = str(self.tool_combo.currentData() or "optical_prop")
        is_video = tool in ("optical_prop", "operant_ttl")
        self._form.setRowVisible(self.camera_combo, is_video)
        self._form.setRowVisible(self.detector_combo, tool == "operant_ttl")
        self._form.setRowVisible(self.min_pulse_spin, tool == "operant_ttl")
        self._form.setRowVisible(self.frame_step_spin, is_video)
        self._form.setRowVisible(self.slip_threshold_spin, tool == "animal_interaction")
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

    def preview_from_controls(
        self, controls: OpticalPropControls, prop_name: str
    ) -> QThread | None:
        """Run a 5-second dry-run preview around the playhead via ``_run_job``."""
        tool = str(controls.tool_combo.currentData() or "optical_prop")
        cam_path = str(controls.camera_combo.currentData() or "")
        task: OpticalPropTask | None = None
        if tool == "optical_prop":
            prop = self.window.props_app.store.get(prop_name)
            if prop is None or not cam_path:
                self._notify_status(
                    controls, tr("Select a saved wheel, belt, or ball and a camera.")
                )
                return None
            task = self._build_optical_prop_task(prop, cam_path, controls)
        elif tool == "operant_ttl":
            det_data = controls.detector_combo.currentData() or ("led_or_beam", "luminance")
            task = self._build_operant_task(cam_path, str(det_data[0]), str(det_data[1]), controls)
        else:
            task = self._build_interaction_task(prop_name, controls)
        if task is None:
            return None
        bounded = bound_task_to_preview_window(self.window, task, cam_path, duration_s=5.0)
        return self.launch_task(
            bounded,
            label=tr("Previewing optical tool (5 s)"),
            controls=controls,
            preview_only=True,
        )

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
        stride = int(controls.frame_step_spin.value()) if controls is not None else 1
        task, err = build_optical_prop_task(self.window, prop, camera_path, stride)
        if task is None and err:
            self._notify_status(controls, err)
        return task

    def _build_operant_task(
        self,
        camera_path: str,
        detector: str,
        mode: str,
        controls: OpticalPropControls | None,
    ) -> OperantDetectionTask | None:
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
        mask = rasterize_roi(roi_obj, video_shape_hw(self.window, camera_path))
        media = Path(self.window.video_grid.media_path_for(camera_path))
        tmap = self.window.video_grid.time_map_for(camera_path) or TimeMap()
        slug = (
            "".join(ch if ch.isalnum() else "_" for ch in roi_obj.label.lower()).strip("_")
            or "operant"
        )
        debounce = int(controls.min_pulse_spin.value()) if controls is not None else 2
        stride = int(controls.frame_step_spin.value()) if controls is not None else 1
        return OperantDetectionTask(
            roi_mask=mask,
            detector=detector,
            mode=mode,
            min_pulse_frames=debounce,
            channel_prefix=slug,
            camera_id=camera_path,
            video_path=media,
            time_map=tmap,
            step=stride,
            output_csv=media.parent / f"{media.stem}_{slug}_operant_ttl.csv",
        )

    def start_operant_detection(
        self,
        camera_path: str,
        *,
        detector: str = "led_or_beam",
        mode: str = "luminance",
        controls: OpticalPropControls | None = None,
    ) -> QThread | None:
        """Detect visual operant LED/beam/lickspout events inside an ROI on *camera_path*."""
        task = self._build_operant_task(camera_path, detector, mode, controls)
        if task is None:
            return None
        media = Path(self.window.video_grid.media_path_for(camera_path))
        return self.launch_task(
            task,
            label=tr("Detecting operant events on {camera}").format(camera=media.name),
            controls=controls,
        )

    def _build_interaction_task(
        self,
        prop_name: str,
        controls: OpticalPropControls | None,
    ) -> PropInteractionTask | None:
        prop = self.window.props_app.store.get(prop_name)
        if prop is None:
            self._notify_status(controls, tr("Select a saved physical prop first."))
            return None
        sampled = collect_pose_trajectories(self.window)
        if sampled is None:
            self._notify_status(controls, tr("Import a 3D or 2D pose tracking source first."))
            return None
        times_s, bodyparts, cam_path, src_paths = sampled
        cam_model = prop_context.camera_for(prop, cam_path, self.window) if cam_path else None
        out_dir = rig_paths.pose3d_dir(self.window.rig_paths) or (
            src_paths[0].parent if src_paths else Path.cwd()
        )
        thresh = float(controls.slip_threshold_spin.value()) if controls is not None else 5.0
        return PropInteractionTask(
            prop=prop,
            times_s=times_s,
            bodyparts=bodyparts,
            camera_model=cam_model,
            slip_drop_threshold=thresh,
            output_csv=out_dir / f"{prop.name}_interactions.csv",
            provenance_sources=src_paths,
        )

    def start_animal_interactions(
        self,
        prop_name: str,
        *,
        controls: OpticalPropControls | None = None,
    ) -> QThread | None:
        """Compute animal-to-prop distances, gaze, zones, and foot-slips from loaded pose."""
        task = self._build_interaction_task(prop_name, controls)
        if task is None:
            return None
        return self.launch_task(
            task,
            label=tr("Computing animal interactions with {name}").format(name=prop_name),
            controls=controls,
        )

    def launch_task(
        self,
        task: OpticalPropTask,
        *,
        label: str,
        controls: OpticalPropControls | None = None,
        preview_only: bool = False,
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
                if preview_only:
                    self._notify_status(controls, format_preview_outcome(outcome))
                else:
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
        proposal = optical_proposal_for(outcome)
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
        apply_proposed_markers_batch(self.window, markers)

    def _notify_status(self, controls: OpticalPropControls | None, message: str) -> None:
        self.window.transport.set_status(message, "info")
        if controls is not None:
            controls.set_status(message)
