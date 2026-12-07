"""Regression tests for loader audit fixes (H-01, H-04, H-05, H-14.11, M-12)."""

from __future__ import annotations

import datetime as dt
from pathlib import Path

import av
import h5py
import neo
import numpy as np
import pytest
import quantities as pq
import tifffile

from avialsync.core.errors import (
    FileUnreadableError,
    NonMonotonicTimeError,
    SourceOpenError,
)
from avialsync.loaders.aol_camera_join import (
    CameraSegment,
    _join,
    _JoinCache,
    find_recordings,
)
from avialsync.loaders.aol_eks_loader import AOLEksLoader
from avialsync.loaders.aol_encoder_loader import AOLEncoderLoader
from avialsync.loaders.aol_metric_loader import AOLMetricLoader
from avialsync.loaders.aol_microscope_trial import MicroscopeTrial, read_trial
from avialsync.loaders.aol_session_loader import build_manifest
from avialsync.loaders.aol_trial_matching import derive_utc_offset, first_frame_stamp
from avialsync.loaders.aol_trial_stimulus import read_stimulus
from avialsync.loaders.csv_loader import CSVLoader
from avialsync.loaders.imaging_loader import HDF5ImagingLoader, TIFFImagingLoader
from avialsync.loaders.joined_parts import JoinedTimeSeriesSource, loader_name, part_stamp
from avialsync.loaders.neo_loader import NeoLoader
from avialsync.loaders.nwb_imaging import NWBImagingSource
from avialsync.loaders.nwb_in_place import in_place_series
from avialsync.loaders.nwb_loader import _chronological
from avialsync.loaders.nwb_roi_grid import NWBRoiGridSource
from avialsync.loaders.nwb_session import NWBSessionSource
from avialsync.loaders.tracking_loader import TrackingLoader
from avialsync.loaders.vicon_c3d_loader import ViconC3DLoader
from avialsync.loaders.vicon_session_loader import _video_metadata
from avialsync.loaders.video_standard import VideoStandardLoader
from tests.nwb_fixture import NWBSpec, write_nwb
from tests.util_pyav_fixtures import cfr_times, write_video


def test_aol_discovery_tolerates_unreadable_sibling_and_child_dirs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """H-01: unreadable sibling/child folders must never abort AOL scans with PermissionError."""
    base = tmp_path / "workspace"
    day_dir = base / "2026-09-03"
    exp_dir = day_dir / "experiment_1"
    trial_dir = exp_dir / "12-00-00"
    trial_dir.mkdir(parents=True)
    forbidden = base / "com.apple.launchd.secret"
    forbidden.mkdir(parents=True)

    orig_is_dir = Path.is_dir

    def guarded_is_dir(self: Path) -> bool:
        if "com.apple.launchd.secret" in str(self) and self != forbidden:
            raise PermissionError(13, "Permission denied", str(self))
        return orig_is_dir(self)

    monkeypatch.setattr(Path, "is_dir", guarded_is_dir)
    assert find_recordings([trial_dir], ()) == []


