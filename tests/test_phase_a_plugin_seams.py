"""Unit and integration tests for Phase A (A1–A6) Plugin API v2 headless seams."""

from __future__ import annotations

import json
from collections.abc import Callable
from fractions import Fraction
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import av
import numpy as np
import pytest

from avialsync.core import source as source_module
from avialsync.core.analyzer_api import (
    AnalyzerContext,
    AnalyzerResult,
    CameraAnalyzerInput,
    GeneratedTrackArtifact,
    OverlayEllipse,
    OverlayLayerSpec,
    OverlayPolyline,
    OverlayVector,
    PluginFrameOverlay,
    PropMotionProposal,
    VideoAnalyzerPlugin,
)
from avialsync.core.artifact_provenance import companion_path
from avialsync.core.artifacts import KINDS, get_kind
from avialsync.core.classical_csv_writer import (
    write_dlc_2d_csv,
    write_event_timeseries_csv,
    write_tracked_3d_csv,
)
from avialsync.core.commands import SetCameraROIsCommand
from avialsync.core.document import Document
from avialsync.core.errors import SourceOpenError
from avialsync.core.plugin_check import list_plugins
from avialsync.core.registry import LoaderRegistry, is_own_sidecar
from avialsync.core.rois import (
    CircleROI,
    PolygonROI,
    RectROI,
    ROISpec,
    ROIStore,
    WellGridROI,
    combined_arena_mask,
    is_roi_path,
    rasterize_roi,
    read_rois,
    roi_from_dict,
    roi_sidecar_path,
    roi_to_dict,
    write_rois,
)
from avialsync.core.session import SessionState
from avialsync.core.settings_schema import Setting
from avialsync.core.timeline import TimeMap
from avialsync.engine.analyzer_worker import VideoAnalyzerWorker
from avialsync.engine.display_pipeline import extract_native_greyscale
from avialsync.engine.pyav_reader import PyAVReader
from avialsync.loaders.aol_eks_loader import AOLEksLoader
from avialsync.loaders.csv_loader import CSVLoader
from avialsync.loaders.tracking_loader import TrackingLoader


def _write_test_rgb_video(
    path: Path,
    *,
    width: int = 130,
    height: int = 96,
    frame_count: int = 12,
    fps: int = 30,
) -> Path:
    """Encode an 8-bit video with unaligned width to exercise C-contiguity & seeking."""
    container = av.open(str(path), mode="w")
    try:
        stream = container.add_stream("mpeg4", rate=fps)
        stream.width = width
        stream.height = height
        stream.pix_fmt = "yuv420p"
        tb = Fraction(1, fps)
        stream.time_base = tb
        stream.codec_context.time_base = tb
        stream.codec_context.gop_size = 4
        for idx in range(frame_count):
            img = np.zeros((height, width, 3), dtype=np.uint8)
            img[:, :, 0] = (idx * 20) % 256
            img[10:30, 20:50, :] = min(255, 40 + idx * 15)
            frame = av.VideoFrame.from_ndarray(img, format="rgb24")
            frame.pts = idx
            for packet in stream.encode(frame):
                container.mux(packet)
        for packet in stream.encode():
            container.mux(packet)
    finally:
        container.close()
    return path


def _write_test_12bit_grey_video(
    path: Path,
    *,
    width: int = 128,
    height: int = 64,
    frame_count: int = 6,
    fps: int = 20,
) -> Path:
    """Encode a lossless 12-bit greyscale video preserving >256 distinct intensity counts."""
    container = av.open(str(path), mode="w")
    try:
        stream = container.add_stream("ffv1", rate=fps)
        stream.width = width
        stream.height = height
        stream.pix_fmt = "gray12le"
        tb = Fraction(1, fps)
        stream.time_base = tb
        stream.codec_context.time_base = tb
        ramp = np.linspace(0, 4095, width * height, dtype=np.uint16).reshape((height, width))
        for idx in range(frame_count):
            plane = np.clip(ramp + idx * 7, 0, 4095).astype(np.uint16)
            frame = av.VideoFrame.from_ndarray(plane, format="gray12le")
            frame.pts = idx
            for packet in stream.encode(frame):
                container.mux(packet)
        for packet in stream.encode():
            container.mux(packet)
    finally:
        container.close()
    return path


# ── A1: PyAVReader.iter_frames & extract_native_greyscale ────────────


