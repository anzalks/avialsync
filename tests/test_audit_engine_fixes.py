"""Regression tests for engine audit fixes (Slice 2)."""

from __future__ import annotations

import os
import threading
from collections.abc import Iterator
from fractions import Fraction
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest

from avialsync.core import dlc_export
from avialsync.core.channel_reader import MappedChannelReader
from avialsync.core.dlc_export import LabeledFrame
from avialsync.core.errors import SourceOpenError, SyncEvidenceError
from avialsync.core.pyramid import PyramidBuilder, PyramidReader
from avialsync.core.source import ChannelInfo
from avialsync.core.timeline import MasterClock, TimeMap
from avialsync.core.triggers import TriggerKind
from avialsync.engine.changes_export_worker import ChangesExportWorker, RetrainingJob
from avialsync.engine.display_pipeline import (
    DisplayLevels,
    auto_levels_for_frame,
    to_display_array,
)
from avialsync.engine.drop_worker import DropScanWorker
from avialsync.engine.export_worker import (
    DataExportWorker,
    ReaderReference,
    RegionStatsWorker,
    VideoClipWorker,
)
from avialsync.engine.importer import ImportWorker
from avialsync.engine.player import Player
from avialsync.engine.proxy import ProxyWorker, needs_proxy, proxy_path_for
from avialsync.engine.pyav_reader import PyAVReader
from avialsync.engine.segmented_media import (
    MAX_OPEN_SEGMENTS,
    Segment,
    SegmentedReader,
    write_manifest,
)
from avialsync.engine.stimulus_grid_worker import _iter_continuous_segments
from avialsync.engine.sync_evidence import EventEvidenceSpec
from avialsync.engine.sync_worker import SyncWorker
from avialsync.engine.transcode import encode_video


def _make_tiny_video(path: Path, count: int = 4) -> Path:
    frames = [
        (np.full((16, 16, 3), idx * 40 % 255, dtype=np.uint8), idx / 10.0) for idx in range(count)
    ]
    encode_video(path, frames, rate=Fraction(10, 1))
    return path


def test_import_worker_cancel_signal_loader_close_and_empty_source(tmp_path: Path) -> None:
    src = tmp_path / "data.dat"
    src.write_text("payload", encoding="utf-8")
    closed_events: list[str] = []

    class _ChannelLoader:
        worker_ref: ImportWorker | None = None

        def open(self, _path: Path, _config: dict[str, Any]) -> None:
            pass

        def close(self) -> None:
            closed_events.append("closed")

        def channels(self) -> list[ChannelInfo]:
            return [
                ChannelInfo("empty_first", "", "Float64", None),
                ChannelInfo("real_second", "", "Float64", None),
            ]

        def read_chunks(self, channel: str) -> Iterator[tuple[np.ndarray, np.ndarray]]:
            if channel == "empty_first":
                return
            yield np.array([1.0, 2.0, 3.0]), np.array([10.0, 20.0, 30.0])
            if self.worker_ref is not None:
                self.worker_ref.cancel()
            yield np.array([4.0, 5.0]), np.array([40.0, 50.0])

        def is_frame_indexed(self) -> bool:
            return False

    # Normal run: channel 0 is empty, channel 1 supplies rows and bounds, close() runs.
    worker = ImportWorker(src, {}, _ChannelLoader)
    finished: list[tuple[Any, ...]] = []
    worker.finished.connect(lambda *args: finished.append(args))
    worker.run()
    assert len(finished) == 1
    assert finished[0][3] == pytest.approx((1.0, 5.0))
    assert finished[0][4].import_report.rows_parsed == 5
    assert closed_events == ["closed"]

    # Mid-read cancellation emits cancelled and still closes loader.
    src2 = tmp_path / "data2.dat"
    src2.write_text("payload2", encoding="utf-8")
    closed_events.clear()
    cancel_worker = ImportWorker(src2, {}, _ChannelLoader)
    _ChannelLoader.worker_ref = cancel_worker
    cancelled: list[int] = []
    cancel_worker.cancelled.connect(lambda: cancelled.append(1))
    try:
        cancel_worker.run()
    finally:
        _ChannelLoader.worker_ref = None
    assert cancelled == [1]
    assert closed_events == ["closed"]

    # All-empty channels emit error instead of committing an empty cache.
    class _EmptyLoader(_ChannelLoader):
        def read_chunks(self, _channel: str) -> Iterator[tuple[np.ndarray, np.ndarray]]:
            if False:
                yield np.empty(0), np.empty(0)

    src3 = tmp_path / "empty.dat"
    src3.write_text("payload3", encoding="utf-8")
    empty_worker = ImportWorker(src3, {}, _EmptyLoader)
    errors: list[str] = []
    empty_worker.error.connect(errors.append)
    empty_worker.run()
    assert errors and "No samples found" in errors[0]


