"""Self-contained demo generation and loading for every supported installation mode."""

from __future__ import annotations

import logging
import os
import sys
import time
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol, cast

import av
import numpy as np
from PySide6 import QtWidgets
from PySide6.QtCore import QObject, QThread, QTimer, Signal, Slot
from PySide6.QtGui import QCloseEvent
from shiboken6 import isValid

from avialsync import demo_scene
from avialsync.core.artifact_io import replace_atomic
from avialsync.core.errors import SourceOpenError
from avialsync.core.timeline import TimeMap
from avialsync.engine.transcode import TranscodeCancelled, encode_video
from avialsync.ui.demo_splash import DemoSplashDialog, show_demo_splash
from avialsync.ui.demo_splash_layout import can_capture_demo_splash, demo_workspace_ready
from avialsync.ui.i18n import tr

if TYPE_CHECKING:
    from avialsync.ui.main_window import MainWindow
    from avialsync.ui.tracking_3d_pane import Tracking3DPane

ProgressCallback = Callable[[int, str], None]
CancelledCallback = Callable[[], bool]
logger = logging.getLogger(__name__)
_ABANDONED_DEMO: list[tuple[QThread, QObject]] = []
_SPLASH_READY_DEADLINE_S = 30.0
_SPLASH_POLL_INTERVAL_MS = 50
_SPLASH_SETTLE_MS = 75
_DEMO_TIME_BASE = Fraction(1, 90_000)
_DEMO_RATE = Fraction(30, 1)
DEMO_VIDEO_SECONDS = 10.0
DEMO_VIDEO_COUNT = 4
SENSOR_CHANNEL_NAMES = ("Accel_X", "Accel_Y", "Gyro_Z", "Steering_Angle")
EPHYS_CHANNEL_NAMES = ("Electrode_1", "TTL")
SENSOR_HEADER = ",".join(("time", *SENSOR_CHANNEL_NAMES))
EPHYS_HEADER = ",".join(("time", *EPHYS_CHANNEL_NAMES))
TRACKING_COLUMN_COUNT = len(demo_scene.TRACKING_PART_NAMES) * 4
TRACKING_HEADER = ",".join(["scorer"] + [demo_scene.TRACKING_SCORER] * TRACKING_COLUMN_COUNT)
DEMO_CHANNEL_COUNT = len(SENSOR_CHANNEL_NAMES) + len(EPHYS_CHANNEL_NAMES)
_SENSOR_UNITS = {"Accel_X": "m/s²", "Accel_Y": "m/s²", "Gyro_Z": "deg/s", "Steering_Angle": "deg"}
_EPHYS_UNITS = {"Electrode_1": "mV", "TTL": "V"}
_CSV_KW: dict[str, Any] = {"delimiter": ",", "comments": "", "encoding": "utf-8"}


class DemoWindow(Protocol):
    """The source-loading surface the demo needs from the main window."""

    tracking_3d_pane: Tracking3DPane

    def _load_video(
        self, path: Path, offset: float = 0.0, drift_ms_per_hour: float = 0.0
    ) -> None: ...

    def _enqueue_import(
        self, path: Path, loader_cls: type[object], config: dict[str, Any]
    ) -> None: ...


@dataclass(frozen=True)
class DemoData:
    """Paths comprising the installed inspection demo."""

    videos: tuple[Path, Path, Path, Path]
    sensors: Path
    ephys: Path
    tracking: Path
    tracking_2d: tuple[Path, ...] = ()


def demo_data_dir() -> Path:
    """Return the platform-appropriate directory for generated demo inputs."""
    if override := os.environ.get("AVIALSYNC_DEMO_DIR"):
        return Path(override)
    if sys.platform == "win32":
        root = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
    elif sys.platform == "darwin":
        root = Path.home() / "Library" / "Application Support"
    else:
        root = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share"))
    return root / "avialsync" / "demo"


def _partial_path(path: Path) -> Path:
    out = path.with_name(f"{path.stem}.partial.{os.getpid()}.{uuid.uuid4().hex[:8]}{path.suffix}")
    out.unlink(missing_ok=True)
    return out


def _stage_atomic(path: Path, write_fn: Callable[[Path], object]) -> None:
    partial = _partial_path(path)
    try:
        write_fn(partial)
        replace_atomic(partial, path)
    finally:
        partial.unlink(missing_ok=True)