def test_iter_frames_8bit_greyscale_rgb_slice_step_and_zero_cache_pollution(
    tmp_path: Path,
) -> None:
    video = _write_test_rgb_video(tmp_path / "cam_unaligned.mp4", width=130, height=96)
    with PyAVReader(video) as reader:
        assert len(reader._cache) == 0

        grey_items = list(reader.iter_frames(start_index=2, stop_index=10, step=3))
        assert [idx for idx, _t, _arr in grey_items] == [2, 5, 8]
        assert len(reader._cache) == 0, "iter_frames must never pollute or thrash _cache"

        for idx, t_s, arr in grey_items:
            assert t_s == pytest.approx(reader.time_at_index(idx))
            assert arr.shape == (96, 130)
            assert arr.dtype == np.uint8
            assert arr.flags["C_CONTIGUOUS"]

        rgb_items = list(
            reader.iter_frames(start_index=5, stop_index=8, step=1, native_greyscale=False)
        )
        assert [idx for idx, _t, _arr in rgb_items] == [5, 6, 7]
        assert len(reader._cache) == 0
        for _idx, _t_s, rgb in rgb_items:
            assert rgb.shape == (96, 130, 3)
            assert rgb.dtype == np.uint8
            assert rgb.flags["C_CONTIGUOUS"]

        assert list(reader.iter_frames(start_index=9, stop_index=4)) == []
        with pytest.raises(SourceOpenError, match="step"):
            list(reader.iter_frames(step=0))


def test_extract_native_greyscale_preserves_12bit_dynamic_range(tmp_path: Path) -> None:
    video = _write_test_12bit_grey_video(tmp_path / "cam12.mkv", width=128, height=64)
    with PyAVReader(video) as reader:
        raw_frame = reader.frame_at_index(0)
        direct = extract_native_greyscale(raw_frame)
        assert direct.dtype == np.uint16
        assert direct.shape == (64, 128)
        assert direct.flags["C_CONTIGUOUS"]
        assert len(np.unique(direct)) > 1000
        assert int(direct.max()) == 4095

        streamed = list(reader.iter_frames(start_index=1, stop_index=4, native_greyscale=True))
        assert [idx for idx, _t, _arr in streamed] == [1, 2, 3]
        for _idx, _t_s, plane in streamed:
            assert plane.dtype == np.uint16
            assert plane.flags["C_CONTIGUOUS"]
            assert len(np.unique(plane)) > 1000


# ── A3: Headless ROIs, WellGridROI, rasterization & _avialroi.toml ───


def test_roi_rasterization_well_grid_and_combined_arena_mask() -> None:
    shape = (100, 120)
    rect = RectROI("r1", "Box", x=10.0, y=20.0, width=30.0, height=40.0, role="arena")
    poly_rect = PolygonROI(
        "p1",
        "PolyBox",
        vertices=((10.0, 20.0), (40.0, 20.0), (40.0, 60.0), (10.0, 60.0)),
        role="zone",
    )
    rect_mask = rasterize_roi(rect, shape)
    poly_mask = rasterize_roi(poly_rect, shape)
    assert rect_mask.shape == shape and rect_mask.dtype == bool
    assert int(rect_mask.sum()) == 30 * 40
    assert np.array_equal(rect_mask, poly_mask)

    circle = CircleROI("c1", "Post", cx=25.0, cy=40.0, radius=5.0, role="exclusion")
    circle_mask = rasterize_roi(circle, shape)
    assert circle_mask[40, 25]
    assert not circle_mask[0, 0]

    combined = combined_arena_mask([rect, circle], shape)
    assert int(combined.sum()) == int(rect_mask.sum()) - int((rect_mask & circle_mask).sum())
    assert not combined[40, 25]

    # Exclusion-only starts from full frame and subtracts exclusion.
    excl_only = combined_arena_mask([circle], shape)
    assert int(excl_only.sum()) == (100 * 120) - int(circle_mask.sum())

    grid = WellGridROI(
        "plate",
        "Plate",
        rows=2,
        cols=3,
        corners=((0.0, 0.0), (120.0, 0.0), (120.0, 80.0), (0.0, 80.0)),
        well_radius_fraction=0.40,
        role="arena",
    )
    wells = grid.well_circles()
    assert [w.label for w in wells] == ["A1", "A2", "A3", "B1", "B2", "B3"]
    assert wells[0].cx == pytest.approx(20.0)
    assert wells[0].cy == pytest.approx(20.0)
    assert wells[5].cx == pytest.approx(100.0)
    assert wells[5].cy == pytest.approx(60.0)
    grid_mask = rasterize_roi(grid, shape)
    for w in wells:
        assert grid_mask[int(round(w.cy)), int(round(w.cx))]


