"""Tests for *_prop_3d.csv / EKS re-import edge cases and AOLSessionSource sidecar exclusions."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest
from PySide6.QtWidgets import QApplication
from shiboken6 import isValid

from avialsync.core.artifact_provenance import companion_path
from avialsync.core.errors import NonMonotonicTimeError
from avialsync.engine.importer import ImportWorker
from avialsync.loaders.aol_eks_loader import AOLEksLoader
from avialsync.loaders.aol_session_loader import AOLSessionSource, build_manifest
from avialsync.ui import recovery
from avialsync.ui.batch_import_dialog import BatchImportDialog
from avialsync.ui.controllers import import_controller
from avialsync.ui.main_window import MainWindow


@pytest.fixture(autouse=True)
def _isolated_recovery(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    folder = tmp_path / "appdata"
    folder.mkdir()
    monkeypatch.setattr(recovery, "recovery_dir", lambda: folder)
    yield folder


@pytest.fixture
def window(qapp: QApplication, qtbot) -> MainWindow:
    win = MainWindow()
    qtbot.addWidget(win)
    yield win
    if isValid(win):
        win.close()


def test_aol_session_manifest_excludes_reprojected_prop_corrected_and_sidecar_csvs(
    tmp_path: Path,
) -> None:
    session_dir = tmp_path / "09-35-24"
    session_dir.mkdir()
    (session_dir / "FaceCam.mp4").write_bytes(b"\x00" * 64)
    (session_dir / "FaceCam-relative times.txt").write_text(
        "1\t0.000\t08-05-2026;09:35:26.3120\n2\t4.346\t08-05-2026;09:35:26.3160\n",
        encoding="utf-8",
    )
    eks_dir = session_dir / "pose-3d" / "default_sv"
    eks_dir.mkdir(parents=True)
    real_eks = eks_dir / "_eks.csv"
    real_eks.write_text("head_bar_x,head_bar_y,head_bar_z,fnum\n1,2,3,0\n", encoding="utf-8")

    # Sidecars and exports matching `*_eks*.csv` in both pose-3d/*/ and session root
    noise_names = [
        "_eks_custom_markers.csv",
        "_eks_csv_avialfix.csv",
        "_eks_csv_avialswap.csv",
        "FaceCam_eks_reprojected.csv",
        "FaceCam_eks_corrected.csv",
        "FaceCam_eks_wheel_prop_2d.csv",
        "wheel_eks_prop_3d.csv",
    ]
    for name in noise_names:
        (eks_dir / name).write_text("a,b\n1,2\n", encoding="utf-8")
        (session_dir / name).write_text("a,b\n1,2\n", encoding="utf-8")

    manifest = build_manifest(session_dir)
    assert manifest.eks_files == [real_eks]

    layout = AOLSessionSource().scan(
        session_dir,
        window_registry := __import__(
            "avialsync.core.registry", fromlist=["LoaderRegistry"]
        ).LoaderRegistry(),
    )
    assert window_registry is not None
    loaded_names = {item.path.name for item in layout.items}
    assert "_eks.csv" in loaded_names
    assert loaded_names.isdisjoint(noise_names)


def test_aol_eks_loader_handles_blank_time_s_with_positive_and_negative_offsets(
    tmp_path: Path,
) -> None:
    # Leading, interior, and trailing blank time_s cells with +100.0 s camera offset
    pos_csv = tmp_path / "wheel_prop_3d.csv"
    pos_csv.write_text(
        "fnum,centre_x,centre_y,centre_z,wheel_rim_speed,wheel_travel,wheel_quat_w,time_s\n"
        "0,1.0,2.0,3.0,10.0,0.0,1.0,\n"
        "1,1.0,2.0,3.0,12.0,0.5,1.0,100.04\n"
        "2,1.0,2.0,3.0,14.0,1.0,1.0,\n"
        "3,1.0,2.0,3.0,16.0,1.5,1.0,100.12\n"
        "4,1.0,2.0,3.0,18.0,2.0,1.0,\n",
        encoding="utf-8",
    )
    loader = AOLEksLoader()
    loader.open(pos_csv, {"fps": 25.0})
    assert loader.is_frame_indexed() is False
    schema = loader.pose_schema()
    assert schema is not None and schema.frame_indexed is False

    units = {ch.name: ch.unit for ch in loader.channels()}
    assert units["centre_x"] == "mm"
    assert units["wheel_rim_speed"] == "mm/s"
    assert units["wheel_travel"] == "mm"
    assert units["wheel_quat_w"] == ""

    chunks = list(loader.read_chunks("wheel_rim_speed"))
    times = np.concatenate([t for t, _v in chunks])
    assert np.all(np.diff(times) > 0)
    assert times == pytest.approx([100.00, 100.04, 100.08, 100.12, 100.16])

    # Companion provenance sidecar custom linear / per-channel units are honored
    cm_csv = tmp_path / "belt_prop_3d.csv"
    cm_csv.write_text(
        "fnum,belt_travel,belt_speed,time_s\n0,0.0,5.0,\n1,0.2,5.0,-4.96\n",
        encoding="utf-8",
    )
    companion_path(cm_csv).write_text(
        json.dumps({"linear_unit": "cm", "derived_units": {"belt_speed": "cm/s"}}),
        encoding="utf-8",
    )
    cm_loader = AOLEksLoader()
    cm_loader.open(cm_csv, {"fps": 25.0})
    cm_units = {ch.name: ch.unit for ch in cm_loader.channels()}
    assert cm_units == {"belt_travel": "cm", "belt_speed": "cm/s"}
    cm_times = np.concatenate([t for t, _v in cm_loader.read_chunks("belt_speed")])
    assert cm_times == pytest.approx([-5.00, -4.96])

    # Genuinely reversed finite time_s still raises NonMonotonicTimeError
    bad_csv = tmp_path / "bad_prop_3d.csv"
    bad_csv.write_text(
        "fnum,wheel_turn_deg,time_s\n0,0.0,10.0\n1,5.0,9.5\n",
        encoding="utf-8",
    )
    bad_loader = AOLEksLoader()
    bad_loader.open(bad_csv, {"fps": 25.0})
    with pytest.raises(NonMonotonicTimeError):
        list(bad_loader.read_all_chunks())


def test_derived_only_prop_3d_skips_pose3d_warning_and_provisional_fps_reimport(
    window: MainWindow, tmp_path: Path, qtbot, monkeypatch: pytest.MonkeyPatch
) -> None:
    from avialsync.core import cache

    monkeypatch.setattr(cache, "cache_root", lambda: tmp_path / "cache_root")

    derived_only = tmp_path / "wheel_only_prop_3d.csv"
    derived_only.write_text(
        "fnum,wheel_turn_deg,wheel_rim_speed,time_s\n0,0.0,15.0,50.0\n1,10.0,16.0,50.04\n",
        encoding="utf-8",
    )
    with_xyz = tmp_path / "wheel_full_prop_3d.csv"
    with_xyz.write_text(
        "fnum,centre_x,centre_y,centre_z,wheel_turn_deg,time_s\n"
        "0,1.0,2.0,3.0,0.0,50.0\n1,1.0,2.0,3.0,10.0,50.04\n",
        encoding="utf-8",
    )

    dlg = BatchImportDialog(
        [(derived_only, AOLEksLoader, None), (with_xyz, AOLEksLoader, None)],
        video_paths=[str(tmp_path / "Front.mp4")],
    )
    qtbot.addWidget(dlg)
    selections = {p.name: cfg for p, _cls, cfg in dlg.get_selections()}
    # Derived-only stays Data channels (no 'role': 'pose3d'); XYZ-carrying gets 'pose3d'!
    assert selections["wheel_only_prop_3d.csv"] is None
    assert selections["wheel_full_prop_3d.csv"] == {"role": "pose3d"}

    # start_data_import with no cameras loaded strips fps_provisional via prepare_import_config
    # so the source is never queued into _frame_indexed_sources for redundant camera re-import!
    warnings: list[str] = []
    monkeypatch.setattr(
        window.notifications,
        "show_warning",
        lambda msg, **_kw: warnings.append(str(msg)),
    )
    enqueued: list[tuple[Path, type, dict]] = []
    monkeypatch.setattr(
        window,
        "_enqueue_import",
        lambda p, cls, cfg: enqueued.append((p, cls, dict(cfg))),
    )
    import_controller.start_data_import(window, derived_only, AOLEksLoader, {})
    assert len(enqueued) == 1
    assert "fps_provisional" not in enqueued[0][2]
    assert window._frame_indexed_sources == []

    worker = ImportWorker(derived_only, {"fps": 30.0, "fps_provisional": True}, AOLEksLoader)
    delivered: list[tuple] = []
    worker.finished.connect(lambda *args: delivered.append(args))
    worker.run()
    assert len(delivered) == 1
    path_str, cache_dir, channels, bounds, inspection = delivered[0]
    assert inspection.integrity_flags.fps_provisional is False
    assert "fps_provisional" not in inspection.import_config

    import_controller.on_import_finished(window, path_str, cache_dir, channels, bounds, inspection)
    assert warnings == []
