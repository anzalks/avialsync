"""Background worker for optical prop kinematics, operant TTL detection, and interactions (Phase B).

Runs off the GUI thread via ``MainWindow._run_job`` (Rule 11, D-107), streaming
video frames sequentially through :class:`~avialsync.engine.pyav_reader.PyAVReader`
and optionally publishing time-series CSV artifacts with provenance companions.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
from PySide6.QtCore import QObject, Signal, Slot

from avialsync.core import optical_prop_kinematics as _opk
from avialsync.core import visual_operant_detectors as _vod
from avialsync.core.calibration import CameraModel
from avialsync.core.classical_csv_writer import write_event_timeseries_csv
from avialsync.core.errors import ExportError, PropModelError
from avialsync.core.physical_props import BallProp, BeltProp, PhysicalProp
from avialsync.core.prop_animal_interactions import (
    InteractionResult,
    compute_prop_animal_interactions,
)
from avialsync.core.timeline import TimeMap
from avialsync.core.wheel import Wheel

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class OpticalWheelTask:
    """Task specification for encoder-free optical wheel spoke tracking."""

    wheel: Wheel
    camera_name: str
    camera_model: CameraModel
    video_path: Path | None = None
    frames: Iterable[Any] | None = None
    time_map: TimeMap = field(default_factory=TimeMap)
    start_frame: int = 0
    stop_frame: int | None = None
    step: int = 1
    max_proposals: int = 12
    output_csv: Path | None = None


@dataclass(frozen=True)
class OpticalBeltTask:
    """Task specification for rectified optical treadmill belt tracking."""

    belt: BeltProp
    camera_name: str
    camera_model: CameraModel | None = None
    video_path: Path | None = None
    frames: Iterable[Any] | None = None
    time_map: TimeMap = field(default_factory=TimeMap)
    start_frame: int = 0
    stop_frame: int | None = None
    step: int = 1
    max_proposals: int = 12
    output_csv: Path | None = None


@dataclass(frozen=True)
class OpticalBallTask:
    """Task specification for 3-DOF FicTrac-style speckled-ball rotation tracking."""

    ball: BallProp
    camera_model: CameraModel | None = None
    camera_name: str = ""
    video_path: Path | None = None
    frames: Iterable[Any] | None = None
    time_map: TimeMap = field(default_factory=TimeMap)
    start_frame: int = 0
    stop_frame: int | None = None
    step: int = 1
    template_lock: bool = True
    output_csv: Path | None = None


@dataclass(frozen=True)
class OperantDetectionTask:
    """Task specification for visual operant LED, beam, shutter, or lickspout TTL extraction."""

    roi_mask: np.ndarray
    detector: str = "led_or_beam"
    mode: str = "luminance"
    bg_mask: np.ndarray | None = None
    min_pulse_frames: int = 2
    closed_template: np.ndarray | None = None
    open_template: np.ndarray | None = None
    band_hz: tuple[float, float] = (4.0, 14.0)
    channel_prefix: str = "operant"
    camera_id: str = ""
    video_path: Path | None = None
    frames: Iterable[Any] | None = None
    time_map: TimeMap = field(default_factory=TimeMap)
    start_frame: int = 0
    stop_frame: int | None = None
    step: int = 1
    output_csv: Path | None = None


@dataclass(frozen=True)
class PropInteractionTask:
    """Task specification for animal-to-prop distance, gaze, zone, and slip kinematics."""

    prop: PhysicalProp
    times_s: np.ndarray
    bodyparts: Mapping[str, np.ndarray]
    head_pair: tuple[str, str] | None = None
    camera_model: CameraModel | None = None
    slip_drop_threshold: float = 5.0
    output_csv: Path | None = None
    provenance_sources: tuple[Path, ...] = ()


OpticalPropTask = (
    OpticalWheelTask
    | OpticalBeltTask
    | OpticalBallTask
    | OperantDetectionTask
    | PropInteractionTask
)
AnyOpticalResult = (
    _opk.OpticalWheelResult
    | _opk.OpticalBeltResult
    | _opk.OpticalBallResult
    | _vod.OperantDetectionResult
    | InteractionResult
)


@dataclass(frozen=True)
class OpticalPropJobResult:
    """Completed result bundle emitted by :class:`OpticalPropWorker`."""

    kind: str
    result: AnyOpticalResult
    csv_path: Path | None = None
    prop_name: str = ""
    camera_id: str = ""
    units: dict[str, str] = field(default_factory=dict)
    triggers: dict[str, str] = field(default_factory=dict)
    proposed_markers: tuple[tuple[float, float, str], ...] = ()


def _write_csv(
    target: Path | None,
    times_s: np.ndarray,
    channels: Mapping[str, np.ndarray],
    units: Mapping[str, str] | None = None,
    triggers: Mapping[str, str] | None = None,
    sources: tuple[Path, ...] = (),
) -> Path | None:
    if target is None:
        return None
    target.parent.mkdir(parents=True, exist_ok=True)
    return write_event_timeseries_csv(
        target, times_s, channels, units=units, triggers=triggers, sources=sources
    )


class OpticalPropWorker(QObject):
    """Registered background worker for optical prop kinematics, operant TTLs, and interactions."""

    progress = Signal(int, str)
    finished = Signal(object)
    error = Signal(object)

    def __init__(self, task: OpticalPropTask) -> None:
        super().__init__()
        self._task = task
        self._cancelled = False

    def cancel(self) -> None:
        """Request cooperative cancellation at the next decoded video frame."""
        self._cancelled = True

    def _check_cancel(self) -> None:
        if self._cancelled:
            raise ExportError("Optical prop analysis was cancelled.")

    def _stream(self, task: Any, *, grey: bool) -> Iterator[tuple[int, float, np.ndarray]]:
        tmap: TimeMap = task.time_map
        if task.frames is not None:
            items = list(task.frames)
            for idx, item in enumerate(items):
                self._check_cancel()
                if idx % 10 == 0:
                    self.progress.emit(int(90 * idx / max(1, len(items))), "Analyzing frames…")
                if isinstance(item, tuple) and len(item) == 3:
                    yield int(item[0]), tmap.to_master(float(item[1])), np.asarray(item[2])
                elif isinstance(item, tuple) and len(item) == 2:
                    yield idx, tmap.to_master(float(item[0])), np.asarray(item[1])
                else:
                    yield idx, tmap.to_master(idx / 30.0), np.asarray(item)
            return
        if task.video_path is None or not Path(task.video_path).is_file():
            raise PropModelError("A readable video file or frame sequence is required.")
        from avialsync.engine.pyav_reader import PyAVReader, to_rgb_array

        with PyAVReader(task.video_path) as reader:
            n_ft = len(reader.frame_times)
            end = n_ft if task.stop_frame is None else min(n_ft, task.stop_frame)
            span = max(1, end - max(0, task.start_frame))
            if hasattr(reader, "iter_frames"):
                it = reader.iter_frames(
                    task.start_frame, end, step=max(1, task.step), native_greyscale=grey
                )
                for fi, ts, arr in it:
                    self._check_cancel()
                    if (fi - task.start_frame) % 10 == 0:
                        self.progress.emit(int(90 * (fi - task.start_frame) / span), f"Frame {fi}…")
                    yield fi, tmap.to_master(float(ts)), arr
            else:
                for fi in range(max(0, task.start_frame), end, max(1, task.step)):
                    self._check_cancel()
                    if (frame := reader.frame_at_index(fi)) is not None:
                        yield fi, tmap.to_master(float(reader.frame_times[fi])), to_rgb_array(frame)

    @Slot()
    def run(self) -> None:
        """Execute the configured optical or interaction job off the UI thread."""
        try:
            outcome = self._dispatch(self._task)
        except Exception as exc:  # noqa: BLE001 - reported via error signal
            logger.warning("Optical prop job failed", exc_info=True)
            self.error.emit(exc)
            return
        self.progress.emit(100, "Finished.")
        self.finished.emit(outcome)

    def _dispatch(self, t: OpticalPropTask) -> OpticalPropJobResult:
        if isinstance(t, (OpticalWheelTask, OpticalBeltTask, OpticalBallTask)):
            return self._run_prop_kinematics(t)
        if isinstance(t, OperantDetectionTask):
            return self._run_operant(t)
        self._check_cancel()
        ri = compute_prop_animal_interactions(
            t.prop,
            t.times_s,
            t.bodyparts,
            head_pair=t.head_pair,
            camera_model=t.camera_model,
            slip_drop_threshold=t.slip_drop_threshold,
        )
        out = _write_csv(
            t.output_csv, ri.times_s, ri.channels, ri.units, sources=t.provenance_sources
        )
        return OpticalPropJobResult(
            "interaction",
            ri,
            out,
            t.prop.name,
            units=ri.units,
            proposed_markers=ri.proposed_markers,
        )

    def _run_prop_kinematics(
        self, t: OpticalWheelTask | OpticalBeltTask | OpticalBallTask
    ) -> OpticalPropJobResult:
        src = (Path(t.video_path),) if t.video_path else ()
        st = self._stream(t, grey=True)
        if isinstance(t, OpticalWheelTask):
            res: AnyOpticalResult = _opk.track_optical_wheel(
                st, t.wheel, t.camera_name, t.camera_model, max_proposals=t.max_proposals
            )
            assert isinstance(res, _opk.OpticalWheelResult)
            kind, name, ts = "wheel", t.wheel.name, res.times_s
            chs = {
                "turn_deg": res.turn_deg,
                "angular_velocity_deg_s": res.angular_velocity_deg_s,
                "snr": res.snr,
            }
            units = {"turn_deg": "deg", "angular_velocity_deg_s": "deg/s", "snr": ""}
        elif isinstance(t, OpticalBeltTask):
            res = _opk.track_optical_belt(
                st, t.belt, t.camera_name, t.camera_model, max_proposals=t.max_proposals
            )
            assert isinstance(res, _opk.OpticalBeltResult)
            kind, name, ts, u = "belt", t.belt.name, res.times_s, t.belt.units
            chs = {
                "travel": res.travel, "speed": res.speed,
                "lap": res.lap_counts.astype(np.float64), "quality": res.quality,
            }  # fmt: skip
            units = {"travel": u, "speed": f"{u}/s" if u else "units/s", "lap": "", "quality": ""}
        else:
            res = _opk.track_optical_ball(st, t.ball, t.camera_model, template_lock=t.template_lock)
            assert isinstance(res, _opk.OpticalBallResult)
            kind, name, ts = "ball", t.ball.name, res.times_s
            chs = {
                "quat_w": res.quaternions[:, 0], "quat_qx": res.quaternions[:, 1],
                "quat_qy": res.quaternions[:, 2], "quat_qz": res.quaternions[:, 3],
                "omega_deg_s": np.degrees(np.linalg.norm(res.omega_rad_s, axis=1)),
                "quality": res.quality,
            }  # fmt: skip
            units = {k: ("deg/s" if k == "omega_deg_s" else "") for k in chs}
        return OpticalPropJobResult(
            kind,
            res,
            _write_csv(t.output_csv, ts, chs, units, sources=src),
            name,
            t.camera_name,
            units,
        )

    def _run_operant(self, t: OperantDetectionTask) -> OpticalPropJobResult:
        st = self._stream(
            t, grey=(t.detector != "led_or_beam" or t.mode in ("luminance", "beam_occlusion"))
        )
        if t.detector == "articulated":
            if t.closed_template is None or t.open_template is None:
                raise PropModelError(
                    "Articulated detector needs closed_template and open_template."
                )
            ro = _vod.detect_articulated_state(st, t.roi_mask, t.closed_template, t.open_template)
        elif t.detector == "lickspout":
            ro = _vod.detect_lickspout_bouts(st, t.roi_mask, band_hz=t.band_hz)
        else:
            ro = _vod.detect_roi_led_or_beam(
                st, t.roi_mask, mode=t.mode, bg_mask=t.bg_mask, min_pulse_frames=t.min_pulse_frames
            )
        pfx = t.channel_prefix or "operant"
        chs: dict[str, np.ndarray] = {f"{pfx}_ttl": ro.state_ttl, f"{pfx}_signal": ro.signal}
        units: dict[str, str] = {f"{pfx}_ttl": "TTL", f"{pfx}_signal": ""}
        if ro.rate_hz is not None:
            chs[f"{pfx}_rate_hz"], units[f"{pfx}_rate_hz"] = ro.rate_hz, "Hz"
        trigs, src = {f"{pfx}_ttl": "event_train"}, ((Path(t.video_path),) if t.video_path else ())
        return OpticalPropJobResult(
            "operant",
            ro,
            _write_csv(t.output_csv, ro.times_s, chs, units, trigs, src),
            camera_id=t.camera_id,
            units=units,
            triggers=trigs,
        )
