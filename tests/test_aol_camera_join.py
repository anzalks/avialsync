"""Per-trial AOL camera recordings joined into one video per camera, each on its trial."""

from __future__ import annotations

import datetime as dt
from fractions import Fraction
from pathlib import Path

import av
import numpy as np
import pytest

from avialsync.core.registry import LoaderRegistry
from avialsync.loaders.aol_camera_join import (
    AOLJoinedCameraSource,
    configure_camera_roots,
    find_recordings,
)
from avialsync.loaders.aol_microscope_session import AOLMicroscopeTrialSource
from avialsync.loaders.video_standard import VideoStandardLoader
from tests.test_aol_microscope_trial import _trial


def _camera(
    folder: Path,
    name: str,
    frames: int,
    period_ms: float,
    shade: int,
    first_stamp: dt.datetime | None = None,
) -> Path:
    """An MJPEG AVI like the rig's, with its per-frame relative-times file.

    *first_stamp* is the camera PC's local clock at frame 0; without it every
    frame carries a placeholder stamp, for tests that do not match by clock.
    """
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{name}.avi"
    with av.open(str(path), mode="w") as container:
        stream = container.add_stream("mjpeg", rate=100)
        stream.width, stream.height, stream.pix_fmt = 64, 48, "yuvj420p"
        # Both, or mux() rejects every packet (AGENTS.md known traps).
        stream.time_base = Fraction(1, 100)
        stream.codec_context.time_base = Fraction(1, 100)
        for index in range(frames):
            image = np.full((48, 64, 3), shade + index, dtype=np.uint8)
            frame = av.VideoFrame.from_ndarray(image, format="rgb24")
            frame.pts = index
            for packet in stream.encode(frame):
                container.mux(packet)
        for packet in stream.encode():
            container.mux(packet)
    if first_stamp is None:
        stamps = [f"03-09-2026;12:00:05.{i:04d}" for i in range(frames)]
    else:
        instants = [first_stamp + dt.timedelta(milliseconds=i * period_ms) for i in range(frames)]
        stamps = [instant.strftime("%d-%m-%Y;%H:%M:%S.%f")[:-2] for instant in instants]
    rows = [f"{i + 1}\t{i * period_ms:.3f}\t{stamp}" for i, stamp in enumerate(stamps)]
    (folder / f"{name}-relative times.txt").write_text("\n".join(rows) + "\n", encoding="utf-8")
    return path


def _experiment(tmp_path: Path) -> tuple[Path, Path, Path]:
    experiment = tmp_path / "2026-09-03" / "experiment_1"
    experiment.mkdir(parents=True)
    first = _trial(experiment / "12-00-00")
    second = _trial(experiment / "12-10-00", start_ms=1_700_000_600_000)
    return experiment, first, second


def test_cameras_saved_in_the_trial_folders_join_on_their_trials(tmp_path: Path) -> None:
    experiment, first, second = _experiment(tmp_path)
    # 10 ms frames for 50 ms: each overruns its trial, as an untriggered stop does.
    _camera(first, "FaceCam", 5, 10.0, 40)
    _camera(second, "FaceCam", 5, 10.0, 140)
    layout = AOLMicroscopeTrialSource().scan(experiment, LoaderRegistry(plugin_dirs=[]))
    cameras = [item for item in layout.items if item.loader is AOLJoinedCameraSource]
    assert len(cameras) == 1
    item = cameras[0]
    assert item.path == first / "FaceCam.avi" / "joined_trials"
    assert LoaderRegistry(plugin_dirs=[]).find_best_loader(item.path) is AOLJoinedCameraSource
    assert [s["start"] for s in item.config["segments"]] == pytest.approx([0.0, 600.0])

    loader = AOLJoinedCameraSource()
    loader.open(item.path, dict(item.config))
    assert loader.needs_conversion()
    joined = loader.prepare(lambda _fraction: None)
    mapping = loader.exact_time_mapping()
    assert mapping is not None
    master, source = mapping
    # Each trial is 29 ms long and ten minutes after the last (D-217): later
    # frames are the camera running past its trial and are trimmed, and the
    # time between trials has no frame.
    np.testing.assert_allclose(master, [0.0, 0.01, 0.02, 600.0, 600.01, 600.02], atol=1e-6)
    # The joined video's own frame table keeps the gap too, so the pane finds it.
    np.testing.assert_allclose(np.diff(source), [0.01, 0.01, 599.98, 0.01, 0.01], atol=1e-3)
    assert joined.is_file() and not str(joined).startswith(str(tmp_path))
    assert loader._fps == pytest.approx(100.0)  # the camera's rate, not the container's

    built = joined.stat().st_mtime_ns
    again = AOLJoinedCameraSource()
    again.open(item.path, dict(item.config))
    assert again.prepare(lambda _fraction: None) == joined
    assert joined.stat().st_mtime_ns == built  # reused, not rebuilt