def test_roi_store_sidecars_commands_and_session_persistence(tmp_path: Path) -> None:
    rois: tuple[ROISpec, ...] = (
        RectROI("arena", "Open Field", 12.5, 15.0, 200.0, 180.0, role="arena"),
        CircleROI("led", "Cue LED", 30.0, 25.0, 8.5, role="operant"),
        PolygonROI("arm", "North Arm", ((40.0, 10.0), (60.0, 10.0), (50.0, 45.0)), role="zone"),
        WellGridROI(
            "wells",
            "6-well",
            rows=2,
            cols=3,
            corners=((10.0, 10.0), (130.0, 12.0), (128.0, 92.0), (12.0, 90.0)),
            well_radius_fraction=0.42,
            role="arena",
        ),
    )
    for item in rois:
        assert roi_from_dict(roi_to_dict(item)) == item

    video_path = tmp_path / "cam0.mp4"
    video_path.write_bytes(b"stub")
    expected_sidecar = tmp_path / "cam0_mp4_avialroi.toml"
    assert roi_sidecar_path(video_path) == expected_sidecar
    assert is_roi_path(expected_sidecar)
    assert is_own_sidecar(expected_sidecar)
    assert get_kind("roi").target_for(video_path) == expected_sidecar

    written = write_rois(video_path, rois)
    assert written == expected_sidecar
    assert read_rois(video_path) == rois

    store = ROIStore()
    store.set_camera("cam0", rois)
    assert store.for_camera("cam0") == rois
    assert "cam0" in store.all_cameras()

    state = SessionState(rois=store.to_dict())
    session_file = tmp_path / "trial.avv"
    state.save(session_file)
    restored_state = SessionState.load(session_file)
    restored_store = ROIStore()
    restored_store.load(restored_state.rois)
    assert restored_store.for_camera("cam0") == rois

    # Legacy session payload without "rois" loads cleanly as empty dict.
    legacy = SessionState.from_dict({"version": 15})
    assert legacy.rois == {}

    # Undo/redo via SetCameraROIsCommand on a lightweight target.
    class _ROITarget:
        def __init__(self) -> None:
            self.by_cam: dict[str, tuple[Any, ...]] = {}

        def set_camera_rois(self, camera_id: str, updated: tuple[Any, ...]) -> None:
            self.by_cam[camera_id] = updated

    target = _ROITarget()
    doc = Document()
    cmd = SetCameraROIsCommand("cam0", before=(), after=rois)
    doc.execute(cmd, target)  # type: ignore[arg-type]
    assert target.by_cam["cam0"] == rois
    assert doc.undo(target) is True  # type: ignore[arg-type]
    assert target.by_cam["cam0"] == ()
    assert doc.redo(target) is True  # type: ignore[arg-type]
    assert target.by_cam["cam0"] == rois


# ── A5/A6: Classical CSV writers & loader round-trips ────────────────


def test_write_dlc_2d_csv_single_and_multi_animal_round_trip(tmp_path: Path) -> None:
    assert {
        "roi",
        "classical-tracking-2d",
        "classical-tracking-3d",
        "optical-events",
    } <= set(KINDS)

    # Single-animal 3-row DLC CSV with a non-finite frame preserving 1:1 row indexing.
    snout = np.array(
        [[10.5, 20.25, 0.98], [np.nan, np.nan, 0.0], [15.0, 24.5, 0.91], [18.0, 26.0, 0.95]],
        dtype=np.float64,
    )
    single_csv = write_dlc_2d_csv(
        tmp_path / "single_track.csv",
        scorer="avialsync_classical",
        frame_count=4,
        tracks={"snout": snout},
    )
    assert companion_path(single_csv).is_file()
    raw_lines = single_csv.read_text(encoding="utf-8").strip().splitlines()
    assert len(raw_lines) == 3 + 4
    assert raw_lines[4] == "1,,,"

    loader = TrackingLoader()
    assert loader.can_open(single_csv) == 1.0
    loader.open(single_csv, {"fps": 20.0})
    times, xs = next(loader.read_chunks("snout_x"))
    assert len(times) == 4
    assert np.isnan(xs[1]) and xs[0] == pytest.approx(10.5) and xs[2] == pytest.approx(15.0)

    # Multi-animal 4-row maDLC CSV.
    ind1 = np.array([[1.0, 2.0, 0.9], [3.0, 4.0, 0.85]], dtype=np.float64)
    ind2 = np.array([[50.0, 60.0, 0.92], [52.0, 61.0, 0.88]], dtype=np.float64)
    multi_csv = write_dlc_2d_csv(
        tmp_path / "multi_track.csv",
        scorer="avialsync_classical",
        frame_count=2,
        tracks={"fly1:centroid": ind1, ("fly2", "centroid"): ind2},
        individuals=("fly1", "fly2"),
        bodyparts=("centroid",),
    )
    ma_loader = TrackingLoader()
    assert ma_loader.can_open(multi_csv) == 1.0
    ma_loader.open(multi_csv, {"fps": 50.0})
    schema = ma_loader.pose_schema()
    assert schema is not None
    assert {pt.individual for pt in schema.points} == {"fly1", "fly2"}


