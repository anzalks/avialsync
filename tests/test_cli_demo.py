"""Tests for the installed ``avialsync demo`` command."""

from pathlib import Path
from typing import Any

import numpy as np
import pytest
from PySide6.QtWidgets import QWidget

from avialsync import demo
from avialsync.__main__ import (
    _parse_args,
    _pending_cli_open_paths,
    _resolve_finder_open_target,
)
from avialsync.loaders.video_standard import VideoStandardLoader


def test_demo_command_is_accepted() -> None:
    """The installed CLI exposes a real demo subcommand."""
    assert _parse_args(["demo"]).command == "demo"


def test_demo_directory_can_be_isolated_for_release_smoke(monkeypatch, tmp_path: Path) -> None:
    """The staged bundle gate must generate fresh media outside user data."""
    monkeypatch.setenv("AVIALSYNC_DEMO_DIR", str(tmp_path))

    assert demo.demo_data_dir() == tmp_path


def test_demo_generation_builds_four_cameras_and_all_tables(monkeypatch, tmp_path: Path) -> None:
    """The installed demo retains the full inspection fixture contract.

    Generation is real now rather than a faked subprocess: nothing shells out to
    FFmpeg any more (D-075), so the cameras are encoded in-process and the test
    can check the media it produced instead of the arguments it would have
    passed. The clips are shortened to keep this a unit test.
    """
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


def test_the_demos_vfr_camera_is_genuinely_variable_rate(monkeypatch, tmp_path: Path) -> None:
    """The VFR camera is the demo's only fixture for uneven exposure timing.

    It is produced by writing uneven presentation timestamps directly, rather
    than by asking an encoder to drop frames and trusting it to re-time the
    survivors — so this asserts the intervals, which is the property that makes
    it useful at all.
    """
    monkeypatch.setattr(demo, "demo_data_dir", lambda: tmp_path)
    monkeypatch.setattr(demo, "DEMO_VIDEO_SECONDS", 1.0)

    data = demo.ensure_demo_data()

    loader = VideoStandardLoader()
    loader.open(data.videos[-1], {})
    intervals = np.diff(loader.frame_times())

    assert loader.is_vfr() is True
    assert np.max(intervals) > np.min(intervals) * 1.5

    steady = VideoStandardLoader()
    steady.open(data.videos[0], {})
    assert steady.is_vfr() is False


def test_demo_reuses_complete_existing_dataset(monkeypatch, tmp_path: Path) -> None:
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
    assert sum("Reusing camera_" in message for message in messages) == 4
    assert any("Reusing sensors.csv" in message for message in messages)
    assert any("Reusing ephys_gaps.csv" in message for message in messages)
    assert any("Reusing pose.csv" in message for message in messages)


def test_demo_replaces_obsolete_toy_sensor_cache(monkeypatch, tmp_path: Path) -> None:
    """The previous two-channel cache cannot silently downgrade the restored demo."""
    for name in ("camera_1.mp4", "camera_2.mp4", "camera_3.mp4", "camera_vfr.mp4"):
        (tmp_path / name).write_bytes(b"video" * 300)
    (tmp_path / "sensors.csv").write_text("time,signal_a,signal_b\n0,0,1\n", encoding="utf-8")
    demo._write_ephys(tmp_path / "ephys_gaps.csv")
    demo._write_tracking(tmp_path / "pose.csv")
    monkeypatch.setattr(demo, "demo_data_dir", lambda: tmp_path)

    data = demo.ensure_demo_data()

    assert data.sensors.read_text(encoding="utf-8").startswith(
        "time,Accel_X,Accel_Y,Gyro_Z,Steering_Angle"
    )


def test_demo_channel_count_matches_the_tables_the_demo_generates(tmp_path: Path) -> None:
    """The release smoke gate waits for this count, so it must be reachable.

    It was hand-copied as 12 while the demo grew to 42 channels, which turned
    the staged-bundle gate into a guaranteed timeout instead of a check.
    """
    sensors = tmp_path / "sensors.csv"
    ephys = tmp_path / "ephys_gaps.csv"
    tracking = tmp_path / "pose.csv"
    demo._write_sensors(sensors)
    demo._write_ephys(ephys)
    demo._write_tracking(tracking)

    def channel_columns(path: Path) -> int:
        """Count a table's data columns, excluding its time or frame column."""
        header = path.read_text(encoding="utf-8").splitlines()[0]
        return len(header.split(",")) - 1

    assert (
        channel_columns(sensors) + channel_columns(ephys) + channel_columns(tracking)
        == demo.DEMO_CHANNEL_COUNT
    )
    assert demo.DEMO_VIDEO_COUNT == 4