def test_needs_proxy_virtual_paths_and_worker_cancel_signals(tmp_path: Path) -> None:
    nwb = tmp_path / "session.nwb"
    nwb.write_bytes(b"nwb")
    virtual = nwb / "acquisition" / "FaceCam"
    assert needs_proxy(virtual) is True

    pp = proxy_path_for(virtual)
    pp.write_bytes(b"proxy")
    future = nwb.stat().st_mtime + 10.0
    os.utime(pp, (future, future))
    assert needs_proxy(virtual) is False

    vid = _make_tiny_video(tmp_path / "clip.mp4", count=6)
    pw = ProxyWorker(vid, destination=tmp_path / "clip_proxy.mp4")
    pw.cancel()
    p_cancelled: list[int] = []
    pw.cancelled.connect(lambda: p_cancelled.append(1))
    pw.run()
    assert p_cancelled == [1]

    from avialsync.core.registry import LoaderRegistry

    folder = tmp_path / "drop_dir"
    folder.mkdir()
    (folder / "a.txt").write_text("x", encoding="utf-8")
    dw = DropScanWorker([folder], LoaderRegistry())
    dw.cancel()
    d_cancelled: list[int] = []
    dw.cancelled.connect(lambda: d_cancelled.append(1))
    dw.run()
    assert d_cancelled == [1]


class _FakeSignal:
    def connect(self, _cb: Any) -> None:
        pass


class _FakeVideoGrid:
    def __init__(self) -> None:
        self.panes: list[Any] = []
        self.displayed_panes_changed = _FakeSignal()

    def visible_panes(self) -> list[Any]:
        return []

    def set_master_time(self, _t: float) -> None:
        pass


class _FakePlotPane:
    def __init__(self) -> None:
        self.playing = False
        self.scrubbing = False
        self.channels: list[Any] = []

    def set_playing(self, playing: bool) -> None:
        self.playing = playing

    def set_scrubbing(self, scrubbing: bool) -> None:
        self.scrubbing = scrubbing

    def set_cursor(self, _t: float, immediate: bool = False) -> None:
        del immediate


class _FakeTransport:
    def __init__(self, bounds: tuple[float, float] = (0.0, 10.0)) -> None:
        self.bounds = bounds
        self.playing = False
        self.time = 0.0
        self.warp = None
        self.play_toggled = _FakeSignal()
        self.seek_requested = _FakeSignal()
        self.rate_changed = _FakeSignal()
        self.direction_changed = _FakeSignal()
        self.frame_step_requested = _FakeSignal()
        self.ab_loop_changed = _FakeSignal()

    def set_playing(self, playing: bool) -> None:
        self.playing = playing

    def set_time(self, t: float) -> None:
        self.time = t