def test_write_tracked_3d_and_event_timeseries_csv_round_trip(tmp_path: Path) -> None:
    frames = np.array([0, 1, 2], dtype=np.int64)
    times = np.array([0.0, 0.05, 0.10], dtype=np.float64)
    pts_3d = {"centroid": np.array([[1.0, 2.0, 3.0], [np.nan, np.nan, np.nan], [4.0, 5.0, 6.0]])}
    csv_3d = write_tracked_3d_csv(
        tmp_path / "track3d.csv",
        frames,
        times,
        pts_3d,
        derived={"speed": np.array([0.0, np.nan, 12.5])},
        linear_unit="mm",
        derived_units={"speed": "mm/s"},
    )
    eks = AOLEksLoader()
    assert eks.can_open(csv_3d) >= 0.85
    eks.open(csv_3d, {"fps": 20.0})
    ch_names = {c.name: c.unit for c in eks.channels()}
    assert ch_names["centroid_x"] == "mm"

    events_csv = write_event_timeseries_csv(
        tmp_path / "operant_events.csv",
        times_s=np.array([0.0, 0.1, 0.2, 0.3]),
        channels={"cue_led_ttl": np.array([0.0, 1.0, 1.0, 0.0])},
        units={"cue_led_ttl": "TTL"},
        triggers={"cue_led_ttl": "sparse_events"},
    )
    companion = json.loads(companion_path(events_csv).read_text(encoding="utf-8"))
    assert companion["channel_triggers"] == {"cue_led_ttl": "sparse_events"}
    csv_loader = CSVLoader()
    csv_loader.open(events_csv, {})
    chunks = list(csv_loader.read_chunks("cue_led_ttl"))
    t_all = np.concatenate([t for t, _v in chunks])
    v_all = np.concatenate([v for _t, v in chunks])
    assert np.allclose(t_all, [0.0, 0.1, 0.2, 0.3])
    assert np.allclose(v_all, [0.0, 1.0, 1.0, 0.0])


# ── A2/A4: VideoAnalyzerPlugin registry, plugin_check & worker ───────


class _DemoAnalyzer(VideoAnalyzerPlugin):
    @classmethod
    def display_name(cls) -> str:
        return "Demo Motion Analyzer"

    @classmethod
    def plugin_id(cls) -> str:
        return "demo_motion"

    @classmethod
    def settings(cls) -> tuple[Setting, ...]:
        return (Setting("threshold", "Threshold", "Intensity threshold", 15, int),)

    @classmethod
    def overlay_layers(cls) -> tuple[OverlayLayerSpec, ...]:
        return (
            OverlayLayerSpec(
                overlay_id="plugin.demo.detections",
                label="Demo detections",
                description="Synthetic test overlay layer.",
            ),
        )

    def analyze(
        self,
        context: AnalyzerContext,
        progress: Callable[[int, str], None],
        is_cancelled: Callable[[], bool],
    ) -> AnalyzerResult:
        progress(25, "Scanning frames")
        if is_cancelled():
            return AnalyzerResult(summary="Cancelled")
        frame_overlay = PluginFrameOverlay(
            ellipses=(OverlayEllipse(cx=20.0, cy=30.0, major=12.0, minor=6.0, angle_rad=0.2),),
            polylines=(OverlayPolyline(points=((10.0, 10.0), (20.0, 30.0))),),
            vectors=(OverlayVector(x0=20.0, y0=30.0, x1=32.0, y1=30.0),),
        )
        cam_id = context.cameras[0].camera_id if context.cameras else "cam0"
        return AnalyzerResult(
            artifacts=(
                GeneratedTrackArtifact(path=Path("track.csv"), kind="classical-tracking-2d"),
            ),
            prop_proposals=(PropMotionProposal(prop_name="wheel1", kind="wheel", summary="ok"),),
            overlays={"plugin.demo.detections": {cam_id: {0: frame_overlay}}},
            summary="Tracked 1 camera",
        )