def test_aol_midnight_utc_offset_and_integer_second_stamps(tmp_path: Path) -> None:
    """H-14.11: derive_utc_offset handles midnight crossings and integer-second timing stamps."""
    day = dt.date(2026, 9, 3)
    # Controller in UTC+2 (+7200 s): 23:55 local (21:55 UTC) and 00:05 local next day (22:05 UTC).
    t1_utc = dt.datetime(2026, 9, 3, 21, 55, 0, tzinfo=dt.UTC).timestamp()
    t2_utc = dt.datetime(2026, 9, 3, 22, 5, 0, tzinfo=dt.UTC).timestamp()

    def _stub_trial(name: str, start_epoch: float) -> MicroscopeTrial:
        return MicroscopeTrial(
            folder=tmp_path / name,
            start_epoch=start_epoch,
            duration=10.0,
            roi_files=(),
            repeat=1,
            timepoints=10,
            lines=4,
            width=4,
            channels=1,
            frame_times=np.arange(10, dtype=np.float64),
            roi_frame_times=None,
            timing_source="test",
            warnings=(),
        )

    trials = [_stub_trial("23-55-00", t1_utc), _stub_trial("00-05-00", t2_utc)]
    assert derive_utc_offset(trials, day) == 7200

    # Integer-second stamp after a comment line works in both first_frame_stamp and build_manifest.
    session_dir = tmp_path / "aol_sess"
    session_dir.mkdir()
    write_video(session_dir / "FaceCam.mp4", frame_times=cfr_times(5))
    timing = session_dir / "FaceCam-relative times.txt"
    timing.write_text(
        "# frame ms wall_clock\n1 0.000 03-09-2026;23:55:00\n2 33.333 03-09-2026;23:55:00.033\n",
        encoding="utf-8",
    )
    expected_epoch = dt.datetime(2026, 9, 3, 23, 55, 0, tzinfo=dt.UTC).timestamp()
    assert first_frame_stamp(timing) == pytest.approx(expected_epoch)
    manifest = build_manifest(session_dir)
    assert manifest.anchor_date == "2026-09-03"
    assert manifest.camera_start_epochs["FaceCam"] == pytest.approx(expected_epoch)


def test_aol_microscope_trial_corrupt_line_clock_and_nan_stimulus(tmp_path: Path) -> None:
    """H-14.11: non-monotonic line_time falls back to uniform timing; NaN stimulus is ignored."""
    trial = tmp_path / "12-00-00"
    trial.mkdir()
    with h5py.File(trial / "RibbonScan_ROI_1_repeat_1_timepoints_4.mat", "w") as h5:
        h5.create_dataset("volume", data=np.zeros((1, 4, 2, 3), dtype=np.uint16))
    with h5py.File(trial / "params.mat", "w") as h5:
        h5.create_group("controller/aol_params")
        h5.create_dataset("timings/summary", data=np.array([2.0]))
        # Trailing zeros in line_time (8 = 4 * 1 * 2 entries, last entries drop back to 0).
        h5.create_dataset(
            "timings/timing_FIFO/line_time",
            data=np.array([100, 200, 300, 400, 500, 600, 0, 0], dtype=np.float64),
        )
        refs = h5.create_group("#refs#/stim")
        refs.create_dataset("EnableInFuncProtocol", data=np.array([1.0]))
        refs.create_dataset("Delay", data=np.array([0.5]))
        refs.create_dataset("PulseWidth", data=np.array([0.2]))
        refs.create_dataset("N_Stims", data=np.array([np.nan]))
        refs.create_dataset("Period", data=np.array([1.0]))

    parsed = read_trial(trial)
    assert np.all(np.diff(parsed.frame_times) > 0)
    assert parsed.roi_frame_times is None
    assert any("uniform trial timing" in w for w in parsed.warnings)
    assert read_stimulus(trial) is None


def test_aol_camera_join_missing_file_and_empty_window_errors(tmp_path: Path) -> None:
    """M-12 / H-14.11: missing segments and 0-frame join windows raise SourceOpenError."""
    missing = CameraSegment(tmp_path / "nope.mp4", tmp_path / "nope.txt", 0.0, 1.0)
    with pytest.raises(SourceOpenError):
        _JoinCache([missing])

    vid = tmp_path / "cam.mp4"
    write_video(vid, frame_times=cfr_times(4))
    timing = tmp_path / "cam-relative times.txt"
    timing.write_text("1 0.0\n2 33.3\n3 66.6\n4 100.0\n", encoding="utf-8")
    # Offset +5.0 puts all frames past trial length 1.0 -> 0 frames kept.
    seg = CameraSegment(vid, timing, start=0.0, length=1.0, offset=5.0)
    with pytest.raises(SourceOpenError, match="fall inside their trials"):
        _join([seg], tmp_path / "out.mkv", tmp_path / "out.csv", lambda _p: None)


