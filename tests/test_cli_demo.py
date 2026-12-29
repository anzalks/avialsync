"""Tests for the installed ``avialsync demo`` command and 3D ladder scene."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np
import pytest
from PySide6.QtWidgets import QApplication, QWidget
from shiboken6 import isValid

from avialsync import demo, demo_scene
from avialsync.__main__ import (
    _parse_args,
    _pending_cli_open_paths,
    _resolve_finder_open_target,
)
from avialsync.core.calibration import read_calibration
from avialsync.core.physical_props import Ladder
from avialsync.core.prop_file import read_prop_records
from avialsync.core.timeline import TimeMap
from avialsync.loaders.video_standard import VideoStandardLoader
from avialsync.ui import recovery
from avialsync.ui.accessibility import unnamed_widgets
from avialsync.ui.app_settings import app_settings
from avialsync.ui.controllers import calibration_controller
from avialsync.ui.main_window import MainWindow

_GEOMETRY_SETTINGS_KEYS = (
    "window/geometry",
    "window/dock_state",
    "inspector/page",
    "splitter/horizontal",
    "splitter/vertical",
    "splitter/content",
    "splitter/media",
    "splitter/right_media",
    "splitter/proportions_v2",
    "splitter/proportions_v3",
)


@pytest.fixture(autouse=True)
def _preserve_geometry_settings() -> Any:
    settings = app_settings()
    saved = {k: settings.value(k) for k in _GEOMETRY_SETTINGS_KEYS if settings.contains(k)}
    yield
    for key in _GEOMETRY_SETTINGS_KEYS:
        if key in saved:
            settings.setValue(key, saved[key])
        else:
            settings.remove(key)


def test_demo_command_is_accepted() -> None:
    """The installed CLI exposes a real demo subcommand."""
    assert _parse_args(["demo"]).command == "demo"


def test_demo_directory_can_be_isolated_for_release_smoke(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The staged bundle gate must generate fresh media outside user data."""
    monkeypatch.setenv("AVIALSYNC_DEMO_DIR", str(tmp_path))

    assert demo.demo_data_dir() == tmp_path