def _write_sensors(path: Path) -> None:
    a = demo_scene.build_sensors_array()
    _stage_atomic(path, lambda p: np.savetxt(p, a, header=SENSOR_HEADER, **_CSV_KW))


def _write_ephys(path: Path) -> None:
    a = demo_scene.build_ephys_array()
    _stage_atomic(path, lambda p: np.savetxt(p, a, header=EPHYS_HEADER, **_CSV_KW))


def _has_header(path: Path, expected: str) -> bool:
    return demo_scene.csv_matches(path, expected)


def _generate_video(
    video_path: Path,
    progress: ProgressCallback,
    cancelled: CancelledCallback,
    progress_start: int,
    progress_end: int,
    *,
    duration: float = DEMO_VIDEO_SECONDS,
    vfr: bool = False,
) -> None:
    """Encode one calibrated 3D-projected demo camera clip in-process with PyAV."""
    partial = _partial_path(video_path)
    cams = demo_scene.demo_cameras()
    off, drift = demo_scene.DEMO_CAMERA_MAPPINGS.get(video_path.stem, (0.0, 0.0))
    tm = TimeMap(offset=off, drift_ms_per_hour=drift)
    renderer = demo_scene.DemoCameraRenderer(cams.get(video_path.stem) or cams["camera_1"])
    times = demo_scene.demo_frame_times(duration, vfr, float(_DEMO_RATE))
    span = max(1e-9, times[-1] if times else duration)
    frames = ((renderer.render_frame(tm.to_master(sec)), sec) for sec in times)
    p_span = progress_end - progress_start

    def report(elapsed: float) -> None:
        pct = progress_start + round(min(1.0, elapsed / span) * p_span)
        progress(pct, f"Generating {video_path.name}…")

    try:
        opts: dict[str, Any] = {"rate": _DEMO_RATE, "time_base": _DEMO_TIME_BASE}
        encode_video(partial, frames, progress=report, should_cancel=cancelled, **opts)
    except TranscodeCancelled:
        partial.unlink(missing_ok=True)
        raise RuntimeError("Demo preparation was cancelled.") from None
    except Exception as error:
        partial.unlink(missing_ok=True)
        raise RuntimeError(f"Could not generate {video_path.name}: {error}") from error
    replace_atomic(partial, video_path)


def _write_tracking(
    path: Path, camera_name: str = "", times: Sequence[float] = (), seed: int = 101
) -> None:
    txt = demo_scene.tracking_csv_text(camera_name, times, seed)
    _stage_atomic(path, lambda p: p.write_text(txt, encoding="utf-8"))


def _ensure_videos_and_2d(
    directory: Path,
    stale_v1: bool,
    report: ProgressCallback,
    is_cancelled: CancelledCallback,
) -> tuple[tuple[Path, Path, Path, Path], tuple[Path, ...]]:
    dur = DEMO_VIDEO_SECONDS
    specs = tuple(
        (directory / f"{c}.mp4", c, dur + (0.01 if c == "camera_3" else 0.0), c == "camera_vfr")
        for c in ("camera_1", "camera_2", "camera_3", "camera_vfr")
    )
    paths: list[Path] = []
    for idx, (vpath, cname, clip_dur, vfr) in enumerate(specs):
        if is_cancelled():
            raise RuntimeError("Demo preparation was cancelled.")
        s0, s1 = 5 + idx * 16, 21 + idx * 16
        if not stale_v1 and vpath.is_file() and vpath.stat().st_size > 1024:
            report(s1, f"Reusing {vpath.name}.")
        else:
            _generate_video(vpath, report, is_cancelled, s0, s1, duration=clip_dur, vfr=vfr)
        p2d = directory / f"pose_{cname}.csv"
        times = demo_scene.demo_frame_times(clip_dur, vfr, float(_DEMO_RATE))
        if not stale_v1 and demo_scene.csv_matches(p2d, demo_scene.TRACKING_2D_HEADER, len(times)):
            report(92 + idx * 2, f"Reusing {p2d.name}.")
        else:
            _write_tracking(p2d, cname, times, 101 + idx)
        paths.append(p2d)
    return (specs[0][0], specs[1][0], specs[2][0], specs[3][0]), tuple(paths)