def test_cameras_added_to_a_session_saved_back_to_back_stay_back_to_back(tmp_path: Path) -> None:
    """A session saved before D-217 stored back-to-back starts and no lengths."""
    from avialsync.loaders.aol_microscope_session import camera_items, match_for
    from avialsync.loaders.aol_microscope_trial import read_trial

    _experiment_dir, first, second = _experiment(tmp_path)
    _camera(first, "FaceCam", 5, 10.0, 40)
    _camera(second, "FaceCam", 5, 10.0, 140)
    trials = [read_trial(first, verify=False), read_trial(second, verify=False)]
    pairs, _notes = match_for(trials, [])
    items, _more = camera_items(trials, pairs, 1_700_000_000.0, [0.0, 0.029], None)
    segments = items[0].config["segments"]
    assert [s["start"] for s in segments] == pytest.approx([0.0, 0.029])
    assert [s["length"] for s in segments] == pytest.approx([0.029, 0.029])


def test_a_single_trial_places_its_cameras_on_its_trigger(tmp_path: Path) -> None:
    _experiment_dir, first, _second = _experiment(tmp_path)
    _camera(first, "SideCam", 3, 10.0, 60)
    layout = AOLMicroscopeTrialSource().scan(first, None)
    cameras = [item for item in layout.items if item.loader is VideoStandardLoader]
    assert len(cameras) == 1
    assert cameras[0].path == first / "SideCam.avi"
    assert cameras[0].config["frame_timestamps_format"] == "aol_relative_ms"
    assert cameras[0].source_epoch == layout.session_epoch == 1_700_000_000.0


def test_cameras_are_found_under_the_camera_data_folder_by_trial_name(tmp_path: Path) -> None:
    experiment, first, second = _experiment(tmp_path)
    # Not beside the date folder: a sibling mirror is found without the setting.
    camera_root = tmp_path / "elsewhere" / "camera_pc"
    _camera(camera_root / "2026-09-03" / "experiment_1" / "12-00-00", "FaceCam", 3, 10.0, 40)
    _camera(camera_root / "2026-09-03" / "experiment_1" / "12-10-00", "FaceCam", 3, 10.0, 90)
    assert find_recordings([first], []) == []
    found = {r.folder for r in find_recordings([first], [camera_root])}
    assert camera_root / first.relative_to(tmp_path) in found
    configure_camera_roots([camera_root])
    try:
        layout = AOLMicroscopeTrialSource().scan(experiment, None)
    finally:
        configure_camera_roots([])
    cameras = [item for item in layout.items if item.loader is AOLJoinedCameraSource]
    assert len(cameras) == 1 and len(cameras[0].config["segments"]) == 2
    assert second.name in cameras[0].config["segments"][1]["video"]


def _joined_item(tmp_path: Path):
    experiment, first, second = _experiment(tmp_path)
    _camera(first, "FaceCam", 5, 10.0, 40)
    _camera(second, "FaceCam", 5, 10.0, 140)
    layout = AOLMicroscopeTrialSource().scan(experiment, LoaderRegistry(plugin_dirs=[]))
    return next(item for item in layout.items if item.loader is AOLJoinedCameraSource)


def _frames(path: Path, indices: list[int]) -> list[np.ndarray]:
    from avialsync.engine.pyav_reader import PyAVReader

    with PyAVReader(path) as reader:
        return [reader.frame_at_index(index).to_ndarray(format="rgb24") for index in indices]