def test_demo_generation_builds_four_cameras_rig_prop_and_all_tables(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The installed demo creates 4 multi-angle clips, 3D/2D tracking, calibration, and ladder."""
    monkeypatch.setattr(demo, "demo_data_dir", lambda: tmp_path)
    monkeypatch.setattr(demo, "DEMO_VIDEO_SECONDS", 1.0)

    data = demo.ensure_demo_data()

    assert [path.name for path in data.videos] == [
        "camera_1.mp4",
        "camera_2.mp4",
        "camera_3.mp4",
        "camera_vfr.mp4",
    ]
    assert all(path.stat().st_size > 0 for path in data.videos)
    assert np.loadtxt(data.sensors, delimiter=",", skiprows=1).shape == (10_000, 5)
    assert np.loadtxt(data.ephys, delimiter=",", skiprows=1).shape == (98_500, 3)
    assert data.tracking.read_text(encoding="utf-8").startswith("scorer,DLC")
    assert [path.name for path in data.tracking_2d] == [
        "pose_camera_1.csv",
        "pose_camera_2.csv",
        "pose_camera_3.csv",
        "pose_camera_vfr.csv",
    ]
    assert all(path.is_file() for path in data.tracking_2d)
    assert (tmp_path / "pose-3d" / "calibration.toml").is_file()


def test_the_demos_vfr_camera_is_genuinely_variable_rate(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The VFR camera drops every 7th exposure and preserves uneven presentation timestamps."""
    monkeypatch.setattr(demo, "demo_data_dir", lambda: tmp_path)
    monkeypatch.setattr(demo, "DEMO_VIDEO_SECONDS", 1.0)

    data = demo.ensure_demo_data()

    loader = VideoStandardLoader()
    loader.open(data.videos[-1], {})
    frame_times = loader.frame_times()
    assert frame_times is not None
    intervals = np.diff(frame_times)
    assert loader.is_vfr() is True
    assert np.max(intervals) > np.min(intervals) * 1.5

    steady = VideoStandardLoader()
    steady.open(data.videos[0], {})
    assert steady.is_vfr() is False


def test_demo_reuses_complete_existing_dataset(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Subsequent launches reuse every valid generated input."""
    for name in ("camera_1.mp4", "camera_2.mp4", "camera_3.mp4", "camera_vfr.mp4"):
        (tmp_path / name).write_bytes(b"video" * 300)
    demo._write_sensors(tmp_path / "sensors.csv")
    demo._write_ephys(tmp_path / "ephys_gaps.csv")
    demo._write_tracking(tmp_path / "pose.csv")
    messages: list[str] = []
    monkeypatch.setattr(demo, "demo_data_dir", lambda: tmp_path)
    monkeypatch.setattr(
        demo, "_generate_video", lambda *a, **k: pytest.fail("regenerated an existing camera")
    )

    data = demo.ensure_demo_data(lambda _value, message: messages.append(message))

    assert len(data.videos) == 4
    assert len(data.tracking_2d) == 4
    assert sum("Reusing camera_" in message for message in messages) == 4
    assert any("Reusing sensors.csv" in message for message in messages)
    assert any("Reusing ephys_gaps.csv" in message for message in messages)
    assert any("Reusing pose.csv" in message for message in messages)


def test_demo_invalidates_stale_v1_videos_and_obsolete_sensor_cache(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Legacy v1 demo directories (old scorer,DLC header or 2-channel sensors) regenerate."""
    for name in ("camera_1.mp4", "camera_2.mp4", "camera_3.mp4", "camera_vfr.mp4"):
        (tmp_path / name).write_bytes(b"video" * 300)
    (tmp_path / "sensors.csv").write_text("time,signal_a,signal_b\n0,0,1\n", encoding="utf-8")
    demo._write_ephys(tmp_path / "ephys_gaps.csv")
    old_v1_header = ",".join(["scorer"] + ["DLC"] * demo.TRACKING_COLUMN_COUNT)
    old_v1_row = ",".join(["0", *(["341.0"] * demo.TRACKING_COLUMN_COUNT)])
    (tmp_path / "pose.csv").write_text(
        f"{old_v1_header}\nbodyparts\ncoords\n{old_v1_row}\n", encoding="utf-8"
    )
    stale_pose3d = tmp_path / "pose-3d"
    stale_pose3d.mkdir(parents=True, exist_ok=True)
    (stale_pose3d / "calibration.toml").write_text("stale = true\n", encoding="utf-8")
    (stale_pose3d / "Horizontal Ladder_prop.toml").write_text("stale = true\n", encoding="utf-8")

    regenerated: list[str] = []

    def _record_gen(video_path: Path, *_args: Any, **_kwargs: Any) -> None:
        regenerated.append(video_path.name)
        video_path.write_bytes(b"v4" * 600)

    monkeypatch.setattr(demo, "demo_data_dir", lambda: tmp_path)
    monkeypatch.setattr(demo, "_generate_video", _record_gen)

    data = demo.ensure_demo_data()

    assert regenerated == ["camera_1.mp4", "camera_2.mp4", "camera_3.mp4", "camera_vfr.mp4"]
    assert data.sensors.read_text(encoding="utf-8").startswith(
        "time,Accel_X,Accel_Y,Gyro_Z,Steering_Angle"
    )
    assert demo_scene.TRACKING_SCORER == "DLC_3Dv5"
    assert demo_scene.RUNG_COUNT == 11
    assert demo_scene.is_current_3d_pose(data.tracking, demo.TRACKING_HEADER) is True
    refreshed_cal = read_calibration(stale_pose3d / "calibration.toml")
    assert refreshed_cal.cameras[0].matrix[0, 0] == pytest.approx(780.0)
    refreshed_props, issues, _ = read_prop_records(stale_pose3d)
    assert issues == [] and isinstance(refreshed_props[0], Ladder)
    assert len(refreshed_props[0].steps) == 11
    cam_1 = demo_scene.demo_cameras()["camera_1"]
    sample_frame = demo_scene.DemoCameraRenderer(cam_1).render_frame(0.5)
    assert int(np.max(sample_frame)) <= 242


def test_demo_channel_count_matches_plotted_sensor_and_ephys_tables(tmp_path: Path) -> None:
    """Pose tables load as 3D/2D overlays; DEMO_CHANNEL_COUNT matches the 6 plotted signals."""
    sensors = tmp_path / "sensors.csv"
    ephys = tmp_path / "ephys_gaps.csv"
    demo._write_sensors(sensors)
    demo._write_ephys(ephys)

    def channel_columns(path: Path) -> int:
        header = path.read_text(encoding="utf-8").splitlines()[0]
        return len(header.split(",")) - 1

    assert demo.DEMO_CHANNEL_COUNT == 6
    assert channel_columns(sensors) + channel_columns(ephys) == demo.DEMO_CHANNEL_COUNT
    assert demo.DEMO_VIDEO_COUNT == 4


def test_demo_calibration_ladder_prop_and_2d_3d_reprojection_alignment(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Verify 4 zoomed cameras, solved 10-rung ladder prop, stance Z=0, and <1.5 px 2D alignment."""
    monkeypatch.setattr(demo, "demo_data_dir", lambda: tmp_path)
    monkeypatch.setattr(demo, "DEMO_VIDEO_SECONDS", 1.0)
    data = demo.ensure_demo_data()

    cal = read_calibration(tmp_path / "pose-3d" / "calibration.toml")
    assert cal.names == ("camera_1", "camera_2", "camera_3", "camera_vfr")
    for cam in cal.cameras:
        assert cam.matrix[0, 0] == pytest.approx(780.0)
        p_low = cam.project(np.array([[0.0, 0.0, 0.0]]))[0]
        p_high = cam.project(np.array([[0.0, 0.0, 35.0]]))[0]
        assert p_high[1] < p_low[1], f"+Z world must project upward (smaller v) in {cam.name}"
        rung_pts = np.array([[rx, ry, 0.0] for rx in demo_scene.RUNG_X for ry in (-22.0, 22.0)])
        px = cam.project(rung_pts)
        assert np.all((px[:, 0] >= 45.0) & (px[:, 0] <= 595.0))
        assert np.all((px[:, 1] >= 75.0) & (px[:, 1] <= 295.0))

    props, issues, tombstones = read_prop_records(tmp_path / "pose-3d")
    assert issues == [] and tombstones == set()
    assert len(props) == 1 and isinstance(props[0], Ladder)
    ladder = props[0]
    assert ladder.name == "Horizontal Ladder" and ladder.support == "side_rails"
    assert len(ladder.steps) == 11 and len(demo_scene.RUNG_X) == 11
    for step, rx in zip(ladder.steps, demo_scene.RUNG_X, strict=True):
        for pt, ry in zip(step.points, (-22.0, 22.0), strict=True):
            assert pt.xyz is not None and pt.error_px is not None and pt.error_px < 0.05
            np.testing.assert_allclose(pt.xyz, (rx, ry, 0.0), atol=1e-3)

    # Paw stance phases plant directly on rungs (Z == 0, X in RUNG_X)
    pose_even = demo_scene.world_pose_at(1.5)  # s = 4.2 -> even half-stride -> left stance
    assert pose_even["left_paw"][2] == pytest.approx(0.0)
    assert any(abs(float(pose_even["left_paw"][0]) - rx) < 1e-6 for rx in demo_scene.RUNG_X)
    pose_odd = demo_scene.world_pose_at(0.25)  # s = 3.2 -> odd half-stride -> right stance
    assert pose_odd["right_paw"][2] == pytest.approx(0.0)
    assert any(abs(float(pose_odd["right_paw"][0]) - rx) < 1e-6 for rx in demo_scene.RUNG_X)

    # Check 4 per-camera 2D CSVs match 3D projection (< 1.5 px) across CFR, offset, drift & VFR
    for video_path, pose_2d in zip(data.videos, data.tracking_2d, strict=True):
        vloader = VideoStandardLoader()
        vloader.open(video_path, {})
        ftimes = vloader.frame_times()
        assert ftimes is not None
        arr_2d = np.loadtxt(pose_2d, delimiter=",", skiprows=3)
        assert len(arr_2d) == len(ftimes)
        off, drift = demo_scene.DEMO_CAMERA_MAPPINGS[video_path.stem]
        t_master = TimeMap(offset=off, drift_ms_per_hour=drift).to_master_array(ftimes)
        poses_3d = demo_scene.world_pose_batch(t_master)
        cam_model = cal.camera(video_path.stem)
        assert cam_model is not None
        for part_idx, part_name in enumerate(demo_scene.TRACKING_PART_NAMES):
            obs_xy = arr_2d[:, 1 + part_idx * 3 : 3 + part_idx * 3]
            reproj_xy = cam_model.project(poses_3d[part_name])
            err = np.linalg.norm(obs_xy - reproj_xy, axis=1)
            assert float(np.max(err)) < 1.5


def test_demo_quadruped_hindlimb_diagonal_gait_and_camera_bounds() -> None:
    """Untracked hindlimbs step in diagonal sync on physical rungs with forward stifle IK."""
    assert len(demo_scene.TRACKING_PART_NAMES) == 9
    cams = demo_scene.demo_cameras()
    rung_pts = np.array([[rx, ry, 0.0] for rx in demo_scene.RUNG_X for ry in (-22.0, 22.0)])
    for cam in cams.values():
        rpx = cam.project(rung_pts)
        assert np.all((rpx[:, 0] >= 30.0) & (rpx[:, 0] <= 610.0))
        assert np.all((rpx[:, 1] >= 68.0) & (rpx[:, 1] <= 306.0))

    for t in np.linspace(0.0, 10.0, 41):
        fore = demo_scene.world_pose_at(float(t))
        vis = demo_scene.visual_hindlimbs_at(float(t))
        lf_stance = abs(float(fore["left_paw"][2])) < 1e-9
        rf_stance = abs(float(fore["right_paw"][2])) < 1e-9
        lh_z = float(vis["left_hind_paw"][2])
        rh_z = float(vis["right_hind_paw"][2])
        if lf_stance and not rf_stance:
            assert rh_z == pytest.approx(0.0) and lh_z > 0.0
            assert any(abs(float(vis["right_hind_paw"][0]) - rx) < 1e-6 for rx in demo_scene.RUNG_X)
        if rf_stance and not lf_stance:
            assert lh_z == pytest.approx(0.0) and rh_z > 0.0
            assert any(abs(float(vis["left_hind_paw"][0]) - rx) < 1e-6 for rx in demo_scene.RUNG_X)
        assert vis["left_knee"][0] > 0.5 * (vis["left_hip"][0] + vis["left_ankle"][0])
        assert vis["right_knee"][0] > 0.5 * (vis["right_hip"][0] + vis["right_ankle"][0])
        all_pts = np.vstack([*fore.values(), *vis.values()])
        for cam in cams.values():
            px = cam.project(all_pts)
            assert np.all((px[:, 0] >= 30.0) & (px[:, 0] <= 610.0))
            assert np.all((px[:, 1] >= 68.0) & (px[:, 1] <= 306.0))


def test_demo_progress_dialog_shows_status_and_log(qtbot: Any) -> None:
    """First-run preparation is visible, accessible, and inspectable."""
    parent = QWidget()
    qtbot.addWidget(parent)
    dialog = demo.DemoProgressDialog(parent)
    qtbot.addWidget(dialog)
    dialog.show()
    qtbot.waitExposed(dialog)
    try:
        dialog.update_progress(42, "Generating camera_2.mp4…")
        assert unnamed_widgets(dialog) == []
        assert dialog._progress.value() == 42
        assert dialog._status.text() == "Generating camera_2.mp4…"
        assert "camera_2.mp4" in dialog._log.toPlainText()
        assert dialog.metaObject().indexOfSlot("update_progress(int,QString)") >= 0
    finally:
        dialog.close()


def test_demo_launch_generates_first_run_inputs_in_a_worker(
    monkeypatch: pytest.MonkeyPatch, qtbot: Any, tmp_path: Path
) -> None:
    """The first run remains event-driven while PyAV creates every media and pose input."""
    loaded: list[Path] = []

    class _Tracking3DStub:
        def set_skeleton(self, _edges: list[tuple[str, str]]) -> None:
            pass

    class Window(QWidget):
        tracking_3d_pane = _Tracking3DStub()

        def _load_video(
            self, path: Path, offset: float = 0.0, drift_ms_per_hour: float = 0.0
        ) -> None:
            loaded.append(path)

        def _enqueue_import(self, path: Path, _loader: type, _config: dict[str, Any]) -> None:
            loaded.append(path)

    monkeypatch.setattr(demo, "demo_data_dir", lambda: tmp_path)
    monkeypatch.setattr(demo, "DEMO_VIDEO_SECONDS", 0.4)
    window = Window()
    qtbot.addWidget(window)
    launcher = demo.DemoLaunch(window)
    try:
        launcher.start()
        qtbot.waitUntil(lambda: len(loaded) == 11, timeout=60_000)
        launcher._thread.wait(5_000)
    finally:
        launcher.shutdown()

    assert [path.name for path in loaded] == [
        "camera_1.mp4",
        "camera_2.mp4",
        "camera_3.mp4",
        "camera_vfr.mp4",
        "sensors.csv",
        "ephys_gaps.csv",
        "pose.csv",
        "pose_camera_1.csv",
        "pose_camera_2.csv",
        "pose_camera_3.csv",
        "pose_camera_vfr.csv",
    ]


def test_demo_loads_alignment_and_sources_through_normal_paths(tmp_path: Path) -> None:
    """The demo applies known mappings and queues sensor, ephys, 3D pose, and 2D pose sources."""
    videos = tuple(tmp_path / f"camera_{name}.mp4" for name in ("1", "2", "3", "vfr"))
    tracking_2d = tuple(tmp_path / f"pose_camera_{name}.csv" for name in ("1", "2", "3", "vfr"))
    data = demo.DemoData(
        videos,  # type: ignore[arg-type]
        tmp_path / "sensors.csv",
        tmp_path / "ephys_gaps.csv",
        tmp_path / "pose.csv",
        tracking_2d,
    )
    loaded_videos: list[tuple[Path, float, float]] = []
    imports: list[tuple[Path, type, dict[str, Any]]] = []

    class _Tracking3DStub:
        def set_skeleton(self, _edges: list[tuple[str, str]]) -> None:
            pass

    class Window:
        tracking_3d_pane = _Tracking3DStub()

        def _load_video(
            self, path: Path, offset: float = 0.0, drift_ms_per_hour: float = 0.0
        ) -> None:
            loaded_videos.append((path, offset, drift_ms_per_hour))

        def _enqueue_import(self, path: Path, loader: type, config: dict[str, Any]) -> None:
            imports.append((path, loader, config))

    demo.load_demo(Window(), data)  # type: ignore[arg-type]

    assert loaded_videos == [
        (videos[0], 0.0, 0.0),
        (videos[1], 1.234, 0.0),
        (videos[2], 0.0, 3600.0),
        (videos[3], 0.0, 0.0),
    ]
    assert [item[0] for item in imports] == [
        data.sensors,
        data.ephys,
        data.tracking,
        *tracking_2d,
    ]
    assert imports[2][2] == {"fps": 30.0, "role": "pose3d"}
    assert imports[3][2] == {"fps": 30.0, "role": "overlay2d", "overlay_video": str(videos[0])}
    assert imports[4][2]["offset"] == pytest.approx(1.234)
    assert imports[5][2]["drift_ms_per_hour"] == pytest.approx(3600.0)


def test_mainwindow_demo_load_enables_fix_tracker_original_tracking_and_props(
    qapp: QApplication, qtbot: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Loading DemoData into MainWindow enables Fix Tracker, Show Original, calibration & ladder."""
    rec_dir = tmp_path / "appdata"
    rec_dir.mkdir()
    monkeypatch.setattr(recovery, "recovery_dir", lambda: rec_dir)
    monkeypatch.setattr(demo, "demo_data_dir", lambda: tmp_path / "demo")
    monkeypatch.setattr(demo, "DEMO_VIDEO_SECONDS", 0.4)

    data = demo.ensure_demo_data()
    win = MainWindow()
    qtbot.addWidget(win)
    win.show()
    try:
        demo.load_demo(win, data)
        qtbot.waitUntil(
            lambda: (
                len(win.video_grid.panes) == 4
                and len(win.plot_pane.channels) == demo.DEMO_CHANNEL_COUNT
                and len(win._pose_schemas) == 4
                and win.tracking_3d_pane.canvas.point_count > 0
                and win._calibration_state is not None
                and len(win._calibration_state.cameras) == 4
                and len(win.props_app.store) == 1
                and not win._job_manager.jobs()
            ),
            timeout=60_000,
        )
        assert win._act_fix_tracker.isEnabled() is True
        assert win._act_show_original_tracker.isEnabled() is True
        assert demo.demo_rig_settled(win) is True
        assert win.overlay_state.is_visible("tracking.points") is True
        assert win.overlay_state.is_visible("tracking.point_labels") is False
        assert win.overlay_state.is_visible("tracking.skeleton_2d") is False
        assert win.overlay_state.is_visible("tracking.reprojection") is False
        assert win.overlay_state.is_visible("tracking.reprojection_skeleton") is False
        reproj = calibration_controller.reprojected(win, str(data.videos[0]), 0.0)
        assert len(reproj) == len(demo_scene.TRACKING_PART_NAMES)
    finally:
        if isValid(win):
            win.close()


def test_finder_open_filter_ignores_macos_cli_subcommand_and_echoes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """macOS Cocoa NSProcessInfo QFileOpenEvent echoes must not pop BatchImportDialog on demo."""
    monkeypatch.chdir(tmp_path)
    pending_demo = _pending_cli_open_paths(["demo"])
    assert _resolve_finder_open_target("demo", pending_demo, command="demo") is None
    assert _resolve_finder_open_target(str(tmp_path / "demo"), pending_demo, command="demo") is None

    demo_dir = tmp_path / "demo"
    demo_dir.mkdir()
    pending_existing_demo = _pending_cli_open_paths(["demo"])
    assert _resolve_finder_open_target(str(demo_dir), pending_existing_demo, command="demo") is None
    assert _resolve_finder_open_target(
        str(demo_dir), pending_existing_demo, command="demo"
    ) == Path(demo_dir)

    rec_dir = tmp_path / "trial_01"
    rec_dir.mkdir()
    pending_open = _pending_cli_open_paths(["open", str(rec_dir)])
    assert _resolve_finder_open_target(str(rec_dir), pending_open, command="open") is None
    assert _resolve_finder_open_target(str(rec_dir), pending_open, command="open") == Path(rec_dir)

    session_file = tmp_path / "experiment.avv"
    session_file.write_text("{}", encoding="utf-8")
    assert _resolve_finder_open_target(
        str(session_file), _pending_cli_open_paths(["demo"]), command="demo"
    ) == Path(session_file)