def test_player_end_of_bounds_ab_loop_at_bounds_and_reset() -> None:
    clock = MasterClock()
    clock.set_bounds(0.0, 10.0)
    grid = _FakeVideoGrid()
    plot = _FakePlotPane()
    transport = _FakeTransport((0.0, 10.0))
    player = Player(clock, grid, plot, transport)  # type: ignore[arg-type]

    # 1. reset() clears transport and plot_pane playing state.
    player.set_playing(True)
    assert plot.playing and transport.playing
    player.reset()
    assert not plot.playing and not transport.playing and not clock.state.playing

    # 2. Hitting bounds[1] without A/B loop syncs transport & plot_pane to paused.
    player.seek(9.0)
    player.set_playing(True)
    clock._last_monotonic = 0.0
    import avialsync.engine.player as player_mod

    orig_now = player_mod._now
    try:
        player_mod._now = lambda: 2.0
        player._on_tick()
        assert not clock.state.playing
        assert not transport.playing and not plot.playing

        # 3. With A/B loop ending right at bounds[1] == 10.0, playback wraps and keeps playing!
        player.set_ab_loop(2.0, 10.0)
        player.seek(9.0)
        player.set_playing(True)
        clock._last_monotonic = 2.0
        player_mod._now = lambda: 4.0
        player._on_tick()
        assert clock.state.playing
        assert transport.playing and plot.playing
        assert clock.state.t == pytest.approx(2.0)
    finally:
        player_mod._now = orig_now


def test_segmented_reader_caps_open_containers_and_retraining_reads_segments(
    tmp_path: Path,
) -> None:
    seg_count = MAX_OPEN_SEGMENTS + 3
    segments: list[Segment] = []
    for idx in range(seg_count):
        seg_path = _make_tiny_video(tmp_path / f"part_{idx}.mp4", count=3)
        segments.append(Segment(str(seg_path), 0, 3, start=float(idx)))
    manifest = tmp_path / "joined.segments.json"
    write_manifest(manifest, segments)

    with SegmentedReader(manifest) as reader:
        for idx in range(seg_count):
            frame = reader.frame_at_index(idx * 3)
            assert frame.width == 16
            assert len(reader._open) <= MAX_OPEN_SEGMENTS

    # RetrainingJob with virtual video path + segmented media_path exports PNGs cleanly.
    out_bundle = tmp_path / "dlc_bundle"
    job = RetrainingJob(
        target=out_bundle,
        video=tmp_path / "virtual_joined" / "FaceCam",
        media_path=manifest,
        video_stem="FaceCam",
        scorer="Avial",
        bodyparts=["nose"],
        frames=[LabeledFrame(frame=4, positions={"nose": (5.0, 6.0)})],
    )
    worker = ChangesExportWorker([job])
    results: list[list[str]] = []
    errors: list[str] = []
    worker.finished.connect(results.append)
    worker.error.connect(errors.append)
    worker.run()
    assert not errors and len(results) == 1
    assert (out_bundle / "labeled-data" / "FaceCam" / dlc_export.image_name(4)).is_file()


def test_display_pipeline_float32_and_fallback_high_depth_greyscale() -> None:
    class _FloatGreyFrame:
        format = SimpleNamespace(
            name="grayf32le",
            components=[SimpleNamespace(bits=32)],
        )

        def to_ndarray(self, format: str = "rgb24") -> np.ndarray:
            assert format == "grayf32le"
            return np.linspace(0.1, 0.9, 64, dtype=np.float32).reshape(8, 8)

    fframe = _FloatGreyFrame()
    levels = auto_levels_for_frame(fframe, step=1)
    assert 0.05 <= levels.black < levels.white <= 0.95
    arr, is_grey = to_display_array(fframe, DisplayLevels(black=0.1, white=0.9, gamma=1.2))
    assert is_grey and arr.dtype == np.uint8 and arr.shape == (8, 8)
    assert int(arr[0, 0]) == 0 and int(arr[-1, -1]) == 255

    class _UnsupportedPixFmtGreyFrame:
        format = SimpleNamespace(
            name="gray12be",
            components=[SimpleNamespace(bits=12)],
        )

        def to_ndarray(self, format: str = "rgb24") -> np.ndarray:
            if format == "gray12be":
                raise ValueError("Unsupported pixel format gray12be")
            assert format == "gray16le"
            return np.linspace(1000, 60000, 64, dtype=np.uint16).reshape(8, 8)

    uframe = _UnsupportedPixFmtGreyFrame()
    ulevels = auto_levels_for_frame(uframe, step=1)
    uarr, ugrey = to_display_array(uframe, ulevels)
    assert ugrey and uarr.dtype == np.uint8 and uarr.flags["C_CONTIGUOUS"]