def ensure_demo_data(
    progress: ProgressCallback | None = None,
    cancelled: CancelledCallback | None = None,
    directory: Path | None = None,
) -> DemoData:
    """Create or reuse the complete deterministic 4-camera + 3D-ladder demo."""
    directory = demo_data_dir() if directory is None else directory
    directory.mkdir(parents=True, exist_ok=True)
    sensors, ephys = directory / "sensors.csv", directory / "ephys_gaps.csv"
    tracking = directory / "pose.csv"
    stale_v1 = tracking.is_file() and not demo_scene.is_current_3d_pose(tracking, TRACKING_HEADER)
    report, is_cancelled = progress or (lambda _v, _m: None), cancelled or (lambda: False)
    report(0, f"Preparing demo data in {directory}")
    vids, pose_2d = _ensure_videos_and_2d(directory, stale_v1, report, is_cancelled)
    for path, writer, val, label, ok in (
        (sensors, _write_sensors, 76, "sensor trace", _has_header(sensors, SENSOR_HEADER)),
        (ephys, _write_ephys, 83, "ephys trace", _has_header(ephys, EPHYS_HEADER)),
        (tracking, _write_tracking, 90, "3D tracking", not stale_v1 and tracking.is_file()),
    ):
        if is_cancelled():
            raise RuntimeError("Demo preparation was cancelled.")
        msg = f"Reusing {path.name}." if ok else f"Generating demo {label}…"
        report(val if ok else val - 3, msg)
        if not ok:
            writer(path)
    demo_scene.ensure_demo_rig_files(directory, overwrite=stale_v1)
    report(100, "Demo is ready.")
    return DemoData(vids, sensors, ephys, tracking, pose_2d)


def demo_rig_settled(window: Any) -> bool:
    """Return whether demo calibration, physical props, imports, and jobs have settled."""
    cal = getattr(window, "_calibration_state", None)
    imp, jm = getattr(window, "import_state", None), getattr(window, "_job_manager", None)
    cal_ok = cal is not None and len(getattr(cal, "cameras", ())) >= DEMO_VIDEO_COUNT
    props_ok = not hasattr(window, "props_app") or len(window.props_app.store) >= 1
    imp_ok = imp is None or (not imp.pending and imp.active_thread is None)
    return cal_ok and props_ok and imp_ok and (jm is None or not jm.jobs())


def _window_closing(window: Any) -> bool:
    jm = getattr(window, "_job_manager", None)
    return not isValid(window) or (jm is not None and bool(jm.is_shutting_down()))


def _activate_demo_rig_overlays(window: Any, video_count: int = DEMO_VIDEO_COUNT) -> None:
    if not isinstance(window, QObject) or not hasattr(window, "rig_paths"):
        return
    from avialsync.ui.controllers import calibration_controller, rig_paths

    gen = getattr(getattr(window, "session_runtime", None), "generation", None)
    started, adopted_once, timer = time.perf_counter(), False, QTimer(window)
    timer.setInterval(50)

    def _poll() -> None:
        nonlocal adopted_once
        live_gen = getattr(getattr(window, "session_runtime", None), "generation", None)
        if _window_closing(window) or (gen is not None and live_gen != gen):
            timer.stop()
            timer.deleteLater()
            return
        if not adopted_once and len(rig_paths.open_videos(window.rig_paths)) >= video_count:
            adopted_once = True
            calibration_controller.calibration_quietly(cast("MainWindow", window))
            if hasattr(window, "props_app"):
                window.props_app.adopt()
                window.props_app.refresh()
        settled = demo_rig_settled(window)
        if settled and hasattr(window, "props_app"):
            window.props_app.refresh()
        if hasattr(window, "_refresh_action_availability"):
            window._refresh_action_availability()
        if hasattr(window, "video_grid"):
            window.video_grid.refresh_point_edits()
        if settled or (time.perf_counter() - started) >= _SPLASH_READY_DEADLINE_S:
            timer.stop()
            timer.deleteLater()

    _poll()
    timer.timeout.connect(_poll)
    timer.start()