def test_demo_progress_dialog_shows_status_and_log(qtbot) -> None:
    """First-run preparation is visible rather than appearing as a frozen window."""
    parent = QWidget()
    qtbot.addWidget(parent)
    dialog = demo.DemoProgressDialog(parent)
    qtbot.addWidget(dialog)

    dialog.update_progress(42, "Generating camera_2.mp4…")

    assert dialog._progress.value() == 42
    assert dialog._status.text() == "Generating camera_2.mp4…"
    assert "camera_2.mp4" in dialog._log.toPlainText()
    assert dialog.metaObject().indexOfSlot("update_progress(int,QString)") >= 0


def test_demo_launch_generates_first_run_inputs_in_a_worker(
    monkeypatch, qtbot, tmp_path: Path
) -> None:
    """The first run remains event-driven while FFmpeg creates every input."""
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
    window = Window()
    qtbot.addWidget(window)
    launcher = demo.DemoLaunch(window)
    launcher.start()

    qtbot.waitUntil(lambda: len(loaded) == 7, timeout=60_000)
    launcher._thread.wait(5_000)

    assert [path.name for path in loaded] == [
        "camera_1.mp4",
        "camera_2.mp4",
        "camera_3.mp4",
        "camera_vfr.mp4",
        "sensors.csv",
        "ephys_gaps.csv",
        "pose.csv",
    ]


def test_demo_loads_alignment_and_sources_through_normal_paths(tmp_path: Path) -> None:
    """The demo applies known mappings and queues sensor/ephys/tracking sources."""
    videos = tuple(tmp_path / f"camera_{name}.mp4" for name in ("1", "2", "3", "vfr"))
    data = demo.DemoData(
        videos,
        tmp_path / "sensors.csv",
        tmp_path / "ephys_gaps.csv",
        tmp_path / "pose.csv",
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

    demo.load_demo(Window(), data)

    assert loaded_videos == [
        (videos[0], 0.0, 0.0),
        (videos[1], 1.234, 0.0),
        (videos[2], 0.0, 3600.0),
        (videos[3], 0.0, 0.0),
    ]
    assert [item[0] for item in imports] == [data.sensors, data.ephys, data.tracking]
    assert imports[0][2]["time_col"] == "time"
    assert imports[1][2]["sentinel"] == -9999.0
    assert imports[2][2]["fps"] == 30.0


def test_finder_open_filter_ignores_macos_cli_subcommand_and_echoes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """macOS Cocoa NSProcessInfo QFileOpenEvent echoes must not pop BatchImportDialog on demo."""
    monkeypatch.chdir(tmp_path)
    pending_demo = _pending_cli_open_paths(["demo"])
    assert _resolve_finder_open_target("demo", pending_demo, command="demo") is None
    assert _resolve_finder_open_target(str(tmp_path / "demo"), pending_demo, command="demo") is None

    # Even if a ./demo directory exists in CWD, startup CLI echo is suppressed once.
    demo_dir = tmp_path / "demo"
    demo_dir.mkdir()
    pending_existing_demo = _pending_cli_open_paths(["demo"])
    assert _resolve_finder_open_target(str(demo_dir), pending_existing_demo, command="demo") is None
    assert _resolve_finder_open_target(
        str(demo_dir), pending_existing_demo, command="demo"
    ) == Path(demo_dir)

    # avialsync open <folder> suppresses Cocoa's duplicate startup QFileOpenEvent once.
    rec_dir = tmp_path / "trial_01"
    rec_dir.mkdir()
    pending_open = _pending_cli_open_paths(["open", str(rec_dir)])
    assert _resolve_finder_open_target(str(rec_dir), pending_open, command="open") is None
    assert _resolve_finder_open_target(str(rec_dir), pending_open, command="open") == Path(rec_dir)

    # Genuine Finder double-click or Dock drop for an existing .avv / recording opens immediately.
    session_file = tmp_path / "experiment.avv"
    session_file.write_text("{}", encoding="utf-8")
    assert _resolve_finder_open_target(
        str(session_file), _pending_cli_open_paths(["demo"]), command="demo"
    ) == Path(session_file)
