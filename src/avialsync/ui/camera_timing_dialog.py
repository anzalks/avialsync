"""Dialog for ``Align → Align Camera Frame Timings…``.

Inspects or auto-detects a camera's exposure-timing file off the UI thread,
previews detected frame numbers, dropped exposures, and rate, and installs (or
reverts) an undoable exact frame mapping via :mod:`avialsync.ui.camera_timing_apply`.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import Qt, QThread, Slot
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from avialsync.core.source import source_display_name
from avialsync.loaders.aol_camera_join import joined_timing_summary
from avialsync.loaders.camera_timing import (
    CameraFrameTiming,
    align_frames_to_source,
)
from avialsync.ui.camera_timing_apply import CameraTimingProbeWorker, apply_camera_frame_timing
from avialsync.ui.design_tokens import spacing
from avialsync.ui.i18n import tr
from avialsync.ui.time_format import format_rate

if TYPE_CHECKING:
    from avialsync.ui.main_window import MainWindow

__all__ = ["CameraTimingDialog", "apply_camera_frame_timing", "open_camera_timing_dialog"]


def _describe_control(widget: QWidget, name: str, description: str) -> None:
    widget.setAccessibleName(name)
    widget.setAccessibleDescription(description)
    widget.setToolTip(description)


class CameraTimingDialog(QDialog):
    """Dialog for inspecting, choosing, and applying camera frame timings."""

    def __init__(self, window: MainWindow) -> None:
        super().__init__(window)
        self._window = window
        self._request_id = 0
        self._probed_timing: CameraFrameTiming | None = None
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        self.setWindowTitle(tr("Align Camera Frame Timings"))
        self.setMinimumWidth(480)

        root = QVBoxLayout(self)
        root.setSpacing(spacing("s"))
        self._form = self._build_form()
        root.addLayout(self._form)

        self.summary_label = QLabel(self)
        self.summary_label.setWordWrap(True)
        self.summary_label.setAccessibleName(tr("Detected frame timing summary"))
        root.addWidget(self.summary_label)

        self.buttons = self._build_buttons()
        root.addWidget(self.buttons)
        self._wire_signals()
        self._on_camera_changed()

    def _build_form(self) -> QFormLayout:
        form = QFormLayout()
        form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)

        self.camera_combo = QComboBox(self)
        _describe_control(
            self.camera_combo,
            tr("Camera video"),
            tr("Choose the loaded camera whose frame timestamps will be aligned."),
        )
        for cam_path in self._window.video_grid.pane_paths():
            display = self._window.session_runtime.item_labels.get(cam_path) or source_display_name(
                cam_path
            )
            self.camera_combo.addItem(display, cam_path)
        focused = self._window._focused_video_path()
        if focused:
            idx = self.camera_combo.findData(focused)
            if idx >= 0:
                self.camera_combo.setCurrentIndex(idx)
        form.addRow(tr("Camera:"), self.camera_combo)

        self.source_combo = QComboBox(self)
        self.source_combo.addItem(tr("Frame-timing text / CSV file"), "file")
        self.source_combo.addItem(tr("Video container timestamps only"), "container")
        _describe_control(
            self.source_combo,
            tr("Frame timing source"),
            tr("Use an external per-frame timing file or fall back to container timestamps."),
        )
        form.addRow(tr("Timing source:"), self.source_combo)

        self._file_row_widget = self._build_file_row()
        form.addRow(tr("Timing file:"), self._file_row_widget)

        self.unit_combo = QComboBox(self)
        for label, key in (
            (tr("Automatic"), "auto"),
            (tr("Seconds (s)"), "s"),
            (tr("Milliseconds (ms)"), "ms"),
            (tr("Microseconds (µs)"), "us"),
            (tr("Nanoseconds (ns)"), "ns"),
            (tr("AOL relative times (ms + wall clock)"), "aol_relative_ms"),
        ):
            self.unit_combo.addItem(label, key)
        _describe_control(
            self.unit_combo,
            tr("Timestamp unit"),
            tr("Unit of the timestamp column in the camera frame-timing file."),
        )
        form.addRow(tr("Timestamp unit:"), self.unit_combo)

        self.single_col_check = QCheckBox(
            tr("Allow single-column timestamps (one timestamp per video frame)"), self
        )
        _describe_control(
            self.single_col_check,
            tr("Allow single-column timestamps"),
            tr("Treat a one-column file as consecutive frame timestamps starting at frame 0."),
        )
        form.addRow("", self.single_col_check)

        self.offset_spin = QDoubleSpinBox(self)
        self.offset_spin.setRange(-86_400.0, 86_400.0)
        self.offset_spin.setDecimals(6)
        self.offset_spin.setSingleStep(0.05)
        self.offset_spin.setSuffix(tr(" s"))
        _describe_control(
            self.offset_spin,
            tr("Start offset"),
            tr("Additional time offset in seconds relative to master time."),
        )
        form.addRow(tr("Offset:"), self.offset_spin)
        return form

    def _build_file_row(self) -> QWidget:
        file_row_widget = QWidget(self)
        file_row = QHBoxLayout(file_row_widget)
        file_row.setContentsMargins(0, 0, 0, 0)
        file_row.setSpacing(spacing("xs"))
        self.path_edit = QLineEdit(file_row_widget)
        self.path_edit.setPlaceholderText(tr("Path to frame-timing .txt or .csv file…"))
        _describe_control(
            self.path_edit,
            tr("Timing file path"),
            tr("Path to the text or CSV file listing camera frame numbers and timestamps."),
        )
        self.browse_button = QPushButton(tr("Browse…"), file_row_widget)
        _describe_control(
            self.browse_button,
            tr("Browse timing file"),
            tr("Choose a text or CSV file containing camera frame timings."),
        )
        self.detect_button = QPushButton(tr("Auto-detect"), file_row_widget)
        _describe_control(
            self.detect_button,
            tr("Auto-detect timing file"),
            tr("Search beside the selected camera video for an associated frame-timing file."),
        )
        file_row.addWidget(self.path_edit, 1)
        file_row.addWidget(self.browse_button)
        file_row.addWidget(self.detect_button)
        return file_row_widget

    def _build_buttons(self) -> QDialogButtonBox:
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Cancel | QDialogButtonBox.StandardButton.Ok,
            self,
        )
        apply_btn = buttons.button(QDialogButtonBox.StandardButton.Ok)
        apply_btn.setText(tr("Apply Frame Timings"))
        _describe_control(
            apply_btn,
            tr("Apply Frame Timings"),
            tr("Align the selected camera's frames using the chosen timing source."),
        )
        cancel_btn = buttons.button(QDialogButtonBox.StandardButton.Cancel)
        _describe_control(
            cancel_btn,
            tr("Cancel"),
            tr("Close without changing the camera's frame timing."),
        )
        buttons.accepted.connect(self._on_apply)
        buttons.rejected.connect(self.reject)
        return buttons

    def _wire_signals(self) -> None:
        self.camera_combo.currentIndexChanged.connect(self._on_camera_changed)
        self.source_combo.currentIndexChanged.connect(self._refresh_mode_and_probe)
        self.path_edit.textChanged.connect(self._on_path_changed)
        self.unit_combo.currentIndexChanged.connect(self._schedule_probe)
        self.single_col_check.toggled.connect(self._schedule_probe)
        self.browse_button.clicked.connect(self._browse_file)
        self.detect_button.clicked.connect(self._auto_detect_for_camera)

    def _on_path_changed(self, *_args: object) -> None:
        if self.unit_combo.currentIndex() != 0:
            self.unit_combo.blockSignals(True)
            self.unit_combo.setCurrentIndex(0)
            self.unit_combo.blockSignals(False)
        self._schedule_probe()

    def current_camera_path(self) -> str:
        """Selected camera path."""
        return str(self.camera_combo.currentData() or "")

    def _nominal_fps(self, camera_path: str) -> float:
        return float(self._window._video_fps.get(camera_path, 0.0))

    def _on_camera_changed(self, *_args: object) -> None:
        cam = self.current_camera_path()
        if not cam:
            return
        user_off, _ = self._window._recorded_mappings.get(cam, (0.0, 0.0))
        self.offset_spin.setValue(user_off)
        ins = self._window._inspections.get(cam)
        cfg = dict(ins.import_config or {}) if ins else {}
        existing = str(cfg.get("frame_timestamps") or "")
        saved_unit = str(cfg.get("frame_timestamps_unit") or "auto")
        unit_idx = max(0, self.unit_combo.findData(saved_unit))
        self.unit_combo.blockSignals(True)
        self.unit_combo.setCurrentIndex(unit_idx)
        self.unit_combo.blockSignals(False)
        if existing:
            self.source_combo.blockSignals(True)
            self.source_combo.setCurrentIndex(0)
            self.source_combo.blockSignals(False)
            self.path_edit.blockSignals(True)
            self.path_edit.setText(existing)
            self.path_edit.blockSignals(False)
            self._refresh_mode_and_probe()
        else:
            self.path_edit.blockSignals(True)
            self.path_edit.clear()
            self.path_edit.blockSignals(False)
            segs = cfg.get("segments")
            if isinstance(segs, list) and segs:
                self._show_joined_summary(cam, segs)
            else:
                self._auto_detect_for_camera()

    def _show_joined_summary(self, cam: str, segs: list[object]) -> None:
        self._probed_timing = None
        summary = joined_timing_summary([s for s in segs if isinstance(s, dict)])
        frames = self._window._video_frame_times.get(cam)
        n_video = len(frames) if frames is not None else 0
        dur = float(frames[-1] - frames[0]) if frames is not None and len(frames) >= 2 else 0.0
        rate = format_rate(self._nominal_fps(cam))
        self.summary_label.setText(
            tr(
                "Joined per-trial timings active: {summary} · {count} frames · "
                "{duration:.3f} s · {rate} fps. Use Browse… to override with a custom file."
            ).format(summary=summary, count=n_video, duration=dur, rate=rate)
        )
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(False)

    def _browse_file(self) -> None:
        cam = self.current_camera_path()
        cam_p = Path(cam) if cam else None
        parent = (
            cam_p.parent.parent
            if cam_p is not None and cam_p.name in ("joined_trials", "joined_parts")
            else (cam_p.parent if cam_p is not None else None)
        )
        start_dir = str(parent) if parent is not None else ""
        chosen, _ = QFileDialog.getOpenFileName(
            self,
            tr("Select Camera Frame-Timing File"),
            start_dir,
            tr("Timing files (*.txt *.csv *.tsv);;All files (*)"),
        )
        if chosen:
            self.source_combo.setCurrentIndex(0)
            self.path_edit.setText(chosen)

    def _auto_detect_for_camera(self) -> None:
        if self.current_camera_path():
            if self.unit_combo.currentIndex() != 0:
                self.unit_combo.blockSignals(True)
                self.unit_combo.setCurrentIndex(0)
                self.unit_combo.blockSignals(False)
            self._start_probe(None)

    def _refresh_mode_and_probe(self, *_args: object) -> None:
        file_mode = self.source_combo.currentData() == "file"
        self._form.setRowVisible(self._file_row_widget, file_mode)
        self._form.setRowVisible(self.unit_combo, file_mode)
        self._form.setRowVisible(self.single_col_check, file_mode)
        apply_btn = self.buttons.button(QDialogButtonBox.StandardButton.Ok)
        if not file_mode:
            self._probed_timing = None
            frames = self._window._video_frame_times.get(self.current_camera_path())
            count = len(frames) if frames is not None else 0
            self.summary_label.setText(
                tr("Using video container timestamps only ({count} frames).").format(count=count)
            )
            apply_btn.setEnabled(bool(self.current_camera_path()))
            return
        self._schedule_probe()

    def _schedule_probe(self, *_args: object) -> None:
        if self.source_combo.currentData() != "file":
            return
        text = self.path_edit.text().strip()
        if not text:
            self._probed_timing = None
            self.summary_label.setText(
                tr("No associated timing file detected. Browse to choose a .txt or .csv file.")
            )
            self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(False)
            return
        self._start_probe(Path(text))

    def _start_probe(self, timing_path: Path | None) -> None:
        cam = self.current_camera_path()
        if not cam:
            return
        self._request_id += 1
        req_id = self._request_id
        self._probed_timing = None
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(False)
        self.summary_label.setText(tr("Reading camera frame timings…"))
        worker = CameraTimingProbeWorker(
            req_id,
            Path(cam),
            timing_path,
            unit=str(self.unit_combo.currentData() or "auto"),
            nominal_fps=self._nominal_fps(cam),
            single_column=self.single_col_check.isChecked(),
        )

        def _wire(_thread: QThread) -> None:
            worker.finished.connect(self._on_probe_finished)
            worker.error.connect(self._on_probe_error)

        self._window._run_job(
            worker,
            label=tr("Inspecting camera frame timings"),
            configure=_wire,
            announce_after_s=0.5,
        )

    @Slot(int, object)
    def _on_probe_finished(self, request_id: int, result: object) -> None:
        if request_id != self._request_id:
            return
        apply_btn = self.buttons.button(QDialogButtonBox.StandardButton.Ok)
        if not isinstance(result, CameraFrameTiming):
            self._probed_timing = None
            self.summary_label.setText(
                tr(
                    "No associated timing file found beside this video. "
                    "Use Browse… to select a frame-timing .txt or .csv file."
                )
                if not self.path_edit.text().strip()
                else tr(
                    "Could not read valid integer frame numbers and increasing timestamps "
                    "from the selected file."
                )
            )
            apply_btn.setEnabled(False)
            return

        if self.path_edit.text().strip() != str(result.path):
            self.path_edit.blockSignals(True)
            self.path_edit.setText(str(result.path))
            self.path_edit.blockSignals(False)

        cam = self.current_camera_path()
        video_frames = self._window._video_frame_times.get(cam)
        n_video = len(video_frames) if video_frames is not None else 0
        aligned = (
            align_frames_to_source(result, video_frames)
            if video_frames is not None and len(video_frames) >= 2
            else None
        )
        if aligned is None:
            self._probed_timing = None
            self.summary_label.setText(
                tr("Timing file could not be aligned with the camera's decoded frames.")
            )
            apply_btn.setEnabled(False)
            return

        self._probed_timing = result
        f0, f1 = result.frame_span
        drops = (
            tr(" · {count} dropped exposures").format(count=result.dropped_frames)
            if result.dropped_frames > 0
            else ""
        )
        self.summary_label.setText(
            tr(
                "{name}: {matched} frames aligned (frame numbers {f0}–{f1}{drops}) · "
                "{duration:.3f} s · {rate} fps · unit: {unit} (video holds {n_video} frames)."
            ).format(
                name=result.path.name,
                matched=len(aligned[0]),
                f0=f0,
                f1=f1,
                drops=drops,
                duration=result.duration_s,
                rate=format_rate(result.measured_fps),
                unit=result.unit,
                n_video=n_video,
            )
        )
        apply_btn.setEnabled(True)

    @Slot(int, str)
    def _on_probe_error(self, request_id: int, message: str) -> None:
        if request_id != self._request_id:
            return
        self._probed_timing = None
        self.summary_label.setText(tr("Could not read timing file: {error}").format(error=message))
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(False)

    def _on_apply(self) -> None:
        cam = self.current_camera_path()
        if not cam:
            return
        user_off = float(self.offset_spin.value())
        if self.source_combo.currentData() == "container":
            if apply_camera_frame_timing(self._window, cam, None, user_offset=user_off):
                self._window.notifications.show_success(
                    tr("{camera} now uses video container timestamps.").format(
                        camera=source_display_name(cam)
                    )
                )
                self.accept()
            return
        if self._probed_timing is None:
            return
        if apply_camera_frame_timing(self._window, cam, self._probed_timing, user_offset=user_off):
            self._window.notifications.show_success(
                tr("Aligned {camera} frames to {timing}.").format(
                    camera=source_display_name(cam),
                    timing=self._probed_timing.path.name,
                )
            )
            self.accept()


def open_camera_timing_dialog(window: MainWindow) -> CameraTimingDialog | None:
    """Open ``Align Camera Frame Timings…`` for the loaded cameras."""
    if not window.video_grid.pane_paths():
        window.notifications.show_warning(
            tr("Load a camera video before aligning its frame timings.")
        )
        return None
    dialog = CameraTimingDialog(window)
    dialog.open()
    return dialog