def test_aol_encoder_loader_unreadable_file_raises_typed_error(tmp_path: Path) -> None:
    """M-12: unreadable encoder_log.txt raises FileUnreadableError instead of raw OSError."""
    with pytest.raises(FileUnreadableError):
        AOLEncoderLoader().open(tmp_path / "missing_encoder_log.txt", {})


def test_csv_loader_local_fixed_offset_tz_and_cross_batch_midnight(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """H-04: fixed-offset local tzinfo works with Polars and midnight unwraps across batches."""
    fixed_cest = dt.timezone(dt.timedelta(hours=2), name="CEST")

    class _FakeDateTime(dt.datetime):
        @classmethod
        def now(cls, tz: dt.tzinfo | None = None) -> _FakeDateTime:
            base = cls(2026, 6, 1, 12, 0, 0, tzinfo=fixed_cest)
            return base if tz is None else base.astimezone(tz)

        def astimezone(self, tz: dt.tzinfo | None = None) -> _FakeDateTime:
            target = fixed_cest if tz is None else tz
            converted = super().astimezone(target)
            return _FakeDateTime(
                converted.year,
                converted.month,
                converted.day,
                converted.hour,
                converted.minute,
                converted.second,
                converted.microsecond,
                tzinfo=target,
            )

    monkeypatch.setattr(dt, "datetime", _FakeDateTime)
    monkeypatch.setattr(Path, "is_symlink", lambda _self: False)

    dt_csv = tmp_path / "local_dt.csv"
    dt_csv.write_text(
        "time,val\n2026-06-01 12:00:00,1.0\n2026-06-01 12:00:01,bad_cell\n",
        encoding="utf-8",
    )
    loader = CSVLoader()
    loader.open(
        dt_csv,
        {
            "time_col": "time",
            "time_format": "%Y-%m-%d %H:%M:%S",
            "timezone": "local",
        },
    )
    assert loader._timezone_name() == "+02:00"
    chunks = list(loader.read_all_chunks())
    times = np.concatenate([c["val"][0] for c in chunks])
    vals = np.concatenate([c["val"][1] for c in chunks])
    assert len(times) == 2
    assert np.isnan(vals[1])

    # Cross-batch midnight rollover on time_of_day with batch_size=2.
    tod_csv = tmp_path / "midnight_tod.csv"
    tod_csv.write_text(
        "time,val\n23:59:58,1\n23:59:59,2\n00:00:00,3\n00:00:01,4\n",
        encoding="utf-8",
    )
    tod_loader = CSVLoader()
    tod_loader.open(
        tod_csv,
        {
            "time_col": "time",
            "time_format": "time_of_day",
            "anchor_date": "2026-06-01",
            "timezone": "local",
            "batch_size": 2,
        },
    )
    tod_times = np.concatenate([c["val"][0] for c in tod_loader.read_all_chunks()])
    assert np.all(np.diff(tod_times) == pytest.approx(1.0))


def test_neo_loader_rescales_khz_ms_and_dedups_event_edges(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """H-05: Neo AnalogSignal in kHz/ms and duplicate Event timestamps rescale & stay monotonic."""
    block = neo.Block()
    seg = neo.Segment()
    asig = neo.AnalogSignal(
        np.arange(20, dtype=np.float64).reshape(-1, 1),
        units="uV",
        t_start=500.0 * pq.ms,
        sampling_rate=2.0 * pq.kHz,
        name="LFP",
    )
    ev = neo.Event(
        times=np.array([100.0, 100.0, 200.0]) * pq.ms,
        labels=np.array(["1", "1", "1"]),
        name="Triggers",
    )
    seg.analogsignals.append(asig)
    seg.events.append(ev)
    block.segments.append(seg)

    closed_handles: list[bool] = []

    class _FakeIO:
        def read_block(self, lazy: bool = False) -> neo.Block:
            if lazy:
                raise TypeError("no lazy")
            return block

        def close(self) -> None:
            closed_handles.append(True)

    dummy = tmp_path / "rec.nix"
    dummy.write_bytes(b"nix")
    monkeypatch.setattr(neo.io, "get_io", lambda _p: _FakeIO())

    assert NeoLoader.can_open(dummy) == 1.0
    assert len(closed_handles) == 1

    loader = NeoLoader()
    loader.open(dummy, {})
    ch_info = loader.channels()[0]
    assert ch_info.rate_hz == pytest.approx(2000.0)
    sig_t, _ = next(loader.read_chunks(ch_info.name))
    assert sig_t[0] == pytest.approx(0.5)
    assert sig_t[1] - sig_t[0] == pytest.approx(0.0005)

    ev_loader = NeoLoader()
    ev_loader.open(dummy, {"events": True})
    ev_t, ev_v = next(ev_loader.read_chunks("TTL-1"))
    assert len(ev_t) == 4
    assert ev_t[0] == pytest.approx(0.1)
    assert ev_t[2] == pytest.approx(0.2)
    assert np.all(np.diff(ev_t) > 0)
    assert list(ev_v) == [1.0, 0.0, 1.0, 0.0]
    ev_loader.close()
    assert len(closed_handles) >= 2


def test_tracking_eks_metric_fps_validation_and_dlc_collected_data(tmp_path: Path) -> None:
    """H-14.11: DLC CollectedData training CSV is rejected and fps <= 0 raises SourceOpenError."""
    collected = tmp_path / "CollectedData_Scorer.csv"
    collected.write_text(
        "scorer,DLC,DLC\nbodyparts,nose,nose\ncoords,x,y\nlabeled-data/vid/img001.png,10.0,20.0\n",
        encoding="utf-8",
    )
    assert TrackingLoader.can_open(collected) == 0.0
    with pytest.raises(SourceOpenError, match="CollectedData"):
        TrackingLoader().open(collected, {})

    valid_dlc = tmp_path / "pred.csv"
    valid_dlc.write_text(
        "scorer,DLC,DLC\nbodyparts,nose,nose\ncoords,x,y\n0,1.0,2.0\n2,3.0,4.0\n1,5.0,6.0\n",
        encoding="utf-8",
    )
    with pytest.raises(SourceOpenError, match="fps"):
        TrackingLoader().open(valid_dlc, {"fps": 0.0})

    # Cross-batch non-monotonic frame numbers caught with batch_size=2.
    trk = TrackingLoader()
    trk.open(valid_dlc, {"fps": 10.0, "batch_size": 2})
    with pytest.raises(NonMonotonicTimeError):
        list(trk.read_all_chunks())

    eks = tmp_path / "pose_eks.csv"
    eks.write_text("nose_x,nose_y,nose_z\n1,2,3\n", encoding="utf-8")
    with pytest.raises(SourceOpenError, match="fps"):
        AOLEksLoader().open(eks, {"fps": -5.0})

    from scipy.io import savemat

    mat = tmp_path / "1__motion_index.mat"
    savemat(str(mat), {"roi_metric_data": np.array([[1.0], [2.0]])})
    with pytest.raises(SourceOpenError, match="fps"):
        AOLMetricLoader().open(mat, {"fps": float("nan")})


def test_joined_parts_and_vicon_mkv_frame_count_and_corrupt_c3d(tmp_path: Path) -> None:
    """H-14.11 / M-12: MKV packet count avoids part overlap; corrupt C3D raises SourceOpenError."""
    with pytest.raises(SourceOpenError):
        part_stamp(tmp_path / "missing_part.c3d")

    # MKV containers often declare stream.frames == 0 in the header.
    mkv = tmp_path / "trial.1.mkv"
    container = av.open(str(mkv), mode="w")
    stream = container.add_stream("mpeg4", rate=25)
    assert isinstance(stream, av.VideoStream)
    stream.width, stream.height, stream.pix_fmt = 32, 32, "yuv420p"
    stream.time_base = stream.codec_context.time_base
    for idx in range(6):
        frame = av.VideoFrame(32, 32, "rgb24")
        frame = frame.reformat(format="yuv420p")
        frame.pts = idx
        for pkt in stream.encode(frame):
            container.mux(pkt)
    for pkt in stream.encode():
        container.mux(pkt)
    container.close()

    fps, frames, width, height = _video_metadata(mkv)
    assert frames == 6
    assert (width, height) == (32, 32)
    assert fps > 0

    # JoinedTimeSeriesSource advances frames_before using seen rows even if frame_count == 0.
    p1 = tmp_path / "p1.csv"
    p2 = tmp_path / "p2.csv"
    for p in (p1, p2):
        p.write_text("scorer,DLC,DLC\nbodyparts,n,n\ncoords,x,y\n0,1,2\n1,3,4\n2,5,6\n")
    joined = JoinedTimeSeriesSource()
    joined.open(
        p1,
        {
            "part_loader": loader_name(TrackingLoader),
            "parts": [
                {"path": str(p1), "start": 0.0, "config": {"fps": 10.0, "frame_count": 0}},
                {"path": str(p2), "start": 5.0, "config": {"fps": 10.0, "frame_count": 0}},
            ],
        },
    )
    all_t = np.concatenate([chunk["n_x"][0] for chunk in joined.read_all_chunks()])
    assert np.all(np.diff(all_t) > 0)
    assert len(all_t) == 6
    joined.close()

    # Corrupt C3D raises SourceOpenError, not struct.error / EOFError.
    bad_c3d = tmp_path / "corrupt.c3d"
    bad_c3d.write_bytes(b"\x02\x50not-a-valid-c3d")
    with pytest.raises(SourceOpenError):
        ViconC3DLoader.prepare_import_config(bad_c3d, {"role": "pose3d_overlay2d"})


def test_nwb_video_and_imaging_edge_cases(tmp_path: Path) -> None:
    """H-14.11 / M-12: NWB NaN timestamps, epoch=0 trials, negative origin, audio MP4, bad OME."""
    # 1. _chronological filters NaN timestamps.
    order = _chronological(np.array([0.2, np.nan, 0.1, 0.2]))
    assert order is not None
    assert list(order) == [2, 3]

    # 2. NWB negative imaging timestamps publish exact_time_mapping while keeping proxy PTS >= 0.
    nwb_neg = write_nwb(tmp_path / "neg.nwb", NWBSpec(imaging_start=-0.25))
    img_src = NWBImagingSource()
    img_src.open(nwb_neg, {})
    img_src.prepare(lambda _p: None)
    ft = img_src.frame_times()
    assert ft is not None and ft[0] == pytest.approx(0.0, abs=1e-6)
    mapping = img_src.exact_time_mapping()
    assert mapping is not None
    assert mapping[0][0] == pytest.approx(-0.25, abs=1e-6)
    assert mapping[1][0] == pytest.approx(0.0, abs=1e-6)

    # 3. NWBSessionSource keeps /intervals/trials when reference_epoch == 0.0 (Unix epoch).
    nwb_zero = write_nwb(tmp_path / "epoch0.nwb")
    with h5py.File(nwb_zero, "a") as h5:
        del h5["session_start_time"]
        h5.create_dataset("session_start_time", data="1970-01-01T00:00:00+00:00")
        if "timestamps_reference_time" in h5:
            del h5["timestamps_reference_time"]
            h5.create_dataset("timestamps_reference_time", data="1970-01-01T00:00:00+00:00")
    from avialsync.core.registry import LoaderRegistry

    layout = NWBSessionSource().scan(nwb_zero, LoaderRegistry(plugin_dirs=[]))
    assert len(layout.segments) > 0

    # 4. nwb_in_place declines mismatched data vs info.length instead of crashing importer.
    from avialsync.loaders import nwb_format

    with h5py.File(nwb_zero, "a") as h5:
        if "acquisition/ElectricalSeries/timestamps" in h5:
            del h5["acquisition/ElectricalSeries/timestamps"]
        h5.create_dataset("acquisition/ElectricalSeries/timestamps", data=np.array([0.0, 0.1]))
    contents = nwb_format.scan(nwb_zero)
    es_info = next(i for i in contents.of_kind("signal") if i.name == "ElectricalSeries")
    with h5py.File(nwb_zero, "r") as h5:
        assert in_place_series(nwb_zero, h5, es_info, es_info.channel_names()) is None

    # 5. NWBRoiGridSource rejects out-of-range ROI region indices cleanly.
    nwb_bad_roi = write_nwb(tmp_path / "bad_roi.nwb")
    with h5py.File(nwb_bad_roi, "a") as h5:
        for dff_path in ("processing/ophys/DfOverF", "processing/ophys/Fluorescence"):
            if dff_path in h5:
                grp = h5[dff_path]
                for child_name in grp:
                    rois_ds = grp[child_name].get("rois")
                    if isinstance(rois_ds, h5py.Dataset):
                        rois_ds[...] = 9999
        # Force response mode by breaking raw imaging_plane link on PlaneSegmentation.
        seg_path = "processing/ophys/ImageSegmentation/PlaneSegmentation"
        if seg_path in h5 and "imaging_plane" in h5[seg_path]:
            del h5[seg_path]["imaging_plane"]
    with pytest.raises(SourceOpenError, match="out-of-range ROI"):
        NWBRoiGridSource().open(
            nwb_bad_roi / "processing/ophys/ImageSegmentation/PlaneSegmentation", {}
        )

    # 6. Audio-only container raises SourceOpenError on VideoStandardLoader.open().
    audio_mkv = tmp_path / "audio_only.mkv"
    ac = av.open(str(audio_mkv), mode="w")
    astream = ac.add_stream("pcm_s16le", rate=8000)
    aframe = av.AudioFrame.from_ndarray(
        np.zeros((1, 160), dtype=np.int16), format="s16", layout="mono"
    )
    aframe.sample_rate = 8000
    aframe.pts = 0
    for pkt in astream.encode(aframe):  # type: ignore[attr-defined]
        ac.mux(pkt)
    for pkt in astream.encode(None):  # type: ignore[attr-defined]
        ac.mux(pkt)
    ac.close()
    with pytest.raises(SourceOpenError, match="No video stream"):
        VideoStandardLoader().open(audio_mkv, {})

    # 7. Malformed OME-XML in TIFF does not raise ET.ParseError or leak open handles,
    #    and HDF5ImagingLoader rejects negative frame indices with SourceOpenError.
    bad_ome_tif = tmp_path / "bad_ome.tif"
    with tifffile.TiffWriter(bad_ome_tif) as tw:
        for _ in range(2):
            tw.write(
                np.zeros((4, 4), dtype=np.uint16),
                description="<OME><Pixels broken",
                metadata=None,
            )
    tif_loader = TIFFImagingLoader()
    meta = tif_loader.open(bad_ome_tif, {"fps": 10.0})
    assert meta.frame_count == 2
    tif_loader.close()

    h5_stack = tmp_path / "img.h5"
    with h5py.File(h5_stack, "w") as h5:
        h5.create_dataset("stack", data=np.zeros((3, 4, 4), dtype=np.uint16))
    h5_loader = HDF5ImagingLoader()
    h5_loader.open(h5_stack, {"fps": 10.0})
    with pytest.raises(SourceOpenError, match="out of range"):
        h5_loader.read_frame(-1)
    h5_loader.close()