def test_pyav_reader_closes_container_on_init_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vid = _make_tiny_video(tmp_path / "ok.mp4", count=3)
    closed: list[int] = []
    real_open = __import__("av").open

    class _TrackedContainer:
        def __init__(self, inner: Any) -> None:
            self._inner = inner

        @property
        def streams(self) -> Any:
            return self._inner.streams

        def close(self) -> None:
            closed.append(1)
            self._inner.close()

    monkeypatch.setattr("av.open", lambda p: _TrackedContainer(real_open(p)))
    monkeypatch.setattr(
        PyAVReader,
        "_known_table",
        lambda _self, _tb: (_ for _ in ()).throw(RuntimeError("boom")),
    )
    with pytest.raises(SourceOpenError, match="Cannot read video timestamps"):
        PyAVReader(vid)
    assert closed == [1]


def test_streaming_segments_export_cancellation_and_sync_zero_interval_guard(
    tmp_path: Path,
) -> None:
    pulled_chunks: list[int] = []

    class _StreamingReader:
        def iter_raw_chunks_with_gaps(self) -> Iterator[tuple[np.ndarray, np.ndarray, np.ndarray]]:
            for idx in range(4):
                pulled_chunks.append(idx)
                t = np.array([idx * 2.0, idx * 2.0 + 1.0])
                v = np.array([0.0, 1.0])
                g = np.array([False, False])
                yield t, v, g

    seg_iter = _iter_continuous_segments(_StreamingReader(), threading.Event(), False, None)
    first_seg = next(seg_iter)
    # Only the first chunk was pulled to prime the segment; chunks 1..3 are still lazy!
    assert pulled_chunks == [0]
    collected = list(first_seg)
    assert len(collected) == 4 and pulled_chunks == [0, 1, 2, 3]

    # Export workers emit cancelled cleanly when cancel() is set.
    pdir = tmp_path / "pyr"
    pdir.mkdir()
    PyramidBuilder(pdir, "sig").build_and_save(
        np.arange(20, dtype=np.float64), np.arange(20, dtype=np.float64)
    )
    mapped = MappedChannelReader(PyramidReader(pdir, "sig"), TimeMap(), str(tmp_path / "s.csv"))
    ref = ReaderReference.from_reader(mapped)
    try:
        dw = DataExportWorker([ref], 0.0, 10.0, tmp_path / "out.csv")
        dw.cancel()
        d_can: list[int] = []
        dw.cancelled.connect(lambda: d_can.append(1))
        dw.run()
        assert d_can == [1]

        rw = RegionStatsWorker(1, [ref], 0.0, 10.0)
        rw.cancel()
        r_can: list[int] = []
        rw.cancelled.connect(lambda: r_can.append(1))
        rw.run()
        assert r_can == [1]
    finally:
        mapped.source_reader.close()
        if ref._pin is not None:
            ref._pin.close()

    vid = _make_tiny_video(tmp_path / "trim_src.mp4", count=4)
    vw = VideoClipWorker([(str(vid), 0.0, 0.2, tmp_path / "trim_out.mp4")])
    vw.cancel()
    v_can: list[int] = []
    vw.cancelled.connect(lambda: v_can.append(1))
    vw.run()
    assert v_can == [1]

    # SyncWorker._require_exact_evidence rejects zero-median target intervals cleanly.
    ref_spec = EventEvidenceSpec(
        source_id="daq",
        times=np.array([0.0, 0.1, 0.2, 0.3]),
        kind=TriggerKind.FRAME_STROBE,
        clock_id="daq_clk",
        strobe_for="cam_clk",
    )
    tgt_spec = EventEvidenceSpec(
        source_id="cam.mp4",
        times=np.array([0.0, 0.0, 0.0, 0.1]),
        kind=TriggerKind.SPARSE_EVENTS,
        clock_id="cam_clk",
        is_video_time_axis=True,
    )
    sw = SyncWorker(ref_spec, tgt_spec, mode="exact_index")
    with pytest.raises(SyncEvidenceError, match="monotonically"):
        sw._require_exact_evidence(ref_spec.times, tgt_spec.times)