def test_analyzer_reexports_registry_discovery_and_plugin_check(tmp_path: Path) -> None:
    assert source_module.VideoAnalyzerPlugin is VideoAnalyzerPlugin
    assert source_module.AnalyzerContext is AnalyzerContext
    assert source_module.OverlayLayerSpec is OverlayLayerSpec

    dropin_pkg = tmp_path / "plugins" / "demo_analyzer_pkg"
    dropin_pkg.mkdir(parents=True)
    (dropin_pkg / "__init__.py").write_text(
        "from .impl import DropInAnalyzer\n__all__ = ['DropInAnalyzer']\n",
        encoding="utf-8",
    )
    (dropin_pkg / "impl.py").write_text(
        "from avialsync.core.analyzer_api import (\n"
        "    AnalyzerResult, OverlayLayerSpec, VideoAnalyzerPlugin,\n"
        ")\n\n"
        "class DropInAnalyzer(VideoAnalyzerPlugin):\n"
        "    @classmethod\n"
        "    def display_name(cls) -> str:\n"
        "        return 'Drop-In Classical Analyzer'\n"
        "    @classmethod\n"
        "    def overlay_layers(cls):\n"
        "        return (OverlayLayerSpec('plugin.dropin', 'Drop-in layer'),)\n"
        "    def analyze(self, context, progress, is_cancelled):\n"
        "        return AnalyzerResult(summary='ok')\n",
        encoding="utf-8",
    )

    registry = LoaderRegistry(plugin_dirs=[tmp_path / "plugins"])
    assert registry.plugin_errors == []
    analyzer_names = {cls.display_name() for cls in registry.analyzers()}
    assert "Drop-In Classical Analyzer" in analyzer_names
    assert all(not issubclass(cls, VideoAnalyzerPlugin) for cls in registry.loaders())

    report = list_plugins(registry)
    assert report.ok
    assert any("analyzer: Drop-In Classical Analyzer" in line for line in report.lines)

    # Entry-point isolation: an analyzer entry point lands in _analyzers, never _loaders.
    ep = MagicMock()
    ep.name = "demo_ep"
    ep.value = "demo_pkg:DemoAnalyzer"
    ep.load.return_value = _DemoAnalyzer
    with patch("avialsync.core.registry.entry_points", return_value=[ep]):
        ep_registry = LoaderRegistry(plugin_dirs=[])
        ep_registry.ensure_discovered()
        assert _DemoAnalyzer in ep_registry.analyzers()
        assert _DemoAnalyzer not in ep_registry._loaders


def test_video_analyzer_worker_progress_completion_cancel_and_error() -> None:
    cam = CameraAnalyzerInput(
        camera_id="cam0",
        label="Cam 0",
        media_path=Path("cam0.mp4"),
        frame_times=np.array([0.0, 0.05], dtype=np.float64),
        time_map=TimeMap(),
    )
    ctx = AnalyzerContext(cameras=(cam,), settings={"threshold": 20})

    worker = VideoAnalyzerWorker(_DemoAnalyzer, ctx)
    progress_log: list[tuple[int, str]] = []
    results: list[AnalyzerResult] = []
    worker.progress.connect(lambda pct, msg: progress_log.append((pct, msg)))
    worker.finished.connect(results.append)
    worker.run()
    assert len(results) == 1
    assert results[0].summary == "Tracked 1 camera"
    assert progress_log[0] == (25, "Scanning frames")
    assert progress_log[-1][0] == 100

    # Pre-run cancellation emits cancelled and does not emit finished.
    cancel_worker = VideoAnalyzerWorker(_DemoAnalyzer(), ctx)
    cancelled_calls: list[bool] = []
    finished_calls: list[object] = []
    cancel_worker.cancelled.connect(lambda: cancelled_calls.append(True))
    cancel_worker.finished.connect(finished_calls.append)
    cancel_worker.cancel()
    assert cancel_worker.is_cancelled()
    cancel_worker.run()
    assert cancelled_calls == [True]
    assert finished_calls == []

    # Failure emits error with the raised exception.
    class _FailingAnalyzer(VideoAnalyzerPlugin):
        def analyze(self, context: Any, progress: Any, is_cancelled: Any) -> AnalyzerResult:
            raise RuntimeError("boom in analyzer")

    err_worker = VideoAnalyzerWorker(_FailingAnalyzer, ctx)
    errors: list[object] = []
    err_worker.error.connect(errors.append)
    err_worker.run()
    assert len(errors) == 1 and isinstance(errors[0], RuntimeError)