def load_demo(window: DemoWindow, data: DemoData) -> None:
    """Load the complete synchronized demo through normal asynchronous paths."""
    from avialsync.loaders.csv_loader import CSVLoader
    from avialsync.loaders.tracking_loader import TrackingLoader

    window._load_video(data.videos[0])
    window._load_video(data.videos[1], offset=1.234)
    window._load_video(data.videos[2], drift_ms_per_hour=3600.0)
    window._load_video(data.videos[3])
    s_cfg = {"time_col": "time", "time_unit": "s", "separator": ",", "units": dict(_SENSOR_UNITS)}
    e_cfg = {**s_cfg, "sentinel": -9999.0, "units": dict(_EPHYS_UNITS)}
    window._enqueue_import(data.sensors, CSVLoader, s_cfg)
    window._enqueue_import(data.ephys, CSVLoader, e_cfg)
    window._enqueue_import(data.tracking, TrackingLoader, {"fps": 30.0, "role": "pose3d"})
    for vpath, pose_2d in zip(data.videos, data.tracking_2d, strict=False):
        window._enqueue_import(pose_2d, TrackingLoader, demo_scene.overlay_2d_config(vpath))
    window.tracking_3d_pane.set_skeleton(list(demo_scene.DEMO_SKELETON))
    if hasattr(window, "_left_tabs"):
        window._left_tabs.setCurrentIndex(0)
    _activate_demo_rig_overlays(window, len(data.videos))


class DemoProgressDialog(QtWidgets.QDialog):
    """Show demo generation progress and an inspectable activity log."""

    cancelled = Signal()

    def __init__(self, parent: QtWidgets.QWidget) -> None:
        super().__init__(parent)
        self._closing_from_owner = self._cancel_emitted = False
        self.setWindowTitle(tr("Preparing AvialSync Demo"))
        self.setModal(False)
        self.setMinimumWidth(520)
        layout = QtWidgets.QVBoxLayout(self)
        self._status = QtWidgets.QLabel(tr("Starting demo preparation…"))
        self._progress = QtWidgets.QProgressBar()
        self._progress.setAccessibleName(tr("Demo preparation progress"))
        self._log = QtWidgets.QTextEdit(readOnly=True)
        self._log.setAccessibleName(tr("Demo preparation log"))
        self._log.setMinimumHeight(120)
        self._cancel = QtWidgets.QPushButton(tr("Cancel"))
        buttons = QtWidgets.QHBoxLayout()
        buttons.addStretch(1)
        buttons.addWidget(self._cancel)
        for widget in (self._status, self._progress, self._log):
            layout.addWidget(widget)
        layout.addLayout(buttons)
        self._cancel.clicked.connect(self._emit_cancelled_once)

    def _emit_cancelled_once(self) -> None:
        if not self._closing_from_owner and not self._cancel_emitted:
            self._cancel_emitted = True
            self.cancelled.emit()

    def close_from_owner(self) -> None:
        self._closing_from_owner = True
        self.close()

    def reject(self) -> None:
        self._emit_cancelled_once()
        super().reject()

    def closeEvent(self, event: QCloseEvent) -> None:
        self._emit_cancelled_once()
        super().closeEvent(event)

    @Slot(int, str)
    def update_progress(self, value: int, message: str) -> None:
        self._progress.setValue(value)
        self._status.setText(message)
        self._log.append(message)


class DemoGenerationWorker(QObject):
    """Generate or reuse demo inputs outside the UI thread."""

    progress = Signal(int, str)
    finished = Signal(object)
    failed = Signal(str)

    @Slot()
    def run(self) -> None:
        try:
            thread = QThread.currentThread()
            self.finished.emit(ensure_demo_data(self.progress.emit, thread.isInterruptionRequested))
        except (OSError, RuntimeError, ValueError, av.FFmpegError) as error:
            self.failed.emit(str(error))