def test_trials_are_read_in_place_not_copied(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A video is the same whether one file or several back to back (D-216).

    The cache holds a manifest of the trial files, not their footage, and it
    plays exactly the frames and times the copying join produced.
    """
    from avialsync.loaders import aol_camera_join

    item = _joined_item(tmp_path)
    listed = AOLJoinedCameraSource()
    listed.open(item.path, dict(item.config))
    manifest = listed.prepare(lambda _fraction: None)
    assert manifest.name == "joined.segments.json"
    assert sum(p.stat().st_size for p in manifest.parent.iterdir()) < 4096
    order = [5, 0, 4, 1, 3, 2]  # forward and back across both trials
    from_manifest = _frames(manifest, order)
    manifest_times = listed.exact_time_mapping()[0].copy()

    monkeypatch.setattr(aol_camera_join, "_JOIN_VERSION", 999)
    monkeypatch.setattr(aol_camera_join, "_manifest", lambda *_args: False)
    copied = AOLJoinedCameraSource()
    copied.open(item.path, dict(item.config))
    assert copied.prepare(lambda _fraction: None).suffix == ".mkv"
    for ours, theirs in zip(from_manifest, _frames(copied.media_path(), order), strict=True):
        np.testing.assert_array_equal(ours, theirs)
    np.testing.assert_array_equal(manifest_times, copied.exact_time_mapping()[0])


def test_a_trial_its_index_cannot_vouch_for_is_copied(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from avialsync.loaders import aol_camera_join

    item = _joined_item(tmp_path)
    monkeypatch.setattr(aol_camera_join, "_indexed_frames", lambda _video: None)
    source = AOLJoinedCameraSource()
    source.open(item.path, dict(item.config))
    assert source.prepare(lambda _fraction: None).suffix == ".mkv"


def test_a_joined_video_exports_a_clip_and_a_proxy(tmp_path: Path) -> None:
    from avialsync.engine.pyav_reader import PyAVReader
    from avialsync.engine.transcode import encode_proxy, remux_clip

    item = _joined_item(tmp_path)
    source = AOLJoinedCameraSource()
    source.open(item.path, dict(item.config))
    manifest = source.prepare(lambda _fraction: None)
    with PyAVReader(manifest) as reader:
        times = reader.frame_times.copy()

    clip = tmp_path / "out" / "clip.mkv"
    clip.parent.mkdir()
    assert remux_clip(manifest, clip, float(times[1]), float(times[4]))
    with av.open(str(clip)) as container:
        assert sum(1 for p in container.demux(container.streams.video[0]) if p.size) == 4

    proxy = tmp_path / "out" / "proxy.mp4"
    encode_proxy(manifest, proxy, height=48)
    with av.open(str(proxy)) as container:
        assert sum(1 for _ in container.decode(container.streams.video[0])) == len(times)


def test_an_avi_index_gives_the_same_frame_table_as_reading_every_frame(tmp_path: Path) -> None:
    """The fast path must be the table a full read builds, or a frame is misnamed."""
    from avialsync.engine.pyav_reader import PyAVReader

    video = _camera(tmp_path, "FaceCam", 9, 10.0, 40)
    with PyAVReader(video) as reader:
        assert reader._index_table() is not None
        indexed = reader.frame_times.copy()
        read_in_full = reader._build_pts_table()[0] * float(reader.stream.time_base)
    np.testing.assert_array_equal(indexed, read_in_full)


def _camera_with_csv_timing(
    folder: Path,
    name: str,
    frames: int,
    period_ms: float,
    nominal_rate: int,
    shade: int,
) -> Path:
    """Write an MJPEG AVI with a slower nominal header rate and a 0-based CSV timing file."""
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{name}.avi"
    with av.open(str(path), mode="w") as container:
        stream = container.add_stream("mjpeg", rate=nominal_rate)
        stream.width, stream.height, stream.pix_fmt = 64, 48, "yuvj420p"
        stream.time_base = Fraction(1, nominal_rate)
        stream.codec_context.time_base = Fraction(1, nominal_rate)
        for index in range(frames):
            image = np.full((48, 64, 3), shade + index, dtype=np.uint8)
            frame = av.VideoFrame.from_ndarray(image, format="rgb24")
            frame.pts = index
            for packet in stream.encode(frame):
                container.mux(packet)
        for packet in stream.encode():
            container.mux(packet)
    rows = ["frame,time_ms"] + [f"{i},{i * period_ms:.3f}" for i in range(frames)]
    (folder / f"{name}_timestamps.csv").write_text("\n".join(rows) + "\n", encoding="utf-8")
    return path


def test_joined_trials_support_csv_timings_and_preserve_inter_trial_gaps_at_high_fps(
    tmp_path: Path,
) -> None:
    """0-based CSV camera timings join monotonically and keep inter-trial gaps at 200 fps."""
    experiment, first, second = _experiment(tmp_path)
    # BodyCam runs at 200 fps (5 ms) stored in a 30 fps AVI header with 0-based CSV timings.
    _camera_with_csv_timing(first, "BodyCam", 8, 5.0, 30, 30)
    _camera_with_csv_timing(second, "BodyCam", 8, 5.0, 30, 120)
    _camera(first, "FaceCam", 5, 10.0, 40)
    _camera(second, "FaceCam", 5, 10.0, 140)

    layout = AOLMicroscopeTrialSource().scan(experiment, LoaderRegistry(plugin_dirs=[]))
    by_stem = {
        item.path.parent.stem: item for item in layout.items if item.loader is AOLJoinedCameraSource
    }
    assert set(by_stem) == {"BodyCam", "FaceCam"}

    body = AOLJoinedCameraSource()
    body.open(by_stem["BodyCam"].path, dict(by_stem["BodyCam"].config))
    body.prepare(lambda _f: None)
    body_map = body.exact_time_mapping()
    assert body_map is not None
    # Trial 1 is 29 ms -> keeps frames at 0, 5, 10, 15, 20, 25 ms; Trial 2 starts at 600.0 s.
    expected = [
        0.0,
        0.005,
        0.010,
        0.015,
        0.020,
        0.025,
        600.0,
        600.005,
        600.010,
        600.015,
        600.020,
        600.025,
    ]
    np.testing.assert_allclose(body_map[0], expected, atol=1e-6)
    # Real inter-trial gap stays ~599.975 s even though container nominal header is 30 fps.
    assert float(np.max(np.diff(body_map[1]))) == pytest.approx(599.975, abs=1e-3)
    assert body.video_metadata().dropped_frames == 0
    assert "segments" in body.import_config()
    assert "frame_timestamps" not in body.import_config()
    assert body.timing_summary() == "BodyCam_timestamps.csv (2 trials joined)"


def test_first_joined_camera_starting_late_does_not_shift_other_cameras_and_shows_clear_ui(
    qapp, qtbot, tmp_path: Path
) -> None:
    """Camera 1 starting on Trial 2 must not shift session_start_time or mislabel panes."""
    from shiboken6 import isValid

    from avialsync.core.session import SessionState
    from avialsync.ui import recovery
    from avialsync.ui.camera_timing_dialog import CameraTimingDialog, open_camera_timing_dialog
    from avialsync.ui.controllers import drop_controller
    from avialsync.ui.elided_label import ElidedLabel
    from avialsync.ui.main_window import MainWindow

    recovery_root = tmp_path / "recovery"
    recovery_root.mkdir()
    orig_recovery = recovery.recovery_dir
    recovery.recovery_dir = lambda: recovery_root  # type: ignore[assignment]
    win = MainWindow()
    qtbot.addWidget(win)
    win.show()
    try:
        qtbot.waitUntil(lambda: not win._job_manager.jobs(), timeout=5_000)
        experiment, first, second = _experiment(tmp_path)
        # Alphabetically first camera (BodyCam) only recorded on Trial 2 (start=600.0 s),
        # while FaceCam recorded on both Trial 1 (0.0 s) and Trial 2 (600.0 s).
        _camera(second, "BodyCam", 5, 10.0, 50)
        _camera(first, "FaceCam", 5, 10.0, 40)
        _camera(second, "FaceCam", 5, 10.0, 140)

        layout = AOLMicroscopeTrialSource().scan(experiment, win.registry)
        drop_controller.apply_session_layout(win, layout)
        cam_items = [item for item in layout.items if item.loader is AOLJoinedCameraSource]
        assert len(cam_items) == 2
        for item in cam_items:
            win._route_import_candidate(item.path, item.loader, dict(item.config))

        body_key = str(cam_items[0].path)
        face_key = str(cam_items[1].path)
        qtbot.waitUntil(
            lambda: {body_key, face_key}.issubset(set(win.video_grid.pane_paths())),
            timeout=10_000,
        )
        qtbot.waitUntil(lambda: not win._job_manager.jobs(), timeout=10_000)

        # Both cameras share master zero (0.0 == Trial 1 start); BodyCam starts at 600.0 s
        # without shifting FaceCam to -600.0 s!
        assert win.base_offset(body_key) == pytest.approx(0.0, abs=1e-6)
        assert win.base_offset(face_key) == pytest.approx(0.0, abs=1e-6)
        tm_body = win.video_grid.time_map_for(body_key)
        tm_face = win.video_grid.time_map_for(face_key)
        assert tm_body is not None and tm_face is not None
        assert tm_body.to_master(float(win._video_source_bounds[body_key][0])) == pytest.approx(
            600.0, abs=1e-4
        )
        assert tm_face.to_master(float(win._video_source_bounds[face_key][0])) == pytest.approx(
            0.0, abs=1e-4
        )

        # UI displays clear camera names and joined-trial timing provenance everywhere.
        body_card = win.sidebar._video_widgets[body_key]
        face_card = win.sidebar._video_widgets[face_key]
        assert "joined_trials" not in body_card._display_name
        assert "BodyCam" in body_card._display_name
        assert "FaceCam" in face_card._display_name
        face_status = face_card.findChild(ElidedLabel, "alignment_status")
        assert face_status is not None
        assert "Joined trial timings" in face_status.fullText()
        assert "FaceCam-relative times.txt (2 trials joined)" in face_status.fullText()
        assert (
            "FaceCam-relative times.txt (2 trials joined)" in face_card._props_panel.as_plain_text()
        )

        pane_labels = [pane._label_text for pane in win.video_grid.panes]
        assert pane_labels == ["BodyCam.avi", "FaceCam.avi"]

        dlg = open_camera_timing_dialog(win)
        assert isinstance(dlg, CameraTimingDialog)
        combo_labels = [dlg.camera_combo.itemText(i) for i in range(dlg.camera_combo.count())]
        assert all("joined_trials" not in text for text in combo_labels)
        assert "Joined per-trial timings active:" in dlg.summary_label.text()
        dlg.close()

        # SessionState (.avv) round-trip preserves segments instead of disposable cache CSVs.
        state = SessionState.from_dict(win._build_session_state().to_dict())
        for ve in state.videos:
            assert "segments" in ve.metadata
            assert "joined_timestamps.csv" not in str(ve.metadata)
    finally:
        recovery.recovery_dir = orig_recovery  # type: ignore[assignment]
        if isValid(win):
            win.close()


def test_default_sidecar_loading_aligns_first_and_other_cameras_consistently(
    qapp, qtbot, tmp_path: Path
) -> None:
    """Default AOL text and CSV camera timing sidecars keep Camera 1 and Camera 2 aligned."""
    from shiboken6 import isValid

    from avialsync.ui import recovery
    from avialsync.ui.main_window import MainWindow

    recovery_root = tmp_path / "recovery"
    recovery_root.mkdir()
    orig_recovery = recovery.recovery_dir
    recovery.recovery_dir = lambda: recovery_root  # type: ignore[assignment]
    win = MainWindow()
    qtbot.addWidget(win)
    win.show()
    try:
        qtbot.waitUntil(lambda: not win._job_manager.jobs(), timeout=5_000)

        # Case 1: Sibling AOL relative-times files with software wall-clock jitter (35 ms apart)
        # and Camera 1 having non-zero container start_time (pts starting at 50 ticks = 0.50 s).
        aol_dir = tmp_path / "aol_pair"
        aol_dir.mkdir()
        cam1 = aol_dir / "Cam1.mkv"
        with av.open(str(cam1), mode="w", format="matroska") as container:
            stream = container.add_stream("mjpeg", rate=100)
            stream.width, stream.height, stream.pix_fmt = 64, 48, "yuvj420p"
            stream.time_base = Fraction(1, 100)
            stream.codec_context.time_base = Fraction(1, 100)
            for idx in range(6):
                frame = av.VideoFrame.from_ndarray(
                    np.full((48, 64, 3), 60 + idx, dtype=np.uint8), format="rgb24"
                )
                frame.pts = 50 + idx  # non-zero container start_time = 0.50 s!
                for pkt in stream.encode(frame):
                    container.mux(pkt)
            for pkt in stream.encode():
                container.mux(pkt)
        (aol_dir / "Cam1-relative times.txt").write_text(
            "\n".join(f"{i + 1}\t{i * 10.0:.3f}\t03-09-2026;12:00:05.1000" for i in range(6))
            + "\n",
            encoding="utf-8",
        )
        cam2 = _camera(
            aol_dir,
            "Cam2",
            6,
            10.0,
            90,
            first_stamp=dt.datetime(2026, 9, 3, 12, 0, 5, 135000),
        )

        win._load_video(cam1)
        win._load_video(cam2)
        qtbot.waitUntil(
            lambda: {str(cam1), str(cam2)}.issubset(set(win.video_grid.pane_paths())),
            timeout=10_000,
        )
        qtbot.waitUntil(lambda: not win._job_manager.jobs(), timeout=10_000)

        # Neither Cam1's container start_time (0.50 s) nor software stamp jitter (35 ms)
        # shifts Camera 1 differently from Camera 2!
        assert win.base_offset(str(cam1)) == pytest.approx(0.0, abs=1e-6)
        assert win.base_offset(str(cam2)) == pytest.approx(0.0, abs=1e-6)
        tm1 = win.video_grid.time_map_for(str(cam1))
        tm2 = win.video_grid.time_map_for(str(cam2))
        assert tm1 is not None and tm2 is not None
        assert tm1.to_master(0.50) == pytest.approx(0.0, abs=1e-6)
        assert tm2.to_master(0.0) == pytest.approx(0.0, abs=1e-6)
        assert tm1.to_master(0.55) == pytest.approx(0.05, abs=1e-6)
        assert tm2.to_master(0.05) == pytest.approx(0.05, abs=1e-6)
    finally:
        recovery.recovery_dir = orig_recovery  # type: ignore[assignment]
        if isValid(win):
            win.close()


def test_default_epoch_csv_sidecars_align_first_and_second_cameras_consistently(
    qapp, qtbot, tmp_path: Path
) -> None:
    """Epoch CSV camera timing sidecars do not let Camera 1 container start_time skew alignment."""
    from shiboken6 import isValid

    from avialsync.ui import recovery
    from avialsync.ui.main_window import MainWindow

    rec = tmp_path / "rec"
    rec.mkdir()
    orig = recovery.recovery_dir
    recovery.recovery_dir = lambda: rec  # type: ignore[assignment]
    win = MainWindow()
    qtbot.addWidget(win)
    win.show()
    try:
        qtbot.waitUntil(lambda: not win._job_manager.jobs(), timeout=5_000)
        csv_dir = tmp_path / "csv_pair"
        csv_dir.mkdir()
        cam_a = _camera_with_csv_timing(csv_dir, "CamA", 5, 10.0, 100, 40)
        cam_b = _camera_with_csv_timing(csv_dir, "CamB", 5, 10.0, 100, 90)
        t0 = 1_700_000_000.0
        # CamA starts 0.250 s AFTER CamB on the shared Unix epoch clock!
        (csv_dir / "CamA_timestamps.csv").write_text(
            "frame,time_s\n"
            + "\n".join(f"{i},{t0 + 0.25 + i * 0.01:.6f}" for i in range(5))
            + "\n",
            encoding="utf-8",
        )
        (csv_dir / "CamB_timestamps.csv").write_text(
            "frame,time_s\n" + "\n".join(f"{i},{t0 + i * 0.01:.6f}" for i in range(5)) + "\n",
            encoding="utf-8",
        )
        win._load_video(cam_a)
        win._load_video(cam_b)
        qtbot.waitUntil(
            lambda: {str(cam_a), str(cam_b)}.issubset(set(win.video_grid.pane_paths())),
            timeout=10_000,
        )
        qtbot.waitUntil(lambda: not win._job_manager.jobs(), timeout=10_000)
        tm_a = win.video_grid.time_map_for(str(cam_a))
        tm_b = win.video_grid.time_map_for(str(cam_b))
        assert tm_a is not None and tm_b is not None
        # Master zero was adopted from CamA (first loaded: t0 + 0.25), so CamA starts at 0.0
        # and CamB starts at -0.25 — exact 250 ms separation preserved!
        assert tm_a.to_master(0.0) - tm_b.to_master(0.0) == pytest.approx(0.25, abs=1e-6)
    finally:
        recovery.recovery_dir = orig  # type: ignore[assignment]
        if isValid(win):
            win.close()