class DemoLaunch(QObject):
    """Coordinate visible demo preparation with a worker thread."""

    def __init__(self, window: MainWindow, *, show_splash: bool = True) -> None:
        super().__init__(window)
        self._window, self._show_splash = window, show_splash
        rt = getattr(window, "session_runtime", None)
        self._generation: int | None = getattr(rt, "generation", None)
        self._cancelled = self._shutting_down = False
        self._splash_dialog: DemoSplashDialog | None = None
        self._ready_started = 0.0
        self._ready_timer = QTimer(self)
        self._ready_timer.setInterval(_SPLASH_POLL_INTERVAL_MS)
        self._ready_timer.timeout.connect(self._poll_splash_ready)
        reset_act = getattr(window, "_act_reset_session", None)
        if isinstance(reset_act, QObject) and hasattr(reset_act, "triggered"):
            reset_act.triggered.connect(self._close_splash)
        self._dialog = DemoProgressDialog(window)
        self._thread = QThread(self)
        self._worker = DemoGenerationWorker()
        self._worker.moveToThread(self._thread)
        self._thread.started.connect(self._worker.run)
        self._worker.progress.connect(self._dialog.update_progress)
        self._worker.finished.connect(self._on_finished)
        self._worker.failed.connect(self._on_failed)
        for sig in (self._worker.finished, self._worker.failed):
            sig.connect(self._thread.quit)
        self._dialog.cancelled.connect(self._on_cancelled)

    def start(self) -> None:
        self._dialog.show()
        self._thread.start()

    def is_running(self) -> bool:
        return self._thread.isRunning()

    def raise_dialog(self) -> None:
        for fn in (self._dialog.show, self._dialog.raise_, self._dialog.activateWindow):
            fn()

    def _active(self) -> bool:
        if _window_closing(self._window):
            return False
        live = getattr(getattr(self._window, "session_runtime", None), "generation", None)
        gen_ok = self._generation is None or live == self._generation
        return not self._cancelled and not self._shutting_down and gen_ok

    def cancel_for_reset(self) -> None:
        self._cancelled = True
        self._close_splash()
        self._dialog.close_from_owner()
        if self._thread.isRunning():
            self._thread.requestInterruption()

    def shutdown(self, timeout_ms: int = 2000) -> None:
        self._shutting_down = True
        self.cancel_for_reset()
        if self._thread.isRunning():
            self._thread.quit()
            if not self._thread.wait(timeout_ms):
                logger.warning("Demo preparation thread did not stop within %d ms", timeout_ms)
                self._thread.setParent(None)
                _ABANDONED_DEMO.append((self._thread, self._worker))

    @Slot()
    def _on_cancelled(self) -> None:
        if not self._cancelled:
            self._cancelled = True
            self._thread.requestInterruption()
            self._dialog.update_progress(self._dialog._progress.value(), "Cancelling…")
            self._dialog._cancel.setEnabled(False)

    @Slot(object)
    def _on_finished(self, data: object) -> None:
        self._dialog.close_from_owner()
        if self._active() and isinstance(data, DemoData):
            QTimer.singleShot(0, self._window, lambda: self._begin_demo_load(data))

    def _begin_demo_load(self, data: DemoData) -> None:
        if self._active():
            load_demo(self._window, data)
            if self._show_splash and can_capture_demo_splash(self._window):
                self._ready_started = time.perf_counter()
                self._ready_timer.start()

    @Slot()
    def _poll_splash_ready(self) -> None:
        if not self._active():
            self._ready_timer.stop()
            return
        poses_ok = len(getattr(self._window, "_pose_schemas", ())) >= DEMO_VIDEO_COUNT
        ws_ok = demo_workspace_ready(self._window, DEMO_VIDEO_COUNT, DEMO_CHANNEL_COUNT)
        ready = ws_ok and poses_ok and demo_rig_settled(self._window)
        if ready or (time.perf_counter() - self._ready_started) >= _SPLASH_READY_DEADLINE_S:
            self._ready_timer.stop()
            if (props := getattr(self._window, "_pane_proportions", None)) is not None:
                props.reapply()
            QTimer.singleShot(_SPLASH_SETTLE_MS, self, self._present_splash)

    @Slot()
    def _present_splash(self) -> None:
        if self._cancelled or self._shutting_down or _window_closing(self._window):
            return
        self._close_splash()
        n = getattr(self._window, "notifications", None)
        if n is not None and not getattr(n, "is_sticky", False):
            n.clear()
        self._splash_dialog = show_demo_splash(self._window)

    @Slot()
    def _close_splash(self) -> None:
        self._ready_timer.stop()
        if (dlg := self._splash_dialog) is not None and isValid(dlg):
            dlg.close()
            dlg.deleteLater()
        self._splash_dialog = None

    @Slot(str)
    def _on_failed(self, message: str) -> None:
        self._dialog.close_from_owner()
        stopped = self._cancelled or self._shutting_down
        if not stopped and message != "Demo preparation was cancelled.":
            self._window.report_failure(
                SourceOpenError(message), doing=tr("The demo could not be prepared")
            )
